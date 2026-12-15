"""Bounded, ordered operations over an explicit selection in one Hx session."""
from collections import Counter
from sqlcipher3 import dbapi2 as sqlite3

from . import MailError


LIMIT = 25
ITEM_ERRORS = {"folder_conflict", "message_not_found", "hx_reference_required"}
TOOLS = {
    "move_messages": "move_message",
    "set_read_states": "set_read_state",
    "set_flags": "set_flag",
    "set_categories": "set_category",
}


def validate_ids(ids):
    if (not isinstance(ids, list) or not 1 <= len(ids) <= LIMIT
            or not all(type(i) is int and 0 < i < 2**63 for i in ids)
            or len(set(ids)) != len(ids)):
        raise MailError(f"Select 1–{LIMIT} distinct positive message IDs.", code="invalid_arguments")


def run(client, name, *, local_ids, preview=True, check_cancelled=None, **fields):
    """Keep completed results on failure. Never replay a change with an uncertain outcome."""
    validate_ids(local_ids)
    if type(preview) is not bool or name not in TOOLS:
        raise MailError("Invalid batch request.", code="invalid_arguments")
    client.require_tool(name)
    action = {
        "move_messages": client.move,
        "set_read_states": client.mark_read,
        "set_flags": client.change_property,
        "set_categories": client.change_property,
    }[name]
    if name == "move_messages":
        # Resolve names once so every item uses the same folder, even if a read
        # discovers an additional folder with that name.
        fields["to_folder_id"], _ = client.move_destination(fields["to_folder_id"])
        if fields.get("from_folder_id"):
            fields["from_folder_id"] = client._move_folder(fields["from_folder_id"])
    results = []
    stopped = False
    for local in local_ids:
        if stopped:
            results.append(dict(local_id=local, outcome="skipped"))
            continue
        if check_cancelled:
            check_cancelled()
        try:
            item = action(local, preview=preview, check_cancelled=check_cancelled, **fields)
        except MailError as exc:
            uncertain = exc.code in {"move_unconfirmed", "read_state_unconfirmed", "property_unconfirmed"}
            item = dict(local_id=local, outcome="unconfirmed" if uncertain else "failed", **exc.as_dict())
            stopped = exc.code not in ITEM_ERRORS
        except (sqlite3.Error, OSError):
            item = dict(local_id=local, outcome="failed", error="cache_unavailable",
                        message="Local storage unavailable. Check Outlook before continuing.")
            stopped = True
        results.append(item)
    counts = Counter(item["outcome"] for item in results)
    return dict(action=name, preview=preview, total=len(results), parameters=fields,
                ok=not any(k in counts for k in ("failed", "unconfirmed", "skipped")),
                counts=dict(counts), results=results)
