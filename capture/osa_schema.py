"""Extract XML element shapes from local Outlook Osa diagnostics. No values or paths."""
from collections import Counter
from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import re
import sys
from xml.parsers import expat
import zlib

DEFAULT = (Path.home() / "Library/Group Containers/UBF8T346G9.Office/Outlook"
           / "Outlook 15 Profiles/Main Profile/Osa")
REPORT = Path(__file__).resolve().parents[1] / "captures" / "osa-schema.json"
MAX_BYTES = 8 * 1024 * 1024
MAX_TAGS = 8192
MAX_DEPTH = 64
MAX_SHAPES = 512
MAX_FILES = 5000
# Skip whole documents containing sign-in related elements. Attribute values,
# text, file names, mailbox names and XML namespaces are never emitted.
SENSITIVE = re.compile("password|credential|authorization|bearer|oauth|cookie|accessToken|refreshToken|signIn|login", re.I)
TAG = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,79}")


def shape(data):
    """Return ordered (depth, local name) pairs. Discard non-XML and partial files."""
    if len(data) > MAX_BYTES:
        raise ValueError
    stream = []
    depth = 0

    def invalid(*_):
        raise ValueError

    def enter(name, _attrs):
        nonlocal depth
        tag = name.split("}")[-1]
        if (not TAG.fullmatch(tag) or SENSITIVE.search(tag)
                or depth >= MAX_DEPTH or len(stream) >= MAX_TAGS):
            raise ValueError
        stream.append((depth, tag))
        depth += 1

    def leave(_name):
        nonlocal depth
        depth -= 1

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = invalid
    parser.ExternalEntityRefHandler = invalid
    parser.StartElementHandler = enter
    parser.EndElementHandler = leave
    parser.Parse(data, True)
    return tuple(stream)


def collect(directory):
    logs = [d for d in directory.iterdir() if d.name.startswith("OutlookServiceApiLogs_")
            and not d.is_symlink() and d.is_dir()]
    # Outlook builds differ in filename suffix. Check the gzip signature.
    paths = [p for d in logs for p in d.rglob("*") if not p.is_symlink() and p.is_file()]
    paths.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    shapes, roots = Counter(), Counter()
    counts = Counter(directories=len(logs), candidates=len(paths))
    for path in paths[:MAX_FILES]:
        try:
            with path.open("rb") as src:
                if src.read(2) != b"\x1f\x8b":
                    counts["other"] += 1
                    continue
                src.seek(0)
                with closing(gzip.GzipFile(fileobj=src)) as compressed:
                    doc = shape(compressed.read(MAX_BYTES + 1))
        except (EOFError, ValueError, OSError, expat.ExpatError, zlib.error):
            counts["skipped"] += 1
            continue
        roots[doc[0][1]] += 1
        if len(shapes) < MAX_SHAPES or doc in shapes:
            shapes[doc] += 1
        else:
            counts["additional_shapes"] += 1
    return {"counts": dict(counts), "roots": dict(roots),
            "shapes": [{"count": n, "elements": list(tags)} for tags, n in shapes.items()]}


def choose_folder():
    """Let the user explicitly select the Outlook log directory in the native picker."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        selected = filedialog.askdirectory(
            parent=root, initialdir=str(DEFAULT.parent), mustexist=True,
            title="Select Osa for the Outlook XML field report")
    finally:
        root.destroy()
    if not selected:
        sys.exit("Cancelled. No logs read.")
    if Path(selected) != DEFAULT:
        sys.exit("Only the Outlook Main Profile Osa folder can be used. No logs read.")
    return Path(selected)


def main():
    try:
        if sys.argv[1:] not in ([], ["--choose"]):
            sys.exit("Usage: capture/osa_schema.py [--choose]")
        report = collect(choose_folder() if sys.argv[1:] else DEFAULT)
        REPORT.parent.mkdir(exist_ok=True, mode=0o700)
        with os.fdopen(os.open(REPORT, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
            json.dump(report, out, separators=(",", ":"))
    except FileExistsError:
        sys.exit("The report already exists. Move it before making another.")
    except PermissionError:
        sys.exit("Outlook log access denied. No mailbox permissions were changed.")
    except OSError:
        sys.exit("Could not read Outlook diagnostics or write the local report.")
    print(f"Saved {len(report['shapes'])} XML shapes to captures/osa-schema.json.")


if __name__ == "__main__":
    main()
