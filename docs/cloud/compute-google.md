# Google Cloud Functions and Cloud Build on our own server

This part answers the REST calls of Cloud Functions (2nd gen) and Cloud Build, so the official Python
clients work against our server when only the address and the keys change.
It is tested with a fake, not live.

## What works

- Functions (2nd gen): create, get, list, patch, delete, the runtime list, the source upload URL,
  and the download URL of a source.
- Builds: create, get, list, cancel, retry, and the operations of both, get and list.
- A deploy or a build makes a build record and an operation. The operation is done when the build
  runner ends the build. The server starts the runner (`compute/running.py`); with none, a build is refused.

## What is refused, and what to do instead

Each refusal is a sentence in the cloud's error shape, with the HTTP status of the topics part.

- 1st gen functions through the 2nd gen calls (`environment` GEN_1 on `/v2`): use the 1st gen calls below, or create a 2nd gen function.
  The upload URL call refuses GEN_1 too, with the same sentence, and it reads the body it is sent.
- Event triggers other than a Pub/Sub topic publish (`eventType`): they need Eventarc, which is not here.
- Customer keys (`kmsKeyName`): this server keeps the keys of its own data.
- Source from a repository or a Git address: upload the source archive.
- Secret variables and secret volumes: put plain values in `environmentVariables`.
- VPC connectors, direct VPC access, service accounts and binary authorization: not built.
- More than one copy, warm instances, and traffic split between revisions: not built.
- Internal-only ingress: not built.
- Build approvals, build substitutions, build secrets, build artifacts and push to a registry: not built.
- Parallel build steps (`waitFor` other than `-`): the steps run one after another.
- Build options other than their defaults: refused, one option at a time.
- Function upgrades and detach: not built. Delete the function instead.
- IAM policies (`getIamPolicy`, `setIamPolicy`, `testIamPermissions`): no IAM on this server.
- Filters and ordering on lists: not built. Lists show every name the key may see, by name.
- `:call` of a 2nd gen function, and every other call this server does not have: answered as not found.

## How a key sees names

- A key has a name prefix for functions, `--functions PREFIX`.
- A key with no prefix sees and uses no function.
- A key with a prefix sees only the functions whose names start with it.
- A plain build has no name, so only the key that made it sees it.
- A build of a function is seen by the key that may see that function.

## Settings

All are off or safe by default. Put them in `.env` or in the environment.

- `GOOGLE_FUNCTIONS_ENABLED` (default `false`): off means every deploy and build is refused. Reads still answer.
- `GOOGLE_FUNCTIONS_RUNTIMES` (default `{}`): a JSON map from runtime name to base image, such as
  `{"python312": "python:3.12-slim"}`. Only these runtimes can be deployed.
- `GOOGLE_FUNCTIONS_MAX_FUNCTIONS` (default `32`): functions one project may keep in one location.
- `GOOGLE_FUNCTIONS_MAX_SOURCE_MB` (default `8`, most `8`): a source archive. The body limit of the cloud calls is 8 MB.
- `GOOGLE_FUNCTIONS_CALL_SECONDS` (default `60`, from `1` to `540`): how long a 1st gen `:call` or webhook waits for its box.
- `GOOGLE_FUNCTIONS_UPLOAD_MINUTES` (default `60`): how long an upload URL works.
- `GOOGLE_FUNCTIONS_MAX_RUNNING_BUILDS` (default `4`): builds that are queued or running, all projects together.
- `GOOGLE_FUNCTIONS_BUILD_MINUTES` (default `10`): the longest time one build may run.
- Also needed: `CLOUD_RUN_CONTAINERS=true`, from the container driver. Without it a deploy or a build is refused.
  The memory and CPU of a function are kept under `CONTAINER_MAX_MEMORY_MB` and `CONTAINER_MAX_CPUS`.

## Limits and sizes

- A function's memory is `M`, `Mi`, `G` or `Gi` (such as `256M` or `1Gi`), and it may not be above the container limit.
- A function's CPU is from 0.05 up to 2.
- A timeout is from 1 to 3600 seconds.
- Environment variables: at most 64 names, 4 KB each value.
- A build has at most 100 steps, and each step at most 64 arguments.
- An upload is kept in the database. It is removed at its time, unless a function or build uses it.

## Where the code is

- `api/app/cloud/compute/google_functions.py`: the router, `matches`, `answer`, `render`.
- `api/app/cloud/compute/google_functions_calls.py`: functions.
- `api/app/cloud/compute/google_functions_builds.py`: builds, and `finish`, which the runner calls.
- `api/app/cloud/compute/google_gen1_runner.py`: the 1st gen runs (deploy, call, event, webhook) in boxes through the driver; `google_gen1_calls.py` answers the calls that wait; `google_gen1_runs.py` keeps the runs and makes the Pub/Sub events; `google_gen1_handoff.py` hands a run to the runner.
- `api/app/cloud/compute/google_functions_ops.py`: operations.
- `api/app/cloud/compute/google_functions_uploads.py`: source uploads and downloads.
- `api/app/cloud/compute/google_functions_spec.py`: what a function and a build may be.
- `api/app/cloud/compute/google_functions_json.py`: the JSON of each resource.
- `api/app/cloud/compute/google_functions_store.py`: the reads and writes, all with bound values.
- `api/app/cloud/compute/tables_google_functions.py`: tables `cloud_google_functions`, `cloud_google_builds`, `cloud_operations`, `cloud_function_uploads`.
- `api/app/cloud/compute/settings_google_functions.py`: the settings above.

## 1st gen functions (the v1 API)

- Paths: `/v1/projects/*/locations/*/functions`, with create, get, list, patch and delete, and `:generateUploadUrl`.
- The body is the v1 CloudFunction: `runtime`, `entryPoint`, `httpsTrigger`, `sourceUploadUrl`, `timeout` (`60s`, up to `540s`), `availableMemoryMb` (128 to 8192), `environmentVariables`, `labels`, `maxInstances` and `minInstances`.
- The source is the archive sent to `generateUploadUrl`, and it is used by one function only.
- A function is kept in its own table, and a create or a change is a deploy run: the function stays DEPLOYING until the run ends, and the operation is done then.
- A delete ends at once and removes the function and its source.
- Refused with a sentence: event types other than a Pub/Sub topic publish, retries of a failed event, Cloud Storage and repository sources, secrets, VPC, service accounts, customer keys, and internal-only ingress.
- A function has one trigger: `httpsTrigger` or `eventTrigger`, not both, and a create needs one of them.
- A field this server does not know is refused by its name, and never dropped.
- A deploy run unpacks the source into a volume and copies it in with the runtime's image; it does not run the entry point, so a deploy that succeeds shows that the source and the image are both here.
- `:call` makes a run: the entry point runs in the copied source as the command, with the data in the environment variable `FUNCTION_INPUT`, and the answer is the output as `result`, or the failure as `error`.
- The call waits up to `GOOGLE_FUNCTIONS_CALL_SECONDS` (60 by default, at most 540) for its run, and a run that does not end in that time answers with an error.
- The input of a run is at most 32 KB, and its output is kept up to 64 KB.
- An HTTP function's `httpsTrigger.url` is `https://HOST/google/functions/gen1/PROJECT/LOCATION/NAME`, given with the request's own host.
- A request to that URL, of any method, goes to the box as JSON in `FUNCTION_INPUT` (method, path, query, the content type, the user agent, the accept header, and the body in base64), and the box's output is the body of the answer.
- A function with `securityLevel` SECURE_ALWAYS takes only a request with an access token from our own sign-in; the roles of the token are not checked.
- A Pub/Sub topic trigger (`eventTrigger` with `google.pubsub.topic.publish` and `projects/P/topics/T`) makes one run for each message published to that topic, with the message and its context as JSON in `FUNCTION_INPUT`.
- The publish that makes those runs is refused as a whole when the container service is off, so no message is accepted and ignored.
- An operation of 1st gen is read at `/v1/projects/*/locations/*/operations/*`, which is the path of Cloud Build's operations too: a 1st gen name is found first.

## Build triggers (Cloud Build)

- Paths: `/v1/projects/*/triggers` and `/v1/projects/*/locations/*/triggers`, with create, get, list, patch (with `updateMask`), delete, and `:run`.
- A trigger keeps an inline `build` with its steps, checked the way a build's steps are, and its `name`, `description`, `tags`, `substitutions` and `disabled`.
- A run queues a build of that inline build, with the trigger's substitutions and the run's; the build then waits for the runner, as every build does.
- A run on a repository commit (`repoName`, `branchName`, `commitSha`, `tagName`) is refused: this server has no repository.
- Refused with a sentence: repository, GitHub, Bitbucket and Developer Connect sources, Pub/Sub triggers, webhooks (`:webhook`), approvals, filters, service accounts and build files in a repository.
- A trigger's name must start with the key's prefix, as a function's does.

## Not built yet

- The build runner (`google_functions_runner.py`): it runs each step in a container through the driver, keeps the log in the build row, and calls `finish`.
  Until then no function becomes ACTIVE and no build ends.
- Event retries of 1st gen functions, and an event trigger's topic is not checked to exist.
- Pub/Sub event triggers of build triggers: they need a subscriber on our topics, which is not written.
- Calling a 2nd gen function over HTTP: its `url` is empty, and the proxy that would serve it is not written.
- Webhooks of build triggers: they need the secret service read on each call, which is not written.
- Cloud Functions 1st gen (the v1 API, with its own resource shape).
- Build webhooks (the secret of the trigger is not read yet), repository and Git triggers, Pub/Sub triggers, worker pools, and connected repositories.
- The gRPC form of these services. The clients are used with `transport="rest"`.

## gRPC door

Cloud Functions v2 (`grpc_google_functions.py`), Cloud Build v1 (`grpc_google_build.py`) are served over gRPC on `CLOUD_GRPC_PORT`.
Each method is the REST call of the same route, with the same answer, key checks and refusal status as the JSON door.
Their operations are read through the one Operations service (`app/cloud/grpc/operations.py`).
Not built over gRPC: the methods the REST door refuses (they give the same refusal) and Cloud Build worker pools and repository configs, which have no REST route here.
Tested with the official clients on 2027-01-02: `google-cloud-functions` 1.25.0 and `google-cloud-build` 3.44.0, with `tests/live/cloud_compute_google_grpc.py` (lists, and a call with no token). The script's region is the server's CLOUD_REGION.

## Not confirmed

- Function IDs start with a letter. The client docstring gives only the length and the characters.
- The operation name of a global build, and the form of a build ID.
- Which runtimes Google lists. This part lists only the runtimes of our settings, with name, display name and environment.
- The meaning of `ALLOW_ALL` ingress in Google's own service, compared with this server.
- The 1st gen operation name format (`projects/*/locations/*/operations/*` here), and whether Google names 1st gen operations with `operations/*` only.
- Whether a 1st gen operation read with a Functions-only token is accepted: here it is read under the Cloud Build token's audience.
- The 1st gen list page token: here it is a number this server gives.
- Not confirmed: the box contract of 1st gen runs (the entry point as the command, the input in `FUNCTION_INPUT`) is this server's own; Google's runtime, which runs the function framework, is not run here.
- Not confirmed: the shape of a Pub/Sub event as the function gets it, and of the webhook's request as JSON.
- Not confirmed: which roles a `SECURE_ALWAYS` call needs; here any valid access token is accepted.

## Checks

The tests are in `tests/cloud/test_compute_google_*`.
The live script `tests/live/cloud_compute_google.py` passed on 2027-01-02 with google-cloud-functions 1.25.0 and google-cloud-build 3.44.0 (upload, deploy, get, list, delete, build).

## Build runner

- The source archive is read when the build starts, and it must be a gzipped or plain tar of files and folders.
- Links and devices in the archive are refused, and a file is never written over another.
- The archive is unpacked into the files folder of the driver, and its top entries are copied into a volume.
- Each step runs as one job of the driver, with the volume at `/workspace`, in order.
- A step's entrypoint, when set, comes before its args; the image's own entrypoint is kept, so a step with both may not match Cloud Build (Not confirmed, see the driver).
- A step with a `dir` runs its words in that folder; it needs an entrypoint or args.
- The log is kept in the build's `logs` column, cut to `GOOGLE_FUNCTIONS_MAX_LOG_KB`; `logUrl` stays empty, because Cloud Build's log bucket is not on this machine.
- The time limit is the build's timeout, cut to `GOOGLE_FUNCTIONS_BUILD_MINUTES`.
- A cancel is read between steps, so a step already running is not stopped in the middle.
- Each step's memory is `GOOGLE_FUNCTIONS_BUILD_MEMORY_MB`; the steps' images must be on the machine already.
- Not confirmed: the results' `images` and `buildStepImages` are empty.


## Other behaviour

- Running a build trigger hands its build to the build runner, so it starts; before, it waited for ever.
- The operation of a trigger run is named by its build, so the runner closes it when the build ends.
- A build step's folder must stay inside the workspace: an absolute path or a parent folder is refused.
- A build row is locked when the runner starts it, finishes it, and when it is cancelled, so the two cannot both write it.
- Not built yet: Pub/Sub triggers of build triggers and webhooks of build triggers (they need a topic subscriber and the secret of a webhook).
