"""IMAP CLI adapters. All remote mutations use the same grants and validators as MCP."""
from contextlib import closing
import mimetypes
import threading
from . import MailError, bulk, deletions, imap_operations as ops, mail_provider


def upload(path):
    if not path.is_file():
        raise MailError("Choose a regular attachment file.", code="invalid_attachment")
    with path.open("rb") as stream:
        data = stream.read(17 * 1024 * 1024 + 1)
    if not 0 < len(data) <= 17 * 1024 * 1024:
        raise MailError("Use a nonempty attachment up to 17 MiB.", code="invalid_attachment")
    return dict(name=path.name, data=data,
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")


def write_fields(args, tool, draft_body):
    cmd = args.command
    if cmd in ("draft", "reply"):
        if cmd == "reply":
            fields = {"local_id" if isinstance(args.id, int) else "email_id": args.id, "reply_all": args.reply_all}
            if args.preview:
                return "preview_reply", fields, []
            fields["quote"] = not args.no_quote
        else:
            fields = dict(subject=args.subject, to=args.to, cc=args.cc, bcc=args.bcc)
        fields.update(request_id=args.request_id, body=draft_body(args), body_format=args.body_format,
                      signature=args.signature)
        attachments, total = [], 0
        for path in args.attach or ():
            part = upload(path)
            total += len(part["data"])
            if total > 17 * 1024 * 1024 or len(attachments) >= 100:
                raise MailError("Use at most 100 attachments totaling up to 17 MiB.", code="invalid_attachment")
            attachments.append(part)
        return ("create_draft" if cmd == "draft" else "create_reply_draft"), fields, attachments
    if cmd == "send-draft":
        return "send_draft", dict(local_id=args.id, expected_revision=args.expected_revision), []
    if cmd == "edit-draft":
        fields = dict(local_id=args.id, expected_subject=args.expected_subject, subject=args.subject,
                      body=draft_body(args), body_format=args.body_format, preserve_quote=args.preserve_quote,
                      signature=args.signature)
        if args.expected_revision is not None:
            fields["expected_revision"] = args.expected_revision
        else:
            fields["expected_body"] = args.expected_body
        if args.parent_id is not None:
            fields["parent_local_id"] = args.parent_id
    elif cmd == "attach":
        part = upload(args.file)
        return tool, dict(local_id=args.id, name=part["name"], content_type=args.content_type,
                          data_base64=""), [part]
    elif cmd == "detach":
        fields = dict(local_id=args.id, attachment_id=args.attachment_id)
    elif tool in bulk.TOOLS.values():
        if cmd == "flag":
            fields = dict(flagged=args.action == "set")
        elif cmd == "category":
            fields = dict(category=args.category, add=args.action == "add")
        elif cmd == "move":
            fields = dict(from_folder_id=args.from_folder_id, to_folder_id=args.to_folder_id)
        else:
            fields = dict(is_read=cmd == "mark-read")
        if len(args.ids) == 1 and not args.preview:
            fields["local_id"] = args.ids[0]
        else:
            fields.update(local_ids=args.ids, preview=args.preview)
            tool = next(k for k,v in bulk.TOOLS.items() if v == tool)
    elif cmd == "create-folder":
        fields = dict(name=args.name, parent=args.parent)
    elif cmd == "rename-folder":
        fields = dict(folder=args.folder, name=args.name)
    elif cmd == "delete":
        fields = dict(local_ids=args.ids, preview=args.preview)
    elif cmd in ("delete-folder", "delete-folders"):
        fields = dict(preview=args.preview, include_contents=args.include_contents)
        fields.update({"folder": args.folder} if cmd == "delete-folder" else {"folders": args.folders})
    else:
        raise MailError("This IMAP operation is unavailable.", code="tool_unavailable")
    return tool, fields, []


def operation(args, identity, tool, fields, attachments):
    preview = tool in (deletions.TOOLS | bulk.TOOLS.keys()) and isinstance(fields, dict) and fields.get("preview", True) is True
    access = "writes" if args.allow_writes or preview else "read"
    confirmed = getattr(args, "confirm", False)
    if tool in deletions.TOOLS and not preview and not confirmed:
        raise MailError("Preview first, then use --allow-writes and --confirm.", code="confirmation_required")
    return mail_provider.imap_call(identity, tool, fields, access=access,
                                   send=args.allow_send and args.allow_writes, confirmation="macos",
                                   preview_only=preview and not args.allow_writes, attachments=attachments,
                                   confirm_delete=(lambda _: True) if confirmed else None)


def sync(args, identity):
    from . import imap_sync
    local = args.command == "mirror" and args.status
    with closing(mail_provider.connect()) as db, mail_provider.open_imap(db, identity, local=local) as client:
        if args.command == "sync":
            if not 1 <= args.limit <= 2000:
                raise MailError("Select 1–2000 messages.", code="invalid_page")
            count = files = 0
            while count < args.limit:
                page = client.list_messages(args.folder, limit=min(100, args.limit-count), offset=count)
                for item in page:
                    local_id = item["local_id"]
                    if not args.summaries_only:
                        msg = client.cache.read(local_id)
                        if "body" not in msg:
                            msg = client.read(local_id)
                        if args.attachments:
                            keys = [f["id"] for f in msg.get("attachments", []) if not f.get("cached")]
                            if keys:
                                client.cache_files(local_id, keys)
                                files += len(keys)
                count += len(page)
                if not page or client.next_offset is None:
                    break
            return dict(source="imap", result=dict(messages=count, files=files, summaries_only=args.summaries_only))
        config = dict(after=args.after, before=args.before, summaries_only=args.summaries_only, attachments=args.attachments)
        if args.folder.casefold() == "all":
            directory = [r for r in client.folders() if r["selectable"]]
            if client.provider == "gmail":
                # Each label can expose another UID for the same mail. Mirror
                # All Mail once, plus the two scopes that Gmail excludes.
                roles = ("allmail", "junk", "deleteditems")
                directory = [r for role in roles for r in directory if r.get("special_use") == role]
                if sum(r["special_use"] == "allmail" for r in directory) != 1:
                    raise MailError("Gmail All Mail is unavailable. Select one label.", code="folder_not_discovered")
            folders = [r["folder_id"] for r in directory]
        else:
            folders = [args.folder]
        stop = threading.Event()
        results = []
        budget = args.max_requests
        for folder in folders:
            if local or budget == 0:
                results.append(imap_sync.progress(client if local else client.cache, folder, config))
                continue
            restart = args.restart
            while True:
                batch = min(budget or 50, 50)
                info, busy = imap_sync.history(client, folder, config, stop, batch=batch, restart=restart)
                restart = False
                if budget is not None:
                    budget -= batch
                if not busy or budget == 0:
                    results.append(info)
                    break
        if len(results) == 1:
            result = results[0]
        else:
            result = {k: sum(r[k] for r in results) for k in ("messages","pending","bodies","missing","pages")}
            result.update(folders=results, state="finished" if all(
                r["state"] in ("finished","summaries_scanned") for r in results) else "partial")
        return dict(source="imap-cache" if local else "imap", result=result)
