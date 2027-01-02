# Compute of our own cloud services

This is the group overview. Each cloud's part has its own page, listed below.
The goal: a cloud's official client works against our server when only the address and the keys change.

This group is tested with a fake, not live.

## What is here

Code is in `api/app/cloud/compute/`, with one entry point in `__init__.py`:
`claims(raw_path, query, headers)` and `serve(http, request_id, sessions, settings, watch)`.

- A call is claimed by its address and its signature, not by a name the caller gives.
- Each call runs in one database transaction, and a refusal undoes it.
- The image registries share one data plane, the OCI distribution API, in `registry_oci*.py`.
- The Docker driver is in `api/app/cloud/containers/`. It is off by default (`CLOUD_RUN_CONTAINERS=false`).

| Part | Cloud | Pages | Code (`api/app/cloud/compute/`) |
|---|---|---|---|
| Functions | Amazon Lambda, Build | [compute-amazon-functions.md](compute-amazon-functions.md) | `amazon_functions*.py` |
| Functions | Google Cloud Functions, Cloud Build | [compute-google.md](compute-google.md) | `google_functions*.py` |
| Functions | Azure Functions (management calls) | [compute-azure.md](compute-azure.md) | `azure_functions*.py` |
| Functions | Oracle Functions | [compute-oracle.md](compute-oracle.md) | `oracle_functions*.py` |
| Containers | Amazon ECS and EC2 | [compute-amazon-containers.md](compute-amazon-containers.md) | `amazon_containers*.py` |
| Containers | Google Cloud Run | [compute-google-containers.md](compute-google-containers.md) | `google_containers*.py` |
| Containers | Azure Container Apps, Container Instances and virtual machines | [compute-azure-containers.md](compute-azure-containers.md), [compute-azure-vms.md](compute-azure-vms.md) | `azure_containers_*.py`, `azure_vms*.py` |
| Containers | Oracle Container Instances | [compute-oracle-containers.md](compute-oracle-containers.md) | `oracle_containers*.py` |
| Registries | ECR, Artifact Registry, and the OCI data plane (OCIR) | [compute-registry.md](compute-registry.md) | `registry_*.py`, `amazon_registry*.py`, `google_registry*.py` |
| Builds | Azure Pipelines | [compute-azure-pipelines.md](compute-azure-pipelines.md) | `azure_pipelines*.py` |
| Builds | OCI DevOps | [compute-oracle-devops.md](compute-oracle-devops.md) | `oracle_devops*.py` |

## Settings

Each part has a `settings_*.py` file with a small settings class. Every switch is off by default.
The variable name is the field name in upper case, for example `FUNCTIONS_ENABLED`, `GOOGLE_CONTAINERS_ENABLED`,
`ORACLE_FUNCTIONS_ENABLED`, `ORACLE_DEVOPS_ENABLED`, `AZURE_PIPELINES_ENABLED`, `REGISTRY_ENABLED`, `CLOUD_AZURE_FUNCTIONS`, `CLOUD_RUN_CONTAINERS`.
The limits (memory, timeouts, counts, sizes) have safe defaults and upper bounds in the same files.

Nothing is added to `app/config.py`.

## Keys

A key sees only the names under its own prefix. The prefix is a column of `cloud_keys`:

- `function_prefix`: Lambda, Cloud Functions, Azure Functions, Oracle Functions and builds (`--functions`);
- `run_prefix`: Cloud Run (`--cloudrun`);
- `container_prefix`: ECS, EC2, Azure containers and Oracle containers (`--containers`);
- `vm_prefix`: Azure virtual machines (`--vms`);
- `registry_prefix`: the image registries (`--registry`).

A key with a NULL prefix sees no name of that service. An empty prefix sees every name.
The rule is in `access.py` (`may_use`).

## Refusals

A call that cannot work on one machine is refused with the cloud's own error code and a plain sentence.
It is never accepted and then ignored.
Examples: a Lambda layer, a Cloud Run IAM policy, an Azure Container Apps certificate, an ECS job run,
an Oracle build, and a source build that needs a real cloud.

## Not written

These are refused or not built, with the reason:

- Amazon Lambda: layer version permissions for other accounts, YAML buildspecs (no YAML reader is allowed), build sources other than none, and artifacts sent to buckets.
- Google Cloud Functions: worker pools, and GitHub and Bitbucket configs.
- The build runners of Cloud Build, CodeBuild and ECS jobs are written, see the part pages; the server starts them (`app/cloud/compute/running.py`).
- Amazon ECS: a job's log is kept as its last lines on the task row; the ECS API has no log call, so no call serves it here.
- Google Cloud Run: instances, source builds, image exports and IAM policies, refused by design.
- Azure Container Apps: revisions, jobs, certificates, private endpoints and `getAuthtoken`.
- Azure Container Instances: exec, attach and profiles. Azure virtual machines: extensions, capture, disk attach and patching.
- Azure Pipelines: YAML pipelines, repositories and other tasks are refused, see [compute-azure-pipelines.md](compute-azure-pipelines.md).
- Oracle: OCI DevOps is in [compute-oracle-devops.md](compute-oracle-devops.md), where a build run is refused because no repository is kept here.

## Not confirmed

These facts were written from the official client's shipped code, or from memory where the documents were unclear. Check them first when the live scripts run:

- Docker API shapes: digest pulls through `fromImage`, the `/build` parameters, the `/images/load` reply, and the disk limit (`StorageOpt`), which needs xfs quotas and may refuse every run on this machine.
- Lambda: the runtime box's `FunctionError` detection and header values, the CodeBuild error status (400 used), `sleep` and `sh` being present in build images, and `post_build` being skipped after a failure.
- Cloud Functions: the Cloud Build operation and global build names, function IDs that start with a letter, and the order of server claims against Cloud Tasks.
- Cloud Run: patch semantics when no update mask is sent (a full replace), and the REST transport with a plain HTTP address in the live script.
- Oracle invoke: the protocol on port 8080 (a plain POST to `/`), the 200 and 202 status codes, and the work-request header.
- ECS and EC2: the JSON error key and status, the EC2 names of `DeleteTags` and the XML fields, and the EC2 state codes.
- Azure: the management audience, the `azure-mgmt-web` method names, and the error codes, which are named by us.
- Registry: the Artifact Registry `dockerImages` name format, the ECR error names and statuses, and the Google access-token path on the Docker tokens.

## Tests and live checks

- Unit and route tests are in `api/tests/cloud/test_compute_*.py`. They use a fake driver and no database unless named.
- Live scripts are in `api/tests/live/cloud_compute_*.py`. They use the official client and run against a server with the switches on.
- `api/tests/cloud/test_compute_package.py` checks the prefix rule, the table names, and the claims.

