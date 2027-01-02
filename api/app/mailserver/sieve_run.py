"""Runs a checked Sieve script (from sieve_parse) on one message, and says what to do with it.

The result is an `Outcome`: the folders to store a copy in, the addresses to redirect to, or a
reason to reject the message. With no action that cancels the implicit keep, the message goes to
INBOX. A Sieve script has no loops, so one run always ends, and its length is bounded by the
script size limit.
"""

import email.utils
from dataclasses import dataclass, field

from app.mailserver import message
from app.mailserver.sieve_parse import ADDRESS_PARTS, MATCH_TAGS, Node, SieveError, Tag, parse

DEFAULT_COMPARATOR = "i;ascii-casemap"
# One message copied or sent on to more addresses than this would multiply its bytes in the queue.
MAX_ACTIONS = 20


@dataclass(frozen=True)
class Envelope:
    """The SMTP sender and the recipient of this delivery. The sender may be empty for a bounce."""

    sender: str
    recipient: str


@dataclass
class Outcome:
    # Folder and the flags of each copy to store, with one copy per folder.
    stores: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    redirects: list[str] = field(default_factory=list)
    reject: str | None = None


def evaluate(script: str, raw: bytes, envelope: Envelope) -> Outcome:
    """Parse a script and run it. Raises SieveError if the script is not valid."""
    return run(parse(script), raw, envelope)


def run(nodes: list[Node], raw: bytes, envelope: Envelope) -> Outcome:
    state = _Run(raw, envelope)
    state.block(nodes)
    if state.reject is None and state.implicit_keep:
        state.store("INBOX")
    seen: set[str] = set()
    outcome = Outcome(reject=state.reject)
    for folder, flags in state.stores:
        if folder not in seen and state.reject is None:
            seen.add(folder)
            outcome.stores.append((folder, flags))
    if state.reject is None:
        outcome.redirects = list(dict.fromkeys(state.redirects))
        if len(outcome.redirects) > MAX_ACTIONS or len(outcome.stores) > MAX_ACTIONS:
            raise SieveError("the script acts on too many folders or addresses for one message")
    return outcome


class _Run:
    def __init__(self, raw: bytes, envelope: Envelope) -> None:
        self.raw = raw
        self.envelope = envelope
        self.flags: set[str] = set()
        self.implicit_keep = True
        self.stopped = False
        self.reject: str | None = None
        self.stores: list[tuple[str, tuple[str, ...]]] = []
        self.redirects: list[str] = []
        self._fields = None

    def store(self, folder: str) -> None:
        self.stores.append((folder, tuple(sorted(self.flags))))

    def block(self, nodes: list[Node]) -> None:
        for node in nodes:
            if self.stopped or self.reject is not None:
                return
            self.command(node)

    def command(self, node: Node) -> None:
        name = node.name
        if name == "if":
            for test, body in node.branches:
                if self.test(test):
                    self.block(body)
                    return
            if node.otherwise is not None:
                self.block(node.otherwise)
        elif name == "keep":
            self.store("INBOX")
            self.implicit_keep = False
        elif name == "fileinto":
            self.store(str(node.args[-1]))
            if not _has_tag(node, "copy"):
                self.implicit_keep = False
        elif name == "redirect":
            self.redirects.append(str(node.args[-1]))
            if not _has_tag(node, "copy"):
                self.implicit_keep = False
        elif name == "discard":
            self.implicit_keep = False
        elif name in ("reject", "ereject"):
            self.reject = str(node.args[0])
            self.implicit_keep = False
        elif name == "stop":
            self.stopped = True
        elif name == "setflag":
            self.flags = set(_as_list(node.args[0]))
        elif name == "addflag":
            self.flags |= set(_as_list(node.args[0]))
        elif name == "removeflag":
            self.flags -= set(_as_list(node.args[0]))

    def test(self, node: Node) -> bool:
        name = node.name
        if name == "true":
            return True
        if name == "false":
            return False
        if name == "not":
            return not self.test(node.tests[0])
        if name == "allof":
            return all(self.test(sub) for sub in node.tests)
        if name == "anyof":
            return any(self.test(sub) for sub in node.tests)
        if name == "size":
            limit = next(arg for arg in node.args if isinstance(arg, int))
            tag = next(arg.name for arg in node.args if isinstance(arg, Tag))
            return len(self.raw) > limit if tag == "over" else len(self.raw) < limit
        if name == "exists":
            present = self._header_map()
            return all(name_.lower() in present for name_ in _as_list(node.args[0]))
        if name == "envelope":
            return self._envelope(node)
        return self._header_or_address(node)

    def _header_or_address(self, node: Node) -> bool:
        match, comparator, part, strings = _options(node)
        names, keys = strings[0], strings[1]
        present = self._header_map()
        for header in names:
            for value in present.get(header.lower(), []):
                candidates = _addresses(value, part) if node.name == "address" else [value]
                if any(_match(item, keys, match, comparator) for item in candidates):
                    return True
        return False

    def _envelope(self, node: Node) -> bool:
        match, comparator, part, strings = _options(node)
        names, keys = strings[0], strings[1]
        for env_name in names:
            value = self.envelope.sender if env_name.lower() == "from" else self.envelope.recipient
            if env_name.lower() not in ("from", "to"):
                continue
            if any(_match(item, keys, match, comparator) for item in _address_part(value, part)):
                return True
        return False

    def _header_map(self) -> dict[str, list[str]]:
        if self._fields is None:
            self._fields = {}
            for item in message.fields(self.raw):
                _, _, raw_value = item.raw.partition(b":")
                value = raw_value.decode("utf-8", "replace")
                self._fields.setdefault(item.name, []).append(" ".join(value.split()))
        return self._fields


def _has_tag(node: Node, tag: str) -> bool:
    return any(isinstance(arg, Tag) and arg.name == tag for arg in node.args)


def _as_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def _options(node: Node) -> tuple[str, str, str, list[list[str]]]:
    """The match type, comparator, address part, and the string arguments of a test."""
    match = "is"
    comparator = DEFAULT_COMPARATOR
    part = "all"
    strings: list[list[str]] = []
    args = node.args
    index = 0
    while index < len(args):
        arg = args[index]
        if isinstance(arg, Tag):
            if arg.name in MATCH_TAGS:
                match = arg.name
            elif arg.name in ADDRESS_PARTS:
                part = arg.name
            else:  # the parser allows no other tag, and checks that a comparator's value follows
                comparator = str(args[index + 1])
                index += 1
        else:  # a string or a list of strings: the parser refuses a number in these tests
            strings.append(_as_list(arg))
        index += 1
    return match, comparator, part, strings


def _addresses(value: str, part: str) -> list[str]:
    """The addresses in a header value, each cut to the address part that the test asks for."""
    out: list[str] = []
    for _, addr in email.utils.getaddresses([value]):
        if addr:
            out.extend(_address_part(addr, part))
    return out


def _address_part(addr: str, part: str) -> list[str]:
    local, _, domain = addr.rpartition("@")
    if part == "localpart":
        return [local]
    if part == "domain":
        return [domain]
    return [addr]


def _match(value: str, keys: list[str], match: str, comparator: str) -> bool:
    fold = str.lower if comparator == DEFAULT_COMPARATOR else (lambda text: text)
    text = fold(value)
    for key in keys:
        wanted = fold(key)
        if match == "is" and text == wanted:
            return True
        if match == "contains" and wanted in text:
            return True
        if match == "matches" and _glob(wanted, text):
            return True
    return False


def _glob(pattern: str, text: str) -> bool:
    """Sieve :matches. `*` is any run of characters, `?` is one, and a backslash escapes the next.

    This is the classic two-pointer match, which is linear in the usual case and quadratic at worst.
    It never uses a regular expression, so a long pattern cannot make it run away.
    """
    tokens = _glob_tokens(pattern)
    p = 0
    t = 0
    star = -1
    mark = 0
    while t < len(text):
        if p < len(tokens) and tokens[p] == STAR:
            star = p
            mark = t
            p += 1
        elif p < len(tokens) and (tokens[p] == ANY or tokens[p] == ("lit", text[t])):
            p += 1
            t += 1
        elif star != -1:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(tokens) and tokens[p] == STAR:
        p += 1
    return p == len(tokens)


STAR = ("star",)
ANY = ("any",)


def _glob_tokens(pattern: str) -> list[tuple]:
    """The pattern as tokens: a star, one character of any kind, or one literal character."""
    tokens: list[tuple] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            if not tokens or tokens[-1] != STAR:
                tokens.append(STAR)
        elif ch == "?":
            tokens.append(ANY)
        elif ch == "\\" and i + 1 < len(pattern):
            i += 1
            tokens.append(("lit", pattern[i]))
        else:
            tokens.append(("lit", ch))
        i += 1
    return tokens
