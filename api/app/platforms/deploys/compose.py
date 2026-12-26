"""Our own deploy: this repository as Docker images on this Linux machine. See docs/operations.md.

Each commit is built from `git archive`, so the images hold exactly that commit and no local file.
Migrations run first, while the old version still serves. A new version that is not healthy is
replaced by the one before. The database is never taken back, so a migration must work with the
version before it. One that drops, renames or changes something needs --one-way.
"""

import asyncio
import fcntl
import json
import os
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal, TypedDict

import httpx

from app.owner import Refused
from app.platforms import PlatformError, PlatformSettings, State, state_of
from app.platforms.deploys import Deployment

NAME = "Docker Compose"
FILES = "deploy/app"
MIGRATIONS = "api/migrations/versions"
ONE_WAY = re.compile(r"\bop\.(drop_\w+|alter_column|rename_table|execute|batch_alter_table)\b")

# The command, what to add to its environment, and a file for its input.
Run = Callable[[list[str], dict[str, str], Path | None], Awaitable[tuple[int, str]]]


class Settings(PlatformSettings):
    deploy_repository: str = ".."
    # What the containers get as their environment. Docker reads it, this program does not.
    deploy_env_file: str = ".env"
    deploy_project: str = "og-app"
    deploy_state: str = "~/.local/state/og-deploy/state.json"
    # The API's port is also built into the web app.
    deploy_api_port: int = 8000
    deploy_web_port: int = 3000
    deploy_worker: bool = False
    # Our own queue server beside the worker, see docs/jobs.md.
    deploy_cloud: bool = False
    deploy_timeout_seconds: int = 180
    # How long the containers must then stay up without a restart.
    deploy_settle_seconds: int = 10


class Entry(TypedDict):
    id: str
    sha: str
    state: Literal["success", "failed"]
    one_way: bool


def _absolute(path: str) -> Path:
    return Path(path).resolve()


STATES: dict[str, State] = {"pending": "pending", "success": "success", "failed": "failed"}


class Record(TypedDict):
    current: str | None
    history: list[Entry]


async def run(command: list[str], env: dict[str, str], stdin: Path | None) -> tuple[int, str]:
    source = stdin.open("rb") if stdin else None
    try:
        process = await asyncio.create_subprocess_exec(
            *command, env=os.environ | env, stdin=source, stdout=asyncio.subprocess.PIPE
        )
    except OSError as error:
        raise PlatformError(NAME, code=type(error).__name__) from None
    finally:
        if source:
            source.close()
    output, _ = await process.communicate()
    assert process.returncode is not None
    return process.returncode, output.decode(errors="replace")


@contextmanager
def locked(state: str) -> Iterator[Path]:
    path = Path(state).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("Another deploy is running.") from None
        yield path


@dataclass
class Compose:
    takes: ClassVar[Literal["commit", "image"]] = "commit"
    settings: Settings
    run: Run = run
    one_way: bool = False

    async def plan(self, ref: str) -> list[str]:
        sha = await self._sha(ref)
        state = self._read()
        added, one_way = await self._migrations(state["current"], state, sha)
        live = state["current"] or "nothing"
        back = f"{live} is started again" if state["current"] else "it is taken down"
        if one_way:
            back = "nothing is started again, because a migration cannot go back"
        return [
            f"Live now: {live}.",
            f"To deploy: {sha[:12]}, built from the commit on this machine.",
            f"New migrations: {', '.join(added) or 'none to compare'}.",
            "Migrations run first, while the live version serves.",
            f"If the new version is not healthy, {back}.",
        ]

    async def start(self, ref: str) -> Deployment:
        sha = await self._sha(ref)
        tag = sha[:12]
        with locked(self.settings.deploy_state) as path:
            state = self._read()
            previous = state["current"]
            _, one_way = await self._migrations(previous, state, sha)
            await self._build(sha, path.parent)
            entry = Entry(id=tag, sha=sha, state="failed", one_way=one_way)
            state["history"].append(entry)
            self._write(state)
            code, _ = await self._compose(
                tag, "--profile", "tools", "run", "--rm", "--no-deps", "migrate"
            )
            if code:
                raise Refused(
                    "The migrations failed, so nothing was switched."
                    f" Live: {previous or 'nothing'}."
                    " To go back to an older commit use rollback."
                )
            if await self._switch(tag):
                entry["state"] = "success"
                state["current"] = tag
                self._write(state)
                return Deployment(tag, "success")
            if one_way:
                state["current"] = tag
                self._write(state)
                raise Refused(
                    f"{tag} is not healthy and cannot go back after its migration. Fix it forward."
                )
            if not previous:
                await self._compose(tag, "down")
                raise Refused(f"{tag} is not healthy. Nothing was live before, so it is stopped.")
            raise Refused(await self._return(tag, previous))

    async def rollback(self, id: str) -> Deployment:
        with locked(self.settings.deploy_state):
            state = self._read()
            history = state["history"]
            good = [i for i, e in enumerate(history) if (e["id"], e["state"]) == (id, "success")]
            if not good:
                raise Refused(f"{id} never ran healthy here.")
            if any(entry["one_way"] for entry in history[good[-1] + 1 :]):
                raise Refused(f"A later migration cannot go back, so {id} cannot run again.")
            for service in ("api", "web"):
                code, _ = await self.run(
                    ["docker", "image", "inspect", self._image(service, id)], {}, None
                )
                if code:
                    raise Refused(f"The {service} image of {id} was removed. Deploy that commit.")
            previous = state["current"]
            if not await self._switch(id):
                assert previous
                raise Refused(await self._return(id, previous))
            state["current"] = id
            self._write(state)
            return Deployment(id, "success")

    async def state(self, id: str) -> Deployment:
        state = self._read()
        if id == state["current"]:
            return Deployment(id, "success" if await self._healthy(id) else "failed")
        found = [entry["state"] for entry in state["history"] if entry["id"] == id]
        # The file is ours, but it is only ever trusted to hold a state we know.
        return Deployment(id, state_of(STATES, found[-1] if found else ""))

    async def _return(self, tag: str, previous: str) -> str:
        if await self._switch(previous):
            return f"{tag} is not healthy, so it returned to {previous}."
        return f"{tag} is not healthy. Returning to {previous} failed too. Look at the containers."

    async def _switch(self, tag: str) -> bool:
        wait = str(self.settings.deploy_timeout_seconds)
        code, _ = await self._compose(
            tag, "up", "-d", "--remove-orphans", "--wait", "--wait-timeout", wait
        )
        if code:
            return False
        await asyncio.sleep(self.settings.deploy_settle_seconds)
        return await self._healthy(tag)

    async def _healthy(self, tag: str) -> bool:
        code, listed = await self._compose(tag, "ps", "-a", "--format", "json")
        services = [json.loads(line) for line in listed.splitlines()]
        up = all(s["State"] == "running" and s["Health"] in ("", "healthy") for s in services)
        if code or not services or not up:
            return False
        _, ids = await self._compose(tag, "ps", "-q")
        command = ["docker", "inspect", "--format", "{{.RestartCount}}", *ids.split()]
        code, restarts = await self.run(command, {}, None)
        return not code and set(restarts.split()) == {"0"}

    def _image(self, service: str, tag: str) -> str:
        return f"{self.settings.deploy_project}-{service}:{tag}"

    async def _compose(self, tag: str, *arguments: str) -> tuple[int, str]:
        settings = self.settings
        files = _absolute(settings.deploy_repository) / FILES
        command = ["docker", "compose", "-p", settings.deploy_project]
        command += ["-f", str(files / "compose.yaml")]
        if settings.deploy_cloud:
            command += ["-f", str(files / "cloud.yaml")]
        if settings.deploy_worker or settings.deploy_cloud:
            command += ["--profile", "worker"]
        env = {
            "API_IMAGE": self._image("api", tag),
            "WEB_IMAGE": self._image("web", tag),
            "API_PORT": str(settings.deploy_api_port),
            "WEB_PORT": str(settings.deploy_web_port),
            "APP_ENV_FILE": str(_absolute(settings.deploy_env_file)),
        }
        return await self.run([*command, *arguments], env, None)

    async def _git(self, *arguments: str) -> tuple[int, str]:
        return await self.run(["git", "-C", self.settings.deploy_repository, *arguments], {}, None)

    async def _sha(self, ref: str) -> str:
        code, found = await self._git(
            "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
        )
        if code:
            raise Refused(f"There is no commit {ref!r} in this repository.")
        return found.strip()

    async def _migrations(
        self, previous: str | None, state: Record, sha: str
    ) -> tuple[list[str], bool]:
        """The migrations the live version does not have, and whether one cannot go back."""
        if not previous:
            return [], False
        old = next(e["sha"] for e in reversed(state["history"]) if e["id"] == previous)
        code, listed = await self._git(
            "diff", "--name-only", "--diff-filter=A", old, sha, "--", MIGRATIONS
        )
        if code:
            raise Refused(f"{sha[:12]} cannot be compared with the live version.")
        one_way = False
        for name in listed.split():
            code, text = await self._git("show", f"{sha}:{name}")
            upgrade = text.partition("def upgrade")[2].partition("def downgrade")[0]
            one_way = one_way or bool(code) or bool(ONE_WAY.search(upgrade))
        if one_way and not self.one_way:
            raise Refused(
                "A new migration drops, renames or changes something, so the live version may not"
                " work after it and there is no way back. Add --one-way to deploy it."
            )
        return listed.split(), one_way

    async def _build(self, sha: str, folder: Path) -> None:
        source = folder / "source.tar"
        code, _ = await self._git("archive", "--format=tar", f"--output={source}", sha)
        if code:
            raise Refused(f"The commit {sha[:12]} cannot be read.")
        try:
            for service in ("api", "web"):
                command = ["docker", "build", "-t", self._image(service, sha[:12])]
                command += ["-f", f"{FILES}/{service}.Dockerfile"]
                command += ["--build-arg", f"API_PORT={self.settings.deploy_api_port}", "-"]
                code, _ = await self.run(command, {}, source)
                if code:
                    raise Refused(f"The {service} image did not build. Nothing was changed.")
        finally:
            source.unlink(missing_ok=True)

    def _read(self) -> Record:
        path = Path(self.settings.deploy_state).expanduser()
        if not path.exists():
            return Record(current=None, history=[])
        return json.loads(path.read_text())

    def _write(self, state: Record) -> None:
        path = Path(self.settings.deploy_state).expanduser()
        # Written whole or not at all: it is what a return to the version before relies on.
        temporary = path.with_suffix(".new")
        temporary.write_text(json.dumps(state, indent=2))
        temporary.replace(path)


def connect(http: httpx.AsyncClient) -> Compose:
    return Compose(Settings.read())
