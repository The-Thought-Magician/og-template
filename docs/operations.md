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

It is VictoriaLogs, on this machine only, keeping 30 days, with at most 512 MB of memory.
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
