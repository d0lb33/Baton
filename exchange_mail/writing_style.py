"""Optional, local composition guidance. Never a source of tool permissions."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import os
import re

from . import MailError, auth, storage

GUIDE_LIMIT = 65536
SUMMARY_LIMIT = 500
FORMATS = ("plain", "markdown", "html")


def _path(identity):
    if not isinstance(identity, str) or not identity:
        raise MailError("Choose a signed-in mailbox.", code="account_required")
    return auth.STATE / ("writing-style-" + sha256(identity.encode()).hexdigest() + ".enc")


def _valid_text(value, limit):
    return (isinstance(value, str) and len(value) <= limit
            and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", value))


def _validate(style):
    if (not isinstance(style, dict) or set(style) != {"guide", "summary", "preferred_format", "enabled"}
            or type(style["enabled"]) is not bool or style["preferred_format"] not in FORMATS):
        raise MailError("Choose plain, markdown or html and a valid enabled setting.", code="invalid_style")
    if not _valid_text(style["guide"], GUIDE_LIMIT) or not style["guide"].strip():
        raise MailError("Provide a writing guide of 1–65,536 characters.", code="invalid_style")
    if not _valid_text(style["summary"], SUMMARY_LIMIT):
        raise MailError("Use at most 500 characters for the writing summary.", code="invalid_style")
    return style


def load(identity):
    path = _path(identity)
    try:
        return _validate(storage.read_json(path))
    except FileNotFoundError:
        return {}


def brief(style):
    """Never expose examples or any part of a disabled guide automatically."""
    if not style.get("enabled"):
        return {"enabled": False}
    return dict(enabled=True, summary=style["summary"], preferred_format=style["preferred_format"],
                has_detailed_guide=True)


def propose(previous, *, guide=None, summary=None, preferred_format=None, enabled=None):
    changes = dict(guide=guide, summary=summary, preferred_format=preferred_format, enabled=enabled)
    if all(v is None for v in changes.values()):
        raise MailError("Specify a writing style change.", code="invalid_arguments")
    style = dict(previous or dict(guide="", summary="", preferred_format="markdown", enabled=True))
    style.update({k: v for k, v in changes.items() if v is not None})
    return _validate(style)


@contextmanager
def _editing(identity, expected):
    path = _path(identity)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if expected is not None and expected != load(identity):
            raise MailError("Writing style changed during review. Review it again.", code="style_changed")
        yield path


def set_style(identity, *, guide=None, summary=None, preferred_format=None, enabled=None, expected=None):
    with _editing(identity, expected) as path:
        style = propose(load(identity), guide=guide, summary=summary, preferred_format=preferred_format,
                        enabled=enabled)
        storage.write_json(path, style)
        return style


def clear(identity, *, expected=None):
    with _editing(identity, expected) as path:
        path.unlink(missing_ok=True)
    return {}
