"""Names, paths and visibility of the Cloud Run calls.

Every name a client sends is matched with a pattern before it is used. Nothing from a client goes
into SQL, a shell line or a file path: the names are checked here first, and the Docker names we
make
are built from a hash of the full name, so two projects cannot collide.
"""

import hashlib
import re
import uuid
from dataclasses import dataclass
from urllib.parse import unquote

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute.settings_google_containers import GoogleContainersSettings
from app.cloud.containers import ContainerSettings
from app.cloud.topics import google_values as v

# Service, revision, worker pool and job IDs: lower-case letters, digits and dashes, as Cloud Run
# takes them.
SERVICE_ID = re.compile(r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
JOB_ID = re.compile(r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
REVISION_ID = re.compile(r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
OPERATION_ID = re.compile(r"run-[a-f0-9]{32}")
# The collection each kind of resource lives in, and the kind for each collection.
COLLECTION = {"service": "services", "worker_pool": "workerPools", "job": "jobs"}
KIND = {name: kind for kind, name in COLLECTION.items()}
ID_PATTERN: dict[str, re.Pattern[str]] = {
    "service": SERVICE_ID,
    "worker_pool": SERVICE_ID,
    "job": JOB_ID,
}
# The Docker names take at most 40 characters, with our prefix added by the driver.
NAME_BASE = 20
TYPE_URL = "type.googleapis.com/google.cloud.run.v2."
PERMISSION = (
    "This key may not use that name: make a key whose prefix matches the name, with --cloudrun "
    "PREFIX."
)
HIDDEN = "That was not found on this machine."


@dataclass(frozen=True)
class Scope:
    """What one call may touch: its caller, the settings, and the project and location it names."""

    call: Call
    caller: Caller
    settings: GoogleContainersSettings
    containers: ContainerSettings
    project: str
    location: str


def split_path(raw: str) -> tuple[list[str], str]:
    """The decoded segments of a path after /v2/, and the verb after the last one (`name:verb`).

    The path is cut before it is decoded, so an encoded slash stays inside one name and fails the
    name's pattern.
    """
    body = raw[len("/v2/") :]
    head, _, last = body.rpartition("/")
    name, _, verb = last.partition(":")
    segments = (head + "/" + name).split("/")
    return [unquote(part) for part in segments], verb


def check_project_location(project: str, location: str) -> None:
    """A project and a location are checked as names; the location is a label of the resource."""
    if v.PROJECT.fullmatch(project) is None:
        raise v.bad("The project is not a valid name.")
    if v.LOCATION.fullmatch(location) is None:
        raise v.bad("The location is not a valid name.")


def check_id(kind: str, value: str, what: str) -> str:
    """A service, worker pool or job ID. A revision has its own pattern, checked where it is
    read."""
    if ID_PATTERN[kind].fullmatch(value) is None:
        raise v.bad(
            f"{what} must be 1 to 63 lower-case letters, digits or dashes, starting with a letter."
        )
    return value


def full_name(project: str, location: str, kind: str, rid: str) -> str:
    return f"projects/{project}/locations/{location}/{COLLECTION[kind]}/{rid}"


def revision_name(project: str, location: str, kind: str, rid: str, revision_id: str) -> str:
    return f"{full_name(project, location, kind, rid)}/revisions/{revision_id}"


def new_operation_id() -> str:
    return f"run-{uuid.uuid4().hex}"


def container_name(project: str, location: str, kind: str, rid: str, number: int) -> str:
    """The short name of a revision's container, without the driver's prefix. At most 36
    characters."""
    digest = hashlib.sha256(f"{project}/{location}/{kind}/{rid}".encode()).hexdigest()[:8]
    base = rid[:NAME_BASE].rstrip("-")
    return f"{base}-{digest}-{number}"


def volume_name(container: str, index: int) -> str:
    """A short name for an empty folder of a revision. It stays within the driver's 40
    characters."""
    return f"{container}-v{index}"


def visible(prefix: str | None, name: str) -> bool:
    """Whether a key with this prefix may use the name. A key with no prefix may use nothing."""
    return prefix is not None and name.startswith(prefix)


def check_visible(prefix: str | None, name: str, *, writing: bool) -> None:
    """A name outside the key's prefix is hidden when reading, and refused by name when writing."""
    if visible(prefix, name):
        return
    if writing:
        raise Refused("PERMISSION_DENIED", PERMISSION, 403)
    raise v.missing(HIDDEN)
