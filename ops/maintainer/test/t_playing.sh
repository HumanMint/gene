# shellcheck shell=bash
# playing: 0 when nothing plays, idle in voice included, 3 when a song does, 1 when it can't tell. It needs no batch,
# waits for no lock and leaves nothing behind.
. "$(dirname "$0")/common.sh"
nothing_left() { [[ ! -e $ST && ! -e $BATCH_ROOT/production-actions.jsonl ]] || fail 'playing left a batch or an action-log line'; }
run 0 playing; output_has '0 players, 0 playing'
MOCK_PLAYERS=1 MOCK_PLAYING=0 run 0 playing; output_has '1 players, 0 playing'
MOCK_PLAYERS=2 MOCK_PLAYING=1 run 3 playing; output_has '2 players, 1 playing'
MOCK_AUDIO_EXIT=3 run 1 playing; output_has 'could not read the audio node player state'
[[ ! -e $BATCH_ROOT/batch-release.lock ]] || fail 'playing took the lock'
nothing_left
exec 7>> "$BATCH_ROOT/batch-release.lock"; flock -n 7
MOCK_PLAYERS=1 MOCK_PLAYING=1 run 3 playing
exec 7>&-
nothing_left
# With a batch: its journal stays as it is.
prep
before=$(cat "$JOURNAL"); lines=$(wc -l < "$BATCH_ROOT/production-actions.jsonl")
MOCK_PLAYERS=1 MOCK_PLAYING=1 run 3 playing
[[ $(cat "$JOURNAL") == "$before" && $(wc -l < "$BATCH_ROOT/production-actions.jsonl") == "$lines" ]] || fail 'playing wrote to the batch or the action log'
finish
