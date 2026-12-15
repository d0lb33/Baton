"""Delegated Hx login and persistent cache tests with isolated state."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import MailError, auth
from exchange_mail.cache import Mailbox, HX_SNAPSHOT, connect, hx_account
from mail_cli import clean, save


def database_text(db):
    """Inspect decrypted synthetic rows including blobs without requiring iterdump."""
    rows = []
    for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        table = name.replace('"', '""')
        rows.extend(str(tuple(row)) for row in db.execute(f'SELECT * FROM "{table}"'))
    return "\n".join(rows)


def isolated_keychain(case):
    from exchange_mail import credentials
    from msal_extensions.persistence import PersistenceNotFound
    from unittest.mock import Mock

    keys = {}
    def store(root, purpose="login"):
        root = root if purpose == "login" else (root, purpose)
        def load():
            if root not in keys:
                raise PersistenceNotFound()
            return keys[root]
        backend = Mock()
        backend.load.side_effect = load
        backend.save.side_effect = lambda key: keys.__setitem__(root, key)
        return backend

    guard = patch.object(credentials, "_store", side_effect=store)
    guard.start()
    case.addCleanup(guard.stop)
    return keys


class LoginTests(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)

    @patch("msal.PublicClientApplication")
    def test_device_setup_uses_hx_scope_and_preserves_saved_application(self, app):
        instance = app.return_value
        instance.get_accounts.return_value = [{"home_account_id": "test-account"}]
        flow = {"user_code": "example", "message": "test device flow"}
        instance.initiate_device_flow.return_value = flow
        instance.acquire_token_by_device_flow.return_value = {"access_token": "fixture"}
        with TemporaryDirectory() as directory, patch.object(auth, "STATE", Path(directory)), \
                patch.object(auth, "SESSION", Path(directory) / "session.json"), patch("sys.stderr"):
            client_id = "00000000-0000-4000-8000-000000000001"
            auth.login(client_id, device=True)
            auth.login(device=True)
            self.assertEqual(auth.session()["client_id"], client_id)
            self.assertEqual(auth.session()["scopes"], auth.HX_SCOPE)
            instance.initiate_device_flow.assert_called_with(auth.HX_SCOPE)
            instance.acquire_token_by_device_flow.assert_called_with(flow, timeout=180)
            instance.acquire_token_interactive.assert_not_called()

    @patch("msal.PublicClientApplication")
    def test_non_hx_cache_cannot_be_silently_reused(self, app):
        for scopes in (None, ["legacy"]):
            with self.assertRaises(auth.LoginRequired):
                auth._token({"scopes": scopes})
        app.assert_not_called()

    @patch("msal.PublicClientApplication")
    def test_interactive_then_silent(self, app):
        instance = app.return_value
        instance.get_accounts.return_value = [{"home_account_id": "me"}]
        instance.acquire_token_interactive.return_value = {"access_token": "a"}
        instance.acquire_token_silent_with_error.return_value = {"access_token": "b"}
        with TemporaryDirectory() as directory, patch.object(auth, "STATE", Path(directory)), \
                patch.object(auth, "SESSION", Path(directory) / "session.json"):
            auth.login("12345678-1234-1234-1234-123456789012")
            auth.login()
            self.assertEqual(auth.SESSION.stat().st_mode & 0o777, 0o600)
            self.assertEqual(auth.session()["account"], "me")
            self.assertEqual(auth.session()["scopes"], auth.HX_SCOPE)
            self.assertEqual(auth._token(auth.session(), force_refresh=True), "b")
            self.assertTrue(instance.acquire_token_silent_with_error.call_args.kwargs["force_refresh"])
            instance.acquire_token_silent_with_error.return_value = {"error": "interaction_required"}
            with self.assertRaises(auth.LoginRequired):
                auth._token(auth.session())
            self.assertEqual(instance.acquire_token_interactive.call_count, 2)


class StorageTests(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.box = Mailbox(self.db, hx_account("example"))
        self.message = {"id": "message", "change_key": "v1", "subject": "hello", "folder_id": "folder",
                        "body": "cached body", "attachments": [{"id": "file", "name": "note.txt"}]}
        with self.db:
            self.local = self.box._store("inbox", self.message, full=True)
            self.box._save_file(self.local, "file", b"hello")

    def test_cache_survives_reopen(self):
        db = connect(self.path)
        self.addCleanup(db.close)
        offline = Mailbox(db, self.box.account)
        self.assertEqual(offline.read(self.local)["body"], "cached body")
        self.assertEqual(offline.download(self.local, "file"), b"hello")
        self.assertEqual((self.path / "mail.sqlite3").stat().st_mode & 0o777, 0o600)

    def test_summary_preserves_local_id_and_hides_stale_content(self):
        with self.db:
            local = self.box._store("inbox", {"id": "message", "change_key": "v2"})
        self.assertEqual(local, self.local)
        self.assertNotIn("body", self.box.read(local))
        with self.assertRaises(MailError):
            self.box.download(local, "file")

    def test_account_isolation(self):
        for account in (hx_account("other"), HX_SNAPSHOT):
            box = Mailbox(self.db, account)
            self.assertEqual(box.list_messages("inbox", 10), [])
            with self.assertRaises(MailError):
                box.read(self.local)
            with self.assertRaises(MailError):
                box.download(self.local, "file")
        with self.assertRaises(MailError):
            self.box.import_snapshot(None)

    def test_existing_non_hx_rows_are_preserved_and_isolated(self):
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS pages (account TEXT)")
            self.db.execute("INSERT INTO pages (account) VALUES ('legacy')")
            prior = Mailbox(self.db, "legacy")._store("inbox", self.message, full=True)
        other = connect(self.path)
        self.addCleanup(other.close)
        self.assertEqual(other.execute("SELECT account FROM pages").fetchone()[0], "legacy")
        self.assertEqual(other.execute("SELECT account FROM messages WHERE id=?", (prior,)).fetchone()[0], "legacy")
        with self.assertRaises(MailError):
            Mailbox(other, self.box.account).read(prior)

    def test_save_safely(self):
        name = save(self.path, "../..\\evil.txt", b"ok")
        self.assertEqual(Path(name), self.path / "evil.txt")
        self.assertEqual(Path(name).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(MailError):
            save(self.path, "evil.txt", b"oops")
        self.assertEqual(Path(name).read_bytes(), b"ok")
        self.assertNotIn("\x1b", clean("\x1b[31m"))


if __name__ == "__main__":
    unittest.main()
