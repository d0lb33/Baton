"""Exercise the marker diagnostic without running a proxy."""
import importlib.util
import gzip
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from capture import hx_summary
from capture.hx_trace import summarize


class DraftCheckTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "capture" / "draft_check.py"
        spec = importlib.util.spec_from_file_location("draft_check", path)
        self.check = importlib.util.module_from_spec(spec)
        modules = {"mitmproxy": SimpleNamespace(ctx=None), "hx_summary": hx_summary}
        with patch.dict(sys.modules, modules), patch.dict(os.environ, DRAFT_CHECK_LOG="unused"):
            spec.loader.exec_module(self.check)
        self.log = self.check.report = io.StringIO()
        self.addCleanup(self.log.close)
        host = "outlook.office365.com"
        self.flow = SimpleNamespace(
            request=SimpleNamespace(host=host, path="/outlookservice/servicechannel.hxs"),
            client_conn=SimpleNamespace(sni=host), metadata={})

    def test_shutdown_accepts_late_error(self):
        self.check.done()
        self.check.error(self.flow)
        self.check.done()
        self.assertTrue(self.log.closed)
        self.assertIsNone(self.check.report)

    def test_only_long_running_sync_is_streamed(self):
        first = hx_summary.HEADER + b"\x45\x03private-metadata\0\x01"
        header = bytes(20) + len(first).to_bytes(4, "little") + bytes(8)
        for page, tag, expected in ((0, 44, True), (2, 6, False), (13, 32, False)):
            second = hx_summary.HEADER + bytes((0, page, tag | 64, 1))
            frame = header + first + second + bytes(18)
            self.flow.request.get_content = lambda strict: frame
            self.flow.response = SimpleNamespace(stream=False, status_code=200)
            self.check.responseheaders(self.flow)
            self.assertEqual(callable(self.flow.response.stream), expected)

    def frame(self, content, request=False):
        first = hx_summary.HEADER + b"\x45\x03private-metadata\0\x01"
        head = len(first).to_bytes(4, "little") + bytes(8) + first
        return bytes(20 if request else 0) + head + hx_summary.HEADER + content + bytes(18 if request else 0)

    def test_aliases_link_batched_replies_without_raw_ids(self):
        first = b"\0\x15\x5b\xc3\x06SECRET\x01"
        second = first.replace(b"SECRET", b"UPDATE")
        sent = self.frame(b"\0\x02\x46" + first + b"\x01", True)
        reply = self.frame(b"\0\x0d\x60" + b"".join(
            b"\0\x0d\x62" + field + b"\x01" for field in [first, second]) + b"\x01")
        self.flow.request.get_content = lambda strict: sent
        self.flow.response = SimpleNamespace(stream=False, status_code=200, get_content=lambda strict: reply)
        self.check.request(self.flow)
        self.check.response(self.flow)
        log = self.log.getvalue()
        for private in ("SECRET", "UPDATE", "private-metadata"):
            self.assertNotIn(private, log)
        a, b = [json.loads(line) for line in log.splitlines() if '"fields"' in line]
        self.assertEqual(a["number"], b["number"])
        one, two = b["fields"]
        self.assertEqual(a["fields"][0]["ref"], one["ref"])
        self.assertNotEqual(one["ref"], two["ref"])
        self.assertNotEqual(one["index"], two["index"])
        with patch.object(self.check, "_ALIAS_KEY", bytes(32)):
            self.assertNotEqual(one["ref"], self.check.reference(b"SECRET"))

    def test_stream_passes_through_and_clears_buffer(self):
        frame = self.frame(b"\0\x00\x6c\0\x14\x49\0\x15\x6c\xc3\x06SECRET\x01\x01\x01")
        stream = self.check.SyncStream(4)
        chunks = (frame[:19], frame[19:], b"")
        self.assertEqual(b"".join(map(stream, chunks)), frame)
        stream.finish()
        self.assertFalse(stream.buffer)
        self.assertNotIn("SECRET", self.log.getvalue())
        self.assertEqual(json.loads(self.log.getvalue())["fields"][0]["size"], 6)
        with patch.object(self.check, "MAX_STREAM", 10):
            stream = self.check.SyncStream(5)
            self.assertEqual(stream(frame), frame)
            self.assertFalse(stream.buffer)
            stream.finish()
            self.assertIn("over_limit", self.log.getvalue())

    def test_ignore_unrelated_routes_and_invalid_frames(self):
        self.flow.request.path = "/oauth2/token"
        self.check.request(self.flow)
        info = self.check.describe(b"HX_BODY_004_A", False)
        self.assertEqual(info["matches"], [])
        self.assertNotIn("fields", info)
        self.assertNotIn("request", self.log.getvalue())

    def test_stream_frames_skip_envelope_and_omit_raw_values(self):
        header = hx_summary.HEADER + b"\0\xff\x45\x03private\0\x01"
        doc = hx_summary.HEADER + b"\0\x0d\x60\0\x15\x5b\xc3\x06SECRET\x01\x01"
        raw = b"prefix" + header + b"padding" + doc + doc
        info = self.check.stream_summary(gzip.compress(raw))
        self.assertEqual(info["document_counts"], {"255.5": 1, "13.32": 2})
        self.assertEqual(len(info["frames"]), 2)
        self.assertEqual(info["frames"][0]["fields"], info["frames"][1]["fields"])
        self.assertNotIn("SECRET", json.dumps(info))
        self.assertNotIn("private", json.dumps(info))
        with patch.object(self.check, "MAX_STREAM", 10):
            self.assertEqual(self.check.stream_summary(gzip.compress(raw))["layout"], "unsupported_gzip")

    def test_only_small_folder_classes_are_numeric(self):
        def element(page, tag, content):
            return bytes((0, page, 64 | tag)) + content + b"\x01"
        scalar = element(0, 8, b"\xc2\x02")
        summary = element(13, 34, element(1, 21, scalar) + element(0, 11, scalar)
                          + element(1, 21, element(0, 8, b"\xc2\x20")))
        info = self.check.describe(self.frame(element(13, 32, summary)), False)
        self.assertEqual([f.get("folder_class") for f in info["fields"]], [2, None, None])

    def test_readback_requires_marker_on_same_record(self):
        def field(path, index):
            return {"tags": path, "index": [1, index, 1], "ref": "alias", "size": 51, "type": 195}
        req = {"number": 1, "root": "2.6", "event": "request", "matches": ["subject_4"],
               "fields": [field("2.6/2.11/21.27", 1)]}
        ack = {"number": 1, "event": "response", "status": 200,
               "fields": [field("2.6/21.33", 1)]}
        read = {"number": 2, "event": "response", "status": 200, "fields": [field("13.32/13.34/21.27", 1)],
                "locations": [{"tags": "13.32/13.34/0.51", "index": [1, 2, 1], "marker": "subject_4"}]}
        result, = summarize([req, ack, read])
        self.assertEqual(result["matching_reply_fields"], ["2.6/21.33"])
        self.assertEqual(result["matching_readbacks"], [])
        read["locations"][0]["index"][1] = 1
        result, = summarize([req, ack, read])
        self.assertEqual(result["matching_readbacks"], [2])
        earlier = dict(ack, number=0)
        result, = summarize([earlier, req, ack, dict(read, status=500)])
        self.assertEqual(result["first_id_reply"], 0)
        self.assertEqual(result["matching_readbacks"], [])

    def test_marker_paths_never_emit_message_text(self):
        first = hx_summary.HEADER + b"\x45\x03private-metadata\0\x01"
        second = hx_summary.HEADER + b"\x46\x47\x03HX_DRAFT_TEST_002\0\x01\x48\x03private HX_UNIQUE_BODY_928375\0\x01\x01"
        frame = bytes(20) + len(first).to_bytes(4, "little") + bytes(8) + first + second + bytes(18)
        self.flow.request.get_content = lambda strict: frame
        self.check.request(self.flow)
        line = self.log.getvalue()
        self.assertNotIn("private", line)
        self.assertNotIn("HX_UNIQUE", line)
        result, = [row for row in map(json.loads, line.splitlines()) if row["event"] == "request"]
        self.assertEqual(result["matches"], ["subject_2", "body_2"])
        self.assertEqual([loc["tags"] for loc in result["locations"]], ["0.6/0.7", "0.6/0.8"])


if __name__ == "__main__":
    unittest.main()
