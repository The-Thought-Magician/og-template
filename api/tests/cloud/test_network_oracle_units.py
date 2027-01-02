"""The Oracle network part's pure pieces: the switches, the gateway specification, the backends and
listeners, the proxy's routing, the DNS zones and record names, the certificate checks, and the
route table. No database and no network; the calls of a whole server are in
test_network_oracle_routes.py."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.cloud.call import Refused
from app.cloud.network import (
    oracle,
    oracle_backends,
    oracle_certs,
    oracle_common,
    oracle_dns,
    oracle_proxy,
    oracle_records,
    oracle_specs,
    proxy,
)
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_oracle import OracleNetworkSettings, oracle_network_settings

FLAGS = (
    "ORACLE_NETWORK_GATEWAYS_ENABLED",
    "ORACLE_NETWORK_BALANCERS_ENABLED",
    "ORACLE_NETWORK_DNS_ENABLED",
    "ORACLE_NETWORK_CERTIFICATES_ENABLED",
    "ORACLE_NETWORK_LOCAL_TARGETS",
)


@pytest.fixture
def switched(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every switch on, and loopback targets allowed, for the checks that need them."""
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


class FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def scalars(self) -> Iterator[Any]:
        return iter(self.rows)


class FakeSession:
    """Answers each query with the rows of the table its SQL names."""

    def __init__(self, tables: dict[str, list[Any]]) -> None:
        self.tables = tables

    async def execute(self, query: Any) -> FakeResult:
        text = str(query)
        for name, rows in self.tables.items():
            if name in text:
                return FakeResult(rows)
        return FakeResult([])


def http_route(path: str = "/pets/{id}", url: str = "http://127.0.0.1:9000") -> dict[str, Any]:
    backend = {"type": "HTTP_BACKEND", "url": url}
    return {"path": path, "methods": ["GET"], "backend": backend}


def stock_route(path: str = "/health", status: int = 200) -> dict[str, Any]:
    backend = {
        "type": "STOCK_RESPONSE_BACKEND",
        "status": status,
        "body": "ok",
        "headers": [{"name": "Content-Type", "value": "text/plain"}],
    }
    return {"path": path, "methods": ["GET"], "backend": backend}


def spec(*routes: dict[str, Any]) -> dict[str, Any]:
    return {"routes": list(routes)}


def balancer() -> dict[str, Any]:
    return {
        "dnsName": "lb-abc.local",
        "backendSets": {
            "web": {"backends": [{"ipAddress": "127.0.0.1", "port": 8080}]},
            "empty": {"backends": []},
        },
        "hostnames": {"site": {"name": "site", "hostname": "www.example.com"}},
        "listeners": {
            "http": {"name": "http", "port": 80, "defaultBackendSetName": "web",
                     "hostnameNames": ["site"]},
            "spare": {"name": "spare", "port": 81, "defaultBackendSetName": "empty",
                      "hostnameNames": []},
        },
    }  # fmt: skip


def test_every_switch_is_off_by_default() -> None:
    found = OracleNetworkSettings(_env_file=None)  # type: ignore[call-arg]
    assert not found.oracle_network_gateways_enabled
    assert not found.oracle_network_balancers_enabled
    assert not found.oracle_network_dns_enabled
    assert not found.oracle_network_certificates_enabled
    assert not found.oracle_network_local_targets


def test_a_refused_switch_names_the_variable_to_set(switched_off: None) -> None:
    with pytest.raises(Refused) as refused:
        oracle_common.switched_on("oracle_network_dns_enabled", "ORACLE_NETWORK_DNS_ENABLED")
    assert "ORACLE_NETWORK_DNS_ENABLED=true" in refused.value.message
    assert refused.value.status == 400


def test_a_switch_that_is_on_lets_the_call_through(switched: None) -> None:
    oracle_common.switched_on("oracle_network_dns_enabled", "ORACLE_NETWORK_DNS_ENABLED")


def test_a_specification_keeps_only_what_is_built(switched: None) -> None:
    built = oracle_specs.normalize(spec(http_route(), stock_route()), local=True)
    assert built["routes"][0]["methods"] == ["GET"]
    assert built["routes"][1]["backend"]["contentType"] == "text/plain"


@pytest.mark.parametrize(
    "value",
    [
        {**spec(http_route()), "requestPolicies": {"authentication": {}}},
        {"routes": []},
        spec({**http_route(), "path": "/../secret"}),
        spec({**http_route(), "methods": ["FETCH"]}),
        spec({**http_route(), "methods": []}),
        spec({"path": "/x", "methods": ["GET"]}),
        spec({**http_route(), "backend": {"type": "WHAT"}}),
        spec(
            {
                "path": "/x",
                "methods": ["GET"],
                "backend": {"type": "ORACLE_FUNCTIONS_BACKEND", "functionId": "f"},
            }
        ),
        spec(stock_route(status=42)),
        spec(
            {
                **stock_route(),
                "backend": {
                    "type": "STOCK_RESPONSE_BACKEND",
                    "status": 200,
                    "headers": [{"name": "X-Foo", "value": "1"}],
                },
            }
        ),
        spec(
            {
                **http_route(),
                "backend": {
                    "type": "HTTP_BACKEND",
                    "url": "http://127.0.0.1:9",
                    "connectTimeoutInSeconds": 5,
                },
            }
        ),
        spec(http_route(url="https://10.0.0.5/x")),
    ],
)
def test_a_specification_refuses_what_is_not_built(value: Any, switched: None) -> None:
    with pytest.raises(Refused) as refused:
        oracle_specs.normalize(value, local=False)
    assert refused.value.status == 400


def test_the_more_literal_route_is_tried_first(switched: None) -> None:
    built = oracle_specs.normalize(
        spec(http_route("/pets/{id}"), stock_route("/pets/special")), local=True
    )
    templates = [route.template for route in oracle_specs.routes_of(built, "/v1")]
    assert templates == ["/v1/pets/special", "/v1/pets/{id}"]


@pytest.mark.parametrize(("value", "prefix"), [("/", ""), ("/v1/", "/v1"), ("/v1", "/v1")])
def test_a_path_prefix_is_kept_without_its_last_slash(value: str, prefix: str) -> None:
    assert oracle_specs.check_prefix(value) == prefix


@pytest.mark.parametrize("value", ["v1", "/a/../b", 7])
def test_a_bad_path_prefix_is_refused(value: Any) -> None:
    with pytest.raises(Refused):
        oracle_specs.check_prefix(value)


def test_a_backend_keeps_its_name_and_address(switched: None) -> None:
    stored = oracle_backends.backend_doc({"ipAddress": "127.0.0.1", "port": 8080}, local=True)
    assert stored["name"] == "127.0.0.1:8080"
    assert stored["weight"] == 1


@pytest.mark.parametrize(
    "value",
    [
        {"ipAddress": "127.0.0.1", "port": 8080, "weight": 2},
        {"ipAddress": "127.0.0.1", "port": 8080, "maxConnections": 5},
        {"ipAddress": "not-an-ip", "port": 8080},
        {"ipAddress": "127.0.0.1", "port": 0},
        {"ipAddress": "127.0.0.1", "port": True},
        {"port": 8080},
        "not an object",
    ],
)
def test_a_bad_backend_is_refused(value: Any, switched: None) -> None:
    with pytest.raises(Refused):
        oracle_backends.backend_doc(value, local=True)


def test_a_private_backend_is_refused_unless_local_targets_are_allowed(switched_off: None) -> None:
    with pytest.raises(Refused):
        oracle_backends.backend_doc({"ipAddress": "10.0.0.5", "port": 8080}, local=False)


def test_a_backend_set_keeps_round_robin_only(switched: None) -> None:
    kept = oracle_backends.backend_set_doc("web", {"backends": []}, local=True)
    assert kept["policy"] == "ROUND_ROBIN"
    with pytest.raises(Refused):
        oracle_backends.backend_set_doc("web", {"policy": "LEAST_CONNECTIONS"}, local=True)
    with pytest.raises(Refused):
        oracle_backends.backend_set_doc("web", {"sslConfiguration": {"x": 1}}, local=True)
    with pytest.raises(Refused):
        oracle_backends.backend_set_doc("web", {"backends": "nope"}, local=True)


def test_a_listener_forwards_to_its_backends_and_answers_503_without_any(switched: None) -> None:
    found = oracle_proxy.listeners_of(balancer())
    assert set(found) == {"www.example.com:80", "lb-abc.local:81"}
    assert found["www.example.com:80"][0].action == proxy.Forward(("http://127.0.0.1:8080",))
    assert isinstance(found["lb-abc.local:81"][0].action, proxy.Fixed)
    assert found["lb-abc.local:81"][0].action.status == 503


async def test_the_routing_has_each_deployment_and_each_listener(switched: None) -> None:
    built = oracle_specs.normalize(spec(http_route("/pets/{id}"), stock_route("/pets/x")), True)
    rows = {
        "network_oracle_deployments": [
            SimpleNamespace(
                id="dep1", gateway_id="gw1", doc={"pathPrefix": "/v1", "specification": built}
            )
        ],
        "network_oracle_balancers": [SimpleNamespace(doc=balancer())],
    }
    routed = await oracle_proxy.config(FakeSession(rows))  # type: ignore[arg-type]
    assert [route.template for route in routed.gateways["gw1/dep1"]][0] == "/v1/pets/x"
    assert "www.example.com:80" in routed.listeners


def test_a_deployment_address_is_on_the_proxy_port() -> None:
    port = network_settings().network_proxy_port
    found = oracle_proxy.endpoint("gw1", "dep1", "/v1")
    assert found == f"http://127.0.0.1:{port}/gateway/gw1/dep1/v1"


def test_a_zone_name_is_lower_case_with_its_dot() -> None:
    assert oracle_dns.zone_name("Example.COM.") == "example.com."


def test_a_name_must_be_inside_its_zone() -> None:
    assert oracle_records._name_in("example.com.", "WWW.example.com") == "www.example.com."
    assert oracle_records._name_in("example.com.", "example.com") == "example.com."
    with pytest.raises(Refused):
        oracle_records._name_in("example.com.", "other.net")


def test_the_apex_ns_and_soa_are_refused_in_a_call() -> None:
    with pytest.raises(Refused):
        oracle_records._apex_check("example.com.", "example.com.", "NS")
    oracle_records._apex_check("example.com.", "www.example.com.", "NS")


def test_records_group_into_sets_with_one_ttl(switched: None) -> None:
    items = [
        {"domain": "WWW.Example.com", "rtype": "a", "ttl": 60, "rdata": "192.0.2.1"},
        {"domain": "www.example.com", "rtype": "A", "ttl": 60, "rdata": "192.0.2.2"},
    ]
    sets = oracle_records._group("example.com.", items)
    assert sets == {("www.example.com.", "A"): (60, ["192.0.2.1", "192.0.2.2"])}
    items[1]["ttl"] = 90
    with pytest.raises(Refused):
        oracle_records._group("example.com.", items)


@pytest.mark.parametrize(("rtype", "ttl"), [("BOGUS", 60), ("A", -1), ("A", "60")])
def test_a_bad_record_type_or_ttl_is_refused(rtype: str, ttl: Any) -> None:
    item = {"domain": "www.example.com", "rtype": rtype, "ttl": ttl, "rdata": "x"}
    with pytest.raises(Refused):
        oracle_records._group("example.com.", [item])


def test_a_digest_is_stable_and_short() -> None:
    first = oracle_records._digest("a.example.com.", "A", 60, ["192.0.2.1"])
    assert first == oracle_records._digest("a.example.com.", "A", 60, ["192.0.2.1"])
    assert len(first) == 32


async def test_the_dns_server_reads_the_zone_and_its_records() -> None:
    zone = SimpleNamespace(id="z1", name="example.com.", serial=3)
    record = SimpleNamespace(
        domain="www.example.com.", rtype="A", ttl=300, rdata=["192.0.2.1"], zone_id="z1"
    )
    session = FakeSession({"network_oracle_zones": [zone], "network_oracle_records": [record]})
    found = await oracle_dns.zones(session)  # type: ignore[arg-type]
    assert [each.name for each in found] == ["example.com."]
    rrsets = found[0].rrsets
    assert rrsets[("www.example.com.", 1)] == (300, ["192.0.2.1"])
    assert ("example.com.", 6) in rrsets
    assert ("example.com.", 2) in rrsets


def test_a_name_of_a_certificate_needs_a_common_name() -> None:
    names = oracle_certs._names({"commonName": "a.example.com"}, [{"type": "DNS", "value": "b"}])
    assert names == ["a.example.com", "b"]
    with pytest.raises(Refused):
        oracle_certs._names({}, None)
    with pytest.raises(Refused):
        oracle_certs._names({"commonName": "a"}, [{"type": "IP", "value": "10.0.0.1"}])


def test_a_time_must_be_a_time() -> None:
    assert oracle_certs._when("2030-01-01T00:00:00Z").tzinfo is not None
    with pytest.raises(Refused):
        oracle_certs._when("next tuesday")
    with pytest.raises(Refused):
        oracle_certs._when(7)


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cert_pem(key: rsa.RSAPrivateKey) -> str:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "a.example.com")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _key_pem(key: rsa.RSAPrivateKey) -> str:
    encoding = serialization.Encoding.PEM
    form = serialization.PrivateFormat.PKCS8
    return key.private_bytes(encoding, form, serialization.NoEncryption()).decode()


def test_a_certificate_and_its_key_must_match() -> None:
    first, second = _key(), _key()
    cert, key = oracle_certs._load(_cert_pem(first), _key_pem(first))
    assert cert.subject is not None and key
    with pytest.raises(Refused):
        oracle_certs._load(_cert_pem(first), _key_pem(second))
    with pytest.raises(Refused):
        oracle_certs._load("not a certificate", _key_pem(first))


def test_a_validity_sets_the_days_and_has_limits(switched: None) -> None:
    later = (datetime.now(UTC) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert 9 <= oracle_certs._days({"validity": {"timeOfValidityNotAfter": later}}) <= 10
    assert oracle_certs._days({}) == 90
    with pytest.raises(Refused):
        oracle_certs._days({"validity": {"timeOfValidityNotBefore": later}})
    past = (datetime.now(UTC) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with pytest.raises(Refused):
        oracle_certs._days({"validity": {"timeOfValidityNotAfter": past}})


def test_the_route_table_claims_only_its_four_roots() -> None:
    assert oracle.matches("/20190501/gateways", "", {})
    assert oracle.matches("/20170115/loadBalancers", "", {})
    assert oracle.matches("/20180115/zones", "", {})
    assert oracle.matches("/20210224/certificates", "", {})
    assert not oracle.matches("/20181201/topics", "", {})
    assert not oracle.matches("/20170115", "", {})


def test_every_route_has_one_method_and_one_pattern() -> None:
    seen = [(route.method, route.pattern.pattern) for route in oracle.ROUTES]
    assert len(seen) == len(set(seen))
    assert {route.method for route in oracle.ROUTES} <= {"GET", "POST", "PUT", "PATCH", "DELETE"}


@pytest.mark.parametrize("route", oracle.REFUSED, ids=lambda route: route.pattern.pattern[:60])
async def test_a_refused_operation_says_it_is_not_built(route: oracle.Route) -> None:
    with pytest.raises(Refused) as refused:
        await route.handler(None)  # type: ignore[arg-type]
    assert "is not built in this server" in refused.value.message
    assert refused.value.status == 400


def test_a_repeated_query_parameter_is_refused() -> None:
    assert oracle._query("limit=2&page=x") == {"limit": "2", "page": "x"}
    with pytest.raises(Refused):
        oracle._query("limit=2&limit=3")


def test_a_refusal_is_rendered_in_oracle_shape() -> None:
    rendered = oracle.render(Refused("NotFound", "Nothing here.", 404), "req-1")
    assert rendered.status_code == 404
    assert rendered.headers["opc-request-id"] == "req-1"


def test_a_display_name_is_checked() -> None:
    assert oracle_common.display_name({"displayName": "web-1"}, required=True) == "web-1"
    assert oracle_common.display_name({}, required=False) is None
    with pytest.raises(Refused):
        oracle_common.display_name({"displayName": "has space"}, required=True)
    with pytest.raises(Refused):
        oracle_common.display_name({}, required=True)


def test_a_field_we_do_not_build_is_refused_when_it_is_sent() -> None:
    oracle_common.refuse_fields({"x": None, "y": False, "z": ""}, ["x", "y", "z"], "Option")
    with pytest.raises(Refused):
        oracle_common.refuse_fields({"x": 1}, ["x"], "Option")


def test_a_list_of_names_is_checked_in_size_and_type() -> None:
    assert oracle_common.text_list(None, "names", 2) == []
    assert oracle_common.text_list(["a"], "names", 2) == ["a"]
    for bad in ["a", [1], ["a", "b", "c"], [""]]:
        with pytest.raises(Refused):
            oracle_common.text_list(bad, "names", 2)
