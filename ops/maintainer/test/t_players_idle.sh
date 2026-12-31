# shellcheck shell=bash
# A player sitting idle in voice does not hold the Gene switch.
. "$(dirname "$0")/common.sh"
prep
MOCK_PLAYERS=1 MOCK_PLAYING=0 run 0 gene
output_has 'Gene is idle in voice'
journal_has gene_recorded
finish
