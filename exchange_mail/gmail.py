"""Gmail IMAP extensions. See https://developers.google.com/workspace/gmail/imap/imap-extensions."""
import base64
from hashlib import sha256
import hmac
import re

from . import MailError
from .imap_wire import _invalid


REFERENCE_PATTERN = r"^gmail1\.([0-9a-f]{32})\.([1-9][0-9]{0,19})$"
FIELDS = "X-GM-MSGID X-GM-THRID X-GM-LABELS"
ALIASES = {"all": "allmail", "archive": "allmail", "starred": "flagged",
           "spam": "junk", "trash": "deleteditems", "sent": "sentitems"}


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value) and int(value) < 2**64


def reference(account, message_id):
    if not valid_id(message_id):
        raise _invalid()
    # A checksum catches cross-profile reuse. Authentication still comes from the IMAP session.
    checksum = sha256(f"gmail1\0{account}\0{message_id}".encode()).hexdigest()[:32]
    return f"gmail1.{checksum}.{message_id}"


def parse_reference(value, account=None):
    match = re.fullmatch(REFERENCE_PATTERN, value) if isinstance(value, str) else None
    if (not match or not valid_id(match[2]) or
            (account is not None and not hmac.compare_digest(value, reference(account, match[2])))):
        raise MailError("Check the saved Gmail reference and selected account.", code="invalid_email_id")
    return match[2]


def encode_label(display):
    """Encode the name only. The caller must quote it as an IMAP string."""
    if not isinstance(display, str) or not display or not display.isprintable():
        raise MailError("Choose a printable Gmail label.", code="invalid_arguments")

    def utf7(match):
        token = base64.b64encode(match[0].encode("utf-16-be")).rstrip(b"=").replace(b"/", b",")
        return "&" + token.decode() + "-"

    return re.sub(r"[^\x20-\x7e]+", utf7, display.replace("&", "&-")).encode("ascii")


def decode_label(raw):
    def decode(match):
        token = match[1].replace(b",", b"/")
        if not token:
            return b"&"
        return base64.b64decode(token + b"=" * (-len(token) % 4), validate=True).decode("utf-16-be").encode()

    try:
        if raw.isascii():
            raw = re.sub(rb"&([a-zA-Z0-9+,]*)-", decode, raw)
        result = raw.decode("utf-8")
    except ValueError:
        raise _invalid() from None
    if not result or not result.isprintable():
        raise _invalid()
    return result


def _labels(data, start):
    """Consume a single parenthesized list of atoms and quoted IMAP strings."""
    labels = []
    pos = start
    while pos < len(data):
        if data[pos] == ord(")"):
            return labels, pos + 1
        if data[pos] == ord(" "):
            pos += 1
            continue
        if data[pos] == ord('"'):
            token = re.compile(rb'"((?:[^"\\]|\\["\\])*)"').match(data, pos)
            if not token:
                raise _invalid()
            raw = re.sub(rb'\\(["\\])', rb'\1', token[1])
        else:
            token = re.compile(rb'[^()\s"{}]+').match(data, pos)
            if not token:
                raise _invalid()
            raw = token[0]
        pos = token.end()
        if data[pos:pos + 1] not in (b" ", b")"):
            raise _invalid()
        labels.append(decode_label(raw))
    raise _invalid()


def metadata(data):
    """Strip labels before interpreting any protocol field, even UID or FLAGS."""
    marker = re.search(rb"(?<=[ (])X-GM-LABELS +\(", data, re.I)
    if not marker:
        return data, None
    labels, end = _labels(data, marker.end())
    data = data[:marker.start()] + data[end:]
    if re.search(rb"(?<=[ (])X-GM-LABELS\b", data, re.I):
        raise _invalid()

    def attr(key):
        values = re.findall(rb"(?<=[ (])" + key + rb" +([^ )]+)", data, re.I)
        if len(values) != 1 or not values[0].isascii() or not valid_id(values[0].decode()):
            raise _invalid()
        return values[0].decode()

    message = attr(b"X-GM-MSGID")
    thread = attr(b"X-GM-THRID")
    categories = [label for label in labels if not label.lower().startswith(("\\", "[gmail]/", "[googlemail]/"))]
    return data, dict(gmail_message_id=message, gmail_thread_id=thread, gmail_labels=labels,
                      conversation_id="gmail-thread:" + thread, categories=categories)


def cached_local(box, message):
    row = box.db.execute("""
        SELECT id FROM messages WHERE account=? AND json_extract(summary,'$.gmail_message_id')=?
        ORDER BY (details IS NOT NULL) DESC, id DESC LIMIT 1
    """, (box.account, message)).fetchone()
    if not row:
        raise MailError("Gmail message unavailable locally. Try a live read.", code="message_not_found")
    return row[0]


def unique_hits(search, query, options):
    """Deduplicate after local filters but before applying the requested page."""
    options = dict(options)
    limit = options.pop("limit", 20)
    offset = options.pop("offset", 0)
    if not 1 <= limit <= 1000 or offset < 0:
        raise MailError("Use a limit of 1–1000 and a nonnegative offset.", code="invalid_page")
    rows, seen = [], set()
    start = 0
    while len(rows) < limit:
        batch = search(query=query, folder="all", offset=start, limit=200, **options)
        for msg in batch:
            key = msg.get("gmail_message_id") or msg["id"]
            if key in seen:
                continue
            seen.add(key)
            if len(seen) > offset:
                rows.append(msg)
                if len(rows) == limit:
                    break
        if len(batch) < 200:
            break
        start += len(batch)
    return rows
