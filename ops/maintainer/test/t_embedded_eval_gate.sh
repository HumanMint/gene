# shellcheck shell=bash
# A Fri release: resume needs the latest eval decision
# (passing evals, or accept-evals) and a verify-off after it.
export MOCK_OLD_G=G MOCK_OLD_F=F
. "$(dirname "$0")/common.sh"
F=1111111111111111111111111111111111111111; ST=$BATCH_ROOT/staging/batch-$G-$F; JOURNAL=$ST/journal
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri; do run 0 "$phase" 0; done
journal_has fri_switched
# Nothing is decided yet: neither closing phase runs.
run 1 verify-off 0; output_has 'the last eval decision is missing'
run 1 resume 0; output_has 'verify-off must follow the latest eval decision'
# Failed evals, not accepted.
MOCK_EVAL_FAIL=sass run 1 evals 0
journal_lacks evaluated; run 1 verify-off 0; run 1 resume 0
# Fri's own trigger skips them only when Fri stays: this release changes it.
BATCH_TRIGGER=fri-fix MOCK_EVAL_FAIL=sass run 1 evals 0; journal_lacks evaluated
# Accepted, but resume still waits for a verify-off that came after the decision.
EVALS_ACCEPTED='synthetic accepted failure' run 0 accept-evals 0
journal_has evaluated; run 1 resume 0; output_has 'verify-off must follow the latest eval decision'
run 0 verify-off 0
# A new decision (passing evals this time) invalidates that verify-off.
run 0 evals 0; journal_has evaluated; run 1 resume 0; output_has 'verify-off must follow the latest eval decision'
run 0 verify-off 0
# A failed rerun cancels the earlier pass and its verify-off.
MOCK_EVAL_FAIL=sass run 1 evals 0; run 1 verify-off 0; run 1 resume 0
# Accepting the failed rerun does not bring that verify-off back.
EVALS_ACCEPTED='synthetic accepted failure' run 0 accept-evals 0; run 1 resume 0
# Fri's look backs are rows in the reply-check table: they alone pass, one real reply check doesn't.
runs_sql() {  # SQL: on the live DB, as its owner
  as_owner "$GENE_PY" -c 'import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db: db.execute(sys.argv[2])' "$BATCH_ROOT/data/controller/gene.sqlite3" "$1"
}
add_run() {  # id model: a finished run, as Fri writes one
  runs_sql "INSERT INTO fri_reply_check_runs VALUES ('$1', strftime('%s','now'), 1, 0, 'completed', '$2', '')"
}
add_run first 'look back'; add_run second 'look back'; run 0 verify-off 0
add_run real synthetic-model; run 1 verify-off 0; output_has 'reply checks are not off'
runs_sql "DELETE FROM fri_reply_check_runs WHERE id='real'"
run 0 verify-off 0; run 0 resume 0; run 0 cleanup 0
journal_has resumed; units down
finish
