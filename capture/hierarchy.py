"""Short Outlook diagnostic. Save only tag counts, test markers and per-run aliases.

No HTTP headers, request URLs, envelopes, non-test names or raw identifiers are
written. Supports both saved flows and live, fragmented Hx responses.
"""
import asyncio
from collections import Counter
from hashlib import blake2s
import itertools
import json
import os
from pathlib import Path
import sys
import time
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames as frames
from capture.folder_index import HOSTS

MARKERS = {"HX_Tree_8C41", "HX_Child_8C41", "HX_Other_8C41", "HX_Renamed_8C41", "HX_Remote_8C41"}
ACTIONS = {"2.19", "4.50", "2.26", "40.53", "4.28", "0.44"}
LIMIT = 8 << 20
SALT = os.urandom(32)
seq = itertools.count(1)
report = timer = None


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_TREE_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(900, ctx.master.shutdown)
    emit("started")


def done():
    if timer:
        timer.cancel()
    if report and not report.closed:
        emit("stopped")
        report.close()


def emit(event, **data):
    if report and not report.closed:
        print(json.dumps(dict(event=event, at=round(time.time(), 2), **data)), file=report, flush=True)


def shape(doc):
    fields = frames._fields(doc)
    root = next(fields)[0]
    tags, markers, known, entries = Counter(), {}, [], []
    for path, value in fields:
        if value is None:
            if len(tags) < 180 and path.count("/") <= 6:
                tags[path] += 1
            if path.endswith(("/1.28/1.43", "/1.28/1.33")):
                entries.append({})
            continue
        if isinstance(value, str) and value in MARKERS:
            markers.setdefault(path, []).append(value)
        if isinstance(value, bytes) and 8 <= len(value) <= 256:
            alias = blake2s(value, key=SALT, digest_size=8).hexdigest()
            if path.endswith("/19.63/20.9/21.44") and len(known) < 256:
                known.append(alias)
            elif entries and path.endswith(("/1.28/1.43/21.27", "/1.28/1.33/21.27")):
                entries[-1]["id"] = alias
            elif entries and path.endswith(("/1.28/1.43/21.37", "/1.28/1.33/21.37")):
                entries[-1]["parent"] = alias
            elif root in ("2.19", "4.50", "2.26") and path.endswith(("/21.27", "/21.37", "/21.44")):
                known.append(alias)
        if entries and path.endswith(("/1.28/1.43/1.35", "/1.28/1.33/1.35")) and isinstance(value, str):
            entries[-1]["name"] = value if value in MARKERS else "other"
    has_folder = any(p.endswith("/1.35") for p in tags) and any(p.endswith("/21.37") for p in tags)
    if root not in ACTIONS and not entries and not markers and not has_folder:
        return None
    return dict(root=root, tags=tags, markers=markers, refs=known, updates=entries[:256])


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS or
            not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs")):
        return
    n = next(seq)
    flow.metadata["hx_tree"] = n
    try:
        if len(req.raw_content or b"") <= LIMIT:
            _, doc = frames.split_request(req.get_content(strict=False) or b"")
            data = shape(doc)
            if data:
                flow.metadata["tree_stream"] = data["root"] == "0.44"
                emit("request", n=n, **data)
    except (ValueError, IndexError, StopIteration):
        emit("unparsed_request", n=n)


class Stream:
    def __init__(self, n, encoding=""):
        self.n = n
        self.buffer = bytearray()
        self.disabled = False
        self.decoder = zlib.decompressobj(31) if encoding == "gzip" else None

    def __call__(self, chunk):
        if not chunk or self.disabled:
            return chunk
        try:
            data = self.decoder.decompress(chunk, LIMIT + 1) if self.decoder else chunk
            if len(self.buffer) + len(data) > LIMIT:
                raise ValueError
            self.buffer.extend(data)
            while len(self.buffer) >= len(frames._START):
                wrapped = self.buffer.startswith(frames._START)
                pos = len(frames._START) if wrapped else 0
                if len(self.buffer) < pos + frames._LENGTHS.size:
                    break
                a, b, size = frames._LENGTHS.unpack_from(self.buffer, pos)
                if a + b != size or size > LIMIT:
                    raise ValueError
                end = pos + frames._LENGTHS.size + size
                total = end + (len(frames._END) if wrapped else 0)
                if len(self.buffer) < total:
                    break
                if wrapped and self.buffer[end:total] != frames._END:
                    raise ValueError
                envelope, doc = frames.split(bytes(self.buffer[pos:end]), allow_empty=True)
                del self.buffer[:total]
                self.on_frame(envelope, doc)
        except (ValueError, IndexError, StopIteration, zlib.error):
            self.disabled = True
            self.buffer.clear()
            self.on_error()
        return chunk

    def on_frame(self, envelope, doc):
        if doc:
            result = shape(doc)
            if result:
                emit("reply", n=self.n, **result)

    def on_error(self):
        emit("unparsed_response", n=self.n)


def responseheaders(flow):
    if flow.metadata.get("tree_stream") and flow.response.status_code == 200:
        encoding = flow.response.headers.get("content-encoding", "").lower()
        if encoding in ("", "identity", "gzip"):
            flow.response.stream = Stream(flow.metadata["hx_tree"], encoding)


def response(flow):
    # Use mitmproxy's content decoder for buffered responses.
    if "hx_tree" in flow.metadata and flow.response.status_code == 200 and flow.response.raw_content:
        if len(flow.response.raw_content) <= LIMIT:
            Stream(flow.metadata["hx_tree"])(flow.response.get_content(strict=False) or b"")
