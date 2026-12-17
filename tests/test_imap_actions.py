"""Exercise IMAP writes through the standard library against an in-memory peer."""
import imaplib
import io
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from exchange_mail import MailError, bulk, imap_actions
from exchange_mail.cache import connect
from exchange_mail.imap_client import ImapClient
from test_mail import isolated_keychain


IDENTITY = "imap-account:" + "a" * 32


class Peer(imaplib.IMAP4):
    """No socket is created. Reject any command outside the tested protocol."""

    capabilities_reply = b"IMAP4rev1 UIDPLUS MOVE"
    permitted = b"\\Seen \\Flagged \\*"
    no_copy_uid = ignore_store = disconnect = False

    def open(self, *args):
        self.sent = []
        self.folder = None
        self.file = io.BytesIO(b"* PREAUTH ready\r\n")
        self.roles = {b"Archive": b"\\Archive", b"Bin": b"\\Trash", b"Draft": b"\\Drafts"}
        self.epochs = {b"INBOX": 101, b"Archive": 202, b"Bin": 303, b"Draft": 404}
        self.data = {name: {} for name in self.epochs}
        for uid, mid, thread in ((11, b"a", b""), (12, b"b", b"References: <a@example.test>\r\n")):
            self.data[b"INBOX"][uid] = (
                b"From: x@example.test\r\nMessage-ID: <" + mid + b"@example.test>\r\n"
                + thread + b"Subject: Example\r\n\r\nbody", set())
        self.writes = []

    def send(self, data):
        tag, command = data.rstrip(b"\r\n").split(b" ", 1)
        self.sent.append(command)
        raw = b""
        if command == b"CAPABILITY":
            raw = b"* CAPABILITY " + self.capabilities_reply + b"\r\n"
        elif command == b'LIST "" *':
            raw = b"".join(b'* LIST (' + self.roles.get(k, b"") + b') "/" "' + k + b'"\r\n' for k in self.data)
        elif match := re.fullmatch(rb'(EXAMINE|SELECT) "(.*)"', command):
            self.folder = match[2]
            self.writable = match[1] == b"SELECT"
            count = len(self.data[self.folder])
            raw = (b"* %d EXISTS\r\n* OK [UIDVALIDITY %d] ready\r\n* OK [UIDNEXT %d] next\r\n"
                   % (count, self.epochs[self.folder], max(self.data[self.folder], default=0) + 1))
            if self.permitted is not None:
                raw += b"* OK [PERMANENTFLAGS (" + self.permitted + b")] yes\r\n"
        elif match := re.fullmatch(rb'(UID )?FETCH ([0-9:]+) (.*)', command):
            if match[1]:
                ids = [int(match[2])]
            else:
                first, last = map(int, match[2].split(b":"))
                ids = sorted(self.data[self.folder])[first-1:last]
            for uid in ids:
                if uid not in self.data[self.folder]:
                    continue
                payload, flags = self.data[self.folder][uid]
                if match[3] == b"(UID)":
                    raw += b"* 1 FETCH (UID %d)\r\n" % uid
                else:
                    assert b"BODY.PEEK[" in command
                    body = payload.partition(b"\r\n\r\n")[0]+b"\r\n\r\n" if b"HEADER" in command else payload
                    seq = sorted(self.data[self.folder]).index(uid)+1
                    raw += b"* %d FETCH (UID %d FLAGS (%s) RFC822.SIZE %d BODY[] {%d}\r\n%s)\r\n" % (
                        seq, uid, b" ".join(sorted(flags)), len(payload), len(body), body)
        elif match := re.fullmatch(rb"UID STORE ([0-9]+) ([-+])FLAGS\.SILENT \(([^() ]+)\)", command):
            assert self.writable
            self.writes.append(command)
            if not self.ignore_store:
                flags = self.data[self.folder][int(match[1])][1]
                (flags.add if match[2] == b"+" else flags.discard)(match[3].lower())
        elif match := re.fullmatch(rb'UID MOVE ([0-9]+) "(.*)"', command):
            assert self.writable
            self.writes.append(command)
            dest = match[2]
            uid = int(match[1])
            new_uid = max(self.data[dest], default=42)+1
            self.data[dest][new_uid] = self.data[self.folder].pop(uid)
            if not self.no_copy_uid:
                raw += b"* OK [COPYUID %d %d %d] moved\r\n" % (self.epochs[dest], uid, new_uid)
            raw += b"* 1 EXPUNGE\r\n"
        elif match := re.fullmatch(rb'CREATE "(.*)"', command):
            self.writes.append(command)
            self.data[match[1]] = {}
            self.epochs[match[1]] = 500+len(self.data)
        elif match := re.fullmatch(rb'RENAME "(.*)" "(.*)"', command):
            self.writes.append(command)
            for k in list(self.data):
                if k == match[1] or k.startswith(match[1] + b"/"):
                    target = match[2] + k[len(match[1]):]
                    self.data[target] = self.data.pop(k)
                    self.epochs[target] = self.epochs.pop(k)
        else:
            raise AssertionError(command)
        if self.disconnect and self.writes:
            raise OSError("secret response")
        self.file = io.BytesIO(raw + tag + b" OK done\r\n")


class ActionsTest(unittest.TestCase):
    def setUp(self):
        isolated_keychain(self)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = connect(Path(directory.name))
        self.addCleanup(self.db.close)
        self.peer = Peer()
        self.client = ImapClient(self.db, IDENTITY, self.peer)
        self.ids = [r["local_id"] for r in self.client.list_messages()]

    def test_keywords_and_state_independent_and_idempotent(self):
        local = self.ids[0]
        msg = self.client.read(local)
        self.assertEqual(self.client.mark_read(local, is_read=True, preview=True)["outcome"], "would_update")
        self.assertFalse(self.peer.writes)
        self.assertTrue(self.client.mark_read(local, is_read=True)["is_read"])
        self.assertEqual(self.client.mark_read(local, is_read=True)["outcome"], "unchanged")
        self.assertTrue(self.client.change_property(local, flagged=True)["flagged"])
        self.assertEqual(self.client.change_property(local, category="Task", add=True)["categories"], ["task"])
        cached = self.client.cache.read(local)
        self.assertEqual((cached["is_read"], cached["flagged"], cached["body"]), (True, True, msg["body"]))
        self.assertEqual(self.client.change_property(local, category="task", add=False)["categories"], [])
        self.assertFalse(self.client.mark_read(local, is_read=False)["is_read"])
        self.assertFalse(self.client.change_property(local, flagged=False)["flagged"])
        self.assertEqual(len(self.peer.writes), 6)

    def test_bad_keyword_permission_and_injection(self):
        local = self.ids[0]
        self.peer.permitted = b"\\Seen \\Flagged"
        for name in ("test", "\\Deleted", "a b", "$Forwarded", "bad\r\n2 EXPUNGE"):
            with self.assertRaises(MailError):
                self.client.change_property(local, category=name, add=True)
        self.peer.permitted = None
        with self.assertRaises(MailError):
            self.client.change_property(local, category="Test", add=True)
        self.assertFalse(self.peer.writes)

    def test_unconfirmed_store_stops_batch_and_redacts(self):
        self.peer.ignore_store = True
        result = bulk.run(self.client, "set_flags", local_ids=self.ids, flagged=True, preview=False)
        self.assertEqual(result["counts"], {"unconfirmed": 1, "skipped": 1})
        self.assertEqual(len(self.peer.writes), 1)
        self.peer.disconnect = True
        self.peer.writes.clear()
        result = bulk.run(self.client, "set_read_states", local_ids=self.ids, is_read=True, preview=False)
        self.assertEqual(result["results"][0]["error"], "read_state_unconfirmed")
        self.assertNotIn("secret", str(result))
        self.assertEqual(len(self.peer.writes), 1)

    def test_reference_thread_cache_and_account(self):
        local = self.ids[0]
        email_id = self.client.reference(local)["email_id"]
        self.assertEqual(self.client.read_with_reference(email_id)["local_id"], local)
        self.assertEqual(self.client.cache.read(email_id)["local_id"], local)
        self.assertCountEqual([r["local_id"] for r in self.client.thread(local)], self.ids)
        other = ImapClient(self.db, "imap-account:" + "b" * 32, self.peer)
        with self.assertRaises(MailError):
            other.read(email_id)
        with self.assertRaises(MailError):
            self.client.read(email_id + "\n1 STORE")
        self.peer.epochs[b"INBOX"] += 1
        for operation in (lambda: self.client.read(email_id), lambda: self.client.mark_read(local, is_read=True),
                          lambda: self.client.move(local, to_folder_id="Archive")):
            with self.assertRaises(MailError) as exc:
                operation()
            self.assertEqual(exc.exception.code, "imap_stale_reference")
        self.assertFalse(self.peer.writes)

    def test_bulk_move_preserves_local_ids_and_refreshes_references(self):
        before = self.client.reference(self.ids[0])["email_id"]
        args = dict(local_ids=self.ids, from_folder_id="inbox", to_folder_id="archive")
        self.assertEqual(bulk.run(self.client, "move_messages", **args)["counts"], {"would_move": 2})
        self.assertFalse(self.peer.writes)
        result = bulk.run(self.client, "move_messages", **args, preview=False)
        self.assertEqual(result["counts"], {"moved": 2})
        for local in self.ids:
            self.assertEqual(self.client.read(local)["folder"], "archive")
        with self.assertRaises(MailError):
            self.client.read(before)
        self.assertEqual(self.client.move(self.ids[0], to_folder_id="archive")["outcome"], "already_there")
        self.assertEqual(len(self.peer.writes), 2)

    def test_no_move_fallback_or_uncertain_retry(self):
        self.peer.capabilities_reply = b"IMAP4rev1 UIDPLUS"
        with self.assertRaises(MailError):
            self.client.move(self.ids[0], to_folder_id="archive")
        self.assertFalse(self.peer.writes)
        client = ImapClient(self.db, IDENTITY, Peer())
        client.connection.no_copy_uid = True
        result = bulk.run(client, "move_messages", local_ids=self.ids, to_folder_id="archive", preview=False)
        self.assertEqual(result["counts"], {"unconfirmed": 1, "skipped": 1})
        self.assertEqual(len(client.connection.writes), 1)

    def test_delete_message_is_trash_move_with_one_confirmation(self):
        calls = []
        kwargs = dict(local_ids=self.ids)
        plan = imap_actions.run(self.client, "delete_messages", **kwargs)
        self.assertEqual(plan["affected_messages"], 2)
        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_messages", **kwargs, preview=False, confirm=lambda _: False)
        self.assertFalse(self.peer.writes)
        result = imap_actions.run(self.client, "delete_messages", **kwargs, preview=False,
                                  confirm=lambda r: calls.append(r) is None)
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 2})
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(w.endswith(b'"Bin"') for w in self.peer.writes))
        self.assertEqual(imap_actions.run(self.client, "delete_message", local_id=self.ids[0])["outcome"],
                         "already_there")

    def test_protected_folders_collisions_and_unknown_trash(self):
        for folder in ("inbox", "archive", "Draft", "Bin"):
            with self.assertRaises(MailError):
                imap_actions.run(self.client, "delete_folder", folder=folder)
            with self.assertRaises(MailError):
                self.client.rename_folder(folder, "new")
        for bad in ("INBOX", "archive", "a/b", "x\r\n0 expunge", "", ".."):
            with self.assertRaises(MailError):
                self.client.create_folder(bad)
        self.peer.roles.clear()
        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_message", local_id=self.ids[0])
        self.assertFalse(self.peer.writes)

    def test_create_rename_and_soft_delete_subtree(self):
        root = self.client.create_folder("Résumé & Co")
        child = self.client.create_folder("Work", parent=root["folder_id"])
        self.assertEqual(child["path"], "Résumé & Co/Work")
        local = self.ids[0]
        original = self.client.read(local)
        self.client.move(local, to_folder_id=child["folder_id"])
        self.assertEqual(self.client.cache.read(local)["body"], original["body"])
        self.client.rename_folder(root["folder_id"], "Tasks")
        self.assertEqual(self.client.cache.read(local)["body"], original["body"])
        self.assertEqual(self.client.read(local)["folder_path"], "Tasks/Work")
        plan = imap_actions.run(self.client, "delete_folder", folder="Tasks")
        self.assertEqual((plan["total_count"], plan["subfolders"]), (1, 1))
        with self.assertRaises(MailError) as exc:
            imap_actions.run(self.client, "delete_folder", folder="Tasks", preview=False)
        self.assertEqual(exc.exception.code, "confirmation_required")
        with self.assertRaises(MailError) as exc:
            imap_actions.run(self.client, "delete_folder", folder="Tasks", preview=False, confirm=lambda _: True)
        self.assertEqual(exc.exception.code, "folder_not_empty")
        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_folders", folders=["Tasks", "Tasks/Work"])
        response = imap_actions.run(self.client, "delete_folder", folder=plan["folder_id"], preview=False,
                                    include_contents=True, confirm=lambda _: True)
        self.assertEqual(response["path"], "Bin/Tasks")
        self.assertEqual(self.client.read(local)["folder_path"], "Bin/Tasks/Work")
        self.assertTrue(self.peer.writes[-1].startswith(b'RENAME "Tasks" "Bin/Tasks"'))

    def test_delete_detects_concurrent_folder_change_and_message_replacement(self):
        self.client.create_folder("Work")

        def replace(_):
            self.peer.epochs[b"Work"] += 1
            self.peer.epochs[b"INBOX"] += 1
            return True

        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_folder", folder="Work", preview=False, confirm=replace)
        self.peer.epochs[b"INBOX"] -= 1
        with self.assertRaises(MailError):
            imap_actions.run(self.client, "delete_message", local_id=self.ids[0], preview=False, confirm=replace)
        self.assertEqual(len(self.peer.writes), 1)

    def test_server_draft_role_without_flag_and_authenticated_capability(self):
        self.peer.data[b"Draft"][5] = (b"Subject: Draft\r\n\r\nHello\r\n", set())
        self.peer.capabilities = ("IMAP4REV1",)
        before = self.peer.sent.count(b"CAPABILITY")
        self.client.require_tool("move_message")
        self.assertIn(b"UIDPLUS", self.client.capabilities())
        self.assertEqual(self.peer.sent.count(b"CAPABILITY"), before + 1)
        row, = self.client.list_messages("drafts")
        self.assertTrue(row["is_draft"])
        live = self.client.read(row["local_id"])
        self.assertRegex(live["draft_revision"], r"^[0-9a-f]{64}$")
        self.assertEqual(live["body"], "Hello")
        self.assertNotIn("draft_revision", self.client.read(self.ids[0]))
        self.peer.roles.pop(b"Draft")
        self.client.folders()
        self.assertFalse(self.client.read(row["local_id"])["is_draft"])

    def test_custom_path_cannot_impersonate_account_reference(self):
        original = self.client.reference(self.ids[0])["email_id"]
        fid, epoch, _ = imap_actions.parse_reference(original)
        self.peer.data[fid.encode()] = self.peer.data[b"INBOX"]
        self.peer.epochs[fid.encode()] = epoch
        other = ImapClient(self.db, "imap-account:" + "b" * 32, self.peer)
        with self.assertRaises(MailError):
            other.read(original)

    def test_bulk_delete_folders_and_cancellation(self):
        for path in ("Review", "Read Later"):
            self.client.create_folder(path)

        def cancel():
            raise RuntimeError("stopped")

        with self.assertRaises(RuntimeError):
            self.client.mark_read(self.ids[0], is_read=True, check_cancelled=cancel)
        self.assertEqual(len(self.peer.writes), 2)
        result = imap_actions.run(self.client, "delete_folders", folders=["Review", "Read Later"],
                                  preview=False, confirm=lambda _: True)
        self.assertEqual(result["counts"], {"moved_to_deleted_items": 2})
        self.assertEqual(set(self.peer.data).intersection({b"Bin/Review", b"Bin/Read Later"}),
                         {b"Bin/Review", b"Bin/Read Later"})

    def test_no_trash_shortcuts(self):
        self.peer.data[b"Bin/Old"] = {}
        self.peer.epochs[b"Bin/Old"] = 500
        child = next(f for f in self.client.folders() if f["path"] == "Bin/Old")
        for target in ("deleteditems", "Bin", "Bin/Old", child["folder_id"]):
            with self.assertRaises(MailError) as exc:
                self.client.move(self.ids[0], to_folder_id=target)
            self.assertEqual(exc.exception.code, "confirmation_required")
            with self.assertRaises(MailError):
                bulk.run(self.client, "move_messages", local_ids=self.ids, to_folder_id=target, preview=False)
            with self.assertRaises(MailError):
                self.client.create_folder("New", parent=target)
        with self.assertRaises(MailError):
            self.client.rename_folder("Bin/Old", "New")
        self.assertFalse(self.peer.writes)
