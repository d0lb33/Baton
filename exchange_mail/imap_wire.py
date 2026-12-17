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
