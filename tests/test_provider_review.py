"""Regression checks for the provider handoff. No account, network or captured data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, auth, hx, hx_frames as frames
from exchange_mail.hx_session import inspect_reply
from hx_live_provider.hx_live import LiveSession
from test_hx import binary, document, element, envelope, reply_envelope, text
from test_hx_writes import number


def settings():
    return {"account": "user.test", "tenant": "test", "login_id": "first",
            "client_id": "00000000-0000-4000-8000-000000000001", "scopes": auth.HX_SCOPE}


def summary(key=b"synthetic"):
    return element(0, 49, element(21, 27, binary(key)) + element(0, 51, text("Synthetic"))
                   + element(1, 21, element(21, 27, binary(b"folder")) + number(0, 8, 1)))


def page(records, *, parent=11):
    return hx.HEADER + element(0, 44, element(19, 10, element(19, parent, records)))


def page_summary():
    return page(summary())


class ProviderValidation(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        guard = patch.object(LiveSession, "_load_folders", return_value={})
        guard.start()
        self.addCleanup(guard.stop)
        self.session = LiveSession(settings())
        for obj, attr in ((auth, "session"), (auth, "_token")):
            stub = patch.object(obj, attr, side_effect=AssertionError("unexpected login"))
            stub.start()
            self.addCleanup(stub.stop)
        stub = patch("requests.post", side_effect=AssertionError("unexpected HTTP"))
        stub.start()
        self.addCleanup(stub.stop)

    def test_missing_or_malformed_app_rejected(self):
        for app in (None, "not-an-id"):
            with self.assertRaises(MailError) as err:
                LiveSession(dict(settings(), client_id=app))
            self.assertEqual(err.exception.code, "hx_app_required")

    def test_native_summary_collection_and_recognized_empty(self):
        data = page(summary() + summary(b"two"))
        implicit = hx.HEADER + data[len(hx.HEADER)+2:]
        for encoded in (data, implicit):
            report = inspect_reply(encoded)
            self.assertEqual((report["messages"], report["inbox"]), (2, 2))
        self.assertEqual(inspect_reply(page(b""))["messages"], 0)

    def test_truncation_wrong_path_and_unknown_empty_rejected(self):
        good = page(summary())
        for doc in (good[:-1], good[:-6], good + b"trailing", page(summary(), parent=12),
                    page(element(0, 49, b"")), page(element(0, 50, b"")),
                    hx.HEADER + element(0, 44, b""), page(summary() + element(0, 49, b"\xc3\x05x"))):
            with self.subTest(size=len(doc)), self.assertRaises(MailError):
                inspect_reply(doc)

    def test_mismatched_reply_and_wrong_root_rejected(self):
        for env, doc in ((envelope(2), page(summary())), (envelope(), document())):
            session = LiveSession(settings())
            session._device_number = "fixture"
            reply = frames.pack(reply_envelope(env), doc)
            with patch("hx_live_provider.hx_live._envelope", return_value=envelope()), \
                    patch.object(session, "_send", return_value=reply), self.assertRaises(MailError) as err:
                list(session.initial_documents())
            self.assertEqual(err.exception.code, "hx_reply_mismatch")

    def test_challenge_is_terminal_even_with_body_or_error_only(self):
        env = reply_envelope(envelope(), 16)
        for response in (frames.pack(env, document()), frames._LENGTHS.pack(len(env), 0, len(env)) + env):
            session = LiveSession(settings())
            with patch("hx_live_provider.hx_live._envelope", return_value=envelope()), \
                    patch.object(session, "_send", return_value=response) as send, \
                    self.assertRaises(MailError) as err:
                list(session.initial_documents())
            self.assertEqual(err.exception.code, "hx_policy_required")
            self.assertIsNone(session._device_number)
            send.assert_called_once()

    def test_issued_device_number_is_acknowledged_once(self):
        with TemporaryDirectory() as temp:
            stub = patch.object(LiveSession, "_folder_state",
                                staticmethod(lambda: Path(temp) / "folders.json"))
            stub.start()
            self.addCleanup(stub.stop)
            self._acknowledgement_once()

    def _acknowledgement_once(self):
        session = LiveSession(settings())
        challenged = frames.pack(reply_envelope(envelope(), 16),
                                 hx.HEADER + element(224, 59, element(14, 56, text("first"))))
        acked = frames.pack(reply_envelope(envelope(), 0),
                            hx.HEADER + element(224, 59, element(14, 57, text("second"))))
        enumerated = frames.pack(reply_envelope(envelope()), page_summary())
        with patch("hx_live_provider.hx_live._envelope", return_value=envelope()), \
                patch.object(session, "_send", side_effect=[challenged, acked, enumerated]) as send:
            list(session.initial_documents())
        self.assertEqual(send.call_count, 3)
        self.assertEqual(session._device_number, "second")

    def test_error_only_is_not_an_empty_mailbox(self):
        for status, code in ((0, "invalid_hx_frame"), (8, "hx_service_error")):
            env = reply_envelope(envelope(), status)
            resp = frames._LENGTHS.pack(len(env), 0, len(env)) + env
            with patch("hx_live_provider.hx_live._envelope", return_value=envelope()), \
                    patch.object(self.session, "_send", return_value=resp), self.assertRaises(MailError) as err:
                list(self.session.initial_documents())
            self.assertEqual(err.exception.code, code)


class AccountGuard(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state = patch.multiple(auth, STATE=root, SESSION=root / "session.json")
        state.start()
        self.addCleanup(state.stop)
        auth._save(settings())

    def test_hx_login_reuses_saved_id_and_accepts_explicit_override(self):
        saved = settings()["client_id"]
        auth._save(dict(settings(), tenant="organizations"))
        other = "00000000-0000-4000-8000-000000000002"
        for supplied, expected in ((None, saved), (other, other)):
            with self.subTest(supplied=supplied), patch.object(auth, "_token") as token:
                auth.login(client_id=supplied, hx=True, device=True)
                selected = token.call_args.args[0]
                self.assertEqual(selected["client_id"], expected)
                self.assertEqual(selected["scopes"], auth.HX_SCOPE)
                LiveSession(dict(settings(), **selected))

    def test_every_binding_change_stops_before_token_lookup(self):
        original = LiveSession(auth.session())
        with patch.object(auth, "_token") as token, patch("requests.post") as post:
            for change in ({"account": "other.test"}, {"tenant": "other"}, {"login_id": "second"},
                           {"scopes": ["different"]}, {"client_id": "changed"}):
                auth._save(dict(settings(), **change))
                with self.assertRaises(auth.LoginRequired):
                    original._send(b"", 0)
            token.assert_not_called()
            post.assert_not_called()

    def test_changed_account_during_token_lookup_stops_before_http(self):
        original = LiveSession(auth.session())
        def rotate(*args, **kwargs):
            auth._save(dict(settings(), account="new.test"))
            return "fixture"
        with patch.object(auth, "_token", side_effect=rotate), patch("requests.post") as post:
            with self.assertRaises(auth.LoginRequired):
                original._send(b"", 0)
            post.assert_not_called()

    def test_stale_refresh_cannot_overwrite_login_or_newer_refresh(self):
        for newer in (dict(settings(), login_id="second"), dict(settings(), cache="new")):
            auth._save(settings())
            stale = auth.session()
            auth._save(newer)
            with self.assertRaises(auth.LoginRequired):
                auth._save(dict(stale, cache="stale"), expected=stale)
            self.assertEqual(auth.session(), newer)
