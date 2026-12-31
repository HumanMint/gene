# shellcheck shell=bash
# A player appears between the cog move and the Red stop: rollback before any restart. The batch then closes, and its cogs
# stay in releases/, where the next attempt's stage refuses until they are moved aside.
. "$(dirname "$0")/common.sh"
prep
red_id() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["containers"]["gene-red-1"]["id"])' "$MOCK/docker.json"; }
red=$(red_id)
rm -f "$MOCK/player-calls"
MOCK_PLAYERS_SEQ=0,1 MOCK_PLAYING=1 run 1 gene 3
journal_has gene_attempted; journal_has gene_rolled_back; journal_lacks intent:red_stop
expect old
run 0 rollback-gene 1; run 0 resume-old 1
expect old
[[ $(red_id) == "$red" ]] || fail 'Gene was restarted'
[[ -d $BATCH_ROOT/releases/$G/cogs ]] || fail 'the moved cogs are gone'
export BATCH_ATTEMPT=2
ST=$ST-2
run 0 baseline 0; upload
run 1 stage 1; output_has "releases/$G already exists"
mv "$BATCH_ROOT/releases/$G" "$BATCH_ROOT/releases/$G.attempt-1"
run 0 stage 1
finish
