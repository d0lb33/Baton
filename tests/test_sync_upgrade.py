"""Upgrade tests use private disposable launchers, synthetic checkpoints and no mail."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from exchange_mail import auth, credentials, profiles, storage, sync_service, sync_settings
from exchange_mail.cache import hx_account
from exchange_mail.installation import LauncherWatch

ROOT = Path(__file__).resolve().parents[1]

# A real background worker with a quiet push stream. The new executable
# must find its saved profile and the previous worker's committed checkpoint.
LAUNCHER = r'''
import os, sys
from pathlib import Path
sys.path.insert(0, SOURCE)
from exchange_mail import auth, background, credentials, profiles, sync_service, sync_settings
from exchange_mail.cache import connect
sys.prefix = str(Path(__file__).resolve().parents[1])
sync_service.__version__ = VERSION
if VERSION == "0.6.1":
    sync_settings.LauncherWatch = lambda *a, **kw: None
credentials.cache_key = lambda root, create: bytes(32)
auth.session = lambda: {"account": "synthetic"}
def quiet(provider, folder, interval, bodies, report, stop, **kw):
    report(dict(mode="streaming", checked_at=100))
    stop.wait(90)

def maintain(identity, config, report, stop, wake):
    import json
    from contextlib import closing
    key = (identity, "inbox", config["start"], config["days"])
    with closing(connect(auth.STATE)) as db, db:
        before = db.execute("SELECT until_day FROM sync_backfill WHERE account=? AND scope=? AND anchor=? AND days=?",
                            key).fetchone()
        db.execute("INSERT OR REPLACE INTO sync_backfill VALUES(?,?,?,?,?,?)",
                   (*key, "2026-01-01", "2026-01-31"))
    with (auth.STATE / "observed").open("a") as log:
        log.write(json.dumps([VERSION, profiles.active, before[0] if before else None, os.getpid()]) + "\n")
    stop.wait(90)

sync_service.run_loop = quiet
background.maintain = maintain
assert sys.argv[1] == "sync-worker"
sync_settings.run(sys.argv[2])
'''


class Upgrade(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.state = self.root / "state"
        self.opt = self.root / "opt"
        self.command = self.opt / "bin/exchange-mail"
        self.old = self.install("0.6.1")
        self.opt.symlink_to(self.old)
        stack.enter_context(patch.multiple(auth, STATE=self.state, SESSION=self.state / "session.json"))
        stack.enter_context(patch.dict(os.environ, HOME=str(self.root), EXCHANGE_MAIL_STATE_DIR=str(self.state)))
        stack.enter_context(patch.object(sys, "prefix", str(self.old)))
        stack.enter_context(patch.object(credentials, "cache_key", return_value=bytes(32)))
        with profiles.select("work"):
            self.profile = auth.STATE
            self.profile.mkdir(parents=True)
            auth.SESSION.touch()
            self.plist = sync_settings._plist()
            self.plist.parent.mkdir(parents=True)
            self.job = sync_settings._job()
            self.label = self.job["Label"]
            self.target = f"gui/{os.getuid()}/{self.label}"
            self.plist.write_bytes(plistlib.dumps(self.job))
            self.config = sync_settings._path()
            storage.write_json(self.config, dict(identity=hx_account("synthetic"), start="2026-01-30",
                                                 days=30, folders=["inbox"], mode="inbox", attachments=False))

    def install(self, version):
        prefix = self.root / version / "libexec"
        (prefix / "bin").mkdir(parents=True)
        (prefix / "homebrew-install").write_text(str(self.command) + "-mcp")
        exe = prefix / "bin/exchange-mail"
        exe.write_text(f"#!{sys.executable} -I\nSOURCE={str(ROOT)!r}\nVERSION={version!r}\n" + LAUNCHER)
        exe.chmod(0o700)
        return prefix

    def switch(self, prefix):
        link = self.root / "new"
        link.symlink_to(prefix)
        link.replace(self.opt)

    def test_only_running_matching_legacy_job_reloads(self):
        with patch.object(sys, "platform", "darwin"):
            jobs = sync_settings.installed_jobs()
        self.assertEqual(jobs, [(self.profile, self.plist, self.job)])
        self.assertEqual(profiles.active, "default")
        current = dict(pid=42, instance="active", running=True)
        output = (f"state = running\nprogram = {self.command}\narguments = {{\n"
                  f"{self.command}\nsync-worker\n{self.label}\n}}\npid = 42\n")
        with patch.object(sync_settings.subprocess, "run", return_value=Mock(returncode=0, stdout=output)) as inspect, \
                patch.object(sync_settings, "_launchctl", return_value=0) as action:
            def check(expected, **changes):
                action.reset_mock()
                sync_service._write(self.profile / "sync-status.json", dict(current, **changes))
                sync_settings.reload_legacy(jobs)
                if expected:
                    action.assert_called_once_with("kickstart", "-k", self.target)
                else:
                    action.assert_not_called()
            check(True)
            check(True, version="0.6.1")
            check(False, version="0.6.2")
            check(False, version="1.0.0")
            check(False, running=False)
            check(False, pid=43)
            inspect.return_value.stdout = output.replace("state = running", "state = not running")
            check(False)
            inspect.return_value.stdout = output.replace(str(self.command), "/other/exchange-mail")
            check(False)
            inspect.return_value.stdout = output
            sync_service._write(self.profile / "sync-stop.json", dict(instance="active"))
            check(False)
            self.plist.write_bytes(plistlib.dumps(dict(self.job, ProgramArguments=["other"])))
            check(False, instance="another")

    def test_explicit_stop_takes_precedence_over_upgrade(self):
        def stop_while_draining(identity, config, report, stop, wake):
            stop.wait(5)
            sync_service._write(self.state / "sync-stop.json", dict(instance="target"))
        with patch.object(sync_service.signal, "signal"), \
                patch.object(sync_service, "run_loop", side_effect=lambda *a, **kw: a[5].wait(5)), \
                patch("exchange_mail.background.maintain", side_effect=stop_while_draining):
            result = sync_service.worker(dict(account="fake", background={"mode": "inbox"}, instance="target",
                provider="live", folder="inbox", interval=30, bodies=False, push_only=False), watch=Mock())
        self.assertIsNone(result)
        self.assertEqual(sync_service.status(self.state)["mode"], "stopped")

    def test_missing_opt_during_startup_and_rollback(self):
        self.opt.unlink()
        watch = LauncherWatch(self.command, original=self.old / "bin/exchange-mail")
        self.assertFalse(watch.changed())
        self.switch(self.old)
        self.assertFalse(watch.changed())
        self.switch(self.install("0.6.2"))
        self.assertFalse(watch.changed())
        self.switch(self.old)
        self.assertFalse(watch.changed())
        self.assertFalse(watch.changed())

    def wait_for(self, version):
        path = self.profile / "observed"
        for _ in range(150):
            if path.exists():
                rows = [json.loads(line) for line in path.read_text().splitlines()]
                if rows and rows[-1][0] == version:
                    return rows
            time.sleep(.1)
        self.fail("No observation from " + version)

    def test_running_worker_reexecutes_once_and_preserves_history(self):
        self.switch(self.install("0.6.2"))
        saved = self.config.read_bytes()
        proc = subprocess.Popen(self.job["ProgramArguments"], cwd=self.root)
        try:
            self.wait_for("0.6.2")
            self.switch(self.install("0.6.3"))
            rows = self.wait_for("0.6.3")
            self.assertEqual(rows, [["0.6.2", "work", None, proc.pid],
                                    ["0.6.3", "work", "2026-01-31", proc.pid]])
            self.assertEqual(self.config.read_bytes(), saved)
            self.assertEqual(sync_service.status(self.profile)["version"], "0.6.3")
        finally:
            proc.terminate()
            proc.wait(timeout=10)
        self.assertEqual(proc.returncode, 0)

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("EXCHANGE_MAIL_TEST_LAUNCHD") == "1",
                         "opt-in macOS LaunchAgent smoke test")
    def test_running_legacy_launchagent_migrates(self):
        self.job["ThrottleInterval"] = 2
        self.plist.write_bytes(plistlib.dumps(self.job))
        domain = "gui/" + str(os.getuid())
        subprocess.run(["/bin/launchctl", "bootstrap", domain, str(self.plist)], check=True)
        try:
            self.wait_for("0.6.1")
            self.switch(self.install("0.6.2"))
            # Boot the upgraded MCP worker with an isolated socket. It should
            # discover and migrate the legacy job before any tool is called.
            from exchange_mail import mcp_worker, service

            async def startup():
                worker = mcp_worker.Worker(on_demand=True)
                task = asyncio.create_task(worker.serve())
                try:
                    return await asyncio.to_thread(self.wait_for, "0.6.2")
                finally:
                    worker.action = "stop"
                    await task

            with patch.object(service, "BREW", True), patch.object(service, "SOCKET", self.root / "test.sock"), \
                    patch.object(sync_settings, "_job", return_value=self.job):
                rows = asyncio.run(startup())
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0][-1], rows[1][-1])
            self.assertEqual(rows[1][1:3], ["work", "2026-01-31"])
        finally:
            subprocess.run(["/bin/launchctl", "bootout", self.target], check=True)

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("EXCHANGE_MAIL_TEST_LAUNCHD") == "1",
                         "opt-in macOS desktop migration smoke test")
    def test_desktop_handoff_preserves_running_job_history_and_settings(self):
        from exchange_mail import desktop_migration as migration
        binary = self.install("1.0.0b4") / "bin"
        saved = self.config.read_bytes()
        subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(self.plist)], check=True)
        try:
            self.wait_for("0.6.1")
            with patch.object(migration, "desktop_bin", return_value=binary), \
                    patch.object(migration.agents, "desktop_bin", return_value=binary), \
                    patch.object(migration.agents, "_paths", return_value={}), \
                    patch.object(sync_settings, "desktop_bin", return_value=binary), \
                    patch.object(migration.managed, "current", return_value=(hx_account("synthetic"), None)), \
                    patch.object(migration, "_brew", side_effect=lambda cmd, tool: cmd == str(self.command)):
                plan = migration.preview()
                self.assertEqual([item["name"] for item in plan["items"]], ["sync:work"])
                migration.apply(plan["items"])
                self.assertEqual(migration.preview()["items"], [])
            rows = self.wait_for("1.0.0b4")
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1][1:3], ["work", "2026-01-31"])
            self.assertEqual(self.config.read_bytes(), saved)
        finally:
            subprocess.run(["/bin/launchctl", "bootout", self.target], check=False)
