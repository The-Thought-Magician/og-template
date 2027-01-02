"""OCIR management: the names, the body rules, the flags and the image ids."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute import oracle_registry
from app.cloud.compute.oracle_registry_calls import CLOUD, FIRST_PUSH
from app.cloud.compute.oracle_registry_spec import (
    CREATE_KEYS,
    UPDATE_KEYS,
    check_body,
    check_display_name,
    flags_of,
    image_id,
    image_number,
)


def test_display_names_are_namespace_and_name() -> None:
    assert check_display_name("local/app") == "local/app"
    assert check_display_name("local/team/app") == "local/team/app"
    for bad in ("nosplit", "App/x", "local/", 7):
        with pytest.raises(Refused):
            check_display_name(bad)


def test_unbuilt_body_keys_are_refused() -> None:
    with pytest.raises(Refused):
        check_body({"upstreamUrl": "https://example.invalid"}, CREATE_KEYS)
    with pytest.raises(Refused):
        check_body({"bogus": 1}, CREATE_KEYS)
    check_body({"isPublic": True}, UPDATE_KEYS)


def test_flags_take_defaults_and_refuse_wrong_types() -> None:
    defaults = {"isPublic": False, "isImmutable": False}
    assert flags_of({"isPublic": True}, defaults) == {"isPublic": True, "isImmutable": False}
    with pytest.raises(Refused):
        flags_of({"isPublic": "yes"}, defaults)


def test_image_ids_round_trip_and_others_are_not_found() -> None:
    assert image_number(image_id(42)) == 42
    with pytest.raises(Refused):
        image_number("ocid1.other.oc1..x")


def test_the_routes_and_the_cloud_key_are_fixed() -> None:
    assert oracle_registry.matches("/20160918/container/repositories", "", {})
    assert not oracle_registry.matches("/20160918/instances", "", {})
    assert CLOUD == "oracle" and "first push" in FIRST_PUSH
