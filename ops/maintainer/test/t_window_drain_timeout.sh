# shellcheck shell=bash
# The drain pauses at 07:20 and a job keeps building past its wait, so it stops before `drained`, with
# development paused. After 07:30 a new drain is refused, but resume-old still restores service.
. "$(dirname "$0")/common.sh"
owner_sets resume  # so the drain makes its own pause
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
at 2026-10-28T07:20:00-07:00
job_in_flight job-t building
run 1 drain 2
output_has 'still building or deploying'
journal_has intent:pause; journal_lacks drained
job_fails job-t
at 2026-10-28T08:00:00-07:00
run 4 drain 1
output_has 'Run resume-old.'
run 0 resume-old 1
expect old
finish
