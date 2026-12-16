"""Short-lived proofs of what was actually returned by a particular live mailbox."""
import json
import time

from . import MailError, hx_search, message_refs, profiles

TTL = 120


def remember_window(box, folder, ids, *, requested=0):
    scope = box.resolve_folder(folder)
    if scope in ("all", "unknown"):
        return
    with box.db:
        box.db.execute("INSERT OR REPLACE INTO recent_windows VALUES(?,?,?,?)",
                       (box.account, scope, json.dumps(list(ids)), time.time()))
        if type(requested) is int and requested > 0:
            box.db.execute("INSERT OR REPLACE INTO recent_window_sizes VALUES(?,?,?)",
                           (box.account, scope, requested))


def directory(box):
    row = box.db.execute("SELECT ids,checked FROM recent_windows WHERE account=? AND scope='@directory'",
                         (box.account,)).fetchone()
    if row and 0 <= time.time() - row["checked"] < TTL:
        known = set(json.loads(row["ids"]))
        result = [item for item in box.folders() if item["folder_id"] in known]
        if len(result) == len(known):
            return dict(source="hx-cache", result=result, coverage=dict(partial=True, checked_at=row["checked"]))


def search(client, args):
    """Use a bounded folder window only if it spans the entire requested date range."""
    box = client.cache
    start, _ = hx_search.bounds(args.get("received_after", ""), "", args.get("time_zone", "local"))
    if not start or args.get("offset") or args.get("folder", "all") in ("all", "unknown"):
        return None
    try:
        scope = box.resolve_folder(args["folder"])
        row = box.db.execute("SELECT ids,checked FROM recent_windows WHERE account=? AND scope=?",
                             (box.account, scope)).fetchone()
        if not row or not 0 <= time.time() - row["checked"] < TTL:
            return None
        ids = json.loads(row["ids"])
        if not ids or len(ids) > 1000:
            return None
        window = box.search(folder=scope, local_ids=ids, limit=len(ids))
        if (len(window) != len(ids) or not all(m.get("received") for m in window)
                or window[-1]["received"][:19] >= start):
            return None
        if (any(args.get(k) for k in ("query", "subject", "sender"))
                and any(not m["body_cached"] or m.get("partial") or m.get("truncated")
                        for m in window if m["received"][:19] >= start)):
            return None
        hits = box.search(**dict(args, limit=args["limit"] + 1), outlook=True, local_ids=ids)
    except MailError as exc:
        if exc.code not in ("unsupported_local_query", "invalid_query", "folder_not_discovered"):
            raise
        return None
    if hits and len(hits) <= args["limit"]:
        references(client, hits)
        return hits, dict(checked_at=row["checked"], next_offset=None, partial=True, window_only=True)


def page(client, folder, limit, offset):
    box = client.cache
    try:
        scope = box.resolve_folder(folder)
    except MailError:
        return None
    window = box.db.execute("""SELECT ids,checked,requested FROM recent_windows
                            LEFT JOIN recent_window_sizes USING(account,scope) WHERE account=? AND scope=?""",
                            (box.account, scope)).fetchone()
    if not window or not 0 <= time.time() - window["checked"] < TTL:
        return None
    ids = json.loads(window["ids"])
    # Reuse the same bounded request, without claiming the folder is exhausted.
    if offset + limit > len(ids) and (offset or limit > (window["requested"] or 0)):
        return None
    rows = box.search(folder=scope, local_ids=ids, limit=limit, offset=offset)
    if len(rows) != min(limit, len(ids) - offset):
        return None
    references(client, rows)
    return dict(source="hx-cache", result=rows,
                coverage=dict(partial=True, checked_at=window["checked"], window_messages=len(ids)))


def references(client, rows):
    # Keep portable references out of the mailbox database.
    if not client.references or not callable(getattr(type(client.references), "find_many", None)):
        return
    keys = client.references.find_many([row["id"] for row in rows])
    for row in rows:
        if row["id"] in keys:
            row.update(account=profiles.active, email_id=message_refs.encode(client.cache.account, keys[row["id"]]))


def remember_detail(box, local):
    # Called in the same transaction as a verified full message read.
    box.db.execute("INSERT OR REPLACE INTO recent_details VALUES(?,?)",
                   (local, time.time()))


def attachments(box, local):
    stamp = box.db.execute("""SELECT checked FROM recent_details r JOIN messages m ON m.id=r.message
                              WHERE m.account=? AND m.id=? AND json_type(m.details,'$.attachments')='array'
                              AND m.folder!='drafts'""", (box.account, local)).fetchone()
    if stamp and 0 <= time.time() - stamp[0] < TTL:
        return dict(source="hx-cache", result=box.attachments(local), coverage=dict(checked_at=stamp[0]))


def body(box, args):
    try:
        local = args["local_id"] if "local_id" in args else message_refs.cached_id(box, args["email_id"])
        row = box.db.execute("""
            SELECT r.checked FROM recent_details r JOIN messages m ON m.id=r.message
            WHERE m.account=? AND r.message=?
        """, (box.account, local)).fetchone()
        if not row or not 0 <= time.time() - row["checked"] < TTL:
            return None
        msg = box.read(local)
        # Older cached details and summaries with reused body text can lack
        # the recipient fields. An empty map is a valid result of a full fetch.
        if ("recipient_names" not in msg or msg.get("categories") is None or not isinstance(msg.get("body"), str)
                or msg.get("partial") or msg.get("truncated")
                or msg.get("is_draft") or msg.get("folder") == "drafts"):
            return None
        from .hx_tools import HxTools
        data = HxTools(box).call_tool("read_message", {k: v for k, v in args.items() if k != "source"})
        data["coverage"] = dict(checked_at=row["checked"], partial=False)
        return data
    except MailError as exc:
        if exc.code not in ("message_not_found", "invalid_page"):
            raise
        return None


def invalidate(box, *, local=None):
    with box.db:
        for table in ("recent_windows", "hx_query_results"):
            box.db.execute(f"DELETE FROM {table} WHERE account=?", (box.account,))
        if local is None:
            box.db.execute("DELETE FROM recent_details WHERE message IN (SELECT id FROM messages WHERE account=?)",
                           (box.account,))
        else:
            box.db.execute("DELETE FROM recent_details WHERE message=? AND message IN "
                           "(SELECT id FROM messages WHERE account=?)", (local, box.account))
