# shellcheck shell=bash
# A steady embedded Fri switch whose window closes after intent:fri, Fri-only and combined: during the owner claim (Fri is never
# stopped), during the Fri data copy (Fri is stopped, so the old one comes back), or during the repin that follows it (the pins are put
# back byte for byte). Either way the new Fri never starts, Fri is never marked switched, development resumes at the old release and the owner is settled for the next batch.
export MOCK_W5=1 MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~3) BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
G1=$(git -C "$REPO" rev-parse HEAD~2); G2=$(git -C "$REPO" rev-parse HEAD~1); G3=$G
G=$OLD_G ST=$BATCH_ROOT/staging/batch-$OLD_G-$F JOURNAL=$ST/journal  # the cutover keeps Gene
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done
OLD_F=$F
attempt() {  # gene fri tool(sync: the owner claim, tar: the Fri data copy, date: the repin): drain at 04:05, close the window at the tool, then recover
  G=$1 F=$2 ST=$BATCH_ROOT/staging/batch-$1-$2; JOURNAL=$ST/journal; next_day
  read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F); at "$(TZ=America/Los_Angeles /bin/date -d "$day 04:05" --iso-8601=seconds)"
  run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
  rm -f "$MOCK/on-$3.ran"
  case $3 in
    sync) close_on sync "\$(tail -n 1 $JOURNAL) == intent:embedded_claim";;
    tar) close_on tar '$* == *fri-data.tar.gz*';;
    date) close_on date "\$(grep -cx -- FRI_RELEASE_SHA=$F $BATCH_FRI_ROOT/release.env) == 1";;  # the first window check after the repin
  esac
  cp -p "$BATCH_FRI_ROOT/release.env" "$MOCK/old-fri-release.env"
  local ops starts
  ops=$(grep -c -- '--project-name fri ' "$MOCK/docker.log") starts=$(grep -c -- '--project-name fri .* up -d --no-deps --pull never' "$MOCK/docker.log")
  run 1 fri 0
  [[ -e $MOCK/on-$3.ran ]] || fail "the $3 never closed the window"
  output_has 'the window closed before the Fri switch'
  journal_has intent:fri; journal_has intent:rollback; journal_lacks fri_switched; journal_has resumed_old
  [[ $(grep -c -- '--project-name fri .* up -d --no-deps --pull never' "$MOCK/docker.log") == "$starts" ]] || fail 'the new Fri started after the window closed'
  cmp -s "$MOCK/old-fri-release.env" "$BATCH_FRI_ROOT/release.env" || fail 'the old Fri pins are not back byte for byte'
  [[ $3 != sync || $(grep -c -- '--project-name fri ' "$MOCK/docker.log") == "$ops" ]] || fail 'Fri was stopped after the window closed'
  python3 -c 'import json, sys; assert json.load(open(sys.argv[1])) == {"topology": "embedded", "stage": sys.argv[2]}' "$BATCH_FRI_ROOT/w5-owner.json" "$ST" || fail 'the owner is not this stage'
  host_is "$OLD_G" "$OLD_F"; units down
}
attempt "$OLD_G" 1111111111111111111111111111111111111111 sync  # Fri-only: Fri is never stopped
attempt "$OLD_G" 2222222222222222222222222222222222222222 tar   # Fri-only: Fri is stopped and the old one restarts
attempt "$G1" 3333333333333333333333333333333333333333 sync  # combined
attempt "$G2" 4444444444444444444444444444444444444444 tar
printf '\n' >> "$BATCH_FRI_ROOT/release.env"  # a trailing blank line in the live pins must survive the repin and the rollback
attempt "$OLD_G" 5555555555555555555555555555555555555555 date  # Fri-only: the pins are repinned, then put back
attempt "$G3" 6666666666666666666666666666666666666666 date  # combined
finish
