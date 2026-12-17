"""Handoff tests use isolated host configs, a synthetic job and no account or Keychain."""
import json
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, agents, desktop, profiles, sync_settings as sync
from exchange_mail import desktop_migration as migration
from exchange_mail.installation import LEGACY_RELAY, service_identity


class Upgrade(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = {name:self.root / name for name in agents.HOSTS}
        self.binary = self.root / "Exchange Mail.app/Contents/Resources/bin"
        self.old = dict(command="/opt/homebrew/opt/exchange-mail/bin/" + LEGACY_RELAY,
                        args=["--hx-session", "live"])
        self.plist = self.root / "sync.plist"
        for target, name, value in (
                (migration, "desktop_bin", self.binary), (sync, "desktop_bin", self.binary),
                (agents, "desktop_bin", self.binary), (agents, "_paths", self.paths),
                (profiles, "inventory", ["default"]), (sync, "_plist", self.plist),
                (agents, "_detected", set()), (migration.managed, "current", ("identity","me@example.com")),
                (sync, "settings", {"identity":"identity","days":365}),
                (sync.sync_service, "status", {"running":True})):
            guard = patch.object(target, name, return_value=value)
            guard.start()
            self.addCleanup(guard.stop)
        self.job = sync._job()
        self.job["ProgramArguments"][0] = self.old["command"].removesuffix("-mcp")

    def create(self):
        for host, path in self.paths.items():
            path.write_text(agents._merge(host, "", "outlook", self.old))
        self.plist.write_bytes(plistlib.dumps(self.job))

    def test_baton_homebrew_upgrade(self):
        self.old["command"] = "/opt/homebrew/opt/exchange-mail/bin/baton-mcp"
        self.create()
        self.assertEqual(len(desktop.dispatch(dict(op="upgrade-preview"))["items"]), 4)

    def test_launcher_alias_preserves_worker_and_requires_same_grants(self):
        old = self.old["command"]
        new = dict(self.old, command=str(Path(old).with_name("baton-mcp")))
        self.assertEqual(service_identity(new["command"]), service_identity(old))
        for host in agents.HOSTS:
            config = agents._merge(host, "", "outlook", self.old)
            self.assertEqual(agents._merge(host, config, "outlook", new), config)
            for other in (dict(new, args=["--account", "other"]), dict(new, command="/other/bin/baton-mcp")):
                with self.assertRaises(MailError):
                    agents._merge(host, config, "outlook", other)

    def test_preserve_names_comments_and_permissions(self):
        self.create()
        path = self.paths["codex"]
        path.write_text(path.read_text() + '# hello\n[mcp_servers.other]\ncommand = "unrelated"\n')
        plan = desktop.dispatch(dict(op="upgrade-preview"))
        self.assertEqual(len(plan["items"]), 4)
        with patch.object(sync, "_launchctl", side_effect=[0, 0, 113, 0]) as ctl, patch.object(sync, "apply") as reset:
            desktop.dispatch(dict(op="upgrade-apply", items=plan["items"]))
            reset.assert_not_called()
            self.assertEqual([row.args[0] for row in ctl.call_args_list], ["bootout","print","print","bootstrap"])
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), sync._job())
        self.assertIn('# hello', path.read_text())
        self.assertIn('command = "unrelated"', path.read_text())
        for host, file in self.paths.items():
            entry = migration._servers(host, file.read_text())["outlook"]
            self.assertEqual(entry["command"], str(self.binary / "baton-mcp"))
            self.assertEqual(entry["args"], self.old["args"] + ["--confirmation","desktop"])
        self.assertEqual(migration.preview()["items"], [])
        self.assertTrue(all(row["status"] == "registered" for row in desktop.hosts()))
        desktop.dispatch(dict(op="register", hosts=["codex"]))

    def test_skip_custom_offline_symlink_and_stopped(self):
        self.create()
        with patch.object(sync.sync_service, "status", return_value={"running":False}):
            self.assertIn("sync:default", migration.preview()["skipped"])
        self.plist.write_bytes(plistlib.dumps(dict(self.job, KeepAlive=True)))
        self.paths["codex"].unlink()
        self.paths["codex"].symlink_to(self.paths["claude-code"])
        self.paths["claude-code"].write_text(json.dumps({"mcpServers":{"outlook":dict(self.old, env={"PROFILE":"custom"})}}))
        for args in (["--hx-cache"], ["--hx-session","live","--account","work"], ["--allow-writes"]):
            self.paths["claude-desktop"].write_text(json.dumps({"mcpServers":{"outlook":dict(self.old,args=args)}}))
            self.assertEqual(migration.preview()["items"], [])

    def test_no_stale_overwrite_or_unselected_change(self):
        self.create()
        items = migration.preview()["items"]
        first = self.paths["codex"].read_bytes()
        path = self.paths["claude-code"]
        path.write_text(path.read_text() + " ")
        with self.assertRaises(MailError):
            migration.apply(items)
        self.assertEqual(first, self.paths["codex"].read_bytes())
        migration.apply([items[0]])
        self.assertEqual(len(migration.preview()["items"]), 3)
        self.assertIn(self.old["command"], path.read_text())

    def test_rollback_on_failed_sync_replacement(self):
        self.create()
        before = {p:p.read_bytes() for p in self.root.iterdir()}
        with patch.object(sync, "_launchctl", side_effect=[0, 113, 1, 0, 113, 0]) as ctl:
            with self.assertRaises(MailError):
                migration.apply(migration.preview()["items"])
            self.assertEqual(ctl.call_args.args[0], "bootstrap")
        self.assertEqual(before, {p:p.read_bytes() for p in self.root.iterdir()})
