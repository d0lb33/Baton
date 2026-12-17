"""Explicit per-user MCP registration. Never run as a Homebrew install hook."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from . import MailError, downloads, profiles
from .installation import desktop_bin, LEGACY_RELAY

HOSTS = ("codex", "claude-code", "claude-desktop")


def _paths():
    home = Path.home()
    return {
        "codex": Path(os.getenv("CODEX_HOME", home / ".codex")) / "config.toml",
        "claude-code": Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
                       if os.getenv("CLAUDE_CONFIG_DIR") else home / ".claude.json",
        "claude-desktop": home / "Library/Application Support/Claude/claude_desktop_config.json",
    }


def configuration(account, *, hx_session="live", offline=None, access="read", allow_send=False,
                  confirmation="auto", download_dir=None, pinned=False):
    """Use the same stable launcher and permissions for manual and guided setup."""
    launcher = Path(__file__).resolve().parents[1] / "mail-mcp"
    command, options = (str(launcher), []) if launcher.is_file() else (
        sys.executable, ["-I", "-m", "exchange_mail.mcp_relay"])
    homebrew = Path(sys.prefix) / "homebrew-install"
    if desktop_bin():
        command, options = str(desktop_bin() / "baton-mcp"), []
    elif homebrew.is_file():
        command, options = homebrew.read_text().strip(), []
    if offline:
        options.append("--hx" if offline == "snapshot" else "--hx-cache")
    else:
        options.extend(["--hx-session", hx_session])
    server = "outlook"
    if account != profiles.DEFAULT:
        server += "-" + account
    if account != profiles.DEFAULT or (pinned and not offline and hx_session == "live"):
        options.extend(["--account", account])
    if access != "read":
        options.append("--allow-" + access)
    if allow_send:
        options.append("--allow-send")
    if allow_send or confirmation in ("macos", "desktop"):
        options.extend(["--confirmation", confirmation])
    if download_dir:
        options.extend(["--download-dir", str(download_dir.expanduser().resolve())])
    entry = {"command": command, "args": options}
    return server, entry


def _merge(host, text, name, entry):
    if host == "codex":
        if sys.version_info < (3, 11):
            raise MailError("Use Python 3.11+ for automatic Codex registration.", code="agent_config")
        import tomllib
        servers = tomllib.loads(text).get("mcp_servers", {})
        if name not in servers:
            addition = (f'\n[mcp_servers.{json.dumps(name)}]\n'
                        f'command = {json.dumps(entry["command"], ensure_ascii=False)}\n'
                        f'args = {json.dumps(entry["args"], ensure_ascii=False)}\n'
                        'tool_timeout_sec = 180\ndefault_tools_approval_mode = "writes"\n')
            tomllib.loads(text + addition)
            return text + addition
    else:
        config = json.loads(text or "{}")
        servers = config.setdefault("mcpServers", {})
        if host == "claude-code":
            entry = dict(entry, type="stdio")
        if name not in servers:
            servers[name] = entry
            return json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    existing = servers[name]
    # Accept a 1.0 launcher only within the same installation. Preserve the
    # user's config verbatim and still compare every argument and grant.
    command = Path(entry["command"])
    if command.name == "baton-mcp" and existing.get("command") == str(command.with_name(LEGACY_RELAY)):
        entry = dict(entry, command=existing["command"])
    if all(existing.get(key) == value for key, value in entry.items()):
        return text
    raise MailError(f"{host} already has a different {name} server. Review it before changing access.",
                    code="agent_conflict")


def _read(path):
    if path.is_symlink():
        raise MailError("Refusing to edit a linked agent configuration.", code="agent_config")
    return path.read_text() if path.exists() else ""


def install(hosts, name, entry):
    """Validate the entire selection before making any changes."""
    plans = {}
    paths = _paths()
    for host in dict.fromkeys(hosts):
        path = paths[host]
        previous = _read(path)
        try:
            plans[host] = path, previous, _merge(host, previous, name, entry)
        except (ValueError, TypeError, AttributeError):
            raise MailError(f"Check the existing {host} configuration at {path}.", code="agent_config") from None
    for host, (path, previous, updated) in plans.items():
        if previous == updated:
            print(f"{host} already configured")
            continue
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
            try:
                tmp.write(updated)
                tmp.close()
                if _read(path) != previous:
                    raise MailError(f"{host} configuration changed during setup. Run setup again.",
                                    code="agent_conflict")
                os.replace(tmp.name, path)
            finally:
                if os.path.exists(tmp.name):
                    os.unlink(tmp.name)
        print(f"Configured {name} in {host}")
    args = entry["args"]
    if name == "outlook" and "--account" not in args and "--hx-session" in args and "live" in args:
        print("Restart the selected apps. In a new chat, ask to list accounts or add a mailbox such as Work.")
    else:
        print("Restart the selected apps, then ask for mail_status in a new chat.")


def _detected():
    found = {host for host, path in _paths().items() if path.is_file()}
    for host, command in (("claude-code", "claude"), ("codex", "codex")):
        if shutil.which(command):
            found.add(host)
    for folder in (Path("/Applications"), Path.home() / "Applications"):
        for host, app in (("claude-desktop", "Claude.app"), ("codex", "Codex.app")):
            if (folder / app).is_dir():
                found.add(host)
    return found


def _ask(prompt, choices=None):
    while True:
        print(prompt, end=" ", file=sys.stderr, flush=True)
        answer = input().strip().lower()
        if choices is None or answer in choices:
            return answer
        print("Please choose a listed option.", file=sys.stderr)


def choose_access(default="1"):
    print("  1  Read only\n  2  Read and edit drafts\n"
          "  3  Manage mail, including drafts, moves and deletions\n"
          "  4  Manage mail and send with confirmation for each message\n"
          "  5  Read, edit drafts and send with confirmation for each message", file=sys.stderr)
    level = _ask(f"Mailbox access [{default}]", ("", "1", "2", "3", "4", "5")) or default
    return {"1": "read", "2": "drafts", "3": "writes", "4": "writes", "5": "drafts"}[level], level in ("4", "5")


def guided_setup(account, *, agents_only=False):
    """Ask before writing any host configuration. Only called from the interactive CLI."""
    menu = {"1": "claude-desktop", "2": "claude-code", "3": "codex"}
    detected = _detected()
    retry = "baton" + (f" --account {account}" if account != profiles.DEFAULT else "") + " setup --agents-only"
    print(f"Connect {account} mail for this Mac user across projects. Quit the selected apps first.",
          file=sys.stderr)
    if account == profiles.DEFAULT:
        print("Each mailbox has its own permissions, shared by all connected apps.",
              file=sys.stderr)
    for number, label in zip(menu, ("Claude Desktop", "Claude Code", "Codex")):
        print(f"  {number}  {label}" + (" (detected)" if menu[number] in detected else ""), file=sys.stderr)
    try:
        while True:
            shortcut = ", A for all detected" if detected else ""
            answer = _ask(f"Choose numbers (e.g. 1,3){shortcut}, or Enter to skip.")
            if not answer:
                print(f"Skipped agent setup. Run {retry} to connect later.")
                return
            if answer == "a" and detected:
                hosts = [host for host in menu.values() if host in detected]
                break
            numbers = [part.strip() for part in answer.split(",")]
            if all(n in menu for n in numbers):
                hosts = [menu[n] for n in numbers]
                break
            print("Please choose from the listed apps.", file=sys.stderr)
        if account == profiles.DEFAULT and agents_only:
            install(hosts, *configuration(account))
            print("Use baton permissions to review a connected mailbox.")
            return
        print(f"Choose access for the {account} mailbox.", file=sys.stderr)
        access, send = choose_access()
        directory = downloads.default_directory()
        save = _ask(f"Allow saving attachments as ordinary files in {directory}? [Y/n]",
                    ("", "y", "yes", "n", "no"))
    except EOFError:
        print(f"Skipped agent setup. Run {retry} to connect later.")
        return
    if account == profiles.DEFAULT:
        install(hosts, *configuration(account))
    else:
        install(hosts, *configuration(account, access=access, allow_send=send,
                                      download_dir=None if save in ("n", "no") else directory))
    return access, send, save not in ("n", "no")
