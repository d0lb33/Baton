"""Read-only provider dispatch without account credentials or network access."""
import unittest
from unittest.mock import Mock, call

from exchange_mail import MailError, imap_tools
from exchange_mail.imap_client import ImapMailbox


class ImapToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(next_offset=None, total_count=1)
        self.cache = self.client.cache = Mock(spec=ImapMailbox)
        self.row = {"local_id": 17, "id": "private", "subject": "Letter", "from_name": "Alex",
                    "from": "a@example.com", "is_read": False}
        self.file_id = "imap-file:" + "e" * 64

    def tool(self, name, **args):
        return imap_tools.call(self.client, name, args)

    def test_validate_before_client_access(self):
        self.assertEqual(imap_tools.SUPPORTED_TOOLS, {
            "list_folders", "list_messages", "read_message", "read_messages",
            "list_attachments", "read_attachment", "search_mail"})
        for name, args in (
            ("create_draft", {}), ("set_read_state", {"local_id": 17, "is_read": True}),
            ("download_attachments", {"local_id": 17}), ("read_message", {"local_id": True}),
            ("read_message", {"email_id": "hx1.AA." + "A"*22}), ("read_message", {"local_id": 1, "bad": 0}),
            ("read_message", {"local_id": 1, "include_links": 1}), ("read_message", {}),
            ("read_message", {"local_id": 1, "email_id": "imap1." + "a"*64 + ".3.4"}),
            ("read_message", {"email_id": "imap1." + "a"*64 + ".3.4294967296"}),
            ("list_messages", {"include_replies": True}), ("list_messages", {"limit": 101}),
            ("list_messages", {"folder": "  "}), ("read_messages", {"local_ids": [1, 1]}),
            ("read_messages", {"local_ids": [1], "limit": 4097}),
            ("read_attachment", {"local_id": 1, "attachment_id": "hx-file:" + "a"*64}),
            ("read_attachment", {"local_id": 1, "attachment_id": self.file_id, "offset": -1}),
            ("search_mail", {"folder": "  "}),
            ("search_mail", {"folder": "Inbox", "deep": True}),
            ("search_mail", {"folder": "Inbox", "received_after": "2026-06-31"}),
            ("search_mail", {"folder": "Inbox", "has_attachments": True}),
            ("search_mail", {"folder": "Inbox", "time_zone": "No/Such_Zone"}),
            ("search_mail", {"folder": "Inbox", "received_after": "2026-06-02", "received_before": "2026-06-01"}),
            ("search_mail", {"folder": "Inbox", "fields": ["body"]}),
        ):
            with self.subTest(name=name, args=args), self.assertRaises(MailError):
                imap_tools.call(self.client, name, args)
        self.assertFalse(self.client.mock_calls)

    def test_compact_directory_and_server_page(self):
        self.client.folders.return_value = [
            dict(path="Lists", folder_id="x", folder="Lists", selectable=False, messages=0, delimiter=".")]
        response = self.tool("list_folders")
        self.assertFalse(response["result"][0]["selectable"])
        self.assertNotIn("delimiter", response["result"][0])
        self.assertEqual(response["coverage"]["folders"], 1)
        self.client.list_messages.return_value = [self.row]
        self.client.next_offset, self.client.total_count = 8, 10
        response = self.tool("list_messages", source="auto", offset=7, limit=1)
        self.client.list_messages.assert_called_once_with(folder="inbox", offset=7, limit=1)
        self.assertEqual(response["source"], "imap")
        self.assertEqual(response["coverage"]["next_offset"], 8)
        self.assertEqual(response["coverage"]["total_count"], 10)
        self.assertEqual(response["coverage"]["incomplete_reasons"], ["more_pages"])
        self.assertNotIn("id", response["result"][0])
        self.assertEqual(response["result"][0]["from_name"], "Alex")

    def test_search_literal_and_projection(self):
        self.client.search.return_value = [self.row]
        response = self.tool("search_mail", folder="Archive", sender="a@example.com",
                             query="business travel", subject="Letter", unread_only=True,
                             fields=["subject"])
        self.client.search.assert_called_once_with(folder="Archive", sender="a@example.com",
            query="business travel", subject="Letter", unread_only=True, limit=20, offset=0)
        self.assertEqual(response["result"], [dict(local_id=17, subject="Letter")])
        self.assertTrue(response["coverage"]["complete"])
        self.assertEqual(response["coverage"]["query_mode"], "literal")

    def test_full_paths_use_the_selected_account_cache(self):
        self.client.search.return_value = [dict(self.row, folder_id="abc")]
        self.cache.folder_paths.return_value = {"abc": "Travel/Receipts"}
        response = self.tool("search_mail", folder="abc", fields=["folder_path"])
        self.assertEqual(response["result"], [dict(local_id=17, folder_path="Travel/Receipts")])

    def test_local_search_has_own_cursor_and_never_refreshes(self):
        self.cache.search.return_value = [self.row, dict(self.row, local_id=18)]
        response = self.tool("search_mail", source="local", limit=1)
        self.client.search.assert_not_called()
        self.assertEqual(self.cache.search.call_args.kwargs["limit"], 2)
        self.assertEqual(response["source"], "imap-cache")
        self.assertEqual(response["coverage"]["next_offset"], 1)
        self.assertTrue(response["coverage"]["local_only"])
        self.assertEqual(len(response["result"]), 1)
        self.cache.list_messages.return_value = [self.row]
        page = imap_tools.call(self.cache, "list_messages", dict(source="local", limit=1))
        self.assertFalse(page["coverage"]["has_more"])
        self.assertTrue(page["coverage"]["partial"])
        with self.assertRaises(MailError):
            imap_tools.call(self.cache, "list_messages", {})
        self.cache.list_messages.assert_called_once()

    def test_read_paging_preserves_cached_data(self):
        original = dict(self.row, body="😀abc", links=[{"url": "https://example.com"}])
        self.cache.read.return_value = original
        response = self.tool("read_message", local_id=17, source="local", limit=2, offset=1)
        self.client.read.assert_not_called()
        self.assertEqual(response["result"]["body"], "ab")
        self.assertEqual(response["result"]["next_offset"], 3)
        self.assertNotIn("links", response["result"])
        self.assertEqual(original["body"], "😀abc")
        self.assertIn("links", original)
        with self.assertRaises(MailError):
            self.tool("read_message", local_id=17, source="local", offset=5)

    def test_batch_keeps_order_and_stops_after_transport_error(self):
        cancel = Mock()
        self.client.read.side_effect = [
            MailError("Missing", code="message_not_found"), dict(self.row, body="long"),
            MailError("Disconnected", code="imap_unavailable")]
        rows = imap_tools.call(self.client, "read_messages", {"local_ids": [55, 17, 2, 4], "limit": 2},
                               check_cancelled=cancel)["result"]
        self.assertEqual([r["local_id"] for r in rows], [55, 17, 2, 4])
        self.assertEqual([r.get("error") for r in rows], ["message_not_found", None, "imap_unavailable", "skipped"])
        self.assertEqual(rows[1]["body"], "lo")
        self.assertEqual(rows[1]["next_offset"], 2)
        self.assertEqual(cancel.call_count, 3)
        self.assertEqual(self.client.read.call_args_list, [call(55), call(17), call(2)])

    def test_attachment_pages(self):
        self.client.attachments.return_value = [dict(id=self.file_id, name="a.txt", size=3)]
        self.client.read_attachment.return_value = dict(data_base64="YQ==", next_offset=1)
        file = self.tool("list_attachments", local_id=17)["result"][0]
        response = self.tool("read_attachment", local_id=17, attachment_id=file["id"], limit=1)
        self.client.read_attachment.assert_called_once_with(17, self.file_id, offset=0, limit=1)
        self.assertEqual(response["result"]["next_offset"], 1)

    def test_email_id_and_links_live_and_local(self):
        ref = "imap1." + "a"*64 + ".123.5"
        data = dict(self.row, email_id=ref, body="Hi", links=[{"url": "https://example.test"}])
        self.client.read.return_value = self.cache.read.return_value = data
        live = self.tool("read_message", email_id=ref, include_links=True)["result"]
        self.assertEqual(live["links"], data["links"])
        self.assertEqual(live["email_id"], ref)
        self.client.read.assert_called_once_with(ref)
        cached = self.tool("read_message", email_id=ref, source="local")["result"]
        self.cache.read.assert_called_once_with(ref)
        self.assertNotIn("links", cached)
        full, = self.tool("read_messages", local_ids=[17], detail="full", include_links=True)["result"]
        self.assertEqual(full["email_id"], ref)
        self.assertEqual(full["links"], data["links"])

    def test_search_dates_and_local_attachments(self):
        self.client.search.return_value = []
        dates = dict(received_after="2025-11-02", received_before="2025-11-03", time_zone="America/Chicago")
        live = self.tool("search_mail", folder="Archive", **dates)
        self.assertEqual(live["coverage"]["time_zone"], dates["time_zone"])
        for key, expected in dates.items():
            self.assertEqual(self.client.search.call_args.kwargs[key], expected)
        self.cache.search.return_value = []
        local = self.tool("search_mail", source="local", has_attachments=True, **dates)
        self.assertIn("known_attachments_only", local["coverage"]["incomplete_reasons"])
        self.assertTrue(self.cache.search.call_args.kwargs["has_attachments"])
        for key, expected in dates.items():
            self.assertEqual(self.cache.search.call_args.kwargs[key], expected)
