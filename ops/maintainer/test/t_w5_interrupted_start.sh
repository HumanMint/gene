#!/usr/bin/env bash
# Interrupted start: classify the old DB writer and preserve the original bundle.
export MOCK_OLD_G=G MOCK_REAL_FRI_RELEASE=1
. "$(dirname "$0")/common.sh"
PYTHONPATH="$REPO/src" "$GENE_PY" - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" "$OLD_G" "$OLD_F" <<'PY' || fail 'writer-state witness failed'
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
    return release.prepare_original(bundle, name, image, old_fri, expected)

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
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || fail 'mock host reset failed'
cp "$REPO/ops/fri-embedded.yml" "$BATCH_ROOT/source/ops/fri-embedded.yml"
BATCH_TARGET_TOPOLOGY=embedded run 0 baseline 0
PYTHONPATH="$REPO/src" "$GENE_PY" - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" "$ST" "$OLD_G" "$OLD_F" "$F" <<'PY' || fail 'embedded fixture failed'
import json, os, sys
from pathlib import Path
mock, root, fri, stage = map(Path, sys.argv[1:5])
old_g, old_f, target = sys.argv[5:8]
state_file = mock/'docker.json'
state = json.loads(state_file.read_text())
runtime, old_image, new_image = ('sha256:'+ch*64 for ch in 'abc')
state['images']['gene-runtime:'+old_g]['id'] = runtime
state['images']['fri-runtime:'+old_f]['id'] = old_image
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
printf '{"stage":"foreign"}\n' > "$BATCH_FRI_ROOT/w5-owner.json"
run 1 fri 0
rm "$BATCH_FRI_ROOT/w5-owner.json"
MOCK_WRITER_INSPECT_FAIL=1 run 1 fri 0
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'inspect failure claimed ownership'
run 1 fri 0
journal_has intent:w5_first_stop
journal_has done:w5_old_stopped
journal_has intent:w5_embedded_start
[[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'missing topology ownership'
run 1 rollback-fri 0
run 1 fri 0
python3 - "$JOURNAL" "$MOCK/docker.log" <<'PY' || fail 'transition ordering failed'
import sys
journal, log = (open(path).read() for path in sys.argv[1:])
assert journal.index('intent:w5_first_stop') < journal.index('done:w5_old_stopped') < journal.index('intent:w5_embedded_start')
assert '-f ' in log and 'fri-embedded.yml up -d --no-deps --pull never --force-recreate runtime' in log
PY
finish
