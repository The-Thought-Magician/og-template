"""A correlation rule read from XML: its properties may be missing or hold a pair with no key."""

from __future__ import annotations

from app.cloud.bus import admin_xml as xml


def _correlation_rule(properties: str) -> str:
    return (
        f'<RuleDescription xmlns="{xml.SB}" xmlns:i="{xml.XSI}">'
        '<Filter i:type="CorrelationFilter"><Label>order</Label>'
        f"{properties}</Filter></RuleDescription>"
    )


def test_a_correlation_rule_with_no_properties_bag_has_no_properties() -> None:
    element = xml.parse(_correlation_rule("").encode())
    rule = xml.rule_from_xml(element)
    assert rule["filter"] == {"type": "correlation", "fields": {"Label": "order"}, "properties": {}}


def test_a_property_pair_with_no_key_is_skipped_and_the_others_are_kept() -> None:
    pairs = (
        "<Properties><KeyValueOfstringanyType><Value>lost</Value></KeyValueOfstringanyType>"
        "<KeyValueOfstringanyType><Key>region</Key><Value>eu</Value>"
        "</KeyValueOfstringanyType></Properties>"
    )
    element = xml.parse(_correlation_rule(pairs).encode())
    rule = xml.rule_from_xml(element)
    assert rule["filter"]["properties"] == {"region": "eu"}
