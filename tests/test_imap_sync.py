"""Synthetic IMAP IDLE, read-only history, and disposable LaunchAgents."""
from contextlib import contextmanager, nullcontext, redirect_stdout
import imaplib
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from exchange_mail import MailError, auth, background, imap_account, imap_sync, mail_provider
from exchange_mail import profiles, sync_service, sync_settings
from exchange_mail.cache import connect
from exchange_mail.imap_client import ImapClient, ImapMailbox
from test_imap_client import IDENTITY, Peer
from test_mail import isolated_keychain


class IdlePeer(Peer):
    advertised = True

    def response(self, code):
        if code == "UIDNEXT":
            return code, [str(self.size*10 + 1).encode()]
        if code in ("HIGHESTMODSEQ", "EXISTS"):
            return code, [str(self.size).encode()]
        return super().response(code)

    def uid(self, command, *args):
        if command == "SEARCH":
            self.calls.append((command, *args))
            assert args[0] == "UID"
            lo, hi = map(int, args[1].split(":"))
            return "OK", [" ".join(str(n) for n in range(10, self.size*10+1, 10) if lo <= n <= hi).encode()]
        return super().uid(command, *args)

    def capability(self):
        return "OK", [b"IMAP4rev1 IDLE" if self.advertised else b"IMAP4rev1"]

    @contextmanager
    def idle(self, duration):
        assert duration <= 1740
        self.size += 1
        yield iter([("EXISTS", [b"5"])])


class SyncTests(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        self.peer = IdlePeer()
        self.client = ImapClient(self.db, IDENTITY, self.peer)
        self.box = self.client.cache
        self.stop = threading.Event()

    def test_legacy_idle_buffered_and_early_events(self):
        # Use the real imaplib parser over a socket pair, never a network port.
        for notification in (b"+ idling\r\n* 2 EXISTS\r\n", b"* 1 FETCH (FLAGS ())\r\n+ idling\r\n"):
            server, sock = socket.socketpair()
            self.addCleanup(server.close)
            self.addCleanup(sock.close)
            server.settimeout(2)
            sock.settimeout(2)
            class Connection(imaplib.IMAP4):
                def _create_socket(self, timeout):
                    return sock

            server.sendall(b"* OK test\r\n")
            def response():
                with server.makefile("rb") as commands:
                    tag = commands.readline().split()[0]
                    server.sendall(b"* CAPABILITY IMAP4rev1 IDLE\r\n"+tag+b" OK done\r\n")
                    line = commands.readline()
                    replies.append(line.split()[1])
                    server.sendall(notification)
                    replies.append(commands.readline().strip())
                    server.sendall(line.split()[0]+b" OK done\r\n")

            replies = []
            worker = threading.Thread(target=response, daemon=True)
            worker.start()
            conn = Connection()
            conn.state = "SELECTED"
            with patch.object(imap_sync, "_RENEW", 1):
                result = imap_sync._idle(conn, self.stop, lambda: None)
            worker.join(2)
            conn.shutdown()
            self.assertEqual(result, "notification")
            self.assertEqual(replies, [b"IDLE", b"DONE"])

    def loop(self, reports, *, attempts=None, push_only=False):
        with patch.object(imap_sync, "connect", side_effect=lambda: connect(self.root)), \
                patch.object(mail_provider, "open_imap", side_effect=attempts,
                             return_value=nullcontext(self.client)), \
                patch.object(self.stop, "wait", return_value=False):
            sync_service.run_loop("live", "inbox", 30, False, reports.append,
                                  self.stop, account=IDENTITY, push_only=push_only, iterations=2)

    def test_push_and_reconnect(self):
        reports = []
        self.loop(reports, attempts=[MailError("outage", code="imap_unavailable"), nullcontext(self.client)])
        self.assertEqual([r["mode"] for r in reports], ["reconnecting", "connecting", "streaming", "streaming"])
        self.assertEqual(reports[-1]["trigger"], "notification")
        self.assertEqual(reports[-1]["entered"], 1)
        self.assertEqual(reports[-1]["pushes"], 1)
        event, = sync_service.changes(self.box)["events"]
        self.assertEqual(event["kind"], "entered")
        self.assertEqual(sync_service.checkpoints(self.box)["latest"], event["seq"])
        self.assertEqual(sync_service.changes(ImapMailbox(self.db, "imap-account:" + "b"*32))["events"], [])
        self.assertNotIn("receipt", str(reports))

    def test_ordinary_listener_recovers_a_silent_arrival(self):
        @contextmanager
        def quiet(duration):
            self.assertLessEqual(duration, 15)
            self.peer.size += 1
            yield iter(())
        self.peer.idle = quiet
        reports = []
        self.loop(reports)
        result = reports[-1]
        self.assertEqual((result["trigger"], result["entered"]), ("counter_change", 1))
        self.assertEqual((result["pushes"], result["polls"], result["counter_checks"]), (0, 0, 1))

    def test_quiet_renewal_reconciles_without_counting_a_push(self):
        @contextmanager
        def quiet(duration):
            self.assertLessEqual(duration, 90)
            self.peer.size += 1
            yield iter(())
        self.peer.idle = quiet
        reports = []
        self.loop(reports, push_only=True)
        result = reports[-1]
        self.assertEqual((result["trigger"], result["entered"]), ("renew", 1))
        self.assertEqual((result["pushes"], result["polls"], result["renewals"]), (0, 0, 1))

    def test_fallback_and_push_only(self):
        self.peer.advertised = False
        reports = []
        self.loop(reports)
        self.assertEqual(reports[-1]["mode"], "polling")
        self.assertEqual(reports[-1]["polls"], 1)
        with self.assertRaises(MailError) as err:
            self.loop([], push_only=True)
        self.assertEqual(err.exception.code, "stream_unavailable")
        with self.assertRaises(MailError) as err:
            self.loop([], attempts=[MailError("sign in", code="login_required")])
        self.assertEqual(err.exception.code, "login_required")

    def test_flag_events_no_inferred_deletes(self):
        with patch.object(mail_provider, "open_imap", return_value=nullcontext(self.client)):
            result = background.sync_now(IDENTITY, db=self.db)
        self.assertTrue(result["baseline"])
        self.peer.flags = b"\\Seen \\Flagged"
        result = imap_sync.refresh(self.client, "inbox")
        self.assertEqual(result["changed"], 4)
        for event in sync_service.changes(self.box)["events"]:
            self.assertFalse(event["was_read"])
            self.assertTrue(event["is_read"])
        self.peer.size = 0
        result = imap_sync.refresh(self.client, "inbox")
        self.assertEqual(result["left_window"], 4)
        self.assertEqual(self.box.status()["messages"], 4)

    def test_history_resumes_after_disconnect_and_picks_up_new_uids(self):
        config = dict(start="2025-12-17", days=7, attachments=True)
        self.assertEqual(imap_sync.progress(self.box, "inbox", config)["state"], "not_started")
        def advance():
            return imap_sync.history(self.client, "inbox", config, self.stop, batch=2)
        result, busy = advance()
        self.assertTrue(busy)
        self.assertEqual((result["bodies"], result["pending"]), (2, 2))
        self.assertIn(("SEARCH", "UID", "1:40", "SINCE", "11-Dec-2025"), self.peer.calls)
        self.client = ImapClient(self.db, IDENTITY, self.peer)
        self.assertEqual(imap_sync.progress(self.box, "inbox", config), result)
        result, busy = advance()
        self.assertFalse(busy)
        self.assertEqual(result["bodies"], 4)
        self.assertEqual(self.box.status()["files"], 4)
        self.peer.size += 1
        result, busy = advance()
        self.assertFalse(busy)
        self.assertIn(("SEARCH", "UID", "41:50", "SINCE", "11-Dec-2025"), self.peer.calls)
        self.assertEqual(result["bodies"], 5)
        self.peer.epoch = b"456"
        result, busy = advance()
        self.assertTrue(busy)
        self.assertEqual(result["bodies"], 2)
        self.assertEqual(self.box.status()["files"], 7)

    def test_summaries_only_and_cancel(self):
        config = dict(after="2025-12-16", before="2025-12-20", summaries_only=True)
        result, busy = imap_sync.history(self.client, "inbox", config, self.stop)
        self.assertFalse(busy)
        self.assertEqual(result["state"], "summaries_scanned")
        self.assertEqual(self.box.status()["bodies"], 0)
        self.assertIn(("SEARCH", "UID", "1:40", "SINCE", "16-Dec-2025", "BEFORE", "20-Dec-2025"), self.peer.calls)
        before = list(self.peer.calls)
        self.stop.set()
        self.assertEqual(imap_sync.history(self.client, "inbox", config, self.stop), (result, False))
        self.assertEqual(self.peer.calls, before)

    def test_background_reuses_one_connection_and_obeys_file_policy(self):
        imap_sync.refresh(self.client, "inbox")
        wake = threading.Event()
        wake.set()
        reports = []
        def report(data):
            reports.append(data)
            if len(reports) == 2:
                self.stop.set()
        config = dict(start="2025-12-17", days=7, attachments=False, folders=["inbox", "archive"])
        with patch.object(imap_sync, "connect", side_effect=lambda: connect(self.root)), \
                patch.object(mail_provider, "open_imap", return_value=nullcontext(self.client)) as connection:
            background.maintain(IDENTITY, config, report, self.stop, wake)
        self.assertEqual(connection.call_count, 1)
        self.assertEqual(set(reports[-1]["history"]), {"inbox", "archive"})
        self.assertFalse(reports[-1]["background_error"])
        self.assertEqual(self.box.status()["bodies"], 8)
        self.assertEqual(self.box.status()["files"], 0)

    def test_stale_window_never_follows_moved_local_id(self):
        imap_sync.refresh(self.client, "inbox")
        scope = self.box.resolve_folder("inbox")
        dest = self.box.resolve_folder("archive")
        local = self.box.search(folder="inbox")[0]["local_id"]
        with self.db:
            self.db.execute("UPDATE messages SET remote_id=?,folder=? WHERE id=?",
                            (f"{dest}:123:40", dest, local))
        self.peer.calls.clear()
        self.assertEqual(imap_sync._recent(self.client, scope, [local], True), 0)
        self.assertEqual(self.peer.calls, [("select", b'"INBOX"')])

    def test_private_named_profile_and_cli_watch_and_mirror(self):
        import mail_cli
        config = {"identity": IDENTITY, "email": "synthetic@example.test", "password": "fixture"}
        def cli(*command):
            out = StringIO()
            with patch.object(sys, "argv", ["mail", "--account", "personal", "--json", *command]), redirect_stdout(out):
                mail_cli.main()
            return [json.loads(row)["result"] for row in out.getvalue().splitlines()]

        with patch.multiple(auth, STATE=self.root, SESSION=self.root/"session.json"), \
                patch.object(imap_account, "load", return_value=config), \
                patch.object(imap_account, "connection", side_effect=lambda *a: nullcontext(self.peer)) as session, \
                patch.object(imap_sync, "connect", side_effect=lambda: connect(self.root)), \
                patch.object(mail_provider, "connect", side_effect=lambda: connect(self.root)), \
                patch.object(sync_settings, "connect", side_effect=lambda: connect(self.root)), \
                patch.object(sync_service, "open_session", side_effect=AssertionError("wrong provider")):
            with profiles.select("personal"):
                auth.STATE.mkdir(parents=True)
                imap_account.path().touch()
                reports = []
                sync_service.run_loop("live", "inbox", 5, False, reports.append, self.stop, iterations=1)
                self.assertEqual(reports[0]["provider"], "yahoo")
                with self.assertRaises(MailError) as e:
                    sync_service.run_loop("live", "inbox", 5, False, reports.append, self.stop,
                                          account="imap-account:"+"b"*32, iterations=1)
                self.assertEqual(e.exception.code, "account_changed")
            self.assertEqual(profiles.active, "default")
            self.assertEqual(cli("watch", "--live", "--iterations", "2")[-1]["trigger"], "notification")
            self.assertEqual(cli("mirror", "--max-requests", "1")[0]["pending"], 4)
            session.reset_mock()
            self.assertEqual(cli("mirror", "--status")[0]["pending"], 4)
            self.assertEqual(cli("daemon", "status")[0]["worker"]["provider"], "yahoo")
            session.assert_not_called()
            self.assertEqual(profiles.active, "default")
            self.assertEqual(auth.STATE, self.root)

    def test_login_job_is_opt_in_and_uses_bound_account(self):
        config = dict(mode="inbox", start="2025-12-17", days=7, folders=["inbox"], attachments=False)
        launch = Mock(return_value=0)
        with patch.multiple(auth, STATE=self.root, SESSION=self.root/"session.json"), \
                patch.dict(os.environ, HOME=str(self.root)), patch.object(sys, "platform", "darwin"), \
                patch.object(sync_settings, "_launchctl", launch), \
                patch.object(imap_account, "load", return_value={"identity": IDENTITY}), \
                patch.object(sync_service, "worker") as run:
            with profiles.select("personal"):
                auth.STATE.mkdir(parents=True)
                imap_account.path().touch()
                label = sync_settings._label()
                self.assertFalse(sync_settings._plist().exists())
                self.assertEqual(sync_settings.health(IDENTITY)["state"], "on_demand")
                launch.assert_not_called()
                sync_settings.apply(IDENTITY, config)
                self.assertEqual(launch.call_count, 1)
                self.assertNotIn("personal", str(sync_settings._job()))
                imap_sync.refresh(self.client, "inbox")
                report = sync_settings.status(IDENTITY, db=self.db)
                self.assertEqual(report["worker"]["provider"], "yahoo")
                self.assertEqual(report["folders"][0]["messages"], 4)
            sync_settings.run(label)
            self.assertEqual(run.call_args.args[0]["account"], IDENTITY)
            with profiles.select("personal"):
                sync_settings.apply(IDENTITY, {})
                self.assertFalse(sync_settings._plist().exists())
