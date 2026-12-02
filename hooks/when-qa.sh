#!/bin/sh
# Runs its arguments (a hook's Python) only in a qa project: no Python start on every tool call of an unrelated one.
# A qa project has a qa-out folder (lib/qa_sdet/core.py qa_out_of) in the working folder or in $CLAUDE_PROJECT_DIR,
# or the working folder is inside one (a run folder).
for dir in . "$CLAUDE_PROJECT_DIR"; do
  [ -n "$dir" ] && [ -d "$dir/qa-out" ] && exec "$@"
done
case $(pwd -P 2>/dev/null) in
*/qa-out | */qa-out/*) exec "$@" ;;
esac
exit 0
