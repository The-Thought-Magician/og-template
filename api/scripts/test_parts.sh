#!/bin/bash
# The full test suite in 3 parts at once, each with its own database, then the coverage of all
# three together, which must be 100%. Used by CI.
# TEST_DATABASE_URL is a Postgres address whose user may create databases; its database name is
# replaced by test_1, test_2 and test_3. Run it from api/.
set -euo pipefail
base=${TEST_DATABASE_URL%/*}
admin=${base/+psycopg/}/postgres
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Files go to the lightest part so far, biggest first. The live tests need real accounts.
python3 -I - > "$work/list" <<'P'
import pathlib

parts = [[0.0, []] for _ in range(3)]
files = [p for p in pathlib.Path("tests").rglob("test_*.py") if "live" not in p.parts]
for path in sorted(files, key=lambda p: (-p.stat().st_size, str(p))):
    part = min(parts, key=lambda x: x[0])
    part[0] += path.stat().st_size * (0.3 if "platforms" in path.parts else 1)
    part[1].append(str(path))
for _, names in parts:
    print(" ".join(names))
P

pids=()
for i in 1 2 3; do
  # A test database may lose its last writes in a crash, so a commit does not wait for the disk.
  psql -q "$admin" -c "CREATE DATABASE test_$i" -c "ALTER DATABASE test_$i SET synchronous_commit = off"
  read -ra files < <(sed -n "${i}p" "$work/list")
  COVERAGE_FILE=$work/.coverage.$i TEST_DATABASE_URL=$base/test_$i \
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
uv run coverage combine -q --data-file="$work/.coverage" "$work"/.coverage.[123]
uv run coverage report --data-file="$work/.coverage" --fail-under=100 --skip-covered --show-missing || bad=1
exit "$bad"
