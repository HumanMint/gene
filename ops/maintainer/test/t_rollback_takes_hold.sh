# shellcheck shell=bash
# A Fri-only release is live and another batch has drained. rollback-fri takes the hold over. Stopped by a change during its
# fence, it keeps the hold and the other batch goes no further; stopped midway, its claim refuses the other batch altogether.
# At the end both are closed and coding is free, with the owner's switch as they left it. Rolled back, it takes over nothing.
export MOCK_OLD_G=G
. "$(dirname "$0")/common.sh"
batch() { F=$1 ST=$BATCH_ROOT/staging/batch-$G-$1; JOURNAL=$ST/journal; }
live=$F other=1111111111111111111111111111111111111111 later=2222222222222222222222222222222222222222
owner_sets resume
release
batch "$other"; prep; run 0 gene 0; journal_has gene_recorded

batch "$live"; job_in_flight job-f building
on_sleep <<X
job_fails job-f
sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$(printf 'c%.0s' {1..40})/" "$BATCH_ROOT/release.env"
X
run 1 rollback-fri 1; output_has 'nothing was changed but the fence'
output_has "coding_held batch-$G-$live taken over from batch-$G-$other"
sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$G/" "$BATCH_ROOT/release.env"
batch "$other"; refuses fri "coding is held by another batch, batch-$G-$live"; hold_is "batch-$G-$live"

batch "$live"; MOCK_W5_START_FAIL=1 run 1 rollback-fri 1; journal_has intent:rollback; journal_lacks fri_rolled_back
batch "$other"; for phase in rollback-fri rollback-gene; do refuses "$phase" 'journal-owned recovery'; done
batch "$live"; hold_is "batch-$G-$live"
run 0 rollback-fri 0; run 0 resume-old 0; hold_is ''; expect old false

cp "$MOCK/docker.json" "$MOCK/closed.json"
batch "$other"; refuses fri 'old release is not consistent'; hold_is ''
run 0 resume-old 1; journal_has resumed_old; hold_is ''
batch "$later"; prep
batch "$live"; refuses rollback-fri "coding is held by another batch, batch-$G-$later"; hold_is "batch-$G-$later"
not_closed_beside_another_fri
batch "$other"; run 0 resume-old 0; hold_is "batch-$G-$later"  # a repeat leaves another batch's hold
python3 -c 'import json, sys; assert json.load(open(sys.argv[1]))["containers"] == json.loads(sys.argv[2])["containers"]' \
  "$MOCK/docker.json" "$(cat "$MOCK/closed.json")" || fail 'closing the overtaken batch changed a container'
[[ $(setting paused) == false ]] || fail "the owner's switch changed"
finish
