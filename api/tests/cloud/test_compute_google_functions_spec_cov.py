"""The checks of a 2nd gen function and a build, the name checks, and the settings that stop a start
when they are wrong. Each refusal is the one the client reads: its code and its sentence. No
database, no container."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.cloud.call import Refused
from app.cloud.compute import google_functions_spec as spec
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_azure_containers import azure_containers_settings
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings

TOKEN = "a" * 32
LIMITS = {"memory_mb": 1024.0, "cpus": 2.0}


def functions() -> GoogleFunctionsSettings:
    return GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"})


def function_body() -> dict[str, Any]:
    return {
        "buildConfig": {
            "runtime": "python312",
            "entryPoint": "main",
            "source": {"storageSource": {"object": TOKEN}},
        }
    }


def build() -> dict[str, Any]:
    return {
        "source": {"storageSource": {"object": TOKEN}},
        "steps": [{"name": "alpine:3.20", "args": ["echo", "hi"]}],
    }


def test_a_function_whose_build_config_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        spec.function_body({"buildConfig": "python312"}, LIMITS, functions())
    assert refused.value.code == "INVALID_ARGUMENT"
    assert refused.value.message == "buildConfig must be an object."


def test_a_function_whose_source_is_not_an_uploaded_archive_is_refused() -> None:
    body = function_body()
    body["buildConfig"]["source"] = {}
    with pytest.raises(Refused) as refused:
        spec.function_body(body, LIMITS, functions())
    assert refused.value.code == "INVALID_ARGUMENT"
    assert "uploaded archive" in refused.value.message


def test_a_build_step_whose_args_are_not_a_list_is_refused() -> None:
    body = build()
    body["steps"][0]["args"] = "echo hi"
    with pytest.raises(Refused) as refused:
        spec.build_body(body, functions())
    assert refused.value.code == "INVALID_ARGUMENT"
    assert "args is a list" in refused.value.message


def test_a_build_option_at_its_default_is_accepted_and_one_off_its_default_is_not() -> None:
    body = build()
    body["options"] = {"logging": "LOGGING_UNSPECIFIED", "machineType": "UNSPECIFIED"}
    kept = spec.build_body(body, functions())
    assert kept["steps"][0]["name"] == "alpine:3.20"
    assert kept["steps"][0]["args"] == ["echo", "hi"]

    body["options"] = {"logging": "GCS_ONLY"}
    with pytest.raises(Refused) as refused:
        spec.build_body(body, functions())
    assert refused.value.code == "UNIMPLEMENTED"
    assert "logging" in refused.value.message


def test_an_id_that_is_not_a_build_name_is_not_found() -> None:
    with pytest.raises(Refused) as refused:
        x.uuid_of("not-a-build", "The build")
    assert refused.value.code == "NOT_FOUND"
    assert refused.value.message == "The build is not found: it is not a name this server made."


def test_a_runtime_name_that_is_not_lower_case_stops_the_start() -> None:
    with pytest.raises(ValidationError):
        GoogleFunctionsSettings(google_functions_runtimes={"Python312": "python:3.12-slim"})


def test_a_runtime_image_that_is_not_an_image_reference_stops_the_start() -> None:
    with pytest.raises(ValidationError):
        GoogleFunctionsSettings(google_functions_runtimes={"python312": "not an image"})


def test_the_azure_container_settings_are_read_once_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLOUD_AZURE_CONTAINERS", "true")
    azure_containers_settings.cache_clear()
    try:
        first = azure_containers_settings()
        assert first.cloud_azure_containers is True
        assert azure_containers_settings() is first
    finally:
        azure_containers_settings.cache_clear()
