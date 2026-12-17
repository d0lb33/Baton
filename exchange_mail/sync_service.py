"""User-started, read-only sync worker. No credentials or message text in control files."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from uuid import uuid4

from . import MailError, __version__, auth, imap_account, imap_providers, profiles, read_cache, storage
from .cache import connect
from .hx_session import open_session


# These retries are confined to the read-only watcher. Reject the entire bad
# reply, drop its session, then compare a fresh window with the durable cursor.
_RECONNECT = {"hx_network_error", "hx_http_error", "hx_channel_error", "hx_reply_mismatch"}
# A restart cannot fix a changed identity, revoked login or invalid configuration.
_NEEDS_ACTION = {"login_required", "account_changed", "invalid_session", "invalid_folder",
                 "invalid_account", "unsupported_hx_operation", "invalid_mode", "unsafe_cache",
                 "invalid_cache", "cache_key_unavailable", "keychain_unavailable",
                 "hx_app_required", "hx_policy_required", "hx_access_denied", "hx_session_unavailable"}


def record(client, folder, bodies=False):
    """Compare the confirmed window to the last checkpoint, including across restarts."""
    box = client.cache
    scope = box.resolve_folder(folder)
    versions = client.summary_versions(scope)
    return record_window(client, scope, versions, bodies, client.confirmed_moves, client.page_limit or 0)


def record_window(client, scope, versions, bodies, confirmed_moves, requested):
    """Both providers use the same durable cursor and read-state event log."""
    box = client.cache
    current = {str(k): [v.hex(), None] for k, v in versions.items()}
    now = time.time()
    with box.db as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT versions FROM sync_windows WHERE account=? AND scope=?",
                           (box.account, scope)).fetchone()
        for local, state in db.execute("""
                SELECT id,json_extract(summary,'$.is_read') FROM messages
                WHERE account=? AND id IN (SELECT key FROM json_each(?))
                """, (box.account, json.dumps(current))):
            current[str(local)][1] = state
        old = json.loads(prior[0]) if prior else {}
        # Older checkpoints only stored the digest.
        old = {k: [v, None] if isinstance(v, str) else v for k, v in old.items()}
        delta = {"entered": current.keys() - old.keys() if prior else set(),
                 "changed": {k for k in current.keys() & old.keys() if current[k][0] != old[k][0]},
                 "left_window": old.keys() - current.keys()}
        if delta["left_window"]:
            db.executemany("DELETE FROM recent_details WHERE message=? AND message IN "
                           "(SELECT id FROM messages WHERE account=?)",
                           ((int(local), box.account) for local in delta["left_window"]))
        if any(delta.values()):
            # A complete cached query can go stale even when the matching
            # message has left this window and its old row remains on disk.
            db.execute("DELETE FROM hx_query_results WHERE account=?", (box.account,))
        db.execute("INSERT OR REPLACE INTO sync_windows VALUES(?,?,?,?)",
                   (box.account, scope, json.dumps(current), now))
        for kind, ids in delta.items():
            for local in sorted(map(int, ids)):
                seq = db.execute("INSERT INTO sync_changes(account,scope,observed,kind,local_id) VALUES(?,?,?,?,?)",
                                 (box.account, scope, now, kind, local)).lastrowid
                before = old.get(str(local), (None, None))[1]
                after = current.get(str(local), (None, None))[1]
                destination = confirmed_moves.get(local) if kind == "left_window" else None
                if destination or (after is not None and before != after):
                    db.execute("INSERT INTO sync_change_details VALUES(?,?,?,?)",
                               (seq, before, after, destination))
        sequence = db.execute("SELECT max(seq) FROM sync_changes WHERE account=?", (box.account,)).fetchone()[0]
    read_cache.remember_window(box, scope, versions, requested=requested)
    reads = 0
    if bodies:
        for local in versions:
            if "body" not in box.read(local):
                client.read(local)
                reads += 1
    return dict(checked_at=now, baseline=not prior, messages=len(current), latest=sequence or 0,
                body_requests=reads, **{k: len(v) for k, v in delta.items()})


def checkpoints(box):
    """Mailbox-local high water mark and recent checks without opening a network session."""
    latest = box.db.execute("SELECT coalesce(max(seq),0) FROM sync_changes WHERE account=?",
                            (box.account,)).fetchone()[0]
    rows = box.db.execute("""
        SELECT scope, checked_at FROM sync_windows WHERE account=? ORDER BY checked_at DESC LIMIT 20
    """, (box.account,))
    return {"latest": latest, "windows": [dict(row) for row in rows]}


def changes(box, after=0, limit=100):
    if type(after) is not int or not 0 <= after < 2**63 or type(limit) is not int or not 1 <= limit <= 500:
        raise MailError("Use a nonnegative cursor and limit of 1–500.", code="invalid_page")
    rows = box.db.execute("""
        SELECT seq,scope,observed,kind,nullif(local_id,0) AS local_id,
               previous_read,current_read,destination FROM sync_changes
        LEFT JOIN sync_change_details USING(seq)
        WHERE account=? AND seq>? ORDER BY seq LIMIT ?
    """, (box.account, after, limit+1)).fetchall()
    result = []
    for row in rows[:limit]:
        event = {k: row[k] for k in ("seq", "scope", "observed", "kind", "local_id")}
        if row["current_read"] is not None:
            event["is_read"] = bool(row["current_read"])
            if row["previous_read"] is not None:
                event["was_read"] = bool(row["previous_read"])
        if row["destination"]:
            event["to_folder_id"] = row["destination"]
        result.append(event)
    return dict(events=result, next_cursor=result[-1]["seq"] if result else after, more=len(rows)>limit)


def run_loop(provider, folder, interval, bodies, report, stop, *, iterations=None, account=None,
             push_only=False, poll_only=False):
    """Reconnect with backoff and always reconcile after reconnecting."""
    if account is None and provider in ("live", *imap_providers.PROVIDERS):
        if imap_account.configured():
            account = imap_account.load()["identity"]
    if provider in imap_providers.PROVIDERS and not (account or "").startswith("imap-account:"):
        raise MailError("Choose a named IMAP profile.", code="invalid_account")
    if account and account.startswith("imap-account:"):
        from .imap_sync import run_loop as imap_loop
        return imap_loop(account, folder, interval, bodies, report, stop,
                         iterations=iterations, push_only=push_only, poll_only=poll_only)
    count = retries = pushes = polls = connections = 0
    next_stream = 0
    if push_only and folder.strip().casefold() in ("all", "unknown"):
        raise MailError("Push requires one folder.", code="invalid_folder")
    while not stop.is_set():
        try:
            with closing(connect()) as db, open_session(db, provider, expected_account=account,
                    folder=folder, watching=True) as client:
                account = client.cache.account
                # Keep following the same folder if the display name changes.
                folder = client.cache.resolve_folder(folder)
                can_stream = folder.casefold() not in ("all", "unknown")
                streaming = time.monotonic() >= next_stream and can_stream
                mode = "connecting" if streaming else "polling"
                stream = None
                trigger = "baseline"
                opened = started = time.monotonic()
                while not stop.is_set():
                    result = record(client, folder, bodies)
                    count += 1
                    report(dict(mode=mode, iteration=count, trigger=trigger, pushes=pushes,
                                polls=polls, connections=connections, **result))
                    if trigger in ("poll", "notification") or time.monotonic() - opened >= 60:
                        retries = 0
                    if iterations and count >= iterations:
                        return
                    if streaming:
                        try:
                            if stream is None:
                                stream = client.notifications()
                            event = next(stream)
                            if mode == "connecting":
                                if event != "0.44":
                                    raise MailError("Missing stream confirmation.", code="hx_reply_mismatch")
                                connections += 1
                                trigger = "subscribed"
                            else:
                                pushes += 1
                                trigger = "notification"
                            mode = "streaming"
                        except (StopIteration, MailError) as exc:
                            if isinstance(exc, MailError) and exc.code not in (
                                    "stream_unavailable", "hx_network_error", "hx_http_error"):
                                raise
                            if mode == "streaming" or push_only:
                                # Reopen promptly on EOF or a broken established
                                # stream. Reconcile any missed changes on entry.
                                if isinstance(exc, MailError) and exc.code == "stream_unavailable":
                                    raise
                                raise MailError("Sync stream closed.", code="hx_network_error") from None
                            streaming = False
                            next_stream = time.monotonic() + 300
                            mode = "polling"
                            report(dict(mode=mode, transition="stream_unavailable"))
                    if not streaming:
                        if stop.wait(max(0.1, started + interval - time.monotonic())):
                            return
                        if (can_stream and time.monotonic() >= next_stream
                                or not can_stream and time.monotonic() - opened >= 300):
                            break
                        trigger = "poll"
                        polls += 1
                    if stop.is_set():
                        return
                    # Read the selected window once at subscription time to
                    # close the startup gap, then only on server notifications.
                    started = time.monotonic()
                    client.refresh_window()
        except auth.LoginRequired:
            raise
        except MailError as exc:
            if exc.code not in _RECONNECT:
                raise
            retries += 1
            delay = min(60, 2 ** min(6, retries))
            report(dict(mode="reconnecting", error=exc.code, retry_in=delay, iteration=count,
                        last_disconnect=exc.code, disconnected_at=time.time()))
            if iterations and retries >= 3:
                raise
            stop.wait(delay)


def _write(path, obj):
    if path.name == "sync-status.json":
        return storage.write_json(path, obj)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(obj, tmp)
    os.replace(tmp.name, path)


def _read(path):
    try:
        if path.name == "sync-status.json":
            return storage.read_json(path)
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


@contextmanager
def _lock(root, *, grace=0):
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (root / "sync.lock").open("a") as f:
        deadline = time.monotonic() + grace
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(.05)
        yield True


def status(root):
    with _lock(root) as free:
        state = _read(root / "sync-status.json")
        if free:
            state.update(running=False, mode="stopped")
        return state


def control(action, provider, folder, interval, bodies, *, push_only=False):
    root = auth.STATE
    state = status(root)
    if action == "status":
        return state
    if action == "stop":
        if not state.get("running"):
            return state
        _write(root / "sync-stop.json", {"instance": state["instance"]})
        for _ in range(80):
            time.sleep(.1)
            new = status(root)
            if not new.get("running") or new.get("instance") != state["instance"]:
                return new
        raise MailError("The sync worker has not stopped yet. Check daemon status.", code="stop_pending")
    if state.get("running"):
        raise MailError("Sync is already running. Stop it before changing settings.", code="already_running")
    if imap_account.configured():
        account = imap_account.load()["identity"]
        if folder.strip().casefold() in ("all", "unknown"):
            raise MailError("Choose one IMAP folder to watch.", code="invalid_folder")
        provider = imap_account.provider_name()
    elif provider in imap_providers.PROVIDERS:
        raise MailError("Choose a named IMAP profile.", code="invalid_account")
    else:
        with closing(connect()) as db, open_session(db, provider, initialize=False) as client:
            account = client.cache.account
    instance = uuid4().hex
    config = dict(instance=instance, provider=provider, profile=profiles.active, folder=folder, interval=interval,
                  bodies=bodies, account=account, push_only=push_only)
    # Pass configuration on a private pipe, never credentials or query strings.
    child = subprocess.Popen([sys.executable, "-m", "exchange_mail.sync_service"],
                             cwd=Path(__file__).resolve().parents[1], start_new_session=True,
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child.stdin.write(json.dumps(config).encode())
    child.stdin.close()
    for _ in range(100):
        # Do not compete with the starting child for the exclusive file lock.
        state = _read(root / "sync-status.json")
        if state.get("instance") == instance and state.get("running"):
            return state
        if child.poll() is not None:
            break
        time.sleep(.05)
    raise MailError("Could not start the sync daemon. Check daemon status.", code="daemon_start_failed")


def worker(config, *, watch=None):
    root = auth.STATE
    # A simultaneous status check can briefly own the same file lock.
    with _lock(root, grace=2) as acquired:
        if not acquired:
            return
        account = config.pop("account")
        if account.startswith("imap-account:"):
            config["provider"] = imap_account.provider_name()
        background = config.pop("background", None)
        wake = threading.Event()
        state = dict(**config, identity=account, running=True, pid=os.getpid(), started=time.time(),
                     version=__version__, mode="starting")
        stop = threading.Event()
        interrupted = threading.Event()

        def request_stop(*_):
            interrupted.set()
            stop.set()

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        lock = threading.Lock()

        def report(info):
            with lock:
                if stop.is_set():
                    return
                if "checked_at" in info:
                    wake.set()
                    state.pop("transition", None)
                    state.pop("error", None)
                    state.pop("retry_in", None)
                state.update(info)
                _write(root / "sync-status.json", state)

        failures = []

        def supervise(target, *args, **kwargs):
            # Both long-lived threads must survive. A silent return or crash of
            # the history helper should not leave a falsely healthy push worker.
            try:
                target(*args, **kwargs)
                code = "worker_error"
            except auth.LoginRequired:
                code = "login_required"
            except MailError as exc:
                code = exc.code
            except Exception:
                code = "worker_error"
            with lock:
                if not stop.is_set():
                    failures.append(code)
                    state["error"] = code
                    stop.set()

        def start(target, *args, **kwargs):
            thread = threading.Thread(target=supervise, args=(target, *args), kwargs=kwargs, daemon=True)
            thread.start()
            return thread

        report({})
        thread = start(run_loop, config["provider"], config["folder"], config["interval"],
                       config["bodies"], report, stop, account=account, push_only=config["push_only"])
        if background:
            from .background import maintain
            helper = start(maintain, account, background, report, stop, wake)

        def stop_requested():
            return interrupted.is_set() or _read(root / "sync-stop.json").get("instance") == config["instance"]

        # The listener may be blocked in a long HTTP read. Monitor the local
        # launcher independently so an upgrade never needs new mail to arrive.
        reload_job = False
        next_check = time.monotonic()
        while not stop.wait(.2):
            if stop_requested():
                stop.set()
            elif background and watch and time.monotonic() >= next_check:
                next_check = time.monotonic() + 1
                if watch.changed():
                    with lock:
                        if not stop.is_set():
                            reload_job = True
                            stop.set()
        wake.set()
        thread.join(2)
        if background:
            helper.join(10 if reload_job else 2)
        with lock:
            reload_job = reload_job and not stop_requested()
            mode = "reloading" if reload_job else "stopped"
            _write(root / "sync-status.json", dict(state, mode=mode, running=False))
        if reload_job:
            return "reload"

        # launchd restarts unsuccessful exits. A deliberate stop, including
        # during backoff, must stay stopped regardless of the last error.
        needs_action = _NEEDS_ACTION
        if account.startswith("imap-account:"):
            needs_action = needs_action | {"tls_failed", "account_conflict", "ambiguous_folder",
                                           "folder_not_discovered", "stream_unavailable"}
        if background and any(code not in needs_action for code in failures):
            raise MailError("Background worker failed.", code="worker_error")


if __name__ == "__main__":
    settings = json.load(sys.stdin)
    with profiles.select(settings.pop("profile", profiles.DEFAULT)):
        worker(settings)
