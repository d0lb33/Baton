"""Optional SQLite substring index. The mailbox table remains the source of truth."""
from sqlcipher3 import dbapi2 as sqlite3


def install(db):
    """Migrate existing mail once, with index updates in the same transaction as each write."""
    if available(db):
        return
    # The bundled SQLite can delete contentless rows directly. Older versions
    # with trigram support use a normal FTS table instead.
    options = ", content='', contentless_delete=1" if sqlite3.sqlite_version_info >= (3, 43) else ""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if available(db):
            return
        try:
            db.execute(f"""CREATE VIRTUAL TABLE mail_trigrams USING fts5(
                subject, sender, preview, body, filenames, tokenize='trigram case_sensitive 1'{options}
            )""")
        except sqlite3.OperationalError as exc:
            if any(t in str(exc).lower() for t in ("no such module", "tokenizer", "no such token")):
                return
            raise

        def populate(row):
            return f"""INSERT INTO mail_trigrams(rowid,subject,sender,preview,body,filenames)
                SELECT {row}.id, casefold(json_extract({row}.summary,'$.subject')),
                    casefold(json_extract({row}.summary,'$.from')) || char(10) ||
                    casefold(json_extract({row}.summary,'$.from_name')),
                    casefold(json_extract({row}.summary,'$.preview')),
                    casefold(json_extract({row}.details,'$.body')),
                    (SELECT group_concat(casefold(json_extract(a.value,'$.name')),char(10))
                     FROM json_each({row}.details,'$.attachments') a)"""

        db.execute(populate("m") + " FROM messages m")
        db.execute(f"""CREATE TRIGGER mail_index_insert AFTER INSERT ON messages
                       BEGIN {populate("new")}; END""")
        db.execute("""CREATE TRIGGER mail_index_delete AFTER DELETE ON messages
                      BEGIN DELETE FROM mail_trigrams WHERE rowid=old.id; END""")
        db.execute(f"""CREATE TRIGGER mail_index_update AFTER UPDATE OF summary,details ON messages
            WHEN old.summary IS NOT new.summary OR old.details IS NOT new.details
            BEGIN
                DELETE FROM mail_trigrams WHERE rowid=old.id;
                {populate("new")};
            END""")


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='mail_trigrams'").fetchone())


def candidates(query, sender):
    """Only use the index to narrow down candidates. Recheck exact substrings in SQL."""
    terms = []
    for columns, value in (("{subject preview body filenames}", query), ("sender", sender)):
        folded = (value or "").casefold()
        if len(folded) >= 3 and "\0" not in folded:
            terms.append(columns + ' : "' + folded.replace('"', '""') + '"')
    return " AND ".join(terms)
