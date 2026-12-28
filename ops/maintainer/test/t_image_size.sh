# shellcheck shell=bash
# stage asks for the room the old images take unpacked, as docker image ls gives it in GB or MB. An image that would fill the
# disk is refused, a quarter of it (what Docker may call its compressed size) is not, and an unreadable size stops the phase.
. "$(dirname "$0")/common.sh"
fri_image_is() {  # size, as docker prints it
  python3 - "$MOCK/docker.json" "fri-runtime:$OLD_F" "$1" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
state['images'][sys.argv[2]]['size'] = sys.argv[3]
json.dump(state, open(sys.argv[1], 'w'))
PY
}
refused() {  # size text: stage stops on it before building anything
  fri_image_is "$1"; run 1 stage 2; output_has "$2"; journal_lacks staged
  ! grep -q '^build ' "$MOCK/docker.log" || fail 'stage built an image'
}
free=$(df -B1 --output=avail "$MOCK" | tail -1)
run 0 baseline 0; upload
refused "$(awk "BEGIN {printf \"%.2f\", $free/1e9}")GB" 'not enough disk'
refused "$(( free/1000000 ))MB" 'not enough disk'
refused N/A 'could not read the size of the old fri image'
fri_image_is "$(awk "BEGIN {printf \"%.2f\", $free/4e9}")GB"
run 0 stage 0; journal_has staged
finish
