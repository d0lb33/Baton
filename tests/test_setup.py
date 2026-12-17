"""First-use CLI configuration without real credentials, caches or network."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, agents, auth, desktop, managed, profiles
import mail_cli


class SetupTests(unittest.TestCase):
    app = "00000000-0000-4000-8000-000000000001"
    tenant = "00000000-0000-4000-8000-000000000002"

    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": tmp.name, "CODEX_HOME": str(root / ".codex"),
                                     "CLAUDE_CONFIG_DIR": str(root / ".claude")})
        env.start()
        self.addCleanup(env.stop)
        def mock_attr(obj, name, *args):
            guard = patch.object(obj, name, *args)
            self.addCleanup(guard.stop)
            return guard.start()

        mock_attr(auth, "STATE", root)
        mock_attr(auth, "SESSION", root / "session.json")
        mock_attr(mail_cli, "connect")
        self.token = mock_attr(auth, "_token")

    def invoke(self, *args, text="", tty=True):
        stdin = StringIO(text)
        stdin.isatty = lambda: tty
        self.output, self.errors = StringIO(), StringIO()
        with patch.object(sys, "argv", ["./mail", *args]), patch.object(sys, "stdin", stdin), \
                redirect_stdout(self.output), redirect_stderr(self.errors):
            mail_cli.main()

    def test_mac_and_interactive_setup_share_the_outlook_default(self):
        for fields in ({}, {"client_id": "", "tenant": "", "device": True}, {"client_id": "  "}):
            with self.subTest(fields=fields):
                desktop.dispatch(dict(op="login", account="work", **fields))
                self.token.assert_called_once_with(
                    dict(client_id=mail_cli.OUTLOOK_CLIENT_ID, tenant="organizations", scopes=auth.HX_SCOPE),
                    interactive=True, device=True)
                self.token.reset_mock()

    def test_mac_custom_client_and_invalid_override(self):
        desktop.dispatch(dict(op="login", account="work", client_id=f" {self.app} ", tenant=self.tenant, device=False))
        self.token.assert_called_once_with(dict(client_id=self.app, tenant=self.tenant, scopes=auth.HX_SCOPE),
                                           interactive=True, device=False)
        self.token.reset_mock()
        with self.assertRaises(MailError):
            desktop.dispatch(dict(op="login", account="work", client_id="invalid"))
        self.token.assert_not_called()

    def test_mac_reconnect_preserves_custom_registration(self):
        with profiles.select("work"):
            auth._save(dict(client_id=self.app, tenant=self.tenant, scopes=auth.HX_SCOPE))
        for fields in ({}, {"client_id": mail_cli.OUTLOOK_CLIENT_ID, "tenant": "organizations"}):
            with self.subTest(fields=fields):
                desktop.dispatch(dict(op="login", account="work", reconnect=True, **fields))
                self.token.assert_called_once_with(dict(client_id=self.app, tenant=self.tenant, scopes=auth.HX_SCOPE),
                                                   interactive=True, device=True)
                self.token.reset_mock()

    def test_prompt_for_first_profile_and_forward_device_flag(self):
        self.invoke("setup", "--tenant", self.tenant, text=f" {self.app} \n")
        self.assertIn("application (client) ID", self.errors.getvalue())
        self.assertNotIn(self.app, self.output.getvalue())
        self.token.assert_called_once_with(dict(client_id=self.app, tenant=self.tenant, scopes=auth.HX_SCOPE),
                                           interactive=True, device=True)

    def test_bare_first_launch_connects_desktop_with_defaults(self):
        self.invoke(text="\n1\n\n\n")
        outlook = "d3590ed6-52b3-4102-aeff-aad2292ab01c"
        self.assertIn(f"Press Enter to use Microsoft Outlook ({outlook})", self.errors.getvalue())
        self.token.assert_called_once_with(dict(client_id=outlook, tenant="organizations", scopes=auth.HX_SCOPE),
                                           interactive=True, device=True)
        paths = agents._paths()
        args = json.loads(paths["claude-desktop"].read_text())["mcpServers"]["outlook"]["args"]
        self.assertFalse(any(a.startswith("--allow-") for a in args))
        folder = Path.home() / "Downloads/Exchange Mail"
        self.assertEqual(args, ["--hx-session", "live"])
        self.assertEqual(mail_cli.cli().parse_args(["download", "1"]).dir, folder)
        self.assertFalse(folder.exists())
        self.assertFalse(paths["claude-code"].exists() or paths["codex"].exists())

    def test_agents_only_can_bootstrap_without_login_but_pinning_needs_one(self):
        self.invoke("setup", "--agents-only", text="3\n\nn\n")
        self.assertIn("outlook", agents._paths()["codex"].read_text())
        self.assertFalse(auth.SESSION.exists())
        with self.assertRaises(MailError):
            self.invoke("--account", "work", "setup", "--agents-only")
        auth._save(dict(client_id=self.app, tenant=self.tenant, scopes=auth.HX_SCOPE))
        with self.assertRaises(MailError):
            self.invoke("setup", "--agents-only", tty=False)
        self.invoke("setup", "--agents-only", text="1,2\n2\nno\n")
        for host in ("claude-desktop", "claude-code"):
            args = json.loads(agents._paths()[host].read_text())["mcpServers"]["outlook"]["args"]
            self.assertEqual(args, ["--hx-session", "live"])
            self.assertNotIn("--allow-send", args)
            self.assertNotIn("--download-dir", args)
        self.token.assert_not_called()

    def test_setup_saves_permissions_only_on_mailbox_and_more_apps_inherit_them(self):
        def login(*args, **kwargs):
            auth._save(dict(account="example", cache="{}"))
        self.token.side_effect = login
        self.invoke("setup", text="\n1\n5\nn\nschool\n")
        self.invoke("setup", "--agents-only", text="2\n")
        self.assertNotIn("Mailbox access", self.errors.getvalue())
        for host in ("claude-desktop", "claude-code"):
            args = json.loads(agents._paths()[host].read_text())["mcpServers"]["outlook"]["args"]
            self.assertEqual(args, ["--hx-session", "live"])
        row, = managed.accounts()
        self.assertEqual((row["aliases"], row["access"], row["send"], row["downloads"]),
                         (["school"], "drafts", True, False))

    @patch.object(agents, "guided_setup")
    def test_wizard_only_after_successful_interactive_setup(self, wizard):
        self.invoke("setup", "--skip-agents", "--client-id", self.app)
        self.invoke("setup", "--client-id", self.app, tty=False)
        self.invoke("--json", "setup", "--client-id", self.app)
        self.invoke("login", "--client-id", self.app)
        self.token.side_effect = MailError("Sign-in failed")
        with self.assertRaises(MailError):
            self.invoke("setup", "--client-id", self.app)
        wizard.assert_not_called()

    def test_setup_selects_device_by_default_with_explicit_browser_option(self):
        for args, expected in ((("setup",), True), (("setup", "--device"), True),
                               (("setup", "--browser"), False), (("login",), False),
                               (("login", "--hx", "--device"), True)):
            with self.subTest(args=args):
                self.invoke(*args, "--client-id", self.app)
                self.assertIs(self.token.call_args.kwargs["device"], expected)
                self.assertEqual(self.token.call_args.args[0]["scopes"], auth.HX_SCOPE)

    def test_saved_profile_and_original_login_keep_their_id(self):
        auth._save(dict(client_id=self.app, tenant=self.tenant, scopes=auth.HX_SCOPE))
        before = auth.SESSION.read_bytes()
        for command in (("setup",), ("login", "--hx", "--device")):
            self.invoke(*command)
            self.assertEqual(self.errors.getvalue(), "")
            self.assertEqual(self.token.call_args.args[0]["client_id"], self.app)
            self.assertEqual(self.token.call_args.args[0]["tenant"], self.tenant)
        self.assertEqual(auth.SESSION.read_bytes(), before)

    def test_new_profile_does_not_borrow_default(self):
        auth._save(dict(client_id=self.app, tenant=self.tenant))
        self.invoke("--account", "work", "setup", text=self.tenant + "\n")
        self.assertEqual(self.token.call_args.args[0]["client_id"], self.tenant)
        self.assertEqual(profiles.active, profiles.DEFAULT)
        self.assertEqual(auth.session()["client_id"], self.app)

    def test_scripts_must_supply_id_without_prompting(self):
        for args in (("setup",), ("--json", "setup")):
            with self.assertRaises(MailError) as caught:
                self.invoke(*args, text=self.app, tty="--json" in args)
            self.assertEqual(caught.exception.code, "hx_app_required")
            self.assertEqual(self.errors.getvalue(), "")
        self.token.assert_not_called()
        self.invoke("--json", "setup", "--client-id", self.app, tty=False)
        self.assertEqual(self.token.call_args.args[0]["client_id"], self.app)
        self.assertTrue(self.token.call_args.kwargs["device"])
        self.assertIn('"signed_in": true', self.output.getvalue())

    def test_named_profile_can_accept_outlook_without_changing_default_profile(self):
        auth._save(dict(client_id=self.app, tenant=self.tenant))
        self.invoke("--account", "work", "setup", "--skip-agents", text="\n")
        self.assertEqual(self.token.call_args.args[0]["client_id"], mail_cli.OUTLOOK_CLIENT_ID)
        self.assertEqual(auth.session()["client_id"], self.app)

    def test_blank_flag_invalid_and_cancelled_inputs_do_not_start_sign_in(self):
        for text in ("", "   \n", "invalid\n"):
            with self.assertRaises(MailError):
                self.invoke("setup", text=text)
        with self.assertRaises(MailError):
            self.invoke("setup", "--client-id", "")
        self.token.assert_not_called()
        self.assertFalse(auth.SESSION.exists())
