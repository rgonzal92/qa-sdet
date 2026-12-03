"""Pi's bridge (pi/bridge.ts logPluginEvent) logs its own failures through this: a hook that crashed, timed out or
printed no JSON, a subagent that failed or fell back to another model. One JSON object on stdin, {"cwd", "type",
"fields"}, of type hook_error or notice only; lib's writer scrubs it into the project's plugin log, with the live run's
run, slug and run id, honors "pluginLog": false and never makes qa-out. Run only on those rare paths, never per call.
Always exits 0."""

import json
import os
import sys

if sys.version_info < (3, 12):  # noqa: UP036 - lib needs 3.12: an older python3 gets no note, no traceback
    sys.exit(0)


TYPES = ("hook_error", "notice")
ENVELOPE = ("ts", "v", "type")  # the writer's own keys: fields never set them


def main():
    try:
        data = json.load(sys.stdin)
    except (ValueError, RecursionError):
        return
    if not isinstance(data, dict) or data.get("type") not in TYPES or not isinstance(data.get("fields"), dict):
        return
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "lib"))
    from qa_sdet import plugin_log

    where = os.environ.get("CLAUDE_PROJECT_DIR") or str(data.get("cwd") or "") or os.getcwd()
    fields = {k: v for k, v in data["fields"].items() if k not in ENVELOPE}
    plugin_log.append_event(where, data["type"], {**plugin_log.active_run_context(where), **fields}, create=False)


try:
    main()
except Exception:  # noqa: BLE001, S110 - logging must never fail the caller
    pass
sys.exit(0)
