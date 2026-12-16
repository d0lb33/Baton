"""Formatted mail uses the ordinary SaveDraft path and fresh HTML readback."""
import unittest

import mail_cli
from exchange_mail import MailError, compose, hx, hx_wire
from test_hx_client import scalars


class MarkdownTests(unittest.TestCase):
    def test_cli_formats_and_snapshot(self):
        for args in (["draft", "--subject", "Example"], ["reply", "12", "--all"],
                     ["edit-draft", "12", "--subject", "New", "--expected-subject", "Old", "--expected-body", "Old"]):
            for flag in ([], ["--markdown"], ["--body-format", "markdown"]):
                parsed = mail_cli.cli().parse_args([*args, *flag, "--body", "**Hello**"])
                self.assertEqual(parsed.body_format, "markdown" if flag else "plain")
        html = dict(scalars(hx.draft_content("Test", "**Hello**", body_format="markdown")))["2.11/0.37"]
        self.assertIn("<strong>Hello</strong>", html)
        self.assertIn("**Hello**", compose.render("**Hello**"))

    def test_markdown_wire_and_visible_text(self):
        source = ("## Status\n\nHi **Sam** & *team*,\nThis is `code`.\n\n"
                  "- One\n- Two\n\n3. Three\n4. Four\n\n"
                  "| Phase | Owner |\n|---|---|\n| Review | Zoë |\n\n"
                  "> [Details](https://example.org/a?b=1&c=2)\n\n```py\nprint('<script>')\n```")
        draft = hx.prepare_draft("Summary", source, body_format="markdown")
        html = dict(scalars(hx_wire.draft("Summary", source, body_format="markdown")))["2.6/2.11/0.37"]
        self.assertEqual(draft.markdown_html, html)
        for marker in ('<h2 ', '<strong>Sam</strong>', '<em>team</em>', '<br>', '<code ', '<ul ',
                       'start="3"', '<table ', '<blockquote ', '<pre ', 'Aptos', '&lt;script&gt;',
                       'href="https://example.org/a?b=1&amp;c=2"'):
            self.assertIn(marker, html)
        self.assertIn("Status\nHi Sam & team,\nThis is code.\nOne\nTwo\nThree\nFour\nPhase\tOwner\nReview\tZoë", draft.text)
        self.assertNotIn("**", draft.text)

    def test_unsafe_markup_never_becomes_active(self):
        source = '<script>alert(1)</script> <img src="https://example.org/t"> [bad](javascript:alert(1))'
        html = compose.render(source, body_format="markdown")
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("href=", html)
        for md in ("[local](/relative)", "![image](https://example.org/t)", "[bad](https://u@example.org)",
                   "[bad](//example.org)", "[hidden]: https://example.org", "   "):
            with self.subTest(md=md), self.assertRaises(MailError):
                hx.prepare_draft("Test", md, body_format="markdown")
        with self.assertRaises(MailError):
            hx.prepare_draft("Test", "text", body_format="html")

    def test_markdown_quote_mismatch(self):
        with self.assertRaises(MailError) as exc:
            hx.prepare_draft("Test", "**Yes**" + compose.SEPARATOR + "Subject: Test\n\nA",
                             body_format="markdown", original_html="<p>B</p>")
        self.assertEqual(exc.exception.code, "quote_mismatch")

    def test_exchange_html_normalization_keeps_meaningful_checks(self):
        prepared = hx.prepare_draft("Test", "[**Link**](https://example.org/)", body_format="markdown")
        html = prepared.markdown_html.replace("<html>", '<html><head>\r\n<meta http-equiv="Content-Type" '
                                               'content="text/html; charset=utf-8"></head>')
        html = html.replace('style="color:#0563c1;text-decoration:underline" href="https://example.org/"',
                            'href="https://example.org/" style="color:#0563c1; text-decoration:underline"')
        msg = {"body": "Link"}
        self.assertTrue(prepared.matches({"html": html}, msg))
        for replacement in (html.replace("example.org", "example.net"), html.replace("strong", "em"),
                            html.replace("#0563c1", "white"), html.replace("<body ", '<body hidden="true" ')):
            self.assertFalse(prepared.matches({"html": replacement}, msg))
        self.assertFalse(prepared.matches({"html": html}, {"body": "Changed"}))

    def test_only_nonbreaking_spaces_in_quoted_history_are_interchangeable(self):
        original = "A B" + compose.SEPARATOR + "Subject: Test\n\nTwo\xa0\xa0spaces"
        self.assertTrue(compose.same_edit_text(original, original.replace("\xa0", " ")))
        for change in (original.replace("A B", "A\xa0B"), original.replace("\xa0\xa0", " "),
                       original.replace("Test", "Other"), original.replace("Two", "One")):
            self.assertFalse(compose.same_edit_text(original, change))
