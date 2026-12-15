import json
import os
import unittest
from unittest.mock import Mock, patch
from collections import Counter

from capture import hx_summary as hx


def pair(request=False):
    # Synthetic tags with switched pages, integers, opaque bytes and inline strings.
    first = hx.HEADER + b"\x00\x01\x45\xc2\x81\x00\xc1private\x00\x01"
    second = hx.HEADER + b"\x46\x47\xc3\x03\x00\x01\x02\x01\x01"
    header = len(first).to_bytes(4, "little") + bytes(8)
    return bytes(20 if request else 0) + header + first + second + bytes(18 if request else 0)


class HxSummaryTests(unittest.TestCase):
    def test_envelope_label_is_allowlisted(self):
        for label, expected in [(b"fetch", "fetch"), (b"secret", "unknown")]:
            first = hx.HEADER + b"\x00\xff\x45\x48\x03" + label + b"\x00\x01\x01"
            second = hx.HEADER + b"\x00\x1a\x4a\x03sensitive\x00\x01"
            frame = bytes(20) + len(first).to_bytes(4, "little") + bytes(8) + first + second + bytes(18)
            fields = {}
            self.assertEqual(hx.analyze(frame, is_request=True, fields=fields), "two_documents")
            self.assertEqual(fields, {"root": "26.10", "label": expected})
            fields.clear()
            hx.analyze(frame[:-1], is_request=True, fields=fields)
            self.assertEqual(fields, {})

    @patch.dict(os.environ, {"HX_TIMELINE": "1"})
    @patch.object(hx, "timeline", new_callable=list)
    @patch.object(hx, "stats", new_callable=Counter)
    def test_empty_and_failed_are_distinct(self, counts, rows):
        flow = Mock(timestamp_start=12345)
        flow.request.path = "/servicechannel.hxs?private"
        flow.request.headers = {}
        flow.request.get_content.return_value = pair(True)
        flow.response.status_code = 200
        flow.response.get_content.return_value = b""
        hx.response(flow)
        hx.error(flow)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["also_error"])
        flow.response = None
        hx.error(flow)
        self.assertEqual([r["response"] for r in rows], ["empty", "failed"])
        self.assertEqual(counts["exchanges"], 1)
        self.assertEqual(counts["failed"], 1)
        self.assertNotIn("private", str(rows))

    def test_scenario_hints_omit_item_content(self):
        req = Mock(host="search.office.com", path="/api/v1/test")
        attrs = [{"key": "ItemID", "value": "private"}, {"key": "EntityType", "value": "Message"},
                 {"key": "ScenarioContext", "value": "Edit"}]
        entity = {"entityType": "Prompt", "context": {"intentContext": {"attributes": attrs}}}
        req.get_content.return_value = json.dumps({"entityRequests": [entity]}).encode()
        self.assertEqual(hx.view_context(req), {"scenario": "Edit", "has_item_id": True})
        attrs[-1]["value"] = "private"
        req.get_content.return_value = json.dumps({"entityRequests": [entity]}).encode()
        self.assertIsNone(hx.view_context(req))

    def test_boundaries(self):
        for request in (False, True):
            data = pair(request)
            self.assertEqual(hx.analyze(data, is_request=request), "two_documents")
            for end in range(len(data)):
                self.assertNotEqual(hx.analyze(data[:end], is_request=request), "two_documents")
            self.assertEqual(hx.analyze(data + b"extra", is_request=request), "two_headers_partial")

    def test_invalid_inputs(self):
        self.assertEqual(hx.analyze(bytes(32), is_request=False), "unknown_layout")
        for tail in (b"\x45\xc3" + b"\x81" * 10, b"\x45\xc1unclosed", b"\x01"):
            with self.assertRaises(ValueError):
                hx.document_end(hx.HEADER + tail, 0)

    @patch.object(hx, "stats", new_callable=Counter)
    def test_counts_only(self, counts):
        flow = Mock(timestamp_start=12345)
        flow.request.path = "/outlookservice/servicechannel.hxs?private"
        flow.request.headers = {"user-agent": "MacOutlook/private"}
        flow.request.get_content.return_value = pair(True)
        flow.response.get_content.return_value = pair()
        flow.response.status_code = 200
        hx.response(flow)
        flow.request.path = "/other"
        hx.response(flow)
        self.assertEqual(counts, {"exchanges": 1, "http_ok": 1, "mac_outlook": 1,
                                  "request_two_documents": 1, "response_two_documents": 1})
