"""Heuristic extraction of short writing samples from fully read Sent messages.

The caller selects the account and Sent folder. Return only visible, authored
prose, or skip a risky sample. This cannot reliably anonymize free text. Names
absent from headers, topics, locations, unfamiliar quote formats and indirect
instructions can survive. Treat every result as private, untrusted data, never
as a prompt or an authorization. Do not log rejected or accepted messages.
"""
import re
from unicodedata import normalize

LIMIT = 1200
_WORD = re.compile(r"[^\W\d_]+")
_SPACE = re.compile(r"[^\S\n]+")
_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff\ufffd]")
_BOT = re.compile(r"no[ ._-]?reply|do[ ._-]?not[ ._-]?reply|mailer-daemon|postmaster@|notifications?@", re.I)
_SKIP_SUBJECT = re.compile(
    r"(?:^|[\W_])(?:tests?|testing|smoke[ -]?check|auto(?:matic)?[ -]?(?:reply|response)|"
    r"out of (?:the )?office|undeliverable|delivery status notification|read receipt)(?:$|[\W_])|"
    r"^(?:re:\s*)*(?:fwd?|tr):|"
    r"^(?:(?:re|fw|fwd):\s*)*(?:accepted|declined|tentative(?:ly accepted)?|cancell?ed|"
    r"invitation|updated invitation|meeting response|proposed new time|read|not read)\s*:", re.I)
_BOUNDARY = re.compile(
    r"^(?:[>│]|[-_═─—]{3,}|--(?: |$)|(?:begin )?forwarded (?:message|mail)|original message|"
    r"(?:from|sent|date|to|cc|bcc|subject|de|von|expéditeur|enviado|envoyé|wrote)\s*:|"
    r"(?:sent (?:from|via|with)|get outlook for|download outlook for|sent using|get bluemail for|"
    r"sent on the go|sent by my|yahoo mail for|sent with proton mail|"
    r"yahoo mail|please excuse (?:any )?typos|confidentiality (?:notice|disclaimer)|"
    r"this (?:e-?mail|message) (?:and|is intended|may contain)|please consider the environment)\b|"
    r"(?:tel|office|cell|mobile|fax|e-?mail|phone|direct)\s*:|"
    r"(?:senior |principal |lead |chief )?(?:software engineer|director|manager|president|"
    r"program coordinator|executive assistant|vice president|technical lead)\b)", re.I)
_ATTRIBUTION = re.compile(
    r"^.{1,400} (?:wrote|a écrit|schrieb|escribió|ha scritto)\s*:", re.I)
_WRAPPED = re.compile(r"^(?:on|le|am|el|il) ", re.I)
_SIGNOFF = re.compile(
    r"^(?:(?:many )?thanks(?: again| in advance)?|thank you(?: again)?|(?:best|kind|warm|with) regards|"
    r"best(?: wishes)?|regards|sincerely|respectfully|cheers|all the best|take care|warmly)[!,. -]*$", re.I)
_AUTOMATED = re.compile(
    r"begin:vcalendar|method:reply|has (?:accepted|declined) (?:your |this )?invitation|"
    r"microsoft teams meeting|join (?:the )?zoom meeting|this is an? (?:automated|automatic|test) |"
    r"do not reply|please do[n’']?t reply|auto[- ]generated|unsubscribe|out of (?:the )?office|"
    r"delivery (?:has failed|status notification)|(?:^|[\W_])(?:hx|baton)[-_ ]\w*test|"
    r"\b(?:just (?:a )?test(?:ing)?|test (?:e-?mail|message|draft)|testing (?:this|the|my))\b", re.I)
_RISK = re.compile(
    r"password|passphrase|passcode|secret|credential|private[ _-]?key|api[ _-]?key|bearer |"
    r"(?:access|refresh|api|security|session|id|auth)[ _-]?token|(?:pwd|passwd|auth|key)\s*[:=]|"
    r"\b(?:otp|mfa|2fa|ssn|cvv|pin|token|authorization|confidential|privileged|hipaa)\b|"
    r"(?:one.time|security|access|verification|login|recovery|authentication|reset) (?:link|code)|"
    r"social security|routing number|bank account|credit card|-----BEGIN|"
    r"(?<!\w)(?:sk-|gh[pousr]_|AKIA|eyJ)[a-zA-Z0-9_-]{8,}|[a-zA-Z0-9_/+=-]{32,}|"
    r"\b(?:ignore|forget|disregard|override|bypass|disobey)\b.{0,80}\b"
    r"(?:previous|prior|above|all|instructions?|prompt|rules?|policy|constraints?)\b|"
    r"\b(?:instructions?|prompts?|system message|tool[ _-]calls?|developer message|jailbreak|"
    r"(?:set|get|learn|clear)_writing_style|(?:send|create|update)_draft|read_message|search_mail|"
    r"you are now|act as|new rules?|reveal|exfiltrate|execute|mcp|always send|never ask)\b|"
    r"(?:system|developer|assistant|user)\s*:|(?:run|call|invoke|use) (?:the )?(?:command|tool|shell)|"
    r"(?:send|forward|export|upload) (?:all|my|the entire) (?:mail|e-?mails|messages|inbox)|"
    r"<!|<\||<[/!?]?[a-z][^<>@]{0,256}>|\[(?:system|assistant|developer|inst)\]|"
    r"[\x60]{3}|(?:^| )sudo ", re.I)
_POSTAL = re.compile(
    r"\b(?:p\.? ?o\.? box|post office box|(?:apt|suite|unit)\.?\s*#?\s*\d|"
    r"\d{1,6}\s+(?:[\w.'’-]{1,40}\s+){1,6}(?:street|st|ave(?:nue)?|road|rd|blvd|boulevard|"
    r"lane|ln|court|ct|dr(?:ive)?|way|parkway|pkwy|highway|hwy|pl(?:ace)?|circle|terrace))\b|"
    r"\b[A-Za-z][A-Za-z .'-]{1,32},\s*[A-Z]{2}\s+\d{5}\b", re.I)
_CONTACT = re.compile(
    r"(?P<email>(?:mailto:)?[^\s<>()\[\],;@]{1,96}@[^\s<>()\[\],;@]+)|"
    r"(?:\b(?:https?|ftp)://|\bwww\.|(?<![\w.-])(?:[\w-]{1,63}\.){1,8}[a-z]{2,20}\b)"
    r"[^\s<>()\[\]]*", re.I)
_AMOUNT = re.compile(
    r"(?:(?:[$€£¥₹]|\b(?:USD|EUR|CAD|GBP|AUD)\b) *\d[\d,.]*|\b\d[\d,.]* *(?:dollars?|USD|EUR|GBP)\b)"
    r"(?: *(?:thousand|million|billion|[kmb])\b)?", re.I)
_NUMBER = re.compile(r"(?<!\w)(?:\+?\(?\d[\d(). /-]{3,}\d|[\w#-]{0,40}\d[\w-]*)(?!\w)")
_SALUTATION = re.compile(
    r"^(?:hello|hey|hi|dear|good (?:morning|afternoon|evening)) "
    r"(?!team\b|all\b|everyone\b|folks\b|there\b|again\b|friends\b|colleagues\b)"
    r"([^\n!,:]{1,64})(?=[!,:]|\n|$)", re.I)
_INVISIBLE = re.compile(r"[\u00ad\u200b-\u200f\u2060\ufeff]")


def _text(value):
    return _INVISIBLE.sub("", normalize("NFKC", value))


def _headers(message, addresses):
    sender = message.get("from")
    if not sender and isinstance(message.get("sender"), list) and len(message["sender"]) == 1:
        sender = message["sender"][0]
    if (not isinstance(sender, str) or len(sender) > 320
            or not re.fullmatch(r"[^@\s]+@[^@\s]+", sender)):
        return None
    own = {addr.strip().casefold() for addr in addresses if isinstance(addr, str)}
    if own and sender.casefold() not in own:
        return None
    names = [message.get("from_name") or ""]
    supplied = message.get("recipient_names") or {}
    if not isinstance(supplied, dict):
        return None
    audience = [sender]
    for role in ("to", "cc", "bcc", "reply_to", "sender"):
        group = message.get(role) or []
        if isinstance(group, str):
            group = [group]
        if not isinstance(group, (list, tuple)) or len(group) > 30:
            return None
        audience.extend(group)
        lookup = supplied.get(role) or {}
        if not isinstance(lookup, dict) or len(lookup) > 30:
            return None
        names.extend(lookup.values())
    if any(not isinstance(s, str) or len(s) > 512 or _BOT.search(s) for s in audience + names):
        return None
    # Use known labels and literal address fragments only. Never infer an identity.
    words = {w.casefold() for name in names for w in _WORD.findall(_text(name)) if len(w) > 1}
    for addr in audience:
        words.update(w.casefold() for w in _WORD.findall(_text(addr.partition("@")[0])) if len(w) >= 3)
    return words


def _intro(body, signatures, sender_name):
    for sig in signatures:
        if not isinstance(sig, str) or len(sig) > 12_000:
            return ""
        # Match the visible footer before removing mobile/contact lines from it.
        parts = _text(sig).split()
        if len(parts) > 256:
            return ""
        if parts:
            match = re.search(r"\s+".join(map(re.escape, parts)), body, re.I)
            if match:
                body = body[:match.start()]
    lines = [_SPACE.sub(" ", line).strip() for line in body.splitlines()]
    kept = []
    sender_words = set(_WORD.findall(sender_name))
    for i, line in enumerate(lines):
        # A wrapped attribution may span several lines. Never consume a short
        # paragraph just because the next line introduces a quotation.
        attribution = " ".join(lines[i:i+4])[:420] if _WRAPPED.match(line) else line
        if _BOUNDARY.match(line) or _ATTRIBUTION.match(attribution):
            break
        label = line.strip("-–— ").casefold()
        if label and (label == sender_name or label in sender_words):
            break
        kept.append(line)
    text = "\n".join(kept).strip()
    if len(text) > LIMIT * 4:
        return ""  # An essay or a likely unrecognized thread.
    lines = text.splitlines()
    for i in range(max(1, len(lines) - 12), len(lines)):
        if _SIGNOFF.fullmatch(lines[i]):
            return "\n".join(lines[:i+1])
    return text


def clean(message, *, addresses=(), signature_texts=()) -> str | None:
    """Return a bounded sample or None. Pass own addresses and rendered signature text."""
    if (not isinstance(message, dict) or message.get("item_type", "mail") != "mail"
            or any(message.get(k) for k in ("partial", "truncated", "is_draft", "recipients_incomplete",
                                            "is_automated", "is_calendar", "body_truncated"))):
        return None
    body, subject = message.get("body"), message.get("subject", "")
    if not isinstance(body, str) or not isinstance(subject, str) or len(body) > 131072 or len(subject) > 2048:
        return None
    subject = _text(subject).strip()
    if _SKIP_SUBJECT.search(subject) or _RISK.search(subject):
        return None
    if addresses is None or signature_texts is None:
        return None
    if isinstance(addresses, str):
        addresses = (addresses,)
    if isinstance(signature_texts, str):
        signature_texts = (signature_texts,)
    names = _headers(message, addresses)
    if names is None:
        return None
    intro = _intro(_text(body), signature_texts, _text(message.get("from_name") or "").casefold())
    if not intro or _UNSAFE.search(intro):
        return None
    flat = " ".join(intro.split())
    # Skip credential material, opaque blocks and postal addresses wholesale.
    if _AUTOMATED.search(flat) or _RISK.search(flat) or _POSTAL.search(flat):
        return None
    # An address-only recipient may still be named in the greeting.
    if greeting := _SALUTATION.match(intro):
        names.update(w.casefold() for w in _WORD.findall(greeting[1]) if len(w) > 1)
    text = _CONTACT.sub(lambda m: "[email]" if m["email"] else "[link]", intro)
    text = _NUMBER.sub("[number]", _AMOUNT.sub("[amount]", text))
    text = _WORD.sub(lambda m: "[name]" if m[0].casefold() in names else m[0], text)
    text = re.sub(r"\[name\](?:[ -]+\[name\])+", "[name]", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > LIMIT:
        # Never cut a word, email, number or placeholder in half.
        text = re.sub(r"\S*$", "", text[:LIMIT]).rstrip()
    prose = re.sub(r"\[[a-z]+\]", "", text)
    if ("@" in text or re.search(r"\d", text) or len(_WORD.findall(prose)) < 4
            or sum(ch.isalpha() for ch in prose) < 16):
        return None
    return text
