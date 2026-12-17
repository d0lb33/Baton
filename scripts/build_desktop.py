"""Create the isolated Apple silicon app, zip, signed feed manifest and optional DMG."""
import argparse
from hashlib import sha256
import base64
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from exchange_mail.installation import LEGACY_CLI, LEGACY_RELAY
from exchange_mail import __version__ as VERSION, desktop_update as channel

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist/desktop"
CACHE = OUT / "runtime"
# The 1.0 updater and existing agent registrations depend on the bundle path,
# identifier and main executable. Change only the display name and private helper.
APP = OUT / channel.NAME
PRODUCT = "Baton"
SOURCE = ROOT / "native"
# Keep the managed Python prefix separate from the macOS Keychain home.
BUILD_HOME = Path(os.environ.get("EXCHANGE_MAIL_BUILD_HOME", Path.home()))
TRACK = channel.channel(VERSION)


def run(*args, **options):
    subprocess.run(args, cwd=ROOT, check=True, **options)


def keypair():
    folder = OUT.parent / ".desktop-signing"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / "publisher.ed25519"
    if not path.exists():
        if (OUT / "manifest.json").exists():
            raise SystemExit("Restore the publisher key from backup. Do not silently rotate update keys.")
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as key:
            key.write(Ed25519PrivateKey.generate().private_bytes_raw())
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise SystemExit("Publisher key must be private.")
    return Ed25519PrivateKey.from_private_bytes(path.read_bytes())


def python(resources, work):
    install = BUILD_HOME / ".local/share/uv/python/cpython-3.13.12-macos-aarch64-none"
    if not install.is_dir():
        run("uv", "python", "install", "--no-bin", "3.13.12")
    binary = install / "bin/python3.13"
    CACHE.mkdir(exist_ok=True)
    lock = CACHE / "requirements.txt"
    run("uv", "export", "--all-packages", "--locked", "--no-dev", "--no-emit-workspace",
        "-o", lock, stdout=subprocess.DEVNULL)
    destination = resources / "python"
    (destination / "lib").mkdir(parents=True)
    shutil.copy2(install / "lib/libpython3.13.dylib", destination / "lib")
    lib = destination / "lib/python3.13"
    shutil.copytree(install / "lib/python3.13", lib, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", "site-packages", "ensurepip", "tkinter", "_tkinter*.so", "idlelib", "test", "tests"))
    # uv rewrites the install name and sysconfig paths to the builder's home.
    # Relocate only the bundled copies, before signing the enclosing app.
    dylib = lib.parent / "libpython3.13.dylib"
    run("install_name_tool", "-id", "@rpath/" + dylib.name, dylib)
    run("codesign", "--force", "--sign", "-", dylib)
    config = lib / "_sysconfigdata__darwin_darwin.py"
    source = config.read_text().replace(str(install), "@BUNDLE_PREFIX@")
    config.write_text(source + """
import sys
for key, value in build_time_vars.items():
    if isinstance(value, str):
        build_time_vars[key] = value.replace("@BUNDLE_PREFIX@", sys.base_prefix)
""")
    packages = lib / "site-packages"
    run("uv", "pip", "install", "--python", binary, "--link-mode=copy", "--require-hashes",
        "--only-binary", ":all:", "--target", packages, "-r", lock)
    wheels = work / "wheels"
    run("uv", "build", "--all-packages", "--wheel", "--out-dir", wheels)
    run("uv", "pip", "install", "--python", binary, "--link-mode=copy", "--target", packages, "--no-deps",
        *sorted(wheels.glob("*.whl")))
    # Generated console scripts contain absolute build paths. Use relocatable wrappers.
    shutil.rmtree(packages / "bin", ignore_errors=True)
    for path in packages.glob("*.dist-info/direct_url.json"):
        path.unlink()
    for path in destination.rglob("__pycache__"):
        shutil.rmtree(path)
    (destination / "desktop-install").touch()
    helpers = resources.parent / "Helpers"
    helpers.mkdir()
    worker = helpers / PRODUCT
    info = work / "worker.plist"
    info.write_bytes(plistlib.dumps(dict(CFBundleIdentifier=channel.ID + ".worker",
        CFBundleName=worker.name, CFBundleDisplayName=worker.name, CFBundleExecutable=worker.name,
        CFBundleVersion=VERSION)))
    run("xcrun", "clang", "-target", "arm64-apple-macos14", "-O2", "-I", install / "include/python3.13",
        SOURCE / "MailWorker.c", "-L", destination / "lib", "-lpython3.13", "-framework", "Security", "-framework", "CoreFoundation",
        "-Wl,-rpath,@executable_path/../Resources/python/lib",
        "-Wl,-sectcreate,__TEXT,__info_plist," + str(info), "-o", worker)
    run("codesign", "--force", "--sign", "-", worker)
    (resources / "bin").mkdir()
    for name, module in [(LEGACY_CLI, "mail_cli"), (LEGACY_RELAY, "exchange_mail.mcp_relay"),
                         ("baton", "mail_cli"), ("baton-mcp", "exchange_mail.mcp_relay")]:
        script = resources / "bin" / name
        script.write_text('#!/bin/sh\nexec "${0%/*}/../../Helpers/' + worker.name + '" -I -B -m ' + module + ' "$@"\n')
        script.chmod(0o755)


def build(work, public, destination=APP):
    app = work / channel.NAME
    contents = app / "Contents"
    resources = contents / "Resources"
    executables = contents / "MacOS"
    executables.mkdir(parents=True)
    resources.mkdir()
    (contents / "Info.plist").write_bytes(plistlib.dumps(dict(
        CFBundleIdentifier=channel.ID, CFBundleName=PRODUCT, CFBundleDisplayName=PRODUCT,
        CFBundleExecutable="ExchangeMail",
        CFBundlePackageType="APPL", CFBundleIconFile="Mail", CFBundleShortVersionString=VERSION.split("b")[0],
        CFBundleVersion=VERSION, EMVersion=VERSION, LSUIElement=True, LSMinimumSystemVersion="14.0",
        NSHighResolutionCapable=True, NSPrincipalClass="NSApplication",
        NSHumanReadableCopyright=PRODUCT)))
    (resources / "update.pub").write_bytes(public)
    shutil.copy2(ROOT / "LICENSE", resources / "LICENSE")
    iconset = work / "Mail.iconset"
    iconset.mkdir()
    run("swift", SOURCE / "Icon.swift", iconset)
    run("iconutil", "-c", "icns", iconset, "-o", resources / "Mail.icns")
    run("swiftc", "-swift-version", "5", "-target", "arm64-apple-macosx14.0", "-parse-as-library",
        "-O", "-whole-module-optimization", *sorted((SOURCE / "Sources").glob("*.swift")),
        "-o", executables / "ExchangeMail")
    python(resources, work)
    for path in app.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            if os.fsencode(BUILD_HOME) in data or os.fsencode(ROOT) in data:
                raise RuntimeError(f"Build machine path in {path.relative_to(app)}")
    run("codesign", "--force", "--sign", "-", app)
    run("codesign", "--verify", "--strict", app)
    channel.test(app)
    for name in ("baton", "baton-mcp", LEGACY_RELAY):
        run(resources / "bin" / name, "--version")
    if destination.exists():
        channel.swap(destination, app)
    else:
        os.replace(app, destination)


def package(work, key, notes, dmg):
    zipfile = OUT / channel.archive(VERSION)
    run("ditto", "-c", "-k", "--norsrc", "--keepParent", APP, work / zipfile.name)
    os.replace(work / zipfile.name, zipfile)
    payload = dict(channel="macos-arm64-" + TRACK, version=VERSION, notes=notes, sha256=sha256(zipfile.read_bytes()).hexdigest())
    signature = base64.b64encode(key.sign(channel.canonical(payload))).decode()
    manifest = json.dumps(dict(payload=payload, signature=signature), indent=2)
    channel.verify(manifest, key.public_key().public_bytes_raw(), TRACK)
    (OUT / "manifest.json").write_text(manifest + "\n")
    if dmg:
        image = work / "image"
        image.mkdir()
        run("ditto", APP, image / channel.NAME)
        (image / "Applications").symlink_to("/Applications")
        dest = OUT / zipfile.with_suffix(".dmg").name
        run("hdiutil", "create", "-volname", PRODUCT, "-format", "UDZO", "-srcfolder",
            image, work / dest.name)
        run("hdiutil", "verify", work / dest.name)
        os.replace(work / dest.name, dest)
    print("Built", APP)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--notes", default="Menu bar, guided setup, cached mail, sync controls and native send approvals.")
    parser.add_argument("--no-dmg", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    key = keypair()
    with tempfile.TemporaryDirectory(dir=OUT) as temporary:
        work = Path(temporary)
        build(work, key.public_key().public_bytes_raw())
        package(work, key, args.notes, not args.no_dmg)


if __name__ == "__main__":
    main()
