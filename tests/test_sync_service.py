"""Read-only sync checkpoints, transport fallback and stream decoding."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from exchange_mail import MailError, hx_frames as frames, sync_service as sync
from exchange_mail.cache import Mailbox, connect, hx_account
from hx_live_provider.hx_live.stream import events, move_hint
from test_hx import binary, element, envelope, reply_envelope


class SyncTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.box = Mailbox(self.db, hx_account("one"))
        self.client = Mock(cache=self.box, confirmed_moves={})
        self.client.summary_versions.return_value = {1: b"initial"}

    def test_cursor_restart_and_isolation(self):
        self.assertTrue(sync.record(self.client, "inbox")["baseline"])
        self.client.summary_versions.return_value = {1: b"changed", 2: b"new"}
        sync.record(self.client, "inbox")
        self.client.summary_versions.return_value = {2: b"new"}
        with connect(self.path) as db:
            self.client.cache = Mailbox(db, self.box.account)
            self.assertEqual(sync.record(self.client, "inbox")["left_window"], 1)
            sync.record(self.client, "inbox")
        db.close()
        page = sync.changes(self.box, limit=2)
        self.assertTrue(page["more"])
        self.assertEqual([e["kind"] for e in page["events"]], ["entered", "changed"])
        rest = sync.changes(self.box, after=page["next_cursor"])
        self.assertFalse(rest["more"])
        self.assertEqual(rest["events"][0]["kind"], "left_window")
        self.assertEqual(sync.changes(Mailbox(self.db, hx_account("two")))["events"], [])
        for invalid in ({"after": -1}, {"limit": 501}, {"after": True}):
            with self.assertRaises(MailError):
                sync.changes(self.box, **invalid)

    def test_poll_fallback_and_recovery(self):
        stop = Mock()
        stop.is_set.return_value = stop.wait.return_value = False
        self.client.notifications.return_value = iter([])
        reports = []
        failure = MailError("offline", code="hx_network_error")
        with patch.object(sync, "connect", side_effect=lambda: connect(self.path)), \
             patch.object(sync, "open_session", side_effect=[failure, nullcontext(self.client)]) as open_:
            sync.run_loop("test", "inbox", 3, False, reports.append, stop,
                          iterations=3, account=self.box.account)
        self.assertEqual([r["mode"] for r in reports],
                         ["reconnecting", "connecting", "polling", "polling", "polling"])
        self.assertEqual(reports[-1]["polls"], 2)
        self.assertEqual(open_.call_args.kwargs["expected_account"], self.box.account)
        self.assertEqual(self.client.refresh_window.call_count, 2)
        self.client.read.assert_not_called()

    def test_event_details_survive_subsequent_changes(self):
        def update(state):
            with self.db:
                local = self.box._store("inbox", dict(id="fixture", is_read=state))
            self.client.summary_versions.return_value = {local: bytes([state])}
            sync.record(self.client, "inbox")
            return local

        local = update(False)
        update(True)
        update(False)
        self.client.summary_versions.return_value = {}
        self.client.confirmed_moves[local] = "folder-id"
        sync.record(self.client, "inbox")
        a, b, c = sync.changes(self.box)["events"]
        self.assertEqual((a["was_read"], a["is_read"]), (False, True))
        self.assertEqual((b["was_read"], b["is_read"]), (True, False))
        self.assertEqual(c["to_folder_id"], "folder-id")

    def test_move_hint_requires_unambiguous_folder_pair(self):
        def batch(*folders):
            updates = b"".join(element(1, 43, element(21, 27, binary(k))) for k in folders)
            removal = element(1, 44, element(21, 27, binary(b"message")))
            return frames.HEADER + element(4, 28, element(1, 25, element(1, 28, updates + removal)))
        self.assertEqual(move_hint(batch(b"a", b"b"), b"a"), ({b"message"}, b"b"))
        for target in (batch(b"a"), batch(b"a", b"b", b"c"), batch(b"b", b"c")):
            self.assertIsNone(move_hint(target, b"a"))

    def test_push_only_cannot_fall_back(self):
        stop = Mock()
        stop.is_set.return_value = False
        self.client.notifications.side_effect = MailError("Unavailable", code="stream_unavailable")
        with patch.object(sync, "connect", side_effect=lambda: connect(self.path)), \
             patch.object(sync, "open_session", return_value=nullcontext(self.client)), \
             self.assertRaises(MailError) as caught:
            sync.run_loop("test", "inbox", 3, False, Mock(), stop, push_only=True)
        self.assertEqual(caught.exception.code, "stream_unavailable")
        stop.wait.assert_not_called()
        self.client.refresh_window.assert_not_called()

    def test_push_only_reconnect_and_reconcile(self):
        stop = Mock()
        stop.is_set.return_value = stop.wait.return_value = False
        self.client.notifications.side_effect = [iter(["0.44"]), iter(["0.44", "4.28"])]
        reports = []
        with patch.object(sync, "connect", side_effect=lambda: connect(self.path)), \
             patch.object(sync, "open_session", side_effect=lambda *a, **kw: nullcontext(self.client)):
            sync.run_loop("test", "inbox", 3, False, reports.append, stop, iterations=5, push_only=True)
        self.assertEqual([r["mode"] for r in reports],
                         ["connecting", "streaming", "reconnecting", "connecting", "streaming", "streaming"])
        self.assertEqual(reports[-1]["trigger"], "notification")
        self.assertEqual(reports[-1]["connections"], 2)
        self.assertEqual(reports[-1]["pushes"], 1)
        self.assertEqual(reports[-1]["polls"], 0)
        stop.wait.assert_called_once_with(2)

    def test_control_then_correlated_page_then_unsolicited_update(self):
        env = reply_envelope(envelope(7))
        expected = frames.correlation(env)
        opening = env.replace(element(255, 7, b"\xc2\x01"), element(255, 7, b"\xc2\x00"))
        request = frames.correlation(opening)
        self.assertNotEqual(request, expected)
        control = frames._START + frames._LENGTHS.pack(len(env), 0, len(env)) + env + frames._END
        initial = frames.request(opening, frames.HEADER + element(0, 44, b""))
        def notification(number):
            reply = opening.replace(element(255, 15, b"\xc2\x07"), element(255, 15, bytes([194, number])))
            return frames.request(reply, frames.HEADER + element(4, 28, b""))
        self.assertEqual(list(events([control + initial, notification(0)], request)), ["0.44", "4.28"])
        for raw in (control + notification(0), initial + notification(9), initial + notification(7)):
            with self.assertRaises(MailError):
                list(events([raw], request))

    def test_worker_ownership_and_stale_status(self):
        sync._write(self.path / "sync-status.json", {"running": True, "mode": "polling"})
        self.assertFalse(sync.status(self.path)["running"])
        with sync._lock(self.path) as owned:
            self.assertTrue(owned)
            self.assertTrue(sync.status(self.path)["running"])
            with sync._lock(self.path) as duplicate:
                self.assertFalse(duplicate)
        self.assertEqual(sync.status(self.path)["mode"], "stopped")

    def test_stream_fragmentation_and_validation(self):
        env = reply_envelope(envelope())
        expected = frames.correlation(env)
        doc = frames.HEADER + element(0, 44, b"")
        ping = frames._START + frames._LENGTHS.pack(len(env), 0, len(env)) + env + frames._END
        frame = frames.request(env, doc)
        raw = ping + frame + frame
        self.assertEqual(list(events((raw[i:i+1] for i in range(len(raw))), expected)), ["0.44"] * 2)
        with self.assertRaises(ValueError):
            list(events([frame[:-1]], expected))
        with self.assertRaises(MailError) as caught:
            list(events([frames.pack(env, doc)], expected))
        self.assertEqual(caught.exception.code, "stream_unavailable")
        with self.assertRaises(MailError):
            list(events([frame], frames.correlation(envelope(2))))

    def test_mismatch_reopens_before_recording_a_new_window(self):
        stop = Mock()
        stop.is_set.return_value = stop.wait.return_value = False
        self.client.notifications.side_effect = [iter(["0.44", "4.28"]), iter(["0.44"])]
        self.client.refresh_window.side_effect = [None, MailError("bad", code="hx_reply_mismatch"), None]
        self.client.summary_versions.side_effect = [{1: b"a"}, {1: b"a"}, {2: b"b"}, {2: b"b"}]
        reports = []
        with patch.object(sync, "connect", side_effect=lambda: connect(self.path)), \
                patch.object(sync, "open_session", side_effect=lambda *a, **kw: nullcontext(self.client)) as opened:
            sync.run_loop("test", "inbox", 30, False, reports.append, stop, iterations=4, account=self.box.account)
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(opened.call_args.kwargs["expected_account"], self.box.account)
        stop.wait.assert_called_once_with(2)
        self.assertEqual(reports[2]["error"], "hx_reply_mismatch")
        self.assertEqual(reports[-1]["connections"], 2)
        self.assertEqual(reports[-1]["mode"], "streaming")
        self.assertEqual([r["kind"] for r in sync.changes(self.box)["events"]], ["entered", "left_window"])

    def test_repeated_mismatches_back_off_without_accepting_reply(self):
        stop = Mock()
        stop.is_set.return_value = stop.wait.return_value = False
        with patch.object(sync, "connect", side_effect=lambda: connect(self.path)), \
                patch.object(sync, "open_session", side_effect=MailError("bad", code="hx_reply_mismatch")), \
                self.assertRaises(MailError):
            sync.run_loop("test", "inbox", 30, False, Mock(), stop, iterations=3)
        self.assertEqual([call.args[0] for call in stop.wait.call_args_list], [2, 4])
        self.assertEqual(sync.checkpoints(self.box)["windows"], [])

    def _worker(self, watch, helper):
        with patch.object(sync.auth, "STATE", self.path), patch.object(sync.signal, "signal"), \
                patch.object(sync, "run_loop", side_effect=watch), \
                patch("exchange_mail.background.maintain", side_effect=helper):
            sync.worker(dict(provider="live", account=self.box.account, folder="inbox", interval=30,
                             bodies=False, push_only=False, instance="fixture", background={"folders": ["inbox"]}))

    @staticmethod
    def _idle_helper(account, config, report, stop, wake):
        stop.wait(2)

    def test_unexpected_errors_request_launchd_recovery(self):
        for failure in (MailError("bad", code="hx_reply_mismatch"), RuntimeError("private")):
            with self.assertRaises(MailError) as result:
                self._worker(failure, self._idle_helper)
            self.assertEqual(result.exception.code, "worker_error")
            status = sync.status(self.path)
            self.assertFalse(status["running"])
            self.assertNotIn("private", str(status))
        with self.assertRaises(MailError):
            self._worker(lambda *args, **kwargs: args[5].wait(2), RuntimeError("helper failed"))
        self.assertEqual(sync.status(self.path)["error"], "worker_error")

    def test_login_required_and_stop_during_backoff_do_not_restart(self):
        self._worker(sync.auth.LoginRequired("expired"), self._idle_helper)
        self.assertEqual(sync.status(self.path)["error"], "login_required")
        self._worker(MailError("denied", code="hx_access_denied"), self._idle_helper)
        self.assertEqual(sync.status(self.path)["error"], "hx_access_denied")

        def shutdown(provider, folder, interval, bodies, report, stop, **kw):
            report({"error": "hx_network_error", "mode": "reconnecting"})
            stop.set()
        self._worker(shutdown, self._idle_helper)
        self.assertFalse(sync.status(self.path)["running"])
