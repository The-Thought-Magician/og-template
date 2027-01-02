"""The checks of an Azure Pipelines definition, through the server's door: each part this machine
does not run is refused with its plain sentence, each limit is enforced, and a part it does run is
kept in its normal form. No container starts."""

from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute import azure_pipelines_json as j
from app.cloud.compute import azure_pipelines_run as run_mod
from app.config import Settings
from tests.cloud.azure_pipelines_support import BUILD_API, STEP, Door, Recorder

DEFS = f"{BUILD_API}/definitions"
BASH = j.BASH_TASK
VE = "ValidationException"
NOT_RUN = "NotSupportedException"


@pytest.fixture
async def door(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Door]:
    monkeypatch.setenv("AZURE_PIPELINES_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    recorder = Recorder()
    run_mod.use_runner(cast(run_mod.AzureRunner, recorder))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(cloud), base_url="http://test"
        ) as http:
            yield Door(cloud, cloud_settings, http, recorder)
    finally:
        run_mod.use_runner(None)


def step(**extra: Any) -> dict[str, Any]:
    return {"task": {"id": BASH}, "inputs": {"script": "echo hi"}} | extra


def process(steps: list[Any] | None = None, **phase: Any) -> dict[str, Any]:
    """A designer process with one agent-job phase; `phase` sets or replaces the phase's keys."""
    base: dict[str, Any] = {
        "name": "Agent job",
        "target": {"type": 1},
        "steps": [STEP] if steps is None else steps,
    }
    return {"type": 1, "phases": [base | phase]}


def body(**changes: Any) -> dict[str, Any]:
    """A definition this machine runs, with the top-level keys `changes` set or replaced."""
    return {"name": "ci", "process": process()} | changes


def refused(response: httpx.Response) -> tuple[int, str, str]:
    out = response.json()
    return response.status_code, out["typeKey"], out["message"]


REFUSED: list[Any] = [
    pytest.param(
        body(process="x"), 400, VE, "The process of a definition is an object.", id="process"
    ),
    pytest.param(
        body(process={"type": 1, "yamlFilename": "azure.yml", "phases": []}),
        400,
        NOT_RUN,
        "YAML pipelines are not read on this machine: define the steps in the designer form "
        "(process type 1).",
        id="yaml-file",
    ),
    pytest.param(
        body(process={"type": 2, "phases": []}),
        400,
        NOT_RUN,
        "YAML pipelines are not read on this machine: define the steps in the designer form "
        "(process type 1).",
        id="process-type",
    ),
    pytest.param(
        body(process={"type": 1, "phases": [process()["phases"][0]] * 2}),
        400,
        NOT_RUN,
        "A build on this machine is one agent job: give the definition exactly one phase.",
        id="two-phases",
    ),
    pytest.param(
        body(process={"type": 1, "phases": "one"}),
        400,
        NOT_RUN,
        "A build on this machine is one agent job: give the definition exactly one phase.",
        id="phases-not-a-list",
    ),
    pytest.param(
        body(process={"type": 1, "phases": [5]}),
        400,
        VE,
        "A phase has 1 to 50 steps.",
        id="phase-not-an-object",
    ),
    pytest.param(
        body(process=process(target={"type": 2})),
        400,
        NOT_RUN,
        "Server jobs and deployment groups are not run on this machine: use an agent job.",
        id="server-job",
    ),
    pytest.param(body(process=process([])), 400, VE, "A phase has 1 to 50 steps.", id="no-steps"),
    pytest.param(
        body(process=process([STEP] * 51)), 400, VE, "A phase has 1 to 50 steps.", id="too-many"
    ),
    pytest.param(
        body(process=process(name="p" * 257)),
        400,
        VE,
        "A phase's name is text of 1 to 256 characters.",
        id="phase-name",
    ),
    pytest.param(
        body(process=process(refName="")),
        400,
        VE,
        "A phase's reference name is text of 1 to 128 characters.",
        id="phase-ref",
    ),
    pytest.param(
        body(process=process(["not an object"])), 400, VE, "Each step is an object.", id="step"
    ),
    pytest.param(
        body(process=process([step(task={"id": "0000-other"})])),
        400,
        NOT_RUN,
        "The task 0000-other is not run on this machine: only Bash and Command line steps run "
        "here.",
        id="other-task",
    ),
    pytest.param(
        body(process=process([step(task={"id": ["a", "list"]})])),
        400,
        NOT_RUN,
        "The task of this step is not run on this machine: only Bash and Command line steps run "
        "here.",
        id="task-id-not-text",
    ),
    pytest.param(
        body(process=process([step(task=None)])),
        400,
        NOT_RUN,
        "The task of this step is not run on this machine: only Bash and Command line steps run "
        "here.",
        id="task-missing",
    ),
    pytest.param(
        body(process=process([step(failOnStderr=True)])),
        400,
        NOT_RUN,
        "Failing on standard error is not read on this machine.",
        id="fail-on-stderr",
    ),
    pytest.param(
        body(process=process([step(condition="never()")])),
        400,
        NOT_RUN,
        "Only the conditions succeeded(), always() and failed() are read on this machine.",
        id="condition",
    ),
    pytest.param(
        body(process=process([step(timeoutInMinutes=61)])),
        400,
        VE,
        "A step's timeout is from 0 to 60 minutes.",
        id="step-timeout",
    ),
    pytest.param(
        body(process=process([step(displayName="")])),
        400,
        VE,
        "A step's name is text of 1 to 256 characters.",
        id="step-name",
    ),
    pytest.param(
        body(process=process([step(inputs="echo")])),
        400,
        VE,
        "The inputs of a step are an object.",
        id="inputs",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "x", "arguments": "-e"})])),
        400,
        NOT_RUN,
        "The step input arguments is not read on this machine.",
        id="input-name",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "x", "targetType": "filePath"})])),
        400,
        NOT_RUN,
        "Script files in a repository are not read on this machine: give the script inline.",
        id="file-script",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "x" * (64 * 1024 + 1)})])),
        400,
        VE,
        "A step's script is text of 0 to 65536 characters.",
        id="script-size",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "a\x00b"})])),
        400,
        VE,
        "A step's script is text of 0 to 65536 characters.",
        id="script-nul",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "x", "workingDirectory": "rel"})])),
        400,
        NOT_RUN,
        "A step's working folder is an absolute folder in the build's container, with no parent "
        "folders.",
        id="folder-relative",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "x", "workingDirectory": "/a/../b"})])),
        400,
        NOT_RUN,
        "A step's working folder is an absolute folder in the build's container, with no parent "
        "folders.",
        id="folder-parent",
    ),
    pytest.param(
        body(process=process([step(inputs={"script": "x", "workingDirectory": "/" + "a" * 255})])),
        400,
        VE,
        "A step's working folder is text of 0 to 255 characters.",
        id="folder-size",
    ),
    pytest.param(
        body(triggers=[{"triggerType": "continuousIntegration"}]),
        400,
        NOT_RUN,
        "Triggers are not run on this machine: a build is queued by hand.",
        id="triggers",
    ),
    pytest.param(
        body(variableGroups=[1]),
        400,
        NOT_RUN,
        "Variable groups are not read on this machine: put the values in the definition.",
        id="variable-groups",
    ),
    pytest.param(
        body(demands=["node"]),
        400,
        NOT_RUN,
        "Demands are not checked on this machine: it has one image for every build.",
        id="demands",
    ),
    pytest.param(
        body(retentionRules={"days": 3}),
        400,
        NOT_RUN,
        "Retention rules are not kept on this machine: builds are kept until they are deleted.",
        id="retention",
    ),
    pytest.param(
        body(options={"parallel": True}),
        400,
        NOT_RUN,
        "Build options are not run on this machine.",
        id="options",
    ),
    pytest.param(
        body(repository={"type": "GitHub"}),
        400,
        NOT_RUN,
        "Repositories are not read on this machine: a build runs its steps with no source.",
        id="repository",
    ),
    pytest.param(
        body(repository="none"),
        400,
        NOT_RUN,
        "Repositories are not read on this machine: a build runs its steps with no source.",
        id="repository-not-an-object",
    ),
    pytest.param(
        body(jobTimeoutInMinutes=1000),
        400,
        VE,
        "The job timeout is from 1 to 60 minutes.",
        id="job-timeout",
    ),
    pytest.param(
        body(jobTimeoutInMinutes="5"),
        400,
        VE,
        "The job timeout is from 1 to 60 minutes.",
        id="job-timeout-text",
    ),
    pytest.param(body(tags="one"), 400, VE, "Tags are a list of up to 32 names.", id="tags"),
    pytest.param(
        body(tags=[f"t{n}" for n in range(33)]),
        400,
        VE,
        "Tags are a list of up to 32 names.",
        id="tags-count",
    ),
    pytest.param(
        body(tags=["t" * 129]), 400, VE, "A tag is text of 1 to 128 characters.", id="tag-size"
    ),
    pytest.param(
        body(variables=["x"]),
        400,
        VE,
        "Variables are an object of up to 100 names.",
        id="variables",
    ),
    pytest.param(
        body(variables={f"v{n}": "x" for n in range(101)}),
        400,
        VE,
        "Variables are an object of up to 100 names.",
        id="variables-count",
    ),
    pytest.param(
        body(variables={"1bad": "x"}),
        400,
        VE,
        "A variable name is letters, digits, dots and underscores, not starting with a digit.",
        id="variable-name",
    ),
    pytest.param(
        body(variables={"v": 5}),
        400,
        VE,
        "A variable value is text of 0 to 4096 characters.",
        id="variable-number",
    ),
    pytest.param(
        body(variables={"v": "x" * 4097}),
        400,
        VE,
        "A variable value is text of 0 to 4096 characters.",
        id="variable-size",
    ),
    pytest.param(
        body(name=""),
        400,
        VE,
        "A definition's name is text of 1 to 256 characters.",
        id="name",
    ),
]


@pytest.mark.parametrize(("raw", "status", "code", "message"), REFUSED)
async def test_a_definition_part_this_machine_does_not_run_or_a_limit_it_breaks_is_refused(
    door: Door, raw: dict[str, Any], status: int, code: str, message: str
) -> None:
    response = await door.send("POST", DEFS, await door.key(""), body=raw)
    assert refused(response) == (status, code, message)


async def test_a_definition_is_kept_in_its_normal_form_with_the_defaults_filled(door: Door) -> None:
    response = await door.send(
        "POST",
        DEFS,
        await door.key(""),
        body=body(
            process=process([{"task": {"id": BASH, "versionSpec": "3.*"}, "inputs": {}}]),
            tags=["ci"],
        ),
    )
    assert response.status_code == 200
    out = response.json()
    assert out["tags"] == ["ci"]
    assert out["jobTimeoutInMinutes"] == 60
    step_out = out["process"]["phases"][0]["steps"][0]
    assert step_out["task"] == {"id": BASH, "versionSpec": "3.*", "definitionType": "task"}
    assert step_out["displayName"] == "bash"
    assert step_out["inputs"] == {"script": "", "workingDirectory": ""}
    assert step_out["enabled"] is True and step_out["continueOnError"] is False
    assert step_out["condition"] == "succeeded()" and step_out["timeoutInMinutes"] == 0


async def test_always_run_and_the_other_conditions_and_flags_are_kept(door: Door) -> None:
    steps = [
        step(alwaysRun=True, displayName="cleanup"),
        step(condition="failed()", enabled=False, continueOnError=True),
    ]
    response = await door.send("POST", DEFS, await door.key(""), body=body(process=process(steps)))
    first, second = response.json()["process"]["phases"][0]["steps"]
    assert first["condition"] == "always()" and first["displayName"] == "cleanup"
    assert second["condition"] == "failed()"
    assert second["enabled"] is False and second["continueOnError"] is True


async def test_a_working_folder_and_a_repository_with_no_type_are_accepted(door: Door) -> None:
    steps = [step(inputs={"script": "pwd", "workingDirectory": "/work"})]
    response = await door.send(
        "POST",
        DEFS,
        await door.key(""),
        body=body(process=process(steps), repository={"type": "None"}, jobTimeoutInMinutes=0),
    )
    assert response.status_code == 200
    out = response.json()
    assert out["process"]["phases"][0]["steps"][0]["inputs"]["workingDirectory"] == "/work"
    assert out["jobTimeoutInMinutes"] == 60


async def test_a_variable_with_no_value_is_empty_and_a_secret_is_flagged(door: Door) -> None:
    response = await door.send(
        "POST",
        DEFS,
        await door.key(""),
        body=body(variables={"empty": {}, "token": {"value": "s", "isSecret": True}}),
    )
    assert response.status_code == 200
    variables = response.json()["variables"]
    assert variables["empty"] == {"value": "", "isSecret": False}
    assert variables["token"] == {"value": None, "isSecret": True}
