# shellcheck shell=bash
# What a Fri release refuses without touching a container, a pin or a record: private controller input that is not as
# approved, a Fri record from outside the recorded pair, and a rollback image whose tag now names another build.
export MOCK_OLD_G=G
. "$(dirname "$0")/common.sh"
snapshot() { grep -Ec '^(stop |start |compose )' "$MOCK/docker.log" || true; sha256sum "$BATCH_FRI_ROOT"/release.{env,json} "$BATCH_FRI_ROOT/w5-owner.json" "$JOURNAL"; }
refused() {  # phase text: the phase refuses, says why and changes nothing
  local before; before=$(snapshot)
  run 1 "$1" 0; output_has "$2"
  [[ $(snapshot) == "$before" ]] || fail "$1 had effects"
}
prep; run 0 gene 0
echo GENE_WORKER_TOKEN=synthetic-forbidden >> "$BATCH_FRI_ROOT/embedded.env"
cp "$BATCH_FRI_ROOT/release.env" "$MOCK/old-pins"
run 1 fri 0; output_has 'embedded private input refused'
journal_lacks intent:fri; journal_lacks intent:embedded_claim; cmp -s "$MOCK/old-pins" "$BATCH_FRI_ROOT/release.env" || fail 'the pins changed'
expect old
sed -i '$d' "$BATCH_FRI_ROOT/embedded.env"
run 0 fri 0; run 0 evals 0; run 0 verify-off 0

cp "$BATCH_FRI_ROOT/release.json" "$MOCK/record"; echo '{"sha": "unrelated"}' > "$BATCH_FRI_ROOT/release.json"
refused resume 'new release is not consistent: fri_record'
refused rollback-fri 'outside the recorded old/new pair (fri release.json)'
cat "$MOCK/record" > "$BATCH_FRI_ROOT/release.json"
run 0 resume 0; expect new

retag() {  # kind id: the old image's tag names this image
  python3 - "$MOCK/docker.json" "$ST/manifest.json" "$1" "$2" <<'PY'
import json, sys
state, pins = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
state['images'][pins['old'][sys.argv[3]]['tag']]['id'] = sys.argv[4]
json.dump(state, open(sys.argv[1], 'w'))
PY
}
for kind in runtime fri; do
  retag "$kind" sha256:retagged
  refused rollback-fri 'changed since it was recorded'
  retag "$kind" "sha256:old$kind"
done
run 0 rollback-fri 0; run 0 resume-old 0; expect old
finish
