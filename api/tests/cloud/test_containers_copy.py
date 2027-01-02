"""Copies into and out of a container and a volume, through the fake socket. The files folder is a
pytest temp folder."""

import tarfile
from io import BytesIO
from pathlib import Path

import pytest

from app.cloud.containers import ContainerError, ContainerRefused, ContainerSpec
from app.cloud.containers.client import OFF
from app.cloud.containers.copy_ops import MISSING_FOLDER, MISSING_PATH
from app.cloud.containers.copying import (
    BAD_COPY,
    LINK,
    MIB,
    NOT_IN_FILES,
    OUTSIDE,
    PART_IS_FILE,
    SPECIAL,
    WRITE_FAILED,
)
from app.cloud.containers.driver import NO_IMAGE, NO_VOLUME, NOT_OURS_VOLUME
from app.cloud.containers.spec import LABEL_DISK

from .containers_support import FakeDocker, driver, make_tar

IMAGE = "alpine:3.20"


def spec(name: str = "box", **kw: object) -> ContainerSpec:
    fields: dict = {
        "name": name,
        "image": IMAGE,
        "memory_mb": 256,
        "cpus": 0.5,
        "pids": 64,
        "disk_mb": 512,
    }
    fields.update(kw)
    return ContainerSpec(**fields)


@pytest.fixture
def fake() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
def files(tmp_path: Path) -> Path:
    root = tmp_path / "files"
    root.mkdir()
    return root


def tar_names(data: bytes) -> list[str]:
    with tarfile.open(fileobj=BytesIO(data), mode="r:") as tar:
        return [m.name for m in tar.getmembers()]


def sent_tar(fake: FakeDocker) -> tarfile.TarFile:
    return tarfile.open(fileobj=BytesIO(fake.sent["archive_put"]), mode="r:")


async def test_copy_in_puts_one_file_under_its_new_name(fake: FakeDocker, files: Path) -> None:
    (files / "report.txt").write_bytes(b"hello")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    await d.copy_in(started.id, "report.txt", "/data/renamed.txt")
    assert fake.sent["archive_put_path"] == b"/data"
    with sent_tar(fake) as tar:
        assert tar.getnames() == ["renamed.txt"]
        member = tar.getmember("renamed.txt")
        assert (member.uid, member.gid) == (65532, 65532)
        content = tar.extractfile(member)
        assert content is not None
        assert content.read() == b"hello"


async def test_copy_in_to_the_root_puts_at_root(fake: FakeDocker, files: Path) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    await d.copy_in(started.id, "a.txt", "/a.txt")
    assert fake.sent["archive_put_path"] == b"/"


async def test_copy_in_a_folder_keeps_its_tree(fake: FakeDocker, files: Path) -> None:
    (files / "app" / "sub").mkdir(parents=True)
    (files / "app" / "a.txt").write_bytes(b"A")
    (files / "app" / "sub" / "b.txt").write_bytes(b"B")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    await d.copy_in(started.id, "app", "/opt/app")
    assert sorted(tar_names(fake.sent["archive_put"])) == [
        "app",
        "app/a.txt",
        "app/sub",
        "app/sub/b.txt",
    ]


async def test_copy_in_to_a_container_with_a_user_by_name_is_owned_by_root(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec(user="app"))
    await d.copy_in(started.id, "a.txt", "/data/a.txt")
    with sent_tar(fake) as tar:
        assert (tar.getmember("a.txt").uid, tar.getmember("a.txt").gid) == (0, 0)


async def test_copy_in_needs_the_files_folder_set(fake: FakeDocker) -> None:
    started = await driver(fake).run(spec())
    fake.calls.clear()
    with pytest.raises(ContainerRefused, match="CONTAINER_FILES_DIR"):
        await driver(fake).copy_in(started.id, "a.txt", "/data/a.txt")
    assert fake.calls == []


async def test_copy_in_refuses_paths_outside_the_files_folder(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    for bad in ("/etc/passwd", "../secret", "a/../../x", "."):
        with pytest.raises(ContainerRefused) as caught:
            await d.copy_in(started.id, bad, "/data/x")
        assert caught.value.message == OUTSIDE
    assert ("PUT", f"/containers/{started.id}/archive") not in fake.calls


async def test_copy_in_a_missing_source_is_a_plain_sentence(fake: FakeDocker, files: Path) -> None:
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError) as caught:
        await d.copy_in(started.id, "nothing.txt", "/data/x")
    assert caught.value.message == NOT_IN_FILES


async def test_copy_in_refuses_a_link_in_the_source_path(
    fake: FakeDocker, files: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"s")
    (files / "link.txt").symlink_to(secret)
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerRefused) as caught:
        await d.copy_in(started.id, "link.txt", "/data/x")
    assert caught.value.message == LINK
    assert "archive_put" not in fake.sent


async def test_copy_in_refuses_a_link_inside_a_folder(
    fake: FakeDocker, files: Path, tmp_path: Path
) -> None:
    (tmp_path / "outside.txt").write_bytes(b"o")
    (files / "dir").mkdir()
    (files / "dir" / "inner").symlink_to(tmp_path / "outside.txt")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError) as caught:
        await d.copy_in(started.id, "dir", "/data/dir")
    assert caught.value.message == SPECIAL
    assert "archive_put" not in fake.sent


async def test_copy_in_over_the_size_cap_is_refused_before_sending(
    fake: FakeDocker, files: Path
) -> None:
    (files / "big.bin").write_bytes(b"x" * (MIB + 1))
    d = driver(fake, container_files_dir=str(files), container_max_copy_mb=1)
    started = await d.run(spec())
    with pytest.raises(ContainerRefused, match="larger than 1 MB"):
        await d.copy_in(started.id, "big.bin", "/data/big.bin")
    assert "archive_put" not in fake.sent


async def test_copy_in_to_a_folder_that_is_not_there_is_a_plain_sentence(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    fake.fail["archive"] = (404, "No such container:path")
    with pytest.raises(ContainerError) as caught:
        await d.copy_in(started.id, "a.txt", "/nope/a.txt")
    assert caught.value.message == MISSING_FOLDER


async def test_copy_in_refuses_bad_and_system_destinations(fake: FakeDocker, files: Path) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="absolute path"):
        await d.copy_in(started.id, "a.txt", "relative/a.txt")
    with pytest.raises(ContainerError, match="absolute path"):
        await d.copy_in(started.id, "a.txt", "/data/../a.txt")
    with pytest.raises(ContainerRefused, match="system folder"):
        await d.copy_in(started.id, "a.txt", "/proc/a.txt")
    assert "archive_put" not in fake.sent


async def test_copy_in_to_a_container_not_ours_is_refused(fake: FakeDocker, files: Path) -> None:
    (files / "a.txt").write_bytes(b"x")
    cid = fake.add_container("mine", {}, running=True)
    with pytest.raises(ContainerRefused, match="not made by this app"):
        await driver(fake, container_files_dir=str(files)).copy_in(cid, "a.txt", "/data/a.txt")
    assert "archive_put" not in fake.sent


async def test_copy_out_writes_the_file_under_the_new_name(fake: FakeDocker, files: Path) -> None:
    fake.archive_out = make_tar([("report.txt", "file", b"out")])
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    await d.copy_out(started.id, "/data/report.txt", "saved/report.txt")
    assert fake.sent["archive_get_path"] == b"/data/report.txt"
    assert (files / "saved" / "report.txt").read_bytes() == b"out"


async def test_copy_out_a_folder_keeps_its_tree(fake: FakeDocker, files: Path) -> None:
    fake.archive_out = make_tar(
        [
            ("app", "dir", b""),
            ("app/a.txt", "file", b"A"),
            ("app/sub", "dir", b""),
            ("app/sub/b.txt", "file", b"B"),
        ]
    )
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    await d.copy_out(started.id, "/opt/app", "copied")
    assert (files / "copied" / "a.txt").read_bytes() == b"A"
    assert (files / "copied" / "sub" / "b.txt").read_bytes() == b"B"


async def test_copy_out_never_overwrites_an_existing_name(fake: FakeDocker, files: Path) -> None:
    (files / "keep.txt").write_bytes(b"mine")
    fake.archive_out = make_tar([("x.txt", "file", b"new")])
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="already has that name"):
        await d.copy_out(started.id, "/data/x.txt", "keep.txt")
    assert (files / "keep.txt").read_bytes() == b"mine"
    assert "archive_get_path" not in fake.sent


async def test_copy_out_refuses_a_file_in_the_way_of_a_folder(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a").write_bytes(b"file")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError) as caught:
        await d.copy_out(started.id, "/data/x.txt", "a/b.txt")
    assert caught.value.message == PART_IS_FILE


async def test_copy_out_refuses_a_link_in_the_destination_path(
    fake: FakeDocker, files: Path, tmp_path: Path
) -> None:
    (files / "out").symlink_to(tmp_path)
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerRefused) as caught:
        await d.copy_out(started.id, "/data/x.txt", "out/x.txt")
    assert caught.value.message == LINK
    assert not (tmp_path / "x.txt").exists()


async def test_copy_out_refuses_links_and_special_files_and_writes_nothing(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    for kind in ("symlink", "hardlink", "fifo"):
        fake.archive_out = make_tar([("top", "dir", b""), ("top/bad", kind, b"")])
        started = await d.run(spec(f"box-{kind}"))
        with pytest.raises(ContainerError) as caught:
            await d.copy_out(started.id, "/data/top", f"got-{kind}")
        assert caught.value.message == SPECIAL
        assert not (files / f"got-{kind}").exists()


async def test_copy_out_refuses_names_that_climb_or_are_absolute(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    for bad in ("../escape.txt", "/etc/escape.txt"):
        fake.archive_out = make_tar([("top", "dir", b""), (bad, "file", b"x")])
        with pytest.raises(ContainerError) as caught:
            await d.copy_out(started.id, "/data/top", "got")
        assert caught.value.message == SPECIAL
    assert not (files / "got").exists()


async def test_copy_out_of_bytes_that_are_not_a_tar_is_a_plain_sentence(
    fake: FakeDocker, files: Path
) -> None:
    fake.archive_out = b"this is not a tar"
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError) as caught:
        await d.copy_out(started.id, "/data/x.txt", "x.txt")
    assert caught.value.message == BAD_COPY


async def test_copy_out_that_cannot_be_written_is_undone(fake: FakeDocker, files: Path) -> None:
    fake.archive_out = make_tar([("dup.txt", "file", b"1"), ("dup.txt", "file", b"2")])
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError) as caught:
        await d.copy_out(started.id, "/data/dup.txt", "out.txt")
    assert caught.value.message == WRITE_FAILED
    assert not (files / "out.txt").exists()


async def test_copy_out_of_a_folder_that_cannot_be_written_is_undone(
    fake: FakeDocker, files: Path
) -> None:
    fake.archive_out = make_tar(
        [("top", "dir", b""), ("top/f.txt", "file", b"1"), ("top/f.txt", "file", b"2")]
    )
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="nothing was kept"):
        await d.copy_out(started.id, "/data/top", "tree")
    assert not (files / "tree").exists()


async def test_copy_out_over_the_size_cap_is_refused(fake: FakeDocker, files: Path) -> None:
    fake.archive_out = b"x" * (MIB + 1)
    d = driver(fake, container_files_dir=str(files), container_max_copy_mb=1)
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="larger than 1 MB"):
        await d.copy_out(started.id, "/data/x.txt", "x.txt")
    assert not (files / "x.txt").exists()


async def test_copy_out_of_a_missing_path_is_a_plain_sentence(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError) as caught:
        await d.copy_out(started.id, "/data/none.txt", "none.txt")
    assert caught.value.message == MISSING_PATH


async def test_copy_out_of_a_system_folder_is_refused(fake: FakeDocker, files: Path) -> None:
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerRefused, match="system folder"):
        await d.copy_out(started.id, "/sys/kernel", "k")


async def test_copy_out_refuses_an_empty_or_climbing_destination(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="relative path"):
        await d.copy_out(started.id, "/data/x.txt", "")
    with pytest.raises(ContainerRefused, match="outside"):
        await d.copy_out(started.id, "/data/x.txt", "../up.txt")


async def test_volume_copy_in_makes_a_helper_that_mounts_the_volume_then_removes_it(
    fake: FakeDocker, files: Path
) -> None:
    (files / "report.txt").write_bytes(b"hello")
    d = driver(fake, container_files_dir=str(files))
    await d.volume_create("data", 64)
    await d.volume_copy_in("data", "report.txt", "reports/2027.txt", IMAGE)
    assert fake.sent["archive_put_path"] == b"/volume"
    assert fake.sent["archive_put_mounts"] == b"ourcloud-data"
    assert sorted(tar_names(fake.sent["archive_put"])) == ["reports", "reports/2027.txt"]
    assert fake.containers == {}
    assert fake.networks == {}
    assert "ourcloud-data" in fake.volumes


async def test_volume_copy_in_to_the_root_needs_a_file_name(fake: FakeDocker, files: Path) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    await d.volume_create("data", 64)
    with pytest.raises(ContainerError, match="relative"):
        await d.volume_copy_in("data", "a.txt", "", IMAGE)
    assert fake.containers == {}


async def test_volume_copy_in_refuses_bad_volume_paths_before_anything(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    for bad in ("../x", "/x", "a//b", "a/./b", "a/"):
        with pytest.raises(ContainerError, match="relative"):
            await d.volume_copy_in("data", "a.txt", bad, IMAGE)
    assert fake.calls == []


async def test_volume_copy_in_is_refused_when_the_copy_is_bigger_than_the_volume(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    with pytest.raises(ContainerRefused, match="volume's size of 1 MB"):
        d._check_volume_size({"Labels": {LABEL_DISK: "1"}}, 2 * MIB)
    d._check_volume_size({"Labels": {LABEL_DISK: "1"}}, MIB)
    d._check_volume_size({}, 0)


async def test_volume_copy_in_with_a_missing_image_leaves_nothing(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    await d.volume_create("data", 64)
    with pytest.raises(ContainerError) as caught:
        await d.volume_copy_in("data", "a.txt", "a.txt", "nope:1")
    assert caught.value.message == NO_IMAGE
    assert fake.containers == {}
    assert fake.networks == {}


async def test_volume_copy_in_removes_the_helper_even_when_the_copy_fails(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a.txt").write_bytes(b"x")
    d = driver(fake, container_files_dir=str(files))
    await d.volume_create("data", 64)
    fake.fail["archive"] = (500, "disk full")
    with pytest.raises(ContainerError, match="copy the files into the volume"):
        await d.volume_copy_in("data", "a.txt", "a.txt", IMAGE)
    assert fake.containers == {}
    assert fake.networks == {}


async def test_volume_copy_in_a_volume_not_ours_or_missing_is_refused(
    fake: FakeDocker, files: Path
) -> None:
    (files / "a.txt").write_bytes(b"x")
    fake.volumes["ourcloud-theirs"] = {}
    d = driver(fake, container_files_dir=str(files))
    with pytest.raises(ContainerRefused) as caught:
        await d.volume_copy_in("theirs", "a.txt", "a.txt", IMAGE)
    assert caught.value.message == NOT_OURS_VOLUME
    with pytest.raises(ContainerError) as missing:
        await d.volume_copy_in("gone", "a.txt", "a.txt", IMAGE)
    assert missing.value.message == NO_VOLUME
    assert fake.containers == {}


async def test_volume_copy_out_reads_through_the_helper(fake: FakeDocker, files: Path) -> None:
    fake.archive_out = make_tar([("2027.txt", "file", b"from the volume")])
    d = driver(fake, container_files_dir=str(files))
    await d.volume_create("data", 64)
    await d.volume_copy_out("data", "reports/2027.txt", "got.txt", IMAGE)
    assert fake.sent["archive_get_path"] == b"/volume/reports/2027.txt"
    assert (files / "got.txt").read_bytes() == b"from the volume"
    assert fake.containers == {}
    assert fake.networks == {}


async def test_volume_copy_out_of_a_missing_path_removes_the_helper(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    await d.volume_create("data", 64)
    with pytest.raises(ContainerError) as caught:
        await d.volume_copy_out("data", "none.txt", "none.txt", IMAGE)
    assert caught.value.message == MISSING_PATH
    assert fake.containers == {}


async def test_volume_copy_out_checks_its_inputs_before_sending(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, container_files_dir=str(files))
    with pytest.raises(ContainerError, match="relative"):
        await d.volume_copy_out("data", "", "x", IMAGE)
    with pytest.raises(ContainerError, match="letters, digits"):
        await d.volume_copy_out("bad name", "a", "x", IMAGE)
    with pytest.raises(ContainerError, match="image name"):
        await d.volume_copy_out("data", "a", "x", "bad image")
    assert fake.calls == []


async def test_volume_copy_out_refused_when_containers_are_off(
    fake: FakeDocker, files: Path
) -> None:
    with pytest.raises(ContainerRefused) as caught:
        await driver(
            fake, cloud_run_containers=False, container_files_dir=str(files)
        ).volume_copy_out("data", "a", "x", IMAGE)
    assert caught.value.message == OFF
    assert fake.calls == []


async def test_copy_in_and_out_are_refused_when_containers_are_off(
    fake: FakeDocker, files: Path
) -> None:
    d = driver(fake, cloud_run_containers=False, container_files_dir=str(files))
    with pytest.raises(ContainerRefused):
        await d.copy_in("ourcloud-x", "a", "/data/a")
    with pytest.raises(ContainerRefused):
        await d.copy_out("ourcloud-x", "/data/a", "a")
    with pytest.raises(ContainerRefused):
        await d.volume_copy_in("data", "a", "a", IMAGE)
    assert fake.calls == []
