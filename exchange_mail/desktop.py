"""One native UI action per child process. Private stdin/stdout, no network listener."""
import base64
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
import io
import json
import sys

from . import MailError, agents, auth, managed, profiles, service, signatures, storage
from . import background, compose, desktop_migration, desktop_review, hx_categories, sync_settings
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
        background.sync_now(identity)
    else:
        result = sync_settings.status(identity, include_totals=op == "storage")
        if not current and paused.is_file():
            saved = storage.read_json(paused)
            if saved.get("identity") == identity:
                result.update(paused=True, settings=saved)
        with closing(connect()) as db:
            counts = db.execute("""
                SELECT folder, count(*), sum(json_type(summary, '$.is_read')='false')
                FROM messages WHERE account=? AND folder IN ('inbox','drafts') GROUP BY folder
            """, (identity,))
            for folder, total, unread in counts:
                result[folder] = total
                if folder == "inbox":
                    result["unread"] = unread or 0
        return result
    return {}


def mailbox(identity, op, data):
    with closing(connect()) as db:
        box = Mailbox(db, identity)
        if op == "folders":
            if data.get("live") is True:
                with open_session(db, "live", expected_account=identity, required_tool="list_folders",
                                  folder="all") as client:
                    return {"folders": client.folders()}
            return {"folders": box.folders()}
        if op == "refresh-folder":
            folder = data["folder"]
            if folder in ("all", "unknown"):
                raise MailError("Select one folder to sync.")
            with open_session(db, "live", expected_account=identity, required_tool="list_messages",
                              folder=folder, window=100) as client:
                page = client.list_messages(folder, limit=100)
                return {"ids": [r["local_id"] for r in page]}
        if op == "category-colors":
            with open_session(db, "live", expected_account=identity, required_tool="list_categories") as client:
                return {"colors": {c.name: c.public()["color"] for c in hx_categories.fetch(client)}}
        if op == "search":
            rows = box.search(data["query"], folder=data["folder"], limit=51, offset=data["offset"],
                              unread_only=data.get("unread", False), flagged_only=data.get("flagged") is True,
                              local_ids=data.get("window"), outlook=True)
            return {"messages": rows[:50], "more": len(rows) > 50}
        if op == "compose":
            with open_session(db, "live", expected_account=identity, required_tool="create_draft",
                              initialize=False) as client:
                return client.draft(data["subject"], data["body"], request_id=data["request_id"],
                                    to=data["to"], cc=data["cc"], bcc=data["bcc"], body_format="markdown")
        local = data["local_id"]
        if type(local) is not int or local < 1:
            raise MailError("Select a message.")
        if op in ("reply-plan", "reply"):
            tool = "preview_reply" if op == "reply-plan" else "create_reply_draft"
            with open_session(db, "live", expected_account=identity, required_tool=tool) as client:
                if op == "reply-plan":
                    return client.reply(local, reply_all=data["reply_all"])
                if not isinstance(data.get("plan"), dict):
                    raise MailError("Preview the reply first.")
                return client.reply(local, reply_all=data["reply_all"], body=data["body"],
                                    request_id=data["request_id"], body_format="markdown", expected_plan=data["plan"])
        if op == "send":
            revision = data.get("revision")
            if not isinstance(revision, str) or not revision:
                raise MailError("Refresh the draft before sending.", code="send_conflict")
            # The JSON caller cannot supply approval. The shared send path opens
            # a separate local confirmation and revalidates after the decision.
            with open_session(db, "live", expected_account=identity, required_tool="send_draft",
                              allow_submit=True) as client:
                return client.send_draft(local_id=local, expected_revision=revision, local_only=True)
        if op == "mark":
            with open_session(db, "live", expected_account=identity, required_tool="set_read_state") as client:
                return client.mark_read(local, is_read=data["is_read"])
        if op == "flag":
            with open_session(db, "live", expected_account=identity, required_tool="set_flag") as client:
                client.change_property(local, flagged=data["flagged"])
                try:
                    verified = client.read(local).get("is_flagged") is data["flagged"]
                except MailError:
                    verified = False
                if not verified:
                    raise MailError("Flag change not confirmed. Check Outlook before trying again.",
                                    code="property_unconfirmed")
                return {"is_flagged": data["flagged"]}
        if op == "category":
            with open_session(db, "live", expected_account=identity, required_tool="set_category") as client:
                return client.change_property(local, category=data["category"], add=data["add"])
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
                markup = raw.get("html") or ""
                images = desktop_review.inline_images(raw, client._download) if "cid:" in markup.lower() else {}
                if msg.get("draft_revision"):
                    msg = dict(msg, intro=msg["body"].partition(compose.SEPARATOR)[0],
                               quote=compose.SEPARATOR in msg["body"])
                return {**msg, **desktop_review.preview(markup, images, offer_images=True)}
        if op == "edit":
            with open_session(db, "live", expected_account=identity, required_tool="update_draft") as client:
                client.update_draft(local, expected_subject=data["expected_subject"],
                                    expected_revision=data["revision"], subject=data["subject"],
                                    body=data["body"], preserve_quote=data["quote"] is True)
                return {}
    raise MailError("Unrecognized mailbox action.")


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
        if op == "login":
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
        return mailbox(identity, op, data)


_READ_FAILURES = {
    "status": "Could not load local sync status. Refresh Sync & storage.",
    "storage": "Could not calculate local storage usage. Refresh Sync & storage.",
    "signatures": "Could not load saved signatures. Reopen Signatures before making changes.",
    "preview": "Could not display the signature preview. Check the text and logo.",
}


def main():
    request = None
    try:
        # Keep the Swift JSON bridge independent of the text stream locale.
        request = json.load(sys.stdin.buffer)
        with redirect_stdout(io.StringIO()):
            response = dispatch(request)
        print(json.dumps(response))
    except MailError as exc:
        print(json.dumps(exc.as_dict()))
    except Exception:
        op = request.get("op") if isinstance(request, dict) else None
        message = _READ_FAILURES.get(op) if isinstance(op, str) else None
        print(json.dumps(dict(error="desktop_error", message=message or
                              "Could not confirm this action. Check the result before trying again.")))


if __name__ == "__main__":
    main()
