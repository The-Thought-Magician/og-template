# Amazon Lambda and CodeBuild on this machine

This part gives Lambda's functions and CodeBuild's build projects to the cloud server, in Amazon's own wire shapes.
The official clients (boto3) work against it by changing only the address and the keys.
Its code is in `api/app/cloud/compute/`.

Status: tested with a fake, not live.

## Less separate than a virtual machine

A function and a build run in a container, which shares the kernel of this machine.
A kernel bug can reach other containers and the host, while a real virtual machine has its own kernel.
The limits of memory, CPU, processes and disk are the same as the container driver's (see `containers.md`).

## Off by default

Functions are off until `FUNCTIONS_ENABLED=true`, and builds until `BUILDS_ENABLED=true`.
Both also need `CLOUD_RUN_CONTAINERS=true`, because a call that runs code starts a container.
While they are off, every call is refused with a plain sentence, and nothing is stored.

## Lambda: what is served

- Functions: create, get, get configuration, list, update the code (zip only), update the settings, delete.
- Versions: publish, list versions. An unchanged `$LATEST` gives back the last version.
- Aliases: create, get, update, delete, list, with one second version and a routing weight.
- Invoke: `RequestResponse` waits for the answer, `Event` answers 202 at once and runs in the background, `DryRun` checks and answers 204.
- InvokeAsync: the same as `Event`, with the body as the payload.
- Layers: publish a version, get a version (by name and number, or by ARN), list versions, list layers, remove a version.
  A function names its layer versions in `Layers` (at most 5), and each box unpacks them into `/opt`, after its own code.
- Event source mappings from our own queues (SQS): create, get, list, update, delete.
  A background poller reads each enabled mapping, calls the function with the batch in SQS's event shape, and deletes the messages the call does not report as failed.
- Function URLs: create, get, update, delete, list, per function and qualifier, with AuthType `NONE` or `AWS_IAM` and CORS rules.
- Tags on a function: tag, list, untag.
- Reserved concurrency: put, get, delete. A reserved number of 0 stops all calls of the function.
- Account settings: this machine's own limits and usage, in Lambda's names.

The code is a zip of at most 50 MB, sent in the call as base64, and the cloud's call body cap of 8 MB applies first.
The code is unpacked into a build folder under `CONTAINER_FILES_DIR`, and built into an image on the runtime's base image.
A zip with a link in it, or a file name that climbs out of the folder, is refused.

## Lambda: what is refused, and why

Each refusal is Lambda's `InvalidParameterValueException` with one plain sentence.

- Permissions for other accounts and services, and resource policies: there is no other account here.
- Event source mappings from streams (Kinesis, DynamoDB) and Kafka or broker sources: no such service is on this machine.
- Event source mappings from Amazon SNS topics: Lambda does not take a topic as a mapping source, and this machine keeps the same rule.
- Destinations and retries on a queue mapping: Lambda gives them only to stream and Kafka sources, and this machine has no such source, so `DestinationConfig`, `MaximumRetryAttempts`, `MaximumRecordAgeInSeconds` and `BisectBatchOnFunctionError` are refused by name.
- The mapping's batch window across several polls: the wait of one poll is capped at 20 seconds, and a longer window is not built.
- Asynchronous settings with retries and destinations: the asynchronous call runs once and keeps no result.
- Provisioned concurrency: a box starts when a call needs it.
- Streamed answers (`RESPONSE_STREAM`) of a function URL, permissions for other accounts on a layer version, code signing, recursion, runtime management, scaling, capacity providers and durable executions.
- Code read from a bucket, VPC settings, dead-letter queues, KMS keys, X-Ray tracing in `Active` mode, and arm64 functions.
- The client context, the log of a call in the answer (`LogType Tail`), and tenants.

A runtime with no base image in the settings is refused: `FUNCTIONS_BASE_IMAGES` maps each runtime to its image.
The default map has `python3.12`, `python3.13`, `nodejs22.x` and `nodejs24.x`.

## Event filters on queue mappings

- A queue mapping keeps up to five filters (`FilterCriteria.Filters`, each with a `Pattern`), and a record goes to the function when one of them matches.
- With no filter every record goes, and `FilterCriteria` set to `{}` removes the filters.
- A record that no filter matches is removed from the queue without a call, as Lambda does for SQS.
- The syntax is the EventBridge rule syntax that Lambda names: exact values, `null`, `""`, lists (any one of them), `$or`, nested objects, `exists`, `prefix`, `suffix`, `equals-ignore-case`, `anything-but` and `numeric` with one or two bounds.
- Strings are compared character by character, and numbers by their text, so `300` and `300.0` are not the same for exact values.
- `numeric` compares numbers, so `100.0` matches `[ { "numeric": [ "=", 100 ] } ]`.
- A body that is JSON is read as JSON, so a rule can look inside it; the other fields of the record are matched as they are.
- Limits: a pattern is at most 4096 characters, nested at most 8 levels, with at most 100 rules.
- A bad pattern is refused with `InvalidParameterValueException` and a sentence that names the rule, and the mapping keeps its old filters.
- Encrypted filter criteria (`KMSKeyArn`) are refused: this machine has no customer keys.
- Not confirmed: whether Lambda reads a JSON body for a rule on `body` itself, and the exact length limit of a pattern; the limits above are this machine's own.

## CodeBuild: what is served

- Projects: create, update, delete, get (batch), list.
- Builds: start, retry, get (batch), list, list for a project, stop, delete (batch).
- The buildspec is JSON, with the phases `install`, `pre_build`, `build` and `post_build`, their commands, and plain variables.
- The commands run one after another with `sh -c` inside the box, so a build's text runs as a script there, with no rights beyond the box.
- A build keeps the settings it started with, and its log is kept in the database, cut to `BUILDS_MAX_LOG_KB`.
- Stopping sets a flag that the runner reads between commands.
- A start with a name already used in `idempotencyToken` gives back the build it made.

## CodeBuild: what is refused, and why

- Sources other than `NO_SOURCE`: only the buildspec in the project gives the files of a build here.
- Artifacts other than `NO_ARTIFACTS`, a cache, reports, report groups, webhooks, source credentials, batch builds, fleets, sandboxes and command executions.
- Amazon's curated images, privileged builds (which could run Docker), the Lambda-backed and larger compute types, and parameter-store or secret variables.
- A YAML buildspec: no YAML reader is a dependency of the app, so the buildspec must be JSON.
- Logs to CloudWatch or S3, VPC settings, build badges, build batches and encryption keys.

## Limits

| Setting | Default | Meaning |
| --- | --- | --- |
| `FUNCTIONS_ENABLED` | `false` | Off until true. |
| `BUILDS_ENABLED` | `false` | Off until true. |
| `FUNCTIONS_ACCOUNT_ID` | `000000000000` | The account number in function ARNs. A fixed fake number. |
| `FUNCTIONS_MAX_MEMORY_MB` | `2048` | Memory of one function (Lambda allows up to 10240). |
| `FUNCTIONS_MAX_TIMEOUT_S` | `300` | Timeout of one function (Lambda allows up to 900). |
| `FUNCTIONS_MAX_CODE_MB` | `50` | Size of the code zip. |
| `FUNCTIONS_MAX_UNZIPPED_MB` | `100` | Size of the unpacked code. |
| `FUNCTIONS_MAX_CONCURRENT` | `4` | Calls running at once on this machine. |
| `FUNCTIONS_IDLE_SECONDS` | `300` | Idle time before a warm box is removed. |
| `FUNCTIONS_INIT_SECONDS` | `20` | Time a new box may take to answer its first call. |
| `FUNCTIONS_PULL_IMAGES` | `false` | Pull the base image when it is missing. Off: pull it by hand first. |
| `FUNCTIONS_BASE_IMAGES` | the default map | Runtime name to base image. |
| `FUNCTIONS_EVENT_SOURCES_ENABLED` | `false` | Start the background poller of the event source mappings. Needs functions on. |
| `FUNCTIONS_EVENT_POLL_SECONDS` | `1.0` | Seconds between two passes over the mappings (0.1 to 60). |
| `BUILDS_MAX_RUNNING` | `2` | Builds running at once. |
| `BUILDS_MAX_PROJECTS` | `50` | Projects on this machine. |
| `BUILDS_MAX_MINUTES` | `120` | Timeout of one build. |
| `BUILDS_SMALL_MB` / `BUILDS_MEDIUM_MB` / `BUILDS_LARGE_MB` | `1024` / `2048` / `4096` | Memory of the three sizes. These are this machine's own sizes. |
| `BUILDS_MAX_LOG_KB` | `256` | Log kept for one build. |
| `BUILDS_PULL_IMAGES` | `false` | Pull a build's image when it is missing. |

The settings are in `api/app/cloud/compute/settings_compute.py`.
The container limits of one box and of all boxes are the container driver's, and a box that is over them is refused there.

## Layers

- A layer version is a zip, at most 50 MB, unpacked into `/opt` of the box, in the order the function names them.
- The function's own files and its layers' files together stay under `FUNCTIONS_MAX_UNZIPPED_MB`.
- A layer file cannot be named `.layers` in the function's zip; that folder is where the layers go while the image is built.
- A removed version is hidden from the lists, but its zip stays for the functions that use it.
- Layers are for zip packages only: an image function with layers is refused, as Lambda refuses it.
- The layer's location is not given: the zip is read through the calls only, as for the function's code.

## Event source mappings

- Only SQS queues of this machine are sources: an ARN of another account or region is refused.
- A mapping checks the function (and qualifier) at create and update, and the queue with the key's queue prefix.
- Each pass takes up to 10 messages per read from each enabled mapping, and calls the function once with the batch.
- The answer with `ReportBatchItemFailures` keeps the messages it names; any other answer deletes the whole batch.
- A call that fails, or an answer that is not the shape Lambda expects, keeps every message, which come back after their visibility.
- The server starts the poller only when `FUNCTIONS_EVENT_SOURCES_ENABLED` is true, and each mapping is read in its own transaction.

## Function URLs

- The address is `http://<host>/lambda-url/<id>/`, on this server's own address, and not Lambda's `<id>.lambda-url.<region>.on.aws`.
- A request becomes a payload format 2.0 event, and the answer is the function's return value, as Lambda gives it.
- An object with a `statusCode` is a proxy answer, with its status, headers and body; anything else is the body, as JSON.
- `AWS_IAM` needs a signed request from a key that may use the function.
- An OPTIONS preflight with `Access-Control-Request-Method` is answered here when the address has CORS rules.
- The address is not served when the functions switch is off.

## Keys

A key has a function prefix and a build prefix, as the queue and secret prefixes do.
An empty prefix means every name; no prefix means none.
A key is made with `add_key(..., function_prefix=..., build_prefix=...)`.
A list shows only what the key may use.

## Answers

- Lambda answers are JSON, with the error code in the `x-amzn-errortype` header and the message in `message`.
- CodeBuild answers are JSON, with the error name in `__type` and in the `x-amzn-errortype` header.
- Invocation payloads are returned as they came from the box.

## Tests

- `api/tests/cloud/test_compute_amazon_functions_units.py` needs no database and no container service: the zip checks, the refusals, the paging, the buildspec and the box runtime, with a fake container service.
- `api/tests/cloud/test_compute_amazon_functions.py` and `test_compute_amazon_builds.py` run the calls over the server, on the test database.
- `api/tests/live/cloud_compute_amazon_functions.py` runs the official client against a server, by hand, once, with the switches on.
- The live script passed on 2027-01-02 with boto3 1.45.11, on the Lambda base image `public.ecr.aws/lambda/python:3.13`.

The goal is 100% of lines, branches and functions.

## Not confirmed

- Lambda's `LastModified` text format and `CodeSha256` as base64 of the digest: the model does not fix either.
- The layer version's `Content` has no `Location`: Lambda gives a download link, and this machine does not.
- Whether Lambda keeps event source mappings when their function is deleted: here they are deleted with it.
- The event source mapping's `LastModified` is sent as epoch seconds, as the model's `Date` type reads in rest-json.
- The body of a function URL's answer when the function returns something that is not an object: here it is sent as it came.
- The 404 body of an unknown function URL: here it is the cloud's error shape with a plain message.
- The `X-Amz-Function-Error` values, and how the runtime interface reports a function error: the code treats a status of 400 or more as `Unhandled`.
- The timeout text of a call, which is this machine's own wording.
- The base image names and tags of the default map: they are the cloud's public runtime images, and their tags are not checked here.
- The `sleep` command and `sh` in a build's image: a build's box runs `sleep 86400`, and the commands need `sh`.
- The order of `post_build` after a failed build: here it does not run after a failure.
- The `BuildNotDeleted.statusCode` values (`BUILD_IN_PROGRESS`, `BUILD_NOT_FOUND`): the model gives a string with no list.
- The HTTP status of CodeBuild's errors: the model does not give them, so 400 is used.
- Whether a box can reach the internet: the container driver does not block outgoing traffic.
- How a function's files and a build's files behave when the image base does not run as the number 65532: the box is started as that user.
- Lambda's response of `DeleteFunction` as 204: the model marks the status as 200 with a status field.

## Sources

- Lambda: `https://raw.githubusercontent.com/boto/botocore/develop/botocore/data/lambda/2015-03-31/service-2.json`
- CodeBuild: `https://raw.githubusercontent.com/boto/botocore/develop/botocore/data/codebuild/2016-10-06/service-2.json`
- Protocol choice: `botocore/utils.py` lists `json` first in `PRIORITY_ORDERED_SUPPORTED_PROTOCOLS`, so boto3 sends CodeBuild in JSON 1.1, not CBOR.
- Error reading: `botocore/parsers.py` reads `x-amzn-errortype`, and `message` or `Message`.


## Other behaviour

- An event source mapping holds no database lock while its function runs: the batch is read, the function is called, then the result is saved in a second step.
- One mapping per queue, function and qualifier: a second create of the same one is refused, and the table keeps it unique.
- A function URL answers a failed function with a plain 502 and no error text, so no stack trace reaches a caller.
- A function URL answer that says it is base64 but is not is answered with a 502.
- A zip whose header declares fewer bytes than its file holds is refused.
- Not built yet: filter patterns on a mapping, and its destinations and retries.
