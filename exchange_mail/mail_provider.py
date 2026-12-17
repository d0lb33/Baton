"""Account-bound operations for the CLI, desktop bridge and managed MCP server."""
from contextlib import closing, contextmanager

from . import MailError, __version__, imap_account, imap_tools
from .cache import connect
from .imap_client import ImapClient, ImapMailbox


def capabilities():
    return sorted(imap_tools.SUPPORTED_TOOLS | {"mail_status"})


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


def imap_call(identity, name, arguments, *, check_cancelled=None):
    """Reject unsupported actions and filters before opening any network connection."""
    if name == "mail_status":
        if arguments != {}:
            raise MailError("No status arguments expected.", code="invalid_arguments")
        with closing(connect()) as db, open_imap(db, identity, local=True) as box:
            return dict(source="imap-cache", result=dict(provider="yahoo", access="read", version=__version__,
                        tools=capabilities(), cache=box.status(), downloads_enabled=False))
    params = imap_tools.validate(name, arguments)
    with closing(connect()) as db, open_imap(db, identity, local=params.get("source") == "local") as client:
        return imap_tools.execute(client, name, params, check_cancelled=check_cancelled)
