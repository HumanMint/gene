# shellcheck shell=bash
# Gene releases on a host that is already embedded (the controller lives in Fri): only Red and the source move, the standalone
# controller never starts, Fri is untouched by a Gene-only release, and a rollback puts Red back on the embedded controller.
export MOCK_W5=1 MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~2) BATCH_TARGET_TOPOLOGY=embedded
. "$(dirname "$0")/common.sh"
NEW_G=$G MID_G=$(git -C "$REPO" rev-parse HEAD~1) G=$OLD_G ST=$BATCH_ROOT/staging/batch-$OLD_G-$F JOURNAL=$BATCH_ROOT/staging/batch-$OLD_G-$F/journal  # the cutover keeps Gene
fri_id() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["containers"]["fri-runtime-1"]["id"])' "$MOCK/docker.json"; }
host_is() {  # gene fri [same-fri-container]: the host runs these as one embedded pair: Red on the embedded URL, no standalone controller
  python3 - "$(bash "$S" status "$G" "$F" 2>/dev/null | head -1)" "$MOCK/docker.json" "$BATCH_ROOT" "$1" "$2" "${3:-}" <<'PY' || fail "the host is not embedded on Gene ${1:0:7}, Fri ${2:0:7}"
import json, sys
s, docker, root, gene, fri, container = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), *sys.argv[3:7]
containers, images = docker['containers'], docker['images']
red = containers['gene-red-1']
checks = (s['gene_env']['GENE_RELEASE_SHA'] == gene and s['settings']['active_sha'] == gene and s['fri_record_sha'] == fri
          and open(root+'/source/.release-sha').read().strip() == gene)
sys.exit(0 if (checks and red['running'] and red['red_embedded'] and red['image'] == images['gene-runtime:'+gene]['id']
               and containers['fri-runtime-1']['image'] == images['fri-runtime:'+fri]['id']
               and (not container or containers['fri-runtime-1']['id'] == container)
               and not containers['gene-controller-1']['running'] and s['controller']['http'] == '200') else 1)
PY
}
cutover() { prep; run 0 gene 0; run 0 fri 0; run 0 evals 0; run 0 verify-off 0; run 0 resume 0; run 0 cleanup 0; }
batch() {  # gene fri: the next day's batch for this pair, from baseline to resume
  G=$1 F=$2 ST=$BATCH_ROOT/staging/batch-$1-$2 JOURNAL=$BATCH_ROOT/staging/batch-$1-$2/journal; next_day
  run 0 baseline 0; upload; for phase in stage rehearse drain gene fri evals verify-off resume; do run 0 "$phase" 0; done
}
cutover; FIRST_F=$F; container=$(fri_id)
next_day; OLD_F=$FIRST_F
batch "$MID_G" "$FIRST_F"  # embedded -> embedded, Gene only: Red and the source move, Fri's container is never recreated
python3 -c 'import json, sys; m = json.load(open(sys.argv[1])); assert (m["source_topology"], m["target_topology"], m["downgrades"]) == ("embedded", "embedded", "")' "$ST/manifest.json" ||
  fail 'the manifest records no embedded -> embedded release'
host_is "$G" "$F" "$container"
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'the standalone controller or a development unit was started'
[[ ! -e $ST/fri.tar && $(grep -c 'project-name gene.* up .*controller' "$MOCK/docker.log") == 0 ]] || fail 'a Gene-only release touched Fri or started the controller'
grep -q 'project-name gene.*red-embedded.yml.* up ' "$MOCK/docker.log" || fail 'Red was recreated without the embedded overlay'
python3 -c 'import json, sys; assert json.load(open(sys.argv[1])) == {"topology": "embedded", "stage": sys.argv[2]}' "$BATCH_FRI_ROOT/w5-owner.json" "$ST" || fail 'owner'
run 0 rollback-gene 0; journal_has gene_rolled_back; run 0 resume-old 0
host_is "$OLD_G" "$FIRST_F" "$container"
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'the standalone controller or a development unit was started'; units down

# Gene and Fri together (another Gene: a rolled-back release's cogs stay), then a rollback that restores Fri first and Red second.
SECOND_F=1111111111111111111111111111111111111111
batch "$NEW_G" "$SECOND_F"
host_is "$G" "$F"
run 0 rollback-gene 0; run 0 resume-old 0
host_is "$OLD_G" "$FIRST_F"; units down
! grep -q '^start' "$MOCK/docker.log" "$MOCK/systemctl.log" || fail 'the standalone controller or a development unit was started'

# The embedded host never goes back to a separate controller, and unknown topologies are refused before any effect.
before=$(wc -l < "$MOCK/docker.log")
BATCH_TARGET_TOPOLOGY=separate run 1 baseline 0; output_has 'never goes back'
BATCH_TARGET_TOPOLOGY=bogus run 1 baseline 0; output_has 'unknown target topology'
[[ $(wc -l < "$MOCK/docker.log") == "$before" ]] || fail 'a refused topology had effects'
finish
