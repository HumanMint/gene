# shellcheck shell=bash
# baseline refuses a Gene that GitHub doesn't show to contain the live one, and changes nothing. ALLOW_BEHIND with a
# reason of at least two words skips the question and is logged; anything shorter doesn't count. A rollback never asks.
. "$(dirname "$0")/common.sh"
for answer in diverged behind none unknown; do
  MOCK_COMPARE=$answer run 1 baseline 1
  output_has "is not shown to contain the live ${OLD_G:0:7}"
  [[ ! -e $ST ]] || fail 'the refused baseline created staging'
done
output_has 'GitHub: unknown'
for reason in 0 false no ' '; do
  asked=$(wc -l < "$MOCK/github.log")
  ALLOW_BEHIND=$reason MOCK_COMPARE=behind run 1 baseline 1
  output_has 'GitHub: behind.*a reason of at least two words'
  (( $(wc -l < "$MOCK/github.log") == asked + 1 )) || fail "ALLOW_BEHIND='$reason' skipped the question"
  [[ ! -e $ST ]] || fail "ALLOW_BEHIND='$reason' created staging"
done
rm "$MOCK/github.log"
ALLOW_BEHIND='a made-up emergency' MOCK_COMPARE=none run 0 baseline 1
output_has 'a made-up emergency'
[[ ! -e $MOCK/github.log ]] || fail 'the override still asked GitHub'
tail -n 1 "$BATCH_ROOT/production-actions.jsonl" | grep -q 'a made-up emergency' || fail 'the override is not in the action log'
export BATCH_ATTEMPT=2
ST=$ST-2
JOURNAL=$ST/journal
MOCK_COMPARE=identical run 0 baseline 0
prep; run 0 gene 0
[[ $(grep -c . "$MOCK/github.log") == 2 ]] || fail 'another phase asked GitHub'
grep -q -- "-m 30 .*/repos/HumanMint/gene/compare/$OLD_G\.\.\.$G?" "$MOCK/github.log" || fail 'GitHub was asked something else, or without a limit'
export MOCK_COMPARE=none
run 0 rollback-gene 1; run 0 resume-old 1
expect old
finish
