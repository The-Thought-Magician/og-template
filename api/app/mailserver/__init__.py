"""Our own mail server: the storage and the SMTP half. The IMAP half reads and changes the same
tables.

What is here:

- `tables_mail`: the tables, with the `mailsrv_` prefix, on `Base` of app.models.
- `settings_mail`: the MAILSERVER_* settings. Off by default, on 127.0.0.1 and high ports.
- `accounts`: domains, mailboxes, aliases, app passwords, sign-in (with a lockout), and who may
  send as whom (`resolve`, `sender_allowed`, `authenticate`).
- `domains`: the DKIM key of each domain (encrypted with MAILSERVER_KEY_SECRET) and the DNS
  records a domain should publish (`expected_records`).
- `queue` and `delivery`: the outbound queue (one row per recipient, retries, notices) and the
  sending to MX hosts or a smarthost, with STARTTLS and MTA-STS.
- `bounce`: the delivery status notices (RFC 3464).
- `receiving` (port 25) and `submission` (ports 587 and 465): the policy for each kind of mail.
- `smtpd`: the SMTP dialogue for both listeners (the lines, not the policy).
- `dkim`, `spf`, `dmarc`, `arc`, `mta_sts`: the mail checks. `resolver` is the DNS client they use.
- `spam`: block lists, greylisting, rate windows and the spam score.
- `message`: reads and canonicalises the header fields of a raw message.
- `start`: starts the listeners, the worker and the daily upkeep with the app, when
  MAILSERVER_ENABLED is true.
- `housekeeping`: the daily removal of old greylist rows, rate windows and removed-UID history.

How the IMAP half uses the storage (`storage.py`):

- Every change is made inside the caller's transaction, one per client command. The functions
  take the session and never commit. The caller commits when the command succeeds.
- Log in with `accounts.authenticate(session, username, password, now, settings)`. It returns the
  `MailAccount`, or None. App passwords work the same way. Keep the account for the connection.
- Folder names: `storage.folder(session, account.id, name)` finds one (INBOX in any case).
  `storage.create_folder`, `storage.delete_folder`, and `storage.ensure_folders` for the defaults.
- STATUS and SELECT: `storage.counts(session, folder)` gives messages, unseen, UIDNEXT,
  UIDVALIDITY and HIGHESTMODSEQ.
- FETCH and SEARCH: `storage.items(session, folder, first_uid, last_uid, after_modseq)` returns the
  `MailItem` rows in UID order. `item.raw` is the message; `item.flags` are the flags.
- STORE: `storage.set_flags(session, account.id, items, "add"|"remove"|"replace", flags,
  unchanged_since)` returns (changed, modified). Use `modified` for the CONDSTORE reply.
- EXPUNGE: `storage.expunge(session, account.id, items)` returns the removed UIDs.
- COPY and MOVE: `storage.copy` and `storage.move` return (old UID, new item) pairs.
- APPEND: `storage.append(session, account.id, folder, raw, flags, internal_date)`.
- Quota: a full mailbox raises `StorageError("the mailbox is full")`, which the IMAP half shows as
  OVERQUOTA.
- Every `StorageError` text is a plain sentence that the client may see.
- IDLE polls the account's modification sequence every MAILSERVER_IMAP_POLL_SECONDS
  (`imap_idle`), because this module does not push changes.

The IMAP and ManageSieve half (written after the storage):

- `settings_imap`: the IMAP, TLS-IMAP and ManageSieve ports and the IMAP limits. Plain-text logins
  are refused unless MAILSERVER_IMAP_PLAIN_LOGIN is true.
- `tables_imap`: `mailsrv_expunged` (removed UIDs, for QRESYNC) and `mailsrv_sieve_scripts`.
- `imap_wire` (reading a command and its literals, writing replies), `imap_mime` (MIME parts as
  exact bytes), `imap_search`, `imap_fetch`, `imap_mailbox`, `imap_messages`, `imap_changes`.
- `imap_idle` (IDLE), `imap_session` (one connection, its states and routing), `imap_server`
  (the listeners, with and without TLS at the start).
- `sieve_parse` (reads and checks a script), `sieve_run` (runs it on one message, for delivery),
  `sieve_store` (the scripts in the database), `managesieve` (RFC 5804 on its own port).
- `cli` and `__main__`: `python -m app.mailserver` for domains, mailboxes, aliases, app
  passwords and quotas.
"""
