"""Message labels are independent of Outlook's master category palette."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from exchange_mail import MailError, hx, read_cache
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from test_hx import binary, element, text
from test_hx_client import details
from test_hx_session import Peer
from test_live_search import result_page
from test_mail import isolated_keychain

ACK = hx.HEADER + element(26, 16, b"")


class MessageCategories(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = connect(Path(tmp.name))
        self.addCleanup(self.db.close)
        self.peer = Mock()
        self.client = HxClient(self.db, "test", self.peer, Peer.options, operations={"13.31", "26.16", "32.36"})
        self.box = self.client.cache
        self.tools = HxTools(self.client, allow_writes=True)

    def operations(self):
        return [next(hx._fields(call.args[0]))[0] for call in self.peer.call_args_list]

    def test_preview_and_verify_reordered_labels_without_extra_reads(self):
        labels = ["Legacy label", "Équipe"]
        first = details(categories=labels)
        self.client.ingest(first)
        self.client.ingest(details(b"second"))
        rows = self.client.list_messages("inbox")
        self.assertEqual({row["local_id"]: row["categories"] for row in rows}, {1: labels, 2: []})
        self.peer.assert_not_called()
        self.peer.return_value = first
        preview = self.client.change_property(1, category="New", add=True, preview=True)
        self.assertEqual(preview["categories"], labels)
        self.assertEqual(preview["expected_categories"], labels + ["New"])
        self.assertEqual(self.peer.call_count, 1)
        done = details(categories=["New", *labels])
        self.peer.side_effect = [first, ACK, done, done]
        result = self.client.change_property(1, category="New", add=True)
        self.assertTrue(result["readback_verified"])
        self.assertEqual(result["categories"], ["New", *labels])
        self.assertEqual(self.box.read(1)["categories"], result["categories"])
        self.assertEqual(self.box.search(local_ids=[1])[0]["categories"], result["categories"])
        self.assertEqual(self.client.change_property(1, category="New", add=True)["outcome"], "unchanged")
        self.assertEqual(self.operations(), ["13.31", "13.31", "26.16", "13.31", "13.31"])
        self.assertIsNotNone(read_cache.body(self.box, {"local_id": 2}))

    def test_uncertain_stops_batch_without_retry(self):
        self.client.ingest(details())
        self.client.ingest(details(b"other"))
        before = details(categories=["Keep"])
        for wrong in (before, details(categories=["New"]), details(categories=["Keep", "New", "Other"]),
                      details(parent=b"moved", categories=["Keep", "New"]), TimeoutError("secret")):
            self.peer.reset_mock()
            self.peer.side_effect = [before, ACK, wrong]
            result = self.tools.call_tool("set_categories", {
                "local_ids": [1, 2], "category": "New", "add": True, "preview": False})["result"]
            self.assertEqual(result["counts"], {"unconfirmed": 1, "skipped": 1})
            self.assertFalse(result["ok"])
            self.assertNotIn("secret", str(result))
            self.assertEqual(self.operations(), ["13.31", "26.16", "13.31"])

    def test_malformed_or_ambiguous_names_prevent_writes(self):
        self.client.ingest(details())
        marked = details(categories=["Keep"])
        for bad in (b"", binary(b"Keep"), text("Keep") + text("Other"), element(0, 9, text("Other"))):
            self.peer.return_value = marked.replace(element(5, 12, text("Keep")), element(5, 12, bad))
            with self.assertRaises(MailError) as error:
                self.client.change_property(1, category="Keep", add=False)
            self.assertEqual(error.exception.code, "invalid_hx_reply")
        self.peer.return_value = marked
        with self.assertRaises(MailError) as error:
            self.client.change_property(1, category="keep", add=False)
        self.assertEqual(error.exception.code, "category_conflict")
        self.assertEqual(self.operations(), ["13.31"] * 5)

    def test_search_only_reuses_labels_for_same_version_and_folder(self):
        msg = dict(id="a", subject="Question", folder_id="A", change_key="one")
        with self.db:
            for delta, expected in (({}, ["Keep"]), ({"change_key": "two"}, None),
                                    ({"folder_id": "B"}, None), ({"categories": []}, [])):
                self.box._store("inbox", dict(msg, categories=["Keep"]), full=True)
                hit = dict(msg, categories=None) | delta
                local = self.box._store("inbox", hit, full=True, reuse_body=True, search_hit=True)
                self.assertEqual(self.box.read(local)["categories"], expected)
                self.assertEqual(self.box.search()[0]["categories"], expected)

    def test_search_fetches_only_unknown_labels_without_returning_bodies(self):
        def exchange(request):
            if next(hx._fields(request))[0] == "13.31":
                return details(b"missing", b"archive-key", 6, subject="Older", categories=["Extra"], body="secret")
            head = element(0, 51, text("Older"))
            return result_page(request, (b"known", b"missing")).replace(
                head, head + element(5, 12, text("Known")), 1)
        self.peer.side_effect = exchange
        args = dict(query="Older")
        rows = self.tools.call_tool("search_mail", args)["result"]
        self.assertEqual([r["categories"] for r in rows], [["Known"], None])
        self.assertEqual(self.peer.call_count, 1)
        self.tools.call_tool("search_mail", dict(args, source="local", include_categories=True))
        self.assertEqual(self.peer.call_count, 1)
        rows = self.tools.call_tool("search_mail", dict(args, include_categories=True))["result"]
        self.assertEqual([r["categories"] for r in rows], [["Known"], ["Extra"]])
        self.assertNotIn("secret", str(rows))
        self.assertEqual(self.peer.call_count, 3)
        self.assertEqual(self.client.search_coverage["category_lookups"], 1)
        cached = self.tools.call_tool("search_mail", dict(args, source="auto", include_categories=True))
        self.assertEqual(cached["source"], "hx-cache")
        self.assertNotIn("category_lookups", cached["coverage"])
        self.assertEqual(self.peer.call_count, 3)

    def test_category_lookup_failure_preserves_search_results_and_cursor(self):
        def exchange(request):
            if next(hx._fields(request))[0] == "13.31":
                raise TimeoutError("private")
            return result_page(request, (b"one", b"two"), more=1, offset=2)
        self.peer.side_effect = exchange
        response = self.tools.call_tool("search_mail", dict(query="Older", include_categories=True))
        self.assertEqual(response["coverage"]["next_offset"], 2)
        self.assertEqual([m["categories_error"] for m in response["result"]], ["hx_channel_error", "skipped"])
        self.assertTrue(all(m["categories"] is None for m in response["result"]))
        self.assertEqual(self.operations(), ["32.36", "13.31"])
