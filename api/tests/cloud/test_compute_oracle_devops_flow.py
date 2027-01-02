"""OCI DevOps from start to end, through `oracle_devops.answer` with the database: a project, a
pipeline and a stage are made, read, changed, listed and deleted; their limits and refusals are
checked; and the paths that name nothing are refused. The `devops` fixture and `send` come from
test_compute_oracle_devops_more."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.compute import oracle_devops
from app.cloud.compute.tables_oracle_devops import OciBuildStage
from app.config import Settings

from .secrets_support import store_key
from .test_compute_oracle_devops_more import COMPARTMENT, devops, json_of, send  # noqa: F401
from .topics_oracle_support import oracle_app  # noqa: F401


def items_of(response: Any) -> Any:
    """The items of a collection, as Oracle's SDK reads them."""
    return json_of(response)["items"]


PROJECTS = "/20210630/projects"
PIPELINES = "/20210630/buildPipelines"
STAGES = "/20210630/buildPipelineStages"
OTHER = "tenancy-2/user-2/fp"


async def create(app: FastAPI, cloud_settings: Settings, path: str, payload: Any) -> Any:
    return json_of(await send(app, cloud_settings, "POST", path, payload))


async def refused(
    app: FastAPI, cloud_settings: Settings, method: str, path: str, payload: object = None
) -> Refused:
    with pytest.raises(Refused) as error:
        await send(app, cloud_settings, method, path, payload)
    return error.value


async def test_a_project_is_made_read_changed_and_deleted(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    made = await create(
        devops,
        cloud_settings,
        PROJECTS,
        {
            "name": "team_a",
            "compartmentId": COMPARTMENT,
            "description": "first",
            "freeformTags": {"env": "dev"},
        },
    )
    assert made["description"] == "first"
    assert made["freeformTags"] == {"env": "dev"}
    got = json_of(await send(devops, cloud_settings, "GET", f"{PROJECTS}/{made['id']}"))
    assert got["name"] == "team_a"
    changed = json_of(
        await send(
            devops,
            cloud_settings,
            "PUT",
            f"{PROJECTS}/{made['id']}",
            {
                "name": "team_a",
                "description": "second",
                "freeformTags": {"env": "prod"},
                "definedTags": {"ns": {"k": "v"}},
            },
        )
    )
    assert changed["description"] == "second"
    assert changed["freeformTags"] == {"env": "prod"}
    assert changed["definedTags"] == {"ns": {"k": "v"}}
    cleared = json_of(
        await send(devops, cloud_settings, "PUT", f"{PROJECTS}/{made['id']}", {"description": ""})
    )
    assert cleared["description"] == ""
    deleted = await send(devops, cloud_settings, "DELETE", f"{PROJECTS}/{made['id']}")
    assert deleted.status_code == 204
    assert (await refused(devops, cloud_settings, "GET", f"{PROJECTS}/{made['id']}")).status == 404


async def test_a_project_update_refuses_notifications_and_a_name_outside_the_prefix(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    made = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_b", "compartmentId": COMPARTMENT}
    )
    path = f"{PROJECTS}/{made['id']}"
    later = await refused(devops, cloud_settings, "PUT", path, {"notificationConfig": {"on": True}})
    assert (later.code, later.status) == ("NotSupported", 400)
    denied = await refused(devops, cloud_settings, "PUT", path, {"name": "other"})
    assert denied.status == 403


async def test_a_project_renamed_to_a_taken_name_is_a_conflict(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    await create(devops, cloud_settings, PROJECTS, {"name": "team_c", "compartmentId": COMPARTMENT})
    other = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_d", "compartmentId": COMPARTMENT}
    )
    clash = await refused(
        devops, cloud_settings, "PUT", f"{PROJECTS}/{other['id']}", {"name": "team_c"}
    )
    assert clash.status == 409


async def test_a_project_with_a_pipeline_is_deleted_after_the_pipeline(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_e", "compartmentId": COMPARTMENT}
    )
    pipeline = await create(
        devops, cloud_settings, PIPELINES, {"displayName": "team_e1", "projectId": project["id"]}
    )
    conflict = await refused(devops, cloud_settings, "DELETE", f"{PROJECTS}/{project['id']}")
    assert conflict.status == 409
    assert (
        await send(devops, cloud_settings, "DELETE", f"{PIPELINES}/{pipeline['id']}")
    ).status_code == 204
    assert (
        await send(devops, cloud_settings, "DELETE", f"{PROJECTS}/{project['id']}")
    ).status_code == 204


async def test_the_project_list_keeps_to_the_compartment_and_its_limit(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    for name in ("team_f1", "team_f2", "team_f3"):
        await create(devops, cloud_settings, PROJECTS, {"name": name, "compartmentId": COMPARTMENT})
    query = f"compartmentId={COMPARTMENT}"
    two = items_of(await send(devops, cloud_settings, "GET", PROJECTS, query=f"{query}&limit=2"))
    assert len(two) == 2
    one = items_of(await send(devops, cloud_settings, "GET", PROJECTS, query=f"{query}&limit=0"))
    assert len(one) == 1
    assert items_of(await send(devops, cloud_settings, "GET", PROJECTS)) == []
    with pytest.raises(Refused) as not_a_number:
        await send(devops, cloud_settings, "GET", PROJECTS, query=f"{query}&limit=many")
    assert not_a_number.value.status == 400


async def test_a_project_with_notifications_is_refused_on_create(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    error = await refused(
        devops,
        cloud_settings,
        "POST",
        PROJECTS,
        {"name": "team_g", "compartmentId": COMPARTMENT, "notificationConfig": {"on": True}},
    )
    assert (error.code, error.status) == ("NotSupported", 400)


async def test_a_pipeline_is_made_read_changed_listed_and_deleted(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_h", "compartmentId": COMPARTMENT}
    )
    made = await create(
        devops,
        cloud_settings,
        PIPELINES,
        {
            "displayName": "team_h1",
            "projectId": project["id"],
            "description": "build it",
            "buildPipelineParameters": {"items": [{"name": "a", "defaultValue": "v"}]},
            "freeformTags": {"k": "v"},
        },
    )
    assert made["projectId"] == project["id"]
    assert made["compartmentId"] == COMPARTMENT
    assert made["buildPipelineParameters"]["items"] == [
        {"name": "a", "defaultValue": "v", "description": ""}
    ]
    path = f"{PIPELINES}/{made['id']}"
    got = json_of(await send(devops, cloud_settings, "GET", path))
    assert got["displayName"] == "team_h1"
    changed = json_of(
        await send(
            devops,
            cloud_settings,
            "PUT",
            path,
            {
                "displayName": "team_h2",
                "description": "",
                "buildPipelineParameters": {"items": []},
                "freeformTags": {},
            },
        )
    )
    assert (changed["displayName"], changed["description"]) == ("team_h2", "")
    assert changed["buildPipelineParameters"] == {"items": []}
    listed = items_of(
        await send(devops, cloud_settings, "GET", PIPELINES, query=f"projectId={project['id']}")
    )
    assert [item["displayName"] for item in listed] == ["team_h2"]
    assert (await send(devops, cloud_settings, "DELETE", path)).status_code == 204
    assert (await refused(devops, cloud_settings, "GET", path)).status == 404


async def test_a_pipeline_refuses_an_unknown_project_a_bad_parameter_and_a_name_outside(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    missing = await refused(
        devops,
        cloud_settings,
        "POST",
        PIPELINES,
        {"displayName": "team_i1", "projectId": "ocid1.x"},
    )
    assert missing.status == 404
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_i", "compartmentId": COMPARTMENT}
    )
    bad = await refused(
        devops,
        cloud_settings,
        "POST",
        PIPELINES,
        {
            "displayName": "team_i2",
            "projectId": project["id"],
            "buildPipelineParameters": {"items": "x"},
        },
    )
    assert bad.status == 400
    outside = await refused(
        devops,
        cloud_settings,
        "POST",
        PIPELINES,
        {"displayName": "other", "projectId": project["id"]},
    )
    assert outside.status == 403
    pipeline = await create(
        devops, cloud_settings, PIPELINES, {"displayName": "team_i3", "projectId": project["id"]}
    )
    renamed = await refused(
        devops, cloud_settings, "PUT", f"{PIPELINES}/{pipeline['id']}", {"displayName": "other"}
    )
    assert renamed.status == 403


async def test_a_stage_is_made_read_changed_listed_and_deleted(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_j", "compartmentId": COMPARTMENT}
    )
    pipeline = await create(
        devops, cloud_settings, PIPELINES, {"displayName": "team_j1", "projectId": project["id"]}
    )
    made = await create(
        devops,
        cloud_settings,
        STAGES,
        {
            "displayName": "team_j2",
            "buildPipelineId": pipeline["id"],
            "description": "compile",
            "image": "alpine:3",
            "buildSpecFile": "build.json",
            "stageExecutionTimeoutInSeconds": 120,
            "freeformTags": {"k": "v"},
        },
    )
    assert made["buildPipelineStageType"] == "BUILD"
    assert made["buildPipelineId"] == pipeline["id"]
    assert made["projectId"] == project["id"]
    assert made["image"] == "alpine:3"
    assert made["stageExecutionTimeoutInSeconds"] == 120
    path = f"{STAGES}/{made['id']}"
    got = json_of(await send(devops, cloud_settings, "GET", path))
    assert got["displayName"] == "team_j2"
    changed = json_of(
        await send(
            devops,
            cloud_settings,
            "PUT",
            path,
            {"displayName": "team_j3", "description": "", "image": "debian:12", "freeformTags": {}},
        )
    )
    assert (changed["displayName"], changed["image"], changed["description"]) == (
        "team_j3",
        "debian:12",
        "",
    )
    assert changed["buildSpecFile"] == "build.json"
    listed = items_of(
        await send(devops, cloud_settings, "GET", STAGES, query=f"buildPipelineId={pipeline['id']}")
    )
    assert [item["displayName"] for item in listed] == ["team_j3"]
    assert (await send(devops, cloud_settings, "DELETE", path)).status_code == 204
    assert (await refused(devops, cloud_settings, "GET", path)).status == 404


async def test_a_stage_refuses_another_type_an_unknown_field_and_a_bad_timeout(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_k", "compartmentId": COMPARTMENT}
    )
    pipeline = await create(
        devops, cloud_settings, PIPELINES, {"displayName": "team_k1", "projectId": project["id"]}
    )
    base = {"displayName": "team_k2", "buildPipelineId": pipeline["id"]}
    other_type = await refused(
        devops, cloud_settings, "POST", STAGES, base | {"buildPipelineStageType": "WAIT"}
    )
    assert (other_type.code, other_type.status) == ("NotSupported", 400)
    unknown = await refused(devops, cloud_settings, "POST", STAGES, base | {"unknownField": 1})
    assert unknown.code == "NotSupported"
    short = await refused(
        devops, cloud_settings, "POST", STAGES, base | {"stageExecutionTimeoutInSeconds": 5}
    )
    assert short.status == 400
    empty_image = await refused(devops, cloud_settings, "POST", STAGES, base | {"image": ""})
    assert empty_image.status == 400
    no_pipeline = await refused(
        devops,
        cloud_settings,
        "POST",
        STAGES,
        {"displayName": "team_k3", "buildPipelineId": "ocid1.x"},
    )
    assert no_pipeline.status == 404
    stage = await create(devops, cloud_settings, STAGES, base)
    later = await refused(
        devops, cloud_settings, "PUT", f"{STAGES}/{stage['id']}", {"unknownField": 1}
    )
    assert later.code == "NotSupported"
    outside = await refused(
        devops, cloud_settings, "PUT", f"{STAGES}/{stage['id']}", {"displayName": "other"}
    )
    assert outside.status == 403


async def test_the_pipeline_and_stage_limits_are_enforced(
    devops: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_DEVOPS_MAX_PIPELINES", "1")
    monkeypatch.setenv("ORACLE_DEVOPS_MAX_STAGES", "1")
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_l", "compartmentId": COMPARTMENT}
    )
    pipeline = await create(
        devops, cloud_settings, PIPELINES, {"displayName": "team_l1", "projectId": project["id"]}
    )
    full = await refused(
        devops,
        cloud_settings,
        "POST",
        PIPELINES,
        {"displayName": "team_l2", "projectId": project["id"]},
    )
    assert full.code == "LimitExceeded"
    await create(
        devops,
        cloud_settings,
        STAGES,
        {"displayName": "team_l3", "buildPipelineId": pipeline["id"]},
    )
    full_stages = await refused(
        devops,
        cloud_settings,
        "POST",
        STAGES,
        {"displayName": "team_l4", "buildPipelineId": pipeline["id"]},
    )
    assert full_stages.code == "LimitExceeded"


async def test_the_project_limit_is_enforced(
    devops: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_DEVOPS_MAX_PROJECTS", "1")
    await create(
        devops, cloud_settings, PROJECTS, {"name": "team_m1", "compartmentId": COMPARTMENT}
    )
    full = await refused(
        devops, cloud_settings, "POST", PROJECTS, {"name": "team_m2", "compartmentId": COMPARTMENT}
    )
    assert (full.code, full.status) == ("LimitExceeded", 400)


async def test_pipeline_and_stage_lists_without_a_parent_are_empty(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    assert items_of(await send(devops, cloud_settings, "GET", PIPELINES)) == []
    assert items_of(await send(devops, cloud_settings, "GET", STAGES)) == []


async def test_build_runs_answer_only_the_refusals(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    assert items_of(await send(devops, cloud_settings, "GET", "/20210630/buildRuns")) == []
    missing = await refused(devops, cloud_settings, "GET", "/20210630/buildRuns/ocid1.x")
    assert missing.status == 404
    wrong = await refused(devops, cloud_settings, "DELETE", "/20210630/buildRuns/ocid1.x")
    assert wrong.status == 405
    cancel = await refused(
        devops, cloud_settings, "POST", "/20210630/buildRuns/ocid1.x/actions/cancel"
    )
    assert cancel.status == 404


async def test_a_path_that_names_nothing_or_takes_another_method_is_refused(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    assert (await refused(devops, cloud_settings, "GET", "/20210630/nothing")).status == 404
    assert (await refused(devops, cloud_settings, "PUT", PROJECTS, {})).status == 405
    assert (await refused(devops, cloud_settings, "DELETE", PROJECTS)).status == 405
    assert (await refused(devops, cloud_settings, "POST", f"{PROJECTS}/ocid1.x", {})).status == 405
    assert (await refused(devops, cloud_settings, "GET", f"{PROJECTS}/ocid1.x/extra")).status == 404


async def test_a_body_that_is_not_an_object_is_refused(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    error = await refused(devops, cloud_settings, "POST", PROJECTS, [])
    assert error.status == 400


async def test_devops_answers_503_while_it_is_off(
    devops: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_DEVOPS_ENABLED", "false")
    error = await refused(devops, cloud_settings, "GET", PROJECTS)
    assert (error.code, error.status) == ("ServiceUnavailable", 503)


async def test_a_key_with_no_prefix_sees_and_makes_nothing(
    devops: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store_key(devops, id=OTHER, cloud="oracle", public_key=None, function_prefix=None)

    async def other_caller(call: Any) -> SimpleNamespace:
        return SimpleNamespace(key_id=OTHER)

    monkeypatch.setattr(oracle_devops.auth, "oracle_caller", other_caller)
    query = f"compartmentId={COMPARTMENT}"
    assert items_of(await send(devops, cloud_settings, "GET", PROJECTS, query=query)) == []
    assert (await refused(devops, cloud_settings, "GET", f"{PROJECTS}/ocid1.x")).status == 404
    made = await refused(
        devops, cloud_settings, "POST", PROJECTS, {"name": "team_n", "compartmentId": COMPARTMENT}
    )
    assert made.status == 404


async def test_a_change_names_only_the_fields_it_sends(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops,
        cloud_settings,
        PROJECTS,
        {"name": "team_o", "compartmentId": COMPARTMENT, "freeformTags": {"a": "1"}},
    )
    only_description = json_of(
        await send(
            devops, cloud_settings, "PUT", f"{PROJECTS}/{project['id']}", {"description": "d"}
        )
    )
    assert (only_description["name"], only_description["freeformTags"]) == ("team_o", {"a": "1"})
    assert only_description["description"] == "d"
    pipeline = await create(
        devops,
        cloud_settings,
        PIPELINES,
        {"displayName": "team_o1", "projectId": project["id"], "freeformTags": {"b": "2"}},
    )
    only_pipeline_text = json_of(
        await send(
            devops,
            cloud_settings,
            "PUT",
            f"{PIPELINES}/{pipeline['id']}",
            {"description": "d"},
        )
    )
    assert only_pipeline_text["displayName"] == "team_o1"
    assert only_pipeline_text["freeformTags"] == {"b": "2"}
    stage = await create(
        devops,
        cloud_settings,
        STAGES,
        {"displayName": "team_o2", "buildPipelineId": pipeline["id"]},
    )
    only_stage_text = json_of(
        await send(devops, cloud_settings, "PUT", f"{STAGES}/{stage['id']}", {"description": "d"})
    )
    assert only_stage_text["displayName"] == "team_o2"
    assert only_stage_text["description"] == "d"


async def test_a_stage_outside_the_prefix_is_not_found(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops, cloud_settings, PROJECTS, {"name": "team_p", "compartmentId": COMPARTMENT}
    )
    pipeline = await create(
        devops, cloud_settings, PIPELINES, {"displayName": "team_p1", "projectId": project["id"]}
    )
    now = datetime.now(UTC)
    async with devops.state.sessions.begin() as session:
        session.add(
            OciBuildStage(
                ocid="ocid1.devopsbuildpipelinestage.oc1..other",
                pipeline_ocid=pipeline["id"],
                display_name="teamXs",
                description="",
                stage_type="BUILD",
                body={},
                tags={},
                defined_tags={},
                created_at=now,
                updated_at=now,
            )
        )
    path = "/20210630/buildPipelineStages/ocid1.devopsbuildpipelinestage.oc1..other"
    assert (await refused(devops, cloud_settings, "GET", path)).status == 404
    assert (await refused(devops, cloud_settings, "DELETE", path)).status == 404
    assert (await refused(devops, cloud_settings, "PUT", path, {})).status == 404


async def test_a_change_without_a_description_keeps_the_old_one(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    project = await create(
        devops,
        cloud_settings,
        PROJECTS,
        {"name": "team_q", "compartmentId": COMPARTMENT, "description": "old"},
    )
    changed = json_of(
        await send(
            devops,
            cloud_settings,
            "PUT",
            f"{PROJECTS}/{project['id']}",
            {"freeformTags": {"a": "9"}},
        )
    )
    assert (changed["description"], changed["freeformTags"]) == ("old", {"a": "9"})
    pipeline = await create(
        devops,
        cloud_settings,
        PIPELINES,
        {"displayName": "team_q1", "projectId": project["id"], "description": "old"},
    )
    renamed = json_of(
        await send(
            devops,
            cloud_settings,
            "PUT",
            f"{PIPELINES}/{pipeline['id']}",
            {"displayName": "team_q2"},
        )
    )
    assert (renamed["displayName"], renamed["description"]) == ("team_q2", "old")
