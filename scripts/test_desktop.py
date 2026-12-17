"""Smoke-test the packaged app and real sockets in a disposable profile. No account required."""
import asyncio
import json
import os
import plistlib
import sys
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from exchange_mail.installation import LEGACY_RELAY
from exchange_mail import desktop_update as updates, __version__

OUT = Path(__file__).resolve().parents[1] / "dist/desktop"


def check_unicode(app, env):
    """Exercise the isolated interpreter, including config I/O outside the JSON bridge."""
    worker = app / "Contents/Helpers/Baton"
    with tempfile.TemporaryDirectory() as home:
        env = {**env, "HOME": home, "CODEX_HOME": home, "CLAUDE_CONFIG_DIR": home, "LC_ALL": "C"}

        def request(**data):
            result = subprocess.run([worker, "-I", "-B", "-m", "exchange_mail.desktop"],
                                    input=json.dumps(data, ensure_ascii=False).encode(), env=env,
                                    cwd="/", stdout=subprocess.PIPE, check=True, timeout=25)
            return json.loads(result.stdout)

        label = "Café · 東京 📫"
        reply = request(op="preview", entry={"markdown": label})
        assert label in reply.get("html", ""), "Packaged signature preview lost Unicode"
        launcher = app / "Contents/Resources/bin" / LEGACY_RELAY
        config = {"description": label, "mcpServers": {"outlook": {
            "command": str(launcher.resolve()), "type": "stdio",
            "args": ["--hx-session", "live", "--confirmation", "desktop"]}}}
        (Path(home) / ".claude.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        hosts = {row["host"]: row["status"] for row in request(op="hosts")["hosts"]}
        assert hosts["claude-code"] == "registered", "Packaged worker failed to read UTF-8 configuration"
        print("Verified Unicode signature preview and existing Claude Code registration")


async def check(app, env):
    resources = app / "Contents/Resources"
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "Baton"
    assert app.name == "Exchange Mail.app" and info["CFBundleIdentifier"] == "com.d0lb33.exchange-mail"
    assert info["CFBundleExecutable"] == "ExchangeMail" and info["EMVersion"] == __version__
    params = StdioServerParameters(command=str(resources / "bin/baton-mcp"),
                                   args=["--hx-session","live","--confirmation","desktop"], env=env)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        result = await client.initialize()
        assert result.serverInfo.name == "baton" and result.serverInfo.version == __version__
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"send_draft", "read_message", "list_accounts", "sync_now", "get_writing_style",
                "set_writing_style", "clear_writing_style", "analyze_writing_style"} <= tools
        assert "learn_email_style" in {p.name for p in (await client.list_prompts()).prompts}
        prompt = await client.get_prompt("learn_email_style", {"account": "work"})
        assert "analyze_writing_style" in prompt.messages[0].content.text
        settings = await client.call_tool("manage_permissions", {})
        assert settings.isError and settings.structuredContent["error"] == "desktop_required"
        accounts = await client.call_tool("list_accounts", {})
        assert accounts.structuredContent["result"]["accounts"] == []
        print("Fresh MCP catalog:", len(tools), "tools, no accounts")
        subprocess.run([app / "Contents/MacOS/ExchangeMail", "--self-test", "--check-channel"],
                       env=env, timeout=25, check=True)
        worker = app / "Contents/Helpers/Baton"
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
    with tempfile.TemporaryDirectory(prefix="desktop test ") as temp:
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
        repository = "https://github.com/d0lb33/renamed/releases"
        with patch.object(updates, "release_root", return_value=repository), \
                patch.object(updates, "layout", return_value=(app,key)), patch.object(updates, "__version__", "0.9.0"), \
                patch.object(updates, "fetch") as fetch, patch.object(updates, "reopen") as reopen:
            track = updates.channel(__version__)
            # Exercise this archive in isolation. Unit tests cover competing feeds.
            def download(url, maximum):
                if url in (repository + "/latest/download/manifest.json", repository + "/download/desktop-preview/manifest.json"):
                    return manifest
                assert url == f"{repository}/download/v{__version__}/{updates.archive(__version__)}"
                return data
            fetch.side_effect = download
            with patch.object(updates, "allowed", return_value=(track,)):
                info = updates.run(dict(op="check-update",channel=track))
                assert info["available"]
                result = updates.run(dict(op="install-update",channel=track,expected=info["version"]))
            updates.install(app, Path(result["stage"]), key, track)
            reopen.assert_called_once_with(app)
        print("Verified desktop manifest, archive, preflight and atomic installation")
        check_unicode(app, env)
        asyncio.run(check(app, env))


if __name__ == "__main__":
    main()
