# shellcheck shell=bash
# A release from baseline to cleanup: the production-action log says what each phase changed and when.
. "$(dirname "$0")/common.sh"
release
expect new
run 0 cleanup 1
python3 - "$BATCH_ROOT/production-actions.jsonl" "$G" "$F" "$OLD_G" "$OLD_F" <<'PY' || fail 'production-action log'
import json, sys
rows = {json.loads(line)['action']: json.loads(line) for line in open(sys.argv[1])}
G, F, OLD_G, OLD_F = sys.argv[2:6]
gene, fri = rows['batch-release gene'], rows['batch-release fri']
assert gene['before'] == {'gene': OLD_G, 'fri': OLD_F} and gene['after'] == {'gene': G, 'fri': OLD_F}, gene
assert fri['after'] == {'gene': G, 'fri': F} and isinstance(gene['restart_s'], int) and isinstance(fri['restart_s'], int)
assert all(row['outcome'] == 'ok' and row['tz'] == 'America/Los_Angeles' for row in rows.values()), rows
keys = {'at', 'tz', 'actor', 'trigger', 'action', 'reason', 'before', 'after', 'duration_s', 'restart_s', 'outcome', 'exception'}
assert all(keys <= set(row) for row in rows.values()), rows
assert all(row['exception'] is None for row in rows.values())
PY
finish
