"""Checks and small helpers of the Cloud Functions and Cloud Build calls.

Every name a client sends is checked before it is used. Nothing from a client goes into SQL,
a shell line or a file path: the names are matched with these patterns first.
"""

import re
from typing import Any
from urllib.parse import unquote

from app.cloud.call import Call
from app.cloud.topics import google_values as v

# Function IDs are 4 to 63 lower-case letters, digits and dashes, from the client's own docstring.
# The rule to start with a letter is not in that docstring, and it is kept here (not confirmed).
FUNCTION_ID = re.compile(r"[a-z][a-z0-9-]{2,61}[a-z0-9]")
# Build and operation IDs are the UUIDs we make, and upload tokens are hex.
UUID_TEXT = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
TOKEN = re.compile(r"[a-f0-9]{32}")
ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
ENV_MAX = 64
ENV_VALUE_MAX = 4096
# A memory or CPU setting, as Google writes it: 256M, 1G, 512Mi, 1Gi; 1, 0.5, 2.
MEMORY = re.compile(r"([0-9]{1,5})(Mi?|Gi?)")
CPU = re.compile(r"[0-9]{1,2}(\.[0-9]{1,3})?")
# A build step's name is a container image, written as the containers area writes one.
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}")
CPU_MAX = 2.0


def parts_of(raw: str) -> tuple[list[str], str]:
    """The decoded segments of an address, and the verb after the last one (`name:verb`).

    Segments are cut before they are decoded, so an encoded slash stays inside one name and
    fails the name's pattern.
    """
    head, _, last = raw.rpartition("/")
    name, _, verb = last.partition(":")
    segments = (head + "/" + name).split("/")[1:]
    return [unquote(part) for part in segments], verb


def check_location(call: Call, project: str, location: str) -> None:
    """This server has one location, the one in its settings. Any other is not found."""
    if location != call.settings.cloud_region:
        raise v.missing(f"Location not found: projects/{project}/locations/{location}.")


def function_id_of(value: str, what: str = "The function name") -> str:
    if not FUNCTION_ID.fullmatch(value):
        raise v.bad(
            f"{what} is 4 to 63 lower-case letters, digits or dashes, starting with a letter."
        )
    return value


def uuid_of(value: str, what: str) -> str:
    if not UUID_TEXT.fullmatch(value):
        raise v.missing(f"{what} is not found: it is not a name this server made.")
    return value


def token_of(value: str) -> str:
    if not TOKEN.fullmatch(value):
        raise v.missing("The upload is not found or has expired.")
    return value


def function_name(project: str, location: str, function_id: str) -> str:
    return f"projects/{project}/locations/{location}/functions/{function_id}"


def operation_name(project: str, location: str, op_id: str) -> str:
    return f"projects/{project}/locations/{location}/operations/{op_id}"


def build_name(project: str, location: str, build_id: str) -> str:
    return f"projects/{project}/locations/{location}/builds/{build_id}"


def memory_mb_of(value: Any, default: int) -> int:
    """A memory setting in MB. `M` and `Mi` are MB, `G` and `Gi` are 1024 MB; missing is default."""
    if value in (None, ""):
        return default
    match = MEMORY.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise v.bad("availableMemory is a number of M, Mi, G or Gi, such as 256M or 1Gi.")
    return int(match.group(1)) * (1024 if match.group(2).startswith("G") else 1)


def cpu_of(value: Any, default: float) -> float:
    """A CPU setting: a count such as 1 or 0.5, as text, up to CPU_MAX. Missing is default."""
    if value in (None, ""):
        return default
    if not isinstance(value, str) or not CPU.fullmatch(value):
        raise v.bad("availableCpu is a number of CPUs, such as 1 or 0.5.")
    cpus = float(value)
    if not 0.05 <= cpus <= CPU_MAX:
        raise v.bad(f"availableCpu must be from 0.05 to {CPU_MAX:g}.")
    return cpus


def env_of(value: Any, what: str) -> dict[str, str]:
    """Environment variables: a map of plain names to text, at most 64 of them."""
    if value in (None, {}):
        return {}
    if not isinstance(value, dict) or len(value) > ENV_MAX:
        raise v.bad(f"{what} is a map of at most {ENV_MAX} variables.")
    out: dict[str, str] = {}
    for key, item in value.items():
        if not ENV_KEY.fullmatch(key):
            raise v.bad(f"A variable name in {what} is letters, digits and underscores.")
        out[key] = v.text_of(item, f"A value in {what}", ENV_VALUE_MAX)
    return out


def may_see(prefix: str | None, name: str, owner: str = "") -> bool:
    """A key with a name prefix sees and uses only the names that start with it. A plain build has
    no name, so the key that made it, by its prefix, is the one that sees it."""
    if prefix is None:
        return False
    if name:
        return name.startswith(prefix)
    return owner == prefix


def check_visible(prefix: str | None, name: str, owner: str = "") -> None:
    if not may_see(prefix, name, owner):
        raise v.missing("That name is not found for this key.")
