# shellcheck shell=bash
# rehearse makes every call Red makes, on a copy of the live database, on the Fri that will be live and on the one a rollback
# returns to. A Fri that lacks one of the routes stops the release before anything live changes, in a Gene-only release too.
export MOCK_W5=1 MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~1) BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
NEW_G=$G G=$OLD_G ST=$BATCH_ROOT/staging/batch-$OLD_G-$F JOURNAL=$BATCH_ROOT/staging/batch-$OLD_G-$F/journal  # the cutover keeps Gene
release; run 0 cleanup 0; OLD_F=$F
stops() {  # fri fri-that-lacks-it: a batch of the new Gene and this Fri stops at rehearse, and goes on once the route is back
  G=$NEW_G F=$1 ST=$BATCH_ROOT/staging/batch-$NEW_G-$1 JOURNAL=$BATCH_ROOT/staging/batch-$NEW_G-$1/journal; next_day
  run 0 baseline 0; upload; run 0 stage 0
  MOCK_FRI_NO_POLL=fri-runtime:$2 run 1 rehearse 1
  output_has 'this Fri does not answer calls Red makes: /runtime/controls/poll'
  journal_lacks rehearsed; [[ ! -e $ST/dbtest ]] || fail 'the copy of the live database was left behind'
  run 0 drain 0; run 1 gene 1; output_has "phase needs 'rehearsed' first"
  host_is "$OLD_G" "$OLD_F"
  run 0 rehearse 0; journal_has rehearsed; run 0 resume-old 0
}
stops "$OLD_F" "$OLD_F"                               # Gene only: Fri stays
SECOND_F=1111111111111111111111111111111111111111
stops "$SECOND_F" "$SECOND_F"                         # the new Fri lacks it
THIRD_F=2222222222222222222222222222222222222222
stops "$THIRD_F" "$OLD_F"                             # only the Fri a rollback returns to lacks it
finish
