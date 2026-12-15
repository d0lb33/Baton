"""Protect one-shot mailbox writes. Never access the saved session or network."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from exchange_mail import MailError, auth, hx_frames
from hx_live_provider.hx_live import LiveSession
from test_hx import element, envelope, reply_envelope


class LiveWriteGuardTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        guard = patch.object(LiveSession, "_load_folders", return_value={})
        guard.start()
        self.addCleanup(guard.stop)
        self.settings = {"account": "fixture.example", "tenant": "test", "scopes": auth.HX_SCOPE,
                         "client_id": "00000000-0000-4000-8000-000000000001"}
        self.session = LiveSession(self.settings)
        self._mock(auth, "session", return_value=self.settings)
        self.token = self._mock(auth, "_token", return_value="fixture")
        self.bootstrap = self._mock(self.session, "_bootstrap", side_effect=AssertionError("unexpected retry"))

    def _mock(self, obj, name, **kwargs):
        stub = patch.object(obj, name, **kwargs)
        self.addCleanup(stub.stop)
        return stub.start()

    @patch("httpx.Client")
    def test_push_requires_socket_media_type_and_connect_header(self, factory):
        http = factory.return_value.__enter__.return_value
        response = http.stream.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"content-type": "application/httpsocket.wbxml"}
        with self.session._send(b"subscription", 6, streaming=True) as stream:
            self.assertIs(stream, response)
        self.assertEqual(http.stream.call_args.args[0], "POST")
        headers = http.stream.call_args.kwargs["headers"]
        self.assertEqual(headers["Connect"], "GET")
        self.assertEqual(headers["x-longrunning"], "1")
        self.assertNotIn("x-checkpoint", headers)
        response.headers["content-type"] += ".frame"
        with self.assertRaises(MailError) as caught:
            with self.session._send(b"subscription", 6, streaming=True):
                self.fail("A one-shot page cannot start push mode")
        self.assertEqual(caught.exception.code, "stream_unavailable")

    @patch("requests.post")
    def test_http_rejection_never_repeats_writes(self, post):
        post.return_value = SimpleNamespace(status_code=401)
        for page, tag in ((2, 6), (4, 45), (1, 62)):
            with self.subTest(page=page, tag=tag):
                post.reset_mock()
                self.token.reset_mock()
                frame = hx_frames.request(envelope(), hx_frames.HEADER + element(page, tag, b""))
                with self.assertRaises(auth.LoginRequired):
                    self.session.post(frame)
                self.assertEqual(post.call_count, 1)
                self.assertEqual(self.token.call_count, 1)
                self.bootstrap.assert_not_called()

    @patch("requests.post")
    def test_policy_rejection_never_repeats_writes(self, post):
        for page, tag in ((2, 6), (4, 45), (1, 62)):
            with self.subTest(page=page, tag=tag):
                post.reset_mock()
                app = hx_frames.HEADER + element(page, tag, b"")
                frame = hx_frames.request(envelope(), app)
                reply = hx_frames.pack(reply_envelope(envelope(), 16), app)
                post.return_value = SimpleNamespace(status_code=200, content=reply)
                self.assertEqual(self.session.post(frame), reply)
                self.assertEqual(post.call_count, 1)
                self.bootstrap.assert_not_called()
