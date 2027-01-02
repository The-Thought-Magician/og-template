"""Certificates through the HTTP door and the database: an imported certificate with its key, a
certificate issued by our own authority, the reads and versions, the changes, the deletion that only
marks a certificate, and every refusal by its reason or by its name. The private key is never sent
back. No cloud is called; the shared authority is our own, made in the test."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.cloud.network.oracle_certs import OUR_AUTHORITY

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    CERTS,
    COMPARTMENT,
    OTHER_COMPARTMENT,
    ca_secret,
    imported_body,
    imported_pair,
    narrow,
    net,
    switched,
    switched_off,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

ISSUED = "ISSUED_BY_INTERNAL_CA"


def issued_body(name: str = "web", **config: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "configType": ISSUED,
        "issuerCertificateAuthorityId": OUR_AUTHORITY,
        "subject": {"commonName": "site.example.com"},
        "subjectAlternativeNames": [{"type": "DNS", "value": "www.example.com"}],
        "certificateProfileType": "TLS_SERVER_OR_CLIENT",
    } | config
    return {"name": name, "compartmentId": COMPARTMENT, "certificateConfig": cfg}


async def make_imported(api: Api, name: str = "site") -> dict[str, Any]:
    made = await api.send("POST", CERTS, imported_body(name))
    assert made.status_code == 200
    return made.json()


async def test_an_imported_certificate_is_made_without_its_key(net: Api, switched: None) -> None:
    doc = await make_imported(net)
    assert doc["id"].startswith("ocid1.certificate.oc1..")
    assert doc["configType"] == "IMPORTED"
    assert doc["issuerCertificateAuthorityId"] is None
    version = doc["currentVersion"]
    assert version["versionNumber"] == 1
    assert version["certificatePem"].startswith("-----BEGIN CERTIFICATE-----")
    text = str(doc)
    assert "PRIVATE KEY" not in text
    assert "privateKeyPem" not in doc


async def test_a_certificate_is_read_listed_and_filtered(net: Api, switched: None) -> None:
    doc = await make_imported(net, "site")
    await make_imported(net, "other")
    got = await net.send("GET", f"{CERTS}/{doc['id']}")
    assert got.json()["name"] == "site"
    assert "PRIVATE KEY" not in got.text
    listed = await net.send("GET", CERTS, query="name=site")
    assert [item["id"] for item in listed.json()] == [doc["id"]]
    assert len((await net.send("GET", CERTS)).json()) == 2
    assert (await net.send("GET", CERTS, query="lifecycleState=DELETED")).json() == []
    assert (await net.send("GET", CERTS, query=f"compartmentId={OTHER_COMPARTMENT}")).json() == []
    sorted_ = await net.send("GET", CERTS, query="sortBy=name")
    assert sorted_.status_code == 400


async def test_the_versions_of_a_certificate_are_read(net: Api, switched: None) -> None:
    doc = await make_imported(net)
    versions = await net.send("GET", f"{CERTS}/{doc['id']}/versions")
    assert [item["versionNumber"] for item in versions.json()] == [1]
    one = await net.send("GET", f"{CERTS}/{doc['id']}/version/1")
    assert one.status_code == 200
    assert one.json()["serialNumber"] == doc["currentVersion"]["serialNumber"]
    missing = await net.send("GET", f"{CERTS}/{doc['id']}/version/2")
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        (
            {"name": "site", "certificateConfig": {"configType": "IMPORTED"}},
            "compartmentId is required.",
        ),
        (
            {"name": "bad name", "compartmentId": COMPARTMENT, "certificateConfig": {}},
            "The name must start with a letter or a digit",
        ),
        ({"name": "site", "compartmentId": COMPARTMENT}, "A certificateConfig is needed."),
        (
            {**imported_body("site"), "certificateRules": [{"ruleType": "X"}]},
            "Certificate rules is not built in this server.",
        ),
        (
            {
                "name": "site",
                "compartmentId": COMPARTMENT,
                "certificateConfig": {
                    "configType": "IMPORTED",
                    "certificatePem": 7,
                    "privateKeyPem": "x",
                },
            },
            "An imported certificate needs certificatePem and privateKeyPem.",
        ),
        (
            {
                "name": "site",
                "compartmentId": COMPARTMENT,
                "certificateConfig": {
                    "configType": "IMPORTED",
                    "certificatePem": "not a pem",
                    "privateKeyPem": "not a key",
                },
            },
            "is not a PEM this server reads",
        ),
        (
            {
                "name": "site",
                "compartmentId": COMPARTMENT,
                "certificateConfig": {
                    "configType": "IMPORTED",
                    "certificatePem": "x",
                    "privateKeyPem": "y",
                    "privateKeyPemPassphrase": "p",
                },
            },
            "Encrypted keys and chains of certificates is not built",
        ),
        (
            {
                "name": "site",
                "compartmentId": COMPARTMENT,
                "certificateConfig": {
                    "configType": "IMPORTED",
                    "certificatePem": "x",
                    "privateKeyPem": "y",
                    "certChainPem": "z",
                },
            },
            "Encrypted keys and chains of certificates is not built",
        ),
        (
            {
                "name": "site",
                "compartmentId": COMPARTMENT,
                "certificateConfig": {"configType": "MANAGED_EXTERNALLY_ISSUED_BY_INTERNAL_CA"},
            },
            "The MANAGED_EXTERNALLY_ISSUED_BY_INTERNAL_CA configuration is not built",
        ),
    ],
)
async def test_a_bad_certificate_is_refused_with_its_reason(
    net: Api, switched: None, body: dict[str, Any], sentence: str
) -> None:
    response = await net.send("POST", CERTS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_certificate_does_not_belong_to_another_key(net: Api, switched: None) -> None:
    cert, _ = imported_pair()
    _, other_key = imported_pair()
    response = await net.send("POST", CERTS, imported_body("site", cert, other_key))
    assert response.status_code == 400
    assert "does not belong to the certificate" in response.json()["message"]
    assert (await net.send("GET", CERTS)).json() == []


async def test_a_certificate_name_is_taken_once(net: Api, switched: None) -> None:
    await make_imported(net)
    again = await net.send("POST", CERTS, imported_body("site"))
    assert again.status_code == 409
    assert "already exists" in again.json()["message"]


async def test_a_certificate_is_renamed_but_not_to_a_taken_name(net: Api, switched: None) -> None:
    first = await make_imported(net, "site")
    await make_imported(net, "other")
    renamed = await net.send(
        "PUT", f"{CERTS}/{first['id']}", {"name": "main", "description": "front door"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "main"
    assert renamed.json()["description"] == "front door"
    taken = await net.send("PUT", f"{CERTS}/{first['id']}", {"name": "other"})
    assert taken.status_code == 409
    assert "already exists" in taken.json()["message"]
    same = await net.send("PUT", f"{CERTS}/{first['id']}", {"name": "main"})
    assert same.status_code == 200


async def test_a_certificate_update_refuses_renewal_and_rules(net: Api, switched: None) -> None:
    doc = await make_imported(net)
    for body in (
        {"certificateConfig": {"configType": "IMPORTED"}},
        {"certificateRules": [{"ruleType": "X"}]},
    ):
        response = await net.send("PUT", f"{CERTS}/{doc['id']}", body)
        assert response.status_code == 400
        assert "Renewing a certificate and its rules is not built" in response.json()["message"]
    bad = await net.send("PUT", f"{CERTS}/{doc['id']}", {"name": "bad name"})
    assert bad.status_code == 400


async def test_a_certificate_moves_to_another_compartment(net: Api, switched: None) -> None:
    doc = await make_imported(net)
    moved = await net.send(
        "POST",
        f"{CERTS}/{doc['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMPARTMENT},
    )
    assert moved.status_code == 204
    got = (await net.send("GET", f"{CERTS}/{doc['id']}")).json()
    assert got["compartmentId"] == OTHER_COMPARTMENT
    missing = await net.send("POST", f"{CERTS}/{doc['id']}/actions/changeCompartment", {})
    assert missing.status_code == 400


async def test_a_deletion_is_marked_and_can_be_cancelled(net: Api, switched: None) -> None:
    doc = await make_imported(net)
    marked = await net.send(
        "POST",
        f"{CERTS}/{doc['id']}/actions/scheduleDeletion",
        {"timeOfDeletion": "2030-01-01T00:00:00Z"},
    )
    assert marked.status_code == 200
    assert marked.json()["lifecycleState"] == "PENDING_DELETION"
    assert marked.json()["timeOfDeletion"] == "2030-01-01T00:00:00.000Z"
    back = await net.send("POST", f"{CERTS}/{doc['id']}/actions/cancelDeletion", {})
    assert back.status_code == 200
    assert back.json()["lifecycleState"] == "ACTIVE"
    assert back.json()["timeOfDeletion"] is None
    again = await net.send("POST", f"{CERTS}/{doc['id']}/actions/cancelDeletion", {})
    assert again.status_code == 409
    assert "not pending deletion" in again.json()["message"]


async def test_a_deletion_with_a_bad_time_is_refused(net: Api, switched: None) -> None:
    doc = await make_imported(net)
    response = await net.send(
        "POST", f"{CERTS}/{doc['id']}/actions/scheduleDeletion", {"timeOfDeletion": 12}
    )
    assert response.status_code == 400
    assert "RFC 3339" in response.json()["message"]


@pytest.mark.parametrize(
    ("path", "sentence"),
    [
        ("/version/1/actions/revoke", "Revocation is not built"),
        ("/version/1/actions/scheduleDeletion", "Version deletion is not built"),
        ("/version/1/actions/cancelDeletion", "Version deletion is not built"),
    ],
)
async def test_version_actions_are_refused_by_name(
    net: Api, switched: None, path: str, sentence: str
) -> None:
    doc = await make_imported(net)
    response = await net.send("POST", f"{CERTS}{'/' + doc['id']}{path}", {})
    assert response.status_code == 400
    assert sentence in response.json()["message"]


@pytest.mark.parametrize(
    ("method", "path", "sentence"),
    [
        ("POST", "/20210224/certificateAuthorities", "Certificate authorities is not built"),
        ("GET", "/20210224/certificateAuthorities", "Certificate authorities is not built"),
        ("POST", "/20210224/caBundles", "CA bundles is not built"),
        ("GET", "/20210224/associations", "Certificate associations is not built"),
    ],
)
async def test_authorities_bundles_and_associations_are_refused_by_name(
    net: Api, switched: None, method: str, path: str, sentence: str
) -> None:
    response = await net.send(method, path, {"name": "ca"})
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_an_unknown_certificate_is_not_found(net: Api, switched: None) -> None:
    response = await net.send("GET", f"{CERTS}/ocid1.certificate.oc1..none")
    assert response.status_code == 404


async def test_a_narrow_key_makes_and_sees_only_its_own_certificates(
    narrow: Api, net: Api, switched: None
) -> None:
    refused = await narrow.send("POST", CERTS, imported_body("other-cert"))
    assert refused.status_code == 404
    shown = await narrow.send("POST", CERTS, imported_body("app-cert"))
    assert shown.status_code == 200
    hidden = await make_imported(net, "site")
    assert (await narrow.send("GET", f"{CERTS}/{hidden['id']}")).status_code == 404
    assert (await narrow.send("GET", f"{CERTS}/{hidden['id']}/versions")).status_code == 404
    listed = await narrow.send("GET", CERTS)
    assert [item["name"] for item in listed.json()] == ["app-cert"]


async def test_a_narrow_key_cannot_rename_a_certificate_out_of_its_prefix(
    narrow: Api, switched: None
) -> None:
    made = (await narrow.send("POST", CERTS, imported_body("app-cert"))).json()
    refused = await narrow.send("PUT", f"{CERTS}/{made['id']}", {"name": "zz"})
    assert refused.status_code == 404
    kept = (await narrow.send("GET", f"{CERTS}/{made['id']}")).json()
    assert kept["name"] == "app-cert"


async def test_a_switched_off_certificate_service_names_the_variable(
    net: Api, switched_off: None
) -> None:
    response = await net.send("GET", CERTS)
    assert response.status_code == 400
    assert "ORACLE_NETWORK_CERTIFICATES_ENABLED=true" in response.json()["message"]


async def test_a_certificate_is_issued_by_our_authority(
    net: Api, switched: None, ca_secret: None
) -> None:
    made = await net.send("POST", CERTS, issued_body("web"))
    assert made.status_code == 200
    doc = made.json()
    assert doc["configType"] == ISSUED
    assert doc["issuerCertificateAuthorityId"] == OUR_AUTHORITY
    assert "site.example.com" in doc["subject"]["commonName"]
    assert doc["currentVersion"]["certificatePem"].startswith("-----BEGIN CERTIFICATE-----")
    assert "PRIVATE KEY" not in made.text


async def test_an_issued_certificate_for_a_day_range_is_made(
    net: Api, switched: None, ca_secret: None
) -> None:
    until = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = issued_body("short", validity={"timeOfValidityNotAfter": until})
    made = await net.send("POST", CERTS, body)
    assert made.status_code == 200


@pytest.mark.parametrize(
    ("config", "sentence"),
    [
        (
            {"issuerCertificateAuthorityId": "ocid1.certificateauthority.oc1..other"},
            "The issuer is not this server's authority",
        ),
        ({"subject": None}, "The subject needs a commonName."),
        (
            {"subjectAlternativeNames": [{"type": "IP", "value": "192.0.2.1"}]},
            "Subject alternative names other than DNS is not built",
        ),
        (
            {
                "subjectAlternativeNames": [
                    {"type": "DNS", "value": f"n{i}.example.com"} for i in range(101)
                ]
            },
            "A certificate covers at most 100 names",
        ),
        ({"keyAlgorithm": "RSA_2048"}, "Key choices is not built"),
        ({"certificateProfileType": "CLIENT_ONLY"}, "The CLIENT_ONLY profile is not built"),
        ({"validity": "soon"}, "The validity must be an object."),
        (
            {
                "validity": {
                    "timeOfValidityNotAfter": "2030-01-01T00:00:00Z",
                    "timeOfValidityNotBefore": "2029-01-01T00:00:00Z",
                }
            },
            "A start time of validity is not built",
        ),
        ({"validity": {"timeOfValidityNotAfter": 7}}, "A time must be an RFC 3339 text."),
        (
            {"validity": {"timeOfValidityNotAfter": "2100-01-01T00:00:00Z"}},
            "The certificate must last from 1 to 397 days.",
        ),
    ],
)
async def test_a_bad_issued_certificate_is_refused_with_its_reason(
    net: Api, switched: None, ca_secret: None, config: dict[str, Any], sentence: str
) -> None:
    response = await net.send("POST", CERTS, issued_body("web", **config))
    assert response.status_code == 400
    assert sentence in response.json()["message"]
    assert (await net.send("GET", CERTS)).json() == []
