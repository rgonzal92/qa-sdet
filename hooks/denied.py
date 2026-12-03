"""PermissionDenied entry point (hooks.json): Claude Code's auto-mode classifier denied a call. It is logged next to the
guard's own denials (qa-out/plugin-log.jsonl, layer claude-code) when it concerns qa-sdet: its tools, its agents, or a
project that already has a qa-out folder. The denial stands. Pi's bridge sends the calls its own confirmation refused
here too: layer pi."""

import json
import os
import sys

if sys.version_info < (3, 12):  # noqa: UP036 - lib needs 3.12: an older python3 gets no note, no traceback
    sys.exit(0)


sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # as pretooluse.py: also with PYTHONSAFEPATH set
import guard_log
import guard_paths

try:
    data = json.load(sys.stdin)
except (ValueError, RecursionError):
    data = None
if isinstance(data, dict):
    try:
        cwd = guard_paths.clean(data.get("cwd") or os.getcwd())
    except OSError:
        cwd = ""
    project = guard_paths.clean(os.environ.get("CLAUDE_PROJECT_DIR") or "") or cwd
    if (
        guard_paths.agent_role(data).startswith("qa-")
        or guard_paths.mentions_guarded(json.dumps(data.get("tool_input") or {}, ensure_ascii=False, default=str))
        or (project and os.path.isdir(guard_paths.qa_out_of(project)))
    ):
        pi = data.get("layer") == "pi" or os.environ.get("QA_SDET_HOST") == "pi"
        guard_log.log_denial(data, data.get("reason") or "denied by Claude Code", layer="pi" if pi else "claude-code")
