"""The administration client's XML: what is read, what is written, and what is refused."""

from __future__ import annotations

import pytest

from app.cloud.bus import admin_xml as xml

ATOM_OPEN = f'<entry xmlns="{xml.ATOM}">'


def test_a_dtd_or_an_entity_is_refused() -> None:
    with pytest.raises(xml.XmlError):
        xml.parse(b'<!DOCTYPE a [<!ENTITY x "y">]><a/>')
    with pytest.raises(xml.XmlError):
        xml.parse(b'<!ENTITY x "y"><a>&x;</a>')


def test_a_utf16_body_cannot_hide_a_dtd() -> None:
    # The DTD check reads bytes, so a UTF-16 body, whose "<!" has a NUL after each byte, is refused.
    body = '<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>'.encode("utf-16")
    with pytest.raises(xml.XmlError):
        xml.parse(body)
    with pytest.raises(xml.XmlError):
        xml.parse("<a/>".encode("utf-16"))


def test_a_comment_and_a_cdata_section_are_allowed() -> None:
    root = xml.parse(b"<!-- note --><a><![CDATA[<b>]]></a>")
    assert root.text == "<b>"


def test_a_body_that_is_too_big_or_not_xml_is_refused() -> None:
    with pytest.raises(xml.XmlError):
        xml.parse(b"<a>" + b"x" * (xml.MAX_BYTES + 1) + b"</a>")
    with pytest.raises(xml.XmlError):
        xml.parse(b"<a>")


def test_durations_are_read_as_seconds() -> None:
    assert xml.duration_seconds("PT1M") == 60
    assert xml.duration_seconds("P1DT2H3M4.5S") == 93784.5
    assert xml.duration_seconds("P2D") == 172800
    for text in ["P", "1M", "PT5X"]:
        with pytest.raises(xml.XmlError):
            xml.duration_seconds(text)


@pytest.mark.parametrize("text", ["PT", "P1DT", "P"])
def test_a_duration_with_no_length_is_refused(text: str) -> None:
    with pytest.raises(xml.XmlError):
        xml.duration_seconds(text)


def test_durations_are_written_as_iso_text() -> None:
    assert xml.duration_text(60) == "PT1M"
    assert xml.duration_text(93784.5) == "P1DT2H3M4.5S"
    assert xml.duration_text(0.5) == "PT0.5S"
    assert xml.duration_text(0) == "PT0S"
    assert xml.duration_text(None) == xml.FOREVER
    assert xml.duration_text(xml.FOREVER_SECONDS + 1) == xml.FOREVER


def test_a_description_and_its_counts_are_written_in_the_bus_namespace() -> None:
    text = xml.description_xml(
        "QueueDescription", {"LockDuration": "PT1M"}, extra="<MessageCount>2</MessageCount>"
    )
    root = xml.parse(text.encode())
    assert xml.local_name(root) == "QueueDescription"
    assert xml.text_of(root, "LockDuration") == "PT1M"
    assert xml.text_of(root, "MessageCount") == "2"


def test_an_error_is_written_with_its_code_and_detail() -> None:
    root = xml.parse(xml.error_xml(409, "a <name> & more").encode())
    assert xml.local_name(root) == "Error"
    assert xml.text_of(root, "Code") == "409"
    assert xml.text_of(root, "Detail") == "a <name> & more"


def test_a_feed_holds_its_entries() -> None:
    entry = xml.entry_xml("q", "/q", "<QueueDescription/>", "2027-01-01T00:00:00Z")
    root = xml.parse(xml.feed_xml("/$Resources/queues", [entry], "2027-01-01T00:00:00Z").encode())
    assert len(list(root.iter(f"{{{xml.ATOM}}}entry"))) == 1


def test_a_find_description_looks_through_the_body() -> None:
    root = xml.parse((ATOM_OPEN + "<content><QueueDescription/></content></entry>").encode())
    found = xml.find_description(root, ("QueueDescription", "TopicDescription"))
    assert found is not None and xml.local_name(found) == "QueueDescription"
    assert xml.find_description(root, ("RuleDescription",)) is None


@pytest.mark.parametrize(
    "stored",
    [
        {
            "filter": {"type": "sql", "expression": "color = 'red'"},
            "action": {"type": "sql", "expression": "SET size = 1"},
        },
        {
            "filter": {
                "type": "correlation",
                "fields": {"Label": "order"},
                "properties": {"region": "eu"},
            },
            "action": None,
        },
        {"filter": {"type": "true"}, "action": None},
        {"filter": {"type": "false"}, "action": None},
    ],
)
def test_a_rule_round_trips_through_its_xml(stored: dict) -> None:
    body = xml.rule_xml(stored, "2027-01-01T00:00:00Z")
    root = xml.parse((ATOM_OPEN + f"<content>{body}</content></entry>").encode())
    element = xml.find_description(root, ("RuleDescription",))
    assert element is not None
    assert xml.rule_from_xml(element) == stored


def test_a_rule_with_an_unknown_filter_type_is_refused() -> None:
    body = (
        f'<RuleDescription xmlns="{xml.SB}" xmlns:i="{xml.XSI}">'
        '<Filter i:type="OtherFilter"/></RuleDescription>'
    )
    element = xml.parse(body.encode())
    with pytest.raises(xml.XmlError):
        xml.rule_from_xml(element)
    bare = xml.parse(f'<RuleDescription xmlns="{xml.SB}"/>'.encode())
    with pytest.raises(xml.XmlError):
        xml.rule_from_xml(bare)
