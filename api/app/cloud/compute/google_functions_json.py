"""The JSON of a function, build and operation, as Google's calls answer them.

The stored body is the client's own, so the answer repeats what the client wrote and adds only the
output fields. A field this server does not make is left out, not faked.
"""

from datetime import datetime
from typing import Any

from app.cloud.compute import google_functions_values as x
from app.cloud.compute.tables_google_functions import CloudOperation, GoogleBuild, GoogleFunction
from app.cloud.topics import google_values as v


def function_json(row: GoogleFunction, project: str, location: str) -> dict[str, Any]:
    body = dict(row.body)
    build = dict(body.get("buildConfig", {}))
    build["build"] = x.build_name(project, location, row.build_id) if row.build_id else ""
    return {
        **body,
        "name": x.function_name(project, location, row.function_id),
        "environment": "GEN_2",
        "state": row.state,
        "buildConfig": build,
        "url": "",
        "stateMessages": [],
        "createTime": v.stamp(row.create_time),
        "updateTime": v.stamp(row.update_time),
    }


def build_json(row: GoogleBuild) -> dict[str, Any]:
    body = row.body
    out: dict[str, Any] = {
        **body,
        "id": row.build_id,
        "name": x.build_name(row.project, row.location, row.build_id),
        "projectId": row.project,
        "status": row.status,
        "createTime": v.stamp(row.create_time),
        "logsBucket": "",
        "logUrl": "",
        "results": {},
        "images": [],
        "warnings": [],
    }
    if row.start_time is not None:
        out["startTime"] = v.stamp(row.start_time)
    if row.finish_time is not None:
        out["finishTime"] = v.stamp(row.finish_time)
    return out


def operation_json(row: CloudOperation) -> dict[str, Any]:
    out: dict[str, Any] = {"name": row.name, "metadata": row.metadata_json, "done": row.done}
    if row.response is not None:
        out["response"] = row.response
    if row.error is not None:
        out["error"] = row.error
    return out


def function_metadata(
    verb: str, target: str, build_name: str, request: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """The metadata of a function operation, as GoogleCloudFunctionsV2OperationMetadata has it."""
    return {
        "@type": "type.googleapis.com/google.cloud.functions.v2.OperationMetadata",
        "createTime": v.stamp(now),
        "target": target,
        "verb": verb,
        "apiVersion": "v2",
        "operationType": "CREATE_FUNCTION" if verb == "create" else "UPDATE_FUNCTION",
        "buildName": build_name,
        "requestResource": {
            "@type": "type.googleapis.com/google.cloud.functions.v2.Function",
            **request,
        },
        "cancelRequested": False,
        "statusDetail": "",
        "stages": [],
    }
