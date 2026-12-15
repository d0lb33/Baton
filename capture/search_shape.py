"""Outlook search diagnostic. Retain tag shapes, small controls and synthetic filters only."""
import asyncio
from collections import Counter
import json
import os
import re
from pathlib import Path
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from exchange_mail import hx_frames as frames
from capture.folder_index import HOSTS, LIMIT

report = None
timer = None
FIXTURES = ("HX_ATTACHMENT_TEST_005", "HX_FILTER_TEST", "demo@example.org")


def running():
    global report, timer
    from mitmproxy import ctx
    fd = os.open(os.environ["HX_SEARCH_REPORT"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    report = os.fdopen(fd, "w")
    timer = asyncio.get_running_loop().call_later(600, ctx.master.shutdown)


def done():
    if timer:
        timer.cancel()
    if report:
        report.close()


def shape(doc):
    if not any(token.encode() in doc for token in FIXTURES) and b"isread:false" not in doc:
        return
    fields = frames._fields(doc)
    if next(fields)[0] != "32.36":
        return
    rows = []
    for path, value in fields:
        if value is None:
            item = None
        elif type(value) is int and 0 <= value <= 10000:
            item = value
        elif (path in {"32.36/60.42", "32.36/11.29", "32.36/7.40"}
              and isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9 ._-]{1,40}", value)):
            item = value
        elif path == "32.36/4.58" and type(value) is int:
            item = f"integer:{value.bit_length()}bits"
        elif isinstance(value,str):
            clean = value
            for term in FIXTURES:
                clean = clean.replace(term,"")
            for term in ("subject:", "hasattachments:", "hasattachments:yes", "yes", "isread:",
                         "false", "from:", "to:", "AND", "OR", "hasattachment:", "true", "unread:"):
                clean = clean.replace(term,"")
            if not clean.strip('() "'):
                item = value
            else:
                try:
                    uuid.UUID(value)
                    item = "uuid"
                except ValueError:
                    item = "str:" + str(len(value))
        elif isinstance(value,bytes):
            item = "bytes:" + str(len(value))
        else:
            item = "integer"
        rows.append([path,item])
    if any(path == "32.36/4.59" and isinstance(v,str)
           and ("isread:false" == v or any(t in v for t in FIXTURES)) for path,v in rows):
        return rows


def request(flow):
    req = flow.request
    if ((flow.client_conn.sni or req.host).lower() not in HOSTS or len(req.raw_content or b"") > LIMIT
            or not req.path.split("?",1)[0].lower().endswith("/servicechannel.hxs")):
        return
    try:
        _, doc = frames.split_request(req.get_content(strict=False) or b"")
        rows = shape(doc)
        if rows:
            num = int(req.headers.get("x-commandid", "0"))
            flow.metadata["search_shape"] = True
            print(json.dumps({"fields": rows, "operation": num}),file=report,flush=True)
    except (IndexError, ValueError, StopIteration):
        return


def response(flow):
    if not flow.metadata.get("search_shape") or len(flow.response.raw_content or b"") > LIMIT:
        return
    try:
        _, doc = frames.split(flow.response.get_content(strict=False) or b"")
        print(json.dumps({"page": {p:v for p,v in frames._fields(doc) if type(v) is int and p in
                                  ("32.36/20.19","32.36/32.38/32.39/6.52","32.36/32.38/32.39/17.34")},
                          "counts": Counter(p for p,v in frames._fields(doc) if v is None)}),
              file=report,flush=True)
    except (IndexError,ValueError):
        pass
