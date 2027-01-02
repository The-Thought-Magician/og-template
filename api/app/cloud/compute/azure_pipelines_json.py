"""The shapes of Azure Pipelines' definitions, builds, timelines and logs, and the checks of a
definition.

A definition is checked when it is kept. What this machine does not run is refused with a plain
sentence,
so a build never runs with a part of its definition quietly left out. Each step is one of two kinds:
Bash or Command line, whose script runs in the build's container with `sh`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.compute.settings_azure_pipelines import AzurePipelinesSettings
from app.cloud.compute.tables_azure_pipelines import AzurePipelineBuild, AzurePipelineDefinition

# The designer task IDs of Bash and Command line. Not confirmed here: see
# docs/cloud/compute-azure-pipelines.md.
BASH_TASK = "6c731c3c-3c68-459a-a5c9-bde6e6595b5b"
CMDLINE_TASK = "d9bafed4-0b18-4f58-968d-86655b4d2ce9"
KINDS = {BASH_TASK: "bash", CMDLINE_TASK: "cmdline"}
CONDITIONS = ("succeeded()", "always()", "failed()")
STEP_INPUTS = frozenset({"script", "workingDirectory", "targetType"})
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")
MAX_SCRIPT = 64 * 1024
MAX_VALUE = 4096
MAX_NAME = 256
MAX_DIR = 255
# The process type of the designer form. A YAML definition has another type and is refused.
DESIGNER = 1
AGENT = 1
NO_REPO = ("", "None")


def bad(message: str) -> Refused:
    return Refused("ValidationException", message, 400)


def later(message: str) -> Refused:
    """A feature this machine does not run: the cloud's refusal, with a plain sentence."""
    return Refused("NotSupportedException", message, 400)


def missing(what: str) -> Refused:
    return Refused("NotFoundException", f"{what} was not found.", 404)


def text_of(value: Any, what: str, high: int, *, low: int = 1) -> str:
    if not isinstance(value, str) or not low <= len(value) <= high or "\x00" in value:
        raise bad(f"{what} is text of {low} to {high} characters.")
    return value


def iso(when: datetime | None) -> str | None:
    if when is None:
        return None
    return when.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def base_of(app: Any) -> str:
    return auth.public_url(app).rstrip("/")


def project_json(organization: str, project: str, app: Any) -> dict[str, Any]:
    return {
        "id": project,
        "name": project,
        "url": f"{base_of(app)}/{organization}/_apis/projects/{project}",
    }


def _check_inputs(inputs: Any) -> dict[str, str]:
    if not isinstance(inputs, dict):
        raise bad("The inputs of a step are an object.")
    for key in inputs:
        if key not in STEP_INPUTS:
            raise later(f"The step input {key} is not read on this machine.")
    if inputs.get("targetType", "inline") != "inline":
        raise later(
            "Script files in a repository are not read on this machine: give the script inline."
        )
    script = text_of(inputs.get("script", ""), "A step's script", MAX_SCRIPT, low=0)
    folder = text_of(
        inputs.get("workingDirectory") or "", "A step's working folder", MAX_DIR, low=0
    )
    if folder and (not folder.startswith("/") or ".." in folder.split("/")):
        raise later(
            "A step's working folder is an absolute folder in the build's container, with no "
            "parent folders."
        )
    return {"script": script, "workingDirectory": folder}


def _check_step(raw: Any, settings: AzurePipelinesSettings) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise bad("Each step is an object.")
    task = raw.get("task")
    task_id = task.get("id") if isinstance(task, dict) else None
    # A task ID that is not text (a list, say) is refused like any other, not a fault.
    if not isinstance(task, dict) or not isinstance(task_id, str) or task_id not in KINDS:
        name = task_id if isinstance(task_id, str) and task_id else "of this step"
        raise later(
            f"The task {name} is not run on this machine: only Bash and Command line steps run "
            f"here."
        )
    kind = KINDS[task_id]
    if raw.get("failOnStderr"):
        raise later("Failing on standard error is not read on this machine.")
    condition = raw.get("condition") or "succeeded()"
    if raw.get("alwaysRun"):
        condition = "always()"
    if condition not in CONDITIONS:
        raise later(
            "Only the conditions succeeded(), always() and failed() are read on this machine."
        )
    minutes = raw.get("timeoutInMinutes") or 0
    if not isinstance(minutes, int) or not 0 <= minutes <= settings.azure_pipelines_max_minutes:
        raise bad(f"A step's timeout is from 0 to {settings.azure_pipelines_max_minutes} minutes.")
    return {
        "task": {
            "id": task["id"],
            "versionSpec": str(task.get("versionSpec", ""))[:32],
            "definitionType": "task",
        },
        "displayName": text_of(raw.get("displayName", kind), "A step's name", MAX_NAME),
        "enabled": bool(raw.get("enabled", True)),
        "continueOnError": bool(raw.get("continueOnError", False)),
        "condition": condition,
        "timeoutInMinutes": minutes,
        "inputs": _check_inputs(raw.get("inputs", {})),
    }


def check_process(process: Any, settings: AzurePipelinesSettings) -> dict[str, Any]:
    """The designer process, checked and normalised. One agent job, with the steps the machine
    runs."""
    if not isinstance(process, dict):
        raise bad("The process of a definition is an object.")
    if process.get("yamlFilename") or process.get("type") != DESIGNER:
        raise later(
            "YAML pipelines are not read on this machine: define the steps in the designer form "
            "(process type 1)."
        )
    phases = process.get("phases")
    if not isinstance(phases, list) or len(phases) != 1:
        raise later(
            "A build on this machine is one agent job: give the definition exactly one phase."
        )
    phase = phases[0] if isinstance(phases[0], dict) else {}
    target = phase.get("target") or {}
    if not isinstance(target, dict) or target.get("type", AGENT) != AGENT:
        raise later(
            "Server jobs and deployment groups are not run on this machine: use an agent job."
        )
    steps = phase.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= settings.azure_pipelines_max_steps:
        raise bad(f"A phase has 1 to {settings.azure_pipelines_max_steps} steps.")
    return {
        "type": DESIGNER,
        "phases": [
            {
                "name": text_of(phase.get("name", "Agent job"), "A phase's name", MAX_NAME),
                "refName": text_of(phase.get("refName", "Job"), "A phase's reference name", 128),
                "target": {"type": AGENT},
                "steps": [_check_step(step, settings) for step in steps],
            }
        ],
    }


def check_variables(raw: Any) -> dict[str, dict[str, Any]]:
    """Variables as Azure keeps them: name to value. A secret is kept like any value, and is never
    shown in a list."""
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict) or len(raw) > 100:
        raise bad("Variables are an object of up to 100 names.")
    out: dict[str, dict[str, Any]] = {}
    for name, item in raw.items():
        if not isinstance(name, str) or not VARIABLE_NAME.fullmatch(name):
            raise bad(
                "A variable name is letters, digits, dots and underscores, not starting with a "
                "digit."
            )
        value = item.get("value", "") if isinstance(item, dict) else item
        out[name] = {
            "value": text_of(value, "A variable value", MAX_VALUE, low=0),
            "isSecret": bool(isinstance(item, dict) and item.get("isSecret")),
        }
    return out


def check_definition(raw: Any, settings: AzurePipelinesSettings) -> dict[str, Any]:
    """A definition as it is kept. Parts this machine does not run are refused, and empty ones are
    accepted."""
    if not isinstance(raw, dict):
        raise bad("The definition is a JSON object.")
    for key, why in (
        ("triggers", "Triggers are not run on this machine: a build is queued by hand."),
        (
            "variableGroups",
            "Variable groups are not read on this machine: put the values in the definition.",
        ),
        ("demands", "Demands are not checked on this machine: it has one image for every build."),
        (
            "retentionRules",
            "Retention rules are not kept on this machine: builds are kept until they are deleted.",
        ),
        ("options", "Build options are not run on this machine."),
    ):
        if raw.get(key):
            raise later(why)
    repository = raw.get("repository") or {}
    if not isinstance(repository, dict) or repository.get("type", "None") not in NO_REPO:
        raise later(
            "Repositories are not read on this machine: a build runs its steps with no source."
        )
    minutes = raw.get("jobTimeoutInMinutes") or settings.azure_pipelines_max_minutes
    if not isinstance(minutes, int) or not 1 <= minutes <= settings.azure_pipelines_max_minutes:
        raise bad(f"The job timeout is from 1 to {settings.azure_pipelines_max_minutes} minutes.")
    tags = raw.get("tags") or []
    if not isinstance(tags, list) or len(tags) > 32:
        raise bad("Tags are a list of up to 32 names.")
    return {
        "name": text_of(raw.get("name"), "A definition's name", MAX_NAME),
        "process": check_process(raw.get("process"), settings),
        "variables": check_variables(raw.get("variables")),
        "jobTimeoutInMinutes": minutes,
        "tags": [text_of(tag, "A tag", 128) for tag in tags],
    }


def definition_json(row: AzurePipelineDefinition, app: Any) -> dict[str, Any]:
    body = dict(row.body)
    # A secret's value is kept, but it is never sent back.
    variables = {
        k: ({**v, "value": None} if v.get("isSecret") else v)
        for k, v in dict(body.get("variables", {})).items()
    }
    return {
        **body,
        "variables": variables,
        "id": row.id,
        "name": row.name,
        "revision": row.revision,
        "type": "build",
        "path": "\\",
        "queueStatus": "enabled",
        "createdDate": iso(row.created_at),
        "project": project_json(row.organization, row.project, app),
        "url": f"{base_of(app)}/{row.organization}/{row.project}/_apis/build/definitions/{row.id}",
    }


def definition_reference(row: AzurePipelineDefinition, app: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "path": "\\",
        "revision": row.revision,
        "type": "build",
        "queueStatus": "enabled",
        "createdDate": iso(row.created_at),
        "project": project_json(row.organization, row.project, app),
        "url": f"{base_of(app)}/{row.organization}/{row.project}/_apis/build/definitions/{row.id}",
    }


def build_json(
    row: AzurePipelineBuild, definition: AzurePipelineDefinition, app: Any
) -> dict[str, Any]:
    root = f"{base_of(app)}/{row.organization}/{row.project}/_apis/build/builds/{row.id}"
    out: dict[str, Any] = {
        "id": row.id,
        "buildNumber": row.number,
        "status": row.status,
        "queueTime": iso(row.queued_at),
        "definition": {"id": definition.id, "name": definition.name, "type": "build"},
        "project": project_json(row.organization, row.project, app),
        "reason": str(row.body.get("reason", "manual")),
        "priority": "normal",
        "sourceBranch": str(row.body.get("sourceBranch", "")),
        "sourceVersion": str(row.body.get("sourceVersion", "")),
        "queue": {"id": 0, "name": "Our build machine"},
        "requestedBy": {"id": row.key_id, "displayName": row.key_id},
        "logs": {"id": 0, "type": "Container", "url": f"{root}/logs"},
        "parameters": "{}",
        "tags": [],
        "plans": [],
        "keepForever": False,
        "deleted": False,
        "url": root,
        "uri": f"vstfs:///Build/Build/{row.id}",
    }
    if row.started_at is not None:
        out["startTime"] = iso(row.started_at)
    if row.finished_at is not None:
        out["finishTime"] = iso(row.finished_at)
    if row.result is not None:
        out["result"] = row.result
    return out


def timeline_json(row: AzurePipelineBuild, app: Any) -> dict[str, Any]:
    return {
        "id": f"timeline-{row.id}",
        "changeId": len(row.timeline) + 1,
        "lastChangedOn": iso(row.finished_at or row.started_at or row.queued_at),
        "records": list(row.timeline),
        "url": (
            f"{base_of(app)}/{row.organization}/{row.project}/_apis/build/builds/{row.id}/timeline"
        ),
    }


def log_json(row: Any, build: AzurePipelineBuild, app: Any) -> dict[str, Any]:
    return {
        "id": row.log_id,
        "type": "Container",
        "url": (
            f"{base_of(app)}/{build.organization}/{build.project}/_apis/build/builds/{build.id}"
            f"/logs/{row.log_id}"
        ),
        "createdOn": iso(row.created_at),
        "lastChangedOn": iso(row.created_at),
        "lineCount": row.line_count,
    }


@dataclass
class Ask:
    """One Azure Pipelines call, as its handler gets it: the transaction, the organization and
    project, and the caller."""

    session: AsyncSession
    # The server's settings, for the public address, and this part's settings.
    app: Any
    settings: AzurePipelinesSettings
    organization: str
    project: str
    key_id: str
    # The key's function prefix: a key uses only the definitions whose names begin with it.
    prefix: str | None
    now: datetime
    body: Any
    query: dict[str, str]
