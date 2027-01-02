"""The build API's locations, as the server's OPTIONS answer gives them to the official client.

The client does not build a URL itself. It asks for the list of locations, finds each call by its
location ID
(a GUID), and formats that location's route template with its own values. So this list holds the IDs
the
client sends, and the templates this server answers. The IDs and the versions are those of the
client's
build module, azure-devops 7.1.0b4, build_client.py (see docs/cloud/compute-azure-pipelines.md).
"""

from __future__ import annotations

from typing import Any

from app.cloud.compute import azure_pipelines_areas as areas

AREA = "build"
# The client negotiates the version down to the newest one this server has, and refuses one below
# the oldest.
MIN_VERSION = 1.0
MAX_VERSION = 7.2
RELEASED_VERSION = "7.1"

BUILDS = "0cd358e1-9217-4d94-8269-1c1ee6f93dcf"
DEFINITIONS = "dbeaf647-6167-421a-bda9-c9327b25e2e6"
LOGS = "35a80daf-7f30-45fc-86e8-6b813d9c90df"
TIMELINE = "8baac422-4c6e-4de5-8532-db96d92acffa"

# Location ID, resource name and route template. A part in braces that the call does not give is
# left out.
ROUTES: tuple[tuple[str, str, str], ...] = (
    (BUILDS, "Builds", "{project}/_apis/build/builds/{buildId}"),
    (DEFINITIONS, "Definitions", "{project}/_apis/build/definitions/{definitionId}"),
    (LOGS, "BuildLogs", "{project}/_apis/build/builds/{buildId}/logs/{logId}"),
    (TIMELINE, "BuildTimeline", "{project}/_apis/build/builds/{buildId}/timeline/{timelineId}"),
)


def options_body() -> dict[str, Any]:
    """The answer to OPTIONS on the organization's `_apis`, in the collection shape the client
    reads."""
    value = [
        {
            "id": location_id,
            "area": AREA,
            "resourceName": name,
            "routeTemplate": template,
            "resourceVersion": 1,
            "minVersion": MIN_VERSION,
            "maxVersion": MAX_VERSION,
            "releasedVersion": RELEASED_VERSION,
        }
        for location_id, name, template in ROUTES
    ]
    value.append(areas.location_entry())
    return {"count": len(value), "value": value}
