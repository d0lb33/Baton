"""Read-only IMAP session. EXAMINE and BODY.PEEK never change message flags."""
import base64
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

from . import MailError, imap_mime
from .cache import Mailbox

MAX_MESSAGE = 24 * 1024 * 1024
_HEADERS = "(DATE FROM TO CC BCC REPLY-TO SUBJECT MESSAGE-ID)"
_ROLES = {b"\\sent": "sentitems", b"\\drafts": "drafts", b"\\archive": "archive",
          b"\\junk": "junk", b"\\trash": "deleteditems", b"\\all": "allmail"}


def _invalid():
    return MailError("Unexpected IMAP response. Refresh the folder.", code="imap_invalid_response")


def _data(response):
    status, rows = response
    if status != "OK":
        raise MailError("The IMAP server could not complete the request.", code="imap_request_failed")
    if not isinstance(rows, list):
        raise _invalid()
    return rows


def _number(raw, minimum=1):
    if not isinstance(raw, bytes) or not re.fullmatch(rb"[0-9]{1,10}", raw) or not minimum <= int(raw) < 2**32:
        raise _invalid()
    return int(raw)


def _quote(raw):
    if not raw or re.search(rb"[\x00-\x1f\x7f]", raw):
        raise MailError("Invalid IMAP name or search term.", code="invalid_argument")
    return b'"' + raw.replace(b'\\', b'\\\\').replace(b'"', b'\\"') + b'"'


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
                delimiter=delim, selectable=b"\\noselect" not in flags and b"\\nonexistent" not in flags)
    return raw, meta


class ImapMailbox(Mailbox):
    """The shared encrypted tables, isolated by a provider-specific account ID."""
    def __init__(self, db, identity):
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
        matches = [r for r in self._directory()
                   if name in {r[k].casefold() for k in ("folder", "folder_id", "path")}]
        if len(matches) > 1:
            raise MailError("Several folders match. Use a folder ID.", code="ambiguous_folder")
        if not matches or not matches[0]["selectable"]:
            raise MailError("Choose a selectable IMAP folder by name or ID.", code="folder_not_discovered")
        return matches[0]["folder_id"]

    def search(self, query="", *, folder="all", subject="", **options):
        scope = "all" if folder == "all" else self.resolve_folder(folder)
        if subject:
            rows = self.db.execute("""SELECT id FROM messages WHERE account=?
                AND instr(casefold(json_extract(summary,'$.subject')),?)>0""", (self.account, subject.casefold()))
            ids = {r[0] for r in rows}
            if options.get("local_ids") is not None:
                ids.intersection_update(options["local_ids"])
            options["local_ids"] = ids
        return super().search(query=query, folder=scope, **options)

    def read(self, local):
        msg = super().read(local)
        if msg.get("attachments"):
            cached = {row[0] for row in self.db.execute(
                "SELECT attachment FROM files WHERE message=?", (local,))}
            for attachment in msg["attachments"]:
                attachment["cached"] = attachment["id"] in cached
        return msg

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


def _records(rows):
    """imaplib returns a (prefix, literal) pair followed by the closing line."""
    for index, row in enumerate(rows):
        if not isinstance(row, tuple):
            continue  # unsolicited flag updates (or no matching messages)
        prefix, body = row
        if index + 1 >= len(rows) or not isinstance(rows[index + 1], bytes) or not rows[index + 1].endswith(b")"):
            raise _invalid()
        metadata = prefix + b" " + rows[index + 1]
        seq = re.match(rb"([0-9]+) \(", prefix)
        uids = re.findall(rb"\bUID ([0-9]+)\b", metadata, re.I)
        flags = re.search(rb"\bFLAGS \(([^)]*)\)", metadata, re.I)
        size = re.search(rb"\bRFC822\.SIZE (\d+)\b", metadata, re.I)
        if not seq or len(uids) != 1 or not flags or not size or not isinstance(body, bytes):
            raise _invalid()
        date = re.search(rb'INTERNALDATE "([^"]+)"', metadata, re.I)
        received = ""
        if date:
            try:
                instant = datetime.strptime(date[1].decode("ascii").strip(), "%d-%b-%Y %H:%M:%S %z")
                received = instant.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            except (ValueError, OverflowError):
                pass
        yield _number(seq[1]), _number(uids[0]), flags[1].lower().split(), _number(size[1], 0), received, body


class ImapClient:
    """Caller owns the authenticated connection and database lifetime."""
    def __init__(self, db, identity, connection):
        self.cache = ImapMailbox(db, identity)
        self.connection = connection
        self._folders = {}
        self.total_count = self.next_offset = None
        self._parts = {}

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

    def _select(self, folder):
        if not self._folders:
            self.folders()
        fid = self.cache.resolve_folder(folder)
        if fid not in self._folders:
            raise _invalid()
        name, meta = self._folders[fid]
        counts = _data(self.connection.select(_quote(name), readonly=True))
        _, epoch = self.connection.response("UIDVALIDITY")
        if not counts or not epoch:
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
        row = None if full else self.cache.db.execute(
            "SELECT details FROM messages WHERE account=? AND remote_id=?", (self.cache.account, key)).fetchone()
        if row and row[0]:
            msg = json.loads(row[0])
        else:
            msg, parts = imap_mime.decode(body, key, full=full)
            if full:
                self._parts = parts
        msg.update(id=key, change_key=key, folder=meta["folder"], folder_id=fid, folder_path=meta["path"],
                   received=received or msg.get("sent", ""), size=size, is_read=b"\\seen" in flags,
                   is_draft=b"\\draft" in flags, is_replied=b"\\answered" in flags, flagged=b"\\flagged" in flags)
        return self.cache._store(fid, msg, full=full or "body" in msg)

    def list_messages(self, folder="inbox", limit=20, offset=0):
        return self.search(folder=folder, limit=limit, offset=offset)

    def search(self, query="", *, folder="inbox", sender="", subject="", unread_only=False, limit=20, offset=0):
        """Use a bounded FETCH window; literal single-folder SEARCH returns UIDs."""
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise MailError("Choose 1–100 messages and a nonnegative offset.", code="invalid_page")
        criteria = []
        for field, text in (("TEXT", query), ("FROM", sender), ("SUBJECT", subject)):
            if text:
                criteria.extend((field, _quote(text.encode("utf-8"))))
        if unread_only:
            criteria.append("UNSEEN")
        meta, epoch, count = self._select(folder)
        self.next_offset = None
        if criteria:
            # uid() passes tokens through verbatim, unlike imaplib.search().
            if not all(term.isascii() for term in criteria):
                criteria = ["CHARSET", "UTF-8", *criteria]
            matches = _data(self.connection.uid("SEARCH", *criteria))
            if not matches or len(matches) != 1 or not isinstance(matches[0], bytes):
                raise _invalid()
            uids = sorted({_number(s) for s in matches[0].split()}, reverse=True)
            count = len(uids)
        self.total_count = count
        if offset >= count:
            return []
        fields = f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS {_HEADERS}]<0.32768>)"
        end = min(offset + limit, count)
        if criteria:
            wanted = uids[offset:end]
            rows = _data(self.connection.uid("FETCH", ",".join(map(str, wanted)), fields))
        else:
            wanted = range(count - offset, count - end, -1)
            rows = _data(self.connection.fetch(f"{wanted[-1]}:{wanted[0]}", fields))
        records = {}
        for item in _records(rows):
            index = item[1] if criteria else item[0]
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

    def read(self, local):
        row = self.cache._row(local)
        fid, epoch, uid = row["remote_id"].rsplit(":", 2)
        if fid != row["folder"] or not re.fullmatch(r"imap-folder:[0-9a-f]{64}", fid):
            raise _invalid()
        uid = _number(uid.encode())
        meta, actual, _ = self._select(fid)
        if str(actual) != epoch:
            raise MailError("Folder identity changed. List messages again.", code="imap_stale_reference")
        fields = f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[]<0.{MAX_MESSAGE + 1}>)"
        records = list(_records(_data(self.connection.uid("FETCH", str(uid), fields))))
        if not records:
            raise MailError("This message is no longer in the folder.", code="message_not_found")
        if len(records) != 1 or records[0][1] != uid:
            raise _invalid()
        with self.cache.db:
            if self._store(meta, actual, records[0], full=True) != local:
                raise _invalid()
        return self.cache.read(local)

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
