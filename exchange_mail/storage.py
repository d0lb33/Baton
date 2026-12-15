"""Encrypted mailbox, provider references and local metadata."""
import base64
from hashlib import sha256
import hmac
import json
import os
import tempfile

from cryptography.fernet import Fernet, InvalidToken
from sqlcipher3 import dbapi2 as sqlite3

from . import MailError, credentials


def _key(path, *, create):
    # A distinct key per file, independent of the login and its refresh cycle.
    root_key = credentials.cache_key(path.parent, create=create)
    return hmac.digest(root_key, b"exchange-mail/v1/" + path.name.encode(), sha256)


def _prepare(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise MailError("Refusing a linked cache path.", code="unsafe_cache")


def database(path):
    _prepare(path)
    existing = path.exists() and path.stat().st_size > 0
    if existing:
        with path.open("rb") as stream:
            if stream.read(16) == b"SQLite format 3\0":
                raise MailError("Unencrypted cache found. Choose a new EXCHANGE_MAIL_STATE_DIR and run setup.",
                                code="plaintext_cache")
    key = _key(path, create=not existing)
    os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    db = sqlite3.connect(str(path))
    try:
        db.set_key("x'" + key.hex() + "'")
        if not db.execute("PRAGMA cipher_version").fetchone():
            raise MailError("SQLCipher is required.", code="cipher_unavailable")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return db
    except sqlite3.DatabaseError as exc:
        db.close()
        if "not a database" not in str(exc):
            raise
        raise MailError("Encrypted cache could not be opened. Check the cache key and state directory.",
                        code="invalid_cache") from None
    except BaseException:
        db.close()
        raise


def read_json(path):
    if path.is_symlink():
        raise MailError("Refusing linked cache metadata.", code="unsafe_cache")
    data = path.read_bytes()
    cipher = Fernet(base64.urlsafe_b64encode(_key(path, create=False)))
    try:
        return json.loads(cipher.decrypt(data))
    except (InvalidToken, ValueError):
        raise MailError("Cannot decrypt private cache metadata.", code="invalid_cache") from None


def write_json(path, value):
    _prepare(path)
    cipher = Fernet(base64.urlsafe_b64encode(_key(path, create=not path.exists())))
    data = cipher.encrypt(json.dumps(value).encode())
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
