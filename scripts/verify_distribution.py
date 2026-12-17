"""Validate the hosted job transfer before publication. No private keys required."""
from hashlib import sha256
from pathlib import Path
import plistlib
import subprocess
import tempfile

from exchange_mail import __version__, desktop_update as updates

PUBLISHER = "082c56e34230a4c52f006869f8ed572bf65fa2d8228a6d30e6d8385e00629a94"


def main():
    out = Path("dist/desktop")
    archive = out / updates.archive(__version__)
    dmg = archive.with_suffix(".dmg")
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(["ditto", "-x", "-k", archive, directory], check=True)
        app = Path(directory) / updates.NAME
        for path in (app, dmg):
            subprocess.run(["codesign", "--verify", "--deep", "--strict", path], check=True)
            subprocess.run(["xcrun", "stapler", "validate", path], check=True)
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        key = (app / "Contents/Resources/update.pub").read_bytes()
        if (info["EMVersion"] != __version__ or info["CFBundleIdentifier"] != updates.ID
                or sha256(key).hexdigest() != PUBLISHER):
            raise SystemExit("Unexpected signed app identity or version")
        payload = updates.verify((out / "manifest.json").read_bytes(), key, updates.channel(__version__))
        if payload["version"] != __version__ or payload["sha256"] != sha256(archive.read_bytes()).hexdigest():
            raise SystemExit("Update manifest and signed archive differ")


if __name__ == "__main__":
    main()
