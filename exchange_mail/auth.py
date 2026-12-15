"""Delegated Microsoft sign-in for Outlook Hx profiles."""
import fcntl
import json
import os
import sys
import tempfile
from uuid import UUID, uuid4
from contextlib import contextmanager

from . import MailError, credentials
from .cache import STATE

SESSION = STATE / "session.json"
HX_SCOPE = ["https://outlook.office365.com/MapiHttp.AccessAsUser.All"]
HX_ENDPOINT = "https://outlook.office365.com/outlookservice/servicechannel.hxs"


class LoginRequired(MailError):
    """The caller must arrange interactive consent or sign-in."""


def _stored():
    if SESSION.is_symlink():
        raise MailError("Refusing a linked login file.", code="invalid_session")
    if not SESSION.is_file():
        raise LoginRequired("Sign in with ./mail setup first.")
    try:
        data = json.loads(SESSION.read_text())
        if not isinstance(data, dict):
            raise ValueError
        return data
    except ValueError:
        raise MailError("Invalid login file. Run setup --client-id ID again.", code="invalid_session") from None


def session():
    data = _stored()
    if "format" not in data:
        raise LoginRequired("Use a new state directory and run ./mail setup.")
    return credentials.unseal(STATE, data)


def validate_hx_app(client_id):
    try:
        UUID(str(client_id))
    except (TypeError, ValueError):
        raise MailError("Provide a valid application UUID with login --hx --client-id ID.",
                        code="hx_app_required") from None


def binding(settings):
    """A new sign-in changes the binding even when the account is unchanged."""
    return (settings["account"], settings["client_id"], settings["tenant"],
            tuple(sorted(settings.get("scopes") or ())), settings.get("login_id"))


def current_session(expected):
    active = session()
    if binding(active) != expected:
        raise LoginRequired("The active sign-in changed. Reopen the mailbox.")
    return active


@contextmanager
def _locked():
    STATE.mkdir(mode=0o700, exist_ok=True, parents=True)
    lock = os.open(STATE / "session.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _save(settings, *, expected=None):
    """Serialize replacements and reject stale silent refreshes across CLI processes."""
    with _locked():
        if expected is not None and session() != expected:
            raise LoginRequired("The saved session changed. Reopen the mailbox.")
        _replace(settings)


def _replace(settings):
    envelope = credentials.seal(STATE, settings)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as tmp:
        try:
            json.dump(envelope, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, SESSION)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


def _token(settings, *, interactive=False, device=False, force_refresh=False):
    try:
        import msal
        import requests
    except ImportError:
        raise MailError("Run uv sync and use ./mail for live Exchange access.") from None
    expected = None if interactive or device else dict(settings)
    scopes = settings.get("scopes")
    if not scopes or HX_SCOPE[0] not in scopes:
        raise LoginRequired("An Outlook sign-in is required. Run ./mail setup.")
    cache = msal.SerializableTokenCache()
    cache.deserialize(settings.get("cache"))
    authority = "https://login.microsoftonline.com/" + settings["tenant"]
    try:
        app = msal.PublicClientApplication(settings["client_id"], authority=authority,
                                           token_cache=cache, timeout=30)
        if device:
            flow = app.initiate_device_flow(scopes)
            if "user_code" not in flow:
                description = flow.get("error_description", flow.get("error", "unknown error"))
                raise MailError(f"Device sign-in is not available for this client ID. {description}")
            print(flow["message"], file=sys.stderr)
            result = app.acquire_token_by_device_flow(flow, timeout=180)
        elif interactive:
            result = app.acquire_token_interactive(scopes, prompt="select_account", timeout=180)
        else:
            accounts = [a for a in app.get_accounts() if a["home_account_id"] == settings["account"]]
            if not accounts:
                raise LoginRequired("No matching Microsoft session. Run ./mail login.")
            result = app.acquire_token_silent_with_error(
                scopes, account=accounts[0], force_refresh=force_refresh)
    except (requests.RequestException, ValueError, RuntimeError, OSError):
        raise MailError("Microsoft sign-in failed. Check connectivity, client ID and tenant.") from None
    if not result or "access_token" not in result:
        if result and result.get("error") in ("temporarily_unavailable", "server_error"):
            raise MailError("Microsoft sign-in is temporarily unavailable. Try again later.")
        if device:
            error = (result or {}).get("error") or "unknown error"
            if error in ("expired_token", "authorization_timeout"):
                raise MailError("The device code expired. Run ./mail login --device again.")
            description = (result or {}).get("error_description", "").splitlines()[0]
            raise MailError(f"Device sign-in failed ({error}). {description}")
        raise LoginRequired("Microsoft needs sign-in or consent. Run ./mail login.")
    if interactive or device:
        accounts = app.get_accounts()
        if len(accounts) != 1:
            raise MailError("Could not identify the signed-in account.")
        settings["account"] = accounts[0]["home_account_id"]
        settings["login_id"] = uuid4().hex
    if cache.has_state_changed or interactive or device:
        new_settings = dict(settings, cache=cache.serialize())
        _save(new_settings, expected=expected)
        settings.update(new_settings)
    return result["access_token"]


def login(client_id=None, tenant=None, device=False, hx=True):
    """Sign in for Hx, reusing only this profile's application ID and tenant."""
    if not hx:
        raise MailError("Only Outlook Hx sign-in is available.", code="invalid_mode")
    if not client_id:
        if not SESSION.is_file():
            validate_hx_app(None)
        previous = session()
        client_id = previous["client_id"]
        tenant = tenant or previous["tenant"]
    validate_hx_app(client_id)
    try:
        settings = {"client_id": str(UUID(str(client_id))),
                    "tenant": str(UUID(tenant)) if tenant and tenant != "organizations" else "organizations",
                    "scopes": list(HX_SCOPE)}
    except ValueError:
        raise MailError("Use the application and directory IDs as UUIDs.") from None
    _token(settings, interactive=True, device=device)
