"""Yahoo draft and submission boundaries across CLI, managed MCP, and desktop approval."""
from contextlib import ExitStack, nullcontext
from email import policy
from email.parser import BytesParser
import smtplib
import unittest
from unittest.mock import call, patch

from exchange_mail import MailError, desktop_review, imap_delivery, managed, profiles, send_confirmation
from test_imap_drafts import Peer, TO
import test_yahoo


class DeliveryTests(unittest.TestCase):
    # Reuse the disposable desktop profile without rerunning unrelated boundary tests.
    cli = test_yahoo.YahooBoundaryTest.cli
    share = test_yahoo.YahooBoundaryTest.share

    def setUp(self):
        test_yahoo.YahooBoundaryTest.setUp(self)
        self.peer = Peer()
        self.peer.normalize = True
        self.network.side_effect = lambda *_: nullcontext(self.peer)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.prompt = stack.enter_context(patch.object(send_confirmation, "approve", return_value=False))
        self.socket = stack.enter_context(patch.object(smtplib, "SMTP_SSL"))
        self.smtp = self.socket.return_value
        self.smtp.mail.return_value = self.smtp.rcpt.return_value = self.smtp.data.return_value = 250, b"ok"

    def draft(self, *options):
        return self.cli("--allow-writes", "draft", "--request-id", "one", "--to", TO,
                        "--subject", "Receipt", "--body", "**Hello**", "--markdown", *options)["result"]

    def submit(self, draft, **changes):
        args = dict(account="personal", local_id=draft["local_id"], expected_revision=draft["draft_revision"])
        return self.mcp.call("send_draft", dict(args, **changes))["result"]

    def test_cli_atomic_draft_and_mcp_grants(self):
        path = self.root / "receipt.txt"
        path.write_bytes(b"receipt")
        with self.assertRaises(MailError):
            self.cli("draft", "--request-id", "one", "--subject", "Test", "--body", "Test")
        self.network.assert_not_called()
        saved = self.draft("--attach", str(path))
        replay = self.draft("--attach", str(path))
        self.assertEqual(replay["outcome"], "previously_confirmed")
        self.assertEqual(replay["local_id"], saved["local_id"])
        self.assertEqual(self.peer.writes, [("APPEND", 6)])
        self.network.reset_mock()
        self.share()
        with self.assertRaises(MailError):
            self.mcp.call("create_draft", dict(account="personal", request_id="two", body="X", subject="X"))
        with self.assertRaises(MailError):
            self.submit(saved)
        self.network.assert_not_called()
        self.row = self.dispatch(dict(op="accounts"))["accounts"][0]
        self.share(access="drafts")
        row = self.mcp.call("list_accounts", {})["result"]["accounts"][0]
        self.assertIn("create_draft", row["tools"])
        self.assertNotIn("send_draft", row["tools"])
        msg = self.mcp.call("read_message", dict(account="personal", local_id=saved["local_id"]))["result"]
        self.assertEqual(msg["draft_revision"], saved["draft_revision"])
        self.assertEqual(msg["attachments"][0]["name"], "receipt.txt")
        with self.assertRaises(MailError):
            self.submit(saved)
        changed = self.mcp.call("update_draft", dict(account="personal", local_id=saved["local_id"],
            expected_subject="Receipt", expected_revision=saved["draft_revision"], subject="Edited", body="Edited"))
        self.assertTrue(changed["result"]["previous_removed"])
        self.assertNotEqual(saved["local_id"], changed["result"]["local_id"])
        self.assertEqual(self.draft("--attach", str(path))["local_id"], changed["result"]["local_id"])
        self.prompt.assert_not_called()
        self.socket.assert_not_called()

    def test_send_requires_cli_grants_and_positive_approval(self):
        saved = self.draft()
        fields = ("send-draft", str(saved["local_id"]), "--expected-revision", saved["draft_revision"])
        for flags in ((), ("--allow-writes",), ("--allow-send",)):
            with self.subTest(flags=flags), self.assertRaises(MailError):
                self.cli(*flags, *fields)
        self.prompt.assert_not_called()
        with self.assertRaises(MailError) as denied:
            self.cli("--allow-writes", "--allow-send", *fields)
        self.assertEqual(denied.exception.code, "send_cancelled")
        self.socket.assert_not_called()
        self.prompt.return_value = True
        self.assertTrue(self.cli("--allow-writes", "--allow-send", *fields)["result"]["draft_removed"])
        self.assertEqual(self.prompt.call_count, 2)
        self.smtp.data.assert_called_once()

    def test_mcp_submit_review_and_private_envelope(self):
        self.share(access="drafts", send=True)
        saved = self.draft("--cc", "cc@example.test", "--bcc", "bcc@example.test")
        self.prompt.return_value = True
        with self.assertRaises(MailError):
            self.submit(saved, account=self.login["email"])
        with self.assertRaises(MailError):
            self.submit(saved, expected_revision="0" * 64)
        self.prompt.assert_not_called()
        result = self.submit(saved)
        self.assertEqual(result["outcome"], "smtp_accepted")
        self.assertTrue(result["draft_removed"])
        self.prompt.assert_called_once()
        review = self.prompt.call_args.kwargs
        self.assertEqual((review["sender"], review["to"], review["body"]), (self.login["email"], TO, "Hello"))
        self.assertIn("Bcc: bcc@example.test", review["details"])
        self.smtp.login.assert_called_once_with(self.login["email"], self.login["password"])
        self.assertEqual(self.smtp.rcpt.call_args_list, [call(TO), call("cc@example.test"), call("bcc@example.test")])
        mail = BytesParser(policy=policy.default).parsebytes(self.smtp.data.call_args.args[0])
        self.assertNotIn("Bcc", mail)
        self.assertIn("<strong>Hello</strong>", mail.get_body(preferencelist=("html",)).get_content())
        self.assertNotIn(self.login["password"], str(result))
        self.assertEqual(self.peer.writes[-2:], [("STORE", 6), ("EXPUNGE", 6)])

    def test_access_revoked_during_review(self):
        self.share(access="writes", send=True)
        saved = self.draft()

        def revoke(**_):
            managed.share("personal", self.row["identity"], [], "drafts", False, False)
            return True

        self.prompt.side_effect = revoke
        with self.assertRaises(MailError) as revoked:
            self.submit(saved)
        self.assertEqual(revoked.exception.code, "account_changed")
        with self.assertRaises(MailError):
            self.submit(saved)
        self.prompt.assert_called_once()
        self.socket.assert_not_called()
        self.assertEqual(self.peer.writes, [("APPEND", 6)])

    def test_grant_revoked_after_envelope_before_data(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.prompt.return_value = True

        def revoke(address):
            managed.disconnect("personal")
            return 250, b"ok"

        self.smtp.rcpt.side_effect = revoke
        with self.assertRaises(MailError) as revoked:
            self.submit(saved)
        self.assertEqual(revoked.exception.code, "account_changed")
        self.smtp.data.assert_not_called()
        self.smtp.close.assert_called_once()
        self.assertEqual(self.peer.writes, [("APPEND", 6)])
        self.share(access="drafts", send=True)
        self.smtp.rcpt.side_effect = None
        self.assertTrue(self.submit(saved)["draft_removed"])
        self.assertEqual(self.prompt.call_count, 2)
        self.smtp.data.assert_called_once()

    def test_revocation_after_data_preserves_success_without_cleanup(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.prompt.return_value = True

        def revoke(data):
            managed.disconnect("personal")
            return 250, b"ok"

        self.smtp.data.side_effect = revoke
        result = self.submit(saved)
        self.assertEqual(result["outcome"], "smtp_accepted")
        self.assertFalse(result["draft_removed"])
        self.assertIn("warning", result)
        self.assertEqual(self.peer.writes, [("APPEND", 6)])
        self.share(access="drafts", send=True)
        with self.assertRaises(MailError) as retry:
            self.submit(saved)
        self.assertEqual(retry.exception.code, "send_already_attempted")
        self.smtp.data.assert_called_once()

    def test_desktop_reopens_after_review_without_host_fallback(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.mcp.confirmation = "desktop"
        transaction = []
        with self.assertRaises(desktop_review.Ready):
            desktop_review._phase(transaction, lambda: self.submit(saved))
        self.socket.assert_not_called()
        result = desktop_review._phase(transaction, lambda: self.submit(saved))
        self.assertTrue(result["draft_removed"])
        self.prompt.assert_not_called()
        self.smtp.data.assert_called_once()

    def test_desktop_only_review_detects_changed_draft(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.mcp.confirmation = "desktop"
        with self.assertRaises(MailError) as missing:
            self.submit(saved)
        self.assertEqual(missing.exception.code, "send_review_required")
        transaction = []
        with self.assertRaises(desktop_review.Ready):
            desktop_review._phase(transaction, lambda: self.submit(saved))
        self.assertEqual(transaction[0].payload["revision"], saved["draft_revision"])
        self.assertIn("Hello", transaction[0].payload["html"])
        box = self.peer.messages[b'"Draft"']
        data, flags = box[6]
        box[6] = data.replace(TO.encode(), b"another@example.test"), flags
        with self.assertRaises(MailError):
            desktop_review._phase(transaction, lambda: self.submit(saved))
        self.prompt.assert_not_called()
        self.socket.assert_not_called()

    def test_ambiguous_data_blocks_cross_entry_point_replay_and_edit(self):
        self.share(access="writes", send=True)
        saved = self.draft()
        self.prompt.return_value = True
        self.smtp.data.side_effect = smtplib.SMTPServerDisconnected("private SMTP response")
        with self.assertRaises(MailError) as uncertain:
            self.submit(saved)
        self.assertEqual(uncertain.exception.code, "send_unconfirmed")
        self.assertNotIn("private", str(uncertain.exception))
        with self.assertRaises(MailError) as repeat:
            self.cli("--allow-writes", "--allow-send", "send-draft", str(saved["local_id"]),
                     "--expected-revision", saved["draft_revision"])
        self.assertEqual(repeat.exception.code, "send_already_attempted")
        with self.assertRaises(MailError) as edit:
            self.mcp.call("update_draft", dict(account="personal", local_id=saved["local_id"],
                expected_subject="Receipt", expected_revision=saved["draft_revision"], subject="New", body="New"))
        self.assertEqual(edit.exception.code, "send_already_attempted")
        self.assertEqual(self.peer.writes, [("APPEND", 6)])
        self.prompt.assert_called_once()
        self.smtp.data.assert_called_once()

    def test_positive_acceptance_and_cleanup_failure_do_not_permit_resend(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.prompt.return_value = True
        self.peer.fail_cleanup = True
        result = self.submit(saved)
        self.assertEqual(result["outcome"], "smtp_accepted")
        self.assertFalse(result["draft_removed"])
        self.assertIn("warning", result)
        # Another client restored the saved draft. The submission reservation still applies.
        box = self.peer.messages[b'"Draft"']
        box[6] = box[6][0], b"\\Seen"
        with self.assertRaises(MailError) as repeat:
            self.submit(saved)
        self.assertEqual(repeat.exception.code, "send_already_attempted")
        self.prompt.assert_called_once()
        self.smtp.data.assert_called_once()

    def test_unknown_final_response_prevents_replay_under_a_new_uid(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.prompt.return_value = True
        self.smtp.data.return_value = -1, b"Malformed response"
        with self.assertRaises(MailError) as lost:
            self.submit(saved)
        self.assertEqual(lost.exception.code, "send_unconfirmed")
        ref = self.cli("reference", str(saved["local_id"]))["result"]["email_id"]
        folder = self.peer.messages[b'"Draft"']
        folder[17] = folder.pop(6)
        moved = self.mcp.call("read_message", dict(account="personal", email_id=ref.rsplit(".", 1)[0]+".17"))["result"]
        self.assertNotEqual(moved["local_id"], saved["local_id"])
        self.assertNotEqual(moved["draft_revision"], saved["draft_revision"])
        with self.assertRaises(MailError) as duplicate:
            self.submit(moved)
        self.assertEqual(duplicate.exception.code, "send_already_attempted")
        self.prompt.assert_called_once()
        self.smtp.data.assert_called_once()

    def test_smtp_rejection_requires_a_new_review_before_retry(self):
        self.share(access="drafts", send=True)
        saved = self.draft()
        self.prompt.return_value = True
        self.smtp.rcpt.side_effect = [(550, b"private rejection"), (250, b"accepted")]
        with self.assertRaises(MailError) as refused:
            self.submit(saved)
        self.assertEqual(refused.exception.code, "send_rejected")
        self.smtp.data.assert_not_called()
        self.assertTrue(self.submit(saved)["draft_removed"])
        self.assertEqual(self.prompt.call_count, 2)
        self.smtp.data.assert_called_once()

    def test_concurrent_write_lock_prevents_second_operation(self):
        self.share(access="writes", send=True)
        saved = self.draft()
        with ExitStack() as stack:
            with profiles.select("personal"):
                stack.enter_context(imap_delivery.writer())
            with self.assertRaises(MailError) as blocked:
                self.submit(saved)
            self.assertEqual(blocked.exception.code, "mailbox_busy")
        self.prompt.assert_not_called()
        self.socket.assert_not_called()
