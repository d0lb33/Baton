"""In-memory, one-use approval handoff to the local menu bar process."""
import asyncio
import base64
from contextvars import ContextVar
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

import anyio

from . import MailError, compose, html_body, profiles, service
from .installation import desktop_bin

_active = ContextVar("desktop_review", default=None)
TIMEOUT = 115
MAX_BYTES = 8 * 1024 * 1024


def enabled():
    return _active.get() is not None


def _remote_image(source):
    """Only ordinary HTTPS image URLs. Never fetch a sender's URL in the helper."""
    if len(source) > 4096 or not source.isascii() or not source.isprintable() or "\\" in source:
        return False
    try:
        url = urlsplit(source)
        host = url.hostname or ""
        return (url.scheme == "https" and url.username is None and url.port in (None, 443)
                and not host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
                and bool(re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}", host)))
    except ValueError:
        return False


class Preview(HTMLParser):
    """Rebuild a passive fragment. Remote images are only offered to the mail reader."""
    def __init__(self, images, offer_images=False):
        super().__init__()
        self.images = images
        self.result = []
        self.hidden = []
        self.blocked = 0
        self.offer_images = offer_images
        self.remote = {}
        self.remaining = 4 * 1024 * 1024

    def handle_starttag(self, tag, attrs):
        if tag in ("head", "script", "style", "template", "iframe", "object", "svg", "math"):
            self.hidden.append(tag)
        if self.hidden or tag not in html_body._TAGS | {"body"}:
            return
        props = dict(attrs)
        output = []
        if tag == "a" and not props.get("style"):
            props["style"] = "color:#075dac;text-decoration:underline"
        if tag == "img":
            source = props.get("src") or ""
            image = self.images.get(source[4:]) if source.lower().startswith("cid:") else None
            if self.offer_images and len(self.remote) < 40 and _remote_image(source):
                self.remote[len(self.result)] = escape(source, quote=True)
            elif not image or len(image) > self.remaining:
                self.blocked += 1
                self.result.append('<span>[Image blocked · ' + escape(props.get("alt") or "no label") + ']</span>')
                return
            else:
                self.remaining -= len(image)
                output.append(' src="' + image + '"')
        for key, value in props.items():
            if not value or key in ("href", "src"):
                continue
            if key == "style":
                styles = []
                for part in value.split(";"):
                    try:
                        styles.append(html_body._style(part))
                    except MailError:
                        continue
                value = ";".join(styles)
            try:
                safe = html_body._attribute(tag, key, value)
            except MailError:
                continue
            output.append(f' {key}="{safe}"')
        tag = {"body": "div", "a": "span"}.get(tag, tag)
        self.result.append(f"<{tag}{''.join(output)}>")

    def handle_endtag(self, tag):
        if self.hidden:
            if self.hidden[-1] == tag:
                self.hidden.pop()
        elif tag in html_body._TAGS | {"body"} and tag not in html_body._VOID:
            tag = {"body": "div", "a": "span"}.get(tag, tag)
            self.result.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.hidden:
            self.result.append(escape(data))


def data_uri(data):
    for magic, kind in ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif")):
        if data.startswith(magic):
            return f"data:image/{kind};base64," + base64.b64encode(data).decode()
    return None


def preview(html, images=None, *, offer_images=False):
    parser = Preview(images or {}, offer_images)
    parser.feed(html)
    parser.close()
    result = dict(html="".join('<span>[Remote image]</span>' if i in parser.remote else part
                               for i, part in enumerate(parser.result)),
                  blocked=parser.blocked + len(parser.remote))
    if parser.remote:
        # Use parser-owned positions, never replacement markers supplied by mail.
        for index, url in parser.remote.items():
            parser.result[index] = parser.result[index].replace("<img", f'<img src="{url}"', 1)
        result.update(image_html="".join(parser.result), remote_count=len(parser.remote))
    return result


def inline_images(raw, download):
    images = {}
    budget = 3 * 1024 * 1024
    for file in raw.get("files", []):
        cid, size = file.get("content_id"), file.get("size")
        if (not cid or not isinstance(size, int) or file.get("inline") != 1
                or not 0 < size <= budget or len(images) >= 12 or cid in images):
            continue
        budget -= size
        try:
            data = download(file["key"])
        except MailError as exc:
            if exc.code not in ("attachment_unavailable", "attachment_not_found", "attachment_not_cached",
                                "incomplete_transfer", "unsupported_hx_operation"):
                raise
            continue
        if len(data) <= size:
            images[cid] = data_uri(data)
    return images


@dataclass(repr=False)
class Review:
    snapshot: tuple
    payload: dict
    answer: dict = None


class Ready(Exception):
    """Unwind provider and profile scopes before waiting for a person."""


# Each kind names the only decision that approves it and what a decline reports.
KINDS = {
    "send": ("send", "Review declined, expired or closed in Baton. The draft was retained.", "send_cancelled"),
    "delete": ("approve", "Declined, expired or closed in Baton. Nothing moved.", "delete_cancelled"),
    "style": ("approve", "Writing style unchanged. Declined, expired or closed in Baton.", "confirmation_declined"),
    "samples": ("approve", "No samples shared. Declined, expired or closed in Baton.", "confirmation_declined"),
}
MAX_REVISIONS = 12
MAX_ANSWER = 2 * 1024 * 1024


def _gate(snapshot, build, *, conflict, code, missing="Open Baton to review this request.",
          missing_code="desktop_required"):
    """Phase one records what Baton must show, then unwinds. Phase two continues only if a fresh
    run reaches the identical snapshot, and returns the person's answer."""
    transaction = _active.get()
    if transaction is None:
        raise MailError(missing, code=missing_code)
    if transaction:
        if transaction[0].snapshot != snapshot:
            raise MailError(conflict, code=code)
        return transaction[0].answer
    transaction.append(Review(snapshot, build()))
    raise Ready()


def check(client, local, raw, draft, sender, details):
    if not draft.get("draft_revision") or not draft.get("body", "").strip():
        raise MailError("Review this draft in Outlook.", code="send_review_required")

    def build():
        return dict(kind="send", account=profiles.active, local_id=local, sender=sender,
                    identity=client.cache.account, intro=draft["body"].partition(compose.SEPARATOR)[0],
                    quote=compose.SEPARATOR in draft["body"], subject=draft["subject"], body=draft["body"],
                    details=details, revision=draft["draft_revision"], to=draft.get("to", []),
                    cc=draft.get("cc", []), bcc=draft.get("bcc", []),
                    **preview(raw["html"], inline_images(raw, client._download)))

    _gate((profiles.active, client.cache.account, local, sender, raw, draft), build,
          conflict="Message changed during review. Nothing sent.", code="send_conflict",
          missing="Open Baton for send approval.", missing_code="send_review_required")
    return True


def _label(value):
    return "".join(c if c.isprintable() else " " for c in (value or ""))[:300]


def approve_deletion(review, *, account, provider="Outlook", identity=None):
    """Show the exact selection, never message bodies. A changed fresh preview stops the move."""
    def build():
        if review.get("action") == "delete_category":
            color = review.get("color") or f"code {review.get('color_code')}"
            return dict(kind="delete", action="delete_category", account=account, provider=provider,
                        title="Delete this category?", summary=_label(review.get("warning")),
                        items=[dict(title=_label(review.get("name")), detail=_label(color), icon="tag")])
        items = []
        for row in review["results"]:
            if row["outcome"] != "would_move":
                continue
            if "local_id" in row:
                items.append(dict(title=_label(row.get("subject")) or "(No subject)", icon="envelope",
                                  detail=f"{_label(row.get('sender'))} · {_label(row.get('previous_path'))}"))
            else:
                total = row["total_count"] if row["total_count"] is not None else "unknown"
                items.append(dict(title=_label(row.get("previous_path")), icon="folder",
                                  detail=f"{row['subfolders']} subfolders · {total} messages"))
        count, folders = review["affected_messages"], review["affected_folders"]
        trash = "Deleted Items" if provider == "Outlook" else "Trash"
        parts = [f"{folders} folder{'s' if folders != 1 else ''}"] if folders else []
        parts.append(f"{count} message{'s' if count != 1 else ''}" if count is not None
                     else "an unknown number of messages")
        summary = f"{' and '.join(parts)} will move to {trash}. Nothing is permanently deleted."
        if folders:
            summary += " Everything inside the selected folders moves with them."
        return dict(kind="delete", action=review.get("action", "delete"), account=account, provider=provider,
                    title=f"Move to {trash}?", summary=summary, items=items[:200], more=max(0, len(items) - 200))

    _gate((profiles.active, account, identity, provider, json.dumps(review, sort_keys=True, default=str)), build,
          conflict="Selection changed during review. Nothing moved.", code="delete_conflict")
    return True


def approve_samples(account, review, *, identity=None):
    _gate((profiles.active, account, identity, review),
          lambda: dict(kind="samples", account=account, title="Share redacted Sent excerpts?", summary=review),
          conflict="The sample changed during review. Nothing shared.", code="confirmation_declined")
    return True


def approve_style(account, previous, proposed, changes, *, identity=None):
    """Return the fields the person approved, possibly edited in Baton. The caller validates them."""
    answer = _gate(
        (profiles.active, account, identity, json.dumps(previous, sort_keys=True), json.dumps(proposed, sort_keys=True)),
        lambda: dict(kind="style", account=account, action="save" if proposed else "clear",
                     proposed=proposed or {}, changed=sorted(changes), replaces=bool(previous)),
        conflict="Writing style changed during review. Nothing saved.", code="style_changed")
    edited = answer.get("edited") if proposed else None
    if edited is None:
        return proposed
    if not isinstance(edited, dict) or set(edited) != set(proposed):
        raise MailError("Baton returned incomplete writing style fields. Nothing saved.", code="invalid_style")
    return edited


def _phase(transaction, call):
    token = _active.set(transaction)
    try:
        return call()
    finally:
        _active.reset(token)


async def dispatch(call, limiter, queue, host, revise=None, reviewed=None):
    """Run a call. When it needs a person, unwind, ask Baton, then rerun it against fresh state.

    A send may come back revised: `revise` saves the person's edit as the same draft and returns
    the call for the new revision, which is reviewed again before anything is sent."""
    for edits in range(MAX_REVISIONS + 1):
        transaction = []
        try:
            return await anyio.to_thread.run_sync(_phase, transaction, call, limiter=limiter)
        except Ready:
            pass
        review = transaction[0]
        kind = review.payload["kind"]
        approve, declined, code = KINDS[kind]
        if reviewed is not None:
            reviewed.append(review.payload)
        answer = await queue.request(dict(review.payload, edits=edits), host)
        decision = answer.get("decision") if answer else None
        if decision == "revise" and kind == "send" and revise is not None:
            if edits == MAX_REVISIONS:
                raise MailError("Too many edits in one review. The last edit was not saved. Nothing sent.",
                                code="send_cancelled")
            call = await revise(review.payload, answer)
            continue
        if decision != approve:
            raise MailError(declined, code=code)
        review.answer = answer
        # Reopen the selected mailbox. Permissions, revision, recipients, files,
        # parent and the ordinary fresh pre-submit readback are all checked again.
        await anyio.lowlevel.checkpoint()
        return await anyio.to_thread.run_sync(_phase, transaction, call, limiter=limiter)
    raise AssertionError("unreachable: the last pass refuses further edits")


def _verify_app(sock):
    # Restrict the review channel to the actual native executable beside this
    # runtime. The worker already checks the local user's UID before dispatch.
    if sys.platform != "darwin" or not desktop_bin():
        raise PermissionError
    import ctypes
    pid = sock.getsockopt(0, getattr(socket, "LOCAL_PEERPID", 2))
    buffer = ctypes.create_string_buffer(4096)
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    if pid <= 0 or lib.proc_pidpath(pid, buffer, len(buffer)) <= 0:
        raise PermissionError
    expected = desktop_bin().parents[1] / "MacOS" / "ExchangeMail"
    if Path(os.fsdecode(buffer.value)).resolve() != expected.resolve(strict=True):
        raise PermissionError


def host_name(value):
    return re.sub(r"[^a-zA-Z0-9 ._-]", "", value or "")[:48] or "MCP client"


class Queue:
    def __init__(self):
        self.writer = None
        self.pending = {}

    async def listen(self, reader, writer):
        _verify_app(writer.get_extra_info("socket"))
        if self.writer is not None:
            return
        self.writer = writer
        try:
            writer.write(service.packet(dict(event="ready")))
            await writer.drain()
            while line := await reader.readline():
                if len(line) > MAX_ANSWER:
                    break
                answer = json.loads(line)
                if not isinstance(answer, dict) or not isinstance(answer.get("decision"), str):
                    break
                record = self.pending.get(answer.get("id"))
                if record:
                    future, deadline = record
                    if not future.done():
                        future.set_result(answer if time.monotonic() < deadline else None)
        finally:
            self.writer = None
            for future, _ in self.pending.values():
                if not future.done():
                    future.set_result(None)

    def settings(self, page, account):
        if self.writer is None or self.writer.is_closing():
            raise MailError("Open Baton to review settings.", code="desktop_required")
        self.writer.write(service.packet(dict(event="settings", page=page, account=account)))

    async def ask(self, payload, host):
        answer = await self.request(payload, host)
        return bool(answer) and answer.get("decision") == "send"

    async def request(self, payload, host):
        """Return the person's answer, or None when declined by timeout or disconnect."""
        writer = self.writer
        if writer is None or writer.is_closing() or len(self.pending) >= 10:
            raise MailError("Open Baton and check Approvals. Nothing changed.", code="send_review_required")
        key = uuid4().hex
        future = asyncio.get_running_loop().create_future()
        deadline = time.monotonic() + TIMEOUT
        packet = service.packet(dict(**payload, event="review", id=key, expires=time.time()+TIMEOUT,
                                     host=host_name(host)))
        if len(packet) > MAX_BYTES:
            raise MailError("Draft is too large to preview. Review in Outlook.", code="send_review_required")
        self.pending[key] = future, deadline
        try:
            writer.write(packet)
            await asyncio.wait_for(writer.drain(), 3)
            return await asyncio.wait_for(future, max(0, deadline-time.monotonic()))
        except (OSError, asyncio.TimeoutError):
            return None
        finally:
            self.pending.pop(key, None)
            if self.writer is writer and not writer.is_closing():
                writer.write(service.packet(dict(event="closed", id=key)))
