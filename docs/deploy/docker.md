# Docker

The app runs on one Linux machine with Docker Compose.
`python -m app.deploy` with `DEPLOYS_PROVIDER=compose` builds the images and starts them, see [docs/operations.md](../operations.md).
This page says what the files do and what was not checked.

## Images

- `deploy/app/api.Dockerfile` makes the API, the worker and the migrations.
  It runs as user 65534, with no root, and listens on 127.0.0.1.
- `deploy/app/web.Dockerfile` makes the web app, with its API address fixed at build time.
  It runs as user `node`.
- Both base images are pinned by digest.
- `.dockerignore` at the repository root keeps `.env` files, `secrets` folders that hold keys, git history, `.scratch`, the worktrees and the local folders out of every image.
  The keys that ship are in the containers' environment only, never in the image.

## Compose

`deploy/app/compose.yaml` has four services.

- `api` and `web` run all the time, with a health check each and 512 MB of memory each.
- `worker` runs only with the profile `worker`, and it gets 5 minutes to end a running job.
- `migrate` runs only with the profile `tools`, and it runs `alembic upgrade head` once.
- `deploy/app/cloud.yaml` adds our queue and schedule server, for `DEPLOY_CLOUD=true`.

All services use the host network, so the containers reach the database and the queue on this machine as they do without Docker.

## Not confirmed, and not run

- The base image digests were written from the files already in the repository, and were not checked against the registry here.
- `deploy/app/web.Dockerfile` assumes `pnpm-workspace.yaml` exists in `web/`; the build has not been run.
- The health check of `web` calls `/api/health` through the app's own rewrite; that route's answer has not been run.
- Docker Compose must be version 2 or later for the `profiles` and `mem_limit` keys (not confirmed here).
