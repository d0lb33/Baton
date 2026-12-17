"""Account-level capabilities and strict IMAP mutation dispatch."""
import base64
from copy import deepcopy
from types import SimpleNamespace

from . import MailError, bulk, deletions, downloads, gmail, imap_delivery, imap_tools, result_view, sync_service
from .hx_tools import _ID, _OFFSET, _integer, _string, _tool, tool_catalog, validate_arguments
from .imap_actions import REFERENCE_PATTERN as REFERENCE

DRAFTS = {"create_draft", "create_reply_draft", "update_draft", "attach_file",
          "attach_from_message", "remove_attachment"}
CHANGES = {"move_message", "set_read_state", "set_flag", "create_folder", "rename_folder", "set_category",
           *bulk.TOOLS, *deletions.TOOLS}
LOCAL = {"list_thread", "list_changes", "get_message_reference"}
READ = {"mail_status", "preview_reply", *LOCAL, *imap_tools.SUPPORTED_TOOLS}


def allowed(access="read", send=False, download_dir=None, *, provider="yahoo"):
    names = set(READ)
    if access in ("drafts", "writes"):
        names.update(DRAFTS)
        if send:
            names.add("send_draft")
    if access == "writes":
        names.update(CHANGES)
    if download_dir is not None:
        names.add("download_attachments")
    if provider == "gmail":
        names.difference_update({"delete_folder", "delete_folders"})
    return names


def _catalog(provider="yahoo"):
    descriptors, _ = tool_catalog(live=True, cached=False, allow_writes=True, allow_send=False,
                                  supports_search=True, supports=lambda *ops: True)
    entries = {name: result_view.descriptor(dict(name=name, **deepcopy(descriptors[name])))
               for name in (READ | DRAFTS | CHANGES) - imap_tools.SUPPORTED_TOOLS - {"mail_status", "list_changes"}}
    entries["mail_status"] = dict(name="mail_status", **_tool("Show IMAP permissions and cache counts.", {}))
    entries["list_changes"] = result_view.descriptor(dict(name="list_changes", **_tool(
        "Read cached sync changes.", {"after": _OFFSET, "limit": _integer(1, 500, 100)})))
    entries["download_attachments"] = dict(name="download_attachments", **_tool(
        "Export selected files to the approved downloads folder.", {
            "local_id": _ID, "attachment_id": _string(74, "", r"^(imap-file:[0-9a-f]{64})?$"),
            "include_inline": {"type": "boolean", "default": False}}, write=True))
    entries["send_draft"] = dict(name="send_draft", **_tool(
        "Review one saved IMAP draft and submit it once after confirmation. Never retry an uncertain send.",
        {"local_id": _ID, "expected_revision": _string(64, pattern=r"^[a-f0-9]{64}$")}, write=True))
    entries["send_draft"]["inputSchema"]["properties"]["parent_local_id"] = _ID
    entries["create_draft"]["inputSchema"]["properties"].pop("blank_local_id", None)
    reference_pattern = gmail.REFERENCE_PATTERN if provider == "gmail" else REFERENCE
    for name in ("create_reply_draft", "preview_reply"):
        entries[name]["inputSchema"]["properties"]["email_id"] = _string(96, pattern=reference_pattern)
    for name in ("attach_from_message", "remove_attachment"):
        entries[name]["inputSchema"]["properties"]["attachment_id"] = _string(74, pattern=r"^imap-file:[0-9a-f]{64}$")
    for name in ("set_category", "set_categories"):
        entries[name]["inputSchema"]["properties"]["category"] = _string(64, pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
        entries[name]["description"] = "Set a keyword if the Yahoo folder permits it. No Outlook color mapping."
    entries["get_message_reference"]["description"] = "Get a profile-bound reference valid while the IMAP UID and folder stay unchanged."
    for name in DRAFTS:
        entries[name]["description"] = entries[name]["description"].split("Only for recovery")[0].replace(
            "Outlook thread", "thread") + " Use the latest returned local_id and draft_revision after every edit."
    if provider == "gmail":
        for name in ("delete_folder", "delete_folders"):
            entries.pop(name, None)
        for name in ("set_category", "set_categories"):
            entries[name]["inputSchema"]["properties"]["category"] = _string(255)
            entries[name]["description"] = "Add or remove an existing Gmail custom label by exact path."
        entries["list_thread"]["inputSchema"]["properties"]["source"] = dict(
            _string(6, "server", r"^(server|local)$"), enum=["server", "local"])
        entries["list_thread"]["description"] = "Find this Gmail thread in All Mail or use source=local for cached mail."
        entries["get_message_reference"]["description"] = "Get a Gmail reference stable across labels."
        entries["create_folder"]["description"] = "Create a custom Gmail label, optionally nested."
        entries["rename_folder"]["description"] = "Rename a custom Gmail label."
        for name in ("move_message", "move_messages"):
            entries[name]["description"] += " Moving from Inbox to All Mail archives and keeps custom labels."
    entries.update({entry["name"]: entry for entry in imap_tools.catalog(provider)})
    return entries


CATALOG = _catalog()
GMAIL_CATALOG = _catalog("gmail")


def catalog(provider="yahoo"):
    return GMAIL_CATALOG if provider == "gmail" else CATALOG


def validate(name, arguments, *, provider="yahoo"):
    if name in imap_tools.SUPPORTED_TOOLS:
        return imap_tools.validate(name, arguments, provider=provider)
    if name == "send_draft" and isinstance(arguments, dict):
        arguments = dict(arguments)
        for k, default in (("body_format", "plain"), ("signature", "auto")):
            if arguments.get(k) == default:
                arguments.pop(k)
    if name not in catalog(provider):
        raise MailError("Tool unavailable for this IMAP account.", code="tool_unavailable")
    return validate_arguments(catalog(provider)[name]["inputSchema"], arguments)


def draft_operation(client, sender, name, args, *, attachments=(), **kwargs):
    from .imap_drafts import ImapDrafts
    drafts = ImapDrafts(client, sender)
    if name == "send_draft":
        return imap_delivery.send(drafts, **args, **kwargs)
    if name == "create_draft":
        return drafts.draft(**args, attachments=attachments)
    if name in ("create_reply_draft", "preview_reply"):
        local = args.pop("local_id", None)
        if local is None:
            local = client.read_with_reference(args.pop("email_id"))["local_id"]
        if name == "preview_reply":
            return drafts.preview_reply(local, **args)
        return drafts.reply(local, **args, attachments=attachments)
    if name == "update_draft":
        return drafts.update_draft(args.pop("local_id"), **args)
    if name == "attach_from_message":
        return drafts.attach_from_message(**args)
    if name == "attach_file":
        encoded = args.pop("data_base64")
        try:
            # A local CLI file already passed the binary size limit. Only MCP
            # and JSON calls use the separate, smaller base64 input limit.
            data = attachments[0]["data"] if attachments else base64.b64decode(encoded, validate=True)
        except ValueError:
            raise MailError("Invalid attachment encoding.", code="invalid_attachment") from None
        return drafts.attach(args.pop("local_id"), data=data, **args)
    if name == "remove_attachment":
        return drafts.detach(args.pop("local_id"), **args)
    raise MailError("Unsupported draft operation.", code="tool_unavailable")


def execute(client, name, params, *, sender, context=None, confirmation="auto", verify_access=None,
            check_cancelled=None, confirm_delete=None, download_dir=None, attachments=()):
    args = dict(params)
    if name in imap_tools.SUPPORTED_TOOLS:
        return imap_tools.execute(client, name, args, check_cancelled=check_cancelled)
    if check_cancelled:
        check_cancelled()
    detail = args.pop("detail", None)
    if name in DRAFTS or name in ("send_draft", "preview_reply"):
        result = draft_operation(client, sender, name, args, attachments=attachments,
                                 context=context, confirmation=confirmation,
                                 verify_access=verify_access, check_cancelled=check_cancelled)
    elif name == "download_attachments":
        adapter = SimpleNamespace(client=client, cache=client.cache,
                                  call_tool=lambda n, a: imap_tools.call(client, n, a))
        result = downloads.export(adapter, download_dir, **args)
    elif name == "get_message_reference":
        result = client.reference(args["local_id"])
    elif name == "list_thread":
        if args.pop("source", "local") == "server":
            rows = client.live_thread(args.pop("local_id"), **args)
            return dict(source="imap", result=result_view.project(name, rows, detail),
                        coverage=dict(scope="allmail", total_count=client.total_count,
                                      next_offset=client.next_offset, has_more=client.next_offset is not None))
        result = client.thread(args.pop("local_id"), **args)
    elif name == "list_changes":
        result = sync_service.changes(client, **args)
    elif name in bulk.TOOLS:
        result = bulk.run(client, name, check_cancelled=check_cancelled, **args)
    elif name in deletions.TOOLS:
        from . import imap_actions
        result = imap_actions.run(client, name, confirm=confirm_delete, check_cancelled=check_cancelled, **args)
    elif name == "set_read_state":
        result = client.mark_read(args.pop("local_id"), check_cancelled=check_cancelled, **args)
    elif name in ("set_flag", "set_category"):
        result = client.change_property(args.pop("local_id"), check_cancelled=check_cancelled, **args)
    elif name == "move_message":
        result = client.move(args.pop("local_id"), check_cancelled=check_cancelled, **args)
    elif name == "create_folder":
        result = client.create_folder(**args)
    elif name == "rename_folder":
        result = client.rename_folder(**args)
    else:
        raise MailError("Unsupported IMAP operation.", code="tool_unavailable")
    if detail:
        result = result_view.project(name, result, detail)
    source = "imap-cache" if name in LOCAL else "smtp" if name == "send_draft" else "imap"
    return dict(source=source, result=result)
