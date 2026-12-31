# shellcheck shell=bash
# A steady embedded Gene + Fri release over a release.env with a trailing blank line: the switch keeps it and is audited, and
# rollback-gene still recognises the pins and puts them back byte for byte.
export MOCK_OLD_F=F MOCK_OLD_G=$(git -C "$(dirname "$0")/../../.." rev-parse HEAD~1)
. "$(dirname "$0")/common.sh"
F=2222222222222222222222222222222222222222 ST=$BATCH_ROOT/staging/batch-$G-2222222222222222222222222222222222222222; JOURNAL=$ST/journal
printf '\n' >> "$BATCH_FRI_ROOT/release.env"
cp -p "$BATCH_FRI_ROOT/release.env" "$MOCK/old-fri-release.env"
prep; run 0 gene 0; run 0 fri 0; journal_has fri_switched; journal_has intent:fri
python3 - "$BATCH_FRI_ROOT/release.env" "$F" "$BATCH_ROOT/data/controller/gene.sqlite3" <<'PY' || fail 'the repin lost the saved bytes, or the switch is not audited'
import sqlite3, sys
raw = open(sys.argv[1], 'rb').read()
rows = sqlite3.connect(sys.argv[3]).execute("SELECT detail FROM audit WHERE action='fri_release' AND target=?", (sys.argv[2],)).fetchall()
sys.exit(0 if raw.endswith(b'\n\n') and f'FRI_RELEASE_SHA={sys.argv[2]}\n'.encode() in raw and rows == [('switched by the batched maintainer release',)] else 1)
PY
host_is "$G" "$F"
run 0 rollback-gene 0; run 0 resume-old 0
cmp -s "$MOCK/old-fri-release.env" "$BATCH_FRI_ROOT/release.env" || fail 'the old Fri pins are not back byte for byte'
host_is "$OLD_G" "$OLD_F"; units down
finish
