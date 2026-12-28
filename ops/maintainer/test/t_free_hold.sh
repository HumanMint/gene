# shellcheck shell=bash
# free-hold, the last way out of a hold. It refuses while resume-old still works, for a batch that isn't the holder, and
# unless the live pair is the batch's old one and healthy. It closes a batch whose resume-old refuses for good, at any hour
# and without touching a container, and the next batch goes on, also when free-hold is killed just before or after it frees.
# It also frees one whose staging folder is gone.
. "$(dirname "$0")/common.sh"
batch=${ST##*/}
refused() {  # text: free-hold refuses, says why and leaves the hold and the journal
  local before; before=$(cat "$JOURNAL")
  run 1 free-hold 1; output_has "$1"
  [[ $(cat "$JOURNAL") == "$before" ]] || fail 'the refused free-hold changed the journal'
  hold_is "$batch"
}
prep
refused 'resume-old still closes this batch'
BATCH_ATTEMPT=2 refused "release_hold is '$batch', not this batch's name"
units_refused free-hold

# The switch is killed midway and rolled back; then an image the batch recorded goes, so resume-old refuses for good.
mkdir -p "$MOCK/killbin"
cat > "$MOCK/killbin/sed" <<'X'
#!/usr/bin/env bash
case "$*" in *GENE_WORKER_IMAGE=gene-worker*) kill -9 $PPID ;; esac
exec /usr/bin/sed "$@"
X
chmod +x "$MOCK/killbin/sed"
PATH=$MOCK/killbin:$PATH run 137 gene 1
run 0 rollback-gene 0
python3 - "$MOCK/docker.json" "gene-worker:$G" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
del state['images'][sys.argv[2]]
json.dump(state, open(sys.argv[1], 'w'))
PY
run 1 resume-old 1; output_has 'changed since it was recorded'; hold_is "$batch"
cp -p "$BATCH_FRI_ROOT/release.env" "$MOCK/fri.env"
sed -i "s/^FRI_RELEASE_SHA=.*/FRI_RELEASE_SHA=$(printf 'a%.0s' {1..40})/" "$BATCH_FRI_ROOT/release.env"
refused 'live state is not the expected healthy release: fri_env'
cp -p "$MOCK/fri.env" "$BATCH_FRI_ROOT/release.env"
connected() { sed -i "s/\"guild_connected\": [a-z]*/\"guild_connected\": $1/" "$BATCH_ROOT/data/red/gene-health.json"; }
connected false
refused 'live state is not the expected healthy release: gene_health'
connected true

at 2026-10-28T08:00:00-07:00
before=$(sha256sum < "$MOCK/docker.json")
MOCK_KILL_HOLD='before free' run 137 free-hold 0; closed_as resumed_old; hold_is "$batch"
MOCK_KILL_HOLD='after free' run 137 free-hold 0; closed_as resumed_old
expect old; hold_is ''
[[ $before == "$(sha256sum < "$MOCK/docker.json")" ]] || fail 'free-hold changed a container'
at 2026-10-29T04:05:00-07:00
run 4 gene 1; output_has 'already resumed the old release'

mv "$BATCH_ROOT/releases/$G" "$BATCH_ROOT/releases/$G.attempt-1"
export BATCH_ATTEMPT=2; ST=$ST-2; JOURNAL=$ST/journal
prep; hold_is "$batch-2"
rm -r "$ST"
run 1 resume-old 1
run 0 free-hold 1; hold_is ''
[[ ! -e $ST ]] || fail 'free-hold made a staging folder'
expect old
finish
