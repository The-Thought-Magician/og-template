"""The Oracle network calls through a whole server: the signature, the switches, a gateway and its
deployment served by the proxy, a zone with its records, a certificate imported with its key, and
the refusals by name. They need the database and the server's claim of these addresses,
and they run at the end of the whole list, not before."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.network import proxy
from app.cloud.network.settings_oracle import oracle_network_settings

from .secrets_support import rsa_pair, store_key
from .test_network_oracle_units import _cert_pem, _key, _key_pem
from .topics_oracle_support import COMPARTMENT, KEY, Api, oracle_app, signed  # noqa: F401

GATEWAYS = "/20190501/gateways"
DEPLOYMENTS = "/20190501/deployments"
ZONES = "/20180115/zones"
CERTS = "/20210224/certificates"
FLAGS = (
    "ORACLE_NETWORK_GATEWAYS_ENABLED",
    "ORACLE_NETWORK_DNS_ENABLED",
    "ORACLE_NETWORK_CERTIFICATES_ENABLED",
    "ORACLE_NETWORK_BALANCERS_ENABLED",
    "ORACLE_NETWORK_LOCAL_TARGETS",
)


@pytest.fixture
async def api(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key that may use every network name: its network prefix is empty."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id=KEY,
        cloud="oracle",
        public_key=public,
        queue_prefix="",
        group_prefix="",
        network_prefix="",
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, KEY)


@pytest.fixture
def switched(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in FLAGS:
        monkeypatch.setenv(name, "true")
    oracle_network_settings.cache_clear()
    yield
    oracle_network_settings.cache_clear()


@pytest.fixture
def switched_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)
    oracle_network_settings.cache_clear()
    yield
    oracle_network_settings.cache_clear()


def gateway_body(name: str = "gw-1") -> dict[str, object]:
    return {"displayName": name, "compartmentId": COMPARTMENT, "endpointType": "PUBLIC"}


async def test_a_network_call_needs_a_signature(api: Api, switched: None) -> None:
    response = await api.send("GET", GATEWAYS, sign=False)
    assert response.status_code == 401
    assert response.json()["code"] == "NotAuthenticated"


async def test_a_switched_off_service_names_the_variable(api: Api, switched_off: None) -> None:
    response = await api.send("POST", GATEWAYS, gateway_body())
    assert response.status_code == 400
    assert "ORACLE_NETWORK_GATEWAYS_ENABLED=true" in response.json()["message"]


async def test_a_gateway_is_made_read_and_listed(api: Api, switched: None) -> None:
    made = await api.send("POST", GATEWAYS, gateway_body())
    assert made.status_code == 202
    gateway = made.json()
    assert gateway["hostname"].endswith(".local")
    got = await api.send("GET", f"{GATEWAYS}/{gateway['id']}")
    assert got.json()["displayName"] == "gw-1"
    listed = await api.send("GET", GATEWAYS)
    assert [item["id"] for item in listed.json()["items"]] == [gateway["id"]]
    work = made.headers["opc-work-request-id"]
    state = await api.send("GET", f"/20190501/workRequests/{work}")
    assert state.json()["status"] == "SUCCEEDED"


async def test_a_refused_field_is_refused_and_not_ignored(api: Api, switched: None) -> None:
    body = {**gateway_body(), "subnetId": "ocid1.subnet.oc1..s"}
    response = await api.send("POST", GATEWAYS, body)
    assert response.status_code == 400
    assert "not built in this server" in response.json()["message"]


async def test_a_deployment_is_served_by_the_proxy(api: Api, switched: None) -> None:
    gateway = (await api.send("POST", GATEWAYS, gateway_body())).json()
    deployment = {
        "displayName": "dep-1",
        "compartmentId": COMPARTMENT,
        "gatewayId": gateway["id"],
        "pathPrefix": "/v1",
        "specification": {
            "routes": [
                {
                    "path": "/health",
                    "methods": ["GET"],
                    "backend": {
                        "type": "STOCK_RESPONSE_BACKEND",
                        "status": 200,
                        "body": "ok",
                        "headers": [{"name": "Content-Type", "value": "text/plain"}],
                    },
                }
            ]
        },
    }
    made = await api.send("POST", DEPLOYMENTS, deployment)
    assert made.status_code == 202
    transport = httpx.ASGITransport(proxy.asgi(True))  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        answer = await client.get(f"/gateway/{gateway['id']}/{made.json()['id']}/v1/health")
    assert answer.status_code == 200
    assert answer.text == "ok"


async def test_a_zone_takes_records_and_refuses_a_prohibited_one(api: Api, switched: None) -> None:
    made = await api.send("POST", ZONES, {"name": "example.com", "compartmentId": COMPARTMENT})
    assert made.status_code == 201
    add = {"domain": "www.example.com", "rtype": "A", "rdata": "192.0.2.1", "ttl": 300}
    patched = await api.send(
        "PATCH", f"{ZONES}/example.com/records", {"items": [{**add, "operation": "ADD"}]}
    )
    assert patched.status_code == 200
    got = await api.send("GET", f"{ZONES}/example.com/records/www.example.com/A")
    assert got.json()["items"][0]["rdata"] == "192.0.2.1"
    refused = await api.send(
        "PATCH", f"{ZONES}/example.com/records", {"items": [{**add, "operation": "PROHIBIT"}]}
    )
    assert refused.status_code == 409


async def test_an_imported_certificate_does_not_send_its_key_back(api: Api, switched: None) -> None:
    key = _key()
    body = {
        "name": "site",
        "compartmentId": COMPARTMENT,
        "certificateConfig": {
            "configType": "IMPORTED",
            "certificatePem": _cert_pem(key),
            "privateKeyPem": _key_pem(key),
        },
    }
    made = await api.send("POST", CERTS, body)
    assert made.status_code == 200
    assert "privateKeyPem" not in made.json()
    assert "PRIVATE KEY" not in made.text


async def test_a_certificate_authority_is_refused_by_name(api: Api, switched: None) -> None:
    response = await api.send("POST", "/20210224/certificateAuthorities", {"name": "ca"})
    assert response.status_code == 400
    assert "Certificate authorities is not built" in response.json()["message"]


async def test_an_address_oracle_does_not_have_is_not_found(api: Api, switched: None) -> None:
    response = await api.send("GET", "/20180115/nothing")
    assert response.status_code == 404
    assert response.json()["code"] == "NotFound"


async def test_a_view_is_refused_by_name(api: Api, switched: None) -> None:
    response = await api.send("GET", "/20180115/views")
    assert response.status_code == 400
    assert "Views is not built" in response.json()["message"]
