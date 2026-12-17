"""One serialized mailbox executor and an isolated SDK session per local relay."""
import asyncio
import json
import logging
import os
import stat
from types import SimpleNamespace
import uuid

from functools import partial

import anyio
from mcp.server.stdio import stdio_server

from . import MailError, desktop_review, __version__, mcp_server, read_pool, service, updates
from .installation import LauncherWatch
from .mcp_relay import LIMIT


class Connection:
    """Newline transport for the SDK. Track outstanding requests through response flush."""

    def __init__(self, worker, reader, writer):
        self.worker = worker
        self.reader = reader
        self.writer = writer
        self.host = ""
        self.pending = set()
        self.flushing = None

    async def __aiter__(self):
        async for line in self.reader:
            msg = json.loads(line)
            if msg.get("method") == "initialize":
                host = msg.get("params", {}).get("clientInfo", {}).get("name")
                if isinstance(host, str):
                    self.host = desktop_review.host_name(host)
            if "method" in msg and "id" in msg:
                # Some clients issue a lazy tools/list to validate the result of
                # the call just completed. Continue to serve that metadata.
                if self.worker.action and msg["method"] not in ("tools/list", "ping"):
                    self.writer.write(service.packet(dict(jsonrpc="2.0", id=msg["id"], error=dict(
                        code=-32002, message="Outlook service draining. Request not executed."))))
                    await self.writer.drain()
                    continue
                self.pending.add(msg["id"])
            elif msg.get("method") == "notifications/cancelled":
                self.pending.discard(msg.get("params", {}).get("requestId"))
            # During drain, accept responses to outstanding confirmations.
            yield line.decode("utf-8")

    async def write(self, line):
        msg = json.loads(line)
        self.flushing = msg.get("id") if "method" not in msg else None
        self.writer.write(line.encode())

    async def flush(self):
        await self.writer.drain()
        self.pending.discard(self.flushing)


class Worker:
    def __init__(self, on_demand):
        self.on_demand = on_demand
        self.instance = uuid.uuid4().hex
        self.action = None
        self.clients = set()
        self.reviews = desktop_review.Queue()
        self.limiter = anyio.CapacityLimiter(1)
        self.releases = SimpleNamespace(update={"status": "checking"})
        self.check = None

    def status(self):
        return dict(running=True, review_app=self.reviews.writer is not None, pid=os.getpid(), version=__version__, instance=self.instance,
                    hosts=[c.host for c in self.clients if c.host][:32],
                    clients=len(self.clients), pending=sum(len(c.pending) for c in self.clients),
                    state={"stop": "stopping", "restart": "restarting"}.get(self.action, "ready"))

    async def handle(self, reader, writer):
        conn = Connection(self, reader, writer)
        try:
            service.check_peer(writer.get_extra_info("socket"))
            hello = await asyncio.wait_for(reader.readline(), 5)
            if len(hello) > 16384:
                return
            data = json.loads(hello)
            op = data.get("op")
            if op == "review-ui":
                await self.reviews.listen(reader, writer)
                return
            if op in ("status", "start", "stop", "restart"):
                if op == "start":
                    self.on_demand = False
                elif op != "status" and not self.action:
                    self.action = op
                writer.write(service.packet(self.status()))
                await writer.drain()
                return
            if op == "send-review":
                await self.send_review(data, writer)
                return
            if op != "connect" or self.action:
                return
            args = data.get("args")
            try:
                if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
                    raise ValueError
                bridge = mcp_server.bridge_for(args)
            except (ValueError, SystemExit):
                writer.write(b"invalid\n")
                await writer.drain()
                return
            releases = None
            if not bridge.offline and bridge.provider == "live" and not updates.local_source().is_file():
                releases = self.releases
                if self.check is None:
                    self.check = asyncio.create_task(mcp_server._check_releases(releases))
            server = mcp_server.create_server(bridge, limiter=self.limiter, releases=releases, reviews=self.reviews)
            self.clients.add(conn)
            writer.write(b"ready\n")
            await writer.drain()
            # The SDK's newline codec accepts asynchronous streams. Both ends
            # here are the one authenticated socket, never the worker's stdio.
            async with stdio_server(conn, conn) as (incoming, outgoing):
                await server.run(incoming, outgoing, server.create_initialization_options())
        except Exception:
            # Disconnect only this session. Exception details can include mail.
            logging.getLogger(__name__).debug("MCP client disconnected")
        finally:
            self.clients.discard(conn)
            writer.close()

    async def send_review(self, data, writer):
        """A send started in Baton's Drafts. Only a decision in Approvals sends it."""
        from . import desktop
        try:
            if self.action:
                raise MailError("Baton's mail service is restarting. Nothing sent.", code="service_unavailable")
            label, identity, revision = data.get("account"), data.get("identity"), data.get("revision")
            target = dict(local_id=data.get("local_id"), revision=revision)
            if (not all(isinstance(v, str) and v for v in (label, identity, revision))
                    or type(target["local_id"]) is not int or target["local_id"] < 1):
                raise MailError("Select a saved draft.", code="invalid_arguments")

            async def revise(payload, answer):
                subject, body = answer.get("subject"), answer.get("body")
                if not isinstance(subject, str) or not isinstance(body, str):
                    raise MailError("Baton returned an incomplete edit. Nothing sent.", code="send_cancelled")
                if len(subject) > 1024 or len(body) > 250000:
                    raise MailError("The edit is too long to save. Nothing sent.", code="send_cancelled")
                saved = await anyio.to_thread.run_sync(desktop.reviewed, label, identity, "edit", dict(
                    local_id=payload["local_id"], revision=payload["revision"], expected_subject=payload["subject"],
                    subject=subject, body=body, quote=payload["quote"] is True), limiter=self.limiter)
                target.update(local_id=saved["local_id"], revision=saved["draft_revision"])
                return partial(desktop.reviewed, label, identity, "send", dict(target))

            result = await desktop_review.dispatch(partial(desktop.reviewed, label, identity, "send", dict(target)),
                                                   self.limiter, self.reviews, "Baton", revise=revise)
            reply = dict(result=result)
        except MailError as exc:
            reply = dict(error=exc.as_dict())
        except Exception:
            reply = dict(error=dict(error="send_uncertain",
                                    message="Could not confirm the send. Check Sent Items before trying again."))
        writer.write(service.packet(reply))
        await writer.drain()

    async def serve(self):
        watch = LauncherWatch(service.COMMAND[0])
        listener = await asyncio.start_unix_server(self.handle, path=str(service.SOCKET),
                                                   limit=LIMIT, start_serving=False)
        service.SOCKET.chmod(0o600)
        # Collect profile paths before the first client can bind a named mailbox.
        # The migration does not share any mutable profile state with MCP requests.
        if service.BREW:
            from . import sync_settings
            jobs = sync_settings.installed_jobs()
            if jobs:
                self.migration = asyncio.create_task(asyncio.to_thread(sync_settings.reload_legacy, jobs))
        await listener.start_serving()
        idle = 0
        while not self.action:
            await asyncio.sleep(.5)
            idle = 0 if self.clients or self.reviews.writer else idle + 1
            if self.on_demand and idle >= 20:
                self.action = "stop"
            if watch.changed() and not self.action:
                self.action = "restart"
        # Give the SDK a chance to complete result validation after its
        # final response. Keep the listener available for status throughout.
        while True:
            while any(c.pending for c in self.clients) or self.limiter.borrowed_tokens:
                await asyncio.sleep(.05)
            await asyncio.sleep(.1)
            if not any(c.pending for c in self.clients) and not self.limiter.borrowed_tokens:
                break
        listener.close()
        for client in list(self.clients):
            if self.action == "stop":
                client.writer.write(service.packet({"op": "stopped"}))
            client.writer.close()
        if self.check:
            self.check.cancel()
        await listener.wait_closed()
        return self.action, self.on_demand


async def serve(on_demand):
    with read_pool.shared():
        return await Worker(on_demand).serve()


def run(*, on_demand):
    os.umask(0o077)
    logging.getLogger("mcp").setLevel(logging.CRITICAL)
    with service.lock("worker.lock"):
        path = service.SOCKET
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise PermissionError("Unsafe service socket")
            path.unlink()
        try:
            action, on_demand = asyncio.run(serve(on_demand))
        finally:
            path.unlink(missing_ok=True)
    if action == "restart":
        args = [*service.COMMAND, "--service-worker"]
        if on_demand:
            args.append("--on-demand")
        os.execv(args[0], args)
