"""The deployments of an API Gateway through the HTTP door and the database: each change, each
refusal of the specification, the path prefix rules, and the routes the proxy is given from the
rows.
No cloud is called, no port is opened, and the proxy is read, not run."""

from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.network import oracle_proxy, proxy

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    DEPLOYMENTS,
    GATEWAYS,
    OTHER_COMPARTMENT,
    deployment_body,
    gateway_body,
    http_route,
    narrow,
    net,
    stock_route,
    switched,
    switched_public,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)


async def make_gateway(api: Api) -> str:
    made = await api.send("POST", GATEWAYS, gateway_body())
    assert made.status_code == 202
    return str(made.json()["id"])


async def make_deployment(
    api: Api, gateway: str, name: str = "dep-1", prefix: str = "/v1"
) -> dict[str, Any]:
    made = await api.send("POST", DEPLOYMENTS, deployment_body(gateway, name, prefix))
    assert made.status_code == 202
    return made.json()


async def test_a_deployment_is_made_with_its_routes_and_endpoint(net: Api, switched: None) -> None:
    gateway = await make_gateway(net)
    doc = await make_deployment(net, gateway)
    assert doc["id"].startswith("ocid1.apideployment.oc1..")
    assert doc["gatewayId"] == gateway
    assert doc["pathPrefix"] == "/v1"
    assert doc["endpoint"].startswith("http://127.0.0.1:")
    assert doc["endpoint"].endswith(f"/gateway/{gateway}/{doc['id']}/v1")
    assert doc["specification"]["routes"] == [
        {
            "path": "/health",
            "methods": ["GET"],
            "backend": {
                "type": "STOCK_RESPONSE_BACKEND",
                "status": 200,
                "body": "ok",
                "contentType": "text/plain",
            },
        }
    ]


async def test_a_missing_prefix_is_the_root_and_the_endpoint_has_no_tail(
    net: Api, switched: None
) -> None:
    gateway = await make_gateway(net)
    body = deployment_body(gateway)
    del body["pathPrefix"]
    made = await net.send("POST", DEPLOYMENTS, body)
    assert made.status_code == 202
    doc = made.json()
    assert doc["pathPrefix"] == "/"
    assert doc["endpoint"].endswith(f"/gateway/{gateway}/{doc['id']}")


async def test_a_deployment_is_read_and_listed_by_its_gateway(net: Api, switched: None) -> None:
    first = await make_gateway(net)
    second = await make_gateway(net)
    doc = await make_deployment(net, first)
    other = await make_deployment(net, second, name="dep-2", prefix="/v2")
    got = await net.send("GET", f"{DEPLOYMENTS}/{doc['id']}")
    assert got.json()["displayName"] == "dep-1"
    listed = await net.send("GET", DEPLOYMENTS, query=f"gatewayId={first}")
    assert [item["id"] for item in listed.json()] == [doc["id"]]
    everything = await net.send("GET", DEPLOYMENTS)
    assert {item["id"] for item in everything.json()} == {doc["id"], other["id"]}


async def test_a_deployment_takes_a_new_specification_and_name(net: Api, switched: None) -> None:
    gateway = await make_gateway(net)
    doc = await make_deployment(net, gateway)
    spec = {"routes": [stock_route("/ping", 204, "")]}
    changed = await net.send(
        "PUT", f"{DEPLOYMENTS}/{doc['id']}", {"displayName": "dep-new", "specification": spec}
    )
    assert changed.status_code == 202
    got = (await net.send("GET", f"{DEPLOYMENTS}/{doc['id']}")).json()
    assert got["displayName"] == "dep-new"
    assert got["specification"]["routes"][0]["path"] == "/ping"
    assert got["specification"]["routes"][0]["backend"]["status"] == 204


async def test_a_deployment_is_deleted_and_moved(net: Api, switched: None) -> None:
    gateway = await make_gateway(net)
    doc = await make_deployment(net, gateway)
    moved = await net.send(
        "POST",
        f"{DEPLOYMENTS}/{doc['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMPARTMENT},
    )
    assert moved.status_code == 202
    got = (await net.send("GET", f"{DEPLOYMENTS}/{doc['id']}")).json()
    assert got["compartmentId"] == OTHER_COMPARTMENT
    assert (await net.send("DELETE", f"{DEPLOYMENTS}/{doc['id']}")).status_code == 202
    assert (await net.send("GET", f"{DEPLOYMENTS}/{doc['id']}")).status_code == 404


@pytest.mark.parametrize("action", ["addLock", "removeLock"])
async def test_deployment_locks_are_refused_by_name(net: Api, switched: None, action: str) -> None:
    doc = await make_deployment(net, await make_gateway(net))
    response = await net.send("POST", f"{DEPLOYMENTS}/{doc['id']}/actions/{action}", {})
    assert response.status_code == 400
    assert "Resource locks is not built in this server." in response.json()["message"]


GW = "GW"  # replaced by a real gateway of the test
ROUTES = {"routes": [stock_route()]}


@pytest.mark.parametrize(
    ("fields", "sentence"),
    [
        (
            {"displayName": "dep-1", "compartmentId": "ocid1.c.oc1..x", "specification": ROUTES},
            "gatewayId is required.",
        ),
        (
            {"displayName": "dep-1", "gatewayId": GW, "specification": ROUTES},
            "compartmentId is required.",
        ),
        (
            {"gatewayId": GW, "compartmentId": "ocid1.c.oc1..x", "specification": ROUTES},
            "A displayName is needed.",
        ),
        (
            {
                "displayName": "dep-1",
                "gatewayId": GW,
                "compartmentId": "ocid1.c.oc1..x",
                "pathPrefix": "v1",
                "specification": ROUTES,
            },
            "The pathPrefix must be",
        ),
        (
            {
                "displayName": "dep-1",
                "gatewayId": GW,
                "compartmentId": "ocid1.c.oc1..x",
                "pathPrefix": "/a/../b",
                "specification": ROUTES,
            },
            "The pathPrefix must be",
        ),
        (
            {
                "displayName": "dep-1",
                "gatewayId": GW,
                "compartmentId": "ocid1.c.oc1..x",
                "locks": [{"type": "FULL"}],
                "specification": ROUTES,
            },
            "Resource locks is not built",
        ),
    ],
)
async def test_a_bad_deployment_is_refused_with_its_reason(
    net: Api, switched: None, fields: dict[str, object], sentence: str
) -> None:
    body = {
        key: (await make_gateway(net) if value == GW else value) for key, value in fields.items()
    }
    response = await net.send("POST", DEPLOYMENTS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_deployment_of_an_unknown_gateway_is_not_found(net: Api, switched: None) -> None:
    response = await net.send("POST", DEPLOYMENTS, deployment_body("ocid1.apigateway.oc1..none"))
    assert response.status_code == 404


async def test_two_deployments_cannot_share_a_prefix(net: Api, switched: None) -> None:
    gateway = await make_gateway(net)
    await make_deployment(net, gateway, prefix="/v1/")
    again = await net.send("POST", DEPLOYMENTS, deployment_body(gateway, "dep-2", "/v1"))
    assert again.status_code == 409
    assert "path prefix" in again.json()["message"]
    other = await net.send("POST", DEPLOYMENTS, deployment_body(gateway, "dep-3", "/v2"))
    assert other.status_code == 202


@pytest.mark.parametrize(
    ("spec", "sentence"),
    [
        ("routes", "The specification must be an object."),
        (
            {"requestPolicies": {"authentication": {}}, "routes": [stock_route()]},
            "Gateway policies (authentication, rate limits, CORS, logs and caches)",
        ),
        ({"routes": []}, "A deployment needs routes, at most 1000."),
        ({"routes": [stock_route("/a")] * 1001}, "A deployment needs routes, at most 1000."),
        ({"routes": ["health"]}, "Each route must be an object."),
        ({"routes": [{**stock_route(), "path": "health"}]}, "A route path must start with /"),
        ({"routes": [{**stock_route(), "path": "/a/../b"}]}, "A route path must start with /"),
        ({"routes": [{**stock_route(), "methods": []}]}, "A route needs at least one method."),
        ({"routes": [{**stock_route(), "methods": ["FETCH"]}]}, "A route method must be GET"),
        ({"routes": [{"path": "/a", "methods": ["GET"]}]}, "A route needs a backend."),
        (
            {"routes": [{**stock_route(), "backend": {"type": "WHAT"}}]},
            "The backend type must be HTTP_BACKEND or STOCK_RESPONSE_BACKEND.",
        ),
        (
            {
                "routes": [
                    {
                        **stock_route(),
                        "backend": {"type": "ORACLE_FUNCTIONS_BACKEND", "functionId": "f"},
                    }
                ]
            },
            "Oracle Functions backends is not built",
        ),
        (
            {"routes": [{**stock_route(), "requestPolicies": {}, "responsePolicies": {"x": 1}}]},
            "Route policies (authorization, validations, transformations and caches)",
        ),
        (
            {"routes": [{**http_route(), "backend": {"type": "HTTP_BACKEND"}}]},
            "An HTTP backend needs a url.",
        ),
        (
            {
                "routes": [
                    {
                        **http_route(),
                        "backend": {
                            "type": "HTTP_BACKEND",
                            "url": "http://127.0.0.1:9",
                            "connectTimeoutInSeconds": 5,
                        },
                    }
                ]
            },
            "Backend timeouts and TLS options is not built",
        ),
        ({"routes": [stock_route(status=42)]}, "A stock response needs a status from 100 to 599."),
        ({"routes": [stock_route(status=True)]}, "A stock response needs a status"),
        ({"routes": [stock_route(body="x" * (1024 * 1024 + 1))]}, "at most 1 MiB"),
        (
            {
                "routes": [
                    {
                        **stock_route(),
                        "backend": {
                            "type": "STOCK_RESPONSE_BACKEND",
                            "status": 200,
                            "headers": [{"name": "X-Foo", "value": "1"}],
                        },
                    }
                ]
            },
            "Response headers other than Content-Type",
        ),
    ],
)
async def test_a_bad_specification_is_refused_with_its_reason(
    net: Api, switched: None, spec: object, sentence: str
) -> None:
    gateway = await make_gateway(net)
    body = deployment_body(gateway)
    body["specification"] = spec
    response = await net.send("POST", DEPLOYMENTS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_deployment_cannot_call_a_private_address_on_a_public_server(
    net: Api, switched_public: None
) -> None:
    gateway = await make_gateway(net)
    body = deployment_body(gateway, "dep-1", "/v1", http_route(url="https://10.0.0.5/x"))
    response = await net.send("POST", DEPLOYMENTS, body)
    assert response.status_code == 400
    plain = deployment_body(gateway, "dep-2", "/v2", http_route(url="http://127.0.0.1:9000"))
    assert (await net.send("POST", DEPLOYMENTS, plain)).status_code == 400


async def test_an_update_with_a_bad_specification_changes_nothing(net: Api, switched: None) -> None:
    doc = await make_deployment(net, await make_gateway(net))
    response = await net.send(
        "PUT", f"{DEPLOYMENTS}/{doc['id']}", {"specification": {"routes": []}}
    )
    assert response.status_code == 400
    got = (await net.send("GET", f"{DEPLOYMENTS}/{doc['id']}")).json()
    assert got["specification"]["routes"][0]["path"] == "/health"


async def test_a_narrow_key_cannot_deploy_to_another_name(
    narrow: Api, net: Api, switched: None
) -> None:
    gateway = await make_gateway(net)
    refused = await narrow.send("POST", DEPLOYMENTS, deployment_body(gateway))
    assert refused.status_code == 404
    doc = await make_deployment(net, gateway)
    assert (await narrow.send("GET", f"{DEPLOYMENTS}/{doc['id']}")).status_code == 404
    assert (await narrow.send("DELETE", f"{DEPLOYMENTS}/{doc['id']}")).status_code == 404


async def test_the_proxy_routes_come_from_the_rows_most_literal_first(
    net: Api, switched: None, oracle_app: FastAPI
) -> None:
    gateway = await make_gateway(net)
    routes = (http_route("/pets/{id}", "http://127.0.0.1:9000"), stock_route("/pets/special"))
    made = await net.send("POST", DEPLOYMENTS, deployment_body(gateway, "dep-1", "/v1", *routes))
    assert made.status_code == 202
    doc = made.json()
    async with oracle_app.state.sessions.begin() as session:
        config = await oracle_proxy.config(session)
    key = f"{gateway}/{doc['id']}"
    found = config.gateways[key]
    assert [route.template for route in found] == ["/v1/pets/special", "/v1/pets/{id}"]
    assert found[1].action == proxy.Forward(targets=("http://127.0.0.1:9000",))
    assert isinstance(found[0].action, proxy.Fixed)
    assert found[0].action.status == 200


async def test_the_proxy_routing_follows_an_update_and_a_delete(
    net: Api, switched: None, oracle_app: FastAPI
) -> None:
    gateway = await make_gateway(net)
    doc = await make_deployment(net, gateway)
    await net.send(
        "PUT",
        f"{DEPLOYMENTS}/{doc['id']}",
        {"specification": {"routes": [stock_route("/ping")]}},
    )
    async with oracle_app.state.sessions.begin() as session:
        config = await oracle_proxy.config(session)
    assert [route.template for route in config.gateways[f"{gateway}/{doc['id']}"]] == ["/v1/ping"]
    await net.send("DELETE", f"{DEPLOYMENTS}/{doc['id']}")
    async with oracle_app.state.sessions.begin() as session:
        config = await oracle_proxy.config(session)
    assert f"{gateway}/{doc['id']}" not in config.gateways
