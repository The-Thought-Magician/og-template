"""HTTP-door database tests of the Google network calls: each family of the calls in
app/cloud/network/google*.py is sent through the server, its rows are read back from Postgres, and
each refusal the family makes is checked with its status. The keys are made in the test, no cloud
is called, and the switches are turned on by the fixture. The audience of each token is the service
it calls, as the official clients send it."""

import json
from typing import Any

from .network_google_support import (
    BASE_COMPUTE,
    CERT_AUD,
    CERTS,
    COMPUTE,
    COMPUTE_AUD,
    DNS,
    DNS_AUD,
    GATEWAY,
    GATEWAY_AUD,
    ZONE,
    Google,
    ca_pem,
    google,  # noqa: F401 (the fixtures are used by name)
    leaf_pair,
    openapi_contents,
    switches,  # noqa: F401 (the fixtures are used by name)
)


async def test_a_zone_is_made_read_listed_patched_updated_and_refused_when_unsafe(
    google: Google,
) -> None:
    made = await google.send(DNS_AUD, "POST", DNS, {"name": "zone-a", "dnsName": "zone-a.test."})
    assert made.status_code == 200, made.text
    assert made.json()["nameServers"]
    assert (await google.send(DNS_AUD, "GET", f"{DNS}/zone-a")).json()["dnsName"] == "zone-a.test."
    listed = await google.send(DNS_AUD, "GET", DNS)
    assert [zone["name"] for zone in listed.json()["managedZones"]] == ["zone-a"]
    assert (
        await google.send(DNS_AUD, "PATCH", f"{DNS}/zone-a", {"description": "d"})
    ).status_code == 200
    assert (
        await google.send(DNS_AUD, "PUT", f"{DNS}/zone-a", {"description": "e"})
    ).status_code == 200
    again = await google.send(DNS_AUD, "POST", DNS, {"name": "zone-b", "dnsName": "zone-a.test."})
    assert again.status_code == 400, "a second zone with the same name is refused"
    refused = await google.send(
        DNS_AUD,
        "POST",
        DNS,
        {"name": "zone-c", "dnsName": "c.test.", "dnssecConfig": {"state": "on"}},
    )
    assert refused.status_code == 501
    unknown = await google.send(
        DNS_AUD, "POST", DNS, {"name": "zone-d", "dnsName": "d.test.", "mystery": 1}
    )
    assert unknown.status_code == 400
    assert (await google.send(DNS_AUD, "GET", f"{DNS}/nope")).status_code == 404


async def test_changes_and_record_sets_page_without_skipping_a_name_with_two_types(
    google: Google,
) -> None:
    await google.send(DNS_AUD, "POST", DNS, {"name": "zone-a", "dnsName": "zone-a.test."})
    added = await google.send(
        DNS_AUD,
        "POST",
        f"{DNS}/zone-a/changes",
        {
            "additions": [
                {"name": "api.zone-a.test.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.2"]},
                {"name": "www.zone-a.test.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.1"]},
                {
                    "name": "www.zone-a.test.",
                    "type": "AAAA",
                    "ttl": 300,
                    "rrdatas": ["2001:db8::1"],
                },
            ]
        },
    )
    assert added.status_code == 200, added.text
    assert (await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/changes")).json()["changes"][0][
        "id"
    ] == "1"
    assert (await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/changes/1")).status_code == 200
    seen: list[str] = []
    token: str | None = None
    while True:
        params: dict[str, Any] = {"maxResults": 2}
        if token:
            params["pageToken"] = token
        page = (await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/rrsets", params=params)).json()
        seen += [
            f"{item['name']} {item['type']}"
            for item in page["rrsets"]
            if item["type"] not in ("NS", "SOA")
        ]
        token = page.get("nextPageToken")
        if not token:
            break
    assert sorted(seen) == ["api.zone-a.test. A", "www.zone-a.test. A", "www.zone-a.test. AAAA"]


async def test_a_record_set_is_read_patched_and_deleted_and_its_refusals_hold(
    google: Google,
) -> None:
    await google.send(DNS_AUD, "POST", DNS, {"name": "zone-a", "dnsName": "zone-a.test."})
    await google.send(
        DNS_AUD,
        "POST",
        f"{DNS}/zone-a/changes",
        {
            "additions": [
                {"name": "www.zone-a.test.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.1"]},
            ]
        },
    )
    got = await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/rrsets/www.zone-a.test./A")
    assert got.json()["rrdatas"] == ["192.0.2.1"]
    patched = await google.send(
        DNS_AUD,
        "PATCH",
        f"{DNS}/zone-a/rrsets/www.zone-a.test./A",
        {"ttl": 600, "rrdatas": ["192.0.2.9"]},
    )
    assert patched.status_code == 200, patched.text
    assert (await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/rrsets/www.zone-a.test./A")).json()[
        "ttl"
    ] == 600
    apex_ns = await google.send(
        DNS_AUD,
        "POST",
        f"{DNS}/zone-a/changes",
        {
            "additions": [
                {"name": "zone-a.test.", "type": "NS", "ttl": 300, "rrdatas": ["ns.test."]},
            ]
        },
    )
    assert apex_ns.status_code == 400
    soa = await google.send(
        DNS_AUD,
        "POST",
        f"{DNS}/zone-a/changes",
        {
            "additions": [
                {"name": "x.zone-a.test.", "type": "SOA", "ttl": 300, "rrdatas": ["a b"]},
            ]
        },
    )
    assert soa.status_code == 400
    clash = await google.send(
        DNS_AUD,
        "POST",
        f"{DNS}/zone-a/changes",
        {
            "additions": [
                {"name": "www.zone-a.test.", "type": "CNAME", "ttl": 300, "rrdatas": ["x.test."]},
            ]
        },
    )
    assert clash.status_code == 400
    assert (
        await google.send(DNS_AUD, "DELETE", f"{DNS}/zone-a/rrsets/www.zone-a.test./A")
    ).status_code == 200
    assert (
        await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/rrsets/www.zone-a.test./A")
    ).status_code == 404


async def test_a_zone_with_records_is_not_deleted_and_its_operations_are_read(
    google: Google,
) -> None:
    await google.send(DNS_AUD, "POST", DNS, {"name": "zone-a", "dnsName": "zone-a.test."})
    patched = await google.send(DNS_AUD, "PATCH", f"{DNS}/zone-a", {"description": "x"})
    op_id = patched.json()["id"]
    ops = await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/operations")
    assert op_id in [item["id"] for item in ops.json()["operations"]]
    assert (
        await google.send(DNS_AUD, "GET", f"{DNS}/zone-a/operations/{op_id}")
    ).status_code == 200
    assert (await google.send(DNS_AUD, "GET", "/dns/v1/projects/p1/operations")).status_code == 200
    assert (
        await google.send(DNS_AUD, "GET", f"/dns/v1/projects/p1/operations/{op_id}")
    ).status_code == 200
    assert (
        await google.send(DNS_AUD, "POST", f"/dns/v1/projects/p1/operations/{op_id}:cancel")
    ).status_code == 400
    await google.send(
        DNS_AUD,
        "POST",
        f"{DNS}/zone-a/changes",
        {
            "additions": [
                {"name": "www.zone-a.test.", "type": "A", "ttl": 300, "rrdatas": ["192.0.2.1"]},
            ]
        },
    )
    assert (await google.send(DNS_AUD, "DELETE", f"{DNS}/zone-a")).status_code == 400
    await google.send(DNS_AUD, "DELETE", f"{DNS}/zone-a/rrsets/www.zone-a.test./A")
    assert (await google.send(DNS_AUD, "DELETE", f"{DNS}/zone-a")).status_code == 200
    gone = await google.send(DNS_AUD, "GET", f"/dns/v1/projects/p1/operations/{op_id}")
    assert gone.status_code == 404, "the operations of a deleted zone go with it"


# --- Compute: load balancing ----------------------------------------------------------------


async def test_the_load_balancer_chain_is_made_read_changed_and_deleted_in_order(
    google: Google,
) -> None:
    neg = await google.send(
        COMPUTE_AUD,
        "POST",
        f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups",
        {"name": "neg-a", "networkEndpointType": "INTERNET_IP_PORT", "defaultPort": 443},
    )
    assert neg.status_code == 200, neg.text
    zonal = await google.send(
        COMPUTE_AUD, "GET", f"{COMPUTE}/p1/zones/{ZONE}/operations/{neg.json()['name']}"
    )
    assert zonal.status_code == 200, "a zonal operation is read at its zone"
    attached = await google.send(
        COMPUTE_AUD,
        "POST",
        f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups/neg-a/attachNetworkEndpoints",
        {"networkEndpoints": [{"ipAddress": "8.8.8.8", "port": 443}]},
    )
    assert attached.status_code == 200, attached.text
    listed = await google.send(
        COMPUTE_AUD,
        "POST",
        f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups/neg-a/listNetworkEndpoints",
    )
    assert listed.json()["items"][0]["networkEndpoint"]["ipAddress"] == "8.8.8.8"
    detached = await google.send(
        COMPUTE_AUD,
        "POST",
        f"{COMPUTE}/p1/zones/{ZONE}/networkEndpointGroups/neg-a/detachNetworkEndpoints",
        {"networkEndpoints": [{"ipAddress": "1.1.1.1", "port": 443}]},
    )
    assert detached.status_code == 400, "an endpoint not in the group cannot be detached"
    group = f"{BASE_COMPUTE}/zones/{ZONE}/networkEndpointGroups/neg-a"
    service = {"name": "svc-a", "protocol": "HTTPS", "backends": [{"group": group}]}
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/backendServices", service)
    ).status_code == 200
    assert (
        await google.send(
            COMPUTE_AUD,
            "POST",
            f"{COMPUTE}/p1/global/backendServices",
            {"name": "svc-http", "protocol": "HTTP"},
        )
    ).status_code == 501
    assert (
        await google.send(
            COMPUTE_AUD,
            "POST",
            f"{COMPUTE}/p1/global/backendServices",
            {"name": "svc-hc", "protocol": "HTTPS", "healthChecks": ["x"]},
        )
    ).status_code == 501
    svc = f"{BASE_COMPUTE}/global/backendServices/svc-a"
    url_map = {"name": "map-a", "defaultService": svc}
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/urlMaps", url_map)
    ).status_code == 200
    assert (
        await google.send(
            COMPUTE_AUD, "PATCH", f"{COMPUTE}/p1/global/urlMaps/map-a", {"description": "d"}
        )
    ).status_code == 200
    assert (
        await google.send(
            COMPUTE_AUD,
            "POST",
            f"{COMPUTE}/p1/global/urlMaps",
            {"name": "map-x", "defaultService": svc, "tests": [{}]},
        )
    ).status_code == 501
    proxy = {
        "name": "proxy-a",
        "urlMap": f"{BASE_COMPUTE}/global/urlMaps/map-a",
        "httpKeepAliveTimeoutSec": 610,
    }
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/targetHttpProxies", proxy)
    ).status_code == 200
    bad_keep = {
        "name": "proxy-b",
        "urlMap": f"{BASE_COMPUTE}/global/urlMaps/map-a",
        "httpKeepAliveTimeoutSec": "x",
    }
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/targetHttpProxies", bad_keep)
    ).status_code == 400
    rule = {
        "name": "rule-a",
        "portRange": "8080",
        "labels": {"env": "test"},
        "target": f"{BASE_COMPUTE}/global/targetHttpProxies/proxy-a",
    }
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/forwardingRules", rule)
    ).status_code == 200
    bad_labels = {**rule, "name": "rule-b", "labels": "env"}
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/forwardingRules", bad_labels)
    ).status_code == 400
    ranged = {**rule, "name": "rule-c", "portRange": "8000-8100"}
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/forwardingRules", ranged)
    ).status_code == 501
    assert (await google.send(COMPUTE_AUD, "GET", f"{COMPUTE}/p1/global/forwardingRules")).json()[
        "items"
    ]
    assert (
        await google.send(
            COMPUTE_AUD,
            "PATCH",
            f"{COMPUTE}/p1/global/forwardingRules/rule-a",
            {"labels": {"env": "prod"}},
        )
    ).status_code == 200
    assert (
        await google.send(
            COMPUTE_AUD,
            "PUT",
            f"{COMPUTE}/p1/global/forwardingRules/rule-a",
            {**rule, "portRange": "8081"},
        )
    ).status_code == 200
    map_b = {"name": "map-b", "defaultService": svc}
    assert (
        await google.send(COMPUTE_AUD, "POST", f"{COMPUTE}/p1/global/urlMaps", map_b)
    ).status_code == 200
    moved = await google.send(
        COMPUTE_AUD,
        "POST",
        f"{COMPUTE}/p1/targetHttpProxies/proxy-a/setUrlMap",
        {"urlMap": f"{BASE_COMPUTE}/global/urlMaps/map-b"},
    )
    assert moved.status_code == 200, moved.text
    assert (
        await google.send(COMPUTE_AUD, "DELETE", f"{COMPUTE}/p1/global/urlMaps/map-b")
    ).status_code == 400
    https = await google.send(COMPUTE_AUD, "GET", f"{COMPUTE}/p1/global/targetHttpsProxies")
    assert https.status_code == 501
    assert (
        await google.send(COMPUTE_AUD, "GET", f"{COMPUTE}/p1/global/operations")
    ).status_code == 200
    assert (
        await google.send(COMPUTE_AUD, "DELETE", f"{COMPUTE}/p1/global/forwardingRules/rule-a")
    ).status_code == 200
    assert (
        await google.send(COMPUTE_AUD, "DELETE", f"{COMPUTE}/p1/global/targetHttpProxies/proxy-a")
    ).status_code == 200
    assert (
        await google.send(COMPUTE_AUD, "DELETE", f"{COMPUTE}/p1/global/urlMaps/map-a")
    ).status_code == 200


async def test_a_self_managed_ssl_certificate_is_kept_and_its_key_is_never_shown(
    google: Google,
) -> None:
    cert, key = leaf_pair("app.example.test")
    made = await google.send(
        COMPUTE_AUD,
        "POST",
        f"{COMPUTE}/p1/global/sslCertificates",
        {"name": "ssl-a", "certificate": cert, "privateKey": key},
    )
    assert made.status_code == 200, made.text
    assert "PRIVATE KEY" not in json.dumps(
        (await google.send(COMPUTE_AUD, "GET", f"{COMPUTE}/p1/global/sslCertificates/ssl-a")).json()
    )
    assert (
        await google.send(COMPUTE_AUD, "DELETE", f"{COMPUTE}/p1/global/sslCertificates/ssl-a")
    ).status_code == 200


# --- API Gateway ----------------------------------------------------------------------------


async def test_an_api_config_and_gateway_are_made_read_changed_and_removed_in_order(
    google: Google,
) -> None:
    assert (
        await google.send(GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-a", {"displayName": "A"})
    ).status_code == 200
    assert (
        await google.send(GATEWAY_AUD, "PATCH", f"{GATEWAY}/apis/api-a", {"displayName": "B"})
    ).status_code == 200
    assert (await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/apis/api-a")).json()[
        "displayName"
    ] == "B"
    assert (await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/apis")).json()["apis"]
    refused_api = await google.send(
        GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-x", {"managedService": "s"}
    )
    assert refused_api.status_code == 501
    doc = {
        "openapiDocuments": [{"document": {"path": "openapi.json", "contents": openapi_contents()}}]
    }
    config = await google.send(
        GATEWAY_AUD, "POST", f"{GATEWAY}/apis/api-a/configs?apiConfigId=cfg-a", doc
    )
    assert config.status_code == 200, config.text
    assert (
        await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/apis/api-a/configs/cfg-a")
    ).status_code == 200
    assert (await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/apis/api-a/configs")).json()[
        "apiConfigs"
    ]
    assert (
        await google.send(
            GATEWAY_AUD, "PATCH", f"{GATEWAY}/apis/api-a/configs/cfg-a", {"displayName": "C"}
        )
    ).status_code == 200
    documents = await google.send(GATEWAY_AUD, "PATCH", f"{GATEWAY}/apis/api-a/configs/cfg-a", doc)
    assert documents.status_code == 400
    grpc = await google.send(
        GATEWAY_AUD, "PATCH", f"{GATEWAY}/apis/api-a/configs/cfg-a", {"grpcServices": [{}]}
    )
    assert grpc.status_code == 501, "a field this machine does not run is refused, not ignored"
    ptr = "projects/p1/locations/global/apis/api-a/configs/cfg-a"
    gateway = await google.send(
        GATEWAY_AUD, "POST", f"{GATEWAY}/gateways?gatewayId=gw-a", {"apiConfig": ptr}
    )
    assert gateway.status_code == 200, gateway.text
    assert (await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/gateways/gw-a")).status_code == 200
    assert (await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/gateways")).json()["gateways"]
    assert (
        await google.send(GATEWAY_AUD, "PATCH", f"{GATEWAY}/gateways/gw-a", {"displayName": "x"})
    ).status_code == 200
    in_use = await google.send(GATEWAY_AUD, "DELETE", f"{GATEWAY}/apis/api-a/configs/cfg-a")
    assert in_use.status_code == 400
    assert (await google.send(GATEWAY_AUD, "DELETE", f"{GATEWAY}/apis/api-a")).status_code == 400
    assert (await google.send(GATEWAY_AUD, "DELETE", f"{GATEWAY}/gateways/gw-a")).status_code == 200
    assert (
        await google.send(GATEWAY_AUD, "DELETE", f"{GATEWAY}/apis/api-a/configs/cfg-a")
    ).status_code == 200
    assert (await google.send(GATEWAY_AUD, "DELETE", f"{GATEWAY}/apis/api-a")).status_code == 200


async def test_a_gateway_operation_is_read_listed_and_not_cancelled(google: Google) -> None:
    made = await google.send(
        GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-a", {"displayName": "A"}
    )
    name = made.json()["name"]
    assert (await google.send(GATEWAY_AUD, "GET", f"/v1/{name}")).status_code == 200
    listed = await google.send(
        GATEWAY_AUD, "GET", f"{GATEWAY}/operations", host="apigateway.localhost"
    )
    assert listed.json()["operations"]
    cancel = await google.send(GATEWAY_AUD, "POST", f"/v1/{name}:cancel")
    assert cancel.status_code == 400
    assert (await google.send(GATEWAY_AUD, "DELETE", f"/v1/{name}")).status_code == 200
    assert (await google.send(GATEWAY_AUD, "GET", f"/v1/{name}")).status_code == 404


# --- Certificate Manager --------------------------------------------------------------------


async def test_certificates_and_maps_and_entries_are_made_read_changed_and_removed_in_order(
    google: Google,
) -> None:
    cert, key = leaf_pair("app.example.test")
    body = {"selfManaged": {"pemCertificate": cert, "pemPrivateKey": key}}
    made = await google.send(CERT_AUD, "POST", f"{CERTS}/certificates?certificateId=cert-a", body)
    assert made.status_code == 200, made.text
    assert "PRIVATE KEY" not in json.dumps(
        (await google.send(CERT_AUD, "GET", f"{CERTS}/certificates/cert-a")).json()
    )
    assert (await google.send(CERT_AUD, "GET", f"{CERTS}/certificates")).json()["certificates"]
    assert (
        await google.send(CERT_AUD, "PATCH", f"{CERTS}/certificates/cert-a", {"description": "d"})
    ).status_code == 200
    scope = await google.send(
        CERT_AUD, "PATCH", f"{CERTS}/certificates/cert-a", {"scope": "EDGE_CACHE"}
    )
    assert scope.status_code == 400
    assert (
        await google.send(
            CERT_AUD,
            "POST",
            f"{CERTS}/certificateMaps?certificateMapId=map-a",
            {"description": "m"},
        )
    ).status_code == 200
    assert (await google.send(CERT_AUD, "GET", f"{CERTS}/certificateMaps/map-a")).status_code == 200
    assert (await google.send(CERT_AUD, "GET", f"{CERTS}/certificateMaps")).json()[
        "certificateMaps"
    ]
    assert (
        await google.send(CERT_AUD, "PATCH", f"{CERTS}/certificateMaps/map-a", {"description": "e"})
    ).status_code == 200
    gclb = await google.send(
        CERT_AUD, "PATCH", f"{CERTS}/certificateMaps/map-a", {"gclbTargets": [{}]}
    )
    assert gclb.status_code == 501, "a refused field on a patch is refused, not ignored"
    cert_name = "projects/p1/locations/global/certificates/cert-a"
    entry = {"hostname": "app.example.test", "certificates": [cert_name]}
    made_entry = await google.send(
        CERT_AUD,
        "POST",
        f"{CERTS}/certificateMaps/map-a/certificateMapEntries?certificateMapEntryId=e-a",
        entry,
    )
    assert made_entry.status_code == 200, made_entry.text
    primary = {"matcher": "PRIMARY", "certificates": [cert_name]}
    assert (
        await google.send(
            CERT_AUD,
            "POST",
            f"{CERTS}/certificateMaps/map-a/certificateMapEntries?certificateMapEntryId=e-p",
            primary,
        )
    ).status_code == 200
    both = {"hostname": "x.example.test", "matcher": "PRIMARY", "certificates": [cert_name]}
    assert (
        await google.send(
            CERT_AUD,
            "POST",
            f"{CERTS}/certificateMaps/map-a/certificateMapEntries?certificateMapEntryId=e-b",
            both,
        )
    ).status_code == 400
    listed = await google.send(
        CERT_AUD, "GET", f"{CERTS}/certificateMaps/map-a/certificateMapEntries"
    )
    assert len(listed.json()["certificateMapEntries"]) == 2
    assert (
        await google.send(
            CERT_AUD, "GET", f"{CERTS}/certificateMaps/map-a/certificateMapEntries/e-a"
        )
    ).status_code == 200
    patched = await google.send(
        CERT_AUD,
        "PATCH",
        f"{CERTS}/certificateMaps/map-a/certificateMapEntries/e-a",
        {"description": "x"},
    )
    assert patched.status_code == 200, patched.text
    assert (
        await google.send(CERT_AUD, "DELETE", f"{CERTS}/certificates/cert-a")
    ).status_code == 400
    assert (
        await google.send(CERT_AUD, "DELETE", f"{CERTS}/certificateMaps/map-a")
    ).status_code == 400
    for entry_name in ("e-a", "e-p"):
        path = f"{CERTS}/certificateMaps/map-a/certificateMapEntries/{entry_name}"
        assert (await google.send(CERT_AUD, "DELETE", path)).status_code == 200
    assert (
        await google.send(CERT_AUD, "DELETE", f"{CERTS}/certificateMaps/map-a")
    ).status_code == 200
    assert (
        await google.send(CERT_AUD, "DELETE", f"{CERTS}/certificates/cert-a")
    ).status_code == 200


async def test_a_certificate_operation_is_read_with_a_certificate_manager_token(
    google: Google,
) -> None:
    made = await google.send(
        CERT_AUD, "POST", f"{CERTS}/certificateMaps?certificateMapId=map-o", {}
    )
    name = made.json()["name"]
    assert (await google.send(CERT_AUD, "GET", f"/v1/{name}")).status_code == 200, (
        "the poll is accepted"
    )
    assert (await google.send(CERT_AUD, "POST", f"/v1/{name}:cancel")).status_code == 400
    assert (await google.send(CERT_AUD, "DELETE", f"/v1/{name}")).status_code == 200


async def test_an_issuance_config_and_a_trust_config_refuse_the_fields_they_do_not_run(
    google: Google,
) -> None:
    issuer = f"{CERTS}/certificateIssuanceConfigs?certificateIssuanceConfigId=rsa-90"
    made = await google.send(
        CERT_AUD,
        "POST",
        issuer,
        {"keyAlgorithm": "RSA_2048", "lifetime": "7776000s", "rotationWindowPercentage": 66},
    )
    assert made.status_code == 200, made.text
    assert (
        await google.send(
            CERT_AUD,
            "POST",
            f"{CERTS}/certificateIssuanceConfigs?certificateIssuanceConfigId=x",
            {"keyAlgorithm": "RSA_4096", "lifetime": "7776000s", "rotationWindowPercentage": 66},
        )
    ).status_code == 400
    ca_patch = await google.send(
        CERT_AUD,
        "PATCH",
        f"{CERTS}/certificateIssuanceConfigs/rsa-90",
        {"certificateAuthorityConfig": {"x": 1}},
    )
    assert ca_patch.status_code == 501
    trust = {"trustStores": [{"trustAnchors": [{"pemCertificate": ca_pem("Test Root")}]}]}
    created = await google.send(
        CERT_AUD, "POST", f"{CERTS}/trustConfigs?trustConfigId=trust-a", trust
    )
    assert created.status_code == 200, created.text
    assert (await google.send(CERT_AUD, "GET", f"{CERTS}/trustConfigs/trust-a")).status_code == 200
    allowed = await google.send(
        CERT_AUD, "PATCH", f"{CERTS}/trustConfigs/trust-a", {"allowlistedCertificates": [{}]}
    )
    assert allowed.status_code == 501
    assert (
        await google.send(CERT_AUD, "PATCH", f"{CERTS}/trustConfigs/trust-a", trust)
    ).status_code == 200
    assert (
        await google.send(CERT_AUD, "DELETE", f"{CERTS}/trustConfigs/trust-a")
    ).status_code == 200
    assert (
        await google.send(CERT_AUD, "DELETE", f"{CERTS}/certificateIssuanceConfigs/rsa-90")
    ).status_code == 200
