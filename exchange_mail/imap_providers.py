"""Trusted endpoints. No command, mailbox data or saved profile supplies a hostname."""
from dataclasses import dataclass
import re

from . import MailError


@dataclass(frozen=True)
class Provider:
    name: str
    title: str
    imap_host: str
    smtp_host: str
    imap_port: int = 993
    smtp_port: int = 465
    required_extension: bytes | None = None

    def address(self, value):
        email = value.strip().lower() if isinstance(value, str) else ""
        if self.name == "yahoo":
            if not re.fullmatch(r"[a-z0-9][a-z0-9._+-]{0,63}@(ymail\.com|yahoo\.com|rocketmail\.com)", email):
                raise MailError("Enter a Yahoo, Ymail or Rocketmail address.", code="invalid_account")
        elif email.rpartition("@")[2] in {"ymail.com", "yahoo.com", "rocketmail.com"}:
            raise MailError("Choose Yahoo for this address, or enter a Gmail or Workspace address.",
                            code="invalid_account")
        elif (len(email) > 254 or ".." in email or ".@" in email or not re.fullmatch(
                r"[a-z0-9][a-z0-9._+%-]{0,63}@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", email)):
            raise MailError("Enter your full Gmail or Google Workspace address.", code="invalid_account")
        return email

    def password(self, value):
        secret = value.replace(" ", "") if isinstance(value, str) else ""
        if self.name == "gmail" and not re.fullmatch("[A-Za-z0-9]{16}", secret):
            raise MailError("Enter Google's 16-character app password.", code="invalid_password")
        if not secret or not secret.isascii() or not secret.isprintable() or len(secret) > 128:
            raise MailError(f"Use the app password generated for {self.title}.", code="invalid_password")
        return secret


PROVIDERS = {
    "yahoo": Provider("yahoo", "Yahoo", "imap.mail.yahoo.com", "smtp.mail.yahoo.com"),
    "gmail": Provider("gmail", "Gmail", "imap.gmail.com", "smtp.gmail.com", required_extension=b"X-GM-EXT-1"),
}


def get(name):
    if not isinstance(name, str) or name not in PROVIDERS:
        raise MailError("Unknown IMAP provider.", code="invalid_account")
    return PROVIDERS[name]
