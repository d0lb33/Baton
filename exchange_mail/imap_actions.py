"""Mailbox-bound IMAP references and one-attempt, read-back-verified actions."""
import base64
from functools import wraps
import imaplib
import json
import re

from sqlcipher3 import dbapi2 as sqlite3

from . import MailError, bulk, deletions, gmail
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


# Gmail exposes labels as mailboxes with distinct UID spaces. Never remove a
# message to archive it, or treat a system label as an ordinary user category.
_GMAIL_RESERVED = {"[gmail]", "[googlemail]", "inbox", "draft", "drafts", "sent", "sent mail",
                   "important", "starred", "trash", "all mail", "spam", "unread", "chats"}


def _gmail_custom(name):
    if (not isinstance(name, str) or not name or len(name) > 1024 or not name.isprintable()
            or "\\" in name or name.split("/", 1)[0].casefold() in _GMAIL_RESERVED
            or any(part in ("", ".", "..") for part in name.split("/"))):
        raise MailError("Choose a Gmail user label outside system mailboxes.", code="invalid_folder")


def _gmail_source(client, msg, record):
    role = client._folders[msg["folder_id"]][1]["special_use"]
    if (msg.get("is_draft") or role == "drafts" or b"\\deleted" in record[2]
            or not msg.get("gmail_message_id") or not isinstance(msg.get("gmail_labels"), list)
            or any(name.casefold() in (r"\draft", r"\drafts") for name in msg["gmail_labels"])):
        raise MailError("Select a complete, non-draft Gmail message.", code="invalid_message")
    if not role:
        _gmail_custom(msg["folder_path"])
    return role


def _gmail_role(client, role):
    found = [fid for fid, (_, meta) in client._folders.items()
             if meta["special_use"] == role and meta["selectable"]]
    if len(found) != 1:
        raise MailError("A unique Gmail system mailbox is required.", code="invalid_folder")
    return found[0]


def _gmail_labels(client, msg):
    """Include the selected mailbox when Gmail omits its label from a FETCH."""
    role = client._folders[msg["folder_id"]][1]["special_use"]
    labels = set(msg["categories"])
    if not role:
        labels.add(msg["folder_path"])
    if role == "inbox" or any(name.casefold() == r"\inbox" for name in msg["gmail_labels"]):
        labels.add(r"\Inbox")
    return labels


def _gmail_cache(client, source, saved, removed):
    """Refresh cached aliases, retiring only label memberships verified absent by message ID."""
    mid, dest = saved["gmail_message_id"], saved["folder_id"]
    box = client.cache
    lost = {removed} if removed else set()
    if client._folders[dest][1]["special_use"] == "deleteditems":
        # Gmail can hide the message in *all* other views when trashed.
        rows = box.db.execute("""SELECT folder FROM messages WHERE account=? AND folder!=?
            AND json_extract(summary,'$.gmail_message_id')=?""", (box.account, dest, mid))
        lost.update(f for (f,) in rows if f in client._folders and client._folders[f][1]["selectable"])
    for fid in lost:
        client._select(fid)
        if client._search_uids(["X-GM-MSGID", mid]):
            raise _invalid()
    active = _gmail_labels(client, saved)
    state = json.dumps(dict(categories=sorted(active - {r"\Inbox"}),
                            gmail_labels=sorted(set(saved["gmail_labels"]) | active),
                            is_read=saved["is_read"], flagged=saved["flagged"]))
    with box.db as db:
        if "body" in source and "body" not in saved:
            # A Gmail message ID identifies immutable content across views. File
            # references include the UID, so only reuse the text and preview.
            db.execute("""UPDATE messages SET summary=json_set(summary, '$.preview', ?),
                details=json_set(summary, '$.preview', ?, '$.body', ?)
                WHERE account=? AND id=? AND details IS NULL""",
                       (source.get("preview", ""), source.get("preview", ""), source["body"],
                        box.account, saved["local_id"]))
        for fid in lost:
            db.execute("""DELETE FROM messages WHERE account=? AND folder=?
                AND json_extract(summary,'$.gmail_message_id')=?""", (box.account, fid, mid))
        db.execute("""UPDATE messages SET summary=json_patch(summary, ?), details=json_patch(details, ?)
            WHERE account=? AND json_extract(summary,'$.gmail_message_id')=?""", (state, state, box.account, mid))


def _gmail_apply(client, msg, record, dest, command, expected, removed, *, label=False):
    """One UID mutation. Verify the same Gmail message in the new view before retiring old rows."""
    mid = msg["gmail_message_id"]
    try:
        _data(client.connection.uid(command[0], str(record[1]), *command[1:]))
        saved, after = client.gmail_record(dest, mid)
        _gmail_source(client, saved, after)
        if (saved["gmail_message_id"] != mid or saved["folder_id"] != dest
                or saved["is_read"] != msg["is_read"] or saved["flagged"] != msg["flagged"]
                or (expected is not None and _gmail_labels(client, saved) != expected)):
            raise _invalid()
        _gmail_cache(client, msg, saved, removed)
    except Exception:
        raise MailError("Gmail change unconfirmed. Check the message and labels before continuing.",
                        code="property_unconfirmed" if label else "move_unconfirmed") from None
    result = dict(local_id=saved["local_id"], folder_id=dest, email_id=saved["email_id"],
                  readback_verified=True, outcome="updated" if label else "moved")
    if saved["local_id"] != msg["local_id"]:
        result["previous_local_id"] = msg["local_id"]
    if label:
        result["categories"] = sorted(expected - {r"\Inbox"})
    return result


def _gmail_store(name, add):
    wire = b"\\Inbox" if name == b"\\Inbox" else _quote(name)
    return ("STORE", "+X-GM-LABELS" if add else "-X-GM-LABELS", b"(" + wire + b")")


@_checked
def _gmail_label(client, local, category, add, preview, check_cancelled):
    if type(preview) is not bool:
        raise MailError("Expected a boolean preview.", code="invalid_arguments")
    _gmail_custom(category)
    client.require_tool("set_categories")
    client.folders()
    matches = [(fid, wire) for fid, (wire, f) in client._folders.items()
               if f["path"] == category and not f["special_use"] and f["selectable"]]
    if len(matches) != 1:
        raise MailError("Choose an existing Gmail user label by exact path.", code="folder_not_discovered")
    target, wire = matches[0]
    msg, record = client._live_record(local, readonly=preview)
    role = _gmail_source(client, msg, record)
    if role in ("deleteditems", "junk"):
        raise MailError("Move this message to Inbox before changing labels.", code="invalid_folder")
    labels = _gmail_labels(client, msg)
    change = (category in labels) != add
    if preview or not change:
        return dict(local_id=local, folder_id=msg["folder_id"], categories=sorted(labels - {r"\Inbox"}),
                    outcome="would_update" if change else "unchanged", readback_verified=not preview)
    # Removing the currently selected label invalidates its UID immediately.
    dest = _gmail_role(client, "allmail") if target == msg["folder_id"] else msg["folder_id"]
    expected = labels | {category} if add else labels - {category}
    if check_cancelled:
        check_cancelled()
    return _gmail_apply(client, msg, record, dest, _gmail_store(wire, add), expected,
                        None if add else target, label=True)


def _gmail_move(client, msg, record, dest, preview, check_cancelled):
    src = msg["folder_id"]
    source = _gmail_source(client, msg, record)
    target, meta = client._folders[dest]
    role = meta["special_use"]
    labels = _gmail_labels(client, msg)
    expected = labels.copy()
    command = removed = None
    if role == "deleteditems":
        if source != "deleteditems":
            command = ("MOVE", _quote(target))
            removed, expected = src, None
    elif source in ("deleteditems", "junk"):
        if role != "inbox":
            raise MailError("Restore this Gmail message to Inbox first.", code="invalid_folder")
        command = ("MOVE", _quote(target))
        removed, expected = src, None
    elif role == "allmail":
        # Archive removes only Inbox. A user label and the All Mail view can coexist.
        if r"\Inbox" in labels:
            command = _gmail_store(b"\\Inbox", False)
            expected.remove(r"\Inbox")
            removed = _gmail_role(client, "inbox")
    elif src != dest:
        name = r"\Inbox" if role == "inbox" else meta["path"]
        wire = b"\\Inbox" if role == "inbox" else target
        if source in ("inbox", None):
            # Gmail already has the destination label? Remove only the source.
            old = r"\Inbox" if source == "inbox" else msg["folder_path"]
            old_wire = b"\\Inbox" if source == "inbox" else client._folders[src][0]
            command = _gmail_store(old_wire, False) if name in labels else ("MOVE", _quote(target))
            removed = src
            expected.remove(old)
        elif name not in labels:
            # Virtual views (All Mail, Starred, Sent) are never moved out of.
            command = _gmail_store(wire, True)
        expected.add(name)
    if command and command[0] == "MOVE" and b"MOVE" not in client.capabilities():
        raise MailError("This Gmail move requires IMAP MOVE.", code="unsupported_imap_operation")
    if preview or not command:
        return dict(local_id=msg["local_id"], folder_id=src, subject=msg["subject"],
                    outcome="would_move" if command else "already_there")
    if check_cancelled:
        check_cancelled()
    return _gmail_apply(client, msg, record, dest, command, expected, removed)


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
        if self.provider == "gmail":
            if name in ("delete_folder", "delete_folders"):
                raise MailError("Gmail labels have no recoverable folder Trash.", code="unsupported_imap_operation")
            if b"X-GM-EXT-1" not in self.capabilities():
                raise MailError("Gmail extensions unavailable.", code="unsupported_imap_operation")
            return
        if name in ("move_message", "move_messages", "delete_message", "delete_messages"):
            if not {b"MOVE", b"UIDPLUS"} <= self.capabilities():
                raise MailError("Moving mail requires IMAP MOVE and UIDPLUS.", code="unsupported_imap_operation")

    def mark_read(self, local, *, is_read, preview=False, check_cancelled=None):
        return self._flag(local, b"\\Seen", is_read, preview, check_cancelled)

    def change_property(self, local_id, *, flagged=None, category=None, add=None, preview=False,
                        check_cancelled=None):
        if type(flagged) is bool and category is None and add is None:
            return self._flag(local_id, b"\\Flagged", flagged, preview, check_cancelled)
        if self.provider == "gmail" and flagged is None and type(add) is bool:
            return _gmail_label(self, local_id, category, add, preview, check_cancelled)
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
        unstar = (self.provider == "gmail" and field == "flagged" and not desired and
                  self._folders[msg["folder_id"]][1]["special_use"] == "flagged")
        dest = _gmail_role(self, "allmail") if unstar else None
        if check_cancelled:
            check_cancelled()
        try:
            op = "+FLAGS.SILENT" if desired else "-FLAGS.SILENT"
            _data(self.connection.uid("STORE", str(record[1]), op, b"(" + flag + b")"))
            # Re-select so a transient session-only flag cannot look durable.
            if unstar:
                after, verified = self.gmail_record(dest, msg["gmail_message_id"])
                result.update(local_id=after["local_id"], previous_local_id=local, email_id=after["email_id"])
            else:
                after, verified = self._live_record(local)
            if ((not unstar and after["id"] != msg["id"]) or (flag.lower() in verified[2]) != desired
                    or after.get("gmail_message_id") != msg.get("gmail_message_id")
                    or (field != "is_read" and after["is_read"] != msg["is_read"])):
                raise _invalid()
            if self.provider == "gmail":
                _gmail_cache(self, msg, after, msg["folder_id"] if unstar else None)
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
        target, meta = self._folders[fid]
        if self.provider == "gmail" and meta["special_use"] in ("inbox", "allmail"):
            return fid, target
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
        if reviewed is not None and any(msg.get(k) != value for k, value in reviewed.items()):
            raise _conflict()
        if source and msg["folder_id"] not in (source, dest):
            raise _conflict()
        if self.provider == "gmail":
            return _gmail_move(self, msg, record, dest, preview, check_cancelled)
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

    if client.provider == "gmail":
        _gmail_custom(gmail.decode_label(target))
        for raw, meta in client._folders.values():
            if meta["special_use"] and (raw == target or target.startswith(raw + b"/")):
                raise MailError("Choose a custom Gmail label.", code="invalid_folder")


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
        if client.provider == "gmail":
            _gmail_custom(child["path"])
        if child["special_use"] or not child["selectable"]:
            raise MailError("Select a custom folder without protected children.", code="invalid_folder")
        _, epoch, count = client._select(member)
        _, next_uid = client.connection.response("UIDNEXT")
        members[member] = (wire[len(root):], epoch, count, next_uid[0] if next_uid else None)
    return members


def _rename(client, fid, target, members):
    raw = client._folders[fid][0]
    old_paths = {key: client._folders[key][1]["path"] for key in members}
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
            renamed = {}
            for old, (suffix, epoch, _, _) in members.items():
                new = _find(client, target + suffix)
                _rebind_folder(client.cache, old, new, epoch)
                renamed[old_paths[old]] = new["path"]
            if client.provider == "gmail":
                _rename_cached_labels(client.cache, renamed)
    except Exception:
        raise MailError("Folder rename unconfirmed. Refresh folders before taking further action.",
                        code="folder_unconfirmed") from None
    return dict(outcome="renamed", folder_id=dest["folder_id"], path=dest["path"], readback_verified=True)


def _rename_cached_labels(cache, renamed):
    """Gmail repeats label membership in every view, including Inbox and All Mail."""
    # Use verified paths, never prefix substitution in user-created names or message content.
    rows = cache.db.execute("""
        SELECT id, json_extract(summary, '$.categories'), json_extract(summary, '$.gmail_labels')
        FROM messages WHERE account=? AND EXISTS (
            SELECT 1 FROM json_each(summary, '$.gmail_labels')
            WHERE value IN (SELECT key FROM json_each(?))
        )
    """, (cache.account, json.dumps(renamed)))
    for local, categories, labels in rows:
        patch = {key: [renamed.get(path, path) for path in json.loads(items)]
                 for key, items in (("categories", categories), ("gmail_labels", labels)) if items}
        update = json.dumps(patch)
        cache.db.execute("""UPDATE messages SET summary=json_patch(summary, ?), details=json_patch(details, ?)
                            WHERE account=? AND id=?""", (update, update, cache.account, local))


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
        msg, record = client._live_record(selector)
        if client.provider == "gmail":
            _gmail_source(client, msg, record)
        fid = msg["folder_id"]
        source, folder = client._folders[fid]
        if meta["delimiter"] and source.startswith(raw + meta["delimiter"].encode()):
            raise MailError("Message is already inside a deleted folder.", code="invalid_folder")
        row = dict(local_id=selector, from_folder_id=fid, subject=msg["subject"],
                   sender=msg.get("from"), previous_path=folder["path"], destination=meta["path"],
                   outcome="already_there" if fid == trash else "would_move")
        identity = {k: msg.get(k) for k in ("id", "subject", "from")}
        if client.provider == "gmail":
            identity["gmail_message_id"] = msg["gmail_message_id"]
        return row, identity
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
        if messages and client.provider == "gmail":
            if identity["gmail_message_id"] in selected:
                raise MailError("Choose one row per Gmail message.", code="invalid_arguments")
            selected.add(identity["gmail_message_id"])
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
                moved = client._move(row[key], from_folder_id=row["from_folder_id"], to_folder_id=trash,
                                     reviewed=identity, check_cancelled=check_cancelled)
                updated = dict(item, folder_id=trash, readback_verified=True)
                if client.provider == "gmail":
                    updated.update(destination_local_id=moved["local_id"], email_id=moved["email_id"])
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
