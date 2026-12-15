"""Agent-facing operations with isolated account caches and synthetic mail."""
from asyncio import CancelledError
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from exchange_mail import MailError, auth, downloads, hx, mcp_server
from exchange_mail.cache import connect, hx_account, Mailbox
from exchange_mail.hx_tools import HxTools
from exchange_mail.hx_client import HxClient
from exchange_mail.mcp_server import MailBridge
from test_hx import element, transfer
from test_hx_client import details
from test_hx_session import Peer


class AgentAccess(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out = self.root / "out"
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        self.box = Mailbox(self.db, hx_account("agent"))
        self.peer = Peer()
        self.peer.account = "agent"
        entry = Mock()
        entry.load.return_value = self.peer.open
        for guard in (patch.object(mcp_server, "connect", side_effect=lambda: connect(self.root)),
                      patch.object(mail_cli, "connect", side_effect=lambda: connect(self.root)),
                      patch("exchange_mail.hx_session.entry_points", return_value=[entry]),
                      patch.object(auth, "session", return_value={"account": "agent"})):
            guard.start()
            self.addCleanup(guard.stop)

    def files(self):
        contents = [b"large" * 70000, b"second", b"inline"]
        files = []
        for i, name in enumerate(["../../a.txt", "C:\\temp\\A.txt", "x.png"]):
            files.append(dict(id="hx-file:" + str(i) * 64, type="FileAttachment", name=name, inline=i == 2))
        with self.db:
            local = self.box._store("inbox", dict(id="m", subject="Test", attachments=files), full=True)
            for f, data in zip(files, contents):
                self.box._save_file(local, f["id"], data)
        return local, files, contents

    def test_export_is_opt_in_and_no_mail_or_tool_supplied_paths(self):
        self.assertNotIn("download_attachments", {t["name"] for t in MailBridge(access="writes").list_tools()})
        opened = self.peer.opened
        bridge = MailBridge(offline="cache", download_dir=self.out)
        local, files, contents = self.files()
        with self.assertRaises(MailError):
            bridge.call("download_attachments", {"local_id": local, "path": "/tmp/other"})
        self.assertFalse(self.out.exists())
        result = bridge.call("download_attachments", {"local_id": local})["result"]
        self.assertEqual(result["count"], 2)
        self.assertEqual([e["name"] for e in result["files"]], ["a.txt", "A (2).txt"])
        for entry, content in zip(result["files"], contents):
            path = Path(entry["path"])
            self.assertEqual(path.parent.parent, self.out)
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(entry["sha256"], sha256(content).hexdigest())
        single = bridge.call("download_attachments", {"local_id": local, "attachment_id": files[2]["id"]})
        self.assertEqual(Path(single["result"]["files"][0]["path"]).read_bytes(), contents[2])
        self.assertEqual(len(list(self.out.iterdir())), 2)
        self.assertEqual(self.peer.opened, opened)

    def test_write_failure_leaves_no_partial_batch(self):
        local, _, _ = self.files()
        with patch.object(self.box, "file_chunks", side_effect=[iter([b"first"]), OSError("full")]):
            with self.assertRaises(MailError) as caught:
                downloads.export(HxTools(self.box), self.out, local)
        self.assertEqual(caught.exception.code, "download_unavailable")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_export_rejects_swapped_directory(self):
        local, _, _ = self.files()
        bridge = MailBridge(offline="cache", download_dir=self.out)
        redirected = self.root / "elsewhere"
        redirected.mkdir()
        self.out.symlink_to(redirected, target_is_directory=True)
        with self.assertRaises(MailError):
            bridge.call("download_attachments", {"local_id": local})
        self.assertEqual(list(redirected.iterdir()), [])

    def test_direct_read_and_download_older_mail_without_recent_window(self):
        c = HxClient(self.db, self.peer.account, Mock(), Peer.options)
        msg = details(file=b"att")
        local, = c.ingest(msg)
        self.peer.folder_index = lambda: {}
        self.peer.select_window = Mock()
        self.peer.page_limit = 60
        self.peer.references = Mock()
        self.peer.references.find.return_value = b"item-key"
        self.peer.initial_documents = Mock(side_effect=AssertionError("unexpected sync"))
        self.peer.replies = [msg, transfer(0, b"abcdef"), msg]
        bridge = MailBridge(download_dir=self.out)
        for _ in range(2):
            manifest = bridge.call("download_attachments", {"local_id": local})["result"]
            self.assertEqual(Path(manifest["files"][0]["path"]).read_bytes(), b"abcdef")
        self.peer.initial_documents.assert_not_called()
        self.assertEqual(self.peer.operations, ["13.31", "2.34", "13.31"])

    def test_batch_local_reads_links_and_input_bounds(self):
        doc = details(body='<a href="https://example.org/a">Open</a><a href="javascript:bad">No</a>')
        self.peer.initial = [doc, details(item=b"second")]
        self.peer.replies = [doc, details(item=b"second")]
        bridge = MailBridge()
        args = {"local_ids": [1, 2], "limit": 2}
        for invalid in ([], [1, 1], [True], [0], ["1"], list(range(1, 27))):
            with self.assertRaises(MailError):
                bridge.call("read_messages", {"local_ids": invalid})
        self.assertEqual(self.peer.operations, [])
        page = bridge.call("read_messages", args)
        self.assertEqual([m["body"] for m in page["result"]], ["Op", "Bo"])
        self.assertNotIn("links", page["result"][0])
        self.assertEqual(self.peer.operations, ["13.31", "13.31"])
        self.peer.initial_documents = Mock(side_effect=AssertionError("unexpected sync"))
        local = bridge.call("read_messages", {"local_ids": [2, 99, 1], "source": "local"})
        self.assertEqual(local["result"][1]["error"], "message_not_found")
        full = bridge.call("read_messages", {"local_ids": list(range(1, 26)), "source": "local",
                                             "include_links": True})["result"]
        self.assertEqual([r["local_id"] for r in full], list(range(1, 26)))
        self.assertEqual(full[0]["links"][0]["label"], "Open")
        links = bridge.call("read_message", {"local_id": 1, "source": "local", "include_links": True})
        self.assertEqual(links["result"]["links"], [{"label":"Open","url":"https://example.org/a"}])
        for tool in ("list_messages", "list_folders"):
            self.assertEqual(bridge.call(tool, {"source":"local"})["source"], "hx-cache")
        self.peer.initial_documents.assert_not_called()
        self.assertNotIn("links", self.box.search()[0])

    def test_batch_stale_source_and_cancel_between_read_and_write(self):
        peer = Mock()
        client = HxClient(self.db, self.peer.account, peer, Peer.options)
        tools = HxTools(client, allow_writes=True)
        client.ingest(details())
        client.ingest(details(b"second"))
        client.ingest(details(b"third", b"dest", 8))
        dest = hx._folder_id(b"dest")
        args = dict(local_ids=[1, 2], to_folder_id=dest, from_folder_id="Inbox", preview=False)
        peer.side_effect = [details(parent=b"stale", code=8), details(b"second"),
                            hx.HEADER + element(4, 45, b""), details(b"second", b"dest", 8)]
        result = tools.call_tool("move_messages", args)["result"]
        self.assertEqual(result["results"][0]["error"], "folder_conflict")
        self.assertEqual(result["counts"], {"failed": 1, "moved": 1})
        self.assertEqual(peer.call_count, 4)
        peer.side_effect = [details()]
        with self.assertRaises(CancelledError):
            tools.call_tool("set_flags", {"local_ids": [1, 2], "flagged": True, "preview": False},
                            check_cancelled=Mock(side_effect=[None, CancelledError()]))
        self.assertEqual(peer.call_count, 5)

    def test_batch_reads_keep_completed_records_on_channel_failure(self):
        client = HxClient(self.db, self.peer.account, Mock(side_effect=[details(), TimeoutError()]), Peer.options)
        for key in (b"item-key", b"second", b"third"):
            client.ingest(details(key))
        result = HxTools(client).call_tool("read_messages", {"local_ids": [1, 2, 3]})["result"]
        self.assertEqual(result[0]["body"], "Body")
        self.assertEqual([r["error"] for r in result[1:]], ["hx_channel_error", "skipped"])
        self.assertEqual(client._exchange.call_count, 2)

    def test_move_to_empty_named_folder_and_stale_source(self):
        c = HxClient(self.db, self.peer.account, Mock(), Peer.options)
        local, = c.ingest(details())
        destination = hx._folder_id(b"empty-key")
        c.folder_keys[destination] = b"empty-key"
        with self.db:
            self.box._store_folder(dict(folder_id=destination, display_name="Projects", folder="unknown"))
        c._exchange.side_effect = [details(parent=b"stale", code=8)]
        with self.assertRaises(MailError) as caught:
            c.move(local, from_folder_id="", to_folder_id="Projects")
        self.assertEqual(caught.exception.code, "folder_conflict")
        self.assertEqual(c._exchange.call_count, 1)
        c.ingest(details())
        c._exchange.side_effect = [details(), hx.HEADER + element(4, 45, b""), details(parent=b"empty-key", code=8)]
        data = HxTools(c, allow_writes=True).call_tool("move_message", {
            "local_id": local, "from_folder_id": "Inbox", "to_folder_id": "Projects"})
        self.assertEqual(data["result"]["folder_id"], destination)

    def test_cli_shortcuts_and_config(self):
        args = mail_cli.cli().parse_args(["--outlook", "--allow-writes", "move", "1", "--to", "Projects"])
        self.assertEqual((args.hx_session, args.from_folder_id, args.to_folder_id), ("live", "", "Projects"))
        self.peer.initial = [details(), details(item=b"second")]
        self.peer.replies = list(self.peer.initial)
        out = io.StringIO()
        with patch("sys.argv", ["mail", "--outlook", "--json", "read-many", "1", "2"]), redirect_stdout(out):
            mail_cli.main()
        self.assertEqual(len(json.loads(out.getvalue())["result"]), 2)
        out = io.StringIO()
        with redirect_stdout(out):
            mcp_server.main(["--account", "default", "--print-config", "--allow-writes", "--download-dir", str(self.out)])
        config = json.loads(out.getvalue())["mcpServers"]["outlook"]
        self.assertTrue(Path(config["command"]).is_absolute())
        self.assertIn("--allow-writes", config["args"])
        self.assertNotIn("--allow-send", config["args"])
        self.assertEqual(config["args"][-1], str(self.out))
