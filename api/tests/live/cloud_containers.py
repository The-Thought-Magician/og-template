# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Live check of the container driver on a real Docker socket. Run by hand, once, with
CLOUD_RUN_CONTAINERS=true.

It pulls one small open image, runs one container with limits, runs one command in it, waits for an
exit,
runs one job that exits with code 3, runs one job that is stopped at its time limit, copies a file
in and out
of a container and a volume, and removes all of it. Copies need CONTAINER_FILES_DIR to be set.
"""

import asyncio
import os
from pathlib import Path

from app.cloud.containers import ContainerDriver, ContainerSettings, ContainerSpec

IMAGE = "alpine:3.20"
FOLDER = "live-check"


def spec_of(name: str, command: tuple[str, ...]) -> ContainerSpec:
    return ContainerSpec(
        name=name, image=IMAGE, memory_mb=64, cpus=0.2, pids=32, disk_mb=256, command=command
    )


async def check_run_and_wait(driver: ContainerDriver) -> None:
    started = await driver.run(spec_of("live-check", ("sleep", "120")))
    try:
        result = await driver.execute(started.id, ["echo", "hi"])
        assert result.exit_code == 0 and result.output == "hi\n", result
        print("ok: run and exec")
    finally:
        await driver.remove(started.id)
    assert not await driver.list_ours(), "a container is left behind"
    print("ok: removed, none left")

    started = await driver.run(spec_of("live-wait", ("sh", "-c", "exit 0")))
    assert await driver.wait(started.id, timeout_s=30) == 0
    await driver.remove(started.id)
    print("ok: wait returns the exit code")


async def check_jobs(driver: ContainerDriver) -> None:
    job = await driver.run_job(
        spec_of("live-job", ("sh", "-c", "echo job-ok; exit 3")), timeout_s=60
    )
    assert job.exit_code == 3 and "job-ok" in job.output and not job.timed_out, job
    print("ok: job exit code and log, removed")

    slow = await driver.run_job(spec_of("live-slow", ("sleep", "60")), timeout_s=2)
    assert slow.timed_out and slow.exit_code is None, slow
    assert not await driver.list_ours(), "a job is left behind"
    print("ok: job stopped at its time limit, removed")


async def check_copies(driver: ContainerDriver, files: Path) -> None:
    folder = files / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "in.txt").write_text("copied in\n")
    started = await driver.run(spec_of("live-copy", ("sleep", "120")))
    try:
        await driver.copy_in(started.id, f"{FOLDER}/in.txt", "/tmp/in.txt")
        await driver.copy_out(started.id, "/tmp/in.txt", f"{FOLDER}/out.txt")
        assert (folder / "out.txt").read_text() == "copied in\n"
        print("ok: copy into and out of a container")
    finally:
        await driver.remove(started.id)

    await driver.volume_create("live-vol", 64)
    try:
        await driver.volume_copy_in("live-vol", f"{FOLDER}/in.txt", "notes/in.txt", IMAGE)
        await driver.volume_copy_out("live-vol", "notes/in.txt", f"{FOLDER}/vol.txt", IMAGE)
        assert (folder / "vol.txt").read_text() == "copied in\n"
        print("ok: copy into and out of a volume")
    finally:
        await driver.volume_remove("live-vol")


async def main() -> None:
    settings = ContainerSettings()
    driver = ContainerDriver(settings)
    try:
        await driver.image_pull(IMAGE)
        await check_run_and_wait(driver)
        await check_jobs(driver)
        if settings.container_files_dir:
            files = Path(settings.container_files_dir)
            await check_copies(driver, files)
            for name in ("in.txt", "out.txt", "vol.txt"):
                os.remove(files / FOLDER / name)
            (files / FOLDER).rmdir()
        else:
            print("skipped: copies, CONTAINER_FILES_DIR is not set")
    finally:
        await driver.aclose()


if __name__ == "__main__":
    asyncio.run(main())
