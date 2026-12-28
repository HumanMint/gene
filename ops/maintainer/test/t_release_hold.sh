# shellcheck shell=bash
# The owner has coding on, and the live Fri has no release_hold setting. The batch holds coding under its own name from
# drain until resume, and from a rollback until resume-old. The owner's switch stays as they set it, also when they turn it
# off and on during the batch. A resume killed just before or after it frees coding is finished by a repeat.
. "$(dirname "$0")/common.sh"
owner_sets resume
batch=${ST##*/}
is() {  # true|false hold: the owner's switch (paused) and the batch's hold
  [[ $(setting paused) == "$1" ]] || fail "the owner's switch is not paused=$1"
  hold_is "$2"
}
[[ $(as_owner "$GENE_PY" -c 'import sqlite3, sys
print(sqlite3.connect(sys.argv[1]).execute("SELECT count(*) FROM settings WHERE key=\"release_hold\"").fetchone()[0])' \
  "$BATCH_ROOT/data/controller/gene.sqlite3") == 0 ]] || fail 'the live Fri already has the setting; the test needs one that has not'
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0; is false ''
run 0 drain 0; is false "$batch"
run 0 gene 0; is false "$batch"
owner_sets pause
run 0 fri 0; is true "$batch"  # the new Fri started on it
owner_sets resume
run 0 evals 0; run 0 verify-off 0; is false "$batch"
MOCK_KILL_HOLD='before free' run 137 resume 0; closed_as resumed; is false "$batch"
MOCK_KILL_HOLD='after free' run 137 resume 0; closed_as resumed; is false ''
run 0 resume 0; closed_as resumed; is false ''; expect new false
run 0 rollback-gene 0; is false "$batch"
run 0 resume-old 0; is false ''; expect old false
finish
