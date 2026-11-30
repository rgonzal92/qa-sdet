#!/bin/sh
# Runs its arguments (a hook's Python) only in a qa project: no Python start on every tool call of an unrelated one.
# A qa project has qa-out in the working folder or in $CLAUDE_PROJECT_DIR, or a home under the project homes'
# folder (lib/qa_sdet/core.py project_home: <basename>-<hash8> of the folder's real path). The hash needs Python, so
# any <basename>-???????? counts; a name the shell can't spell as a home's (other characters, over 40 of them) falls
# back to "the homes' folder exists": a Python start too many, never a hook missed.
# Where lib finds the homes; a value the shell can't read as lib does (~user/…, relative), or no HOME (lib then reads
# the passwd entry): run the hook, a Python start too many.
case $QA_SDET_PROJECTS in
/*) root=$QA_SDET_PROJECTS ;;
"~" | "~/"*) [ -n "$HOME" ] || exec "$@"; root=$HOME${QA_SDET_PROJECTS#\~} ;;
"") [ -n "$HOME" ] || exec "$@"; root=$HOME/.local/share/qa-sdet-projects ;;
*) exec "$@" ;;
esac
for dir in . "$CLAUDE_PROJECT_DIR"; do
  [ -n "$dir" ] || continue
  [ -d "$dir/qa-out" ] && exec "$@"
  real=$(cd -P -- "$dir" 2>/dev/null && pwd -P) || continue
  name=${real##*/}
  case $name in
  "" | *[!A-Za-z0-9._-]*) [ -d "$root" ] && exec "$@"; continue ;;
  esac
  [ ${#name} -gt 40 ] && { [ -d "$root" ] && exec "$@"; continue; }
  for home in "$root/$name"-????????; do
    [ -d "$home" ] && exec "$@"
  done
done
exit 0
