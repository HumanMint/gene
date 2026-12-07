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
finish
