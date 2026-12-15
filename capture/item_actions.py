"""Observe small property changes for ONE preselected test item. Never store its reference."""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames as frames
from capture.folder_index import HOSTS

report = timer = None


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_ACTION_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(600, ctx.master.shutdown)


def done():
    if timer:
        timer.cancel()
    if report:
        report.close()


def summarize(pairs):
    result = []
    for p, value in pairs:
        if isinstance(value, bytes):
            value = "binary" if not value else "reference"
        elif isinstance(value, str):
            value = "text" if value else "empty"
        elif type(value) is int and value > 10000:
            value = "large"
        result.append((p, value))
    return result


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS or len(req.raw_content or b"") > 65536
            or not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs")):
        return
    try:
        env, doc = frames.split_request(req.get_content(strict=False) or b"")
        root = next(frames._fields(doc))[0]
        if root == "0.44":
            flow.metadata["stream_sync"] = True
        if root in {"13.31", "32.36", "2.34", "0.44", "2.6", "1.62"} or len(doc) > 4096:
            return
        pairs = list(frames._fields(doc))
        if not any(isinstance(v, bytes) and sha256(v).hexdigest() == os.environ["HX_TEST_DIGEST"]
                   for p, v in pairs):
            return
        flow.metadata["test_action"] = root
        print(json.dumps(dict(cmd=int(req.headers["x-commandid"]), request=summarize(pairs))),
              file=report, flush=True)
    except (ValueError, KeyError, StopIteration):
        return


def responseheaders(flow):
    if flow.metadata.get("stream_sync"):
        flow.response.stream = True


def response(flow):
    if not flow.metadata.get("test_action") or len(flow.response.raw_content or b"") > 65536:
        return
    try:
        env, doc = frames.split(flow.response.get_content(strict=False) or b"", allow_empty=True)
        print(json.dumps(dict(status=frames.service_status(env),
                              reply=summarize(frames._fields(doc))[:40] if doc else [])), file=report, flush=True)
    except (ValueError, StopIteration):
        return
