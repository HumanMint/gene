# shellcheck shell=bash
# The window closes during rehearse's copy of the live database: no rehearsal container follows, the member-data
# copy is gone, and the next window's rehearse runs from the start.
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload; run 0 stage 0
at 2026-10-28T07:29:00-07:00
close_on docker '$1 == run && $* == *":/copy"*'
run 1 rehearse 2
[[ -e $MOCK/on-docker.ran ]] || fail 'the database was never copied'
! grep -q ':/controller-data' "$MOCK/docker.log" || fail 'a container started after the close'
[[ ! -e $ST/dbtest ]] || fail 'the rehearsal copy was left behind'
journal_lacks rehearsed
at 2026-10-29T04:05:00-07:00
run 0 rehearse 1
journal_has rehearsed
finish
