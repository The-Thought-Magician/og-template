# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google clients of API Gateway and Certificate Manager (gRPC) against a running
server. It prints each check that passed, and exits 1 if one failed.

It is not part of the test run. Set these first, with the key file `key add --cloud google` printed:

    GOOGLE_NETWORK_GRPC_ADDRESS   the gRPC address, for example 127.0.0.1:8201 (no http:// prefix)
    GOOGLE_KEY_FILE               the service account key file, as a path

Then run:
    uv run --with google-cloud-api-gateway --with google-cloud-certificate-manager --with
    google-auth \
        python tests/live/cloud_network_google_grpc.py
It makes and deletes its own names, which start with "live-". The server's gateway and certificate
parts must be on (GOOGLE_NETWORK_GATEWAYS_ENABLED=true, GOOGLE_NETWORK_CERTIFICATES_ENABLED=true),
and its gRPC server must be running. The calls this machine cannot run are checked to be refused
with UNIMPLEMENTED, as Google answers them.
"""

import collections
import os
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import grpc
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth.credentials import Credentials
from google.auth.transport.requests import Request
from google.cloud import apigateway_v1, certificate_manager_v1
from google.cloud.apigateway_v1.services.api_gateway_service.transports import (
    ApiGatewayServiceGrpcTransport,
)
from google.cloud.certificate_manager_v1.services.certificate_manager.transports import (
    CertificateManagerGrpcTransport,
)
from google.oauth2 import service_account

# One OpenAPI document, which this machine runs: a Swagger 2.0 document, as JSON, with one path.
OPENAPI = (
    b'{"swagger": "2.0", "info": {"title": "live", "version": "1.0"}, "paths": {"/live": '
    b'{"get": {"x-google-backend": {"address": "https://example.com/live"}, '
    b'"responses": {"200": {"description": "ok"}}}}}}'
)

PASSED: list[str] = []
FAILED: list[str] = []
LRO_WAIT_SECONDS = 120


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:  # Every failure is reported, and the run goes on.
        FAILED.append(f"{label}: {type(error).__name__}: {error}")
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return None
    PASSED.append(label)
    print(f"passed {label}")
    return result


def refused(
    label: str, action: Callable[[], Any], code: grpc.StatusCode = grpc.StatusCode.UNIMPLEMENTED
) -> None:
    """The call must be refused with `code`: UNIMPLEMENTED for a call this machine does not run."""

    def expect() -> None:
        try:
            action()
        except Exception as error:  # the client raises a gRPC error as its own class
            status = (
                error.code()
                if isinstance(error, grpc.RpcError)
                else getattr(error, "grpc_status_code", None)
            )
            if status != code:
                raise AssertionError(f"answered {status}, expected {code.name}") from None
            return
        raise AssertionError(f"accepted, expected a refusal with {code.name}")

    check(label, expect)


class _Details(
    collections.namedtuple(
        "_Details",
        ("method", "timeout", "metadata", "credentials", "wait_for_ready", "compression"),
    ),
    grpc.ClientCallDetails,
):
    pass


class BearerInterceptor(grpc.UnaryUnaryClientInterceptor):
    """Adds the bearer token of the service account to every call, as the REST calls carry it."""

    def __init__(self, token: str) -> None:
        self.token = token

    def intercept_unary_unary(  # pyright: ignore[reportIncompatibleMethodOverride]  # grpc names them alike
        self,
        continuation: Callable[[grpc.ClientCallDetails, object], object],
        client_call_details: grpc.ClientCallDetails,
        request: object,
    ) -> object:
        details = client_call_details
        metadata = list(details.metadata or []) + [("authorization", f"Bearer {self.token}")]
        moved = _Details(
            details.method,
            details.timeout,
            metadata,
            details.credentials,
            details.wait_for_ready,
            details.compression,
        )
        return continuation(moved, request)


def channel_for(address: str, credentials: Credentials) -> grpc.Channel:
    credentials.refresh(Request())
    plain = grpc.insecure_channel(address)  # the server's gRPC port is on 127.0.0.1, without TLS
    return grpc.intercept_channel(plain, BearerInterceptor(credentials.token))


def gateway_checks(channel: grpc.Channel, parent: str) -> None:
    client = apigateway_v1.ApiGatewayServiceClient(
        transport=ApiGatewayServiceGrpcTransport(channel=channel)
    )
    api_id, config_id, gateway_id = (f"live-{uuid.uuid4().hex[:8]}" for _ in range(3))
    api_name = f"{parent}/apis/{api_id}"
    config_name = f"{parent}/apis/{api_id}/configs/{config_id}"
    gateway_name = f"{parent}/gateways/{gateway_id}"
    check(
        "create an API",
        lambda: client.create_api(
            parent=parent,
            api_id=api_id,
            api=apigateway_v1.Api(display_name="live check"),
        ).result(timeout=LRO_WAIT_SECONDS),
    )
    check("get the API", lambda: client.get_api(name=api_name))
    check("list the APIs", lambda: list(client.list_apis(parent=parent)))
    check(
        "create an API config",
        lambda: client.create_api_config(
            parent=api_name,
            api_config_id=config_id,
            api_config=apigateway_v1.ApiConfig(
                display_name="live config",
                openapi_documents=[
                    apigateway_v1.ApiConfig.OpenApiDocument(
                        document=apigateway_v1.ApiConfig.File(
                            path="openapi.json", contents=OPENAPI
                        ),
                    )
                ],
            ),
        ).result(timeout=LRO_WAIT_SECONDS),
    )
    check("get the API config", lambda: client.get_api_config(name=config_name))
    check(
        "create a gateway",
        lambda: client.create_gateway(
            parent=parent,
            gateway_id=gateway_id,
            gateway=apigateway_v1.Gateway(display_name="live gateway", api_config=config_name),
        ).result(timeout=LRO_WAIT_SECONDS),
    )
    check("get the gateway", lambda: client.get_gateway(name=gateway_name))
    check(
        "delete the gateway",
        lambda: client.delete_gateway(name=gateway_name).result(timeout=LRO_WAIT_SECONDS),
    )
    check(
        "delete the API config",
        lambda: client.delete_api_config(name=config_name).result(timeout=LRO_WAIT_SECONDS),
    )
    check(
        "delete the API", lambda: client.delete_api(name=api_name).result(timeout=LRO_WAIT_SECONDS)
    )


def self_signed_pair() -> tuple[str, str]:
    """A self-signed certificate and its key, in PEM, as a self-managed certificate takes them."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "live.example.com")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=2))
        .sign(key, hashes.SHA256())
    )
    pem_cert = cert.public_bytes(serialization.Encoding.PEM).decode()
    pem_key = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return pem_cert, pem_key


def certificate_checks(channel: grpc.Channel, parent: str) -> None:
    client = certificate_manager_v1.CertificateManagerClient(
        transport=CertificateManagerGrpcTransport(channel=channel),
    )
    map_id, entry_id, cert_id = (f"live-{uuid.uuid4().hex[:8]}" for _ in range(3))
    pem_cert, pem_key = self_signed_pair()
    cert_name = f"{parent}/certificates/{cert_id}"
    check(
        "create a self-managed certificate",
        lambda: client.create_certificate(
            parent=parent,
            certificate_id=cert_id,
            certificate=certificate_manager_v1.Certificate(
                self_managed=certificate_manager_v1.Certificate.SelfManagedCertificate(
                    pem_certificate=pem_cert, pem_private_key=pem_key
                )
            ),
        ).result(timeout=LRO_WAIT_SECONDS),
    )
    map_name = f"{parent}/certificateMaps/{map_id}"
    check(
        "create a certificate map",
        lambda: client.create_certificate_map(
            parent=parent,
            certificate_map_id=map_id,
            certificate_map=certificate_manager_v1.CertificateMap(description="live check"),
        ).result(timeout=LRO_WAIT_SECONDS),
    )
    check("get the certificate map", lambda: client.get_certificate_map(name=map_name))
    check("list the certificate maps", lambda: list(client.list_certificate_maps(parent=parent)))
    check(
        "create a certificate map entry",
        lambda: client.create_certificate_map_entry(
            parent=map_name,
            certificate_map_entry_id=entry_id,
            certificate_map_entry=certificate_manager_v1.CertificateMapEntry(
                hostname="live.example.com", certificates=[cert_name]
            ),
        ).result(timeout=LRO_WAIT_SECONDS),
    )
    entry_name = f"{map_name}/certificateMapEntries/{entry_id}"
    check(
        "get the certificate map entry", lambda: client.get_certificate_map_entry(name=entry_name)
    )
    check(
        "delete the certificate map entry",
        lambda: client.delete_certificate_map_entry(name=entry_name).result(
            timeout=LRO_WAIT_SECONDS
        ),
    )
    check(
        "delete the certificate map",
        lambda: client.delete_certificate_map(name=map_name).result(timeout=LRO_WAIT_SECONDS),
    )
    check(
        "delete the self-managed certificate",
        lambda: client.delete_certificate(name=cert_name).result(timeout=LRO_WAIT_SECONDS),
    )
    # A trust config with no trust store is invalid, as Google says: INVALID_ARGUMENT.
    refused(
        "a trust config with no store is refused",
        lambda: client.create_trust_config(
            parent=parent,
            trust_config_id=f"live-{uuid.uuid4().hex[:8]}",
            trust_config=certificate_manager_v1.TrustConfig(),
        ).result(timeout=LRO_WAIT_SECONDS),
        grpc.StatusCode.INVALID_ARGUMENT,
    )


def main() -> None:
    address = os.environ["GOOGLE_NETWORK_GRPC_ADDRESS"]
    credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"],
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )
    project = credentials.project_id or "local"
    channel = channel_for(address, credentials)
    try:
        gateway_checks(channel, f"projects/{project}/locations/global")
        certificate_checks(channel, f"projects/{project}/locations/global")
    finally:
        channel.close()
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for line in FAILED:
        print(line)
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
