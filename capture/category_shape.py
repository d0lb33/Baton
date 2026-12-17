"""Short, passive Outlook master-category diagnostic. Never save raw traffic."""
import asyncio
import itertools
import json
import os
from pathlib import Path
import re
import sys
import time
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture.hierarchy import HOSTS, LIMIT, Stream
from exchange_mail import hx_frames as frames

MARKERS = ("HX_CAT_RED_01", "HX_CAT_BLUE_02")
ROOTS = {"6.55", "26.16", "26.22", "26.23"}
ROUTES = {"categories", "category", "mastercategories", "mastercategorylist",
          "getcategories", "setcategories", "createcategory", "updatecategory",
          "getmastercategorylist", "updatemastercategorylist", "$batch"}
KEYS = {"id", "name", "displayname", "color", "tag", "category", "categories",
        "mastercategories", "value", "requests", "responses", "method", "body", "status"}
seq = itertools.count(1)
report = timer = None
remaining = 4000


def emit(event, **fields):
    global remaining
    if report and not report.closed and (remaining > 0 or event == "stopped"):
        remaining -= 1
        print(json.dumps(dict(event=event, at=round(time.time(), 2), **fields)), file=report, flush=True)


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_CATEGORY_REPORT"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(900, ctx.master.shutdown)
    emit("started")


def done():
    if timer:
        timer.cancel()
    if report and not report.closed:
        emit("stopped", limit_reached=remaining <= 0)
        report.close()


def body(message):
    raw = message.raw_content or b""
    encoding = message.headers.get("content-encoding", "").lower()
    if len(raw) > LIMIT or encoding not in ("", "identity", "gzip"):
        raise ValueError
    if encoding == "gzip":
        decoder = zlib.decompressobj(31)
        raw = decoder.decompress(raw, LIMIT + 1)
        if len(raw) > LIMIT or not decoder.eof or decoder.unused_data:
            raise ValueError
    return raw


def markers(data):
    return [m for m in MARKERS if m.encode() in data or m.encode("utf-16le") in data]


def shape(doc, detailed=False):
    if not doc:
        return {"root": "empty"}
    hits = markers(doc)
    fields = frames._fields(doc)
    root = next(fields)[0]
    result = dict(root=root, markers=hits)
    if hits or detailed or root in ROOTS:
        rows = []
        for path, value in fields:
            if len(rows) >= 512 or len(path) > 160:
                result["truncated"] = True
                break
            if value is None:
                kind = "tag"
            elif type(value) is int and value <= 255:
                kind = value
            elif isinstance(value, str) and value in MARKERS:
                kind = value
            elif isinstance(value, bytes):
                kind = ["bytes", len(value), markers(value)]
            else:
                kind = type(value).__name__
            rows.append([path, kind])
        result["fields"] = rows
    return result


def http_shape(message):
    raw = body(message)
    # Allowlisted field names and category color presets only, even for a batch.
    keys = {k.decode().lower() for k in re.findall(rb'"([a-zA-Z]{1,24})"\s*:', raw)
            if k.decode().lower() in KEYS}
    presets = re.findall(rb'"color"\s*:\s*"(preset[0-9]{1,2})"', raw, re.I)
    return dict(markers=markers(raw), keys=sorted(keys), presets=[p.decode() for p in presets[:32]])


def request(flow):
    req = flow.request
    if not remaining or (flow.client_conn.sni or req.host).lower() not in HOSTS:
        return
    path = req.path.partition("?")[0].lower()
    n = next(seq)
    try:
        if not path.endswith("/servicechannel.hxs"):
            route = next((p for p in re.split(r"[/().]", path) if p in ROUTES), None)
            if route:
                flow.metadata["cat_http"] = n
                method = req.method if req.method in ("GET", "POST", "PATCH", "PUT", "DELETE") else "other"
                emit("http_request", n=n, route=route, method=method, **http_shape(req))
            return
        envelope, doc = frames.split_request(body(req))
        root = next(frames._fields(doc))[0]
        if root not in ROOTS and root != "0.44" and not markers(doc):
            return
        flow.metadata["cat_hx"] = n
        flow.metadata["cat_buffer"] = root in ROOTS
        family = frames.correlation(envelope)[frames.FAMILY]
        cmd = req.headers.get("x-commandid", "")
        emit("request", n=n, command=int(cmd) if re.fullmatch("[0-9]{1,5}", cmd) else None,
             family=family if family in ("sync", "fetch", "remotef", "search") else "other",
             **shape(doc))
    except (ValueError, StopIteration, KeyError, IndexError, zlib.error):
        emit("unparsed_request", n=n)


class CategoryStream(Stream):
    def __init__(self, n, encoding, envelope, doc):
        super().__init__(n, encoding)
        self.expected = frames.correlation(envelope)
        self.marked = bool(markers(doc))

    def on_frame(self, envelope, doc):
        if not remaining:
            return
        if frames.correlation(envelope) != self.expected:
            emit("unmatched", n=self.n)
            return
        emit("reply", n=self.n, status=frames.service_status(envelope),
             **shape(doc, self.marked))

    def on_error(self):
        emit("unparsed_response", n=self.n)


def responseheaders(flow):
    n = flow.metadata.get("cat_hx")
    if n is None or not remaining:
        return
    if flow.response.status_code != 200:
        emit("http_error", n=n, status=flow.response.status_code)
        return
    if flow.metadata.get("cat_buffer"):
        return
    encoding = flow.response.headers.get("content-encoding", "").lower()
    try:
        if encoding not in ("", "identity", "gzip"):
            raise ValueError
        flow.response.stream = CategoryStream(n, encoding, *frames.split_request(body(flow.request)))
    except (ValueError, zlib.error):
        emit("unparsed_response", n=n)


def response(flow):
    if flow.metadata.get("cat_buffer") and flow.response.status_code == 200 and remaining:
        n = flow.metadata["cat_hx"]
        try:
            # Only bounded one-shot category exchanges. Let mitmproxy handle
            # the response encoding, including non-gzip compression.
            if len(flow.response.raw_content or b"") > LIMIT:
                raise ValueError
            raw = flow.response.get_content(strict=True) or b""
            env, doc = frames.split(raw, allow_empty=True)
            stream = CategoryStream(n, "", *frames.split_request(body(flow.request)))
            stream.on_frame(env, doc)
        except (ValueError, StopIteration, IndexError, zlib.error):
            emit("unparsed_response", n=n)
        return
    n = flow.metadata.get("cat_http")
    if n is not None and remaining:
        try:
            emit("http_reply", n=n, status=flow.response.status_code, **http_shape(flow.response))
        except (ValueError, zlib.error):
            emit("unparsed_response", n=n)
