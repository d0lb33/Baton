"""Build an Outlook query and verify a single, correlated message-result page."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from hashlib import sha256
import json
import time
from uuid import uuid4

from . import MailError, hx


def zone(name):
    try:
        return None if name == "local" else ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError, UnicodeError):
        raise MailError("Use local, UTC or an IANA time zone.", code="invalid_arguments") from None


def bounds(after, before, time_zone="local"):
    """Convert each civil midnight separately so DST transitions are respected."""
    if not (after or before):
        return "", ""
    try:
        tz = zone(time_zone)
        def midnight(day):
            if not day:
                return ""
            value = date.fromisoformat(day)
            if value.isoformat() != day:
                raise ValueError
            # astimezone on a naive datetime uses the system zone on that date.
            instant = datetime.combine(value, datetime.min.time(), tzinfo=tz)
            return instant.astimezone(timezone.utc).isoformat()[:19]
        low, high = midnight(after), midnight(before)
        if low and high and low >= high:
            raise ValueError
        return low, high
    except (ValueError, OverflowError, OSError, ZoneInfoNotFoundError, UnicodeError):
        raise MailError("Use ordered YYYY-MM-DD dates and local, UTC or an IANA time zone.",
                        code="invalid_arguments") from None


def server_days(low, high):
    """Exchange searches whole UTC days. Trim the two edges after retrieval."""
    end = high[:10]
    if high and high[11:] != "00:00:00":
        try:
            end = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
        except OverflowError:
            raise MailError("End date exceeds the supported range.", code="invalid_arguments") from None
    return low[:10], end


def expression(query="", *, sender="", subject="", received_after="", received_before="",
               has_attachments=False, unread_only=False):
    def quoted(value):
        if '"' in value:
            raise MailError("Remove embedded quotes from sender or subject.", code="invalid_arguments")
        return '"' + value.strip() + '"'

    parts = []
    if sender.strip():
        parts.append("from:" + quoted(sender))
    if subject.strip():
        parts.append("subject:" + quoted(subject))
    for day, op in ((received_after, ">="), (received_before, "<")):
        if day:
            try:
                if date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            except ValueError:
                raise MailError("Use YYYY-MM-DD for dates.", code="invalid_arguments") from None
            parts.append("received:" + op + day)
    if received_after and received_before and received_after >= received_before:
        raise MailError("The end date must follow the start date.", code="invalid_arguments")
    if has_attachments:
        parts.append("hasattachment:yes")
    if unread_only:
        parts.append("isread:false")
    if query.strip():
        parts.insert(0, "(" + query.strip() + ")" if parts else query.strip())
    text = " AND ".join(parts)
    if not text or len(text) > 2048 or any(ord(ch) < 32 for ch in text):
        raise MailError("Supply search text or filters. Use list_messages for browsing.", code="invalid_arguments")
    return text


_IDS = ("32.36/18.47", "32.36/4.58", "32.36/18.48")
_MORE = "32.36/32.38/32.39/6.52"
_NEXT = "32.36/32.38/32.39/17.34"
_STATUS = "32.36/20.19"


def page(request, reply, offset):
    try:
        fields = dict(hx._fields(request))
        expected = {p: fields[p] for p in _IDS}
        limit = fields["32.36/32.37/3.35"]
        seen = {}
        hits = 0
        for p, v in hx._fields(reply):
            if p == "32.36/32.38/32.39/20.54" and v is None:
                hits += 1
            if p not in (*_IDS, _MORE, _NEXT, _STATUS):
                continue
            if v is None:
                if p in seen:
                    raise ValueError
            elif seen.get(p) is not None:
                raise ValueError
            seen[p] = v
        if any(seen[p] != expected[p] for p in _IDS):
            raise ValueError
        if seen[_STATUS] != 200:
            raise MailError("Outlook did not confirm this search.", code="hx_search_failed")
        more, next_page = seen[_MORE], seen[_NEXT]
        if more not in (0, 1) or type(next_page) is not int or (more and next_page <= offset):
            raise ValueError
        # Outlook sometimes clears MoreDataAvailable on a full page even
        # though the next offset returns another message. Allow a final empty page.
        partial = bool(more) or (hits >= limit and next_page > offset)
        return {"partial": partial, "next_offset": next_page if partial else None, "hits": hits}
    except (ValueError, KeyError, TypeError):
        raise MailError("Invalid Outlook search reply.", code="invalid_hx_reply") from None


class Continuation:
    """Track the latest live search per account and query without storing query text."""

    def __init__(self, cache, text, scope, offset, namespace=None):
        self.cache = cache
        self.offset = offset
        digest = sha256(json.dumps([namespace, scope, text]).encode()).hexdigest()
        self.key = (cache.account, digest)
        self.seen = set()
        if not offset:
            self.ids = (str(uuid4()), str(uuid4()))
            return
        pages = cache.db.execute("""
            SELECT search_id, logical_id, ids, next_start, fetched FROM hx_search_pages
            WHERE account=? AND digest=? AND start<? ORDER BY start
        """, (*self.key, offset)).fetchall()
        if (not pages or pages[-1]["next_start"] != offset
                or pages[-1]["fetched"] < time.time() - 900):
            raise MailError("Start the search again and follow coverage.next_offset.",
                            code="hx_search_expired")
        self.ids = pages[-1]["search_id"], pages[-1]["logical_id"]
        for row in pages:
            self.seen.update(json.loads(row["ids"]))

    def save(self, ids, next_offset):
        db = self.cache.db
        now = time.time()
        with db:
            # Acquire the SQLite writer lock before checking the active search.
            db.execute("DELETE FROM hx_search_pages WHERE fetched < ?", (now - 900,))
            # A concurrent restart must never inherit pages from an older search.
            if self.offset and not db.execute("""
                SELECT 1 FROM hx_search_pages WHERE account=? AND digest=? AND next_start=?
                AND search_id=? AND logical_id=?
            """, (*self.key, self.offset, *self.ids)).fetchone():
                raise MailError("Search restarted. Start from the first page.", code="hx_search_expired")
            db.execute("DELETE FROM hx_search_pages WHERE account=? AND digest=? AND start>=?",
                       (*self.key, self.offset))
            if next_offset is not None:
                db.execute("UPDATE hx_search_pages SET fetched=? WHERE account=? AND digest=?",
                           (now, *self.key))
                db.execute("INSERT INTO hx_search_pages VALUES(?,?,?,?,?,?,?,?)",
                           (*self.key, self.offset, next_offset, *self.ids, now, json.dumps(ids)))
