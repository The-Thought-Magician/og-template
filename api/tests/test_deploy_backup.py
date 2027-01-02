"""deploy/backup/backup.sh, run with fake age, pg_dump, pg_restore, psql and docker on PATH.

The script is copied into a temporary folder first, so its .env and its copies never touch the
repository.
"""

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy" / "backup" / "backup.sh"
PASSWORD = "pw-not-in-argv-7731"

FAKE_AGE = r"""
import sys
args = sys.argv[1:]
if args[:1] == ["-r"]:
    sys.stdout.buffer.write(b"AGE-ENC\n" + sys.stdin.buffer.read())
elif args[:1] == ["-d"]:
    ident = args[args.index("-i") + 1]
    data = open(args[-1], "rb").read()
    if not data.startswith(b"AGE-ENC\n") or not ident.endswith("identity.txt"):
        sys.exit(1)
    sys.stdout.buffer.write(data[len(b"AGE-ENC\n"):])
else:
    sys.exit(2)
"""

FAKE_PG_DUMP = r"""
import sys
open(sys.argv[0] + ".calls", "a").write(" ".join(sys.argv[1:]) + "\n")
sys.stdout.write("DUMP-DATA")
"""

FAKE_PG_RESTORE = r"""
import sys
data = sys.stdin.buffer.read()
open(sys.argv[0] + ".calls", "a").write(" ".join(sys.argv[1:]) + f" read={len(data)}\n")
sys.exit(1 if b"BROKEN" in data else 0)
"""

FAKE_PSQL = r"""
import sys
args = sys.argv[1:]
query = args[args.index("-c") + 1] if "-c" in args else ""
open(sys.argv[0] + ".calls", "a").write(query + "\n")
if "from pg_database" in query:
    print("")
elif "information_schema" in query:
    print("3")
elif "alembic_version" in query:
    print("0001")
"""

FAKE_DOCKER = r"""
import io, json, os, sys, tarfile
args = sys.argv[1:]
open(sys.argv[0] + ".calls", "a").write(" ".join(args) + "\n")
if args[:2] == ["compose", "config"]:
    if "--format" in args:
        print(json.dumps({"volumes": {"data": {"name": "og-storage_data"}}}))
    else:
        print("rustfs/rustfs:test")
elif args[:1] == ["volume"]:
    sys.exit(0)
elif args[:1] == ["run"]:
    if os.environ.get("FAKE_RUN_FAILS"):
        sys.exit(3)
    command = args[-1]
    if command.startswith("tar cf"):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            body = b"file"
            info = tarfile.TarInfo("a.txt")
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        sys.stdout.buffer.write(buffer.getvalue())
    else:
        data = sys.stdin.buffer.read()
        open(sys.argv[0] + ".calls", "a").write(f"unpacked {len(data)}\n")
elif args[:2] == ["compose", "stop"] or args[:2] == ["compose", "start"]:
    sys.exit(0)
else:
    sys.exit(2)
"""


def _fake(bin_dir: Path, name: str, source: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!{sys.executable} -I\n{source}")
    path.chmod(0o755)


class Env(TypedDict):
    run: Callable[..., subprocess.CompletedProcess[str]]
    calls: Callable[[str], list[str]]
    out: Path
    tmp: Path
    identity: Path


@pytest.fixture
def env_of(tmp_path: Path) -> Env:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, source in [
        ("age", FAKE_AGE),
        ("pg_dump", FAKE_PG_DUMP),
        ("pg_restore", FAKE_PG_RESTORE),
        ("psql", FAKE_PSQL),
        ("docker", FAKE_DOCKER),
    ]:
        _fake(bin_dir, name, source)
    folder = tmp_path / "deploy" / "backup"
    folder.mkdir(parents=True)
    (tmp_path / "deploy" / "storage").mkdir()
    shutil.copy(SCRIPT, folder / "backup.sh")
    (folder / "backup.sh").chmod(0o755)
    identity = tmp_path / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-TEST\n")
    out = tmp_path / "out"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "BACKUP_DIR": str(out),
        "BACKUP_AGE_RECIPIENT": "age1testrecipient",
        "BACKUP_AGE_IDENTITY": str(identity),
        "PGDATABASE": "app",
        "PGPASSWORD": PASSWORD,
        "BACKUP_FILES": "yes",
    }

    def run(*args: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(folder / "backup.sh"), *args],
            env={**env, **(extra or {})},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(tool: str) -> list[str]:
        path = bin_dir / f"{tool}.calls"
        return path.read_text().splitlines() if path.exists() else []

    return {"run": run, "calls": calls, "out": out, "tmp": tmp_path, "identity": identity}


def _one(out: Path, prefix: str) -> Path:
    found = sorted(p for p in out.iterdir() if p.name.startswith(prefix) and p.suffix == ".age")
    assert len(found) == 1, found
    return found[0]


def test_save_writes_encrypted_copies_with_checksums(env_of: Env) -> None:
    result = env_of["run"]("save")
    assert result.returncode == 0, result.stderr
    db = _one(env_of["out"], "og-db-")
    files = _one(env_of["out"], "og-files-")
    assert db.read_bytes().startswith(b"AGE-ENC\n")
    assert b"DUMP-DATA" in db.read_bytes()
    assert db.with_name(db.name + ".sha256").exists()
    assert files.with_name(files.name + ".sha256").exists()
    assert not list(env_of["out"].glob("*.part"))


def test_the_password_is_never_in_a_command_line(env_of: Env) -> None:
    env_of["run"]("save")
    for tool in ("pg_dump", "docker"):
        assert all(PASSWORD not in line for line in env_of["calls"](tool))


def test_save_refuses_without_a_public_key_and_writes_nothing(env_of: Env) -> None:
    result = env_of["run"]("save", extra={"BACKUP_AGE_RECIPIENT": ""})
    assert result.returncode != 0
    assert "BACKUP_AGE_RECIPIENT" in result.stderr
    assert not env_of["out"].exists() or not any(env_of["out"].iterdir())


def test_files_are_started_again_when_the_copy_fails(env_of: Env) -> None:
    result = env_of["run"]("save", extra={"FAKE_RUN_FAILS": "1"})
    assert result.returncode != 0
    docker = env_of["calls"]("docker")
    assert "compose stop rustfs" in docker
    assert docker[-1] == "compose start rustfs"


def test_files_copy_can_be_skipped(env_of: Env) -> None:
    result = env_of["run"]("save", extra={"BACKUP_FILES": "no"})
    assert result.returncode == 0, result.stderr
    assert not list(env_of["out"].glob("og-files-*"))
    assert not any("compose stop" in line for line in env_of["calls"]("docker"))


def test_old_copies_are_removed_and_other_files_are_kept(env_of: Env) -> None:
    out = env_of["out"]
    out.mkdir(parents=True)
    old = out / "og-db-20200101T000000Z.dump.age"
    old.write_bytes(b"x")
    keep = out / "notes.txt"
    keep.write_text("mine")
    month_ago = time.time() - 40 * 86400
    os.utime(old, (month_ago, month_ago))
    os.utime(keep, (month_ago, month_ago))
    env_of["run"]("save", extra={"BACKUP_FILES": "no"})
    assert not old.exists()
    assert keep.exists()


def test_check_restores_into_a_scratch_database_and_drops_it(env_of: Env) -> None:
    assert env_of["run"]("save").returncode == 0
    result = env_of["run"]("check")
    assert result.returncode == 0, result.stderr
    assert "Database copy restores: 3 tables" in result.stdout
    assert "Files copy reads: 1 entries" in result.stdout
    psql = env_of["calls"]("psql")
    assert "create database og_restore_check" in psql
    assert "drop database if exists og_restore_check" in psql
    assert any("read=" in line for line in env_of["calls"]("pg_restore"))


def test_check_refuses_a_copy_that_changed(env_of: Env) -> None:
    assert env_of["run"]("save").returncode == 0
    db = _one(env_of["out"], "og-db-")
    db.write_bytes(db.read_bytes() + b"tampered")
    result = env_of["run"]("check")
    assert result.returncode != 0
    assert "does not match its checksum" in result.stderr
    assert not env_of["calls"]("pg_restore")


def test_check_refuses_a_copy_with_no_checksum(env_of: Env) -> None:
    assert env_of["run"]("save", extra={"BACKUP_FILES": "no"}).returncode == 0
    for sha in env_of["out"].glob("*.sha256"):
        sha.unlink()
    result = env_of["run"]("check")
    assert result.returncode != 0
    assert "no .sha256 file" in result.stderr


def test_restore_db_needs_yes(env_of: Env) -> None:
    assert env_of["run"]("save", extra={"BACKUP_FILES": "no"}).returncode == 0
    db = _one(env_of["out"], "og-db-")
    result = env_of["run"]("restore-db", str(db))
    assert result.returncode != 0
    assert "usage: backup.sh restore-db FILE --yes" in result.stderr
    assert not env_of["calls"]("pg_restore")
    result = env_of["run"]("restore-db", str(db), "no")
    assert result.returncode != 0
    assert "run it again with --yes" in result.stderr
    assert not env_of["calls"]("pg_restore")


def test_restore_db_with_yes_replaces_the_database(env_of: Env) -> None:
    assert env_of["run"]("save", extra={"BACKUP_FILES": "no"}).returncode == 0
    db = _one(env_of["out"], "og-db-")
    result = env_of["run"]("restore-db", str(db), "--yes")
    assert result.returncode == 0, result.stderr
    assert any("--clean" in line and "-d app" in line for line in env_of["calls"]("pg_restore"))


def test_restore_files_stops_rustfs_and_starts_it_again(env_of: Env) -> None:
    assert env_of["run"]("save").returncode == 0
    files = _one(env_of["out"], "og-files-")
    result = env_of["run"]("restore-files", str(files), "--yes")
    assert result.returncode == 0, result.stderr
    docker = env_of["calls"]("docker")
    assert "compose stop rustfs" in docker
    assert docker[-1] == "compose start rustfs"
    assert any(line.startswith("unpacked ") for line in docker)


def test_unknown_command_and_missing_identity_are_refused(env_of: Env) -> None:
    assert env_of["run"]("nope").returncode != 0
    assert env_of["run"]("save", extra={"BACKUP_FILES": "no"}).returncode == 0
    result = env_of["run"]("check", extra={"BACKUP_FILES": "no", "BACKUP_AGE_IDENTITY": ""})
    assert result.returncode != 0
    assert "BACKUP_AGE_IDENTITY" in result.stderr


def test_the_settings_file_next_to_the_script_is_read(env_of: Env) -> None:
    folder = env_of["tmp"] / "deploy" / "backup"
    (folder / ".env").write_text(f"BACKUP_FILES=no\nBACKUP_DIR={env_of['out']}\n")
    result = env_of["run"]("save", extra={"BACKUP_FILES": "yes"})
    assert result.returncode == 0, result.stderr
    assert not list(env_of["out"].glob("og-files-*"))
