# Deploy

Nothing here has been run yet.
Nothing is published, and no account is used.

## Parts

- [docker.md](docker.md): the app's images and its Compose file on one Linux machine.
- [vercel.md](vercel.md): the web part on Vercel.
- [cloudflare.md](cloudflare.md): the tunnel to this machine, the cache, the DNS and R2 for files.
- [logs.md](logs.md): the container logs sent to VictoriaLogs.
- [backup.md](backup.md): encrypted copies of the database and the files, kept on this machine, with a restore check.
- [errors.md](errors.md): our own error tracking, and Sentry.

## Where the files are

- `deploy/app/`, `.dockerignore`: images and Compose for the app.
- `web/vercel.json`: the Vercel settings of the web part, read from the project's root folder `web/`.
- `deploy/cloudflare/`: the tunnel.
- `deploy/logs/`: VictoriaLogs, the socket proxy and Vector.
- `deploy/backup/`: the backup script, its settings example and the systemd timers.
