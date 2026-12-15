"""Separate OS-protected secrets for login sessions and local mail caches."""
import base64
import fcntl
import os
from hashlib import sha256
import json
import sys

from cryptography.fernet import Fernet, InvalidToken
from msal_extensions import KeychainPersistence
from msal_extensions.persistence import PersistenceNotFound

from . import MailError

FORMAT = "keychain-fernet-v1"


def _store(root, purpose="login"):
    if sys.platform != "darwin":
        raise MailError("Protected login currently requires macOS Keychain.", code="keychain_unavailable")
    identity = sha256(str(root.resolve()).encode()).hexdigest()
    marker = "keychain.signal" if purpose == "login" else "cache-key.signal"
    service = "exchange-mail" if purpose == "login" else "exchange-mail.cache"
    return KeychainPersistence(str(root / marker), service_name=service,
                               account_name=identity)


def _secret(root, *, purpose="login", create=False):
    try:
        store = _store(root, purpose)
        try:
            key = store.load()
        except PersistenceNotFound:
            if not create:
                raise
            # The caller holds the creation lock. Verify the saved key before use.
            key = Fernet.generate_key().decode("ascii")
            store.save(key)
            if store.load() != key:
                raise ValueError
        raw = base64.b64decode(key, altchars=b"-_", validate=True)
        if len(raw) != 32:
            raise ValueError
        return raw
    except MailError:
        raise
    except Exception:
        if purpose == "cache":
            raise MailError("Cache key unavailable. Unlock Keychain and grant access. If the key was lost, "
                            "use a fresh state directory. The existing cache cannot be recovered by signing in.",
                            code="cache_key_unavailable") from None
        raise MailError("Unlock macOS Keychain and grant access to exchange-mail. "
                        "If the key is missing, sign in again with setup --client-id ID.",
                        code="keychain_unavailable") from None


def cache_key(root, *, create):
    if not create:
        return _secret(root, purpose="cache")
    lock = os.open(root / "cache-key.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        return _secret(root, purpose="cache", create=not (root / "cache-key.signal").exists())


def _cipher(root, *, create=False):
    return Fernet(base64.urlsafe_b64encode(_secret(root, create=create)))


def seal(root, settings):
    data = json.dumps(settings).encode()
    cipher = _cipher(root, create=True)
    return {"format": FORMAT, "sealed": cipher.encrypt(data).decode("ascii")}


def unseal(root, envelope):
    try:
        if envelope.get("format") != FORMAT:
            raise ValueError
        return json.loads(_cipher(root).decrypt(envelope["sealed"].encode("ascii")))
    except (InvalidToken, KeyError, AttributeError, ValueError):
        raise MailError("Cannot open this protected login. Run setup --client-id ID again.",
                        code="invalid_session") from None
