import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from capture import osa_schema as osa


class OsaSchemaTests(unittest.TestCase):
    def test_redaction_and_aggregation(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            log = directory / "OutlookServiceApiLogs_private"
            log.mkdir()
            for n in range(2):
                (log / f"private{n}.xml.gz").write_bytes(gzip.compress(
                    f'<GetMessage xmlns="secret"><Header account="private"><Subject>secret {n}</Subject>'
                    '<Address>a@example.org</Address></Header></GetMessage>'.encode()))
            for n, invalid in enumerate((b"<Credentials/>", b"<Header><Login/></Header>",
                                          b"<!DOCTYPE Header><Header/>", b"<Header>")):
                (log / str(n)).write_bytes(gzip.compress(invalid))
            (directory / "other").write_bytes(gzip.compress(b"<Private/>"))
            result = osa.collect(directory)
            self.assertEqual(result["counts"]["skipped"], 4)
            self.assertEqual(result["roots"], {"GetMessage": 2})
            self.assertEqual(result["shapes"], [{"count": 2, "elements": [
                (0, "GetMessage"), (1, "Header"), (2, "Subject"), (2, "Address")]}])
            for word in ("private", "secret", "@", "credentials"):
                self.assertNotIn(word, json.dumps(result).lower())

    def test_bound_tree_depth_and_size(self):
        for doc in (b"<x>"*65+b"</x>"*65, b"<x>"+b"<z/>"*8192+b"</x>"):
            with self.assertRaises(ValueError):
                osa.shape(doc)
        with patch.object(osa, "MAX_BYTES", 4), self.assertRaises(ValueError):
            osa.shape(b"<Hello/>")
