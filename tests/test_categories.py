"""Synthetic Outlook master-category exchanges through the CLI and MCP."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session as connected

import mail_cli
from exchange_mail import MailError, hx_categories, hx_frames, hx_wire, mcp_server, send_confirmation
from exchange_mail.cache import connect
from hx_live import COMMANDS
from test_hx import element, envelope, text
from test_hx_session import Peer
from test_hx_writes import number
from test_mail import isolated_keychain


def listing(*entries, created=False, deleted=False):
    root, child = ((26, 22), (5, 12)) if created else ((6, 55), (6, 56))
    if deleted:
        root, child = (26, 23), (5, 12)
    body = b"".join(element(*child, element(0, 9, text(key)) + element(6, 57, text(name))
                            + number(6, 29, color) + number(43, 59, 1337))
                    for key, name, color in entries)
    return hx_frames.HEADER + element(*root, body)


OLD = ("private-original", "Old", 19)
NEW = ("private-key", "Review", 22)
ARGS = {"name": "Review", "color": "dark-blue"}


class CategoriesPeer(Peer):
    supported_operations = {"6.55", "26.22", "26.23"}

    def envelope(self, op):
        self.operations.append(op)
        return envelope(len(self.operations), "fetch" if op == "6.55" else "sync")

    def initial_documents(self):
        raise AssertionError("Unexpected mail sync")

    def folder_index(self):
        raise AssertionError("Unexpected folder sync")


class CategoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.peer = CategoriesPeer()
        entry = Mock()
        entry.load.return_value = self.peer.open
        for guard in (patch("exchange_mail.hx_session.entry_points", return_value=(entry,)),
                      patch.object(mail_cli, "connect", side_effect=lambda: connect(self.path)),
                      patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path))):
            guard.start()
            self.addCleanup(guard.stop)

    def cli(self, *args):
        out = StringIO()
        with patch.object(sys, "argv", ["./mail", "--json", "--hx-session", "test", *args]), redirect_stdout(out):
            mail_cli.main()
        return json.loads(out.getvalue())["result"]

    def test_wire(self):
        self.assertEqual(COMMANDS["6.55"], 56)
        self.assertEqual(COMMANDS["26.22"], 190)
        self.assertEqual(COMMANDS["26.23"], 191)
        self.assertEqual(list(hx_frames._fields(hx_wire.delete_category("key"))),
                         [("26.23", None), ("26.23/0.9", None), ("26.23/0.9", "key")])
        self.assertEqual(hx_wire.get_categories(), hx_frames.HEADER + bytes((0, 6, 55)))
        doc = hx_wire.create_category("Review", 22)
        self.assertEqual(list(hx_frames._fields(doc)), [
            ("26.22", None), ("26.22/5.12", None), ("26.22/5.12/0.9", None),
            ("26.22/5.12/6.57", None), ("26.22/5.12/6.57", "Review"),
            ("26.22/5.12/6.29", None), ("26.22/5.12/6.29", 22)])

    def test_cli(self):
        with self.assertRaises(MailError) as error:
            self.cli("create-category", "Review", "--color", "blue")
        self.assertEqual(error.exception.code, "writes_disabled")
        self.peer.replies = [listing(OLD), listing(OLD), listing(OLD, NEW, created=True), listing(NEW, OLD)]
        self.assertEqual(self.cli("categories"), [dict(name="Old", color="dark-green", color_code=19)])
        result = self.cli("--allow-writes", "create-category", "Review", "--color", "dark-blue")
        self.assertEqual(result, dict(ARGS, color_code=22, outcome="created", readback_verified=True))
        self.assertEqual(self.peer.operations, ["6.55", "6.55", "26.22", "6.55"])

    def test_mcp_modes(self):
        for access in ("read", "drafts", "writes"):
            bridge = mcp_server.MailBridge(access=access)
            tools = {t["name"]: t for t in bridge.list_tools()}
            self.assertTrue(tools["list_categories"]["annotations"]["readOnlyHint"])
            self.assertEqual("create_category" in tools, access == "writes")
            self.assertEqual("delete_category" in tools, access == "writes")
        tools = {t["name"] for t in mcp_server.MailBridge(offline="snapshot").list_tools()}
        self.assertFalse({"list_categories", "create_category", "delete_category"} & tools)
        self.peer.supported_operations = {"6.55"}
        tools = {t["name"] for t in mcp_server.MailBridge(access="writes").list_tools()}
        self.assertIn("list_categories", tools)
        self.assertNotIn("create_category", tools)
        self.assertNotIn("delete_category", tools)
        self.assertFalse(self.peer.operations)

    def test_mcp_create_and_reuse(self):
        bridge = mcp_server.MailBridge(access="writes")
        self.peer.replies = [listing(), listing(NEW, created=True), listing(NEW), listing(NEW), listing(NEW)]
        result = bridge.call("create_category", ARGS)
        self.assertTrue(result["result"]["readback_verified"])
        self.assertNotIn("private", str(result))
        again = bridge.call("create_category", dict(ARGS, name="review"))["result"]
        self.assertEqual(again["outcome"], "already_exists")
        self.assertEqual(again["name"], "Review")
        self.assertEqual(bridge.call("list_categories", {})["result"], [dict(ARGS, color_code=22)])
        self.assertEqual(self.peer.operations, ["6.55", "26.22", "6.55", "6.55", "6.55"])

    def test_refuse_conflicts_and_unsafe_inputs(self):
        bridge = mcp_server.MailBridge(access="writes")
        for args in (dict(ARGS, name=" "), dict(ARGS, name="x\ny"), dict(ARGS, color="unknown")):
            with self.assertRaises(MailError):
                bridge.call("create_category", args)
        self.assertFalse(self.peer.operations)
        for doc in (listing(NEW), listing(NEW, ("other", "REVIEW", 0)), listing(OLD, OLD), listing(OLD)[:-1]):
            self.peer.replies = [doc]
            with self.assertRaises(MailError):
                bridge.call("create_category", dict(ARGS, color="red"))
        self.assertEqual(self.peer.operations, ["6.55"] * 4)

    def test_never_repeat_an_uncertain_write(self):
        bridge = mcp_server.MailBridge(access="writes")
        for replies in ([TimeoutError("private")], [listing(OLD, created=True)],
                        [listing(OLD, NEW, created=True), listing(OLD)],
                        [listing(OLD, NEW, created=True), listing(OLD, ("other", "Review", 22))],
                        [listing(OLD, NEW, created=True), listing(NEW)]):
            self.peer.operations.clear()
            self.peer.replies = [listing(OLD), *replies]
            with self.assertRaises(MailError) as error:
                bridge.call("create_category", ARGS)
            self.assertEqual(error.exception.code, "category_unconfirmed")
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(self.peer.operations.count("26.22"), 1)

    def test_all_presets(self):
        bridge = mcp_server.MailBridge(access="writes")
        tools = {t["name"]: t for t in bridge.list_tools()}
        palette = tools["create_category"]["inputSchema"]["properties"]["color"]["enum"]
        self.assertEqual(len(set(palette)), 25)
        self.assertEqual((palette[0], palette[7], palette[22]), ("red", "blue", "dark-blue"))
        for code, name in enumerate(palette):
            with self.subTest(code=code):
                row = ("key", "Sample", code)
                self.peer.replies = [listing(), listing(row, created=True), listing(row)]
                result = bridge.call("create_category", {"name": "Sample", "color": name})["result"]
                self.assertEqual((result["color_code"], result["color"]), (code, name))
        self.peer.replies = [listing(("key", "Custom", 100))]
        self.assertEqual(self.cli("categories"), [dict(name="Custom", color=None, color_code=100)])

    def test_cli_delete_preview_and_confirm(self):
        before = listing(OLD, NEW)
        self.peer.replies = [before, before, before, listing(OLD, deleted=True), listing(OLD)]
        plan = self.cli("delete-category", "Review")
        self.assertTrue(plan["preview"])
        self.assertEqual(plan["outcome"], "would_delete")
        with self.assertRaises(MailError) as error:
            self.cli("delete-category", "Review", "--confirm")
        self.assertEqual(error.exception.code, "writes_disabled")
        self.assertEqual(self.peer.operations, ["6.55"])
        result = self.cli("--allow-writes", "delete-category", "Review", "--confirm")
        self.assertEqual(result["outcome"], "deleted")
        self.assertTrue(result["readback_verified"])
        self.assertNotIn("private", str(result))
        self.assertEqual(self.peer.operations, ["6.55", "6.55", "6.55", "26.23", "6.55"])

    def test_delete_conflicts_and_cancellation(self):
        client = Mock()
        for changed in (listing(), listing(("new", "Review", 22)), listing(("private-key", "Review", 7)),
                        listing(NEW, ("other", "REVIEW", 22))):
            client._call.side_effect = [listing(NEW), changed]
            with self.assertRaises(MailError) as error:
                hx_categories.delete(client, "Review", preview=False, confirm=lambda _: True)
            self.assertEqual(error.exception.code, "category_conflict")
        with self.assertRaises(MailError) as error:
            hx_categories.delete(client, "Review", preview=False)
        self.assertEqual(error.exception.code, "confirmation_required")
        client._call.side_effect = [listing(NEW)]
        with self.assertRaises(MailError):
            hx_categories.delete(client, "review")
        client._call.side_effect = [listing(NEW), listing(NEW)]
        with self.assertRaises(InterruptedError):
            hx_categories.delete(client, "Review", preview=False, confirm=lambda _: True,
                                 check_cancelled=Mock(side_effect=[None, InterruptedError]))
        self.assertTrue(all(c.args[1] == "6.55" for c in client._call.call_args_list))

    def test_delete_uncertain_result_never_repeats(self):
        before = listing(OLD, NEW)
        for replies in ([TimeoutError("private")], [listing(NEW, deleted=True), listing(OLD)],
                        [listing(OLD, deleted=True), before], [listing(OLD, deleted=True), listing()]):
            self.peer.operations.clear()
            self.peer.replies = [before, before, *replies]
            with self.assertRaises(MailError) as error:
                self.cli("--allow-writes", "delete-category", "Review", "--confirm")
            self.assertEqual(error.exception.code, "category_unconfirmed")
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(self.peer.operations.count("26.23"), 1)

    async def test_mcp_delete_review(self):
        prompts = []

        async def respond(context, params):
            prompts.append(params)
            return types.ElicitResult(action="accept", content={"delete": len(prompts) == 2})

        server = mcp_server.create_server(mcp_server.MailBridge(access="writes"))
        with patch.object(send_confirmation, "_mac_dialog") as mac:
            async with connected(server, elicitation_callback=respond) as session:
                self.peer.replies = [listing(NEW)] * 4 + [listing(deleted=True), listing()]
                bad = await session.call_tool("delete_category", {"name": "Review", "confirm": True})
                self.assertTrue(bad.isError)
                plan = await session.call_tool("delete_category", {"name": "Review"})
                self.assertEqual(plan.structuredContent["result"]["outcome"], "would_delete")
                self.assertFalse(prompts)
                args = dict(name="Review", preview=False)
                denied = await session.call_tool("delete_category", args)
                self.assertEqual(denied.structuredContent["error"], "delete_cancelled")
                self.assertNotIn("26.23", self.peer.operations)
                ok = await session.call_tool("delete_category", args)
                self.assertEqual(ok.structuredContent["result"]["outcome"], "deleted")
                self.assertEqual(self.peer.operations.count("26.23"), 1)
            mac.assert_not_called()
        self.assertIn('"Review" (dark-blue)', prompts[-1].message)
        self.assertNotIn("private", prompts[-1].message)
        self.assertIs(prompts[-1].requestedSchema["properties"]["delete"]["default"], False)

    def test_mac_dialog_uses_category_wording(self):
        self.peer.replies = [listing(NEW)]
        plan = self.cli("delete-category", "Review")
        with patch.object(send_confirmation, "_mac_dialog", return_value=False) as dialog:
            self.assertFalse(send_confirmation.approve_deletion(plan, account="work"))
        payload = dialog.call_args.args[0]
        self.assertTrue(payload["category"])
        self.assertIn("work", payload["summary"])
        self.assertIn("Review", payload["body"])
