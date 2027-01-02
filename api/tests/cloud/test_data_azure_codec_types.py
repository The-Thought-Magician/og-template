"""The types of Table Storage properties and the $filter grammar, checked one function at a time:
each type's checks and its stored form, the entity form, and each literal and operator a filter
can use. These are pure functions; no database or network is used.
"""

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from app.cloud.data import azure_codec as codec
from app.cloud.data import azure_filter
from app.cloud.data.azure_errors import Failure

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PROPS = {
    "Age": [codec.INT32, 30],
    "Name": [codec.STRING, "Ann"],
    "Score": [codec.DOUBLE, 1.5],
    "Big": [codec.INT64, "9000000000"],
    "Active": [codec.BOOLEAN, True],
}


def refused(call: Callable[[], object]) -> bool:
    """Whether a call refuses with a Failure, the way a bad value is answered."""
    try:
        call()
    except Failure:
        return True
    return False


def test_a_stamp_needs_a_date_and_a_time_zone() -> None:
    assert codec.parse_stamp("2027-01-01T05:00:00+05:00") == NOW
    assert refused(lambda: codec.parse_stamp("not a date"))
    assert refused(lambda: codec.parse_stamp("2027-01-01T00:00:00"))


def test_each_type_checks_its_value_and_stores_its_form() -> None:
    assert codec.normal(codec.STRING, "x") == "x"
    assert refused(lambda: codec.normal(codec.STRING, 1))
    assert codec.normal(codec.INT32, 5) == 5
    assert refused(lambda: codec.normal(codec.INT32, True))
    assert refused(lambda: codec.normal(codec.INT32, "5"))
    assert refused(lambda: codec.normal(codec.INT32, 2**31))
    assert codec.normal(codec.INT64, "12") == "12"
    assert codec.normal(codec.INT64, 7) == "7"
    assert refused(lambda: codec.normal(codec.INT64, "1.5"))
    assert refused(lambda: codec.normal(codec.INT64, True))
    assert refused(lambda: codec.normal(codec.INT64, str(2**63)))
    assert codec.normal(codec.DOUBLE, "NaN") == "NaN"
    assert codec.normal(codec.DOUBLE, 2) == 2.0
    assert refused(lambda: codec.normal(codec.DOUBLE, True))
    assert refused(lambda: codec.normal(codec.DOUBLE, "x"))
    assert codec.normal(codec.BOOLEAN, False) is False
    assert refused(lambda: codec.normal(codec.BOOLEAN, "true"))
    assert codec.normal(codec.DATETIME, "2027-01-01T00:00:00Z") == "2027-01-01T00:00:00.000000Z"
    assert refused(lambda: codec.normal(codec.DATETIME, 5))
    assert codec.normal(codec.GUID, "00000000-0000-0000-0000-000000000001").endswith("0001")
    assert refused(lambda: codec.normal(codec.GUID, "not-a-guid"))
    assert codec.normal(codec.BINARY, "AQI=") == "AQI="
    assert refused(lambda: codec.normal(codec.BINARY, 5))
    assert refused(lambda: codec.normal(codec.BINARY, "!!!"))


def test_a_typed_value_reads_back_as_its_python_type() -> None:
    assert codec.typed([codec.INT64, "42"]) == 42
    assert codec.typed([codec.DOUBLE, 2]) == 2.0
    assert math.isnan(codec.typed([codec.DOUBLE, "NaN"]))
    assert codec.typed([codec.DATETIME, "2027-01-01T00:00:00.000000Z"]) == NOW
    assert codec.typed([codec.BINARY, "AQI="]) == b"\x01\x02"
    assert codec.typed([codec.STRING, "x"]) == "x"


def test_an_entity_form_names_its_keys_and_its_properties() -> None:
    body = {"PartitionKey": "p", "RowKey": "r", "Age": 3, "Gone": None}
    partition, row, props = codec.to_stored(body)
    assert (partition, row) == ("p", "r")
    assert props == {"Age": [codec.INT32, 3]}
    typed_body = {"PartitionKey": "p", "RowKey": "r", "N": "5", "N@odata.type": codec.INT64}
    assert codec.to_stored(typed_body)[2] == {"N": [codec.INT64, "5"]}
    bad_annotation = {"PartitionKey": "p", "RowKey": "r", "N": 1, "N@odata.type": 7}
    assert codec.to_stored(bad_annotation)[2] == {"N": [codec.INT32, 1]}
    plain = {"PartitionKey": "p", "RowKey": "r", "Flag": True, "Ratio": 1.5, "Words": "x"}
    assert codec.to_stored(plain)[2] == {
        "Flag": [codec.BOOLEAN, True],
        "Ratio": [codec.DOUBLE, 1.5],
        "Words": [codec.STRING, "x"],
    }
    assert codec.select_of(["Age"]) == ["PartitionKey", "RowKey", "Timestamp", "Age"]


def test_an_entity_form_refuses_what_a_table_does_not_keep() -> None:
    keys = {"PartitionKey": "p", "RowKey": "r"}
    assert refused(lambda: codec.to_stored([1]))
    assert refused(lambda: codec.to_stored({"PartitionKey": 1, "RowKey": "r"}))
    assert refused(lambda: codec.to_stored({"PartitionKey": "p" * 1025, "RowKey": "r"}))
    assert refused(lambda: codec.to_stored(keys | {"x" * 256: 1}))
    assert refused(lambda: codec.to_stored(keys | {"L": [1]}))
    assert refused(lambda: codec.to_stored(keys | {"Big": 2**40}))
    assert refused(
        lambda: codec.to_stored(keys | {"Wrong": [codec.INT32, 1], "Wrong@odata.type": "Edm.Nope"})
    )
    many = {f"p{number}": 1 for number in range(255)}
    assert refused(lambda: codec.to_stored(keys | many))
    assert refused(lambda: codec.to_stored(keys | {"Huge": "x" * (1024 * 1024 + 1)}))


def test_a_wire_form_sends_only_the_selected_properties() -> None:
    wire = codec.to_wire("p", "r", NOW, PROPS, ["Age", "Big"])
    assert wire["Age"] == 30
    assert "Name" not in wire
    assert wire["Big"] == "9000000000"
    assert wire["Big@odata.type"] == codec.INT64
    assert "Age@odata.type" not in wire
    assert wire["Timestamp@odata.type"] == codec.DATETIME


def test_a_next_stamp_is_always_later_than_the_one_before() -> None:
    assert codec.next_stamp(None, NOW) == NOW
    assert codec.next_stamp(NOW - timedelta(seconds=1), NOW) == NOW
    assert codec.next_stamp(NOW, NOW) == NOW + timedelta(microseconds=1)


def evaluate(text: str, keys: tuple[str, str] = ("p", "r")) -> bool:
    node = azure_filter.parse(text)
    return azure_filter.matches(node, keys[0], keys[1], NOW, PROPS)


def test_a_filter_compares_with_every_operator() -> None:
    assert evaluate("Age eq 30")
    assert not evaluate("Age ne 30")
    assert evaluate("Age gt 29")
    assert not evaluate("Age gt 30")
    assert evaluate("Age ge 30")
    assert evaluate("Age lt 31")
    assert not evaluate("Age lt 30")
    assert evaluate("Age le 30")
    assert not evaluate("not Age eq 30")
    assert evaluate("(Age eq 1 or Age eq 30) and not (Name eq 'Bo')")


def test_a_filter_reads_each_literal_and_compares_typed_values() -> None:
    assert evaluate("Name eq 'Ann'")
    assert evaluate("Name eq 'An''n'") is False
    assert evaluate("Active eq true")
    assert not evaluate("Active eq false")
    assert evaluate("Score eq 1.5")
    assert evaluate("Score gt 1e0")
    assert evaluate("Big eq 9000000000L")
    assert evaluate("Age eq 30.0D")
    assert evaluate("Age gt -1")


def test_a_filter_reads_binary_guid_and_datetime_literals() -> None:
    props = {
        "Blob": [codec.BINARY, "AQI="],
        "Uid": [codec.GUID, "00000000-0000-0000-0000-000000000001"],
    }
    node_blob = azure_filter.parse("Blob eq X'0102'")
    assert azure_filter.matches(node_blob, "p", "r", NOW, props)
    node_uid = azure_filter.parse("Uid eq guid'00000000-0000-0000-0000-000000000001'")
    assert azure_filter.matches(node_uid, "p", "r", NOW, props)
    assert refused(lambda: azure_filter.parse("Blob eq X'zz'"))
    assert refused(lambda: azure_filter.parse("Uid eq guid'nope'"))
    stamped = azure_filter.parse("Timestamp ge datetime'2000-01-01T00:00:00Z'")
    assert azure_filter.matches(stamped, "p", "r", NOW, {})


def test_a_filter_reads_the_keys_and_the_timestamp_as_properties() -> None:
    assert evaluate("RowKey eq 'r'")
    assert not evaluate("RowKey eq 'x'")
    assert evaluate("PartitionKey eq 'p' and RowKey lt 's'")
    assert evaluate("Timestamp le datetime'2027-01-01T00:00:00Z'")


def test_a_filter_refuses_what_it_cannot_compare_or_read() -> None:
    assert refused(lambda: azure_filter.parse("x" * (8 * 1024 + 1)))
    assert refused(lambda: azure_filter.parse("Age eq @"))
    assert refused(lambda: azure_filter.parse("Age eq 1.5L"))
    assert refused(lambda: azure_filter.parse("(Age eq 1 Name eq 'x')"))
    assert refused(lambda: azure_filter.parse("Age 1"))
    assert refused(lambda: azure_filter.parse("eq eq 1"))
    assert refused(lambda: azure_filter.parse("Age eq 1)"))
    assert refused(lambda: azure_filter.parse("(" * 45 + "Age eq 1" + ")" * 45))
    assert refused(lambda: azure_filter.parse("not " * 45 + "Age eq 1"))
    with pytest.raises(Failure):
        evaluate("Name eq 5")
    with pytest.raises(Failure):
        evaluate("Age eq 'x'")


def test_a_filter_refuses_a_hex_literal_with_an_odd_digit_or_an_empty_text() -> None:
    assert refused(lambda: azure_filter.parse("Blob eq X'abc'"))
    assert refused(lambda: azure_filter.parse("Age eq"))
    assert refused(lambda: azure_filter.parse(""))
    assert refused(lambda: azure_filter.parse("   "))


def test_a_filter_property_the_entity_lacks_matches_nothing() -> None:
    assert not evaluate("Missing eq 1")
    assert not evaluate("Missing ne 1")
