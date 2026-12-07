#!/usr/bin/env bash
# Interrupted start: classify the old DB writer and preserve the original bundle.
export MOCK_W5_CASE=1 MOCK_OLD_G=G MOCK_REAL_FRI_RELEASE=1
. "$(dirname "$0")/common.sh"
PYTHONPATH="$REPO/src" "$GENE_PY" - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" "$OLD_G" "$OLD_F" <<'PY' || { fail 'writer-state witness failed'; finish; }
import base64, json, os, sys
from pathlib import Path
from gene.fri_release import FriRelease

mock, gene, fri = map(Path, sys.argv[1:4])
old_gene, old_fri = sys.argv[4:6]
assert gene.resolve().is_relative_to(mock.resolve()) and fri.resolve().is_relative_to(mock.resolve())
path = mock/'docker.json'
data = json.loads(path.read_text())
for i, container in enumerate(data['containers'].values(), 1):
    container['id'] = f'{i:064x}'
name = 'gene-controller-1'
image = 'sha256:'+'a'*64
data['images']['gene-runtime:'+old_gene]['id'] = image
data['containers']['gene-red-1']['image'] = image
data['images']['fri-runtime:'+'3'*40]['id'] = 'sha256:'+'9'*64
data['containers']['fri-legacy-1']['image'] = 'sha256:'+'9'*64
fri_image = 'sha256:'+'c'*64
data['images']['fri-runtime:'+old_fri]['id'] = fri_image
data['containers']['fri-runtime-1']['image'] = fri_image
for container in (data['containers']['gene-red-1'], data['containers']['fri-runtime-1']):
    container.update(running=True, status='running', restarting=False)
writer = data['containers'][name]
writer.update(image=image, running=False, status='exited', restarting=False)
path.write_text(json.dumps(data))
release = FriRelease(fri, gene)
ident = writer['id']

def refused(**kwargs):
    try:
        release.writer_state(name, image, ident, **kwargs)
    except (ValueError, RuntimeError):
        return
    raise AssertionError('writer state unexpectedly accepted')

# Matching exited writer.
assert release.writer_state(name, image, ident) == ('stopped', ident)
# Inspect failure while the matching writer may still be active must refuse.
writer.update(running=True, status='running')
path.write_text(json.dumps(data))
os.environ['MOCK_WRITER_INSPECT_FAIL'] = '1'
refused(allow_absent=True)
del os.environ['MOCK_WRITER_INSPECT_FAIL']
# The same validated running observation supplies the bundle's full writer ID.
bundle = mock/'w5-original.json'

def prepare(expected=None):
    return release.prepare_original(bundle, name, image, old_fri, expected, fri_image)

def prepare_refused(expected=None):
    try:
        prepare(expected)
    except ValueError:
        return
    raise AssertionError('changed or missing original bundle accepted')

digest = prepare()
saved = bundle.read_bytes()
snapshot = json.loads(saved)
assert snapshot['writer'] == {'name': name, 'image': image, 'id': ident}
files = {'gene_compose': gene/'source/ops/compose.yml', 'fri_compose': gene/'source/ops/fri-compose.yml',
         'gene_env': gene/'release.env', 'fri_env': fri/'release.env',
         'fri_record': fri/'release.json', 'fri_install': fri/'install.json'}
assert {key: base64.b64decode(value) for key, value in snapshot['files'].items()} == {
    key: file.read_bytes() for key, file in files.items()}
assert bundle.stat().st_mode & 0o777 == 0o600
# Receipt file transitions preserve the exact original bytes and refuse unrelated content.
old_record = release.record.read_bytes()
pins = {'fri': 'f'*40, 'old_fri': old_fri}
try:
    release.w5_record(snapshot, pins, mock, 123, 'new', False)
except ValueError:
    pass
else:
    raise AssertionError('receipt write accepted without transition intent')
release.w5_record(snapshot, pins, mock, 123, 'new', True)
assert json.loads(release.record.read_bytes())['sha'] == 'f'*40
try:
    release.w5_record(snapshot, pins, mock, 123, 'check', False)
except ValueError:
    pass
else:
    raise AssertionError('new receipt accepted outside transition')
release.record.write_text('{"sha":"unrelated"}')
try:
    release.w5_record(snapshot, pins, mock, 123, 'old', True)
except ValueError:
    pass
else:
    raise AssertionError('unrelated Fri receipt accepted')
release.record.write_text(json.dumps({'sha': 'f'*40, 'previous': old_fri, 'legacy_sha': None, 'backup': str(mock), 'at': 123}))
release.w5_record(snapshot, pins, mock, 123, 'old', True)
assert release.record.read_bytes() == old_record
# The post-stop, pre-start gap permits the candidate env; earlier and old-start phases do not.
old_env = release.env.read_bytes()
release.env.write_bytes(release.environment(pins['fri']))
release.w5_inputs(snapshot, pins, mock, 0, False, True)
try:
    release.w5_inputs(snapshot, pins, mock, 0, False, False)
except ValueError:
    pass
else:
    raise AssertionError('candidate pins accepted outside the stopped-old gap')
release.env.write_bytes(old_env)
# An authorized absent Red is restored through the real helper and its Compose boundary.
red_before = data['containers'].pop('gene-red-1')
path.write_text(json.dumps(data))
restore_journal = mock/'red-restore-journal'
restore_journal.write_text('intent:w5_old_start\n')
restore_pins = {'gene': old_gene, 'fri': 'f'*40, 'old_fri': old_fri,
                'old': {'runtime': {'id': image, 'tag': 'gene-runtime:'+old_gene},
                        'fri': {'id': fri_image, 'tag': 'fri-runtime:'+old_fri}},
                'new': {'fri': {'id': 'sha256:'+'f'*64}}}
try:
    release.recovery_classify(snapshot, restore_pins, True, old_start=True, allow_red=True, red_id='c'*64)
except ValueError:
    pass
else:
    raise AssertionError('missing recorded rebound Red accepted before restore intent')
assert release.recovery_classify(snapshot, restore_pins, True, old_start=True, allow_red=True,
                                 red_id='c'*64, restore_red=True)['gene-red-1'][0] == 'absent'
log = mock/'docker.log'
log_start = len(log.read_text().splitlines())
release.recovery_restore(snapshot, restore_pins, 0, True, allow_red=True, journal=restore_journal)
assert 'intent:w5_red_restore\n' in restore_journal.read_text()
assert 'w5:red_restored:' in restore_journal.read_text()
restored_id = next(line.split(':', 2)[2] for line in restore_journal.read_text().splitlines() if line.startswith('w5:red_restored:'))
calls = log.read_text().splitlines()[log_start:]
controller_health = next(i for i, line in enumerate(calls) if '.State.Health.Status' in line)
fri_health = next(i for i, line in enumerate(calls) if '{{json .State}} fri-runtime-1' in line)
red_compose = next(i for i, line in enumerate(calls) if line.startswith('compose ') and ' up ' in line and line.endswith(' red'))
red_inspect = next(i for i, line in enumerate(calls[red_compose+1:], red_compose+1) if '.Config.Cmd' in line and restored_id in line)
assert controller_health < fri_health < red_compose < red_inspect
assert [line for line in calls if line.startswith('w5 compose image ')] == [f'w5 compose image gene/red {image}']
# A recorded Red renamed after the health waits cannot trigger another Compose action.
os.environ['MOCK_W5_LATE_RED'] = 'rename'
(mock/'w5-late-red-count').unlink(missing_ok=True)
saved_journal = restore_journal.read_bytes()
log_start = len(log.read_text().splitlines())
try:
    release.recovery_restore(snapshot, restore_pins, 0, True, allow_red=True, journal=restore_journal)
except ValueError:
    pass
else:
    raise AssertionError('late renamed Red accepted')
calls = log.read_text().splitlines()[log_start:]
assert not any(line.startswith(('start ', 'stop ', 'compose ')) for line in calls)
assert restore_journal.read_bytes() == saved_journal
data = json.loads(path.read_text())
data['containers']['gene-red-1'] = data['containers'].pop('late-red')
path.write_text(json.dumps(data))
# An unrecorded replacement with the old URL is not accepted without restore intent.
data['containers']['gene-red-1'] = red_before
path.write_text(json.dumps(data))
restore_journal.write_text('intent:w5_old_start\n')
os.environ['MOCK_W5_LATE_RED'] = 'substitute'
(mock/'w5-late-red-count').unlink(missing_ok=True)
saved_journal = restore_journal.read_bytes()
log_start = len(log.read_text().splitlines())
try:
    release.recovery_restore(snapshot, restore_pins, 0, True, allow_red=True, journal=restore_journal)
except ValueError:
    pass
else:
    raise AssertionError('late unjournaled Red substitution accepted')
calls = log.read_text().splitlines()[log_start:]
assert not any(line.startswith(('start ', 'stop ', 'compose ')) for line in calls)
assert restore_journal.read_bytes() == saved_journal
del os.environ['MOCK_W5_LATE_RED']
data = json.loads(path.read_text())
data['containers']['gene-red-1'] = red_before
path.write_text(json.dumps(data))
writer = data['containers'][name]
# Retry on both sides of recording the manifest digest, without replacing the original.
assert prepare() == prepare(digest) == digest
assert bundle.read_bytes() == saved
compose = gene/'source/ops/compose.yml'
original = compose.read_bytes()
compose.write_bytes(original+b'\n# drift\n')
prepare_refused(digest)
compose.write_bytes(original)
writer['id'] = 'b'*64
path.write_text(json.dumps(data))
prepare_refused(digest)
writer['id'] = ident
path.write_text(json.dumps(data))
assert bundle.read_bytes() == saved
bundle.write_bytes(saved+b'\n')
prepare_refused(digest)
bundle.unlink()
prepare_refused(digest)
assert not bundle.exists()
# Wrong identity is never accepted.
writer['image'] = 'sha256:'+'b'*64
path.write_text(json.dumps(data))
refused()
# Successful inventory absence requires the journal-bound caller's explicit permission.
del data['containers'][name]
path.write_text(json.dumps(data))
refused()
assert release.writer_state(name, image, ident, allow_absent=True) == 'absent'
PY
# A synthetic same-Gene attempt reaches the real forward phase and leaves ownership on start.
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || { cat "$MOCK.setup.log"; fail 'mock host reset failed'; finish; }
at 2026-10-28T04:05:00-07:00  # The reset removed the synthetic clock.
cp "$REPO/ops/fri-embedded.yml" "$BATCH_ROOT/source/ops/fri-embedded.yml" || { fail 'W5 overlay setup'; finish; }
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || { fail 'absent active-slot setup failed'; finish; }
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("DELETE FROM settings WHERE key='fri_active_sha'")
PY
BATCH_TARGET_TOPOLOGY=embedded run 0 baseline 0
(( FAILED == 0 )) || finish
PYTHONPATH="$REPO/src" "$GENE_PY" - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" "$ST" "$OLD_G" "$OLD_F" "$F" <<'PY' || { fail 'embedded fixture failed'; finish; }
import json, os, sys
from pathlib import Path
mock, root, fri, stage = map(Path, sys.argv[1:5])
old_g, old_f, target = sys.argv[5:8]
state_file = mock/'docker.json'
state = json.loads(state_file.read_text())
runtime, old_image, new_image = ('sha256:'+ch*64 for ch in 'abc')
state['images']['gene-runtime:'+old_g]['id'] = runtime
state['images']['fri-runtime:'+old_f]['id'] = old_image
state['images']['fri-runtime:'+'3'*40]['id'] = 'sha256:'+'9'*64
state['containers']['fri-legacy-1']['image'] = 'sha256:'+'9'*64
state['images']['fri-runtime:'+target] = {'id': new_image, 'label': target, 'size': 1000}
for index, (name, container) in enumerate(state['containers'].items(), 1):
    container['id'] = f'{index:064x}'
    if name in ('gene-controller-1', 'gene-red-1', 'fri-runtime-1'):
        container.update(image=old_image if name == 'fri-runtime-1' else runtime,
                         running=True, status='running', restarting=False)
state_file.write_text(json.dumps(state))
manifest = stage/'manifest.json'
pins = json.loads(manifest.read_text())
pins['old']['runtime']['id'], pins['old']['fri']['id'] = runtime, old_image
pins['new'] = {'fri': {'tag': 'fri-runtime:'+target, 'id': new_image}}
manifest.write_text(json.dumps(pins))
with (stage/'journal').open('a') as out:
    out.write('staged\nrehearsed\ndrained\ngene_recorded\n')
(mock/'masked').touch()
(mock/'units').write_text('')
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
printf 'GENE_WORKER_TOKEN=synthetic-forbidden\n' >> "$BATCH_FRI_ROOT/embedded.env"
run 1 fri 0
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'invalid private input claimed ownership'
sed -i '$d' "$BATCH_FRI_ROOT/embedded.env"
python3 - "$BATCH_FRI_ROOT" "$ST" <<'PY' || { fail 'owner fixture failed'; finish; }
import json, sys
from pathlib import Path
root, stage = map(Path, sys.argv[1:])
stage = stage.resolve()
manifest = stage/'manifest.json'
pins = json.loads(manifest.read_text())
owner = root/'w5-owner.json'
owner.write_text(json.dumps({'stage': str(stage), 'manifest': str(manifest), 'bundle': pins['w5_original']}))
owner.chmod(0o600)
PY
run 0 rollback-fri 0
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'no-effects rollback retained ownership'
run 0 rollback-fri 0
sed -i '/^intent:w5_prepare$/d; /^done:w5_no_effects$/d' "$JOURNAL"
printf '{"stage":"foreign"}\n' > "$BATCH_FRI_ROOT/w5-owner.json"
run 1 fri 0
rm "$BATCH_FRI_ROOT/w5-owner.json"
MOCK_WRITER_INSPECT_FAIL=1 run 1 fri 0
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'inspect failure claimed ownership'
(( FAILED == 0 )) || finish
before_start=$(wc -l < "$MOCK/docker.log")
MOCK_W5_START_FAIL=1 run 1 fri 15
(( FAILED == 0 )) || finish
for checkpoint in intent:w5_first_stop done:w5_old_stopped intent:w5_embedded_start; do
  journal_has "$checkpoint"
  (( FAILED == 0 )) || finish
done
tail -n +$((before_start+1)) "$MOCK/docker.log" | grep -F 'fri-embedded.yml up -d --no-deps --pull never --force-recreate runtime' >/dev/null ||
  { fail 'embedded Compose did not reach the injected failure'; finish; }
[[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || { fail 'missing topology ownership'; finish; }
w5_effect_count() {
  grep -Ec '^(stop |start |compose .* (up|stop) )|python - /controller-data/gene\.sqlite3' "$MOCK/docker.log" || true
}
# Receipt and DB-slot drift must refuse before service, purge, or pin effects.
cp "$BATCH_FRI_ROOT/release.json" "$MOCK/original-receipt"
printf '{"sha":"unrelated"}\n' > "$BATCH_FRI_ROOT/release.json"
before_effects=$(w5_effect_count)
before_env=$(sha256sum "$BATCH_FRI_ROOT/release.env")
before_receipt=$(sha256sum "$BATCH_FRI_ROOT/release.json")
before_db=$(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3")
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'receipt drift caused a service or purge effect'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_env" ]] || fail 'receipt drift changed Fri pins'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_receipt" ]] || fail 'receipt drift changed the receipt'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'receipt drift changed the database'
cp "$MOCK/original-receipt" "$BATCH_FRI_ROOT/release.json"
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'slot drift setup failed'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("INSERT INTO settings VALUES ('fri_active_sha', ?)", ('f'*40,))
PY
before_db=$(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3")
before_receipt=$(sha256sum "$BATCH_FRI_ROOT/release.json")
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'slot drift caused a service or purge effect'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_env" ]] || fail 'slot drift changed Fri pins'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_receipt" ]] || fail 'slot drift changed the receipt'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'slot drift changed the database'
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'slot drift reset failed'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("DELETE FROM settings WHERE key='fri_active_sha'")
PY
# A renamed or additional plausible writer must refuse before any stop or purge.
before_stops=$(grep -c '^stop ' "$MOCK/docker.log" || true)
before_db=$(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3")
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
state['containers']['renamed-fri'] = state['containers'].pop('fri-runtime-1')
json.dump(state, open(path, 'w'))
PY
run 1 rollback-fri 0
[[ $(grep -c '^stop ' "$MOCK/docker.log" || true) == "$before_stops" ]] || fail 'renamed writer caused a stop'
journal_lacks done:w5_purge
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'renamed writer changed the database'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
state['containers']['fri-runtime-1'] = state['containers'].pop('renamed-fri')
state['containers']['extra-fri'] = dict(state['containers']['fri-runtime-1'], id='f'*64)
json.dump(state, open(path, 'w'))
PY
run 1 rollback-fri 0
[[ $(grep -c '^stop ' "$MOCK/docker.log" || true) == "$before_stops" ]] || fail 'extra writer caused a stop'
journal_lacks done:w5_purge
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'extra writer changed the database'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
del state['containers']['extra-fri']
json.dump(state, open(path, 'w'))
PY

reporting_mount() {
  python3 - "$MOCK/docker.json" "$1" "$2" <<'PY'
import json, sys
path, kind, source = sys.argv[1:]
state = json.load(open(path))
state['containers']['reporting-1'] = {'id': '8'*64, 'image': 'sha256:'+'8'*64, 'running': True,
    'status': 'running', 'restarting': False, 'health': 'healthy',
    'mounts': [{'Type': kind, 'Source': source, 'Destination': '/reports', 'RW': True}]}
json.dump(state, open(path, 'w'))
PY
}

reporting_mount bind "$BATCH_ROOT/data" || fail 'ancestor mount setup failed'
before_effects=$(w5_effect_count)
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'unrelated ancestor mount caused a service or purge effect'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'ancestor mount changed the database'
journal_lacks done:w5_purge
reporting_mount bind "$BATCH_ROOT/data/red" || fail 'unrelated mount setup failed'
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'partial schema setup failed'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute('CREATE TABLE followup_consent (id INTEGER)')
    db.execute('CREATE TABLE w5_retained (value TEXT)')
    db.execute("INSERT INTO w5_retained VALUES ('preserved')")
PY
run 1 rollback-fri 0
journal_lacks done:w5_purge
journal_lacks intent:w5_old_start
journal_has intent:rollback
# All names present with malformed columns still refuse, including on the fallback image.
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY_BAD_SCHEMA'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    for name in ('followup_pending', 'followup_spent', 'followup_channels'):
        db.execute('CREATE TABLE '+name+' (id INTEGER)')
PY_BAD_SCHEMA
run 1 rollback-fri 0
journal_lacks done:w5_purge
journal_lacks intent:w5_old_start
# The old name cannot conceal a recorded new writer renamed elsewhere.
before_stops=$(grep -c '^stop ' "$MOCK/docker.log" || true)
python3 - "$MOCK/docker.json" "$JOURNAL" <<'PY'
import json, sys
path, journal = sys.argv[1:]
state = json.load(open(path))
old_id = next(line.strip().split(':')[-1] for line in open(journal) if line.startswith('w5:old:'))
state['containers']['renamed-fri'] = state['containers'].pop('fri-runtime-1')
state['containers']['fri-runtime-1'] = {'id': old_id, 'image': 'sha256:'+'b'*64,
                                        'running': False, 'status': 'exited', 'restarting': False, 'health': 'healthy'}
json.dump(state, open(path, 'w'))
PY
run 1 rollback-fri 0
[[ $(grep -c '^stop ' "$MOCK/docker.log" || true) == "$before_stops" ]] || fail 'displaced writer caused a stop'
journal_lacks done:w5_purge
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
del state['containers']['fri-runtime-1']
state['containers']['fri-runtime-1'] = state['containers'].pop('renamed-fri')
json.dump(state, open(path, 'w'))
PY
controller_db=$BATCH_ROOT/data/controller/gene.sqlite3
as_owner "$GENE_PY" - "$controller_db" <<'PY' || { fail 'absent schema WAL setup failed'; finish; }
import sqlite3, sys
from contextlib import closing
with closing(sqlite3.connect(sys.argv[1])) as db, db:
    assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    for name in ('followup_consent', 'followup_pending', 'followup_spent', 'followup_channels'):
        db.execute('DROP TABLE '+name)
PY
[[ ! -e $controller_db-wal && ! -e $controller_db-shm ]] || { fail 'WAL sidecars remain after the last writer closed'; finish; }
before_wal_recovery=$(wc -l < "$MOCK/docker.log")
MOCK_W5_OLD_START_FAIL=1 run 1 rollback-fri 0
tail -n +$((before_wal_recovery+1)) "$MOCK/docker.log" |
  grep -F -- " -v $BATCH_ROOT/data/controller:/data -v $controller_db:/data/gene.sqlite3:ro " >/dev/null ||
  fail 'WAL recovery did not bind the read-only DB file inside the writable directory'
journal_has done:w5_purge
journal_has intent:w5_old_start
# Simulate interruption after the durable timestamp but before old-start intent.
started_marker=$(grep '^w5:restore_started:' "$JOURNAL")
before_purges=$(grep -c 'python - /controller-data/gene.sqlite3' "$MOCK/docker.log" || true)
sed -i '/^intent:w5_old_start$/d' "$JOURNAL"
MOCK_W5_OLD_START_FAIL=1 run 1 rollback-fri 0
journal_has intent:w5_old_start
[[ $(grep -c '^w5:restore_started:' "$JOURNAL") == 1 ]] || fail 'old-start retry duplicated the timestamp'
[[ $(grep '^w5:restore_started:' "$JOURNAL") == "$started_marker" ]] || fail 'old-start retry changed the timestamp'
[[ $(grep -c 'python - /controller-data/gene.sqlite3' "$MOCK/docker.log" || true) == "$before_purges" ]] || fail 'timestamp retry repeated purge'
# Invalid or misplaced markers refuse before service, purge, pin, receipt, or DB effects.
cp "$JOURNAL" "$MOCK/valid-start-journal"
before_marker_effects=$(w5_effect_count)
before_marker_pins=$(sha256sum "$BATCH_FRI_ROOT/release.env")
before_marker_receipt=$(sha256sum "$BATCH_FRI_ROOT/release.json")
before_marker_db=$(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3")
for fault in malformed duplicate misplaced; do
  python3 - "$JOURNAL" "$MOCK/valid-start-journal" "$fault" <<'PY'
from pathlib import Path
import sys
path, saved, fault = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
lines = saved.read_text().splitlines()
index = next(i for i, line in enumerate(lines) if line.startswith('w5:restore_started:'))
if fault == 'malformed':
    lines[index] = 'w5:restore_started:invalid'
elif fault == 'duplicate':
    lines.append(lines[index])
else:
    marker = lines.pop(index)
    lines.insert(lines.index('done:w5_purge'), marker)
path.write_text('\n'.join(lines)+'\n')
PY
  run 1 rollback-fri 0
  [[ $(w5_effect_count) == "$before_marker_effects" ]] || fail "$fault timestamp caused a service or purge effect"
  [[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_marker_pins" ]] || fail "$fault timestamp changed Fri pins"
  [[ $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_marker_receipt" ]] || fail "$fault timestamp changed the receipt"
  [[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_marker_db" ]] || fail "$fault timestamp changed the database"
done
cp "$MOCK/valid-start-journal" "$JOURNAL"
before_starts=$(grep -c '^start ' "$MOCK/docker.log" || true)
before_db=$(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3")
before_pins=$(sha256sum "$BATCH_FRI_ROOT/release.env")
before_effects=$(w5_effect_count)
# After durable old-start intent, candidate pins and receipt are independently refused.
cp "$BATCH_FRI_ROOT/release.env" "$MOCK/old-start-env"
cp "$BATCH_FRI_ROOT/release.json" "$MOCK/old-start-record"
PYTHONPATH="$REPO/src" "$GENE_PY" - "$BATCH_FRI_ROOT" "$BATCH_ROOT" "$F" <<'PY'
import sys
from gene.fri_release import FriRelease
release = FriRelease(sys.argv[1], sys.argv[2])
release.env.write_bytes(release.environment(sys.argv[3]))
PY
candidate_env=$(sha256sum "$BATCH_FRI_ROOT/release.env")
before_receipt=$(sha256sum "$BATCH_FRI_ROOT/release.json")
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'candidate pins after old-start caused an effect'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$candidate_env" ]] || fail 'candidate pins were rewritten on refusal'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_receipt" ]] || fail 'candidate pins changed the receipt'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'candidate pins changed the database'
cp "$MOCK/old-start-env" "$BATCH_FRI_ROOT/release.env"
python3 - "$BATCH_FRI_ROOT/release.json" "$ST" "$F" "$OLD_F" <<'PY'
import json, sys
path, stage, target, old = sys.argv[1:]
open(path, 'w').write(json.dumps({'sha': target, 'previous': old, 'legacy_sha': None, 'backup': stage, 'at': 0}))
PY
candidate_receipt=$(sha256sum "$BATCH_FRI_ROOT/release.json")
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'candidate receipt after old-start caused an effect'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_pins" ]] || fail 'candidate receipt changed Fri pins'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$candidate_receipt" ]] || fail 'candidate receipt was rewritten on refusal'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'candidate receipt changed the database'
cp "$MOCK/old-start-record" "$BATCH_FRI_ROOT/release.json"
python3 - "$JOURNAL" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
lines = path.read_text().splitlines()
at = lines.index('done:w5_purge')
lines[at:at] = ['done:w5_embedded_healthy', 'intent:w5_red_rebind']
lines += ['intent:w5_red_restore', 'w5:red_restored:'+'0'*63+'7']
path.write_text('\n'.join(lines)+'\n')
PY
before_receipt=$(sha256sum "$BATCH_FRI_ROOT/release.json")
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'restored Red identity drift caused an effect'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_pins" ]] || fail 'restored Red identity drift changed Fri pins'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.json") == "$before_receipt" ]] || fail 'restored Red identity drift changed the receipt'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'restored Red identity drift changed the database'
sed -i '/^done:w5_embedded_healthy$/d; /^intent:w5_red_rebind$/d; /^intent:w5_red_restore$/d; /^w5:red_restored:/d' "$JOURNAL"
reporting_mount volume "$BATCH_ROOT/data/controller/gene.sqlite3-wal" || fail 'sidecar mount setup failed'
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'overlapping volume caused an old-start retry effect'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'overlapping volume changed the database'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_pins" ]] || fail 'overlapping volume changed Fri pins'
reporting_mount bind "$BATCH_ROOT/data/red" || fail 'unrelated mount reset failed'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
state['containers']['gene-controller-1']['configured_ports'] = {
    '8787/tcp': [{'HostIp': '127.0.0.2', 'HostPort': '8787'}]}
json.dump(state, open(path, 'w'))
PY
run 1 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'mismatched stopped controller binding caused an effect'
[[ $(sha256sum "$BATCH_FRI_ROOT/release.env") == "$before_pins" ]] || fail 'mismatched binding changed Fri pins'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
del state['containers']['gene-controller-1']['configured_ports']
json.dump(state, open(path, 'w'))
PY
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
state['containers']['fri-runtime-1']['id'] = 'f'*64
json.dump(state, open(path, 'w'))
PY
run 1 rollback-fri 0
[[ $(grep -c '^start ' "$MOCK/docker.log" || true) == "$before_starts" ]] || fail 'unknown writer caused an old start'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'unknown writer changed the database'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
state['containers']['fri-runtime-1']['id'] = 'd'*64
state['containers']['fri-runtime-1'].update(running=True, status='running')
json.dump(state, open(path, 'w'))
PY
run 1 rollback-fri 0
[[ $(grep -c '^start ' "$MOCK/docker.log" || true) == "$before_starts" ]] || fail 'running new writer caused an old start'
[[ $(sha256sum "$BATCH_ROOT/data/controller/gene.sqlite3") == "$before_db" ]] || fail 'running writer changed the database'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
path = sys.argv[1]
state = json.load(open(path))
state['containers']['fri-runtime-1'].update(running=False, status='exited')
json.dump(state, open(path, 'w'))
PY
MOCK_W5_HEALTH_SEQUENCE=1 run 0 rollback-fri 0
journal_has done:w5_purge
journal_has done:w5_old_healthy
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'old recovery retained ownership'
before_effects=$(w5_effect_count)
run 0 rollback-fri 0
[[ $(w5_effect_count) == "$before_effects" ]] || fail 'repeat recovery made a service or purge change'
as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'current database row changed'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    assert db.execute('SELECT value FROM w5_retained').fetchall() == [('preserved',)]
PY
run 1 fri 0
python3 - "$JOURNAL" "$MOCK/docker.log" <<'PY' || fail 'transition ordering failed'
import sys
journal, log = (open(path).read() for path in sys.argv[1:])
assert journal.index('intent:w5_first_stop') < journal.index('done:w5_old_stopped') < journal.index('intent:w5_embedded_start')
assert 'w5:embedded:'+'d'*64 in journal
assert '-f ' in log and 'fri-embedded.yml up -d --no-deps --pull never --force-recreate runtime' in log
controller, red, _ = next(line.split(':')[2:] for line in journal.splitlines() if line.startswith('w5:old:'))
assert log.rindex('start '+controller) < log.index('w5 controller sample failed') < log.index('w5 controller sample passed')
assert log.index('w5 controller sample passed') < log.index('fri-compose.yml up') < log.index('start '+red)
assert 'stop '+'8'*64 not in log
PY
cat "$MOCK/w5-image-boundary.log"
finish
