"""SQLite mailbox, partitioned by signed-in account and snapshot."""
import base64
import json
from hashlib import sha256
from sqlcipher3 import dbapi2 as sqlite3
from contextlib import closing, contextmanager

from . import MailError, hx_search, local_search, outlook_query
from .state import STATE
from .storage import database

HX_SNAPSHOT = "hx-snapshot"
HX_ACCOUNT_PREFIX = "hx-account:"


def hx_account(account):
    if not isinstance(account, str) or not account.strip():
        raise MailError("Missing Hx account.", code="invalid_account")
    return HX_ACCOUNT_PREFIX + sha256(account.encode()).hexdigest()


def connect(directory=STATE):
    directory.mkdir(mode=0o700, exist_ok=True, parents=True)
    directory.chmod(0o700)
    path = directory / "mail.sqlite3"
    db = database(path)
    db.row_factory = sqlite3.Row
    db.create_function("casefold", 1, lambda value: str(value or "").casefold().replace("\0", "\ufffd"),
                       deterministic=True)
    db.executescript("""
        PRAGMA foreign_keys = ON;
        CREATE TABLE IF NOT EXISTS sync_windows (
            account TEXT NOT NULL, scope TEXT NOT NULL, versions TEXT NOT NULL,
            checked_at REAL NOT NULL, PRIMARY KEY(account,scope)
        );
        CREATE TABLE IF NOT EXISTS sync_backfill (
            account TEXT NOT NULL, scope TEXT NOT NULL, anchor TEXT NOT NULL, days INTEGER NOT NULL,
            since TEXT NOT NULL, until_day TEXT NOT NULL, PRIMARY KEY(account,scope,anchor,days)
        );
        CREATE TABLE IF NOT EXISTS sync_changes (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, scope TEXT NOT NULL,
            observed REAL NOT NULL, kind TEXT NOT NULL, local_id INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS by_sync_cursor ON sync_changes(account,seq);
        CREATE TABLE IF NOT EXISTS sync_change_details (
            seq INTEGER PRIMARY KEY REFERENCES sync_changes(seq) ON DELETE CASCADE,
            previous_read INTEGER, current_read INTEGER, destination TEXT
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT NOT NULL, remote_id TEXT NOT NULL, folder TEXT,
            date TEXT, summary TEXT NOT NULL, details TEXT,
            UNIQUE (account, remote_id)
        );
        CREATE INDEX IF NOT EXISTS by_folder ON messages(account, folder, date DESC);
        CREATE INDEX IF NOT EXISTS by_account_date ON messages(account, date DESC, id DESC);
        CREATE INDEX IF NOT EXISTS by_parent ON messages(account, json_extract(summary,'$.folder_id'), date DESC);
        CREATE INDEX IF NOT EXISTS by_sent_conversation
            ON messages(account, json_extract(summary,'$.conversation_id')) WHERE folder='sentitems';
        CREATE TABLE IF NOT EXISTS recent_windows (
            account TEXT NOT NULL, scope TEXT NOT NULL, ids TEXT NOT NULL, checked REAL NOT NULL,
            PRIMARY KEY(account,scope)
        );
        CREATE TABLE IF NOT EXISTS recent_window_sizes (
            account TEXT NOT NULL, scope TEXT NOT NULL, requested INTEGER NOT NULL,
            PRIMARY KEY(account,scope),
            FOREIGN KEY(account,scope) REFERENCES recent_windows(account,scope) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS recent_details (
            message INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
            checked REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS files (
            message INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            attachment TEXT, content BLOB NOT NULL,
            PRIMARY KEY (message, attachment)
        );
        CREATE TABLE IF NOT EXISTS hx_transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_key TEXT UNIQUE NOT NULL, content BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hx_folders (
            account TEXT NOT NULL, folder_id TEXT NOT NULL, metadata TEXT NOT NULL,
            PRIMARY KEY(account, folder_id)
        );
        CREATE TABLE IF NOT EXISTS hx_search_pages (
            account TEXT NOT NULL, digest TEXT NOT NULL, start INTEGER NOT NULL,
            next_start INTEGER, search_id TEXT NOT NULL, logical_id TEXT NOT NULL,
            fetched REAL NOT NULL, ids TEXT NOT NULL,
            PRIMARY KEY(account, digest, start)
        );
        CREATE TABLE IF NOT EXISTS hx_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, scope TEXT NOT NULL,
            since TEXT NOT NULL, until_day TEXT NOT NULL, snapshot_end TEXT NOT NULL,
            ranges TEXT NOT NULL, pages INTEGER NOT NULL DEFAULT 0,
            skipped_hits INTEGER NOT NULL DEFAULT 0,
            UNIQUE(account,scope,since,until_day)
        );
        CREATE TABLE IF NOT EXISTS hx_query_results (
            account TEXT NOT NULL, digest TEXT NOT NULL, fetched REAL NOT NULL, ids TEXT NOT NULL,
            PRIMARY KEY(account,digest)
        );
        CREATE TABLE IF NOT EXISTS hx_history_items (
            job INTEGER REFERENCES hx_history(id) ON DELETE CASCADE,
            message INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            state TEXT NOT NULL DEFAULT 'pending',
            PRIMARY KEY(job,message)
        );
        CREATE INDEX IF NOT EXISTS history_queue ON hx_history_items(job,state,message);
        CREATE INDEX IF NOT EXISTS history_message ON hx_history_items(message);
        CREATE TRIGGER IF NOT EXISTS history_invalidated AFTER UPDATE OF details ON messages
            WHEN old.details IS NOT new.details AND json_type(new.details,'$.body') IS NULL
            BEGIN
                UPDATE hx_history_items SET state='pending' WHERE message=new.id AND state='saved';
            END;
        CREATE TABLE IF NOT EXISTS hx_draft_requests (
            account TEXT NOT NULL, request_hash TEXT NOT NULL, content_hash TEXT NOT NULL,
            local_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
            PRIMARY KEY (account, request_hash)
        );
        CREATE TABLE IF NOT EXISTS hx_submissions (
            account TEXT NOT NULL, message_key TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(account, message_key)
        );
    """)
    local_search.install(db)
    return db


@contextmanager
def open_hx_snapshot(directory=STATE):
    """Open a short-lived Hx cache session for a CLI command or MCP tool call."""
    with closing(connect(directory)) as db:
        yield Mailbox(db, HX_SNAPSHOT)


class Mailbox:
    def __init__(self, db, account):
        self.db = db
        self.account = account

    def status(self):
        messages, bodies = self.db.execute("""
            SELECT count(*), sum(length(json_extract(details, '$.body'))>0)
            FROM messages WHERE account=?
        """, (self.account,)).fetchone()
        status = {"exchange_checked": False, "messages": messages, "bodies": bodies or 0}
        if self.account == HX_SNAPSHOT:
            status["files"] = self.db.execute("SELECT count(*) FROM hx_transfers").fetchone()[0]
            status["folders"] = dict(self.db.execute(
                "SELECT folder, count(*) FROM messages WHERE account=? GROUP BY folder", (HX_SNAPSHOT,)))
        else:
            status["files"] = self.db.execute("""
                SELECT count(*) FROM files JOIN messages ON messages.id=files.message WHERE account=?
            """, (self.account,)).fetchone()[0]
        return status

    def _store(self, folder, msg, full=False, *, reuse_body=False, search_hit=False):
        summary = {k: v for k, v in msg.items()
                   if k not in ("body", "attachments", "links", "links_truncated", "draft_revision")}
        date = msg.get("received") or msg.get("created", "")
        old = self.db.execute("SELECT * FROM messages WHERE account=? AND remote_id=?",
                              (self.account, msg["id"])).fetchone()
        if old:
            previous = json.loads(old["summary"])
            unchanged = msg.get("change_key") and msg["change_key"] == previous.get("change_key")
            if self.account.startswith(HX_ACCOUNT_PREFIX):
                if (reuse_body and unchanged and "is_flagged" not in msg
                        and msg.get("folder_id") and msg["folder_id"] == previous.get("folder_id")
                        and type(previous.get("is_flagged")) is bool):
                    summary["is_flagged"] = previous["is_flagged"]
                    msg = dict(msg, is_flagged=previous["is_flagged"])
                # A search snippet can omit even a nonempty category list.
                # Reuse labels only with matching message version and parent.
                if (reuse_body and unchanged and msg.get("categories") is None
                        and msg.get("folder_id") and msg["folder_id"] == previous.get("folder_id")
                        and isinstance(previous.get("categories"), list)):
                    summary["categories"] = previous["categories"]
                    msg = dict(msg, categories=previous["categories"])
                # Search returns a query-dependent snippet and often omits
                # thread indices. Keep canonical fields for the same version.
                if (search_hit and reuse_body and unchanged and msg.get("folder_id")
                        and folder != "drafts" and not previous.get("is_draft")
                        and all(msg.get(k) == previous.get(k) for k in
                                ("subject", "folder_id", "has_attachments", "conversation_id"))):
                    stable = {k: previous[k] for k in ("preview", "received") if k in previous}
                    if msg.get("conversation_id") and "conversation_index_hash" not in msg:
                        for field in ("conversation_index_hash", "parent_index_hash", "thread_id"):
                            if field in previous and field not in msg:
                                stable[field] = previous[field]
                    msg = dict(msg, **stable)
                    summary.update(stable)
                    date = msg.get("received", date)
                # A fresh summary can reuse text only. Never fill a detail
                # readback, recipient list or attachment reference from old data.
                if (reuse_body and unchanged and old["details"] and "body" not in msg
                        and msg.get("folder_id") and all(msg.get(k) == previous.get(k)
                        for k in ("subject", "preview", "folder_id", "has_attachments"))):
                    prior = json.loads(old["details"])
                    if "body" in prior and not prior.get("truncated") and not prior.get("partial"):
                        msg = dict(msg, body=prior["body"])
                        for field in ("links", "links_truncated"):
                            if field in prior:
                                msg[field] = prior[field]
                # A summary omits attachment metadata. Keep bytes inaccessible
                # until a full record names the same message and file again.
                if "attachments" in msg:
                    self.db.execute("""
                        DELETE FROM files WHERE message=? AND attachment NOT IN (
                            SELECT json_extract(value,'$.id') FROM json_each(?)
                        )
                    """, (old["id"], json.dumps(msg["attachments"])))
            elif not unchanged:
                self.db.execute("DELETE FROM files WHERE message=?", (old["id"],))
            details = json.dumps(msg) if full else old["details"] if unchanged else None
            self.db.execute("UPDATE messages SET folder=?, date=?, summary=?, details=? WHERE id=?",
                            (folder, date, json.dumps(summary), details, old["id"]))
            return old["id"]
        return self.db.execute(
            "INSERT INTO messages(account,remote_id,folder,date,summary,details) VALUES(?,?,?,?,?,?)",
            (self.account, msg["id"], folder, date, json.dumps(summary),
             json.dumps(msg) if full else None)).lastrowid

    def import_snapshot(self, source, *, merge=False, include_unlinked=False):
        if self.account != HX_SNAPSHOT:
            raise MailError("Capture imports require a separate Hx snapshot.")
        if not source.items and not merge:
            raise MailError("No Hx messages. Use --merge to import file transfers separately.")
        counts = dict(messages=0, bodies=0, inbox=0, attachments=0, files=0,
                      unlinked=0, incomplete=0)
        transfers = source.transfers
        with self.db:
            if not merge:
                self.db.execute("UPDATE messages SET folder=NULL WHERE account=?", (HX_SNAPSHOT,))
                self.db.execute("DELETE FROM hx_transfers")
                self.db.execute("DELETE FROM hx_folders WHERE account=?", (self.account,))
            for folder in source.folder_updates.values():
                self._store_folder(folder)
            if source.folder_updates:
                counts["folders"] = len(source.folder_updates)
            for folder, msg in source.rows():
                self._store(folder, msg, full=True)
                counts["messages"] += 1
                counts["inbox"] += folder == "inbox"
                counts["bodies"] += bool(msg.get("body"))
                counts["attachments"] += len(msg.get("attachments", []))
            if not merge:
                self.db.execute("DELETE FROM messages WHERE account=? AND folder IS NULL", (HX_SNAPSHOT,))
            # Transfers can arrive before their messages or in a separate capture.
            references = {row[0] for row in self.db.execute("""
                SELECT json_extract(a.value, '$.id')
                FROM messages m, json_each(m.details, '$.attachments') a WHERE m.account=?
            """, (HX_SNAPSHOT,))}
            complete = dict(transfers.complete())
            counts["incomplete"] = len(set(transfers.ranges) | transfers.invalid) - len(complete)
            for key in complete:
                linked = key in references
                if not linked:
                    counts["unlinked"] += 1
                    if not include_unlinked:
                        continue
                data = transfers.read(key)
                old = self.db.execute("SELECT content FROM hx_transfers WHERE file_key=?", (key,)).fetchone()
                if old and old["content"] != data:
                    raise MailError("Conflicting data for a cached Hx attachment. Import rolled back.")
                if not old:
                    self.db.execute("INSERT INTO hx_transfers(file_key,content) VALUES(?,?)", (key, data))
                counts["files"] += 1
            if not counts["messages"] and not counts["files"] and not source.folder_updates:
                raise MailError("No complete, matching Hx attachments to import.")
        return counts

    def list_transfers(self, limit, offset=0):
        if self.account != HX_SNAPSHOT:
            raise MailError("Transfer listing requires an Hx snapshot.")
        if not 1 <= limit <= 1000 or offset < 0:
            raise MailError("Use a limit of 1–1000 and a nonnegative offset.", code="invalid_page")
        rows = self.db.execute("""
            SELECT t.id, length(t.content) AS size, m.id AS message, json_extract(a.value,'$.name') AS name
            FROM hx_transfers t LEFT JOIN (
                messages m JOIN json_each(m.details, '$.attachments') a
            ) ON m.account=? AND json_extract(a.value,'$.id')=t.file_key
            ORDER BY t.id LIMIT ? OFFSET ?
        """, (HX_SNAPSHOT, limit, offset))
        return [dict(r) for r in rows]

    def transfer(self, number):
        if self.account != HX_SNAPSHOT:
            raise MailError("Transfer download requires an Hx snapshot.")
        row = self.db.execute("SELECT content FROM hx_transfers WHERE id=?", (number,)).fetchone()
        if not row:
            raise MailError("Unknown Hx transfer.", code="transfer_not_found")
        return row["content"]

    def _row(self, local):
        row = self.db.execute("SELECT * FROM messages WHERE account=? AND id=?",
                              (self.account, local)).fetchone()
        if not row:
            raise MailError(f"Unknown message #{local} in this mailbox. List the inbox first.",
                            code="message_not_found")
        return row

    def _store_folder(self, folder):
        self.db.execute("INSERT OR REPLACE INTO hx_folders VALUES(?,?,?)",
                        (self.account, folder["folder_id"], json.dumps(folder)))

    def folders(self):
        """Group observed Hx parents. A missing ID means only the class is known."""
        if self.account != HX_SNAPSHOT and not self.account.startswith(HX_ACCOUNT_PREFIX):
            raise MailError("Folder inventory requires Hx.", code="invalid_mode")
        rows = self.db.execute("""
            SELECT folder, json_extract(summary, '$.folder_id') AS folder_id,
                   count(*) AS messages
            FROM messages WHERE account=?
            GROUP BY folder, folder_id ORDER BY folder, folder_id
        """, (self.account,))
        seen = {row["folder_id"]: json.loads(row["metadata"]) for row in self.db.execute(
            "SELECT * FROM hx_folders WHERE account=?", (self.account,))}
        result = []
        by_id = {}
        for row in rows:
            fid = row["folder_id"]
            if fid and fid in by_id:
                # Search and sync can disagree on the class of the same parent.
                by_id[fid]["messages"] += row["messages"]
                if by_id[fid]["folder"] == "unknown":
                    by_id[fid]["folder"] = row["folder"]
                continue
            info = seen.pop(fid, {})
            entry = {**dict(row), **info}
            if entry["folder"] == "unknown":
                entry["folder"] = row["folder"]
            result.append(entry)
            if fid:
                by_id[fid] = entry
        result.extend(dict(meta, messages=0) for meta in seen.values())
        return self._paths(result)

    def folder_paths(self):
        """Use the account's folder directory without grouping the entire message table."""
        rows = self.db.execute("SELECT metadata FROM hx_folders WHERE account=?", (self.account,))
        return {f["folder_id"]: f["path"] for f in self._paths([json.loads(r[0]) for r in rows]) if f.get("path")}

    @staticmethod
    def _paths(result):
        # Show a usable hierarchy even when parents and messages arrive in
        # separate windows. Missing parents are possible in a partial sync.
        index = {f["folder_id"]: f for f in result if f.get("folder_id")}
        for folder in result:
            parts, seen, node = [], set(), folder
            while node and node["folder_id"] not in seen and len(parts) < 64:
                seen.add(node["folder_id"])
                name = node.get("display_name") or {
                    "inbox": "Inbox", "drafts": "Drafts", "sentitems": "Sent Items", "archive": "Archive"
                }.get(node.get("folder"))
                if not name:
                    break
                parts.append(name)
                node = index.get(node.get("parent_folder_id"))
            if parts:
                folder["path"] = "/".join(reversed(parts))
        return sorted(result, key=lambda f: (f.get("path", "").casefold(), f["folder_id"] or ""))

    def resolve_folder(self, folder):
        """Resolve an observed Hx display name or path without guessing duplicate names."""
        if not isinstance(folder, str) or not folder.strip():
            raise MailError("Specify a folder from list_folders.", code="invalid_folder")
        name = folder.strip().casefold()
        if name in ("inbox", "drafts", "sentitems", "all", "unknown"):
            return name
        if name == "sent items":
            return "sentitems"
        if name.startswith("hx-folder:") and (self.db.execute(
                "SELECT 1 FROM hx_folders WHERE account=? AND folder_id=?", (self.account, name)).fetchone()
                or self.db.execute("SELECT 1 FROM messages WHERE account=? AND json_extract(summary,'$.folder_id')=?",
                                   (self.account, name)).fetchone()):
            return name
        matches = {f["folder_id"] for f in self.folders() if f.get("folder_id")
                   and name in (f["folder_id"], f.get("path", "").casefold(),
                                f.get("display_name", "").casefold())}
        if len(matches) > 1:
            raise MailError("Several folders match. Use an exact folder ID.", code="ambiguous_folder")
        if not matches:
            raise MailError("Folder not discovered. List folders to see the available names and IDs.",
                            code="folder_not_discovered")
        return matches.pop()

    def search(self, query="", *, folder="all", sender=None, has_attachments=False,
               limit=20, offset=0, conversation_id=None, unread_only=False, local_ids=None, exclude_ids=None,
               outlook=False, subject="", received_after="", received_before="", time_zone="local",
               flagged_only=False):
        """Literal, case-insensitive cache search. Returns only summaries."""
        if not 1 <= limit <= 1000 or offset < 0:
            raise MailError("Use a limit of 1–1000 and a nonnegative offset.", code="invalid_page")
        if self.account == HX_SNAPSHOT or self.account.startswith(HX_ACCOUNT_PREFIX):
            folder = self.resolve_folder(folder)
        sql = """SELECT id,summary,length(json_extract(details,'$.body')) AS body_length
                 FROM messages WHERE account=?"""
        args = [self.account]
        if flagged_only:
            # IMAP profiles already persist the protocol flag under 'flagged'.
            key = "$.flagged" if self.account.startswith("imap-account:") else "$.is_flagged"
            sql += " AND json_type(summary,?)='true'"
            args.append(key)
        low, high = hx_search.bounds(received_after, received_before, time_zone)
        for op, boundary in ((">=", low), ("<", high)):
            if boundary:
                sql += f" AND date != '' AND substr(date,1,19) {op} ?"
                args.append(boundary)
        if outlook and any((query, sender, subject, unread_only, has_attachments)):
            expr = hx_search.expression(query, sender=sender or "", subject=subject, unread_only=unread_only,
                                        has_attachments=has_attachments)
            predicate, values = outlook_query.Parser(expr, local_search.available(self.db), time_zone).parse()
            sql += " AND " + predicate
            args.extend(values)
            query = sender = ""
            has_attachments = unread_only = False
        match = local_search.candidates(query, sender)
        if match and local_search.available(self.db):
            sql += " AND id IN (SELECT rowid FROM mail_trigrams WHERE mail_trigrams MATCH ?)"
            args.append(match)
        if exclude_ids:
            sql += " AND id NOT IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(exclude_ids))
        if local_ids is not None:
            sql += " AND id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(list(local_ids)))
        if conversation_id is not None:
            sql += " AND json_extract(summary,'$.conversation_id')=?"
            args.append(conversation_id)
        if folder.startswith("hx-folder:") and (
                self.account == HX_SNAPSHOT or self.account.startswith(HX_ACCOUNT_PREFIX)):
            sql += " AND json_extract(summary, '$.folder_id')=?"
            args.append(folder)
        elif folder != "all":
            sql += " AND folder=?"
            args.append(folder)
        if has_attachments:
            sql += " AND json_extract(summary,'$.has_attachments')=1"
        if unread_only:
            sql += " AND json_type(summary,'$.is_read')='false'"
        if sender:
            sql += """ AND (instr(casefold(json_extract(summary,'$.from')),?)>0
                         OR instr(casefold(json_extract(summary,'$.from_name')),?)>0)"""
            args.extend([sender.casefold()] * 2)
        if query:
            sql += """ AND (instr(casefold(json_extract(summary,'$.subject')),?)>0
                         OR instr(casefold(json_extract(summary,'$.preview')),?)>0
                         OR instr(casefold(json_extract(details,'$.body')),?)>0
                         OR EXISTS (SELECT 1 FROM json_each(messages.details,'$.attachments') f
                                    WHERE instr(casefold(json_extract(f.value,'$.name')),?)>0))"""
            args.extend([query.casefold()] * 4)
        rows = self.db.execute(sql + " ORDER BY date DESC, id DESC LIMIT ? OFFSET ?",
                               (*args, limit, offset))
        return [dict(json.loads(r["summary"]), local_id=r["id"],
                     body_cached=bool(r["body_length"])) for r in rows]

    def thread(self, local, *, limit=20, offset=0):
        row = self._row(local)
        key = json.loads(row["summary"]).get("conversation_id")
        if not key:
            raise MailError("This message has no observed conversation ID.", code="thread_unavailable")
        return self.search(conversation_id=key, limit=limit, offset=offset)

    def list_messages(self, folder, limit, offset=0):
        return self.search(folder=folder, limit=limit, offset=offset)

    def read(self, local):
        row = self._row(local)
        msg = json.loads(row["details"] or row["summary"])
        if self.account == HX_SNAPSHOT or self.account.startswith(HX_ACCOUNT_PREFIX):
            for attachment in msg.get("attachments", []):
                if self.account == HX_SNAPSHOT:
                    cached = self.db.execute("SELECT length(content) FROM hx_transfers WHERE file_key=?",
                                             (attachment["id"],)).fetchone()
                else:
                    cached = self.db.execute(
                        "SELECT length(content) FROM files WHERE message=? AND attachment=?",
                        (local, attachment["id"])).fetchone()
                attachment.setdefault("reported_size", attachment.get("size"))
                attachment["cached"] = cached is not None
                attachment["size"] = cached[0] if cached else None
        return dict(msg, local_id=local)

    def _save_file(self, local, key, data):
        self.db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (local, key, data))

    def attachments(self, local):
        """Return JSON metadata only. Pass a returned id to download(local, id)."""
        return [dict(info, index=i) for i, info in
                enumerate(self.read(local).get("attachments", []), 1)]

    def read_attachment(self, local, attachment_id, *, offset=0, limit=32768):
        """Return one bounded, JSON-ready page for an Hx attachment, without writing files."""
        if self.account != HX_SNAPSHOT and not self.account.startswith(HX_ACCOUNT_PREFIX):
            raise MailError("Attachment paging requires Hx.", code="offline_required")
        if (type(offset) is not int or type(limit) is not int
                or not 0 <= offset < 2**63-1 or not 1 <= limit <= 65536):
            raise MailError("Use a nonnegative byte offset and a limit of 1–65536.", code="invalid_page")
        meta = self._attachment(local, attachment_id)
        if self.account == HX_SNAPSHOT:
            row = self.db.execute("""
                SELECT length(content) AS size, substr(content, ?, ?) AS part
                FROM hx_transfers WHERE file_key=?
            """, (offset + 1, limit, attachment_id)).fetchone()
        else:
            row = self.db.execute("""
                SELECT length(content) AS size, substr(content, ?, ?) AS part
                FROM files WHERE message=? AND attachment=?
            """, (offset + 1, limit, local, attachment_id)).fetchone()
        if row is None:
            raise MailError("The attachment is not cached.", code="attachment_not_cached")
        if offset > row["size"]:
            raise MailError("Offset exceeds the file size.", code="invalid_page")
        data = row["part"] or b""
        end = offset + len(data)
        return {"local_id": local, "attachment_id": attachment_id, "name": meta["name"],
                "size": row["size"], "offset": offset, "next_offset": end if end < row["size"] else None,
                "data_base64": base64.b64encode(data).decode("ascii")}

    def _attachment(self, local, attachment_id):
        row = self._row(local)
        for info in json.loads(row["details"] or "{}").get("attachments", []):
            if info["id"] == attachment_id:
                return info
        raise MailError("Unknown attachment on this message.", code="attachment_not_found")

    def file_chunks(self, local, attachment_id):
        """Stream a complete account-checked local file without base64 expansion."""
        # Keep one snapshot from the account check through blobopen. A sync
        # may otherwise delete a file and reuse its rowid in between.
        own = not self.db.in_transaction
        if own:
            self.db.execute("BEGIN")
        try:
            yield from self._file_chunks(local, attachment_id)
        finally:
            if own:
                self.db.rollback()

    def _file_chunks(self, local, attachment_id):
        if not hasattr(self.db, "blobopen"):  # Python 3.10
            yield self.download(local, attachment_id)
            return
        self._attachment(local, attachment_id)
        if self.account == HX_SNAPSHOT:
            table = "hx_transfers"
            row = self.db.execute("SELECT id FROM hx_transfers WHERE file_key=?", (attachment_id,)).fetchone()
        else:
            table = "files"
            row = self.db.execute("SELECT rowid FROM files WHERE message=? AND attachment=?",
                                  (local, attachment_id)).fetchone()
        if not row:
            raise MailError("Attachment is missing from the cache.", code="attachment_not_cached")
        with self.db.blobopen(table, "content", row[0], readonly=True) as data:
            while chunk := data.read(256 * 1024):
                yield chunk

    def download(self, local, attachment_id):
        self._attachment(local, attachment_id)
        if self.account == HX_SNAPSHOT:
            blob = self.db.execute("SELECT content FROM hx_transfers WHERE file_key=?",
                                   (attachment_id,)).fetchone()
            if not blob:
                raise MailError("Hx included the attachment details but no matching complete file.",
                                code="attachment_not_cached")
            return blob["content"]
        blob = self.db.execute("SELECT content FROM files WHERE message=? AND attachment=?",
                               (local, attachment_id)).fetchone()
        if not blob:
            raise MailError("The file was not cached.", code="attachment_not_cached")
        return blob["content"]
