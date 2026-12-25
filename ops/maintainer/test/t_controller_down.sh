# shellcheck shell=bash
# After resume the new Fri dies, and the controller with it: the rollback works without either.
. "$(dirname "$0")/common.sh"
release
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
st = json.load(open(sys.argv[1]))
st['containers']['fri-runtime-1']['running'] = False
json.dump(st, open(sys.argv[1], 'w'))
PY
run 0 rollback-gene 3
journal_has done:downgrade
expect old
run 0 resume-old 1
expect old
finish
