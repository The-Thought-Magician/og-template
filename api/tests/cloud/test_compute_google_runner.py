"""Cloud Build runner: its pure parts (commands, variables, the source archive, timeouts, the log).
No database, no container."""

from __future__ import annotations

import gzip
import io
import tarfile
from types import SimpleNamespace
from typing import Any

import pytest

from app.cloud.compute import google_functions_runner as gr
from app.cloud.containers import ContainerError
from app.cloud.containers.settings_containers import ContainerSettings


def _tar(entries: dict[str, bytes], dirs: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in dirs:
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_seconds_reads_the_timeout_or_the_default() -> None:
    assert gr._seconds("600s") == 600
    assert gr._seconds("45") == 45
    assert gr._seconds("soon") == gr.DEFAULT_SECONDS
    assert gr._seconds("") == gr.DEFAULT_SECONDS


def test_step_argv_puts_the_entrypoint_first() -> None:
    assert gr.step_argv({"entrypoint": "sh", "args": ["-c", "echo"], "dir": ""}) == (
        "sh",
        "-c",
        "echo",
    )


def test_step_argv_runs_inside_the_folder() -> None:
    assert gr.step_argv({"entrypoint": "", "args": ["ls"], "dir": "src"}) == (
        "sh",
        "-c",
        'cd "$0" && exec "$@"',
        "/workspace/src",
        "ls",
    )


def test_step_argv_refuses_a_folder_with_no_words() -> None:
    with pytest.raises(ContainerError):
        gr.step_argv({"entrypoint": "", "args": [], "dir": "src"})


def test_step_argv_is_empty_for_the_image_default() -> None:
    assert gr.step_argv({"args": []}) == ()


def test_step_env_has_the_build_values_and_the_step_pairs() -> None:
    env = gr.step_env("b1", "p", "global", {"env": ["A=1", "B=x=y"]})
    assert env == {"BUILD_ID": "b1", "PROJECT_ID": "p", "LOCATION": "global", "A": "1", "B": "x=y"}


def test_step_env_refuses_a_pair_without_equals() -> None:
    with pytest.raises(ContainerError):
        gr.step_env("b", "p", "l", {"env": ["NOEQUALS"]})


def test_gunzip_reads_plain_and_zipped_archives() -> None:
    assert gr._gunzip(b"abc", 10) == b"abc"
    assert gr._gunzip(gzip.compress(b"abc"), 10) == b"abc"


def test_gunzip_stops_at_the_size_cap() -> None:
    with pytest.raises(ContainerError):
        gr._gunzip(b"x" * 100, 10)
    with pytest.raises(ContainerError):
        gr._gunzip(gzip.compress(b"x" * 100), 10)


def test_member_parts_refuses_absolute_and_parent_names() -> None:
    assert gr._member_parts("./a/b.txt") == ("a", "b.txt")
    for bad in ("/etc/x", "a/../b", "a\x00b"):
        with pytest.raises(ContainerError):
            gr._member_parts(bad)


def test_extract_writes_files_and_folders(tmp_path: Any) -> None:
    data = _tar({"./Dockerfile": b"FROM x", "src/main.py": b"print(1)"}, dirs=("src",))
    dest = tmp_path / "out"
    dest.mkdir()
    gr._extract(data, dest, 1000)
    assert (dest / "Dockerfile").read_bytes() == b"FROM x"
    assert (dest / "src" / "main.py").read_bytes() == b"print(1)"


def test_extract_never_writes_over_a_file(tmp_path: Any) -> None:
    dest = tmp_path / "out"
    dest.mkdir()
    gr._extract(_tar({"a.txt": b"1"}), dest, 1000)
    with pytest.raises(ContainerError):
        gr._extract(_tar({"a.txt": b"2"}), dest, 1000)


def test_extract_refuses_links_big_archives_and_bad_tars(tmp_path: Any) -> None:
    dest = tmp_path / "out"
    dest.mkdir()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    with pytest.raises(ContainerError):
        gr._extract(buf.getvalue(), dest, 1000)
    with pytest.raises(ContainerError):
        gr._extract(_tar({"big": b"x" * 50}), dest, 10)
    with pytest.raises(ContainerError):
        gr._extract(b"not a tar", dest, 100)


def test_unpack_tree_makes_the_folder_once(tmp_path: Any) -> None:
    # A source is a gzipped tar, as gcloud sends it. The cap is on the tar it unpacks to.
    settings = ContainerSettings(container_files_dir=str(tmp_path))
    source = gzip.compress(_tar({"a.txt": b"1"}))
    gr._unpack_tree(settings, "b1", source, 1 << 20)
    assert (tmp_path / "builds" / "b1" / "src" / "a.txt").read_bytes() == b"1"
    # The folder of a build is made once: a name that exists is refused.
    with pytest.raises(ContainerError):
        gr._unpack_tree(settings, "b1", source, 1 << 20)


def test_log_stops_growing_at_its_limit() -> None:
    log = gr._Log(limit=20)
    log.add("hello")
    log.add("x" * 30)
    assert log.truncated
    log.add("later")
    assert "later" not in log.text
    assert gr.SOURCE_TOO_BIG not in log.text


def test_the_runner_is_built_from_its_parts() -> None:
    fake: Any = SimpleNamespace()
    runner = gr.GoogleRunner(sessions=fake, driver=fake, settings=fake)
    assert runner._tasks == set()


@pytest.mark.parametrize("folder", ["/etc", "../outside", "src/../../up", "a\x00b"])
def test_step_argv_refuses_a_folder_outside_the_workspace(folder: str) -> None:
    with pytest.raises(ContainerError):
        gr.step_argv({"entrypoint": "ls", "args": [], "dir": folder})
