"""Direct IMAP session. EXAMINE and BODY.PEEK never change message flags."""
import base64
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re

from . import MailError, compose, gmail, hx_search, imap_mime
from .cache import Mailbox
from .imap_actions import ImapActions, keywords, parse_reference, reference
from .imap_wire import _data, _fetch_literals, _invalid, _number, _quote

MAX_MESSAGE = 24 * 1024 * 1024
_HEADERS = "(DATE FROM TO CC BCC REPLY-TO SUBJECT MESSAGE-ID REFERENCES IN-REPLY-TO)"
_ROLES = {b"\\sent": "sentitems", b"\\drafts": "drafts", b"\\archive": "archive",
          b"\\junk": "junk", b"\\trash": "deleteditems", b"\\all": "allmail",
          b"\\flagged": "flagged", b"\\important": "important"}


def _display(raw):
    # Yahoo uses IMAP4rev1 modified UTF-7 unless UTF8=ACCEPT is enabled.
    def decode(match):
        token = match[1].replace(b",", b"/")
        if not token:
            return "&"
        return base64.b64decode(token + b"=" * (-len(token) % 4), validate=True).decode("utf-16-be")
    try:
        if not raw.isascii():
            return raw.decode("utf-8")
        return re.sub(rb"&([a-zA-Z0-9+,]*)-", lambda m: decode(m).encode(), raw).decode()
    except ValueError:
        raise _invalid() from None


def _folder(row, identity):
    header = row[0] if isinstance(row, tuple) else row
    match = re.fullmatch(rb'\(([^)]*)\) (NIL|"(?:\\.|[^"])") (.+)', header)
    if not match:
        raise _invalid()
    flags, delimiter, raw = match.groups()
    flags = flags.lower().split()
    if isinstance(row, tuple):
        raw = row[1]
    elif raw.startswith(b'"'):
        if not re.fullmatch(rb'"(?:\\.|[^"\\])*"', raw):
            raise _invalid()
        raw = re.sub(rb'\\(["\\])', rb'\1', raw[1:-1])
    _quote(raw)
    delim = None if delimiter == b"NIL" else chr(delimiter[-2])
    parts = [_display(p) for p in raw.split(delim.encode())] if delim else [_display(raw)]
    path = "/".join(parts)
    role = "inbox" if raw.lower() == b"inbox" else next((_ROLES[f] for f in flags if f in _ROLES), None)
    digest = sha256(identity.encode() + b"\0" + raw).hexdigest()
    meta = dict(folder_id="imap-folder:" + digest, folder=role or path, display_name=parts[-1], path=path,
                delimiter=delim, special_use=role, selectable=b"\\noselect" not in flags and b"\\nonexistent" not in flags)
    return raw, meta


def _with_reference(msg, account):
    if "flagged" in msg:
        msg["is_flagged"] = msg["flagged"]
    # Derive the reference on output, including after moves or folder renames.
    if msg.get("gmail_message_id"):
        msg["email_id"] = gmail.reference(account, msg["gmail_message_id"])
    else:
        msg.update(reference(dict(id=msg["local_id"], folder=msg["folder_id"], remote_id=msg["id"])))
    return msg


class ImapMailbox(Mailbox):
    """The shared encrypted tables, isolated by a provider-specific account ID."""
    def __init__(self, db, identity, *, provider="yahoo"):
        if provider not in ("gmail", "yahoo"):
            raise MailError("Unknown IMAP provider.", code="invalid_account")
        self.provider = provider
        if not isinstance(identity, str) or not re.fullmatch(r"imap-account:[0-9a-f]{32}", identity):
            raise MailError("Invalid IMAP account identity.", code="invalid_account")
        super().__init__(db, identity)

    def _directory(self):
        rows = self.db.execute("SELECT metadata FROM hx_folders WHERE account=?", (self.account,))
        return (json.loads(row[0]) for row in rows)

    def folders(self):
        counts = dict(self.db.execute("SELECT folder,count(*) FROM messages WHERE account=? GROUP BY folder",
                                      (self.account,)))
        return sorted((dict(f, messages=counts.get(f["folder_id"], 0)) for f in self._directory()),
                      key=lambda f: f["path"].casefold())

    def folder_paths(self):
        return {r["folder_id"]: r["path"] for r in self._directory()}

    def resolve_folder(self, folder):
        name = folder.casefold()
        # An ID must never resolve against a sender-controlled display path.
        fields = ("folder_id",) if re.fullmatch(r"imap-folder:[0-9a-f]{64}", name) else ("folder", "path")
        alias = gmail.ALIASES.get(name) if self.provider == "gmail" else None
        if self.provider == "gmail" and name == "all":
            # Do not substitute a similarly named user label when All Mail is hidden.
            matches = [r for r in self._directory() if r.get("special_use") == "allmail"]
        else:
            matches = [r for r in self._directory() if name in {r[k].casefold() for k in fields}
                       or (alias and r.get("special_use") == alias)]
        if len(matches) > 1:
            raise MailError("Several folders match. Use a folder ID.", code="ambiguous_folder")
        if not matches or not matches[0]["selectable"]:
            raise MailError("Choose a selectable IMAP folder by name or ID.", code="folder_not_discovered")
        return matches[0]["folder_id"]

    def search(self, query="", *, folder="all", subject="", **options):
        scope = "all" if folder == "all" else self.resolve_folder(folder)
        dedup = self.provider == "gmail" and scope == "all" and options.get("local_ids") is None
        if subject:
            rows = self.db.execute("""SELECT id FROM messages WHERE account=?
                AND instr(casefold(json_extract(summary,'$.subject')),?)>0""", (self.account, subject.casefold()))
            ids = {r[0] for r in rows}
            if options.get("local_ids") is not None:
                ids.intersection_update(options["local_ids"])
            options["local_ids"] = ids
        if dedup:
            rows = gmail.unique_hits(super().search, query, options)
        else:
            rows = super().search(query=query, folder=scope, **options)
        return [_with_reference(m, self.account) for m in rows]

    def reference(self, local):
        row = self._row(local)
        message = json.loads(row["summary"]).get("gmail_message_id")
        if message:
            return dict(local_id=local, email_id=gmail.reference(self.account, message))
        return reference(row)

    def read(self, local):
        if isinstance(local, str) and local.startswith("gmail1.") and self.provider == "gmail":
            local = gmail.cached_local(self, gmail.parse_reference(local, self.account))
        elif isinstance(local, str):
            fid, epoch, uid = parse_reference(local)
            row = self.db.execute("SELECT id FROM messages WHERE account=? AND remote_id=?",
                                  (self.account, f"{fid}:{epoch}:{uid}")).fetchone()
            if not row:
                raise MailError("Message unavailable locally. Try a live read.", code="message_not_found")
            local = row[0]
        msg = super().read(local)
        if msg.get("attachments"):
            cached = {row[0] for row in self.db.execute(
                "SELECT attachment FROM files WHERE message=?", (local,))}
            for attachment in msg["attachments"]:
                attachment["cached"] = attachment["id"] in cached
        return _with_reference(msg, self.account)

    def read_attachment(self, local, attachment_id, *, offset=0, limit=32768):
        if type(offset) is not int or type(limit) is not int or not 1 <= limit <= 65536 or not 0 <= offset < 2**63-1:
            raise MailError("Invalid attachment page.", code="invalid_page")
        info = self._attachment(local, attachment_id)
        row = self.db.execute("SELECT length(content), substr(content, ?, ?) FROM files WHERE message=? AND attachment=?",
                              (offset + 1, limit, local, attachment_id)).fetchone()
        if row is None:
            raise MailError("The attachment is not cached.", code="attachment_not_cached")
        size, part = row
        if offset > size:
            raise MailError("Offset exceeds the file size.", code="invalid_page")
        return dict(local_id=local, name=info["name"], attachment_id=attachment_id, offset=offset, size=size,
                    next_offset=offset + limit if offset + limit<size else None,
                    data_base64=base64.b64encode(part or b"").decode("ascii"))


_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _internal_date(metadata):
    # IMAP always uses English month names, even with a non-English system locale.
    match = re.search(rb'INTERNALDATE " *(\d{1,2})-([A-Za-z]{3})-(\d{4} [\d:]{8} [+-]\d{4})"', metadata, re.I)
    if match:
        try:
            month = _MONTHS.index(match[2].decode().title()) + 1
            instant = datetime.strptime(f"{int(match[1])}-{month}-{match[3].decode()}", "%d-%m-%Y %H:%M:%S %z")
            return instant.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    return ""


def _day_criteria(begin, end):
    criteria = []
    for field, day in (("SINCE", begin), ("BEFORE", end)):
        if day:
            criteria.extend((field, f"{day.day:02}-{_MONTHS[day.month-1]}-{day.year:04}"))
    return criteria


def _within(value, low, high):
    if not value:
        raise MailError("An IMAP receipt date could not be verified.", code="imap_invalid_response")
    return (not low or value[:19] >= low) and (not high or value[:19] < high)


class _Record(tuple):
    """Retain the six-field tuple consumed by the generic sync and draft code."""
    gmail = None


def _records(rows):
    for metadata, body in _fetch_literals(rows):
        metadata, extensions = gmail.metadata(metadata)
        seq = re.match(rb"([0-9]+) \(", metadata)
        uids = re.findall(rb"\bUID ([0-9]+)\b", metadata, re.I)
        flags = re.search(rb"\bFLAGS \(([^)]*)\)", metadata, re.I)
        size = re.search(rb"\bRFC822\.SIZE (\d+)\b", metadata, re.I)
        if not seq or len(uids) != 1 or not flags or not size or not isinstance(body, bytes):
            raise _invalid()
        received = _internal_date(metadata)
        record = _Record((_number(seq[1]), _number(uids[0]), flags[1].lower().split(),
                          _number(size[1], 0), received, body))
        record.gmail = extensions
        yield record


class ImapClient(ImapActions):
    """Caller owns the authenticated connection and database lifetime."""
    def __init__(self, db, identity, connection, *, provider="yahoo"):
        self.cache = ImapMailbox(db, identity, provider=provider)
        self.provider = provider
        self.connection = connection
        self._folders = {}
        self.total_count = self.next_offset = None
        self._parts = {}
        self._capabilities = None
        if provider == "gmail" and b"X-GM-EXT-1" not in self.capabilities():
            raise MailError("The server did not advertise Gmail extensions.", code="unsupported_imap_operation")

    def capabilities(self):
        """Pre-login capabilities cached by imaplib can differ from authenticated ones."""
        if self._capabilities is None:
            rows = _data(self.connection.capability())
            if not rows or not all(isinstance(row, bytes) for row in rows):
                raise _invalid()
            self._capabilities = frozenset(token.upper() for row in rows for token in row.split())
        return self._capabilities

    def folders(self):
        rows = _data(self.connection.list())
        found = {}
        for row in rows:
            if not row:
                continue
            name, meta = _folder(row, self.cache.account)
            found[meta["folder_id"]] = (name, meta)
        if not found:
            raise _invalid()
        with self.cache.db:
            self.cache.db.execute("DELETE FROM hx_folders WHERE account=?", (self.cache.account,))
            for _, meta in found.values():
                self.cache._store_folder(meta)
        self._folders = found
        return self.cache.folders()

    def _select(self, folder, *, readonly=True):
        if not self._folders:
            self.folders()
        fid = self.cache.resolve_folder(folder)
        if fid not in self._folders:
            raise _invalid()
        name, meta = self._folders[fid]
        counts = _data(self.connection.select(_quote(name), readonly=readonly))
        _, epoch = self.connection.response("UIDVALIDITY")
        if len(counts) != 1 or not epoch or len(epoch) != 1:
            raise _invalid()
        return meta, _number(epoch[0]), _number(counts[0], 0)

    def _store(self, meta, epoch, record, *, full=False):
        _, uid, flags, size, received, body = record
        if full and (size > MAX_MESSAGE or len(body) > MAX_MESSAGE):
            raise MailError("Message exceeds the 24 MiB IMAP read limit.", code="message_too_large")
        if full and len(body) != size:
            raise _invalid()
        fid = meta["folder_id"]
        key = f"{fid}:{epoch}:{uid}"
        # A UID's contents are immutable within its folder and UIDVALIDITY.
        # Refresh flags without evicting cached details or downloaded files.
        row = None
        if not full or self.provider == "gmail":
            row = self.cache.db.execute("""
                SELECT CASE WHEN NOT ? THEN details END, json_extract(summary,'$.gmail_message_id')
                FROM messages WHERE account=? AND remote_id=?
            """, (full, self.cache.account, key)).fetchone()
        if self.provider == "gmail" and (
                not getattr(record, "gmail", None) or (row and row[1] and row[1] != record.gmail["gmail_message_id"])):
            raise _invalid()
        if row and row[0]:
            msg = json.loads(row[0])
        else:
            msg, parts = imap_mime.decode(body, key, full=full)
            if full:
                self._parts = parts
        msg.update(id=key, change_key=key, folder=meta["folder"], folder_id=fid, folder_path=meta["path"],
                   received=received or msg.get("received", ""), size=size, is_read=b"\\seen" in flags,
                   is_draft=b"\\draft" in flags or meta.get("special_use") == "drafts",
                   is_replied=b"\\answered" in flags, flagged=b"\\flagged" in flags)
        if self.provider == "gmail":
            msg.update(record.gmail)
            # Gmail can omit the currently selected label from X-GM-LABELS.
            # FETCH in its own UID namespace proves that custom membership.
            path = meta["path"]
            if not meta["special_use"] and not path.casefold().startswith(("[gmail]/", "[googlemail]/")):
                for key in ("gmail_labels", "categories"):
                    if path not in msg[key]:
                        msg[key] = [*msg[key], path]
        else:
            msg["categories"] = keywords(flags)
        if full and msg["is_draft"]:
            msg["body"] = compose.normalized(msg["body"]).strip()
            msg["draft_revision"] = imap_mime.revision(key, body)
        if not msg["is_draft"]:
            msg.pop("draft_revision", None)
        return self.cache._store(fid, msg, full=full or "body" in msg)

    def list_messages(self, folder="inbox", limit=20, offset=0):
        return self.search(folder=folder, limit=limit, offset=offset)

    def _search_uids(self, criteria):
        matches = _data(self.connection.uid("SEARCH", *criteria))
        if len(matches) != 1 or not isinstance(matches[0], bytes):
            raise _invalid()
        return {_number(s) for s in matches[0].split()}

    def _dated_uids(self, criteria, low, high):
        """IMAP SEARCH uses calendar days without offsets. Verify edge instants before paging."""
        try:
            start = date.fromisoformat(low[:10]) if low else None
            end = date.fromisoformat(high[:10]) if high else None
            # Include every possible source UTC offset. Only interior days are
            # guaranteed to lie inside the requested UTC half-open interval.
            outer = _day_criteria(start and start - timedelta(days=1), end and end + timedelta(days=2))
            first = start and start + timedelta(days=2)
            last = end and end - timedelta(days=1)
        except OverflowError:
            raise MailError("Dates exceed the IMAP range.", code="invalid_arguments") from None
        candidates = self._search_uids(criteria + outer)
        verified = set()
        if len(candidates) > 200 and (not first or not last or first < last):
            verified = candidates & self._search_uids(criteria + _day_criteria(first, last))
        edges = sorted(candidates - verified)
        for i in range(0, len(edges), 200):
            group = edges[i:i+200]
            rows = _data(self.connection.uid("FETCH", ",".join(map(str, group)), "(UID INTERNALDATE)"))
            missing = set(group)
            for row in rows:
                if not isinstance(row, bytes) or b"INTERNALDATE" not in row.upper():
                    continue
                ids = re.findall(rb"\bUID ([0-9]+)\b", row, re.I)
                if len(ids) != 1 or (uid := _number(ids[0])) not in missing:
                    raise _invalid()
                missing.remove(uid)
                if _within(_internal_date(row), low, high):
                    verified.add(uid)
            if missing:
                raise MailError("The mailbox changed during search. Refresh the folder.", code="imap_page_changed")
        return verified

    def search(self, query="", *, folder="inbox", sender="", subject="", unread_only=False, limit=20,
               offset=0, received_after="", received_before="", time_zone="local", has_attachments=False):
        """Use Gmail's native query for Gmail, otherwise literal IMAP TEXT matching."""
        criteria = []
        if type(has_attachments) is not bool or (has_attachments and self.provider != "gmail"):
            raise MailError("Live attachment filtering requires Gmail.", code="invalid_arguments")
        search_key = "X-GM-RAW" if self.provider == "gmail" else "TEXT"
        for field, text in ((search_key, query), ("FROM", sender), ("SUBJECT", subject)):
            if text:
                criteria.extend((field, _quote(text.encode("utf-8"))))
        if has_attachments:
            criteria.extend(("X-GM-RAW", _quote(b"has:attachment")))
        if unread_only:
            criteria.append("UNSEEN")
        low, high = hx_search.bounds(received_after, received_before, time_zone)
        return self._page(folder, criteria, limit, offset, low=low, high=high)

    def live_thread(self, local_id, limit=20, offset=0):
        """Use only a server-observed thread ID. Never derive it from MIME or a subject."""
        if self.provider != "gmail":
            raise MailError("Live thread lookup requires Gmail.", code="unsupported_imap_operation")
        if type(local_id) is not int or not 0 < local_id < 2**63:
            raise MailError("Choose a valid local message ID.", code="invalid_arguments")
        thread = json.loads(self.cache._row(local_id)["summary"]).get("gmail_thread_id")
        if not gmail.valid_id(thread):
            raise MailError("Refresh this message to obtain its Gmail thread ID.", code="thread_unavailable")
        return self._page("all", ["X-GM-THRID", thread], limit, offset, thread=thread)

    def _page(self, folder, criteria, limit, offset, *, low="", high="", thread=None):
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset < 2**63:
            raise MailError("Choose 1–100 messages and a nonnegative offset.", code="invalid_page")
        by_uid = bool(criteria or low or high)
        meta, epoch, count = self._select(folder)
        self.next_offset = None
        if by_uid:
            # uid() passes tokens through verbatim, unlike imaplib.search().
            if not all(term.isascii() for term in criteria):
                criteria = ["CHARSET", "UTF-8", *criteria]
            candidates = self._dated_uids(criteria, low, high) if low or high else self._search_uids(criteria)
            uids = sorted(candidates, reverse=True)
            count = len(uids)
        self.total_count = count
        if offset >= count:
            return []
        fields = self.header_fields()
        end = min(offset + limit, count)
        if by_uid:
            wanted = uids[offset:end]
            rows = _data(self.connection.uid("FETCH", ",".join(map(str, wanted)), fields))
        else:
            wanted = range(count - offset, count - end, -1)
            rows = _data(self.connection.fetch(f"{wanted[-1]}:{wanted[0]}", fields))
        records = {}
        for item in _records(rows):
            if thread and (not item.gmail or item.gmail["gmail_thread_id"] != thread):
                raise _invalid()
            if (low or high) and not _within(item[4], low, high):
                raise _invalid()
            index = item[1] if by_uid else item[0]
            if index not in wanted or index in records:
                raise _invalid()
            records[index] = item
        if len({r[1] for r in records.values()}) != len(wanted):
            raise MailError("The mailbox changed during listing. Refresh the folder.", code="imap_page_changed")
        with self.cache.db:
            ids = [self._store(meta, epoch, records[n]) for n in wanted]
            summaries = self.cache.search(local_ids=ids, limit=limit)
        by_id = {r["local_id"]: r for r in summaries}
        self.next_offset = end if end < count else None
        return [by_id[n] for n in ids]

    def gmail_record(self, folder, gmail_message_id, *, full=False):
        """Look up an exact Gmail ID in a specific label and verify it on FETCH."""
        if self.provider != "gmail":
            raise MailError("Gmail account required.", code="invalid_account")
        gmail.reference(self.cache.account, gmail_message_id)  # validate the unsigned wire value
        meta, epoch, _ = self._select(folder)
        matches = self._search_uids(["X-GM-MSGID", gmail_message_id])
        if not matches:
            raise MailError("Message unavailable in this Gmail folder.", code="message_not_found")
        if len(matches) != 1:
            raise _invalid()
        record = self._fetch_one(matches.pop(), full=full)
        if not record.gmail or record.gmail["gmail_message_id"] != gmail_message_id:
            raise _invalid()
        with self.cache.db:
            return self.cache.read(self._store(meta, epoch, record, full=full)), record

    def _gmail_lookup(self, value, full):
        message = gmail.parse_reference(value, self.cache.account)
        if not self._folders:
            self.folders()
        folders = [meta for _, meta in self._folders.values() if meta["selectable"]]
        # All Mail omits spam and trash. If hidden, search available labels.
        order = {"allmail": 0, "deleteditems": 1, "junk": 2}
        if any(meta["special_use"] == "allmail" for meta in folders):
            folders = [meta for meta in folders if meta["special_use"] in order]
        for meta in sorted(folders, key=lambda row: order.get(row["special_use"], 3)):
            try:
                return self.gmail_record(meta["folder_id"], message, full=full)
            except MailError as exc:
                if exc.code != "message_not_found":
                    raise
        raise MailError("Message unavailable in visible Gmail folders.", code="message_not_found")

    def _live_record(self, local, *, full=False, readonly=True):
        if isinstance(local, str) and local.startswith("gmail1.") and self.provider == "gmail":
            if not readonly:
                raise MailError("Select a label-specific local ID before editing.", code="invalid_arguments")
            return self._gmail_lookup(local, full)
        if isinstance(local, str):
            fid, epoch, uid = parse_reference(local)
        else:
            row = self.cache._row(local)
            fid, epoch, uid = parse_reference(reference(row)["email_id"])
        meta, actual, _ = self._select(fid, readonly=readonly)
        if actual != epoch:
            raise MailError("Folder identity changed. List messages again.", code="imap_stale_reference")
        record = self._fetch_one(uid, full=full)
        with self.cache.db:
            saved = self._store(meta, actual, record, full=full)
            if not isinstance(local, str) and saved != local:
                raise _invalid()
            return self.cache.read(saved), record

    def header_fields(self, *, full=False):
        body = f"[]<0.{MAX_MESSAGE + 1}>" if full else f"[HEADER.FIELDS {_HEADERS}]<0.32768>"
        extensions = f" {gmail.FIELDS}" if self.provider == "gmail" else ""
        return f"(UID FLAGS RFC822.SIZE INTERNALDATE{extensions} BODY.PEEK{body})"

    def _fetch_one(self, uid, *, full=False):
        fields = self.header_fields(full=full)
        records = list(_records(_data(self.connection.uid("FETCH", str(uid), fields))))
        if not records:
            raise MailError("This message is no longer in the folder.", code="message_not_found")
        if len(records) != 1 or records[0][1] != uid:
            raise _invalid()
        return records[0]

    def read(self, local):
        return self._live_record(local, full=True)[0]

    def attachments(self, local):
        if "attachments" not in self.cache.read(local):
            self.read(local)
        return self.cache.attachments(local)

    def cache_files(self, local, attachment_ids):
        missing = []
        for key in attachment_ids:
            self.cache._attachment(local, key)
            if not self.cache.db.execute("SELECT 1 FROM files WHERE message=? AND attachment=?", (local, key)).fetchone():
                missing.append(key)
        if any(key not in self._parts for key in missing):
            self.read(local)
        with self.cache.db:
            for key in missing:
                if key not in self._parts:
                    raise MailError("Unknown attachment on this message.", code="attachment_not_found")
                self.cache._save_file(local, key, self._parts[key])

    def download(self, local, attachment_id):
        self.cache_files(local, [attachment_id])
        return self.cache.download(local, attachment_id)

    def read_attachment(self, local, attachment_id, *, offset=0, limit=32768):
        self.cache_files(local, [attachment_id])
        return self.cache.read_attachment(local, attachment_id, offset=offset, limit=limit)
