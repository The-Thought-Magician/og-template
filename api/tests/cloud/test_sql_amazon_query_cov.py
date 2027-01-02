"""RDS and ElastiCache query forms: each refusal of a field, a list and a tag list, and a form
with more fields than the queue server allows. Pure functions; no database and no container."""

import pytest

from app.cloud.call import Refused
from app.cloud.sql import amazon_query
from app.cloud.sql.amazon_query import Params


def test_a_required_text_that_is_missing_is_refused_by_name() -> None:
    with pytest.raises(Refused) as error:
        Params({}).text("DBInstanceIdentifier", required=True)
    assert error.value.code == "MissingParameter"
    assert "DBInstanceIdentifier" in error.value.message


def test_a_text_outside_its_length_is_refused_and_an_optional_missing_one_is_none() -> None:
    params = Params({"Name": "abcd"})
    assert params.text("Missing") is None
    with pytest.raises(Refused) as too_long:
        params.text("Name", high=3)
    assert too_long.value.code == "InvalidParameterValue"
    with pytest.raises(Refused):
        params.text("Name", low=5)


def test_a_required_integer_that_is_missing_is_refused_by_name() -> None:
    with pytest.raises(Refused) as error:
        Params({}).integer("NumCacheNodes", 1, 1, required=True)
    assert error.value.code == "MissingParameter"
    assert "NumCacheNodes" in error.value.message


def test_a_list_numbered_from_zero_is_refused() -> None:
    with pytest.raises(Refused) as error:
        Params({"Tags.Tag.0.Key": "a"}).items("Tags")
    assert error.value.code == "InvalidParameterValue"


def test_a_list_item_given_under_two_member_names_is_a_repeat() -> None:
    params = Params({"Tags.Tag.1.Key": "a", "Tags.Other.1.Key": "b"})
    with pytest.raises(Refused) as error:
        params.items("Tags")
    assert "repeats item 1" in error.value.message


def test_a_plain_list_longer_than_its_limit_is_refused() -> None:
    params = Params({"Keys.member.1": "a", "Keys.member.2": "b"})
    assert params.texts("Keys") == ["a", "b"]
    with pytest.raises(Refused) as error:
        params.texts("Keys", limit=1)
    assert "more than 1 items" in error.value.message


def test_a_plain_list_with_a_field_under_an_item_is_refused() -> None:
    with pytest.raises(Refused) as error:
        Params({"Keys.member.1.Name": "a"}).texts("Keys")
    assert "must hold plain values" in error.value.message


def test_a_tag_given_twice_under_one_key_is_refused() -> None:
    params = Params(
        {
            "Tags.Tag.1.Key": "team",
            "Tags.Tag.1.Value": "ops",
            "Tags.Tag.2.Key": "team",
            "Tags.Tag.2.Value": "dev",
        }
    )
    with pytest.raises(Refused) as error:
        params.tags()
    assert "given twice" in error.value.message


def test_a_tag_without_its_value_is_refused() -> None:
    with pytest.raises(Refused) as error:
        Params({"Tags.Tag.1.Key": "team"}).tags()
    assert "Key and a Value" in error.value.message


def test_a_form_with_more_fields_than_the_queue_server_allows_is_refused() -> None:
    fields = [f"Field{number}=x" for number in range(amazon_query.MAX_FIELDS + 1)]
    with pytest.raises(Refused) as error:
        amazon_query.decode("&".join(["Action=X", *fields]))
    assert error.value.code == "InvalidParameterValue"
    assert "too many parameters" in error.value.message
