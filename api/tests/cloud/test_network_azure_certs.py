"""Azure App Service certificate orders, issued by our own authority for names in our DNS zones.
Every refusal has a test. The zones and the secret are set here; no Azure account is called."""

import base64

import httpx
import pytest
from cryptography import x509
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import authority, azure_certs, dns_server

from .conftest import SECRET
from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    BASE,
    CERT,
    SUB,
    call,
    creds,
    error_code,
    headers,
    http,
    reset_settings,
    switch,
)

PATH = f"{BASE}/Microsoft.CertificateRegistration/certificateOrders"
PRODUCT = "StandardDomainValidatedSsl"
VALIDATE = f"/subscriptions/{SUB}/providers/Microsoft.CertificateRegistration"
VALIDATE += "/validateCertificateRegistrationInformation"


def _order(**changes: object) -> dict[str, object]:
    props: dict[str, object] = {
        "productType": PRODUCT,
        "distinguishedName": "CN=www.example.com",
        "autoRenew": False,
    }
    props.update(changes)
    return {"location": "local", "properties": props}


@pytest.fixture(autouse=True)
def certs(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_CERTIFICATES_ENABLED")
    authority.use_secret(SECRET)
    zone = dns_server.Zone(name="example.com.", serial=1, nameservers=[])

    async def zones(session: object) -> list[dns_server.Zone]:
        return [zone]

    monkeypatch.setattr(azure_certs.dns_server, "zones", zones)


async def _put(
    http: httpx.AsyncClient, headers: dict[str, str], name: str, body: object
) -> httpx.Response:
    return await call(http, "PUT", f"{PATH}/{name}", headers, CERT, body=body)


async def test_an_order_is_issued_read_renewed_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    made = await _put(http, headers, "web", _order())
    assert made.status_code == 201, made.text
    props = made.json()["properties"]
    assert props["status"] == "Issued"
    assert props["signedCertificate"]["subject"] == "CN=www.example.com"
    assert props["intermediate"]["subject"] == props["root"]["subject"]
    assert props["intermediate"]["subject"] == "CN=Local network authority"
    parsed = x509.load_der_x509_certificate(base64.b64decode(props["signedCertificate"]["rawData"]))
    names = parsed.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["www.example.com"]
    renewed = await call(http, "POST", f"{PATH}/web/reissue", headers, CERT)
    assert renewed.status_code == 204
    tagged = await call(http, "PATCH", f"{PATH}/web", headers, CERT, body={"tags": {"a": "b"}})
    assert tagged.json()["tags"] == {"a": "b"}
    listed = await call(http, "GET", f"{PATH}", headers, CERT)
    assert [item["name"] for item in listed.json()["value"]] == ["web"]
    assert (await call(http, "GET", f"{PATH}/web/certificates", headers, CERT)).json()[
        "value"
    ] == []
    missing_link = await call(http, "GET", f"{PATH}/web/certificates/x", headers, CERT)
    assert missing_link.status_code == 404
    actions = await call(http, "POST", f"{PATH}/web/retrieveCertificateActions", headers, CERT)
    assert actions.json() == []
    verified = await call(http, "POST", f"{PATH}/web/verifyDomainOwnership", headers, CERT)
    assert verified.status_code == 204
    gone = await call(http, "DELETE", f"{PATH}/web", headers, CERT)
    assert gone.status_code == 200


@pytest.mark.parametrize(
    ("props", "code"),
    [
        ({"productType": "WildCard"}, "NotSupported"),
        ({"validityInYears": 1}, "NotSupported"),
        ({"keySize": 4096}, "NotSupported"),
        ({"csr": "abc"}, "NotSupported"),
        ({"autoRenew": True}, "NotSupported"),
        ({"certificates": {"x": {"keyVaultId": "id"}}}, "NotSupported"),
        ({"distinguishedName": "www.example.com"}, "InvalidRequestContent"),
        ({"distinguishedName": "CN=www.other.net"}, "NotSupported"),
        ({"madeUp": 1}, "NotSupported"),
    ],
)
async def test_an_order_is_refused_for_what_this_server_does_not_run(
    http: httpx.AsyncClient, headers: dict[str, str], props: dict[str, object], code: str
) -> None:
    body = _order(**props)
    response = await _put(http, headers, "bad", body)
    assert response.status_code == 400, response.text
    assert error_code(response) == code


async def test_a_missing_product_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    body = {"location": "local", "properties": {"distinguishedName": "CN=www.example.com"}}
    response = await _put(http, headers, "bad", body)
    assert error_code(response) == "NotSupported"


async def test_a_changed_name_is_issued_again(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await _put(http, headers, "web", _order())
    moved = await _put(http, headers, "web", _order(distinguishedName="CN=api.example.com"))
    assert moved.status_code == 200
    assert moved.json()["properties"]["distinguishedName"] == "CN=api.example.com"


async def test_a_same_name_is_not_issued_again(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    made = await _put(http, headers, "web", _order())
    again = await _put(http, headers, "web", _order())
    assert again.status_code == 200
    assert again.json()["properties"]["serialNumber"] == made.json()["properties"]["serialNumber"]


async def test_an_order_without_a_chain_has_no_intermediate_or_root(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    issue = authority.issue

    async def no_chain(session: AsyncSession, names: list[str], days: int) -> tuple[str, str]:
        certificate, _chain = await issue(session, names, days)
        return certificate, ""

    monkeypatch.setattr(authority, "issue", no_chain)
    made = await _put(http, headers, "web", _order())
    assert made.status_code == 201
    assert "intermediate" not in made.json()["properties"]
    assert "root" not in made.json()["properties"]


async def test_the_calls_this_server_does_not_run_are_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await _put(http, headers, "web", _order())
    provider = f"/subscriptions/{SUB}/providers/Microsoft.CertificateRegistration"
    listed = await call(http, "GET", f"{provider}/certificateOrders", headers, CERT)
    assert [item["name"] for item in listed.json()["value"]] == ["web"]
    no_scope = await http.get(
        "/providers/Microsoft.CertificateRegistration/certificateOrders",
        params={"api-version": CERT},
        headers=headers,
    )
    assert no_scope.status_code == 404
    other = await call(http, "GET", f"{provider}/other", headers, CERT)
    assert error_code(other) == "NotSupported"
    put_list = await call(http, "PUT", PATH, headers, CERT, body=_order())
    assert put_list.status_code == 404
    post_order = await call(http, "POST", f"{PATH}/web", headers, CERT)
    assert post_order.status_code == 404
    patched = await call(http, "PATCH", f"{PATH}/web", headers, CERT, body={"properties": {}})
    assert error_code(patched) == "NotSupported"


async def test_the_validation_call_checks_the_name(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    ok = await call(http, "POST", VALIDATE, headers, CERT, body=_order())
    assert ok.status_code == 204
    outside = await call(
        http, "POST", VALIDATE, headers, CERT, body=_order(distinguishedName="CN=x.other.net")
    )
    assert error_code(outside) == "NotSupported"


async def test_a_name_outside_our_zones_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    refused = await _put(http, headers, "web", _order(distinguishedName="CN=www.other.net"))
    assert refused.status_code == 400
    assert error_code(refused) == "NotSupported"


async def test_an_unknown_action_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await _put(http, headers, "web", _order())
    response = await call(http, "POST", f"{PATH}/web/retrieveSiteSeal", headers, CERT)
    assert error_code(response) == "NotSupported"
    detectors = await call(http, "GET", f"{PATH}/web/detectors", headers, CERT)
    assert error_code(detectors) == "NotSupported"


async def test_an_order_is_not_found_from_another_group(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await _put(http, headers, "web", _order())
    elsewhere = await http.get(
        f"/subscriptions/{SUB}/resourceGroups/other"
        "/providers/Microsoft.CertificateRegistration/certificateOrders/web",
        params={"api-version": CERT},
        headers=headers,
    )
    assert elsewhere.status_code == 404
