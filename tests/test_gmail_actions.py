"""Synthetic Gmail label views with independent UIDs and one underlying Gmail message."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from exchange_mail import MailError, gmail, imap_actions
from exchange_mail.cache import connect
from exchange_mail.imap_client import ImapClient
from exchange_mail.imap_drafts import ImapDrafts
from exchange_mail.imap_wire import _quote
from test_imap_client import IDENTITY
from test_imap_drafts import Peer as DraftPeer
from test_mail import isolated_keychain

ALL = b"[Gmail]/Tout le courrier"
TRASH = b"[Gmail]/Corbeille"
INBOX = b"INBOX"
NAME = 'Review/Résumé & "Quotes"'
LABEL = gmail.encode_label(NAME)


class Views:
    def __init__(self):
        self.folders = {INBOX: b"", ALL: b"\\All", TRASH: b"\\Trash", b"Sent Mail": b"\\Sent",
                        b"[Gmail]/Brouillons": b"\\Drafts", b"[Gmail]/Hidden": b"", b"Spam": b"\\Junk",
                        b"Important": b"\\Important", b"Stars": b"\\Flagged", b"Review": b"", LABEL: b""}
        self.labels = {INBOX, b"Review"}
        self.writes = []
        self.flags = set()
        self.ignore_store = False
        self.mismatch = False

    def capability(self):
        return "OK", [b"IMAP4rev1 UIDPLUS MOVE X-GM-EXT-1"]

    def list(self):
        return "OK", [b"(" + flag + b') "/" ' + _quote(name) for name, flag in self.folders.items()]

    def response(self, key):
        if key == "PERMANENTFLAGS":
            return key, [None]
        if key == "UIDNEXT":
            return key, [str(self.number + 1).encode()]
        assert key == "UIDVALIDITY"
        return key, [str(100 + self.number).encode()]

    def rename(self, old, new):
        assert old == b'"Review"' and new == b'"Reviewed"'
        def rename_key(key):
            return key.replace(b"Review/", b"Reviewed/", 1) if key.startswith(b"Review/") else (
                b"Reviewed" if key == b"Review" else key)
        self.folders = {rename_key(k): v for k, v in self.folders.items()}
        self.labels = {rename_key(k) for k in self.labels}
        return "OK", []

    def select(self, folder, readonly):
        self.folder = next(name for name in self.folders if _quote(name) == folder)
        self.number = list(self.folders).index(self.folder) + 10
        self.readonly = readonly
        return "OK", [b"1" if self.active else b"0"]

    @property
    def active(self):
        if TRASH in self.labels:
            return self.folder == TRASH
        if self.folder == b"Stars":
            return b"\\Flagged" in self.flags
        return self.folder in self.labels or self.folder == ALL

    def fetch(self, which, fields):
        assert which == "1:1"
        return self.uid("FETCH", str(self.number), fields)

    def uid(self, op, *args):
        if op == "SEARCH":
            assert args == ("X-GM-MSGID", "666")
            return "OK", [str(self.number).encode() if self.active else b""]
        assert args[0] == str(self.number)
        if op == "FETCH":
            assert "X-GM-LABELS" in args[1] and "BODY.PEEK[" in args[1]
            if not self.active:
                return "OK", [None]
            payload = b"Subject: synthetic\r\nMessage-ID: <mock@example.test>\r\n\r\n"
            if "HEADER" not in args[1]:
                payload += b"Hello world"
            labels = b" ".join(b"\\Inbox" if l == INBOX else b"\\Trash" if l == TRASH else _quote(l)
                               for l in sorted(self.labels) if l != self.folder or self.folders[l] or l == INBOX)
            mid = b"777" if self.writes and self.mismatch else b"666"
            attrs = (b"1 (UID %d FLAGS () RFC822.SIZE %d X-GM-MSGID %s X-GM-THRID 456 "
                     b"X-GM-LABELS (%s) BODY[] {%d}" % (self.number, len(payload), mid, labels, len(payload)))
            attrs = attrs.replace(b"FLAGS ()", b"FLAGS (" + b" ".join(self.flags) + b")")
            return "OK", [(attrs, payload), b")"]
        assert not self.readonly and self.active
        self.writes.append((op, *args))
        if op == "STORE" and args[1].endswith("FLAGS.SILENT"):
            (self.flags.add if args[1].startswith("+") else self.flags.discard)(args[2][1:-1])
        elif op == "STORE":
            assert args[1] in ("+X-GM-LABELS", "-X-GM-LABELS")
            label = INBOX if args[2] == b"(\\Inbox)" else next(
                s for s in self.folders if b"(" + _quote(s) + b")" == args[2])
            if not self.ignore_store:
                (self.labels.add if args[1][0] == "+" else self.labels.remove)(label)
        else:
            assert op == "MOVE"
            dest = next(s for s in self.folders if _quote(s) == args[1])
            self.labels.discard(self.folder)
            self.labels.add(dest)
        return "OK", [None]


class Drafts(DraftPeer):
    capabilities = (b"X-GM-EXT-1", b"UIDPLUS")
    labels = b"\\Drafts"
    same_id = False

    def uid(self, command, number, *args):
        result = super().uid(command, number, *args)
        if command == "STORE":  # Gmail auto-expunge
            del self.box[int(number)]
        if command == "FETCH" and result[1] != [None]:
            (prefix, raw), tail = result[1]
            mid = b"55" if self.same_id else number.encode()
            extra = b"X-GM-MSGID " + mid + b" X-GM-THRID 100 X-GM-LABELS (" + self.labels + b") "
            return "OK", [(prefix.replace(b"FLAGS", extra + b"FLAGS"), raw), tail]
        return result


class GmailActions(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = connect(Path(temp.name))
        self.addCleanup(self.db.close)
        self.server = Views()
        self.client = ImapClient(self.db, IDENTITY, self.server, provider="gmail")
        self.local = self.client.list_messages()[0]["local_id"]

    def label(self, name, add, **args):
        return self.client.change_property(self.local, category=name, add=add, **args)

    def test_label_preserves_inbox_case_and_encoding(self):
        self.assertEqual(self.label(NAME, True, preview=True)["outcome"], "would_update")
        self.assertFalse(self.server.writes)
        added = self.label(NAME, True)
        self.assertCountEqual(added["categories"], ["Review", NAME])
        self.assertEqual(self.server.writes, [("STORE", "10", "+X-GM-LABELS", b"(" + _quote(LABEL) + b")")])
        self.assertEqual(self.label(NAME, True)["outcome"], "unchanged")
        self.assertEqual(self.label(NAME, False)["categories"], ["Review"])
        self.assertEqual(self.server.labels, {INBOX, b"Review"})
        self.assertEqual(len(self.server.writes), 2)

    def test_rename_updates_label_membership_in_all_cached_views(self):
        self.label(NAME, True)
        first = self.client.read(self.local)
        other = self.client.list_messages("allmail")[0]
        child = self.client.list_messages(NAME)[0]
        self.assertIn(NAME, child["categories"])
        self.assertEqual(child["gmail_labels"].count(NAME), 1)
        self.assertTrue(self.client.rename_folder("Review", "Reviewed")["readback_verified"])
        new_child = NAME.replace("Review/", "Reviewed/")
        for item in (first, other, child):
            cached = self.client.cache.read(item["local_id"])
            self.assertCountEqual(cached["categories"], ["Reviewed", new_child])
            self.assertCountEqual(cached["gmail_labels"], [r"\Inbox", "Reviewed", new_child])
            self.assertEqual(cached["email_id"], first["email_id"])
        self.assertEqual(self.client.cache.read(self.local)["body"], first["body"])
        self.assertEqual(self.client.cache.read(child["local_id"])["folder_path"], new_child)
        self.assertEqual(self.client.cache.list_messages("inbox", 1)[0]["categories"],
                         self.client.cache.read(self.local)["categories"])

    def test_removing_current_label_reselects_in_all_mail(self):
        original = self.client.list_messages("Review")[0]
        result = self.client.change_property(original["local_id"], category="Review", add=False)
        self.assertEqual(result["previous_local_id"], original["local_id"])
        self.assertEqual(result["email_id"], original["email_id"])
        self.assertEqual(self.client.cache.read(result["local_id"])["folder"], "allmail")
        self.assertEqual(self.client.cache.read(self.local)["categories"], [])
        self.assertEqual(self.server.labels, {INBOX})

    def test_unstar_in_starred_and_shared_read_state(self):
        self.client.change_property(self.local, flagged=True)
        view = self.client.list_messages("starred")[0]
        self.assertTrue(view["is_flagged"])
        hit, = self.client.cache.search(flagged_only=True)
        self.assertEqual(hit["email_id"], view["email_id"])
        self.client.mark_read(view["local_id"], is_read=True)
        self.assertTrue(self.client.cache.read(self.local)["is_read"])
        done = self.client.change_property(view["local_id"], flagged=False)
        self.assertFalse(done["flagged"])
        self.assertEqual(done["previous_local_id"], view["local_id"])
        self.assertFalse(self.client.cache.read(self.local)["flagged"])
        self.assertFalse(self.client.cache.read(self.local)["is_flagged"])
        self.assertEqual(self.client.cache.search(flagged_only=True), [])
        self.assertFalse(self.client.cache.list_messages("starred", limit=5))

    def test_archive_removes_only_inbox_and_preserves_stable_id(self):
        reference = self.client.reference(self.local)["email_id"]
        original = self.client.read(self.local)
        self.assertEqual(self.client.move(self.local, to_folder_id="archive", preview=True)["outcome"], "would_move")
        self.assertFalse(self.server.writes)
        result = self.client.move(self.local, to_folder_id="archive")
        self.assertEqual(self.server.writes, [("STORE", "10", "-X-GM-LABELS", b"(\\Inbox)")])
        self.assertEqual(self.server.labels, {b"Review"})
        self.assertEqual(result["email_id"], reference)
        self.assertEqual(self.client.cache.read(result["local_id"])["body"], original["body"])
        self.assertEqual(self.client.read(result["local_id"])["folder"], "allmail")
        self.assertEqual(self.client.move(result["local_id"], to_folder_id="archive")["outcome"], "already_there")
        self.client.move(result["local_id"], to_folder_id="inbox")
        self.assertEqual(self.server.labels, {INBOX, b"Review"})

    def test_move_into_an_existing_label_and_an_unassigned_label(self):
        result = self.client.move(self.local, to_folder_id="Review")
        self.assertEqual(self.server.writes[0], ("STORE", "10", "-X-GM-LABELS", b"(\\Inbox)"))
        self.assertEqual(self.server.labels, {b"Review"})
        moved = self.client.move(result["local_id"], to_folder_id=NAME)
        self.assertEqual(moved["outcome"], "moved")
        self.assertEqual(self.server.labels, {LABEL})
        self.assertEqual(self.server.writes[-1][-1], _quote(LABEL))

    def test_reject_system_or_invalid_labels_and_unsafe_folder_operations(self):
        for name in ("Inbox", "\\Trash", "[Gmail]/Hidden", "review", "x\r\nEXPUNGE", "missing", "Stars"):
            with self.subTest(name=name), self.assertRaises(MailError):
                self.label(name, True)
        for target in ("Drafts", "Spam", "Stars", "Sent Mail", "Important", "[Gmail]/Hidden", "Trash"):
            with self.subTest(target=target), self.assertRaises(MailError):
                self.client.move(self.local, to_folder_id=target)
        with self.assertRaises(MailError):
            self.client.create_folder("New", parent="allmail")
        with self.assertRaises(MailError):
            self.client.rename_folder("[Gmail]/Hidden", "New")
        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_folder", folder="Review", preview=False, confirm=lambda _: True)
        self.assertFalse(self.server.writes)

    def test_confirm_trash_and_restore_without_expunge(self):
        for response in (None, lambda _: False):
            with self.assertRaises(MailError):
                imap_actions.run(self.client, "delete_message", local_id=self.local, preview=False, confirm=response)
        self.assertFalse(self.server.writes)
        self.client.list_messages("Review")
        self.client.list_messages("allmail")
        result = imap_actions.run(self.client, "delete_message", local_id=self.local,
                                  preview=False, confirm=lambda _: True)
        self.assertEqual(result["outcome"], "moved_to_deleted_items")
        self.assertFalse(self.client.cache.list_messages("Review", limit=5))
        self.assertFalse(self.client.cache.list_messages("allmail", limit=5))
        self.assertEqual(self.server.writes, [("MOVE", "10", _quote(TRASH))])
        self.client.move(result["destination_local_id"], to_folder_id="inbox")
        self.assertNotIn(TRASH, self.server.labels)
        self.assertIn(INBOX, self.server.labels)

    def test_duplicate_label_views_cannot_double_delete(self):
        other = self.client.list_messages("Review")[0]
        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_messages", local_ids=[self.local, other["local_id"]])
        self.assertFalse(self.server.writes)

    def test_failed_label_readback_or_message_id_mismatch_never_retries(self):
        self.server.ignore_store = True
        with self.assertRaises(MailError) as failed:
            self.label(NAME, True)
        self.assertEqual(failed.exception.code, "property_unconfirmed")
        self.server.ignore_store = False
        self.server.mismatch = True
        self.server.writes.clear()
        with self.assertRaises(MailError) as failed:
            self.client.move(self.local, to_folder_id="archive")
        self.assertEqual(failed.exception.code, "move_unconfirmed")
        self.assertEqual(len(self.server.writes), 1)

    def draft(self, peer):
        client = ImapClient(self.db, IDENTITY, peer, provider="gmail")
        d = ImapDrafts(client, "sender@gmail.com")
        return d, d.draft("Subject", "body", request_id="gmail1", signature="none", to=["friend@example.test"])

    def test_autoexpunged_draft_replacement(self):
        peer = Drafts()
        drafts, msg = self.draft(peer)
        next_draft = drafts.attach(msg["local_id"], name="f.txt", data=b"abc")
        self.assertTrue(next_draft["previous_removed"])
        self.assertEqual(peer.writes, [("APPEND", 6), ("APPEND", 7), ("STORE", 6)])

    def test_unverified_replacement_and_label_injection_leave_prior_draft_intact(self):
        peer = Drafts()
        peer.same_id = True
        drafts, msg = self.draft(peer)
        peer.labels = b'\\Drafts "Not a flag"'
        with self.assertRaises(MailError):
            drafts.attach(msg["local_id"], name="f.txt", data=b"abc")
        self.assertEqual(peer.writes, [("APPEND", 6)])
        peer.labels = b"\\Drafts"
        with self.assertRaises(MailError) as failed:
            drafts.attach(msg["local_id"], name="f.txt", data=b"abc")
        self.assertEqual(failed.exception.code, "draft_unconfirmed")
        self.assertNotIn(("STORE", 6), peer.writes)
