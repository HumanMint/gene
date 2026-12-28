# shellcheck shell=bash
# Gene is moved by hand while rollback-fri's fence waits: it refuses with Fri and Red still running, and coding held.
# Once Gene is put back, a repeated resume frees coding, and the rollback finishes too.
export MOCK_OLD_G=G
. "$(dirname "$0")/common.sh"
release
job_in_flight job-f building
on_sleep <<X
job_fails job-f
sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$(printf 'c%.0s' {1..40})/" "$BATCH_ROOT/release.env"
X
before=$(sha256sum < "$MOCK/docker.json")
run 1 rollback-fri 3
[[ -e $MOCK/on-sleep.ran ]] || fail 'the fence never waited'
output_has 'nothing was changed but the fence'
[[ $before == "$(sha256sum < "$MOCK/docker.json")" ]] || fail 'the refused rollback changed a container'
journal_lacks intent:rollback; hold_is "${ST##*/}"
sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$G/" "$BATCH_ROOT/release.env"
run 0 resume 1; output_has 'already resumed'; hold_is ''
[[ $(grep -E '^(intent:.*|resumed)$' "$JOURNAL" | tail -n 1) == resumed ]] || fail 'the repeated resume left an intent open'
run 0 rollback-fri 1; run 0 resume-old 1
expect old
finish
