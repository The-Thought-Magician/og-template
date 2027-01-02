"""Units of the Lambda and CodeBuild parts that need no database and no container service.

The container service is a fake: it keeps boxes in memory and answers the function's calls through
an httpx mock.
"""

import base64
import io
import zipfile
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_buildspec as buildspec
from app.cloud.compute import amazon_functions_code as code_files
from app.cloud.compute import amazon_functions_refused as refused_calls
from app.cloud.compute.amazon_functions_common import (
    compute_settings,
    env_vars,
    function_ref,
    page,
    refuse_present,
    tags_param,
    use_settings,
)
from app.cloud.compute.amazon_functions_config import new_config, updated_config
from app.cloud.compute.amazon_functions_run import (
    Box,
    Runtime,
    Target,
    box_key,
    get_runtime,
    set_runtime,
)
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.containers import ContainerError, ContainerSettings
from app.cloud.containers.driver import Started

SETTINGS = ComputeSettings.model_validate({"functions_enabled": True, "builds_enabled": True})
REGION = "us-east-1"
ACCOUNT = "000000000000"
ROLE = "arn:aws:iam::000000000000:role/run"


def zip_of(files: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        for name, target in (links or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, target)
    return buf.getvalue()


def base_params(**extra: Any) -> dict[str, Any]:
    params: dict[str, Any] = {"Runtime": "python3.13", "Handler": "app.handler", "Role": ROLE}
    params.update(extra)
    return params


@pytest.mark.parametrize("name", ["../x", "/abs", "a/../b", "a\\b", "", "a//b", "./a"])
def test_member_path_refuses_names_that_leave_the_folder(name: str) -> None:
    with pytest.raises(Refused):
        code_files.member_path(name)


def test_member_path_keeps_plain_names() -> None:
    assert code_files.member_path("pkg/mod.py") == "pkg/mod.py"
    assert code_files.member_path("dir/") == "dir"


def test_open_zip_refuses_a_link() -> None:
    data = zip_of({"a.py": b"x"}, links={"link": "/etc/passwd"})
    with pytest.raises(Refused):
        code_files.open_zip(data, 10)


def test_open_zip_refuses_bad_bytes() -> None:
    with pytest.raises(Refused):
        code_files.open_zip(b"not a zip", 10)


def test_decode_checks_base64_and_size() -> None:
    data = zip_of({"h.py": b"def handler(e, c): return e"})
    code = code_files.decode(base64.b64encode(data).decode("ascii"), 50)
    assert code.size == len(data)
    assert len(code.sha256) == 64
    with pytest.raises(Refused):
        code_files.decode("%%%not base64", 50)
    with pytest.raises(Refused):
        code_files.decode(12, 50)


def test_build_context_writes_the_dockerfile_last(tmp_path: Any) -> None:
    data = zip_of({"h.py": b"print(1)", "Dockerfile": b"FROM scratch"})
    code = code_files.decode(base64.b64encode(data).decode("ascii"), 50)
    context = code_files.build_context(
        tmp_path, "abc", code, "public.ecr.aws/lambda/python:3.13", 10
    )
    text = (context / "Dockerfile").read_text(encoding="utf-8")
    assert text == "FROM public.ecr.aws/lambda/python:3.13\nCOPY . ${LAMBDA_TASK_ROOT}\n"
    assert (context / "h.py").read_text(encoding="utf-8") == "print(1)"


def test_image_tag_is_lower_case_and_stable() -> None:
    tag = code_files.image_tag("My-Fn_1", "abcdef" + "0" * 58)
    assert tag == code_files.image_tag("My-Fn_1", "abcdef" + "0" * 58)
    assert tag == tag.lower()
    assert tag.startswith("ourcloud-fn-")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/2015-03-31/functions/f/policy"),
        ("GET", "/2015-03-31/functions/f/policy"),
        ("DELETE", "/2015-03-31/functions/f/policy/s1"),
        ("POST", "/2018-10-31/layers/l/versions/1/policy"),
        ("PUT", "/2020-06-30/functions/f/code-signing-config"),
        ("PUT", "/2019-09-30/functions/f/provisioned-concurrency"),
        ("GET", "/2026-07-09/resource-policy/f"),
        ("POST", "/2025-11-30/capacity-providers"),
        ("POST", "/2025-12-01/durable-executions/x/stop"),
    ],
)
def test_unserved_calls_are_refused_with_a_reason(method: str, path: str) -> None:
    refusal = refused_calls.refusal(method, path)
    assert refusal is not None
    assert refusal.code == "InvalidParameterValueException"
    assert refusal.message.endswith(".")


def test_a_served_call_is_not_in_the_refusals() -> None:
    assert refused_calls.refusal("POST", "/2015-03-31/functions") is None
    assert refused_calls.refusal("PUT", "/2015-03-31/functions/f/code") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("f", ("f", None)),
        ("f:3", ("f", "3")),
        ("f:$LATEST", ("f", "$LATEST")),
        (f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:f:live", ("f", "live")),
    ],
)
def test_function_ref_reads_names_and_arns(raw: str, expected: tuple[str, str | None]) -> None:
    assert function_ref(raw, REGION, ACCOUNT) == expected


def test_function_ref_refuses_an_arn_of_another_region() -> None:
    with pytest.raises(Refused) as caught:
        function_ref(f"arn:aws:lambda:eu-west-1:{ACCOUNT}:function:f", REGION, ACCOUNT)
    assert caught.value.code == "ResourceNotFoundException"


def test_new_config_takes_the_defaults() -> None:
    config = new_config(base_params(), SETTINGS)
    assert config["memory_mb"] == 128
    assert config["timeout_s"] == 3
    assert config["ephemeral_mb"] == 512
    assert config["arch"] == "x86_64"
    assert config["package"] == "Zip"


@pytest.mark.parametrize(
    "params",
    [
        base_params(VpcConfig={"SubnetIds": ["s"]}),
        base_params(Runtime="cobol9"),
        base_params(Architectures=["arm64"]),
        base_params(MemorySize=99999),
        base_params(Timeout=901),
        base_params(Handler=None),
        base_params(Role="not-an-arn"),
        base_params(TracingConfig={"Mode": "Active"}),
    ],
)
def test_new_config_refuses_what_this_machine_does_not_run(params: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        new_config(params, SETTINGS)


def test_updated_config_keeps_what_the_call_does_not_name() -> None:
    old = new_config(base_params(MemorySize=256, Description="first"), SETTINGS)
    new = updated_config(old, {"Timeout": 9}, SETTINGS)
    assert new["timeout_s"] == 9
    assert new["memory_mb"] == 256
    assert new["description"] == "first"


def test_env_vars_have_a_limit_of_4kb_in_all() -> None:
    assert env_vars({"Variables": {"A_B": "1"}}) == {"A_B": "1"}
    with pytest.raises(Refused):
        env_vars({"Variables": {"BIG": "x" * 4096}})
    with pytest.raises(Refused):
        env_vars({"Variables": {"1bad": "x"}})


def test_tags_and_refused_settings() -> None:
    assert tags_param({"k": "v"}) == {"k": "v"}
    with pytest.raises(Refused):
        tags_param({str(i): "v" for i in range(51)})
    refuse_present({"Layers": []}, ("Layers",))
    with pytest.raises(Refused):
        refuse_present({"Layers": ["x"]}, ("Layers",))


def test_page_walks_a_list_with_a_marker() -> None:
    items = ["a", "b", "c", "d", "e"]
    first, marker = page(items, {"MaxItems": "2"}, lambda s: s)
    assert first == ["a", "b"]
    assert marker is not None
    second, marker2 = page(items, {"MaxItems": "2", "Marker": marker}, lambda s: s)
    assert second == ["c", "d"]
    assert marker2 is not None
    last, none = page(items, {"Marker": marker2, "MaxItems": "2"}, lambda s: s)
    assert last == ["e"]
    assert none is None


def test_page_refuses_a_marker_it_did_not_give() -> None:
    # "_w==" is the base64 of one byte that is not UTF-8 text, so it cannot be a marker this machine
    # gave.
    with pytest.raises(Refused):
        page(["a"], {"Marker": "_w=="}, lambda s: s)


def test_buildspec_plan_keeps_the_phase_order() -> None:
    text = (
        '{"version": "0.2", "env": {"variables": {"A": "1"}}, '
        '"phases": {"build": {"commands": ["echo b"]}, "install": {"commands": ["echo i"]}}}'
    )
    plan = buildspec.parse(text)
    assert plan.variables == {"A": "1"}
    assert [name for name, _ in plan.phases] == ["install", "build"]


@pytest.mark.parametrize(
    "text",
    [
        "version: 0.2",
        "[]",
        '{"version": "9", "phases": {"build": {"commands": ["x"]}}}',
        '{"version": "0.2", "phases": {"deploy": {"commands": ["x"]}}}',
        '{"version": "0.2", "phases": {"build": {"commands": []}}}',
        '{"version": "0.2", "phases": {"build": {"commands": ["x"], "finally": []}}}',
        '{"version": "0.2", "artifacts": {}, "phases": {"build": {"commands": ["x"]}}}',
        '{"version": "0.2", "env": {"parameter-store": {}}, '
        '"phases": {"build": {"commands": ["x"]}}}',
        '{"version": "0.2", "phases": {"build": {"commands": ["x"], "on-failure": "CONTINUE"}}}',
    ],
)
def test_buildspec_refuses_what_it_cannot_run(text: str) -> None:
    with pytest.raises(Refused):
        buildspec.parse(text)


def test_box_key_changes_with_the_code_and_the_settings() -> None:
    a = box_key("f", "aa", {"memory_mb": 128})
    assert a == box_key("f", "aa", {"memory_mb": 128})
    assert a != box_key("f", "bb", {"memory_mb": 128})
    assert a != box_key("f", "aa", {"memory_mb": 256})


def test_settings_refuse_a_bad_account_number() -> None:
    with pytest.raises(ValueError):
        ComputeSettings.model_validate({"functions_account_id": "12345"})


def test_settings_are_off_by_default() -> None:
    default = ComputeSettings.model_validate({})
    assert default.functions_enabled is False
    assert default.builds_enabled is False


@dataclass
class FakeDriver:
    """The container service as the runtime sees it: boxes and builds are kept in lists."""

    settings: ContainerSettings
    runs: list[str] = field(default_factory=list)
    builds: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=lambda: ["img-a", "img-b"])
    listed: list[str] = field(default_factory=list)
    removed_images: list[str] = field(default_factory=list)

    async def run(self, spec: Any) -> Started:
        self.runs.append(spec.name)
        return Started(
            id=f"id-{len(self.runs)}", name=spec.name, network="n", ports=dict(spec.ports)
        )

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        return None

    async def remove(self, ref: str) -> None:
        self.removed.append(ref)

    async def list_ours(self) -> list[dict[str, Any]]:
        return []

    async def image_pull(self, ref: str) -> None:
        return None

    async def image_build(self, context: Any, tag: str, dockerfile: str = "Dockerfile") -> None:
        self.builds.append(tag)

    async def images_of(self, reference: str) -> list[str]:
        self.listed.append(reference)
        return list(self.images)

    async def image_remove(self, image_id: str) -> None:
        self.removed_images.append(image_id)


def make_runtime(tmp_path: Any, answer: httpx.Response | None = None) -> tuple[Runtime, FakeDriver]:
    settings = ContainerSettings.model_validate({"cloud_run_containers": True})
    driver = FakeDriver(settings=settings)

    def handle(request: httpx.Request) -> httpx.Response:
        return answer or httpx.Response(200, content=request.content)

    runtime = Runtime(
        driver,  # type: ignore[arg-type]
        SETTINGS,
        str(tmp_path),
        clock=lambda: 0.0,
        sleep=lambda _s: _noop(),
        transport=httpx.MockTransport(handle),
    )
    return runtime, driver


async def _noop() -> None:
    return None


def target_for(code: bytes, reserved: int | None = None) -> Target:
    sha = code_files.decode(base64.b64encode(code).decode("ascii"), 50).sha256
    config = new_config(base_params(), SETTINGS)
    return Target(
        name="f",
        version="$LATEST",
        region=REGION,
        config=config,
        sha256=sha,
        code=code,
        image_uri=None,
        reserved=reserved,
        files_key=code_files.folder_key("f", sha),
        box_key=box_key("f", sha, config),
    )


async def test_invoke_echoes_the_payload_through_a_box(tmp_path: Any) -> None:
    runtime, driver = make_runtime(tmp_path)
    outcome = await runtime.invoke(target_for(zip_of({"h.py": b"x"})), b'{"a": 1}', 3)
    assert outcome.payload == b'{"a": 1}'
    assert outcome.function_error is None
    assert len(driver.builds) == 1
    assert len(driver.runs) == 1


async def test_a_failing_box_answer_is_a_function_error(tmp_path: Any) -> None:
    runtime, _ = make_runtime(tmp_path, httpx.Response(500, content=b'{"errorMessage": "boom"}'))
    outcome = await runtime.invoke(target_for(zip_of({"h.py": b"x"})), b"{}", 3)
    assert outcome.function_error == "Unhandled"


async def test_reserved_zero_refuses_every_call(tmp_path: Any) -> None:
    runtime, _ = make_runtime(tmp_path)
    with pytest.raises(Refused) as caught:
        await runtime.invoke(target_for(zip_of({"h.py": b"x"}), reserved=0), b"{}", 3)
    assert caught.value.code == "TooManyRequestsException"


async def test_a_box_that_cannot_start_is_a_container_error(tmp_path: Any) -> None:
    runtime, driver = make_runtime(tmp_path)

    async def refuse(spec: Any) -> Started:
        raise ContainerError(
            "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."
        )

    driver.run = refuse  # type: ignore[method-assign]
    with pytest.raises(ContainerError):
        await runtime.invoke(target_for(zip_of({"h.py": b"x"})), b"{}", 3)


def test_unpack_refuses_a_file_larger_than_its_header_says(tmp_path: Any) -> None:
    # A header that declares fewer bytes than the file holds is a lie: the zip is refused, not
    # written past the sum.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.txt", b"x" * 100)
    archive, files = code_files.open_zip(buf.getvalue(), 10)
    files[0][0].file_size = 10
    with pytest.raises(Refused):
        code_files.unpack(archive, files, tmp_path)


def test_the_default_settings_keep_the_functions_off() -> None:
    use_settings(None)
    assert compute_settings().functions_enabled is False


async def test_a_deleted_function_loses_the_images_built_for_it(tmp_path: Any) -> None:
    runtime, driver = make_runtime(tmp_path)
    prefix = code_files.image_prefix("fn")
    runtime._built.update({f"{prefix}:abc", "other:1"})
    await runtime.remove_images("fn")
    assert driver.listed == [prefix]
    assert driver.removed_images == ["img-a", "img-b"]
    assert runtime._built == {"other:1"}


async def test_remove_images_leaves_the_images_alone_with_the_containers_off(tmp_path: Any) -> None:
    runtime, driver = make_runtime(tmp_path)
    driver.settings = ContainerSettings.model_validate({"cloud_run_containers": False})
    await runtime.remove_images("fn")
    assert driver.listed == []
    assert driver.removed_images == []


async def test_a_new_box_is_retried_when_its_runtime_is_not_up_yet(tmp_path: Any) -> None:
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadError("the runtime is not listening yet", request=request)
        return httpx.Response(200, content=b"ok")

    runtime, _ = make_runtime(tmp_path)
    runtime._http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    box = Box(ref="r", name="n", port=1, key="k", busy=True, used=0.0)
    out = await runtime._post(box, b"{}", 5)
    assert out.payload == b"ok"
    assert len(calls) == 2
    assert box.served


async def test_a_box_that_has_answered_is_not_retried_on_a_reset(tmp_path: Any) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("the connection was reset", request=request)

    runtime, _ = make_runtime(tmp_path)
    runtime._http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    box = Box(ref="r", name="n", port=1, key="k", busy=True, used=0.0, served=True)
    with pytest.raises(httpx.ReadError):
        await runtime._post(box, b"{}", 5)


async def test_a_box_starts_with_the_handler_as_its_command(tmp_path: Any) -> None:
    """The base image's entry point takes the handler name as its first word."""
    runtime, _ = make_runtime(tmp_path)
    spec = runtime._spec("box", "img", target_for(b"code"), {}, 20000)
    assert spec.command == ("app.handler",)


def test_get_runtime_is_the_set_runtime_or_a_refusal(tmp_path: Any) -> None:
    runtime, _ = make_runtime(tmp_path)
    set_runtime(runtime)
    try:
        assert get_runtime() is runtime
    finally:
        set_runtime(None)
    with pytest.raises(Refused):
        get_runtime()
