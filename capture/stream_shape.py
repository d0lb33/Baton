"""Inspect only sync control types and reply framing. No mailbox content or identifiers."""
import asyncio
import json
import os
from pathlib import Path
import sys
import re
import time
from itertools import count
from urllib.parse import urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames as frames
from capture.folder_index import HOSTS
from capture.hx_summary import document_end

log = timer = None
streams = count(1)


def running():
    global log, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_STREAM_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    log = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(300, ctx.master.shutdown)


def done():
    if timer:
        timer.cancel()
    if log:
        log.close()


def emit(**row):
    if log and not log.closed:
        print(json.dumps(dict(at=round(time.time(), 3), **row)), file=log, flush=True)


def transport(msg):
    headers = msg.headers
    result = {"http": msg.http_version, "length": "content-length" in headers}
    for name in ("content-encoding", "accept-encoding", "transfer-encoding", "connection", "te"):
        result[name] = [t.strip() for t in headers.get(name, "").lower().split(",")
                        if t.strip() in ("gzip", "deflate", "identity", "br", "chunked", "zstd",
                                         "keep-alive", "close", "trailers")]
    for name in ("accept", "content-type"):
        result[name] = [s.strip() for s in headers.get(name, "").lower().split(";")
                        if re.fullmatch(r"[a-z0-9*./_=-]{1,64}", s.strip())]
    return result


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS or len(req.raw_content or b"") > 65536
            or not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs")):
        return
    try:
        env, doc = frames.split_request(req.get_content(strict=False) or b"")
        root = next(frames._fields(doc))[0]
        if root != "0.44":
            return
        flow.metadata["sync"] = n = next(streams)
        flow.metadata["expected"] = frames.correlation(env)
        controls = {}
        for p, v in frames._fields(doc):
            value = v if type(v) is int and 0 <= v < 10000 and not p.endswith("/19.7") else type(v).__name__
            if v is None:
                controls.setdefault(p, [])
            elif value not in controls[p]:
                controls[p].append(value)
        numeric = {p: v for p,v in frames._fields(env)
                   if p.split("/")[-1] in ("255.6", "255.7", "255.13", "255.37", "255.38")
                   and type(v) is int and v < 100}
        headers = sorted(k.lower() for k in req.headers if k.lower().startswith("x-"))
        mode = {k:req.headers[k] for k in headers if k in ("x-longrunning", "x-commandid", "x-osapi-protocol")
                and (req.headers[k].lower() in ("true","false","yes","no","httpsockets:1.1","httpsockets:2.0")
                     or (req.headers[k].isdigit() and len(req.headers[k]) <= 5))}
        mode["family"] = next((v for p,v in frames._fields(env)
                               if p == frames.FAMILY and v in ("sync","fetch","remotef","search")), "other")
        u = urlsplit(req.path)
        mode["endpoint"] = u.path.lower() == "/outlookservice/servicechannel.hxs"
        if mode["endpoint"]:
            mode["path"] = u.path
        for name, candidate in (("sni", flow.client_conn.sni), ("authority", req.authority),
                                ("pretty", req.pretty_host)):
            domain = (candidate or "").lower().split(":")[0]
            mode[name] = domain if domain in HOSTS else "other"
        mode["connect"] = [v if v in ("GET", "POST") else "other"
                           for v in req.headers.get_all("connect")]
        mode["controls"] = [p.split("/")[-1] for p,v in frames._fields(env) if v is None]
        emit(stream=n, controls=controls, options=numeric, names=headers, mode=mode,
             host=req.host if req.host in HOSTS else "other", method=req.method,
             wire=transport(req),
             app_bytes=len(doc), envelope_bytes=len(env))
    except (StopIteration, ValueError, KeyError):
        return


class Stream:
    def __init__(self, compressed, n, expected):
        self.n, self.expected = n, expected
        self.decoder = zlib.decompressobj(31) if compressed else None
        self.buffer = b""
        self.count = 0

    def __call__(self, data):
        if self.count >= 20 or not data:
            return data
        try:
            raw = self.decoder.decompress(data, 4194305) if self.decoder else data
            self.buffer += raw
            if len(self.buffer) > 4194304:
                self.count = 20
                return data
            while frames.HEADER in self.buffer and self.count < 20:
                pos = self.buffer.index(frames.HEADER)
                end = document_end(self.buffer, pos)
                doc = self.buffer[pos:end]
                root = next(frames._fields(doc))[0]
                info = {}
                if root == "255.5":
                    for key, fn in (("status", frames.service_status), ("echo", frames.correlation)):
                        try:
                            value = fn(doc)
                            info[key] = value if key == "status" else value == self.expected
                        except (KeyError, ValueError):
                            info[key] = "incomplete"
                    info["tags"] = [p for p, v in frames._fields(doc) if v is None and p.count("/") == 1]
                    info["echo_fields"] = {p: self.expected[p] == v for p, v in frames._fields(doc)
                                           if p in self.expected and v is not None}
                    info["frame_controls"] = {p: v for p, v in frames._fields(doc)
                                              if p in self.expected and type(v) is int and v < 32
                                              and (p != frames.REQUEST_ID or v == 0)}
                    info["kind"] = next((v for p, v in frames._fields(doc)
                                         if p == frames.FAMILY and v in ("sync", "ping", "push", "start",
                                          "connected", "init", "notification", "connect", "keepalive")), "other")
                emit(stream=self.n, **info, root=root, gap=pos, start=self.buffer.startswith(frames._START),
                     end=self.buffer.startswith(frames._END), size=len(doc),
                     children=sorted({p for p,v in frames._fields(doc)
                                      if root != "255.5" and p.count("/") < 3})[:20])
                self.buffer = self.buffer[end:]
                self.count += 1
        except (ValueError, IndexError, StopIteration, zlib.error):
            pass
        return data


def responseheaders(flow):
    if flow.metadata.get("expected"):
        n = flow.metadata["sync"]
        emit(stream=n, response=flow.response.status_code, wire=transport(flow.response))
        flow.response.stream = Stream(flow.response.headers.get("content-encoding") == "gzip", n,
                                      flow.metadata["expected"])


def response(flow):
    if flow.metadata.get("sync"):
        emit(stream=flow.metadata["sync"], eof=True)


def error(flow):
    if flow.metadata.get("sync"):
        emit(stream=flow.metadata["sync"], interrupted=True)
