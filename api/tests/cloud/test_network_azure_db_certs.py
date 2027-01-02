"""App Service certificate orders over the HTTP door, against the database: orders made, read,
listed,
changed and deleted; the order actions; the validation call; each refusal of a request, of a name,
of a scope and of an etag; and the order limit. Our own authority issues the certificates, and the
zones are a fixed list, so no Azure account and no outside name server is used."""

from typing import Any

import httpx
import pytest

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
OTHER = (
    f"/subscriptions/{SUB}/resourceGroups/rg-other"
    "/providers/Microsoft.CertificateRegistration/certificateOrders"
)
VALIDATE = (
    f"/subscriptions/{SUB}/providers/Microsoft.CertificateRegistration"
    "/validateCertificateRegistrationInformation"
)
PRODUCT = "StandardDomainValidatedSsl"
# Each request the server cannot issue for, with the code it is refused with.
REQUEST_CASES: list[tuple[dict[str, Any], str]] = [
    ({"productType": "StandardSHA2"}, "NotSupported"),
    ({"validityInYears": 2}, "NotSupported"),
    ({"keySize": 4096}, "NotSupported"),
    ({"csr": "MIIB"}, "NotSupported"),
    ({"autoRenew": True}, "NotSupported"),
    ({"certificates": [{"id": "x"}]}, "NotSupported"),
    ({"subjectAlternativeNames": ["x"]}, "NotSupported"),
    ({"distinguishedName": "www.example.com"}, "InvalidRequestContent"),
    ({"distinguishedName": "CN=bad name.example.com"}, "InvalidRequestContent"),
    ({"distinguishedName": "CN=www.exämple.com"}, "InvalidRequestContent"),
    ({"distinguishedName": "CN=localhost"}, "InvalidRequestContent"),
    ({"distinguishedName": "CN=www.other.net"}, "NotSupported"),
]


def _props(**changes: Any) -> dict[str, Any]:
    props: dict[str, Any] = {
        "productType": PRODUCT,
        "distinguishedName": "CN=www.example.com",
        "autoRenew": False,
    }
    props.update(changes)
    return props


@pytest.fixture(autouse=True)
def certs(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_CERTIFICATES_ENABLED")
    authority.use_secret(SECRET)
    zone = dns_server.Zone(name="example.com.", serial=1, nameservers=[])

    async def zones(session: object) -> list[dns_server.Zone]:
        return [zone]

    monkeypatch.setattr(azure_certs.dns_server, "zones", zones)


async def _put(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
    props: dict[str, Any],
    path: str | None = None,
) -> httpx.Response:
    body = {"location": "local", "properties": props}
    return await call(http, "PUT", path or f"{PATH}/{name}", headers, CERT, body=body)


async def test_an_order_is_issued_read_listed_tagged_and_deleted(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    made = await _put(http, headers, "web", _props())
    assert made.status_code == 201
    props = made.json()["properties"]
    assert props["status"] == "Issued"
    assert props["signedCertificate"]["subject"] == "CN=www.example.com"
    assert props["intermediate"]["subject"] == "CN=Local network authority"
    got = await call(http, "GET", f"{PATH}/web", headers, CERT)
    assert got.status_code == 200
    listed = await call(http, "GET", PATH, headers, CERT)
    assert [item["name"] for item in listed.json()["value"]] == ["web"]
    tagged = await call(http, "PATCH", f"{PATH}/web", headers, CERT, body={"tags": {"a": "b"}})
    assert tagged.json()["tags"] == {"a": "b"}
    gone = await call(http, "DELETE", f"{PATH}/web", headers, CERT)
    assert gone.status_code == 200
    assert (await call(http, "GET", f"{PATH}/web", headers, CERT)).status_code == 404


async def test_an_order_takes_its_actions_and_has_no_key_vault_certificates(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    for action in ("reissue", "renew", "verifyDomainOwnership"):
        response = await call(http, "POST", f"{PATH}/web/{action}", headers, CERT)
        assert response.status_code == 204, action
    actions = await call(http, "POST", f"{PATH}/web/retrieveCertificateActions", headers, CERT)
    assert actions.json() == []
    certificates = await call(http, "GET", f"{PATH}/web/certificates", headers, CERT)
    assert certificates.json()["value"] == []
    link = await call(http, "GET", f"{PATH}/web/certificates/x", headers, CERT)
    assert link.status_code == 404
    assert error_code(link) == "ResourceNotFound"
    linked = await call(http, "POST", f"{PATH}/web/certificates/x", headers, CERT)
    assert linked.status_code == 400
    assert error_code(linked) == "NotSupported"
    wrong_method = await call(http, "GET", f"{PATH}/web/reissue", headers, CERT)
    assert error_code(wrong_method) == "NotSupported"
    unknown = await call(http, "POST", f"{PATH}/web/delete", headers, CERT)
    assert error_code(unknown) == "NotSupported"


async def test_a_name_outside_the_zones_is_refused_for_an_order_and_for_verification(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = await _put(http, headers, "other", _props(distinguishedName="CN=www.other.net"))
    assert outside.status_code == 400
    assert error_code(outside) == "NotSupported"
    assert (await _put(http, headers, "web", _props())).status_code == 201

    async def no_zones(session: object) -> list[dns_server.Zone]:
        return []

    monkeypatch.setattr(azure_certs.dns_server, "zones", no_zones)
    verify = await call(http, "POST", f"{PATH}/web/verifyDomainOwnership", headers, CERT)
    assert verify.status_code == 400
    assert error_code(verify) == "NotSupported"


async def test_a_put_with_another_name_issues_again_for_that_name(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    changed = await _put(http, headers, "web", _props(distinguishedName="CN=api.example.com"))
    assert changed.status_code == 200
    assert changed.json()["properties"]["distinguishedName"] == "CN=api.example.com"
    assert changed.json()["properties"]["signedCertificate"]["subject"] == "CN=api.example.com"


@pytest.mark.parametrize(("changes", "code"), REQUEST_CASES)
async def test_an_order_request_the_server_cannot_run_is_refused(
    http: httpx.AsyncClient,
    headers: dict[str, str],
    changes: dict[str, Any],
    code: str,
) -> None:
    response = await _put(http, headers, "web", _props(**changes))
    assert response.status_code == 400, changes
    assert error_code(response) == code
    assert (await call(http, "GET", f"{PATH}/web", headers, CERT)).status_code == 404


async def test_an_order_names_another_location_or_a_member_it_does_not_take(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    far = await call(
        http,
        "PUT",
        f"{PATH}/web",
        headers,
        CERT,
        body={"location": "westeurope", "properties": _props()},
    )
    assert far.status_code == 400
    assert error_code(far) == "LocationNotAvailableForResourceType"
    member = await call(
        http,
        "PUT",
        f"{PATH}/web",
        headers,
        CERT,
        body={"location": "local", "identity": {"type": "SystemAssigned"}, "properties": _props()},
    )
    assert member.status_code == 400
    assert error_code(member) == "NotSupported"


async def test_an_order_is_seen_and_changed_only_in_its_own_group_and_needs_a_group(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    assert (await _put(http, headers, "web", _props())).status_code == 201
    taken = await _put(http, headers, "web", _props(), path=f"{OTHER}/web")
    assert taken.status_code == 409
    assert error_code(taken) == "Conflict"
    assert (await call(http, "GET", f"{OTHER}/web", headers, CERT)).status_code == 404
    assert (await call(http, "DELETE", f"{OTHER}/web", headers, CERT)).status_code == 404
    listed = await call(http, "GET", OTHER, headers, CERT)
    assert listed.json()["value"] == []
    no_group = await _put(
        http,
        headers,
        "api",
        _props(),
        path=f"/subscriptions/{SUB}/providers/Microsoft.CertificateRegistration/certificateOrders/api",
    )
    assert no_group.status_code == 404


async def test_the_order_limit_is_checked(
    http: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(monkeypatch, "NETWORK_CERTIFICATES_ENABLED", NETWORK_AZURE_ORDER_LIMIT="1")
    assert (await _put(http, headers, "web", _props())).status_code == 201
    full = await _put(http, headers, "api", _props(distinguishedName="CN=api.example.com"))
    assert full.status_code == 409
    assert error_code(full) == "QuotaExceeded"


async def test_an_order_put_and_delete_check_the_etag(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    made = await _put(http, headers, "web", _props())
    etag = made.json()["etag"]
    wrong = headers | {"if-match": "old"}
    stale = await _put(http, wrong, "web", _props())
    assert stale.status_code == 412
    assert error_code(stale) == "PreconditionFailed"
    again = await _put(http, headers | {"if-none-match": "*"}, "web", _props())
    assert again.status_code == 412
    gone = await call(http, "DELETE", f"{PATH}/web", wrong, CERT)
    assert gone.status_code == 412
    ok = await call(http, "DELETE", f"{PATH}/web", headers | {"if-match": etag}, CERT)
    assert ok.status_code == 200


async def test_the_validation_call_answers_for_a_name_in_a_zone_only(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    body: dict[str, Any] = {"location": "local", "properties": _props()}
    ok = await call(http, "POST", VALIDATE, headers, CERT, body=body)
    assert ok.status_code == 204
    outside = await call(
        http,
        "POST",
        VALIDATE,
        headers,
        CERT,
        body={"location": "local", "properties": _props(distinguishedName="CN=other.net")},
    )
    assert outside.status_code == 400
    assert error_code(outside) == "NotSupported"
    read = await call(http, "GET", VALIDATE, headers, CERT)
    assert read.status_code == 404
    assert error_code(read) == "NotFound"
