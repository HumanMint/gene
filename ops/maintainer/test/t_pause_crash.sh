# shellcheck shell=bash
# Killed right after the hold commits, before anything else is journaled: a repeated drain goes on to a full release.
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
MOCK_KILL_HOLD='after hold' run 137 drain 1
journal_has intent:pause; hold_is "${ST##*/}"
run 0 drain 1
run 0 gene 0; run 0 fri 0; run 0 evals 0; run 0 verify-off 0; run 0 resume 1
expect new; hold_is ''
finish
