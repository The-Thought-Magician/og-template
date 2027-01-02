"""The 1st gen runner with the database: a run whose function or source is gone, a runtime not on
this server, a box the
driver refuses, and a fault. Each refusal ends the run with its sentence and leaves the function as
the run found it.
The driver is the fake of the HTTP tests; no container runs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select

from app.cloud.compute import google_gen1_runner as gen1_runner
from app.cloud.compute import google_gen1_runs as runs
from app.cloud.compute.google_gen1_runner import Gen1Runner
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_functions import CloudFunctionUpload
from app.cloud.compute.tables_google_gen1 import GoogleGen1Function, GoogleGen1Run
from app.cloud.containers import ContainerDriver, ContainerError
from app.cloud.containers.driver import JobResult

from .containers_support import make_tar
from .containers_support import settings as container_settings
from .test_compute_google_gen1_http import FakeDriver
from .test_topics_google import app  # noqa: F401

TOKEN = "c" * 32
NOW = datetime(2027, 1, 1, tzinfo=UTC)
ARCHIVE = make_tar([("main.py", "file", b"print('hi')")])


def runtimes() -> GoogleFunctionsSettings:
    return GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"})


def body() -> dict[str, Any]:
    return {
        "runtime": "python312",
        "entryPoint": "main",
        "httpsTrigger": {},
        "sourceUploadUrl": f"https://example.test/google/functions/uploads/{TOKEN}",
    }


async def seed(
    app: Any,
    *,
    function: bool = True,
    upload: bool = True,
    state: str = "DEPLOYING",
    kind: str = "deploy",
) -> str:
    """One function with its source, and a queued run of `kind` for it, which the function names as
    its deploy. Returns the run's ID."""
    async with app.state.sessions.begin() as session:
        run = await runs.new_run(session, "p1", "us-east-1", "fn-one", kind, "", NOW)
        if function:
            session.add(
                GoogleGen1Function(
                    project="p1",
                    location="us-east-1",
                    function_id="fn-one",
                    state=state,
                    body=body(),
                    run_id=run.run_id,
                    create_time=NOW,
                    update_time=NOW,
                )
            )
        if upload:
            session.add(
                CloudFunctionUpload(
                    token=TOKEN,
                    project="p1",
                    location="us-east-1",
                    data=ARCHIVE,
                    size=len(ARCHIVE),
                    expires_at=None,
                )
            )
        return run.run_id


async def outcome(app: Any, run_id: str) -> tuple[str, str]:
    async with app.state.sessions.begin() as session:
        row = await session.scalar(select(GoogleGen1Run).where(GoogleGen1Run.run_id == run_id))
        assert row is not None
        return row.status, row.message


def runner(
    app: Any,
    tmp_path: Any,
    driver: FakeDriver | None = None,
    settings: GoogleFunctionsSettings | None = None,
) -> Gen1Runner:
    fake = driver or FakeDriver(
        container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False)
    )
    return Gen1Runner(app.state.sessions, cast(ContainerDriver, fake), settings or runtimes())


async def test_a_deploy_makes_the_function_active(app: Any, tmp_path: Any) -> None:
    run_id = await seed(app)
    await runner(app, tmp_path).run(run_id)
    assert await outcome(app, run_id) == ("SUCCESS", "")
    async with app.state.sessions.begin() as session:
        fn = await session.scalar(
            select(GoogleGen1Function).where(GoogleGen1Function.function_id == "fn-one")
        )
        assert fn is not None and fn.state == "ACTIVE"


async def test_a_run_whose_function_is_gone_fails_with_its_sentence(
    app: Any, tmp_path: Any
) -> None:
    run_id = await seed(app, function=False)
    await runner(app, tmp_path).run(run_id)
    assert await outcome(app, run_id) == ("FAILURE", gen1_runner.GONE)


async def test_a_run_whose_source_is_gone_fails_with_its_sentence(app: Any, tmp_path: Any) -> None:
    run_id = await seed(app, upload=False)
    await runner(app, tmp_path).run(run_id)
    assert await outcome(app, run_id) == ("FAILURE", gen1_runner.SOURCE_MISSING)


async def test_a_runtime_not_on_this_server_fails_with_its_sentence(
    app: Any, tmp_path: Any
) -> None:
    run_id = await seed(app)
    await runner(app, tmp_path, settings=GoogleFunctionsSettings()).run(run_id)
    assert await outcome(app, run_id) == ("FAILURE", gen1_runner.RUNTIME_GONE)


async def test_a_deploy_the_driver_refuses_fails_the_function_and_its_operation(
    app: Any, tmp_path: Any
) -> None:
    class Refusing(FakeDriver):
        async def volume_create(self, name: str, size_mb: int) -> None:
            raise ContainerError("The container service is full.")

    run_id = await seed(app)
    await runner(
        app,
        tmp_path,
        driver=Refusing(
            container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False)
        ),
    ).run(run_id)
    assert await outcome(app, run_id) == ("FAILURE", "The container service is full.")
    async with app.state.sessions.begin() as session:
        fn = await session.scalar(
            select(GoogleGen1Function).where(GoogleGen1Function.function_id == "fn-one")
        )
        assert fn is not None and fn.state == "FAILED"


async def test_a_fault_in_the_box_ends_the_run_as_internal_error(app: Any, tmp_path: Any) -> None:
    class Broken(FakeDriver):
        async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
            raise RuntimeError("a fault that could quote the input")

    run_id = await seed(app, state="ACTIVE", kind="call")
    driver = Broken(container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False))
    await runner(app, tmp_path, driver=driver).run(run_id)
    assert await outcome(app, run_id) == ("INTERNAL_ERROR", "The run stopped on a fault.")


async def test_a_run_that_already_ended_is_left_as_it_is(app: Any, tmp_path: Any) -> None:
    run_id = await seed(app)
    await runner(app, tmp_path).run(run_id)
    await runner(app, tmp_path).run(run_id)
    assert await outcome(app, run_id) == ("SUCCESS", "")
