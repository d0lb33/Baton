"""Parse a bounded subset of Outlook AQS into parameterized SQLite predicates."""
from datetime import date, datetime, timedelta, timezone
import re

from . import MailError

_TOKEN = re.compile(r'\s*(?:([a-zA-Z]+:)|("(?:[^"]|"")*")|([()-])|([^\s()"]+))')
_FIELDS = {"from": "sender", "subject": "subject", "body": "body", "contents": "body",
           "attachment": "filenames", "attachments": "filenames", "to": "to"}
_FLAGS = {"hasattachment": "has_attachments", "hasattachments": "has_attachments",
          "isread": "is_read", "isunread": "is_read", "unread": "is_read", "isdraft": "is_draft"}
_TEXT = {"sender": ["json_extract(summary,'$.from')", "json_extract(summary,'$.from_name')"],
         "subject": ["json_extract(summary,'$.subject')"], "preview": ["json_extract(summary,'$.preview')"],
         "body": ["json_extract(details,'$.body')"]}


def _unsupported():
    return MailError("This query needs Outlook search. Use a live session with --source server.",
                     code="unsupported_local_query")


def _invalid():
    return MailError("Check search quotes, parentheses and operators.", code="invalid_query")


def _day(value):
    today = datetime.now(timezone.utc).date()
    if value in ("today", "yesterday", "tomorrow"):
        return today + timedelta(days={"today": 0, "yesterday": -1, "tomorrow": 1}[value])
    if "/" in value:
        return datetime.strptime(value, "%m/%d/%Y").date()
    return date.fromisoformat(value)


def _dates(value):
    value = value.casefold()
    today = datetime.now(timezone.utc).date()
    if value in ("this week", "last week"):
        start = today - timedelta(days=today.weekday() + (7 if value == "last week" else 0))
        return start, start + timedelta(days=7)
    if value in ("this month", "last month"):
        start = today.replace(day=1)
        if value == "last month":
            return (start - timedelta(days=1)).replace(day=1), start
        return start, (start + timedelta(days=32)).replace(day=1)
    if ".." in value:
        a, b = value.split("..", 1)
        return _day(a), _day(b) + timedelta(days=1)
    op = re.match(r"<=|>=|<|>|=", value)
    day = _day(value[op.end():] if op else value)
    following = day + timedelta(days=1)
    return {">=": (day, None), ">": (following, None), "<=": (None, following),
            "<": (None, day), "=": (day, following)}[op.group() if op else "="]


class Parser:
    def __init__(self, query, indexed):
        self.tokens = []
        self.params = []
        self.indexed = indexed
        query = query.strip()
        if not query or len(query) > 2048:
            raise _invalid()
        pos = 0
        while pos < len(query):
            m = _TOKEN.match(query, pos)
            if not m or len(self.tokens) >= 96:
                raise _invalid()
            self.tokens.append(m.group(m.lastindex))
            pos = m.end()
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self):
        token = self.peek()
        if token is None:
            raise _invalid()
        self.i += 1
        return token

    def parse(self):
        sql = self.disjunction("")
        if self.peek() is not None:
            raise _invalid()
        return sql, self.params

    def disjunction(self, field):
        terms = [self.conjunction(field)]
        while self.peek() == "OR":
            self.take()
            terms.append(self.conjunction(field))
        return "(" + " OR ".join(terms) + ")"

    def conjunction(self, field):
        terms = [self.atom(field)]
        while self.peek() not in (None, ")", "OR"):
            if self.peek() == "AND":
                self.take()
            terms.append(self.atom(field))
        return "(" + " AND ".join(terms) + ")"

    def atom(self, field):
        token = self.take()
        if token in ("NOT", "-"):
            return "NOT (" + self.atom(field) + ")"
        if token == "(":
            sql = self.disjunction(field)
            if self.take() != ")":
                raise _invalid()
            return sql
        if token in ("AND", "OR", ")"):
            raise _invalid()
        if token.endswith(":"):
            if field:
                raise _invalid()
            return self.atom(token[:-1].casefold())
        value = token[1:-1].replace('""', '"') if token.startswith('"') else token
        if not value:
            raise _invalid()
        if field in ("received", "sent"):
            if value.casefold() in ("this", "last") and self.peek() in ("week", "month"):
                value += " " + self.take()
            try:
                start, end = _dates(value)
            except (ValueError, OverflowError):
                raise _unsupported() from None
            col = "date" if field == "received" else "json_extract(summary,'$.sent')"
            parts = [col + " != ''"]
            for op, bound in ((">=", start), ("<", end)):
                if bound:
                    parts.append(col + " " + op + " ?")
                    self.params.append(bound.isoformat())
            return "(" + " AND ".join(parts) + ")"
        if field in _FLAGS:
            truth = {"true": 1, "false": 0, "yes": 1, "no": 0, "1": 1, "0": 0}.get(value.casefold())
            if truth is None:
                raise _unsupported()
            self.params.append(1 - truth if field in ("unread", "isunread") else truth)
            return "json_extract(summary,'$." + _FLAGS[field] + "') = ?"
        if field in ("category", "categories"):
            # Preserve SQL NULL for unknown labels, even under NOT.
            self.params.append(value.casefold())
            return ("CASE WHEN json_type(summary,'$.categories')='array' THEN "
                    "EXISTS(SELECT 1 FROM json_each(summary,'$.categories') c "
                    "WHERE casefold(c.value)=?) END")
        if field and field not in _FIELDS:
            raise _unsupported()
        if "*" in value or "?" in value:
            raise _unsupported()
        cols = [_FIELDS[field]] if field else ["subject", "sender", "preview", "body", "filenames"]
        folded = value.casefold()
        if self.indexed and len(folded) >= 3 and cols != ["to"]:
            self.params.append("{" + " ".join(cols) + '} : "' + folded.replace('"', '""') + '"')
            return "id IN (SELECT rowid FROM mail_trigrams WHERE mail_trigrams MATCH ?)"
        parts = []
        for col in cols:
            if col in ("to", "filenames"):
                key, name = ("to", "a.value") if col == "to" else ("attachments", "json_extract(a.value,'$.name')")
                parts.append(f"EXISTS(SELECT 1 FROM json_each(details,'$.{key}') a WHERE instr(casefold({name}),?)>0)")
                self.params.append(folded)
            else:
                for expr in _TEXT[col]:
                    parts.append("instr(casefold(" + expr + "),?)>0")
                    self.params.append(folded)
        return "(" + " OR ".join(parts) + ")"
