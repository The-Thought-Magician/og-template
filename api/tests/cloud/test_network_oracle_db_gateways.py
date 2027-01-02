"""The Oracle API Gateway gateways and the work request of each change, through the HTTP door and
the
database, and the rules of the door itself: a signature, an unknown address, a wrong method, a
repeated parameter, a page size out of range, sorting, a switched-off service and an operation that
is not built. Every refusal has a test. No cloud is called and no port is opened."""

from typing import Any

import pytest

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    DEPLOYMENTS,
    GATEWAYS,
    OTHER_COMPARTMENT,
    WORK,
    deployment_body,
    gateway_body,
    narrow,
    net,
    other_net,
    switched,
    switched_off,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)


async def make_gateway(api: Api, name: str = "gw-1") -> dict[str, object]:
    made = await api.send("POST", GATEWAYS, gateway_body(name))
    assert made.status_code == 202
    return made.json()


async def test_a_call_needs_a_signature(net: Api, switched: None) -> None:
    response = await net.send("GET", GATEWAYS, sign=False)
    assert response.status_code == 401
    assert response.json()["code"] == "NotAuthenticated"


async def test_an_address_oracle_does_not_have_is_not_found(net: Api, switched: None) -> None:
    response = await net.send("GET", "/20180115/nothing")
    assert response.status_code == 404
    assert response.json()["code"] == "NotFound"
    assert "opc-request-id" in response.headers


async def test_a_known_address_with_another_method_is_405(net: Api, switched: None) -> None:
    response = await net.send("PATCH", GATEWAYS, {})
    assert response.status_code == 405
    assert response.json()["code"] == "MethodNotAllowed"


async def test_a_refused_operation_names_itself(net: Api, switched: None) -> None:
    response = await net.send("GET", "/20180115/views")
    assert response.status_code == 400
    assert "Views is not built in this server." in response.json()["message"]


async def test_a_repeated_query_parameter_is_refused(net: Api, switched: None) -> None:
    response = await net.send("GET", GATEWAYS, query="limit=1&limit=2")
    assert response.status_code == 400
    assert "repeated" in response.json()["message"]


@pytest.mark.parametrize("value", ["0", "1001", "many"])
async def test_a_page_size_out_of_range_is_refused(net: Api, switched: None, value: str) -> None:
    response = await net.send("GET", GATEWAYS, query=f"limit={value}")
    assert response.status_code == 400


async def test_sorting_is_refused_not_ignored(net: Api, switched: None) -> None:
    response = await net.send("GET", GATEWAYS, query="sortBy=displayName")
    assert response.status_code == 400
    assert "Sorting is not built in this server." in response.json()["message"]


async def test_a_switched_off_service_names_the_variable(net: Api, switched_off: None) -> None:
    response = await net.send("GET", GATEWAYS)
    assert response.status_code == 400
    assert "ORACLE_NETWORK_GATEWAYS_ENABLED=true" in response.json()["message"]


async def test_a_gateway_is_made_with_a_work_request(net: Api, switched: None) -> None:
    made = await net.send("POST", GATEWAYS, gateway_body())
    assert made.status_code == 202
    doc = made.json()
    assert doc["id"].startswith("ocid1.apigateway.oc1..")
    assert doc["hostname"].endswith(".local")
    assert doc["lifecycleState"] == "ACTIVE"
    assert doc["locks"] == []
    assert made.headers["opc-work-request-id"].startswith("ocid1.networkworkrequest.oc1..")


async def test_a_gateway_is_read_listed_and_filtered(net: Api, switched: None) -> None:
    first = await make_gateway(net, "gw-1")
    second = await make_gateway(net, "gw-2")
    got = await net.send("GET", f"{GATEWAYS}/{first['id']}")
    assert got.status_code == 200
    assert got.json()["displayName"] == "gw-1"
    listed = await net.send("GET", GATEWAYS)
    assert {item["id"] for item in listed.json()["items"]} == {first["id"], second["id"]}
    named = await net.send("GET", GATEWAYS, query="displayName=gw-2")
    assert [item["id"] for item in named.json()["items"]] == [second["id"]]
    assert (await net.send("GET", GATEWAYS, query="lifecycleState=DELETED")).json()["items"] == []
    elsewhere = await net.send("GET", GATEWAYS, query=f"compartmentId={OTHER_COMPARTMENT}")
    assert elsewhere.json()["items"] == []


async def test_gateways_are_listed_in_pages(net: Api, switched: None) -> None:
    for name in ("gw-1", "gw-2", "gw-3"):
        await make_gateway(net, name)
    first = await net.send("GET", GATEWAYS, query="limit=2")
    assert len(first.json()["items"]) == 2
    token = first.headers["opc-next-page"]
    second = await net.send("GET", GATEWAYS, query=f"limit=2&page={token}")
    assert len(second.json()["items"]) == 1
    assert "opc-next-page" not in second.headers
    seen = {item["id"] for item in first.json()["items"]} | {
        item["id"] for item in second.json()["items"]
    }
    assert len(seen) == 3


async def test_a_gateway_is_renamed_and_tagged(net: Api, switched: None) -> None:
    made = await make_gateway(net)
    changed = await net.send(
        "PUT",
        f"{GATEWAYS}/{made['id']}",
        {"displayName": "gw-renamed", "freeformTags": {"team": "a"}},
    )
    assert changed.status_code == 202
    assert changed.json()["displayName"] == "gw-renamed"
    got = await net.send("GET", f"{GATEWAYS}/{made['id']}")
    assert got.json()["freeformTags"] == {"team": "a"}


@pytest.mark.parametrize(
    "extra",
    [
        {"subnetId": "ocid1.subnet.oc1..s"},
        {"certificateId": "ocid1.certificate.oc1..c"},
        {"locks": [{"type": "FULL"}]},
        {"caBundles": [{"caBundleId": "ocid1.cabundle.oc1..b"}]},
        {"responseCacheDetails": {"type": "NONE"}},
        {"ipv4AddressConfiguration": {"isIpv4Enabled": True}},
    ],
)
async def test_a_gateway_option_is_refused_not_ignored(
    net: Api, switched: None, extra: dict[str, Any]
) -> None:
    response = await net.send("POST", GATEWAYS, gateway_body(**extra))
    assert response.status_code == 400
    assert "not built in this server" in response.json()["message"]
    listed = await net.send("GET", GATEWAYS)
    assert listed.json()["items"] == []


async def test_a_gateway_update_refuses_a_subnet(net: Api, switched: None) -> None:
    made = await make_gateway(net)
    response = await net.send(
        "PUT", f"{GATEWAYS}/{made['id']}", {"subnetId": "ocid1.subnet.oc1..s"}
    )
    assert response.status_code == 400
    assert "not built in this server" in response.json()["message"]


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"compartmentId": "ocid1.compartment.oc1..c"}, "A displayName is needed."),
        (gateway_body("gw 1"), "must start with a letter or a digit"),
        ({"displayName": "gw-1"}, "compartmentId is required."),
        (gateway_body(compartmentId=7), "compartmentId must be a string."),
        (gateway_body(endpointType="OPEN"), "must be PUBLIC or PRIVATE."),
    ],
)
async def test_a_bad_gateway_is_refused_with_its_reason(
    net: Api, switched: None, body: dict[str, object], sentence: str
) -> None:
    response = await net.send("POST", GATEWAYS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_gateway_with_a_deployment_is_not_deleted(net: Api, switched: None) -> None:
    made = await make_gateway(net)
    deployment = await net.send("POST", DEPLOYMENTS, deployment_body(str(made["id"])))
    assert deployment.status_code == 202
    refused = await net.send("DELETE", f"{GATEWAYS}/{made['id']}")
    assert refused.status_code == 409
    assert "delete them first" in refused.json()["message"]
    dep_id = deployment.json()["id"]
    assert (await net.send("DELETE", f"{DEPLOYMENTS}/{dep_id}")).status_code == 202
    gone = await net.send("DELETE", f"{GATEWAYS}/{made['id']}")
    assert gone.status_code == 202
    assert (await net.send("GET", f"{GATEWAYS}/{made['id']}")).status_code == 404


async def test_a_gateway_moves_to_another_compartment(net: Api, switched: None) -> None:
    made = await make_gateway(net)
    moved = await net.send(
        "POST",
        f"{GATEWAYS}/{made['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMPARTMENT},
    )
    assert moved.status_code == 202
    got = await net.send("GET", f"{GATEWAYS}/{made['id']}")
    assert got.json()["compartmentId"] == OTHER_COMPARTMENT
    missing = await net.send("POST", f"{GATEWAYS}/{made['id']}/actions/changeCompartment", {})
    assert missing.status_code == 400


@pytest.mark.parametrize("action", ["addLock", "removeLock"])
async def test_gateway_locks_are_refused_by_name(net: Api, switched: None, action: str) -> None:
    made = await make_gateway(net)
    response = await net.send("POST", f"{GATEWAYS}/{made['id']}/actions/{action}", {"type": "FULL"})
    assert response.status_code == 400
    assert "Resource locks is not built in this server." in response.json()["message"]


async def test_an_unknown_gateway_is_not_found(net: Api, switched: None) -> None:
    response = await net.send("GET", f"{GATEWAYS}/ocid1.apigateway.oc1..none")
    assert response.status_code == 404
    assert response.json()["code"] == "NotAuthorizedOrNotFound"


async def test_a_narrow_key_makes_only_names_with_its_prefix(
    narrow: Api, net: Api, switched: None
) -> None:
    refused = await narrow.send("POST", GATEWAYS, gateway_body("other-gw"))
    assert refused.status_code == 404
    made = await narrow.send("POST", GATEWAYS, gateway_body("app-gw"))
    assert made.status_code == 202


async def test_a_narrow_key_sees_only_its_own_gateways(
    narrow: Api, net: Api, switched: None
) -> None:
    hidden = await make_gateway(net, "gw-1")
    shown = await make_gateway(narrow, "app-1")
    assert (await narrow.send("GET", f"{GATEWAYS}/{hidden['id']}")).status_code == 404
    listed = await narrow.send("GET", GATEWAYS)
    assert [item["id"] for item in listed.json()["items"]] == [shown["id"]]
    assert len((await net.send("GET", GATEWAYS)).json()["items"]) == 2


async def test_a_narrow_key_cannot_rename_a_gateway_out_of_its_prefix(
    narrow: Api, switched: None
) -> None:
    made = await make_gateway(narrow, "app-gw")
    refused = await narrow.send("PUT", f"{GATEWAYS}/{made['id']}", {"displayName": "zz"})
    assert refused.status_code == 404
    kept = await narrow.send("GET", f"{GATEWAYS}/{made['id']}")
    assert kept.json()["displayName"] == "app-gw"


async def test_another_tenancy_does_not_see_a_gateway(
    net: Api, other_net: Api, switched: None
) -> None:
    made = await make_gateway(net)
    assert (await other_net.send("GET", f"{GATEWAYS}/{made['id']}")).status_code == 404
    assert (await other_net.send("GET", GATEWAYS)).json()["items"] == []
    assert (await other_net.send("DELETE", f"{GATEWAYS}/{made['id']}")).status_code == 404


async def test_a_change_leaves_a_finished_work_request(net: Api, switched: None) -> None:
    made = await net.send("POST", GATEWAYS, gateway_body())
    work_id = made.headers["opc-work-request-id"]
    state = (await net.send("GET", f"{WORK}/{work_id}")).json()
    assert state["status"] == "SUCCEEDED"
    assert state["operationType"] == "CREATE_GATEWAY"
    assert state["percentComplete"] == 100.0
    assert state["resources"] == [
        {"entityType": "gateway", "identifier": made.json()["id"], "actionType": "UPDATED"}
    ]
    assert state["logCount"] == 0


async def test_a_work_request_has_empty_logs_and_errors(net: Api, switched: None) -> None:
    made = await net.send("POST", GATEWAYS, gateway_body())
    work_id = made.headers["opc-work-request-id"]
    logs = await net.send("GET", f"{WORK}/{work_id}/logs")
    assert logs.status_code == 200
    assert logs.json() == []
    errors = await net.send("GET", f"{WORK}/{work_id}/errors")
    assert errors.status_code == 200
    assert errors.json() == []


async def test_work_requests_are_listed_and_filtered_by_resource(net: Api, switched: None) -> None:
    first = await make_gateway(net, "gw-1")
    await make_gateway(net, "gw-2")
    listed = await net.send("GET", WORK)
    assert len(listed.json()) == 2
    one = await net.send("GET", WORK, query=f"resourceId={first['id']}")
    assert [item["resources"][0]["identifier"] for item in one.json()] == [first["id"]]


async def test_a_finished_work_request_cannot_be_cancelled(net: Api, switched: None) -> None:
    made = await net.send("POST", GATEWAYS, gateway_body())
    work_id = made.headers["opc-work-request-id"]
    response = await net.send("DELETE", f"{WORK}/{work_id}")
    assert response.status_code == 409
    assert "cannot be cancelled" in response.json()["message"]


async def test_an_unknown_work_request_is_not_found(net: Api, switched: None) -> None:
    response = await net.send("GET", f"{WORK}/ocid1.networkworkrequest.oc1..none")
    assert response.status_code == 404


async def test_a_narrow_key_cannot_see_work_requests(narrow: Api, net: Api, switched: None) -> None:
    made = await net.send("POST", GATEWAYS, gateway_body())
    work_id = made.headers["opc-work-request-id"]
    assert (await narrow.send("GET", f"{WORK}/{work_id}")).status_code == 404
    assert (await narrow.send("GET", f"{WORK}/{work_id}/logs")).status_code == 404
    assert (await narrow.send("DELETE", f"{WORK}/{work_id}")).status_code == 404
    assert (await narrow.send("GET", WORK)).json() == []
