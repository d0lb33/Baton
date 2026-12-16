"""Small stdio adapter. It never imports the provider, SDK or mailbox cache."""
import json
import os
import select
import sys
import time

from . import MailError, service

LIMIT = 32 * 1024 * 1024


def write_host(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


class Relay:
    def __init__(self, args, output=write_host):
        # A launchd job has its own working directory. Resolve relative
        # export paths here while the host's working directory is available.
        self.args = list(args)
        for index, arg in enumerate(args):
            if arg.startswith("--download-dir="):
                self.args[index] = "--download-dir=" + os.path.abspath(os.path.expanduser(arg.split("=", 1)[1]))
            elif index and args[index - 1] == "--download-dir" and not arg.startswith("-"):
                self.args[index] = os.path.abspath(os.path.expanduser(arg))
        self.output = output
        self.initialize = None
        self.initialized = False
        self.protocol = None
        self.pending = {}
        self.prompts = {}
        self.sequence = 0
        self.subscriptions = set()
        self.sock = None
        self.paused = False

    def emit(self, **fields):
        self.output(service.packet(dict(jsonrpc="2.0", **fields)))

    def disconnect(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        # Lost replies do not establish whether the operation ran. Never
        # replay client calls (including reads), prompts or approval results.
        for request_id, (method, _) in self.pending.items():
            if method == "restore":
                continue
            self.emit(id=request_id, error=dict(code=-32001, message=(
                "Outlook service disconnected. Outcome unknown. Check mailbox state before any retry.")))
        self.pending.clear()
        self.prompts.clear()
        if not self.initialized:
            self.initialize = self.protocol = None

    def connect(self):
        sock = service.open_socket()
        try:
            sock.sendall(service.packet(dict(op="connect", args=self.args)))
            with sock.makefile("rb") as stream:
                greeting = stream.readline(64)
                if not greeting:
                    raise ConnectionError
                if greeting != b"ready\n":
                    raise MailError("Incompatible shared service arguments. Review exchange-mail-mcp --print-config and exchange-mail permissions.")
                if self.initialized:
                    # This is a fresh private MCP session. Re-negotiate with
                    # the original client capabilities, including elicitation.
                    sock.sendall(self.initialize)
                    reply = json.loads(stream.readline(LIMIT))
                    if reply.get("result", {}).get("protocolVersion") != self.protocol:
                        raise MailError("MCP protocol changed. Reconnect the Outlook server.")
                    sock.sendall(service.packet(dict(jsonrpc="2.0", method="notifications/initialized")))
            self.sock = sock
            self.paused = False
            if self.initialized:
                for uri in self.subscriptions:
                    self.sequence += 1
                    key = f"exchange-resume-{self.sequence}"
                    self.pending[key] = ("restore", uri)
                    sock.sendall(service.packet(dict(jsonrpc="2.0", id=key, method="resources/subscribe",
                                                     params={"uri": uri})))
                self.emit(method="notifications/tools/list_changed")
        except BaseException:
            sock.close()
            self.sock = None
            self.pending = {k: v for k, v in self.pending.items() if v[0] != "restore"}
            raise

    def from_host(self, line):
        obj = json.loads(line)
        method = obj.get("method")
        key = obj.get("id")
        if method is None:
            # Server-generated IDs may restart at zero after an upgrade.
            # Ignore old replies, especially approvals for a dead session.
            if key not in self.prompts:
                return
            obj["id"] = self.prompts.pop(key)
            line = service.packet(obj)
        elif key is not None:
            if key in self.pending:
                raise ValueError("Duplicate active MCP request ID")
            if method == "initialize":
                if self.initialize is not None:
                    raise ValueError("Duplicate MCP initialization")
                self.initialize = line
            uri = None
            if method in ("resources/subscribe", "resources/unsubscribe"):
                uri = obj.get("params", {}).get("uri")
            self.pending[key] = (method, uri)
        elif method == "notifications/cancelled":
            self.pending.pop(obj.get("params", {}).get("requestId"), None)
        elif method == "notifications/initialized" and self.protocol:
            self.initialized = True
        self.sock.sendall(line)

    def from_worker(self, line):
        obj = json.loads(line)
        if obj.get("op") == "stopped":
            self.paused = True
            return
        key = obj.get("id")
        if obj.get("method") == "notifications/cancelled":
            old = obj["params"]["requestId"]
            for client_id, worker_id in self.prompts.items():
                if worker_id == old:
                    obj["params"]["requestId"] = client_id
                    self.prompts.pop(client_id)
                    self.output(service.packet(obj))
                    break
            return
        if key is not None and "method" in obj:
            self.sequence += 1
            client_id = f"exchange-prompt-{self.sequence}"
            self.prompts[client_id] = key
            obj["id"] = client_id
            line = service.packet(obj)
        elif key is not None:
            method, uri = self.pending.pop(key, (None, None))
            if method is None:
                return
            if method == "initialize" and "result" in obj:
                self.protocol = obj["result"]["protocolVersion"]
            if method == "restore":
                if "error" in obj:
                    self.subscriptions.discard(uri)
                else:
                    self.emit(method="notifications/resources/updated", params={"uri": uri})
                return
            if "result" in obj and uri:
                if method == "resources/subscribe":
                    self.subscriptions.add(uri)
                elif method == "resources/unsubscribe":
                    self.subscriptions.discard(uri)
        self.output(line)

    def run(self):
        service.ensure()
        host = bytearray()
        worker = bytearray()
        disconnected = time.monotonic()
        while True:
            if self.sock is None:
                try:
                    self.connect()
                except (OSError, ValueError):
                    if not self.paused and time.monotonic() - disconnected > 15:
                        service.ensure()
                        disconnected = time.monotonic()
                    if not select.select([0], [], [], .2)[0]:
                        continue
                    data = os.read(0, 65536)
                    if not data:
                        return
                    host.extend(data)
                    if len(host) > LIMIT:
                        raise ValueError("Request too large")
                    if self.paused:
                        while b"\n" in host:
                            line, _, host = host.partition(b"\n")
                            obj = json.loads(line)
                            if "method" in obj and "id" in obj:
                                self.emit(id=obj["id"], error=dict(code=-32002, message="Outlook service stopped."))
                    continue
            ready = select.select([self.sock, 0], [], [], 0 if b"\n" in host else None)[0]
            try:
                if self.sock in ready:
                    data = self.sock.recv(65536)
                    if not data:
                        raise ConnectionError
                    worker.extend(data)
                    while b"\n" in worker:
                        line, _, worker = worker.partition(b"\n")
                        self.from_worker(bytes(line) + b"\n")
                    if len(worker) > LIMIT:
                        raise ValueError("Reply too large")
                if 0 in ready:
                    data = os.read(0, 65536)
                    if not data:
                        return
                    host.extend(data)
                while b"\n" in host:
                    line, _, host = host.partition(b"\n")
                    self.from_host(bytes(line) + b"\n")
                if len(host) > LIMIT:
                    raise ValueError("Request too large")
            except OSError:
                self.disconnect()
                worker.clear()
                disconnected = time.monotonic()


def main():
    args = sys.argv[1:]
    if args in (["--service-worker"], ["--service-worker", "--on-demand"]):
        from .mcp_worker import run
        return run(on_demand=len(args) == 2)
    if any(x.split("=")[0] in ("-h", "--help", "--version", "--print-config", "--install-agents") for x in args):
        from .mcp_server import main as configure
        return configure(args)
    try:
        Relay(args).run()
    except (OSError, ValueError, MailError) as exc:
        print(str(exc) if isinstance(exc, MailError) else "Outlook relay unavailable. Run exchange-mail doctor.",
              file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
