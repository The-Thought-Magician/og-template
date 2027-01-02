"""DKIM (RFC 6376): sign outgoing mail with RSA-SHA256 and check RSA or Ed25519 signatures.

Signing uses relaxed/relaxed canonicalisation and signs the From field. A signature with a body
length (l=) is refused, because it lets anyone add text after the signed part.
"""

import base64
import hashlib
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key

from app.mailserver import message
from app.mailserver.resolver import DnsError, Lookup

SIGNED_HEADERS = (
    "from",
    "to",
    "cc",
    "subject",
    "date",
    "message-id",
    "mime-version",
    "content-type",
    "content-transfer-encoding",
    "reply-to",
    "in-reply-to",
    "references",
)
MAX_SIGNATURES = 10
MIN_RSA_BITS = 1024
# Base64 lines in a header are kept under the 76 columns that RFC 5322 suggests.
FOLD = 70
ALGORITHMS = ("rsa-sha256", "ed25519-sha256")


@dataclass(frozen=True)
class Outcome:
    """The result of one DKIM signature. Status is pass, fail, none, permerror or temperror."""

    domain: str | None
    selector: str | None
    status: str
    reason: str


def parse_tags(text: str) -> dict[str, str]:
    """Read `tag=value;` pairs. A repeated tag is an error, so a signature cannot hide one."""
    tags: dict[str, str] = {}
    for part in text.split(";"):
        key, sep, value = part.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        if key in tags:
            raise ValueError(f"the tag {key} is repeated")
        tags[key] = value.strip()
    return tags


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _fold(value: str) -> str:
    return "\r\n\t".join(value[i : i + FOLD] for i in range(0, len(value), FOLD))


def header_input(raw: bytes, names: list[str], canon: str) -> bytes:
    """The header fields named in h=, taken from the bottom up, each name once per occurrence.
    A name with no field adds an empty field, as RFC 6376 section 5.4.2 says."""
    present = message.fields(raw)
    used: set[int] = set()
    out: list[bytes] = []
    for name in names:
        index = next(
            (
                i
                for i in range(len(present) - 1, -1, -1)
                if present[i].name == name and i not in used
            ),
            None,
        )
        if index is None:
            out.append(b"" if canon == "simple" else name.encode("ascii") + b":\r\n")
            continue
        used.add(index)
        field = present[index]
        out.append(
            message.relaxed_field(field) if canon == "relaxed" else message.simple_field(field)
        )
    return b"".join(out)


def _body(body: bytes, canon: str) -> bytes:
    return message.relaxed_body(body) if canon == "relaxed" else message.simple_body(body)


def sign(raw: bytes, domain: str, selector: str, key: rsa.RSAPrivateKey, now: int) -> bytes:
    """Return the message with a DKIM-Signature field at the top."""
    _, body = message.split(raw)
    body_hash = _b64(hashlib.sha256(_body(body, "relaxed")).digest())
    present = {field.name for field in message.fields(raw)}
    names = [name for name in SIGNED_HEADERS if name in present]
    if "from" not in names:
        raise ValueError("a message without From cannot be signed")
    template = (
        f"v=1; a=rsa-sha256; c=relaxed/relaxed; d={domain}; s={selector}; t={now}; "
        f"h={':'.join(names)}; bh={body_hash}; b="
    )
    unsigned = message.Field("dkim-signature", b"DKIM-Signature: " + template.encode("ascii"))
    data = header_input(raw, names, "relaxed") + message.relaxed_field(unsigned).rstrip(b"\r\n")
    signature = key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    field_line = f"DKIM-Signature: {template}{_fold(_b64(signature))}\r\n".encode("ascii")
    return message.prepend(raw, field_line)


def signature_input(field: message.Field) -> bytes:
    """The DKIM-Signature field with its b= value emptied, in relaxed form, with no CRLF."""
    stripped = re.sub(rb"(?<=[\s;])b=[^;]*", b"b=", field.raw.rstrip(b"\r\n"))
    return message.relaxed_field(message.Field(field.name, stripped)).rstrip(b"\r\n")


def public_key(record: dict[str, str], algorithm: str) -> object:
    key_type = record.get("k", "rsa")
    if (algorithm == "rsa-sha256") != (key_type == "rsa"):
        raise ValueError("the key type does not match the algorithm")
    der = base64.b64decode("".join(record["p"].split()), validate=True)
    if key_type == "ed25519":
        return ed25519.Ed25519PublicKey.from_public_bytes(der)
    key = load_der_public_key(der)
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_RSA_BITS:
        raise ValueError("the RSA key is missing or too small")
    return key


async def key_record(lookup: Lookup, selector: str, domain: str) -> dict[str, str] | None:
    """The key record, or None when it is missing, repeated, or has a tag twice (a permanent
    error)."""
    records = [
        text for text in await lookup.txt(f"{selector}._domainkey.{domain}") if "v=DKIM1" in text
    ]
    if len(records) != 1:
        return None
    try:
        return parse_tags(records[0])
    except ValueError:
        return None


def verify_bytes(key: object, signature: bytes, data: bytes) -> bool:
    """True when the signature over the data is good for this RSA or Ed25519 key."""
    try:
        if isinstance(key, ed25519.Ed25519PublicKey):
            key.verify(signature, data)
        else:
            key.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[attr-defined]
    except (InvalidSignature, TypeError, ValueError):
        return False
    return True


async def check_field(
    raw: bytes, field: message.Field, lookup: Lookup, now: int, needs_version: bool = True
) -> Outcome:
    """Check one signature field. ARC uses it too, for its message signature, without v=1."""

    def failed(
        status: str, reason: str, domain: str | None = None, selector: str | None = None
    ) -> Outcome:
        return Outcome(domain, selector, status, reason)

    try:
        tags = parse_tags(field.raw.partition(b":")[2].decode("utf-8", "replace"))
    except ValueError as error:
        return failed("permerror", str(error))
    domain, selector = tags.get("d", "").lower(), tags.get("s", "")
    if (needs_version and tags.get("v") != "1") or not domain or not selector:
        return failed("permerror", "the signature lacks v, d or s", domain, selector)
    if tags.get("a") not in ALGORITHMS:
        return failed("permerror", "the algorithm is not supported", domain, selector)
    if "l" in tags:
        return failed("permerror", "a body length limit is not accepted", domain, selector)
    canon = (tags.get("c", "simple/simple").split("/") + ["simple"])[:2]
    if canon[0] not in ("simple", "relaxed") or canon[1] not in ("simple", "relaxed"):
        return failed("permerror", "the canonicalisation is not known", domain, selector)
    names = [name.strip().lower() for name in tags.get("h", "").split(":") if name.strip()]
    if "from" not in names:
        return failed("permerror", "From is not signed", domain, selector)
    try:
        if "x" in tags and int(tags["x"]) < now:
            return failed("fail", "the signature has expired", domain, selector)
        body_hash = base64.b64decode("".join(tags.get("bh", "").split()), validate=True)
        signature = base64.b64decode("".join(tags.get("b", "").split()), validate=True)
    except ValueError:
        return failed(
            "permerror",
            "a signature value is not base64 or a time is not a number",
            domain,
            selector,
        )
    _, body = message.split(raw)
    if hashlib.sha256(_body(body, canon[1])).digest() != body_hash:
        return failed("fail", "the body hash does not match", domain, selector)
    try:
        record = await key_record(lookup, selector, domain)
    except DnsError:
        return failed("temperror", "the key record could not be read", domain, selector)
    if record is None:
        return failed("permerror", "the key record is missing or repeated", domain, selector)
    if not record.get("p"):
        return failed("fail", "the key is revoked", domain, selector)
    try:
        key = public_key(record, tags["a"])
    except (ValueError, KeyError, TypeError):
        return failed("permerror", "the key record is not usable", domain, selector)
    data = header_input(raw, names, canon[0]) + signature_input(field)
    if not verify_bytes(key, signature, data):
        return failed("fail", "the signature does not match", domain, selector)
    return failed("pass", "", domain, selector)


async def verify(raw: bytes, lookup: Lookup, now: int) -> list[Outcome]:
    """Check every DKIM-Signature field. A message with none gives one `none` outcome."""
    found = [field for field in message.fields(raw) if field.name == "dkim-signature"]
    if not found:
        return [Outcome(None, None, "none", "no DKIM signature")]
    if len(found) > MAX_SIGNATURES:
        return [Outcome(None, None, "permerror", "too many DKIM signatures")]
    return [await check_field(raw, field, lookup, now, needs_version=True) for field in found]
