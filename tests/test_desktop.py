"""The Mac bridge is exercised without a real account, Keychain, network, or agent config."""
import asyncio
import base64
from hashlib import sha256
import io
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from exchange_mail import MailError, desktop, desktop_review as reviews, desktop_update as updates
from exchange_mail import agents, auth, managed, sync_settings
from exchange_mail.cache import connect
from test_history import Fixture


class BridgeEncoding(unittest.TestCase):
    def call(self, data, **mock):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="ascii")
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)
        with stdin, stdout, patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout), \
                patch.object(desktop, "dispatch", **mock) as dispatch:
            desktop.main()
            dispatch.assert_called_once_with(data)
            return json.loads(stdout.buffer.getvalue())

    def test_utf8_across_ascii_streams(self):
        for op in ("status", "storage", "signatures", "read"):
            with self.subTest(op=op):
                result = {"display": "Exchange Mail · Background Sync 🟢", "name": "Zoë 東京"}
                self.assertEqual(self.call({"op": op, "folder": "École"}, return_value=result), result)

    def test_unexpected_failure_never_echoes_private_text(self):
        for op, hint in (("status", "sync status"), ("signatures", "saved signatures"),
                         ("permissions", "Check the result")):
            result = self.call({"op": op}, side_effect=RuntimeError("private"))
            self.assertEqual(result["error"], "desktop_error")
            self.assertIn(hint, result["message"])
            self.assertNotIn("private", result["message"])


class LocalMail(Fixture):
    def setUp(self):
        super().setUp()
        for guard in (patch.object(desktop, "connect", lambda: connect(self.root)),
                      patch.object(managed, "current", return_value=(self.cache.account, "user@example.org")),
                      patch.object(auth, "STATE", self.root)):
            guard.start()
            self.addCleanup(guard.stop)
        self.target = dict(account="work", identity=self.cache.account)

    def test_browse_query_page_attachment_and_no_mark(self):
        for i in range(51):
            local = self.add(str(i), body="test", folder="inbox")
        with self.db:
            self.cache._save_file(local, "file", b"Hello")
        query = dict(self.target, op="search", folder="all", query="", offset=0)
        first = desktop.dispatch(query)
        self.assertEqual(len(first["messages"]), 50)
        self.assertTrue(first["more"])
        second = desktop.dispatch(dict(query, offset=50))
        self.assertEqual(len(second["messages"]), 1)
        self.assertFalse(second["more"])
        self.assertEqual(desktop.dispatch(dict(query, query="subject:invoice"))["messages"], first["messages"])
        self.assertEqual(desktop.dispatch(dict(self.target, op="read", local_id=local))["body"], "test")
        result = desktop.dispatch(dict(self.target, op="file", local_id=local, file="file"))
        self.assertEqual(base64.b64decode(result["bytes"]), b"Hello")
        self.assertFalse(self.cache.read(local)["is_read"])
        with self.assertRaises(MailError):
            desktop.dispatch(dict(query, identity="other"))

    def test_login_uses_existing_device_flow_and_protects_default(self):
        with patch.object(auth, "SESSION", self.root / "session.json"), patch.object(auth, "login") as login:
            desktop.dispatch(dict(op="login", account="work", client_id="configured", device=True))
            login.assert_called_once_with("configured", None, device=True)
            auth.SESSION.touch()
            with patch.object(managed, "current", side_effect=[("previous", None), ("new", None)]):
                with self.assertRaisesRegex(MailError, "different mailbox"):
                    desktop.dispatch(dict(op="login", account="default", reconnect=True, device=True))
            self.assertEqual(managed.settings()["default"]["identity"], "previous")

    def test_status_counts_are_scoped_to_cached_inbox(self):
        self.add("first")
        self.add("second", is_read=True)
        with patch.object(sync_settings, "status", return_value={}):
            result = desktop.dispatch(dict(self.target, op="status"))
        self.assertEqual(result, dict(inbox=2, unread=1))

    def test_signatures_independent_and_preview(self):
        entry = dict(markdown="**Jane**\n[Example](https://example.org)")
        preview = desktop.dispatch(dict(op="preview", entry=entry))
        self.assertIn("Jane", preview["html"])
        desktop.dispatch(dict(self.target, op="signature", slot="both", entry=entry))
        desktop.dispatch(dict(self.target, op="signature", slot="reply", entry={"markdown":"J."}))
        saved = desktop.dispatch(dict(self.target, op="signatures"))
        self.assertEqual(saved["new"], entry)
        self.assertEqual(saved["reply"]["markdown"], "J.")

    def test_permissions_and_disconnect(self):
        args = dict(self.target, op="permissions", aliases=["School"], access="read", downloads=False,
                    previous={}, send=True)
        with self.assertRaises(MailError):
            desktop.dispatch(args)
        desktop.dispatch(dict(args, send=False))
        self.assertEqual(managed.settings()["work"]["aliases"], ["school"])
        with self.assertRaises(MailError):
            desktop.dispatch(dict(args, access="writes"))
        desktop.dispatch(dict(self.target, op="disconnect"))
        self.assertIsNone(managed.settings()["work"])

    def test_sync_preferences_pause_and_resume(self):
        config = desktop.configure(dict(mode="extended", days=0, folders=["Inbox","Archive","archive"], attachments=True))
        self.assertEqual(config["folders"], ["inbox","Archive"])
        self.assertIsNone(config["days"])
        current = dict(config, identity=self.cache.account)
        with patch.object(sync_settings, "settings", side_effect=[current,{},{}]), patch.object(sync_settings, "apply") as apply:
            desktop.dispatch(dict(self.target, op="pause"))
            apply.assert_called_with(self.cache.account, {})
            with patch.object(managed, "current", return_value=("other",None)), self.assertRaises(MailError):
                desktop.dispatch(dict(self.target, op="resume", identity="other"))
            desktop.dispatch(dict(self.target, op="resume"))
            apply.assert_called_with(self.cache.account, current)

    def test_registration_does_not_replace_stable(self):
        path = self.root / "config.toml"
        stable = '[mcp_servers.outlook]\ncommand = "stable"\n'
        path.write_text(stable)
        with patch.object(agents, "_paths", return_value={"codex":path}), patch.object(agents, "_detected", return_value=[]), \
                patch.object(agents, "desktop_bin", return_value=self.root / "bin"):
            with self.assertRaises(MailError):
                desktop.dispatch(dict(op="register", hosts=["codex"]))
            self.assertEqual(path.read_text(), stable)
            path.write_text("")
            for _ in range(2):
                result = desktop.dispatch(dict(op="register", hosts=["codex"]))
                self.assertEqual(result["hosts"][0]["status"], "registered")
        self.assertEqual(path.read_text().count("outlook"), 1)
        self.assertIn('"--confirmation", "desktop"', path.read_text())


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    def test_passive_preview_preserves_color_and_cid_only(self):
        image = reviews.data_uri(b"\x89PNG\r\n\x1a\nabc")
        preview = reviews.preview('<script>bad()</script><div style="color:red;background:url(https://bad)">OK'
                                  '<img src="cid:abc"><img src="https://evil"><a href="file:///etc">Hi</a></div>', {"abc":image})
        self.assertIn(image, preview["html"])
        self.assertIn("color", preview["html"])
        for bad in ("bad", "file:", "evil", "script", "https:", "href"):
            self.assertNotIn(bad, preview["html"])
        self.assertEqual(preview["blocked"], 1)

    async def test_disconnect_replay_and_deadline(self):
        queue = reviews.Queue()
        with self.assertRaises(MailError):
            await queue.ask({}, "host")
        reader = asyncio.StreamReader()
        writer = Mock()
        writer.is_closing.return_value = False
        writer.drain = lambda: asyncio.sleep(0)
        with patch.object(reviews, "_verify_app"):
            task = asyncio.create_task(queue.listen(reader, writer))
            await asyncio.sleep(0)
            first = asyncio.create_task(queue.ask({}, "host"))
            await asyncio.sleep(0)
            key = next(iter(queue.pending))
            yes = json.dumps(dict(id=key, decision="send")).encode() + b"\n"
            reader.feed_data(yes)
            self.assertTrue(await first)
            with patch.object(reviews, "TIMEOUT", .01):
                second = asyncio.create_task(queue.ask({}, "host"))
                await asyncio.sleep(0)
                reader.feed_data(yes)
                self.assertFalse(await second)
            third = asyncio.create_task(queue.ask({}, "host"))
            await asyncio.sleep(0)
            reader.feed_eof()
            self.assertFalse(await third)
            await task
            self.assertFalse(queue.pending)


class ReviewKinds(unittest.IsolatedAsyncioTestCase):
    class Queue:
        def __init__(self, *answers):
            self.answers, self.payloads = list(answers), []

        async def request(self, payload, host):
            self.payloads.append(payload)
            return self.answers.pop(0)

    async def test_each_kind_needs_its_own_decision_and_an_unchanged_rerun(self):
        import anyio
        limiter = anyio.CapacityLimiter(1)
        review = dict(action="delete_messages", affected_messages=1, affected_folders=0, results=[
            dict(outcome="would_move", local_id=1, previous_path="Inbox", sender="A\x00", subject="Hi")])
        moved = []

        def delete():
            reviews.approve_deletion(review, account="work")
            moved.append(1)
            return {"ok": True}

        for answer, code in (({"decision": "reject"}, "delete_cancelled"), ({"decision": "send"}, "delete_cancelled"),
                             (None, "delete_cancelled")):
            with self.assertRaises(MailError) as ex:
                await reviews.dispatch(delete, limiter, self.Queue(answer), "host")
            self.assertEqual(ex.exception.code, code)
        self.assertFalse(moved)
        queue = self.Queue({"decision": "approve"})
        self.assertEqual(await reviews.dispatch(delete, limiter, queue, "host"), {"ok": True})
        self.assertEqual(moved, [1])
        payload = queue.payloads[0]
        self.assertEqual((payload["kind"], payload["title"]), ("delete", "Move to Deleted Items?"))
        self.assertEqual(payload["items"][0]["detail"], "A  · Inbox")
        fresh = iter([review, dict(review, affected_messages=2)])
        with self.assertRaises(MailError) as ex:
            await reviews.dispatch(lambda: reviews.approve_deletion(next(fresh), account="work"), limiter,
                                   self.Queue({"decision": "approve"}), "host")
        self.assertEqual(ex.exception.code, "delete_conflict")
        self.assertEqual(await reviews.dispatch(lambda: "preview", limiter, self.Queue(), "host"), "preview")
        with self.assertRaises(MailError):
            reviews.approve_deletion(review, account="work")

    async def test_send_revisions_are_reviewed_again(self):
        import anyio
        limiter = anyio.CapacityLimiter(1)
        draft = {"revision": "r1"}

        def send():
            reviews._gate(("send", draft["revision"]), lambda: dict(kind="send", **draft),
                          conflict="changed", code="send_conflict")
            return {"sent": draft["revision"]}

        async def revise(payload, answer):
            self.assertEqual((payload["revision"], answer["body"]), ("r1", "New text"))
            draft["revision"] = "r2"
            return send

        queue = self.Queue({"decision": "revise", "subject": "S", "body": "New text"}, {"decision": "send"})
        self.assertEqual(await reviews.dispatch(send, limiter, queue, "host", revise=revise), {"sent": "r2"})
        self.assertEqual([p["revision"] for p in queue.payloads], ["r1", "r2"])
        with self.assertRaises(MailError) as ex:
            await reviews.dispatch(send, limiter, self.Queue({"decision": "revise", "body": "x"}), "host")
        self.assertEqual(ex.exception.code, "send_cancelled")
        with self.assertRaises(MailError) as ex:
            await reviews.dispatch(send, limiter, self.Queue({"decision": "approve"}), "host")
        self.assertEqual(ex.exception.code, "send_cancelled")

    async def test_edit_past_the_cap_is_refused_before_saving(self):
        import anyio
        draft, saved = {"revision": 0}, []

        def send():
            reviews._gate(("send", draft["revision"]), lambda: dict(kind="send", **draft),
                          conflict="changed", code="send_conflict")
            return "sent"

        async def revise(payload, answer):
            saved.append(payload["revision"])
            draft["revision"] += 1
            return send

        edits = [{"decision": "revise", "subject": "S", "body": "B"}] * (reviews.MAX_REVISIONS + 1)
        with self.assertRaises(MailError) as ex:
            await reviews.dispatch(send, anyio.CapacityLimiter(1), self.Queue(*edits), "host", revise=revise)
        self.assertIn("not saved", str(ex.exception))
        self.assertEqual(len(saved), reviews.MAX_REVISIONS)

    async def test_approvals_bind_to_the_mailbox_identity(self):
        import anyio
        identity = iter(["one", "two"])
        with self.assertRaises(MailError) as ex:
            await reviews.dispatch(lambda: reviews.approve_samples("work", "Sent sample", identity=next(identity)),
                                   anyio.CapacityLimiter(1), self.Queue({"decision": "approve"}), "host")
        self.assertEqual(ex.exception.code, "confirmation_declined")

    async def test_answers_keep_edits_and_drop_on_disconnect(self):
        queue = reviews.Queue()
        reader = asyncio.StreamReader(limit=4 * 1024 * 1024)
        writer = Mock()
        writer.is_closing.return_value = False
        writer.drain = lambda: asyncio.sleep(0)
        with patch.object(reviews, "_verify_app"):
            task = asyncio.create_task(queue.listen(reader, writer))
            await asyncio.sleep(0)
            pending = asyncio.create_task(queue.request(dict(kind="style"), "host"))
            await asyncio.sleep(0)
            key = next(iter(queue.pending))
            guide = "x" * 100000
            reader.feed_data(json.dumps(dict(id=key, decision="approve", edited={"guide": guide})).encode() + b"\n")
            self.assertEqual((await pending)["edited"]["guide"], guide)
            pending = asyncio.create_task(queue.request(dict(kind="delete"), "host"))
            await asyncio.sleep(0)
            reader.feed_data(b'["not an answer"]\n')
            self.assertIsNone(await pending)
            await task


class DesktopUpdates(unittest.TestCase):
    def setUp(self):
        lookup = patch.object(updates.github_release, "resolve", return_value="d0lb33/renamed")
        self.resolve = lookup.start()
        self.addCleanup(lookup.stop)
        self.signer = Ed25519PrivateKey.generate()
        self.key = self.signer.public_key().public_bytes_raw()
        self.payload = dict(version="1.0.2", notes="", channel="macos-arm64-stable", sha256=sha256(b"zip").hexdigest())

    def manifest(self, **fields):
        payload = dict(self.payload, **fields)
        return json.dumps(dict(payload=payload, signature=base64.b64encode(
            self.signer.sign(updates.canonical(payload))).decode())).encode()

    def test_prerelease_order_and_stable_checker(self):
        from scripts.bump_version import order
        from exchange_mail import updates as stable
        self.assertLess(order("1.0.0b9"), order("1.0.0b10"))
        self.assertLess(order("1.0.0b10"), order("1.0.0"))
        with patch.object(stable, "__version__", "1.0.0b1"):
            self.assertEqual(stable.check()["status"], "disabled")

    def test_authenticate_version_hash_channel_and_key(self):
        self.assertEqual(updates.verify(self.manifest(), self.key), self.payload)
        with self.assertRaises(InvalidSignature):
            updates.verify(self.manifest().replace(b"1.0.2", b"1.0.9"), self.key)
        with self.assertRaises(InvalidSignature):
            updates.verify(self.manifest(), bytes(32))
        for change in (dict(channel="macos-arm64-beta"),dict(version="01.0.0"),dict(version="1.1.0b1")):
            with self.assertRaises(ValueError):
                updates.verify(self.manifest(**change), self.key)
        with self.assertRaises(ValueError):
            updates.stage(Path("/fake"), self.manifest(), b"diff", self.payload, self.key)

    def test_no_downgrade_or_race(self):
        with patch.object(updates, "layout", return_value=(Path("/fake"), self.key)), \
                patch.object(updates, "__version__", "1.0.2"), patch.object(updates, "fetch") as fetch:
            for version in ("1.0.1", "1.0.2"):
                fetch.return_value = self.manifest(version=version)
                self.assertFalse(updates.run(dict(op="check-update"))["available"])
            fetch.return_value = self.manifest(version="1.0.3")
            self.assertTrue(updates.run(dict(op="check-update"))["available"])
            with self.assertRaises(MailError):
                updates.run(dict(op="install-update", expected="1.0.4"))

    @unittest.skipUnless(sys.platform == "darwin", "Atomic Mac bundle exchange")
    def test_failed_launch_rolls_back(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            folder = root / "staging"
            folder.mkdir()
            (folder / "manifest.json").write_bytes(self.manifest())
            (folder / "update.zip").write_bytes(b"zip")
            app = root / updates.NAME
            app.write_bytes(b"old")
            def extract(path, *unused):
                (path / updates.NAME).write_bytes(b"new")
            with patch.object(updates, "__version__", "1.0.1"), patch.object(updates, "unpack", extract), \
                    patch.object(updates, "test"), patch.object(updates, "reopen", side_effect=OSError), self.assertRaises(OSError):
                updates.install(app, folder, self.key)
            self.assertEqual(app.read_bytes(), b"old")

    def test_stable_never_checks_or_installs_a_preview(self):
        beta = self.manifest(version="1.1.0b1", channel="macos-arm64-beta")
        with patch.object(updates, "layout", return_value=(Path("/fake"), self.key)), \
                patch.object(updates, "__version__", "1.0.0"), patch.object(updates, "fetch", return_value=beta) as fetch:
            for op in ("check-update", "install-update"):
                with self.assertRaises(MailError):
                    updates.run(dict(op=op, expected="1.1.0b1"))
                fetch.assert_called_once_with("https://github.com/d0lb33/renamed/releases/latest/download/manifest.json", 32768)
                fetch.reset_mock()
            with self.assertRaises(MailError):
                updates.run(dict(op="check-update", channel="other"))
            fetch.assert_not_called()
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "manifest.json").write_bytes(beta)
            with self.assertRaises(ValueError):
                updates.install(root / updates.NAME, root, self.key, "stable")

    def test_beta_selects_newest_and_promotes_to_final(self):
        preview = self.manifest(version="1.1.0b3", channel="macos-arm64-beta")
        with patch.object(updates, "layout", return_value=(Path("/fake"), self.key)), \
                patch.object(updates, "__version__", "1.1.0b2"), patch.object(updates, "fetch") as fetch:
            for stable, beta, expected in [("1.0.0",preview,"1.1.0b3"), ("1.1.0",preview,"1.1.0"),
                                           ("1.1.0",None,"1.1.0"), ("1.0.0",None,None)]:
                fetch.side_effect = [self.manifest(version=stable),beta]
                result = updates.run(dict(op="check-update",channel="beta"))
                self.assertEqual(result.get("version"),expected)
            fetch.side_effect = [self.manifest(version="1.0.0")]
            self.assertFalse(updates.run(dict(op="check-update",channel="stable"))["available"])
            fetch.side_effect = [self.manifest(version="1.0.0"),preview,b"zip"]
            with patch.object(updates.os, "access", return_value=True), patch.object(updates,"stage", return_value="/tmp/stage") as stage:
                result = updates.run(dict(op="install-update",channel="beta",expected="1.1.0b3"))
                self.assertTrue(result["staged"])
                self.assertEqual(stage.call_args.args[1],preview)
                fetch.assert_called_with("https://github.com/d0lb33/renamed/releases/download/v1.1.0b3/ExchangeMail-1.1.0b3-arm64.zip",updates.MAX)

    def test_rename_between_check_and_install(self):
        self.resolve.side_effect = ["d0lb33/previous-name", "d0lb33/Baton"]
        raw = self.manifest(version="1.1.0b3", channel="macos-arm64-beta")
        with patch.object(updates, "layout", return_value=(Path("/tmp/example"), self.key)), \
                patch.object(updates, "__version__", "1.0.1"), patch.object(updates, "stage"), \
                patch.object(updates, "fetch", side_effect=[self.manifest(), raw, self.manifest(), raw, b"zip"]) as fetch:
            info = updates.run(dict(op="check-update", channel="beta"))
            updates.run(dict(op="install-update", channel="beta", expected=info["version"]))
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [
                "https://github.com/d0lb33/previous-name/releases/latest/download/manifest.json",
                "https://github.com/d0lb33/previous-name/releases/download/desktop-preview/manifest.json",
                "https://github.com/d0lb33/Baton/releases/latest/download/manifest.json",
                "https://github.com/d0lb33/Baton/releases/download/desktop-preview/manifest.json",
                "https://github.com/d0lb33/Baton/releases/download/v1.1.0b3/ExchangeMail-1.1.0b3-arm64.zip"])
