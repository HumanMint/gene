# shellcheck shell=bash
# The embedded-controller switch end to end with the real FriRelease on a mock host (FRI_REPO is the Fri checkout under test;
# without src/fri/state/embed.py a stand-in opens the database): forward, evals, close, rollback, then a window close.
export MOCK_W5=1 MOCK_OLD_G=G BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
DB=$BATCH_ROOT/data/controller/gene.sqlite3
effects() { grep -Ec '^(stop |start |compose )|fri_eval' "$MOCK/docker.log" || true; }
sql() { as_owner "$GENE_PY" -c 'import json, sqlite3, sys; print(json.dumps(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchall()))' "$DB" "$1"; }
retained() { sql 'SELECT * FROM chat_turns'; sql 'SELECT * FROM chat_turn_withdrawals'; }
hashes() { sha256sum "$BATCH_FRI_ROOT"/release.{env,json}; }
pinned() {  # Compose used only the manifest's image IDs, in switch order
  python3 - "$ST/manifest.json" "$MOCK/docker.log" "$@" <<'PY' || fail "Compose images differ from the manifest's: $*"
import json, sys
pins = json.load(open(sys.argv[1])); old, new = pins['old'], pins['new']['fri']['id']
want = {'embedded': f"fri/runtime {new}", 'red': f"gene/red {old['runtime']['id']}", 'fri': f"fri/runtime {old['fri']['id']}"}
used = [line.split(' ', 2)[2].strip() for line in open(sys.argv[2]) if line.startswith('compose image ')]
assert used == [want[k] for k in sys.argv[3:]], used
PY
}
forward() { prep; run 0 gene 0; run 0 fri 0; for step in staged rehearsed done:w5_receipt fri_switched; do journal_has "$step"; done; }

inode=$(stat -c %i "$DB")
forward
want=real; [[ -f $FRI_REPO/src/fri/state/embed.py ]] || want=fallback
[[ $(tr '\n' ' ' < "$MOCK/w5-boundary.log") == "rehearsal $want live $want " ]] || fail 'real/stand-in boundary differs from the checkout'
awk '/fri.state.embed/ {a = NR} /from gene.api import create_app/ && a {b = NR} END {exit !(a && b > a)}' "$MOCK/docker.log" || fail 'rehearsal order'
pinned embedded red
awk '/^stop / {n++} /fri-embedded\.yml/ && / up / {exit !(n == 3)}' "$MOCK/docker.log" || fail 'Red, Fri and the controller must stop before embedded Fri starts'
[[ -f $BATCH_FRI_ROOT/w5-owner.json && ! -e $ST/gene.tar ]] || fail 'owner missing'
# Foreign batches, standalone Fri releases and premature closes refuse without touching anything.
before=$(effects)
BATCH_ATTEMPT=1 run 1 baseline 0
BATCH_ATTEMPT=1 run 1 evals 0
run 1 verify-off 0
run 1 resume 0
out=$(PYTHONPATH=$REPO/src "$GENE_PY" -c 'from gene.fri_release import FriRelease; import sys; FriRelease(sys.argv[1], sys.argv[2]).deploy("f" * 40)' \
  "$BATCH_FRI_ROOT" "$BATCH_ROOT" 2>&1)
[[ $out == *journal-owned* ]] || fail "a standalone Fri release ran beside the owner: ${out: -300}"
[[ $(effects) == "$before" ]] || fail 'a refusal had effects'
# Receipt drift refuses before the evals reset anything; a failed eval invalidates the earlier verify-off.
cp "$BATCH_FRI_ROOT/release.json" "$MOCK/new-receipt"; echo '{"sha":"unrelated"}' > "$BATCH_FRI_ROOT/release.json"
files=$(hashes); before=$(effects); run 1 evals 0
[[ $(hashes) == "$files" && $(effects) == "$before" ]] || fail 'receipt drift had effects'
cp "$MOCK/new-receipt" "$BATCH_FRI_ROOT/release.json"
run 0 evals 0; run 0 verify-off 0
MOCK_EVAL_FAIL=sass run 1 evals 0
EVALS_ACCEPTED='synthetic accepted failure' run 0 accept-evals 0
at 2026-10-28T07:31:00-07:00
run 4 resume 0
run 0 verify-off 0; run 0 resume 0
journal_has resumed; units down
[[ -f $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'the close discarded the owner'
as_owner "$GENE_PY" -c 'import sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute("INSERT INTO chat_turns(id,guild_id,channel_id,user_id,input,reply,model,effort,at) VALUES (1,\"g\",\"c\",\"u\",\"i\",\"r\",\"m\",\"e\",1)"); db.execute("INSERT INTO chat_turn_withdrawals VALUES (\"g\",\"u\",\"message\",1)"); db.commit()' "$DB" || fail 'row setup'
rows=$(retained); at 2026-10-28T04:05:00-07:00
# Retagging an old image refuses before anything stops.
for kind in runtime fri; do
  before=$(effects); files=$(hashes); cp "$JOURNAL" "$MOCK/journal"
  python3 - "$MOCK/docker.json" "$ST/manifest.json" "$kind" retag <<'PY'
import json, sys
state, pins = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
state['images'][pins['old'][sys.argv[3]]['tag']]['id'] = 'sha256:retagged'
json.dump(state, open(sys.argv[1], 'w'))
PY
  run 1 rollback-fri 0
  [[ $(effects) == "$before" && $(hashes) == "$files" ]] && cmp -s "$MOCK/journal" "$JOURNAL" || fail "$kind retag had effects"
  python3 - "$MOCK/docker.json" "$ST/manifest.json" "$kind" <<'PY'
import json, sys
state, pins = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
state['images'][pins['old'][sys.argv[3]]['tag']]['id'] = pins['old'][sys.argv[3]]['id']
json.dump(state, open(sys.argv[1], 'w'))
PY
done
run 0 rollback-fri 0
[[ $(stat -c %i "$DB") == "$inode" ]] || fail 'the database was replaced'
[[ $(retained) == "$rows" ]] || fail 'retained rows changed'
python3 - "$ST/w5-original.json" "$BATCH_ROOT" "$BATCH_FRI_ROOT" <<'PY' || fail 'original files were not restored byte for byte'
import base64, json, sys
files = json.load(open(sys.argv[1]))['files']; root, fri = sys.argv[2:]
paths = {'gene_compose': root+'/source/ops/compose.yml', 'fri_compose': root+'/source/ops/fri-compose.yml', 'gene_env': root+'/release.env',
         'fri_env': fri+'/release.env', 'fri_record': fri+'/release.json', 'fri_install': fri+'/install.json'}
assert all(open(paths[k], 'rb').read() == base64.b64decode(v) for k, v in files.items())
PY
journal_has done:w5_old_healthy; units down; pinned embedded red fri red
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json ]] || fail 'rollback kept the owner'
expect old true down
before=$(effects); run 0 rollback-fri 0
[[ $(effects) == "$before" ]] || fail 'a repeat rollback changed containers'
run 1 evals 0; run 0 resume-old 0; expect old true down
! grep -q '^start' "$MOCK/systemctl.log" || fail 'a development unit was started'
# A fresh switch whose window closes during the evals rolls back and resumes the old release.
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || { cat "$MOCK.setup.log"; fail 'mock host reset failed'; finish; }
at 2026-10-28T04:05:00-07:00; forward
at 2026-10-28T07:28:00-07:00
printf '#!/usr/bin/env bash\n[[ $1 == exec && $5 == fri.fri_eval ]] || exit 1\necho "$(/bin/date -d 2026-10-28T07:30:10-07:00 +%%s) $(/bin/date +%%s)" > "%s/clock"\n' "$MOCK" > "$MOCK/on-docker"
chmod +x "$MOCK/on-docker"
run 1 evals 0
journal_has done:w5_old_healthy; journal_has resumed_old; journal_lacks evals_ran
[[ ! -e $BATCH_FRI_ROOT/w5-owner.json && $(grep -c 'python -m fri.fri_eval' "$MOCK/docker.log") == 1 ]] || fail 'window recovery'
! grep -q '^start' "$MOCK/systemctl.log" || fail 'a development unit was started'
units down
finish
