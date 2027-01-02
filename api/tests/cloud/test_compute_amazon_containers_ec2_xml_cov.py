"""The EC2 query form as the tree the calls read (amazon_containers_ec2_xml.py): a sent list must be
a list of the right kind, a single value must not be a list, and a number left out is none.

These are the form's own readers, with no server: the calls above them are tested through the
server in the EC2 test files.
"""

from __future__ import annotations

import pytest

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_ec2_xml import (
    flag,
    number,
    parse_form,
    records,
    strings,
    text_of,
)


def test_a_form_with_more_fields_than_the_limit_is_refused() -> None:
    body = "&".join(f"Field{n}=1" for n in range(2001))
    with pytest.raises(Refused) as refused:
        parse_form(body)
    assert refused.value.code == "RequestLimitExceeded"


def test_a_list_of_plain_values_is_refused_where_structures_are_needed() -> None:
    node = parse_form("Filter.1=instance-id")
    with pytest.raises(Refused) as refused:
        records(node, "Filter")
    assert refused.value.code == "InvalidParameterValue"
    assert refused.value.message == "Filter takes structures, not plain values."


def test_a_list_of_structures_is_refused_where_plain_values_are_needed() -> None:
    node = parse_form("InstanceId.1.Name=x")
    with pytest.raises(Refused) as refused:
        strings(node, "InstanceId")
    assert refused.value.message == "InstanceId takes plain values, not structures."


def test_a_single_value_sent_as_a_list_is_refused() -> None:
    node = parse_form("ImageId.1=ami-1")
    with pytest.raises(Refused) as refused:
        text_of(node, "ImageId")
    assert refused.value.message == "ImageId is a single value, not a list."


def test_a_name_sent_twice_or_as_a_value_and_a_list_is_refused() -> None:
    with pytest.raises(Refused) as twice:
        parse_form("DryRun=true&DryRun=false")
    assert twice.value.message == "A parameter is sent twice."
    with pytest.raises(Refused) as both:
        parse_form("Filter=x&Filter.1=y")
    assert both.value.message == "A parameter is sent both as a value and as a list."


def test_an_empty_part_of_a_name_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        parse_form("Filter..Name=x")
    assert refused.value.code == "InvalidParameterValue"


def test_a_flag_is_true_or_false_and_a_number_is_whole() -> None:
    with pytest.raises(Refused) as bad_flag:
        flag(parse_form("DryRun=yes"), "DryRun")
    assert bad_flag.value.message == "DryRun must be true or false."
    assert flag(parse_form("Force=true"), "Force") is True
    assert flag(parse_form(""), "Force", default=True) is True
    with pytest.raises(Refused) as bad_number:
        number(parse_form("MaxCount=x"), "MaxCount", 1, 10)
    assert bad_number.value.message == "MaxCount must be a whole number from 1 to 10."


def test_a_number_that_is_not_sent_is_none_and_one_sent_is_read() -> None:
    assert number(parse_form("Other=1"), "MaxCount", 1, 10) is None
    assert number(parse_form("MaxCount=7"), "MaxCount", 1, 10) == 7
