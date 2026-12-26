"""Our own deploy, with docker and git faked. A real run is described in docs/operations.md."""

import json
from pathlib import Path

import httpx
import pytest

from app.owner import Refused
from app.platforms import PlatformError
from app.platforms.deploys import OneWay, Planner, Rollbacker, compose

SHA = {"one": "1" * 40, "two": "2" * 40, "three": "3" * 40}
ADD_TABLE = (
    'def upgrade() -> None:\n    op.create_table("x")\n\n'
    'def downgrade() -> None:\n    op.drop_table("x")\n'
)
DROP_TABLE = (
    'def upgrade() -> None:\n    op.drop_table("x")\n\ndef downgrade() -> None:\n    pass\n'
)


class Machine:
    """Answers like git and docker, and remembers what was run."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.live = ""
        self.unhealthy: set[str] = set()
        self.restarts: set[str] = set()
        self.migrations: dict[str, str] = {}
        self.fails: set[str] = set()
        self.images: set[str] = set()

    async def __call__(
        self, command: list[str], env: dict[str, str], stdin: Path | None
    ) -> tuple[int, str]:
        self.commands.append(command)
        text = " ".join(command)
        for word in self.fails:
            if word in text:
                return 1, ""
        if command[:2] == ["git", "-C"]:
            return self._git(command[3:])
        if command[1] == "build":
            self.images.add(command[3])
        elif command[1:3] == ["image", "inspect"]:
            return (0 if command[3] in self.images else 1), ""
        elif command[1] == "inspect":
            tag = self.live[:12]
            return 0, "\n".join(["0", "1" if tag in self.restarts else "0"])
        elif "up" in command:
            self.live = env["API_IMAGE"].rpartition(":")[2]
            return (1 if self.live in self.unhealthy else 0), ""
        elif "down" in command:
            self.live = ""
        elif command[-2:] == ["ps", "-q"]:
            return 0, "a\nb\n"
        elif "ps" in command:
            state = "exited" if self.live in self.unhealthy else "running"
            return 0, f'{{"Service": "api", "State": "{state}", "Health": "healthy"}}\n'
        return 0, ""

    def _git(self, command: list[str]) -> tuple[int, str]:
        if command[0] == "rev-parse":
            name = command[-1].removesuffix("^{commit}")
            found = SHA.get(name, name if name in SHA.values() else None)
            return (0, f"{found}\n") if found else (128, "")
        if command[0] == "diff":
            return 0, "".join(f"{name}\n" for name in self.migrations)
        if command[0] == "show":
            return 0, self.migrations[command[1].partition(":")[2]]
        return 0, ""

    def ran(self, word: str) -> list[str]:
        return [" ".join(c) for c in self.commands if word in c]


@pytest.fixture
def machine() -> Machine:
    return Machine()


@pytest.fixture
def deployer(machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> compose.Compose:
    monkeypatch.setenv("DEPLOY_STATE", str(tmp_path / "state" / "state.json"))
    monkeypatch.setenv("DEPLOY_SETTLE_SECONDS", "0")
    return compose.Compose(compose.Settings.read(), machine)


def saved(deployer: compose.Compose) -> dict[str, object]:
    return json.loads(Path(deployer.settings.deploy_state).read_text())


def test_it_takes_commits_and_can_go_back_plan_and_refuse(deployer: compose.Compose) -> None:
    assert compose.connect(httpx.AsyncClient()).takes == "commit"
    assert isinstance(deployer, Rollbacker)
    assert isinstance(deployer, Planner)
    assert isinstance(deployer, OneWay)


async def test_a_first_deploy_builds_migrates_and_starts_in_that_order(
    deployer: compose.Compose, machine: Machine
) -> None:
    found = await deployer.start("one")
    assert (found.id, found.state) == ("1" * 12, "success")
    steps = [c for c in machine.commands if {"archive", "build", "run", "up"} & set(c)]
    assert [next(w for w in ("archive", "build", "run", "up") if w in c) for c in steps] == [
        "archive",
        "build",
        "build",
        "run",
        "up",
    ]
    assert machine.live == "1" * 12
    assert saved(deployer)["current"] == "1" * 12
    assert (await deployer.state("1" * 12)).state == "success"


async def test_an_unhealthy_version_is_replaced_by_the_one_before(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    machine.unhealthy.add("2" * 12)
    with pytest.raises(Refused, match="returned to 111111111111"):
        await deployer.start("two")
    assert machine.live == "1" * 12
    assert saved(deployer)["current"] == "1" * 12
    assert (await deployer.state("2" * 12)).state == "failed"


async def test_a_version_that_keeps_restarting_is_unhealthy(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    machine.restarts.add("2" * 12)
    with pytest.raises(Refused, match="returned to"):
        await deployer.start("two")
    assert machine.live == "1" * 12


async def test_an_unhealthy_first_deploy_is_taken_down(
    deployer: compose.Compose, machine: Machine
) -> None:
    machine.unhealthy.add("1" * 12)
    with pytest.raises(Refused, match="Nothing was live before"):
        await deployer.start("one")
    assert machine.ran("down")
    assert saved(deployer)["current"] is None


async def test_when_the_old_version_is_not_healthy_either_it_says_so(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    machine.unhealthy |= {"1" * 12, "2" * 12}
    with pytest.raises(Refused, match="Returning to 111111111111 failed too"):
        await deployer.start("two")


async def test_a_failed_migration_switches_nothing(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    machine.fails.add("migrate")
    ups = len(machine.ran("up"))
    with pytest.raises(Refused, match="migrations failed"):
        await deployer.start("two")
    assert len(machine.ran("up")) == ups
    assert machine.live == "1" * 12
    assert (await deployer.state("2" * 12)).state == "failed"


@pytest.mark.parametrize(
    ("word", "why"),
    [("build", "did not build"), ("archive", "cannot be read"), ("diff", "cannot be compared")],
)
async def test_a_step_that_fails_before_the_switch_changes_nothing(
    deployer: compose.Compose, machine: Machine, word: str, why: str
) -> None:
    await deployer.start("one")
    machine.fails.add(word)
    with pytest.raises(Refused, match=why):
        await deployer.start("two")
    assert machine.live == "1" * 12


async def test_an_unknown_commit_is_refused(deployer: compose.Compose) -> None:
    with pytest.raises(Refused, match="no commit"):
        await deployer.start("nine")


async def test_a_one_way_migration_needs_the_flag_and_has_no_way_back(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    machine.migrations = {"api/migrations/versions/a.py": DROP_TABLE}
    with pytest.raises(Refused, match="--one-way"):
        await deployer.plan("two")
    with pytest.raises(Refused, match="--one-way"):
        await deployer.start("two")
    deployer.one_way = True
    assert "cannot go back" in " ".join(await deployer.plan("two"))
    machine.unhealthy.add("2" * 12)
    with pytest.raises(Refused, match="cannot go back"):
        await deployer.start("two")
    assert machine.live == "2" * 12
    machine.unhealthy.clear()
    machine.migrations = {}
    await deployer.start("three")
    with pytest.raises(Refused, match="cannot go back"):
        await deployer.rollback("1" * 12)


async def test_an_added_table_is_not_one_way(deployer: compose.Compose, machine: Machine) -> None:
    await deployer.start("one")
    machine.migrations = {"api/migrations/versions/a.py": ADD_TABLE}
    lines = await deployer.plan("two")
    assert "api/migrations/versions/a.py" in " ".join(lines)
    assert (await deployer.start("two")).state == "success"


async def test_the_plan_of_a_first_deploy(deployer: compose.Compose, machine: Machine) -> None:
    lines = await deployer.plan("one")
    assert lines[0] == "Live now: nothing."
    assert not machine.ran("build")


async def test_rollback_starts_the_old_images_without_migrating(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    await deployer.start("two")
    runs = len(machine.ran("run"))
    assert (await deployer.rollback("1" * 12)).state == "success"
    assert machine.live == "1" * 12
    assert len(machine.ran("run")) == runs


async def test_rollback_to_a_version_that_is_not_healthy_stays_where_it_was(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    await deployer.start("two")
    machine.unhealthy.add("1" * 12)
    with pytest.raises(Refused, match="returned to 222222222222"):
        await deployer.rollback("1" * 12)
    assert machine.live == "2" * 12


@pytest.mark.parametrize(("target", "why"), [("9" * 12, "never ran"), ("1" * 12, "was removed")])
async def test_rollback_needs_a_healthy_earlier_deploy_and_its_images(
    deployer: compose.Compose, machine: Machine, target: str, why: str
) -> None:
    await deployer.start("one")
    machine.images.clear()
    with pytest.raises(Refused, match=why):
        await deployer.rollback(target)


async def test_state_of_the_live_version_looks_at_the_containers(
    deployer: compose.Compose, machine: Machine
) -> None:
    await deployer.start("one")
    machine.unhealthy.add("1" * 12)
    assert (await deployer.state("1" * 12)).state == "failed"
    assert (await deployer.state("9" * 12)).state == "unknown"


async def test_the_worker_and_the_queue_server_are_started_only_when_asked(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("DEPLOY_SETTLE_SECONDS", "0")
    monkeypatch.setenv("DEPLOY_CLOUD", "true")
    deployer = compose.Compose(compose.Settings.read(), machine)
    await deployer.start("one")
    [up] = machine.ran("up")
    assert "--profile worker" in up
    assert "cloud.yaml" in up


async def test_two_deploys_cannot_run_at_once(deployer: compose.Compose) -> None:
    with compose.locked(deployer.settings.deploy_state):
        with pytest.raises(Refused, match="Another deploy"):
            await deployer.start("one")


async def test_the_real_runner_gives_the_exit_code_and_the_output(tmp_path: Path) -> None:
    given = tmp_path / "in"
    given.write_text("hello")
    assert await compose.run(["cat"], {}, given) == (0, "hello")
    code, _ = await compose.run(["false"], {}, None)
    assert code == 1


async def test_a_command_that_is_not_installed_is_a_platform_error() -> None:
    with pytest.raises(PlatformError):
        await compose.run(["no-such-program-here"], {}, None)
