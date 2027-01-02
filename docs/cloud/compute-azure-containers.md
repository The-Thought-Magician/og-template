# Azure Container Apps and Container Instances on this machine

This part answers the Azure calls for container apps and container groups, so that the official Azure clients work against this machine.
It runs each container with the shared container driver (see `containers.md`), on this machine only.
Nothing here talks to Azure.

## What is built

- Managed environments: create, read, list, change tags, delete (an environment with apps is refused).
- Container Apps: create or replace (PUT), read, list, change tags (PATCH), delete, list secrets, start, stop.
- Container Instances (container groups): create or replace (PUT), read, list, change tags (PATCH), delete, start, stop, restart, read logs.

Each app or group is one container.
Its CPU and memory are its limits, and its writable disk has the size in `CLOUD_AZURE_CONTAINERS_DISK_MB`.
Each empty volume (`EmptyDir`) is a named Docker volume of that size.

## What is refused, and why

Each refusal has the cloud's own error code and one plain sentence.

- Several containers in one app or group: they would share one network in Azure, and the driver gives each container its own network.
- Several replicas, and scaling rules: one replica runs here.
- Scaling to zero, with `minReplicas` 0: it is accepted, and the app is stopped until it is started.
- Public ingress (`external: true`) and public addresses (`type: Public`): ports are on 127.0.0.1 only.
- Restarting by policy (`restartPolicy` Always or OnFailure, or no restart policy): a container runs once until it is stopped.
- Identities, registries with credentials, Dapr, probes, security contexts, init containers, extensions, Azure File shares, secret volumes, revisions that run side by side, custom domains, workload profiles other than Consumption.
- Exec, attach, outbound dependency lists, container group profiles, ngroups, cached images, capabilities and usage: these are refused with `NotSupported`.
- Log shipping other than `destination: none` for environments.

## Switches and limits

- `CLOUD_AZURE_CONTAINERS=false` by default: every call of this part is refused with a plain sentence, and nothing is written.
- `CLOUD_RUN_CONTAINERS=false` by default: the driver is off, so any call that runs a container is refused.
- Limits per kind: `CLOUD_AZURE_CONTAINERS_MAX_ENVIRONMENTS` (10), `CLOUD_AZURE_CONTAINERS_MAX_APPS` (50), `CLOUD_AZURE_CONTAINERS_MAX_GROUPS` (50), `CLOUD_AZURE_CONTAINERS_MAX_SECRETS` (50 per app or group).
- Processes in a container: `CLOUD_AZURE_CONTAINERS_PIDS` (256).
- Writable disk and empty volumes: `CLOUD_AZURE_CONTAINERS_DISK_MB` (1024).
- The driver's own limits (memory, CPU, disk, total) still apply, as in `containers.md`.
  A spec above them is refused with the driver's sentence.

## Secrets and ports

- Secret values of an app (`configuration.secrets`) and secure variables of a group (`secureValue`) are stored encrypted with `CLOUD_SECRET`.
  They are never returned, except by the app's `listSecrets` call, which returns the values.
- A group or app with ingress or an exposed port gets a host port from `CONTAINER_PORT_MIN` to `CONTAINER_PORT_MAX`, on 127.0.0.1.
  The lowest free port is taken.
  The answer shows it as `hostPorts` (group) or `hostPort` (app).
  These two fields are additions of this machine, not Azure's.

## Where the state lives

- The table rows hold the wanted state (`desired`), the body as sent (without secret values), and the host ports.
- The live state (Running, Stopped, Absent) is read from the driver on each read, and it is not stored.
  With containers off the state is shown as `Unknown`.
- A PUT checks the whole body before anything is removed, so a refused body leaves a running container alone.
- A PUT that replaces a running container removes it first.
  If the new one then cannot start, the old container stays removed, and the refusal says so.
  Start the app or group again after the owner fixes the cause.
- The database rows and the containers are not one transaction.
  If the commit fails after a container was started, that container is left running; the driver's labels still show it as ours, so the owner can remove it.

## Calls in the official clients

- The official clients (`azure-mgmt-appcontainers` 5.1.0 and `azure-mgmt-containerinstance`) send `api-version` 2026-07-01 for apps and environments, and 2026-07-01 for groups (2025-09-01 from older ones).
- Any other `api-version` is refused with `InvalidApiVersionParameter`.
- Lists return every item in one page, with no `nextLink`.
- A request with no bearer token, or a token for another audience, is refused with `AuthenticationFailed`.
- The token is one of our own, for the management audience, as in the functions part.

## Keys

- A key that has `--containers PREFIX` can use the apps, environments and groups whose lower-case name starts with that prefix.
- A key with no prefix can use none of them.
- Lists show only what the key may use; a name the key may not use is reported as not found.

## Not confirmed

- The error code strings (`ResourceNotFound`, `AuthorizationFailed`, `NotSupported`, `InvalidResourceType`, `InvalidApiVersionParameter`, `OperationNotAllowed`, `QuotaExceeded`, `EnvironmentInUse`, `InvalidResourceName`, `AuthenticationFailed`) are this server's names, chosen to match Azure's style.
  They are not copied from Azure's list of codes, and the official clients read the code and the message, not the status alone.
- The revision name of an app is `<app>--<revisionSuffix>`, or `<app>--<number>` when no suffix is sent.
  The number counts the PUTs that changed the template.
  This follows Azure's usual naming, but it is not checked against a live Azure.
- The `fqdn` of an app is `127.0.0.1`, and `latestRevisionFqdn` is `127.0.0.1` when the app has ingress.
  Azure gives a host name there; no host name exists on this machine.
- Restart of a group removes its container and runs it again, so its writable layer is new.
  Azure's behaviour for the writable layer is not confirmed.
- A missing scale section means one replica. Azure's default is to scale to zero and to ten replicas; this machine does not do that.
- Whether the official clients accept every field of a group as shown here, and whether they read the two additions, is checked only by the live script.
- The live script (`tests/live/cloud_compute_azure_containers.py`) passed on 2027-01-02 with azure-mgmt-appcontainers 5.1.0, azure-mgmt-compute 39.1.0 and azure-mgmt-containerinstance 12.0.0, for the container, Container Apps and machine steps.
