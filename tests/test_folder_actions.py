"""Folder operations verified with synthetic, correlated service frames."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from test_mail import database_text
from exchange_mail import MailError, auth, hx, hx_folders, hx_frames, hx_wire, mcp_server, sync_service
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from hx_live_provider.hx_live.directory import References
from hx_live_provider.hx_live import COMMANDS
from hx_live_provider.hx_live.stream import events
from test_hx import binary, element, envelope, reply_envelope, text
from test_hx_client import details
from test_hx_session import Peer
from test_hx_writes import number


def created(key, status=0):
    group = element(0, 11, number(0, 8, 0))
    return hx.HEADER + element(2, 19, element(2, 20,
        group + element(21, 27, binary(key)) + number(0, 8, status)))


RENAMED = hx.HEADER + element(4, 50, b"")
TRASHED = hx.HEADER + element(2, 26, b"")


def folder_record(key, name, parent=None, tag=43):
    fields = element(21, 27, binary(key)) + number(0, 8, 8) + number(1, 40, 1)
    if name:
        fields += element(1, 35, text(name))
    if parent:
        fields += element(21, 37, binary(parent))
    return element(1, tag, fields)


def notification(*records):
    return hx.HEADER + element(4, 28, element(1, 25, element(1, 28, b"".join(records))))


def view(key, name, parent=None, role=0, count=0):
    fields = element(21, 27, binary(key)) + number(0, 8, role) + element(1, 35, text(name))
    fields += element(21, 37, binary(parent) if parent else b"")
    total = number(24, 43, count) if count is not None else b""
    return element(4, 32, fields + number(1, 40, 1) + total + number(10, 5, 0))


def tree(*views):
    return hx.HEADER + element(4, 30, b"".join(views))


class FolderTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        guard = patch.object(auth, "STATE", self.path)
        guard.start()
        self.addCleanup(guard.stop)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.peer = Mock()

    def tools(self, writes=True):
        c = HxClient(self.db, "one", self.peer, Peer.options, operations={"2.19", "4.50", "4.30", "2.26"})
        c.references = References("one")
        for fid, (key, _) in c.references.named_folders().items():
            c.folder_keys[fid] = key
        return HxTools(c, allow_writes=writes)

    def test_get_folder_cold_start_one_request_with_no_message_reads(self):
        self.assertEqual(COMMANDS["4.30"], 31)
        self.assertEqual(list(hx_frames._fields(hx_wire.get_folders())), [("4.30", None), ("4.30/21.44", None)])
        peer = Peer()
        peer.supported_operations = {"4.30"}
        peer.page_limit = 60
        peer.references = References(peer.account)
        peer.folder_index = peer.references.named_folders
        peer.select_window = Mock()
        peer.initial_documents = Mock(side_effect=AssertionError("no message sync expected"))
        peer.replies = [tree(view(b"private-child", "Empty", b"private-parent"),
                             view(b"private-parent", "Parent"), view(b"inbox-key", "Inbox", role=1))]
        entry = Mock()
        entry.load.return_value = peer.open
        with patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)), \
                patch("exchange_mail.hx_session.entry_points", return_value=(entry,)):
            results = mcp_server.MailBridge().call("list_folders", {})["result"]
            cached = mcp_server.MailBridge().call("list_folders", {"source": "local"})["result"]
        self.assertEqual(peer.operations, ["4.30"])
        self.assertEqual([f["path"] for f in results], ["Inbox", "Parent", "Parent/Empty"])
        self.assertEqual(results, cached)
        self.assertTrue(all(r["total_count"] == r["messages"] == 0 for r in results))
        self.assertTrue(all("session_messages" not in r for r in results))
        self.assertNotIn("private-child", database_text(self.db))
        self.assertEqual(len(peer.references.named_folders()), 3)

    def test_reject_partial_invalid_trees_without_replacing_known_directory(self):
        client = HxClient(self.db, "one", self.peer, Peer.options, operations={"4.30"})
        client.references = References("one")
        root = view(b"original-key", "Original")
        self.peer.return_value = tree(root)
        hx_folders.discover(client)
        for doc in (tree(), tree(root, root), tree(root, view(b"invalid-key", "")),
                    tree(view(b"key-0001", "A", b"key-0002"), view(b"key-0002", "B", b"key-0001"))):
            self.peer.return_value = doc
            with self.assertRaises(MailError):
                hx_folders.discover(client)
            self.assertEqual([f["path"] for f in client.folders()], ["Original"])
            self.assertEqual(len(client.references.named_folders()), 1)
        self.peer.return_value = tree(view(b"new-0001", "Next"))
        hx_folders.discover(client)
        self.assertEqual([f["path"] for f in client.folders()], ["Next"])
        self.assertEqual(len(client.cache.folders()), 2)

    def test_stream_discovers_empty_folder_then_tracks_rename_and_move(self):
        client = self.tools(False).client
        root, child = b"private-root", b"private-child"
        first = notification(folder_record(child, "Child", root, tag=33),
                             folder_record(root, "Parent"))
        stream = hx_frames.request(reply_envelope(envelope(7)), hx.HEADER + element(0, 44, b""))
        stream += hx_frames.request(reply_envelope(envelope(0)), first)
        result = list(events([stream[:80], stream[80:]], hx_frames.correlation(envelope(7)), source=b"inbox"))
        self.assertEqual([row[0] for row in result], ["0.44", "4.28"])
        self.assertEqual(result[0][2], [])
        hx_folders.observe(client, result[1][2])
        child_id = hx._folder_id(child)
        self.assertEqual(client.cache.resolve_folder("Parent/Child"), child_id)
        self.assertEqual(client.cache.search(), [])
        for doc in (first, notification(folder_record(root, "New")),
                    notification(folder_record(child, "Child"))):
            hx_folders.observe(client, hx._folder_updates(doc))
        self.assertEqual(client.cache.resolve_folder("Child"), child_id)
        self.assertNotIn("parent_folder_id", References("one").named_folders()[child_id][1])
        self.assertEqual([e["kind"] for e in sync_service.changes(client.cache)["events"]],
                         ["folder_discovered", "folder_discovered", "folder_renamed", "folder_moved"])
        self.assertNotIn("private-child", database_text(self.db))
        self.assertFalse(References("two").named_folders())
        self.peer.assert_not_called()

    def test_stream_ignores_incomplete_folder_and_rejects_wrong_correlation(self):
        client = self.tools(False).client
        key = b"private-root"
        bad = notification(folder_record(key, None), folder_record(key, "Self", key))
        hx_folders.observe(client, hx._folder_updates(bad))
        self.assertEqual(client.folders(), [])
        doc = notification(folder_record(key, "Inbox impostor"))
        opening = hx_frames.request(reply_envelope(envelope(1)), hx.HEADER + element(0, 44, b""))
        wrong = hx_frames.request(reply_envelope(envelope(2)), doc)
        with self.assertRaises(MailError):
            for _, _, updates in events([opening + wrong], hx_frames.correlation(envelope(1)), source=b"inbox"):
                hx_folders.observe(client, updates)
        self.assertEqual(client.folders(), [])
        self.assertFalse(client.references.named_folders())

    def test_create_rename_preserves_descendant_paths(self):
        self.peer.side_effect = [created(b"parent-key"), created(b"child-key"), RENAMED]
        parent = self.tools().call_tool("create_folder", {"name": "Projects"})["result"]
        child = self.tools().call_tool("create_folder", {"name": "Budget", "parent": "Projects"})["result"]
        self.assertEqual(child["path"], "Projects/Budget")
        updated = self.tools().call_tool("rename_folder", {"folder": parent["folder_id"], "name": "Work"})
        self.assertEqual(updated["result"]["path"], "Work")
        self.assertEqual(self.tools().cache.resolve_folder("work/budget"), child["folder_id"])
        events = sync_service.changes(self.tools().cache)["events"]
        self.assertEqual([e["kind"] for e in events], ["folder_created", "folder_created", "folder_renamed"])
        self.assertEqual(events[-1]["scope"], parent["folder_id"])
        self.assertIsNone(events[-1]["local_id"])
        first, second, third = [dict(hx._fields(c.args[0])) for c in self.peer.call_args_list]
        self.assertIsNone(first["2.19/1.38/21.27"])
        self.assertEqual(second["2.19/1.38/21.27"], b"parent-key")
        self.assertEqual(third["4.50/1.21/21.27"], b"parent-key")
        self.assertEqual(third["4.50/0.36"], "Work")
        self.assertFalse(References("two").named_folders())

    def test_reject_unsafe_or_ambiguous_targets(self):
        self.peer.side_effect = [created(b"root-one"), created(b"root-two"),
                                 created(b"child-one"), created(b"child-two")]
        for parent, name in [("", "Work"), ("", "Home"), ("Home", "Tax"), ("Work", "Tax")]:
            self.tools().call_tool("create_folder", {"name": name, "parent": parent})
        for name in ("", "Work", " x", "X/Y", "X\nY"):
            with self.assertRaises(MailError):
                self.tools().call_tool("create_folder", {"name": name})
        with self.assertRaises(MailError):
            self.tools().call_tool("rename_folder", {"folder": "Tax", "name": "Returns"})
        with self.assertRaises(MailError):
            self.tools(False).call_tool("create_folder", {"name": "A"})
        self.assertEqual(self.peer.call_count, 4)

    def test_failure_does_not_retry_or_cache(self):
        for failure in (created(b"failed-1", status=5), RENAMED, TimeoutError()):
            self.peer.side_effect = [failure]
            with self.assertRaises(MailError) as ctx:
                self.tools().call_tool("create_folder", {"name": "Reports"})
            self.assertEqual(ctx.exception.code, "folder_unconfirmed")
            self.assertFalse(self.tools().cache.folders())
        self.assertEqual(self.peer.call_count, 3)

    def test_delete_previews_then_moves_tree_by_id_and_verifies_cached_paths(self):
        self.assertEqual(COMMANDS["2.26"], 17)
        trash = view(b"trash-key", "Papierkorb", role=4)
        child = view(b"child-key", "Plans", b"folder-key", count=3)
        root = view(b"base-key", "Parent")
        before = tree(trash, root, view(b"folder-key", "Work", b"base-key", count=2), child)
        after = tree(trash, root, view(b"folder-key", "Work", b"trash-key", count=2), child)
        self.peer.side_effect = [before, before, before, TRASHED, after]
        tools = self.tools()
        plan = tools.call_tool("delete_folder", {"folder": "Parent/Work"})["result"]
        self.assertEqual(plan["outcome"], "would_move")
        self.assertEqual((plan["total_count"], plan["subfolders"]), (5, 1))
        self.assertTrue(plan["requires_include_contents"])
        args = dict(folder=plan["folder_id"], preview=False)
        with self.assertRaises(MailError) as caught:
            tools.call_tool("delete_folder", args)
        self.assertEqual(caught.exception.code, "folder_not_empty")
        moved = tools.call_tool("delete_folder", dict(args, include_contents=True))["result"]
        self.assertTrue(moved["readback_verified"])
        self.assertEqual(moved["path"], "Papierkorb/Work")
        self.assertEqual(tools.cache.resolve_folder("Papierkorb/Work/Plans"), hx._folder_id(b"child-key"))
        self.assertEqual(sync_service.changes(tools.cache)["events"][-1]["kind"], "folder_moved")
        docs = [list(hx._fields(c.args[0])) for c in self.peer.call_args_list]
        self.assertEqual([doc[0][0] for doc in docs], ["4.30", "4.30", "4.30", "2.26", "4.30"])
        self.assertEqual(docs[3], [("2.26", None), ("2.26/1.21", None),
                                   ("2.26/1.21/21.27", None), ("2.26/1.21/21.27", b"folder-key"),
                                   ("2.26/2.27", None), ("2.26/2.27", 1)])

    def test_delete_blocks_unsafe_stale_and_uncertain_targets_before_write(self):
        trash = view(b"trash-key", "Deleted Items", role=4)
        target = view(b"folder-key", "Work")
        old = view(b"old-key1", "Old", b"trash-key")
        cases = [
            (tree(target), "Work"), (tree(trash, target, view(b"other-key", "Other", role=4)), "Work"),
            (tree(trash, target), "Deleted Items"),
            (tree(trash, view(b"folder-key", "System", role=11)), "System"),
            (tree(trash, view(b"folder-key", "RSS Feeds")), "RSS Feeds"),
            (tree(trash, old, view(b"folder-key", "Work", b"old-key1")), hx._folder_id(b"folder-key")),
            (tree(trash, view(b"folder-key", "Work", b"missing-parent")), "Work"),
            (tree(trash, target, view(b"other-key", "work")), "Work"),
            (tree(trash, target, view(b"other-key", "Work", b"trash-key")), "Work"),
            (tree(trash, target), "Stale"),
        ]
        for doc, selector in cases:
            self.peer.return_value = doc
            with self.subTest(selector=selector), self.assertRaises(MailError):
                self.tools().call_tool("delete_folder", dict(folder=selector, preview=False, include_contents=True))
        for count in (None, 1):
            self.peer.return_value = tree(trash, view(b"folder-key", "Work", count=count))
            with self.assertRaises(MailError) as caught:
                self.tools().call_tool("delete_folder", dict(folder="Work", preview=False))
            self.assertEqual(caught.exception.code, "folder_not_empty")
        self.assertTrue(all(c.args[0] == hx_wire.get_folders() for c in self.peer.call_args_list))

    def test_delete_never_retries_or_assumes_disappearance_means_success(self):
        trash = view(b"trash-key", "Deleted Items", role=4)
        before = tree(trash, view(b"folder-key", "Work"))
        for replies in ([TimeoutError()], [RENAMED], [TRASHED, before], [TRASHED, tree(trash)],
                        [TRASHED, tree(trash, view(b"other-key", "Work", b"trash-key"))]):
            self.peer.reset_mock()
            self.peer.side_effect = [before, *replies]
            with self.assertRaises(MailError) as caught:
                self.tools().call_tool("delete_folder", dict(folder="Work", preview=False))
            self.assertEqual(caught.exception.code, "folder_unconfirmed")
            self.assertEqual(self.peer.call_count, len(replies) + 1)
            self.assertEqual(sum(c.args[0] == hx_wire.trash_folder(b"folder-key")
                                 for c in self.peer.call_args_list), 1)

    def test_bridge_delete_requires_writes_and_skips_mail_sync(self):
        peer = Peer()
        peer.supported_operations = {"4.30", "2.26"}
        peer.references = References(peer.account)
        peer.initial_documents = Mock(side_effect=AssertionError("unexpected mail sync"))
        trash = view(b"trash-key", "Deleted Items", role=4)
        before = tree(trash, view(b"folder-key", "Test"))
        peer.replies = [before, before, before, TRASHED, tree(trash, view(b"folder-key", "Test", b"trash-key"))]
        entry = Mock()
        entry.load.return_value = peer.open
        with patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)), \
                patch("exchange_mail.hx_session.entry_points", return_value=(entry,)):
            for access in ("read", "drafts"):
                with self.assertRaises(MailError):
                    mcp_server.MailBridge(access=access).call("delete_folder", {"folder": "Test"})
            bridge = mcp_server.MailBridge(access="writes")
            with self.assertRaises(MailError):
                bridge.call("delete_folder", {"folder": "Test", "permanent": True})
            plan = bridge.call("delete_folder", {"folder": "Test"})["result"]
            self.assertEqual(plan["outcome"], "would_move")
            self.assertTrue(bridge.catalog["delete_folder"]["annotations"]["destructiveHint"])
            with patch.object(mcp_server.send_confirmation, "approve_deletion", return_value=True) as approve:
                result = bridge.call("delete_folder", {"folder": plan["folder_id"], "preview": False})["result"]
                approve.assert_called_once()
            self.assertEqual(result["path"], "Deleted Items/Test")
            self.assertEqual(peer.operations, ["4.30", "4.30", "4.30", "2.26", "4.30"])
            peer.initial_documents.assert_not_called()

    def test_delete_cli_requires_live_writes_except_preview(self):
        def parse(*args):
            options = mail_cli.cli().parse_args(args)
            mail_cli.validate_session_mode(options)
            return options
        for flags in ([], ["--offline"], ["--hx"], ["--offline", "--allow-writes"]):
            with self.assertRaises(MailError):
                parse(*flags, "delete-folder", "Work")
        trash = view(b"trash-key", "Deleted Items", role=4)
        before = tree(trash, view(b"folder-key", "Work", count=1))
        after = tree(trash, view(b"folder-key", "Work", b"trash-key", count=1))
        self.peer.side_effect = [before, before, TRASHED, after]
        client = self.tools().client
        preview = parse("delete-folder", "Work", "--preview")
        self.assertEqual(mail_cli.execute_session(preview, client)[1]["outcome"], "would_move")
        self.assertEqual(self.peer.call_count, 1)
        apply = parse("--allow-writes", "delete-folder", "Work", "--include-contents")
        self.assertTrue(mail_cli.execute_session(apply, client)[1]["readback_verified"])

    def test_flag_and_category_preflight_and_ack(self):
        client = HxClient(self.db, "one", self.peer, Peer.options, operations={"2.32", "26.16", "13.31"})
        tools = HxTools(client, allow_writes=True)
        local, = client.ingest(details())
        for name, args, op in (("set_flag", {"flagged": True}, (2, 32)),
                               ("set_category", {"category": "Blue", "add": False}, (26, 16))):
            category = name == "set_category"
            before = details(categories=("Blue", "Keep")) if category else details()
            self.peer.reset_mock()
            self.peer.side_effect = [before, hx.HEADER + element(*op, b""), details(categories=("Keep",))]
            result = tools.call_tool(name, dict(local_id=local, **args))["result"]
            self.assertEqual(result["outcome"], "updated" if category else "acknowledged")
            self.assertIs(result["readback_verified"], category)
            self.assertEqual(self.peer.call_count, 3 if category else 2)
            if category:
                self.assertEqual(result["categories"], ["Keep"])
                self.assertEqual(client.cache.read(local)["categories"], ["Keep"])
            self.peer.reset_mock()
            self.peer.side_effect = [before, RENAMED]
            with self.assertRaises(MailError) as caught:
                tools.call_tool(name, dict(local_id=local, **args))
            self.assertEqual(caught.exception.code, "property_unconfirmed")
            self.assertEqual(self.peer.call_count, 2)

    def test_bridge_folder_write_modes(self):
        peer = Peer()
        peer.supported_operations = {"2.19", "4.50"}
        peer.references = References(peer.account)
        peer.folder_index = peer.references.named_folders
        peer.page_limit = 60
        peer.select_window = Mock()
        peer.initial_documents = Mock(side_effect=AssertionError("unexpected mail sync"))
        peer.replies = [created(b"folder-1"), RENAMED]
        entry = Mock()
        entry.load.return_value = peer.open
        with patch.object(mcp_server, "connect", side_effect=lambda: connect(self.path)), \
                patch("exchange_mail.hx_session.entry_points", return_value=(entry,)):
            for access in ("read", "drafts"):
                with self.assertRaises(MailError):
                    mcp_server.MailBridge(access=access).call("create_folder", {"name": "X"})
            bridge = mcp_server.MailBridge(access="writes")
            bridge.call("create_folder", {"name": "X"})
            updated = bridge.call("rename_folder", {"folder": "X", "name": "Y"})
            self.assertEqual(updated["result"]["path"], "Y")
            self.assertEqual(peer.operations, ["2.19", "4.50"])
            peer.initial_documents.assert_not_called()
