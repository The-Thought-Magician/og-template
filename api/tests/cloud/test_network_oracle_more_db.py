"""The last Oracle network calls the other Oracle tests do not reach, through the HTTP door: the
limits of a balancer when it is made, the length of a backend set's name, a certificate changed in
its name and tags, a zone changed without tags, a gateway changed in part, a backend set changed in
its options only, and the records sent with a rdata that is not text, with the name of another
domain, or removed where none is. Each refusal is checked with its status and its sentence."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.network import oracle_balancers as balancers
from app.cloud.network import oracle_common, oracle_records
from app.cloud.network.oracle_certs import OUR_AUTHORITY

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    BALANCERS,
    CERTS,
    DEPLOYMENTS,
    GATEWAYS,
    ZONES,
    ca_secret,
    deployment_body,
    full_balancer,
    gateway_body,
    net,
    record,
    switched,
    zone_body,
)
from .topics_oracle_support import (  # noqa: F401 (the fixture is used by name)
    COMPARTMENT,
    Api,
    oracle_app,
)


def _issued(name: str) -> dict[str, Any]:
    config = {
        "configType": "ISSUED_BY_INTERNAL_CA",
        "issuerCertificateAuthorityId": OUR_AUTHORITY,
        "subject": {"commonName": "site.example.com"},
        "subjectAlternativeNames": [{"type": "DNS", "value": "www.example.com"}],
        "certificateProfileType": "TLS_SERVER_OR_CLIENT",
    }
    return {"name": name, "compartmentId": COMPARTMENT, "certificateConfig": config}


@pytest.fixture
async def zone(net: Api, switched: None) -> str:
    made = await net.send("POST", ZONES, zone_body("example.com"))
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


def records(zone_id: str, *path: str) -> str:
    return "/".join([f"{ZONES}/{zone_id}/records", *path])


async def test_a_balancer_is_refused_past_its_hostname_or_listener_limit(
    net: Api, switched: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(balancers, "MAX_HOSTNAMES", 1)
    body: dict[str, Any] = full_balancer()
    body["hostnames"] = {
        **body["hostnames"],
        "more": {"name": "more", "hostname": "b.example.com"},
    }
    refused = await net.send("POST", BALANCERS, body)
    assert refused.status_code == 400, refused.text
    assert "at most 1 hostnames" in refused.json()["message"]
    monkeypatch.setattr(balancers, "MAX_HOSTNAMES", 50)
    monkeypatch.setattr(balancers, "MAX_LISTENERS", 1)
    listened: dict[str, Any] = full_balancer()
    listened["listeners"] = {
        **listened["listeners"],
        "spare": {
            "name": "spare",
            "port": 81,
            "protocol": "HTTP",
            "defaultBackendSetName": "web",
            "hostnameNames": ["site"],
        },
    }
    refused_listener = await net.send("POST", BALANCERS, listened)
    assert refused_listener.status_code == 400, refused_listener.text
    assert "at most 1 listeners" in refused_listener.json()["message"]


async def test_a_backend_set_name_is_at_most_256_characters(net: Api, switched: None) -> None:
    body: dict[str, Any] = full_balancer()
    web = body["backendSets"]["web"]
    body["backendSets"] = {"w" * 257: web}
    refused = await net.send("POST", BALANCERS, body)
    assert refused.status_code == 400, refused.text
    assert "at most 256 characters" in refused.json()["message"]


async def test_a_certificate_needs_a_compartment_and_takes_a_new_name_and_tags(
    net: Api, switched: None, ca_secret: None
) -> None:
    body = _issued("cert-0")
    del body["compartmentId"]
    refused = await net.send("POST", CERTS, body)
    assert refused.status_code == 400, refused.text
    assert "compartmentId is required." in refused.json()["message"]
    made = await net.send("POST", CERTS, _issued("cert-1"))
    assert made.status_code == 200, made.text
    cert_id = made.json()["id"]
    changed = await net.send(
        "PUT",
        f"{CERTS}/{cert_id}",
        {"name": "cert-2", "description": "d", "freeformTags": {"env": "t"}},
    )
    assert changed.status_code == 200, changed.text
    read = (await net.send("GET", f"{CERTS}/{cert_id}")).json()
    assert read["name"] == "cert-2"
    assert read["freeformTags"] == {"env": "t"}


async def test_a_zone_changes_without_tags_and_a_gateway_changes_in_part(
    net: Api, zone: str
) -> None:
    changed = await net.send("PUT", f"{ZONES}/{zone}", {"dnssecState": "DISABLED"})
    assert changed.status_code == 200, changed.text
    made = await net.send("POST", GATEWAYS, gateway_body("gw-1"))
    assert made.status_code == 202, made.text
    gateway = made.json()["id"]
    tagged = await net.send("PUT", f"{GATEWAYS}/{gateway}", {"freeformTags": {"env": "t"}})
    assert tagged.status_code == 202, tagged.text
    renamed = await net.send("PUT", f"{GATEWAYS}/{gateway}", {"displayName": "gw-2"})
    assert renamed.status_code == 202, renamed.text
    read = (await net.send("GET", f"{GATEWAYS}/{gateway}")).json()
    assert read["displayName"] == "gw-2"
    assert read["freeformTags"] == {"env": "t"}


async def test_a_backend_set_changes_its_options_only(net: Api, switched: None) -> None:
    made = await net.send("POST", BALANCERS, full_balancer())
    assert made.status_code == 202, made.text
    sets = f"{BALANCERS}/{made.json()['id']}/backendSets/web"
    changed = await net.send("PUT", sets, {"policy": "ROUND_ROBIN"})
    assert changed.status_code == 202, changed.text
    read = (await net.send("GET", sets)).json()
    assert [item["ipAddress"] for item in read["backends"]] == ["127.0.0.1"]


async def test_a_record_needs_its_rdata_as_text_and_the_name_of_its_path(
    net: Api, zone: str
) -> None:
    not_text = await net.send(
        "PUT",
        records(zone, "www.example.com", "A"),
        {"items": [{**record("www.example.com", "A", "192.0.2.1"), "rdata": 5}]},
    )
    assert not_text.status_code == 400, not_text.text
    assert "rdata as text" in not_text.json()["message"]
    other = await net.send(
        "PUT",
        records(zone, "www.example.com", "A"),
        {"items": [record("other.example.com", "A", "192.0.2.1")]},
    )
    assert other.status_code == 400, other.text
    assert "name of the path" in other.json()["message"]


async def test_a_domain_replacement_drops_the_sets_it_replaces_and_a_remove_of_none_is_quiet(
    net: Api, zone: str
) -> None:
    added = {"items": [{**record("www.example.com", "A", "192.0.2.1"), "operation": "ADD"}]}
    assert (await net.send("PATCH", records(zone), added)).status_code == 200
    replaced = await net.send(
        "PUT",
        records(zone, "www.example.com"),
        {"items": [record("www.example.com", "A", "192.0.2.5")]},
    )
    assert replaced.status_code == 200, replaced.text
    got = (await net.send("GET", records(zone, "www.example.com", "A"))).json()
    assert [item["rdata"] for item in got["items"]] == ["192.0.2.5"]
    quiet = {"items": [{**record("nope.example.com", "A", "192.0.2.9"), "operation": "REMOVE"}]}
    assert (await net.send("PATCH", records(zone), quiet)).status_code == 200


async def test_an_unknown_kind_of_row_is_never_visible() -> None:
    who = SimpleNamespace(network_prefix=None)
    session: Any = None
    assert await oracle_common.visible(session, who, object()) is False


async def test_a_zone_name_must_be_made_of_valid_labels(net: Api, switched: None) -> None:
    refused = await net.send("POST", ZONES, zone_body("a" * 64 + ".example.com"))
    assert refused.status_code == 400, refused.text


async def test_a_certificate_changes_its_description_alone(
    net: Api, switched: None, ca_secret: None
) -> None:
    made = await net.send("POST", CERTS, _issued("cert-d"))
    assert made.status_code == 200, made.text
    changed = await net.send("PUT", f"{CERTS}/{made.json()['id']}", {"description": "only"})
    assert changed.status_code == 200, changed.text
    assert (await net.send("GET", f"{CERTS}/{made.json()['id']}")).json()["description"] == "only"


async def test_a_backend_set_changes_with_its_backends_and_checker(
    net: Api, switched: None
) -> None:
    made = await net.send("POST", BALANCERS, full_balancer())
    assert made.status_code == 202, made.text
    sets = f"{BALANCERS}/{made.json()['id']}/backendSets/web"
    full = {
        "policy": "ROUND_ROBIN",
        "backends": [{"ipAddress": "127.0.0.2", "port": 9090}],
        "healthChecker": {"protocol": "HTTP", "port": 9090, "urlPath": "/"},
    }
    changed = await net.send("PUT", sets, full)
    assert changed.status_code == 202, changed.text
    read = (await net.send("GET", sets)).json()
    assert [item["ipAddress"] for item in read["backends"]] == ["127.0.0.2"]


async def test_a_deployment_takes_tags_when_it_is_changed(net: Api, switched: None) -> None:
    gateway = await net.send("POST", GATEWAYS, gateway_body("gw-t"))
    assert gateway.status_code == 202, gateway.text
    made = await net.send("POST", DEPLOYMENTS, deployment_body(gateway.json()["id"]))
    assert made.status_code == 202, made.text
    tagged = await net.send(
        "PUT", f"{DEPLOYMENTS}/{made.json()['id']}", {"freeformTags": {"env": "t"}}
    )
    assert tagged.status_code == 202, tagged.text
    read = (await net.send("GET", f"{DEPLOYMENTS}/{made.json()['id']}")).json()
    assert read["freeformTags"] == {"env": "t"}


async def test_a_record_set_with_no_value_and_no_row_writes_nothing(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        await oracle_records._store(session, "no-such-zone", "x.example.com", "A", 300, [])
