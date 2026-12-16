"""One Outlook expression tree for candidate queries, local checks and excerpts."""
import re

from . import MailError, hx_search, outlook_query


def _excerpt(text, value):
    # Keep the matching term visible even when the canonical preview is unrelated.
    start = text.casefold().find(value.casefold())
    if start < 0:
        return None
    low = max(0, start - 28)
    high = min(len(text), low + max(86, min(len(value) + 40, 160)))
    return ("…" if low else "") + " ".join(text[low:high].split()) + ("…" if high < len(text) else "")


def _text_fields(msg, field):
    if field in ("", "subject"):
        yield "subject", msg.get("subject")
    if field in ("", "sender"):
        yield "from", msg.get("from")
        yield "from_name", msg.get("from_name")
    if field == "to":
        for recipient in msg.get("to", []):
            yield "to", recipient
    if field in ("", "body"):
        yield "body", msg.get("body")
    if not field:
        yield "preview", msg.get("preview")
    if field in ("", "filenames"):
        for attachment in msg.get("attachments", []):
            yield "attachment", attachment.get("name")


def _evaluate(node, msg, zone):
    """Three-valued logic. Missing text cannot prove a negative, including under NOT."""
    op = node[0]
    if op in ("AND", "OR"):
        results = [_evaluate(child, msg, zone) for child in node[1]]
        states = [s for s, _ in results]
        decisive = op == "OR"
        state = decisive if decisive in states else (None if None in states else not decisive)
        return state, next((match for s, match in results if s and match), None)
    if op == "NOT":
        state, _ = _evaluate(node[1], msg, zone)
        return (None if state is None else not state), None
    _, field, value = node
    if field in ("received", "sent"):
        low, high = outlook_query.interval(value, zone)
        stamp = (msg.get(field) or "")[:19]
        return ((not low or low <= stamp) and (not high or stamp < high) if stamp else None), None
    if field in outlook_query._FLAGS:
        actual = msg.get(outlook_query._FLAGS[field])
        expected = value.casefold() in ("yes", "true", "1")
        if field in ("unread", "isunread"):
            expected = not expected
        return (None if actual is None else actual == expected), None
    if field in ("category", "categories"):
        labels = msg.get("categories")
        if labels is None:
            return None, None
        return value.casefold() in {c.casefold() for c in labels}, None
    column = outlook_query._FIELDS.get(field, "")
    for key, text in _text_fields(msg, column):
        if text and (excerpt := _excerpt(text, value)) is not None:
            return True, dict(field=key, excerpt=excerpt)
    complete = "body" in msg and not msg.get("partial") and not msg.get("truncated")
    if column == "to":
        known = "recipient_names" in msg and not msg.get("recipients_incomplete")
    elif column == "filenames":
        known = msg.get("has_attachments") is False or "attachments" in msg
    else:
        known = column == "subject" or (column == "sender" and msg.get("from")) or complete
    return (False if known else None), None


def _candidate(node, zone, deep, negative=False):
    """Use UTC candidate days. Exact civil boundaries are checked against each message."""
    op = node[0]
    if op in ("AND", "OR"):
        return "(" + (" " + op + " ").join(_candidate(n, zone, deep, negative) for n in node[1]) + ")"
    if op == "NOT":
        return "NOT " + _candidate(node[1], zone, deep, not negative)
    _, field, value = node
    if field in ("received", "sent"):
        low, high = outlook_query.interval(value, zone)
        start, end = hx_search.server_days(low, high)
        if negative:
            # NOT needs an inner approximation, so edge hours are still candidates.
            start = hx_search.server_days("", low)[1]
            end = high[:10]
        tests = [field + ":" + operator + day for day, operator in ((start, ">="), (end, "<")) if day]
        return "(" + " AND ".join(tests) + ")"
    prefix = field + ":" if field else ""
    if field in outlook_query._FLAGS:
        return prefix + value
    if deep and not negative and field in ("", "subject", "body") and re.fullmatch(r"\w+(?: +\w+)+", value):
        return "(" + " AND ".join(prefix + '"' + word + '"' for word in value.split()) + ")"
    return prefix + '"' + value.replace('"', '""') + '"'


class Plan:
    def __init__(self, args, deep=False):
        self.zone = args.get("time_zone", "local")
        query = args.get("query", "")
        self.query = query
        self.tree = None
        self.unsupported = False
        self.phrase = '"' in query
        filters = {key: args.get(key) or "" for key in ("sender", "subject", "unread_only", "has_attachments")}
        if not (query.strip() or any(filters.values())):
            return
        try:
            parser = outlook_query.Parser(hx_search.expression(query, **filters), time_zone=self.zone)
            parser.parse()
            self.tree = parser.tree
            if query:
                raw = outlook_query.Parser(query, time_zone=self.zone)
                raw.parse()
                inline_dates = any(t.casefold() in ("received:", "sent:") for t in raw.tokens)
                if inline_dates or (deep and self.phrase):
                    self.query = _candidate(raw.tree, self.zone, deep)
        except MailError as exc:
            if exc.code != "unsupported_local_query":
                raise
            self.unsupported = True

    def evaluate(self, msg):
        if self.unsupported:
            return None, None
        if not self.tree:
            return True, None
        return _evaluate(self.tree, msg, self.zone)
