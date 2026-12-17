"""Baton's private IMAP helper pipe with temporary profiles and synthetic peers."""
from contextlib import ExitStack, nullcontext, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, auth, cache, desktop, imap_account, managed, profiles, sync_settings
from exchange_mail import desktop_review, imap_smtp, mail_provider, send_confirmation
from test_gmail_actions import Drafts as GmailDrafts, Views, NAME
from test_imap_actions import Peer as YahooActions
from test_imap_client import Peer
from test_imap_drafts import Peer as YahooDrafts, TO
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
        with TextIOWrapper(BytesIO(json.dumps(payload).encode())) as stdin, \
                patch("sys.stdin", stdin), redirect_stdout(output):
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

    def setup_peer(self, provider, peer):
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.object(mail_provider, "connect", side_effect=lambda: cache.connect(self.root)))
        self.dialog = stack.enter_context(patch.object(send_confirmation, "_mac_dialog", return_value=False))
        self.smtp = stack.enter_context(patch.object(imap_smtp, "submit"))
        email = "user@ymail.com" if provider == "yahoo" else "member@gmail.com"
        self.assertTrue(self.submit(provider=provider, email=email)["signed_in"])
        row, = desktop.inventory()
        self.target = dict(account=row["account"], identity=row["identity"])
        self.network.side_effect = lambda *a, **kw: nullcontext(peer)
        self.network.reset_mock()

    def call(self, op, **kwargs):
        return desktop.dispatch(dict(self.target, op=op, **kwargs))

    def test_gmail_label_directory_and_flagged_window(self):
        peer = Views()
        self.setup_peer("gmail", peer)
        self.assertFalse(self.call("folders")["folders"])
        self.network.assert_not_called()
        folders = self.call("folders", live=True)["folders"]
        self.assertTrue(any(row["special_use"] == "drafts" for row in folders))
        local, = self.call("refresh-folder", folder="inbox")["ids"]
        self.network.reset_mock()
        self.assertEqual(self.call("category-colors")["colors"], {"Review": "gray", NAME: "gray"})
        query = dict(query="", offset=0, folder="all", flagged=True)
        self.assertFalse(self.call("search", **query)["messages"])
        self.network.assert_not_called()
        self.assertTrue(self.call("flag", local_id=local, flagged=True)["is_flagged"])
        self.assertIn(NAME, self.call("category", local_id=local, category=NAME, add=True)["categories"])
        self.network.reset_mock()
        msg, = self.call("search", **query)["messages"]
        self.assertTrue(msg["is_flagged"])
        self.assertFalse(self.call("search", **query, window=[])["messages"])
        self.assertEqual(self.call("search", **query, window=[local])["messages"], [msg])
        self.network.assert_not_called()
        with self.assertRaises(MailError):
            self.call("category", local_id=local, category="Inbox", add=False)
        self.assertEqual(len(peer.writes), 2)

    def test_yahoo_mark_and_reply_plan_freshness(self):
        peer = YahooActions()
        self.setup_peer("yahoo", peer)
        local, _ = self.call("refresh-folder", folder="inbox")["ids"]
        self.assertFalse(self.call("fetch", local_id=local)["is_read"])
        self.assertFalse(peer.writes)
        self.assertTrue(self.call("mark", local_id=local, is_read=True)["is_read"])
        self.assertEqual(self.call("category", local_id=local, category="Plans", add=True)["categories"], ["plans"])
        self.assertEqual(self.call("category-colors")["colors"], {"plans": "gray"})
        plan = self.call("reply-plan", local_id=local, reply_all=True)
        self.assertEqual(plan["to"], ["x@example.test"])
        fields = dict(local_id=local, body="**Hi**", request_id="reply", reply_all=True)
        with self.assertRaises(MailError):
            self.call("reply", **fields)
        with self.assertRaises(MailError) as exc:
            self.call("reply", **fields, plan=dict(plan, to=["other@example.test"]))
        self.assertEqual(exc.exception.code, "draft_conflict")
        self.assertEqual(len(peer.writes), 2)
        self.smtp.assert_not_called()

    def test_yahoo_reply_quote_and_attachments(self):
        class PeerWithPage(YahooDrafts):
            def fetch(self, which, fields):
                assert which == "1:1" and self.box is self.messages[b'"INBOX"']
                return self.uid("FETCH", "1", fields)

        peer = PeerWithPage()
        self.setup_peer("yahoo", peer)
        local, = self.call("refresh-folder", folder="inbox")["ids"]
        parent = self.call("fetch", local_id=local)
        attachment, = parent["attachments"]
        self.assertEqual(self.call("file", local_id=local, file=attachment["id"], fetch=True)["bytes"], "UERG")
        plan = self.call("reply-plan", local_id=local, reply_all=True)
        self.assertEqual(plan["to"], ["help@example.test", TO])
        saved = self.call("reply", local_id=local, body="**Hi**", request_id="reply", reply_all=True,
                          plan=json.loads(json.dumps(plan)))
        row = self.call("fetch", local_id=saved["local_id"])
        self.assertTrue(row["quote"])
        self.assertEqual(row["intro"].strip(), "Hi")
        self.assertEqual(row["cc"], ["copy@example.test"])
        self.smtp.assert_not_called()

    def test_gmail_send_confirmation_binds_edited_draft(self):
        self.setup_peer("gmail", GmailDrafts())
        saved = self.call("compose", subject="Hello", body="**Hi**", to=[TO], cc=[], bcc=[], request_id="hello")
        row = self.call("fetch", local_id=saved["local_id"])
        self.assertEqual(row["intro"], "Hi")
        edit = self.call("edit", local_id=saved["local_id"], expected_subject="Hello", subject="Revised",
                         body="Updated", quote=False, revision=row["draft_revision"])
        self.assertNotEqual(edit["local_id"], saved["local_id"])
        args = dict(local_id=edit["local_id"], revision=edit["draft_revision"])
        with self.assertRaises(MailError):
            self.call("send", local_id=True, revision=edit["draft_revision"])
        with self.assertRaises(MailError):
            self.call("send", local_id=edit["local_id"], revision=row["draft_revision"])
        self.dialog.assert_not_called()
        with patch.object(desktop, "_ask_worker", return_value={"result": {"outcome": "declined"}}) as worker:
            self.call("send", **args, confirmed=True)
        self.assertEqual(worker.call_args.args[0]["op"], "send-review")
        self.assertEqual(worker.call_args.args[0]["local_id"], edit["local_id"])
        transaction = []
        send = lambda: desktop.reviewed(self.target["account"], self.target["identity"], "send", args)
        with self.assertRaises(desktop_review.Ready):
            desktop_review._phase(transaction, send)
        self.assertIn("Updated", transaction[0].payload["body"])
        self.smtp.assert_not_called()
        transaction[0].answer = {"decision": "send"}
        result = desktop_review._phase(transaction, send)
        self.dialog.assert_not_called()
        self.assertEqual(result["outcome"], "smtp_accepted")
        self.assertTrue(result["draft_removed"])
        self.smtp.assert_called_once()
        self.assertEqual(self.smtp.call_args.kwargs["provider"], "gmail")
