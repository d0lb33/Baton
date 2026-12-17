"""A named login for one CLI process, sync worker or serialized MCP operation."""
from contextlib import contextmanager
import re

from . import MailError, auth

DEFAULT = "default"
active = DEFAULT
_NAME = re.compile(r"[a-z0-9][a-z0-9@._+-]{0,95}")


def normalize(name):
    name = name.lower()
    if not _NAME.fullmatch(name) or name.endswith("."):
        raise MailError("Use an account label such as work or personal.", code="invalid_account")
    return name


def inventory():
    """List configured profile labels without loading any token files."""
    root = auth.STATE / "accounts"
    names = [DEFAULT] if auth.SESSION.is_file() else []
    if root.is_dir() and not root.is_symlink():
        names.extend(sorted(p.name for p in root.iterdir()
                            if _NAME.fullmatch(p.name) and p.name != DEFAULT and not p.name.endswith(".")
                            and not p.is_symlink() and any((p / file).is_file() for file in ("session.json", "yahoo.json", "gmail.json"))))
    return names


@contextmanager
def select(name):
    """Bind for one command. MCP serializes all users of this process-wide state.

    The live provider and token store both use auth.STATE. Keep the shared
    mailbox DB at its existing path, partitioned by Microsoft account ID.
    """
    global active
    name = normalize(name)
    if name == DEFAULT:
        yield
        return
    original = auth.STATE, auth.SESSION, active
    base = auth.STATE / "accounts"
    root = base / name
    if base.is_symlink() or root.is_symlink() or (root / "session.json").is_symlink():
        raise MailError("Account directories cannot be symbolic links.", code="invalid_account")
    try:
        auth.STATE, auth.SESSION, active = root, root / "session.json", name
        yield
    finally:
        auth.STATE, auth.SESSION, active = original


def mailbox_addresses(account, *, settings=None):
    """Look up the matching MSAL account's public sign-in name, without an HTTP request."""
    from msal import SerializableTokenCache
    if settings is None:
        settings = auth.session()
    if settings.get("account") != account:
        raise auth.LoginRequired("The active mailbox changed.")
    cache = SerializableTokenCache()
    cache.deserialize(settings.get("cache"))
    return tuple(row["username"] for row in cache.search(cache.CredentialType.ACCOUNT)
                 if row.get("home_account_id") == account and "@" in (row.get("username") or ""))
