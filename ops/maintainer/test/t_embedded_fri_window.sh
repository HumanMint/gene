# shellcheck shell=bash
# A steady embedded Fri-only switch whose database backup crosses the close: Fri is never stopped or switched, intent:fri is
# never marked, and the batch restores development on the old release.
export MOCK_W5=1 MOCK_OLD_G=G BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done  # the cutover
FIRST_F=$F; OLD_F=$F; F=1111111111111111111111111111111111111111; ST=$BATCH_ROOT/staging/batch-$G-$F; JOURNAL=$ST/journal; next_day
run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
read -r base _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F)
at "${day}T07:29:00-07:00"
cat > "$MOCK/on-docker" <<X
#!/usr/bin/env bash
[[ \$1 == run && \$* == *':/copy'* ]] || exit 1
echo "\$(/bin/date -d ${day}T07:30:05-07:00 +%s) \$(/bin/date +%s)" > "$MOCK/clock"
X
chmod +x "$MOCK/on-docker"
stops=$(grep -c ' stop runtime' "$MOCK/docker.log")
run 1 fri 0
[[ -e $MOCK/on-docker.ran ]] || fail 'the backup never ran'
output_has 'the window closed before the Fri switch'
journal_lacks intent:fri; journal_lacks intent:embedded_claim; journal_lacks fri_switched; journal_has resumed_old
[[ $(grep -c ' stop runtime' "$MOCK/docker.log") == "$stops" ]] || fail 'Fri was stopped after the window closed'
python3 - "$BATCH_FRI_ROOT/release.env" "$OLD_F" <<'PY' || fail 'Fri is not pinned to the old release'
import sys
sys.exit(0 if f'FRI_RELEASE_SHA={sys.argv[2]}\n' in open(sys.argv[1]).read() else 1)
PY
units down
finish
