"""JSON tool interface shared by the CLI and MCP server."""
from copy import deepcopy
import base64
import binascii
import re

from . import MailError, bulk, deletions, drafts, hx_categories, hx_folders, message_refs, profiles, signatures
from .cache import HX_ACCOUNT_PREFIX, HX_SNAPSHOT
from .hx_client import HxClient, TOOL_OPERATIONS


def _body_page(result, args, offset=0):
    body = result.pop("body", None)
    if not args["include_links"]:
        result.pop("links", None)
        result.pop("links_truncated", None)
    if offset > len(body or ""):
        raise MailError("Offset exceeds the body length.", code="invalid_page")
    result.update(body_available=body is not None, offset=offset, next_offset=None)
    if body is not None:
        end = offset + args["limit"]
        result.update(body=body[offset:end], next_offset=end if end < len(body) else None)


def _integer(low, high, default=None):
    schema = {"type": "integer", "minimum": low, "maximum": high}
    if default is not None:
        schema["default"] = default
    return schema


def _string(size, default=None, pattern=None):
    schema = {"type": "string", "maxLength": size}
    if default is not None:
        schema["default"] = default
    if pattern:
        schema["pattern"] = pattern
    return schema


def _tool(description, fields, *, write=False):
    return {"description": description,
            "inputSchema": {"type": "object", "properties": fields, "additionalProperties": False,
                            "required": [k for k, v in fields.items() if "default" not in v]},
            "annotations": {"readOnlyHint": not write}}


_ID = _integer(1, 2**63 - 1)
_OFFSET = _integer(0, 2**63 - 2, 0)
_SOURCE = dict(_string(6, "live", r"^(local|live)$"), enum=["live", "local"])
_ADDRESSES = {"type": "array", "maxItems": 100, "uniqueItems": True, "default": [],
              "items": _string(320, pattern=drafts.ADDRESS)}


def _message_selector(tool):
    schema = tool["inputSchema"]
    schema["properties"].update(local_id=_ID, email_id=_string(message_refs.MAX_LENGTH, pattern=message_refs.PATTERN))
    schema["required"] = [k for k in schema["required"] if k != "local_id"]
    schema["oneOf"] = [{"required": [k]} for k in ("local_id", "email_id")]
    return tool


_REPLY_ALL = {"type": "boolean", "default": False}
_NAMES = ("Use supplied recipient_names[role][address] for to, cc, bcc and reply_to. "
          "Never guess a name from an email address. If unknown, use the address.")
_BODY_FORMAT = dict(_string(8, "plain", r"^(plain|markdown|html)$"), enum=["plain", "markdown", "html"],
                    description='Respect the current request and enabled writing_style.preferred_format first. '
                    'Otherwise prefer markdown. Use html for colors, fonts and layouts. '
                    'Supply a body fragment, e.g. <p style="color:#461d7c">Hello</p>. Use inline CSS, '
                    'tables, absolute links and HTTPS images with alt text. No scripts or stylesheets. '
                    'Use plain for literal text.')
_SIGNATURE = dict(_string(5, "auto", r"^(auto|new|reply|none)$"), enum=list(signatures.CHOICES),
                  description="Auto uses the mailbox default and preserves the selection on edits. "
                              "Omit the signature from body. Select new or reply to override, none to skip.")
_PREVIEW = _message_selector(_tool(
    "Preview the recipients and subject of a reply to one message. Use local_id or email_id. "
    "No draft is created. Reply All excludes hidden recipients. Use recipient_names for the selected audience. "
    "Apply enabled writing_style only to authored prose. Never guess a name from an email address.", {"reply_all": _REPLY_ALL}))
_REPLY = _message_selector(_tool(
    "Save an unsent reply to the selected message in its original Outlook thread. Pass local_id or email_id. "
    "Use preview_reply to check recipients, reply_all for all visible recipients. Quote the original by default. "
    "Prefer body_format=markdown only if neither the user nor writing_style specifies a format. The server adds the quote. "
    "Reuse request_id on retry. Use the returned draft local_id with attach_file or attach_from_message.",
    {"body": _string(250000), "body_format": _BODY_FORMAT, "signature": _SIGNATURE, "request_id": _string(256), "reply_all": _REPLY_ALL,
     "quote": {"type": "boolean", "default": True}}, write=True))
_SELECTION = {"type": "array", "minItems": 1, "maxItems": bulk.LIMIT, "uniqueItems": True, "items": _ID}
_BATCH = _tool(f"Read up to {bulk.LIMIT} messages with assigned categories without marking them read. Returns one result or error per ID. "
               "For longer bodies continue with read_message at next_offset. " + _NAMES, {
    "local_ids": _SELECTION, "include_links": {"type": "boolean", "default": False},
    "limit": _integer(1, 4096, 2048)})
_TOOLS = {
    "create_category": _tool(
        "Create an unassigned Outlook category and verify it in the live list. Reuses a matching name and "
        "color without editing it. Use the returned name with set_category or set_categories. "
        "Never retry an unconfirmed creation automatically.",
        {"name": _string(255),
         "color": dict(_string(max(map(len, hx_categories.PALETTE))), enum=list(hx_categories.PALETTE))},
        write=True),
    "delete_category": _tool(
        "Delete one master category by exact name from list_categories. " + hx_categories.DELETE_WARNING +
        " Defaults to preview. Set preview=false to request confirmation. To remove a label from "
        "a message use set_category with add=false. Never retry an uncertain deletion automatically.",
        {"name": _string(255), "preview": {"type": "boolean", "default": True}}, write=True),
    "set_flag": _tool("Set a no-date flag or clear it. Returns acknowledgement only.",
                      {"local_id": _ID, "flagged": {"type": "boolean"}}, write=True),
    "set_category": _tool("Add or remove one category by exact name. Returns verified categories in the same call. "
                          "Skips unnecessary writes. Never retry an unconfirmed change automatically.",
                          {"local_id": _ID, "category": _string(255), "add": {"type": "boolean"}}, write=True),
    "create_folder": _tool("Create a top-level folder or supply a parent path or ID for a subfolder.",
                           {"name": _string(255), "parent": _string(1024, "")}, write=True),
    "rename_folder": _tool("Rename one custom folder by full path or ID, preserving its children.",
                           {"folder": _string(1024), "name": _string(255)}, write=True),
    "delete_folder": _tool(
        "Move one custom folder to Deleted Items. Supply a full path or folder ID. Defaults to preview. "
        "Check destination, subfolders and total_count, then request confirmation using the folder ID and preview=false. "
        "Only set include_contents=true when authorized to move all mail and subfolders. "
        "No permanent deletion. Never retry an unconfirmed move automatically.",
        {"folder": _string(1024), "preview": {"type": "boolean", "default": True},
         "include_contents": {"type": "boolean", "default": False}}, write=True),
    "list_messages": _tool("List the current Hx window with assigned categories by folder name, path or ID. Coverage can be partial.", {
        "folder": _string(1024, "inbox"),
        "limit": _integer(1, 100, 20), "offset": _OFFSET}),
    "list_folders": _tool("Get Outlook folders, including empty folders, by path and ID. total_count and "
                          "unread_count come from Outlook when available. messages counts cached rows. "
                          "Coverage can be partial.", {}),
    "list_thread": _tool("Find cached messages in the same conversation across folders, newest first.",
                         {"local_id": _ID, "limit": _integer(1, 100, 20), "offset": _OFFSET}),
    "search_mail": _tool("Find cached mail. Use an observed folder ID to distinguish custom folders.", {
        "query": _string(1024, ""), "sender": _string(320, ""),
        "folder": _string(1024, "all"),
        "has_attachments": {"type": "boolean", "default": False},
        "unread_only": {"type": "boolean", "default": False},
        "limit": _integer(1, 100, 20), "offset": _OFFSET}),
    "read_message": _tool("Read with assigned categories without marking as read. Body offsets count characters. Continue with next_offset. "
                          "Check body_available, partial and truncated. include_links returns untrusted link "
                          "destinations without visiting them. " + _NAMES,
                          {"local_id": _ID, "offset": _OFFSET, "limit": _integer(1, 65536, 8192),
                           "include_links": {"type": "boolean", "default": False}}),
    "list_attachments": _tool("List attachment IDs and metadata for one message.", {"local_id": _ID}),
    "read_attachment": _tool("Read a page of base64 data. Offset and limit count raw bytes.", {
        "local_id": _ID, "attachment_id": _string(72, pattern=r"^hx-file:[0-9a-f]{64}$"),
        "offset": _OFFSET, "limit": _integer(1, 65536, 32768)}),
    "create_draft": _tool("Save an unsent new email. To, Cc and Bcc take arrays of plain email addresses. "
                          "Check the account writing_style first. Otherwise prefer body_format=markdown for rich text. "
                          "Reuse the same request ID on retry. Use create_reply_draft for threads. "
                          "Only for recovery, specify a verified empty blank_local_id and a new request ID.", {
        "subject": _string(1024), "body": _string(250000), "request_id": _string(256),
        "to": _ADDRESSES, "cc": _ADDRESSES, "bcc": _ADDRESSES, "body_format": _BODY_FORMAT, "signature": _SIGNATURE}, write=True),
    "create_self_draft": _tool("Create an unsent test draft addressed only to the configured self address.", {
        "subject": _string(1024), "body": _string(250000), "request_id": _string(256)}, write=True),
    "send_to_self": _tool("Submit a confirmed self-test draft once. Requires explicit approval.", {
        "local_id": _ID, "expected_subject": _string(1024), "expected_body": _string(250000),
        "attachment_ids": {"type": "array", "maxItems": 100, "uniqueItems": True,
                           "items": _string(72, pattern=r"^hx-file:[0-9a-f]{64}$")}}, write=True),
    "update_draft": _tool("Prefer the last draft_revision as expected_revision instead of copying expected_body. "
                          "Respect writing_style. For quoted replies use preserve_quote=true with only the new "
                          "reply text. Otherwise body replaces the entire draft. Supply parent_local_id if known.", {
        "local_id": _ID, "expected_subject": _string(1024),
        "preserve_quote": {"type": "boolean", "default": False},
        "subject": _string(1024), "body": _string(250000), "body_format": _BODY_FORMAT, "signature": _SIGNATURE}, write=True),
    "move_message": _tool("Move to a folder by path, unique name or folder ID, e.g. Archive. "
                          "The source defaults to the cached parent and is checked live before moving.", {
        "local_id": _ID, "from_folder_id": _string(1024, ""), "to_folder_id": _string(1024)}, write=True),
    "set_read_state": _tool("Set a message read or unread and verify the change.", {
        "local_id": _ID, "is_read": {"type": "boolean"}}, write=True),
    "attach_file": _tool("Attach base64 file contents to a verified draft. No local paths.", {
        "local_id": _ID, "name": _string(255), "data_base64": _string(900000),
        "content_type": _string(201, "application/octet-stream")}, write=True),
    "attach_from_message": _tool("Copy one exact attachment from a message to a verified unsent draft. "
                                 "Use list_attachments on the source to get its attachment_id.", {
        "local_id": _ID, "source_local_id": _ID,
        "attachment_id": _string(72, pattern=r"^hx-file:[0-9a-f]{64}$")}, write=True),
    "remove_attachment": _tool("Remove one file from a verified draft by exact attachment ID.", {
        "local_id": _ID, "attachment_id": _string(72, pattern=r"^hx-file:[0-9a-f]{64}$")}, write=True),
}
for _name, _selection in (
        ("delete_message", {"local_id": _ID}),
        ("delete_messages", {"local_ids": _SELECTION}),
        ("delete_folders", {"folders": {"type": "array", "minItems": 1, "maxItems": bulk.LIMIT,
                                        "uniqueItems": True, "items": _string(1024, pattern=r"\S(?:.*\S)?")},
                            "include_contents": {"type": "boolean", "default": False}})):
    _description = {
        "delete_message": "Move one email by local_id.",
        "delete_messages": f"Move up to {bulk.LIMIT} emails by distinct local_ids.",
        "delete_folders": f"Move up to {bulk.LIMIT} custom folders by full path or ID. Omit selected "
                          "parents' children. Only set include_contents=true for authorized whole trees.",
    }[_name]
    _TOOLS[_name] = _tool(_description + " Destination is Deleted Items only. Preview by default. "
                          "Set preview=false to request confirmation. Check results before retrying.",
                          {**_selection, "preview": {"type": "boolean", "default": True}}, write=True)
for _name in deletions.CONFIRMED_TOOLS:
    _TOOLS[_name]["annotations"].update(destructiveHint=True, openWorldHint=True, idempotentHint=False)
_EDIT = _TOOLS["update_draft"]["inputSchema"]
_EDIT["properties"].update(parent_local_id=_ID, expected_body=_string(250000),
                           expected_revision=_string(64, pattern=r"^[0-9a-f]{64}$"))
_EDIT["oneOf"] = [{"required": [key]} for key in ("expected_revision", "expected_body")]
_TOOLS["create_draft"]["inputSchema"]["properties"]["blank_local_id"] = _ID
for _name, _single in bulk.TOOLS.items():
    _fields = dict(_TOOLS[_single]["inputSchema"]["properties"])
    del _fields["local_id"]
    _TOOLS[_name] = _tool(
        f"Apply to up to {bulk.LIMIT} distinct local_ids in order. " + _TOOLS[_single]["description"] +
        " Defaults to preview only. Set preview=false to apply. Inspect ok, counts and results. "
        "A batch is not atomic. Never retry an unconfirmed write automatically.",
        {"local_ids": _SELECTION, **_fields, "preview": {"type": "boolean", "default": True}}, write=True)


def validate_arguments(schema, arguments):
    fields = schema["properties"]
    if (not isinstance(arguments, dict) or arguments.keys() - fields.keys()
            or not all(k in arguments for k in schema["required"])
            or ("oneOf" in schema and sum(all(k in arguments for k in s["required"])
                                          for s in schema["oneOf"]) != 1)):
        raise MailError("Unknown or missing tool argument.", code="invalid_arguments")
    result = {}
    for key, rule in fields.items():
        if key not in arguments and "default" not in rule:
            continue
        value = arguments.get(key, rule.get("default"))
        if rule["type"] == "integer":
            ok = type(value) is int and rule["minimum"] <= value <= rule["maximum"]
        elif rule["type"] == "string":
            ok = (isinstance(value, str) and len(value) <= rule["maxLength"]
                  and "\0" not in value and not re.search(r"[\ud800-\udfff]", value)
                  and ("pattern" not in rule or re.fullmatch(rule["pattern"], value)))
        elif rule["type"] == "array":
            item = rule["items"]
            def matches(v):
                if item["type"] == "integer":
                    return type(v) is int and item["minimum"] <= v <= item["maximum"]
                return (isinstance(v, str) and len(v) <= item["maxLength"] and v.isprintable()
                        and re.fullmatch(item["pattern"], v))
            ok = (isinstance(value, list) and rule.get("minItems", 0) <= len(value) <= rule["maxItems"]
                  and all(matches(v) for v in value)
                  and len(set(value)) == len(value))
        else:
            ok = type(value) is bool
        if not ok:
            raise MailError(f"Invalid argument {key}.", code="invalid_arguments")
        result[key] = value
    return result


def preview_deletion(client, name, **fields):
    """Use the same schema for CLI previews without enabling writes."""
    args = validate_arguments(_TOOLS[name]["inputSchema"], dict(fields, preview=True))
    return deletions.run(client, name, **args)


def tool_catalog(*, live, cached, allow_writes, allow_send, supports_search, supports):
    """Assemble schemas from provider capabilities without opening a mailbox."""
    enabled = {k: v for k, v in _TOOLS.items()
               if (v["annotations"]["readOnlyHint"] and (live or k != "list_messages")) or
               (live and allow_writes is True
                and (k not in ("send_to_self", "create_self_draft") or allow_send is True))}

    unsupported = set()
    if live or cached:
        enabled["read_messages"] = _BATCH
        tool = deepcopy(enabled["read_message"])
        tool["description"] += " Pass exactly one local_id or saved email_id for this account."
        enabled["read_message"] = _message_selector(tool)
    if not live and cached:
        tool = deepcopy(enabled["search_mail"])
        tool["description"] = "Search downloaded mail only with common Outlook filters. Coverage may be incomplete."
        tool["inputSchema"]["properties"].update(subject=_string(512, ""),
            received_after=_string(10, ""), received_before=_string(10, ""), time_zone=_string(64, "local"))
        enabled["search_mail"] = tool
    if live:
        enabled["list_categories"] = _tool(
            "List live Outlook categories. Use the exact name for assignment. Unknown colors have only a numeric code.",
            {})
        enabled["preview_reply"] = _PREVIEW
        if allow_writes is True:
            enabled["create_reply_draft"] = _REPLY
        enabled["get_message_reference"] = _tool(
            "Return account and portable Outlook email_id for later recall with read_message. "
            "Save both together in private notes.", {"local_id": _ID})
        for name in ("read_message", "read_messages", "list_folders", "list_messages"):
            tool = deepcopy(enabled[name])
            tool["inputSchema"]["properties"]["source"] = _SOURCE
            tool["description"] += " Use source=local for a faster, possibly incomplete SQLite result."
            enabled[name] = tool
        if supports_search:
            tool = deepcopy(enabled["search_mail"])
            tool["description"] = ("Search Outlook with source server (default), local (downloaded mail only) "
                                   "or auto (check Outlook for missing or stale results). Use a keyword or "
                                   "Outlook query. Words imply AND, quote phrases, use uppercase AND/OR/NOT, "
                                   "parentheses, from:, to:, subject:, body: or attachment:. "
                                   "Use deep=true to broaden phrase candidates and verify up to 32 messages. "
                                   "match.verified=false means unverified. Check incomplete_reasons. "
                                   "Dates use YYYY-MM-DD, start inclusive and end exclusive. "
                                   "Repeat the same filters with offset=coverage.next_offset until null, "
                                   "even on short pages. Use list_messages for browsing.")
            tool["inputSchema"]["properties"].update(subject=_string(512, ""),
                received_after=_string(10, ""), received_before=_string(10, ""),
                time_zone=dict(_string(64, "local"), description="Mac local time, UTC or an IANA zone for date filters."),
                auto_page={"type": "boolean", "default": False},
                deep={"type": "boolean", "default": False},
                source=dict(_string(6, "server", r"^(server|auto|local)$"), enum=["server","auto","local"]),
                offset=_integer(0, 2**31-1, 0))
            if supports("13.31"):
                tool["inputSchema"]["properties"]["include_categories"] = {"type": "boolean", "default": False}
                tool["description"] += (" Set include_categories=true to fetch missing labels in this call. "
                                        "For cached labels use source=local and category:\"Needs review\". "
                                        "Null or missing means unknown.")
            enabled["search_mail"] = tool
        unsupported = {name for name in enabled
                       if not supports(*TOOL_OPERATIONS.get(name, ()))}
        for name in unsupported:
            del enabled[name]
    return enabled, unsupported


class HxTools:
    """Only expose writes for an explicitly supplied session with writes enabled."""
    def __init__(self, mailbox, *, allow_writes=False, allow_send=False):
        self.client = mailbox if isinstance(mailbox, HxClient) else None
        self.cache = self.client.cache if self.client else mailbox
        if not self.client and not (
                self.cache.account == HX_SNAPSHOT or self.cache.account.startswith(HX_ACCOUNT_PREFIX)):
            raise MailError("Use an Hx mailbox.", code="invalid_mode")
        self._enabled, self._unsupported = tool_catalog(
            live=bool(self.client), cached=self.cache.account.startswith(HX_ACCOUNT_PREFIX),
            allow_writes=allow_writes, allow_send=allow_send,
            supports_search=self.client and self.client.supports_search,
            supports=self.client.supports if self.client else None)

    def list_tools(self):
        return [dict(name=name, **deepcopy(tool)) for name, tool in self._enabled.items()]

    def call_tool(self, name, arguments, *, check_cancelled=None, confirm_delete=None, cached_reads=None):
        if isinstance(name, str) and name in self._unsupported:
            self.client.require_tool(name)
        if not isinstance(name, str) or name not in self._enabled:
            raise MailError("Tool unavailable for this mailbox.", code="tool_unavailable")
        args = validate_arguments(self._enabled[name]["inputSchema"], arguments)
        source = HX_SNAPSHOT if self.cache.account == HX_SNAPSHOT else "hx-cache"
        local_only = name != "search_mail" and args.pop("source", None) == "local"
        if name == "list_messages":
            if local_only:
                result = self.cache.search(**args)
            else:
                result = self.client.list_messages(**args)
                source = "hx-channel"
        elif name == "list_folders":
            result = self.client.folders() if self.client and not local_only else self.cache.folders()
            if self.client and not local_only:
                source = "hx-session"
        elif name == "list_thread":
            result = self.cache.thread(args.pop("local_id"), **args)
        elif name == "search_mail":
            if self.client and self.client.supports_search:
                source, result = self.client.query_mail(check_cancelled=check_cancelled, **args)
            elif self.cache.account.startswith(HX_ACCOUNT_PREFIX):
                from .search_engine import local_page
                result, search_coverage = local_page(self.cache, args)
            else:
                result = self.cache.search(**args)
        elif name in bulk.TOOLS:
            result = bulk.run(self.client, name, check_cancelled=check_cancelled, **args)
            source = "hx-channel"
        elif name == "read_messages":
            result = []
            if self.client and not local_only:
                source = "hx-channel"
            missing = [n for n in args["local_ids"] if n not in (cached_reads or {})]
            if self.client and not local_only and self.client.second_reader and len(missing) >= 3:
                pairs = self.client.read_pairs(missing, check_cancelled)
                for item in pairs.values():
                    if "error" not in item:
                        _body_page(item, args)
                cached_reads = {**(cached_reads or {}), **pairs}
            reader = HxTools(self.cache) if local_only else self
            stopped = False
            for local in args["local_ids"]:
                if cached_reads and local in cached_reads:
                    result.append(cached_reads[local])
                    continue
                if stopped:
                    result.append(dict(local_id=local, error="skipped", message="Stopped after a read error."))
                    continue
                if check_cancelled:
                    check_cancelled()
                try:
                    item = reader.call_tool("read_message", {
                        "local_id": local, "limit": args["limit"], "include_links": args["include_links"],
                    })["result"]
                except MailError as exc:
                    stopped = exc.code not in bulk.ITEM_ERRORS
                    item = {"local_id": local, **exc.as_dict()}
                result.append(item)
        elif name == "get_message_reference":
            result = self.client.reference(args["local_id"])
            source = "hx-session"
        elif name == "read_message":
            local = args.get("local_id")
            if "email_id" in args:
                try:
                    local = message_refs.cached_id(self.cache, args["email_id"])
                except MailError as exc:
                    if exc.code != "message_not_found" or not self.client or local_only:
                        raise
            if self.client and not local_only and (local is None or not args["offset"] or "body" not in self.cache.read(local)):
                source = "hx-channel"
                result = self.client.read_with_reference(args.get("email_id", local))
            else:
                result = self.cache.read(local)
                if "email_id" in args:
                    result.update(account=profiles.active, email_id=args["email_id"])
            _body_page(result, args, args["offset"])
        elif name == "list_attachments":
            if self.client:
                self.client.read(args["local_id"])
                source = "hx-channel"
            result = self.cache.attachments(args["local_id"])
        elif name == "read_attachment":
            local = args.pop("local_id")
            try:
                result = self.cache.read_attachment(local, **args)
            except MailError as exc:
                if exc.code not in ("attachment_not_cached", "attachment_not_found") or not self.client:
                    raise
                source = "hx-channel"
                if exc.code == "attachment_not_found" or local not in self.client._items:
                    self.client.read(local)
                result = self.client.read_attachment(local, **args)
        elif name in ("preview_reply", "create_reply_draft"):
            parent = args.pop("local_id") if "local_id" in args else args.pop("email_id")
            result = self.client.reply(parent, **args)
            source = "hx-channel"
        elif name in ("create_draft", "create_self_draft"):
            result = self.client.draft(**args, to_self=name == "create_self_draft")
            source = "hx-cache" if result["outcome"] == "previously_confirmed" else "hx-channel"
        elif name == "send_to_self":
            result = self.client.send_to_self(args.pop("local_id"), **args)
            source = "hx-channel"
        elif name == "update_draft":
            result = self.client.update_draft(args.pop("local_id"), **args)
            source = "hx-channel"
        elif name == "list_categories":
            result = [row.public() for row in hx_categories.fetch(self.client)]
            source = "hx-channel"
        elif name == "create_category":
            result = hx_categories.create(self.client, check_cancelled=check_cancelled, **args)
            source = "hx-channel"
        elif name == "delete_category":
            result = hx_categories.delete(self.client, confirm=confirm_delete, check_cancelled=check_cancelled, **args)
            source = "hx-channel"
        elif name in ("set_category", "set_flag"):
            result = self.client.change_property(check_cancelled=check_cancelled, **args)
            source = "hx-channel"
        elif name in ("create_folder", "rename_folder"):
            result = hx_folders.change(self.client, **args)
            source = "hx-channel"
        elif name in deletions.TOOLS:
            result = deletions.run(self.client, name, check_cancelled=check_cancelled, confirm=confirm_delete, **args)
            source = "hx-channel"
        elif name == "move_message":
            result = self.client.move(args.pop("local_id"), **args)
            source = "hx-channel"
        elif name == "set_read_state":
            result = self.client.mark_read(args["local_id"], is_read=args["is_read"])
            source = "hx-channel"
        elif name == "attach_from_message":
            result = self.client.attach_from_message(**args)
            source = "hx-channel"
        elif name == "attach_file":
            try:
                data = base64.b64decode(args.pop("data_base64"), validate=True)
            except (ValueError, binascii.Error):
                raise MailError("Invalid base64 file data.", code="invalid_attachment") from None
            result = self.client.attach(args.pop("local_id"), data=data, **args)
            source = "hx-channel"
        elif name == "remove_attachment":
            result = self.client.detach(args["local_id"], attachment_id=args["attachment_id"])
            source = "hx-channel"
        else:
            raise MailError("Unsupported tool.", code="tool_unavailable")
        response = {"source": source, "result": result}
        if local_only:
            response["coverage"] = {"partial": True, "local_only": True}
        elif name == "search_mail" and self.client and self.client.supports_search:
            response["coverage"] = self.client.search_coverage or {"partial": True, "local_only": True}
        elif name == "search_mail" and self.cache.account.startswith(HX_ACCOUNT_PREFIX):
            response["coverage"] = search_coverage
        elif name == "list_folders":
            response["coverage"] = {"partial": True, "folders": len(result)}
        elif name == "list_messages" and self.client.coverage:
            response["coverage"] = self.client.coverage
        return response
