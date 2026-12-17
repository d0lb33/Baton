"""Synthetic IMAP server. No contacts with a mailbox or machine credentials."""
import base64
from email.message import EmailMessage
from email import policy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, imap_mime, imap_tools
from exchange_mail.cache import connect
from exchange_mail.imap_client import ImapClient, ImapMailbox
from test_mail import isolated_keychain

IDENTITY = "imap-account:" + "a" * 32


def message():
    mail = EmailMessage(policy=policy.SMTP)
    mail["Subject"] = "García – receipt"
    mail["From"] = "Jürgen <j@example.test>"
    mail["To"] = "Lee Turner <lt@example.test>, xyz@example.test"
    mail["Cc"] = "Sam <cc@example.test>"
    mail["Bcc"] = "Blake <bcc@example.test>"
    mail["Reply-To"] = "Support <support@example.test>"
    mail["Date"] = "Tue, 16 Dec 2025 11:45:00 -0500"
    mail.set_content("plain text")
    mail.add_alternative("<b>HTML alternative</b>", subtype="html")
    mail.add_attachment(b"012345", maintype="application", subtype="pdf", filename="../../résumé.pdf")
    return mail.as_bytes()


class Peer:
    epoch = b"123"
    size = 4
    flags = b""
    raw = message()
    listing = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\Noselect) "." Work',
               b'(\\Archive) "." "Work.Archiv&AOk-"', b'(\\Sent) "/" "Sent Items"',
               (b'() NIL {3}', b'A"B'), b'() "/" Empty']

    def __init__(self):
        self.calls = []

    def list(self):
        return "OK", self.listing

    def select(self, folder, readonly):
        assert readonly is True
        self.calls.append(("select", folder))
        return "OK", [str(self.size).encode()]

    def response(self, code):
        assert code == "UIDVALIDITY"
        return code, [self.epoch]

    def _fetch(self, numbers, fields):
        assert "BODY.PEEK[" in fields
        data = self.raw.partition(b"\r\n\r\n")[0]+b"\r\n\r\n" if "HEADER" in fields else self.raw
        rows = [b"1 (FLAGS (\\Seen))"]
        for seq in numbers:
            prefix = f'{seq} (RFC822.SIZE {len(self.raw)} INTERNALDATE "17-Dec-2025 05:44:00 -0500" '.encode()
            before = b"BODY[HEADER.FIELDS (FROM TO)]" if "HEADER" in fields else b"BODY[]"
            attrs = f'UID {seq*10} FLAGS ('.encode()+self.flags+b')'
            literal = before+f"<0> {{{len(data)}}}".encode()
            if seq % 2:
                rows.extend([(prefix + attrs + b" " + literal, data), b")"])
            else:
                rows.extend([(prefix + literal, data), b" " + attrs + b")"])
        return "OK", rows

    def fetch(self, index, fields):
        self.calls.append(("FETCH", index, fields))
        start, stop = map(int, index.split(":"))
        return self._fetch(range(start, stop+1), fields)

    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == "SEARCH":
            return "OK", [b"10 30 40"]
        assert command == "FETCH"
        return self._fetch([int(n)//10 for n in args[0].split(",")], args[1])


class ImapTests(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = connect(Path(directory.name))
        self.addCleanup(self.db.close)
        self.peer = Peer()
        self.client = ImapClient(self.db, IDENTITY, self.peer)

    def test_paths_and_empty_folder(self):
        rows = self.client.folders()
        archive = next(r for r in rows if r["folder"] == "archive")
        self.assertEqual(archive["path"], "Work/Archivé")
        self.assertEqual(self.client.cache.resolve_folder("work/archivé"), archive["folder_id"])
        self.assertTrue(any(f["folder"]=="sentitems" for f in rows))
        self.assertIn("Empty", [f["path"] for f in ImapMailbox(self.db, IDENTITY).folders()])
        with self.assertRaises(MailError):
            self.client.list_messages("Work")
        self.peer.size = 0
        self.assertEqual(self.client.list_messages('A"B'), [])
        self.assertEqual(self.peer.calls, [("select", b'"A\\"B"')])
        self.assertIsNone(self.client.next_offset)

    def test_paged_summaries_and_cache(self):
        rows = self.client.list_messages("inbox", 2)
        self.assertEqual(self.peer.calls[-1][1], "3:4")
        self.assertEqual((self.client.total_count, self.client.next_offset), (4,2))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["received"], "2025-12-17T10:44:00Z")
        self.assertEqual(rows[0]["from_name"], "Jürgen")
        self.assertEqual(rows[0]["recipient_names"]["to"], {"lt@example.test":"Lee Turner"})
        self.assertFalse(rows[0]["is_read"])
        self.assertNotIn("body", rows[0])
        ids = [r["local_id"] for r in rows]
        tail = self.client.list_messages("inbox", 2, 2)
        self.assertIsNone(self.client.next_offset)
        self.assertTrue(all(m["local_id"] not in ids for m in tail))
        self.assertEqual(len(self.client.cache.search(subject="garcía", folder="inbox")),4)
        self.assertEqual(len(self.client.cache.search(subject="random")),0)
        cached = ImapMailbox(self.db, IDENTITY)
        self.assertEqual(len(cached.search(folder="inbox", unread_only=False)), 4)
        self.assertEqual(len(cached.list_messages("inbox", 2)), 2)
        self.assertEqual(self.client.list_messages("inbox", 2, 4), [])

    def test_mime_read_and_attachments(self):
        local = self.client.list_messages(limit=1)[0]["local_id"]
        msg = self.client.read(local)
        self.assertEqual(self.peer.calls[-1][1], "40")
        self.assertEqual(msg["body"].strip(),"plain text")
        self.assertEqual(msg["recipient_names"]["reply_to"], {"support@example.test":"Support"})
        self.assertEqual(msg["recipient_names"]["cc"], {"cc@example.test":"Sam"})
        self.assertEqual(msg["recipient_names"]["bcc"], {"bcc@example.test":"Blake"})
        attachment, = self.client.attachments(local)
        self.assertEqual(attachment["name"],"résumé.pdf")
        key = attachment["id"]
        self.assertEqual(self.client.cache.status()["files"],0)
        with self.assertRaises(MailError):
            self.client.read_attachment(local,"imap-file:"+"0"*64)
        before = list(self.peer.calls)
        self.assertEqual(self.client.download(local, key), b"012345")
        self.assertEqual(self.peer.calls, before)
        result = self.client.read_attachment(local,key,limit=3)
        self.assertEqual(base64.b64decode(result["data_base64"]), b"012")
        self.assertEqual(result["next_offset"],3)
        self.peer.flags = b"\\Seen"
        again = self.client.list_messages(limit=1)[0]
        self.assertEqual(again["local_id"], local)
        self.assertTrue(again["body_cached"])
        self.assertTrue(self.client.cache.read(local)["is_read"])
        self.assertEqual(self.client.cache.search(folder="inbox", unread_only=True), [])
        self.assertEqual(self.client.cache.download(local,key), b"012345")
        self.assertIsNone(self.client.cache.read_attachment(local,key,offset=3)["next_offset"])

    def test_uidvalidity_change_and_account_isolation(self):
        local = self.client.list_messages(limit=1)[0]["local_id"]
        other = ImapClient(self.db,"imap-account:"+"b"*32,self.peer)
        with self.assertRaises(MailError):
            other.read(local)
        self.peer.epoch = b"345"
        with self.assertRaises(MailError) as exc:
            self.client.read(local)
        self.assertEqual(exc.exception.code,"imap_stale_reference")
        self.assertEqual(self.peer.calls[-1][0],"select")
        self.assertNotEqual(self.client.list_messages(limit=1)[0]["local_id"], local)
        self.peer.epoch = b""
        with self.assertRaises(MailError):
            self.client.list_messages()

    def test_account_wide_server_search_paging(self):
        from exchange_mail import imap_tools
        hits = []
        page = dict(query="receipt", limit=3, detail="full")
        while True:
            data = imap_tools.call(self.client, "search_mail", page)
            self.assertLessEqual(len(data["result"]), 3)
            hits.extend(data["result"])
            cursor = data["coverage"]["next_offset"]
            if cursor is None:
                break
            self.assertEqual(cursor, len(hits))
            self.assertLess(cursor, 16)
            page["offset"] = cursor
        self.assertEqual(len(hits), 15)
        self.assertEqual(len({m["local_id"] for m in hits}), 15)
        self.assertEqual([m["folder"] for m in hits[:6]], ["inbox"]*3 + ["archive"]*3)
        self.assertEqual(data["coverage"]["total_count"], 15)
        self.assertEqual(data["coverage"]["folders_checked"], 5)
        self.assertFalse(data["coverage"]["partial"])

    def test_literal_search(self):
        hits = self.client.search("你好",subject='a"b',unread_only=True,limit=2)
        self.assertEqual(self.peer.calls[-2],("SEARCH","CHARSET","UTF-8","TEXT",'"你好"'.encode(),"SUBJECT",b'"a\\"b"',"UNSEEN"))
        self.assertEqual(self.peer.calls[-1][:2], ("FETCH","40,30"))
        self.assertEqual(self.client.next_offset,2)
        self.assertEqual(hits[0]["local_id"],self.client.list_messages(limit=1)[0]["local_id"])
        self.client.search("abc")
        self.assertEqual(self.peer.calls[-2], ("SEARCH", "TEXT", b'"abc"'))
        with self.assertRaises(MailError):
            self.client.search("x\r\n1 EXPUNGE")
        with self.assertRaises(MailError):
            self.client.search(folder="nonexistent")

    def test_html_fallback(self):
        text = b"Content-Type: text/html\r\n\r\n<b>Hi</b><script>danger</script>"
        result, _ = imap_mime.decode(text, "id", full=True)
        self.assertEqual(result["body"],"Hi")

    def test_missing_too_large_and_unexpected_messages(self):
        local = self.client.list_messages(limit=1)[0]["local_id"]
        with patch.object(self.peer, "uid", return_value=("OK",[None])), self.assertRaises(MailError) as exc:
            self.client.read(local)
        self.assertEqual(exc.exception.code,"message_not_found")
        with patch("exchange_mail.imap_client.MAX_MESSAGE", 10), self.assertRaises(MailError) as exc:
            self.client.read(local)
        self.assertEqual(exc.exception.code,"message_too_large")
        with patch.object(self.peer, "uid", return_value=self.peer._fetch([1],"BODY.PEEK[]")), self.assertRaises(MailError):
            self.client.read(local)
        self.assertNotIn("body",self.client.cache.read(local))

    def test_tool_read(self):
        row = imap_tools.call(self.client, "list_messages", {"limit":1})["result"][0]
        result = imap_tools.call(self.client, "read_message", {"local_id":row["local_id"]})["result"]
        self.assertEqual(result["body"].strip(),"plain text")

    def test_stdlib_wire_commands_and_literal_parsing(self):
        import imaplib
        import io

        class Scripted(imaplib.IMAP4):
            def open(self, *args):
                self.file = io.BytesIO(b"* PREAUTH ready\r\n")
                self.sent = []

            def send(self, data):
                tag, command = data.rstrip(b"\r\n").split(b" ", 1)
                self.sent.append(command)
                if command == b"CAPABILITY":
                    raw = b"* CAPABILITY IMAP4rev1\r\n"
                elif command == b'LIST "" *':
                    raw = b'* LIST (\\HasNoChildren) "/" "INBOX"\r\n'
                elif command == b'EXAMINE "INBOX"':
                    raw = b"* 1 EXISTS\r\n* OK [UIDVALIDITY 456] valid\r\n"
                elif command == b'UID SEARCH FROM "j@example.test"':
                    raw = b"* SEARCH 788\r\n"
                elif command.startswith(b"UID FETCH 788 ") and b"BODY.PEEK[" in command:
                    payload = message()
                    header = b"HEADER.FIELDS (SUBJECT FROM)" if b"HEADER" in command else b""
                    literal = payload.partition(b"\r\n\r\n")[0] + b"\r\n\r\n" if header else payload
                    raw = (b"* 1 FETCH (FLAGS () UID 788 BODY[" + header + b"]<0> {%d}\r\n" % len(literal)
                           + literal + b" RFC822.SIZE %d)\r\n" % len(payload))
                else:
                    raise AssertionError(command)
                self.file = io.BytesIO(raw + tag + b" OK done\r\n")

        connection = Scripted()
        client = ImapClient(self.db, IDENTITY, connection)
        row, = client.search(sender="j@example.test")
        record = client.read(row["local_id"])
        self.assertIn("plain text", record["body"])
        self.assertEqual(connection.sent.count(b'EXAMINE "INBOX"'), 2)

    def test_reference_links_and_attachment_search(self):
        mail = EmailMessage(policy=policy.SMTP)
        mail["Subject"] = "Test"
        mail.set_content("Readable text")
        mail.add_alternative('<a href="https://example.test/a">Open <b>here</b></a>'
                             '<a href="javascript:bad()">Unsafe</a><img src="https://example.test/pixel">'
                             '<script><a href="https://example.test/script">hidden</a></script>',
                             subtype="html")
        mail.add_attachment(b"test", maintype="application", subtype="pdf", filename="test.pdf")
        self.peer.raw = mail.as_bytes()
        one, = imap_tools.call(self.client, "search_mail", {"folder": "Inbox", "limit": 1,
                                                             "fields": ["email_id"]})["result"]
        ref = one["email_id"]
        self.assertRegex(ref, r"^imap1\.[a-f0-9]{64}\.123\.40$")
        local = dict(source="local", has_attachments=True)
        self.assertEqual(imap_tools.call(self.client, "search_mail", local)["result"], [])
        live = imap_tools.call(self.client, "read_message", {"email_id": ref})["result"]
        self.assertEqual(live["email_id"], ref)
        self.assertEqual(live["body"].strip(), "Readable text")
        self.assertNotIn("links", live)
        calls = len(self.peer.calls)
        saved = imap_tools.call(self.client.cache, "read_message",
                                dict(email_id=ref, source="local", include_links=True))["result"]
        self.assertEqual(saved["links"], [{"label": "Open here", "url": "https://example.test/a"}])
        cached, = imap_tools.call(self.client.cache, "search_mail", local)["result"]
        self.assertEqual(cached["local_id"], one["local_id"])
        self.assertEqual(calls, len(self.peer.calls))

    def test_html_link_budget(self):
        html = "".join(f'<a href="mailto:{i}@example.test">mail</a>' for i in range(51))
        raw = b"Content-Type: text/html\r\n\r\n" + html.encode()
        data, _ = imap_mime.decode(raw, "key", full=True)
        self.assertEqual(len(data["links"]), 50)
        self.assertTrue(data["links_truncated"])
        self.assertNotIn("mailto:", data["body"])

    def test_received_date_edges_paging_and_cache_parity(self):
        class Dates(Peer):
            dates = {10: b"08-Mar-2025 23:59:59 -0600", 20: b"09-Mar-2025 00:00:00 -0600",
                     30: b"10-Mar-2025 13:59:59 +0900", 40: b"10-Mar-2025 05:00:00 +0000"}

            def uid(self, command, *args):
                if command == "SEARCH":
                    self.calls.append((command, *args))
                    return "OK", [b"10 20 30 40"]
                if args[1] == "(UID INTERNALDATE)":
                    self.calls.append((command, *args))
                    return "OK", [b'%d (INTERNALDATE "%s" UID %d)' % (uid//10, self.dates[uid], uid)
                                  for uid in map(int, args[0].split(","))]
                return super().uid(command, *args)

            def _fetch(self, numbers, fields):
                status, rows = super()._fetch(numbers, fields)
                for index, row in enumerate(rows):
                    if isinstance(row, tuple):
                        prefix, body = row
                        stamp = self.dates[int(prefix.split()[0])*10]
                        rows[index] = prefix.replace(b"17-Dec-2025 05:44:00 -0500", stamp), body
                return status, rows

        peer = Dates()
        client = ImapClient(self.db, IDENTITY, peer)
        options = dict(folder="Inbox", received_after="2025-03-09", received_before="2025-03-10",
                       time_zone="America/Chicago", limit=1, fields=["email_id", "received"])
        page = imap_tools.call(client, "search_mail", options)
        self.assertEqual(page["coverage"]["total_count"], 2)
        self.assertEqual(page["coverage"]["next_offset"], 1)
        self.assertEqual(page["result"][0]["received"], "2025-03-10T04:59:59Z")
        self.assertIn(("SEARCH", "SINCE", "08-Mar-2025", "BEFORE", "12-Mar-2025"), peer.calls)
        tail = imap_tools.call(client, "search_mail", dict(options, offset=1))
        self.assertEqual(tail["result"][0]["received"], "2025-03-09T06:00:00Z")
        self.assertIsNone(tail["coverage"]["next_offset"])
        self.assertEqual(len(client.cache.search()), 2)
        client.list_messages()
        cached = imap_tools.call(client.cache, "search_mail", dict(options, source="local", limit=10))
        self.assertEqual(cached["result"], page["result"] + tail["result"])
        peer.dates[20] = b"broken date"
        with self.assertRaises(MailError):
            imap_tools.call(client, "search_mail", options)

    def test_large_date_filter_only_fetches_edge_timestamps(self):
        responses = [
            ("OK", [b" ".join(str(uid).encode() for uid in range(1, 205))]),
            ("OK", [b" ".join(str(uid).encode() for uid in range(3, 205))]),
            ("OK", [b'1 (UID 1 INTERNALDATE "31-Dec-2024 23:59:00 +0000")',
                    b'2 (UID 2 INTERNALDATE " 1-Jan-2025 00:00:00 +0000")']),
        ]
        with patch.object(self.peer, "uid", side_effect=responses) as request:
            rows = self.client.search("invoice", received_after="2025-01-01", time_zone="UTC", offset=203)
        self.assertEqual(rows, [])
        self.assertEqual(self.client.total_count, 203)
        self.assertEqual(request.call_args_list[0].args, ("SEARCH", "TEXT", b'"invoice"', "SINCE", "31-Dec-2024"))
        self.assertEqual(request.call_args_list[1].args, ("SEARCH", "TEXT", b'"invoice"', "SINCE", "03-Jan-2025"))
        self.assertEqual(request.call_args_list[2].args, ("FETCH", "1,2", "(UID INTERNALDATE)"))
