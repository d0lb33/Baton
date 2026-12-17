"""Synthetic, read-back-verified Yahoo drafts and SMTP envelopes. No live credentials."""
import base64
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
import smtplib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_mail import (MailError, desktop_review, imap_delivery, imap_smtp,
                           send_confirmation, signatures)
from exchange_mail.cache import connect
from exchange_mail.imap_client import ImapClient
from exchange_mail.imap_drafts import ImapDrafts
from test_imap_client import IDENTITY
from test_mail import isolated_keychain

SENDER = "user@ymail.com"
TO = "friend@example.test"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRMoAAAAASUVORK5CYII="


def original():
    src = EmailMessage(policy=policy.SMTP)
    src["From"] = "García <sender@example.test>"
    src["Subject"] = "Calendar – discussion"
    src["Message-ID"] = "<parent@example.test>"
    src["References"] = "<root@example.test>"
    src["To"] = f"{SENDER}, Friend <{TO}>"
    src["Cc"] = "Colleague <copy@example.test>"
    src["Bcc"] = "private@example.test"
    src["Reply-To"] = "Help <help@example.test>"
    src.set_content("Original <handwritten> words\n\nRegards")
    src.add_attachment(b"PDF", maintype="application", subtype="pdf", filename="receipt.pdf")
    return src.as_bytes()


class Peer:
    capabilities = (b"UIDPLUS",)
    epoch = b"426"
    bad_append = False
    fail_cleanup = False
    normalize = False
    tamper = False

    def __init__(self):
        self.messages = {b'"INBOX"': {1: (original(), b"")}, b'"Draft"': {5: (b"", b"\\Deleted")}}
        self.index = 5
        self.writes = []

    def capability(self):
        return "OK", [b" ".join(self.capabilities)]

    def list(self):
        return "OK", [b'() "/" INBOX', b'(\\Drafts) "/" Draft']

    def select(self, folder, readonly):
        self.box = self.messages[folder]
        self.readonly = readonly
        return "OK", [str(len(self.box)).encode()]

    def response(self, what):
        assert what == "UIDVALIDITY"
        return what, [self.epoch]

    def append(self, folder, flags, date, data):
        assert folder == b'"Draft"'
        self.index += 1
        self.writes.append(("APPEND", self.index))
        if self.normalize:
            flags = r"(\Seen)"
            if b"References:" not in data:
                data = b"References: <generated@upstream.test>\r\n" + data
            data = b"X-Mailer: Yahoo\r\nContent-Length: 1024\r\n" + data
        if self.tamper:
            data = data.replace(b"friend@example.test", b"another@example.test")
        self.messages[folder][self.index] = (data, flags[1:-1].encode())
        if self.bad_append:
            return "OK", [b"no tagged uid"]
        return "OK", [b"[APPENDUID " + self.epoch + f" {self.index}] saved".encode()]

    def uid(self, command, number, *args):
        uid = int(number)
        if command == "FETCH":
            if uid not in self.box:
                return "OK", [None]
            raw, flags = self.box[uid]
            assert "BODY.PEEK[" in args[0]
            prefix = f"1 (UID {uid} FLAGS (".encode() + flags + f") RFC822.SIZE {len(raw)} BODY[] ".encode()
            return "OK", [(prefix + b"{" + str(len(raw)).encode() + b"}", raw), b")"]
        assert not self.readonly and self.box is self.messages[b'"Draft"']
        self.writes.append((command, uid))
        if command == "STORE":
            assert args == ("+FLAGS.SILENT", r"(\Deleted)")
            raw, flags = self.box[uid]
            self.box[uid] = raw, flags + b" \\Deleted"
        else:
            assert command == "EXPUNGE" and b"\\Deleted" in self.box[uid][1]
            if self.fail_cleanup:
                raise OSError("private response")
            del self.box[uid]
        return "OK", [None]


class DraftTests(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch("exchange_mail.auth.STATE", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = connect(Path(tmp.name))
        self.addCleanup(self.db.close)
        self.peer = Peer()
        self.client = ImapClient(self.db, IDENTITY, self.peer)
        self.d = ImapDrafts(self.client, SENDER)

    def create(self, **kwargs):
        return self.d.draft("Test", "**Hello**", request_id="key", body_format="markdown", to=[TO], **kwargs)

    def parent(self):
        meta, epoch, _ = self.client._select("inbox")
        with self.db:
            return self.client._store(meta, epoch, self.client._fetch_one(1, full=True), full=True)

    def test_create_read_and_review(self):
        attachments = [dict(name="résumé.txt", data=b"abc", content_type="text/plain")]
        saved = self.create(cc=["coworker@example.test"], bcc=["private@example.test"], attachments=attachments)
        self.assertEqual(self.peer.writes, [("APPEND", 6)])
        local = saved["local_id"]
        read = self.client.read(local)
        self.assertEqual(read["draft_revision"], saved["draft_revision"])
        self.assertRegex(saved["draft_revision"], r"^[0-9a-f]{64}$")
        self.assertEqual(read["body"].strip(), "Hello")
        self.assertEqual(read["bcc"], ["private@example.test"])
        snap = self.d.snapshot(local, saved["draft_revision"])
        self.assertEqual(snap.recipients, (TO, "coworker@example.test", "private@example.test"))
        self.assertIn("résumé.txt (3 reported bytes)", send_confirmation.saved_details(snap.raw, snap.draft))
        message = BytesParser(policy=policy.default).parsebytes(snap.data)
        self.assertIsNone(message.get("Bcc"))
        self.assertEqual(message["Message-ID"], read["internet_message_id"])
        self.assertEqual(next(message.iter_attachments()).get_content().strip(), "abc")
        self.assertIn("<strong>Hello</strong>", self.d.formatted(local)["html"])
        self.assertEqual(self.d.snapshot(local).data, snap.data)
        self.assertTrue(self.d.cleanup(snap))
        self.assertIn(5, self.peer.messages[b'"Draft"'])
        self.assertEqual(self.peer.writes[-2:], [("STORE", 6), ("EXPUNGE", 6)])

    def test_yahoo_added_headers_without_draft_flag(self):
        self.peer.normalize = True
        draft = self.create()
        snap = self.d.snapshot(draft["local_id"], draft["draft_revision"])
        self.assertTrue(snap.draft["is_draft"])
        self.assertNotIn(b"X-Mailer:", snap.data)
        updated = self.d.attach(draft["local_id"], name="file", data=b"abc")
        self.assertTrue(updated["previous_removed"])
        self.peer.tamper = True
        with self.assertRaises(MailError) as failed:
            self.d.attach(updated["local_id"], name="other", data=b"xyz")
        self.assertEqual(failed.exception.code, "draft_unconfirmed")
        self.assertIn(7, self.peer.messages[b'"Draft"'])

    def test_reply_all_thread_quote_edit(self):
        parent = self.parent()
        preview = self.d.preview_reply(parent, True)
        self.assertEqual(preview["to"], ["help@example.test", TO])
        self.assertEqual(preview["cc"], ["copy@example.test"])
        self.assertEqual(preview["bcc"], [])
        self.assertFalse(self.peer.writes)
        saved = self.d.reply(parent, reply_all=True, request_id="r", body="Let's meet")
        snap = self.d.snapshot(saved["local_id"])
        self.assertEqual(snap.draft["references"], ["<root@example.test>", "<parent@example.test>"])
        self.assertEqual(snap.draft["in_reply_to"], "<parent@example.test>")
        self.assertEqual(snap.draft["conversation_id"], preview["conversation_id"])
        self.assertIn("Original &lt;handwritten&gt;", snap.raw["html"])
        self.assertEqual(snap.draft["recipient_names"]["to"][TO], "Friend")
        saved2 = self.d.update_draft(saved["local_id"], expected_subject=saved["subject"], subject=saved["subject"],
                                     body="Tomorrow?", expected_revision=saved["draft_revision"], preserve_quote=True,
                                     parent_local_id=parent)
        self.assertTrue(saved2["previous_removed"])
        snap2 = self.d.snapshot(saved2["local_id"])
        self.assertIn("Original <handwritten>", snap2.draft["body"])
        self.assertEqual(snap2.draft["in_reply_to"], snap.draft["in_reply_to"])
        replay = self.d.reply(parent, reply_all=True, request_id="r", body="Let's meet")
        self.assertEqual(replay["local_id"], saved2["local_id"])
        self.assertEqual(replay["outcome"], "previously_confirmed")
        self.assertEqual(len(self.peer.writes), 4)

    def test_signature_png_and_removal(self):
        signatures.change(IDENTITY, "new", {"markdown": "**My Office**", "logo_png": PNG})
        saved = self.create()
        snap = self.d.snapshot(saved["local_id"])
        self.assertIn("My Office", snap.draft["body"])
        self.assertIn("cid:signature-", snap.raw["html"])
        self.assertTrue(desktop_review.inline_images(snap.raw, self.d._download))
        self.assertEqual(self.d._download(snap.raw["files"][0]["key"]), base64.b64decode(PNG))
        updated = self.d.update_draft(saved["local_id"], body="Revised", signature="none", subject="Revised",
                                      expected_subject="Test", expected_body=snap.draft["body"])
        clean = self.d.snapshot(updated["local_id"])
        self.assertEqual(clean.draft["attachments"], [])
        self.assertEqual(clean.draft["body"], "Revised")

    def test_attach_from_message_remove_and_idempotency(self):
        parent = self.parent()
        draft = self.create()
        key = self.client.attachments(parent)[0]["id"]
        result = self.d.attach_from_message(draft["local_id"], parent, key)
        repeated = self.d.attach_from_message(result["local_id"], parent, key)
        self.assertEqual(repeated["outcome"], "already_attached")
        self.assertEqual(self.client.download(result["local_id"], result["attachment_id"]), b"PDF")
        removed = self.d.detach(result["local_id"], attachment_id=result["attachment_id"])
        self.assertFalse(self.client.attachments(removed["local_id"]))
        self.assertEqual(self.create()["local_id"], removed["local_id"])
        self.assertEqual(len(self.peer.writes), 7)

    def test_duplicate_and_stale_preconditions(self):
        draft = self.create()
        with self.assertRaises(MailError):
            self.create(attachments=[dict(name="other", data=b"file")])
        with self.assertRaises(MailError):
            self.d.update_draft(draft["local_id"], expected_revision="0"*64, expected_subject="Test",
                                subject="other", body="text")
        snap = self.d.snapshot(draft["local_id"])
        self.peer.epoch = b"427"
        self.assertFalse(self.d.cleanup(snap))
        self.assertEqual(len(self.peer.writes), 1)

    def test_unsafe_input_never_appends(self):
        for kwargs in (dict(to=["inject\r\nCc: x@a.com"]), dict(to=["bad@a.com\n"]),
                       dict(attachments=[dict(name="../secret", data=b"abc")])):
            with self.assertRaises(MailError):
                self.d.draft("Subject", "Body", request_id="same", **kwargs)
        with self.assertRaises(MailError):
            self.d.snapshot(self.parent())
        self.assertFalse(self.peer.writes)

    def test_ambiguous_save_and_cleanup(self):
        draft = self.create()
        self.peer.bad_append = True
        for _ in range(2):
            with self.assertRaises(MailError) as caught:
                self.d.draft("Other", "Body", request_id="other")
            self.assertEqual(caught.exception.code, "draft_unconfirmed")
        self.assertEqual(self.peer.writes, [("APPEND", 6), ("APPEND", 7)])
        self.peer.bad_append = False
        self.peer.fail_cleanup = True
        result = self.d.attach(draft["local_id"], name="file", data=b"abc")
        self.assertFalse(result["previous_removed"])
        self.assertIn("warning", result)
        self.assertEqual(self.create()["local_id"], result["local_id"])

    def test_rich_body_and_untrusted_external_mime(self):
        html = '<p style="color:#461d7c">Hello</p><table><tr><td>One</td><td>Two</td></tr></table>'
        draft = self.d.draft("Colored", html, body_format="html", request_id="colored", to=[TO])
        local = draft["local_id"]
        snap = self.d.snapshot(local)
        self.assertIn("color:#461d7c", snap.raw["html"])
        self.assertIn("One Two", snap.draft["body"])
        folder = self.peer.messages[b'"Draft"']
        original, flags = folder[6]
        for html in ('<p>Hi</p>', '<p style="background:url(https://example.test)">Hello</p>'):
            mail = BytesParser(policy=policy.SMTP).parsebytes(original)
            mail.get_body(preferencelist=("html",)).set_content(html, subtype="html")
            folder[6] = mail.as_bytes(), flags
            with self.assertRaises(MailError):
                self.d.snapshot(local)
        for field in (b"Resent-Bcc: hidden@example.test", b"To: hidden@example.test",
                      b"Sender: impostor@example.test"):
            folder[6] = field + b"\r\n" + original, flags
            with self.assertRaises(MailError):
                self.d.snapshot(local)

    def test_only_special_use_drafts_are_mutable(self):
        self.peer.messages[b'"drafts"'] = {}
        self.peer.list = lambda: ("OK", [b'() "/" drafts'])
        with self.assertRaises(MailError):
            self.create()
        self.assertFalse(self.peer.writes)

    @patch("exchange_mail.imap_smtp.smtplib.SMTP_SSL")
    def test_approval_rechecks_live_revision(self, factory):
        draft = self.create()
        def changed(**kwargs):
            folder = self.peer.messages[b'"Draft"']
            raw, flags = folder[6]
            folder[6] = raw.replace(b"friend@example.test", b"other@example.test"), flags
            return True
        with patch.object(send_confirmation, "approve", side_effect=changed):
            with self.assertRaises(MailError):
                imap_delivery.send(self.d, draft["local_id"], draft["draft_revision"])
        factory.assert_not_called()
        self.assertEqual(len(self.peer.writes), 1)

    @patch("exchange_mail.imap_smtp.smtplib.SMTP_SSL")
    def test_smtp_all_rcpts_before_data_and_no_resend(self, factory):
        smtp = factory.return_value
        smtp.mail.return_value = 250, b"ok"
        smtp.rcpt.side_effect = [(250, b"ok"), (550, b"private rejection")]
        saved = self.create(bcc=["private@example.test"])
        snap = self.d.snapshot(saved["local_id"])
        with self.assertRaises(MailError) as failed:
            imap_smtp.submit(snap, "synthetic")
        self.assertEqual(failed.exception.code, "send_rejected")
        self.assertNotIn("private", str(failed.exception))
        smtp.data.assert_not_called()
        smtp.rcpt.side_effect = None
        smtp.rcpt.return_value = 250, b"ok"
        smtp.data.side_effect = smtplib.SMTPServerDisconnected("private status")
        with self.assertRaises(MailError) as uncertain:
            imap_smtp.submit(snap, "synthetic")
        self.assertEqual(uncertain.exception.code, "send_unconfirmed")
        smtp.data.assert_called_once_with(snap.data)
        self.assertEqual(smtp.close.call_count, 2)

    @patch("exchange_mail.imap_smtp.smtplib.SMTP_SSL")
    def test_integrated_review_and_send(self, factory):
        saved = self.create()
        smtp = factory.return_value
        smtp.mail.return_value = smtp.rcpt.return_value = smtp.data.return_value = (250, b"ok")
        with patch.object(send_confirmation, "approve", return_value=True), patch(
            "exchange_mail.imap_account.load", return_value=dict(identity=IDENTITY, email=SENDER, password="fake")
        ):
            result = imap_delivery.send(self.d, saved["local_id"], saved["draft_revision"])
        self.assertEqual(result["outcome"], "smtp_accepted")
        self.assertTrue(result["draft_removed"])
        smtp.data.assert_called_once()
