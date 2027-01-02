"""The socket side of the bus: masking, WebSocket frames, the upgrade, the limit and TLS."""

import asyncio
import datetime
import socket
import ssl
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.cloud.bus import LinkRefused
from app.cloud.bus import listener as listener_module
from app.cloud.bus.admin import Call, Reply
from app.cloud.bus.codec import Symbol
from app.cloud.bus.frames import (
    FRAME_SASL,
    HEADER_AMQP,
    HEADER_SASL,
    MAX_FRAME_BYTES,
    Performative,
    encode_frame,
)
from app.cloud.bus.listener import (
    MAX_CONNECTIONS,
    WEBSOCKET_PATH,
    Listener,
    TcpStream,
    WebSocketStream,
    _stream_of,
    _unmask,
    _upgrade,
    _ws_frame,
    serve,
    ssl_context,
    start,
)

MASK = b"\x01\x02\x03\x04"
KEY = "dGhlIHNhbXBsZSBub25jZQ=="
ACCEPT = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


class Writer:
    def __init__(self) -> None:
        self.out = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.out += data

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        self.closed = True


class Broker:
    async def sign_in(self, mechanism: str, response: bytes | None) -> object | None:
        return "identity"

    async def attach(self, link: Any) -> Any:
        raise LinkRefused("amqp:not-found", "There is no such address.")


def client_frame(opcode: int, payload: bytes, *, masked: bool = True) -> bytes:
    """A frame as a client sends it: masked, so the server can check it."""
    head = bytes([0x80 | opcode])
    if len(payload) < 126:
        head += bytes([(0x80 if masked else 0) | len(payload)])
    elif len(payload) < 65536:
        head += bytes([(0x80 if masked else 0) | 126]) + struct.pack(">H", len(payload))
    else:
        head += bytes([(0x80 if masked else 0) | 127]) + struct.pack(">Q", len(payload))
    if not masked:
        return head + payload
    return head + MASK + _unmask(payload, MASK)


def upgrade_request(path: str = WEBSOCKET_PATH, protocol: str = "AMQPWSB10") -> bytes:
    return (
        f"GET {path} HTTP/1.1\r\n"
        "Host: bus\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {KEY}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"Sec-WebSocket-Protocol: {protocol}\r\n\r\n"
    ).encode()


def reader_of(*parts: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for part in parts:
        reader.feed_data(part)
    return reader


def sign_in_bytes() -> bytes:
    init = Performative("sasl-init", {"mechanism": Symbol("PLAIN"), "initial_response": b"x"})
    return HEADER_SASL + encode_frame(0, init, FRAME_SASL)


def test_masking_is_its_own_inverse() -> None:
    text = b"hello world, and more"
    assert _unmask(_unmask(text, MASK), MASK) == text
    assert _unmask(b"", MASK) == b""


@pytest.mark.parametrize(
    ("size", "head_length"),
    [(3, 2), (200, 4), (70000, 10)],
)
def test_a_server_frame_is_unmasked_and_sized_by_its_length(size: int, head_length: int) -> None:
    frame = _ws_frame(0x2, b"x" * size)
    assert len(frame) == head_length + size
    assert frame[0] == 0x82
    assert frame[1] & 0x80 == 0


async def test_binary_payloads_are_read_across_frames() -> None:
    reader = reader_of(
        client_frame(0x2, b"am"), client_frame(0x0, b"qp"), client_frame(0x2, b"x" * 200)
    )
    stream = WebSocketStream(reader, Writer())  # type: ignore[arg-type]
    assert await stream.read_exactly(4) == b"amqp"
    assert await stream.read_exactly(200) == b"x" * 200


async def test_a_ping_is_answered_and_a_pong_is_skipped() -> None:
    writer = Writer()
    reader = reader_of(client_frame(0x9, b"p"), client_frame(0xA, b"z"), client_frame(0x2, b"ok"))
    stream = WebSocketStream(reader, writer)  # type: ignore[arg-type]
    assert await stream.read_exactly(2) == b"ok"
    assert bytes(writer.out) == _ws_frame(0xA, b"p")


async def test_a_write_is_one_binary_frame() -> None:
    writer = Writer()
    stream = WebSocketStream(reader_of(), writer)  # type: ignore[arg-type]
    stream.write(b"abc")
    await stream.drain()
    assert bytes(writer.out) == _ws_frame(0x2, b"abc")
    stream.close()
    assert writer.closed


async def test_a_close_frame_ends_the_stream() -> None:
    stream = WebSocketStream(reader_of(client_frame(0x8, b"")), Writer())  # type: ignore[arg-type]
    with pytest.raises(EOFError):
        await stream.read_exactly(1)


@pytest.mark.parametrize(
    "data",
    [
        client_frame(0x2, b"ab", masked=False),
        client_frame(0x1, b"ab"),
        bytes([0x82, 0x80 | 127]) + struct.pack(">Q", MAX_FRAME_BYTES + 1) + MASK,
    ],
)
async def test_a_broken_websocket_frame_ends_the_connection(data: bytes) -> None:
    stream = WebSocketStream(reader_of(data), Writer())  # type: ignore[arg-type]
    with pytest.raises(ConnectionError):
        await stream.read_exactly(2)


async def test_a_good_upgrade_answers_with_the_accept_key() -> None:
    writer = Writer()
    reader = reader_of(upgrade_request())
    stream = await _stream_of(reader, writer)  # type: ignore[arg-type]
    assert isinstance(stream, WebSocketStream)
    assert f"Sec-WebSocket-Accept: {ACCEPT}".encode() in writer.out
    assert b"101 Switching Protocols" in writer.out
    assert b"Sec-WebSocket-Protocol: AMQPWSB10" in writer.out


@pytest.mark.parametrize(
    "request_bytes",
    [
        upgrade_request(path="/other"),
        upgrade_request(protocol="AMQP"),
        upgrade_request().replace(b"Upgrade: websocket", b"Upgrade: h2c"),
        upgrade_request().replace(f"Sec-WebSocket-Key: {KEY}".encode(), b"Sec-WebSocket-Key: "),
    ],
)
async def test_a_bad_upgrade_gets_a_400_and_no_connection(request_bytes: bytes) -> None:
    writer = Writer()
    assert await _stream_of(reader_of(request_bytes), writer) is None  # type: ignore[arg-type]
    assert bytes(writer.out).startswith(b"HTTP/1.1 400")


async def test_a_request_head_that_is_too_long_gets_a_400() -> None:
    writer = Writer()
    reader = asyncio.StreamReader(limit=16)
    reader.feed_data(b"GET " + b"x" * 100)
    assert await _upgrade(reader, writer) is None  # type: ignore[arg-type]
    assert bytes(writer.out).startswith(b"HTTP/1.1 400")


async def test_a_socket_that_starts_with_neither_is_not_a_bus_connection() -> None:
    writer = Writer()
    assert await _stream_of(reader_of(b"HTTP/1.1 200 OK"), writer) is None  # type: ignore[arg-type]


async def test_a_plain_amqp_socket_reads_its_header_from_the_start() -> None:
    reader = reader_of(HEADER_AMQP)
    stream = await _stream_of(reader, Writer())  # type: ignore[arg-type]
    assert isinstance(stream, TcpStream)
    assert await stream.read_exactly(8) == HEADER_AMQP


async def test_the_tcp_stream_reads_what_was_pushed_back_first() -> None:
    stream = TcpStream(reader_of(b"cdef"), Writer(), b"ab")  # type: ignore[arg-type]
    assert await stream.read_exactly(3) == b"abc"
    assert await stream.read_exactly(3) == b"def"


async def test_a_full_limit_refuses_the_socket_without_reading_it() -> None:
    listener = Listener(Broker())  # type: ignore[arg-type]
    listener._open = MAX_CONNECTIONS  # noqa: SLF001
    writer = Writer()
    await listener.handle(reader_of(), writer)  # type: ignore[arg-type]
    assert writer.closed
    assert listener._open == MAX_CONNECTIONS  # noqa: SLF001


async def test_a_socket_that_ends_early_is_closed_and_counted_out() -> None:
    listener = Listener(Broker())  # type: ignore[arg-type]
    reader = asyncio.StreamReader()
    reader.feed_eof()
    writer = Writer()
    await listener.handle(reader, writer)  # type: ignore[arg-type]
    assert writer.closed
    assert listener._open == 0  # noqa: SLF001


async def test_a_socket_that_is_not_a_bus_connection_is_closed() -> None:
    listener = Listener(Broker())  # type: ignore[arg-type]
    writer = Writer()
    await listener.handle(reader_of(b"HTTP/1.1 200 OK"), writer)  # type: ignore[arg-type]
    assert writer.closed


async def test_a_reader_that_fails_is_logged_by_type_and_closed() -> None:
    class Broken:
        async def readexactly(self, count: int) -> bytes:
            raise RuntimeError("The socket broke.")

    listener = Listener(Broker())  # type: ignore[arg-type]
    writer = Writer()
    await listener.handle(Broken(), writer)  # type: ignore[arg-type]
    assert writer.closed
    assert listener._open == 0  # noqa: SLF001


async def test_a_plain_amqp_client_signs_in_and_is_closed_by_the_server() -> None:
    server = await serve(Broker(), 0, None)  # type: ignore[arg-type]
    try:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(sign_in_bytes())
        # Half-close only: the server's answer must still reach us.
        writer.write_eof()
        data = await asyncio.wait_for(reader.read(), 5)
        assert data.startswith(HEADER_SASL)
        writer.close()
    finally:
        server.close()
        await server.wait_closed()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def test_the_bus_is_off_when_its_port_is_zero() -> None:
    settings = SimpleNamespace(cloud_bus_port=0, cloud_tls_cert=None, cloud_tls_key=None)
    assert await start(settings, Broker()) is None  # type: ignore[arg-type]


async def test_the_bus_listens_on_the_loopback_port_it_is_given() -> None:
    settings = SimpleNamespace(cloud_bus_port=free_port(), cloud_tls_cert=None, cloud_tls_key=None)
    server = await start(settings, Broker())  # type: ignore[arg-type]
    assert server is not None
    try:
        assert server.sockets[0].getsockname()[0] == "127.0.0.1"
    finally:
        server.close()
        await server.wait_closed()


def make_certificate(folder: Path) -> tuple[str, str]:
    """A self-signed certificate made for this test only, so no key is kept in the repository."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_file = folder / "cert.pem"
    key_file = folder / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_file), str(key_file)


def test_the_tls_context_loads_the_certificate_and_key(tmp_path: Path) -> None:
    cert, key = make_certificate(tmp_path)
    assert isinstance(ssl_context(cert, key), ssl.SSLContext)


async def test_the_bus_uses_tls_when_a_certificate_is_set(tmp_path: Path) -> None:
    cert, key = make_certificate(tmp_path)
    settings = SimpleNamespace(cloud_bus_port=free_port(), cloud_tls_cert=cert, cloud_tls_key=key)
    server = await start(settings, Broker())  # type: ignore[arg-type]
    assert server is not None
    try:
        assert server.sockets[0].getsockname()[1] == settings.cloud_bus_port
    finally:
        server.close()
        await server.wait_closed()


async def test_a_socket_that_sends_nothing_is_closed_when_the_sign_in_time_is_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(listener_module, "SASL_SECONDS", 0.01)
    listener = Listener(Broker())  # type: ignore[arg-type]
    writer = Writer()
    reader = asyncio.StreamReader()
    await asyncio.wait_for(listener.handle(reader, writer), 5)  # type: ignore[arg-type]
    assert writer.closed
    assert listener._open == 0  # noqa: SLF001


class FakeAdmin:
    """Answers every administration call with a fixed reply, and keeps what it was sent."""

    def __init__(self) -> None:
        self.calls: list[Call] = []

    async def answer(self, call: Call) -> Reply:
        self.calls.append(call)
        return Reply(200, "<ok/>", {"Content-Type": "application/xml"})


async def through(request: bytes, admin: FakeAdmin | None) -> tuple[object, Writer]:
    """Reads one request the way the socket does, and returns what it gave and what it wrote."""
    writer = Writer()
    stream = await _stream_of(reader_of(request), writer, admin)  # type: ignore[arg-type]
    return stream, writer


def admin_request(method: str, target: str, body: bytes = b"", extra: bytes = b"") -> bytes:
    head = (
        f"{method} {target} HTTP/1.1\r\nHost: test\r\nAuthorization: SharedAccessSignature sr=x\r\n"
    ).encode()
    if body:
        head += f"Content-Length: {len(body)}\r\n".encode()
    return head + extra + b"\r\n" + body


async def test_an_administration_call_is_answered_and_the_connection_closed() -> None:
    admin = FakeAdmin()
    body = b"<entry/>"
    request = admin_request("PUT", "/orders-1?timeout=60", body)
    stream, writer = await through(request, admin)
    assert stream is None
    out = bytes(writer.out)
    assert out.startswith(b"HTTP/1.1 200 OK\r\n")
    assert b"Connection: close" in out
    assert out.endswith(b"<ok/>")
    [call] = admin.calls
    assert (call.method, call.target, call.body) == ("PUT", "/orders-1?timeout=60", body)
    assert call.headers["authorization"].startswith("SharedAccessSignature")


async def test_a_get_without_an_upgrade_is_an_administration_call_too() -> None:
    admin = FakeAdmin()
    stream, _ = await through(admin_request("GET", "/$Resources/Queues"), admin)
    assert stream is None
    assert admin.calls[0].method == "GET"
    assert admin.calls[0].body == b""


async def test_a_good_upgrade_still_opens_a_stream_when_admin_is_on() -> None:
    admin = FakeAdmin()
    stream, _ = await through(upgrade_request(), admin)
    assert isinstance(stream, WebSocketStream)
    assert admin.calls == []


async def test_an_administration_body_that_is_too_big_is_refused_unread() -> None:
    admin = FakeAdmin()
    size = listener_module.MAX_ADMIN_BODY + 1
    request = f"PUT /q HTTP/1.1\r\nContent-Length: {size}\r\n\r\n".encode()
    stream, writer = await through(request, admin)
    assert stream is None
    assert bytes(writer.out).startswith(b"HTTP/1.1 413")
    assert admin.calls == []


@pytest.mark.parametrize(
    "extra",
    [b"Transfer-Encoding: chunked\r\n", b"Content-Length: ten\r\n"],
)
async def test_an_administration_request_with_a_length_we_cannot_read_gets_a_400(
    extra: bytes,
) -> None:
    admin = FakeAdmin()
    request = b"PUT /q HTTP/1.1\r\n" + extra + b"\r\n"
    stream, writer = await through(request, admin)
    assert stream is None
    assert bytes(writer.out).startswith(b"HTTP/1.1 400")
    assert admin.calls == []


async def test_a_plain_http_request_with_no_admin_is_a_400() -> None:
    writer = Writer()
    request = admin_request("GET", "/orders-1")
    assert await _stream_of(reader_of(request), writer) is None  # type: ignore[arg-type]
    assert bytes(writer.out).startswith(b"HTTP/1.1 400")
