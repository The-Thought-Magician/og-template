"""Amazon SNS delivery and filter policies, checked as pure rules: what is accepted, what is
refused, and which messages a filter lets through. No database and no cloud call."""

import pytest

from app.cloud.call import Refused
from app.cloud.topics import amazon_policy as policy


def test_a_healthy_retry_number_must_be_a_whole_number_in_range() -> None:
    with pytest.raises(Refused, match="numRetries must be a whole number"):
        policy.delivery_policy('{"healthyRetryPolicy": {"numRetries": "3"}}')
    with pytest.raises(Refused, match="numRetries must be a whole number"):
        policy.delivery_policy('{"healthyRetryPolicy": {"numRetries": true}}')
    with pytest.raises(Refused, match="numRetries must be a whole number"):
        policy.delivery_policy('{"healthyRetryPolicy": {"numRetries": 101}}')
    raw = '{"healthyRetryPolicy": {"numRetries": 3}}'
    assert policy.delivery_policy(raw) == raw


def test_a_request_policy_takes_a_content_type_of_text() -> None:
    raw = '{"requestPolicy": {"headerContentType": "text/plain"}}'
    assert policy.delivery_policy(raw) == raw
    assert policy.content_type(raw) == "text/plain"


@pytest.mark.parametrize(
    "raw",
    [
        '{"$or": []}',
        '{"$or": [1]}',
        '{"k": [{"prefix": 1}]}',
        '{"k": [{"exists": "yes"}]}',
        '{"k": [{"numeric": [">", "x"]}]}',
        '{"k": [{"ip-address": ["1.2.3.4"]}]}',
        '{"k": []}',
    ],
)
def test_a_filter_outside_the_rules_is_refused(raw: str) -> None:
    with pytest.raises(Refused):
        policy.filter_policy(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"$or": [{"a": ["x"]}, {"b": {"c": ["y"]}}]}',
        '{"n": [1, 2.5]}',
        '{"k": [{"prefix": "ab"}, {"suffix": "z"}, {"equals-ignore-case": "Q"}]}',
        '{"k": [{"anything-but": ["x", 1]}, {"anything-but": "y"}]}',
        '{"k": [{"exists": true}]}',
        '{"k": [{"numeric": [">", 0, "<=", 10]}]}',
    ],
)
def test_a_filter_inside_the_rules_is_kept_as_given(raw: str) -> None:
    assert policy.filter_policy(raw) == raw


def test_a_filter_matches_numbers_given_as_text_and_refuses_booleans() -> None:
    assert policy.matches({"n": [5]}, {"n": "5.0"})
    assert not policy.matches({"n": [{"numeric": [">", 0]}]}, {"n": True})
    assert not policy.matches({"n": [{"numeric": [">", 0]}]}, {"n": None})


def test_a_filter_does_not_match_a_map_against_a_list_of_values() -> None:
    assert not policy.matches({"k": ["x"]}, {"k": {"nested": 1}})


def test_a_prefix_condition_does_not_match_a_number() -> None:
    assert not policy.matches({"k": [{"prefix": "a"}]}, {"k": 5})
    assert policy.matches({"k": [{"prefix": "a"}]}, {"k": "abc"})


def test_an_or_filter_matches_when_one_alternative_does() -> None:
    filter_ = {"$or": [{"k": ["a"]}, {"k": ["b"]}]}
    assert policy.matches(filter_, {"k": "b"})
    assert not policy.matches(filter_, {"k": "c"})


def test_a_string_array_attribute_is_a_list_and_a_broken_one_is_its_text() -> None:
    node = policy.attribute_node(
        {
            "a": {"DataType": "String.Array", "StringValue": '["x", "y"]'},
            "b": {"DataType": "String.Array", "StringValue": "not json"},
            "c": {"DataType": "String", "StringValue": "plain"},
        }
    )
    assert node == {"a": ["x", "y"], "b": ["not json"], "c": "plain"}
