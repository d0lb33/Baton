"""Server-issued message identity and isolated sign-in profiles."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from test_mail import database_text
from exchange_mail import MailError, auth, message_refs, mcp_server, profiles, sync_service
from exchange_mail.cache import connect, hx_account, Mailbox
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from test_hx_client import details
from test_hx_session import Peer


class References(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve()
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.peer = Peer()
        self.client = HxClient(self.db, self.peer.account, Mock(), self.peer.options)
        self.local, = self.client.ingest(details())
        self.ref = self.client.reference(self.local)

    def test_saved_id_survives_a_move_and_cache_rebuild(self):
        fresh_db = connect(self.path / "new")
        self.addCleanup(fresh_db.close)
        fresh = HxClient(fresh_db, self.peer.account, Mock(), self.peer.options)
        fresh.ingest(details(item=b"different"))
        fresh._exchange.return_value = details(parent=b"other-folder", code=8)
        page = HxTools(fresh).call_tool("read_message", {"email_id": self.ref["email_id"], "limit": 2})
        self.assertEqual(page["result"]["body"], "Bo")
        self.assertNotEqual(page["result"]["local_id"], self.local)
        self.assertEqual(page["result"]["email_id"], self.ref["email_id"])
        args = dict(email_id=self.ref["email_id"], offset=2)
        rest = HxTools(fresh.cache).call_tool("read_message", args)
        self.assertEqual(rest["result"]["body"], "dy")
        fresh._exchange.assert_called_once()
        self.assertNotIn(self.ref["email_id"], database_text(fresh_db))

    def test_live_listing_provides_reference_without_extra_request(self):
        row, = HxTools(self.client).call_tool("list_messages", {})["result"]
        for key, value in self.ref.items():
            self.assertEqual(row[key], value)
        self.assertNotIn("email_id", self.client.cache.search()[0])
        self.client._exchange.assert_not_called()

    def test_reference_round_trip_for_binary_keys(self):
        for key in (b"x", b"xx", b"xxx", bytes(range(256)) * 16):
            ref = message_refs.encode(self.client.cache.account, key)
            self.assertLessEqual(len(ref), message_refs.MAX_LENGTH)
            self.assertEqual(message_refs.decode(self.client.cache.account, ref), key)

    def test_corrupt_foreign_and_ambiguous_references(self):
        other = HxClient(self.db, "second", Mock(), self.peer.options)
        other.ingest(details())
        valid = self.ref["email_id"]
        for args in ({}, {"local_id": 1, "email_id": valid}, {"email_id": valid},
                     {"email_id": valid[:-1] + ("A" if valid[-1] != "A" else "B")},
                     {"email_id": "hx1.abcde." + "A" * 22}):
            with self.assertRaises(MailError):
                HxTools(other).call_tool("read_message", args)
        other._exchange.assert_not_called()
        with self.assertRaises(MailError):
            message_refs.cached_id(other.cache, valid)
        self.assertNotEqual(other.reference(2)["email_id"], valid)

    def test_mcp_tool_and_cli_recall(self):
        entry = Mock()
        entry.load.return_value = self.peer.open
        self.peer.folder_index = lambda: {}
        self.peer.select_window = Mock()
        self.peer.page_limit = 60
        self.peer.references = Mock()
        self.peer.references.find.return_value = b"item-key"
        self.peer.initial_documents = Mock(side_effect=AssertionError("no window needed"))
        self.peer.replies = [details()]
        with patch("exchange_mail.hx_session.entry_points", return_value=[entry]), \
             patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)), \
             patch.object(mail_cli, "connect", side_effect=lambda: connect(self.path)):
            bridge = mcp_server.MailBridge()
            ref = bridge.call("get_message_reference", {"local_id": self.local})["result"]
            self.assertEqual(ref, self.ref)
            out = io.StringIO()
            with patch("sys.argv", ["mail", "--json", "read", ref["email_id"]]), redirect_stdout(out):
                mail_cli.main()
            self.assertEqual(json.loads(out.getvalue())["result"]["email_id"], ref["email_id"])
            local = bridge.call("read_message", {"source": "local", "email_id": ref["email_id"]})
            self.assertEqual(local["result"]["body"], "Body")
        self.assertEqual(self.peer.operations, ["13.31"])
        self.peer.initial_documents.assert_not_called()


class Accounts(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve()
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        for guard in (patch.object(auth, "STATE", self.path), patch.object(auth, "SESSION", self.path / "session.json"),
                      patch.object(mail_cli, "connect", side_effect=lambda: connect(self.path)),
                      patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path))):
            guard.start()
            self.addCleanup(guard.stop)

    def cli(self, *args):
        out = io.StringIO()
        with patch("sys.argv", ["mail", "--json", *args]), redirect_stdout(out):
            mail_cli.main()
        return json.loads(out.getvalue())["result"]

    def test_cli_profiles_do_not_change_default_or_mix_cache_results(self):
        auth._save({"account": "first"})
        with profiles.select("Work"):
            auth._save({"account": "second"})
            self.assertEqual(auth.SESSION.stat().st_mode & 0o777, 0o600)
        with self.db:
            for account in ("first", "second"):
                Mailbox(self.db, hx_account(account))._store("inbox", {"id": "same-id", "subject": account})
        self.assertEqual(self.cli("accounts"), ["default", "work"])
        self.assertEqual(self.cli("--account", "work", "--hx-cache", "inbox")[0]["subject"], "second")
        self.assertEqual(self.cli("--hx-cache", "inbox")[0]["subject"], "first")
        with self.assertRaises(MailError):
            self.cli("--account", "work", "--hx-cache", "read", "1")
        with self.assertRaises(auth.LoginRequired):
            self.cli("--account", "absent", "--hx-cache", "inbox")
        self.assertEqual(auth.session()["account"], "first")

    def test_mcp_and_worker_use_selected_profile(self):
        with profiles.select("work"):
            auth._save({"account": "second"})
            status = mcp_server.MailBridge(offline="cache").call("mail_status", {})["result"]
            self.assertEqual(status["account"], "work")
            self.assertFalse(status["downloads_enabled"])
            self.assertFalse(sync_service.control("status", "live", "inbox", 5, False).get("running"))
        self.assertTrue((self.path / "accounts/work/sync.lock").exists())
        self.assertFalse((self.path / "sync.lock").exists())
        out = io.StringIO()
        with redirect_stdout(out):
            mcp_server.main(["--account", "Work", "--print-config"])
        args = json.loads(out.getvalue())["mcpServers"]["outlook-work"]["args"]
        self.assertEqual(args[args.index("--account")+1], "work")

    def test_reject_directory_traversal_and_symlink(self):
        (self.path / "accounts").mkdir()
        (self.path / "accounts/mapped").symlink_to(self.path, target_is_directory=True)
        for name in ("", ".", "..", "mapped", "work/../x", "/outside", "a\nb"):
            with self.assertRaises(MailError), profiles.select(name):
                self.fail("unexpected profile")
        self.assertEqual(auth.STATE, self.path)
