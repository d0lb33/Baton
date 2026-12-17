"""Baton · Read, search and manage Exchange, Gmail and Yahoo mail."""
import argparse
import base64
import json
import mimetypes
import os
from pathlib import Path
import re
from sqlcipher3 import dbapi2 as sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timezone

from exchange_mail import result_view, search_engine, writing_style
from exchange_mail import __version__, agents, hx_categories, managed, signatures, sync_settings, updates
from exchange_mail import MailError, auth, bulk, deletions, downloads, drafts, message_refs, profiles, sync_service
from exchange_mail.cache import HX_SNAPSHOT, Mailbox, connect, hx_account
from exchange_mail.hx_session import inspect_reply, open_session
from exchange_mail.hx import MAX_DOCUMENT, HxSnapshot, draft_content
from exchange_mail.hx_tools import HxTools, preview_deletion
from exchange_mail.history import History


OUTLOOK_CLIENT_ID = "d3590ed6-52b3-4102-aeff-aad2292ab01c"
DELETE_COMMANDS = {"delete": "delete_messages", "delete-folders": "delete_folders"}
SESSION_WRITES = {**DELETE_COMMANDS, "flag": "set_flag", "category": "set_category",
                  "create-category": "create_category", "delete-category": "delete_category",
                  "create-folder": "create_folder", "rename-folder": "rename_folder",
                  "delete-folder": "delete_folder",
                  "mark-read": "set_read_state", "mark-unread": "set_read_state",
                  "move": "move_message", "attach": "attach_file",
                  "detach": "remove_attachment", "edit-draft": "update_draft"}
BATCH_WRITES = {cmd: batch for batch, single in bulk.TOOLS.items()
                for cmd, tool in SESSION_WRITES.items() if tool == single}


def cli():
    alias = Path(sys.argv[0]).name == "baton"
    parser = argparse.ArgumentParser(prog="baton" if alias else "./mail", description=__doc__, allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Outlook examples (live Hx by default)
  ./mail setup
  ./mail inbox --limit 10
  ./mail search --source auto 'subject:invoice hasattachment:yes'
  ./mail read 12 15
  ./mail move 12 15 --to Archive --preview
  ./mail delete 12 15 --preview
  ./mail delete-folders Projects/Old Reports --preview
  ./mail --allow-writes mark-read 12 15
  ./mail download 12 --skip-inline
  ./mail reply 12 --all --preview
  ./mail --allow-writes reply 12 --request-id followup-12 --body 'Thanks!'
  ./mail --allow-writes move 12 --to Archive
  ./mail --hx-cache folders
  ./mail daemon start --push-only

Gmail examples (sign-in and search)
  ./mail gmail test
  ./mail --account google gmail connect
  ./mail --account google search 'has:attachment newer_than:7d'
  ./mail --account google folders

Yahoo examples (read-only by default)
  ./mail yahoo test --email name@ymail.com
  ./mail --account personal yahoo connect --email name@ymail.com
  ./mail --account personal inbox --limit 5
  ./mail --account personal search --folder inbox 'receipt'
  ./mail --account personal yahoo share
  ./mail --account personal --allow-writes draft --request-id note-1 --subject Note --body Hello
  ./mail --account personal watch --live --push-only

Local writing guide (one account)
  ./mail --account work writing-style set --file style.md --preferred-format markdown
  ./mail --account work writing-style show
  ./mail --account work writing-style disable

Reads preserve unread status. Use --json before the command for structured output.""")
    if alias:
        parser.epilog = parser.epilog.replace("./mail ", "baton ")
    parser.add_argument("--version", action="version", version=("Baton " if alias else "exchange-mail ") + __version__)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--account", metavar="NAME", default=profiles.DEFAULT,
                        help="select a named login (default preserves the original session)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--hx", dest="hx_mode", action="store_true",
                      help="use the offline Hx snapshot, transfers or draft preview")
    mode.add_argument("--hx-cache", "--offline", action="store_true", help="read the selected account's cached mail offline")
    mode.add_argument("--hx-session", metavar="NAME", help="use an installed authorized Hx session provider")
    mode.add_argument("--outlook", dest="hx_session", action="store_const", const="live",
                      help="use the live Outlook Hx provider (default)")
    parser.add_argument("--allow-writes", action="store_true", help="enable mailbox changes for this command only")
    parser.add_argument("--allow-send", action="store_true", help="allow a reviewed IMAP draft submission or the Hx self-test tools")
    commands = parser.add_subparsers(dest="command", required=True)
    service = commands.add_parser("service", help="control the shared MCP worker for this installation")
    service.add_argument("action", choices=("start", "stop", "restart", "status"))
    commands.add_parser("doctor", help="check MCP versions, clients and background sync health")
    commands.add_parser("check-update", help="check the local Homebrew tap or the daily GitHub release cache")
    commands.add_parser("accounts", help="list saved login labels without opening mail")
    for name in ("yahoo", "gmail"):
        account = commands.add_parser(name, help=f"test, connect or share a {name} mailbox")
        account.add_argument("action", choices=("test", "connect", "reconnect", "share", "unshare"))
        account.add_argument("--email", help="full email address")
    settings = commands.add_parser("sync-settings", help="review background sync and history for one mailbox")
    settings.add_argument("mailbox", nargs="?", help="connected mailbox label, alias or address")
    worker = commands.add_parser("sync-worker", help="internal login job for a configured mailbox")
    worker.add_argument("job")
    permissions = commands.add_parser("permissions", help="review and change one mailbox's MCP permissions")
    permissions.add_argument("mailbox", nargs="?", help="connected mailbox label, alias or address")
    manage = commands.add_parser("manage", help="review a profile for multi-account MCP access in Terminal")
    manage.add_argument("action", choices=managed.ACTIONS, nargs="?", default="edit")
    manage.add_argument("--aliases", help="suggest comma-separated aliases for local review")
    manage.add_argument("--client-id", help="authorized application ID for a new sign-in")
    reference = commands.add_parser("reference", help="print the account and portable Outlook email_id")
    reference.add_argument("id", type=int, help="local message number")
    login = commands.add_parser("login", help="sign in with a delegated Entra desktop app")
    login.add_argument("--client-id", help="application ID (required on first sign-in)")
    login.add_argument("--tenant", help="directory ID (default organizations)")
    login.add_argument("--device", action="store_true",
                       help="sign in with a device code instead of a localhost redirect")
    login.add_argument("--hx", action="store_true", default=True,
                       help="compatibility flag, Outlook Hx is already the default")
    setup = commands.add_parser("setup", help="set up a delegated Outlook profile",
                                description="On first use, press Enter for Microsoft Outlook or type an "
                                            "authorized application (client) ID. "
                                            "After first sign-in, choose which apps to connect. "
                                            "Existing profiles reuse their saved ID.")
    setup.add_argument("--client-id", help="application ID to use instead of the prompt or saved ID")
    setup.add_argument("--tenant", help="directory ID (default organizations)")
    registration = setup.add_mutually_exclusive_group()
    registration.add_argument("--agents-only", action="store_true",
                              help="register the server now and add accounts from chat later")
    registration.add_argument("--skip-agents", action="store_true", help="skip the app selection menu")
    flow = setup.add_mutually_exclusive_group()
    flow.add_argument("--device", action="store_true", help="use Microsoft device-code sign-in (default)")
    flow.add_argument("--browser", dest="device", action="store_false",
                      help="use interactive browser sign-in with a localhost redirect")
    setup.set_defaults(command="login", hx=True, setup=True, device=True)
    commands.add_parser("status", help="check live access or show local cache counts")
    commands.add_parser("inspect-reply", help="classify one Hx reply on stdin with --json --hx")
    commands.add_parser("folders", help="list folders or Gmail labels, including empty folders")
    commands.add_parser("categories", help="list Outlook category names and colors live")
    thread = commands.add_parser("thread", help="list the Gmail conversation live, or cached messages for other providers")
    thread.add_argument("id", type=int, help="local message number")
    thread.add_argument("--limit", type=int, default=20)
    thread.add_argument("--offset", type=int, default=0)
    commands.add_parser("tools", help="show available tool schemas with --json")
    call = commands.add_parser("call", allow_abbrev=False, help="invoke a mailbox tool with --json and JSON on stdin")
    call.add_argument("name", help="tool name for the selected account")
    call.add_argument("--confirm", action="store_true", help="confirm a delete tool with preview=false")
    load = commands.add_parser("import", help="replace offline snapshot with mail from a .flows file")
    load.add_argument("file", type=Path)
    load.add_argument("--merge", action="store_true", help="keep unrelated Hx messages and transfers")
    load.add_argument("--include-unlinked", action="store_true",
                      help="also store complete Hx transfers without matching message metadata")
    transfers = commands.add_parser("transfers", help="list complete cached Hx transfers")
    transfers.add_argument("--limit", type=int, default=20)
    transfers.add_argument("--offset", type=int, default=0)
    search = commands.add_parser("search", help="search Outlook, Gmail, Yahoo or cached mail")
    search.add_argument("query", nargs="?", default="", help="Outlook or Gmail query, literal text for Yahoo")
    search.add_argument("--source", choices=("auto", "local", "server"),
                        help="auto uses the server for Gmail and Yahoo and combined results for Outlook, local stays offline")
    search.add_argument("--deep", action="store_true", help="verify more candidates with up to 32 body reads")
    search.add_argument("--fields", type=result_view.field_list, help="comma-separated JSON fields from " +
                        ", ".join(result_view.FIELDS))
    search.add_argument("--subject", default="", help="subject filter")
    search.add_argument("--after", default="", help="received on or after YYYY-MM-DD")
    search.add_argument("--before", default="", help="received before YYYY-MM-DD")
    search.add_argument("--time-zone", default="local", help="local (default), UTC or an IANA time zone for dates")
    search.add_argument("--single-page", action="store_true", help="stop at the first server page")
    search.add_argument("--include-categories", action="store_true",
                        help="fetch missing category names for live hits, local searches stay offline")
    search.add_argument("--from", dest="sender", help="part of sender name or address")
    search.add_argument("--folder", default="all", help="folder name or Hx folder ID")
    search.add_argument("--has-attachments", action="store_true")
    search.add_argument("--unread", action="store_true", help="only messages confirmed unread")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--offset", type=int, default=0)
    for cmd in ("inbox", "drafts", "list"):
        ls = commands.add_parser(cmd, help=f"list {cmd if cmd != 'list' else 'a folder'} newest first")
        if cmd == "list":
            ls.add_argument("folder", help="folder name, Hx folder ID or all for local mail")
        else:
            ls.set_defaults(folder=cmd)
        ls.add_argument("--limit", type=int, default=20)
        ls.add_argument("--offset", type=int, default=0)
    sync = commands.add_parser("sync", help="cache recent messages for offline reading")
    sync.add_argument("--folder", default="inbox")
    sync.add_argument("--limit", type=int, default=20)
    sync.add_argument("--attachments", action="store_true", help="also cache file contents")
    sync.add_argument("--summaries-only", action="store_true", help="refresh summaries without fetching bodies")
    mirror = commands.add_parser("mirror", help="download searchable mail history locally, resuming automatically")
    mirror.add_argument("--folder", default="inbox", help="Inbox (default), Archive, all, path or folder ID")
    mirror.add_argument("--after", default="", help="inclusive start date, YYYY-MM-DD (IMAP server day or Exchange UTC)")
    mirror.add_argument("--before", default="", help="exclusive end date, YYYY-MM-DD (IMAP server day or Exchange UTC)")
    mirror.add_argument("--summaries-only", action="store_true", help="skip the body download phase")
    mirror.add_argument("--attachments", action="store_true", help="cache IMAP attachment bytes alongside bodies")
    mirror.add_argument("--max-requests", type=int, help="pause after this many search pages and body reads (IMAP counts queued messages per batch)")
    mirror.add_argument("--restart", action="store_true", help="rescan this range, keeping existing mail")
    mirror.add_argument("--status", action="store_true", help="check the saved download without network access")
    watch = commands.add_parser("watch", help="watch recent summaries until Ctrl-C (JSON lines with --json)")
    watch.add_argument("--folder", default="inbox", help="a folder name, path, ID or all known folders")
    watch.add_argument("--live", action="store_true", help="watch for Hx or IMAP changes and persist events")
    watch.add_argument("--interval", type=int, help="polling seconds (default 60, or 5 with --live)")
    watch.add_argument("--iterations", type=int, help="stop after this many polls")
    watch.add_argument("--bodies", action="store_true", help="also download missing bodies in each window")
    daemon = commands.add_parser("daemon", help="manage the background sync worker")
    daemon.add_argument("action", choices=("start", "status", "stop", "restart"),
                        help="restart reloads the saved automatic job. Start creates a manual worker.")
    daemon.add_argument("--folder", default="inbox")
    daemon.add_argument("--interval", type=int, default=5, help="fallback polling seconds (minimum 3)")
    daemon.add_argument("--bodies", action="store_true", help="download missing bodies in the window")
    for worker in (watch, daemon):
        worker.add_argument("--push-only", action="store_true",
                            help="require a single-folder push stream, disable polling fallback")
    changes = commands.add_parser("changes", help="read persisted sync events for the active mailbox")
    changes.add_argument("--after", type=int, default=0, help="sequence number from the last page")
    changes.add_argument("--limit", type=int, default=100)
    read = commands.add_parser("read", help="show the body and attachments without marking as read")
    read.add_argument("id", help="local message number or saved email_id")
    read.add_argument("more_ids", metavar="ID", nargs="*", type=int, help="additional local numbers for read-many")
    read.add_argument("--links", action="store_true", help="include link destinations without visiting them")
    batch = commands.add_parser("read-many", help=f"read up to {bulk.LIMIT} messages without marking them read")
    batch.add_argument("ids", type=int, nargs="+", help="local message numbers")
    batch.add_argument("--links", action="store_true", help="include link destinations without visiting them")
    batch.add_argument("--limit", type=int, default=2048, help="characters per body (1–4096)")
    attachments = commands.add_parser("attachments", help="list attachment metadata and availability")
    attachments.add_argument("id", type=int, help="local message number")
    part = commands.add_parser("read-attachment", help="read an attachment page with --json and no disk export")
    part.add_argument("id", type=int, help="local message number")
    part.add_argument("attachment_id", help="attachment id from --json --hx attachments")
    part.add_argument("--offset", type=int, default=0, help="starting byte offset")
    part.add_argument("--limit", type=int, default=32768, help="maximum bytes in this response (1–65536)")
    download = commands.add_parser("download", help="save one or all attachments without overwriting")
    download.add_argument("id", type=int, help="local message number")
    download.add_argument("--transfer", action="store_true",
                          help="treat ID as an Hx transfer number and export as .bin")
    download.add_argument("index", type=int, nargs="?", help="1-based attachment number (default all)")
    download.add_argument("--attachment-id", default="", help="select the exact attachment ID from attachments")
    download.add_argument("--skip-inline", action="store_true", help="omit inline images when downloading all")
    download.add_argument("--dir", type=lambda value: Path(value).expanduser(), default=downloads.default_directory(),
                          help="destination folder (default ~/Downloads/Exchange Mail)")
    signature = commands.add_parser("signature", help="manage encrypted new mail and reply signatures")
    actions = signature.add_subparsers(dest="action", required=True)
    configure = actions.add_parser("set", help="save an inline Markdown signature locally")
    configure.add_argument("--file", required=True, help="UTF-8 Markdown file, or - for stdin")
    logos = configure.add_mutually_exclusive_group()
    logos.add_argument("--logo-file", type=Path, help="embed a local PNG up to 256 KiB (recommended)")
    logos.add_argument("--logo-url", help="public HTTPS image URL (remote images may be blocked)")
    configure.add_argument("--logo-link", help="optional link for the image")
    configure.add_argument("--logo-alt", default="Logo")
    configure.add_argument("--logo-width", type=int, default=80, help="width in pixels")
    for action in (configure, actions.add_parser("clear", help="remove local defaults")):
        action.add_argument("--for", dest="target", choices=(*signatures.SLOTS, "both"), required=True)
    show = actions.add_parser("show", help="inspect saved defaults without contacting Exchange")
    show.add_argument("--for", dest="target", choices=(*signatures.SLOTS, "both"), default="both")
    show.add_argument("--html", action="store_true", help="output rendered signature HTML")
    style = commands.add_parser("writing-style", help="manage the selected account's local writing guide")
    actions = style.add_subparsers(dest="action", required=True)
    actions.add_parser("show", help="show the saved guide and preferences")
    configure = actions.add_parser("set", allow_abbrev=False, help="save a guide or update individual preferences")
    configure.add_argument("--file", metavar="PATH",
                           help=f"UTF-8 Markdown or text file, or - for stdin (up to {writing_style.GUIDE_LIMIT:,} characters)")
    configure.add_argument("--summary", help=f"up to {writing_style.SUMMARY_LIMIT} characters, or an empty string to clear")
    configure.add_argument("--preferred-format", choices=writing_style.FORMATS,
                           help="preferred draft format (default markdown)")
    switch = configure.add_mutually_exclusive_group()
    switch.add_argument("--enable", dest="enabled", action="store_true", default=None, help="enable the saved guide")
    switch.add_argument("--disable", dest="enabled", action="store_false", help="disable the guide without removing it")
    actions.add_parser("enable", help="enable the saved guide")
    actions.add_parser("disable", help="disable the guide without removing it")
    actions.add_parser("clear", help="remove the saved guide and preferences for this account")
    send = commands.add_parser("send-draft", help="submit one IMAP draft with --allow-writes, --allow-send and human review")
    send.add_argument("id", type=int)
    send.add_argument("--expected-revision", required=True)
    draft = commands.add_parser("draft", help="save an unsent draft")
    draft.add_argument("--request-id", help="stable idempotency key required for a live draft")
    draft.add_argument("--subject", required=True)
    draft.add_argument("--preview", type=Path, metavar="FILE",
                       help="with --hx, write a local WBXML content fragment only")
    for name in ("to", "cc", "bcc"):
        draft.add_argument("--" + name, action="append", default=[], help="repeat for multiple recipients")
    body_options(draft)
    reply = commands.add_parser("reply", help="preview or save an unsent reply to a message in its thread")
    reply.add_argument("id", help="parent local message number or saved email_id")
    reply.add_argument("--all", "--reply-all", dest="reply_all", action="store_true", help="use Reply All")
    reply.add_argument("--preview", action="store_true", help="show recipients without creating a draft")
    reply.add_argument("--request-id", help="stable ID required when saving")
    reply.add_argument("--no-quote", action="store_true", help="omit the original message text")
    body_options(reply, required=False)
    for command in (draft, reply):
        command.add_argument("--attach", type=Path, action="append", default=[], metavar="FILE",
                             help="attach a local file to the draft, repeat for more")
    for name in SESSION_WRITES:
        if name == "delete-category":
            cmd = commands.add_parser(name, allow_abbrev=False,
                                      help="preview category deletion, apply with --allow-writes and --confirm",
                                      description=hx_categories.DELETE_WARNING)
            cmd.add_argument("name", help="exact name from categories")
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument("--preview", action="store_true", help="show the target only (default)")
            mode.add_argument("--confirm", action="store_true", help="delete the category from the mailbox list")
            continue
        if name in DELETE_COMMANDS:
            cmd = commands.add_parser(name, allow_abbrev=False,
                                      help="preview moves to Deleted Items, apply with --allow-writes and --confirm")
            if name == "delete":
                cmd.add_argument("ids", type=int, nargs="+", metavar="ID", help="1–25 distinct local message IDs")
            else:
                cmd.add_argument("folders", nargs="+", metavar="FOLDER", help="1–25 full paths or folder IDs")
                cmd.add_argument("--include-contents", action="store_true", help="allow entire trees and unknown counts")
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument("--preview", action="store_true", help="show affected items only (default)")
            mode.add_argument("--confirm", action="store_true", help="move the selected items to Deleted Items")
            continue
        if name == "delete-folder":
            cmd = commands.add_parser(name, allow_abbrev=False,
                                      help="move a custom folder to Deleted Items with --allow-writes")
            cmd.add_argument("folder", help="full folder path or ID from folders")
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument("--preview", action="store_true", help="show affected counts without moving")
            mode.add_argument("--confirm", action="store_true", help="confirm an IMAP move to Trash")
            cmd.add_argument("--include-contents", action="store_true",
                             help="also allow folders with messages, subfolders or unknown counts")
            continue
        cmd = commands.add_parser(name, help="preview or apply to selected IDs with --allow-writes"
                                  if name in BATCH_WRITES else "requires --allow-writes")
        if name == "create-category":
            cmd.add_argument("name", help="new Outlook category name")
            cmd.add_argument("--color", choices=hx_categories.PALETTE, metavar="COLOR", required=True,
                             help="Outlook preset. Choose from " + ", ".join(hx_categories.PALETTE))
            continue
        if name in ("create-folder", "rename-folder"):
            if name == "rename-folder":
                cmd.add_argument("folder", help="current folder path or ID")
            else:
                cmd.add_argument("--parent", default="", help="parent path or ID, omit for top level")
            cmd.add_argument("name", help="new name without path separators")
            continue
        if name in BATCH_WRITES:
            cmd.add_argument("ids", type=int, nargs="+", metavar="ID",
                             help=f"1–{bulk.LIMIT} distinct local message numbers")
            cmd.add_argument("--preview", action="store_true", help="check targets live without writing")
        else:
            cmd.add_argument("id", type=int, help="local message number")
        if name == "flag":
            cmd.add_argument("action", choices=("set", "clear"))
        elif name == "category":
            cmd.add_argument("action", choices=("add", "remove"))
            cmd.add_argument("category", help="existing Gmail label path, Yahoo keyword or Outlook category name")
        elif name == "move":
            cmd.add_argument("--from-folder-id", "--from", default="", help="expected source (default cached parent)")
            cmd.add_argument("--to-folder-id", "--to", required=True, help="destination path, name or folder ID")
        elif name == "attach":
            cmd.add_argument("file", type=Path)
            cmd.add_argument("--content-type", default="application/octet-stream")
        elif name == "detach":
            cmd.add_argument("attachment_id")
        elif name == "edit-draft":
            cmd.add_argument("--parent-id", type=int, help="check this reply parent and retain its formatted quote")
            cmd.add_argument("--expected-subject", required=True)
            guard = cmd.add_mutually_exclusive_group(required=True)
            guard.add_argument("--expected-body")
            guard.add_argument("--expected-revision", help="draft_revision from a fresh read")
            cmd.add_argument("--preserve-quote", action="store_true",
                             help="replace only the authored reply and retain the existing quoted history")
            cmd.add_argument("--subject", required=True)
            body_options(cmd)
    for name in result_view.CLI:
        commands.choices[name].add_argument("--detail", choices=result_view.DETAIL,
                                           help="JSON detail (compact for Outlook search, full elsewhere)")
    return parser


def body_options(cmd, *, required=True):
    cmd.add_argument("--signature", choices=signatures.CHOICES, default="auto",
                     help="use the account default, select a signature or omit it (auto preserves on edits)")
    fmt = cmd.add_mutually_exclusive_group()
    fmt.add_argument("--body-format", choices=("plain", "markdown", "html"), default="plain",
                     help="format the authored body as plain text (default), Markdown or inline-styled HTML")
    fmt.add_argument("--html", dest="body_format", action="store_const", const="html",
                     help="use an HTML fragment with inline styles for colors, typography and layout")
    fmt.add_argument("--markdown", dest="body_format", action="store_const", const="markdown",
                     help="shorthand for --body-format markdown")
    body = cmd.add_mutually_exclusive_group(required=required)
    body.add_argument("--body")
    body.add_argument("--body-file", help="UTF-8 filename, or - to read stdin")


def draft_body(args):
    if args.body_file is None:
        return args.body
    return sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text("utf-8")


def clean(value):
    return "".join(c if c.isprintable() or c in "\n\t" else "" for c in str(value))


def display_recipients(message, role):
    names = message.get("recipient_names", {}).get(role, {})
    return ", ".join(f"{names[a]} <{a}>" if a in names else a for a in message[role])


def save(directory, name, data):
    return write_private(directory / downloads.safe_name(name), data)


def write_private(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise MailError("File already exists. Choose a different destination.") from None
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return str(path)


def tool_arguments():
    payload = sys.stdin.read(1_000_001)
    try:
        if len(payload) > 1_000_000:
            raise ValueError
        arguments = json.loads(payload)
    except (ValueError, RecursionError):
        raise MailError("Provide one JSON object on stdin.", code="invalid_arguments") from None
    return arguments


def export_files(args, attachments, download, *, cached_only=False, prefetch=None):
    attachments = downloads.select(attachments, attachment_id=args.attachment_id,
                                   index=args.index, include_inline=not args.skip_inline)
    if cached_only and any(a.get("cached") is False for a in attachments):
        raise MailError("Missing cached file content. Use read to check which attachments are cached.",
                        code="attachment_not_cached")
    if prefetch:
        prefetch(args.id, [a["id"] for a in attachments])
    paths = []
    for a, name in downloads.named_files(attachments):
        paths.append(write_private(args.dir / name, download(args.id, a["id"])))
    return paths


def execute(args, box):
    if args.command == "mirror":
        return History(box, args.folder, args.after, args.before).report(args.summaries_only)
    if args.command == "tools":
        return HxTools(box).list_tools()
    if args.command == "call":
        reply = HxTools(box).call_tool(args.name, tool_arguments())
        args.search_coverage = reply.get("coverage")
        return reply["result"]
    if args.command == "folders":
        return box.folders()
    if args.command == "thread":
        return box.thread(args.id, limit=args.limit, offset=args.offset)
    if args.command == "status":
        return box.status()
    if args.command == "transfers":
        return box.list_transfers(args.limit, args.offset)
    if args.command == "search":
        options = dict(query=args.query, folder=args.folder, sender=args.sender,
                       has_attachments=args.has_attachments, limit=args.limit, offset=args.offset,
                       unread_only=args.unread, subject=args.subject, received_after=args.after,
                       received_before=args.before, time_zone=args.time_zone)
        if args.hx_cache:
            rows, args.search_coverage = search_engine.local_page(box, options, args.deep)
            return rows
        return box.search(**options)
    if args.command in ("list", "inbox", "drafts"):
        if not 1 <= args.limit <= 1000 or args.offset < 0:
            raise MailError("Use --limit 1–1000 and --offset 0 or greater.")
        return box.list_messages(args.folder, args.limit, args.offset)
    if args.command == "read":
        if isinstance(args.id, str):
            return dict(box.read(message_refs.cached_id(box, args.id)), account=profiles.active, email_id=args.id)
        return box.read(args.id)
    if args.command == "read-many":
        return HxTools(box).call_tool("read_messages", {
            "local_ids": args.ids, "limit": args.limit, "include_links": args.links})["result"]
    if args.command == "attachments":
        return box.attachments(args.id)
    if args.command == "read-attachment":
        return box.read_attachment(args.id, args.attachment_id, offset=args.offset, limit=args.limit)
    if args.command == "download":
        if args.transfer:
            if args.index is not None:
                raise MailError("Transfer numbers identify a single file. Omit the attachment index.")
            return [save(args.dir, f"hx-transfer-{args.id}.bin", box.transfer(args.id))]
        return export_files(args, box.attachments(args.id), box.download, cached_only=True)
    if args.command == "draft":
        if args.preview is None:
            raise MailError("Use --preview FILE to write local draft content in snapshot mode.")
        if args.to or args.cc or args.bcc:
            raise MailError("Hx previews support only subject and body. Omit --to, --cc and --bcc.")
        if args.signature not in ("auto", "none"):
            raise MailError("Historical snapshots do not use account signatures.", code="invalid_mode")
        content = draft_content(args.subject, draft_body(args), body_format=args.body_format)
        write_private(args.preview, content)
        return {"preview": str(args.preview), "bytes": len(content), "saved_to_exchange": False}


def show_attachments(attachments):
    for i, a in enumerate(attachments, 1):
        state = "" if "cached" not in a else " [cached]" if a["cached"] else " [metadata only]"
        name = " ".join(a["name"].split())
        print(clean(f"[{i}] {name}  {a['size'] if a['size'] is not None else '?'} bytes"
                    + (" (inline)" if a["inline"] else "") + state))


def category_text(names):
    return "unknown" if names is None else ", ".join(names) or "none"


def show(command, data):
    if command == "folders":
        server_counts = any("total_count" in row for row in data)
        count_key = "total_count" if server_counts else "session_messages"
        print(("  Server" if server_counts else "  Recent") + "   Cached  Path or folder                    Folder ID")
        for row in data:
            name = " ".join(row.get("path", row["folder"]).split())
            print(clean(f"{row.get(count_key,'-'):>8} {row['messages']:8}  {name:32}  {row['folder_id'] or '-'}"))
    elif command == "status":
        if "session_messages" in data:
            print(f"Hx session returned {data['session_messages']} messages.")
        print(f"Cached {data['messages']} messages, {data['bodies']} bodies, {data['files']} files")
        if data.get("folders"):
            print("Captured " + ", ".join(f"{n} {folder}" for folder, n in data["folders"].items()))
    elif command == "mirror":
        print("History download " + data["state"].replace("_", " "))
        if "messages" in data:
            print("{messages} unique messages, {bodies} saved bodies, {pending} pending, "
                  "{missing} unavailable, {skipped_hits} skipped search hits".format(**data))
            print("Coverage depends on Outlook search. Folder totals have not been verified.")
    elif command == "sync":
        print(f"Synced {data['messages']} messages and {data['files']} files.")
    elif command == "transfers":
        print("    ID        Bytes  Message  File")
        for transfer in data:
            name = " ".join((transfer["name"] or "(unlinked)").split())
            print(clean(f"{transfer['id']:6}  {transfer['size']:11}  {transfer['message'] or '-':>7}  {name}"))
    elif command in ("inbox", "drafts", "list", "search", "thread"):
        print("    ID  U A B R  Date (UTC)        From                        Subject")
        for m in data:
            flags = ("*" if m.get("is_read") is False else " ") + (" +" if m.get("has_attachments") else "  ")
            flags += " •" if m.get("body_cached") else "  "
            flags += " ↩" if m.get("is_replied") is True else "  "
            date = (m.get("received") or m.get("created", ""))[:16].replace("T", " ")
            sender = m.get("from_name") or m.get("from", "")
            subject = " ".join(m.get("subject", "").split()) or "(no subject)"
            labels = m.get("categories")
            suffix = f"  [{category_text(labels)}]" if labels else ""
            if m.get("categories_error"):
                suffix = f"  [categories {m['categories_error']}]"
            if m.get("match", {}).get("verified") is False:
                suffix += "  [unverified]"
            if m.get("cached_only"):
                suffix += "  [cache only]"
            print(clean(f"{m['local_id']:6}  {flags}  {date:16}  {sender[:26]:26}  {subject[:90]}{suffix}"))
            match = m.get("match", {})
            if match.get("excerpt") and match["field"] not in ("subject", "from", "from_name"):
                print(clean("        " + match["field"] + " · " + match["excerpt"]))
        if not data:
            print("(no messages)")
        else:
            print("        * unread   + attachment   • body cached   ↩ replied")
    elif command == "attachments":
        show_attachments(data)
        if not data:
            print("(no attachment metadata)")
    elif command == "read-many":
        for item in data:
            if "error" in item:
                print(clean(f"#{item['local_id']}  {item['message']}"))
                continue
            show("read", item)
            if item["next_offset"] is not None:
                print(f"[More text available with read {item['local_id']}]")
            print()
    elif command == "reference":
        print(f"Account  {data['account']}\nEmail ID  {data['email_id']}")
        print(f"./mail --account {data['account']} --outlook read {data['email_id']}")
    elif command == "read":
        print(clean(f"#{data['local_id']}  {data.get('subject', '(no subject)')}"))
        if data.get("draft_revision"):
            print(clean(f"Draft revision: {data['draft_revision']}"))
        if "is_read" in data:
            print("Read" if data["is_read"] else "Unread")
        if data.get("is_replied") is True:
            print("Replied")
        print(clean(f"Categories: {category_text(data.get('categories'))}"))
        if data.get("truncated") or data.get("partial"):
            print("[Incomplete message returned by Outlook]")
        if data.get("from"):
            address, name = data["from"], data.get("from_name")
            sender = f"{name} <{address}>" if name and name != address and name.isprintable() else address
            print(clean(f"From: {sender}"))
        for role in (*drafts.ROLES, "reply_to"):
            if data.get(role):
                label = "Reply-To" if role == "reply_to" else role.title()
                print(clean(f"{label}: {display_recipients(data, role)}"))
        if data.get("received"):
            print(clean(f"Received: {data['received']}"))
        show_attachments(data.get("attachments", []))
        if data.get("has_attachments") and not data.get("attachments"):
            print("(attachment metadata unavailable)")
        print()
        if "body" not in data and data.get("preview"):
            print("[Preview only]")
            print(clean(data["preview"]))
        else:
            print(clean(data.get("body", "(body unavailable in this snapshot or cache)") or "(empty body)"))
        if data.get("links"):
            print("\nLinks in this message")
            for link in data["links"]:
                print(clean(f"  {link['label']}  {link['url']}"))
        if data.get("links_truncated"):
            print("[Additional links omitted]")
    elif command == "download":
        for path in data:
            print(clean(path))
    elif command in ("categories", "create-category", "delete-category"):
        for row in data if command == "categories" else [data]:
            color = row["color"] or "unknown"
            print(clean(f"{row.get('outcome', '')}  {row['name']}  ({color}, code {row['color_code']})".lstrip()))
            if row.get("warning"):
                print(row["warning"])
    elif command in ("create-folder", "rename-folder"):
        print(clean(f"{data['outcome']}  {data['path']}  {data['folder_id']}"))
    elif command == "delete-folder":
        count = data["total_count"] if data["total_count"] is not None else "unknown"
        print(clean(f"{data['outcome']}  {data['previous_path']} -> {data['destination']}  {data['folder_id']}"))
        print(f"Messages: {count}  Subfolders: {data['subfolders']}")
        if data["outcome"] == "would_move" and data["requires_include_contents"]:
            print("Moving this tree also requires --include-contents.")
    elif command == "reply" or (command == "draft" and "outcome" in data):
        if "outcome" in data:
            print(f"Draft #{data['local_id']}  {data['outcome']}")
        if "parent_local_id" in data:
            print(clean(f"Reply to #{data['parent_local_id']}  {data['subject']}"))
            if data.get("parent_verified"):
                print("The selected reply parent was verified.")
            elif "parent_verified" in data:
                print("Conversation matched. Exact parent could not be verified.")
        for role in drafts.ROLES:
            if data.get(role):
                print(clean(f"{role.title()}  {display_recipients(data, role)}"))
        for file in data.get("uploads", []):
            print(clean(f"  {file['name']}  {file['outcome']}"))
    elif command in DELETE_COMMANDS:
        messages = data["affected_messages"] if data["affected_messages"] is not None else "unknown"
        print(f"{'Preview' if data['preview'] else 'Selection'} · {messages} messages · "
              f"{data['affected_folders']} folders · Deleted Items")
        for item in data["results"]:
            label = f"#{item['local_id']}  " if "local_id" in item else ""
            detail = item.get("message") or item.get("subject") or ""
            print(clean(f"{label}{item['previous_path']}  {item['outcome']}  {detail}").rstrip())
        if data["preview"] and data["requires_include_contents"]:
            print("Moving this selection also requires --include-contents.")
        print(", ".join(f"{n} {outcome}" for outcome, n in data["counts"].items()))
    elif command == "category":
        for item in data.get("results", [data]):
            detail = item.get("message") or category_text(item.get("categories"))
            if "expected_categories" in item:
                detail += " -> " + category_text(item["expected_categories"])
            print(clean(f"#{item['local_id']}  {item['outcome']}  {detail}"))
        if "counts" in data:
            print(", ".join(f"{count} {outcome}" for outcome, count in data["counts"].items()))
    elif command in BATCH_WRITES and "results" in data:
        if data["preview"]:
            print("Preview only")
        for item in data["results"]:
            detail = item.get("message", item.get("subject", ""))
            print(clean(f"#{item['local_id']}  {item['outcome']}  {detail}").rstrip())
        print(", ".join(f"{count} {outcome}" for outcome, count in data["counts"].items()))
    elif command in SESSION_WRITES:
        suffix = "  " + data["attachment_id"] if "attachment_id" in data else ""
        print(clean(f"#{data['local_id']}  {data['outcome']}{suffix}"))
    elif command == "draft":
        print(clean(f"Local Hx content preview written to {data['preview']}. No Exchange draft was created."))
    elif command == "import":
        print("Imported " + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in data.items()))
    elif command == "login":
        print("Signed in to Microsoft.")


def validate_session_mode(args, *, imap=False):
    cmd = args.command
    if cmd == "read" and args.more_ids:
        if not re.fullmatch(r"[0-9]{1,19}", args.id):
            raise MailError("Use local message numbers for batch reads.", code="invalid_arguments")
        args.ids, args.limit = [int(args.id), *args.more_ids], 2048
        cmd = args.command = "read-many"
    if cmd in BATCH_WRITES or cmd == "delete":
        bulk.validate_ids(args.ids)
    if cmd in DELETE_COMMANDS or cmd == "delete-category" or (imap and cmd == "delete-folder"):
        args.preview = not args.confirm
    if cmd == "call" and args.confirm and (args.name not in deletions.CONFIRMED_TOOLS or not args.allow_writes):
        raise MailError("--confirm requires a deletion tool and --allow-writes.", code="invalid_arguments")
    if cmd in ("import", "inspect-reply", "transfers") or getattr(args, "transfer", False):
        if not args.hx_mode:
            raise MailError("Use --hx for offline captures and transfers.", code="invalid_mode")
    elif cmd != "login" and not (args.hx_mode or args.hx_cache) and args.hx_session is None:
        args.hx_session = "live"
    if getattr(args, "attach", None) and not args.hx_session:
        raise MailError("Use --outlook for draft attachments.", code="invalid_mode")
    if cmd == "reply":
        if not args.hx_session:
            raise MailError("Use --outlook to reply to a message.", code="invalid_mode")
        if re.fullmatch(r"[0-9]{1,19}", args.id) and 0 < int(args.id) < 2**63:
            args.id = int(args.id)
        elif not re.fullmatch(r"(?:imap1|gmail1)\..+" if imap else message_refs.PATTERN, args.id):
            raise MailError("Use a parent message number or email_id.", code="invalid_arguments")
        if args.preview:
            if args.body is not None or args.body_file or args.attach or args.request_id:
                raise MailError("Preview only takes the parent ID and optional --all.", code="invalid_arguments")
        elif not args.allow_writes:
            raise MailError("Use --preview or --allow-writes to save a reply.", code="writes_disabled")
        elif not args.request_id or not (args.body or args.body_file):
            raise MailError("Saving a reply requires --request-id and --body or --body-file.", code="invalid_draft")
    if cmd == "reference" or (cmd == "read" and str(args.id).startswith(("imap1.", "gmail1.") if imap else "hx1.")):
        if args.hx_mode or (cmd == "reference" and args.hx_cache):
            raise MailError("Use --outlook for portable references.", code="invalid_mode")
    elif cmd == "read":
        if not re.fullmatch(r"[0-9]{1,19}", str(args.id)) or not 0 < int(args.id) < 2**63:
            raise MailError("Supply a message number or a saved email_id.", code="invalid_arguments")
        args.id = int(args.id)
    if cmd == "download" and ((args.attachment_id and args.index is not None)
                              or (args.transfer and (args.attachment_id or args.skip_inline))):
        raise MailError("Choose one attachment selector or use --transfer alone.", code="invalid_arguments")
    if cmd == "read-many":
        if not (args.hx_session or args.hx_cache):
            raise MailError("Use --outlook or --hx-cache with read-many.", code="invalid_mode")
        bulk.validate_ids(args.ids)
        if not 1 <= args.limit <= 4096:
            raise MailError("Use --limit 1–4096.", code="invalid_arguments")
    if getattr(args, "push_only", False):
        if ((cmd == "watch" and not args.live) or (cmd == "daemon" and args.action != "start")
                or args.folder.strip().casefold() in ("all", "unknown")):
            raise MailError("Use --push-only with daemon start or watch --live and one folder.",
                            code="invalid_mode")
    if cmd in ("daemon", "changes") or (cmd == "watch" and args.live):
        if (args.hx_mode or args.allow_writes
                or args.allow_send or (args.hx_cache and cmd != "changes")):
            raise MailError("Use a read-only Hx session for this command.", code="invalid_mode")
        if cmd == "changes" and args.hx_cache:
            return
        if cmd == "daemon" and not 3 <= args.interval <= 86400:
            raise MailError("Use a 3–86400 second interval.", code="invalid_arguments")
    if cmd == "search" and (args.fields or args.detail) and not args.json:
        raise MailError("Use --json before search to select fields or detail.", code="invalid_arguments")
    if cmd == "search" and args.source and not (args.hx_session or (args.hx_cache and args.source == "local")):
        raise MailError("Search sources require a live profile or --hx-cache --source local.", code="invalid_mode")
    if cmd == "mirror":
        if args.attachments and (not imap or args.summaries_only):
            raise MailError("Mirror attachments require an IMAP profile and message bodies.", code="invalid_arguments")
        if (not (args.hx_session or (args.hx_cache and args.status)) or args.allow_writes or args.allow_send
                or (args.status and (args.restart or args.max_requests is not None))):
            raise MailError("Use a read-only Hx session for mirror or --hx-cache mirror --status.",
                            code="invalid_mode")
        if args.max_requests is not None and args.max_requests < 1:
            raise MailError("Use a positive request limit.", code="invalid_arguments")
    if cmd == "watch":
        if not args.hx_session or args.allow_writes or args.allow_send:
            raise MailError("Use watch with a read-only --hx-session.", code="invalid_mode")
        minimum = 3 if args.live else 15
        if args.interval is None:
            args.interval = 5 if args.live else 60
        if not minimum <= args.interval <= 86400 or (args.iterations is not None and args.iterations < 1):
            raise MailError(f"Use a {minimum}–86400 second interval and positive iterations.", code="invalid_arguments")
    if cmd == "sync" and args.summaries_only and not 1 <= args.limit <= 2000:
        raise MailError("Select 1–2000 summaries.", code="invalid_page")
    if cmd == "sync" and args.summaries_only and (not args.hx_session or args.attachments):
        raise MailError("Use --summaries-only with an Hx session and without --attachments.", code="invalid_mode")
    if cmd == "search" and not (args.hx_session or args.hx_cache) and (args.subject or args.after or args.before):
        raise MailError("Use live Hx search or --hx-cache for these filters.", code="invalid_mode")
    if args.hx_cache:
        allowed = {"status", "mirror", "folders", "thread", "tools", "call", "list", "inbox", "drafts", "read-many",
                   "read", "attachments", "download", "search", "read-attachment"}
        if (cmd not in allowed or getattr(args, "transfer", False) or args.allow_writes or args.allow_send
                or (cmd in ("tools", "call", "read-attachment") and not args.json)):
            raise MailError("Use --hx-cache for stored mail only and --json for tools and byte ranges.",
                            code="invalid_mode")
    if args.hx_session is None:
        if args.hx_mode:
            if cmd not in ("status", "folders", "thread", "tools", "call", "list", "inbox", "drafts", "read",
                           "draft", "attachments", "download", "transfers", "search", "read-attachment",
                           "import", "inspect-reply"):
                raise MailError("This operation is unavailable for Hx captures.", code="invalid_mode")
            if cmd in ("tools", "call", "read-attachment") and not args.json:
                raise MailError("This operation requires --json.", code="invalid_mode")
        if (args.allow_writes or args.allow_send or cmd in SESSION_WRITES
                or getattr(args, "request_id", None) is not None):
            raise MailError("This option requires --hx-session NAME.", code="invalid_mode")
        return
    if not args.hx_session.strip() or cmd in ("login", "import", "transfers") or getattr(args, "transfer", False):
        raise MailError("Unsupported Hx session command.", code="invalid_mode")
    if cmd in ("tools", "call", "read-attachment") and not args.json:
        raise MailError("This operation requires --json.", code="invalid_mode")
    if not imap and cmd == "send-draft":
        raise MailError("send-draft requires an IMAP profile.", code="invalid_mode")
    if imap and cmd == "send-draft" and not (args.allow_send and args.allow_writes):
        raise MailError("Sending requires --allow-writes and --allow-send.", code="writes_disabled")
    if args.allow_send and (not args.allow_writes or (cmd not in ("tools", "call") and not (imap and cmd=="send-draft"))):
        raise MailError("Self-test tools require --allow-writes --allow-send and tools or call.",
                        code="invalid_mode")
    if ((cmd in SESSION_WRITES or cmd == "draft") and not args.allow_writes
            and not ((cmd in BATCH_WRITES or cmd in DELETE_COMMANDS or cmd in ("delete-folder", "delete-category"))
                     and args.preview)):
        raise MailError("Mailbox changes require --allow-writes.", code="writes_disabled")
    if cmd == "draft":
        if args.preview is not None or not args.request_id:
            raise MailError("Provide --request-id and omit --preview to save a draft.", code="invalid_draft")
        drafts.recipients(args.to, args.cc, args.bcc)
    if hasattr(args, "folder") and (not args.folder.strip() or len(args.folder) > 1024):
        raise MailError("Select a folder by path, name or ID.", code="invalid_folder")


def execute_session(args, client):
    cmd = args.command
    tools = HxTools(client, allow_writes=args.allow_writes, allow_send=args.allow_send)

    def call(tool_name, **fields):
        reply = tools.call_tool(tool_name, fields)
        return reply["source"], reply["result"]

    if cmd == "mirror":
        if args.status:
            return "hx-cache", execute(args, client.cache)
        def progress(kind, count):
            if not args.json and (kind == "pages" or count % 25 == 0):
                print(f"History {kind} processed · {count}", file=sys.stderr, flush=True)
        history = History(client.cache, args.folder, args.after, args.before)
        return "hx-search", history.run(client, summaries_only=args.summaries_only,
                                        restart=args.restart, max_requests=args.max_requests, progress=progress)
    if cmd == "tools":
        return "hx-session", tools.list_tools()
    if cmd == "call":
        reply = tools.call_tool(args.name, args.payload if hasattr(args, "payload") else tool_arguments(),
                                confirm_delete=(lambda _: True) if args.confirm else None)
        return reply["source"], reply["result"]
    if cmd == "status":
        return "hx-session", dict(client.cache.status(), exchange_checked=True, session_messages=client.session_count)
    if cmd == "folders":
        return "hx-session", client.folders()
    if cmd == "search" and client.supports_search:
        return call("search_mail", query=args.query, folder=args.folder, subject=args.subject,
                    source=args.source or "auto", deep=args.deep, sender=args.sender or "",
                    received_after=args.after, received_before=args.before,
                    time_zone=args.time_zone, auto_page=not args.single_page,
                    **({"include_categories": True} if args.include_categories else {}),
                    has_attachments=args.has_attachments, unread_only=args.unread, limit=args.limit, offset=args.offset)
    if cmd == "search" and (args.subject or args.after or args.before or args.source):
        raise MailError("Provider does not support live search.", code="unsupported_hx_operation")
    if cmd in ("thread", "search"):
        return "hx-cache", execute(args, client.cache)
    if cmd in ("inbox", "drafts", "list"):
        return "hx-channel", client.list_messages(args.folder, args.limit, args.offset)
    if cmd == "sync":
        if args.summaries_only:
            return "hx-channel", {"messages": client.session_count, "files": 0, "summaries_only": True}
        return "hx-channel", client.sync(args.folder, args.limit, args.attachments)
    if cmd == "read":
        return "hx-channel", client.read_with_reference(args.id)
    if cmd == "reference":
        return call("get_message_reference", local_id=args.id)
    if cmd == "read-many":
        return call("read_messages", local_ids=args.ids, limit=args.limit, include_links=args.links)
    if cmd == "attachments":
        return call("list_attachments", local_id=args.id)
    if cmd == "read-attachment":
        return call("read_attachment", local_id=args.id, attachment_id=args.attachment_id,
                    offset=args.offset, limit=args.limit)
    if cmd == "download":
        source, files = call("list_attachments", local_id=args.id)
        return source, export_files(args, files, client.cache.download, prefetch=client.cache_files)
    if cmd in ("draft", "reply"):
        if cmd == "reply":
            target = "local_id" if isinstance(args.id, int) else "email_id"
            fields = {target: args.id, "reply_all": args.reply_all}
            if args.preview:
                return call("preview_reply", **fields)
            fields["quote"] = not args.no_quote
        else:
            fields = dict(subject=args.subject, to=args.to, cc=args.cc, bcc=args.bcc)
        files = []
        if args.attach:
            client.require_tool("attach_file")
            for path in args.attach:
                if (not path.is_file() or not 0 < path.stat().st_size <= MAX_DOCUMENT - 4096
                        or any(path.name.casefold() == other.name.casefold() for other in files)):
                    raise MailError("Use nonempty files with distinct names under 32 MiB.", code="invalid_attachment")
                files.append(path)
        source, result = call("create_draft" if cmd == "draft" else "create_reply_draft",
                              request_id=args.request_id, body=draft_body(args), body_format=args.body_format,
                              signature=args.signature, **fields)
        for path in files:
            try:
                media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                with path.open("rb") as stream:
                    part = client.attach(result["local_id"], name=path.name, data=stream.read(MAX_DOCUMENT),
                                         content_type=media)
                result.setdefault("uploads", []).append(dict(part, name=path.name))
            except (MailError, OSError) as exc:
                raise MailError(f"Draft #{result['local_id']} exists. Check attachments before retrying "
                                "with the same request ID.", code="draft_attachment_incomplete") from exc
        return source, result
    if cmd == "edit-draft":
        expected = ({"expected_revision": args.expected_revision} if args.expected_revision is not None
                    else {"expected_body": args.expected_body})
        return call("update_draft", local_id=args.id, expected_subject=args.expected_subject,
                    subject=args.subject, body=draft_body(args), body_format=args.body_format,
                    preserve_quote=args.preserve_quote, signature=args.signature, **expected,
                    **({"parent_local_id": args.parent_id} if args.parent_id is not None else {}))
    if cmd in BATCH_WRITES:
        if cmd == "flag":
            fields = dict(flagged=args.action == "set")
        elif cmd == "category":
            fields = dict(category=args.category, add=args.action == "add")
        elif cmd == "move":
            fields = dict(from_folder_id=args.from_folder_id, to_folder_id=args.to_folder_id)
        else:
            fields = dict(is_read=cmd == "mark-read")
        if args.preview:
            return "hx-channel", bulk.run(client, BATCH_WRITES[cmd], local_ids=args.ids, preview=True, **fields)
        if len(args.ids) == 1:
            return call(SESSION_WRITES[cmd], local_id=args.ids[0], **fields)
        return call(BATCH_WRITES[cmd], local_ids=args.ids, preview=False, **fields)
    if cmd == "categories":
        return call("list_categories")
    if cmd == "create-category":
        return call("create_category", name=args.name, color=args.color)
    if cmd == "delete-category":
        if args.preview:
            return "hx-channel", hx_categories.delete(client, args.name)
        reply = tools.call_tool("delete_category", dict(name=args.name, preview=False), confirm_delete=lambda _: True)
        return reply["source"], reply["result"]
    if cmd == "create-folder":
        return call("create_folder", name=args.name, parent=args.parent)
    if cmd == "rename-folder":
        return call("rename_folder", folder=args.folder, name=args.name)
    if cmd in DELETE_COMMANDS:
        fields = (dict(local_ids=args.ids) if cmd == "delete" else
                  dict(folders=args.folders, include_contents=args.include_contents))
        name = DELETE_COMMANDS[cmd]
        if args.preview:
            return "hx-channel", preview_deletion(client, name, **fields)
        reply = tools.call_tool(name, dict(fields, preview=False), confirm_delete=lambda _: True)
        return reply["source"], reply["result"]
    if cmd == "delete-folder":
        if args.preview:
            return "hx-channel", preview_deletion(client, "delete_folder", folder=args.folder)
        return call("delete_folder", folder=args.folder, preview=False, include_contents=args.include_contents)
    if cmd == "attach":
        client.require_tool("attach_file")
        if not args.file.is_file():
            raise MailError("Choose a regular file.", code="invalid_attachment")
        with args.file.open("rb") as stream:
            data = stream.read(MAX_DOCUMENT - 4096 + 1)
        return "hx-channel", client.attach(args.id, name=args.file.name, data=data, content_type=args.content_type)
    if cmd == "detach":
        return call("remove_attachment", local_id=args.id, attachment_id=args.attachment_id)
    raise MailError("Unsupported Hx session command.", code="invalid_mode")


def watch_summaries(args, db):
    """Poll sequentially. Disappearing from the latest window is not proof of deletion."""
    previous = account = None
    iteration = 0
    while args.iterations is None or iteration < args.iterations:
        with open_session(db, args.hx_session, folder=args.folder, expected_account=account) as client:
            account = client.cache.account
            current = client.summary_versions(args.folder)
            fetched = 0
            if args.bodies:
                for local in current:
                    if "body" not in client.cache.read(local):
                        client.read(local)
                        fetched += 1
            coverage = client.coverage
        iteration += 1
        result = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "iteration": iteration, "messages": len(current), "baseline": previous is None}
        if args.bodies:
            result["body_requests"] = fetched
        if previous is not None:
            result.update(entered=len(current.keys() - previous.keys()),
                          left=len(previous.keys() - current.keys()),
                          changed=sum(current[k] != previous[k] for k in current.keys() & previous.keys()))
        if args.json:
            print(json.dumps(dict(source="hx-channel", result=result, coverage=coverage)), flush=True)
        else:
            delta = ("baseline" if previous is None else
                     "{entered} entered, {changed} changed, {left} left".format(**result))
            print(f"{result['checked_at']}  {len(current)} recent summaries ({delta})", flush=True)
        previous = current
        if iteration != args.iterations:
            time.sleep(args.interval)


def sync_command(args, *, imap_identity=None):
    def emit(data):
        if args.json:
            if args.command == "changes" and args.detail:
                data = result_view.project("list_changes", data, args.detail)
            payload = {"source": "imap-sync" if imap_identity else "hx-sync", "result": data}
            if imap_identity:
                payload["account"] = profiles.active
            print(json.dumps(payload, separators=(",", ":")), flush=True)
        elif "events" in data:
            for event in data["events"]:
                suffix = f"  #{event['local_id']}" if event["local_id"] else ""
                if "is_read" in event:
                    suffix += "  read" if event["is_read"] else "  unread"
                if "to_folder_id" in event:
                    suffix += "  moved to " + event["to_folder_id"]
                print("{seq}  {scope}  {kind}".format(**event) + suffix)
            print(f"Next cursor {data['next_cursor']}" + (" (more available)" if data["more"] else ""))
        else:
            print(clean("  ".join(f"{k}={v}" for k, v in data.items())), flush=True)

    if args.command == "watch":
        return sync_service.run_loop(args.hx_session, args.folder, args.interval, args.bodies,
                                     emit, threading.Event(), iterations=args.iterations, push_only=args.push_only,
                                     **(dict(account=imap_identity, poll_only=not args.live) if imap_identity else {}))
    if args.command == "daemon":
        if args.action == "restart":
            if args.bodies or args.folder != "inbox" or args.interval != 5 or args.hx_session != "live":
                raise MailError("Restart uses saved sync settings only.", code="invalid_mode")
            result = sync_settings.restart()
            return emit(result) if args.json else print("Sync restart requested. Check exchange-mail daemon status.")
        if args.action == "status":
            identity = imap_identity or (hx_account(auth.session()["account"]) if auth.SESSION.is_file() else None)
            report = sync_settings.status(identity, cli=True, include_totals=args.json)
            return emit(report) if args.json else print(report["display"])
        state = sync_service.control(args.action, args.hx_session, args.folder, args.interval, args.bodies,
                                     push_only=args.push_only)
        return emit({k: v for k, v in state.items() if k not in ("instance", "identity")})
    with closing(connect()) as db:
        if imap_identity:
            from exchange_mail.imap_client import ImapMailbox
            from exchange_mail.imap_account import provider_name
            return emit(sync_service.changes(ImapMailbox(db, imap_identity, provider=provider_name()), args.after, args.limit))
        if args.hx_cache:
            box = Mailbox(db, hx_account(auth.session()["account"]))
            return emit(sync_service.changes(box, args.after, args.limit))
        with open_session(db, args.hx_session, initialize=False) as client:
            emit(sync_service.changes(client.cache, args.after, args.limit))


def main():
    first_run = len(sys.argv) == 1 and sys.stdin.isatty() and not auth.SESSION.is_file()
    args = cli().parse_args(["setup"] if first_run else None)
    if args.command in ("service", "doctor"):
        from exchange_mail import service
        return service.cli(args.action if args.command == "service" else "doctor", args.json)
    if args.command == "check-update":
        if args.hx_mode or args.hx_cache:
            raise MailError("Update checks require online mode.", code="invalid_mode")
        info = updates.check()
        if args.json:
            print(json.dumps(info))
            return
        print(f"Installed {__version__}. Update status is {info['status']}.")
        local = info.get("source") == "local-homebrew"
        if "latest" in info:
            source = "Local Homebrew tap" if local else "GitHub release"
            print(f"{source} · {info['latest']}")
        elif local and info["status"] == "unavailable":
            print("Check that the original local tap is still mounted and readable.")
        if "url" in info:
            print(info["url"])
        if "command" in info:
            print(info["command"])
            print("MCP relays refresh automatically. For pre-0.6 clients, reconnect Outlook or quit and reopen the host once.")
        return
    if args.command == "sync-worker":
        return sync_settings.run(args.job)
    if args.command == "sync-settings":
        if args.json or args.hx_mode or args.hx_cache or args.hx_session or not sys.stdin.isatty():
            raise MailError("Run exchange-mail sync-settings in an interactive terminal.", code="invalid_mode")
        try:
            if args.account != profiles.DEFAULT:
                if args.mailbox:
                    raise MailError("Choose one mailbox.", code="invalid_arguments")
                with profiles.select(args.account):
                    return sync_settings.review(managed.current()[0])
            return sync_settings.choose(args.mailbox)
        except EOFError:
            print("Sync settings unchanged.")
            return
    if args.command == "permissions":
        if args.json or args.hx_mode or args.hx_cache or args.hx_session or not sys.stdin.isatty():
            raise MailError("Run exchange-mail permissions in an interactive terminal.", code="invalid_mode")
        if args.account != profiles.DEFAULT and args.mailbox:
            raise MailError("Choose just one mailbox.", code="invalid_arguments")
        try:
            return managed.permissions(args.mailbox or (args.account if args.account != profiles.DEFAULT else None))
        except EOFError:
            print("Mailbox permissions unchanged.")
            return
    if args.command == "accounts":
        names = profiles.inventory()
        print(json.dumps({"source": "local", "result": names}) if args.json else
              "\n".join(names) or "No saved logins.")
        return
    if args.account != profiles.DEFAULT and (args.hx_mode or args.command == "import"):
        raise MailError("Snapshots do not use named accounts.", code="invalid_mode")
    with profiles.select(args.account):
        try:
            return run(args)
        except auth.LoginRequired as exc:
            if profiles.active == profiles.DEFAULT:
                raise
            message = str(exc).replace("./mail ", f"./mail --account {profiles.active} ")
            raise auth.LoginRequired(f"Account {profiles.active} · {message}") from None


def setup_client_id(args):
    """Collect configuration in a terminal only. The normal login handles Microsoft sign-in."""
    client_id = args.client_id
    if client_id is None:
        if auth.SESSION.is_file():
            return None
        if args.json or not sys.stdin.isatty():
            raise MailError("First setup requires --client-id ID or an interactive terminal.",
                            code="hx_app_required")
        print(f"Outlook setup for {profiles.active}. Use an application authorized for your account.",
              file=sys.stderr)
        print(f"Press Enter to use Microsoft Outlook ({OUTLOOK_CLIENT_ID}) or type another "
              "Microsoft Entra application (client) ID: ", end="", file=sys.stderr, flush=True)
        try:
            client_id = input()
        except EOFError:
            raise MailError("Setup cancelled. No client ID entered.", code="setup_cancelled") from None
        if client_id == "":
            client_id = OUTLOOK_CLIENT_ID
    client_id = client_id.strip()
    if not client_id:
        raise MailError("Enter an application (client) ID to continue.", code="hx_app_required")
    auth.validate_hx_app(client_id)
    return client_id


def _style_guide(filename):
    """Bound the read even on a pipe, and decode independently of the shell locale."""
    maximum = writing_style.GUIDE_LIMIT
    byte_limit = maximum * 4 + 4  # UTF-8, optional BOM and one excess byte
    try:
        if filename == "-":
            raw = sys.stdin.buffer.read(byte_limit) if hasattr(sys.stdin, "buffer") else sys.stdin.read(maximum + 2)
        else:
            with Path(filename).expanduser().open("rb") as stream:
                raw = stream.read(byte_limit)
        guide = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw.removeprefix("\ufeff")
    except (OSError, UnicodeError, RuntimeError):
        raise MailError("Cannot read the writing guide. Use a UTF-8 Markdown or text file, or - for stdin.",
                        code="invalid_arguments") from None
    if len(guide) > maximum:
        raise MailError(f"Writing guides are limited to {maximum:,} characters.", code="invalid_style")
    return guide


def writing_style_command(args):
    if args.hx_mode:
        raise MailError("Select a signed-in profile for writing styles.", code="invalid_mode")
    identity, _ = managed.current()
    if args.action == "show":
        profile = writing_style.load(identity)
    elif args.action == "clear":
        profile = writing_style.clear(identity)
    elif args.action == "set":
        guide = _style_guide(args.file) if args.file is not None else None
        profile = writing_style.set_style(identity, guide=guide, summary=args.summary,
                                          preferred_format=args.preferred_format, enabled=args.enabled)
    else:
        profile = writing_style.set_style(identity, enabled=args.action == "enable")

    if args.json:
        result = profile if args.action in ("show", "clear") else writing_style.brief(profile)
        print(json.dumps(dict(source="local", account=profiles.active, result=result)))
    elif args.action == "clear":
        print(f"Writing style cleared for {profiles.active}.")
    elif not profile:
        print(f"No writing style configured for {profiles.active}.")
    else:
        state = "enabled" if profile["enabled"] else "disabled"
        print(f"Writing style {state} for {profiles.active} · {profile['preferred_format']}")
        if args.action == "show":
            if profile.get("summary"):
                print(clean(profile["summary"]))
            print()
            print(clean(profile["guide"]))


def signature_command(args):
    if args.hx_mode:
        raise MailError("Select a signed-in profile for signatures.", code="invalid_mode")
    identity, _ = managed.current()
    if args.action == "show":
        saved = signatures.load(identity)
        result = {slot: entry for slot, entry in saved.items() if args.target in (slot, "both")}
        if args.html:
            result = {slot: signatures.render(slot, **entry).html for slot, entry in result.items()}
        else:
            result = signatures.public(result)
    else:
        entry = None
        if args.action == "set":
            source = sys.stdin.read() if args.file == "-" else Path(args.file).read_text("utf-8")
            entry = dict(markdown=source.strip(), logo_url=args.logo_url, logo_link=args.logo_link,
                         logo_alt=args.logo_alt, logo_width=args.logo_width)
            if args.logo_file:
                with args.logo_file.open("rb") as stream:
                    entry["logo_png"] = base64.b64encode(stream.read(256 * 1024 + 1)).decode()
        result = {"signatures": signatures.change(identity, args.target, entry)}
    if args.json:
        print(json.dumps({"source": "local", "result": result}))
    elif args.action == "show":
        if args.html:
            print("\n".join(result.values()))
        elif not result:
            print("No signature configured.")
        else:
            for slot, entry in result.items():
                print(f"[{slot}]")
                if entry.get("embedded_logo"):
                    print(f'{entry["logo_alt"]} ({entry["logo_width"]}px) · embedded PNG')
                if entry.get("logo_url"):
                    print(f'{entry["logo_alt"]} ({entry["logo_width"]}px) · {entry["logo_url"]}')
                print(entry["markdown"])
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def imap_command(args):
    from exchange_mail import imap_account, imap_cli, imap_operations, mail_provider
    if args.hx_session:
        raise MailError("Omit the Exchange flags for an IMAP profile.", code="invalid_mode")
    validate_session_mode(args, imap=True)
    command = args.command
    profile = imap_account.load()
    identity, provider = profile["identity"], profile.get("provider", "yahoo")
    if command in ("daemon", "watch", "changes"):
        return sync_command(args, imap_identity=identity)
    fields = {}
    attachments = []
    tool = {"status": "mail_status", "read": "read_message", "read-attachment": "read_attachment",
            "attachments": "list_attachments", **result_view.CLI}.get(command)
    if command in SESSION_WRITES or command in ("draft", "reply", "send-draft"):
        tool, fields, attachments = imap_cli.write_fields(args, SESSION_WRITES.get(command), draft_body)
    elif command == "thread":
        fields.update(local_id=args.id, limit=args.limit, offset=args.offset)
    elif command == "reference":
        tool = "get_message_reference"
        fields.update(local_id=args.id)
    elif command == "call":
        tool = args.name
        fields = tool_arguments()
    elif command in ("inbox", "list", "drafts", "search"):
        fields.update(folder=args.folder, limit=args.limit, offset=args.offset)
        if command == "search":
            if args.deep or args.include_categories:
                raise MailError("Use IMAP provider search filters. Omit --deep and --include-categories.",
                                code="invalid_arguments")
            if args.has_attachments:
                fields["has_attachments"] = True
            if args.after or args.before or args.time_zone != "local":
                fields.update(received_after=args.after or "", received_before=args.before or "", time_zone=args.time_zone)
            fields.update(query=args.query, sender=args.sender or "", subject=args.subject, unread_only=args.unread)
            if args.source:
                fields["source"] = args.source
            if args.fields:
                fields["fields"] = args.fields
    elif command in ("read", "read-many", "attachments", "read-attachment"):
        if getattr(args, "links", False):
            fields["include_links"] = True
        if command == "read-many":
            fields.update(local_ids=args.ids, limit=args.limit)
        else:
            fields["email_id" if isinstance(args.id, str) else "local_id"] = args.id
            if command == "read-attachment":
                fields.update(attachment_id=args.attachment_id, offset=args.offset, limit=args.limit)
            if command == "read":
                fields["limit"] = 65536
    if command in result_view.CLI:
        fields["detail"] = args.detail or ("compact" if args.json and command == "search" else "full")
    if args.hx_cache and provider == "gmail" and tool == "list_thread":
        if not isinstance(fields, dict) or fields.get("source", "local") != "local":
            raise MailError("Offline threads require a local source.", code="invalid_mode")
        fields["source"] = "local"
    if args.hx_cache and tool not in {"mail_status", *imap_operations.LOCAL}:
        if not isinstance(fields, dict) or fields.get("source", "local") != "local":
            raise MailError("Offline reads require a local source.", code="invalid_mode")
        fields["source"] = "local"
    if command == "tools":
        names = mail_provider.capabilities("writes" if args.allow_writes else "read", args.allow_send, provider=provider)
        if args.hx_cache:
            names = [n for n in names if n != "preview_reply"]
        response = dict(source="local", result=[imap_operations.catalog(provider)[n] for n in names])
    elif command in ("mirror", "sync"):
        response = imap_cli.sync(args, identity)
    elif command == "download":
        with closing(mail_provider.connect()) as db, mail_provider.open_imap(
                db, identity, local=args.hx_cache) as client:
            files = client.attachments(args.id)
            paths = export_files(args, files, client.download, cached_only=args.hx_cache,
                                 prefetch=None if args.hx_cache else client.cache_files)
            response = dict(source="imap-cache" if args.hx_cache else "imap", result=paths)
    else:
        response = imap_cli.operation(args, identity, tool, fields, attachments)
    result = response["result"]
    if args.json:
        print(json.dumps(dict(response, account=profiles.active), ensure_ascii=False, separators=(",", ":")))
    else:
        if command == "send-draft":
            print("SMTP accepted the message.")
        elif command == "reference":
            print(f"Account  {profiles.active}\nEmail ID  {result['email_id']}")
        elif command == "mirror":
            print(clean(f"History {result['state']} · {result['messages']} messages, "
                        f"{result['bodies']} bodies, {result['pending']} pending"))
        else:
            show(command, result["cache"] if command == "status" else result)
        if isinstance(result, dict) and result.get("draft_revision"):
            print("Draft revision: " + result["draft_revision"])
        if isinstance(result, dict) and result.get("warning"):
            print(clean(result["warning"]), file=sys.stderr)
        if response.get("coverage", {}).get("local_only"):
            print("[Local cache · downloaded mail only]", file=sys.stderr)
        more = response.get("coverage", {}).get("next_offset")
        if more is not None:
            print(f"[More results with --offset {more}]", file=sys.stderr)
        if command == "read" and result.get("next_offset") is not None:
            print("[Truncated. Use the read_message tool to page through the body.]", file=sys.stderr)
    if isinstance(result, dict) and result.get("ok") is False:
        raise SystemExit(1)
    if tool == "read_messages" and any("error" in row for row in result):
        raise SystemExit(1)


def run(args):
    from exchange_mail import imap_account
    if args.command in ("yahoo", "gmail"):
        return imap_account.command(args)
    if args.command == "writing-style":
        return writing_style_command(args)
    if imap_account.configured() and args.command not in ("signature", "manage"):
        return imap_command(args)
    if args.command == "signature":
        return signature_command(args)
    if args.command == "manage":
        if args.json or not sys.stdin.isatty() or args.hx_mode or args.hx_cache or args.hx_session:
            raise MailError("Manage accounts in an interactive terminal.", code="invalid_mode")
        try:
            return managed.review(args.action, args.aliases, lambda: auth.login(setup_client_id(args), device=True))
        except EOFError:
            raise MailError("Account review cancelled.", code="setup_cancelled") from None
    source = HX_SNAPSHOT if args.hx_mode else None
    coverage = None
    validate_session_mode(args)
    offer_agents = offer_sync = False
    if getattr(args, "setup", False):
        interactive = not args.json and sys.stdin.isatty()
        if args.agents_only:
            if not interactive:
                raise MailError("Agent setup requires an interactive terminal.", code="invalid_mode")
            if profiles.active != profiles.DEFAULT and not auth.SESSION.is_file():
                raise MailError("Run setup to sign in before connecting a pinned profile.", code="login_required")
            return agents.guided_setup(profiles.active, agents_only=True)
        offer_sync = interactive and not auth.SESSION.is_file()
        offer_agents = offer_sync and not args.skip_agents
        args.client_id = setup_client_id(args)
    if args.command in ("daemon", "changes") or (args.command == "watch" and args.live):
        return sync_command(args)
    if args.command == "inspect-reply":
        if not args.hx_mode or not args.json:
            raise MailError("Use --json --hx inspect-reply with a binary reply on stdin.", code="invalid_mode")
        result = inspect_reply(sys.stdin.buffer.read(2 * MAX_DOCUMENT + 13))
        print(json.dumps({"source": "hx-local-reply", "result": result}))
        return
    with closing(connect()) as db:
        if args.command == "watch":
            return watch_summaries(args, db)
        if args.hx_cache:
            source = "hx-cache"
            box = Mailbox(db, hx_account(auth.session()["account"]))
            result = execute(args, box)
            coverage = getattr(args, "search_coverage", None)
        elif args.hx_session is not None:
            required = SESSION_WRITES.get(args.command) or {
                "folders": "list_folders", "categories": "list_categories",
                "read": "read_message", "read-many": "read_messages", "reference": "get_message_reference",
                "attachments": "list_attachments",
                "read-attachment": "read_attachment", "download": "download_attachments",
            }.get(args.command)
            if args.command == "draft":
                required = "create_draft"
            elif args.command == "reply":
                required = "preview_reply" if args.preview else "create_reply_draft"
            elif args.command == "call" and (args.allow_writes or args.name in (
                    "list_folders", "list_categories", "preview_reply", "read_message", "read_messages",
                    "get_message_reference", "list_attachments", "read_attachment")):
                required = args.name
            cmd = args.command
            folder = "all" if cmd == "folders" else getattr(args, "folder", None)
            window = args.limit + getattr(args, "offset", 0) if cmd in ("list", "inbox", "drafts", "sync") else 0
            if cmd == "call" and args.name in ("list_messages", "search_mail", "list_folders",
                                               "read_message", "read_messages"):
                args.payload = tool_arguments()
                if not isinstance(args.payload, dict):
                    raise MailError("Provide a JSON object.", code="invalid_arguments")
                if args.name in ("list_messages", "search_mail"):
                    folder = args.payload.get("folder", "inbox" if args.name == "list_messages" else "all")
                    if not isinstance(folder, str):
                        raise MailError("Invalid folder.", code="invalid_arguments")
                    if args.name == "list_messages":
                        limit, offset = args.payload.get("limit", 20), args.payload.get("offset", 0)
                        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or offset < 0:
                            raise MailError("Invalid page.", code="invalid_arguments")
                        window = limit + offset
                elif args.name == "list_folders":
                    folder = "all"
            initialize = not (cmd in ("tools", "thread") or (cmd == "mirror" and args.status)
                              or (cmd == "search" and args.source == "local")
                              or (cmd == "call" and (args.name == "list_thread" or
                                  getattr(args, "payload", {}).get("source") == "local")))
            with open_session(db, args.hx_session, allow_submit=args.allow_send, folder=folder, window=window,
                              search=cmd in ("search", "mirror") or (cmd == "call" and args.name == "search_mail"),
                              required_tool=required, initialize=initialize) as client:
                box = client.cache
                source, result = execute_session(args, client)
                if cmd == "call" and args.name != "search_mail" and getattr(args, "payload", {}).get("source") == "local":
                    coverage = {"partial": True, "local_only": True}
                elif args.command in ("status", "list", "inbox", "drafts", "sync") or (
                        args.command == "call" and args.name == "list_messages"):
                    coverage = client.coverage
                elif cmd == "mirror":
                    coverage = {"partial": True, "server_search": not args.status}
                elif client.supports_search and (cmd == "search" or (cmd == "call" and args.name == "search_mail")):
                    coverage = client.search_coverage or {"partial": True, "local_only": True}
                elif cmd == "folders" or (cmd == "call" and args.name == "list_folders"):
                    coverage = {"partial": True, "folders": len(result)}
        elif args.command == "login":
            auth.login(args.client_id, args.tenant, device=args.device, hx=args.hx)
            result = {"signed_in": True}
        elif args.command == "import":
            with closing(HxSnapshot(args.file)) as snapshot:
                result = Mailbox(db, HX_SNAPSHOT).import_snapshot(
                    snapshot, merge=args.merge, include_unlinked=args.include_unlinked)
                result["previews_only"] = sum("body" not in m and bool(m.get("preview"))
                                              for m in snapshot.items.values())
        else:
            box = Mailbox(db, HX_SNAPSHOT)
            result = execute(args, box)
        if args.json and args.command in result_view.CLI:
            detail = getattr(args, "detail", None)
            fields = getattr(args, "fields", None)
            if detail or fields or (args.command == "search" and source != HX_SNAPSHOT):
                result = result_view.project(result_view.CLI[args.command], result, detail or "compact",
                                             fields, box.folder_paths())
    if args.command == "read" and not args.links:
        result.pop("links", None)
        result.pop("links_truncated", None)
    if args.json:
        response = {"source": source, "result": result}
        if args.hx_session or args.hx_cache:
            response["account"] = profiles.active
        if coverage:
            response["coverage"] = coverage
        print(json.dumps(response, ensure_ascii=False, separators=(",", ":") if args.command in result_view.CLI else None))
    else:
        if coverage and coverage["partial"] and args.command != "mirror":
            if "incomplete_reasons" in coverage:
                print("[incomplete · " + ", ".join(coverage["incomplete_reasons"]) + "]", file=sys.stderr)
            elif coverage.get("local_only"):
                print("[local cache · downloaded mail only]", file=sys.stderr)
            if coverage.get("limit_reached"):
                print("[search limit reached · narrow your search by date]", file=sys.stderr)
            if coverage.get("next_offset") is not None:
                print(f"[more search results · use --offset {coverage['next_offset']}]", file=sys.stderr)
            elif "folders" in coverage:
                print("[folder coverage may be partial · cached counts are local]", file=sys.stderr)
            elif "page_limit" in coverage:
                print(f"[partial Hx results · up to {coverage['page_limit']} per folder]", file=sys.stderr)
        for tip in (coverage or {}).get("suggestions", []):
            print(tip.replace("deep=true", "--deep").replace("source=server", "--source server")
                  .replace("folder=all", "--folder all"), file=sys.stderr)
        if source in (HX_SNAPSHOT, "hx-cache"):
            print(f"[{source} · stored mail only]", file=sys.stderr)
        if source == HX_SNAPSHOT and args.command in ("inbox", "drafts", "list", "search") and not result:
            print("No matching messages in this Hx capture. Live mailbox contents were not checked.")
        else:
            show(args.command, result)
        if offer_agents:
            managed.first_profile(agents.guided_setup(profiles.active))
        if offer_sync and auth.SESSION.is_file():
            sync_settings.review(managed.current()[0])
    if (isinstance(result, dict) and result.get("action") in (*bulk.TOOLS, *deletions.TOOLS)
            and result.get("ok") is False):
        raise SystemExit(1)
    if (args.command == "read-many" or (args.command == "call" and args.name == "read_messages")) and any(
            "error" in item for item in result):
        raise SystemExit(1)


def entrypoint():
    try:
        main()
    except auth.LoginRequired as e:
        if "--json" in sys.argv:
            print(json.dumps({"error": "login_required", "message": str(e)}), file=sys.stderr)
        else:
            print(f"mail: {e}", file=sys.stderr)
        sys.exit(3)
    except MailError as e:
        if "--json" in sys.argv:
            print(json.dumps(e.as_dict()), file=sys.stderr)
            sys.exit(1)
        sys.exit(f"mail: {e}")
    except OSError as e:
        sys.exit(f"mail: {e.strerror or 'file operation failed'}")
    except (ValueError, KeyError, sqlite3.Error):
        sys.exit("mail: invalid settings, input or local database. Check the command and login.")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    entrypoint()
