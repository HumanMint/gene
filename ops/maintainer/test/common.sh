# shellcheck shell=bash
# Shared by the t_*.sh tests: a fresh mock host, then phase runs with asserted outcomes.
set -uo pipefail
export MOCK=$1
H=$(cd "$(dirname "$0")" && pwd)
. "$H/env.sh"
"$H/setup.sh" > "$MOCK.setup.log" 2>&1 || { cat "$MOCK.setup.log"; echo 'RESULT: FAIL (mock host setup)'; exit 1; }
FAILED=0 RUNS=0
JOURNAL=$ST/journal
at() {  # local time with offset, e.g. 2026-10-28T04:05:00-07:00: the mock host's maintenance-window clock
  echo "$(/bin/date -d "$1" +%s) $(/bin/date +%s)" > "$MOCK/clock"
}
next_day() {  # The same wall-clock time a day later, in the window's zone.
  local base
  read -r base _ < "$MOCK/clock"
  at "$(TZ=America/Los_Angeles /bin/date -d "$(TZ=America/Los_Angeles /bin/date -d "@$base" '+%F %T') tomorrow" --iso-8601=seconds)"
}
at 2026-10-28T04:05:00-07:00  # Inside the window unless a test says otherwise.
fail() { echo "ASSERT FAILED: $*"; FAILED=1; }
run() {  # expected_rc phase [lines of output to show]
  local want=$1 phase=$2 lines=${3:-3} rc=0 out
  RUNS=$(( RUNS + 1 )); out=$MOCK/out-$RUNS-$phase
  echo "---- $phase"
  bash "$S" "$phase" "$G" "$F" > "$out" 2>&1 || rc=$?
  # A killed run's children keep the batch lock until they exit, and the next phase would rightly refuse.
  (( rc != 137 )) || flock "$BATCH_ROOT/batch-release.lock" true
  (( lines == 0 )) || tail -n "$lines" "$out"
  [[ $rc == "$want" ]] || { tail -n 15 "$out"; fail "$phase exited $rc, expected $want"; }
}
as_owner() { setpriv --reuid=10001 --regid=10001 --clear-groups "$@"; }
owner_sets() {  # pause|resume: the owner turns coding off or on, written as Store.set_paused writes it
  as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" "$1" <<'PY'
import sqlite3, sys, time
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("UPDATE settings SET value=? WHERE key='paused'", ('true' if sys.argv[2] == 'pause' else 'false',))
    db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)', (time.time(), '555', sys.argv[2], '', ''))
PY
}
setting() {  # key: the controller's setting, read as the DB owner; nothing when it has none
  as_owner "$GENE_PY" -c 'import sqlite3, sys; print((sqlite3.connect(sys.argv[1]).execute("SELECT value FROM settings WHERE key=?", (sys.argv[2],)).fetchone() or [""])[0])' \
    "$BATCH_ROOT/data/controller/gene.sqlite3" "$1"
}
hold_is() {  # batch name or nothing: whose hold makes coding wait, in the database and in status
  local shown; shown=$(status_setting release_hold)
  [[ $(setting release_hold) == "$1" && $shown == "$1" ]] || fail "release_hold is '$(setting release_hold)', shown as '$shown', expected '$1'"
}
status_setting() {  # setting: as the status phase prints it
  bash "$S" status "$G" "$F" 2>/dev/null | head -1 | python3 -c 'import json, sys; print(json.load(sys.stdin)["settings"][sys.argv[1]])' "$1"
}
refuses() {  # phase text: it refuses, says why and leaves the batch's journal as it was
  local before; before=$(cat "$JOURNAL")
  run 1 "$1" 1; output_has "$2"
  [[ $(cat "$JOURNAL") == "$before" ]] || fail "the refused $1 changed its journal"
}
not_closed_beside_another_fri() {  # a batch that did switch: resume-old still needs its old pair, whoever holds coding
  cp -p "$BATCH_FRI_ROOT/release.env" "$MOCK/fri.env"
  sed -i "s/^FRI_RELEASE_SHA=.*/FRI_RELEASE_SHA=$(printf 'a%.0s' {1..40})/" "$BATCH_FRI_ROOT/release.env"
  refuses resume-old 'old release is not consistent: fri_env'
  cp -p "$MOCK/fri.env" "$BATCH_FRI_ROOT/release.env"
}
empty_hold_by_hand() {  # what no phase does
  as_owner "$GENE_PY" -c 'import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db: db.execute("UPDATE settings SET value=\"\" WHERE key=\"release_hold\"")' "$BATCH_ROOT/data/controller/gene.sqlite3"
}
units_refused() {  # phase: it refuses while either development unit is enabled or running, and starts, stops or masks neither
  local unit list
  for unit in gene-worker gene-deployer; do
    for list in enabled units; do
      echo "$unit" > "$MOCK/$list"
      run 1 "$1" 0; output_has 'development units must be masked and inactive'
      [[ $(cat "$MOCK/$list") == "$unit" ]] || fail "$1 changed $unit"
      : > "$MOCK/$list"
    done
  done
}
job_in_flight() {  # job state: a feature job is building or deploying
  as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" "$@" <<'PY'
import sqlite3, sys, time
path, job, state = sys.argv[1:4]
with sqlite3.connect(path) as db:
    db.execute('INSERT INTO jobs(id,guild_id,user_id,source_id,source_url,body,state,created,updated) '
               'VALUES (?,?,?,?,?,?,?,?,?)', (job, '444', '1', 'src-'+job, '', 'in flight', state, time.time(), time.time()))
PY
}
job_fails() {  # job
  as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" "$1" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("UPDATE jobs SET state='failed' WHERE id=?", (sys.argv[2],))
PY
}
deployment_in_flight() {  # job sha base: the controller has claimed a feature deployment of sha over base
  as_owner "$GENE_PY" - "$BATCH_ROOT/data/controller/gene.sqlite3" "$@" <<'PY'
import sqlite3, sys, time
path, job, sha, base = sys.argv[1:5]
with sqlite3.connect(path) as db:
    db.execute('INSERT INTO jobs(id,guild_id,user_id,source_id,source_url,body,state,created,updated) '
               'VALUES (?,?,?,?,?,?,?,?,?)', (job, '444', '1', 'src-'+job, '', 'in flight', 'deploying', time.time(), time.time()))
    db.execute('INSERT INTO deployments VALUES (?,?,?,?,?)', (job, sha, base, 'deploying', time.time()))
PY
}
on_sleep() {  # < commands: run once at the script's next sleep (the fence's wait), with the helpers above
  { echo '#!/usr/bin/env bash'; declare -f at as_owner job_fails deployment_in_flight; cat; } > "$MOCK/on-sleep"
  chmod +x "$MOCK/on-sleep"
}
units() {  # up|down: whether the worker and deployer are running
  local want=''
  [[ $1 == up ]] && want='gene-deployer gene-worker '
  [[ $(sort "$MOCK/units" | tr '\n' ' ') == "$want" ]] || fail "units not $1: $(tr '\n' ' ' < "$MOCK/units")"
}
prep() { run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0; run 0 drain 0; }
release() { prep; run 0 gene 0; run 0 fri 0; run 0 evals 0; run 0 verify-off 0; run 0 resume 0; }
close_on() {  # tool condition: the next call of the mock tool (docker, sync, tar) whose "$@" satisfies the bash condition moves the window clock past the close
  local day; read -r day _ < "$MOCK/clock"; day=$(TZ=America/Los_Angeles /bin/date -d "@$day" +%F)
  printf '#!/usr/bin/env bash\n[[ %s ]] || exit 1\necho "$(TZ=America/Los_Angeles /bin/date -d "%s 07:30:05" +%%s) $(/bin/date +%%s)" > "%s/clock"\n' "$2" "$day" "$MOCK" > "$MOCK/on-$1"
  chmod +x "$MOCK/on-$1"
}
host_is() {  # gene fri [fri-container]: the host runs this pair embedded: Red on the embedded URL, no standalone controller
  python3 - "$(bash "$S" status "$G" "$F" 2>/dev/null | head -1)" "$MOCK/docker.json" "$BATCH_ROOT" "$1" "$2" "${3:-}" <<'PY' || fail "the host is not embedded on Gene ${1:0:7}, Fri ${2:0:7}"
import json, sys
s, docker, root, gene, fri, container = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), *sys.argv[3:7]
containers, images = docker['containers'], docker['images']
red, runtime = containers['gene-red-1'], containers['fri-runtime-1']
sys.exit(0 if (s['gene_env']['GENE_RELEASE_SHA'] == gene and s['settings']['active_sha'] == gene
               and s['fri_env']['FRI_RELEASE_SHA'] == fri and s['fri_record_sha'] == fri
               and open(root+'/source/.release-sha').read().strip() == gene
               and red['running'] and red['red_embedded'] and red['image'] == images['gene-runtime:'+gene]['id']
               and runtime['running'] and runtime['image'] == images['fri-runtime:'+fri]['id']
               and (not container or runtime['id'] == container)
               and not containers['gene-controller-1']['running'] and s['controller']['http'] == '200') else 1)
PY
}
journal_has() { grep -qx -- "$1" "$JOURNAL" || fail "journal lacks $1"; }
closed_as() {  # resumed|resumed_old: the journal's last line, once
  [[ $(tail -n 1 "$JOURNAL") == "$1" && $(grep -cx -- "$1" "$JOURNAL") == 1 ]] || fail "the journal does not end in one $1"
}
journal_lacks() { ! grep -qx -- "$1" "$JOURNAL" || fail "journal has $1"; }
output_has() { grep -q -- "$1" "$MOCK/out-$RUNS-"* || fail "last output lacks: $1"; }
expect() {  # old|new [paused(true|false) units(up|down)]: what is recorded, pinned, running and reported
  # paused is the owner's switch, off on the mock host: no phase changes it. The units stay down.
  local s paused=${2:-true} units=${3:-down}
  s=$(bash "$S" status "$G" "$F" 2>/dev/null | head -1)
  python3 - "$s" "$1" "$paused" "$units" "$G" "$F" "$OLD_G" "$OLD_F" "$(tr '\n' ' ' < "$MOCK/units")" "$MOCK/docker.json" <<'PY' || fail "expected $1 release, paused=$paused, units $units"
import json, sys
s, which, paused, units, G, F, OLD_G, OLD_F, running, docker = json.loads(sys.argv[1]), *sys.argv[2:11]
state = json.load(open(docker))
images, containers = state['images'], state['containers']
g, f = (G, F) if which == 'new' else (OLD_G, OLD_F)
runtime, fri = images['gene-runtime:'+g]['id'], images['fri-runtime:'+f]['id']
checks = {
    'active_sha': s['settings']['active_sha'] == g, 'paused': s['settings']['paused'] == paused,
    'fri_active_sha': s['settings'].get('fri_active_sha') == f,
    'gene_env': s['gene_env'] == {'GENE_RELEASE_SHA': g, 'GENE_RUNTIME_IMAGE': 'gene-runtime:'+g},
    'worker_pin': s['worker_pin'] == 'gene-worker:'+g,
    'source': s['source'] == (G if which == 'new' and G != OLD_G else OLD_G),
    'fri_env': s['fri_env'] == {'FRI_RELEASE_SHA': f, 'FRI_RUNTIME_IMAGE': 'fri-runtime:'+f}, 'fri_record': s['fri_record_sha'] == f,
    'controller': s['controller']['health'] == 'healthy' and s['controller']['image'] == fri,
    'topology': not containers['gene-controller-1']['running'] and containers['gene-red-1']['red_embedded'],
    'red': s['red']['running'] and s['red']['image'] == runtime,
    'fri_container': s['fri_container']['running'] and s['fri_container']['image'] == fri,
    'gene_health': s['gene']['sha'] == g and s['gene']['guild_connected'] is True, 'fri_health': s['fri']['sha'] == f,
    'units': sorted(running.split()) == (['gene-deployer', 'gene-worker'] if units == 'up' else [])}
bad = [k for k, v in checks.items() if not v]
print('  state:', which, 'paused='+paused, 'units', units, '->', 'ok' if not bad else 'MISMATCH '+', '.join(bad))
sys.exit(1 if bad else 0)
PY
}
finish() {
  local stray
  stray=$(find "$BATCH_ROOT/data/controller" ! -user 10001 -print)
  [[ -z $stray ]] || fail "controller data not owned by the DB owner: $stray"
  ! grep -rl 'do-not-print' "$MOCK"/out-* || fail 'a secret reached the output'
  ! grep -h prune "$MOCK/docker.log" || fail 'a prune ran on a shared Docker'
  if (( FAILED )); then echo 'RESULT: FAIL'; exit 1; fi
  echo 'RESULT: PASS'
}
