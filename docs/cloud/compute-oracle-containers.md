# Oracle Cloud Container Instances on this machine

This page says what our own copy of Oracle's container instances does, what it refuses, and what is not yet confirmed.
The code is in `api/app/cloud/compute/oracle_containers*.py`.
A container here is one Docker container on this machine, run through the shared container driver (`docs/cloud/containers.md`).
It shares this machine's kernel, so it is less separate than a real virtual machine or an Oracle box.

## Switches

Nothing starts until both switches are on.

- `ORACLE_CONTAINERS_ENABLED`: off by default. When it is off, every call of the service is refused with one sentence.
- `CLOUD_RUN_CONTAINERS`: the driver's switch, off by default. It is needed for the calls that start, stop or remove a box.

Other settings, all in `api/app/cloud/compute/settings_oracle_containers.py`:

- `ORACLE_CONTAINERS_MAX_INSTANCES` (default 8): instances kept at once, deleted ones not counted.
- `ORACLE_CONTAINERS_VOLUME_MB` (default 512): size of each empty folder volume.
- `ORACLE_CONTAINERS_DISK_MB` (default 2048): disk of the one container.
- `ORACLE_CONTAINERS_GRACE_S` (default 30): the stop wait when the instance gives none.

The driver's own limits (memory, CPUs, processes, totals) are in `docs/cloud/containers.md`, and a box is refused if it passes them.

## Addresses and keys

- The service answers under `/20210415/`, as Oracle's API does.
- Every call is signed, and the key is checked with the same sign-in as the other Oracle services.
- A key works with names only through its prefix, given with `--containers PREFIX` (the join adds this option).
- A key with no prefix may use no instance.
- A key sees only the instances and work requests whose display names start with its prefix.

## Calls that work

| Call | Path | Notes |
| --- | --- | --- |
| Create an instance | `POST /containerInstances` | Answers 202 with the work request id. The box is made and started inside the call. |
| Get an instance | `GET /containerInstances/{id}` | |
| List instances | `GET /containerInstances` | Needs `compartmentId`. Pages with `limit` and `page`. |
| Update an instance | `PUT /containerInstances/{id}` | Display name and tags only. |
| Move an instance | `POST /containerInstances/{id}/actions/changeCompartment` | |
| Delete an instance | `DELETE /containerInstances/{id}` | The box and its volumes are removed. The row stays as `DELETED`. |
| Start, stop, restart | `POST .../actions/start`, `stop`, `restart` | Start needs `INACTIVE`; stop needs `ACTIVE`; restart needs `ACTIVE`. |
| List shapes | `GET /containerInstanceShapes` | One shape, `CI.Standard.Local.Flex`. It is a local name, not one of Oracle's. |
| Get, list, update a container | `GET /containers/{id}`, `GET /containers`, `PUT /containers/{id}` | The container is the one box of an instance. |
| Read logs | `POST /containers/{id}/actions/retrieveLogs` | The last 1000 lines as plain text. |
| Work requests | `GET /workRequests`, `.../{id}`, `.../{id}/logs`, `.../{id}/errors` | |

## What is refused, and why

Each refusal is Oracle's error shape (`code` and `message`) with one plain sentence, and nothing is accepted and left out.

- A virtual network card, a DNS setting, a pull log-in to a registry, a fault domain: this machine has no network of the cloud's kind.
- More than one container in an instance: each container is its own box here.
- Volumes other than empty folders: config files and Oracle file systems are not built.
- Arguments, a working directory, health checks, a read-only root, capabilities, a file group.
- A restart policy other than `NEVER`: the driver does not restart a box.
- A read-only mount, or a sub path or partition of a volume.
- A call with `if-match`: the etag is not kept, so such a call is refused rather than ignored (412).
- Logs of an earlier run: they are not kept.
- Sorting on a list: not built.
- A create past `ORACLE_CONTAINERS_MAX_INSTANCES`: refused with `LimitExceeded`.

## Lifecycle

- An instance has one container, and the states are `CREATING`, `UPDATING`, `ACTIVE`, `INACTIVE`, `DELETING`, `DELETED` and `FAILED`.
- A create makes the volumes and then the box, and ends `ACTIVE`, or `FAILED` with the driver's sentence.
- If a create is refused by a limit, nothing is kept: the volumes made are removed and the call answers 400.
- A start, stop or restart that the driver fails ends `FAILED`, with the sentence in the instance and in its work request.
- A delete that the driver fails ends `FAILED`, so the delete can be tried again.
- The box's docker id is kept on the row, so a stop or a delete finds the box it made.

## Retry token

- A create with `opc-retry-token` is kept for a day.
- A replay of the same token within that day answers the same instance and the same work request, and makes nothing new.

## Work requests

- Each change leaves one work request, already finished when the call answers, so its id can be read back.
- Its status is `SUCCEEDED` or `FAILED`, and a failure has one error with the cloud's code `InternalServerError` and the driver's sentence.
- A key reads only the work requests whose instance it may use.

## Names on the box

- The driver's name of a box is `ci-` and a slice of the instance's id, so no text from the client reaches Docker.
- The volumes are named by their place in the instance, and the mount uses the client's volume name only inside the row.

## Tests and the live check

- `api/tests/cloud/test_compute_oracle_containers_units.py` checks the parsing, the refusals, the driver steps with a fake driver, and the JSON. It needs no database and no Docker.
- `api/tests/cloud/test_compute_oracle_containers_routes.py` checks the calls over the signed HTTP surface, with the fake driver. It needs the database.
- `api/tests/live/cloud_compute_oracle_containers.py` runs Oracle's official Python SDK (`oci`) against a running server with both switches on, and deletes what it made.
- The live check is run by hand at the end of a change, and it starts a box on this machine.
- The live script passed on 2027-01-02 with oci 2.195.1; it asks for 0.5 GB, since this machine caps a container at 512 MB.

## Not confirmed

These points are not in the SDK files read, and are marked so they can be checked against Oracle's documents.

- Whether create and the actions answer 202 or 200.
- The names of the refusals `IncorrectState` and `LimitExceeded`.
- The real shape names and their limits.
- The entity type values in a work request's resources (`containerInstance` and `container` are used here).
- Whether `vnics` is required at create (it is accepted when empty, and refused when it names a network).
- Whether a `DELETED` instance stays visible to a get, and for how long (it is visible here).
- The largest `limit` a list accepts (the page cap of this machine is 1000).
