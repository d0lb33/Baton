"""Hx mail application documents. This layer never handles HTTP or sign-in data."""
from dataclasses import dataclass

from .hx import HEADER, MAX_DOCUMENT, _length, draft_fields


@dataclass(frozen=True, repr=False)
class FetchOptions:
    """The two 31.x strings and repeated 68.54 options from the application session."""
    field_21: str
    field_22: str
    properties: tuple[bytes, ...]


class _Writer:
    def __init__(self):
        self.buf = bytearray(HEADER)
        self.page = 0

    def tag(self, page, tag, *, empty=False):
        if page != self.page:
            self.buf.extend((0, page))
            self.page = page
        self.buf.append(tag if empty else tag | 64)

    def end(self):
        self.buf.append(1)

    def binary(self, page, tag, value):
        if not isinstance(value, bytes) or not 0 < len(value) <= 4096:
            raise ValueError("invalid Hx reference")
        self.tag(page, tag)
        self.buf.append(0xc3)
        self.buf.extend(_length(len(value)))
        self.buf.extend(value)
        self.end()

    def number(self, page, tag, value):
        if type(value) is not int or not 0 <= value < 2**64:
            raise ValueError("invalid Hx number")
        self.tag(page, tag)
        self.buf.append(0xc2)
        self.buf.extend(_length(value))
        self.end()

    def text(self, page, tag, value):
        if not isinstance(value, str) or "\0" in value:
            raise ValueError("invalid Hx text")
        self.tag(page, tag)
        self.buf.append(3)
        self.buf.extend(value.encode())
        self.buf.append(0)
        self.end()

    def finish(self):
        self.end()
        if len(self.buf) > MAX_DOCUMENT:
            raise ValueError("oversized Hx request")
        return bytes(self.buf)


def fetch(item, options: FetchOptions):
    """Single 13.31 full fetch with zero prior body markers."""
    w = _Writer()
    w.tag(13, 31)
    w.tag(18, 10)
    w.binary(21, 27, item)
    w.number(30, 28, 0)
    w.number(30, 29, 0)
    w.end()
    w.number(22, 8, 2)
    w.number(30, 20, 1)
    w.number(31, 12, 0)
    w.number(31, 38, 1)
    w.text(31, 21, options.field_21)
    w.text(31, 22, options.field_22)
    w.number(33, 16, 1)
    if len(options.properties) != 9:
        raise ValueError("unsupported Hx fetch profile")
    for prop in options.properties:
        if not isinstance(prop, bytes) or len(prop) != 16:
            raise ValueError("invalid Hx property")
        w.binary(68, 54, prop)
    return w.finish()


def move(item, destination):
    w = _Writer()
    w.tag(4, 45)
    w.binary(21, 27, item)
    w.tag(4, 42)
    w.binary(21, 27, destination)
    w.end()
    w.number(42, 57, 0)
    return w.finish()


def mark_read(item, is_read):
    if type(is_read) is not bool:
        raise ValueError("expected a boolean read state")
    w = _Writer()
    w.tag(2, 28)
    w.binary(21, 27, item)
    w.number(2, 29, int(is_read))
    return w.finish()


def create_attachment(item, name, data, content_type, *, content_id=None):
    """One CreateAttachmentDraft, optionally an inline signature image. No filesystem access."""
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_DOCUMENT - 4096:
        raise ValueError("invalid attachment size")
    w = _Writer()
    w.tag(0, 34)
    w.binary(21, 33, item)
    w.tag(0, 35)
    w.text(0, 36, name)
    w.tag(0, 37)
    w.buf.append(0xc3)
    w.buf.extend(_length(len(data)))
    w.buf.extend(data)
    w.end()
    w.number(0, 38, int(content_id is not None))
    if content_id is None:
        w.tag(0, 39, empty=True)
    else:
        w.text(0, 39, content_id)
    w.text(14, 50, content_type)
    w.end()
    return w.finish()


def remove_attachment(item, attachment):
    w = _Writer()
    w.tag(0, 41)
    w.binary(21, 33, item)
    w.binary(21, 43, attachment)
    return w.finish()


def files(keys, *, ranges=()):
    """Whole file references precede any (key, offset, length) range requests."""
    all_keys = [*keys, *(key for key, _, _ in ranges)]
    if not 1 <= len(all_keys) <= 5 or len(set(all_keys)) != len(all_keys):
        raise ValueError("expected one to five distinct Hx files")
    w = _Writer()
    w.tag(2, 34)
    for key in keys:
        w.binary(21, 27, key)
    for key, offset, length in ranges:
        if offset < 0 or not 0 < length < MAX_DOCUMENT:
            raise ValueError("invalid Hx range")
        w.tag(34, 11)
        w.binary(21, 27, key)
        w.number(3, 5, offset)
        w.number(25, 57, length)
        w.end()
    return w.finish()


def file_range(key, offset, length):
    return files([], ranges=[(key, offset, length)])


def draft(subject, body, *, item=None, recipients=None, parent=None, reply_all=False,
          original_html=None, body_format="plain"):
    fields = draft_fields(subject, body, original_html=original_html, body_format=body_format)
    return save_draft(fields, item=item, recipients=recipients, parent=parent, reply_all=reply_all)


def save_draft(fields, *, item=None, recipients=None, parent=None, reply_all=False):
    """SaveDraft only. Reply creation binds both immutable references to one message."""
    w = _Writer()
    w.tag(2, 6)
    if parent is not None:
        w.binary(21, 29, parent)
    else:
        w.tag(21, 29, empty=True)
    w.tag(2, 11)
    if item is None:
        w.tag(21, 27, empty=True)
    else:
        w.binary(21, 27, item)
    w.buf.extend(b"\x00\x00" + fields)
    w.page = 0
    w.number(1, 51, 1)
    if item is None or recipients is not None:
        for index, field in enumerate(("to", "cc", "bcc")):
            values = (recipients or {}).get(field, [])
            for address in values:
                w.tag(1, 53 + index)
                w.text(0, 36, address)
                w.text(0, 59, address)
                w.number(0, 8, 1)
                w.end()
            w.number(14, 43 + index, int(not values))
    w.tag(2, 53)
    w.tag(0, 36, empty=True)
    w.tag(0, 59, empty=True)
    w.end()
    if item is None:
        if parent is not None:
            w.binary(21, 33, parent)
        else:
            w.tag(21, 33, empty=True)
    for page, tag in ((1, 15), (9, 5), (9, 7), (17, 5), (17, 61)):
        w.number(page, tag, int((page, tag) == (17, 61) and parent is not None))
    w.tag(17, 63)
    w.number(18, 6, 3155378975999999999)
    w.end()
    w.tag(6, 26, empty=True)
    w.number(38, 43, 0)
    w.end()
    w.number(2, 12, (1 if reply_all else 2) if parent is not None and item is None else 0)
    return w.finish()


def _submit(item, attachments, ticks):
    """SendMessage references the saved recipients. Only call after draft verification."""
    w = _Writer()
    w.tag(1, 62)
    w.tag(21, 29, empty=True)
    w.tag(0, 42)
    w.binary(21, 27, item)
    w.number(1, 51, 1)
    w.tag(2, 53)
    w.tag(0, 36, empty=True)
    w.tag(0, 59, empty=True)
    w.end()
    w.number(17, 5, 0)
    w.number(17, 61, 0)
    w.tag(17, 63)
    w.number(18, 6, ticks)
    w.end()
    w.tag(6, 26, empty=True)
    w.number(38, 43, 0)
    w.number(38, 5, 0)
    w.end()
    w.number(2, 12, 0)
    w.number(2, 5, 0)
    for key in attachments:
        w.binary(21, 43, key)
    w.number(56, 5, 1)
    return w.finish()


def search(query, *, folder=None, limit=25, offset=0, search_ids=None):
    """Keep search IDs across pages but issue a fresh request ID for each call."""
    from datetime import datetime, timezone
    from uuid import uuid4
    if not query.strip() or len(query) > 2048 or not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise ValueError("Invalid search page")
    w = _Writer()
    w.tag(32, 36)
    search_id, logical_id = search_ids or (str(uuid4()), str(uuid4()))
    w.text(18, 47, search_id)
    w.number(4, 58, int(datetime.now(timezone.utc).timestamp() * 10_000_000) + 621355968000000000)
    w.text(18, 48, logical_id)
    w.text(19, 24, datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="milliseconds"))
    w.text(11, 29, "UTC")
    w.number(19, 31, 0)
    w.text(60, 42, "outlookmac.email")
    w.text(4, 59, query)
    w.tag(32, 37)
    w.number(32, 13, 0)
    w.number(17, 34, offset)
    w.number(17, 41, 2)
    w.number(3, 35, limit)
    w.number(20, 51, min(7, limit))
    w.number(20, 52, 1)
    if folder is not None:
        w.binary(21, 38, folder)
    w.number(27, 14, 0)
    w.number(33, 13, 1)
    w.number(28, 17, 2)
    if not offset:
        w.number(60, 34, 10)
    w.tag(60, 18, empty=True)
    w.number(5, 8, 0)
    w.number(54, 46, 1)
    w.number(54, 46, 2)
    w.end()
    w.text(31, 47, str(uuid4()))
    w.tag(25, 50)
    w.number(25, 51, 0)
    w.number(32, 6, 0)
    w.end()
    w.text(7, 40, "en-US")
    return w.finish()


def get_folders():
    """GetFolder needs an explicit empty ImmFolderId to request the mailbox tree."""
    w = _Writer()
    w.tag(4, 30)
    w.tag(21, 44, empty=True)
    return w.finish()


def folder_change(name, *, parent=None, target=None):
    """Outlook uses an empty parent element for a top-level folder."""
    w = _Writer()
    if target is None:
        w.tag(2, 19)
        w.tag(1, 38)
        if parent is None:
            w.tag(21, 27, empty=True)
        else:
            w.binary(21, 27, parent)
    else:
        w.tag(4, 50)
        w.tag(1, 21)
        w.binary(21, 27, target)
    w.end()
    w.text(0, 36, name)
    return w.finish()


def trash_folder(target):
    """Only the move-to-Deleted-Items variant observed in Outlook."""
    w = _Writer()
    w.tag(2, 26)
    w.tag(1, 21)
    w.binary(21, 27, target)
    w.end()
    w.number(2, 27, 1)
    return w.finish()


def get_categories():
    # This fetch uses a single contentless root, with no END token.
    return HEADER + bytes((0, 6, 55))


def create_category(name, color):
    w = _Writer()
    w.tag(26, 22)
    w.tag(5, 12)
    w.tag(0, 9, empty=True)
    w.text(6, 57, name)
    w.number(6, 29, color)
    w.end()
    return w.finish()


def delete_category(key):
    """Remove one master-list entry by the ID returned by get_categories."""
    w = _Writer()
    w.tag(26, 23)
    w.text(0, 9, key)
    return w.finish()


def category(item, name, add):
    w = _Writer()
    w.tag(26, 16)
    w.binary(21, 27, item)
    w.text(26, 17 if add else 18, name)
    w.number(26, 19, 0)
    return w.finish()


def flag(item, flagged):
    w = _Writer()
    w.tag(2, 32)
    w.number(2, 29, int(flagged))
    w.binary(21, 27, item)
    w.tag(46, 49)
    w.number(78, 35, 2 if flagged else 0)
    w.number(78, 26, 0)
    w.end()
    return w.finish()
