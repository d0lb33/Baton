"""Exercise renames, bad metadata and API outages without public requests."""
import json
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

import requests

from exchange_mail import desktop_update, github_release as github


class RepositoryIdentity(unittest.TestCase):
    info = dict(id=1497990902, owner=dict(id=18106388), full_name="d0lb33/baton")

    def test_numeric_lookup(self):
        with patch("requests.Session") as factory:
            http = factory.return_value.__enter__.return_value
            response = http.get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [json.dumps(self.info).encode()]
            self.assertEqual(desktop_update.release_root(), "https://github.com/d0lb33/baton/releases")
            self.assertIs(http.trust_env, False)
            http.get.assert_called_once_with("https://api.github.com/repositories/1497990902",
                                             timeout=(3, 5), allow_redirects=False, stream=True)
            for status, body in [(301, b"{}"), (200, b"x" * 65537), (200, b"{}")]:
                response.status_code = status
                response.iter_content.return_value = [body]
                with self.assertRaises(ValueError):
                    desktop_update.release_root()

    def test_identity_mismatch_and_untrusted_names(self):
        for data in (None, {}, dict(self.info, id=11), dict(self.info,owner=dict(id=3)),
                     dict(self.info,owner=None), dict(self.info,full_name="other/baton")):
            with self.assertRaises(ValueError):
                github.identity(data)
        for name in ("https://example.org", "d0lb33/..", "d0lb33/baton#x", "d0lb33/baton?test",
                     "d0lb33/baton/extra", "d0lb33/baton\n", "d0lb33/%2e%2e", None):
            with self.assertRaises(ValueError):
                github.slug(name)

    def test_web_fallback_only_for_rate_limited_signed_updates(self):
        response = requests.Response()
        with patch.object(github, "resolve", side_effect=requests.HTTPError(response=response)):
            for response.status_code in (403, 429):
                self.assertEqual(desktop_update.release_root(), "https://github.com/d0lb33/exchange-mail-mcp/releases")
            response.status_code = 404
            with self.assertRaises(requests.HTTPError):
                desktop_update.release_root()

    def test_hosted_publisher_uses_current_name(self):
        context = dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="d0lb33/baton",
                       GITHUB_REPOSITORY_ID="1497990902", GITHUB_REPOSITORY_OWNER_ID="18106388")
        with patch.dict(os.environ, context):
            root = Path(__file__).resolve().parents[1]
            self.assertEqual(runpy.run_path(str(root/".github/publish.py"))["REPO"], "d0lb33/baton")
            os.environ["GITHUB_REPOSITORY_ID"] = "999"
            with self.assertRaises(ValueError):
                github.build_repository()
