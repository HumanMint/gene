# shellcheck shell=bash
# A new Gene that never connects: automatic rollback, a repeated rollback, then resume-old.
. "$(dirname "$0")/common.sh"
prep
# The broken Gene is probed until the window ends, however long it is; the rollback after it needs seconds.
PROBE_WINDOW=$(( PROBE_WINDOW > 40 ? 40 : PROBE_WINDOW )) MOCK_BROKEN_SHA=$G run 1 gene 4
output_has 'Gene rolled back'
expect old
journal_has gene_rolled_back; journal_has done:downgrade
run 0 rollback-gene 2
expect old
run 0 resume-old 1
expect old
finish
