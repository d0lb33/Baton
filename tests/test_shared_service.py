"""Shared service tests use temporary state and synthetic MCP peers only."""
import asyncio
from contextlib import ExitStack
import json
import os
import subprocess
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from exchange_mail import MailError, __version__, profiles, read_pool, service
from exchange_mail.mcp_relay import Relay
from exchange_mail.mcp_server import _scoped, bridge_for
from exchange_mail.installation import LEGACY_CLI, LauncherWatch

ROOT = Path(__file__).resolve().parents[1]


class PrivateRelay(unittest.TestCase):
    def test_no_replay_and_no_stale_approval(self):
        events = []
        relay = Relay([], lambda data: events.append(json.loads(data)))
        relay.initialized = True
        relay.protocol = "test"
        relay.initialize = service.packet({"id": 0, "method": "initialize"})
        relay.sock = Mock()
        relay.from_host(service.packet({"method": "tools/call", "id": 1, "params": {"name": "send_draft"}}))
        prompt = service.packet({"method": "elicitation/create", "id": 0})
        relay.from_worker(prompt)
        old_id = events[-1]["id"]
        relay.disconnect()
        self.assertEqual(events[-1]["id"], 1)
        self.assertIn("unknown", events[-1]["error"]["message"])
        sock = Mock()
        import io
        sock.makefile.return_value = io.BytesIO(b'ready\n{"result":{"protocolVersion":"test"}}\n')
        with patch.object(service, "open_socket", return_value=sock):
            relay.connect()
        self.assertEqual([json.loads(c.args[0]).get("method") for c in sock.sendall.call_args_list],
                         [None, "initialize", "notifications/initialized"])
        relay.from_worker(prompt)
        self.assertNotEqual(events[-1]["id"], old_id)
        sock.sendall.reset_mock()
        relay.from_host(service.packet({"id": old_id, "result": {"action": "accept"}}))
        sock.sendall.assert_not_called()
        relay.from_host(service.packet({"id": events[-1]["id"], "result": {"action": "decline"}}))
        self.assertEqual(json.loads(sock.sendall.call_args.args[0])["id"], 0)

    def test_subscriptions_resume_without_client_responses(self):
        events = []
        relay = Relay([], lambda data: events.append(json.loads(data)))
        relay.sock = Mock()
        uri = "mail://sync/changes"
        relay.from_host(service.packet({"method": "resources/subscribe", "id": 2, "params": {"uri": uri}}))
        relay.from_worker(service.packet({"id": 2, "result": {}}))
        self.assertEqual(relay.subscriptions, {uri})
        relay.pending["internal"] = ("restore", uri)
        relay.from_worker(service.packet({"id": "internal", "result": {}}))
        self.assertEqual(events[-1]["method"], "notifications/resources/updated")
        self.assertEqual(len(events), 2)

    def test_private_runtime_and_unsafe_socket_refused(self):
        with TemporaryDirectory() as folder, ExitStack() as stack:
            path = Path(folder) / "ipc"
            stack.enter_context(patch.object(service, "ROOT", path))
            stack.enter_context(patch.object(service, "SOCKET", path / "worker"))
            service.private_directory()
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            service.SOCKET.touch()
            with self.assertRaises(MailError):
                service.open_socket()
            path.chmod(0o755)
            with self.assertRaises(MailError):
                service.private_directory()

    def test_upgrade_target_follows_stable_link(self):
        with TemporaryDirectory() as folder:
            link = Path(folder) / "opt"
            link.symlink_to(ROOT / "mail-mcp")
            watch = LauncherWatch(link)
            self.assertFalse(watch.changed())
            link.unlink()
            self.assertFalse(watch.changed())
            link.symlink_to(ROOT / "mail")
            self.assertFalse(watch.changed())
            link.unlink()
            self.assertFalse(watch.changed())
            link.symlink_to(ROOT / "mail")
            self.assertFalse(watch.changed())
            self.assertTrue(watch.changed())

    def test_permissions_and_profiles_separate(self):
        one = bridge_for(["--account", "one", "--allow-drafts"])
        two = bridge_for(["--account", "two"])
        self.assertEqual(one.access, "drafts")
        self.assertEqual(two.access, "read")
        for bridge in one, two:
            self.assertEqual(_scoped(bridge, lambda: profiles.active), bridge.profile)
            self.assertEqual(profiles.active, profiles.DEFAULT)

    def test_pool_is_bound_to_sign_in_and_does_not_share_cookies(self):
        with read_pool.shared():
            with read_pool.connection(("a", "login1")) as first:
                first.cookies.set("test", "private")
                adapter = first.adapters["https://"]
            with read_pool.connection(("a", "login1")) as second:
                self.assertIs(second.adapters["https://"], adapter)
                self.assertFalse(second.cookies)
            with read_pool.connection(("a", "login2")) as new_login:
                self.assertIsNot(new_login.adapters["https://"], adapter)
            with profiles.select("other"), read_pool.connection(("a", "login1")) as other:
                self.assertIsNot(other.adapters["https://"], adapter)


class SharedUpgrade(unittest.IsolatedAsyncioTestCase):
    async def test_two_open_clients_drain_upgrade_and_manual_restart(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Path(directory.name)
        for name in ("mail", "mail-mcp", "mail_cli.py"):
            shutil.copy2(ROOT / name, app)
        shutil.copytree(ROOT / "exchange_mail", app / "exchange_mail", ignore=shutil.ignore_patterns("__pycache__"))
        (app / ".venv").symlink_to(sys.prefix, target_is_directory=True)
        env = {"EXCHANGE_MAIL_STATE_DIR": str(app / "state"), "EXCHANGE_MAIL_UPDATE_CHECK": "0"}
        params = StdioServerParameters(command=str(app / "mail-mcp"), cwd=app, args=["--hx-session", "live"], env=env)
        # Optional real launchd smoke test, scoped to this disposable application.
        if sys.platform == "darwin" and os.getenv("EXCHANGE_MAIL_TEST_LAUNCHD") == "1":
            source = app / "exchange_mail/service.py"
            source.write_text(source.read_text().replace('MARKER = Path(sys.prefix)',
                                                         'MARKER = Path(__file__).resolve().parents[1]'))
            (app / "homebrew-install").write_text(str(app / "mail-mcp"))
            label = subprocess.check_output([sys.executable, "-c", "from exchange_mail.service import LABEL; print(LABEL)"],
                                            env={**os.environ, **env}, cwd=app, text=True).strip()
            self.assertTrue(label.startswith(f"com.d0lb33.{LEGACY_CLI}.mcp."))
            self.assertNotEqual(label, service.LABEL)
            self.addCleanup(subprocess.run, ["/bin/launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
                            capture_output=True, timeout=10)
        # Hold one synthetic request inside the serialized handler while upgrading.
        with (app / "exchange_mail/mcp_server.py").open("a") as stub:
            stub.write("""
_original = AccountBridge.call
def slow(self, name, arguments, **kwargs):
    if name == "send_draft":
        context = kwargs["context"]
        assert send_confirmation.supports_form(context)
        approved = send_confirmation.approve(sender="one@example.org", to="two@example.org",
            subject=arguments["subject"], body="Test", context=context)
        return {"approved": approved}
    if Path('hold').exists():
        with Path('started').open('a') as f:
            f.write('x')
        until = time.monotonic() + 12
        while Path('hold').exists() and time.monotonic() < until:
            time.sleep(.05)
    return _original(self, name, arguments, **kwargs)
AccountBridge.call = slow
""")

        async def control(*args):
            proc = await asyncio.create_subprocess_exec(str(app / "mail"), "--json", *args, cwd=app,
                env={**os.environ, **env}, stdout=asyncio.subprocess.PIPE)
            stdout, _ = await asyncio.wait_for(proc.communicate(), 25)
            self.assertEqual(proc.returncode, 0, stdout)
            return json.loads(stdout)

        notices = [asyncio.Event(), asyncio.Event()]

        def handler(index):
            async def handle(msg):
                if getattr(getattr(msg, "root", None), "method", "") == "notifications/tools/list_changed":
                    notices[index].set()
            return handle

        async def version(client):
            result = await client.call_tool("list_accounts", {})
            self.assertFalse(result.isError, result.content)
            return result.structuredContent["result"]["version"]

        prompts = [[], []]

        def confirm(index):
            async def respond(ctx, params):
                prompts[index].append(params.message)
                return types.ElicitResult(action="decline")
            return respond

        async def verify_refresh():
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in notices)), 15)
            for event in notices:
                event.clear()
            for client in (first, second):
                self.assertEqual(await version(client), "0.6.12345")
                self.assertIn("list_accounts", {tool.name for tool in (await client.list_tools()).tools})

        try:
            async with stdio_client(params) as a, stdio_client(params) as b, \
                    ClientSession(*a, message_handler=handler(0), elicitation_callback=confirm(0)) as first, \
                    ClientSession(*b, message_handler=handler(1), elicitation_callback=confirm(1)) as second:
                for result in await asyncio.gather(first.initialize(), second.initialize()):
                    self.assertTrue(result.capabilities.tools.listChanged)
                before = await control("doctor")
                self.assertEqual(before["clients"], 2)
                self.assertEqual(Path(before["socket"]).stat().st_mode & 0o777, 0o600)
                (app / "hold").touch()
                inflight = asyncio.create_task(version(first))
                for _ in range(100):
                    if (app / "started").exists():
                        break
                    await asyncio.sleep(.05)
                self.assertTrue((app / "started").exists())
                init = app / "exchange_mail/__init__.py"
                init.write_text(init.read_text().replace(__version__, "0.6.12345"))
                shutil.copy2(app / "mail-mcp", app / "replacement")
                (app / "replacement").replace(app / "mail-mcp")
                await asyncio.sleep(1.2)
                state = await control("service", "status")
                self.assertEqual((state["state"], state["pending"]), ("restarting", 1))
                (app / "hold").unlink()
                self.assertEqual(await asyncio.wait_for(inflight, 10), __version__)
                await verify_refresh()
                self.assertEqual((app / "started").read_text(), "x")
                replies = await asyncio.gather(first.call_tool("send_draft", {"subject": "alpha"}),
                                               second.call_tool("send_draft", {"subject": "beta"}))
                for i, subject in enumerate(("alpha", "beta")):
                    self.assertEqual(replies[i].structuredContent, {"approved": False})
                    self.assertEqual(len(prompts[i]), 1)
                    self.assertIn("Subject: " + subject, prompts[i][0])
                after = await control("service", "restart")
                self.assertTrue(after["version_match"])
                self.assertNotEqual(after["instance"], before["instance"])
                await verify_refresh()
                self.assertFalse((await control("service", "stop"))["running"])
                self.assertTrue((await control("service", "start"))["running"])
                await verify_refresh()
        finally:
            await control("service", "stop")
