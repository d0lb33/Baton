"""Recoverable moves with a synthetic mailbox, isolated references and simulated approvals."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session as connected

import mail_cli
from exchange_mail import MailError, auth, hx, hx_frames, mcp_server, send_confirmation
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from hx_live_provider.hx_live.directory import References
from test_folder_actions import TRASHED, tree, view
from test_hx import element
from test_hx_client import details
from test_hx_session import Peer


TRASH = b"trash-key"
TRASH_ID = hx._folder_id(TRASH)
INBOX = b"inbox-key"
BIN = view(TRASH, "Papierkorb", role=4)
ROOT = tree(BIN, view(INBOX, "Inbox", role=1))
MOVED = hx.HEADER + element(4, 45, b"")
A = details(b"item-a", subject="First")
B = details(b"item-b", subject="Second")
AT = details(b"item-a", TRASH, 4, subject="First")
BT = details(b"item-b", TRASH, 4, subject="Second")


def folders(first=None, second=None, count=0):
    return tree(BIN, view(b"folder-a", "Reports", first, count=count),
                view(b"folder-b", "Taxes", second), view(b"nested-c", "Q1", b"folder-a", count=3))


class DeleteTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        guard = patch.object(auth, "STATE", root)
        guard.start()
        self.addCleanup(guard.stop)
        db = connect(root)
        self.addCleanup(db.close)
        self.exchange = Mock()
        self.client = HxClient(db, Peer.account, self.exchange, Peer.options,
                               operations={"4.30", "4.45", "2.26", "13.31"})
        self.client.references = References(Peer.account)
        self.client.ingest_batch([A, B, details(b"item-c")])
        self.tools = HxTools(self.client, allow_writes=True)
        self.confirm = Mock(return_value=True)

    def apply(self, tool, **args):
        return self.tools.call_tool(tool, dict(args, preview=False), confirm_delete=self.confirm)["result"]

    def operations(self):
        return [next(hx_frames._fields(call.args[0]))[0] for call in self.exchange.call_args_list]

    def test_message_preview_apply_localized_trash_and_repeat(self):
        self.exchange.side_effect = [ROOT, A, B, ROOT, A, B, ROOT, A, MOVED, AT, B, MOVED, BT, ROOT, AT, BT]
        preview = self.tools.call_tool("delete_messages", {"local_ids": [1, 2]})["result"]
        self.assertEqual(preview["counts"], {"would_move": 2})
        self.assertEqual(preview["affected_messages"], 2)
        self.assertEqual(self.operations(), ["4.30", "13.31", "13.31"])
        result = self.apply("delete_messages", local_ids=[1, 2])
        self.confirm.assert_called_once_with(preview)
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 2})
        self.assertTrue(all(item["readback_verified"] for item in result["results"]))
        self.assertEqual([item["local_id"] for item in result["results"]], [1, 2])
        self.assertEqual(self.client.cache.read(1)["folder_id"], TRASH_ID)
        self.assertEqual(self.client.cache.read(2)["folder_id"], TRASH_ID)
        repeated = self.apply("delete_messages", local_ids=[1, 2])
        self.assertEqual(repeated["counts"], {"already_there": 2})
        self.assertEqual(repeated["affected_messages"], 0)
        self.assertEqual(self.confirm.call_count, 1)
        self.assertEqual(self.operations().count("4.45"), 2)

    def test_message_after_approval_changed_and_timeout_stop_batch(self):
        self.exchange.side_effect = [ROOT, A, B, ROOT, details(b"item-a", subject="Different")]
        result = self.apply("delete_messages", local_ids=[1, 2])
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"failed": 1, "skipped": 1})
        self.assertNotIn("4.45", self.operations())
        self.exchange.side_effect = [ROOT, A, B, details(b"item-c"), ROOT, A, MOVED, AT, B, TimeoutError()]
        result = self.apply("delete_messages", local_ids=[1, 2, 3])
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 1, "unconfirmed": 1, "skipped": 1})
        self.assertEqual(self.operations().count("4.45"), 2)

    def test_message_wrong_parent_no_trash_and_cancel(self):
        for replies in ([tree(view(INBOX, "Inbox", role=1))],
                        [ROOT, details(b"item-a", b"unknown-parent", 0)]):
            self.exchange.side_effect = replies
            with self.assertRaises(MailError):
                self.apply("delete_message", local_id=1)
        self.confirm.assert_not_called()
        self.confirm.return_value = False
        self.exchange.side_effect = [ROOT, B]
        with self.assertRaises(MailError) as err:
            self.apply("delete_message", local_id=2)
        self.assertEqual(err.exception.code, "delete_cancelled")
        self.assertNotIn("4.45", self.operations())

    def test_folders_whole_tree_preview_recheck_and_readback(self):
        self.exchange.side_effect = [folders(), folders(), folders(), TRASHED, folders(TRASH),
                                     TRASHED, folders(TRASH, TRASH)]
        args = dict(folders=["Reports", "Taxes"])
        plan = self.tools.call_tool("delete_folders", args)["result"]
        self.assertEqual((plan["affected_folders"], plan["affected_messages"]), (3, 3))
        self.assertTrue(plan["requires_include_contents"])
        self.assertEqual(self.operations(), ["4.30"])
        result = self.apply("delete_folders", include_contents=True, **args)
        self.confirm.assert_called_once_with(plan)
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 2})
        self.assertEqual(self.operations(), ["4.30", "4.30", "4.30", "2.26", "4.30", "2.26", "4.30"])
        self.assertEqual(self.client.cache.resolve_folder("Papierkorb/Reports/Q1"), hx._folder_id(b"nested-c"))

    def test_reject_entire_unsafe_selection_before_confirmation(self):
        for selectors, code in [(["Reports/Q1", "Reports"], "overlapping_folders"),
                                (["Reports", "Reports/Q1"], "overlapping_folders"),
                                (["Reports", hx._folder_id(b"folder-a")], "overlapping_folders"),
                                (["Taxes", "Papierkorb"], "invalid_folder"),
                                (["Taxes", "Missing"], "folder_not_discovered")]:
            self.exchange.side_effect = [folders()]
            with self.subTest(selectors=selectors), self.assertRaises(MailError) as err:
                self.apply("delete_folders", folders=selectors, include_contents=True)
            self.assertEqual(err.exception.code, code)
        self.exchange.side_effect = [folders()]
        with self.assertRaises(MailError) as err:
            self.apply("delete_folders", folders=["Taxes", "Reports"])
        self.assertEqual(err.exception.code, "folder_not_empty")
        self.exchange.side_effect = [tree(BIN, view(b"folder-a", "A"), view(b"folder-b", "B"),
                                          view(b"folder-c", "Same", b"folder-a"),
                                          view(b"folder-d", "Same", b"folder-b"))]
        with self.assertRaises(MailError) as err:
            self.apply("delete_folders", folders=["A/Same", "B/Same"])
        self.assertEqual(err.exception.code, "folder_exists")
        self.confirm.assert_not_called()
        self.assertNotIn("2.26", self.operations())

    def test_folders_change_during_review_or_between_moves(self):
        args = dict(folders=["Taxes", "Reports"], include_contents=True)
        self.exchange.side_effect = [folders(), folders(count=1)]
        with self.assertRaises(MailError) as err:
            self.apply("delete_folders", **args)
        self.assertEqual(err.exception.code, "folder_conflict")
        self.assertNotIn("2.26", self.operations())
        self.exchange.side_effect = [folders(), folders(), TRASHED, folders(second=TRASH, count=1)]
        result = self.apply("delete_folders", **args)
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 1, "failed": 1})
        self.assertEqual(self.operations().count("2.26"), 1)

    def test_missing_approval_invalid_selections_and_write_gates(self):
        for tool, key, values in (("delete_messages", "local_ids", [[], [True], [1, 1], list(range(1, 27))]),
                                  ("delete_folders", "folders", [[], [1], ["A", "A"], [" "], ["A\nB"],
                                                                  [str(x) for x in range(26)]])):
            for value in values:
                with self.assertRaises(MailError):
                    self.apply(tool, **{key: value})
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("delete_message", dict(local_id=1, preview=False))
        self.assertEqual(err.exception.code, "confirmation_required")
        for tools in (HxTools(self.client), HxTools(self.client.cache)):
            self.assertFalse(set(t["name"] for t in tools.list_tools()) & mcp_server.deletions.TOOLS)
        self.exchange.assert_not_called()

    def test_cli_preview_default_and_explicit_confirmation(self):
        def cli(*argv):
            args = mail_cli.cli().parse_args(argv)
            mail_cli.validate_session_mode(args)
            return mail_cli.execute_session(args, self.client)[1]
        for argv in (["delete", "1", "--confirm"], ["--offline", "delete", "1"],
                     ["delete", "1", "1"], ["--hx", "delete-folders", "Taxes"]):
            with self.assertRaises(MailError):
                cli(*argv)
        self.exchange.assert_not_called()
        self.exchange.side_effect = [ROOT, A, folders(), ROOT, A, ROOT, A, MOVED, AT]
        self.assertTrue(cli("--allow-writes", "delete", "1")["preview"])
        self.assertTrue(cli("delete-folders", "Taxes", "Reports", "--preview")["preview"])
        result = cli("--allow-writes", "delete", "1", "--confirm")
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 1})
        self.exchange.side_effect = [folders(), folders(), TRASHED, folders(second=TRASH)]
        result = cli("--allow-writes", "delete-folders", "Taxes", "--confirm")
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 1})

    def test_cancel_after_approval_cannot_submit(self):
        self.exchange.side_effect = [folders()]
        def check():
            if self.confirm.called:
                raise RuntimeError("request cancelled")
        with self.assertRaisesRegex(RuntimeError, "request cancelled"):
            self.tools.call_tool("delete_folders", {"folders": ["Taxes"], "preview": False},
                                 check_cancelled=check, confirm_delete=self.confirm)
        self.assertEqual(self.operations(), ["4.30"])

    def test_folder_timeout_disallows_retry_and_skips_rest(self):
        self.exchange.side_effect = [folders(), folders(), TimeoutError()]
        result = self.apply("delete_folders", folders=["Taxes", "Reports"], include_contents=True)
        self.assertEqual(result["counts"], {"unconfirmed": 1, "skipped": 1})
        self.assertEqual(self.operations().count("2.26"), 1)

    def test_local_confirmation_uses_stdin_and_includes_subtree_counts(self):
        self.exchange.side_effect = [folders()]
        review = self.tools.call_tool("delete_folders", {"folders": ["Reports", "Taxes"]})["result"]
        with patch.object(send_confirmation.sys, "platform", "darwin"), \
                patch.object(send_confirmation.subprocess, "run") as mac:
            mac.return_value.stdout = "cancelled"
            self.assertFalse(send_confirmation.approve_deletion(review, account="work"))
        payload = json.loads(mac.call_args.kwargs["input"])
        self.assertTrue(payload["deletion"])
        self.assertIn("3 folders", payload["summary"])
        self.assertIn("Reports", payload["body"])
        self.assertIn("Taxes", payload["body"])
        self.assertNotIn("Taxes", str(mac.call_args.args))


class DeleteMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)

    async def test_host_review_is_mandatory_and_not_agent_supplied(self):
        prompts = []
        decisions = iter([("decline", None), ("accept", {"delete": False}), ("accept", {"delete": True})])

        async def respond(context, params):
            prompts.append(params)
            action, content = next(decisions)
            return types.ElicitResult(action=action, content=content)

        with TemporaryDirectory() as tmp, patch.object(auth, "STATE", Path(tmp)), \
                patch.object(mcp_server, "connect", side_effect=lambda: connect(Path(tmp))), \
                patch("exchange_mail.hx_session.entry_points") as eps, \
                patch.object(send_confirmation.subprocess, "run") as mac:
            peer = Peer()
            peer.references = References(peer.account)
            peer.supported_operations = {"4.30", "4.45", "13.31", "2.26"}
            peer.initial_documents = Mock(side_effect=AssertionError("unexpected mailbox sync"))
            entry = Mock()
            entry.load.return_value = peer.open
            eps.return_value = (entry,)
            with connect(Path(tmp)) as db:
                client = HxClient(db, peer.account, Mock(), peer.options)
                client.references = peer.references
                client.ingest(A)
            db.close()
            for mode in ("read", "drafts"):
                self.assertFalse({t["name"] for t in mcp_server.MailBridge(access=mode).list_tools()}
                                 & mcp_server.deletions.TOOLS)
            async with connected(mcp_server.create_server(mcp_server.MailBridge(access="writes")),
                                 elicitation_callback=respond) as session:
                bad = await session.call_tool("delete_message", dict(local_id=1, confirm=True, preview=False))
                self.assertTrue(bad.isError)
                self.assertFalse(peer.operations)
                peer.replies = [ROOT, A]
                plan = await session.call_tool("delete_message", {"local_id": 1})
                self.assertEqual(plan.structuredContent["result"]["outcome"], "would_move")
                self.assertFalse(prompts)
                for _ in range(2):
                    peer.replies = [ROOT, A]
                    reply = await session.call_tool("delete_message", dict(local_id=1, preview=False))
                    self.assertEqual(reply.structuredContent["error"], "delete_cancelled")
                self.assertNotIn("4.45", peer.operations)
                peer.replies = [ROOT, A, ROOT, A, MOVED, AT]
                result = await session.call_tool("delete_messages", dict(local_ids=[1], preview=False))
                self.assertFalse(result.isError, result.structuredContent)
                self.assertEqual(result.structuredContent["result"]["counts"], {"moved_to_deleted_items": 1})
            self.assertEqual(len(prompts), 3)
            self.assertIn("First", prompts[-1].message)
            self.assertNotIn("Body", prompts[-1].message)
            self.assertIs(prompts[-1].requestedSchema["properties"]["delete"]["default"], False)
            mac.assert_not_called()
