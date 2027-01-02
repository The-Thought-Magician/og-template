# Image registries: Amazon ECR, Google Artifact Registry, and the OCI data plane

This part is tested with a fake, not live.
It is off by default: `REGISTRY_ENABLED=false` refuses every call with a plain sentence.

## What it is

- One data plane, the OCI distribution API under `/v2/`, which Docker, containerd and the cloud clients use to push and pull images.
- Amazon ECR in its JSON protocol (`X-Amz-Target: AmazonEC2ContainerRegistry_V20150921.<Operation>`), on `POST /`.
- Google Artifact Registry in its REST JSON form (`/v1/projects/{p}/locations/{l}/repositories...`), for Docker repositories.
- Azure Container Registry and Oracle OCIR are not written in this part; their calls are not answered, and their docs are not here.

## How a call is allowed

- A key has one option, `--registry PREFIX`; without it the key sees no repository and gets no login.
- An ECR repository name is the whole name; a Google repository is `PROJECT/REPO`, and its images are `PROJECT/REPO/IMAGE`.
- A key sees and uses only names that start with its prefix; any other name is answered as not found.
- The prefix is plain text, not a pattern: `%` and `_` in it stand for themselves, in every list.
- A prefix with no slash also matches the names that go on after it, so `team` covers `team2/app`; write `team/` to cover only what is under `team`.
  This is the rule every compute part uses, and it is the owner's to change; nothing here changes it.
- Docker logs in with a token: ECR's `GetAuthorizationToken` gives one (as `AWS:<token>`, Basic); the token lasts `REGISTRY_TOKEN_HOURS`.
- Only the sha256 of a token is stored.
- Google access tokens (as `docker login` gets from `gcloud`) are accepted only when the Google sign-in in `auth.py` accepts them.

## Settings

All names are read from the environment or `.env`, as the other compute settings are.

- `REGISTRY_ENABLED` (false): the switch.
- `REGISTRY_BASE_URL` (`http://127.0.0.1:8000`): the address clients reach; no path, no slash at the end.
- `REGISTRY_ACCOUNT_ID` (`000000000000`) and `REGISTRY_REGION` (`us-east-1`): what ECR answers with.
- `REGISTRY_MAX_BLOB_MB` (256): the largest layer or config; it is kept in a database row.
- `REGISTRY_MAX_MANIFEST_KB` (4096): the largest manifest.
- `REGISTRY_MAX_REPOS` (200): repositories on this machine, over all keys.
- `REGISTRY_TOKEN_HOURS` (12): the life of a login token, from 1 to 24.
- `REGISTRY_PAGE_SIZE` (100): items in one page of a list.
- `REGISTRY_UPLOAD_HOURS` (24): an open blob upload with no chunk for this long is dropped, with its bytes, by the next upload start; from 1 to 168.

## What each call does

### OCI data plane (`/v2/`)
- Version check, catalog (repositories of the key's prefix, paged with `n` and `last`), tags list.
- Blobs: read, delete; uploads: start (monolithic with `digest`, mount with `mount` and `from`), chunks with `Content-Range`, end with `digest`, status, cancel.
- An upload belongs to one repository and one image; a call for the same id under another image is BLOB_UPLOAD_UNKNOWN.
- A mount whose source the key may not read, or which does not exist, or which lacks the blob, starts a normal upload (202), as the spec says.
- Manifests: put (the digest is checked), get, head, delete by digest.
- A manifest must name only blobs the repository can read, or child manifests of the same image for an index.
- A blob is stored once, and a repository only reads it when it has a link; a blob with no link left is removed.
- A tag that is immutable is never moved; the repository says so with DENIED.

### ECR (JSON)
- Done: CreateRepository, DescribeRepositories, DeleteRepository, GetAuthorizationToken, TagResource, UntagResource, ListTagsForResource, PutImageTagMutability, DescribeRegistry, PutImage, ListImages, DescribeImages, BatchGetImage, BatchDeleteImage.
- Refused with a plain sentence: layer calls (layers go through the data plane), lifecycle rules, repository and registry policies, scanning, pull-through caches, replication, signing, templates, account settings, and the rest of the model.
- Scan on push and a KMS key are refused; only AES256 and mutable or immutable tags are kept.

### Google Artifact Registry (REST)
- Done: repositories create (the operation is done at once), list, get, patch (`description`, `labels`, `dockerConfig.immutableTags`), delete; docker images list and get; packages list, get and delete; tags list, get, create, patch and delete.
- Only the DOCKER format is made; Maven, npm, apt, yum, GooGet, Python, Go, generic and the others are refused.
- Virtual and remote repositories, cleanup policies, IAM, VPC Service Controls, prewarming and uploads are refused.
- A page of repositories may be shorter than the page size when other locations are in it.

## Limits and what is not kept

- A policy, a lifecycle rule, or a scan result is never stored as if it were enforced; those calls are refused.
- Deleting a repository removes its images and tags; its blobs stay only while another repository reads them.
- Each upload chunk is its own row of `registry_upload_chunks`; the chunks are joined once, when the blob is ended, so a long upload does not rewrite its bytes for each chunk.
- A manifest that is not an object, or whose `config`, `layers` or `manifests` has the wrong shape, is MANIFEST_INVALID; an index entry whose digest is not text names no manifest.
- Google's location is stored with the repository, and one repository name can be in one location only.

## Not confirmed

- The exact JSON error names ECR uses for some client faults (`AccessDeniedException`, `UnsupportedOperation`, `UnknownOperationException`) and their HTTP statuses; the model gives no status for its exceptions.
- The name of an Artifact Registry docker image (`dockerImages/IMAGE@sha256:...`) and how the slashes of an image are escaped in a package name (`%2F`); both follow the REST form and are not checked against the live service.
- Whether Docker with Artifact Registry uses the same routes as here; the Cloud SDK's shipped client does, and that is the source used.
- Whether a cloud's image manifest list needs its children present first; this part checks that they are.
- The gRPC form of Artifact Registry (`grpc_google_registry.py`) is served on `CLOUD_GRPC_PORT`, with the same answers and refusals as the REST door. Not built over gRPC: the methods with no REST route here (versions, files, rules, attachments, other package formats, imports, exports, settings, VPC Service Controls). Its operations are not read back: the REST door has no operation GET. Tested with `google-cloud-artifact-registry` 1.23.0 on 2027-01-02 (repository list, and a call with no token), in `tests/live/cloud_compute_google_grpc.py`.

## Files

- `api/app/cloud/compute/registry_serve.py`: the entry point the server calls (`claims`, `serve`).
- `api/app/cloud/compute/registry_oci*.py`: the data plane.
- `api/app/cloud/compute/amazon_registry*.py`: ECR.
- `api/app/cloud/compute/google_registry*.py`: Artifact Registry.
- `api/app/cloud/compute/registry_store.py`, `registry_tokens.py`, `registry_names.py`, `registry_errors.py`: shared.
- `api/app/cloud/compute/tables_registry.py`, `settings_registry.py`: tables and settings.
- Tests: `api/tests/cloud/test_compute_registry_oci.py`, `test_compute_amazon_registry.py`, `test_compute_google_registry.py`.
- HTTP-door tests of the data plane, with the database: `api/tests/cloud/test_compute_registry_uploads.py`.
- Live check: `api/tests/live/cloud_compute_registry.py` (boto3 and httpx, against a server started with `api/scripts/cloud_try.sh`).
- The live script `tests/live/cloud_compute_registry.py` passed on 2027-01-02 with boto3 1.45.11 and httpx 0.29.0.
- Facts used: the ECR model and the Artifact Registry discovery document, in the cloud-specs folder as `compute-registry-*.md`.
