"""Valkey snapshots and restores of the SQL parts, done in containers as Oracle's backups are.

A cache keeps its RDB file in its data volume. A snapshot runs in three steps: `SAVE` in the running
cache writes a fresh dump.rdb; a short helper container mounts the cache's data volume and its
backup
volume and copies the file into the backup volume under a name made from the snapshot's row number;
the helper then measures it. A restore copies that file into a new data volume before the cache
starts, so Valkey loads it when it starts. The helpers run cp, stat and rm with argv, never a shell,
and no client text is a file name.

The password of a cache is kept in the container's environment, and never in a command we send:
the server reads it with the shell's own expansion, and valkey-cli reads REDISCLI_AUTH.
"""

from collections.abc import Mapping, Sequence
from uuid import uuid4

from app.cloud.call import Refused
from app.cloud.containers import ContainerSpec
from app.cloud.sql import box

DATA_MOUNT = "/data"
BACKUP_MOUNT = "/backups"
DUMP = "dump.rdb"
# The helper runs a copy or a remove. A copy of a big file can take a while, so the limit is long.
HELPER_TIMEOUT_S = 600
HELPER_MEMORY_MB = 128
HELPER_CPUS = 0.5
# The data volume holds one RDB file, which is never bigger than the cache's memory.
MIN_DATA_MB = 64
PASSWORD_VAR = "VALKEY_PASSWORD"
# The server reads its password from this variable. Docker shows it as `$VALKEY_PASSWORD` only.
_SERVER_SCRIPT = 'exec valkey-server "$@" --requirepass "$' + PASSWORD_VAR + '"'


def snap_file(snap_id: int) -> str:
    """The file of one snapshot. It is named from the row number, so no client text reaches a
    path."""
    return f"snap-{snap_id}.rdb"


def data_mb(memory_mb: int) -> int:
    """The size of a cache's data volume: twice its memory, and never below the driver's minimum."""
    return max(MIN_DATA_MB, memory_mb * 2)


def password_env(password: str | None) -> dict[str, str]:
    """The environment of a cache with a password: the server's and valkey-cli's. Empty without
    one."""
    if not password:
        return {}
    return {PASSWORD_VAR: password, "REDISCLI_AUTH": password}


def server_command(args: Sequence[str], password: bool) -> tuple[str, ...]:
    """The valkey-server command. Its RDB file goes to the data folder, as dump.rdb, so a restore
    finds it."""
    words = [*args, "--dir", DATA_MOUNT, "--dbfilename", DUMP]
    if password:
        return ("sh", "-c", _SERVER_SCRIPT, "valkey-server", *words)
    return ("valkey-server", *words)


def _helper(image: str, mounts: dict[str, str], command: list[str]) -> ContainerSpec:
    """A short container with our volumes only. Its name is made here, so it is always ours."""
    return box.spec(
        name=f"cloud-sql-job-{uuid4().hex[:16]}",
        image=image,
        memory_mb=HELPER_MEMORY_MB,
        cpus=HELPER_CPUS,
        command=command,
        mounts=mounts,
    )


async def save(
    driver: box.Box,
    container: str,
    client: Sequence[str] = ("valkey-cli",),
    env: Mapping[str, str] | None = None,
) -> None:
    """Writes the cache's data to dump.rdb. `client` is the valkey-cli command that can log in: a
    cache
    with a default password reads it from the environment, and a cluster with ACL users passes its
    admin
    with the password in `env` (REDISCLI_AUTH), never in argv. Refused when the cache does not
    answer OK."""
    answer = await driver.execute(container, [*client, "SAVE"], env=env)
    if answer.exit_code != 0 or "OK" not in answer.output:
        raise Refused(
            "InvalidCacheClusterState", "The cache did not save its data. Try again.", 400
        )


async def _measure(driver: box.Box, image: str, backup: str, file: str) -> int:
    """The size of one file in the backup volume, or -1 when it cannot be read."""
    job = await driver.job(
        _helper(image, {backup: BACKUP_MOUNT}, ["stat", "-c", "%s", f"{BACKUP_MOUNT}/{file}"]),
        HELPER_TIMEOUT_S,
    )
    digits = job.output.strip()
    return int(digits) if job.exit_code == 0 and not job.timed_out and digits.isdigit() else -1


async def remove_file(driver: box.Box, image: str, backup: str, file: str) -> None:
    """Removes one snapshot file. A file that is already gone is not an error."""
    job = await driver.job(
        _helper(image, {backup: BACKUP_MOUNT}, ["rm", "-f", f"{BACKUP_MOUNT}/{file}"]),
        HELPER_TIMEOUT_S,
    )
    if job.exit_code != 0 or job.timed_out:
        raise Refused(
            "InvalidSnapshotState", "The snapshot file could not be removed. Try again.", 400
        )


async def copy_out(
    driver: box.Box,
    image: str,
    data: str,
    backup: str,
    file: str,
    cap_bytes: int,
    used_bytes: int,
) -> int:
    """Copies dump.rdb of the cache into the backup volume and returns its size. A failed copy, or
    one
    that would pass the cap, is removed before the refusal, so no half file is kept."""
    job = await driver.job(
        _helper(
            image,
            {data: DATA_MOUNT, backup: BACKUP_MOUNT},
            ["cp", f"{DATA_MOUNT}/{DUMP}", f"{BACKUP_MOUNT}/{file}"],
        ),
        HELPER_TIMEOUT_S,
    )
    if job.exit_code != 0 or job.timed_out:
        await _quietly(driver, image, backup, file)
        raise Refused("InvalidCacheClusterState", "The cache could not be saved. Try again.", 400)
    size = await _measure(driver, image, backup, file)
    if size < 0 or used_bytes + size > cap_bytes:
        await _quietly(driver, image, backup, file)
        raise Refused(
            "SnapshotQuotaExceeded",
            "The snapshots of this cache would pass the size this server keeps.",
            400,
        )
    return size


async def copy_in(driver: box.Box, image: str, data: str, backup: str, file: str) -> None:
    """Copies a snapshot file into a new, empty data volume, as dump.rdb. The cache then loads
    it."""
    job = await driver.job(
        _helper(
            image,
            {data: DATA_MOUNT, backup: BACKUP_MOUNT},
            ["cp", f"{BACKUP_MOUNT}/{file}", f"{DATA_MOUNT}/{DUMP}"],
        ),
        HELPER_TIMEOUT_S,
    )
    if job.exit_code != 0 or job.timed_out:
        raise Refused(
            "InvalidParameterValue", "The snapshot could not be read into the new cache.", 400
        )


async def _quietly(driver: box.Box, image: str, backup: str, file: str) -> None:
    """Removes a file a failed step left behind. A failure here must not hide the first one."""
    try:
        await remove_file(driver, image, backup, file)
    except Refused:
        pass
