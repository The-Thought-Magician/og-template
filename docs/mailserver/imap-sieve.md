# IMAP, ManageSieve and Sieve of our mail server

This page covers the mailbox side of `api/app/mailserver/`: the IMAP server, the Sieve filters, the ManageSieve port and the owner's command line.
The storage and the SMTP half are in `smtp-storage.md`.

Tested with a fake, not live.

## What a client can do

- IMAP4rev2 (RFC 9051) on `MAILSERVER_IMAP_PORT` (plain, then STARTTLS) and on `MAILSERVER_IMAPS_PORT` (TLS from the start).
- Extensions advertised: ENABLE, ID, NAMESPACE, UNSELECT, IDLE, MOVE, UIDPLUS, CONDSTORE, QRESYNC, ESEARCH, LIST-EXTENDED, LIST-STATUS, SPECIAL-USE, LITERAL+, SASL-IR, QUOTA and QUOTA=RES-STORAGE.
- Sign-in with LOGIN or AUTHENTICATE PLAIN, with the mailbox password or an app password.
- Folders: LIST, LSUB, STATUS, CREATE, DELETE, RENAME, SUBSCRIBE, UNSUBSCRIBE, SELECT, EXAMINE, CLOSE.
- Messages: FETCH (all items, sections and partial reads), STORE, SEARCH, COPY, MOVE, EXPUNGE, UID EXPUNGE, APPEND, and the UID forms.
- Quota: GETQUOTA and GETQUOTAROOT, in KiB, for the account's storage.
- ManageSieve (RFC 5804) on `MAILSERVER_MANAGESIEVE_PORT`: LISTSCRIPTS, GETSCRIPT, PUTSCRIPT, DELETESCRIPT, RENAMESCRIPT, SETACTIVE, CHECKSCRIPT, HAVESPACE, CAPABILITY, NOOP, LOGOUT and STARTTLS.

A command that this server does not do gets a BAD or a NO with a plain sentence.
A command that cannot work on one machine is refused, and it is never accepted and ignored.

## What is left out

- ESEARCH `SAVE` (SEARCHRES) is refused.
- Sieve `vacation`, `variables`, `regex`, `relational`, `body`, `subaddress`, `mailbox` and all other extensions are refused when a script is saved.
- ManageSieve `AUTHENTICATE` takes the initial response only.
  A client that waits for a challenge gets a plain sentence.
- CREATE with a special-use flag is refused. Special-use folders are made by the server.
- The `\Recent` flag is not sent (IMAP4rev2 drops it).
- A folder name cannot contain `/`, and a folder is never nested.
- The list of folders in LIST is flat: every folder has `\HasNoChildren`.

## Settings

All keys have the `MAILSERVER_` prefix and are read from `settings_imap.py` and `settings_mail.py`.

| Key | Default | Meaning |
| --- | --- | --- |
| `MAILSERVER_ENABLED` | false | Starts the listeners at all. |
| `MAILSERVER_HOST` | 127.0.0.1 | Address of every listener. |
| `MAILSERVER_IMAP_PORT` | 2143 | IMAP with STARTTLS. |
| `MAILSERVER_IMAPS_PORT` | 2993 | IMAP with TLS from the start. Needs the certificate files. |
| `MAILSERVER_MANAGESIEVE_PORT` | 2190 | ManageSieve. |
| `MAILSERVER_IMAP_PLAIN_LOGIN` | false | Lets a password go over a connection without TLS. This is an owner decision. |
| `MAILSERVER_IMAP_MAX_CONNECTIONS` | 100 | Connections per listener. |
| `MAILSERVER_IMAP_MAX_CONNECTIONS_PER_IP` | 10 | Connections per address per listener. |
| `MAILSERVER_IMAP_MAX_LITERAL_BYTES` | 25000000 | The largest literal a client may send, such as an APPEND. |
| `MAILSERVER_IMAP_IDLE_MINUTES` | 25 | An IDLE ends after this long, and the client starts it again. |
| `MAILSERVER_IMAP_POLL_SECONDS` | 2 | How often an IDLE looks for changes. |
| `MAILSERVER_EXPUNGE_HISTORY_DAYS` | 30 | How long removed UIDs are kept for QRESYNC. |
| `MAILSERVER_SIEVE_MAX_SCRIPT_BYTES` | 65536 | The largest script that is kept. |
| `MAILSERVER_TLS_CERT_FILE`, `MAILSERVER_TLS_KEY_FILE` | empty | The certificate for STARTTLS and for port 993. |

The command connection has a 30 minute limit, as RFC 9051 asks.

## Behaviour that is a choice

- A plain-text login is refused unless `MAILSERVER_IMAP_PLAIN_LOGIN` is true.
  With no certificate, the IMAP port then cannot sign anyone in, and that is intended.
- A refused sign-in says the password is not right, and it does not say whether the mailbox exists.
  After three failed sign-ins on one connection, the server closes it.
- A full mailbox gives `NO [OVERQUOTA]`.
- `STORE ... UNCHANGEDSINCE` that fails gives `OK [MODIFIED ...]`, as RFC 7162 asks.
- IDLE checks the account's modification sequence every poll, so a change from another connection shows within about `MAILSERVER_IMAP_POLL_SECONDS`.
  It is a poll, not a push, because the database has no push channel in this part.
- QRESYNC reports removed UIDs from `mailsrv_expunged`.
  A client whose saved modification sequence is older than the pruning has to resync in full.
  The pruning runs when the owner or the worker calls `imap_changes.prune_history`.

## Sieve

- A script is read and checked when it is saved (PUTSCRIPT and CHECKSCRIPT).
  A script that does not check is not kept, and the reply gives the line and the reason.
- Only one script per account is active, and delivery runs only that one.
  A script with no active one delivers as before.
- An action that cancels the implicit keep (`fileinto` without `:copy`, `redirect` without `:copy`, `discard`, `reject`) leaves the message out of INBOX.
- `reject` and `ereject` refuse the recipient with the text of the script.
- A script with no loops always ends, and its length is bounded by `MAILSERVER_SIEVE_MAX_SCRIPT_BYTES`.
- `:matches` is a glob (`*` and `?`), not a regular expression.
  So a pattern cannot make the match take a very long time.

## Searching and reading (plain words)

- A SEARCH on text (HEADER, FROM, SUBJECT, BODY, TEXT) compares the bytes of the message, case folded.
  It does not decode MIME parts or encoded words (RFC 2047).
  So a word in a base64 part, or in an encoded header, is not found.
- ENVELOPE sends the header values as they are stored, with encoded words still encoded.
- BODYSTRUCTURE reads the parts with their boundaries, and does not join RFC 2231 parameter continuations.

## Owner's command line

    python -m app.mailserver domain add example.com
    python -m app.mailserver domain records example.com
    python -m app.mailserver account add me@example.com --password-stdin
    python -m app.mailserver account quota me@example.com 2G
    python -m app.mailserver account disable me@example.com
    python -m app.mailserver alias add info@example.com me@example.com
    python -m app.mailserver app-password add me@example.com "Phone mail"
    python -m app.mailserver app-password revoke me@example.com <id>

- A password is read without echo, or from stdin with `--password-stdin`.
- An app password is printed once, and only its hash is kept.
- A removal needs `--yes`.
- `domain add` needs `MAILSERVER_KEY_SECRET`, because it makes the DKIM key.
- The exit code is 0 for success, 1 for a refused action, and 2 for a bad command line.

## Not confirmed

- The ManageSieve sync literal `{n}`: the server reads it, but it sends no continuation line. Not confirmed against the RFC text or a client. Check this in the live run.
- The Sieve `:matches` on a header with a folded value: the value is unfolded and its spaces collapsed. Not confirmed for every client.
- The IMAP `LIST` with `RETURN (STATUS ...)` and its item order: follows RFC 5819 as read from memory. Not confirmed against the text.
- The QUOTA numbers: KiB rounded up for both used and limit. Not confirmed with a client that shows them.
- The timestamps compared in `mailsrv_expunged` and in the locks use timezone-aware values, as the storage does. Not confirmed against the column types in the live database.
- Performance: FETCH and SEARCH load every message of the folder, raw bytes included. Not measured on a large folder.
