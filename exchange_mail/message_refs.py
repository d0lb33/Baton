"""Portable, mailbox-bound references to Outlook Hx immutable message keys."""
import base64
import binascii
import hashlib
import hmac
import re

from . import MailError

# Same 4096-byte bound as the Hx binary reference writer.
MAX_LENGTH = 5489
PATTERN = r"^hx1\.[A-Za-z0-9_-]{2,5462}\.[A-Za-z0-9_-]{22}$"


def _encode(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def encode(account, key):
    # Checksum binds a copied reference to the real mailbox even after a
    # profile is renamed or reused. Authorization always comes from sign-in.
    if not isinstance(key, bytes) or not 1 <= len(key) <= 4096:
        raise MailError("Invalid Outlook message reference.", code="invalid_email_id")
    checksum = hashlib.sha256(b"hx1\0" + account.encode() + b"\0" + key).digest()[:16]
    return f"hx1.{_encode(key)}.{_encode(checksum)}"


def decode(account, email_id):
    if isinstance(email_id, str) and re.fullmatch(PATTERN, email_id):
        try:
            key = base64.urlsafe_b64decode(email_id.split(".")[1] + "==")
            if hmac.compare_digest(encode(account, key), email_id):
                return key
        except binascii.Error:
            pass
    raise MailError("Check the saved email_id and selected account.", code="invalid_email_id")


def cached_id(box, email_id):
    key = decode(box.account, email_id)
    row = box.db.execute("SELECT id FROM messages WHERE account=? AND remote_id=?",
                         (box.account, "hx:" + hashlib.sha256(key).hexdigest())).fetchone()
    if not row:
        raise MailError("Message unavailable locally. Try a live read.", code="message_not_found")
    return row[0]
