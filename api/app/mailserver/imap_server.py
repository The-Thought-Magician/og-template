"""The IMAP listeners. One listener starts TLS later (STARTTLS), one starts with TLS (port 993).

Both bind to MAILSERVER_HOST. Connections beyond MAILSERVER_IMAP_MAX_CONNECTIONS are told so and
closed at once. A listener that starts with TLS needs the certificate files, and it refuses to
start without them, so that no port ever carries a password in the clear by mistake.
"""

import asyncio
import contextlib
import logging
import ssl

from app.mailserver import guard
from app.mailserver.imap_session import Connection, Shared
from app.mailserver.imap_wire import untagged

logger = logging.getLogger(__name__)
READER_LIMIT = 65_536


async def listen(
    shared: Shared,
    port: int,
    *,
    host: str,
    implicit_tls: bool = False,
) -> asyncio.Server:
    """Start one IMAP listener. Returns the server, which the caller closes on shutdown."""
    if implicit_tls and shared.tls_context is None:
        raise ValueError("the TLS port needs MAILSERVER_TLS_CERT_FILE and MAILSERVER_TLS_KEY_FILE")
    active: dict[str, int] = {}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        ip = str(peer[0]) if peer else "unknown"
        if not guard.admit(
            active,
            ip,
            shared.imap.imap_max_connections,
            shared.imap.imap_max_connections_per_ip,
        ):
            writer.write(untagged(b"BYE", b"too many connections, try again later"))
            await _close(writer)
            return
        try:
            await Connection(shared, reader, writer, tls=implicit_tls).run()
        except Exception as error:
            # Only the kind of error is logged: its text can hold message bytes or hashes.
            logger.error("IMAP connection failed: %s", type(error).__name__)
        finally:
            guard.release(active, ip)
            await _close(writer)

    ssl_arg: ssl.SSLContext | None = shared.tls_context if implicit_tls else None
    return await asyncio.start_server(handle, host=host, port=port, ssl=ssl_arg, limit=READER_LIMIT)


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError, ssl.SSLError):
        writer.close()
        await writer.wait_closed()
