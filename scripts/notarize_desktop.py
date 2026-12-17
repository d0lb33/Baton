"""Build and submit the Developer ID distribution. Resume an existing submission without re-signing."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from . import build_desktop as desktop

OUT = desktop.OUT
NAME = desktop.channel.NAME
PENDING = OUT / ("notary-" + desktop.VERSION)
APP = PENDING / NAME
DMG = PENDING / Path(desktop.channel.archive(desktop.VERSION)).with_suffix(".dmg")
RECEIPT = PENDING / "submission.json"


def sign(path, identity, runtime=True):
    flags = ["--options", "runtime"] if runtime else []
    desktop.run("codesign", "--force", "--timestamp", "--sign", identity, *flags, path)
    desktop.run("codesign", "--verify", "--strict", path)


def prepare(identity, key):
    if PENDING.exists():
        raise SystemExit("Existing candidate. Resume it or move its directory aside after reviewing its status.")
    identities = subprocess.check_output(["security", "find-identity", "-v", "-p", "codesigning"], text=True)
    if not any(line.split()[1:2] == [identity] and '"Developer ID Application: ' in line
               for line in identities.splitlines()):
        raise SystemExit("Specify a valid Developer ID Application SHA-1 identity.")
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        work = Path(directory)
        candidate = work / "candidate"
        candidate.mkdir()
        app = candidate / NAME
        desktop.build(work, key.public_key().public_bytes_raw(), destination=app)
        resources = app / "Contents/Resources"
        for path in sorted(resources.rglob("*")):
            if path.is_file() and not path.is_symlink() and path.suffix in {".so", ".dylib"}:
                sign(path, identity)
        sign(app / "Contents/Helpers" / desktop.PRODUCT, identity)
        sign(app, identity)
        desktop.run("codesign", "--verify", "--deep", "--strict", app)
        desktop.channel.test(app)
        desktop.run(resources / "bin/exchange-mail-mcp", "--version")
        image = work / "image"
        image.mkdir()
        desktop.run("ditto", app, image / NAME)
        (image / "Applications").symlink_to("/Applications")
        dmg = candidate / DMG.name
        desktop.run("hdiutil", "create", "-volname", desktop.PRODUCT, "-format", "UDZO",
                 "-srcfolder", image, dmg)
        sign(dmg, identity, runtime=False)
        desktop.run("hdiutil", "verify", dmg)
        os.rename(candidate, PENDING)


def notary(profile, *args):
    command = ["xcrun", "notarytool", *args, "--keychain-profile", profile, "--output-format", "json"]
    return json.loads(subprocess.check_output(command, text=True))


def finish(profile, key, notes):
    if (APP / "Contents/Resources/update.pub").read_bytes() != key.public_key().public_bytes_raw():
        raise SystemExit("Publisher key differs from the submitted app.")
    if not RECEIPT.exists():
        submission = notary(profile, "submit", str(DMG), "--no-wait")
        RECEIPT.write_text(json.dumps(submission))
    submission_id = json.loads(RECEIPT.read_text())["id"]
    print("Apple submission", submission_id, flush=True)
    result = notary(profile, "wait", submission_id, "--timeout", "25m")
    if result.get("status") != "Accepted":
        raise SystemExit("Not accepted. Inspect the submission with xcrun notarytool log.")
    print("Accepted by Apple", flush=True)
    # Notarizing the disk image also produces a ticket for its nested app.
    # Staple the app separately for offline validation after a ZIP update.
    for item in (APP, DMG):
        desktop.run("xcrun", "stapler", "staple", item)
        desktop.run("xcrun", "stapler", "validate", item)
        desktop.run("codesign", "--verify", "--strict", item)
    desktop.run("spctl", "--assess", "--type", "execute", "--verbose=2", APP)
    desktop.run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature",
             "--verbose=2", DMG)
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        work = Path(directory)
        desktop.run("ditto", APP, work / NAME)
        shutil.copy2(DMG, work / DMG.name)
        if desktop.APP.exists():
            desktop.channel.swap(desktop.APP, work / NAME)
        else:
            os.replace(work / NAME, desktop.APP)
        os.replace(work / DMG.name, OUT / DMG.name)
        desktop.package(work, key, notes, False)
    print(sha256(DMG.read_bytes()).hexdigest(), DMG.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--identity", help="Developer ID Application identity hash")
    mode.add_argument("--resume", action="store_true")
    parser.add_argument("--profile", default="exchange-mail-beta")
    parser.add_argument("--notes", required=True)
    args = parser.parse_args()
    if len(args.notes) > 2000:
        parser.error("Notes must be at most 2000 characters")
    OUT.mkdir(parents=True, exist_ok=True)
    key = desktop.keypair()
    if not args.resume:
        prepare(args.identity, key)
    finish(args.profile, key, args.notes)


if __name__ == "__main__":
    main()
