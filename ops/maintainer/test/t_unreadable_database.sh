# shellcheck shell=bash
# baseline can't read the controller's database: it's missing, not a database, or without its tables. It has the lock by
# then, and stops. It leaves the lock free, nothing paused or changed, and at most an empty staging dir, which holds up
# neither the same batch nor another one, nor cleanup.
. "$(dirname "$0")/common.sh"
DATA=$BATCH_ROOT/data/controller
snapshot() {  # all but the caches and the two heartbeats, which go on
  (cd "$MOCK" && find docker.json units enabled srv -type f ! -path '*/__pycache__/*' ! -name '*-health.json' ! -name production-actions.jsonl ! -name batch-release.lock -exec sha256sum {} + | sort -k 2)
}
unreadable() {  # name: baseline stops on the database as it is now
  local before; before=$(snapshot)
  run 1 baseline 3
  flock -n "$BATCH_ROOT/batch-release.lock" true || fail "$1: the lock is still held"
  diff <(echo "$before") <(snapshot) || fail "$1: baseline changed the host"
  ! grep -Eq '^(stop|start|compose) ' "$MOCK/docker.log" 2>/dev/null || fail "$1: baseline touched a container"
  [[ ! -e $ST || -z $(ls -A "$ST") ]] || fail "$1: baseline left something in staging"
}
paused=$(setting paused)
as_owner "$GENE_PY" -c 'import sqlite3, sys; sqlite3.connect(sys.argv[1]).execute("PRAGMA wal_checkpoint(TRUNCATE)")' "$DATA/gene.sqlite3"
mkdir "$MOCK/kept"; mv "$DATA"/gene.sqlite3* "$MOCK/kept/"
first=$ST
for attempt in '' 2; do  # the batch itself, then another one
  export BATCH_ATTEMPT=$attempt; ST=$first${attempt:+-$attempt}
  unreadable missing
  as_owner bash -c 'printf "not a database, but long enough to be read as one %.0s" {1..20} > "$1"' _ "$DATA/gene.sqlite3"
  unreadable 'not a database'
  rm "$DATA/gene.sqlite3"; as_owner "$GENE_PY" -c 'import sqlite3, sys; sqlite3.connect(sys.argv[1]).execute("CREATE TABLE settings (key TEXT, value TEXT)")' "$DATA/gene.sqlite3"
  unreadable 'without its tables'
  rm "$DATA"/gene.sqlite3*
done
cp -p "$MOCK"/kept/gene.sqlite3* "$DATA/"
[[ $(setting paused) == "$paused" ]] || fail 'the pause setting changed'
export BATCH_ATTEMPT=''; ST=$first
release; expect new
run 0 cleanup 0
finish
