"""Public search contract. All hits, folders, histories and body reads are synthetic."""
from unittest.mock import Mock, patch

import mail_cli
from exchange_mail import MailError, hx, mcp_server, read_cache, result_view
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools, validate_arguments
from exchange_mail.search_engine import local_page
from exchange_mail.search_match import Plan
from test_history import Fixture
from test_hx import element, text
from test_hx_client import details
from test_hx_session import Peer
from test_live_search import result_page


class SearchExperience(Fixture):
    def setUp(self):
        super().setUp()
        self.peer = Mock(side_effect=result_page)
        self.client = HxClient(self.db, "one", self.peer, Peer.options, operations={"32.36", "13.31"})
        self.tools = HxTools(self.client)

    def search(self, query, **args):
        return self.tools.call_tool("search_mail", dict(query=query, **args))

    def test_deep_expands_positive_phrases_only_and_returns_evidence(self):
        query = '("inventory register" OR "asset register") NOT subject:"ignore me"'
        plan = Plan(dict(query=query), True)
        self.assertIn('("inventory" AND "register")', plan.query)
        self.assertIn('NOT subject:"ignore me"', plan.query)
        self.assertFalse(plan.evaluate(dict(body="register inventory", subject="Other"))[0])
        self.assertFalse(plan.evaluate(dict(body="asset register", subject="ignore me"))[0])
        state, match = plan.evaluate(dict(body="unrelated " * 50 + "Asset REGISTER", subject="Other"))
        self.assertTrue(state)
        self.assertIn("Asset REGISTER", match["excerpt"])
        self.assertLess(len(match["excerpt"]), 100)
        self.assertIsNone(plan.evaluate(dict(subject="Other", preview="inventory"))[0])
        self.assertTrue(Plan(dict(query="inventory register")).evaluate(
            dict(subject="Inventory", body="Register"))[0])

    def test_deep_rejects_unrelated_hit_and_hides_body(self):
        def reply(request):
            if next(hx._fields(request))[0] == "32.36":
                return result_page(request, (b"old-item", b"other", b"other"))
            if self.peer.call_count == 2:
                return details(b"old-item", b"archive-key", 6, subject="Older", body="Register inventory")
            return details(b"other", b"archive-key", 6, subject="Older", body="an INVENTORY register here")
        self.peer.side_effect = reply
        data = self.search('"inventory register"', deep=True)
        row, = data["result"]
        self.assertNotIn("body", row)
        self.assertEqual(row["match"]["field"], "body")
        self.assertIn("INVENTORY register", row["match"]["excerpt"])
        coverage = data["coverage"]
        self.assertEqual(coverage["duplicates"], 1)
        self.assertEqual(coverage["detail_reads"], 2)
        self.assertEqual(coverage["excluded_nonmatches"], 1)
        self.assertTrue(coverage["complete"])
        self.assertEqual(self.peer.call_count, 3)

    def test_normal_verify_budget_and_access_failure(self):
        keys = [bytes([i]) for i in range(1, 7)]
        def reply(request):
            if next(hx._fields(request))[0] == "32.36":
                return result_page(request, keys)
            return details(keys[self.peer.call_count-2], b"archive-key", 6, subject="Older", body="Miss")
        self.peer.side_effect = reply
        data = self.search('"exact phrase"')
        self.assertEqual(data["coverage"]["detail_reads"], 4)
        self.assertEqual(data["coverage"]["unverified"], 2)
        self.assertTrue(all(r["match"] == {"verified": False} for r in data["result"]))
        self.peer.reset_mock()
        def denied(request):
            if self.peer.call_count == 1:
                return result_page(request)
            raise MailError("refused", code="hx_access_denied")
        self.peer.side_effect = denied
        with self.assertRaisesRegex(MailError, "refused"):
            self.search("body:keyword", deep=True)
        self.assertEqual(self.peer.call_count, 2)

    def test_budgeted_search_can_resume(self):
        def reply(request):
            if next(hx._fields(request))[0] == "32.36":
                limit = dict(hx._fields(request))["32.36/32.37/3.35"]
                self.assertEqual(limit, 32)
                return result_page(request, [bytes([n]) for n in range(32)], more=1, offset=32)
            return details(bytes([self.peer.call_count-2]), b"archive-key", 6, subject="Older", body="No")
        self.peer.side_effect = reply
        page = self.search("body:keyword", deep=True, limit=50, auto_page=True)
        self.assertEqual(page["result"], [])
        self.assertTrue(page["coverage"]["has_more"])
        self.assertEqual(page["coverage"]["next_offset"], 32)
        self.assertIn("work_budget", page["coverage"]["incomplete_reasons"])
        self.peer.side_effect = lambda req: result_page(req, (), offset=32)
        last = self.search("body:keyword", deep=True, offset=32)
        self.assertTrue(last["coverage"]["complete"])
        self.assertTrue(last["coverage"]["suggestions"])

    def test_skips_are_not_more_pages(self):
        marker = element(0, 51, text("Older"))
        self.peer.side_effect = lambda req: result_page(req, (b"ok", b"unsupported"), more=1, offset=2).replace(
            marker, marker + element(64, 18, text("IPM.Other")), 1)
        first = self.search("older")
        self.assertEqual(first["coverage"]["skipped_hits"], 1)
        self.peer.side_effect = lambda req: result_page(req, (), offset=2)
        last = self.search("older", offset=2)["coverage"]
        self.assertIsNone(last["next_offset"])
        self.assertFalse(last["has_more"])
        self.assertFalse(last["complete"])
        self.assertEqual(last["incomplete_reasons"], ["undecodable_hits"])

    def test_signed_and_meeting_messages(self):
        marker = element(0, 51, text("Older"))
        for kind, item_type in (("IPM.Note.SMIME.MultipartSigned", "signed_mail"),
                                ("IPM.Schedule.Meeting.Request", "meeting_request"),
                                ("IPM.Schedule.Meeting.Resp.Pos", "meeting_response")):
            self.peer.side_effect = lambda req: result_page(req).replace(
                marker, marker + element(64, 18, text(kind)))
            result = self.search("Older")
            self.assertEqual(result["result"][0]["item_type"], item_type)
            self.assertNotIn("skipped_hits", result["coverage"])

    def test_auto_supplements_only_after_outlook_and_pages_cache(self):
        for k in "abc":
            self.add(k, subject="Older")
        first = self.search("Older", source="auto", limit=2)
        self.assertEqual(first["coverage"]["cache_only_hits"], 1)
        self.assertNotIn("cached_only", first["result"][0])
        self.assertTrue(first["result"][1]["cached_only"])
        cursor = first["coverage"]["next_offset"]
        self.assertIsNotNone(cursor)
        with self.assertRaises(MailError):
            self.search("Other", offset=cursor, source="auto", limit=2)
        last = self.search("Older", offset=cursor, source="auto", limit=2)
        self.assertEqual(len({r["local_id"] for r in first["result"] + last["result"]}), 4)
        self.assertEqual(self.peer.call_count, 1)
        self.assertFalse(last["coverage"]["has_more"])
        self.assertIn("cached_supplement", last["coverage"]["incomplete_reasons"])
        self.assertEqual(len(self.search("Older", source="server")["result"]), 1)
        first = self.search("Older", source="auto", limit=2)
        read_cache.invalidate(self.cache)
        with self.assertRaises(MailError):
            self.search("Older", source="auto", offset=first["coverage"]["next_offset"])

    def test_local_calendar_matches_structured_filter_and_negated_missing_body(self):
        for n, stamp in enumerate(("2026-03-08T05:59:59Z", "2026-03-08T06:00:00Z",
                                   "2026-03-09T04:59:59Z", "2026-03-09T05:00:00Z")):
            self.add(str(n), received=stamp, body="hello")
        self.add("unknown", subject="No body")
        options = dict(time_zone="America/Chicago", source="local")
        raw = self.search("received:2026-03-08", **options)
        filtered = self.search("", received_after="2026-03-08", received_before="2026-03-09", **options)
        self.assertEqual(raw["result"], filtered["result"])
        self.assertEqual(len(raw["result"]), 2)
        candidate = Plan(dict(options, query="received:2026-03-08 hasattachment:yes")).query
        self.assertIn("received:>=2026-03-08 AND received:<2026-03-10", candidate)
        self.assertIn("hasattachment:yes", candidate)
        self.assertEqual(len(self.search("NOT body:missing", **options)["result"]), 4)
        self.peer.assert_not_called()

    def test_cache_paging_history_and_unsupported_query(self):
        for key in "ab":
            self.add(key, body="sample")
        with self.db:
            self.db.execute("INSERT INTO hx_history(account,scope,since,until_day,snapshot_end,ranges) "
                            "VALUES(?, 'all', '', '', '2026-03-01', '[]')", (self.cache.account,))
        options = dict(query="sample", limit=1, offset=0)
        first, info = local_page(self.cache, options)
        self.assertEqual(info["mirror"]["before"], "2026-03-01")
        second, end = local_page(self.cache, dict(options, offset=info["next_offset"]))
        self.assertNotEqual(first, second)
        self.assertFalse(end["has_more"])
        self.assertTrue(end["local_only"])
        self.peer.assert_not_called()
        data = self.search("otherfield:sample", source="auto")
        self.assertIn("outlook_only_syntax", data["coverage"]["incomplete_reasons"])
        self.assertFalse(data["result"][0]["match"]["verified"])

    def test_compact_size_paths_and_labels(self):
        with self.db:
            self.cache._store_folder(dict(folder_id="p", display_name="Work"))
            self.cache._store_folder(dict(folder_id="f", display_name="Reports", parent_folder_id="p"))
        rows = [dict(local_id=i, subject="Quarterly planning records", email_id="long" * 50,
                     change_key="c"*64, id="a"*80, folder="unknown", folder_id="f", categories=None,
                     preview="t"*400, received="2025-12-03T09:55:53Z", conversation_id="z"*90,
                     from_name="Example User", **{"from": "someone@example.org"}) for i in range(50)]
        rows[1]["categories"] = []
        result = result_view.project("search_mail", rows, "compact", paths=self.cache.folder_paths())
        self.assertNotIn("categories", result[0])
        self.assertEqual(result[1]["categories"], [])
        self.assertEqual(result[0]["folder"], "Work/Reports")
        self.assertLess(len(mcp_server._result(dict(result=result)).content[0].text.encode()), 15000)
        self.assertNotIn("email_id", result[0])
        self.assertEqual(result_view.project("search_mail", rows, "full")[0]["id"], rows[0]["id"])
        self.assertFalse(result_view.project("search_mail", rows, "minimal")[0]["folder_resolved"])
        selected = result_view.project("search_mail", rows, "compact", ["subject"], self.cache.folder_paths())
        self.assertEqual(set(selected[0]), {"local_id", "subject"})

    def test_cli_and_mcp_projection(self):
        args = mail_cli.cli().parse_args(["--json", "search", "test", "--deep", "--fields", "subject,from"])
        self.assertTrue(args.deep)
        self.assertEqual(args.fields, ["subject", "from"])
        with patch.object(mcp_server, "connect", side_effect=lambda: connect(self.root)), \
                patch("exchange_mail.auth.session", return_value={"account": "one"}):
            bridge = mcp_server.MailBridge(offline="cache")
            self.add("a", subject="test")
            data = bridge.call("search_mail", dict(query="test", fields=["subject"]))
            self.assertEqual(set(data["result"][0]), {"local_id", "subject"})
            self.assertNotIn("sent_coverage", data)
            schema = bridge.catalog["search_mail"]["inputSchema"]
            for bad in (dict(detail="bogus"), dict(fields=["body"]), dict(fields=["subject", "subject"])):
                with self.assertRaises(MailError):
                    validate_arguments(schema, bad)

    def test_category_enrichment_supplies_evidence_in_the_same_call(self):
        def reply(request):
            if next(hx._fields(request))[0] == "32.36":
                return result_page(request)
            return details(b"old-item", b"archive-key", 6, subject="Older", categories=["Blue"])
        self.peer.side_effect = reply
        data = self.search("category:Blue", include_categories=True)
        self.assertEqual(data["coverage"]["verified"], 1)
        self.assertEqual(data["result"][0]["categories"], ["Blue"])
        self.assertNotIn("unverified", data["coverage"])
        self.assertTrue(data["coverage"]["complete"])
        self.assertEqual(self.peer.call_count, 2)

    def test_tail_deduplicates_when_cache_positions_change(self):
        for key in "abc":
            self.add(key, subject="Older")
        first = self.search("Older", source="auto", limit=2)
        self.add("new", subject="Older", received="2026-05-01T00:00:00Z")
        second = self.search("Older", source="auto", limit=3, offset=first["coverage"]["next_offset"])
        self.assertEqual(len({r["local_id"] for r in first["result"] + second["result"]}), 5)
        self.assertFalse(second["coverage"]["has_more"])
        self.assertEqual(self.peer.call_count, 1)
