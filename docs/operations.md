# Alerts, logs, DNS and secrets

All four are off until a setting names a platform.
[platforms.md](platforms.md) lists the platforms and the setting value of each.
Each platform's other settings are the fields of the `Settings` class in its file, written in capitals.

## Alerts

Set `ALERTS_PROVIDER`.
To get alerts by email, use `ALERTS_PROVIDER=email` with `ALERTS_EMAIL_TO` and your `EMAIL_PROVIDER`.

The worker reports a job that has failed 5 times or more.
The API reports an error it did not handle, with the route and the type of the error only.
The same alert is sent at most once an hour.
An alert never slows or fails a request.
A queue that does not count attempts never raises the job alert.

## Logs

Set `LOGS_PROVIDER`.
`LOGS_LEVEL` is `INFO` unless you set it.

Lines are sent in batches in the background.
When 10,000 lines are waiting, new lines are dropped, and a line says how many.
An error is sent as its type and the places in the code it passed, without its message.

Before a line leaves, `app/redact.py` removes keys, tokens, the path and query of addresses, emails and phone numbers.
It cannot know that an ordinary looking word under an ordinary name is a password, so do not log one.

### Our own log server

```sh
docker compose -f deploy/logs/compose.yaml up -d
```

It runs three services: VictoriaLogs, `socket-proxy` and Vector. The details are in [logs.md](deploy/logs.md).
Set `LOGS_PROVIDER=victorialogs` and `VICTORIALOGS_URL=http://127.0.0.1:9428`.
Read the logs at <http://127.0.0.1:9428/select/vmui>.

## DNS

Set `DNS_PROVIDER`, then run these from `api/`:

```sh
uv run python -m app.dns list example.com
uv run python -m app.dns add example.com www A 192.0.2.1
uv run python -m app.dns change example.com www A 192.0.2.1 --to 192.0.2.2
uv run python -m app.dns remove example.com www A 192.0.2.2
```

`add`, `change` and `remove` print the records before and after, and change nothing.
Add `--yes` to apply the plan.
It then prints the whole zone first, so keep that output as your copy.

The command refuses when the record it is about to change is no longer as the plan showed it, or when it cannot write a record exactly.

Azure, deSEC, Gandi, Google, Hetzner, PowerDNS and Route 53 take a value in their own format, as `list` shows it.
There the MX priority is part of the value, as in `"10 mail.example.com."`, and a TXT value may need its own quotes.

### Namecheap

Namecheap can only replace every record of a domain at once.
The command reads all records, sends all of them back with your one change and the same mail setting, and reads them again to compare.
It writes nothing when a record or setting cannot be sent back exactly, such as a CAA record, a record that is switched off, or dynamic DNS.
Do not edit the domain in Namecheap's panel while the command runs, because that edit would be lost.
If the command fails after it printed your copy, the change may still have been made, so run `list` and compare.
Namecheap accepts calls only from the address in `NAMECHEAP_CLIENT_IP`, which you add to its list.

## Secrets

A setting of a platform can be written as `secret://name`, such as `RESEND_API_KEY=secret://resend`.
Set `SECRETS_PROVIDER` to say where it is read from.
For Vault and OpenBao, `secret://path#field` reads one field, and `secret://path` reads the field `value`.

A setting that names a file, such as `GOOGLE_APPLICATION_CREDENTIALS`, takes a path, not a secret.
A secret is read once, so restart after you change it.
A secret that cannot be read stops the platform that needs it, and the error names the setting.
The secrets platform's own settings cannot be `secret://`.
The app's own settings in `app/config.py`, such as `CLOUD_SECRET`, are read as written.

### Our own secrets server

```sh
docker compose -f deploy/secrets/compose.yaml up -d
alias bao='docker exec -it -e BAO_ADDR=http://127.0.0.1:8200 og-secrets-openbao-1 bao'
bao operator init -key-shares=1 -key-threshold=1
bao operator unseal
bao login
bao secrets enable -path=secret -version=2 kv
printf 'path "secret/data/*" { capabilities = ["read"] }\npath "secret/metadata/*" { capabilities = ["list"] }\n' |
  docker exec -i -e BAO_ADDR=http://127.0.0.1:8200 og-secrets-openbao-1 sh -c 'cat > /tmp/app.hcl'
bao policy write app /tmp/app.hcl
bao kv put secret/resend value=YOUR_KEY
bao token create -policy=app -orphan -ttl=8760h
```

`init` prints an unseal key and a root token once.
Keep both in a password manager, apart from this machine.
`unseal` and `login` ask for them.
`bao login` leaves the root token in the container, so run `bao token revoke -self` when you are done.

Set `SECRETS_PROVIDER=openbao`, `OPENBAO_ADDR=http://127.0.0.1:8210` and `OPENBAO_TOKEN` to the last token printed.
That token can only read, and ends after a year.

**The server is sealed after every restart, and the API and the worker cannot read secrets until you run `unseal` again.**
Right after `init` or `unseal` a command may fail for a few seconds, so run it again.
The secrets are in the `og-secrets_data` volume, so back it up.

# Deploys, CI, metrics, uptime, cache, images and code

Each is off until its setting names a platform, listed in [platforms.md](platforms.md).
A command that changes something prints its plan, and acts only with `--yes`.
Run the commands from `api/`.

| Setting | Command |
|---|---|
| `DEPLOYS_PROVIDER` | `python -m app.deploy start REF`, `state ID`, `rollback ID` |
| `PIPELINES_PROVIDER` | `python -m app.pipeline start BRANCH`, `state ID` |
| `UPTIME_PROVIDER` | `python -m app.uptime create URL NAME`, `list`, `remove ID` |
| `CDN_PROVIDER` | `python -m app.cdn purge URL...` |
| `REGISTRIES_PROVIDER` | `python -m app.registry tags REPOSITORY` |
| `REPOSITORIES_PROVIDER` | `python -m app.repository latest BRANCH` |

A registry and a list of checks show the first page only.
Heroku also needs `HEROKU_SOURCE_URL`, the address of a source archive with `{commit}` in it.

## Our own deploy

`DEPLOYS_PROVIDER=compose` deploys this repository to the Linux machine you run it on, with Docker Compose (`deploy/app/`).
`start` takes a commit, builds the API and web images, runs the migrations and then switches.
If the new version does not become healthy, the previous one returns by itself.
`rollback` goes back to a version that ran healthy.
The deploy files and their steps are in [deploy/README.md](deploy/README.md).

`DEPLOY_ENV_FILE` (default `.env`) is what the containers get as their environment.
`DEPLOY_WORKER=true` also runs the worker, and `DEPLOY_CLOUD=true` adds our own queue server.
The other settings are the fields of `Settings` in `api/app/platforms/deploys/compose.py`.
The containers use the host's network, so the API and web ports (8000 and 3000) must be free.

**A migration that cannot go back** is one whose `upgrade` drops, alters, renames or runs raw SQL.
`start` refuses it without `--one-way`.
With `--one-way` there is no automatic return, and `rollback` to an earlier version is refused, so fix it forward.

A real run on 26 December 2026 deployed, returned by itself from a broken version, stopped at a failing migration and rolled back.
The one-way path has only been tested with Docker faked.

## Metrics

Set `METRICS_PROVIDER`.
The API sends the count and time of requests by route template, method and status.
The worker sends the same for jobs, by job name and result.
No label holds user data.
They are sent in batches every 10 seconds in the background, and when 10,000 are waiting new ones are dropped and counted.

Our own server is VictoriaMetrics, one small program.
Start it with `docker compose -f deploy/metrics/compose.yaml up -d` and set `METRICS_PROVIDER=victoriametrics`.
It has not been run yet.

## Our own uptime checker

`UPTIME_PROVIDER=database` keeps the addresses in the database.
The worker gets each one every 5 minutes, so it needs `QUEUE_PROVIDER` and `SCHEDULE_PROVIDER`.
An error status or no answer is down, and with `ALERTS_PROVIDER` set it sends an alert.
Run the migrations before you use it.
It runs on the same machine as the app, so it cannot tell you that the machine is down.
