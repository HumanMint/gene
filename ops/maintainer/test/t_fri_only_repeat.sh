# shellcheck shell=bash
# Fri-only releases whose Fri phase stops and is repeated. Stopped after its backup, before its claim: the repeat finishes,
# but not once its hold was emptied by hand and another batch has shipped another Fri; then it changes nothing. Stopped
# after its claim: the repeat finishes. Nor does a batch that shipped drain again, or one prepared earlier drain at all, once
# another has shipped: neither holds up the next one. Last, one is killed after its claim, and its resume-old just before and
# just after it frees coding: its Fri phase refuses from then on, and a repeated resume-old frees coding.
export MOCK_OLD_G=G
. "$(dirname "$0")/common.sh"
batch() { F=$1 ST=$BATCH_ROOT/staging/batch-$G-$1; JOURNAL=$ST/journal; }
stopped_before_claim() {  # Fri's release lock is held, so the phase stops between its backup and its claim
  flock -o "$BATCH_FRI_ROOT/release.lock" /bin/sleep 120 &
  local holder=$!
  /bin/sleep 0.5
  run 1 fri 1; output_has 'a Fri release holds its lock'
  kill "$holder"; wait "$holder" 2>/dev/null
  journal_has fri_backup; journal_lacks intent:embedded_claim
}
finishes() { run 0 fri 1; run 0 evals 0; run 0 verify-off 0; run 0 resume 0; host_is "$G" "$F"; }
newer=$F older=1111111111111111111111111111111111111111

batch "$older"; prep; run 0 gene 0; stopped_before_claim
empty_hold_by_hand
batch "$newer"; prep; run 0 gene 0; stopped_before_claim; finishes
container=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["containers"]["fri-runtime-1"]["id"])' "$MOCK/docker.json")
[[ -n $container ]] || fail 'no Fri container'
pins=$(cat "$BATCH_FRI_ROOT/release.env" "$BATCH_FRI_ROOT/release.json")
batch "$older"; cp "$JOURNAL" "$MOCK/journal"
run 1 fri 1; output_has 'old release is not consistent'
cmp "$JOURNAL" "$MOCK/journal" || fail 'the refused repeat changed its journal'
hold_is ''
[[ $(cat "$BATCH_FRI_ROOT/release.env" "$BATCH_FRI_ROOT/release.json") == "$pins" ]] || fail 'the refused repeat changed the pins'
host_is "$G" "$newer" "$container"

prepared=3333333333333333333333333333333333333333
batch "$prepared"; run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
batch 2222222222222222222222222222222222222222; prep; run 0 gene 0
mkdir -p "$MOCK/killbin"
cat > "$MOCK/killbin/tar" <<'X'
#!/usr/bin/env bash
case "$*" in *fri-data.tar.gz*) kill -9 $PPID ;; esac
exec /usr/bin/tar "$@"
X
chmod +x "$MOCK/killbin/tar"
PATH=$MOCK/killbin:$PATH run 137 fri 1
journal_has intent:embedded_claim; journal_lacks fri_switched
finishes
for superseded in "$newer" "$prepared"; do
  batch "$superseded"; cp "$JOURNAL" "$MOCK/journal"
  run 1 drain 1; output_has 'old release is not consistent'
  cmp "$JOURNAL" "$MOCK/journal" || fail 'the refused drain changed its journal'
  hold_is ''
done
batch 4444444444444444444444444444444444444444; prep; hold_is "${ST##*/}"
run 0 gene 0
rm "$MOCK/killbin/tar"
cat > "$MOCK/killbin/docker" <<X
#!/usr/bin/env bash
case "\$*" in *'stop runtime'*) kill -9 \$PPID; exit 1 ;; esac
exec "$H/bin/docker" "\$@"
X
chmod +x "$MOCK/killbin/docker"
PATH=$MOCK/killbin:$PATH run 137 fri 1; journal_has intent:embedded_claim
MOCK_KILL_HOLD='before free' run 137 resume-old 0; closed_as resumed_old; hold_is "${ST##*/}"
run 4 fri 1; output_has 'already resumed the old release'
MOCK_KILL_HOLD='after free' run 137 resume-old 0; closed_as resumed_old; hold_is ''
run 4 fri 1; output_has 'already resumed the old release'
run 0 resume-old 0; closed_as resumed_old; hold_is ''; journal_lacks fri_switched
finish
