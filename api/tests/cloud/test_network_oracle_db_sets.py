"""Load balancer backend sets, their health checkers and their backends through the HTTP door and
the
database. Each change is read back, each refusal has a test, and an update names only what it
changes. No cloud is called and no backend is reached."""

import pytest

from .network_oracle_support import (  # noqa: F401 (the fixtures are used by name)
    BALANCERS,
    balancer_body,
    full_balancer,
    net,
    switched,
    switched_public,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)


@pytest.fixture
async def lb(net: Api, switched: None) -> str:
    """A balancer with one backend set, `web`, used by its listener `http`."""
    made = await net.send("POST", BALANCERS, full_balancer())
    assert made.status_code == 202
    return str(made.json()["id"])


def sets(balancer: str) -> str:
    return f"{BALANCERS}/{balancer}/backendSets"


async def test_a_backend_set_is_made_read_and_listed(net: Api, lb: str) -> None:
    made = await net.send(
        "POST",
        sets(lb),
        {
            "name": "api",
            "policy": "ROUND_ROBIN",
            "backends": [{"ipAddress": "127.0.0.1", "port": 9001}],
            "healthChecker": {"protocol": "TCP", "port": 9001},
        },
    )
    assert made.status_code == 202
    got = (await net.send("GET", f"{sets(lb)}/api")).json()
    assert got["policy"] == "ROUND_ROBIN"
    assert got["backends"][0]["name"] == "127.0.0.1:9001"
    listed = await net.send("GET", sets(lb))
    assert {item["name"] for item in listed.json()} == {"web", "api"}


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"policy": "ROUND_ROBIN"}, "name must start with a letter"),
        ({"name": "a/b"}, "must start with a letter or a digit"),
        (
            {"name": "x", "policy": "LEAST_CONNECTIONS"},
            "The LEAST_CONNECTIONS policy is not built in this server.",
        ),
        (
            {"name": "x", "sessionPersistenceConfiguration": {"cookieName": "a"}},
            "not built in this server",
        ),
        ({"name": "x", "backendMaxConnections": 5}, "not built in this server"),
        ({"name": "x", "backends": "127.0.0.1"}, "The backends of a set must be a list."),
        ({"name": "x", "healthChecker": "tcp"}, "The healthChecker must be an object."),
    ],
)
async def test_a_bad_backend_set_is_refused_with_its_reason(
    net: Api, lb: str, body: dict[str, object], sentence: str
) -> None:
    response = await net.send("POST", sets(lb), body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_backend_set_name_is_taken_once(net: Api, lb: str) -> None:
    response = await net.send("POST", sets(lb), {"name": "web"})
    assert response.status_code == 409
    assert "already exists" in response.json()["message"]


async def test_an_update_keeps_the_backends_and_health_checker_it_does_not_name(
    net: Api, lb: str
) -> None:
    before = (await net.send("GET", f"{sets(lb)}/web")).json()
    changed = await net.send("PUT", f"{sets(lb)}/web", {"policy": "ROUND_ROBIN"})
    assert changed.status_code == 202
    after = (await net.send("GET", f"{sets(lb)}/web")).json()
    assert after["backends"] == before["backends"]
    assert after["healthChecker"] == before["healthChecker"]


async def test_an_update_that_names_backends_replaces_them(net: Api, lb: str) -> None:
    changed = await net.send("PUT", f"{sets(lb)}/web", {"backends": []})
    assert changed.status_code == 202
    got = (await net.send("GET", f"{sets(lb)}/web")).json()
    assert got["backends"] == []
    assert got["healthChecker"]["protocol"] == "HTTP"


async def test_an_unknown_backend_set_is_not_found(net: Api, lb: str) -> None:
    assert (await net.send("GET", f"{sets(lb)}/nope")).status_code == 404
    assert (await net.send("PUT", f"{sets(lb)}/nope", {})).status_code == 404
    assert (await net.send("DELETE", f"{sets(lb)}/nope")).status_code == 404
    assert (await net.send("GET", f"{sets(lb)}/nope/backends")).status_code == 404


async def test_a_backend_set_used_by_a_listener_is_not_deleted(net: Api, lb: str) -> None:
    response = await net.send("DELETE", f"{sets(lb)}/web")
    assert response.status_code == 409
    assert "still uses this backend set" in response.json()["message"]
    spare = await net.send("POST", sets(lb), {"name": "spare"})
    assert spare.status_code == 202
    gone = await net.send("DELETE", f"{sets(lb)}/spare")
    assert gone.status_code == 202
    assert (await net.send("GET", f"{sets(lb)}/spare")).status_code == 404


async def test_the_health_checker_is_read_and_replaced(net: Api, lb: str) -> None:
    got = await net.send("GET", f"{sets(lb)}/web/healthChecker")
    assert got.json() == {"protocol": "HTTP", "port": 8080, "urlPath": "/"}
    put = await net.send("PUT", f"{sets(lb)}/web/healthChecker", {"protocol": "TCP", "port": 9000})
    assert put.status_code == 202
    assert put.json() == {"protocol": "TCP", "port": 9000}
    again = await net.send("GET", f"{sets(lb)}/web/healthChecker")
    assert again.json() == {"protocol": "TCP", "port": 9000}


async def test_a_health_checker_must_be_an_object(net: Api, lb: str) -> None:
    response = await net.send("PUT", f"{sets(lb)}/web/healthChecker", raw=b"[1]")
    assert response.status_code == 400
    assert "not a JSON object" in response.json()["message"]


async def test_a_health_checker_of_an_unknown_set_is_not_found(net: Api, lb: str) -> None:
    assert (await net.send("GET", f"{sets(lb)}/nope/healthChecker")).status_code == 404
    response = await net.send("PUT", f"{sets(lb)}/nope/healthChecker", {"protocol": "TCP"})
    assert response.status_code == 404


async def test_a_backend_is_added_read_listed_and_removed(net: Api, lb: str) -> None:
    made = await net.send(
        "POST", f"{sets(lb)}/web/backends", {"ipAddress": "127.0.0.1", "port": 8081}
    )
    assert made.status_code == 202
    got = (await net.send("GET", f"{sets(lb)}/web/backends/127.0.0.1:8081")).json()
    assert got["port"] == 8081
    assert got["url"] == "http://127.0.0.1:8081"
    listed = await net.send("GET", f"{sets(lb)}/web/backends")
    assert len(listed.json()) == 2
    gone = await net.send("DELETE", f"{sets(lb)}/web/backends/127.0.0.1:8081")
    assert gone.status_code == 202
    assert (await net.send("GET", f"{sets(lb)}/web/backends/127.0.0.1:8081")).status_code == 404


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"ipAddress": "127.0.0.1", "port": 8080}, "already exists in the set"),
        (
            {"ipAddress": "127.0.0.1", "port": 8082, "weight": 2},
            "Backend weights other than 1 is not built in this server.",
        ),
        (
            {"ipAddress": "127.0.0.1", "port": 8082, "weight": True},
            "The weight of a backend must be a whole number.",
        ),
        (
            {"ipAddress": "127.0.0.1", "port": 8082, "weight": "1"},
            "The weight of a backend must be a whole number.",
        ),
        ({"ipAddress": "127.0.0.1", "port": 8082, "maxConnections": 5}, "not built in this server"),
        ({"ipAddress": "127.0.0.1", "port": 8082, "backup": True}, "not built in this server"),
        ({"ipAddress": "not-an-ip", "port": 8082}, "must be an IP address"),
        ({"ipAddress": "::1", "port": 8082}, "IPv6 backends is not built in this server."),
        ({"ipAddress": "127.0.0.1", "port": 0}, "from 1 to 65535"),
        ({"ipAddress": "127.0.0.1", "port": True}, "from 1 to 65535"),
        ({"ipAddress": "127.0.0.1"}, "from 1 to 65535"),
        ({"port": 8082}, "A backend needs an ipAddress."),
        ({"ipAddress": 127, "port": 8082}, "A backend needs an ipAddress."),
    ],
)
async def test_a_bad_backend_is_refused_with_its_reason(
    net: Api, lb: str, body: dict[str, object], sentence: str
) -> None:
    response = await net.send("POST", f"{sets(lb)}/web/backends", body)
    assert response.status_code in (400, 409)
    assert sentence in response.json()["message"]


async def test_a_backend_on_a_public_server_cannot_be_a_private_address(
    net: Api, switched_public: None
) -> None:
    made = await net.send("POST", BALANCERS, balancer_body("lb-1"))
    balancer = str(made.json()["id"])
    await net.send("POST", sets(balancer), {"name": "web"})
    response = await net.send(
        "POST", f"{sets(balancer)}/web/backends", {"ipAddress": "127.0.0.1", "port": 8080}
    )
    assert response.status_code == 400


async def test_a_backend_of_an_unknown_set_or_name_is_not_found(net: Api, lb: str) -> None:
    response = await net.send(
        "POST", f"{sets(lb)}/nope/backends", {"ipAddress": "127.0.0.1", "port": 1}
    )
    assert response.status_code == 404
    assert (await net.send("GET", f"{sets(lb)}/web/backends/10.0.0.1:1")).status_code == 404
    assert (await net.send("PUT", f"{sets(lb)}/web/backends/10.0.0.1:1", {})).status_code == 404
    assert (await net.send("DELETE", f"{sets(lb)}/web/backends/10.0.0.1:1")).status_code == 404


async def test_a_backend_update_names_options_only(net: Api, lb: str) -> None:
    same = await net.send(
        "PUT",
        f"{sets(lb)}/web/backends/127.0.0.1:8080",
        {"ipAddress": "127.0.0.1", "port": 8080, "weight": 1},
    )
    assert same.status_code == 202
    empty = await net.send("PUT", f"{sets(lb)}/web/backends/127.0.0.1:8080", {})
    assert empty.status_code == 202


async def test_a_backend_address_cannot_change_by_update(net: Api, lb: str) -> None:
    response = await net.send(
        "PUT", f"{sets(lb)}/web/backends/127.0.0.1:8080", {"ipAddress": "127.0.0.2"}
    )
    assert response.status_code == 400
    assert "cannot change" in response.json()["message"]
    port = await net.send("PUT", f"{sets(lb)}/web/backends/127.0.0.1:8080", {"port": 9999})
    assert port.status_code == 400
    got = (await net.send("GET", f"{sets(lb)}/web/backends/127.0.0.1:8080")).json()
    assert got["port"] == 8080


async def test_a_backend_update_refuses_options_not_built(net: Api, lb: str) -> None:
    response = await net.send("PUT", f"{sets(lb)}/web/backends/127.0.0.1:8080", {"drain": True})
    assert response.status_code == 400
    assert "not built in this server" in response.json()["message"]
