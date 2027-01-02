"""The shared rules of the Azure container and machine calls, one check each: the name and value
checks, the body reading, the tag and number limits, and the refusal helpers. The sign-in and the
error shape of a whole call are checked through the server in the route tests."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import azure_containers_arm as arm


def refusal_of(action: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        action()
    return caught.value


def test_a_name_must_match_its_pattern_and_not_end_with_a_dot() -> None:
    assert arm.check(arm.DOCKER_SAFE, "web-1", "name") == "web-1"
    assert refusal_of(lambda: arm.check(arm.DOCKER_SAFE, "Web", "name")).code == (
        "InvalidResourceName"
    )
    assert refusal_of(lambda: arm.check(arm.RESOURCE_GROUP, "rg.", "group")).status == 400


def test_plain_text_is_a_string_of_the_limit_with_no_nul() -> None:
    assert arm.plain_string("abc", "The text", 3) == "abc"
    assert refusal_of(lambda: arm.plain_string("abcd", "The text", 3)).code == (
        "InvalidRequestContent"
    )
    assert refusal_of(lambda: arm.plain_string("a\x00b", "The text")).status == 400
    assert refusal_of(lambda: arm.plain_string(7, "The text")).status == 400


def test_a_flag_is_true_or_false_and_not_a_number() -> None:
    assert arm.plain_bool(True, "flag") is True
    assert refusal_of(lambda: arm.plain_bool(1, "flag")).code == "InvalidRequestContent"
    assert refusal_of(lambda: arm.plain_bool("yes", "flag")).status == 400


def test_a_whole_number_is_in_its_range_and_a_bool_is_not_one() -> None:
    assert arm.plain_int(5, "n", 1, 10) == 5
    assert refusal_of(lambda: arm.plain_int(True, "n", 0, 10)).status == 400
    assert refusal_of(lambda: arm.plain_int(11, "n", 1, 10)).status == 400


def test_a_number_is_in_its_range_and_a_bool_is_not_one() -> None:
    assert arm.plain_number(2, "cpu", 0.5, 4) == 2.0
    assert refusal_of(lambda: arm.plain_number(False, "cpu", 0.5, 4)).status == 400
    assert refusal_of(lambda: arm.plain_number("2", "cpu", 0.5, 4)).status == 400
    assert refusal_of(lambda: arm.plain_number(9, "cpu", 0.5, 4)).status == 400


def test_tags_are_an_object_of_text_and_none_means_none() -> None:
    assert arm.tags_of(None) == {}
    assert arm.tags_of({"team": "a"}) == {"team": "a"}
    assert refusal_of(lambda: arm.tags_of("team")).status == 400
    many = {f"k{n}": "v" for n in range(arm.MAX_TAGS + 1)}
    assert refusal_of(lambda: arm.tags_of(many)).status == 400
    assert refusal_of(lambda: arm.tags_of({"team": 1})).status == 400


def test_a_body_nested_past_the_depth_is_refused() -> None:
    nested: Any = "leaf"
    for _ in range(arm.MAX_DEPTH - 1):
        nested = {"n": nested}
    arm.check_depth(nested, 1)
    deeper: Any = {"n": nested}
    assert refusal_of(lambda: arm.check_depth(deeper, 1)).status == 400
    assert refusal_of(lambda: arm.check_depth([[[deeper]]], arm.MAX_DEPTH)).status == 400


def test_only_the_listed_keys_pass_a_body() -> None:
    arm.only_keys({"a": 1}, frozenset({"a"}), "A thing")
    refusal = refusal_of(lambda: arm.only_keys({"b": 1}, frozenset({"a"}), "A thing"))
    assert refusal.code == "InvalidRequestContent"
    assert '"b"' in refusal.message


def test_a_key_needs_a_prefix_and_a_name_with_it() -> None:
    assert arm.may_use("app-", "app-web") is True
    assert arm.may_use("app-", "web") is False
    assert arm.may_use(None, "web") is False


def test_the_refusal_helpers_raise_only_when_they_should() -> None:
    arm.refuse_unless(True, "AuthorizationFailed", "no")
    refusal = refusal_of(lambda: arm.refuse_unless(False, "AuthorizationFailed", "no"))
    assert (refusal.code, refusal.status) == ("AuthorizationFailed", 403)
    arm.over_limit(0, 1, "groups")
    assert refusal_of(lambda: arm.over_limit(1, 1, "groups")).code == "QuotaExceeded"


def test_a_list_answer_is_the_value_of_its_items() -> None:
    assert arm.list_json([{"name": "a"}]) == {"value": [{"name": "a"}]}


def test_read_only_fields_are_dropped_and_the_rest_kept() -> None:
    kept = arm.drop_read_only({"id": "x", "location": "we"}, frozenset({"id"}))
    assert kept == {"location": "we"}


def test_a_resource_id_has_the_full_arm_path() -> None:
    path = arm.resource_id("sub", "rg", "Microsoft.App", "containerApps", "web")
    assert path == "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/containerApps/web"
