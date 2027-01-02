"""SPF (RFC 7208): decide whether the server that connected may send as the sender's domain.

The limits of the RFC are kept: at most 10 DNS-using terms and 2 empty DNS answers. A second SPF
record, an unknown mechanism or a broken macro is a permanent error. A DNS failure is a
temporary one. The PTR mechanism is evaluated, because it is still used in practice, but it
counts against the limit and the policy should not rely on it.
"""

import ipaddress
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.mailserver.resolver import DnsError, Lookup

MAX_LOOKUPS = 10
MAX_VOID = 2
MAX_MX = 10
MAX_PTR = 10
MECHANISMS = ("all", "include", "a", "mx", "ptr", "ip4", "ip6", "exists")
QUALIFIERS = {"+": "pass", "-": "fail", "~": "softfail", "?": "neutral", "": "pass"}
TERM = re.compile(r"([+\-~?]?)([a-zA-Z][a-zA-Z0-9\-_.]*)(?:([:=])(.*))?")
DELIMITERS = r"[.\-+,/=_]*"
VALID_MACRO = re.compile(rf"%[%_-]|%\{{[slodiphvrtc]\d*r?{DELIMITERS}\}}", re.IGNORECASE)
EXPANSION = re.compile(
    rf"%(?:(%)|(_)|(-)|\{{([slodiphvrtc])(\d*)(r?)({DELIMITERS})\}})", re.IGNORECASE
)
CIDR = re.compile(r"(?:/(\d{1,3}))?(?://(\d{1,3}))?")


@dataclass(frozen=True)
class Result:
    status: str
    reason: str


class _Stop(Exception):
    """Ends the evaluation with this result."""

    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass
class _Context:
    lookup: Lookup
    ip: str
    values: dict[str, str] = field(default_factory=dict)
    lookups: int = 0
    voids: int = 0

    def count(self) -> None:
        """Count one DNS-using term. The limit is checked here, before any query is sent."""
        self.lookups += 1
        if self.lookups > MAX_LOOKUPS:
            raise _Stop("permerror", "more than 10 DNS lookups")

    async def dns[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """Count a term, then run its lookup. An empty answer counts as void."""
        self.count()
        try:
            found = await call()
        except DnsError as error:
            raise _Stop("temperror", str(error)) from error
        if not found:
            self.voids += 1
            if self.voids > MAX_VOID:
                raise _Stop("permerror", "more than 2 empty DNS answers")
        return found


def expand(text: str, values: dict[str, str]) -> str:
    """Expand the macros of RFC 7208 section 7. A broken macro is a permanent error."""
    if "%" in VALID_MACRO.sub("", text):
        raise _Stop("permerror", "a macro is not valid")

    def replace(found: re.Match[str]) -> str:
        if found.group(1):
            return "%"
        if found.group(2):
            return " "
        if found.group(3):
            return "%20"
        letter, digits, reverse, delims = (
            found.group(4),
            found.group(5),
            found.group(6),
            found.group(7),
        )
        value = values.get(letter.lower(), "")
        parts = re.split("[" + re.escape(delims or ".") + "]", value)
        if reverse:
            parts.reverse()
        if digits and int(digits) > 0:
            parts = parts[-int(digits) :]
        return ".".join(parts)

    return EXPANSION.sub(replace, text)


def _split_spec(arg: str) -> tuple[str, str]:
    """Split `domain-spec/ip4-cidr//ip6-cidr` into the domain part and the prefix part."""
    match = re.search(r"(/.*)$", arg)
    if not match or "%" in arg[match.start() :]:
        return arg, ""
    return arg[: match.start()], match.group(1)


def _prefixes(cidr: str) -> tuple[int, int]:
    match = CIDR.fullmatch(cidr)
    if not match:
        raise _Stop("permerror", "the prefix length is not valid")
    v4 = int(match.group(1)) if match.group(1) else 32
    v6 = int(match.group(2)) if match.group(2) else 128
    if v4 > 32 or v6 > 128:
        raise _Stop("permerror", "the prefix length is too long")
    return v4, v6


def _in_network(ip: str, text: str) -> bool:
    """True when the IP is in the network text, such as 192.0.2.0/24. Other IP versions never
    match."""
    try:
        network = ipaddress.ip_network(text, strict=False)
    except ValueError as error:
        raise _Stop("permerror", "a network is not valid") from error
    address = ipaddress.ip_address(ip)
    return address.version == network.version and address in network


def _matches(
    ip: str, address: ipaddress.IPv4Address | ipaddress.IPv6Address, v4: int, v6: int
) -> bool:
    mine = ipaddress.ip_address(ip)
    if address.version != mine.version:
        return False
    prefix = v4 if mine.version == 4 else v6
    return mine in ipaddress.ip_network(f"{address}/{prefix}", strict=False)


def _parse(record: str) -> tuple[list[tuple[str, str, str | None]], dict[str, str]]:
    terms: list[tuple[str, str, str | None]] = []
    modifiers: dict[str, str] = {}
    for raw in record.split()[1:]:
        match = TERM.fullmatch(raw)
        if not match:
            raise _Stop("permerror", "a term is not valid")
        qualifier, name, sep, arg = match.groups()
        name = name.lower()
        if sep == "=" and name not in MECHANISMS:
            if name in ("redirect", "exp") and name in modifiers:
                raise _Stop("permerror", f"the modifier {name} is repeated")
            modifiers[name] = arg or ""
            continue
        if name not in MECHANISMS:
            raise _Stop("permerror", "the mechanism is not known")
        terms.append((qualifier, name, arg))
    return terms, modifiers


async def _record(ctx: _Context, domain: str) -> str | None:
    try:
        texts = await ctx.lookup.txt(domain)
    except DnsError as error:
        raise _Stop("temperror", str(error)) from error
    spf = [text for text in texts if text.lower() == "v=spf1" or text.lower().startswith("v=spf1 ")]
    if not spf:
        return None
    if len(spf) > 1:
        raise _Stop("permerror", "more than one SPF record")
    return spf[0]


async def _term(ctx: _Context, domain: str, name: str, arg: str | None) -> bool:
    """True when the term matches the connecting server."""
    if name == "all":
        return True
    if name in ("ip4", "ip6"):
        if not arg:
            raise _Stop("permerror", "the address is missing")
        return _in_network(ctx.ip, arg)
    spec, cidr = _split_spec(arg or "")
    target = expand(spec, ctx.values).lower() if spec else domain
    if name == "include":
        ctx.count()
        inner = await _check(ctx, target)
        if inner.status in ("temperror", "permerror"):
            raise _Stop(inner.status, inner.reason)
        return inner.status == "pass"
    if name == "exists":
        found = await ctx.dns(lambda: _ipv4(ctx, target))
        return bool(found)
    if name in ("a", "mx"):
        v4, v6 = _prefixes(cidr)
        if name == "a":
            found = await ctx.dns(lambda: ctx.lookup.addresses(target))
        else:
            exchanges = await ctx.dns(lambda: ctx.lookup.mx(target))
            if len(exchanges) > MAX_MX:
                raise _Stop("permerror", "more than 10 MX names")
            found = []
            for _, exchange in exchanges:
                found.extend(
                    await ctx.dns(lambda exchange=exchange: ctx.lookup.addresses(exchange))
                )
        return any(_matches(ctx.ip, address, v4, v6) for address in found)
    else:
        # ptr is the only mechanism left.
        names = await ctx.dns(lambda: ctx.lookup.ptr(ctx.ip))
        for candidate in names[:MAX_PTR]:
            name_text = candidate.lower().rstrip(".")
            if name_text != target and not name_text.endswith("." + target):
                continue
            found = await ctx.dns(lambda candidate=candidate: ctx.lookup.addresses(candidate))
            if ipaddress.ip_address(ctx.ip) in found:
                return True
        return False


async def _ipv4(ctx: _Context, target: str) -> list:
    return [address for address in await ctx.lookup.addresses(target) if address.version == 4]


async def _check(ctx: _Context, domain: str) -> Result:
    """Evaluate one domain's SPF record. Include and redirect come back here for their domain.
    Every include and redirect is counted as a lookup, so the chain is bounded without a depth."""
    record = await _record(ctx, domain)
    if record is None:
        return Result("none", "no SPF record")
    terms, modifiers = _parse(record)
    previous = ctx.values.get("d")
    ctx.values["d"] = domain
    try:
        for qualifier, name, arg in terms:
            if await _term(ctx, domain, name, arg):
                return Result(QUALIFIERS[qualifier], f"matched {name}")
        if "redirect" in modifiers:
            ctx.count()
            target = expand(modifiers["redirect"], ctx.values).lower()
            inner = await _check(ctx, target)
            if inner.status == "none":
                return Result("permerror", "the redirect target has no SPF record")
            return inner
        return Result("neutral", "no term matched")
    finally:
        ctx.values["d"] = previous or domain


async def check(lookup: Lookup, ip: str, helo: str, sender: str) -> Result:
    """The SPF result for the connecting IP, the HELO name and the envelope sender.

    A null sender (bounces) is checked against the HELO name, as RFC 7208 section 2.4 says.
    """
    local, _, sender_domain = sender.rpartition("@")
    domain = (sender_domain or helo).lower().rstrip(".")
    if not domain:
        return Result("none", "no domain to check")
    address = ipaddress.ip_address(ip)
    if address.version == 6:
        nibbles = ".".join(address.exploded.replace(":", ""))
        reverse = ".".join(reversed(nibbles.split(".")))
    else:
        nibbles = str(address)
        reverse = ".".join(reversed(nibbles.split(".")))
    sender_text = sender or f"postmaster@{helo}"
    ctx = _Context(
        lookup=lookup,
        ip=ip,
        values={
            "s": sender_text,
            "l": local or "postmaster",
            "o": (sender_domain or helo).lower(),
            "d": domain,
            "i": nibbles,
            "ir": reverse,
            "h": helo,
            "v": "ip6" if address.version == 6 else "in-addr",
            "p": "unknown",
            "r": "unknown",
            "t": "0",
            "c": str(address),
        },
    )
    try:
        return await _check(ctx, domain)
    except _Stop as stop:
        return Result(stop.status, stop.reason)
