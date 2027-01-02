#!/bin/bash
# The test suite in 3 processes at once, each with its own database.
#   scripts/test_parts.sh          all tests, then their coverage together, which must be 100%
#   scripts/test_parts.sh 2 6      the second sixth of the tests; its coverage data goes to
#                                  coverage-parts/, and "scripts/test_parts.sh report" joins them
# Used by CI, which runs each sixth on its own machine.
# TEST_DATABASE_URL is a Postgres address whose user may create databases; its database name is
# replaced by test_1, test_2 and test_3. Run it from api/.
set -euo pipefail
report() {
  uv run coverage combine -q --data-file="$1/.coverage" "$1"/part.*
  uv run coverage report --data-file="$1/.coverage" --fail-under=100 --skip-covered --show-missing
}
if [ "${1:-}" = report ]; then
  report coverage-parts
  exit
fi
shard=${1:-1}
shards=${2:-1}
base=${TEST_DATABASE_URL%/*}
admin=${base/+psycopg/}/postgres
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
data=$work
if [ "$shards" != 1 ]; then
  data=coverage-parts
  mkdir -p "$data"
fi

# Files go to the lightest part so far, biggest first. The live tests need real accounts. A test of
# the main app costs more than one of the cloud services, whose files are long tables of cases.
python3 -I - "$shard" "$shards" > "$work/list" <<'P'
import pathlib
import sys

shard, shards = int(sys.argv[1]), int(sys.argv[2])


def cost(path: pathlib.Path) -> float:
    folder = path.parts[1]
    return path.stat().st_size * {"cloud": 1, "mailserver": 1, "platforms": 0.5}.get(folder, 4)


parts = [[0.0, []] for _ in range(3 * shards)]
files = [p for p in pathlib.Path("tests").rglob("test_*.py") if "live" not in p.parts]
for path in sorted(files, key=lambda p: (-cost(p), str(p))):
    part = min(parts, key=lambda x: x[0])
    part[0] += cost(path)
    part[1].append(str(path))
for _, names in parts[shard - 1 :: shards]:
    print(" ".join(names))
P

pids=()
for i in 1 2 3; do
  # A test database may lose its last writes in a crash, so a commit does not wait for the disk.
  psql -q "$admin" -c "CREATE DATABASE test_$i" -c "ALTER DATABASE test_$i SET synchronous_commit = off"
  read -ra files < <(sed -n "${i}p" "$work/list")
  COVERAGE_FILE=$data/part.$shard.$i TEST_DATABASE_URL=$base/test_$i \
    uv run pytest -q --cov --cov-fail-under=0 --cov-report= --basetemp="$work/tmp$i" \
    "${files[@]}" > "$work/out$i" 2>&1 &
  pids+=($!)
done
bad=0
for i in 1 2 3; do
  wait "${pids[$((i - 1))]}" || bad=1
  echo "== part $i"
  cat "$work/out$i"
done
# The coverage is shown after a failed test too, so that one run says everything.
if [ "$shards" = 1 ]; then
  report "$work" || bad=1
fi
exit "$bad"
