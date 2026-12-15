"""Attachment export under a user-selected directory. Mail never controls the path."""
import hashlib
import os
from pathlib import Path
import re
import tempfile

from . import MailError


def default_directory():
    return Path.home() / "Downloads" / "Exchange Mail"


def safe_name(name):
    name = re.split(r"[\\/:]", name)[-1]
    name = "".join(c if c.isprintable() else "_" for c in name).strip(" .") or "attachment"
    if name.startswith("-"):
        name = "_" + name
    if len(name.encode()) > 220:
        name = name.encode()[:220].decode(errors="ignore")
    return name


def named_files(files):
    """Disambiguate duplicate filenames within one message, including on macOS."""
    import unicodedata
    used = set()
    for item in files:
        name = safe_name(item["name"])
        if item["type"] == "ItemAttachment" and not name.lower().endswith(".eml"):
            name += ".eml"
        suffix = Path(name).suffix
        stem = name.removesuffix(suffix)
        candidate = name
        n = 1
        while unicodedata.normalize("NFC", candidate).casefold() in used:
            n += 1
            candidate = f"{stem} ({n}){suffix}"
        used.add(unicodedata.normalize("NFC", candidate).casefold())
        yield item, candidate


def select(files, *, attachment_id="", include_inline=True, index=None):
    if attachment_id:
        files = [a for a in files if a["id"] == attachment_id]
    elif index is not None:
        files = files[index-1:index] if 1 <= index <= len(files) else []
    elif not include_inline:
        files = [a for a in files if not a.get("inline")]
    if not files:
        raise MailError("No matching attachment. Check the message and attachment IDs or include inline files.",
                        code="attachment_not_found")
    return files


def export(tools, directory, local_id, *, attachment_id="", include_inline=False):
    """Create one private directory per call and return a manifest without base64 data."""
    files = tools.call_tool("list_attachments", {"local_id": local_id})["result"]
    selected = select(files, attachment_id=attachment_id, include_inline=include_inline)
    if tools.client:
        tools.client.cache_files(local_id, [a["id"] for a in selected])
    elif any(not a.get("cached") for a in selected):
        raise MailError("Attachment bytes are missing. Download with a live mailbox.",
                        code="attachment_not_cached")
    paths = []
    folder = None
    try:
        if directory.resolve() != directory:
            raise MailError("The configured download directory changed.", code="download_unavailable")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.resolve(strict=True) != directory:
            raise MailError("The configured download directory changed.", code="download_unavailable")
        folder = Path(tempfile.mkdtemp(prefix=f"message-{local_id}-", dir=directory))
        manifest = []
        for item, name in named_files(selected):
            path = folder / name
            digest = hashlib.sha256()
            offset = 0
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            paths.append(path)
            with os.fdopen(fd, "wb") as out:
                for chunk in tools.cache.file_chunks(local_id, item["id"]):
                    digest.update(chunk)
                    out.write(chunk)
                    offset += len(chunk)
            manifest.append(dict(attachment_id=item["id"], name=name, path=str(path),
                                 size=offset, sha256=digest.hexdigest(), inline=item.get("inline", False)))
        return {"local_id": local_id, "files": manifest, "count": len(manifest)}
    except BaseException as exc:
        for path in paths:
            path.unlink(missing_ok=True)
        if folder:
            folder.rmdir()
        if isinstance(exc, OSError):
            raise MailError("Cannot save attachments. Check the configured download directory and free space.",
                            code="download_unavailable") from None
        raise
