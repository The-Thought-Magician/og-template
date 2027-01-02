"""The settings of a Lambda function: what a create or an update takes, what it refuses, and the
base image of a zip function. No database and no container service are used here."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute.amazon_functions_config import (
    code_of,
    dead_letter_arn,
    image_base,
    new_config,
    refuse_settings,
    updated_config,
)
from app.cloud.compute.settings_compute import ComputeSettings

ROLE = "arn:aws:iam::000000000000:role/run"
SETTINGS = ComputeSettings.model_validate({"functions_enabled": True})


def zip_params(**extra: Any) -> dict[str, Any]:
    return {
        "FunctionName": "f",
        "Runtime": "python3.13",
        "Handler": "app.handler",
        "Role": ROLE,
    } | extra


def image_params(**extra: Any) -> dict[str, Any]:
    return {"FunctionName": "f", "PackageType": "Image", "Role": ROLE} | extra


def test_a_new_zip_function_takes_the_defaults() -> None:
    config = new_config(zip_params(), SETTINGS)
    assert config["runtime"] == "python3.13"
    assert config["handler"] == "app.handler"
    assert config["memory_mb"] == 128
    assert config["timeout_s"] == 3
    assert config["ephemeral_mb"] == 512
    assert config["arch"] == "x86_64"
    assert config["package"] == "Zip"
    assert config["dead_letter"] is None


def test_a_new_image_function_takes_no_runtime_or_handler() -> None:
    config = new_config(image_params(), SETTINGS)
    assert config["runtime"] is None
    assert config["handler"] is None
    assert config["package"] == "Image"
    with pytest.raises(Refused):
        new_config(image_params(Runtime="python3.13"), SETTINGS)
    with pytest.raises(Refused):
        new_config(image_params(Handler="app.handler"), SETTINGS)


@pytest.mark.parametrize(
    "changes",
    [
        {"PackageType": "Tarball"},
        {"Role": None},
        {"Role": "not-a-role"},
        {"Runtime": "cobol9"},
        {"Runtime": None},
        {"Handler": None},
        {"Handler": "has space"},
        {"MemorySize": 64},
        {"MemorySize": 999999},
        {"Timeout": 0},
        {"Timeout": 901},
        {"Timeout": 301},
        {"EphemeralStorage": "big"},
        {"EphemeralStorage": {"Size": 1}},
        {"Architectures": "x86_64"},
        {"Architectures": ["x86_64", "arm64"]},
        {"Architectures": ["arm64"]},
        {"DeadLetterConfig": {"TargetArn": "arn:aws:sns:us-east-1:000000000000:t"}},
        {"DeadLetterConfig": "queue"},
    ],
)
def test_a_new_function_setting_out_of_range_is_refused(changes: dict[str, Any]) -> None:
    params = zip_params()
    for key, value in changes.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = value
    with pytest.raises(Refused):
        new_config(params, SETTINGS)


@pytest.mark.parametrize(
    "extra",
    [
        {"SnapStart": {"ApplyOn": "PublishedVersions"}},
        {"TracingConfig": {"Mode": "Active"}},
        {"CodeSigningConfigArn": "arn:x"},
    ],
)
def test_the_settings_this_machine_does_not_run_are_refused(extra: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        refuse_settings(extra)
    with pytest.raises(Refused):
        new_config(zip_params(**extra), SETTINGS)


def test_the_settings_that_are_off_are_accepted() -> None:
    refuse_settings({"SnapStart": {"ApplyOn": "None"}, "TracingConfig": {"Mode": "PassThrough"}})
    refuse_settings({"SnapStart": None, "TracingConfig": None})


def test_a_dead_letter_queue_is_an_sqs_arn_or_nothing() -> None:
    assert dead_letter_arn(None) is None
    assert dead_letter_arn({}) is None
    arn = "arn:aws:sqs:us-east-1:000000000000:dead"
    assert dead_letter_arn({"TargetArn": arn}) == arn
    for bad in ("queue", {"TargetArn": 3}, {"TargetArn": "arn:aws:sns:x:000000000000:y"}):
        with pytest.raises(Refused):
            dead_letter_arn(bad)


def test_code_is_a_zip_or_an_image_and_never_a_bucket() -> None:
    assert code_of({"ZipFile": "abc"}, "Zip") == ("abc", None)
    assert code_of({"ImageUri": "registry.example/app:1"}, "Image") == (
        None,
        "registry.example/app:1",
    )
    with pytest.raises(Refused):
        code_of("zip", "Zip")
    with pytest.raises(Refused):
        code_of({"S3Bucket": "b", "S3Key": "k"}, "Zip")
    with pytest.raises(Refused):
        code_of({"ZipFile": "abc", "ImageUri": "x"}, "Zip")
    with pytest.raises(Refused):
        code_of({"ZipFile": "abc"}, "Image")
    with pytest.raises(Refused):
        code_of({"ImageUri": 7}, "Image")
    with pytest.raises(Refused):
        code_of({"ImageUri": "x"}, "Zip")
    with pytest.raises(Refused):
        code_of({}, "Zip")
    with pytest.raises(Refused):
        code_of({}, "Image")


def test_an_image_reference_is_checked_against_the_allowed_prefixes() -> None:
    with pytest.raises(Refused, match="not allowed"):
        code_of({"ImageUri": "bad image!"}, "Image")


def test_an_update_changes_each_setting_it_names_and_keeps_the_rest() -> None:
    old = new_config(zip_params(Description="first"), SETTINGS)
    new = updated_config(
        old,
        {
            "Runtime": "python3.12",
            "Handler": "app.other",
            "Role": ROLE,
            "Description": "second",
            "MemorySize": 256,
            "Timeout": 9,
            "EphemeralStorage": {"Size": 1024},
            "Environment": {"Variables": {"A": "1"}},
            "DeadLetterConfig": {"TargetArn": "arn:aws:sqs:us-east-1:000000000000:dead"},
        },
        SETTINGS,
    )
    assert new["runtime"] == "python3.12"
    assert new["handler"] == "app.other"
    assert new["description"] == "second"
    assert new["memory_mb"] == 256
    assert new["timeout_s"] == 9
    assert new["ephemeral_mb"] == 1024
    assert new["env"] == {"A": "1"}
    assert new["dead_letter"] == "arn:aws:sqs:us-east-1:000000000000:dead"
    assert new["arch"] == "x86_64"


def test_an_update_with_nothing_named_keeps_the_settings() -> None:
    old = new_config(zip_params(), SETTINGS)
    assert updated_config(old, {}, SETTINGS) == old


def test_an_update_can_clear_the_description_and_the_dead_letter_queue() -> None:
    old = new_config(
        zip_params(
            Description="gone",
            DeadLetterConfig={"TargetArn": "arn:aws:sqs:us-east-1:000000000000:dead"},
        ),
        SETTINGS,
    )
    new = updated_config(old, {"Description": None, "DeadLetterConfig": {}}, SETTINGS)
    assert new["description"] == "gone"
    assert new["dead_letter"] is None
    cleared = updated_config(old, {"Description": ""}, SETTINGS)
    assert cleared["description"] == ""


@pytest.mark.parametrize(
    "changes",
    [
        {"Runtime": "python3.12"},
        {"Handler": "app.other"},
    ],
)
def test_an_image_function_takes_no_runtime_or_handler_on_update(changes: dict[str, Any]) -> None:
    old = new_config(image_params(), SETTINGS)
    with pytest.raises(Refused):
        updated_config(old, changes, SETTINGS)


@pytest.mark.parametrize(
    "changes",
    [
        {"Handler": "has space"},
        {"Role": "not-a-role"},
        {"Runtime": "cobol9"},
        {"MemorySize": 1},
        {"Timeout": 901},
        {"EphemeralStorage": 3},
        {"EphemeralStorage": {"Size": 1}},
        {"DeadLetterConfig": "queue"},
    ],
)
def test_an_update_out_of_range_is_refused(changes: dict[str, Any]) -> None:
    old = new_config(zip_params(), SETTINGS)
    with pytest.raises(Refused):
        updated_config(old, changes, SETTINGS)


def test_a_zip_function_needs_a_base_image_for_its_runtime() -> None:
    config = new_config(zip_params(), SETTINGS)
    assert image_base(config, SETTINGS).startswith("public.ecr.aws/lambda/python")
    with pytest.raises(Refused):
        image_base({"runtime": "cobol9"}, SETTINGS)


def test_an_x86_function_is_the_only_architecture_taken() -> None:
    assert new_config(zip_params(Architectures=["x86_64"]), SETTINGS)["arch"] == "x86_64"
