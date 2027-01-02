"""API Gateway HTTP API stages, deployments and tags (`/v2/...`). A stage with AutoDeploy serves
the routes as they are after each change, and a stage with a deployment serves the routes as they
were made. The APIs, routes and integrations are in amazon_http.py, whose helpers these use."""

import copy
import re
from typing import Any
from urllib.parse import unquote

from app.cloud.call import Refused
from app.cloud.network.amazon_common import ALNUM_LOWER, Ask, clean_text, off, random_id
from app.cloud.network.amazon_http import (
    STAGE_REFUSED,
    TAG_ARN,
    Body,
    Handler,
    _auto_deploy,
    _bad,
    _found,
    _load,
    _refuse,
    _tags,
)
from app.cloud.network.tables_amazon import NetworkApi

NAME_OK = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _stage_json(stage: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "StageName": stage["StageName"],
        "AutoDeploy": stage["AutoDeploy"],
        "DeploymentId": stage.get("deploymentId"),
        "Description": stage.get("Description"),
        "CreatedDate": stage["CreatedDate"],
        "LastUpdatedDate": stage["LastUpdatedDate"],
        "Tags": stage.get("Tags", {}),
    }
    return {key: value for key, value in body.items() if value is not None}


async def create_stage(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    body = ask.params
    _refuse(body, STAGE_REFUSED)
    name = clean_text(body.get("StageName"), "StageName", 128, low=1)
    if NAME_OK.fullmatch(name) is None and name != "$default":
        raise _bad("The stage name may use letters, digits, underscores and hyphens.")
    if name in doc["stages"]:
        raise Refused("ConflictException", "The stage already exists.", 409)
    now = ask.now.timestamp()
    auto = bool(body.get("AutoDeploy", False))
    stage: dict[str, Any] = {
        "StageName": name,
        "AutoDeploy": auto,
        "Description": clean_text(body.get("Description", ""), "Description", 1024) or None,
        "CreatedDate": now,
        "LastUpdatedDate": now,
        "Tags": _tags(body.get("Tags")),
        "deploymentId": None,
    }
    doc["stages"][name] = stage
    if auto:
        _auto_deploy(doc, now)
    elif body.get("DeploymentId"):
        _found(doc["deployments"], body["DeploymentId"], "Deployment")
        stage["deploymentId"] = body["DeploymentId"]
    row.doc = doc
    return 201, _stage_json(stage)


async def get_stages(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    items = sorted(doc["stages"].values(), key=lambda s: s["StageName"])
    return 200, {"Items": [_stage_json(s) for s in items]}


async def get_stage(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    return 200, _stage_json(_found(doc["stages"], ask.path["stage_name"], "Stage"))


async def update_stage(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    name = ask.path["stage_name"]
    stage = _found(doc["stages"], name, "Stage")
    body = ask.params
    _refuse(body, STAGE_REFUSED)
    if "Description" in body:
        stage["Description"] = clean_text(body["Description"] or "", "Description", 1024) or None
    if "DeploymentId" in body:
        _found(doc["deployments"], body["DeploymentId"], "Deployment")
        if stage["AutoDeploy"]:
            raise _bad("An AutoDeploy stage takes its deployment from the API.")
        stage["deploymentId"] = body["DeploymentId"]
    if "AutoDeploy" in body:
        stage["AutoDeploy"] = bool(body["AutoDeploy"])
        if stage["AutoDeploy"]:
            _auto_deploy(doc, ask.now.timestamp())
    stage["LastUpdatedDate"] = ask.now.timestamp()
    row.doc = doc
    return 200, _stage_json(stage)


async def delete_stage(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    _found(doc["stages"], ask.path["stage_name"], "Stage")
    del doc["stages"][ask.path["stage_name"]]
    row.doc = doc
    return 204, None


def _deployment_json(item: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "DeploymentId": item["id"],
        "CreatedDate": item["createdDate"],
        "AutoDeployed": bool(item.get("autoDeployed", False)),
        "DeploymentStatus": "DEPLOYED",
        "Description": item.get("description"),
    }
    return {key: value for key, value in body.items() if value is not None}


async def create_deployment(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    body = ask.params
    if not doc["routes"]:
        raise _bad("The API has no routes to deploy.")
    deploy_id = random_id(ALNUM_LOWER, 6)
    doc["deployments"][deploy_id] = {
        "id": deploy_id,
        "description": clean_text(body.get("Description", ""), "Description", 1024) or None,
        "createdDate": ask.now.timestamp(),
        "snapshot": {
            "routes": copy.deepcopy(doc["routes"]),
            "integrations": copy.deepcopy(doc["integrations"]),
        },
    }
    row.doc = doc
    return 201, _deployment_json(doc["deployments"][deploy_id])


async def get_deployments(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    items = sorted(doc["deployments"].values(), key=lambda d: d["createdDate"], reverse=True)
    return 200, {"Items": [_deployment_json(d) for d in items]}


async def get_deployment(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    return 200, _deployment_json(
        _found(doc["deployments"], ask.path["deployment_id"], "Deployment")
    )


async def delete_deployment(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    key = ask.path["deployment_id"]
    _found(doc["deployments"], key, "Deployment")
    if any(stage.get("deploymentId") == key for stage in doc["stages"].values()):
        raise Refused("ConflictException", "The deployment is used by a stage.", 409)
    del doc["deployments"][key]
    row.doc = doc
    return 204, None


async def _tag_row(ask: Ask, lock: bool) -> tuple[NetworkApi, dict[str, Any]]:
    found = TAG_ARN.fullmatch(unquote(ask.path["resource_arn"]))
    if found is None:
        raise off("Tags are served for HTTP APIs only.")
    return await _load(ask, found.group(1), lock=lock)


async def get_tags(ask: Ask) -> tuple[int, Body]:
    row, _ = await _tag_row(ask, lock=False)
    return 200, {"Tags": dict(row.tags or {})}


async def post_tags(ask: Ask) -> tuple[int, Body]:
    row, doc = await _tag_row(ask, lock=True)
    tags = dict(row.tags or {})
    tags.update(_tags(ask.params.get("Tags")))
    if len(tags) > 50:
        raise Refused("BadRequestException", "A resource holds at most 50 tags.", 400)
    row.tags = tags
    return 201, None


async def delete_tags(ask: Ask) -> tuple[int, Body]:
    row, _ = await _tag_row(ask, lock=True)
    tags = dict(row.tags or {})
    for key in ask.query_all.get("tagKeys", []):
        tags.pop(key, None)
    row.tags = tags
    return 204, None


HANDLERS: dict[tuple[str, str], Handler] = {
    ("POST", "/v2/apis/{api_id}/stages"): create_stage,
    ("GET", "/v2/apis/{api_id}/stages"): get_stages,
    ("GET", "/v2/apis/{api_id}/stages/{stage_name}"): get_stage,
    ("PATCH", "/v2/apis/{api_id}/stages/{stage_name}"): update_stage,
    ("DELETE", "/v2/apis/{api_id}/stages/{stage_name}"): delete_stage,
    ("POST", "/v2/apis/{api_id}/deployments"): create_deployment,
    ("GET", "/v2/apis/{api_id}/deployments"): get_deployments,
    ("GET", "/v2/apis/{api_id}/deployments/{deployment_id}"): get_deployment,
    ("DELETE", "/v2/apis/{api_id}/deployments/{deployment_id}"): delete_deployment,
    ("GET", "/v2/tags/{resource_arn}"): get_tags,
    ("POST", "/v2/tags/{resource_arn}"): post_tags,
    ("DELETE", "/v2/tags/{resource_arn}"): delete_tags,
}
