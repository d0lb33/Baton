"""Writing guides use only local account settings and an isolated Keychain."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mail_cli
from exchange_mail import MailError, auth, imap_account, profiles
from test_mail import isolated_keychain


class WritingStyleCLI(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(auth, "STATE", self.root))
        self.enterContext(patch.object(auth, "SESSION", self.root / "session.json"))
        self.account = "test-exchange"
        self.enterContext(patch.object(auth, "session", side_effect=lambda: {"account": self.account}))
        self.enterContext(patch.object(profiles, "mailbox_addresses", return_value=()))
        self.enterContext(patch.object(imap_account, "configured",
                                       side_effect=lambda: profiles.active in ("personal", "google")))
        self.enterContext(patch.object(imap_account, "load", side_effect=self.imap_identity))
        self.enterContext(patch.object(mail_cli, "open_session", side_effect=AssertionError("unexpected Hx")))
        self.enterContext(patch.object(mail_cli, "imap_command", side_effect=AssertionError("unexpected IMAP")))

    @staticmethod
    def imap_identity():
        digit = "a" if profiles.active == "personal" else "b"
        return {"identity": "imap-account:" + digit * 32, "email": "local@example.test"}

    def cli(self, *args, account="default", source="", structured=True, options=()):
        argv = ["baton", "--account", account, *options]
        if structured:
            argv.append("--json")
        argv.extend(["writing-style", *args])
        stream = source if hasattr(source, "read") else StringIO(source)
        with patch("sys.argv", argv), patch("sys.stdin", stream), redirect_stdout(StringIO()) as out:
            mail_cli.main()
        if not structured:
            return out.getvalue()
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["account"], account)
        self.assertEqual(payload["source"], "local")
        return payload["result"]

    def test_file_toggle_and_partial_updates(self):
        guide = "## Opening\nUse short sentences. Say café."
        path = self.root / "guide.md"
        path.write_text(guide, encoding="utf-8-sig")
        self.assertEqual(self.cli("show"), {})
        result = self.cli("set", "--file", str(path), "--summary", "Direct", "--preferred-format", "html",
                          "--disable")
        self.assertNotIn("guide", result)
        self.assertFalse(result["enabled"])
        self.assertTrue(self.cli("enable")["enabled"])
        self.cli("set", "--preferred-format", "plain")
        self.assertFalse(self.cli("disable")["enabled"])
        saved = self.cli("show", options=("--offline",))
        self.assertEqual(saved["guide"], guide)
        self.assertEqual(saved["summary"], "Direct")
        self.assertEqual(saved["preferred_format"], "plain")
        self.assertFalse(saved["enabled"])
        self.cli("set", "--enable", "--summary", "")
        saved = self.cli("show")
        self.assertTrue(saved["enabled"])
        self.assertFalse(saved.get("summary"))
        self.assertEqual(saved["guide"], guide)
        self.assertEqual(self.cli("clear"), {})
        self.assertIn("No writing style", self.cli("show", structured=False))

    def test_identity_and_profile_isolation(self):
        for name in ("default", "work", "personal", "google"):
            self.assertEqual(self.cli("show", account=name), {})
            self.cli("set", "--file", "-", account=name, source=f"Guide for {name}")
        self.cli("clear", account="personal")
        self.assertEqual(self.cli("show", account="personal"), {})
        for name in ("default", "work", "google"):
            self.assertEqual(self.cli("show", account=name)["guide"], f"Guide for {name}")
        self.account = "replacement-exchange-login"
        self.assertEqual(self.cli("show", account="work"), {})

    def test_pipe_and_human_output(self):
        with TextIOWrapper(BytesIO("Friendly ☕".encode()), encoding="ascii") as stream:
            message = self.cli("set", "--file", "-", source=stream, structured=False)
        self.assertIn("enabled", message)
        self.assertNotIn("Friendly", message)
        self.assertIn("Friendly ☕", self.cli("show", structured=False))
        self.assertEqual(self.cli("show")["preferred_format"], "markdown")

    def test_failures_preserve_existing_guide(self):
        for args in (("set",), ("set", "--summary", "Only metadata"), ("enable",)):
            with self.subTest(args=args), self.assertRaises(MailError):
                self.cli(*args)
        original = "é" * 65536
        self.cli("set", "--file", "-", "--summary", "a"*500, source=original)
        bad = self.root / "invalid.txt"
        bad.write_bytes(b"\xff")
        for args, data in ((("set", "--file", "-"), original+"x"),
                           (("set", "--file", "-"), "   "),
                           (("set", "--summary", "a"*501), ""),
                           (("set", "--file", str(bad)), ""),
                           (("set", "--file", str(self.root / "missing.md")), "")):
            with self.subTest(args=args), self.assertRaises(MailError):
                self.cli(*args, source=data)
        self.assertEqual(self.cli("show")["guide"], original)

    def test_invalid_modes_and_conflicting_toggles(self):
        with self.assertRaises(MailError) as exc:
            self.cli("show", options=("--hx",))
        self.assertEqual(exc.exception.code, "invalid_mode")
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            self.cli("set", "--enable", "--disable")
