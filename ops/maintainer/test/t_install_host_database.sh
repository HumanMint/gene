# shellcheck shell=bash
# scripts/install_host.py's database step, run with Fri's own code: a new database names the first release.
set -uo pipefail
export MOCK=$1
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
mkdir -p "$MOCK/controller"; cd "$REPO" || exit 1
code=$("$GENE_PY" -c 'from scripts.install_host import CREATE_DB; print(CREATE_DB)')
create() {
  env GENE_DB="$MOCK/controller/gene.sqlite3" FRI_DATA="$MOCK/fri" GENE_RUNTIME_TOKEN="$(printf 'r%.0s' {1..48})" \
    GENE_FRI_TOKEN="$(printf 'f%.0s' {1..48})" GENE_GUILD_ID=444 GENE_OWNER_ID=555 GENE_WORKSHOP_CHANNEL_ID=777 \
    "$FRI_PY" -c "$code" "$G" "$F"
}
create || { echo 'RESULT: FAIL'; exit 1; }
names=$("$GENE_PY" - "$MOCK/controller/gene.sqlite3" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    print(*(db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()[0]
            for key in ('active_sha', 'previous_sha', 'fri_active_sha')))
PY
)
[[ $names == "$G $G $F" ]] || { echo "ASSERT FAILED: the database names '$names'"; echo 'RESULT: FAIL'; exit 1; }
if create; then echo 'ASSERT FAILED: a database that names a release was accepted'; echo 'RESULT: FAIL'; exit 1; fi
echo 'RESULT: PASS'
