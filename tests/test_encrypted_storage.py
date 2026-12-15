"""Use only disposable keys and synthetic application data."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import auth, cache, credentials, MailError, storage
from hx_live import directory
from test_mail import isolated_keychain


class EncryptedStorage(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.keys = isolated_keychain(self)
        guard = patch.multiple(auth, STATE=self.path, SESSION=self.path / "session.json")
        guard.start()
        self.addCleanup(guard.stop)

    def test_encrypted_databases_search_and_provider_data(self):
        with closing(cache.connect(self.path)) as db, db:
            self.assertTrue(db.execute("PRAGMA cipher_version").fetchone()[0])
            self.assertEqual(db.execute("PRAGMA temp_store").fetchone()[0], 2)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO messages(account,remote_id,summary) VALUES(?,?,?)",
                       ("account", "remote", '{"subject":"confidentialsubject"}'))
            db.execute("INSERT INTO files VALUES(1,'doc',?)", (b"cached-private-attachment",))
            db.commit()
            with closing(cache.connect(self.path)) as other:
                self.assertEqual(other.execute("SELECT count(*) FROM mail_trigrams WHERE mail_trigrams "
                                               "MATCH 'confidentialsubject'").fetchone()[0], 1)
            refs = directory.References("example")
            refs.save_folder(b"private-folder", {"folder_id": directory.hx._folder_id(b"private-folder"),
                                                 "display_name": "sensitive-folder"})
            self.assertTrue(refs.named_folders())
            for path in self.path.iterdir():
                data = path.read_bytes()
                for value in [b"confidentialsubject", b"cached-private-attachment", b"sensitive-folder"]:
                    self.assertNotIn(value, data)
        for path in (self.path / "mail.sqlite3", refs.path):
            with closing(sqlite3.connect(path)) as plain, self.assertRaises(sqlite3.DatabaseError):
                plain.execute("SELECT count(*) FROM sqlite_master").fetchone()

    def test_plaintext_denied_and_missing_key_never_regenerated(self):
        path = self.path / "mail.sqlite3"
        with closing(sqlite3.connect(path)) as plain:
            plain.execute("CREATE TABLE sample(id)")
        previous = path.read_bytes()
        with self.assertRaises(MailError) as error:
            cache.connect(self.path)
        self.assertEqual(error.exception.code, "plaintext_cache")
        self.assertEqual(path.read_bytes(), previous)
        self.assertFalse(self.keys)
        fresh = self.path / "new"
        cache.connect(fresh).close()
        self.keys.clear()
        with self.assertRaises(MailError) as error:
            cache.connect(fresh)
        self.assertEqual(error.exception.code, "cache_key_unavailable")
        self.assertFalse(self.keys)

    def test_metadata_keys_are_distinct_and_tampering_fails(self):
        auth._save({"account": "synthetic"})
        path = self.path / "hx_live_folders.json"
        storage.write_json(path, {"private": "folder-secret"})
        self.assertNotEqual(self.keys[self.path], self.keys[(self.path, "cache")])
        self.assertNotIn(b"folder-secret", path.read_bytes())
        self.assertEqual(storage.read_json(path)["private"], "folder-secret")
        other = self.path / "sync-status.json"
        other.write_bytes(path.read_bytes())
        with self.assertRaises(MailError):
            storage.read_json(other)
        with patch.object(credentials, "_store", side_effect=OSError("locked")), self.assertRaises(MailError):
            cache.connect(self.path)
        self.assertFalse((self.path / "mail.sqlite3").exists())
