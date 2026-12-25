# shellcheck shell=bash
# The embedded switch interrupted: bad input, no effects yet, a failed embedded start, a failed old start, then recovery.
export MOCK_SEPARATE=1 MOCK_W5=1 MOCK_OLD_G=G BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
DB=$BATCH_ROOT/data/controller/gene.sqlite3
effects() { grep -Ec '^(stop |start |compose )' "$MOCK/docker.log" || true; }
sql() { as_owner "$GENE_PY" -c 'import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchall())' "$DB" "$1"; }
hashes() { sha256sum "$BATCH_FRI_ROOT"/release.{env,json}; }
refused_untouched() {  # rollback-fri refuses and changes no container, pin or receipt
  local before files; before=$(effects); files=$(hashes)
  run 1 rollback-fri 0
  [[ $(effects) == "$before" && $(hashes) == "$files" ]] || fail "$1 had effects"
}
as_owner "$GENE_PY" -c 'import sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute("DELETE FROM settings WHERE key=\"fri_active_sha\""); db.execute("INSERT INTO chat_turns(id,guild_id,channel_id,user_id,input,reply,model,effort,at) VALUES (1,\"g\",\"c\",\"u\",\"i\",\"r\",\"m\",\"e\",strftime(\"%s\",\"now\"))"); db.commit()' "$DB" || { fail 'setup'; finish; }
run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
inode=$(stat -c %i "$DB"); rows=$(sql 'SELECT * FROM chat_turns')
# Invalid private input refuses before ownership; with nothing stopped, rollback has no effects and a repeat proves it.
echo GENE_WORKER_TOKEN=synthetic-forbidden >> "$BATCH_FRI_ROOT/embedded.env"
run 1 fri 0
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'invalid input claimed ownership'
sed -i '$d' "$BATCH_FRI_ROOT/embedded.env"
python3 - "$BATCH_FRI_ROOT" "$ST" <<'PY' || { fail 'owner fixture'; finish; }
import json, os, sys
from pathlib import Path
root, stage = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
owner = root/'w5-owner.json'
owner.write_text(json.dumps({'stage': str(stage), 'manifest': str(stage/'manifest.json'), 'bundle': json.load(open(stage/'manifest.json'))['w5_original']}))
os.chmod(owner, 0o600)
PY
run 0 rollback-fri 0; run 0 rollback-fri 0
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'a no-effects rollback kept the owner'
run 1 fri 0  # A rolled-back batch cannot switch again.
sed -i '/^intent:w5_prepare$/d; /^done:w5_no_effects$/d' "$JOURNAL"
echo '{"stage":"foreign"}' > "$BATCH_FRI_ROOT/w5-owner.json"; run 1 fri 0; rm "$BATCH_FRI_ROOT/w5-owner.json"
# The embedded start fails after the standalone controller has stopped.
MOCK_W5_START_FAIL=1 run 1 fri 8
for step in intent:w5_first_stop done:w5_old_stopped intent:w5_embedded_start; do journal_has "$step"; done
[[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || { fail 'ownership lost'; finish; }
# Drift outside the recorded pair, and a stray writer of the database, refuse before any effect.
cp "$BATCH_FRI_ROOT/release.json" "$MOCK/receipt"; echo '{"sha":"unrelated"}' > "$BATCH_FRI_ROOT/release.json"
refused_untouched 'receipt drift'; cp "$MOCK/receipt" "$BATCH_FRI_ROOT/release.json"
python3 - "$MOCK/docker.json" "$BATCH_ROOT/data/controller" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
state['containers']['stray'] = {'image': 'sha256:stray', 'running': True, 'health': 'healthy', 'mounts': [['/x', sys.argv[2], True]]}
json.dump(state, open(sys.argv[1], 'w'))
PY
refused_untouched 'a stray database writer'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
state = json.load(open(sys.argv[1])); del state['containers']['stray']
json.dump(state, open(sys.argv[1], 'w'))
PY
# A crash-looping embedded Fri and an unrelated restarting container do not block the rollback's stop.
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
state['containers']['fri-runtime-1'].update(running=False, restarting=True)
state['containers']['unrelated'] = {'image': 'sha256:unrelated', 'running': False, 'restarting': True, 'health': 'healthy', 'mounts': []}
json.dump(state, open(sys.argv[1], 'w'))
PY
fri_id=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["containers"]["fri-runtime-1"]["id"])' "$MOCK/docker.json")
# Recovery: the old controller will not start (state kept), then it starts, and the order is controller, Fri, Red.
MOCK_W5_OLD_START_FAIL=1 run 1 rollback-fri 4
journal_has intent:w5_old_start
MOCK_W5_HEALTH_SEQUENCE=1 run 0 rollback-fri 0
[[ -e $MOCK/health-failed ]] || fail 'the failed health sample was never seen'
starts=$(grep -n '^start ' "$MOCK/docker.log" | tail -2 | cut -d: -f1 | tr '\n' ' '); fri_up=$(grep -n 'project-name fri.* up ' "$MOCK/docker.log" | tail -1 | cut -d: -f1)
read -r controller_start red_start <<< "$starts"
(( controller_start < fri_up && fri_up < red_start )) || fail "restore order: controller $controller_start, Fri $fri_up, Red $red_start"
grep -q "^stop $fri_id" "$MOCK/docker.log" || fail 'a restarting embedded Fri was not stopped'
journal_has done:w5_old_healthy; units down
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json && $(stat -c %i "$DB") == "$inode" && $(sql 'SELECT * FROM chat_turns') == "$rows" ]] || fail 'rollback left state behind'
[[ $(sql "SELECT count(*) FROM settings WHERE key='fri_active_sha'") == '[(0,)]' ]] || fail 'the absent Fri slot was not restored'
before=$(effects); run 0 rollback-fri 0
[[ $(effects) == "$before" ]] || fail 'a repeat rollback changed containers'
! grep -q '^start' "$MOCK/systemctl.log" || fail 'a development unit was started'
run 1 fri 0
finish
