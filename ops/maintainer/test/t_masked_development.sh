# shellcheck shell=bash
# A release, its resume, a repeat, a rollback and resume-old never start the masked worker and deployer, and resume
# refuses unless both are masked and stopped. The owner turned coding off before the batch: it is still off, by their
# hand alone, after the release and after the rollback.
. "$(dirname "$0")/common.sh"
owners_pause() {  # the only pause or resume the controller has recorded is the owner's, and nothing else holds coding
  [[ $(setting paused) == true ]] || fail 'coding is on'
  hold_is ''
  [[ $(as_owner "$GENE_PY" -c 'import sqlite3, sys
print(sqlite3.connect(sys.argv[1]).execute("SELECT group_concat(actor||action) FROM audit WHERE action IN (\"pause\",\"resume\")").fetchone()[0])' \
    "$BATCH_ROOT/data/controller/gene.sqlite3") == 555pause ]] || fail "the owner's pause is not the latest"
}
owner_sets pause
prep; for phase in gene fri evals verify-off; do run 0 "$phase" 0; done
units_refused resume
run 0 resume 0
expect new; owners_pause
run 0 resume 0
units_refused resume
expect new; owners_pause
run 0 rollback-gene 0
units_refused resume-old
run 0 resume-old 0
expect old; owners_pause
! grep -q '^start' "$MOCK/systemctl.log" || fail 'a development unit was started'
finish
