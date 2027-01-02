# Google Cloud Run on our own cloud: services, worker pools and jobs

This part answers the Cloud Run v2 REST calls of the official client, so that the client works
against our server when only its address and its key change.
It runs containers only through the shared driver (`app/cloud/containers`), on this machine.

## What it is, in plain words

A Cloud Run service is one container that answers HTTP.
Here it is one Docker container on 127.0.0.1, with a port that the service's `uri` shows.
A worker pool is one container that listens on nothing.
A job would be one container run to an end, but running a job is refused here (see below).

## Off by default

Two switches must be on before any container starts:

- `CLOUD_RUN_CONTAINERS=true` (the driver's switch, see `containers.md`).
- `GOOGLE_CONTAINERS_ENABLED=true` (this part's switch).

With either off, a create or an update that would start a container is refused with one plain sentence.
Reads of what exists still answer, and jobs can be kept without a container.

## Settings

Each value is off or safe by default.

| Name | Default | What it does |
| --- | --- | --- |
| `GOOGLE_CONTAINERS_ENABLED` | `false` | Turns the starting of containers on. |
| `GOOGLE_CONTAINERS_IMAGES` | `[]` | Image prefixes that may be pulled, as a JSON list, such as `["docker.io/library/"]`. Empty refuses every pull. |
| `GOOGLE_CONTAINERS_MAX_RESOURCES` | `16` | Services, worker pools and jobs kept, across all projects. |
| `GOOGLE_CONTAINERS_MAX_REVISIONS` | `20` | Revisions kept for one service or worker pool. |
| `GOOGLE_CONTAINERS_MAX_VOLUMES` | `2` | Empty folders one revision may mount. |
| `GOOGLE_CONTAINERS_MAX_VOLUME_MB` | `512` | The largest empty folder, in MB. |
| `GOOGLE_CONTAINERS_VOLUME_MB` | `512` | The size of a folder when the call names none. Must not be above the cap. |
| `GOOGLE_CONTAINERS_DISK_MB` | `1024` | The disk of one container, in MB. |
| `GOOGLE_CONTAINERS_PIDS` | `256` | The processes of one container. |

The driver's own limits (memory, CPU, the port range on 127.0.0.1, the totals) are in `containers.md`.

## Calls

All under `https://run.googleapis.com/` in the client, and `/v2/projects/{p}/locations/{l}/` on our server.

- Services: create (`serviceId`), get, list, patch (with `updateMask`, `allowMissing`, `forceNewRevision`), delete (with `etag`).
- Worker pools: create (`workerPoolId`), get, list, patch, delete.
- Jobs: create (`jobId`), get, list, patch, delete.
- Revisions of services and worker pools: list, get, delete.
- Operations: get, wait and delete, each by its name, and cancel (refused, see below).
- Executions of a job: list (always empty here), and the lookups of an execution (always not found).

Every write answers with an operation that is already done.
The operation's name starts with `run-`, and only the key that made it can read, list or delete it.

## How a change starts and stops a container

A service or worker pool starts its first revision when it is created.
A change that alters the template starts a new revision first, and stops the old one after the new one runs.
So a failed start leaves the old revision serving, and the old port is freed only when the new one is up.
A stopped revision keeps its row, so it can be read and listed, but it serves nothing.
The revision that takes the traffic cannot be deleted, and a revision cannot be sent traffic once it is stopped.

A container gets its memory and CPU from its limits, or 512Mi and 1 CPU when it names none.
It listens on port 8080 when a service names no port.
Its port is published on 127.0.0.1 only, from the driver's range.
It runs as the driver's user, with no extra rights, no host folder and no Docker socket.

## What is refused, and why

Each refusal is an error in Google's shape with one plain sentence: 501 for a feature not built, and 400, 403, 409 or 429 for a call this machine does not allow.
The sentence names the feature, so the owner can see what this machine does not do.

- Building from source, and exporting images (`sourceCode`, `buildConfig`, `builds:submit`, `:uploadSource`, the `:export...` calls): the build group does that.
- Running a job (`:run`): the container driver does not report a container's exit code, so a run cannot say whether it worked.
- Cloud Run instances (`/instances`): not built.
- Access policies (`getIamPolicy`, `setIamPolicy`, `testIamPermissions`): this server has no IAM.
- Command and arguments, working folder, startup and health probes, and `dependsOn`: the driver starts the image with the command it was built with, and runs no probes.
- Two or more containers in one revision: a sidecar would need a network between the two, and the driver gives each container its own.
- Cloud disks, shares and secret mounts, memory-backed folders and sub-paths: only empty folders on disk are mounted.
- Secret references in environment values: send the value as plain text.
- Timeouts, request concurrency per instance, session affinity, service accounts, VPC access, customer keys, node selectors, sandboxes, workload identity, ambient networking, GPUs, binary authorization, identity-aware proxy, SSH, threat detection, multi-region, custom audiences, delayed executions, run tokens, instance splits, tags, traffic split between revisions, manual or utilization scaling, and ingress other than the default.
- A scale above one instance, and `validateOnly`.
- Annotations (no effect here, so not kept).
- A revision or a name that is used already, a name outside the key's prefix, and a name the pattern does not allow.
- An image outside `GOOGLE_CONTAINERS_IMAGES`, and a call past the totals.

## Where the cloud differs from this machine

- One instance always runs. A minimum of 0 is accepted, but the service does not scale to zero.
- Requests are not timed out, and no health check runs. These fields are refused, not ignored.
- Deleted resources are not kept. `showDeleted` returns nothing extra, because nothing is kept.
- Every write is finished when it answers, so no operation is ever pending.
- The address is plain HTTP on 127.0.0.1. No IAM checks the caller, so anyone on this machine who has a key can use it.
- The operations list of a location is answered by the Cloud Tasks part, so only a named Cloud Run operation is read here.
- Location names are labels. Any name of letters, digits and dashes is kept, and nothing checks it against a real region.

## Keys

A key made with `--cloudrun PREFIX` may use only the names that start with the prefix.
A key with no prefix may use no Cloud Run name at all.
A read of a name outside the prefix answers 404, as if it did not exist; a write answers 403, with the sentence that says how to make a key.

## gRPC door

Cloud Run v2 is also served over gRPC by `app/cloud/compute/grpc_google.py` (tables and handlers), on `CLOUD_GRPC_PORT`.
Each method becomes the REST call its route takes and calls the same answer, so both doors give the same result and the same status.
The status is the one named by the refusal's code, as Cloud Run v2 names it: ALREADY_EXISTS for a name in use, INVALID_ARGUMENT for a wrong value, ABORTED for a stale etag, NOT_FOUND for a missing resource.
Long-running calls return `google.longrunning.Operation`, read by the one Operations service in `app/cloud/grpc/operations.py`.
Tests: `tests/cloud/test_compute_grpc_google_*.py`.
Tested with the official client on 2027-01-02: `google-cloud-run` 0.16.3, with `tests/live/cloud_compute_google_grpc.py` (Cloud Run, Cloud Functions, Cloud Build and Artifact Registry lists, and a call with no token).

## Files

- `app/cloud/compute/google_containers.py`: the route, the sign-in and the answers.
- `app/cloud/compute/google_containers_names.py`, `_spec.py`, `_values.py`: names, the checks of each field, and the answers' shape.
- `app/cloud/compute/google_containers_resources.py`, `_revisions.py`, `_ops.py`: the calls on resources, revisions and operations.
- `app/cloud/compute/google_containers_runtime.py`, `_store.py`: the driver calls and the rows.
- `app/cloud/compute/tables_google_containers.py`, `settings_google_containers.py`, `grpc_google.py`: tables, settings and the gRPC tables.

## Tests

The unit tests need no network, no Docker and no database: `tests/cloud/test_compute_google_containers_units.py`.
The HTTP tests use the shared fixtures and a fake driver: `tests/cloud/test_compute_google_containers_http.py`.
The live script runs the official client against a running server: `tests/live/cloud_compute_google_containers.py`.
The live script `tests/live/cloud_compute_google_containers.py` passed on 2027-01-02 with google-cloud-run 0.16.3.

## Not confirmed

- The exact names of the operation's metadata (`@type` and `verb`) are as the client's types carry them; the cloud's own values are not checked.
- The condition names (`Ready`, `CONDITION_SUCCEEDED`) come from the client's enum; the cloud's text for each state is not checked.
- Whether a missing `updateMask` replaces the whole resource, as written here, is not confirmed against the cloud.
- Whether the cloud keeps deleted resources for a while is not confirmed; this machine keeps none.
- The REST transport of the official client with a plain HTTP address, and its self-signed token audience, are not confirmed by a run.
- The default `timeout` and `maxInstanceCount` that the cloud fills in are not copied; this machine stores only what the client sent.
- The defaults this part uses at run time (1 CPU, 512Mi of memory, port 8080) are from memory of the cloud's documentation, not checked against a source.
- The revision names this machine makes (the service name, a counter and three characters) are ours; the cloud's own naming is not confirmed.
