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


class Ready(Exception):
    """Unwind provider and profile scopes before waiting for a person."""


def check(client, local, raw, draft, sender, details):
    transaction = _active.get()
    if transaction is None:
        raise MailError("Open Exchange Mail for send approval.", code="send_review_required")
    snapshot = (profiles.active, client.cache.account, local, sender, raw, draft)
    if transaction:
        if transaction[0].snapshot != snapshot:
            raise MailError("Message changed during review. Nothing sent.", code="send_conflict")
        return True
    if not draft.get("draft_revision") or not draft.get("body", "").strip():
        raise MailError("Review this draft in Outlook.", code="send_review_required")
    payload = dict(account=profiles.active, local_id=local, sender=sender, identity=client.cache.account,
                   intro=draft["body"].partition(compose.SEPARATOR)[0], quote=compose.SEPARATOR in draft["body"],
                   subject=draft["subject"], body=draft["body"], details=details,
                   revision=draft["draft_revision"], to=draft.get("to", []),
                   cc=draft.get("cc", []), bcc=draft.get("bcc", []),
                   **preview(raw["html"], inline_images(raw, client._download)))
    transaction.append(Review(snapshot, payload))
    raise Ready()


def _phase(transaction, call):
    token = _active.set(transaction)
    try:
        return call()
    finally:
        _active.reset(token)


async def dispatch(call, limiter, queue, host):
    transaction = []
    try:
        await anyio.to_thread.run_sync(_phase, transaction, call, limiter=limiter)
    except Ready:
        pass
    if not transaction or not await queue.ask(transaction[0].payload, host):
        raise MailError("Review declined, expired or closed. The draft was retained.", code="send_cancelled")
    # Reopen the selected mailbox. Permissions, revision, recipients, files,
    # parent and the ordinary fresh pre-submit readback are all checked again.
    await anyio.lowlevel.checkpoint()
    return await anyio.to_thread.run_sync(_phase, transaction, call, limiter=limiter)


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
                if len(line) > 256:
                    break
                answer = json.loads(line)
                record = self.pending.get(answer.get("id"))
                if record:
                    future, deadline = record
                    if not future.done():
                        future.set_result(answer.get("decision") == "send" and time.monotonic() < deadline)
        finally:
            self.writer = None
            for future, _ in self.pending.values():
                if not future.done():
                    future.set_result(False)

    def settings(self, page, account):
        if self.writer is None or self.writer.is_closing():
            raise MailError("Open Exchange Mail to review settings.", code="desktop_required")
        self.writer.write(service.packet(dict(event="settings", page=page, account=account)))

    async def ask(self, payload, host):
        writer = self.writer
        if writer is None or writer.is_closing() or len(self.pending) >= 10:
            raise MailError("Open Exchange Mail and check Approvals. Nothing sent.", code="send_review_required")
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
            return False
        finally:
            self.pending.pop(key, None)
            if self.writer is writer and not writer.is_closing():
                writer.write(service.packet(dict(event="closed", id=key)))
