"""Sends an accepted envelope on to another Sentry DSN, such as sentry.io or a self-hosted Sentry.

It runs as a task that the app waits for at its end (app.state.turns), so a slow Sentry never
holds up the SDK. A refusal or a failure is logged, and the envelope is still kept here.
"""

import logging
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("app.errors")
CLIENT = "our-errors/1"
TIMEOUT = 5.0


class BadDsn(ValueError):
    pass


def endpoint(dsn: str) -> tuple[str, str]:
    """The envelope address and the public key of a DSN such as https://<key>@host/<path>/<id>."""
    try:
        parts = urlsplit(dsn)
        key = parts.username or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError as error:
        raise BadDsn("The forward DSN is not a valid address.") from error
    local = parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
    if not (parts.hostname and (parts.scheme == "https" or local) and key):
        raise BadDsn("The forward DSN must use https, with a key before the host.")
    segments = [segment for segment in parts.path.split("/") if segment]
    if not segments:
        raise BadDsn("The forward DSN must end with the project number.")
    project = segments[-1]
    prefix = "/".join(segments[:-1])
    path = f"/{prefix}" if prefix else ""
    return f"{parts.scheme}://{parts.hostname}{port}{path}/api/{project}/envelope/", key


async def send(http: httpx.AsyncClient, dsn: str, body: bytes) -> None:
    """Posts the unpacked envelope. Errors are logged, never raised."""
    try:
        url, key = endpoint(dsn)
        answer = await http.post(
            url,
            content=body,
            headers={
                "Content-Type": "application/x-sentry-envelope",
                "X-Sentry-Auth": (
                    f"Sentry sentry_version=7, sentry_key={key}, sentry_client={CLIENT}"
                ),
            },
            timeout=TIMEOUT,
        )
        if answer.status_code >= 400:
            log.warning("Forwarded envelope refused: HTTP %d", answer.status_code)
    except (BadDsn, httpx.HTTPError) as error:
        log.warning("Forwarded envelope not sent: %s", type(error).__name__)
