# OCI Compute instances

This is our own OCI Compute (Core API, version 20160918) for flexible instances and shapes.
An instance is one container with the OCPUs and memory it asks for, within this machine's limits.
It is less separate than a real virtual machine: it shares the host kernel and has no network card or public address.
The calls are tested with a fake, not live.
The live script `tests/live/cloud_compute_oracle_vms.py` passed on 2027-01-02 with oci 2.195.1 (1 GB, launch, stop, start, terminate).

## Switches

- `ORACLE_VMS_ENABLED` (off): every call is refused until it is true.
- `CLOUD_RUN_CONTAINERS` (off): the container driver's switch. Starting an instance needs it.
- `ORACLE_VMS_IMAGES` (empty): a JSON object from an image OCID to a local Docker image. An image not listed is refused.
- `ORACLE_VMS_MAX` (8), `ORACLE_VMS_MAX_OCPUS` (4), `ORACLE_VMS_DISK_MB` (2048), `ORACLE_VMS_GRACE_S` (30).

## Built

- Launch (`POST /instances`): starts the instance's box. Compartment, display name, image and a flexible shape are required.
- Get, list (by compartment, display name, lifecycle state, with pages), update (display name, tags, metadata).
- Terminate (`DELETE`): removes the box; the instance stays as TERMINATED, as the cloud keeps it for a while.
- Power actions (`POST /instances/{id}?action=`): START, STOP, RESET, SOFTSTOP and SOFTRESET.
  STOP and RESET kill at once; SOFTSTOP and SOFTRESET wait the grace time.
- Shapes: list of the flexible shapes (`VM.Standard.E4.Flex`, `VM.Standard.E5.Flex`).
- Keys: the display name must start with the key's `vm_prefix`.

## Refused by name

- Fixed shapes; only flexible shapes are built.
- VNIC attachments, public IP addresses, network security groups, volume and boot volume attachments, console connections.
- Diagnostic reboots, migrations between hosts, diagnostic interrupts.
- Capacity reservations, dedicated hosts, clusters, placement groups, instance configurations, images, firmware bundles, console history.
- Changing the shape or the image of an existing instance.

## Limits

- One OCPU is one CPU of the box. The OCPU count is capped at `ORACLE_VMS_MAX_OCPUS`.
- The memory is in GB, from 1 to 64, and is kept to 1024 MB per GB in the box.
- The boot volume size is capped at `ORACLE_VMS_DISK_MB`.
- A subnet is kept as a reference only; no address is given from it.

## Not confirmed

- The flexible shape limits (OCPUs and memory) are read from the public shape pages, not from the live list.
- The status code of launch (200) and of terminate (204) are not confirmed against the service.
- The error codes `IncorrectState` and `LimitExceeded` are named by this server and are not confirmed.
- The list paging uses the `opc-next-page` header as the shared OCI helpers do; the exact header of the service is not confirmed.
- The region field shows `local`; the cloud shows its own region name, which this machine does not have.
