"""Gmail IMAP extension tests. All mailboxes are synthetic and local."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, gmail
from exchange_mail.cache import connect
from exchange_mail.imap_client import ImapClient, ImapMailbox, _records


IDENTITY = "imap-account:" + "d" * 32
MID = str(2**64 - 1)
THREAD = str(2**63 + 83)


class GmailPeer:
    def __init__(self):
        self.calls = []
        self.listing = [b'() "/" INBOX', b'(\\Noselect) "/" "[Gmail]"',
                        b'(\\All) "/" "[Gmail]/Tous les messages"', b'(\\Important) "/" Urgent',
                        b'(\\Flagged) "/" Favorites', b'(\\Trash) "/" Bin', b'(\\Junk) "/" Spam',
                        b'() "/" "Receipts"']
        self.labels = rb'(\Inbox \Important Receipts "Frais (&AOk-t&AOk-)" "UID 999 FLAGS (Bad)" "A \"quote\"")'
        self.folders = {b'"INBOX"': {5: MID}, b'"[Gmail]/Tous les messages"': {21: MID, 22: "12345678"},
                        b'"Receipts"': {51: MID}, b'"Spam"': {}, b'"Bin"': {}}
        self.thread = THREAD
        self.inject = None

    def capability(self):
        self.calls.append(("CAPABILITY",))
        return "OK", [b"IMAP4rev1 X-GM-EXT-1 UIDPLUS MOVE"]

    def list(self):
        return "OK", self.listing

    def select(self, folder, readonly):
        assert readonly
        self.calls.append(("EXAMINE", folder))
        self.selected = self.folders[folder]
        return "OK", [str(len(self.selected)).encode()]

    def response(self, name):
        assert name == "UIDVALIDITY"
        return name, [b"912"]

    def _fetch(self, selected, fields):
        assert gmail.FIELDS in fields
        expected = "BODY.PEEK[HEADER.FIELDS" if "HEADER" in fields else "BODY.PEEK[]"
        assert expected in fields
        rows = []
        for uid in selected:
            if uid not in self.selected:
                continue
            mid = self.inject or self.selected[uid]
            seq = sorted(self.selected).index(uid) + 1
            header = ("From: Team <team@example.test>\r\nSubject: Subject " + mid +
                      "\r\nMessage-ID: <" + mid + "@example.test>\r\n\r\n").encode()
            raw = header + b"body"
            payload = header if "HEADER" in fields else raw
            prefix = b"%d (UID %d FLAGS () RFC822.SIZE %d X-GM-THRID %s X-GM-LABELS " % (
                seq, uid, len(raw), self.thread.encode())
            prefix += self.labels + b' INTERNALDATE "15-Aug-2026 12:01:00 +0000" BODY[] {%d}' % len(payload)
            rows.extend([(prefix, payload), b" X-GM-MSGID " + mid.encode() + b")"])
        return "OK", rows or [None]

    def fetch(self, span, fields):
        self.calls.append(("FETCH", span, fields))
        low, high = map(int, span.split(":"))
        return self._fetch(sorted(self.selected)[low-1:high], fields)

    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == "SEARCH":
            matches = self.selected
            if args[0] == "X-GM-MSGID":
                matches = [uid for uid, mid in matches.items() if mid == args[1]]
            return "OK", [b" ".join(str(uid).encode() for uid in matches)]
        assert command == "FETCH"
        return self._fetch(map(int, args[0].split(",")), args[1])


class GmailClientTest(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = connect(Path(tmp.name))
        self.addCleanup(self.db.close)
        self.peer = GmailPeer()
        self.client = ImapClient(self.db, IDENTITY, self.peer, provider="gmail")

    def test_capability_required_and_special_use_aliases(self):
        with patch.object(self.peer, "capability", return_value=("OK", [b"IMAP4rev1"])):
            with self.assertRaises(MailError) as exc:
                ImapClient(self.db, IDENTITY, self.peer, provider="gmail")
            self.assertEqual(exc.exception.code, "unsupported_imap_operation")
        self.client.folders()
        box = self.client.cache
        self.assertEqual(box.resolve_folder("all"), box.resolve_folder("archive"))
        self.assertEqual(box.resolve_folder("starred"), box.resolve_folder("Favorites"))
        self.assertEqual(box.resolve_folder("important"), box.resolve_folder("Urgent"))
        self.assertIn("X-GM-EXT-1".encode(), self.client.capabilities())
        self.assertEqual(self.peer.calls.count(("CAPABILITY",)), 1)
        self.assertNotIn("X-GM-", ImapClient(self.db, IDENTITY, self.peer).header_fields())

    def test_labels_cannot_impersonate_protocol_fields(self):
        item, = self.client.list_messages()
        self.assertEqual(item["gmail_message_id"], MID)
        self.assertEqual(item["gmail_thread_id"], THREAD)
        self.assertEqual(item["categories"], ["Receipts", "Frais (été)", "UID 999 FLAGS (Bad)", 'A "quote"'])
        self.assertEqual(item["gmail_labels"][:2], [r"\Inbox", r"\Important"])
        self.assertFalse(item["is_read"])
        self.assertTrue(item["id"].endswith(":912:5"))
        self.assertEqual(self.client.reference(item["local_id"])["email_id"], item["email_id"])
        self.assertEqual(gmail.parse_reference(item["email_id"], IDENTITY), MID)
        self.assertEqual(self.client.read(item["local_id"])["gmail_thread_id"], THREAD)
        self.peer.labels = b"()"
        self.assertEqual(self.client.read(item["local_id"])["categories"], [])

    def test_literal_labels_and_utf7(self):
        ulabel = "Work/本棚 & Café"
        encoded = gmail.encode_label(ulabel)
        self.assertEqual(gmail.decode_label(encoded), ulabel)
        rows = [(b"1 (X-GM-LABELS (\\Inbox {%d}" % len(encoded), encoded),
                (b') UID 7 FLAGS () RFC822.SIZE 2 X-GM-THRID 8 BODY[] {2}', b"Hi"),
                b" X-GM-MSGID 9)"]
        record, = _records(rows)
        self.assertEqual(record[-1], b"Hi")
        self.assertEqual(record.gmail["categories"], [ulabel])
        for label in ("", "a\nb"):
            with self.assertRaises(MailError):
                gmail.encode_label(label)

    def test_raw_and_extra_criteria(self):
        query = 'from:team@example.test "report" after:2025/1/1'
        result = self.client.search(query, folder="all", sender="team", subject="Subject", unread_only=True,
                                    has_attachments=True, limit=1)
        self.assertIn(("EXAMINE", b'"[Gmail]/Tous les messages"'), self.peer.calls)
        self.assertIn(("SEARCH", "X-GM-RAW", b'"from:team@example.test \\"report\\" after:2025/1/1"',
                       "FROM", b'"team"', "SUBJECT", b'"Subject"', "X-GM-RAW", b'"has:attachment"', "UNSEEN"),
                      self.peer.calls)
        self.assertEqual(self.client.next_offset, 1)
        self.assertEqual(result[0]["gmail_message_id"], "12345678")
        with self.assertRaises(MailError):
            self.client.search("in:inbox\r\nUID STORE 1")

    def test_stable_reference_after_archive_and_trash(self):
        first, = self.client.list_messages()
        legacy = "imap1." + first["id"][len("imap-folder:"):].replace(":", ".")
        self.assertEqual(self.client.read(legacy)["email_id"], first["email_id"])
        self.peer.folders[b'"INBOX"'].clear()
        with self.assertRaises(MailError):
            self.client.read(legacy)
        archived = self.client.read(first["email_id"])
        self.assertEqual(archived["folder"], "allmail")
        self.assertEqual(archived["body"], "body")
        self.assertNotEqual(archived["local_id"], first["local_id"])
        self.peer.folders[b'"[Gmail]/Tous les messages"'].pop(21)
        self.peer.folders[b'"Bin"'][31] = MID
        deleted = self.client.read(first["email_id"])
        self.assertEqual(deleted["folder"], "deleteditems")
        self.assertEqual(deleted["email_id"], archived["email_id"])
        offline = ImapMailbox(self.db, IDENTITY, provider="gmail")
        self.assertEqual(offline.read(deleted["email_id"])["body"], "body")
        self.assertEqual(offline.read(legacy)["email_id"], first["email_id"])

    def test_dedup_before_paging_and_one_label_scope(self):
        first, = self.client.list_messages()
        self.client.list_messages("allmail")
        self.client.list_messages("Receipts")
        thread = self.client.thread(first["local_id"])
        self.assertCountEqual([r["gmail_message_id"] for r in thread], [MID, "12345678"])
        for index, row in enumerate(thread):
            self.assertEqual(self.client.thread(first["local_id"], limit=1, offset=index), [row])
        self.assertEqual(len(self.client.cache.search()), 2)
        self.assertEqual(len(self.client.cache.search(folder="Receipts")), 1)
        cached = self.client.cache.search(subject="Subject")
        self.assertEqual(len(cached), 2)

    def test_invalid_ids_and_mismatched_readback(self):
        ref = gmail.reference(IDENTITY, MID)
        for value in (ref + "0", ref + "\r", ref.replace(MID, "0"), ref.replace(MID, str(2**64)),
                      gmail.reference("imap-account:" + "b"*32, MID)):
            with self.assertRaises(MailError):
                self.client.read(value)
        self.assertEqual(self.peer.calls, [("CAPABILITY",)])
        self.peer.inject = "515"
        with self.assertRaises(MailError):
            self.client.read(ref)
        self.peer.inject = str(2**64)
        with self.assertRaises(MailError):
            self.client.list_messages()
        self.peer.inject = None
        self.peer.labels = b'("broken)'
        with self.assertRaises(MailError):
            self.client.list_messages()
        self.assertEqual(self.client.cache.search(), [])

    def test_uid_reuse_without_epoch_rotation_is_rejected(self):
        row, = self.client.list_messages()
        self.peer.inject = "999"
        with self.assertRaises(MailError):
            self.client.read(row["local_id"])
        self.assertEqual(self.client.cache.read(row["local_id"])["gmail_message_id"], MID)

    def test_hidden_all_mail_never_uses_similarly_named_label(self):
        self.peer.listing = [b'() "/" INBOX', b'() "/" All']
        with self.assertRaises(MailError) as exc:
            self.client.search("test", folder="all")
        self.assertEqual(exc.exception.code, "folder_not_discovered")
        self.assertEqual(self.client.read(gmail.reference(IDENTITY, MID))["folder"], "inbox")

    def test_live_thread_uses_observed_id_and_all_mail_before_paging(self):
        source, = self.client.list_messages()
        local = source["local_id"]
        first, = self.client.live_thread(local, limit=1)
        self.assertIn(("EXAMINE", b'"[Gmail]/Tous les messages"'), self.peer.calls)
        self.assertIn(("SEARCH", "X-GM-THRID", THREAD), self.peer.calls)
        self.assertEqual((self.client.total_count, self.client.next_offset), (2, 1))
        last, = self.client.live_thread(local, limit=1, offset=self.client.next_offset)
        self.assertNotEqual(first["gmail_message_id"], last["gmail_message_id"])
        self.assertEqual(last["email_id"], source["email_id"])
        self.assertIsNone(self.client.next_offset)
        self.assertEqual(len(self.client.thread(local)), 2)
        self.assertEqual(self.client.live_thread(local, offset=2), [])

    def test_live_thread_rejects_mismatch_without_caching_foreign_messages(self):
        source, = self.client.list_messages()
        local = source["local_id"]
        untouched = len(self.peer.calls)
        other = ImapClient(self.db, "imap-account:"+"e"*32, self.peer, provider="gmail")
        with self.assertRaises(MailError):
            other.live_thread(local)
        for options in (dict(local_id=True), dict(local_id=local, offset=-1), dict(local_id=local, limit=101)):
            with self.assertRaises(MailError):
                self.client.live_thread(**options)
        self.assertEqual(len(self.peer.calls), untouched + 1)
        self.peer.thread = "9999"
        with self.assertRaises(MailError) as exc:
            self.client.live_thread(local)
        self.assertEqual(exc.exception.code, "imap_invalid_response")
        self.assertEqual(self.client.cache.search(folder="allmail"), [])
        self.assertEqual(self.client.thread(local)[0]["gmail_thread_id"], THREAD)
