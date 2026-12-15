"""Server search and folder behavior, with generated mail and no network access."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from test_mail import database_text
from exchange_mail import MailError, auth, hx, hx_frames, hx_search, mcp_server
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from hx_live_provider.hx_live import directory
from test_hx import binary, element, envelope, reply_envelope, text
from test_hx_client import details
from test_hx_session import Peer
from test_hx_writes import number


def result_page(request, keys=(b"old-item",), *, parent=b"archive-key", status=200, more=0,
                offset=1, wrong_id=False):
    fields = dict(hx._fields(request))
    ids = (element(18, 47, text("wrong" if wrong_id else fields["32.36/18.47"]))
           + number(4, 58, fields["32.36/4.58"])
           + element(18, 48, text(fields["32.36/18.48"])))
    def hit(key):
        folder = element(1, 21, element(21, 27, binary(parent)) + number(0, 8, 6))
        header = element(21, 27, binary(key)) + folder + element(0, 51, text("Older"))
        return element(20, 54, element(13, 34, header))
    items = b"".join(map(hit, keys)) + number(6, 52, more) + number(17, 34, offset)
    return hx.HEADER + element(32, 36, ids + element(32, 38, element(32, 39, items))
                               + number(20, 19, status))


class SearchTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        for guard in (patch.object(auth, "STATE", self.path),
                      patch("requests.post", side_effect=AssertionError("unexpected network"))):
            guard.start()
            self.addCleanup(guard.stop)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.peer = Mock(side_effect=result_page)

    def client(self, account="one"):
        c = HxClient(self.db, account, self.peer, Peer.options, operations={"32.36", "13.31"})
        c.references = directory.References(account)
        return c

    def test_filters(self):
        self.assertEqual(hx_search.expression("A OR B", sender="someone", subject="annual invoice",
            received_after="2025-01-01", received_before="2026-01-01", unread_only=True, has_attachments=True),
            '(A OR B) AND from:"someone" AND subject:"annual invoice" AND received:>=2025-01-01'
            ' AND received:<2026-01-01 AND hasattachment:yes AND isread:false')
        for opts in ({}, {"subject": '"'}, {"received_after": "2025-02-29"},
                     {"received_after": "2025-01-01", "received_before": "2025-01-01"}):
            with self.assertRaises(MailError):
                self.client().search(**opts)
        self.peer.assert_not_called()

    def test_correlated_paging_deduplicates_across_calls(self):
        self.peer.side_effect = lambda req: result_page(req, (b"first", b"second"), more=1, offset=2)
        args = {"query": "old private words", "limit": 2}
        page1 = HxTools(self.client()).call_tool("search_mail", args)
        self.assertEqual(page1["source"], "hx-search")
        self.assertEqual(page1["coverage"]["next_offset"], 2)
        with self.assertRaises(MailError):
            self.client("two").search(**args, offset=2)
        with self.assertRaises(MailError):
            self.client().search("different", offset=2)
        self.peer.side_effect = lambda req: result_page(req, (b"first", b"third"), offset=4)
        page2 = HxTools(self.client()).call_tool("search_mail", dict(args, offset=2))
        self.assertEqual(page2["coverage"]["next_offset"], 4)
        self.assertEqual([r["local_id"] for r in page2["result"]], [3])
        a, b = [dict(hx._fields(call.args[0])) for call in self.peer.call_args_list]
        for path in ("32.36/18.47", "32.36/18.48"):
            self.assertEqual(a[path], b[path])
        self.assertEqual(b["32.36/32.37/17.34"], 2)
        self.assertEqual(b["32.36/32.37/33.13"], 1)
        self.assertNotIn(args["query"], database_text(self.db))

    def test_full_page_can_continue_despite_negative_more_flag(self):
        c = self.client()
        c.search("old", limit=1)
        self.assertEqual(c.search_coverage["next_offset"], 1)
        self.peer.side_effect = lambda req: result_page(req, (), offset=1)
        self.assertEqual(self.client().search("old", limit=1, offset=1), [])

    def test_expired_and_restarted_continuations(self):
        cache = self.client().cache
        current = hx_search.Continuation(cache, "query", "all", 0)
        current.save([1], 1)
        pending = hx_search.Continuation(cache, "query", "all", 1)
        hx_search.Continuation(cache, "query", "all", 0).save([2], 1)
        with self.assertRaises(MailError):
            pending.save([3], 2)
        resumed = hx_search.Continuation(cache, "query", "all", 1)
        self.assertEqual(resumed.seen, {2})
        with self.db:
            self.db.execute("UPDATE hx_search_pages SET fetched=0")
        with self.assertRaises(MailError):
            hx_search.Continuation(cache, "query", "all", 1)

    def test_folder_import_requires_correct_account_and_unique_keys(self):
        from capture.import_folders import directory as import_index
        inbox, drafts = b"inbox-key", b"drafts-key"
        manifest = {"1": {"role": "inbox", "name": "Inbox"},
                    "2": {"role": "drafts", "name": "Drafts"}}
        observation = {"event": "request", "root": "32.36", "slot": 2,
                       "refs": [{"path": "32.36/32.37/21.38", "key": drafts.hex()}]}
        rows = import_index([observation], manifest, inbox, drafts)
        self.assertEqual(len(directory.entries(rows)), 2)
        with self.assertRaises(ValueError):
            import_index([observation], manifest, inbox, b"another-account")
        with self.assertRaises(ValueError):
            directory.entries(rows + rows)

    def test_no_stale_results_or_ingestion_on_failure(self):
        c = self.client()
        c.ingest(details())
        self.peer.side_effect = lambda req: result_page(req, (), offset=0)
        self.assertEqual(c.search("absent"), [])
        for opts in ({"wrong_id": True}, {"status": 500}, {"more": 1, "offset": 0}):
            self.peer.side_effect = lambda req: result_page(req, **opts)
            with self.assertRaises(MailError):
                c.search("old")
        self.assertEqual(c.cache.status()["messages"], 1)

    def test_search_then_read_in_another_session(self):
        row, = self.client().search("old")
        self.assertNotIn("body", row)
        self.assertIsNone(self.client("two").references.find(row["id"]))
        self.peer.side_effect = lambda req: details(b"old-item", b"archive-key", 6)
        c = self.client()
        self.assertEqual(c.read(row["local_id"])["body"], "Body")
        self.assertIn(row["folder_id"], c.references.folders())
        self.assertFalse(self.client("two").references.folders())

    def test_scope_paths_and_wrong_parent(self):
        c = self.client()
        keys = (b"archive-key", b"child-key", b"other-key")
        rows = [{"key": keys[0].hex(), "role": "archive", "name": "Archive"},
                {"key": keys[1].hex(), "parent": keys[0].hex(), "name": "Reports"},
                {"key": keys[2].hex(), "name": "Reports"}]
        directory.save("one", rows)
        self.assertFalse(directory.load("two"))
        for fid, (key, meta) in directory.load("one").items():
            c.folder_keys[fid] = key
            c.cache._store_folder(meta)
        with self.assertRaises(MailError) as exc:
            c.search("old", folder="Reports")
        self.assertEqual(exc.exception.code, "ambiguous_folder")
        with self.assertRaises(MailError):
            c.search("old", folder="archive/reports")
        self.assertEqual(c.cache.status()["messages"], 0)
        self.assertEqual(len(c.search("old", folder="ARCHIVE")), 1)
        self.assertEqual(dict(hx._fields(self.peer.call_args.args[0]))["32.36/32.37/21.38"], keys[0])

    def test_mcp_search_skips_window(self):
        peer = Peer()
        peer.supported_operations = {"32.36"}
        peer.initial_documents = Mock(side_effect=AssertionError("unexpected window"))
        peer.envelope = lambda op: envelope(family="search")
        def post(frame):
            env, request = hx_frames.split_request(frame)
            return hx_frames.pack(reply_envelope(env), result_page(request))
        peer.post = post
        entry = Mock()
        entry.load.return_value = peer.open
        with patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)), \
                patch("exchange_mail.hx_session.entry_points", return_value=(entry,)):
            bridge = mcp_server.MailBridge()
            data = bridge.call("search_mail", {"subject": "Older"})
        self.assertEqual(data["source"], "hx-search")
        self.assertFalse(data["coverage"]["partial"])
        self.assertEqual(len(data["result"]), 1)
        peer.initial_documents.assert_not_called()

    def test_watch_only_reports_changes(self):
        peer = Peer()
        peer.initial_documents = Mock(side_effect=[[details()], [details(subject="New subject"), details(b"new")]])
        entry = Mock()
        entry.load.return_value = peer.open
        out = StringIO()
        with patch.object(mail_cli, "connect", side_effect=lambda: connect(self.path)), \
                patch("exchange_mail.hx_session.entry_points", return_value=(entry,)), \
                patch.object(sys, "argv", ["mail", "--json", "--hx-session", "fake", "watch", "--iterations", "2"]), \
                patch("mail_cli.time.sleep") as sleep, redirect_stdout(out):
            mail_cli.main()
        a, b = [json.loads(line)["result"] for line in out.getvalue().splitlines()]
        self.assertTrue(a["baseline"])
        self.assertEqual((b["changed"], b["entered"], b["left"]), (1, 1, 0))
        self.assertNotIn("New subject", out.getvalue())
        sleep.assert_called_once_with(60)
        self.assertEqual(peer.operations, [])
