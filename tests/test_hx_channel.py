"""Exercise the complete service frame boundary without network or account data."""
import unittest
from unittest.mock import Mock

from exchange_mail import MailError, hx_frames as frames, hx_wire
from exchange_mail.hx_channel import HxChannel
from test_hx import envelope, element, reply_envelope, transfer, text


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.new = Mock(return_value=envelope())
        self.accept = Mock(return_value=True)
        self.result = transfer(0, b"abcdef")
        self.request = hx_wire.files([b"att"])
        self.post = Mock(return_value=frames.pack(reply_envelope(envelope()), self.result))
        self.channel = HxChannel(envelope=self.new, post=self.post, accept=self.accept)

    def fails(self, code):
        with self.assertRaises(MailError) as caught:
            self.channel(self.request)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn("private", str(caught.exception))

    def test_once_per_request_number(self):
        self.assertEqual(self.channel(self.request), self.result)
        self.new.assert_called_once_with("2.34")
        self.post.assert_called_once_with(frames.request(envelope(), self.request))
        self.accept.assert_called_once_with(reply_envelope(envelope()))
        self.fails("invalid_hx_envelope")
        self.post.assert_called_once()
        self.new.return_value = envelope(2)
        self.post.return_value = frames.pack(reply_envelope(envelope(2)), self.result)
        self.assertEqual(self.channel(self.request), self.result)

    def test_status_and_operation_must_both_match(self):
        self.accept.return_value = None
        self.fails("hx_service_error")
        self.accept.return_value = True
        self.new.return_value = envelope(2)
        self.post.return_value = frames.pack(reply_envelope(envelope(2)), frames.HEADER + element(4, 45, b""))
        self.fails("hx_reply_mismatch")

    def test_mismatched_reply_never_reaches_status_handler(self):
        self.post.return_value = frames.pack(reply_envelope(envelope(2)), self.result)
        self.fails("hx_reply_mismatch")
        self.accept.assert_not_called()

    def test_failed_status_never_reaches_provider_or_application(self):
        for number, status in enumerate((8, 501), 1):
            self.new.return_value = envelope(number)
            reply = reply_envelope(envelope(number), status)
            reply = reply[:-1] + element(255, 12, text("private exception")) + b"\x01"
            if number == 1:
                self.post.return_value = frames.pack(reply, self.result)
            else:
                self.post.return_value = frames._LENGTHS.pack(len(reply), 0, len(reply)) + reply
            self.fails("hx_service_error")
        self.accept.assert_not_called()

    def test_ambiguous_status_is_rejected(self):
        good = reply_envelope(envelope())
        self.assertEqual(frames.service_status(good), 0)
        for invalid in (envelope(), reply_envelope(good),
                        envelope()[:-1] + element(255, 11, text("0")) + b"\x01",
                        good[:-1] + element(255, 12, text("private")) + b"\x01"):
            with self.assertRaises(ValueError):
                frames.service_status(invalid)

    def test_missing_duplicate_malformed_fields(self):
        for damaged in [envelope()[:-1], envelope()[:-1] + element(255, 15, b"\xc2\x01") + b"\x01",
                        frames.ENVELOPE + element(255, 6, b"\xc2\x01") + b"\x01"]:
            self.new.return_value = damaged
            self.fails("invalid_hx_frame")
        self.new.return_value = envelope(1, "search")
        self.fails("invalid_hx_envelope")
        self.post.assert_not_called()

    def test_no_automatic_retry_or_exception_leak(self):
        self.post.side_effect = TimeoutError("private service metadata")
        self.fails("hx_channel_error")
        self.fails("invalid_hx_envelope")
        self.post.assert_called_once()

    def test_unknown_operation_never_dispatched(self):
        self.request = frames.HEADER + element(1, 62, b"")
        self.fails("unsupported_hx_operation")
        self.new.assert_not_called()
        self.post.assert_not_called()
