"""Decode observed Hx message documents and encode unsent content previews."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from html.parser import HTMLParser
import os
from pathlib import Path
import subprocess

from . import MailError
from . import compose, hx_attachments, recipient_names
from .hx_frames import HEADER, MAX_DOCUMENT
from .hx_frames import _fields, _length


def draft_content(subject, body, *, body_format="plain"):
    """Build only a 2.11 content block. It cannot submit or save to a server."""
    return HEADER + b"\x00\x02\x4b\x00\x00" + draft_fields(subject, body, body_format=body_format) + b"\x01"


@dataclass(frozen=True, repr=False)
class PreparedDraft:
    fields: bytes
    text: str
    formatted_html: str | None

    @property
    def markdown_html(self):
        # Older callers used this name for all markup, including signatures.
        return self.formatted_html

    def matches(self, raw, msg):
        return (msg.get("body") == self.text
                and (self.formatted_html is None or compose.same_markup(self.formatted_html, raw.get("html"))))


def visible_text(html):
    rendered = _Text()
    rendered.feed(html)
    rendered.close()
    return "".join(rendered.parts).strip()


def prepare_draft(subject, body, *, original_html=None, body_format="plain", signature=None):
    if "\0" in subject + body:
        raise MailError("Remove NUL characters from the draft.")
    html = compose.render(body, original_html=original_html, body_format=body_format, signature=signature)
    formatted = body_format in ("markdown", "html")
    text = body.strip()
    if original_html or formatted:
        # Check authored text and quoted history independently of the footer.
        text = visible_text(html.replace(signature.html, "", 1) if signature else html)
        intro, marker, history = text.partition(compose.SEPARATOR)
        if formatted and (not intro.strip() or text.startswith(compose.DIVIDER + "\n")):
            raise MailError("Include visible text in the formatted body.", code="invalid_draft")
        if original_html and (not marker or history != body.strip().partition(compose.SEPARATOR)[2]
                              or (not formatted and text != body.strip())):
            raise MailError("Could not preserve the original quoted text. Review before replying without a quote.",
                            code="quote_mismatch")
    if signature:
        text = visible_text(html)
    return PreparedDraft(_content_fields(subject, html), text, html if formatted or signature else None)


def draft_fields(subject, body, *, original_html=None, body_format="plain"):
    return prepare_draft(subject, body, original_html=original_html, body_format=body_format).fields


def _content_fields(subject, html):
    data = html.encode()
    # Subject uses STR_I. HTML uses a byte count, UTF-8 bytes and a trailing NUL.
    return (b"\x73\x03" + subject.encode() + b"\0\x01"
            + b"\x65\xc1" + _length(len(data)) + data + b"\0\x01")


class _Text(HTMLParser):
    """Render text only. No network fetches, scripts, or inline styling."""
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0
        self.links = {}
        self.link_chars = 0
        self.links_truncated = False
        self.anchor = None
        self.tables = []

    def handle_starttag(self, tag, attrs):
        if tag in ("head", "script", "style"):
            self.hidden += 1
        elif tag == "br" and not self.hidden:
            self.parts.append("\n")
        elif tag == "table" and not self.hidden:
            self.tables.append(False)
        elif tag == "thead" and self.tables and not self.hidden:
            self.tables[-1] = True
        # Separate data columns without adding tabs to layout tables in signatures.
        elif (tag in ("th", "td") and self.tables and self.tables[-1] and not self.hidden
              and self.parts and not self.parts[-1].endswith("\n")):
            self.parts.append("\t")
        elif tag == "hr" and not self.hidden and (dict(attrs).get("id") == "hx-reply-divider"
                                                 or dict(attrs).get("class") == "hx-reply-divider"):
            self.parts.append("\n" + compose.DIVIDER + "\n")
        elif tag == "a" and not self.hidden:
            href = (dict(attrs).get("href") or "").strip()
            self.anchor = None
            if (href.lower().startswith(("https://", "http://", "mailto:"))
                    and href.isprintable() and href not in self.links):
                if len(self.links) >= 50 or self.link_chars + len(href) > 16384:
                    self.links_truncated = True
                    return
                self.link_chars += len(href)
                self.links[href] = ""
                self.anchor = href

    def handle_endtag(self, tag):
        if tag in ("head", "script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag == "table" and self.tables and not self.hidden:
            self.tables.pop()
        elif tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6") and not self.hidden:
            self.parts.append("\n")
        elif tag == "a":
            self.anchor = None

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            if self.anchor:
                self.links[self.anchor] = (self.links[self.anchor] + data[:160])[:160]


# Each result in a 13.31 reply has a summary and a sibling detail element.
# The other observed layouts carry summary fields directly.
_ENUM_CONTAINER = "0.44/19.10/19.11"
_ENUM_RECORD = _ENUM_CONTAINER + "/0.49"
_ENUM_METADATA = {"0.45", "0.45/4.57", "0.45/19.7", "1.21", "1.21/0.11",
                  "1.21/0.11/0.9", "1.21/0.11/0.8", "1.21/21.27", "1.21/0.8"}
_LAYOUTS = {_ENUM_RECORD: "", "13.31/18.56": "13.34/", "13.32/13.34": "", "9.56/0.49": "",
            "4.28/1.25/1.28/1.32": "", "4.28/1.25/1.28/1.42": "",
            "32.36/32.38/32.39/20.54/13.34": ""}
# Verified with folder-scoped searches. Class 8 includes custom folders.
FOLDER_CLASSES = {1: "inbox", 2: "drafts", 3: "sentitems", 6: "archive"}
_FOLDER_UPDATES = {"4.30/4.32"} | {prefix + "/1.25/1.28/" + tag
                   for prefix in ("4.28", "0.44/19.10")
                   for tag in ("1.33", "1.43")}
_FOLDER_FIELDS = {"21.27": "key", "1.35": "display_name", "0.8": "folder_class",
                  "21.37": "parent", "1.40": "droppable", "1.41": "navigable",
                  "10.5": "unread_count", "24.43": "total_count"}


def _folder_id(key):
    return "hx-folder:" + hashlib.sha256(key).hexdigest()


def _folder_updates(document):
    """Decode GetFolder views and mail folder notifications using their shared fields."""
    root = next(_fields(document))[0]
    if root not in ("4.30", "4.28", "0.44"):
        return []
    entries = []
    prefix = None
    for path, value in _fields(document):
        if path in _FOLDER_UPDATES and value is None:
            prefix = path + "/"
            entries.append({})
        elif root == "4.30" and path == "4.30/4.32/21.37" and value is None:
            # A root has one explicit empty parent. Missing ancestry must
            # never make a nested folder look like a safe top-level target.
            if not entries or "parent_present" in entries[-1]:
                raise ValueError("ambiguous Hx folder parent")
            entries[-1]["parent_present"] = True
        elif prefix and path.startswith(prefix) and value is not None:
            name = _FOLDER_FIELDS.get(path[len(prefix):])
            if name:
                if name in entries[-1]:
                    raise ValueError("ambiguous Hx folder")
                entries[-1][name] = value
    updates = []
    for entry in entries:
        key = entry.get("key")
        if root == "4.30":
            name = entry.get("display_name")
            parent = entry.get("parent")
            if (not isinstance(key, bytes) or not 8 <= len(key) <= 256
                    or not isinstance(name, str) or not name.strip() or len(name) > 512
                    or any(ord(c) < 32 or ord(c) == 127 for c in name)
                    or type(entry.get("folder_class")) is not int
                    or not entry.get("parent_present")
                    or (parent not in (None, b"") and
                        (not isinstance(parent, bytes) or not 8 <= len(parent) <= 256))):
                raise ValueError("invalid folder record")
        if not isinstance(key, bytes) or not key:
            continue
        folder = {"folder_id": _folder_id(key),
                  "folder": FOLDER_CLASSES.get(entry.get("folder_class"), "unknown")}
        if root == "4.30":
            # GetFolder distinguishes custom views (0) and Deleted Items (4)
            # even when their localized display names are unfamiliar.
            folder["folder_class"] = entry["folder_class"]
        parent = entry.get("parent")
        if isinstance(parent, bytes) and parent:
            folder["parent_folder_id"] = _folder_id(parent)
        if isinstance(entry.get("display_name"), str):
            folder["display_name"] = entry["display_name"]
        for name in ("droppable", "navigable"):
            if entry.get(name) in (0, 1):
                folder[name] = bool(entry[name])
        for name in ("unread_count", "total_count"):
            if type(entry.get(name)) is int and 0 <= entry[name] < 2**63:
                folder[name] = entry[name]
        updates.append((key, folder))
    return updates


_SUMMARY = {"21.27": "key", "0.51": "subject", "0.52": "preview", "0.53": "ticks",
            "64.15": "conversation_index", "21.40": "thread_key",
            "1.6": "header_change", "17.54": "body_change",
            "21.39": "conversation", "2.51": "sent_ticks", "0.54": "modified_ticks",
            "1.7": "unread_count", "1.18": "has_attachments", "1.19": "is_replied",
            "1.23": "has_draft", "46.49/78.35": "flag_status",
            "1.21/0.8": "folder_class", "1.21/21.27": "parent",
            "0.63/0.58/0.36": "from_name", "0.63/0.58/0.59": "from", "64.18": "kind"}
_ADDRESSES = {"1.52": "to", "1.54": "cc", "1.55": "bcc", "2.56": "reply_to", "2.55": "sender"}
_DETAILS = {"18.57/21.27": "detail_key", "18.57/1.21/21.27": "detail_parent",
            "18.57/1.51": "is_read", "18.57/2.58": "is_draft",
            "18.57/2.50": "partial", "18.57/9.27": "truncated",
            "18.57/30.22/2.29": "html",
            "18.57/30.22/30.30": "body_version"}


_MAIL_CLASSES = {
    "IPM.Note": "mail", "IPM.Note.SMIME.MultipartSigned": "signed_mail",
    "IPM.Schedule.Meeting.Request": "meeting_request",
    "IPM.Schedule.Meeting.Canceled": "meeting_cancellation",
    "IPM.Schedule.Meeting.Resp.Pos": "meeting_response",
    "IPM.Schedule.Meeting.Resp.Neg": "meeting_response",
    "IPM.Schedule.Meeting.Resp.Tent": "meeting_response",
}


def _message(fields):
    key = fields.get("key")
    if (not isinstance(key, bytes) or not key or not isinstance(fields.get("subject"), str)
            or fields.get("kind", "IPM.Note") not in _MAIL_CLASSES):
        return None
    msg = {"id": "hx:" + hashlib.sha256(key).hexdigest(),
           "categories": fields.get("categories")}
    kind = _MAIL_CLASSES[fields.get("kind", "IPM.Note")]
    if kind != "mail":
        msg["item_type"] = kind
    parent = fields.get("parent")
    if isinstance(parent, bytes) and parent:
        msg["folder"] = FOLDER_CLASSES.get(fields.get("folder_class"), "unknown")
        msg["folder_id"] = _folder_id(parent)
    for name in ("subject", "from_name", "from", "preview"):
        if isinstance(fields.get(name), str):
            msg[name] = fields[name]
    if fields.get("unread_count") in (0, 1):
        msg["is_read"] = fields["unread_count"] == 0
    # The same follow-up status as the 2.32 write. Omitted/other
    # states (including a completed task) aren't evidence of a clear.
    status = fields.get("flag_status")
    if type(status) is int and status in (0, 2):
        msg["is_flagged"] = status == 2
    for name in ("has_attachments", "is_replied", "has_draft"):
        if type(fields.get(name)) is int and fields[name] in (0, 1):
            msg[name] = fields[name] == 1
    conversation = fields.get("conversation")
    if isinstance(conversation, bytes) and conversation:
        msg["conversation_id"] = "hx-thread:" + hashlib.sha256(conversation).hexdigest()
    for field, label in (("ticks", "received"), ("sent_ticks", "sent"), ("modified_ticks", "modified")):
        ticks = fields.get(field)
        if isinstance(ticks, int) and 0 < ticks < 3155378975999999999:
            instant = datetime(1, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
            msg[label] = instant.isoformat().replace("+00:00", "Z")
    # A conversation index consists of a 22-byte root and five bytes per
    # reply level. Keep only digests, including the immediate parent's.
    index = fields.get("conversation_index")
    if isinstance(index, bytes) and len(index) >= 22 and (len(index) - 22) % 5 == 0:
        msg["conversation_index_hash"] = hashlib.sha256(index).hexdigest()
        if len(index) > 22:
            msg["parent_index_hash"] = hashlib.sha256(index[:-5]).hexdigest()
    if isinstance(fields.get("thread_key"), bytes) and fields["thread_key"]:
        msg["thread_id"] = "hx-thread-key:" + hashlib.sha256(fields["thread_key"]).hexdigest()
    if fields.get("detail_key") != key:
        return msg
    for name in ("is_read", "is_draft", "partial", "truncated"):
        if fields.get(name) in (0, 1):
            msg[name] = fields[name] == 1
    msg["recipient_names"] = {}
    for role in _ADDRESSES.values():
        if role in fields:
            # Outlook saves a single empty sender placeholder before submission.
            # This says nothing about the completeness of To, Cc or Bcc.
            if role == "sender" and msg.get("is_draft") and fields[role] == [{}]:
                continue
            msg[role] = [r["address"] for r in fields[role] if isinstance(r.get("address"), str)]
            if role != "sender" and (names := recipient_names.for_role(msg[role], fields[role])):
                msg["recipient_names"][role] = names
            if len(msg[role]) != len(fields[role]):
                msg["recipients_incomplete"] = True
    if "files" in fields:
        attachments = []
        seen = set()
        for raw in fields["files"]:
            info = hx_attachments.metadata(raw)
            if info is None:
                continue
            if info["id"] in seen:
                raise ValueError("ambiguous Hx attachment")
            seen.add(info["id"])
            attachments.append(info)
        msg["attachments"] = attachments
        msg["has_attachments"] = True
    if isinstance(fields.get("body_version"), int):
        msg["_body_version"] = fields["body_version"]
    if isinstance(fields.get("html"), str):
        text = _Text()
        text.feed(fields["html"])
        text.close()
        msg["body"] = "".join(text.parts).strip()
        if msg.get("is_draft") and not msg.get("partial") and not msg.get("truncated"):
            # Bind edits to the original HTML, audience and files without exposing HTML.
            state = [msg.get(k) for k in ("id", "subject", "conversation_id", "thread_id", "parent_index_hash",
                                           "from", "sender", "reply_to", "to", "cc", "bcc", "attachments")]
            state.append([f.get("content_id") for f in fields.get("files", [])])
            digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode())
            digest.update(fields["html"].encode())
            msg["draft_revision"] = digest.hexdigest()
        if text.links:
            msg["links"] = [{"label": " ".join(label.split()), "url": url} for url, label in text.links.items()]
        if text.links_truncated:
            msg["links_truncated"] = True
    return msg


def _records(document):
    """Internal records with session references. Never serialize these to the cache."""
    records = []
    prefix = None
    enumeration = False
    container = False
    unexpected = False
    metadata = False
    parent = None
    pending_category = None
    for path, value in _fields(document):
        if pending_category is not None and (path != pending_category or value is None):
            raise ValueError("missing Hx category name")
        if path == "0.44":
            enumeration = True
        if enumeration:
            if path == _ENUM_CONTAINER and value is None:
                container = True
            elif path.endswith("/0.49") and path != _ENUM_RECORD:
                raise ValueError("misplaced Hx summary")
            elif path.startswith(_ENUM_CONTAINER + "/") and not path.startswith(_ENUM_RECORD + "/"):
                relative = path[len(_ENUM_CONTAINER)+1:]
                if relative in _ENUM_METADATA:
                    metadata = True
                    if relative == "1.21/21.27" and value is not None:
                        if parent is not None or not isinstance(value, bytes) or not value:
                            raise ValueError("invalid enumeration parent")
                        parent = value
                elif path != _ENUM_RECORD:
                    unexpected = True
            if value is not None and path in ("0.44", "0.44/19.10", _ENUM_CONTAINER, _ENUM_RECORD):
                raise ValueError("invalid Hx enumeration container")
        if path in _LAYOUTS and value is None:
            prefix = path + "/"
            summary = _LAYOUTS[path]
            # Search and delta headers can omit labels on a categorized item.
            # Only full fetches and folder windows establish an empty set.
            records.append({"categories": []} if path in
                           ("13.31/18.56", _ENUM_RECORD, "9.56/0.49") else {})
        elif prefix and path.startswith(prefix):
            relative = path[len(prefix):]
            if relative == summary + "5.12":
                if value is None:
                    pending_category = path
                else:
                    if pending_category != path or not isinstance(value, str) or not value.strip():
                        raise ValueError("invalid Hx category")
                    records[-1].setdefault("categories", []).append(value)
                    pending_category = None
                continue
            if summary and relative.startswith("18.57/") and value is None:
                records[-1].setdefault("detail_tags", set()).add(relative.split("/")[1])
            if summary and relative.startswith("18.57/"):
                tag, _, sub = relative[6:].partition("/")
                role = _ADDRESSES.get(tag)
                if role and not sub and value is None:
                    records[-1].setdefault(role, []).append({})
                    continue
                if role and role != "sender" and sub == "1.35" and value is not None:
                    recipient = records[-1][role][-1]
                    # A duplicate label cannot be trusted, even if the address is clear.
                    recipient["name"] = value if "name" not in recipient else None
                    continue
                if role and sub == "0.58" and value is not None:
                    recipient = records[-1][role][-1]
                    if "address" in recipient:
                        raise ValueError("ambiguous Hx recipient")
                    recipient["address"] = value
                    continue
            if summary and relative == "18.57/0.35" and value is None:
                records[-1].setdefault("files", []).append({})
                continue
            if value is None:
                if relative == summary + "0.51":
                    if "subject_present" in records[-1]:
                        raise ValueError("ambiguous Hx subject")
                    records[-1]["subject_present"] = True
                continue
            if summary and relative.startswith("18.57/0.35/"):
                field = hx_attachments.META.get(relative.removeprefix("18.57/0.35/"))
                if field:
                    part = records[-1]["files"][-1]
                    if field in part:
                        raise ValueError("ambiguous Hx attachment metadata")
                    part[field] = value
                continue
            if relative.startswith(summary):
                name = _SUMMARY.get(relative[len(summary):])
            else:
                name = _DETAILS.get(relative)
            if name:
                if name in records[-1]:
                    raise ValueError("ambiguous Hx field")
                records[-1][name] = value
    if pending_category is not None:
        raise ValueError("missing Hx category name")
    if enumeration and (not container or (not records and (unexpected or (metadata and parent is None)))):
        raise ValueError("missing or unrecognized Hx summary collection")
    for record in records:
        if parent and record.get("parent") != parent:
            raise ValueError("inconsistent enumeration parent")
        if record.pop("subject_present", False):
            record.setdefault("subject", "")
        if enumeration and (not isinstance(record.get("key"), bytes) or not record["key"]
                            or not isinstance(record.get("parent"), bytes) or not record["parent"]
                            or not isinstance(record.get("subject"), str)):
            raise ValueError("incomplete Hx summary")
    return records


def messages(document):
    """Parse a complete application document before accepting any records."""
    return [msg for fields in _records(document) if (msg := _message(fields))]


def _documents(stream):
    while header := stream.read(4):
        size = int.from_bytes(header, "little")
        if len(header) != 4 or not 0 < size <= MAX_DOCUMENT:
            raise ValueError("invalid Hx frame")
        doc = stream.read(size)
        if len(doc) != size:
            raise ValueError("truncated Hx frame")
        yield doc


class HxSnapshot:
    def __init__(self, path=None):
        self.items = {}
        self.folder_updates = {}
        self.transfers = hx_attachments.Transfers()
        try:
            if path is not None:
                self._load(path)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.transfers.close()

    def consume(self, doc, *, subject=None):
        """Accept a decoded Hx application document without any HTTP or login data."""
        if doc.startswith(hx_attachments.FILE_ROOT, len(HEADER)):
            for part in list(hx_attachments.parts(_fields(doc))):
                self.transfers.add(part)
        else:
            entries = messages(doc)
            if subject is None:
                for _, folder in _folder_updates(doc):
                    self.folder_updates[folder["folder_id"]] = folder
            for msg in entries:
                if subject is None or msg["subject"] == subject:
                    self._update(msg)

    def _load(self, path):
        cmd = [os.getenv("MITMDUMP", "mitmdump"), "-q", "-n", "-r", str(path),
               "-s", str(Path(__file__).with_name("hx_flows.py"))]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                for doc in _documents(proc.stdout):
                    self.consume(doc)
            except ValueError:
                proc.terminate()
                raise MailError("Invalid or unsupported Hx reply. Previous snapshot preserved.") from None
            if proc.wait() or not (self.items or self.transfers.ranges or self.folder_updates):
                raise MailError("No decodable Hx mail. Use a .flows capture with message responses.")

    def _update(self, msg):
        # A later reply can omit previously fetched content. Only reuse it
        # when the observed body marker and summary still agree.
        previous = self.items.get(msg["id"], {})
        if ("body" not in msg and "body" in previous and msg.get("_body_version")
                and all(msg.get(k) == previous.get(k)
                        for k in ("_body_version", "subject", "preview"))):
            msg["body"] = previous["body"]
        self.items[msg["id"]] = msg

    def rows(self):
        for msg in self.items.values():
            yield msg.get("folder", "unknown"), {k: v for k, v in msg.items() if k != "_body_version"}
