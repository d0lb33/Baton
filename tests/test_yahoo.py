from contextlib import redirect_stdout
from io import StringIO
import ssl
import unittest
from unittest.mock import patch

from exchange_mail import MailError, imap_account as yahoo
import mail_cli


class YahooTest(unittest.TestCase):
    @patch("imaplib.IMAP4_SSL")
    def test_probe(self, factory):
        client = factory.return_value
        client.login.return_value = "OK", []
        client.select.return_value = "OK", [b"123"]
        out = StringIO()
        with patch("sys.argv", ["mail","yahoo","test","--email","example@ymail.com"]), \
                patch.object(yahoo, "prompt", return_value="test-only"), redirect_stdout(out):
            mail_cli.main()
        self.assertIn("read-only", out.getvalue())
        self.assertNotIn("test-only", out.getvalue())
        self.assertEqual(factory.call_args.args,("imap.mail.yahoo.com",993))
        context = factory.call_args.kwargs["ssl_context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        client.select.assert_called_once_with("INBOX", readonly=True)
        client.fetch.assert_not_called()
        client.logout.assert_called_once()

    @patch("imaplib.IMAP4_SSL")
    def test_no_leak(self, factory):
        client = factory.return_value
        client.login.side_effect = yahoo.imaplib.IMAP4.error("secret")
        with self.assertRaises(MailError) as exc:
            yahoo.probe("sample@yahoo.com", "secret")
        self.assertNotIn("secret", str(exc.exception))
        client.logout.assert_called_once()
        client.select.assert_not_called()

    def test_no_piped_password(self):
        with patch("sys.stdin.isatty", return_value=False), self.assertRaises(MailError):
            yahoo.prompt()

    def test_unrelated_domain(self):
        with self.assertRaises(MailError):
            yahoo.address("test@other.example")


class YahooBoundaryTest(unittest.TestCase):
    """An encrypted disposable profile shared by all three entry points."""
    def setUp(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from exchange_mail import auth, cache, desktop, mail_provider, mcp_server
        from test_imap_client import Peer
        from test_mail import isolated_keychain

        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        for module, key, replacement in (
                (auth, "STATE", root), (auth, "SESSION", root / "session.json"),
                (desktop, "connect", lambda: cache.connect(root)),
                (mail_provider, "connect", lambda: cache.connect(root))):
            guard = patch.object(module, key, replacement)
            guard.start()
            self.addCleanup(guard.stop)
        guard = patch.object(yahoo, "connection", side_effect=lambda *a: nullcontext(Peer()))
        self.network = guard.start()
        self.addCleanup(guard.stop)
        self.dispatch = desktop.dispatch
        self.mcp = mcp_server.AccountBridge()
        self.login = dict(op="yahoo-login", account="personal", email="example@ymail.com",
                          password="private-synthetic-value")
        self.dispatch(self.login)
        self.row = desktop.inventory()[0]
        self.target = dict(account="personal", identity=self.row["identity"])
        self.network.reset_mock()

    def cli(self, *args):
        import json
        out = StringIO()
        with patch("sys.argv", ["mail", "--account", "personal", "--json", *args]), redirect_stdout(out):
            mail_cli.main()
        return json.loads(out.getvalue())

    def share(self, **changes):
        return self.dispatch(dict(dict(self.target, op="permissions", previous=self.row, aliases=[],
                                       send=False, downloads=False, access="read"), **changes))

    def test_bound_encrypted_login(self):
        self.assertEqual((self.row["provider"], self.row["status"]), ("yahoo", "private"))
        path = self.root / "accounts" / "personal" / "yahoo.json"
        saved = path.read_text()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.login["password"], saved)
        self.assertNotIn(self.login["email"], saved)
        with self.assertRaises(MailError):
            self.dispatch(dict(self.login, reconnect=True, email="other@yahoo.com"))
        with self.assertRaises(MailError):
            self.dispatch(dict(op="login", account="personal", reconnect=True))
        self.network.assert_not_called()
        self.assertEqual(saved, path.read_text())
        self.dispatch(dict(self.login, reconnect=True))
        self.assertEqual(self.dispatch(dict(op="accounts"))["accounts"][0], self.row)
        self.assertNotEqual(saved, path.read_text())

    def test_limits_and_revocation(self):
        self.assertFalse(self.mcp.call("list_accounts", {})["result"]["accounts"])
        with self.assertRaises(MailError):
            self.mcp.call("list_messages", dict(account="personal"))
        with self.assertRaises(MailError):
            self.share(send=True)
        self.share()
        row = self.mcp.call("list_accounts", {})["result"]["accounts"][0]
        self.assertIn("read_messages", row["tools"])
        self.assertNotIn("send_draft", row["tools"])
        self.assertNotIn("identity", row)
        self.assertEqual(row["access"], "read")
        for tool in ("send_draft", "create_draft", "set_flag", "download_attachments"):
            with self.assertRaises(MailError):
                self.mcp.call(tool, dict(account="personal"))
        self.assertEqual(self.dispatch(dict(self.target, op="signatures")), {})
        with patch("exchange_mail.mcp_server.sync_settings.status", return_value={"running": False}):
            self.assertFalse(self.mcp.call("sync_status", dict(account="personal"))["result"]["running"])
        self.dispatch(dict(self.target, op="disconnect"))
        with self.assertRaises(MailError):
            self.mcp.call("list_messages", dict(account="personal"))
        self.network.assert_not_called()

    def test_three_interfaces(self):
        self.share()
        page = self.cli("inbox", "--limit", "2")
        self.assertEqual(page["coverage"]["next_offset"], 2)
        local = page["result"][0]["local_id"]
        self.assertEqual(page["source"], "imap")
        msg = self.mcp.call("read_message", dict(account="personal", local_id=local))["result"]
        self.assertFalse(msg["is_read"])
        key = msg["attachments"][0]["id"]
        part = self.mcp.call("read_attachment", dict(account="personal", local_id=local, attachment_id=key))
        self.assertEqual(part["result"]["data_base64"], "MDEyMzQ1")
        self.assertEqual(self.cli("search", "--folder", "inbox", "receipt")["coverage"]["total_count"], 3)
        self.dispatch(dict(self.target, op="sync-now"))
        self.network.reset_mock()
        self.assertEqual(self.dispatch(dict(self.target, op="status"))["unread"], 4)
        self.assertEqual(self.dispatch(dict(self.target, op="file", file=key, local_id=local))["bytes"], "MDEyMzQ1")
        self.assertIn("plain text", self.cli("--offline", "read", str(local))["result"]["body"])
        self.assertEqual(self.cli("--offline", "read-attachment", str(local), key)["result"]["data_base64"], "MDEyMzQ1")
        self.assertTrue(self.cli("--offline", "attachments", str(local))["result"][0]["cached"])
        self.assertTrue(self.cli("--offline", "inbox")["coverage"]["local_only"])
        self.assertTrue(self.cli("--offline", "search", "receipt")["result"])
        self.assertTrue(self.mcp.call("mail_status", dict(account="personal"))["result"]["cache"]["bodies"])
        self.assertTrue(self.dispatch(dict(self.target, op="search", folder="inbox", query="receipt",
                                           offset=0))["messages"])
        self.network.assert_not_called()

    def test_cli_download_and_tool_discovery(self):
        from pathlib import Path
        self.assertIn("read_attachment", {row["name"] for row in self.cli("tools")["result"]})
        self.network.assert_not_called()
        local = str(self.cli("inbox", "--limit", "1")["result"][0]["local_id"])
        folder = self.root / "saved"
        saved = Path(self.cli("download", local, "--dir", str(folder))["result"][0])
        self.assertEqual(saved.parent, folder)
        self.assertEqual(saved.read_bytes(), b"012345")
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.network.reset_mock()
        with self.assertRaises(MailError):
            self.cli("--offline", "download", local, "--dir", str(folder))
        self.network.assert_not_called()

    def test_mcp_advertised_defaults(self):
        self.share()
        for tool in self.mcp.list_tools():
            name = tool["name"]
            if name not in ("list_messages", "search_mail", "read_message", "read_messages"):
                continue
            fields = tool["inputSchema"]["properties"]
            args = {k: rule["default"] for k, rule in fields.items() if "default" in rule}
            args["account"] = "personal"
            if name.startswith("read_"):
                local = self.cli("inbox", "--limit", "1")["result"][0]["local_id"]
                args.update({"local_id": local} if name == "read_message" else {"local_ids": [local]})
            else:
                args["folder"] = "inbox"
            with self.subTest(tool=name):
                self.assertTrue(self.mcp.call(name, args)["result"])

    def test_failed_reconnect_preserves_access_and_identity(self):
        self.share()
        with patch.object(yahoo, "probe", side_effect=MailError("Rejected", code="login_required")):
            with self.assertRaises(MailError):
                self.dispatch(dict(self.login, reconnect=True, password="changed-test-only"))
        from exchange_mail import profiles
        with profiles.select("personal"):
            self.assertEqual(yahoo.load()["password"], self.login["password"])
        self.assertEqual(self.dispatch(dict(op="accounts"))["accounts"][0]["identity"], self.row["identity"])

    def test_private_profile_never_reaches_network_from_an_agent(self):
        for name in ("read_message", "list_folders", "list_messages", "search_mail"):
            with self.assertRaises(MailError) as exc:
                self.mcp.call(name, dict(account=self.login["email"]))
            self.assertEqual(exc.exception.code, "unknown_account")
        self.assertFalse(self.dispatch(dict(self.target, op="status"))["inbox"])
        self.assertFalse(self.dispatch(dict(self.target, op="search", query="", folder="inbox",
                                            offset=0))["messages"])
        self.network.assert_not_called()

    def test_download_needs_grant_and_writes_to_private_folder(self):
        from pathlib import Path
        self.share(downloads=True)
        self.mcp.download_dir = self.root.resolve() / "export"
        local = self.cli("inbox", "--limit", "1")["result"][0]["local_id"]
        result = self.mcp.call("download_attachments", dict(account="personal", local_id=local))["result"]
        self.assertEqual(result["count"], 1)
        path = Path(result["files"][0]["path"])
        self.assertEqual(path.parent.parent, self.mcp.download_dir)
        self.assertEqual(path.read_bytes(), b"012345")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_manage_flags_references_and_delete_preview(self):
        from contextlib import nullcontext
        from test_imap_actions import Peer
        peer = Peer()
        self.network.side_effect = lambda *_: nullcontext(peer)
        self.share(access="writes")
        page = self.cli("inbox")["result"]
        ids = [row["local_id"] for row in page]
        ref = self.cli("reference", str(ids[0]))["result"]["email_id"]
        self.assertEqual(self.cli("read", ref)["result"]["email_id"], ref)
        self.assertEqual(self.cli("--offline", "read", ref)["result"]["local_id"], ids[0])
        self.assertEqual(len(self.cli("thread", str(ids[0]))["result"]), 2)
        self.assertEqual(self.mcp.call("read_message", dict(account="personal", email_id=ref))["result"]["local_id"], ids[0])
        self.assertTrue(self.cli("flag", *map(str, ids), "set", "--preview")["result"]["preview"])
        self.assertFalse(peer.writes)
        self.assertEqual(self.mcp.call("set_flags", dict(account="personal", local_ids=ids, flagged=True,
                                                        preview=False))["result"]["counts"], {"updated": 2})
        self.assertTrue(self.cli("delete", str(ids[0]))["result"]["preview"])
        with patch("exchange_mail.send_confirmation.approve_deletion", return_value=False) as dialog:
            with self.assertRaises(MailError) as exc:
                self.mcp.call("delete_message", dict(account="personal", local_id=ids[0], preview=False))
            self.assertEqual(exc.exception.code, "delete_cancelled")
            dialog.assert_called_once()
        self.assertTrue(all(b"STORE" in op for op in peer.writes))
        self.cli("--allow-writes", "create-folder", "temporary")
        preview = self.cli("--allow-writes", "delete-folder", "temporary")["result"]
        self.assertEqual(preview["outcome"], "would_move")
        self.assertEqual(self.cli("--allow-writes", "delete-folder", "temporary", "--confirm")["result"]["outcome"],
                         "moved_to_deleted_items")

    def test_watch_modes(self):
        with patch("exchange_mail.sync_service.run_loop") as loop:
            loop.side_effect = lambda *a, **kw: a[4](dict(mode="test"))
            self.assertEqual(self.cli("watch", "--iterations", "1")["account"], "personal")
            self.assertTrue(loop.call_args.kwargs["poll_only"])
            self.cli("watch", "--live", "--push-only")
            self.assertFalse(loop.call_args.kwargs["poll_only"])
            self.assertTrue(loop.call_args.kwargs["push_only"])
