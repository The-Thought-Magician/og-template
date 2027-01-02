"""Shared networks, health checks, commands, start order and text files in a volume, through the
fake socket."""

import io
import json
import tarfile

import pytest

from app.cloud.containers import ContainerError, ContainerRefused, ContainerSpec
from app.cloud.containers.client import OFF
from app.cloud.containers.copy_ops import NO_HELPER
from app.cloud.containers.copying import too_big
from app.cloud.containers.driver import (
    NO_NETWORK,
    NO_VOLUME,
    NOT_HEALTHY,
    NOT_OURS,
    NOT_OURS_NETWORK,
    NOT_OURS_VOLUME,
    NOT_UP,
)
from app.cloud.containers.spec import LABEL, LABEL_DISK, LABEL_NETWORK, HealthCheck

from .containers_support import FakeDocker, driver

HELPER = {"container_helper_image": "alpine:3.20"}


def spec(name: str = "db", **kw: object) -> ContainerSpec:
    fields: dict = {
        "name": name,
        "image": "alpine:3.20",
        "memory_mb": 256,
        "cpus": 0.5,
        "pids": 64,
        "disk_mb": 512,
    }
    fields.update(kw)
    return ContainerSpec(**fields)


def tar_entries(data: bytes) -> dict[str, tuple[int, bytes | None]]:
    """Each entry of a tar as (mode, content), with content None for a folder."""
    out: dict[str, tuple[int, bytes | None]] = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            body = None
            if member.isfile():
                content = tar.extractfile(member)
                assert content is not None
                body = content.read()
            out[member.name] = (member.mode, body)
    return out


@pytest.fixture
def fake() -> FakeDocker:
    return FakeDocker()


async def test_off_sends_nothing_at_all(fake: FakeDocker) -> None:
    d = driver(fake, cloud_run_containers=False)
    calls = [
        d.network_create("app"),
        d.network_remove("app"),
        d.write_file("data", "a.txt", "x"),
        d.run(spec(network="app", after=("web",), health=HealthCheck(("true",)))),
    ]
    for call in calls:
        with pytest.raises(ContainerRefused) as caught:
            await call
        assert caught.value.message == OFF
    assert fake.calls == []


async def test_network_create_makes_one_labelled_network_and_keeps_it(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.network_create("app")
    await d.network_create("app")
    assert fake.networks == {"ourcloud-app": {LABEL: "1"}}
    assert fake.calls.count(("POST", "/networks/create")) == 1
    await d.aclose()


async def test_network_create_refuses_a_network_that_is_not_ours(fake: FakeDocker) -> None:
    fake.networks["ourcloud-app"] = {}
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake).network_create("app")
    assert caught.value.message == NOT_OURS_NETWORK
    assert fake.networks == {"ourcloud-app": {}}


async def test_a_network_name_is_checked_before_sending(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError):
        await driver(fake).network_create("Bad Name")
    with pytest.raises(ContainerError):
        await driver(fake).network_remove("../x")
    assert fake.calls == []


async def test_network_remove_removes_ours_and_does_nothing_when_missing(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.network_create("app")
    await d.network_remove("app")
    assert fake.networks == {}
    await d.network_remove("app")
    assert fake.networks == {}


async def test_network_remove_leaves_a_network_that_is_not_ours(fake: FakeDocker) -> None:
    fake.networks["ourcloud-app"] = {}
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake).network_remove("app")
    assert caught.value.message == NOT_OURS_NETWORK
    assert "ourcloud-app" in fake.networks


async def test_network_remove_is_refused_while_a_container_is_on_it(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.network_create("app")
    await d.run(spec(network="app"))
    with pytest.raises(ContainerError) as caught:
        await d.network_remove("app")
    assert caught.value.message.startswith("Could not remove the network:")
    assert "ourcloud-app" in fake.networks


async def test_services_of_one_app_share_the_network_and_make_none_of_their_own(
    fake: FakeDocker,
) -> None:
    d = driver(fake)
    await d.network_create("app")
    db = await d.run(spec("db", network="app"))
    web = await d.run(spec("web", network="app", after=("db",)))
    assert db.network == web.network == "ourcloud-app"
    assert list(fake.networks) == ["ourcloud-app"]
    assert [box["network"] for box in fake.containers.values()] == ["ourcloud-app", "ourcloud-app"]
    assert LABEL_NETWORK not in fake.containers[db.id]["labels"]
    await d.remove(web.name)
    assert "ourcloud-app" in fake.networks
    await d.remove(db.name)
    await d.network_remove("app")
    assert fake.networks == {}
    await d.aclose()


async def test_a_run_on_a_missing_network_makes_nothing(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError) as caught:
        await driver(fake).run(spec(network="app"))
    assert caught.value.message == NO_NETWORK
    assert fake.containers == {} and fake.networks == {}


async def test_a_failed_create_on_a_shared_network_keeps_the_network(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.network_create("app")
    fake.fail["POST /containers/create"] = (400, "bad config")
    with pytest.raises(ContainerError):
        await d.run(spec(network="app"))
    assert fake.containers == {}
    assert "ourcloud-app" in fake.networks


async def test_a_failed_start_on_a_shared_network_keeps_the_network(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.network_create("app")
    fake.fail["/start"] = (500, "no start")
    with pytest.raises(ContainerError):
        await d.run(spec(network="app"))
    assert fake.containers == {}
    assert "ourcloud-app" in fake.networks


async def test_command_replaces_the_image_command_and_is_checked(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.run(spec(command=("redis-server", "--appendonly", "yes")))
    assert json.loads(fake.sent["create"])["Cmd"] == ["redis-server", "--appendonly", "yes"]
    with pytest.raises(ContainerError):
        await d.run(spec(command=tuple(["x"] * 65)))
    assert len(fake.containers) == 1


async def test_health_check_is_sent_in_docker_form_and_read_back(fake: FakeDocker) -> None:
    d = driver(fake)
    check = HealthCheck(("pg_isready", "-U", "app"), interval_s=10, timeout_s=3, retries=5)
    started = await d.run(spec(health=check))
    sent = json.loads(fake.sent["create"])["Healthcheck"]
    assert sent == {
        "Test": ["CMD", "pg_isready", "-U", "app"],
        "Interval": 10_000_000_000,
        "Timeout": 3_000_000_000,
        "Retries": 5,
    }
    assert (await d.inspect(started.id))["health"] == "starting"
    fake.containers[started.id]["health"] = "healthy"
    assert (await d.inspect(started.id))["health"] == "healthy"
    await d.aclose()


async def test_a_container_without_a_check_says_none(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    assert (await d.inspect(started.id))["health"] == "none"


async def test_a_bad_health_check_is_refused_before_sending(fake: FakeDocker) -> None:
    d = driver(fake)
    bad = [
        HealthCheck(()),
        HealthCheck(("x",), interval_s=0),
        HealthCheck(("x",), interval_s=301),
        HealthCheck(("x",), timeout_s=0),
        HealthCheck(("x",), timeout_s=61),
        HealthCheck(("x",), retries=0),
        HealthCheck(("x",), retries=11),
        HealthCheck(("x",), interval_s=5, timeout_s=5),
    ]
    for check in bad:
        with pytest.raises(ContainerError):
            await d.run(spec(health=check))
    assert fake.calls == []


async def test_a_container_waits_for_one_that_is_not_there(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError) as caught:
        await driver(fake).run(spec("web", after=("db",)))
    assert caught.value.message == NOT_UP.format(name="db")
    assert fake.containers == {}


async def test_start_order_waits_for_running_and_healthy(fake: FakeDocker) -> None:
    d = driver(fake)
    db = fake.add_container("ourcloud-db", {LABEL: "1"}, running=False)
    with pytest.raises(ContainerError) as caught:
        await d.run(spec("web", after=("db",)))
    assert caught.value.message == NOT_UP.format(name="db")
    fake.containers[db]["running"] = True
    fake.containers[db]["health"] = "starting"
    with pytest.raises(ContainerError) as caught:
        await d.run(spec("web", after=("db",)))
    assert caught.value.message == NOT_HEALTHY.format(name="db")
    fake.containers[db]["health"] = "unhealthy"
    with pytest.raises(ContainerError) as caught:
        await d.run(spec("web", after=("db",)))
    assert caught.value.message == NOT_HEALTHY.format(name="db")
    assert list(fake.containers) == [db]
    fake.containers[db]["health"] = "healthy"
    await d.run(spec("web", after=("db",)))
    assert len(fake.containers) == 2


async def test_start_order_takes_a_dependency_that_has_no_check(fake: FakeDocker) -> None:
    d = driver(fake)
    fake.add_container("ourcloud-db", {LABEL: "1"}, running=True)
    await d.run(spec("web", after=("db",)))
    assert len(fake.containers) == 2


async def test_a_dependency_that_is_not_ours_is_refused(fake: FakeDocker) -> None:
    fake.add_container("ourcloud-db", {}, running=True)
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake).run(spec("web", after=("db",)))
    assert caught.value.message == NOT_OURS
    assert len(fake.containers) == 1


async def test_a_bad_start_order_or_network_is_refused_before_sending(fake: FakeDocker) -> None:
    d = driver(fake)
    bad = [
        spec("web", after=("web",)),
        spec("web", after=("db", "db")),
        spec("web", after=tuple(f"s{i}" for i in range(9))),
        spec("web", after=("Bad Name",)),
        spec("web", network="Bad Name"),
    ]
    for item in bad:
        with pytest.raises(ContainerError):
            await d.run(item)
    assert fake.calls == []


async def test_write_file_puts_the_text_into_the_volume_with_mode_0600(fake: FakeDocker) -> None:
    d = driver(fake, **HELPER)
    await d.volume_create("data", 64)
    await d.write_file("data", "conf/app/settings.env", "KEY=1\n")
    entries = tar_entries(fake.sent["archive_put"])
    assert entries == {
        "conf": (0o755, None),
        "conf/app": (0o755, None),
        "conf/app/settings.env": (0o600, b"KEY=1\n"),
    }
    assert fake.sent["archive_put_path"] == b"/volume"
    assert fake.sent["archive_put_mounts"] == b"ourcloud-data"
    assert fake.containers == {}
    await d.write_file("data", "top.txt", "x")
    assert tar_entries(fake.sent["archive_put"]) == {"top.txt": (0o600, b"x")}
    await d.aclose()


async def test_write_file_refuses_paths_outside_the_volume(fake: FakeDocker) -> None:
    d = driver(fake, **HELPER)
    await d.volume_create("data", 64)
    for bad in ("/etc/passwd", "../x", "a/../b", "a/./b", "", "a//b", "a b"):
        with pytest.raises(ContainerError):
            await d.write_file("data", bad, "x")
    assert fake.containers == {}


async def test_write_file_needs_a_helper_image(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.volume_create("data", 64)
    with pytest.raises(ContainerError) as caught:
        await d.write_file("data", "a.txt", "x")
    assert caught.value.message == NO_HELPER
    with pytest.raises(ContainerError):
        await driver(fake, container_helper_image="bad image!").write_file("data", "a.txt", "x")
    assert fake.containers == {}


async def test_write_file_needs_our_volume(fake: FakeDocker) -> None:
    d = driver(fake, **HELPER)
    with pytest.raises(ContainerError) as caught:
        await d.write_file("data", "a.txt", "x")
    assert caught.value.message == NO_VOLUME
    fake.volumes["ourcloud-data"] = {}
    with pytest.raises(ContainerRefused) as caught:
        await d.write_file("data", "a.txt", "x")
    assert caught.value.message == NOT_OURS_VOLUME
    assert fake.containers == {}


async def test_write_file_is_refused_over_the_copy_cap_or_the_volume_size(fake: FakeDocker) -> None:
    d = driver(fake, container_helper_image="alpine:3.20", container_max_copy_mb=2)
    await d.volume_create("data", 64)
    with pytest.raises(ContainerRefused) as caught:
        await d.write_file("data", "big.txt", "x" * (2 * 1024 * 1024 + 1))
    assert caught.value.message == too_big(2 * 1024 * 1024)
    fake.volumes["ourcloud-data"][LABEL_DISK] = "1"
    with pytest.raises(ContainerRefused) as caught:
        await d.write_file("data", "a.txt", "x" * (3 * 512 * 1024))
    assert caught.value.message.startswith("The copy is larger than this volume's size")
    assert fake.containers == {}
