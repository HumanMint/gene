#!/usr/bin/env bash
# The real W5 CLI over a synthetic host; run with the Fri embedded contract checkout.
export MOCK_OLD_G=G MOCK_REAL_FRI_RELEASE=1 MOCK_W5_ROUNDTRIP=1
. "$(dirname "$0")/common.sh"

prepare_w5() {
  cp "$REPO/ops/fri-embedded.yml" "$REPO/ops/red-embedded.yml" "$BATCH_ROOT/source/ops/"
  touch "$MOCK/masked"; : > "$MOCK/units"
  python3 - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" "$OLD_G" "$OLD_F" <<'PY' || fail 'W5 fixture setup'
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
  BATCH_TARGET_TOPOLOGY=embedded run 0 baseline 0
  upload; run 0 stage 0; run 0 rehearse 0; run 0 drain 0; run 0 gene 0; run 0 fri 0
  journal_has staged; journal_has rehearsed; journal_has done:w5_receipt; journal_has fri_switched
  [[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'missing W5 owner'
}

prepare_w5
forward_w5
# A foreign stage and an uncommitted decision cannot use the owned release.
BATCH_ATTEMPT=1 run 1 evals 0
run 1 verify-off 0
run 0 status 0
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
PY
# Seed all four purpose tables and independent retained rows in the same current database.
as_owner "$FRI_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'synthetic rows setup'
import sqlite3, sys
from pathlib import Path
from fri.state.store import Store
from fri.state.provider_budget import ProviderBudget
ProviderBudget(Store(Path(sys.argv[1])))
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("INSERT INTO chat_turns(id,guild_id,channel_id,user_id,input,reply,model,effort,at) VALUES (1,'g','c','u','input','reply','m','e',1)")
    db.execute("INSERT INTO chat_turn_withdrawals VALUES ('g','u','message',1)")
    db.execute("INSERT INTO provider_budget_opening VALUES ('scope','2026-10',5,1,0)")
    db.execute("INSERT INTO provider_budget_attempt VALUES ('attempt','scope','2026-10',1,'pending',NULL,NULL)")
    db.execute("INSERT INTO followup_consent VALUES ('u',1)")
    db.execute("INSERT INTO followup_pending VALUES (1,'answer','g','c','u','source','v',1,'event',1,2,NULL)")
    db.execute("INSERT INTO followup_spent VALUES ('u','event',1,1,'source')")
    db.execute("INSERT INTO followup_channels VALUES ('c',1)")
PY
run 0 rollback-fri 0
journal_has done:w5_purge; journal_has done:w5_old_healthy
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'rollback retained W5 owner'
expect old true down
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'purge changed unrelated rows'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    for name in ('followup_consent', 'followup_pending', 'followup_spent', 'followup_channels'):
        assert db.execute('SELECT count(*) FROM '+name).fetchone()[0] == 0
    for name in ('chat_turns', 'chat_turn_withdrawals', 'provider_budget_opening', 'provider_budget_attempt'):
        assert db.execute('SELECT count(*) FROM '+name).fetchone()[0] == 1
PY
before=$(wc -l < "$MOCK/docker.log")
run 0 rollback-fri 0
[[ $(grep -c '^done:w5_purge$' "$JOURNAL") == 1 ]] || fail 'repeat purged again'
! tail -n +$((before+1)) "$MOCK/docker.log" | grep -Eq '^(start |stop |compose .* up )' || fail 'repeat changed containers'
at 2026-10-28T04:05:00-07:00
run 1 evals 0
units down
# A fresh owned attempt closes its window during the first real eval boundary.
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || fail 'mock host reset failed'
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
units down
finish
