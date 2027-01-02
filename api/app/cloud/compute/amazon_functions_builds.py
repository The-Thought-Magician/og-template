"""Amazon CodeBuild: build projects and builds, in CodeBuild's JSON protocol.

A call is CodeBuild's if its X-Amz-Target header names `CodeBuild_20161006`. The operations are in
amazon_functions_projects.py (projects) and amazon_functions_build_runs.py (builds); the runner is
amazon_functions_execute.py. Every operation this machine does not serve is refused, with a plain
sentence.
"""

import json
from collections.abc import Awaitable, Callable, Mapping

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import amazon_functions_build_runs as runs
from app.cloud.compute import amazon_functions_projects as projects
from app.cloud.compute.amazon_functions_common import Ask, Reply, compute_settings, json_object

TARGET = "CodeBuild_20161006."
JSON_TYPE = "application/x-amz-json-1.1"
OFF = (
    "Builds are off on this machine: set BUILDS_ENABLED=true and CLOUD_RUN_CONTAINERS=true to "
    "use them."
)
INTERNAL = Refused("InternalFailure", "The CodeBuild service failed. Try again.", 500)
STORE = Refused("InvalidInputException", "A value holds a character that cannot be stored.", 400)
Handler = Callable[[Ask], Awaitable[Reply]]

OPERATIONS: dict[str, Handler] = {
    "CreateProject": projects.create_project,
    "UpdateProject": projects.update_project,
    "DeleteProject": projects.delete_project,
    "BatchGetProjects": projects.batch_get_projects,
    "ListProjects": projects.list_projects,
    "StartBuild": runs.start_build,
    "RetryBuild": runs.retry_build,
    "BatchGetBuilds": runs.batch_get_builds,
    "ListBuilds": runs.list_builds,
    "ListBuildsForProject": runs.list_builds_for_project,
    "StopBuild": runs.stop_build,
    "BatchDeleteBuilds": runs.batch_delete_builds,
}

_WEBHOOKS = "Webhooks are not served on this machine: no source host calls it here."
_CREDENTIALS = (
    "Source credentials are not served on this machine: builds take their files from the buildspec."
)
_REPORTS = "Reports and report groups are not served on this machine."
_SHARING = "Sharing projects and resource policies are not served on this machine."
_BATCHES = "Batch builds are not served on this machine."
_FLEETS = "Fleets of build machines are not served on this machine."
_SANDBOXES = "Sandboxes and command executions are not served on this machine."
_CACHE = "Invalidating a project's cache is not served on this machine: there is no cache to clear."
_IMAGES = (
    "Amazon's curated images are not served on this machine: use an image of your own in "
    "the environment."
)

# Operations this machine does not serve, with the reason in one plain sentence.
REFUSED: dict[str, str] = {
    **dict.fromkeys(("CreateWebhook", "UpdateWebhook", "DeleteWebhook"), _WEBHOOKS),
    **dict.fromkeys(
        ("ImportSourceCredentials", "ListSourceCredentials", "DeleteSourceCredentials"),
        _CREDENTIALS,
    ),
    **dict.fromkeys(
        (
            "BatchGetReports",
            "ListReports",
            "ListReportsForReportGroup",
            "DeleteReport",
            "DescribeTestCases",
            "DescribeCodeCoverages",
            "BatchGetReportGroups",
            "ListReportGroups",
            "CreateReportGroup",
            "UpdateReportGroup",
            "DeleteReportGroup",
            "GetReportGroupTrend",
        ),
        _REPORTS,
    ),
    **dict.fromkeys(
        (
            "ListSharedProjects",
            "ListSharedReportGroups",
            "UpdateProjectVisibility",
            "PutResourcePolicy",
            "GetResourcePolicy",
            "DeleteResourcePolicy",
        ),
        _SHARING,
    ),
    **dict.fromkeys(
        (
            "StartBuildBatch",
            "RetryBuildBatch",
            "StopBuildBatch",
            "BatchGetBuildBatches",
            "ListBuildBatches",
            "ListBuildBatchesForProject",
            "DeleteBuildBatch",
        ),
        _BATCHES,
    ),
    **dict.fromkeys(
        ("CreateFleet", "UpdateFleet", "DeleteFleet", "BatchGetFleets", "ListFleets"), _FLEETS
    ),
    **dict.fromkeys(
        (
            "StartSandbox",
            "StopSandbox",
            "StartSandboxConnection",
            "BatchGetSandboxes",
            "ListSandboxes",
            "ListSandboxesForProject",
            "StartCommandExecution",
            "BatchGetCommandExecutions",
            "ListCommandExecutionsForSandbox",
        ),
        _SANDBOXES,
    ),
    "InvalidateProjectCache": _CACHE,
    "ListCuratedEnvironmentImages": _IMAGES,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return headers.get("x-amz-target", "").startswith(TARGET)


def _params(body: bytes) -> dict:
    try:
        return json_object(body)
    except Refused:
        raise Refused(
            "InvalidInputException", "The request body is not a JSON object.", 400
        ) from None


async def answer(call: Call) -> Response:
    request = call.request
    caller = await auth.amazon_caller(call, "codebuild")
    if not compute_settings().builds_enabled:
        raise Refused("InvalidInputException", OFF, 400)
    operation = request.headers.get("x-amz-target", "")[len(TARGET) :]
    if operation in REFUSED:
        raise Refused("InvalidInputException", REFUSED[operation], 400)
    handler = OPERATIONS.get(operation)
    if handler is None:
        raise Refused("UnknownOperationException", "This is not a CodeBuild operation.", 400)
    ask = Ask(
        call=call,
        caller=caller,
        params=_params(request.body),
        headers=request.headers,
        body=request.body,
    )
    reply = await handler(ask)
    headers = {"x-amzn-requestid": request.request_id}
    return Response(json.dumps(reply.body or {}), 200, headers=headers, media_type=JSON_TYPE)


def render(refused: Refused, request_id: str) -> Response:
    """CodeBuild's JSON error: the name in `__type`, and the header the SDKs read first."""
    body = {"__type": refused.code, "message": refused.message}
    headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
    return Response(json.dumps(body), refused.status, headers=headers, media_type=JSON_TYPE)
