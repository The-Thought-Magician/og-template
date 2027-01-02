# Mail server: storage and SMTP half

This page covers `api/app/mailserver/` for storage and SMTP.
It is tested with a fake, not live.

## What it does

- Keeps mailboxes, folders, messages and app passwords in Postgres, under `mailsrv_` tables.
- Takes mail for our own addresses on port 25, and never relays for anyone else.
- Takes mail from signed-in clients on ports 587 (STARTTLS) and 465 (TLS), and sends it on.
- Sends queued mail to each recipient's MX hosts, with STARTTLS and MTA-STS, or through a smarthost.
- Checks incoming mail with SPF, DKIM, DMARC, ARC, block lists, greylisting and a small spam score.
- Signs outgoing mail with DKIM (2048-bit RSA), and seals forwarded mail with ARC.

## Settings

All settings have the `MAILSERVER_` prefix and are off by default.

- `MAILSERVER_ENABLED` (default `false`): turns the whole server on.
- `MAILSERVER_HOST` (default `127.0.0.1`): every listener binds here.
- `MAILSERVER_HOSTNAME` (default `localhost`): the name in banners and Received headers. The owner sets it.
- `MAILSERVER_SMTP_PORT` (default `2525`): mail from other servers. 25 in production.
- `MAILSERVER_SUBMISSION_PORT` (default `2587`): signed-in clients with STARTTLS. 587 in production.
- `MAILSERVER_SUBMISSIONS_PORT` (default `2465`): signed-in clients with implicit TLS. 465 in production.
- `MAILSERVER_TLS_CERT_FILE` and `MAILSERVER_TLS_KEY_FILE`: without both, STARTTLS and AUTH are not offered.
- `MAILSERVER_KEY_SECRET`: a Fernet key that encrypts DKIM private keys. Without it no key can be made.
- `MAILSERVER_DNS_SERVERS` (default empty): comma list of IPs. Empty reads `/etc/resolv.conf`.
- `MAILSERVER_RELAY_HOST`, `MAILSERVER_RELAY_PORT`, `MAILSERVER_RELAY_USER`, `MAILSERVER_RELAY_PASSWORD`: an optional smarthost. It always needs TLS.
- `MAILSERVER_MAX_MESSAGE_BYTES` (default 25 MB), `MAILSERVER_ACCOUNT_QUOTA_BYTES` (default 1 GB).
- `MAILSERVER_SENDS_PER_HOUR` (default 200) per mailbox.
- `MAILSERVER_MAX_CONNECTIONS` (default 50) per server.
- `MAILSERVER_MAX_CONNECTIONS_PER_IP` (default 10) per address, so one client cannot take every slot.
- `MAILSERVER_GREYLISTING` (default `true`), `MAILSERVER_GREYLIST_SECONDS` (300), `MAILSERVER_GREYLIST_EXPIRE_HOURS` (4).
- `MAILSERVER_JUNK_SCORE` (5.0) and `MAILSERVER_REJECT_SCORE` (10.0).
- `MAILSERVER_GIVE_UP_DAYS` (5): how long a queued message is retried.
- `MAILSERVER_MAX_FAILED_LOGINS` (10) and `MAILSERVER_LOCKOUT_MINUTES` (15).

## Parts and how they fit

- `tables_mail.py`: tables on `Base` of `app.models`.
- `accounts.py`: domains, mailboxes, aliases, app passwords, sign-in, and who may send as whom.
- `storage.py`: folders and messages, with UIDs, modseq and quota. The IMAP half calls these.
- `queue.py`: one row per recipient. A worker leases rows, sends them and records the result.
- `delivery.py`: one send, to MX hosts or the smarthost.
- `bounce.py`: delivery status notices (RFC 3464).
- `receiving.py` and `submission.py`: the policy for port 25 and for ports 587 and 465.
- `smtpd.py`: the SMTP lines for both listeners.
- `dkim.py`, `spf.py`, `dmarc.py`, `arc.py`, `mta_sts.py`: the checks, with `resolver.py` as the DNS client.
- `spam.py`: block lists, greylisting, rate windows and the score.
- `domains.py`: DKIM keys and the DNS records a domain should publish.

## Decisions a reviewer should know

- Port 25 accepts only addresses on served domains, with 554 for anything else.
- Port 587 and 465 accept any recipient, but only from a signed-in client that sends as its own address or an alias to it.
- The From header must use the sending address's domain, so a client cannot spoof another domain.
- Opportunistic TLS falls back to plain text when STARTTLS fails and MTA-STS is not `enforce`.
  This is a choice the owner should confirm.
- A DNS error while reading MTA-STS defers the message, and it is not sent in plain text.
- Local addresses are compared in lower case, which is stricter than RFC 5321 allows.
- Forwarded mail is ARC-sealed with the forwarding domain's key, when that domain has one.
- The SPF record in `expected_records` is `v=spf1 mx -all`.
  A domain that sends through another service must add that service.

## Not confirmed

- The ARC seal covers the instance fields in the order: for each instance, its results and message signature, then the earlier seals, then the new seal with `b=` empty.
  This order was written from memory of RFC 8617, and the RFC text was not checked here.
  A chain sealed here checks here, but interop with other servers is not proven.
- The DMARC organisational domain is the last two labels. The public suffix list is not used.
- Outbound mail does not pass on the DSN parameters (`NOTIFY`, `ORCPT`, `RET`, `ENVID`) to the remote server.
- A message can, in rare cases, be sent twice after a worker dies between the send and the result (at-least-once delivery).
- How well the spam rules do on real mail is not measured.
- The IMAP half's IDLE needs a change notification that this part does not provide.

## Not in this part

- IMAP4rev2, ManageSieve and Sieve filters.
- The TLS reports (`_smtp._tls`); only the DNS default is written.
- The Stalwart compose file and client, and the DNS step that changes zone records.
