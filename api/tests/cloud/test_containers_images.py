"""Pulls, loads and builds, and the build folder rules. The files folder is a pytest temp folder,
never a real one."""

import io
import os
import tarfile
from pathlib import Path

import pytest

from app.cloud.containers import ContainerError, ContainerRefused
from app.cloud.containers.client import OFF
from app.cloud.containers.context import archive, dockerfile_ok, inside_files_dir

from .containers_support import FakeDocker, driver, settings


@pytest.fixture
def fake() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
def files(tmp_path: Path) -> Path:
    root = tmp_path / "files"
    root.mkdir()
    return root


def _context(root: Path, name: str = "app") -> Path:
    ctx = root / name
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine:3.20\n")
    (ctx / "app.py").write_text("print('hi')\n")
    return ctx


async def test_pull_adds_the_image(fake: FakeDocker) -> None:
    await driver(fake).image_pull("redis:7")
    assert "redis:7" in fake.images


async def test_pull_of_a_digest_is_allowed(fake: FakeDocker) -> None:
    ref = "ghcr.io/org/app@sha256:" + "a" * 64
    await driver(fake).image_pull(ref)
    assert ref in fake.images


async def test_a_bad_pull_name_is_refused_before_sending(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError, match="not allowed"):
        await driver(fake).image_pull("-x")
    assert fake.calls == []


async def test_a_pull_error_in_the_stream_is_shown(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError, match="Could not pull the image: pull access denied"):
        await driver(fake).image_pull("missing:1")


async def test_off_refuses_pull_load_and_build_without_sending(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, cloud_run_containers=False, container_files_dir=str(files))
    for call in (
        d.image_pull("redis:7"),
        d.image_load(files / "a.tar"),
        d.image_build(files, "x:1"),
    ):
        with pytest.raises(ContainerRefused, match=OFF.split(":")[0]):
            await call
    assert fake.calls == []


async def test_load_streams_an_archive_from_the_files_folder(fake: FakeDocker, files: Path) -> None:
    (files / "img.tar").write_bytes(b"tar-bytes")
    await driver(fake, container_files_dir=str(files)).image_load(Path("img.tar"))
    assert fake.sent["load"] == b"tar-bytes"


async def test_load_streams_a_large_archive_in_pieces(fake: FakeDocker, files: Path) -> None:
    (files / "big.tar").write_bytes(b"x" * (1024 * 1024 + 5))
    await driver(fake, container_files_dir=str(files), container_max_upload_mb=2).image_load(
        files / "big.tar"
    )
    assert len(fake.sent["load"]) == 1024 * 1024 + 5


async def test_load_refuses_an_archive_over_the_cap(fake: FakeDocker, files: Path) -> None:
    (files / "big.tar").write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(ContainerError, match="larger than 1 MB"):
        await driver(fake, container_files_dir=str(files), container_max_upload_mb=1).image_load(
            files / "big.tar"
        )
    assert "load" not in fake.sent


async def test_load_error_in_the_stream_is_shown(fake: FakeDocker, files: Path) -> None:
    (files / "img.tar").write_bytes(b"x")
    fake.load_error = "not a tar"
    with pytest.raises(ContainerError, match="Could not load the image: not a tar"):
        await driver(fake, container_files_dir=str(files)).image_load(files / "img.tar")


async def test_load_refuses_a_path_outside_the_files_folder(
    fake: FakeDocker, files: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.tar"
    outside.write_bytes(b"x")
    with pytest.raises(ContainerRefused, match="outside the files folder"):
        await driver(fake, container_files_dir=str(files)).image_load(outside)


async def test_load_needs_a_file_not_a_folder(fake: FakeDocker, files: Path) -> None:
    with pytest.raises(ContainerError, match="not a file"):
        await driver(fake, container_files_dir=str(files)).image_load(Path("."))


async def test_load_and_build_are_off_without_a_files_folder(fake: FakeDocker) -> None:
    with pytest.raises(ContainerRefused, match="CONTAINER_FILES_DIR"):
        await driver(fake).image_load(Path("x.tar"))
    with pytest.raises(ContainerRefused, match="CONTAINER_FILES_DIR"):
        await driver(fake).image_build(Path("x"), "x:1")


async def test_build_sends_the_folder_as_a_tar(fake: FakeDocker, files: Path) -> None:
    _context(files)
    await driver(fake, container_files_dir=str(files)).image_build(Path("app"), "myapp:1")
    assert "myapp:1" in fake.images
    names = tarfile.open(fileobj=io.BytesIO(fake.sent["build"])).getnames()
    assert "Dockerfile" in names
    assert "app.py" in names


async def test_build_from_an_absolute_path(fake: FakeDocker, files: Path) -> None:
    ctx = _context(files)
    await driver(fake, container_files_dir=str(files)).image_build(ctx, "myapp:1")
    assert "myapp:1" in fake.images


async def test_build_error_in_the_stream_is_shown(fake: FakeDocker, files: Path) -> None:
    _context(files)
    fake.build_error = "step 2 failed"
    with pytest.raises(ContainerError, match="Could not build the image: step 2 failed"):
        await driver(fake, container_files_dir=str(files)).image_build(Path("app"), "myapp:1")


async def test_build_refuses_a_bad_tag(fake: FakeDocker, files: Path) -> None:
    _context(files)
    with pytest.raises(ContainerError, match="not allowed"):
        await driver(fake, container_files_dir=str(files)).image_build(Path("app"), "bad tag")
    assert fake.calls == []


async def test_build_refuses_a_folder_with_a_link(fake: FakeDocker, files: Path) -> None:
    ctx = _context(files)
    os.symlink(files / "app.py", ctx / "link.py")
    with pytest.raises(ContainerError, match="has a link"):
        await driver(fake, container_files_dir=str(files)).image_build(Path("app"), "myapp:1")
    assert fake.calls == []


async def test_build_refuses_a_folder_over_the_cap(fake: FakeDocker, files: Path) -> None:
    ctx = _context(files)
    (ctx / "big.bin").write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(ContainerError, match="larger than 1 MB"):
        await driver(fake, container_files_dir=str(files), container_max_build_mb=1).image_build(
            Path("app"), "myapp:1"
        )


async def test_build_needs_a_folder_not_a_file(fake: FakeDocker, files: Path) -> None:
    ctx = _context(files)
    with pytest.raises(ContainerError, match="not a folder"):
        await driver(fake, container_files_dir=str(files)).image_build(
            ctx / "Dockerfile", "myapp:1"
        )


async def test_build_refuses_a_path_outside_the_files_folder(
    fake: FakeDocker, files: Path, tmp_path: Path
) -> None:
    outside = _context(tmp_path, "elsewhere")
    with pytest.raises(ContainerRefused, match="outside the files folder"):
        await driver(fake, container_files_dir=str(files)).image_build(outside, "myapp:1")


async def test_build_needs_the_dockerfile_in_the_folder(fake: FakeDocker, files: Path) -> None:
    _context(files)
    with pytest.raises(ContainerError, match="Dockerfile is not in"):
        await driver(fake, container_files_dir=str(files)).image_build(
            Path("app"), "myapp:1", dockerfile="Other"
        )


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a system with named pipes")
async def test_build_refuses_a_special_file(fake: FakeDocker, files: Path) -> None:
    ctx = _context(files)
    os.mkfifo(ctx / "pipe")
    with pytest.raises(ContainerError, match="special file"):
        await driver(fake, container_files_dir=str(files)).image_build(Path("app"), "myapp:1")


def test_dockerfile_names() -> None:
    assert dockerfile_ok("Dockerfile")
    assert dockerfile_ok("docker/Dockerfile.prod")
    assert not dockerfile_ok("")
    assert not dockerfile_ok(".")
    assert not dockerfile_ok("/etc/Dockerfile")
    assert not dockerfile_ok("../Dockerfile")
    assert not dockerfile_ok("a" * 256)


def test_archive_is_the_same_every_time_and_owned_by_nobody(files: Path) -> None:
    ctx = _context(files)
    (ctx / "sub").mkdir()
    (ctx / "sub" / "x.txt").write_text("x")
    first = archive(ctx, "Dockerfile", 1024 * 1024)
    second = archive(ctx, "Dockerfile", 1024 * 1024)
    assert first == second
    members = tarfile.open(fileobj=io.BytesIO(first)).getmembers()
    assert {m.name for m in members} >= {"Dockerfile", "app.py", "sub", "sub/x.txt"}
    assert all(m.uid == 0 and m.gid == 0 and m.mtime == 0 for m in members)


def test_inside_files_dir_resolves_a_relative_path(files: Path) -> None:
    ctx = _context(files)
    resolved = inside_files_dir(
        Path("app"), settings(container_files_dir=str(files)), must_be_dir=True
    )
    assert resolved == ctx.resolve()


def test_a_dockerfile_outside_the_folder_is_refused_before_archiving(files: Path) -> None:
    ctx = _context(files)
    with pytest.raises(ContainerError) as caught:
        archive(ctx, "../Dockerfile", 1024 * 1024)
    assert "plain path" in caught.value.message
