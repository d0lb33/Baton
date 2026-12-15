"""Read-only BeginSync subscription. Relay validated changes to the sync worker."""
from exchange_mail import hx, hx_frames as frames
from exchange_mail.hx_wire import _Writer


def subscribe(folder, baseline, options):
    fields = [(p, v) for p, v in frames._fields(baseline) if v is not None]
    values = dict(fields)
    group = "0.44/19.10/19.11/"
    if values.get(group + "1.21/21.27") != folder:
        raise ValueError("wrong subscription folder")
    ticks = [v for p, v in fields if p == group + "0.49/0.53" and type(v) is int]
    w = _Writer()
    w.tag(0, 44)
    w.tag(20, 8)
    w.binary(21, 44, folder)
    w.number(1, 24, 25)
    w.number(8, 62, 61)
    w.number(33, 16, 1)
    w.number(71, 58, 0)
    w.end()
    w.tag(19, 59)
    w.tag(19, 60)
    w.number(19, 61, 0)
    w.number(52, 49, 1)
    w.end()
    w.tag(19, 63)
    w.tag(20, 9)
    w.binary(21, 44, folder)
    w.number(22, 23, 2)
    if ticks:
        w.number(26, 7, min(ticks))
        w.number(26, 27, min(ticks))
    w.number(71, 58, 0)
    w.end()
    w.number(51, 35, 0)
    w.end()
    w.tag(0, 45)
    w.number(4, 57, values[group + "0.45/4.57"])
    w.number(19, 7, values[group + "0.45/19.7"])
    w.end()
    w.number(22, 52, 0)
    w.tag(32, 16)
    w.number(22, 8, 2)
    w.number(30, 20, 1)
    w.number(31, 12, 0)
    w.number(31, 38, 1)
    w.text(31, 21, options.field_21)
    w.text(31, 22, options.field_22)
    w.end()
    w.number(32, 17, 1)
    w.number(32, 18, 1)
    w.end()
    w.number(32, 23, 0)
    w.number(33, 14, 0)
    return w.finish()


def move_hint(document, source):
    """A removal and one other changed folder suggest a destination, never prove it."""
    removed, folders = set(), set()
    for path, value in frames._fields(document):
        if not isinstance(value, bytes) or not value:
            continue
        if path == "4.28/1.25/1.28/1.44/21.27":
            removed.add(value)
        elif path == "4.28/1.25/1.28/1.43/21.27":
            folders.add(value)
    if removed and source in folders and len(folders) == 2:
        return removed, (folders - {source}).pop()


def events(chunks, expected, *, source=None):
    """Expose folder metadata only after validating the frame and subscription."""
    from exchange_mail import MailError
    buffer = bytearray()
    start, end = frames._START, frames._END
    ready = False
    opening = {**expected, "255.5/255.7": 1}
    for chunk in chunks:
        buffer.extend(chunk)
        while len(buffer) >= len(start):
            if not buffer.startswith(start):
                # Some servers only return the ordinary bare BeginSync page.
                raise MailError("No streaming response.", code="stream_unavailable")
            if len(buffer) < len(start) + 12:
                break
            a, b, total = frames._LENGTHS.unpack_from(buffer, len(start))
            if a + b != total or total > frames.MAX_DOCUMENT:
                raise ValueError("invalid frame size")
            stop = len(start) + 12 + total
            if len(buffer) < stop + len(end):
                break
            if not buffer.startswith(end, stop):
                raise ValueError("invalid end marker")
            envelope, doc = frames.split(bytes(buffer[len(start):stop]), allow_empty=True)
            del buffer[:stop + len(end)]
            actual = frames.correlation(envelope)
            if frames.service_status(envelope) != 0:
                raise MailError("Unexpected stream envelope.", code="hx_reply_mismatch")
            if not doc:
                # Exchange sends a control frame with 255.7=1 before BeginSync.
                if actual not in (expected, opening):
                    raise MailError("Unexpected stream control.", code="hx_reply_mismatch")
                continue
            fields = frames._fields(doc)
            root = next(fields)[0]
            if root not in ("0.44", "4.28", "9.56"):
                raise ValueError("unexpected stream event")
            # Bind the channel to a successful reply to our own BeginSync first.
            # Unsolicited batches on this channel use the reserved ID zero.
            match = expected
            if ready and root == "4.28":
                match = {**expected, frames.REQUEST_ID: 0}
            if actual != match or (not ready and root != "0.44"):
                raise MailError("Unexpected stream envelope.", code="hx_reply_mismatch")
            for _ in fields:
                pass
            ready = True
            if source is None:
                yield root
            else:
                yield root, move_hint(doc, source) if root == "4.28" else None, hx._folder_updates(doc)
    if buffer:
        raise ValueError("incomplete frame")
