"""Short-lived Outlook Hx folder diagnostic. Only folder fields survive the filter."""
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import time
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames as frames
from capture.hx_summary import document_end

HOSTS = {"outlook.office.com", "outlook.office365.com", "outlook.cloud.microsoft"}
LIMIT = 4 << 20
report = None
timer = None


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_FOLDER_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(900, ctx.master.shutdown)
    emit("start")


def done():
    if timer:
        timer.cancel()
    if report and not report.closed:
        emit("stop")
        report.close()


def emit(event, **kwargs):
    if report and not report.closed:
        print(json.dumps(dict(time=time.time(), event=event, **kwargs)), file=report, flush=True)


def folder_data(doc):
    """Ignore envelopes, authentication, query strings and all item content."""
    fields = frames._fields(doc)
    root = next(fields)[0]
    refs, updates, header = [], [], None
    if root not in {"0.44", "4.28", "40.53", "32.36", "8.51", "13.32", "9.56"}:
        return None
    for path, value in fields:
        if value is None:
            if path.endswith("/1.28/1.43"):
                header = {}
                updates.append(header)
            continue
        if path.endswith("/1.28/1.43/21.27") and header is not None:
            if isinstance(value, bytes) and 8 <= len(value) <= 256:
                header["key"] = value.hex()
        elif path.endswith("/1.28/1.43/1.35") and header is not None:
            if isinstance(value, str) and 0 < len(value) <= 256:
                header["name"] = value
        elif path.endswith("/1.28/1.43/21.37") and header is not None:
            if isinstance(value, bytes) and 8 <= len(value) <= 256:
                header["parent"] = value.hex()
        elif header is not None and "/1.28/1.43/" in path and type(value) is int:
            field = {"10.5":"unread_count","24.43":"total_count","0.8":"folder_class"}.get(path.split("/")[-1])
            if field:
                header[field] = value
        elif (path.endswith("/21.44") or path == "32.36/32.37/21.38"
              or path.endswith("/1.21/21.27")) and isinstance(value, bytes) and 8 <= len(value) <= 256:
            ref = {"path": path, "key": value.hex()}
            if ref not in refs and len(refs) < 512:
                refs.append(ref)
    return {"root": root, "refs": refs, "folders": [f for f in updates if "key" in f and "name" in f]}


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS
            or not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs")):
        return
    try:
        if len(req.raw_content or b"") > LIMIT:
            return
        _, doc = frames.split_request(req.get_content(strict=False) or b"")
        data = folder_data(doc)
        if data is not None:
            marker = re.search(rb"HX_FOLDER_CHECK_([0-9]{5,6})(?![0-9])", doc)
            if marker and data["root"] == "32.36":
                data["slot"] = int(marker.group(1))
            emit("request", **data)
            flow.metadata["folder_diag"] = True
    except (IndexError, ValueError, StopIteration):
        emit("skip")


def inspect_frames(data):
    pos = 0
    for _ in range(64):
        start = data.find(frames.HEADER, pos)
        if start < 0:
            return b""
        try:
            end = document_end(data, start)
            result = folder_data(data[start:end])
            if result is not None:
                emit("reply", **result)
            pos = end
        except (ValueError, IndexError, StopIteration):
            return data[start:]
    return b""


class FolderStream:
    def __init__(self, gzip):
        self.decoder = zlib.decompressobj(31) if gzip else None
        self.buf = b""
        self.stopped = False

    def __call__(self, chunk):
        if not self.stopped:
            try:
                data = self.decoder.decompress(chunk, LIMIT+1) if self.decoder else chunk
                if len(data) + len(self.buf) <= LIMIT:
                    self.buf = inspect_frames(self.buf + data)
                else:
                    self.stopped = True
            except (ValueError, zlib.error):
                self.stopped = True
            if not chunk or self.stopped:
                self.buf = b""
        return chunk


def responseheaders(flow):
    if flow.metadata.get("folder_diag") and flow.response.status_code == 200:
        flow.response.stream = FolderStream(flow.response.headers.get("content-encoding") == "gzip")
