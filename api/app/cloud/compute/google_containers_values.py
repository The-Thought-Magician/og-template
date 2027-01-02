"""The answers of the Cloud Run calls: resources, revisions and operations, in Google's shape.

A resource is the body the client sent, plus the fields the server sets. The body is stored as it
was sent, so a read gives back the fields the client wrote. Output fields (times, etags, the URL,
the conditions) are computed here and never taken from a client.
"""

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any

from app.cloud.compute.google_containers_names import TYPE_URL, full_name, revision_name
from app.cloud.compute.tables_google_containers import (
    CloudRunOperation,
    CloudRunResource,
    CloudRunRevision,
)
from app.cloud.topics import google_values as v

# A condition every running resource shows: the revision it serves is up. Nothing that fails is
# kept.
READY = {"type": "Ready", "state": "CONDITION_SUCCEEDED"}
LISTEN = "127.0.0.1"


def new_uid() -> str:
    return str(uuid.uuid4())


def etag_of(body: dict[str, Any]) -> str:
    """A tag of the stored body. It changes when the body changes, so a client can ask for no
    overwrite."""
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:32]


def uri_of(port: int | None) -> str:
    """The address of a service: its port on 127.0.0.1, in plain HTTP. Nothing else is reachable."""
    return f"http://{LISTEN}:{port}" if port else ""


def resource_out(row: CloudRunResource, port: int | None) -> dict[str, Any]:
    """A service, worker pool or job as a read gives it."""
    project, location = row.project, row.location
    out: dict[str, Any] = dict(row.body)
    out.update(
        {
            "name": full_name(project, location, row.kind, row.resource_id),
            "uid": row.uid,
            "generation": str(row.generation),
            "createTime": v.stamp(row.create_time),
            "updateTime": v.stamp(row.update_time),
            "etag": row.etag,
            "observedGeneration": str(row.generation),
            "reconciling": False,
            "conditions": [READY],
            "terminalCondition": READY,
        }
    )
    if row.kind == "job":
        out["executionCount"] = 0
        return out
    out["latestCreatedRevision"] = row.latest_revision
    out["latestReadyRevision"] = row.latest_revision
    if row.kind == "service":
        uri = uri_of(port)
        out["uri"] = uri
        out["urls"] = [uri] if uri else []
        out["trafficStatuses"] = [
            {
                "type": t.get("type", ""),
                "revision": t.get("revision", row.latest_revision),
                "percent": t.get("percent", 100),
                "uri": uri,
            }
            for t in out.get("traffic", [])
        ]
    return out


def revision_out(row: CloudRunRevision) -> dict[str, Any]:
    """A revision as a read gives it. Its name is the service's name and its own revision ID."""
    out: dict[str, Any] = dict(row.body)
    out.update(
        {
            "name": revision_name(
                row.project, row.location, row.kind, row.resource_id, row.revision_id
            ),
            "uid": row.uid,
            "generation": "1",
            "createTime": v.stamp(row.create_time),
            "etag": etag_of(row.body),
            "observedGeneration": "1",
            "reconciling": False,
            "conditions": [READY] if row.running else [],
        }
    )
    if row.kind == "service":
        out["service"] = full_name(row.project, row.location, row.kind, row.resource_id)
    return out


def operation_body(
    project: str,
    location: str,
    op_id: str,
    kind: str,
    verb: str,
    target: str,
    when: datetime,
    response: dict[str, Any],
) -> dict[str, Any]:
    """A finished operation. Every call here finishes when it answers, so `done` is always true."""
    stamp = v.stamp(when)
    return {
        "name": f"projects/{project}/locations/{location}/operations/{op_id}",
        "metadata": {
            "@type": TYPE_URL + kind,
            "verb": verb,
            "target": target,
            "createTime": stamp,
            "endTime": stamp,
        },
        "done": True,
        "response": response,
    }


def operation_out(row: CloudRunOperation) -> dict[str, Any]:
    return dict(row.body)


def page(key: str, items: list[dict[str, Any]], token: str) -> dict[str, Any]:
    """A page of a list: its items under the collection's name, and the token of the next page when
    there is one."""
    out: dict[str, Any] = {key: items}
    if token:
        out["nextPageToken"] = token
    return out
