"""Experimental Hx provider. Refuse unsupported policy challenges and stale logins."""
from contextlib import contextmanager
import itertools
import time as _time
import uuid as _uuid

import requests

from exchange_mail import MailError, auth, storage
from exchange_mail.hx_channel import validated_reply
from exchange_mail.hx_frames import HEADER, _fields, correlation, request, service_status, split, split_request
from exchange_mail.hx_wire import FetchOptions
from exchange_mail import hx
from . import directory

CLIENT_VERSION = "0.1.0"
SERVICE_VERSION = "16.0.20622.33801"
USER_AGENT = "ExchangeMailCLI/0.1"
PAGE_LIMIT = 60
FIELD_21 = "1.14"
FIELD_22 = "1.1"
FETCH_PROFILE = tuple(bytes.fromhex(hex_key) for hex_key in (
    "e634deafa45822418a52ef402180a878",
    "36825d541a728f4685d8254eca7cb0da",
    "4e61476b25014b459f76bd5aef85ac7b",
    "199144e972144e41803a0f11e8be3cdd",
    "12130c27657c7e46be3448495d823173",
    "c78a0bf6e3c3424e8dade4e1fea59ff7",
    "0c4f777a6f7ae01185ad07fb4824019b",
    "edce16a291773546a7525a4ac0a5eb93",
    "0eee9dd3c3fd1540af8d94d4d49294b3",
))
COMMANDS = {"4.30": 31, "6.55": 56, "26.16": 188, "2.32": 21, "2.19": 13, "4.50": 41, "2.26": 17,
            "224.59": 11, "0.44": 6, "32.36": 243, "13.31": 94, "2.34": 23, "2.6": 12, "4.45": 37,
            "1.62": 10, "2.28": 18, "0.34": 4, "0.41": 5, "19.6": 126, "34.20": 253,
            "6.53": 55, "10.38": 89, "38.21": 11454, "26.22": 190, "26.23": 191}
EMPTY = object()


def _uint(value):
    parts = [value & 127]
    while value >= 128:
        value >>= 7
        parts.append(128 | (value & 127))
    return bytes(reversed(parts))


class _Envelope:
    """One Hx request envelope."""

    def __init__(self):
        self.b = bytearray(HEADER)
        self.b.extend((0, 255))
        self.b.append(0x40 | 5)

    def _el(self, tag, value=None, kind=None):
        self.b.append(0x40 | tag)
        if kind == "num":
            self.b.append(0xC2)
            self.b.extend(_uint(value))
        elif kind == "txt":
            self.b.append(3)
            self.b.extend(value.encode())
            self.b.append(0)
        self.b.append(1)

    def num(self, tag, value):
        self._el(tag, value, "num")

    def txt(self, tag, value):
        self._el(tag, value, "txt")

    def empty(self, tag):
        self.b.append(tag)

    def group(self, tag, build):
        self.b.append(0x40 | tag)
        build()
        self.b.append(1)

    def finish(self):
        self.b.append(1)
        return bytes(self.b)


def _envelope(family, number, sess31=EMPTY, p38=3):
    e = _Envelope()
    e.num(7, 0)
    e.num(6, 1)
    e.txt(8, family)
    e.num(13, 4)
    e.num(15, number)
    e.empty(22)
    e.txt(43, CLIENT_VERSION)
    e.txt(24, SERVICE_VERSION)
    e.txt(26, "macos")
    e.txt(27, "Mac")
    if sess31 is EMPTY:
        e.empty(31)
    elif sess31 is not None:
        e.txt(31, sess31)
    e.empty(42)

    e.num(38, p38)
    e.num(37, 0)
    return e.finish()


class _Writer:
    """Minimal WBXML application-document writer for provider requests."""

    def __init__(self, page, tag):
        self.b = bytearray(HEADER)
        self.page = 0
        self.tag(page, tag)

    def tag(self, page, tag, empty=False):
        if page != self.page:
            self.b.extend((0, page))
            self.page = page
        self.b.append(tag if empty else 0x40 | tag)

    def end(self):
        self.b.append(1)

    def num(self, page, tag, value):
        self.tag(page, tag)
        self.b.append(0xC2)
        self.b.extend(_uint(value))
        self.end()

    def txt(self, page, tag, value):
        self.tag(page, tag)
        self.b.append(3)
        self.b.extend(value.encode())
        self.b.append(0)
        self.end()

    def finish(self):
        self.end()
        return bytes(self.b)


def _init_document(acked=False, device=None):
    w = _Writer(224, 59)
    w.txt(224, 60, SERVICE_VERSION)
    w.txt(225, 29, "Mac")
    w.num(224, 62, 1)
    w.num(14, 55, 1 if acked else 0)
    if device is None:
        w.tag(14, 56, empty=True)
    else:
        w.txt(14, 56, device)
    w.num(16, 17, 1)
    w.num(32, 47, 2)
    w.num(32, 47, 2)
    w.num(32, 47, 6)
    return w.finish()


def _enumerate_document(folder=None, *, limit=PAGE_LIMIT, days=60):
    # A bounded recent window, not a continuation cursor.
    w = _Writer(0, 44)
    w.tag(20, 8)
    if folder is None:
        w.tag(21, 44, empty=True)
    else:
        w.tag(21, 44)
        w.b.append(0xC3)
        w.b.extend(_uint(len(folder)))
        w.b.extend(folder)
        w.end()
    w.num(1, 24, limit)
    w.num(8, 62, days)
    w.num(33, 16, 1)
    w.num(71, 58, 0)
    w.end()
    return w.finish()


class LiveSession:
    """One session bound to the original sign-in and application."""

    page_limit = PAGE_LIMIT
    supported_operations = frozenset(COMMANDS)
    LEARNED_CLASSES = {2: "drafts", 3: "sentitems"}

    def __init__(self, settings):
        auth.validate_hx_app(settings.get("client_id"))
        if auth.HX_SCOPE[0] not in (settings.get("scopes") or ()):
            raise auth.LoginRequired("Sign in with an authorized Hx application.")
        self._binding = auth.binding(settings)
        self.account = settings["account"]
        self.options = FetchOptions(FIELD_21, FIELD_22, FETCH_PROFILE)
        self._device = str(_uuid.uuid4()).upper()
        self._session_id = str(_uuid.uuid4()).upper()
        self._counter = itertools.count(1)
        self._numbers = itertools.count(1)
        self._device_number = None
        self._read_ready = False
        self._read_pool = None
        self._folders = self._load_folders(self.account)
        self.references = directory.References(self.account)
        self.scope = None
        self.directory = {}
        self._pool = None
        self._baseline = None
        self._move_hint = None

    @contextmanager
    def read_connection(self):
        """Keep Hx initialization per operation. The MCP worker can reuse HTTPS sockets."""
        from exchange_mail import read_pool
        with read_pool.connection(self._binding) as pool:
            self._read_pool = pool
            try:
                yield
            finally:
                self._read_pool = None
                self._read_ready = False

    def read_peer(self):
        return LiveSession(auth.current_session(self._binding))

    def _ensure_initialized(self):
        # A successfully initialized session may have no device number.
        if self._device_number is None and not self._read_ready:
            self._bootstrap()
            self._read_ready = self._read_pool is not None

    @contextmanager
    def watch_connection(self):
        with requests.Session() as pool:
            self._pool = pool
            try:
                yield
            finally:
                self._pool = None

    def notifications(self):
        if not self._baseline:
            raise MailError("Stream unavailable for this folder.", code="stream_unavailable")
        # Keep one channel dedicated to push. An ordinary BeginSync on
        # that same session can replace the active subscription.
        key, _ = self._baseline
        with provider() as listener:
            if listener._binding != self._binding:
                raise auth.LoginRequired("The active mailbox changed.")
            listener.folder_index()
            listener.select_window(self.scope, 25)
            baseline = next(listener.initial_documents())
            for event, hint, updates in listener._listen(key, baseline):
                self._move_hint = hint
                self.notification_folders = updates
                yield event

    def relocation_page(self, missing):
        hint, self._move_hint = self._move_hint, None
        if not hint:
            return
        removed, parent = hint
        candidates = removed.intersection(missing)
        if not candidates or hx._folder_id(parent) not in self.directory:
            return
        page = self._exchange(_enumerate_document(parent), COMMANDS["0.44"], self._device_number, 3)
        parents = [v for p, v in _fields(page) if p == "0.44/19.10/19.11/1.21/21.27" and v is not None]
        if parents == [parent]:
            return candidates, parent, page

    def _listen(self, key, baseline):
        from .stream import events, subscribe
        envelope = _envelope("sync", next(self._numbers), sess31=self._device_number, p38=4)
        try:
            frame = request(envelope, subscribe(key, baseline, self.options))
            with self._send(frame, COMMANDS["0.44"], streaming=True) as response:
                for event in events(response.iter_bytes(), correlation(envelope), source=key):
                    auth.current_session(self._binding)
                    yield event
        except (ValueError, KeyError, ImportError) as exc:
            # The optional stream may be unsupported even when ordinary
            # reads succeed. No stream document is written to the mailbox.
            raise MailError("Stream unavailable.", code="stream_unavailable") from exc

    def folder_index(self):
        self.directory = {**self.references.folders(), **directory.load(self.account),
                          **self.references.named_folders()}
        return self.directory

    def select_window(self, scope, size):
        self.scope = scope
        self.page_limit = min(2000, size) if size > 0 and scope != "all" else PAGE_LIMIT

    @classmethod
    def _folder_state(cls):
        return auth.STATE / "hx_live_folders.json"

    @classmethod
    def _load_folders(cls, account):
        try:
            data = storage.read_json(cls._folder_state())
            if not isinstance(data, dict) or data.get("account") != account:
                raise ValueError
            return {int(k): bytes.fromhex(v) for k, v in data.get("folders", {}).items()
                    if int(k) in cls.LEARNED_CLASSES and isinstance(v, str)}
        except (OSError, ValueError):
            return {}

    def _store_folders(self):
        payload = {"account": self.account,
                   "folders": {str(k): v.hex() for k, v in self._folders.items()}}
        storage.write_json(self._folder_state(), payload)

    def _learn_folders(self, document):
        """Record Drafts/Sent folder keys from any reply that carries them."""
        try:
            last_key = None
            learned = False
            for path, value in _fields(document):
                if path.endswith("1.21/21.27") and isinstance(value, bytes):
                    last_key = value
                elif (path.endswith("1.21/0.8") and isinstance(value, int)
                      and value in self.LEARNED_CLASSES and last_key):
                    if self._folders.get(value) != last_key:
                        self._folders[value] = last_key
                        learned = True
                elif path.endswith("1.21") and value is None:
                    last_key = None
            if learned:
                self._store_folders()
        except ValueError:
            pass

    def _checkpoint(self):
        stamp = _time.strftime("%a, %d %b %Y %H:%M:%S GMT", _time.gmtime())
        return (f"1:{self._device.lower()}|2:{str(_uuid.uuid4()).upper()}"
                f"|3:resS/resE/|4:0/0/|5:0|6:{stamp}")

    def _send(self, frame, command, *, retry_unauthorized=False, streaming=False):
        oid, tid = self.account.rsplit(".", 1)
        for force in (False, True):
            active = auth.current_session(self._binding)
            token = auth._token(active, force_refresh=force)
            auth.current_session(self._binding)
            headers = {"Authorization": "Bearer " + token,
                       "Content-Type": "application/http.wbxml",
                       "Accept": "application/http.wbxml",
                       "User-Agent": USER_AGENT,
                       "x-anchormailbox": f"OID:{oid}@{tid}",
                       "x-osapi-protocol": "HttpSockets:1.1",
                       "x-commandid": str(command),
                       "x-requestid": (f"{str(_uuid.uuid4()).upper()}_0_{self._device}"
                                       f"_{self._session_id}_{next(self._counter)}")}
            if streaming:
                # This is a header on the POST. Without it the service returns
                # one application/httpsocket.wbxml.frame and closes the reply.
                headers["Connect"] = "GET"
                headers["x-longrunning"] = "1"
                return self._stream(frame, headers)
            headers["x-checkpoint"] = self._checkpoint()
            try:
                transport = self._read_pool or self._pool or requests
                res = transport.post(auth.HX_ENDPOINT, data=frame, timeout=(10, 60),
                                     allow_redirects=False, headers=headers)
            except requests.RequestException:
                raise MailError("Could not reach the Hx gateway.", code="hx_network_error") from None
            if res.status_code == 200:
                auth.current_session(self._binding)
                return res.content
            if res.status_code == 403:
                raise MailError("Exchange denied Hx access.", code="hx_access_denied")
            if res.status_code != 401:
                raise MailError("Hx gateway rejected the request.", code="hx_http_error")
            if not retry_unauthorized:
                raise auth.LoginRequired("Hx request rejected. Check mailbox state before retrying.")
        raise auth.LoginRequired("The HX gateway rejected the refreshed session. Run ./mail login.")

    @contextmanager
    def _stream(self, frame, headers):
        import httpx
        try:
            with httpx.Client(http2=True, follow_redirects=False, timeout=httpx.Timeout(90, connect=10, read=600)) as http:
                with http.stream("POST", auth.HX_ENDPOINT, content=frame, headers=headers) as response:
                    auth.current_session(self._binding)
                    if response.status_code == 401:
                        raise auth.LoginRequired("Sign in with the CLI.")
                    if response.status_code != 200:
                        raise MailError("Subscription rejected.", code="hx_http_error")
                    media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                    if media != "application/httpsocket.wbxml":
                        raise MailError("No streaming response.", code="stream_unavailable")
                    yield response
        except httpx.HTTPError:
            raise MailError("Subscription interrupted.", code="hx_network_error") from None

    def _exchange(self, application, command, sess31, p38):
        envelope = _envelope("sync", next(self._numbers), sess31=sess31, p38=p38)
        frame = request(envelope, application)
        reply = self._send(frame, command, retry_unauthorized=True)
        operation = next(_fields(application))[0]
        return validated_reply(reply, correlation(envelope), operation, self.accept)

    def _bootstrap(self):
        # Automatic device-policy acknowledgement. No one can touch this.
        # Exchange answers a first initialization with its own challenge
        # (status 16) plus a device session number in 14.56; the
        # acknowledgement repeats the initialization with 14.55=1 and that
        # number, and Exchange confirms compliance with status 0 and a
        # rotated number in 14.57 before any mailbox data is read. Verified
        # live 2026-12-14: the acknowledged session kept returning status 0
        # for every later exchange and the compliance outlived the session.
        # A challenge without a device number stays terminal: compliance is
        # never reported without Exchange issuing the terms to meet.
        envelope = _envelope("sync", next(self._numbers), sess31=EMPTY, p38=4)
        reply = self._send(request(envelope, _init_document()), COMMANDS["224.59"],
                           retry_unauthorized=True)
        reply_envelope, document = split(reply, allow_empty=True)
        if correlation(reply_envelope) != correlation(envelope):
            raise MailError("Hx reply did not match the request.", code="hx_reply_mismatch")
        status = service_status(reply_envelope)
        issued = [v for path, v in _fields(document) if path == "224.59/14.56"
                  and isinstance(v, str) and v.strip()] if document else []
        if status == 16 and issued:
            document = self._exchange(_init_document(True, issued[0]), COMMANDS["224.59"],
                                      issued[0], 4)
            rotated = [v for path, v in _fields(document)
                       if path == "224.59/14.57" and isinstance(v, str) and v.strip()]
            self._device_number = rotated[-1] if rotated else issued[0]
        elif status == 16:
            raise MailError("Device policy compliance required.", code="hx_policy_required")
        elif status == 0:
            # Already compliant: no device number is issued and 255.31 is
            # optional. Verified live for enumeration and 13.31 body fetches.
            self._device_number = None
        else:
            raise MailError("Hx service did not confirm initialization.",
                            code="hx_service_error")

    def initial_documents(self):
        self._ensure_initialized()
        targets = {"inbox": None}
        targets.update({self.LEARNED_CLASSES[c]: k for c, k in self._folders.items()})
        for fid, (key, meta) in self.directory.items():
            role = meta["folder"]
            if role != "inbox" and (role in ("drafts","sentitems") or self.scope in ("all", "unknown", fid, role)):
                targets[role if role != "unknown" else fid] = key
        if self.scope in self.directory:
            targets = {self.scope: self.directory[self.scope][0]}
        elif self.scope in targets:
            targets = {self.scope: targets[self.scope]}
        elif self.scope == "unknown":
            targets = {f: k for f, k in targets.items() if f.startswith("hx-folder:")}
        elif self.scope not in (None, "all"):
            raise MailError("Folder has no live reference.", code="folder_not_discovered")
        if not targets:
            raise MailError("No live folder references.", code="folder_not_discovered")
        for key in dict.fromkeys(targets.values()):
            request_doc = _enumerate_document(key, limit=self.page_limit,
                                              days=365 if self.page_limit > PAGE_LIMIT else 60)
            doc = self._exchange(request_doc, COMMANDS["0.44"], self._device_number, 3)
            parents = [v for p,v in _fields(doc) if p == "0.44/19.10/19.11/1.21/21.27" and v is not None]
            if key is not None and parents != [key]:
                raise MailError("Unexpected folder in response.", code="hx_reply_mismatch")
            if self._pool is not None and len(parents) == 1 and len(targets) == 1:
                self._baseline = parents[0], doc
            yield doc

    def envelope(self, operation):
        if operation not in COMMANDS:
            raise MailError("Unsupported Hx operation.", code="unsupported_hx_operation")
        self._ensure_initialized()
        family = {"32.36": "search", "6.55": "fetch"}.get(operation, "sync")
        return _envelope(family, next(self._numbers), sess31=self._device_number, p38=3)

    def post(self, frame):
        _, application = split_request(frame)
        root = next(_fields(application))[0]
        command = COMMANDS.get(root)
        if command is None:
            raise MailError("Unsupported Hx operation.", code="unsupported_hx_operation")
        # Never resubmit a mailbox mutation, even on an authentication error.
        # The channel validates the first response and the caller reconciles it.
        reply = self._send(frame, command)
        if root in {"13.31", "2.6", "1.62"}:
            try:
                _, document = split(reply)
                self._learn_folders(document)
            except ValueError:
                pass
        return reply

    def accept(self, reply_envelope):
        return service_status(reply_envelope) == 0


@contextmanager
def provider():
    """Open one live Hx session for the current signed-in account."""
    settings = auth.session()
    yield LiveSession(settings)
