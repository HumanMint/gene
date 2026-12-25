# shellcheck shell=bash
# A Fri-only release: the Fri phase's fence waits past 07:30. Fri is never switched; the phase resumes
# the old release itself.
export MOCK_OLD_G=G
. "$(dirname "$0")/common.sh"
at 2026-10-28T07:25:00-07:00
prep
run 0 gene 0
job_in_flight job-f building
on_sleep <<< 'job_fails job-f; at 2026-10-28T07:31:00-07:00'
fri_before=$(cd "$BATCH_ROOT/../fri" && sha256sum release.env release.json)
run 1 fri 2
[[ -e $MOCK/on-sleep.ran ]] || fail 'the fence never waited'
output_has 'the window closed before the Fri switch'
journal_lacks intent:fri; journal_has resumed_old
[[ $fri_before == "$(cd "$BATCH_ROOT/../fri" && sha256sum release.env release.json)" ]] || fail 'Fri was changed'
expect old false up
finish
