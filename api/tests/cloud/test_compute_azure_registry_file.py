"""Azure Container Registry tasks and runs: the task file form, the encoded form, and each check of
a body. No database, no container."""

import base64

import pytest

from app.cloud.call import Refused
from app.cloud.compute import azure_registry_file as file


def encode(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def test_a_task_file_gives_its_commands_in_order() -> None:
    text = 'version: v1.1.0\n# a comment\n\nsteps:\n  - cmd: "echo one"\n  - cmd: echo two\n'
    assert file.parse_steps(text) == ["echo one", "echo two"]


def test_an_encoded_task_gives_the_same_commands() -> None:
    assert file.encoded_steps(encode("steps:\n  - cmd: echo hi\n")) == ["echo hi"]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "version: v1.1.0\n",
        "steps:\n",
        "steps:\n  - build: -t x .\n",
        "version: 1.1\nsteps:\n  - cmd: echo\n",
        "  - cmd: echo first\nsteps:\n",
        "steps:\n  - cmd: \n",
        "steps:\n  - cmd: " + "x" * 3000 + "\n",
        "steps:\n" + "  - cmd: echo\n" * 51,
        "steps:\n  - cmd: echo\n\x00",
        "x" * 70000,
    ],
)
def test_a_task_file_this_machine_cannot_run_is_refused(text: str) -> None:
    with pytest.raises(Refused) as refused:
        file.parse_steps(text)
    assert refused.value.status == 400


def test_a_refused_line_is_named_by_number_and_never_echoed() -> None:
    with pytest.raises(Refused) as refused:
        file.parse_steps("steps:\n  - cmd: echo ok\n  - secret-token-line\n")
    assert "Line 3" in refused.value.message
    assert "secret-token-line" not in refused.value.message


@pytest.mark.parametrize("content", ["!!!", "----", base64.b64encode(b"\xff\xfe").decode()])
def test_an_encoded_task_that_is_not_base64_utf8_is_refused(content: str) -> None:
    with pytest.raises(Refused):
        file.encoded_steps(content)


def test_the_platform_is_linux_amd64_and_the_default() -> None:
    assert file.check_platform(None) == {"os": "Linux", "architecture": "amd64"}
    assert file.check_platform({"os": "Linux", "architecture": "amd64"}) == {
        "os": "Linux",
        "architecture": "amd64",
    }


@pytest.mark.parametrize(
    "value",
    ["linux", {"os": "Windows"}, {"architecture": "arm64"}, {"variant": "v8"}, {"bogus": 1}],
)
def test_a_platform_this_machine_does_not_run_is_refused(
    value: str | dict[str, object],
) -> None:
    with pytest.raises(Refused):
        file.check_platform(value)


def test_the_box_has_one_cpu() -> None:
    assert file.check_cpus(None) == {"cpu": 1}
    assert file.check_cpus({"cpu": 1}) == {"cpu": 1}
    for value in ({"cpu": 2}, {"cpu": True}, {"cpu": 1, "agentPoolName": "x"}, "one"):
        with pytest.raises(Refused):
            file.check_cpus(value)


def test_a_timeout_is_seconds_up_to_the_limit_and_defaults_to_an_hour() -> None:
    assert file.check_timeout(None, 60) == 3600
    assert file.check_timeout(None, 1) == 60
    assert file.check_timeout(120, 60) == 120
    for value in (0, 3601, True, "60"):
        with pytest.raises(Refused):
            file.check_timeout(value, 60)


def test_values_keep_their_names_and_text() -> None:
    assert file.check_values(None) == {}
    assert file.check_values([{"name": "image.tag", "value": "v1", "isSecret": True}]) == {
        "image.tag": "v1"
    }


@pytest.mark.parametrize(
    "values",
    [
        {"name": "x"},
        ["not an object"],
        [{"name": "bad name"}],
        [{"name": "1digit"}],
        [{"name": "ok", "value": 3}],
        [{"name": "ok", "value": "x" * 5000}],
        [{"name": "ok", "bogus": 1}],
        [{"value": "no name"}],
        [{"name": "ok", "value": "a\x00"}],
        [{"name": f"n{i}"} for i in range(51)],
    ],
)
def test_a_bad_value_is_refused(values: list[dict[str, object]]) -> None:
    with pytest.raises(Refused):
        file.check_values(values)


def test_a_source_address_an_archive_or_a_login_is_refused() -> None:
    file.check_sources({"credentials": None, "sourceLocation": "", "isArchiveEnabled": False})
    for body in (
        {"sourceLocation": "https://example.invalid/repo.git"},
        {"isArchiveEnabled": True},
        {"credentials": {"customRegistries": {"x": {}}}},
    ):
        with pytest.raises(Refused):
            file.check_sources(body)


def test_a_trigger_is_refused_when_it_would_start_a_run_here() -> None:
    file.check_triggers(None)
    file.check_triggers({"sourceTriggers": [], "timerTriggers": []})
    for value in (
        {"sourceTriggers": [{"name": "x"}]},
        {"baseImageTrigger": {"name": "b"}},
        {"timerTriggers": [{"schedule": "*"}]},
        "no",
    ):
        with pytest.raises(Refused):
            file.check_triggers(value)


def test_a_managed_identity_is_refused_and_none_is_allowed() -> None:
    file.check_identity(None)
    file.check_identity({"type": "None"})
    with pytest.raises(Refused):
        file.check_identity({"type": "SystemAssigned"})


def test_only_an_encoded_task_step_is_kept() -> None:
    step = {"type": "EncodedTask", "encodedTaskContent": encode("steps:\n  - cmd: echo\n")}
    assert file.check_step(step) == step["encodedTaskContent"]


@pytest.mark.parametrize(
    "step",
    [
        None,
        {"type": "Docker", "dockerFilePath": "Dockerfile"},
        {"type": "FileTask", "taskFilePath": "a.yaml"},
        {"type": "Other"},
        {"type": "EncodedTask", "encodedTaskContent": 5},
        {
            "type": "EncodedTask",
            "encodedTaskContent": encode("steps:\n  - cmd: echo\n"),
            "contextPath": "https://x",
        },
        {
            "type": "EncodedTask",
            "encodedTaskContent": encode("steps:\n  - cmd: echo\n"),
            "contextAccessToken": "t",
        },
        {
            "type": "EncodedTask",
            "encodedTaskContent": encode("steps:\n  - cmd: echo\n"),
            "baseImageDependencies": [{"type": "x"}],
        },
        {
            "type": "EncodedTask",
            "encodedTaskContent": encode("steps:\n  - cmd: echo\n"),
            "encodedValuesContent": "x",
        },
        {
            "type": "EncodedTask",
            "encodedTaskContent": encode("steps:\n  - cmd: echo\n"),
            "values": [{"name": "a"}],
        },
        {
            "type": "EncodedTask",
            "encodedTaskContent": encode("steps:\n  - cmd: echo\n"),
            "bogus": 1,
        },
        {"type": "EncodedTask", "encodedTaskContent": "not base64 !!"},
    ],
)
def test_a_step_this_machine_does_not_run_is_refused(step: dict[str, object]) -> None:
    with pytest.raises(Refused):
        file.check_step(step)
