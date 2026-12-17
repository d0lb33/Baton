"""Opt-in handoff of standard Homebrew launchers. Never copy login data or change grants."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import tempfile
import time

from . import MailError, agents, auth, managed, profiles, sync_settings as sync
from .installation import desktop_bin


def _brew(command, tool):
    return command in {f"{prefix}/{folder}/{tool}" for prefix in ("/opt/homebrew", "/usr/local")
                       for folder in ("bin", "opt/exchange-mail/bin")}


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return dict(pairs)


def _servers(host, text):
    if host == "codex":
        import tomllib
        return tomllib.loads(text).get("mcp_servers", {})
    return json.loads(text, object_pairs_hook=_unique).get("mcpServers", {})


def migrated(host, text, entry):
    return bool(text and all(_servers(host, text).get("outlook", {}).get(k) == v for k, v in entry.items()))


def _rewrite(host, text, entry):
    servers = _servers(host, text)
    old = servers.get("outlook", {})
    if not _brew(old.get("command"), "exchange-mail-mcp"):
        return
    # Only managed, live default entries. Never turn a pinned, offline, or
    # restricted connection into one with access to the shared accounts.
    if ("outlook-beta" in servers or old.get("type", "stdio") != "stdio" or old.get("env")
            or old.get("args") not in (["--hx-session", "live"], ["--hx-session", "live", "--confirmation", "auto"])):
        raise ValueError("Custom entry or duplicate beta")
    if host != "codex":
        obj = json.loads(text, object_pairs_hook=_unique)
        obj["mcpServers"]["outlook"].update(entry)
        return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    import tomllib
    # Preserve comments, other servers, and host approval settings. Confirm
    # round-trip equivalence before allowing a surgical TOML edit.
    before = tomllib.loads(text)
    before["mcp_servers"]["outlook"].update(entry)
    section = re.search(r"""(?m)^\s*\[mcp_servers\.(?:"outlook"|'outlook'|outlook)\][^\n]*\n""", text)
    if not section:
        raise ValueError("Unsupported TOML")
    start = section.end()
    end = re.search(r"(?m)^[ \t]*\[", text[start:])
    stop = start + end.start() if end else len(text)
    body = text[start:stop]
    for key, pattern in (("command", r"""(?:"[^"\n]*"|'[^'\n]*')"""), ("args", r"\[[^\]]*\]")):
        body = re.sub(rf"(?m)^([ \t]*{key}[ \t]*=[ \t]*){pattern}",
                      lambda m: m[1] + json.dumps(entry[key], ensure_ascii=False), body, count=1)
    updated = text[:start] + body + text[stop:]
    if tomllib.loads(updated) != before:
        raise ValueError("Unsupported TOML layout")
    return updated


@dataclass
class Change:
    name: str
    path: Path
    old: bytes
    new: bytes
    label: str = ""

    def token(self):
        return sha256(os.fsencode(self.path) + b"\0" + self.old + b"\0" + self.new).hexdigest()

    def replace(self, old, new):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
            try:
                tmp.write(new)
                tmp.close()
                if self.path.is_symlink() or self.path.read_bytes() != old:
                    raise MailError("Settings changed during migration. Refresh and review again.")
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def _scan():
    if not desktop_bin():
        raise MailError("Open the installed Exchange Mail Beta app to migrate.")
    _, entry = agents.configuration("default", confirmation="desktop")
    changes, skipped = {}, []
    for host, path in agents._paths().items():
        try:
            if not path.exists():
                continue
            if path.is_symlink():
                raise ValueError
            old = path.read_bytes()
            new = _rewrite(host, old.decode(), entry)
            if new is not None:
                changes[host] = Change(host, path, old, new.encode())
        except (ValueError, TypeError, AttributeError, OSError):
            skipped.append(host)
    for account in profiles.inventory():
        name = "sync:" + account
        try:
            with profiles.select(account):
                path = sync._plist()
                if not path.is_file() or path.is_symlink():
                    continue
                old = path.read_bytes()
                job = plistlib.loads(old)
                command = job["ProgramArguments"][0]
                if not _brew(command, "exchange-mail"):
                    continue
                template = sync._job()
                expected = dict(template, ProgramArguments=[command, *template["ProgramArguments"][1:]])
                if job != expected or not sync.settings(managed.current()[0]):
                    raise ValueError
                if not sync.sync_service.status(auth.STATE).get("running"):
                    raise ValueError
                changes[name] = Change(name, path, old, plistlib.dumps(template), template["Label"])
        except (KeyError, TypeError, IndexError, ValueError, AttributeError, OSError, plistlib.InvalidFileException, MailError):
            skipped.append(name)
    return changes, skipped


def preview():
    changes, skipped = _scan()
    return dict(items=[dict(name=c.name, token=c.token()) for c in changes.values()], skipped=skipped)


def _bootstrap(domain, change, expected):
    # A successful bootout can leave the terminating job registered.
    # Wait until the label disappears before loading either plist.
    target = domain + "/" + change.label
    for _ in range(100):
        if sync._launchctl("print", target):
            break
        time.sleep(0.15)
    else:
        raise MailError("Timed out waiting for the previous sync job to stop.")
    for _ in range(12):
        if change.path.is_symlink() or change.path.read_bytes() != expected:
            raise MailError("Sync job changed during upgrade.")
        if sync._launchctl("bootstrap", domain, str(change.path)) == 0:
            return
        if sync._launchctl("print", target) == 0:
            break
        time.sleep(0.25)
    raise MailError("Could not reload background sync. Review Login Items.")


def _move(change, back=False):
    old, new = (change.new, change.old) if back else (change.old, change.new)
    if not change.label:
        change.replace(old, new)
        return
    domain = f"gui/{os.getuid()}"
    if change.path.is_symlink() or change.path.read_bytes() != old:
        raise MailError("Sync settings changed. Review the upgrade again.")
    if sync._launchctl("bootout", domain + "/" + change.label):
        raise MailError("Could not stop the existing sync job.")
    replaced = False
    try:
        change.replace(old, new)
        replaced = True
        _bootstrap(domain, change, new)
    except Exception as err:
        try:
            if replaced:
                change.replace(new, old)
            if change.path.is_symlink() or change.path.read_bytes() != old:
                raise MailError("Job changed.")
            _bootstrap(domain, change, old)
        except Exception:
            raise MailError("Check background sync in Login Items before retrying.", code="migration_partial") from err
        raise


def apply(items):
    changes, _ = _scan()
    selected = []
    for row in items:
        change = changes.get(row["name"])
        if not change or change.token() != row["token"] or change in selected:
            raise MailError("The Homebrew setup changed. Refresh the list and review again.")
        selected.append(change)
    done = []
    try:
        for change in selected:
            _move(change)
            done.append(change)
    except Exception as exc:
        partial = getattr(exc, "code", None) == "migration_partial"
        for change in reversed(done):
            try:
                _move(change, back=True)
            except Exception:
                partial = True
        if partial:
            raise MailError("Some changes could not be restored. Check Connected apps and Sync & storage.") from exc
        raise MailError("Upgrade stopped. Previous settings kept. Close the selected apps and refresh.") from exc
    return {"moved": [c.name for c in done]}
