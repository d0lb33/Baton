"""Report test folder actions and local folder references for explicit mapping slots."""
import asyncio
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames
from capture.folder_index import HOSTS, LIMIT

MARKERS = {"HX_CLI_Folder_01", "HX_CLI_Folder_02", "HX_CLI_Folder_03", "HX_CLI_Folder_04", "HX_Delete_Test"}
log = timer = None
disposable = None


def running():
    global log, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_FOLDER_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    log = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(600, ctx.master.shutdown)


def done():
    if timer:
        timer.cancel()
    if log:
        log.close()


def shape(doc):
    rows = []
    for path, v in hx_frames._fields(doc):
        if isinstance(v, bytes):
            value = ["binary", len(v), sha256(v).hexdigest()[:12]]
        elif isinstance(v, str):
            value = v if v in MARKERS else "text"
        elif type(v) is int:
            value = v if v < 10000 else "large"
        else:
            value = None
        rows.append([path, value])
    return rows


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS or len(req.raw_content or b"") > LIMIT
            or not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs")):
        return
    try:
        env, doc = hx_frames.split_request(req.get_content(strict=False) or b"")
        root = next(hx_frames._fields(doc))[0]
        if root == "0.44":
            flow.metadata["sync_stream"] = True
        command = int(req.headers.get("x-commandid", "0"))
        if root == "32.36" and b"HX_FOLDER_CHECK_30" in doc:
            fields = dict(hx_frames._fields(doc))
            slot = fields.get("32.36/4.59", "")
            key = fields.get("32.36/32.37/21.38")
            if isinstance(slot, str) and re.fullmatch("HX_FOLDER_CHECK_3000[0-5]", slot) and isinstance(key, bytes):
                print(json.dumps(dict(slot=slot[-5:], folder=key.hex())), file=log, flush=True)
            return
        if root not in ("2.19", "4.50", "2.26"):
            return
        correlated = disposable is not None and disposable in doc
        if len(doc) > 4096 or not (correlated or any(m.encode() in doc for m in MARKERS)):
            return
        rows = shape(doc)
        if not correlated and not any(isinstance(v, str) and v in MARKERS for p, v in rows):
            return
        flow.metadata["disposable"] = root == "2.19" and ["2.19/0.36", "HX_Delete_Test"] in rows
        family = next((v for p, v in hx_frames._fields(env) if p == hx_frames.FAMILY and v), None)
        if not isinstance(family, str) or not re.fullmatch(r"[a-zA-Z]{1,24}", family):
            family = "unknown"
        flow.metadata["folder_action"] = True
        print(json.dumps(dict(cmd=command, family=family, request=rows)), file=log, flush=True)
    except (KeyError, ValueError, StopIteration):
        return


def responseheaders(flow):
    if flow.metadata.get("sync_stream"):
        flow.response.stream = True


def response(flow):
    global disposable
    if not flow.metadata.get("folder_action") or len(flow.response.raw_content or b"") > LIMIT:
        return
    try:
        env, doc = hx_frames.split(flow.response.get_content(strict=False) or b"", allow_empty=True)
        if flow.metadata.get("disposable") and hx_frames.service_status(env) == 0:
            key = dict(hx_frames._fields(doc)).get("2.19/2.20/21.27")
            if isinstance(key, bytes) and 8 <= len(key) <= 256:
                disposable = key
        print(json.dumps(dict(status=hx_frames.service_status(env), reply=shape(doc)[:60] if doc else [])),
              file=log, flush=True)
    except (ValueError, StopIteration):
        return
