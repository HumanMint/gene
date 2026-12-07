#!/usr/bin/env bash
# Interrupted start: classify the writer before any future recovery transition.
export MOCK_OLD_G=G MOCK_REAL_FRI_RELEASE=1
. "$(dirname "$0")/common.sh"
PYTHONPATH="$REPO/src" "$GENE_PY" - "$MOCK" "$BATCH_ROOT" "$BATCH_FRI_ROOT" <<'PY' || fail 'writer-state witness failed'
import json, os, sys
from pathlib import Path
from gene.fri_release import FriRelease

mock, gene, fri = map(Path, sys.argv[1:])
assert gene.resolve().is_relative_to(mock.resolve()) and fri.resolve().is_relative_to(mock.resolve())
path = mock/'docker.json'
data = json.loads(path.read_text())
for i, container in enumerate(data['containers'].values(), 1):
    container['id'] = f'{i:064x}'
writer = data['containers']['fri-runtime-1']
writer.update(image='sha256:'+'a'*64, running=False, status='exited', restarting=False)
path.write_text(json.dumps(data))
release = FriRelease(fri, gene)
name, image, ident = 'fri-runtime-1', writer['image'], writer['id']

def refused(**kwargs):
    try:
        release.writer_state(name, image, ident, **kwargs)
    except (ValueError, RuntimeError):
        return
    raise AssertionError('writer state unexpectedly accepted')

# Matching exited writer.
assert release.writer_state(name, image, ident) == 'stopped'
# Inspect failure while the matching writer may still be active must refuse.
writer.update(running=True, status='running')
path.write_text(json.dumps(data))
os.environ['MOCK_WRITER_INSPECT_FAIL'] = '1'
refused(allow_absent=True)
del os.environ['MOCK_WRITER_INSPECT_FAIL']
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
