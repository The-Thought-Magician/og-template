"""Sends one message to one recipient, to the recipient's MX servers or to the smarthost.

Each connection tries STARTTLS with a verified certificate. When the server has no STARTTLS, or
the TLS step fails, the message goes in plain text, unless MTA-STS says `enforce`. With a
smarthost the TLS is always required, and AUTH is sent only after it. A 5xx reply is final, and
a 4xx reply or a connection error means try again later. A message is never sent to a host that
the MTA-STS policy does not list in enforce mode.

Sending uses the blocking smtplib, so `deliver` runs it in a thread. The DSN parameters of the
client are not passed on, which is a known gap (not confirmed: how many servers need them).
"""

import asyncio
import smtplib
import ssl
from dataclasses import dataclass

from app.mailserver.mta_sts import Policy, Sts, mx_allowed
from app.mailserver.resolver import DnsError, Lookup
from app.mailserver.settings_mail import MailserverSettings

PORT = 25
TIMEOUT = 60.0


@dataclass(frozen=True)
class Delivered:
    tls: bool
    host: str


@dataclass(frozen=True)
class Deferred:
    reason: str


@dataclass(frozen=True)
class Failed:
    reason: str


Outcome = Delivered | Deferred | Failed


async def mx_hosts(lookup: Lookup, domain: str) -> list[str] | None:
    """The MX hosts by preference. An empty list means no mail server. None means a null MX (RFC
    7505)."""
    records = await lookup.mx(domain)
    if len(records) == 1 and records[0][1] in ("", "."):
        return None
    if records:
        return [host for _, host in sorted(records) if host]
    if await lookup.addresses(domain):
        return [domain]
    return []


def _code(error: smtplib.SMTPResponseException) -> int:
    return int(error.smtp_code or 0)


def _attempt(
    host: str,
    port: int,
    sender: str,
    recipient: str,
    raw: bytes,
    *,
    helo: str,
    use_tls: bool,
    require_tls: bool,
    auth: tuple[str, str] | None,
) -> Outcome:
    """One connection. Blocking."""
    try:
        with smtplib.SMTP(host, port, local_hostname=helo, timeout=TIMEOUT) as smtp:
            smtp.ehlo(helo)  # the features must be known before STARTTLS and SIZE are checked
            tls = False
            if use_tls and smtp.has_extn("starttls"):
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo(helo)
                tls = True
            elif require_tls:
                return Deferred("the server offers no TLS, and TLS is required")
            if auth is not None:
                if not tls:
                    return Failed("the smarthost would get a password without TLS")
                smtp.login(*auth)
            size = smtp.esmtp_features.get("size", "0")
            if size.isdigit() and int(size) and len(raw) > int(size):
                return Failed("the message is larger than this server allows")
            options = ["BODY=8BITMIME"] if smtp.has_extn("8bitmime") else []
            smtp.sendmail(sender, [recipient], raw, mail_options=options)
            return Delivered(tls, host)
    except smtplib.SMTPRecipientsRefused as error:
        code, text = error.recipients.get(recipient, (0, b""))
        reason = f"{code} {text.decode('utf-8', 'replace') if isinstance(text, bytes) else text}"
        return Failed(reason) if 500 <= code < 600 else Deferred(reason)
    except smtplib.SMTPResponseException as error:
        text = (
            error.smtp_error.decode("utf-8", "replace")
            if isinstance(error.smtp_error, bytes)
            else ""
        )
        reason = f"{_code(error)} {text}".strip()
        return Failed(reason) if 500 <= _code(error) < 600 else Deferred(reason)
    except ssl.SSLError as error:
        return Deferred(f"TLS failed: {error.__class__.__name__}")
    except (TimeoutError, smtplib.SMTPException, OSError) as error:
        return Deferred(f"connection failed: {error.__class__.__name__}")


def _send_to(
    host: str,
    port: int,
    sender: str,
    recipient: str,
    raw: bytes,
    *,
    helo: str,
    require_tls: bool,
    auth: tuple[str, str] | None,
) -> Outcome:
    """Try TLS first. When TLS fails and TLS is not required, send in plain text on a new
    connection."""
    outcome = _attempt(
        host,
        port,
        sender,
        recipient,
        raw,
        helo=helo,
        use_tls=True,
        require_tls=require_tls,
        auth=auth,
    )
    if (
        isinstance(outcome, Deferred)
        and not require_tls
        and outcome.reason.startswith("TLS failed")
    ):
        return _attempt(
            host,
            port,
            sender,
            recipient,
            raw,
            helo=helo,
            use_tls=False,
            require_tls=False,
            auth=auth,
        )
    return outcome


async def deliver(
    sender: str,
    recipient: str,
    raw: bytes,
    settings: MailserverSettings,
    lookup: Lookup,
    sts: Sts,
) -> Outcome:
    """Send one copy to one recipient. Never raises for a mail problem; the outcome says what to
    do."""
    domain = recipient.rpartition("@")[2].lower()
    try:
        policy: Policy | None = await sts.policy(domain)
    except DnsError as error:
        return Deferred(f"the MTA-STS record could not be read: {error}")
    require_tls = policy is not None and policy.mode == "enforce"
    if settings.relay_host:
        auth = (
            (settings.relay_user, settings.relay_password.get_secret_value())
            if settings.relay_user and settings.relay_password
            else None
        )
        return await asyncio.to_thread(
            _send_to,
            settings.relay_host,
            settings.relay_port,
            sender,
            recipient,
            raw,
            helo=settings.hostname,
            require_tls=True,
            auth=auth,
        )
    try:
        hosts = await mx_hosts(lookup, domain)
    except DnsError as error:
        return Deferred(f"the MX records could not be read: {error}")
    if hosts is None:
        return Failed("the domain accepts no mail (null MX)")
    if not hosts:
        return Failed("the domain has no mail server")
    if require_tls and policy is not None:
        hosts = [host for host in hosts if mx_allowed(policy, host)]
        if not hosts:
            return Deferred("no MX host matches the MTA-STS policy")
    last: Outcome = Deferred("no mail server answered")
    for host in hosts:
        outcome = await asyncio.to_thread(
            _send_to,
            host,
            PORT,
            sender,
            recipient,
            raw,
            helo=settings.hostname,
            require_tls=require_tls,
            auth=None,
        )
        if isinstance(outcome, Failed | Delivered):
            return outcome
        last = outcome
    return last
