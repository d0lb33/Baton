"""Exercise account routing without real logins, Apple events, network or host settings."""
import asyncio
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp.shared.memory import create_connected_server_and_client_session as connected

import mail_cli
from exchange_mail import MailError, auth, managed, mcp_server, profiles, updates
from exchange_mail.cache import connect, hx_account
from exchange_mail.mcp_server import AccountBridge, create_server
from test_hx import element
from test_hx_client import ack, details
from test_hx_session import Peer
import test_hx_writes
from test_mail import isolated_keychain


class MultiAccount(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.peers = {}
        entry = Mock()
        entry.load.return_value = lambda: self.peers[profiles.active].open()
        self.bridge = AccountBridge(download_dir=self.root / "downloads")
        self.open_terminal = Mock(return_value=Mock(returncode=0))
        for guard in (patch.multiple(auth, STATE=self.root, SESSION=self.root / "session.json"),
                      patch.object(mcp_server, "connect", side_effect=lambda: connect(self.root)),
                      patch("exchange_mail.hx_session.entry_points", return_value=(entry,)),
                      patch("exchange_mail.managed.subprocess.run", self.open_terminal),
                      patch("requests.post", side_effect=AssertionError("unexpected network"))):
            guard.start()
            self.addCleanup(guard.stop)

    def save(self, label, username=None):
        peer = self.peers[label] = Peer()
        peer.account = label + "-private-microsoft-id"
        with profiles.select(label):
            record = dict(home_account_id=peer.account, username=username or label + "@example.org")
            auth._save(dict(account=peer.account, cache=json.dumps({"Account": {"id": record}})))
        return hx_account(peer.account)

    def cli(self, *args, text):
        stdin = StringIO(text)
        stdin.isatty = lambda: True
        with patch.object(sys, "argv", ["exchange-mail", *args]), patch.object(sys, "stdin", stdin), \
                redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            mail_cli.main()

    def accounts(self):
        return self.bridge.call("list_accounts", {})["result"]["accounts"]

    def test_account_list_discloses_only_available_signatures(self):
        from exchange_mail import signatures
        self.save("default")
        identity = self.save("work")
        managed.share("work", identity, [], "drafts", True, False)
        with profiles.select("work"):
            signatures.change(identity, "reply", {"markdown": "Private footer"})
        rows = self.accounts()
        self.assertEqual([r["signatures"] for r in rows], [[], ["reply"]])
        self.assertNotIn("Private footer", str(rows))

    async def test_bootstrap_same_connection_and_parallel_profile_selection(self):
        async with connected(create_server(self.bridge)) as client:
            listed = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertIn("add_account", listed)
            self.assertIn("account", listed["send_draft"].inputSchema["required"])
            self.assertFalse(self.accounts())
            with patch.object(sys, "platform", "darwin"):
                result = await client.call_tool("add_account", {"account": "SchoolMail", "aliases": ["School"]})
            self.assertEqual(result.structuredContent["result"]["status"], "awaiting_user")
            self.assertFalse(self.accounts())
            self.open_terminal.assert_called_once()
            self.save("default")
            identity = self.save("schoolmail")
            self.save("private")
            self.assertEqual([a["account"] for a in self.accounts()], ["default"])
            managed.share("schoolmail", identity, ["school"], "drafts", True, False)
            rows = (await client.call_tool("list_accounts", {})).structuredContent["result"]["accounts"]
            self.assertEqual([a["account"] for a in rows], ["default", "schoolmail"])
            self.assertEqual(rows[1]["address"], "schoolmail@example.org")
            self.assertNotIn("private-microsoft-id", str(rows))
            self.assertNotIn(identity, str(rows))
            self.assertNotIn(b"school", managed._file().read_bytes())
            replies = await asyncio.gather(*(client.call_tool("mail_status", {"account": x}) for x in
                                             ["SCHOOL", "default", "schoolmail@example.org"]))
            for expected, response in zip(("schoolmail", "default", "schoolmail"), replies):
                self.assertFalse(response.isError, response.content)
                self.assertEqual(response.structuredContent["account"], expected)
                self.assertEqual(response.structuredContent["result"]["account"], expected)
            self.assertEqual(profiles.active, "default")
            self.assertFalse(self.peers["private"].opened)
            managed.disconnect("schoolmail")
            reply = await client.call_tool("mail_status", {"account": "school"})
            self.assertEqual(reply.structuredContent["error"], "unknown_account")
            self.assertIn("schoolmail", profiles.inventory())

    async def test_local_upgrade_mid_session_once_without_public_requests(self):
        marker = self.root / "local-update-source"
        formula = self.root / "source tap" / "exchange-mail.rb"
        formula.parent.mkdir()
        marker.write_text(formula.as_uri())
        def publish(version):
            formula.write_text(f'  version "{version}"\n  desc "private local text"\n')
        publish("0.4.0")
        with patch.object(updates, "local_source", return_value=marker), \
                patch.object(updates, "__version__", "0.4.0"), \
                patch.object(updates, "_fetch") as fetch, \
                patch.dict(updates.os.environ, {"EXCHANGE_MAIL_UPDATE_CHECK": "1"}):
            async with connected(create_server(self.bridge)) as client:
                async def check():
                    return (await client.call_tool("list_accounts", {})).structuredContent
                self.assertEqual((await check())["result"]["update"]["status"], "current")
                publish("0.4.1")
                result = await check()
                notice = result["update_notice"]
                self.assertEqual(notice["latest"], "0.4.1")
                self.assertIn("brew upgrade", notice["command"])
                self.assertNotIn("private local text", str(notice))
                self.assertNotIn("update_notice", await check())
                publish("0.4.2-rc1")
                self.assertEqual((await check())["result"]["update"]["status"], "unavailable")
                publish("0.4.2")
                self.assertEqual((await check())["update_notice"]["latest"], "0.4.2")
                with patch.dict(updates.os.environ, {"EXCHANGE_MAIL_UPDATE_CHECK": "0"}):
                    self.assertEqual((await check())["result"]["update"]["status"], "disabled")
            fetch.assert_not_called()

    async def test_desktop_settings_and_revocation_during_review(self):
        from exchange_mail import hx
        identity = self.save("school")
        managed.share("school", identity, [], "drafts", True, False)
        peer = self.peers["school"]
        saved = test_hx_writes.WriteTests.recipient_copy(destinations=("person@example.org",))
        peer.initial = [saved]
        peer.replies = [saved]
        bridge = AccountBridge(confirmation="desktop")
        reviews = Mock()
        async def revoke(payload, host):
            self.assertEqual(payload["account"], "school")
            self.assertEqual(payload["sender"], "school@example.org")
            self.assertEqual(profiles.active, profiles.DEFAULT)
            managed.share("school", identity, [], "read", False, False)
            return {"decision": "send"}
        reviews.request = revoke
        async with connected(create_server(bridge, reviews=reviews)) as client:
            request = await client.call_tool("manage_permissions", {"account": "school"})
            self.assertEqual(request.structuredContent["result"]["status"], "awaiting_user")
            self.assertNotIn("desktop_page", request.structuredContent)
            reviews.settings.assert_called_once_with("access", "school")
            self.open_terminal.assert_not_called()
            reply = await client.call_tool("send_draft", dict(account="school", local_id=1,
                                           expected_revision=hx.messages(saved)[0]["draft_revision"]))
            self.assertTrue(reply.isError, reply.content)
            self.assertEqual(self.accounts()[0]["access"], "read")
            self.assertNotIn("1.62", peer.operations)

    async def test_sender_and_draft_cannot_cross_accounts(self):
        self.save("default")
        managed.share("schoolmail", self.save("schoolmail"), ["school"], "drafts", True, False)
        recipient = "dave@example.org"
        copy = test_hx_writes.WriteTests.recipient_copy(destinations=(recipient,))
        blank = details(b"new", b"drafts", 2, subject="", body="")
        blank = blank[:-3] + element(2, 55, b"") + test_hx_writes.number(2, 58, 1) + blank[-3:]
        peer = self.peers["schoolmail"]
        peer.replies = [ack(), blank, ack(), copy]
        async with connected(create_server(self.bridge)) as client:
            args = dict(request_id="schoolmail-dave", subject="Mail", body="Body", to=[recipient])
            for wrong in ({}, {"account": "school"}, {"account": "missing"}):
                rejected = await client.call_tool("create_draft", {**args, **wrong})
                self.assertTrue(rejected.isError)
            self.assertFalse(peer.operations)
            created = await client.call_tool("create_draft", dict(args, account="schoolmail"))
            self.assertFalse(created.isError, created.content)
            args.update(local_id=created.structuredContent["result"]["local_id"], to=recipient)
            peer.initial = peer.replies = [copy]
            with patch("exchange_mail.send_confirmation.approve", return_value=False) as review:
                wrong = await client.call_tool("send_draft", dict(args, account="default"))
                self.assertTrue(wrong.isError)
                review.assert_not_called()
                correct = await client.call_tool("send_draft", dict(args, account="schoolmail"))
                self.assertEqual(correct.structuredContent["error"], "send_cancelled")
                self.assertEqual(review.call_args.kwargs["sender"], "schoolmail@example.org")
                self.assertNotIn("1.62", peer.operations)
                self.assertNotIn("1.62", self.peers["default"].operations)

    def test_pinned_default_stays_separate_and_original_identity_is_checked(self):
        self.save("default")
        self.assertEqual(self.accounts()[0]["status"], "connected")
        self.save("schoolmail")
        self.assertNotIn("list_accounts", [t["name"] for t in mcp_server.MailBridge().list_tools()])
        auth._save({"account": "other"})
        self.assertEqual(self.accounts()[0]["status"], "account_changed")
        with self.assertRaises(MailError):
            self.bridge.call("mail_status", {"account": "default"})
        managed.disconnect("default")
        self.assertFalse(self.accounts())

    def test_per_profile_access_across_apps_and_stale_identity(self):
        identity = self.save("schoolmail")
        managed.share("schoolmail", identity, ["college"], "read", False, False)
        result = self.bridge.call("mail_status", {"account": "schoolmail"})["result"]
        self.assertEqual(result["access"], "read")
        self.assertFalse(result["downloads_enabled"])
        for tool in ("send_draft", "create_draft", "download_attachments", "move_message"):
            self.assertNotIn(tool, result["tools"])
            with self.assertRaises(MailError):
                self.bridge.call(tool, {"account": "schoolmail"})
        managed.share("schoolmail", identity, ["campus"], "writes", True, True)
        second_app = AccountBridge()
        result = second_app.call("mail_status", {"account": "campus"})["result"]
        self.assertIn("create_draft", result["tools"])
        for tool in ("move_message", "send_draft", "download_attachments"):
            self.assertIn(tool, result["tools"])
        for args in ({}, {"account": "unknown"}, {"account": "college"}, {"account": ""}):
            with self.assertRaises(MailError):
                self.bridge.call("mail_status", args)
        with profiles.select("schoolmail"):
            auth._save(dict(account="somebody-else"))
        self.assertEqual(self.accounts()[0]["status"], "account_changed")
        with self.assertRaises(MailError):
            self.bridge.call("mail_status", {"account": "schoolmail"})
        self.assertFalse(self.peers["schoolmail"].operations)

    def test_conflicting_alias_and_ambiguous_email(self):
        managed.share("schoolmail", self.save("schoolmail"), ["campus"], "read", False, False)
        other = self.save("work", "schoolmail@example.org")
        for name in ("SchoolMail", "Campus", "default"):
            with self.assertRaises(MailError):
                managed.share("work", other, [name], "read", False, False)
        managed.share("work", other, [], "read", False, False)
        with self.assertRaises(MailError) as caught:
            self.bridge.call("mail_status", {"account": "schoolmail@example.org"})
        self.assertEqual(caught.exception.code, "ambiguous_account")

    def test_reject_unsafe_or_unexpected_setup_fields(self):
        for args in ({"account": "../schoolmail"}, {"account": "schoolmail", "token": "secret"},
                     {"account": "schoolmail", "aliases": ["$(bad)"]}, {"account": "schoolmail", "send": True}):
            with self.assertRaises(MailError):
                self.bridge.call("add_account", args)
        self.open_terminal.assert_not_called()
        with patch.object(sys, "platform", "darwin"):
            self.open_terminal.side_effect = OSError()
            result = self.bridge.call("add_account", {"account": "SchoolMail"})["result"]
        self.assertEqual(result["terminal_command"], "baton --account schoolmail manage connect")
        self.assertEqual(result["status"], "manual_setup")

    def test_local_review_required_for_connect_edit_and_disconnect(self):
        self.save("schoolmail")
        command = ("--account", "schoolmail", "manage")
        self.cli(*command, "connect", text="school\n4\ny\nn\n")
        self.assertEqual(self.accounts(), [])
        self.cli(*command, "connect", "--aliases", "School,Campus", text="\n5\nn\ny\n")
        row, = self.accounts()
        self.assertEqual(row["aliases"], ["school", "campus"])
        self.assertTrue(row["send"])
        self.assertEqual(row["access"], "drafts")
        with patch.object(sys, "platform", "darwin"):
            self.bridge.call("manage_account", {"account": "school", "action": "disconnect"})
        self.assertEqual(self.accounts(), [row])
        self.cli(*command, "edit", text="college\n1\nn\ny\n")
        self.assertFalse(self.accounts()[0]["send"])
        self.cli(*command, "disconnect", text="y\n")
        self.assertEqual(self.accounts(), [])
        self.assertEqual(profiles.inventory(), ["schoolmail"])

    def test_interactive_signup_and_reauthentication_check_the_identity(self):
        def login(client_id, *, device):
            self.assertTrue(device)
            self.assertEqual(client_id, mail_cli.OUTLOOK_CLIENT_ID)
            auth._save({"account": "schoolmail-id"})
        with patch.object(auth, "login", side_effect=login):
            self.cli("--account", "schoolmail", "manage", "connect", text="yes\n\nSchool\n5\nn\nyes\n")
        row, = self.accounts()
        self.assertEqual((row["account"], row["aliases"], row["send"]), ("schoolmail", ["school"], True))
        with patch.object(auth, "login", side_effect=lambda *a, **kw: auth._save({"account": "another"})):
            with self.assertRaises(MailError) as error:
                self.cli("--account", "schoolmail", "manage", "reauthenticate", text="y\n")
        self.assertEqual(error.exception.code, "account_changed")
        self.assertEqual(self.accounts()[0]["status"], "account_changed")

    def test_cancelled_first_connect_does_not_share_default(self):
        with patch.object(auth, "login", side_effect=lambda *a, **kw: self.save("default")):
            self.cli("manage", "connect", text="y\n\n\n\n\nn\n")
        self.assertEqual(self.accounts(), [])
        self.assertTrue(auth.SESSION.is_file())

    async def test_permissions_on_same_connection_per_mailbox_and_no_agent_approval(self):
        self.save("default")
        managed.share("work", self.save("work"), ["office"], "read", False, False)
        async with connected(create_server(self.bridge)) as client:
            tool = next(t for t in (await client.list_tools()).tools if t.name == "manage_permissions")
            self.assertFalse(tool.annotations.readOnlyHint)
            self.assertEqual(tool.inputSchema["required"], [])
            for bad in ({"send": True}, {"access": "writes"}, {"account": "missing"}, {"confirm": True}):
                self.assertTrue((await client.call_tool("manage_permissions", bad)).isError)
            self.open_terminal.assert_not_called()
            with patch.object(sys, "platform", "darwin"):
                result = await client.call_tool("manage_permissions", {"account": "Office"})
            self.assertEqual(result.structuredContent["result"]["status"], "awaiting_user")
            self.assertTrue(self.open_terminal.call_args.args[0][-1].endswith(" permissions work"))
            self.assertTrue(all(r["access"] == "read" and not r["send"] for r in self.accounts()))
            self.cli("permissions", "office", text="5\ny\ny\n")
            result = (await client.call_tool("list_accounts", {})).structuredContent["result"]
            self.assertEqual(result["permission_scope"], "mailbox")
            self.assertNotIn("maximum_access", result)
            default, work = result["accounts"]
            self.assertEqual((default["access"], default["send"], default["downloads"]), ("read", False, False))
            self.assertEqual((work["access"], work["send"], work["downloads"]), ("drafts", True, True))
            self.assertEqual(work["aliases"], ["office"])
            status = (await client.call_tool("mail_status", {"account": "work"})).structuredContent["result"]
            self.assertIn("send_draft", status["tools"])
            self.assertNotIn("move_message", status["tools"])
            self.cli("permissions", text="2\n1\nn\ny\n")
            for name in ("send_draft", "create_draft", "download_attachments"):
                reply = await client.call_tool(name, {"account": "work"})
                self.assertEqual(reply.structuredContent["error"], "tool_unavailable")
            self.assertFalse(self.peers["work"].operations)

    def test_permissions_require_local_approval_and_preserve_session(self):
        self.save("default")
        original = auth.SESSION.read_bytes()
        for text in ("", "\n", "1\n4\ny\n", "1\n4\ny\n\n", "1\n4\ny\nn\n"):
            self.cli("permissions", text=text)
            self.assertFalse(managed._file().exists())
        self.cli("permissions", "default", text="2\nn\ny\n")
        self.assertEqual(self.accounts()[0]["access"], "drafts")
        self.assertEqual(auth.SESSION.read_bytes(), original)
        for options in (["--json"], ["--hx"], ["--offline"]):
            with self.assertRaises(MailError):
                self.cli(*options, "permissions", text="1\n4\ny\ny\n")
        with patch("sys.argv", ["exchange-mail", "permissions"]), patch("sys.stdin", StringIO("1\n4\ny\ny\n")):
            with self.assertRaises(MailError):
                mail_cli.main()
        self.assertEqual(self.accounts()[0]["access"], "drafts")

    def test_permissions_fallback_and_disconnected_profile(self):
        self.save("work")
        with patch.object(sys, "platform", "darwin"):
            self.open_terminal.side_effect = OSError()
            result = self.bridge.call("manage_permissions", {})["result"]
        self.assertEqual(result["terminal_command"], "baton permissions")
        self.cli("permissions", text="1\n4\ny\ny\n")
        self.assertFalse(self.accounts())
        self.assertNotIn("manage_permissions", [t["name"] for t in mcp_server.MailBridge().list_tools()])

    def test_permissions_recheck_after_concurrent_change(self):
        identity = self.save("work")
        managed.share("work", identity, [], "read", False, False)
        def change():
            managed.disconnect("work")
            return "y"
        with patch("builtins.input", side_effect=lambda: next(answers)):
            def prompts():
                yield "4"
                yield "y"
                yield change()
            answers = prompts()
            with self.assertRaises(MailError) as error:
                self.cli("permissions", "work", text="")
        self.assertEqual(error.exception.code, "account_conflict")
        self.assertFalse(self.accounts())

    async def test_signature_management_access_and_assignment(self):
        self.save("default")
        identity = self.save("work")
        managed.share("work", identity, ["business"], "drafts", False, False)
        async with connected(create_server(self.bridge)) as client:
            for name in ("get_signatures", "set_signature", "clear_signature"):
                rule = next(t for t in (await client.list_tools()).tools if t.name == name)
                self.assertIn("user-verified", rule.description)
            args = dict(account="work", target="new", markdown="**Sam Example**", logo_png=PNG, logo_alt="Co")
            for bad in (dict(account="business"), dict(account="default"), dict(logo_png="invalid"),
                        dict(logo_url="https://example.org/x"), dict(logo_file="/tmp/file")):
                self.assertTrue((await client.call_tool("set_signature", dict(args, **bad))).isError)
            made = await client.call_tool("set_signature", args)
            self.assertFalse(made.isError, made.content)
            self.assertNotIn(PNG, str(made.content))
            copied = await client.call_tool("set_signature", dict(account="work", target="reply",
                                                                  copy_from="new", markdown="Sam"))
            self.assertTrue(copied.structuredContent["result"]["reply"]["embedded_logo"])
            current = await client.call_tool("get_signatures", {"account": "work"})
            self.assertEqual(current.structuredContent["result"]["reply"]["markdown"], "Sam")
            cleared = await client.call_tool("clear_signature", {"account": "work", "target": "reply"})
            self.assertEqual(list(cleared.structuredContent["result"]), ["new"])
            self.assertFalse(self.peers["work"].opened)


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
