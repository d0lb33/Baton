"""Normalize RFC 5322 headers and MIME parts without rendering remote content."""
from datetime import timezone
from email import policy
from email.errors import MessageError
from email.parser import BytesHeaderParser, BytesParser
from email.utils import parsedate_to_datetime
from hashlib import sha256
import re

from . import MailError, recipient_names
from .hx import _Text


# Accept only simple, line-safe message IDs for new References headers.
_ID = re.compile(r"<[A-Za-z0-9.!#$%&'*+/=?^_{}|~-]{1,255}@[A-Za-z0-9._-]{1,255}>")


def revision(key, body):
    return sha256(key.encode() + b"\0" + body).hexdigest()


def _clean(value):
    return "".join(c if c.isprintable() else " " for c in str(value)).strip()


def _addresses(mail, field):
    rows = []
    for header in mail.get_all(field, []):
        for address in header.addresses:
            if address.username and address.domain:
                rows.append(dict(address=_clean(address.addr_spec), name=_clean(address.display_name)))
    return rows


def headers(mail):
    msg = {"subject": _clean(mail.get("subject", "")), "recipient_names": {}}
    for field in ("From", "Reply-To", "To", "Cc", "Bcc"):
        values = mail.get_all(field, [])
        if len(values) > 1 or any(header.defects for header in values):
            msg["recipients_incomplete"] = True
    sender = _addresses(mail, "From")
    if len(sender) > 1:
        msg["recipients_incomplete"] = True
    if len(sender) == 1:
        address = msg["from"] = sender[0]["address"]
        if label := recipient_names.for_role([address], sender).get(address):
            msg["from_name"] = label
    for role in ("to", "cc", "bcc", "reply_to"):
        records = _addresses(mail, role.replace("_", "-"))
        msg[role] = [r["address"] for r in records]
        if names := recipient_names.for_role(msg[role], records):
            msg["recipient_names"][role] = names
    # Never use Internet Message-ID to locate a message; it is sender supplied.
    if mail.get("Message-ID"):
        msg["internet_message_id"] = _clean(mail["Message-ID"])
    refs = _ID.findall(str(mail.get("References", "")))
    if refs:
        msg["references"] = refs if len(refs) <= 32 else [refs[0], *refs[-31:]]
    if parents := _ID.findall(str(mail.get("In-Reply-To", ""))):
        msg["in_reply_to"] = parents[-1]
    root = refs[0] if refs else msg.get("in_reply_to") or msg.get("internet_message_id")
    if root and _ID.fullmatch(root):
        msg["conversation_id"] = "imap-thread:" + sha256(root.encode()).hexdigest()
    try:
        date = parsedate_to_datetime(str(mail.get("Date", "")))
        if date.tzinfo:
            msg["sent"] = date.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError):
        pass
    return msg


def _parts(mail, body):
    # Do not promote a nested message's body or attachments to the outer message.
    if mail is body:
        return
    if mail.get_content_maintype() == "multipart" and mail.is_multipart():
        for part in mail.iter_parts():
            yield from _parts(part, body)
    elif (mail.get_filename() or mail.get_content_disposition() or
          mail.get_content_type() not in ("text/plain", "text/html")):
        yield mail


def _body_text(body):
    if body is None:
        return ""
    try:
        text = body.get_content(errors="replace")
    except LookupError:
        text = (body.get_payload(decode=True) or b"").decode("utf-8", "replace")
    return text


def decode(raw, key, *, full):
    """Return normalized fields and transient attachment bytes keyed to this message."""
    try:
        parser = BytesParser if full else BytesHeaderParser
        mail = parser(policy=policy.default).parsebytes(raw)
        try:
            msg = headers(mail)
        except (ValueError, IndexError, MessageError, AttributeError, RecursionError):
            # One malformed address must not hide the rest of an Inbox page.
            msg = {"subject": "", "recipients_incomplete": True}
        if not full:
            return msg, {}
        if str(mail.get("Auto-Submitted", "no")).split(";")[0].strip().lower() != "no":
            msg["is_automated"] = True
        if any(part.get_content_type() == "text/calendar" for part in mail.walk()):
            msg["is_calendar"] = True
        body = mail.get_body(preferencelist=("plain", "html"))
        html = mail.get_body(preferencelist=("html",))
        msg["body"] = _body_text(body) if body is not html else ""
        if html is not None:
            # Reuse the same bounded, inert HTML parser as Exchange. Preserve
            # plain-text body preference on multipart/alternative messages.
            rendered = _Text()
            rendered.feed(_body_text(html))
            rendered.close()
            if body is html:
                msg["body"] = "".join(rendered.parts).strip()
            if rendered.links:
                msg["links"] = [{"label": " ".join(label.split()), "url": url}
                                for url, label in rendered.links.items()]
            if rendered.links_truncated:
                msg["links_truncated"] = True
        msg["preview"] = " ".join(msg["body"][:512].split())[:240]
        files = {}
        msg["attachments"] = []
        for number, part in enumerate(_parts(mail, body), 1):
            if number > 512:
                raise MailError("Too many MIME parts.", code="message_too_large")
            data = part.get_payload(decode=True)
            if data is None and part.get_content_type() == "message/rfc822":
                data = part.get_payload(0).as_bytes(policy=policy.SMTP)
            if data is None:
                continue
            name = _clean(part.get_filename() or "").replace("\\", "/").rsplit("/", 1)[-1]
            if name in ("", ".", ".."):
                name = f"attachment-{number}"
            digest = sha256(f"{key}:{number}:".encode())
            digest.update(data)
            file_id = "imap-file:" + digest.hexdigest()
            files[file_id] = data
            msg["attachments"].append(dict(id=file_id, type="FileAttachment", name=name,
                                           inline=part.get_content_disposition() == "inline",
                                           content_type=part.get_content_type(), size=len(data)))
        msg["has_attachments"] = bool(files)
        return msg, files
    except MailError:
        raise
    except (MessageError, ValueError, TypeError, RecursionError, AttributeError, OverflowError, LookupError):
        raise MailError("Cannot decode this MIME message.", code="invalid_message") from None
