#!/usr/bin/env bash
# The real W5 CLI over a synthetic host; run with the Fri embedded contract checkout.
export MOCK_W5_CASE=1 MOCK_OLD_G=G MOCK_REAL_FRI_RELEASE=1 MOCK_W5_ROUNDTRIP=1
. "$(dirname "$0")/common.sh"

prepare_w5() {
  cp "$REPO/ops/fri-embedded.yml" "$REPO/ops/red-embedded.yml" "$BATCH_ROOT/source/ops/" || { fail 'W5 overlay setup'; finish; }
  touch "$MOCK/masked"; : > "$MOCK/units"
  python3 - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" "$OLD_G" "$OLD_F" <<'PY' || { fail 'W5 fixture setup'; finish; }
import json, os, sys
from pathlib import Path
mock, root, fri = map(Path, sys.argv[1:4]); old_g, old_f = sys.argv[4:]
assert root.resolve().is_relative_to(mock.resolve()) and fri.resolve().is_relative_to(mock.resolve())
path = mock/'docker.json'; state = json.loads(path.read_text())
for tag, ch in (('gene-runtime:'+old_g, 'a'), ('fri-runtime:'+old_f, 'b'), ('fri-runtime:'+'3'*40, '9')):
    previous = state['images'][tag]['id']; image = 'sha256:'+ch*64
    state['images'][tag]['id'] = image
    for container in state['containers'].values():
        if container['image'] == previous:
            container['image'] = image
for index, container in enumerate(state['containers'].values(), 1):
    container.update(id=f'{index:064x}', status='running' if container['running'] else 'exited', restarting=False)
path.write_text(json.dumps(state))
settings = dict(line.split('=', 1) for line in (root/'secrets/controller.env').read_text().splitlines())
keys = ('GENE_RUNTIME_TOKEN', 'GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_WORKSHOP_CHANNEL_ID',
        'GENE_HISTORY_CHANNEL_ID', 'GENE_RUNTIME_GUILD_ID', 'FRI_CHANNEL_IDS', 'FRI_HISTORY_CHANNEL_IDS',
        'FRI_LEARNING_ROLE_ID', 'FRI_TEST_GUILD_ID', 'FRI_TEST_CHANNEL_ID', 'GENE_COMMAND_CHANNEL_ID',
        'FRI_MEME_CHANNEL_IDS', 'FRI_STATUS_CONTEXT_CHANNEL_IDS')
(root/'secrets/runtime.env').write_text('GENE_RUNTIME_TOKEN='+settings['GENE_RUNTIME_TOKEN']+'\n')
(root/'secrets/fri.env').write_text('GENE_GUILD_ID=444\nGENE_FRI_TOKEN='+settings['GENE_FRI_TOKEN']+'\n')
(fri/'embedded.env').write_text(''.join(k+'='+settings.get(k, '')+'\n' for k in keys))
os.chmod(fri/'embedded.env', 0o600)
PY
}
forward_w5() {
  local phase checkpoint
  BATCH_TARGET_TOPOLOGY=embedded run 0 baseline 0
  (( FAILED == 0 )) || finish
  upload || { fail 'W5 archive upload'; finish; }
  for phase in stage rehearse drain gene fri; do
    run 0 "$phase" 0
    (( FAILED == 0 )) || finish
  done
  for checkpoint in staged rehearsed done:w5_receipt fri_switched; do
    journal_has "$checkpoint"
    (( FAILED == 0 )) || finish
  done
  [[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || { fail 'missing W5 owner'; finish; }
}

compose_images() {
  python3 - "$ST/manifest.json" "$MOCK/docker.log" <<'PY_IMAGES' || fail 'W5 Compose did not use the manifest image IDs'
import json, sys
pins = json.load(open(sys.argv[1]))
prefix = 'w5 compose image '
selected = [line.strip().removeprefix(prefix) for line in open(sys.argv[2]) if line.startswith(prefix)]
runtime, old_fri, new_fri = (pins['old']['runtime']['id'], pins['old']['fri']['id'], pins['new']['fri']['id'])
assert selected == [f'fri/runtime {new_fri}', f'gene/red {runtime}', f'fri/runtime {old_fri}', f'gene/red {runtime}'], selected
PY_IMAGES
}

prepare_w5
before_db_id=$(stat -c '%d:%i' "$BATCH_ROOT/data/controller/gene.sqlite3")
forward_w5
python3 - "$MOCK/docker.log" "$MOCK/w5-image-boundary.log" <<'PY_REHEARSAL' || fail 'rehearsal sequence differs'
import os, sys
from pathlib import Path
log = open(sys.argv[1]).read()
launch = log.index('from fri.state.embed import settings_from_env')
purge = log.index('python - /controller-data/forward.sqlite3 no', launch)
reopen = log.index('old controller rehearsal health failed', purge)
assert launch < purge < reopen
lines = open(sys.argv[2]).read().splitlines()
sources = Path(os.environ['FRI_REPO'])/'src/fri/state'
missing = lambda *names: any(not (sources/name).is_file() for name in names)
mode = lambda absent: 'fallback' if absent else 'real'
assert lines[:3] == ['rehearsal '+mode(missing('embed.py', 'fri_followup_store.py')),
                    'purge '+mode(missing('fri_followup_store.py')),
                    'live '+mode(missing('embed.py', 'fri_followup_store.py', 'provider_budget.py'))]
PY_REHEARSAL
# A foreign stage and an uncommitted decision cannot use the owned release.
before_effects=$(grep -Ec '^(stop |start |compose .* (up|stop) )|python -m fri.fri_eval' "$MOCK/docker.log" || true)
before_queries=$(wc -l < "$MOCK/docker.log")
BATCH_ATTEMPT=1 run 1 baseline 0
[[ $(wc -l < "$MOCK/docker.log") == "$before_queries" ]] || fail 'foreign baseline queried Docker before owner refusal'
BATCH_ATTEMPT=1 run 1 evals 0
run 1 verify-off 0
[[ $(grep -Ec '^(stop |start |compose .* (up|stop) )|python -m fri.fri_eval' "$MOCK/docker.log" || true) == "$before_effects" ]] || fail 'foreign or premature close caused effects'
run 0 status 0
# An interrupted rollback intent disqualifies close even before quiesce acts.
printf 'intent:rollback\n' >> "$JOURNAL"
before_effects=$(grep -Ec '^(stop |start |compose .* (up|stop) )|python -m fri.fri_eval' "$MOCK/docker.log" || true)
run 1 evals 0
[[ $(grep -Ec '^(stop |start |compose .* (up|stop) )|python -m fri.fri_eval' "$MOCK/docker.log" || true) == "$before_effects" ]] || fail 'rollback intent permitted effects'
sed -i '/^intent:rollback$/d' "$JOURNAL"
# A partial old receipt is legal for rollback only, never for an eval or close.
cp "$BATCH_FRI_ROOT/release.json" "$MOCK/new-receipt"
python3 - "$ST/w5-original.json" "$BATCH_FRI_ROOT/release.json" <<'PY_DRIFT'
import base64, json, sys
open(sys.argv[2], 'wb').write(base64.b64decode(json.load(open(sys.argv[1]))['files']['fri_record']))
PY_DRIFT
before_effects=$(grep -Ec '^(stop |start |compose .* (up|stop) )|python - /controller-data/gene\.sqlite3|python -m fri.fri_eval' "$MOCK/docker.log" || true)
before_env=$(sha256sum "$BATCH_FRI_ROOT/release.env")
before_record=$(sha256sum "$BATCH_FRI_ROOT/release.json")
run 1 evals 0
[[ $(grep -Ec '^(stop |start |compose .* (up|stop) )|python - /controller-data/gene\.sqlite3|python -m fri.fri_eval' "$MOCK/docker.log" || true) == "$before_effects" ]] || fail 'receipt drift caused effects'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_env" && $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_record" ]] || fail 'receipt drift changed pins'
cp "$MOCK/new-receipt" "$BATCH_FRI_ROOT/release.json"
run 0 evals 0
run 0 verify-off 0
# A new failed eval invalidates the previous verify-off, even if explicitly accepted later.
MOCK_EVAL_FAIL=sass run 1 evals 0
EVALS_ACCEPTED='synthetic accepted failure' run 0 accept-evals 0
at 2026-10-28T07:31:00-07:00
run 4 resume 0
run 0 verify-off 0
run 0 resume 0
journal_has resumed
[[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'close discarded W5 owner'
units down
python3 - "$MOCK/docker.json" "$ST/manifest.json" "$JOURNAL" <<'PY' || fail 'embedded identities differ'
import json, sys
state, pins = (json.load(open(path)) for path in sys.argv[1:3])
lines = open(sys.argv[3]).read().splitlines()
embedded = next(line.split(':', 2)[2] for line in lines if line.startswith('w5:embedded:'))
red = next(line.split(':', 2)[2] for line in lines if line.startswith('w5:red:'))
assert state['images'][pins['old']['fri']['tag']]['label'] == pins['old_fri']
assert state['images'][pins['new']['fri']['tag']]['label'] == pins['fri']
assert state['containers']['fri-runtime-1']['id'] == embedded
assert state['containers']['fri-runtime-1']['image'] == pins['new']['fri']['id']
assert state['containers']['fri-runtime-1']['embedded'] and state['containers']['gene-red-1']['id'] == red
assert state['containers']['gene-red-1']['red_embedded'] and not state['containers']['gene-controller-1']['running']
import os, subprocess
root = os.environ['BATCH_ROOT']
fmt = '[{{json .Mounts}},{{json .NetworkSettings.Networks}},{{json .NetworkSettings.Ports}}]'
mounts, networks, ports = json.loads(subprocess.check_output(['docker', 'inspect', '-f', fmt, embedded]))
assert {m['Destination']: (m['Source'], m['RW']) for m in mounts} == {
    '/data': (root+'/data/fri', True), '/auth': (root+'/data/fri-auth', True),
    '/controller-data': (root+'/data/controller', True)}
assert 'embedded-controller' in networks['gene']['Aliases']
assert ports['8787/tcp'] == [{'HostIp': '127.0.0.1', 'HostPort': '8787'}]
url_fmt = '{{range .Config.Env}}{{if eq (index (split . "=") 0) "GENE_CONTROLLER_URL"}}{{println .}}{{end}}{{end}}'
assert subprocess.check_output(['docker', 'inspect', '-f', url_fmt, red], text=True).strip() == 'GENE_CONTROLLER_URL=http://embedded-controller:8787'
embedded_env = dict(line.split('=', 1) for line in open(os.environ['BATCH_FRI_ROOT']+'/embedded.env'))
assert 'GENE_RUNTIME_TOKEN' in embedded_env and not ({'GENE_FRI_TOKEN', 'GENE_WORKER_TOKEN', 'GENE_DEPLOY_TOKEN'} & embedded_env.keys())
PY
# Seed all four purpose tables and independent retained rows in the same current database.
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'synthetic rows setup'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("INSERT INTO chat_turns(id,guild_id,channel_id,user_id,input,reply,model,effort,at) VALUES (1,'g','c','u','input','reply','m','e',1)")
    db.execute("INSERT INTO chat_turn_withdrawals VALUES ('g','u','message',1)")
    db.execute("INSERT INTO provider_budget_opening VALUES ('scope','2026-10',5,1,0)")
    db.execute("INSERT INTO provider_budget_attempt VALUES ('attempt','scope','2026-10',1,'pending',NULL,NULL)")
    db.execute("INSERT INTO provider_budget_attempt VALUES ('settled','scope','2026-10',2,'settled','1','2026-10')")
    db.execute("INSERT INTO followup_consent VALUES ('u',1)")
    db.execute("INSERT INTO followup_pending VALUES (1,'answer','g','c','u','source','v',1,'event',1,2,NULL)")
    db.execute("INSERT INTO followup_spent VALUES ('u','event',1,1,'source')")
    db.execute("INSERT INTO followup_channels VALUES ('c',1)")
PY
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" > "$MOCK/retained.json" <<'PY_SNAPSHOT'
import json, sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    tables = ('chat_turns', 'chat_turn_withdrawals', 'provider_budget_opening', 'provider_budget_attempt')
    data = {table: db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall() for table in tables}
json.dump(data, sys.stdout, sort_keys=True)
PY_SNAPSHOT
chmod 644 "$MOCK/retained.json"
# Retagging either old image must refuse before any quiesce, purge, pin change or old start.
for kind in runtime fri; do
  before_effects=$(grep -Ec '^(stop |start |compose .* (up|stop) )|python - /controller-data/gene\.sqlite3' "$MOCK/docker.log" || true)
  before_env=$(sha256sum "$BATCH_FRI_ROOT/release.env")
  before_record=$(sha256sum "$BATCH_FRI_ROOT/release.json")
  before_db=$(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3")
  cp "$JOURNAL" "$MOCK/journal-before-retag"
  python3 - "$MOCK/docker.json" "$ST/manifest.json" "$kind" <<'PY_RETAG'
import json, sys
from pathlib import Path
path, manifest, kind = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
state = json.loads(path.read_text()); pins = json.loads(manifest.read_text())
state['images'][pins['old'][kind]['tag']]['id'] = 'sha256:'+'f'*64
path.write_text(json.dumps(state))
PY_RETAG
  run 1 rollback-fri 0
  [[ $(grep -Ec '^(stop |start |compose .* (up|stop) )|python - /controller-data/gene\.sqlite3' "$MOCK/docker.log" || true) == "$before_effects" ]] || fail "$kind retag caused effects"
  [[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_env" && $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_record" ]] || fail "$kind retag changed Fri pins"
  [[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail "$kind retag changed the database"
  cmp -s "$MOCK/journal-before-retag" "$JOURNAL" || fail "$kind retag changed the journal"
  python3 - "$MOCK/docker.json" "$ST/manifest.json" "$kind" <<'PY_UNTAG'
import json, sys
from pathlib import Path
path, manifest, kind = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
state = json.loads(path.read_text()); pins = json.loads(manifest.read_text())
state['images'][pins['old'][kind]['tag']]['id'] = pins['old'][kind]['id']
path.write_text(json.dumps(state))
PY_UNTAG
done
before_purges=$(grep -c 'python - /controller-data/gene.sqlite3 ' "$MOCK/docker.log" || true)
run 0 rollback-fri 0
[[ $(grep -c 'python - /controller-data/gene.sqlite3 ' "$MOCK/docker.log" || true) == $((before_purges+1)) ]] || fail 'current DB was not purged exactly once'
[[ $(stat -c '%d:%i' "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db_id" ]] || fail 'current DB file was replaced'
journal_has done:w5_purge; journal_has done:w5_old_healthy
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'rollback retained W5 owner'
expect old true down
python3 - "$ST/w5-original.json" "$BATCH_ROOT" "$BATCH_FRI_ROOT" <<'PY_ORIGINAL' || fail 'original files changed'
import base64, json, sys
from pathlib import Path
bundle = json.load(open(sys.argv[1])); root, fri = map(Path, sys.argv[2:])
files = {'gene_compose': root/'source/ops/compose.yml', 'fri_compose': root/'source/ops/fri-compose.yml',
         'gene_env': root/'release.env', 'fri_env': fri/'release.env', 'fri_record': fri/'release.json',
         'fri_install': fri/'install.json'}
assert all(path.read_bytes() == base64.b64decode(bundle['files'][key]) for key, path in files.items())
PY_ORIGINAL
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" "$MOCK/retained.json" <<'PY' || fail 'purge changed unrelated rows'
import json, sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    for name in ('followup_consent', 'followup_pending', 'followup_spent', 'followup_channels'):
        assert db.execute('SELECT count(*) FROM '+name).fetchone()[0] == 0
    expected = json.load(open(sys.argv[2]))
    for name, rows in expected.items():
        assert [list(row) for row in db.execute('SELECT * FROM '+name+' ORDER BY rowid')] == rows
PY
before=$(wc -l < "$MOCK/docker.log")
run 0 rollback-fri 0
[[ $(grep -c '^done:w5_purge$' "$JOURNAL") == 1 ]] || fail 'repeat purged again'
[[ $(grep -c 'python - /controller-data/gene.sqlite3 ' "$MOCK/docker.log" || true) == $((before_purges+1)) ]] || fail 'repeat invoked current DB purge'
! tail -n +$((before+1)) "$MOCK/docker.log" | grep -Eq '^(start |stop |compose .* up )' || fail 'repeat changed containers'
compose_images
at 2026-10-28T04:05:00-07:00
before_effects=$(grep -Ec '^(stop |start |compose .* (up|stop) )|python -m fri.fri_eval' "$MOCK/docker.log" || true)
run 1 evals 0
[[ $(grep -Ec '^(stop |start |compose .* (up|stop) )|python -m fri.fri_eval' "$MOCK/docker.log" || true) == "$before_effects" ]] || fail 'old W5 stage caused effects'
! grep -q '^start ' "$MOCK/systemctl.log" || fail 'unit start during close or rollback'
units down
# A fresh owned attempt closes its window during the first real eval boundary.
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || { cat "$MOCK.setup.log"; fail 'mock host reset failed'; finish; }
at 2026-10-28T04:05:00-07:00
prepare_w5
forward_w5
at 2026-10-28T07:28:00-07:00
cat > "$MOCK/on-docker" <<X
#!/usr/bin/env bash
[[ \$1 == exec && \$5 == fri.fri_eval ]] || exit 1
echo "\$(/bin/date -d 2026-10-28T07:30:10-07:00 +%s) \$(/bin/date +%s)" > "$MOCK/clock"
X
chmod +x "$MOCK/on-docker"
run 1 evals 0
[[ -e $MOCK/on-docker.ran ]] || fail 'eval window hook did not run'
journal_has done:w5_old_healthy; journal_has resumed_old
journal_lacks evals_ran
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'window recovery retained owner'
[[ $(grep -c 'python -m fri.fri_eval' "$MOCK/docker.log") == 1 ]] || fail 'evals continued after window close'
! grep -q '^start ' "$MOCK/systemctl.log" || fail 'unit start during window recovery'
compose_images
cat "$MOCK/w5-image-boundary.log"
units down
finish
