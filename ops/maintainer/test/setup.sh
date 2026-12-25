#!/usr/bin/env bash
# Fresh mock host: Gene OLD_G and Fri OLD_F running and healthy, the controller inside Fri, and its DB created
# by Fri's code as its own user (10001), as on the real host. With MOCK_SEPARATE=1 the controller is the old
# Gene's. MOCK_W5=1, always set on the first kind, adds what Fri needs to run it. Needs env.sh's variables.
set -euo pipefail
H=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$H/../../.." && pwd)
R=$BATCH_ROOT FR=$BATCH_FRI_ROOT
rm -rf "$MOCK"; mkdir -p "$MOCK"; chmod 755 "$MOCK"
mkdir -p "$R"/{secrets,data/controller,data/red,data/fri,source/ops,source/src,releases/"$OLD_G"/cogs,backups,venv/bin} "$FR/backups" "$MOCK/docker"
# The live release's own code and manifests, so the script's embedded steps run what is installed until gene switches
# the source, and stage compares the candidate's with what is really there (gene #116).
git -C "$REPO" archive "$OLD_G" src pyproject.toml uv.lock | tar -x -C "$R/source"
git -C "$REPO" archive "$OLD_G" ops/compose.yml ops/fri-compose.yml ops/gene-worker.service ops/gene-deployer.service | tar -x -C "$R/source"
echo old > "$R/source/src/marker"
[[ $OLD_SOURCE == unmarked ]] || echo "$OLD_SOURCE" > "$R/source/.release-sha"
printf 'GENE_RELEASE_SHA=%s\nGENE_ROOT=/srv/gene\nGENE_RUNTIME_IMAGE=gene-runtime:%s\n' "$OLD_G" "$OLD_G" > "$R/release.env"
chmod 644 "$R/release.env"
printf 'SECRET_TOKEN=do-not-print\nGENE_WORKER_IMAGE=gene-worker:%s\n' "$OLD_G" > "$R/secrets/worker.env"; chmod 600 "$R/secrets/worker.env"
cat > "$R/secrets/controller.env" <<'X'
GENE_GUILD_ID=444
GENE_OWNER_ID=555
GENE_RUNTIME_TOKEN=runtime-do-not-print-000000000000000
GENE_WORKER_TOKEN=worker-do-not-print-0000000000000000
GENE_DEPLOY_TOKEN=deploy-do-not-print-0000000000000000
GENE_FRI_TOKEN=fri-do-not-print-00000000000000000000
FRI_CHANNEL_IDS=777
X
printf 'server:\n  port: 2333\nlavalink:\n  server:\n    password: do-not-print\n' > "$R/secrets/audio.yml"
echo '{"FRI_ENV_FILE": "/srv/gene/secrets/fri.env", "FRI_DATA_DIR": "/srv/gene/data/fri"}' > "$MOCK/fri-env-template.json"
printf 'FRI_RELEASE_SHA=%s\nFRI_RUNTIME_IMAGE=fri-runtime:%s\nFRI_ENV_FILE=/srv/gene/secrets/fri.env\nFRI_DATA_DIR=/srv/gene/data/fri\n' \
  "$OLD_F" "$OLD_F" > "$FR/release.env"
echo "{\"sha\": \"$OLD_F\", \"previous\": null}" > "$FR/release.json"
echo red-state > "$R/data/red/settings.json"
now=$(date +%s)
echo "{\"at\": $now, \"guild_connected\": true, \"guild_id\": 444, \"presence\": \"online\", \"sha\": \"$OLD_G\", \"controls_running\": true}" > "$R/data/red/gene-health.json"
echo "{\"at\": $now, \"sha\": \"$OLD_F\", \"guild_id\": \"444\", \"guild_connected\": true, \"presence\": \"online\", \"agent_heartbeat\": {\"running\": true, \"failed\": false}}" > "$R/data/fri/fri-health.json"
cp "$H/fri_release_stub.py" "$R/venv/bin/python"; chmod +x "$R/venv/bin/python"
python3 - "$MOCK" "$OLD_G" "$OLD_F" "${MOCK_SEPARATE:-0}" <<'PY'
import hashlib, json, sys
M, old_g, old_f, separate = *sys.argv[1:4], sys.argv[4] == '1'
ids = {'gene-runtime:'+old_g: 'sha256:oldruntime', 'gene-worker:'+old_g: 'sha256:oldworker', 'fri-runtime:'+old_f: 'sha256:oldfri',
       # Older releases' images, which cleanup prunes, and ones it keeps: not a release tag, or still in use.
       'gene-runtime:'+'1'*40: 'sha256:staleruntime', 'gene-worker:'+'1'*40: 'sha256:staleworker',
       'fri-runtime:'+'2'*40: 'sha256:stalefri', 'fri-runtime:'+'3'*40: 'sha256:usedfri', 'gene-runtime:bootstrap': 'sha256:bootstrap'}
images = {tag: {'id': i, 'label': tag.split(':')[1], 'size': 1000} for tag, i in ids.items()}
# On an embedded host the old controller's stopped container is from the release that moved it.
containers = {'gene-controller-1': {'image': 'sha256:oldruntime' if separate else 'sha256:cutover', 'running': separate, 'health': 'healthy'},
              'gene-red-1': {'image': 'sha256:oldruntime', 'running': True, 'health': 'healthy', 'red_embedded': not separate},
              'fri-runtime-1': {'image': 'sha256:oldfri', 'running': True, 'health': 'healthy', 'embedded': not separate},
              'fri-legacy-1': {'image': 'sha256:usedfri', 'running': False, 'health': 'unhealthy'}}
for name, container in containers.items():
    container['id'] = hashlib.sha256(name.encode()).hexdigest()
json.dump({'images': images, 'containers': containers}, open(M+'/docker.json', 'w'))
PY
printf 'gene-worker\ngene-deployer\n' > "$MOCK/units"
if [[ ${MOCK_W5:-} == 1 ]]; then  # A Fri install the real FriRelease accepts, masked units, the overlays and the private input
  mkdir -p "$R/data/fri-auth"; git -C "$REPO" archive "$OLD_G" ops/fri-embedded.yml ops/red-embedded.yml | tar -x -C "$R/source"
  touch "$MOCK/masked"; : > "$MOCK/units"
  echo FRI_WEB_SEARCH_ENABLED=true >> "$R/secrets/controller.env"
  grep '^GENE_RUNTIME_TOKEN=' "$R/secrets/controller.env" > "$R/secrets/runtime.env"
  printf 'GENE_GUILD_ID=444\nGENE_FRI_TOKEN=%s\n' "$(sed -n 's/^GENE_FRI_TOKEN=//p' "$R/secrets/controller.env")" > "$R/secrets/fri.env"
  PYTHONPATH="$REPO/src" "$GENE_PY" - "$R" "$FR" "$OLD_F" <<'PYSETUP'
import json, sys
from pathlib import Path
from gene.fri_release import FriRelease
root, fri = Path(sys.argv[1]), Path(sys.argv[2])
(fri/'install.json').write_text(json.dumps({'env_file': str(root/'secrets/fri.env'), 'data_dir': str(root/'data/fri'),
    'auth_dir': str(root/'data/fri-auth'), 'network': 'gene', 'controller_url': 'http://controller:8000', 'legacy_container': ''}))
(fri/'release.env').write_bytes(FriRelease(fri, root).environment(sys.argv[3]))
PYSETUP
  for key in GENE_RUNTIME_TOKEN GENE_GUILD_ID GENE_OWNER_ID GENE_WORKSHOP_CHANNEL_ID GENE_HISTORY_CHANNEL_ID GENE_RUNTIME_GUILD_ID \
      FRI_CHANNEL_IDS FRI_HISTORY_CHANNEL_IDS FRI_LEARNING_ROLE_ID FRI_TEST_GUILD_ID FRI_TEST_CHANNEL_ID GENE_COMMAND_CHANNEL_ID \
      FRI_MEME_CHANNEL_IDS FRI_STATUS_CONTEXT_CHANNEL_IDS FRI_WEB_SEARCH_ENABLED; do
    echo "$key=$(sed -n "s/^$key=//p" "$R/secrets/controller.env")"
  done > "$FR/embedded.env"
  chmod 600 "$FR/embedded.env"
fi
if [[ ${MOCK_SEPARATE:-} != 1 ]]; then  # The release before this one has resumed, and its stage is the topology's settled owner.
  live=$R/staging/batch-$OLD_G-$OLD_F-live; mkdir -p "$live"; chmod 700 "$R/staging" "$live"
  printf '%s\n' baseline staged rehearsed drained intent:embedded_claim gene_recorded fri_switched evaluated verified_off resumed > "$live/journal"
  python3 - "$live" "$FR/w5-owner.json" "$OLD_G" "$OLD_F" <<'PY'
import json, os, sys
stage, owner, gene, fri = sys.argv[1:5]
def images(gene, fri):
    return {kind: {'tag': tag, 'id': 'sha256:old'+kind} for kind, tag in (
        ('runtime', 'gene-runtime:'+gene), ('worker', 'gene-worker:'+gene), ('fri', 'fri-runtime:'+fri))}
before = '1520659'+'0'*33
json.dump({'gene': gene, 'fri': fri, 'old_gene': before, 'old_fri': before, 'source_topology': 'embedded',
           'target_topology': 'embedded', 'old': images(before, before), 'new': images(gene, fri)}, open(stage+'/manifest.json', 'w'))
json.dump({'topology': 'embedded', 'stage': stage}, open(owner, 'w'))
os.chmod(owner, 0o600)
PY
  touch -d 2026-10-20 "$live/journal"
fi
chown 10001:10001 "$R/data/controller"
if [[ ${MOCK_SEPARATE:-} == 1 ]]; then
  mapfile -t controller < <(grep -v '^#' "$R/secrets/controller.env")
  controller+=(PYTHONPATH="$OLD_SRC/src" "$GENE_PY" -c 'from gene.api import create_app; create_app()')
else
  mapfile -t controller < "$FR/embedded.env"
  controller+=("$(grep '^GENE_FRI_TOKEN=' "$R/secrets/fri.env")" FRI_DATA="$R/data/fri" "$FRI_PY" -c
    'from fri.state.api import create_app; from fri.state.embed import settings_from_env; create_app(settings_from_env())')
fi
as_owner=(setpriv --reuid=10001 --regid=10001 --clear-groups env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1
  GENE_DB="$R/data/controller/gene.sqlite3" OLD_G="$OLD_G" OLD_F="$OLD_F" MOCK_SEPARATE="${MOCK_SEPARATE:-}")
"${as_owner[@]}" "${controller[@]}"
"${as_owner[@]}" "$GENE_PY" -c '
import os, sqlite3
with sqlite3.connect(os.environ["GENE_DB"]) as db:
    db.execute("UPDATE settings SET value=? WHERE key=\"active_sha\"", (os.environ["OLD_G"],))
    db.execute("UPDATE settings SET value=? WHERE key=\"previous_sha\"", ("1520659"+"0"*33,))
    # A release never lifts the pause once the controller is inside Fri.
    db.execute("UPDATE settings SET value=? WHERE key=\"paused\"", ("false" if os.environ["MOCK_SEPARATE"] == "1" else "true",))
    db.execute("INSERT INTO settings VALUES (\"fri_active_sha\", ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (os.environ["OLD_F"],))
'
