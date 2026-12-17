"""Shape public read results after matching, paging and optional enrichment."""
from copy import deepcopy

from . import MailError

TOOLS = {"search_mail", "list_messages", "list_thread", "read_messages", "list_folders", "list_changes"}
CLI = {"search": "search_mail", "list": "list_messages", "inbox": "list_messages",
       "drafts": "list_messages", "thread": "list_thread", "read-many": "read_messages",
       "folders": "list_folders", "changes": "list_changes"}
DETAIL = ("minimal", "compact", "full")
FIELDS = ("local_id", "subject", "from", "from_name", "received", "sent", "preview", "match",
          "folder", "folder_path", "folder_id", "is_read", "is_replied", "has_attachments",
          "categories", "is_flagged", "flagged", "body_cached", "conversation_id", "email_id", "item_type",
          "gmail_message_id", "gmail_thread_id", "gmail_labels")


def descriptor(entry):
    if entry["name"] not in TOOLS:
        return entry
    entry = deepcopy(entry)
    props = entry["inputSchema"]["properties"]
    props["detail"] = dict(type="string", maxLength=7, enum=list(DETAIL), default="compact",
                           pattern="^(minimal|compact|full)$")
    entry["description"] += " Use minimal for triage, compact by default, full for IDs and metadata."
    if entry["name"] == "search_mail":
        props["fields"] = dict(type="array", minItems=1, maxItems=len(FIELDS), uniqueItems=True,
                               items=dict(type="string", maxLength=32, enum=list(FIELDS),
                                          pattern="^(" + "|".join(FIELDS) + ")$"),
                               description="Select summary fields instead of a preset. local_id is always included.")
    return entry


def field_list(value):
    names = [word.strip() for word in value.split(",")]
    if not set(names).issubset(FIELDS) or len(set(names)) != len(names):
        raise ValueError("Choose distinct fields from " + ", ".join(FIELDS))
    return names


def _short(text, size):
    text = " ".join(text.split())
    return text if len(text) <= size else text[:size-1] + "…"


def _message(row, tool, detail, fields, paths):
    if "error" in row:
        return row
    row = dict(row)
    path = paths.get(row.get("folder_id"))
    if path:
        row["folder_path"] = path
    if row.get("folder") == "unknown":
        if path:
            row["folder"] = path
        else:
            row.pop("folder")
            row["folder_resolved"] = False
    if row.get("categories") is None:
        row.pop("categories", None)
    if fields:
        keys = {"local_id", "cached_only", "folder_resolved", "categories_error", "reply_context", *fields}
        if row.get("match", {}).get("verified") is False:
            keys.add("match")
        return {key: val for key, val in row.items() if key in keys and val is not None}
    if detail == "full":
        return row
    if path:
        row["folder"] = path
    keep = {"local_id", "subject", "received", "cached_only", "folder_resolved", "categories_error",
            "reply_context", "item_type", "categories"}
    if tool == "read_messages":
        # Body pages, attachment selectors, names, revision guards and errors remain usable.
        drop = {"id", "account", "email_id", "change_key", "conversation_id", "folder_id", "folder_path",
                "body_cached", "parent_id", "thread_id", "conversation_index_hash", "parent_index_hash"}
        if row.get("body"):
            drop.add("preview")
        if detail == "minimal":
            return {k: v for k, v in row.items() if k in keep | {
                "body", "body_available", "offset", "next_offset", "links", "links_truncated", "partial",
                "truncated", "from", "from_name"}}
        return {k: v for k, v in row.items() if k not in drop}
    match = row.get("match", {})
    if detail == "compact":
        keep.update(("from", "from_name", "folder", "match", "is_flagged"))
        if "reply_context" in row:
            keep.add("is_replied")
        if tool != "search_mail":
            keep.update(("is_read", "has_attachments", "is_replied", "preview", "created"))
        if match.get("field") in ("subject", "from", "from_name"):
            row["match"] = {"field": match["field"]}
        elif not match.get("excerpt"):
            keep.add("preview")
        if row.get("preview"):
            row["preview"] = _short(row["preview"], 56)
    elif match.get("verified") is False:
        keep.add("match")
    return {k: v for k, v in row.items() if k in keep and v is not None and (v != "" or k == "subject")}


def project(tool, result, detail, fields=None, paths=None):
    if detail not in DETAIL or (fields and not set(fields).issubset(FIELDS)):
        raise MailError("Invalid result detail or fields.", code="invalid_arguments")
    if tool == "list_changes":
        if detail == "full":
            return result
        drop = {"observed", "was_read"} if detail == "minimal" else set()
        return dict(result, events=[{k: v for k, v in e.items() if v is not None and k not in drop}
                                    for e in result["events"]])
    if tool == "list_folders":
        if detail == "full":
            return result
        keep = {"path", "display_name", "folder", "folder_id"}
        if detail == "compact":
            keep.update(("messages", "total_count", "unread_count", "child_count"))
        return [{k: v for k, v in f.items() if k in keep and v is not None and (k != "folder" or v != "unknown")}
                for f in result]
    return [_message(row, tool, detail, fields, paths or {}) for row in result]
