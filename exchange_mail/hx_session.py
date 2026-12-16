"""Optional authorized Hx providers. The CLI owns the cache and all write gates."""
from contextlib import ExitStack, contextmanager
from importlib.metadata import entry_points
from typing import Iterable, Protocol

from . import MailError, auth, bulk, deletions, hx, hx_folders, hx_frames, profiles
from .hx_channel import HxChannel, InitialReply
from .hx_client import HxClient, _decode
from .hx_flows import is_mail_document
from .hx_wire import FetchOptions, fetch


def inspect_reply(data):
    """Classify one local response without persisting it or displaying mailbox fields."""
    try:
        status = None
        if data.startswith(hx_frames.HEADER):
            doc = data
        else:
            envelope, doc = hx_frames.split(data, allow_empty=True)
            status = hx_frames.service_status(envelope)
        report = {"service_status": status, "application_bytes": len(doc),
                  "operation": None, "kind": "unclassified", "messages": None, "inbox": None}
        if status not in (None, 0):
            return dict(report, kind="service_error")
        if not doc:
            raise ValueError
        fields = hx_frames._fields(doc)
        root = next(fields)[0]
        report["operation"] = root
        if is_mail_document(doc):
            records = _decode(doc)
            folders = {msg["id"]: msg.get("folder") for _, msg in records}
            return dict(report, kind="mail", messages=len(folders),
                        inbox=sum(folder == "inbox" for folder in folders.values()),
                        folder_updates=len(hx._folder_updates(doc)))
        for _ in fields:
            pass
        if root == "2.34":
            report["kind"] = "attachment"
        return report
    except (ValueError, TypeError, StopIteration, OverflowError):
        raise MailError("Expected one Hx response frame or application document.",
                        code="invalid_hx_frame") from None


class Session(Protocol):
    account: str
    options: FetchOptions

    def initial_documents(self) -> Iterable[bytes | InitialReply]:
        """Yield current reply frames or already validated application documents."""
        ...

    def envelope(self, operation: str) -> bytes: ...
    def post(self, frame: bytes) -> bytes: ...
    def accept(self, reply_envelope: bytes) -> bool: ...


_SAFE_ERRORS = {
    "hx_app_required": "Provide a valid application UUID with login --hx --client-id ID.",
    "hx_policy_required": "This session requires a device policy the CLI cannot enforce.",
    "hx_access_denied": "Exchange denied access to this application.",
    "hx_network_error": "Could not reach the Hx service.",
    "hx_http_error": "The Hx service rejected the HTTP request.",
    "hx_service_error": "The Hx service did not confirm success.",
    "hx_reply_mismatch": "The Hx reply did not match this request.",
    "invalid_hx_frame": "Invalid Hx response frame.",
    "invalid_hx_reply": "Unexpected Hx response.",
    "folder_not_discovered": "No current folder reference. List the available folders first.",
    "stream_unavailable": "The server did not open a persistent sync stream.",
    "unsupported_hx_operation": "The Hx provider does not support this operation.",
}


def _provider_error(exc):
    # Keep only known categories. Arbitrary exception text and error codes
    # may include server details, mail content or authentication data.
    if isinstance(exc, auth.LoginRequired):
        return auth.LoginRequired("The active login changed or expired. Reopen the mailbox or sign in again.")
    if isinstance(exc, MailError) and type(exc.code) is str and exc.code in _SAFE_ERRORS:
        return MailError(_SAFE_ERRORS[exc.code], code=exc.code)
    return MailError("Hx provider failed. Check the session before retrying any changes.",
                     code="hx_session_error")


def _private(callback):
    # Provider exceptions may contain request headers or mailbox contents.
    def invoke(arg):
        try:
            return callback(arg)
        except Exception as exc:
            raise _provider_error(exc) from None
    return invoke


def _initial(session: Session):
    try:
        seen = False
        for document in session.initial_documents():
            seen = True
            yield document
    except Exception as exc:
        raise _provider_error(exc) from None
    if not seen:
        raise MailError("No initial Hx mailbox reply received.", code="hx_sync_required")


@contextmanager
def open_session(db, name, *, allow_submit=False, required_tool=None, initialize=True,
                 expected_account=None, folder=None, window=0, search=False, watching=False):
    """Load only the explicitly selected installed provider, once per command."""
    matches = tuple(entry_points(group="exchange_mail.hx", name=name))
    if len(matches) != 1:
        raise MailError("Select one installed Hx session provider. An Hx login alone is insufficient.",
                        code="hx_session_unavailable")
    stack = ExitStack()
    try:
        try:
            factory = matches[0].load()
            session = stack.enter_context(factory())
            if watching and hasattr(session, "watch_connection"):
                stack.enter_context(session.watch_connection())
            elif (not allow_submit and hasattr(session, "read_connection") and
                  (search or required_tool in {"read_message", "read_messages", "list_messages", "search_mail",
                                               "list_categories", "create_category", "delete_category",
                                               "set_category", "set_categories"})):
                stack.enter_context(session.read_connection())
            account, options = session.account, session.options
            callbacks = session.envelope, session.post, session.accept
            if (not isinstance(account, str) or not account.strip()
                    or not isinstance(options, FetchOptions) or not all(map(callable, callbacks))):
                raise ValueError
            fetch(b"validate", options)  # Validate fetch settings before allowing writes.
            channel = HxChannel(envelope=_private(session.envelope), post=_private(session.post),
                                accept=_private(session.accept), allow_submit=allow_submit)
            client = HxClient(db, account, channel, options,
                              operations=getattr(session, "supported_operations", None),
                              page_limit=getattr(session, "page_limit", None))
        except Exception as exc:
            raise _provider_error(exc) from None
        if expected_account is not None and client.cache.account != expected_account:
            raise MailError("The active mailbox changed. Restart the server to switch accounts.",
                            code="account_changed")
        client.references = getattr(session, "references", None)
        if (required_tool == "read_messages" or search) and not allow_submit and hasattr(session, "read_peer"):
            def second_reader():
                try:
                    peer = session.read_peer()
                    if peer.account != account:
                        raise auth.LoginRequired("The active sign-in changed.")
                    stack.enter_context(peer.read_connection())
                    channel = HxChannel(envelope=_private(peer.envelope), post=_private(peer.post),
                                        accept=_private(peer.accept))
                    return HxClient(db, account, channel, peer.options,
                                    operations=peer.supported_operations)._fetch_key
                except Exception as exc:
                    raise _provider_error(exc) from None
            client.second_reader = second_reader
        if required_tool:
            client.require_tool(required_tool)
        if required_tool in {"create_reply_draft", "preview_reply", "send_draft", "create_self_draft", "send_to_self"}:
            client.own_addresses = (profiles.mailbox_addresses(account) if name == "live"
                                    else tuple(getattr(session, "own_addresses", ())))
        directory_only = False
        if required_tool in ("list_categories", "create_category", "delete_category"):
            # The master list is independent of mail windows and the folder tree.
            initialize = False
        if initialize and required_tool in deletions.TOOLS:
            # The write resolves its own fresh tree. Don't select a window or
            # resolve the target against potentially stale historical names.
            client.references = getattr(session, "references", None)
            directory_only = True
        elif initialize and hasattr(session, "folder_index"):
            try:
                index = session.folder_index()
                client.references = session.references
            except Exception as exc:
                raise _provider_error(exc) from None
            can_discover = (client.operations is not None and client.supports("4.30")
                            and hasattr(client.references, "save_folder"))
            directory_only = can_discover and required_tool == "list_folders"
            # An empty installation needs names before it can resolve paths.
            # Don't request the tree for every individual message read.
            needs_names = (folder and folder.casefold() not in ("inbox", "all", "unknown")) or (
                required_tool in ("move_message", "move_messages", "rename_folder", "create_folder"))
            if directory_only or (can_discover and needs_names and
                                  not any(meta.get("display_name") for _, meta in index.values())):
                index = hx_folders.discover(client)
                session.directory = index
            with db:
                for fid, (key, meta) in index.items():
                    if hx._folder_id(key) != fid or meta.get("folder_id") != fid:
                        raise MailError("Invalid folder directory.", code="invalid_folder")
                    client.folder_keys[fid] = key
                    if meta.get("droppable") is False:
                        client._non_droppable.add(fid)
                    if "display_name" in meta and client.directory_ids is None:
                        client.cache._store_folder(meta)
            try:
                scope = client.cache.resolve_folder(folder) if folder else None
            except MailError as exc:
                if exc.code != "folder_not_discovered" or not can_discover or client.directory_ids is not None:
                    raise
                # The user may have created a new path on another device.
                index = hx_folders.discover(client)
                session.directory = index
                scope = client.cache.resolve_folder(folder)
            if search and scope in ("inbox", "drafts", "sentitems") and not any(
                    meta.get("folder") == scope for _, meta in index.values()):
                search = False
            session.select_window(scope, window)
            client.page_limit = session.page_limit
        def refresh():
            previous = set(client._items.values()) if watching else set()
            client.refresh_batch(channel.initial_reply(doc) if isinstance(doc, InitialReply) else doc
                                 for doc in _initial(session))
            if watching and hasattr(session, "relocation_page"):
                missing = previous.difference(client._items.values())
                try:
                    result = session.relocation_page(missing)
                    if result:
                        client.confirm_moves(missing, result)
                except auth.LoginRequired:
                    raise
                except (MailError, ValueError, StopIteration):
                    # The Inbox window was verified. Leave an uncertain exit
                    # unclassified when the destination cannot be confirmed.
                    pass

        def notifications():
            if not hasattr(session, "notifications"):
                raise MailError("Provider does not stream.", code="stream_unavailable")
            try:
                for event in session.notifications():
                    updates = getattr(session, "notification_folders", ())
                    if updates:
                        hx_folders.observe(client, updates)
                    yield event
            except Exception as exc:
                raise _provider_error(exc) from None

        if watching:
            client.refresh_window = refresh
            client.notifications = notifications
        # Direct reads use the provider's account-scoped immutable ID directory.
        targeted = callable(getattr(client.references, "find", None)) and required_tool in {
            "create_reply_draft", "preview_reply", "attach_from_message",
            "read_message", "read_messages", "get_message_reference", "list_attachments", "read_attachment", "download_attachments",
            "set_flag", "set_category", "move_message", "set_read_state", "update_draft",
            "attach_file", "remove_attachment", "send_draft", *bulk.TOOLS,
        }
        if (initialize and not directory_only and not targeted and required_tool not in ("create_folder", "rename_folder")
                and not (search and client.supports_search)):
            refresh()
        yield client
    finally:
        try:
            stack.close()
        except Exception as exc:
            raise _provider_error(exc) from None
