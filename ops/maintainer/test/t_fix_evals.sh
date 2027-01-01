# shellcheck shell=bash
# A Gene-only release: evals counts as passed without the suites only for the trigger fri-fix, exactly, and only while the
# new and old Fri are the same image.
export MOCK_OLD_F=F
. "$(dirname "$0")/common.sh"
fri_image() {  # tag id: what the manifest records as the new Fri
  python3 - "$ST/manifest.json" "$1" "$2" <<'PY'
import json, sys
path, tag, image = sys.argv[1:4]
manifest = json.load(open(path))
manifest['new']['fri'] = {'tag': tag, 'id': image}
json.dump(manifest, open(path, 'w'))
PY
}
suites() { grep -c '^exec .*fri.fri_eval' "$MOCK/docker.log" || true; }
prep; run 0 gene 0; run 0 fri 0
for trigger in '' maintainer fri-fix-2 FRI-FIX; do
  BATCH_TRIGGER=$trigger MOCK_EVAL_FAIL=sass run 1 evals 0; journal_lacks evaluated
done
fri_image "fri-runtime:$(printf '2%.0s' {1..40})" sha256:stalefri
BATCH_TRIGGER=fri-fix MOCK_EVAL_FAIL=sass run 1 evals 0; journal_lacks evaluated
fri_image "fri-runtime:$F" sha256:oldfri
before=$(suites); (( before == 15 )) || fail "$before suites ran, expected 15"
export BATCH_TRIGGER=fri-fix
run 0 evals 1; output_has 'evals not run'
journal_has evaluated
[[ $(suites) == "$before" ]] || fail 'a suite ran'
tail -n 1 "$BATCH_ROOT/production-actions.jsonl" | python3 -c 'import json, sys
row = json.loads(sys.stdin.read())
assert (row["action"], row["trigger"], row["outcome"]) == ("batch-release evals", "fri-fix", "ok") and "evals not run" in row["note"], row' || fail 'the action log does not say why'
run 0 verify-off 0; run 0 resume 0
expect new
finish
