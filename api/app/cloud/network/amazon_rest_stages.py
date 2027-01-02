"""API Gateway REST deployments and stages: make a deployment, point a stage at it, and change
or delete them. A deployment is the copy of the resources made when it was created; a stage serves
one deployment. Written on the REST APIs of amazon_rest.py, whose helpers these use."""

import copy
import re
from typing import Any
from urllib.parse import unquote

from app.cloud.call import Refused
from app.cloud.network.amazon_common import ALNUM_LOWER, Ask, clean_text, off, random_id
from app.cloud.network.amazon_rest import (
    NO_STAGE,
    STAGE_REFUSED,
    STAGE_REFUSED_SENTENCE,
    Body,
    Handler,
    _bad,
    _head,
    _not_found,
    _patch_list,
    _refuse_fields,
    _without_none,
    load,
)

NAME_OK = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _deployment_json(item: dict[str, Any]) -> dict[str, Any]:
    return _without_none(
        {
            "id": item["id"],
            "description": item.get("description"),
            "createdDate": item["createdDate"],
        }
    )


def _stage_json(stage: dict[str, Any]) -> dict[str, Any]:
    return _without_none(
        {
            "deploymentId": stage["deploymentId"],
            "stageName": stage["stageName"],
            "description": stage.get("description"),
            "variables": stage.get("variables", {}),
            "createdDate": stage["createdDate"],
            "lastUpdatedDate": stage["lastUpdatedDate"],
            "tags": stage.get("tags", {}),
        }
    )


def _deployment(doc: dict[str, Any], deploy_id: str) -> dict[str, Any]:
    found = doc["deployments"].get(deploy_id)
    if found is None:
        raise _not_found("Invalid Deployment identifier specified")
    return found


def _stage(doc: dict[str, Any], name: str) -> dict[str, Any]:
    found = doc["stages"].get(name)
    if found is None:
        raise _not_found(NO_STAGE)
    return found


def _optional(value: object, label: str, high: int) -> str | None:
    """A text that may be absent. Text is checked here, as it is kept in a JSON document."""
    return None if value is None else clean_text(value, label, high)


def _variables(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict) or len(raw) > 100:
        raise _bad("variables must be a map of at most 100 entries.")
    return {
        clean_text(key, "variable name", 128, low=1): clean_text(value or "", "variable value", 512)
        for key, value in raw.items()
    }


def _put_stage(
    doc: dict[str, Any],
    name: str,
    deploy_id: str,
    description: object,
    variables: object,
    now: float,
) -> None:
    if NAME_OK.fullmatch(name) is None:
        raise _bad("The stage name may use letters, digits, underscores and hyphens.")
    old = doc["stages"].get(name, {})
    kept = _optional(description, "stageDescription", 1024)
    doc["stages"][name] = {
        "stageName": name,
        "deploymentId": deploy_id,
        "description": kept if kept is not None else old.get("description"),
        "variables": _variables(variables) if variables is not None else old.get("variables", {}),
        "tags": old.get("tags", {}),
        "createdDate": old.get("createdDate", now),
        "lastUpdatedDate": now,
    }


async def create_deployment(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    body = ask.params
    _refuse_fields(body, STAGE_REFUSED, STAGE_REFUSED_SENTENCE)
    if not any(r["methods"] for r in doc["resources"].values()):
        raise _bad("The REST API doesn't contain any methods.")
    deploy_id = random_id(ALNUM_LOWER, 6)
    now = ask.now.timestamp()
    doc["deployments"][deploy_id] = {
        "id": deploy_id,
        "description": _optional(body.get("description"), "description", 1024),
        "createdDate": now,
        "snapshot": copy.deepcopy(doc["resources"]),
    }
    if body.get("stageName") is not None:
        name = clean_text(body["stageName"], "stageName", 128, low=1)
        _put_stage(doc, name, deploy_id, body.get("stageDescription"), body.get("variables"), now)
    row.doc = doc
    return 201, _deployment_json(doc["deployments"][deploy_id])


async def get_deployments(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    items = sorted(doc["deployments"].values(), key=lambda d: d["createdDate"], reverse=True)
    return 200, {"item": [_deployment_json(d) for d in items]}


async def get_deployment(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    return 200, _deployment_json(_deployment(doc, ask.path["deployment_id"]))


async def update_deployment(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    item = _deployment(doc, ask.path["deployment_id"])
    for op in _patch_list(ask.params.get("patchOperations", [])):
        if op["path"] != "/description" or op["op"] != "replace":
            raise _bad("Only the description of a deployment can be changed.")
        item["description"] = clean_text(op.get("value") or "", "description", 1024)
    row.doc = doc
    return 200, _deployment_json(item)


async def delete_deployment(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    deploy_id = ask.path["deployment_id"]
    _deployment(doc, deploy_id)
    if any(stage["deploymentId"] == deploy_id for stage in doc["stages"].values()):
        raise Refused("ConflictException", "The deployment is used by a stage.", 409)
    del doc["deployments"][deploy_id]
    row.doc = doc
    return 202, None


async def create_stage(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    body = ask.params
    _refuse_fields(body, STAGE_REFUSED, STAGE_REFUSED_SENTENCE)
    name = clean_text(body.get("stageName"), "stageName", 128, low=1)
    if name in doc["stages"]:
        raise Refused("ConflictException", "Stage already exists.", 409)
    deploy_id = clean_text(body.get("deploymentId"), "deploymentId", 32, low=1)
    _deployment(doc, deploy_id)
    _put_stage(
        doc, name, deploy_id, body.get("description"), body.get("variables"), ask.now.timestamp()
    )
    row.doc = doc
    return 201, _stage_json(doc["stages"][name])


async def get_stages(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    items = sorted(doc["stages"].values(), key=lambda s: s["stageName"])
    return 200, {"item": [_stage_json(s) for s in items]}


async def get_stage(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    return 200, _stage_json(_stage(doc, unquote(ask.path["stage_name"])))


async def update_stage(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    stage = _stage(doc, unquote(ask.path["stage_name"]))
    for op in _patch_list(ask.params.get("patchOperations", [])):
        path, value = op["path"], op.get("value")
        if path == "/deploymentId" and op["op"] == "replace":
            _deployment(doc, clean_text(value, "deploymentId", 32, low=1))
            stage["deploymentId"] = value
        elif path == "/description":
            stage["description"] = clean_text(value or "", "description", 1024)
        elif path.startswith("/variables/") and op["op"] in ("add", "replace", "remove"):
            key = clean_text(
                unquote(path[len("/variables/") :].replace("~1", "/")), "variable name", 128, low=1
            )
            if op["op"] == "remove":
                stage.setdefault("variables", {}).pop(key, None)
            else:
                stage.setdefault("variables", {})[key] = clean_text(value or "", "value", 512)
        elif _head(path) in STAGE_REFUSED:
            raise off(STAGE_REFUSED_SENTENCE)
        else:
            raise _bad(f"Unsupported patch path: {path}")
    stage["lastUpdatedDate"] = ask.now.timestamp()
    row.doc = doc
    return 200, _stage_json(stage)


async def delete_stage(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    name = unquote(ask.path["stage_name"])
    _stage(doc, name)
    del doc["stages"][name]
    row.doc = doc
    return 202, None


HANDLERS: dict[tuple[str, str], Handler] = {
    ("POST", "/restapis/{restapi_id}/deployments"): create_deployment,
    ("GET", "/restapis/{restapi_id}/deployments"): get_deployments,
    ("GET", "/restapis/{restapi_id}/deployments/{deployment_id}"): get_deployment,
    ("PATCH", "/restapis/{restapi_id}/deployments/{deployment_id}"): update_deployment,
    ("DELETE", "/restapis/{restapi_id}/deployments/{deployment_id}"): delete_deployment,
    ("POST", "/restapis/{restapi_id}/stages"): create_stage,
    ("GET", "/restapis/{restapi_id}/stages"): get_stages,
    ("GET", "/restapis/{restapi_id}/stages/{stage_name}"): get_stage,
    ("PATCH", "/restapis/{restapi_id}/stages/{stage_name}"): update_stage,
    ("DELETE", "/restapis/{restapi_id}/stages/{stage_name}"): delete_stage,
}
