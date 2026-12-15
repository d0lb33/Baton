import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from test_mail import database_text
from exchange_mail import MailError, hx, hx_wire, hx_attachments
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from exchange_mail.hx_tools import HxTools
from test_hx import element, binary, text, transfer
from test_hx_client import ack, details, scalars


SELF = "self@example.org"


def number(page, tag, n):
    return element(page, tag, b"\xc2" + hx._length(n))


def item(*, draft=True, read=False, attachment=None, truncated=False, subject="Mail", body="Body"):
    base = details(b"test-item", b"folder", 2 if draft else 1, file=attachment, subject=subject, body=body)
    state = (number(1, 51, int(read)) + number(2, 58, int(draft)) + number(2, 50, 0)
             + number(9, 27, int(truncated)))
    return base[:-3] + state + base[-3:]


class WriteTests(unittest.TestCase):
    def setUp(self):
        from test_mail import isolated_keychain
        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = connect(Path(temp.name))
        self.addCleanup(db.close)
        self.peer = Mock()
        options = hx_wire.FetchOptions("a", "b", (bytes(16),) * 9)
        self.client = HxClient(db, "example", self.peer, options)
        self.tools = HxTools(self.client, allow_writes=True)
        self.local, = self.client.ingest(item())
        self.args = dict(local_id=self.local, name="test.txt", data_base64="YWJjZGVm",
                         content_type="text/plain")
        self.file = hx_attachments.file_id(b"att")
        self.upload_ack = hx.HEADER + element(0, 34, element(21, 27, binary(b"att")))
        self.delete_ack = hx.HEADER + element(0, 41, number(1, 6, 2))

    def documents(self):
        return [call.args[0] for call in self.peer.call_args_list]

    def test_read_change_and_repeat(self):
        self.assertEqual(len(self.client.cache.search(unread_only=True)), 1)
        self.peer.side_effect = [item(), hx.HEADER + element(2, 28, b""), item(read=True), item(read=True)]
        args = {"local_id": self.local, "is_read": True}
        self.assertEqual(self.tools.call_tool("set_read_state", args)["result"]["outcome"], "updated")
        self.assertFalse(self.client.cache.search(unread_only=True))
        self.assertEqual(self.tools.call_tool("set_read_state", args)["result"]["outcome"], "unchanged")
        self.assertEqual(scalars(self.documents()[1]), [("2.28/21.27", b"test-item"), ("2.28/2.29", 1)])
        self.assertEqual(len(self.documents()), 4)

    def test_mark_read_requires_positive_confirmation(self):
        self.peer.side_effect = [item(read=True), hx.HEADER + element(2, 28, b""), item(read=True)]
        with self.assertRaises(MailError) as exc:
            self.client.mark_read(self.local, is_read=False)
        self.assertEqual(exc.exception.code, "read_state_unconfirmed")
        self.assertEqual(scalars(self.documents()[1])[-1], ("2.28/2.29", 0))

    def test_upload_download_repeat_and_remove(self):
        attached = item(attachment=b"att")
        self.peer.side_effect = [item(), self.upload_ack, attached, transfer(0, b"abcdef"),
                                 attached, attached, self.delete_ack, item()]
        result = self.tools.call_tool("attach_file", self.args)["result"]
        self.assertEqual((result["attachment_id"], result["size"]), (self.file, 6))
        self.assertEqual(scalars(self.documents()[1]), [
            ("0.34/21.33", b"test-item"), ("0.34/0.35/0.36", "test.txt"),
            ("0.34/0.35/0.37", b"abcdef"), ("0.34/0.35/0.38", 0),
            ("0.34/0.35/14.50", "text/plain")])
        self.assertEqual(self.client.download(self.local, self.file), b"abcdef")
        self.assertEqual(self.tools.call_tool("attach_file", self.args)["result"]["outcome"], "already_attached")
        result = self.tools.call_tool("remove_attachment", {"local_id": self.local, "attachment_id": self.file})
        self.assertEqual(result["result"]["outcome"], "removed")
        self.assertEqual(scalars(self.documents()[6]), [
            ("0.41/21.33", b"test-item"), ("0.41/21.43", b"att")])
        self.assertFalse(self.client.cache.attachments(self.local))
        self.assertEqual(self.client.cache.status()["files"], 0)
        self.assertEqual(len(self.documents()), 8)

    def test_unverified_or_unrelated_file(self):
        for replies in ([item(), TimeoutError("private")],
                        [item(), self.upload_ack, item(attachment=b"wrong")],
                        [item(), self.upload_ack, item(attachment=b"att"), transfer(0, b"wrong!")]):
            self.peer.reset_mock()
            self.peer.side_effect = replies
            with self.assertRaises(MailError) as exc:
                self.tools.call_tool("attach_file", self.args)
            self.assertEqual(exc.exception.code, "attachment_unconfirmed")
            self.assertEqual(self.peer.call_count, len(replies))
            self.assertEqual(self.client.cache.status()["files"], 0)

    def test_reject_bad_inputs_and_wrong_parent(self):
        for bad in (dict(name="../oops"), dict(data_base64="!"), dict(content_type="text/plain\n"),
                    dict(data_base64=""), dict(name=".")):
            with self.assertRaises(MailError):
                self.tools.call_tool("attach_file", dict(self.args, **bad))
        self.peer.assert_not_called()
        self.peer.side_effect = [item(draft=False), item(truncated=True), item(attachment=b"else")]
        for _ in range(2):
            with self.assertRaises(MailError) as exc:
                self.tools.call_tool("attach_file", self.args)
            self.assertEqual(exc.exception.code, "draft_required")
        with self.assertRaises(MailError) as exc:
            self.client.detach(self.local, attachment_id=self.file)
        self.assertEqual(exc.exception.code, "attachment_not_found")
        self.assertEqual(self.peer.call_count, 3)

    def test_multiple_recipients_and_state_only_from_matching_details(self):
        to = b"".join(element(1, 52, element(0, 58, text(a))) for a in ("a@example.org", "b@example.org"))
        for match in (True, False):
            base = details(detail_id=None if match else b"someone")
            msg, = hx.messages(base[:-3] + to + number(1, 51, 1) + base[-3:])
            if match:
                self.assertEqual(msg["to"], ["a@example.org", "b@example.org"])
                self.assertTrue(msg["is_read"])
            else:
                self.assertNotIn("to", msg)
                self.assertNotIn("is_read", msg)

    def test_notification_folders_and_headers(self):
        def update(key, name, droppable):
            return element(1, 43, element(21, 27, binary(key)) + element(1, 35, text(name))
                           + number(0, 8, 8) + number(1, 40, droppable)
                           + number(10, 5, 2) + number(24, 43, 7))
        def event(content):
            return hx.HEADER + element(4, 28, element(1, 25, element(1, 28, content)))
        meta = update(b"private-dest", "Test Folder", 1) + update(b"other-folder", "Test Folder", 0)
        header = (element(21, 27, binary(b"private-message")) + element(0, 51, text("Subject"))
                  + element(1, 21, element(21, 27, binary(b"private-dest")) + number(0, 8, 8))
                  + number(1, 7, 1) + number(1, 18, 1))
        local, = self.client.ingest(event(meta + element(1, 42, header)))
        cache = self.client.cache
        self.assertFalse(cache.read(local)["is_read"])
        self.assertTrue(cache.read(local)["has_attachments"])
        folders = [f for f in cache.folders() if f.get("display_name") == "Test Folder"]
        self.assertEqual(len(folders), 2)
        self.assertEqual({f["messages"] for f in folders}, {1, 0})
        self.assertTrue(all(f["total_count"] == 7 and f["unread_count"] == 2 for f in folders))
        dest = next(f["folder_id"] for f in folders if not f["droppable"])
        with self.assertRaises(MailError) as exc:
            self.client.move(local, from_folder_id=cache.read(local)["folder_id"], to_folder_id=dest)
        self.assertEqual(exc.exception.code, "invalid_folder")
        self.peer.assert_not_called()
        self.assertNotIn("private-dest", database_text(cache.db))
        self.assertNotIn("private-message", database_text(cache.db))
        self.client.ingest(event(update(b"private-dest", "Renamed", 1)))
        self.assertEqual(len([f for f in cache.folders() if f.get("display_name") == "Renamed"]), 1)
        from contextlib import closing
        from exchange_mail.cache import Mailbox, HX_SNAPSHOT
        with closing(hx.HxSnapshot()) as snapshot:
            snapshot.consume(event(meta))
            box = Mailbox(cache.db, HX_SNAPSHOT)
            self.assertEqual(box.import_snapshot(snapshot, merge=True)["folders"], 2)
            self.assertEqual(len(box.folders()), 2)
            self.assertEqual(len([f for f in cache.folders() if f.get("display_name") == "Renamed"]), 1)

    def test_edit_draft_requires_matching_content_and_confirmed_identity(self):
        args = dict(local_id=self.local, expected_subject="Mail", expected_body="Body",
                    subject="Edit", body="Revised")
        edited = item(subject="Edit", body="Revised")
        self.peer.side_effect = [item(), ack(b"test-item"), edited, edited, item(body="Changed")]
        self.assertEqual(self.tools.call_tool("update_draft", args)["result"]["outcome"], "updated")
        self.assertEqual(self.tools.call_tool("update_draft", args)["result"]["outcome"], "unchanged")
        with self.assertRaises(MailError) as err:
            self.tools.call_tool("update_draft", args)
        self.assertEqual(err.exception.code, "draft_conflict")
        self.assertEqual(len(self.documents()), 5)
        self.assertEqual(dict(scalars(self.documents()[1]))["2.6/2.11/21.27"], b"test-item")

    def test_edit_wrong_id_is_never_confirmed(self):
        self.peer.side_effect = [item(), ack(b"other")]
        with self.assertRaises(MailError) as err:
            self.client.update_draft(self.local, expected_subject="Mail", expected_body="Body",
                                     subject="Updated", body="Changed")
        self.assertEqual(err.exception.code, "draft_unconfirmed")
        self.assertEqual(self.peer.call_count, 2)

    def test_self_test_needs_a_unique_verified_address(self):
        for addresses in ((), (SELF, "other@example.org")):
            self.client.own_addresses = addresses
            with self.assertRaises(MailError):
                self.client.draft("Mail", "Body", request_id="first", to_self=True)
        self.peer.assert_not_called()

    def prepare_self(self):
        self.client.own_addresses = (SELF,)
        tools = HxTools(self.client, allow_writes=True, allow_send=True)
        self.peer.side_effect = [ack(), details(b"new", b"drafts", 2, subject="", body=""),
                                 ack(), self.recipient_copy()]
        saved = tools.call_tool("create_self_draft", {"request_id": "first", "subject": "Mail", "body": "Body"})
        fields = dict(scalars(self.documents()[2]))
        self.assertEqual(fields["2.6/2.11/1.53/0.59"], SELF)
        self.assertEqual([fields["2.6/2.11/14." + str(n)] for n in (43,44,45)], [0,1,1])
        return tools, dict(local_id=saved["result"]["local_id"], expected_subject="Mail",
                           expected_body="Body", attachment_ids=[])

    @staticmethod
    def recipient_copy(*, sent=False, destinations=(SELF,), extra=b"", file=None):
        doc = details(b"new", b"sent" if sent else b"drafts", 3 if sent else 2, file=file)
        to = b"".join(element(1, 52, element(0, 58, text(a))) for a in destinations)
        state = number(2, 58, int(not sent)) + number(2, 50, 0) + number(9, 27, 0)
        return doc[:-3] + to + state + extra + doc[-3:]

    def test_explicit_blank_recovery_only_fills_an_empty_draft(self):
        args = dict(blank_local_id=self.local, subject="Mail", body="Body",
                    to=["user@example.org"], request_id="recover")
        self.peer.side_effect = [item()]
        with self.assertRaises(MailError):
            self.tools.call_tool("create_draft", args)
        self.assertEqual(self.peer.call_count, 1)
        blank = item(subject="", body="")
        filled = item()
        to = element(1, 52, element(0, 58, text(args["to"][0])))
        self.peer.side_effect = [blank, ack(b"test-item"), filled[:-3] + to + filled[-3:]]
        args["request_id"] = "second"
        result = self.tools.call_tool("create_draft", args)["result"]
        self.assertEqual(result["local_id"], self.local)
        self.assertEqual(self.peer.call_count, 4)
        self.assertEqual(self.tools.call_tool("create_draft", args)["result"]["outcome"], "previously_confirmed")

    def test_submission_disabled_unless_explicitly_enabled(self):
        for name in ("create_self_draft", "send_to_self"):
            with self.assertRaises(MailError) as exc:
                self.tools.call_tool(name, {})
            self.assertEqual(exc.exception.code, "tool_unavailable")
        self.peer.assert_not_called()

    def test_submit_only_self_and_require_sent_copy(self):
        tools, args = self.prepare_self()
        args["attachment_ids"] = [self.file]
        self.peer.side_effect = [self.recipient_copy(file=b"att"), hx.HEADER + element(1, 62, b""),
                                 self.recipient_copy(sent=True, file=b"att")]
        result = tools.call_tool("send_to_self", args)["result"]
        self.assertEqual(result["outcome"], "sent_copy_confirmed")
        self.assertEqual(result["to"], [SELF])
        self.assertEqual(self.client.cache.read(args["local_id"])["folder"], "sentitems")
        request = dict(scalars(self.documents()[-2]))
        self.assertEqual(request["1.62/21.43"], b"att")
        self.assertEqual(request["1.62/56.5"], 1)

    def test_missing_other_or_ambiguous_recipients_prevent_submission(self):
        tools, args = self.prepare_self()
        bad = [self.recipient_copy(destinations=()), self.recipient_copy(destinations=("other@example.org",)),
               self.recipient_copy(destinations=(SELF, "other@example.org")),
               self.recipient_copy(extra=element(1, 54, text("other@example.org"))),
               self.recipient_copy(file=b"att"), self.recipient_copy(sent=True)]
        self.peer.side_effect = bad
        for _ in bad:
            with self.assertRaises(MailError) as exc:
                tools.call_tool("send_to_self", args)
            self.assertEqual(exc.exception.code, "send_conflict")
        with self.assertRaises(MailError):
            tools.call_tool("send_to_self", dict(args, to="other@example.org"))
        self.assertNotIn("1.62", [next(hx._fields(d))[0] for d in self.documents()])

    def test_ambiguous_submit_never_runs_twice(self):
        tools, args = self.prepare_self()
        self.peer.side_effect = [self.recipient_copy(), TimeoutError(), self.recipient_copy()]
        for code in ("send_unconfirmed", "send_already_attempted"):
            with self.assertRaises(MailError) as exc:
                tools.call_tool("send_to_self", args)
            self.assertEqual(exc.exception.code, code)
        self.assertEqual([next(hx._fields(d))[0] for d in self.documents()].count("1.62"), 1)
