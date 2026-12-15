"""Bind numbered Outlook folder searches to the signed-in Hx account."""
import argparse
import json
from pathlib import Path

from exchange_mail import auth, hx
from hx_live.directory import save
from hx_live import LiveSession


def directory(observations, manifest, inbox, drafts):
    keys = {}
    for row in observations:
        if row.get("event") != "request" or row.get("root") != "32.36" or "slot" not in row:
            continue
        refs = {r["key"] for r in row.get("refs", ()) if r["path"] == "32.36/32.37/21.38"}
        if len(refs) != 1:
            raise ValueError("Expected a single-folder search.")
        slot = str(row["slot"])
        key = refs.pop()
        if keys.setdefault(slot, key) != key:
            raise ValueError("Conflicting references for one folder.")
    matched = False
    for slot, meta in manifest.items():
        if meta.get("role") == "inbox":
            keys[slot] = inbox.hex()
        if meta.get("role") == "drafts":
            if not drafts or keys.get(slot) != drafts.hex():
                raise ValueError("Drafts does not match the selected account.")
            matched = True
    if not matched:
        raise ValueError("Missing Drafts account check.")
    rows = []
    for slot, meta in manifest.items():
        row = dict(key=keys[slot], name=meta["name"], role=meta.get("role", "unknown"))
        if "parent" in meta:
            row["parent"] = keys[str(meta["parent"])]
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    client = LiveSession(auth.session())
    manifest = json.loads(args.manifest.read_text())
    inbox = {r["parent"] for r in hx._records(next(client.initial_documents())) if r.get("folder_class") == 1}
    if len(inbox) != 1:
        raise SystemExit("Could not establish the primary Inbox.")
    with args.report.open() as stream:
        rows = directory(map(json.loads, stream), manifest, inbox.pop(), client._folders.get(2))
    save(client.account, rows)
    print("Stored", len(rows), "folder references in the private account directory.")


if __name__ == "__main__":
    main()
