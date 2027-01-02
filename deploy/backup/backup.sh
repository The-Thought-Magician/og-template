#!/usr/bin/env bash
# Encrypted copies of this machine's database and files, kept on this machine. See docs/deploy/backup.md.
#
#   backup.sh save                    copy the database and the files into BACKUP_DIR
#   backup.sh check                   restore the newest database copy into a scratch database, count, drop it;
#                                     then list the newest files copy without writing it out
#   backup.sh restore-db FILE --yes   put a database copy back; this REPLACES the database
#   backup.sh restore-files FILE --yes  put a files copy back; this REPLACES what RustFS holds
#
# Settings come from deploy/backup/.env (git ignores it), see deploy/backup/env.example.
# Keys: save needs BACKUP_AGE_RECIPIENT (a public key). check and restore need BACKUP_AGE_IDENTITY
# (the private key file). Keep the private key off this machine, or a stolen disk opens the copies.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
if [ -f "$here/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$here/.env"
  set +a
fi

BACKUP_DIR=${BACKUP_DIR:-$HOME/og-backups}
BACKUP_KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}
BACKUP_FILES=${BACKUP_FILES:-yes}
storage="$here/../storage"
scratch_db=og_restore_check

die() {
  echo "backup: $*" >&2
  exit 1
}

need() {
  command -v "$1" >/dev/null 2>&1 || die "$1 is not installed"
}

# A copy is only as good as its name: the files this script writes all start with og-.
newest() {
  local found
  found=$(find "$BACKUP_DIR" -maxdepth 1 -type f -name "og-$1-*.age" 2>/dev/null | sort | tail -n 1)
  [ -n "$found" ] || die "no $1 copy in $BACKUP_DIR"
  printf '%s\n' "$found"
}

# Checks the copy against the sum written when it was saved, before anything reads it.
verify() {
  [ -f "$1.sha256" ] || die "$1 has no .sha256 file, so it cannot be trusted"
  (cd "$(dirname "$1")" && sha256sum -c --status "$(basename "$1").sha256") || die "$1 does not match its checksum"
}

decrypt() {
  [ -n "${BACKUP_AGE_IDENTITY:-}" ] || die "set BACKUP_AGE_IDENTITY to the private key file"
  age -d -i "$BACKUP_AGE_IDENTITY" "$1"
}

seal() {
  # Writes to .part first, then renames, so a copy that stopped half way never looks finished.
  local out=$1
  age -r "$BACKUP_AGE_RECIPIENT" >"$out.part"
  mv "$out.part" "$out"
  (cd "$(dirname "$out")" && sha256sum "$(basename "$out")" >"$(basename "$out").sha256")
}

project_volume() {
  local json
  json=$(cd "$storage" && docker compose config --format json) || die "cannot read deploy/storage/compose.yaml"
  printf '%s' "$json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"]["data"]["name"])'
}

save_db() {
  need pg_dump
  need age
  [ -n "${BACKUP_AGE_RECIPIENT:-}" ] || die "set BACKUP_AGE_RECIPIENT to a public key"
  : "${PGDATABASE:?set PGDATABASE in deploy/backup/.env}"
  local out="$BACKUP_DIR/og-db-$(date -u +%Y%m%dT%H%M%SZ).dump.age"
  # The password comes from PGPASSWORD in .env, never from the command line.
  pg_dump --format=custom --no-owner --no-privileges | seal "$out"
  echo "Saved $out"
}

save_files() {
  need docker
  need age
  [ -n "${BACKUP_AGE_RECIPIENT:-}" ] || die "set BACKUP_AGE_RECIPIENT to a public key"
  local volume image out
  volume=$(project_volume)
  image=$(cd "$storage" && docker compose config --images)
  # Docker would make a missing volume on the spot, and a copy of it would be empty.
  docker volume inspect "$volume" >/dev/null 2>&1 || die "no RustFS volume $volume; set BACKUP_FILES=no if this machine has no files"
  out="$BACKUP_DIR/og-files-$(date -u +%Y%m%dT%H%M%SZ).tar.age"
  # RustFS stops while the copy runs, so it is whole. It starts again when the copy ends, even if it fails.
  (cd "$storage" && docker compose stop rustfs)
  trap '(cd "$storage" && docker compose start rustfs)' EXIT
  docker run --rm --network none -v "$volume:/data:ro" --entrypoint sh "$image" -c 'tar cf - -C /data .' | seal "$out"
  echo "Saved $out"
}

save() {
  umask 077
  mkdir -p -m 700 "$BACKUP_DIR"
  save_db
  if [ "$BACKUP_FILES" = yes ]; then save_files; fi
  # Removes only our own copies that are older than the keep period.
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'og-*.age*' -mtime +"$BACKUP_KEEP_DAYS" -delete
}

check() {
  need pg_restore
  need psql
  need age
  local db_copy files_copy
  db_copy=$(newest db)
  verify "$db_copy"
  [ "$(psql -d postgres -At -c "select 1 from pg_database where datname = '$scratch_db'")" != 1 ] || psql -d postgres -v ON_ERROR_STOP=1 -q -c "drop database $scratch_db"
  psql -d postgres -v ON_ERROR_STOP=1 -q -c "create database $scratch_db"
  trap 'psql -d postgres -q -c "drop database if exists $scratch_db"' EXIT
  decrypt "$db_copy" | pg_restore --no-owner --no-privileges --exit-on-error -d "$scratch_db"
  local tables
  tables=$(psql -d "$scratch_db" -At -c "select count(*) from information_schema.tables where table_schema = 'public'")
  psql -d "$scratch_db" -At -c "select version_num from alembic_version" >/dev/null || die "the copy has no migration version"
  [ "$tables" -gt 0 ] || die "the copy has no tables"
  echo "Database copy restores: $tables tables in $db_copy"
  if [ "$BACKUP_FILES" = yes ]; then
    files_copy=$(newest files)
    verify "$files_copy"
    # Lists every entry and writes nothing, so a damaged copy shows up here.
    local entries
    entries=$(decrypt "$files_copy" | tar tf - | wc -l)
    echo "Files copy reads: $entries entries in $files_copy"
  fi
}

# Takes the third argument of the command, the one that must say --yes.
require_yes() {
  [ "${1:-}" = --yes ] || die "this replaces data; run it again with --yes after the check"
}

restore_db() {
  need pg_restore
  need age
  : "${PGDATABASE:?set PGDATABASE in deploy/backup/.env}"
  verify "$1"
  decrypt "$1" | pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error -d "$PGDATABASE"
  echo "Restored the database from $1"
}

restore_files() {
  need docker
  need age
  verify "$1"
  local volume image
  volume=$(project_volume)
  image=$(cd "$storage" && docker compose config --images)
  (cd "$storage" && docker compose stop rustfs)
  trap '(cd "$storage" && docker compose start rustfs)' EXIT
  decrypt "$1" | docker run --rm -i --network none -v "$volume:/data" --entrypoint sh "$image" \
    -c 'find /data -mindepth 1 -delete && tar xf - -C /data'
  echo "Restored the files from $1"
}

case "${1:-}" in
  save) save ;;
  check) check ;;
  restore-db)
    [ $# -eq 3 ] || die "usage: backup.sh restore-db FILE --yes"
    require_yes "$3"
    restore_db "$2"
    ;;
  restore-files)
    [ $# -eq 3 ] || die "usage: backup.sh restore-files FILE --yes"
    require_yes "$3"
    restore_files "$2"
    ;;
  *)
    die "usage: backup.sh save | check | restore-db FILE --yes | restore-files FILE --yes"
    ;;
esac
