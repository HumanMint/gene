# shellcheck shell=bash
# A song playing on the audio node for the whole window: no switch, then resume-old.
. "$(dirname "$0")/common.sh"
prep
MOCK_PLAYERS=1 MOCK_PLAYING=1 run 1 gene 2
output_has 'still playing'
journal_lacks gene_attempted
expect old
run 1 rollback-gene 1
run 0 resume-old 1
expect old
finish
