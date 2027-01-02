# Azure virtual machines on this machine

This part answers the Azure calls for virtual machines, so that the official Azure compute client works against this machine.
A machine here is a container with the CPU and memory of its VM size.
It is less separate than a real virtual machine: it shares this machine's kernel, has no network card, no login and no boot of its own.
Nothing here talks to Azure.

## What is built

- Create (PUT, which also starts the machine, as Azure does), replace, read, list (by resource group, by subscription, or by location), change tags (PATCH).
- Start, power off, deallocate, restart, delete.
- The instance view (power state and the provisioning state), and the list of sizes.

## Sizes

The sizes are in `api/app/cloud/compute/azure_vms_spec.py`, as a table of vCPUs and memory.
The sizes are `Standard_B1s`, `Standard_B1ms`, `Standard_B2s`, `Standard_B2ms`, `Standard_F2s_v2`, `Standard_F4s_v2`, `Standard_D2s_v3`, `Standard_D4s_v3`, `Standard_D2s_v5` and `Standard_D4s_v5`.
Any other size is refused with `InvalidParameter`.
A size above the driver's limits (`CONTAINER_MAX_MEMORY_MB`, `CONTAINER_MAX_CPUS`) is refused with the driver's sentence.

## Images

- A marketplace image (publisher, offer, sku) runs only when `CLOUD_AZURE_VMS_IMAGES` maps it to a local image.
  The setting is a JSON object, for example `{"canonical/ubuntu/24_04": "ubuntu:24.04"}`.
- The local image must already be on this machine, pulled by the owner.
- With no mapping, every create is refused with `InvalidParameter` and a sentence that names the setting.
- The image's own start command runs; no command is sent.

## What is refused

- Passwords, SSH keys, custom data, Windows and Linux settings of the guest, extensions, and boot diagnostics: a machine has no login.
- Network cards (a network profile with interfaces), public addresses, and network settings: a machine has no network card here.
- Data disks other than empty ones (`createOption` Empty), and more than four of them.
- Any other disk: an attach or copy of an existing disk is refused with `NotSupported`.
- Spot or low priority, plans, identities, zones, availability sets, scale sets, capacity reservations, host groups, and any other setting that needs a real host.
- Resizing an existing machine: delete it and create it again.
- Capture, generalize, reimage, redeploy, maintenance, patch assessment and patch install, and the disk attach calls: these are refused with `NotSupported`.

## Data disks

- Up to four empty data disks, each with its own LUN (0 to 63) and a size of 1 to 1024 GB.
- Each disk is one volume of the container driver, named after the machine and its LUN, mounted at `/datadisks/lunN`.
- A replace keeps the volumes of the disks it still has and removes the volumes of dropped disks.
- A delete removes every volume of the machine.
- A machine with data disks takes a name of 34 characters at most, so each volume name fits the driver's 40 characters.
- The size list shows `maxDataDiskCount` 4.
- Not confirmed: whether a volume that already exists keeps its size in the driver's disk total when a box is made again.

## Switches and limits

- `CLOUD_AZURE_VMS=false` by default: every call of this part is refused, and nothing is written.
- `CLOUD_RUN_CONTAINERS=false` by default: every call that runs a machine is refused.
- `CLOUD_AZURE_VMS_MAX` (10) is the most machines on this machine.
- The OS disk size (`diskSizeGB`) is the writable layer; without it, `CLOUD_AZURE_CONTAINERS_DISK_MB` (1024) applies.
- Processes: `CLOUD_AZURE_CONTAINERS_PIDS` (256).

## Power states

- `PowerState/running` when the container runs.
- `PowerState/stopped` when it does not run, after a power off.
- `PowerState/deallocated` after a deallocate, which is also a stop here.
  Azure frees the machine's compute in a deallocate; here the container stops and keeps its disk.
- `PowerState/unknown` when containers are off, because nothing can be read.

## Calls that replace a machine

- A PUT on an existing machine with the same size removes its container and runs it again from the new body.
  Its writable layer is new; its data is lost, as for a replaced group.
- A PUT is checked before anything is removed, so a refused body leaves the running machine alone.

## Keys

- A key that has `--vms PREFIX` can use the machines whose lower-case name starts with that prefix.
- A key with no prefix can use none of them.

## Not confirmed

- The size table is written from Azure's size names and the sizes that Azure documents for them, and it is not checked against the live size list.
- The `vmId` of a machine is a name-based UUID made here, not one that Azure gave.
- The instance view shows two statuses only: the provisioning state, and the power state.
  Azure shows more, and the official client reads these two.
- The list of sizes shows the size name, cores and memory only.
  Azure's list has more fields, which are not shown here.
- The error code strings are this server's names, as in `compute-azure-containers.md`.
- The API version of the compute calls is 2024-07-01, the version of the file checked.
- The live script's machine step (`tests/live/cloud_compute_azure_containers.py`) passed on 2027-01-02 with azure-mgmt-compute 39.1.0.
