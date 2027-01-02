"""Amazon's shared monitor helpers without the database: a key's name with its prefix and a star
ARN, and the two tag shapes CloudWatch Logs and CloudWatch send, each checked for its size and for
the types of its keys and values. No cloud is called."""

import pytest

from app.cloud.monitor import amazon_base
from app.cloud.monitor.common import Problem


def test_a_key_is_the_last_part_of_an_arn_without_its_prefix() -> None:
    arn = "arn:aws:cloudwatch:us-east-1:000000000000:alarm:app-latency"
    assert amazon_base.key_of(arn, "app-") == "latency"
    assert amazon_base.key_of("app-latency", "app-") == "latency"
    assert amazon_base.key_of("latency", "app-") == "latency"


def test_an_arn_that_ends_in_a_star_names_every_item() -> None:
    assert amazon_base.key_of("arn:aws:logs:us-east-1:000000000000:log-group:app:*") == "*"


def test_a_tag_map_is_read_and_checked_for_size_and_types() -> None:
    assert amazon_base.tags_from_map(None) == {}
    assert amazon_base.tags_from_map({"team": "ops"}) == {"team": "ops"}
    with pytest.raises(Problem, match="at most 50 keys"):
        amazon_base.tags_from_map({str(index): "v" for index in range(51)})
    with pytest.raises(Problem, match="1 to 128"):
        amazon_base.tags_from_map({"": "v"})
    with pytest.raises(Problem, match="1 to 128"):
        amazon_base.tags_from_map({"k" * 129: "v"})
    with pytest.raises(Problem, match="1 to 128"):
        amazon_base.tags_from_map({"k": 1})
    with pytest.raises(Problem, match="1 to 128"):
        amazon_base.tags_from_map({"k": "v" * 257})


def test_a_tag_list_is_read_and_checked_for_size_and_types() -> None:
    assert amazon_base.tags_from_list(None) == {}
    assert amazon_base.tags_from_list([{"Key": "team", "Value": "ops"}]) == {"team": "ops"}
    assert amazon_base.tags_from_list([{"Key": "flag"}]) == {"flag": ""}
    with pytest.raises(Problem, match="list of at most 50"):
        amazon_base.tags_from_list({"Key": "team"})
    with pytest.raises(Problem, match="list of at most 50"):
        amazon_base.tags_from_list([{"Key": str(index)} for index in range(51)])
    with pytest.raises(Problem, match="needs a Key"):
        amazon_base.tags_from_list([{"Value": "ops"}])
    with pytest.raises(Problem, match="1 to 128"):
        amazon_base.tags_from_list([{"Key": "team", "Value": "v" * 257}])
