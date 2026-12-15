"""Local-only progress shared by daemon status and the managed MCP tool."""
from . import MailError


def _name(folder):
    return {"inbox": "Inbox", "sentitems": "Sent Items", "sent items": "Sent Items",
            "drafts": "Drafts"}.get(folder.casefold(), folder)


def _age(seconds):
    for unit, length in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        if seconds >= length:
            n = seconds // length
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def progress(box, folder, now):
    """Count complete bodies only for IDs in the last confirmed folder window."""
    row = dict(folder=folder, name=_name(folder), state="pending", messages=None, bodies=None)
    try:
        scope = box.resolve_folder(folder)
    except MailError as exc:
        if exc.code not in ("folder_not_discovered", "ambiguous_folder"):
            raise
        return row
    # LEFT JOIN keeps empty windows distinct from folders never checked.
    # Match history._complete, including empty text and excluding partial results.
    window = box.db.execute("""
        SELECT w.checked_at, count(j.key), count(m.id)
        FROM sync_windows w LEFT JOIN json_each(w.versions) j
        LEFT JOIN messages m ON m.id=CAST(j.key AS INTEGER) AND m.account=w.account
            AND json_type(m.details,'$.body')='text'
            AND NOT coalesce(json_extract(m.details,'$.partial'),0)
            AND NOT coalesce(json_extract(m.details,'$.truncated'),0)
        WHERE w.account=? AND w.scope=? GROUP BY w.checked_at
    """, (box.account, scope)).fetchone()
    if window:
        checked, messages, bodies = window
        row.update(state="cached", messages=messages, bodies=bodies, checked_at=checked,
                   age_seconds=max(0, int(now - checked)))
    return row


def _connection(worker):
    if not worker.get("running"):
        return "Stopped", "Offline"
    mode = worker.get("mode")
    if mode == "streaming":
        return "🟢 Connected", "Exchange Push"
    if mode == "polling":
        interval = worker.get("interval")
        return "Running", "Polling" + (f" every {interval} seconds" if interval else "")
    if mode == "reconnecting":
        delay = worker.get("retry_in")
        return "Reconnecting", f"Retry delay {delay} seconds" if delay else "Retrying"
    if mode == "connecting":
        return "Connecting", "Exchange Push"
    return "Starting", "Waiting for Exchange"


def _history(job):
    phase = job.get("state")
    if not phase or phase in ("recent_bodies", "not_started"):
        return ""
    text = "History batch · " + phase.replace("_", " ")
    if job.get("messages"):
        text += f" · {job.get('bodies', 0)} / {job['messages']} bodies"
    for key, label in (("missing", "missing"), ("skipped_hits", "skipped hits")):
        if job.get(key):
            text += f" · {job[key]} {label}"
    return text


def display(report, now):
    config, worker = report["settings"], report["worker"]
    status, connection = _connection(worker)
    mode = {"extended": "Extended", "inbox": "Inbox", "on_demand": "On demand"}[config["mode"]]
    days = config.get("days")
    history = (f"{days} days" if days else "All available") if "days" in config else "Off"
    if config["mode"] == "on_demand" and worker.get("running"):
        mode = "Manual · " + ("with bodies" if worker.get("bodies") else "summaries only")
    attachments = "Automatic (encrypted cache)" if config.get("attachments") else "On demand"
    lines = ["Exchange Mail · Background Sync", ""]

    def line(label, value):
        lines.append(f"  {label:<16}  {value}")

    line("Status", status)
    line("Connection", connection)
    line("Sync mode", mode)
    line("History", history)
    line("Attachments", attachments)
    line("Start at login", "Yes" if report["start_at_login"] else "No")
    if report["folders"]:
        lines.extend(["", "  Recent messages"])
    for row in report["folders"]:
        if row["state"] == "pending":
            text = "Pending"
        else:
            text = (f"{row['bodies']} / {row['messages']} bodies cached" if row["messages"]
                    else "No messages in window")
            text += " · checked " + _age(row["age_seconds"])
        line(row["name"], text)
        detail = _history(worker.get("history", {}).get(row["folder"], {}))
        if detail:
            line("", detail)
    lines.append("")
    checked = worker.get("checked_at")
    line("Last checked", _age(max(0, int(now - checked))) if checked is not None else "Never")
    errors = [worker["error"]] if worker.get("error") else []
    errors.extend(f"{_name(folder)} · {code}" for folder, code in worker.get("background_error", {}).items())
    line("Errors", ", ".join(errors) if errors else "None")
    return "\n".join("".join(c for c in s if c.isprintable()) for s in lines)
