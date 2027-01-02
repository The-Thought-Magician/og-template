"""Compute Engine machines, through `google_vms.answer` with the database and a fake box: a
machine-type change, the
box it makes again, the strict flags, and the disk of a box made from a stored body. Only the Google
sign-in and the
container driver are stubbed."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import google_vms, google_vms_calls
from app.cloud.compute import google_vms_run as run
from app.cloud.compute.amazon_containers_common import use_driver
from app.cloud.compute.google_vms_spec import clean_from_row, clean_instance
from app.cloud.compute.settings_google_vms import GoogleVmsSettings
from app.cloud.containers import ContainerDriver, ContainerError, ContainerSettings
from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND
from app.config import Settings

IMAGES = '{"debian-12": "local/debian:12"}'
ZONE = "us-central1-a"
BASE = f"/compute/v1/projects/proj-one/zones/{ZONE}/instances"


@dataclass
class FakeBox:
    """A driver that keeps its boxes in a dict. It records each spec it was asked to run."""

    settings: ContainerSettings = field(
        default_factory=lambda: ContainerSettings(
            cloud_run_containers=True,
            container_max_memory_mb=16384,
            container_total_memory_mb=65536,
        )
    )
    boxes: dict[str, bool] = field(default_factory=dict)
    specs: list[Any] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    volumes: set[str] = field(default_factory=set)
    # A driver message to refuse every call with, when it is not empty.
    fail: str = ""

    def _check(self) -> None:
        if self.fail:
            raise ContainerError(self.fail)

    async def run(self, spec: Any) -> None:
        self._check()
        self.specs.append(spec)
        # The driver names the box with this server's prefix, and every later call uses that name.
        self.boxes[self.settings.container_name_prefix + spec.name] = True

    async def start(self, ref: str) -> None:
        self._check()
        self.boxes[ref] = True

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self._check()
        self.boxes[ref] = False

    async def remove(self, ref: str) -> None:
        self._check()
        self.removed.append(ref)
        self.boxes.pop(ref, None)

    async def inspect(self, ref: str) -> dict[str, bool]:
        self._check()
        if ref not in self.boxes:
            raise ContainerError(NOT_FOUND)
        return {"running": self.boxes[ref]}

    async def logs(self, ref: str, tail: int) -> str:
        self._check()
        return ""

    async def volume_create(self, short: str, size_mb: int) -> None:
        self._check()
        self.volumes.add(short)

    async def volume_remove(self, short: str) -> None:
        self._check()
        if short not in self.volumes:
            raise ContainerError(NO_VOLUME)
        self.volumes.discard(short)


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBox]:
    fake = FakeBox()
    use_driver(cast(ContainerDriver, fake))
    google_vms_calls.use_settings(
        GoogleVmsSettings(google_vms_enabled=True, google_vms_images=IMAGES, google_vms_zones=ZONE)
    )

    async def caller(call: Call, service: str) -> SimpleNamespace:
        return SimpleNamespace(key_id="test-key", vm_prefix="web")

    monkeypatch.setattr(google_vms.auth, "google_caller", caller)
    yield fake
    use_driver(None)
    google_vms_calls.use_settings(None)


def body(name: str = "web-1", machine: str = "e2-small", **extra: Any) -> dict[str, Any]:
    base = {
        "name": name,
        "machineType": f"zones/{ZONE}/machineTypes/{machine}",
        "disks": [
            {
                "boot": True,
                "initializeParams": {
                    "sourceImage": "projects/debian-cloud/global/images/family/debian-12",
                    "diskSizeGb": 1,
                },
            }
        ],
    }
    base.update(extra)
    return base


async def send(
    cloud: FastAPI,
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    query: str = "",
) -> Any:
    """One call through the module's door, in one transaction. A refusal is raised as `Refused`."""
    raw = b"" if payload is None else json.dumps(payload).encode()
    request = Request(
        method=method, raw_path=path, query=query, headers={}, body=raw, request_id="req-1"
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        return await google_vms.answer(call)


async def test_a_new_machine_type_on_a_stopped_machine_starts_a_box_with_its_limits(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    assert box.specs[-1].memory_mb == 2048
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/stop")
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{BASE}/web-1/setMachineType",
        {"machineType": f"zones/{ZONE}/machineTypes/e2-medium"},
    )
    assert box.removed, "the stopped box keeps its old limits, so it is removed"
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/start")
    assert box.specs[-1].memory_mb == 4096
    assert box.specs[-1].cpus == 1.0


async def test_a_machine_type_change_on_a_running_machine_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{BASE}/web-1/setMachineType",
            {"machineType": f"zones/{ZONE}/machineTypes/e2-medium"},
        )
    assert refused.value.status == 400
    assert not box.removed


async def test_a_deletion_protection_given_as_text_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body(deletionProtection="false"))
    assert refused.value.status == 400
    assert not box.specs


def test_a_stored_body_without_a_disk_size_gets_the_configured_disk_again() -> None:
    cfg = GoogleVmsSettings(
        google_vms_enabled=True, google_vms_images=IMAGES, google_vms_disk_mb=3072
    )
    stored = clean_instance(body(), ZONE, cfg).body
    del stored["disks"][0]["initializeParams"]["diskSizeGb"]
    assert clean_from_row(stored, "e2-small", cfg).disk_mb == 3072
    stored["disks"][0]["initializeParams"]["diskSizeGb"] = None
    assert clean_from_row(stored, "e2-small", cfg).disk_mb == 3072


async def test_a_call_for_a_machine_that_is_not_ours_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/other-1/stop")
    assert refused.value.status == 404


ZONE_BASE = f"/compute/v1/projects/proj-one/zones/{ZONE}"
ZONE_KEY = f"zones/{ZONE}"
OPERATION = "operation-" + "a" * 32


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/compute/v1/projects/proj-one"),
        ("GET", "/compute/v1/projects/proj-one/regions/us-central1"),
        ("GET", "/compute/v1/projects/BAD/zones"),
        ("GET", "/compute/v1/projects/proj-one/aggregated/disks"),
        ("POST", "/compute/v1/projects/proj-one/aggregated/instances"),
        ("POST", "/compute/v1/projects/proj-one/zones"),
        ("GET", "/compute/v1/projects/proj-one/zones/BAD"),
        ("POST", ZONE_BASE),
        ("GET", f"{ZONE_BASE}/disks"),
        ("PATCH", BASE),
        ("GET", f"{BASE}/web-1/a/b"),
        ("GET", f"{BASE}/BAD_NAME"),
        ("POST", f"{BASE}/web-1"),
        ("GET", f"{BASE}/web-1/start"),
        ("POST", f"{BASE}/web-1/unknownAction"),
        ("GET", f"{ZONE_BASE}/machineTypes/e2-small/x"),
        ("POST", f"{ZONE_BASE}/machineTypes"),
        ("POST", f"{ZONE_BASE}/operations"),
        ("GET", f"{ZONE_BASE}/operations/BAD"),
        ("GET", f"{ZONE_BASE}/operations/{OPERATION}/x"),
        ("PUT", f"{ZONE_BASE}/operations/{OPERATION}"),
        ("GET", f"{ZONE_BASE}/operations/{OPERATION}/wait"),
    ],
)
async def test_a_path_that_names_no_call_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox, method: str, path: str
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, method, path)
    assert refused.value.status == 404


async def test_the_machines_are_refused_while_their_switch_is_off(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    google_vms_calls.use_settings(GoogleVmsSettings(google_vms_enabled=False))
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", BASE)
    assert refused.value.status == 400


async def test_zones_and_machine_types_are_listed_and_read(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    zone = json.loads(bytes((await send(cloud, cloud_settings, "GET", ZONE_BASE)).body))
    assert zone["name"] == ZONE
    zones = json.loads(
        bytes(
            (await send(cloud, cloud_settings, "GET", "/compute/v1/projects/proj-one/zones")).body
        )
    )
    assert [item["name"] for item in zones["items"]] == [ZONE]
    types = json.loads(
        bytes((await send(cloud, cloud_settings, "GET", f"{ZONE_BASE}/machineTypes")).body)
    )
    assert "e2-small" in {item["name"] for item in types["items"]}
    one = await send(cloud, cloud_settings, "GET", f"{ZONE_BASE}/machineTypes/e2-small")
    assert json.loads(bytes(one.body))["name"] == "e2-small"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{ZONE_BASE}/machineTypes/no-such-type")
    assert refused.value.status == 404
    aggregated = await send(
        cloud, cloud_settings, "GET", "/compute/v1/projects/proj-one/aggregated/machineTypes"
    )
    assert ZONE_KEY in json.loads(bytes(aggregated.body))["items"]
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "GET", "/compute/v1/projects/proj-one/zones/europe-west1-b"
        )
    assert refused.value.status == 404


async def test_instances_are_listed_and_read_in_every_scope(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    listed = await send(cloud, cloud_settings, "GET", BASE)
    assert json.loads(bytes(listed.body))["items"]
    everywhere = await send(
        cloud, cloud_settings, "GET", "/compute/v1/projects/proj-one/aggregated/instances"
    )
    assert json.loads(bytes(everywhere.body))
    got = await send(cloud, cloud_settings, "GET", f"{BASE}/web-1")
    assert json.loads(bytes(got.body))["name"] == "web-1"
    updated = await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body())
    assert updated.status_code == 200


async def test_an_instance_is_started_reset_and_deleted_through_its_operations(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    stopped = json.loads(
        bytes((await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/stop")).body)
    )
    name = stopped["name"]
    fetched = await send(cloud, cloud_settings, "GET", f"{ZONE_BASE}/operations/{name}")
    assert json.loads(bytes(fetched.body))["name"] == name
    waited = await send(cloud, cloud_settings, "POST", f"{ZONE_BASE}/operations/{name}/wait")
    assert json.loads(bytes(waited.body))["name"] == name
    listed = json.loads(
        bytes((await send(cloud, cloud_settings, "GET", f"{ZONE_BASE}/operations")).body)
    )
    assert listed["items"]
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/start")
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/reset")
    deleted = await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert deleted.status_code == 200
    await send(cloud, cloud_settings, "DELETE", f"{ZONE_BASE}/operations/{name}")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{ZONE_BASE}/operations/{name}")
    assert refused.value.status == 404


async def test_a_later_action_is_refused_by_name_after_the_machine_is_found(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/setName")
    assert refused.value.status == 501
    assert "setName" in refused.value.message
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/other-1/setName")
    assert refused.value.status == 404


async def test_the_serial_port_reads_from_a_start_position(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    reply = await send(cloud, cloud_settings, "GET", f"{BASE}/web-1/serialPort")
    assert json.loads(bytes(reply.body))["start"] == 0


async def test_an_insert_is_refused_for_a_name_the_key_may_not_use_or_a_taken_name(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body(name="other-1"))
    assert refused.value.status == 403
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body())
    assert refused.value.status == 409


async def test_an_insert_is_refused_past_the_most_machines_allowed(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    google_vms_calls.use_settings(
        GoogleVmsSettings(
            google_vms_enabled=True,
            google_vms_images=IMAGES,
            google_vms_zones=ZONE,
            google_vms_max=1,
        )
    )
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", BASE, body(name="web-2"))
    assert refused.value.status == 429


async def test_the_default_settings_are_read_when_none_are_set(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    google_vms_calls.use_settings(None)
    assert isinstance(google_vms_calls.settings(), GoogleVmsSettings)
    assert google_vms_calls.settings() is google_vms_calls.settings()


async def test_labels_tags_and_metadata_are_edited_and_a_stale_fingerprint_is_refused(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/setLabels", {"labels": {"env": "dev"}})
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/setTags", {"items": ["web"]})
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{BASE}/web-1/setMetadata",
        {"items": [{"key": "a", "value": "b"}]},
    )
    for action, field_name in (
        ("setLabels", "labelFingerprint"),
        ("setTags", "fingerprint"),
        ("setMetadata", "fingerprint"),
    ):
        with pytest.raises(Refused) as refused:
            await send(
                cloud, cloud_settings, "POST", f"{BASE}/web-1/{action}", {field_name: "stale"}
            )
        assert refused.value.status == 400


async def test_a_machine_type_changes_only_while_stopped(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/stop")
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body(machine="e2-medium"))
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/start")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body(machine="e2-small"))
    assert refused.value.status == 400


async def test_an_update_is_refused_for_a_rename_or_a_new_disk(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body(name="web-2"))
    assert refused.value.status == 501
    bigger = body()
    bigger["disks"][0]["initializeParams"]["diskSizeGb"] = 2
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", bigger)
    assert refused.value.status == 501


async def test_deletion_protection_is_set_by_a_flag_and_blocks_the_delete(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{BASE}/web-1/setDeletionProtection",
            query="deletionProtection=maybe",
        )
    assert refused.value.status == 400
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{BASE}/web-1/setDeletionProtection",
        query="deletionProtection=true",
    )
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert refused.value.status == 400
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{BASE}/web-1/setDeletionProtection",
        query="deletionProtection=false",
    )
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert box.removed


async def test_the_serial_port_is_read_from_a_start_position(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{BASE}/web-1/serialPort", query="start=x")
    assert refused.value.status == 400
    reply = await send(cloud, cloud_settings, "GET", f"{BASE}/web-1/serialPort", query="start=1")
    assert json.loads(bytes(reply.body))["start"] == 1


async def test_a_deleted_operation_is_gone_and_deleting_one_that_is_not_there_is_empty(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    reply = await send(cloud, cloud_settings, "DELETE", f"{ZONE_BASE}/operations/{OPERATION}")
    assert reply.status_code == 204


def test_the_refusal_is_rendered_in_googles_error_shape() -> None:
    response = google_vms.render(Refused("NOT_FOUND", "gone", 404), "req-1")
    assert response.status_code == 404
    assert json.loads(bytes(response.body))["error"]["status"] == "NOT_FOUND"


def test_the_router_claims_only_the_compute_projects_path() -> None:
    assert google_vms.matches("/compute/v1/projects/proj-one/zones", "", {})
    assert not google_vms.matches("/compute/v1/other", "", {})


async def test_the_driver_refusals_become_the_cloud_refusal(box: FakeBox) -> None:
    box.fail = "driver said no"
    for call in (
        lambda: run.start("web-1"),
        lambda: run.stop("web-1", 10),
        lambda: run.logs("web-1", 5),
        lambda: run.state("web-1"),
        lambda: run.remove("web-1"),
        lambda: run.remove_volume("web-1-disk"),
        lambda: run.make(cast(Any, SimpleNamespace(name="web-1")), {}),
    ):
        with pytest.raises(Refused) as refused:
            await call()
        assert refused.value.status == 400
        assert refused.value.message == "driver said no"


async def test_the_missing_box_and_volume_are_nothing_to_remove(box: FakeBox) -> None:
    box.fail = NOT_FOUND
    assert await run.logs("web-1", 5) == ""
    assert await run.state("web-1") == run.ABSENT
    await run.remove("web-1")
    box.fail = NO_VOLUME
    await run.remove_volume("web-1-disk")


async def test_a_box_state_is_read_as_running_or_stopped_or_absent(box: FakeBox) -> None:
    full = box.settings.container_name_prefix + "web-1"
    box.boxes[full] = True
    assert await run.state("web-1") == run.RUNNING
    box.boxes[full] = False
    assert await run.state("web-1") == run.STOPPED
    assert await run.state("web-2") == run.ABSENT


async def test_a_box_is_made_with_its_disks_and_the_switch_is_checked(
    box: FakeBox,
) -> None:
    await run.make(cast(Any, SimpleNamespace(name="web-1")), {"web-1-disk": 100})
    assert "web-1-disk" in box.volumes
    box.settings = ContainerSettings(cloud_run_containers=False)
    assert await run.state("web-1") is None
    with pytest.raises(Refused) as refused:
        run.require_box()
    assert refused.value.status == 400


async def test_the_start_stop_and_reset_states_are_checked(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/start")
    assert refused.value.status == 400
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/stop")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/stop")
    assert refused.value.status == 400
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/reset")
    assert any(box.boxes.values())
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/resume")
    assert refused.value.status == 501


async def test_a_machine_type_is_dropped_only_when_it_changes_and_has_a_box(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    await send(cloud, cloud_settings, "POST", BASE, body())
    await send(cloud, cloud_settings, "POST", f"{BASE}/web-1/stop")
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{BASE}/web-1/setMachineType",
        {"machineType": f"zones/{ZONE}/machineTypes/e2-small"},
    )
    assert not box.removed
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{BASE}/web-1/setMachineType",
        {"machineType": f"zones/{ZONE}/machineTypes/e2-medium"},
    )
    assert len(box.removed) == 1
    await send(cloud, cloud_settings, "PUT", f"{BASE}/web-1", body(machine="e2-small"))
    assert len(box.removed) == 1
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert len(box.removed) == 1


async def test_the_extra_disks_volumes_are_removed_with_the_machine(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    disk = {"boot": False, "initializeParams": {"diskSizeGb": 1}}
    await send(cloud, cloud_settings, "POST", BASE, body(disks=[body()["disks"][0], disk]))
    assert len(box.volumes) == 1
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/web-1")
    assert not box.volumes


async def test_the_list_pages_by_name_and_refuses_a_page_size_that_is_not_a_number(
    cloud: FastAPI, cloud_settings: Settings, box: FakeBox
) -> None:
    for name in ("web-1", "web-2", "web-3"):
        await send(cloud, cloud_settings, "POST", BASE, body(name=name))
    first = json.loads(
        bytes((await send(cloud, cloud_settings, "GET", BASE, query="maxResults=2")).body)
    )
    assert [item["name"] for item in first["items"]] == ["web-1", "web-2"]
    assert first["nextPageToken"] == "web-2"
    second = json.loads(
        bytes(
            (
                await send(cloud, cloud_settings, "GET", BASE, query="maxResults=2&pageToken=web-2")
            ).body
        )
    )
    assert [item["name"] for item in second["items"]] == ["web-3"]
    assert "nextPageToken" not in second
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", BASE, query="maxResults=many")
    assert refused.value.status == 400
