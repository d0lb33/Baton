"""Advisory GitHub and local Homebrew checks. Never execute or relay release text."""
import fcntl
import json
import os
import re
import sys
from pathlib import Path
import tempfile
import time
from urllib.parse import unquote, urlsplit

import requests

from . import __version__
from .state import STATE

API = "https://api.github.com/repos/d0lb33/exchange-mail-mcp/releases/latest"
RELEASES = "https://github.com/d0lb33/exchange-mail-mcp/releases/tag"
DAY = 86400
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def _fetch():
    # Ignore .netrc, cookies from other clients, redirects and environment credentials.
    with requests.Session() as http:
        http.trust_env = False
        with http.get(API, timeout=(3, 5), allow_redirects=False, stream=True) as reply:
            if reply.status_code != 200:
                return None
            body = bytearray()
            for part in reply.iter_content(8192):
                body.extend(part)
                if len(body) > 65536:
                    return None
            data = json.loads(body)
            if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
                return None
            tag = data.get("tag_name")
            if isinstance(tag, str) and tag.startswith("v") and _VERSION.fullmatch(tag[1:]):
                return tag[1:]
    return None


def _cached(path):
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict) and type(data.get("checked_at")) is int:
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _write(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
        try:
            json.dump(data, file)
            file.flush()
            os.replace(file.name, path)
        finally:
            if os.path.exists(file.name):
                os.unlink(file.name)


def local_source():
    return Path(sys.prefix) / "local-update-source"


def _version(value):
    if isinstance(value, str) and _VERSION.fullmatch(value):
        return tuple(map(int, value.split(".")))
    return ()


def _status(latest):
    installed, published = _version(__version__), _version(latest)
    if published == installed:
        return "current"
    return "available" if published > installed else "ahead"


def _local(result):
    # Read one literal version, never evaluate Ruby or forward paths or formula text.
    source = urlsplit(local_source().read_text().strip())
    result["source"] = "local-homebrew"
    if source.scheme != "file" or source.netloc or not source.path.startswith("/"):
        return result
    path = Path(unquote(source.path))
    if path.name != "exchange-mail.rb" or path.is_symlink() or not path.is_file():
        return result
    with path.open() as stream:
        versions = re.findall(r'^  version "([^"\n]+)"$', stream.read(65536), re.M)
    if len(versions) != 1 or not _VERSION.fullmatch(versions[0]):
        return result
    latest = versions[0]
    result.update(status=_status(latest), latest=latest)
    if result["status"] == "available":
        result["command"] = ('git -C "$(brew --repo d0lb33/local-mail)" pull --ff-only && '
                             'HOMEBREW_NO_AUTO_UPDATE=1 brew upgrade d0lb33/local-mail/exchange-mail')
    return result


def check():
    """Cache failures too. Share one check across host processes and accounts."""
    result = {"installed": __version__, "status": "unavailable"}
    if not _version(__version__) or os.environ.get("EXCHANGE_MAIL_UPDATE_CHECK", "1") != "1":
        return dict(result, status="disabled")
    try:
        if local_source().is_file():
            return _local(result)
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = STATE / "release-check.json"
        fd = os.open(STATE / "release-check.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = int(time.time())
            data = _cached(path)
            # Recheck once after an upgrade, including legacy unversioned
            # caches. An older host still running can reuse the newer check.
            fresh = 0 <= now - data.get("checked_at", -DAY) < DAY
            if not fresh or _version(data.get("checked_for")) < _version(__version__):
                data = {"checked_at": now, "checked_for": __version__}
                _write(path, data)
                data["latest"] = _fetch()
                _write(path, data)
            result["checked_at"] = data["checked_at"]
            latest = data.get("latest")
            if _version(latest):
                result.update(status=_status(latest), latest=latest, url=f"{RELEASES}/v{latest}")
                if result["status"] == "available" and (Path(sys.prefix) / "homebrew-install").is_file():
                    result["command"] = "brew update && brew upgrade d0lb33/mail/exchange-mail"
    except Exception:
        # A release service failure must never cancel the MCP task group.
        pass
    return result
