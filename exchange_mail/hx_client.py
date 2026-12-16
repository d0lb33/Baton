"""Session-scoped Hx mail operations for an authenticated application channel.

One instance per mailbox and channel. Portable references are private mail data.
The channel exchanges one application document at a time and must validate
the service envelope and status before returning a reply. Never retry writes.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import re
import time
from typing import Callable

from . import MailError, compose, drafts, hx, hx_attachments, hx_wire, hx_search, message_refs, profiles
from . import bulk, hx_categories, read_cache, send_confirmation, signatures
from .cache import Mailbox, hx_account
from .hx_flows import is_mail_document

# Target the observed five-file, roughly 5 MiB download groups. Metadata sizes
# are estimates. Only the returned chunks establish the file length.
_FILE_BUDGET = 5 * 1024 * 1024


def _batches(pending, estimates):
    group, remaining = [], _FILE_BUDGET
    for file_id in pending:
        size = estimates.get(file_id) or _FILE_BUDGET
        group.append(file_id)
        if size > remaining:
            yield group, remaining
            group, remaining = [], _FILE_BUDGET
        elif size == remaining or len(group) == 5:
            yield group, None
            group, remaining = [], _FILE_BUDGET
        else:
            remaining -= size
    if group:
        yield group, None


# Direct MessageData children observed on self-test messages. Unknown
# recipient collections, including any Cc or Bcc sibling, disallow submission.
_SELF_FIELDS = frozenset("""
1.13 21.27 22.25 19.29 21.48 2.50 2.51 2.52 0.54 2.55 2.49 1.52
30.21 30.22 1.51 2.58 3.37 0.35 1.21 9.5 9.7 9.27 29.60 18.21
32.28 22.13 22.36 22.37 17.54 33.46 26.62 39.55 70.8 70.37 70.57 70.16
""".split())


def _content_hash(subject, body, address):
    prefix = address + "\0" if address else ""
    return sha256((prefix + subject + "\0" + body).encode()).hexdigest()


def _only_recipient(raw, msg, address):
    return (raw.get("detail_tags", set()) <= _SELF_FIELDS
            and len(raw.get("to", [])) == 1 and msg.get("to") == [address]
            and not raw.get("cc") and not raw.get("bcc") and not raw.get("reply_to")
            and drafts.matches(msg, {"to": [address]})
            and msg.get("partial") is False and msg.get("truncated") is False)


def _saved_audience(raw, msg):
    """Require complete decoded address lists and attachment metadata for review."""
    if (not raw.get("detail_tags", set()) <= _SELF_FIELDS | {"1.54", "1.55", "2.56"}
            or msg.get("partial") is not False or msg.get("truncated") is not False
            or msg.get("recipients_incomplete") or not any(msg.get(k) for k in drafts.ROLES)
            or len(raw.get("files", [])) != len(msg.get("attachments", []))
            or bool(msg.get("has_attachments")) != bool(msg.get("attachments"))):
        raise MailError("Cannot verify all recipients or files. Review in Outlook.", code="send_review_required")
    groups = drafts.recipients(*(msg.get(role, []) for role in drafts.ROLES))
    if not drafts.matches(msg, groups):
        raise MailError("Check duplicate recipients in Outlook.", code="send_review_required")
    if msg.get("reply_to"):
        drafts.recipients(msg["reply_to"])
    return groups


def _invalid():
    return MailError("Unexpected Hx mail reply.", code="invalid_hx_reply")


def _decode(document, *, single=False):
    try:
        records = hx._records(document)
        if single and len(records) != 1:
            raise _invalid()
        for raw in records:
            if (("files" in raw and "detail_key" not in raw)
                    or raw.get("detail_key", raw.get("key")) != raw.get("key")
                    or raw.get("detail_parent", raw.get("parent")) != raw.get("parent")):
                raise _invalid()
        return [(raw, msg) for raw in records if (msg := hx._message(raw))]
    except (ValueError, OverflowError):
        raise _invalid() from None


def _draft_key(reply):
    """Check matching immutable IDs and the observed Outlook ID types.

    The four Type fields describe identifiers. Service status belongs to
    the envelope and a successful save still requires a fresh readback.
    """
    types = {"2.6/" + group + "/0.8" for group in ("2.18", "0.6", "13.40", "18.49")}
    values = {}
    for path, value in hx._fields(reply):
        if path in ("2.6/21.45", "2.6/21.33") or path in types:
            if value is None:
                if path in values:
                    raise _invalid()
                values[path] = None
            elif values[path] is not None:
                raise _invalid()
            else:
                values[path] = value
    key = values.pop("2.6/21.45", None)
    if (not isinstance(key, bytes) or not key or key != values.pop("2.6/21.33", None)
            or not types.issubset(values) or any(v != 0 for v in values.values())):
        raise _invalid()
    return key


# Each change also needs a fresh message readback.
TOOL_OPERATIONS = {
    "list_categories": ("6.55",), "create_category": ("6.55", "26.22"),
    "delete_category": ("6.55", "26.23"),
    "set_category": ("26.16", "13.31"), "set_flag": ("2.32", "13.31"),
    "create_folder": ("2.19",), "rename_folder": ("4.50",), "delete_folder": ("4.30", "2.26"),
    "delete_folders": ("4.30", "2.26"),
    "delete_message": ("4.30", "4.45", "13.31"), "delete_messages": ("4.30", "4.45", "13.31"),
    "read_message": ("13.31",), "read_messages": ("13.31",), "list_attachments": ("13.31",),
    "get_message_reference": ("13.31",),
    "read_attachment": ("2.34", "13.31"), "download_attachments": ("2.34", "13.31"),
    "preview_reply": ("13.31",), "create_reply_draft": ("2.6", "13.31"),
    "create_draft": ("2.6", "13.31"), "create_self_draft": ("2.6", "13.31"),
    "update_draft": ("2.6", "13.31"), "send_to_self": ("1.62", "13.31"),
    "send_draft": ("1.62", "13.31"),
    "move_message": ("4.45", "13.31"), "set_read_state": ("2.28", "13.31"),
    "attach_file": ("0.34", "2.34", "13.31"), "attach_from_message": ("0.34", "2.34", "13.31"),
    "remove_attachment": ("0.41", "13.31"),
}
TOOL_OPERATIONS.update({name: TOOL_OPERATIONS[single] for name, single in bulk.TOOLS.items()})


class HxClient:
    def __init__(self, db, account: str, exchange: Callable[[bytes], bytes],
                 options: hx_wire.FetchOptions, *, operations=None, page_limit=None):
        if not account:
            raise ValueError("missing Hx account")
        self.cache = Mailbox(db, hx_account(account))
        self.own_addresses = ()
        if page_limit is not None and (type(page_limit) is not int or page_limit < 1):
            raise ValueError("invalid provider page limit")
        self.page_limit = page_limit
        self.operations = frozenset(operations) if operations is not None else None
        self._exchange = exchange
        self._options = options
        self._items = {}
        self._parents = {}
        self._non_droppable = set()
        self._files = {}
        self.references = None
        self.folder_keys = {}
        self.directory_ids = None
        self.confirmed_moves = {}
        self.second_reader = None
        self.search_coverage = None

    @property
    def supports_search(self):
        return self.operations is not None and "32.36" in self.operations

    def query_mail(self, source, *, auto_page=False, include_categories=False, check_cancelled=None, **args):
        """Keep the search page and its cursor independent of optional label lookups."""
        origin, rows = self._query_page(source, auto_page=auto_page, **args)
        if include_categories and source != "local":
            missing = {r["local_id"]: r for r in rows if r.get("categories") is None}
            if missing:
                self._fill_categories(missing, check_cancelled)
                if self.search_coverage is not None:
                    self.search_coverage["category_lookups"] = sum(
                        r.get("categories_error") != "skipped" for r in missing.values())
        return origin, rows

    def _query_page(self, source, *, auto_page, **args):
        """Only reuse a complete recent server result when the local matches agree."""
        db = self.cache.db
        self.search_coverage = None
        if source == "local":
            return "hx-cache", self.cache.search(**args, outlook=True)
        bounds = hx_search.bounds(args.get("received_after", ""), args.get("received_before", ""),
                                  args.get("time_zone", "local"))
        key = self.cache.account, sha256(json.dumps(
            [bounds, {k: v for k, v in args.items() if k not in ("limit", "offset")}], sort_keys=True
        ).encode()).hexdigest()
        if source == "auto" and not args["offset"]:
            local = read_cache.search(self, args)
            if local:
                rows, self.search_coverage = local
                return "hx-cache", rows
            try:
                cached = self.cache.search(**dict(args, limit=args["limit"] + 1), outlook=True)
            except MailError as exc:
                if exc.code not in ("unsupported_local_query", "invalid_query"):
                    raise
                cached = []
            recent = db.execute("""
                SELECT ids,fetched FROM hx_query_results WHERE account=? AND digest=? AND fetched>? AND fetched<=?
            """, (*key, time.time() - 120, time.time())).fetchone()
            if recent and cached and len(cached) <= args["limit"]:
                ids = json.loads(recent["ids"])
                by_id = {m["local_id"]: m for m in cached}
                if set(ids) == set(by_id):
                    self.search_coverage = dict(partial=False, next_offset=None, checked_at=recent["fetched"])
                    return "hx-cache", [by_id[k] for k in ids]
        rows = self._search_pages(args, bounds, auto_page)
        if not args["offset"]:
            with db:
                db.execute("DELETE FROM hx_query_results WHERE (account=? AND digest=?) OR fetched<?",
                           (*key, time.time() - 120))
                if rows and not self.search_coverage["partial"]:
                    db.execute("INSERT INTO hx_query_results VALUES(?,?,?,?)",
                               (*key, time.time(), json.dumps([r["local_id"] for r in rows])))
        return "hx-search", rows

    def _search_pages(self, args, bounds, auto_page):
        low, high = bounds
        params = dict(args)
        params.pop("time_zone", None)
        if low or high:
            params["received_after"], params["received_before"] = hx_search.server_days(low, high)
            params["namespace"] = ["calendar", low, high]
        rows = []
        skipped = 0
        for page in range(1, 6):
            params["limit"] = args["limit"] - len(rows)
            for row in self.search(**params):
                stamp = row.get("received", "")[:19]
                if (low or high) and not stamp:
                    skipped += 1
                    continue
                if (not low or low <= stamp) and (not high or stamp < high):
                    rows.append(row)
            coverage = self.search_coverage
            skipped += coverage.get("skipped_hits", 0)
            cursor = coverage.get("next_offset")
            if not auto_page or cursor is None or len(rows) >= args["limit"]:
                break
            params["offset"] = cursor
        if page > 1:
            coverage["pages"] = page
        if skipped:
            coverage.update(skipped_hits=skipped, partial=True)
        return rows

    def search(self, query="", *, folder="all", limit=20, offset=0, namespace=None, **filters):
        """Use only this query's results, in service order, even for older messages."""
        self.require("32.36")
        text = hx_search.expression(query, **filters)
        scope = self.cache.resolve_folder(folder)
        key = None
        if scope != "all":
            available = {**self.folder_keys, **self._parents}
            matches = ({available[scope]} if scope in available else
                       {available[f["folder_id"]] for f in self.cache.folders()
                        if f["folder_id"] in available and scope in (f["folder_id"], f["folder"])})
            if len(matches) != 1 or scope == "unknown":
                raise MailError("Select a known folder from list_folders.", code="folder_not_discovered")
            key = matches.pop()
        if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
            raise MailError("Search accepts 1–100 results per page.", code="invalid_page")
        cursor = hx_search.Continuation(self.cache, text, scope, offset, namespace)
        request = hx_wire.search(text, folder=key, limit=limit, offset=offset, search_ids=cursor.ids)
        response = self._call(request, "32.36")
        coverage = hx_search.page(request, response, offset)
        records = _decode(response)
        if namespace is not None:
            hits = sum(v is None and p == "32.36/32.38/32.39/20.54" for p, v in hx._fields(response))
            coverage["skipped_hits"] = max(0, hits - len(records))
        if len(records) > limit or (key and any(raw.get("parent") != key for raw, _ in records)):
            raise _invalid()
        if coverage["next_offset"] is not None and coverage["next_offset"] > 10000:
            coverage.update(next_offset=None, limit_reached=True)
        ids = [k for k in dict.fromkeys(self._store(records, search_hit=True)) if k not in cursor.seen]
        cursor.save(ids, coverage["next_offset"])
        self.search_coverage = coverage
        by_id = {row["local_id"]: row for row in self.cache.search(local_ids=ids, limit=1000)}
        return self._references_for_rows([by_id[k] for k in ids])

    def supports(self, *roots):
        return self.operations is None or self.operations.issuperset(roots)

    def require(self, *roots):
        if not self.supports(*roots):
            raise MailError("This Hx provider does not support the requested operation.",
                            code="unsupported_hx_operation")

    def require_tool(self, name):
        self.require(*TOOL_OPERATIONS.get(name, ()))

    @property
    def coverage(self):
        if self.page_limit is None:
            return None
        return {"partial": True, "page_limit": self.page_limit, "session_messages": self.session_count}

    def _call(self, request, root, *, changed_local=None):
        self.require(root)
        if root not in ("4.30", "6.55", "13.31", "2.34", "32.36"):
            # Invalidate before an attempted mutation, including uncertain outcomes.
            read_cache.invalidate(self.cache, local=changed_local)
        try:
            reply = self._exchange(request)
        except MailError:
            raise
        except Exception:
            raise MailError("Hx channel request failed.", code="hx_channel_error") from None
        if not isinstance(reply, bytes):
            raise _invalid()
        try:
            if next(hx._fields(reply))[0] != root:
                raise _invalid()
        except (StopIteration, ValueError):
            raise _invalid() from None
        return reply

    def _store(self, records, folders=(), *, search_hit=False):
        staged = []
        with self.cache.db:
            for _, folder in folders:
                self.cache._store_folder(folder)
            for raw, msg in records:
                msg.pop("_body_version", None)
                # ChangeKey and MessageBodyChangeKey occupy adjacent positions
                # in the observed MessageHeader. Never persist raw markers.
                version = tuple(raw.get(k) for k in ("header_change", "body_change", "modified_ticks"))
                if (all(type(v) is int and v > 0 for v in version)
                        and not msg.get("partial") and not msg.get("truncated")):
                    msg["change_key"] = sha256(str(version).encode("ascii")).hexdigest()
                files = {hx_attachments.file_id(f["key"]): f["key"]
                         for f in raw.get("files", ()) if hx_attachments.metadata(f)}
                local = self.cache._store(msg.get("folder", "unknown"), msg, full=True,
                                          reuse_body="detail_key" not in raw, search_hit=search_hit)
                if ("detail_key" in raw and "body" in msg) or msg.get("change_key"):
                    read_cache.remember_detail(self.cache, local)
                staged.append((local, raw, msg, files))
        for key, folder in folders:
            folder_id = folder["folder_id"]
            if self.references and folder.get("display_name"):
                self.references.save_folder(key, folder)
            self._parents[folder_id] = key
            if folder.get("droppable") is True:
                self._non_droppable.discard(folder_id)
            else:
                self._non_droppable.add(folder_id)
        for local, raw, msg, files in staged:
            self._items[local] = raw["key"]
            if "folder_id" in msg:
                self._parents[msg["folder_id"]] = raw["parent"]
            self._files[local] = files
        if self.references and staged:
            self.references.remember(
                (raw["key"] for _, raw, _, _ in staged),
                {(raw["parent"], msg["folder"]) for _, raw, msg, _ in staged if msg.get("folder_id")})
        return [local for local, *_ in staged]

    def ingest(self, document):
        """Seed the session with a fresh mailbox sync, search or fetch reply."""
        return self.ingest_batch((document,))

    def refresh_batch(self, documents):
        self.confirmed_moves.clear()
        self._items.clear()
        self._files.clear()
        self._parents.clear()
        self._non_droppable.intersection_update(self.folder_keys)
        return self.ingest_batch(documents)

    def confirm_moves(self, missing, result):
        """Only store matching items, keeping them out of the watched window."""
        candidates, parent, page = result
        if not page.startswith(hx.HEADER) or next(hx._fields(page))[0] != "0.44":
            return
        records = [(raw, msg) for raw, msg in _decode(page)
                   if raw["key"] in missing and raw["key"] in candidates and raw.get("parent") == parent]
        for local in self._store(records):
            self.confirmed_moves[local] = hx._folder_id(parent)
            self._items.pop(local, None)
            self._files.pop(local, None)

    def ingest_batch(self, documents):
        """Decode the complete initial result before changing the account cache."""
        records, folders = [], []
        for document in documents:
            if not is_mail_document(document):
                raise _invalid()
            records.extend(_decode(document))
            try:
                folders.extend(hx._folder_updates(document))
            except ValueError:
                raise _invalid() from None
        try:
            return self._store(records, folders)
        except ValueError:
            raise _invalid() from None

    def folders(self):
        """Keep the current summary window separate from the historical cache."""
        if self.directory_ids is not None:
            return [r for r in self.cache.folders() if r["folder_id"] in self.directory_ids]
        rows = self.cache.db.execute("""
            SELECT json_extract(summary,'$.folder_id') AS parent FROM messages
            WHERE account=? AND id IN (SELECT value FROM json_each(?))
        """, (self.cache.account, json.dumps(list(self._items))))
        counts = Counter(row["parent"] for row in rows)
        return [dict(folder, session_messages=counts[folder["folder_id"]])
                for folder in self.cache.folders()]

    def summary_versions(self, folder):
        """Compare only fresh summaries, ignoring changes in locally cached body availability."""
        versions = {}
        for offset in range(0, self.session_count, 1000):
            rows = self.cache.search(folder=folder, limit=1000, offset=offset, local_ids=self._items)
            for row in rows:
                row.pop("body_cached", None)
                versions[row["local_id"]] = sha256(json.dumps(row, sort_keys=True).encode()).digest()
            if len(rows) < 1000:
                break
        return versions

    def list_messages(self, folder, limit=20, offset=0):
        """Exclude older cached rows without a current session reference."""
        folder = self.cache.resolve_folder(folder)
        if (self.page_limit is not None and offset >= self.page_limit
                and not (folder in ("all", "unknown") and offset < self.session_count)):
            raise MailError("Offset is beyond the provider's current page. More mail may exist.",
                            code="hx_page_unavailable")
        rows = self.cache.search(folder=folder, limit=limit, offset=offset, local_ids=self._items)
        result = self._references_for_rows(rows)
        if not offset:
            read_cache.remember_window(self.cache, folder, (r["local_id"] for r in result),
                                       requested=min(limit, self.page_limit or 0))
        return result

    def _references_for_rows(self, rows):
        """Include portable IDs only on live results, outside the stored summaries."""
        for row in rows:
            key = self._items[row["local_id"]]
            if row["id"] != "hx:" + sha256(key).hexdigest():
                raise _invalid()
            row.update(account=profiles.active, email_id=message_refs.encode(self.cache.account, key))
        return rows

    def sync(self, folder, limit, include_files=False):
        """Fill the current page, keeping fresh reads for unversioned or incomplete data."""
        rows = self.list_messages(folder, limit)
        files = 0
        for row in rows:
            if (row.get("change_key") and row["body_cached"] and
                    (not include_files or row.get("has_attachments") is False)):
                continue
            local = row["local_id"]
            message = self.read(local)
            if include_files:
                ids = [a["id"] for a in message.get("attachments", [])]
                self.cache_files(local, ids)
                files += len(ids)
        return {"messages": len(rows), "files": files}

    @property
    def session_count(self):
        return len(self._items)

    def _key(self, local):
        if type(local) is not int or local not in self._items:
            raise MailError("Refresh this message in the current Hx session.",
                            code="hx_reference_required")
        return self._items[local]

    def _fetch_key(self, key):
        doc = self._call(hx_wire.fetch(key, self._options), "13.31")
        records = _decode(doc, single=True)
        if len(records) != 1:
            raise _invalid()
        raw, msg = records[0]
        if raw["key"] != key or raw.get("detail_key") != key or not msg.get("folder_id"):
            raise _invalid()
        return raw, msg

    def _self_address(self):
        if len(self.own_addresses) != 1:
            raise MailError("Cannot verify a single self-test address.", code="send_conflict")
        return drafts.recipients(self.own_addresses)["to"][0]

    def _verify_logo(self, raw, footer):
        files = [f for f in raw.get("files", []) if f.get("content_id") == footer.content_id]
        if (len(files) != 1 or files[0].get("inline") != 1 or files[0].get("name") != footer.filename
                or self._download(files[0]["key"]) != footer.png):
            raise MailError("The embedded signature image could not be verified.", code="signature_conflict")
        return hx_attachments.file_id(files[0]["key"])

    def _saved_content(self, item, prepared, footer):
        """Check the saved HTML before adding an inline file. Never retry a failed upload."""
        raw, msg = self._fetch_key(item)
        if not footer or not footer.png:
            return raw, msg
        if (msg.get("is_draft") is not True or msg.get("folder") != "drafts"
                or msg.get("partial") or msg.get("truncated") or not prepared.matches(raw, msg)):
            raise _invalid()
        files = raw.get("files", [])
        if any(f.get("content_id") == footer.content_id or f.get("name") == footer.filename for f in files):
            self._verify_logo(raw, footer)
            return raw, msg
        doc = hx_wire.create_attachment(item, footer.filename, footer.png, "image/png", content_id=footer.content_id)
        key = self._upload_key(doc)
        after, saved = self._fetch_key(item)
        if (key in {f["key"] for f in files}
                or {f["key"] for f in after.get("files", [])} != {f["key"] for f in files} | {key}
                or self._verify_logo(after, footer) != hx_attachments.file_id(key)):
            raise _invalid()
        return after, saved

    def _upload_key(self, doc):
        reply = self._call(doc, "0.34")
        refs = [v for path, v in hx._fields(reply) if path == "0.34/21.27"]
        if len(refs) != 2 or refs[0] is not None or not isinstance(refs[1], bytes) or not refs[1]:
            raise _invalid()
        return refs[1]

    def draft(self, subject, body, *, request_id, to_self=False, to=(), cc=(), bcc=(), blank_local_id=None,
              body_format="plain", signature="auto"):
        """Save an unsent draft. Reserve the retry key before the first write."""
        self.require_tool("create_draft")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 256:
            raise MailError("Provide a stable draft request ID.", code="invalid_request_id")
        if (not isinstance(subject, str) or not subject.strip() or not isinstance(body, str)
                or type(to_self) is not bool or any(c in subject for c in "\r\n")):
            raise MailError("Provide a draft subject and text body.", code="invalid_draft")
        # Validate the whole payload before allocating anything.
        body = compose.normalized(body)
        footer = None if to_self else signatures.select(self.cache.account, signature)
        if footer:
            if footer.png:
                self.require_tool("attach_file")
            body = footer.strip_copy(body)
        prepared = hx.prepare_draft(subject, body, body_format=body_format, signature=footer)
        if len(prepared.fields) > hx.MAX_DOCUMENT - 8192:
            raise MailError("Draft exceeds the Hx document limit.", code="invalid_draft")
        groups = drafts.recipients(to, cc, bcc)
        addressed = any(groups.values())
        if addressed and to_self:
            raise MailError("Self-tests use a fixed recipient.", code="invalid_draft")
        address = self._self_address() if to_self else None
        if address:
            groups = drafts.recipients([address])
        digest = (drafts.fingerprint(subject=subject, body=body, recipients=groups, body_format=body_format,
                                    signature=footer)
                  if addressed or footer or body_format == "markdown"
                  else _content_hash(subject, body, address))
        if addressed and len(hx_wire.save_draft(prepared.fields, item=b"x", recipients=groups)) > hx.MAX_DOCUMENT - 4096:
            raise MailError("Draft exceeds the Hx document limit.", code="invalid_draft")
        if blank_local_id is not None:
            if to_self or not addressed:
                raise MailError("Use a new addressed draft for recovery.", code="invalid_draft")
            item = self._stored_key(blank_local_id)
        key, existing = drafts.reserve(self.cache, request_id, digest)
        if existing is not None:
            if blank_local_id is not None and existing != blank_local_id:
                raise MailError("Request already used for another draft.", code="request_conflict")
            return {"local_id": existing, "outcome": "previously_confirmed"}
        try:
            if blank_local_id is None:
                item = _draft_key(self._call(hx_wire.draft("", ""), "2.6"))
                if item in self._items.values():
                    raise _invalid()
            raw_blank, blank = self._fetch_key(item)
            if blank_local_id is not None and (
                    self.cache._row(blank_local_id)["remote_id"] != blank["id"]
                    or blank.get("is_draft") is not True or blank.get("parent_index_hash")
                    or blank.get("has_attachments") or raw_blank.get("files") or raw_blank.get("reply_to")
                    or blank.get("partial") is not False or blank.get("truncated") is not False):
                raise _invalid()
            if (blank.get("folder") != "drafts" or blank["subject"] or blank.get("body") != ""
                    or blank.get("is_draft") is False or not drafts.matches(blank, {})
                    or blank.get("partial") or blank.get("truncated")
                    or blank.get("attachments") or blank.get("preview")):
                raise _invalid()
            ack = self._call(hx_wire.save_draft(prepared.fields, item=item,
                                                recipients=groups if addressed or to_self else None), "2.6")
            if _draft_key(ack) != item:
                raise _invalid()
            raw, msg = self._saved_content(item, prepared, footer)
            if (msg.get("folder") != "drafts" or msg["folder_id"] != blank["folder_id"]
                    or msg.get("is_draft") is False
                    or (not _only_recipient(raw, msg, address) if to_self else not drafts.matches(msg, groups))
                    or msg.get("partial") or msg.get("truncated")
                    or msg["subject"] != subject or not prepared.matches(raw, msg)):
                raise _invalid()
            local, = self._store([(raw, msg)])
            drafts.confirm(self.cache, key, local)
        except Exception:
            raise MailError("Draft unconfirmed. Check Drafts for a partial or completed item.",
                            code="draft_unconfirmed") from None
        return {"local_id": local, "outcome": "saved", "draft_revision": msg.get("draft_revision"),
                **({"signature": footer.slot} if footer else {}), **(groups if addressed else {})}

    def reply(self, identifier, *, reply_all=False, body=None, request_id=None, quote=True, body_format="plain",
              signature="auto"):
        """Preview an audience or save a native unsent reply bound to the exact parent."""
        preview = body is None and request_id is None
        self.require_tool("preview_reply" if preview else "create_reply_draft")
        if (type(reply_all) is not bool or type(quote) is not bool or
                (not preview and (not isinstance(body, str) or not body.strip() or "\0" in body))):
            raise MailError("Provide a nonempty reply body.", code="invalid_draft")
        raw_parent, original = self._read_record(identifier)
        parent = self._key(original["local_id"])
        plan = drafts.plan(original, self.own_addresses, reply_all)
        if preview:
            return plan
        body = compose.normalized(body)
        footer = signatures.select(self.cache.account, signature, reply=True)
        if footer:
            if footer.png:
                self.require_tool("attach_file")
            body = footer.strip_copy(body)
        content = drafts.quoted_body(original, body) if quote else body
        prepared = hx.prepare_draft(plan["subject"], content, body_format=body_format,
                                    original_html=raw_parent.get("html") if quote else None, signature=footer)
        document = hx_wire.save_draft(prepared.fields, parent=parent, reply_all=reply_all, recipients=plan)
        if len(document) > hx.MAX_DOCUMENT:
            raise MailError("Reply exceeds the Hx document limit.", code="invalid_draft")
        digest = drafts.fingerprint(parent=original["id"], reply_all=reply_all, quote=quote, content=content,
                                    subject=plan["subject"], to=plan["to"], cc=plan["cc"], body_format=body_format,
                                    signature=footer)
        key, existing = drafts.reserve(self.cache, request_id, digest)
        if existing is not None:
            return dict(plan, local_id=existing, outcome="previously_confirmed")
        try:
            item = _draft_key(self._call(document, "2.6"))
            if item in self._items.values():
                raise _invalid()
            raw, msg = self._saved_content(item, prepared, footer)
            verified = drafts.parent_verified(original, msg)
            if (msg.get("folder") != "drafts" or msg.get("is_draft") is not True
                    or msg.get("truncated") or msg.get("partial") or not drafts.matches(msg, plan)
                    or verified is False
                    or msg["subject"] != plan["subject"] or not prepared.matches(raw, msg)):
                raise _invalid()
            local, = self._store([(raw, msg)])
            drafts.confirm(self.cache, key, local)
        except Exception:
            raise MailError("Reply unconfirmed. Inspect Outlook Drafts before retrying.",
                            code="draft_unconfirmed") from None
        return dict(plan, local_id=local, outcome="saved", parent_verified=verified,
                    draft_revision=msg.get("draft_revision"), **({"signature": footer.slot} if footer else {}))

    def send_to_self(self, local, *, expected_subject, expected_body, attachment_ids):
        """Submit only a self-addressed draft created here. Never retry a submission."""
        self.require_tool("send_to_self")
        key = self._key(local)
        account = self.cache.account
        db = self.cache.db
        if (not isinstance(expected_subject, str) or not isinstance(expected_body, str)
                or not isinstance(attachment_ids, list) or not all(isinstance(k, str) for k in attachment_ids)
                or len(set(attachment_ids)) != len(attachment_ids)):
            raise MailError("Confirm the draft contents and exact attachment IDs.", code="invalid_arguments")
        address = self._self_address()
        digest = _content_hash(expected_subject, expected_body, address)
        if not db.execute("""SELECT 1 FROM hx_draft_requests
                WHERE account=? AND local_id=? AND content_hash=?""", (account, local, digest)).fetchone():
            raise MailError("This is not the confirmed self-addressed draft.", code="send_conflict")
        return self._submit_checked(local, key, address, expected_subject, expected_body, attachment_ids)

    def send_draft(self, *, local_id, expected_revision=None, request_id=None, to=None, subject=None,
                   body=None, parent_local_id=None, review_context=None, local_only=False,
                   body_format="plain", signature="auto"):
        """Prefer the exact saved revision. Preserve the original request-based API for older hosts."""
        self.require_tool("send_draft")
        if len(self.own_addresses) != 1:
            raise MailError("Cannot verify the sending address.", code="send_conflict")
        if expected_revision is not None:
            if any(v is not None for v in (request_id, to, subject, body)):
                raise MailError("Do not mix a draft revision with message fields.", code="invalid_arguments")
            parent = self._read_record(parent_local_id)[1] if parent_local_id is not None else None
            return self._submit_checked(local_id, self._stored_key(local_id), None, None, None, [],
                                        review=True, parent=parent, context=review_context, local_only=local_only,
                                        expected_revision=expected_revision)
        if not all(isinstance(value, str) for value in (request_id, to, subject, body)):
            raise MailError("Provide the saved draft revision.", code="invalid_arguments")
        groups = drafts.recipients([to])
        body = compose.normalized(body)
        footer = signatures.select(self.cache.account, signature, reply=parent_local_id is not None)
        if footer:
            if footer.png:
                self.require_tool("attach_file")
            body = footer.strip_copy(body)
        parent = original_html = None
        if parent_local_id is None:
            digest = drafts.fingerprint(subject=subject, body=body, recipients=groups, body_format=body_format,
                                        signature=footer)
        else:
            raw_parent, parent = self._read_record(parent_local_id)
            quote = compose.SEPARATOR in body
            if quote and drafts.quoted_body(parent, body.partition(compose.SEPARATOR)[0]) != body:
                raise MailError("Quoted history differs from the parent.", code="send_conflict")
            if quote:
                original_html = raw_parent.get("html")
            digest = drafts.fingerprint(parent=parent["id"], reply_all=False, quote=quote, content=body,
                                        subject=subject, to=[to], cc=[], body_format=body_format, signature=footer)
        if not self.cache.db.execute("""SELECT 1 FROM hx_draft_requests
                WHERE account=? AND local_id=? AND request_hash=? AND content_hash=?""",
                (self.cache.account, local_id, sha256(request_id.encode()).hexdigest(), digest)).fetchone():
            raise MailError("No matching confirmed draft request.", code="send_conflict")
        prepared = hx.prepare_draft(subject, body, original_html=original_html, body_format=body_format,
                                    signature=footer)
        return self._submit_checked(local_id, self._stored_key(local_id), to, subject, prepared.text, [],
                                    expected_html=prepared.markdown_html, signature=footer,
                                    review=True, parent=parent, context=review_context, local_only=local_only)

    def _submit_checked(self, local, key, address, expected_subject, expected_body, attachment_ids,
                        *, review=False, parent=None, context=None, local_only=False, expected_html=None,
                        signature=None, expected_revision=None):
        account, db = self.cache.account, self.cache.db
        raw, draft = self._fetch_key(key)
        saved = expected_revision is not None
        if (draft.get("is_draft") is not True or draft.get("folder") != "drafts"
                or self.cache._row(local)["remote_id"] != draft["id"]):
            raise MailError("This is no longer the selected draft.", code="send_conflict")
        if saved:
            if not review or not expected_revision or expected_revision != draft.get("draft_revision"):
                raise MailError("Draft changed. Read it live and review the current revision.", code="send_conflict")
            groups = _saved_audience(raw, draft)
            address = ", ".join(groups["to"]) or "none"
            attachment_ids = [a["id"] for a in draft.get("attachments", [])]
        else:
            if signature and signature.png:
                attachment_ids = [self._verify_logo(raw, signature)]
            if (not _only_recipient(raw, draft, address) or draft["subject"] != expected_subject
                    or draft.get("body") != expected_body.strip()
                    or (expected_html is not None and not compose.same_markup(expected_html, raw.get("html")))
                    or len(raw.get("files", [])) != len(attachment_ids)
                    or bool(draft.get("has_attachments")) != bool(attachment_ids)
                    or {a["id"] for a in draft.get("attachments", [])} != set(attachment_ids)):
                raise MailError("Draft contents or recipients could not be confirmed.", code="send_conflict")
        if review:
            if db.execute("SELECT 1 FROM hx_submissions WHERE account=? AND message_key=?",
                          (account, draft["id"])).fetchone():
                raise MailError("Submission already attempted. Check Sent Items.", code="send_already_attempted")
            if ((parent is not None and drafts.parent_verified(parent, draft) is not True)
                    or (not saved and parent is None and draft.get("parent_index_hash"))
                    or (draft.get("sender") and [a.casefold() for a in draft["sender"]]
                        != [self.own_addresses[0].casefold()])
                    or (draft.get("from") and draft["from"].casefold() != self.own_addresses[0].casefold())
                    or not raw.get("html")):
                raise MailError("Review this draft directly in Outlook.", code="send_review_required")
            review_note = "" if saved else signatures.review(raw["html"], signature)
            options = {"details": send_confirmation.saved_details(raw, draft)} if saved else {}
            if signature and signature.png:
                options["inline_logo"] = True
            if send_confirmation.approve(sender=self.own_addresses[0], to=address,
                                         subject=draft["subject"], body=draft["body"] + review_note,
                                         context=None if local_only else context, **options) is not True:
                raise MailError("Send cancelled or timed out. Draft retained.", code="send_cancelled")
            # Check the full record including HTML, change keys, recipients and files.
            # Never accept an edit made while the approval dialog was open.
            if self._fetch_key(key) != (raw, draft):
                raise MailError("Draft changed during review. Nothing sent.", code="send_conflict")
            if context is not None:
                send_confirmation.check_cancelled()
        files = [f["key"] for f in raw.get("files", [])]
        doc = hx_wire._submit(key, files, 621355968000000000 + time.time_ns() // 100)
        with db:
            reserved = db.execute("INSERT OR IGNORE INTO hx_submissions(account,message_key) VALUES(?,?)",
                                  (account, draft["id"])).rowcount
        if not reserved:
            raise MailError("Submission already attempted. Check Sent Items.", code="send_already_attempted")
        try:
            response = self._call(doc, "1.62")
            if list(hx._fields(response)) != [("1.62", None)]:
                raise _invalid()
            raw, sent = self._fetch_key(key)
            if saved:
                _saved_audience(raw, sent)
            if (sent.get("folder") != "sentitems" or sent.get("is_draft") is not False
                    or sent["id"] != draft["id"] or sent["subject"] != draft["subject"]
                    or (not saved and not _only_recipient(raw, sent, address))
                    or (saved and (not drafts.matches(sent, groups)
                                   or sent.get("reply_to") != draft.get("reply_to")
                                   or sent.get("parent_index_hash") != draft.get("parent_index_hash")))
                    or (parent is not None and drafts.parent_verified(parent, sent) is not True)
                    or sent.get("body") != draft["body"]
                    or {a["id"] for a in sent.get("attachments", [])} != set(attachment_ids)):
                raise _invalid()
            self._store([(raw, sent)])
            with db:
                db.execute("UPDATE hx_submissions SET confirmed=1 WHERE account=? AND message_key=?",
                           (account, sent["id"]))
        except Exception:
            raise MailError("Submission unconfirmed. Check Sent Items before any further action.",
                            code="send_unconfirmed") from None
        return {"local_id": local, "outcome": "sent_copy_confirmed", "to": groups["to"] if saved else [address]}

    def _stored_key(self, local):
        key = self._items.get(local)
        if key is None and self.references:
            key = self.references.find(self.cache._row(local)["remote_id"])
        return key or self._key(local)

    def reference(self, local):
        key = self._stored_key(local)
        if "hx:" + sha256(key).hexdigest() != self.cache._row(local)["remote_id"]:
            raise MailError("Cannot confirm this message reference.", code="hx_reference_required")
        return dict(account=profiles.active, local_id=local, email_id=message_refs.encode(self.cache.account, key))

    def read(self, local):
        """Fresh 13.31 read. A preview is never promoted to a body."""
        return self._read_record(local)[1]

    def _read_record(self, local):
        """Keep the source HTML transient, outside the cache and tool responses."""
        key = (message_refs.decode(self.cache.account, local) if isinstance(local, str)
               else self._stored_key(local))
        return self._save_read(local, self._fetch_key(key))

    def _save_read(self, local, record):
        if isinstance(local, int) and self.cache._row(local)["remote_id"] != record[1]["id"]:
            raise _invalid()
        number, = self._store([record])
        return record[0], self.cache.read(number)

    def read_pairs(self, ids, check_cancelled, *, categories_only=False):
        """Two independent read channels. Resolve IDs and commit results on the caller thread."""
        fetch_other = self.second_reader()
        stopped = False
        results = {}
        with ThreadPoolExecutor(max_workers=1) as worker:
            for start in range(0, len(ids), 2):
                pair = ids[start:start + 2]
                pending = {}
                for local in pair:
                    if stopped:
                        break
                    if check_cancelled:
                        check_cancelled()
                    try:
                        key = self._stored_key(local)
                        if local == pair[0]:
                            pending[local] = worker.submit(fetch_other, key)
                        else:
                            pending[local] = self._fetch_key(key)
                    except MailError as exc:
                        pending[local] = exc
                        stopped = exc.code not in bulk.ITEM_ERRORS
                for local in pair:
                    if local not in pending:
                        results[local] = dict(local_id=local, error="skipped", message="Stopped after a read error.")
                        continue
                    if check_cancelled:
                        check_cancelled()
                    try:
                        record = pending[local]
                        if isinstance(record, MailError):
                            raise record
                        if local == pair[0]:
                            record = record.result()
                        item = self._save_read(local, record)[1]
                        if categories_only:
                            item = {"categories": item["categories"], "body_cached": bool(item.get("body"))}
                        else:
                            item.update(self.reference(local))
                        results[local] = item
                    except MailError as exc:
                        stopped |= exc.code not in bulk.ITEM_ERRORS
                        results[local] = {"local_id": local, **exc.as_dict()}
        return results

    def _fill_categories(self, missing, check_cancelled):
        """Resolve missing search labels in this session without returning message bodies."""
        self.require("13.31")
        if self.second_reader and len(missing) >= 3:
            details = self.read_pairs(list(missing), check_cancelled, categories_only=True)
            for local, item in details.items():
                if "error" in item:
                    missing[local]["categories_error"] = item["error"]
                else:
                    missing[local].update(item)
            return
        stopped = False
        for local, row in missing.items():
            if stopped:
                row["categories_error"] = "skipped"
                continue
            if check_cancelled:
                check_cancelled()
            try:
                item = self.read(local)
                row.update(categories=item["categories"], body_cached=bool(item.get("body")))
            except MailError as exc:
                stopped = exc.code not in bulk.ITEM_ERRORS
                row["categories_error"] = exc.code

    def read_with_reference(self, identifier):
        result = self.read(identifier)
        result.update(self.reference(result["local_id"]))
        return result

    def update_draft(self, local, *, expected_subject, subject, body, expected_body=None, expected_revision=None,
                     parent_local_id=None, body_format="plain", preserve_quote=False, signature="auto"):
        """Replace draft content and verify the audience and thread are unchanged."""
        self.require_tool("update_draft")
        if ((expected_body is None) == (expected_revision is None) or type(preserve_quote) is not bool
                or not isinstance(expected_body if expected_revision is None else expected_revision, str)):
            raise MailError("Provide expected_revision or expected_body.", code="invalid_arguments")
        if (not all(isinstance(t, str) for t in (subject, body, expected_subject))
                or not subject.strip() or any(c in subject for c in "\r\n\0") or "\0" in body):
            raise MailError("Provide a single-line subject and text body.", code="invalid_draft")
        key = self._stored_key(local)
        body = compose.normalized(body)
        parent_key = original_html = None
        if parent_local_id is not None:
            raw_parent, original = self._read_record(parent_local_id)
            parent_key = raw_parent["key"]
        raw_before, before = self._read_record(local)
        if before.get("folder") != "drafts":
            raise MailError("This item is outside Drafts. List Drafts and verify the current ID before editing.",
                            code="draft_required")
        if (before.get("is_draft") is not True
                or before.get("recipients_incomplete") or before.get("partial") or before.get("truncated")
                or "body" not in before):
            raise MailError("A complete draft is required.", code="draft_required")
        if parent_local_id is not None and drafts.parent_verified(original, before) is not True:
            raise MailError("Cannot verify this draft's parent.", code="draft_conflict")
        if expected_revision is not None and expected_revision != before.get("draft_revision"):
            raise MailError("Draft revision changed. Read it live and review the changes.", code="draft_conflict")
        footer, body = signatures.edit(self.cache.account, signature, raw_before.get("html", ""), body)
        if parent_local_id is None:
            body, original_html = compose.edit_content(body, before["body"], raw_before.get("html", ""),
                                                       preserve_quote=preserve_quote)
        else:
            intro, marker, _ = body.partition(compose.SEPARATOR)
            if preserve_quote and (marker or not intro.strip() or compose.SEPARATOR not in before["body"]):
                raise MailError("Use preserve_quote with only the new reply text.", code="invalid_draft")
            if marker or preserve_quote:
                quoted = drafts.quoted_body(original, intro)
                if preserve_quote:
                    body = intro.rstrip() + compose.SEPARATOR + before["body"].partition(compose.SEPARATOR)[2]
                if not compose.same_edit_text(quoted, body):
                    raise MailError("Quoted history differs from the parent.", code="draft_conflict")
                body, original_html = quoted, raw_parent.get("html")
        prepared = hx.prepare_draft(subject, body, original_html=original_html, body_format=body_format,
                                    signature=footer)
        logo = footer and footer.png
        if logo:
            self.require_tool("attach_file")
        if parent_local_id is None and before["subject"] == subject and prepared.matches(raw_before, before):
            if logo:
                self._verify_logo(raw_before, footer)
            return {"local_id": local, "outcome": "unchanged", "draft_revision": before.get("draft_revision")}
        if (before["subject"] != expected_subject
                or (expected_body is not None and not compose.same_edit_text(before["body"], expected_body))):
            raise MailError("Draft differs from expected content. Read live and use draft_revision as expected_revision.",
                            code="draft_conflict")
        retired = signatures.replaced_logo(raw_before["html"], footer) if signature != "auto" else None
        retired_id = None
        if retired:
            self.require_tool("remove_attachment")
            files = [f for f in raw_before.get("files", []) if f.get("content_id") == retired]
            if (len(files) != 1 or files[0].get("inline") != 1
                    or files[0].get("name") != retired.split("@")[0] + ".png"
                    or signatures.logo_id(self._download(files[0]["key"])) != retired):
                raise MailError("Cannot verify the previous logo. Review in Outlook.", code="draft_conflict")
            retired_id = hx_attachments.file_id(files[0]["key"])
        request = hx_wire.save_draft(prepared.fields, item=key, parent=parent_key)
        try:
            if _draft_key(self._call(request, "2.6")) != key:
                raise _invalid()
            raw_after, after = self._save_read(local, self._saved_content(key, prepared, footer))
            expected_files = {a["id"] for a in before.get("attachments", [])}
            if logo:
                expected_files.update(hx_attachments.file_id(f["key"]) for f in raw_after["files"]
                                      if f.get("content_id") == footer.content_id)
            if retired_id:
                if (not prepared.matches(raw_after, after) or retired in raw_after["html"]
                        or {a["id"] for a in after.get("attachments", [])} != expected_files):
                    raise _invalid()
                self.detach(local, attachment_id=retired_id)
                expected_files.remove(retired_id)
                raw_after, after = self._read_record(local)
            if (after.get("folder_id") != before["folder_id"] or after.get("is_draft") is not True
                    or after.get("subject") != subject or not prepared.matches(raw_after, after)
                    or after.get("partial") or after.get("truncated") or not drafts.matches(after, before)
                    or after.get("conversation_id") != before.get("conversation_id")
                    or after.get("parent_index_hash") != before.get("parent_index_hash")
                    or (parent_local_id is not None and drafts.parent_verified(original, after) is not True)
                    or expected_files != {a["id"] for a in after.get("attachments", [])}):
                raise _invalid()
        except Exception:
            raise MailError("Edit unconfirmed. Read the draft before another change.",
                            code="draft_unconfirmed") from None
        result = {"local_id": local, "outcome": "updated", "draft_revision": after.get("draft_revision")}
        if footer:
            result["signature"] = footer.slot
        if parent_local_id is not None:
            result.update(parent_local_id=parent_local_id, parent_verified=True)
        return result

    def change_property(self, local_id, *, flagged=None, category=None, add=None, preview=False, check_cancelled=None):
        """Check the target by immutable ID. Verify category changes with a fresh fetch."""
        if type(flagged) is bool and category is None and add is None:
            operation = "2.32"
        elif (flagged is None and type(add) is bool and isinstance(category, str)
              and category and category.strip() == category and len(category) <= 255
              and category.isprintable()):
            operation = "26.16"
        else:
            raise MailError("Specify an existing category or a flag state.", code="invalid_arguments")
        self.require(operation, "13.31")
        before = self.read(local_id)
        if operation == "26.16":
            return self._change_category(local_id, before, category, add, preview, check_cancelled)
        if preview:
            return dict(local_id=local_id, subject=before["subject"], folder_id=before["folder_id"],
                        outcome="would_request", readback_verified=False)
        key = self._key(local_id)
        doc = hx_wire.flag(key, flagged)
        if check_cancelled:
            check_cancelled()
        try:
            reply = self._call(doc, operation)
            if list(hx._fields(reply)) != [(operation, None)]:
                raise _invalid()
        except Exception:
            raise MailError("Property change unconfirmed. Check Outlook before retrying.",
                            code="property_unconfirmed") from None
        return dict(local_id=local_id, outcome="acknowledged", readback_verified=False)

    def _change_category(self, local, before, category, add, preview, check_cancelled):
        names = before.get("categories")
        if names is None:
            raise MailError("Cannot verify current categories.", code="invalid_hx_reply")
        folded = hx_categories.normalized(category)
        matches = [name for name in names if hx_categories.normalized(name) == folded]
        if matches and matches != [category]:
            raise MailError("Use the exact unambiguous category name on the message.", code="category_conflict")
        change = bool(matches) != add
        expected = list(names)
        if change:
            if add:
                expected.append(category)
            else:
                expected.remove(category)
        result = dict(local_id=local, categories=names, outcome="unchanged", readback_verified=True)
        if preview:
            return dict(result, subject=before["subject"], folder_id=before["folder_id"],
                        expected_categories=expected, outcome="would_update" if change else "unchanged",
                        readback_verified=False)
        if not change:
            return result
        doc = hx_wire.category(self._key(local), category, add)
        if check_cancelled:
            check_cancelled()
        try:
            reply = self._call(doc, "26.16", changed_local=local)
            if list(hx._fields(reply)) != [("26.16", None)]:
                raise _invalid()
            after = self.read(local)
            if (after.get("categories") is None or after["folder_id"] != before["folder_id"]
                    or after.get("is_read") != before.get("is_read")
                    or Counter(after["categories"]) != Counter(expected)):
                raise _invalid()
        except Exception:
            raise MailError("Category change unconfirmed. Read the message live before taking further action. "
                            "Do not retry automatically.", code="property_unconfirmed") from None
        return dict(result, outcome="updated", categories=after["categories"])

    def mark_read(self, local, *, is_read, preview=False, check_cancelled=None):
        """Set an explicit read state and verify the same message in the same folder."""
        self.require_tool("set_read_state")
        if type(is_read) is not bool:
            raise MailError("Expected a boolean read state.", code="invalid_arguments")
        before = self.read(local)
        if preview:
            return dict(local_id=local, subject=before["subject"], folder_id=before["folder_id"],
                        is_read=before.get("is_read"),
                        outcome="unchanged" if before.get("is_read") is is_read else "would_update")
        if before.get("is_read") is is_read:
            return {"local_id": local, "is_read": is_read, "outcome": "unchanged"}
        request = hx_wire.mark_read(self._key(local), is_read)
        if check_cancelled:
            check_cancelled()
        try:
            reply = self._call(request, "2.28")
            if list(hx._fields(reply)) != [("2.28", None)]:
                raise _invalid()
            after = self.read(local)
            if after.get("is_read") is not is_read or before["folder_id"] != after["folder_id"]:
                raise _invalid()
        except Exception:
            raise MailError("Read state unconfirmed. Refresh this message.",
                            code="read_state_unconfirmed") from None
        return {"local_id": local, "is_read": is_read, "outcome": "updated"}

    def _draft_files(self, local):
        raw, msg = self._fetch_key(self._stored_key(local))
        if (msg.get("folder") != "drafts" or msg.get("is_draft") is not True
                or msg.get("partial") or msg.get("truncated")
                or len(raw.get("files", [])) != len(msg.get("attachments", []))
                or (msg.get("has_attachments") and not msg.get("attachments"))):
            raise MailError("A complete draft readback is required.", code="draft_required")
        self._store([(raw, msg)])
        identity = (msg["folder_id"], msg.get("conversation_id"), msg["subject"],
                    tuple(tuple(msg.get(k, [])) for k in drafts.ROLES))
        return identity, {a["id"]: a for a in msg.get("attachments", [])}

    def attach_from_message(self, local_id, source_local_id, attachment_id):
        """Copy a single selected file without exposing the contents to the model."""
        self.require_tool("attach_from_message")
        msg = self.read(source_local_id)
        file = next((a for a in msg.get("attachments", []) if a["id"] == attachment_id), None)
        if file is None:
            raise MailError("Unknown attachment on this message.", code="attachment_not_found")
        media = file.get("content_type", "").split(";", 1)[0].strip() or "application/octet-stream"
        return self.attach(local_id, name=file["name"], data=self.download(source_local_id, attachment_id),
                           content_type=media)

    def attach(self, local, *, name, data, content_type="application/octet-stream"):
        """Add a file only to a verified draft. Verify the returned file byte for byte."""
        self.require_tool("attach_file")
        if (not isinstance(name, str) or not name.strip(" .") or len(name.encode()) > 255
                or re.search(r"[/\\:\x00-\x1f\x7f]", name) or not isinstance(content_type, str)
                or not re.fullmatch(r"[A-Za-z0-9.+_-]{1,100}/[A-Za-z0-9.+_-]{1,100}", content_type)
                or not isinstance(data, bytes) or not 0 < len(data) <= hx.MAX_DOCUMENT - 4096):
            raise MailError("Invalid file name, size or media type.", code="invalid_attachment")
        parent, before = self._draft_files(local)
        matches = [a for a in before.values() if a["name"].casefold() == name.casefold()]
        if matches:
            if (len(matches) == 1 and matches[0]["name"] == name and not matches[0]["inline"]
                    and self.download(local, matches[0]["id"]) == data):
                return {"local_id": local, "attachment_id": matches[0]["id"], "outcome": "already_attached"}
            raise MailError("A different attachment has that name.", code="attachment_conflict")
        doc = hx_wire.create_attachment(self._key(local), name, data, content_type)
        try:
            uploaded = self._upload_key(doc)
            file_id = hx_attachments.file_id(uploaded)
            new_parent, after = self._draft_files(local)
            if (parent != new_parent or file_id in before or set(after) != set(before) | {file_id}
                    or after[file_id]["name"] != name or after[file_id]["inline"]
                    or self._download(uploaded) != data):
                raise _invalid()
            with self.cache.db:
                self.cache._save_file(local, file_id, data)
        except Exception:
            raise MailError("Attachment upload unconfirmed. Inspect the draft before retrying.",
                            code="attachment_unconfirmed") from None
        return {"local_id": local, "attachment_id": file_id, "outcome": "attached", "size": len(data)}

    def detach(self, local, *, attachment_id):
        self.require_tool("remove_attachment")
        parent, before = self._draft_files(local)
        if attachment_id not in before:
            raise MailError("Unknown attachment on this draft.", code="attachment_not_found")
        doc = hx_wire.remove_attachment(self._key(local), self._files[local][attachment_id])
        try:
            reply = self._call(doc, "0.41")
            changes = [v for p, v in hx._fields(reply) if p == "0.41/1.6" and v is not None]
            if len(changes) != 1 or not isinstance(changes[0], int):
                raise _invalid()
            new_parent, after = self._draft_files(local)
            if new_parent != parent or set(after) != set(before) - {attachment_id}:
                raise _invalid()
            with self.cache.db:
                self.cache.db.execute("DELETE FROM files WHERE message=? AND attachment=?",
                                      (local, attachment_id))
        except Exception:
            raise MailError("Attachment removal unconfirmed. Inspect the draft before retrying.",
                            code="attachment_unconfirmed") from None
        return {"local_id": local, "attachment_id": attachment_id, "outcome": "removed"}

    def _move_folder(self, selector):
        if selector.startswith("hx-folder:") and selector in self._parents:
            return selector
        scope = self.cache.resolve_folder(selector)
        matches = {f["folder_id"] for f in self.cache.folders() if f.get("folder_id")
                   and scope in (f["folder_id"], f["folder"])}
        if scope in ("all", "unknown") or len(matches) != 1:
            raise MailError("Select one folder by path or ID.", code="ambiguous_folder")
        return matches.pop()

    def move_destination(self, selector):
        folder = self._move_folder(selector)
        target = self._parents.get(folder) or self.folder_keys.get(folder)
        if not target or hx._folder_id(target) != folder:
            raise MailError("Refresh the destination with list_folders.", code="hx_reference_required")
        if folder in self._non_droppable:
            raise MailError("The destination does not accept messages.", code="invalid_folder")
        return folder, target

    def move(self, local, *, from_folder_id, to_folder_id, preview=False, check_cancelled=None,
             reviewed=None):
        """Compare before writing. Require a fresh readback, including on retry."""
        self.require_tool("move_message")
        if not from_folder_id:
            from_folder_id = self.cache.read(local).get("folder_id")
            if not from_folder_id:
                raise MailError("Read the message to confirm its current folder.", code="hx_reference_required")
        from_folder_id = self._move_folder(from_folder_id)
        to_folder_id, target = self.move_destination(to_folder_id)
        current = self.read(local)
        if reviewed is not None and any(current.get(k) != reviewed[k] for k in ("id", "subject", "from")):
            raise MailError("Message changed after review.", code="message_conflict")
        if current["folder_id"] not in (to_folder_id, from_folder_id):
            raise MailError("Message has moved since it was listed.", code="folder_conflict")
        if preview:
            return dict(local_id=local, subject=current["subject"], folder_id=current["folder_id"],
                        outcome="already_there" if current["folder_id"] == to_folder_id else "would_move")
        if current["folder_id"] == to_folder_id:
            return {"local_id": local, "folder_id": to_folder_id, "outcome": "already_there"}
        request = hx_wire.move(self._key(local), target)
        if check_cancelled:
            check_cancelled()
        try:
            reply = self._call(request, "4.45")
            if list(hx._fields(reply)) != [("4.45", None)]:
                raise _invalid()
            current = self.read(local)
            if current["folder_id"] != to_folder_id:
                raise _invalid()
        except Exception:
            raise MailError("Move unconfirmed. Read the message before any further change.",
                            code="move_unconfirmed") from None
        return {"local_id": local, "folder_id": to_folder_id, "outcome": "moved"}

    def _receive_files(self, keys, ranges, transfers):
        request = hx_wire.files(keys, ranges=ranges)
        reply = self._call(request, "2.34")
        windows = {key: (offset, offset + length) for key, offset, length in ranges}
        expected = set(keys) | windows.keys()
        seen = set()
        try:
            for part in hx_attachments.parts(hx._fields(reply)):
                key = part.get("key")
                if key not in expected:
                    raise _invalid()
                if key in windows:
                    start, end = windows[key]
                    if (not isinstance(part.get("offset"), int) or not isinstance(part.get("length"), int)
                            or not start <= part["offset"] <= part["offset"] + part["length"] <= end):
                        raise _invalid()
                seen.add(key)
                transfers.add(part)
        except ValueError:
            raise _invalid() from None
        if seen != expected or transfers.invalid:
            raise _invalid()

    def _fetch_files(self, keys, transfers, first_range=None):
        """Fill each partial file by its own reference, independent of reply order."""
        whole, ranges = keys, []
        if first_range is not None:
            whole, ranges = keys[:-1], [(keys[-1], 0, first_range)]
        self._receive_files(whole, ranges, transfers)
        for key in keys:
            file_id = hx_attachments.file_id(key)
            offset = 0
            while file_id not in dict(transfers.complete()):
                parts = transfers.ranges[file_id]
                start = offset
                while offset in parts and parts[offset][1]:
                    offset += parts[offset][1]
                total = transfers.sizes[file_id]
                if offset == start or offset >= total or any(pos > offset for pos in parts):
                    raise _invalid()
                if len(parts) >= 160:
                    raise MailError("Hx file transfer incomplete.", code="incomplete_transfer")
                length = min(_FILE_BUDGET, total - offset)
                self._receive_files([], [(key, offset, length)], transfers)

    def _download(self, key):
        with closing(hx_attachments.Transfers()) as transfers:
            self._fetch_files([key], transfers)
            return transfers.read(hx_attachments.file_id(key))

    def cache_files(self, local, attachment_ids):
        """Fetch missing files for one message. Commit each validated group atomically."""
        self._key(local)
        refs = self._files[local]
        ids = list(dict.fromkeys(attachment_ids))
        if any(file_id not in refs for file_id in ids):
            raise MailError("Unknown attachment on this message.", code="attachment_not_found")
        db = self.cache.db
        cached = {row[0] for row in db.execute("SELECT attachment FROM files WHERE message=?", (local,))}
        pending = [file_id for file_id in ids if file_id not in cached]
        if not pending:
            return
        estimates = {a["id"]: a["reported_size"] for a in self.cache.attachments(local)}
        for batch, first_range in _batches(pending, estimates):
            with closing(hx_attachments.Transfers()) as transfers:
                self._fetch_files([refs[file_id] for file_id in batch], transfers, first_range)
                with db:
                    for file_id in batch:
                        self.cache._attachment(local, file_id)
                        self.cache._save_file(local, file_id, transfers.read(file_id))

    def download(self, local, attachment_id):
        self.cache_files(local, [attachment_id])
        return self.cache.download(local, attachment_id)

    def read_attachment(self, local, attachment_id, *, offset=0, limit=32768):
        """Fill the cache once, then use SQLite byte ranges for subsequent pages."""
        self._key(local)
        if attachment_id not in self._files[local]:
            raise MailError("Unknown attachment on this message.", code="attachment_not_found")
        try:
            return self.cache.read_attachment(local, attachment_id, offset=offset, limit=limit)
        except MailError as exc:
            if exc.code != "attachment_not_cached":
                raise
        self.cache_files(local, [attachment_id])
        return self.cache.read_attachment(local, attachment_id, offset=offset, limit=limit)
