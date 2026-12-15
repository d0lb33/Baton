"""Short-lived Outlook draft shape diagnostic for the self-addressed reply test only."""
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames as frames
from capture.folder_index import HOSTS

out = timer = None
marker = "HX_ATTACHMENT_TEST_005"


def running():
    from mitmproxy import ctx
    global out, timer
    out = os.fdopen(os.open(os.environ["HX_REPLY_REPORT"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w")
    timer = asyncio.get_running_loop().call_later(420, ctx.master.shutdown)


def done():
    if timer:
        timer.cancel()
    if out:
        out.close()


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS or
            not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs") or
            len(req.raw_content or b"") > 524288):
        return
    try:
        _, doc = frames.split_request(req.get_content(strict=False) or b"")
        root = next(frames._fields(doc))[0]
        if root == "0.44":
            flow.metadata["sync_stream"] = True
        if root != "2.6":
            return
        pairs = list(frames._fields(doc))
        if not any(isinstance(v, str) and (marker in v or "HX_REPLY_CHECK" in v) for _, v in pairs):
            return
        shape = []
        parent = next((v for p,v in pairs if p == "2.6/21.29" and isinstance(v,bytes)), None)
        for p, v in pairs:
            if isinstance(v, str):
                v = ("reply-topic" if v.lower()=="re: "+marker.lower() else "topic" if v==marker else
                     "quoted" if marker in v else "text" if v else "empty")
            elif isinstance(v, bytes):
                v = "same-as-parent" if v == parent else "reference"
            elif type(v) is int and v > 100:
                v = "number"
            shape.append([p, v])
        print(json.dumps(shape), file=out, flush=True)
    except (ValueError, StopIteration):
        return


def responseheaders(flow):
    if flow.metadata.get("sync_stream"):
        flow.response.stream = True
