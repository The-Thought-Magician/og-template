"""The socket side of the bus: TLS, the WebSocket upgrade, and the connection limit.

A client may speak AMQP over TCP, or send an HTTP upgrade to /$servicebus/websocket and then
speak AMQP inside WebSocket binary frames. Both end in the same Connection.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import ssl
import struct
from http import HTTPStatus
from typing import TYPE_CHECKING

from app.cloud.bus import Broker
from app.cloud.bus.admin import Admin, Call, Reply
from app.cloud.bus.connection import SASL_SECONDS, Connection, Stream
from app.cloud.bus.frames import MAX_FRAME_BYTES

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger("app.cloud.bus")

HOST = "127.0.0.1"
MAX_CONNECTIONS = 200
CONTAINER = "cloud-bus"
# The first four bytes of an HTTP request that the administration calls send. A WebSocket upgrade
# is a GET too, and it is told apart by its path and headers.
HTTP_STARTS = (b"GET ", b"PUT ", b"POST", b"DELE")
# An administration body is an Atom entry, which is small. Larger bodies are refused.
MAX_ADMIN_BODY = 1 << 20
WEBSOCKET_PATH = "/$servicebus/websocket"
WEBSOCKET_PROTOCOL = "AMQPWSB10"
_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_REFUSED = b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
_OP_CONTINUATION, _OP_BINARY, _OP_CLOSE, _OP_PING, _OP_PONG = 0x0, 0x2, 0x8, 0x9, 0xA


class TcpStream:
    """Plain AMQP bytes. head holds bytes already read from the socket, such as the first four."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, head: bytes = b""
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._head = head

    async def read_exactly(self, count: int) -> bytes:
        taken, self._head = self._head[:count], self._head[count:]
        if len(taken) == count:
            return taken
        return taken + await self._reader.readexactly(count - len(taken))

    def write(self, data: bytes) -> None:
        self._writer.write(data)

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        self._writer.close()


class WebSocketStream:
    """AMQP bytes inside WebSocket binary frames. Each write is one binary frame."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._buffer = bytearray()

    async def read_exactly(self, count: int) -> bytes:
        while len(self._buffer) < count:
            self._buffer += await self._payload()
        data = bytes(self._buffer[:count])
        del self._buffer[:count]
        return data

    def write(self, data: bytes) -> None:
        self._writer.write(_ws_frame(_OP_BINARY, data))

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        self._writer.close()

    async def _payload(self) -> bytes:
        """Reads one WebSocket frame. Control frames are answered here and give no bytes."""
        first, second = await self._reader.readexactly(2)
        opcode = first & 0x0F
        if not second & 0x80:
            # Browsers and clients always mask what they send; an unmasked frame is broken.
            raise ConnectionError("The WebSocket frame is not masked.")
        length = second & 0x7F
        if length == 126:
            length = struct.unpack(">H", await self._reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", await self._reader.readexactly(8))[0]
        if length > MAX_FRAME_BYTES:
            raise ConnectionError("The WebSocket frame is too big.")
        mask = await self._reader.readexactly(4)
        payload = _unmask(await self._reader.readexactly(length), mask)
        if opcode == _OP_CLOSE:
            raise EOFError("The client closed the WebSocket.")
        if opcode == _OP_PING:
            self._writer.write(_ws_frame(_OP_PONG, payload))
            return b""
        if opcode in (_OP_BINARY, _OP_CONTINUATION):
            return payload
        if opcode == _OP_PONG:
            return b""
        raise ConnectionError("The WebSocket frame is not binary.")


class Listener:
    """Accepts sockets and runs one Connection for each, up to MAX_CONNECTIONS at a time. Plain
    HTTP requests that are not a WebSocket upgrade go to the administration calls, when there
    are some."""

    def __init__(self, broker: Broker, admin: Admin | None = None) -> None:
        self._broker = broker
        self._admin = admin
        self._open = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._open >= MAX_CONNECTIONS:
            writer.close()
            return
        self._open += 1
        try:
            stream = await _stream_within_limit(reader, writer, self._admin)
            if stream is not None:
                await Connection(stream, self._broker, CONTAINER).serve()
        except (EOFError, ConnectionError):
            pass
        except Exception as error:
            # Only the type is logged: a message body must not reach the log.
            log.error("bus connection failed: %s", type(error).__name__)
        finally:
            self._open -= 1
            writer.close()


async def _stream_within_limit(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, admin: Admin | None = None
) -> Stream | None:
    """Waits for the first bytes of a socket, but not longer than the sign-in is allowed."""
    try:
        async with asyncio.timeout(SASL_SECONDS):
            return await _stream_of(reader, writer, admin)
    except TimeoutError:
        return None


async def _stream_of(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, admin: Admin | None = None
) -> Stream | None:
    head = await reader.readexactly(4)
    if head == b"AMQP":
        return TcpStream(reader, writer, head)
    if head in HTTP_STARTS:
        return await _upgrade(reader, writer, head, admin)
    return None


async def _upgrade(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    head: bytes = b"GET ",
    admin: Admin | None = None,
) -> Stream | None:
    """Answers the WebSocket handshake. An HTTP request that is not one goes to the administration
    calls when there are some, and anything else gets a 400 and no connection."""
    try:
        request = head + await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError:
        writer.write(_REFUSED)
        await writer.drain()
        return None
    lines = request.decode("latin-1").split("\r\n")
    headers = _headers(lines[1:])
    method, _, rest = lines[0].partition(" ")
    target = rest.rpartition(" ")[0]
    path = target.partition("?")[0]
    key = headers.get("sec-websocket-key", "")
    protocols = [name.strip() for name in headers.get("sec-websocket-protocol", "").split(",")]
    is_upgrade = (
        method == "GET"
        and path == WEBSOCKET_PATH
        and headers.get("upgrade", "").lower() == "websocket"
        and WEBSOCKET_PROTOCOL in protocols
        and key != ""
    )
    if not is_upgrade:
        if admin is None:
            writer.write(_REFUSED)
            await writer.drain()
            return None
        await _answer_admin(reader, writer, admin, method, target, headers)
        return None
    accept = hashlib.sha1(key.encode() + _GUID, usedforsecurity=False).digest()
    writer.write(
        (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {base64.b64encode(accept).decode()}\r\n"
            f"Sec-WebSocket-Protocol: {WEBSOCKET_PROTOCOL}\r\n\r\n"
        ).encode()
    )
    await writer.drain()
    return WebSocketStream(reader, writer)


def _ws_frame(opcode: int, payload: bytes) -> bytes:
    """A server frame is never masked, so it has no mask key."""
    size = len(payload)
    if size < 126:
        head = struct.pack(">BB", 0x80 | opcode, size)
    elif size < 65536:
        head = struct.pack(">BBH", 0x80 | opcode, 126, size)
    else:
        head = struct.pack(">BBQ", 0x80 | opcode, 127, size)
    return head + payload


def _unmask(payload: bytes, mask: bytes) -> bytes:
    if not payload:
        return b""
    key = (mask * (len(payload) // 4 + 1))[: len(payload)]
    value = int.from_bytes(payload, "big") ^ int.from_bytes(key, "big")
    return value.to_bytes(len(payload), "big")


def ssl_context(cert: str, key: str | None) -> ssl.SSLContext:
    """The server's TLS settings, from the certificate and key files."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    return context


def _headers(lines: list[str]) -> dict[str, str]:
    """The header lines of a request, with their names in lower case."""
    headers: dict[str, str] = {}
    for line in lines:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return headers


async def _answer_admin(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    admin: Admin,
    method: str,
    target: str,
    headers: dict[str, str],
) -> None:
    """Answers one administration call with its body, then closes: the client sends a length."""
    length = headers.get("content-length", "0")
    if "transfer-encoding" in headers or not length.isdigit():
        writer.write(_REFUSED)
        await writer.drain()
        return
    if int(length) > MAX_ADMIN_BODY:
        writer.write(_http_bytes(Reply(413, "Too large.")))
        await writer.drain()
        return
    body = await reader.readexactly(int(length))
    reply = await admin.answer(Call(method, target, headers, body))
    writer.write(_http_bytes(reply))
    await writer.drain()


def _http_bytes(reply: Reply) -> bytes:
    """The HTTP/1.1 answer to an administration call. The connection is closed after it."""
    body = reply.body.encode()
    try:
        phrase = HTTPStatus(reply.status).phrase
    except ValueError:
        phrase = "Unknown"
    head = {"Content-Length": str(len(body)), "Connection": "close", **reply.headers}
    lines = [f"HTTP/1.1 {reply.status} {phrase}"]
    lines += [f"{name}: {value}" for name, value in head.items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


async def serve(
    broker: Broker, port: int, tls: ssl.SSLContext | None, admin: Admin | None = None
) -> asyncio.Server:
    """Listens on 127.0.0.1 only. The caller closes the returned server when the app stops."""
    return await asyncio.start_server(Listener(broker, admin).handle, HOST, port, ssl=tls)


async def start(
    settings: Settings, broker: Broker, admin: Admin | None = None
) -> asyncio.Server | None:
    """Starts the bus when CLOUD_BUS_PORT is set. TLS is on when CLOUD_TLS_CERT is set."""
    if settings.cloud_bus_port == 0:
        return None
    tls = None
    if settings.cloud_tls_cert:
        tls = ssl_context(settings.cloud_tls_cert, settings.cloud_tls_key)
    return await serve(broker, settings.cloud_bus_port, tls, admin)


__all__ = ["Listener", "TcpStream", "WebSocketStream", "serve", "ssl_context", "start"]
