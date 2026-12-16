"""Locally configured, account-bound signatures for new mail and replies."""
import base64
from dataclasses import dataclass
from hashlib import sha256
from html import escape
import re

from . import MailError, auth, compose, hx, markdown_body, storage

SLOTS = ("new", "reply")
CHOICES = ("auto", *SLOTS, "none")
_STYLE = "font-family:Helvetica,Arial,sans-serif;font-size:10.5pt;line-height:1.2;color:#333333"
# Generated signatures contain inline markup only, never another div.
_BLOCK = re.compile(r'<div\b[^>]*\bid="exchange-mail-signature-(new|reply)"[^>]*>.*?</div>', re.I | re.S)


def _path(identity):
    # Account changes under the same profile must never reuse another sender's details.
    return auth.STATE / ("signatures-" + sha256(identity.encode()).hexdigest() + ".enc")


def load(identity):
    path = _path(identity)
    return storage.read_json(path) if path.is_file() else {}


def change(identity, target, entry):
    settings = load(identity)
    slots = SLOTS if target == "both" else (target,)
    for slot in slots:
        if entry is None:
            settings.pop(slot, None)
        else:
            render(slot, **entry)  # Validate before replacing either default.
            settings[slot] = entry
    storage.write_json(_path(identity), settings)
    return sorted(settings)


@dataclass(frozen=True, repr=False)
class Signature:
    slot: str
    html: str
    text: str
    markdown: str
    targets: tuple
    png: bytes | None = None

    @property
    def content_id(self):
        return logo_id(self.png) if self.png else None

    @property
    def filename(self):
        return self.content_id.split("@")[0] + ".png"

    def strip_copy(self, body):
        return _strip_suffix(body, self.text, self.markdown)


def _strip_suffix(body, *suffixes):
    intro, marker, history = body.partition(compose.SEPARATOR)
    for suffix in suffixes:
        if suffix and intro.rstrip().endswith("\n" + suffix):
            return intro.rstrip()[:-len(suffix)].rstrip() + marker + history
    return body


def _existing(html):
    return _BLOCK.search(html.partition('id="mail-editor-reference-message-container"')[0])


def edit(identity, choice, html, body):
    """A copied read_message body may still include the previous visible footer."""
    footer = select(identity, choice, editing=html)
    previous = _existing(html)
    if previous and choice != "auto":
        text = hx.visible_text(previous[0])
        if text and compose.DIVIDER not in text:
            body = _strip_suffix(body, text)
    return footer, footer.strip_copy(body) if footer else body


def replaced_logo(html, footer):
    """Identify only our generated image, never one also used in quoted history."""
    previous = _existing(html)
    if previous:
        match = re.search(r'src="cid:(signature-[a-f0-9]{64}@exchange-mail\.local)"', previous[0])
        if match and html.count(match[1]) == 1 and (not footer or footer.content_id != match[1]):
            return match[1]
    return None


def logo_id(data):
    return "signature-" + sha256(data).hexdigest() + "@exchange-mail.local"


def decode_png(encoded):
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        data = b""
    if (not 45 <= len(data) <= 256 * 1024
            or not data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
            or not data.endswith(b"\0\0\0\0IEND\xaeB`\x82")
            or not all(1 <= int.from_bytes(data[i:i+4], "big") <= 4096 for i in (16, 20))):
        raise MailError("Use a PNG logo up to 256 KiB and 4096 pixels per side.", code="invalid_signature")
    return data


def public(settings):
    return {slot: dict({k: v for k, v in entry.items() if k != "logo_png"},
                       embedded_logo=bool(entry.get("logo_png"))) for slot, entry in settings.items()}


def render(slot, *, markdown, logo_url=None, logo_png=None, logo_link=None, logo_alt="Logo", logo_width=80):
    markdown = compose.normalized(markdown).strip()
    if (slot not in SLOTS or not markdown or len(markdown) > 8192 or compose.DIVIDER in markdown
            or any(not c.isprintable() and c not in "\n\t\xa0" for c in markdown)):
        raise MailError("Use 1–8192 characters of signature text without a quote divider.", code="invalid_signature")
    logo = ""
    png = decode_png(logo_png) if logo_png is not None else None
    if png and logo_url:
        raise MailError("Choose one embedded or hosted logo.", code="invalid_signature")
    if logo_url or png:
        if ((logo_url and (not logo_url.startswith("https://") or " " in logo_url)) or not 1 <= logo_width <= 600
                or not logo_alt.strip() or not logo_alt.isprintable() or len(logo_alt) > 100):
            raise MailError("Provide a PNG or HTTPS logo, alt text and width of 1–600 pixels.", code="invalid_signature")
        src = "cid:" + logo_id(png) if png else markdown_body.link(logo_url)
        logo = (f'<img src="{src}" alt="{escape(logo_alt)}" '
                f'width="{logo_width}" style="border:0;width:{logo_width}px;height:auto">')
        if logo_link:
            logo = f'<a href="{markdown_body.link(logo_link)}">{logo}</a>'
        logo += "<br>"
    elif logo_link:
        raise MailError("Provide an image for the logo link.", code="invalid_signature")
    content = markdown_body.inline(markdown)
    html = f'<div id="exchange-mail-signature-{slot}" style="{_STYLE}"><br>{logo}{content}</div>'
    visible = hx._Text()
    visible.feed(html)
    visible.close()
    text = "".join(visible.parts).strip()
    if not text or compose.DIVIDER in text or visible.links_truncated:
        raise MailError("Include visible signature text and at most 50 links.", code="invalid_signature")
    targets = tuple(visible.links) + ((logo_url,) if logo_url else ())
    return Signature(slot, html, text, markdown, targets, png)


def select(identity, choice, *, reply=False, editing=None):
    """On edit preserve the existing selection, even for an unquoted reply."""
    if choice not in CHOICES:
        raise MailError("Choose auto, new, reply or none.", code="invalid_signature")
    if choice == "none":
        return None
    existing = None
    if choice == "auto" and editing is not None:
        existing = _existing(editing)
        if not existing:
            return None
        choice = existing[1].lower()
    slot = ("reply" if reply else "new") if choice == "auto" else choice
    entry = load(identity).get(slot)
    selected = render(slot, **entry) if entry else None
    if existing and (not selected or not compose.same_markup(selected.html, existing[0])):
        raise MailError("Signature changed. Choose new, reply or none explicitly after review.", code="draft_conflict")
    if not selected and choice != "auto":
        raise MailError(f"Set the {slot} signature for this account first.", code="signature_required")
    return selected


def review(html, signature):
    """Only exempt the verified local footer from the ordinary embedded-link guard."""
    if signature:
        match = _BLOCK.search(html)
        if not match or not compose.same_markup(signature.html, match[0]):
            raise MailError("Signature changed. Review in Outlook.", code="send_conflict")
        html = html[:match.start()] + html[match.end():]
    if not html or re.search(r"<(?:a|img|iframe|object|script|form)\b|url\s*\(", html, re.I):
        raise MailError("Review this draft directly in Outlook.", code="send_review_required")
    if signature and signature.targets:
        return "\n\nSignature links and images for review only\n" + "\n".join(signature.targets)
    return ""


def manage(identity, operation, *, target=None, copy_from=None, **options):
    """Agent configuration is local. Never accept file paths, raw HTML or remote image URLs."""
    settings = load(identity)
    if operation == "get_signatures":
        return public(settings)
    if operation == "set_signature":
        if copy_from and copy_from not in settings:
            raise MailError("The selected source signature is unset.", code="signature_required")
        entry = dict(settings.get(copy_from, {}))
        if "logo_png" in options:
            entry.pop("logo_url", None)
        entry.update(options)
        if not entry.get("markdown"):
            raise MailError("Provide markdown or copy_from.", code="invalid_signature")
        if not (entry.get("logo_png") or entry.get("logo_url")) and options.keys() & {"logo_alt", "logo_width"}:
            raise MailError("Supply an embedded logo or copy an existing one.", code="invalid_signature")
    elif operation == "clear_signature":
        entry = None
    else:
        raise MailError("Unknown signature action.", code="invalid_arguments")
    change(identity, target, entry)
    return public(load(identity))
