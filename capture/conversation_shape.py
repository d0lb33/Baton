"""Temporary, read-only Hx conversation diagnostic. No text or raw IDs in reports."""
import asyncio
from collections import Counter
from hashlib import blake2s
import itertools
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture.hierarchy import Stream, LIMIT, HOSTS
from exchange_mail import hx_frames as frames

MARKER = "HX_THREAD_PROBE_7A3BC1"
SALT = os.urandom(32)
seq = itertools.count(1)
report = timer = None
HEADERS = {"0.44/19.10/19.11/0.49", "13.31/18.56/13.34", "13.32/13.34",
           "32.36/32.38/32.39/20.54/13.34", "9.56/0.49",
           "4.28/1.25/1.28/1.32", "4.28/1.25/1.28/1.42"}


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_CONVERSATION_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(420, ctx.master.shutdown)
    emit("started")


def emit(event, **fields):
    if report and not report.closed:
        print(json.dumps(dict(event=event, at=round(time.time(), 3), **fields)), file=report, flush=True)


def done():
    if timer:
        timer.cancel()
    if report and not report.closed:
        emit("stopped")
        report.close()


def shape(doc, outbound=False):
    fields = frames._fields(doc)
    root = next(fields)[0]
    if root in ("224.59", "2.34", "2.6", "1.62", "0.34", "0.41"):
        return None
    tags, flags, layouts = Counter(), Counter(), set()
    refs, rows, order = [], [], []
    header = None
    for i, (path, value) in enumerate(fields):
        if i > 180000:
            raise ValueError
        if value is None:
            if path.count("/") <= 7 and len(tags) < 240:
                tags[path] += 1
            if path in HEADERS:
                header = {}
                if len(rows) < 250:
                    rows.append(header)
                order = []
            continue
        parent, _, tag = path.rpartition("/")
        if parent in HEADERS and header is not None:
            if tag == "0.51" and isinstance(value, str) and MARKER in value:
                header["test"] = True
            if len(order) < 100:
                order.append(tag)
                if tag == "1.23" and "1.18" in order and len(layouts) < 5:
                    layouts.add(tuple(order[order.index("1.18"):]))
            if tag in ("1.18", "1.19", "1.20", "1.23") and type(value) is int and value in (0, 1):
                flags[f"{tag}={value}"] += 1
                header[tag] = value
            if tag in ("21.27", "21.39", "21.40", "64.15") and isinstance(value, bytes) and 8 <= len(value) <= 512:
                header[tag] = alias(value)
                if tag == "64.15" and len(value) >= 27 and (len(value)-22) % 5 == 0:
                    header["parent"] = alias(value[:-5])
        if outbound and isinstance(value, bytes) and 8 <= len(value) <= 512 and len(refs) < 80:
            refs.append([path, alias(value)])
    return dict(root=root, tags=tags, flags=flags, layouts=sorted(layouts), refs=refs, headers=rows)


def alias(value):
    return blake2s(value, key=SALT, digest_size=10).hexdigest()


def tls_clienthello(data):
    if (data.client_hello.sni or "").lower() in HOSTS:
        emit("exchange_tls")


def tls_failed_client(data):
    if (data.conn.sni or "").lower() in HOSTS:
        emit("exchange_tls_failed")


def requestheaders(flow):
    r = flow.request
    if (flow.client_conn.sni or r.host).lower() in HOSTS:
        emit("exchange_http", channel=r.path.partition("?")[0].lower() == "/outlookservice/servicechannel.hxs")


def request(flow):
    r = flow.request
    # The local redirector uses an IP as r.host. Match the TLS name as in hierarchy.py.
    if ((flow.client_conn.sni or r.host).lower() not in HOSTS
            or r.path.partition("?")[0].lower() != "/outlookservice/servicechannel.hxs"
            or len(r.raw_content or b"") > LIMIT):
        return
    n = next(seq)
    try:
        _, doc = frames.split_request(r.get_content(strict=False) or b"")
        data = shape(doc, True)
        if data is not None:
            flow.metadata["hx_conversation"] = n
            cmd = r.headers.get("x-commandid", "")
            emit("request", n=n, command=int(cmd) if cmd.isascii() and cmd.isdigit() and len(cmd)<=5 else None, **data)
    except (IndexError, StopIteration, ValueError):
        emit("unparsed_request", n=n)


class ConversationStream(Stream):
    def on_frame(self, envelope, doc):
        try:
            status = frames.service_status(envelope)
        except ValueError:
            status = None
        data = shape(doc) if doc else {"root": "empty"}
        if data is not None:
            emit("reply", n=self.n, status=status, **data)

    def on_error(self):
        emit("unparsed_response", n=self.n)


def responseheaders(flow):
    if "hx_conversation" in flow.metadata and flow.response.status_code == 200:
        encoding = flow.response.headers.get("content-encoding", "").lower()
        if encoding in ("", "identity", "gzip"):
            flow.response.stream = ConversationStream(flow.metadata["hx_conversation"], encoding)


def response(flow):
    if "hx_conversation" not in flow.metadata:
        return
    n = flow.metadata["hx_conversation"]
    if flow.response.status_code != 200:
        emit("http_error", n=n, status=flow.response.status_code)
    elif flow.response.raw_content and len(flow.response.raw_content) <= LIMIT:
        ConversationStream(n)(flow.response.get_content(strict=False) or b"")
