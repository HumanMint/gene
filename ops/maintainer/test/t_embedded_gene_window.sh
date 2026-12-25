# shellcheck shell=bash
# A steady embedded Gene-only release whose window closes at each point before the new Gene starts: during the owner claim and
# as Red's stop is journaled (Red is never stopped), and as the new Gene's start is journaled (the candidate never starts). Each rolls
# back to the old release, settles the owner for the next batch, and a clean release then succeeds.
export MOCK_W5=1 MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~4) BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
FINAL_G=$G G1=$(git -C "$REPO" rev-parse HEAD~3) G2=$(git -C "$REPO" rev-parse HEAD~2) G3=$(git -C "$REPO" rev-parse HEAD~1)
G=$OLD_G ST=$BATCH_ROOT/staging/batch-$OLD_G-$F JOURNAL=$ST/journal  # the cutover keeps Gene
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done
OLD_F=$F
gene_calls() { grep -cE -- "--project-name gene .* $1 " "$MOCK/docker.log"; }  # compose stop|up calls on Gene's project
attempt() {  # gene tool condition (@J@ the journal, @G@ the Gene): drain at 04:05, close the window at the mock tool's call that meets it, then recover
  G=$1 F=$OLD_F ST=$BATCH_ROOT/staging/batch-$1-$OLD_F JOURNAL=$ST/journal; next_day
  read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F); at "$(TZ=America/Los_Angeles /bin/date -d "$day 04:05" --iso-8601=seconds)"
  run 0 baseline 0; upload; for phase in stage rehearse drain; do run 0 "$phase" 0; done
  cp -p "$BATCH_ROOT/release.env" "$MOCK/old-release.env"; cp -p "$BATCH_ROOT/secrets/worker.env" "$MOCK/old-worker.env"
  local cond=${3//@J@/$JOURNAL}
  rm -f "$MOCK/on-$2.ran"; close_on "$2" "${cond//@G@/$G}"
  [[ -z ${4:-} ]] || sed -i 's/07:30:05/07:30:00/' "$MOCK/on-$2"  # the window closes at its exact edge
  stops=$(gene_calls stop) ups=$(gene_calls up)
  run 1 gene 0
  [[ -e $MOCK/on-$2.ran ]] || fail "the $2 never closed the window"
  journal_has gene_attempted; journal_has intent:rollback; journal_has gene_rolled_back; journal_has resumed_old; journal_lacks gene_recorded
  cmp -s "$MOCK/old-release.env" "$BATCH_ROOT/release.env" || fail 'release.env is not the old one'
  cmp -s "$MOCK/old-worker.env" "$BATCH_ROOT/secrets/worker.env" || fail 'worker.env is not the old one'
  python3 -c 'import json, sys; assert json.load(open(sys.argv[1])) == {"topology": "embedded", "stage": sys.argv[2]}' "$BATCH_FRI_ROOT/w5-owner.json" "$ST" || fail 'the owner is not this stage'
  host_is "$OLD_G" "$OLD_F"; units down
}
# 1. the owner claim: nothing has moved, Red is never stopped or restarted, and the cogs are never put in place
attempt "$G1" sync "\$(tail -n 1 @J@) == intent:embedded_claim"
output_has 'the window closed before the Gene switch'
journal_lacks intent:cogs; journal_lacks intent:red_stop
[[ ! -e $BATCH_ROOT/releases/$G ]] || fail 'the cogs were put in place after the window closed'
[[ $(gene_calls stop) == "$stops" && $(gene_calls up) == "$ups" ]] || fail 'Red was stopped or started after the window closed'

# 2. the window reaches exactly 07:30:00 inside the journaling of intent:red_stop: Red is never stopped
attempt "$G2" sync "\$(tail -n 1 @J@) == intent:red_stop" edge
output_has 'the window closed before the Gene switch; rolled back and development resumed at the old release'
journal_has intent:red_stop; journal_lacks intent:source_swap
[[ $(gene_calls stop) == "$stops" && $(gene_calls up) == "$ups" ]] || fail 'Red was stopped or started at 07:30:00'

# 3. the window reaches exactly 07:30:00 inside the journaling of intent:start_new: the candidate never starts
attempt "$G3" sync "\$(tail -n 1 @J@) == intent:start_new" edge
output_has 'the window closed before the new Gene started; rolled back and development resumed at the old release'
journal_has intent:worker; journal_has intent:start_new; journal_has done:downgrade
[[ $(gene_calls stop) == $((stops + 2)) && $(gene_calls up) == $((ups + 1)) ]] || fail 'the candidate Red started at 07:30:00, or the old one was not the only start'

# A clean release after the rolled-back attempts: the owner was settled, so it switches and cleans up.
G=$FINAL_G F=$OLD_F ST=$BATCH_ROOT/staging/batch-$FINAL_G-$OLD_F JOURNAL=$ST/journal; next_day
read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F); at "$(TZ=America/Los_Angeles /bin/date -d "$day 04:05" --iso-8601=seconds)"
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done
host_is "$G" "$F"; units down
finish
