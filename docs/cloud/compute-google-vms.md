# Compute Engine virtual machines

This is our own Compute Engine v1 (REST) for instances, zones, machine types and zone operations.
A machine is one container with the CPU and memory of its machine type.
It is less separate than a real virtual machine: it shares the host kernel and has no network card of its own.
The calls are tested with a fake, not live.
The live script `tests/live/cloud_compute_google_vms.py` passed on 2027-01-02 with google-cloud-compute 1.59.0 (e2-micro, insert, get, list, stop, start, delete).

## Switches

- `GOOGLE_VMS_ENABLED` (off): every call is refused until it is true.
- `CLOUD_RUN_CONTAINERS` (off): the container driver's switch. Starting a machine needs it.
- `GOOGLE_VMS_ZONES` (`us-central1-a`): the zones this machine answers for.
- `GOOGLE_VMS_IMAGES` (empty): a JSON object from a boot image name, or `family/<name>`, to a local Docker image.
  An image not listed is refused.
- `GOOGLE_VMS_MAX` (8), `GOOGLE_VMS_DISK_MB` (2048), `GOOGLE_VMS_GRACE_S` (30).

## Built

- Instances: insert (starts the machine), get, list, aggregated list, update (labels, metadata, tags,
  deletion protection, machine type when stopped), delete.
- Power: start, stop, reset. Stop and reset wait the grace time, then kill the box.
- Changes: setMetadata, setLabels, setTags, setMachineType (stopped only), setDeletionProtection.
- Serial port: the box's output, read from the start position.
- Zones: list and get. Machine types: list, get and aggregated list, from the table in the code.
- Operations: get, list, wait and delete. Every change returns an operation that is already DONE.
- Keys: the instance name must start with the key's `vm_prefix`.

## Refused by name

- `suspend` and `resume`: a box cannot keep its memory.
- External IP addresses, access configs, extra network interfaces: this machine has no addresses.
- Attach and detach of a disk, disks with an image or a disk type, and an extra disk that is kept after its instance is deleted;
  service accounts, scheduling, shielded VM, GPUs, IAM policies,
  resource policies, maintenance, screenshots, guest attributes and firewalls.
- Renaming an instance, and a change of its disks or network.

## Extra disks

- Up to four extra disks, sent in `disks` after the boot disk, each with `boot` false and `initializeParams` with `diskSizeGb` of 1 to 1024.
- Each extra disk is one volume of the container driver, named after the box with `-d1` to `-d4`, mounted at `/mnt/disks/dN`.
- An extra disk is deleted with its instance, and the instance lists it with `deviceName` `NAME-dN`.
- A `suspend`, `resume`, `attachDisk` or `detachDisk` call is refused with status 501 and `UNIMPLEMENTED`.

## Limits

- The CPU of a machine is the CPU of its machine type; a shared-core type is a fraction of a CPU.
- The memory is the machine type's memory, in MB.
- The boot disk size is capped at `GOOGLE_VMS_DISK_MB`.
- A start of an instance whose box is gone makes the box again from the stored body.
- A change of machine type on a stopped instance removes its box, because a stopped box keeps the limits it was made with;
  the next start makes a new box with the new type's CPU and memory.
  A box's writable data is lost with it, the same as after a delete.
- `deletionProtection` must be true or false as a JSON boolean; text such as `"false"` is refused, since it would read as true.
- A box made again from a stored body takes the same disk size that its first box took, including the configured default.

## Not confirmed

- The machine types and their CPU and memory: taken from Google's machine family pages, not from the live list.
- The error codes and the status of a call on a machine in the wrong state (for example a stop of a stopped machine).
  They are Google's general shape; the exact reason strings are not confirmed.
- The `wait` call, and the empty reply of an operation delete (204), are not confirmed.
- The names of the refusals for a quota (`RESOURCE_EXHAUSTED`) and for a deletion-protected instance are not confirmed.
- The machine list and the instance JSON are the fields the official client shows; fields not listed here are not sent.
