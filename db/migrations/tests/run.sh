#!/bin/sh
# Applies every migration to a new database, then runs the SQL tests. Run it inside a throwaway
# pgvector/pgvector:pg16 container (commands: docs/architecture.md). Stops at the first failure.
set -eu
dir=$(cd "$(dirname "$0")/.." && pwd)
export PGUSER="${PGUSER:-postgres}" PGOPTIONS="-c client_min_messages=warning"
db=mm_migration_test
run() { psql -X -q -v ON_ERROR_STOP=1 -d "$db" "$@"; }

dropdb --if-exists "$db"
createdb "$db"
for f in "$dir"/[0-9]*.sql; do
  run -1 -f "$f" >/dev/null || { echo "FAIL $(basename "$f")"; exit 1; }
  echo "applied $(basename "$f")"
done
for f in "$dir"/tests/[0-9]*.sql; do
  run -f "$f" >/dev/null || { echo "FAIL $(basename "$f")"; exit 1; }
  echo "ok $(basename "$f")"
done

# Two sessions claim at the same time: they must get different jobs, without waiting.
run -c "SELECT enqueue_job('scan_library', 'synthetic:' || i) FROM generate_series(1, 2) i" >/dev/null
out=$(mktemp)
run -At -c "BEGIN" -c "SELECT id FROM claim_jobs('nas', '{scan_library}', 1)" -c "SELECT pg_sleep(3)" -c "COMMIT" >"$out" &
sleep 1
second=$(PGOPTIONS="-c statement_timeout=1500" run -At -c "SELECT id FROM claim_jobs('nas', '{scan_library}', 1)")
wait $!
first=$(head -n 1 "$out")
rm -f "$out"
if [ -z "$first" ] || [ -z "$second" ] || [ "$first" = "$second" ]; then
  echo "FAIL concurrent claim: first='$first' second='$second'"; exit 1
fi
echo "ok concurrent claim"
dropdb "$db"
echo "ALL PASSED"
