"""The addresses a gateway or a load balancer sends to. They follow the rules of the push part:
https only, no user or password, a host name, and for an address given as a number, a public one
(`public` of the web checks). The owner can allow plain http and private addresses, for a machine
where the targets are its own, with GOOGLE_NETWORK_LOCAL_TARGETS=true. The proxy checks the name
again when it connects, as the push part does."""

import ipaddress

from app.automations.web import public
from app.cloud.network.google_values import invalid
from app.cloud.network.settings_google import google_network_settings
from app.cloud.topics.push import PushRefused, split_url

MAX_TARGET = 2048


def address(url: str) -> str:
    """The target as it is sent to, scheme, host, port and path, or a refusal in plain words."""
    if not url or len(url) > MAX_TARGET:
        raise invalid("A backend address must be a URL of at most 2048 characters.")
    local = local_allowed()
    try:
        scheme, host, port, path = split_url(url, local)
    except PushRefused as refused:
        raise invalid(str(refused)) from None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        check_public_ip(str(ip))
    netloc = f"[{host}]" if ip is not None and ip.version == 6 else host
    if port != (443 if scheme == "https" else 80):
        netloc = f"{netloc}:{port}"
    return f"{scheme}://{netloc}" + ("" if path == "/" else path.rstrip("/"))


def local_allowed() -> bool:
    return google_network_settings().google_network_local_targets


def check_public_ip(address: str) -> None:
    """Refuses a number that is not a public address, unless local targets are allowed."""
    if not local_allowed() and not public(address):
        raise invalid("That address is not a public one, so it cannot be a backend.")


def endpoint(ip_or_name: str, port: int, scheme: str) -> str:
    """The address of one endpoint of a network endpoint group: an IP address or a host name,
    with its port, and the scheme the backend service speaks."""
    if not 1 <= port <= 65535:
        raise invalid("The port of an endpoint must be between 1 and 65535.")
    if scheme not in ("http", "https"):
        raise invalid("The protocol of a backend must be HTTP or HTTPS.")
    if scheme == "http" and not local_allowed():
        raise invalid("Plain HTTP backends are refused here; use HTTPS, or allow local targets.")
    try:
        ip = ipaddress.ip_address(ip_or_name)
    except ValueError:
        ip = None
    if ip is None:
        if "/" in ip_or_name or "@" in ip_or_name or " " in ip_or_name or not ip_or_name:
            raise invalid("An endpoint host name is not valid.")
        host = ip_or_name.lower()
    else:
        check_public_ip(str(ip))
        host = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"{scheme}://{host}:{port}"
