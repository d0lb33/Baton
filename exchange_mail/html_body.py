"""Build a fresh HTML email fragment from supported elements and inline CSS.

Only authored content goes through this parser. Quoted messages, automatic
signatures and incoming mail have different trust and rendering requirements.
"""
from html import escape
from html.parser import HTMLParser
import re

from . import MailError, markdown_body

_VOID = {"br", "hr", "img"}
_TAGS = _VOID | set("""
    a b strong i em u s strike del ins sub sup small big mark code pre kbd span font
    div p center h1 h2 h3 h4 h5 h6 blockquote address ul ol li dl dt dd
    table caption thead tbody tfoot tr th td
""".split())
_TABLE = {"table", "thead", "tbody", "tfoot", "tr", "th", "td"}
_STYLES = set("""
    color background-color background font-family font-size font-style font-weight
    text-align text-decoration text-decoration-color line-height letter-spacing
    word-spacing white-space word-break overflow-wrap vertical-align
    width min-width max-width height min-height max-height border-radius
    border-collapse border-spacing table-layout list-style-type display
""".split())
for _side in ("", "-left", "-right", "-top", "-bottom"):
    _STYLES.update(("margin" + _side, "padding" + _side))
    _STYLES.update("border" + _side + suffix for suffix in ("", "-width", "-color", "-style"))

_COLOR = re.compile(r"#[a-f0-9]{3}(?:[a-f0-9]{3})?|[a-z]{3,24}|(?:rgb|hsl)\([\d., %]+\)", re.I)
_SIZE = re.compile(r"(?:0|(?:\d{1,4}(?:\.\d{1,3})?|\.\d{1,3})(?:px|pt|em|rem|%|in|cm|mm))", re.I)
_BOX = {"td", "th", "table", "img", "hr"}


def _invalid(message):
    raise MailError(message, code="invalid_draft")


def _style(value):
    declarations = []
    for part in value.split(";"):
        if not part.strip():
            continue
        name, _, token = part.partition(":")
        name, token = name.strip().lower(), token.strip()
        if name not in _STYLES:
            label = name if re.fullmatch("[a-z-]{1,40}", name) else "property"
            _invalid(f"Unsupported CSS {label}. Use inline email styles such as color and background-color.")
        # No escapes, comments, URLs, custom properties, expressions or CSS directives.
        valid = len(token) <= 256 and bool(token)
        if name in ("color", "background", "background-color", "text-decoration-color"):
            valid = valid and _COLOR.fullmatch(token)
        elif name == "font-family":
            valid = valid and re.fullmatch(r"""[a-zA-Z0-9 ,'"-]+""", token)
        elif name == "display":
            valid = token in ("inline", "block", "inline-block", "table", "table-cell")
        elif name == "font-size":
            valid = (_SIZE.fullmatch(token) and float(re.match(r"[\d.]+", token)[0]) > 0
                     or token in ("small", "medium", "large", "larger", "smaller", "x-large", "xx-large"))
        else:
            valid = valid and re.fullmatch(r"[a-zA-Z0-9.#% ]+(?:-[a-zA-Z]+)*", token)
        if not valid:
            _invalid(f"Unsupported CSS value for {name}. Use simple inline values, hex colors and positive sizes.")
        declarations.append(f"{name}:{token}")
    return ";".join(declarations)


def _attribute(tag, name, value):
    if not isinstance(value, str) or len(value) > 4096:
        _invalid("Provide a value for every HTML attribute, up to 4096 characters.")
    if name == "style":
        return escape(_style(value))
    if tag == "a" and name == "href":
        if re.fullmatch(r"tel:\+?[0-9 ()-]{3,40}", value):
            return value
        return markdown_body.link(value)
    if tag == "img" and name == "src":
        if not value.lower().startswith("https://"):
            _invalid("Use an absolute HTTPS URL for a body image. For local images use an attachment.")
        return markdown_body.link(value)
    if name == "title" or (tag == "img" and name == "alt"):
        if value.isprintable() and len(value) <= 512:
            return escape(value)
    elif name == "dir" and value in ("ltr", "rtl", "auto"):
        return value
    elif name == "lang" and re.fullmatch("[A-Za-z-]{2,24}", value):
        return value
    elif name == "align" and value in ("left", "right", "center", "justify"):
        return value
    elif name == "valign" and tag in _TABLE and value in ("top", "middle", "bottom", "baseline"):
        return value
    elif (name == "bgcolor" and tag in _TABLE or name == "color" and tag in ("font", "hr")) and _COLOR.fullmatch(value):
        return value
    elif tag == "font" and name == "face" and re.fullmatch("[A-Za-z0-9 ,.-]{1,128}", value):
        return value
    elif tag == "font" and name == "size" and re.fullmatch("[1-7]", value):
        return value
    elif name in ("width", "height") and tag in _BOX and re.fullmatch(r"[1-9]\d{0,3}%?", value):
        return value
    elif tag == "table" and name == "role" and value in ("presentation", "table"):
        return value
    elif tag == "table" and name in ("cellpadding", "cellspacing", "border") and re.fullmatch(r"\d{1,3}", value):
        return value
    elif tag in ("td", "th") and name in ("colspan", "rowspan") and re.fullmatch(r"[1-9]\d?", value):
        return value
    elif tag == "th" and name == "scope" and value in ("row", "col"):
        return value
    elif tag == "ol" and name == "start" and re.fullmatch(r"\d{1,6}", value):
        return value
    label = name if re.fullmatch("[a-z-]{1,40}", name) else "attribute"
    _invalid(f"Unsupported {label} on <{tag}>. Use inline styles and supported email attributes.")


class _Fragment(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.stack = []
        self.tables = []

    def handle_starttag(self, tag, attrs):
        if tag not in _TAGS or len(self.stack) >= 48:
            _invalid("Use an HTML body fragment with standard text, table, list, link and image tags.")
        if len(attrs) > 32 or len(dict(attrs)) != len(attrs):
            _invalid("Remove duplicate or excessive HTML attributes.")
        # Keep adjacent cells distinct in plain-text send review. Tables with
        # thead already use the normal data-table tab separators in hx._Text.
        if tag == "table":
            self.tables.append(False)
        elif tag == "thead" and self.tables:
            self.tables[-1] = True
        elif (tag in ("td", "th") and self.tables and not self.tables[-1]
              and self.parts and self.parts[-1] in ("</td>", "</th>")):
            self.parts.append(" ")
        props = dict(attrs)
        if tag == "a" and ("a" in self.stack or not props.get("href")):
            _invalid("Give each link one absolute href and avoid nested links.")
        if tag == "img" and (not props.get("src") or not (props.get("alt") or "").strip()):
            _invalid("Supply an HTTPS src and descriptive alt text for each image.")
        attributes = "".join(f' {key}="{_attribute(tag, key, value)}"' for key, value in attrs)
        self.parts.append(f"<{tag}{attributes}>")
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag not in _VOID:
            _invalid("Close paired HTML tags explicitly.")
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if not self.stack or tag != self.stack.pop():
            _invalid("Check the order of HTML closing tags.")
        if tag == "table":
            self.tables.pop()
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if "pre" not in self.stack:
            if "\n" in data and not data.strip():
                return
            data = re.sub(r"[ \t\r\n]+", " ", data)
        self.parts.append(escape(data))

    def handle_decl(self, data):
        _invalid("Use just the email body fragment without comments, declarations or processing instructions.")

    handle_comment = handle_pi = unknown_decl = handle_decl


def render(source):
    if any(ord(c) < 32 and c not in "\r\n\t" for c in source):
        _invalid("Remove control characters from the HTML body.")
    parser = _Fragment()
    try:
        parser.feed(source.strip())
        parser.close()
    except (AssertionError, ValueError, OverflowError):
        _invalid("Malformed email HTML. Check tags and character references.")
    if parser.stack:
        _invalid(f"Close the <{parser.stack[-1]}> tag in the HTML body.")
    return "".join(parser.parts)
