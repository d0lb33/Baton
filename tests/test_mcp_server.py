"""MCP integration with a synthetic Hx peer and isolated SQLite databases."""
import asyncio
from contextlib import closing
import json
import logging
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import ANY, Mock, patch

from mcp import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session as connected

from exchange_mail import auth, compose, hx, mcp_server, send_confirmation
from exchange_mail.cache import HX_SNAPSHOT, Mailbox, connect, hx_account
from exchange_mail.mcp_server import MailBridge, create_server
from test_hx import element, text, transfer
from test_hx_client import ack, details, draft
from test_hx_session import Peer
from test_replies import named_message
import test_hx_writes

ROOT = Path(__file__).resolve().parents[1]


def fixture_provider():
    peer = Peer()
    peer.page_limit = 12
    peer.supported_operations = {"13.31", "2.6"}
    peer.replies = [ack(), draft(), ack(), draft("Test", "Hello")]
    return peer.open()


class MailMCP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.peer = Peer()
        logger = logging.getLogger("mcp")
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.CRITICAL)
        entry = Mock()
        entry.load.return_value = self.peer.open
        for guard in (patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)),
                      patch("exchange_mail.hx_session.entry_points", return_value=(entry,)),
                      patch.object(auth, "session", side_effect=AssertionError("unexpected login")),
                      patch("requests.post", side_effect=AssertionError("unexpected HTTP"))):
            guard.start()
            self.addCleanup(guard.stop)

    def tearDown(self):
        self.assertEqual(self.peer.opened, self.peer.closed)

    async def call(self, session, name, args=None, error=None):
        reply = await session.call_tool(name, args or {})
        self.assertEqual(reply.isError, error is not None, reply.content)
        data = reply.structuredContent
        self.assertEqual(json.loads(reply.content[0].text), data)
        if error:
            self.assertEqual(data["error"], error)
        self.assertNotIn("private-test-value", reply.content[0].text)
        return data

    async def test_update_once_per_version_and_status_always_available(self):
        bridge = MailBridge()
        bridge.update = {"status": "available", "latest": "1.2.3"}
        async with connected(create_server(bridge)) as client:
            first = await self.call(client, "list_folders")
            self.assertEqual(first["update_notice"], bridge.update)
            status = await self.call(client, "mail_status")
            self.assertNotIn("update_notice", status)
            self.assertEqual(status["result"]["version"], mcp_server.__version__)
            self.assertEqual(status["result"]["update"], bridge.update)
            bridge.update = {"status": "available", "latest": "1.2.4"}
            second = await self.call(client, "mail_status")
            self.assertEqual(second["update_notice"], bridge.update)

    async def test_read_only_and_validation_before_sync(self):
        with patch.object(self.peer, "initial_documents", wraps=self.peer.initial_documents) as sync:
            async with connected(create_server(MailBridge())) as client:
                listing = await client.list_tools()
                names = {t.name for t in listing.tools}
                self.assertIn("list_messages", names)
                self.assertNotIn("create_draft", names)
                self.assertTrue(all(t.annotations.readOnlyHint for t in listing.tools))
                status = await self.call(client, "mail_status")
                self.assertEqual(status["result"]["cache"]["messages"], 0)
                for key in ("create_draft", "move_message", "send_to_self", "unknown"):
                    await self.call(client, key, error="tool_unavailable")
                for args in ({"limit": True}, {"offset": -1}, {"path": "private-test-value"}):
                    await self.call(client, "list_messages", args, "invalid_arguments")
                sync.assert_not_called()

    async def test_subscribe_and_resume_events_without_mail_sync(self):
        updated = asyncio.Event()

        async def receive(message):
            if getattr(getattr(message, "root", None), "method", None) == "notifications/resources/updated":
                updated.set()

        self.peer.initial_documents = Mock(side_effect=AssertionError("unexpected mail sync"))
        server = create_server(MailBridge())
        self.assertTrue(server.create_initialization_options().capabilities.resources.subscribe)
        async with connected(server, message_handler=receive) as client:
            resource, = (await client.list_resources()).resources
            self.assertEqual(str(resource.uri), "mail://sync/changes")
            await client.subscribe_resource(resource.uri)
            with closing(connect(self.path)) as db, db:
                db.execute("INSERT INTO sync_changes(account,scope,observed,kind,local_id) VALUES(?,?,?,?,?)",
                           (hx_account(self.peer.account), "inbox", 100, "entered", 44))
            await asyncio.wait_for(updated.wait(), timeout=4)
            cursor = await client.read_resource(resource.uri)
            latest = json.loads(cursor.contents[0].text)["latest"]
            page = (await self.call(client, "list_changes", {"after": 0}))["result"]
            self.assertEqual(page["next_cursor"], latest)
            self.assertEqual(page["events"][0]["local_id"], 44)
            await client.unsubscribe_resource(resource.uri)
            await self.call(client, "list_changes", {"after": -1}, "invalid_arguments")
        self.peer.initial_documents.assert_not_called()

    async def test_recipient_names_and_no_guess_guidance(self):
        msg = named_message()
        self.peer.initial = [msg]
        self.peer.replies = [msg]
        server = create_server(MailBridge())
        self.assertIn("Never guess a name from an email address", server.create_initialization_options().instructions)
        async with connected(server) as client:
            catalog = {t.name: t.description for t in (await client.list_tools()).tools}
            for tool in ("read_message", "read_messages", "preview_reply"):
                self.assertIn("recipient_names", catalog[tool])
                self.assertIn("Never guess", catalog[tool])
            row, = (await self.call(client, "list_messages", {"include_replies": False}))["result"]
            local = row["local_id"]
            read = await self.call(client, "read_message", {"local_id": local, "source": "live"})
            names = read["result"]["recipient_names"]
            self.assertEqual(set(names), {"to", "cc", "bcc", "reply_to"})
            batch = await self.call(client, "read_messages", {"local_ids": [local], "source": "local"})
            self.assertEqual(batch["result"][0]["recipient_names"], names)
        self.assertEqual(self.peer.operations, ["13.31"])

    async def test_window_body_attachment_and_search(self):
        self.peer.page_limit = 10
        msg = details(file=b"file-key")
        self.peer.initial = [msg]
        self.peer.replies = [transfer(0, b"abcdef", b"file-key")]
        async with connected(create_server(MailBridge())) as client:
            data = await self.call(client, "list_messages")
            self.assertEqual(data["coverage"], {"partial": True, "page_limit": 10, "session_messages": 1})
            row, = data["result"]
            args = {"local_id": row["local_id"]}
            body = await self.call(client, "read_message", dict(args, limit=2))
            self.assertEqual((body["result"]["body"], body["result"]["next_offset"]), ("Bo", 2))
            self.assertEqual(body["source"], "hx-cache")
            with patch.object(self.peer, "initial_documents", side_effect=AssertionError("unexpected sync")):
                tail = await self.call(client, "read_message", dict(args, offset=2))
            self.assertEqual((tail["source"], tail["result"]["body"]), ("hx-cache", "dy"))
            files = await self.call(client, "list_attachments", args)
            self.assertEqual(files["source"], "hx-cache")
            args.update(attachment_id=files["result"][0]["id"], limit=3)
            first = await self.call(client, "read_attachment", args)
            self.assertEqual(first["result"]["data_base64"], "YWJj")
            with patch.object(self.peer, "initial_documents", side_effect=AssertionError("unexpected sync")):
                rest = await self.call(client, "read_attachment", dict(args, offset=3))
            self.assertEqual((rest["source"], rest["result"]["data_base64"]), ("hx-cache", "ZGVm"))
            found = await self.call(client, "search_mail", {"query": "body"})
            self.assertEqual(found["result"][0]["local_id"], row["local_id"])
            await self.call(client, "list_messages", {"offset": 10}, "hx_page_unavailable")
        self.assertEqual(self.peer.operations.count("2.34"), 1)

    async def test_drafts_only_with_duplicate_request_and_no_send(self):
        self.peer.supported_operations = {"13.31", "2.6", "4.45", "1.62"}
        self.peer.replies = [ack(), draft(), ack(), draft("Test", "Text")]
        async with connected(create_server(MailBridge(access="drafts"))) as client:
            writes = {t.name for t in (await client.list_tools()).tools if not t.annotations.readOnlyHint}
            self.assertEqual(writes, {"create_draft", "create_reply_draft", "update_draft"})
            for name in ("move_message", "send_to_self", "create_self_draft", "attach_file"):
                await self.call(client, name, error="tool_unavailable")
            args = {"subject": "Test", "body": "Text", "request_id": "test-1"}
            await self.call(client, "create_draft", dict(args, to="someone"), "invalid_arguments")
            a, b = await asyncio.gather(*(self.call(client, "create_draft", args) for _ in range(2)))
            self.assertEqual({a["result"]["outcome"], b["result"]["outcome"]},
                             {"saved", "previously_confirmed"})
            await self.call(client, "create_draft", dict(args, body="Other"), "request_conflict")
        self.assertEqual(self.peer.operations, ["2.6", "13.31", "2.6", "13.31"])

    async def test_markdown_catalog_draft_and_confirmation(self):
        recipient = "user@example.org"
        self.peer.own_addresses = ("sender@example.org",)
        blank = details(b"new", b"drafts", 2, subject="", body="")
        original = test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,))
        html = compose.render("**Body**", body_format="markdown")
        formatted = original.replace(text("<pre>Body</pre>"), b"\x03" + html.encode() + b"\0")
        self.peer.replies = [ack(), blank, ack(), formatted]
        bridge = MailBridge(provider="fixture", access="drafts", allow_send=True)
        async with connected(create_server(bridge)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            for name in ("create_draft", "create_reply_draft", "update_draft", "send_draft"):
                rule = tools[name].inputSchema["properties"]["body_format"]
                self.assertEqual(rule["default"], "plain")
                self.assertEqual(rule["enum"], ["plain", "markdown", "html"])
            self.assertIn("Prefer body_format=markdown", tools["create_reply_draft"].description)
            args = dict(subject="Mail", body="**Body**", request_id="md-test", body_format="markdown")
            await self.call(client, "create_draft", dict(args, body_format="rtf"), "invalid_arguments")
            created = await self.call(client, "create_draft", dict(args, to=[recipient]))
            self.peer.initial = [formatted]
            args.update(local_id=created["result"]["local_id"], to=recipient)
            with patch.object(send_confirmation, "approve", return_value=False) as review:
                self.peer.replies = [original, formatted]
                await self.call(client, "send_draft", args, "send_conflict")
                review.assert_not_called()
                await self.call(client, "send_draft", args, "send_cancelled")
                self.assertEqual(review.call_args.kwargs["body"], "Body")
            self.assertNotIn("1.62", self.peer.operations)

    async def test_html_draft_revision_send_review_and_no_implicit_submission(self):
        recipient = "user@example.org"
        self.peer.own_addresses = ("sender@example.org",)
        blank = details(b"new", b"drafts", 2, subject="", body="")
        original = test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,))
        body = '<a href="https://example.org/" style="background-color:#461d7c;color:white">Details</a>'
        html = compose.render(body, body_format="html")
        formatted = original.replace(text("<pre>Body</pre>"), b"\x03" + html.encode() + b"\0")
        self.peer.replies = [ack(), blank, ack(), formatted]
        bridge = MailBridge(provider="fixture", access="drafts", allow_send=True)
        async with connected(create_server(bridge)) as client:
            args = dict(subject="Mail", body=body, request_id="html-test", body_format="html", to=[recipient])
            await self.call(client, "create_draft", dict(args, body="<script>bad()</script>"), "invalid_draft")
            created = (await self.call(client, "create_draft", args))["result"]
            self.assertEqual(created["outcome"], "saved")
            self.peer.initial = [formatted]
            self.peer.replies = [formatted]
            send = dict(expected_revision=created["draft_revision"], local_id=created["local_id"])
            with patch.object(send_confirmation, "approve", return_value=False) as review:
                await self.call(client, "send_draft", send, "send_cancelled")
                self.assertEqual(review.call_args.kwargs["body"], "Details")
                self.assertIn("Link: https://example.org/", review.call_args.kwargs["details"])
        self.assertNotIn("1.62", self.peer.operations)

    async def test_send_requires_separate_access(self):
        with self.assertRaises(ValueError):
            MailBridge(allow_send=True)
        for access in ("drafts", "writes"):
            async with connected(create_server(MailBridge(access=access))) as client:
                await self.call(client, "send_draft", {}, "tool_unavailable")
        self.assertFalse(self.peer.operations)

    async def test_exact_send_confirmation_and_readback(self):
        recipient = "user@example.org"
        self.peer.own_addresses = ("sender@example.org",)
        def copy(**kw):
            return test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,), **kw)
        blank = details(b"new", b"drafts", 2, subject="", body="")
        blank = blank[:-3] + element(2, 55, b"") + test_hx_writes.number(2, 58, 1) + blank[-3:]
        self.peer.replies = [ack(), blank, ack(), copy()]
        bridge = MailBridge(provider="fixture", access="drafts", allow_send=True)
        async with connected(create_server(bridge)) as client:
            args = dict(request_id="unique", subject="Mail", body="Body")
            created = await self.call(client, "create_draft", dict(args, to=[recipient]))
            self.peer.initial = [copy()]
            args.update(local_id=created["result"]["local_id"], to=recipient)
            with patch.object(send_confirmation, "approve", return_value=False) as review:
                await self.call(client, "send_draft", dict(args, confirmed=True), "invalid_arguments")
                for bad in (dict(to="other@example.org"), dict(body="wrong"), dict(request_id="wrong")):
                    await self.call(client, "send_draft", {**args, **bad}, "send_conflict")
                for changed in (copy(file=b"file"), copy(extra=element(1, 54, b"")),
                                copy(extra=element(1, 55, b""))):
                    self.peer.replies = [changed]
                    await self.call(client, "send_draft", args, "send_conflict")
                review.assert_not_called()
                self.peer.replies = [copy()]
                await self.call(client, "send_draft", args, "send_cancelled")
                review.assert_called_once_with(sender="sender@example.org", to=recipient, subject="Mail",
                                               body="Body", context=ANY)
                review.return_value = True
                self.peer.replies = [copy(), copy(file=b"changed")]
                await self.call(client, "send_draft", args, "send_conflict")
                self.assertNotIn("1.62", self.peer.operations)
                self.peer.replies = [copy(), copy(), hx.HEADER + element(1, 62, b""), copy(sent=True)]
                result = await self.call(client, "send_draft", args)
                self.assertEqual(result["result"]["outcome"], "sent_copy_confirmed")
                self.peer.replies = [copy()]
                await self.call(client, "send_draft", args, "send_already_attempted")
                self.assertEqual(review.call_count, 3)
                self.assertEqual(self.peer.operations.count("1.62"), 1)

    async def test_native_form_acceptance_and_fail_closed(self):
        self.peer.own_addresses = ("sender@example.org",)
        to = "friend@example.org"
        def copy(sent=False):
            return test_hx_writes.WriteTests.recipient_copy(destinations=(to,), sent=sent)
        prompts = []
        choices = iter([("decline", None), ("cancel", None), ("accept", {"send": False}),
                        ("accept", {"send": "true"}), ("accept", {}), ("accept", {"send": True})])

        async def respond(context, params):
            prompts.append(params)
            action, content = next(choices)
            return types.ElicitResult(action=action, content=content)

        server = create_server(MailBridge(provider="fixture", access="writes", allow_send=True))
        with patch.object(send_confirmation.subprocess, "run") as mac:
            async with connected(server, elicitation_callback=respond) as client:
                args = dict(request_id="native", subject="Mail", body="Body")
                blank = details(b"new", b"drafts", 2, subject="", body="")
                self.peer.replies = [ack(), blank, ack(), copy()]
                created = await self.call(client, "create_draft", dict(args, to=[to]))
                args.update(local_id=created["result"]["local_id"], to=to)
                self.peer.initial = [copy()]
                for _ in range(5):
                    self.peer.replies = [copy()]
                    await self.call(client, "send_draft", args, "send_cancelled")
                self.assertNotIn("1.62", self.peer.operations)
                self.peer.replies = [copy(), copy(), hx.HEADER + element(1, 62, b""), copy(True)]
                sent = await self.call(client, "send_draft", args)
                self.assertEqual(sent["result"]["outcome"], "sent_copy_confirmed")
                self.assertEqual(self.peer.operations.count("1.62"), 1)
                self.assertEqual(len(prompts), 6)
                for p in prompts:
                    self.assertIs(p.requestedSchema["properties"]["send"]["default"], False)
                    for field in ("sender@example.org", to, "Subject: Mail", "Body", "Bcc: none"):
                        self.assertIn(field, p.message)
            mac.assert_not_called()

    async def test_form_capabilities_and_mac_fallback(self):
        ctx = Mock()
        caps = ctx.session.client_params.capabilities
        for features, expected in (({}, True), ({"url": {}}, False), ({"form": {}}, True)):
            caps.elicitation = types.ElicitationCapability(**features)
            self.assertEqual(send_confirmation.supports_form(ctx), expected)
        caps.elicitation = None
        args = dict(sender="me@example.org", to="one@example.org", subject="Mail", body="private body")
        with patch.object(send_confirmation.sys, "platform", "darwin"), patch.object(
                send_confirmation.subprocess, "run") as mac:
            mac.return_value.stdout = "cancelled"
            self.assertFalse(send_confirmation.approve(context=ctx, **args))
            self.assertNotIn(args["body"], str(mac.call_args.args))
            self.assertEqual(json.loads(mac.call_args.kwargs["input"]), args)
            mac.side_effect = send_confirmation.subprocess.TimeoutExpired("osascript", 120)
            self.assertFalse(send_confirmation.approve(context=ctx, **args))

    async def test_host_failure_never_opens_a_second_prompt(self):
        import anyio
        from unittest.mock import AsyncMock
        ctx = Mock()
        ctx.session.client_params.capabilities.elicitation = types.ElicitationCapability(form={})
        ctx.session.elicit_form = AsyncMock(side_effect=[TimeoutError(), RuntimeError("disconnected")])
        def ask():
            return send_confirmation.approve(context=ctx, sender="me@example.org", to="one@example.org",
                                             subject="Review", body="Body")
        with patch.object(send_confirmation.subprocess, "run") as mac:
            self.assertFalse(await anyio.to_thread.run_sync(ask))
            with self.assertRaises(mcp_server.MailError) as err:
                await anyio.to_thread.run_sync(ask)
            self.assertEqual(err.exception.code, "confirmation_unavailable")
            mac.assert_not_called()

    async def test_batch_tools_require_write_access_and_default_to_preview(self):
        names = {"move_messages", "set_read_states", "set_flags", "set_categories"}
        for access in ("read", "drafts"):
            self.assertFalse(names.intersection(t["name"] for t in MailBridge(access=access).list_tools()))
        item = test_hx_writes.item
        self.peer.initial = [item(), details(b"other")]
        async with connected(create_server(MailBridge(access="writes"))) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            for name in names:
                self.assertFalse(tools[name].annotations.readOnlyHint)
                self.assertIs(tools[name].inputSchema["properties"]["preview"]["default"], True)
            args = {"local_ids": [1, 2], "is_read": True}
            for bad in ({"local_ids": [1, 1]}, {"local_ids": [1, False]}, {"preview": "false"}):
                await self.call(client, "set_read_states", args | bad, error="invalid_arguments")
            self.peer.replies = list(self.peer.initial)
            result = (await self.call(client, "set_read_states", args))["result"]
            self.assertEqual(result["counts"], {"would_update": 2})
            self.assertEqual(self.peer.operations, ["13.31", "13.31"])
            self.peer.replies = [item(), hx.HEADER + element(2, 28, b""), item(read=True)]
            result = (await self.call(client, "set_read_states",
                                      args | {"preview": False, "local_ids": [999, 1]}))["result"]
            self.assertFalse(result["ok"])
            self.assertEqual(result["counts"], {"failed": 1, "updated": 1})
            self.assertEqual(self.peer.operations[-3:], ["13.31", "2.28", "13.31"])

    async def test_batch_flags_acknowledge_and_categories_return_verified_labels(self):
        self.peer.initial.append(details(b"other"))
        async with connected(create_server(MailBridge(access="writes"))) as client:
            ack = hx.HEADER + element(2, 32, b"")
            self.peer.replies = [details(), ack, details(b"other"), ack]
            args = dict(local_ids=[1, 2], preview=False)
            result = (await self.call(client, "set_flags", dict(args, flagged=True)))["result"]
            self.assertEqual(result["counts"], {"acknowledged": 2})
            self.assertTrue(all(r["readback_verified"] is False for r in result["results"]))
            self.peer.replies = [details(categories=["Keep", "Review"]), hx.HEADER + element(26, 16, b""),
                                 details(categories=["Keep"]), details(b"other")]
            result = (await self.call(client, "set_categories", dict(args, category="Review", add=False)))["result"]
            self.assertEqual(result["counts"], {"updated": 1, "unchanged": 1})
            self.assertTrue(all(r["readback_verified"] for r in result["results"]))
            self.assertEqual([r["categories"] for r in result["results"]], [["Keep"], []])
            self.assertEqual(self.peer.operations[-4:], ["13.31", "26.16", "13.31", "13.31"])

    async def test_write_mode_respects_capabilities_and_never_exposes_send(self):
        self.peer.supported_operations = {"4.45", "1.62", "13.31"}
        async with connected(create_server(MailBridge(access="writes"))) as client:
            writes = {t.name for t in (await client.list_tools()).tools if not t.annotations.readOnlyHint}
            self.assertEqual(writes, {"move_message", "move_messages"})
            for name in ("create_self_draft", "send_to_self", "send_message", "set_read_state"):
                await self.call(client, name, error="tool_unavailable")
        self.assertFalse(self.peer.operations)

    async def test_account_change_stops_before_sync_and_provider_errors_are_private(self):
        async with connected(create_server(MailBridge())) as client:
            await client.list_tools()
            self.peer.replies = [RuntimeError("private-test-value")]
            await self.call(client, "read_message", {"local_id": 1}, "hx_session_error")
            self.peer.account = "other"
            with patch.object(self.peer, "initial_documents") as sync:
                await self.call(client, "list_messages", error="account_changed")
                sync.assert_not_called()
            self.assertEqual([t.name for t in (await client.list_tools()).tools], ["mail_status"])
            await self.call(client, "mail_status", error="account_changed")

    async def test_missing_login_and_refresh(self):
        with patch.object(auth, "session") as login:
            login.side_effect = auth.LoginRequired("private-test-value")
            async with connected(create_server(MailBridge(offline="cache"))) as client:
                self.assertEqual([t.name for t in (await client.list_tools()).tools], ["mail_status"])
                await self.call(client, "mail_status", error="login_required")
                login.side_effect = None
                login.return_value = {"account": "first"}
                names = {t.name for t in (await client.list_tools()).tools}
                self.assertIn("search_mail", names)
                self.assertNotIn("list_messages", names)
                await self.call(client, "search_mail")
                login.return_value = {"account": "second"}
                await self.call(client, "search_mail", error="account_changed")
        self.assertEqual(self.peer.opened, 0)
        with self.assertRaises(ValueError):
            MailBridge(offline="snapshot", access="drafts")

    def isolated_app(self):
        # Copy only source files. The child process cannot open the real workspace database.
        app = self.path / "app"
        app.mkdir()
        shutil.copy2(ROOT / "mail-mcp", app)
        shutil.copytree(ROOT / "exchange_mail", app / "exchange_mail", ignore=shutil.ignore_patterns("__pycache__"))
        # The child and parent share only a synthetic cache key.
        with (app / "exchange_mail/credentials.py").open("a") as stub:
            stub.write("\ndef cache_key(root, *, create): return bytes(32)\n")
        guard = patch("exchange_mail.credentials.cache_key", return_value=bytes(32))
        guard.start()
        self.addCleanup(guard.stop)
        (app / ".venv").symlink_to(sys.prefix, target_is_directory=True)
        return app

    async def test_stdio_launcher_from_another_directory(self):
        app = self.isolated_app()
        with closing(connect(app / ".exchange-mail")) as db, db:
            Mailbox(db, HX_SNAPSHOT)._store("inbox", {"id": "test", "subject": "Demo", "body": "Hello"}, full=True)
        params = StdioServerParameters(command=str(app / "mail-mcp"), args=["--hx"], cwd=self.path,
                                       env={"EXCHANGE_MAIL_STATE_DIR": str(app / ".exchange-mail")})
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            handshake = await client.initialize()
            self.assertEqual(handshake.serverInfo.name, "baton")
            self.assertIsNotNone(handshake.capabilities.tools)
            found = await self.call(client, "search_mail", {"folder": "inbox"})
            self.assertEqual(found["source"], HX_SNAPSHOT)
            self.assertEqual(found["result"][0]["subject"], "Demo")
            await self.call(client, "create_draft", error="tool_unavailable")

    async def test_stdio_provider_discovery_and_draft(self):
        app = self.isolated_app()
        shutil.copy2(ROOT / "mail_cli.py", app)
        info = app / "test_mail-1.dist-info"
        info.mkdir()
        (info / "entry_points.txt").write_text(
            "[exchange_mail.hx]\nfixture = test_mcp_server:fixture_provider\n", encoding="utf-8")
        params = StdioServerParameters(command=str(app / "mail-mcp"), cwd=self.path,
                                       args=["--hx-session", "fixture", "--allow-drafts"],
                                       env={"PYTHONPATH": str(ROOT / "tests"),
                                            "EXCHANGE_MAIL_STATE_DIR": str(app / ".exchange-mail")})
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            status = await self.call(client, "mail_status")
            self.assertEqual(status["result"]["provider"], "fixture")
            data = await self.call(client, "list_messages", {"folder": "inbox"})
            self.assertEqual(data["coverage"]["page_limit"], 12)
            self.assertEqual(data["result"][0]["subject"], "Mail")
            saved = await self.call(client, "create_draft",
                                    {"request_id": "draft-1", "subject": "Test", "body": "Hello"})
            self.assertEqual(saved["result"]["outcome"], "saved")
            await self.call(client, "send_to_self", error="tool_unavailable")

    async def test_signature_defaults_and_confirmed_link_targets(self):
        from exchange_mail import signatures
        self.enterContext(patch.object(auth, "STATE", self.path))
        identity = hx_account(self.peer.account)
        entry = dict(markdown="**Sam**\n[Site](https://example.org)", logo_url="https://example.org/image.png")
        signatures.change(identity, "new", entry)
        recipient = "user@example.org"
        self.peer.own_addresses = ("sender@example.org",)
        blank = details(b"new", b"drafts", 2, subject="", body="")
        original = test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,))
        html = compose.render("Body", signature=signatures.render("new", **entry))
        signed = original.replace(text("<pre>Body</pre>"), b"\x03" + html.encode() + b"\0")
        self.peer.replies = [ack(), blank, ack(), signed]
        bridge = MailBridge(provider="fixture", access="drafts", allow_send=True)
        async with connected(create_server(bridge)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            for name in ("create_draft", "create_reply_draft", "update_draft", "send_draft"):
                rule = tools[name].inputSchema["properties"]["signature"]
                self.assertEqual(rule["default"], "auto")
                self.assertEqual(rule["enum"], ["auto", "new", "reply", "none"])
            args = dict(subject="Mail", body="Body", request_id="signed-test")
            await self.call(client, "create_draft", dict(args, signature="bad"), "invalid_arguments")
            created = await self.call(client, "create_draft", dict(args, to=[recipient]))
            self.peer.initial = [signed]
            send = dict(args, local_id=created["result"]["local_id"], to=recipient)
            with patch.object(send_confirmation, "approve", return_value=False) as review:
                self.peer.replies = [signed.replace(b"image.png", b"other.png"), signed]
                await self.call(client, "send_draft", send, "send_conflict")
                review.assert_not_called()
                await self.call(client, "send_draft", send, "send_cancelled")
                self.assertIn("Sam\nSite", review.call_args.kwargs["body"])
                self.assertIn("https://example.org/image.png", review.call_args.kwargs["body"])
                signatures.change(identity, "new", {"markdown": "Different"})
                await self.call(client, "create_draft", dict(args, to=[recipient]), "request_conflict")
                await self.call(client, "send_draft", send, "send_conflict")
                review.assert_called_once()
            self.assertNotIn("1.62", self.peer.operations)

    async def test_embedded_signature_draft_and_send_review(self):
        from exchange_mail import signatures
        from test_managed import PNG
        from test_hx import binary
        self.enterContext(patch.object(auth, "STATE", self.path))
        identity = hx_account(self.peer.account)
        signatures.change(identity, "new", dict(markdown="**Sam**", logo_png=PNG))
        footer = signatures.select(identity, "new")
        recipient = "user@example.org"
        self.peer.own_addresses = ("sender@example.org",)
        blank = details(b"new", b"drafts", 2, subject="", body="")
        original = test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,))
        html = compose.render("Body", signature=footer)
        saved = original.replace(text("<pre>Body</pre>"), b"\x03" + html.encode() + b"\0")
        meta = element(0, 35, element(21, 27, binary(b"att")) + element(0, 36, text(footer.filename))
                       + test_hx_writes.number(3, 35, len(footer.png)) + test_hx_writes.number(0, 38, 1)
                       + element(0, 39, text(footer.content_id)))
        signed = saved[:-3] + meta + saved[-3:]
        added = hx.HEADER + element(0, 34, element(21, 27, binary(b"att")))
        download = transfer(0, footer.png, total=len(footer.png))
        self.peer.replies = [ack(), blank, ack(), saved, added, signed, download]
        bridge = MailBridge(provider="fixture", access="drafts", allow_send=True)
        async with connected(create_server(bridge)) as client:
            args = dict(subject="Mail", body="Body", request_id="inline")
            created = await self.call(client, "create_draft", dict(args, to=[recipient]))
            self.assertEqual(created["result"]["signature"], "new")
            self.peer.initial = [signed]
            send = dict(args, local_id=created["result"]["local_id"], to=recipient)
            self.peer.replies = [signed, transfer(0, b"wrong!"), signed, download]
            with patch.object(send_confirmation, "approve", return_value=False) as review:
                await self.call(client, "send_draft", send, "signature_conflict")
                review.assert_not_called()
                await self.call(client, "send_draft", send, "send_cancelled")
                self.assertTrue(review.call_args.kwargs["inline_logo"])
                self.assertIn("Sam", review.call_args.kwargs["body"])
            self.assertNotIn("1.62", self.peer.operations)
            self.assertEqual(self.peer.operations.count("0.34"), 1)

    async def test_native_approval_reopens_session_and_checks_again_before_one_send(self):
        import anyio
        recipient = "colleague@example.org"
        self.peer.own_addresses = ("me@example.org",)
        saved = test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,))
        changed = test_hx_writes.WriteTests.recipient_copy(destinations=("other@example.org",))
        sent = test_hx_writes.WriteTests.recipient_copy(sent=True, destinations=(recipient,))
        self.peer.initial = [saved]
        args = dict(local_id=1, expected_revision=hx.messages(saved)[0]["draft_revision"])
        limiter = anyio.CapacityLimiter(1)
        reviews = Mock()
        async def approve(payload, host):
            self.assertEqual(limiter.borrowed_tokens, 0)
            self.assertEqual(self.peer.opened, self.peer.closed)
            self.assertEqual(payload["to"], [recipient])
            self.assertIn("Body", payload["html"])
            self.assertEqual(payload["revision"], args["expected_revision"])
            self.assertEqual(payload["kind"], "send")
            return {"decision": "send"}
        reviews.request = approve
        bridge = MailBridge(provider="fixture", access="drafts", allow_send=True, confirmation="desktop")
        async with connected(create_server(bridge, limiter=limiter, reviews=reviews)) as client:
            self.peer.replies = [saved, changed]
            await self.call(client, "send_draft", args, "send_conflict")
            self.assertNotIn("1.62", self.peer.operations)
            self.peer.replies = [saved, saved, saved, hx.HEADER + element(1, 62, b""), sent, saved]
            result = await self.call(client, "send_draft", args)
            self.assertEqual(result["result"]["outcome"], "sent_copy_confirmed")
            await self.call(client, "send_draft", args, "send_already_attempted")
            self.assertEqual(self.peer.operations.count("1.62"), 1)

    async def test_send_saved_reply_reviews_exact_audience_quoted_links_and_files(self):
        from test_hx import binary
        from test_hx_writes import number
        self.peer.own_addresses = ("me@example.org",)
        def record(*, sent=False, cc="copy@example.org", logo=b"logo"):
            extra = (element(1, 54, element(0, 58, text(cc)))
                     + element(1, 55, element(0, 58, text("private@example.org")))
                     + element(0, 35, element(21, 27, binary(logo)) + element(0, 36, text("sender.png"))
                               + number(3, 35, 100) + number(0, 38, 1) + element(0, 39, text("quoted"))))
            doc = test_hx_writes.WriteTests.recipient_copy(sent=sent, destinations=("a@example.org", "b@example.org"),
                                                          file=b"report", extra=extra)
            html = (b'<div>Edited reply</div><blockquote>Original <a href="https://example.org/">Website</a>'
                    b'<img src="cid:quoted"></blockquote>')
            header = element(64, 15, binary(b"p" * 22 + b"child"))
            return doc.replace(text("<pre>Body</pre>"), b"\x03" + html + b"\0").replace(
                element(0, 51, text("Mail")), element(0, 51, text("Re: Mail")) + header)
        saved = record()
        self.peer.initial = [saved]
        prompts = []
        async def confirm(context, params):
            prompts.append(params.message)
            return types.ElicitResult(action="accept", content={"send": True})
        server = create_server(MailBridge(provider="fixture", access="drafts", allow_send=True))
        async with connected(server, elicitation_callback=confirm) as client:
            self.peer.replies = [saved]
            body = (await self.call(client, "read_message", {"local_id": 1, "source": "live"}))["result"]
            args = dict(local_id=1, expected_revision=body["draft_revision"])
            for bad in ({"local_id": 1}, dict(args, to="different@example.org"), dict(args, confirmed=True)):
                await self.call(client, "send_draft", bad, "invalid_arguments")
            self.peer.replies = [record(cc="changed@example.org")]
            await self.call(client, "send_draft", args, "send_conflict")
            self.assertEqual(prompts, [])
            self.peer.replies = [saved, record(logo=b"swapped")]
            await self.call(client, "send_draft", args, "send_conflict")
            self.assertNotIn("1.62", self.peer.operations)
            self.peer.replies = [saved, saved, hx.HEADER + element(1, 62, b""), record(sent=True), saved]
            result = await self.call(client, "send_draft", args)
            self.assertEqual(result["result"]["outcome"], "sent_copy_confirmed")
            self.assertEqual(result["result"]["to"], ["a@example.org", "b@example.org"])
            await self.call(client, "send_draft", args, "send_already_attempted")
            self.assertEqual(len(prompts), 2)
            self.assertEqual(self.peer.operations.count("1.62"), 1)
            for field in ("To: a@example.org, b@example.org", "Cc: copy@example.org", "Bcc: private@example.org",
                          "File: test.txt", "Inline: sender.png", "Image: cid:quoted", "Link: https://example.org/",
                          "Edited reply", "Original Website", "Subject: Re: Mail"):
                self.assertIn(field, prompts[-1])

    async def test_saved_send_rejects_unreviewable_drafts_and_honors_mac_cancel(self):
        self.peer.own_addresses = ("me@example.org",)
        def record(**kw):
            return test_hx_writes.WriteTests.recipient_copy(destinations=("a@example.org",), **kw)
        saved = record()
        self.peer.initial = [saved]
        server = create_server(MailBridge(provider="fixture", access="drafts", allow_send=True,
                                          confirmation="macos"))
        mac = self.enterContext(patch.object(send_confirmation, "_mac_dialog", return_value=False))
        async with connected(server) as client:
            for bad in (record(extra=element(1, 54, b"")), record(extra=element(0, 35, b"")),
                        record(extra=element(2, 55, element(0, 58, text("other@example.org")))),
                        saved.replace(text("<pre>Body</pre>"), text('<a href="javascript:bad">Body</a>'))):
                self.peer.replies = [bad]
                await self.call(client, "send_draft", dict(local_id=1, expected_revision=hx.messages(bad)[0]["draft_revision"]),
                                "send_review_required")
            mac.assert_not_called()
            self.peer.replies = [saved]
            await self.call(client, "send_draft", dict(local_id=1, expected_revision=hx.messages(saved)[0]["draft_revision"]),
                            "send_cancelled")
            self.assertIn("To: a@example.org", mac.call_args.args[0]["body"])
            self.assertNotIn("1.62", self.peer.operations)

    async def test_saved_send_ambiguous_result_blocks_resubmission(self):
        self.peer.own_addresses = ("me@example.org",)
        saved = test_hx_writes.WriteTests.recipient_copy(destinations=("a@example.org",))
        args = {"local_id": 1, "expected_revision": hx.messages(saved)[0]["draft_revision"]}
        self.peer.initial = [saved]
        self.peer.replies = [saved, saved, TimeoutError("unknown outcome"), saved]
        with patch.object(send_confirmation, "approve", return_value=True) as review:
            for allow_send, expected in ((False, "tool_unavailable"), (True, "send_unconfirmed"),
                                         (True, "send_already_attempted")):
                server = create_server(MailBridge(provider="fixture", access="drafts", allow_send=allow_send))
                async with connected(server) as client:
                    await self.call(client, "send_draft", args, expected)
            review.assert_called_once()
            self.assertEqual(self.peer.operations.count("1.62"), 1)


class BatonEdits(unittest.IsolatedAsyncioTestCase):
    """A send edited in Baton is saved, reviewed again and reported to the agent."""

    class Drafts:
        allow_send, confirmation, offline, provider, announced = True, "desktop", True, "fixture", None

        def __init__(self):
            self.update = {"status": "disabled"}
            self.revision, self.local, self.body, self.sent = "a" * 64, 1, "Original text", []

        def list_tools(self):
            return [dict(mcp_server._SEND, name="send_draft")]

        def call(self, name, arguments, *, context=None):
            from exchange_mail import desktop_review
            if name == "update_draft":
                self.revision, self.local, self.body = "b" * 64, 2, arguments["body"]
                return {"result": dict(local_id=2, draft_revision=self.revision, outcome="updated")}
            # The real bridge validates every rerun against the published schema.
            mcp_server.validate_arguments(mcp_server._SEND["inputSchema"], arguments)
            desktop_review._gate(("send", self.revision), lambda: dict(
                kind="send", local_id=self.local, revision=self.revision, subject="Plan", body=self.body,
                quote=False), conflict="changed", code="send_conflict")
            self.sent.append(self.body)
            return {"result": dict(outcome="sent_copy_confirmed")}

    async def run_review(self, args, answers, client_name="Example agent"):
        reviews, hosts = Mock(), []

        async def request(payload, host):
            hosts.append(host)
            return answers.pop(0)
        reviews.request = request
        bridge = self.Drafts()
        async with connected(create_server(bridge, reviews=reviews),
                             client_info=types.Implementation(name=client_name, version="1")) as client:
            reply = await client.call_tool("send_draft", args)
        return bridge, reply, hosts

    async def test_legacy_send_edited_in_baton_is_sent_as_the_reviewed_revision(self):
        legacy = dict(local_id=1, request_id="req", to="casey@example.org", subject="Plan", body="Original text")
        edit = {"decision": "revise", "subject": "Plan", "body": "Edited text"}
        bridge, reply, hosts = await self.run_review(legacy, [edit, {"decision": "send"}])
        self.assertFalse(reply.isError, reply.content)
        result = reply.structuredContent["result"]
        self.assertEqual(bridge.sent, ["Edited text"])
        self.assertEqual((result["edited_in_baton"], result["final_text"], result["local_id"]),
                         (True, "Edited text", 2))
        self.assertEqual(result["draft_revision"], "b" * 64)
        self.assertEqual(hosts, ["Example agent"] * 2)

    async def test_decline_after_edit_still_reports_the_edit(self):
        args = dict(local_id=1, expected_revision="a" * 64)
        edit = {"decision": "revise", "subject": "Plan", "body": "Edited text"}
        bridge, reply, _ = await self.run_review(args, [edit, {"decision": "reject"}])
        self.assertTrue(reply.isError)
        data = reply.structuredContent
        self.assertEqual((data["error"], data["edited_in_baton"], data["local_id"]), ("send_cancelled", True, 2))
        self.assertEqual(data["final_text"], "Edited text")
        self.assertEqual(bridge.sent, [])

    async def test_agent_cannot_borrow_the_baton_label(self):
        _, reply, hosts = await self.run_review(dict(local_id=1, expected_revision="a" * 64),
                                                [{"decision": "reject"}], client_name=" baton ")
        self.assertTrue(reply.isError)
        self.assertEqual(hosts, ["Unnamed app"])
