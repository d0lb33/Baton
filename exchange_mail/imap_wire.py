"""Shared IMAP wire value and status checks."""
import re

from . import MailError


def _invalid():
    return MailError("Unexpected IMAP response. Refresh the folder.", code="imap_invalid_response")


def _data(response):
    status, rows = response
    if status != "OK":
        raise MailError("The IMAP server could not complete the request.", code="imap_request_failed")
    if not isinstance(rows, list):
        raise _invalid()
    return rows


def _number(raw, minimum=1):
    if not isinstance(raw, bytes) or not re.fullmatch(rb"[0-9]{1,10}", raw) or not minimum <= int(raw) < 2**32:
        raise _invalid()
    return int(raw)


def _quote(raw):
    if not raw or re.search(rb"[\x00-\x1f\x7f]", raw):
        raise MailError("Invalid IMAP name or search term.", code="invalid_argument")
    return b'"' + raw.replace(b'\\', b'\\\\').replace(b'"', b'\\"') + b'"'


def _fetch_literals(rows):
    """Reassemble imaplib tuples when a label, the body or both are literals."""
    parts, body = [], None
    for item in rows:
        if isinstance(item, tuple):
            prefix, data = item
            if not isinstance(prefix, bytes) or not isinstance(data, bytes):
                raise _invalid()
            length = re.search(rb"\{(\d+)\}$", prefix)
            if not length or _number(length[1], 0) != len(data):
                raise _invalid()
            if re.search(rb"\bBODY\[[^\]]*\](?:<\d+>)? $", prefix[:length.start()], re.I):
                if body is not None:
                    raise _invalid()
                body = data
                parts.append(prefix)
            else:
                # Gmail may return an ASTRING literal instead of a quoted label.
                parts.append(prefix[:length.start()] + _quote(data))
        elif parts:
            if not isinstance(item, bytes) or not item.endswith(b")"):
                raise _invalid()
            if body is not None:
                yield b"".join([*parts, item]), body
            parts, body = [], None
    if parts:
        raise _invalid()
