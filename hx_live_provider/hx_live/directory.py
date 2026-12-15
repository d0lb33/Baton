"""Account-scoped references kept separate from the mailbox cache and MCP responses."""
from contextlib import closing
from hashlib import sha256
import json

from exchange_mail import auth, hx, storage


def _path(account):
    return auth.STATE / ("hx-directory-" + sha256(account.encode()).hexdigest() + ".json")


def entries(rows):
    result = {}
    for row in rows:
        key = bytes.fromhex(row["key"])
        name = row["name"]
        role = row.get("role", "unknown")
        if (not 8 <= len(key) <= 256 or not isinstance(name, str) or not name.strip()
                or len(name) > 512 or role not in ("inbox", "sentitems", "drafts", "archive", "unknown")):
            raise ValueError("invalid folder metadata")
        fid = hx._folder_id(key)
        if fid in result:
            raise ValueError("duplicate folder reference")
        meta = dict(folder_id=fid, display_name=name, folder=role)
        if row.get("parent"):
            meta["parent_folder_id"] = hx._folder_id(bytes.fromhex(row["parent"]))
        result[fid] = (key, meta)
    return result


def load(account):
    try:
        rows = storage.read_json(_path(account))
    except FileNotFoundError:
        return {}
    return entries(rows)


def save(account, rows):
    entries(rows)
    storage.write_json(_path(account), rows)


class References:
    """Private account-local mappings for reading older search hits in a later process."""
    def __init__(self, account):
        self.path = _path(account).with_suffix(".sqlite3")

    def _connect(self):
        db = storage.database(self.path)
        db.execute("CREATE TABLE IF NOT EXISTS refs (digest TEXT PRIMARY KEY, ref BLOB NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS parents (ref BLOB PRIMARY KEY, role TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS named_folders (ref BLOB PRIMARY KEY, meta TEXT NOT NULL)")
        return db

    def remember(self, keys, parents=()):
        with closing(self._connect()) as db, db:
            db.executemany("INSERT OR IGNORE INTO refs VALUES(?,?)",
                           (("hx:" + sha256(key).hexdigest(), key) for key in keys))
            db.executemany("""
                INSERT INTO parents VALUES(?,?) ON CONFLICT(ref) DO UPDATE SET role=excluded.role
                WHERE parents.role='unknown'
            """, ((key, role) for key, role in parents if 8 <= len(key) <= 256))

    def folders(self):
        if not self.path.exists():
            return {}
        with closing(self._connect()) as db:
            return {hx._folder_id(key): (key, dict(folder_id=hx._folder_id(key), folder=role))
                    for key, role in db.execute("SELECT ref,role FROM parents")}

    def save_folder(self, key, meta):
        self.save_folders([(key, meta)])

    def save_folders(self, entries):
        rows = []
        for key, meta in entries:
            if hx._folder_id(key) != meta["folder_id"]:
                raise ValueError("wrong folder")
            rows.append((key, json.dumps(meta)))
        with closing(self._connect()) as db, db:
            db.executemany("INSERT OR REPLACE INTO named_folders VALUES(?,?)", rows)

    def named_folders(self):
        if not self.path.exists():
            return {}
        with closing(self._connect()) as db:
            return {hx._folder_id(key): (key, json.loads(meta))
                    for key, meta in db.execute("SELECT ref,meta FROM named_folders")}

    def find_many(self, digests):
        if not digests or not self.path.exists():
            return {}
        with closing(self._connect()) as db:
            rows = db.execute("SELECT digest,ref FROM refs WHERE digest IN (SELECT value FROM json_each(?))",
                              (json.dumps(digests),))
            return {digest: key for digest, key in rows if digest == "hx:" + sha256(key).hexdigest()}

    def find(self, digest):
        if not self.path.exists():
            return None
        with closing(self._connect()) as db:
            row = db.execute("SELECT ref FROM refs WHERE digest=?", (digest,)).fetchone()
        if row and "hx:" + sha256(row[0]).hexdigest() == digest:
            return row[0]
