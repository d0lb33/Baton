import base64
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import mail_cli
from test_mail import database_text
from exchange_mail import MailError, hx, hx_flows, hx_frames
from exchange_mail.cache import HX_SNAPSHOT, Mailbox, hx_account, connect, open_hx_snapshot


def element(page, tag, contents):
    return bytes((0, page, 64 | tag)) + contents + b"\1"


def text(value):
    data = value.encode()
    return b"\xc1" + bytes([len(data)]) + data + b"\0"


def record(key=b"a", body=True, version=7, detail_key=None):
    def item(value):
        return element(21, 27, b"\xc3\x01" + value)
    summary = (item(key) + element(0, 51, text("Résumé")) + element(0, 52, text("Short"))
               + element(64, 18, text("IPM.Note"))
               + element(0, 63, element(0, 58, element(0, 59, text("a@example.org"))))
               + element(0, 53, b"\xc2" + hx._length(621355968000000000)))
    content = element(30, 30, bytes([194, version]))
    if body:
        content += element(2, 29, text("<head><style>hide</style></head><p>Body &amp; text</p>"))
    details = item(detail_key or key) + element(30, 22, content)
    return element(18, 56, element(13, 34, summary) + element(18, 57, details))


def document(*records):
    return hx.HEADER + element(13, 31, b"".join(records))


def stream(*docs):
    return b"".join(len(d).to_bytes(4, "little") + d for d in docs)


def binary(data):
    return b"\xc3" + hx._length(len(data)) + data


def envelope(number=1, family="sync"):
    values = [(6, 0), (7, 1), (8, family), (13, 2), (15, number), (37, 3)]
    fields = b"".join(element(255, k, text(v) if isinstance(v, str) else b"\xc2" + hx._length(v))
                      for k, v in values)
    return hx.HEADER + element(255, 5, fields)


def reply_envelope(request, status=0):
    return request[:-1] + element(255, 11, b"\xc2" + hx._length(status)) + b"\x01"


def with_file(file_id=b"att", detail_key=None):
    meta = (element(21, 27, binary(file_id)) + element(0, 36, text("../test.txt"))
            + element(0, 8, text("text/plain")) + element(3, 35, b"\xc2\x06")
            + element(0, 38, b"\xc2\x00"))
    item = record(detail_key=detail_key)
    return document(item[:-2] + element(0, 35, meta) + item[-2:])


def transfer(offset, data, file_id=b"att", total=6, size=None):
    def number(page, tag, value):
        return element(page, tag, b"\xc2" + hx._length(value))
    part = (element(21, 27, binary(file_id)) + element(0, 37, binary(data))
            + number(3, 5, offset) + number(3, 35, total)
            + number(25, 57, len(data) if size is None else size))
    return hx.HEADER + element(2, 34, element(0, 35, part))


def search_results(*classes):
    records = []
    for i, code in enumerate(classes):
        parent = element(21, 27, b"\xc3\x01p") if code is not None else b""
        folder = element(1, 21, parent + element(0, 8, bytes([194, code or 1])))
        item = element(21, 27, b"\xc3\x01" + bytes([i]))
        fields = item + folder + element(0, 51, text("Test")) + element(0, 52, text("Preview"))
        records.append(element(20, 54, element(13, 34, fields)))
    return hx.HEADER + element(32, 36, element(32, 38, element(32, 39, b"".join(records))))


class CodecTests(unittest.TestCase):
    def test_reply(self):
        a, b = hx.messages(document(record(), record(b"b", False)))
        self.assertEqual(a["received"], "1970-01-01T00:00:00Z")
        self.assertEqual(a["subject"], "Résumé")
        self.assertEqual(a["from"], "a@example.org")
        self.assertEqual(a["body"], "Body & text")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(b["preview"], "Short")
        self.assertNotIn("body", b)
        self.assertNotIn("body", hx.messages(document(record(detail_key=b"x")))[0])

    def test_summaries(self):
        for root, child in [((13, 32), (13, 34)), ((9, 56), (0, 49))]:
            fields = element(21, 27, b"\xc3\x01a") + element(0, 51, b"\x03Subject\x00")
            reply = hx.HEADER + element(*root, element(*child, fields))
            msg, = hx.messages(reply)
            self.assertEqual(msg["subject"], "Subject")
            self.assertNotIn("body", msg)

    def test_truncation_and_bad_length(self):
        doc = document(record())
        for i in range(len(doc)):
            with self.assertRaises(ValueError):
                hx.messages(doc[:i])
        for invalid in [doc + b"x", doc.replace(b"\xc1\x05Short", b"\xc1\x04Short"),
                        hx.HEADER + b"\x45\xc2" + b"\xff" * 11]:
            with self.assertRaises(ValueError):
                hx.messages(invalid)
        for broken in [b"x", stream(doc)[:-1], bytes(4), b"\xff" * 4]:
            with self.assertRaises(ValueError):
                list(hx._documents(io.BytesIO(broken)))

    def test_draft_encoding(self):
        doc = hx.draft_content("ñ", "<hello> & " + "é" * 100)
        self.assertTrue(doc.startswith(hx.HEADER + b"\x00\x02\x4b\x00\x00\x73\x03\xc3\xb1\0\x01\x65\xc1"))
        values = {p: v for p, v in hx._fields(doc) if v is not None}
        self.assertEqual(values["2.11/0.51"], "ñ")
        html = values["2.11/0.37"]
        self.assertIn("font-family:Aptos,Arial,Helvetica,sans-serif;font-size:12pt", html)
        self.assertIn("&lt;hello&gt; &amp; " + "é" * 100, html)
        self.assertNotIn("<pre>", html)
        self.assertEqual(hx._length(128), b"\x81\0")
        with self.assertRaises(MailError):
            hx.draft_content("no\0", "text")

    def test_addon_only_for_message_responses(self):
        env = envelope()
        doc = document(record())
        req = SimpleNamespace(host="outlook.office.com", path="/outlookservice/servicechannel.hxs?private",
                              get_content=lambda strict: hx_frames.request(env, document()))
        res = SimpleNamespace(status_code=200, get_content=lambda strict: hx_frames.pack(reply_envelope(env), doc))
        flow = SimpleNamespace(request=req, response=res)
        with patch.object(hx_flows.sys, "stdout") as out:
            out.isatty.return_value = False
            hx_flows.response(flow)
            out.buffer.write.assert_called_once_with(stream(doc))
            out.buffer.write.reset_mock()
            req.get_content = lambda strict: hx_frames.request(envelope(2), document())
            hx_flows.response(flow)
            req.get_content = lambda strict: hx_frames.request(env, document())
            req.host = "unrelated.example"
            hx_flows.response(flow)
            req.host = "outlook.office.com"
            req.path = "/login"
            hx_flows.response(flow)
            out.buffer.write.assert_called_once_with(bytes(4))
        other = hx_frames.pack(env, hx.HEADER + element(26, 10, b""))
        self.assertIsNone(hx_flows.application_document(other))
        file = transfer(0, b"abcdef")
        self.assertEqual(hx_flows.application_document(hx_frames.pack(env, file)), file)

    def test_frame_lengths_are_independently_checked(self):
        envelope = hx.HEADER + element(255, 5, text("private"))
        doc = document(record())
        frame = hx_frames.pack(envelope, doc)
        self.assertEqual(hx_frames.split(frame), (envelope, doc))
        request = hx_frames.request(envelope, doc)
        self.assertEqual(request, b"\x13~StartOutlookFrame~" + frame + b"\x11~EndOutlookFrame~")
        self.assertEqual(hx_frames.split_request(request), (envelope, doc))
        for invalid in (frame, request[1:], request[:-1], request.replace(b"Start", b"Other")):
            with self.assertRaises(ValueError):
                hx_frames.split_request(invalid)
        for i, expected in enumerate([len(envelope), len(doc), len(envelope) + len(doc)]):
            self.assertEqual(int.from_bytes(frame[4*i:4*i+4], "little"), expected)
        for i in range(12):
            changed = bytearray(frame)
            changed[i] ^= 1
            self.assertIsNone(hx_flows.application_document(bytes(changed)))
        for invalid in [frame[:-1], frame + b"!", frame[4:], frame.replace(b"\xff\x45", b"\xff\x46")]:
            with self.assertRaises(ValueError):
                hx_frames.split(invalid)


class HxCliTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.enter_patch(patch.object(mail_cli, "connect", side_effect=lambda: connect(self.path)))
        self.enter_patch(patch.object(mail_cli.auth, "session", side_effect=AssertionError))
        self.enter_patch(patch.object(mail_cli, "open_session", side_effect=AssertionError))
        self.proc = self.enter_patch(patch.object(hx.subprocess, "Popen")).return_value.__enter__.return_value
        self.proc.wait.return_value = 0

    def enter_patch(self, mock):
        value = mock.start()
        self.addCleanup(mock.stop)
        return value

    def run_cli(self, *args):
        buf = io.StringIO()
        with patch("sys.argv", ["./mail", "--json", *args]), redirect_stdout(buf):
            mail_cli.main()
        return json.loads(buf.getvalue())

    def test_import_isolation_and_repeat_updates(self):
        with self.db:
            other = Mailbox(self.db, hx_account("other"))._store("inbox", {"id": "other"})
        for version, has_body in [(7, True), (8, False)]:
            self.proc.stdout = io.BytesIO(stream(document(record()), document(record(body=False, version=version))))
            result = self.run_cli("--hx", "import", "fake.flows")
            self.assertEqual(result["source"], HX_SNAPSHOT)
            self.assertEqual(result["result"]["messages"], 1)
            listing, = self.run_cli("--hx", "list", "all")["result"]
            self.assertEqual(listing["body_cached"], has_body)
            msg = self.run_cli("--hx", "read", str(listing["local_id"]))["result"]
            self.assertEqual("body" in msg, has_body)
            self.assertNotIn("_body_version", msg)
        self.assertEqual(Mailbox(self.db, hx_account("other")).read(other)["id"], "other")
        for broken in (b"", stream(document(record()), b"truncated"), stream(document(record())) + bytes(4)):
            self.proc.stdout = io.BytesIO(broken)
            with self.assertRaises(MailError):
                self.run_cli("--hx", "import", "broken.flows")
            self.assertEqual(self.run_cli("--hx", "status")["result"]["messages"], 1)

    def test_folder_scoped_search_items(self):
        doc = search_results(1, 2, 3, 8, None)
        self.assertTrue(doc.startswith(hx_flows.ROOTS, len(hx.HEADER)))
        self.proc.stdout = io.BytesIO(stream(doc))
        self.assertEqual(self.run_cli("--hx", "import", "search.flows")["result"]["inbox"], 1)
        counts = self.run_cli("--hx", "status")["result"]["folders"]
        self.assertEqual(counts, {"inbox": 1, "drafts": 1, "sentitems": 1, "unknown": 2})
        for folder in ("inbox", "drafts", "sentitems"):
            command = [folder] if folder != "sentitems" else ["list", folder]
            row, = self.run_cli("--hx", *command)["result"]
            self.assertEqual(row["folder"], folder)
            self.assertEqual(row["preview"], "Preview")
            self.assertFalse(row["body_cached"])
        self.assertEqual(len(self.run_cli("--hx", "list", "all")["result"]), 5)

    def test_custom_folder_ids_and_tool_commands(self):
        first = search_results(8)
        second = first.replace(binary(b"p"), binary(b"q")).replace(binary(b"\x00"), binary(b"z"))
        self.proc.stdout = io.BytesIO(stream(first, second, with_file()))
        self.run_cli("--hx", "import", "folder.flows")
        folders = self.run_cli("--hx", "folders")["result"]
        ids = {f["folder_id"] for f in folders if f["folder_id"]}
        self.assertEqual(len(ids), 2)
        for folder in ids:
            msg, = self.run_cli("--hx", "list", folder)["result"]
            self.assertEqual(msg["folder_id"], folder)
            self.assertEqual(self.run_cli("--hx", "search", "--folder", folder)["result"], [msg])
        tools = self.run_cli("--hx", "tools")["result"]
        self.assertEqual({t["name"] for t in tools}, {"list_folders", "list_thread", "search_mail",
                                                     "read_message", "list_attachments", "read_attachment"})
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        with patch("sys.stdin", io.StringIO('{"query":"Résumé"}')):
            item, = self.run_cli("--hx", "call", "search_mail")["result"]
        args = {"local_id": item["local_id"], "limit": 4}
        with patch("sys.stdin", io.StringIO(json.dumps(args))):
            page = self.run_cli("--hx", "call", "read_message")
        self.assertEqual(page["source"], HX_SNAPSHOT)
        self.assertEqual(page["result"]["body"], "Body")
        self.assertEqual(page["result"]["next_offset"], 4)
        for name, data in [("create_draft", "{}"), ("move_message", "{}"),
                           ("read_message", '{"local_id":true}'), ("search_mail", '{"extra":true}'),
                           ("list_folders", "[]"), ("search_mail", "{")]:
            with patch("sys.stdin", io.StringIO(data)), self.assertRaises(MailError):
                self.run_cli("--hx", "call", name)
        with self.assertRaises(MailError):
            self.run_cli("import", "unexpected.flows")

    def test_threads_use_only_exact_conversation_references(self):
        def conversation(key, thread):
            fields = (element(21, 39, binary(thread))
                      + element(2, 51, b"\xc2" + hx._length(621355968000000000))
                      + element(0, 54, b"\xc2" + hx._length(621355968010000000)))
            marker = element(0, 51, text("Résumé"))
            return record(key).replace(marker, fields + marker)
        doc = document(conversation(b"a", b"private-thread"), conversation(b"b", b"other"),
                       conversation(b"c", b"private-thread"), record(b"d"))
        self.proc.stdout = io.BytesIO(stream(doc))
        self.run_cli("--hx", "import", "threads.flows")
        no_thread, newest, unrelated, first = self.run_cli("--hx", "list", "all")["result"]
        rows = self.run_cli("--hx", "thread", str(first["local_id"]))["result"]
        self.assertEqual(rows, [newest, first])
        self.assertEqual(first["sent"], "1970-01-01T00:00:00Z")
        self.assertEqual(first["modified"], "1970-01-01T00:00:01Z")
        self.assertNotIn("private-thread", database_text(self.db))
        with patch("sys.stdin", io.StringIO(json.dumps({"local_id": newest["local_id"], "offset": 1}))):
            self.assertEqual(self.run_cli("--hx", "call", "list_thread")["result"], [first])
        with self.assertRaises(MailError) as exc:
            self.run_cli("--hx", "thread", str(no_thread["local_id"]))
        self.assertEqual(exc.exception.code, "thread_unavailable")

    def test_preview_is_local_and_exclusive(self):
        path = self.path / "draft.wbxml"
        args = ["draft", "--subject", "test", "--body", "text", "--preview", str(path)]
        result = self.run_cli("--hx", *args)
        self.assertFalse(result["result"]["saved_to_exchange"])
        self.assertEqual(path.read_bytes(), hx.draft_content("test", "text"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for bad in [["--hx", *args], args, ["--hx", *args[:-2]], ["--hx", "list", "junkemail"],
                    ["--hx", *args, "--to", "test@example.org"], ["--hx", "sync"]]:
            with self.assertRaises(MailError):
                self.run_cli(*bad)

    def test_attachment_round_trip(self):
        self.proc.stdout = io.BytesIO(stream(transfer(3, b"def"), with_file(),
                                             transfer(0, b"abc"), transfer(0, b"abc")))
        result = self.run_cli("--hx", "import", "attachment.flows")["result"]
        self.assertEqual((result["attachments"], result["files"]), (1, 1))
        item, = self.run_cli("--hx", "list", "all")["result"]
        mid = str(item["local_id"])
        info, = self.run_cli("--hx", "attachments", mid)["result"]
        request = {"local_id": int(mid), "attachment_id": info["id"], "limit": 3}
        with patch("sys.stdin", io.StringIO(json.dumps(request))):
            page = self.run_cli("--hx", "call", "read_attachment")["result"]
        self.assertEqual((page["data_base64"], page["next_offset"]), ("YWJj", 3))
        self.assertEqual((info["size"], info["cached"], info["index"]), (6, True, 1))
        self.assertEqual(Mailbox(self.db, HX_SNAPSHOT).download(int(mid), info["id"]), b"abcdef")
        row, = self.run_cli("--hx", "transfers")["result"]
        self.assertEqual(row["message"], int(mid))
        path, = self.run_cli("--hx", "download", mid, "1", "--dir", str(self.path))["result"]
        self.assertEqual(Path(path), self.path / "test.txt")
        self.assertEqual(Path(path).read_bytes(), b"abcdef")
        self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(MailError):
            self.run_cli("--hx", "download", mid, "1", "--dir", str(self.path))
        self.assertNotIn("attachments", hx.messages(with_file(detail_key=b"z"))[0])

    def test_invalid_attachment_ranges_are_never_available(self):
        for docs in [[transfer(1, b"bcdef")], [transfer(0, b"abcd"), transfer(3, b"def")],
                     [transfer(0, b"abc"), transfer(3, b"def", total=7)],
                     [transfer(0, b"abcdef", size=7)], [transfer(0, b"abcdefg")],
                     [transfer(0, b"abcdef"), transfer(0, b"ghijkl")],
                     [transfer(0, b"abcdef", file_id=b"other")], [transfer(0, b"abc", total=4)]]:
            self.proc.stdout = io.BytesIO(stream(with_file(), *docs))
            res = self.run_cli("--hx", "import", "bad.flows")["result"]
            self.assertEqual(res["files"], 0)
            item, = self.run_cli("--hx", "list", "all")["result"]
            with self.assertRaises(MailError) as err:
                self.run_cli("--hx", "download", str(item["local_id"]), "--dir", str(self.path))
            self.assertEqual(err.exception.code, "attachment_not_cached")

    def test_authoritative_transfer_length_and_attachment_identity(self):
        content = bytes(range(71))
        msg = with_file().replace(b"\xc2\x06", b"\xc2\x82\x21")
        self.proc.stdout = io.BytesIO(stream(msg, transfer(0, content, total=71)))
        self.run_cli("--hx", "import", "self-test.flows")
        item, = self.run_cli("--hx", "list", "all")["result"]
        file, = self.run_cli("--hx", "attachments", str(item["local_id"]))["result"]
        self.assertEqual((file["reported_size"], file["size"], file["cached"]), (289, 71, True))
        self.assertEqual(Mailbox(self.db, HX_SNAPSHOT).download(item["local_id"], file["id"]), content)

    def test_json_and_library_search_and_bounded_attachment_pages(self):
        self.proc.stdout = io.BytesIO(stream(with_file(), transfer(0, b"abcdef"), search_results(1)))
        self.run_cli("--hx", "import", "fixture.flows")
        cli, = self.run_cli("--hx", "search", "TEST.TXT", "--from", "EXAMPLE.ORG",
                            "--has-attachments")["result"]
        local = cli["local_id"]
        with open_hx_snapshot(self.path) as box:
            self.assertEqual(box.status(), self.run_cli("--hx", "status")["result"])
            self.assertEqual(box.search("résumé"), [cli])
            self.assertEqual(box.search("Body & Text"), [cli])
            self.assertEqual(box.search("Preview"), box.list_messages("inbox", 1))
            self.assertEqual(box.search("%_"), [])
            self.assertEqual(box.search("test", sender="wrong"), [])
            item, = box.attachments(local)
            parts = []
            offset = 0
            while offset is not None:
                part = box.read_attachment(local, item["id"], offset=offset, limit=4)
                self.assertEqual(part, self.run_cli("--hx", "read-attachment", str(local), item["id"],
                                                  "--offset", str(offset), "--limit", "4")["result"])
                parts.append(base64.b64decode(part["data_base64"], validate=True))
                offset = part["next_offset"]
            self.assertEqual(parts, [b"abcd", b"ef"])
            other = box.list_messages("inbox", 1)[0]
            with self.assertRaises(MailError) as error:
                box.read_attachment(other["local_id"], item["id"])
            self.assertEqual(error.exception.as_dict()["error"], "attachment_not_found")
            for off, limit in [(-1, 1), (7, 1), (0, 0), (0, 65537)]:
                with self.assertRaises(MailError) as error:
                    box.read_attachment(local, item["id"], offset=off, limit=limit)
                self.assertEqual(error.exception.code, "invalid_page")

    def test_merge_files_across_captures_and_prevent_conflicts(self):
        self.proc.stdout = io.BytesIO(stream(with_file(), search_results(1)))
        self.run_cli("--hx", "import", "a.flows")
        self.proc.stdout = io.BytesIO(stream(transfer(0, b"abcdef"), transfer(0, b"ghijkl", b"orphan")))
        self.run_cli("--hx", "import", "--merge", "--include-unlinked", "b.flows")
        linked, unlinked = self.run_cli("--hx", "transfers")["result"]
        self.assertIsNone(unlinked["message"])
        self.assertIsNotNone(linked["message"])
        path, = self.run_cli("--hx", "download", "--transfer", str(unlinked["id"]),
                             "--dir", str(self.path))["result"]
        self.assertEqual(Path(path).read_bytes(), b"ghijkl")
        self.proc.stdout = io.BytesIO(stream(search_results(2), transfer(0, b"bogus!")))
        with self.assertRaises(MailError):
            self.run_cli("--hx", "import", "--merge", "conflict.flows")
        self.assertEqual(len(self.run_cli("--hx", "inbox")["result"]), 1)
        self.assertEqual(Mailbox(self.db, HX_SNAPSHOT).transfer(linked["id"]), b"abcdef")
        with self.assertRaises(MailError):
            Mailbox(self.db, hx_account("other")).transfer(linked["id"])
