"""Check the conversation diagnostic against synthetic messages only."""
import gzip
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from capture import conversation_shape as diag, hierarchy
from exchange_mail import hx_frames as frames
from test_hx import binary, element, envelope, reply_envelope, text
from test_hx_writes import number


class ConversationDiagnostic(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        log = patch.object(diag, "report", self.out)
        log.start()
        self.addCleanup(log.stop)

    def test_fragments_redaction_and_matching(self):
        key = b"private-conversation"
        request = frames.HEADER + element(13, 31, element(21, 39, binary(key)))
        data = diag.shape(request, True)
        header = (element(21, 39, binary(key)) + element(0, 51, text("private-subject"))
                  + element(0, 52, text("private-preview"))
                  + b"".join(number(1, tag, int(tag == 19)) for tag in (18, 19, 20, 23)))
        app = frames.HEADER + element(13, 32, element(13, 34, header))
        frame = frames.pack(reply_envelope(envelope()), app)
        stream = diag.ConversationStream(1, "gzip")
        blob = gzip.compress(frame * 2)
        for start in range(0, len(blob), 7):
            chunk = blob[start:start + 7]
            self.assertEqual(stream(chunk), chunk)
        self.assertNotIn("private", self.out.getvalue() + json.dumps(data))
        first, second = map(json.loads, self.out.getvalue().splitlines())
        for result in (first, second):
            self.assertEqual(result["status"], 0)
            self.assertEqual(result["headers"][0]["21.39"], data["refs"][0][1])
            self.assertEqual(result["flags"]["1.19=1"], 1)
            self.assertEqual(result["layouts"], [["1.18", "1.19", "1.20", "1.23"]])

    def test_only_exchange_channel_and_exclusions(self):
        host = "outlook.office365.com"
        route = "/OutlookService/ServiceChannel.hxs"
        for target, path in [(host, "/other"), ("example.org", route)]:
            req = SimpleNamespace(host=target, pretty_host=target, path=path, get_content=Mock())
            diag.request(SimpleNamespace(client_conn=SimpleNamespace(sni=target), request=req))
            req.get_content.assert_not_called()
        for page, tag in ((224, 59), (2, 34), (2, 6), (1, 62)):
            doc = frames.HEADER + element(page, tag, text("private"))
            self.assertIsNone(diag.shape(doc, True))
        self.assertEqual(self.out.getvalue(), "")
        app = frames.HEADER + element(13, 31, element(21, 27, binary(b"test-message-id")))
        doc = frames.request(envelope(), app)
        req = SimpleNamespace(host="192.0.2.9", pretty_host=host, path=route, headers={},
                              raw_content=doc, get_content=Mock(return_value=doc))
        diag.request(SimpleNamespace(client_conn=SimpleNamespace(sni=host), request=req, metadata={}))
        self.assertEqual(json.loads(self.out.getvalue())["root"], "13.31")

    def test_bad_frame_stays_unchanged_and_original_addon_still_works(self):
        stream = diag.ConversationStream(1)
        bad = b"private" * 8
        self.assertEqual(stream(bad), bad)
        self.assertTrue(stream.disabled)
        self.assertEqual(json.loads(self.out.getvalue())["event"], "unparsed_response")
        app = frames.HEADER + element(0, 44, number(1, 18, 1))
        frame = frames.pack(reply_envelope(envelope()), app)
        with patch.object(hierarchy, "emit") as log:
            self.assertEqual(hierarchy.Stream(2)(frame), frame)
            self.assertEqual(log.call_args.kwargs["root"], "0.44")
