"""Cloud Tasks operations through the app's routes: an operation of a location is answered as
not found, because batch operations are answered done and never kept. The call carries a Cloud
Tasks token and the Cloud Tasks host, as the official client sends it. No call reaches a real
cloud."""

from typing import Any

import httpx

from .test_topics_google import app, auth_for, http, key  # noqa: F401 (the fixtures)

TASKS = "https://cloudtasks.googleapis.com/"


async def test_a_cloud_tasks_operation_of_this_location_is_not_found_and_not_kept(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS) | {"host": "cloudtasks.googleapis.com"}
    reply = await http.get("/v2/projects/p1/locations/us-east-1/operations/op-1", headers=headers)
    assert reply.status_code == 404
    assert "batch operations are answered done and not kept" in reply.text
