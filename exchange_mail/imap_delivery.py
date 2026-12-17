"""One reviewed, immutable IMAP draft per authenticated SMTP attempt."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import os

from . import MailError, auth, desktop_review, imap_account, send_confirmation


@contextmanager
def writer():
    """Serialize user mutations across Baton CLI, desktop and MCP processes."""
    fd = os.open(auth.STATE / "imap-write.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MailError("Another mailbox change is in progress. No action taken.", code="mailbox_busy") from None
        yield


def _duplicate():
    return MailError("Submission already attempted. Check Sent and the recipient before any further action.",
                     code="send_already_attempted")


def require_unsent(cache, draft):
    """Refuse both submission and replacement under a new UID after an attempted send."""
    key = "imap:" + sha256((draft.get("internet_message_id") or draft["id"]).encode()).hexdigest()
    if cache.db.execute("SELECT 1 FROM hx_submissions WHERE account=? AND message_key=?",
                        (cache.account, key)).fetchone():
        raise _duplicate()
    return key


def send(drafts, local_id, expected_revision, *, parent_local_id=None, context=None, confirmation="auto",
         verify_access=None, check_cancelled=None):
    from . import imap_smtp
    if confirmation == "desktop" and not desktop_review.enabled():
        raise MailError("Open Baton to review this send.", code="send_review_required")
    saved = drafts.snapshot(local_id, expected_revision)
    d = saved.draft
    account, db = drafts.cache.account, drafts.cache.db
    if saved.revision != expected_revision or not expected_revision or not saved.recipients:
        raise MailError("Read this addressed IMAP draft again before sending.", code="send_conflict")
    if parent_local_id is not None:
        parent = drafts.client.read(parent_local_id)
        if not parent.get("internet_message_id") or parent["internet_message_id"] != d.get("in_reply_to"):
            raise MailError("Could not verify the reply parent.", code="send_conflict")
    key = require_unsent(drafts.cache, d)
    visible = [a for role in ("to", "cc", "bcc") for a in d.get(role, [])]
    if (set(visible) != set(saved.recipients) or not all(a.isprintable() for a in visible)
            or not all(a.isprintable() for a in d.get("reply_to", []))):
        raise MailError("Could not confirm the complete audience.", code="send_conflict")
    to = ", ".join(d.get("to", [])) or "none"
    details = send_confirmation.saved_details(saved.raw, d)
    send_confirmation.validate(saved.sender, to, d["subject"], d["body"])
    if desktop_review.enabled():
        approved = desktop_review.check(drafts, local_id, saved.raw, d, saved.sender, details)
    else:
        approved = send_confirmation.approve(sender=saved.sender, to=to, subject=d["subject"], body=d["body"],
                                             details=details, context=None if confirmation == "macos" else context)
    if approved is not True:
        raise MailError("Send declined. The draft was retained.", code="send_cancelled")

    def check_grant():
        if verify_access:
            verify_access()
        if check_cancelled:
            check_cancelled()

    # A user may have disconnected this account while reviewing the draft.
    check_grant()
    fresh = drafts.snapshot(local_id, expected_revision)
    if (fresh.revision, fresh.sender, fresh.recipients, fresh.data) != (
            saved.revision, saved.sender, saved.recipients, saved.data):
        raise MailError("Draft changed during approval. Nothing sent.", code="send_conflict")
    profile = imap_account.load()
    if (profile["identity"] != account or profile["email"] != saved.sender
            or profile.get("provider", "yahoo") != drafts.client.provider):
        raise MailError("The sending account changed. Nothing sent.", code="account_changed")
    check_grant()
    # Commit independently before SMTP. A lost final response, crash, or failed
    # cache write after DATA must never cause an automatic second submission.
    with db:
        if not db.execute("INSERT OR IGNORE INTO hx_submissions(account,message_key) VALUES(?,?)",
                          (account, key)).rowcount:
            raise _duplicate()

    def release_unsent():
        with db:
            db.execute("DELETE FROM hx_submissions WHERE account=? AND message_key=? AND confirmed=0",
                       (account, key))

    def before_data():
        try:
            check_grant()
        except BaseException:
            # Neither cancellation nor revoked access can reach DATA.
            release_unsent()
            raise

    try:
        imap_smtp.submit(saved, profile["password"], provider=drafts.client.provider, before_data=before_data)
    except MailError as exc:
        if exc.code == "send_rejected":
            # SMTP explicitly rejected this delivery. Future attempts still require a fresh review.
            release_unsent()
        raise
    except Exception:
        raise MailError("Submission uncertain. Check Sent and the recipient. Do not retry.",
                        code="send_unconfirmed") from None
    result = dict(local_id=local_id, outcome="smtp_accepted", to=d.get("to", []), draft_removed=False)
    try:
        with db:
            db.execute("UPDATE hx_submissions SET confirmed=1 WHERE account=? AND message_key=?", (account, key))
        if verify_access:
            verify_access()
        result["draft_removed"] = bool(drafts.cleanup(saved))
    except Exception:
        pass  # The SMTP success is authoritative even when IMAP or local storage subsequently fails.
    if not result["draft_removed"]:
        result["warning"] = "The server accepted the message. Draft cleanup unconfirmed. Do not resend."
    return result
