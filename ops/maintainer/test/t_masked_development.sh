# shellcheck shell=bash
# A release, its resume, a repeat, a rollback and resume-old never start the masked worker and deployer.
. "$(dirname "$0")/common.sh"
release
expect new
run 0 resume 0
expect new
run 0 rollback-gene 0
run 0 resume-old 0
expect old
! grep -q '^start' "$MOCK/systemctl.log" || fail 'a development unit was started'
finish
