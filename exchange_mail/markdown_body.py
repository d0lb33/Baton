"""Render a small Markdown vocabulary as Outlook-compatible, inline-styled HTML."""
from html import escape
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from . import MailError
from .compose import FONT


# Emit only known tokens. Neither raw HTML nor user-provided styles reach the editor.
_STYLES = {
    "p": f"{FONT};margin:0 0 10pt 0",
    "ul": "margin:0 0 10pt 0;padding-left:24pt",
    "ol": "margin:0 0 10pt 0;padding-left:24pt",
    "li": f"{FONT};margin:0 0 3pt 0",
    "blockquote": "margin:0 0 10pt 0;padding-left:10pt;border-left:3px solid #7796b7",
    "table": "border-collapse:collapse;margin:0 0 12pt 0",
    "th": f"{FONT};font-weight:bold;text-align:left;background-color:#e7eff7;border:1px solid #b6c6d6;padding:5pt 9pt",
    "td": f"{FONT};border:1px solid #b6c6d6;padding:5pt 9pt",
    "code": "font-family:Consolas,monospace;font-size:11pt;background-color:#f2f4f6",
    "a": "color:#0563c1;text-decoration:underline",
    **{f"h{i}": f"{FONT};font-size:{size}pt;font-weight:bold;margin:10pt 0 5pt 0"
       for i, size in enumerate((18, 15, 13, 12, 12, 12), 1)},
}
_TAGS = set(_STYLES) | {"strong", "em", "thead", "tbody", "tr"}


def link(href):
    try:
        url = urlsplit(href)
        if (len(href) <= 4096 and href.isprintable() and "\\" not in href
                and ((url.scheme in ("http", "https") and url.hostname and url.username is None)
                     or (url.scheme == "mailto" and url.path and not url.netloc))):
            return escape(href)
    except ValueError:
        pass
    raise MailError("Use an absolute HTTP, HTTPS or mailto link.", code="invalid_draft")


def _render(tokens):
    for token in tokens:
        if token.hidden:
            continue  # Tight lists omit paragraph wrappers.
        kind, tag = token.type, token.tag
        if kind == "inline":
            yield from _render(token.children)
        elif kind == "text":
            yield escape(token.content)
        elif kind in ("softbreak", "hardbreak"):
            yield "<br>"
        elif kind == "hr":
            yield '<hr style="border:0;border-top:1px solid #b6c6d6">'
        elif kind in ("code_inline", "code_block", "fence"):
            code = f'<code style="{_STYLES["code"]}">{escape(token.content)}</code>'
            yield code if kind == "code_inline" else f'<pre style="white-space:pre-wrap">{code}</pre>'
        elif kind == "image":
            raise MailError("Markdown images are unsupported. Attach the image as a file.", code="invalid_draft")
        elif tag in _TAGS and token.nesting == 1:
            attrs = f' style="{_STYLES[tag]}"' if tag in _STYLES else ""
            if tag == "a":
                attrs += f' href="{link(token.attrGet("href") or "")}"'
            elif tag == "ol" and token.attrGet("start") is not None:
                attrs += f' start="{int(token.attrGet("start"))}"'
            yield f"<{tag}{attrs}>"
        elif tag in _TAGS and token.nesting == -1:
            yield f"</{tag}>"
        else:
            raise MailError("Unsupported Markdown content.", code="invalid_draft")


def render(text):
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    return "".join(_render(parser.parse(text)))


def inline(text):
    """Keep line breaks and inline formatting without headings, lists or tables."""
    return "".join(_render(MarkdownIt("commonmark", {"html": False}).parseInline(text)))
