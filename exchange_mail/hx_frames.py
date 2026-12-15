"""The length-delimited document pair inside one complete Hx service exchange.

Deliberately independent of login and the HTTP transport.
Also imported by the offline mitmdump addon, which has a limited Python runtime.
"""
from struct import Struct

HEADER = b"\x03\x01\x6a\x00"
ENVELOPE = HEADER + b"\x00\xff\x45"
MAX_DOCUMENT = 32 * 1024 * 1024
_LENGTHS = Struct("<III")
_START = b"\x13~StartOutlookFrame~"
_END = b"\x11~EndOutlookFrame~"


def pack(envelope, application):
    """Encode two already serialized WBXML documents as one inner frame."""
    if (not isinstance(envelope, bytes) or not isinstance(application, bytes)
            or not envelope.startswith(ENVELOPE) or not application.startswith(HEADER)
            or not len(ENVELOPE) < len(envelope) <= MAX_DOCUMENT
            or not len(HEADER) < len(application) <= MAX_DOCUMENT):
        raise ValueError("invalid Hx document pair")
    return (_LENGTHS.pack(len(envelope), len(application), len(envelope) + len(application))
            + envelope + application)


def split(frame, *, allow_empty=False):
    """Check all three lengths before slicing. No claims about service status."""
    if not isinstance(frame, bytes) or len(frame) < _LENGTHS.size:
        raise ValueError("truncated Hx header")
    first, second, total = _LENGTHS.unpack_from(frame)
    pos = _LENGTHS.size + first
    if (first + second != total or total != len(frame) - _LENGTHS.size
            or not len(ENVELOPE) < first <= MAX_DOCUMENT
            or not (allow_empty and second == 0 or len(HEADER) < second <= MAX_DOCUMENT)
            or not frame.startswith(ENVELOPE, _LENGTHS.size)
            or (second and not frame.startswith(HEADER, pos))):
        raise ValueError("invalid Hx document pair")
    return frame[_LENGTHS.size:pos], frame[pos:]


def request(envelope, application):
    """Wrap a fresh envelope and application document in request-only markers."""
    return _START + pack(envelope, application) + _END


def split_request(frame):
    if not isinstance(frame, bytes) or not frame.startswith(_START) or not frame.endswith(_END):
        raise ValueError("invalid Hx request markers")
    return split(frame[len(_START):-len(_END)])


def _uint(data, pos):
    value = 0
    for _ in range(10):
        if pos >= len(data):
            break
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 127)
        if byte < 128:
            return pos, value
    raise ValueError("invalid Hx integer")


def _length(n):
    parts = [n & 127]
    while n >= 128:
        n >>= 7
        parts.append(128 | (n & 127))
    return bytes(reversed(parts))


def _fields(data):
    """Yield dotted tag paths and scalar values. None marks a new element."""
    if not data.startswith(HEADER) or len(data) > MAX_DOCUMENT:
        raise ValueError("invalid Hx document")
    pos, page, stack = len(HEADER), 0, []
    while pos < len(data):
        token = data[pos]
        pos += 1
        if token == 0 and pos < len(data):
            page = data[pos]
            pos += 1
            continue
        if token == 1 and stack:
            stack.pop()
        elif token < 128 and (token & 63) >= 5:
            if len(stack) >= 64:
                raise ValueError("excessive Hx nesting")
            stack.append(f"{page}.{token & 63}")
            yield "/".join(stack), None
            if token & 64:
                continue
            stack.pop()
        elif stack and token in (2, 0xC2, 3, 0xC1, 0xC3):
            if token in (2, 0xC2):
                pos, value = _uint(data, pos)
            elif token == 3:
                end = data.index(0, pos)
                value = data[pos:end].decode("utf-8")
                pos = end + 1
            else:
                pos, size = _uint(data, pos)
                end = pos + size
                if end > len(data):
                    raise ValueError("truncated Hx value")
                value = data[pos:end]
                pos = end
                if token == 0xC1:
                    if data[pos:pos+1] != b"\0":
                        raise ValueError("invalid Hx string length")
                    value = value.decode("utf-8")
                    pos += 1
            yield "/".join(stack), value
        else:
            raise ValueError("unsupported Hx token")
        if not stack:
            if pos != len(data):
                raise ValueError("trailing Hx data")
            return
    raise ValueError("incomplete Hx document")


# Direct children echoed by all completed exchanges in the first capture.
# Only 255.15 was unique per request. None of these proves service success.
_ECHO = {f"255.5/255.{tag}": (str if tag == 8 else int) for tag in (6, 7, 8, 13, 15, 37)}
FAMILY = "255.5/255.8"
REQUEST_ID = "255.5/255.15"
_STATUS = "255.5/255.11"
_EXCEPTION = "255.5/255.12"


def service_status(envelope):
    """Read a single integer status. Never return service exception text."""
    if not isinstance(envelope, bytes) or not envelope.startswith(ENVELOPE):
        raise ValueError("invalid Hx reply envelope")
    seen = set()
    status = None
    exception = False
    for path, value in _fields(envelope):
        if path.startswith((_STATUS + "/", _EXCEPTION + "/")):
            raise ValueError("nested Hx status field")
        if path not in (_STATUS, _EXCEPTION):
            continue
        if value is None:
            if path in seen:
                raise ValueError("duplicate Hx status field")
            seen.add(path)
        elif path == _STATUS:
            if status is not None or type(value) is not int:
                raise ValueError("invalid Hx status")
            status = value
        elif value not in ("", b""):
            exception = True
    if status is None or (status == 0 and exception):
        raise ValueError("missing or contradictory Hx status")
    return status


def correlation(envelope):
    """Return an ephemeral comparison key. Do not log or persist it."""
    if not isinstance(envelope, bytes) or not envelope.startswith(ENVELOPE):
        raise ValueError("invalid Hx envelope")
    fields = {}
    for path, value in _fields(envelope):
        if path not in _ECHO:
            continue
        if value is None:
            if path in fields:
                raise ValueError("duplicate Hx correlation field")
            fields[path] = None
        elif type(value) is _ECHO[path] and fields[path] is None:
            fields[path] = value
        else:
            raise ValueError("invalid Hx correlation field")
    if any(fields.get(path) is None for path in _ECHO):
        raise ValueError("incomplete Hx envelope")
    return fields


def paired_documents(outbound, inbound):
    """Check a single request/reply pair without returning envelope metadata."""
    outgoing, request_doc = split_request(outbound)
    incoming, response_doc = split(inbound)
    if correlation(outgoing) != correlation(incoming):
        raise ValueError("unmatched Hx response")
    if service_status(incoming) != 0:
        raise ValueError("unsuccessful Hx response")
    return request_doc, response_doc
