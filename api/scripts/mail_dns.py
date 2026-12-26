"""Print the DNS records a mail domain needs and whether each exists. It never changes DNS.

`uv run python -m scripts.mail_dns <Resend domain id>`
"""

import argparse
import asyncio
import re
import sys

import httpx
from pydantic import SecretStr

from app.platforms import PlatformSettings, call

DOH = "https://cloudflare-dns.com/dns-query"
TYPES = {"CNAME": 5, "MX": 15, "TXT": 16}


class Settings(PlatformSettings):
    resend_api_key: SecretStr


def _full(name: str, domain: str) -> str:
    """Resend gives some names whole and some relative to the root domain.

    For updates.example.com, `send.updates` is send.updates.example.com.
    """
    name = name.rstrip(".")
    if name in ("", "@", domain):
        return domain
    if name.endswith(f".{domain}"):
        return name
    labels, parts = name.split("."), domain.split(".")
    for shared in range(min(len(labels), len(parts) - 1), 0, -1):
        if labels[-shared:] == parts[:shared]:
            return ".".join(labels + parts[shared:])
    return f"{name}.{domain}"


def _plain(kind: str, value: str) -> str:
    """One form for both sides. TXT comes quoted and can be split into several strings."""
    if kind != "TXT":
        return value.rstrip(".").lower()
    if not value.startswith('"'):
        return value
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"', value)
    return re.sub(r"\\(.)", r"\1", "".join(parts))


async def _state(
    http: httpx.AsyncClient, name: str, kind: str, value: str, priority: int | None
) -> str:
    request = http.build_request(
        "GET",
        DOH,
        params={"name": name, "type": kind},
        headers={"Accept": "application/dns-json"},
    )
    found = (await call("DNS over HTTPS", http, request)).json()
    # 3 means the name does not exist, which is a plain answer.
    if found["Status"] not in (0, 3):
        return "could not check"
    data = [a["data"] for a in found.get("Answer", []) if a["type"] == TYPES[kind]]
    if not data:
        return "missing"
    # Any DMARC record there is the owner's own choice, so it counts as present.
    if name.startswith("_dmarc.") and any(_plain(kind, i).startswith("v=DMARC1") for i in data):
        return "ok"
    if kind != "MX":
        matches = _plain(kind, value) in (_plain(kind, item) for item in data)
        return "ok" if matches else "different"
    hosts = [(int(rank), _plain(kind, host)) for rank, host in (item.split() for item in data)]
    if (priority, _plain(kind, value)) not in hosts:
        return "different"
    return "another MX comes first" if min(rank for rank, _ in hosts) != priority else "ok"


async def report(http: httpx.AsyncClient, domain_id: str) -> tuple[int, str]:
    """The exit code and the text. The code is 1 unless every record Resend asks for exists."""
    key = Settings.read().resend_api_key.get_secret_value()
    request = http.build_request(
        "GET",
        f"https://api.resend.com/domains/{domain_id}",
        headers={"Authorization": f"Bearer {key}"},
    )
    domain = (await call("Resend", http, request)).json()
    name = domain["name"]
    lines = [f"DNS records for {name}, as Resend gives them:"]
    states = []
    for record in domain["records"]:
        kind, value = record["type"], record["value"]
        full = _full(record["name"], name)
        priority = record.get("priority")
        state = await _state(http, full, kind, value, priority)
        states.append(state)
        rank = "" if priority is None else f"  priority {priority}"
        lines.append(f"{kind:<5} {full}  {_plain(kind, value)}{rank}  [{state}]")
    if domain["capabilities"].get("receiving") != "enabled":
        states.append("off")
        lines.append("Receiving is off. Turn it on in Resend to get its MX record.")
    dmarc = f"_dmarc.{name}"
    state = await _state(http, dmarc, "TXT", "v=DMARC1; p=none;", None)
    lines += [
        "Our suggestion, not asked for by Resend. A DMARC record you already have is fine:",
        f"TXT   {dmarc}  v=DMARC1; p=none;  [{state}]",
    ]
    return int(any(state != "ok" for state in states)), "\n".join(lines)


async def _run(domain_id: str) -> int:
    async with httpx.AsyncClient(timeout=10) as http:
        code, text = await report(http, domain_id)
    print(text)
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mail_dns")
    parser.add_argument("domain_id", help="the domain's id in Resend")
    return asyncio.run(_run(parser.parse_args(argv).domain_id))


if __name__ == "__main__":
    sys.exit(main())
