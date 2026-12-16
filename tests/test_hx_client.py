"""Synthetic Hx application peer. No mailbox, HTTP or credentials involved."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_mail import database_text
from exchange_mail import MailError, hx, hx_wire
from exchange_mail.cache import connect, HX_SNAPSHOT, Mailbox
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from exchange_mail.hx_channel import HxChannel
from exchange_mail import hx_frames
from test_hx import envelope
from test_hx import reply_envelope, binary, document, element, text, transfer


def details(item=b"item-key", parent=b"inbox-key", code=1, *, subject="Mail", body="Body",
            file=None, detail_id=None, categories=()):
    def ref(value):
        return element(21, 27, binary(value))
    folder = element(1, 21, ref(parent) + element(0, 8, bytes([194, code])))
    summary = ref(item) + folder + element(0, 51, text(subject))
    summary += b"".join(element(5, 12, text(name)) for name in categories)
    content = ref(detail_id or item)
    if body is not None:
        content += element(30, 22, element(2, 29, text("<pre>" + body + "</pre>")))
    if file:
        content += element(0, 35, ref(file) + element(0, 36, text("test.txt"))
                           + element(3, 35, b"\xc2\x06"))
    return document(element(18, 56, element(13, 34, summary) + element(18, 57, content)))


def with_files(*keys):
    doc = details()
    meta = b"".join(element(0, 35, element(21, 27, binary(key))
                            + element(0, 36, text(f"file-{i}.txt"))
                            + element(3, 35, b"\xc2\x06")) for i, key in enumerate(keys))
    return doc[:-3] + meta + doc[-3:]


def group(*chunks):
    return hx.HEADER + element(2, 34, b"".join(chunk[len(hx.HEADER)+3:-1] for chunk in chunks))


def ack(item=b"new", *, other=None, status=0):
    statuses = b"".join(element(p, t, element(0, 8, bytes([194, status])))
                        for p, t in ((2, 18), (0, 6), (13, 40), (18, 49)))
    refs = element(21, 45, binary(item)) + element(21, 33, binary(other or item))
    return hx.HEADER + element(2, 6, statuses + refs)


def draft(subject="", body=""):
    return details(b"new", b"drafts-key", 2, subject=subject, body=body)


def scalars(doc):
    return [(path, value) for path, value in hx._fields(doc) if value is not None]


class SessionTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = connect(Path(tmp.name))
        self.addCleanup(self.db.close)
        self.peer = Mock()
        self.options = hx_wire.FetchOptions("f21", "f22", tuple(bytes([i])*16 for i in range(9)))
        self.client = HxClient(self.db, "account", self.peer, self.options)
        self.cache = self.client.cache

    def assert_code(self, code, method, *args, **kwargs):
        with self.assertRaises(MailError) as exc:
            method(*args, **kwargs)
        self.assertEqual(exc.exception.code, code)
        self.assertNotIn("secret", str(exc.exception))

    def requests(self):
        return [args[0][0] for args in self.peer.call_args_list]

    def test_session_identity_and_account_boundaries(self):
        local, = self.client.ingest(details(file=b"secret-file"))
        self.peer.return_value = details(file=b"secret-file")
        msg = self.client.read(local)
        self.assertEqual(msg["body"], "Body")
        self.assertEqual(scalars(self.requests()[0])[:3], [
            ("13.31/18.10/21.27", b"item-key"), ("13.31/18.10/30.28", 0),
            ("13.31/18.10/30.29", 0)])
        for value in ("secret-file", "item-key", "inbox-key"):
            self.assertNotIn(value, json.dumps(msg))
            self.assertNotIn(value, database_text(self.db))
        self.assertFalse(Mailbox(self.db, HX_SNAPSHOT).search())
        other = HxClient(self.db, "other", self.peer, self.options)
        self.assertFalse(other.cache.search())
        self.assert_code("hx_reference_required", other.read, local)
        fresh = HxClient(self.db, "account", self.peer, self.options)
        self.assertEqual(fresh.cache.read(local), msg)
        self.assert_code("hx_reference_required", fresh.read, local)
        self.assertEqual(fresh.ingest(details()), [local])

    def test_malformed_or_unrelated_replies_do_not_update_cache(self):
        local, = self.client.ingest(details())
        for bad in (details(b"wrong"), details(detail_id=b"other"), details()[:-1], ack(),
                    details() + details(), None):
            self.peer.return_value = bad
            self.assert_code("invalid_hx_reply", self.client.read, local)
            self.assertEqual(self.cache.read(local)["body"], "Body")
        self.peer.side_effect = OSError("secret channel details")
        self.assert_code("hx_channel_error", self.client.read, local)

    def prepare_move(self):
        local, = self.client.ingest(details())
        other, = self.client.ingest(details(b"other", b"dest", 8))
        return local, dict(from_folder_id=self.cache.read(local)["folder_id"],
                           to_folder_id=self.cache.read(other)["folder_id"])

    def test_framed_move_through_tool_requires_matching_readback(self):
        numbers = iter(range(1, 8))
        calls = []
        def post(request):
            env, operation = hx_frames.split_request(request)
            number = hx_frames.correlation(env)[hx_frames.REQUEST_ID]
            root = next(hx._fields(operation))[0]
            calls.append(root)
            if root == "4.45":
                reply = hx.HEADER + element(4, 45, b"")
            else:
                reply = details(parent=b"dest", code=8) if number == 3 else details()
            # Simulate a stale work item returned on the final fetch.
            return hx_frames.pack(reply_envelope(envelope(1) if number == 3 else env), reply)

        channel = HxChannel(envelope=lambda op: envelope(next(numbers)), post=post, accept=lambda env: True)
        client = HxClient(self.db, "account", channel, self.options)
        local, = client.ingest(details())
        other, = client.ingest(details(b"other", b"dest", 8))
        tools = HxTools(client, allow_writes=True)
        args = dict(local_id=local, from_folder_id=client.cache.read(local)["folder_id"],
                    to_folder_id=client.cache.read(other)["folder_id"])
        self.assert_code("move_unconfirmed", tools.call_tool, "move_message", args)
        self.assertEqual(calls, ["13.31", "4.45", "13.31"])
        self.assertEqual(client.cache.read(local)["folder"], "inbox")

    def test_move_requires_exact_parent_readback(self):
        local, args = self.prepare_move()
        moved = details(parent=b"dest", code=8)
        self.peer.side_effect = [details(), hx.HEADER + element(4, 45, b""), moved, moved]
        result = HxTools(self.client, allow_writes=True).call_tool("move_message", dict(local_id=local, **args))
        self.assertEqual(result["result"]["outcome"], "moved")
        self.assertEqual(scalars(self.requests()[1]), [
            ("4.45/21.27", b"item-key"), ("4.45/4.42/21.27", b"dest"), ("4.45/42.57", 0)])
        self.assertEqual(self.cache.search(folder="inbox"), [])
        self.assertEqual(len(self.cache.search(folder=args["to_folder_id"])), 2)
        self.assertEqual(self.client.move(local, **args)["outcome"], "already_there")
        self.assertEqual(self.peer.call_count, 4)

    def test_move_stale_or_ambiguous(self):
        local, args = self.prepare_move()
        self.peer.side_effect = [details(parent=b"elsewhere", code=8)]
        self.assert_code("folder_conflict", self.client.move, local, **args)
        self.assertEqual(self.peer.call_count, 1)
        for replies in ([details(), TimeoutError("secret")], [details(), ack()],
                        [details(), hx.HEADER + element(4, 45, b""), details()]):
            self.peer.reset_mock()
            self.peer.side_effect = replies
            self.assert_code("move_unconfirmed", self.client.move, local, **args)
            self.assertEqual(self.peer.call_count, len(replies))
            self.assertEqual(self.cache.read(local)["folder"], "inbox")

    def test_attachment_pages_and_ranges(self):
        local, = self.client.ingest(details(file=b"att"))
        file, = self.cache.attachments(local)
        self.peer.side_effect = [transfer(0, b"abc"), transfer(3, b"def")]
        self.assert_code("invalid_page", self.client.read_attachment, local, file["id"], limit=0)
        self.assert_code("attachment_not_found", self.client.download, local, "other")
        self.peer.assert_not_called()
        tools = HxTools(self.client)
        request = {"local_id": local, "attachment_id": file["id"], "limit": 3}
        reply = tools.call_tool("read_attachment", request)
        self.assertEqual(reply["source"], "hx-channel")
        page = reply["result"]
        self.assertEqual((page["next_offset"], page["data_base64"]), (3, "YWJj"))
        cached = tools.call_tool("read_attachment", dict(request, offset=3))
        self.assertEqual(cached["source"], "hx-cache")
        self.assertEqual(cached["result"]["data_base64"], "ZGVm")
        self.assertEqual(self.client.download(local, file["id"]), b"abcdef")
        first, second = self.requests()
        self.assertEqual(scalars(first), [("2.34/21.27", b"att")])
        self.assertEqual(scalars(second), [("2.34/34.11/21.27", b"att"),
                         ("2.34/34.11/3.5", 3), ("2.34/34.11/25.57", 3)])

    def test_attachment_batches_cache_only_missing_and_match_reordered_replies(self):
        keys = [bytes([i]) for i in range(7)]
        local, = self.client.ingest(with_files(*keys))
        ids = [a["id"] for a in self.cache.attachments(local)]
        chunks = [transfer(0, k * 6, k) for k in keys]
        self.peer.side_effect = [chunks[2], group(chunks[5], chunks[0], chunks[3], chunks[1], chunks[4]),
                                 chunks[6]]
        self.client.cache_files(local, [ids[2]])
        self.client.cache_files(local, ids + ids[:2])
        for i, file_id in enumerate(ids):
            self.assertEqual(self.client.download(local, file_id), keys[i] * 6)
        self.assertEqual(self.requests(), [hx_wire.files([keys[2]]),
                                           hx_wire.files(keys[:2] + keys[3:6]), hx_wire.files(keys[6:])])

    @patch("exchange_mail.hx_client._FILE_BUDGET", 9)
    def test_mixed_batch_and_continuation(self):
        local, = self.client.ingest(with_files(b"a", b"b"))
        ids = [a["id"] for a in self.cache.attachments(local)]
        self.peer.side_effect = [group(transfer(0, b"abc", b"b"), transfer(0, b"123456", b"a")),
                                 transfer(3, b"def", b"b")]
        self.client.cache_files(local, ids)
        self.assertEqual([self.client.download(local, i) for i in ids], [b"123456", b"abcdef"])
        self.assertEqual(scalars(self.requests()[0]), [("2.34/21.27", b"a"), ("2.34/34.11/21.27", b"b"),
                         ("2.34/34.11/3.5", 0), ("2.34/34.11/25.57", 3)])
        self.assertEqual(self.requests()[1], hx_wire.file_range(b"b", 3, 3))

    @patch("exchange_mail.hx_client._FILE_BUDGET", 9)
    def test_missing_unexpected_conflicting_or_overlong_batch_is_not_saved(self):
        local, = self.client.ingest(with_files(b"a", b"b"))
        ids = [a["id"] for a in self.cache.attachments(local)]
        first = transfer(0, b"abcdef", b"a")
        partial = transfer(0, b"xyz", b"b")
        self.assert_code("attachment_not_found", self.client.cache_files, local, [*ids, "unknown"])
        self.peer.assert_not_called()
        for replies in ([first], [group(first, transfer(0, b"xyz", b"other"))],
                        [group(first, partial, transfer(0, b"abc", b"b"))],
                        [group(first, transfer(0, b"abcd", b"b"))],
                        [group(first, partial), transfer(0, b"xyz", b"b")],
                        [group(first, partial), transfer(3, b"xyz", b"a")]):
            self.peer.side_effect = replies
            self.assert_code("invalid_hx_reply", self.client.cache_files, local, ids)
            self.assertEqual(self.cache.status()["files"], 0)

    def test_invalid_file_batches(self):
        for whole, ranges in (([], []), ([b"a"], [(b"a", 0, 1)]), ([], [(b"a", 0, 0)]),
                              ([], [(b"a", -1, 3)]), ([b"1", b"2", b"3", b"4", b"5"], [(b"6", 0, 3)])):
            with self.assertRaises(ValueError):
                hx_wire.files(whole, ranges=ranges)

    def test_bad_attachment_never_cached(self):
        local, = self.client.ingest(details(file=b"att"))
        file, = self.cache.attachments(local)
        for bad in (transfer(0, b"abcdef", b"wrong"), transfer(1, b"x"),
                    transfer(0, b"abc", size=5), transfer(0, b"x")[:-1]):
            self.peer.return_value = bad
            self.assert_code("invalid_hx_reply", self.client.download, local, file["id"])
            self.assertEqual(self.db.execute("SELECT count(*) FROM files").fetchone()[0], 0)

    def test_draft_is_confirmed_once_across_sessions(self):
        self.peer.side_effect = [ack(), draft(), ack(), draft("Hello", "Résumé")]
        result = self.client.draft("Hello", "Résumé", request_id="one")
        self.assertEqual(result["outcome"], "saved")
        self.assertEqual(self.cache.read(result["local_id"])["folder"], "drafts")
        initial, _, update, _ = self.requests()
        self.assertNotIn("2.6/2.11/21.27", dict(scalars(initial)))
        self.assertEqual(dict(scalars(update))["2.6/2.11/21.27"], b"new")
        self.assertEqual(dict(scalars(update))["2.6/2.11/0.51"], "Hello")
        for doc in self.requests():
            self.assertFalse(any(p.startswith("1.62") or "/1.53" in p for p, _ in hx._fields(doc)))
        fresh = HxClient(self.db, "account", self.peer, self.options)
        self.assertEqual(fresh.draft("Hello", "Résumé", request_id="one")["outcome"],
                         "previously_confirmed")
        self.assert_code("request_conflict", fresh.draft, "New", "text", request_id="one")
        self.assertEqual(self.peer.call_count, 4)

    def test_tool_access_and_source(self):
        local, = self.client.ingest(details())
        tools = HxTools(self.client)
        self.assert_code("tool_unavailable", tools.call_tool, "move_message", {})
        self.assert_code("tool_unavailable", tools.call_tool, "create_draft", {})
        self.assert_code("invalid_arguments", tools.call_tool, "read_message", {"local_id": 1.0})
        self.assertEqual(tools.call_tool("search_mail", {})["source"], "hx-cache")
        self.peer.assert_not_called()
        self.peer.side_effect = [details(), ack(), draft(), ack(), draft("Hello", "Body")]
        first = tools.call_tool("read_message", {"local_id": local, "limit": 2})
        self.assertEqual(first["source"], "hx-channel")
        page = tools.call_tool("read_message", {"local_id": local, "offset": 2})
        self.assertEqual((page["source"], page["result"]["body"]), ("hx-cache", "dy"))
        tools = HxTools(self.client, allow_writes=True)
        args = dict(request_id="abc", subject="Hello", body="Body")
        self.assert_code("invalid_arguments", tools.call_tool, "create_draft", dict(args, to="x"))
        self.assert_code("tool_unavailable", tools.call_tool, "send_message", {})
        self.assertEqual(tools.call_tool("create_draft", args)["source"], "hx-channel")
        self.assertEqual(tools.call_tool("create_draft", args)["source"], "hx-cache")
        self.assertEqual(self.peer.call_count, 5)

    def test_no_duplicate_drafts_after_unknown_result(self):
        for i, replies in enumerate(([TimeoutError("secret")], [ack(other=b"x")], [ack(status=1)],
                                     [ack(), draft("Already populated")], [ack(), details(b"new")],
                                     [ack(), draft(), ack(b"wrong")],
                                     [ack(), draft(), ack(), draft("Mail", None)])):
            self.peer.reset_mock()
            self.peer.side_effect = replies
            for _ in range(2):
                self.assert_code("draft_unconfirmed", self.client.draft, "Mail", "Body", request_id=str(i))
            self.assertEqual(self.peer.call_count, len(replies))
            self.assertEqual(self.cache.search(), [])
