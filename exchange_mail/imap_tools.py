"""Read-only IMAP operations shared by the CLI and MCP account dispatcher."""
from copy import deepcopy

from . import MailError, bulk, gmail, hx_search, result_view
from .imap_actions import REFERENCE_PATTERN, parse_reference
from .imap_client import ImapMailbox
from .hx_tools import _body_page, tool_catalog, validate_arguments

SUPPORTED_TOOLS = frozenset({
    "list_folders", "list_messages", "read_message", "read_messages",
    "list_attachments", "read_attachment", "search_mail",
})


def _schemas(provider):
    # Retain the same paging bounds, ID validation and result controls as Exchange.
    catalog, _ = tool_catalog(live=True, cached=False, allow_writes=False, allow_send=False,
                              supports_search=True, supports=lambda *roots: True)
    schemas = {name: result_view.descriptor(dict(name=name, **deepcopy(catalog[name])))["inputSchema"]
               for name in SUPPORTED_TOOLS}
    for name in ("list_folders", "list_messages", "read_message", "read_messages"):
        schemas[name]["properties"]["source"].update(default="auto", enum=["auto", "live", "local"],
                                                     pattern="^(auto|live|local)$")
    for name in ("list_attachments", "read_attachment"):
        schemas[name]["properties"]["source"] = deepcopy(schemas["read_message"]["properties"]["source"])
    schemas["read_attachment"]["properties"]["attachment_id"].update(
        maxLength=74, pattern=r"^imap-file:[0-9a-f]{64}$")
    schemas["read_message"]["properties"]["email_id"].update(
        maxLength=96, pattern=REFERENCE_PATTERN,
        description="Profile-bound IMAP reference valid while folder and UID remain unchanged.")
    for name in ("read_message", "read_messages"):
        schemas[name]["properties"]["include_links"]["description"] = (
            "Include untrusted links from the HTML body. Links are never followed.")
    search = schemas["search_mail"]["properties"]
    for key in ("deep", "auto_page", "include_categories"):
        search.pop(key, None)
    search["received_after"]["description"] = "Include mail received from midnight on YYYY-MM-DD."
    search["received_before"]["description"] = "Exclude mail received from midnight on YYYY-MM-DD."
    search["has_attachments"]["description"] = "Local cache only. Matches confirmed MIME attachments."
    if provider == "gmail":
        schemas["read_message"]["properties"]["email_id"].update(
            pattern=gmail.REFERENCE_PATTERN, description="Profile-bound Gmail reference stable across labels.")
        search["query"]["description"] = "Live Gmail search syntax. Local searches use literal text."
        search["has_attachments"]["description"] = "Live has:attachment or cached MIME attachments."
    return schemas


_SCHEMAS = {name: _schemas(name) for name in ("gmail", "yahoo")}


def catalog(provider="yahoo"):
    """Describe the account-specific subset without opening a session."""
    descriptions = {
        "list_folders": "List Yahoo folders, including empty folders and selectable status.",
        "list_messages": "Read one folder page in descending UID order. Use coverage.next_offset.",
        "search_mail": "Search literal text. Live all-folder results start with Inbox, Archive and Sent. "
                       "Use source=local for cached mail and attachment filtering.",
        "read_message": "Read by local_id or IMAP email_id without marking read. Never guess names from addresses.",
        "read_messages": "Read up to 25 messages without changing their flags.",
        "list_attachments": "List attachment IDs on a single message.",
        "read_attachment": "Read a page of attachment data. Offset and limit count raw bytes.",
    }
    if provider == "gmail":
        descriptions.update(list_folders="List Gmail labels and special-use mailboxes.",
                            search_mail="Live Gmail syntax via X-GM-RAW. All Mail excludes Spam and Trash. "
                                        "Select those folders explicitly. Local queries use literal text.")
    return [dict(name=name, description=descriptions[name], annotations={"readOnlyHint": True},
                 inputSchema=deepcopy(schema)) for name, schema in sorted(_SCHEMAS[provider].items())]


def validate(name, arguments, *, provider="yahoo"):
    """Validate before opening an IMAP connection. Never reinterpret writes as reads."""
    if not isinstance(name, str) or name not in SUPPORTED_TOOLS:
        raise MailError("Tool unavailable for this IMAP account.", code="tool_unavailable")
    # Some MCP hosts insert the neutral defaults of Exchange-only filters.
    if isinstance(arguments, dict):
        arguments = dict(arguments)
        neutral = {}
        if name in ("list_messages", "search_mail"):
            neutral["include_replies"] = False
        if name == "search_mail":
            neutral.update(deep=False, auto_page=False, include_categories=False)
        for key, default in neutral.items():
            value = arguments.get(key)
            if type(value) is type(default) and value == default:
                del arguments[key]
    args = validate_arguments(_SCHEMAS[provider][name], arguments)
    if "folder" in args and not args["folder"].strip():
        raise MailError("Select a folder from list_folders.", code="invalid_folder")
    if "email_id" in args:
        (gmail.parse_reference if provider == "gmail" else parse_reference)(args["email_id"])
    if name == "search_mail":
        hx_search.zone(args["time_zone"])
        hx_search.bounds(args["received_after"], args["received_before"], args["time_zone"])
        if provider != "gmail" and args["has_attachments"] and args["source"] != "local":
            raise MailError("IMAP attachment filtering requires source=local and cached MIME results.",
                            code="invalid_arguments")
    return args


def _across_folders(client, filters, limit, offset, check_cancelled):
    """Walk selectable folders in a deterministic order, fetching only one page.

    Prove there is another hit before offering a continuation. A folder's
    count includes its skipped rows. Never invent a global server total.
    """
    priority = {"inbox": 0, "archive": 1, "sentitems": 2}
    folders = sorted((r for r in client.folders() if r["selectable"]),
                     key=lambda r: (priority.get(r.get("special_use"), 3),
                                    r["path"].casefold(), r["folder_id"]))
    rows, skip, total = [], offset, 0
    for index, folder in enumerate(folders, start=1):
        if check_cancelled:
            check_cancelled()
        hits = client.search(folder=folder["folder_id"], limit=max(1, limit - len(rows)),
                             offset=skip, **filters)
        total += client.total_count
        skip = max(0, skip - client.total_count)
        rows.extend(hits)
        if client.next_offset is not None or len(rows) > limit:
            return rows[:limit], offset + limit, dict(folders_checked=index, folders_available=len(folders))
    return rows, None, dict(folders_checked=len(folders), folders_available=len(folders), total_count=total)


def _page(client, name, args, local, check_cancelled):
    limit, offset = args["limit"], args["offset"]
    filters = {k: args[k] for k in ("query", "sender", "subject", "unread_only") if k in args}
    if args.get("received_after") or args.get("received_before"):
        filters.update({k: args[k] for k in ("received_after", "received_before", "time_zone")})
    if args.get("has_attachments"):
        filters["has_attachments"] = True
    method = client.search if name == "search_mail" else client.list_messages
    extra = {}
    gmail_live = not local and getattr(client, "provider", None) == "gmail"
    if name == "search_mail" and not local and not gmail_live and args["folder"].strip().casefold() == "all":
        rows, next_offset, extra = _across_folders(client, filters, limit, offset, check_cancelled)
        extra["order"] = "folder_then_descending_uid"
    else:
        rows = method(folder=args["folder"], offset=offset, limit=limit + 1 if local else limit, **filters)
        if local:
            next_offset = offset + limit if len(rows) > limit else None
            rows = rows[:limit]
        else:
            next_offset = client.next_offset
            extra["total_count"] = client.total_count
    reasons = ["local_cache_only"] if local else []
    if local and args.get("has_attachments"):
        reasons.append("known_attachments_only")
    if next_offset is not None:
        reasons.append("more_pages")
    coverage = dict(returned=len(rows), has_more=next_offset is not None, next_offset=next_offset,
                    partial=bool(reasons), complete=not reasons, incomplete_reasons=reasons,
                    local_only=local, folder=args["folder"])
    coverage.update(extra)
    if name == "search_mail":
        coverage["query_mode"] = "gmail" if gmail_live else "literal"
        if gmail_live and args["folder"].strip().casefold() == "all":
            coverage["scope"] = "allmail"
            coverage["excluded"] = ["spam", "trash"]
        if "time_zone" in filters:
            coverage["time_zone"] = filters["time_zone"]
    return rows, coverage


def _read(client, local_id, args):
    row = dict(client.read(local_id))
    _body_page(row, args, args.get("offset", 0))
    return row


def _batch(client, args, check_cancelled):
    stopped = False
    for local_id in args["local_ids"]:
        if stopped:
            yield dict(local_id=local_id, error="skipped", message="Stopped after a read error.")
            continue
        if check_cancelled:
            check_cancelled()
        try:
            yield _read(client, local_id, args)
        except MailError as exc:
            stopped = exc.code not in bulk.ITEM_ERRORS | {"imap_stale_reference", "message_too_large", "invalid_message"}
            yield dict(local_id=local_id, **exc.as_dict())


def call(client, name, arguments, *, check_cancelled=None):
    """Return the standard source/result envelope, with explicit cache coverage."""
    provider = "gmail" if getattr(client, "provider", None) == "gmail" else "yahoo"
    return execute(client, name, validate(name, arguments, provider=provider), check_cancelled=check_cancelled)


def execute(client, name, args, *, check_cancelled=None):
    """Dispatch arguments already checked by validate before opening the session."""
    local = args.get("source") == "local"
    if isinstance(client, ImapMailbox):
        if not local:
            raise MailError("This request requires an IMAP connection.", code="offline_required")
    elif local:
        client = client.cache

    coverage = dict(partial=True, local_only=True) if local else {}
    if name == "list_folders":
        result = client.folders()
        coverage.update(folders=len(result), partial=local)
    elif name in ("list_messages", "search_mail"):
        result, coverage = _page(client, name, args, local, check_cancelled)
    elif name == "read_message":
        result = _read(client, args.get("email_id", args.get("local_id")), args)
    elif name == "read_messages":
        result = list(_batch(client, args, check_cancelled))
    elif name == "list_attachments":
        result = client.attachments(args["local_id"])
    elif name == "read_attachment":
        result = client.read_attachment(args["local_id"], args["attachment_id"],
                                        offset=args["offset"], limit=args["limit"])
    else:
        raise MailError("Tool unavailable for this IMAP account.", code="tool_unavailable")
    if "detail" in args:
        paths = None
        if name in ("list_messages", "search_mail") and (args["detail"] == "full" or
                                                        "folder_path" in args.get("fields", ())):
            paths = (client if local else client.cache).folder_paths()
        projected = result_view.project(name, result, args["detail"], args.get("fields"), paths)
        if name == "list_folders":
            # IMAP hierarchy containers can appear in LIST but cannot be selected.
            for folder, row in zip(result, projected):
                if "selectable" in folder:
                    row["selectable"] = folder["selectable"]
        result = projected
    response = dict(source="imap-cache" if local else "imap", result=result)
    if coverage:
        response["coverage"] = coverage
    return response
