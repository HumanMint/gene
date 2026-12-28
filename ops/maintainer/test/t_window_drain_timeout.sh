# shellcheck shell=bash
# The drain holds coding at 07:20 and a job keeps building past its wait, so it stops before `drained`, with
# coding still held. After 07:30 a new drain is refused, but resume-old still closes the batch and frees coding.
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
at 2026-10-28T07:20:00-07:00
job_in_flight job-t building
run 1 drain 2
output_has 'still building or deploying'
journal_has intent:pause; journal_lacks drained; hold_is "${ST##*/}"
job_fails job-t
at 2026-10-28T08:00:00-07:00
run 4 drain 1
output_has 'Run resume-old.'
run 0 resume-old 1
expect old; hold_is ''
finish
