"""Resumable, read-only Hx mail download. Durable work belongs to one account and date range."""
from datetime import date, datetime, timedelta, timezone
import json

from . import MailError, hx_search, local_search


def _split(start, end, rows, offset):
    """Cut wide searches into smaller UTC intervals before hitting service paging limits."""
    low = date.fromisoformat(start) if start else date.min
    high = date.fromisoformat(end)
    days = (high - low).days
    if days <= 1:
        return None
    if days > 7:
        # Jump past long empty periods, while searching BOTH sides of the split.
        # Re-querying the boundary retains mail even when ranking changed.
        earliest = min((date.fromisoformat(r["received"][:10]) for r in rows if r.get("received")),
                       default=high)
        pivot = max(low + timedelta(days=1), earliest - timedelta(days=min(4, (earliest - low).days)))
        if low < pivot < high:
            return pivot.isoformat()
    if offset >= 500:
        return (low + timedelta(days=days // 2)).isoformat()
    return None


def _complete(msg):
    return isinstance(msg.get("body"), str) and not msg.get("partial") and not msg.get("truncated")


class History:
    def __init__(self, cache, folder, after="", before=""):
        self.cache = cache
        self.db = cache.db
        self.folder = cache.resolve_folder(folder)
        self.key = (cache.account, self.folder, after, before)
        self.end = before or (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
        hx_search.expression(received_after=after, received_before=self.end)
        self._load()

    def _load(self):
        self.job = self.db.execute("""
            SELECT * FROM hx_history WHERE account=? AND scope=? AND since=? AND until_day=?
        """, self.key).fetchone()

    def _start(self, restart):
        with self.db:
            if restart and self.job:
                # Remove only the checkpoint and queue, never the cached messages.
                self.db.execute("DELETE FROM hx_history WHERE id=?", (self.job["id"],))
            self.db.execute("""
                INSERT OR IGNORE INTO hx_history(account,scope,since,until_day,snapshot_end,ranges)
                VALUES(?,?,?,?,?,?)
            """, (*self.key, self.end, json.dumps([[self.key[2], self.end, 0]])))
        self._load()

    def report(self, summaries_only=False):
        self._load()
        data = {"state": "not_started", "indexed": local_search.available(self.db),
                "folder": self.folder, "after": self.key[2] or None, "before": self.end,
                "summaries_only": summaries_only, "mailbox_verified": False}
        if not self.job:
            return data
        counts = dict(self.db.execute("""
            SELECT state, count(*) FROM hx_history_items WHERE job=? GROUP BY state
        """, (self.job["id"],)))
        pending = counts.get("pending", 0)
        missing = counts.get("missing", 0)
        ranges = json.loads(self.job["ranges"])
        state = "scanning" if ranges else ("summaries_scanned" if summaries_only else
                "downloading" if pending else "missing_bodies" if missing else "finished")
        data.update(state=state, before=self.job["snapshot_end"], pages=self.job["pages"],
                    ranges_left=len(ranges), messages=sum(counts.values()), bodies=counts.get("saved", 0),
                    pending=pending, missing=missing, skipped_hits=self.job["skipped_hits"])
        return data

    def _page(self, client, stack):
        job = self.job["id"]
        start, end, offset = stack.pop()
        def query(at):
            return client.search(folder=self.folder, limit=100, offset=at, namespace=job,
                                 received_after=start, received_before=end)
        try:
            rows = query(offset)
        except MailError as exc:
            if not offset or exc.code != "hx_search_expired":
                raise
            # The previous server cursor expired. Replay just this interval.
            rows = query(0)
        coverage = client.search_coverage
        if any(not r.get("received") or not start <= r["received"][:10] < end for r in rows):
            raise MailError("Outlook returned mail outside the requested dates. Checkpoint retained.",
                            code="hx_history_date_mismatch")
        if coverage["partial"]:
            following = coverage.get("next_offset")
            pivot = _split(start, end, rows, following or 10001)
            if pivot:
                stack.extend([[start, pivot, 0], [pivot, end, 0]])
            elif following is not None:
                stack.append([start, end, following])
            else:
                raise MailError("A single day exceeded the search limit. Download is incomplete.",
                                code="hx_history_limit")
        with self.db:
            # Compare-and-swap after network I/O. A second process cannot move
            # this checkpoint backwards or mix two generations of a download.
            changed = self.db.execute("""
                UPDATE hx_history SET ranges=?, pages=pages+1, skipped_hits=skipped_hits+?
                WHERE id=? AND pages=?
            """, (json.dumps(stack), coverage.get("skipped_hits", 0), job, self.job["pages"]))
            if changed.rowcount != 1:
                raise MailError("Download changed in another process.", code="history_changed")
            self.db.executemany("""
                INSERT OR IGNORE INTO hx_history_items(job,message,state) VALUES(?,?,?)
            """, ((job, r["local_id"], "saved" if r["body_cached"] else "pending") for r in rows))
        self._load()

    def run(self, client, *, summaries_only=False, restart=False, max_requests=None, progress=None):
        if client.cache is not self.cache or not client.supports_search:
            raise MailError("History requires server search for this account.", code="unsupported_hx_operation")
        if not summaries_only:
            client.require_tool("read_message")
        if max_requests is not None and max_requests < 1:
            raise MailError("Use a positive request limit.", code="invalid_arguments")
        self._start(restart)
        job = self.job["id"]
        stack = json.loads(self.job["ranges"])
        calls = 0
        while max_requests is None or calls < max_requests:
            if stack:
                self._page(client, stack)
                calls += 1
                if progress:
                    progress("pages", self.job["pages"])
                continue
            if summaries_only:
                break
            row = self.db.execute("""
                SELECT message FROM hx_history_items WHERE job=? AND state='pending'
                ORDER BY message LIMIT 1
            """, (job,)).fetchone()
            if not row:
                break
            local = row["message"]
            msg = self.cache.read(local)
            if not _complete(msg):
                msg = client.read(local)
                calls += 1
                if progress:
                    progress("requests", calls)
            with self.db:
                self.db.execute("UPDATE hx_history_items SET state=? WHERE job=? AND message=?",
                                ("saved" if _complete(msg) else "missing", job, local))
        return dict(self.report(summaries_only), requests_this_run=calls)
