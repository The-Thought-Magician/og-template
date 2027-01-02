# Azure Container Registry management

This is our own management for Azure Container Registry (`Microsoft.ContainerRegistry`, api-version 2026-11-01).
It makes and changes registries, their admin passwords and their usage, on this machine.
Pushes and pulls are not part of this page: they go through the shared registry data plane (see "Data plane" below).
The calls are tested with a fake, not live.

## Switches

- `CLOUD_AZURE_REGISTRY` (off): every call is refused until it is true.
- `CLOUD_AZURE_REGISTRY_MAX` (8): registries kept at once.
- `CLOUD_AZURE_REGISTRY_HOST` (`127.0.0.1:8443`): the login server every registry shows. It is this machine's address,
  never a name under the cloud's own domain.
- `CLOUD_AZURE_REGISTRY_MAX_REPOS` (100): the limit in the usage call.

## Built

- Registries: create (PUT, 201), change (PUT on an existing one, 200), get, list by subscription and by resource group,
  update (PATCH: tags, SKU, properties), delete (also deletes the repositories named `<registry>/...` in the shared store).
- Name check (`checkNameAvailability`): invalid names and taken names are answered as the cloud does.
- Admin passwords: list (`listCredentials`) and regenerate one of the two (`regenerateCredential`).
  The passwords are sealed with the server secret in the database.
- Usage (`listUsages`): the repositories of the registry against the limit.
- Operations list.
- Properties accepted: SKU (Basic, Standard, Premium), location, tags, `adminUserEnabled`, `publicNetworkAccess`,
  `anonymousPullEnabled`, `zoneRedundancy`, `networkRuleBypassOptions`, `networkRuleBypassAllowedForTasks`,
  `roleAssignmentMode`.
- Keys: a registry name must start with the key's `registry_prefix`, in lower case.
- Names are read as the path's own parts: an encoded slash (`%2F`) stays inside one name and is never taken for the separator of an action.
- A registry's repositories are found under its name in lower case, whatever case the registry has (`MyReg1` holds `myreg1/...`).
- A delete removes every one of those repositories, in batches, before the registry row goes.

## Tasks and runs

- Tasks (`registries/{name}/tasks`): create (PUT, 201), change (PUT 200, PATCH), get, list, delete, and `listDetails`.
  Their calls take api-version 2019-04-01 (the version the 2019 SDK writes them for) or 2026-11-01.
- A task holds one step: an encoded task, sent as base64 of a small task file.
  The file is read in one form only: an optional `version:` line, then `steps:`, then one `- cmd: <text>` line per step.
  Any other line is refused by number, and its text is never printed.
- A run (`scheduleRun` with `TaskRunRequest` or `EncodedTaskRunRequest`) is queued and handed to the build runner
  (`azure_registry_runs.py`). The runner uses the same box as Azure Pipelines (`azure_pipelines_run.py`): one container,
  each step a shell line run in it in order, and a failed step ends the run.
- Run calls: list, get, change (PATCH, archive only off), cancel, and `listLogSasUrl`.
  A queued run is canceled at once; a running one stops before its next step.
- Statuses: Queued, Started, Running, Succeeded, Failed, Canceled, Timeout, Error.
- The log is kept in the database per run, cut at `CLOUD_AZURE_REGISTRY_RUN_LOG_KB`, and read through the link of `listLogSasUrl`.
  The link is signed with a key made when the server starts, so it stops working at a restart and after one hour.
- Each refusal is one plain sentence: a Docker build, a task file from a source, a trigger, a managed identity, a registry
  login, an archive, a platform other than Linux amd64, more than one CPU, a timeout over the limit, a disabled task,
  a value with a bad name, a filter on the run list, and a run over the count kept by `CLOUD_AZURE_REGISTRY_RUNS_MAX`.
- Switches: `CLOUD_AZURE_REGISTRY_RUNS` (off) turns runs on; a run also needs `CLOUD_RUN_CONTAINERS=true`, so the
  runner is set by the server only then.
- Settings: `CLOUD_AZURE_REGISTRY_TASKS_MAX` (20), `CLOUD_AZURE_REGISTRY_RUN_IMAGE` (`alpine:3.20`),
  `CLOUD_AZURE_REGISTRY_RUN_MEMORY_MB` (512), `CLOUD_AZURE_REGISTRY_RUN_MINUTES` (60), `CLOUD_AZURE_REGISTRY_RUN_LOG_KB` (1024).
- Values of a run are kept in the run's row as sent, secret ones too, and are set as variables of the box.
  The runner does not print them itself, but a step that echoes a variable prints it into the log.
- Not built: a step's `cmd` runs as a shell line in the box, not as a container of the image the step names.
  A `cmd` that calls `docker` fails in the box, because the box has no Docker.

## Refused by name

- Import of an image from another registry (`importImage`): it needs a network to that registry.
- Token and scope map calls (`tokens`, `scopeMaps`, `generateCredentials`): the data plane's token login is not built.
- Webhooks, replications, cache rules, credential sets, connected registries, private links and private endpoints: network.
- Docker builds, task files read from a source address, build source uploads, and triggers (source, base image, timer).
- Task runs of the 2019-06-01-preview API (`taskRuns`), agent pools and pipeline runs.
- Managed identities, customer keys, network rules, retention and other policies, regional endpoints: not built.
- Dedicated data endpoints and the Classic SKU.

## Data plane

- The data plane (`/v2/`) is shared; it does not know which registry a push belongs to.
- A repository of a registry is meant to be the shared row `<registry>/<repository>`; the usage and the delete read it so.
- No call creates that row yet. A push to a new repository is refused by the data plane until a repository exists.
  The owner must decide how that works (an open question for the owner).

## Not confirmed

- The api-version 2026-11-01 and the paths are taken from the official Python client `azure-mgmt-containerregistry` 16.0.0.
- The error codes `AdminUserDisabled`, `RegistryNameAlreadyExists`, `QuotaExceeded` and `AuthorizationFailed` are named by this server.
- The usage names and units, and the names of the operations list entries, are not confirmed against the service.
- The status codes of delete (200) and of the long-running create (201 with the final state) follow the client's shape; the
  service may answer 202 for a long-running call.
- Tasks and runs: the paths, methods, status codes and field names are from the official Python client
  `azure-mgmt-containerregistry` 10.3.0, profile 2019-04-01 (its `v2019_04_01` folder), not from the 16.0.0 client,
  which has no task calls. The REST spec was not read.
- The run type `QuickRun`, the run id form, the names of the refusal codes `RunNotCancelable`, `ResourceNotFound` for a task,
  and the task name limit (letters and digits, 1 to 50) are not confirmed.
- The log link uses `http://` and the registry's host setting. The scheme the server serves is not confirmed.
- The runner's `cmd` semantics differ from the cloud's: see "Tasks and runs".
- Whether a run's `scheduleRun` answer should be 202 with a poll header instead of 200 with the finished run is not confirmed.
- No real container was run and no link was tried.
- The live script `tests/live/cloud_compute_azure_registry.py` passed on 2027-01-02 with azure-mgmt-containerregistry 16.0.0.
