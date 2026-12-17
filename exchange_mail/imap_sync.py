"""User-approved IMAP sync. IDLE is a wakeup; only a fresh read changes the cache."""
from contextlib import closing
from datetime import date, timedelta
from hashlib import sha256
import imaplib
import json
import select
import ssl
import time

from . import MailError, mail_provider, sync_service
from .cache import connect
from .imap_client import MAX_MESSAGE, _HEADERS, _records
from .imap_wire import _data, _invalid, _number


_WINDOW = 20
# A successful IDLE subscription doesn't guarantee the server will send every
# event. Bound the quiet period before reconciling the recent window again.
_RENEW = 90
_COUNTER_INTERVAL = 15
_CHANGES = {"EXISTS", "EXPUNGE", "FETCH", "VANISHED"}
_TRANSIENT = {"imap_unavailable", "imap_request_failed", "imap_page_changed", "imap_stale_reference"}


def refresh(client, folder, bodies=False):
    """A UID is immutable. Flag changes still need their own change events."""
    if not client._folders:
        client.folders()
    scope = client.cache.resolve_folder(folder)
    rows = client.list_messages(scope, limit=_WINDOW)
    versions = {}
    for row in rows:
        flags = [row.get(key) for key in ("is_read", "flagged", "is_replied", "is_draft")]
        flags.append(sorted(row.get("categories") or []))
        versions[row["local_id"]] = sha256(json.dumps(flags).encode()).digest()
    result = sync_service.record_window(client, scope, versions, False, {}, _WINDOW)
    if bodies:
        result["body_requests"] = _recent(client, scope, versions, False)
    return result


def _advertised(conn):
    # Ask in authenticated state. A server's pre-login capabilities can differ.
    status, rows = conn.capability()
    return status == "OK" and any(b"IDLE" in line.upper().split() for line in rows if line)


def _ready(conn, stop, deadline):
    """Before Python 3.14 imaplib has a buffered socket stream and no idle()."""
    sock = conn.socket()
    # The '+' and first notification can arrive in one TLS record. Waiting on
    # the raw fd alone misses unread bytes in the reader or OpenSSL buffer.
    timeout = sock.gettimeout()
    try:
        sock.setblocking(False)
        if conn.file.peek(1):
            return True
    except (BlockingIOError, ssl.SSLWantReadError):
        pass
    finally:
        sock.settimeout(timeout)
    while not stop.is_set():
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        if select.select([sock], [], [], min(.5, left))[0]:
            return True
    return False


def _legacy_idle(conn, stop, subscribed, duration):
    """RFC 2177 on Python 3.10–3.13. No process-wide edits to imaplib.Commands."""
    tag = conn._new_tag()
    conn.send(tag + b" IDLE\r\n")
    changed = False
    while True:
        line = conn._get_response()
        conn._check_bye()
        if conn.tagged_commands[tag] is not None:
            conn._get_tagged_response(tag)
            return "unavailable"
        if line is None:
            break
        changed = changed or _changed(line)
    try:
        subscribed()
        deadline = time.monotonic() + duration
        while not changed and _ready(conn, stop, deadline):
            line = conn._get_response()
            conn._check_bye()
            if conn.tagged_commands[tag] is not None:
                conn._get_tagged_response(tag)
                return "unavailable"
            if line is None:
                raise imaplib.IMAP4.abort("Unexpected IDLE continuation.")
            changed = _changed(line)
    finally:
        if tag in conn.tagged_commands:
            conn.send(b"DONE\r\n")
            if conn._command_complete("IDLE", tag)[0] != "OK":
                raise imaplib.IMAP4.abort("IDLE ended unexpectedly.")
    return "notification" if changed else "renew"


def _changed(line):
    parts = line.split(None, 3)
    return any(word in (b"EXISTS", b"EXPUNGE", b"FETCH", b"VANISHED") for word in parts[1:3])


def _idle(conn, stop, subscribed, duration=None):
    duration = duration or _RENEW
    if not hasattr(conn, "idle"):
        return _legacy_idle(conn, stop, subscribed, duration)
    # Python 3.14+ handles buffering, early events and DONE itself.
    try:
        with conn.idle(duration=duration) as events:
            subscribed()
            for kind, _ in events:
                if kind == "BYE":
                    raise imaplib.IMAP4.abort("IDLE disconnected.")
                if stop.is_set() or kind in _CHANGES:
                    return "notification"
        return "renew"
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        return "unavailable"


def _counters(conn):
    """Compare the selected folder's counters without downloading headers.

    EXAMINE clears prior untagged responses. Do not consume UIDVALIDITY here,
    since _select has already validated and consumed it.
    """
    stamp = []
    for field in ("UIDNEXT", "HIGHESTMODSEQ", "EXISTS"):
        _, rows = conn.response(field)
        if not rows or len(rows) != 1 or not isinstance(rows[0], bytes) or not rows[0].isdigit():
            return None
        stamp.append(rows[0])
    return tuple(stamp)


def _watch(client, folder, stop, subscribed, push_only, checked):
    """IDLE first. Some Yahoo sessions accept IDLE but skip notifications."""
    conn = client.connection
    stamp = None if push_only else _counters(conn)
    if stamp is None:
        return _idle(conn, stop, subscribed)
    deadline = time.monotonic() + _RENEW
    while not stop.is_set():
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            break
        reason = _idle(conn, stop, subscribed, min(_COUNTER_INTERVAL, remaining))
        if reason != "renew" or stop.is_set():
            return reason
        if time.monotonic() >= deadline - 1:
            break
        client._select(folder)
        checked()
        if _counters(conn) != stamp:
            return "counter_change"
    return "renew"


def run_loop(identity, folder, interval, bodies, report, stop, *, iterations=None,
             push_only=False, poll_only=False):
    """Pin the account and folder. Reconcile immediately on every new connection."""
    if folder.strip().casefold() in ("all", "unknown"):
        raise MailError("Choose one IMAP folder to watch.", code="invalid_folder")
    if push_only and poll_only:
        raise MailError("Choose either IMAP IDLE or polling.", code="invalid_mode")
    count = retries = pushes = polls = connections = renewals = counter_checks = 0
    while not stop.is_set():
        try:
            with closing(connect()) as db, mail_provider.open_imap(db, identity) as client:
                if not client._folders:
                    client.folders()
                folder = client.cache.resolve_folder(folder)
                conn = client.connection
                streaming = not poll_only and _advertised(conn)
                trigger = "baseline"
                retry_idle = time.monotonic() + 300
                opened = time.monotonic()
                if not streaming and push_only:
                    raise MailError("This server does not advertise IMAP IDLE.", code="stream_unavailable")

                announced = False

                def checked():
                    nonlocal counter_checks
                    counter_checks += 1

                def subscribed():
                    nonlocal connections, announced
                    if not announced:
                        announced = True
                        connections += 1
                        report(dict(provider="yahoo", mode="streaming", trigger="subscribed",
                                    connections=connections))

                while not stop.is_set():
                    result = refresh(client, folder, bodies)
                    count += 1
                    mode = ("connecting" if trigger == "baseline" else "streaming") if streaming else "polling"
                    report(dict(provider="yahoo", mode=mode, iteration=count, trigger=trigger, pushes=pushes,
                                polls=polls, renewals=renewals, counter_checks=counter_checks,
                                connections=connections, **result))
                    if trigger != "baseline" or time.monotonic() - opened >= 60:
                        retries = 0
                    if stop.is_set() or (iterations and count >= iterations):
                        return
                    if streaming:
                        trigger = _watch(client, folder, stop, subscribed, push_only, checked)
                        if trigger == "notification":
                            pushes += 1
                        elif trigger == "renew":
                            renewals += 1
                        if trigger != "unavailable":
                            continue
                        if push_only:
                            raise MailError("IMAP IDLE was declined.", code="stream_unavailable")
                        streaming = False
                        retry_idle = time.monotonic() + 300
                        report(dict(mode="polling", transition="stream_unavailable"))
                    if stop.wait(max(1, interval)):
                        return
                    if time.monotonic() >= retry_idle:
                        break
                    polls += 1
                    trigger = "poll"
        except MailError as exc:
            if exc.code not in _TRANSIENT:
                raise
            retries += 1
            delay = min(60, 2 ** min(6, retries))
            report(dict(mode="reconnecting", error=exc.code, retry_in=delay, iteration=count,
                        last_disconnect=exc.code, disconnected_at=time.time()))
            if iterations and retries >= 3:
                raise
            stop.wait(delay)


# A persistent UID queue avoids offsets moving under a concurrent arrival or
# expunge. Restart and UIDVALIDITY changes drop the queue, never user mail.
def _schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS imap_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, scope TEXT,
            since TEXT, until_day TEXT, summaries INTEGER, attachments INTEGER,
            epoch INTEGER, through INTEGER DEFAULT 0, scanning INTEGER DEFAULT 1,
            pages INTEGER DEFAULT 0,
            UNIQUE(account,scope,since,until_day,summaries,attachments)
        )""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS imap_history_items (
            job INTEGER REFERENCES imap_history(id) ON DELETE CASCADE,
            uid INTEGER, state TEXT DEFAULT 'pending', PRIMARY KEY(job,uid)
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS imap_queue ON imap_history_items(job,state,uid)")


def _dates(config):
    try:
        after = date.fromisoformat(config["after"]) if config.get("after") else None
        before = date.fromisoformat(config["before"]) if config.get("before") else None
        if config.get("days"):
            after = date.fromisoformat(config["start"]) - timedelta(days=config["days"] - 1)
        if after and before and after >= before:
            raise ValueError()
    except (ValueError, TypeError, KeyError, OverflowError):
        raise MailError("Enter a valid date range using YYYY-MM-DD.", code="invalid_arguments") from None
    return str(after or ""), str(before or "")


def _key(box, scope, config):
    summaries = config.get("summaries_only", False)
    files = config.get("attachments", False)
    if summaries and files:
        raise MailError("Attachment caching requires full messages.", code="invalid_arguments")
    return box.account, scope, *_dates(config), int(summaries), int(files)


def _job(db, key):
    return db.execute("""
        SELECT * FROM imap_history WHERE account=? AND scope=? AND since=? AND until_day=?
        AND summaries=? AND attachments=?""", key).fetchone()


def progress(box, folder, config):
    """Local-only report. No login, mailbox request, or schema upgrade."""
    after, before = _dates(config)
    result = dict(folder=folder, after=after or None, before=before or None, state="not_started",
                  summaries_only=bool(config.get("summaries_only")), messages=0, bodies=0, missing=0,
                  pages=0, pending=0, mailbox_verified=False)
    db = box.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='imap_history'").fetchone():
        return result
    try:
        scope = box.resolve_folder(folder)
    except MailError as exc:
        if exc.code == "folder_not_discovered":
            return result
        raise
    job = _job(db, _key(box, scope, config))
    if not job:
        return result
    counts = dict(db.execute("SELECT state,count(*) FROM imap_history_items WHERE job=? GROUP BY state",
                             (job["id"],)))
    result.update(pages=job["pages"], messages=sum(counts.values()), bodies=counts.get("saved", 0),
                  pending=counts.get("pending", 0), missing=counts.get("missing", 0))
    result["state"] = ("scanning" if job["scanning"] else "downloading" if result["pending"] else
                       "missing_messages" if result["missing"] else
                       "summaries_scanned" if job["summaries"] else "finished")
    return result


def _day(raw):
    # The IMAP date syntax always uses English abbreviations, regardless of locale.
    value = date.fromisoformat(raw)
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[value.month - 1]
    return f"{value.day:02}-{month}-{value.year:04}"


def _scan(client, job, count):
    conn = client.connection
    _, next_uid = conn.response("UIDNEXT")
    high = _number(next_uid[0]) - 1 if next_uid and next_uid[0] is not None else None
    low = job["through"] + 1
    # Limit the result line well below imaplib's maximum on large folders.
    top = min(high, low + 49999) if high is not None and count > 50000 else high
    if not job["scanning"] and high is not None and high < low:
        return
    uids = set()
    if count and (top is None or top >= low):
        terms = ["UID", f"{low}:{top if top is not None else '*'}"]
        if job["since"]:
            terms.extend(("SINCE", _day(job["since"])))
        if job["until_day"]:
            terms.extend(("BEFORE", _day(job["until_day"])))
        rows = _data(conn.uid("SEARCH", *terms))
        if len(rows) != 1 or not isinstance(rows[0], bytes):
            raise _invalid()
        uids = {_number(n) for n in rows[0].split()}
        if top is not None and any(not low <= uid <= top for uid in uids):
            raise _invalid()
        # With a '*' range, a low endpoint above the last UID still matches it.
        uids = {uid for uid in uids if uid >= low}
    through = max(uids, default=low-1) if top is None else max(low-1, top if count else high)
    scanning = high is not None and through < high
    with client.cache.db as db:
        changed = db.execute("""
            UPDATE imap_history SET through=?, scanning=?, pages=pages+1
            WHERE id=? AND pages=?""", (through, scanning, job["id"], job["pages"]))
        if changed.rowcount != 1:
            raise MailError("Another sync changed the history job.", code="history_changed")
        db.executemany("INSERT OR IGNORE INTO imap_history_items(job,uid) VALUES(?,?)",
                       ((job["id"], uid) for uid in uids))


def _headers(client, meta, epoch, uids):
    fields = f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS {_HEADERS}]<0.32768>)"
    rows = _data(client.connection.uid("FETCH", ",".join(map(str, uids)), fields))
    ids = {}
    with client.cache.db:
        for record in _records(rows):
            uid = record[1]
            if uid not in uids or uid in ids:
                raise _invalid()
            ids[uid] = client._store(meta, epoch, record)
    return ids


def _save(client, meta, epoch, uid, local, files):
    """Fetch by the selected UID, never by a local ID rebound by a concurrent move."""
    expected = f"{meta['folder_id']}:{epoch}:{uid}"
    try:
        msg = client.cache.read(local)
        if (msg.get("id") != expected or client.cache._row(local)["remote_id"] != expected
                or msg.get("size", 0) > MAX_MESSAGE):
            return "missing"
        if isinstance(msg.get("body"), str) and (not files or (
                "attachments" in msg and all(f.get("cached") for f in msg["attachments"]))):
            return "saved"
        record = client._fetch_one(uid, full=True)
        with client.cache.db as db:
            db.execute("BEGIN IMMEDIATE")
            if client.cache._row(local)["remote_id"] != expected:
                return "missing"
            if client._store(meta, epoch, record, full=True) != local:
                raise _invalid()
            if files:
                for key, data in client._parts.items():
                    client.cache._save_file(local, key, data)
        return "saved"
    except MailError as exc:
        if exc.code not in {"message_too_large", "message_not_found", "invalid_message"}:
            raise
        return "missing"


def _recent(client, scope, ids, files, stop=None, limit=None):
    meta, epoch, _ = client._select(scope)
    requests = 0
    for local in ids:
        if stop and stop.is_set():
            break
        try:
            msg = client.cache.read(local)
        except MailError as exc:
            if exc.code == "message_not_found":
                continue
            raise
        if msg.get("folder_id") != scope:
            continue
        if "body" not in msg or (files and ("attachments" not in msg or
                                           any(not f.get("cached") for f in msg["attachments"]))):
            uid = _number(msg["id"].rsplit(":", 1)[-1].encode())
            if _save(client, meta, epoch, uid, local, files) == "saved":
                requests += 1
            if requests == limit:
                break
    return requests


def history(client, folder, config, stop, *, batch=4, restart=False):
    """One bounded batch of a restartable, mailbox- and epoch-bound download."""
    if type(batch) is not int or not 1 <= batch <= 100:
        raise MailError("Choose a batch size from 1 to 100.", code="invalid_page")
    box = client.cache
    if stop.is_set():
        return progress(box, folder, config), False
    meta, epoch, count = client._select(folder)
    key = _key(box, meta["folder_id"], config)
    with box.db as db:
        _schema(db)
        db.execute("BEGIN IMMEDIATE")
        job = _job(db, key)
        if job and (restart or job["epoch"] != epoch):
            db.execute("DELETE FROM imap_history WHERE id=?", (job["id"],))
            job = None
        if not job:
            db.execute("""
                INSERT INTO imap_history(account,scope,since,until_day,summaries,attachments,epoch)
                VALUES(?,?,?,?,?,?,?)""", (*key, epoch))
            job = _job(db, key)
    _scan(client, job, count)
    uids = [r[0] for r in db.execute("""
        SELECT uid FROM imap_history_items WHERE job=? AND state='pending'
        ORDER BY uid DESC LIMIT ?""", (job["id"], batch))]
    if uids and not stop.is_set():
        ids = _headers(client, meta, epoch, uids)
        for uid in uids:
            if stop.is_set():
                break
            local = ids.get(uid)
            state = "missing"
            if local:
                state = "summary" if job["summaries"] else _save(client, meta, epoch, uid, local, job["attachments"])
            with db:
                db.execute("UPDATE imap_history_items SET state=? WHERE job=? AND uid=? AND state='pending'",
                           (state, job["id"], uid))
    result = progress(box, folder, config)
    return result, not stop.is_set() and result["state"] in ("scanning", "downloading")


def step(client, folder, config, stop):
    """Prioritize the newest window without starving older history."""
    if not client._folders:
        client.folders()
    box = client.cache
    scope = box.resolve_folder(folder)
    window = box.db.execute("SELECT versions FROM sync_windows WHERE account=? AND scope=?",
                            (box.account, scope)).fetchone()
    ids = map(int, json.loads(window[0])) if window else []
    requests = _recent(client, scope, ids, config["attachments"], stop, limit=4)
    result, busy = history(client, scope, config, stop)
    result["folder"] = folder
    return result, busy or requests >= 4


def maintain(identity, config, report, stop, wake):
    """Reuse a second connection for active batches. Close it when caught up."""
    due = {folder: 0 for folder in config["folders"]}
    bound, next_check, progress_by_folder, errors, checked = {}, {}, {}, {}, {}

    def next_folder():
        if wake.is_set():
            wake.clear()
            due["inbox"] = 0
        return min(due, key=due.get)

    while not stop.is_set():
        folder = next_folder()
        delay = due[folder] - time.monotonic()
        if delay > 0:
            wake.wait(min(delay, 1))
            continue
        try:
            with closing(connect()) as db, mail_provider.open_imap(db, identity) as client:
                client.folders()
                while not stop.is_set():
                    folder = next_folder()
                    delay = due[folder] - time.monotonic()
                    if delay > 2:
                        break
                    if delay > 0:
                        wake.wait(delay)
                        continue
                    scope = client.cache.resolve_folder(bound.get(folder, folder))
                    bound[folder] = scope
                    if folder != "inbox" and time.monotonic() >= next_check.get(folder, 0):
                        refresh(client, scope)
                        checked[folder] = time.time()
                        next_check[folder] = time.monotonic() + 90
                    result, busy = step(client, scope, config, stop)
                    progress_by_folder[folder] = dict(result, folder=folder)
                    errors.pop(folder, None)
                    # The IDLE listener wakes us after each Inbox reconciliation.
                    due[folder] = next_check.get(folder, float("inf"))
                    if busy:
                        due[folder] = min(due[folder], time.monotonic() + 2)
                    report(dict(history=dict(progress_by_folder), background_error=dict(errors),
                                folder_checked=dict(checked)))
        except MailError as exc:
            if exc.code in ("login_required", "invalid_session", "account_changed", "tls_failed"):
                raise
            errors[folder] = exc.code
            due[folder] = time.monotonic() + 60
            report(dict(history=dict(progress_by_folder), background_error=dict(errors),
                        folder_checked=dict(checked)))
