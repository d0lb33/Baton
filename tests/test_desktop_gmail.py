"""Baton's private IMAP helper pipe with temporary profiles and synthetic peers."""
from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, auth, cache, desktop, imap_account, managed, profiles, sync_settings
from test_imap_client import Peer
from test_mail import isolated_keychain


class GmailPeer(Peer):
    def capability(self):
        return "OK", [b"IMAP4rev1 IDLE X-GM-EXT-1"]

    def _fetch(self, numbers, fields):
        status, rows = super()._fetch(numbers, fields)
        assert "X-GM-MSGID" in fields
        for index, item in enumerate(rows):
            if isinstance(item, tuple):
                prefix, body = item
                seq = int(prefix.split()[0])
                gmail = f"X-GM-MSGID {100 + seq} X-GM-THRID 202 X-GM-LABELS (\\Inbox Team) ".encode()
                rows[index] = (prefix.replace(b"(", b"(" + gmail, 1), body)
        return status, rows


class DesktopGmail(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.multiple(auth, STATE=self.root, SESSION=self.root / "session.json"))
        stack.enter_context(patch.dict(os.environ, HOME=str(self.root)))
        stack.enter_context(patch.object(desktop, "connect", side_effect=lambda: cache.connect(self.root)))
        self.network = stack.enter_context(patch.object(imap_account, "connection",
            side_effect=lambda *a, **kw: nullcontext(GmailPeer())))
        self.apply = stack.enter_context(patch.object(sync_settings, "apply"))
        self.request = dict(op="imap-login", provider="gmail", email="member@workspace.example",
                            account="workspace", password="abcd efgh ijkl mnop")

    def submit(self, **overrides):
        payload = dict(self.request, **overrides)
        output = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(output):
            desktop.main()
        self.assertNotIn(payload["password"].replace(" ", ""), output.getvalue().replace(" ", ""))
        self.assertEqual(profiles.active, "default")
        return json.loads(output.getvalue())

    def test_explicit_provider_and_account_binding(self):
        for name in ("", None, "other", "imap.gmail.com"):
            self.assertEqual(self.submit(provider=name)["error"], "invalid_account")
        self.assertEqual(self.submit(op="yahoo-login")["error"], "invalid_account")
        self.network.assert_not_called()
        self.assertEqual(self.submit()["provider"], "gmail")
        self.assertEqual(self.submit(account="personal", email="member@googlemail.com")["provider"], "gmail")
        self.assertEqual(self.submit(account="backup", email="member@ymail.com", provider="yahoo")["provider"], "yahoo")
        self.network.reset_mock()
        rows = {r["account"]: r for r in desktop.inventory()}
        self.assertEqual(rows["workspace"]["provider"], "gmail")
        self.assertEqual(rows["personal"]["provider"], "gmail")
        self.assertEqual(rows["backup"]["provider"], "yahoo")
        self.assertEqual(rows["workspace"]["status"], "private")
        self.assertEqual(managed.accounts(), [])
        self.assertEqual(self.submit(provider="yahoo", reconnect=True)["error"], "account_conflict")
        self.assertEqual(self.submit(email="different@gmail.com", reconnect=True)["error"], "account_changed")
        with self.assertRaises(MailError):
            desktop.dispatch(dict(op="login", account="workspace", reconnect=True))
        self.network.assert_not_called()
        self.apply.assert_not_called()

    def test_permissions_sync_and_reconnect(self):
        self.assertTrue(self.submit()["signed_in"])
        row, = desktop.inventory()
        target = dict(account=row["account"], identity=row["identity"])
        self.assertTrue(target["identity"].startswith("imap-account:"))
        self.network.reset_mock()
        desktop.dispatch(dict(target, op="permissions", previous=row, access="drafts",
                              aliases=["office"], send=True, downloads=True))
        shared, = desktop.inventory()
        self.assertEqual((shared["provider"], shared["status"], shared["access"]), ("gmail","connected","drafts"))
        self.assertTrue(shared["send"] and shared["downloads"])
        self.apply.assert_not_called()
        desktop.dispatch(dict(target, op="sync-settings", mode="extended", folders=["sentitems"],
                              days=7, attachments=False))
        self.apply.assert_called_once()
        identity, config = self.apply.call_args.args
        self.assertEqual(identity, target["identity"])
        self.assertEqual(config["folders"], ["inbox", "sentitems"])
        self.network.assert_not_called()
        self.assertTrue(self.submit(reconnect=True)["signed_in"])
        self.assertEqual(desktop.inventory(), [shared])
        desktop.dispatch(dict(target, op="disconnect"))
        private, = desktop.inventory()
        self.assertEqual((private["provider"], private["status"]), ("gmail", "private"))

    def test_inbox_refresh_uses_gmail_and_cache_stays_local(self):
        self.assertTrue(self.submit(email="member@gmail.com")["signed_in"])
        row, = desktop.inventory()
        target = dict(account=row["account"], identity=row["identity"])
        self.network.reset_mock()
        desktop.dispatch(dict(target, op="sync-now"))
        self.network.assert_called_once()
        args, kwargs = self.network.call_args
        self.assertEqual(kwargs.get("provider") or (args[2] if len(args) > 2 else None), "gmail")
        self.network.reset_mock()
        status = desktop.dispatch(dict(target, op="status"))
        self.assertEqual(status["worker"]["provider"], "gmail")
        self.assertEqual(status["unread"], 4)
        results = desktop.dispatch(dict(target, op="search", folder="inbox", query="", offset=0))
        self.assertEqual(len(results["messages"]), 4)
        self.assertEqual(results["messages"][0]["categories"], ["Team"])
        self.network.assert_not_called()
