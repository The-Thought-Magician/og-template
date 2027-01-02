# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure SDK for Python clients of DNS, API Management, Network (Application
Gateways) and certificate orders against a running server.

It prints each check that passed.

It is not part of the test run. Set these first, with the values `key add --cloud azure` printed
(the tenant, the client id and the client secret) and the address of the server:

    AZURE_AUTHORITY_HOST     the server address, for example http://127.0.0.1:8200
    AZURE_TENANT_ID          the tenant the key printed
    AZURE_CLIENT_ID          the client id the key printed
    AZURE_CLIENT_SECRET      the client secret the key printed
    AZURE_SUBSCRIPTION_ID    any GUID; the server keeps resources per subscription
    AZURE_RESOURCE_GROUP     any name; optional, "rg-live" by default

Then run, with the server switched on for gateways, balancers, DNS and certificates:
    uv run --with azure-identity --with azure-mgmt-dns==9.0.0 \
        --with azure-mgmt-network==34.0.0 --with azure-mgmt-apimanagement==5.0.0 \
        --with azure-mgmt-certificateregistration==1.0.0 python tests/live/cloud_network_azure.py

It makes and deletes its own resources, whose names start with "live". The key must have a
network prefix "" (every name) or a prefix that "live" starts with. The certificate check needs
a zone of the server that the name is in, so the zone is made first and removed last.
"""

import os
import sys
import uuid
from collections.abc import Callable

from azure.identity import ClientSecretCredential
from azure.mgmt.apimanagement import ApiManagementClient
from azure.mgmt.apimanagement.models import (
    ApiCreateOrUpdateParameter,
    ApiManagementServiceResource,
    ApiManagementServiceSkuProperties,
    OperationContract,
)
from azure.mgmt.certificateregistration import CertificateRegistrationMgmtClient
from azure.mgmt.certificateregistration.models import (
    AppServiceCertificateOrder,
    AppServiceCertificateOrderProperties,
)
from azure.mgmt.dns import DnsManagementClient
from azure.mgmt.dns.models import ARecord, RecordSet, Zone
from azure.mgmt.network import NetworkManagementClient

PASSED: list[str] = []
LOCATION = "local"


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def main() -> None:
    address = os.environ["AZURE_AUTHORITY_HOST"].rstrip("/")
    subscription = os.environ["AZURE_SUBSCRIPTION_ID"]
    group = os.environ.get("AZURE_RESOURCE_GROUP", "rg-live")
    # Our address is not a Microsoft one, and it has our own certificate when it is https.
    verify: str | bool = os.environ.get("AZURE_CA_FILE") or True
    credential = ClientSecretCredential(
        tenant_id=os.environ["AZURE_TENANT_ID"],
        client_id=os.environ["AZURE_CLIENT_ID"],
        client_secret=os.environ["AZURE_CLIENT_SECRET"],
        authority=address,
        disable_instance_discovery=True,
        connection_verify=verify,
    )
    suffix = uuid.uuid4().hex[:8]
    zone = f"live{suffix}.example.com"
    service = f"live{suffix}"
    dns = DnsManagementClient(credential, subscription, base_url=address, connection_verify=verify)
    apim = ApiManagementClient(credential, subscription, base_url=address, connection_verify=verify)
    network = NetworkManagementClient(
        credential, subscription, base_url=address, connection_verify=verify
    )
    certs = CertificateRegistrationMgmtClient(
        credential, subscription, base_url=address, connection_verify=verify
    )

    check("dns zone made", lambda: dns.zones.create_or_update(group, zone, Zone(location=LOCATION)))
    check(
        "dns record set made",
        lambda: dns.record_sets.create_or_update(
            group,
            zone,
            "www",
            "A",
            RecordSet(ttl=300, a_records=[ARecord(ipv4_address="192.0.2.1")]),
        ),
    )
    check("dns record set read", lambda: dns.record_sets.get(group, zone, "www", "A"))
    check("dns zones listed", lambda: list(dns.zones.list_by_resource_group(group)))
    check("dns record set deleted", lambda: dns.record_sets.delete(group, zone, "www", "A"))

    check(
        "apim service made",
        lambda: apim.api_management_service.begin_create_or_update(
            group,
            service,
            ApiManagementServiceResource(
                location=LOCATION,
                publisher_email="owner@example.com",
                publisher_name="Live check",
                sku=ApiManagementServiceSkuProperties(name="Developer", capacity=1),
            ),
        ).result(),
    )
    api = ApiCreateOrUpdateParameter(
        path="pets",
        display_name="Pets",
        service_url="https://backend.example.com/pets",
        protocols=["http"],
    )
    check(
        "apim api made",
        lambda: apim.api.begin_create_or_update(group, service, "pets", api).result(),
    )
    op = OperationContract(display_name="Get", method="GET", url_template="/{id}")
    check(
        "apim operation made",
        lambda: apim.api_operation.create_or_update(group, service, "pets", "get", op),
    )
    check(
        "apim service deleted",
        lambda: apim.api_management_service.begin_delete(group, service).result(),
    )

    order = AppServiceCertificateOrder(
        location=LOCATION,
        properties=AppServiceCertificateOrderProperties(
            product_type="StandardDomainValidatedSsl",
            distinguished_name=f"CN=www.{zone}",
            auto_renew=False,
        ),
    )
    check(
        "certificate order made",
        lambda: certs.app_service_certificate_orders.begin_create_or_update(
            group, f"live{suffix}", order
        ).result(),
    )
    check("network gateways listed", lambda: list(network.application_gateways.list(group)))
    check("dns zone deleted", lambda: dns.zones.begin_delete(group, zone).result())
    print(f"{len(PASSED)} checks passed")


if __name__ == "__main__":
    main()
