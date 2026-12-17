"""Human review for sends, deletions and persistent agent writing preferences."""
from html.parser import HTMLParser
import json
import subprocess
import sys
import unicodedata

import anyio

from . import MailError


# Fixed program. Pass message data only on stdin, never in code or process arguments.
# The default button is Cancel. The subprocess timeout also closes a stalled dialog.
_DIALOG = """
ObjC.import('AppKit')
const input = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
const msg = JSON.parse(ObjC.unwrap($.NSString.alloc.initWithDataEncoding(input, $.NSUTF8StringEncoding)))
const app = $.NSApplication.sharedApplication
app.setActivationPolicy($.NSApplicationActivationPolicyAccessory)
const alert = $.NSAlert.alloc.init
alert.messageText = msg.styleAction ? msg.styleAction + " writing style?" : msg.category ? "Delete this Outlook category?" :
    msg.deletion ? "Move selection to Deleted Items?" : "Send one email from Baton?"
alert.informativeText = msg.summary || ("From: " + msg.sender + "\\nTo: " + msg.to +
    (msg.inline_logo ? "\\nNo Cc or Bcc. One embedded signature PNG." : "\\nNo Cc, Bcc or attachments.") +
    "\\n\\nSubject: " + msg.subject)
const view = $.NSScrollView.alloc.initWithFrame($.NSMakeRect(0, 0, 510, 240))
view.hasVerticalScroller = true
view.borderType = $.NSBezelBorder
const body = $.NSTextView.alloc.initWithFrame($.NSMakeRect(0, 0, 480, 240))
body.editable = false
body.richText = false
body.font = $.NSFont.systemFontOfSize(14)
body.string = msg.body
body.verticallyResizable = true
body.textContainer.widthTracksTextView = true
view.documentView = body
alert.accessoryView = view
alert.addButtonWithTitle("Cancel")
alert.addButtonWithTitle(msg.styleAction || (msg.category ? "Delete category" : msg.deletion ? "Move to Deleted Items" : "Send once"))
app.activateIgnoringOtherApps(true)
Number(alert.runModal) === Number($.NSAlertSecondButtonReturn) ? "approved" : "cancelled"
"""


def check_cancelled():
    """Check the parent MCP request again after blocking confirmation and readback."""
    anyio.from_thread.check_cancelled()


def supports_form(context):
    params = context.session.client_params
    caps = params.capabilities.elicitation if params else None
    # An empty capability means legacy form support. URL-only is insufficient.
    return caps is not None and (caps.form is not None or caps.url is None)


async def _elicit(context, message, field, title):
    schema = {"type": "object", "properties": {
        field: {"type": "boolean", "title": title, "default": False}
    }, "required": [field]}
    try:
        with anyio.fail_after(120):
            response = await context.session.elicit_form(
                message=message, requestedSchema=schema, related_request_id=context.request_id)
    except TimeoutError:
        return False
    except Exception:
        raise MailError("Confirmation failed. No action taken.", code="confirmation_unavailable") from None
    return (response.action == "accept" and isinstance(response.content, dict)
            and response.content.keys() == {field} and response.content[field] is True)


class _Destinations(HTMLParser):
    """Extract actual link and image targets for review without loading anything."""

    def __init__(self):
        super().__init__()
        self.targets = {}

    def handle_starttag(self, tag, attrs):
        if tag in {"iframe", "object", "embed", "script", "form", "base", "svg"}:
            raise MailError("Review active content in Outlook.", code="send_review_required")
        for name, value in attrs:
            if name.startswith("on") or name in {"srcset", "background", "srcdoc"}:
                raise MailError("Review active content in Outlook.", code="send_review_required")
            if name not in ("src", "href") or not value:
                continue
            image = tag == "img" and name == "src"
            allowed = ("https://", "http://", "cid:") if image else ("https://", "http://", "mailto:", "tel:", "#")
            if (not (image or (tag == "a" and name == "href")) or not value.isprintable()
                    or not value.lower().startswith(allowed)):
                raise MailError("Review unsupported links in Outlook.", code="send_review_required")
            self.targets[("Image" if image else "Link", value)] = None


def saved_details(raw, draft):
    """Build the same complete, plain-text review for the host and the Mac."""
    lines = [f"{label}: {', '.join(draft.get(role, [])) or 'none'}"
             for label, role in (("Cc", "cc"), ("Bcc", "bcc"), ("Reply-To", "reply_to"))]
    files = draft.get("attachments", [])
    lines.append(f"Attachments: {len(files)}")
    for file in files:
        kind = "Inline" if file["inline"] else "File"
        name = file["name"]
        if not name.isprintable():
            raise MailError("Review the attachment names in Outlook.", code="send_review_required")
        lines.append(f"  {kind}: {name} ({file['reported_size']} reported bytes)")
    markup = _Destinations()
    markup.feed(raw["html"])
    markup.close()
    embedded = {f.get("content_id") for f in raw.get("files", []) if f.get("inline") == 1}
    for kind, target in markup.targets:
        note = ""
        if target.lower().startswith("cid:") and target[4:] not in embedded:
            note = " (no matching inline file, image may not display)"
        lines.append(f"{kind}: {target}{note}")
    return "\n".join(lines)


def validate(sender, to, subject, body):
    body = body.replace("\r\n", "\n")
    # Prevent extra header lines and invisible direction overrides in the review.
    if (not all(s and s.isprintable() for s in (sender, to, subject))
            or len(subject) > 256 or not body.strip()
            or any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cf"} for c in body)):
        raise MailError("Review and send this message manually in Outlook.", code="send_review_required")
    return body


def approve(*, sender, to, subject, body, context=None, inline_logo=False, details=None):
    body = validate(sender, to, subject, body)
    if details is not None:
        review = (f"From: {sender}\nTo: {to}\n{details}\nSubject: {subject}\n\nMessage body\n{body}")
        if context is not None and supports_form(context):
            return anyio.from_thread.run(_elicit, context, "Review one outgoing email\n\n" + review,
                                         "send", "Send once to all listed recipients?")
        return _mac_dialog(dict(summary="Check all recipients and files before sending.", body=review))
    if context is not None and supports_form(context):
        attachments = "one embedded signature PNG" if inline_logo else "none"
        preview = (f"Review one outgoing email\n\nFrom: {sender}\nTo: {to}\n"
                   f"Cc: none\nBcc: none\nAttachments: {attachments}\nSubject: {subject}\n\n"
                   f"Message body\n{body}")
        return anyio.from_thread.run(_elicit, context, preview, "send", f"Send once to {to}?")
    message = dict(sender=sender, to=to, subject=subject, body=body)
    if inline_logo:
        message["inline_logo"] = True
    return _mac_dialog(message)


def approve_deletion(review, *, account, context=None, provider="Outlook"):
    """One explicit decision for the exact selection. Never put mail bodies in the prompt."""
    def label(value):
        return json.dumps("".join(c if c.isprintable() else " " for c in (value or "")), ensure_ascii=False)

    if review.get("action") == "delete_category":
        summary = f"{provider} account {account}. {review['warning']}"
        color = review["color"] or f"code {review['color_code']}"
        body = f"Category {label(review['name'])} ({color})"
        if context is not None and supports_form(context):
            return anyio.from_thread.run(_elicit, context, f"Delete this Outlook category?\n{summary}\n\n{body}",
                                         "delete", "Delete this category once?")
        return _mac_dialog(dict(category=True, deletion=True, summary=summary, body=body))

    lines = []
    for row in review["results"]:
        if row["outcome"] != "would_move":
            continue
        path = label(row["previous_path"])
        if "local_id" in row:
            lines.append(f"#{row['local_id']} in {path} · {label(row['sender'])} · {label(row['subject'])}")
        else:
            total = row["total_count"] if row["total_count"] is not None else "unknown"
            lines.append(f"{path} · {row['subfolders']} subfolders · {total} messages")
    count = review["affected_messages"]
    summary = (f"{provider} account {account} · {review['affected_folders']} folders · "
               f"{count if count is not None else 'unknown number of'} messages.")
    if review["affected_folders"]:
        summary += " All contents of selected folders will move with them."
    body = "\n".join(lines)
    if context is not None and supports_form(context):
        return anyio.from_thread.run(_elicit, context, f"Move to Deleted Items?\n{summary}\n\n{body}",
                                     "delete", "Move this selection to Deleted Items once?")
    return _mac_dialog(dict(deletion=True, summary=summary, body=body))


def approve_samples(account, review, *, context=None):
    title = f"Share redacted Sent excerpts from {account} with your AI agent?"
    if context is not None and supports_form(context):
        return anyio.from_thread.run(_elicit, context, f"{title}\n\n{review}",
                                     "share_samples", "Share this sample once?")
    return _mac_dialog(dict(styleAction="Analyze", summary=title, body=review))


def approve_style(account, changes, *, context=None):
    """Only show proposed fields. Never send a previously private guide back to a host."""
    action = "Save" if changes else "Clear"
    summary = f"Baton account {account}. "
    if changes:
        summary += ("This affects future drafts. Agents with draft access can read the enabled guide. "
                    "Omitted fields stay unchanged. New guides start enabled unless disabled here.")
        body = "\n\n".join(f"{k}\n{v}" for k, v in changes.items())
    else:
        summary += "Remove the saved guide and summary for this account?"
        body = "Existing drafts, signatures and mail permissions stay unchanged."
    if context is not None and supports_form(context):
        return anyio.from_thread.run(_elicit, context, f"{summary}\n\n{body}",
                                     "change_style", f"{action} writing style for {account}?")
    return _mac_dialog(dict(styleAction=action, summary=summary, body=body))


def _mac_dialog(payload):
    if sys.platform != "darwin":
        raise MailError("This host needs MCP form support or a Mac for confirmation.",
                        code="confirmation_unavailable")
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _DIALOG],
            input=json.dumps(payload),
            text=True, capture_output=True, timeout=120, check=True)
    except subprocess.TimeoutExpired:
        return False
    except (OSError, subprocess.CalledProcessError):
        raise MailError("Could not display the local confirmation. No action taken.",
                        code="confirmation_unavailable") from None
    return result.stdout.strip() == "approved"
