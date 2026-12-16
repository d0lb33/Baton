"""Recoverable, explicitly selected deletes. All writes use existing verified Hx moves."""
from collections import Counter
from sqlcipher3 import dbapi2 as sqlite3

from . import MailError, bulk, hx_folders


TOOLS = {"delete_message", "delete_messages", "delete_folder", "delete_folders"}
# Master categories have their own protocol and are never moved to Deleted Items.
CONFIRMED_TOOLS = TOOLS | {"delete_category"}


def _source_path(index, source, trash):
    parts = []
    node = source
    while node is not None:
        if node not in index:
            raise MailError("Cannot verify the message's folder.", code="folder_conflict")
        if node == trash and source != trash:
            raise MailError("Message is inside a deleted folder.", code="invalid_folder")
        meta = index[node][1]
        parts.append(meta["display_name"])
        node = meta.get("parent_folder_id")
    return "/".join(reversed(parts))


def _message_plan(client, local, index, trash):
    cached = client.cache.read(local)
    current = client.read(local)
    source = current["folder_id"]
    if source != trash and cached.get("folder_id") != source:
        raise MailError("Message moved since it was listed. Review the selection again.", code="folder_conflict")
    review = {k: current.get(k) for k in ("id", "subject", "from")}
    row = dict(local_id=local, subject=review["subject"], sender=review["from"],
               from_folder_id=source, previous_path=_source_path(index, source, trash),
               destination=index[trash][1]["display_name"],
               outcome="already_there" if source == trash else "would_move")
    return row, review


def _folder_plans(index, folders):
    if not 1 <= len(folders) <= bulk.LIMIT:
        raise MailError(f"Select 1–{bulk.LIMIT} folders.", code="invalid_arguments")
    plans = []
    selected, destinations = set(), set()
    for folder in folders:
        row, members = hx_folders.plan_delete(index, folder)
        if selected.intersection(members):
            raise MailError("Select each folder once and omit children of selected parents.",
                            code="overlapping_folders")
        destination = row["destination"].casefold()
        if destination in destinations:
            raise MailError("Two folders would have the same name in Deleted Items.", code="folder_exists")
        selected.update(members)
        destinations.add(destination)
        plans.append((row, members))
    return plans


def _summary(name, rows, preview, results):
    counts = Counter(item["outcome"] for item in results)
    moving = [row for row in rows if row["outcome"] == "would_move"]
    totals = [row.get("total_count", 1) for row in moving]
    folders = sum(1 + row["subfolders"] for row in moving if "subfolders" in row)
    return dict(action=name, preview=preview, total=len(rows), counts=dict(counts), results=results,
                ok=not any(k in counts for k in ("failed", "unconfirmed", "skipped")),
                affected_messages=None if None in totals else sum(totals), affected_folders=folders,
                requires_include_contents=any(row.get("requires_include_contents") for row in rows))


def run(client, name, *, preview=True, include_contents=False, confirm=None, check_cancelled=None,
        local_ids=None, local_id=None, folders=None, folder=None):
    """Preflight the whole selection, then stop at the first failed or uncertain move."""
    if name not in TOOLS or type(preview) is not bool or type(include_contents) is not bool:
        raise MailError("Invalid deletion request.", code="invalid_arguments")
    client.require_tool(name)
    if not hasattr(client.references, "save_folder"):
        raise MailError("This provider cannot persist folder changes.", code="unsupported_hx_operation")
    single = name in ("delete_folder", "delete_message")
    messages = name in ("delete_message", "delete_messages")
    if name == "delete_message":
        local_ids = [local_id]
    if name == "delete_folder":
        folders = [folder]
    if messages:
        bulk.validate_ids(local_ids)
    # The original single-folder Python/CLI API explicitly opts in with
    # allow_writes and preview=False. MCP supplies a reviewer for all four tools.
    if not preview and confirm is None and name != "delete_folder":
        raise MailError("Explicit confirmation is required before moving to Deleted Items.",
                        code="confirmation_required")

    index = hx_folders.discover(client)
    trash = hx_folders.deleted_items(index)
    if messages:
        client.move_destination(trash)
        plans = []
        for local in local_ids:
            if check_cancelled:
                check_cancelled()
            plans.append(_message_plan(client, local, index, trash))
    else:
        plans = _folder_plans(index, folders)
    rows = [row for row, _ in plans]
    review = _summary(name, rows, True, rows)
    if preview or not any(row["outcome"] == "would_move" for row in rows):
        return rows[0] if single else dict(review, preview=preview)
    if review["requires_include_contents"] and not include_contents:
        raise MailError("Folder has messages, subfolders or unknown counts. Preview first, then use "
                        "--include-contents or include_contents=true to move the tree.", code="folder_not_empty")
    if check_cancelled:
        check_cancelled()
    if confirm is not None:
        if confirm(review) is not True:
            raise MailError("Deletion cancelled. Nothing moved.", code="delete_cancelled")
        if check_cancelled:
            check_cancelled()
        # A human may have spent time reviewing the prompt. Bind to the
        # original IDs and reject any change in tree membership or counts.
        index = hx_folders.discover(client)
        if hx_folders.deleted_items(index) != trash:
            raise MailError("Deleted Items changed during review.", code="folder_conflict")
        if messages and any(_source_path(index, r["from_folder_id"], trash) != r["previous_path"]
                            for r in rows):
            raise MailError("Message folder changed during review.", code="folder_conflict")
        if not messages and _folder_plans(index, [r["folder_id"] for r in rows]) != plans:
            raise MailError("Folders changed during review.", code="folder_conflict")

    results = []
    stopped = False
    for row, identity in plans:
        item = {k: v for k, v in row.items() if k in ("folder_id", "local_id", "previous_path")}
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
                moved = client.move(row["local_id"], from_folder_id=row["from_folder_id"],
                                    to_folder_id=trash, check_cancelled=check_cancelled, reviewed=identity)
                result = dict(item, folder_id=trash, destination=row["destination"], readback_verified=True,
                              outcome="already_there" if moved["outcome"] == "already_there"
                              else "moved_to_deleted_items")
            else:
                # The previous move's readback is the latest live directory.
                if (hx_folders.deleted_items(index) != trash
                        or hx_folders.plan_delete(index, row["folder_id"]) != (row, identity)):
                    raise MailError("Folder changed after review.", code="folder_conflict")
                result, index = hx_folders.apply_delete(client, index, (row, identity), check_cancelled)
        except (MailError, sqlite3.Error, OSError) as exc:
            if single:
                raise
            error = exc if isinstance(exc, MailError) else MailError("Cache unavailable.", code="cache_unavailable")
            uncertain = error.code in ("move_unconfirmed", "folder_unconfirmed")
            result = dict(item, outcome="unconfirmed" if uncertain else "failed", **error.as_dict())
            stopped = True
        results.append(result)
    return results[0] if single else _summary(name, rows, False, results)
