"""Routing tests of the Google load balancer: URL maps with host rules and path matchers are made
through the HTTP door and read back, the refusals of each part of a map are checked with their
status, and the listeners the proxy reads are built from the rows in Postgres. The rows that the
door does not let a caller make (a missing group, a map that names a missing matcher) are written
straight into the table, so that the reader's answer for them is checked too."""

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud.network import google_compute as compute
from app.cloud.network import google_config, google_refs, proxy
from app.cloud.network import google_store as store
from app.cloud.network.settings_google import google_network_settings

from .network_google_support import (
    BASE_COMPUTE,
    COMPUTE,
    COMPUTE_AUD,
    ZONE,
    Google,
    google,  # noqa: F401 (the fixtures are used by name)
    switches,  # noqa: F401 (the fixtures are used by name)
)

ZONE_BASE = f"{BASE_COMPUTE}/zones/{ZONE}/networkEndpointGroups"
SVC = f"{BASE_COMPUTE}/global/backendServices"
MAP = f"{COMPUTE}/p1/global/urlMaps"


@pytest.fixture
def local_targets(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_NETWORK_LOCAL_TARGETS", "true")
    google_network_settings.cache_clear()
    yield
    google_network_settings.cache_clear()


async def _post(google: Google, path: str, body: dict[str, Any]) -> httpx.Response:
    return await google.send(COMPUTE_AUD, "POST", path, body)


async def _stack(google: Google) -> None:
    """Three groups: one with an IP endpoint, one with a host name, one with no endpoint; and the
    backend services that use them, the last of which has no backend at all."""
    for name, kind in (("neg-ip", "INTERNET_IP_PORT"), ("neg-fqdn", "INTERNET_FQDN_PORT")):
        made = await _post(
            google,
            f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups",
            {"name": name, "networkEndpointType": kind, "defaultPort": 443},
        )
        assert made.status_code == 200, made.text
    await _post(
        google,
        f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups/neg-ip/attachNetworkEndpoints",
        {"networkEndpoints": [{"ipAddress": "8.8.8.8", "port": 443}]},
    )
    await _post(
        google,
        f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups/neg-fqdn/attachNetworkEndpoints",
        {"networkEndpoints": [{"fqdn": "api.example.test", "port": 443}]},
    )
    services = {
        "svc-ip": [{"group": f"{ZONE_BASE}/neg-ip"}],
        "svc-fqdn": [{"group": f"{ZONE_BASE}/neg-fqdn"}],
        "svc-none": [],
    }
    for name, backends in services.items():
        made = await _post(
            google,
            f"{COMPUTE}/p1/global/backendServices",
            {"name": name, "protocol": "HTTPS", "backends": backends},
        )
        assert made.status_code == 200, made.text


def _matcher(name: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, **extra}


def _good_map(**extra: Any) -> dict[str, Any]:
    """A URL map with two host rules that use two matchers, and one host rule on the default."""
    body: dict[str, Any] = {
        "name": "map-b",
        "defaultService": f"{SVC}/svc-ip",
        "hostRules": [
            {"hosts": ["Example.test", "api.example.test"], "pathMatcher": "pm1"},
            {"hosts": ["plain.test"], "pathMatcher": "pm2"},
        ],
        "pathMatchers": [
            _matcher(
                "pm1",
                defaultService=f"{SVC}/svc-fqdn",
                description="the main matcher",
                pathRules=[
                    {"paths": ["/api/v1", "/api/*"], "service": f"{SVC}/svc-ip"},
                    {"paths": ["/*"], "service": f"{SVC}/svc-none"},
                ],
            ),
            _matcher("pm2"),
        ],
    }
    body.update(extra)
    return body


async def _map_and_proxy(google: Google, body: dict[str, Any] | None = None) -> None:
    made = await _post(google, MAP, body or _good_map())
    assert made.status_code == 200, made.text
    proxy_body = {"name": "proxy-b", "urlMap": f"{BASE_COMPUTE}/global/urlMaps/map-b"}
    assert (
        await _post(google, f"{COMPUTE}/p1/global/targetHttpProxies", proxy_body)
    ).status_code == 200
    rule = {
        "name": "rule-b",
        "portRange": "8080",
        "target": f"{BASE_COMPUTE}/global/targetHttpProxies/proxy-b",
    }
    assert (await _post(google, f"{COMPUTE}/p1/global/forwardingRules", rule)).status_code == 200


async def test_a_url_map_with_host_rules_and_path_matchers_is_made_and_read_back(
    google: Google, local_targets: None
) -> None:
    await _stack(google)
    made = await _post(google, MAP, _good_map())
    assert made.status_code == 200, made.text
    read = await google.send(COMPUTE_AUD, "GET", f"{MAP}/map-b")
    assert read.status_code == 200
    matchers = {item["name"]: item for item in read.json()["pathMatchers"]}
    assert matchers["pm1"]["description"] == "the main matcher"
    assert matchers["pm1"]["pathRules"][0]["paths"] == ["/api/v1", "/api/*"]
    assert matchers["pm2"]["defaultService"].endswith("/svc-ip"), "no matcher default: the map's"
    hosts = {tuple(rule["hosts"]) for rule in read.json()["hostRules"]}
    assert ("example.test", "api.example.test") in hosts, "host names are kept in lower case"


async def test_a_url_map_is_refused_when_any_part_of_it_is_not_right(
    google: Google, local_targets: None
) -> None:
    await _stack(google)
    svc = f"{SVC}/svc-ip"
    cases: list[tuple[dict[str, Any], int]] = [
        ({"name": "m1"}, 400),
        ({"name": "m2", "defaultService": svc, "pathMatchers": "x"}, 400),
        ({"name": "m3", "defaultService": svc, "pathMatchers": ["x"]}, 400),
        ({"name": "m4", "defaultService": svc, "pathMatchers": [_matcher("Bad Name")]}, 400),
        (
            {"name": "m5", "defaultService": svc, "pathMatchers": [_matcher("a"), _matcher("a")]},
            400,
        ),
        (
            {
                "name": "m6",
                "defaultService": svc,
                "pathMatchers": [{"name": "a", "routeRules": [{}]}],
            },
            501,
        ),
        (
            {"name": "m7", "defaultService": svc, "pathMatchers": [_matcher("a", pathRules="x")]},
            400,
        ),
        (
            {"name": "m8", "defaultService": svc, "pathMatchers": [_matcher("a", pathRules=["x"])]},
            400,
        ),
        (
            {
                "name": "m9",
                "defaultService": svc,
                "pathMatchers": [
                    _matcher(
                        "a",
                        pathRules=[{"paths": ["/x"], "service": svc, "routeAction": {"set": True}}],
                    )
                ],
            },
            501,
        ),
        (
            {
                "name": "ma",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", pathRules=[{"paths": [], "service": svc}])],
            },
            400,
        ),
        (
            {
                "name": "mb",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", pathRules=[{"paths": "/x", "service": svc}])],
            },
            400,
        ),
        (
            {
                "name": "mc",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", pathRules=[{"paths": ["api"], "service": svc}])],
            },
            400,
        ),
        (
            {
                "name": "md",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", pathRules=[{"paths": ["/a?b"], "service": svc}])],
            },
            400,
        ),
        (
            {
                "name": "me",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", pathRules=[{"paths": ["/a/*/b"], "service": svc}])],
            },
            400,
        ),
        (
            {
                "name": "mf",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", pathRules=[{"paths": ["/./x"], "service": svc}])],
            },
            400,
        ),
        (
            {
                "name": "mg",
                "defaultService": svc,
                "pathMatchers": [
                    _matcher("a", pathRules=[{"paths": ["/x"], "service": f"{SVC}/gone"}])
                ],
            },
            404,
        ),
        (
            {
                "name": "mh",
                "defaultService": svc,
                "pathMatchers": [
                    _matcher("a", pathRules=[{"paths": ["/x"], "service": svc}] * 201)
                ],
            },
            400,
        ),
        (
            {
                "name": "mi",
                "defaultService": svc,
                "pathMatchers": [_matcher(f"m{i}") for i in range(201)],
            },
            400,
        ),
        ({"name": "mj", "defaultService": svc, "hostRules": "x"}, 400),
        ({"name": "mk", "defaultService": svc, "hostRules": ["x"]}, 400),
        (
            {
                "name": "ml",
                "defaultService": svc,
                "hostRules": [{"hosts": "x.test", "pathMatcher": "a"}],
            },
            400,
        ),
        (
            {"name": "mm", "defaultService": svc, "hostRules": [{"hosts": [], "pathMatcher": "a"}]},
            400,
        ),
        (
            {
                "name": "mn",
                "defaultService": svc,
                "hostRules": [{"hosts": ["*.x.test"], "pathMatcher": "a"}],
            },
            501,
        ),
        (
            {
                "name": "mo",
                "defaultService": svc,
                "hostRules": [{"hosts": ["bad_host!"], "pathMatcher": "a"}],
            },
            400,
        ),
        (
            {
                "name": "mp",
                "defaultService": svc,
                "hostRules": [{"hosts": ["a" * 254], "pathMatcher": "a"}],
            },
            400,
        ),
        (
            {
                "name": "mq",
                "defaultService": svc,
                "hostRules": [{"hosts": ["x.test"], "pathMatcher": "a"}],
            },
            400,
        ),
        ({"name": "mr", "defaultService": svc, "hostRules": [{"hosts": ["x.test"]}] * 201}, 400),
        ({"name": "ms", "defaultService": svc, "tests": [{}]}, 501),
        (
            {
                "name": "mu",
                "defaultService": svc,
                "pathMatchers": [
                    _matcher(
                        "a",
                        pathRules=[{"paths": ["/x"], "service": svc, "urlRedirect": {"set": True}}],
                    )
                ],
            },
            501,
        ),
        (
            {
                "name": "mv",
                "defaultService": svc,
                "pathMatchers": [
                    _matcher(
                        "a",
                        pathRules=[
                            {
                                "paths": ["/x"],
                                "service": svc,
                                "customErrorResponsePolicy": {"set": True},
                            }
                        ],
                    )
                ],
            },
            501,
        ),
        (
            {
                "name": "mw",
                "defaultService": svc,
                "pathMatchers": [_matcher("a", defaultRouteAction={"set": True})],
            },
            501,
        ),
    ]
    for body, status in cases:
        made = await _post(google, MAP, body)
        assert made.status_code == status, f"{body['name']}: {made.status_code} {made.text}"


async def test_the_listeners_of_a_map_are_built_in_the_order_the_proxy_tries_them(
    google: Google, local_targets: None, cloud: FastAPI, cloud_settings: config.Settings
) -> None:
    await _stack(google)
    await _map_and_proxy(google)
    async with cloud.state.sessions.begin() as session:
        routing = await google_config.config(session, cloud_settings)
    assert sorted(routing.listeners) == [
        "api.example.test:8080",
        "example.test:8080",
        "plain.test:8080",
    ]
    assert routing.gateways == {}
    main = routing.listeners["example.test:8080"]
    assert [rule.paths for rule in main] == [("/api/v1",), ("/api/*",), ("/*",), ("/*",)]
    assert [rule.priority for rule in main] == [0, 1, 2, 3]
    first, _, unserved, default = (rule.action for rule in main)
    assert isinstance(first, proxy.Forward) and "8.8.8.8" in first.targets[0]
    assert first.append is True, "a load balancer appends the request path"
    assert isinstance(unserved, proxy.Fixed) and unserved.status == 503, "no backend, no endpoint"
    assert isinstance(default, proxy.Forward) and "api.example.test" in default.targets[0]
    plain = routing.listeners["plain.test:8080"]
    assert len(plain) == 1 and plain[0].paths == ("/*",)
    assert isinstance(plain[0].action, proxy.Forward) and "8.8.8.8" in plain[0].action.targets[0]


async def test_the_reader_answers_for_rows_the_door_would_not_make(
    google: Google, local_targets: None, cloud: FastAPI, cloud_settings: config.Settings
) -> None:
    await _stack(google)
    await _map_and_proxy(google)
    now = datetime.now(UTC)
    neg_ip = f"{ZONE_BASE}/neg-ip"
    async with cloud.state.sessions.begin() as session:
        absent = await google_config._targets(session, "p1", f"{SVC}/absent")
        assert isinstance(absent, proxy.Fixed) and absent.status == 503
        http = {"protocol": "HTTP", "backends": [{"group": neg_ip}]}
        await store.create(
            session,
            compute.SERVICE,
            "p1",
            "backendServices",
            "svc-http",
            http,
            now,
            kind="BackendService",
        )
        plain = await google_config._targets(session, "p1", f"{SVC}/svc-http")
        assert isinstance(plain, proxy.Forward) and plain.targets[0].startswith("http:")
        gone = {"protocol": "HTTPS", "backends": [{"group": f"{ZONE_BASE}/gone"}]}
        await store.create(
            session,
            compute.SERVICE,
            "p1",
            "backendServices",
            "svc-gone",
            gone,
            now,
            kind="BackendService",
        )
        skipped = await google_config._targets(session, "p1", f"{SVC}/svc-gone")
        assert isinstance(skipped, proxy.Fixed) and skipped.status == 503
        named = await google_config._host_rules(
            session,
            "p1",
            SimpleNamespace(
                body={
                    "pathMatchers": [],
                    "hostRules": [{"pathMatcher": "nope", "hosts": ["x.test"]}],
                }
            ),
        )
        assert named == {}, "a host rule that names no matcher is left out"
        for name, target, port in (
            ("rule-tcp", "targetTcpProxies/t1", "9000"),
            ("rule-none", "targetHttpProxies/absent", "9001"),
            ("rule-map", "targetHttpProxies/proxy-map", "9002"),
        ):
            await store.create(
                session,
                compute.SERVICE,
                "p1",
                "forwardingRules",
                name,
                {"portRange": port, "target": f"{BASE_COMPUTE}/global/{target}"},
                now,
                kind="ForwardingRule",
            )
        await store.create(
            session,
            compute.SERVICE,
            "p1",
            "targetTcpProxies",
            "t1",
            {"service": f"{SVC}/svc-ip"},
            now,
            kind="TargetTcpProxy",
        )
        await store.create(
            session,
            compute.SERVICE,
            "p1",
            "targetHttpProxies",
            "proxy-map",
            {"urlMap": f"{BASE_COMPUTE}/global/urlMaps/absent"},
            now,
            kind="TargetHttpProxy",
        )
        routing = await google_config.config(session, cloud_settings)
    assert sorted(routing.listeners) == [
        "api.example.test:8080",
        "example.test:8080",
        "plain.test:8080",
    ], "a rule to another kind of proxy, to no proxy, or to a map that is gone, is left out"


async def test_a_page_reads_in_batches_and_leaves_out_the_rows_it_does_not_keep(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "BATCH", 2)
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        for name in ("a1", "a2", "a3", "a4", "a5"):
            await store.create(session, "compute", "p1", "things", name, {}, now, kind="thing")
        rows, more = await store.page(
            session, "compute", "p1", "things", after=None, limit=2,
            keep=lambda row: row.name != "a2",
        )  # fmt: skip
        assert [row.name for row in rows] == ["a1", "a3"]
        assert more == "a3", "the page says where the next one starts"
        rest, end = await store.page(
            session, "compute", "p1", "things", after=more, limit=5, keep=lambda row: True
        )
        assert [row.name for row in rest] == ["a4", "a5"]
        assert end is None
        none, cursor = await store.page(
            session, "compute", "p1", "things", after=None, limit=0, keep=lambda row: True
        )
    assert (none, cursor) == ([], None)


def test_a_claim_of_a_value_reads_only_the_urls_of_a_project() -> None:
    assert google_refs._pairs(5, set()) == set()
    assert google_refs._pairs("plain text", set()) == set()
    assert google_refs._pairs("gs://bucket/object", set()) == set(), "no project in the URL"
    url = "https://compute.googleapis.com/compute/v1/projects/p1/global/backendServices/svc-a"
    assert google_refs._pairs({"items": [url, 3]}, set()) == {("backendServices", "svc-a")}
