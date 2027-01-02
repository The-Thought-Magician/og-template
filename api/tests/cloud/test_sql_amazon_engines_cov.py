"""The engine rules of RDS and ElastiCache: a parameter-group family this server has, and a name
the server accepts. Pure functions; no database and no container."""

import pytest

from app.cloud.call import Refused
from app.cloud.sql.amazon_engines import check_name, family_ok


@pytest.mark.parametrize(("kind", "family"), [("rds", "postgres17"), ("elasticache", "valkey8")])
def test_a_family_this_server_has_is_accepted(kind: str, family: str) -> None:
    family_ok(kind, family)


@pytest.mark.parametrize(("kind", "family"), [("rds", "mysql8"), ("elasticache", "redis7")])
def test_a_family_this_server_lacks_is_refused_with_its_name(kind: str, family: str) -> None:
    with pytest.raises(Refused) as error:
        family_ok(kind, family)
    assert error.value.code == "InvalidParameterValue"
    assert f"{family} is not a family this server has" in error.value.message


@pytest.mark.parametrize("name", ["db-one", "a", "db-1-two"])
def test_a_name_of_lower_case_words_is_kept(name: str) -> None:
    assert check_name(name, "InvalidParameterValue") == name


@pytest.mark.parametrize("name", ["Db_One", "1db", "db--one", "a" * 64])
def test_a_name_the_server_does_not_accept_is_refused_with_the_given_code(name: str) -> None:
    with pytest.raises(Refused) as error:
        check_name(name, "InvalidDBInstanceIdentifier")
    assert error.value.code == "InvalidDBInstanceIdentifier"
    assert "is not a name this server accepts" in error.value.message
