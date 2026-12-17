"""Account-bound operations for the CLI, desktop bridge and managed MCP server."""
from contextlib import closing, contextmanager, nullcontext

from . import MailError, __version__, imap_account, imap_delivery, imap_operations as ops
from .cache import connect
from .imap_client import ImapClient, ImapMailbox


def capabilities(access="read", send=False, download_dir=None):
    return sorted(ops.allowed(access, send, download_dir))


@contextmanager
def open_imap(db, identity, *, local=False):
    account = imap_account.load()
    if account["identity"] != identity:
        raise MailError("Mailbox changed. Select it again.", code="account_changed")
    if local:
        yield ImapMailbox(db, identity)
        return
    with imap_account.connection(account["email"], account["password"]) as connection:
        yield ImapClient(db, identity, connection)


def imap_call(identity, name, arguments, *, access="read", send=False, download_dir=None,
              check_cancelled=None, context=None, confirmation="auto", verify_access=None,
              confirm_delete=None, attachments=(), preview_only=False):
    """Resolve grants before any connection. Every SMTP request also needs an exact human review."""
    allowed = ops.allowed(access, send, download_dir)
    if not isinstance(name, str) or name not in allowed:
        raise MailError("Tool unavailable for this Yahoo account.", code="tool_unavailable")
    params = ops.validate(name, arguments)
    if preview_only and not params.get("preview", False):
        raise MailError("This action requires --allow-writes.", code="writes_disabled")
    local = name in ops.LOCAL or name == "mail_status" or params.get("source") == "local"
    change = name in ops.DRAFTS | ops.CHANGES | {"send_draft"} and not params.get("preview")
    with imap_delivery.writer() if change else nullcontext():
        if verify_access:
            verify_access()
        account = imap_account.load()
        if account["identity"] != identity:
            raise MailError("Mailbox changed. Select it again.", code="account_changed")
        with closing(connect()) as db, open_imap(db, identity, local=local) as client:
            if name == "mail_status":
                return dict(source="imap-cache", result=dict(provider="yahoo", access=access, version=__version__,
                            tools=sorted(allowed), cache=client.status(), downloads_enabled=download_dir is not None,
                            send_confirmation=confirmation if "send_draft" in allowed else None))
            return ops.execute(client, name, params, sender=account["email"], context=context,
                               confirmation=confirmation, verify_access=verify_access, check_cancelled=check_cancelled,
                               confirm_delete=confirm_delete, download_dir=download_dir, attachments=attachments)
