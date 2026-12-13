# shellcheck shell=bash
# A Fri-only release on a host that is already embedded (the controller lives in Fri): the cutover, then embedded -> embedded
# releases whose recovery stays journal-owned, never starts the standalone controller or a development unit, and rolls back.
export MOCK_W5=1 MOCK_OLD_G=G BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
effects() { grep -Ec '^(stop |start |compose )|fri_eval' "$MOCK/docker.log" || true; }
embedded_is() {  # sha: Fri runs it as the controller, its pins, record and slot name it, and the units stay down
  python3 - "$(bash "$S" status "$G" "$F" 2>/dev/null | head -1)" "$1" "$(tr '\n' ' ' < "$MOCK/units")" <<'PY' || fail "the host is not embedded on Fri ${1:0:7}"
import json, sys
s, f, units = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
sys.exit(0 if (s['fri_env']['FRI_RELEASE_SHA'] == f and s['fri_record_sha'] == f and s['settings']['fri_active_sha'] == f
               and s['fri']['sha'] == f and s['controller']['image'] == s['fri_container']['image']
               and s['controller']['http'] == '200' and not units.strip()) else 1)
PY
}
owner_is() {  # steady|w5: the owner file's format, and which stage it names
  python3 - "$BATCH_FRI_ROOT/w5-owner.json" "$1" "$ST" <<'PY' || fail "w5-owner.json is not the $1 owner of $ST"
import json, os, sys
owner = json.load(open(sys.argv[1]))
want = {'topology': 'embedded', 'stage': sys.argv[3]} if sys.argv[2] == 'steady' else None
sys.exit(0 if (owner == want if want else set(owner) == {'stage', 'manifest', 'bundle'}) and not os.stat(sys.argv[1]).st_mode & 0o177 else 1)
PY
}
cutover() { prep; run 0 gene 0; run 0 fri 0; run 0 evals 0; run 0 verify-off 0; run 0 resume 0; run 0 cleanup 0; owner_is w5; }
second() {  # The next batch on the embedded host: Fri moves from the cutover's release to another commit, the next day
  OLD_F=$F; F=1111111111111111111111111111111111111111; ST=$BATCH_ROOT/staging/batch-$G-$F; JOURNAL=$ST/journal; next_day
}
steady_release() { run 0 baseline 0; upload; for phase in stage rehearse drain gene fri; do run 0 "$phase" 0; done; }
FIRST_OLD_F=$OLD_F FIRST_F=$F FIRST_ST=$ST

cutover; embedded_is "$F"
second; steady_release
python3 -c 'import json, sys; m = json.load(open(sys.argv[1])); assert (m["source_topology"], m["target_topology"], m["downgrades"]) == ("embedded", "embedded", "")' "$ST/manifest.json" ||
  fail 'the manifest records no embedded -> embedded release'
owner_is steady; embedded_is "$F"; journal_has intent:embedded_claim; journal_has fri_switched
! grep -q '^start' "$MOCK/docker.log" || fail 'the standalone controller or an old container was started'
[[ $(grep -c 'stop gene-' "$MOCK/docker.log") == 0 ]] || fail 'a Gene container was stopped'
out=$(PYTHONPATH=$REPO/src "$GENE_PY" -c 'from gene.fri_release import FriRelease; import sys; FriRelease(sys.argv[1], sys.argv[2]).deploy("f" * 40)' \
  "$BATCH_FRI_ROOT" "$BATCH_ROOT" 2>&1)
[[ $out == *journal-owned* ]] || fail "a standalone Fri release ran beside the steady owner: ${out: -300}"
before=$(effects); BATCH_ATTEMPT=1 run 1 baseline 0
output_has 'journal-owned recovery'
[[ $(effects) == "$before" ]] || fail 'a foreign batch had effects beside the active owner'
run 0 evals 0; run 0 verify-off 0; run 0 resume 0; run 0 cleanup 0
owner_is steady; embedded_is "$F"; units down
# After the close, the owner is settled and the same batch rolls Fri back, still without the standalone controller.
run 0 rollback-fri 0; journal_has fri_rolled_back; embedded_is "$OLD_F"; run 0 resume-old 0; embedded_is "$OLD_F"; units down
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'a container or development unit was started'

# A failed start mid-switch: only this batch's own recovery runs, and it restores the old Fri.
OLD_F=$FIRST_OLD_F F=$FIRST_F ST=$FIRST_ST JOURNAL=$FIRST_ST/journal
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || { cat "$MOCK.setup.log"; fail 'mock host reset failed'; finish; }
at 2026-10-28T04:05:00-07:00
cutover; second
run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
MOCK_W5_START_FAIL=1 run 1 fri 0
owner_is steady; journal_has intent:fri; journal_lacks fri_switched
before=$(effects)
BATCH_ATTEMPT=1 run 1 baseline 0
output_has 'journal-owned recovery'
BATCH_ATTEMPT=1 run 1 rollback-fri 0
[[ $(effects) == "$before" ]] || fail 'a foreign batch had effects while the owner was mid-switch'
run 1 evals 0
run 0 rollback-fri 0; embedded_is "$OLD_F"; run 0 resume-old 0; embedded_is "$OLD_F"; units down
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'a container or development unit was started'
finish
