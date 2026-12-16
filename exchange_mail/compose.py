"""Outlook-style HTML for authored text and a separate sanitized original."""
from html import escape
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

from . import MailError

FONT = "font-family:Aptos,Arial,Helvetica,sans-serif;font-size:12pt;color:rgb(0,0,0)"
STYLE = "direction:ltr;" + FONT
DIVIDER = "----- Original Message -----"
SEPARATOR = "\n\n" + DIVIDER + "\n"
HEADER = re.compile(r"^(From|Sent|Date|To|Cc|Subject): (.*)$")


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def same_edit_text(actual, expected):
    """Some hosts copy Outlook's nonbreaking spaces as ordinary spaces in a quote."""
    intro, marker, history = actual.partition(SEPARATOR)
    other, divider, quoted = expected.partition(SEPARATOR)
    return (intro == other and marker == divider
            and history.replace("\xa0", " ") == quoted.replace("\xa0", " "))


def edit_content(body, current, html, *, preserve_quote):
    """Reuse the live, sanitized reference body when an edit retains its history."""
    _, existing, history = current.partition(SEPARATOR)
    intro, marker, _ = body.partition(SEPARATOR)
    if preserve_quote and (not existing or marker or not body.strip()):
        raise MailError("Use preserve_quote with only new text on an existing quoted reply.",
                        code="invalid_draft")
    if not existing or not (preserve_quote or marker):
        return body, None
    restored = intro.rstrip() + SEPARATOR + history
    if not preserve_quote and not same_edit_text(restored, body):
        raise MailError("Quoted history changed. Use preserve_quote with only the new reply text.",
                        code="draft_conflict")
    # Extract only the wrapper generated below. render() sanitizes it again
    # and prepare_draft verifies the full visible history before any write.
    _, _, reference = html.partition('<div id="mail-editor-reference-message-body">')
    if reference:
        reference = re.sub(r'^<div class="ms-outlook-mobile-reference-message skipProofing"[^>]*>',
                           "", reference, count=1)
    elif preserve_quote:
        raise MailError("Could not isolate the original quote. Review the draft in Outlook.",
                        code="quote_mismatch")
    return restored, reference or None


def _lines(text):
    return escape(normalized(text)).replace("\n", "<br>")


class _Quote(HTMLParser):
    """Retain document structure, safe hyperlinks and inline attachment references only."""
    tags = frozenset("div p b strong i em u s sub sup blockquote ul ol li h1 h2 h3 h4 h5 h6 "
                     "a table tbody thead tfoot tr th td code pre".split())
    hidden = {"head", "script", "style", "template", "iframe", "object", "svg", "math", "noscript"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.stack = []
        self.skip = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.hidden:
            self.skip.append(tag)
        if self.skip:
            return
        if tag == "hr" and (attrs.get("id") == "hx-reply-divider"
                            or attrs.get("class") == "hx-reply-divider"):
            self.parts.append('<hr class="hx-reply-divider">')
        elif tag in ("br", "hr"):
            self.parts.append(f"<{tag}>")
        elif tag == "img":
            src = attrs.get("src") or ""
            if re.fullmatch(r"cid:[A-Za-z0-9._@+%-]{1,512}", src, re.I):
                sizes = "".join(f' {k}="{v}"' for k in ("width", "height")
                                if (v := attrs.get(k)) and re.fullmatch(r"[1-9][0-9]{0,2}", v))
                self.parts.append(f'<img src="{src}"{sizes} alt="">')
        elif tag in self.tags:
            properties = ""
            if tag == "a":
                href = (attrs.get("href") or "").strip()
                if (0 < len(href) <= 4096 and href.isprintable()
                        and re.match(r"^(?:https?://|mailto:)", href, re.I)):
                    try:
                        url = urlsplit(href)
                        if url.scheme == "mailto" or (url.hostname and not url.username):
                            properties = f' href="{escape(href)}"'
                    except ValueError:
                        pass
            elif tag == "blockquote":
                properties = ' style="margin:0 0 0 8px;padding-left:10px;border-left:1px solid #c8c8c8"'
            self.parts.append(f"<{tag}{properties}>")
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
        elif tag in self.tags and self.stack and self.stack[-1] == tag:
            self.parts.append(f"</{self.stack.pop()}>")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(escape(data))


def quoted_html(original):
    clean = _Quote()
    clean.feed(original)
    clean.close()
    return "".join(clean.parts) + "".join(f"</{tag}>" for tag in reversed(clean.stack))


class _Markup(HTMLParser):
    """Compare saved markup without depending on Exchange's HTML serialization."""
    def __init__(self, html):
        super().__init__()
        self.events = []
        self.feed(html.replace('<head>\r\n<meta http-equiv="Content-Type" content="text/html; charset=utf-8"></head>', "", 1))
        self.close()

    def handle_starttag(self, tag, attrs):
        # Exchange reorders attributes and inserts spaces after CSS semicolons.
        properties = [(k, re.sub(r"; *", ";", v) if k == "style" and v else v) for k, v in attrs]
        self.events.append((tag, sorted(properties, key=lambda pair: pair[0])))

    def handle_endtag(self, tag):
        self.events.append(("/", tag))

    def handle_data(self, data):
        self.events.append(("text", data))

    def handle_comment(self, data):
        self.events.append(("comment", data))


def same_markup(expected, actual):
    return expected == actual or (isinstance(actual, str) and _Markup(expected).events == _Markup(actual).events)


def render(body, *, original_html=None, body_format="plain", signature=None):
    """Apply the requested body format only to authored content. Sanitize the quoted history separately."""
    intro, split, history = body.partition(SEPARATOR)
    headers, gap, source = history.partition("\n\n")
    fields = [HEADER.fullmatch(line) for line in headers.splitlines()]
    if split and gap and fields and all(fields) and fields[-1][1] == "Subject":
        heading = "<br>".join(f"<b>{m[1]}:</b> {escape(m[2])}" for m in fields)
        quoted = quoted_html(original_html) if original_html else _lines(source)
        reply = (
            '<div id="mail-editor-reference-message-container">'
            '<hr id="hx-reply-divider" style="width:98%;border:0;border-top:1pt solid rgb(181,196,223)">'
            f'<div style="{STYLE}">{heading}</div><br>'
            '<div id="mail-editor-reference-message-body">'
            f'<div class="ms-outlook-mobile-reference-message skipProofing" style="{STYLE}">{quoted}</div>'
            '</div></div>'
        )
    else:
        intro, reply = body, ""
    footer = signature.html if signature else ""
    if body_format in ("markdown", "html"):
        from . import html_body, markdown_body
        authored = f"<div>{html_body.render(intro)}</div>" if body_format == "html" else markdown_body.render(intro)
        return f'<html><body style="{STYLE}">{authored}{footer}{reply}</body></html>'
    if body_format != "plain":
        raise MailError("Use plain, markdown or html for body_format.", code="invalid_draft")
    return f'<html><body><div style="{STYLE}">{_lines(intro)}</div>{footer}{reply}</body></html>'
