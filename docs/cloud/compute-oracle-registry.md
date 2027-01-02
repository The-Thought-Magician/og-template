# OCIR management

This is our own management for OCIR repositories, images and the container configuration, as Oracle's Artifacts service
(`/20160918/container/`) shows them.
A repository is a row of the shared registry store, named `namespace/name`, so the OCI data plane (`/v2/`) reads the same row.
The calls are tested with a fake, not live.

## Switches

- `ORACLE_REGISTRY_ENABLED` (off): every call is refused until it is true.
- `ORACLE_REGISTRY_MAX_REPOS` (200): repositories kept at once, over all clouds of the shared store.
- `ORACLE_REGISTRY_NAMESPACE` (`local`): the namespace a repository name must start with. Not the tenancy's own namespace.

## Built

- Repositories: create (`POST /container/repositories`), get, list (by compartment, with display name and repository id
  filters and pages), update (`isImmutable`, `isPublic`, `readme`, tags), delete, and change compartment.
- Images: list (in push order, with repository filters and pages), get and delete.
  An image id is our manifest number, so a get or a delete finds the same row.
- Configuration: get and update (`isRepositoryCreatedOnFirstPush`, kept false).
- Keys: a repository name must start with the key's `registry_prefix`.
- A taken name is a conflict (409), and a machine with too many repositories refuses the create.

## Refused by name

- Pull-through repositories (`upstreamUrl`, `upstreamUsername`, `upstreamSecretId`): they need a network to an upstream registry.
- Multi-region repositories (`multiRegionPeers`) and repository types other than `STANDARD`.
- Repository creation on the first push: the flag stays false.
- Image signatures, lookup of an image by its URI, restore of a deleted image, and removal of one version of an image.

## Data plane

- A repository made here is readable and writable by the `/v2/` calls, because it is the same row.
- Whether a push can create a repository that does not exist is an open question for the owner.

## Not confirmed

- The paths and fields are taken from the official Python client `oci` (Artifacts service, base path 20160918), read from its source.
- The status codes of delete and change compartment (204) are not confirmed.
- The error code `LimitExceeded` is named by this server and is not confirmed.
- The image counts come from the rows of the shared store; the cloud's layer counts and sizes are not computed here and are shown as 0.
- The live script `tests/live/cloud_compute_oracle_registry.py` passed on 2027-01-02 with oci 2.195.1.
