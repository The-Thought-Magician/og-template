#!/bin/sh
# Copy everything RustFS holds into one file:  backup.sh /path/to/storage.tar.gz
# Put it back:                                backup.sh --restore /path/to/storage.tar.gz
# It is not encrypted, so it is not for copies that leave the machine. Use deploy/backup/backup.sh
# for those (see docs/deploy/backup.md).
# RustFS is stopped meanwhile, so the copy is whole. The file holds users' files and the
# access keys: protect it. Restoring replaces everything RustFS holds.
set -eu
restore=
if [ "${1:-}" = --restore ]; then
  restore=yes
  shift
fi
[ $# -eq 1 ] || { echo "usage: backup.sh [--restore] <file.tar.gz>" >&2; exit 2; }
file=$(realpath -m "$1")
cd "$(dirname "$0")"
image=$(docker compose config --images)
volume=$(docker compose config --format json |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"]["data"]["name"])')

# Docker would make a missing volume on the spot, and the backup of it would be empty.
[ -n "$(docker compose ps -aq rustfs)" ] && docker volume inspect "$volume" >/dev/null || {
  echo "No RustFS of this project. Start it, or set COMPOSE_PROJECT_NAME to its project." >&2
  exit 1
}

inside() {
  docker run --rm -i --network none -v "$volume:/data" --entrypoint sh "$image" -c "$1"
}

# A full check before anything is stopped or removed.
[ -z "$restore" ] || gzip -t "$file"
docker compose stop rustfs
trap 'docker compose start rustfs' EXIT
if [ -n "$restore" ]; then
  gzip -dc "$file" | inside 'find /data -mindepth 1 -delete && tar xf - -C /data'
  echo "Restored from $file"
else
  umask 077
  inside 'tar cf - -C /data .' | gzip >"$file.part"
  gzip -t "$file.part"
  mv "$file.part" "$file"
  echo "Saved to $file"
fi
