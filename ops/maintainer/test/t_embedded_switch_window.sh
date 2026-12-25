# shellcheck shell=bash
# A steady embedded Fri switch whose window closes, Fri-only and combined: during the database backup (nothing is marked yet), or
# after intent:fri: during the owner claim (Fri is never stopped), during the Fri data copy (Fri is stopped, so the old one comes back),
# or during the repin that follows it (the pins are put back byte for byte). Either way the new Fri never starts, Fri is never marked
# switched, development resumes at the old release and the owner is settled for the next batch.
export MOCK_W5=1 MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~1) BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
NEW_G=$G G=$OLD_G ST=$BATCH_ROOT/staging/batch-$OLD_G-$F JOURNAL=$ST/journal  # the cutover keeps Gene
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done
OLD_F=$F
attempt() {  # gene fri point (backup: the database backup, sync: the owner claim, tar: the Fri data copy, date: the repin): drain at 04:05, close the window there, then recover
  G=$1 F=$2 ST=$BATCH_ROOT/staging/batch-$1-$2; JOURNAL=$ST/journal; next_day
  read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F); at "$(TZ=America/Los_Angeles /bin/date -d "$day 04:05" --iso-8601=seconds)"
  run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
  local tool=$3 ops starts
  [[ $3 != backup ]] || tool=docker
  rm -f "$MOCK/on-$tool.ran"
  case $3 in
    backup) close_on docker '$1 == run && $* == *":/copy"*';;
    sync) close_on sync "\$(tail -n 1 $JOURNAL) == intent:embedded_claim";;
    tar) close_on tar '$* == *fri-data.tar.gz*';;
    date) close_on date "\$(grep -cx -- FRI_RELEASE_SHA=$F $BATCH_FRI_ROOT/release.env) == 1";;  # the first window check after the repin
  esac
  cp -p "$BATCH_FRI_ROOT/release.env" "$MOCK/old-fri-release.env"
  ops=$(grep -c -- '--project-name fri ' "$MOCK/docker.log") starts=$(grep -c -- '--project-name fri .* up -d --no-deps --pull never' "$MOCK/docker.log")
  run 1 fri 0
  [[ -e $MOCK/on-$tool.ran ]] || fail "the $3 never closed the window"
  output_has 'the window closed before the Fri switch'
  journal_lacks fri_switched; journal_has resumed_old
  [[ $(grep -c -- '--project-name fri .* up -d --no-deps --pull never' "$MOCK/docker.log") == "$starts" ]] || fail 'the new Fri started after the window closed'
  cmp -s "$MOCK/old-fri-release.env" "$BATCH_FRI_ROOT/release.env" || fail 'the old Fri pins are not back byte for byte'
  [[ $3 == tar || $3 == date || $(grep -c -- '--project-name fri ' "$MOCK/docker.log") == "$ops" ]] || fail 'Fri was stopped after the window closed'
  if [[ $3 == backup ]]; then
    journal_lacks intent:fri; journal_lacks intent:embedded_claim
  else
    journal_has intent:fri; journal_has intent:rollback
    python3 -c 'import json, sys; assert json.load(open(sys.argv[1])) == {"topology": "embedded", "stage": sys.argv[2]}' "$BATCH_FRI_ROOT/w5-owner.json" "$ST" || fail 'the owner is not this stage'
  fi
  host_is "$OLD_G" "$OLD_F"; units down
}
attempt "$OLD_G" 3333333333333333333333333333333333333333 backup  # Fri-only: nothing is marked, Fri is never stopped
attempt "$OLD_G" 1111111111111111111111111111111111111111 sync  # Fri-only: Fri is never stopped
attempt "$OLD_G" 2222222222222222222222222222222222222222 tar   # Fri-only: Fri is stopped and the old one restarts
printf '\n' >> "$BATCH_FRI_ROOT/release.env"  # a trailing blank line in the live pins must survive the repin and the rollback
attempt "$OLD_G" 5555555555555555555555555555555555555555 date  # Fri-only: the pins are repinned, then put back
attempt "$NEW_G" 6666666666666666666666666666666666666666 date  # combined
finish
