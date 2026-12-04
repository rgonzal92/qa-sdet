"""qa-mem: compact SQLite memory of the app under test.

Agents read it (card/search/bugs/hash/code). Knowledge is written only by `ingest`, which the plugin's
Stop/SubagentStop hook runs on every changed <run-folder>/.data/run-*.json, and by the code map: `codemap-scan` lists
source files deterministically, the qa-mapper agent writes qa-out/init/code-map-<area>.json, and the same
hook ingests it into the `codemap` table (hints from source, never requirements). The user's manual writes
are `bug-status` and `stale`.

Run folders (qa-out/tickets/<KEY>-<slug>/ per ticket, reused by its re-runs, and qa-out/<date>-plan-<label>/ per text
plan; every other run in qa-out/runs/<date>-<label>/, core.qa_out_of): `rundir` makes one (and renames a
legacy <KEY>/ once titled, and moves one from qa-out's top into tickets/), `case`, `record` and `finish` write an explorer's .data/run-<slug>.json (ingested like run.json), and `report` renders REPORT.md
(and qa-out/README.md for a ticket or a plan) from .data/plan.json and those files.
Wrappers (`marker`, `browser-open`, `prune`, `setup-permissions`) keep skill commands to one shape.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import select
import sqlite3
import sys
from pathlib import Path

# the rest load in the commands that use them (start-up time)
from . import core, ingest, usage, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:
    from .contracts import JsonObj


class _StderrTee:
    """sys.stderr that still prints everything and keeps the start, so cli_error logs why a command failed."""

    def __init__(self, real):
        self.real, self.seen = real, ""

    def write(self, text):
        if len(self.seen) < 400:
            self.seen += text[: 400 - len(self.seen)]
        return self.real.write(text)

    def __getattr__(self, name):  # flush, isatty, encoding, fileno, ... stay the real stream's
        return getattr(self.real, name)

    def reason(self, cmd, code):
        line = next((x.strip() for x in self.seen.splitlines() if x.strip()), "")
        return line.removeprefix("qa-mem: ") if line else f"{cmd} exited {code}"


@contextlib.contextmanager
def _tee_stderr():
    tee = _StderrTee(sys.stderr)
    sys.stderr = tee
    try:
        yield tee
    finally:
        sys.stderr = tee.real


def _run_marker(roots):
    """The active run marker (in the project's qa-out) that names an explorer's run (run_dir and slug, from dispatch), or
    None."""
    for root in roots:
        m = workspace.live_marker(core.qa_out_of(root))
        if m and m.get("run_dir") and m.get("slug"):
            return m
    return None


def _prompt_of(transcript: object) -> str:
    """The text of the first user message in a subagent's transcript (the prompt its caller gave it), or ""."""
    if not isinstance(transcript, str) or not transcript:
        return ""
    try:
        with open(os.path.expanduser(transcript), "rb") as f:
            head = f.read(1 << 16).decode("utf-8", "replace")
    except OSError:
        return ""
    for line in head.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("type") == "user":
            said = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
            if isinstance(said, list):
                said = " ".join(
                    str(x.get("text") or "") for x in said if isinstance(x, dict) and x.get("type") == "text"
                )
            return said if isinstance(said, str) else ""
    return ""


USAGE_ROLES = ("qa-explorer", "qa-mapper")
LONG_PROMPT = 100_000  # Haiku 5.5's price per token is 5 times higher for a request whose prompt passes this


def _transcript_usage(transcript: object) -> JsonObj | None:
    """A subagent's token use from its transcript, or None with no reply in it. Claude Code writes one line per content
    block, so a reply counts once by its message id. A request's prompt is its input plus its cache reads and writes."""
    if not isinstance(transcript, str) or not transcript:
        return None
    seen, models, prompts = set(), set(), []
    tot = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    keys = (
        ("input", "input_tokens"),
        ("cache_read", "cache_read_input_tokens"),
        ("cache_write", "cache_creation_input_tokens"),
        ("output", "output_tokens"),
    )
    try:
        with open(os.path.expanduser(transcript), "rb") as f:
            for raw in f:
                if b'"assistant"' not in raw or b'"usage"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                msg = rec.get("message") if isinstance(rec, dict) and rec.get("type") == "assistant" else None
                if not isinstance(msg, dict) or not isinstance(use := msg.get("usage"), dict) or msg.get("id") in seen:
                    continue
                seen.add(msg.get("id"))
                if isinstance(msg.get("model"), str):
                    models.add(msg["model"])
                n = {k: v if isinstance(v := use.get(src), int) and not isinstance(v, bool) else 0 for k, src in keys}
                for k in tot:
                    tot[k] += n[k]
                prompts.append(n["input"] + n["cache_read"] + n["cache_write"])
    except OSError:
        return None
    if not prompts:
        return None
    return {
        "models": sorted(models),
        "requests": len(prompts),
        "peak_prompt": max(prompts),
        "over_100k": sum(1 for p in prompts if p > LONG_PROMPT),
        **tot,
    }


_USAGE_INT_KEYS = ("requests", "peak_prompt", "over_100k", "input", "cache_read", "cache_write", "output")


def _direct_usage(raw: object) -> JsonObj | None:
    """Validated token usage passed directly by a non-Claude host (e.g. Pi), or None."""
    if not isinstance(raw, dict):
        return None
    models = raw.get("models")
    if not isinstance(models, list) or not all(isinstance(m, str) and m.strip() for m in models):
        return None
    ints: JsonObj = {}
    for k in _USAGE_INT_KEYS:
        v = raw.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            return None
        ints[k] = v
    if not ints["requests"]:
        return None
    effort = raw.get("effort")  # the thinking level the host ran it at (Pi's child), when it says
    return {"models": sorted({m.strip() for m in models}), **ints} | (
        {"effort": effort.strip()} if isinstance(effort, str) and effort.strip() else {}
    )


def _mapper_out(hin: JsonObj) -> str:
    """The file name of the code map a stopping mapper was asked to write: Pi's `out`, else the `out=` line of the
    prompt in its transcript; "" when neither says."""
    direct = hin.get("out")
    if isinstance(direct, str) and direct.strip():
        return Path(direct.strip()).name
    m = re.search(r"^out=(.+)$", _prompt_of(hin.get("agent_transcript_path")), re.M)
    return Path(m.group(1).strip()).name if m else ""


def _log_usage(roots: list[str], marker: JsonObj | None, hin: JsonObj, role: str) -> None:
    """One `agent_usage` event when an explorer or a mapper stops. Best effort: never breaks the hook."""
    from . import plugin_log

    try:
        if hin.get("hook_event_name") != "SubagentStop" or role not in USAGE_ROLES:
            return
        path = hin.get("agent_transcript_path")
        use = _transcript_usage(path)
        if use is not None:  # Claude Code's transcript: the effort the config gives (the transcript doesn't say it)
            from . import subagents

            r = subagents.resolve(role, core.config(), "claude")
            use = {"configured_effort": subagents.shown(r.effort, r.effort_source), **use}
        use = use or _direct_usage(hin.get("usage"))
        qa_out = next((Path(r) for r in roots if Path(r).is_dir()), None)
        if use is None or qa_out is None:
            return
        agent = str(hin.get("agent_id") or (Path(str(path)).stem if path else role))
        where: JsonObj = {}
        if role == "qa-explorer" and marker:
            where = _run_ctx(marker)
        elif role == "qa-mapper" and (out := _mapper_out(hin)):
            where = {"out": out}  # the chunk's file name: no local path in the log
        plugin_log.append_event(qa_out, "agent_usage", {"role": role, "agent": agent, **where, **use}, create=False)
    except Exception:  # noqa: BLE001 - a hook step must never break the session
        return


def _own_run(marker: JsonObj, hin: JsonObj) -> JsonObj:
    """The marker, with the run folder and slug of the explorer that is stopping: its prompt's `brief=` line names its
    brief (ops.dispatch). The marker names the newest dispatch, so an explorer resumed after the next page was
    dispatched was checked on that page (found live). A brief outside the marker's qa-out folder, or none: the
    marker's own."""
    raw = hin.get("brief")
    raw_brief = raw.strip() if isinstance(raw, str) else ""
    m = (
        re.fullmatch(r"(.+/\.data/brief-([\w.-]+)\.md)", raw_brief)
        if raw_brief
        else re.search(
            r"^brief=(.+/\.data/brief-([\w.-]+)\.md)\s*$", _prompt_of(hin.get("agent_transcript_path")), re.M
        )
    )
    if not m:
        return marker
    brief = Path(m.group(1))
    run = brief.parent.parent
    same = core.is_run_dir(run) and core.qa_out_of(run) == core.qa_out_of(str(marker["run_dir"]))
    if not (same and brief.is_file()):
        return marker
    own = {k: v for k, v in marker.items() if k != "run_id"}  # the newest dispatch's: _run_ctx reads its brief's
    return {**own, "run_dir": str(brief.parent.parent), "slug": m.group(2)}


def _run_ctx(marker: JsonObj | None) -> JsonObj:
    """{run, slug, run_id} of the explorer run `marker` names (_own_run's): its run id from its brief, else the
    marker's; {} without a run folder."""
    if not marker or not marker.get("run_dir"):
        return {}

    slug = str(marker.get("slug") or "")
    rid = (workspace.brief_fields(marker["run_dir"], slug).get("run_id") if slug else None) or marker.get("run_id")
    found = {"run": Path(str(marker["run_dir"])).name, "slug": slug, "run_id": rid}
    return {k: str(v) for k, v in found.items() if v}


def _parked_ctx(parked: list[str]) -> JsonObj:
    """{run, slug} when every parked file (`<path>: <error>`) is of one run folder and page; `init`: the code maps."""
    found = set()
    for item in parked:
        f = Path(item.split(": ", 1)[0])
        page = f.name[len("run-") : -len(".json")] if re.fullmatch(r"run-.+\.json", f.name) else ""
        found.add(("init", "") if f.parent.name == "init" else (f.parent.parent.name, page) if page else ("", ""))
    if len(found) != 1 or not next(iter(found))[0]:
        return {}
    run, slug = found.pop()
    return {"run": run, **({"slug": slug} if slug else {})}


def hook_input() -> JsonObj:
    """The hook's JSON on stdin (Claude Code sends it and closes stdin); {} when run by hand."""
    try:
        # 2 s: on a loaded machine the payload can come late, and missing stop_hook_active forces an extra round
        if sys.stdin is None or sys.stdin.isatty() or not select.select([sys.stdin], [], [], 2.0)[0]:
            return {}
        data = json.loads(sys.stdin.read() or "{}")
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError, RecursionError):
        return {}


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    try:
        code = _main(argv)
        sys.stdout.flush()  # a reader that left early shows here, not as a traceback when Python exits
        return code
    except BrokenPipeError:  # `qa-mem code '/zones' | head -1`: the reader took its line and left
        with contextlib.suppress(OSError, ValueError):  # the flush at exit must not fail on that pipe again
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 141  # 128 + SIGPIPE, as a tool the signal ends
    except core.BadInput as e:  # also the refusal of a pre-0.4 DB, from core.connect()
        usage.log_cli_error(cmd, 2, e)
        print(f"qa-mem: {e}", file=sys.stderr)
        return 2
    except sqlite3.DatabaseError as e:
        usage.log_cli_error(cmd, 1, e)
        if "locked" not in str(e) and "busy" not in str(e):
            print(f"qa-mem: the memory DB {core.db_path()} failed: {e}", file=sys.stderr)
            return 1
        print(
            f"qa-mem: the memory DB {core.db_path()} stayed busy (another qa-mem or a run's hook is writing to it); "
            "the command did not finish: run it again in a minute",
            file=sys.stderr,
        )
        return 1


def _ingest(args: list[str]) -> int:
    """`qa-mem ingest <run.json>` ingests one run file by hand; `qa-mem ingest <folder>...` is the hooks' call
    (_ingest_pending)."""
    if any(a.endswith(".json") for a in args):  # a run file by hand: exactly one
        if len(args) != 1:
            return usage.error("ingest")
        from . import cli_memory

        con = core.connect()
        try:
            return cli_memory.cmd_ingest(con, "ingest", args)
        finally:
            con.close()
    return _ingest_pending(args)


def _ingest_pending(args: list[str]) -> int:
    """`qa-mem ingest <folder>...` from hooks: every changed run file and code map; must never break the session."""
    from . import plugin_log

    ingest.PARKED.clear()
    given = [os.path.realpath(a) for a in (args or ["qa-out"]) if a]  # cwd + project dir
    roots = list(dict.fromkeys(str(q) for q in map(core.qa_out_of, given) if q.is_dir()))
    marker = _run_marker(roots)  # an explorer's run (dispatch wrote run_dir and slug)
    hin = hook_input()  # stdin is read once; a hand-run call (a terminal) reads none
    role = str(hin.get("agent_type") or "").strip().lower().split(":")[-1].strip()
    explorer_stops = marker and hin.get("hook_event_name") == "SubagentStop" and role == "qa-explorer"
    if explorer_stops:
        marker = _own_run(marker, hin)
    _log_usage(roots, marker if explorer_stops else None, hin, role)
    # the earlier attempt's results back in its run file before memory and the stop check read it
    if explorer_stops:
        from . import results

        try:  # the copy stays: a bounced explorer may write its file again (the report or next dispatch removes it)
            results.carry_prior(marker["run_dir"], str(marker["slug"]), keep=True)
        except Exception as e:  # noqa: BLE001
            plugin_log.append_event(
                Path(marker["run_dir"]).parent,
                "hook_error",
                {"hook": "ingest", **_run_ctx(marker), "error_type": type(e).__name__, "detail": str(e)},
                create=False,
            )
    for root in roots:
        try:
            ingest.ingest_pending(root)
        except Exception as e:  # noqa: BLE001
            plugin_log.append_event(
                root,
                "hook_error",
                {
                    "hook": "ingest",
                    **plugin_log.active_run_context(root),
                    "error_type": type(e).__name__,
                    "detail": str(e),
                },
                create=False,
            )
            print(f"qa-mem: {e}", file=sys.stderr)
    # parallel mappers: the first to stop parks every bad code map, so each mapper hears about all still parked
    stale = [
        x
        for root in roots
        for x in ingest.parked_codemaps(root)
        if not any(p.startswith(x.split(": ", 1)[0] + ":") for p in ingest.PARKED)
    ]
    if hin.get("hook_event_name") == "SubagentStop" and role == "qa-mapper":
        ingest.PARKED.extend(stale)
        if out := _mapper_out(hin):  # a sibling's parked map is the sibling's to fix: only this mapper's own file
            ingest.PARKED[:] = [x for x in ingest.PARKED if Path(x.split(": ", 1)[0]).name == out]
    todo = []
    if explorer_stops:
        from . import audit  # the marker was started MARKER_HOURS before it expires

        todo = audit.verify_run(
            marker["run_dir"], marker["slug"], float(marker["expires"]) - workspace.MARKER_HOURS * 3600
        )
    return _stop_check(roots, marker if explorer_stops else None, hin.get("stop_hook_active"), role or "main", todo)


def _stop_check(roots: list[str], marker: JsonObj | None, active: object, who: str, todo: list[str]) -> int:
    """Exit 2 with what the stopping agent has left: its run's stop check (`todo`, an explorer's: `marker` names its
    run), then the files memory could not save (ingest.PARKED). Once only: a stop already bounced (`active`) exits 0
    and logs what is still open (`bounce_unresolved`)."""
    from . import plugin_log

    qa_out = next((Path(r) for r in roots if Path(r).is_dir()), None)
    ctx = _run_ctx(marker) or _parked_ctx(ingest.PARKED)
    if active:
        if (todo or ingest.PARKED) and qa_out:
            fields = {"kind": "bounce_unresolved", "agent": who, **ctx, "items": (todo + ingest.PARKED)[:5]}
            plugin_log.append_event(qa_out, "notice", fields, create=False)
        return 0
    if todo and marker:
        fields = {"agent": who, "kind": "verify_run", **ctx, "items": todo}
        plugin_log.append_event(Path(marker["run_dir"]).parent, "stop_bounce", fields, create=False)
        print(
            "qa-sdet: before you stop, finish these (then stop again):\n" + "\n".join(f"- {t}" for t in todo),
            file=sys.stderr,
        )
        if not ingest.PARKED:
            return 2
    if ingest.PARKED:
        if qa_out:
            fields = {"agent": who, "kind": "parked", **_parked_ctx(ingest.PARKED), "items": ingest.PARKED[:5]}
            plugin_log.append_event(qa_out, "stop_bounce", fields, create=False)
        # Exit 2 from a Stop/SubagentStop hook shows this to the agent that just wrote the file, once.
        refs = Path(__file__).resolve().parent.parent.parent / "references"
        print(
            f"qa-sdet memory could not save this (file(s) below). For each one YOU wrote this run: fix the field the "
            f"error names (rules: {refs / 'run-json.md'} for run JSON, {refs / 'code-map.md'} for code-map-*.json) "
            "and rewrite the whole file (your run file: send the fix with `qa-mem record`); it is re-read automatically. A file you did not write belongs to another "
            "agent: leave it.\n" + "\n".join(ingest.PARKED),
            file=sys.stderr,
        )
        return 2
    return 0


HOOK_COMMANDS = {"ingest": _ingest}  # the SubagentStop hook's command, its exit code the agent's feedback


def _main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):  # a non-UTF-8 argument echoed back must not crash the print
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]  # a replaced stream: AttributeError, caught below
        except (AttributeError, ValueError):
            pass
    # bytes that aren't UTF-8 arrive as surrogates, which sqlite3 and print() refuse: make them U+FFFD
    argv = [a.encode("utf-8", "surrogateescape").decode("utf-8", "replace") for a in argv]
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(usage.USAGE)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd not in usage.COMMANDS:
        print(f"qa-mem: unknown command {cmd!r}\n{usage.USAGE}", file=sys.stderr)
        return 2
    if (why := usage.check_options(cmd, args)) is not None:
        return usage.error(cmd, why)
    if hook := HOOK_COMMANDS.get(cmd):  # the hooks' own command: its exit code is the agent's feedback
        return hook(args)
    from . import cli_run

    try:
        if no_db := cli_run.HANDLERS.get(cmd):
            with _tee_stderr() as tee:
                rc = no_db(args)
        else:
            con = core.connect()
            try:
                with _tee_stderr() as tee:
                    rc = run_cmd(con, cmd, args)
            finally:
                con.close()
    except core.BadOption as e:
        return usage.error(cmd, str(e))
    except core.BadInput as e:
        usage.log_cli_error(cmd, 2, e)
        print(f"qa-mem: {e}", file=sys.stderr)
        return 2
    rc = 0 if rc is None else rc
    if rc != 0 and cmd not in usage.ANSWER_EXITS:
        usage.log_cli_error(cmd, rc, tee.reason(cmd, rc))
    return rc


def run_cmd(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    from . import cli_memory

    handler = cli_memory.HANDLERS.get(cmd)
    return usage.error(cmd) if handler is None else handler(con, cmd, args)
