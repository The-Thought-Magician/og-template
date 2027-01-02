"""MIME parts of a stored message, kept as exact bytes, for BODY sections and BODYSTRUCTURE.

The parts are cut out of the raw bytes, not re-built from a parsed tree, so a client that asks
for part 2 gets the same bytes that were stored. Only the boundary lines are read. Parameters
use the simple `name=value` form; RFC 2231 continuations are not joined (a known limit).
"""

from dataclasses import dataclass, field

from app.mailserver import message
from app.mailserver.imap_wire import nstring, qstring

MAX_DEPTH = 20
MAX_PARTS = 500
DEFAULT_TYPE = ("text", "plain")


@dataclass
class Part:
    raw: bytes
    head: bytes
    body: bytes
    children: list["Part"] = field(default_factory=list)

    @property
    def kind(self) -> tuple[str, str]:
        main, sub, _ = content_type(self.head)
        return main, sub


def parse(raw: bytes, depth: int = 0, budget: list[int] | None = None) -> Part:
    """Cut a message or a part into its children. Depth and the part count are limited."""
    budget = budget if budget is not None else [MAX_PARTS]
    head, body = message.split(raw)
    part = Part(raw=raw, head=head, body=body)
    main, _, params = content_type(head)
    boundary = params.get("boundary")
    if main == "multipart" and boundary and depth < MAX_DEPTH:
        for chunk in _children(body, boundary.encode("ascii", errors="replace")):
            budget[0] -= 1
            if budget[0] < 0:
                raise ValueError("the message has too many parts")
            part.children.append(parse(chunk, depth + 1, budget))
    return part


def content_type(head: bytes) -> tuple[str, str, dict[str, str]]:
    """The type, subtype and parameters of a part. Missing or bad values are text/plain."""
    values = message.values(head, "content-type")
    if not values:
        return DEFAULT_TYPE[0], DEFAULT_TYPE[1], {}
    first, *rest = _split(values[0])
    main, _, sub = first.strip().lower().partition("/")
    if not main or not sub:
        return DEFAULT_TYPE[0], DEFAULT_TYPE[1], {}
    params: dict[str, str] = {}
    for item in rest:
        name, sep, value = item.partition("=")
        if sep and name.strip():
            params[name.strip().lower()] = value.strip().strip('"')
    return main, sub, params


def find(part: Part, numbers: list[int]) -> Part | None:
    """The part at a path such as [2, 1]. A single part is part 1 of itself."""
    current: Part | None = part
    for number in numbers:
        if current is None:
            return None
        if current.children:
            current = current.children[number - 1] if 0 < number <= len(current.children) else None
        elif number == 1:
            continue
        else:
            return None
    return current


def bodystructure(part: Part, extensible: bool = True) -> bytes:
    """The BODYSTRUCTURE of a part, as RFC 9051 writes it, with or without extension fields."""
    if part.children:
        parts = b"".join(bodystructure(child, extensible) for child in part.children)
        _, sub, params = content_type(part.head)
        body = parts + b" " + qstring(sub.upper()) + b" " + _params(params)
        if extensible:
            body += b" NIL NIL NIL"
        return b"(" + body + b")"
    main, sub, params = content_type(part.head)
    encoding = _first(part.head, "content-transfer-encoding") or "7bit"
    fields = [
        qstring(main.upper()),
        qstring(sub.upper()),
        _params(params),
        nstring(_first(part.head, "content-id")),
        nstring(_first(part.head, "content-description")),
        qstring(encoding.upper()),
        str(len(part.body)).encode("ascii"),
    ]
    if main == "text":
        fields.append(str(part.body.count(b"\n")).encode("ascii"))
    body = b" ".join(fields)
    if extensible:
        body += b" NIL NIL NIL NIL"
    return b"(" + body + b")"


def _params(params: dict[str, str]) -> bytes:
    """A parameter list, or NIL when there are none. Extension fields are added by the caller."""
    if not params:
        return b"NIL"
    items = b" ".join(qstring(k) + b" " + qstring(v) for k, v in params.items())
    return b"(" + items + b")"


def _first(head: bytes, name: str) -> str | None:
    values = message.values(head, name)
    return values[0].strip() if values else None


def _split(value: str) -> list[str]:
    """Split on semicolons that are outside quotes."""
    out: list[str] = []
    current: list[str] = []
    quoted = False
    for ch in value:
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            out.append("".join(current))
            current = []
        else:
            current.append(ch)
    out.append("".join(current))
    return out


def _children(body: bytes, boundary: bytes) -> list[bytes]:
    """The bytes of each part between the delimiter lines. The CRLF before a delimiter is not a
    part."""
    text = b"\r\n" + body
    marker = b"\r\n--" + boundary
    starts: list[tuple[int, int]] = []
    closed = False
    pos = text.find(marker)
    while pos != -1:
        after = pos + len(marker)
        line_end = text.find(b"\r\n", after)
        if line_end == -1:
            break
        tail = text[after:line_end]
        if tail.strip() == b"--":
            starts.append((pos, -1))
            closed = True
            break
        if tail.strip() == b"":
            starts.append((pos, line_end + 2))
        pos = text.find(marker, after)
    if not closed:
        starts.append((len(text), -1))
    return [
        text[content:next_pos]
        for (_, content), (next_pos, _) in zip(starts, starts[1:], strict=False)
    ]
