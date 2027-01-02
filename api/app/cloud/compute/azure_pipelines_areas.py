"""The location service's answers that the official Azure DevOps client asks for before a build.

Before it calls the build API, the client looks up the resource area of the build API in the
location service (`GET /{organization}/_apis/resourceAreas`). The client finds that service in the
organization's list of locations (OPTIONS on `/{organization}/_apis`, the ID below, version
7.1-preview.1). An empty list of areas means "on-prem": the client then uses this server's own
address for every area, which is the case here, so the list is always empty.
The ID and the version are those of azure-devops 7.1.0b4, location_client.py (GetResourceAreas).
"""

from __future__ import annotations

from typing import Any

# The location service's ID: GetResourceAreas and GetResourceArea are both under it.
RESOURCE_AREAS = "e81700f7-3be2-46de-8624-2eb35882fcaa"
AREA = "Location"
RESOURCE_NAME = "ResourceAreas"
ROUTE_TEMPLATE = "_apis/resourceAreas/{areaId}"
SEGMENT = "resourceAreas"


def location_entry() -> dict[str, Any]:
    """The location of the resource areas, in the shape of one entry of the OPTIONS list."""
    return {
        "id": RESOURCE_AREAS,
        "area": AREA,
        "resourceName": RESOURCE_NAME,
        "routeTemplate": ROUTE_TEMPLATE,
        "resourceVersion": 1,
        "minVersion": "1.0",
        "maxVersion": "7.2",
        "releasedVersion": "7.1",
    }


def areas_body() -> dict[str, Any]:
    """The answer to GET of the resource areas: a collection with no area, so every client area
    is on this server's own address."""
    return {"count": 0, "value": []}
