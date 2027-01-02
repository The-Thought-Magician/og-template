"""Unit tests of the Google network part: the address reader, the values and filters, the target
rules, the OpenAPI reader, the DNS data and server, the key checks, and the operations. No database,
no network and no clock luck: the times are passed in or compared with a margin."""

import base64
import json
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.cloud.call import Refused
from app.cloud.network import (
    dns_server,
    google_compute,
    google_filter,
    google_openapi,
    google_ops,
    google_path,
    google_pem,
    google_refs,
    google_targets,
    google_values,
    proxy,
)
from app.cloud.network import google_dns_data as rdata
from app.cloud.network.settings_google import GoogleNetworkSettings


def _refusal(call: Any, *args: Any) -> str:
    with pytest.raises(Refused) as caught:
        call(*args)
    return caught.value.code


@pytest.fixture
def no_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The settings read a .env in the working folder; these tests run where there is none."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def local_targets(no_env_file: None, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = GoogleNetworkSettings(google_network_local_targets=True)
    monkeypatch.setattr(google_targets, "google_network_settings", lambda: settings)


def test_every_network_switch_is_off_by_default(no_env_file: None) -> None:
    settings = GoogleNetworkSettings()
    assert settings.google_network_gateways_enabled is False
    assert settings.google_network_balancers_enabled is False
    assert settings.google_network_dns_enabled is False
    assert settings.google_network_certificates_enabled is False
    assert settings.google_network_local_targets is False


# --- Addresses ------------------------------------------------------------------------------


def test_split_reads_segments_and_the_verb_of_the_last_one() -> None:
    assert google_path.split("/dns/v1/projects/p/managedZones", "/dns/v1/") == (
        ["projects", "p", "managedZones"],
        "",
    )
    segments, verb = google_path.split("/v1/projects/p/operations/net-1:cancel", "/v1/") or ([], "")
    assert segments[-1] == "net-1"
    assert verb == "cancel"


def test_split_refuses_an_empty_segment_and_an_address_outside_the_prefix() -> None:
    assert google_path.split("/dns/v1/projects//x", "/dns/v1/") is None
    assert google_path.split("/compute/v1/x", "/dns/v1/") is None


def test_capture_and_find_match_names_and_the_verb() -> None:
    assert google_path.capture("projects/*/zones/*", ["projects", "p", "zones", "z"]) == ["p", "z"]
    assert google_path.capture("projects/*/zones/*", ["projects", "p"]) is None
    assert google_path.capture("projects/*/zones", ["users", "p", "zones"]) is None

    async def handler(*_: Any) -> dict[str, Any]:
        return {}

    table: google_path.Table = [("POST", "projects/*/operations/*:cancel", handler)]
    found = google_path.find(table, "POST", ["projects", "p", "operations", "x"], "cancel")
    assert found is not None and found[1].names == ["p", "x"]
    assert google_path.find(table, "POST", ["projects", "p", "operations", "x"], "") is None
    assert google_path.find(table, "GET", ["projects", "p", "operations", "x"], "cancel") is None


def test_params_keep_the_first_value_of_a_repeated_name() -> None:
    assert google_path.params("a=1&a=2&b=") == {"a": "1", "b": ""}


# --- Values ---------------------------------------------------------------------------------


def test_page_token_round_trips_and_a_bad_one_is_refused() -> None:
    assert google_values.page_token_in(None) is None
    assert google_values.page_token_in(google_values.page_token_out("name-a")) == "name-a"
    assert _refusal(google_values.page_token_in, "!!!") == "INVALID_ARGUMENT"
    bad = base64.urlsafe_b64encode(b'{"after": 3}').decode()
    assert _refusal(google_values.page_token_in, bad) == "INVALID_ARGUMENT"


def test_page_size_has_a_default_and_a_cap() -> None:
    assert google_values.page_size(None) == google_values.DEFAULT_PAGE
    assert google_values.page_size("5000") == google_values.MAX_PAGE
    assert _refusal(google_values.page_size, "0") == "INVALID_ARGUMENT"
    assert _refusal(google_values.page_size, "x") == "INVALID_ARGUMENT"


def test_a_key_without_a_prefix_may_use_nothing_and_an_empty_prefix_everything() -> None:
    assert google_values.allowed(None, "anything") is False
    assert google_values.allowed("", "anything") is True
    assert google_values.allowed("app-", "app-1") is True
    assert google_values.allowed("app-", "other") is False


def test_names_are_checked_and_refusals_carry_google_codes() -> None:
    google_values.check_name("good-name", "zone")
    assert _refusal(google_values.check_name, "Bad_Name", "zone") == "INVALID_ARGUMENT"
    assert google_values.not_built("why").status == 501
    assert google_values.missing("zone", "z").status == 404
    assert google_values.exists("zone", "z").status == 409
    assert google_values.precondition("x").status == 400


def test_refused_fields_pass_the_defaults_and_refuse_a_set_feature() -> None:
    google_values.refused_field({"enableCDN": False, "sessionAffinity": "NONE"})
    with pytest.raises(Refused) as caught:
        google_values.refused_field({"enableCDN": True})
    assert caught.value.code == "UNIMPLEMENTED"


def test_json_body_takes_an_object_and_refuses_the_rest() -> None:
    assert google_values.json_body(b"", 100) == {}
    assert google_values.json_body(b'{"a": 1}', 100) == {"a": 1}
    assert _refusal(google_values.json_body, b"[1]", 100) == "INVALID_ARGUMENT"
    assert _refusal(google_values.json_body, b"{", 100) == "INVALID_ARGUMENT"
    assert _refusal(google_values.json_body, b"{}", 1) == "INVALID_ARGUMENT"


def test_stamp_is_rfc_3339_in_utc() -> None:
    assert (
        google_values.stamp(datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)) == "2027-01-02T03:04:05.000Z"
    )


# --- Filters --------------------------------------------------------------------------------


def test_filter_joins_terms_with_and_compares_strings() -> None:
    keep = google_filter.parse('name eq "web" AND labels.env != prod')
    assert keep is not None
    assert keep({"name": "web", "labels": {"env": "dev"}}) is True
    assert keep({"name": "web", "labels": {"env": "prod"}}) is False
    assert keep({"name": "api", "labels": {}}) is False


def test_an_empty_filter_keeps_everything_and_unsupported_ones_are_refused() -> None:
    assert google_filter.parse(None) is None
    assert google_filter.parse("") is None
    assert _refusal(google_filter.parse, "name ~ w.*") == "UNIMPLEMENTED"
    assert _refusal(google_filter.parse, "name eq a OR name eq b") == "UNIMPLEMENTED"
    assert _refusal(google_filter.parse, "just words") == "INVALID_ARGUMENT"
    assert _refusal(google_filter.parse, "x" * 600) == "INVALID_ARGUMENT"


# --- Targets --------------------------------------------------------------------------------


def test_a_public_https_target_keeps_its_path_and_loses_its_last_slash() -> None:
    assert google_targets.address("https://example.com/api/") == "https://example.com/api"
    assert google_targets.address("https://example.com:8443") == "https://example.com:8443"


def test_a_target_with_a_login_or_a_plain_scheme_or_a_private_number_is_refused() -> None:
    assert _refusal(google_targets.address, "http://example.com") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.address, "https://u:p@example.com") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.address, "https://10.0.0.1/x") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.address, "") == "INVALID_ARGUMENT"


def test_local_targets_allow_plain_http_and_private_numbers(local_targets: None) -> None:
    assert google_targets.address("http://10.0.0.1:8080/x") == "http://10.0.0.1:8080/x"


def test_an_endpoint_needs_one_address_a_port_and_a_public_number() -> None:
    assert google_targets.endpoint("8.8.8.8", 443, "https") == "https://8.8.8.8:443"
    assert google_targets.endpoint("Example.com", 443, "https") == "https://example.com:443"
    assert _refusal(google_targets.endpoint, "10.0.0.1", 443, "https") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.endpoint, "8.8.8.8", 0, "https") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.endpoint, "8.8.8.8", 443, "ftp") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.endpoint, "8.8.8.8", 80, "http") == "INVALID_ARGUMENT"
    assert _refusal(google_targets.endpoint, "a/b", 443, "https") == "INVALID_ARGUMENT"


# --- OpenAPI --------------------------------------------------------------------------------


def _contents(document: Any) -> str:
    return base64.b64encode(json.dumps(document).encode()).decode()


def test_an_openapi_operation_becomes_a_route_that_appends_the_path() -> None:
    document = {
        "swagger": "2.0",
        "basePath": "/v1/",
        "paths": {"/pets/{id}": {"get": {"x-google-backend": {"address": "https://8.8.8.8/api"}}}},
    }
    routes = google_openapi.routes(google_openapi.document_of(_contents(document), 100000))
    assert len(routes) == 1
    assert routes[0].method == "GET"
    assert routes[0].template == "/v1/pets/{id}"
    assert routes[0].action == proxy.Forward(targets=("https://8.8.8.8/api",), append=True)


def test_a_backend_on_a_path_or_the_document_is_used_when_the_operation_has_none() -> None:
    document = {
        "swagger": "2.0",
        "x-google-backend": {"address": "https://8.8.8.8/root"},
        "paths": {
            "/a": {"x-google-backend": {"address": "https://8.8.4.4/path"}, "get": {}},
            "/b": {"post": {}},
        },
    }
    routes = google_openapi.routes(document)
    by_path = {route.template: route.action for route in routes}
    assert by_path["/a"] == proxy.Forward(targets=("https://8.8.4.4/path",), append=True)
    assert by_path["/b"] == proxy.Forward(targets=("https://8.8.8.8/root",), append=True)


def test_an_openapi_document_with_no_backend_or_a_wrong_version_is_refused() -> None:
    no_backend = {"swagger": "2.0", "paths": {"/a": {"get": {}}}}
    assert _refusal(google_openapi.routes, no_backend) == "INVALID_ARGUMENT"
    assert (
        _refusal(google_openapi.routes, {"swagger": "3.0", "paths": {"/a": {}}})
        == "INVALID_ARGUMENT"
    )
    assert _refusal(google_openapi.routes, {"swagger": "2.0", "paths": {}}) == "INVALID_ARGUMENT"


def test_an_openapi_document_refuses_yaml_bad_base64_and_features_not_run() -> None:
    assert (
        _refusal(google_openapi.document_of, base64.b64encode(b"swagger: '2.0'").decode(), 100)
        == "UNIMPLEMENTED"
    )
    assert _refusal(google_openapi.document_of, "***", 100) == "INVALID_ARGUMENT"
    assert _refusal(google_openapi.document_of, _contents([1]), 100) == "INVALID_ARGUMENT"
    assert (
        _refusal(google_openapi.document_of, base64.b64encode(b"{").decode(), 100)
        == "INVALID_ARGUMENT"
    )
    assert _refusal(google_openapi.document_of, _contents({"a": 1}), 4) == "INVALID_ARGUMENT"
    issuer = {
        "swagger": "2.0",
        "securityDefinitions": {"g": {"x-google-issuer": "x"}},
        "paths": {"/a": {}},
    }
    assert _refusal(google_openapi.routes, issuer) == "UNIMPLEMENTED"
    jwt = {
        "swagger": "2.0",
        "paths": {
            "/a": {"get": {"x-google-backend": {"address": "https://8.8.8.8", "jwt_audience": "a"}}}
        },
    }  # noqa: E501
    assert _refusal(google_openapi.routes, jwt) == "UNIMPLEMENTED"


# --- DNS data -------------------------------------------------------------------------------


def test_a_record_name_is_lower_case_with_its_dot() -> None:
    assert rdata.fqdn("WWW.Example.COM.") == "www.example.com."
    assert _refusal(rdata.fqdn, "example.com") == "INVALID_ARGUMENT"
    assert _refusal(rdata.fqdn, ".") == "INVALID_ARGUMENT"
    assert _refusal(rdata.fqdn, "bad label.example.com.") == "INVALID_ARGUMENT"


def test_record_data_is_checked_per_type() -> None:
    assert rdata.check("A", ["10.0.0.1"]) == ["10.0.0.1"]
    assert rdata.check("AAAA", ["2001:db8::1"]) == ["2001:db8::1"]
    assert rdata.check("CNAME", ["www.example.com."]) == ["www.example.com."]
    assert rdata.check("MX", ["10 mail.example.com."]) == ["10 mail.example.com."]
    assert rdata.check("SRV", ["1 2 443 svc.example.com."]) == ["1 2 443 svc.example.com."]
    assert rdata.check("TXT", ['"v=spf1 -all"']) == ['"v=spf1 -all"']
    assert rdata.check("CAA", ['0 issue "ca.example"']) == ['0 issue "ca.example"']
    assert _refusal(rdata.check, "A", ["::1"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "AAAA", ["10.0.0.1"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "A", ["x"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "CNAME", ["host"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "MX", ["mail.example.com."]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "SRV", ["1 2 3"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "CAA", ["0"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "CAA", ['0 contact "x"']) == "UNIMPLEMENTED"
    assert _refusal(rdata.check, "TXT", ["v=spf1"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "TXT", ['"open']) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "SOA", ["x"]) == "INVALID_ARGUMENT"
    assert _refusal(rdata.check, "HTTPS", ["x"]) == "UNIMPLEMENTED"
    assert _refusal(rdata.check, "A", []) == "INVALID_ARGUMENT"


def test_wire_forms_of_the_record_data() -> None:
    assert rdata.wire("A", "10.0.0.1") == bytes([10, 0, 0, 1])
    assert rdata.name_wire("a.b.") == b"\x01a\x01b\x00"
    assert rdata.wire("MX", "10 mail.x.") == struct.pack("!H", 10) + rdata.name_wire("mail.x.")
    assert rdata.wire("TXT", '"ab" "c"') == b"\x02ab\x01c"
    assert rdata.wire("SOA", "ns. h. 1 2 3 4 5")[-20:] == struct.pack("!5I", 1, 2, 3, 4, 5)


# --- DNS server -----------------------------------------------------------------------------


def _query(name: str, qtype: int, query_id: int = 0x1234, flags: int = 0x0100) -> bytes:
    labels = b"".join(bytes([len(part)]) + part.encode() for part in name.rstrip(".").split("."))
    return (
        struct.pack("!HHHHHH", query_id, flags, 1, 0, 0, 0)
        + labels
        + b"\x00"
        + struct.pack("!HH", qtype, 1)
    )  # noqa: E501


def _zone(rrsets: dict[tuple[str, int], tuple[int, list[str]]] | None = None) -> dns_server.Zone:
    base = {
        ("example.com.", 2): (300, ["ns1.local."]),
        ("example.com.", 6): (300, ["ns1.local. hostmaster.example.com. 1 21600 3600 259200 300"]),
        ("www.example.com.", 1): (300, ["10.0.0.1"]),
        ("alias.example.com.", 5): (300, ["www.example.com."]),
        ("*.example.com.", 1): (300, ["10.0.0.9"]),
    }
    base.update(rrsets or {})
    return dns_server.Zone(name="example.com.", serial=1, nameservers=["ns1.local."], rrsets=base)


def _header(packet: bytes) -> tuple[int, int, int, int, int, int]:
    return struct.unpack_from("!HHHHHH", packet, 0)


def test_an_answer_is_authoritative_and_carries_the_record() -> None:
    reply = dns_server.answer(_query("www.example.com.", 1), [_zone()])
    query_id, flags, qdcount, ancount, nscount, _ = _header(reply)
    assert query_id == 0x1234
    assert flags & 0x8000 and flags & 0x0400
    assert (qdcount, ancount, nscount) == (1, 1, 0)
    assert reply[-4:] == bytes([10, 0, 0, 1])


def test_a_missing_name_is_nxdomain_with_the_zone_soa() -> None:
    reply = dns_server.answer(_query("x.y.example.com.", 1), [_zone()])
    flags, ancount, nscount = _header(reply)[1], _header(reply)[3], _header(reply)[4]
    assert flags & 0xF == 3
    assert (ancount, nscount) == (0, 1)


def test_a_name_outside_every_zone_is_refused() -> None:
    reply = dns_server.answer(_query("example.org.", 1), [_zone()])
    assert _header(reply)[1] & 0xF == 5


def test_a_cname_is_answered_for_any_type_asked() -> None:
    query = _query("alias.example.com.", 1)
    reply = dns_server.answer(query, [_zone()])
    assert _header(reply)[3] == 1
    answer_type = struct.unpack_from("!H", reply, 12 + (len(query) - 12) + 2)[0]
    assert answer_type == 5


def test_a_wildcard_takes_a_name_with_no_records_of_its_own() -> None:
    reply = dns_server.answer(_query("anything.example.com.", 1), [_zone()])
    assert _header(reply)[1] & 0xF == 0
    assert _header(reply)[3] == 1


def test_a_response_is_never_answered_and_a_short_packet_gets_nothing() -> None:
    assert dns_server.answer(_query("www.example.com.", 1, flags=0x8000), [_zone()]) == b""
    assert dns_server.answer(b"\x00\x01", [_zone()]) == b""


def test_a_broken_question_gets_formerr_and_a_second_question_too() -> None:
    broken = struct.pack("!HHHHHH", 7, 0x0100, 1, 0, 0, 0) + b"\xff"
    assert _header(dns_server.answer(broken, [_zone()]))[1] & 0xF == 1
    two = struct.pack("!HHHHHH", 8, 0x0100, 2, 0, 0, 0) + _query("a.example.com.", 1)[12:]
    assert _header(dns_server.answer(two, [_zone()]))[1] & 0xF == 1


def test_an_inverse_query_is_not_implemented_and_another_class_is_refused() -> None:
    inverse = struct.pack("!HHHHHH", 9, 1 << 11, 1, 0, 0, 0) + _query("www.example.com.", 1)[12:]
    assert _header(dns_server.answer(inverse, [_zone()]))[1] & 0xF == 4
    chaos = _query("www.example.com.", 1)[:-2] + struct.pack("!H", 3)
    assert _header(dns_server.answer(chaos, [_zone()]))[1] & 0xF == 5


def test_a_large_udp_answer_is_truncated_and_a_tcp_one_is_whole() -> None:
    many = {
        ("big.example.com.", 1): (
            300,
            [f"10.0.{index // 250}.{index % 250 + 1}" for index in range(200)],
        )
    }  # noqa: E501
    zone = _zone(many)
    udp = dns_server.answer(_query("big.example.com.", 1), [zone])
    tcp = dns_server.answer(_query("big.example.com.", 1), [zone], over_udp=False)
    assert _header(udp)[1] & 0x0200
    assert _header(udp)[3] == 0
    assert not _header(tcp)[1] & 0x0200
    assert _header(tcp)[3] == 200


def test_the_server_listens_on_loopback_only() -> None:
    with pytest.raises(ValueError):
        dns_server.Server("0.0.0.0", 8453)
    server = dns_server.Server("127.0.0.1", 8453)
    server.refresh([_zone()])
    assert len(server.zones) == 1


# --- Keys and certificates ------------------------------------------------------------------


def _pair(days: int = 30, name: str = "example.com") -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=days))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return cert_pem, key_pem


def test_a_certificate_and_its_own_key_pass_and_the_expiry_is_read() -> None:
    cert_pem, key_pem = _pair(days=30)
    parsed, not_after = google_pem.check_pair(cert_pem, key_pem)
    assert parsed.subject.rfc4514_string() == "CN=example.com"
    assert abs((not_after - datetime.now(UTC) - timedelta(days=30)).total_seconds()) < 3600
    expiry = google_pem.leaf_expiry(cert_pem)
    assert expiry.tzinfo is None
    assert (
        abs((expiry - datetime.now(UTC).replace(tzinfo=None) - timedelta(days=30)).total_seconds())
        < 3600
    )
    assert google_pem.pem_of(parsed).startswith("-----BEGIN CERTIFICATE-----")


def test_a_key_of_another_certificate_and_a_bad_pem_are_refused() -> None:
    cert_pem, _ = _pair()
    _, other_key = _pair(name="other.example")
    assert _refusal(google_pem.check_pair, cert_pem, other_key) == "INVALID_ARGUMENT"
    assert _refusal(google_pem.check_pair, "nope", other_key) == "INVALID_ARGUMENT"
    assert _refusal(google_pem.check_pair, cert_pem, "nope") == "INVALID_ARGUMENT"
    assert _refusal(google_pem.check_pair, "x" * (70 * 1024), "y") == "INVALID_ARGUMENT"
    assert _refusal(google_pem.leaf_expiry, "nope") == "INVALID_ARGUMENT"


# --- Operations and references --------------------------------------------------------------


def test_operations_are_written_done_at_once() -> None:
    now = datetime(2027, 1, 2, tzinfo=UTC)
    op = google_ops.compute_op("p", "operation-1", "insert", "https://x/t", "t", now)
    assert op["status"] == "DONE" and op["progress"] == 100
    assert op["selfLink"].endswith("/projects/p/global/operations/operation-1")
    zonal = google_ops.compute_op(
        "p", "operation-2", "insert", "https://x/t", "t", now, zone="us-a"
    )
    assert zonal["zone"].endswith("/zones/us-a")
    net = google_ops.net_op("p", "l", "net-1", "create", "apis/a", now)
    assert net["done"] is True and net["name"] == "projects/p/locations/l/operations/net-1"
    assert google_ops.is_net("net-1") and not google_ops.is_net("op-1")
    assert google_ops.dns_op("z", "update", None, now)["status"] == "done"


def test_a_url_names_a_project_resource_and_another_project_is_refused() -> None:
    url = "https://www.googleapis.com/compute/v1/projects/p/global/urlMaps/m"
    assert google_compute.ref(url, "p", "urlMaps") == "m"
    assert _refusal(google_compute.ref, url, "other", "urlMaps") == "INVALID_ARGUMENT"
    assert _refusal(google_compute.ref, url, "p", "backendServices") == "INVALID_ARGUMENT"
    assert _refusal(google_compute.ref, "m", "p", "urlMaps") == "INVALID_ARGUMENT"


def test_references_are_found_in_any_url_of_a_document() -> None:
    document = {
        "defaultService": "https://x/projects/p/global/backendServices/web",
        "pathMatchers": [
            {"pathRules": [{"service": "https://x/projects/p/global/backendServices/api"}]}
        ],
    }
    pairs = google_refs._pairs(document, set())  # noqa: SLF001
    assert pairs == {("backendServices", "web"), ("backendServices", "api")}
    assert google_refs._pairs("plain text", set()) == set()  # noqa: SLF001


def test_srv_and_caa_records_are_answered_in_their_wire_form() -> None:
    srv = rdata.wire("SRV", "10 20 5060 sip.example.com.")
    assert srv[:6] == struct.pack("!HHH", 10, 20, 5060)
    assert srv[6:] == rdata.name_wire("sip.example.com.")
    caa = rdata.wire("CAA", '0 issue "ca.example"')
    assert caa == bytes([0, 5]) + b"issue" + b"ca.example"
    assert rdata.name_wire("") == b"\x00"
    zone = _zone(
        {
            ("_sip._tcp.example.com.", 33): (300, ["10 20 5060 sip.example.com."]),
            ("example.com.", 257): (300, ['0 issue "ca.example"']),
        }
    )
    srv_reply = dns_server.answer(_query("_sip._tcp.example.com.", 33), [zone])
    assert _header(srv_reply)[3] == 1, "the SRV record is the answer"
    caa_reply = dns_server.answer(_query("example.com.", 257), [zone])
    assert _header(caa_reply)[3] == 1, "the CAA record is the answer"


def _doc(paths: Any, **extra: Any) -> dict[str, Any]:
    return {"swagger": "2.0", "paths": paths, **extra}


def _one_backend(**fields: Any) -> dict[str, Any]:
    return _doc({"/a": {"get": {"x-google-backend": fields}}})


def test_an_openapi_document_makes_routes_and_refuses_what_it_does_not_run() -> None:
    backend = {"x-google-backend": {"address": "https://8.8.8.8/api"}}
    routes = google_openapi.routes(_doc({"/pets": {"get": backend, "parameters": []}}))
    assert [route.method for route in routes] == ["GET"]
    plain_key = _doc({"/pets": {"get": backend}}, securityDefinitions={"key": {"type": "apiKey"}})
    assert [route.method for route in google_openapi.routes(plain_key)] == ["GET"]
    address = "https://8.8.8.8"
    refused: list[tuple[dict[str, Any], str]] = [
        (_doc({"/a": {"get": backend}}, **{"x-google-backend": "x"}), "INVALID_ARGUMENT"),
        (_doc({"/a": {"get": {"x-google-backend": "x"}}}), "INVALID_ARGUMENT"),
        (_one_backend(address=address, path_translation="CONSTANT"), "UNIMPLEMENTED"),
        (_one_backend(address=address, protocol="grpc"), "INVALID_ARGUMENT"),
        (_one_backend(address=address, protocol="h2"), "UNIMPLEMENTED"),
        (_one_backend(protocol="http/1.1"), "INVALID_ARGUMENT"),
        (_doc({"/a": "x"}), "INVALID_ARGUMENT"),
        (_doc({"/a": {"get": "x"}}), "INVALID_ARGUMENT"),
        (_doc({"a": {"get": backend}}), "INVALID_ARGUMENT"),
        (_doc({"/a?x=1": {"get": backend}}), "INVALID_ARGUMENT"),
        (
            _doc({f"/p{i}": {"get": backend} for i in range(google_openapi.MAX_PATHS + 1)}),
            "UNIMPLEMENTED",
        ),
    ]
    for document, code in refused:
        assert _refusal(google_openapi.routes, document) == code


def test_a_filter_reads_nested_fields_and_refuses_too_many_terms() -> None:
    keep = google_filter.parse("a.b = 1")
    assert keep is not None
    assert keep({"a": {"b": 1}}) is True
    assert keep({"a": 1}) is False
    assert google_filter.parse("") is None
    assert _refusal(google_filter.parse, " AND ".join(["x = 1"] * 17)) == "INVALID_ARGUMENT"
