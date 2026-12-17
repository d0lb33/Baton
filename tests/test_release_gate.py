"""The release shortcut must not dispatch an ambiguous or stale version."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

release = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/release"))["main"]


INFO = '{"id":1497990902,"owner":{"id":18106388},"full_name":"d0lb33/renamed"}'


class ReleaseGate(unittest.TestCase):
    def test_publish_annotated_beta(self):
        tag = "v1.1.0b6"
        sha = "a" * 40
        refs = f"other refs/tags/{tag}\n{sha} refs/tags/{tag}^{{}}\n{sha} refs/heads/main\n"
        with patch("sys.argv", ["release", "publish", tag]), patch("builtins.print"), \
                patch("subprocess.check_output", side_effect=[INFO, refs, sha]), patch("subprocess.run") as submit:
            release()
            self.assertIn("d0lb33/renamed", submit.call_args.args[0])
            self.assertIn("mode=publish", submit.call_args.args[0])
            self.assertIn("revision=" + sha, submit.call_args.args[0])

    def test_historical_check(self):
        with patch("sys.argv", ["release", "check", "v1.0.0"]), patch("builtins.print"), \
                patch("subprocess.check_output", side_effect=[INFO, "a refs/tags/v1.0.0\nb refs/heads/main"]), \
                patch("subprocess.run") as submit:
            release()
            self.assertIn("mode=check", submit.call_args.args[0])

    def test_reject_before_dispatch(self):
        for tag, output in [("main", []), ("v1.0.0b0", []), ("v1.0.0", ["a refs/heads/main"]),
                            ("v1.0.0", ["a refs/tags/v1.0.0\nb refs/heads/main"]),
                            ("v1.0.0", ["a refs/tags/v1.0.0\na refs/heads/main", "b"])]:
            with self.subTest(tag=tag), patch("sys.argv", ["release", "publish", tag]), \
                    patch("subprocess.check_output", side_effect=[INFO, *output]), patch("sys.stderr"), \
                    patch("subprocess.run") as submit:
                with self.assertRaises(SystemExit):
                    release()
                submit.assert_not_called()
