"""The gRPC server with TLS: with CLOUD_TLS_CERT and CLOUD_TLS_KEY set, the server listens with
that certificate, and a client that trusts it can call it; the credentials are read from the files
given. The certificate is made here for 127.0.0.1, in the test's own folder."""

import ipaddress
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import grpc
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.cloud import grpc as cloud_grpc


def _pair(folder: Path) -> tuple[Path, Path, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_path = folder / "tls.key"
    cert_path = folder / "tls.crt"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert_pem)
    return cert_path, key_path, cert_pem


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def test_a_tls_server_answers_a_client_that_trusts_its_certificate(tmp_path: Path) -> None:
    cert, key, cert_pem = _pair(tmp_path)
    port = _free_port()
    server = await cloud_grpc.start(port, [], cert=str(cert), key=str(key))
    assert server is not None
    credentials = grpc.ssl_channel_credentials(root_certificates=cert_pem)
    channel = grpc.aio.secure_channel(f"127.0.0.1:{port}", credentials)
    try:
        await channel.channel_ready()
    finally:
        await channel.close()
        await cloud_grpc.stop(server)


async def test_a_certificate_without_its_key_is_refused(tmp_path: Path) -> None:
    cert, _, _ = _pair(tmp_path)
    with pytest.raises(ValueError):
        await cloud_grpc.start(_free_port(), [], cert=str(cert), key=None)


async def test_a_port_of_zero_starts_no_server() -> None:
    """CLOUD_GRPC_PORT unset is 0: the gRPC server is off, and nothing is listening."""
    assert await cloud_grpc.start(0, []) is None
