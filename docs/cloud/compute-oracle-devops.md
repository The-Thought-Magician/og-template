# OCI DevOps: projects, build pipelines and build stages

Tested with a fake, not live.

## What it serves

OCI DevOps at `/20210630/...`, as the OCI Python SDK calls it (API version 20210630).

- DevOps projects: create, get, list by compartment, update and delete.
- Build pipelines: create, get, list by project, update and delete. A pipeline's parameters are kept as a list.
- Build stages: create, get, list by pipeline, update and delete. Only stages of type `BUILD` are kept.
- Build runs: the list is empty, a run is never found, and a create is refused (see below).

Code: `api/app/cloud/compute/oracle_devops*.py` and `tables_oracle_devops.py`, settings in `settings_oracle_devops.py`.
Facts: from the OCI SDK source on GitHub.

## Switches and keys

- `ORACLE_DEVOPS_ENABLED` is false by default, and every call answers 503 while it is.
- The limits are `ORACLE_DEVOPS_MAX_PROJECTS`, `ORACLE_DEVOPS_MAX_PIPELINES` and `ORACLE_DEVOPS_MAX_STAGES`.
- Calls are signed with OCI's HTTP signature, which `auth.oracle_caller` checks, as the other Oracle parts do.
- A key sees and changes only the objects whose display names begin with its function prefix (`--functions` on `key add`).
- A key with no function prefix sees no object at all.
- The prefix is plain text in every list: `%` and `_` in it are not wildcards, so `team_` never shows `teamXa`.
- A name in a list is checked against the prefix again in Python, so the list and the single read agree.

## Why a build run is refused

- A build run builds the code of a repository at a commit, with a build spec file from that repository.
- This machine keeps no repositories and reads no Git address, so it has no code to build.
- So `POST /buildRuns` is refused with that sentence (`NotSupported`, 400), and no run is kept.
- The list of runs is empty, and a run's get, update and cancel answer "not found".
- The stage and pipeline records are kept all the same, so a client can set up its pipeline before it runs it.

## Refusals

- A stage that is not of type `BUILD`, and a stage field this machine does not keep.
- A notification setting on a project, because notifications are not sent from this machine.
- A project that still has pipelines cannot be deleted, and a pipeline that is used by no run can be deleted with its stages.
- A name that the key's prefix does not allow, and a count over a switch's limit.

## Not written

- Build runs, their progress, their logs, and their cancel (refused or not found, as above).
- Deploy pipelines, deploy stages, artifacts, environments, code repositories, connections, triggers and pull requests: the other DevOps calls.
- Work request lists and logs (`/workRequests`): the deletes here are done at once and have no work request.

## Not confirmed

- The object IDs: this part makes `ocid1.devopsproject.oc1..<hex>`, `ocid1.devopsbuildpipeline.oc1..<hex>` and `ocid1.devopsbuildpipelinestage.oc1..<hex>`. The OCI format of these is not read.
- The error codes and their statuses: `InvalidParameter`, `NotAuthorizedOrNotFound`, `NotAuthorized`, `Conflict`, `LimitExceeded`, `NotSupported`, `MethodNotAllowed` and `NotFound` are this machine's own names.
- The lifecycle state (`ACTIVE` is used; the SDK's enumeration was not read).
- Whether a create needs `commitInfo` for a build started by hand (the SDK's required marks were not read).
- Whether a delete answers 202 with a work request (this part answers 204).
- The `limit` and `page` paging of lists (this part answers one page, with no next page).

## Tests

- Unit checks: `api/tests/cloud/test_compute_oracle_devops_units.py`.
- The live check, run against a server with the switch on: `api/tests/live/cloud_compute_oracle_devops.py`. It expects the build run refusal.
- The live script passed on 2027-01-02 with oci 2.195.1.
