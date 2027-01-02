"""The one door of the SQL parts to the shared container driver (app/cloud/containers).

Every SQL part calls the driver through this file, so a change of the driver's names touches
only here. The driver's own refusals become the cloud's refusal, with its plain sentence. The
driver never binds a port other than on 127.0.0.1, and it refuses root, so every container here
runs as the image's own user (DB_USER). Nothing here mounts a host folder or the Docker socket.
"""

from collections.abc import Mapping
from functools import cache
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.containers import (
    ContainerDriver,
    ContainerError,
    ContainerRefused,
    ContainerSettings,
    ContainerSpec,
    ExecResult,
    JobResult,
    Started,
)

# The user of the official Postgres and Valkey images. The driver refuses root, and a named
# volume takes its owner from the image's folder, so this user can write the data folder.
DB_USER = "999:999"
# The driver's smallest disk for a container, in MB. A container with no volume still takes it.
MIN_DISK_MB = 64
PIDS = 256
# Most of the driver's refusals are about the request; a failure in the daemon is not.
BAD_REQUEST = 400
# Sets a role's password in a Postgres container. The role, the database and the password come in
# the
# environment as ROLE, DB and PW; psql reads them as variables, so no SQL text or argv word holds
# the password.
SET_PASSWORD_SCRIPT = (
    'psql -v ON_ERROR_STOP=1 -v "pw=$PW" -v "role=$ROLE" -U "$ROLE" -d "$DB" '
    '-c "ALTER USER :\\"role\\" PASSWORD :\'pw\'"'
)


@cache
def shared_driver() -> ContainerDriver:
    """One driver per process. Its settings are read from the environment once."""
    return ContainerDriver(ContainerSettings())


async def capacity_lock(session: AsyncSession, part: str) -> None:
    """Holds a lock for the rest of the transaction, so two creates of one part count the
    instances and pick a port one at a time. Parallel creates would otherwise pass the same
    count."""
    await session.execute(
        text("select pg_advisory_xact_lock(hashtext(:key))"), {"key": f"sql:{part}"}
    )


def open_box(driver: ContainerDriver | None = None) -> "Box":
    """The box over the shared driver. Raises Refused when this server does not run containers."""
    driver = driver or shared_driver()
    if not driver.settings.cloud_run_containers:
        raise Refused(
            "NotSupported",
            "Containers are off on this server, so this call cannot run here.",
            BAD_REQUEST,
        )
    return Box(driver)


def spec(
    *,
    name: str,
    image: str,
    memory_mb: int,
    cpus: float,
    command: tuple[str, ...] | list[str] = (),
    env: Mapping[str, str] | None = None,
    ports: Mapping[int, int] | None = None,
    mounts: Mapping[str, str] | None = None,
    disk_mb: int = MIN_DISK_MB,
    user: str = DB_USER,
) -> ContainerSpec:
    """A container spec with the driver's fields. `ports` maps container port to host port, and
    `mounts` maps a volume's short name to its path. The driver checks every value."""
    return ContainerSpec(
        name=name,
        image=image,
        memory_mb=memory_mb,
        cpus=cpus,
        pids=PIDS,
        disk_mb=disk_mb,
        command=tuple(command),
        env=dict(env or {}),
        ports=dict(ports or {}),
        mounts=dict(mounts or {}),
        user=user,
    )


class Box:
    """The driver's calls, with each refusal turned into a Refused the cloud can show."""

    def __init__(self, driver: ContainerDriver) -> None:
        self.driver = driver

    async def _done(self, action: Any) -> Any:
        try:
            return await action
        except ContainerRefused as error:
            raise Refused("NotSupported", str(error), BAD_REQUEST) from error
        except ContainerError as error:
            raise Refused("InvalidParameterValue", str(error), BAD_REQUEST) from error

    async def run(self, container: ContainerSpec) -> Started:
        return await self._done(self.driver.run(container))

    async def stop(self, ref: str) -> None:
        await self._done(self.driver.stop(ref))

    async def start(self, ref: str) -> None:
        await self._done(self.driver.start(ref))

    async def remove(self, ref: str) -> None:
        await self._done(self.driver.remove(ref))

    async def volume_create(self, name: str, size_mb: int) -> None:
        await self._done(self.driver.volume_create(name, size_mb))

    async def volume_remove(self, name: str) -> None:
        await self._done(self.driver.volume_remove(name))

    async def running(self, ref: str) -> bool:
        """Whether the container runs. A container the driver does not know is not running."""
        try:
            data = await self._done(self.driver.inspect(ref))
        except Refused:
            return False
        return bool((data.get("State") or {}).get("Running"))

    async def job(self, container: ContainerSpec, timeout_s: int = 300) -> JobResult:
        """Runs a short helper container to its end, then removes it. Its exit code and last log
        lines
        come back; a job past its time limit is stopped and has no exit code."""
        return await self._done(self.driver.run_job(container, timeout_s))

    async def execute(
        self,
        ref: str,
        argv: list[str] | tuple[str, ...],
        *,
        env: Mapping[str, str] | None = None,
        timeout_s: int = 60,
    ) -> ExecResult:
        """Runs argv in the container, never through a shell. `env` goes in the driver's own field
        of the
        request, so a password given there is not a word of argv or of a shell line."""
        return await self._done(self.driver.execute(ref, list(argv), timeout_s, env=env))
