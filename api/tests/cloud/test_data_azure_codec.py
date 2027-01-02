"""Entity types, filters and batches of Table Storage. No database and no network."""

from datetime import UTC, datetime

import pytest

from app.cloud.data import azure_batch, azure_codec, azure_filter
from app.cloud.data.azure_errors import Failure

NOW = datetime(2027, 1, 1, tzinfo=UTC)
BATCH = (
    "--batch_1\n"
    "Content-Type: multipart/mixed; boundary=changeset_2\n\n"
    "--changeset_2\n"
    "Content-Type: application/http\n"
    "Content-Transfer-Encoding: binary\n\n"
    "POST https://x/devstoreaccount1/tbl HTTP/1.1\n"
    "Content-Type: application/json\n\n"
    '{"PartitionKey":"p","RowKey":"1"}\n'
    "--changeset_2--\n"
    "--batch_1--\n"
)


def test_plain_values_keep_their_types() -> None:
    partition, row, props = azure_codec.to_stored(
        {"PartitionKey": "p", "RowKey": "r", "Name": "n", "Count": 3, "Ratio": 1.5, "Ok": True}
    )
    assert (partition, row) == ("p", "r")
    assert props["Name"] == ["Edm.String", "n"]
    assert props["Count"] == ["Edm.Int32", 3]
    assert props["Ratio"] == ["Edm.Double", 1.5]
    assert props["Ok"] == ["Edm.Boolean", True]


def test_int64_needs_its_annotation() -> None:
    base = {"PartitionKey": "p", "RowKey": "r", "Big": 2**40}
    with pytest.raises(Failure):
        azure_codec.to_stored(base)
    annotated = {
        "PartitionKey": "p",
        "RowKey": "r",
        "Big": "1099511627776",
        "Big@odata.type": "Edm.Int64",
    }
    assert azure_codec.to_stored(annotated)[2]["Big"] == ["Edm.Int64", "1099511627776"]


def test_wire_form_annotates_only_non_plain_types() -> None:
    wire = azure_codec.to_wire(
        "p", "r", NOW, {"Big": ["Edm.Int64", "5"], "Name": ["Edm.String", "x"]}
    )
    assert wire["Big@odata.type"] == "Edm.Int64"
    assert "Name@odata.type" not in wire
    assert wire["odata.etag"].startswith('W/"datetime')


def test_each_write_gets_a_later_stamp() -> None:
    first = azure_codec.next_stamp(None, NOW)
    assert azure_codec.next_stamp(first, NOW) > first


def test_filter_compares_properties() -> None:
    props = {"Age": ["Edm.Int32", 30], "Name": ["Edm.String", "Ann"]}
    assert azure_filter.matches(
        azure_filter.parse("Age ge 18 and Name eq 'Ann'"), "p", "r", NOW, props
    )
    assert not azure_filter.matches(azure_filter.parse("Age lt 18"), "p", "r", NOW, props)


def test_filter_missing_property_matches_nothing() -> None:
    assert not azure_filter.matches(azure_filter.parse("Nope eq 1"), "p", "r", NOW, {})
    assert azure_filter.matches(
        azure_filter.parse("PartitionKey eq 'p' or RowKey eq 'x'"), "p", "r", NOW, {}
    )


def test_filter_refuses_text_it_cannot_read() -> None:
    for text in ["", "Age ==", "(Age eq 1", "Age eq 1 2", "Age eq 2147483648"]:
        with pytest.raises(Failure):
            azure_filter.parse(text)


def test_batch_reads_one_changeset() -> None:
    changes = azure_batch.parse(
        BATCH.encode(), "multipart/mixed; boundary=batch_1", "devstoreaccount1"
    )
    verb, path, headers, body = changes[0]
    assert (verb, path) == ("POST", "tbl")
    assert headers["content-type"] == "application/json"
    assert '"RowKey"' in body


def test_batch_refuses_a_second_changeset() -> None:
    twice = BATCH.replace("--batch_1--\n", "--batch_1\n\n--batch_1--\n")
    with pytest.raises(Failure):
        azure_batch.parse(twice.encode(), "multipart/mixed; boundary=batch_1", "devstoreaccount1")
