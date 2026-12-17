"""Synthetic Outlook calendar diagnostic tests. No real credentials or local reports."""
import gzip
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from capture import calendar_shape as diag
from exchange_mail import hx_frames as frames
from test_hx import binary, element, envelope, reply_envelope, text
from test_hx_writes import number


LOW = 630000000000000000
HIGH = LOW + 30 * diag.DAY
ADDRESS = "private@example.org"


def query():
    fields = number(5, 35, LOW) + number(5, 46, HIGH) + element(102, 12, text(ADDRESS))
    return frames.HEADER + element(91, 17, fields)


def reply(*items, address=ADDRESS.upper()):
    fields = element(5, 50, text(address)) + b"".join(element(112, 23, item) for item in items)
    return frames.HEADER + element(91, 17, element(91, 26, fields))


def exchange():
    host = "outlook.office365.com"
    request = SimpleNamespace(host=host, path="/private/HxService/ServiceChannel.hxs?private",
                              headers={"x-commandid": "20338", "content-encoding": "gzip"},
                              raw_content=gzip.compress(frames.request(envelope(family="fetch"), query())))
    response = SimpleNamespace(status_code=200, headers={}, raw_content=None)
    return SimpleNamespace(client_conn=SimpleNamespace(sni=host), request=request, response=response, metadata={})


class CalendarDiagnostic(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        log = patch.multiple(diag, report=self.out, remaining=2000, routes=diag.Counter())
        log.start()
        self.addCleanup(log.stop)

    def rows(self):
        raw = self.out.getvalue()
        for private in ("private", "example.org", str(LOW), str(HIGH)):
            self.assertNotIn(private, raw.lower())
        return list(map(json.loads, raw.splitlines()))

    def test_streamed_range_and_redaction(self):
        flow = exchange()
        diag.request(flow)
        flow.response.headers["content-encoding"] = "gzip"
        diag.responseheaders(flow)
        item = (number(5, 35, LOW - 1) + number(5, 46, LOW + 1)
                + element(7, 15, text("private subject")) + element(6, 59, binary(b"private")))
        frame = frames.pack(reply_envelope(envelope(family="fetch")), reply(item, item))
        raw = gzip.compress(frames._START + frame + frames._END)
        for i in range(0, len(raw), 7):
            chunk = raw[i:i + 7]
            self.assertEqual(flow.response.stream(chunk), chunk)
        diag.response(flow)
        request, result = self.rows()
        self.assertEqual(flow.metadata, {"calendar_shape": request["n"]})
        self.assertEqual(request["transport"], "hx")
        self.assertEqual(request["n"], result["n"])
        self.assertEqual(result["tags"][diag.ITEM], 2)
        self.assertEqual(result["range"], dict(target_matches=True, whole_days=30,
                                               intervals={"overlapping": 2}))

    def test_interval_fields_cannot_cross_record_boundaries(self):
        data = reply(number(5, 35, LOW), number(5, 46, HIGH),
                     number(5, 35, HIGH) + number(5, 46, HIGH + 1),
                     number(5, 35, LOW) + number(5, 46, LOW), address="other@example.org")
        result = diag.range_summary(query(), data)
        self.assertFalse(result["target_matches"])
        self.assertEqual(result["intervals"], {"invalid": 3, "outside": 1})
        with self.assertRaises(ValueError):
            diag.range_summary(query(), reply(number(5, 35, LOW) * 2))
        with self.assertRaises(ValueError):
            diag.range_summary(query()[:-1] + number(5, 35, LOW) + b"\1", reply())

    def test_buffered_bad_envelopes_do_not_establish_success(self):
        flow = exchange()
        diag.request(flow)
        for key, status in ((2, 0), (1, 1), (1, 0)):
            flow.response.raw_content = frames.pack(reply_envelope(envelope(key, "fetch"), status), reply())
            diag.response(flow)
        rows = self.rows()
        self.assertEqual([r["event"] for r in rows], ["request", "unmatched", "service_error", "reply"])
        self.assertTrue(all("range" not in r for r in rows[:-1]))

    def test_filters_and_bad_input(self):
        flow = exchange()
        flow.client_conn.sni = "other.example.org"
        diag.request(flow)
        self.assertFalse(self.rows())
        flow.client_conn.sni = flow.request.host
        flow.request.path = "/private/events?private"
        diag.request(flow)
        self.assertEqual(self.rows()[0]["route"], "events")
        self.assertFalse(flow.metadata)
        flow.request.path = diag.CHANNEL
        flow.request.raw_content = b"private"
        diag.request(flow)
        self.assertEqual(self.rows()[-1]["event"], "unparsed_request")
        for page, tag in ((224, 59), (2, 34), (2, 6), (1, 62)):
            self.assertIsNone(diag.shape(frames.HEADER + element(page, tag, text("private"))))

    def test_subscription_shape_and_unsupported_encoding(self):
        flow = exchange()
        flow.request.path = diag.CHANNEL
        flow.request.headers = {"x-commandid": "6"}
        doc = frames.HEADER + element(0, 44, element(19, 59, element(19, 60, number(19, 61, 1))))
        flow.request.raw_content = frames.request(envelope(), doc)
        diag.request(flow)
        flow.response.headers = {"content-encoding": "br"}
        flow.response.raw_content = b"private"
        diag.responseheaders(flow)
        diag.response(flow)
        request, error = self.rows()
        self.assertEqual(request["kinds"]["0.44/19.59/19.60/19.61"], "number")
        self.assertEqual(error["event"], "unparsed_response")
        self.assertFalse(hasattr(flow.response, "stream"))
