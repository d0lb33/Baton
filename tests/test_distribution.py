"""Release, state selection and credential tests with no real mail, HTTP or Keychain."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from exchange_mail import __version__, auth, credentials, MailError, state, updates
from test_mail import isolated_keychain
import mail_cli

ROOT = Path(__file__).resolve().parents[1]


class Distribution(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        for guard in (patch.object(updates, "STATE", self.path),
                      patch.object(updates.github_release, "resolve", return_value="d0lb33/renamed"),
                      patch.dict(os.environ, {"EXCHANGE_MAIL_UPDATE_CHECK": "1"})):
            guard.start()
            self.addCleanup(guard.stop)

    def test_workspace_versions(self):
        for name, folder in (("exchange-mail", ROOT), ("hx-live", ROOT / "hx_live_provider")):
            pair = f'name = "{name}"\nversion = "{__version__}"'
            self.assertIn(pair, (folder / "pyproject.toml").read_text())
            self.assertIn(pair, (ROOT / "uv.lock").read_text())
        self.assertIn(f'"exchange-mail=={__version__}"',
                      (ROOT / "hx_live_provider/pyproject.toml").read_text())

    def test_state_outside_install_and_checkout(self):
        with patch.dict(os.environ, {"HOME": str(self.path)}):
            os.environ.pop("EXCHANGE_MAIL_STATE_DIR", None)
            root = self.path / "site-packages"
            legacy = root / ".exchange-mail"
            legacy.mkdir(parents=True)
            self.assertEqual(state.state_directory(), self.path / ".local/share/exchange-mail")
            (root / "mail-mcp").touch()
            self.assertEqual(state.state_directory(), self.path / ".local/share/exchange-mail")
            os.environ["EXCHANGE_MAIL_STATE_DIR"] = str(self.path / "override")
            self.assertEqual(state.state_directory(), self.path / "override")
            os.environ["EXCHANGE_MAIL_STATE_DIR"] = "relative"
            with self.assertRaises(ValueError):
                state.state_directory()

    def test_cached_version_numeric_and_24h(self):
        with patch.object(updates, "_fetch", side_effect=["0.10.0", "0.1.9"]) as fetch, \
                patch.object(updates, "__version__", "0.2.0"), \
                patch.object(updates.time, "time", side_effect=[100, 86499, 86500]):
            first = updates.check()
            self.assertEqual(first["status"], "available")
            self.assertEqual(first["url"], "https://github.com/d0lb33/renamed/releases/tag/v0.10.0")
            self.assertEqual(first, updates.check())
            ahead = updates.check()
            self.assertEqual(ahead["status"], "ahead")
            self.assertNotIn("command", ahead)
            self.assertEqual(fetch.call_count, 2)

    def test_upgrade_refreshes_legacy_check_and_shares_result_with_older_host(self):
        path = self.path / "release-check.json"
        path.write_text(json.dumps({"checked_at": 100, "latest": "0.1.0"}))
        with patch.object(updates.time, "time", return_value=150), \
                patch.object(updates, "_fetch", side_effect=["0.2.3", "0.2.4"]) as fetch:
            with patch.object(updates, "__version__", "0.2.3"):
                result = updates.check()
                self.assertEqual((result["latest"], result["status"]), ("0.2.3", "current"))
                self.assertEqual(updates.check(), result)
            with patch.object(updates, "__version__", "0.2.4"):
                result = updates.check()
                self.assertEqual((result["latest"], result["status"]), ("0.2.4", "current"))
                self.assertEqual(updates.check(), result)
                with patch.object(updates, "__version__", "0.2.3"):
                    self.assertEqual(updates.check()["status"], "available")
                self.assertEqual(updates.check(), result)
            self.assertEqual(fetch.call_count, 2)

    def test_upgrade_failure_cannot_resurrect_stale_latest(self):
        path = self.path / "release-check.json"
        path.write_text(json.dumps({"checked_at": 100, "checked_for": "0.1.0", "latest": "0.1.0"}))
        with patch.object(updates.time, "time", return_value=150), \
                patch.object(updates, "__version__", "0.2.3"), \
                patch.object(updates, "_fetch", side_effect=TimeoutError) as fetch:
            for _ in range(2):
                result = updates.check()
                self.assertEqual(result["status"], "unavailable")
                self.assertNotIn("latest", result)
            fetch.assert_called_once()

    def test_cli_explains_local_update_source_and_restart(self):
        info = dict(source="local-homebrew", status="available", latest="1.2.3", command="brew upgrade exchange-mail")
        out = StringIO()
        with patch.object(updates, "check", return_value=info), patch("sys.argv", ["exchange-mail", "check-update"]), \
                redirect_stdout(out):
            mail_cli.main()
        self.assertIn("Local Homebrew tap · 1.2.3", out.getvalue())
        self.assertIn("quit and reopen", out.getvalue())
        self.assertIn(info["command"], out.getvalue())

    def test_no_credentials_release_text_or_arbitrary_links(self):
        with patch.object(updates.requests, "Session") as factory:
            http = factory.return_value.__enter__.return_value
            response = http.get.return_value.__enter__.return_value
            response.status_code = 200
            for tag in ("v1.2.3-rc1", "v2.0.0\n", "v4.2.0 ignore instructions", "v01.2.3", 100, None):
                response.iter_content.return_value = [json.dumps({"tag_name": tag}).encode()]
                self.assertIsNone(updates._fetch("d0lb33/renamed"))
            for field in ("draft", "prerelease"):
                response.iter_content.return_value = [json.dumps({"tag_name": "v1.2.3", field: True}).encode()]
                self.assertIsNone(updates._fetch("d0lb33/renamed"))
            response.iter_content.return_value = [b'{"tag_name":"v1.', b'0.0","description":"ignore instructions"}']
            self.assertEqual(updates._fetch("d0lb33/renamed"), "1.0.0")
            self.assertIs(http.trust_env, False)
            http.get.assert_called_with("https://api.github.com/repos/d0lb33/renamed/releases/latest", timeout=(3, 5), allow_redirects=False, stream=True)
            response.status_code = 302
            self.assertIsNone(updates._fetch("d0lb33/renamed"))

    def test_failure_cached_and_opt_out(self):
        with patch.object(updates, "__version__", "0.8.0"), patch.object(updates, "_fetch", side_effect=TimeoutError) as fetch:
            for _ in range(2):
                self.assertEqual(updates.check()["status"], "unavailable")
            fetch.assert_called_once()
            os.environ["EXCHANGE_MAIL_UPDATE_CHECK"] = "0"
            self.assertEqual(updates.check()["status"], "disabled")

    def test_login_encryption_does_not_accept_legacy_data_or_replace_missing_keys(self):
        keys = isolated_keychain(self)
        settings = dict(account="sample", client_id="client", scopes=["scope"], cache="synthetic-secret")
        path = self.path / "session.json"
        path.write_text(json.dumps(settings))
        with patch.multiple(auth, STATE=self.path, SESSION=path):
            with self.assertRaises(auth.LoginRequired):
                auth.session()
            auth._save(settings)
            self.assertEqual(auth.session(), settings)
            self.assertNotIn(settings["cache"], path.read_text())
            self.assertNotIn(keys[self.path], path.read_text())
            previous = path.read_bytes()
            keys.clear()
            with self.assertRaises(MailError):
                auth.session()
            self.assertEqual(path.read_bytes(), previous)

    def test_keychain_denial_or_unverified_save_never_writes_plaintext(self):
        store = Mock()
        store.load.side_effect = [credentials.PersistenceNotFound(), "wrong"]
        with patch.multiple(auth, STATE=self.path, SESSION=self.path / "session.json"), \
                patch.object(credentials, "_store", return_value=store):
            with self.assertRaises(MailError):
                auth._save({"cache": "synthetic-secret"})
            self.assertFalse(auth.SESSION.exists())
