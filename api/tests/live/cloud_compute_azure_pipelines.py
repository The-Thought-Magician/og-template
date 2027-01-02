# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure DevOps client (azure-devops, build client 7.1) against a running server.

It prints each check that passed. It is not part of the test run, and it is run once, at the end.
Set these first, with the values `key add --cloud azure` printed:

    AZURE_DEVOPS_URL          the server address, for example http://127.0.0.1:8300
    AZURE_DEVOPS_ORG          any organization name; it is the first part of the path
    AZURE_DEVOPS_PROJECT      any project name
    AZURE_DEVOPS_KEY_ID       the key's ID, used as the user name
    AZURE_DEVOPS_SECRET       the key's secret, used as the password

The server must run with AZURE_PIPELINES_ENABLED=true and CLOUD_RUN_CONTAINERS=true, and the image
AZURE_PIPELINES_IMAGE must be on the machine already. Nothing here calls a real Azure DevOps.
"""

from __future__ import annotations

import os
import sys
import time

from azure.devops.connection import Connection
from azure.devops.v7_1.build.models import Build, BuildDefinition, DefinitionReference
from msrest.authentication import BasicAuthentication

FINAL = ("completed",)
WAIT_SECONDS = 120


def check(name: str, ok: bool) -> None:
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        sys.exit(1)


def main() -> None:
    url = os.environ["AZURE_DEVOPS_URL"].rstrip("/")
    org = os.environ["AZURE_DEVOPS_ORG"]
    project = os.environ["AZURE_DEVOPS_PROJECT"]
    creds = BasicAuthentication(
        os.environ["AZURE_DEVOPS_KEY_ID"], os.environ["AZURE_DEVOPS_SECRET"]
    )
    connection = Connection(base_url=f"{url}/{org}", creds=creds)
    client = connection.clients.get_build_client()

    process = {
        "type": 1,
        "phases": [
            {
                "name": "Agent job",
                "refName": "Job",
                "target": {"type": 1},
                "steps": [
                    {
                        "task": {
                            "id": "6c731c3c-3c68-459a-a5c9-bde6e6595b5b",
                            "versionSpec": "3.*",
                        },
                        "displayName": "Say hello",
                        "inputs": {
                            "targetType": "inline",
                            "script": "echo hello from the live check",
                        },
                    }
                ],
            }
        ],
    }
    definition = client.create_definition(
        BuildDefinition(name="live-check", process=process), project
    )
    check("definition is created", definition.id is not None and definition.name == "live-check")

    listed = client.get_definitions(project, name="live-check")
    check("the definition is listed by name", any(item.id == definition.id for item in listed))

    build = client.queue_build(Build(definition=DefinitionReference(id=definition.id)), project)
    check(
        "a build is queued",
        build.id is not None and build.status in ("notStarted", "inProgress", "completed"),
    )

    deadline = time.monotonic() + WAIT_SECONDS
    current = build
    while current.status not in FINAL and time.monotonic() < deadline:
        time.sleep(2)
        current = client.get_build(project, build.id)
    check("the build completes", current.status in FINAL)
    check("the build succeeds", current.result == "succeeded")

    logs = client.get_build_logs(project, build.id)
    check("the step has a log", len(logs) >= 1)
    text = client.get_build_log(project, build.id, logs[0].id)
    check(
        "the log shows the script's output", "hello from the live check" in b"".join(text).decode()
    )

    timeline = client.get_build_timeline(project, build.id)
    check("the timeline has the step", any(record.type == "Task" for record in timeline.records))
    print("all checks passed")


if __name__ == "__main__":
    main()
