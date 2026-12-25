# shellcheck shell=bash
# A steady embedded Fri release (the controller already inside Fri) closes like a cutover: resume needs the latest eval decision
# (passing evals, or accept-evals) and a verify-off after it, in the window and after it.
export MOCK_W5=1 MOCK_OLD_G=G BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done  # the cutover
OLD_F=$F; F=1111111111111111111111111111111111111111; ST=$BATCH_ROOT/staging/batch-$G-$F; JOURNAL=$ST/journal; next_day
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri; do run 0 "$phase" 0; done
journal_has fri_switched
# Nothing is decided yet: neither closing phase runs, inside the window or after it.
run 1 verify-off 0; output_has 'the last eval decision is missing'
run 1 resume 0; output_has 'verify-off must follow the latest eval decision'
read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F)
at "${day}T07:35:00-07:00"; run 4 verify-off 0; run 4 resume 0
at "${day}T04:05:00-07:00"
# Failed evals, not accepted.
MOCK_EVAL_FAIL=sass run 1 evals 0
journal_lacks evaluated; run 1 verify-off 0; run 1 resume 0
# Accepted, but resume still waits for a verify-off that came after the decision.
EVALS_ACCEPTED='synthetic accepted failure' run 0 accept-evals 0
journal_has evaluated; run 1 resume 0; output_has 'verify-off must follow the latest eval decision'
run 0 verify-off 0
# A new decision (passing evals this time) invalidates that verify-off.
run 0 evals 0; journal_has evaluated; run 1 resume 0; output_has 'verify-off must follow the latest eval decision'
run 0 verify-off 0
# A failed rerun cancels the earlier pass and its verify-off.
MOCK_EVAL_FAIL=sass run 1 evals 0; run 1 verify-off 0; run 1 resume 0
run 0 evals 0; run 0 verify-off 0; run 0 resume 0; run 0 cleanup 0
journal_has resumed; units down
# The window closes during the last suite: nothing is decided, the release is rolled back and development resumes at the old one.
OLD_F=$F; F=2222222222222222222222222222222222222222; ST=$BATCH_ROOT/staging/batch-$G-$F; JOURNAL=$ST/journal; next_day
read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F); at "$(TZ=America/Los_Angeles /bin/date -d "$day 04:05" --iso-8601=seconds)"
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri; do run 0 "$phase" 0; done
close_on docker '$* == *"fri.fri_eval --suite controls"*'
run 1 evals 0; [[ -e $MOCK/on-docker.ran ]] || fail 'the controls suite never closed the window'
output_has 'the window closed before the evals finished'
journal_lacks evaluated; journal_has resumed_old
run 4 verify-off 0; run 4 resume 0
host_is "$G" "$OLD_F"; units down
finish
