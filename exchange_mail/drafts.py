"""Address handling, reply planning and duplicate protection for unsent Hx drafts."""
from hashlib import sha256
import json
import re

from . import MailError, compose, recipient_names

ROLES = ("to", "cc", "bcc")
ADDRESS = r"^[^\s@,;<>\x00-\x1f\x7f]+@[^\s@,;<>\x00-\x1f\x7f]+$"


def recipients(to=(), cc=(), bcc=(), *, exclude=()):
    """Keep the first occurrence, with To taking precedence over Cc."""
    seen = {addr.casefold() for addr in exclude}
    groups = {}
    for role, values in zip(ROLES, (to, cc, bcc)):
        if not isinstance(values, (tuple, list)):
            raise MailError("Use a list of email addresses.", code="invalid_draft")
        groups[role] = []
        for value in values:
            if (not isinstance(value, str) or len(value) > 320 or not value.isprintable()
                    or not re.fullmatch(ADDRESS, value)):
                raise MailError("Expected a plain email address for each recipient.", code="invalid_draft")
            if value.casefold() not in seen:
                groups[role].append(value)
                seen.add(value.casefold())
    if sum(map(len, groups.values())) > 100:
        raise MailError("Draft exceeds 100 recipients.", code="invalid_draft")
    return groups


def matches(msg, expected):
    return not msg.get("recipients_incomplete") and all(
        sorted(a.casefold() for a in msg.get(k, [])) == sorted(a.casefold() for a in expected.get(k, []))
        for k in ROLES)


def plan(msg, own, reply_all):
    if (msg.get("is_draft") or msg.get("folder") == "drafts" or msg.get("recipients_incomplete")
            or not msg.get("conversation_id") or msg.get("truncated") or msg.get("partial")):
        raise MailError("Select a complete, non-draft message in the thread.", code="reply_unavailable")
    targets = msg.get("reply_to") or ([msg["from"]] if msg.get("from") else msg.get("sender", []))
    if not targets:
        raise MailError("No reply address was available.", code="reply_unavailable")
    mine = {a.casefold() for a in own}
    if reply_all and not mine:
        raise MailError("Cannot identify this account's own address for Reply All.", code="reply_unavailable")
    if reply_all:
        groups = recipients([*targets, *msg.get("to", [])], msg.get("cc", []), exclude=mine)
        if not groups["to"] and groups["cc"]:
            groups["to"].append(groups["cc"].pop(0))
        if not groups["to"]:  # A message addressed only to oneself.
            groups = recipients(targets)
    elif (msg.get("folder") == "sentitems" and not msg.get("reply_to")
          and all(addr.casefold() in mine for addr in targets)):
        groups = recipients(msg.get("to", []))
        if len(groups["to"]) != 1:
            raise MailError("Select Reply All or a message with one original recipient.", code="reply_unavailable")
    else:
        groups = recipients(targets)
    subject = msg["subject"]
    if not re.match(r"^\s*re\s*:", subject, re.I):
        subject = "Re: " + subject
    if any(c in subject for c in "\r\n\0"):
        raise MailError("Invalid parent subject.", code="invalid_draft")
    return dict(parent_local_id=msg["local_id"], conversation_id=msg["conversation_id"],
                subject=subject, reply_all=reply_all, recipient_names=recipient_names.for_reply(msg, groups), **groups)


def quoted_body(msg, body):
    if "body" not in msg:
        raise MailError("Original body is unavailable. Read the message before replying.", code="reply_unavailable")
    original = [compose.DIVIDER]
    for label, field in (("From", "from"), ("Sent", "sent"), ("To", "to"), ("Cc", "cc"), ("Subject", "subject")):
        value = msg.get(field)
        if value:
            original.append(f"{label}: " + (", ".join(value) if isinstance(value, list) else value))
    return "\n".join([body.rstrip(), "", *original, "", msg["body"]]).strip()


def parent_verified(parent, reply):
    """Distinguish same-conversation grouping from one direct reply level."""
    if not parent.get("conversation_id") or reply.get("conversation_id") != parent["conversation_id"]:
        return False
    if parent.get("thread_id") and reply.get("thread_id") and parent["thread_id"] != reply["thread_id"]:
        return False
    if not parent.get("conversation_index_hash") or not reply.get("conversation_index_hash"):
        return None
    return reply.get("parent_index_hash") == parent["conversation_index_hash"]


def fingerprint(*, body_format="plain", signature=None, **values):
    # Keep existing plain-text reservations valid across upgrades.
    if signature:
        values["signature"] = signature.html
    if body_format != "plain":
        values["body_format"] = body_format
    return sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reserve(box, request_id, digest):
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 256:
        raise MailError("Provide a stable draft request ID.", code="invalid_request_id")
    key = box.account, sha256(request_id.encode()).hexdigest()
    with box.db as db:
        created = db.execute("""
            INSERT OR IGNORE INTO hx_draft_requests(account,request_hash,content_hash)
            VALUES(?,?,?)
        """, (*key, digest)).rowcount
        if created:
            return key, None
        row = db.execute("""
            SELECT content_hash, local_id FROM hx_draft_requests
            WHERE account=? AND request_hash=?
        """, key).fetchone()
        if row["content_hash"] != digest:
            raise MailError("Request ID already used for different content.", code="request_conflict")
        if row["local_id"] is None:
            raise MailError("Previous creation unconfirmed. Check Drafts before continuing.",
                            code="draft_unconfirmed")
        return key, row["local_id"]


def confirm(box, key, local):
    with box.db as db:
        db.execute("UPDATE hx_draft_requests SET local_id=? WHERE account=? AND request_hash=?",
                   (local, *key))
