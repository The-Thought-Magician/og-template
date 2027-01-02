# Log shipping

There are two ways lines reach VictoriaLogs, and both stay on this machine.
The app sends its own lines through `LOGS_PROVIDER=victorialogs`, as [docs/operations.md](../operations.md) says.
The containers' other output, from the web app, Postgres, RustFS and the tunnel, is sent by Vector.

## Parts

- `deploy/logs/compose.yaml` runs three services: VictoriaLogs, `socket-proxy` and Vector.
- `socket-proxy` (`tecnativa/docker-socket-proxy`) is the only one that touches the Docker socket.
  It is set to answer the container list and the container logs, and to refuse every change.
- `deploy/logs/vector.yaml` reads the containers through that proxy and sends them to `http://victorialogs:9428/insert/elasticsearch/`.
- VictoriaLogs keeps 30 days, and it listens on `127.0.0.1:9428` only.

Start them with `docker compose -f deploy/logs/compose.yaml up -d`.

## What is cut

- Vector replaces the value after a name such as `password`, `secret`, `token`, `api_key` or `authorization` with `[removed]`.
  The name stays, so the line still says what was there.
- The app's own lines pass `app/redact.py` first, as [docs/operations.md](../operations.md) describes.
- Vector's own containers, and VictoriaLogs, are not sent into themselves.

## Risks

- The Docker socket is as strong as root on this machine.
  The proxy reduces what can be asked through it, and it is not a sandbox.
  Keep `deploy/logs/` readable by the owner only.
- A secret that has no name in front of it is not cut.
  Do not print one.
- When VictoriaLogs is down, Vector keeps up to 256 MiB on disk and then drops the newest lines.

## Not confirmed, and not run

- The Vector and proxy image tags are not pinned to digests, and the versions were not checked.
- The Elasticsearch bulk address and its query names (`_msg_field`, `_time_field`, `_stream_fields`) were not checked against VictoriaLogs' documents here.
- The `replace` in the Vector transform uses `$1` and `$2`, which was not checked against Vector's release.
- The exact container names used in `exclude_containers` depend on the Compose project name `og-logs`.
