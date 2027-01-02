"""The gRPC server's start and stop (app/cloud/grpc/__init__.py), with real calls over 127.0.0.1.

A started server answers a call on its port without TLS, and with TLS when both the certificate and
the key are given: a client that trusts the certificate gets the answer, a plain client does not.
After stop, the port answers no more. The refusals at port 0 and for one TLS file without the other
are in test_monitor_fixes.py. Each server is stopped when its test ends."""

import datetime
import ipaddress
import socket
from collections.abc import AsyncIterator
from pathlib import Path

import grpc
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.cloud.grpc import start, stop


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _handlers() -> list[grpc.GenericRpcHandler]:
    async def ping(request: bytes, context: grpc.aio.ServicerContext) -> bytes:
        return b"pong:" + request

    method = grpc.unary_unary_rpc_method_handler(
        ping, request_deserializer=bytes, response_serializer=bytes
    )
    return [grpc.method_handlers_generic_handler("pkg.Svc", {"Ping": method})]


def _certificate(folder: Path) -> tuple[str, str, bytes]:
    """A self-signed certificate for localhost and 127.0.0.1, written as PEM files in `folder`.
    Returns the certificate path, the key path and the certificate's PEM bytes."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    cert_path = folder / "cert.pem"
    key_path = folder / "key.pem"
    cert_path.write_bytes(pem)
    key_path.write_bytes(key_pem)
    return str(cert_path), str(key_path), pem


@pytest.fixture
async def running() -> AsyncIterator[list[grpc.aio.Server]]:
    """Servers a test starts; each is stopped when the test ends."""
    servers: list[grpc.aio.Server] = []
    yield servers
    for server in servers:
        await stop(server)


async def test_stop_of_no_server_does_nothing() -> None:
    assert await stop(None) is None


async def test_started_server_answers_a_plain_call_on_its_port(
    running: list[grpc.aio.Server],
) -> None:
    port = _free_port()
    server = await start(port, _handlers())
    assert server is not None
    running.append(server)
    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
        answer = await channel.unary_unary("/pkg.Svc/Ping")(b"hi")
    assert answer == b"pong:hi"


async def test_stopped_server_answers_no_more_calls(running: list[grpc.aio.Server]) -> None:
    port = _free_port()
    server = await start(port, _handlers())
    assert server is not None
    await stop(server)
    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
        with pytest.raises(grpc.aio.AioRpcError) as raised:
            await channel.unary_unary("/pkg.Svc/Ping")(b"hi")
    assert raised.value.code() == grpc.StatusCode.UNAVAILABLE


async def test_server_with_certificate_and_key_answers_a_client_that_trusts_it(
    running: list[grpc.aio.Server], tmp_path: Path
) -> None:
    cert, key, pem = _certificate(tmp_path)
    port = _free_port()
    server = await start(port, _handlers(), cert=cert, key=key)
    assert server is not None
    running.append(server)
    credentials = grpc.ssl_channel_credentials(root_certificates=pem)
    options = [("grpc.ssl_target_name_override", "localhost")]
    async with grpc.aio.secure_channel(f"127.0.0.1:{port}", credentials, options) as channel:
        answer = await channel.unary_unary("/pkg.Svc/Ping")(b"tls")
    assert answer == b"pong:tls"


async def test_tls_server_refuses_a_plain_client(
    running: list[grpc.aio.Server], tmp_path: Path
) -> None:
    cert, key, _ = _certificate(tmp_path)
    port = _free_port()
    server = await start(port, _handlers(), cert=cert, key=key)
    assert server is not None
    running.append(server)
    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
        with pytest.raises(grpc.aio.AioRpcError):
            await channel.unary_unary("/pkg.Svc/Ping")(b"plain")
