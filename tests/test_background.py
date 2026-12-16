"""Synthetic mail, temporary LaunchAgents and in-memory Keychain replacements."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
import json
import os
from pathlib import Path
import plistlib
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import mail_cli
from exchange_mail import MailError, auth, background, managed, mcp_server, profiles, read_cache
from exchange_mail import sync_service, sync_settings
from exchange_mail.cache import connect, hx_account, Mailbox
from exchange_mail.hx_client import HxClient
from hx_live_provider.hx_live import directory
from test_hx_client import details
from test_hx_session import Peer, versioned
from test_mail import isolated_keychain, database_text


class Background(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.peer = Peer()
        self.peer.account = "primary"
        self.entry = Mock()
        self.entry.load.return_value = self.peer.open
        self.launch = Mock(return_value=0)
        for guard in (patch.multiple(auth, STATE=self.root, SESSION=self.root / "session.json"),
                      patch.dict(os.environ, HOME=str(self.root), EXCHANGE_MAIL_STATE_DIR=str(self.root)),
                      patch.object(sync_settings, "_launchctl", self.launch),
                      patch.object(sys, "platform", "darwin"),
                      patch("exchange_mail.hx_session.entry_points", return_value=[self.entry]),
                      patch("requests.post", side_effect=AssertionError("unexpected HTTP")),
                      patch.object(background, "connect", side_effect=lambda: connect(self.root)),
                      patch.object(sync_settings, "connect", side_effect=lambda: connect(self.root)),
                      patch.object(mcp_server, "connect", side_effect=lambda: connect(self.root)),
                      patch.object(mail_cli, "connect", side_effect=lambda: connect(self.root))):
            guard.start()
            self.addCleanup(guard.stop)
        self.peer.references = directory.References("primary")
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        self.identity = hx_account("primary")
        self.box = Mailbox(self.db, self.identity)
        self.bridge = mcp_server.AccountBridge()
        self.save("default", "primary")
        managed.share("default", self.identity, ["school"], "read", False, False)

    def save(self, label, identity):
        with profiles.select(label):
            auth._save({"account": identity, "cache": "{}"})

    def cli(self, *args, answers="", tty=True):
        stream = StringIO(answers)
        stream.isatty = lambda: tty
        output = StringIO()
        with patch.object(sys, "argv", ["exchange-mail", *args]), patch.object(sys, "stdin", stream), \
                redirect_stderr(output), redirect_stdout(output):
            mail_cli.main()
        return output.getvalue()

    def call(self, name, **args):
        return self.bridge.call(name, dict(account="school", **args))

    def test_first_signin_default_and_login_job(self):
        auth.SESSION.unlink()
        managed._file().unlink()
        with patch.object(auth, "login", side_effect=lambda *a, **k: self.save("default", "primary")):
            self.cli("setup", answers="\n1\n1\nn\nSchool\n\n\n\ny\n")
        self.assertEqual(sync_settings.describe(self.identity),
                         dict(mode="inbox", days=30, folders=["inbox"], attachments=False))
        path = sync_settings._plist()
        self.assertTrue(path.exists())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        job = plistlib.loads(path.read_bytes())
        self.assertEqual(job["ProgramArguments"][-2:], ["sync-worker", job["Label"]])
        self.assertTrue(job["RunAtLoad"])
        self.assertNotIn("school", str(job))
        self.assertNotIn("primary", str(job))
        self.launch.assert_called_once_with("bootstrap", f"gui/{os.getuid()}", str(path))
        with patch.object(sync_service, "worker") as work:
            self.cli("sync-worker", job["Label"])
            self.assertEqual(work.call_args.args[0]["account"], self.identity)
            self.assertEqual(work.call_args.args[0]["background"]["days"], 30)
        self.cli("sync-settings", "School", answers="1\ny\n")
        self.assertEqual(self.launch.call_args.args[0], "bootout")
        self.assertFalse(path.exists())
        self.assertFalse(sync_settings.settings(self.identity))

    def test_bootstrap_failure_no_orphan_and_cancel(self):
        for answers in ("", "2\n", "2\n2\ny\n\n", "1\n"):
            self.cli("sync-settings", "school", answers=answers)
        self.launch.assert_not_called()
        with self.assertRaises(MailError):
            self.cli("sync-settings", tty=False)
        self.launch.return_value = 1
        with self.assertRaises(MailError):
            self.cli("sync-settings", "school", answers="2\n2\nn\ny\n")
        self.assertFalse(sync_settings._plist().exists())
        self.assertFalse(sync_settings._path().exists())

    def test_extended_archive_default_and_failed_restart_preserves_config(self):
        self.cli("sync-settings", "school", answers="3\n\n\n\ny\n")
        previous = sync_settings.settings(self.identity)
        self.assertEqual(previous["folders"], ["inbox", "sentitems", "drafts", "Archive"])
        original = sync_settings._plist().read_bytes()
        self.launch.reset_mock()
        self.launch.side_effect = [0, 1]
        with self.assertRaises(MailError) as err:
            self.cli("sync-settings", "school", answers="2\n\n\ny\n")
        self.assertEqual(err.exception.code, "sync_start_failed")
        self.assertEqual([c.args[0] for c in self.launch.call_args_list], ["print", "kickstart"])
        self.assertEqual(sync_settings._plist().read_bytes(), original)
        self.assertEqual(sync_settings.settings(self.identity), previous)
        self.launch.side_effect = [0, 0]
        self.cli("sync-settings", "school", answers="3\nsentitems\n\n\ny\n")
        self.assertEqual(sync_settings.settings(self.identity)["folders"], ["inbox", "sentitems"])

    def test_named_profile_isolated_and_disconnect(self):
        self.save("work", "second")
        managed.share("work", hx_account("second"), ["office"], "read", False, False)
        self.cli("sync-settings", "office", answers="3\nSent Items,Drafts,Budget\n5\ny\ny\n")
        with profiles.select("work"):
            config = sync_settings.settings(hx_account("second"))
            self.assertEqual(config["folders"], ["inbox", "Sent Items", "Drafts", "Budget"])
            self.assertTrue(config["attachments"])
            self.assertIsNone(config["days"])
            path = sync_settings._plist()
            self.assertNotIn(b"Budget", sync_settings._path().read_bytes())
            self.assertFalse(sync_settings.settings(self.identity))
        self.assertNotEqual(path, sync_settings._plist())
        self.assertFalse(sync_settings._path().exists())
        self.cli("--account", "work", "manage", "disconnect", answers="y\n")
        self.assertFalse(path.exists())
        self.assertTrue(auth.SESSION.exists())

    def test_mcp_tool_contract_and_fallback(self):
        catalog = {t["name"]: t for t in self.bridge.list_tools()}
        self.assertFalse(catalog["manage_sync"]["annotations"]["readOnlyHint"])
        self.assertEqual(catalog["search_mail"]["inputSchema"]["properties"]["source"]["default"], "auto")
        for tool in ("sync_status", "sync_now", "manage_sync"):
            with self.assertRaises(MailError):
                self.call(tool, attachments=True)
        with patch.object(managed.subprocess, "run", side_effect=OSError):
            result = self.call("manage_sync")["result"]
            self.assertEqual(result["terminal_command"], "exchange-mail sync-settings default")
        self.launch.assert_not_called()
        status = self.call("sync_status")["result"]
        self.assertFalse(status["worker"]["running"])
        self.assertEqual(status["settings"]["mode"], "on_demand")
        self.assertEqual(status["cache"]["payload_bytes"], 0)
        self.assertEqual(self.peer.opened, 0)
        self.assertNotIn("sync_now", [t["name"] for t in mcp_server.MailBridge(offline="cache").list_tools()])

    def test_matching_daemon_and_mcp_status_counts_recent_complete_bodies_only(self):
        self.cli("sync-settings", "school", answers="3\nSent Items,Drafts,Project\n2\ny\ny\n")
        with self.db:
            rows = [dict(body="plain"), dict(body=""), dict(body="part", partial=True),
                    dict(body="short", truncated=True), {}]
            ids = [self.box._store("inbox", dict(id=str(i), **data), full=True)
                   for i, data in enumerate(rows)]
            self.box._store("inbox", dict(id="history", body="private"), full=True)
            self.db.executemany("INSERT INTO sync_windows VALUES(?,?,?,?)", [
                (self.identity, "inbox", json.dumps({i: ["digest", False] for i in ids}), 977),
                (self.identity, "sentitems", "{}", 939),
                (hx_account("other"), "drafts", "{}", 999)])
        worker = dict(identity=self.identity, instance="hidden", running=True, mode="streaming",
                      checked_at=977, bodies=False, pid=1234, history={
                          "inbox": {"state": "recent_bodies"},
                          "Sent Items": {"state": "downloading", "messages": 72, "bodies": 40,
                                         "skipped_hits": 2}})
        with patch.object(sync_service, "status", return_value=worker), patch("time.time", return_value=1000):
            cli = self.cli("--account", "default", "daemon", "status")
            raw = json.loads(self.cli("--json", "daemon", "status"))["result"]
            result = self.call("sync_status")["result"]
        self.assertEqual(cli, result["display"] + "\n")
        self.assertEqual(result, {k: raw[k] for k in result})
        self.assertEqual(raw["pid"], 1234)
        self.assertFalse(raw["bodies"])
        for private in ("hidden", "private", "digest", self.identity):
            self.assertNotIn(private, str(raw))
        for phrase in ("Connected", "Exchange Push", "Extended", "30 days", "Automatic",
                       "2 / 5 bodies cached", "23 seconds ago", "No messages in window",
                       "1 minute ago", "downloading", "40 / 72 bodies", "2 skipped hits", "None"):
            self.assertIn(phrase, cli)
        self.assertEqual(cli.count("Pending"), 2)
        self.assertEqual([(r["name"], r["messages"], r["bodies"]) for r in result["folders"]],
                         [("Inbox", 5, 2), ("Sent Items", 0, 0), ("Drafts", None, None),
                          ("Project", None, None)])
        self.assertEqual(self.peer.opened, 0)

    def test_sync_status_connection_changes_and_errors(self):
        self.cli("sync-settings", "school", answers="3\n\n5\nn\ny\n")
        worker = dict(identity=self.identity, running=True, mode="reconnecting", retry_in=20,
                      error="hx_network_error", background_error={"sentitems": "folder_not_discovered"})
        with patch.object(sync_service, "status", return_value=worker):
            display = self.call("sync_status")["result"]["display"]
            for phrase in ("Reconnecting", "Retry delay 20 seconds", "hx_network_error",
                           "Sent Items · folder_not_discovered", "All available", "On demand"):
                self.assertIn(phrase, display)
            worker.update(mode="polling", interval=30)
            self.assertIn("Polling every 30 seconds", self.cli("daemon", "status"))
            worker.update(running=False)
            self.assertIn("Stopped", self.cli("daemon", "status"))
            worker.update(identity=hx_account("other"), folder="secret")
            display = self.cli("--json", "daemon", "status")
            self.assertIn("account_changed", display)
            self.assertNotIn("secret", display)
            self.assertNotIn("folder_not_discovered", display)

    def test_sync_status_manual_on_demand_and_signed_out(self):
        self.assertIn("On demand", self.cli("daemon", "status"))
        worker = dict(identity=self.identity, running=True, mode="streaming", folder="drafts", bodies=False)
        with patch.object(sync_service, "status", return_value=worker):
            manual = self.call("sync_status")["result"]
            self.assertIn("Manual · summaries only", manual["display"])
            self.assertEqual(manual["folders"][0]["name"], "Drafts")
        auth.SESSION.unlink()
        with patch.object(sync_settings, "connect", side_effect=AssertionError("unexpected cache access")):
            self.assertIn("Stopped", self.cli("daemon", "status"))
        self.assertEqual(self.peer.opened, 0)

    def test_fresh_auto_cache_and_force_refresh(self):
        self.call("sync_now")
        self.assertEqual(self.call("sync_status")["result"]["coverage"]["windows"][0]["scope"], "inbox")
        with patch.object(self.peer, "initial_documents", side_effect=AssertionError("network fetch")):
            data = self.call("list_messages", limit=1, detail="full")
            self.assertEqual(data["source"], "hx-cache")
            ref = data["result"][0]["email_id"]
            self.assertNotIn(ref, database_text(self.db))
            self.assertEqual(self.call("read_message", email_id=ref)["result"]["body"], "Body")
            self.assertEqual(self.call("read_messages", local_ids=[1])["source"], "hx-cache")
        self.assertEqual(self.call("list_messages", limit=1, source="live")["source"], "hx-channel")
        self.assertEqual(self.call("list_messages", limit=5)["source"], "hx-channel")
        with self.db:
            self.db.execute("UPDATE recent_windows SET checked=0")
            self.db.execute("UPDATE recent_details SET checked=0")
        self.assertEqual(self.call("list_messages", limit=1)["source"], "hx-channel")
        self.peer.replies = [details(body="Fresh")]
        self.assertEqual(self.call("read_message", local_id=1, source="live")["result"]["body"], "Fresh")

    def test_cache_excludes_older_rows_and_other_accounts(self):
        self.peer.initial = [details(item=b"old")]
        self.call("sync_now")
        self.peer.initial = [details(item=b"new")]
        self.call("sync_now")
        self.assertEqual(len(self.box.search()), 2)
        self.assertEqual(self.call("list_messages", limit=1)["result"][0]["local_id"], 2)
        other = HxClient(self.db, "other", Mock(), Peer.options)
        self.assertIsNone(read_cache.page(other, "inbox", 1, 0))
        self.assertIsNone(read_cache.body(other.cache, {"local_id": 2}))
        self.assertEqual(self.call("list_changes")["result"]["events"][-1]["kind"], "left_window")
        read_cache.invalidate(self.box)
        self.assertEqual(self.call("list_messages", limit=1)["source"], "hx-channel")

    def test_mixed_reads_fetch_only_missing_bodies(self):
        self.peer.initial = [details(item=b"first"), versioned()]
        self.call("sync_now")
        self.peer.replies = [versioned(full=True)]
        batch = self.call("read_messages", local_ids=[1, 2])
        self.assertEqual([r["body"] for r in batch["result"]], ["Body", "Text"])
        self.assertEqual(self.peer.operations, ["13.31"])
        self.assertEqual(self.call("read_messages", local_ids=[1, 2])["source"], "hx-cache")
        self.peer.initial = [versioned(change=20)]
        self.call("sync_now")
        self.peer.replies = [versioned(full=True, change=20, body="Different")]
        self.assertEqual(self.call("read_message", local_id=2)["result"]["body"], "Different")

    def test_prefetch_body_before_opt_in_file(self):
        client = Mock(cache=self.box)
        with self.db:
            local = self.box._store("inbox", dict(id="fixture", has_attachments=True))
        client.read.return_value = dict(body="Hello", attachments=[dict(id="file")])
        background._prefetch(client, [local], False, threading.Event())
        client.cache_files.assert_not_called()
        background._prefetch(client, [local], True, threading.Event())
        client.cache_files.assert_called_once_with(local, ["file"])

    def test_bounds_start_and_catch_up(self):
        config = dict(start="2026-01-01", days=7)
        self.assertEqual(background._bounds(config, date(2026, 1, 4)), ("2025-12-26", "2026-01-02", "2026-01-05"))
        self.assertEqual(background._bounds(dict(config, days=None), date(2026, 1, 4))[0], "")

    def test_background_waits_for_baseline_and_recovers_per_folder(self):
        stop, wake = threading.Event(), threading.Event()
        wake.set()
        events = []
        def report(data):
            events.append(data)
            if len(events) == 3:
                stop.set()
        config = dict(folders=["inbox", "sentitems", "drafts"])
        with patch.object(background, "refresh", side_effect=[MailError("bad", code="invalid_folder"), {}]) as fetch, \
                patch.object(background, "_step", return_value=({"state": "finished"}, False)):
            background.maintain(self.identity, config, report, stop, wake)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(events[-1]["background_error"], {"sentitems": "invalid_folder"})
        self.assertEqual(set(events[-1]["history"]), {"drafts", "inbox"})

    def test_recent_window_search_only_if_dates_and_bodies_covered(self):
        with self.db:
            ids = [self.box._store("inbox", dict(id=day, subject="Invoice", body="Complete",
                                                received=day + "T12:00:00Z"), full=True)
                   for day in ("2026-01-01", "2026-01-05")]
        read_cache.remember_window(self.box, "inbox", ids)
        client = HxClient(self.db, "primary", Mock(), Peer.options, operations={"32.36"})
        args = dict(folder="inbox", subject="Invoice", limit=10, offset=0, received_after="2026-01-03")
        source, rows = client.query_mail("auto", **args)
        self.assertEqual(source, "hx-cache")
        self.assertTrue(client.search_coverage["window_only"])
        self.assertEqual([row["local_id"] for row in rows], [ids[1]])
        for opts in (dict(subject="no match"), dict(received_after="2025-01-02"), dict(offset=2)):
            self.assertIsNone(read_cache.search(client, dict(args, **opts)))
        with self.db:
            self.db.execute("UPDATE messages SET details=NULL WHERE id=?", (ids[1],))
        self.assertIsNone(read_cache.search(client, args))
        client._exchange.assert_not_called()

    def test_background_refresh_body_and_status_without_network(self):
        self.peer.initial = [versioned()]
        self.call("sync_now")
        self.peer.replies = [versioned(full=True)]
        with patch.object(background, "_history", return_value=({}, False)):
            background._step(self.db, self.identity, "inbox", dict(attachments=False), threading.Event())
        self.assertEqual(self.call("read_message", local_id=1)["source"], "hx-cache")
        self.assertEqual(self.peer.operations, ["13.31"])
        self.assertEqual(self.call("sync_status")["result"]["cache"]["bodies"], 1)
        sync_service._write(auth.STATE / "sync-status.json", dict(identity="wrong", history={"private": {}}))
        status = self.call("sync_status")["result"]["worker"]
        self.assertEqual(status["error"], "account_changed")
        self.assertNotIn("history", status)

    def test_restart_reuses_exact_saved_job_and_rejects_foreign_launcher(self):
        with self.assertRaises(MailError):
            self.cli("daemon", "restart")
        self.cli("sync-settings", "school", answers="3\n\n\n\ny\n")
        saved = sync_settings._path().read_bytes()
        self.launch.reset_mock()
        self.assertTrue(json.loads(self.cli("--json", "daemon", "restart"))["result"]["restart_requested"])
        self.assertEqual(self.launch.call_args.args[:2], ("kickstart", "-k"))
        self.assertEqual(sync_settings._path().read_bytes(), saved)
        self.launch.side_effect = [1, 0]
        self.cli("daemon", "restart")
        self.assertEqual(self.launch.call_args.args[0], "bootstrap")
        sync_settings._plist().write_bytes(plistlib.dumps(dict(sync_settings._job(), ProgramArguments=["other"])))
        self.launch.reset_mock()
        with self.assertRaises(MailError):
            self.cli("daemon", "restart")
        self.launch.assert_not_called()

    def test_doctor_and_cached_results_warn_per_profile_without_refresh(self):
        from exchange_mail import service
        self.cli("sync-settings", "school", answers="3\n\n\n\ny\n")
        self.save("other", "second")
        managed.share("other", hx_account("second"), [], "read", False, False)
        sync_service._write(auth.STATE / "sync-status.json", dict(identity=self.identity, running=True,
                            checked_at=1234, error="hx_reply_mismatch", instance="hidden"))
        with patch.object(service, "manage", return_value=dict(running=False, clients=0,
                          supervisor="local", socket="test", version_match=None)):
            info = json.loads(self.cli("--json", "doctor"))
            self.assertEqual([r["state"] for r in info["background_sync"]], ["stopped", "on_demand"])
            self.assertIn("hx_reply_mismatch", self.cli("doctor"))
        rows = self.bridge.call("list_accounts", {})["result"]["accounts"]
        self.assertTrue(rows[0]["sync_warning"]["stale"])
        self.assertNotIn("sync_warning", rows[1])
        self.peer.supported_operations = {"32.36", "13.31", "0.44"}
        result = self.call("search_mail", source="local", query="missing")
        self.assertEqual(result["sync_warning"]["state"], "stopped")
        self.assertEqual(result["source"], "hx-cache")
        self.assertNotIn("hidden", str(info) + str(result))
        self.assertNotIn(self.identity, str(info) + str(result))
        self.assertEqual(self.peer.operations, [])
        live = self.call("list_messages", source="live", include_replies=False)
        self.assertNotIn("sync_warning", live)

    def test_quiet_push_polling_and_stale_extra_folders(self):
        from exchange_mail.sync_report import health
        config = dict(mode="extended", folders=["inbox", "Archive"])
        state = dict(mode="streaming", running=True, started=1, checked_at=100, folder_checked={"Archive": 990})
        self.assertEqual(health(config, state, 980)["state"], "healthy")
        self.assertEqual(health(config, state, 1000)["state"], "stale")
        self.assertEqual(health(config, dict(state, checked_at=999, folder_checked={}), 1000)["stale_folders"], 1)
        self.assertEqual(health(config, dict(state, background_error={"Archive": "timeout"}), 200)["state"], "degraded")
        self.assertEqual(health(config, dict(state, mode="polling", interval=30), 221)["state"], "stale")
        self.assertEqual(health(config, dict(state, mode="polling", interval=60), 221)["state"], "healthy")
        self.assertEqual(health(config, dict(state, mode="reconnecting"), 110)["state"], "reconnecting")
        self.assertFalse(health(dict(mode="on_demand"), {}, 9999)["stale"])

    def test_recent_arrivals_cannot_starve_historical_queue(self):
        self.call("sync_now")
        with patch.object(background, "_prefetch", return_value=4), \
                patch.object(background, "_history", return_value=({"state": "downloading"}, True)) as history:
            result, busy = background._step(self.db, self.identity, "inbox", dict(attachments=False), threading.Event())
        self.assertTrue(busy)
        self.assertEqual(result["state"], "downloading")
        self.assertEqual(history.call_args.kwargs["max_requests"], 1)
