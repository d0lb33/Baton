"""Unsent reply drafts use a specific parent, even with multiple messages in a thread."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_cli
from exchange_mail import MailError, compose, drafts, hx, hx_wire
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from test_hx import element, binary, text, document, transfer
from test_hx_client import ack, draft, scalars
from test_hx_session import Peer
from test_hx_writes import number

ME = "me@example.org"
SENDER = "author@example.org"
GROUP = "list@example.org"
SECOND = "colleague@example.org"
COPY = "copied@example.org"
HIDDEN = "hidden@example.org"


def message(key=b"original", *, saved=False, thread=b"thread", subject="Re: Update", body="Original", index=None,
            to=(ME, SECOND), cc=(COPY, SECOND.upper()), bcc=(HIDDEN,), reply_to=(GROUP,), extra=b"", file=False):
    parent = b"drafts-key" if saved else b"inbox"
    ref = element(21, 27, binary(key))
    header = (ref + element(1, 21, element(21, 27, binary(parent)) + number(0, 8, 2 if saved else 1))
              + element(0, 51, text(subject)) + element(21, 39, binary(thread)))
    if index:
        header += element(64, 15, binary(index)) + element(21, 40, binary(b"branch"))
    data = ref + number(2, 58, int(saved)) + number(1, 51, 0)
    for page, tag, values in [(2,55,[SENDER]), (2,56,reply_to), (1,52,to), (1,54,cc), (1,55,bcc)]:
        for value in values:
            data += element(page, tag, element(0, 58, text(value)))
    if file:
        data += element(0, 35, element(21, 27, binary(b"file")) + element(0, 36, text("test.txt"))
                        + number(3, 35, 6))
    data += element(30, 22, element(2, 29, b"\x03<pre>" + body.encode() + b"</pre>\0"))
    return document(element(18, 56, element(13, 34, header) + element(18, 57, data + extra)))


def saved(**updates):
    options = dict(saved=True, body="Thanks", to=(GROUP, SECOND), cc=(COPY,), bcc=(), reply_to=())
    return message(b"new", **dict(options, **updates))


def named_message():
    extra = b""
    for page, tag, address, name in (
            (1, 52, ME, "Mailbox Owner"), (1, 52, SECOND, "Joëlle Chan"),
            (1, 54, COPY, "Operations"), (1, 55, HIDDEN, "Private Copy"),
            (2, 56, GROUP, "Support Desk")):
        label = element(1, 35, text(name))
        target = element(0, 58, text(address))
        extra += element(page, tag, label + target if tag == 52 else target + label)
    return message(to=(), cc=(), bcc=(), reply_to=(), extra=extra)


class Replies(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = connect(self.root)
        self.addCleanup(self.db.close)
        self.peer = Mock()
        self.c = HxClient(self.db, "example", self.peer, Peer.options)
        self.c.own_addresses = [ME.upper()]
        self.local, = self.c.ingest(message())
        self.c.ingest(message(b"other"))
        self.tools = HxTools(self.c, allow_writes=True)
        self.args = dict(local_id=self.local, reply_all=True, body="Thanks", quote=False, request_id="one")

    def test_styled_quote_keeps_structure_and_escapes_input(self):
        html = ('<html><head><style>hidden</style></head><body><p style="color:red">'
                '<strong>Plan</strong></p><ul><li><a href="https://example.org/a?b=1&amp;c=2">Link</a></li>'
                '</ul><img src="cid:photo@example.org" onerror="alert(1)">'
                '<img src="https://example.org/tracker"><script>ignored</script>'
                '<a href="javascript:alert(1)">Text</a></body></html>')
        original = {"subject": "A & B", "from": "me@example.org", "body": "Plan\nLink\nText"}
        text_body = drafts.quoted_body(original, "Thanks <team>!\n\nNext line.")
        wire = hx_wire.draft("Re: A & B", text_body, parent=b"parent", original_html=html)
        rendered = dict(scalars(wire))["2.6/2.11/0.37"]
        for expected in ("Aptos", "font-size:12pt", "Thanks &lt;team&gt;!<br><br>Next line.",
                         "<hr ", "<b>From:</b>", "mail-editor-reference-message-container",
                         "<strong>Plan</strong>", 'href="https://example.org/a?b=1&amp;c=2"',
                         'src="cid:photo@example.org"'):
            self.assertIn(expected, rendered)
        for unwanted in ("<pre>", "onerror", "javascript:", "tracker", "<script", "hidden", "color:red"):
            self.assertNotIn(unwanted, rendered)
        parser = hx._Text()
        parser.feed(rendered)
        self.assertEqual("".join(parser.parts).strip(), text_body)
        with self.assertRaises(MailError):
            hx.draft_fields("Re: A & B", text_body, original_html="<div>Changed</div>")

    def test_plain_draft_and_reply_without_quote_use_normal_editor_font(self):
        for parent in (None, b"parent"):
            html = dict(scalars(hx_wire.draft("Mail", "First\r\n\r\nLast", parent=parent)))["2.6/2.11/0.37"]
            self.assertIn(compose.FONT, html)
            self.assertIn("First<br><br>Last", html)
            self.assertNotIn("reference-message", html)
            self.assertNotIn("<pre>", html)

    def test_markdown_reply_all_verifies_formatted_intro_and_preserves_literal_quote(self):
        parent = b"p" * 22
        source = message(body="**Original**", index=parent)
        original = hx.messages(source)[0]
        body = drafts.quoted_body(original, "**Thanks**")
        html = compose.render(body, body_format="markdown", original_html="<pre>**Original**</pre>")
        after = saved(body="stub", index=parent + b"child").replace(b"<pre>stub</pre>", html.encode())
        self.peer.side_effect = [source, ack(), after, source]
        args = dict(self.args, quote=True, body="**Thanks**", body_format="markdown")
        reply = self.tools.call_tool("create_reply_draft", args)["result"]
        self.assertTrue(reply["parent_verified"])
        wire = dict(scalars(self.peer.call_args_list[1].args[0]))
        self.assertEqual(wire["2.6/2.11/0.37"], html)
        self.assertIn("<strong>Thanks</strong>", html)
        self.assertIn("<pre>**Original**</pre>", html)
        self.assertEqual(wire["2.6/2.12"], 1)
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("create_reply_draft", dict(args, body_format="plain"))
        self.assertEqual(err.exception.code, "request_conflict")

    def test_html_reply_all_and_color_only_edit_keep_quote(self):
        parent = b"p" * 22
        source = message(body="**Original**", index=parent)
        original = hx.messages(source)[0]

        def formatted(intro):
            content = drafts.quoted_body(original, intro)
            html = compose.render(content, body_format="html", original_html="<pre>**Original**</pre>")
            return saved(body="stub", index=parent + b"child").replace(b"<pre>stub</pre>", html.encode())

        body = '<span style="color:#461d7c">Thanks</span>'
        revised = body.replace("#461d7c", "green")
        before, after = formatted(body), formatted(revised)
        self.peer.side_effect = [source, ack(), before, before, ack(), after]
        args = dict(self.args, quote=True, body=body, body_format="html")
        reply = self.tools.call_tool("create_reply_draft", args)["result"]
        self.assertTrue(reply["parent_verified"])
        edit = dict(local_id=reply["local_id"], expected_revision=reply["draft_revision"], preserve_quote=True,
                    expected_subject="Re: Update", subject="Re: Update", body=revised, body_format="html")
        change = self.tools.call_tool("update_draft", edit)["result"]
        self.assertEqual(change["outcome"], "updated")
        self.assertNotEqual(reply["draft_revision"], change["draft_revision"])
        wire = dict(scalars(self.peer.call_args_list[4].args[0]))["2.6/2.11/0.37"]
        self.assertIn("color:green", wire)
        self.assertIn("<pre>**Original**</pre>", wire)

    def test_format_only_edit_and_verified_noop(self):
        original = saved()
        local, = self.c.ingest(original)
        html = compose.render("**Thanks**", body_format="markdown")
        after = original.replace(b"<pre>Thanks</pre>", html.encode())
        self.peer.side_effect = [original, ack(), after, after]
        args = dict(local_id=local, expected_body="Thanks", expected_subject="Re: Update",
                    subject="Re: Update", body="**Thanks**", body_format="markdown")
        for outcome in ("updated", "unchanged"):
            self.assertEqual(self.tools.call_tool("update_draft", args)["result"]["outcome"], outcome)
        self.assertEqual(self.peer.call_count, 4)

    def test_formatting_stripped_by_server_is_unconfirmed(self):
        self.peer.side_effect = [message(), ack(), saved()]
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("create_reply_draft", dict(self.args, body="**Thanks**", body_format="markdown"))
        self.assertEqual(err.exception.code, "draft_unconfirmed")
        self.assertEqual(self.peer.call_count, 3)

    def test_quoted_edit_with_revision_or_copied_text_retains_original_signature(self):
        quote = compose.SEPARATOR + "Subject: Example\n\nA\xa0\xa0B"
        signature = '<table><tr><td>A</td><td><a href="https://example.org/">\xa0\xa0B</a></td></tr></table>'
        def formatted(intro, fmt):
            html = compose.render(intro + quote, original_html=signature, body_format=fmt)
            return saved(body="stub").replace(b"<pre>stub</pre>", html.encode())
        original = formatted("Old", "plain")
        local, = self.c.ingest(original)
        version = self.c.cache.read(local)["draft_revision"]
        args = dict(local_id=local, expected_subject="Re: Update", subject="Re: Update")
        revision = dict(args, expected_revision=version, body="**New**", body_format="markdown", preserve_quote=True)
        for bad in (args, dict(revision, expected_body="Old" + quote)):
            with self.assertRaises(MailError) as err:
                self.tools.call_tool("update_draft", bad)
            self.assertEqual(err.exception.code, "invalid_arguments")
        self.peer.assert_not_called()
        after = formatted("**New**", "markdown")
        self.peer.side_effect = [original, ack(), after, after, after, ack(), formatted("Last", "plain")]
        updated = self.tools.call_tool("update_draft", revision)["result"]
        self.assertNotEqual(updated["draft_revision"], version)
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("update_draft", dict(revision, body="**Changed**"))
        self.assertEqual(err.exception.code, "draft_conflict")
        copied = quote.replace("\xa0", " ")
        result = self.tools.call_tool("update_draft", dict(args, expected_body="New" + copied, body="Last" + copied))
        self.assertEqual(result["result"]["outcome"], "updated")
        for pos in (1, 5):
            html = dict(scalars(self.peer.call_args_list[pos].args[0]))["2.6/2.11/0.37"]
            self.assertIn(signature, html)
        self.assertEqual(self.c.cache.read(local)["body"], "Last" + quote)

    def test_server_index_proves_parent_and_detects_wrong_branch(self):
        root = b"\x01" + b"x" * 21
        parent = root + b"first"
        self.peer.side_effect = [message(index=parent), ack(), saved(index=parent + b"child")]
        result = self.tools.call_tool("create_reply_draft", self.args)["result"]
        self.assertIs(result["parent_verified"], True)
        self.assertNotIn(parent.hex(), str(self.c.cache.read(self.local)))
        # The same conversation and same depth alone cannot prove the parent.
        other, = hx.messages(saved(index=root + b"otherchild"))
        self.assertIs(drafts.parent_verified(self.c.cache.read(self.local), other), False)
        self.assertIsNone(drafts.parent_verified(self.c.cache.read(self.local), hx.messages(saved())[0]))

    def test_send_direct_reply_verifies_the_specific_parent_before_review(self):
        index = b"x" * 22
        parent = message(index=index)
        extra = number(2, 50, 0) + number(9, 27, 0)
        child = saved(to=(GROUP,), cc=(), index=index + b"child", extra=extra)
        other = saved(to=(GROUP,), cc=(), index=b"z" * 22 + b"child", extra=extra)
        self.peer.side_effect = [parent, ack(), child, parent, other, parent, child]
        result = self.c.reply(self.local, body="Thanks", request_id="reply", quote=False)
        self.c.own_addresses = (SENDER,)
        args = dict(local_id=result["local_id"], request_id="reply", parent_local_id=self.local,
                    to=GROUP, subject="Re: Update", body="Thanks")
        with patch("exchange_mail.send_confirmation.approve", return_value=False) as review:
            with self.assertRaises(MailError) as err:
                self.c.send_draft(**args)
            self.assertEqual(err.exception.code, "send_review_required")
            review.assert_not_called()
            with self.assertRaises(MailError) as err:
                self.c.send_draft(**args)
            self.assertEqual(err.exception.code, "send_cancelled")
            review.assert_called_once()

    def test_same_thread_different_parent_stops_edit_before_write(self):
        index = b"x" * 22 + b"first"
        wrong = b"x" * 22 + b"otherchild"
        local, = self.c.ingest(saved(index=wrong))
        self.peer.side_effect = [message(index=index), saved(index=wrong)]
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("update_draft", dict(local_id=local, parent_local_id=self.local,
                                expected_subject="Re: Update", subject="Re: Update",
                                expected_body="Thanks", body="New text"))
        self.assertEqual(err.exception.code, "draft_conflict")
        self.assertTrue(all(next(hx._fields(c.args[0]))[0] == "13.31" for c in self.peer.call_args_list))

    def test_preview_reply_to_excludes_self_bcc_and_duplicates(self):
        self.peer.return_value = message()
        tools = HxTools(self.c)
        args = {"email_id": self.c.reference(self.local)["email_id"]}
        single = tools.call_tool("preview_reply", args)["result"]
        self.assertEqual((single["to"], single["cc"]), ([GROUP], []))
        reply = tools.call_tool("preview_reply", dict(args, reply_all=True))["result"]
        self.assertEqual((reply["to"], reply["cc"], reply["bcc"]), ([GROUP, SECOND], [COPY], []))
        self.assertEqual(reply["subject"], "Re: Update")
        self.assertNotIn(HIDDEN, str(reply))
        self.assertNotIn("create_reply_draft", {t["name"] for t in tools.list_tools()})
        self.assertTrue(all(next(hx._fields(c.args[0]))[0] == "13.31" for c in self.peer.call_args_list))

    def test_display_names_in_cli_and_cached_read_leave_address_lists_intact(self):
        self.peer.return_value = named_message()
        result = self.tools.call_tool("read_message", {"local_id": self.local})["result"]
        self.assertEqual(result["recipient_names"], {
            "to": {ME: "Mailbox Owner", SECOND: "Joëlle Chan"}, "cc": {COPY: "Operations"},
            "bcc": {HIDDEN: "Private Copy"}, "reply_to": {GROUP: "Support Desk"}})
        self.assertEqual([result[k] for k in ("to", "cc", "bcc", "reply_to")],
                         [[ME, SECOND], [COPY], [HIDDEN], [GROUP]])
        cached = HxTools(self.c.cache).call_tool("read_messages", {"local_ids": [self.local]})["result"][0]
        self.assertEqual(cached["recipient_names"], result["recipient_names"])
        self.peer.assert_called_once()
        out = StringIO()
        with redirect_stdout(out):
            mail_cli.show("read", cached)
        for part in (f"Joëlle Chan <{SECOND}>", f"Cc: Operations <{COPY}>",
                     f"Bcc: Private Copy <{HIDDEN}>", f"Reply-To: Support Desk <{GROUP}>"):
            self.assertIn(part, out.getvalue())

    def test_reply_labels_follow_the_selected_addresses_only(self):
        self.peer.side_effect = [named_message(), named_message(), named_message(), ack(), saved()]
        one = self.tools.call_tool("preview_reply", {"local_id": self.local})["result"]
        self.assertEqual(one["recipient_names"], {"to": {GROUP: "Support Desk"}})
        all_args = dict(local_id=self.local, reply_all=True)
        preview = self.tools.call_tool("preview_reply", all_args)["result"]
        reply = self.tools.call_tool("create_reply_draft", self.args)["result"]
        for data in (preview, reply):
            self.assertEqual(data["recipient_names"], {
                "to": {GROUP: "Support Desk", SECOND: "Joëlle Chan"}, "cc": {COPY: "Operations"}})
            self.assertNotIn("Private Copy", str(data))
            self.assertNotIn(HIDDEN, str(data))
        wire = self.peer.call_args_list[3].args[0]
        self.assertNotIn(b"Support Desk", wire)
        self.assertNotIn(b"Private Copy", wire)
        self.assertNotIn(HIDDEN.encode(), wire)

    def test_unknown_and_ambiguous_labels_never_become_names(self):
        def entry(address, *labels):
            fields = element(0, 58, text(address))
            return element(1, 52, fields + b"".join(element(1, 35, text(v)) for v in labels))

        addresses = [f"user{n}@example.org" for n in range(7)]
        data = (entry(addresses[0]) + entry(addresses[1], addresses[1].upper()) +
                entry(addresses[2], " ") + entry(addresses[3], "A", "B") +
                entry(addresses[4], "First") + entry(addresses[4].upper(), "Second") +
                entry(addresses[5], "Fake\nCc: Name") + entry(addresses[6], "Real Name"))
        result, = hx.messages(message(to=(), extra=data))
        self.assertEqual(result["recipient_names"], {"to": {addresses[6]: "Real Name"}})
        self.assertIn(addresses[0], result["to"])
        self.assertNotIn("recipients_incomplete", result)
        incomplete, = hx.messages(message(extra=element(1, 52, element(1, 35, text("No address")))))
        self.assertTrue(incomplete["recipients_incomplete"])
        self.assertNotIn("No address", str(incomplete))

    def test_cc_promotion_and_sender_name_require_matching_addresses(self):
        msg = dict(local_id=1, conversation_id="a", subject="Test", to=[ME], cc=[COPY],
                   recipient_names={"cc": {COPY: "Copied Name"}}, from_name="Sender Name")
        msg["from"] = ME
        reply = drafts.plan(msg, [ME], True)
        self.assertEqual(reply["recipient_names"], {"to": {COPY: "Copied Name"}})
        msg["from"] = SENDER
        self.assertEqual(drafts.plan(msg, [ME], False)["recipient_names"], {"to": {SENDER: "Sender Name"}})
        msg["reply_to"] = [GROUP]
        self.assertEqual(drafts.plan(msg, [ME], False)["recipient_names"], {})

    def test_save_reply_all_binds_both_parent_fields_and_deduplicates(self):
        self.peer.side_effect = [message(), ack(), saved(), message(), message(b"other")]
        reply = self.tools.call_tool("create_reply_draft", self.args)["result"]
        self.assertEqual(reply["outcome"], "saved")
        self.assertEqual(len(self.c.cache.thread(reply["local_id"])), 3)
        wire = self.peer.call_args_list[1].args[0]
        fields = dict(scalars(wire))
        self.assertEqual(fields["2.6/21.29"], b"original")
        self.assertEqual(fields["2.6/2.11/21.33"], b"original")
        self.assertEqual(fields["2.6/2.12"], 1)
        self.assertEqual([v for p,v in scalars(wire) if p.endswith("1.53/0.59")], [GROUP, SECOND])
        self.assertEqual(fields["2.6/2.11/1.54/0.59"], COPY)
        self.assertNotIn(HIDDEN.encode(), wire)
        self.assertNotIn(ME.encode(), wire)
        again = self.tools.call_tool("create_reply_draft", self.args)["result"]
        self.assertEqual(again["local_id"], reply["local_id"])
        with self.assertRaises(MailError) as error:
            self.tools.call_tool("create_reply_draft", dict(self.args, local_id=2))
        self.assertEqual(error.exception.code, "request_conflict")
        self.assertEqual([next(hx._fields(r.args[0]))[0] for r in self.peer.call_args_list],
                         ["13.31", "2.6", "13.31", "13.31", "13.31"])

    def test_wrong_thread_or_hidden_recipient_never_confirmed(self):
        for i, bad in enumerate((saved(thread=b"wrong"), saved(bcc=[HIDDEN]), saved(cc=[]))):
            self.peer.side_effect = [message(), ack(), bad, message()]
            for _ in range(2):
                with self.assertRaises(MailError) as err:
                    self.tools.call_tool("create_reply_draft", dict(self.args, request_id=str(i)))
                self.assertEqual(err.exception.code, "draft_unconfirmed")
        self.assertEqual(self.peer.call_count, 12)

    def test_no_write_with_ambiguous_address_or_missing_identity(self):
        self.peer.return_value = message(extra=element(1,54,b""))
        with self.assertRaises(MailError):
            self.tools.call_tool("create_reply_draft", self.args)
        self.c.own_addresses = ()
        self.peer.return_value = message()
        with self.assertRaises(MailError):
            self.tools.call_tool("create_reply_draft", self.args)
        self.assertEqual(self.peer.call_count, 2)
        for args in ({}, dict(self.args,email_id="bad"), dict(self.args,cc=[COPY])):
            with self.assertRaises(MailError):
                self.tools.call_tool("create_reply_draft",args)
        self.assertEqual(self.peer.call_count, 2)

    def test_new_addressed_draft_and_edit_preserve_audience(self):
        args = dict(subject="Re: Update", body="Thanks", request_id="plain",
                    to=[GROUP, SECOND], cc=[COPY], bcc=[HIDDEN])
        before = saved(bcc=[HIDDEN])
        self.peer.side_effect = [ack(), draft(), ack(), before, before, ack(), saved(bcc=[HIDDEN],body="Updated")]
        new = self.tools.call_tool("create_draft", args)["result"]
        self.assertEqual(new["bcc"], [HIDDEN])
        wire = dict(scalars(self.peer.call_args_list[2].args[0]))
        self.assertEqual(wire["2.6/2.11/1.55/0.59"], HIDDEN)
        edit = self.c.update_draft(new["local_id"], expected_subject=args["subject"], subject=args["subject"],
                                   expected_body="Thanks", body="Updated")
        self.assertEqual(edit["outcome"], "updated")
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("create_draft", dict(args, bcc=[]))
        self.assertEqual(err.exception.code,"request_conflict")

    def test_original_file_copy_verified_by_download(self):
        target, = self.c.ingest(saved())
        self.peer.side_effect = [message(file=True), transfer(0,b"abcdef", b"file"), saved(),
                                 hx.HEADER + element(0,34,element(21,27,binary(b"file"))),
                                 saved(file=True), transfer(0,b"abcdef",b"file")]
        meta, = hx.messages(message(file=True))
        result = self.tools.call_tool("attach_from_message", dict(
            local_id=target, source_local_id=self.local, attachment_id=meta["attachments"][0]["id"]))
        self.assertEqual(result["result"]["outcome"], "attached")

    def test_cli_preview_and_quoted_single_reply(self):
        peer = Peer()
        peer.account = "example"
        peer.own_addresses = (ME,)
        peer.initial = [message()]
        quoted = drafts.quoted_body(self.c.cache.read(self.local), "Thanks")
        self.assertNotIn(HIDDEN, quoted)
        peer.replies = [message(), message(), ack(), saved(to=[GROUP], cc=[], body=quoted)]
        entry = Mock()
        entry.load.return_value = peer.open
        def run(*args):
            out = StringIO()
            with patch.object(mail_cli, "connect", side_effect=lambda: connect(self.root)), \
                 patch("exchange_mail.hx_session.entry_points", return_value=[entry]), \
                 patch("sys.argv", ["mail","--json","--hx-session","test",*args]), redirect_stdout(out):
                mail_cli.main()
            return json.loads(out.getvalue())["result"]
        self.assertEqual(run("reply","1","--preview")["to"], [GROUP])
        with self.assertRaises(MailError):
            run("reply","1","--body","Thanks","--request-id","one")
        data = run("--allow-writes","reply","1","--body","Thanks","--request-id","one")
        self.assertEqual(data["outcome"],"saved")
        self.assertEqual(peer.operations,["13.31","13.31","2.6","13.31"])
        wire = hx_wire.draft("Re: Update","Thanks",parent=b"original",recipients={"to":[GROUP]})
        self.assertEqual(dict(scalars(wire))["2.6/2.12"],2)

    def test_signed_reply_and_quote_preserving_edit(self):
        from exchange_mail import auth, signatures
        self.enterContext(patch.object(auth, "STATE", self.root))
        signatures.change(self.c.cache.account, "new", {"markdown": "Full name"})
        signatures.change(self.c.cache.account, "reply", {"markdown": "**Short**"})
        footer = signatures.select(self.c.cache.account, "reply")
        source = message()
        parent = hx.messages(source)[0]
        def record(intro):
            body = drafts.quoted_body(parent, intro)
            html = compose.render(body, body_format="markdown", original_html="<pre>Original</pre>", signature=footer)
            return saved(body="stub").replace(b"<pre>stub</pre>", html.encode())
        before, after = record("Thanks"), record("Revised")
        self.peer.side_effect = [source, ack(), before, before, ack(), after]
        result = self.tools.call_tool("create_reply_draft", dict(self.args, quote=True, body_format="markdown"))["result"]
        args = dict(local_id=result["local_id"], expected_revision=result["draft_revision"],
                    subject="Re: Update", expected_subject="Re: Update", body="Revised\n\nShort",
                    body_format="markdown", preserve_quote=True)
        self.assertEqual(self.tools.call_tool("update_draft", args)["result"]["outcome"], "updated")
        html = dict(scalars(self.peer.call_args_list[4].args[0]))["2.6/2.11/0.37"]
        self.assertEqual(html.count("Short"), 1)
        self.assertNotIn("Full name", html)
        self.assertLess(html.index("Revised"), html.index("Short"))
        self.assertLess(html.index("Short"), html.index("hx-reply-divider"))
