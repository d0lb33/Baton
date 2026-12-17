"""Compose and inspect a conservative, reviewable subset of RFC 5322/MIME."""
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime
from hashlib import sha256
from html.parser import HTMLParser
import re
from uuid import uuid4

from . import MailError, compose, drafts, html_body, hx, imap_mime
from .imap_client import MAX_MESSAGE


def _unsupported():
    return MailError("This draft has unsupported content. Review it in the original mail app.",
                     code="send_review_required")


def _address(value, name=""):
    try:
        if not value.isascii() or not value.isprintable() or not re.fullmatch(drafts.ADDRESS, value):
            raise ValueError
        parsed = Address(display_name=name, addr_spec=value)
        if parsed.addr_spec != value:
            raise ValueError
        return parsed
    except (ValueError, MessageError, IndexError):
        raise MailError("Use a plain ASCII email address.", code="invalid_draft") from None


@dataclass(frozen=True, repr=False)
class File:
    name: str
    data: bytes
    content_type: str = "application/octet-stream"
    cid: str | None = None
    inline: bool = False

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name.strip(" .")
                or self.name.strip() != self.name or len(self.name.encode()) > 255
                or not self.name.isprintable() or re.search(r"[/\\:]", self.name)
                or not isinstance(self.content_type, str)
                or not re.fullmatch(r"[A-Za-z0-9.+_-]{1,100}/[A-Za-z0-9.+_-]{1,100}", self.content_type)
                or self.content_type.split("/")[0].lower() in ("multipart", "message")
                or not isinstance(self.data, bytes) or not 0 < len(self.data) <= MAX_MESSAGE
                or self.cid and not re.fullmatch(r"[A-Za-z0-9._@+%-]{1,512}", self.cid)):
            raise MailError("Invalid file name, size, content ID or media type.", code="invalid_attachment")

    def fingerprint(self):
        return self.name, self.content_type, self.cid, self.inline, sha256(self.data).hexdigest()


def files_for_create(attachments, footer):
    items = []
    if footer and footer.png:
        items.append(File(footer.filename, footer.png, "image/png", footer.content_id, True))
    for item in attachments:
        if not isinstance(item, dict) or not {"name", "data"} <= item.keys() <= {"name", "data", "content_type"}:
            raise MailError("Invalid attachment.", code="invalid_attachment")
        items.append(File(**item))
    if len({item.name.casefold() for item in items}) != len(items):
        raise MailError("Use unique attachment names.", code="attachment_conflict")
    return items


def render(subject, body, body_format, footer):
    if (not isinstance(subject, str) or not subject.strip() or not subject.isprintable()
            or not isinstance(body, str) or "\0" in body):
        raise MailError("Provide a single-line subject and text body.", code="invalid_draft")
    html = compose.render(body, body_format=body_format, signature=footer)
    if body_format != "plain":
        text = hx.visible_text(html.replace(footer.html, "", 1) if footer else html)
        if not text.strip() or text.startswith(compose.DIVIDER + "\n"):
            raise MailError("Include visible text in the formatted body.", code="invalid_draft")
    return html


def serialize(sender, fields, html, files, *, submitting=False):
    """Generate fresh allowlisted headers. Envelope-only Bcc never enters the submitted MIME."""
    if len(files) > 512 or sum(len(f.data) for f in files) + len(html.encode()) > MAX_MESSAGE:
        raise MailError("Draft exceeds the IMAP size limit.", code="message_too_large")
    mail = EmailMessage(policy=policy.SMTP)
    mail["From"] = _address(sender)
    for role in (*drafts.ROLES, "reply_to"):
        if not fields.get(role) or (submitting and role == "bcc"):
            continue
        names = fields.get("recipient_names", {}).get(role, {})
        mail[role.replace("_", "-").title()] = tuple(_address(a, names.get(a, "")) for a in fields[role])
    mail["Subject"] = fields["subject"]
    if submitting:
        mail["Message-ID"] = fields["internet_message_id"]
        mail["Date"] = format_datetime(datetime.fromisoformat(fields["sent"].replace("Z", "+00:00")))
    else:
        mail["Message-ID"] = f"<{uuid4().hex}@{sender.split('@')[1]}>"
        mail["Date"] = format_datetime(datetime.now(timezone.utc))
    if fields.get("in_reply_to"):
        mail["In-Reply-To"] = fields["in_reply_to"]
    if fields.get("references"):
        mail["References"] = " ".join(fields["references"])
    mail.set_content(hx.visible_text(html), cte="base64")
    mail.add_alternative(html, subtype="html", cte="base64")
    related = mail.get_payload()[-1]
    for file in files:
        major, subtype = file.content_type.split("/")
        add = related.add_related if file.inline else mail.add_attachment
        add(file.data, maintype=major, subtype=subtype, filename=file.name,
            disposition="inline" if file.inline else "attachment", cid=f"<{file.cid}>" if file.cid else None)
    if submitting:
        # Stable between review and submit. Base64 leaves cannot contain a boundary.
        for i, part in enumerate(mail.walk()):
            if part.is_multipart():
                part.set_boundary("=_baton_" + fields["draft_revision"][:40] + f"_{i}")
    data = mail.as_bytes()
    if len(data) > MAX_MESSAGE:
        raise MailError("Draft exceeds the IMAP size limit.", code="message_too_large")
    return data


def _verify_headers(mail, msg, sender):
    if (msg.get("recipients_incomplete") or msg.get("from", "").casefold() != sender.casefold()
            or any(k.lower().startswith("resent-") or k.lower() == "sender" for k in mail.keys())):
        raise _unsupported()
    for key in ("from", "to", "cc", "bcc", "reply-to", "subject", "in-reply-to", "references", "message-id"):
        if len(mail.get_all(key, [])) > 1 or getattr(mail.get(key), "defects", ()):
            raise _unsupported()
        if key in ("from", "to", "cc", "bcc", "reply-to") and mail.get(key):
            for address in mail[key].addresses:
                _address(address.addr_spec)
    if not drafts.matches(msg, drafts.recipients(*(msg[k] for k in drafts.ROLES))):
        raise _unsupported()
    if (mail.get("In-Reply-To") and str(mail["In-Reply-To"]).strip() != msg.get("in_reply_to")
            or mail.get("References") and str(mail["References"]).split() != msg.get("references")):
        raise _unsupported()


class _ReviewHTML(HTMLParser):
    """External drafts must obey the same passive markup limits as the body composer."""

    def handle_starttag(self, tag, attrs):
        if tag not in html_body._TAGS | {"html", "body"} or len(attrs) != len(dict(attrs)):
            raise _unsupported()
        for name, value in attrs:
            if name in ("id", "class") and value and re.fullmatch(r"[\w -]{1,256}", value):
                continue
            if tag == "img" and name == "src" and value and re.fullmatch(r"cid:[A-Za-z0-9._@+%-]{1,512}", value):
                continue
            if name == "style" and value:
                # Additional static declarations supplied by compose.render.
                value = ";".join(d for d in value.split(";") if d.strip() not in (
                    "direction:ltr", "border-top:1pt solid rgb(181,196,223)"))
            try:
                html_body._attribute(tag, name, value)
            except MailError:
                raise _unsupported() from None

    def handle_comment(self, data):
        raise _unsupported()

    handle_pi = unknown_decl = handle_comment


def inspect(raw, msg, payloads, *, sender=None):
    """The read, rendered preview and mutation must agree on every visible MIME part."""
    try:
        mail = BytesParser(policy=policy.default).parsebytes(raw)
        if sender:
            _verify_headers(mail, msg, sender)
        plain = mail.get_body(preferencelist=("plain",))
        rich = mail.get_body(preferencelist=("html",))
        if rich:
            html = compose.normalized(rich.get_content()).rstrip("\n")
        else:
            html = compose.render(compose.normalized(msg["body"]).rstrip("\n"))
        attachments = msg["attachments"]
        parts = list(imap_mime._parts(mail, plain or rich))
        if sender:
            review = _ReviewHTML()
            review.feed(html)
            review.close()
            # Reject additional alternatives, signed/encrypted messages, and hidden payloads.
            leaves = {p for p in mail.walk() if not p.is_multipart()}
            known = {p for p in (plain, rich, *parts) if p is not None}
            if (leaves != known or len(parts) != len(attachments)
                    or any(p.defects or p.is_multipart() and p.get_content_type() not in
                           ("multipart/mixed", "multipart/alternative", "multipart/related") for p in mail.walk())
                    or hx.visible_text(html) != compose.normalized(msg["body"]).strip()):
                raise _unsupported()
        files = []
        blobs = {}
        for item, part in zip(attachments, parts):
            cid = str(part.get("Content-ID", "")).strip().strip("<>") or None
            key = item["id"]
            files.append(dict(key=key, size=item["size"], name=item["name"], inline=item["inline"], content_id=cid))
            if sender:
                blobs[key] = File(item["name"], payloads[key], item["content_type"], cid, item["inline"])
                item["reported_size"] = item["size"]
                item.pop("cached", None)
        cids = [f.cid.casefold() for f in blobs.values() if f.cid]
        if len(cids) != len(set(cids)):
            raise _unsupported()
        return dict(html=html, files=files), blobs
    except (ValueError, TypeError, LookupError, AttributeError, RecursionError, MessageError, AssertionError):
        raise _unsupported() from None


def verify_append(expected, actual, msg, payloads, sender):
    """Yahoo injects its own headers. Compare the full audience, thread and decoded MIME instead."""
    original, parts = imap_mime.decode(expected, "pending", full=True)
    preview, files = inspect(expected, original, parts, sender=sender)
    saved, stored = inspect(actual, msg, payloads, sender=sender)
    if (any(original.get(k) != msg.get(k) for k in (
            "subject", "from", "to", "cc", "bcc", "reply_to", "in_reply_to", "internet_message_id"))
            or original.get("references") and original["references"] != msg.get("references")
            or preview["html"] != saved["html"] or list(files.values()) != list(stored.values())):
        raise MailError("Unexpected changes in the saved draft.", code="draft_unconfirmed")
