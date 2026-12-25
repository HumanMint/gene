# shellcheck shell=bash
# gene #121 round 1: a deployment lands during rollback-gene's fence beside a Fri record from outside the recorded
# pair, so the fence stays for the operator to reconcile. With the Fri record put back, only the deployment is left:
# a repeated rollback-gene, which has still changed nothing but its fence, resumes development as it is, at the
# deployed Gene.
export MOCK_SEPARATE=1
. "$(dirname "$0")/common.sh"
H=$(printf 'e%.0s' {1..40})
release
run 0 rollback-gene 0; run 0 resume-old 0
expect old false up
fenced() {  # the rollback stopped with development fenced and nothing resumed as it is
  units down
  [[ $(setting paused) == true ]] || fail 'development is not paused'
  journal_lacks intent:abort
}
# A deployment of H over the old release lands during its fence, beside a third Fri record.
cp "$BATCH_FRI_ROOT/release.json" "$MOCK/fri-record"
deployment_in_flight job-2 "$H" "$OLD_G"
on_sleep <<X
deployment_lands job-2 $H $OLD_G
echo '{"sha": "$(printf 'f%.0s' {1..40})", "previous": "$OLD_F"}' > "$BATCH_FRI_ROOT/release.json"
X
run 1 rollback-gene 3
[[ -e $MOCK/on-sleep.ran ]] || fail 'the deployment never finished during the fence'
output_has 'outside the recorded old/new pair (fri release.json, release.env, release settings); reconcile by hand'
fenced
cat "$MOCK/fri-record" > "$BATCH_FRI_ROOT/release.json"  # The operator puts the Fri record back.
run 1 rollback-gene 3
output_has "a deployment moved Gene to ${H:0:7}"
output_has "resuming development as it is, at Gene ${H:0:7}"
output_has 'nothing was rolled back'
journal_has intent:abort
[[ $(tail -n 1 "$JOURNAL") == resumed_old ]] || fail 'the stop was not restored'
units up
[[ $(setting paused) == false ]] || fail 'development was left paused'
[[ $(setting active_sha) == "$H" ]] || fail 'the active release is no longer H'
grep -qx "GENE_RELEASE_SHA=$H" "$BATCH_ROOT/release.env" || fail 'release.env no longer names H'
run 0 resume-old 2  # A repeat stays at H.
output_has 'already resumed development as it is'
units up
finish
