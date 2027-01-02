# Oracle Cloud: functions (compute group)

This part makes our own server answer the OCI Functions calls, so the official Python SDK works against it by changing only the address and the keys.
It is tested with a fake, and live: on 2027-01-02 `cloud_compute_oracle_functions.py` passed with oci 2.195.1 and a small image that answers on port 8080.
OCI DevOps is in [compute-oracle-devops.md](compute-oracle-devops.md).

## What it answers

- Path prefix `/20260325/`, the base path of the SDK version read (oci 2.195.1).
- Applications: create, get, list (by compartment), update, change compartment, delete.
- Functions: create, get, list (by application), update, delete.
- Invoke: `POST /functions/{id}/actions/invoke`, sync only.
- Work requests: get, list, errors, logs (empty), cancel (refused, since each one has already finished).
- Runtime and pre-built lists answer empty; a single item of them answers 404.

## What is refused, and why

Each refusal has a plain sentence and the cloud's own status code.

- The whole service: 503 until `ORACLE_FUNCTIONS_ENABLED=true`.
- A function of any source but a container image: 501. Pre-built functions need the cloud's catalogue, and archives need a build this server does not run.
- A function create or a new image while `CLOUD_RUN_CONTAINERS` is false: 501, because a function that cannot run should not be accepted.
- Subnets, network security groups, syslog, log shipping, tracing, security attributes, image signing policies: 501 when set.
- ARM shapes: 501.
- Provisioned concurrency, detached mode, and success or failure destinations other than NONE: 501.
- Detached invocation: 501.
- A name outside the key's prefix: 403 on create, and 404 (missing) on every other call.
- Cancel of a work request: 409.

## How invoke works

- The function's image starts through the shared container driver, with the function's config as variables.
- The container is bound to 127.0.0.1 on a random port in the container port range.
- The call waits until the port accepts a connection, then sends the input as an HTTP POST to `/`, with `fn-intent` and `fn-invoke-type: sync` as headers.
- The image's answer (status, body, content type) is the call's answer.
- The container is stopped and removed after the call, whatever the outcome.
- Limits: 6 MB of input, the function's timeout, one CPU, 128 processes, 1 GB of disk, and the container limits of the driver.
- The call holds its database transaction while the function runs, so keep invoke off unless it is needed.
- A dry run (`is-dry-run: true`) answers 200 and starts nothing.

## Settings

All off or safe by default, and read from `.env` or the environment.

```
ORACLE_FUNCTIONS_ENABLED=false
ORACLE_FUNCTIONS_MAX_APPS=20
ORACLE_FUNCTIONS_MAX_PER_APP=50
ORACLE_FUNCTIONS_PORT=8080
ORACLE_FUNCTIONS_START_WAIT_S=20
```

The container switch and limits are the driver's: see docs/cloud/containers.md, `CLOUD_RUN_CONTAINERS` and the `CONTAINER_*` limits.

## Keys

- A key has an optional `function_prefix`, set with `--functions PREFIX` when the key is made.
- An empty prefix means every name, and no prefix means no name.
- Lists show only what the key may use.

## Not confirmed

These are not in the SDK, so each one is our choice or a guess, and the live script is where they would show.

- The port and HTTP form a function image uses (we assume port 8080, a POST to `/`, and a plain answer). The SDK does not say.
- The memory range (we use 128 to 4096 MB) and the timeout range (1 to 300 s). The docs give ranges; the SDK does not.
- The default page size (we use 20, with a limit of 50 from the SDK docstring).
- The status code of create, update and compartment change (we answer 200; delete answers 202). The SDK does not check it.
- Whether deleting an application with functions in it is refused, or deletes them too (we refuse with 409).
- The header that names a work request on create, update and delete (we send `opc-work-request-id`; the SDK shows no such header).
- The OCID forms of applications, functions and work requests (we use `ocid1.fnapp.oc1..`, `ocid1.fnfunc.oc1..` and `ocid1.fnworkrequest.oc1..`).
- An image built with the Fn project's own kits listens on a Unix socket, not on a port, so it does not run here yet.

## Files

- `api/app/cloud/compute/oracle_functions.py`: the entry point, the routes, the error bodies.
- `api/app/cloud/compute/oracle_functions_apps.py`, `oracle_functions_fns.py`, `oracle_functions_work.py`: the operations.
- `api/app/cloud/compute/oracle_functions_invoke.py`: the run of a container function.
- `api/app/cloud/compute/oracle_functions_shape.py`: the checks and the JSON of each object.
- `api/app/cloud/compute/oracle_functions_rows.py`: the rows, replies and page tokens.
- `api/app/cloud/compute/tables_oracle_functions.py`, `settings_oracle_functions.py`: tables and settings.
- Tests: `api/tests/cloud/test_compute_oracle_functions_shape.py` and `test_compute_oracle_functions_api.py`.
- Live script: `api/tests/live/cloud_compute_oracle_functions.py`, run by hand with the official SDK.
