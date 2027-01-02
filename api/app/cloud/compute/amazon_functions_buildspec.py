"""The buildspec of a build, read as JSON and turned into the phases the runner runs.

A buildspec is normally YAML. This machine reads JSON only, because no YAML reader is a dependency
of the
app, so a YAML buildspec is refused with that sentence. Each section this machine does not run is
refused.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.cloud.call import Refused

PHASES = ("install", "pre_build", "build", "post_build")
TOP_KEYS = frozenset({"version", "env", "phases"})
PHASE_KEYS = frozenset({"commands", "on-failure"})
MAX_BYTES = 64 * 1024
MAX_COMMANDS = 200
MAX_COMMAND_BYTES = 4096
MAX_VARIABLES = 64


@dataclass(frozen=True)
class Plan:
    """What runs: the plain variables, and each phase that has commands, in order."""

    variables: dict[str, str] = field(default_factory=dict)
    phases: tuple[tuple[str, tuple[str, ...]], ...] = ()


def invalid_input(message: str) -> Refused:
    """The cloud's error for a build input it cannot use. Its HTTP status is not in the model, so
    400 is used."""
    return Refused("InvalidInputException", message, 400)


def _unsupported(what: str) -> Refused:
    return invalid_input(
        f"The buildspec's {what} is not served on this machine, so the build is refused."
    )


def _commands(value: Any, phase: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise invalid_input(
            f"The {phase} phase needs a list of commands, with at least one command."
        )
    if len(value) > MAX_COMMANDS:
        raise invalid_input(f"A phase takes {MAX_COMMANDS} commands at most.")
    for command in value:
        if (
            not isinstance(command, str)
            or not command.strip()
            or len(command.encode("utf-8")) > MAX_COMMAND_BYTES
            or "\x00" in command
        ):
            raise invalid_input(
                "Each command is text of 4 KB at most, with no NUL character and not empty."
            )
    return tuple(value)


def _phase(name: str, body: Any) -> tuple[str, tuple[str, ...]]:
    if not isinstance(body, dict):
        raise invalid_input(f"The {name} phase is a section with commands in it.")
    for key in body:
        if key not in PHASE_KEYS:
            raise _unsupported(f"{name} phase's {key}")
    if body.get("on-failure", "ABORT") != "ABORT":
        raise _unsupported(f"{name} phase's on-failure setting other than ABORT")
    return name, _commands(body.get("commands"), name)


def _variables(env: Any) -> dict[str, str]:
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise invalid_input("The buildspec's env is a section with variables in it.")
    for key in env:
        if key != "variables":
            raise _unsupported(f"env {key}")
    variables = env.get("variables") or {}
    if not isinstance(variables, dict) or len(variables) > MAX_VARIABLES:
        raise invalid_input(
            f"The buildspec's variables are a map of at most {MAX_VARIABLES} entries."
        )
    out: dict[str, str] = {}
    for name, value in variables.items():
        if not isinstance(name, str) or not name or not isinstance(value, str) or "\x00" in value:
            raise invalid_input(
                "A buildspec variable is a name with a text value, with no NUL character."
            )
        out[name] = value
    return out


def parse(text: str) -> Plan:
    """The plan of a JSON buildspec. Anything it asks for that this machine does not do is refused
    first."""
    if not isinstance(text, str) or not text.strip():
        raise invalid_input("The buildspec is empty.")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise invalid_input(f"The buildspec is {MAX_BYTES // 1024} KB at most.")
    try:
        data: object = json.loads(text)
    except ValueError:
        raise invalid_input(
            "The buildspec must be JSON on this machine: YAML is not read here."
        ) from None
    if not isinstance(data, dict):
        raise invalid_input("The buildspec is a JSON object with version, env and phases in it.")
    for key in data:
        if key not in TOP_KEYS:
            raise _unsupported(f"{key} section")
    version = data.get("version")
    if version not in ("0.1", "0.2"):
        raise invalid_input('The buildspec version is "0.1" or "0.2".')
    phases_raw = data.get("phases")
    if not isinstance(phases_raw, dict) or not phases_raw:
        raise invalid_input("The buildspec needs a phases section with at least one phase in it.")
    for name in phases_raw:
        if name not in PHASES:
            raise invalid_input(
                f"The buildspec phase {name} is not one of install, pre_build, build or post_build."
            )
    phases = tuple(_phase(name, phases_raw[name]) for name in PHASES if name in phases_raw)
    return Plan(variables=_variables(data.get("env")), phases=phases)
