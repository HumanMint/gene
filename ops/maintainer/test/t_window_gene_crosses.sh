# shellcheck shell=bash
# The Gene phase starts at 07:29 and its fence waits for a job; the window closes meanwhile. Nothing
# switches: the phase resumes the old release itself instead of starting the switch after 07:30.
. "$(dirname "$0")/common.sh"
at 2026-10-28T07:20:00-07:00
prep
at 2026-10-28T07:29:00-07:00
job_in_flight job-g deploying
on_sleep <<< 'job_fails job-g; at 2026-10-28T07:30:05-07:00'
run 1 gene 2
[[ -e $MOCK/on-sleep.ran ]] || fail 'the fence never waited'
output_has 'the window closed before the Gene switch'
journal_lacks gene_attempted; journal_has resumed_old
expect old false up
! grep -q 'stop red' "$MOCK/docker.log" || fail 'Red was stopped'
finish
