"""Human review for sends, moves to Deleted Items and master category deletion."""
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
alert.messageText = msg.category ? "Delete this Outlook category?" :
    msg.deletion ? "Move selection to Deleted Items?" : "Send one email from Outlook?"
alert.informativeText = msg.deletion ? msg.summary : "From: " + msg.sender + "\\nTo: " + msg.to +
    "\\nNo Cc, Bcc or attachments.\\n\\nSubject: " + msg.subject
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
alert.addButtonWithTitle(msg.category ? "Delete category" : msg.deletion ? "Move to Deleted Items" : "Send once")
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


def approve(*, sender, to, subject, body, context=None):
    # Prevent extra header lines and invisible direction overrides in the review.
    if (not all(s and s.isprintable() for s in (sender, to, subject))
            or len(subject) > 256 or not body.strip()
            or any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cf"} for c in body)):
        raise MailError("Review and send this message manually in Outlook.", code="send_review_required")
    if context is not None and supports_form(context):
        preview = (f"Review one outgoing email\n\nFrom: {sender}\nTo: {to}\n"
                   f"Cc: none\nBcc: none\nAttachments: none\nSubject: {subject}\n\n"
                   f"Message body\n{body}")
        return anyio.from_thread.run(_elicit, context, preview, "send", f"Send once to {to}?")
    return _mac_dialog(dict(sender=sender, to=to, subject=subject, body=body))


def approve_deletion(review, *, account, context=None):
    """One explicit decision for the exact selection. Never put mail bodies in the prompt."""
    def label(value):
        return json.dumps("".join(c if c.isprintable() else " " for c in (value or "")), ensure_ascii=False)

    if review.get("action") == "delete_category":
        summary = f"Outlook account {account}. {review['warning']}"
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
    summary = (f"Outlook account {account} · {review['affected_folders']} folders · "
               f"{count if count is not None else 'unknown number of'} messages.")
    if review["affected_folders"]:
        summary += " All contents of selected folders will move with them."
    body = "\n".join(lines)
    if context is not None and supports_form(context):
        return anyio.from_thread.run(_elicit, context, f"Move to Deleted Items?\n{summary}\n\n{body}",
                                     "delete", "Move this selection to Deleted Items once?")
    return _mac_dialog(dict(deletion=True, summary=summary, body=body))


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
