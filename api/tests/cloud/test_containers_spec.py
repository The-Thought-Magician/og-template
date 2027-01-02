"""The checks on a container spec, and the body sent to Docker."""

import pytest

from app.cloud.containers import ContainerError, ContainerRefused, ContainerSpec
from app.cloud.containers.body import MIB, container_body, container_labels
from app.cloud.containers.spec import (
    LABEL,
    check_aliases,
    check_command,
    check_image,
    check_name,
    check_range,
    check_ref,
    check_spec,
    check_user,
)

from .containers_support import settings


def base(**kw: object) -> ContainerSpec:
    fields: dict = {
        "name": "db",
        "image": "postgres:16",
        "memory_mb": 256,
        "cpus": 0.5,
        "pids": 64,
        "disk_mb": 512,
    }
    fields.update(kw)
    return ContainerSpec(**fields)


def test_a_normal_spec_passes() -> None:
    check_spec(
        base(
            command=("postgres",),
            env={"A_B": "1"},
            ports={5432: 20001},
            mounts={"data": "/var/lib/x"},
        ),
        settings(),
    )


@pytest.mark.parametrize("name", ["", "Db", "-db", "db_x", "db.x", "a" * 41, "db\n"])
def test_a_bad_name_is_refused(name: str) -> None:
    with pytest.raises(ContainerError, match="A name is 1 to 40"):
        check_name(name)


def test_a_name_of_forty_is_fine() -> None:
    check_name("a" * 40)


def test_a_non_text_name_is_refused() -> None:
    with pytest.raises(ContainerError):
        check_name(5)  # type: ignore[arg-type]


@pytest.mark.parametrize("ref", ["", "-x", "a b", "a/b", "a" * 129])
def test_a_bad_ref_is_refused(ref: str) -> None:
    with pytest.raises(ContainerError, match="not in a form"):
        check_ref(ref)


def test_a_good_ref_passes() -> None:
    check_ref("ourcloud-db")
    check_ref("a" * 64)


@pytest.mark.parametrize("image", ["", "-x", "a b", "x;rm", "a" * 256])
def test_a_bad_image_is_refused(image: str) -> None:
    with pytest.raises(ContainerError, match="characters that are not allowed"):
        check_image(image)


def test_good_images_pass() -> None:
    check_image("postgres:16")
    check_image("ghcr.io/org/app@sha256:" + "a" * 64)
    check_image("a" * 255)


def test_a_range_is_inclusive() -> None:
    check_range(5, 5, 5, "thing")
    with pytest.raises(ContainerError, match="must be from 1 to 4"):
        check_range(5, 1, 4, "thing")


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("memory_mb", 15, "memory in MB"),
        ("memory_mb", 4096, "memory in MB"),
        ("cpus", 0.01, "CPU count"),
        ("cpus", 3.0, "CPU count"),
        ("pids", 7, "process count"),
        ("pids", 513, "process count"),
        ("disk_mb", 63, "disk in MB"),
        ("disk_mb", 20000, "disk in MB"),
    ],
)
def test_a_limit_out_of_range_is_refused(field: str, value: float, message: str) -> None:
    with pytest.raises(ContainerError, match=message):
        check_spec(base(**{field: value}), settings())


def test_a_limit_at_the_edge_passes() -> None:
    check_spec(base(memory_mb=16, cpus=0.05, pids=8, disk_mb=64), settings())
    check_spec(base(memory_mb=2048, cpus=2.0, pids=512, disk_mb=10240), settings())


def test_command_rules() -> None:
    assert check_command(["a", "b"]) == ("a", "b")
    with pytest.raises(ContainerError, match="1 to 64 words"):
        check_command([])
    with pytest.raises(ContainerError, match="1 to 64 words"):
        check_command(["x"] * 65)
    with pytest.raises(ContainerError, match="4 KB at most"):
        check_command(["x" * 4097])
    with pytest.raises(ContainerError, match="4 KB at most"):
        check_command(["a\x00"])
    with pytest.raises(ContainerError, match="16 KB"):
        check_command(["x" * 4096] * 5)


def test_an_empty_command_in_a_spec_means_the_image_default() -> None:
    check_spec(base(command=()), settings())


def test_a_bad_command_in_a_spec_is_refused() -> None:
    with pytest.raises(ContainerError, match="1 to 64 words"):
        check_spec(base(command=tuple(["x"] * 65)), settings())


def test_env_rules() -> None:
    with pytest.raises(ContainerError, match="variable name"):
        check_spec(base(env={"1A": "x"}), settings())
    with pytest.raises(ContainerError, match="variable name"):
        check_spec(base(env={"A=B": "x"}), settings())
    with pytest.raises(ContainerError, match="4 KB at most"):
        check_spec(base(env={"A": "x" * 4097}), settings())
    with pytest.raises(ContainerError, match="4 KB at most"):
        check_spec(base(env={"A": "x\x00"}), settings())
    with pytest.raises(ContainerError, match="64 variables"):
        check_spec(base(env={f"V{i}": "1" for i in range(65)}), settings())


def test_port_rules() -> None:
    check_spec(base(ports={5432: 20000, 6379: 29999}), settings())
    with pytest.raises(ContainerError, match="8 ports"):
        check_spec(base(ports={p: 20000 + p for p in range(1, 10)}), settings())
    with pytest.raises(ContainerError, match="container port number"):
        check_spec(base(ports={0: 20000}), settings())
    with pytest.raises(ContainerError, match="host port on 127.0.0.1"):
        check_spec(base(ports={80: 19999}), settings())
    with pytest.raises(ContainerError, match="host port on 127.0.0.1"):
        check_spec(base(ports={80: 30000}), settings())
    with pytest.raises(ContainerError, match="same host port"):
        check_spec(base(ports={80: 20000, 81: 20000}), settings())


def test_mount_rules() -> None:
    check_spec(base(mounts={"data": "/var/lib/data"}), settings())
    with pytest.raises(ContainerError, match="4 volumes"):
        check_spec(base(mounts={f"v{i}": f"/m{i}" for i in range(5)}), settings())
    with pytest.raises(ContainerError, match="name is 1 to 40"):
        check_spec(base(mounts={"Bad Name": "/m"}), settings())
    for path in ("relative", "/a/../b", "/a//b", "/a b", "/" + "x" * 255):
        with pytest.raises(ContainerError, match="absolute path"):
            check_spec(base(mounts={"data": path}), settings())
    for path in ("/", "/proc", "/sys", "/dev", "/run", "/var/run"):
        with pytest.raises(ContainerError, match="system folder"):
            check_spec(base(mounts={"data": path}), settings())
    with pytest.raises(ContainerError, match="used twice"):
        check_spec(base(mounts={"a": "/same", "b": "/same"}), settings())


@pytest.mark.parametrize("user", ["", "root", "0", "0:0", "root:root", "bad user", "x" * 33])
def test_root_and_bad_users_are_refused(user: str) -> None:
    with pytest.raises((ContainerError, ContainerRefused)):
        check_user(user)


def test_root_is_refused_as_a_refusal() -> None:
    with pytest.raises(ContainerRefused, match="may not run as root"):
        check_user("root")
    with pytest.raises(ContainerRefused, match="may not run as root"):
        check_user("0:65532")


def test_non_root_users_pass() -> None:
    check_user("65532:65532")
    check_user("app")
    check_user("1000")


def test_a_non_text_user_is_refused() -> None:
    with pytest.raises(ContainerError, match="name or a number"):
        check_user(5)  # type: ignore[arg-type]


def test_labels_mark_ours_and_keep_the_limits() -> None:
    spec = base(cpus=0.5)
    labels = container_labels(spec, "ourcloud-db-net")
    assert labels[LABEL] == "1"
    assert labels["app.ourcloud.memory_mb"] == "256"
    assert labels["app.ourcloud.cpus"] == "0.5"
    assert labels["app.ourcloud.disk_mb"] == "512"
    assert labels["app.ourcloud.network"] == "ourcloud-db-net"


def test_the_body_has_every_limit_and_no_host_paths() -> None:
    spec = base(
        command=("postgres",), env={"A": "1"}, ports={5432: 20001}, mounts={"data": "/var/lib/data"}
    )
    labels = container_labels(spec, "net")
    body = container_body(spec, "net", {"ourcloud-data": "/var/lib/data"}, labels)
    host = body["HostConfig"]
    assert host["Memory"] == 256 * MIB
    assert host["MemorySwap"] == 256 * MIB
    assert host["NanoCpus"] == 500_000_000
    assert host["PidsLimit"] == 64
    assert host["Privileged"] is False
    assert host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert host["NetworkMode"] == "net"
    assert host["StorageOpt"] == {"size": "512M"}
    assert host["PortBindings"] == {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "20001"}]}
    assert host["Mounts"] == [
        {"Type": "volume", "Source": "ourcloud-data", "Target": "/var/lib/data", "ReadOnly": False}
    ]
    assert "Binds" not in host
    assert "/var/run/docker.sock" not in str(body)
    assert body["User"] == "65532:65532"
    assert body["Env"] == ["A=1"]
    assert body["Cmd"] == ["postgres"]
    assert body["ExposedPorts"] == {"5432/tcp": {}}
    assert body["Labels"] == labels


def test_the_body_has_no_command_when_none_is_given() -> None:
    spec = base()
    body = container_body(spec, "net", {}, container_labels(spec, "net"))
    assert "Cmd" not in body
    assert body["HostConfig"]["PortBindings"] == {}


def test_network_aliases_are_short_names_given_once() -> None:
    check_aliases(("api", "web"))
    with pytest.raises(ContainerError, match="given once"):
        check_aliases(("api", "api"))
    with pytest.raises(ContainerError):
        check_aliases(("Bad Name",))


def test_the_body_names_the_aliases_on_its_own_network_only() -> None:
    spec = base(aliases=("api",))
    body = container_body(spec, "net", {}, container_labels(spec, "net"))
    assert body["NetworkingConfig"] == {"EndpointsConfig": {"net": {"Aliases": ["api"]}}}
