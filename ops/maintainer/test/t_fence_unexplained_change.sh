# shellcheck shell=bash
# gene #121 round 1: a change during rollback-gene's fence that no deployment explains, release.env naming another
# runtime image under the same Gene, keeps the fence for the operator to reconcile. With the image put back, a
# repeated rollback-gene finishes the rollback, at any hour.
. "$(dirname "$0")/common.sh"
DB=$BATCH_ROOT/data/controller/gene.sqlite3
H=$(printf 'e%.0s' {1..40})
release
fenced() {  # the rollback stopped with development fenced and nothing resumed as it is
  units down
  [[ $(setting paused) == true ]] || fail 'development is not paused'
  journal_lacks intent:abort
}
# A deployment in flight fails, and release.env is left naming another runtime image under the same Gene.
deployment_in_flight job-1 "$H" "$G"
on_sleep <<X
as_owner "$GENE_PY" -c '
import sqlite3
with sqlite3.connect("$DB") as db:
    db.execute("UPDATE jobs SET state=\\"failed\\" WHERE id=\\"job-1\\"")
    db.execute("UPDATE deployments SET state=\\"failed\\" WHERE job_id=\\"job-1\\"")'
sed -i "s/^GENE_RUNTIME_IMAGE=.*/GENE_RUNTIME_IMAGE=gene-runtime:$OLD_G/" "$BATCH_ROOT/release.env"
X
run 1 rollback-gene 3
[[ -e $MOCK/on-sleep.ran ]] || fail 'the deployment never finished during the fence'
output_has 'outside the recorded old/new pair (release.env); reconcile by hand'
fenced
at 2026-10-28T08:00:00-07:00
sed -i "s/^GENE_RUNTIME_IMAGE=.*/GENE_RUNTIME_IMAGE=gene-runtime:$G/" "$BATCH_ROOT/release.env"
run 0 rollback-gene 2
expect old
run 0 resume-old 1
expect old
finish
