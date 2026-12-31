# shellcheck shell=bash
# The script is killed between the two source renames, so no source is installed, and Fri is down: rollback-gene checks
# Fri's private input with the source in the backup, and the old Gene and Fri come back healthy.
. "$(dirname "$0")/common.sh"
prep
mkdir -p "$MOCK/killbin"
cat > "$MOCK/killbin/python3" <<'X'
#!/usr/bin/env bash
/usr/bin/python3 "$@" || exit
if [[ ${2:-} == "$BATCH_ROOT/source" && ${3:-} == */installed-source ]]; then kill -9 $PPID; fi
X
chmod +x "$MOCK/killbin/python3"
PATH=$MOCK/killbin:$PATH run 137 gene 1
journal_has intent:source_swap; journal_lacks intent:env
[[ ! -e $BATCH_ROOT/source ]] || fail 'the source is still there'
python3 - "$MOCK/docker.json" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
state['containers']['fri-runtime-1']['running'] = False
json.dump(state, open(sys.argv[1], 'w'))
PY
run 0 rollback-gene 3
journal_has fri_restored
expect old
run 0 resume-old 1
expect old
finish
