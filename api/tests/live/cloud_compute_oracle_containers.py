# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Oracle Container Instances checks with Oracle's official Python SDK, against this project's
server.

It is not part of the normal test run, and it starts a box on this machine, so it is run by hand at
the end of a change. From api/:

    uv run --with oci python tests/live/cloud_compute_oracle_containers.py

ORACLE_CHECK_ENDPOINT is our server's address, such as http://127.0.0.1:8200. Leave it out to check
Oracle's own service, which bills for its containers. The rest comes from the environment:
ORACLE_CHECK_REGION, ORACLE_CHECK_TENANCY, ORACLE_CHECK_USER, ORACLE_CHECK_FINGERPRINT (the key
config values the server printed), ORACLE_CHECK_KEY_FILE (the private key in a file),
ORACLE_CHECK_COMPARTMENT (an id the server keeps as given), and ORACLE_CHECK_PREFIX, the name prefix
the key may use (empty for a key with no prefix). The server needs ORACLE_CONTAINERS_ENABLED=true
and
CLOUD_RUN_CONTAINERS=true. Every instance the checks make has this run's own name and is deleted at
the end.
"""

import os
import sys
import traceback
import uuid
from collections.abc import Callable
from typing import Any

import oci
from oci.container_instances import models as m
from oci.exceptions import ServiceError

FAILURES: list[str] = []


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Set {name}.")
    return value


def config() -> dict[str, str]:
    return {
        "user": env("ORACLE_CHECK_USER"),
        "tenancy": env("ORACLE_CHECK_TENANCY"),
        "fingerprint": env("ORACLE_CHECK_FINGERPRINT"),
        "key_file": env("ORACLE_CHECK_KEY_FILE"),
        "region": env("ORACLE_CHECK_REGION"),
    }


def check(name: str, work: Callable[[], None]) -> None:
    try:
        work()
    except Exception:
        FAILURES.append(name)
        print(f"FAIL {name}")
        traceback.print_exc()
    else:
        print(f"PASS {name}")


def expect_service_error(status: int, work: Callable[[], Any]) -> None:
    try:
        work()
    except ServiceError as error:
        assert error.status == status, (error.status, error.code, error.message)
        return
    raise AssertionError(f"expected HTTP {status}")


def details(name: str, compartment: str) -> m.CreateContainerInstanceDetails:
    """One instance with one container and one empty folder volume, as this machine can run it."""
    return m.CreateContainerInstanceDetails(
        display_name=name,
        compartment_id=compartment,
        shape="CI.Standard.Local.Flex",
        shape_config=m.CreateContainerInstanceShapeConfigDetails(ocpus=1, memory_in_gbs=0.5),
        volumes=[m.CreateContainerEmptyDirVolumeDetails(name="data", volume_type="EMPTYDIR")],
        containers=[
            m.CreateContainerDetails(
                display_name=name,
                image_url="alpine:3.20",
                command=["sh", "-c", "echo live-check-started; sleep 600"],
                volume_mounts=[m.CreateVolumeMountDetails(mount_path="/data", volume_name="data")],
            )
        ],
    )


def main() -> None:
    endpoint = os.environ.get("ORACLE_CHECK_ENDPOINT")
    settings = config()
    compartment = env("ORACLE_CHECK_COMPARTMENT")
    prefix = os.environ.get("ORACLE_CHECK_PREFIX", "")
    client = oci.container_instances.ContainerInstanceClient(settings, service_endpoint=endpoint)
    name = f"{prefix}live-{uuid.uuid4().hex[:12]}"
    state: dict[str, Any] = {}

    def create() -> None:
        reply = client.create_container_instance(details(name, compartment))
        assert reply.data.lifecycle_state == "ACTIVE", reply.data.lifecycle_state
        assert reply.headers.get("opc-work-request-id"), "no work request id"
        state["id"] = reply.data.id
        state["work"] = reply.headers["opc-work-request-id"]
        state["container"] = reply.data.containers[0].container_id

    def work_succeeded() -> None:
        work = client.get_work_request(state["work"]).data
        assert work.status == "SUCCEEDED", work.status

    def listed() -> None:
        items = client.list_container_instances(compartment).data.items
        assert any(item.id == state["id"] for item in items), "the new instance is not listed"

    def logs() -> None:
        text = client.retrieve_logs(state["container"]).data.content.decode()
        assert "live-check-started" in text, text[:200]

    def stop_and_start() -> None:
        client.stop_container_instance(state["id"])
        assert client.get_container_instance(state["id"]).data.lifecycle_state == "INACTIVE"
        client.start_container_instance(state["id"])
        assert client.get_container_instance(state["id"]).data.lifecycle_state == "ACTIVE"

    def vnic_is_refused() -> None:
        bad = details(name + "-vnic", compartment)
        bad.vnics = [m.CreateContainerVnicDetails(subnet_id="ocid1.subnet.oc1..none")]
        expect_service_error(400, lambda: client.create_container_instance(bad))

    def delete() -> None:
        client.delete_container_instance(state["id"])
        assert client.get_container_instance(state["id"]).data.lifecycle_state == "DELETED"
        state["gone"] = True

    check("create an instance, which is ACTIVE with a work request", create)
    check("its work request succeeded", work_succeeded)
    check("it is listed", listed)
    check("its logs come back as text", logs)
    check("stop and start it", stop_and_start)
    check("a network card is refused with a 400", vnic_is_refused)
    check("delete it", delete)
    # A check that failed before the delete must not leave a box running on this machine.
    if "id" in state and not state.get("gone"):
        check(
            "delete the instance left by a failed check",
            lambda: client.delete_container_instance(state["id"]),
        )
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        sys.exit(1)
    print("all checks passed")


if __name__ == "__main__":
    main()
