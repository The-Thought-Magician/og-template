"""Azure SQL calls without a database or a container: the addresses, the api-versions, the sizes,
the names, the passwords and the parameters. Each refusal is checked once, in Azure's words.
These tests have not been run yet: the run is at the end of the list.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_sizes as sizes

SUB = "00000000-0000-4000-8000-000000000001"
PG_SERVER = (
    f"/subscriptions/{SUB}/resourceGroups/rg1/providers/"
    "Microsoft.DBforPostgreSQL/flexibleServers/app-db"
)


def call_with(query: str = "", body: bytes = b"") -> Any:
    return SimpleNamespace(request=SimpleNamespace(query=query, body=body, request_id="r1"))


def refusal(work: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value


def test_a_postgres_address_is_parsed_with_its_resource_and_child() -> None:
    target = arm.parse(f"{PG_SERVER}/databases/shop")
    assert target is not None
    assert target.namespace == arm.POSTGRES
    assert target.resource_group == "rg1"
    assert target.pairs == (("flexibleServers", "app-db"), ("databases", "shop"))
    assert target.resource_id() == f"{PG_SERVER}/databases/shop"


def test_an_action_word_and_a_list_are_read_as_the_tail() -> None:
    start = arm.parse(f"{PG_SERVER}/start")
    assert start is not None and start.tail == "start" and len(start.pairs) == 1
    listing = arm.parse(f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.Cache/redis")
    assert listing is not None and listing.pairs == () and listing.tail == "redis"


def test_a_name_from_another_namespace_is_not_ours() -> None:
    other = f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.Web/sites/x"
    assert arm.parse(other) is None
    assert arm.parse("/secrets/x") is None


def test_the_family_picks_the_api_version() -> None:
    cache = arm.parse(f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.Cache/redis/x")
    enterprise = arm.parse(
        f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.Cache/redisEnterprise/x"
    )
    assert cache is not None and enterprise is not None
    assert cache.family == "redis" and enterprise.family == "redisenterprise"
    arm.check_version(call_with("api-version=2024-11-01"), cache)
    arm.check_version(call_with("api-version=2026-09-01"), enterprise)


def test_a_missing_api_version_is_refused_in_azure_words() -> None:
    target = arm.parse(PG_SERVER)
    assert target is not None
    error = refusal(lambda: arm.check_version(call_with(""), target))
    assert error.code == "MissingApiVersionParameter" and error.status == 400


def test_an_unknown_api_version_is_refused_and_lists_the_supported_ones() -> None:
    target = arm.parse(PG_SERVER)
    assert target is not None
    error = refusal(lambda: arm.check_version(call_with("api-version=1999-01-01"), target))
    assert error.code == "InvalidApiVersionParameter"
    assert "2026-10-01" in error.message


def test_a_json_body_must_be_an_object() -> None:
    assert arm.body_of(call_with(body=b"")) == {}
    assert arm.body_of(call_with(body=b'{"a": 1}')) == {"a": 1}
    for bad in (b"[1]", b"not json", b'"text"'):
        assert (
            refusal(lambda bad=bad: arm.body_of(call_with(body=bad))).code
            == "InvalidRequestContent"
        )
    big = b"{" + b" " * arm.MAX_JSON + b"}"
    assert refusal(lambda: arm.body_of(call_with(body=big))).status == 413


def test_the_properties_of_a_body_must_be_an_object() -> None:
    assert arm.properties_of({}) == {}
    assert refusal(lambda: arm.properties_of({"properties": [1]})).code == "InvalidRequestContent"


def test_a_name_that_breaks_the_pattern_is_refused() -> None:
    arm.check_name("app-db", sizes.SERVER_NAME, "server")
    error = refusal(lambda: arm.check_name("App_DB", sizes.SERVER_NAME, "server"))
    assert error.code == "InvalidResourceName"
    assert refusal(lambda: arm.check_name("-x", sizes.SERVER_NAME, "server")).status == 400


def test_a_key_sees_only_the_names_with_its_prefix() -> None:
    arm.may_use(auth.Caller("key", None, None, sql_prefix="app-"), "app-db")
    error = refusal(lambda: arm.may_use(auth.Caller("key", None, None, sql_prefix="app-"), "other"))
    assert error.code == "AuthorizationFailed" and error.status == 403
    no_prefix = auth.Caller("key", None, None)
    assert refusal(lambda: arm.may_use(no_prefix, "app-db")).status == 403


def test_the_envelope_has_the_type_the_client_expects() -> None:
    target = arm.parse(PG_SERVER)
    assert target is not None
    item = arm.resource(target, {"state": "Ready"}, location="westus", sku={"name": "x"})
    assert item["type"] == "Microsoft.DBforPostgreSQL/flexibleServers"
    assert item["name"] == "app-db" and item["location"] == "westus"
    child = arm.resource(target.child("databases", "shop"), {"charset": "UTF8"})
    assert child["type"] == "Microsoft.DBforPostgreSQL/flexibleServers/databases"
    assert "location" not in child


def test_the_not_found_names_the_resource() -> None:
    target = arm.parse(PG_SERVER)
    assert target is not None
    error = arm.not_found(target)
    assert error.code == "ResourceNotFound" and error.status == 404
    assert "flexibleServers/app-db" in error.message


def test_the_error_body_is_azures_shape() -> None:
    response = arm.render(Refused("NotSupported", "Nope."), "r1")
    assert response.status_code == 400
    assert response.headers["x-ms-request-id"] == "r1"


def test_a_login_cannot_be_a_reserved_name() -> None:
    sizes.check_login("app_admin")
    assert refusal(lambda: sizes.check_login("admin")).code == "InvalidParameter"
    assert refusal(lambda: sizes.check_login("9start")).code == "InvalidParameter"


@pytest.mark.parametrize(
    "password",
    ["short1A", "alllowercase1", "ALLUPPERCASE", "Bad\x01Pass1", "abcdefgh"],
)
def test_a_weak_password_is_refused(password: str) -> None:
    assert refusal(lambda: sizes.check_password(password)).code == "PasswordNotComplex"


def test_a_password_of_three_kinds_is_accepted() -> None:
    sizes.check_password("Good-pass1")
    assert refusal(lambda: sizes.check_password("x" * 129)).code == "PasswordNotComplex"


def test_a_postgres_size_and_tier_must_match() -> None:
    assert sizes.postgres_sku("Standard_B2s", "Burstable") == (2, 4096)
    assert refusal(lambda: sizes.postgres_sku("Standard_X99", "Burstable")).code == "NotSupported"
    assert (
        refusal(lambda: sizes.postgres_sku("Standard_B2s", "GeneralPurpose")).code
        == "InvalidParameter"
    )


def test_a_redis_sku_needs_its_family_and_a_known_size() -> None:
    assert sizes.redis_memory({"name": "Standard", "family": "C", "capacity": 1}) == 1024
    assert sizes.redis_memory({"name": "Premium", "family": "P", "capacity": 1}) == 6144
    assert (
        refusal(lambda: sizes.redis_memory({"name": "Basic", "family": "P", "capacity": 1})).code
        == "NotSupported"
    )
    assert (
        refusal(lambda: sizes.redis_memory({"name": "Basic", "family": "C", "capacity": 9})).code
        == "NotSupported"
    )
    assert (
        refusal(lambda: sizes.redis_memory({"name": "Basic", "family": "C", "capacity": "1"})).code
        == "InvalidParameter"
    )


def test_an_enterprise_tier_that_needs_its_software_is_refused() -> None:
    assert sizes.enterprise_memory("Balanced_B3") == 3072
    assert refusal(lambda: sizes.enterprise_memory("Enterprise_E10")).code == "NotSupported"


def test_a_postgres_parameter_is_checked_for_range_and_number() -> None:
    assert sizes.check_parameter("max_connections", "200") == "200"
    assert refusal(lambda: sizes.check_parameter("max_connections", "5")).code == "InvalidParameter"
    assert (
        refusal(lambda: sizes.check_parameter("max_connections", "1;drop")).code
        == "InvalidParameter"
    )
    assert refusal(lambda: sizes.check_parameter("fsync", "on")).code == "ParameterNotAvailable"


def test_the_redis_eviction_policies_are_the_ones_valkey_runs() -> None:
    assert sizes.check_choice("volatile-lru", sizes.REDIS_POLICIES, "policy") == "volatile-lru"
    assert (
        refusal(lambda: sizes.check_choice("random", sizes.REDIS_POLICIES, "policy")).code
        == "InvalidParameter"
    )


def test_the_management_audience_is_the_one_the_sign_in_gives() -> None:
    assert arm.MANAGEMENT_AUDIENCE == "https://management.azure.com/"
    assert auth.AZURE_AUDIENCE != arm.MANAGEMENT_AUDIENCE
