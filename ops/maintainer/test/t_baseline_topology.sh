# shellcheck shell=bash
# baseline refuses a host whose controller isn't only in Fri, and changes nothing there: Gene's old controller running
# beside Fri's (two writers on one database), no record that Fri runs the controller, or a worker or deployer that isn't
# masked and stopped.
. "$(dirname "$0")/common.sh"
# SQLite may add its shared-memory file and an empty log when the daily cap reads the database, and Python its cache files.
snapshot() { (cd "$MOCK" && find docker.json units enabled srv -type f ! -path '*/__pycache__/*' ! -name production-actions.jsonl ! -name batch-release.lock ! -name gene.sqlite3-shm ! \( -name gene.sqlite3-wal -empty \) -exec sha256sum {} + | sort -k 2); }
refused() {  # text: baseline refuses, says why and leaves the host as it is
  local before; before=$(snapshot)
  run 1 baseline 0; output_has "$1"
  diff <(echo "$before") <(snapshot) && [[ ! -e $ST ]] || fail 'the refused baseline changed the host'
  ! grep -Eq '^(stop|start|compose) ' "$MOCK/docker.log" 2>/dev/null || fail 'the refused baseline touched a container'
}
old_controller() {  # true|false: whether Gene's old controller runs
  python3 - "$MOCK/docker.json" "$1" <<'PY'
import json, sys
state = json.load(open(sys.argv[1]))
state['containers']['gene-controller-1']['running'] = sys.argv[2] == 'true'
json.dump(state, open(sys.argv[1], 'w'))
PY
}
old_controller true
refused 'the live embedded topology is not as recorded'
old_controller false
mv "$BATCH_FRI_ROOT/w5-owner.json" "$MOCK/owner"
refused 'this host has a separate controller'
mv "$MOCK/owner" "$BATCH_FRI_ROOT/w5-owner.json"
units_refused baseline; [[ ! -e $ST ]] || fail 'the refused baseline created staging'
run 0 baseline 0; expect old  # the same host as it should be
finish
