"""Read-only, bounded background work. The push listener owns its own session and DB."""
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta, timezone
import json
import time

from . import MailError, auth, sync_service
from .cache import connect
from .history import History, _complete
from .hx_session import open_session


def refresh(db, identity, folder="inbox"):
    if identity.startswith("imap-account:"):
        from . import imap_sync, mail_provider
        with mail_provider.open_imap(db, identity) as client:
            return imap_sync.refresh(client, folder)
    with open_session(db, "live", expected_account=identity, folder=folder) as client:
        return sync_service.record(client, folder)


def sync_now(identity, *, db=None):
    with (closing(connect()) if db is None else nullcontext(db)) as db:
        return refresh(db, identity)


def _bounds(config, today):
    start = date.fromisoformat(config["start"])
    after = (start - timedelta(days=config["days"] - 1)).isoformat() if config["days"] else ""
    return after, (start + timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat()


def _prefetch(client, ids, attachments, stop):
    """Prefer the newest missing bodies. Never export cached attachment bytes."""
    count = 0
    for local in ids:
        if stop.is_set():
            break
        msg = client.cache.read(local)
        files = msg.get("attachments", [])
        missing = attachments and ((msg.get("has_attachments") and not files)
                                   or any(not item.get("cached") for item in files))
        if msg.get("partial") or msg.get("truncated"):
            # History handles incomplete bodies and records missing results.
            continue
        if not _complete(msg) or missing:
            msg = client.read(local)
            count += 1
            if missing and not msg.get("attachments"):
                raise MailError("Attachment metadata unavailable.", code="attachment_unavailable")
            if attachments and msg.get("attachments") and not stop.is_set():
                client.cache_files(local, [f["id"] for f in msg["attachments"]])
        if count >= 4:
            break
    return count


def _history(client, scope, config, today, stop, *, max_requests=3):
    box = client.cache
    db = box.db
    after, initial, end = _bounds(config, today)
    # Persist one range at a time across sleeps, restarts and multi-day gaps.
    key = (box.account, scope, config["start"], config["days"] or 0)
    saved = db.execute("""SELECT since,until_day FROM sync_backfill
                          WHERE account=? AND scope=? AND anchor=? AND days=?""", key).fetchone()
    after, before = tuple(saved) if saved else (after, initial)
    job = History(box, scope, after, before)
    result = job.run(client, max_requests=max_requests)
    busy = result["state"] in ("scanning", "downloading")
    if config["attachments"] and not busy and not stop.is_set():
        # History may already contain bodies downloaded without their files.
        pending = [r[0] for r in db.execute("""
            SELECT i.message FROM hx_history_items i JOIN messages m ON m.id=i.message
            WHERE i.job=? AND m.account=? AND json_extract(m.summary,'$.has_attachments')=1
            AND (json_type(m.details,'$.attachments') IS NULL OR EXISTS (
              SELECT 1 FROM json_each(m.details,'$.attachments') a WHERE NOT EXISTS (
                SELECT 1 FROM files f WHERE f.message=m.id AND f.attachment=json_extract(a.value,'$.id')
              ))) ORDER BY i.message DESC LIMIT 4""", (job.job["id"], box.account))]
        if pending:
            busy = bool(_prefetch(client, pending, True, stop))
    if not busy and before < end:
        # Repeat the previous UTC day to cover the part after its first scan.
        after = (date.fromisoformat(before) - timedelta(days=1)).isoformat()
        with db:
            db.execute("INSERT OR REPLACE INTO sync_backfill VALUES(?,?,?,?,?,?)", (*key, after, end))
        busy = True
    return result, busy


def _step(db, identity, folder, config, stop):
    # Search mode initializes account-local references without a second Inbox fetch.
    with open_session(db, "live", expected_account=identity, folder=folder, search=True) as client:
        box = client.cache
        scope = box.resolve_folder(folder)
        window = db.execute("SELECT versions FROM sync_windows WHERE account=? AND scope=?",
                            (identity, scope)).fetchone()
        recent_busy = False
        if window:
            ids = list(map(int, json.loads(window[0])))
            recent_busy = _prefetch(client, ids, config["attachments"], stop) >= 4
        if stop.is_set():
            return {}, False
        # Reserve a history slot even under sustained arrivals. Reopen the
        # persisted range and pending queue rather than starting a new scan.
        result, busy = _history(client, scope, config, datetime.now(timezone.utc).date(), stop,
                                max_requests=1 if recent_busy else 3)
        return result, recent_busy or busy


def maintain(identity, config, report, stop, wake):
    """Keep history resumable without holding up the Inbox notification stream."""
    while not stop.is_set() and not wake.wait(1):
        pass
    if identity.startswith("imap-account:"):
        from . import imap_sync
        return imap_sync.maintain(identity, config, report, stop, wake)
    next_refresh, due, progress, errors, checked = {}, {}, {}, {}, {}
    while not stop.is_set():
        if wake.is_set():
            wake.clear()
            due["inbox"] = 0
        for folder in config["folders"]:
            if stop.is_set():
                return
            now = time.monotonic()
            if now < due.get(folder, 0):
                continue
            try:
                with closing(connect()) as db:
                    if folder != "inbox" and now >= next_refresh.get(folder, 0):
                        refresh(db, identity, folder)
                        checked[folder] = time.time()
                        next_refresh[folder] = time.monotonic() + 90
                    result, busy = _step(db, identity, folder, config, stop)
                progress[folder] = result
                errors.pop(folder, None)
                due[folder] = time.monotonic() + (2 if busy else 60)
                if folder != "inbox":
                    due[folder] = min(due[folder], next_refresh[folder])
            except auth.LoginRequired:
                raise
            except Exception as exc:
                errors[folder] = exc.code if isinstance(exc, MailError) else "background_error"
                due[folder] = now + 60
            report(dict(history=dict(progress), background_error=dict(errors), folder_checked=dict(checked)))
        wake.wait(1)
