"""The copy rules on their own: paths, owners, tars made from the files folder, and what is written
from a tar."""

import os
import tarfile
from io import BytesIO
from pathlib import Path

import pytest

from app.cloud.containers import ContainerError, ContainerRefused
from app.cloud.containers.copying import (
    BAD_COPY,
    EXISTS,
    LINK,
    MIB,
    NOT_IN_FILES,
    OFF,
    OUTSIDE,
    PART_IS_FILE,
    SPECIAL,
    _drop,
    container_path,
    host_dest,
    host_source,
    owner_of,
    tar_host,
    too_big,
    unpack,
    volume_path,
)
from app.cloud.containers.settings_containers import ContainerSettings

from .containers_support import make_tar, off_settings


def settings_for(files: Path | None) -> ContainerSettings:
    return off_settings(cloud_run_containers=True, container_files_dir=str(files) if files else "")


@pytest.fixture
def files(tmp_path: Path) -> Path:
    root = tmp_path / "files"
    root.mkdir()
    return root


def names(data: bytes) -> list[str]:
    with tarfile.open(fileobj=BytesIO(data), mode="r:") as tar:
        return tar.getnames()


def test_the_files_folder_must_be_set() -> None:
    with pytest.raises(ContainerRefused) as caught:
        host_source("a", settings_for(None))
    assert caught.value.message == OFF
    with pytest.raises(ContainerRefused):
        host_dest("a", settings_for(None))


@pytest.mark.parametrize("path", ["/etc/passwd", "../up", "a/../../up", "."])
def test_paths_that_leave_the_files_folder_are_refused(files: Path, path: str) -> None:
    with pytest.raises(ContainerRefused) as caught:
        host_source(path, settings_for(files))
    assert caught.value.message == OUTSIDE


@pytest.mark.parametrize("path", ["", "a\x00b"])
def test_an_empty_or_nul_path_is_a_plain_sentence(files: Path, path: str) -> None:
    with pytest.raises(ContainerError, match="relative path"):
        host_dest(path, settings_for(files))


def test_a_long_path_is_refused(files: Path) -> None:
    with pytest.raises(ContainerError, match="1024 characters"):
        host_dest("a" * 1025, settings_for(files))


def test_a_missing_source_is_a_plain_sentence(files: Path) -> None:
    with pytest.raises(ContainerError) as caught:
        host_source("nothing", settings_for(files))
    assert caught.value.message == NOT_IN_FILES


def test_a_source_in_a_folder_is_found(files: Path) -> None:
    (files / "d").mkdir()
    (files / "d" / "f.txt").write_bytes(b"x")
    assert host_source("d/f.txt", settings_for(files)) == files / "d" / "f.txt"


def test_a_destination_may_have_new_folders(files: Path) -> None:
    assert host_dest("new/deeper/f.txt", settings_for(files)) == files / "new" / "deeper" / "f.txt"


def test_a_destination_that_exists_is_refused(files: Path) -> None:
    (files / "f.txt").write_bytes(b"x")
    with pytest.raises(ContainerError) as caught:
        host_dest("f.txt", settings_for(files))
    assert caught.value.message == EXISTS


def test_a_file_in_the_way_of_a_folder_is_refused(files: Path) -> None:
    (files / "a").write_bytes(b"x")
    with pytest.raises(ContainerError) as caught:
        host_dest("a/b/c.txt", settings_for(files))
    assert caught.value.message == PART_IS_FILE


def test_a_link_on_the_way_is_refused(files: Path, tmp_path: Path) -> None:
    (files / "ln").symlink_to(tmp_path)
    with pytest.raises(ContainerRefused) as caught:
        host_source("ln/x", settings_for(files))
    assert caught.value.message == LINK


@pytest.mark.parametrize(
    "path, message",
    [
        ("/data/x", None),
        ("/a/b/c.txt", None),
        ("/data/", None),
        ("", "absolute path"),
        ("relative", "absolute path"),
        ("/a//b", "absolute path"),
        ("/a/../b", "absolute path"),
        ("/a/./b", "absolute path"),
        ("/", "absolute path"),
        ("/a b", "absolute path"),
    ],
)
def test_container_paths(path: str, message: str | None) -> None:
    if message is None:
        assert container_path(path) == path.rstrip("/")
    else:
        with pytest.raises(ContainerError, match=message):
            container_path(path)


@pytest.mark.parametrize("path", ["/proc", "/proc/1", "/sys/x", "/dev/shm", "/run", "/var/run/x"])
def test_system_folders_in_the_container_are_refused(path: str) -> None:
    with pytest.raises(ContainerRefused, match="system folder"):
        container_path(path)


def test_a_folder_named_like_a_system_one_is_allowed() -> None:
    assert container_path("/var/running") == "/var/running"


@pytest.mark.parametrize("path", ["reports/2027.csv", "a", "a-b_c.d/e"])
def test_volume_paths_that_are_fine(path: str) -> None:
    assert volume_path(path) == path


@pytest.mark.parametrize(
    "path", ["", "/x", "a/", "a//b", "../x", "a/./b", "a b", "a/" + "/".join(["b"] * 40)]
)
def test_volume_paths_that_are_refused(path: str) -> None:
    with pytest.raises(ContainerError, match="relative"):
        volume_path(path)


@pytest.mark.parametrize(
    "user, owner",
    [
        ("65532:65532", (65532, 65532)),
        ("65532", (65532, 0)),
        ("app", (0, 0)),
        ("1:x", (0, 0)),
        ("", (0, 0)),
    ],
)
def test_owners_come_from_numbers_only(user: str, owner: tuple[int, int]) -> None:
    assert owner_of(user) == owner


def test_a_tar_of_a_file_inside_its_folders(files: Path) -> None:
    (files / "f.txt").write_bytes(b"abc")
    data, used = tar_host(files / "f.txt", "new.txt", ("x", "y"), (65532, 65532), MIB)
    assert names(data) == ["x", "x/y", "x/y/new.txt"]
    assert used == 3


def test_a_tar_is_the_same_for_the_same_folder(files: Path) -> None:
    (files / "d").mkdir()
    (files / "d" / "b.txt").write_bytes(b"b")
    (files / "d" / "a.txt").write_bytes(b"a")
    first, _ = tar_host(files / "d", "d", (), (0, 0), MIB)
    second, _ = tar_host(files / "d", "d", (), (0, 0), MIB)
    assert first == second
    assert names(first) == ["d", "d/a.txt", "d/b.txt"]


def test_a_tar_over_the_cap_is_refused(files: Path) -> None:
    (files / "f.bin").write_bytes(b"x" * 10)
    with pytest.raises(ContainerRefused) as caught:
        tar_host(files / "f.bin", "f.bin", (), (0, 0), 5)
    assert caught.value.message == too_big(5)


def test_a_fifo_in_a_folder_is_refused(files: Path) -> None:
    (files / "d").mkdir()
    os.mkfifo(files / "d" / "pipe")
    with pytest.raises(ContainerError) as caught:
        tar_host(files / "d", "d", (), (0, 0), MIB)
    assert caught.value.message == SPECIAL


def test_a_link_in_a_folder_is_refused(files: Path, tmp_path: Path) -> None:
    (files / "d").mkdir()
    (files / "d" / "ln").symlink_to(tmp_path)
    with pytest.raises(ContainerError) as caught:
        tar_host(files / "d", "d", (), (0, 0), MIB)
    assert caught.value.message == SPECIAL


def test_unpack_writes_a_folder_under_the_new_name(tmp_path: Path) -> None:
    data = make_tar(
        [
            ("app", "dir", b""),
            ("app/a.txt", "file", b"A"),
            ("app/sub", "dir", b""),
            ("app/sub/b.txt", "file", b"B"),
        ]
    )
    dest = tmp_path / "out" / "copy"
    assert unpack(data, dest) == 2
    assert (dest / "a.txt").read_bytes() == b"A"
    assert (dest / "sub" / "b.txt").read_bytes() == b"B"


def test_unpack_writes_a_single_file_as_the_new_name(tmp_path: Path) -> None:
    dest = tmp_path / "renamed.txt"
    assert unpack(make_tar([("orig.txt", "file", b"hi")]), dest) == 2
    assert dest.read_bytes() == b"hi"


def test_unpack_of_an_empty_copy_writes_nothing(tmp_path: Path) -> None:
    dest = tmp_path / "empty"
    assert unpack(make_tar([]), dest) == 0
    assert not dest.exists()


def test_unpack_refuses_bytes_that_are_not_a_tar(tmp_path: Path) -> None:
    with pytest.raises(ContainerError) as caught:
        unpack(b"junk", tmp_path / "x")
    assert caught.value.message == BAD_COPY


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_unpack_refuses_links_and_special_files(tmp_path: Path, kind: str) -> None:
    dest = tmp_path / "x"
    with pytest.raises(ContainerError) as caught:
        unpack(make_tar([("top", "dir", b""), ("top/z", kind, b"")]), dest)
    assert caught.value.message == SPECIAL
    assert not dest.exists()


def test_unpack_refuses_a_member_with_a_dot_dot(tmp_path: Path) -> None:
    dest = tmp_path / "x"
    with pytest.raises(ContainerError) as caught:
        unpack(make_tar([("top", "file", b"1"), ("../../escape", "file", b"2")]), dest)
    assert caught.value.message == SPECIAL
    assert not (tmp_path / "escape").exists()
    assert not dest.exists()


def test_unpack_refuses_an_absolute_member(tmp_path: Path) -> None:
    with pytest.raises(ContainerError) as caught:
        unpack(make_tar([("/etc/x", "file", b"2")]), tmp_path / "x")
    assert caught.value.message == SPECIAL


def test_unpack_refuses_a_member_with_no_name(tmp_path: Path) -> None:
    with pytest.raises(ContainerError) as caught:
        unpack(make_tar([(".", "dir", b"")]), tmp_path / "x")
    assert caught.value.message == SPECIAL


def test_a_copy_whose_first_header_is_damaged_is_a_plain_sentence(tmp_path: Path) -> None:
    data = bytearray(make_tar([("top", "dir", b""), ("top/a.txt", "file", b"x")]))
    data[148] ^= 0xFF  # the checksum of the first header
    with pytest.raises(ContainerError) as caught:
        unpack(bytes(data), tmp_path / "x")
    assert caught.value.message == BAD_COPY


def test_a_copy_that_cannot_be_listed_is_a_plain_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(self: tarfile.TarFile) -> list[tarfile.TarInfo]:
        raise tarfile.ReadError("bad")

    monkeypatch.setattr(tarfile.TarFile, "getmembers", unreadable)
    with pytest.raises(ContainerError) as caught:
        unpack(make_tar([("top", "dir", b"")]), tmp_path / "x")
    assert caught.value.message == BAD_COPY


def test_drop_removes_a_failed_copy_and_ignores_a_name_that_is_not_there(tmp_path: Path) -> None:
    made = tmp_path / "made"
    made.mkdir()
    (made / "f.txt").write_bytes(b"x")
    _drop(made)
    assert not made.exists()
    _drop(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()
