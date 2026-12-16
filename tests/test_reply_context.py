"""Synthetic Inbox and Sent Items windows through the normal MCP call path."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from exchange_mail import MailError, auth, hx, hx_frames, mcp_server, read_cache, reply_context
from exchange_mail.cache import Mailbox, connect, hx_account
from hx_live_provider.hx_live import directory
from test_hx import binary, document, element, envelope, reply_envelope, text
from test_hx_client import details
from test_hx_session import Peer
from test_hx_writes import number
from test_live_search import result_page
from test_mail import database_text, isolated_keychain


ROOT = b"T" * 22


def header(key, folder, seconds, index=None, thread=b"same", preview="Example", replied=None):
    fields = (element(21, 27, binary(key))
              + element(1, 21, element(21, 27, binary(b"folder" + bytes([folder]))) + number(0, 8, folder))
              + element(0, 51, text("Same subject")) + element(0, 52, text(preview))
              + number(0, 53, 621355968000000000 + seconds * 10_000_000)
              + element(21, 39, binary(thread)))
    if index:
        fields += element(64, 15, binary(index))
    if replied is not None:
        fields += number(1, 19, replied)
    return fields


def summary(*args, **kwargs):
    return hx.HEADER + element(13, 32, element(13, 34, header(*args, **kwargs)))


def detail(key, folder, seconds, index, body, replied=0):
    head = header(key, folder, seconds, index, replied=replied)
    html = ("<pre>" + body + "</pre>").encode()
    encoded = b"\xc1" + hx._length(len(html)) + html + b"\0"
    content = element(21, 27, binary(key)) + element(30, 22, element(2, 29, encoded))
    return document(element(18, 56, element(13, 34, head) + element(18, 57, content)))


class ReplyContext(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.peer = Peer()
        self.peer.supported_operations = {"32.36", "13.31"}
        self.peer.initial_documents = Mock()
        entry = Mock()
        entry.load.return_value = self.peer.open
        for guard in (patch.object(auth, "STATE", self.path),
                      patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)),
                      patch("exchange_mail.hx_session.entry_points", return_value=(entry,)),
                      patch("requests.post", side_effect=AssertionError("unexpected HTTP"))):
            guard.start()
            self.addCleanup(guard.stop)
        self.peer.references = directory.References(self.peer.account)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.box = Mailbox(self.db, hx_account(self.peer.account))
        self.bridge = mcp_server.MailBridge()
        self.inbox = [summary(b"original", 1, 10, ROOT), summary(b"follow-up", 1, 30, ROOT + b"other")]
        self.sent = [summary(b"sent", 3, 20, ROOT + b"child", preview="Already answered")]

    def test_native_indicator_in_cli_and_mcp_without_sent_lookup(self):
        self.peer.initial_documents.return_value = [
            summary(bytes([n + 1]), 1, 10 - n, replied=flag) for n, flag in enumerate((1, 0, None, 2))]
        data = self.bridge.call("list_messages", {"include_replies": False})
        rows = data["result"]
        self.assertIs(rows[0]["is_replied"], True)
        self.assertIs(rows[1]["is_replied"], False)
        self.assertTrue(all("is_replied" not in m for m in rows[2:]))
        self.assertNotIn("sent_coverage", data)
        self.peer.initial_documents.assert_called_once()
        output = StringIO()
        with redirect_stdout(output):
            mail_cli.show("inbox", rows)
            mail_cli.show("read", rows[0])
            mail_cli.show("read", rows[1])
        self.assertEqual(output.getvalue().count("Replied"), 1)
        self.assertEqual(output.getvalue().count("↩"), 2)

    def test_missing_indices_loads_exact_reply_and_reuses_body(self):
        self.peer.initial_documents.side_effect = [[summary(b"parent", 1, 10, replied=1)],
                                                  [summary(b"child", 3, 20, replied=0)]]
        body = "Answer " + "x" * 2200
        self.peer.replies = [detail(b"parent", 1, 10, ROOT, "Question", 1),
                             detail(b"child", 3, 20, ROOT + b"child", body)]
        data = self.bridge.call("list_messages", {"limit": 1})
        row, = data["result"]
        self.assertIs(row["is_replied"], True)
        self.assertEqual(row["reply_context"]["status"], "direct_reply")
        sent, = row["reply_context"]["sent_messages"]
        self.assertEqual(sent["body"], body[:2048])
        self.assertEqual(sent["next_offset"], 2048)
        tail = self.bridge.call("read_message", dict(local_id=sent["local_id"], offset=2048))["result"]
        self.assertEqual(tail["body"], body[2048:])
        self.assertIs(tail["is_replied"], False)
        for mode in ("auto", "local"):
            row, = self.bridge.call("list_messages", {"limit": 1, "source": mode})["result"]
            self.assertEqual(row["reply_context"]["sent_messages"][0]["body"], body[:2048])
        self.assertEqual(self.peer.operations, ["13.31", "13.31"])
        self.assertNotIn("reply_context", database_text(self.db))

    def test_older_reply_search_rejects_unrelated_subject_matches(self):
        self.peer.initial_documents.side_effect = [[summary(b"parent", 1, 10, ROOT, replied=1)],
                                                  [summary(b"unrelated", 3, 20, thread=b"another")]]
        self.peer.replies = [detail(b"answer", 3, 20, ROOT + b"child", "Full sent answer")]
        with patch("exchange_mail.hx_client.HxClient.search", return_value=[
                dict(folder="sentitems", local_id=999, conversation_id="another", preview="Private"),
                dict(folder="inbox", local_id=888, preview="Private")]) as search:
            row, = self.bridge.call("list_messages", {"limit": 1})["result"]
            self.assertEqual(row["reply_context"]["status"], "replied")
            self.assertNotIn("Private", str(row))
            search.assert_called_once_with(subject="Same subject", folder="sentitems",
                                           limit=20, namespace="reply-context")
            def find(client, **kwargs):
                client.ingest(summary(b"answer", 3, 20))
                return client.cache.search(folder="sentitems")
            with patch("exchange_mail.hx_client.HxClient.search", new=find):
                row, = self.bridge.call("list_messages", {"limit": 1})["result"]
            sent, = row["reply_context"]["sent_messages"]
            self.assertEqual((sent["relation"], sent["body"]), ("direct_reply", "Full sent answer"))

    def test_flag_does_not_promote_another_branch_or_trigger_local_network(self):
        self.peer.initial_documents.side_effect = [[summary(b"parent", 1, 10, ROOT, replied=1)],
                                                  [summary(b"branch", 3, 11, ROOT + b"other" + b"child")]]
        with patch("exchange_mail.hx_client.HxClient.search", return_value=[]) as search:
            for mode in ("auto", "local"):
                row, = self.bridge.call("list_messages", dict(limit=1, source=mode))["result"]
                self.assertEqual(row["reply_context"]["status"], "replied")
                sent, = row["reply_context"]["sent_messages"]
                self.assertEqual(sent["relation"], "later_in_thread")
                self.assertNotIn("body", sent)
            search.assert_called_once()
        self.assertFalse(self.peer.operations)

    def test_detail_failure_keeps_flag_and_fails_closed_on_access_denial(self):
        self.peer.initial_documents.side_effect = [[summary(b"parent", 1, 10, ROOT, replied=1)], self.sent]
        with patch("exchange_mail.hx_client.HxClient.read", side_effect=[
                MailError("private", code="hx_network_error"), MailError("private", code="hx_access_denied")]):
            data = self.bridge.call("list_messages", {"limit": 1})
            self.assertEqual(data["sent_coverage"]["error"], "hx_network_error")
            self.assertIs(data["result"][0]["is_replied"], True)
            self.assertNotIn("private", str(data))
            with self.assertRaises(MailError) as error:
                self.bridge.call("list_messages", {"limit": 1})
            self.assertEqual(error.exception.code, "hx_access_denied")

    def test_detail_budget_preserves_deferred_ids(self):
        self.peer.initial_documents.side_effect = [[summary(b"parent", 1, 10, ROOT, replied=1)], self.sent]
        with patch.object(reply_context, "DETAIL_LIMIT", 0):
            data = self.bridge.call("list_messages", {"limit": 1})
        self.assertTrue(data["sent_coverage"]["detail_limit_reached"])
        sent, = data["result"][0]["reply_context"]["sent_messages"]
        self.assertIn("local_id", sent)
        self.assertNotIn("body", sent)
        self.assertFalse(self.peer.operations)

    def test_one_refresh_for_many_inbox_rows_and_readable_reply(self):
        self.peer.initial_documents.side_effect = [self.inbox, self.sent + [
            summary(b"older", 3, 1), summary(b"draft", 2, 40), summary(b"unrelated", 3, 50, thread=b"other")]]
        data = self.bridge.call("list_messages", {"limit": 2})
        self.assertEqual(data["sent_coverage"]["source"], "hx-channel")
        newer, original = data["result"]
        self.assertEqual(newer["reply_context"]["status"], "unknown")
        context = original["reply_context"]
        self.assertEqual((context["status"], context["sent_count"]), ("direct_reply", 1))
        sent, = context["sent_messages"]
        self.assertEqual(sent["preview"], "Already answered")
        self.assertNotIn("reply_context", database_text(self.db))
        self.assertNotIn(ROOT.decode(), database_text(self.db))
        cached = self.bridge.call("list_messages", {"limit": 2})
        self.assertEqual(cached["sent_coverage"]["source"], "hx-cache")
        cached_sent, = cached["result"][1]["reply_context"]["sent_messages"]
        self.assertEqual(cached_sent, dict(sent, source="hx-cache"))
        self.assertEqual(sent["source"], "hx-channel")
        self.assertEqual(self.peer.initial_documents.call_count, 2)
        self.peer.replies = [details(b"sent", b"folder\x03", 3, body="The full answer")]
        reply = self.bridge.call("read_messages", {"local_ids": [sent["local_id"]]})
        self.assertEqual(reply["result"][0]["body"], "The full answer")
        self.assertEqual(self.peer.operations, ["13.31"])

    def test_server_search_keeps_paging_and_distinguishes_other_thread_activity(self):
        self.peer.envelope = lambda op: envelope(family="search")
        def post(frame):
            env, request = hx_frames.split_request(frame)
            page = result_page(request, more=1)
            marker = element(0, 51, text("Older"))
            old = (element(21, 27, binary(b"old-item"))
                   + element(1, 21, element(21, 27, binary(b"archive-key")) + number(0, 8, 6)) + marker)
            return hx_frames.pack(reply_envelope(env), page.replace(old, header(b"hit", 1, 10, ROOT)))
        self.peer.post = post
        self.peer.initial_documents.return_value = [summary(b"other", 3, 11, b"A" * 22 + b"child")]
        data = self.bridge.call("search_mail", {"received_after": "1970-01-01", "time_zone": "UTC",
                                                "auto_page": False, "include_replies": True})
        self.assertEqual(data["source"], "hx-search")
        self.assertEqual(data["coverage"]["next_offset"], 1)
        self.assertTrue(data["sent_coverage"]["partial"])
        self.assertEqual(data["result"][0]["reply_context"]["status"], "later_in_thread")
        self.peer.initial_documents.assert_called_once()

    def test_local_only_account_boundary_and_opt_out(self):
        with self.db:
            self.box._store("inbox", dict(id="p", folder="inbox", conversation_id="one",
                                          received="2026-01-02T01:00:00Z", subject="Question"))
            row = dict(id="s", folder="sentitems", conversation_id="one",
                       sent="2026-01-02T01:01:00Z", preview="Private")
            Mailbox(self.db, hx_account("other"))._store("sentitems", row)
            self.box._store("sentitems", dict(row, is_draft=True))
        result = self.bridge.call("search_mail", dict(source="local", query="Question", include_replies=True))
        self.assertEqual(result["result"][0]["reply_context"]["status"], "unknown")
        self.assertNotIn("Private", str(result))
        self.peer.initial_documents.return_value = self.inbox
        data = self.bridge.call("list_messages", dict(include_replies=False))
        self.assertNotIn("sent_coverage", data)
        self.assertNotIn("reply_context", data["result"][0])
        with self.assertRaises(MailError):
            self.bridge.call("list_messages", {"include_replies": "yes"})
        self.peer.initial_documents.assert_called_once()

    def test_cached_search_keeps_a_direct_reply_and_limits_previews(self):
        self.peer.initial_documents.side_effect = [self.inbox, self.sent + [
            summary(b"copy", 3, 19, ROOT),
            *[summary(bytes([n]), 3, n) for n in range(21, 26)]]]
        self.bridge.call("list_messages", {"limit": 2})
        data = self.bridge.call("search_mail", dict(source="local", query="Same", folder="inbox", include_replies=True))
        newer, older = data["result"]
        self.assertEqual(newer["reply_context"]["status"], "unknown")
        context = older["reply_context"]
        self.assertEqual(context["sent_count"], 6)
        self.assertEqual([m["relation"] for m in context["sent_messages"]],
                         ["later_in_thread", "later_in_thread", "direct_reply"])
        self.assertEqual(self.peer.initial_documents.call_count, 2)

    def test_missing_conversation_id_does_not_trigger_refresh(self):
        self.peer.initial_documents.side_effect = [[details()]]
        data = self.bridge.call("list_messages", {})
        self.assertEqual(data["result"][0]["reply_context"]["reason"], "no_conversation_id")
        self.peer.initial_documents.assert_called_once()

    def test_stale_sent_window_failure_and_account_change(self):
        read_cache.remember_window(self.box, "sentitems", [])
        with self.db:
            self.db.execute("UPDATE recent_windows SET checked=0")
        self.peer.initial_documents.side_effect = [self.inbox, MailError("private", code="hx_network_error")]
        data = self.bridge.call("list_messages", {"limit": 2})
        self.assertEqual(data["sent_coverage"]["error"], "hx_network_error")
        self.assertNotIn("private", str(data))
        self.assertEqual(data["result"][0]["reply_context"]["status"], "unknown")
        def switch():
            self.peer.account = "another"
            return self.inbox
        self.peer.initial_documents.side_effect = switch
        with self.assertRaises(MailError) as raised:
            self.bridge.call("list_messages", {"source": "live"})
        self.assertEqual(raised.exception.code, "account_changed")
