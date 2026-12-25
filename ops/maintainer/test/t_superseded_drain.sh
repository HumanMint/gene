# shellcheck shell=bash
# A batch stops during its drain, nobody closes it, and the next day another Gene ships. Its old pair is gone, but it
# switched nothing: resume-old still closes it, at the live release, and cleanup accepts it.
export MOCK_OLD_F=F
. "$(dirname "$0")/common.sh"
owner_sets resume  # so the drain makes its own pause
newer=$G
at_batch() { G=$1 ST=$BATCH_ROOT/staging/batch-$1-$F; JOURNAL=$ST/journal; }
at_batch "$(git -C "$REPO" rev-parse HEAD~1)"; stopped=$G
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
job_in_flight job-t building
run 1 drain 1
job_fails job-t
next_day
at_batch "$newer"; release
at_batch "$stopped"
run 0 resume-old 1
journal_has resumed_old
run 0 cleanup 0
at_batch "$newer"; expect new
finish
