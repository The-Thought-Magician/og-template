"""ARC (RFC 8617): a signed record of how each mail server on the way treated the message.

Each hop adds three fields with the same instance number i: ARC-Authentication-Results (what it
found), ARC-Message-Signature (a DKIM-style signature of the message) and ARC-Seal (a signature
over the chain so far). This module seals mail we forward, and checks a chain on mail we receive.

The order of the fields under a seal follows instance order: for each instance, its results
and its message signature, then the earlier seals, and the seal being made last with b= empty.
That order is the part of RFC 8617 that was not checked against the RFC text here (see the
docs, "Not confirmed"). A chain sealed here checks here, but interop is not proven.
"""

import base64
import hashlib
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from app.mailserver import dkim, message
from app.mailserver.resolver import DnsError, Lookup

MAX_INSTANCES = 50
NAMES = ("arc-authentication-results", "arc-message-signature", "arc-seal")
KINDS = {"arc-authentication-results": "aar", "arc-message-signature": "ams", "arc-seal": "as"}


@dataclass(frozen=True)
class Outcome:
    """status is none, pass, fail or temperror."""

    status: str
    reason: str


def _instance(field: message.Field) -> int:
    value = field.raw.partition(b":")[2].decode("utf-8", "replace")
    tags = dkim.parse_tags(value)
    number = tags.get("i", "")
    if not number.isdigit() or int(number) < 1:
        raise ValueError("an ARC field has no valid instance number")
    return int(number)


def collect(fields: list[message.Field]) -> dict[int, dict[str, message.Field]]:
    """Group the ARC fields by instance. The instances must run 1, 2, 3 ... with no gaps."""
    sets: dict[int, dict[str, message.Field]] = {}
    for field in fields:
        if field.name not in NAMES:
            continue
        number = _instance(field)
        slot = sets.setdefault(number, {})
        kind = KINDS[field.name]
        if kind in slot:
            raise ValueError(f"instance {number} has two {field.name} fields")
        slot[kind] = field
    if sorted(sets) != list(range(1, len(sets) + 1)):
        raise ValueError("the ARC instances have gaps")
    if len(sets) > MAX_INSTANCES:
        raise ValueError("there are more than 50 ARC instances")
    for number, slot in sets.items():
        if set(slot) != {"aar", "ams", "as"}:
            raise ValueError(f"instance {number} is missing a field")
    return sets


def _seal_input(sets: dict[int, dict[str, message.Field]], upto: int) -> bytes:
    """The bytes the seal of instance `upto` covers. Its own seal comes last, with b= emptied."""
    parts: list[bytes] = []
    for number in range(1, upto + 1):
        parts.append(message.relaxed_field(sets[number]["aar"]))
        parts.append(message.relaxed_field(sets[number]["ams"]))
        if number < upto:
            parts.append(message.relaxed_field(sets[number]["as"]))
    parts.append(dkim.signature_input(sets[upto]["as"]))
    return b"".join(parts)


async def _seal_ok(
    sets: dict[int, dict[str, message.Field]], number: int, lookup: Lookup
) -> Outcome:
    seal = sets[number]["as"]
    tags = dkim.parse_tags(seal.raw.partition(b":")[2].decode("utf-8", "replace"))
    algorithm = tags.get("a", "")
    if tags.get("i") != str(number) or algorithm not in dkim.ALGORITHMS:
        return Outcome("fail", f"the seal of instance {number} is not valid")
    try:
        record = await dkim.key_record(lookup, tags.get("s", ""), tags.get("d", "").lower())
    except DnsError:
        return Outcome("temperror", f"the key of instance {number} could not be read")
    if record is None or not record.get("p"):
        return Outcome("fail", f"the key of instance {number} is missing")
    try:
        key = dkim.public_key(record, algorithm)
        signature = base64.b64decode("".join(tags.get("b", "").split()), validate=True)
    except ValueError:
        return Outcome("fail", f"the seal of instance {number} has a bad key or value")
    if not dkim.verify_bytes(key, signature, _seal_input(sets, number)):
        return Outcome("fail", f"the seal of instance {number} does not match")
    return Outcome("pass", "")


async def verify(raw: bytes, lookup: Lookup, now: int) -> Outcome:
    """Check the chain: every seal, the results of the first instance, and the newest message
    signature."""
    fields = message.fields(raw)
    if not any(field.name in NAMES for field in fields):
        return Outcome("none", "no ARC fields")
    try:
        sets = collect(fields)
    except ValueError as error:
        return Outcome("fail", str(error))
    count = len(sets)
    for number in range(1, count + 1):
        cv = dkim.parse_tags(
            sets[number]["as"].raw.partition(b":")[2].decode("utf-8", "replace")
        ).get("cv")
        if (number == 1 and cv != "none") or (number > 1 and cv != "pass"):
            return Outcome("fail", f"instance {number} says the chain had already failed")
    for number in range(1, count + 1):
        outcome = await _seal_ok(sets, number, lookup)
        if outcome.status != "pass":
            return outcome
    newest = await dkim.check_field(raw, sets[count]["ams"], lookup, now, needs_version=False)
    if newest.status == "temperror":
        return Outcome("temperror", newest.reason)
    if newest.status != "pass":
        return Outcome("fail", f"the newest message signature: {newest.reason}")
    return Outcome("pass", "")


def _fold(value: str) -> str:
    return "\r\n\t".join(value[i : i + dkim.FOLD] for i in range(0, len(value), dkim.FOLD))


def seal(
    raw: bytes,
    domain: str,
    selector: str,
    key: object,
    authentication_results: str,
    cv: str,
    now: int,
) -> bytes:
    """Add our own ARC set on top of the message, with the chain result cv (none, pass or fail).

    `authentication_results` is the text after `i=N;`, such as `mx.example; spf=pass ...`.
    Raises ValueError when the chain has too many instances or cannot be read.
    """
    if cv not in ("none", "pass", "fail"):
        raise ValueError("cv must be none, pass or fail")
    fields = message.fields(raw)
    sets = collect(fields)
    number = len(sets) + 1
    if number > MAX_INSTANCES:
        raise ValueError("the chain is full")
    _, body = message.split(raw)
    names = [name for name in dkim.SIGNED_HEADERS if any(f.name == name for f in fields)]
    if "from" not in names:
        raise ValueError("a message without From cannot be sealed")
    body_hash = base64.b64encode(hashlib.sha256(message.relaxed_body(body)).digest()).decode(
        "ascii"
    )
    ams_template = (
        f"i={number}; a=rsa-sha256; c=relaxed/relaxed; d={domain}; s={selector}; t={now}; "
        f"h={':'.join(names)}; bh={body_hash}; b="
    )
    ams_unsigned = message.Field(
        "arc-message-signature", b"ARC-Message-Signature: " + ams_template.encode("ascii")
    )
    ams_input = dkim.header_input(raw, names, "relaxed") + message.relaxed_field(
        ams_unsigned
    ).rstrip(b"\r\n")
    ams_signature = key.sign(ams_input, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[attr-defined]
    ams_sig = _fold(base64.b64encode(ams_signature).decode("ascii"))
    ams_line = f"ARC-Message-Signature: {ams_template}{ams_sig}\r\n"
    aar_line = f"ARC-Authentication-Results: i={number}; {authentication_results}\r\n"
    seal_template = f"i={number}; a=rsa-sha256; cv={cv}; d={domain}; s={selector}; t={now}; b="
    seal_unsigned = message.Field("arc-seal", b"ARC-Seal: " + seal_template.encode("ascii"))

    current = dict(sets)
    current[number] = {
        "aar": message.Field("arc-authentication-results", aar_line.encode("utf-8")),
        "ams": message.Field("arc-message-signature", ams_line.encode("ascii")),
        "as": seal_unsigned,
    }
    seal_signature = key.sign(_seal_input(current, number), padding.PKCS1v15(), hashes.SHA256())  # type: ignore[attr-defined]
    seal_line = (
        f"ARC-Seal: {seal_template}{_fold(base64.b64encode(seal_signature).decode('ascii'))}\r\n"
    )
    return message.prepend(raw, (seal_line + ams_line + aar_line).encode("utf-8"))
