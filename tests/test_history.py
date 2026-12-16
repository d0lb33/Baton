"""Offline Outlook searches and interrupted downloads with no credentials or network."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, local_search
from exchange_mail.cache import connect, hx_account, Mailbox
from exchange_mail.history import History
from exchange_mail.hx_tools import HxTools
from test_live_search import result_page
from test_hx_client import HxClient
from test_hx_session import Peer


class Fixture(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        self.cache = Mailbox(self.db, hx_account("one"))

    def add(self, key, **fields):
        msg = dict(id=key, subject="Café invoice", received="2025-04-23T12:00:00Z",
                   from_name="Anna Lee", preview="Annual report", is_read=False, has_attachments=True,
                   attachments=[{"name": "a+b.pdf", "id": "file"}], to=["someone@example.org"])
        msg.update(fields)
        with self.db:
            return self.cache._store("inbox", msg, full=True)


class LocalSearch(Fixture):
    def test_queries_match_with_and_without_fts(self):
        a = self.add("a", body="Budget & staffing", **{"from": "sales@example.org"})
        b = self.add("b", subject="Revised numbers", from_name="Bruce", body="Budget",
                     received="2025-05-01T00:00:00Z", has_attachments=False, is_read=True)
        for indexed in (local_search.available(self.db), False):
            with patch.object(local_search, "available", return_value=indexed):
                for query, result in [
                    ('from:"Anna Lee" hasattachments:yes isread:false', [a]),
                    ('subject:(invoice OR "Revised numbers") -from:Bruce', [a]),
                    ('(subject:invoice OR body:budget) AND NOT received:>=2025-05-01', [a]),
                    ('received:04/23/2025..04/30/2025', [a]),
                    ('received:>=2025-05-01 isread:yes', [b]),
                    ('attachment:"a+b.pdf" AND to:someone', [b, a]),
                    ('from:sales@example.org subject:CAFÉ', [a]),
                    ('"budget & staffing"', [a]),
                    ('isread:yes OR isread:no', [b, a]),
                    ('subject:"a\' OR 1=1 --"', []),
                ]:
                    with self.subTest(query=query, indexed=indexed):
                        self.assertEqual([m["local_id"] for m in self.cache.search(query, outlook=True, time_zone="UTC")], result)

    def test_index_has_no_stale_text_or_cross_account_results(self):
        self.add("a", body="unshared")
        other = Mailbox(self.db, hx_account("other"))
        self.assertFalse(other.search("unshared", outlook=True))
        self.add("a", body="new-text")
        self.assertFalse(self.cache.search("unshared", outlook=True))
        self.assertEqual(len(self.cache.search("new-text", outlook=True)), 1)
        with self.db:
            self.db.execute("DELETE FROM messages")
        self.assertFalse(self.cache.search("new-text", outlook=True))

    def test_auto_checks_missing_mail_and_reuses_recent_confirmed_matches(self):
        calls = []
        def peer(request):
            calls.append(request)
            return result_page(request)
        c = HxClient(self.db, "one", peer, Peer.options, operations={"32.36"})
        tools = HxTools(c)
        def search(source, query='subject:Older'):
            return tools.call_tool("search_mail", {"source": source, "query": query})
        self.assertEqual(search("local")["result"], [])
        self.assertFalse(calls)
        self.assertEqual(search("auto")["source"], "hx-search")
        self.assertEqual(search("auto")["source"], "hx-cache")
        self.assertEqual(len(calls), 1)
        self.assertEqual(search("server")["source"], "hx-search")
        self.assertEqual(search("auto", "category:blue")["source"], "hx-search")
        self.assertEqual(search("local", "category:blue")["result"], [])
        with self.db:
            self.db.execute("UPDATE hx_query_results SET fetched=0")
        self.assertEqual(search("auto")["source"], "hx-search")

    def test_exact_category_search_excludes_unknown_even_when_negated(self):
        a = self.add("a", categories=["Blue", "Needs review"])
        b = self.add("b", categories=[])
        self.add("unknown")
        self.add("missing", categories=None)
        for expr, expected in [('category:"Needs Review"', [a]), ('category:blu', []),
                               ('NOT category:blue', [b]), ('categories:blue isread:no', [a])]:
            self.assertEqual([m["local_id"] for m in self.cache.search(expr, outlook=True)], expected)

    def test_invalid_queries(self):
        for q in ('subject:', 'from:"bad', 'test AND', 'NOT', '((word)', 'unsupported:field',
                  'received:2026-02-31', 'NOT ' * 100 + 'x'):
            with self.assertRaises(MailError):
                self.cache.search(q, outlook=True)


class HistoryTest(Fixture):
    supports_search = True

    def require_tool(self, name):
        self.assertEqual(name, "read_message")

    def setUp(self):
        super().setUp()
        self.requests = []
        self.reads = []
        self.source = {"a": "2025-04-22", "b": "2025-04-23", "c": "2025-04-24"}

    def search(self, *, folder, limit, received_after, received_before, offset, namespace):
        self.requests.append((received_after, received_before, offset))
        keys = sorted([k for k, d in self.source.items() if received_after <= d < received_before], reverse=True)
        following = offset + 2 if len(keys) > offset + 2 else None
        self.search_coverage = {"next_offset": following, "partial": bool(following)}
        ids = [self.add(k, received=self.source[k] + "T13:00:00Z") for k in keys[offset:offset+2]]
        return self.cache.search(local_ids=ids)

    def read(self, local):
        self.reads.append(local)
        msg = self.cache.read(local)
        msg["body"] = "searchable full text"
        with self.db:
            self.cache._store("inbox", msg, full=True)
        return msg

    def test_pause_reopen_resume_and_reuse(self):
        job = History(self.cache, "inbox", "2025-04-22", "2025-04-25")
        data = job.run(self, max_requests=1)
        self.assertEqual((data["messages"], data["state"]), (2, "scanning"))
        with closing(connect(self.root)) as db:
            self.cache = Mailbox(db, hx_account("one"))
            job = History(self.cache, "inbox", "2025-04-22", "2025-04-25")
            data = job.run(self, max_requests=2)
            self.assertEqual((data["messages"], data["bodies"]), (3, 1))
            self.assertEqual(job.run(self)["state"], "finished")
            self.assertEqual(job.run(self)["requests_this_run"], 0)
            self.assertEqual(len(self.cache.search("body:searchable", outlook=True)), 3)
            self.assertEqual(len(self.reads), 3)
            self.assertEqual(History(Mailbox(db, hx_account("two")), "inbox").report()["state"], "not_started")

    def test_unbounded_history_splits_and_deduplicates(self):
        job = History(self.cache, "all", before="2025-04-25")
        info = job.run(self, max_requests=12, summaries_only=True)
        self.assertEqual((info["state"], info["messages"]), ("summaries_scanned", 3))
        self.assertFalse(self.reads)
        self.assertTrue(any(q[0] for q in self.requests))
        self.assertEqual(job.run(self)["bodies"], 3)

    def test_expired_cursor_and_body_failure_resume(self):
        job = History(self.cache, "all", "2025-04-22", "2025-04-25")
        job.run(self, max_requests=1)
        original = self.search
        def expired(**kw):
            if kw["offset"]:
                raise MailError("expired", code="hx_search_expired")
            return original(**kw)
        with patch.object(self, "search", expired):
            self.assertEqual(job.run(self, max_requests=1)["messages"], 2)
        with patch.object(self, "read", side_effect=MailError("interrupted")), self.assertRaises(MailError):
            job.run(self)
        self.assertEqual(job.report()["pending"], 3)
        self.assertEqual(job.run(self)["bodies"], 3)

    def test_background_resumes_and_catches_up_after_sleep(self):
        from datetime import date
        from threading import Event
        from exchange_mail.background import _history
        config = dict(start="2025-04-24", days=7, attachments=False)
        def step():
            return _history(self, "inbox", config, date(2025, 4, 28), Event())
        first, busy = step()
        self.assertTrue(busy)
        self.assertEqual(first["requests_this_run"], 3)
        second, busy = step()
        self.assertTrue(busy)
        self.assertEqual(second["state"], "finished")
        self.source["new"] = "2025-04-27"
        last, busy = step()
        self.assertFalse(busy)
        self.assertEqual((last["after"], last["before"]), ("2025-04-24", "2025-04-29"))
        self.assertEqual(self.cache.read(4)["body"], "searchable full text")
        self.assertEqual(step()[0]["requests_this_run"], 0)
