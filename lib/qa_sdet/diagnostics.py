"""`qa-mem plugin-log analyze` and the export's Diagnostic Findings: the plugin log read as runs, and as findings in
three tiers, each with the evidence behind it and what to do: confirmed problems (something failed), suspected issues
(a pattern across events, runs or versions), improvement opportunities (time or tokens that need not be spent).
analyze() is pure over the parsed events; titles, labels and suggestions hold no word of the app, and each evidence
value says by its `kind` how the digest anonymizes it."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import UTC, datetime

from . import core, plugin_log, run_folder

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from typing import Any

    from .contracts import JsonObj

TIERS = ("confirmed", "suspected", "opportunity")
TIER_TITLES = {
    "confirmed": "Confirmed Problems",
    "suspected": "Suspected Issues",
    "opportunity": "Improvement Opportunities",
}
EVIDENCE_KINDS = ("text", "cmd", "route", "run", "blocker", "excerpt", "agent", "lint", "raw")
FRICTION = ("denial", "tool_fail", "cli_error", "hook_error", "stop_bounce", "nudge")  # each cost its agent a turn

# The minimum evidence of each rule: tune them here, never in a rule.
REPEAT = 2  # the same failure, denial, bounce or nudge this often is a pattern
TOOL_REPEAT = 3  # the same failed command (refs normalized)
LOCK_RETRIES = 3  # a busy memory DB waits for the next hook: this many in a window is a stuck lock
MIN_RUNS, INCOMPLETE_SHARE = 3, 0.30  # explorer runs not COMPLETED: 2 of fewer than 3, else this share
HOTSPOT_FRICTION, HOTSPOT_SHARE = 4, 0.5  # one route's share of the friction joined to runs
VERSION_RUNS, VERSION_RATE_JUMP, VERSION_FRICTION_X, VERSION_FRICTION_MIN = 3, 0.25, 2.0, 3
SLOW_WAIT_S, SLOW_WAIT_SHARE, SLOW_CALLS = 15.0, 0.15, 3  # one run's wait for Claude Code's own check
SLOW_VERB_S, SLOW_VERB_SHARE, SLOW_VERB_MEAN = 20.0, 0.30, 2.0  # a verb's seconds, share of all, seconds a call
FLAKY_N, FLAKY_SHARE = 4, 0.30
# qa-mem commands that run many browser actions in one call: never slow by a single action's latency, still flaky
COMPOSITE_VERBS = frozenset({"qa-mem:run-cases", "qa-mem:page-start", "qa-mem:body-check", "qa-mem:finish"})
CACHE_SHARE, CACHE_REQUESTS = 0.50, 5  # prompt tokens read from the cache, over this many requests
BLOAT_INLINE, BLOAT_BYTES, BLOAT_IMAGES = 3, 32_768, 8  # one run's whole-page snapshots, largest output, images read
DEDUP_SECONDS = 2  # a tool_fail this close to its cli_error is the same failed call
NOTABLE_TURNS, NOTABLE_FRICTION = 35, 3
SAMPLES = 3

_REF = re.compile(r"\bf?\d*e\d+\b")  # a snapshot ref: e5, f1e12
# Quoted text, from its first quote to the last of its kind on the line (an apostrophe inside, `can't`, ends nothing),
# one left open (a log's cut) to the line's end; the digest's excerpt hides the same
QUOTED_RE = re.compile(r"'[^\n]*'|\"[^\n]*\"|'[^\n]*|\"[^\n]*")
_BOUNCE_SUBS = (
    (QUOTED_RE, "'…'"),  # a quoted argument: a folder, a fragment
    (re.compile(r"(?<![\w.-])/(?:[^\s/:'\"`]+/)+([^\s/:'\"`]+)"), r"…/\1"),  # a path: its file name
    (re.compile(rf"\b({run_folder.KINDS})-{run_folder.SLUG}?\.(jsonl|json|log|md)\b"), r"\1-<slug>.\2"),
    (re.compile(r"\bTC-\d+\b"), "TC-<n>"),
    (re.compile(r"\bBUG-\d+\b"), "BUG-<n>"),
    (re.compile(r"(--slug[ =])\S+"), r"\1<slug>"),
)
_MCP = re.compile(r"\bmcp__([A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)*?)__\w")
_BARE_QA_MEM = re.compile(r"\s*(?:\S*/)?qa-mem[\"']?\s+([a-z][a-z-]*)\b")
_CHAINED = re.compile(r";|&&|\|\||\||playwright-cli")
_QA_TOOL = re.compile(r"(?<![\w.-])(?:qa-mem|playwright-cli)(?![\w-])")
_DB_FAIL = re.compile(
    r"(?i)\bmemory DB\b|\bsqlite3?\b|\bdatabase (?:is locked|disk image is malformed|error|locked|corrupt)\b|"
    r"\b(?:OperationalError|DatabaseError)\b|Traceback \(most recent call last\)"
)
_LOCKED = re.compile(r"(?i)locked|busy")
_SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@core.record
class Finding:
    """One finding: what the log shows, the events or runs behind it, and what to do."""

    tier: str  # "confirmed", "suspected" or "opportunity"
    category: str  # reliability, performance, workflow, safety, cost or config
    code: str  # the rule that found it
    title: str  # one line, plain words, no word of the app
    count: int  # the events or runs behind it
    evidence: list[JsonObj]  # {label, kind, value}: `kind` (EVIDENCE_KINDS) says how the digest anonymizes `value`
    suggestion: str  # what to do about it


@core.record
class RunProfile:
    """One run of the window (an explorer's page, or a code map), from its run_summary, with what was logged in it."""

    key: str  # its run_id, else run/slug
    run: str  # the run folder's name
    slug: str
    run_id: str
    route: str
    mode: str  # ticket, explore or map
    status: str
    stop_reason: str
    block_scope: str
    host: str  # "pi" or "claude-code"
    version: str  # the plugin's when the run ended
    duration_s: int
    trace_s: float
    turns: int
    calls: int
    unapproved_s: float
    model_s: float
    peak_prompt: int  # its agent's largest prompt (agent_usage)
    over_100k: int  # its agent's requests over 100K tokens
    friction: dict[str, int]  # FRICTION events logged in it, by type
    anomalies: list[str]  # the kind of each notice logged in it


@core.record
class Analysis:
    """analyze()'s result: the window, its runs and its findings, most severe first."""

    total_events: int
    deduped_tool_fails: int  # tool_fail events that mirrored a cli_error (dedup_tool_fails)
    bad_lines: int  # log lines that were no event
    cursor_evicted: bool  # the export cursor's line was trimmed: events nobody exported may be gone
    versions: list[str]
    hosts: dict[str, int]  # events by host
    window: tuple[str, str]  # the first and the last event's time
    denials: int  # the guard's and Claude Code's denials
    holds: dict[str, int]  # the guard's holds (the user was asked) by held kind, the most first
    runs: list[RunProfile]
    findings: list[Finding]
    verb_totals: dict[str, dict[str, Any]]  # {verb: {n, s, fail}} over the traced runs


@core.record
class Window:
    """What the rules read."""

    by_type: dict[str, list[JsonObj]]  # the events by type; tool_fail without the ones that mirror a cli_error
    summaries: list[JsonObj]  # the run_summary events as logged
    runs: list[RunProfile]
    verbs: dict[str, dict[str, Any]]  # Analysis.verb_totals
    bad_lines: int
    cursor_evicted: bool


# ---------- normalizing ----------
def norm_tool_cmd(cmd: object) -> str:
    """A command's shape: its snapshot refs as <ref>, so `click e5` and `click e12` are one failure."""
    return _REF.sub("<ref>", " ".join(str(cmd or "").split()))[:200]


def norm_bounce_item(item: object) -> str:
    """A stop check's item without its case, bug, page or folder, so one cause recurs as one item."""
    out = " ".join(str(item or "").split())
    for rx, rep in _BOUNCE_SUBS:
        out = rx.sub(rep, out)
    return out[:200]


def norm_denial_rule(reason: object) -> str:
    """The rule a denial reason names, without the host, path or argument it was about; an MCP tool by its server."""
    text = " ".join(str(reason or "").split())
    if m := _MCP.search(text):
        return f"mcp__{m.group(1)}__*"
    return re.split(r": |; | \(", text, maxsplit=1)[0][:100]


def _epoch(e: JsonObj) -> float | None:
    try:
        return datetime.strptime(str(e.get("ts")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def dedup_tool_fails(events: list[JsonObj]) -> tuple[list[JsonObj], int]:
    """(the tool_fail events, without each that mirrors a cli_error, how many went). A failing `qa-mem` call is logged
    twice, by usage.log_cli_error and by the PostToolUseFailure hook (which also sees calls that never reached qa-mem);
    each cli_error stands for one tool_fail (same command, within DEDUP_SECONDS, and same run/slug when both name
    them)."""
    by_cmd: dict[str, list[tuple[int, float, JsonObj]]] = defaultdict(list)
    for i, c in enumerate(e for e in events if e.get("type") == "cli_error"):
        cmd_name = c.get("cmd")
        if isinstance(cmd_name, str) and (u := _epoch(c)) is not None:
            by_cmd[cmd_name].append((i, u, c))
    kept: list[JsonObj] = []
    used: set[int] = set()
    for e in (x for x in events if x.get("type") == "tool_fail"):
        cmd = str(e.get("cmd") or "")
        m = _BARE_QA_MEM.match(cmd)
        if not m or _CHAINED.search(cmd) or not (bucket := by_cmd.get(m.group(1))) or (t := _epoch(e)) is None:
            kept.append(e)
            continue
        run, slug = e.get("run"), e.get("slug")
        twin = next(
            (
                i
                for i, u, c in bucket
                if i not in used
                and abs(t - u) <= DEDUP_SECONDS
                and (not (run and c.get("run")) or run == c["run"])
                and (not (slug and c.get("slug")) or slug == c["slug"])
            ),
            None,
        )
        if twin is None:
            kept.append(e)
        else:
            used.add(twin)
    return kept, len(used)


# ---------- runs ----------
def _num(v: object) -> float:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _profile(e: JsonObj) -> RunProfile:
    s = lambda k: str(e.get(k) or "")
    n = lambda k: _num(e.get(k))
    return RunProfile(
        key=s("run_id") or f"{s('run')}/{s('slug')}",
        run=s("run"),
        slug=s("slug"),
        run_id=s("run_id"),
        route=s("route"),
        mode=s("mode"),
        status=s("status") or "UNKNOWN",
        stop_reason=s("stop_reason"),
        block_scope=s("block_scope"),
        host=s("host") or "claude-code",
        version=s("v") or core.UNKNOWN,
        duration_s=int(n("duration_s")),
        trace_s=float(n("trace_s")),
        turns=int(n("turns")),
        calls=int(n("calls")),
        unapproved_s=float(n("unapproved_s")),
        model_s=float(n("model_s")),
        peak_prompt=0,
        over_100k=0,
        friction={},
        anomalies=[],
    )


def _is_run_friction(e: JsonObj) -> bool:
    """Whether a FRICTION event belongs to a subagent run rather than main-session planning or CLI work:
    subagent-authored events and events carrying a run_id or slug; never main/user events or plan.json lint nudges."""
    if e.get("kind") == "file_lint" and e.get("file_kind") == "plan":
        return False
    agent = str(e.get("agent") or "")
    if agent in ("main", "user"):
        return False
    return bool(agent or e.get("run_id") or e.get("slug"))


def _is_explorer_friction(e: JsonObj) -> bool:
    """Whether a FRICTION event belongs to an explorer run (matching `_explorer_runs` in `_version_stats`)."""
    return _is_run_friction(e) and e.get("agent") != "qa-mapper" and e.get("kind") != "code_map_lint"


def correlate_runs(events: list[JsonObj]) -> list[RunProfile]:
    """The runs of the window, one per run_summary, with what was logged in each: an event joins its run by run_id,
    else (with no run id, or a summary that has none) by run and slug, else by run alone when one run has that name;
    main-session and plan.json friction never joins a run. Token use counts each agent's last line (a bounced explorer
    logs again with its totals so far)."""
    runs = [_profile(e) for e in events if e.get("type") == "run_summary"]
    by_id, by_name = {r.run_id: r for r in runs if r.run_id}, defaultdict(list)
    for r in runs:
        by_name[r.run].append(r)

    def run_of(e: JsonObj) -> RunProfile | None:
        name, rid = str(e.get("run") or ""), str(e.get("run_id") or "")
        if rid in by_id:
            return by_id[rid]
        # an event with a run id of its own is no other attempt's (found by the code audit: a page's later attempt, with
        # no summary yet, put its friction on the finished one); a summary from before run ids has none to compare
        named = [r for r in by_name.get(name, []) if not (rid and r.run_id)]
        page = [r for r in named if r.slug == str(e.get("slug") or "")]
        return page[-1] if page else named[0] if len(named) == 1 else None

    usage: dict[tuple[str, str], tuple[RunProfile, JsonObj]] = {}
    for e in (x for x in events if x.get("type") != "run_summary"):
        t, hit = str(e.get("type")), run_of(e)
        if hit is None:
            continue
        if t in FRICTION:
            if _is_run_friction(e):
                hit.friction[t] = hit.friction.get(t, 0) + 1
        elif t == "notice":
            hit.anomalies.append(str(e.get("kind") or "?"))
        elif t == "agent_usage":
            usage[(hit.key, str(e.get("agent")))] = (hit, e)
    for hit, e in usage.values():
        hit.peak_prompt = max(hit.peak_prompt, int(_num(e.get("peak_prompt"))))
        hit.over_100k += int(_num(e.get("over_100k")))
    return runs


def verb_totals(summaries: list[JsonObj]) -> dict[str, dict[str, Any]]:
    """{verb: {n, s, fail}} over the run summaries' `verbs` (workspace.trace_totals), the most time first."""
    total: dict[str, list[float]] = {}
    for s in summaries:
        for verb, st in (s.get("verbs") or {}).items() if isinstance(s.get("verbs"), dict) else ():
            if isinstance(st, dict):
                n, secs, fail = total.setdefault(str(verb), [0, 0.0, 0])
                total[str(verb)] = [n + _num(st.get("n")), secs + _num(st.get("s")), fail + _num(st.get("fail"))]
    ranked = sorted(total.items(), key=lambda kv: (-kv[1][1], kv[0]))
    return {v: {"n": int(n), "s": round(s, 2), "fail": int(f)} for v, (n, s, f) in ranked}


# ---------- the rules: each reads the Window and returns a Finding or None ----------
RULE_INFO = {  # code: (tier, category, title, what to do); a rule's text holds no word of the app
    "hook_errors": (
        "confirmed",
        "reliability",
        "A qa-sdet hook crashed",
        "The call went on without the hook's check or feedback (the guard denies QA work it could not "
        "check). Send the digest with `/qa-sdet:qa-feedback`: the error type and the start of its message name the cause.",
    ),
    "missing_run_files": (
        "confirmed",
        "reliability",
        "An explorer stopped without its run file",
        "That page's results never reached the report or memory. Look at the end of the explorer's "
        "transcript (a crash, an abort, a context limit) and dispatch the page again: `qa-mem case` writes the file.",
    ),
    "bounce_unresolved": (
        "confirmed",
        "reliability",
        "An agent stopped with its stop check still open",
        "The stop hook sends an agent back once only; what it then left undone stays undone in the run "
        "file. `qa-mem audit-bugs` on that run says what is missing; re-run the page to finish it.",
    ),
    "ingest_or_report_failures": (
        "confirmed",
        "reliability",
        "Memory or the report lost part of a run",
        "`qa-mem doctor` checks the config and the memory DB; `qa-mem report <run-folder>` renders the report "
        "again. A stuck lock clears once no other qa-mem runs.",
    ),
    "browser_close_hung": (
        "confirmed",
        "reliability",
        "The browser hung on close, or page-start could not record its start",
        "A browser left running holds its profile: run `qa-mem browsers` to see it and close it. A start "
        "that could not be recorded leaves its build for the explorer to write.",
    ),
    "build_detection_broken": (
        "confirmed",
        "config",
        "The app's build is not being read",
        "With build `unknown` every page looks stale and a fixed bug cannot settle. Check `buildSource` "
        "in the config (`/qa-sdet:qa-setup`), then `qa-mem session-check --build`.",
    ),
    "recurring_cli_errors": (
        "confirmed",
        "reliability",
        "A qa-mem command keeps failing",
        "An exit 2 is a call the docs or the agent got wrong: compare it with `qa-mem <command> --help`. "
        "A memory DB failure: `qa-mem doctor`.",
    ),
    "log_integrity": (
        "confirmed",
        "reliability",
        "The plugin log is damaged or was trimmed before export",
        "Export more often (`qa-mem plugin-log export`) so the 2000-event cap trims only exported events; "
        "a malformed line is a write cut short, and is skipped.",
    ),
    "incomplete_or_blocked_runs": (
        "suspected",
        "reliability",
        "Many runs end before COMPLETED",
        "The stop reasons say why: a session or browser block points at sign-in or setup (`qa-mem doctor`), "
        "diminishing returns or a budget at the brief's scope. The notable runs below name each.",
    ),
    "route_failure_hotspot": (
        "suspected",
        "reliability",
        "One page keeps failing",
        "Run that page alone (`/qa-sdet:qa-explore`) and read its card (`qa-mem card`): its sign-in, its "
        "load, or a locator kept in memory for it may be what fails.",
    ),
    "recurring_tool_failures": (
        "suspected",
        "reliability",
        "The same call keeps failing",
        "In one run: the agent retried instead of changing approach. "
        "In several: the tips or a locator kept in memory steer it there; check the call against "
        "`references/playwright-cli-tips.md`.",
    ),
    "recurring_denials": (
        "suspected",
        "safety",
        "Calls keep being denied",
        "Claude Code denying `qa-mem` or `playwright-cli`: the call was not one plain command the guard reads (no "
        "broad allow rule runs those, ADR 0017); the agent's instructions should write it plainly. A guard rule hit "
        "again and again: the agent's instructions lead it there; what the guard allows is the user's call.",
    ),
    "recurring_stop_bounces": (
        "suspected",
        "workflow",
        "The stop check sends agents back for the same thing",
        "Each bounce costs a turn: the explorer's procedure (`agents/qa-explorer.md`) or `qa-mem finish` "
        "should cover what the stop check keeps asking for.",
    ),
    "version_regression": (
        "suspected",
        "reliability",
        "The newest plugin version does worse than the one before",
        "Compare the two versions' release notes against the friction it shows; report it with "
        "`/qa-sdet:qa-feedback` and the digest.",
    ),
    "recurring_session_expiry": (
        "suspected",
        "reliability",
        "The QA sign-in keeps expiring",
        "Compare the causes with the hand-offs and recoveries: expiries right after a hand-off point at the "
        "headless browser being refused (an IdP that binds the session to the machine or browser); expiries hours "
        "apart are the app's own session lifetime (sign in again with /qa-sdet:qa-login). `qa-mem doctor` shows the "
        "profile and the warm browser.",
    ),
    "browser_degradation": (
        "suspected",
        "performance",
        "The browser tooling falls back to slower paths",
        "A client fallback costs every browser call ~200 ms: `qa-mem doctor` shows how playwright-cli "
        "starts. A warm start that fails opens the browser cold (seconds a page); a run-cases call that hit its "
        "time cap needs another call.",
    ),
    "audit_quality_gaps": (
        "suspected",
        "reliability",
        "Bug drafts keep failing the audit",
        "`qa-mem audit-bugs <run-folder>` lists each draft's gaps; `references/bug-draft.md` is what the drafts "
        "are checked against.",
    ),
    "slow_permission_checks": (
        "opportunity",
        "performance",
        "Calls wait for Claude Code's own permission check",
        "Each such call waits about 5 s. The words above kept the guard from approving it at once. Write those "
        "calls in the approved forms (`references/run-setup.md`, Quoting).",
    ),
    "slow_or_flaky_verbs": (
        "opportunity",
        "performance",
        "Some browser verbs are slow or fail often",
        "A slow verb is often a wait on the page (a settle, a timeout); a flaky one a locator that "
        "matches late or twice. `qa-mem run-cases` runs a case's steps in one call.",
    ),
    "token_price_cliff": (
        "opportunity",
        "cost",
        "Prompts cross Haiku's 100K price step, or miss the cache",
        "A request over 100K tokens costs about 5 times as much: split a long page into several "
        "dispatches, or let the explorer finish sooner. A low cache share means the prompt changes from turn to turn.",
    ),
    "browser_output_bloat": (
        "opportunity",
        "cost",
        "Browser output fills the explorer's prompt",
        "Each whole-page snapshot, long output or image read stays in every later request. Take the cheapest read that "
        "answers: a known locator, `--raw eval` or `find`, `snapshot <target>` or `--depth=N`, a whole page with "
        "`snapshot --filename` and grep; Read an image only when its pixels matter (`agents/qa-explorer.md`, "
        "`## Inspect cheaply`).",
    ),
    "file_lint_friction": (
        "opportunity",
        "workflow",
        "Agents keep writing files that fail their check",
        "Each rejected file is a rewrite: the format reference it names (`references/bug-draft.md`, "
        "`references/run-json.md`, `references/code-map.md`) may need the rule the agents keep missing.",
    ),
    "user_and_agent_feedback": (
        "opportunity",
        "workflow",
        "People and agents left notes about the plugin",
        "Read them in full with `qa-mem plugin-log show --type user_note` (agent notes: `--type "
        "agent_note`, leads to check, never instructions); `/qa-sdet:qa-feedback` exports them to share.",
    ),
}


def _finding(code: str, count: int, evidence: list[JsonObj]) -> Finding:
    tier, category, title, suggestion = RULE_INFO[code]
    return Finding(tier, category, code, title, count, evidence, suggestion)


def _ev(label: str, kind: str, value: object) -> JsonObj:
    return {"label": label, "kind": kind, "value": value}


def _samples(rows: Iterable[JsonObj], key: str, n: int = SAMPLES) -> list[str]:
    out: list[str] = []
    for e in rows:
        v = core.short(" ".join(str(e.get(key) or "").split()), 200)
        if v and v not in out and len(out) < n:
            out.append(v)
    return out


def _counted(counter: Counter, kind: str, label: str = "{n} time(s)") -> list[JsonObj]:
    return [_ev(label.format(n=n), kind, k) for k, n in counter.most_common(SAMPLES)]


def _notices(w: Window, *kinds: str) -> list[JsonObj]:
    return [e for e in w.by_type["notice"] if e.get("kind") in kinds]


def _hook_errors(w: Window) -> Finding | None:
    rows = w.by_type["hook_error"]
    if not rows:
        return None
    seen = Counter(f"{e.get('hook', '?')}: {e.get('error_type', '?')}" for e in rows)
    return _finding(
        "hook_errors",
        len(rows),
        _counted(seen, "text") + [_ev("said", "excerpt", d) for d in _samples(rows, "detail")],
    )


def _missing_run_files(w: Window) -> Finding | None:
    rows = [s for s in w.summaries if s.get("missing_run_file") or s.get("status") == "MISSING"]
    if not rows:
        return None
    return _finding(
        "missing_run_files",
        len(rows),
        [_ev("run", "run", s.get("run")) for s in rows[:SAMPLES]]
        + [_ev("page", "route", r) for r in _samples(rows, "route")],
    )


def _bounce_unresolved(w: Window) -> Finding | None:
    rows = _notices(w, "bounce_unresolved")
    if not rows:
        return None
    items = Counter(norm_bounce_item(x) for e in rows for x in (e.get("items") or [])[:5])
    return _finding(
        "bounce_unresolved",
        len(rows),
        _counted(items, "excerpt", "left open {n} time(s)") + [_ev("run", "run", r) for r in _samples(rows, "run")],
    )


INGEST_KINDS = ("ingest_partial", "ingest_retry", "config_unreadable", "report_error", "history_error")


def _ingest_or_report_failures(w: Window) -> Finding | None:
    rows = _notices(w, *INGEST_KINDS)
    locks = [e for e in rows if e.get("kind") == "ingest_retry" and _LOCKED.search(str(e.get("detail") or ""))]
    if len(locks) < LOCK_RETRIES:  # a busy DB the next hook gets past: only a lock that keeps coming back counts
        rows = [e for e in rows if not any(e is x for x in locks)]
    if not rows:
        return None
    return _finding(
        "ingest_or_report_failures",
        len(rows),
        _counted(Counter(str(e.get("kind")) for e in rows), "raw")
        + [_ev("said", "excerpt", d) for d in _samples(rows, "detail")],
    )


def _browser_close_hung(w: Window) -> Finding | None:
    rows = _notices(w, "browser_close_hung", "start_record_failed")
    if not rows:
        return None
    unkilled = sum(1 for e in rows if e.get("kind") == "browser_close_hung" and e.get("killed") is False)
    return _finding(
        "browser_close_hung",
        len(rows),
        _counted(Counter(str(e.get("kind")) for e in rows), "raw")
        + ([_ev("still running after the stop", "raw", unkilled)] if unkilled else [])
        + [_ev("said", "excerpt", d) for d in _samples(rows, "detail")],
    )


def _recurring_session_expiry(w: Window) -> Finding | None:
    """A sign-in that died twice or more (session_expired notices, or runs blocked on their session): with the causes,
    and the hand-offs, silent recoveries and outages beside them, to tell an IdP's lifetime from a failing hand-off."""
    expired = _notices(w, "session_expired")
    blocked = [r for r in w.runs if r.block_scope == "session"]
    if len(expired) < REPEAT and len(blocked) < REPEAT:
        return None
    around = Counter(
        str(e.get("kind")) for e in _notices(w, "session_handoff", "session_recovered", "session_transient_error")
    )
    return _finding(
        "recurring_session_expiry",
        max(len(expired), len(blocked)),
        _counted(Counter(str(e.get("cause") or "?") for e in expired), "raw", "expired, {n} time(s)")
        + _counted(around, "raw")
        + ([_ev("runs blocked on the sign-in", "raw", len(blocked))] if blocked else []),
    )


def _build_detection_broken(w: Window) -> Finding | None:
    reading = [
        s
        for s in w.summaries
        if isinstance(s.get("build_known"), bool)
        and s.get("mode") != "map"
        and s.get("status") != "MISSING"
        and not s.get("missing_run_file")
    ]
    unknown, unread = [s for s in reading if s["build_known"] is False], _notices(w, "build_unreadable")
    if not ((len(unknown) >= REPEAT and 2 * len(unknown) >= len(reading)) or len(unread) >= REPEAT):
        return None
    return _finding(
        "build_detection_broken",
        max(len(unknown), len(unread)),
        [_ev("runs with build unknown", "raw", f"{len(unknown)} of {len(reading)}")]
        + [_ev("buildSource said", "excerpt", d) for d in _samples(unread, "detail")],
    )


def _recurring_cli_errors(w: Window) -> Finding | None:
    rows = w.by_type["cli_error"]
    pairs = Counter((str(e.get("cmd")), str(e.get("exit_code"))) for e in rows)
    hits = [
        e
        for e in rows
        if pairs[(str(e.get("cmd")), str(e.get("exit_code")))] >= REPEAT or _DB_FAIL.search(str(e.get("reason") or ""))
    ]
    if not hits:
        return None
    seen = Counter(f"qa-mem {e.get('cmd')} exit {e.get('exit_code')}" for e in hits)
    return _finding(
        "recurring_cli_errors",
        len(hits),
        _counted(seen, "text") + [_ev("said", "excerpt", d) for d in _samples(hits, "reason")],
    )


def _log_integrity(w: Window) -> Finding | None:
    if not (w.bad_lines or w.cursor_evicted):
        return None
    evidence = [_ev("malformed lines skipped", "raw", w.bad_lines)] if w.bad_lines else []
    if w.cursor_evicted:
        evidence.append(_ev("export cursor", "raw", "trimmed: events since the last export may be gone"))
    return _finding(
        "log_integrity",
        w.bad_lines + int(w.cursor_evicted),
        evidence,
    )


def _explorer_runs(w: Window) -> list[RunProfile]:
    return [r for r in w.runs if r.mode != "map"]


def _incomplete_or_blocked_runs(w: Window) -> Finding | None:
    runs = [r for r in _explorer_runs(w) if r.status != "MISSING"]
    bad = [r for r in runs if r.status != "COMPLETED"]
    fires = len(bad) >= REPEAT if len(runs) < MIN_RUNS else bool(bad) and len(bad) >= INCOMPLETE_SHARE * len(runs)
    if not fires:
        return None
    friction = sum((Counter(r.friction) for r in bad), Counter())
    return _finding(
        "incomplete_or_blocked_runs",
        len(bad),
        [_ev("not completed", "raw", f"{len(bad)} of {len(runs)} runs")]
        + _counted(Counter(r.status for r in bad), "raw", "{n} run(s)")
        + _counted(Counter(r.stop_reason for r in bad if r.stop_reason), "text", "stop reason, {n} run(s)")
        + _counted(Counter(r.block_scope for r in bad if r.block_scope), "text", "blocked, {n} run(s)")
        + (
            [_ev("friction in them", "raw", ", ".join(f"{k} {n}" for k, n in friction.most_common()))]
            if friction
            else []
        ),
    )


def _route_failure_hotspot(w: Window) -> Finding | None:
    runs = [r for r in _explorer_runs(w) if r.route]
    failed = Counter(r.route for r in runs if r.status != "COMPLETED" or r.friction.get("stop_bounce"))
    hot = [(route, n, "failed or bounced runs") for route, n in failed.most_common() if n >= REPEAT]
    friction = Counter({r.route: 0 for r in runs})
    for r in runs:
        friction[r.route] += sum(r.friction.values())
    total, (top, n) = sum(friction.values()), (friction.most_common(1) or [("", 0)])[0]
    if total >= HOTSPOT_FRICTION and sum(1 for v in friction.values() if v) > 1 and n >= HOTSPOT_SHARE * total:
        hot.append((top, n, f"of {total} friction events"))
    if not hot:
        return None
    return _finding(
        "route_failure_hotspot",
        max(n for _, n, _ in hot),
        [_ev(f"{n} {what}", "route", route) for route, n, what in hot[:SAMPLES]],
    )


def _fail_shape(e: JsonObj) -> tuple[str, str]:
    """(kind, shape) of a failed call: a command with its refs normalized, or a Write or Edit with its file's kind."""
    if e.get("cmd"):
        return "cmd", norm_tool_cmd(e["cmd"])
    return "text", f"{e.get('tool') or '?'} {norm_bounce_item(str(e.get('file') or '').rsplit('/', 1)[-1])}"


def _recurring_tool_failures(w: Window) -> Finding | None:
    shapes = Counter((str(e.get("agent") or "main"), *_fail_shape(e)) for e in w.by_type["tool_fail"])
    runs = defaultdict(set)
    for e in w.by_type["tool_fail"]:
        runs[(str(e.get("agent") or "main"), *_fail_shape(e))].add(e.get("run"))
    hits = [(k, n) for k, n in shapes.most_common() if n >= TOOL_REPEAT]
    if not hits:
        return None
    return _finding(
        "recurring_tool_failures",
        sum(n for _, n in hits),
        [
            _ev(f"failed {n} times in {len(runs[k] - {None}) or 'no named'} run(s)", k[1], k[2])
            for k, n in hits[:SAMPLES]
        ]
        + [_ev("by", "agent", a) for a in dict.fromkeys(k[0] for k, _ in hits[:SAMPLES])],
    )


def _recurring_denials(w: Window) -> Finding | None:
    rows = w.by_type["denial"]
    rules = Counter((str(e.get("layer") or "guard"), norm_denial_rule(e.get("reason"))) for e in rows)
    hits = [(k, n) for k, n in rules.most_common() if n >= REPEAT]
    own = [e for e in rows if e.get("layer") == "claude-code" and _QA_TOOL.search(str(e.get("call") or ""))]
    if not (hits or own):
        return None
    own_ids = {id(e) for e in own}
    repeated = {k for k, _ in hits}  # each event once: a repeated denial of the plugin's own tool is in both (#229)
    counted = [
        e
        for e in rows
        if (str(e.get("layer") or "guard"), norm_denial_rule(e.get("reason"))) in repeated or id(e) in own_ids
    ]
    return _finding(
        "recurring_denials",
        len(counted),
        [_ev(f"{layer} denied it {n} times", "text", rule) for (layer, rule), n in hits[:SAMPLES]]
        + [_ev("Claude Code denied the plugin's own tool", "cmd", c) for c in _samples(own, "call")],
    )


def _recurring_stop_bounces(w: Window) -> Finding | None:
    items = Counter(
        (str(e.get("kind") or "bounce"), norm_bounce_item(x))
        for e in w.by_type["stop_bounce"]
        for x in e.get("items") or []
    )
    hits = [(k, n) for k, n in items.most_common() if n >= REPEAT]
    if not hits:
        return None
    return _finding(
        "recurring_stop_bounces",
        sum(n for _, n in hits),
        [_ev(f"{kind}, {n} times", "excerpt", item) for (kind, item), n in hits[:SAMPLES]],
    )


def _semver(v: str) -> tuple:
    m = _SEMVER.match(v)
    return (0, tuple(int(x) for x in m.groups())) if m else (1, v)


def _version_stats(w: Window) -> list[tuple[str, int, float, float, int]]:
    """[(version, runs, share not COMPLETED, friction a run, friction)] of each version with VERSION_RUNS runs,
    counting explorer-run friction only (not main-session planning or CLI errors)."""
    runs = defaultdict(list)
    for r in _explorer_runs(w):
        if r.version != core.UNKNOWN:
            runs[r.version].append(r)
    friction = Counter(str(e.get("v")) for t in FRICTION for e in w.by_type[t] if _is_explorer_friction(e))
    out = []
    for v in sorted((v for v in runs if len(runs[v]) >= VERSION_RUNS), key=_semver):
        n = len(runs[v])
        out.append((v, n, sum(r.status != "COMPLETED" for r in runs[v]) / n, friction[v] / n, friction[v]))
    return out


def _version_regression(w: Window) -> Finding | None:
    stats = _version_stats(w)
    if len(stats) < 2:
        return None
    (old, _, old_bad, old_f, _), (new, n, new_bad, new_f, new_total) = stats[-2], stats[-1]
    worse = new_bad - old_bad >= VERSION_RATE_JUMP
    rougher = new_total >= VERSION_FRICTION_MIN and new_f >= VERSION_FRICTION_X * old_f
    if not (worse or rougher):
        return None
    say = lambda v, bad, f: f"{v}: {bad:.0%} of runs not completed, {f:.1f} friction events a run"
    return _finding(
        "version_regression",
        n,
        [_ev("newer", "raw", say(new, new_bad, new_f)), _ev("older", "raw", say(old, old_bad, old_f))],
    )


DEGRADED = (
    "warm_start_fallback",
    "probe_failed",
    "run_cases_budget",
    "pi_subagent_failed",
    "pi_model_fallback",  # from Pi before 0.41, which fell back to the session's model
    "pi_subagent_config_error",  # Pi refused an agent's model or effort before starting it
)


def _browser_degradation(w: Window) -> Finding | None:
    rows = [e for e in _notices(w, *DEGRADED) if e.get("status") != "aborted"]  # a subagent the user stopped
    fallback = _notices(w, "pw_client_fallback")
    if not fallback and len(rows) < REPEAT:
        return None
    return _finding(
        "browser_degradation",
        len(rows) + len(fallback),
        _counted(Counter(str(e.get("kind")) for e in rows + fallback), "raw")
        + [_ev("said", "excerpt", d) for d in _samples(rows + fallback, "detail")],
    )


def _audit_quality_gaps(w: Window) -> Finding | None:
    rows = [s for s in w.summaries if _num(s.get("audit_issues")) > 0 and s.get("mode") != "map"]
    if len(rows) < REPEAT:
        return None
    return _finding(
        "audit_quality_gaps",
        len(rows),
        [_ev(f"{int(_num(s.get('audit_issues')))} issue(s)", "run", s.get("run")) for s in rows[:SAMPLES]],
    )


def _slow_permission_checks(w: Window) -> Finding | None:
    def slow(s: JsonObj) -> bool:
        wait, share = (
            _num(s.get("unapproved_s")),
            _num(s.get("unapproved_s")) / max(1.0, _num(s.get("approved_s")) + _num(s.get("unapproved_s"))),
        )
        return (wait >= SLOW_WAIT_S and share >= SLOW_WAIT_SHARE) or _num(s.get("unapproved")) >= SLOW_CALLS

    rows = [s for s in w.summaries if isinstance(s.get("calls"), int) and s.get("host") != "pi" and slow(s)]
    if not rows:
        return None
    words = sum((Counter(s["blockers"]) for s in rows if isinstance(s.get("blockers"), dict)), Counter())
    return _finding(
        "slow_permission_checks",
        len(rows),
        [
            _ev(
                "waited",
                "raw",
                f"{sum(_num(s.get('unapproved_s')) for s in rows):.0f}s over {int(sum(_num(s.get('unapproved')) for s in rows))} call(s) in {len(rows)} run(s)",
            )
        ]
        + _counted(words, "blocker", "held {n} call(s)"),
    )


def _slow_or_flaky_verbs(w: Window) -> Finding | None:
    total = sum(v["s"] for v in w.verbs.values()) or 1.0
    slow = [
        k
        for k, v in w.verbs.items()
        if k not in COMPOSITE_VERBS
        and v["s"] >= SLOW_VERB_S
        and v["s"] >= SLOW_VERB_SHARE * total
        and v["s"] >= SLOW_VERB_MEAN * max(1, v["n"])
    ]
    flaky = [k for k, v in w.verbs.items() if v["n"] >= FLAKY_N and v["fail"] >= FLAKY_SHARE * v["n"]]
    if not (slow or flaky):
        return None
    say = lambda k: f"{w.verbs[k]['n']} calls, {w.verbs[k]['s']:.0f}s, {w.verbs[k]['fail']} failed"
    return _finding(
        "slow_or_flaky_verbs",
        len(set(slow + flaky)),
        [_ev(f"slow: {say(k)}", "raw", k) for k in slow[:SAMPLES]]
        + [_ev(f"flaky: {say(k)}", "raw", k) for k in flaky[:SAMPLES]],
    )


def _token_price_cliff(w: Window) -> Finding | None:
    last = {(str(e.get("role") or ""), str(e.get("agent") or "")): e for e in w.by_type["agent_usage"]}.values()
    over = sum(int(_num(e.get("over_100k"))) for e in last)
    reqs = sum(int(_num(e.get("requests"))) for e in last)
    cached = sum(_num(e.get("cache_read")) for e in last)
    prompt = sum(_num(e.get(k)) for e in last for k in ("input", "cache_read", "cache_write"))
    low_cache = reqs >= CACHE_REQUESTS and cached < CACHE_SHARE * max(1.0, prompt)
    if not (over or low_cache):
        return None
    evidence = [_ev("requests over 100K prompt tokens", "raw", f"{over} of {reqs}")] if over else []
    if low_cache:
        evidence.append(
            _ev("prompt read from the cache", "raw", f"{cached / max(1.0, prompt):.0%} over {reqs} requests")
        )
    return _finding(
        "token_price_cliff",
        over or reqs,
        evidence + [_ev("peak prompt", "raw", f"{max(int(_num(e.get('peak_prompt'))) for e in last):,}")],
    )


def _browser_output_bloat(w: Window) -> Finding | None:
    """Runs whose browser output filled the prompt (workspace.browser_totals): BLOAT_INLINE whole-page snapshots, an
    output of BLOAT_BYTES, or BLOAT_IMAGES images read. A summary from before these totals has none."""

    def said(s: JsonObj) -> list[str]:
        sn = s.get("snapshots")
        inline, most, images = (
            int(_num(sn.get("inline"))) if isinstance(sn, dict) else 0,
            int(_num(s.get("pw_max_bytes"))),
            int(_num(s.get("image_reads"))),
        )
        return [
            *([f"{inline} inline snapshots"] if inline >= BLOAT_INLINE else []),
            *([f"one browser output of {most:,} bytes"] if most >= BLOAT_BYTES else []),
            *([f"{images} image reads"] if images >= BLOAT_IMAGES else []),
        ]

    rows = [(s, said(s)) for s in w.summaries if s.get("mode") != "map"]
    rows = [(s, why) for s, why in rows if why]
    if not rows:
        return None
    return _finding(
        "browser_output_bloat",
        len(rows),
        [_ev(", ".join(why), "run", s.get("run")) for s, why in rows[:SAMPLES]],
    )


def _file_lint_friction(w: Window) -> Finding | None:
    rows = [e for e in w.by_type["nudge"] if e.get("kind") in ("file_lint", "code_map_lint")]
    kinds = Counter(str(e.get("file_kind") or ("code-map" if e.get("kind") == "code_map_lint" else "?")) for e in rows)
    hits = [(k, n) for k, n in kinds.most_common() if n >= REPEAT]
    if not hits:
        return None
    return _finding(
        "file_lint_friction",
        sum(n for _, n in hits),
        [_ev(f"{n} time(s)", "raw", k) for k, n in hits[:SAMPLES]]
        + [_ev("said", "lint", d) for d in _samples(rows, "detail")],
    )


def _user_and_agent_feedback(w: Window) -> Finding | None:
    notes = w.by_type["user_note"] + w.by_type["agent_note"]
    urgent = [e for e in w.by_type["user_note"] if e.get("kind") == "bug" or e.get("severity") == "high"]
    if not urgent and len(notes) < REPEAT:
        return None
    return _finding(
        "user_and_agent_feedback",
        len(notes),
        [_ev("bug or high", "text", t) for t in _samples(urgent, "text")]
        + [_ev("note", "text", t) for t in _samples([e for e in notes if e not in urgent], "text")],
    )


RULES: tuple[Callable[[Window], Finding | None], ...] = (
    _hook_errors,
    _missing_run_files,
    _bounce_unresolved,
    _ingest_or_report_failures,
    _browser_close_hung,
    _recurring_session_expiry,
    _build_detection_broken,
    _recurring_cli_errors,
    _log_integrity,
    _incomplete_or_blocked_runs,
    _route_failure_hotspot,
    _recurring_tool_failures,
    _recurring_denials,
    _recurring_stop_bounces,
    _version_regression,
    _browser_degradation,
    _audit_quality_gaps,
    _slow_permission_checks,
    _slow_or_flaky_verbs,
    _token_price_cliff,
    _browser_output_bloat,
    _file_lint_friction,
    _user_and_agent_feedback,
)


def analyze(events: list[JsonObj], *, bad_lines: int = 0, cursor_evicted: bool = False) -> Analysis:
    """The window `events` (the parsed log, oldest first) as runs and findings: a confirmed problem first, then by how
    much evidence each has. A clean window has none."""
    fails, shadowed = dedup_tool_fails(events)
    kept = [e for e in events if e.get("type") != "tool_fail"] + fails
    by_type: dict[str, list[JsonObj]] = defaultdict(list)
    for e in kept:
        by_type[str(e.get("type"))].append(e)
    summaries = by_type["run_summary"]
    w = Window(by_type, summaries, correlate_runs(kept), verb_totals(summaries), bad_lines, cursor_evicted)
    found = [f for f in (rule(w) for rule in RULES) if f is not None]
    found.sort(key=lambda f: (TIERS.index(f.tier), -f.count, f.code))
    tss = sorted(str(e["ts"]) for e in events if e.get("ts"))
    return Analysis(
        total_events=len(events),
        deduped_tool_fails=shadowed,
        bad_lines=bad_lines,
        cursor_evicted=cursor_evicted,
        versions=sorted({str(e.get("v") or core.UNKNOWN) for e in events}, key=_semver),
        hosts=dict(Counter(str(e.get("host") or "claude-code") for e in events)),
        window=(tss[0], tss[-1]) if tss else ("", ""),
        denials=len(by_type["denial"]),
        holds=dict(Counter(str(e.get("held") or "?") for e in by_type["hold"]).most_common()),
        runs=w.runs,
        findings=found,
        verb_totals=w.verbs,
    )


# ---------- output ----------
def notable(runs: list[RunProfile]) -> list[RunProfile]:
    """The runs worth a line of their own: not COMPLETED, long, or with friction."""
    return [
        r
        for r in runs
        if r.status != "COMPLETED" or r.turns >= NOTABLE_TURNS or sum(r.friction.values()) >= NOTABLE_FRICTION
    ]


def to_dict(analysis: Analysis) -> JsonObj:
    """analyze()'s result as JSON (`qa-mem plugin-log analyze --json`): summary, findings, notable runs, verbs."""
    a = analysis
    return {
        "summary": {
            "total_events": a.total_events,
            "runs": len(a.runs),
            "deduped_tool_fails": a.deduped_tool_fails,
            "bad_lines": a.bad_lines,
            "cursor_evicted": a.cursor_evicted,
            "versions": a.versions,
            "hosts": a.hosts,
            "window": list(a.window),
            "denials": a.denials,
            "holds": a.holds,
            "findings": {t: sum(1 for f in a.findings if f.tier == t) for t in TIERS},
        },
        "findings": [dict(vars(f)) for f in a.findings],
        "notable_runs": [dict(vars(r)) for r in notable(a.runs)],
        "verbs": a.verb_totals,
    }


def findings_md(findings: list[Finding], show: Callable[[JsonObj], str], level: int = 2) -> list[str]:
    """Markdown of the findings by tier (an empty tier left out): headings at `level`, each finding's evidence as
    `show` renders a value (the digest: anonymized), and what to do."""
    lines: list[str] = []
    for tier in TIERS:
        mine = [f for f in findings if f.tier == tier]
        if not mine:
            continue
        lines += ["", f"{'#' * level} {TIER_TITLES[tier]}"]
        for f in mine:
            lines += ["", f"{'#' * (level + 1)} {f.title} (×{f.count})", f"`{f.code}`, {f.category}", ""]
            lines += [f"- {e['label']}: {show(e)}" for e in f.evidence]
            lines += ["", f"**What to do:** {f.suggestion}"]
    return lines


def _plain(e: JsonObj) -> str:
    v = " ".join(str(e.get("value") if e.get("value") is not None else "").split())
    return f"`{v}`" if e.get("kind") in ("cmd", "route", "run", "blocker") else v


def render_local(analysis: Analysis) -> str:
    """`qa-mem plugin-log analyze`: the findings in plain Markdown, as logged (secrets were scrubbed on write; routes
    and run names stay: this never leaves the machine), then the notable runs."""
    a, tiers = analysis, Counter(f.tier for f in analysis.findings)
    lines = [
        "# qa-sdet plugin log analysis",
        "",
        f"- **Window:** {a.window[0] or '?'} to {a.window[1] or '?'} ({a.total_events} events, {len(a.runs)} runs)",
        f"- **Plugin version(s):** {', '.join(a.versions) or '?'}; **hosts:** "
        + (", ".join(f"{h} {n}" for h, n in sorted(a.hosts.items())) or "none"),
        f"- **Health:** {tiers['confirmed']} confirmed problem(s), {tiers['suspected']} suspected issue(s), "
        f"{tiers['opportunity']} improvement opportunity(ies)",
    ]
    if a.denials or a.holds:
        kinds = ", ".join(f"`{k}` {n}" for k, n in a.holds.items())
        lines.append(
            f"- **Guard:** {a.denials} denial(s), {sum(a.holds.values())} hold(s)" + (f" ({kinds})" if kinds else "")
        )
    if a.bad_lines:
        lines.append(f"- **Malformed log lines skipped:** {a.bad_lines}")
    if a.cursor_evicted:
        lines.append("- **Log trimmed before export:** events since the last export may have been dropped")
    if a.deduped_tool_fails:
        lines.append(
            f"- **Counted once:** {a.deduped_tool_fails} failed `qa-mem` call(s) logged as both a tool and a CLI error"
        )
    if not a.findings:
        lines += ["", "No findings: nothing in this window calls for a change."]
    lines += findings_md(a.findings, _plain)
    return "\n".join(lines + _runs_table(notable(a.runs))) + "\n"


def _runs_table(runs: list[RunProfile]) -> list[str]:
    if not runs:
        return []
    out = ["", "## Notable Runs", "", "| Run | Route | Status | Stop | Turns | Dur | Friction | Notices |"]
    out.append("|---|---|---|---|---:|---:|---|---|")
    for r in runs[:15]:
        friction = ", ".join(f"{k} {n}" for k, n in sorted(r.friction.items())) or "-"
        out.append(
            f"| `{r.run}` {r.slug} | `{r.route or '?'}` | {r.status} | {r.stop_reason or r.block_scope or '-'} "
            f"| {r.turns} | {r.duration_s}s | {friction} | {', '.join(dict.fromkeys(r.anomalies)) or '-'} |"
        )
    return out


def analyze_project(project: Path, *, since: str | None = None, as_json: bool = False) -> str:
    """`qa-mem plugin-log analyze`: the project's whole log (or the events since `since`: plugin_log.parse_since)
    analyzed, as Markdown or JSON. It also says when the export cursor's line was trimmed away."""
    import json

    home = core.qa_out_of(project)
    items, bad = plugin_log.read_events(home)
    selected, _ = plugin_log.filter_window(items, home, all_events=not since, since=since)
    evicted = plugin_log.filter_window(items, home)[1]
    analysis = analyze([d for _, d in selected], bad_lines=bad, cursor_evicted=evicted)
    return json.dumps(to_dict(analysis), indent=2, ensure_ascii=False) + "\n" if as_json else render_local(analysis)
