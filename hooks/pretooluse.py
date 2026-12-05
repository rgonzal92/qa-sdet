"""PreToolUse entry point (hooks.json): a call outside QA work (guard_paths.in_scope) gets no decision, and the rest
of the guard is not even loaded for it (about 22 ms, and a guard crash can't deny it). For QA work it runs guard.py as
an imported module, so Python reuses its cached bytecode instead of recompiling the guard on every tool call. This
folder goes on sys.path itself: with PYTHONSAFEPATH set, Python leaves it off, the import fails, and a failed hook
sends the call to Claude Code's own check (ADR 0017: no broad allow rule runs it unchecked)."""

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
        if sys.version_info < (3, 12):  # noqa: UP036 - the guard needs 3.12: deny QA work, never let it through
            why = f"qa-sdet guard: python3 is {sys.version.split()[0]}; qa-sdet needs Python 3.12+ (install it)"
            out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}
            print(json.dumps({"hookSpecificOutput": out}), flush=True)
            return
        import guard

        guard.main(data)


main()
