# Azure Pipelines builds

Tested with a fake, not live.

## What it serves

The Azure DevOps build API, in its own paths: `/{organization}/{project}/_apis/build/...`, with the locations list at `OPTIONS /{organization}/_apis`.
The official client (azure-devops, build client 7.1) works when its base address is `{our address}/{organization}` and its key is the Basic sign-in below.

- Definitions: list, get, create, update (PUT) and delete.
- Builds: queue, list, get, cancel (PATCH with status `cancelling`) and delete (only when not running).
- Logs: the list of a build's step logs, and each log as plain text, with `startLine` and `endLine`.
- Timeline: one record per step, and one job record.

Code: `api/app/cloud/compute/azure_pipelines*.py`, tables in `tables_azure_pipelines.py`, settings in `settings_azure_pipelines.py`.
Facts: from the azure-devops 7.1.0b4 client.

## Switches

- `AZURE_PIPELINES_ENABLED` is false by default, and every call is refused while it is.
- Builds also need `CLOUD_RUN_CONTAINERS=true`, because each build runs in a container.
- `AZURE_PIPELINES_IMAGE` is the one image every build runs in; it must be on the machine already.
- The limits are `AZURE_PIPELINES_MEMORY_MB`, `AZURE_PIPELINES_MAX_RUNNING`, `AZURE_PIPELINES_MAX_DEFINITIONS`, `AZURE_PIPELINES_MAX_MINUTES`, `AZURE_PIPELINES_MAX_STEPS` and `AZURE_PIPELINES_MAX_LOG_KB`.

## Sign-in and keys

- A call signs in with HTTP Basic: the key's ID as the user name, and the key's secret as the password.
- Only an Azure key is accepted, and its secret is checked the same way as the Azure sign-in checks it.
- A key sees and changes only the definitions whose names begin with its function prefix (`--functions` on `key add`).
- A key with no function prefix sees no definition and no build.

## Definitions and steps

- Only the designer form is read: process type 1, with one agent job.
- Each step is a Bash task or a Command line task. Its script runs with `sh` in the build's container.
- A `$(Name)` macro in a script becomes the shell variable of that name, when the name is a variable of the build. Predefined names are `Build.BuildId`, `Build.BuildNumber`, `System.TeamProject` and `Build.DefinitionName`.
- A variable is passed as an environment variable, so its value is never written into a shell line.
- A secret variable's value is kept, and it is never sent back by a read.
- Conditions: `succeeded()` (the default), `always()` and `failed()`. A step with `continueOnError` does not end the build.
- A step may name a working folder inside the container, and it must be absolute with no parent folders.

## Refusals (plain sentences, with the cloud's error shape)

- YAML pipelines: the steps are in a file in a repository, and this machine reads no repository.
- Repositories, and any checkout: the build runs with no source.
- Tasks other than Bash and Command line, PowerShell included (the image has no PowerShell).
- Triggers, variable groups, demands, retention rules, build options, and server or deployment-group jobs.
- Script files in a repository, standard error as a failure, and the conditions other than the three above.
- Queue fields this machine does not read, and list filters it does not read.

## The runner

- A build is queued as `notStarted`, and the runner takes it in the background after the queue call's transaction ends.
- The runner starts one container with `sleep`, runs each step with `execute`, and removes the container at the end.
- Each step's output is kept as its log, and the timeline records each step's result.
- A build ends `completed` with result `succeeded`, `failed` or `canceled`.
- A cancel stops the build before its next step; a step that is already running is not stopped in the middle.
- The time limit is the job timeout, cut to `AZURE_PIPELINES_MAX_MINUTES`; a step past its own limit fails.
- No runner is set means the queue call is refused, and its row is not kept.

## Not written

- YAML pipelines, repositories and checkouts, and tasks other than Bash and Command line (refused, as above).
- Build retention, build tags, reports, work items, artifacts and attachments, badges, metrics and the other build calls the client has.
- Zip downloads of logs (`get_build_log_zip`, `get_build_logs_zip`).
- Retention leases, and a build's `update_builds` (many builds at once).
- Agent pools and agents: one image runs every build.

## Not confirmed

- The designer task IDs of Bash (`6c731c3c-3c68-459a-a5c9-bde6e6595b5b`) and Command line (`d9bafed4-0b18-4f58-968d-86655b4d2ce9`), and their input names. The live script checks them.
- Process type 1 as the designer and type 2 as YAML.
- The error type names (`typeKey`) and the status strings of builds and results. These are this machine's own choices, in the client's spelling.
- That the image has `sleep` and `sh`.
- That the Basic sign-in is what the official client sends; msrest was not read.
- The paging header of lists (not sent: lists answer all their items up to `$top`, which is at most 500 for builds and 1000 for definitions).
- Delete answers 204.
- Logs are served as `text/plain`, and a log's lines are counted with newlines.

## Tests

- Unit checks: `api/tests/cloud/test_compute_azure_pipelines_units.py`.
- The live script `tests/live/cloud_compute_azure_pipelines.py` passed on 2027-01-02 with azure-devops 7.1.0b4 (definition, build, log and timeline).
