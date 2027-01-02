# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official OCI Python SDK (DevOps client) against a running server.

It prints each check that passed. It is not part of the test run, and it is run once, at the end.
Set these first, with the values `key add --cloud oracle` printed:

    ORACLE_DEVOPS_URL           the server address, for example http://127.0.0.1:8400
    ORACLE_DEVOPS_CONFIG        a config file (oci.config format) whose key is the one the server
    holds
    ORACLE_DEVOPS_COMPARTMENT   any compartment OCID string

The server must run with ORACLE_DEVOPS_ENABLED=true. The build run check expects a refusal: a build
run
needs a repository, and this machine keeps none. Nothing here calls a real OCI service.
"""

from __future__ import annotations

import os
import sys

import oci
from oci.devops import DevopsClient
from oci.devops.models import (
    CreateBuildPipelineDetails,
    CreateBuildRunDetails,
    CreateBuildStageDetails,
    CreateProjectDetails,
)


def check(name: str, ok: bool) -> None:
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        sys.exit(1)


def main() -> None:
    config = oci.config.from_file(os.environ["ORACLE_DEVOPS_CONFIG"])
    client = DevopsClient(config, service_endpoint=os.environ["ORACLE_DEVOPS_URL"])
    compartment = os.environ["ORACLE_DEVOPS_COMPARTMENT"]

    project = client.create_project(
        CreateProjectDetails(name="live-check-project", compartment_id=compartment)
    ).data
    check(
        "a DevOps project is created",
        project.id is not None and project.name == "live-check-project",
    )
    check("the project is read back", client.get_project(project.id).data.id == project.id)

    pipeline = client.create_build_pipeline(
        CreateBuildPipelineDetails(display_name="live-check-pipeline", project_id=project.id)
    ).data
    check("a build pipeline is created in the project", pipeline.project_id == project.id)
    listed = client.list_build_pipelines(project_id=project.id).data
    check("the pipeline is listed", any(item.id == pipeline.id for item in listed.items))

    stage = client.create_build_pipeline_stage(
        CreateBuildStageDetails(
            display_name="live-check-stage",
            build_pipeline_id=pipeline.id,
            build_pipeline_stage_type="BUILD",
            image="alpine",
            build_spec_file="build_spec.json",
        )
    ).data
    check("a build stage is created", stage.build_pipeline_id == pipeline.id)

    try:
        client.create_build_run(
            CreateBuildRunDetails(display_name="live-check-run", build_pipeline_id=pipeline.id)
        )
        check("a build run is refused", False)
    except oci.exceptions.ServiceError as error:
        check(
            "a build run is refused with a plain sentence",
            error.status == 400 and "repository" in str(error.message),
        )

    client.delete_build_pipeline_stage(stage.id)
    client.delete_build_pipeline(pipeline.id)
    client.delete_project(project.id)
    print("all checks passed")


if __name__ == "__main__":
    main()
