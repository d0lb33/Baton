"""Signatures stay local to the selected profile and mailbox."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mail_cli
from exchange_mail import MailError, auth, compose, hx, profiles, signatures
from test_mail import isolated_keychain


class Signatures(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.enterContext(patch.object(auth, "STATE", self.path))
        self.enterContext(patch("exchange_mail.managed.current", return_value=("example", "sam@example.org")))

    def cli(self, *args, source=""):
        with patch("sys.stdin", StringIO(source)), redirect_stdout(StringIO()) as out:
            mail_cli.run(mail_cli.cli().parse_args(["signature", *args]))
        return out.getvalue()

    def test_cli_defaults_and_isolation(self):
        self.cli("set", "--for", "both", "--file", "-", source="**Sam Example**")
        self.cli("set", "--for", "reply", "--file", "-", source="Sam")
        self.assertIn("<strong>Sam Example</strong>", self.cli("show", "--for", "new", "--html"))
        self.assertNotIn("Sam Example", self.cli("show", "--for", "reply"))
        self.assertNotIn(b"Sam Example", signatures._path("example").read_bytes())
        self.assertIsNone(signatures.select("other", "auto"))
        with profiles.select("other"):
            self.assertIsNone(signatures.select("example", "auto"))
        self.assertEqual(signatures.select("example", "auto", reply=True).text, "Sam")
        self.assertEqual(signatures.select("example", "new", reply=True).text, "Sam Example")
        self.assertIsNone(signatures.select("example", "none"))
        self.cli("clear", "--for", "reply")
        self.assertIsNone(signatures.select("example", "auto", reply=True))
        with self.assertRaises(MailError):
            signatures.select("example", "reply")
        self.assertEqual(signatures.select("example", "auto").text, "Sam Example")
        self.cli("clear", "--for", "both")
        self.assertEqual(signatures.load("example"), {})

    def test_logo_links_and_draft_readback(self):
        source = "**Sam**\nExample, Inc.\n[Contact](mailto:sam@example.org) | [Site](https://example.org)"
        footer = signatures.render("new", markdown=source, logo_url="https://example.org/logo.png",
                                   logo_alt='My "Logo"', logo_width=42, logo_link="https://example.org")
        self.assertIn('width="42"', footer.html)
        self.assertIn('alt="My &quot;Logo&quot;', footer.html)
        for fmt in ("plain", "markdown"):
            prepared = hx.prepare_draft("Title", "Hello", signature=footer, body_format=fmt)
            self.assertEqual(prepared.text, "Hello\n\n\nSam\nExample, Inc.\nContact | Site")
            html = prepared.markdown_html
            self.assertTrue(prepared.matches({"html": html}, {"body": prepared.text}))
            modified = html.replace("logo.png", "other.png")
            self.assertFalse(prepared.matches({"html": modified}, {"body": prepared.text}))
            self.assertIn("https://example.org/logo.png", signatures.review(html, footer))
            for unsafe in (modified, html.replace("Hello", '<a href="https://elsewhere.org">Hello</a>')):
                with self.assertRaises(MailError):
                    signatures.review(unsafe, footer)
        self.assertEqual(footer.strip_copy("Hello\n\n" + source), "Hello")
        with self.assertRaises(MailError):
            hx.prepare_draft("Title", "   ", body_format="markdown", signature=footer)

    def test_validation_keeps_previous_value(self):
        signatures.change("example", "both", {"markdown": "Initial"})
        for bad in (dict(logo_url="file:///tmp/x"), dict(logo_url="https://secret@example.org/x"),
                    dict(logo_url="https://example.org/x", logo_link="javascript:x"),
                    dict(logo_url="https://example.org/x", logo_width=0),
                    dict(markdown="![image](https://example.org)"), dict(markdown=" "),
                    dict(markdown=compose.DIVIDER)):
            with self.subTest(bad=bad), self.assertRaises(MailError):
                signatures.change("example", "both", {"markdown": "Updated", **bad})
        self.assertEqual(signatures.select("example", "new").text, "Initial")
        self.assertNotIn("<img", signatures.render("new", markdown="<img src=x>").html)

    def test_edit_selection_and_changed_config(self):
        signatures.change("example", "reply", {"markdown": "Sam"})
        footer = signatures.select("example", "reply")
        html = compose.render("First", signature=footer)
        self.assertEqual(signatures.select("example", "auto", editing=html), footer)
        self.assertIsNone(signatures.select("example", "auto", editing=compose.render("Unsigned")))
        signatures.change("example", "reply", {"markdown": "New name"})
        with self.assertRaises(MailError) as err:
            signatures.select("example", "auto", editing=html)
        self.assertEqual(err.exception.code, "draft_conflict")
        self.assertIsNone(signatures.select("example", "none", editing=html))

    def test_edit_can_switch_or_omit_a_copied_footer_without_changing_history(self):
        signatures.change("example", "new", {"markdown": "Sam Example"})
        signatures.change("example", "reply", {"markdown": "Sam"})
        footer = signatures.select("example", "new")
        history = compose.SEPARATOR + "Subject: A\n\nSam Example"
        html = compose.render("First" + history, signature=footer)
        for choice in ("reply", "none"):
            selected, source = signatures.edit("example", choice, html, "Revised\n\nSam Example" + history)
            self.assertEqual(source, "Revised" + history)
            self.assertEqual(selected.slot if selected else "none", choice)

    def test_embedded_image_is_verified_and_reused(self):
        from unittest.mock import Mock
        from exchange_mail.hx_client import HxClient
        from exchange_mail.cache import connect
        from test_hx import element, binary, text, transfer
        from test_hx_client import scalars
        from test_hx_session import Peer
        from test_hx_writes import item, number
        from test_managed import PNG
        db = connect(self.path)
        self.addCleanup(db.close)
        peer = Mock()
        client = HxClient(db, "example", peer, Peer.options)
        footer = signatures.render("new", markdown="Sam", logo_png=PNG)
        prepared = hx.prepare_draft("Mail", "Body", signature=footer)
        html = prepared.markdown_html
        self.assertIn("cid:" + footer.content_id, html)
        self.assertEqual(signatures.replaced_logo(html, None), footer.content_id)
        self.assertIsNone(signatures.replaced_logo(html, footer))
        self.assertIsNone(signatures.replaced_logo(html + html, None))
        empty = item().replace(text("<pre>Body</pre>"), b"\x03" + html.encode() + b"\0")
        meta = element(0, 35, element(21, 27, binary(b"att")) + element(0, 36, text(footer.filename))
                       + number(3, 35, len(footer.png)) + number(0, 38, 1)
                       + element(0, 39, text(footer.content_id)))
        after = empty[:-3] + meta + empty[-3:]
        added = hx.HEADER + element(0, 34, element(21, 27, binary(b"att")))
        download = transfer(0, footer.png, total=len(footer.png))
        peer.side_effect = [empty, added, after, download, after, download]
        for _ in range(2):
            _, saved = client._saved_content(b"test-item", prepared, footer)
            self.assertTrue(saved["attachments"][0]["inline"])
        self.assertEqual(peer.call_count, 6)
        upload = dict(scalars(peer.call_args_list[1].args[0]))
        self.assertEqual(upload["0.34/0.35/0.38"], 1)
        self.assertEqual(upload["0.34/0.35/0.39"], footer.content_id)
        self.assertEqual(upload["0.34/0.35/0.37"], footer.png)
        peer.side_effect = [after, transfer(0, b"wrong!")]
        with self.assertRaises(MailError):
            client._saved_content(b"test-item", prepared, footer)
