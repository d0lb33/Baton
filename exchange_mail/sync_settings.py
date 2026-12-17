"""One user-approved background job per mailbox, shared by all local apps."""
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from . import MailError, agents, auth, imap_account, managed, profiles, storage, sync_report, sync_service
from .cache import Mailbox, connect, hx_account
from .installation import LauncherWatch, desktop_bin


def _identity():
    if imap_account.configured():
        return imap_account.load()["identity"]
    return hx_account(auth.session()["account"])


def _path():
    return auth.STATE / "sync-settings.enc"


def settings(identity):
    path = _path()
    config = storage.read_json(path) if path.exists() else {}
    if config.get("identity") != identity:
        return {}
    return config


def _label():
    # Keep addresses, aliases, mail and credentials out of the launchd plist.
    return "com.d0lb33.exchange-mail." + sha256(str(auth.STATE.resolve()).encode()).hexdigest()[:24]


def _plist():
    return Path.home() / "Library/LaunchAgents" / (_label() + ".plist")


def _job():
    marker = Path(sys.prefix) / "homebrew-install"
    checkout = Path(__file__).resolve().parents[1] / "mail"
    if desktop_bin():
        command = [str(desktop_bin() / "exchange-mail")]
    elif marker.is_file():
        command = [str(Path(marker.read_text().strip()).with_name("exchange-mail"))]
    elif checkout.is_file():
        command = [str(checkout)]
    else:
        command = [sys.executable, "-I", "-m", "mail_cli"]
    job = dict(Label=_label(), ProgramArguments=[*command, "sync-worker", _label()],
               RunAtLoad=True, KeepAlive={"SuccessfulExit": False}, ThrottleInterval=60,
               ProcessType="Background", Umask=0o077)
    if os.getenv("EXCHANGE_MAIL_STATE_DIR"):
        job["EnvironmentVariables"] = {"EXCHANGE_MAIL_STATE_DIR": os.environ["EXCHANGE_MAIL_STATE_DIR"]}
    return job


def _launchctl(*args):
    try:
        # An in-place restart may wait through the LaunchAgent's 60s throttle.
        timeout = 95 if args[0] == "kickstart" else 20
        return subprocess.run(["/bin/launchctl", *args], capture_output=True, timeout=timeout).returncode
    except (OSError, subprocess.TimeoutExpired):
        raise MailError("Cannot contact launchd. Review sync-settings from this Mac's desktop.",
                        code="launchd_unavailable") from None


def _unload(path):
    if path.is_symlink():
        raise MailError("Refusing a linked LaunchAgent.", code="unsafe_cache")
    if path.exists():
        if plistlib.loads(path.read_bytes()).get("Label") != _label():
            raise MailError("Unexpected LaunchAgent configuration.", code="sync_conflict")
        target = f"gui/{os.getuid()}/{_label()}"
        if _launchctl("bootout", target) and not _launchctl("print", target):
            raise MailError("Could not stop the LaunchAgent. Check sync status.", code="sync_stop_failed")
        path.unlink()


def installed_jobs():
    """Snapshot eligible job paths before the MCP worker begins serving clients."""
    jobs = []
    if sys.platform != "darwin" or not (Path(sys.prefix) / "homebrew-install").is_file():
        return jobs
    try:
        labels = profiles.inventory()
    except OSError:
        return jobs
    for profile in labels:
        try:
            with profiles.select(profile):
                if _path().is_file() and _plist().is_file():
                    jobs.append((auth.STATE, _plist(), _job()))
        except (OSError, MailError, ValueError):
            continue
    return jobs


def reload_legacy(jobs):
    """Hand off active pre-watcher Homebrew jobs once. Never bootstrap a stopped job."""
    for root, path, job in jobs:
        try:
            if path.is_symlink() or plistlib.loads(path.read_bytes()) != job:
                continue
            label = job["Label"]
            target = f"gui/{os.getuid()}/{label}"
            result = subprocess.run(["/bin/launchctl", "print", target], capture_output=True,
                                    timeout=5, text=True)
            if result.returncode:
                continue
            lines = [line.strip() for line in result.stdout.splitlines()]
            command = job["ProgramArguments"][0]
            if "state = running" not in lines or f"program = {command}" not in lines:
                continue
            start = lines.index("arguments = {") + 1
            if lines[start:start+4] != [command, "sync-worker", label, "}"]:
                continue
            # 0.6.0 did not store a version. Require the same running PID
            # in launchd and encrypted local status, including for older jobs.
            state = sync_service._read(root / "sync-status.json")
            if (not state.get("running") or state.get("version") not in (None, "0.6.0", "0.6.1")
                    or f"pid = {state.get('pid')}" not in lines or not state.get("instance")
                    or sync_service._read(root / "sync-stop.json").get("instance") == state["instance"]):
                continue
            _launchctl("kickstart", "-k", target)
        except (OSError, MailError, ValueError, subprocess.TimeoutExpired, plistlib.InvalidFileException):
            # An unavailable mailbox must never block MCP or the other jobs.
            continue


def restart():
    """Restart the saved LaunchAgent without changing the date anchor or scope."""
    identity = _identity()
    path = _plist()
    if not settings(identity) or not path.exists():
        raise MailError("No automatic sync job for this mailbox. Run exchange-mail sync-settings.",
                        code="sync_not_configured")
    if path.is_symlink() or plistlib.loads(path.read_bytes()) != _job():
        raise MailError("The login job differs from this installation. Review sync-settings.",
                        code="sync_conflict")
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{_label()}"
    if _launchctl("print", target):
        failed = _launchctl("bootstrap", domain, str(path))
    else:
        failed = _launchctl("kickstart", "-k", target)
    if failed:
        raise MailError("Could not restart the saved login job. Check daemon status.", code="sync_start_failed")
    return {"restart_requested": True, "account": profiles.active}


def apply(identity, config):
    if sys.platform != "darwin":
        raise MailError("Automatic background sync requires a Mac.", code="invalid_mode")
    if _identity() != identity:
        raise MailError("Mailbox changed. Review sync again.", code="account_changed")
    path = _plist()
    if config and path.is_file() and not path.is_symlink() and plistlib.loads(path.read_bytes()) == _job():
        # Keep the loaded job registered while changing mailbox preferences.
        # Bootout followed immediately by bootstrap races launchd teardown.
        target = f"gui/{os.getuid()}/{_label()}"
        previous = settings(identity)
        if previous and not _launchctl("print", target):
            storage.write_json(_path(), dict(config, identity=identity))
            try:
                if _launchctl("kickstart", "-k", target):
                    raise MailError("Could not restart background sync. Check daemon status.",
                                    code="sync_start_failed")
            except BaseException:
                storage.write_json(_path(), previous)
                raise
            return
    _unload(path)
    if sync_service.status(auth.STATE).get("running"):
        sync_service.control("stop", "live", "inbox", 30, False)
    _path().unlink(missing_ok=True)
    if not config:
        return
    job = _job()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    storage.write_json(_path(), dict(config, identity=identity))
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            try:
                plistlib.dump(job, tmp)
                tmp.flush()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        if _launchctl("bootstrap", f"gui/{os.getuid()}", str(path)):
            raise MailError("Could not start background sync. Check Login Items and run sync-settings again.",
                            code="sync_start_failed")
    except BaseException:
        _path().unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        raise


def disable_if_configured():
    if _path().exists() or _plist().exists():
        _unload(_plist())
        _path().unlink(missing_ok=True)
        if sync_service.status(auth.STATE).get("running"):
            sync_service.control("stop", "live", "inbox", 30, False)


def describe(identity):
    config = settings(identity)
    info = {k: config[k] for k in ("mode", "days", "folders", "attachments") if k in config}
    return info or {"mode": "on_demand"}


def review(identity):
    from .agents import _ask
    try:
        current, address = managed.current()
        if current != identity:
            raise MailError("Mailbox changed. Review sync again.", code="account_changed")
        old = settings(identity)
        if old:
            print(f"Current sync · {old['mode']} · {', '.join(old['folders'])} · "
                  f"{old['days'] or 'all'} days · attachments {'automatic' if old['attachments'] else 'on demand'}")
        print(f"Sync for {profiles.active} · {address or 'signed in'} across all apps")
        if identity.startswith("imap-account:"):
            print("Baton watches Inbox using IMAP IDLE or polling. Additional folders refresh periodically.")
        print("  1  On demand only\n  2  Background Inbox with message bodies\n"
              "  3  Extended background sync with additional folders")
        default = {"inbox": "2", "extended": "3"}.get(old.get("mode"), "2" if not old else "1")
        mode = _ask(f"Sync mode [{default}]", ("", "1", "2", "3")) or default
        config = {}
        if mode != "1":
            folders = ["inbox"]
            if mode == "3":
                extras = old["folders"][1:] if old.get("mode") == "extended" else ["sentitems", "drafts", "Archive"]
                print("Additional folders, separated by commas. Use Sent Items, Drafts, Archive, paths or folder IDs.")
                answer = input(f"Folders [{', '.join(extras)}] ").strip()
                if answer:
                    extras = [s.strip() for s in answer.split(",")]
                for folder in extras:
                    if (not folder or not folder.isprintable() or len(folder) > 1024
                            or folder.casefold() in ("unknown", "all")):
                        raise MailError("Enter individual folder names, paths or IDs.", code="invalid_folder")
                    if folder.casefold() not in {f.casefold() for f in folders}:
                        folders.append(folder)
            print("  1  Last 7 days\n  2  Last 30 days\n  3  Last 90 days\n  4  Last year\n  5  All history")
            days = [7, 30, 90, 365, None]
            default = str(days.index(old.get("days", 30)) + 1)
            depth = _ask(f"History to fetch [{default}]", ("", "1", "2", "3", "4", "5")) or default
            default = old.get("attachments", False)
            files = _ask("Automatically cache attachments in encrypted storage? " +
                         ("[Y/n]" if default else "[y/N]"), ("", "y", "yes", "n", "no"))
            config = dict(mode="inbox" if mode == "2" else "extended", folders=folders,
                          days=days[int(depth)-1], attachments=files.startswith("y") if files else default,
                          start=datetime.now(timezone.utc).date().isoformat())
            history = f"{config['days']} days" if config["days"] else "all available history"
            print(f"Start at login and sync {', '.join(folders)}. Fetch {history} plus the recent window. "
                  f"Attachments {'automatic' if config['attachments'] else 'on demand'}.")
            print("Background sync runs even with apps closed and can use substantial network and disk space.")
        elif not old and not _plist().exists() and not sync_service.status(auth.STATE).get("running"):
            print("Using on-demand reads.")
            return
        else:
            print("Stop background sync and remove automatic startup. Existing cached mail is retained.")
        if _ask("Apply these sync settings? [y/N]", ("", "y", "yes", "n", "no")) not in ("y", "yes"):
            print("Sync settings unchanged.")
            return
        apply(identity, config)
        print(f"Background sync requested. Check with exchange-mail --account {profiles.active} daemon status"
              if config else "Background sync disabled.")
    except EOFError:
        print("Sync settings unchanged.")


def choose(selector=None):
    rows = managed.accounts()
    if selector:
        row = managed.resolve(rows, selector)
    else:
        if not rows:
            print("No connected mailboxes. Run exchange-mail setup first.")
            return
        for i, item in enumerate(rows, 1):
            print(f"  {i}  {item['account']} · {item['address'] or item['status']}")
        choice = agents._ask("Select a mailbox or Enter to cancel.", ["", *map(str, range(1, len(rows)+1))])
        if not choice:
            return
        row = rows[int(choice)-1]
    if row["status"] != "connected":
        raise MailError("Reconnect the mailbox first.", code="login_required")
    with profiles.select(row["account"]):
        review(row["identity"])


def run(label):
    for profile in profiles.inventory():
        with profiles.select(profile):
            if _label() != label:
                continue
            identity = _identity()
            config = settings(identity)
            if not config:
                return
            # Save the opt path before Homebrew can remove the original keg.
            # Manual daemons and development checkouts have no Homebrew watcher.
            prefix = Path(sys.prefix)
            watch = None
            if desktop_bin() or (prefix / "homebrew-install").is_file():
                command = _job()["ProgramArguments"]
                watch = LauncherWatch(command[0], original=command[0] if desktop_bin() else prefix / "bin/exchange-mail")
            worker = dict(provider="live", account=identity, folder="inbox", interval=30,
                          bodies=False, push_only=False, instance=uuid4().hex, background=config)
            if sync_service.worker(worker, watch=watch) == "reload" and watch:
                # Reopen the original job by label under the new interpreter.
                # Configuration, identity and history are reread from disk.
                os.execv(command[0], command)


def _state(identity):
    state = sync_service.status(auth.STATE)
    if state.get("identity", identity) != identity:
        return {"running": False, "mode": "stopped", "error": "account_changed"}
    return state


def health(identity):
    """Use only the profile's small status files. No Exchange or mailbox scan."""
    try:
        if not _path().exists() and not (auth.STATE / "sync-status.json").exists():
            return dict(state="on_demand", stale=False)
        config = describe(identity)
        state = _state(identity)
        return sync_report.health(config, state, time.time())
    except (MailError, OSError, ValueError, KeyError, TypeError):
        return dict(state="unavailable", stale=True)


def diagnostics():
    rows = []
    for label in profiles.inventory():
        try:
            with profiles.select(label):
                if not _path().exists() and not (auth.STATE / "sync-status.json").exists():
                    info = dict(state="on_demand", stale=False)
                else:
                    info = health(_identity())
        except (MailError, OSError, ValueError, KeyError):
            info = dict(state="unavailable", stale=True)
        rows.append(dict(account=label, **info))
    return rows


def status(identity, *, cli=False, include_totals=True, db=None):
    state = _state(identity)
    now = time.time()
    config = describe(identity) if identity else {"mode": "on_demand"}
    worker = {k: state[k] for k in ("running", "mode", "checked_at", "error", "pushes", "polls", "renewals", "counter_checks",
                                    "history", "background_error", "retry_in", "interval", "folder",
                                    "connections", "started", "push_only", "version", "folder_checked",
                                    "last_disconnect", "disconnected_at") if k in state}
    imap = bool(identity and identity.startswith("imap-account:"))
    if imap:
        worker["provider"] = imap_account.provider_name()
    if config["mode"] == "on_demand" and "bodies" in state:
        worker["bodies"] = state["bodies"]
    report = dict(settings=config, start_at_login=_plist().is_file(), worker=worker, folders=[])
    if identity:
        folders = config.get("folders", [worker.get("folder", "inbox")] if worker.get("running") else [])
        own = db is None
        with (closing(connect()) if own else nullcontext(db)) as db:
            if imap:
                from .imap_client import ImapMailbox
                box = ImapMailbox(db, identity, provider=worker["provider"])
            else:
                box = Mailbox(db, identity)
            if own:
                db.execute("BEGIN")
            report["folders"] = [sync_report.progress(box, folder, now) for folder in folders]
            if include_totals:
                # Plain Terminal output needs only the recent windows. Avoid scanning all history.
                size = db.execute("""
                    SELECT coalesce(sum(length(CAST(summary AS BLOB))+coalesce(length(CAST(details AS BLOB)),0)),0)
                      FROM messages WHERE account=?
                """, (identity,)).fetchone()[0]
                size += db.execute("""SELECT coalesce(sum(length(content)),0) FROM files
                                      JOIN messages ON messages.id=files.message WHERE account=?""", (identity,)).fetchone()[0]
                windows = sync_service.checkpoints(box)
                for window in windows["windows"]:
                    window["age_seconds"] = max(0, int(now - window["checked_at"]))
                report.update(coverage=windows, cache=dict(box.status(), payload_bytes=size))
    report["health"] = sync_report.health(config, worker, now)
    report["display"] = sync_report.display(report, now)
    if cli:
        # Preserve the original flat daemon status fields for JSON consumers.
        report.update({k: v for k, v in state.items() if k not in ("instance", "identity")})
    return report
