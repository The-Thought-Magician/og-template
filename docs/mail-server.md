# Mail server: Stalwart side and the DNS step

Status: tested with a fake, not live.

## The problem in plain words

We want mail for our domains.
We have two ways to run the mail server: our own (`api/app/mailserver/`) or Stalwart (a ready mail server in a container).
Both need the same DNS records, and each domain needs a DKIM key whose public half goes in DNS.
Until now only our own server had any of this, and nothing wrote the records to the DNS provider.

## The root cause, in plain words

The two servers keep their domains and keys in different places.
Nothing gave the DNS step one way to ask "what is this domain's key" and "make this domain", so each server would need its own code.

## What is here

- `api/app/mailserver/backend.py`: one interface, `MailBackend`, with `domain_key` (read), `ensure_domain` (write) and `create_account` (write).
  `OwnBackend` is our own server, through its tables.
- `api/app/mailserver/stalwart.py`: `Stalwart`, the same interface over Stalwart's management API.
- `api/app/mailserver/dns_step.py`: the DNS step. It works with either backend.
- `api/app/mailserver/settings_stalwart.py` and `settings_dns.py`: their settings.
- `deploy/stalwart/compose.yml` and `deploy/stalwart/.env.example`: the Stalwart container, off by default.
- `api/tests/mailserver/test_mailserver_stalwart.py` and `test_mailserver_dns_step.py`: tests with a fake JMAP server and a fake DNS platform.

## Stalwart

### How it runs

- The image is `stalwartlabs/stalwart:v1` (from Stalwart's Docker page).
- It starts only with the profile: `docker compose -f deploy/stalwart/compose.yml --profile stalwart up -d`.
- Every port is bound to 127.0.0.1 on a high port, and the map is in `compose.yml`.
- On first start, `STALWART_RECOVERY_ADMIN=admin:<password>` in `deploy/stalwart/.env` sets the admin password.
  The variable is read only when the container is made, so a change needs a new container.
- Without it, Stalwart prints a random password in the container log (`bootstrap mode`).

### How the app talks to it

- Calls go to `STALWART_URL`, with `/jmap/` added, as one HTTP POST per step.
- The key is an API key from Stalwart's admin page (it starts with `API_`).
  It is sent only as `Authorization: Bearer`.
- Objects used: `x:Domain` (create and query), `x:DkimSignature` (create a 2048-bit RSA key, read its `publicKey`), `x:Account` (type `User`, with a `Password` credential and a `maxDiskQuota`).
- A refusal gives Stalwart's short error type, never the key or a password.

### Settings

| Key | Default | Meaning |
|---|---|---|
| `STALWART_ENABLED` | `false` | Nothing is sent to Stalwart unless `true`. |
| `STALWART_URL` | `http://127.0.0.1:8080` | Stalwart's HTTP listener. Plain http only for localhost. |
| `STALWART_API_KEY` | empty | The API key. Never commit it. |
| `STALWART_TIMEOUT_SECONDS` | `10` | Timeout of each call. |

The app reads these from its own `.env` in the working folder, not from `deploy/stalwart/.env`.

## The DNS step

### What it does

1. It reads the key of the domain from the chosen backend (read only).
2. With `--yes` only, it makes the domain and its key if they are missing.
3. It builds the records the domain needs, from `domains.expected_records`: MX, SPF, DMARC, MTA-STS, TLS reporting, and DKIM.
4. It reads the zone through the DNS platform in `MAILSERVER_DNS_PROVIDER`.
5. It prints the zone before, the records it would add, and the zone after.
6. Without `--yes`, it stops there and writes nothing.
7. With `--yes`, it adds the missing records one at a time, reads the zone again, and checks that each one is there.

### What it will not do

- It never replaces or removes a record.
- If a record of the same kind already exists with another value, for example a second SPF record, it stops and names the conflict.
  Nothing is written until the owner removes or changes it by hand.
- MTA-STS: its `id=` is a time stamp, so a new one does not count as a change.
  Changing the policy id is not handled here.

### Namecheap

Namecheap has no call that adds one record.
Its `setHosts` replaces every record of the domain.
So the Namecheap platform (`api/app/platforms/dns/namecheap.py`) reads all records, sends every one back with the change, reads again and compares.
It refuses, and writes nothing, when a record cannot be sent back exactly.
The API has no lock, so a change made in Namecheap's panel between the read and the write is lost.

### How to run it

```
# From api/, with MAILSERVER_HOSTNAME and MAILSERVER_DNS_PROVIDER set in .env
python -m app.mailserver.dns_step --domain example.com                    # own server, prints only
python -m app.mailserver.dns_step --domain example.com --yes              # own server, writes
python -m app.mailserver.dns_step --domain example.com --backend stalwart # Stalwart, prints only
python -m app.mailserver.dns_step --domain example.com --backend stalwart --yes
```

Exit codes: 0 when nothing was refused, 1 when a change was refused or failed, 2 when a setting is missing.

## Not confirmed

- Stalwart's ports: the docs list 25, 465, 993, 995, 4190 and 443 in the image.
  Port 587 is mapped in `compose.yml` but is not in that list.
- The HTTP API listens on 8080 in the same listener as the setup wizard.
  The docs show the wizard on 8080 and do not say which port the JMAP API uses.
- The JMAP session path: the app posts straight to `/jmap/`, and does not fetch `/.well-known/jmap`.
- The query `ids` come back in one page with no paging; a domain count in the hundreds is not tested.
- Stalwart accepts a PKCS8 PEM private key in `privateKey`.
  The docs say it is required and do not give the format.
- The key is made by the app, not by Stalwart's own DKIM management.
- The `publicKey` field is the value for the `p=` tag of the DNS record, from the docs' field description.
- Namecheap's TXT values: it may return them with or without quotes. The step strips outer quotes before it compares.
- The app's own DKIM selector is `mail`, the same as the default of our tables. Stalwart uses the same selector here.

## Owner decisions still open

- Which server is the default for new domains.
- The admin path: how a domain is added and its key made (the DNS step calls `ensure_domain` only with `--yes`).
- Whether Stalwart's DKIM rotation should be used instead of the app's keys.
- Whether the own server and Stalwart can run together on the same domain.
- Which DNS platform holds each zone.

## Least sure of (check these first)

1. The JMAP field names and methods (`x:Domain/set`, `x:DkimSignature/set`, `x:Account/set`, `/query` with `{}`).
2. The PKCS8 PEM format for `privateKey`.
3. The port and path of the HTTP API.
4. The conflict rule for TXT: it compares the first word of the value (`v=spf1`, `v=DMARC1`), so some records that are legal in a zone may be called conflicts.
5. The Namecheap apply path, which is not run against a live zone.

## Not tested live

- No live DNS write and no Stalwart call was made.
