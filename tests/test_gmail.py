"""Gmail account and provider boundaries with no credentials or live server."""
from contextlib import redirect_stdout
from io import StringIO
import json
import ssl
import unittest
from unittest.mock import patch

from exchange_mail import MailError, imap_account
import mail_cli


class GmailLogin(unittest.TestCase):
    @patch("imaplib.IMAP4_SSL")
    def test_read_only_capability_probe(self, factory):
        conn = factory.return_value
        conn.login.return_value = "OK", []
        conn.capability.return_value = "OK", [b"IMAP4rev1 X-GM-EXT-1 IDLE"]
        conn.select.return_value = "OK", [b"7"]
        out = StringIO()
        with patch("sys.argv", ["mail", "--json", "gmail", "test", "--email", "member@example.org"]), \
                patch("sys.stdin.isatty", return_value=True), \
                patch("getpass.getpass", return_value="abcd efgh ijkl mnop"), redirect_stdout(out):
            mail_cli.main()
        self.assertEqual(json.loads(out.getvalue()), dict(provider="gmail", signed_in=True, read_only=True,
                                                         inbox_count=7))
        self.assertEqual(factory.call_args.args, ("imap.gmail.com", 993))
        ctx = factory.call_args.kwargs["ssl_context"]
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        conn.login.assert_called_once_with("member@example.org", "abcdefghijklmnop")
        conn.select.assert_called_once_with("INBOX", readonly=True)
        conn.fetch.assert_not_called()
        conn.logout.assert_called_once()
        conn.capability.return_value = "OK", [b"IMAP4rev1"]
        with self.assertRaises(MailError) as exc:
            imap_account.probe("member@gmail.com", "a"*16, "gmail")
        self.assertEqual(exc.exception.code, "unsupported_imap_operation")

    @patch("imaplib.IMAP4_SSL")
    def test_validation_precedes_network(self, factory):
        for name, address, value in (("gmail", "user@gmail.com", "short"),
                                     ("gmail", "member@ymail.com", "a"*16),
                                     ("gmail", "user@gmail.com\nother", "a"*16),
                                     ("other", "example@gmail.com", "a"*16)):
            with self.assertRaises(MailError):
                imap_account.probe(address, value, name)
        factory.assert_not_called()


class GmailInterfaces(unittest.TestCase):
    """Exercise private profiles, CLI and managed MCP with the same encrypted cache."""
    def setUp(self):
        from contextlib import nullcontext
        from exchange_mail import desktop, mail_provider, cache, mcp_server
        from test_desktop_gmail import DesktopGmail
        from test_gmail_client import GmailPeer

        DesktopGmail.setUp(self)
        desktop.dispatch(self.request)
        self.peer = GmailPeer()
        self.network.side_effect = lambda *a: nullcontext(self.peer)
        guard = patch.object(mail_provider, "connect", lambda: cache.connect(self.root))
        guard.start()
        self.addCleanup(guard.stop)
        self.mcp = mcp_server.AccountBridge()
        self.assertFalse(self.mcp.call("list_accounts", {})["result"]["accounts"])
        row, = desktop.inventory()
        desktop.dispatch(dict(account="workspace", identity=row["identity"], op="permissions", previous=row,
                              aliases=[], access="writes", send=True, downloads=False))
        self.network.reset_mock()

    def cli(self, *args):
        out = StringIO()
        with patch("sys.argv", ["mail", "--account", "workspace", "--json", *args]), redirect_stdout(out):
            mail_cli.main()
        return json.loads(out.getvalue())

    def call(self, name, **params):
        return self.mcp.call(name, dict(account="workspace", **params))

    def test_extensions_through_cli_mcp_and_offline(self):
        page = self.cli("search", "label:Receipts", "--has-attachments", "--limit", "1",
                        "--fields", "email_id,gmail_labels,gmail_message_id,gmail_thread_id")
        self.assertEqual(page["coverage"]["query_mode"], "gmail")
        self.assertEqual(page["coverage"]["scope"], "allmail")
        self.assertEqual(page["coverage"]["next_offset"], 1)
        self.assertEqual(self.network.call_args.args[-1], "gmail")
        item, = page["result"]
        self.assertIn("Receipts", item["gmail_labels"])
        self.assertTrue(item["email_id"].startswith("gmail1."))
        self.assertEqual(self.call("read_message", email_id=item["email_id"])["result"]["body"], "body")
        self.assertEqual(self.cli("reference", str(item["local_id"]))["result"]["email_id"], item["email_id"])
        thread = self.call("list_thread", local_id=item["local_id"], limit=1)
        self.assertEqual(thread["source"], "imap")
        self.assertEqual(thread["coverage"]["next_offset"], 1)
        self.assertTrue(any(row[:2] == ("SEARCH", "X-GM-THRID") for row in self.peer.calls))
        self.network.reset_mock()
        self.assertEqual(self.cli("--offline", "read", item["email_id"])["result"]["body"], "body")
        self.assertEqual(self.cli("--offline", "thread", str(item["local_id"]))["source"], "imap-cache")
        self.assertEqual(self.call("search_mail", source="local", query="body")["coverage"]["query_mode"], "literal")
        self.network.assert_not_called()

    def test_permission_gates_and_catalog(self):
        row, = self.mcp.call("list_accounts", {})["result"]["accounts"]
        self.assertEqual(row["provider"], "gmail")
        self.assertEqual(self.call("mail_status")["result"]["provider"], "gmail")
        listed = {t["name"]: t for t in self.cli("--allow-writes", "--allow-send", "tools")["result"]}
        self.assertEqual(set(row["tools"]), set(listed))
        self.assertIn("set_categories", listed)
        self.assertIn("send_draft", listed)
        self.assertIn("X-GM-RAW", listed["search_mail"]["description"])
        for tool in ("delete_folder", "delete_folders"):
            self.assertNotIn(tool, listed)
            with self.assertRaises(MailError) as error:
                self.call(tool, preview=False)
            self.assertEqual(error.exception.code, "tool_unavailable")
        with self.assertRaises(MailError):
            self.call("read_message", email_id="imap1." + "f"*64 + ".1.2")
        self.network.assert_not_called()

    def test_gmail_smtp_tls(self):
        from types import SimpleNamespace
        from exchange_mail import imap_smtp
        snapshot = SimpleNamespace(recipients=["test@example.org"], sender="user@gmail.com", data=b"mail")
        with patch("smtplib.SMTP_SSL") as factory:
            smtp = factory.return_value
            smtp.mail.return_value = smtp.rcpt.return_value = smtp.data.return_value = (250, b"OK")
            imap_smtp.submit(snapshot, "a"*16, provider="gmail")
            self.assertEqual(factory.call_args.args, ("smtp.gmail.com", 465))
            self.assertTrue(factory.call_args.kwargs["context"].check_hostname)
            smtp.data.assert_called_once_with(snapshot.data)

    def test_history_and_label_only_refresh(self):
        from exchange_mail import cache, imap_sync, imap_client
        from contextlib import closing

        previous = self.peer.response
        self.peer.response = lambda name: (name, [b"23"]) if name == "UIDNEXT" else previous(name)
        mirror = self.cli("mirror", "--folder", "all", "--max-requests", "1")["result"]
        self.assertEqual(mirror["pending"], 1)
        self.assertEqual(mirror["bodies"], 1)
        done = self.cli("mirror", "--folder", "all")["result"]
        self.assertEqual(done["bodies"], 2)
        self.assertEqual(len(done["folders"]), 3)
        self.assertEqual(done["state"], "finished")
        self.assertNotIn(("EXAMINE", b'"Receipts"'), self.peer.calls)
        self.network.reset_mock()
        self.assertEqual(self.cli("--offline", "search", "body")["coverage"]["returned"], 2)
        self.network.assert_not_called()

        from exchange_mail import profiles
        with profiles.select("workspace"), closing(cache.connect(self.root)) as db:
            client = imap_client.ImapClient(db, imap_account.load()["identity"], self.peer, provider="gmail")
            self.assertTrue(imap_sync.refresh(client, "inbox")["baseline"])
            self.peer.labels = rb"(\Inbox)"
            self.assertEqual(imap_sync.refresh(client, "inbox")["changed"], 1)
            self.assertEqual(imap_sync.refresh(client, "inbox")["changed"], 0)
