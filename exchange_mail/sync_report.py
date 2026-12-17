"""Local-only progress shared by daemon status and the managed MCP tool."""
from . import MailError, imap_providers


def health(config, worker, now):
    """Assess checks, not delivery times. A quiet push stream can be healthy."""
    mode = worker.get("mode", "stopped")
    running = bool(worker.get("running"))
    checked = worker.get("checked_at")
    age = max(0, int(now - checked)) if checked is not None else None
    result = dict(state="healthy", mode=mode, age_seconds=age, stale=False)
    if worker.get("version"):
        result["version"] = worker["version"]
    if not running and config["mode"] == "on_demand":
        return dict(result, state="on_demand")
    if worker.get("error"):
        result["error"] = worker["error"]
    if not running:
        return dict(result, state="stopped", stale=True)
    if mode == "reconnecting" or worker.get("error"):
        return dict(result, state="reconnecting", stale=True)
    # Push can be silent until the 600 second transport timeout. Do not
    # interpret a lack of new mail as proof that the session has failed.
    limit = 900 if mode == "streaming" else max(120, 3 * worker.get("interval", 30))
    if mode == "streaming" and worker.get("provider") in imap_providers.PROVIDERS:
        limit = 240
    uptime = now - worker.get("started", now)
    if age is None or mode in ("connecting", "starting"):
        if uptime < 120 and (age is None or age < 120):
            return dict(result, state="starting")
        return dict(result, state="stale", stale=True)
    if age >= limit:
        return dict(result, state="stale", stale=True)
    errors = worker.get("background_error") or {}
    if errors:
        return dict(result, state="degraded", stale=True, folder_errors=len(errors))
    last = worker.get("folder_checked", {})
    old = sum(now - last.get(folder, worker.get("started", now)) >= 300
              for folder in config.get("folders", []) if folder != "inbox")
    if old and "folder_checked" in worker:
        return dict(result, state="degraded", stale=True, stale_folders=old)
    return result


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
    imap = worker.get("provider") in imap_providers.PROVIDERS
    push = "IMAP IDLE" if imap else "Exchange Push"
    if imap and not worker.get("push_only") and worker.get("counter_checks"):
        push += " + change checks"
    if not worker.get("running"):
        return "Stopped", "Offline"
    mode = worker.get("mode")
    if mode == "streaming":
        return "🟢 Connected", push
    if mode == "polling":
        interval = worker.get("interval")
        return "Running", "Polling" + (f" every {interval} seconds" if interval else "")
    if mode == "reconnecting":
        delay = worker.get("retry_in")
        return "Reconnecting", f"Retry delay {delay} seconds" if delay else "Retrying"
    if mode == "connecting":
        return "Connecting", push
    return "Starting", f"Waiting for {imap_providers.get(worker['provider']).title}" if imap else "Waiting for Exchange"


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
    lines = ["Baton · Background Sync", ""]

    def line(label, value):
        lines.append(f"  {label:<16}  {value}")

    quality = report["health"]
    if quality["stale"] and status == "🟢 Connected":
        status = "Needs attention"
    line("Status", status)
    if quality["stale"]:
        line("Warning", "Cached mail may be stale · " + quality["state"])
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
