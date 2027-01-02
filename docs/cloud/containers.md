# Containers on this machine

The shared container driver runs containers, volumes and images on this machine through the Docker socket.
The cloud services that need containers use it: functions, container services, image registries, build pipelines and virtual machines.
Its code is in `api/app/cloud/containers/`.
Nothing runs until a part asks for it.
The server makes one driver when it starts, and the driver touches no socket until a call needs one.

## Off by default

Containers are off until `CLOUD_RUN_CONTAINERS=true` is set.
While they are off, every call that needs a container is refused with "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."
The Docker socket is not touched at all.

## Settings

Each value is set in the environment, in upper case, and each is off or safe by default.

- `CLOUD_RUN_CONTAINERS` (false): the switch for every container.
- `CONTAINER_SOCKET` (`/var/run/docker.sock`): the only socket that is spoken to.
- `CONTAINER_NAME_PREFIX` (`ourcloud-`): every name we make starts with it.
- `CONTAINER_PORT_MIN` and `CONTAINER_PORT_MAX` (20000 and 29999): host ports on 127.0.0.1 come from this range.
- `CONTAINER_MAX_MEMORY_MB`, `CONTAINER_MAX_CPUS`, `CONTAINER_MAX_PIDS`, `CONTAINER_MAX_DISK_MB`: the limits of one container.
- `CONTAINER_TOTAL_MEMORY_MB`, `CONTAINER_TOTAL_CPUS`, `CONTAINER_TOTAL_DISK_MB`, `CONTAINER_TOTAL_CONTAINERS`: the limits of all of ours.
- `CONTAINER_FILES_DIR` (empty, off): the only folder that build folders and image archives are read from.
- `CONTAINER_HELPER_IMAGE` (empty, off): the image that writes a file into a volume.
- `CONTAINER_MAX_UPLOAD_MB`, `CONTAINER_MAX_BUILD_MB`, `CONTAINER_BUILD_MEMORY_MB`, `CONTAINER_MAX_COPY_MB`: sizes of uploads, build contexts and copies.

The switch and the three paths are in `api/.env.example`, all off.

## What each container gets

- A memory, CPU, process and disk limit, set in the spec and checked against the settings before anything is sent.
- No extra rights: all Linux capabilities are dropped, `no-new-privileges` is set, and the container is not privileged.
- Never root: a user is needed, and `0` or `root` is refused.
- No host folder and no Docker socket: only named volumes made by this driver can be mounted.
- Its own network, so it does not share the host's network namespace.
- Ports only on `127.0.0.1`, taken from a range set in the settings.
- A scratch folder at `/tmp` in memory, capped at 64 MB.
- Log files kept to two files of 10 MB each.
- The label `app.ourcloud.managed=1`; the driver never touches a container, network or volume without it.

## Less separate than a virtual machine

A container shares the kernel of this machine.
A kernel bug can reach other containers and the host, while a real virtual machine has its own kernel.
So a "virtual machine" from the compute group is a container with the limits of its size, and the docs of that group say so too.

## Limits

Each container is checked against its own limits, and all our containers and volumes are checked against the totals.

| Setting | Default | Meaning |
| --- | --- | --- |
| `CLOUD_RUN_CONTAINERS` | `false` | Off until true. |
| `CONTAINER_SOCKET` | `/var/run/docker.sock` | The Docker socket. Must be an absolute path. |
| `CONTAINER_NAME_PREFIX` | `ourcloud-` | Put in front of every name we make. |
| `CONTAINER_PORT_MIN` / `CONTAINER_PORT_MAX` | `20000` / `29999` | Host ports on 127.0.0.1 are taken from this range. |
| `CONTAINER_MAX_MEMORY_MB` | `2048` | Memory of one container. |
| `CONTAINER_MAX_CPUS` | `2.0` | CPUs of one container. |
| `CONTAINER_MAX_PIDS` | `512` | Processes of one container. |
| `CONTAINER_MAX_DISK_MB` | `10240` | Disk of one container. |
| `CONTAINER_TOTAL_MEMORY_MB` | `4096` | Memory of all running containers. |
| `CONTAINER_TOTAL_CPUS` | `4.0` | CPUs of all running containers. |
| `CONTAINER_TOTAL_DISK_MB` | `20480` | Disk of all containers and volumes. |
| `CONTAINER_TOTAL_CONTAINERS` | `16` | Number of containers. |
| `CONTAINER_FILES_DIR` | empty (off) | The only folder that build folders and image archives are read from. |
| `CONTAINER_MAX_UPLOAD_MB` | `1024` | Size of one image archive. |
| `CONTAINER_MAX_BUILD_MB` | `64` | Size of one build folder, kept in memory while it is sent. |
| `CONTAINER_BUILD_MEMORY_MB` | `1024` | Memory of one build. |
| `CONTAINER_MAX_COPY_MB` | `64` | Size of one copy into or out of a container or volume. |

The settings are in `api/app/cloud/containers/settings_containers.py`.
Setting a per-container limit above its total is refused when the settings load.

## How the totals count

Running containers count for memory and CPU.
All containers, stopped ones included, count for disk, together with all volumes.
The totals are checked and used under one lock in one process.
Two server processes would not share that lock, so run one.

## Disk limit needs xfs

The disk limit is Docker's storage option `size` on the writable layer.
Docker takes that option only on xfs with project quotas.
On any other disk, a run is refused with "The disk limit needs an xfs disk with project quotas, which this machine does not have."
The root filesystem is writable, so the limit applies to the files a container writes.

## Volumes

A volume's size is counted in the disk total.
Docker's local volumes do not enforce a size, so the driver counts the declared size and does not enforce it.

## The scratch folder uses memory

The `/tmp` scratch is in memory, so what is written there also uses the memory limit.

## Network

Each container gets its own bridge network, unless it names a shared network (see below), and the network is removed with the container.
The driver does not block outgoing traffic.

## Shared networks

`network_create(name)` makes one bridge network of ours, named with the prefix, and does nothing when it is already there.
A container whose spec names it with `network=name` joins that network, and its containers reach each other by container name.
Such a container makes no network of its own, and removing it leaves the shared network alone.
A run on a network that is not made yet is refused, and nothing is made.
`network_remove(name)` removes the network, does nothing when it is not there, and Docker refuses while a container is still on it.
A network that is not labelled as ours is never removed.

## Health checks and start order

`health=HealthCheck(command, interval_s=30, timeout_s=5, retries=3)` gives the container Docker's health check.
The command is a list of words, run inside the container; the interval is 1 to 300 seconds, the time limit 1 to 60 seconds and shorter than the interval, and the retries 1 to 10.
`inspect(ref)` returns `health` as `starting`, `healthy`, `unhealthy`, or `none` when the container has no check.

`after=(short names...)` lists containers that must already be running before this one starts, at most 8.
A container in that list that has a check must be `healthy`; `starting` or `unhealthy` is refused.
A name that is missing, not running or not ours is refused, and nothing is made.
The driver checks this order; the caller still starts the containers one after another.

## Writing a file into a volume

`write_file(volume, path, content)` writes text to a relative path inside our volume, making its folders, with mode 0600.
The path has no leading slash and no `..` or `.` part, and the text is UTF-8.
The text is at most `CONTAINER_MAX_COPY_MB`, and it must fit the volume's declared size.
It is written through a stopped helper container that mounts the volume, and the helper is removed after.
The helper image is set by `CONTAINER_HELPER_IMAGE`, which is empty, so writing is refused, until the owner sets an image already on this machine.

## Build folders

A build folder must be inside `CONTAINER_FILES_DIR`, and the Dockerfile must be inside the folder.
Links in the folder are refused, and so are special files such as pipes.
A folder over the build cap is refused before anything is sent.
The archive is made with owner, group and time fixed, so the same folder gives the same archive.

## One-off jobs

`run_job(spec, timeout_s=300)` starts a container, waits for it to end, keeps its last 200 log lines and removes it with its network.
The time limit is from 1 to 3600 seconds.
A job that runs past its limit is stopped, and its result has no exit code and says `timed_out`.
Removal runs even when reading the logs fails.

`wait(ref, timeout_s=60)` returns the exit code once the container has stopped.
Past the limit it raises a timeout that says the container is still running; it does not stop it.

## Copying files

A copy moves one file or one folder with its folders, and never a link or a device.
- `copy_in(ref, source, dest)`: `source` is a path inside `CONTAINER_FILES_DIR`, and `dest` is the full new path in the container.
- `copy_out(ref, source, dest)`: `source` is a path in the container, and `dest` is a new name inside `CONTAINER_FILES_DIR`.
- `volume_copy_in(volume, source, dest, image)` and `volume_copy_out(volume, source, dest, image)`: the same for a volume, with paths inside it such as `reports/2027.csv`.

The rules:
- Paths in the files folder are relative, with no `..`, and any link on the way is refused.
- A copy out never writes over a name that exists, and a copy that fails leaves nothing behind.
- A link, a hard link or a special file in a copied folder refuses the whole copy, and none of it is written.
- Each copy is at most `CONTAINER_MAX_COPY_MB`, counted while it is read and before anything is sent.
- Paths in a container are absolute; `/proc`, `/sys`, `/dev`, `/run` and `/var/run` are refused.
- A copy into a container is owned by the container's user when that user is a number; a user by name gets root ownership.
- Docker has no archive call for a volume, so a stopped helper container of ours mounts it and is removed after the copy.
- The `image` for a volume copy must already be on this machine.
- A copy into a volume is refused when the copy alone is larger than the volume's declared size.
Docker does not enforce a volume's size, and what is already in the volume is not measured.
A copy is kept in memory, so the cap keeps the memory of one copy small.

## Interface

`ContainerDriver(settings, client=None)` has these calls.

- `run(spec)` returns `Started(id, name, network, ports)`.
- `start(ref)`, `stop(ref, grace_s=10)` and `remove(ref)`.
- `logs(ref, tail=200)` returns text, with at most 256 KB and 1000 lines.
- `execute(ref, command, timeout_s=60)` returns `ExecResult(exit_code, output)`, with the command as a list of words and output capped at 64 KB.
- `inspect(ref)` returns the ID, name, status, running flag, health, image and labels.
- `list_ours()` lists only our containers.
- `volume_create(name, size_mb)` and `volume_remove(name)`.
- `network_create(name)` and `network_remove(name)` for a shared network.
- `write_file(volume, path, content)` writes a text file into a volume.
- `image_pull(ref)`, `image_load(path)` and `image_build(context, tag, dockerfile="Dockerfile")`.
- `wait(ref, timeout_s=60)` returns the exit code, and raises `ContainerTimeout` past the limit.
- `run_job(spec, timeout_s=300)` returns `JobResult(exit_code, output, timed_out)`, with `exit_code` None when it was stopped.
- `copy_in(ref, source, dest)` and `copy_out(ref, source, dest)` copy a file or folder into or out of a container.
- `volume_copy_in(volume, source, dest, image)` and `volume_copy_out(volume, source, dest, image)` do the same for a volume.
- `aclose()` closes the socket client.

A `ref` is a container's ID or its full name, which is the prefix and the short name together.
A short name is 1 to 40 lower-case letters, digits or dashes.
Every input is checked before it goes into a URL, and nothing from a client goes into a shell line or a file path.

## Refusals

A refusal is a plain sentence, and the cloud layer shows it as its own error.
These are the ones the owner may see: containers are off; a container is not ours; the totals would be passed; the image is not on this machine yet; the port is in use; the volume is missing or not ours; the disk limit needs xfs.
For networks and start order, the owner may also see: the shared network is not made yet; a container this one waits for is not running, is not healthy yet, or is not ours.
For files, the owner may also see: the helper image is not set; the text is over the cap or larger than the volume's size.
For copies, the owner may also see: the files folder is not set; a path is outside it or has a link on the way; a link or special file is in a copied folder; a copy is over the cap; a copy is larger than the volume's declared size; the container's folder is not there.

## Tests

The tests in `api/tests/cloud/test_containers_*.py` use a fake Docker socket, an httpx mock transport that keeps containers, networks, volumes and images in memory.
They need no Docker, no network and no clock.
`api/tests/cloud/test_containers_network_files.py` covers the shared networks, health checks, commands, start order and file writes.
`api/tests/live/cloud_containers.py` runs on a real socket, by hand, once, with `CLOUD_RUN_CONTAINERS=true`.

Status: tested with a fake, not live.

## Not confirmed

- Every call has been written against Docker's API from memory of its documented shape, and has not been checked against a real daemon.
- Pulls by digest through `fromImage` are not confirmed; Docker's documentation says it takes a name with a tag or digest.
- The response of `/images/load` with `quiet=1` is not confirmed.
- The build parameters `memory`, `memswap`, `rm` and `forcerm` are not confirmed on the daemon version used here.
- Whether this machine's Docker disk is xfs with project quotas is not confirmed, so the disk limit may refuse every run here.
- Whether containers can reach the internet is not confirmed; the driver does not block it.
- The per-container and total limits under real load are not confirmed.
- Docker's archive calls on a created but stopped container (the volume helper) are not confirmed on the daemon version used here.
- Whether Docker keeps the owner and group written in a tar sent to `/archive` is not confirmed.
- A numeric user given without a group is owned by group 0 here; Docker's own rule is not confirmed.
- The wait call's time limit is the client's read timeout, not a Docker setting, and the wait answer's shape is not confirmed.
- Whether `remove` always deletes a container that was stopped after its time limit is not confirmed.
- The health check's times in nanoseconds, and the `Health` status words in the inspect answer, are not confirmed on the daemon version used here.
- Whether containers on a shared network reach each other by container name on this daemon is not confirmed.
- The answer Docker gives when a network still has containers on it (403, with "active endpoints") is not confirmed; the driver shows Docker's own words.
- Whether a file written through the helper keeps mode 0600 on the volume is not confirmed.
