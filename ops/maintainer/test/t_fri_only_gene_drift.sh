# shellcheck shell=bash
# A Fri-only release, then Gene moves to H: settings and release.env name it, while the images, worker pin and
# source stay at G. rollback-fri refuses with Fri untouched and both still running.
export MOCK_OLD_G=G
. "$(dirname "$0")/common.sh"
DB=$BATCH_ROOT/data/controller/gene.sqlite3
H=$(printf 'c%.0s' {1..40})
release
expect new
fri_before=$(cd "$MOCK" && sha256sum docker.json srv/fri/release.env srv/fri/release.json)  # docker.json: Fri and Red as they run
# H deployed before the rollback.
as_owner "$GENE_PY" -c '
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("UPDATE settings SET value=? WHERE key=\"previous_sha\"", (sys.argv[2],))
    db.execute("UPDATE settings SET value=? WHERE key=\"active_sha\"", (sys.argv[3],))' "$DB" "$G" "$H"
sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$H/" "$BATCH_ROOT/release.env"
run 1 rollback-fri 2
output_has 'Gene is no longer'; output_has 'FAIL: nothing was changed$'
[[ $fri_before == "$(cd "$MOCK" && sha256sum docker.json srv/fri/release.env srv/fri/release.json)" ]] || fail 'Fri was changed'
journal_lacks intent:rollback; journal_lacks intent:fri_restore
finish
