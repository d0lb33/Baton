"""Smoke-test the packaged app and real sockets in a disposable profile. No account required."""
import asyncio
import os
import sys
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from exchange_mail import desktop_update as updates, __version__

OUT = Path(__file__).resolve().parents[1] / "dist/beta"


async def check(app, env):
    resources = app / "Contents/Resources"
    params = StdioServerParameters(command=str(resources / "bin/exchange-mail-mcp"),
                                   args=["--hx-session","live","--confirmation","desktop"], env=env)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        result = await client.initialize()
        assert result.serverInfo.version == __version__
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"send_draft", "read_message", "list_accounts", "sync_now"} <= tools
        settings = await client.call_tool("manage_permissions", {})
        assert settings.isError and settings.structuredContent["error"] == "desktop_required"
        accounts = await client.call_tool("list_accounts", {})
        assert accounts.structuredContent["result"]["accounts"] == []
        print("Fresh MCP catalog:", len(tools), "tools, no accounts")
        subprocess.run([app / "Contents/MacOS/ExchangeMail", "--self-test", "--check-channel"],
                       env=env, timeout=25, check=True)
        worker = app / "Contents/Helpers/Exchange Mail Beta"
        assert not (resources / "python/bin/python3.13").exists()
        for flags in (["-c", "pass"], ["-m", "os"], ["-I", "-m", "runpy"]):
            assert subprocess.run([worker, *flags], env=env).returncode == 64
        # Probe the installed socket as an unrelated interpreter, using its launcher path.
        bootstrap = f"import sys; sys.prefix={str(resources.resolve() / 'python')!r}; sys.path.insert(0,sys.prefix+'/lib/python3.13/site-packages'); "
        python = sys.executable
        subprocess.run([python, "-I", "-B", "-c", bootstrap + """
from exchange_mail import service
from importlib.metadata import entry_points

assert next(iter(entry_points(group='exchange_mail.hx',name='live'))).load()
with service.open_socket() as sock:
    sock.sendall(service.packet(dict(op='review-ui')))
    assert not sock.recv(12), 'An interpreter must not have native approval access'
"""], env=env, check=True)
    subprocess.run([sys.executable,"-I","-B","-c",
                    bootstrap + "from exchange_mail import service; service.manage('stop')"], env=env, timeout=30, check=True)


def main():
    with tempfile.TemporaryDirectory(prefix="desktop beta ") as temp:
        root = Path(temp)
        env = {**os.environ, "EXCHANGE_MAIL_STATE_DIR":str(root / "mail"), "EXCHANGE_MAIL_UPDATE_CHECK":"0"}
        app = root / updates.NAME
        app.mkdir()
        (app / "old").touch()
        data = (OUT / updates.archive(__version__)).read_bytes()
        key = (OUT / updates.NAME / "Contents/Resources/update.pub").read_bytes()
        manifest = (OUT / "manifest.json").read_bytes()
        # Simulate an older build and the two GitHub assets. Exercise verification,
        # archive extraction, health checks and the atomic bundle exchange on disk.
        with patch.object(updates, "layout", return_value=(app,key)), patch.object(updates, "number",
                wraps=updates.number), patch.object(updates, "__version__", "1.0.0b0"), \
                patch.object(updates, "fetch", side_effect=[manifest,manifest,data]), \
                patch.object(updates, "reopen") as reopen:
            parse = updates.number._mock_wraps
            updates.number.side_effect = lambda value: 0 if value == "1.0.0b0" else parse(value)
            info = updates.run(dict(op="check-update"))
            assert info["available"]
            result = updates.run(dict(op="install-update",expected=info["version"]))
            updates.install(app, Path(result["stage"]), key)
            reopen.assert_called_once_with(app)
        print("Verified beta manifest, archive, preflight and atomic installation")
        asyncio.run(check(app, env))


if __name__ == "__main__":
    main()
