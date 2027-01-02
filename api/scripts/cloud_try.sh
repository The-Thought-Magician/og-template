#!/bin/bash
# A throwaway cloud server with its own empty database and keys, for a check with an official client.
#   api/scripts/cloud_try.sh <slot 1-5> start   start it and print its folder
#   api/scripts/cloud_try.sh <slot 1-5> stop    stop it, drop its database, keep extra.env
# Run it from any folder. Its files go to api/.cloud-try/<slot>/ (mode 700, not committed).
# Ports: http 82<slot>1, https 82<slot>2, gRPC 82<slot>3 (no TLS), proxy 82<slot>4, DNS 82<slot>5.
# The database address comes from DATABASE_URL, or else from api/.env. Its user must be allowed to create databases.
# Lines NAME=value in api/.cloud-try/<slot>/extra.env are loaded at start.
# Files: aws.txt, google.json, azure.env, oracle.txt and oci.pem hold keys that may use every name.
# tls.crt is the CA file, and h.txt and s.txt are the server logs.
set -euo pipefail

usage() {
  echo "usage: cloud_try.sh <slot 1-5> start|stop" >&2
  exit 2
}
slot=${1:-}
action=${2:-}
[[ $slot =~ ^[1-5]$ && ($action == start || $action == stop) ]] || usage

api=$(cd "$(dirname "$0")/.." && pwd)
dir=$api/.cloud-try/$slot
db=og_template_try$slot
http=82${slot}1
https=82${slot}2

url=${DATABASE_URL:-}
if [[ -z $url && -f $api/.env ]]; then
  url=$(grep -oP '^DATABASE_URL=\K.*' "$api/.env" | head -n 1 || true)
fi
[[ -n $url ]] || { echo "DATABASE_URL is not set in the environment or in api/.env" >&2; exit 1; }
base=${url%/*}
admin=${base/+psycopg/}/postgres

drop_db() {
  [[ $db == og_template_try$slot ]] || { echo "refusing to drop $db" >&2; exit 1; }
  dropdb --if-exists --force --maintenance-db="$admin" "$db" 2>/dev/null || true
}

stop() {
  local p
  for p in h s; do
    if [[ -f $dir/$p.pid ]]; then
      kill "$(cat "$dir/$p.pid")" 2>/dev/null || true
    fi
  done
  drop_db
  if [[ -d $dir ]]; then
    find "$dir" -mindepth 1 -maxdepth 1 ! -name extra.env -exec rm -rf {} +
  fi
}

if [[ $action == stop ]]; then
  stop
  exit 0
fi

stop
[[ -x $api/.venv/bin/python ]] || { echo "api/.venv is missing: install the API first" >&2; exit 1; }
mkdir -p "$dir"
chmod 700 "$dir"
cd "$api"
export DATABASE_URL=$base/$db TMPDIR=$dir
createdb --maintenance-db="$admin" "$db" || exit 1
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$dir/tls.key" -out "$dir/tls.crt" -days 2 \
  -subj /CN=localhost -addext subjectAltName=DNS:localhost,IP:127.0.0.1 2>/dev/null
CLOUD_SECRET=$(openssl rand -hex 32)
export CLOUD_SECRET
.venv/bin/alembic upgrade head > "$dir/mig.txt" 2>&1 || { tail -n 3 "$dir/mig.txt"; exit 1; }

# Every service is on. CONTAINERS=1 also lets it start real containers, for one check at a time.
while read -r f; do
  export "${f^^}=true"
done < <(grep -rhoE "^    [a-z_]+_(enabled): bool" app/cloud app/config.py | grep -oE "[a-z_]+_enabled" | grep -vE "^(talk|automations|boards|tables|forms|crm|meetings|money|insights|assistant)_" | sort -u)
export DYNAMO_ENABLED=true CLOUD_IDENTITY_ORACLE_ENABLED=true
if [[ ${CONTAINERS:-} == 1 ]]; then
  export CLOUD_RUN_CONTAINERS=true
fi
export CLOUD_GRPC_PORT=82${slot}3 NETWORK_PROXY_PORT=82${slot}4 NETWORK_DNS_PORT=82${slot}5
if [[ -f $dir/extra.env ]]; then
  set -a
  # shellcheck source=/dev/null
  . "$dir/extra.env"
  set +a
fi
key() {
  .venv/bin/python -m app.cloud key add --secrets '' --queues '' --monitor '' --functions '' --registry '' --network '' --sql '' "$@"
}
export CLOUD_PORT=$http
key --cloud amazon --groups '' --mail '' --ai '' --dynamodb '' --identity '' --containers '' > "$dir/aws.txt"
key --cloud google --ai '' --firestore '' --bigtable '' --identity '' --cloudrun '' --vms '' > "$dir/google.json"
psql "${DATABASE_URL/+psycopg/}" -q -c "INSERT INTO users (id, email, plan) VALUES (gen_random_uuid(), 'ai-live@example.test', 'free') ON CONFLICT DO NOTHING;"
key --cloud oracle --groups '' --mail '' --ai '' --ai-user ai-live@example.test --nosql '' --identity '' --containers '' --vms '' > "$dir/oracle.txt"
CLOUD_PUBLIC_URL=https://localhost:$https key --cloud azure --containers '' --vms '' > "$dir/azure.env"
sed -n '/BEGIN/,$p' "$dir/oracle.txt" > "$dir/oci.pem"
chmod 600 "$dir/oci.pem"

setsid .venv/bin/python -m app.cloud > "$dir/h.txt" 2>&1 &
echo $! > "$dir/h.pid"
CLOUD_GRPC_PORT=0 NETWORK_GATEWAYS_ENABLED=false NETWORK_PROXY_PORT=82${slot}6 NETWORK_DNS_PORT=82${slot}7 \
  CLOUD_PORT=$https CLOUD_PUBLIC_URL=https://localhost:$https CLOUD_TLS_CERT=$dir/tls.crt CLOUD_TLS_KEY=$dir/tls.key \
  setsid .venv/bin/python -m app.cloud > "$dir/s.txt" 2>&1 &
echo $! > "$dir/s.pid"

if timeout 20 bash -c "until curl -s -o /dev/null localhost:$http/ && curl -sk -o /dev/null https://localhost:$https/; do read -t 0.3 < <(:) || true; done"; then
  echo "up: $dir (http $http, https $https)"
else
  tail -n 5 "$dir/h.txt"
  exit 1
fi
