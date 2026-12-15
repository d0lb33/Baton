"""Sent Items evidence for Inbox summaries. Only verified parent links identify replies."""
from collections import defaultdict
from datetime import datetime
import json
import time

from . import MailError, auth, drafts, read_cache


DETAIL_LIMIT = 8
BODY_LIMIT = 2048
SEARCH_LIMIT = 2
_ACCESS_ERRORS = {"account_changed", "hx_access_denied", "hx_policy_required"}


def _time(value):
    if not value:
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant.timestamp() if instant.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _context(parent, sent, limit=3):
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
        if direct and isinstance(item.get("body"), str):
            body = item["body"]
            sample.update(body=body[:BODY_LIMIT], next_offset=BODY_LIMIT if len(body) > BODY_LIMIT else None)
            for field in ("partial", "truncated"):
                if item.get(field):
                    sample[field] = True
        matches.append((when or 0, sample))
    if not matches:
        return {"status": "unknown"}
    ordered = [m for _, m in sorted(matches, key=lambda pair: pair[0], reverse=True)]
    direct = next((m for m in ordered if m["relation"] == "direct_reply"), None)
    # Include a verified reply even when many later sends followed it.
    samples = ordered[:limit]
    if direct and direct not in samples:
        samples[-1] = direct
    return dict(status="direct_reply" if direct else "later_in_thread",
                sent_count=len(ordered), sent_messages=samples)


def _resolve(row, candidates, detail):
    # Search headers can omit the index. Fetch the original once before ranking
    # all candidates, so an older direct reply can displace a newer branch.
    parent = row
    if candidates and not row.get("conversation_index_hash"):
        parent = detail(row) or row
    if not candidates or not parent.get("conversation_index_hash"):
        return _context(parent, candidates.values())
    context = _context(parent, candidates.values(), limit=max(3, DETAIL_LIMIT))
    for sample in context.get("sent_messages", ()):
        local = sample["local_id"]
        item = candidates[local]
        if context["status"] == "direct_reply" and sample["relation"] != "direct_reply":
            continue
        if drafts.parent_verified(parent, item) is False:
            continue
        fresh = detail(item)
        if fresh is None:
            break
        candidates[local] = fresh
        if drafts.parent_verified(parent, fresh):
            break
    return _context(parent, candidates.values())


def annotate(box, inbox, source, refresh, reader_session):
    """Refresh at most one Sent Items window per page, then join all matching threads."""
    conversations = {m["conversation_id"] for m in inbox if m.get("conversation_id")}
    coverage = dict(partial=True, source="hx-cache")
    for row in inbox:
        if not row.get("conversation_id"):
            status = "replied" if row.get("is_replied") is True else "unknown"
            row["reply_context"] = dict(status=status, reason="no_conversation_id")
    if not conversations:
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
            if exc.code in _ACCESS_ERRORS:
                raise
            # Keep the requested Inbox page usable during a Sent Items outage.
            coverage["error"] = exc.code

    sent = defaultdict(dict)
    rows = box.db.execute("""
        SELECT id, summary FROM messages WHERE account=? AND folder='sentitems'
          AND json_extract(summary,'$.conversation_id') IN (SELECT value FROM json_each(?))
    """, (box.account, json.dumps(list(conversations))))
    for row in rows:
        item = json.loads(row["summary"])
        if not item.get("is_draft"):
            origin = "hx-channel" if row["id"] in refreshed else "hx-cache"
            sent[item["conversation_id"]][row["id"]] = dict(item, local_id=row["id"], source=origin)

    _enrich(box, inbox, sent, source, reader_session, coverage)
    return coverage


def _enrich(box, inbox, sent, source, reader_session, coverage):
    """Share a bounded read budget across all conversations on the page."""
    details = {}
    searched = set()

    def detail(item):
        local = item["local_id"]
        if local in details:
            return details[local]
        if len(details) >= DETAIL_LIMIT:
            coverage["detail_limit_reached"] = True
            return None
        result = None
        if source == "local":
            result = box.read(local)
        elif source == "auto":
            args = dict(local_id=local, limit=BODY_LIMIT + 1, include_links=False)
            hit = read_cache.body(box, args)
            if hit and hit["result"].get("conversation_index_hash"):
                result = hit["result"]
        origin = "hx-cache"
        if result is None:
            result = reader_session().read(local)
            origin = "hx-channel"
        if (result.get("local_id") != local or result.get("folder") != item.get("folder")
                or result.get("is_draft") or result.get("conversation_id") != item.get("conversation_id")):
            raise MailError("Reply context changed.", code="reply_context_changed")
        result = dict(result, source=origin)
        if "body" in result:
            result["body"] = result["body"][:BODY_LIMIT + 1]
        details[local] = result
        return result

    def lookup(row, candidates):
        context = _resolve(row, candidates, detail)
        key = row["conversation_id"]
        if (context["status"] == "direct_reply" or source == "local" or key in searched
                or len(searched) >= SEARCH_LIMIT or len(details) >= DETAIL_LIMIT):
            return context
        # A quoted subject only narrows discovery. Never link by subject.
        subject = row.get("subject", "").strip()
        if not subject or len(subject) > 255 or '"' in subject or not subject.isprintable():
            return context
        searched.add(key)
        coverage["sent_searches"] = len(searched)
        hits = reader_session().search(subject=subject, folder="sentitems",
                                       limit=20, namespace="reply-context")
        for hit in hits:
            if (hit.get("folder") == "sentitems" and not hit.get("is_draft")
                    and hit.get("conversation_id") == key):
                candidates.setdefault(hit["local_id"], dict(hit, source="hx-search"))
        return _resolve(row, candidates, detail)

    for row in inbox:
        key = row.get("conversation_id")
        if not key:
            continue
        candidates = sent[key]
        flagged = row.get("is_replied") is True
        try:
            if flagged and "error" not in coverage:
                context = lookup(row, candidates)
            else:
                context = _context(row, candidates.values())
        except auth.LoginRequired:
            raise
        except MailError as exc:
            if exc.code in _ACCESS_ERRORS:
                raise
            coverage["error"] = exc.code
            context = _context(row, candidates.values())
        if flagged and context["status"] != "direct_reply":
            context.update(status="replied", reason="sent_copy_unverified")
        row["reply_context"] = context
