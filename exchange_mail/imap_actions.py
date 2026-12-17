"""Mailbox-bound IMAP references and one-attempt, read-back-verified actions."""
import base64
from functools import wraps
import imaplib
import re

from sqlcipher3 import dbapi2 as sqlite3

from . import MailError, bulk, deletions
from .imap_wire import _data, _invalid, _number, _quote


REFERENCE_PATTERN = r"^imap1\.([0-9a-f]{64})\.([1-9][0-9]{0,9})\.([1-9][0-9]{0,9})$"
_KEYWORD = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")


def keywords(flags):
    """Only ordinary keywords, excluding system flags and provider-reserved $flags."""
    return sorted({flag.decode().lower() for flag in flags if flag.isascii() and _KEYWORD.fullmatch(flag.decode())})


def parse_reference(value):
    # The folder hash already binds the account and the exact wire mailbox name.
    match = re.fullmatch(REFERENCE_PATTERN, value) if isinstance(value, str) else None
    if not match or max(int(match[2]), int(match[3])) >= 2**32:
        raise MailError("Check the saved IMAP reference.", code="invalid_email_id")
    return "imap-folder:" + match[1], int(match[2]), int(match[3])


def reference(row):
    prefix = row["folder"] + ":"
    if not row["folder"].startswith("imap-folder:") or not row["remote_id"].startswith(prefix):
        raise _invalid()
    key = row["remote_id"].removeprefix("imap-folder:").replace(":", ".")
    email_id = "imap1." + key
    if parse_reference(email_id)[0] != row["folder"]:
        raise _invalid()
    return dict(local_id=row["id"], email_id=email_id)


def _verify_permissions(connection, flag):
    _, values = connection.response("PERMANENTFLAGS")
    if not values or values == [None]:
        if flag.startswith(b"\\"):
            return  # A server may omit PERMANENTFLAGS for standard flags.
    elif len(values) == 1 and isinstance(values[0], bytes) and re.fullmatch(rb"\([^()]*\)", values[0]):
        allowed = values[0][1:-1].lower().split()
        if flag.lower() in allowed or (b"\\*" in allowed and not flag.startswith(b"\\")):
            return
    raise MailError("This mailbox does not advertise support for that flag or keyword.",
                    code="unsupported_imap_operation")


def _conflict():
    return MailError("Mailbox changed. Review the selection again.", code="folder_conflict")


def _verify_move(connection, uid):
    """Only a unique COPYUID mapping plus verified absence enables a local rebind."""
    _, values = connection.response("COPYUID")
    if not values or len(values) != 1 or not isinstance(values[0], bytes):
        raise _invalid()
    parts = values[0].split()
    if len(parts) != 3 or _number(parts[1]) != uid:
        raise _invalid()
    if _data(connection.uid("FETCH", str(uid), "(UID)")) != [None]:
        raise _invalid()
    return _number(parts[0]), _number(parts[2])


def _checked(action):
    """Preserve earlier batch outcomes when a later preflight loses its connection."""
    @wraps(action)
    def call(*args, **kwargs):
        try:
            return action(*args, **kwargs)
        except (imaplib.IMAP4.error, OSError, EOFError):
            raise MailError("IMAP unavailable. Check the connection.", code="imap_unavailable") from None
    return call


class ImapActions:
    """Mixin for a single selected, authenticated IMAP connection."""

    def reference(self, local):
        return self.cache.reference(local)

    def read_with_reference(self, identifier):
        msg = self.read(identifier)
        msg.update(self.reference(msg["local_id"]))
        return msg

    def thread(self, local, *, limit=20, offset=0):
        return self.cache.thread(local, limit=limit, offset=offset)

    def require_tool(self, name):
        if name not in bulk.TOOLS and name not in deletions.TOOLS and name != "move_message":
            raise MailError("Unsupported IMAP action.", code="unsupported_imap_operation")
        if name in ("move_message", "move_messages", "delete_message", "delete_messages"):
            if not {b"MOVE", b"UIDPLUS"} <= self.capabilities():
                raise MailError("Moving mail requires IMAP MOVE and UIDPLUS.", code="unsupported_imap_operation")

    def mark_read(self, local, *, is_read, preview=False, check_cancelled=None):
        return self._flag(local, b"\\Seen", is_read, preview, check_cancelled)

    def change_property(self, local_id, *, flagged=None, category=None, add=None, preview=False,
                        check_cancelled=None):
        if type(flagged) is bool and category is None and add is None:
            return self._flag(local_id, b"\\Flagged", flagged, preview, check_cancelled)
        if flagged is None and type(add) is bool and isinstance(category, str) and _KEYWORD.fullmatch(category):
            return self._flag(local_id, category.encode(), add, preview, check_cancelled)
        raise MailError("Specify a flag state or one ordinary IMAP keyword.", code="invalid_arguments")

    @_checked
    def _flag(self, local, flag, desired, preview, check_cancelled):
        if type(desired) is not bool or type(preview) is not bool:
            raise MailError("Expected a boolean state.", code="invalid_arguments")
        # Only SELECT advertises writable flags. An EXAMINE preview makes
        # no promise that the folder will permit the write.
        msg, record = self._live_record(local, readonly=preview)
        if not preview:
            _verify_permissions(self.connection, flag)
        field = {b"\\Seen": "is_read", b"\\Flagged": "flagged"}.get(flag, "categories")
        change = (flag.lower() in record[2]) != desired
        result = dict(local_id=local, outcome="unchanged", readback_verified=True, **{field: msg[field]})
        if preview:
            return dict(result, outcome="would_update" if change else "unchanged",
                        folder_id=msg["folder_id"], subject=msg["subject"], readback_verified=False)
        if not change:
            return result
        if check_cancelled:
            check_cancelled()
        try:
            op = "+FLAGS.SILENT" if desired else "-FLAGS.SILENT"
            _data(self.connection.uid("STORE", str(record[1]), op, b"(" + flag + b")"))
            # Re-select so a transient session-only flag cannot look durable.
            after, verified = self._live_record(local)
            if (after["id"] != msg["id"] or (flag.lower() in verified[2]) != desired
                    or (field != "is_read" and after["is_read"] != msg["is_read"])):
                raise _invalid()
        except Exception:
            code = "read_state_unconfirmed" if field == "is_read" else "property_unconfirmed"
            raise MailError("Change unconfirmed. Refresh the message before taking further action.",
                            code=code) from None
        return dict(result, outcome="updated", **{field: after[field]})

    def _move_folder(self, selector):
        if not self._folders:
            self.folders()
        return self.cache.resolve_folder(selector)

    def move_destination(self, selector):
        fid = self._move_folder(selector)
        target = self._folders[fid][0]
        _ordinary_target(self, target)
        return fid, target

    def move(self, local, *, from_folder_id="", to_folder_id, preview=False, check_cancelled=None):
        return self._move(local, from_folder_id=from_folder_id, to_folder_id=to_folder_id, preview=preview,
                          check_cancelled=check_cancelled)

    @_checked
    def _move(self, local, *, from_folder_id, to_folder_id, preview=False, check_cancelled=None,
              reviewed=None):
        if type(preview) is not bool:
            raise MailError("Expected a boolean preview.", code="invalid_arguments")
        self.require_tool("move_message")
        self.folders()
        if reviewed is None:
            dest, target = self.move_destination(to_folder_id)
        else:
            # A confirmed deletion binds the exact server-designated Trash ID.
            dest = _trash(self)
            if dest != to_folder_id:
                raise _conflict()
            target = self._folders[dest][0]
        source = self._move_folder(from_folder_id) if from_folder_id else None
        msg, record = self._live_record(local, readonly=preview)
        if reviewed is not None and any(msg.get(k) != reviewed[k] for k in ("id", "subject", "from")):
            raise _conflict()
        if source and msg["folder_id"] not in (source, dest):
            raise _conflict()
        same = msg["folder_id"] == dest
        result = dict(local_id=local, folder_id=msg["folder_id"], outcome="already_there")
        if preview:
            return dict(result, subject=msg["subject"], outcome="already_there" if same else "would_move")
        if same:
            return result
        if check_cancelled:
            check_cancelled()
        uid = record[1]
        self.connection.response("COPYUID")  # discard any response from an earlier command
        try:
            _data(self.connection.uid("MOVE", str(uid), _quote(target)))
            expected, new_uid = _verify_move(self.connection, uid)
            meta, epoch, _ = self._select(dest)
            if epoch != expected:
                raise _invalid()
            after = self._fetch_one(new_uid)
            if after[3] != record[3] or after[5] != record[5]:
                raise _invalid()
            with self.cache.db:
                updated = self.cache.db.execute("""
                    UPDATE messages SET remote_id=?, details=json_remove(details, '$.attachments', '$.draft_revision')
                    WHERE account=? AND id=? AND remote_id=?
                """, (f"{dest}:{epoch}:{new_uid}", self.cache.account, local, msg["id"]))
                if updated.rowcount != 1 or self._store(meta, epoch, after) != local:
                    raise _invalid()
                saved = self.reference(local)
        except Exception:
            raise MailError("Move unconfirmed. Check both folders before taking any further action.",
                            code="move_unconfirmed") from None
        return dict(saved, folder_id=dest, outcome="moved", readback_verified=True)

    def create_folder(self, name, parent=""):
        self.folders()
        if parent:
            fid = self._move_folder(parent)
            raw, meta = self._folders[fid]
            delim = _delimiter(meta)
            prefix = raw + delim.encode()
        else:
            delimiters = {meta["delimiter"] for _, meta in self._folders.values()}
            if len(delimiters) != 1:
                raise MailError("Cannot determine a unique IMAP namespace.", code="invalid_folder")
            delim, = delimiters
            prefix = b""
        target = prefix + _encode(name, delim)
        _ordinary_target(self, target)
        _available(self, target)
        try:
            _data(self.connection.create(_quote(target)))
            self.folders()
            msg = _find(self, target)
            if not msg["selectable"]:
                raise _invalid()
        except Exception:
            raise MailError("Creation unconfirmed. Refresh folders before taking further action.",
                            code="folder_unconfirmed") from None
        return dict(outcome="created", folder_id=msg["folder_id"], path=msg["path"])

    def rename_folder(self, folder, name):
        self.folders()
        fid = self._move_folder(folder)
        raw, meta = self._folders[fid]
        delim = meta["delimiter"]
        prefix = raw.rpartition(delim.encode())[0:2] if delim else ()
        target = b"".join(prefix) + _encode(name, delim)
        _ordinary_target(self, target)
        members = _tree(self, fid)
        if raw == target:
            return dict(outcome="unchanged", folder_id=fid, path=meta["path"])
        _available(self, target)
        return _rename(self, fid, target, members)


def _delimiter(meta):
    if not meta["delimiter"]:
        raise MailError("This mailbox has no hierarchy delimiter.", code="invalid_folder")
    return meta["delimiter"]


def _encode(name, delimiter):
    if (not isinstance(name, str) or not 1 <= len(name) <= 255 or name != name.strip()
            or not name.isprintable() or name in (".", "..") or name.casefold() == "inbox"
            or any(c in name for c in ("*", "%", "/", "\\")) or (delimiter and delimiter in name)):
        raise MailError("Specify a single custom IMAP folder name.", code="invalid_folder")

    def utf7(match):
        raw = base64.b64encode(match[0].encode("utf-16-be")).rstrip(b"=").replace(b"/", b",")
        return "&" + raw.decode() + "-"

    encoded = re.sub(r"[^\x20-\x7e]+", utf7, name.replace("&", "&-")).encode("ascii")
    if delimiter and delimiter.encode() in encoded:
        raise MailError("Name conflicts with this server's hierarchy delimiter.", code="invalid_folder")
    return encoded


def _ordinary_target(client, target):
    for raw, meta in client._folders.values():
        if meta["special_use"] != "deleteditems":
            continue
        delim = meta["delimiter"]
        if raw == target or (delim and target.startswith(raw + delim.encode())):
            raise MailError("Use the confirmed deletion workflow to move mail or folders to Trash.",
                            code="confirmation_required")


def _available(client, target):
    if any(raw.lower() == target.lower() for raw, _ in client._folders.values()):
        raise MailError("A folder already exists at the destination.", code="folder_exists")


def _find(client, raw):
    for name, meta in client._folders.values():
        if name == raw:
            return meta
    raise _conflict()


def _trash(client):
    matches = [fid for fid, (_, row) in client._folders.items()
               if row["special_use"] == "deleteditems" and row["selectable"]]
    if len(matches) != 1:
        raise MailError("One server-designated Trash folder is required.", code="invalid_folder")
    return matches[0]


def _tree(client, fid):
    """Capture every selectable member's UID namespace and live count."""
    root, meta = client._folders[fid]
    prefix = root + meta["delimiter"].encode() if meta["delimiter"] else None
    members = {}
    for member, (wire, child) in client._folders.items():
        if member != fid and (not prefix or not wire.startswith(prefix)):
            continue
        if child["special_use"] or not child["selectable"]:
            raise MailError("Select a custom folder without protected children.", code="invalid_folder")
        _, epoch, count = client._select(member)
        _, next_uid = client.connection.response("UIDNEXT")
        members[member] = (wire[len(root):], epoch, count, next_uid[0] if next_uid else None)
    return members


def _rename(client, fid, target, members):
    raw = client._folders[fid][0]
    try:
        _data(client.connection.rename(_quote(raw), _quote(target)))
        client.folders()
        if set(client._folders).intersection(members):
            raise _invalid()
        dest = _find(client, target)
        verified = _tree(client, dest["folder_id"])
        if set(verified.values()) != set(members.values()):
            raise _invalid()
        # A renamed mailbox can keep UIDs only if UIDVALIDITY still agrees.
        # Refresh attachment IDs and draft revisions on the next live read.
        with client.cache.db:
            for old, (suffix, epoch, _, _) in members.items():
                new = _find(client, target + suffix)
                _rebind_folder(client.cache, old, new, epoch)
    except Exception:
        raise MailError("Folder rename unconfirmed. Refresh folders before taking further action.",
                        code="folder_unconfirmed") from None
    return dict(outcome="renamed", folder_id=dest["folder_id"], path=dest["path"], readback_verified=True)


def _rebind_folder(cache, old, new, epoch):
    """Keep cached text and local IDs. Part IDs and revision digests include the old wire key."""
    params = dict(account=cache.account, old=old, prefix=f"{old}:{epoch}:%", new=new["folder_id"],
                  role=new["folder"], path=new["path"])
    cache.db.execute("""
        DELETE FROM files WHERE message IN (
            SELECT id FROM messages WHERE account=:account AND folder=:old AND remote_id LIKE :prefix
        )
    """, params)
    cache.db.execute("""
        UPDATE messages SET folder=:new, remote_id=replace(remote_id, :old, :new),
            summary=json_set(summary, '$.folder_id', :new, '$.folder', :role, '$.folder_path', :path,
                '$.id', replace(remote_id,:old,:new), '$.change_key', replace(remote_id,:old,:new)),
            details=json_set(json_remove(details, '$.attachments', '$.draft_revision'),
                '$.folder_id', :new, '$.folder', :role, '$.folder_path', :path,
                '$.id', replace(remote_id,:old,:new), '$.change_key', replace(remote_id,:old,:new))
        WHERE account=:account AND folder=:old AND remote_id LIKE :prefix
    """, params)


def _plan(client, selector, messages, trash):
    raw, meta = client._folders[trash]
    if messages:
        msg, _ = client._live_record(selector)
        fid = msg["folder_id"]
        source, folder = client._folders[fid]
        if meta["delimiter"] and source.startswith(raw + meta["delimiter"].encode()):
            raise MailError("Message is already inside a deleted folder.", code="invalid_folder")
        row = dict(local_id=selector, from_folder_id=fid, subject=msg["subject"],
                   sender=msg.get("from"), previous_path=folder["path"], destination=meta["path"],
                   outcome="already_there" if fid == trash else "would_move")
        return row, {k: msg.get(k) for k in ("id", "subject", "from")}
    fid = client._move_folder(selector)
    source, folder = client._folders[fid]
    delim = _delimiter(meta).encode()
    if source.startswith(raw + delim) or folder["delimiter"] != meta["delimiter"]:
        raise MailError("Select a custom folder outside Trash in the same namespace.", code="invalid_folder")
    target = raw + delim + source.rsplit(delim, 1)[-1]
    _available(client, target)
    tree = _tree(client, fid)
    count = sum(item[2] for item in tree.values())
    row = dict(folder_id=fid, previous_path=folder["path"], path=folder["path"],
               destination=meta["path"] + "/" + folder["display_name"],
               total_count=count, subfolders=len(tree) - 1, requires_include_contents=bool(count or len(tree) > 1),
               outcome="would_move")
    return row, (target, tree)


def run(client, name, *, preview=True, include_contents=False, confirm=None, check_cancelled=None,
        local_ids=None, local_id=None, folders=None, folder=None):
    """Preview and confirm all targets together. Never issue DELETE or EXPUNGE."""
    client.require_tool(name)
    if name not in deletions.TOOLS or type(preview) is not bool or type(include_contents) is not bool:
        raise MailError("Invalid deletion request.", code="invalid_arguments")
    messages = name in ("delete_message", "delete_messages")
    single = name in ("delete_message", "delete_folder")
    ids = dict(delete_message=[local_id], delete_messages=local_ids, delete_folder=[folder],
               delete_folders=folders)[name]
    if messages:
        bulk.validate_ids(ids)
    elif (not isinstance(ids, list) or not 1 <= len(ids) <= bulk.LIMIT
          or not all(isinstance(i, str) and i for i in ids)):
        raise MailError("Specify 1–25 custom folders.", code="invalid_arguments")
    if not preview and confirm is None:
        raise MailError("Confirmation required before moving to Trash.", code="confirmation_required")
    client.folders()
    trash = _trash(client)
    plans = []
    selected, destinations = set(), set()
    for selector in ids:
        if check_cancelled:
            check_cancelled()
        row, identity = _plan(client, selector, messages, trash)
        if not messages:
            target, tree = identity
            if selected.intersection(tree):
                raise MailError("Omit duplicate or overlapping folders.", code="overlapping_folders")
            if target.lower() in destinations:
                raise MailError("Duplicate destination in Trash.", code="folder_exists")
            selected.update(tree)
            destinations.add(target.lower())
        plans.append((row, identity))
    rows = [row for row, _ in plans]
    review = deletions._summary(name, rows, True, rows)
    if preview or all(r["outcome"] == "already_there" for r in rows):
        return rows[0] if single else dict(review, preview=preview)
    if review["requires_include_contents"] and not include_contents:
        raise MailError("Preview the folder and opt in with include_contents.", code="folder_not_empty")
    if check_cancelled:
        check_cancelled()
    if confirm is not None and confirm(review) is not True:
        raise MailError("Deletion cancelled. Nothing moved.", code="delete_cancelled")

    results = []
    stopped = False
    for row, identity in plans:
        key = "local_id" if messages else "folder_id"
        item = {key: row[key], "previous_path": row["previous_path"]}
        if stopped:
            results.append(dict(item, outcome="skipped"))
            continue
        if row["outcome"] == "already_there":
            results.append(row)
            continue
        if check_cancelled:
            check_cancelled()
        try:
            if messages:
                client._move(row[key], from_folder_id=row["from_folder_id"], to_folder_id=trash,
                             reviewed=identity, check_cancelled=check_cancelled)
                updated = dict(item, folder_id=trash, readback_verified=True)
            else:
                client.folders()
                if _trash(client) != trash or _plan(client, row[key], False, trash) != (row, identity):
                    raise _conflict()
                if check_cancelled:
                    check_cancelled()
                updated = dict(row, **_rename(client, row[key], *identity))
            result = dict(updated, outcome="moved_to_deleted_items", destination=row["destination"])
        except (MailError, sqlite3.Error, imaplib.IMAP4.error, OSError, EOFError) as exc:
            if single:
                raise
            error = exc if isinstance(exc, MailError) else MailError("Mailbox unavailable.", code="imap_unavailable")
            uncertain = error.code in ("move_unconfirmed", "folder_unconfirmed")
            result = dict(item, outcome="unconfirmed" if uncertain else "failed", **error.as_dict())
            stopped = True
        results.append(result)
    return results[0] if single else deletions._summary(name, rows, False, results)
