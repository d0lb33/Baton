"""Folder notifications and single-attempt changes with account-scoped references."""
import json
import time

from . import MailError, hx, hx_wire


def discover(client):
    """Fetch one authenticated tree, validating the entire reply before caching it."""
    doc = client._call(hx_wire.get_folders(), "4.30")
    try:
        records = hx._folder_updates(doc)
        index = {meta["folder_id"]: (key, meta) for key, meta in records}
        if not index or len(index) != len(records):
            raise ValueError("empty or duplicate folder list")
        for fid in index:
            seen = set()
            current = fid
            while current in index:
                if current in seen or len(seen) >= 64:
                    raise ValueError("cyclic or too deep folder tree")
                seen.add(current)
                current = index[current][1].get("parent_folder_id")
    except (ValueError, StopIteration):
        raise MailError("Invalid Hx folder directory.", code="invalid_hx_reply") from None
    observe(client, records, snapshot=True)
    client.directory_ids = set(index)
    return index


def observe(client, updates, *, snapshot=False):
    """Apply named records from GetFolder or a validated notification stream."""
    cache = client.cache
    # One batch can mention the same parent several times. Only publish the
    # final location, and never erase folders absent from a partial batch.
    pending = {}
    for key, meta in updates:
        name = meta.get("display_name")
        fid = hx._folder_id(key)
        if (not 8 <= len(key) <= 256 or meta.get("folder_id") != fid
                or not isinstance(name, str) or not name.strip() or len(name) > 512
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or meta.get("parent_folder_id") == fid):
            continue
        pending[fid] = (key, meta)
    if not pending:
        return
    with cache.db as db:
        db.execute("BEGIN IMMEDIATE")
        stored = {fid: json.loads(data) for fid, data in db.execute(
            "SELECT folder_id,metadata FROM hx_folders WHERE account=?", (cache.account,))}
        changed = []
        paths_changed = False
        for fid, (key, folder) in pending.items():
            old = stored.get(fid, {})
            if old.get("folder", "unknown") != "unknown" and folder["folder"] == "unknown":
                folder = dict(folder, folder=old["folder"])
            if not old.get("display_name"):
                kind = "folder_discovered"
            elif old.get("parent_folder_id") != folder.get("parent_folder_id"):
                kind = "folder_moved"
            elif old["display_name"] != folder["display_name"]:
                kind = "folder_renamed"
            else:
                kind = None
            if kind:
                paths_changed = True
            if kind and (not snapshot or old):
                db.execute("""
                    INSERT INTO sync_changes(account,scope,observed,kind,local_id) VALUES(?,?,?,?,0)
                """, (cache.account, fid, time.time(), kind))
            if folder != old:
                cache._store_folder(folder)
            if folder != old or snapshot:
                changed.append((key, folder))
        if changed:
            if snapshot:
                db.execute("INSERT OR REPLACE INTO recent_windows VALUES(?,?,?,?)",
                           (cache.account, "@directory", json.dumps(list(pending)), time.time()))
            elif paths_changed:
                db.execute("DELETE FROM recent_windows WHERE account=? AND scope='@directory'", (cache.account,))
            if paths_changed:
                db.execute("DELETE FROM hx_query_results WHERE account=?", (cache.account,))
            if hasattr(client.references, "save_folders"):
                client.references.save_folders(changed)
            else:
                for key, folder in changed:
                    client.references.save_folder(key, folder)
    for fid, (key, folder) in pending.items():
        client.folder_keys[fid] = key
        if folder.get("droppable") is False:
            client._non_droppable.add(fid)
        elif folder.get("droppable") is True:
            client._non_droppable.discard(fid)


def _find(cache, folders, selector):
    scope = cache.resolve_folder(selector)
    matches = [f for f in folders if f.get("folder_id") and scope in (f["folder_id"], f["folder"])]
    if scope in ("all", "unknown") or len(matches) != 1:
        raise MailError("Choose one folder by full path or ID.", code="ambiguous_folder")
    return matches[0]


def deleted_items(index):
    """Resolve by server class even in a localized mailbox."""
    deleted = [fid for fid, (_, row) in index.items() if row["folder_class"] == 4]
    if len(deleted) != 1 or index[deleted[0]][1].get("parent_folder_id"):
        raise MailError("Cannot identify Deleted Items.", code="folder_conflict")
    return deleted[0]


def _delete_target(index, selector):
    """Resolve only complete current paths or exact immutable IDs."""
    trash = deleted_items(index)
    matches = []
    selector = selector.casefold()
    by_id = selector.startswith("hx-folder:")
    for fid in index:
        if by_id and fid != selector:
            continue
        parts, ancestors = [], []
        node = fid
        while node in index:  # discover() already checked for cycles and depth.
            ancestors.append(node)
            meta = index[node][1]
            parts.append(meta["display_name"])
            node = meta.get("parent_folder_id")
        path = "/".join(reversed(parts))
        if by_id or path.casefold() == selector:
            if not by_id and any("/" in part for part in parts):
                raise MailError("Folder name contains a slash. Use its folder ID.", code="ambiguous_folder")
            if node is not None or trash in ancestors:
                raise MailError("Folder is already in Deleted Items or its parent is unknown.",
                                code="invalid_folder")
            matches.append((fid, path))
    if not matches:
        raise MailError("Use a current full path or ID from list_folders.", code="folder_not_discovered")
    if len(matches) != 1:
        raise MailError("Several paths match. Use an exact folder ID.", code="ambiguous_folder")
    fid, path = matches[0]
    target = index[fid][1]
    # Some special folders (notably RSS Feeds) also have class 0.
    name = target["display_name"].casefold()
    if target["folder_class"] != 0 or target["folder"] != "unknown" or name in {
            "rss feeds", "snoozed", "conversation history", "deleted items", "junk email",
            "outbox", "inbox", "archive", "drafts", "sent items"}:
        raise MailError("Select a custom mail folder.", code="invalid_folder")
    if any(row.get("parent_folder_id") == trash and row["display_name"].casefold() == name
           for _, row in index.values()):
        raise MailError("Deleted Items already contains a folder with that name.", code="folder_exists")
    return fid, path, trash


def plan_delete(before, folder):
    """Resolve a selection from a single live directory, retaining private subtree identity."""
    fid, path, trash = _delete_target(before, folder)
    target = before[fid][1]
    children = {}
    for child, (_, row) in before.items():
        children.setdefault(row.get("parent_folder_id"), []).append(child)
    subtree = []
    pending = [fid]
    while pending:
        parent = pending.pop()
        subtree.append(parent)
        pending.extend(children.get(parent, ()))
    if any(before[item][1]["folder_class"] != 0 for item in subtree):
        raise MailError("This folder contains a system folder.", code="invalid_folder")
    counts = [before[item][1].get("total_count") for item in subtree]
    total = None if None in counts else sum(counts)
    destination = before[trash][1]["display_name"] + "/" + target["display_name"]
    summary = dict(folder_id=fid, previous_path=path, destination=destination,
                   subfolders=len(subtree) - 1, total_count=total,
                   requires_include_contents=len(subtree) > 1 or total != 0)
    # Order of views may change. Compare membership, parent, name and count by ID.
    members = {item: (before[item][1].get("parent_folder_id"), before[item][1]["display_name"],
                      before[item][1].get("total_count")) for item in subtree}
    return dict(summary, outcome="would_move", path=path), members


def apply_delete(client, before, plan, check_cancelled=None):
    """Move one checked custom folder and return the verified tree for the next item."""
    summary, members = plan
    fid = summary["folder_id"]
    trash = deleted_items(before)
    key, target = before[fid]
    request = hx_wire.trash_folder(key)
    if check_cancelled:
        check_cancelled()
    try:
        reply = client._call(request, "2.26")
        if list(hx._fields(reply)) != [("2.26", None)]:
            raise ValueError
        after = discover(client)
        if (after[trash][1]["folder_class"] != 4 or after[trash][1].get("parent_folder_id")
                or after[trash][1]["display_name"] != before[trash][1]["display_name"]
                or after[fid][1].get("parent_folder_id") != trash
                or after[fid][1]["display_name"] != target["display_name"]
                or any(after[item][1].get("parent_folder_id") != members[item][0]
                       for item in members if item != fid)):
            raise ValueError
    except Exception:
        raise MailError("Folder move unconfirmed. Check Outlook and Deleted Items before retrying.",
                        code="folder_unconfirmed") from None
    return dict(summary, outcome="moved_to_deleted_items", path=summary["destination"],
                readback_verified=True), after


def _created(reply):
    fields = list(hx._fields(reply))
    values = [(p, v) for p, v in fields if v is not None]
    keys = [v for p, v in values if p == "2.19/2.20/21.27"]
    if (len(keys) != 1 or not isinstance(keys[0], bytes) or not 8 <= len(keys[0]) <= 256
            or [(p, v) for p, v in values if p != "2.19/2.20/21.27"] !=
               [("2.19/2.20/0.11/0.8", 0), ("2.19/2.20/0.8", 0)]):
        raise ValueError("unexpected folder response")
    return keys[0]


def change(client, name, *, parent="", folder=None):
    rename = folder is not None
    operation = "4.50" if rename else "2.19"
    client.require(operation)
    if not client.references or not hasattr(client.references, "save_folder"):
        raise MailError("This provider cannot persist folder changes.", code="unsupported_hx_operation")
    if (not name or name != name.strip() or len(name) > 255 or name in (".", "..")
            or any(c in "/\\" or ord(c) < 32 or ord(c) == 127 for c in name)):
        raise MailError("Use a single nonempty folder name without slashes.", code="invalid_folder")
    cache = client.cache
    folders = cache.folders()
    known = {**client.folder_keys, **client._parents}
    target = parent_key = None
    parent_id = None
    if rename:
        current = _find(cache, folders, folder)
        if current["folder"] != "unknown" or current.get("display_name", "").casefold() in (
                "deleted items", "junk email", "snoozed", "conversation history", "rss feeds"):
            raise MailError("Select a custom folder to rename.", code="invalid_folder")
        parent_id = current.get("parent_folder_id")
        target = known.get(current["folder_id"])
        if not target:
            raise MailError("Folder has no live key.", code="folder_not_discovered")
        if name == current.get("display_name"):
            return dict(outcome="unchanged", folder_id=current["folder_id"], path=current.get("path", name))
    elif parent:
        parent_id = _find(cache, folders, parent)["folder_id"]
        parent_key = known.get(parent_id)
        if not parent_key:
            raise MailError("Parent has no live key.", code="folder_not_discovered")
    for f in folders:
        if (f.get("parent_folder_id") == parent_id and f.get("display_name", "").casefold() == name.casefold()
                and (not rename or f["folder_id"] != current["folder_id"])):
            raise MailError("This parent already has a folder with that name.", code="folder_exists")
    request = hx_wire.folder_change(name, parent=parent_key, target=target)
    try:
        reply = client._call(request, operation)
        if rename:
            if list(hx._fields(reply)) != [("4.50", None)]:
                raise ValueError
            key = target
        else:
            key = _created(reply)
            if hx._folder_id(key) in known:
                raise ValueError
        fid = hx._folder_id(key)
        meta = dict(folder_id=fid, display_name=name, folder="unknown")
        if parent_id:
            meta["parent_folder_id"] = parent_id
        client.references.save_folder(key, meta)
        with cache.db:
            cache._store_folder(meta)
            cache.db.execute("DELETE FROM hx_query_results WHERE account=?", (cache.account,))
            cache.db.execute("""
                INSERT INTO sync_changes(account,scope,observed,kind,local_id) VALUES(?,?,?,?,0)
            """, (cache.account, fid, time.time(), "folder_renamed" if rename else "folder_created"))
        client.folder_keys[fid] = key
        path = next(f["path"] for f in cache.folders() if f["folder_id"] == fid)
        return dict(outcome="renamed" if rename else "created", folder_id=fid, path=path)
    except Exception:
        raise MailError("Folder change unconfirmed. Check Outlook before retrying.",
                        code="folder_unconfirmed") from None
