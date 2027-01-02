"""Cloud Build triggers: the fields a trigger may keep, its refusals, and the name rule of a key. No
database."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_build_triggers as triggers
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings


def fn() -> GoogleFunctionsSettings:
    return GoogleFunctionsSettings()


def build(**extra: object) -> dict:
    return {"build": {"steps": [{"name": "ubuntu", "args": ["echo", "hi"]}], **extra}}


def test_a_trigger_with_an_inline_build_is_kept() -> None:
    kept = triggers.checked({"name": "team-a", "description": "d", **build()}, fn())
    assert kept["name"] == "team-a"
    assert kept["build"]["steps"][0]["name"] == "ubuntu"


@pytest.mark.parametrize(
    "field",
    ["triggerTemplate", "github", "webhookConfig", "pubsubConfig", "filter", "serviceAccount"],
)
def test_a_source_or_event_field_is_refused_with_a_sentence(field: str) -> None:
    with pytest.raises(Refused) as refused:
        triggers.checked({field: {"x": 1}, **build()}, fn())
    assert refused.value.code == "UNIMPLEMENTED"


def test_a_trigger_needs_an_inline_build() -> None:
    with pytest.raises(Refused) as refused:
        triggers.checked({"name": "x"}, fn())
    assert refused.value.status == 400


def test_a_source_inside_the_build_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        triggers.checked(
            {"build": {"steps": [{"name": "ubuntu"}], "source": {"storageSource": {}}}}, fn()
        )
    assert refused.value.code == "UNIMPLEMENTED"


def test_disabled_and_name_must_have_their_types() -> None:
    with pytest.raises(Refused):
        triggers.checked({"disabled": "yes", **build()}, fn())
    with pytest.raises(Refused):
        triggers.checked({"name": 5, **build()}, fn())


def test_a_key_names_a_trigger_only_with_its_prefix() -> None:
    with pytest.raises(Refused):
        triggers._name_allowed(None, "")
    with pytest.raises(Refused):
        triggers._name_allowed("team-", "other")
    triggers._name_allowed("team-", "team-a")
    triggers._name_allowed("team-", "")
