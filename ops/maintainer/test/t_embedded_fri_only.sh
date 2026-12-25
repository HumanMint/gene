# shellcheck shell=bash
# A Fri-only release on a host whose controller lives in Fri: its recovery stays journal-owned, never starts the standalone
# controller or a development unit, and rolls back. So does one whose new Fri fails to start, or starts and never connects.
export MOCK_OLD_G=G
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
owner_is() {  # stage: w5-owner.json names it, and only root can read it
  python3 - "$BATCH_FRI_ROOT/w5-owner.json" "$1" <<'PY' || fail "w5-owner.json does not name $1"
import json, os, sys
sys.exit(0 if json.load(open(sys.argv[1])) == {'topology': 'embedded', 'stage': sys.argv[2]} and not os.stat(sys.argv[1]).st_mode & 0o177 else 1)
PY
}
steady_release() { run 0 baseline 0; upload; for phase in stage rehearse drain gene fri; do run 0 "$phase" 0; done; }

embedded_is "$OLD_F"; steady_release
python3 -c 'import json, sys; m = json.load(open(sys.argv[1])); assert (m["source_topology"], m["target_topology"], m["downgrades"]) == ("embedded", "embedded", "")' "$ST/manifest.json" ||
  fail 'the manifest records no embedded -> embedded release'
owner_is "$ST"; embedded_is "$F"; journal_has intent:embedded_claim; journal_has fri_switched
! grep -q '^start' "$MOCK/docker.log" || fail 'the standalone controller or an old container was started'
[[ $(grep -c 'stop gene-' "$MOCK/docker.log") == 0 ]] || fail 'a Gene container was stopped'
out=$(PYTHONPATH=$REPO/src "$GENE_PY" -c 'from gene.fri_release import FriRelease; import sys; FriRelease(sys.argv[1], sys.argv[2]).deploy("f" * 40)' \
  "$BATCH_FRI_ROOT" "$BATCH_ROOT" 2>&1)
[[ $out == *journal-owned* ]] || fail "a standalone Fri release ran beside the steady owner: ${out: -300}"
before=$(effects); BATCH_ATTEMPT=1 run 1 baseline 0
output_has 'journal-owned recovery'
[[ $(effects) == "$before" ]] || fail 'a foreign batch had effects beside the active owner'
run 0 evals 0; run 0 verify-off 0; run 0 resume 0; run 0 cleanup 0
owner_is "$ST"; embedded_is "$F"; units down
# After the close, the owner is settled and the same batch rolls Fri back, still without the standalone controller.
run 0 rollback-fri 0; journal_has fri_rolled_back; embedded_is "$OLD_F"; run 0 resume-old 0; embedded_is "$OLD_F"; units down
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'a container or development unit was started'

# Then a Fri that fails to start and one that starts but never connects, each on its own day: only this batch's own
# recovery runs, and it restores the old Fri.
broken() {  # fri variable=value: the Fri switch with this mock failure
  F=$1 ST=$BATCH_ROOT/staging/batch-$G-$1; JOURNAL=$ST/journal; next_day
  run 0 baseline 0; upload; for phase in stage rehearse drain gene; do run 0 "$phase" 0; done
  export "${2?}"; PROBE_WINDOW=$(( PROBE_WINDOW > 20 ? 20 : PROBE_WINDOW )) run 1 fri 1; unset "${2%%=*}"
  owner_is "$ST"; journal_has intent:fri; journal_lacks fri_switched
  before=$(effects)
  BATCH_ATTEMPT=1 run 1 baseline 0
  output_has 'journal-owned recovery'
  BATCH_ATTEMPT=1 run 1 rollback-fri 0
  [[ $(effects) == "$before" ]] || fail 'a foreign batch had effects while the owner was mid-switch'
  run 1 evals 0
  run 0 rollback-fri 0; embedded_is "$OLD_F"; run 0 resume-old 0; embedded_is "$OLD_F"; units down
}
broken 1111111111111111111111111111111111111111 MOCK_W5_START_FAIL=1
broken 2222222222222222222222222222222222222222 MOCK_BROKEN_SHA=2222222222222222222222222222222222222222
grep -q 'Fri unhealthy at 2222222.*connected' "$MOCK"/out-*-fri || fail 'the health check never failed'
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'a container or development unit was started'
finish
