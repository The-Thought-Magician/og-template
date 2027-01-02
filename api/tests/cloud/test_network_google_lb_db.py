"""Load balancer parts of the Google network calls through the HTTP door: the internet endpoint
groups and their endpoints, the backend services that use them, the health checks that are
refused, the target HTTP proxies and the forwarding rules, and the paged lists. Each refusal is
checked with its status, and each list is read back from Postgres."""

from typing import Any

from .network_google_support import (
    BASE_COMPUTE,
    COMPUTE,
    COMPUTE_AUD,
    ZONE,
    Google,
    google,  # noqa: F401 (the fixtures are used by name)
    switches,  # noqa: F401 (the fixtures are used by name)
)

NEGS = f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups"
SERVICES = f"{COMPUTE}/p1/global/backendServices"
GROUP = f"{BASE_COMPUTE}/zones/{ZONE}/networkEndpointGroups/neg-ip"
OTHER_GROUP = f"https://www.googleapis.com/compute/v1/projects/other/zones/{ZONE}/networkEndpointGroups/neg-ip"
MAP = f"{BASE_COMPUTE}/global/urlMaps/map-c"


async def _call(google: Google, method: str, path: str, body: Any = None) -> Any:
    return await google.send(COMPUTE_AUD, method, path, body)


async def _neg(google: Google, name: str = "neg-ip", kind: str = "INTERNET_IP_PORT") -> Any:
    made = await _call(
        google, "POST", NEGS, {"name": name, "networkEndpointType": kind, "defaultPort": 443}
    )
    assert made.status_code == 200, made.text
    return made


async def test_an_endpoint_group_is_paged_and_its_endpoints_are_checked(google: Google) -> None:
    await _neg(google, "neg-ip")
    await _neg(google, "neg-fqdn", "INTERNET_FQDN_PORT")
    page = await google.send(COMPUTE_AUD, "GET", NEGS, params={"maxResults": 1})
    assert len(page.json()["items"]) == 1
    token = page.json()["nextPageToken"]
    second = await google.send(
        COMPUTE_AUD, "GET", NEGS, params={"maxResults": 1, "pageToken": token}
    )
    assert second.json()["items"][0]["name"] == "neg-ip"
    attach = f"{NEGS}/neg-ip/attachNetworkEndpoints"
    bad_bodies: list[Any] = [
        {"networkEndpoints": []},
        {"networkEndpoints": "8.8.8.8"},
        {"networkEndpoints": ["8.8.8.8"]},
        {"networkEndpoints": [{"ipAddress": "8.8.8.8", "port": True}]},
        {"networkEndpoints": [{"ipAddress": "8.8.8.8", "port": 70000}]},
        {"networkEndpoints": [{"ipAddress": "8.8.8.8", "fqdn": "a.example.test"}]},
        {"networkEndpoints": [{"port": 443}]},
        {"networkEndpoints": [{"ipAddress": "999.1.1.1"}]},
        {"networkEndpoints": [{"fqdn": "bad_name!"}]},
    ]
    for body in bad_bodies:
        refused = await _call(google, "POST", attach, body)
        assert refused.status_code == 400, f"{body}: {refused.text}"
    fqdn_attach = f"{NEGS}/neg-fqdn/attachNetworkEndpoints"
    fqdn = await _call(google, "POST", fqdn_attach, {"networkEndpoints": [{"fqdn": "API.test"}]})
    assert fqdn.status_code == 200, fqdn.text
    assert (
        await _call(
            google,
            "POST",
            f"{NEGS}/absent/attachNetworkEndpoints",
            {"networkEndpoints": [{"ipAddress": "8.8.8.8"}]},
        )
    ).status_code == 404
    added = await _call(google, "POST", attach, {"networkEndpoints": [{"ipAddress": "8.8.8.8"}]})
    assert added.status_code == 200, added.text
    again = await _call(google, "POST", attach, {"networkEndpoints": [{"ipAddress": "8.8.8.8"}]})
    assert again.status_code == 409, "an endpoint already in the group is refused"
    detach = f"{NEGS}/neg-ip/detachNetworkEndpoints"
    assert (await _call(google, "POST", detach, {"networkEndpoints": []})).status_code == 400
    removed = await _call(google, "POST", detach, {"networkEndpoints": [{"ipAddress": "8.8.8.8"}]})
    assert removed.status_code == 200, removed.text
    crowd = [{"ipAddress": f"8.8.{i // 256}.{i % 256}"} for i in range(513)]
    too_many = await _call(google, "POST", attach, {"networkEndpoints": crowd})
    assert too_many.status_code == 400, "a group holds at most 512 endpoints here"


async def test_an_endpoint_group_is_refused_when_its_kind_or_port_is_not_run(
    google: Google,
) -> None:
    for body, status in (
        ({"name": "g1", "networkEndpointType": "GCE_VM_IP", "defaultPort": 443}, 501),
        ({"name": "g2", "networkEndpointType": "INTERNET_IP_PORT", "defaultPort": "443"}, 400),
        ({"name": "g3", "networkEndpointType": "INTERNET_IP_PORT", "defaultPort": True}, 400),
        ({"name": "g4", "networkEndpointType": "INTERNET_IP_PORT", "defaultPort": 0}, 400),
        (
            {"name": "g5", "networkEndpointType": "INTERNET_IP_PORT", "cloudRun": {"service": "s"}},
            501,
        ),
    ):
        made = await _call(google, "POST", NEGS, body)
        assert made.status_code == status, f"{body['name']}: {made.text}"
    await _neg(google, "neg-ip")
    taken = await _call(
        google,
        "POST",
        NEGS,
        {"name": "neg-ip", "networkEndpointType": "INTERNET_IP_PORT", "defaultPort": 443},
    )
    assert taken.status_code == 409


async def test_a_backend_service_uses_only_the_groups_and_settings_it_runs(google: Google) -> None:
    await _neg(google)
    cases: list[tuple[dict[str, Any], int]] = [
        ({"protocol": "HTTPS", "name": "s1", "backends": "x"}, 400),
        ({"protocol": "HTTPS", "name": "s2", "backends": [{"group": GROUP}] * 65}, 400),
        ({"protocol": "HTTPS", "name": "s3", "backends": ["x"]}, 400),
        (
            {
                "protocol": "HTTPS",
                "name": "s4",
                "backends": [{"group": f"{BASE_COMPUTE}/global/backendServices/x"}],
            },
            400,
        ),
        ({"protocol": "HTTPS", "name": "s5", "backends": [{"group": OTHER_GROUP}]}, 400),
        ({"protocol": "HTTPS", "name": "s6", "backends": [{"group": GROUP, "maxRate": 10}]}, 501),
        (
            {
                "protocol": "HTTPS",
                "name": "s7",
                "backends": [{"group": GROUP, "capacityScaler": 0.5}],
            },
            501,
        ),
        (
            {
                "protocol": "HTTPS",
                "name": "s8",
                "backends": [{"group": GROUP, "balancingMode": "CONNECTION"}],
            },
            501,
        ),
        (
            {
                "protocol": "HTTPS",
                "name": "s9",
                "backends": [
                    {"group": f"{BASE_COMPUTE}/zones/{ZONE}/networkEndpointGroups/absent"}
                ],
            },
            404,
        ),
        ({"name": "s10", "protocol": "TCP"}, 501),
        ({"protocol": "HTTPS", "name": "s11", "loadBalancingScheme": "INTERNAL"}, 501),
        ({"protocol": "HTTPS", "name": "s12", "timeoutSec": 10}, 501),
        ({"protocol": "HTTPS", "name": "s13", "port": 80}, 501),
        ({"protocol": "HTTPS", "name": "s14", "logConfig": {"enable": True}}, 501),
        ({"protocol": "HTTPS", "name": "s15", "healthChecks": ["x"]}, 501),
        ({"name": "s16", "protocol": "HTTP"}, 501),
    ]
    for body, status in cases:
        made = await _call(google, "POST", f"{SERVICES}", body)
        assert made.status_code == status, f"{body['name']}: {made.status_code} {made.text}"
    health = await _call(google, "POST", f"{COMPUTE}/p1/global/healthChecks", {"name": "hc"})
    assert health.status_code == 501, "a health check is refused, as nothing would check with it"


async def test_a_target_proxy_and_a_forwarding_rule_are_checked_before_they_are_made(
    google: Google,
) -> None:
    await _call(google, "POST", SERVICES, {"name": "svc-c", "protocol": "HTTPS"})
    made_map = await _call(
        google,
        "POST",
        f"{COMPUTE}/p1/global/urlMaps",
        {"name": "map-c", "defaultService": f"{BASE_COMPUTE}/global/backendServices/svc-c"},
    )
    assert made_map.status_code == 200, made_map.text
    proxies = f"{COMPUTE}/p1/global/targetHttpProxies"
    assert (await _call(google, "POST", proxies, {"name": "px-none"})).status_code == 400
    missing_map = {"name": "px-gone", "urlMap": f"{BASE_COMPUTE}/global/urlMaps/absent"}
    assert (await _call(google, "POST", proxies, missing_map)).status_code == 404
    bind = {"name": "px-bind", "urlMap": MAP, "proxyBind": True}
    assert (await _call(google, "POST", proxies, bind)).status_code == 501
    ok = await _call(google, "POST", proxies, {"name": "px", "urlMap": MAP})
    assert ok.status_code == 200, ok.text
    rules = f"{COMPUTE}/p1/global/forwardingRules"
    target = f"{BASE_COMPUTE}/global/targetHttpProxies/px"
    base = {"name": "rule", "portRange": "8080", "target": target}
    bad_rules: list[tuple[dict[str, Any], int]] = [
        ({**base, "name": "r1", "target": MAP}, 400),
        ({**base, "name": "r2", "IPProtocol": "UDP"}, 501),
        ({**base, "name": "r3", "loadBalancingScheme": "INTERNAL"}, 501),
        ({**base, "name": "r4", "IPAddress": "8.8.8.8"}, 501),
        ({"name": "r5", "target": target}, 400),
        ({**base, "name": "r6", "portRange": "8000-8100"}, 501),
        ({**base, "name": "r7", "network": "default"}, 501),
    ]
    for body, status in bad_rules:
        made = await _call(google, "POST", rules, body)
        assert made.status_code == status, f"{body['name']}: {made.status_code} {made.text}"
    assert (await _call(google, "POST", rules, base)).status_code == 200


async def test_operations_of_the_compute_calls_are_paged_read_and_deleted(google: Google) -> None:
    first = await _neg(google, "neg-ip")
    await _neg(google, "neg-fqdn", "INTERNET_FQDN_PORT")
    for name in ("svc-x", "svc-y"):
        await _call(google, "POST", SERVICES, {"name": name, "protocol": "HTTPS"})
    page = await google.send(
        COMPUTE_AUD, "GET", f"{COMPUTE}/p1/global/operations", params={"maxResults": 1}
    )
    assert page.status_code == 200, page.text
    assert page.json()["nextPageToken"], "a second page of operations is there"
    name = first.json()["name"]
    read = await _call(google, "GET", f"{COMPUTE}/p1/zones/{ZONE}/operations/{name}")
    assert read.status_code == 200
    absent = await _call(google, "GET", f"{COMPUTE}/p1/global/operations/absent")
    assert absent.status_code == 404
    gone = await _call(google, "DELETE", f"{COMPUTE}/p1/global/operations/absent")
    assert gone.status_code == 404
    deleted = await _call(google, "DELETE", f"{COMPUTE}/p1/zones/{ZONE}/operations/{name}")
    assert deleted.status_code == 200, deleted.text
    assert (
        await _call(google, "GET", f"{COMPUTE}/p1/zones/{ZONE}/operations/{name}")
    ).status_code == 404


async def test_a_call_this_machine_does_not_run_says_why_and_an_operation_can_be_waited_on(
    google: Google,
) -> None:
    validate = await _call(google, "POST", f"{COMPUTE}/p1/global/urlMaps/map-x/validate", {})
    assert validate.status_code == 501, validate.text
    aggregated = await _call(google, "GET", f"{COMPUTE}/p1/aggregated/backendServices")
    assert aggregated.status_code == 501, aggregated.text
    made = await _call(google, "POST", SERVICES, {"name": "svc-wait", "protocol": "HTTPS"})
    assert made.status_code == 200, made.text
    waited = await _call(
        google, "POST", f"{COMPUTE}/p1/global/operations/{made.json()['name']}/wait"
    )
    assert waited.status_code == 200, waited.text
    assert waited.json()["status"] == "DONE"
    gone = await _call(google, "POST", f"{COMPUTE}/p1/global/operations/absent/wait")
    assert gone.status_code == 404
    nope = await _call(google, "PATCH", f"{COMPUTE}/p1/global/sslCertificates/ssl-x", {})
    assert nope.status_code == 404, "a certificate is never patched: Google has no such call"
