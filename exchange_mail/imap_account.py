"""Shared IMAP account binding. Login secrets belong in a local hidden prompt only."""
from contextlib import contextmanager, suppress
import getpass
import imaplib
import json
import os
import tempfile
from uuid import uuid4
import re
import ssl
import sys
import warnings

import certifi

from . import MailError, auth, credentials, profiles, imap_providers


def address(value, provider="yahoo"):
    return imap_providers.get(provider).address(value)


def prompt(provider="yahoo"):
    service = imap_providers.get(provider)
    if not sys.stdin.isatty():
        raise MailError(f"Use an interactive terminal for {service.title} sign-in.", code="terminal_required")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = getpass.getpass(f"{service.title} app password (hidden): ")
    except (EOFError, getpass.GetPassWarning):
        raise MailError("A hidden terminal prompt is required.", code="terminal_required") from None
    return service.password(value)


@contextmanager
def connection(email, password, provider="yahoo"):
    """One authenticated TLS session. Never surface server text or protocol traces."""
    service = imap_providers.get(provider)
    email = service.address(email)
    password = service.password(password)
    client = None
    try:
        context = ssl.create_default_context(cafile=certifi.where())
        client = imaplib.IMAP4_SSL(service.imap_host, service.imap_port, ssl_context=context, timeout=20)
        client.debug = 0
        try:
            if client.login(email, password)[0] != "OK":
                raise MailError(f"{service.title} rejected the app password.", code="login_required")
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise MailError(f"{service.title} sign-in failed. Check the address and app password.",
                            code="login_required") from None
        yield client
    except ssl.SSLCertVerificationError:
        raise MailError(f"{service.title} certificate verification failed.", code="tls_failed") from None
    except (imaplib.IMAP4.error, OSError, EOFError):
        raise MailError(f"{service.title} IMAP connection failed. Check the connection and try again.",
                        code="imap_unavailable") from None
    finally:
        if client is not None:
            with suppress(imaplib.IMAP4.error, OSError, EOFError):
                client.logout()


def probe(email, password, provider="yahoo"):
    service = imap_providers.get(provider)
    with connection(email, password, provider) as client:
        if service.required_extension:
            status, rows = client.capability()
            if status != "OK" or not any(service.required_extension in row.upper().split()
                                          for row in rows if isinstance(row, bytes)):
                raise MailError("Gmail did not advertise its IMAP extensions.", code="unsupported_imap_operation")
        status, counts = client.select("INBOX", readonly=True)
        if status != "OK":
            raise MailError(f"{service.title} could not open Inbox read-only.", code="imap_unavailable")
        result = dict(provider=provider, signed_in=True, read_only=True)
        if counts and isinstance(counts[0], bytes) and counts[0].isdigit():
            result["inbox_count"] = int(counts[0])
        return result


def path(provider="yahoo"):
    return auth.STATE / (imap_providers.get(provider).name + ".json")


def provider_name():
    if profiles.active == profiles.DEFAULT:
        return None
    names = [name for name in imap_providers.PROVIDERS if path(name).exists() or path(name).is_symlink()]
    if len(names) > 1:
        raise MailError("Conflicting IMAP profiles. Use separate profile names.", code="account_conflict")
    return names[0] if names else None


def configured():
    return provider_name() is not None


def load():
    name = provider_name()
    if not name or path(name).is_symlink() or auth.SESSION.exists():
        raise MailError("Check the named IMAP profile. Do not mix mail providers.", code="account_conflict")
    try:
        record = credentials.unseal(auth.STATE, json.loads(path(name).read_text()))
    except (ValueError, KeyError, MailError):
        raise MailError("Cannot open the saved login. Check this profile’s macOS Keychain access.",
                        code="invalid_session") from None
    # Older protected Yahoo records predate the explicit provider field.
    if (not isinstance(record, dict) or record.get("provider", "yahoo") != name
            or not re.fullmatch(r"imap-account:[0-9a-f]{32}", str(record.get("identity")))
            or record.get("email") != address(record.get("email"), name)
            or record.get("label") != profiles.active or not isinstance(record.get("password"), str)):
        raise MailError("Invalid IMAP account binding.", code="account_changed")
    return dict(record, provider=name)


def login(email, password, *, reconnect=False, provider="yahoo"):
    """Authenticate before an atomic save. Never rebind a profile on reconnect."""
    service = imap_providers.get(provider)
    email = service.address(email)
    if profiles.active == profiles.DEFAULT:
        raise MailError("Choose a named profile such as personal.", code="invalid_account")
    password = service.password(password)
    with auth._locked():
        if auth.SESSION.exists() or configured() != reconnect:
            raise MailError("Use a new profile name or reconnect the existing mailbox.", code="account_conflict")
        current = load() if reconnect else None
        if current and (current["email"] != email or current["provider"] != provider):
            raise MailError("Reconnect with the original provider and address.", code="account_changed")
        result = probe(email, password, provider)
        record = dict(provider=provider, label=profiles.active, email=email, password=password,
                      identity=current["identity"] if current else "imap-account:" + uuid4().hex)
        envelope = credentials.seal(auth.STATE, record)
        with tempfile.NamedTemporaryFile(mode="w", dir=auth.STATE, delete=False) as tmp:
            try:
                json.dump(envelope, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, path(provider))
            finally:
                if os.path.exists(tmp.name):
                    os.unlink(tmp.name)
    return dict(result, account=profiles.active)


def command(args):
    name = args.command
    title = imap_providers.get(name).title
    if args.hx_mode or args.hx_session or args.hx_cache or args.allow_writes or args.allow_send:
        raise MailError(f"Use {name} without Exchange or write flags.", code="invalid_mode")
    if args.action in ("share", "unshare"):
        from . import managed
        record = load()
        if record["provider"] != name:
            raise MailError("Select the matching provider.", code="account_conflict")
        sharing = args.action == "share"
        if not sys.stdin.isatty() or args.json:
            raise MailError("Review access in an interactive terminal.", code="terminal_required")
        prior = managed.settings().get(profiles.active)
        if prior and prior["identity"] != record["identity"]:
            raise MailError("Account changed. Review access in Baton.", code="account_changed")
        question = ("Allow all connected AI apps to read email and attachment contents from"
                    if sharing else "Stop sharing")
        try:
            accepted = input(f"{question} {record['email']}? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            accepted = False
        if not accepted:
            print("Sharing unchanged.")
            return
        if sharing:
            managed.share(profiles.active, record["identity"], [], "read", False, False, reviewed=prior)
        else:
            managed.disconnect(profiles.active)
        print("Read-only sharing enabled." if sharing else "Sharing disabled.")
        return
    if args.action != "test" and profiles.active == profiles.DEFAULT:
        raise MailError(f"Supply --account personal before {name}.", code="invalid_account")
    if args.action != "test" and (auth.SESSION.exists() or provider_name() != (
            name if args.action == "reconnect" else None)):
        raise MailError("Choose a new profile or reconnect the original provider.", code="account_conflict")
    email = args.email
    if not email and sys.stdin.isatty() and not args.json:
        try:
            email = input(f"{title} email address: ")
        except EOFError:
            raise MailError("Sign-in cancelled.", code="login_required") from None
    email = address(email, name)
    print(f"Use a {title} app password, never your main password.", file=sys.stderr)
    if args.action == "test":
        result = probe(email, prompt(name), name)
        message = f"{title} sign-in succeeded. Inbox opened read-only. No password saved."
    else:
        result = login(email, prompt(name), reconnect=args.action == "reconnect", provider=name)
        message = f"{title} sign-in saved securely. Sharing settings unchanged."
    if args.json:
        print(json.dumps(result))
    else:
        print(message)
