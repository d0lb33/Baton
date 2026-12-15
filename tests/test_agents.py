import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import agents, MailError, mcp_server


class AgentRegistration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CODEX_HOME", None)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self.paths = agents._paths()
        for host, path in self.paths.items():
            self.assertTrue(path.is_relative_to(Path(tmp.name)))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# Keep me\n[mcp_servers.other]\ncommand="other"\n' if host == "codex"
                            else '{"unrelated":true,"mcpServers":{"other":{"command":"other"}}}')

    @unittest.skipUnless(os.sys.version_info >= (3, 11), "Codex requires tomllib")
    @patch("builtins.print")
    def test_readonly_idempotent_preserves_other_servers(self, output):
        import tomllib
        for _ in range(2):
            mcp_server.main(["--install-agents", *agents.HOSTS])
        for host, path in self.paths.items():
            if host == "codex":
                self.assertIn("# Keep me", path.read_text())
                servers = tomllib.loads(path.read_text())["mcp_servers"]
                self.assertEqual(servers["outlook"]["tool_timeout_sec"], 180)
            else:
                data = json.loads(path.read_text())
                self.assertIs(data["unrelated"], True)
                servers = data["mcpServers"]
            self.assertEqual(servers["other"]["command"], "other")
            self.assertEqual(servers["outlook"]["args"][-4:], [
                "--hx-session", "live", "--download-dir", str((Path.home() / "Downloads/Exchange Mail").resolve())])
            self.assertNotIn("--allow-writes", servers["outlook"]["args"])

    @patch("builtins.print")
    def test_explicit_download_controls(self, output):
        mcp_server.main(["--install-agents", "claude-desktop", "--no-downloads"])
        mcp_server.main(["--install-agents", "claude-code", "--download-dir", "~/Custom"])
        def args(host):
            return json.loads(self.paths[host].read_text())["mcpServers"]["outlook"]["args"]
        self.assertNotIn("--download-dir", args("claude-desktop"))
        self.assertEqual(args("claude-code")[-2:], ["--download-dir", str((Path.home() / "Custom").resolve())])
        self.assertFalse((Path.home() / "Custom").exists())

    @patch("builtins.print")
    def test_guided_detected_apps_and_confirmed_send(self, output):
        with patch.object(agents, "_detected", return_value={"claude-desktop", "claude-code"}), \
                patch("builtins.input", side_effect=["a", "4", "n"]):
            agents.guided_setup("work")
        self.assertNotIn("outlook", self.paths["codex"].read_text())
        for host in ("claude-code", "claude-desktop"):
            args = json.loads(self.paths[host].read_text())["mcpServers"]["outlook-work"]["args"]
            self.assertEqual(args[-6:], ["--account", "work", "--allow-writes", "--allow-send",
                                        "--confirmation", "auto"])
            self.assertNotIn("--download-dir", args)

    @patch("builtins.print")
    def test_cancel_and_partial_input_never_edit_settings(self, output):
        before = [path.read_bytes() for path in self.paths.values()]
        for answers in ([""], ["1", "4", EOFError()], ["1,9", "", "1"]):
            with patch("builtins.input", side_effect=answers):
                agents.guided_setup("default")
            self.assertEqual(before, [path.read_bytes() for path in self.paths.values()])

    def test_conflict_does_not_edit_any_config(self):
        desktop = self.paths["claude-desktop"]
        desktop.write_text('{"mcpServers":{"outlook":{"command":"another"}}}')
        before = [path.read_bytes() for path in self.paths.values()]
        with self.assertRaises(MailError):
            agents.install(["claude-code", "claude-desktop"], "outlook", {"command":"new", "args":[]})
        self.assertEqual(before, [path.read_bytes() for path in self.paths.values()])
