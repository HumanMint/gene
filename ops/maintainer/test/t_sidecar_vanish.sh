# shellcheck shell=bash
# The controller's SQLite removes a DB journal file between the script's look and its use, as it did on
# 2026-10-28: baseline's owner check sees the WAL vanish at its stat, and nothing fails.
. "$(dirname "$0")/common.sh"
DB=$BATCH_ROOT/data/controller/gene.sqlite3
RACE=$MOCK/race-bin
mkdir -p "$RACE"
cat > "$RACE/stat" <<X
#!/usr/bin/env bash
# One call on the armed file finds it already gone, then the real stat runs.
for file; do :; done
if [[ -f \$MOCK/vanish-at-stat && \$file == "\$(cat "\$MOCK/vanish-at-stat")" ]]; then rm -f "\$file" "\$MOCK/vanish-at-stat"; fi
exec $(command -v stat) "\$@"
X
chmod 755 "$RACE/stat"
export PATH=$RACE:$PATH

as_owner touch "$DB-wal"; echo "$DB-wal" > "$MOCK/vanish-at-stat"
prep
[[ ! -e $MOCK/vanish-at-stat ]] || fail 'baseline never met the vanishing WAL'
finish
