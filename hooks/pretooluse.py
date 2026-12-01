"""PreToolUse entry point (hooks.json): a call outside QA work (guard_paths.in_scope) gets no decision, and the rest
of the guard is not even loaded for it (about 22 ms, and a guard crash can't deny it). For QA work it runs guard.py as
an imported module, so Python reuses its cached bytecode instead of recompiling the guard on every tool call. This
folder goes on sys.path itself: with PYTHONSAFEPATH set, Python leaves it off, the import fails, and a failed hook
lets every command through."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import guard_paths


def main():
    try:
        data = json.load(sys.stdin)
    except (ValueError, RecursionError):
        return
    if isinstance(data, dict) and guard_paths.in_scope(data):
        import guard

        guard.main(data)


main()
