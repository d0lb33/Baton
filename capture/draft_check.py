"""Short-lived draft diagnostic. Correlate fields within a run without retaining raw values."""
import asyncio
from collections import Counter
import hashlib
import ipaddress
import json
import os
import time
import zlib

from mitmproxy import ctx
import hx_summary

HOSTS = {"outlook.office.com", "outlook.office365.com", "outlook.cloud.microsoft"}
# A new key per addon load makes aliases comparable only in that log segment.
_ALIAS_KEY = os.urandom(32)
ROOTS = {"0.44", "40.53", "13.31", "13.32", "9.56", "2.6", "4.45", "32.36", "4.28"}
MAX_STREAM = 2 * 1024 * 1024
MAX_FIELDS = 4096
MARKERS = {"subject_4": "HX_DRAFT_TEST_004", "body_4a": "HX_BODY_004_A",
           "body_4b": "HX_BODY_004_B", "subject": "HX_DRAFT_TEST_001", "body": "HX_UNIQUE_BODY_928374",
           "subject_2": "HX_DRAFT_TEST_002", "body_2": "HX_UNIQUE_BODY_928375",
           "subject_3": "HX_DRAFT_TEST_003", "body_3": "HX_UNIQUE_BODY_928376",
           "send_subject": "HX_SEND_TEST_001", "send_body": "HX_SEND_BODY_928377"}
OUT = os.environ["DRAFT_CHECK_LOG"]
report = None
timer = None
seconds = 20 * 60
counts = Counter()


def emit(event, **details):
    if report is not None and not report.closed:
        print(json.dumps(dict(at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), event=event,
                              **details)), file=report, flush=True)


def running():
    global report, timer
    # mitmdump reloads addons in place. Keep each segment separate and
    # preserve the original deadline across a diagnostic adjustment.
    path = OUT
    remaining = seconds
    if os.path.exists(OUT):
        remaining = max(0, min(seconds, int(os.stat(OUT).st_birthtime + seconds - time.time())))
        path = OUT + "." + str(time.time_ns()) + ".jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(remaining, ctx.master.shutdown)
    emit("started", duration_seconds=remaining, schema=2, aliases="per_segment")


def done():
    global report
    if timer:
        timer.cancel()
    if report:
        emit("stopped", counts=dict(counts))
        report.close()
        report = None


def mail_host(req, sni=None):
    """Local capture can identify a connection by IP instead of its HTTP name."""
    if not req:
        return False
    host = req.host.lower()
    if sni and sni.lower() not in HOSTS:
        return False
    if host in HOSTS:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(sni and req.pretty_host.lower() == sni.lower())


def route(flow):
    req = flow.request
    if not mail_host(req, flow.client_conn.sni):
        return None
    path = req.path.split("?", 1)[0].lower()
    if path.endswith("/servicechannel.hxs"):
        return "hx"
    return None


def markers(data):
    return [name for name, text in MARKERS.items()
            if any(text.encode(enc) in data for enc in ("ascii", "utf-16le", "utf-16be"))]


def reference(raw):
    return hashlib.blake2s(raw, key=_ALIAS_KEY, digest_size=12).hexdigest()


def inspect_payload(data, request, root, *, document_start=None):
    """Walk an already validated application document, never the envelope."""
    start = 20 if request else 0
    if document_start is None:
        document_start = start + 12 + int.from_bytes(data[start:start+4], "little")
    pos = document_start + len(hx_summary.HEADER)
    page = 0
    stack = []
    hits, fields = [], []
    shape = Counter()
    skipped = 0
    # Ordinals distinguish siblings in a batch, e.g. several message records.
    parents = [Counter()]
    indexes = []
    while pos < len(data):
        token = data[pos]
        pos += 1
        if token == 0:
            page = data[pos]
            pos += 1
        elif token == 1:
            stack.pop()
            parents.pop()
            indexes.pop()
            if not stack:
                break
        elif token in (2, 0xC2, 3, 0xC1, 0xC3):
            path = "/".join(stack)
            if token in (2, 0xC2):
                end, _ = hx_summary.read_uint(data, pos)
            elif token == 0xC3:
                pos, length = hx_summary.read_uint(data, pos)
                end = pos + length
            else:
                end = data.index(b"\0", pos)
            raw = data[pos:end]
            pos = end + (token in (3, 0xC1))
            if token in (3, 0xC1, 0xC3) and len(hits) < 32:
                for name in markers(raw):
                    hits.append({"marker": name, "tags": path, "type": token,
                                 "index": list(indexes)})
            # Track only candidate ID, folder and state fields and numeric
            # controls. Other strings and opaque mail data get no aliases.
            candidate = (token in (2, 0xC2) or stack[-1].startswith("21.")
                         or "20.9" in stack or "20.8" in stack
                         or stack[-1] in {"51.35", "40.6", "68.54"})
            if root not in ROOTS or not candidate or len(raw) > 4096:
                continue
            if len(fields) >= MAX_FIELDS:
                skipped += 1
                continue
            if token == 0xC1:
                offset, size = hx_summary.read_uint(raw, 0)
                if size + offset != len(raw):
                    continue
                raw = raw[offset:]
            field = {"tags": path, "index": list(indexes), "type": token,
                     "size": len(raw), "ref": reference(raw)}
            # Only this small folder category is observable as a number.
            # Item IDs, folder IDs, change markers and state remain aliased.
            if (path.endswith("/13.34/1.21/0.8") and token == 0xC2
                    and len(raw) == 1 and raw[0] < 16):
                field["folder_class"] = raw[0]
            fields.append(field)
        else:
            tag = f"{page}.{token & 63}"
            if len(stack) >= 48:
                raise ValueError("excessive nesting")
            path = "/".join(stack + [tag])
            if path in shape or len(shape) < 512:
                shape[path] += 1
            if token & 0x40:
                parents[-1][tag] += 1
                indexes.append(parents[-1][tag])
                stack.append(tag)
                parents.append(Counter())
    result = {"tags": shape}
    if hits:
        result["locations"] = hits
    if fields:
        result["fields"] = fields
    if skipped:
        result["fields_omitted"] = skipped
    return result


def describe(data, is_request):
    info = {}
    layout = hx_summary.analyze(data, is_request=is_request, fields=info)
    info.update(layout=layout, bytes=len(data), matches=[])
    if layout == "two_documents":
        try:
            info.update(inspect_payload(data, is_request, info["root"]))
            hits = {h["marker"] for h in info.get("locations", [])}
            info["matches"] = [name for name in MARKERS if name in hits]
        except (ValueError, IndexError):
            info["unparsed"] = True
    return info


def record(flow, direction, msg):
    if route(flow) != "hx":
        return
    details = describe(msg.get_content(strict=False) or b"", direction == "request")
    if direction == "response":
        details["status"] = msg.status_code
    emit(direction, protocol="hx", number=flow.metadata.get("draft_check_number"), **details)


def stream_summary(data):
    """Inspect only independently delimited, known documents in a sync stream."""
    size = len(data)
    if data.startswith(b"\x1f\x8b"):
        try:
            inflater = zlib.decompressobj(31)
            data = inflater.decompress(data, MAX_STREAM + 1)
            if len(data) > MAX_STREAM or not inflater.eof or inflater.unused_data:
                return {"bytes": size, "layout": "unsupported_gzip"}
        except zlib.error:
            return {"bytes": size, "layout": "invalid_gzip"}
    result = describe(data, False)
    if result["layout"] == "two_documents":
        return result
    frames = []
    pos = 0
    roots = Counter()
    for _ in range(64):
        start = data.find(hx_summary.HEADER, pos)
        if start < 0:
            break
        pos = start + len(hx_summary.HEADER)
        fields = {}
        try:
            end = hx_summary.document_end(data, start, fields)
            root = fields["root"]
            roots[root] += 1
            pos = end
            if root in ROOTS and len(frames) < 8:
                payload = inspect_payload(data, False, root, document_start=start)
                frames.append(dict(root=root, bytes=end-start, **payload))
        except (ValueError, IndexError, KeyError):
            continue
    result.update(document_counts=roots, frames=frames)
    return result


class SyncStream:
    """Forward bytes immediately. Only inspect bounded, complete Hx frames."""
    def __init__(self, request_number):
        self.number = request_number
        self.buffer = bytearray()
        self.size = 0
        self.finished = False

    def __call__(self, chunk):
        if self.finished:
            return chunk
        self.size += len(chunk)
        if chunk:
            if self.size <= MAX_STREAM:
                self.buffer.extend(chunk)
            else:
                self.buffer.clear()
        else:
            self.finish()
        return chunk

    def finish(self):
        if self.finished:
            return
        self.finished = True
        try:
            if self.size > MAX_STREAM:
                details = {"layout": "over_limit", "bytes": self.size}
            else:
                details = stream_summary(bytes(self.buffer))
            emit("sync_end", protocol="hx", number=self.number, **details)
        finally:
            self.buffer.clear()


number = 0


def client_connected(client):
    counts["connections"] += 1
    if counts["connections"] == 1:
        emit("first_connection")


def tls_clienthello(data):
    if (data.client_hello.sni or "").lower() in HOSTS:
        counts["mail_tls"] += 1
        if counts["mail_tls"] == 1:
            emit("first_mail_tls")


def request(flow):
    global number
    counts["http"] += 1
    if counts["http"] == 1:
        emit("first_http")
    if route(flow):
        counts["matched"] += 1
        number += 1
        flow.metadata["draft_check_number"] = number
        record(flow, "request", flow.request)


def responseheaders(flow):
    if route(flow) != "hx":
        return
    data = flow.request.get_content(strict=False) or b""
    fields = {}
    hx_summary.analyze(data, is_request=True, fields=fields)
    if fields.get("root") == "0.44":
        # Deliver the long-lived response as it arrives, without holding
        # the connection open waiting for the entire response body.
        flow.response.stream = SyncStream(flow.metadata.get("draft_check_number"))
        emit("sync_stream", number=flow.metadata.get("draft_check_number"),
             status=flow.response.status_code)


def response(flow):
    if isinstance(flow.response.stream, SyncStream):
        flow.response.stream.finish()
    elif not flow.response.stream:
        record(flow, "response", flow.response)


def error(flow):
    if isinstance(getattr(getattr(flow, "response", None), "stream", None), SyncStream):
        flow.response.stream.finish()
    if route(flow):
        emit("error", number=flow.metadata.get("draft_check_number"))
