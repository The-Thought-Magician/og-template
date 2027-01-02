# Backups

Every night, the database and the files of this machine are copied into one encrypted file each, and kept on this machine.
A copy is not a backup until a restore of it has been checked, so the check runs every Sunday too.
Nothing here has been run yet.

## What is copied

- `og-db-<time>.dump.age`: the database, in Postgres's custom format, made with `pg_dump`.
- `og-files-<time>.tar.age`: everything RustFS holds, from its Docker volume, made while RustFS is stopped.
- A `.sha256` file next to each copy, checked before any copy is read.
- Copies older than `BACKUP_KEEP_DAYS` (14 by default) are removed, and only files whose names start with `og-` are removed.

The copies are not copies of Vercel, Cloudflare, the logs or the repository.
The repository is in git, and the settings on Vercel and Cloudflare must be written down by the owner.

## Keys

- Make the key pair once, on the machine you trust most: `age-keygen -o key.txt`.
- Put the public key (the line `age1...`) in `deploy/backup/.env` as `BACKUP_AGE_RECIPIENT`.
  This key is enough to save a copy.
- The private key (`key.txt`) opens the copies, so it must be kept apart from them.
  This is the owner's choice, and there are two options:
  - Keep `key.txt` off this machine, for example in a password manager, and leave `BACKUP_AGE_IDENTITY` empty here.
    Then the Sunday check fails, and `check` is run by hand on a machine that has the file.
  - Keep `key.txt` here and set `BACKUP_AGE_IDENTITY`.
    The Sunday check then works, and anyone who gets this disk and the copies can open them.

## Settings

Copy `deploy/backup/env.example` to `deploy/backup/.env`, which git ignores, and fill it in.
The database settings are the libpq ones (`PGHOST`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`).
`BACKUP_DIR` must be outside the repository, in a folder that no sync tool watches.
Set `BACKUP_FILES=no` on a machine without RustFS.

## Timers

```sh
mkdir -p ~/.config/systemd/user && cp ~/api-to-ui/deploy/backup/og-backup*.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now og-backup.timer og-backup-check.timer
sudo loginctl enable-linger "$USER"
```

The save runs at 03:30 and the check runs on Sundays at 05:00, in this machine's time zone.

## Check a copy by hand

```sh
deploy/backup/backup.sh check
```

The check restores the newest database copy into a database named `og_restore_check`, counts its tables, confirms it has a migration version, and drops that database.
It then decrypts the newest files copy and counts its entries, without writing them anywhere.
The role needs the right to create databases, and it needs the identity file.

## Restore

A restore replaces data, so it needs `--yes`, and the app must be stopped first.

```sh
deploy/backup/backup.sh restore-db ~/og-backups/og-db-<time>.dump.age --yes
deploy/backup/backup.sh restore-files ~/og-backups/og-files-<time>.tar.age --yes
```

Run `check` before a restore, so that the copy is known to open.

## Not covered, and not confirmed

- A copy is on the same machine as the data, so a fire or a stolen disk takes both.
  Copy `BACKUP_DIR` elsewhere by hand, still encrypted, if the owner wants that.
- `pg_dump` must be of the same major version as the server, or newer (this is the Postgres rule, not checked here).
- `restore-files` empties the RustFS volume before it unpacks, so a wrong copy loses the current files.
- The RustFS image must have `tar` and `sh`, which the current image was assumed to have and which was not checked.
- The exact messages and the timing of the scripts on a real machine are not known.
- The Sunday check reads the identity file, so it fails on a machine that does not hold that file.
