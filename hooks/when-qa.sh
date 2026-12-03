#!/bin/sh
# Runs its arguments (a hook's Python) only in a qa project: no Python start on every tool call of an unrelated one.
# A qa project has a qa-out folder (lib/qa_sdet/core.py qa_out_of) in the working folder or in $CLAUDE_PROJECT_DIR,
# or the working folder is inside one (a run folder). With --active first: only while that qa-out has a live run's
# marker, qa-out/.active (the call trace's hook: no Python start on the main session's Bash calls between runs).
want=-d
if [ "$1" = "--active" ]; then
  shift
  want=-f
fi
at() { if [ "$want" = -d ]; then [ -d "$1" ]; else [ -f "$1/.active" ]; fi; }
for dir in . "$CLAUDE_PROJECT_DIR"; do
  [ -n "$dir" ] && at "$dir/qa-out" && exec "$@"
done
case $(pwd -P 2>/dev/null) in
*/qa-out) at "$(pwd -P)" && exec "$@" ;;
*/qa-out/*) p=$(pwd -P) && at "${p%%/qa-out/*}/qa-out" && exec "$@" ;;
esac
exit 0
