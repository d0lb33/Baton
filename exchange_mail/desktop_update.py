"""Signed Mac updates. Stable is the default and beta is opt-in. The pinned key authenticates both version and archive."""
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

from . import MailError, __version__, github_release
from .installation import desktop_bin
from .versions import channel, order

NAME = "Exchange Mail.app"
ID = "com.d0lb33.exchange-mail"
MAX = 160 * 1024 * 1024


def allowed(selection):
    if selection == "stable":
        return ("stable",)
    if selection == "beta":
        return ("stable", "beta")
    raise ValueError("Unknown update channel")


def archive(version):
    order(version)
    return f"ExchangeMail-{version}-arm64.zip"


def canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")


def verify(raw, key, selection="stable"):
    data = json.loads(raw)
    payload = data["payload"]
    Ed25519PublicKey.from_public_bytes(key).verify(base64.b64decode(data["signature"], validate=True),
                                                   canonical(payload))
    kind = channel(payload["version"])
    if (kind not in allowed(selection) or payload["channel"] != "macos-arm64-" + kind or not re.fullmatch("[a-f0-9]{64}", payload["sha256"])
            or not isinstance(payload["notes"], str) or len(payload["notes"]) > 2000):
        raise ValueError("Wrong channel or invalid manifest")
    return payload


def release_root():
    try:
        repository = github_release.resolve()
    except requests.HTTPError as exc:
        # Shared networks can hit GitHub's anonymous API limit. Only signed app
        # updates can use the original web route, never unsigned CLI notices.
        if exc.response is None or exc.response.status_code not in (403, 429):
            raise
        repository = github_release.ORIGINAL
    return f"https://github.com/{repository}/releases"


def fetch(url, maximum):
    with requests.Session() as session:
        session.trust_env = False
        with session.get(url, timeout=(5, 25), stream=True) as response:
            if response.status_code == 404 and url.endswith("/download/desktop-preview/manifest.json"):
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
        raise MailError("Install the Mac app to use this updater.")
    return binaries.parents[2], (binaries.parent / "update.pub").read_bytes()


def stage(app, raw, data, payload, key):
    if sha256(data).hexdigest() != payload["sha256"]:
        raise ValueError("Wrong archive")
    folder = Path(tempfile.mkdtemp(prefix=".exchange-update-", dir=app.parent))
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
        selection = request.get("channel", "stable")
        tracks = allowed(selection)
        root = release_root()
        candidates = []
        for kind in tracks:
            feed = "latest/download" if kind == "stable" else "download/desktop-preview"
            raw = fetch(f"{root}/{feed}/manifest.json", 32768)
            if raw is None and kind == "beta":
                continue  # No previews published yet.
            payload = verify(raw, key, kind)
            if channel(payload["version"]) != kind:
                raise ValueError("Wrong feed")
            candidates.append((order(payload["version"]), raw, payload))
        newest, raw, payload = max(candidates, key=lambda item: item[0])
        version = payload["version"]
        if newest <= order(__version__):
            status = ("Waiting for a newer stable release." if selection == "stable" and channel(__version__) == "beta"
                      else "Exchange Mail is up to date.")
            return dict(available=False, status=status)
        if request["op"] == "check-update":
            return dict(available=True, version=version, status=f"Exchange Mail {version} is available.",
                        notes=payload["notes"])
        if request["op"] != "install-update" or version != request["expected"]:
            raise MailError("The update changed. Check again before installing.")
        if not os.access(app.parent, os.W_OK) or "/AppTranslocation/" in str(app):
            raise MailError("Move the app to a writable Applications folder and reopen it.")
        data = fetch(f"{root}/download/v{version}/{archive(version)}", MAX)
        folder = stage(app, raw, data, payload, key)
        return dict(staged=True, stage=str(folder))
    except requests.RequestException:
        raise MailError("Could not reach the update service. Try again later.") from None
    except (KeyError, ValueError, TypeError, RecursionError, InvalidSignature, OSError, subprocess.SubprocessError):
        raise MailError("Update verification failed. Your installed app is unchanged.") from None


def swap(a, b):
    # macOS renamex_np(RENAME_SWAP) exchanges two entries atomically on the same volume.
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.renamex_np(os.fsencode(a), os.fsencode(b), 2) != 0:
        raise OSError(ctypes.get_errno(), "Cannot switch app bundles")


def reopen(app):
    subprocess.run(["/usr/bin/open", app], check=True, timeout=15)


def install(app, folder, key, selection="stable"):
    payload = verify((folder / "manifest.json").read_bytes(), key, selection)
    if (order(payload["version"]) <= order(__version__)
            or sha256((folder / "update.zip").read_bytes()).hexdigest() != payload["sha256"]):
        raise ValueError("Stale update")
    # Extract the authenticated archive again into a fresh private directory.
    fresh = Path(tempfile.mkdtemp(prefix=".exchange-update-", dir=app.parent))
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
            or not re.fullmatch(r"\.exchange-update-[a-z0-9_]{8}", folder.name)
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
        install(app, folder, key, sys.argv[3])
    except Exception:
        reopen(app)
        raise
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
