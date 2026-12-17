from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session as connected

from exchange_mail import (MailError, auth, desktop, managed, mcp_server, profiles, send_confirmation,
                           signatures, style_learning, writing_style)
from test_mail import isolated_keychain

STYLE = dict(enabled=True, preferred_format="plain", summary="Lead with the outcome.",
             guide="# Reply\nShort paragraphs. Example for review only.")
ADDRESS = "writer@example.org"


class StyleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        isolated_keychain(self)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(auth, "STATE", self.root))
        self.enterContext(patch.object(auth, "SESSION", self.root / "session.json"))
        self.identity = "hx-account:work"
        self.target = dict(account="work", identity=self.identity)
        self.row = dict(self.target, access="drafts", status="connected", address=ADDRESS,
                        aliases=["office"], send=False, downloads=False)
        self.enterContext(patch.object(managed, "accounts", side_effect=lambda *_: [self.row.copy()]))
        self.enterContext(patch.object(managed, "current", return_value=(self.identity, ADDRESS)))
        self.bridge = mcp_server.AccountBridge()

    def test_desktop_identity_conflicts_and_encryption(self):
        request = dict(self.target, op="set-writing-style", entry=STYLE, expected={})
        self.assertEqual(desktop.dispatch(request), STYLE)
        self.assertEqual(desktop.dispatch(dict(self.target, op="writing-style")), STYLE)
        with profiles.select("work"):
            path = writing_style._path(self.identity)
            self.assertNotIn(STYLE["summary"].encode(), path.read_bytes())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(writing_style.load("another-id"), {})
            signatures.change(self.identity, "new", {"markdown": "A footer"})
        with profiles.select("other"):
            self.assertEqual(writing_style.load(self.identity), {})
        for bad in (dict(request, identity="new-user"), request, dict(self.target, op="clear-writing-style", expected={})):
            with self.assertRaises(MailError):
                desktop.dispatch(bad)
        self.assertEqual(desktop.dispatch(dict(self.target, op="clear-writing-style", expected=STYLE)), {})
        self.assertFalse(path.exists())
        self.assertEqual(desktop.dispatch(dict(self.target, op="signatures"))["new"]["markdown"], "A footer")

    def test_compact_reply_preview_all_providers(self):
        desktop.dispatch(dict(self.target, op="set-writing-style", entry=STYLE))
        for provider in ("exchange", "gmail", "yahoo"):
            self.row["provider"] = provider
            owner, attr = ((mcp_server.MailBridge, "call") if provider == "exchange" else
                           (mcp_server.mail_provider, "imap_call"))
            with patch.object(owner, attr, return_value={"result": {"to": ["recipient@example.org"]}}):
                result = self.bridge.call("preview_reply", dict(account="work", local_id=1))["result"]
            self.assertEqual(result["writing_style"], writing_style.brief(STYLE))
            self.assertNotIn("Example for review", str(result))
            self.assertEqual(result["to"], ["recipient@example.org"])

    def test_permissions_and_invalid_changes(self):
        desktop.dispatch(dict(self.target, op="set-writing-style", entry=STYLE))
        mac = self.enterContext(patch.object(send_confirmation, "_mac_dialog", return_value=True))
        for changes in ({}, {"guide": " "}, {"summary": "x"*501}, {"guide": "x"*65537},
                        {"preferred_format": "script"}, {"guide": "\0"}, {"enabled": 1},
                        {"guide": "new", "account": "office"}, {"send": True}):
            with self.assertRaises(MailError):
                self.bridge.call("set_writing_style", {"account": "work", **changes})
        self.row["access"] = "read"
        self.assertNotIn("writing_style", self.bridge.call("list_accounts", {})["result"]["accounts"][0])
        for name in mcp_server._STYLE_TOOLS:
            with self.assertRaises(MailError):
                self.bridge.call(name, dict(account="work"))
        mac.assert_not_called()

    def test_changed_during_prompt_or_access_revoke(self):
        def edit(_):
            desktop.dispatch(dict(self.target, op="set-writing-style", entry=STYLE))
            return True

        with patch.object(send_confirmation, "_mac_dialog", side_effect=edit):
            with self.assertRaisesRegex(MailError, "changed"):
                self.bridge.call("set_writing_style", dict(account="work", guide="unreviewed"))
        self.assertEqual(self.bridge.call("get_writing_style", dict(account="work"))["result"], STYLE)
        with patch.object(send_confirmation, "_mac_dialog", side_effect=lambda _: self.row.update(access="read") or True):
            with self.assertRaisesRegex(MailError, "access changed"):
                self.bridge.call("clear_writing_style", dict(account="work"))

    async def test_full_mcp_flow(self):
        approvals = []
        async def respond(ctx, params):
            field, = params.requestedSchema["required"]
            approvals.append(field)
            return types.ElicitResult(action="accept", content={field: True})

        server = mcp_server.create_server(self.bridge)
        self.assertIn("writing_style", server.instructions)
        async with connected(server, elicitation_callback=respond) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            self.assertTrue(mcp_server._STYLE_TOOLS.keys() <= tools)
            self.assertIn("learn_email_style", [p.name for p in (await client.list_prompts()).prompts])
            prompt = await client.get_prompt("learn_email_style", {"account": "work"})
            self.assertIn("period=year", prompt.messages[0].content.text)
            async def call(name, **kw):
                response = await client.call_tool(name, dict(account="work", **kw))
                self.assertFalse(response.isError, response.content)
                return response.structuredContent["result"]
            with patch.object(style_learning, "analyze", return_value={"samples": [], "saved": False}) as analyze:
                self.assertFalse((await call("analyze_writing_style"))["saved"])
                self.assertEqual(analyze.call_args.args[1]["period"], "year")
            self.assertFalse((await call("get_writing_style"))["enabled"])
            self.assertEqual(await call("set_writing_style", **STYLE), writing_style.brief(STYLE))
            accounts = (await client.call_tool("list_accounts", {})).structuredContent["result"]["accounts"]
            self.assertEqual(accounts[0]["writing_style"], writing_style.brief(STYLE))
            self.assertNotIn(STYLE["guide"], str(accounts))
            self.assertEqual(await call("get_writing_style"), STYLE)
            await call("set_writing_style", enabled=False)
            self.assertEqual(await call("get_writing_style"), {"enabled": False})
            self.assertNotIn(STYLE["summary"], str(self.bridge.call("list_accounts", {})))
            self.assertEqual(await call("clear_writing_style"), {"enabled": False})
        self.assertEqual(approvals, ["share_samples", "change_style", "change_style", "change_style"])

    async def test_baton_reviews_samples_and_returns_edited_style(self):
        bridge = mcp_server.AccountBridge(confirmation="desktop")
        answers, payloads = [], []
        reviews = Mock()
        async def request(payload, host):
            payloads.append(payload)
            return answers.pop(0)
        reviews.request = request
        mac = self.enterContext(patch.object(send_confirmation, "_mac_dialog", return_value=True))
        async with connected(mcp_server.create_server(bridge, reviews=reviews)) as client:
            async def call(name, error=None, **kw):
                response = await client.call_tool(name, dict(account="work", **kw))
                self.assertEqual(response.isError, error is not None, response.content)
                data = response.structuredContent
                return data["error"] if error else data["result"]
            tools = {t.name: t.description for t in (await client.list_tools()).tools}
            self.assertIn("edited_in_baton", tools["set_writing_style"])
            answers.append({"decision": "reject"})
            with patch.object(style_learning, "analyze") as analyze:
                self.assertEqual(await call("analyze_writing_style", "confirmation_declined"), "confirmation_declined")
                analyze.assert_not_called()
                answers.append({"decision": "approve"})
                analyze.return_value = {"samples": [], "saved": False}
                self.assertFalse((await call("analyze_writing_style"))["saved"])
            self.assertEqual(payloads[-1]["kind"], "samples")
            edited = dict(STYLE, guide="# Reply\nWarm and brief.")
            answers.append({"decision": "approve", "edited": edited})
            result = await call("set_writing_style", **STYLE)
            self.assertTrue(result["edited_in_baton"])
            self.assertEqual(payloads[-1]["kind"], "style")
            self.assertEqual(payloads[-1]["proposed"], STYLE)
            self.assertEqual(await call("get_writing_style"), edited)
            answers.append({"decision": "approve", "edited": {"guide": "partial"}})
            self.assertEqual(await call("set_writing_style", "invalid_style", summary="Changed"), "invalid_style")
            answers.append({"decision": "send"})
            self.assertEqual(await call("clear_writing_style", "confirmation_declined"), "confirmation_declined")
            answers.append({"decision": "approve"})
            self.assertEqual(await call("clear_writing_style"), {"enabled": False})
            self.assertEqual(payloads[-1]["action"], "clear")
        mac.assert_not_called()

    def test_decline_before_reading_or_saving(self):
        with patch.object(send_confirmation, "_mac_dialog", return_value=False), \
                patch.object(style_learning, "analyze") as analyze:
            for name, fields in [("analyze_writing_style", {}), ("set_writing_style", STYLE)]:
                with self.assertRaisesRegex(MailError, "unchanged|No samples"):
                    self.bridge.call(name, dict(account="work", **fields))
            analyze.assert_not_called()
        self.assertEqual(desktop.dispatch(dict(self.target, op="writing-style")), {})


class Sampling(unittest.TestCase):
    def test_exchange_sparse_hits_verify_sent_detail(self):
        from test_live_search import result_page
        from test_hx_writes import number
        from test_hx_session import Peer
        from test_replies import message, SENDER
        from test_hx import binary
        from exchange_mail import cache, hx
        from exchange_mail.hx_client import HxClient
        isolated_keychain(self)
        db = cache.connect(Path(self.enterContext(TemporaryDirectory())))
        self.addCleanup(db.close)
        def exchange(request):
            if next(hx._fields(request))[0] == "32.36":
                return result_page(request, parent=b"sent-key").replace(number(0, 8, 6), number(0, 8, 3))
            doc = message(b"old-item", body="We can publish the results when the review is complete.")
            return doc.replace(binary(b"inbox"), binary(b"sent-key")).replace(number(0, 8, 1), number(0, 8, 3))
        client = HxClient(db, "work", exchange, Peer.options, operations={"32.36", "13.31"})
        client.folder_keys["sentitems"] = b"sent-key"
        args = dict(imap=False, window=style_learning.scope("last_100"), footers=[], check=lambda: None)
        result = style_learning.sample(client, address=SENDER, **args)
        self.assertEqual(result["usable_unique"], 1)
        self.assertNotIn("@", str(result))
        self.assertEqual(style_learning.sample(client, address=ADDRESS, **args)["usable_unique"], 0)

    def test_imap_peek_cached_reuse_and_automation(self):
        from test_imap_client import IDENTITY, Peer
        from test_desktop_gmail import GmailPeer
        from exchange_mail import cache, imap_mime
        from exchange_mail.imap_client import ImapClient
        isolated_keychain(self)
        for provider, peer in (("gmail", GmailPeer()), ("yahoo", Peer())):
            db = cache.connect(Path(self.enterContext(TemporaryDirectory())))
            self.addCleanup(db.close)
            client = ImapClient(db, IDENTITY, peer, provider=provider)
            peer.raw = (b"From: writer@example.org\r\nTo: member@example.test\r\nSubject: Plans\r\n\r\n"
                        b"I can review the changes before our next meeting.")
            args = dict(imap=True, window=style_learning.scope("last_100"), address=ADDRESS,
                        footers=[], check=lambda: None)
            first = style_learning.sample(client, **args)
            self.assertEqual(first["usable_unique"], 1)
            self.assertEqual(first["bodies_fetched"], 4)
            self.assertEqual(style_learning.sample(client, **args)["bodies_fetched"], 0)
            self.assertTrue(all(b"Sent Items" in call[1] for call in peer.calls if call[0] == "select"))
            for header in [b"Auto-Submitted: auto-replied", b"Content-Type: text/calendar"]:
                msg, _ = imap_mime.decode(header + b"\r\n" + peer.raw, "key", full=True)
                self.assertTrue(msg.get("is_automated") or msg.get("is_calendar"))

    def test_search_hit_with_body_without_headers_requires_detail(self):
        client = Mock(search_coverage={})
        summary = {"from": ADDRESS, "local_id": 1, "folder": "sentitems", "body_cached": True}
        client.search.return_value = [summary]
        client.cache.read.return_value = dict(summary, body="An old body without recipient names.")
        client.read.return_value = dict(summary, is_draft=False, to=["person@example.org"],
                                        body="I finished checking the report and it looks good.")
        result = style_learning.sample(client, imap=False, window=style_learning.scope("last_100"),
                                       address=ADDRESS, footers=[], check=lambda: None)
        client.read.assert_called_once_with(1)
        self.assertEqual(result["usable_unique"], 1)
        self.assertTrue(result["samples"][0]["same_domain"])
        self.assertNotIn("old body", str(result))

    def test_windows(self):
        day = date(2025, 1, 1)
        self.assertEqual(style_learning.scope(today=day)["start_date"], "2024-01-03")
        window = style_learning.scope("custom", "2024-01-01", "2024-12-31", today=day)
        self.assertEqual(style_learning._windows(window)[-1]["received_before"], "2025-01-01")
        for args in (("year", "2024-01-01"), ("custom",), ("custom", "2024-01-01", "2025-01-01"),
                     ("custom", "2025-01-01", "2024-12-31"), ("custom", "2024-12-01", "2025-02-01")):
            with self.assertRaises(MailError):
                style_learning.scope(*args, today=day)

    def test_both_providers_filtered_before_and_after_read(self):
        for imap in (False, True):
            client = Mock()
            client.search_coverage, client.next_offset = {}, None
            client.folders.return_value = [dict(folder_id="verified", special_use="sentitems", selectable=True)]
            summary = {"from": ADDRESS, "received": "2024-03-12T12:00:00Z", "folder": "sentitems",
                       "folder_id": "verified", "subject": "Re: A private subject"}
            client.search.return_value = [dict(summary, local_id=1), dict(summary, local_id=2, body_cached=True),
                dict(summary, local_id=3, folder="inbox"), dict(summary, local_id=4, **{"from": "stranger@example.org"}),
                dict(summary, local_id=5, received="2022-03-12T12:00:00Z")]
            body = "I finished the review early and shared it with person@example.org.\n\nMy private footer"
            client.read.return_value = dict(summary, is_draft=False, body=body, to=["friend@example.org"])
            client.cache.read.return_value = dict(summary, is_draft=False, body=body, folder="inbox", recipient_names={})
            window = style_learning.scope("custom", "2024-03-11", "2024-03-13")
            result = style_learning.sample(client, imap=imap, window=window, address=ADDRESS,
                                           footers=["My private footer"], check=lambda: None)
            self.assertEqual(len(result["samples"]), 1)
            self.assertNotRegex(json.dumps(result), "private footer|@|private subject|folder_id|local_id")
            self.assertIn("finished the review", result["samples"][0]["text"])
            client.read.assert_called_once_with(1)
            client.cache.read.assert_called_once_with(2)
            self.assertEqual(client.search.call_args.kwargs["folder"], "verified" if imap else "sentitems")

    def test_bounds_and_no_folder_name_fallback(self):
        client = Mock()
        client.folders.return_value = [dict(folder_id="fake", path="Sent", selectable=True)]
        args = dict(imap=True, window=style_learning.scope("last_500"), address=ADDRESS,
                    footers=[], check=lambda: None)
        with self.assertRaises(MailError):
            style_learning.sample(client, **args)
        client.search.assert_not_called()
        client.folders.return_value[0]["special_use"] = "sentitems"
        def page(**kwargs):
            n = kwargs["offset"]
            client.next_offset = n + 100
            return [{"local_id": n+i, "folder": "sentitems", "folder_id": "fake", "from": ADDRESS} for i in range(100)]
        client.search.side_effect = page
        client.read.return_value = dict(is_draft=True)
        result = style_learning.sample(client, **args)
        self.assertEqual(result["summaries_checked"], 500)
        self.assertEqual(client.read.call_count, style_learning.MAX_READS)
        self.assertEqual(result["samples"], [])
