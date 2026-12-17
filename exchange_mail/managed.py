"""User-approved profile sharing for the multi-account Outlook server."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from . import MailError, auth, imap_account, profiles, storage
from .cache import hx_account

ACCESS = ("read", "drafts", "writes")
ALIAS = r"[A-Za-z0-9][A-Za-z0-9._+ -]{0,47}"
ACTIONS = ("connect", "edit", "reauthenticate", "disconnect")


def aliases(values):
    if len(values) > 8 or any(not re.fullmatch(ALIAS, v) or v != v.strip() for v in values):
        raise MailError("Use up to eight short account names such as Work or School.", code="invalid_alias")
    names = [item.lower() for item in values]
    if len(set(names)) != len(names):
        raise MailError("Use distinct account aliases.", code="invalid_alias")
    return names


def _file():
    # Always use the shared state root, even inside a named CLI profile.
    root = auth.STATE if profiles.active == profiles.DEFAULT else auth.STATE.parent.parent
    return root / "managed-accounts.enc"


def settings():
    path = _file()
    if path.is_symlink():
        raise MailError("Refusing linked account settings.", code="unsafe_cache")
    return storage.read_json(path) if path.exists() else {}


@contextmanager
def _editing():
    path = _file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = settings()
        yield data
        storage.write_json(path, data)


def share(label, identity, names, access, send, downloads, *, reviewed=None):
    label = profiles.normalize(label)
    names = [name for name in aliases(names) if name != label]
    if identity.startswith("imap-account:") and (access != "read" or send or downloads):
        raise MailError("Yahoo currently supports read-only access.", code="tool_unavailable")
    if access not in ACCESS or (send and access == "read"):
        raise MailError("Invalid account access.", code="invalid_arguments")
    with _editing() as data:
        if reviewed is not None:
            previous = data.get(label)
            implicit = label == profiles.DEFAULT and label not in data
            if (profiles.active != label or current()[0] != identity or
                    (not implicit and (not previous or any(previous[k] != reviewed.get(k) for k in previous)))):
                raise MailError("Mailbox or settings changed. Review again.", code="account_conflict")
        taken = {profiles.DEFAULT, label}
        for other, record in data.items():
            if other != label and record:
                taken.update([other, *record["aliases"]])
                if record["identity"] == identity:
                    raise MailError(f"Already connected as {other}. Edit its aliases instead.", code="account_conflict")
        if taken.intersection(names) or any(label in row["aliases"] for k, row in data.items() if k != label and row):
            raise MailError("That name is already used by another profile or alias.", code="account_conflict")
        data[label] = dict(identity=identity, aliases=names, access=access, send=send, downloads=downloads)


def disconnect(label):
    # A tombstone also prevents the original default login from reappearing.
    with _editing() as data:
        data[profiles.normalize(label)] = None


def current():
    if imap_account.configured():
        record = imap_account.load()
        return record["identity"], record["email"]
    settings = auth.session()
    account = settings["account"]
    addresses = profiles.mailbox_addresses(account, settings=settings)
    return hx_account(account), next((a for a in addresses if a.isprintable()), None)


def accounts(bridge=None, selector=None):
    """Only explicitly shared profiles and the original default are visible."""
    records = settings()
    if profiles.DEFAULT not in records and auth.SESSION.is_file():
        records[profiles.DEFAULT] = dict(aliases=[], access="read", send=False, downloads=False)
    key = selector.strip().lower() if isinstance(selector, str) else ""
    rows = []
    for label, record in sorted(records.items()):
        if not record or (key and "@" not in key and key not in (label, *record["aliases"])):
            continue
        row = dict(account=label, aliases=record["aliases"], address=None, status="sign_in_required",
                   access="none", send=False, downloads=False)
        if record.get("identity", "").startswith("imap-account:"):
            row["provider"] = "yahoo"
        rows.append(row)
        try:
            with profiles.select(label):
                identity, address = current()
        except (MailError, OSError, KeyError, ValueError):
            continue
        if label == profiles.DEFAULT and "identity" not in record:
            # A pre-existing default login remains bound for the lifetime of this server.
            if bridge is not None and bridge.account is None:
                bridge.account = identity
            record["identity"] = bridge.account if bridge is not None else identity
        if record["identity"] != identity:
            row["status"] = "account_changed"
            continue
        if identity.startswith("imap-account:"):
            row.update(provider="yahoo", identity=identity, address=address, status="connected",
                       access="read", send=False, downloads=False)
            continue
        row.update(identity=identity, address=address, status="connected",
                   access=record["access"], send=record["send"], downloads=record["downloads"])
    return rows


def resolve(rows, selector):
    if not isinstance(selector, str) or not selector.strip():
        raise MailError("Specify an account from list_accounts.", code="account_required")
    key = selector.strip().lower()
    matches = [row for row in rows if key in (row["account"], *row["aliases"], (row["address"] or "").lower())]
    if len(matches) != 1:
        raise MailError("Ask which account to use. Check list_accounts or offer add_account.",
                        code="ambiguous_account" if matches else "unknown_account")
    return matches[0]


_TERMINAL = """on run argv
    tell application "Terminal"
        activate
        do script (item 1 of argv)
    end tell
end run"""


def launch(label, action, suggested=None):
    """Start the local, interactive CLI. Never accept a command or credentials from MCP."""
    label = profiles.normalize(label)
    if action not in ACTIONS:
        raise MailError("Unknown account action.", code="invalid_arguments")
    args = ["--account", label, "manage", action]
    if suggested is not None:
        args.extend(["--aliases", ",".join(aliases(suggested))])
    return _launch(args, dict(account=label, action=action),
                   "Complete the prompts locally. Then call list_accounts to verify. "
                   "Never ask for passwords, tokens or device codes in chat.")


def launch_sync(label=None):
    args = ["sync-settings"]
    if label is not None:
        args.append(profiles.normalize(label))
    return _launch(args, {}, "Only the user can approve automatic sync in Terminal. "
                   "When finished, call sync_status for the chosen mailbox to verify.")


def launch_permissions(label=None):
    args = ["permissions"]
    if label is not None:
        args.append(profiles.normalize(label))
    return _launch(args, {}, "Only the user can approve mailbox permissions in Terminal. "
                   "After they finish, call list_accounts to verify. No restart is required.")


def _launch(args, result, next_step):
    marker = Path(sys.prefix) / "homebrew-install"
    checkout = Path(__file__).resolve().parents[1] / "mail"
    if marker.is_file():
        command = [str(Path(marker.read_text().strip()).with_name("exchange-mail"))]
    elif checkout.is_file():
        command = [str(checkout)]
    else:
        command = [sys.executable, "-I", "-m", "mail_cli"]
    if os.getenv("EXCHANGE_MAIL_STATE_DIR"):
        command = ["/usr/bin/env", "EXCHANGE_MAIL_STATE_DIR=" + str(auth.STATE), *command]
    started = False
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(["/usr/bin/osascript", "-e", _TERMINAL, shlex.join(command + args)],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
            started = proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    result.update(status="awaiting_user" if started else "manual_setup", next_step=next_step)
    if not started:
        result["terminal_command"] = shlex.join(["exchange-mail", *args])
    return result


def _choose_permissions(previous):
    from .agents import _ask, choose_access
    levels = {("read", False): "1", ("drafts", False): "2", ("writes", False): "3",
              ("writes", True): "4", ("drafts", True): "5"}
    access, send = choose_access(levels[previous["access"], previous["send"]])
    files = _ask("Allow local attachment downloads? " + ("[Y/n]" if previous["downloads"] else "[y/N]"),
                 ("", "y", "yes", "n", "no"))
    downloads = files in ("y", "yes") if files else previous["downloads"]
    return access, send, downloads


def _summary(access, send, downloads):
    mode = {"read": "read only", "drafts": "read and edit drafts",
            "writes": "manage mail including moves and deletions"}[access]
    return (f"{mode}, {'confirm each send' if send else 'sending off'}, "
            f"downloads {'on' if downloads else 'off'}")


def permissions(selector=None):
    """Review one connected identity. Neither chat nor CLI flags can grant access."""
    from .agents import _ask
    rows = accounts()
    if not rows:
        print("No connected mailboxes. Run exchange-mail setup or ask your agent to add one.")
        return
    print("Baton · Mailbox permissions\nChanges apply to this mailbox across all connected apps.")
    if selector is None:
        choices = {}
        for i, row in enumerate(rows, 1):
            choices[str(i)] = row
            names = ", ".join([row["account"], *row["aliases"]])
            detail = (_summary(row["access"], row["send"], row["downloads"])
                      if row["status"] == "connected" else row["status"])
            print(f"  {i}  {names} · {row['address'] or 'unavailable'} · {detail}")
        answer = _ask("Choose a mailbox number, or Enter to cancel.", ["", *choices])
        if not answer:
            return
        row = choices[answer]
    else:
        row = resolve(rows, selector)
    if row["status"] != "connected":
        raise MailError("Reconnect the mailbox before changing permissions.", code="login_required")
    label = row["account"]
    if row.get("provider") == "yahoo":
        print(f"Yahoo is read-only. To stop sharing use --account {label} yahoo unshare.")
        return
    print(f"Reviewing {label} · {row['address'] or 'address unavailable'}")
    print("Current  " + _summary(row["access"], row["send"], row["downloads"]))
    access, send, downloads = _choose_permissions(row)
    print("Proposed  " + _summary(access, send, downloads))
    if _ask(f"Apply to {label} in all connected apps? [y/N]", ("", "y", "yes", "n", "no")) not in ("y", "yes"):
        print("Mailbox permissions unchanged.")
        return
    with profiles.select(label):
        share(label, row["identity"], row["aliases"], access, send, downloads, reviewed=row)
    print("Permissions saved. Ask your agent to list your Outlook accounts to verify.")


def _names(text):
    return aliases([x.strip() for x in text.split(",") if x.strip()])


def review(action, suggested, login):
    """Only this local terminal can authorize a new mailbox or a change in access."""
    from .agents import _ask
    from . import sync_settings
    label = profiles.active
    records = settings()
    previous = records.get(label)
    print(f"Baton · {action} · {label}")
    print("Changes apply to this mailbox across all connected multi-account apps for this Mac user.")
    if action == "disconnect":
        if _ask("Disconnect from those apps and stop automatic sync? CLI login, cache and pinned servers stay in place. [y/N]",
                ("", "y", "yes", "n", "no")) in ("y", "yes"):
            sync_settings.disable_if_configured()
            disconnect(label)
            print(f"Disconnected {label}.")
        return
    if action == "connect" and previous:
        raise MailError("Account already connected. Use edit to change it.", code="account_conflict")
    if action == "reauthenticate" or not auth.SESSION.is_file():
        if _ask(f"Continue to Microsoft sign-in for {label}? [y/N]",
                ("", "y", "yes", "n", "no")) not in ("y", "yes"):
            return
        if label == profiles.DEFAULT and label not in records and auth.SESSION.is_file():
            # Pin a pre-0.4 default before a new sign-in can replace it.
            expected, _ = current()
            share(label, expected, [], "read", False, False)
            previous = settings()[label]
        if label == profiles.DEFAULT and not auth.SESSION.is_file() and not previous:
            # A cancelled review after sign-in must not implicitly share the default.
            disconnect(label)
        login()
    identity, address = current()
    print(f"Signed in as {address or '(address unavailable)'}.")
    if previous and previous["identity"] != identity:
        raise MailError("The Microsoft account changed. Sign in to the original mailbox or disconnect "
                        "and reconnect this profile explicitly.", code="account_changed")
    if action == "reauthenticate":
        print("Sign-in complete. Check list_accounts in your app.")
        return
    previous = previous or dict(access="read", send=False, downloads=False, aliases=[])
    names = previous["aliases"] if suggested is None else _names(suggested)
    response = _ask(f"Aliases separated by commas [{', '.join(names) or 'none'}]. Type - to clear.")
    if response:
        names = [] if response == "-" else _names(response)
    access, send, downloads = _choose_permissions(previous)
    print(f"Share {label} ({address or 'address unavailable'}) as {', '.join(names) or label}. "
          f"Access {access}, confirmed sending {'on' if send else 'off'}, downloads {'on' if downloads else 'off'}.")
    if _ask("Apply these settings? [y/N]", ("", "y", "yes", "n", "no")) not in ("y", "yes"):
        print("Sharing settings unchanged.")
        return
    share(label, identity, names, access, send, downloads)
    print(f"Connected {label}. Ask your app to list accounts again.")
    if action == "connect":
        sync_settings.review(identity)


def first_profile(permissions):
    """Offer a human-friendly name without changing the saved CLI profile label."""
    from .agents import _ask
    if not permissions or profiles.active != profiles.DEFAULT:
        return
    print("In chat, ask to add another account or manage account aliases whenever you like.")
    if not auth.SESSION.is_file() or profiles.DEFAULT in settings():
        return
    identity, address = current()
    print(f"Your default mailbox is {address or 'signed in'}.")
    try:
        names = _names(_ask("Optional names for this mailbox, e.g. Work, Office. Enter to skip."))
    except EOFError:
        names = []
    share(profiles.DEFAULT, identity, names, *permissions)
