"""Takes keys, tokens, addresses with queries, emails and phone numbers out of a text.

Every log line that leaves the app goes through `clean`. It works by shape and by name, so a
secret that looks like an ordinary word under an ordinary name is not found. Every pattern is
bounded or linear, so a long line cannot make it slow.
"""

import re

SECRET = "[secret]"
# A value under one of these names is removed whatever it looks like.
NAMES = (
    "password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|session|signature|"
    "credential|private[_-]?key|access[_-]?key|phone|mobile|msisdn|whatsapp"
)
PRIVATE_NAME = re.compile(NAMES, re.IGNORECASE)

_PEM = re.compile(r"-----BEGIN [^-\n]{1,40}-----.*?(?:-----END [^-\n]{1,40}-----|\Z)", re.DOTALL)
_ADDRESS = re.compile(r"\b([a-z][a-z0-9+.-]{1,30})://([^\s\"'<>/?#]*)([^\s\"'<>]*)", re.IGNORECASE)
_QUERY = re.compile(r"\?[^\s\"'<>=?]{0,200}=[^\s\"'<>]*")
_SCHEME = re.compile(r"\b(bearer|basic|geniekey|splunk)\s+[\w.~+/=-]{8,}", re.IGNORECASE)
_NAMED = re.compile(
    rf"((?:{NAMES})[\w.-]{{0,40}}[\"']?\s{{0,3}}[:=]\s{{0,3}})"
    r"(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&}\])\"']+)",
    re.IGNORECASE,
)
_SHAPES = re.compile(
    r"\bsk-[\w-]{16,}"
    r"|\b(?:sk|rk|pk|whsec|re)_\w{16,}"
    r"|\bgh[pousr]_\w{20,}"
    r"|\bxox[abposr]-[\w-]{10,}"
    r"|\bAKIA[0-9A-Z]{16}"
    r"|\bAIza[\w-]{30,}"
    r"|\bhv[sbr]\.[\w-]{10,}"
    r"|\beyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|\b\d{6,12}:[\w-]{30,}"
)
_EMAIL = re.compile(r"[^\s@<>\"'()\[\]{},;:/\\=?&]{1,64}(?:@|%40)[\w.-]{0,253}[A-Za-z]")
_LONG = re.compile(r"(?<![\w+-])[\w+-]{32,}")
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
_PHONE = re.compile(
    # With a country code, in groups of 3, 3 and 4, or a bare Indian mobile number. Other bare
    # digits are kept, since times and ids look the same.
    r"\+\d(?:[ ().-]{0,2}\d){6,14}"
    r"|(?<![\w.-])\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?![\w-])"
    r"|(?<![\w.-])[6-9]\d{9}(?![\w-])"
)


def _address(found: re.Match[str]) -> str:
    scheme, authority, rest = found.groups()
    host = authority.rpartition("@")[2]
    # A path can hold a key, as in a webhook or a bot address, so only the host is kept.
    return f"{scheme}://{host}{rest if rest in ('', '/') else '/[removed]'}"


def _long(found: re.Match[str]) -> str:
    word = found[0]
    random = any(c.isdigit() for c in word) and any(c.isalpha() for c in word)
    return SECRET if random and not _UUID.fullmatch(word) else word


def clean(text: str) -> str:
    text = _PEM.sub(SECRET, text)
    text = _ADDRESS.sub(_address, text)
    text = _QUERY.sub("?[removed]", text)
    text = _SCHEME.sub(rf"\1 {SECRET}", text)
    text = _NAMED.sub(rf"\1{SECRET}", text)
    text = _SHAPES.sub(SECRET, text)
    text = _EMAIL.sub("[email]", text)
    text = _LONG.sub(_long, text)
    return _PHONE.sub("[phone]", text)
