# shellcheck shell=bash
# A batch stops during its drain and nobody closes it. The next day another batch can't drain: it names the one that holds
# coding and leaves no trace. Once resume-old has closed that one, it goes on. A drained batch holds up the live release's
# rollback the same way, before the rollback journals anything, so that both can still finish.
export MOCK_OLD_F=F
. "$(dirname "$0")/common.sh"
newer=$G live_fri=$F
at_batch() { G=$1 F=$2 ST=$BATCH_ROOT/staging/batch-$1-$2; JOURNAL=$ST/journal; }
held_up() {  # phase holder: it refuses, names the holder and journals nothing
  local before; before=$(cat "$JOURNAL")
  run 1 "$1" 1; output_has "coding is held by another batch, batch-$2"
  [[ $(cat "$JOURNAL") == "$before" ]] || fail "the refused $1 changed its journal"
  hold_is "batch-$2"
}
at_batch "$(git -C "$REPO" rev-parse HEAD~1)" "$live_fri"; stopped=$G
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
job_in_flight job-t building
run 1 drain 1
job_fails job-t
next_day
at_batch "$newer" "$live_fri"
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
held_up drain "$stopped-$live_fri"
at_batch "$stopped" "$live_fri"
run 0 resume-old 1
journal_has resumed_old; hold_is ''
at_batch "$newer" "$live_fri"
for phase in drain gene fri evals verify-off resume; do run 0 "$phase" 0; done
expect new
at_batch "$stopped" "$live_fri"; run 0 cleanup 0

next_fri=1111111111111111111111111111111111111111
at_batch "$newer" "$next_fri"; run 0 baseline 0; OLD_G=$newer upload
for phase in stage rehearse drain; do run 0 "$phase" 0; done
at_batch "$newer" "$live_fri"; held_up rollback-gene "$newer-$next_fri"
at_batch "$newer" "$next_fri"; run 0 resume-old 0; hold_is ''
at_batch "$newer" "$live_fri"; run 0 rollback-gene 0; hold_is "${ST##*/}"; run 0 resume-old 0
expect old; hold_is ''
finish
