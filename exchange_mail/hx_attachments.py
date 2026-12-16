"""Match Hx attachment metadata and assemble verified ranges from file replies."""
from hashlib import sha256
from tempfile import TemporaryFile

from . import MailError

MAX_FILE = 150 * 1024 * 1024
FILE_ROOT = b"\x00\x02\x62"
META = {"21.27": "key", "0.36": "name", "0.8": "content_type", "3.35": "size",
        "0.38": "inline", "0.39": "content_id"}
PART = {"21.27": "key", "0.37": "content", "3.35": "total", "3.5": "offset",
        "25.57": "length"}


def file_id(key):
    if not isinstance(key, bytes) or not key:
        raise ValueError("invalid Hx attachment reference")
    return "hx-file:" + sha256(key).hexdigest()


def metadata(fields):
    name = fields.get("name")
    size = fields.get("size")
    if (not isinstance(name, str) or not name or not isinstance(size, int)
            or not isinstance(fields.get("key"), bytes) or not fields["key"]):
        return None
    # The message's 3.35 includes overhead on observed replies. Only a
    # complete 2.34 transfer establishes the actual downloadable length.
    info = {"id": file_id(fields["key"]), "type": "FileAttachment", "reported_size": size,
            "size": None,
            "name": name, "inline": fields.get("inline") == 1}
    if isinstance(fields.get("content_type"), str):
        info["content_type"] = fields["content_type"]
    return info


def parts(fields):
    current = None
    prefix = "2.34/0.35/"
    for path, value in fields:
        if path == "2.34/0.35" and value is None:
            if current:
                yield current
            current = {}
        elif current is not None and value is not None and path.startswith(prefix):
            name = PART.get(path[len(prefix):])
            if name:
                if name in current:
                    raise ValueError("duplicate Hx file field")
                current[name] = value
    if current:
        yield current


class Transfers:
    """Spool chunks off-heap and expose only gap-free, consistent transfers."""

    def __init__(self):
        self.spool = TemporaryFile()
        self.ranges = {}
        self.sizes = {}
        self.invalid = set()

    def close(self):
        self.spool.close()

    def add(self, part):
        key = file_id(part.get("key"))
        total, offset, data = part.get("total"), part.get("offset"), part.get("content")
        if key in self.invalid:
            return
        if (not isinstance(total, int) or not 0 <= total <= MAX_FILE
                or not isinstance(offset, int) or not 0 <= offset <= total
                or not isinstance(data, bytes) or len(data) != part.get("length")
                or offset + len(data) > total or (total and not data)
                or self.sizes.get(key, total) != total):
            self.invalid.add(key)
            return
        self.sizes[key] = total
        ranges = self.ranges.setdefault(key, {})
        if offset in ranges:
            start, size = ranges[offset]
            self.spool.seek(start)
            if size != len(data) or self.spool.read(size) != data:
                self.invalid.add(key)
            return
        self.spool.seek(0, 2)
        ranges[offset] = self.spool.tell(), len(data)
        self.spool.write(data)

    def complete(self):
        for key, ranges in self.ranges.items():
            if key in self.invalid:
                continue
            end = 0
            for offset, (_, size) in sorted(ranges.items()):
                if offset != end:
                    break
                end += size
            else:
                if end == self.sizes[key]:
                    yield key, end

    def read(self, key):
        if key not in self.ranges or key in self.invalid:
            raise MailError("Invalid Hx transfer.")
        data = bytearray()
        for offset, (start, size) in sorted(self.ranges[key].items()):
            if offset != len(data):
                raise MailError("Missing or overlapping Hx file chunks.")
            self.spool.seek(start)
            data.extend(self.spool.read(size))
        if len(data) != self.sizes[key]:
            raise MailError("Incomplete Hx file.")
        return bytes(data)
