"""One native UI action per child process. Private stdin/stdout, no network listener."""
import base64
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
import io
import json
import sys

from . import MailError, agents, auth, managed, profiles, service, signatures, storage
from . import background, desktop_migration, desktop_review, sync_settings
from . import imap_account, mail_provider
from .imap_client import ImapMailbox
from .cache import Mailbox, connect
from .hx_session import open_session

SERVER = "outlook"


def inventory():
    shared = {r["account"]: r for r in managed.accounts()}
    for label in profiles.inventory():
        if label in shared and shared[label].get("identity"):
            continue
        with profiles.select(label):
            row = dict(account=label, status="sign_in_required", access="none")
            try:
                if provider := imap_account.provider_name():
                    row["provider"] = provider
                identity, address = managed.current()
                status = "account_changed" if label in shared else "private"
                row.update(identity=identity, address=address, status=status)
            except (MailError, OSError, KeyError, ValueError):
                pass
            shared[label] = row
    return list(shared.values())


def hosts():
    _, entry = agents.configuration("default", confirmation="desktop")
    found = agents._detected()
    result = []
    for host, path in agents._paths().items():
        try:
            text = agents._read(path)
            state = "registered" if text == agents._merge(host, text, SERVER, entry) else (
                "detected" if host in found else "not detected")
        except (MailError, ValueError, TypeError, OSError, AttributeError):
            state = "check configuration"
        result.append(dict(host=host, status=state))
    return result


def configure(data):
    mode = data["mode"]
    if mode == "on_demand":
        return {}
    days = data["days"]
    if mode not in ("inbox", "extended") or days not in (0, 7, 30, 90, 365):
        raise MailError("Choose a sync mode and history window.")
    folders = ["inbox"]
    for value in data["folders"] if mode == "extended" else []:
        name = value.strip()
        if not name or not name.isprintable() or len(name) > 1024 or name.casefold() in ("all", "unknown"):
            raise MailError("Use individual folder names or paths.")
        if name.casefold() not in {item.casefold() for item in folders}:
            folders.append(name)
    return dict(mode=mode, folders=folders, days=days or None, attachments=data["attachments"] is True,
                start=datetime.now(timezone.utc).date().isoformat())


def sync_action(identity, op, data):
    paused = auth.STATE / "desktop-paused.enc"
    current = sync_settings.settings(identity)
    if op == "pause":
        if not current:
            raise MailError("Background sync is already off.")
        storage.write_json(paused, current)
        sync_settings.apply(identity, {})
    elif op in ("resume", "sync-settings"):
        if op == "resume":
            config = storage.read_json(paused) if paused.is_file() else {}
            if current or config.get("identity") != identity:
                raise MailError("Sync preferences changed. Review your settings.")
        else:
            config = configure(data)
        sync_settings.apply(identity, config)
        paused.unlink(missing_ok=True)
    elif op == "sync-now":
        if identity.startswith("imap-account:"):
            with closing(connect()) as db:
                background.sync_now(identity, db=db)
        else:
            background.sync_now(identity)
    else:
        with closing(connect()) as db:
            result = sync_settings.status(identity, include_totals=op == "storage", db=db)
            result.update(inbox=0, unread=0)
            if identity.startswith("imap-account:"):
                counts = db.execute("""
                    SELECT json_extract(f.metadata, '$.special_use') AS role, count(*),
                           sum(json_type(m.summary, '$.is_read')='false')
                    FROM hx_folders f JOIN messages m ON m.account=f.account AND m.folder=f.folder_id
                    WHERE f.account=? AND json_extract(f.metadata, '$.special_use') IN ('inbox','drafts')
                    GROUP BY role
                """, (identity,))
            else:
                counts = db.execute("""
                    SELECT folder, count(*), sum(json_type(summary, '$.is_read')='false')
                    FROM messages WHERE account=? AND folder IN ('inbox','drafts') GROUP BY folder
                """, (identity,))
            for folder, total, unread in counts:
                result[folder] = total
                if folder == "inbox":
                    result["unread"] = unread or 0
        if not current and paused.is_file():
            saved = storage.read_json(paused)
            if saved.get("identity") == identity:
                result.update(paused=True, settings=saved)
        return result
    return {}


def mailbox(identity, op, data):
    with closing(connect()) as db:
        box = Mailbox(db, identity)
        if op == "folders":
            return {"folders": box.folders()}
        if op == "search":
            rows = box.search(data["query"], folder=data["folder"], limit=51, offset=data["offset"],
                              unread_only=data.get("unread", False), outlook=True)
            return {"messages": rows[:50], "more": len(rows) > 50}
        local = data["local_id"]
        if op == "read":
            return box.read(local)
        if op == "file":
            key = data["file"]
            item = next((f for f in box.read(local).get("attachments", []) if f["id"] == key), None)
            if not item:
                raise MailError("Attachment no longer available.")
            if (item.get("size") or item.get("reported_size") or 0) > 32 * 1024 * 1024:
                raise MailError("Use the CLI for attachments larger than 32 MB.")
            if not item.get("cached") and data.get("fetch") is True:
                with open_session(db, "live", expected_account=identity, required_tool="read_attachment") as client:
                    client.read(local)
                    client.cache_files(local, [key])
            content = box.download(local, key)
            if len(content) > 32 * 1024 * 1024:
                raise MailError("Use the CLI for attachments larger than 32 MB.")
            return dict(bytes=base64.b64encode(content).decode())
        if op == "fetch":
            with open_session(db, "live", expected_account=identity, required_tool="read_message") as client:
                raw, msg = client._read_record(local)
                return {**msg, **desktop_review.preview(raw.get("html") or "",
                                                       desktop_review.inline_images(raw, client._download))}
        if op == "edit":
            with open_session(db, "live", expected_account=identity, required_tool="update_draft") as client:
                client.update_draft(local, expected_subject=data["expected_subject"],
                                    expected_revision=data["revision"], subject=data["subject"],
                                    body=data["body"], preserve_quote=data["quote"] is True)
                return {}
    raise MailError("Unrecognized mailbox action.")


def imap_mailbox(identity, op, data):
    """Polling the tray and browsing cached messages must never open a network connection."""
    with closing(connect()) as db:
        box = ImapMailbox(db, identity, provider=imap_account.provider_name())
        if op == "folders":
            return {"folders": box.folders()}
        if op == "search":
            if data["folder"] != "all" and not box.folders():
                return dict(messages=[], more=False)
            rows = box.search(data["query"], folder=data["folder"], limit=51, offset=data["offset"],
                              unread_only=data.get("unread", False))
            return dict(messages=rows[:50], more=len(rows) > 50)
        if op == "read":
            return box.read(data["local_id"])
        if op == "file":
            local, key = data["local_id"], data["file"]
            if data.get("fetch") is True:
                with mail_provider.open_imap(db, identity) as client:
                    content = client.download(local, key)
            else:
                content = box.download(local, key)
            return dict(bytes=base64.b64encode(content).decode())
        if op == "fetch":
            from .imap_drafts import ImapDrafts
            with mail_provider.open_imap(db, identity) as client:
                preview = ImapDrafts(client, managed.current()[1])
                raw = preview.formatted(data["local_id"])
                return {**box.read(data["local_id"]), **desktop_review.preview(
                    raw["html"], desktop_review.inline_images(raw, preview._download))}
        if op == "edit":
            return mail_provider.imap_call(identity, "update_draft", dict(
                local_id=data["local_id"], expected_subject=data["expected_subject"],
                expected_revision=data["revision"], subject=data["subject"], body=data["body"],
                preserve_quote=data["quote"] is True), access="drafts")["result"]
    raise MailError("Unsupported IMAP mailbox action.", code="tool_unavailable")


def dispatch(data):
    op = data["op"]
    if op == "connect":
        service.ensure()
        return dict(socket=str(service.SOCKET), **service.control())
    if op == "accounts":
        return dict(accounts=inventory())
    if op == "connections":
        return service.control()
    if op == "hosts":
        return dict(hosts=hosts())
    if op == "upgrade-preview":
        return desktop_migration.preview()
    if op == "upgrade-apply":
        return desktop_migration.apply(data["items"])
    if op == "register":
        if not data["hosts"] or not set(data["hosts"]) <= set(agents.HOSTS):
            raise MailError("Choose a supported app.")
        _, entry = agents.configuration("default", confirmation="desktop")
        with redirect_stdout(io.StringIO()):
            agents.install(data["hosts"], SERVER, entry)
        return dict(hosts=hosts())
    if op == "preview":
        footer = signatures.render("new", **data["entry"])
        images = {footer.content_id: desktop_review.data_uri(footer.png)} if footer.png else {}
        return desktop_review.preview(footer.html, images)
    if op in ("check-update", "install-update"):
        from . import desktop_update
        return desktop_update.run(data)
    label = profiles.normalize(data["account"])
    with profiles.select(label):
        if op in ("imap-login", "gmail-login", "yahoo-login"):
            provider = data.get("provider") if op == "imap-login" else op.removesuffix("-login")
            if provider not in ("gmail", "yahoo") or data.get("provider", provider) != provider:
                raise MailError("Choose Gmail or Yahoo Mail.", code="invalid_account")
            if imap_account.provider_name() not in (None, provider):
                raise MailError("Choose the original provider for this profile.", code="account_conflict")
            return imap_account.login(data["email"], data["password"],
                                      reconnect=data.get("reconnect") is True, provider=provider)
        if op == "login":
            if imap_account.configured():
                raise MailError("This profile uses IMAP. Choose its original mail provider.", code="account_conflict")
            if label == profiles.DEFAULT and not auth.SESSION.exists():
                raise MailError("Choose a new named profile. The default profile belongs to the CLI.")
            if auth.SESSION.exists() and not data.get("reconnect"):
                raise MailError("That profile already exists. Choose another name.")
            records = managed.settings()
            if label == profiles.DEFAULT and label not in records:
                # Pin an implicit default before reconnect, as the local CLI does.
                managed.share(label, managed.current()[0], [], "read", False, False)
                records = managed.settings()
            auth.login(data.get("client_id"), data.get("tenant"), device=data.get("device") is True)
            if records.get(label) and managed.current()[0] != records[label]["identity"]:
                raise MailError("Signed in with a different mailbox. Reconnect the original account or "
                                "stop sharing and review the new account.", code="account_changed")
            return dict(account=label)
        if op == "disconnect":
            managed.disconnect(label)
            return {}
        identity, _ = managed.current()
        if identity != data["identity"]:
            raise MailError("Mailbox changed. Select the account again.", code="account_changed")
        if op == "permissions":
            record = managed.settings().get(label)
            if record and record["identity"] != identity:
                raise MailError("Disconnect the previous mailbox before sharing this one.")
            if ((record and any(record[key] != data["previous"].get(key) for key in record))
                    or (not record and data["previous"].get("status") == "connected"
                        and not (label == profiles.DEFAULT and label not in managed.settings()))):
                raise MailError("Access changed. Refresh this account before saving.")
            managed.share(label, identity, data["aliases"], data["access"], data["send"] is True,
                          data["downloads"] is True, reviewed=record)
            return {}

        if op in ("sync-settings", "pause", "resume", "sync-now", "status", "storage"):
            return sync_action(identity, op, data)
        if op == "signatures":
            return signatures.load(identity)
        if op == "signature":
            if data["slot"] not in (*signatures.SLOTS, "both"):
                raise MailError("Select a signature.")
            signatures.change(identity, data["slot"], data.get("entry"))
            return signatures.load(identity)
        if identity.startswith("imap-account:"):
            return imap_mailbox(identity, op, data)
        return mailbox(identity, op, data)


def main():
    try:
        request = json.load(sys.stdin)
        with redirect_stdout(io.StringIO()):
            response = dispatch(request)
        print(json.dumps(response, ensure_ascii=False))
    except MailError as exc:
        print(json.dumps(exc.as_dict()))
    except Exception:
        print(json.dumps(dict(error="desktop_error", message="Could not complete this action. Check the account and try again.")))


if __name__ == "__main__":
    main()
