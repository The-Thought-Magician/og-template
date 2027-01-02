"""Reads a Sieve script (RFC 5228) into a tree, and checks it before it is kept or run.

Supported: require, if, elsif, else, stop, keep, discard, fileinto, redirect, reject, ereject,
setflag, addflag, removeflag. Tests: address, envelope, header, exists, size, true, false, not,
allof, anyof. Extensions named in `require`: fileinto, copy, reject, ereject, envelope, imap4flags.
Not supported, and refused with a plain sentence: vacation, variables, regex, relational, body,
subaddress, and every other extension. A script that uses one of them is not kept.
"""

import re
from dataclasses import dataclass, field

SUPPORTED_EXTENSIONS = ("fileinto", "copy", "reject", "ereject", "envelope", "imap4flags")
ACTIONS = ("keep", "discard", "fileinto", "redirect", "reject", "ereject", "stop")
FLAG_ACTIONS = ("setflag", "addflag", "removeflag")
TESTS = (
    "address",
    "envelope",
    "header",
    "exists",
    "size",
    "true",
    "false",
    "not",
    "allof",
    "anyof",
)
MATCH_TAGS = ("is", "contains", "matches")
ADDRESS_PARTS = ("all", "localpart", "domain")
COMPARATORS = ("i;ascii-casemap", "i;octet")
MAX_DEPTH = 20
# Blocks inside blocks. Past this, the parser and the checks would recurse too far.
MAX_BLOCKS = 20
MAX_NODES = 2000
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUMBER = re.compile(r"[0-9]+[KkMmGg]?")
UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}


class SieveError(Exception):
    """The script cannot be read or is not allowed. The text is safe to show to the person."""


@dataclass(frozen=True)
class Tag:
    name: str


@dataclass
class Node:
    """A command or a test. `block` holds the commands of a `{ }` block, `tests` the tests of a
    test."""

    name: str
    args: list = field(default_factory=list)
    tests: list = field(default_factory=list)
    block: list | None = None
    branches: list = field(default_factory=list)
    otherwise: list | None = None


def parse(text: str) -> list[Node]:
    """Read a script. Raises SieveError on bad syntax, and on anything this server does not run."""
    reader = _Reader(text)
    nodes = reader.commands(top=True)
    check(nodes)
    return nodes


class _Reader:
    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0
        self.depth = 0
        self.blocks = 0
        self.count = 0

    def _error(self, why: str) -> SieveError:
        line = self.s.count("\n", 0, self.i) + 1
        return SieveError(f"line {line}: {why}")

    def _peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def _skip(self) -> None:
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch in " \t\r\n":
                self.i += 1
            elif ch == "#":
                end = self.s.find("\n", self.i)
                self.i = len(self.s) if end == -1 else end + 1
            elif self.s.startswith("/*", self.i):
                end = self.s.find("*/", self.i + 2)
                if end == -1:
                    raise self._error("a comment is not closed")
                self.i = end + 2
            else:
                return

    def commands(self, top: bool) -> list[Node]:
        out: list[Node] = []
        while True:
            self._skip()
            if self.i >= len(self.s):
                if not top:
                    raise self._error("a block is not closed")
                return out
            if self._peek() == "}":
                if top:
                    raise self._error("a } has no { before it")
                self.i += 1
                return out
            out.append(self.command())

    def command(self) -> Node:
        self._count()
        name = self._ident().lower()
        if name == "if":
            return self._if()
        if name in ("elsif", "else"):
            raise self._error(f"{name} has no if before it")
        if name not in ("require",) + ACTIONS + FLAG_ACTIONS:
            raise self._error(f"the command {name} is not known")
        args = self._arguments()
        if self._peek() == "{":
            raise self._error(f"{name} takes no block")
        self._end_of_command()
        return Node(name=name, args=args)

    def _if(self) -> Node:
        node = Node(name="if")
        tests = self._test()
        node.branches.append((tests, self._block()))
        while True:
            self._skip()
            if self.s.startswith("elsif", self.i) and not self._continues("elsif"):
                self.i += len("elsif")
                node.branches.append((self._test(), self._block()))
            elif self.s.startswith("else", self.i) and not self._continues("else"):
                self.i += len("else")
                node.otherwise = self._block()
                return node
            else:
                return node

    def _continues(self, word: str) -> bool:
        after = self.i + len(word)
        return after < len(self.s) and (self.s[after].isalnum() or self.s[after] == "_")

    def _block(self) -> list[Node]:
        self._skip()
        if self._peek() != "{":
            raise self._error("an if needs a { block")
        self.i += 1
        self.blocks += 1
        try:
            if self.blocks > MAX_BLOCKS:
                raise self._error("the blocks nest too deep")
            return self.commands(top=False)
        finally:
            self.blocks -= 1

    def _test(self) -> Node:
        self._skip()
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise self._error("the tests nest too deep")
        self._count()
        name = self._ident().lower()
        if name not in TESTS:
            raise self._error(f"the test {name} is not known")
        node = self._test_body(name)
        self.depth -= 1
        return node

    def _test_body(self, name: str) -> Node:
        if name in ("true", "false"):
            return Node(name=name)
        if name == "not":
            return Node(name=name, tests=[self._test()])
        if name in ("allof", "anyof"):
            self._skip()
            if self._peek() != "(":
                raise self._error(f"{name} needs a list of tests in brackets")
            self.i += 1
            tests = [self._test()]
            self._skip()
            while self._peek() == ",":
                self.i += 1
                tests.append(self._test())
                self._skip()
            if self._peek() != ")":
                raise self._error(f"{name} list is not closed")
            self.i += 1
            return Node(name=name, tests=tests)
        return Node(name=name, args=self._arguments())

    def _arguments(self) -> list:
        """Tags, strings, string lists and numbers, up to the ; or the { or a test's end."""
        args: list = []
        while True:
            self._skip()
            ch = self._peek()
            if ch == ":":
                self.i += 1
                args.append(Tag(self._ident().lower()))
            elif ch == '"' or self.s.startswith("text:", self.i):
                args.append(self._string())
            elif ch == "[":
                args.append(self._string_list())
            elif ch.isdigit():
                args.append(self._number())
            else:
                return args

    def _ident(self) -> str:
        match = IDENT.match(self.s, self.i)
        if match is None:
            raise self._error("a name was expected")
        self.i = match.end()
        return match.group(0)

    def _number(self) -> int:
        match = NUMBER.match(self.s, self.i)
        if match is None:
            raise self._error("a number was expected")
        self.i = match.end()
        digits = match.group(0)
        unit = digits[-1].lower() if digits[-1].isalpha() else ""
        value = int(digits.rstrip("KkMmGg"))
        return value * UNITS[unit]

    def _string(self) -> str:
        if self.s.startswith("text:", self.i):
            return self._multiline()
        self.i += 1
        out: list[str] = []
        while True:
            if self.i >= len(self.s):
                raise self._error("a string is not closed")
            ch = self.s[self.i]
            self.i += 1
            if ch == '"':
                return "".join(out)
            if ch == "\\" and self.i < len(self.s):
                ch = self.s[self.i]
                self.i += 1
            out.append(ch)

    def _multiline(self) -> str:
        self.i += len("text:")
        end = self.s.find("\n", self.i)
        if end == -1:
            raise self._error("a multi-line text starts with a line break")
        self.i = end + 1
        lines: list[str] = []
        while True:
            end = self.s.find("\n", self.i)
            raw = self.s[self.i :] if end == -1 else self.s[self.i : end]
            self.i = len(self.s) if end == -1 else end + 1
            line = raw[:-1] if raw.endswith("\r") else raw
            if line == ".":
                return "\n".join(lines)
            if line.startswith(".."):
                line = line[1:]
            lines.append(line)
            if end == -1:
                raise self._error("a multi-line text is not closed")

    def _string_list(self) -> list[str]:
        self.i += 1
        out: list[str] = []
        while True:
            self._skip()
            if self._peek() != '"' and not self.s.startswith("text:", self.i):
                raise self._error("a list of strings has a value that is not a string")
            out.append(self._string())
            self._skip()
            if self._peek() == ",":
                self.i += 1
                continue
            if self._peek() == "]":
                self.i += 1
                return out
            raise self._error("a list of strings is not closed")

    def _end_of_command(self) -> None:
        self._skip()
        if self._peek() != ";":
            raise self._error("a command must end with a semicolon")
        self.i += 1

    def _count(self) -> None:
        self.count += 1
        if self.count > MAX_NODES:
            raise self._error("the script has too many commands")


def _strings(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def check(nodes: list[Node]) -> set[str]:
    """Check the whole tree: require first, known extensions, and the arguments of each command."""
    required: set[str] = set()
    seen_other = False
    for node in nodes:
        if node.name == "require":
            if seen_other:
                raise SieveError("require must come before the other commands")
            for name in _strings(node.args[0] if node.args else []):
                if name not in SUPPORTED_EXTENSIONS:
                    raise SieveError(f"the extension {name} is not supported here")
                required.add(name)
            continue
        seen_other = True
    _check_block(nodes, required, top=True)
    return required


def _check_block(nodes: list[Node], required: set[str], top: bool) -> None:
    for node in nodes:
        if node.name == "if":
            for test, block in node.branches:
                _check_test(test, required)
                _check_block(block, required, top=False)
            if node.otherwise is not None:
                _check_block(node.otherwise, required, top=False)
        elif node.name == "require":
            if not top:
                raise SieveError("require must be at the top of the script")
        else:
            _check_command(node, required)


def _check_command(node: Node, required: set[str]) -> None:
    name = node.name
    if name == "fileinto":
        _need(required, "fileinto", name)
        _options(node.args, name, allowed=("copy",))
        _copy_needs(node.args, required)
        _mailbox_arg(node.args, name)
    elif name == "redirect":
        _options(node.args, name, allowed=("copy",))
        _copy_needs(node.args, required)
        _mailbox_arg(node.args, name)
    elif name in ("reject", "ereject"):
        _need(required, name, name)
        if len(node.args) != 1 or not isinstance(node.args[0], str):
            raise SieveError(f"{name} needs one text")
    elif name in ("keep", "discard", "stop"):
        if node.args:
            raise SieveError(f"{name} takes no arguments")
    else:
        # The flag actions are the only commands left.
        _need(required, "imap4flags", name)
        if len(node.args) != 1 or not isinstance(node.args[0], (str, list)):
            raise SieveError(f"{name} needs a list of flags")


def _check_test(node: Node, required: set[str]) -> None:
    if node.name in ("not", "allof", "anyof"):
        for sub in node.tests:
            _check_test(sub, required)
        return
    if node.name in ("true", "false"):
        return
    if node.name == "size":
        _options(node.args, "size", allowed=("over", "under"))
        numbers = [arg for arg in node.args if isinstance(arg, int)]
        tags = _tags(node.args)
        if len(numbers) != 1 or len(tags) != 1:
            raise SieveError("size needs :over or :under with one number")
        return
    if node.name == "exists":
        if len(node.args) != 1:
            raise SieveError("exists needs one list of header names")
        return
    if node.name == "envelope":
        _need(required, "envelope", "envelope")
    _match_options(node)


def _match_options(node: Node) -> None:
    # RFC 5228 allows a number only in the size test, so a bare number is refused at upload.
    if any(isinstance(arg, int) for arg in node.args):
        raise SieveError("a number is not allowed in a header, address or envelope test")
    tags = _tags(node.args)
    for tag in tags:
        if tag not in MATCH_TAGS + ADDRESS_PARTS + ("comparator",):
            raise SieveError(f"the tag :{tag} is not supported")
    if sum(tag in MATCH_TAGS for tag in tags) > 1:
        raise SieveError("only one match type may be given")
    if sum(tag in ADDRESS_PARTS for tag in tags) > 1:
        raise SieveError("only one address part may be given")
    for index, arg in enumerate(node.args):
        if isinstance(arg, Tag) and arg.name == "comparator":
            value = node.args[index + 1] if index + 1 < len(node.args) else None
            if value not in COMPARATORS:
                raise SieveError("the comparator is not supported")
    strings = [arg for arg in node.args if isinstance(arg, (str, list))]
    if len(strings) < 2:
        raise SieveError(f"{node.name} needs header or envelope names and keys")


def _tags(args: list) -> list[str]:
    return [arg.name for arg in args if isinstance(arg, Tag)]


def _options(args: list, name: str, allowed: tuple[str, ...]) -> None:
    for tag in _tags(args):
        if tag not in allowed:
            raise SieveError(f"{name} does not take :{tag}")


def _copy_needs(args: list, required: set[str]) -> None:
    if "copy" in _tags(args) and "copy" not in required:
        raise SieveError(':copy needs require "copy" first')


def _mailbox_arg(args: list, name: str) -> None:
    values = [arg for arg in args if isinstance(arg, str)]
    if len(values) != 1:
        raise SieveError(f"{name} needs one address or folder")


def _need(required: set[str], extension: str, name: str) -> None:
    if extension not in required:
        raise SieveError(f'{name} needs require "{extension}" first')
