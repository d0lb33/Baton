"""Per-user MCP worker control. Only standard library imports in relay processes."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import struct
import sys
import time

from . import MailError, __version__
from .state import STATE
from .installation import desktop_bin

MARKER = Path(sys.prefix) / "homebrew-install"
BREW = MARKER.is_file()


def launcher():
    if desktop_bin():
        return [str(desktop_bin() / "exchange-mail-mcp")]
    if BREW:
        return [MARKER.read_text().strip()]
    checkout = Path(__file__).resolve().parents[1] / "mail-mcp"
    # The developer installer switches this link atomically between builds.
    releases = Path.home().resolve() / ".local/share/exchange-mail-mcp/releases"
    if checkout.parent.parent == releases and (checkout.parent / "state-path").is_file():
        return [str(releases.parent / "current/run-mcp")]
    if checkout.is_file():
        return [str(checkout)]
    return [sys.executable, "-I", "-m", "exchange_mail.mcp_relay"]


# Cache the stable opt path before Homebrew unlinks the previous keg.
COMMAND = launcher()
KEY = hashlib.sha256(os.fsencode(str(STATE.resolve()) + "\0" + COMMAND[0])).hexdigest()[:16]
LABEL = "com.d0lb33.exchange-mail.mcp." + KEY
ROOT = STATE / ("mcp-" + KEY)
if len(os.fsencode(ROOT / "service.sock")) >= 103:
    ROOT = Path("/tmp") / f"exchange-mail-{os.getuid()}-{KEY}"
SOCKET = ROOT / "service.sock"


def private_directory():
    if ROOT.parent == STATE:
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    info = ROOT.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise MailError("MCP runtime directory must be private and owned by you.", code="unsafe_service")


@contextmanager
def lock(name, *, wait=False):
    private_directory()
    fd = os.open(ROOT / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as file:
        fcntl.flock(file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def check_peer(sock):
    if sys.platform == "darwin":
        _, uid = struct.unpack_from("II", sock.getsockopt(0, socket.LOCAL_PEERCRED, 128))
    elif hasattr(socket, "SO_PEERCRED"):
        _, uid, _ = struct.unpack("iII", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    else:
        raise PermissionError("Local peer credentials are unavailable.")
    if uid != os.getuid():
        raise PermissionError("Different user on MCP socket.")


def open_socket():
    private_directory()
    info = SOCKET.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise MailError("Unsafe MCP socket.", code="unsafe_service")
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.settimeout(5)
        sock.connect(str(SOCKET))
        check_peer(sock)
        return sock
    except BaseException:
        sock.close()
        raise


def packet(value):
    return (json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def control(action="status"):
    try:
        with open_socket() as sock:
            sock.sendall(packet({"op": action}))
            with sock.makefile("rb") as stream:
                raw = stream.readline(8192)
                if not raw and action == "status":
                    return {"running": False, "clients": 0}
                response = json.loads(raw)
                if not isinstance(response, dict) or not response.get("running"):
                    raise ValueError
                return response
    except (ConnectionRefusedError, ConnectionResetError, FileNotFoundError):
        return {"running": False, "clients": 0}
    except (OSError, ValueError):
        raise MailError("Shared MCP worker did not respond.", code="service_unavailable") from None


def _boot(persistent):
    import subprocess
    args = [*COMMAND, "--service-worker"]
    if sys.platform == "darwin" and BREW:
        import plistlib
        import tempfile
        # Bootstrap on demand in this login session. No install hook, password,
        # credentials or host-specific environment in the launchd job.
        domain = f"gui/{os.getuid()}"
        job = dict(Label=LABEL, ProgramArguments=args, RunAtLoad=True,
                   KeepAlive={"SuccessfulExit": False}, ThrottleInterval=3, Umask=0o077,
                   EnvironmentVariables={key: os.environ[key] for key in
                                         ("EXCHANGE_MAIL_STATE_DIR", "EXCHANGE_MAIL_UPDATE_CHECK")
                                         if key in os.environ})
        path = ROOT / "service.plist"
        with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as file:
            plistlib.dump(job, file)
        os.replace(file.name, path)

        def launchctl(*options):
            return subprocess.run(["/bin/launchctl", *options], capture_output=True, timeout=10).returncode
        if launchctl("bootstrap", domain, str(path)) and launchctl("kickstart", domain + "/" + LABEL):
            raise MailError("Could not start the MCP LaunchAgent. Check exchange-mail doctor.", code="service_start")
    else:
        # A checkout may use a temporary venv or fixture provider. Keep it
        # separate from Homebrew and do not register it with launchd.
        if not persistent:
            args.append("--on-demand")
        import threading
        child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        threading.Thread(target=child.wait, daemon=True).start()


def ensure(*, persistent=False):
    if control("start" if persistent else "status")["running"]:
        return
    with lock("start.lock", wait=True):
        if control()["running"]:
            return
        _boot(persistent)
        until = time.monotonic() + 12
        while time.monotonic() < until:
            if control()["running"]:
                return
            time.sleep(.08)
    raise MailError("MCP worker failed to start. Run exchange-mail doctor.", code="service_start")


def manage(action):
    if action == "start":
        ensure(persistent=True)
    if action in ("restart", "stop"):
        first = control(action)
        if not first["running"] and action == "restart":
            ensure(persistent=True)
        elif first["running"]:
            until = time.monotonic() + 15
            while time.monotonic() < until:
                current = control()
                if action == "stop" and not current["running"]:
                    break
                if action == "restart" and current.get("instance") not in (None, first["instance"]):
                    break
                time.sleep(.1)
            else:
                raise MailError("Worker is still draining. Check service status before continuing.",
                                code="service_pending")
    state = control()
    return dict(state, installed=__version__, transport="unix", socket=str(SOCKET),
                supervisor="launchd" if BREW and sys.platform == "darwin" else "local",
                version_match=state.get("version") == __version__ if state["running"] else None)


def cli(action, as_json):
    try:
        data = manage(action)
    except (OSError, ValueError):
        raise MailError("Cannot access the shared MCP service.", code="service_unavailable") from None
    if action == "doctor":
        from . import sync_settings
        data["background_sync"] = sync_settings.diagnostics()
    if as_json:
        print(json.dumps(data))
        return
    print("Shared MCP service", "running" if data["running"] else "stopped")
    print(f"Installed {__version__}   Running {data.get('version', '—')}   Clients {data['clients']}")
    if data["running"]:
        print(f"PID {data['pid']}   Pending {data['pending']}   State {data['state']}")
    print(f"{data['supervisor']}   {SOCKET}")
    if data["version_match"] is False:
        print("An installed change is pending. The worker waits for active calls to finish.")
    if action == "doctor":
        for row in data["background_sync"]:
            label = row["account"]
            details = [row["state"], row.get("mode"), row.get("version"), row.get("error")]
            if row.get("age_seconds") is not None:
                details.append(f"last check {row['age_seconds']}s ago")
            print(f"Background sync · {label} · " + " · ".join(filter(None, details)))
            if row.get("mode") in ("streaming", "polling", "reconnecting") and row.get("version") != __version__:
                print(f"  Sync version differs or is unknown. If it stays that way, run exchange-mail --account {label} daemon restart.")
            if row["stale"]:
                print(f"  Warning · Cached mail may be stale. Run exchange-mail --account {label} daemon status.")
        print("Reconnect pre-0.6 clients once. Check list_accounts for the version serving a chat.")
