#!/bin/sh
# Stops the installer at one exact point, so a case can change something there or kill it. The copy puts this in front
# of docker, python3 and sync on the path of the installer's service: it runs the real one, then waits if that was the
# point named in hold/at. The installer and the release script don't know about it.
name=${0##*/} hold=/srv/test/hold
"/usr/bin/$name" "$@"
code=$?
[ -f "$hold/at" ] || exit $code
for last in "$@"; do :; done
point=
case $name in
  sync)
    case $last in
      */journal) point="mark $(tail -n 1 "$last")" ;;
      */gene-installer) point="saved $(/usr/bin/python3 -c 'import json, sys
a = json.load(open(sys.argv[1]))["attempt"]
print("closed" if not a else {True: "passed", False: "refused", None: "started"}[a.get("passed")])' "$last/state.json")" ;;
    esac ;;
  python3)
    if [ $# = 3 ] && [ "$1" = - ]; then
      case $3 in
        */releases/*) point='moved cogs' ;;
        */source | */installed-source | */failed-source) point="moved ${3##*/}" ;;
      esac
    fi ;;
  docker)
    case "$*" in
      build*) point='built an image' ;;
      logs*) point='watching' ;;
      *'"state": "live"'*) point='wrote live' ;;
      *'"state": "taken_back"'*) point='wrote taken_back' ;;
      *' up -d --no-deps --force-recreate red') point='started Gene' ;;
    esac ;;
esac
if [ -n "$point" ] && [ "$point" = "$(cat "$hold/at" 2>/dev/null)" ]; then
  mv "$hold/at" "$hold/held"
  while [ ! -f "$hold/go" ]; do sleep 0.1; done
  rm -f "$hold/go" "$hold/held"
fi
exit $code
