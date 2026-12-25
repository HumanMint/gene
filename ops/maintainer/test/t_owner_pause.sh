# shellcheck shell=bash
# gene #69: the batch lifts only its own pause, and only while it is still the latest pause or resume, so a
# pause the owner makes through /pause during a release stays after resume.
export MOCK_SEPARATE=1
. "$(dirname "$0")/common.sh"
prep
owner_sets pause
run 0 gene 0; run 0 fri 0; run 0 evals 0; run 0 verify-off 0; run 0 resume 2
output_has 'development stays paused: the latest pause'
journal_lacks done:unpause
expect new true up
noted resume
finish
