"""Use synthetic frames to test the passive category diagnostic."""
import gzip
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from capture import category_shape as diag
from exchange_mail import hx_frames as frames
from test_hx import binary, element, envelope, reply_envelope, text


class CategoryDiagnostic(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        log = patch.multiple(diag, report=self.out, remaining=20)
        log.start()
        self.addCleanup(log.stop)
        host = "outlook.office.com"
        self.flow = SimpleNamespace(client_conn=SimpleNamespace(sni=host), metadata={},
            request=SimpleNamespace(host=host, method="POST", path="/outlookservice/servicechannel.hxs?private",
                                    headers={"x-commandid": "188", "authorization": "private"}),
            response=SimpleNamespace(status_code=200, headers={"content-encoding":"gzip"}))

    def test_fragmented_frames(self):
        doc = frames.HEADER + element(26, 16, element(21, 27, binary(b"private"))
                                      + element(26, 17, text(diag.MARKERS[0]))
                                      + element(26, 18, text("private")))
        self.flow.request.raw_content = frames.request(envelope(), frames.HEADER + element(0, 44, b""))
        diag.request(self.flow)
        diag.responseheaders(self.flow)
        raw = gzip.compress(frames.pack(reply_envelope(envelope()), doc))
        for i in range(0, len(raw), 7):
            chunk = raw[i:i+7]
            self.assertEqual(chunk, self.flow.response.stream(chunk))
        rows = self.out.getvalue()
        self.assertNotIn("private", rows)
        request, reply = map(json.loads, rows.splitlines())
        self.assertEqual(reply["markers"], [diag.MARKERS[0]])
        self.assertEqual(request["n"], reply["n"])
        self.assertEqual(reply["status"], 0)
        self.assertNotIn("fields", request)

    def test_buffered_category(self):
        doc = frames.HEADER + element(26, 22, element(5, 12, element(6, 57, text(diag.MARKERS[0]))))
        self.flow.request.raw_content = frames.request(envelope(), doc)
        diag.request(self.flow)
        diag.responseheaders(self.flow)
        self.flow.response.raw_content = b"compressed"
        self.flow.response.get_content = lambda strict: frames.pack(reply_envelope(envelope()), doc)
        diag.response(self.flow)
        request, reply = map(json.loads, self.out.getvalue().splitlines())
        self.assertEqual(request["fields"], reply["fields"])
        self.assertEqual(reply["status"], 0)

    def test_http_and_host_filter(self):
        req = self.flow.request
        req.path = "/api/private/masterCategories?private"
        req.raw_content = b'{"displayName":"HX_CAT_BLUE_02","color":"preset9","id":"private"}'
        self.flow.client_conn.sni = "outside.example"
        diag.request(self.flow)
        self.assertFalse(self.out.getvalue())
        self.flow.client_conn.sni = req.host
        diag.request(self.flow)
        self.assertNotIn("private", self.out.getvalue())
        row = json.loads(self.out.getvalue())
        self.assertEqual(row["markers"], [diag.MARKERS[1]])
        self.assertEqual(row["presets"], ["preset9"])
