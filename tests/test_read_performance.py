"""Read-only optimizations with temporary databases and synthetic provider frames."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from exchange_mail import MailError, hx, hx_search, read_cache
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from hx_live_provider.hx_live import LiveSession
from test_hx import element, text
from test_hx_client import details
from test_hx_session import Peer
from test_hx_writes import number
from test_live_search import result_page
from test_mail import isolated_keychain
from test_provider_review import settings


class ReadPerformance(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = connect(Path(tmp.name))
        self.addCleanup(self.db.close)
        self.peer = Mock()
        self.client = HxClient(self.db, "example", self.peer, Peer.options,
                               operations={"13.31", "32.36"}, page_limit=50)
        self.box = self.client.cache

    def test_search_snippet_preserves_only_version_checked_body_and_thread(self):
        message = dict(id="one", change_key="version", folder_id="folder", folder="inbox",
                       subject="Question", has_attachments=False, conversation_id="abc")
        original = dict(message, preview="Canonical", conversation_index_hash="index",
                        body="Full message", to=["someone@example.org"])
        with self.db:
            local = self.box._store("inbox", original, full=True)
            hit = dict(message, preview="Snippet")
            self.box._store("inbox", hit, full=True, reuse_body=True, search_hit=True)
            saved = self.box.read(local)
            self.assertEqual((saved["body"], saved["conversation_index_hash"]), ("Full message", "index"))
            self.assertNotIn("to", saved)
            for change in (dict(change_key=None), dict(change_key="different"), dict(subject="Changed"),
                           dict(folder_id="moved"), dict(has_attachments=True)):
                self.box._store("inbox", original, full=True)
                self.box._store("inbox", dict(hit, **change), full=True, reuse_body=True, search_hit=True)
                self.assertNotIn("body", self.box.read(local))

    def test_auto_refreshes_legacy_records_but_reuses_known_empty_names(self):
        local, = self.client.ingest(details())
        args = dict(local_id=local, limit=100, include_links=False)
        current = read_cache.body(self.box, args)["result"]
        self.assertEqual(current["recipient_names"], {})
        with self.db:
            self.db.execute("UPDATE messages SET details=json_remove(details,'$.recipient_names') WHERE id=?",
                            (local,))
        self.assertIsNone(read_cache.body(self.box, args))
        offline = HxTools(self.box).call_tool("read_message", args)["result"]
        self.assertEqual(offline["body"], current["body"])
        self.assertNotIn("recipient_names", offline)
        self.peer.assert_not_called()

    def test_short_page_repeats_only_within_requested_window(self):
        self.client.ingest(details())
        page = self.client.list_messages("inbox", 40)
        self.assertEqual(len(page), 1)
        hit = read_cache.page(self.client, "inbox", 40, 0)
        self.assertTrue(hit["coverage"]["partial"])
        self.assertEqual(len(hit["result"]), 1)
        self.assertIsNone(read_cache.page(self.client, "inbox", 41, 0))
        self.assertIsNone(read_cache.page(self.client, "inbox", 1, 1))
        read_cache.remember_window(self.box, "inbox", [1])
        self.assertIsNone(read_cache.page(self.client, "inbox", 40, 0))
        read_cache.remember_window(self.box, "inbox", [], requested=10)
        self.assertEqual(read_cache.page(self.client, "inbox", 10, 0)["result"], [])
        read_cache.invalidate(self.box)
        self.assertIsNone(read_cache.page(self.client, "inbox", 10, 0))

    def test_short_filtered_pages_and_local_day_agree(self):
        def page(request):
            at = dict(hx._fields(request))["32.36/32.37/17.34"]
            stamp = 621355968000000000 + (21599 + at) * 10_000_000
            head = element(0, 51, text("Older"))
            return result_page(request, keys=(bytes([at+1]),), more=int(at < 2), offset=at+1).replace(
                head, head + number(0, 53, stamp))
        self.peer.side_effect = page
        args = dict(received_after="1970-01-01", received_before="1970-01-02",
                    time_zone="America/Chicago", auto_page=True, limit=10, offset=0)
        source, result = self.client.query_mail("server", **args)
        self.assertEqual(source, "hx-search")
        self.assertEqual([m["local_id"] for m in result], [2, 3])
        self.assertEqual(self.client.search_coverage["pages"], 3)
        self.assertIsNone(self.client.search_coverage["next_offset"])
        source, cached = self.client.query_mail("local", **args)
        self.assertEqual({m["local_id"] for m in cached}, {2, 3})
        self.assertEqual(self.peer.call_count, 3)

    def test_calendar_boundaries_and_dst(self):
        for start, end, bounds in (
                ("2026-03-08", "2026-03-09", ("2026-03-08T06:00:00", "2026-03-09T05:00:00")),
                ("2026-11-01", "2026-11-02", ("2026-11-01T05:00:00", "2026-11-02T06:00:00"))):
            self.assertEqual(hx_search.bounds(start, end, "America/Chicago"), bounds)
        self.assertEqual(hx_search.server_days(*hx_search.bounds("2026-01-01", "2026-01-02", "Asia/Tokyo")),
                         ("2025-12-31", "2026-01-02"))
        for bad in ("Unknown/Zone", "../invalid", ""):
            with self.assertRaises(MailError):
                hx_search.bounds("2026-01-01", "", bad)

    def test_paging_budget_and_continuation(self):
        def page(request):
            at = dict(hx._fields(request))["32.36/32.37/17.34"]
            return result_page(request, keys=(bytes([at+1]),), more=1, offset=at+1)
        self.peer.side_effect = page
        args = dict(query="Example", limit=20, offset=0, auto_page=True)
        _, result = self.client.query_mail("server", **args)
        self.assertEqual(len(result), 5)
        self.assertEqual(self.client.search_coverage["next_offset"], 5)
        _, result = self.client.query_mail("server", **dict(args, offset=5, limit=1))
        self.assertEqual([m["local_id"] for m in result], [6])
        self.assertEqual(self.client.search_coverage["next_offset"], 6)

    def test_read_initializes_once_even_without_device_number(self):
        with patch.object(LiveSession, "_load_folders", return_value={}):
            session = LiveSession(settings())
        with patch.object(session, "_bootstrap") as initialize, session.read_connection():
            session.envelope("13.31")
            session.envelope("13.31")
            initialize.assert_called_once()
        self.assertIsNone(session._read_pool)
        with patch.object(session, "_bootstrap", side_effect=MailError("error")) as failure, session.read_connection():
            for _ in range(2):
                with self.assertRaises(MailError):
                    session.envelope("13.31")
            self.assertEqual(failure.call_count, 2)

    def test_parallel_batch_commits_in_order_and_limits_body_text(self):
        keys = [b"first", b"second", b"third", b"fourth"]
        for key in keys:
            self.client.ingest(details(item=key))
        sync = Barrier(2, timeout=5)
        def read(key):
            from exchange_mail.hx_client import _decode
            sync.wait()
            return _decode(details(item=key, body=key.decode()), single=True)[0]
        self.client.second_reader = lambda: read
        with patch.object(self.client, "_fetch_key", side_effect=read):
            result = HxTools(self.client).call_tool("read_messages", dict(local_ids=[3, 2, 1, 4], limit=2))["result"]
        self.assertEqual([r["body"] for r in result], ["th", "se", "fi", "fo"])
        self.assertEqual([r["next_offset"] for r in result], [2]*4)
        self.assertEqual(self.box.read(1)["body"], "first")

    def test_parallel_batch_stops_after_failed_pair(self):
        for key in (b"first", b"second", b"third", b"fourth"):
            self.client.ingest(details(item=key))
        spare = Mock(side_effect=MailError("Lost channel", code="hx_channel_error"))
        self.client.second_reader = lambda: spare
        self.peer.return_value = details(item=b"second")
        results = HxTools(self.client).call_tool("read_messages", dict(local_ids=[1, 2, 3, 4]))["result"]
        self.assertEqual([r.get("error") for r in results], ["hx_channel_error", None, "skipped", "skipped"])
        self.peer.assert_called_once()
        spare.assert_called_once()
