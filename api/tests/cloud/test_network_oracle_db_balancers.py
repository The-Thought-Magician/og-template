"""Load balancers, their listeners and their hostnames through the HTTP door and the database, with
the work request of each change, every refusal, and the listener routes that the proxy is given from
the rows. No cloud is called, no port is opened, and the proxy is read, not run."""

import pytest
from fastapi import FastAPI

from app.cloud.network import oracle_balancers as balancers
from app.cloud.network import oracle_proxy, proxy

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    BALANCER_WORK,
    BALANCERS,
    COMPARTMENT,
    OTHER_COMPARTMENT,
    balancer_body,
    full_balancer,
    narrow,
    net,
    other_net,
    switched,
    switched_off,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)


async def make_balancer(api: Api, body: dict[str, object] | None = None) -> dict[str, object]:
    made = await api.send("POST", BALANCERS, body or full_balancer())
    assert made.status_code == 202
    return made.json()


def under(balancer: dict[str, object], part: str) -> str:
    return f"{BALANCERS}/{balancer['id']}/{part}"


async def test_a_balancer_is_made_with_its_sets_hostnames_and_listeners(
    net: Api, switched: None
) -> None:
    made = await net.send("POST", BALANCERS, full_balancer())
    assert made.status_code == 202
    doc = made.json()
    assert doc["id"].startswith("ocid1.loadbalancer.oc1..")
    assert doc["dnsName"].endswith(".local")
    backend = doc["backendSets"]["web"]["backends"][0]
    assert backend["name"] == "127.0.0.1:8080"
    assert backend["weight"] == 1
    assert doc["hostnames"]["site"]["hostname"] == "www.example.com"
    assert doc["listeners"]["http"]["hostnameNames"] == ["site"]
    assert made.headers["opc-work-request-id"].startswith("ocid1.networkworkrequest.oc1..")


async def test_a_balancer_is_read_listed_and_filtered(net: Api, switched: None) -> None:
    made = await make_balancer(net, balancer_body("lb-1"))
    got = await net.send("GET", f"{BALANCERS}/{made['id']}")
    assert got.json()["displayName"] == "lb-1"
    listed = await net.send("GET", BALANCERS, query="displayName=lb-1")
    assert [item["id"] for item in listed.json()] == [made["id"]]
    assert (await net.send("GET", BALANCERS, query="lifecycleState=DELETED")).json() == []
    elsewhere = await net.send("GET", BALANCERS, query=f"compartmentId={OTHER_COMPARTMENT}")
    assert elsewhere.json() == []


async def test_a_balancer_is_renamed_but_not_to_a_taken_name(net: Api, switched: None) -> None:
    first = await make_balancer(net, balancer_body("lb-1"))
    await make_balancer(net, balancer_body("lb-2"))
    renamed = await net.send("PUT", f"{BALANCERS}/{first['id']}", {"displayName": "lb-3"})
    assert renamed.status_code == 202
    assert renamed.json()["displayName"] == "lb-3"
    taken = await net.send("PUT", f"{BALANCERS}/{first['id']}", {"displayName": "lb-2"})
    assert taken.status_code == 409
    assert "already exists" in taken.json()["message"]


async def test_a_balancer_moves_and_is_deleted(net: Api, switched: None) -> None:
    made = await make_balancer(net, balancer_body("lb-1"))
    moved = await net.send(
        "POST", under(made, "actions/changeCompartment"), {"compartmentId": OTHER_COMPARTMENT}
    )
    assert moved.status_code == 202
    got = await net.send("GET", f"{BALANCERS}/{made['id']}")
    assert got.json()["compartmentId"] == OTHER_COMPARTMENT
    assert (await net.send("DELETE", f"{BALANCERS}/{made['id']}")).status_code == 202
    assert (await net.send("GET", f"{BALANCERS}/{made['id']}")).status_code == 404


async def test_a_balancer_cannot_change_its_shape_or_protection(net: Api, switched: None) -> None:
    made = await make_balancer(net, balancer_body("lb-1"))
    shape = await net.send("PUT", under(made, "updateShape"), {"shapeName": "big"})
    assert shape.status_code == 400
    assert "Changing the shape of a load balancer is not built" in shape.json()["message"]
    protect = await net.send(
        "PUT", f"{BALANCERS}/{made['id']}", {"isDeleteProtectionEnabled": True}
    )
    assert protect.status_code == 400
    assert "Delete protection is not built" in protect.json()["message"]
    subnets = await net.send(
        "PUT", f"{BALANCERS}/{made['id']}", {"reservedIps": [{"id": "ocid1.ip.oc1..i"}]}
    )
    assert subnets.status_code == 400
    assert "not built in this server" in subnets.json()["message"]


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"compartmentId": COMPARTMENT, "shapeName": "flexible"}, "A displayName is needed."),
        ({"displayName": "lb-1", "shapeName": "flexible"}, "compartmentId is required."),
        ({"displayName": "lb-1", "compartmentId": COMPARTMENT}, "shapeName is required."),
        (balancer_body(reservedIps=[{"id": "ocid1.ip.oc1..i"}]), "not built in this server"),
        (
            balancer_body(isDeleteProtectionEnabled=True),
            "Delete protection and request ids is not built",
        ),
        (balancer_body(ipMode="IPV6"), "IPv6 balancers is not built"),
        (balancer_body(subnetIds="ocid1.subnet.oc1..s"), "subnetIds must be a list"),
        (balancer_body(hostnames=[]), "hostnames must be an object"),
        (balancer_body(listeners={"http": "x"}), "A listener must be an object."),
        (balancer_body(backendSets={"web": "x"}), "A backend set must be an object."),
    ],
)
async def test_a_bad_balancer_is_refused_with_its_reason(
    net: Api, switched: None, body: dict[str, object], sentence: str
) -> None:
    response = await net.send("POST", BALANCERS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]
    assert (await net.send("GET", BALANCERS)).json() == []


async def test_a_listener_must_name_a_set_and_a_hostname_of_its_balancer(
    net: Api, switched: None
) -> None:
    base = full_balancer()
    bad_set = {**base, "listeners": {"http": {"port": 80, "defaultBackendSetName": "nope"}}}
    assert (await net.send("POST", BALANCERS, bad_set)).status_code == 400
    listener = {"port": 80, "defaultBackendSetName": "web", "hostnameNames": ["nope"]}
    bad_host = {**base, "listeners": {"http": listener}}
    response = await net.send("POST", BALANCERS, bad_host)
    assert response.status_code == 400
    assert "There is no hostname named nope" in response.json()["message"]


@pytest.mark.parametrize(
    ("listener", "sentence"),
    [
        ({"port": 80, "defaultBackendSetName": ["web"]}, "must name a backend set"),
        ({"port": 80, "defaultBackendSetName": None}, "must name a backend set"),
        (
            {"port": 80, "defaultBackendSetName": "web", "protocol": "TCP"},
            "The TCP protocol is not built in this server.",
        ),
        ({"port": 0, "defaultBackendSetName": "web"}, "must be from 1 to 65535"),
        ({"port": 65536, "defaultBackendSetName": "web"}, "must be from 1 to 65535"),
        ({"port": True, "defaultBackendSetName": "web"}, "must be from 1 to 65535"),
        ({"port": "80", "defaultBackendSetName": "web"}, "must be from 1 to 65535"),
        ({"port": 80, "defaultBackendSetName": "web", "hostnameNames": "site"}, "must be a list"),
        (
            {"port": 80, "defaultBackendSetName": "web", "sslConfiguration": {"name": "x"}},
            "not built in this server",
        ),
        (
            {"port": 80, "defaultBackendSetName": "web", "ruleSetNames": ["r"]},
            "not built in this server",
        ),
    ],
)
async def test_a_bad_listener_is_refused_with_its_reason(
    net: Api, switched: None, listener: dict[str, object], sentence: str
) -> None:
    body = {**full_balancer(), "listeners": {"http": listener}}
    response = await net.send("POST", BALANCERS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


@pytest.mark.parametrize(
    ("hostname", "sentence"),
    [
        ("*.example.com", "without a wildcard"),
        ("Bad_Host.example.com", "plain domain name"),
        ("single", "plain domain name"),
        (7, "A hostname must be an object."),
    ],
)
async def test_a_bad_hostname_is_refused_with_its_reason(
    net: Api, switched: None, hostname: object, sentence: str
) -> None:
    body = {**full_balancer(), "hostnames": {"site": {"name": "site", "hostname": hostname}}}
    if isinstance(hostname, int):
        body["hostnames"] = {"site": hostname}
    response = await net.send("POST", BALANCERS, body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_listener_is_added_changed_and_removed(net: Api, switched: None) -> None:
    made = await make_balancer(net)
    added = await net.send(
        "POST",
        under(made, "listeners"),
        {"name": "spare", "port": 81, "defaultBackendSetName": "web"},
    )
    assert added.status_code == 202
    got = (await net.send("GET", f"{BALANCERS}/{made['id']}")).json()
    assert got["listeners"]["spare"]["port"] == 81
    assert got["listeners"]["spare"]["hostnameNames"] == []
    changed = await net.send(
        "PUT",
        under(made, "listeners/spare"),
        {"port": 8081, "defaultBackendSetName": "web"},
    )
    assert changed.status_code == 202
    got = (await net.send("GET", f"{BALANCERS}/{made['id']}")).json()
    assert got["listeners"]["spare"]["port"] == 8081
    removed = await net.send("DELETE", under(made, "listeners/spare"))
    assert removed.status_code == 202
    got = (await net.send("GET", f"{BALANCERS}/{made['id']}")).json()
    assert "spare" not in got["listeners"]


async def test_a_listener_is_refused_when_its_name_is_taken_or_unknown(
    net: Api, switched: None
) -> None:
    made = await make_balancer(net)
    again = await net.send(
        "POST",
        under(made, "listeners"),
        {"name": "http", "port": 81, "defaultBackendSetName": "web"},
    )
    assert again.status_code == 409
    missing = await net.send(
        "PUT", under(made, "listeners/nope"), {"port": 81, "defaultBackendSetName": "web"}
    )
    assert missing.status_code == 404
    gone = await net.send("DELETE", under(made, "listeners/nope"))
    assert gone.status_code == 404


async def test_a_listener_name_must_be_addressable(net: Api, switched: None) -> None:
    made = await make_balancer(net)
    response = await net.send(
        "POST",
        under(made, "listeners"),
        {"name": "a/b", "port": 81, "defaultBackendSetName": "web"},
    )
    assert response.status_code == 400
    assert "must start with a letter or a digit" in response.json()["message"]


async def test_a_balancer_holds_at_most_its_listener_limit(
    net: Api, switched: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(balancers, "MAX_LISTENERS", 1)
    made = await make_balancer(net)
    response = await net.send(
        "POST",
        under(made, "listeners"),
        {"name": "spare", "port": 81, "defaultBackendSetName": "web"},
    )
    assert response.status_code == 400
    assert "at most 1 listeners" in response.json()["message"]


async def test_a_hostname_is_made_read_changed_and_removed(net: Api, switched: None) -> None:
    made = await make_balancer(net)
    added = await net.send(
        "POST", under(made, "hostnames"), {"name": "api", "hostname": "api.example.com"}
    )
    assert added.status_code == 202
    got = await net.send("GET", under(made, "hostnames/api"))
    assert got.json() == {"name": "api", "hostname": "api.example.com"}
    listed = await net.send("GET", under(made, "hostnames"))
    assert {item["name"] for item in listed.json()} == {"site", "api"}
    changed = await net.send("PUT", under(made, "hostnames/api"), {"hostname": "new.example.com"})
    assert changed.status_code == 202
    got = await net.send("GET", under(made, "hostnames/api"))
    assert got.json()["hostname"] == "new.example.com"
    removed = await net.send("DELETE", under(made, "hostnames/api"))
    assert removed.status_code == 202
    assert (await net.send("GET", under(made, "hostnames/api"))).status_code == 404


async def test_a_hostname_used_by_a_listener_is_not_removed(net: Api, switched: None) -> None:
    made = await make_balancer(net)
    response = await net.send("DELETE", under(made, "hostnames/site"))
    assert response.status_code == 409
    assert "still uses this hostname" in response.json()["message"]


async def test_a_hostname_name_is_refused_when_taken_unknown_or_unaddressable(
    net: Api, switched: None
) -> None:
    made = await make_balancer(net)
    taken = await net.send(
        "POST", under(made, "hostnames"), {"name": "site", "hostname": "a.example.com"}
    )
    assert taken.status_code == 409
    slash = await net.send(
        "POST", under(made, "hostnames"), {"name": "a/b", "hostname": "a.example.com"}
    )
    assert slash.status_code == 400
    assert (await net.send("GET", under(made, "hostnames/nope"))).status_code == 404
    missing = await net.send("PUT", under(made, "hostnames/nope"), {"hostname": "a.example.com"})
    assert missing.status_code == 404
    assert (await net.send("DELETE", under(made, "hostnames/nope"))).status_code == 404


async def test_a_balancer_holds_at_most_its_hostname_limit(
    net: Api, switched: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(balancers, "MAX_HOSTNAMES", 1)
    made = await make_balancer(net)
    response = await net.send(
        "POST", under(made, "hostnames"), {"name": "api", "hostname": "api.example.com"}
    )
    assert response.status_code == 400
    assert "at most 1 hostnames" in response.json()["message"]


async def test_the_work_request_of_a_balancer_change_is_finished(net: Api, switched: None) -> None:
    made = await net.send("POST", BALANCERS, full_balancer())
    work_id = made.headers["opc-work-request-id"]
    state = (await net.send("GET", f"{BALANCER_WORK}/{work_id}")).json()
    assert state["status"] == "SUCCEEDED"
    assert state["operationType"] == "CREATE_LOAD_BALANCER"
    assert state["resources"][0]["entityType"] == "load_balancer"
    listed = await net.send("GET", BALANCER_WORK)
    assert [item["id"] for item in listed.json()] == [work_id]


async def test_a_balancers_work_requests_list_only_its_own_changes(
    net: Api, switched: None
) -> None:
    first = await make_balancer(net)
    second = await make_balancer(net, balancer_body("lb-2"))
    added = await net.send(
        "POST",
        under(first, "listeners"),
        {"name": "spare", "port": 81, "defaultBackendSetName": "web"},
    )
    assert added.status_code == 202
    mine = await net.send("GET", under(first, "workRequests"))
    assert len(mine.json()) == 2
    theirs = await net.send("GET", under(second, "workRequests"))
    assert len(theirs.json()) == 1
    missing = await net.send("GET", f"{BALANCER_WORK}/ocid1.networkworkrequest.oc1..none")
    assert missing.status_code == 404


async def test_a_switched_off_balancer_service_names_the_variable(
    net: Api, switched_off: None
) -> None:
    response = await net.send("GET", BALANCERS)
    assert response.status_code == 400
    assert "ORACLE_NETWORK_BALANCERS_ENABLED=true" in response.json()["message"]


async def test_balancers_are_listed_without_sorting(net: Api, switched: None) -> None:
    await make_balancer(net, balancer_body("lb-1"))
    response = await net.send("GET", BALANCERS, query="sortOrder=ASC")
    assert response.status_code == 400
    assert "Sorting is not built" in response.json()["message"]


async def test_a_narrow_key_makes_and_sees_only_its_own_balancers(
    narrow: Api, net: Api, switched: None
) -> None:
    refused = await narrow.send("POST", BALANCERS, balancer_body("other-lb"))
    assert refused.status_code == 404
    shown = await make_balancer(narrow, balancer_body("app-lb"))
    hidden = await make_balancer(net, balancer_body("lb-1"))
    assert (await narrow.send("GET", f"{BALANCERS}/{hidden['id']}")).status_code == 404
    listed = await narrow.send("GET", BALANCERS)
    assert [item["id"] for item in listed.json()] == [shown["id"]]
    blocked = await narrow.send(
        "POST",
        under(hidden, "listeners"),
        {"name": "x", "port": 81, "defaultBackendSetName": "web"},
    )
    assert blocked.status_code == 404


async def test_a_narrow_key_cannot_rename_a_balancer_out_of_its_prefix(
    narrow: Api, switched: None
) -> None:
    made = await make_balancer(narrow, balancer_body("app-lb"))
    refused = await narrow.send("PUT", f"{BALANCERS}/{made['id']}", {"displayName": "zz"})
    assert refused.status_code == 404
    kept = await narrow.send("GET", f"{BALANCERS}/{made['id']}")
    assert kept.json()["displayName"] == "app-lb"


async def test_another_tenancy_does_not_see_a_balancer(
    net: Api, other_net: Api, switched: None
) -> None:
    made = await make_balancer(net, balancer_body("lb-1"))
    assert (await other_net.send("GET", f"{BALANCERS}/{made['id']}")).status_code == 404
    assert (await other_net.send("GET", BALANCERS)).json() == []


async def test_the_proxy_gets_forwarding_and_a_503_from_the_rows(
    net: Api, switched: None, oracle_app: FastAPI
) -> None:
    made = await make_balancer(net)
    empty = await net.send(
        "POST", under(made, "backendSets"), {"name": "empty", "policy": "ROUND_ROBIN"}
    )
    assert empty.status_code == 202
    spare = await net.send(
        "POST",
        under(made, "listeners"),
        {"name": "spare", "port": 81, "defaultBackendSetName": "empty"},
    )
    assert spare.status_code == 202
    async with oracle_app.state.sessions.begin() as session:
        config = await oracle_proxy.config(session)
    (rule,) = config.listeners["www.example.com:80"]
    assert rule.action == proxy.Forward(targets=("http://127.0.0.1:8080",))
    (idle,) = config.listeners[f"{made['dnsName']}:81"]
    assert isinstance(idle.action, proxy.Fixed)
    assert idle.action.status == 503


async def test_the_balancer_compartment_is_the_one_sent(net: Api, switched: None) -> None:
    made = await make_balancer(net, balancer_body("lb-1"))
    assert made["compartmentId"] == COMPARTMENT
