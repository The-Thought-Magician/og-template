# Files

Signed-in users can upload, download and delete their own files on the Files page.
A file goes straight from the browser to the storage and back, never through the API.
The API only makes short-lived signed addresses and keeps the list in the `files` table.

Files are off until `STORAGE_PROVIDER` is set.

## Our own storage and Amazon S3

Our own storage is RustFS 1.1.0 in Docker.
The same code talks to it and to Amazon S3, so switching is a change of address and keys.

| Where | `STORAGE_PROVIDER` | Settings in `api/.env` |
|---|---|---|
| Our RustFS | `rustfs` | `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` |
| Amazon S3 | `s3` | `S3_REGION`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` |

The other platforms are listed in [platforms.md](platforms.md), and each file in `api/app/platforms/storage/` names its own settings.

## Run RustFS

1. In `deploy/storage/`, copy `.env.example` to `.env` and fill in two random values.
   These are the root keys, and the app never uses them.
2. Run `docker compose up -d` there.
   It listens on `127.0.0.1:9000` only and may use at most 1 GB of memory.
3. Put these in `api/.env`, with a new key name and secret of your own:

```
STORAGE_PROVIDER=rustfs
S3_ENDPOINT=http://127.0.0.1:9000
S3_BUCKET=app-files
S3_ACCESS_KEY_ID=...
S3_SECRET_ACCESS_KEY=...
```

4. In `api/`, make the bucket, the key and the CORS rule:

```
uv run --env-file ../deploy/storage/.env python -m scripts.setup_storage
```

The key it makes can list, read, write and delete in that one bucket and nothing else.
The CORS rule lets pages from `WEB_ORIGIN` upload with `PUT` and read with `GET`.
Run the command again after changing `WEB_ORIGIN`.

The browser uses `S3_ENDPOINT` too.
On a real server, put a web server with HTTPS in front of port 9000, set `S3_ENDPOINT` to its address, and have it pass the `Host` header on unchanged, because the signature covers it.

## Backup and restore

```
deploy/storage/backup.sh /safe/place/storage.tar.gz
deploy/storage/backup.sh --restore /safe/place/storage.tar.gz
```

RustFS stops while either runs.
The file holds every user's files and the access keys, so keep it private and on another disk.
Restoring replaces everything RustFS holds.
If you started RustFS with another project name (`docker compose -p`), set `COMPOSE_PROJECT_NAME` to it.

Restore was tried on 2026-12-26: the volume was removed, and after restoring, the objects had the same hashes and the app's key worked.

The database is separate.
A backup of one without the other leaves files listed that are not there, or stored files that nobody can see.

## Limits and cleaning up

| Setting | Default | Meaning |
|---|---|---|
| `FILE_MAX_BYTES` | 100 MB | the largest file |
| `USER_MAX_BYTES` | 1 GB | all files of one user |
| `USER_MAX_FILES` | 200 | files of one user |

A user can also start at most `USER_MAX_BYTES` of uploads in 10 minutes, deleted ones included.
Without that, the upload address of a deleted file could be used to fill the disk.

Run this every hour, from `api/`:

```
uv run python -m app.files
```

With background jobs on and `SCHEDULE_PROVIDER` set, the worker schedules this every hour instead: see [jobs.md](jobs.md).
It removes uploads that were not finished within a day, objects of deleted files, and the files of deleted accounts.
The app has no button to delete an account yet.
However an account is removed from the database, its files go at the next run.

## How size and type are held

The API checks the stored size and type after every upload, and removes the object if they differ.
Some platforms also refuse the upload itself:

| Platform | Refused at upload |
|---|---|
| S3 and look-alikes | yes, both are signed into the address (seen on RustFS; not tried elsewhere) |
| Google Cloud Storage | yes by its documentation, with `x-goog-content-length-range` (not tried) |
| Azure Blob Storage | no, a SAS cannot limit them |
| Oracle Object Storage (native) | no, a pre-authenticated request cannot limit them |

Where it is not refused, a wrong or huge object stays until the upload is finished or the hourly command removes it a day later.

Every download is sent as an attachment with the type `application/octet-stream`, from the storage's own address.
An uploaded page or SVG never runs on the app's address.

## Checking a real storage

```
uv run pytest tests/live/storage_check.py
```

It is not part of the normal tests.
The top of the file says which variables it reads.
It passed against RustFS 1.1.0 on 2026-12-26, with two restarts in the middle.
Nothing has been run against Amazon S3 or another platform.

## Not confirmed

- Cloudflare R2's and Supabase's pages do not list the `response-content-disposition` parameter, which sets the download name. Try a download before relying on it.
- Only RustFS is known to refuse an upload of another size. The check after the upload covers the rest.
- CORS has to be set up on each platform in its own way. The setup command is for RustFS only.

## RustFS: a known open bug

[Issue 10820](https://github.com/rustfs/rustfs/issues/10820), open on 2026-12-26.
RustFS keeps a small index file beside each stored object.
If that file is damaged on disk, 1.1.0 with one disk and versioning on refuses to write over the object, and the report found no way to repair or delete it through the API.
Our setup leaves versioning off, where writing over it still works, and we never write a name twice.
A damaged file still cannot be downloaded, so keep backups.

The image is pinned by digest.
Before moving to another version, back up, run the check above, and read this issue again.

## RustFS: what differs from S3

Measured with the ceph/s3-tests suite on 2026-12-26: 473 tests passed, 106 answered differently, 21 were not supported, 40 needed a key service and 1 could not be tested.
The expectations are the suite's, not a comparison with Amazon.
The app itself uses only signed addresses and the calls to read, delete and list objects.

- All users report one owner ID, so access lists between accounts do not work.
- Some access list (ACL) calls are not supported, and many bucket policy tests answer differently.
- A conditional write with `If-None-Match: <etag>` is not supported. Amazon documents only `*` there.
- Encryption with a key service (SSE-KMS) needs a key service; the built-in ones are for development only.
- Not tried at all: IAM and STS calls, S3 Select, bucket logging, replication, storage classes, notification delivery, more than one server, power loss, a full disk and upgrades.
