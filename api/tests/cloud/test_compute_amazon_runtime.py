"""The function runtime: the boxes of the functions, their limits, their calls over the mock HTTP
transport, and the faults of the container service. The container service is an in-memory fake;
no Docker runs here."""

import asyncio
import base64
import hashlib
import io
import random
import zipfile
from typing import Any, cast

import httpx
import pytest

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_code as code_files
from app.cloud.compute.amazon_functions_config import new_config
from app.cloud.compute.amazon_functions_run import Runtime, Target, box_key
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSettings, ContainerSpec
from app.cloud.containers.driver import Started
from app.cloud.containers.spec import LABEL_NAME

ROLE = "arn:aws:iam::000000000000:role/run"
SETTINGS = ComputeSettings.model_validate({"functions_enabled": True})


class Clock:
    """The time the runtime sees. A test moves it on to make boxes idle or a start late."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Driver:
    """The container service: boxes are kept in lists, and each fault is set by the test."""

    def __init__(self, settings: ContainerSettings) -> None:
        self.settings = settings
        self.runs: list[ContainerSpec] = []
        self.removed: list[str] = []
        self.pulled: list[str] = []
        self.built: list[str] = []
        self.listed: list[dict[str, Any]] = []
        self.port_errors = 0
        self.run_error: str | None = None
        self.stop_error: str | None = None
        self.remove_error: str | None = None

    async def run(self, spec: ContainerSpec) -> Started:
        if self.run_error is not None:
            raise ContainerError(self.run_error)
        if self.port_errors > 0:
            self.port_errors -= 1
            raise ContainerError("The host port 20001 is in use.")
        self.runs.append(spec)
        return Started(id=f"id-{len(self.runs)}", name=spec.name, network="n", ports={})

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        if self.stop_error is not None:
            raise ContainerError(self.stop_error)

    async def remove(self, ref: str) -> None:
        if self.remove_error is not None:
            raise ContainerError(self.remove_error)
        self.removed.append(ref)

    async def list_ours(self) -> list[dict[str, Any]]:
        return self.listed

    async def image_pull(self, ref: str) -> None:
        self.pulled.append(ref)

    async def image_build(self, context: Any, tag: str, dockerfile: str = "Dockerfile") -> None:
        self.built.append(tag)

    async def images_of(self, reference: str) -> list[str]:
        return []

    async def image_remove(self, image_id: str) -> None:
        return None


async def nap() -> None:
    return None


def zip_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def make(
    tmp_path: Any,
    handler: Any,
    *,
    settings: ComputeSettings = SETTINGS,
    clock: Clock | None = None,
    files_dir: str | None = None,
) -> tuple[Runtime, Driver]:
    driver = Driver(ContainerSettings.model_validate({"cloud_run_containers": True}))
    runtime = Runtime(
        cast(ContainerDriver, driver),
        settings,
        str(tmp_path) if files_dir is None else files_dir,
        clock=clock or Clock(),
        sleep=lambda _s: nap(),
        transport=httpx.MockTransport(handler),
        rng=random.Random(3),
    )
    return runtime, driver


def echo(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=request.content)


def target_for(
    code: bytes | None,
    *,
    name: str = "f",
    reserved: int | None = None,
    image_uri: str | None = None,
    config: dict[str, Any] | None = None,
) -> Target:
    if code is None:
        sha = hashlib.sha256((image_uri or "none").encode()).hexdigest()
    else:
        sha = code_files.decode(base64.b64encode(code).decode("ascii"), 50).sha256
    settings = new_config(
        {"Runtime": "python3.13", "Handler": "app.handler", "Role": ROLE}, SETTINGS
    ) | (config or {})
    return Target(
        name=name,
        version="$LATEST",
        region="us-east-1",
        config=settings,
        sha256=sha,
        code=code,
        image_uri=image_uri,
        reserved=reserved,
        files_key=code_files.folder_key(name, sha),
        box_key=box_key(name, sha, settings),
    )


CODE = zip_of({"h.py": b"x"})


async def test_a_call_is_answered_by_a_box_and_the_box_is_kept(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    target = target_for(CODE)
    first = await runtime.invoke(target, b'{"a": 1}', 3)
    second = await runtime.invoke(target, b"2", 3)
    assert first.payload == b'{"a": 1}'
    assert second.payload == b"2"
    assert len(driver.runs) == 1
    assert driver.built == [code_files.image_tag("f", target.sha256)]


async def test_a_box_with_a_status_over_399_is_a_function_error(tmp_path: Any) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, content=b'{"errorMessage": "boom"}')

    runtime, _ = make(tmp_path, broken)
    outcome = await runtime.invoke(target_for(CODE), b"{}", 3)
    assert outcome.function_error == "Unhandled"
    assert outcome.status == 500


async def test_a_box_with_a_function_error_header_is_a_function_error(tmp_path: Any) -> None:
    def marked(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{}", headers={"x-amz-function-error": "Unhandled"})

    runtime, _ = make(tmp_path, marked)
    outcome = await runtime.invoke(target_for(CODE), b"{}", 3)
    assert outcome.function_error == "Unhandled"


async def test_a_call_over_the_limit_of_the_machine_is_busy(tmp_path: Any) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return httpx.Response(200, content=request.content)

    one = ComputeSettings.model_validate({"functions_enabled": True, "functions_max_concurrent": 1})
    runtime, _ = make(tmp_path, slow, settings=one)
    target = target_for(CODE)
    running = asyncio.create_task(runtime.invoke(target, b"1", 3))
    await entered.wait()
    with pytest.raises(Refused) as busy:
        await runtime.invoke(target, b"2", 3)
    assert busy.value.code == "TooManyRequestsException"
    release.set()
    assert (await running).payload == b"1"


async def test_a_call_over_the_reserved_share_of_its_function_is_refused(tmp_path: Any) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return httpx.Response(200, content=request.content)

    runtime, _ = make(tmp_path, slow)
    target = target_for(CODE, reserved=1)
    running = asyncio.create_task(runtime.invoke(target, b"1", 3))
    await entered.wait()
    with pytest.raises(Refused) as rate:
        await runtime.invoke(target, b"2", 3)
    assert rate.value.code == "TooManyRequestsException"
    release.set()
    await running


async def test_a_call_that_times_out_ends_its_box(tmp_path: Any) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    runtime, driver = make(tmp_path, slow)
    outcome = await runtime.invoke(target_for(CODE), b"{}", 3)
    assert outcome.function_error == "Unhandled"
    assert driver.removed == ["id-1"]


async def test_a_box_that_drops_the_call_is_a_container_error(tmp_path: Any) -> None:
    def dropped(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("connection closed", request=request)

    runtime, driver = make(tmp_path, dropped)
    with pytest.raises(ContainerError, match="did not answer"):
        await runtime.invoke(target_for(CODE), b"{}", 3)
    assert driver.removed == ["id-1"]


async def test_a_box_that_never_opens_its_port_is_a_container_error(tmp_path: Any) -> None:
    clock = Clock()

    def closed(request: httpx.Request) -> httpx.Response:
        clock.now += 100.0
        raise httpx.ConnectError("refused", request=request)

    runtime, driver = make(tmp_path, closed, clock=clock)
    with pytest.raises(ContainerError, match="did not start in time"):
        await runtime.invoke(target_for(CODE), b"{}", 3)
    assert driver.removed == ["id-1"]


async def test_a_box_that_opens_its_port_late_still_answers(tmp_path: Any) -> None:
    seen: list[int] = []

    def late(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        if len(seen) == 1:
            raise httpx.ConnectError("not yet", request=request)
        return httpx.Response(200, content=request.content)

    runtime, _ = make(tmp_path, late)
    outcome = await runtime.invoke(target_for(CODE), b"late", 3)
    assert outcome.payload == b"late"
    assert len(seen) == 2


async def test_an_idle_box_past_its_time_is_removed_when_another_box_starts(tmp_path: Any) -> None:
    clock = Clock()
    runtime, driver = make(tmp_path, echo, clock=clock)
    await runtime.invoke(target_for(CODE), b"1", 3)
    clock.now = float(SETTINGS.functions_idle_seconds + 10)
    await runtime.invoke(target_for(zip_of({"other.py": b"y"})), b"2", 3)
    assert driver.removed == ["id-1"]
    assert len(driver.runs) == 2


async def test_forget_removes_the_boxes_of_one_function(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    await runtime.invoke(target_for(CODE, name="gone"), b"1", 3)
    await runtime.invoke(target_for(CODE, name="kept"), b"1", 3)
    await runtime.forget("gone")
    assert driver.removed == ["id-1"]


async def test_close_removes_every_box_even_when_the_service_refuses(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    await runtime.invoke(target_for(CODE), b"1", 3)
    driver.stop_error = "The box will not stop."
    driver.remove_error = "The box is gone."
    await runtime.aclose()
    assert driver.removed == []


async def test_boxes_of_an_earlier_run_are_removed_at_start(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    driver.listed = [
        {"id": "old-1", "labels": {LABEL_NAME: "fn-abc123"}},
        {"id": "other", "labels": {LABEL_NAME: "web-1"}},
    ]
    assert await runtime.clean_stale() == 1
    assert driver.removed == ["old-1"]


async def test_a_background_call_is_started_and_its_failure_is_only_logged(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _ = make(tmp_path, echo)
    target = target_for(CODE)

    async def refused(*_: Any) -> None:
        raise Refused("TooManyRequestsException", "busy", 429)

    monkeypatch.setattr(runtime, "invoke", refused)
    await runtime._background(target, b"", 3)

    async def broken(*_: Any) -> None:
        raise RuntimeError("the box broke")

    monkeypatch.setattr(runtime, "invoke", broken)
    await runtime._background(target, b"", 3)

    runtime.spawn(target, b"", 3)
    await runtime.aclose()


async def test_an_image_function_is_pulled_once_when_pulls_are_on(tmp_path: Any) -> None:
    pull = ComputeSettings.model_validate(
        {"functions_enabled": True, "functions_pull_images": True}
    )
    runtime, driver = make(tmp_path, echo, settings=pull)
    target = target_for(None, image_uri="registry.example/app:1")
    await runtime.invoke(target, b"1", 3)
    await runtime.invoke(target, b"2", 3)
    assert driver.pulled == ["registry.example/app:1"]
    assert driver.runs[0].image == "registry.example/app:1"


async def test_a_zip_function_needs_the_files_folder_and_its_code(tmp_path: Any) -> None:
    runtime, _ = make(tmp_path, echo, files_dir="")
    with pytest.raises(Refused, match="CONTAINER_FILES_DIR"):
        await runtime.invoke(target_for(CODE), b"1", 3)

    runtime, _ = make(tmp_path, echo)
    with pytest.raises(Refused, match="no code to run"):
        await runtime.invoke(target_for(None), b"1", 3)


async def test_a_zip_function_with_its_base_image_is_pulled_and_built(tmp_path: Any) -> None:
    pull = ComputeSettings.model_validate(
        {"functions_enabled": True, "functions_pull_images": True}
    )
    runtime, driver = make(tmp_path, echo, settings=pull)
    await runtime.invoke(target_for(CODE), b"1", 3)
    assert len(driver.built) == 1
    assert len(driver.pulled) == 1


async def test_a_port_in_use_is_tried_again_with_another_port(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    driver.port_errors = 2
    outcome = await runtime.invoke(target_for(CODE), b"1", 3)
    assert outcome.payload == b"1"
    assert len(driver.runs) == 1


async def test_no_free_port_after_every_try_is_a_container_error(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    driver.port_errors = 100
    with pytest.raises(ContainerError, match="No free port"):
        await runtime.invoke(target_for(CODE), b"1", 3)


async def test_a_box_the_service_refuses_to_start_is_a_container_error(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    driver.run_error = "The service is off."
    with pytest.raises(ContainerError, match="service is off"):
        await runtime.invoke(target_for(CODE), b"1", 3)


async def test_the_box_takes_the_memory_and_disk_of_the_function(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    target = target_for(CODE, config={"memory_mb": 10000, "ephemeral_mb": 10})
    await runtime.invoke(target, b"1", 3)
    spec = driver.runs[0]
    assert spec.memory_mb == 10000
    assert spec.disk_mb == 64
    assert spec.pids == 128


async def test_a_busy_box_is_skipped_for_an_idle_one_of_the_same_function(tmp_path: Any) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    seen: list[int] = []

    async def first_blocks(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        if len(seen) == 1:
            entered.set()
            await release.wait()
        return httpx.Response(200, content=request.content)

    runtime, driver = make(tmp_path, first_blocks)
    target = target_for(CODE)
    running = asyncio.create_task(runtime.invoke(target, b"a", 3))
    await entered.wait()
    await runtime.invoke(target, b"b", 3)
    assert len(driver.runs) == 2
    await runtime.invoke(target, b"c", 3)
    assert len(driver.runs) == 2
    release.set()
    assert (await running).payload == b"a"


async def test_a_pulled_image_is_not_pulled_again_for_a_new_box(tmp_path: Any) -> None:
    pull = ComputeSettings.model_validate(
        {"functions_enabled": True, "functions_pull_images": True}
    )
    runtime, driver = make(tmp_path, echo, settings=pull)
    target = target_for(None, image_uri="registry.example/app:2")
    await runtime.invoke(target, b"1", 3)
    await runtime.forget("f")
    await runtime.invoke(target, b"2", 3)
    assert driver.pulled == ["registry.example/app:2"]
    assert len(driver.runs) == 2


async def test_a_built_zip_image_is_reused_for_a_new_box(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    target = target_for(CODE)
    await runtime.invoke(target, b"1", 3)
    await runtime.forget("f")
    await runtime.invoke(target, b"2", 3)
    assert len(driver.built) == 1
    assert len(driver.runs) == 2


async def test_a_box_forgotten_during_a_timed_out_call_ends_without_error(tmp_path: Any) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_then_late(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        raise httpx.ReadTimeout("too slow", request=request)

    runtime, driver = make(tmp_path, slow_then_late)
    target = target_for(CODE)
    running = asyncio.create_task(runtime.invoke(target, b"1", 3))
    await entered.wait()
    await runtime.forget("f")
    release.set()
    outcome = await running
    assert outcome.function_error == "Unhandled"
    assert "id-1" in driver.removed


async def test_a_stale_box_is_swept_while_another_box_of_its_function_stays(tmp_path: Any) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    seen: list[int] = []
    clock = Clock()

    async def first_blocks(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        if len(seen) == 1:
            entered.set()
            await release.wait()
        return httpx.Response(200, content=request.content)

    runtime, driver = make(tmp_path, first_blocks, clock=clock)
    target = target_for(CODE)
    running = asyncio.create_task(runtime.invoke(target, b"a", 3))
    await entered.wait()
    await runtime.invoke(target, b"b", 3)
    clock.now = float(SETTINGS.functions_idle_seconds + 10)
    await runtime.invoke(target_for(zip_of({"other.py": b"y"})), b"c", 3)
    assert driver.removed == ["id-2"]
    release.set()
    await running


async def test_a_config_without_a_handler_runs_with_no_handler_variable(tmp_path: Any) -> None:
    runtime, driver = make(tmp_path, echo)
    await runtime.invoke(target_for(CODE, config={"handler": ""}), b"1", 3)
    assert "_HANDLER" not in driver.runs[0].env
