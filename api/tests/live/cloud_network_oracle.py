# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official OCI Python SDK's API Gateway, DNS and Certificates Management clients against
a running server: one gateway made, listed and deleted; one zone with a record; one imported
certificate. Only the address and the key change; the calls are the cloud's own.

Set ORACLE_CHECK_ENDPOINT to our server's address, such as http://127.0.0.1:8200. The key comes from
the environment: ORACLE_CHECK_TENANCY, ORACLE_CHECK_USER, ORACLE_CHECK_FINGERPRINT,
ORACLE_CHECK_REGION, ORACLE_CHECK_KEY_FILE (the private key in a file, which the server printed) and
ORACLE_CHECK_COMPARTMENT (the id the server gave the key). The server must have the four
ORACLE_NETWORK_*_ENABLED switches on. Run it from api/ with the server started by
scripts/cloud_try.sh, and stop the server after it."""

import datetime as dt
import os
import sys

import oci
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from oci.exceptions import ServiceError


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"{name} is not set.")
    return value


def config() -> dict[str, str]:
    return {
        "user": env("ORACLE_CHECK_USER"),
        "tenancy": env("ORACLE_CHECK_TENANCY"),
        "fingerprint": env("ORACLE_CHECK_FINGERPRINT"),
        "key_file": env("ORACLE_CHECK_KEY_FILE"),
        "region": env("ORACLE_CHECK_REGION"),
    }


def pair() -> tuple[str, str]:
    """A fresh key and a certificate of it, made here and never sent anywhere else."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "check.example")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    key_pem = key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return cert.public_bytes(pem).decode(), key_pem.decode()


def gateway(endpoint: str, cfg: dict[str, str], compartment: str) -> None:
    # The gateway calls are on GatewayClient; ApiGatewayClient holds the deployment calls.
    client = oci.apigateway.GatewayClient(cfg, service_endpoint=endpoint)
    details = oci.apigateway.models.CreateGatewayDetails(
        display_name="check-gw", compartment_id=compartment, endpoint_type="PUBLIC"
    )
    made = client.create_gateway(details).data
    listed = client.list_gateways(compartment_id=compartment).data.items
    assert any(item.id == made.id for item in listed), "the gateway is not listed"
    client.delete_gateway(made.id)
    print("gateway: made, listed and deleted")


def zone(endpoint: str, cfg: dict[str, str], compartment: str) -> None:
    client = oci.dns.DnsClient(cfg, service_endpoint=endpoint)
    details = oci.dns.models.CreateZoneDetails(
        name="check.example", compartment_id=compartment, zone_type="PRIMARY", scope="GLOBAL"
    )
    client.create_zone(details)
    record = oci.dns.models.RecordOperation(
        domain="www.check.example", rtype="A", rdata="192.0.2.1", ttl=300, operation="ADD"
    )
    client.patch_zone_records(
        "check.example", oci.dns.models.PatchZoneRecordsDetails(items=[record])
    )
    found = client.get_rr_set("check.example", "www.check.example", "A").data
    assert found.items[0].rdata == "192.0.2.1", "the record is not answered"
    print("zone: made and a record read back")


def certificate(endpoint: str, cfg: dict[str, str], compartment: str) -> None:
    client = oci.certificates_management.CertificatesManagementClient(
        cfg, service_endpoint=endpoint
    )
    cert_pem, key_pem = pair()
    config_details = oci.certificates_management.models.CreateCertificateByImportingConfigDetails(
        config_type="IMPORTED", certificate_pem=cert_pem, private_key_pem=key_pem
    )
    details = oci.certificates_management.models.CreateCertificateDetails(
        name="check-cert", compartment_id=compartment, certificate_config=config_details
    )
    made = client.create_certificate(details).data
    assert made.id, "the certificate has no id"
    print("certificate: imported")


def main() -> None:
    endpoint = env("ORACLE_CHECK_ENDPOINT")
    cfg = config()
    compartment = env("ORACLE_CHECK_COMPARTMENT")
    try:
        gateway(endpoint, cfg, compartment)
        zone(endpoint, cfg, compartment)
        certificate(endpoint, cfg, compartment)
    except ServiceError as error:
        sys.exit(f"{error.status} {error.code}: {error.message}")


if __name__ == "__main__":
    main()
