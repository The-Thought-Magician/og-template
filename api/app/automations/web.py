"""Web address steps: the data goes to a public https address, signed with the automation's key.

The name is resolved once and every address it gives is checked. The connection then goes to the
checked address, with the name as the host header and for the certificate, so a second lookup
cannot send the data somewhere else.
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import socket
import time
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet

from app.config import Settings

MAX_BYTES = 64 * 1024
TIMEOUT = 10.0
PORT = 443
HTTPS_ONLY = "Use an https address."
NO_LOGIN = "An address with a user or a password is not allowed."
PORT_443 = "Use port 443, or no port."
NO_NAME = "Use an address with a name in it."
TOO_LONG = "The data is larger than 64 KB, so it was not sent."
NOT_PUBLIC = "That address is not a public one, so nothing was sent."
NOT_FOUND = "That address could not be found."


def check_url(url: str) -> tuple[str, str]:
    """The host name and the path with its query, or ValueError with the sentence to show."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError(HTTPS_ONLY)
    if parts.username is not None or parts.password is not None:
        raise ValueError(NO_LOGIN)
    try:
        port = parts.port
    except ValueError:
        raise ValueError(PORT_443) from None
    if port not in (None, PORT):
        raise ValueError(PORT_443)
    if not parts.hostname:
        raise ValueError(NO_NAME)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return parts.hostname, path


def public(address: str) -> bool:
    """False for every address that is not on the public internet, metadata services included."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        # An IPv4 address written inside an IPv6 one is judged as the IPv4 address it holds.
        inside = ip.ipv4_mapped or ip.sixtofour
        if inside is not None:
            ip = inside
    return ip.is_global and not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
    )


async def resolve(host: str) -> str:
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, PORT, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError(NOT_FOUND) from None
    addresses = [str(info[4][0]) for info in found]
    if not all(public(address) for address in addresses):
        raise ValueError(NOT_PUBLIC)
    return addresses[0]


def _key(settings: Settings) -> Fernet:
    digest = hashlib.sha256(b"automation secret:" + settings.form_key.get_secret_value().encode())
    return Fernet(base64.urlsafe_b64encode(digest.digest()))


def seal(settings: Settings, secret: str) -> str:
    return _key(settings).encrypt(secret.encode()).decode()


def unseal(settings: Settings, sealed: str) -> str:
    return _key(settings).decrypt(sealed.encode()).decode()


def signature(secret: str, stamp: str, body: bytes) -> str:
    """HMAC-SHA256 over the time and the body, so a copy cannot be sent again later."""
    return hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()


async def send(url: str, secret: str, body: bytes) -> int:
    """Posts the body and returns the status of the answer. Nothing else of it is kept."""
    host, path = check_url(url)
    if len(body) > MAX_BYTES:
        raise ValueError(TOO_LONG)
    ip = await resolve(host)
    stamp = str(int(time.time()))
    headers = {
        "Host": host,
        "Content-Type": "application/json",
        "X-Timestamp": stamp,
        "X-Signature": signature(secret, stamp, body),
    }
    netloc = f"[{ip}]" if ":" in ip else ip
    extensions = {"sni_hostname": host}
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        async with client.stream(
            "POST",
            f"https://{netloc}:{PORT}{path}",
            headers=headers,
            content=body,
            extensions=extensions,
        ) as reply:
            seen = 0
            async for chunk in reply.aiter_bytes():
                seen += len(chunk)
                if seen > MAX_BYTES:
                    break
            return reply.status_code
