"""Offline mitmdump addon. Pipe selected Hx reply documents to the CLI."""
import sys

if __package__ == "exchange_mail":
    from .hx_frames import HEADER, paired_documents, split
else:  # mitmdump loads the addon directly from its directory.
    from hx_frames import HEADER, paired_documents, split

HOSTS = {"outlook.office.com", "outlook.office365.com", "outlook.cloud.microsoft"}
# SWITCH_PAGE, page, tag with contents. Fetch, sync, summary, search and files.
MESSAGE_ROOTS = (b"\x00\x0d\x5f", b"\x00\x0d\x60", b"\x00\x09\x78", b"\x00\x20\x64",
                 b"\x00\x04\x5c")
ROOTS = MESSAGE_ROOTS + (b"\x00\x02\x62",)


def is_mail_document(document):
    # BeginSync can use page zero implicitly or explicitly. Only parse complete
    # application documents here. The flow importer also sees long-lived streams.
    return (isinstance(document, bytes) and document.startswith(HEADER)
            and document.startswith(MESSAGE_ROOTS + (b"\x6c", b"\x00\x00\x6c"), len(HEADER)))


def application_document(body):
    try:
        _, document = split(body)
    except ValueError:
        return None
    return document if document.startswith(ROOTS, len(HEADER)) else None


def response(flow):
    if sys.stdout.isatty() or flow.response.status_code != 200:
        return
    req = flow.request
    if req.host.lower() not in HOSTS or not req.path.split("?", 1)[0].lower().endswith("/servicechannel.hxs"):
        return
    body = flow.response.get_content(strict=False) or b""
    # Other operations include streams and empty replies. Inspect only the
    # predicted application boundary of a candidate single mail response.
    offset = 12 + int.from_bytes(body[:4], "little")
    if not (body.startswith(HEADER, offset) and body.startswith(ROOTS, offset + len(HEADER))):
        return
    try:
        query, doc = paired_documents(req.get_content(strict=False) or b"", body)
        if query[len(HEADER):len(HEADER)+3] != doc[len(HEADER):len(HEADER)+3]:
            raise ValueError("mismatched Hx operation")
    except ValueError:
        # _documents rejects zero-length frames and cancels the whole import.
        # Silently dropping this record could replace a complete snapshot.
        sys.stdout.buffer.write(bytes(4))
        return
    sys.stdout.buffer.write(len(doc).to_bytes(4, "little") + doc)
