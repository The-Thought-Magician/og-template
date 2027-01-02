"""Azure Pipelines: the path and query rules, the definition checks, the runner's pure helpers and
the shapes. No database, no container."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import azure_pipelines as ap
from app.cloud.compute import azure_pipelines_areas as areas
from app.cloud.compute import azure_pipelines_json as j
from app.cloud.compute import azure_pipelines_locations as loc
from app.cloud.compute import azure_pipelines_run as run
from app.cloud.compute.settings_azure_pipelines import AzurePipelinesSettings
from app.cloud.compute.tables_azure_pipelines import AzurePipelineBuild, AzurePipelineDefinition

SETTINGS = AzurePipelinesSettings(azure_pipelines_enabled=True)
APP = SimpleNamespace(cloud_public_url="http://127.0.0.1:9000")
NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)


def _definition(**extra: Any) -> dict[str, Any]:
    step = {
        "task": {"id": j.BASH_TASK, "versionSpec": "3.*"},
        "displayName": "Say",
        "inputs": {"script": "echo hi"},
    }
    body: dict[str, Any] = {
        "name": "build",
        "process": {
            "type": 1,
            "phases": [{"name": "Agent job", "target": {"type": 1}, "steps": [step]}],
        },
    }
    body.update(extra)
    return body


def test_paths_of_the_two_shapes_are_claimed() -> None:
    assert ap._parts("/org/_apis") == ["org", "_apis"]
    assert ap._parts("/org/proj/_apis/build/builds/5") == [
        "org",
        "proj",
        "_apis",
        "build",
        "builds",
        "5",
    ]
    assert ap._parts("/org/proj/_apis/other") is None
    assert ap._parts("/x") is None
    assert ap.matches("/org/_apis", "", {})
    assert not ap.matches("/subscriptions/1", "", {})


def test_a_whole_number_is_read_or_refused() -> None:
    assert ap._int("5", "The build") == 5
    with pytest.raises(Refused) as error:
        ap._int("five", "The build")
    assert error.value.status == 400


def test_the_api_version_is_not_a_filter() -> None:
    assert ap._query("api-version=7.1&$top=3") == {"$top": "3"}


def test_variable_names_become_container_names() -> None:
    assert run.env_name("Build.BuildId") == "BUILD_BUILDID"


def test_the_environment_keeps_valid_names_and_the_last_value() -> None:
    env = run.environment(
        7, "3", "proj", "def", {"my.var": {"value": "v"}, "bad name": "x", "plain": None}
    )
    assert env["BUILD_BUILDID"] == "7"
    assert env["MY_VAR"] == "v"
    assert env["PLAIN"] == ""
    assert "BAD NAME" not in env


def test_macros_become_shell_variables_only_when_defined() -> None:
    assert (
        run.expand("echo $(Build.BuildId) $(Other)", {"BUILD_BUILDID": "7"})
        == "echo ${BUILD_BUILDID} $(Other)"
    )


def test_a_step_command_keeps_the_script_as_one_word() -> None:
    assert run.step_command("echo hi", "") == ("sh", "-c", "echo hi")
    assert run.step_command("echo", "/work") == (
        "sh",
        "-c",
        'cd "$0" && sh -c "$1"',
        "/work",
        "echo",
    )


def test_the_log_budget_cuts_with_a_marker() -> None:
    assert run._cut("abc", 10) == "abc"
    out = run._cut("abcdef", 3)
    assert out.startswith("abc")
    assert run.CUT in out


def test_a_valid_definition_is_kept_in_its_normal_form() -> None:
    out = j.check_definition(_definition(), SETTINGS)
    step = out["process"]["phases"][0]["steps"][0]
    assert step["inputs"] == {"script": "echo hi", "workingDirectory": ""}
    assert step["condition"] == "succeeded()"
    assert out["jobTimeoutInMinutes"] == SETTINGS.azure_pipelines_max_minutes


@pytest.mark.parametrize(
    "change",
    [
        {"process": {"type": 2, "phases": []}},
        {"process": {"type": 1, "yamlFilename": "azure.yml", "phases": []}},
        {"repository": {"type": "GitHub"}},
        {"triggers": [{"triggerType": "continuousIntegration"}]},
        {"demands": ["node"]},
        {"variableGroups": [1]},
        {"jobTimeoutInMinutes": 10000},
        {"tags": "one"},
        {"variables": {"bad name": "x"}},
        {"name": ""},
    ],
)
def test_a_definition_this_machine_does_not_run_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        j.check_definition(_definition(**change), SETTINGS)


def test_a_step_this_machine_does_not_run_is_refused() -> None:
    steps = [{"task": {"id": "0000-other"}, "displayName": "Other", "inputs": {}}]
    raw = _definition(process={"type": 1, "phases": [{"target": {"type": 1}, "steps": steps}]})
    with pytest.raises(Refused) as error:
        j.check_definition(raw, SETTINGS)
    assert error.value.code == "NotSupportedException"


@pytest.mark.parametrize(
    "step",
    [
        {"task": {"id": j.BASH_TASK}, "condition": "never()", "inputs": {"script": "x"}},
        {"task": {"id": j.BASH_TASK}, "failOnStderr": True, "inputs": {"script": "x"}},
        {"task": {"id": j.BASH_TASK}, "inputs": {"script": "x", "targetType": "filePath"}},
        {"task": {"id": j.BASH_TASK}, "inputs": {"script": "x", "workingDirectory": "../up"}},
        {"task": {"id": j.BASH_TASK}, "inputs": {"script": "x", "workingDirectory": "rel"}},
        {"task": {"id": j.BASH_TASK}, "inputs": {"script": "x", "arguments": "-e"}},
        {"task": {"id": j.BASH_TASK}, "timeoutInMinutes": -1, "inputs": {"script": "x"}},
        "not an object",
    ],
)
def test_a_step_with_a_flag_or_input_not_run_here_is_refused(step: Any) -> None:
    raw = _definition(process={"type": 1, "phases": [{"target": {"type": 1}, "steps": [step]}]})
    with pytest.raises(Refused):
        j.check_definition(raw, SETTINGS)


def test_a_phase_must_be_one_agent_job_with_steps() -> None:
    with pytest.raises(Refused):
        j.check_process({"type": 1, "phases": [{"target": {"type": 2}, "steps": []}]}, SETTINGS)
    with pytest.raises(Refused):
        j.check_process({"type": 1, "phases": [{"target": {"type": 1}, "steps": []}]}, SETTINGS)
    with pytest.raises(Refused):
        j.check_process({"type": 1, "phases": []}, SETTINGS)


def test_a_secret_variable_is_never_sent_back() -> None:
    body = j.check_definition(
        _definition(variables={"token": {"value": "s3", "isSecret": True}, "plain": "p"}), SETTINGS
    )
    row = AzurePipelineDefinition(
        id=4,
        name="build",
        revision=2,
        body=body,
        created_at=NOW,
        organization="org",
        project="proj",
    )
    out = j.definition_json(row, APP)
    assert out["variables"]["token"]["value"] is None
    assert out["variables"]["plain"]["value"] == "p"
    assert out["url"] == "http://127.0.0.1:9000/org/proj/_apis/build/definitions/4"


def test_a_build_and_its_timeline_and_log_have_the_azure_names() -> None:
    definition = AzurePipelineDefinition(id=4, name="build", organization="org", project="proj")
    row = AzurePipelineBuild(
        id=9,
        organization="org",
        project="proj",
        definition_id=4,
        number="3",
        status="completed",
        result="succeeded",
        body={"reason": "manual", "sourceBranch": "main"},
        timeline=[{"id": "r1", "type": "Task"}],
        key_id="KEY",
        queued_at=NOW,
        started_at=NOW,
        finished_at=NOW,
    )
    out = j.build_json(row, definition, APP)
    assert out["buildNumber"] == "3"
    assert out["result"] == "succeeded"
    assert out["logs"]["url"].endswith("/builds/9/logs")
    assert j.timeline_json(row, APP)["records"] == row.timeline
    log = SimpleNamespace(log_id=1, created_at=NOW, line_count=2)
    assert j.log_json(log, row, APP)["url"].endswith("/builds/9/logs/1")


def test_the_locations_list_every_route_with_its_version_range() -> None:
    body = loc.options_body()
    assert body["count"] == len(loc.ROUTES) + 1 == 5
    builds = [item for item in body["value"] if item["area"] == "build"]
    assert len(builds) == 4
    assert all("{project}" in item["routeTemplate"] for item in builds)
    assert body["value"][-1]["id"] == areas.RESOURCE_AREAS


def test_the_resource_areas_entry_is_the_location_service() -> None:
    entry = areas.location_entry()
    assert entry["routeTemplate"] == "_apis/resourceAreas/{areaId}"
    assert entry["resourceName"] == "ResourceAreas"


def test_a_timestamp_is_in_azure_form() -> None:
    assert j.iso(None) is None
    assert j.iso(NOW) == "2027-01-01T12:00:00.000Z"


def test_a_step_folder_with_a_nul_is_refused() -> None:
    with pytest.raises(run.ContainerError):
        run.step_command("echo", "a\x00b")


def test_a_step_runs_at_most_the_drivers_exec_limit() -> None:
    """A step is one exec in the box, and the driver's exec takes 600 seconds at most."""
    assert run.MAX_STEP_SECONDS == 600
