# shellcheck shell=bash
# The drain starts at 07:29 and waits for a building job; the window closes during the wait. The drain
# finishes its fence but switches nothing: it resumes the old release itself, and the batch is done.
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
at 2026-10-28T07:29:00-07:00
job_in_flight job-b building
on_sleep <<< 'job_fails job-b; at 2026-10-28T07:30:20-07:00'
run 1 drain 2
[[ -e $MOCK/on-sleep.ran ]] || fail 'the drain never waited'
output_has 'the window closed during the drain'
journal_has drained; journal_has resumed_old; journal_lacks gene_attempted
expect old false up
at 2026-10-29T04:05:00-07:00
run 4 gene 1
output_has 'already resumed the old release'
finish
