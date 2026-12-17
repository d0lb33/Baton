"""Passive Outlook calendar discovery. Keep only protocol shapes and coarse route classes."""
import asyncio
from collections import Counter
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

CHANNEL = "/outlookservice/servicechannel.hxs"
SKIP = {"224.59", "2.6", "1.62", "0.34", "0.41", "2.34", "13.31", "4.45", "2.28"}
ROUTES = ("calendars", "calendar", "calendarview", "events", "event", "appointments",
          "getcalendarview", "getcalendarfolders", "getcalendars", "getevents",
          "syncfolderitems", "finditem", "getuseravailability", "freebusy", "getcalendaritems")
seq = itertools.count(1)
report = timer = None
remaining = 2000
routes = Counter()


def emit(event, **fields):
    global remaining
    if report and not report.closed and remaining > 0:
        remaining -= 1
        print(json.dumps(dict(event=event, at=round(time.monotonic(), 3), **fields)), file=report, flush=True)


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_CALENDAR_REPORT"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(300, ctx.master.shutdown)
    emit("started")


def done():
    if timer:
        timer.cancel()
    if report and not report.closed:
        print(json.dumps(dict(event="stopped", at=round(time.monotonic(), 3),
                              routes=routes, limit_reached=not remaining)), file=report)
        report.close()


def single_values(doc, wanted):
    """Fail closed on repeated or missing fields in the candidate request."""
    values = {}
    for path, value in frames._fields(doc):
        if path in wanted:
            if value is None:
                if path in values:
                    raise ValueError
            elif path not in values or values[path] is not None:
                raise ValueError
            values[path] = value
    if values.keys() != wanted or None in values.values():
        raise ValueError
    return values


START, END, TARGET = "91.17/5.35", "91.17/5.46", "91.17/102.12"
GROUP = "91.17/91.26"
ITEM = GROUP + "/112.23"
DAY = 86400 * 10_000_000


def range_summary(request_doc, reply_doc):
    """Measure one target and its intervals without returning addresses, text or dates."""
    query = single_values(request_doc, {START, END, TARGET})
    low, high, target = query[START], query[END], query[TARGET]
    if (type(low) is not int or type(high) is not int or low >= high
            or not isinstance(target, str) or not target):
        raise ValueError
    peer = single_values(reply_doc, {GROUP + "/5.50"})[GROUP + "/5.50"]
    if not isinstance(peer, str) or not peer:
        raise ValueError
    counts = Counter()
    bounds = None

    def finish():
        if bounds is None:
            return
        start, end = bounds.get(ITEM + "/5.35"), bounds.get(ITEM + "/5.46")
        if type(start) is not int or type(end) is not int or start >= end:
            counts["invalid"] += 1
        elif start < high and end > low:
            counts["overlapping"] += 1
        else:
            counts["outside"] += 1

    groups = 0
    for path, value in frames._fields(reply_doc):
        if path == GROUP and value is None:
            groups += 1
        if path == ITEM and value is None:
            finish()
            bounds = {}
        elif bounds is not None and path in (ITEM + "/5.35", ITEM + "/5.46"):
            if path in bounds and (value is None or bounds[path] is not None):
                raise ValueError
            bounds[path] = value
    finish()
    if groups != 1:
        raise ValueError
    days, remainder = divmod(high - low, DAY)
    return dict(target_matches=target.casefold() == peer.casefold(),
                whole_days=days if not remainder and 1 <= days <= 366 else None, intervals=counts)


def shape(doc):
    fields = frames._fields(doc)
    root, _ = next(fields)
    if root in SKIP:
        return None
    tags = Counter()
    kinds = {}
    for i, (path, value) in enumerate(fields):
        if i >= 150000:
            raise ValueError
        if path.count("/") > 8 or (len(tags) >= 300 and path not in tags):
            continue
        if value is None:
            tags[path] += 1
        elif isinstance(value, bytes):
            kinds[path] = "opaque"
        elif isinstance(value, str):
            kinds[path] = "text"
        elif 600000000000000000 <= value <= 700000000000000000:
            kinds[path] = "possible_ticks"
        else:
            kinds[path] = "number"
    return dict(root=root, tags=tags, kinds=kinds)


def tls_clienthello(data):
    if (data.client_hello.sni or "").lower() in HOSTS:
        emit("exchange_tls")


def tls_failed_client(data):
    if (data.conn.sni or "").lower() in HOSTS:
        emit("exchange_tls_failed")


def request_pair(req):
    raw = req.raw_content or b""
    encoding = req.headers.get("content-encoding", "").lower()
    if len(raw) > LIMIT or encoding not in ("", "identity", "gzip"):
        raise ValueError
    if encoding == "gzip":
        decoder = zlib.decompressobj(31)
        raw = decoder.decompress(raw, LIMIT + 1)
        if len(raw) > LIMIT or not decoder.eof or decoder.unused_data:
            raise ValueError
    return frames.split_request(raw)


def request(flow):
    flow.metadata.pop("calendar_shape", None)
    req = flow.request
    if not remaining or (flow.client_conn.sni or req.host).lower() not in HOSTS:
        return
    path = req.path.partition("?")[0].lower()
    transport = "mail" if path == CHANNEL else "hx" if re.fullmatch(
        r"/[^/]+/hxservice/servicechannel[.]hxs", path) else None
    if not transport:
        # Compare transports without reading other bodies, query strings or raw URLs.
        parts = set(re.split("[/.()]", path))
        route = next((name for name in ROUTES if name in parts), "other")
        route = "ews" if path.startswith("/ews/") else route
        routes[route] += 1
        if routes[route] <= 30:
            emit("http", route=route)
        return
    n = next(seq)
    try:
        envelope, doc = request_pair(req)
        fields = shape(doc)
        if fields is None:
            return
        family = frames.correlation(envelope)[frames.FAMILY]
        cmd = req.headers.get("x-commandid", "")
        flow.metadata["calendar_shape"] = n
        emit("request", n=n, transport=transport, command=int(cmd) if re.fullmatch("[0-9]{1,5}", cmd) else None,
             family=family if family in ("sync", "search", "fetch", "remotef") else "other", **fields)
    except (ValueError, IndexError, StopIteration, KeyError, zlib.error):
        emit("unparsed_request", n=n)


class CalendarStream(Stream):
    def __init__(self, n, encoding, envelope, candidate=None):
        super().__init__(n, encoding)
        self.expected = frames.correlation(envelope)
        self.candidate = candidate

    def on_frame(self, envelope, doc):
        if frames.correlation(envelope) != self.expected:
            emit("unmatched", n=self.n)
            return
        status = frames.service_status(envelope)
        if status:
            emit("service_error", n=self.n, status=status)
            return
        fields = shape(doc) if doc else dict(root="empty")
        if fields:
            if self.candidate and fields["root"] == "91.17":
                try:
                    fields["range"] = range_summary(self.candidate, doc)
                except ValueError:
                    fields["range"] = "unverified"
            emit("reply", n=self.n, status=status, **fields)

    def on_error(self):
        emit("unparsed_response", n=self.n)


def make_stream(flow):
    n = flow.metadata.get("calendar_shape")
    if n is None or flow.response.status_code != 200 or not remaining:
        return None
    encoding = flow.response.headers.get("content-encoding", "").lower()
    if encoding in ("", "identity", "gzip"):
        try:
            envelope, doc = request_pair(flow.request)
            candidate = (flow.request.headers.get("x-commandid") == "20338"
                         and next(frames._fields(doc))[0] == "91.17")
            return CalendarStream(n, encoding, envelope, doc if candidate else None)
        except (ValueError, zlib.error):
            pass
    flow.metadata.pop("calendar_shape", None)
    emit("unparsed_response", n=n)


def responseheaders(flow):
    stream = make_stream(flow)
    if stream:
        flow.response.stream = stream


def response(flow):
    if "calendar_shape" not in flow.metadata:
        return
    n = flow.metadata["calendar_shape"]
    if flow.response.status_code != 200:
        emit("http_error", n=n, status=flow.response.status_code)
    elif flow.response.raw_content and len(flow.response.raw_content) <= LIMIT:
        stream = make_stream(flow)
        if stream:
            stream(flow.response.raw_content)
