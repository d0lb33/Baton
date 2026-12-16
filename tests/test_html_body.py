"""Authored HTML is validated separately from quoted mail and generated signatures."""
import unittest

import mail_cli
from exchange_mail import MailError, compose, hx, send_confirmation, signatures
from test_hx_client import scalars


class HtmlBodyTests(unittest.TestCase):
    def test_html_cli_flags_and_preview(self):
        for args in (["draft", "--subject", "Test"], ["reply", "2", "--all"],
                     ["edit-draft", "3", "--subject", "Changed", "--expected-subject", "Test",
                      "--expected-body", "Old"]):
            for flag in (["--html"], ["--body-format", "html"]):
                parsed = mail_cli.cli().parse_args([*args, *flag, "--body", "<b>Test</b>"])
                self.assertEqual(parsed.body_format, "html")
        source = '<p style="color: #461d7c; background-color: #fdd023">Test</p>'
        preview = dict(scalars(hx.draft_content("Test", source, body_format="html")))["2.11/0.37"]
        self.assertIn('style="color:#461d7c;background-color:#fdd023"', preview)
        self.assertNotIn("<p style=", compose.render(source))

    def test_colors_table_images_and_review(self):
        body = ('<h2 style="font-family:Georgia,serif;color:rgb(65,25,88);font-size:18pt">Report</h2>'
                '<table width="100%" cellpadding="4" style="border-collapse:collapse">'
                '<thead><tr><th>Team</th><th>Result</th></tr></thead>'
                '<tbody><tr><td>One</td><td bgcolor="#eeeeee"><mark>Done</mark></td></tr></tbody></table>'
                '<p><a href="https://example.org/?a=1&amp;b=2" style="color:white;background:#461d7c;'
                'display:inline-block;border-radius:4px;padding:8px 12px">Details</a></p>'
                '<img src="https://example.org/chart.png" alt="Test chart" width="200"/>')
        draft = hx.prepare_draft("Test", body, body_format="html")
        self.assertIn("Team\tResult\nOne\tDone", draft.text)
        self.assertIn("color:rgb(65,25,88)", draft.formatted_html)
        self.assertNotIn("style=", draft.text)
        details = send_confirmation.saved_details({"html": draft.formatted_html}, {})
        self.assertIn("Link: https://example.org/?a=1&b=2", details)
        self.assertIn("Image: https://example.org/chart.png", details)
        self.assertFalse(draft.matches({"html": draft.formatted_html.replace("#461d7c", "blue")}, {"body": draft.text}))

    def test_headerless_table_text_has_cell_boundaries(self):
        body = "<table><tr><td>Price</td><td>$10</td></tr></table>"
        self.assertEqual(hx.prepare_draft("Test", body, body_format="html").text, "Price $10")

    def test_footer_and_quote_are_separate(self):
        footer = signatures.render("reply", markdown="**Example**")
        body = '<p><font color="red">Hi</font></p>' + compose.SEPARATOR + "Subject: Hello\n\nOriginal"
        draft = hx.prepare_draft("Test", body, body_format="html", signature=footer,
                                 original_html='<p style="color:blue">Original</p>')
        self.assertIn('color="red"', draft.formatted_html)
        self.assertNotIn("color:blue", draft.formatted_html)
        self.assertLess(draft.text.index("Hi"), draft.text.index("Example"))
        self.assertLess(draft.text.index("Example"), draft.text.index("Original"))

    def test_no_active_content_unsafe_urls_hidden_css_or_signature_spoofing(self):
        for source in ('<script>alert(1)</script>', '<b onclick="x">Y</b>', '<form>Y</form>', '<svg>Y</svg>',
                       '<a href="jav&#97;script:alert(1)">Link</a>', '<a href="file:///x">File</a>',
                       '<a href="https://user@example.org">Link</a>', '<img src="https://example.org/">',
                       '<img src="data:image/png;base64,AAAA" alt="test">Text', '<p id="hx-reply-divider">Y</p>',
                       '<span style="color:red" style="color:blue">x</span>', '<div>Open', '<b>x</i>',
                       '<div><style>body{color:red}</style></div>', '<p></p>', '<p><!--secret-->x</p>',
                       '', '<div>' * 49 + 'Deep' + '</div>' * 49):
            with self.subTest(source=source), self.assertRaises(MailError):
                hx.prepare_draft("Test", source, body_format="html")
        for style in ("background:url(https://example.org/)", "background-image:url(x)", "display:none",
                      "font-size:0px", "opacity:0", "position:absolute", "color:expression(alert(1))",
                      "width:exp/**/ression(x)", r"background:u\72l(x)", "color:red;behavior:url(test)"):
            with self.subTest(style=style), self.assertRaises(MailError):
                hx.prepare_draft("Test", f'<p style="{style}">Text</p>', body_format="html")
