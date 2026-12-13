# shellcheck shell=bash
# A steady embedded Gene + Fri release: the database backup crosses the close (Gene rolls back, Fri is never stopped), then the
# retry switches Fri over a release.env with a trailing blank line, which rollback-gene still recognises, and audits the switch.
export MOCK_W5=1 MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~2) BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
NEW_G=$G G=$OLD_G ST=$BATCH_ROOT/staging/batch-$OLD_G-$F JOURNAL=$BATCH_ROOT/staging/batch-$OLD_G-$F/journal  # the cutover keeps Gene
run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume cleanup; do run 0 "$phase" 0; done
FIRST_F=$F; OLD_F=$F; MID_G=$(git -C "$REPO" rev-parse HEAD~1); F2=1111111111111111111111111111111111111111; F3=2222222222222222222222222222222222222222
host_is() {  # gene fri: Gene and Fri as released, no standalone controller
  python3 - "$(bash "$S" status "$G" "$F" 2>/dev/null | head -1)" "$1" "$2" <<'PY' || fail "the host is not on Gene ${1:0:7}, Fri ${2:0:7}"
import json, sys
s = json.loads(sys.argv[1])
sys.exit(0 if (s['gene_env']['GENE_RELEASE_SHA'] == sys.argv[2] and s['settings']['active_sha'] == sys.argv[2]
               and s['fri_env']['FRI_RELEASE_SHA'] == sys.argv[3] and s['fri_record_sha'] == sys.argv[3]) else 1)
PY
}
combined() {  # gene fri: baseline to gene, one day after the last (a rolled-back Gene's cogs stay, so a retry is another Gene)
  G=$1 F=$2 ST=$BATCH_ROOT/staging/batch-$1-$2; JOURNAL=$ST/journal; next_day
  read -r base _ < "$MOCK/clock"; at "$(TZ=America/Los_Angeles /bin/date -d "@$base" +%F)T04:05:00-07:00"
  run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
}
combined "$NEW_G" "$F2"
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
[[ $(grep -c ' stop runtime' "$MOCK/docker.log") == "$stops" ]] || fail 'Fri was stopped after the window closed'
journal_lacks intent:fri; journal_lacks fri_switched; journal_has gene_rolled_back; journal_has resumed_old
host_is "$OLD_G" "$OLD_F"; units down

# Another pair: a trailing blank line in the live pins survives the repin, and the rollback accepts it.
printf '\n' >> "$BATCH_FRI_ROOT/release.env"
combined "$MID_G" "$F3"
run 0 fri 0; journal_has fri_switched; journal_has intent:fri
python3 - "$BATCH_FRI_ROOT/release.env" "$F" "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'the repin lost the saved bytes, or the switch is not audited'
import sqlite3, sys
raw = open(sys.argv[1], 'rb').read()
rows = sqlite3.connect(sys.argv[3]).execute("SELECT detail FROM audit WHERE action='fri_release' AND target=?", (sys.argv[2],)).fetchall()
sys.exit(0 if raw.endswith(b'\n\n') and f'FRI_RELEASE_SHA={sys.argv[2]}\n'.encode() in raw and rows == [('switched by the batched maintainer release',)] else 1)
PY
host_is "$G" "$F"
run 0 rollback-gene 0; run 0 resume-old 0
host_is "$OLD_G" "$OLD_F"; units down
finish
