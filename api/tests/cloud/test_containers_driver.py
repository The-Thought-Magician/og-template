"""The container driver, through a fake Docker socket: runs, limits, ownership and the small
calls."""

import json

import pytest

from app.cloud.containers import ContainerError, ContainerRefused, ContainerSpec
from app.cloud.containers.client import OFF
from app.cloud.containers.driver import (
    NO_IMAGE,
    NO_VOLUME,
    NOT_FOUND,
    NOT_OURS,
    NOT_OURS_NETWORK,
    NOT_OURS_VOLUME,
    ContainerDriver,
    ExecResult,
    _num,
)
from app.cloud.containers.spec import LABEL

from .containers_support import FakeDocker, driver, settings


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


@pytest.fixture
def fake() -> FakeDocker:
    return FakeDocker()


async def test_off_sends_nothing_at_all(fake: FakeDocker) -> None:
    d = driver(fake, cloud_run_containers=False)
    calls = [
        d.run(spec()),
        d.list_ours(),
        d.inspect("x"),
        d.stop("x"),
        d.start("x"),
        d.remove("x"),
        d.logs("x"),
        d.execute("x", ["true"]),
        d.volume_create("v", 64),
        d.volume_remove("v"),
        d.image_pull("alpine:3.20"),
    ]
    for call in calls:
        with pytest.raises(ContainerRefused) as caught:
            await call
        assert caught.value.message == OFF
    assert fake.calls == []


async def test_run_makes_a_labelled_container_on_its_own_network(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec(ports={5432: 20001}, command=("postgres",), env={"A": "1"}))
    assert started.name == "ourcloud-db"
    assert started.network == "ourcloud-db-net"
    assert started.ports == {5432: 20001}
    box = fake.containers[started.id]
    assert box["running"] is True
    assert box["labels"][LABEL] == "1"
    assert fake.networks["ourcloud-db-net"][LABEL] == "1"
    body = json.loads(fake.sent["create"])
    assert body["HostConfig"]["NetworkMode"] == "ourcloud-db-net"
    assert body["HostConfig"]["Memory"] == 256 * 1024 * 1024
    assert body["Cmd"] == ["postgres"]
    assert body["Env"] == ["A=1"]
    await d.aclose()


async def test_a_mount_uses_our_existing_volume(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.volume_create("data", 256)
    await d.run(spec(mounts={"data": "/var/lib/data"}))
    body = json.loads(fake.sent["create"])
    assert body["HostConfig"]["Mounts"][0]["Source"] == "ourcloud-data"
    assert body["HostConfig"]["Mounts"][0]["Target"] == "/var/lib/data"


async def test_a_mount_of_a_missing_volume_makes_nothing(fake: FakeDocker) -> None:
    d = driver(fake)
    with pytest.raises(ContainerError) as caught:
        await d.run(spec(mounts={"data": "/var/lib/data"}))
    assert caught.value.message == NO_VOLUME
    assert fake.containers == {} and fake.networks == {}


async def test_a_mount_of_a_volume_not_ours_is_refused(fake: FakeDocker) -> None:
    fake.volumes["ourcloud-data"] = {}
    with pytest.raises(ContainerRefused) as caught:
        await driver(fake).run(spec(mounts={"data": "/var/lib/data"}))
    assert caught.value.message == NOT_OURS_VOLUME
    assert fake.networks == {}


async def test_a_bad_spec_is_refused_before_anything_is_sent(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError):
        await driver(fake).run(spec(memory_mb=1))
    assert fake.calls == []


async def test_a_missing_image_is_a_plain_sentence_and_the_network_is_undone(
    fake: FakeDocker,
) -> None:
    with pytest.raises(ContainerError) as caught:
        await driver(fake).run(spec(image="nope:1"))
    assert caught.value.message == NO_IMAGE
    assert fake.networks == {}


async def test_a_start_failure_removes_the_container_and_network(fake: FakeDocker) -> None:
    fake.fail["/start"] = (500, "driver failed: port is already allocated")
    with pytest.raises(ContainerError, match="already in use on this machine"):
        await driver(fake).run(spec(ports={80: 20000}))
    assert fake.containers == {}
    assert fake.networks == {}


async def test_a_network_name_taken_by_someone_else_is_left_alone(fake: FakeDocker) -> None:
    fake.networks["ourcloud-db-net"] = {"someone": "else"}
    with pytest.raises(ContainerError, match="already exists"):
        await driver(fake).run(spec())
    assert fake.networks == {"ourcloud-db-net": {"someone": "else"}}
    assert ("POST", "/containers/create") not in fake.calls


async def test_a_container_name_taken_by_someone_else_is_left_alone(fake: FakeDocker) -> None:
    other = fake.add_container("ourcloud-db", {"someone": "else"}, running=True)
    with pytest.raises(ContainerError, match="already exists"):
        await driver(fake).run(spec())
    assert other in fake.containers
    assert fake.networks == {}


async def test_the_total_number_of_containers_is_kept(fake: FakeDocker) -> None:
    d = driver(fake, container_total_containers=1)
    await d.run(spec("one"))
    with pytest.raises(ContainerRefused, match="most containers"):
        await d.run(spec("two"))


async def test_the_total_memory_counts_only_running_containers(fake: FakeDocker) -> None:
    d = driver(fake, container_max_memory_mb=400, container_total_memory_mb=400)
    first = await d.run(spec("one", memory_mb=256))
    with pytest.raises(ContainerRefused, match="memory limit"):
        await d.run(spec("two", memory_mb=256))
    await d.stop(first.id)
    await d.run(spec("two", memory_mb=256))


async def test_the_total_cpus_are_kept(fake: FakeDocker) -> None:
    d = driver(fake, container_max_cpus=1.0, container_total_cpus=1.0)
    await d.run(spec("one", cpus=0.6))
    with pytest.raises(ContainerRefused, match="CPU limit"):
        await d.run(spec("two", cpus=0.6))


async def test_the_total_disk_counts_stopped_containers_and_volumes(fake: FakeDocker) -> None:
    d = driver(fake, container_max_disk_mb=1000, container_total_disk_mb=1000)
    await d.volume_create("data", 500)
    started = await d.run(spec("one", disk_mb=300))
    await d.stop(started.id)
    with pytest.raises(ContainerRefused, match="disk limit"):
        await d.run(spec("two", disk_mb=300))
    with pytest.raises(ContainerRefused, match="disk limit"):
        await d.volume_create("more", 300)


async def test_stop_start_and_remove_our_container(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    await d.stop(started.name, grace_s=5)
    assert fake.containers[started.id]["running"] is False
    await d.start(started.id)
    assert fake.containers[started.id]["running"] is True
    await d.remove(started.id)
    assert fake.containers == {}
    assert fake.networks == {}


async def test_a_remove_leaves_a_network_that_is_not_ours(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    fake.networks["ourcloud-db-net"] = {}
    with pytest.raises(ContainerRefused) as caught:
        await d.remove(started.id)
    assert caught.value.message == NOT_OURS_NETWORK
    assert "ourcloud-db-net" in fake.networks


async def test_an_unowned_container_is_never_touched(fake: FakeDocker) -> None:
    cid = fake.add_container("mine", {}, running=True)
    d = driver(fake)
    actions = [
        d.stop(cid),
        d.start(cid),
        d.remove(cid),
        d.logs(cid),
        d.execute(cid, ["true"]),
        d.inspect(cid),
    ]
    for action in actions:
        with pytest.raises(ContainerRefused) as caught:
            await action
        assert caught.value.message == NOT_OURS
    assert fake.containers[cid]["running"] is True
    assert not [c for c in fake.calls if c[0] == "DELETE"]


async def test_a_bad_reference_is_refused_before_sending(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError, match="not in a form"):
        await driver(fake).stop("../x")
    assert fake.calls == []


async def test_a_missing_container_is_a_plain_sentence(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError) as caught:
        await driver(fake).inspect("ourcloud-gone")
    assert caught.value.message == NOT_FOUND


async def test_list_ours_shows_only_ours(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.run(spec("one"))
    await d.run(spec("two"))
    fake.add_container("mine", {}, running=True)
    listed = await d.list_ours()
    assert sorted(item["name"] for item in listed) == ["ourcloud-one", "ourcloud-two"]
    assert all(item["state"] == "running" for item in listed)


async def test_inspect_gives_the_few_fields_we_show(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    info = await d.inspect(started.id)
    assert info["name"] == "ourcloud-db"
    assert info["running"] is True
    assert info["status"] == "running"
    assert info["image"] == "alpine:3.20"
    assert info["labels"][LABEL] == "1"


async def test_logs_are_read_with_a_line_limit(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    assert await d.logs(started.id, tail=10) == "log line\n"
    with pytest.raises(ContainerError, match="number of log lines"):
        await d.logs(started.id, tail=0)
    with pytest.raises(ContainerError, match="number of log lines"):
        await d.logs(started.id, tail=1001)


async def test_execute_returns_output_and_exit_code(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    result = await d.execute(started.id, ["echo", "hi"])
    assert result == ExecResult(exit_code=0, output="hello\n")
    assert json.loads(fake.sent["exec"])["Cmd"] == ["echo", "hi"]
    fake.exit_code = 3
    assert (await d.execute(started.id, ["false"])).exit_code == 3


async def test_execute_needs_a_running_container_and_a_finished_command(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    await d.stop(started.id)
    with pytest.raises(ContainerError, match="not running"):
        await d.execute(started.id, ["true"])
    await d.start(started.id)
    fake.exit_code = None
    with pytest.raises(ContainerError, match="not finished"):
        await d.execute(started.id, ["true"])


async def test_execute_timeout_is_its_own_sentence(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    fake.exec_timeout = True
    with pytest.raises(ContainerError, match="took too long"):
        await d.execute(started.id, ["sleep", "99"], timeout_s=1)


async def test_execute_checks_its_command_and_time(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="1 to 64 words"):
        await d.execute(started.id, [])
    with pytest.raises(ContainerError, match="time in seconds"):
        await d.execute(started.id, ["true"], timeout_s=0)


async def test_execute_sends_variables_in_the_request_not_the_command(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    await d.execute(started.id, ["psql", "-U", "admin"], env={"PW": "s3cret-pass"})
    sent = json.loads(fake.sent["exec"])
    assert sent["Env"] == ["PW=s3cret-pass"]
    assert sent["Cmd"] == ["psql", "-U", "admin"]
    await d.execute(started.id, ["true"])
    assert json.loads(fake.sent["exec"])["Env"] == []


async def test_execute_refuses_bad_variables_before_sending(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    fake.sent.pop("exec", None)
    with pytest.raises(ContainerError, match="variable name"):
        await d.execute(started.id, ["true"], env={"BAD=NAME": "x"})
    with pytest.raises(ContainerError, match="variable value"):
        await d.execute(started.id, ["true"], env={"PW": "a\x00b"})
    with pytest.raises(ContainerError, match="variables at most"):
        await d.execute(started.id, ["true"], env={f"V{i}": "x" for i in range(65)})
    assert "exec" not in fake.sent


async def test_stop_wait_is_capped(fake: FakeDocker) -> None:
    d = driver(fake)
    started = await d.run(spec())
    with pytest.raises(ContainerError, match="stop wait"):
        await d.stop(started.id, grace_s=121)


async def test_volume_create_and_remove(fake: FakeDocker) -> None:
    d = driver(fake)
    await d.volume_create("data", 256)
    assert fake.volumes["ourcloud-data"][LABEL] == "1"
    assert fake.volumes["ourcloud-data"]["app.ourcloud.disk_mb"] == "256"
    await d.volume_remove("data")
    assert fake.volumes == {}


async def test_volume_size_is_checked(fake: FakeDocker) -> None:
    with pytest.raises(ContainerError, match="disk in MB"):
        await driver(fake).volume_create("data", 63)


async def test_a_volume_not_ours_or_missing_is_left_alone(fake: FakeDocker) -> None:
    fake.volumes["ourcloud-theirs"] = {}
    d = driver(fake)
    with pytest.raises(ContainerRefused) as caught:
        await d.volume_remove("theirs")
    assert caught.value.message == NOT_OURS_VOLUME
    assert "ourcloud-theirs" in fake.volumes
    with pytest.raises(ContainerError) as missing:
        await d.volume_remove("gone")
    assert missing.value.message == NO_VOLUME


async def test_the_driver_can_be_closed(fake: FakeDocker) -> None:
    d = ContainerDriver(settings(), driver(fake).client)
    await d.aclose()


async def test_a_volume_that_is_ours_is_kept_and_another_one_of_that_name_is_refused(
    fake: FakeDocker,
) -> None:
    d = driver(fake)
    await d.volume_create("data", 64)
    await d.volume_create("data", 64)
    assert fake.calls.count(("POST", "/volumes/create")) == 1
    fake.volumes["ourcloud-theirs"] = {}
    with pytest.raises(ContainerRefused):
        await d.volume_create("theirs", 64)


def test_a_label_that_is_not_a_number_counts_as_zero() -> None:
    assert _num({"labels": {"k": "2.5"}}, "k") == 2.5
    assert _num({"labels": {"k": "x"}}, "k") == 0.0
    assert _num({"labels": {"k": None}}, "k") == 0.0
    assert _num({"labels": {}}, "k") == 0.0
