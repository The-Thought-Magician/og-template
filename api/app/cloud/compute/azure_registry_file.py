"""Checks of Azure Container Registry tasks and runs: the step kinds, the task file, the platform,
the CPUs, the timeout,
the values and the sources. Each check raises one refusal with a plain sentence, and none of them
echoes a client's text.

A run's step is a shell line run in this machine's box (see azure_registry_runs.py). Docker builds,
task files read from
a source address, source triggers, managed identities and registry logins need things this machine
does not run, so
they are refused by name.
"""

import base64
import binascii
import re
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.azure_containers_arm import only_keys, plain_int

MAX_FILE_BYTES = 65536
MAX_STEPS = 50
MAX_COMMAND = 2048
MAX_VALUES = 50
MAX_VALUE = 4096
DEFAULT_PLATFORM = {"os": "Linux", "architecture": "amd64"}
DOCKER = (
    "A Docker image build needs a source address and a Docker builder, which this machine does "
    "not run."
)
FILE_TASK = (
    "A task file read from a source address is not fetched on this machine: send the steps "
    "in the task itself."
)
SOURCE = "It needs a source address or an upload, which this machine does not fetch or take."
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")
VERSION = re.compile(r"v[0-9][A-Za-z0-9._-]{0,31}")
STEP_LINE = re.compile(r"\s*-\s*cmd:\s*(.*)")
TRIGGERS = ("sourceTriggers", "baseImageTrigger", "timerTriggers")


def _unknown(number: int) -> Refused:
    """Names the line only by its number: the line itself is a client's text, and is never
    echoed."""
    return Refused(
        "InvalidRequestContent",
        f"Line {number} of the task file is not a form this machine runs: only version, steps and "
        f"cmd lines are read.",
        400,
    )


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _command(raw: str, number: int) -> str:
    text = _unquote(raw.strip())
    if not text or "\x00" in text or len(text) > MAX_COMMAND:
        raise Refused(
            "InvalidRequestContent",
            f"The command of step {number} is empty, too long, or holds a character that is not "
            f"allowed.",
            400,
        )
    return text


def parse_steps(text: str) -> list[str]:
    """The commands of a task file in the form this machine runs: an optional version line, then
    `steps:` and one
    `- cmd: <text>` line for each step. A comment or a blank line is skipped, and any other line is
    refused."""
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise Refused("InvalidRequestContent", "The task file is too large for this machine.", 400)
    steps: list[str] = []
    in_steps = False
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("version:") and not in_steps:
            if not VERSION.fullmatch(_unquote(line[len("version:") :].strip())):
                raise _unknown(number)
            continue
        if line == "steps:" and not in_steps:
            in_steps = True
            continue
        found = STEP_LINE.fullmatch(line) if in_steps else None
        if found is None:
            raise _unknown(number)
        steps.append(_command(found.group(1), number))
    if not steps:
        raise Refused(
            "InvalidRequestContent", "The task file has no step this machine can run.", 400
        )
    if len(steps) > MAX_STEPS:
        raise Refused(
            "InvalidRequestContent",
            f"The task file has more than {MAX_STEPS} steps, the most allowed.",
            400,
        )
    return steps


def encoded_steps(content: str) -> list[str]:
    """The steps of a task file sent base64-encoded, as an encoded task carries it."""
    try:
        text = base64.b64decode(content, validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        raise Refused(
            "InvalidRequestContent", "The encoded task is not base64 text of UTF-8.", 400
        ) from None
    return parse_steps(text)


def check_platform(value: Any) -> dict[str, str]:
    """Linux on amd64 only, the one box this machine makes. A missing platform is that box."""
    if value is None:
        return dict(DEFAULT_PLATFORM)
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "The platform must be an object.", 400)
    only_keys(value, frozenset({"os", "architecture", "variant"}), "The platform")
    if value.get("os", "Linux") != "Linux":
        raise Refused("InvalidRequestContent", "Only Linux runs are built on this machine.", 400)
    if value.get("architecture", "amd64") != "amd64":
        raise Refused("InvalidRequestContent", "Only amd64 runs are built on this machine.", 400)
    if value.get("variant") not in (None, ""):
        raise Refused(
            "InvalidRequestContent", "A platform variant is not built on this machine.", 400
        )
    return dict(DEFAULT_PLATFORM)


def check_cpus(value: Any) -> dict[str, int]:
    """The box has one CPU, so a run asks for one at most. A missing setting is one."""
    if value is None:
        return {"cpu": 1}
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "The agent configuration must be an object.", 400)
    only_keys(value, frozenset({"cpu"}), "The agent configuration")
    cpu = value.get("cpu", 1)
    if isinstance(cpu, bool) or cpu != 1:
        raise Refused(
            "InvalidRequestContent", "This machine runs a run on one CPU: cpu must be 1.", 400
        )
    return {"cpu": 1}


def check_timeout(value: Any, limit_minutes: int) -> int:
    """Seconds. The default is one hour, as the cloud's default is, and no run may be longer than
    the setting allows."""
    if value is None:
        return min(3600, limit_minutes * 60)
    return plain_int(value, "timeout", 1, limit_minutes * 60)


def check_values(values: Any) -> dict[str, str]:
    """Values of a run, as variables of its steps. A secret value is a variable too, and no log
    prints it."""
    if values is None:
        return {}
    if not isinstance(values, list) or len(values) > MAX_VALUES:
        raise Refused(
            "InvalidRequestContent",
            f"The values must be a list of at most {MAX_VALUES} items.",
            400,
        )
    out: dict[str, str] = {}
    for item in values:
        if not isinstance(item, dict):
            raise Refused("InvalidRequestContent", "Each value must be an object.", 400)
        only_keys(item, frozenset({"name", "value", "isSecret"}), "A value")
        name = item.get("name")
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
            raise Refused(
                "InvalidRequestContent",
                "A value name is a plain name of letters, digits, dots and underscores.",
                400,
            )
        text = item.get("value", "")
        if not isinstance(text, str) or len(text) > MAX_VALUE or "\x00" in text:
            raise Refused(
                "InvalidRequestContent",
                f"A value must be text of at most {MAX_VALUE} characters.",
                400,
            )
        out[name] = text
    return out


def check_sources(body: dict[str, Any]) -> None:
    """The source address, the archive, and the registry logins, which this machine does not take or
    make."""
    if body.get("sourceLocation"):
        raise Refused("InvalidRequestContent", SOURCE, 400)
    if body.get("isArchiveEnabled") is True:
        raise Refused(
            "InvalidRequestContent",
            "Archiving the source of a run is not built on this machine.",
            400,
        )
    if body.get("credentials"):
        raise Refused(
            "InvalidRequestContent", "Registry logins for a run are not built on this machine.", 400
        )


def check_triggers(value: Any) -> None:
    """Triggers start a run by a webhook, a base image change or a timer. None of them runs here, so
    none is kept."""
    if value is None:
        return
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "The trigger must be an object.", 400)
    if any(value.get(name) for name in TRIGGERS):
        raise Refused(
            "InvalidRequestContent",
            "Triggers need a webhook, a base image watch or a scheduler, which this machine does "
            "not run.",
            400,
        )


def check_identity(value: Any) -> None:
    if value is None or value == {}:
        return
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "The identity must be an object.", 400)
    if value.get("type") not in (None, "None"):
        raise Refused(
            "InvalidRequestContent",
            "Managed identities need Microsoft Entra, which this machine does not run.",
            400,
        )


def check_step(step: Any) -> str:
    """A task's step. Only an encoded task runs here; its content is checked now and returned as
    sent."""
    if not isinstance(step, dict):
        raise Refused("InvalidRequestContent", "The step must be an object.", 400)
    kind = step.get("type")
    if kind == "Docker":
        raise Refused("InvalidRequestContent", DOCKER, 400)
    if kind == "FileTask":
        raise Refused("InvalidRequestContent", FILE_TASK, 400)
    if kind != "EncodedTask":
        raise Refused(
            "InvalidRequestContent", "The step type must be EncodedTask on this machine.", 400
        )
    only_keys(
        step,
        frozenset(
            {
                "type",
                "encodedTaskContent",
                "encodedValuesContent",
                "values",
                "contextPath",
                "contextAccessToken",
                "baseImageDependencies",
            }
        ),
        "The step",
    )
    if step.get("contextPath") or step.get("contextAccessToken"):
        raise Refused("InvalidRequestContent", SOURCE, 400)
    if step.get("baseImageDependencies"):
        raise Refused(
            "InvalidRequestContent", "Base image dependencies are not built on this machine.", 400
        )
    if step.get("encodedValuesContent") or step.get("values"):
        raise Refused(
            "InvalidRequestContent",
            "Values of a task file are sent with the run, not the task.",
            400,
        )
    content = step.get("encodedTaskContent")
    if not isinstance(content, str):
        raise Refused("InvalidRequestContent", "The encoded task content is text.", 400)
    encoded_steps(content)
    return content
