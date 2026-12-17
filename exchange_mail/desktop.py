"""One native UI action per child process. Private stdin/stdout, no network listener."""
import base64
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
import io
import json
import sys

from . import OUTLOOK_CLIENT_ID, MailError, agents, auth, managed, profiles, service, signatures, storage
from . import background, compose, desktop_migration, desktop_review, hx_categories, sync_settings
from . import imap_account, imap_delivery, mail_provider, writing_style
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
            return _send_in_baton(identity, local, data.get("revision"))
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
                return _reader(raw, msg, client._download)
        if op == "edit":
            with open_session(db, "live", expected_account=identity, required_tool="update_draft") as client:
                client.update_draft(local, expected_subject=data["expected_subject"],
                                    expected_revision=data["revision"], subject=data["subject"],
                                    body=data["body"], preserve_quote=data["quote"] is True)
                return {}
    raise MailError("Unrecognized mailbox action.")


def _send_in_baton(identity, local, revision):
    """Show this draft in Approvals. The JSON caller cannot approve: only a decision on
    Baton's verified review channel sends, after the worker rereads the draft."""
    if not isinstance(revision, str) or not revision:
        raise MailError("Refresh the draft before sending.", code="send_conflict")
    reply = _ask_worker(dict(op="send-review", account=profiles.active, identity=identity,
                             local_id=local, revision=revision))
    if "error" in reply:
        raise MailError(str(reply["error"].get("message", "Not sent.")), code=str(reply["error"].get("error")))
    return reply["result"]


def _ask_worker(request):
    try:
        service.ensure()
        sock = service.open_socket()
    except OSError:
        raise MailError("Could not reach Baton's mail service. Nothing was sent.", code="service_unavailable") from None
    try:
        with sock:
            # The worker answers after Baton's decision, a timeout or a disconnect.
            sock.settimeout(None)
            sock.sendall(service.packet(request))
            with sock.makefile("rb") as stream:
                reply = json.loads(stream.readline(64 * 1024 * 1024))
        if not isinstance(reply, dict) or not isinstance(reply.get("result", reply.get("error")), dict):
            raise ValueError
    except (OSError, ValueError):
        raise MailError("Lost contact with Baton's mail service. Check Sent Items before sending again.",
                        code="send_uncertain") from None
    return reply


def reviewed(label, identity, op, data):
    """Worker-only entry for a send started in Drafts. The JSON bridge has no route here."""
    with profiles.select(profiles.normalize(label)):
        if managed.current()[0] != identity:
            raise MailError("Mailbox changed. Select the account again.", code="account_changed")
        if identity.startswith("imap-account:"):
            if op == "send":
                return mail_provider.imap_call(
                    identity, "send_draft", dict(local_id=data["local_id"], expected_revision=data["revision"]),
                    access="drafts", send=True, confirmation="desktop")["result"]
            return imap_mailbox(identity, "edit", data)
        with closing(connect()) as db:
            if op == "send":
                with open_session(db, "live", expected_account=identity, required_tool="send_draft",
                                  allow_submit=True) as client:
                    return client.send_draft(local_id=data["local_id"], expected_revision=data["revision"])
            with open_session(db, "live", expected_account=identity, required_tool="update_draft") as client:
                return client.update_draft(data["local_id"], expected_subject=data["expected_subject"],
                                           expected_revision=data["revision"], subject=data["subject"],
                                           body=data["body"], preserve_quote=data["quote"] is True)


def _reader(raw, msg, download):
    """Both providers offer opt-in remote images only in the passive reader."""
    markup = raw.get("html") or ""
    images = desktop_review.inline_images(raw, download) if "cid:" in markup.lower() else {}
    if msg.get("draft_revision"):
        msg = dict(msg, intro=msg["body"].partition(compose.SEPARATOR)[0],
                   quote=compose.SEPARATOR in msg["body"])
    return {**msg, **desktop_review.preview(markup, images, offer_images=True)}


def _imap_colors(box):
    # IMAP supplies names but no shared palette. Offer only writable Gmail
    # user labels or ordinary Yahoo keywords observed in this mailbox.
    if box.provider == "gmail":
        from .imap_actions import _gmail_custom
        names = []
        for row in box.folders():
            if row["special_use"] or not row["selectable"] or len(row["path"]) > 255:
                continue
            try:
                _gmail_custom(row["path"])
            except MailError:
                continue
            names.append(row["path"])
    else:
        names = [r[0] for r in box.db.execute("""
            SELECT DISTINCT label.value FROM messages AS m, json_each(m.summary, '$.categories') AS label
            WHERE m.account=? AND label.type='text'
        """, (box.account,))]
    return {"colors": {name: "gray" for name in names}}


def imap_mailbox(identity, op, data):
    """Polling the tray and browsing cached messages must never open a network connection."""
    from .imap_drafts import ImapDrafts

    if op == "compose":
        return mail_provider.imap_call(identity, "create_draft", dict(
            subject=data["subject"], body=data["body"], request_id=data["request_id"],
            to=data["to"], cc=data["cc"], bcc=data["bcc"], body_format="markdown"), access="drafts")["result"]
    if op not in ("folders", "refresh-folder", "category-colors", "search"):
        local = data["local_id"]
        if type(local) is not int or local < 1:
            raise MailError("Select a message.")
    if op == "send":
        return _send_in_baton(identity, local, data.get("revision"))
    if op == "edit":
        return mail_provider.imap_call(identity, "update_draft", dict(
            local_id=local, expected_subject=data["expected_subject"],
            expected_revision=data["revision"], subject=data["subject"], body=data["body"],
            preserve_quote=data["quote"] is True), access="drafts")["result"]
    if op == "reply-plan":
        return mail_provider.imap_call(identity, "preview_reply", dict(
            local_id=local, reply_all=data["reply_all"]))["result"]
    if op == "reply":
        if not isinstance(data.get("plan"), dict):
            raise MailError("Preview the reply first.")
        with imap_delivery.writer(), closing(connect()) as db, mail_provider.open_imap(db, identity) as client:
            return ImapDrafts(client, managed.current()[1]).reply(
                local, reply_all=data["reply_all"], body=data["body"], request_id=data["request_id"],
                body_format="markdown", expected_plan=data["plan"])
    if op in ("mark", "flag", "category"):
        name, fields = {"mark": ("set_read_state", ("is_read",)), "flag": ("set_flag", ("flagged",)),
                        "category": ("set_category", ("category", "add"))}[op]
        args = dict(local_id=local, **{key: data[key] for key in fields})
        result = mail_provider.imap_call(identity, name, args, access="writes")["result"]
        if op == "flag":
            result = dict(result, is_flagged=result["flagged"])
        return result
    with closing(connect()) as db:
        box = ImapMailbox(db, identity, provider=imap_account.provider_name())
        if op == "folders":
            if data.get("live") is True:
                with mail_provider.open_imap(db, identity) as client:
                    return {"folders": client.folders()}
            return {"folders": box.folders()}
        if op == "refresh-folder":
            if data["folder"] in ("all", "unknown"):
                raise MailError("Select one folder to sync.")
            with mail_provider.open_imap(db, identity) as client:
                return {"ids": [r["local_id"] for r in client.list_messages(data["folder"], limit=100)]}
        if op == "category-colors":
            return _imap_colors(box)
        if op == "search":
            if data["folder"] != "all" and not box.folders():
                return dict(messages=[], more=False)
            rows = box.search(data["query"], folder=data["folder"], limit=51, offset=data["offset"],
                              unread_only=data.get("unread", False), flagged_only=data.get("flagged") is True,
                              local_ids=data.get("window"))
            return dict(messages=rows[:50], more=len(rows) > 50)
        if op == "read":
            return box.read(local)
        if op == "file":
            key = data["file"]
            if data.get("fetch") is True:
                with mail_provider.open_imap(db, identity) as client:
                    content = client.download(local, key)
            else:
                content = box.download(local, key)
            return dict(bytes=base64.b64encode(content).decode())
        if op == "fetch":
            with mail_provider.open_imap(db, identity) as client:
                preview = ImapDrafts(client, managed.current()[1])
                raw = preview.formatted(local)
                return _reader(raw, box.read(local), preview._download)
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
            # Reconnect with the saved registration even if another form has unsaved overrides.
            if data.get("reconnect"):
                client_id = tenant = None
            else:
                client_id = data.get("client_id", "").strip() or OUTLOOK_CLIENT_ID
                tenant = data.get("tenant")
            auth.login(client_id, tenant, device=data.get("device", True) is True)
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
        if op == "writing-style":
            return writing_style.load(identity)
        if op == "set-writing-style":
            entry = data["entry"]
            if not isinstance(entry, dict) or set(entry) != {"guide", "summary", "preferred_format", "enabled"}:
                raise MailError("Review all writing style fields before saving.", code="invalid_style")
            return writing_style.set_style(identity, expected=data.get("expected"), **entry)
        if op == "clear-writing-style":
            return writing_style.clear(identity, expected=data.get("expected"))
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


_READ_FAILURES = {
    "writing-style": "Could not load the saved writing style. Reopen Writing Style before editing.",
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
