"""The value rules of Azure DNS record sets, one type at a time, and the names. Each refusal has a
test. Pure functions only: no database, no network."""

from collections.abc import Mapping

import pytest

from app.cloud.call import Refused
from app.cloud.network import azure_dns_values as values


def test_a_record_takes_an_ipv4_address_in_azure_names() -> None:
    out = values.values_of("A", {"ARecords": [{"ipv4Address": "192.0.2.1"}]})
    assert out == {"ARecords": [{"ipv4Address": "192.0.2.1"}]}


def test_each_type_is_written_in_its_own_fields() -> None:
    cases = {
        "AAAA": {"AAAARecords": [{"ipv6Address": "2001:db8::1"}]},
        "CNAME": {"CNAMERecord": {"cname": "Target.Example.com"}},
        "MX": {"MXRecords": [{"preference": 10, "exchange": "mail.example.com"}]},
        "NS": {"NSRecords": [{"nsdname": "ns1.example.com."}]},
        "PTR": {"PTRRecords": [{"ptrdname": "host.example.com"}]},
        "SRV": {
            "SRVRecords": [{"priority": 1, "weight": 2, "port": 443, "target": "h.example.com"}]
        },
        "TXT": {"TXTRecords": [{"value": ["v=spf1 -all"]}]},
        "CAA": {"caaRecords": [{"flags": 0, "tag": "issue", "value": "ca.example"}]},
        "SOA": {
            "SOARecord": {
                "host": "ns1.example.com",
                "email": "hostmaster.example.com",
                "serialNumber": 7,
                "refreshTime": 1,
                "retryTime": 2,
                "expireTime": 3,
                "minimumTTL": 4,
            }
        },
    }
    for record_type, expected in cases.items():
        given = _given(record_type, expected)
        out = values.values_of(record_type, given)
        assert set(out) == {values.PROPERTY[record_type]}, record_type


def _given(record_type: str, expected: dict[str, object]) -> dict[str, object]:
    """The properties a client sends for a type: the same values as the expected shape."""
    return dict(expected)


@pytest.mark.parametrize(
    ("record_type", "props"),
    [
        ("A", {"ARecords": []}),
        ("A", {"ARecords": [{"ipv4Address": "2001:db8::1"}]}),
        ("A", {"ARecords": [{"ipv4Address": "192.0.2.1", "ttl": 5}]}),
        ("A", {"ARecords": "192.0.2.1"}),
        ("AAAA", {"AAAARecords": [{"ipv6Address": "192.0.2.1"}]}),
        ("CNAME", {}),
        ("CNAME", {"CNAMERecord": {"cname": "bad name!"}}),
        ("MX", {"MXRecords": [{"preference": -1, "exchange": "mail.example.com"}]}),
        ("MX", {"MXRecords": [{"preference": True, "exchange": "mail.example.com"}]}),
        ("NS", {"NSRecords": [{"nsdname": ""}]}),
        ("SRV", {"SRVRecords": [{"priority": 1, "weight": 1, "port": 70000, "target": "h"}]}),
        ("TXT", {"TXTRecords": [{"value": []}]}),
        ("TXT", {"TXTRecords": [{"value": ["x" * 256]}]}),
        ("TXT", {"TXTRecords": [{"value": ['a"b']}]}),
        ("CAA", {"caaRecords": [{"flags": 300, "tag": "issue", "value": "x"}]}),
        ("CAA", {"caaRecords": [{"flags": 0, "tag": "issue", "value": 'a"b'}]}),
        ("SOA", {}),
        ("SOA", {"SOARecord": {"host": "a.b", "email": "c.d", "serialNumber": -1}}),
        ("BOGUS", {}),
    ],
)
def test_a_bad_value_is_refused(record_type: str, props: Mapping[str, object]) -> None:
    with pytest.raises(Refused) as refused:
        values.values_of(record_type, props)
    assert refused.value.status == 400


def test_the_value_limit_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.cloud.network.settings_azure import azure_network_settings

    monkeypatch.setenv("NETWORK_AZURE_RECORD_VALUE_LIMIT", "1")
    azure_network_settings.cache_clear()
    try:
        with pytest.raises(Refused):
            values.values_of("A", {"ARecords": [{"ipv4Address": "192.0.2.1"}] * 2})
    finally:
        azure_network_settings.cache_clear()


def test_the_time_to_live_has_a_default_and_a_range() -> None:
    assert values.ttl_of({}) == values.DEFAULT_TTL
    assert values.ttl_of({"TTL": 1}) == 1
    for bad in (0, True, "60", values.TTL_HIGH + 1):
        with pytest.raises(Refused):
            values.ttl_of({"TTL": bad})


def test_metadata_is_text_pairs_and_limited() -> None:
    assert values.metadata_of({"metadata": {"a": "b"}}) == {"a": "b"}
    assert values.metadata_of({}) == {}
    for bad in (
        {"metadata": {"a": 1}},
        {"metadata": ["x"]},
        {"metadata": {str(i): "x" for i in range(51)}},
    ):
        with pytest.raises(Refused):
            values.metadata_of(bad)


def test_a_record_name_is_lower_case_and_checked() -> None:
    assert values.relative_name("") == "@"
    assert values.relative_name("@") == "@"
    assert values.relative_name("WWW.Sub.") == "www.sub"
    assert values.relative_name("*.x") == "*.x"
    for bad in ("a b", "x" * 254, "-bad.x"):
        with pytest.raises(Refused):
            values.relative_name(bad)


def test_a_record_that_the_type_does_not_own_is_refused() -> None:
    with pytest.raises(Refused) as mixed:
        values.check_only_type("A", {"ARecords": [], "CNAMERecord": {}})
    assert mixed.value.code == "NotSupported"
    with pytest.raises(Refused):
        values.check_only_type("A", {"ARecords": [], "targetResource": {"id": "x"}})
    values.check_only_type("A", {"ARecords": [], "fqdn": "x", "TTL": 5})


def test_the_type_list_is_the_one_azure_has() -> None:
    assert values.TYPES == ("A", "AAAA", "CAA", "CNAME", "MX", "NS", "PTR", "SOA", "SRV", "TXT")
