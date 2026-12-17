"""Saved drafts are immutable IMAP messages. Replace by verified APPEND, then UID cleanup."""
from dataclasses import dataclass
import re

from . import MailError, compose, drafts, hx, imap_composition as mime, imap_mime, signatures
from .imap_delivery import require_unsent
from .imap_wire import _data, _invalid, _number, _quote


@dataclass(frozen=True, repr=False)
class Submission:
    draft: dict
    raw: dict
    sender: str
    recipients: tuple
    data: bytes
    revision: str
    message_id: str


def _conflict():
    return MailError("Draft changed. Read its current contents again.", code="draft_conflict")


def _draft_required():
    return MailError("Choose an unsent message in Drafts.", code="draft_required")


def _message_id(msg):
    value = msg.get("internet_message_id", "")
    if not imap_mime._ID.fullmatch(value):
        raise MailError("A valid Message-ID is required for this operation.", code="message_id_required")
    return value


class ImapDrafts:
    def __init__(self, client, address):
        self.client = client
        self.cache = client.cache
        self.address = address
        self._files = {}

    def _download(self, key):
        if key not in self._files:
            raise MailError("Unknown file on this message.", code="attachment_not_found")
        return self._files[key]

    def formatted(self, local):
        """Return inert preview inputs for desktop_review, never render them directly."""
        msg, record = self.client._live_record(local, full=True)
        self._files = self.client._parts
        return mime.inspect(record[-1], msg, self._files)[0]

    def _check(self, msg, flags):
        meta = self.client._folders[msg["folder_id"]][1]
        if meta.get("special_use") != "drafts" or b"\\deleted" in flags:
            raise _draft_required()
        if self.client.provider == "gmail":
            labels = {item.casefold() for item in msg["gmail_labels"]}
            if (not msg.get("gmail_message_id") or msg["categories"]
                    or labels & {r"\sent", r"\spam", r"\trash", r"\inbox"}
                    or not (b"\\draft" in flags or labels & {r"\draft", r"\drafts"})):
                raise _draft_required()

    def _read(self, local, expected_revision=None):
        msg, record = self.client._live_record(local, full=True)
        self._check(msg, record[2])
        if expected_revision is not None and msg["draft_revision"] != expected_revision:
            raise _conflict()
        self._files = self.client._parts
        raw, files = mime.inspect(record[-1], msg, self._files, sender=self.address)
        msg["body"] = hx.visible_text(raw["html"])
        return msg, raw, files

    def snapshot(self, local, expected_revision=None):
        """Bind approval to one account, UID, complete audience and reproducible SMTP message."""
        msg, raw, files = self._read(local, expected_revision)
        recipients = tuple(a for k in drafts.ROLES for a in msg[k])
        if not recipients or not msg.get("sent") or not msg.get("subject") or not msg["body"].strip():
            raise _draft_required()
        message_id = _message_id(msg)
        data = mime.serialize(self.address, msg, raw["html"], files.values(), submitting=True)
        return Submission(msg, raw, self.address, recipients, data, msg["draft_revision"], message_id)

    def _uidplus(self):
        if b"UIDPLUS" not in self.client.capabilities():
            raise MailError("Draft writes require UIDPLUS.", code="unsupported_imap_operation")

    def _remove(self, before):
        """Never expunge a mailbox or touch another deleted message."""
        try:
            self._uidplus()
            local = before["local_id"]
            current, record = self.client._live_record(local, full=True, readonly=False)
            self._check(current, record[2])
            if (current["id"] != before["id"] or current["draft_revision"] != before["draft_revision"]
                    or current.get("gmail_message_id") != before.get("gmail_message_id")):
                return False
            uid = str(record[1])
            conn = self.client.connection
            _data(conn.uid("STORE", uid, "+FLAGS.SILENT", r"(\Deleted)"))
            # Gmail may immediately discard a draft on STORE. Do not expunge again.
            if self.client.provider != "gmail" or _data(conn.uid("FETCH", uid, "(UID)")) != [None]:
                _data(conn.uid("EXPUNGE", uid))
                if _data(conn.uid("FETCH", uid, "(UID)")) != [None]:
                    return False
            with self.cache.db as db:
                db.execute("DELETE FROM messages WHERE account=? AND id=? AND remote_id=?",
                           (self.cache.account, local, before["id"]))
            return True
        except Exception:
            # The new draft or accepted send is authoritative. Never replay the earlier write.
            return False

    def cleanup(self, snapshot):
        return (snapshot.sender == self.address and snapshot.revision == snapshot.draft["draft_revision"]
                and self._remove(snapshot.draft))

    def _append(self, data, *, before=None, request=None):
        self._uidplus()
        meta, epoch, _ = self.client._select("drafts")
        fid = meta["folder_id"]
        if meta.get("special_use") != "drafts":
            raise _draft_required()
        flags = [r"\Draft", r"\Seen"]
        if before:
            fresh, record = self.client._live_record(before["local_id"], full=True)
            self._check(fresh, record[2])
            if (before["folder_id"] != fid or before["draft_revision"] != fresh.get("draft_revision")
                    or fresh.get("gmail_message_id") != before.get("gmail_message_id")):
                raise _conflict()
            if not fresh["is_read"]:
                flags.remove(r"\Seen")
            if fresh["flagged"]:
                flags.append(r"\Flagged")
            if self.client.provider != "gmail":
                flags.extend(fresh["categories"])
        name = _quote(self.client._folders[fid][0])
        if request:
            key, existing = drafts.reserve(self.cache, *request)
            if existing is not None:
                return dict(local_id=existing, outcome="previously_confirmed")
        try:
            rows = _data(self.client.connection.append(name, "(" + " ".join(flags) + ")", None, data))
            match = re.match(rb"^\[APPENDUID (\d+) (\d+)\]", rows[0], re.I)
            if not match or _number(match[1]) != epoch:
                raise _invalid()
            uid = _number(match[2])
            _, actual, _ = self.client._select(fid)
            if actual != epoch:
                raise _invalid()
            record = self.client._fetch_one(uid, full=True)
            with self.cache.db as db:
                local = self.client._store(meta, epoch, record, full=True)
                msg = self.cache.read(local)
                self._check(msg, record[2])
                if record[-1] != data:
                    mime.verify_append(data, record[-1], msg, self.client._parts, self.address)
                if request:
                    drafts.confirm(self.cache, key, local)
                if before:
                    if (local == before["local_id"] or self.client.provider == "gmail"
                            and msg["gmail_message_id"] == before["gmail_message_id"]):
                        raise _invalid()
                    db.execute("UPDATE hx_draft_requests SET local_id=? WHERE account=? AND local_id=?",
                               (local, self.cache.account, before["local_id"]))
        except Exception:
            raise MailError("Draft save unconfirmed. Check Drafts before retrying.",
                            code="draft_unconfirmed") from None
        result = dict(local_id=local, draft_revision=msg["draft_revision"], outcome="saved")
        if before:
            result.update(previous_local_id=before["local_id"], previous_removed=self._remove(before))
            if not result["previous_removed"]:
                result["warning"] = "Replacement saved. The previous draft may remain. Inspect both before sending."
        return result

    def _create(self, fields, body, request_id, body_format, footer, attachments, **extra):
        html = mime.render(fields["subject"], body, body_format, footer)
        files = mime.files_for_create(attachments, footer)
        data = mime.serialize(self.address, fields, html, files)
        digest = drafts.fingerprint(fields=fields, html=html, files=[f.fingerprint() for f in files], **extra)
        result = self._append(data, request=(request_id, digest))
        if result["outcome"] == "previously_confirmed":
            return result
        if footer:
            result["signature"] = footer.slot
        if files:
            result["attachments"] = self.cache.attachments(result["local_id"])
        return result

    def draft(self, subject, body, *, request_id, to_self=False, to=(), cc=(), bcc=(),
              body_format="plain", signature="auto", attachments=()):
        if not isinstance(body, str) or type(to_self) is not bool or (to_self and (to or cc or bcc)):
            raise MailError("Provide text and one recipient selection.", code="invalid_draft")
        groups = drafts.recipients([self.address] if to_self else to, cc, bcc)
        body = compose.normalized(body)
        footer = None if to_self else signatures.select(self.cache.account, signature)
        result = self._create(dict(groups, subject=subject), footer.strip_copy(body) if footer else body,
                              request_id, body_format, footer, attachments)
        return dict(result, **groups)

    def preview_reply(self, local_id, reply_all=False):
        return self.reply(local_id, reply_all=reply_all)

    def reply(self, identifier, *, reply_all=False, body=None, request_id=None, quote=True,
              body_format="plain", signature="auto", attachments=(), expected_plan=None):
        if type(reply_all) is not bool or type(quote) is not bool:
            raise MailError("Invalid reply options.", code="invalid_draft")
        parent = self.client.read(identifier)
        parent_id = _message_id(parent)
        plan = drafts.plan(parent, [self.address], reply_all)
        plan["subject"] = plan["subject"].strip()
        if expected_plan is not None and plan != expected_plan:
            raise MailError("The reply changed. Preview the recipients again.", code="draft_conflict")
        if body is None and request_id is None:
            return plan
        if not isinstance(body, str) or not body.strip():
            raise MailError("Provide a nonempty reply.", code="invalid_draft")
        footer = signatures.select(self.cache.account, signature, reply=True)
        body = compose.normalized(body)
        if footer:
            body = footer.strip_copy(body)
        parent["body"] = compose.normalized(parent["body"]).strip()
        # Always isolate quoted text from HTML/Markdown processing, even if the
        # parent has no subject or its entire payload consists of attachments.
        if quote:
            parent["subject"] = parent["subject"] or "(no subject)"
            content = drafts.quoted_body(parent, body)
            if not parent["body"]:
                content += "\n\n"
        else:
            content = body
        refs = parent.get("references") or ([parent["in_reply_to"]] if parent.get("in_reply_to") else [])
        refs = [r for r in refs if r != parent_id]
        if len(refs) > 31:
            refs = [refs[0], *refs[-30:]]
        fields = dict(plan, in_reply_to=parent_id, references=[*refs, parent_id])
        result = self._create(fields, content, request_id, body_format, footer, attachments, parent=parent["id"])
        return dict(plan, parent_verified=True, **result)

    def _replace(self, before, html, files, *, subject=None):
        require_unsent(self.cache, before)
        fields = dict(before, subject=before["subject"] if subject is None else subject)
        return self._append(mime.serialize(self.address, fields, html, files), before=before)

    def update_draft(self, local, *, expected_subject, subject, body, expected_body=None, expected_revision=None,
                     parent_local_id=None, body_format="plain", preserve_quote=False, signature="auto"):
        if ((expected_body is None) == (expected_revision is None) or type(preserve_quote) is not bool
                or not isinstance(body, str) or not isinstance(expected_body if expected_revision is None
                                                              else expected_revision, str)):
            raise MailError("Provide expected_revision or expected_body.", code="invalid_arguments")
        msg, raw, files = self._read(local, expected_revision)
        if (expected_subject != msg["subject"] or expected_body is not None
                and not compose.same_edit_text(msg["body"], compose.normalized(expected_body).strip())):
            raise _conflict()
        if parent_local_id is not None:
            parent = self.client.read(parent_local_id)
            if _message_id(parent) != msg.get("in_reply_to"):
                raise _conflict()
        footer, body = signatures.edit(self.cache.account, signature, raw["html"], compose.normalized(body))
        body, _ = compose.edit_content(body, msg["body"], raw["html"], preserve_quote=preserve_quote)
        html = mime.render(subject, body, body_format, footer)
        if html == raw["html"] and subject == msg["subject"]:
            return dict(local_id=local, outcome="unchanged", draft_revision=msg["draft_revision"])
        old = signatures.replaced_logo(raw["html"], footer)
        blobs = []
        for item in files.values():
            if item.cid and item.cid in (old, footer and footer.content_id):
                if not item.inline or signatures.logo_id(item.data) != item.cid:
                    raise _conflict()
            else:
                blobs.append(item)
        result = self._replace(msg, html, mime.files_for_create((), footer) + blobs, subject=subject)
        return dict(result, outcome="updated")

    def attach_from_message(self, local_id, source_local_id, attachment_id):
        source = self.client.read(source_local_id)
        item = next((f for f in source["attachments"] if f["id"] == attachment_id), None)
        if not item:
            raise MailError("Unknown attachment on this message.", code="attachment_not_found")
        return self.attach(local_id, name=item["name"], data=self.client.download(source_local_id, attachment_id),
                           content_type=item["content_type"])

    def attach(self, local, *, name, data, content_type="application/octet-stream"):
        file = mime.File(name, data, content_type)
        msg, raw, files = self._read(local)
        matches = [key for key, f in files.items() if f.name.casefold() == name.casefold()]
        if matches:
            if len(matches) == 1 and files[matches[0]] == file:
                return dict(local_id=local, attachment_id=matches[0], outcome="already_attached",
                            draft_revision=msg["draft_revision"])
            raise MailError("A different attachment has that name.", code="attachment_conflict")
        result = self._replace(msg, raw["html"], [*files.values(), file])
        added = next(a for a in self.cache.attachments(result["local_id"]) if a["name"] == name)
        return dict(result, attachment_id=added["id"], outcome="attached", size=len(data))

    def detach(self, local, *, attachment_id):
        msg, raw, files = self._read(local)
        if attachment_id not in files:
            raise MailError("Unknown attachment on this draft.", code="attachment_not_found")
        file = files.pop(attachment_id)
        if file.cid and "cid:" + file.cid in raw["html"]:
            raise MailError("Remove the inline image from the body first.", code="attachment_conflict")
        result = self._replace(msg, raw["html"], files.values())
        return dict(result, attachment_id=attachment_id, outcome="removed")
