"""Exercise the real CLI parser, provider lookup, framing and SQLite with a synthetic mailbox."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from exchange_mail import MailError, hx, hx_frames, hx_wire
from exchange_mail.cache import connect
from exchange_mail.hx_channel import InitialReply
from exchange_mail.hx_session import inspect_reply
from test_hx import reply_envelope, binary, document, element, envelope, text, transfer
from test_hx_client import ack, details, draft, group, with_files
from test_hx_writes import item, number


def versioned(*, full=False, change=12, body_change=13, modified=14, preview="Preview", body="Text"):
    header = (element(21, 27, binary(b"item-key"))
              + element(1, 21, element(21, 27, binary(b"inbox-key")) + number(0, 8, 1))
              + element(0, 51, text("Mail")) + element(0, 52, text(preview))
              + number(1, 6, change) + number(17, 54, body_change)
              + number(0, 54, modified) + number(1, 18, 0))
    if not full:
        return hx.HEADER + element(13, 32, element(13, 34, header))
    detail = element(21, 27, binary(b"item-key"))
    if body is not None:
        detail += element(30, 22, element(2, 29, text(body)))
    return document(element(18, 56, element(13, 34, header) + element(18, 57, detail)))


class Peer:
    account = "test-account"
    options = hx_wire.FetchOptions("a", "b", (bytes(16),) * 9)

    def __init__(self):
        self.initial = [details()]
        self.replies = []
        self.operations = []
        self.opened = self.closed = 0

    @contextmanager
    def open(self):
        self.opened += 1
        try:
            yield self
        finally:
            self.closed += 1

    def initial_documents(self):
        return self.initial

    def envelope(self, op):
        self.operations.append(op)
        return envelope(len(self.operations))

    def post(self, frame):
        env, request = hx_frames.split_request(frame)
        if next(hx._fields(request))[0] != self.operations[-1]:
            raise ValueError
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return hx_frames.pack(reply_envelope(env), reply)

    def accept(self, env):
        return True


class SessionCLI(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.peer = Peer()
        info = self.path / "fixture-1.dist-info"
        info.mkdir()
        (info / "entry_points.txt").write_text(
            f"[exchange_mail.hx]\nfixture = {__name__}:provider\n", encoding="utf-8")
        for mock in (patch.object(sys, "path", [str(self.path), *sys.path]),
                     patch.object(sys.modules[__name__], "provider", self.peer.open, create=True),
                     patch.object(mail_cli, "connect", side_effect=lambda: connect(self.path)),
                     patch.object(mail_cli.auth, "session", side_effect=AssertionError),
                     patch("requests.post", side_effect=AssertionError("unexpected HTTP"))):
            mock.start()
            self.addCleanup(mock.stop)

    def cli(self, *args, payload=None, mode=("--hx-session", "fixture")):
        out = StringIO()
        with patch.object(sys, "argv", ["./mail", "--json", *mode, *map(str, args)]), \
                patch.object(sys, "stdin", StringIO(json.dumps(payload))), redirect_stdout(out):
            mail_cli.main()
        self.assertEqual(self.peer.opened, self.peer.closed)
        return json.loads(out.getvalue())

    def error(self, code, *args, **kwargs):
        with self.assertRaises(MailError) as ctx:
            self.cli(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        self.assertNotIn("secret", str(ctx.exception))
        self.assertEqual(self.peer.opened, self.peer.closed)

    def test_default_live_provider_and_explicit_offline_are_separate(self):
        with patch("exchange_mail.hx_session.entry_points") as lookup:
            lookup.return_value = [Mock()]
            lookup.return_value[0].load.return_value = self.peer.open
            first = self.cli("inbox", mode=())
            lookup.assert_called_once_with(group="exchange_mail.hx", name="live")
            explicit = self.cli("inbox", mode=("--outlook",))
            self.assertEqual(first, explicit)
            self.assertEqual(first["source"], "hx-channel")
            with patch.object(mail_cli.auth, "session", return_value={"account": self.peer.account}):
                offline = self.cli("inbox", mode=("--offline",))
            self.assertEqual(offline["source"], "hx-cache")
            self.assertEqual(offline["result"][0]["local_id"], first["result"][0]["local_id"])
            self.assertEqual(lookup.call_count, 2)

    def test_current_vs_cached_and_account_scoping(self):
        self.peer.initial.append(details(item=b"other", subject="Old"))
        self.assertEqual(len(self.cli("inbox")["result"]), 2)
        self.peer.initial = [details()]
        row, = self.cli("inbox", "--limit", 1)["result"]
        self.assertEqual(row["subject"], "Mail")
        self.assertEqual(self.cli("inbox", "--offset", 1)["result"], [])
        self.peer.replies = [details(body="Fresh")]
        self.assertEqual(self.cli("read", row["local_id"])["result"]["body"], "Fresh")
        self.peer.initial = [document()]
        self.assertEqual(self.cli("call", "list_messages", payload={})["result"], [])
        self.assertEqual(self.cli("status")["result"]["session_messages"], 0)
        self.error("hx_reference_required", "read", row["local_id"])
        cached = self.cli("search", "Old")
        self.assertEqual((cached["source"], len(cached["result"])), ("hx-cache", 1))
        self.peer.account = "other"
        self.assertFalse(self.cli("search")["result"])

    def test_sync_reuses_only_unchanged_text_and_explicit_reads_are_fresh(self):
        self.peer.initial = [versioned()]
        self.peer.replies = [versioned(full=True), versioned(full=True, body="New")]
        self.assertFalse(self.cli("inbox")["result"][0]["body_cached"])
        self.cli("sync")
        self.cli("sync", "--attachments")
        self.assertEqual(self.peer.operations, ["13.31"])
        self.assertTrue(self.cli("inbox")["result"][0]["body_cached"])
        self.assertEqual(self.cli("read", 1)["result"]["body"], "New")
        self.assertEqual(self.peer.operations, ["13.31", "13.31"])

    def test_update_invalidates_cached_text_on_marker_or_preview_change(self):
        for change in ({"change": 100}, {"body_change": 100}, {"modified": 100}, {"body_change": 0},
                       {"preview": "Updated"}, {"full": True, "body": None}):
            self.peer.initial = [versioned(full=True)]
            self.assertTrue(self.cli("inbox")["result"][0]["body_cached"])
            self.peer.initial = [versioned(**change)]
            self.assertFalse(self.cli("inbox")["result"][0]["body_cached"])
        self.assertFalse(self.peer.operations)

    def test_missing_session_bad_sync_and_redaction(self):
        self.error("hx_session_unavailable", "inbox", mode=("--hx-session", "absent"))
        self.peer.initial = []
        self.error("hx_sync_required", "inbox")
        self.peer.initial = [details(), b"bad"]
        self.error("invalid_hx_reply", "inbox")
        self.peer.initial = [document()]
        self.assertEqual(self.cli("status")["result"]["messages"], 0)
        self.peer.initial = [details()]
        self.peer.replies = [MailError("secret")]
        self.error("hx_session_error", "read", 1)

    def test_provider_capabilities_checked_before_sync_or_file_access(self):
        self.peer.supported_operations = {"13.31", "2.34"}
        self.peer.initial = []
        enabled = self.cli("--allow-writes", "--allow-send", "tools")["result"]
        self.assertTrue(all(e["annotations"]["readOnlyHint"] for e in enabled))
        self.assertIn("read_message", {e["name"] for e in enabled})
        for args in (("mark-read", 1), ("attach", 1, "missing"), ("detach", 1, "unknown"),
                     ("call", "remove_attachment"), ("call", "set_read_state"),
                     ("draft", "--subject", "test", "--body", "test", "--request-id", "x")):
            self.error("unsupported_hx_operation", "--allow-writes", *args)
        self.assertEqual(self.peer.operations, [])

    def test_offline_account_cache_never_opens_the_provider(self):
        self.cli("inbox")
        calls = self.peer.opened
        with patch.object(mail_cli.auth, "session", return_value={"account": self.peer.account}) as session:
            cached = self.cli("read", 1, mode=("--hx-cache",))
            self.assertEqual((cached["source"], cached["result"]["body"]), ("hx-cache", "Body"))
            self.error("invalid_mode", "sync", mode=("--hx-cache",))
            self.error("invalid_mode", "login", mode=("--hx-cache",))
            self.error("tool_unavailable", "call", "create_draft", mode=("--hx-cache",), payload={})
            session.return_value = {"account": "different"}
            self.assertEqual(self.cli("inbox", mode=("--hx-cache",))["result"], [])
        self.assertEqual(self.peer.opened, calls)

    def test_partial_window_has_coverage_and_an_offset_error(self):
        self.peer.page_limit = 2
        self.peer.initial = [details(), details(item=b"other")]
        for args in (("status",), ("inbox", "--limit", 100), ("drafts",), ("call", "list_messages")):
            self.assertEqual(self.cli(*args, payload={})["coverage"],
                             {"page_limit": 2, "partial": True, "session_messages": 2})
        self.assertEqual(len(self.cli("inbox", "--offset", 1)["result"]), 1)
        self.error("hx_page_unavailable", "inbox", "--offset", 2)
        self.error("hx_page_unavailable", "call", "list_messages", payload={"offset": 2})

    def test_multiple_initial_pages_and_reopened_draft(self):
        self.peer.initial = [details(b"one"), details(b"two"), details(b"three")]
        all_rows = self.cli("inbox")["result"]
        self.assertEqual(len(all_rows), 3)
        self.assertEqual(self.cli("inbox", "--offset", 2)["result"], all_rows[2:])
        self.peer.replies = [ack(), draft(), ack(), draft("Saved", "text")]
        created = self.cli("--allow-writes", "draft", "--request-id", "r", "--subject", "Saved",
                           "--body", "text")["result"]["local_id"]
        self.error("hx_reference_required", "read", created)
        self.peer.initial.append(draft("Saved", "text"))
        self.peer.replies = [draft("Saved", "text")]
        self.assertEqual(self.cli("read", created)["result"]["body"], "text")

    def test_safe_categories_survive_provider_redaction(self):
        for code in ("hx_policy_required", "invalid_hx_frame", "hx_access_denied", "hx_reply_mismatch"):
            with patch.object(self.peer, "initial_documents", side_effect=MailError("secret", code=code)):
                self.error(code, "inbox")
            self.peer.replies = [MailError("secret", code=code)]
            self.error(code, "read", 1)
        self.peer.replies = [MailError("secret", code="secret")]
        self.error("hx_session_error", "read", 1)

    def test_corrupt_enumeration_never_seeds_the_batch(self):
        corrupt = hx.HEADER + element(0, 44, element(19, 10, element(19, 11, b"")))[:-1]
        self.peer.initial = [details(), corrupt]
        self.error("invalid_hx_reply", "inbox")
        self.peer.initial = [document()]
        self.assertEqual(self.cli("status")["result"]["messages"], 0)

    def test_initial_frame_seeds_inbox_and_reserves_its_request_number(self):
        env = envelope(1)
        self.peer.initial = [InitialReply(hx_frames.correlation(env),
                                          hx_frames.pack(reply_envelope(env), details()))]
        row, = self.cli("inbox")["result"]
        self.assertEqual(row["subject"], "Mail")
        self.error("invalid_hx_envelope", "read", row["local_id"])
        self.assertFalse(self.peer.replies)

    def test_initial_failure_does_not_partially_seed_cache(self):
        def initial(expected, actual, status=0):
            frame = hx_frames.pack(reply_envelope(envelope(actual), status), details())
            return InitialReply(hx_frames.correlation(envelope(expected)), frame)

        for second, code in ((initial(2, 3), "hx_reply_mismatch"), (initial(2, 2, 8), "hx_service_error"),
                             (initial(1, 1), "invalid_hx_envelope")):
            self.peer.initial = [initial(1, 1), second]
            self.error(code, "inbox")
            self.peer.initial = [document()]
            self.assertEqual(self.cli("status")["result"]["messages"], 0)

    def test_local_inspection_never_prints_mail_or_assumes_an_inbox(self):
        doc = details(subject="private subject", body="private body")
        env = reply_envelope(envelope())
        result = inspect_reply(hx_frames.pack(env, doc))
        self.assertEqual((result["service_status"], result["messages"], result["inbox"]), (0, 1, 1))
        self.assertNotIn("private", json.dumps(result))
        self.assertIsNone(inspect_reply(doc)["service_status"])
        self.assertEqual(inspect_reply(transfer(0, b"abcdef"))["kind"], "attachment")
        self.assertIsNone(inspect_reply(hx.HEADER + element(6, 53, text("private")))["inbox"])
        denied = inspect_reply(hx_frames.pack(reply_envelope(envelope(), 8), doc))
        self.assertEqual((denied["kind"], denied["inbox"]), ("service_error", None))
        with self.assertRaises(MailError):
            inspect_reply(doc[:-1])

    def test_modes_and_write_gates(self):
        self.error("writes_disabled", "move", 1, "--from-folder-id", "x", "--to-folder-id", "y", mode=())
        self.error("invalid_mode", "login")
        self.error("invalid_mode", "--allow-send", "tools")
        self.error("writes_disabled", "mark-read", 1)
        self.error("invalid_draft", "--allow-writes", "draft", "--subject", "a", "--body", "b",
                   "--to", "someone@example.org\nBcc:other@example.org", "--request-id", "id")
        self.assertEqual(self.peer.opened, 0)
        self.error("tool_unavailable", "call", "create_draft", payload={})
        self.error("tool_unavailable", "--allow-writes", "call", "send_to_self", payload={})
        self.error("invalid_arguments", "--allow-writes", "--allow-send", "call", "send_to_self",
                   payload={"to": "someone@example.org"})
        names = {x["name"] for x in self.cli("--allow-writes", "--allow-send", "tools")["result"]}
        self.assertIn("send_to_self", names)
        self.assertNotIn("send_message", names)
        self.assertEqual(self.peer.operations, [])

    def test_draft_retry_and_edit(self):
        self.peer.replies = [ack(), draft(), ack(), draft("Hello", "Body")]
        args = ("--allow-writes", "draft", "--request-id", "id", "--subject", "Hello", "--body", "Body")
        self.assertEqual(self.cli(*args)["result"]["outcome"], "saved")
        self.assertEqual(self.cli(*args)["source"], "hx-cache")
        self.assertEqual(self.peer.operations, ["2.6", "13.31", "2.6", "13.31"])
        self.peer.initial = [item()]
        local = self.cli("drafts")["result"][0]["local_id"]
        self.peer.replies = [item(), ack(b"test-item"), item(subject="New", body="New text")]
        edit = self.cli("--allow-writes", "edit-draft", local, "--expected-subject", "Mail",
                        "--expected-body", "Body", "--subject", "New", "--body", "New text")
        self.assertEqual(edit["result"]["outcome"], "updated")

    def test_move_and_read_state(self):
        self.peer.initial.append(details(b"other", b"destination", 8))
        source = self.cli("inbox")["result"][0]
        dest = self.cli("list", "unknown")["result"][0]
        self.peer.replies = [details(), hx.HEADER + element(4, 45, b""), details(parent=b"destination", code=8)]
        result = self.cli("--allow-writes", "move", source["local_id"], "--from-folder-id", source["folder_id"],
                          "--to-folder-id", dest["folder_id"])
        self.assertEqual(result["result"]["outcome"], "moved")
        self.peer.initial = [item()]
        local = self.cli("drafts")["result"][0]["local_id"]
        self.peer.replies = [item(), hx.HEADER + element(2, 28, b""), item(read=True)]
        self.assertTrue(self.cli("--allow-writes", "mark-read", local)["result"]["is_read"])

    def test_batch_read_shortcut_and_preview_use_one_session_each(self):
        self.peer.initial = [item(), details(b"other", body='<a href="https://example.org">Go</a>')]
        self.peer.replies = list(reversed(self.peer.initial))
        page = self.cli("read", 2, 1, "--links")["result"]
        self.assertEqual([m["local_id"] for m in page], [2, 1])
        self.assertEqual(page[0]["links"][0]["label"], "Go")
        self.assertFalse(page[1]["is_read"])
        for args in (("category", 1, 2, "add", "Urgent"), ("flag", 1, 2, "clear"),
                     ("mark-read", 1, 2), ("mark-unread", 1, 2)):
            self.peer.replies = list(self.peer.initial)
            result = self.cli(*args, "--preview")["result"]
            self.assertTrue(result["preview"] and result["ok"])
            self.assertEqual(result["total"], 2)
        self.assertEqual(self.peer.opened, 5)
        self.assertEqual(self.peer.operations, ["13.31"] * 10)

    def test_batch_rejects_invalid_selections_and_unapproved_writes_before_connecting(self):
        self.error("writes_disabled", "mark-read", 1, 2)
        self.error("writes_disabled", "move", 1, 2, "--to", "Archive")
        self.error("invalid_arguments", "read", 1, 1)
        self.error("invalid_arguments", "read", "hx1.nonlocal", 2)
        self.error("invalid_arguments", "read-many", *range(1, 27))
        self.error("invalid_arguments", "flag", 1, 0, "set", "--preview")
        self.error("invalid_arguments", "--allow-writes", "move", 1, 1, "--to", "Archive")
        self.assertEqual(self.peer.opened, 0)

    def test_batch_move_checks_actual_parent_and_reads_back(self):
        dest = details(b"other", b"destination", 8)
        self.peer.initial.append(dest)
        folder = hx._folder_id(b"destination")
        self.peer.replies = [details(), dest]
        preview = self.cli("move", 1, 2, "--from", "Inbox", "--to", folder, "--preview")["result"]
        self.assertEqual(preview["counts"], {"would_move": 1, "already_there": 1})
        self.peer.replies = [details(), hx.HEADER + element(4, 45, b""), details(parent=b"destination", code=8), dest]
        done = self.cli("--allow-writes", "move", 1, 2, "--to", folder)["result"]
        self.assertEqual(done["counts"], {"moved": 1, "already_there": 1})
        self.assertFalse(done["preview"])
        self.assertEqual(self.peer.operations, ["13.31"] * 3 + ["4.45", "13.31", "13.31"])

    def test_partial_cli_result_survives_uncertain_write_and_exits_nonzero(self):
        self.peer.initial = [item(), details(b"other"), details(b"last")]
        self.peer.replies = [item(read=True), details(b"other"), TimeoutError("private-test-value")]
        out = StringIO()
        argv = ["mail", "--json", "--hx-session", "fixture", "--allow-writes", "mark-read", "1", "2", "3"]
        with patch.object(sys, "argv", argv), redirect_stdout(out), self.assertRaises(SystemExit) as exc:
            mail_cli.main()
        self.assertEqual(exc.exception.code, 1)
        self.assertNotIn("private-test-value", out.getvalue())
        result = json.loads(out.getvalue())["result"]
        self.assertFalse(result["ok"])
        self.assertEqual([r["outcome"] for r in result["results"]], ["unchanged", "unconfirmed", "skipped"])
        self.assertEqual(self.peer.operations, ["13.31", "13.31", "2.28"])

    def test_files_across_invocations(self):
        path = self.path / "test.txt"
        path.write_bytes(b"abcdef")
        self.peer.initial = [item()]
        attached = item(attachment=b"att")
        upload = hx.HEADER + element(0, 34, element(21, 27, binary(b"att")))
        self.peer.replies = [item(), upload, attached, transfer(0, b"abcdef")]
        file_id = self.cli("--allow-writes", "attach", 1, path)["result"]["attachment_id"]
        self.peer.initial = [attached]
        self.peer.replies = [attached, attached, attached, hx.HEADER + element(0, 41, number(1, 6, 2)), item()]
        self.assertEqual(self.cli("sync", "--folder", "drafts", "--attachments")["result"]["files"], 1)
        page = self.cli("read-attachment", 1, file_id, "--limit", 3)
        self.assertEqual((page["source"], page["result"]["data_base64"]), ("hx-cache", "YWJj"))
        out, = self.cli("download", 1, "--dir", self.path / "out")["result"]
        self.assertEqual(Path(out).read_bytes(), b"abcdef")
        self.assertEqual(self.peer.operations.count("2.34"), 1)
        self.assertEqual(self.cli("--allow-writes", "detach", 1, file_id)["result"]["outcome"], "removed")

    def test_download_all_and_sync_share_one_file_batch(self):
        message = with_files(b"a", b"b")
        self.peer.initial = [message]
        self.peer.replies = [message, group(transfer(0, b"222222", b"b"), transfer(0, b"111111", b"a")), message]
        paths = self.cli("download", 1, "--dir", self.path / "out")["result"]
        self.assertEqual([Path(p).read_bytes() for p in paths], [b"111111", b"222222"])
        self.assertEqual(self.cli("sync", "--attachments")["result"], {"messages": 1, "files": 2})
        self.assertEqual(self.peer.operations, ["13.31", "2.34", "13.31"])

    def test_download_metadata_only_and_then_cache_hit(self):
        attached = details(file=b"att")
        self.peer.initial = [details(body=None)]
        self.peer.replies = [attached, attached, transfer(0, b"abcdef"), attached, attached]
        first, = self.cli("attachments", 1)["result"]
        self.assertFalse(first["cached"])
        for name in ("one", "two"):
            out, = self.cli("download", 1, 1, "--dir", self.path / name)["result"]
            self.assertEqual(Path(out).read_bytes(), b"abcdef")
        after, = self.cli("attachments", 1)["result"]
        self.assertEqual((after["size"], after["cached"]), (6, True))
        self.assertEqual(self.peer.operations.count("2.34"), 1)
