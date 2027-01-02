"""What Oracle's container instance calls share: the address, the two switches, the driver, the
names
a key may use, and the ids and resource lines of a work request.

A call is refused with Oracle's error and one plain sentence when this machine is not set up for it.
The service switch (ORACLE_CONTAINERS_ENABLED) refuses every call; the driver switch
(CLOUD_RUN_CONTAINERS) refuses only the calls that start, stop or remove a box.
"""

from __future__ import annotations

from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import current_driver
from app.cloud.compute.settings_oracle_containers import OracleContainersSettings
from app.cloud.containers import ContainerDriver
from app.cloud.topics.oracle_shape import new_id

PREFIX = "/20210415"
OFF = (
    "Oracle's container instances are off on this machine: set ORACLE_CONTAINERS_ENABLED=true to "
    "use them."
)
NO_BOX = "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to start one."
# Refused for a lifecycle state that does not allow the call. The cloud's own name is not confirmed.
WRONG_STATE = "IncorrectState"

_SETTINGS: OracleContainersSettings | None = None


def settings() -> OracleContainersSettings:
    """The service's settings, read once. A test sets its own with `use_settings`."""
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = OracleContainersSettings()
    return _SETTINGS


def use_settings(value: OracleContainersSettings | None) -> None:
    global _SETTINGS
    _SETTINGS = value


def driver() -> ContainerDriver:
    """The process's one driver, so its totals are kept under one lock."""
    return current_driver()


def check_enabled() -> None:
    if not settings().oracle_containers_enabled:
        raise Refused("InvalidParameter", OFF, 400)


def check_box() -> ContainerDriver:
    """For a call that starts, stops or removes a box: the service and the driver must both be
    on."""
    check_enabled()
    box = driver()
    if not box.settings.cloud_run_containers:
        raise Refused("InvalidParameter", NO_BOX, 400)
    return box


def may(who: Caller, name: str | None) -> bool:
    """A key may use the instances whose display name starts with its prefix. No prefix, no
    instances."""
    prefix = who.container_prefix
    return prefix is not None and (name or "").startswith(prefix)


def entity_uri(kind: str, ident: str) -> str:
    return f"{PREFIX}/{kind}/{ident}"


def resource(kind: str, action: str, ident: str) -> dict[str, str]:
    """One line of a work request's resources, as the cloud lists them."""
    return {
        "entityType": kind,
        "actionType": action,
        "identifier": ident,
        "entityUri": entity_uri(f"{kind}s", ident),
    }


def instance_id() -> str:
    return new_id("containerinstance")


def container_id() -> str:
    return new_id("container")


def work_id() -> str:
    return new_id("containerworkrequest")
