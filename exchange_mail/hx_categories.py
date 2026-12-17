"""Outlook master categories. Keep Exchange category IDs inside the client."""
from dataclasses import dataclass
import unicodedata

from . import MailError, hx_frames, hx_wire


# Outlook desktop's zero-based category presets. See capture/HX.md for
# the distinction between documented color names and observed Hx values.
PALETTE = (
    "red", "orange", "brown", "yellow", "green", "teal", "olive", "blue",
    "purple", "cranberry", "steel", "dark-steel", "gray", "dark-gray", "black",
    "dark-red", "dark-orange", "dark-brown", "dark-yellow", "dark-green",
    "dark-teal", "dark-olive", "dark-blue", "dark-purple", "dark-cranberry",
)
COLORS = {label: code for code, label in enumerate(PALETTE)}
DELETE_WARNING = ("This removes the category from the mailbox list. Messages can keep the category name. "
                  "Recovery is unverified.")


@dataclass(frozen=True, repr=False)
class Category:
    key: str
    name: str
    color: int

    def public(self):
        label = PALETTE[self.color] if 0 <= self.color < len(PALETTE) else None
        return dict(name=self.name, color=label, color_code=self.color)


def parse(data, *, root="6.55"):
    """Require complete records with unique IDs before using a list to authorize changes."""
    group = "6.56" if root == "6.55" else "5.12"
    prefix = root + "/" + group
    fields = hx_frames._fields(data)
    rows = []
    seen = set()
    try:
        if next(fields) != (root, None):
            raise ValueError
        for field in fields:
            if field != (prefix, None):
                raise ValueError
            values = []
            for tag, kind in (("0.9", str), ("6.57", str), ("6.29", int), ("43.59", int)):
                path = prefix + "/" + tag
                if next(fields) != (path, None):
                    raise ValueError
                key, value = next(fields)
                if key != path or type(value) is not kind or (kind is str and not value.strip()):
                    raise ValueError
                values.append(value)
            row = Category(*values[:3])
            if row.key in seen:
                raise ValueError
            seen.add(row.key)
            rows.append(row)
    except (ValueError, StopIteration):
        raise MailError("Invalid Outlook category list.", code="invalid_hx_reply") from None
    return rows


def fetch(client):
    return parse(client._call(hx_wire.get_categories(), "6.55"))


def normalized(name):
    return unicodedata.normalize("NFC", name).casefold()


def create(client, name, color, *, check_cancelled=None):
    """Create once. Never repurpose an existing ID or overwrite an existing color."""
    client.require_tool("create_category")
    if (not isinstance(name, str) or not name or len(name) > 255 or name.strip() != name
            or not name.isprintable() or not isinstance(color, str) or color not in COLORS):
        raise MailError("Use a printable category name and a supported color.", code="invalid_arguments")
    code = COLORS[color]
    target = normalized(name)

    def matches(rows):
        return [row for row in rows if normalized(row.name) == target]

    before = fetch(client)
    prior = matches(before)
    if prior:
        if len(prior) != 1 or prior[0].color != code:
            raise MailError("Category name conflicts with an existing category. Check list_categories.",
                            code="category_conflict")
        return dict(prior[0].public(), outcome="already_exists", readback_verified=True)

    request = hx_wire.create_category(name, code)
    if check_cancelled:
        check_cancelled()
    try:
        reply = parse(client._call(request, "26.22"), root="26.22")
        found = matches(reply)
        if (len(found) != 1 or found[0].name != name or found[0].color != code
                or any(r.key == found[0].key for r in before)):
            raise ValueError
        after = fetch(client)
        if matches(after) != found or not set(before).issubset(after):
            raise ValueError
    except Exception:
        raise MailError("Creation unconfirmed. Check list_categories before any further action. "
                        "Do not retry automatically.", code="category_unconfirmed") from None
    return dict(found[0].public(), outcome="created", readback_verified=True)


def _target(rows, name):
    expected = normalized(name)
    matches = [r for r in rows if normalized(r.name) == expected]
    if len(matches) != 1 or matches[0].name != name:
        raise MailError("Select one exact, unambiguous name from list_categories.", code="category_conflict")
    return matches[0]


def delete(client, name, *, preview=True, confirm=None, check_cancelled=None):
    """Delete one reviewed master category. Never fall back to matching by name after review."""
    client.require_tool("delete_category")
    if (type(preview) is not bool or not isinstance(name, str) or not name.strip()
            or len(name) > 255 or not name.isprintable()):
        raise MailError("Use an exact category name.", code="invalid_arguments")
    if not preview and confirm is None:
        raise MailError("Category deletion requires confirmation.", code="confirmation_required")
    target = _target(fetch(client), name)
    review = dict(target.public(), action="delete_category", outcome="would_delete",
                  preview=True, warning=DELETE_WARNING)
    if preview:
        return review
    if check_cancelled:
        check_cancelled()
    if confirm(review) is not True:
        raise MailError("Category deletion cancelled.", code="delete_cancelled")
    before = fetch(client)
    if _target(before, name) != target:
        raise MailError("Category changed during review. Preview again.", code="category_conflict")
    expected = set(before) - {target}
    request = hx_wire.delete_category(target.key)
    if check_cancelled:
        check_cancelled()
    try:
        reply = parse(client._call(request, "26.23"), root="26.23")
        after = fetch(client)
        if set(reply) != expected or set(after) != expected:
            raise ValueError
    except Exception:
        raise MailError("Category deletion unconfirmed. Check list_categories. Do not retry automatically.",
                        code="category_unconfirmed") from None
    return dict(target.public(), action="delete_category", outcome="deleted", preview=False,
                readback_verified=True)
