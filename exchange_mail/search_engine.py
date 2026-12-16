"""Bounded, read-only Outlook search with explicit evidence and coverage."""
from collections import Counter
from hashlib import sha256
import json
import time

from . import MailError, auth, hx_search, read_cache
from .search_match import Plan


# Server offsets are limited to 10000. Higher offsets resume only the cached tail.
TAIL = 10001


def annotate(box, plan, rows):
    """Inspect cached text in batches without serializing it into the result."""
    pending = []
    for row in rows:
        row.pop("match", None)
        state, match = plan.evaluate(row)
        if state is not True:
            pending.append(row)
        elif match:
            row["match"] = match
    states = {r["local_id"]: True for r in rows}
    states.update({r["local_id"]: None for r in pending})
    for start in range(0, len(pending), 20):
        batch = {r["local_id"]: r for r in pending[start:start+20]}
        for key, details in box.db.execute(
                "SELECT id,details FROM messages WHERE account=? AND id IN (SELECT value FROM json_each(?))",
                (box.account, json.dumps(list(batch)))):
            row = batch[key]
            state, match = plan.evaluate({**row, **json.loads(details)} if details else row)
            states[key] = state
            if state and match:
                row["match"] = match
    return states


def finish(rows, coverage, args, deep):
    reasons = list(coverage.get("incomplete_reasons", []))
    unverified = sum(r.get("match", {}).get("verified") is False for r in rows)
    if unverified:
        coverage["unverified"] = unverified
    for key, reason in (("local_only", "local_cache_only"), ("window_only", "recent_window_only"),
                        ("limit_reached", "server_offset_limit"), ("skipped_hits", "undecodable_hits"),
                        ("missing_dates", "missing_dates"), ("unverified", "unverified_matches"),
                        ("cache_only_hits", "cached_supplement"), ("read_errors", "detail_read_failed"),
                        ("category_errors", "category_lookup_failed"), ("moved_hits", "folder_changed"),
                        ("budget_reached", "work_budget")):
        if coverage.get(key):
            reasons.append(reason)
    more = coverage.setdefault("next_offset", None) is not None
    if more:
        reasons.append("more_pages")
    coverage.update(returned=len(rows), verified=len(rows) - unverified,
                    has_more=more, complete=not reasons,
                    partial=bool(reasons), incomplete_reasons=list(dict.fromkeys(reasons)))
    if not rows and not more:
        suggestions = []
        if coverage.get("local_only"):
            suggestions.append("Search Outlook with source=server if online access is appropriate.")
        elif not deep and args.get("query"):
            suggestions.append("Try deep=true to verify additional Outlook candidates.")
        if args.get("received_after") or args.get("received_before"):
            suggestions.append("Check the date range and time zone.")
        if args.get("folder", "all") != "all":
            suggestions.append("Try folder=all to include other folders.")
        if args.get("query"):
            suggestions.append("Try individual keywords or alternative spellings.")
        if suggestions:
            coverage["suggestions"] = suggestions


def _history(box, args, coverage):
    """Report the most recent applicable mirror, never infer mailbox completeness."""
    scope = box.resolve_folder(args.get("folder", "all"))
    job = box.db.execute("""
        SELECT id,scope,since,snapshot_end,json_array_length(ranges),skipped_hits
        FROM hx_history WHERE account=? AND scope IN (?, 'all') ORDER BY id DESC LIMIT 1
    """, (box.account, scope)).fetchone()
    if job:
        counts = dict(box.db.execute("SELECT state,count(*) FROM hx_history_items WHERE job=? GROUP BY state",
                                     (job[0],)))
        coverage["mirror"] = dict(scope=job[1], after=job[2] or None, before=job[3], ranges_left=job[4],
                                  skipped_hits=job[5], pending=counts.get("pending", 0),
                                  missing=counts.get("missing", 0), saved=counts.get("saved", 0))


def _cached_matches(box, plan, rows):
    states = annotate(box, plan, rows)
    for row in rows:
        if states[row["local_id"]] is not True:
            row["match"] = {"verified": False}


def local_page(box, args, deep=False):
    plan = Plan(args, deep)
    limit, offset = args["limit"], args["offset"]
    if not 1 <= limit <= 1000 or offset < 0:
        raise MailError("Use a limit of 1–1000 and a nonnegative offset.", code="invalid_page")
    rows = box.search(**dict(args, limit=min(limit + 1, 1000)), outlook=True)
    more = len(rows) > limit
    if len(rows) == limit == 1000:
        more = bool(box.search(**dict(args, limit=1, offset=offset + limit), outlook=True))
    rows = rows[:limit]
    coverage = dict(local_only=True, next_offset=offset + limit if more else None)
    _cached_matches(box, plan, rows)
    _history(box, args, coverage)
    finish(rows, coverage, args, deep)
    return rows, coverage


class Search:
    def __init__(self, client, source, args, deep, auto_page, cancel):
        self.client = client
        self.box = client.cache
        self.source = source
        self.args = args
        self.deep = deep
        self.plan = Plan(args, deep)
        self.cancel = cancel
        self.pages = (12 if deep else 5) if auto_page else 1
        self.reads = 32 if deep else 4
        self.limit = args["limit"]
        self.offset = args["offset"]
        self.counts = Counter()
        self.coverage = {}
        self.bounds = hx_search.bounds(args.get("received_after", ""), args.get("received_before", ""),
                                       self.plan.zone)
        params = [deep, self.plan.query, self.bounds, {k: v for k, v in args.items() if k not in ("offset", "limit")}]
        self.digest = sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()

    def _remember(self, key, payload):
        with self.box.db as db:
            db.execute("DELETE FROM hx_query_results WHERE (account=? AND digest=?) OR fetched<?",
                       (self.box.account, key, time.time() - read_cache.TTL))
            if payload:
                db.execute("INSERT INTO hx_query_results VALUES(?,?,?,?)",
                           (self.box.account, key, time.time(), json.dumps(payload)))

    def _recent(self, key):
        now = time.time()
        return self.box.db.execute(
            "SELECT ids,fetched FROM hx_query_results WHERE account=? AND digest=? AND fetched>? AND fetched<=?",
            (self.box.account, key, now - read_cache.TTL, now)).fetchone()

    def _cached(self):
        if self.source != "auto" or self.offset or self.plan.unsupported:
            return
        if not self.deep:
            window = read_cache.search(self.client, self.args)
            if window:
                return window
        # Only reuse an exhaustive recent result with identical local membership.
        recent = self._recent(self.digest)
        if recent:
            rows = self.box.search(**dict(self.args, limit=self.limit + 1), outlook=True)
            ids = json.loads(recent["ids"])
            by_id = {row["local_id"]: row for row in rows}
            if len(rows) <= self.limit and set(ids) == set(by_id):
                read_cache.references(self.client, rows)
                return [by_id[k] for k in ids], dict(checked_at=recent["fetched"])

    def _supplement(self, rows):
        # Retain verified local results absent from Outlook's index, visibly marked.
        # Never mix a cached result into an explicitly server-only search.
        key = "tail:" + self.digest
        if self.offset >= TAIL:
            previous = self._recent(key)
            if not previous:
                raise MailError("Cache changed. Restart the search.", code="hx_search_expired")
            state = json.loads(previous["ids"])
            if state["next"] != self.offset:
                raise MailError("Follow the latest returned offset.", code="hx_search_expired")
            seen = state["seen"]
        else:
            seen = list(self.client.search_seen)
        room = self.limit - len(rows)
        # Exclude prior tail IDs too. A concurrent delivery can shift local positions.
        extra = self.box.search(**dict(self.args, offset=0, limit=room + 1), outlook=True, exclude_ids=seen)
        if len(extra) > room:
            self.coverage["next_offset"] = max(TAIL, self.offset) + room
            self._remember(key, {"seen": seen + [r["local_id"] for r in extra[:room]],
                                 "next": self.coverage["next_offset"]})
        elif self.offset >= TAIL:
            self._remember(key, [])
        extra = extra[:room]
        if extra:
            _cached_matches(self.box, self.plan, extra)
            read_cache.references(self.client, extra)
            for row in extra:
                row["cached_only"] = True
            self.counts["cache_only_hits"] += len(extra)
            rows.extend(extra)

    def _details(self, ids):
        # Reuse the bounded two-channel batch reader. SQLite writes stay on this thread.
        self.reads -= len(ids)
        if self.client.second_reader and len(ids) >= 3:
            results = self.client.read_pairs(ids, self.cancel, categories_only=True)
            for result in results.values():
                if result.get("error") == "skipped":
                    continue
                self.counts["detail_reads"] += 1
                if "error" in result:
                    self._read_error(MailError(result["message"], code=result["error"]))
        else:
            for key in ids:
                if self.cancel:
                    self.cancel()
                self.counts["detail_reads"] += 1
                try:
                    self.client.read(key)
                except MailError as exc:
                    self._read_error(exc)
                    break

    def _read_error(self, exc):
        if isinstance(exc, auth.LoginRequired) or exc.code in (
                "hx_access_denied", "hx_policy_required", "hx_app_required", "login_required",
                "account_changed", "invalid_session", "mail_error"):
            raise exc
        self.counts["read_errors"] += 1

    def _verify(self, page):
        states = annotate(self.box, self.plan, page)
        need = [r["local_id"] for r in page if states[r["local_id"]] is None]
        moved = set()
        if (need and (self.deep or self.plan.phrase) and self.client.supports("13.31")
                and not self.plan.unsupported and not self.counts["read_errors"] and self.reads):
            ids = need[:self.reads]
            self._details(ids)
            refreshed = {r["local_id"]: r for r in self.box.search(local_ids=ids, limit=len(ids))}
            for row in page:
                current = refreshed.get(row["local_id"])
                if current:
                    if (self.args.get("folder", "all") != "all"
                            and current.get("folder_id") != row.get("folder_id")):
                        moved.add(row["local_id"])
                    refs = {k: row[k] for k in ("account", "email_id") if k in row}
                    row.clear()
                    row.update(current, **refs)
            states = annotate(self.box, self.plan, page)
        for row in page:
            state = states[row["local_id"]]
            if row["local_id"] in moved:
                self.counts["moved_hits"] += 1
                continue
            if state is False:
                self.counts["excluded_nonmatches"] += 1
                continue
            if state is None:
                row["match"] = {"verified": False}
            yield row

    def _server(self):
        low, high = self.bounds
        params = dict(self.args, query=self.plan.query)
        params.pop("time_zone", None)
        if low or high:
            params["received_after"], params["received_before"] = hx_search.server_days(low, high)
        params["namespace"] = ["search", self.digest]
        rows = []
        for page in range(1, self.pages + 1):
            if self.cancel:
                self.cancel()
            limit = self.limit - len(rows)
            if self.deep and self.plan.tree and not self.plan.unsupported and self.client.supports("13.31"):
                limit = min(limit, self.reads)
            if not limit:
                self.coverage["budget_reached"] = True
                break
            batch = self.client.search(**dict(params, limit=limit))
            info = self.client.search_coverage
            self.coverage["next_offset"] = cursor = info.get("next_offset")
            if info.get("limit_reached"):
                self.coverage["limit_reached"] = True
            for field in ("duplicates", "skipped_hits"):
                if info.get(field):
                    self.counts[field] += info[field]
            eligible = []
            for row in batch:
                stamp = (row.get("received") or "")[:19]
                if (low or high) and not stamp:
                    self.counts["missing_dates"] += 1
                elif (not low or low <= stamp) and (not high or stamp < high):
                    eligible.append(row)
            rows.extend(self._verify(eligible))
            self.coverage["pages"] = page
            if cursor is None or len(rows) >= self.limit:
                break
            params["offset"] = cursor
        if self.coverage.get("next_offset") and len(rows) < self.limit and self.pages > 1:
            self.coverage["budget_reached"] = True
        return rows

    def run(self, include_categories):
        origin = "hx-cache"
        if self.source == "local":
            rows, self.client.search_coverage = local_page(self.box, self.args, self.deep)
            return origin, rows
        if cached := self._cached():
            rows, self.coverage = cached
            _cached_matches(self.box, self.plan, rows)
        else:
            if self.offset >= TAIL:
                if self.source != "auto" or self.plan.unsupported:
                    raise MailError("Follow the returned search offset.", code="invalid_page")
                rows = []
                self._supplement(rows)
            else:
                origin = "hx-search"
                if not self.offset:
                    self._remember("tail:" + self.digest, [])
                rows = self._server()
                if (self.source == "auto" and not self.plan.unsupported and not self.coverage.get("next_offset")
                        and not self.coverage.get("limit_reached")):
                    self._supplement(rows)
            if self.deep:
                rows.sort(key=lambda r: (r.get("cached_only", False), r.get("match", {}).get("verified") is False,
                                         r.get("match", {}).get("field") != "subject"))
        if include_categories and self.source != "local":
            missing = {r["local_id"]: r for r in rows if r.get("categories") is None}
            if missing:
                self.client._fill_categories(missing, self.cancel)
                self.coverage["category_lookups"] = sum(r.get("categories_error") != "skipped" for r in missing.values())
                errors = sum("categories_error" in r for r in missing.values())
                if errors:
                    self.counts["category_errors"] = errors
                # The requested label lookup may also have supplied missing match evidence.
                pending = [r for r in missing.values() if r.get("match", {}).get("verified") is False
                           and not r.get("categories_error")]
                if pending and not self.plan.unsupported:
                    states = annotate(self.box, self.plan, pending)
                    for row in pending:
                        state = states[row["local_id"]]
                        if state is None:
                            row["match"] = {"verified": False}
                            continue
                        if not state:
                            rows.remove(row)
                            self.counts["excluded_nonmatches"] += 1
        if self.plan.unsupported:
            self.coverage["incomplete_reasons"] = ["outlook_only_syntax"]
        if self.deep or self.counts["cache_only_hits"]:
            _history(self.box, self.args, self.coverage)
        self.coverage.update(self.counts)
        # Paging can finish even though some *earlier* hits were unavailable.
        # Keep this proof short-lived, and conservative if invalidated during paging.
        carry = "coverage:" + self.digest
        if self.offset:
            prior = self._recent(carry)
            state = json.loads(prior["ids"]) if prior else {}
            reasons = state["reasons"] if state.get("next") == self.offset else ["prior_coverage_unknown"]
            if reasons:
                self.coverage["previous_page_gaps"] = reasons
                self.coverage.setdefault("incomplete_reasons", []).extend(reasons)
        finish(rows, self.coverage, self.args, self.deep)
        if self.coverage["has_more"]:
            gaps = [s for s in self.coverage["incomplete_reasons"] if s not in ("more_pages", "work_budget")]
            self._remember(carry, {"next": self.coverage["next_offset"], "reasons": gaps})
        if origin == "hx-search" and not self.offset:
            self._remember(self.digest, [r["local_id"] for r in rows] if self.coverage["complete"] else [])
        self.client.search_coverage = self.coverage
        return origin, rows
