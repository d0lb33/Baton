"""Opt-in 1.0 beta channel. The pinned key authenticates both version and archive."""
import base64
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import MailError, __version__
from .installation import desktop_bin

BASE = "https://github.com/d0lb33/exchange-mail-mcp/releases/download"
FEED = BASE + "/desktop-beta/manifest.json"
NAME = "Exchange Mail Beta.app"
ID = "com.d0lb33.exchange-mail.beta"
CHANNEL = "macos-arm64-1.0-beta"
MAX = 160 * 1024 * 1024


def number(version):
    match = re.fullmatch(r"1\.0\.0b([1-9][0-9]{0,5})", version)
    if not match:
        raise ValueError("Unsupported beta version")
    return int(match[1])


def archive(version):
    number(version)
    return f"ExchangeMail-{version}-arm64.zip"


def canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")


def verify(raw, key):
    data = json.loads(raw)
    payload = data["payload"]
    Ed25519PublicKey.from_public_bytes(key).verify(base64.b64decode(data["signature"], validate=True),
                                                   canonical(payload))
    number(payload["version"])
    if (payload["channel"] != CHANNEL or not re.fullmatch("[a-f0-9]{64}", payload["sha256"])
            or not isinstance(payload["notes"], str) or len(payload["notes"]) > 2000):
        raise ValueError("Wrong channel or invalid manifest")
    return payload


def fetch(url, maximum):
    with requests.Session() as session:
        session.trust_env = False
        with session.get(url, timeout=(5, 25), stream=True) as response:
            if response.status_code == 404 and url == FEED:
                return None
            response.raise_for_status()
            result = bytearray()
            for chunk in response.iter_content(65536):
                result.extend(chunk)
                if len(result) > maximum:
                    raise ValueError("Oversized update")
            return bytes(result)


def layout():
    binaries = desktop_bin()
    if not binaries:
        raise MailError("Install the desktop beta to use this updater.")
    return binaries.parents[2], (binaries.parent / "update.pub").read_bytes()


def stage(app, raw, data, payload, key):
    if sha256(data).hexdigest() != payload["sha256"]:
        raise ValueError("Wrong archive")
    folder = Path(tempfile.mkdtemp(prefix=".exchange-beta-", dir=app.parent))
    try:
        (folder / "manifest.json").write_bytes(raw)
        (folder / "update.zip").write_bytes(data)
        unpack(folder, payload, key)
        return folder
    except BaseException:
        shutil.rmtree(folder)
        raise


def unpack(folder, payload, key):
    target = folder / NAME
    subprocess.run(["/usr/bin/ditto", "-x", "-k", folder / "update.zip", folder], check=True, timeout=90)
    info = plistlib.loads((target / "Contents/Info.plist").read_bytes())
    if (info.get("CFBundleIdentifier") != ID or info.get("EMVersion") != payload["version"]
            or (target / "Contents/Resources/update.pub").read_bytes() != key):
        raise ValueError("Wrong app or key")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", target], check=True, timeout=20)
    test(target)


def test(target):
    subprocess.run([target / "Contents/MacOS/ExchangeMail", "--self-test"], timeout=25,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def run(request):
    app, key = layout()
    try:
        raw = fetch(FEED, 32768)
        if raw is None:
            return dict(available=False, status="No beta feed published yet.")
        payload = verify(raw, key)
        version = payload["version"]
        if number(version) <= number(__version__):
            return dict(available=False, status="You have the latest beta.", notes=payload["notes"])
        if request["op"] == "check-update":
            return dict(available=True, version=version, status=f"1.0 Beta {number(version)} is available.",
                        notes=payload["notes"])
        if version != request["expected"]:
            raise MailError("The beta changed. Check again before installing.")
        if not os.access(app.parent, os.W_OK) or "/AppTranslocation/" in str(app):
            raise MailError("Move the app to a writable Applications folder and reopen it.")
        data = fetch(f"{BASE}/v{version}/{archive(version)}", MAX)
        folder = stage(app, raw, data, payload, key)
        return dict(staged=True, stage=str(folder))
    except requests.RequestException:
        raise MailError("Could not reach the beta channel. Try again later.") from None
    except (KeyError, ValueError, TypeError, InvalidSignature, OSError, subprocess.SubprocessError):
        raise MailError("Update verification failed. Your installed app is unchanged.") from None


def swap(a, b):
    # macOS renamex_np(RENAME_SWAP) exchanges two entries atomically on the same volume.
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.renamex_np(os.fsencode(a), os.fsencode(b), 2) != 0:
        raise OSError(ctypes.get_errno(), "Cannot switch app bundles")


def reopen(app):
    subprocess.run(["/usr/bin/open", app], check=True, timeout=15)


def install(app, folder, key):
    payload = verify((folder / "manifest.json").read_bytes(), key)
    if (number(payload["version"]) <= number(__version__)
            or sha256((folder / "update.zip").read_bytes()).hexdigest() != payload["sha256"]):
        raise ValueError("Stale update")
    # Extract the authenticated archive again into a fresh private directory.
    fresh = Path(tempfile.mkdtemp(prefix=".exchange-beta-", dir=app.parent))
    try:
        os.replace(folder / "update.zip", fresh / "update.zip")
        unpack(fresh, payload, key)
        target = fresh / NAME
        swap(app, target)
        try:
            test(app)
            reopen(app)
        except BaseException:
            swap(app, target)
            raise
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def main():
    app, key = layout()
    folder = Path(sys.argv[1])
    if (folder.is_symlink() or folder.parent.resolve() != app.parent.resolve()
            or not re.fullmatch(r"\.exchange-beta-[a-z0-9_]{8}", folder.name)
            or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077):
        raise ValueError("Unsafe update directory")
    pid = int(sys.argv[2])
    if pid <= 1:
        return
    for _ in range(150):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(.1)
    else:
        return
    try:
        install(app, folder, key)
    except Exception:
        reopen(app)
        raise
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
