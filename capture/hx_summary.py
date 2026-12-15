"""Offline Outlook service-channel structural counts, never payload values.

Run with mitmdump -q -n -r FILE.flows -s capture/hx_summary.py
"""
from collections import Counter
import json
import os
import time

# WBXML 1.3, unknown public ID, UTF-8, empty string table.
HEADER = b"\x03\x01\x6a\x00"
stats = Counter()
timeline = []
context = []
# Only emit known categorical values. Other fields can include private data.
LABELS = {k.encode(): k for k in ("fetch", "sync", "search", "remotef")}


def read_uint(data, pos):
    number = 0
    for _ in range(10):
        byte = data[pos]
        pos += 1
        number = (number << 7) | (byte & 127)
        if byte < 128:
            return pos, number
    raise ValueError("invalid length")


def document_end(data, start, fields=None):
    """Return the first byte after the root. Skip values and do not decode text.

    The 0xc1 / 0xc2 handling is an empirical Outlook extension hypothesis,
    not part of generic WBXML. No field names or operations are assumed.
    """
    if not data.startswith(HEADER, start):
        raise ValueError("unrecognized header")
    pos = start + len(HEADER)
    depth = 0
    page = 0
    child = None
    while pos < len(data):
        token = data[pos]
        pos += 1
        if token == 0:  # SWITCH_PAGE
            page = data[pos]
            pos += 1
        elif token == 1:  # END
            if not depth:
                raise ValueError("unbalanced end")
            depth -= 1
            if not depth:
                return pos
        elif token in (3, 0xC1) and depth:  # NUL-terminated
            end = data.index(b"\x00", pos)
            if (fields is not None and depth == 2 and fields.get("root") == "255.5"
                    and child == (255, 8) and end - pos <= 8):
                fields["label"] = LABELS.get(data[pos:end], "unknown")
            pos = end + 1
        elif token == 0xC3 and depth:  # OPAQUE
            pos, size = read_uint(data, pos)
            pos += size
        elif token in (2, 0xC2) and depth:  # variable-width integer
            pos, _ = read_uint(data, pos)
        elif token < 0x80 and (token & 63) >= 5:  # tag without attributes
            if fields is not None:
                if depth == 0:
                    fields["root"] = f"{page}.{token & 63}"
                elif depth == 1:
                    child = page, token & 63
            if token & 0x40:
                depth += 1
            elif not depth:
                return pos
        else:
            raise ValueError("unsupported token")
    raise ValueError("incomplete document")


def analyze(data, *, is_request, fields=None):
    # Observed layout only. Check the candidate boundary against both headers.
    prefix, trailer = (20, 18) if is_request else (0, 0)
    first = prefix + 12
    span = int.from_bytes(data[prefix:prefix + 4], "little")
    second = first + span
    if span < 16 or not data.startswith(HEADER, first) or not data.startswith(HEADER, second):
        return "unknown_layout"
    envelope, payload = {}, {}
    try:
        end_first = document_end(data, first, envelope)
        end_second = document_end(data, second, payload)
    except (ValueError, IndexError):
        return "two_headers_unparsed"
    if end_first != second or end_second != len(data) - trailer:
        return "two_headers_partial"
    if fields is not None:
        fields.update(root=payload["root"], label=envelope.get("label", "unknown"))
    return "two_documents"


def record(flow, failed):
    req = flow.request
    if not req or not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs"):
        return
    fields = {}
    data = req.get_content(strict=False) or b""
    layout = analyze(data, is_request=True, fields=fields)
    if failed:
        stats["failed"] += 1
        outcome = "failed"
    else:
        stats["exchanges"] += 1
        if "macoutlook/" in req.headers.get("user-agent", "").lower():
            stats["mac_outlook"] += 1
        if flow.response.status_code == 200:
            stats["http_ok"] += 1
        stats["request_" + layout] += 1
        body = flow.response.get_content(strict=False) or b""
        outcome = analyze(body, is_request=False) if body else "empty"
        stats["response_" + outcome] += 1
    if os.environ.get("HX_TIMELINE") == "1":
        at = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(flow.timestamp_start))
        if not failed and flow.error:
            fields["also_error"] = True
        if fields.get("root") == "8.51" and b"outlookmac.people.compose\x00" in data:
            fields["context"] = "compose_people_search"
        timeline.append(dict(fields, at=at, request=layout, response=outcome))


def view_context(req):
    """Only classify view/edit hints, never return identifiers or free-form text."""
    path = req.path.split("?", 1)[0].lower()
    if "/api/v1/" not in path or not req.host.lower().endswith(".office.com"):
        return
    if "search" not in req.host.lower() + path:
        return
    try:
        doc = json.loads(req.get_content(strict=False))
        for entity in doc.get("entityRequests", []):
            if entity.get("entityType") != "Prompt":
                continue
            attributes = entity["context"]["intentContext"]["attributes"]
            values = {a.get("key") or a.get("name") or a.get("attributeName"): a.get("value")
                      for a in attributes}
            scenario = values.get("ScenarioContext")
            if scenario in ("DraftNew", "Edit", "View") and values.get("EntityType") == "Message":
                return {"scenario": scenario, "has_item_id": bool(values.get("ItemID"))}
    except (TypeError, ValueError, AttributeError, KeyError):
        return


def response(flow):
    record(flow, False)
    if os.environ.get("HX_TIMELINE") == "1" and flow.request:
        hint = view_context(flow.request)
        if hint:
            hint["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(flow.timestamp_start))
            context.append(hint)


def error(flow):
    # Offline playback emits both hooks for flows with a response and a late error.
    if flow.response is None:
        record(flow, True)


def done():
    report = dict(stats)
    if timeline:
        report["timeline"] = sorted(timeline, key=lambda row: row["at"])
    if context:
        report["view_hints"] = sorted(context, key=lambda row: row["at"])
    print(json.dumps(report, sort_keys=True))
