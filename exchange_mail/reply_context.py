"""Sent Items evidence for Inbox summaries. No subject matching or writes."""
from collections import defaultdict
from datetime import datetime
import json
import time

from . import MailError, auth, drafts, read_cache


def _time(value):
    if not value:
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant.timestamp() if instant.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _context(parent, sent):
    received = _time(parent.get("received") or parent.get("sent"))
    matches = []
    for item in sent:
        if (parent.get("conversation_index_hash")
                and parent["conversation_index_hash"] == item.get("conversation_index_hash")):
            continue  # e.g. Inbox and Sent Items copies of the same message
        when = _time(item.get("sent") or item.get("received"))
        direct = drafts.parent_verified(parent, item) is True
        if received is not None and when is not None:
            if when < received or (when == received and not direct):
                continue
        elif not direct:
            continue
        sample = dict(local_id=item["local_id"], source=item["source"],
                      relation="direct_reply" if direct else "later_in_thread",
                      preview=(item.get("preview") or "")[:240])
        for field in ("sent", "received"):
            if item.get(field):
                sample[field] = item[field]
        matches.append((when or 0, sample))
    if not matches:
        return {"status": "unknown"}
    ordered = [m for _, m in sorted(matches, key=lambda pair: pair[0], reverse=True)]
    direct = next((m for m in ordered if m["relation"] == "direct_reply"), None)
    # Include a verified reply even when many later sends followed it.
    samples = ordered[:3]
    if direct and direct not in samples:
        samples[-1] = direct
    return dict(status="direct_reply" if direct else "later_in_thread",
                sent_count=len(ordered), sent_messages=samples)


def annotate(box, inbox, source, refresh):
    """Refresh at most one Sent Items window per page, then join all matching threads."""
    conversations = {m["conversation_id"] for m in inbox if m.get("conversation_id")}
    coverage = dict(partial=True, source="hx-cache")
    if not conversations:
        for row in inbox:
            row["reply_context"] = {"status": "unknown", "reason": "no_conversation_id"}
        return dict(coverage, source="unavailable")
    window = box.db.execute("""
        SELECT checked FROM recent_windows WHERE account=? AND scope='sentitems'
    """, (box.account,)).fetchone()
    if window:
        coverage["checked_at"] = window[0]
    fresh = window and 0 <= time.time() - window[0] < read_cache.TTL
    refreshed = set()
    if source != "local" and (source != "auto" or not fresh):
        try:
            refreshed = {m["local_id"] for m in refresh()}
            coverage.update(source="hx-channel", checked_at=time.time())
        except auth.LoginRequired:
            raise
        except MailError as exc:
            if exc.code in ("account_changed", "hx_access_denied", "hx_policy_required"):
                raise
            # Keep the requested Inbox page usable during a Sent Items outage.
            coverage["error"] = exc.code

    sent = defaultdict(list)
    rows = box.db.execute("""
        SELECT id, summary FROM messages WHERE account=? AND folder='sentitems'
          AND json_extract(summary,'$.conversation_id') IN (SELECT value FROM json_each(?))
    """, (box.account, json.dumps(list(conversations))))
    for row in rows:
        item = json.loads(row["summary"])
        if not item.get("is_draft"):
            origin = "hx-channel" if row["id"] in refreshed else "hx-cache"
            sent[item["conversation_id"]].append(dict(item, local_id=row["id"], source=origin))
    for row in inbox:
        key = row.get("conversation_id")
        row["reply_context"] = (_context(row, sent[key]) if key else
                                {"status": "unknown", "reason": "no_conversation_id"})
    return coverage
