#!/usr/bin/env bash
# Maintainer release: Gene control plane + cogs, then Fri. Run as root on the host:
#   batch-release.sh <phase> <full gene sha> <full fri sha>
# Phases in order: baseline stage rehearse drain gene fri evals [accept-evals] verify-off resume cleanup.
# It upgrades from the live release, which baseline records. When G or F is already live, that half
# is left alone. Recovery: rollback-gene (reconciles from actual state, safe to repeat), then
# resume-old. A release that leaves Gene alone rolls back with rollback-fri instead.
# Prints no secrets: env files are passed to Docker, copied or compared, never read into output.
# Every controller DB access runs as the DB owner in a throwaway container of the old runtime
# image, so no root SQLite client leaves journal files the controller cannot open, and none
# of it needs a working controller. The one exception is the daily cap's read-only check
# (drained_today), which runs before anything else: a read-only connection creates no journal,
# and SQLite gives a shared-memory file it creates as root to the DB owner.
set -Eeuo pipefail
umask 077

PHASE=${1:?phase}; G=${2:?gene sha}; F=${3:?fri sha}
[[ $G =~ ^[0-9a-f]{40}$ && $F =~ ^[0-9a-f]{40}$ ]] || { echo 'Full 40-character SHAs required' >&2; exit 2; }
[[ ${BATCH_ATTEMPT:-} =~ ^[0-9]*$ ]] || { echo 'BATCH_ATTEMPT is a number' >&2; exit 2; }
ROOT=${BATCH_ROOT:-/srv/gene}
FRI_ROOT=${BATCH_FRI_ROOT:-/srv/fri}
DB=$ROOT/data/controller/gene.sqlite3
GENE_HEALTH=$ROOT/data/red/gene-health.json
FRI_HEALTH=$ROOT/data/fri/fri-health.json
STAGE=$ROOT/staging/batch-$G-$F${BATCH_ATTEMPT:+-$BATCH_ATTEMPT}  # A retry of a rolled-back pair sets BATCH_ATTEMPT
JOURNAL=$STAGE/journal
MANIFEST=$STAGE/manifest.json
BASELINE=$STAGE/baseline.json
RESULT=$ROOT/maintainer-$G-$F${BATCH_ATTEMPT:+-$BATCH_ATTEMPT}-result.json  # One per attempt, like STAGE
KEEP_RELEASES=${KEEP_RELEASES:-2}  # image cleanup keeps this many Gene rollback levels (Fri-only batches take no slot)
CONTROLLER=gene-controller-1
RED=gene-red-1
FRI=fri-runtime-1
AUDIO=gene-audio-node-1
PROBE_WINDOW=${PROBE_WINDOW:-180}  # seconds; shorter only in offline tests of this script
WAIT_WINDOW=${WAIT_WINDOW:-1800}
# Controller data a Gene feature adds that a release without the feature can't handle, in the order a
# rollback removes it (downgrade_step has each command). Only a feature the old release lacks is removed:
# the old release reads its own features' data correctly, and removing that would lose it.
DOWNGRADE_MODULES=(gene.fri_reply_checks gene.profile_downgrade gene.fri_member_summary)
SWITCHING=0

log() { echo "== $*"; }
epoch() {  # Now, for health freshness. Recovery must not stop on a clock read: Python's clock, then 0 (no baseline).
  date +%s 2>/dev/null || python3 -c 'import time; print(int(time.time()))' 2>/dev/null || echo 0
}
die() {
  echo "FAIL: $*" >&2
  # exit skips the ERR trap, so a refusal mid-switch must start the rollback itself.
  if [[ $SWITCHING == 1 ]]; then on_gene_error; fi
  exit 1
}
mark() { echo "$1" >> "$JOURNAL"; sync "$JOURNAL"; }
has() { [[ -f $JOURNAL ]] && grep -qx -- "$1" "$JOURNAL"; }
latest() {  # step: journaled since the last evals run started, so a later run's result replaces an earlier one's
  [[ -f $JOURNAL ]] && awk -v step="$1" '$0 == "evals_started" {found = 0} $0 == step {found = 1} END {exit !found}' "$JOURNAL"
}
need() { local step; for step in "$@"; do has "$step" || die "phase needs '$step' first"; done; }
has_module() {  # module docker-run-words...: true when the image has the module; a probe that fails to run stops the phase
  local module=$1 found; shift
  found=$("$@" python -c 'import importlib.util, sys; print("yes" if importlib.util.find_spec(sys.argv[1]) else "no")' "$module") ||
    die "could not check the image for $module"
  case $found in yes) return 0 ;; no) return 1 ;; *) die "could not check the image for $module" ;; esac
}
gene_changes() { [[ $G != "$OLD_G" ]]; }
fri_changes() { [[ $F != "$OLD_F" ]]; }
changes() { if [[ $1 == fri ]]; then fri_changes; else gene_changes; fi; }  # runtime|worker|fri: a new image
downgrade_step() {  # module db docker-run-words...: remove the module's data for a release without its feature
  local module=$1 db=$2; shift 2
  case $module in
    gene.fri_reply_checks) "$@" python -m gene.fri_reply_checks purge "$db" ;;
    gene.profile_downgrade) "$@" python -m gene.profile_downgrade "$db" ;;
    gene.fri_member_summary) "$@" python -m gene.fri_member_summary purge "$db" ;;
    *) die "no downgrade step for $module" ;;
  esac
}
pause_mark() {  # The journal's latest pause line, empty when this release never paused. skipped:pause: its
  # fence found development already paused, by someone else, so that pause was never its own.
  [[ -f $JOURNAL ]] || return 0
  { grep -x -e intent:pause -e done:unpause -e skipped:pause "$JOURNAL" || true; } | tail -n 1
}
owns_pause() { [[ $(pause_mark) == intent:pause ]]; }  # This release paused development and has not unpaused it since.
pause_id() {  # The audit id of this release's latest pause; empty when it was killed before journaling it
  [[ -f $JOURNAL ]] || return 0
  awk '$0 == "intent:pause" {id = ""} /^paused:[0-9]+$/ {id = substr($0, 8)} END {print id}' "$JOURNAL"
}
jget() {  # file dotted.key
  python3 -c 'import json, sys
value = json.load(open(sys.argv[1]))
for key in sys.argv[2].split("."):
    value = value[key]
print(value)' "$1" "$2"
}
mset() {  # dotted.key value: set a string in the manifest
  python3 - "$MANIFEST" "$1" "$2" <<'PY'
import json, os, sys
path, dotted, value = sys.argv[1:4]
data = json.load(open(path))
node, keys = data, dotted.split('.')
for key in keys[:-1]:
    node = node.setdefault(key, {})
node[keys[-1]] = value
with open(path+'.tmp', 'w') as out:
    json.dump(data, out, indent=1)
os.replace(path+'.tmp', path)
PY
}
image_id() { docker image inspect -f '{{.Id}}' "$1"; }
container_image() { docker inspect -f '{{.Image}}' "$1" 2>/dev/null || echo none; }
container_running() { [[ $(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null || echo false) == true ]]; }
backup_dir() { jget "$MANIFEST" backup; }

compose_gene() {
  # Compose files are identical between the releases (stage refuses an ops diff), so use
  # whichever source tree is in place.
  local file=$ROOT/source/ops/compose.yml
  [[ -f $file ]] || file=$(backup_dir)/installed-source/ops/compose.yml
  docker compose --project-name gene --env-file "$ROOT/release.env" -f "$file" "$@"
}

fri_compose() {  # Fri's own project, exactly as gene.fri_release runs it
  local file=$ROOT/source/ops/fri-compose.yml
  [[ -f $file ]] || file=$(backup_dir)/installed-source/ops/fri-compose.yml
  docker compose --project-name fri --env-file "$FRI_ROOT/release.env" -f "$file" "$@"
}

db_owner() {  # uid:gid of the controller DB; its directory must agree, since SQLite creates files there
  local owner
  owner=$(stat -c %u:%g "$DB")
  [[ $(stat -c %u:%g "$(dirname "$DB")") == "$owner" ]] || die 'the controller data dir and database have different owners'
  echo "$owner"
}

sidecar_owner() {  # file: its uid:gid, or nothing when it is gone; fails on any other read error
  # A running controller's SQLite removes and recreates the DB's journal files at any moment, so each is
  # read once. stat's own "no such file" means it was gone then, even if a new one has appeared since:
  # the controller made that one, as the DB owner (2026-10-28: an -shm gone at stat was back at a recheck).
  # Any other failure (an I/O error, say) is the caller's to stop on: it returns non-zero rather than
  # dying in a subshell.
  local out
  if out=$(LC_ALL=C stat -c %u:%g "$1" 2>&1); then echo "$out"; return 0; fi
  [[ $out == *'No such file or directory'* ]]
}

repair_sidecars() {
  # gene.fri_release opens the DB as root. SQLite normally hands new journal files to the DB owner,
  # but a build without that would leave root-owned ones the owner-run helpers can't open, so every
  # DB access first gives them back. The read-only phases leave them alone and fail visibly instead.
  [[ $PHASE == baseline || $PHASE == status ]] && return 0
  local owner file current
  owner=$(db_owner)
  for file in "$DB-wal" "$DB-shm" "$DB-journal"; do
    current=$(sidecar_owner "$file") || die "could not read the owner of ${file##*/}"
    [[ -n $current && $current != "$owner" ]] || continue
    log "giving ${file##*/} back to the database owner" >&2
    if ! chown "$owner" "$file"; then
      # Removed meanwhile, or already replaced by the owner's own: nothing is left to repair.
      current=$(sidecar_owner "$file") || die "could not read the owner of ${file##*/}"
      [[ -z $current || $current == "$owner" ]] || die "could not give ${file##*/} back to the database owner"
      log "${file##*/} was removed or replaced meanwhile; nothing to repair" >&2
    fi
  done
}

db_image() {  # The old runtime image exists before, during and after the switch.
  if [[ -f $MANIFEST ]]; then jget "$MANIFEST" old.runtime.id; else sed -n 's/^GENE_RUNTIME_IMAGE=//p' "$ROOT/release.env"; fi
}

db_py() {  # args: Python on stdin, as the DB owner, with only the controller data dir mounted at /data
  local owner image mode=''
  if [[ ${W5_READ_ONLY:-0} == 1 ]]; then mode=:ro; else repair_sidecars; fi
  owner=$(db_owner); image=$(db_image)
  docker run -i --rm --network none --user "$owner" --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges:true -v "$ROOT/data/controller:/data$mode" "$image" python - "$@"
}

db_copy() {  # dir name: an online copy of the live DB at dir/name, made as the DB owner into a dir they own
  local owner image
  repair_sidecars
  owner=$(db_owner); image=$(db_image)
  [[ $(stat -c %u:%g "$1") == "$owner" ]] || die "$1 is not owned by the database owner"
  docker run -i --rm --network none --user "$owner" --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges:true -v "$ROOT/data/controller:/data" -v "$1:/copy" "$image" python - "/copy/$2" <<'PY'
import sqlite3, sys
src = sqlite3.connect('file:/data/gene.sqlite3?mode=ro', uri=True, timeout=30)
dst = sqlite3.connect(sys.argv[1])
src.backup(dst)
assert dst.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'the copy failed its quick_check'
dst.close()
src.close()
print('database copied')
PY
}

settings_transition() {  # from_active from_previous to_active to_previous action; a no-op if already there
  db_py "$@" <<'PY'
import sqlite3, sys, time
from_a, from_p, to_a, to_p, action = sys.argv[1:6]
db = sqlite3.connect('/data/gene.sqlite3', timeout=30, isolation_level=None)
keys = "SELECT key,value FROM settings WHERE key IN ('active_sha','previous_sha')"
db.execute('BEGIN IMMEDIATE')
try:
    current = dict(db.execute(keys))
    if current == {'active_sha': to_a, 'previous_sha': to_p}:
        db.execute('ROLLBACK')
        print('release settings already', current)
        sys.exit(0)
    if current != {'active_sha': from_a, 'previous_sha': from_p}:
        raise SystemExit('unexpected release settings: '+repr(current))
    for key, value, expected in (('previous_sha', to_p, from_p), ('active_sha', to_a, from_a)):
        if db.execute('UPDATE settings SET value=? WHERE key=? AND value=?', (value, key, expected)).rowcount != 1:
            raise SystemExit('setting not updated: '+key)
    db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
               (time.time(), 'maintainer:claude', action, to_a,
                'Chat-authorized batched maintainer release; from '+from_a))
    db.execute('COMMIT')
except BaseException:
    if db.in_transaction:
        db.execute('ROLLBACK')
    raise
print('release settings recorded', dict(db.execute(keys)))
PY
}

pause_development() {  # The writes Store.set_paused makes, without needing the controller, only if development
  # is still unpaused: checked and changed in one transaction, so an owner's /pause since the fence read the
  # setting stays theirs. The audit row names this batch, and its id goes in the journal: unpause_if_ours
  # lifts only that pause.
  local id rc=0
  id=$(db_py "${STAGE##*/}" <<'PY'
import sqlite3, sys, time
db = sqlite3.connect('/data/gene.sqlite3', timeout=30, isolation_level=None)
db.execute('BEGIN IMMEDIATE')
try:
    row = db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
    if row is None or row[0] not in ('true', 'false'):
        raise SystemExit('unexpected paused setting: '+repr(row))
    if row[0] == 'true':  # Paused since the fence looked: that pause is not this batch's.
        db.execute('ROLLBACK')
        sys.exit(3)
    db.execute("UPDATE settings SET value='true' WHERE key='paused'")
    audit = db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
                       (time.time(), 'maintainer:claude', 'pause', sys.argv[1], '')).lastrowid
    db.execute('COMMIT')
except BaseException:
    if db.in_transaction:
        db.execute('ROLLBACK')
    raise
print(audit)
PY
  ) || rc=$?
  if (( rc == 3 )); then
    mark skipped:pause
    log 'development was paused meanwhile by someone else; that pause stays theirs'
    return 0
  fi
  if (( rc != 0 )) || [[ ! $id =~ ^[0-9]+$ ]]; then die "could not pause development: ${id:-no answer from the controller DB}"; fi
  mark "paused:$id"
  log "development paused (audit $id)"
}

unpause_if_ours() {  # Unpause only while this batch's pause is still the latest pause or resume, checked and
  # changed in one transaction, so a pause the owner made since (/pause) stays. Exit 3: left as it is, and why.
  # The baseline's time bounds a pause from the script before audit ids (8deef14), whose row names no batch.
  db_py "$(pause_id)" "${STAGE##*/}" "$(stat -c %Y "$BASELINE" 2>/dev/null || true)" <<'PY'
import sqlite3, sys, time
mine, stage, baseline = sys.argv[1:4]
db = sqlite3.connect('/data/gene.sqlite3', timeout=30, isolation_level=None)
db.execute('BEGIN IMMEDIATE')
try:
    latest = db.execute("SELECT id,action,actor,target,at FROM audit WHERE action IN ('pause','resume') "
                        'ORDER BY id DESC LIMIT 1').fetchone()
    # A repeat of a resume killed before its journal line: the latest resume is this batch's own.
    if latest is not None and latest[1:4] == ('resume', 'maintainer:claude', stage):
        db.execute('ROLLBACK')
        print(f'development already resumed by this batch (audit {latest[0]})')
        sys.exit(0)
    if latest is None or latest[1] != 'pause':
        ours = False
    elif mine:
        ours = latest[0] == int(mine)
    else:  # No id journaled: a pause killed before its id reached the journal is known by the batch its row
        # names. One from the script before audit ids names none: it counts if made since this batch's baseline.
        ours = latest[2] == 'maintainer:claude' and (latest[3] == stage or (
            latest[3] == '' and baseline.isdigit() and latest[4] >= int(baseline)))
    if not ours:
        db.execute('ROLLBACK')
        if latest is None:
            print('no pause or resume is recorded, so development is left as it is')
        elif latest[1] == 'pause':
            print(f"development stays paused: the latest pause (audit {latest[0]}) is not this batch's")
        else:
            print(f'development was resumed (audit {latest[0]}) after this batch paused it, and is left as it is')
        sys.exit(3)
    if db.execute("UPDATE settings SET value='false' WHERE key='paused'").rowcount != 1:
        raise SystemExit('the controller has no paused setting')
    db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
               (time.time(), 'maintainer:claude', 'resume', stage, f'lifts the pause in audit {latest[0]}'))
    db.execute('COMMIT')
except BaseException:
    if db.in_transaction:
        db.execute('ROLLBACK')
    raise
print(f"development resumed: this batch's pause (audit {latest[0]}) was still the latest")
PY
}

pause_kept() {  # Why development is still paused when this batch doesn't own the pause; nothing when it isn't
  # paused. Reporting only: the pause stays, whoever made it.
  db_py "$(pause_mark)" <<'PY'
import sqlite3, sys
from contextlib import closing
with closing(sqlite3.connect('file:/data/gene.sqlite3?mode=ro', uri=True, timeout=30)) as db:
    paused = db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
    latest = db.execute("SELECT id FROM audit WHERE action='pause' ORDER BY id DESC LIMIT 1").fetchone()
if paused is None or paused[0] != 'true':
    sys.exit(0)
if latest is None:
    print('development stays paused: no pause is in the audit, and this batch never paused it')
elif sys.argv[1] == 'skipped:pause':
    print(f'development stays paused: someone else paused it first (audit {latest[0]}), so this batch never took a pause of its own')
else:
    print(f"development stays paused: the latest pause (audit {latest[0]}) is not this batch's")
PY
}

set_fri_active() {  # sha: the controller's record of the active Fri, as gene.fri_release keeps it
  db_py "$1" <<'PY'
import sqlite3, sys, time
sha = sys.argv[1]
db = sqlite3.connect('/data/gene.sqlite3', timeout=30, isolation_level=None)
db.execute('BEGIN IMMEDIATE')
row = db.execute("SELECT value FROM settings WHERE key='fri_active_sha'").fetchone()
if row and row[0] == sha:
    db.execute('ROLLBACK')
    print('fri_active_sha already', sha[:7])
    sys.exit(0)
db.execute("INSERT INTO settings VALUES ('fri_active_sha', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (sha,))
db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
           (time.time(), 'maintainer:claude', 'fri_release', sha, 'restored by the batched maintainer rollback'))
db.execute('COMMIT')
print('fri_active_sha =', sha[:7])
PY
}

audit() {  # action target
  db_py "$@" <<'PY'
import sqlite3, sys, time
db = sqlite3.connect('/data/gene.sqlite3', timeout=30)
with db:
    db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
               (time.time(), 'maintainer:claude', sys.argv[1], sys.argv[2], 'Chat-authorized batched maintainer release'))
db.close()
PY
}

source_state() {  # The installed tree's release marker, which this script writes, else unmarked or missing.
  if [[ -f $ROOT/source/.release-sha ]]; then cat "$ROOT/source/.release-sha"
  elif [[ -d $ROOT/source ]]; then echo unmarked
  else echo missing; fi
}

state() {  # Read-only snapshot of running, pinned and recorded state; no row contents or secrets.
  local worker_pin=unknown sha health http=0 src_state db controller=$CONTROLLER
  if [[ ${W5_OWNED:-0} == 1 ]] && has done:w5_embedded_healthy && ! has intent:w5_old_start; then controller=$FRI; fi
  for sha in "$G" "$OLD_G"; do
    if [[ $(grep -Fxc -- "GENE_WORKER_IMAGE=gene-worker:$sha" "$ROOT/secrets/worker.env" || true) == 1 ]]; then
      worker_pin=gene-worker:$sha
    fi
  done
  health=$(docker inspect -f '{{.State.Health.Status}}' "$controller" 2>/dev/null || echo none)
  http=$(curl -s -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:8787/health || true)
  src_state=$(source_state)
  db=$(db_py <<'PY'
import json, sqlite3
with sqlite3.connect('file:/data/gene.sqlite3?mode=ro', uri=True, timeout=30) as conn:
    settings = dict(conn.execute("SELECT key,value FROM settings WHERE key IN "
                                 "('active_sha','previous_sha','paused','fri_active_sha')"))
    busy = conn.execute("SELECT count(*) FROM jobs WHERE state IN ('building','deploying')").fetchone()[0]
    # The latest deployment the controller claimed, so pair_check can tell one that moved Gene from any other change.
    latest = conn.execute('SELECT sha,previous_sha,state FROM deployments ORDER BY at DESC, rowid DESC LIMIT 1').fetchone()
print(json.dumps({'settings': settings, 'busy_jobs': busy,
                  'deployment': dict(zip(('sha', 'previous_sha', 'state'), latest)) if latest else None}))
PY
  )
  python3 - "$db" "$GENE_HEALTH" "$FRI_HEALTH" "$ROOT/release.env" "$FRI_ROOT/release.env" "$FRI_ROOT/release.json" \
    "$worker_pin" "$health" "$http" "$(container_image "$controller")" "$(container_image "$RED")" "$(container_image "$FRI")" \
    "$(container_running "$RED" && echo true || echo false)" "$(container_running "$FRI" && echo true || echo false)" \
    "$src_state" <<'PY'
import json, sys, time
(db, gene_health, fri_health, release_env, fri_env, fri_record, worker_pin, health, http,
 controller_image, red_image, fri_image, red_running, fri_running, source) = sys.argv[1:16]
def load(path):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {}
def env(path):
    try:
        return dict(line.split('=', 1) for line in open(path).read().splitlines() if '=' in line)
    except OSError:
        return {}
gene, fri, genv, fenv = load(gene_health), load(fri_health), env(release_env), env(fri_env)
beat = fri.get('agent_heartbeat') or {}
now = time.time()
print(json.dumps(json.loads(db) | {
    'gene_env': {k: genv.get(k) for k in ('GENE_RELEASE_SHA', 'GENE_RUNTIME_IMAGE')}, 'worker_pin': worker_pin,
    'fri_env': {k: fenv.get(k) for k in ('FRI_RELEASE_SHA', 'FRI_RUNTIME_IMAGE')},
    'fri_record_sha': load(fri_record).get('sha'), 'source': source,
    'controller': {'health': health, 'http': http, 'image': controller_image},
    'red': {'image': red_image, 'running': red_running == 'true'},
    'fri_container': {'image': fri_image, 'running': fri_running == 'true'},
    'gene': {k: gene.get(k) for k in ('sha', 'guild_connected', 'controls_running', 'presence')}
            | {'guild_id': str(gene.get('guild_id')), 'age': round(now-gene.get('at', 0), 1)},
    'fri': {k: fri.get(k) for k in ('sha', 'guild_connected', 'presence')}
           | {'guild_id': str(fri.get('guild_id')), 'running': beat.get('running'), 'failed': beat.get('failed'),
              'age': round(now-fri.get('at', 0), 1)}}))
PY
}

verify() {  # old|new [any-work]: everything running, pinned and recorded agrees with one release
  if [[ ${W5_OWNED:-0} == 1 && $1 == new ]]; then w5_verify_embedded || die 'embedded pair verification failed'; fi
  if python3 -c 'import json, sys; sys.exit("host_venv" not in json.load(open(sys.argv[1])))' "$MANIFEST"; then
    local expected
    if [[ $1 == new ]]; then expected=$(jget "$MANIFEST" host_venv); else expected=$(jget "$MANIFEST" old_host_venv); fi
    [[ -x $ROOT/venv/bin/python && $(readlink -f "$ROOT/venv") == "$expected" ]] || die 'host venv does not match source release'
  fi
  python3 - "$(state)" "$1" "${2:-}" "$MANIFEST" "$BASELINE" "$G" "$F" "$OLD_G" "$OLD_F" "${W5_OWNED:-0}" <<'PY'
import json, sys
s, which, mode, manifest, baseline = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3], json.load(open(sys.argv[4])), json.load(open(sys.argv[5]))
G, F, OLD_G, OLD_F = sys.argv[6:10]
gene_sha, fri_sha = (G, F) if which == 'new' else (OLD_G, OLD_F)
images = manifest['new' if which == 'new' else 'old']
gene_moves = which == 'new' and G != OLD_G  # A release that leaves Gene alone keeps its settings and source.
expect_settings = ({'active_sha': G, 'previous_sha': OLD_G} if gene_moves
                   else {'active_sha': OLD_G, 'previous_sha': baseline['settings']['previous_sha']})
checks = {
    'controller_healthy': s['controller']['health'] == 'healthy' and s['controller']['http'] == '200',
    'controller_image': s['controller']['image'] == images['fri' if sys.argv[10] == '1' and which == 'new' else 'runtime']['id'],
    'red_image': s['red']['running'] and s['red']['image'] == images['runtime']['id'],
    'fri_image': s['fri_container']['running'] and s['fri_container']['image'] == images['fri']['id'],
    'gene_env': s['gene_env'] == {'GENE_RELEASE_SHA': gene_sha, 'GENE_RUNTIME_IMAGE': images['runtime']['tag']},
    'worker_pin': s['worker_pin'] == images['worker']['tag'],
    'source': s['source'] == (G if gene_moves else baseline['source']),
    'fri_env': s['fri_env'] == {'FRI_RELEASE_SHA': fri_sha, 'FRI_RUNTIME_IMAGE': images['fri']['tag']},
    'fri_record': s['fri_record_sha'] == fri_sha,
    'release_settings': {k: s['settings'].get(k) for k in expect_settings} == expect_settings,
    'fri_active_sha': s['settings'].get('fri_active_sha') == fri_sha
                      or (which == 'old' and s['settings'].get('fri_active_sha') == baseline['settings'].get('fri_active_sha')),
    'gene_health': (s['gene']['sha'] == gene_sha and s['gene']['age'] < 25 and s['gene']['guild_connected'] is True
                    and s['gene']['controls_running'] is True and s['gene']['guild_id'] == baseline['gene']['guild_id']
                    and s['gene']['presence'] == baseline['gene']['presence']),
    'fri_health': (s['fri']['sha'] == fri_sha and s['fri']['age'] < 30 and s['fri']['guild_connected'] is True
                   and s['fri']['running'] is True and not s['fri']['failed']
                   and s['fri']['guild_id'] == baseline['fri']['guild_id'] and s['fri']['presence'] == baseline['fri']['presence'])}
if mode != 'any-work':
    checks['idle'] = s['busy_jobs'] == 0
bad = [k for k, v in checks.items() if not v]
if bad:
    print(json.dumps(s))
    sys.exit(which+' release is not consistent: '+', '.join(bad))
print(which, 'release consistent')
PY
}

pair_check() {  # Rollback only reconciles live states built from the recorded old and new releases.
  python3 - "$(state)" "$MANIFEST" "$BASELINE" "$(backup_dir)" "$ROOT" "$FRI_ROOT" "$G" "$F" "$OLD_G" "$OLD_F" <<'PY'
import json, os, re, sys
s, manifest, baseline = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), json.load(open(sys.argv[3]))
B, root, fri_root, G, F, OLD_G, OLD_F = sys.argv[4:11]
def read(path):  # compared only, never printed: some of these hold secrets
    try:
        with open(path, 'rb') as handle:
            return handle.read()
    except FileNotFoundError:
        return None
saved = {name: read(B+'/'+name) for name in ('release.env', 'worker.env', 'fri-release.env', 'fri-release.json')}
missing = [name for name, value in saved.items() if value is None]
if missing or not os.path.isfile(B+'/db/controller.sqlite3'):
    sys.exit('the switch backup in '+B+' is incomplete: '+', '.join(missing or ['db/controller.sqlite3']))
new_release = f'GENE_RELEASE_SHA={G}\nGENE_ROOT={root}\nGENE_RUNTIME_IMAGE=gene-runtime:{G}\n'.encode()
new_worker = re.sub(rb'(?m)^GENE_WORKER_IMAGE=.*$', b'GENE_WORKER_IMAGE=gene-worker:'+G.encode(), saved['worker.env'])
new_fri_env = saved['fri-release.env'].replace(OLD_F.encode(), F.encode())
try:
    record = json.loads(read(fri_root+'/release.json') or b'null')
except ValueError:
    record = None
old, new = manifest['old'], manifest['new']
gene_images = (old['runtime']['id'], new['runtime']['id'], 'none')
active = (s['settings'].get('active_sha'), s['settings'].get('previous_sha'))
checks = {
    'release.env': read(root+'/release.env') in (saved['release.env'], new_release),
    'worker.env': read(root+'/secrets/worker.env') in (saved['worker.env'], new_worker),
    'fri release.env': read(fri_root+'/release.env') in (saved['fri-release.env'], new_fri_env),
    'fri release.json': (read(fri_root+'/release.json') == saved['fri-release.json']
                         or (isinstance(record, dict) and record.get('sha') == F and record.get('previous') == OLD_F)),
    'release settings': active in ((OLD_G, baseline['settings']['previous_sha']), (G, OLD_G)),
    'fri_active_sha': s['settings'].get('fri_active_sha') in (None, OLD_F, F),
    'controller image': s['controller']['image'] in gene_images,
    'red image': s['red']['image'] in gene_images,
    'fri image': s['fri_container']['image'] in (old['fri']['id'], new['fri']['id'], 'none'),
    'source': (s['source'], os.path.isdir(B+'/installed-source')) in ((baseline['source'], False), (G, True), ('missing', True)),
}
if 'host_venv' in manifest:
    current = root+'/venv'
    saved_venv = B+'/installed-venv'
    old_venv = manifest['old_host_venv']
    checks['host venv'] = (
        (os.path.realpath(current) == old_venv and os.path.exists(current))
        or (os.path.realpath(current) == manifest['host_venv'] and os.path.exists(saved_venv))
        or (not os.path.lexists(current) and os.path.exists(saved_venv)))
bad = [k for k, v in checks.items() if not v]
def fields(data):
    return dict(line.split('=', 1) for line in data.decode(errors='replace').splitlines() if '=' in line)
def deployed():  # The SHA a deployment moved Gene to from either recorded release, if one explains every change.
    if 'release.env' not in bad or set(bad) - {'release.env', 'release settings'}:
        return None
    live = read(root+'/release.env') or b''
    sha = fields(live).get('GENE_RELEASE_SHA', '')
    for side, before in (('old', saved['release.env']), ('new', new_release)):
        was = fields(before)
        # Deployer.activate's exact file: the new SHA, while the runtime image and root are inherited.
        written = f"GENE_RELEASE_SHA={sha}\nGENE_ROOT={was.get('GENE_ROOT')}\nGENE_RUNTIME_IMAGE={was.get('GENE_RUNTIME_IMAGE')}\n"
        if (re.fullmatch('[0-9a-f]{40}', sha) and sha != was.get('GENE_RELEASE_SHA') and live == written.encode()
                and active == (sha, was.get('GENE_RELEASE_SHA'))  # Store.finish_deploy's record of it
                and s.get('deployment') == {'sha': sha, 'previous_sha': was.get('GENE_RELEASE_SHA'), 'state': 'deployed'}
                and os.path.isfile(f'{root}/releases/{sha}/cogs/gene/__init__.py')  # the cogs it installed
                and s['controller']['image'] == s['red']['image'] == manifest[side]['runtime']['id']):
            return sha
    return None
if bad:
    moved = deployed()
    said = 'live state is outside the recorded old/new pair ('+', '.join(bad)+')'
    if moved:  # 3: a deployment moved Gene, and nothing else changed
        print(said+': a deployment moved Gene to '+moved[:7]+'; nothing was changed', file=sys.stderr)
        sys.exit(3)
    print(said+'; reconcile by hand, nothing was changed', file=sys.stderr)
    sys.exit(1)
print('live state is built from the recorded old and new releases')
PY
}

probe_gene() {  # sha started_epoch image_id: 6 consecutive good 5 s samples within 180 s
  local deadline=$(( SECONDS + PROBE_WINDOW )) good=0 snapshot reason=''  # SECONDS: no clock read can fail
  while (( SECONDS < deadline )); do
    snapshot=$(state)
    if reason=$(python3 - "$snapshot" "$1" "$2" "$3" "$BASELINE" <<'PY'
import json, sys, time
s, sha, after, image, base = json.loads(sys.argv[1]), sys.argv[2], float(sys.argv[3]), sys.argv[4], json.load(open(sys.argv[5]))
checks = {'controller': s['controller']['health'] == 'healthy' and s['controller']['http'] == '200'
                        and s['controller']['image'] == image,
          'red_image': s['red']['running'] and s['red']['image'] == image,
          'sha': s['gene']['sha'] == sha, 'connected': s['gene']['guild_connected'] is True,
          'guild': s['gene']['guild_id'] == base['gene']['guild_id'],
          'presence': s['gene']['presence'] == base['gene']['presence'],
          'controls': s['gene']['controls_running'] is True,
          'fresh': s['gene']['age'] < 25 and time.time()-s['gene']['age'] > after,
          'fri_alive': s['fri']['running'] is True and not s['fri']['failed'] and s['fri']['age'] < 30}
bad = ','.join(k for k, v in checks.items() if not v)
print(bad)
sys.exit(1 if bad else 0)
PY
    ); then
      good=$(( good + 1 ))
      if (( good >= 6 )); then log "Gene healthy at $1"; return 0; fi
    else
      good=0
    fi
    sleep 5
  done
  echo "FAIL: Gene unhealthy at $1: $reason" >&2
  return 1
}

probe_fri() {  # sha image_id: 4 consecutive good samples within 180 s
  local deadline=$(( SECONDS + PROBE_WINDOW )) good=0 reason=''
  while (( SECONDS < deadline )); do
    if reason=$(python3 - "$(state)" "$1" "$2" "$BASELINE" "$FRI_HEALTH" <<'PY'
import json, sys
s, sha, image, base = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3], json.load(open(sys.argv[4]))
checks = {'image': s['fri_container']['running'] and s['fri_container']['image'] == image,
          'sha': s['fri']['sha'] == sha, 'connected': s['fri']['guild_connected'] is True,
          'guild': s['fri']['guild_id'] == base['fri']['guild_id'], 'presence': s['fri']['presence'] == base['fri']['presence'],
          'running': s['fri']['running'] is True, 'not_failed': not s['fri']['failed'], 'fresh': s['fri']['age'] < 30}
bad = ','.join(k for k, v in checks.items() if not v)
print(bad)
sys.exit(1 if bad else 0)
PY
    ); then
      good=$(( good + 1 ))
      if (( good >= 4 )); then
        log "Fri healthy at $1"
        python3 -c 'import json, sys; h = json.load(open(sys.argv[1]))
print("  fri health keys:", sorted(h), "heartbeat keys:", sorted(h.get("agent_heartbeat") or {}))' "$FRI_HEALTH"
        return 0
      fi
    else
      good=0
    fi
    sleep 5
  done
  echo "FAIL: Fri unhealthy at $1: $reason" >&2
  return 1
}

player_snapshot() {
  # The audio node's own counts from Lavalink's stats op. Lavalink 3.7 StatsCollector sums players
  # and playingPlayers over every connected client, so this probe session sees Red's players too.
  local config=$ROOT/secrets/audio.yml
  docker run -i --rm --network "container:$AUDIO" --user "$(stat -c %u:%g "$config")" --read-only --tmpfs /tmp \
    --cap-drop ALL --security-opt no-new-privileges:true -v "$config:/audio.yml:ro" "$(jget "$MANIFEST" old.runtime.id)" python - <<'PY'
import asyncio, json, aiohttp, yaml
config = yaml.safe_load(open('/audio.yml'))
password = config['lavalink']['server']['password']
port = (config.get('server') or {}).get('port', 2333)
async def main():
    headers = {'Authorization': str(password), 'User-Id': '1', 'Client-Name': 'gene-maintainer-probe', 'Num-Shards': '1'}
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(f'ws://127.0.0.1:{port}', headers=headers) as ws:
            async for message in ws:
                if message.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(message.data)
                    if data.get('op') == 'stats':
                        return {'players': data['players'], 'playing': data['playingPlayers']}
            raise SystemExit('the audio node closed before sending stats')
print(json.dumps(asyncio.run(asyncio.wait_for(main(), 90))))
PY
}

quiet() {  # wait_seconds: Red restarts only once the audio node reports no players at all
  local deadline=$(( SECONDS + $1 )) snapshot players playing
  while true; do
    snapshot=$(player_snapshot) || die 'could not read the audio node player state; not restarting Red'
    players=$(jget <(echo "$snapshot") players); playing=$(jget <(echo "$snapshot") playing)
    log "audio node: $players players, $playing playing"
    (( players == 0 )) && return 0
    (( SECONDS < deadline )) || die "the audio node still has $players players ($playing playing); not restarting Red. If Gene is sitting idle in voice, ask the owner before disconnecting it"
    sleep 60
  done
}

tree_hash() {  # dir: content, modes and owners of every entry
  python3 - "$1" <<'PY'
import hashlib, os, sys
root, digest = sys.argv[1], hashlib.sha256()
for base, dirs, files in sorted(os.walk(root)):
    dirs.sort()
    for name in [''] + sorted(files):
        path = os.path.join(base, name) if name else base
        st = os.lstat(path)
        digest.update(f'{os.path.relpath(path, root)}|{st.st_mode:o}|{st.st_uid}|{st.st_gid}|'.encode())
        if name:
            digest.update(hashlib.sha256(open(path, 'rb').read()).digest())
print(digest.hexdigest())
PY
}

disk_admission() {  # label=path:bytes ...; sums needs per filesystem and keeps 2 GiB spare on each
  python3 - "$@" <<'PY'
import os, sys
need = {}
for item in sys.argv[1:]:
    label, rest = item.split('=', 1)
    path, size = rest.rsplit(':', 1)
    dev = os.stat(path).st_dev
    need.setdefault(dev, [path, 0, []])
    need[dev][1] += int(size)
    need[dev][2].append(label)
for dev, (path, size, labels) in need.items():
    st = os.statvfs(path)
    free = st.f_bavail*st.f_frsize
    print(f'disk {path} ({"+".join(labels)}): {free/2**30:.1f} GiB free, {size/2**30:.1f} GiB needed')
    if free < size + 2*2**30:
        sys.exit('not enough disk on '+path)
PY
}
du_bytes() {  # path: its size in bytes
  # A file removed while du walks the tree, such as a running controller's SQLite journal, makes du
  # fail after it prints the total; that file just isn't counted, even if a new one appears since. Any
  # other error (a permission or I/O error, which would undercount) stops the script.
  local size errors line re="^du: cannot access '.*': No such file or directory$"
  errors=$(mktemp)
  size=$(LC_ALL=C du -sb "$1" 2>"$errors" | cut -f1) || true
  while IFS= read -r line; do
    [[ $line =~ $re ]] && continue
    rm -f "$errors"; die "could not measure $1: $line"
  done < "$errors"
  rm -f "$errors"
  [[ $size =~ ^[0-9]+$ ]] || die "could not measure $1"
  echo "$size"
}
measure() {  # var path: the path's size in bytes, into var. Measured in an assignment of its own, so a failure
  # stops this shell (mid-switch, by rolling back) instead of dropping out of an arithmetic sum (gene #100).
  local bytes
  bytes=$(du_bytes "$2") || die "could not measure $2"
  printf -v "$1" '%s' "$bytes"
}

rename_tree() {  # src dst: a single rename(2) that fails rather than copying; dst must not exist
  python3 - "$1" "$2" <<'PY'
import os, sys
src, dst = sys.argv[1:3]
if os.path.lexists(dst):
    sys.exit(dst+' already exists')
os.rename(src, dst)
PY
}

rename_preflight() {  # backup_dir: walk a probe dir through every directory the switch moves trees between
  # Equal device numbers are not enough: a bind mount shares them and still refuses rename(2).
  python3 - "$ROOT" "$STAGE" "$ROOT/releases" "$ROOT" "$1" <<'PY'
import os, re, sys, uuid
root, stage, *hops = sys.argv[1:]
# A bind mount on the same filesystem looks like a plain directory to stat, so read the mount table.
trees = [os.path.realpath(p) for p in (root+'/source', root+'/venv', stage+'/gene-src', stage+'/cogs-ready') if os.path.exists(p)]
with open('/proc/self/mountinfo') as info:
    for line in info:
        point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), line.split()[4])
        for tree in trees:
            if point == tree or point.startswith(tree+'/'):
                sys.exit(f'{point} is a mount point in {tree}, which the switch renames')
name = '.rename-probe-'+uuid.uuid4().hex
here = os.path.join(stage, name)
os.mkdir(here, 0o700)
try:
    for directory in hops + [stage]:
        target = os.path.join(directory, name)
        try:
            os.rename(here, target)
        except OSError as error:
            sys.exit(f'cannot rename {here} to {target} ({error.strerror}); the switch needs plain renames '
                     'between staging, releases/, the backups dir and the source tree')
        here = target
finally:
    os.rmdir(here)
print('switch moves are plain renames')
PY
}

installs_same() {  # live staged: two pyproject.toml files that differ in nothing the host venv installs from
  # The venv is an editable install of the source tree, so only metadata may change (gene #116). It relies on
  # python3's tomllib (Python 3.11 or later): without it, or with a file it can't parse, nothing passes.
  python3 - "$1" "$2" <<'PY'
import datetime, struct, sys
try:
    import tomllib
except ImportError:
    sys.exit("the host's python3 has no tomllib (Python 3.11 or later), so pyproject.toml can't be compared")
# Metadata only: nothing here decides what the editable install installs or how. Everything else must match,
# build-system, [project] dependencies, optional dependencies, requires-python, scripts, version and [tool.uv]
# among it.
METADATA = {'project': {'description', 'readme', 'license', 'license-files', 'authors', 'maintainers', 'keywords',
                        'classifiers', 'urls'},
            'tool': {'ruff', 'pytest'}}  # settings only those tools read
def parts(path):  # (installed, metadata): the file's tables split into what may change and what may not
    try:
        with open(path, 'rb') as handle:
            data = tomllib.load(handle)
    except (OSError, ValueError) as error:  # TOMLDecodeError is a ValueError
        sys.exit(f'could not parse {path}: {error}')
    metadata = {}
    for table, keys in METADATA.items():
        values = data.get(table, {})
        if not isinstance(values, dict):
            sys.exit(f'could not parse {path}: [{table}] is not a table')
        metadata[table] = {key: value for key, value in values.items() if key in keys}
        data[table] = {key: value for key, value in values.items() if key not in keys}
    return data, metadata
def same(a, b):  # equal and of the same types all the way down: true, 1 and 1.0 aren't the same setting
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[key], b[key]) for key in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (datetime.date, datetime.time)):  # as written: the same instant at another offset isn't (gene #124)
        return a.isoformat() == b.isoformat()
    if isinstance(a, float):  # bit for bit: 0.0 and -0.0 differ, and an unchanged nan is unchanged
        return struct.pack('>d', a) == struct.pack('>d', b)
    return a == b
def changed(old, new):  # dotted names of the top-level keys and table entries that differ
    names = []
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if isinstance(a, dict) and isinstance(b, dict):
            names += [f'{key}.{sub}' for sub in sorted(set(a) | set(b)) if not same(a.get(sub), b.get(sub))]
        elif not same(a, b):
            names.append(key)
    return names
(live, live_meta), (staged, staged_meta) = parts(sys.argv[1]), parts(sys.argv[2])
differences = changed(live, staged)
if differences:
    supported = {'project.dependencies', 'project.optional-dependencies', 'project.version', 'project.scripts',
                 'dependency-groups.dev'}
    unsupported = set(differences) - supported
    if unsupported:
        sys.exit('unsupported host venv change: '+', '.join(sorted(unsupported)))
    sys.exit(3)  # Supported, but needs a new environment.

print('pyproject.toml differs only in metadata:', ', '.join(changed(live_meta, staged_meta)) or 'formatting')
PY
}

build_host_venv() {
  # Never relocate a venv: its scripts contain absolute interpreter paths. Only the live alias moves.
  local target=$ROOT/host-venvs/${STAGE##*/} size
  mkdir -p "$ROOT/host-venvs"; chmod 755 "$ROOT/host-venvs"
  command -v uv > /dev/null || die 'dependency updates need uv on the bot host'
  clear_interrupted "$target"
  measure size "$(readlink -f "$ROOT/venv")"
  disk_admission "$@" "host_venv=$ROOT/host-venvs:$(( 2*size ))"
  python3 - "$STAGE/gene-src/uv.lock" <<'PYLOCK'
import sys, tomllib
with open(sys.argv[1], 'rb') as handle:
    lock = tomllib.load(handle)
for package in lock['package']:
    source = package['source']
    if source == {'editable': '.'} and package['name'] == 'gene-control':
        continue
    if set(source) != {'registry'}:
        sys.exit('unsupported host venv lock source: only hashed registry dependencies are supported')
    artifacts = package.get('wheels', []) + ([package['sdist']] if 'sdist' in package else [])
    if not artifacts or any(not item.get('hash', '').startswith('sha256:') for item in artifacts):
        sys.exit('host venv dependencies need SHA256 hashes in uv.lock')
PYLOCK
  open_for 'the host venv build'
  uv lock --check --project "$STAGE/gene-src"
  open_for 'the locked host venv sync'
  UV_PROJECT_ENVIRONMENT=$target uv sync --project "$STAGE/gene-src" --frozen --no-dev --no-default-groups --extra red --no-cache --python "$ROOT/venv/bin/python"
  # uv verifies registry artifacts against uv.lock hashes. Hatch's editable .pth must refer to the
  # final source location; direct_url is updated too so tooling reports the same editable source.
  python3 - "$target" "$STAGE/gene-src" "$ROOT/source" <<'PYVENV'
import json, pathlib, sys
from urllib.parse import unquote, urlsplit
venv, staged, live = (pathlib.Path(arg).resolve() for arg in sys.argv[1:])
site, = venv.glob('lib/python*/site-packages')
pth = site / '_editable_impl_gene_control.pth'
if pth.read_text().strip() != str(staged / 'src'):
    sys.exit('unsupported editable layout: expected Hatch path file')
pth.write_text(str(live / 'src')+'\n')
url, = site.glob('gene_control-*.dist-info/direct_url.json')
record = json.loads(url.read_text())
origin = urlsplit(record.get('url', ''))
if (set(record) != {'dir_info', 'url'} or record['dir_info'] != {'editable': True}
        or origin.scheme != 'file' or origin.netloc
        or pathlib.Path(unquote(origin.path)).resolve() != staged):
    sys.exit('unsupported editable install metadata')
record['url'] = live.as_uri()
url.write_text(json.dumps(record))
PYVENV
  chmod -R a+rX,go-w "$target"
  mset old_host_venv "$(readlink -f "$ROOT/venv")"
  mset host_venv "$target"
  mark host_venv_built
}

switch_host_venv() {
  has host_venv_built || return 0
  local target
  target=$(jget "$MANIFEST" host_venv)
  [[ -x $target/bin/python ]] || die 'planned host venv is missing'
  mark intent:venv_swap
  rename_tree "$ROOT/venv" "$B/installed-venv"
  ln -s "$target" "$ROOT/venv"
}

restore_host_venv() {
  has intent:venv_swap || return 0
  if [[ -e $B/installed-venv || -L $B/installed-venv ]]; then
    if [[ -L $ROOT/venv && $(readlink "$ROOT/venv") == "$(jget "$MANIFEST" host_venv)" ]]; then
      rm "$ROOT/venv"
    fi
    rename_tree "$B/installed-venv" "$ROOT/venv"
  fi
  [[ -x $ROOT/venv/bin/python ]] || die 'old host venv is missing'
}

check_manifest() {  # Every phase after baseline runs against the same G, F and images.
  [[ -f $MANIFEST ]] || die 'no manifest; run baseline'
  [[ $(jget "$MANIFEST" gene) == "$G" && $(jget "$MANIFEST" fri) == "$F" ]] || die 'manifest is for a different G/F'
  python3 - "$MANIFEST" "${BATCH_TARGET_TOPOLOGY:-}" <<'PY' || die 'invalid target topology'
import json, sys
with open(sys.argv[1]) as source:
    m = json.load(source)
target = m.get('target_topology', 'separate')
if target not in ('separate', 'embedded') or (sys.argv[2] and sys.argv[2] != target):
    sys.exit(1)
if target == 'embedded' and (m.get('gene') != m.get('old_gene') or m.get('fri') == m.get('old_fri')):
    sys.exit(1)
PY
  local kind name
  for kind in old new; do
    for name in runtime worker fri; do
      python3 -c 'import json, sys; m = json.load(open(sys.argv[1])); sys.exit(0 if sys.argv[3] in m.get(sys.argv[2], {}) else 1)' \
        "$MANIFEST" "$kind" "$name" || continue
      [[ $(image_id "$(jget "$MANIFEST" "$kind.$name.tag")") == "$(jget "$MANIFEST" "$kind.$name.id")" ]] && continue
      # The new images are provisional until stage's checks pass: a stage the close cut off may have rebuilt one
      # after recording it, and the next stage builds, records and checks them all again (gene #63).
      if [[ $kind == new ]] && ! has staged; then
        log "image $(jget "$MANIFEST" "$kind.$name.tag") changed since an unfinished stage recorded it; stage records it again"
        continue
      fi
      die "image $(jget "$MANIFEST" "$kind.$name.tag") changed since it was recorded"
    done
  done
}

baseline() {
  local tool
  [[ ${BATCH_TARGET_TOPOLOGY:-separate} == separate || ${BATCH_TARGET_TOPOLOGY:-} == embedded ]] || die 'unknown target topology'
  if [[ ${BATCH_TARGET_TOPOLOGY:-separate} == embedded ]]; then
    [[ $G == "$OLD_G" && $F != "$OLD_F" ]] || die 'embedded target requires a same-Gene Fri change'
  fi
  for tool in docker flock python3 sha256sum tar cmp; do command -v "$tool" > /dev/null || die "$tool is missing"; done
  [[ $OLD_G =~ ^[0-9a-f]{40}$ && $OLD_F =~ ^[0-9a-f]{40}$ ]] || die 'the release.env files do not name the live Gene and Fri'
  gene_changes || fri_changes || die "Gene ${G:0:7} and Fri ${F:0:7} are already live; nothing to release"
  local owner file current
  owner=$(db_owner)
  for file in "$DB-wal" "$DB-shm" "$DB-journal"; do
    current=$(sidecar_owner "$file") || die "could not read the owner of ${file##*/}"
    [[ -z $current || $current == "$owner" ]] || die "${file##*/} is not owned by the database owner"
  done
  mkdir -p "$STAGE"; chmod 700 "$ROOT/staging" "$STAGE"
  local snapshot runtime_tag fri_tag
  snapshot=$(state)
  runtime_tag=$(jget <(echo "$snapshot") gene_env.GENE_RUNTIME_IMAGE)
  fri_tag=$(jget <(echo "$snapshot") fri_env.FRI_RUNTIME_IMAGE)
  python3 - "$snapshot" "$OLD_G" "$OLD_F" "$(image_id "$runtime_tag")" "$(image_id "$fri_tag")" \
    "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$runtime_tag")" \
    "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$fri_tag")" <<'PY'
import json, sys
s, old_g, old_f, runtime_id, fri_id, runtime_label, fri_label = json.loads(sys.argv[1]), *sys.argv[2:8]
checks = {
    'active_sha': s['settings'].get('active_sha') == old_g, 'previous_sha': len(s['settings'].get('previous_sha') or '') == 40,
    'gene_env': s['gene_env']['GENE_RELEASE_SHA'] == old_g, 'runtime_label': runtime_label == old_g,
    'worker_pin': s['worker_pin'] == 'gene-worker:'+old_g, 'source': s['source'] in ('unmarked', old_g),
    'controller': s['controller']['health'] == 'healthy' and s['controller']['http'] == '200' and s['controller']['image'] == runtime_id,
    'red': s['red']['running'] and s['red']['image'] == runtime_id,
    'gene_health': s['gene']['sha'] == old_g and s['gene']['age'] < 25 and s['gene']['guild_connected'] is True
                   and s['gene']['controls_running'] is True and s['gene']['presence'] is not None,
    'fri_env': s['fri_env']['FRI_RELEASE_SHA'] == old_f and fri_label == old_f, 'fri_record': s['fri_record_sha'] == old_f,
    'fri_container': s['fri_container']['running'] and s['fri_container']['image'] == fri_id,
    'fri_active_sha': s['settings'].get('fri_active_sha') in (None, old_f),
    'fri_health': s['fri']['sha'] == old_f and s['fri']['age'] < 30 and s['fri']['guild_connected'] is True
                  and s['fri']['running'] is True and not s['fri']['failed'] and s['fri']['presence'] is not None}
bad = [k for k, v in checks.items() if not v]
if bad:
    print(json.dumps(s))
    sys.exit('live state is not the expected healthy release: '+', '.join(bad))
print('live state matches Gene', old_g[:7], 'and Fri', old_f[:7])
PY
  if [[ ! -f $BASELINE ]]; then
    echo "$snapshot" > "$BASELINE"
    python3 - "$MANIFEST" "$G" "$F" "$OLD_G" "$OLD_F" "$runtime_tag" "$(image_id "$runtime_tag")" "gene-worker:$OLD_G" \
      "$(image_id "gene-worker:$OLD_G")" "$fri_tag" "$(image_id "$fri_tag")" "${BATCH_TARGET_TOPOLOGY:-separate}" <<'PY'
import json, os, sys
path, g, f, old_g, old_f, rt, rid, wt, wid, ft, fid, topology = sys.argv[1:13]
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as out:
    json.dump({'gene': g, 'fri': f, 'old_gene': old_g, 'old_fri': old_f,
               'target_topology': topology,
               'old': {'runtime': {'tag': rt, 'id': rid}, 'worker': {'tag': wt, 'id': wid}, 'fri': {'tag': ft, 'id': fid}}},
              out, indent=1)
PY
    mark baseline
  else
    check_manifest
    log 'baseline already recorded; live state still healthy at the old release'
  fi
  if ! gene_changes; then log "Gene ${G:0:7} is live: this release changes only Fri"
  elif ! fri_changes; then log "Fri ${F:0:7} is live: this release changes only Gene"; fi
  echo "$snapshot"
}

stage() {
  need baseline; check_manifest
  has staged && { log 'already staged'; return; }
  local names=() name file kind
  if gene_changes; then names+=(gene); fi
  if fri_changes; then names+=(fri); fi
  for name in "${names[@]}"; do
    [[ -f $STAGE/$name.tar && -f $STAGE/$name.tar.sha256 ]] || die "upload $STAGE/$name.tar and $name.tar.sha256 first"
    (cd "$STAGE" && sha256sum -c "$name.tar.sha256")
    python3 - "$STAGE/$name.tar" "$([[ $name == gene ]] && echo "$G" || echo "$F")" <<'PYARCHIVE'
import sys, tarfile
with tarfile.open(sys.argv[1], 'r:') as archive:
    commit = archive.pax_headers.get('comment')
if commit != sys.argv[2]:
    sys.exit('archive commit is missing or does not match requested SHA')
PYARCHIVE
    mset "archives.$name" "$(cut -d' ' -f1 "$STAGE/$name.tar.sha256")"
  done
  if gene_changes; then [[ ! -e $ROOT/releases/$G ]] || die "$ROOT/releases/$G already exists; inspect it before staging"; fi
  # Every size is read in an assignment of its own and checked, so a failed read stops the phase rather than
  # dropping out of a sum (gene #100).
  local images=0 size db_size red_size source_size fri_size tars=0 gene_tar docker_root disk
  for kind in runtime worker fri; do
    changes "$kind" || continue
    size=$(docker image inspect -f '{{.Size}}' "$(jget "$MANIFEST" "old.$kind.tag")") || die "could not read the size of the old $kind image"
    [[ $size =~ ^[0-9]+$ ]] || die "could not read the size of the old $kind image: $size"
    images=$(( images + size ))
  done
  measure db_size "$ROOT/data/controller"
  for name in "${names[@]}"; do
    size=$(stat -c %s "$STAGE/$name.tar") || die "could not read the size of $name.tar"
    [[ $size =~ ^[0-9]+$ ]] || die "could not read the size of $name.tar: $size"
    tars=$(( tars + size ))
  done
  docker_root=$(docker info -f '{{.DockerRootDir}}') || die 'could not read the Docker root dir'
  disk=("docker=$docker_root:$images" "staging=$STAGE:$(( 2*tars + 2*db_size ))")
  mkdir -p "$ROOT/backups" "$FRI_ROOT/backups"
  if gene_changes; then
    mkdir -p "$ROOT/releases"
    rename_preflight "$ROOT/backups"
    gene_tar=$(stat -c %s "$STAGE/gene.tar")
    measure red_size "$ROOT/data/red"
    measure source_size "$ROOT/source"
    disk+=("gene_backup=$ROOT/backups:$(( db_size + red_size + source_size ))"
           "releases=$ROOT/releases:$gene_tar" "source=$ROOT:$gene_tar")
  fi
  if fri_changes; then
    measure fri_size "$ROOT/data/fri"
    disk+=("fri_backup=$FRI_ROOT/backups:$(( fri_size + db_size ))")
  fi
  if gene_changes; then clear_interrupted "$ROOT/host-venvs/${STAGE##*/}"; fi
  disk_admission "${disk[@]}"
  for name in "${names[@]}"; do
    clear_interrupted "$STAGE/$name-src"
    mkdir -m 700 "$STAGE/$name-src"
    tar -x --no-same-owner -f "$STAGE/$name.tar" -C "$STAGE/$name-src"
    chmod -R a+rX,go-w "$STAGE/$name-src"
  done
  if gene_changes; then
    echo "$G" > "$STAGE/gene-src/.release-sha"
    local install_change=0
    installs_same "$ROOT/source/pyproject.toml" "$STAGE/gene-src/pyproject.toml" || install_change=$?
    [[ $install_change == 0 || $install_change == 3 ]] || die 'unsupported host venv plan; source is untouched'
    if ! cmp -s "$ROOT/source/uv.lock" "$STAGE/gene-src/uv.lock" || [[ $install_change == 3 ]]; then
      build_host_venv "${disk[@]}"
    fi
    for file in ops/compose.yml ops/fri-compose.yml ops/gene-worker.service ops/gene-deployer.service; do
      if ! cmp -s "$ROOT/source/$file" "$STAGE/gene-src/$file"; then
        diff -u "$ROOT/source/$file" "$STAGE/gene-src/$file" || true
        [[ ${ALLOW_OPS_DIFF:-} == 1 ]] || die "$file changed; review the diff, then rerun with ALLOW_OPS_DIFF=1"
      fi
    done
    # The cog release, prepared now so downtime only renames it into place.
    clear_interrupted "$STAGE/cogs-ready"
    mkdir -m 755 "$STAGE/cogs-ready"
    cp -r "$STAGE/gene-src/cogs" "$STAGE/cogs-ready/cogs"
    chown -R 0:0 "$STAGE/cogs-ready"
    find "$STAGE/cogs-ready" -type d -exec chmod 755 {} +
    find "$STAGE/cogs-ready" -type f -exec chmod 444 {} +
    mset cogs "$(tree_hash "$STAGE/cogs-ready")"
    log 'building Gene images'
    open_for 'the Gene runtime build'
    docker build -q -f "$STAGE/gene-src/ops/Dockerfile" --target runtime \
      --label org.opencontainers.image.revision="$G" -t "gene-runtime:$G" "$STAGE/gene-src"
    open_for 'the Gene worker build'
    docker build -q -f "$STAGE/gene-src/ops/Dockerfile" --target worker \
      --label org.opencontainers.image.revision="$G" -t "gene-worker:$G" "$STAGE/gene-src"
  fi
  if fri_changes; then
    log 'building the Fri image'
    open_for 'the Fri build'
    docker build -q -f "$STAGE/fri-src/ops/Dockerfile" --build-arg FRI_RELEASE_SHA="$F" \
      -t "fri-runtime:$F" "$STAGE/fri-src"
  fi
  local image label tag
  for image in "runtime:gene-runtime:$G" "worker:gene-worker:$G" "fri:fri-runtime:$F"; do
    kind=${image%%:*}; tag=${image#*:}
    if changes "$kind"; then
      label=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$tag")
      [[ $label == "${tag#*:}" ]] || die "$tag label is $label"
      mset "new.$kind.tag" "$tag"; mset "new.$kind.id" "$(image_id "$tag")"
    else  # Unchanged: the new release keeps the live image.
      mset "new.$kind.tag" "$(jget "$MANIFEST" "old.$kind.tag")"; mset "new.$kind.id" "$(jget "$MANIFEST" "old.$kind.id")"
    fi
  done
  open_for 'the isolated import checks'
  log 'isolated import checks'
  local isolated=(forward_docker run --rm --network none --user 10001:10001 --read-only --tmpfs /tmp --cap-drop ALL
                  --security-opt no-new-privileges:true)
  if gene_changes; then
    "${isolated[@]}" "gene-runtime:$G" python -c 'import gene.api, gene.store, gene.runtime, gene.fri_release, gene.fri_reply_checks, gene.deploy, gene.provenance_downgrade; print("gene imports ok")'
    "${isolated[@]}" "gene-worker:$G" codex --version
  fi
  if fri_changes; then
    "${isolated[@]}" "fri-runtime:$F" python -c 'import fri.fri, fri.fri_eval, fri.fri_request_eval; print("fri imports ok")'
  fi
  open_for 'the controller contract check'
  log 'controller contract on synthetic state'
  local contract
  contract=$("${isolated[@]}" --tmpfs /data:uid=10001,gid=10001 -e GENE_DB=/data/synthetic.sqlite3 \
    -e GENE_RUNTIME_TOKEN=synthetic-runtime-token-0000000000000000 -e GENE_WORKER_TOKEN=synthetic-worker-token-00000000000000000 \
    -e GENE_DEPLOY_TOKEN=synthetic-deploy-token-00000000000000000 -e GENE_FRI_TOKEN=synthetic-fri-token-0000000000000000000000 \
    "$(jget "$MANIFEST" new.runtime.tag)" python -c '
import json
from fastapi.testclient import TestClient
from gene.api import create_app
client = TestClient(create_app())
assert client.get("/health").status_code == 200
response = client.get("/fri/contract", headers={"Authorization": "Bearer synthetic-fri-token-0000000000000000000000"})
assert response.status_code == 200, response.status_code
print(json.dumps(response.json()))')
  echo "$contract"
  "${isolated[@]}" "$(jget "$MANIFEST" new.fri.tag)" python -c 'import json, sys
from fri.fri_protocol import compatible
assert compatible(json.loads(sys.argv[1])), "Fri rejects the candidate controller contract"
print("fri accepts the contract")' "$contract"
  if gene_changes; then
    open_for 'the audio player check'
    log 'audio player snapshot works'
    player_snapshot
  fi
  mark staged
}

w5_purge_db() {  # directory database allow-absent: caller must first exclude every live writer
  docker run -i --rm --network none --user 10001:10001 --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges:true -v "$1:/controller-data" "$(jget "$MANIFEST" new.fri.id)" \
    python - "/controller-data/$2" "$3" <<'PY'
import sqlite3, sys
from fri.state.fri_followup_store import purge
names = {'followup_consent', 'followup_pending', 'followup_spent', 'followup_channels'}
with sqlite3.connect('file:'+sys.argv[1]+'?mode=rw', uri=True, isolation_level=None) as db:
    db.execute('BEGIN IMMEDIATE')
    found = dict(db.execute("SELECT name,type FROM sqlite_master WHERE name IN (?,?,?,?)", tuple(names)))
    if not found and sys.argv[2] == 'yes':
        db.commit()
    elif set(found) == names and all(kind == 'table' for kind in found.values()):
        columns = {
            'followup_consent': [('user_id', 'TEXT', 0, 1), ('started', 'REAL', 1, 0)],
            'followup_pending': [('turn_id', 'INTEGER', 0, 1)] +
                [(name, 'TEXT', 1, 0) for name in ('answer_key', 'guild_id', 'channel_id', 'user_id', 'source_id', 'source_version')] +
                [('revision', 'INTEGER', 1, 0), ('event', 'TEXT', 1, 0), ('event_at', 'REAL', 1, 0),
                 ('expires_at', 'REAL', 1, 0), ('claim', 'TEXT', 0, 0)],
            'followup_spent': [('user_id', 'TEXT', 1, 1), ('event', 'TEXT', 1, 2), ('event_at', 'REAL', 1, 3),
                               ('spent_at', 'REAL', 1, 0), ('source_id', 'TEXT', 1, 0)],
            'followup_channels': [('channel_id', 'TEXT', 0, 1), ('spent_at', 'REAL', 1, 0)],
        }
        if any([(row[1], row[2], row[3], row[5]) for row in db.execute('PRAGMA table_info('+name+')')] != expected
               for name, expected in columns.items()):
            raise ValueError('Unexpected follow-up columns')
        purge(db)
        db.commit()
    else:
        raise ValueError('Unexpected follow-up schema')
PY
}

rehearse() {  # Migrate copies of the live DB with G, then start the exact rollback image on them.
  need staged; check_manifest
  has rehearsed && { log 'already rehearsed'; return; }
  if [[ $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("target_topology", "separate"))' "$MANIFEST") == embedded ]]; then
    (
      test=$STAGE/dbtest
      [[ ! -e $test ]] || die 'rehearsal directory already exists'
      trap 'rm -rf "$test"' EXIT
      owner=$(db_owner)
      install -d -m 700 -o "${owner%:*}" -g "${owner#*:}" "$test"
      db_copy "$test" forward.sqlite3
      run=(forward_docker run --rm --network none --user "$owner" --read-only --tmpfs /tmp --cap-drop ALL
           --security-opt no-new-privileges:true -v "$test:/controller-data")
      "${run[@]}" -e GENE_DB=/controller-data/forward.sqlite3 -e FRI_DATA=/data \
        -e GENE_RUNTIME_TOKEN=synthetic-runtime-token-0000000000000000 \
        -e GENE_FRI_TOKEN=synthetic-fri-token-0000000000000000000000 \
        -e GENE_GUILD_ID=444 -e GENE_OWNER_ID=555 "$(jget "$MANIFEST" new.fri.id)" python -c '
from fastapi.testclient import TestClient
from fri.state.api import create_app
from fri.state.embed import settings_from_env
client = TestClient(create_app(settings_from_env()))
if client.get("/health").status_code != 200: raise SystemExit("embedded rehearsal health failed")'
      open_for 'the embedded purge rehearsal'
      w5_purge_db "$test" forward.sqlite3 no
      "${run[@]}" --env-file "$ROOT/secrets/controller.env" -e GENE_DB=/controller-data/forward.sqlite3 \
        "$(jget "$MANIFEST" old.runtime.id)" python -c '
from fastapi.testclient import TestClient
from gene.api import create_app
client = TestClient(create_app())
if client.get("/health").status_code != 200: raise SystemExit("old controller rehearsal health failed")'
    )
    mark rehearsed
    return
  fi
  if ! gene_changes; then
    log "Gene stays at ${G:0:7}: no database migration to rehearse"
    mset downgrades ''
    mark rehearsed
    return
  fi
  local old new owner
  old=$(jget "$MANIFEST" old.runtime.id); new=$(jget "$MANIFEST" new.runtime.id); owner=$(db_owner)
  (
    test=$STAGE/dbtest
    [[ ! -e $test ]] || { echo "FAIL: $test exists; remove it first" >&2; exit 1; }
    trap 'rm -rf "$test"' EXIT  # The copies hold member data; never leave them behind.
    install -d -m 700 -o "${owner%:*}" -g "${owner#*:}" "$test"
    run=(forward_docker run --rm --network none --user "$owner" --read-only --tmpfs /tmp --cap-drop ALL
         --security-opt no-new-privileges:true --env-file "$ROOT/secrets/controller.env" -v "$test:/data")
    # Asked of both images with a probe that answers yes or no, so one that fails to start stops here
    # rather than skipping a step. The rollback runs exactly the recorded list.
    downgrades=()
    for module in "${DOWNGRADE_MODULES[@]}"; do
      if has_module "$module" "${run[@]}" "$new" && ! has_module "$module" "${run[@]}" "$old"; then downgrades+=("$module"); fi
    done
    mset downgrades "${downgrades[*]}"
    echo "a rollback downgrades: ${downgrades[*]:-nothing, the old release has every feature G has a downgrade for}"
    for copy in forward downgrade; do open_for "the $copy copy"; db_copy "$test" "$copy.sqlite3"; done
    start='import sys
from fastapi.testclient import TestClient
from gene.api import create_app
client = TestClient(create_app())
assert client.get("/health").status_code == 200
print(sys.argv[1], "controller starts; status keys:", sorted(client.app.state.store.status()))'
    open_for 'the forward rehearsal'
    "${run[@]}" -e GENE_DB=/data/forward.sqlite3 "$new" python -c "$start" new
    "${run[@]}" -e GENE_DB=/data/forward.sqlite3 "$old" python -c "$start" old-on-migrated
    "${run[@]}" -e GENE_DB=/data/forward.sqlite3 "$old" python -c '
import uuid
from gene.config import Settings
from gene.store import Store
settings = Settings.from_env()
job = Store(settings.db).request(settings.guild_id, "0", "rehearsal:"+uuid.uuid4().hex, "", "rehearsal write")
assert isinstance(job, dict) and job.get("id"), job
print("old code wrote a request on the migrated schema:", job["state"])'
    open_for 'the downgrade rehearsal'
    "${run[@]}" -e GENE_DB=/data/downgrade.sqlite3 "$new" python -c "$start" new
    for module in "${downgrades[@]}"; do
      if [[ $module == gene.profile_downgrade ]]; then
        # A profile removal on the copy, so the downgrade must keep it in every configured channel. Without
        # the channels in controller.env it refuses, which a rollback must not find out halfway through.
        "${run[@]}" -e GENE_DB=/data/downgrade.sqlite3 "$new" python -c '
import sqlite3
from gene.config import Settings
with sqlite3.connect(Settings.from_env().db) as db:
    db.execute("INSERT INTO personal_note_removals VALUES (?,?,?,?,?)", ("0", "server", "0", "rehearsal", 0))'
      fi
      downgrade_step "$module" /data/downgrade.sqlite3 "${run[@]}" "$new"
      if [[ $module == gene.profile_downgrade ]]; then
        "${run[@]}" -e GENE_DB=/data/downgrade.sqlite3 "$new" python -c '
import sqlite3
from gene.config import Settings
with sqlite3.connect(Settings.from_env().db) as db:
    kept = db.execute("SELECT count(*) FROM personal_note_removals WHERE digest=? AND channel_id!=?", ("rehearsal", "server")).fetchone()[0]
    left = db.execute("SELECT count(*) FROM personal_note_removals WHERE channel_id=?", ("server",)).fetchone()[0]
assert kept and not left, (kept, left)
print("profile downgrade keeps a removal in", kept, "channels")'
      fi
    done
    "${run[@]}" -e GENE_DB=/data/downgrade.sqlite3 "$old" python -c "$start" old-after-downgrade
  )
  mark rehearsed
}

state_value() {  # dotted.key of a fresh state read; use it in an assignment, so a failed read stops the phase
  local snapshot
  snapshot=$(state)
  jget <(echo "$snapshot") "$1"
}

fence() {  # Pause new work, let current work finish, then stop the worker and deployer.
  # Checked against the live setting every time, so a fence after resume pauses again. The intent
  # line and the pause's audit id are the ownership record: resume unpauses only while the latest pause
  # in the journal is ours and the controller has recorded no pause or resume after it. The pause itself
  # rechecks the setting, so one made between this read and it is never taken for ours.
  local paused busy waited=0
  paused=$(state_value settings.paused)
  [[ $paused == true || $paused == false ]] || die "unexpected paused setting: $paused"
  if [[ $paused == false ]]; then
    mark intent:pause
    pause_development
  fi
  while true; do
    busy=$(state_value busy_jobs)
    [[ $busy == 0 && ! -e $ROOT/deploy-result.json ]] && break
    (( waited < WAIT_WINDOW )) || die 'work is still building or deploying after 30 minutes; development stays paused'
    log 'waiting for current work to finish'; sleep 30; waited=$(( waited + 30 ))
  done
  if ! touched; then
    # Someone else paused development before this batch touched it, so that pause stays theirs (skipped:pause).
    # The stop is journaled before it happens all the same: if the fence dies after it, resume-old starts the
    # worker and deployer again and reports the pause it leaves (gene #94).
    mark intent:pause; mark skipped:pause
  fi
  systemctl stop gene-worker gene-deployer || die 'the worker and deployer did not stop'
  if systemctl is-active -q gene-worker || systemctl is-active -q gene-deployer; then die 'worker or deployer still active'; fi
  busy=$(state_value busy_jobs)
  [[ $busy == 0 ]] || die 'a job started while stopping the units'
  [[ ! -e $ROOT/deploy-result.json ]] || die 'a deployment receipt appeared'
  log 'development fenced: paused, idle, worker and deployer stopped'
}

drain() {
  need baseline; check_manifest
  fence
  if ! has drained; then
    local used
    # The fence waits out a deployment claimed before the pause, and that one used today's batch. This
    # batch changed nothing but the fence, and the deployment may have moved Gene, so development
    # resumes as it is, without the old-pair check resume-old makes. The batch never goes forward.
    if [[ -z $EXCEPTION && -z $CRITICAL ]] && used=$(drained_today); then
      log "today's batch was used during the drain ($used)"
      resume_as_is
      die "today's batch was used during the drain ($used); $(resumed_as), and this pair waits for a later day"
    fi
    audit "$DRAINED" "${STAGE##*/}"  # Before the journal line, so a drained batch always holds the controller's claims.
    mark drained
  fi
  if closed_during 'the drain'; then
    resume_old
    die 'the window closed during the drain; development resumed at the old release, and this pair waits for a later window'
  fi
}

on_gene_error() {
  # errtrace also fires this inside command substitutions; only the main shell rolls back.
  [[ $BASHPID == "$$" ]] || exit 1
  trap - ERR
  SWITCHING=0
  echo 'FAIL: Gene switch failed; rolling back' >&2
  rollback_gene
  exit 1
}

gene_disk() {  # What the switch itself writes: the backups, the cogs and the source move.
  local db_size red_size source_size cogs_size tree_size
  measure db_size "$ROOT/data/controller"
  measure red_size "$ROOT/data/red"
  measure source_size "$ROOT/source"
  measure cogs_size "$STAGE/cogs-ready"
  measure tree_size "$STAGE/gene-src"
  disk_admission "gene_backup=$ROOT/backups:$(( db_size + red_size + source_size ))" \
    "releases=$ROOT/releases:$cogs_size" "source=$ROOT:$tree_size"
}

backup_db() {  # dir: an online copy at dir/db/controller.sqlite3, made as the DB owner, then root-only
  local owner
  owner=$(db_owner)
  install -d -m 700 -o "${owner%:*}" -g "${owner#*:}" "$1/db"
  db_copy "$1/db" controller.sqlite3
  chown -R 0:0 "$1/db"
  chmod 600 "$1/db/controller.sqlite3"
}

gene() {
  need staged rehearsed drained; check_manifest
  no_rollback
  if ! gene_changes; then
    if ! has gene_recorded; then
      fence  # Re-verified, not trusted from the drain marker.
      verify old
      mark gene_recorded
    fi
    log "Gene stays at ${G:0:7}"
    return
  fi
  if has gene_recorded; then verify_gene_only; return; fi
  has gene_attempted && die 'an earlier Gene attempt is in the journal; finish rollback-gene, then stage again in a fresh directory'
  fence  # Re-verified, not trusted from the drain marker.
  verify old
  [[ ! -e $ROOT/releases/$G ]] || die "$ROOT/releases/$G appeared after staging"
  [[ $(tree_hash "$STAGE/cogs-ready") == "$(jget "$MANIFEST" cogs)" ]] || die 'staged cogs changed'
  rename_preflight "$ROOT/backups"
  gene_disk
  quiet "$WAIT_WINDOW"
  verify old  # The wait can be long; the backup must describe the release it backs up.
  local B
  B=$ROOT/backups/maintainer-batch-$G-$(date +%s)
  mkdir -m 700 "$B"
  backup_db "$B"
  # cp -p keeps each file's mode and owner, so a rollback puts back exactly what was there.
  cp -p "$ROOT/release.env" "$B/release.env"
  cp -p "$ROOT/secrets/worker.env" "$B/worker.env"
  cp -p "$FRI_ROOT/release.env" "$B/fri-release.env"
  cp -p "$FRI_ROOT/release.json" "$B/fri-release.json"
  mset backup "$B"
  rename_preflight "$B"
  # Nothing has changed yet. From here on every failure rolls back from this complete backup.
  if closed_during 'the Gene backup'; then
    resume_old
    die 'the window closed before the Gene switch; nothing switched, development resumed at the old release'
  fi
  mark gene_attempted
  SWITCHING=1
  trap on_gene_error ERR
  gene_disk
  mark intent:cogs
  rename_tree "$STAGE/cogs-ready" "$ROOT/releases/$G"
  quiet 0  # A fresh player snapshot right before Red stops.
  mark intent:red_stop
  local stopped
  stopped=$(date +%s 2>/dev/null || true)
  compose_gene stop red
  ! container_running "$RED" || die 'Red did not stop'
  tar -C "$ROOT/data" -czf "$B/red.tar.gz" red
  mark intent:source_swap
  rename_tree "$ROOT/source" "$B/installed-source"
  rename_tree "$STAGE/gene-src" "$ROOT/source"
  switch_host_venv
  mark intent:env
  cp -p "$ROOT/release.env" "$ROOT/release.env.tmp"
  printf 'GENE_RELEASE_SHA=%s\nGENE_ROOT=%s\nGENE_RUNTIME_IMAGE=gene-runtime:%s\n' "$G" "$ROOT" "$G" > "$ROOT/release.env.tmp"
  mv "$ROOT/release.env.tmp" "$ROOT/release.env"
  mark intent:worker
  sed -i "s|^GENE_WORKER_IMAGE=.*|GENE_WORKER_IMAGE=gene-worker:$G|" "$ROOT/secrets/worker.env"
  [[ $(grep -Fxc -- "GENE_WORKER_IMAGE=gene-worker:$G" "$ROOT/secrets/worker.env" || true) == 1 ]] || die 'worker image not pinned'
  [[ $(stat -c %a:%u:%g "$ROOT/secrets/worker.env") == $(stat -c %a:%u:%g "$B/worker.env") ]] || die 'worker.env mode changed'
  local started
  started=$(epoch)
  mark intent:start_new
  repair_sidecars
  compose_gene up -d --no-deps --force-recreate controller red
  probe_gene "$G" "$started" "$(jget "$MANIFEST" new.runtime.id)"
  RESTART_S=$(since "$stopped")
  mark intent:record
  settings_transition "$OLD_G" "$(jget "$BASELINE" settings.previous_sha)" "$G" "$OLD_G" maintainer_deployed
  mark gene_recorded
  trap - ERR
  SWITCHING=0
  verify_gene_only
}

verify_gene_only() {  # After the Gene switch, before Fri: Gene new, Fri still old and alive.
  local s; s=$(state)
  python3 - "$s" "$G" "$OLD_G" <<'PY'
import json, sys
s, g, old = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
assert s['settings'].get('active_sha') == g and s['settings'].get('previous_sha') == old, s['settings']
assert s['gene']['sha'] == g and s['gene_env']['GENE_RELEASE_SHA'] == g and s['worker_pin'] == 'gene-worker:'+g, s
assert s['source'] == g, s['source']
print('Gene switched to', g[:7], '; Fri still', s['fri']['sha'][:7])
PY
}

restore_file() {  # backup live: the backup's exact bytes, mode and owner, put back atomically
  if cmp -s "$1" "$2" && [[ $(stat -c %a:%u:%g "$1") == "$(stat -c %a:%u:%g "$2")" ]]; then return 0; fi
  cp -p "$1" "$2.restore-tmp"
  mv "$2.restore-tmp" "$2"
  cmp -s "$1" "$2" || die "$2 not restored"
}

old_fri_pinned() {  # The old Fri's exact pins and record are in place and its image is running.
  # Health is checked separately: a broken new controller can degrade an old Fri's heartbeat.
  local B
  B=$(backup_dir)
  cmp -s "$B/fri-release.env" "$FRI_ROOT/release.env" && cmp -s "$B/fri-release.json" "$FRI_ROOT/release.json" || return 1
  python3 - "$(state)" "$OLD_F" "$(jget "$MANIFEST" old.fri.id)" <<'PY'
import json, sys
s, old_f, image = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
sys.exit(0 if (s['settings'].get('fri_active_sha') in (None, old_f) and s['fri_container']['running']
               and s['fri_container']['image'] == image) else 1)
PY
}

lock_fri() {  # gene.fri_release's own lock, held until this process exits, so no coordinator runs meanwhile
  exec 9>> "$FRI_ROOT/release.lock"
  flock -n 9 || die 'a Fri release holds its lock; let it finish, then repeat rollback-gene'
}

w5_development_stopped() {
  local unit observed
  for unit in gene-worker gene-deployer; do
    observed=$(systemctl show -p ActiveState -p UnitFileState "$unit") || return 1
    [[ $observed == $'ActiveState=inactive\nUnitFileState=masked' ||
       $observed == $'UnitFileState=masked\nActiveState=inactive' ]] || return 1
  done
}

w5_db_owner() {
  local file owner
  [[ $(db_owner) == 10001:10001 ]] || die 'controller database owner differs from Fri'
  for file in "$DB-wal" "$DB-shm" "$DB-journal"; do
    owner=$(sidecar_owner "$file") || die 'cannot inspect database sidecar owner'
    [[ -z $owner || $owner == 10001:10001 ]] || die 'controller sidecar owner differs from Fri'
  done
}

prepare_embedded_original() {  # Call directly under the batch lock; retain the Fri lock for the switch.
  lock_fri
  need drained; check_manifest
  [[ $G == "$OLD_G" ]] || die 'embedded preparation requires the same Gene release'
  w5_db_owner
  W5_READ_ONLY=1 verify old || die 'old release verification failed'
  w5_development_stopped || die 'development units must be masked and inactive'
  local bundle=$STAGE/w5-original.json digest image active prepared=0
  image=$(jget "$MANIFEST" old.runtime.id) || die 'old controller image is missing'
  active=$(W5_READ_ONLY=1 state | python3 -c 'import json,sys
live=json.load(sys.stdin)["settings"]; baseline=json.load(open(sys.argv[1]))["settings"]
slot=lambda s: {"present":"fri_active_sha" in s,"value":s.get("fri_active_sha")}
if slot(live)!=slot(baseline) or (slot(live)["present"] and slot(live)["value"]!=sys.argv[2]): raise SystemExit(1)
print(json.dumps(slot(live)))' "$BASELINE" "$OLD_F") || die 'active Fri slot changed since baseline'
  if has intent:w5_prepare; then
    [[ $(tail -n 1 "$JOURNAL") == intent:w5_prepare ]] || die 'invalid preparation journal'
    prepared=1
  fi
  digest=$(PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$bundle" "$CONTROLLER" "$image" "$OLD_F" "$MANIFEST" "$prepared" "$active" <<'PY'
import json, sys
from gene.fri_release import FriRelease
fri, root, bundle, name, image, old_fri, manifest, prepared, active = sys.argv[1:]
with open(manifest) as src:
    pins = json.load(src)
expected = pins.get('w5_original')
if (prepared == '1' or 'w5_original' in pins) and not isinstance(expected, str):
    raise SystemExit('Missing or malformed original bundle digest')
print(FriRelease(fri, root).prepare_original(bundle, name, image, old_fri, expected, pins['old']['fri']['id'], json.loads(active)))
PY
  ) || die 'original bundle or writer validation failed'
  w5_development_stopped || die 'development state changed during preparation'
  if (( ! prepared )); then
    mset w5_original "$digest" || die 'could not record the original bundle'
  fi
  sync "$MANIFEST" "$STAGE" || die 'could not sync the original bundle reference'
  if (( prepared )); then
    sync "$JOURNAL" || die 'could not sync the existing preparation intent'
  else
    mark intent:w5_prepare || die 'could not record the preparation intent'
  fi
  [[ $(jget "$MANIFEST" w5_original) == "$digest" && $(tail -n 1 "$JOURNAL") == intent:w5_prepare ]] ||
    die 'original bundle reference or preparation intent changed'
}

w5_observe() {  # state [three recorded IDs]: use the real strict inventory and inspect boundary
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE/w5-original.json" "$MANIFEST" "$@" <<'PY'
import hashlib, json, sys
from gene.fri_release import FriRelease
fri, root, path, manifest, wanted, *ids = sys.argv[1:]
with open(path, 'rb') as source:
    data = source.read()
with open(manifest) as source:
    pins = json.load(source)
if hashlib.sha256(data).hexdigest() != pins['w5_original']:
    raise ValueError('Original bundle changed')
bundle = json.loads(data)
writer = bundle['writer']
release = FriRelease(fri, root)
result = []
for index, (name, image) in enumerate((('gene-controller-1', pins['old']['runtime']['id']),
                                       ('gene-red-1', pins['old']['runtime']['id']),
                                       ('fri-runtime-1', pins['old']['fri']['id']))):
    expected = ids[index] if ids else writer['id'] if index == 0 else bundle['identities'][name]
    if index and expected != bundle['identities'][name]:
        raise ValueError('Original container identity changed')
    if index == 0 and (writer['name'] != name or writer['image'] != image or expected != writer['id']):
        raise ValueError('Original writer identity changed')
    state, ident = release.writer_state(name, image, expected)
    if state != wanted:
        raise ValueError('Original container state changed')
    result.append(ident)
print(' '.join(result))
PY
}

w5_authority() {
  python3 - "$FRI_ROOT/w5-owner.json" "$STAGE" "$G" "$F" <<'PY'
import hashlib, json, os, re, sys
from pathlib import Path
owner_path, stage = Path(sys.argv[1]), Path(sys.argv[2])
if owner_path.is_symlink() or not owner_path.is_file() or stage.is_symlink():
    raise SystemExit('invalid topology owner')
info = owner_path.stat()
if info.st_mode & 0o077 or info.st_uid != (owner_path.parent/'install.json').stat().st_uid:
    raise SystemExit('topology owner is not private')
stage = stage.resolve(strict=True)
with owner_path.open() as source:
    owner = json.load(source)
manifest, bundle, journal = (stage / n for n in ('manifest.json', 'w5-original.json', 'journal'))
if any(p.is_symlink() or not p.is_file() for p in (manifest, bundle, journal)):
    raise SystemExit('missing owned release data')
with manifest.open() as source:
    pins = json.load(source)
with bundle.open('rb') as source:
    data = source.read()
    digest = hashlib.sha256(data).hexdigest()
original = json.loads(data)
lines = journal.read_text().splitlines()
if (not isinstance(owner, dict) or owner != {'stage': str(stage), 'manifest': str(manifest), 'bundle': digest}
        or pins.get('w5_original') != digest or pins.get('target_topology') != 'embedded'
        or pins.get('gene') != sys.argv[3] or pins.get('fri') != sys.argv[4]
        or pins.get('old_gene') != sys.argv[3] or pins.get('old_fri') == sys.argv[4]
        or original.get('writer', {}).get('image') != pins.get('old', {}).get('runtime', {}).get('id')
        or original.get('fri_image') != pins.get('old', {}).get('fri', {}).get('id')
        or not re.fullmatch('[a-f0-9]{40}', str(pins.get('old_fri', '')))
        or lines.count('intent:w5_prepare') != 1):
    raise SystemExit('foreign or invalid topology owner')
for before, after in (('intent:w5_prepare', 'intent:w5_first_stop'),
                      ('intent:w5_first_stop', 'done:w5_old_stopped'),
                      ('done:w5_old_stopped', 'intent:w5_embedded_start'),
                      ('intent:w5_embedded_start', 'done:w5_embedded_healthy'),
                      ('done:w5_embedded_healthy', 'intent:w5_red_rebind'),
                      ('intent:w5_red_rebind', 'done:w5_red_healthy'),
                      ('done:w5_red_healthy', 'intent:w5_receipt'),
                      ('intent:w5_receipt', 'done:w5_receipt'),
                      ('intent:w5_embedded_start', 'done:w5_purge'),
                      ('intent:w5_first_stop', 'intent:w5_old_start'),
                      ('intent:w5_old_start', 'intent:w5_red_restore'),
                      ('intent:w5_red_rebind', 'intent:w5_red_restore'),
                      ('intent:w5_old_start', 'done:w5_old_healthy')):
    if lines.count(after) > 1 or (after in lines and (before not in lines or lines.index(before) >= lines.index(after))):
        raise SystemExit('invalid topology journal')
if 'intent:w5_first_stop' in lines:
    entries = [line for line in lines if line.startswith('w5:old:')]
    if len(entries) != 1 or not re.fullmatch(r'w5:old:(?:[a-f0-9]{64}:){2}[a-f0-9]{64}', entries[0]):
        raise SystemExit('invalid old identities')
embedded = [line for line in lines if line.startswith('w5:embedded:')]
if (len(embedded) > 1 or (embedded and (not re.fullmatch(r'w5:embedded:[a-f0-9]{64}', embedded[0])
        or 'intent:w5_embedded_start' not in lines
        or lines.index(embedded[0]) < lines.index('intent:w5_embedded_start')
        or ('intent:w5_old_start' in lines and lines.index(embedded[0]) > lines.index('intent:w5_old_start'))))):
    raise SystemExit('invalid embedded identity')
for prefix, required in (('w5:red:', 'intent:w5_red_rebind'), ('w5:red_restored:', 'intent:w5_red_restore')):
    entries = [line for line in lines if line.startswith(prefix)]
    if (len(entries) > 1 or (entries and (not re.fullmatch(re.escape(prefix)+r'[a-f0-9]{64}', entries[0])
            or required not in lines or lines.index(entries[0]) < lines.index(required)))):
        raise SystemExit('invalid Red identity')
    if prefix == 'w5:red:' and entries and 'intent:w5_old_start' in lines and lines.index(entries[0]) > lines.index('intent:w5_old_start'):
        raise SystemExit('rebound Red identity recorded after old start')
if ('intent:w5_embedded_start' in lines and 'intent:w5_old_start' in lines
        and ('done:w5_purge' not in lines or lines.index('done:w5_purge') > lines.index('intent:w5_old_start'))):
    raise SystemExit('old start precedes purge')
started = [line for line in lines if line.startswith('w5:restore_started')]
if (len(started) > 1 or ('intent:w5_old_start' in lines and not started)
        or (started and (not re.fullmatch(r'w5:restore_started:[1-9][0-9]*', started[0])
            or 'intent:w5_first_stop' not in lines or lines.index(started[0]) < lines.index('intent:w5_first_stop')
            or ('intent:w5_old_start' in lines and lines.index(started[0]) > lines.index('intent:w5_old_start'))
            or ('intent:w5_embedded_start' in lines and ('done:w5_purge' not in lines
                or lines.index(started[0]) < lines.index('done:w5_purge')))
            or ('intent:w5_receipt' in lines and lines.index(started[0]) < lines.index('intent:w5_receipt'))))):
    raise SystemExit('invalid old-start timestamp checkpoint')
for earlier, later in (('intent:w5_receipt', 'intent:w5_old_start'),
                       ('intent:w5_red_restore', 'done:w5_old_healthy')):
    if earlier in lines and later in lines and lines.index(earlier) > lines.index(later):
        raise SystemExit('invalid recovery ordering')
PY
}

w5_file_receipt() {
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" "$1" "$2" <<'PY'
import json, sys
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage, at, mode = sys.argv[1:]
stage = Path(stage)
FriRelease(fri, root).w5_record(json.loads((stage/'w5-original.json').read_bytes()),
    json.loads((stage/'manifest.json').read_bytes()), stage, int(at), mode, True)
PY
}

w5_preflight() {  # independently check phase-qualified files and DB slot with a read-only mount
  local receipt=no env=no at=0 slot strict=${1:-no}
  w5_authority || die 'topology owner changed'
  w5_development_stopped || die 'development masks changed'
  w5_db_owner
  if has intent:w5_receipt && ! has intent:w5_old_start && ! grep -q '^w5:restore_started:' "$JOURNAL"; then
    receipt=yes
    at=$(sed -n 's/^w5:receipt_at://p' "$JOURNAL")
    [[ $at =~ ^[0-9]+$ && $at != 0 ]] || die 'invalid Fri receipt timestamp'
  fi
  if has done:w5_old_stopped && ! has intent:w5_old_start && ! grep -q '^w5:restore_started:' "$JOURNAL"; then env=yes; fi
  if [[ $strict == new ]]; then
    need done:w5_receipt done:w5_red_healthy fri_switched
    ! has intent:rollback && ! has intent:w5_old_start && ! has intent:w5_red_restore && ! has done:w5_purge &&
      ! grep -q '^w5:restore_started:' "$JOURNAL" || die 'W5 rollback has started'
  fi
  slot=$(PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" "$at" "$receipt" "$env" "$strict" <<'PY'
import json, sys
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage, at, receipt, env, strict = sys.argv[1:]
stage = Path(stage)
bundle = json.loads((stage/'w5-original.json').read_bytes())
pins = json.loads((stage/'manifest.json').read_bytes())
release = FriRelease(fri, root)
release.w5_inputs(bundle, pins, stage, int(at), receipt == 'yes', env == 'yes')
if strict == 'new':
    if receipt != 'yes' or env != 'yes' or release.env.read_bytes() != release.environment(pins['fri']):
        raise ValueError('New Fri pins are not committed')
    release.w5_record(bundle, pins, stage, int(at), 'require_new', True)
print(json.dumps(bundle['active_slot']))
PY
  ) || die 'original files or Fri receipt changed'
  W5_READ_ONLY=1 db_py "$slot" "$F" "$receipt" "$strict" <<'PY' || die 'Fri active slot changed'
import json, sqlite3, sys
slot, target, transition, strict = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
if (not isinstance(slot, dict) or set(slot) != {'present', 'value'} or type(slot['present']) is not bool
        or (slot['present'] and not isinstance(slot['value'], str))
        or (not slot['present'] and slot['value'] is not None)):
    raise ValueError('Invalid original active slot')
with sqlite3.connect('file:/data/gene.sqlite3?mode=ro', uri=True, timeout=30) as db:
    row = db.execute("SELECT value FROM settings WHERE key='fri_active_sha'").fetchone()
current = (row is not None, row[0] if row else None)
allowed = [(slot['present'], slot['value'])]
if transition == 'yes':
    allowed.append((True, target))
if current not in allowed or (strict == 'new' and current != (True, target)):
    raise ValueError('Unexpected Fri active slot')
PY
}

w5_receipt() {  # new|old: reconcile only the journal-authorized Fri slot and record
  local mode=$1 at slot
  has intent:w5_receipt && ! has intent:w5_old_start || die 'Fri receipt transition is not authorized'
  w5_preflight
  at=$(sed -n 's/^w5:receipt_at://p' "$JOURNAL")
  [[ $at =~ ^[0-9]+$ && $at != 0 ]] || die 'invalid Fri receipt timestamp'
  slot=$(python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))["active_slot"]))' "$STAGE/w5-original.json")
  w5_file_receipt "$at" check || die 'Fri receipt is outside the recorded pair'
  db_py "$slot" "$F" "$mode" <<'PY' || die 'Fri active slot is outside the recorded pair'
import json, sqlite3, sys, time
slot, sha, mode = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
if (not isinstance(slot, dict) or set(slot) != {'present', 'value'} or type(slot['present']) is not bool
        or (not slot['present'] and slot['value'] is not None)):
    raise ValueError('Invalid baseline active slot')
db = sqlite3.connect('/data/gene.sqlite3', timeout=30, isolation_level=None)
db.execute('BEGIN IMMEDIATE')
row = db.execute("SELECT value FROM settings WHERE key='fri_active_sha'").fetchone()
current = (row is not None, row[0] if row else None)
old, new = (slot['present'], slot['value']), (True, sha)
if current not in (old, new):
    raise ValueError('Unexpected active Fri slot')
target = new if mode == 'new' else old
if current != target:
    if target[0]:
        db.execute("INSERT INTO settings VALUES ('fri_active_sha', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (target[1],))
    else:
        db.execute("DELETE FROM settings WHERE key='fri_active_sha'")
    db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
               (time.time(), 'maintainer:codex', 'fri_release', sha, 'deployed' if mode == 'new' else 'restored by rollback'))
db.execute('COMMIT')
PY
  w5_preflight
  w5_file_receipt "$at" "$mode" || die 'cannot update Fri receipt'
}

w5_rollback() {
  w5_authority || die 'topology owner changed'
  w5_development_stopped || die 'development units are not masked and inactive'
  check_manifest
  w5_preflight
  if ! has intent:w5_first_stop; then
    w5_db_owner
    W5_READ_ONLY=1 verify old || die 'old release verification failed'
    w5_observe running > /dev/null || die 'original writer is not running'
    mark done:w5_no_effects
    rm "$FRI_ROOT/w5-owner.json"
    sync "$FRI_ROOT"
    return
  fi
  local allow_new=no allow_red=no absent=no new_id='' red_id='' started
  has intent:w5_embedded_start && allow_new=yes
  has intent:w5_red_rebind && allow_red=yes
  has done:w5_embedded_healthy || absent=yes
  new_id=$(sed -n 's/^w5:embedded://p' "$JOURNAL")
  [[ -z $new_id || $new_id =~ ^[a-f0-9]{64}$ ]] || die 'invalid embedded identity'
  red_id=$(sed -n 's/^w5:red://p' "$JOURNAL")
  [[ -z $red_id || $red_id =~ ^[a-f0-9]{64}$ ]] || die 'invalid Red identity'
  if [[ $allow_new == yes ]]; then
    [[ $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$(jget "$MANIFEST" new.fri.id)") == "$F" ]] || die 'new Fri revision changed'
  fi
  if ! has intent:w5_old_start; then
    has intent:rollback || mark intent:rollback
    PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" "$allow_new" "$new_id" "$JOURNAL" "$allow_red" "$red_id" <<'PY' || die 'cannot prove writers stopped'
import json, sys
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage, allow_new, new_id, journal, allow_red, red_id = sys.argv[1:]
stage = Path(stage)
FriRelease(fri, root).recovery_quiesce(json.loads((stage/'w5-original.json').read_bytes()),
    json.loads((stage/'manifest.json').read_bytes()), allow_new == 'yes', new_id or None, journal, allow_red == 'yes', red_id or None)
PY
    w5_preflight
    if [[ $allow_new == yes ]] && ! has done:w5_purge; then
      w5_purge_db "$ROOT/data/controller" gene.sqlite3 "$absent" || die 'current database purge refused'
      mark done:w5_purge
    fi
    if has intent:w5_receipt; then w5_receipt old; fi
    w5_preflight
    PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" <<'PY' || die 'cannot restore original Fri pins'
import json, sys
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage = sys.argv[1:]
stage = Path(stage)
FriRelease(fri, root).w5_restore_env(json.loads((stage/'w5-original.json').read_bytes()),
    json.loads((stage/'manifest.json').read_bytes()))
PY
    w5_preflight
    started=$(sed -n 's/^w5:restore_started://p' "$JOURNAL")
    if [[ -z $started ]]; then
      started=$(epoch)
      [[ $started =~ ^[0-9]+$ && $started != 0 ]] || die 'old start time is unavailable'
      mark "w5:restore_started:$started"
    fi
    check_manifest
    mark intent:w5_old_start
  else
    [[ $allow_new == no ]] || has done:w5_purge || die 'old start lacks the purge checkpoint'
  fi
  started=$(sed -n 's/^w5:restore_started://p' "$JOURNAL")
  [[ $started =~ ^[0-9]+$ && $started != 0 ]] || die 'invalid old start time'
  new_id=$(sed -n 's/^w5:embedded://p' "$JOURNAL")
  [[ -z $new_id || $new_id =~ ^[a-f0-9]{64}$ ]] || die 'invalid embedded identity'
  red_id=$(sed -n 's/^w5:red://p' "$JOURNAL")
  local step
  for step in controller fri red; do
    check_manifest
    w5_preflight
    PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" "$started" "$allow_new" "$new_id" "$allow_red" "$red_id" "$JOURNAL" "$step" <<'PY' || die 'old services could not be restored'
import json, sys
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage, after, allow_new, new_id, allow_red, red_id, journal, step = sys.argv[1:]
stage = Path(stage)
FriRelease(fri, root).recovery_restore(json.loads((stage/'w5-original.json').read_bytes()),
    json.loads((stage/'manifest.json').read_bytes()), float(after), allow_new == 'yes', new_id or None,
    allow_red == 'yes', red_id or None, journal, step)
PY
  done
  probe_gene "$OLD_G" "$started" "$(jget "$MANIFEST" old.runtime.id)" || die 'old Gene health failed'
  probe_fri "$OLD_F" "$(jget "$MANIFEST" old.fri.id)" || die 'old Fri health failed'
  W5_READ_ONLY=1 verify old || die 'old release verification failed'
  w5_development_stopped || die 'development masks changed'
  has done:w5_old_healthy || mark done:w5_old_healthy
  rm "$FRI_ROOT/w5-owner.json"
  sync "$FRI_ROOT"
}

w5_repeat_no_effects() {
  lock_fri
  check_manifest
  w5_development_stopped || die 'development units are not masked and inactive'
  w5_db_owner
  W5_READ_ONLY=1 verify old || die 'old release verification failed'
  w5_observe running > /dev/null || die 'original writer is not running'
}

w5_repeat_restored() {
  lock_fri
  check_manifest
  w5_development_stopped || die 'development units are not masked and inactive'
  w5_db_owner
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" <<'PY' || die 'old identities changed'
import hashlib, json, sys
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage = sys.argv[1:]
stage = Path(stage)
data = (stage/'w5-original.json').read_bytes()
pins = json.loads((stage/'manifest.json').read_bytes())
if hashlib.sha256(data).hexdigest() != pins['w5_original']:
    raise ValueError('Original bundle changed')
lines = (stage/'journal').read_text().splitlines()
red = [line.removeprefix('w5:red_restored:') for line in lines if line.startswith('w5:red_restored:')]
if len(red) > 1:
    raise ValueError('Invalid restored Red identity')
FriRelease(fri, root).recovery_check(json.loads(data), pins, allow_red='intent:w5_red_rebind' in lines, red_id=red[0] if red else None)
PY
  W5_READ_ONLY=1 verify old || die 'old release verification failed'
}

w5_verify_embedded() {
  w5_authority || return 1
  w5_development_stopped || return 1
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$STAGE" "$BASELINE" "$GENE_HEALTH" <<'PY'
import json, sys, time
from pathlib import Path
from gene.fri_release import FriRelease
fri, root, stage, baseline, health = sys.argv[1:]
stage = Path(stage); bundle = json.loads((stage/'w5-original.json').read_bytes())
pins = json.loads((stage/'manifest.json').read_bytes()); lines = (stage/'journal').read_text().splitlines()
def one(prefix):
    values = [line.removeprefix(prefix) for line in lines if line.startswith(prefix)]
    if len(values) != 1:
        raise ValueError('Missing or ambiguous W5 checkpoint')
    return values[0]
release = FriRelease(fri, root)
classified = release.recovery_classify(bundle, pins, True, one('w5:embedded:'),
                                       allow_red=True, red_id=one('w5:red:'))
if (classified['gene-controller-1'][0] != 'stopped' or classified['fri-runtime-1'][0] != 'running'
        or classified['gene-red-1'][0] != 'running'):
    raise ValueError('Embedded topology changed')
if release.writer_state('gene-controller-1', pins['old']['runtime']['id'], bundle['writer']['id']) != ('stopped', bundle['writer']['id']):
    raise ValueError('Standalone writer is not stopped')
if release.embedded_healthy(pins['fri'], pins['new']['fri']['id'], float(one('w5:started:'))) != one('w5:embedded:'):
    raise ValueError('Embedded identity changed')
state, ident, _ = release.red_state(pins, {'http://embedded-controller:8787'}, one('w5:red:'))
value = json.loads(Path(health).read_text()); base = json.loads(Path(baseline).read_text())['gene']
if (state != 'running' or ident != one('w5:red:') or value.get('sha') != pins['gene']
        or value.get('guild_connected') is not True or value.get('controls_running') is not True
        or str(value.get('guild_id')) != base['guild_id'] or value.get('presence') != base['presence']
        or not float(one('w5:red_started:')) < value.get('at', 0) <= time.time()
        or time.time()-value.get('at', 0) >= 25):
    raise ValueError('Red health is not fresh')
PY
}

w5_forward() {
  prepare_embedded_original  # retains both locks
  local ids controller red fri expected runtime_image
  expected=$(jget "$MANIFEST" new.fri.id)
  runtime_image=$(jget "$MANIFEST" old.runtime.id)
  [[ $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$expected") == "$F" ]] || die 'new Fri revision changed'
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" <<'PY' || die 'embedded private input refused'
import sys
from gene.fri_release import FriRelease
FriRelease(sys.argv[1], sys.argv[2]).embedded_input()
PY
  ids=$(w5_observe running) || die 'old identities are not running'
  read -r controller red fri <<< "$ids"
  w5_development_stopped || die 'development state changed'
  w5_db_owner
  open_for 'the embedded switch'
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$STAGE" "$(jget "$MANIFEST" w5_original)" <<'PY' || die 'cannot claim topology'
import os, sys
from pathlib import Path
from gene.private_files import private_json
root, stage, digest = Path(sys.argv[1]), Path(sys.argv[2]).resolve(), sys.argv[3]
owner = root/'w5-owner.json'
if os.path.lexists(owner):
    raise ValueError('Topology already owned')
private_json(owner, {'stage': str(stage), 'manifest': str(stage/'manifest.json'), 'bundle': digest})
fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(fd)
finally:
    os.close(fd)
PY
  W5_OWNED=1
  [[ $(w5_observe running "$controller" "$red" "$fri") == "$ids" ]] || die 'old identities changed'
  w5_db_owner; w5_development_stopped || die 'development state changed'
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" -c 'import sys; from gene.fri_release import FriRelease; FriRelease(sys.argv[1], sys.argv[2]).embedded_input()' "$FRI_ROOT" "$ROOT" || die 'embedded input changed'
  open_for 'the first embedded stop'
  mark "w5:old:$controller:$red:$fri"
  mark intent:w5_first_stop
  docker stop "$red" "$fri"
  docker stop "$controller"
  w5_observe stopped "$controller" "$red" "$fri" > /dev/null || die 'old containers not positively stopped'
  w5_db_owner
  mark done:w5_old_stopped
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" <<'PY' || die 'embedded private input changed'
import sys
from gene.fri_release import FriRelease
FriRelease(sys.argv[1], sys.argv[2]).embedded_input()
PY
  PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$F" <<'PY' || die 'cannot prepare Fri pins'
import sys
from gene.fri_release import FriRelease
release = FriRelease(sys.argv[1], sys.argv[2])
release.write(release.env, release.environment(sys.argv[3]))
PY
  open_for 'embedded Fri start'
  local started
  started=$(epoch)
  mark "w5:started:$started"
  mark intent:w5_embedded_start
  FRI_RUNTIME_IMAGE="$expected" FRI_EMBEDDED_ENV="$FRI_ROOT/embedded.env" FRI_CONTROLLER_DIR="$ROOT/data/controller" \
    docker compose --project-name fri --env-file "$FRI_ROOT/release.env" -f "$ROOT/source/ops/fri-compose.yml" \
      -f "$ROOT/source/ops/fri-embedded.yml" up -d --no-deps --pull never --force-recreate runtime
  local embedded
  embedded=$(PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$F" "$expected" "$started" <<'PY'
import sys
from gene.fri_release import FriRelease
print(FriRelease(sys.argv[1], sys.argv[2]).embedded_healthy(sys.argv[3], sys.argv[4], float(sys.argv[5])))
PY
  ) || die 'embedded Fri health failed; journal owns recovery'
  mark "w5:embedded:$embedded"
  mark done:w5_embedded_healthy
  open_for 'the Red rebind'
  local red_started rebound receipt_at
  red_started=$(epoch); [[ $red_started =~ ^[0-9]+$ && $red_started != 0 ]] || die 'Red start time is unavailable'
  mark "w5:red_started:$red_started"
  mark intent:w5_red_rebind
  GENE_RUNTIME_IMAGE="$runtime_image" docker compose --project-name gene --env-file "$ROOT/release.env" \
    -f "$ROOT/source/ops/compose.yml" -f "$ROOT/source/ops/red-embedded.yml" up -d --no-deps --pull never --force-recreate red
  rebound=$(PYTHONPATH="$ROOT/source/src" "$ROOT/venv/bin/python" - "$FRI_ROOT" "$ROOT" "$MANIFEST" <<'PY'
import json, sys
from gene.fri_release import FriRelease
fri, root, manifest = sys.argv[1:]
state, ident, _ = FriRelease(fri, root).red_state(json.load(open(manifest)), {'http://embedded-controller:8787'})
if state != 'running':
    raise ValueError('Red is not running')
print(ident)
PY
  ) || die 'rebound Red identity failed'
  mark "w5:red:$rebound"
  w5_verify_embedded || die 'embedded pair health failed'
  mark done:w5_red_healthy
  receipt_at=$(epoch)
  [[ $receipt_at =~ ^[0-9]+$ && $receipt_at != 0 ]] || die 'Fri receipt time is unavailable'
  mark "w5:receipt_at:$receipt_at"
  mark intent:w5_receipt
  w5_receipt new
  mark done:w5_receipt
  mark fri_switched
}

restore_old_fri() {
  # Called with the Fri lock held. Before any Gene downgrade, the Fri that ran against the old
  # controller must be back. This puts the pre-switch pins and record back byte for byte, so it
  # also reconciles an interrupted Fri release, and it needs no healthy controller.
  if old_fri_pinned; then log "Fri $OLD_F is pinned and running; its health is checked once Gene is restored"; return 0; fi
  local B
  B=$(backup_dir)
  log "restoring Fri $OLD_F from the switch backup"
  mark intent:fri_restore
  restore_file "$B/fri-release.env" "$FRI_ROOT/release.env"
  fri_compose stop runtime
  ! container_running "$FRI" || die 'Fri did not stop'
  restore_file "$B/fri-release.json" "$FRI_ROOT/release.json"
  set_fri_active "$OLD_F"
  fri_compose up -d --no-deps --force-recreate runtime
  old_fri_pinned || die 'Fri restore finished but its state does not match the old release'
  mark fri_restored
}

rollback_gene() {
  # Reconciles from actual state, so it is safe to repeat. errexit stays on: any failure stops here.
  trap - ERR
  SWITCHING=0
  aborting && die 'nothing was changed: an earlier rollback-gene stopped before it restored development, so run resume-old first'
  local B prev old_id owner checked=0
  B=$(backup_dir)
  prev=$(jget "$BASELINE" settings.previous_sha)
  old_id=$(jget "$MANIFEST" old.runtime.id)
  owner=$(db_owner)
  repair_sidecars
  log 'rollback: check that live state is built from the recorded releases'
  pair_check || checked=$?
  if (( checked == 3 )) && fenced_by_rollback; then
    # A deployment moved Gene, and an earlier run of this rollback only fenced: its fence timed out while the
    # deployment ran, or found another change beside it that has been put back since. Either way this rollback
    # changed nothing but its fence, so development goes back as it is, as below.
    resume_as_is
    die "Gene moved after an earlier rollback-gene fenced development; nothing was rolled back and $(resumed_as)"
  fi
  (( checked == 0 )) || exit 1
  # From here the forward phases refuse: a half-done rollback is finished by repeating rollback-gene. Every run
  # journals its start, so resume-old can tell a rollback ran after an earlier stop (as_is).
  mark intent:rollback
  log 'rollback: fence development'
  fence
  lock_fri
  # The fence can wait for work that finishes a deployment, so check again with nothing left running.
  log 'rollback: check again with development fenced and Fri releases locked out'
  pair_check || checked=$?
  if (( checked == 3 )); then
    # A deployment the fence waited out moved Gene, and it explains every change (pair_check): this rollback
    # changed nothing but its fence, so development goes back as it is (gene #93). The stop is journaled first,
    # as the drain's is: if restoring stops, resume-old replays it. Any other change keeps the fence (exit 1).
    resume_as_is
    die "Gene moved during the fence; nothing was rolled back and $(resumed_as)"
  fi
  (( checked == 0 )) || exit 1
  mark intent:restore  # From here it restores: a later stop is no longer one after only a fence (fenced_by_rollback).
  log 'rollback: Fri first'
  restore_old_fri
  if has intent:start_new && ! has done:downgrade; then
    log 'rollback: stop the new controller and Red, then downgrade the database with G tools'
    compose_gene stop controller red
    if container_running "$CONTROLLER" || container_running "$RED"; then die 'controller or Red still running'; fi
    repair_sidecars
    local run=(docker run --rm --network none --user "$owner" --read-only --tmpfs /tmp --cap-drop ALL
               --security-opt no-new-privileges:true --env-file "$ROOT/secrets/controller.env"
               -v "$ROOT/data/controller:/data" "$(jget "$MANIFEST" new.runtime.id)")
    local list downgrades module
    list=$(jget "$MANIFEST" downgrades)  # Worked out and run on a copy by rehearse.
    read -ra downgrades <<< "$list"
    for module in "${downgrades[@]}"; do downgrade_step "$module" /data/gene.sqlite3 "${run[@]}"; done
    mark done:downgrade
  fi
  log 'rollback: pins'
  restore_file "$B/release.env" "$ROOT/release.env"
  restore_file "$B/worker.env" "$ROOT/secrets/worker.env"
  restore_host_venv
  log 'rollback: source'
  if [[ -f $ROOT/source/.release-sha && $(cat "$ROOT/source/.release-sha") == "$G" ]]; then
    local failed=$B/failed-source
    [[ ! -e $failed ]] || failed=$B/failed-source-$(date +%s%N 2>/dev/null || echo "$$-$RANDOM")
    rename_tree "$ROOT/source" "$failed"
  fi
  if [[ ! -e $ROOT/source ]]; then
    [[ -d $B/installed-source ]] || die 'neither the new nor the old source is in place; operator recovery required'
    rename_tree "$B/installed-source" "$ROOT/source"
  fi
  [[ $(source_state) == "$(jget "$BASELINE" source)" ]] || die 'old source not in place'
  log 'rollback: old controller and Red'
  if [[ $(container_image "$CONTROLLER") == "$old_id" && $(container_image "$RED") == "$old_id" ]] \
     && container_running "$CONTROLLER" && container_running "$RED" && probe_gene "$OLD_G" 0 "$old_id"; then
    log 'old controller and Red already running'
  else
    local started
    started=$(epoch)
    repair_sidecars
    compose_gene up -d --no-deps --force-recreate controller red
    probe_gene "$OLD_G" "$started" "$old_id"
  fi
  log 'rollback: release settings'
  settings_transition "$G" "$OLD_G" "$OLD_G" "$prev" maintainer_rollback
  probe_fri "$OLD_F" "$(jget "$MANIFEST" old.fri.id)"
  verify old
  has gene_rolled_back || mark gene_rolled_back
  log 'Gene rolled back. Workers stay stopped and development stays paused; run resume-old when settled.'
}

fri() {
  need gene_recorded; check_manifest
  no_rollback
  if [[ $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("target_topology", "separate"))' "$MANIFEST") == embedded ]]; then
    w5_forward
    return
  fi
  if has fri_switched || ! fri_changes; then
    probe_fri "$F" "$(jget "$MANIFEST" new.fri.id)"  # Unchanged: the live Fri, now against the new Gene.
    has fri_switched || mark fri_switched
    return
  fi
  if ! gene_changes && ! has fri_backup; then
    # The pins and record rollback-fri restores. Taken once, before the first attempt: a retry after a
    # crash must not record its partial state as the old release.
    fence
    verify old
    local B
    B=$ROOT/backups/maintainer-fri-$F-$(date +%s)
    mkdir -m 700 "$B"
    cp -p "$FRI_ROOT/release.env" "$B/fri-release.env"
    cp -p "$FRI_ROOT/release.json" "$B/fri-release.json"
    mset backup "$B"
    mark fri_backup
  fi
  if closed_during 'the Fri preparation'; then
    if gene_changes; then rollback_gene; fi
    resume_old
    die 'the window closed before the Fri switch; development resumed at the old release'
  fi
  mark intent:fri
  local switching
  switching=$(date +%s 2>/dev/null || true)
  if ! "$ROOT/venv/bin/python" -m gene.fri_release "$F"; then
    repair_sidecars
    echo 'FAIL: Fri release failed. State for reconciliation:' >&2
    state
    local latest
    latest=$(find "$FRI_ROOT/backups" -maxdepth 1 -name "*-$F" -printf '%T@ %p\n' | sort -n | tail -1 | cut -d' ' -f2-)
    if [[ -n $latest && -f $latest/failure.json ]]; then cat "$latest/failure.json"; fi
    if gene_changes; then die 'workers stay stopped; rollback-gene restores the old Fri first, from any partial state'; fi
    die 'workers stay stopped; gene.fri_release put the old Fri back if it could, and rollback-fri restores it from any partial state'
  fi
  repair_sidecars
  probe_fri "$F" "$(jget "$MANIFEST" new.fri.id)"
  RESTART_S=$(since "$switching")
  mark fri_switched
}

w5_ready() {
  w5_preflight new
  check_manifest
  [[ $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$(jget "$MANIFEST" new.fri.id)") == "$F" ]] || die 'new Fri revision changed'
  W5_READ_ONLY=1 verify new || die 'embedded release is not healthy'
}
w5_verified_off() {
  [[ -f $JOURNAL ]] && awk '
    $0 == "evals_started" {decision = 0; verified = 0}
    $0 == "evaluated" {decision = 1; verified = 0}
    $0 == "verified_off" && decision {verified = 1}
    END {exit !(decision && verified)}' "$JOURNAL"
}

w5_window_recover() {
  w5_rollback
  [[ ! -e $FRI_ROOT/w5-owner.json && ! -L $FRI_ROOT/w5-owner.json ]] || die 'W5 ownership remains'
  W5_OWNED=0
  W5_READ_ONLY=1 resume_old w5
  die 'the window closed before the evals finished; the release was rolled back and development resumed at the old release'
}

evals() {
  need fri_switched; check_manifest
  mark evals_started  # Whatever an earlier run passed or had accepted no longer counts.
  local suite failed=()
  for suite in requests sass controls; do
    if closed_during "the evals (before $suite)"; then
      if [[ $W5_OWNED == 1 ]]; then
        w5_window_recover
      elif gene_changes; then rollback_gene; else rollback_fri; fi
      resume_old
      die 'the window closed before the evals finished; the release was rolled back and development resumed at the old release'
    fi
    if [[ $W5_OWNED == 1 ]]; then
      w5_ready
      if closed_during "the evals (before $suite)"; then w5_window_recover; fi
    fi
    log "eval suite $suite"
    if docker exec "$FRI" python -m fri.fri_eval --suite "$suite" > "$STAGE/eval-$suite.jsonl" 2>&1; then
      echo "suite $suite passed"
    else
      echo "suite $suite FAILED"
      failed+=("$suite")
    fi
    python3 - "$STAGE/eval-$suite.jsonl" <<'PY'
import json, sys
for line in open(sys.argv[1]):
    try:
        row = json.loads(line)
    except ValueError:
        print('  ', line.rstrip()[:300])
        continue
    print('  ', row.get('case'), row.get('status'), row.get('response_kind'), 'passed='+str(row.get('passed')),
          (row.get('error') or '')[:200], '|', (row.get('reply') or '')[:160].replace('\n', ' '))
PY
  done
  if [[ $W5_OWNED == 1 ]] && closed_during 'the evals (after the last suite)'; then w5_window_recover; fi
  log 'fri health: heartbeat stages and rejected usage receipts'
  python3 - "$FRI_HEALTH" <<'PY'
import json, sys
health = json.load(open(sys.argv[1]))
stages = (health.get('agent_heartbeat') or {}).get('stages') or {}
failing = {name: stage.get('error') for name, stage in stages.items() if stage.get('error')}  # exception class names
print('  stages:', sorted(stages), '| failing:', failing or 'none', '| rejected usage receipts:', health.get('rejected_usage'))
PY
  mark evals_ran
  # Every suite passed. With failures, keeping the release is the eval rule's call: accept-evals records it.
  if (( ${#failed[@]} == 0 )); then mark evaluated; fi
  (( ${#failed[@]} == 0 )) || die "eval suites failed: ${failed[*]}; decide with the owner whether to roll back ($(gene_changes && echo rollback-gene || echo rollback-fri))"
}

verify_off() {
  if [[ $W5_OWNED == 1 ]]; then latest evaluated || die 'the last eval decision is missing'; fi
  if [[ $W5_OWNED == 1 ]]; then W5_READ_ONLY=1 verify_off_check; else verify_off_check; fi
  if [[ -d $STAGE ]]; then
    if [[ $W5_OWNED == 1 ]]; then mark verified_off; else has verified_off || mark verified_off; fi
  fi
}

accept_evals() {  # The eval rule kept a release whose suites had failures (known misses, a passing rerun).
  latest evals_ran || die 'the last evals run has not finished; run evals'
  [[ -n ${EVALS_ACCEPTED:-} ]] || die 'set EVALS_ACCEPTED to why the eval rule keeps this release'
  latest evaluated || mark evaluated
  log "evals accepted: $EVALS_ACCEPTED"
}

verify_off_check() {
  db_py <<'PY'
import json, sqlite3
with sqlite3.connect('file:/data/gene.sqlite3?mode=ro', uri=True, timeout=30) as db:
    row = db.execute("SELECT json_extract(value,'$.reply_check_enabled') FROM agent_state WHERE key='config'").fetchone()
    runs = db.execute('SELECT count(*) FROM fri_reply_check_runs').fetchone()[0]
print(json.dumps({'reply_check_enabled': row[0] if row else None, 'reply_check_runs': runs}))
if (row and row[0]) or runs:
    raise SystemExit('reply checks are not off')
PY
}

development_masked() {
  [[ $(systemctl is-enabled gene-worker 2>/dev/null || true) == masked &&
     $(systemctl is-enabled gene-deployer 2>/dev/null || true) == masked ]]
}

development_ready() {
  if development_masked; then
    ! systemctl is-active -q gene-worker && ! systemctl is-active -q gene-deployer
  else
    systemctl is-active -q gene-worker && systemctl is-active -q gene-deployer
  fi
}

resume_services() {  # gene_sha
  if development_masked; then
    development_ready || die 'masked development units are still running'
    NOTE='maintainer releases only: worker and deployer remain masked and stopped'
    log "$NOTE"
    return
  fi
  systemctl start gene-worker gene-deployer || die 'the worker and deployer did not start'
  systemctl is-active -q gene-worker || die 'gene-worker did not start'
  systemctl is-active -q gene-deployer || die 'gene-deployer did not start'
  local said rc=0
  if owns_pause; then
    said=$(unpause_if_ours) || rc=$?
    case $rc in
      0) mark done:unpause; log "$said" ;;
      3) NOTE=$said; log "$said" ;;  # The log line and the exit message carry it too.
      *) die "could not resume development: ${said:-no answer from the controller DB}" ;;
    esac
  elif said=$(pause_kept); then  # Someone else's pause stays, and is said the same way.
    if [[ -n $said ]]; then NOTE=$said; log "$said"; fi
  else
    NOTE='development was left as it was, and whether it is still paused could not be read'
    log "WARN: $NOTE"
  fi
  audit maintainer_services_resumed "$1"
}
resume_as_is() {  # After a fence that Gene may have moved under (a deployment landing during its wait): this
  # batch changed nothing but the fence, so development goes back as it is, without the old-pair check. The
  # stop is journaled before anything is restored: if restoring stops, resume-old replays it, at any hour.
  local live
  aborting || mark intent:abort
  live=$(live_sha "$ROOT/release.env" GENE_RELEASE_SHA)
  log "resuming development as it is, at Gene ${live:0:7}"
  resume_services "$live"
  mark resumed_old
}
aborting() {  # A stop after a fence whose restore hasn't finished
  [[ -f $JOURNAL && $({ grep -x -e intent:abort -e resumed_old "$JOURNAL" || true; } | tail -n 1) == intent:abort ]]
}
as_is() {  # The batch's latest stop came after a fence, and no rollback has run since: it stays as it is. Every
  # rollback run journals intent:rollback, but the script before gene #121 did so once per batch, so a later run of
  # it shows only in its restore steps: any of them after the stop counts as a rollback too.
  [[ -f $JOURNAL && $({ grep -x -e intent:abort -e intent:rollback -e intent:restore -e intent:fri_restore -e fri_restored \
    -e done:downgrade -e gene_rolled_back -e fri_rolled_back "$JOURNAL" || true; } | tail -n 1) == intent:abort ]]
}
fenced_by_rollback() {  # Since development last resumed, rollback-gene has started (intent:rollback) and restored
  # nothing, by the same lines: at most it fenced. A batch that never resumed is mid-switch, and never counts.
  [[ -f $JOURNAL ]] && awk '
    $0 == "resumed" || $0 == "resumed_old" {resumed = 1; started = 0; restored = 0}
    $0 == "intent:rollback" {started = 1}
    $0 ~ /^(intent:restore|intent:fri_restore|fri_restored|done:downgrade|gene_rolled_back|fri_rolled_back)$/ {restored = 1}
    END {exit !(resumed && started && !restored)}' "$JOURNAL"
}
gene_moved() {  # The live Gene isn't the old release: before a batch drains, only a deployment moves it
  local live
  live=$(live_sha "$ROOT/release.env" GENE_RELEASE_SHA)
  [[ $live =~ ^[0-9a-f]{40}$ && $live != "$OLD_G" ]]
}
resumed_as() {  # How development came back, for an exit message
  if [[ -n $NOTE ]]; then echo "$NOTE"; else echo 'development resumed as it was'; fi
}

write_result() {  # The deployer's receipt for this release; a repeat accepts the same receipt.
  python3 - "$RESULT" "$G" "$OLD_G" "$F" "$OLD_F" "$(if [[ $W5_OWNED == 1 ]]; then printf '%s' "$STAGE"; else backup_dir; fi)" <<'PY'
import json, os, sys, tempfile, time
path, sha, previous, fri, fri_previous, backup = sys.argv[1:7]
result = {'sha': sha, 'previous': previous, 'success': True, 'recovered': False, 'backup': backup,
          'fri_sha': fri, 'fri_previous': fri_previous}
def matches():
    existing = json.load(open(path))
    if {k: existing.get(k) for k in result} != result:
        sys.exit(path+' already exists with a different result')
    print('result already written')
if os.path.exists(path):
    matches()
    sys.exit(0)
# Written in full to this writer's own temporary beside the final name, then linked into place:
# the final name never holds a partial file, and link() refuses to replace one that appeared meanwhile.
fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path)+'.')
try:
    with os.fdopen(fd, 'w') as out:
        json.dump(result | {'at': time.time()}, out)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.link(temporary, path)
    except FileExistsError:
        matches()
finally:
    os.unlink(temporary)
directory = os.open(os.path.dirname(path), os.O_RDONLY)
os.fsync(directory)
os.close(directory)
PY
}

no_rollback() {
  if has intent:rollback; then die "a rollback has started; repeat $(gene_changes && echo rollback-gene || echo rollback-fri) until it finishes, then resume-old"; fi
}

resume() {
  need gene_recorded fri_switched; check_manifest
  no_rollback
  if [[ $W5_OWNED == 1 ]]; then
    w5_verified_off || die 'verify-off must follow the latest eval decision'
    W5_READ_ONLY=1 verify_off_check
  fi
  if has resumed; then
    verify new any-work
    if [[ $W5_OWNED == 1 ]]; then w5_development_stopped || die 'development masks changed';
    else development_ready || die 'resumed earlier, but development units do not match their mask state'; fi
    log 'already resumed'
    return
  fi
  if ! has intent:services; then
    verify new
    mark intent:services
  else
    verify new any-work  # Resumed units may already be running jobs.
  fi
  if [[ $W5_OWNED == 1 ]]; then w5_development_stopped || die 'development masks changed';
  else resume_services "$G"; fi
  write_result
  if [[ $W5_OWNED == 1 ]]; then w5_development_stopped || die 'development masks changed'; fi
  mark resumed
  if [[ $W5_OWNED == 1 ]]; then
    W5_READ_ONLY=1 state
    w5_development_stopped || die 'development masks changed'
  else state; fi
}

resume_old() {
  if [[ ${1:-} == w5 ]]; then
    has done:w5_old_healthy && ! aborting && ! as_is || die 'W5 old recovery is not complete'
    w5_development_stopped || die 'development masks changed'
  fi
  check_manifest
  touched || die "phase needs 'drained' first"  # A drain that timed out after pausing still resumes here.
  # A stop after a fence whose restore didn't finish, or a batch that never drained and whose Gene a deployment
  # has moved since: the old pair is gone, and the batch changed nothing but its fence. That includes
  # rollback-gene's stop, so this comes before its own check.
  if aborting; then resume_as_is; return; fi
  if as_is; then  # A repeat once that stop is restored: still as it is, at the live Gene (gene #95).
    log 'this batch already resumed development as it is; starting it again at the live Gene'
    resume_services "$(live_sha "$ROOT/release.env" GENE_RELEASE_SHA)"
    return
  fi
  if ! has drained && gene_moved; then resume_as_is; return; fi
  if has gene_attempted && ! has gene_rolled_back; then die 'a Gene switch was attempted; run rollback-gene first'; fi
  if ! has intent:services_old; then
    verify old
    mark intent:services_old
  else
    verify old any-work
  fi
  if [[ ${1:-} == w5 ]]; then w5_development_stopped || die 'development masks changed';
  else resume_services "$OLD_G"; fi
  mark resumed_old  # Every time: a later rollback's fence reads the latest resume (see fenced_by_rollback).
  if [[ ${1:-} == w5 ]]; then w5_development_stopped || die 'development masks changed'; fi
}

fri_pair_check() {  # rollback-fri only reconciles a live Fri built from the recorded old and new releases.
  python3 - "$(state)" "$MANIFEST" "$(backup_dir)" "$FRI_ROOT" "$F" "$OLD_F" <<'PY'
import json, sys
s, manifest = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
B, fri_root, F, OLD_F = sys.argv[3:7]
def read(path):  # compared only, never printed
    try:
        with open(path, 'rb') as handle:
            return handle.read()
    except FileNotFoundError:
        return None
saved = {name: read(B+'/'+name) for name in ('fri-release.env', 'fri-release.json')}
if None in saved.values():
    sys.exit('the Fri backup in '+B+' is incomplete')
try:
    record = json.loads(read(fri_root+'/release.json') or b'null')
except ValueError:
    record = None
checks = {
    'fri release.env': read(fri_root+'/release.env') in (saved['fri-release.env'], saved['fri-release.env'].replace(OLD_F.encode(), F.encode())),
    'fri release.json': (read(fri_root+'/release.json') == saved['fri-release.json']
                         or (isinstance(record, dict) and record.get('sha') == F and record.get('previous') == OLD_F)),
    'fri_active_sha': s['settings'].get('fri_active_sha') in (None, OLD_F, F),
    'fri image': s['fri_container']['image'] in (manifest['old']['fri']['id'], manifest['new']['fri']['id'], 'none'),
}
bad = [k for k, v in checks.items() if not v]
if bad:
    sys.exit('live Fri is outside the recorded old/new pair ('+', '.join(bad)+'); reconcile by hand, nothing was changed')
print('live Fri is built from the recorded old and new releases')
PY
}

gene_unmoved() {  # A Fri-only rollback puts Fri back beside the Gene it left alone, so that Gene must still be live.
  python3 - "$(state)" "$MANIFEST" "$BASELINE" "$G" <<'PY'
import json, sys
s, manifest, baseline, G = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), json.load(open(sys.argv[3])), sys.argv[4]
runtime, worker = manifest['old']['runtime'], manifest['old']['worker']
checks = {
    'active_sha': s['settings'].get('active_sha') == G,
    'release.env': s['gene_env'] == {'GENE_RELEASE_SHA': G, 'GENE_RUNTIME_IMAGE': runtime['tag']},
    'worker_pin': s['worker_pin'] == worker['tag'],
    'source': s['source'] == baseline['source'],
    'controller_image': s['controller']['image'] == runtime['id'],
    'red_image': s['red']['image'] == runtime['id'],
}
bad = [k for k, v in checks.items() if not v]
if bad:  # A member request deployed since, say: the old pair this rollback restores no longer exists.
    sys.exit('Gene is no longer '+G[:7]+' ('+', '.join(bad)+'); rollback-fri only puts Fri back beside it. Reconcile by hand')
print('Gene is still '+G[:7])
PY
}

rollback_fri() {
  # A release that leaves Gene alone: putting the old Fri back is the whole rollback. It reconciles from
  # actual state through the backup the fri phase took, so it is safe to repeat.
  gene_changes && die 'this release changes Gene; rollback-gene puts the old Fri back first'
  need fri_backup; check_manifest
  aborting && die 'nothing was changed: an earlier rollback-fri stopped before it restored development, so run resume-old first'
  fri_pair_check
  gene_unmoved || die 'nothing was changed'
  fence
  lock_fri
  fri_pair_check  # The fence can wait for a deployment that lands a third Fri,
  if ! gene_unmoved; then  # or a Gene release: development goes back as it was, with Fri untouched.
    resume_as_is
    die "Gene moved during the fence; Fri was not changed and $(resumed_as)"
  fi
  mark intent:rollback  # From here on, only a repeat of rollback-fri finishes it. Every run journals it (as_is).
  restore_old_fri
  probe_fri "$OLD_F" "$(jget "$MANIFEST" old.fri.id)"
  verify old
  has fri_rolled_back || mark fri_rolled_back
  log 'Fri rolled back. Workers stay stopped and development stays paused; run resume-old when settled.'
}

prune_images() {  # Release images nothing recent needs. Docker also keeps any a container uses.
  local keep repo tag
  # Kept: this release's old and new images; the images the live pins name, whichever release set them,
  # since an idle worker has no container to protect its image; the old and new images of the
  # KEEP_RELEASES most recent Gene rollback levels, with Fri-only batches stacked above each;
  # and every image of a release that is not back in service yet.
  # Only the pin lines are read from the env files, and they are compared, never printed.
  keep=$(python3 - "$MANIFEST" "$ROOT/staging" "$KEEP_RELEASES" "$ROOT/release.env" GENE_RUNTIME_IMAGE \
    "$ROOT/secrets/worker.env" GENE_WORKER_IMAGE "$FRI_ROOT/release.env" FRI_RUNTIME_IMAGE <<'PY'
import glob, json, os, sys
manifest, staging, depth, *pins = sys.argv[1:]
def images(path):
    m = json.load(open(path))
    return {m[kind][name]['tag'] for kind in ('old', 'new') for name in ('runtime', 'worker', 'fri') if name in m.get(kind, {})}
keep = images(manifest)
for path, key in zip(pins[::2], pins[1::2]):
    with open(path) as handle:
        keep |= {line.split('=', 1)[1].strip() for line in handle if line.startswith(key+'=')}
resumed, unfinished = [], []
for journal in glob.glob(staging+'/batch-*/journal'):
    with open(journal) as handle:
        marks = set(handle.read().split())
    path = os.path.dirname(journal)+'/manifest.json'
    # Reverted attempts must not displace the live release's rollback images from the recent slots.
    if 'resumed' in marks and 'resumed_old' not in marks:
        resumed.append((os.stat(journal).st_mtime, path))
    # Not yet back in service: staged, drained or switching, or mid-rollback. Its next phase checks
    # every image its manifest names, so all of them stay, however old.
    if 'resumed_old' not in marks and ('resumed' not in marks or 'intent:rollback' in marks):
        unfinished.append(path)
# snapshot() counts the live Gene-changing batch as rollback level 1: KEEP_RELEASES must
# be >= ROLLBACK_DEPTH (2), not depth + 1. batch_step()/fri_step() need every old/new
# image; Fri-only batches above a kept Gene level do not consume a level.
levels = 0
for _, path in sorted(resumed, reverse=True):
    if levels >= int(depth):
        break
    m = json.load(open(path))
    keep |= images(path)
    gene = m.get('gene') or m['new']['worker']['tag'].removeprefix('gene-worker:')
    old_gene = m.get('old_gene') or m.get('old', {}).get('worker', {}).get('tag', '').removeprefix('gene-worker:')
    levels += gene != old_gene
for path in unfinished:
    keep |= images(path)
print('\n'.join(sorted(keep)))
PY
  ) || die 'could not work out which images the live and recent releases need; no images removed'
  for repo in gene-runtime gene-worker fri-runtime; do
    while read -r tag; do
      [[ $tag =~ ^$repo:[0-9a-f]{40}$ ]] || continue  # Only release tags; bootstrap and others stay.
      grep -Fxq -- "$tag" <<< "$keep" && continue
      if docker image rm "$tag" > /dev/null; then log "removed image $tag"; else log "kept image $tag: docker would not remove it"; fi
    done < <(docker image ls --format '{{.Repository}}:{{.Tag}}' "$repo")
  done
}

prune_host_venvs() {
  python3 - "$ROOT" "$KEEP_RELEASES" <<'PYVENVS'
import json, os, pathlib, shutil, sys
root = pathlib.Path(sys.argv[1])
envs = root / 'host-venvs'
if envs.is_symlink():
    sys.exit('refusing symlinked host-venvs')
# Backups are retained until the owner removes them, independently of KEEP_RELEASES.
keep = {os.path.realpath(root / 'venv')}
for saved in (root / 'backups').glob('*/installed-venv'):
    keep.add(os.path.realpath(saved))
resumed = []
for journal in (root / 'staging').glob('batch-*/journal'):
    marks = set(journal.read_text().split())
    if 'resumed' in marks and 'resumed_old' not in marks:
        resumed.append((journal.stat().st_mtime, journal.parent / 'manifest.json'))
for _, path in sorted(resumed, reverse=True)[:int(sys.argv[2])]:
    manifest = json.loads(path.read_text())
    for key in ('host_venv', 'old_host_venv'):
        if key in manifest:
            keep.add(os.path.realpath(manifest[key]))
# Decide everything before deleting; unreadable retained records refuse cleanup.
for target in envs.iterdir() if envs.exists() else []:
    if os.path.realpath(target) in keep:
        continue
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)
    else:
        continue
    print('removed host environment '+target.name)
PYVENVS
}

cleanup() {
  has resumed || has resumed_old || die 'resume first'
  rm -rf "$STAGE/fri-src" "$STAGE/gene-src" "$STAGE/cogs-ready" "$STAGE/dbtest" "$STAGE"/*.tar "$STAGE"/*.tar.sha256
  if [[ ${KEEP_IMAGES:-} == 1 ]]; then
    log 'KEEP_IMAGES=1: no images removed'
  else
    prune_images
    local pruned
    if pruned=$(docker image prune -f 2>&1); then
      log "dangling image prune: $pruned"
    else
      log "WARNING: dangling image prune failed: $pruned"
    fi
  fi
  log "kept: journal, manifest, baseline and evals in $STAGE; backup $(backup_dir 2>/dev/null || echo none); the live release's images and the old and new images of the last $KEEP_RELEASES Gene rollback levels and their stacked Fri-only batches"
  prune_host_venvs
  # Backups hold copies of member data, so removing them is the owner's call.
  local dir
  for dir in "$ROOT/backups" "$FRI_ROOT/backups"; do
    log "$dir: $(find "$dir" -mindepth 1 -maxdepth 1 | wc -l) backups, $(du -sh "$dir" | cut -f1); none removed"
  done
}

# Production maintenance window (owner policy, 2026-10-27; widened 2026-10-28). Forward phases start
# only in WINDOW, following daylight saving, and one production batch runs per local day across
# both routes: a batch that drains here, or an automatic feature or repair deployment. A wait that
# crosses the close takes the batch's safe path instead of switching. Recovery runs at any hour, and
# an unknown clock or zone counts as closed. MAINTENANCE_EXCEPTION carries the owner's explicit
# exception; CRITICAL_FIX, a P0 fix's reason, lifts only the daily cap. The log records both.
# src/gene/maintenance.py holds the same window and cap for the deployer; tests/test_maintenance.py
# keeps WINDOW_OPENS and WINDOW_CLOSES equal to its OPENS and CLOSES.
WINDOW_OPENS=03:30
WINDOW_CLOSES=07:30
WINDOW="[$WINDOW_OPENS, $WINDOW_CLOSES) America/Los_Angeles"
ACTIONS=$ROOT/production-actions.jsonl
EXCEPTION=${MAINTENANCE_EXCEPTION:-}
CRITICAL=${CRITICAL_FIX:-}
[[ $CRITICAL =~ [^[:space:]] ]] || CRITICAL=''  # A blank reason is no reason.
DRAINED=batch_drained  # The controller's audit action for a drained batch: maintenance.DRAINED holds claims for the day.
STARTED_AT=$(date +%s 2>/dev/null || true)  # Instrumentation only: an unreadable clock never blocks recovery.
RESTART_S='' REFUSED='' NOTE=''  # NOTE: why resume_services left development as it was
now_epoch() { TZ=UTC date +%s; }  # The window's clock; the offline tests shift only this call.
window() {  # epoch: "open|closed <local date> <local time>"; fails on an unknown zone or clock
  python3 - "$1" "$WINDOW_OPENS" "$WINDOW_CLOSES" <<'PY'
import datetime as dt, sys
from zoneinfo import ZoneInfo
stamp, opens, closes = int(sys.argv[1]), dt.time.fromisoformat(sys.argv[2]), dt.time.fromisoformat(sys.argv[3])
if stamp < 1793059200:  # 2026-10-27T00:00Z: a clock that reads earlier than the policy is wrong
    sys.exit('the clock reads before 2026-10-27')
local = dt.datetime.fromtimestamp(stamp, ZoneInfo('America/Los_Angeles'))
print('open' if opens <= local.time() < closes else 'closed', local.date().isoformat(), local.isoformat())
PY
}
window_open() {
  local now state
  now=$(now_epoch) && [[ $now =~ ^[0-9]+$ ]] || return 1
  state=$(window "$now") || return 1
  [[ $state == open\ * ]]
}
forward_docker() {  # docker for stage and rehearse: each container starts inside the window or not at all
  open_for "the next $PHASE container"
  docker "$@"
}
clear_interrupted() {  # path: a tree stage generates, left by a stage the close cut off; nothing live uses it yet
  [[ -e $1 ]] || return 0
  has staged && die "$1 exists after staging; inspect it"
  log "removing ${1##*/}, left by an interrupted stage"
  rm -rf -- "$1"
}
open_for() {  # what: before a step that changes nothing live (a build), stop once the window has closed
  [[ -n $EXCEPTION ]] || window_open || die "the window closed before $1; production is untouched, so repeat this phase in the next window"
}
closed_during() {  # what: true, with a note, when the window closed during this phase's wait
  [[ -z $EXCEPTION ]] && ! window_open || return 1
  log "the maintenance window closed during $1: no switch starts now; taking this batch's safe path"
}
drained_today() {  # True, naming why, when today's batch is used: another batch drained, or an automatic
  # feature or repair deployment ran, on today's local date. Anything unknown counts as used. The
  # controller's own deployment record decides for automatic deployments, as /deploy/claim's cap does
  # (maintenance.batch_used); the action log only adds the lines a deployer wrote.
  local now rc=0
  now=$(now_epoch) && [[ $now =~ ^[0-9]+$ ]] || { echo 'the clock is unknown'; return 0; }
  python3 - "$now" "$ROOT/staging" "$STAGE" "$ACTIONS" "$DB" <<'PY' || rc=$?
import datetime as dt, glob, json, os, re, sqlite3, sys
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo
zone = ZoneInfo('America/Los_Angeles')
now, staging, stage, actions, database = int(sys.argv[1]), *sys.argv[2:6]
today = dt.datetime.fromtimestamp(now, zone).date()
deployment = re.compile(r'deploy (\S+) job \S+$')  # gene.deploy's line, whatever its outcome
def day(stamp):  # A deployment's local date from its time with offset; an undated one counts as today.
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return today
    return moment.astimezone(zone).date() if moment.tzinfo else today
logged = {}  # batch dir name -> local dates its drain completed, from the action log
if os.path.exists(actions):
    for line in open(actions, errors='replace'):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get('action') == 'batch-release drain' and row.get('outcome') == 'ok':
            logged.setdefault(row.get('stage'), set()).add(row.get('local_date'))
        found = deployment.match(row['action']) if isinstance(row.get('action'), str) else None
        # A rollback never counts. One dated after today counts: the clock went back.
        if found and found[1] != 'rollback' and day(row.get('at')) >= today:
            print('an automatic deployment ran today:', row['action'])
            sys.exit(0)
for journal in glob.glob(staging+'/batch-*/journal'):
    path = os.path.dirname(journal)
    if path == stage or 'drained' not in open(journal).read().split():
        continue
    # A batch drained before the log existed is dated by its journal's last change.
    dates = logged.get(os.path.basename(path)) or {
        dt.datetime.fromtimestamp(os.stat(journal).st_mtime, zone).date().isoformat()}
    if today.isoformat() in dates:
        print('a batch already drained today:', os.path.basename(path))
        sys.exit(0)
# Every deployment claimed since local midnight but a rollback, whatever its outcome, also one whose job is
# gone or one dated later (the clock went back). Read-only (mode=ro): a missing DB is an error, never created.
since = dt.datetime.combine(today, dt.time(0), tzinfo=zone).timestamp()
try:
    with closing(sqlite3.connect(Path(database).absolute().as_uri()+'?mode=ro', uri=True, timeout=30)) as db:
        claimed = db.execute("SELECT d.job_id, j.kind FROM deployments d LEFT JOIN jobs j ON j.id=d.job_id "
                             "WHERE d.at>=? AND j.kind IS NOT 'rollback' ORDER BY d.at LIMIT 1", (since,)).fetchone()
except sqlite3.Error as exc:
    print(f"the controller's deployment history could not be read ({exc}), so today's batch counts as used")
    sys.exit(0)
if claimed:
    print('the controller claimed an automatic deployment today:', claimed[1] or 'unrecorded', 'job', claimed[0])
    sys.exit(0)
sys.exit(3)
PY
  case $rc in
    0) return 0 ;;
    3) return 1 ;;
    *) echo "today's batches could not be read"; return 0 ;;
  esac
}
touched() { has drained || has intent:pause || has intent:abort; }  # This batch has fenced development, or begun to.
safe_path() {  # What this batch may do outside the window, from its journal.
  if [[ -e $FRI_ROOT/w5-owner.json || -L $FRI_ROOT/w5-owner.json ]] && ! latest evaluated; then echo 'Run rollback-fri for this exact owned batch, then resume-old.'
  elif ! touched; then echo 'Production is untouched; start again in the next window.'
  elif aborting; then echo 'Run resume-old: it resumes development as it is, without the old-pair check.'
  elif has resumed || has resumed_old; then echo 'This batch has resumed; cleanup waits for the next window.'
  elif latest evaluated; then echo 'Its evals passed: verify-off, then resume, run at any hour (or roll back).'
  elif latest evals_ran; then echo 'Its evals ran with failures: under the eval rule, accept-evals (EVALS_ACCEPTED=<why>), verify-off and resume, or roll back.'
  elif gene_changes_now && has gene_attempted && ! has gene_rolled_back; then echo 'Run rollback-gene, then resume-old.'
  elif has intent:fri && ! has fri_rolled_back; then echo 'Run rollback-fri, then resume-old.'
  else echo 'Run resume-old.'; fi
}
gene_changes_now() {  # gene_changes before OLD_G is known: from the manifest, if there is one
  [[ -f $MANIFEST ]] && [[ $G != "$(jget "$MANIFEST" old_gene)" ]]
}
refuse() { REFUSED=$1; echo "REFUSED: $1. $(safe_path)" >&2; exit 4; }
gate() {
  case $PHASE in
    rollback-gene|rollback-fri|resume-old) return 0 ;;  # Recovery runs at any hour.
    status) touched && return 0 ;;
    verify-off) if [[ -e $FRI_ROOT/w5-owner.json || -L $FRI_ROOT/w5-owner.json ]]; then latest evaluated && return 0; else touched && return 0; fi ;;  # Read checks within a batch that paused development.
    accept-evals) latest evals_ran && return 0 ;;  # The eval rule's decision on the last run; it changes no service.
    resume) if [[ -e $FRI_ROOT/w5-owner.json || -L $FRI_ROOT/w5-owner.json ]]; then w5_verified_off && return 0; else latest evaluated && has verified_off && return 0; fi ;;  # Service resumes on a release that passed its gates.
  esac
  if has resumed_old && [[ $PHASE =~ ^(drain|gene|fri|evals|resume)$ ]]; then
    refuse 'this batch already resumed the old release; a retry is a new batch (BATCH_ATTEMPT) in a later window'
  fi
  if aborting && [[ $PHASE =~ ^(drain|gene|fri|evals|resume)$ ]]; then
    refuse 'this batch stopped after its fence and has not restored development yet; a retry is a new batch (BATCH_ATTEMPT) in a later window'
  fi
  if [[ -n $EXCEPTION ]]; then log "maintenance exception: $EXCEPTION"; return 0; fi
  window_open || refuse "outside the maintenance window $WINDOW, or the clock or zone is unknown"
  local used
  if [[ $PHASE =~ ^(baseline|stage|rehearse|drain)$ ]] && ! has drained && used=$(drained_today); then
    [[ -n $CRITICAL ]] || refuse "$used; one production batch per local day. Only a P0 fix goes ahead, with CRITICAL_FIX='<reason>'"
    log "critical fix: $CRITICAL ($used)"
  fi
}
live_sha() { sed -n "s/^$2=//p" "$1" 2>/dev/null | head -n 1 || true; }
since() {  # epoch: seconds from then to now, or nothing when either clock read failed
  local now
  now=$(date +%s 2>/dev/null) || return 0
  if [[ $1 =~ ^[0-9]+$ && $now =~ ^[0-9]+$ ]]; then echo $(( now - $1 )); fi
}
elapsed() { since "$STARTED_AT"; }
log_action() {  # rc: this command's line in the production-action log; it never changes the outcome
  trap - ERR; set +e
  local rc=$1 outcome=ok
  [[ $PHASE == status ]] && return 0
  if [[ -n $REFUSED ]]; then outcome="refused: $REFUSED"; elif (( rc )); then outcome="failed: exit $rc"; fi
  python3 - "$ACTIONS" "$(now_epoch)" "$PHASE" "$(basename "$STAGE")" "$BEFORE_G" "$BEFORE_F" \
    "$(live_sha "$ROOT/release.env" GENE_RELEASE_SHA)" "$(live_sha "$FRI_ROOT/release.env" FRI_RELEASE_SHA)" \
    "$(elapsed)" "$RESTART_S" "$outcome" "$EXCEPTION${CRITICAL:+${EXCEPTION:+; }critical fix: $CRITICAL}" "${SUDO_USER:-$(id -un)}" \
    "${BATCH_TRIGGER:-maintainer}" "$G" "$F" "$NOTE" <<'PY' || echo 'WARN: the production-action log was not written' >&2
import datetime as dt, fcntl, json, os, sys
(path, now, phase, stage, before_g, before_f, after_g, after_f, duration, restart, outcome, exception, actor,
 trigger, g, f, note) = sys.argv[1:18]
try:
    from zoneinfo import ZoneInfo
    local, tz = dt.datetime.fromtimestamp(int(now), ZoneInfo('America/Los_Angeles')), 'America/Los_Angeles'
except Exception:
    local, tz = dt.datetime.now(dt.timezone.utc), 'UTC (zone unavailable)'
row = {'at': local.isoformat(), 'local_date': local.date().isoformat(), 'tz': tz, 'actor': actor, 'trigger': trigger,
       'action': 'batch-release '+phase, 'reason': 'maintainer batch release Gene '+g+' Fri '+f, 'stage': stage,
       'before': {'gene': before_g or None, 'fri': before_f or None}, 'after': {'gene': after_g or None, 'fri': after_f or None},
       'duration_s': int(duration) if duration else None, 'restart_s': int(restart) if restart else None, 'outcome': outcome,
       'exception': exception or None, 'note': note or None}
line, limit = json.dumps(row, sort_keys=True)+'\n', 1 << 20  # Past 1 MiB the log keeps its newest half.
while True:
    with open(path, 'a') as log:
        os.fchmod(log.fileno(), 0o600)
        fcntl.flock(log, fcntl.LOCK_EX)
        if os.fstat(log.fileno()).st_ino != os.stat(path).st_ino:
            continue  # Trimmed meanwhile: write to the file that is there now.
        log.write(line)
        log.flush()
        if log.tell() > limit:
            kept, size = [], 0
            for old in reversed(open(path, 'rb').read().splitlines(keepends=True)):
                if size+len(old) > limit//2:
                    break
                kept.append(old)
                size += len(old)
            with open(path+'.tmp', 'wb') as out:
                os.fchmod(out.fileno(), 0o600)
                out.writelines(reversed(kept))
                out.flush()
                os.fsync(out.fileno())
            os.replace(path+'.tmp', path)
        break
PY
}

batch_lock() {
  # Host-wide. Children inherit the descriptor, so a command a killed batch shell left running (a
  # compose up, a coordinator, a DB helper) keeps the lock until it ends, and nothing races it.
  exec 8>> "$ROOT/batch-release.lock"
  flock -n 8 || die "another batch-release command, or one a killed run left behind, still is running; find it with: fuser -v $ROOT/batch-release.lock"
}

if [[ ! $PHASE =~ ^(rollback-fri|status|evals|accept-evals|verify-off|resume)$ &&
      ( -e $FRI_ROOT/w5-owner.json || -L $FRI_ROOT/w5-owner.json ) ]]; then
  die 'Fri topology requires journal-owned recovery'
fi
BEFORE_G=$(live_sha "$ROOT/release.env" GENE_RELEASE_SHA) BEFORE_F=$(live_sha "$FRI_ROOT/release.env" FRI_RELEASE_SHA)
trap 'log_action $?' EXIT
gate
W5_OWNED=0
if [[ $PHASE != status || -e $FRI_ROOT/w5-owner.json || -L $FRI_ROOT/w5-owner.json ]]; then
  batch_lock
  if [[ -e $FRI_ROOT/w5-owner.json || -L $FRI_ROOT/w5-owner.json ]]; then
    lock_fri
    w5_authority || die 'invalid topology ownership'
    [[ $PHASE =~ ^(rollback-fri|status|evals|accept-evals|verify-off|resume)$ ]] || die 'Fri topology requires journal-owned recovery'
    W5_OWNED=1
  fi
fi
if [[ $PHASE == status ]]; then
  [[ $W5_OWNED == 1 || ( ! -e $FRI_ROOT/w5-owner.json && ! -L $FRI_ROOT/w5-owner.json ) ]] || die 'Fri topology changed'
  W5_READ_ONLY=1
fi
if [[ -f $MANIFEST ]]; then
  OLD_G=$(jget "$MANIFEST" old_gene) && OLD_F=$(jget "$MANIFEST" old_fri) || die "$MANIFEST names no old release"
else  # Before baseline the old release is the live one; baseline checks that it is healthy and consistent.
  OLD_G=$(sed -n 's/^GENE_RELEASE_SHA=//p' "$ROOT/release.env" 2>/dev/null || true)
  OLD_F=$(sed -n 's/^FRI_RELEASE_SHA=//p' "$FRI_ROOT/release.env" 2>/dev/null || true)
fi
if [[ $PHASE =~ ^(evals|accept-evals|verify-off|resume)$ ]]; then
  if [[ $W5_OWNED == 1 ]]; then
    w5_ready
  elif has intent:w5_prepare; then
    die 'this W5 batch no longer owns the topology; start a new batch after recovery'
  fi
fi
case $PHASE in
  baseline) baseline ;;
  stage) stage ;;
  rehearse) rehearse ;;
  drain) drain ;;
  gene) gene ;;
  fri) fri ;;
  evals) evals ;;
  verify-off) verify_off ;;
  accept-evals) accept_evals ;;
  resume) if [[ $W5_OWNED == 1 ]]; then W5_READ_ONLY=1 resume; else resume; fi ;;
  cleanup) cleanup ;;
  status) state; if [[ -f $JOURNAL ]]; then cat "$JOURNAL"; fi ;;
  rollback-gene) need gene_attempted; check_manifest; rollback_gene ;;
  rollback-fri)
    if [[ $W5_OWNED == 1 ]]; then w5_rollback
    elif has done:w5_old_healthy; then w5_repeat_restored
    elif has done:w5_no_effects; then w5_repeat_no_effects
    elif has intent:w5_prepare; then die 'W5 journal needs reconciliation'
    else rollback_fri; fi ;;
  resume-old) if has done:w5_old_healthy; then W5_READ_ONLY=1 resume_old w5; else resume_old; fi ;;
  *) die "unknown phase $PHASE" ;;
esac
if [[ -n $NOTE ]]; then log "$NOTE"; fi  # Development left as the owner set it: the last thing said.
