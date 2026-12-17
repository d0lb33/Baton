"""Native mail actions with an encrypted test cache and synthetic Exchange replies."""
from contextlib import nullcontext
from unittest.mock import Mock, patch

from exchange_mail import MailError, desktop, desktop_review, hx, hx_wire, send_confirmation
from exchange_mail.cache import connect
from exchange_mail.hx_client import HxClient
from test_history import Fixture
from test_hx import element, text
from test_hx_client import details
import test_hx_writes
from test_replies import message


class MailActions(Fixture):
    def setUp(self):
        super().setUp()
        self.peer = Mock()
        self.client = HxClient(self.db, "one", self.peer, hx_wire.FetchOptions("a", "b", (bytes(16),) * 9))
        self.client.own_addresses = ("self@example.org",)
        self.target = dict(account="default", identity=self.cache.account)
        self.enterContext(patch.object(desktop, "connect", lambda: connect(self.root)))
        self.enterContext(patch.object(desktop.managed, "current", return_value=(self.cache.account, None)))
        self.session = self.enterContext(patch.object(desktop, "open_session", return_value=nullcontext(self.client)))
        self.dialog = self.enterContext(patch.object(send_confirmation, "_mac_dialog", return_value=False))

    def call(self, op, **data):
        return desktop.dispatch(dict(self.target, op=op, **data))

    def reviewed(self, args, answer=None):
        """Run one worker phase for a send started in Drafts."""
        transaction = self.transaction if answer else []
        if answer:
            transaction[0].answer = answer
        self.transaction = transaction
        return desktop_review._phase(
            transaction, lambda: desktop.reviewed("default", self.cache.account, "send", args))

    def test_confirm_exact_draft_and_sent_copy_once(self):
        copy = test_hx_writes.WriteTests.recipient_copy
        draft = copy()
        local, = self.client.ingest(draft)
        self.peer.side_effect = [draft]
        row = self.call("fetch", local_id=local)
        self.assertTrue(row["html"])
        args = dict(local_id=local, revision=row["draft_revision"])
        declined = {"error": {"error": "send_cancelled", "message": "Declined in Baton."}}
        self.session.reset_mock()
        with patch.object(desktop, "_ask_worker", return_value=declined) as worker:
            with self.assertRaises(MailError) as ex:
                self.call("send", confirmed=True, **args)
        self.assertEqual(ex.exception.code, "send_cancelled")
        self.assertEqual(worker.call_args.args[0], dict(op="send-review", account="default",
                                                        identity=self.cache.account, **args))
        self.session.assert_not_called()
        # Phase one shows Baton the exact draft, then unwinds without sending.
        self.peer.side_effect = [draft]
        with self.assertRaises(desktop_review.Ready):
            self.reviewed(args)
        self.assertEqual(self.transaction[0].payload["sender"], "self@example.org")
        self.assertEqual(self.transaction[0].payload["kind"], "send")
        self.assertTrue(self.session.call_args.kwargs["allow_submit"])
        self.peer.side_effect = [copy(destinations=("changed@example.org",))]
        with self.assertRaises(MailError) as ex:
            self.reviewed(args, {"decision": "send"})
        self.assertEqual(ex.exception.code, "send_conflict")
        self.peer.side_effect = [draft]
        with self.assertRaises(desktop_review.Ready):
            self.reviewed(args)
        self.peer.side_effect = [draft, draft, hx.HEADER + element(1, 62, b""), copy(sent=True)]
        self.assertEqual(self.reviewed(args, {"decision": "send"})["outcome"], "sent_copy_confirmed")
        self.assertEqual(self.cache.read(local)["folder"], "sentitems")
        self.peer.side_effect = [draft]
        with self.assertRaises(MailError) as ex:
            self.reviewed(args)
        self.assertEqual(ex.exception.code, "send_already_attempted")
        operations = [next(hx._fields(c.args[0]))[0] for c in self.peer.call_args_list]
        self.assertEqual(operations.count("1.62"), 1)
        self.dialog.assert_not_called()

    def test_send_requires_revision_and_correct_profile(self):
        with self.assertRaises(MailError):
            self.call("send", local_id=1, revision="")
        with self.assertRaises(MailError):
            self.call("send", identity="other", local_id=1, revision="stale")
        self.session.assert_not_called()
        self.dialog.assert_not_called()

    def test_reply_all_audience_change_stops_before_draft(self):
        local, = self.client.ingest(message())
        self.peer.side_effect = [message(), message(reply_to=("other@example.org",))]
        plan = self.call("reply-plan", local_id=local, reply_all=True)
        with self.assertRaises(MailError) as ex:
            self.call("reply", local_id=local, plan=plan, body="Reply", reply_all=True, request_id="test")
        self.assertEqual(ex.exception.code, "draft_conflict")
        self.assertEqual(self.peer.call_count, 2)

    def test_flag_states_and_search_scope(self):
        for n in (0, 1, 2, 3):
            doc = details(item=bytes([n+1]), categories=("Planning",))
            subject = element(0, 51, text("Mail"))
            if n != 3:
                doc = doc.replace(subject, subject + element(46, 49, test_hx_writes.number(78, 35, n)))
            local, = self.client.ingest(doc)
            self.assertIs(self.cache.read(local).get("is_flagged"), {0:False, 2:True}.get(n))
        args = dict(folder="inbox", offset=0, query="", flagged=True)
        rows = self.call("search", **args)["messages"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["categories"], ["Planning"])
        self.assertFalse(self.call("search", window=[], **args)["messages"])
        self.assertEqual(self.call("refresh-folder", folder="inbox")["ids"], [4,3,2,1])
        self.assertEqual(self.session.call_args.kwargs["expected_account"], self.cache.account)
        self.assertNotIn("allow_submit", self.session.call_args.kwargs)

    def test_images_are_reader_only_and_inert_until_requested(self):
        markup = '<img alt="Logo" src="https://example.org/a?x=1&amp;y=2" onerror="bad">'
        for url in ("https://localhost/x", "https://127.0.0.1/x", "https://user@example.org/x",
                    "http://example.org/", "file:///tmp/x", "javascript:bad", "https://example.org:555/x"):
            markup += f'<img src="{url}">'
        approval = desktop_review.preview(markup)
        self.assertNotIn("image_html", approval)
        view = desktop_review.preview(markup, offer_images=True)
        self.assertNotIn("https:", view["html"])
        self.assertEqual(view["remote_count"], 1)
        self.assertEqual(view["image_html"].count("https:"), 1)
        self.assertIn('src="https://example.org/a?x=1&amp;y=2"', view["image_html"])
        self.assertNotIn("onerror", view["image_html"])

    def test_category_and_flag_actions_use_explicit_targets_and_readback(self):
        client = Mock()
        self.session.return_value = nullcontext(client)
        client.change_property.return_value = dict(categories=["Design"], readback_verified=True)
        self.assertEqual(self.call("category", local_id=8, category="Design", add=True)["categories"], ["Design"])
        client.change_property.assert_called_once_with(8, category="Design", add=True)
        client.read.return_value = {"is_flagged": True}
        self.assertEqual(self.call("flag", local_id=8, flagged=True), {"is_flagged": True})
        client.read.assert_called_once_with(8)
        client.read.return_value = {}
        with self.assertRaises(MailError) as ex:
            self.call("flag", local_id=8, flagged=False)
        self.assertEqual(ex.exception.code, "property_unconfirmed")
        self.assertEqual(client.change_property.call_count, 3)

    def test_compose_and_edit_do_not_enable_submit(self):
        client = Mock()
        self.session.return_value = nullcontext(client)
        fields = dict(subject="Hello", body="**Hello**", to=["one@example.org"], cc=[], bcc=[], request_id="new")
        self.call("compose", **fields)
        self.assertEqual(client.draft.call_args.kwargs["body_format"], "markdown")
        self.call("edit", local_id=4, expected_subject="Hello", subject="Hi", revision="r1", body="Hello", quote=True)
        self.assertEqual(client.update_draft.call_args.kwargs["expected_revision"], "r1")
        self.assertTrue(all(not call.kwargs.get("allow_submit") for call in self.session.call_args_list))
        client.send_draft.assert_not_called()
