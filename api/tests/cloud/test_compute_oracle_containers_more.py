"""Oracle's container instances over HTTP, for the parts the route tests do not reach: one container
of an instance (its read, its list, its change and its logs), the one shape, and the work requests.
A key sees only the instances and work requests whose names start with its prefix, and a prefix
with `_` in it is plain text. The box is a fake driver, so no Docker runs."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.oracle_containers_common import use_settings
from app.cloud.compute.settings_oracle_containers import OracleContainersSettings
from app.cloud.containers import ContainerDriver, ContainerError, ContainerRefused

from .secrets_support import rsa_pair, store_key
from .test_compute_oracle_containers_routes import BODY, COMPARTMENT, CONTAINERS
from .test_compute_oracle_containers_units import FakeBox
from .topics_oracle_support import KEY, Api, oracle_app  # noqa: F401

WORK = "/20210415/workRequests"
SHAPES = "/20210415/containerInstanceShapes"
TEAM = "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..team/fp"
NOBODY = "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..none/fp"
QUERY = f"compartmentId={COMPARTMENT}"


class FlakyBox(FakeBox):
    """A fake box that raises the error set for an operation: run, start, stop or remove."""

    def __init__(self) -> None:
        super().__init__()
        self.errors: dict[str, ContainerError] = {}

    async def run(self, spec: Any) -> Any:
        if "run" in self.errors:
            raise self.errors["run"]
        return await super().run(spec)

    async def start(self, ref: str) -> None:
        if "start" in self.errors:
            raise self.errors["start"]
        await super().start(ref)

    async def logs(self, ref: str, tail: int = 200) -> str:
        if "logs" in self.errors:
            raise self.errors["logs"]
        return await super().logs(ref, tail)

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        if "stop" in self.errors:
            raise self.errors["stop"]
        await super().stop(ref, grace_s)

    async def remove(self, ref: str) -> None:
        if "remove" in self.errors:
            raise self.errors["remove"]
        await super().remove(ref)


@dataclass
class Keys:
    everything: Api
    team: Api
    nothing: Api
    box: FlakyBox


@pytest.fixture
async def keys(oracle_app: FastAPI) -> AsyncIterator[Keys]:  # noqa: F811
    private, public = rsa_pair()
    for key_id, prefix in ((KEY, ""), (TEAM, "team_"), (NOBODY, None)):
        await store_key(
            oracle_app,
            id=key_id,
            cloud="oracle",
            public_key=public,
            queue_prefix="",
            group_prefix="",
            container_prefix=prefix,
        )
    use_settings(OracleContainersSettings(oracle_containers_enabled=True))
    box = FlakyBox()
    use_driver(cast(ContainerDriver, box))
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Keys(
            Api(http, private, KEY), Api(http, private, TEAM), Api(http, private, NOBODY), box
        )
    use_settings(None)
    use_driver(None)


async def create(api: Api, name: str = "web") -> tuple[dict[str, Any], str]:
    """Makes an instance and returns it with the id of its work request."""
    made = await api.send("POST", CONTAINERS, BODY | {"displayName": name})
    assert made.status_code == 202, made.text
    return made.json(), made.headers["opc-work-request-id"]


async def test_a_container_is_read_listed_filtered_and_changed(keys: Keys) -> None:
    instance, _ = await create(keys.everything)
    container_id = instance["containers"][0]["containerId"]
    path = f"/20210415/containers/{container_id}"
    assert (await keys.everything.send("GET", path)).json()["displayName"] == "web"
    listed = (await keys.everything.send("GET", "/20210415/containers", query=QUERY)).json()
    assert [item["id"] for item in listed["items"]] == [container_id]
    for query in (
        f"{QUERY}&containerInstanceId={instance['id']}",
        f"{QUERY}&displayName=web",
        f"{QUERY}&lifecycleState=ACTIVE",
    ):
        found = await keys.everything.send("GET", "/20210415/containers", query=query)
        assert [item["id"] for item in found.json()["items"]] == [container_id]
    missing_name = await keys.everything.send(
        "GET", "/20210415/containers", query=f"{QUERY}&displayName=x"
    )
    assert missing_name.json()["items"] == []
    bad_state = await keys.everything.send(
        "GET", "/20210415/containers", query=f"{QUERY}&lifecycleState=NOPE"
    )
    assert bad_state.status_code == 400
    no_compartment = await keys.everything.send("GET", "/20210415/containers")
    assert no_compartment.status_code == 400
    sorted_list = await keys.everything.send(
        "GET", "/20210415/containers", query=f"{QUERY}&sortBy=x"
    )
    assert sorted_list.status_code == 400
    changed = await keys.everything.send(
        "PUT", path, {"displayName": "web2", "freeformTags": {"a": "b"}}
    )
    assert changed.status_code == 202
    assert (changed.json()["displayName"], changed.json()["freeformTags"]) == ("web2", {"a": "b"})
    assert (await keys.everything.send("GET", path)).json()["displayName"] == "web2"


async def test_a_deleted_container_cannot_change_and_has_no_logs(keys: Keys) -> None:
    instance, _ = await create(keys.everything)
    container_id = instance["containers"][0]["containerId"]
    path = f"/20210415/containers/{container_id}"
    logs = f"{path}/actions/retrieveLogs"
    assert (await keys.everything.send("POST", logs)).status_code == 200
    deleted = await keys.everything.send("DELETE", f"{CONTAINERS}/{instance['id']}")
    assert deleted.status_code == 202
    assert (await keys.everything.send("PUT", path, {"displayName": "x"})).status_code == 409
    assert (await keys.everything.send("POST", logs)).status_code == 404


async def test_the_logs_come_back_as_text_and_a_previous_run_is_refused(keys: Keys) -> None:
    instance, _ = await create(keys.everything)
    container_id = instance["containers"][0]["containerId"]
    logs = f"/20210415/containers/{container_id}/actions/retrieveLogs"
    text = await keys.everything.send("POST", logs, query="isPrevious=false")
    assert text.status_code == 200
    assert text.headers["content-type"].startswith("text/plain")
    assert "log of" in text.text
    previous = await keys.everything.send("POST", logs, query="isPrevious=true")
    assert previous.status_code == 400
    unknown = await keys.everything.send("POST", logs, query="isPrevious=maybe")
    assert unknown.status_code == 400


async def test_the_one_container_shape_is_listed_with_its_compartment(keys: Keys) -> None:
    listed = (await keys.everything.send("GET", SHAPES, query=QUERY)).json()
    assert [item["name"] for item in listed["items"]] == ["CI.Standard.Local.Flex"]
    assert (await keys.everything.send("GET", SHAPES)).status_code == 400
    assert (await keys.everything.send("GET", SHAPES, query=f"{QUERY}&sortBy=x")).status_code == 400


async def test_a_work_request_is_listed_filtered_read_and_paged(keys: Keys) -> None:
    instance, work = await create(keys.everything)
    await create(keys.everything, "web-2")
    listed = (await keys.everything.send("GET", WORK, query=QUERY)).json()["items"]
    assert work in [item["id"] for item in listed]
    succeeded = (await keys.everything.send("GET", WORK, query=f"{QUERY}&status=SUCCEEDED")).json()
    assert work in [item["id"] for item in succeeded["items"]]
    failed = (await keys.everything.send("GET", WORK, query=f"{QUERY}&status=FAILED")).json()
    assert failed["items"] == []
    bad_status = await keys.everything.send("GET", WORK, query=f"{QUERY}&status=NOPE")
    assert bad_status.status_code == 400
    by_id = (await keys.everything.send("GET", WORK, query=f"{QUERY}&workRequestId={work}")).json()
    assert [item["id"] for item in by_id["items"]] == [work]
    by_resource = (
        await keys.everything.send("GET", WORK, query=f"{QUERY}&resourceId={instance['id']}")
    ).json()
    assert work in [item["id"] for item in by_resource["items"]]
    by_domain = await keys.everything.send("GET", WORK, query=f"{QUERY}&availabilityDomain=x")
    assert by_domain.status_code == 400
    assert (await keys.everything.send("GET", WORK)).status_code == 400
    assert (await keys.everything.send("GET", WORK, query=f"{QUERY}&sortBy=x")).status_code == 400
    got = await keys.everything.send("GET", f"{WORK}/{work}")
    assert got.json()["status"] == "SUCCEEDED"
    logs = await keys.everything.send("GET", f"{WORK}/{work}/logs")
    assert isinstance(logs.json()["items"], list)
    errors = await keys.everything.send("GET", f"{WORK}/{work}/errors")
    assert errors.json() == {"items": []}
    assert (await keys.everything.send("GET", f"{WORK}/ocid1.x")).status_code == 404
    page_one = await keys.everything.send("GET", WORK, query=f"{QUERY}&limit=1")
    assert len(page_one.json()["items"]) == 1
    assert "opc-next-page" in page_one.headers


async def test_a_prefix_with_an_underscore_is_plain_text_for_instances_and_work(keys: Keys) -> None:
    await create(keys.everything, "teamXb")
    _, work = await create(keys.everything, "team_a")
    listed = (await keys.team.send("GET", CONTAINERS, query=QUERY)).json()
    assert [item["displayName"] for item in listed["items"]] == ["team_a"]
    seen = (await keys.team.send("GET", WORK, query=QUERY)).json()["items"]
    assert [item["id"] for item in seen] == [work]


async def test_a_key_with_no_prefix_sees_no_instance_and_no_work(keys: Keys) -> None:
    await create(keys.everything)
    assert (await keys.nothing.send("GET", CONTAINERS, query=QUERY)).json()["items"] == []
    assert (await keys.nothing.send("GET", WORK, query=QUERY)).json()["items"] == []
    assert (await keys.nothing.send("GET", f"{WORK}/ocid1.x")).status_code == 404


async def test_a_create_that_the_driver_refuses_is_a_400_and_one_that_fails_is_failed(
    keys: Keys,
) -> None:
    keys.box.errors["run"] = ContainerRefused("The total memory is used up.")
    refused = await keys.everything.send("POST", CONTAINERS, BODY | {"displayName": "web"})
    assert refused.status_code == 400
    assert "memory is used up" in refused.json()["message"]
    keys.box.errors["run"] = ContainerError("Docker could not start the box.")
    failed, work = await create(keys.everything, "web-3")
    assert failed["lifecycleState"] == "FAILED"
    assert (await keys.everything.send("GET", f"{WORK}/{work}")).json()["status"] == "FAILED"
    del keys.box.errors["run"]
    gone = await keys.everything.send("DELETE", f"{CONTAINERS}/{failed['id']}")
    assert gone.status_code == 202
    assert (await keys.everything.send("GET", f"{CONTAINERS}/{failed['id']}")).json()[
        "lifecycleState"
    ] == "DELETED"


async def test_a_create_is_refused_at_the_instance_limit_and_for_a_key_with_no_prefix(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_CONTAINERS_MAX_INSTANCES", "1")
    use_settings(
        OracleContainersSettings(oracle_containers_enabled=True, oracle_containers_max_instances=1)
    )
    await create(keys.everything, "web-4")
    full = await keys.everything.send("POST", CONTAINERS, BODY | {"displayName": "web-5"})
    assert full.status_code == 400
    assert "no more" in full.json()["message"]
    assert (await keys.nothing.send("POST", CONTAINERS, BODY)).status_code == 404


async def test_a_create_with_a_bad_retry_token_or_another_prefix_is_refused(keys: Keys) -> None:
    too_long = await keys.everything.send(
        "POST", CONTAINERS, BODY, headers={"opc-retry-token": "t" * 300}
    )
    assert too_long.status_code == 400
    outside = await keys.team.send("POST", CONTAINERS, BODY | {"displayName": "web"})
    assert outside.status_code == 400


async def test_an_instance_is_changed_and_its_name_must_keep_the_prefix(keys: Keys) -> None:
    instance, _ = await create(keys.team, "team_b")
    path = f"{CONTAINERS}/{instance['id']}"
    renamed = await keys.team.send("PUT", path, {"displayName": "team_c"})
    assert renamed.status_code == 202
    assert renamed.json()["displayName"] == "team_c"
    outside = await keys.team.send("PUT", path, {"displayName": "web"})
    assert outside.status_code == 400
    assert (await keys.everything.send("DELETE", path)).status_code == 202
    assert (await keys.everything.send("PUT", path, {"displayName": "team_d"})).status_code == 409


async def test_a_list_filters_by_state_name_and_domain(keys: Keys) -> None:
    instance, _ = await create(keys.everything, "web-6")
    by_state = await keys.everything.send("GET", CONTAINERS, query=f"{QUERY}&lifecycleState=ACTIVE")
    assert [item["id"] for item in by_state.json()["items"]] == [instance["id"]]
    other_state = await keys.everything.send(
        "GET", CONTAINERS, query=f"{QUERY}&lifecycleState=INACTIVE"
    )
    assert other_state.json()["items"] == []
    bad_state = await keys.everything.send("GET", CONTAINERS, query=f"{QUERY}&lifecycleState=NOPE")
    assert bad_state.status_code == 400
    by_name = await keys.everything.send("GET", CONTAINERS, query=f"{QUERY}&displayName=web-6")
    assert len(by_name.json()["items"]) == 1
    by_domain = await keys.everything.send(
        "GET", CONTAINERS, query=f"{QUERY}&availabilityDomain={instance['availabilityDomain']}"
    )
    assert len(by_domain.json()["items"]) == 1


async def test_an_instance_starts_stops_and_restarts_and_a_driver_error_is_failed(
    keys: Keys,
) -> None:
    instance, _ = await create(keys.everything, "web-7")
    path = f"{CONTAINERS}/{instance['id']}"
    assert (await keys.everything.send("POST", f"{path}/actions/start")).status_code == 409
    stopped = await keys.everything.send("POST", f"{path}/actions/stop")
    assert stopped.status_code == 202
    assert (await keys.everything.send("GET", path)).json()["lifecycleState"] == "INACTIVE"
    assert (await keys.everything.send("POST", f"{path}/actions/stop")).status_code == 409
    keys.box.errors["start"] = ContainerError("The box would not start.")
    assert (await keys.everything.send("POST", f"{path}/actions/start")).status_code == 202
    failed = (await keys.everything.send("GET", path)).json()
    assert (failed["lifecycleState"], failed["lifecycleDetails"]) == (
        "FAILED",
        "The box would not start.",
    )
    del keys.box.errors["start"]
    assert (await keys.everything.send("POST", f"{path}/actions/start")).status_code == 409
    keys.box.errors["stop"] = ContainerError("The box would not stop.")
    assert (await keys.everything.send("POST", f"{path}/actions/stop")).status_code == 409
    del keys.box.errors["stop"]
    restarted = await keys.everything.send("POST", f"{path}/actions/restart")
    assert restarted.status_code == 409
    assert (await keys.everything.send("GET", path)).json()["lifecycleState"] == "FAILED"


async def test_a_restart_that_the_driver_cannot_stop_is_failed(keys: Keys) -> None:
    instance, _ = await create(keys.everything, "web-8")
    path = f"{CONTAINERS}/{instance['id']}"
    keys.box.errors["stop"] = ContainerError("The box would not stop.")
    assert (await keys.everything.send("POST", f"{path}/actions/restart")).status_code == 202
    got = (await keys.everything.send("GET", path)).json()
    assert (got["lifecycleState"], got["lifecycleDetails"]) == ("FAILED", "The box would not stop.")
    del keys.box.errors["stop"]


async def test_a_delete_the_driver_refuses_leaves_the_instance_failed(keys: Keys) -> None:
    instance, _ = await create(keys.everything, "web-9")
    path = f"{CONTAINERS}/{instance['id']}"
    keys.box.errors["remove"] = ContainerError("The box is busy.")
    assert (await keys.everything.send("DELETE", path)).status_code == 202
    got = (await keys.everything.send("GET", path)).json()
    assert (got["lifecycleState"], got["lifecycleDetails"]) == ("FAILED", "The box is busy.")
    del keys.box.errors["remove"]


async def test_an_instance_moves_to_another_compartment_unless_deleted(keys: Keys) -> None:
    instance, _ = await create(keys.everything, "web-10")
    path = f"{CONTAINERS}/{instance['id']}"
    other = "ocid1.compartment.oc1..other"
    moved = await keys.everything.send(
        "POST", f"{path}/actions/changeCompartment", {"compartmentId": other}
    )
    assert moved.status_code == 202
    assert (await keys.everything.send("GET", path)).json()["compartmentId"] == other
    await keys.everything.send("DELETE", path)
    gone = await keys.everything.send(
        "POST", f"{path}/actions/changeCompartment", {"compartmentId": QUERY}
    )
    assert gone.status_code == 409


async def test_a_container_is_listed_by_domain_and_changed_in_parts(keys: Keys) -> None:
    instance, _ = await create(keys.everything, "web-11")
    container_id = instance["containers"][0]["containerId"]
    path = f"/20210415/containers/{container_id}"
    by_domain = await keys.everything.send(
        "GET",
        "/20210415/containers",
        query=f"{QUERY}&availabilityDomain={instance['availabilityDomain']}",
    )
    assert [item["id"] for item in by_domain.json()["items"]] == [container_id]
    only_name = await keys.everything.send("PUT", path, {"displayName": "web-12"})
    assert only_name.json()["displayName"] == "web-12"
    only_tags = await keys.everything.send("PUT", path, {"freeformTags": {"a": "b"}})
    assert only_tags.json()["freeformTags"] == {"a": "b"}
    only_defined = await keys.everything.send("PUT", path, {"definedTags": {"ns": {"k": "v"}}})
    assert only_defined.json()["definedTags"] == {"ns": {"k": "v"}}
    repeated = await keys.everything.send(
        "GET", "/20210415/containers", query=f"{QUERY}&displayName=a&displayName=b"
    )
    assert repeated.status_code == 400


async def test_a_container_with_no_box_has_empty_logs_and_a_driver_log_error_is_a_400(
    keys: Keys,
) -> None:
    keys.box.errors["run"] = ContainerError("Docker could not start the box.")
    instance, _ = await create(keys.everything, "web-13")
    del keys.box.errors["run"]
    container_id = instance["containers"][0]["containerId"]
    logs = f"/20210415/containers/{container_id}/actions/retrieveLogs"
    empty = await keys.everything.send("POST", logs)
    assert (empty.status_code, empty.text) == (200, "")
    healthy, _ = await create(keys.everything, "web-14")
    healthy_logs = (
        f"/20210415/containers/{healthy['containers'][0]['containerId']}/actions/retrieveLogs"
    )
    keys.box.errors["logs"] = ContainerError("The box has no log.")
    refused = await keys.everything.send("POST", healthy_logs)
    assert refused.status_code == 400
    assert refused.json()["message"] == "The box has no log."
    del keys.box.errors["logs"]


async def test_unknown_containers_and_instances_are_not_found(keys: Keys) -> None:
    assert (await keys.everything.send("GET", "/20210415/containers/ocid1.x")).status_code == 404
    assert (await keys.everything.send("GET", f"{CONTAINERS}/ocid1.x")).status_code == 404
    repeated = await keys.everything.send("GET", CONTAINERS, query=f"{QUERY}&compartmentId=x")
    assert repeated.status_code == 400


async def test_a_deleted_container_shows_its_termination_and_cannot_be_deleted_twice(
    keys: Keys,
) -> None:
    instance, _ = await create(keys.everything, "web-15")
    container_id = instance["containers"][0]["containerId"]
    path = f"{CONTAINERS}/{instance['id']}"
    assert (await keys.everything.send("DELETE", path)).status_code == 202
    gone = (await keys.everything.send("GET", f"/20210415/containers/{container_id}")).json()
    assert "timeTerminated" in gone
    assert (await keys.everything.send("DELETE", path)).status_code == 409


async def test_a_restart_whose_start_fails_is_failed(keys: Keys) -> None:
    instance, _ = await create(keys.everything, "web-16")
    path = f"{CONTAINERS}/{instance['id']}"
    keys.box.errors["start"] = ContainerError("The box would not start.")
    assert (await keys.everything.send("POST", f"{path}/actions/restart")).status_code == 202
    got = (await keys.everything.send("GET", path)).json()
    assert (got["lifecycleState"], got["lifecycleDetails"]) == (
        "FAILED",
        "The box would not start.",
    )
    del keys.box.errors["start"]
