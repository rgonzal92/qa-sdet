"""Live prechecks (GLOSSARY: Live check, Precheck; ADR 0005, ADR 0013): read-only verification of live app state
before approvals are asked. Owns `.data/precheck.json` (written only through `qa-mem precheck-record` and `page-start`
in precheck mode), coordinator-recorded `BLOCKED (blocked_by: precheck)` cases in `.data/run-precheck.json`
(`qa-mem precheck-block`), window/TTL freshness evaluation, and the dispatch gate's live-check refusals. Imports only
core, plan_file, run_folder, approvals, scrub and workspace."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import approvals, core, plan_file, run_folder, scrub, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Sequence
    from datetime import tzinfo

    from .contracts import JsonObj


CHECK_STATUSES = ("pass", "fail", "error")
OVERRIDE_ACCEPT_BLOCKED = "accept_blocked"  # case.precheck_override: user chose to run read-only and accept BLOCKED
WINDOW_LEAD_MINUTES = 60  # a precheck taken >60 min before an approved window's start is stale
DEFAULT_TTL_HOURS = 4  # a non-windowed precheck older than this (or from an earlier UTC day) is stale
SINGLE_ACTION_WINDOW_MINUTES = 5  # shortest practical window for a single live action after read-only prep
MULTI_STEP_WINDOW_MINUTES = 10  # multi-step live workflow, multiple cases, or a task due during the run
DEFAULT_WINDOW_MINUTES = SINGLE_ACTION_WINDOW_MINUTES
MIN_WINDOW_MINUTES = 5  # floor below which even a prepared live run will likely run out before teardown
WINDOW_STEP_MINUTES = 5  # round proposed window starts to clean 5-minute marks
WINDOW_LEAD_MIN = 2  # minimum lead minutes from now before a proposed window starts
SKIP_LABEL = "Skip: run read-only, accept BLOCKED"
NO_WINDOW_LABEL = "n/a (saved-record change)"  # non-windowed config/record CRUD (GLOSSARY: Saved-record change)

_IANA_TZ_RE = re.compile(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+)*")
_RULES_IANA_RE = re.compile(r"\b([A-Za-z]+/[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)?)\b")
_RULES_TZ_LABEL_RE = re.compile(r"\b(?:time\s*zone|tz)\s*[:=]\s*([A-Za-z_]+(?:/[A-Za-z0-9_+-]+)*)\b", re.I)
_DIRECT_LIVE_EFFECT_RE = re.compile(
    r"\b(?:quick|live|direct|field|device)\s+commands?\b"
    r"|\b(?:issue|execute|run|dispatch|send)\s+(?:an?\s+|the\s+)?(?:quick|live|device|control)\s+commands?\b"
    r"|\b(?:upload|download|push|flash|sync|resync)\w*\s+(?:to|from|on|onto)\s+(?:a\s+|the\s+)?(?:device|controller|receiver|unit|field)\b"
    r"|\b(?:device|controller|receiver|firmware)\s+(?:upload|download|sync|command)\b"
    r"|\b(?:control|operating|flash|override|manual)\s*[- ]?mode\b"
    r"|\b(?:live\s+device\s+effect|field\s+effect|hardware\s+effect)\b"
    # a task the run creates and runs, and a command sent to a device (found in real use: read as a saved record)
    r"|\b(?:create|add)\w*\s+and\s+(?:run|execute|trigger|fire)\w*\s+(?:an?\s+|the\s+)?(?:scheduled?\s+)?(?:task|schedule|job)s?\b"
    r"|\bcommands?\s+(?:to|on)\s+(?:an?\s+|the\s+)?(?:device|controller|receiver|unit)s?\b",
    re.I,
)
_DUE_DURING_RUN_RE = re.compile(
    r"\b(?:due|fires?|firing|triggers?|runs?|executes?)\b[^.;]{0,40}\b(?:during|inside|within|in)\s+(?:the\s+)?(?:approved\s+)?(?:run|window|test)\b"
    r"|\bcomes?\s+due\b"
    r"|\b(?:tasks?\s+due|scheduled\s+task[^.;]{0,30}\bdue)\b",
    re.I,
)
_NOT_DUE_RE = re.compile(
    r"\b(?:not\s+due|never\s+due|non[- ]?due)\b"
    r"|\b(?:inactive|not\s+active)\s+(?:scheduled?\s+)?(?:task|schedule|job|rule)s?\b"
    r"|\b(?:scheduled?\s+)?(?:task|schedule|job|rule)s?\s+(?:is\s+|are\s+)?(?:inactive|not\s+active)\b"
    r"|\bnot\s+(?:scheduled|running|firing|executing)\s+(?:during|inside|within)\b"
    r"|\b(?:plain\s+delet\w*|saved[- ]record\s+change|config(?:uration)?\s+change)\b",
    re.I,
)
_SAVED_CRUD_RE = re.compile(
    r"\b(?:create|add|edit|update|modify|delete|remove|save)\s+(?:a\s+|an\s+|the\s+|one\s+|saved\s+|stored\s+|existing\s+|temporary\s+|test\s+)*"
    r"(?:saved\s+)?(?:scheduler?\s+task|schedule\s+task|scheduled\s+task|schedule|task|record|rule|config|configuration|fixture|entry)\b",
    re.I,
)
_OBS_WINDOW_CONFLICT_RE = re.compile(
    r"\b(?:tasks?\s+due|due\s+(?:in|during|inside|at)\b|conflict[- ]free\s+(?:window|slot)|busy\s+(?:window|slot))\b",
    re.I,
)

_WINDOW_PARAM_RE = re.compile(
    r"\b(?:window|time[_ -]?window|approved[_ -]?window|time[_ -]?slot|slot|time[_ -]?interval|schedule[_ -]?window)\b",
    re.I,
)
_ISO_TS_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:T(\d{1,2}:\d{2}(?::\d{2})?)(Z|[+-]\d{2}:?\d{2})?"
    r"| (\d{1,2}:\d{2}:\d{2})(Z|\s+UTC|[+-]\d{2}:?\d{2})?"
    r"| (\d{1,2}:\d{2})(Z|\s+UTC|\+\d{2}:?\d{2})?)",
    re.I,
)
_ISO_SEP_RE = re.compile(r"^(?:to|through|until|and|[-–—/]|[.]{2})$", re.I)
_TRAILING_OFFSET_RE = re.compile(r"^\s*(Z|UTC|[+-]\d{2}:?\d{2})(?![:\d])", re.I)
_RULE_CLOCK_RANGE_RE = re.compile(r"\b(\d{1,2}:\d{2})\s*(?:to|and|[-–—]|through)\s*(\d{1,2}:\d{2})\b", re.I)
_DATE_CLOCK_RANGE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2})\s*(?:to|[-–—]|through)\s*(?:(\d{4}-\d{2}-\d{2})[T ])?(\d{1,2}:\d{2})\s*(Z|UTC|[+-]\d{2}:?\d{2})?",
    re.I,
)
_CLOCK_RANGE_RE = re.compile(
    r"\b(\d{1,2}:\d{2})\s*(?:to|[-–—]|through)\s*(\d{1,2}:\d{2})\s*(Z|UTC|[+-]\d{2}:?\d{2})?\b",
    re.I,
)
_SINGLE_DUE_RE = re.compile(
    r"\b(?:due|scheduled|fires?|runs?|starts?|executes?|triggers?)\s+(?:at\s+)?(\d{1,2}:\d{2})\s*(Z|UTC|[+-]\d{2}:?\d{2})?\b",
    re.I,
)
_ALWAYS_BUSY_RE = re.compile(
    r"\b(?:always(?:[- ]due)?|all[- ]day|24\s*/\s*7|continuous(?:ly)?|non[- ]?stop|every\s+(?:minute|second|5\s*min)|"
    r"no\s+(?:free|open|clear|task[- ]free)\s+(?:window|slot)|targets?\s+[^.;]{0,60}\s+all[- ]day|"
    r"runs?\s+(?:24\s*hours?|all[- ]day|continuously)|entire\s+day)\b",
    re.I,
)
_BLACKOUT_LINE_RE = re.compile(
    r"\b(?:no|avoid|do\s+not|don'?t|never|blackout|freeze|forbid\w*|prohibit\w*)\b[^.;\n]*?"
    r"(\d{1,2}:\d{2})\s*(?:to|and|[-–—]|through)\s*(\d{1,2}:\d{2})",
    re.I,
)
_ALLOWED_HOURS_RE = re.compile(
    r"\b(?:between|from|allowed|permitted|window|hours?|only\s+(?:between|from|during))\b[^.;\n]*?"
    r"(\d{1,2}:\d{2})\s*(?:to|and|[-–—]|through)\s*(\d{1,2}:\d{2})",
    re.I,
)
_NO_BEFORE_RE = re.compile(r"\b(?:no|do\s+not|don'?t|never)\b[^.;\n]*?\bbefore\s+(\d{1,2}:\d{2})\b", re.I)
_NO_AFTER_RE = re.compile(r"\b(?:no|do\s+not|don'?t|never)\b[^.;\n]*?\bafter\s+(\d{1,2}:\d{2})\b", re.I)
_ONLY_AFTER_RE = re.compile(r"\bonly\s+after\s+(\d{1,2}:\d{2})\b", re.I)
_ONLY_BEFORE_RE = re.compile(r"\bonly\s+before\s+(\d{1,2}:\d{2})\b", re.I)
_MAX_DUR_RE = re.compile(
    r"\b(?:at\s+most|max(?:imum)?|up\s+to|no\s+longer\s+than|<=?)\s*(\d+)\s*(min(?:ute)?s?|h(?:our)?s?)\b",
    re.I,
)
_MIN_DUR_RE = re.compile(r"\b(?:at\s+least|min(?:imum)?)\s*(\d+)\s*(min(?:ute)?s?|h(?:our)?s?)\b", re.I)
_WEEKDAYS_RE = re.compile(
    r"\b(?:weekdays?\s+only|monday\s*(?:to|through|[-–—])\s*friday|mon\s*[-–—]\s*fri|"
    r"no\s+weekends?|business\s+days?\s+only)\b",
    re.I,
)
_ENTITY_HINT_RE = re.compile(
    r"qa-sdet-[\w.-]+|'([^']{2,60})'|\"([^\"]{2,60})\"|\b(?:device|receiver|group|tenant|schedule|task|zone|agency)"
    r"\s+[A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*\b",
    re.I,
)


@core.record
class LiveCheck:
    """One declared live check on a plan case (`cases[].live_checks[]`)."""

    case_id: str  # the owning case's id (TC-1)
    index: int  # 1-based position in the case's live_checks list
    route: str  # the page route where the read-only check runs
    check: str  # what to inspect read-only
    expect: str  # what observed state means pass
    tenant: str = ""  # optional tenant to inspect (non-default requires read-only confirmation)
    malformed: str = ""  # non-empty when the entry is missing required fields or wrong type


@core.record
class CheckResult:
    """One recorded live-check outcome stored in `.data/precheck.json`."""

    case_id: str
    index: int
    route: str
    check: str
    expect: str
    status: str  # pass, fail or error
    observed: str  # what the precheck explorer observed
    checked_at: str  # UTC ISO timestamp (`YYYY-MM-DDTHH:MM:SSZ`)
    build: str = ""
    tenant: str = ""
    run_id: str = ""
    busy: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()


@core.record
class PrecheckDoc:
    """`.data/precheck.json` as loaded leniently (`load`)."""

    status: str  # "", "ok", or "blocked"
    block_scope: str  # browser, session, page, or ""
    summary: str
    build: str
    checks: list[CheckResult]
    timezone: str = ""  # observed agency/tenant IANA timezone (`--tz` on precheck-record)
    unreadable: str = ""  # non-empty if precheck.json exists on disk but could not be read/parsed


@core.record
class CheckEval:
    """Evaluation of one declared LiveCheck against `.data/precheck.json` and the current clock/window."""

    item: LiveCheck
    result: CheckResult | None
    state: str  # pass, fail, error, missing, stale
    reason: str  # plain-English explanation when state != "pass", else observed text


@core.record
class RecordInput:
    """Input for `qa-mem precheck-record`."""

    case_id: str
    index: int
    status: str
    observed: str
    tenant: str = ""
    build: str = ""
    run_id: str = ""
    busy: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()
    timezone: str = ""


@core.record
class WindowRules:
    """Time-window constraints extracted from `qa-rules.md` for `compute_window`."""

    allowed_start: tuple[int, int] | None = None
    allowed_end: tuple[int, int] | None = None
    blackouts: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = ()
    max_minutes: int | None = None
    min_minutes: int | None = None
    weekdays_only: bool = False
    notes: tuple[str, ...] = ()


def load_zone(name: str) -> ZoneInfo | None:
    """Load an IANA timezone via stdlib `zoneinfo.ZoneInfo`, or None when invalid/unknown."""
    s = workspace.flat(name)
    if not s or not _IANA_TZ_RE.fullmatch(s):
        return None
    try:
        return ZoneInfo(s)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return None


def extract_rules_timezone(rules: str) -> str:
    """First valid IANA timezone named in `qa-rules.md` (either `Area/Location` or `timezone: <IANA>`), or ''."""
    for raw in rules.splitlines():
        line = workspace.flat(plan_file.RULE_BULLET_RE.sub("", raw))
        if not line:
            continue
        for m in _RULES_TZ_LABEL_RE.finditer(line):
            if zi := load_zone(m.group(1)):
                return zi.key
        for m in _RULES_IANA_RE.finditer(line):
            if zi := load_zone(m.group(1)):
                return zi.key
    return ""


def resolve_timezone(
    tz: str = "",
    run_dir: str | Path | None = None,
    rules: str = "",
    cfg: JsonObj | None = None,
) -> tuple[ZoneInfo | None, str]:
    """3-tier agency timezone resolution: (1) explicit `--tz` or observed `.data/precheck.json` timezone,
    (2) optional `timezone` in config.json or an IANA zone named in `qa-rules.md`, (3) None (OS local fallback)."""
    if explicit := workspace.flat(tz):
        zi = load_zone(explicit)
        if zi is None:
            raise core.BadInput(f"invalid timezone {explicit!r}: use an IANA name like America/Chicago")
        return zi, zi.key
    if run_dir is not None:
        doc = load(run_dir)
        if doc.timezone and (zi := load_zone(doc.timezone)):
            return zi, zi.key
    conf = core.config() if cfg is None else cfg
    if isinstance(conf, dict) and (cfg_tz := workspace.flat(conf.get("timezone"))) and (zi := load_zone(cfg_tz)):
        return zi, zi.key
    if rules and (r_tz := extract_rules_timezone(rules)) and (zi := load_zone(r_tz)):
        return zi, zi.key
    return None, ""


def is_window_param(key: str) -> bool:
    """Whether an approval parameter name represents a time window."""
    return bool(_WINDOW_PARAM_RE.search(key))


def is_live_device_effect(text: str) -> bool:
    """Whether `text` describes a live device effect (GLOSSARY: Live device effect) that requires a time window."""
    if _DIRECT_LIVE_EFFECT_RE.search(text):
        return True
    return bool(_DUE_DURING_RUN_RE.search(_NOT_DUE_RE.sub(" ", text)))


def is_non_due_saved_record_change(text: str) -> bool:
    """Whether `text` describes a saved-record change not due during the run (GLOSSARY: Saved-record change)."""
    if is_live_device_effect(text):
        return False
    if _NOT_DUE_RE.search(text):
        return True
    return bool(_SAVED_CRUD_RE.search(text))


def _trailing_zone(tail: str, default_tz: tzinfo) -> tzinfo:
    if (m := re.match(r"^\s*\(?([A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+)\)?", tail)) and (zi := load_zone(m.group(1))):
        return zi
    return default_tz


def _trailing_tz(tail: str, default_tz: tzinfo) -> tzinfo:
    if m := _TRAILING_OFFSET_RE.match(tail):
        return _tz_from_token(m.group(1), default_tz)
    return _trailing_zone(tail, default_tz)


def _parse_utc(ts: str) -> datetime | None:
    """Parse an ISO timestamp string to timezone-aware UTC datetime, or None."""
    s = workspace.flat(ts)
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _tz_from_token(tok: str | None, default_tz):
    if not tok:
        return default_tz
    u = tok.strip().upper()
    if u in ("Z", "UTC"):
        return UTC
    raw = u if ":" in u else f"{u[:3]}:{u[3:]}"
    try:
        return datetime.fromisoformat(f"2000-01-01T00:00{raw}").tzinfo or default_tz
    except ValueError:
        return default_tz


def _hm(val: str) -> tuple[int, int] | None:
    h_s, _, m_s = val.partition(":")
    try:
        h, m = int(h_s), int(m_s)
    except ValueError:
        return None
    return (h, m) if 0 <= h <= 23 and 0 <= m <= 59 else None


def parse_window(text: str, ref_now: datetime) -> tuple[datetime, datetime] | None:
    """Parse a deterministic time window from an approval parameter value into UTC `(start, end)`, or None.
    Supports ISO timestamps (`2026-12-08T14:00Z to 2026-12-08T14:15Z`), dated ranges (`2026-12-08 14:00-14:15`),
    and same-day clock ranges (`14:00-14:15`, interpreted in `ref_now`'s timezone unless Z/UTC/offset is given)."""
    s = workspace.flat(text)
    if not s:
        return None
    base_tz = ref_now.tzinfo or UTC
    isos = list(_ISO_TS_RE.finditer(s))
    if len(isos) >= 2 and _ISO_SEP_RE.fullmatch(s[isos[0].end() : isos[1].start()].strip()):
        m1, m2 = isos[0], isos[1]
        tz1 = m1.group(3) or m1.group(5) or m1.group(7)
        tz2 = m2.group(3) or m2.group(5) or m2.group(7)
        fallback_tz = _tz_from_token(tz2 or tz1, _trailing_tz(s[m2.end() :], base_tz))
        pts: list[datetime] = []
        for iso_m in (m1, m2):
            d_s = iso_m.group(1)
            t_s = iso_m.group(2) or iso_m.group(4) or iso_m.group(6)
            tz_tok = iso_m.group(3) or iso_m.group(5) or iso_m.group(7)
            tz = _tz_from_token(tz_tok, fallback_tz)
            parts = [int(p) for p in t_s.split(":")]
            try:
                y, mo, da = map(int, d_s.split("-"))
                pts.append(
                    datetime(y, mo, da, parts[0], parts[1], parts[2] if len(parts) > 2 else 0, tzinfo=tz).astimezone(
                        UTC
                    )
                )
            except ValueError:
                return None
        return (pts[0], pts[1]) if pts[1] >= pts[0] else None
    if m := _DATE_CLOCK_RANGE_RE.search(s):
        d1, t1, d2, t2, tz_tok = m.groups()
        hm1, hm2 = _hm(t1), _hm(t2)
        if hm1 and hm2:
            tz = _tz_from_token(tz_tok, base_tz) if tz_tok else _trailing_zone(s[m.end() :], base_tz)
            try:
                y1, mo1, da1 = map(int, d1.split("-"))
                y2, mo2, da2 = map(int, (d2 or d1).split("-"))
                start = datetime(y1, mo1, da1, hm1[0], hm1[1], tzinfo=tz)
                end = datetime(y2, mo2, da2, hm2[0], hm2[1], tzinfo=tz)
                if not d2 and end < start:
                    end += timedelta(days=1)
                if end < start:
                    return None
                return start.astimezone(UTC), end.astimezone(UTC)
            except ValueError:
                return None
    if m := _CLOCK_RANGE_RE.search(s):
        t1, t2, tz_tok = m.groups()
        hm1, hm2 = _hm(t1), _hm(t2)
        if hm1 and hm2:
            tz = _tz_from_token(tz_tok, base_tz) if tz_tok else _trailing_zone(s[m.end() :], base_tz)
            local_now = ref_now.astimezone(tz)
            start = local_now.replace(hour=hm1[0], minute=hm1[1], second=0, microsecond=0)
            end = local_now.replace(hour=hm2[0], minute=hm2[1], second=0, microsecond=0)
            if end < start:
                end += timedelta(days=1)
            return start.astimezone(UTC), end.astimezone(UTC)
    return None


def window_duration_minutes(text: str, ref_now: datetime | None = None) -> int | None:
    """Duration in minutes of a parseable window string, or None when unparseable."""
    win = parse_window(text, ref_now or datetime.now().astimezone())
    if win is None:
        return None
    return round((win[1] - win[0]).total_seconds() / 60)


def task_window_minutes(
    plan: JsonObj,
    cases: Sequence[str],
    item: approvals.ApprovalItem | None = None,
) -> int:
    """Shortest practical live-effect window for these cases: 5 min for a single quick action, 10 min for multiple
    cases, a multi-step workflow (6+ steps), or a case that waits for a scheduled task coming due during the run."""
    if len(cases) > 1:
        return MULTI_STEP_WINDOW_MINUTES
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    parts: list[str] = [item.summary] if item and item.summary else []
    for cid in cases:
        c = by_case.get(cid)
        if not c:
            continue
        if len(plan_file.texts(c.get("steps"))) >= 6:
            return MULTI_STEP_WINDOW_MINUTES
        parts.append(plan_file.text(c.get("title")))
        parts.append(plan_file.text(c.get("steps")))
    if _DUE_DURING_RUN_RE.search(_NOT_DUE_RE.sub(" ", " ".join(parts))):
        return MULTI_STEP_WINDOW_MINUTES
    return SINGLE_ACTION_WINDOW_MINUTES


def short_window_warning(text: str, ref_now: datetime | None = None) -> str:
    """Warning text when `text` names a window shorter than `MIN_WINDOW_MINUTES` (5 min), else ''."""
    mins = window_duration_minutes(text, ref_now)
    if mins is None or mins >= MIN_WINDOW_MINUTES:
        return ""
    return (
        f"window ({workspace.flat(text)}) is {mins} min, under the {MIN_WINDOW_MINUTES}-min realistic explorer "
        "runtime and will likely run out before the run finishes"
    )


def _case_windows(plan: JsonObj, case_id: str, ref_now: datetime) -> list[tuple[datetime, datetime, str]]:
    """Every parseable window `(start_utc, end_utc, raw)` declared in `approvals.items` covering `case_id`."""
    out: list[tuple[datetime, datetime, str]] = []
    for item in approvals.read(plan).items:
        if item.status == "declined" or (item.cases and case_id not in item.cases):
            continue
        for k, v in item.parameters.items():
            if not v or approvals.is_placeholder(v):
                continue
            if not _WINDOW_PARAM_RE.search(k):
                continue
            if win := parse_window(v, ref_now):
                out.append((win[0], win[1], v))
    return out


# ---------- reading plan live_checks ----------
def plan_checks(
    plan: JsonObj,
    case_ids: Iterable[str] | None = None,
    routes: Iterable[str] | None = None,
) -> list[LiveCheck]:
    """Every `live_checks` entry declared on `plan`'s cases, optionally filtered to `case_ids` and/or `routes`
    (matched by `core.route_key`, so shell/module route spellings match)."""
    want_ids = None if case_ids is None else {workspace.flat(x) for x in case_ids}
    want_keys = None if routes is None else {core.route_key(r) for r in routes if workspace.flat(r)}
    out: list[LiveCheck] = []
    for c in plan_file.entries(plan, "cases"):
        cid = workspace.flat(c.get("id"))
        if not cid or (want_ids is not None and cid not in want_ids):
            continue
        raw = c.get("live_checks")
        if raw is None:
            continue
        if not isinstance(raw, list):
            out.append(LiveCheck(cid, 0, "", "", "", "", "`live_checks` must be a list of objects"))
            continue
        for idx, entry in enumerate(raw, 1):
            if not isinstance(entry, dict):
                out.append(LiveCheck(cid, idx, "", "", "", "", f"`live_checks[{idx}]` must be an object"))
                continue
            route = workspace.flat(entry.get("route"))
            chk = workspace.flat(entry.get("check"))
            exp = workspace.flat(entry.get("expect"))
            tenant = workspace.flat(entry.get("tenant"))
            missing = [f for f, v in (("route", route), ("check", chk), ("expect", exp)) if not v]
            bad = f"`live_checks[{idx}]` missing {', '.join(missing)}" if missing else ""
            if want_keys is not None and (not route or core.route_key(route) not in want_keys):
                continue
            out.append(LiveCheck(cid, idx, route, chk, exp, tenant, bad))
    return out


def case_lint_warnings(plan: JsonObj) -> list[str]:
    """Structural warnings on `cases[].live_checks` and `cases[].precheck_override`."""
    out: list[str] = []
    for lc in plan_checks(plan):
        if lc.malformed:
            out.append(f"{lc.case_id}: {lc.malformed} (each entry needs `route`, `check` and `expect`)")
    for c in plan_file.entries(plan, "cases"):
        cid = workspace.flat(c.get("id")) or "a case"
        if "precheck_override" in c and c.get("precheck_override") not in (None, ""):
            ov = workspace.flat(c.get("precheck_override")).lower()
            if ov != OVERRIDE_ACCEPT_BLOCKED:
                out.append(f'{cid}: `precheck_override` must be "{OVERRIDE_ACCEPT_BLOCKED}" or omitted')
    return out


def has_accept_blocked_override(case: JsonObj) -> bool:
    return workspace.flat(case.get("precheck_override")).lower() == OVERRIDE_ACCEPT_BLOCKED


# ---------- reading & writing .data/precheck.json ----------
def _str_tuple(val: object) -> tuple[str, ...]:
    if not isinstance(val, list):
        return ()
    return tuple(s for x in val if (s := workspace.flat(x)))


def _result_from_dict(x: object) -> CheckResult | None:
    if not isinstance(x, dict):
        return None
    cid = workspace.flat(x.get("case_id"))
    idx_raw = x.get("index")
    idx = idx_raw if isinstance(idx_raw, int) and not isinstance(idx_raw, bool) and idx_raw >= 1 else 0
    st = workspace.flat(x.get("status")).lower()
    if not cid or not idx or st not in CHECK_STATUSES:
        return None
    return CheckResult(
        case_id=cid,
        index=idx,
        route=workspace.flat(x.get("route")),
        check=workspace.flat(x.get("check")),
        expect=workspace.flat(x.get("expect")),
        status=st,
        observed=workspace.flat(x.get("observed")),
        checked_at=workspace.flat(x.get("checked_at")),
        build=workspace.flat(x.get("build")),
        tenant=workspace.flat(x.get("tenant")),
        run_id=workspace.flat(x.get("run_id")),
        busy=_str_tuple(x.get("busy")),
        candidates=_str_tuple(x.get("candidates")),
    )


def _result_to_dict(r: CheckResult) -> JsonObj:
    return {
        "case_id": r.case_id,
        "index": r.index,
        "route": r.route,
        "check": r.check,
        "expect": r.expect,
        "status": r.status,
        "observed": r.observed,
        "checked_at": r.checked_at,
        **({"build": r.build} if r.build else {}),
        **({"tenant": r.tenant} if r.tenant else {}),
        **({"run_id": r.run_id} if r.run_id else {}),
        **({"busy": list(r.busy)} if r.busy else {}),
        **({"candidates": list(r.candidates)} if r.candidates else {}),
    }


def load(run_dir: str | Path) -> PrecheckDoc:
    """Read `.data/precheck.json` leniently; missing file yields an empty PrecheckDoc."""
    path = run_folder.precheck(run_dir)
    raw, why = run_folder.read(path)
    if why == "missing":
        return PrecheckDoc("", "", "", "", [])
    if why or not isinstance(raw, dict):
        return PrecheckDoc("", "", "", "", [], unreadable=why or "not an object")
    doc = scrub.redact_json(raw)
    checks = [
        r for x in (doc.get("checks") if isinstance(doc.get("checks"), list) else []) if (r := _result_from_dict(x))
    ]
    return PrecheckDoc(
        status=workspace.flat(doc.get("status")).lower(),
        block_scope=workspace.flat(doc.get("block_scope")).lower(),
        summary=workspace.flat(doc.get("summary")),
        build=workspace.flat(doc.get("build")),
        checks=checks,
        timezone=workspace.flat(doc.get("timezone")),
    )


def _save_doc(run: Path, doc: PrecheckDoc) -> Path:
    path = run_folder.precheck(run)
    payload: JsonObj = {
        "status": doc.status or "ok",
        **({"block_scope": doc.block_scope} if doc.block_scope else {}),
        **({"summary": doc.summary} if doc.summary else {}),
        **({"build": doc.build} if doc.build else {}),
        **({"timezone": doc.timezone} if doc.timezone else {}),
        "checks": [_result_to_dict(r) for r in doc.checks],
    }
    core.write(path, json.dumps(scrub.redact_json(payload), indent=1, ensure_ascii=False) + "\n")
    return path


def record_start(run_dir: str | Path, slug: str, run_id: str, started: JsonObj) -> str:
    """Record `page-start` outcome for a `--mode precheck` explorer in `.data/precheck.json` (never writes run-*.json)."""
    run = run_folder.require_dir(run_dir, "page-start")
    with workspace.qa_out_lock(run):
        doc = load(run)
        if started.get("status") == "blocked":
            doc = PrecheckDoc(
                status="blocked",
                block_scope=workspace.flat(started.get("block_scope")).lower(),
                summary=workspace.flat(started.get("reason")),
                build=doc.build,
                checks=doc.checks,
                timezone=doc.timezone,
            )
        else:
            build = workspace.flat(started.get("build")) or doc.build or core.UNKNOWN
            doc = PrecheckDoc(
                status="ok",
                block_scope="",
                summary="",
                build=build,
                checks=doc.checks,
                timezone=doc.timezone,
            )
        _ = (slug, run_id)
        return _save_doc(run, doc).name


def record_check(run_dir: str | Path, rec: RecordInput) -> str:
    """`qa-mem precheck-record`: record one live check's observed outcome in `.data/precheck.json`."""
    run = run_folder.require_dir(run_dir, "precheck-record")
    cid = workspace.flat(rec.case_id)
    st = workspace.flat(rec.status).lower()
    obs = workspace.flat(rec.observed)
    if not cid:
        raise core.BadInput("precheck-record: give the case id (TC-1)")
    if rec.index < 1:
        raise core.BadInput("precheck-record: check index must be >= 1")
    if st not in CHECK_STATUSES:
        raise core.BadInput(f"precheck-record: status must be one of {', '.join(CHECK_STATUSES)}")
    if not obs:
        raise core.BadInput("precheck-record: --observed must state what the precheck saw")
    plan = plan_file.load(run)
    checks = plan_checks(plan, case_ids=[cid])
    target = next((c for c in checks if c.index == rec.index and not c.malformed), None)
    if target is None:
        have = [str(c.index) for c in checks if not c.malformed]
        raise core.BadInput(
            f"precheck-record: {cid} has no live_checks entry #{rec.index} in plan.json "
            f"(available: {', '.join(have) or 'none'})"
        )
    rid = workspace.flat(rec.run_id)
    if not rid and (live := run_folder.live_run()) and live.run.resolve() == run.resolve():
        rid = live.run_id
    tz_val = workspace.flat(rec.timezone)
    if tz_val and load_zone(tz_val) is None:
        raise core.BadInput(f"precheck-record: invalid --tz {tz_val!r} (use an IANA name like America/Chicago)")
    with workspace.qa_out_lock(run):
        doc = load(run)
        build = workspace.flat(rec.build) or doc.build or core.UNKNOWN
        tenant = workspace.flat(rec.tenant) or target.tenant
        new = CheckResult(
            case_id=cid,
            index=rec.index,
            route=target.route,
            check=target.check,
            expect=target.expect,
            status=st,
            observed=obs,
            checked_at=core.now(),
            build=build,
            tenant=tenant,
            run_id=rid,
            busy=tuple(s for x in rec.busy if (s := workspace.flat(x))),
            candidates=tuple(s for x in rec.candidates if (s := workspace.flat(x))),
        )
        kept = [r for r in doc.checks if not (r.case_id == cid and r.index == rec.index)]
        kept.append(new)
        kept.sort(key=lambda r: (r.case_id, r.index))
        updated = PrecheckDoc(
            status="ok", block_scope="", summary="", build=build, checks=kept, timezone=tz_val or doc.timezone
        )
        f = _save_doc(run, updated)
    if st == "pass":
        valid_checks = [c for c in checks if not c.malformed]
        by_idx = {r.index: r.status for r in updated.checks if r.case_id == cid}
        if valid_checks and all(by_idx.get(c.index) == "pass" for c in valid_checks):
            _unblock_cases(run, [cid])
    return f"precheck-record: {cid} #{rec.index} {st} saved in {f.name}"


# ---------- recording accepted BLOCKED cases without an explorer run ----------
def _unblock_cases(run: Path, case_ids: Iterable[str]) -> None:
    """Remove resolved/passing cases from `.data/run-precheck.json` (deleting the file if none remain)."""
    drop = {workspace.flat(x) for x in case_ids if workspace.flat(x)}
    slug = run_folder.PRECHECK_RUN_SLUG
    path = run_folder.run_file(run, slug)
    if not drop or not path.exists():
        return
    with run_folder.locked(run, slug):
        existing = run_folder.load(run, slug)
        if not isinstance(existing, dict):
            return
        raw_cases = existing.get("cases")
        if not isinstance(raw_cases, list):
            return
        kept = [c for c in raw_cases if not (isinstance(c, dict) and workspace.flat(c.get("id")) in drop)]
        if len(kept) == len(raw_cases):
            return
        if not kept:
            path.unlink(missing_ok=True)
        else:
            existing["cases"] = kept
            run_folder.save(run, slug, existing)


def block_case(run_dir: str | Path, case_id: str, note: str = "") -> str:
    """`qa-mem precheck-block`: record a case as BLOCKED (`blocked_by: precheck`) in `.data/run-precheck.json`
    without spending an explorer run (ADR 0005)."""
    run = run_folder.require_dir(run_dir, "precheck-block")
    cid = workspace.flat(case_id)
    if not run_folder.NAMED_ID_RE.fullmatch(cid):
        raise core.BadInput("precheck-block: give the case id as plan.json spells it (TC-1)")
    plan = plan_file.load(run)
    case = next((c for c in plan_file.entries(plan, "cases") if workspace.flat(c.get("id")) == cid), None)
    if case is None:
        raise core.BadInput(f"precheck-block: {cid} is not in plan.json")
    doc = load(run)
    text = workspace.flat(note)
    if not text:
        failed = [r for r in doc.checks if r.case_id == cid and r.status != "pass"]
        if failed:
            text = "; ".join(f"{r.check}: {r.observed}" for r in failed)
        else:
            text = "Precheck precondition not satisfied; accepted as BLOCKED before dispatch"
    slug = run_folder.PRECHECK_RUN_SLUG
    case_build = doc.build or core.UNKNOWN
    base_rid = f"precheck-blocked-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    with run_folder.locked(run, slug):
        existing = run_folder.load(run, slug)
        if not isinstance(existing, dict) or not run_folder.is_precheck(existing.get("mode")):
            existing = {
                "run_id": base_rid,
                "mode": "precheck",
                "target": "precheck",
                "build": case_build,
                "status": "COMPLETED",
                "summary": "Cases accepted as BLOCKED after live precheck",
                "env": {},
                "notes": "",
                "pages": [],
                "cases": [],
            }
        else:
            prev_rid = workspace.flat(existing.get("run_id"))
            if prev_rid == base_rid:
                existing["run_id"] = f"{base_rid}-1"
            elif prev_rid.startswith(f"{base_rid}-") and prev_rid[len(base_rid) + 1 :].isdigit():
                existing["run_id"] = f"{base_rid}-{int(prev_rid[len(base_rid) + 1 :]) + 1}"
            else:
                existing["run_id"] = base_rid
            prev_build = workspace.flat(existing.get("build")) or core.UNKNOWN
            for prev_c in existing.get("cases") or []:
                if isinstance(prev_c, dict) and not isinstance(prev_c.get("build"), str):
                    prev_c["build"] = prev_build
            if doc.build and core.norm_build(doc.build) != core.UNKNOWN:
                existing["build"] = doc.build
        cases_list = [
            c for c in (existing.get("cases") or []) if isinstance(c, dict) and workspace.flat(c.get("id")) != cid
        ]
        cases_list.append(
            {"id": cid, "status": "BLOCKED", "blocked_by": "precheck", "notes": text, "build": case_build}
        )
        existing["cases"] = cases_list
        f = run_folder.save(run, slug, existing)
    return f"precheck-block: {cid} BLOCKED (precheck) saved in {f.name}"


def blocked_ids(run_dir: str | Path) -> set[str]:
    """Case ids currently recorded BLOCKED with `blocked_by: precheck` in `.data/run-precheck.json`."""
    raw = run_folder.load(run_dir, run_folder.PRECHECK_RUN_SLUG)
    if not isinstance(raw, dict):
        return set()
    out: set[str] = set()
    cases_raw = raw.get("cases")
    for c in cases_raw if isinstance(cases_raw, list) else ():
        if (
            isinstance(c, dict)
            and core.case_status(c.get("status")) == "BLOCKED"
            and core.block_reason(c.get("blocked_by")) == "precheck"
            and (cid := workspace.flat(c.get("id")))
        ):
            out.add(cid)
    return out


# ---------- evaluating freshness & dispatch gate refusals ----------
def _current_build(run_dir: str | Path, doc: PrecheckDoc) -> str | None:
    if doc.build and core.norm_build(doc.build) != core.UNKNOWN:
        return core.norm_build(doc.build)
    return None


_NO_RESULT = "no precheck result recorded"


def _changed_since_recorded(item: LiveCheck, result: CheckResult) -> str:
    """The fields of the plan's check (route, check, expect) that differ from the ones its result was recorded for,
    joined, or '' for the same check. Both sides are `workspace.flat` text: `plan_checks` reads the plan's that way and
    `record_check` stores them so. A result recorded for another check is no result for this one (#159)."""
    fields = (
        ("route", item.route, result.route),
        ("check", item.check, result.check),
        ("expect", item.expect, result.expect),
    )
    return ", ".join(name for name, now, then in fields if now != then)


def _eval_one(
    item: LiveCheck,
    result: CheckResult | None,
    windows: list[tuple[datetime, datetime, str]],
    ref_now: datetime,
    current_build: str | None,
) -> CheckEval:
    if item.malformed:
        return CheckEval(item, result, "fail", item.malformed)
    if result is None:
        return CheckEval(item, None, "missing", _NO_RESULT)
    if changed := _changed_since_recorded(item, result):
        return CheckEval(item, None, "missing", f"{changed} changed since its precheck was recorded")
    if result.status == "fail":
        return CheckEval(item, result, "fail", result.observed or "live check failed")
    if result.status == "error":
        return CheckEval(item, result, "error", result.observed or "live check errored")
    checked_at = _parse_utc(result.checked_at)
    if checked_at is None:
        return CheckEval(item, result, "stale", f"unreadable checked_at timestamp ({result.checked_at!r})")
    if current_build and result.build and core.norm_build(result.build) not in (core.UNKNOWN, current_build):
        return CheckEval(item, result, "stale", f"checked on build {result.build}, current build is {current_build}")
    now_utc = ref_now.astimezone(UTC)
    if windows:
        for win_start, win_end, raw in windows:
            if now_utc > win_end:
                return CheckEval(item, result, "stale", f"approved window ({raw}) already ended")
            if win_start - checked_at > timedelta(minutes=WINDOW_LEAD_MINUTES):
                return CheckEval(
                    item,
                    result,
                    "stale",
                    f"checked at {result.checked_at}, more than {WINDOW_LEAD_MINUTES} min before approved window ({raw})",
                )
    else:
        if checked_at.date() != now_utc.date():
            return CheckEval(item, result, "stale", f"checked on {checked_at.date().isoformat()}, not today")
    if now_utc - checked_at > timedelta(hours=DEFAULT_TTL_HOURS):
        return CheckEval(
            item,
            result,
            "stale",
            f"checked at {result.checked_at}, older than {DEFAULT_TTL_HOURS}h TTL",
        )
    return CheckEval(item, result, "pass", result.observed)


def evaluate(
    plan: JsonObj,
    run_dir: str | Path,
    case_ids: Iterable[str] | None = None,
    *,
    now: datetime | None = None,
    current_build: str | None = None,
) -> list[CheckEval]:
    """Evaluate every declared `live_checks` entry of `plan` (scoped to `case_ids` when given) against `.data/precheck.json`."""
    checks = plan_checks(plan, case_ids=case_ids)
    if not checks:
        return []
    doc = load(run_dir)
    if doc.unreadable:
        return [CheckEval(item, None, "error", f"precheck.json unreadable ({doc.unreadable})") for item in checks]
    ref_now = now or datetime.now().astimezone()
    build = current_build or _current_build(run_dir, doc)
    by_key = {(r.case_id, r.index): r for r in doc.checks}
    windows_cache: dict[str, list[tuple[datetime, datetime, str]]] = {}
    out: list[CheckEval] = []
    for item in checks:
        if item.case_id not in windows_cache:
            windows_cache[item.case_id] = _case_windows(plan, item.case_id, ref_now)
        res = by_key.get((item.case_id, item.index))
        out.append(_eval_one(item, res, windows_cache[item.case_id], ref_now, build))
    return out


def refusals(
    plan: JsonObj,
    run_dir: str | Path,
    given_ids: Iterable[str] | None = None,
    *,
    now: datetime | None = None,
    current_build: str | None = None,
) -> list[str]:
    """Dispatch gate refusals for missing, failed, errored or stale `live_checks` (ADR 0013).
    Cases with `precheck_override: "accept_blocked"` pass; when `given_ids` is None (whole-plan lint), cases already
    recorded `BLOCKED (blocked_by: precheck)` in `.data/run-precheck.json` are excluded from refusals."""
    evals = evaluate(plan, run_dir, given_ids, now=now, current_build=current_build)
    if not evals:
        return []
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    already_blocked = blocked_ids(run_dir) if given_ids is None else set()
    out: list[str] = []
    for ev in evals:
        cid = ev.item.case_id
        case = by_case.get(cid, {})
        if has_accept_blocked_override(case) or cid in already_blocked or ev.state == "pass":
            continue
        label = core.short(ev.item.check, 60) or f"check #{ev.item.index}"
        if ev.state == "missing":
            why = "" if ev.reason == _NO_RESULT else f" ({ev.reason})"
            out.append(
                f"{cid} live check #{ev.item.index} ({label}) has no precheck result{why}: run "
                f"`qa-mem dispatch '{run_dir}' --route '{ev.item.route or '<route>'}' --mode precheck` first"
            )
        elif ev.state == "stale":
            out.append(
                f"{cid} live check #{ev.item.index} ({label}) is stale ({ev.reason}): re-run precheck before dispatch"
            )
        else:
            out.append(
                f"{cid} live check #{ev.item.index} ({label}) {ev.state}ed ({core.short(ev.reason, 100)}): adjust "
                f"target/window and re-run precheck, record BLOCKED (`qa-mem precheck-block '{run_dir}' {cid}`), "
                f'or mark `"precheck_override": "{OVERRIDE_ACCEPT_BLOCKED}"` to run read-only'
            )
    return out


def audit_data(plan: JsonObj, run_dir: str | Path, case_ids: Iterable[str] | None = None) -> list[JsonObj]:
    """Structured live-check summary for `qa-mem plan-lint --json` and `format_audit`."""
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    blocked = blocked_ids(run_dir)
    out: list[JsonObj] = []
    for ev in evaluate(plan, run_dir, case_ids):
        cid = ev.item.case_id
        case = by_case.get(cid, {})
        out.append(
            {
                "case_id": cid,
                "index": ev.item.index,
                "route": ev.item.route,
                "check": ev.item.check,
                "expect": ev.item.expect,
                **({"tenant": ev.item.tenant} if ev.item.tenant else {}),
                "state": ev.state,
                "observed": ev.result.observed if ev.result else "",
                "checked_at": ev.result.checked_at if ev.result else "",
                "reason": ev.reason,
                "accepted_blocked": cid in blocked or has_accept_blocked_override(case),
            }
        )
    return out


def owed_checks(run_dir: str | Path, slug: str) -> tuple[bool, list[str]]:
    """For `audit.owed` on a `--mode precheck` brief: `(blocked, todo_lines)`."""
    head = run_folder.brief_fields(run_dir, slug)
    doc = load(run_dir)
    if doc.status == "blocked":
        return True, []
    plan = plan_file.load(run_dir)
    if head.live_checks is not None:
        wanted = set(head.live_checks)
        expected = [c for c in plan_checks(plan) if not c.malformed and f"{c.case_id}#{c.index}" in wanted]
    else:
        routes = [head.route] if head.route else None
        case_ids = head.cases or None
        expected = [c for c in plan_checks(plan, case_ids=case_ids, routes=routes) if not c.malformed]
    dispatched_ts = run_folder.dispatched(run_dir, slug)
    by_key = {(r.case_id, r.index): r for r in doc.checks}
    todo: list[str] = []
    for item in expected:
        res = by_key.get((item.case_id, item.index))
        fresh = res is not None and (
            bool(head.run_id and res.run_id == head.run_id)
            or ((dt := _parse_utc(res.checked_at)) is not None and dt.timestamp() >= dispatched_ts - 2)
        )
        if not fresh:
            todo.append(
                f"record live check {item.case_id} #{item.index} ({core.short(item.check, 60)}): "
                f"`qa-mem precheck-record '{run_dir}' {item.case_id} {item.index} pass|fail|error --observed '<what you saw>'`"
            )
    return False, todo


# ---------- Issue C: deterministic window computation & resolution plan proposals ----------
def _to_minutes(num: str, unit: str) -> int:
    n = int(num)
    return n * 60 if unit.lower().startswith("h") else n


def parse_window_rules(rules: str) -> WindowRules:
    """Extract time-window constraints (allowed hours, blackouts, min/max duration, weekdays-only) from `qa-rules.md`."""
    allowed_start: tuple[int, int] | None = None
    allowed_end: tuple[int, int] | None = None
    blackouts: list[tuple[tuple[int, int], tuple[int, int]]] = []
    max_min: int | None = None
    min_min: int | None = None
    weekdays = False
    notes: list[str] = []

    for raw in rules.splitlines():
        line = workspace.flat(plan_file.RULE_BULLET_RE.sub("", raw))
        if not line:
            continue
        matched_line = False
        for clause in (c.strip() for c in re.split(r";|\.(?:\s+|$)", line) if c.strip()):
            blackout_m = _BLACKOUT_LINE_RE.search(clause)
            allowed_part = clause[: blackout_m.start()] if blackout_m else clause
            if blackout_m:
                for rm in _RULE_CLOCK_RANGE_RE.finditer(clause[blackout_m.start() :]):
                    hm1, hm2 = _hm(rm.group(1)), _hm(rm.group(2))
                    if hm1 and hm2 and hm1 != hm2:
                        blackouts.append((hm1, hm2))
                        matched_line = True
            if allowed_part and (m := _ALLOWED_HOURS_RE.search(allowed_part)):
                hm1, hm2 = _hm(m.group(1)), _hm(m.group(2))
                if hm1 and hm2 and hm1 < hm2:
                    allowed_start = max(allowed_start, hm1) if allowed_start else hm1
                    allowed_end = min(allowed_end, hm2) if allowed_end else hm2
                    matched_line = True
            for pat in (_NO_BEFORE_RE, _ONLY_AFTER_RE):
                if (m := pat.search(clause)) and (hm := _hm(m.group(1))):
                    allowed_start = max(allowed_start, hm) if allowed_start else hm
                    matched_line = True
            for pat in (_NO_AFTER_RE, _ONLY_BEFORE_RE):
                if (m := pat.search(clause)) and (hm := _hm(m.group(1))):
                    allowed_end = min(allowed_end, hm) if allowed_end else hm
                    matched_line = True
            if m := _MAX_DUR_RE.search(clause):
                mins = _to_minutes(m.group(1), m.group(2))
                if mins > 0:
                    max_min = min(max_min, mins) if max_min is not None else mins
                    matched_line = True
            if m := _MIN_DUR_RE.search(clause):
                mins = _to_minutes(m.group(1), m.group(2))
                if mins > 0:
                    min_min = max(min_min, mins) if min_min is not None else mins
                    matched_line = True
            if _WEEKDAYS_RE.search(clause):
                weekdays = matched_line = True
        if matched_line:
            notes.append(core.short(line, 90))
    return WindowRules(
        allowed_start=allowed_start,
        allowed_end=allowed_end,
        blackouts=tuple(blackouts),
        max_minutes=max_min,
        min_minutes=min_min,
        weekdays_only=weekdays,
        notes=tuple(notes),
    )


def _round_up_step(dt: datetime, step: int = WINDOW_STEP_MINUTES) -> datetime:
    tz = dt.tzinfo or UTC
    u = dt.astimezone(UTC)
    base_u = u.replace(second=0, microsecond=0)
    if u.second or u.microsecond:
        base_u += timedelta(minutes=1)
    rem = base_u.astimezone(tz).minute % step
    if rem:
        base_u += timedelta(minutes=step - rem)
    return base_u.astimezone(tz)


def _parse_single_clock(
    text: str, ref_now: datetime, dur_min: int = DEFAULT_WINDOW_MINUTES
) -> tuple[datetime, datetime] | None:
    m = re.search(r"\b(\d{1,2}:\d{2})\s*(Z|UTC|[+-]\d{2}:?\d{2})?\b", text, re.I)
    if not m:
        return None
    hm = _hm(m.group(1))
    if not hm:
        return None
    tz = _tz_from_token(m.group(2), ref_now.tzinfo or UTC)
    local_now = ref_now.astimezone(tz)
    start = local_now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).astimezone(UTC)
    return start, start + timedelta(minutes=dur_min)


def _extract_busy(evals: Sequence[CheckEval], ref_now: datetime) -> tuple[str, list[tuple[datetime, datetime]]]:
    """Return `(always_reason, busy_utc_intervals)` from structured `result.busy` and fallback `result.observed`."""
    intervals: list[tuple[datetime, datetime]] = []
    for ev in evals:
        res = ev.result
        if res is None:
            continue
        for entry in res.busy:
            if _ALWAYS_BUSY_RE.search(entry):
                return (res.observed or entry), []
            if win := parse_window(entry, ref_now):
                intervals.append(win)
            elif single := _parse_single_clock(entry, ref_now):
                intervals.append(single)
        obs = res.observed
        if obs and _ALWAYS_BUSY_RE.search(obs):
            return obs, []
        if obs:
            spans: list[tuple[int, int]] = []
            for m in _DATE_CLOCK_RANGE_RE.finditer(obs):
                if win := parse_window(m.group(0), ref_now):
                    intervals.append(win)
                    spans.append(m.span())
            for m in _CLOCK_RANGE_RE.finditer(obs):
                if any(a <= m.start() and m.end() <= b for a, b in spans):
                    continue
                if win := parse_window(m.group(0), ref_now):
                    intervals.append(win)
                    spans.append(m.span())
            for m in _SINGLE_DUE_RE.finditer(obs):
                if any(a <= m.start() and m.end() <= b for a, b in spans):
                    continue
                if single := _parse_single_clock(m.group(0), ref_now):
                    intervals.append(single)
    intervals.sort()
    return "", intervals


def _tz_label(dt: datetime) -> str:
    key = getattr(dt.tzinfo, "key", "")
    off = dt.utcoffset()
    if not off:
        return "UTC" if not key or key.upper() == "UTC" else f"UTC ({key})"
    raw = dt.strftime("%z")
    base = f"{raw[:3]}:{raw[3:]}" if len(raw) == 5 else "UTC"
    return f"{base} ({key})" if key else base


def _fmt_window(start: datetime, end: datetime) -> str:
    if start.utcoffset() != end.utcoffset():
        key = getattr(start.tzinfo, "key", "")
        iso = f"{start.isoformat(timespec='minutes')} to {end.isoformat(timespec='minutes')}"
        return f"{iso} ({key})" if key else iso
    tz = _tz_label(start)
    if start.date() == end.date():
        return f"{start:%Y-%m-%d %H:%M}-{end:%H:%M} {tz}"
    return f"{start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} {tz}"


def compute_window(
    evals: Sequence[CheckEval],
    rules: str = "",
    now: datetime | None = None,
    duration_min: int | None = None,
    tz: str = "",
) -> tuple[str | None, str]:
    """Compute the earliest, shortest conflict-free window respecting `qa-rules.md` and precheck busy slots.
    Returns `(window_text, explanation)`; `window_text` is None when no conflict-free window exists."""
    ref_now = now or datetime.now().astimezone()
    if tz:
        zi = load_zone(tz)
        if zi is None:
            raise core.BadInput(f"invalid timezone {tz!r}: use an IANA name like America/Chicago")
        ref_now = ref_now.astimezone(zi)
    local_tz = ref_now.tzinfo or UTC
    local_now = ref_now.astimezone(local_tz)
    always_reason, busy = _extract_busy(evals, ref_now)
    if always_reason:
        return None, f"no window possible: {always_reason}"

    wr = parse_window_rules(rules)
    dur_min = duration_min or DEFAULT_WINDOW_MINUTES
    if wr.max_minutes is not None:
        dur_min = min(dur_min, wr.max_minutes)
    if wr.min_minutes is not None:
        dur_min = max(dur_min, wr.min_minutes)
    dur_min = max(1, dur_min)
    dur = timedelta(minutes=dur_min)

    cand = _round_up_step((local_now.astimezone(UTC) + timedelta(minutes=WINDOW_LEAD_MIN)).astimezone(local_tz))
    horizon_utc = local_now.astimezone(UTC) + timedelta(days=8)
    for _ in range(512):
        cand_utc = cand.astimezone(UTC)
        if cand_utc >= horizon_utc:
            break
        if wr.weekdays_only and cand.weekday() >= 5:
            days_ahead = 7 - cand.weekday()
            open_hm = wr.allowed_start or (0, 0)
            next_d = cand.date() + timedelta(days=days_ahead)
            cand = (
                datetime(next_d.year, next_d.month, next_d.day, open_hm[0], open_hm[1], tzinfo=local_tz)
                .astimezone(UTC)
                .astimezone(local_tz)
            )
            continue
        if wr.allowed_start:
            day_open = (
                datetime(cand.year, cand.month, cand.day, wr.allowed_start[0], wr.allowed_start[1], tzinfo=local_tz)
                .astimezone(UTC)
                .astimezone(local_tz)
            )
            if cand_utc < day_open.astimezone(UTC):
                cand = day_open
                cand_utc = cand.astimezone(UTC)
        end_utc = cand_utc + dur
        if wr.allowed_end:
            day_close = (
                datetime(cand.year, cand.month, cand.day, wr.allowed_end[0], wr.allowed_end[1], tzinfo=local_tz)
                .astimezone(UTC)
                .astimezone(local_tz)
            )
            if end_utc > day_close.astimezone(UTC):
                open_hm = wr.allowed_start or (0, 0)
                next_d = cand.date() + timedelta(days=1)
                cand = (
                    datetime(next_d.year, next_d.month, next_d.day, open_hm[0], open_hm[1], tzinfo=local_tz)
                    .astimezone(UTC)
                    .astimezone(local_tz)
                )
                continue
        end_local = end_utc.astimezone(local_tz)
        day_blackouts: list[tuple[datetime, datetime]] = []
        for b1, b2 in wr.blackouts:
            bs = datetime(cand.year, cand.month, cand.day, b1[0], b1[1], tzinfo=local_tz)
            be = datetime(cand.year, cand.month, cand.day, b2[0], b2[1], tzinfo=local_tz)
            if b2 <= b1:
                prev_d = cand.date() - timedelta(days=1)
                next_d = cand.date() + timedelta(days=1)
                prev_bs = datetime(prev_d.year, prev_d.month, prev_d.day, b1[0], b1[1], tzinfo=local_tz)
                day_blackouts.append((prev_bs.astimezone(UTC), be.astimezone(UTC)))
                be = datetime(next_d.year, next_d.month, next_d.day, b2[0], b2[1], tzinfo=local_tz)
            elif end_local.date() != cand.date():
                ed = end_local.date()
                day_blackouts.append(
                    (
                        datetime(ed.year, ed.month, ed.day, b1[0], b1[1], tzinfo=local_tz).astimezone(UTC),
                        datetime(ed.year, ed.month, ed.day, b2[0], b2[1], tzinfo=local_tz).astimezone(UTC),
                    )
                )
            day_blackouts.append((bs.astimezone(UTC), be.astimezone(UTC)))
        hit_end: datetime | None = None
        for b_s, b_e in busy + day_blackouts:
            if cand_utc < b_e and end_utc > b_s:
                hit_end = max(hit_end, b_e) if hit_end else b_e
        if hit_end is not None:
            nxt = _round_up_step(hit_end.astimezone(local_tz))
            cand = (
                nxt
                if nxt.astimezone(UTC) > cand_utc
                else (cand_utc + timedelta(minutes=WINDOW_STEP_MINUTES)).astimezone(local_tz)
            )
            continue
        why = f"earliest {dur_min}-min conflict-free window"
        if wr.notes:
            why += f" (respects qa-rules.md: {'; '.join(wr.notes[:2])})"
        if dur_min < MIN_WINDOW_MINUTES:
            why += f"; warning: {dur_min} min is under the {MIN_WINDOW_MINUTES}-min realistic explorer runtime and will likely run out"
        return _fmt_window(cand, end_local), why
    return None, "no window possible: busy or blackout intervals cover every allowed slot"


def _is_window_blocker(evals: Sequence[CheckEval], item: approvals.ApprovalItem | None) -> bool:
    """True only when a live device effect or an observed due-during-run schedule conflict requires a time window
    (never for plain create/edit/delete of a saved record not due during the run)."""
    for ev in evals:
        if ev.result and ev.result.busy:
            return True
    obs_text = " ".join(ev.result.observed for ev in evals if ev.result and ev.result.observed)
    if obs_text and (
        _ALWAYS_BUSY_RE.search(obs_text)
        or _SINGLE_DUE_RE.search(obs_text)
        or _DATE_CLOCK_RANGE_RE.search(obs_text)
        or _CLOCK_RANGE_RE.search(obs_text)
        or _OBS_WINDOW_CONFLICT_RE.search(obs_text)
    ):
        return True
    check_text = " ".join(
        " ".join((ev.item.check, ev.item.expect, ev.result.observed if ev.result else "")) for ev in evals
    )
    if item is not None:
        item_text = " ".join((item.summary, item.target, check_text))
        if any(_WINDOW_PARAM_RE.search(k) for k in item.parameters) and not is_non_due_saved_record_change(item_text):
            return True
        if is_live_device_effect(item_text):
            return True
    return is_live_device_effect(check_text)


def _concrete_target(
    item: approvals.ApprovalItem | None, case: JsonObj, evals: Sequence[CheckEval], fallback_route: str
) -> str:
    if (
        item
        and item.target
        and not approvals.is_placeholder(item.target)
        and not approvals.is_vague_target(item.target)
    ):
        return item.target
    pool = [
        *(ev.result.observed for ev in evals if ev.result),
        *(ev.item.check for ev in evals),
        workspace.flat(case.get("title")),
        *plan_file.texts(case.get("prerequisites")),
    ]
    for txt in pool:
        if m := _ENTITY_HINT_RE.search(txt):
            hit = next((g for g in m.groups() if g), m.group(0))
            cand = workspace.flat(hit)
            if cand and not approvals.is_placeholder(cand) and not approvals.is_vague_target(cand):
                return cand
    cid = workspace.flat(case.get("id")) or "TC-1"
    route = fallback_route or workspace.flat(case.get("route")) or "/"
    return f"Record on {route} ({cid})"


def _fill_parameters(
    base: dict[str, str],
    *,
    window: str,
    baseline: str,
    cleanup: str,
    target: str,
    extra: dict[str, str] | None = None,
    switch_target: bool = False,
) -> dict[str, str]:
    """Return a parameter map with every existing and required parameter filled concretely (zero placeholders).
    Window keys are always updated to `window`; when `switch_target` is True, target/baseline/cleanup keys are also
    overwritten so stale values from an earlier target never remain."""
    out = dict(base)
    if extra:
        out.update({k: v for k, v in extra.items() if v})
    for k, v in list(out.items()):
        kl = k.lower()
        if _WINDOW_PARAM_RE.search(kl):
            out[k] = window
            continue
        missing = not v or approvals.is_placeholder(v)
        if "baseline" in kl:
            if missing or switch_target:
                out[k] = baseline
        elif any(w in kl for w in ("cleanup", "restore", "revert", "rollback")):
            if missing or switch_target:
                out[k] = cleanup
        elif any(w in kl for w in ("target", "device", "record", "schedule", "task")):
            if missing or switch_target:
                out[k] = target
        elif missing:
            if any(w in kl for w in ("tenant", "group")):
                out[k] = target
            else:
                out[k] = f"Specified by approved resolution plan ({target})"
    if not any("baseline" in k.lower() for k in out):
        out["baseline"] = baseline
    if not any(w in k.lower() for k in out for w in ("cleanup", "restore", "revert", "rollback")):
        out["cleanup"] = cleanup
    return out


def _next_apr_id(plan: JsonObj) -> str:
    used = {int(m.group(1)) for item in approvals.read(plan).items if (m := re.fullmatch(r"APR-(\d+)", item.id, re.I))}
    n = 1
    while n in used:
        n += 1
    return f"APR-{n}"


def _approval_patch(
    plan: JsonObj,
    item: approvals.ApprovalItem | None,
    *,
    kind: str,
    summary: str,
    target: str,
    cases: list[str],
    parameters: dict[str, str],
) -> JsonObj:
    chosen_kind = kind if kind in approvals.ACTIVE_KINDS else "operational"
    return {
        "id": item.id if item else _next_apr_id(plan),
        "kind": chosen_kind,
        "summary": summary,
        "target": target,
        "cases": list(cases),
        "parameters": parameters,
        "rule": item.rule if item else "",
        "status": "approved",
    }


def _skip_plan(pid: str, target: str, cases: list[str], observed: str) -> JsonObj:
    return {
        "id": pid,
        "label": SKIP_LABEL,
        "recommended": False,
        "summary": f"Record {', '.join(cases)} BLOCKED (blocked_by: precheck) without running writes",
        "changes": "None (read-only; no writes performed)",
        "target": target,
        "window": "n/a (skipped)",
        "baseline": "None required (no state changed)",
        "cleanup": "None required",
        "residual_risk": f"Low operational risk; {', '.join(cases)} stays unverified ({core.short(observed, 80)})",
        "unblocks": [],
        "action": "skip",
    }


def _oos_plan(pid: str, target: str, cases: list[str], reason: str) -> JsonObj:
    return {
        "id": pid,
        "label": "Mark out of scope (environment blocked)",
        "recommended": False,
        "summary": f"Move {', '.join(cases)} to out_of_scope with precheck evidence ({core.short(reason, 60)})",
        "changes": "None in app; record out_of_scope reason and user exclusion in plan.json",
        "target": target,
        "window": "n/a (out of scope)",
        "baseline": "Precheck observation recorded as exclusion evidence",
        "cleanup": "None required",
        "residual_risk": f"AC coverage reduced (verdict capped at PASS WITH NOTES); {', '.join(cases)} not tested",
        "unblocks": [],
        "action": "out_of_scope",
        "reason": reason,
    }


def _recheck_plan(pid: str, route: str, cases: list[str], recommended: bool, summary: str, label: str) -> JsonObj:
    return {
        "id": pid,
        "label": f"{label} (Recommended)" if recommended else label,
        "recommended": recommended,
        "summary": summary,
        "changes": "None (read-only search across tenants/records; free per ADR 0007)",
        "target": f"Eligible record discovered on {route}",
        "window": "immediate (read-only)",
        "baseline": "Capture eligible record id, protocol/capability, and schedule state during read-only search",
        "cleanup": "None required (read-only)",
        "residual_risk": "Low: read-only search makes no writes; may still find zero eligible records",
        "unblocks": list(cases),
        "action": "recheck",
        "route": route,
    }


def _plans_for_blocker(
    plan: JsonObj,
    cases: list[str],
    evals: Sequence[CheckEval],
    item: approvals.ApprovalItem | None,
    rules: str,
    ref_now: datetime,
) -> tuple[bool, str, list[JsonObj]]:
    """Build 2-4 concrete resolution plans for one failed/errored/stale blocker (recommended first, skip last)."""
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    primary = by_case.get(cases[0], {})
    route = next((ev.item.route for ev in evals if ev.item.route), workspace.flat(primary.get("route")) or "/")
    observed = "; ".join(dict.fromkeys(ev.reason for ev in evals if ev.reason)) or "precheck precondition not met"
    candidates = list(dict.fromkeys(c for ev in evals if ev.result for c in ev.result.candidates))
    target = _concrete_target(item, primary, evals, route)
    base_params = dict(item.parameters) if item else {}
    kind = (
        item.kind
        if (item and item.kind in approvals.ACTIVE_KINDS)
        else ("operational" if _is_window_blocker(evals, item) else "data_change")
    )
    action_summary = (item.summary if item and item.summary else workspace.flat(primary.get("title"))) or (
        f"Execute {', '.join(cases)} on {target}"
    )

    task_mins = task_window_minutes(plan, cases, item)
    if all(ev.state == "stale" for ev in evals):
        win_str, win_why = (
            compute_window(evals, rules, ref_now, duration_min=task_mins)
            if _is_window_blocker(evals, item)
            else ("", "")
        )
        summary = f"Re-run read-only precheck on {route}" + (
            f" and target earliest free window {win_str}" if win_str else " to refresh stale state"
        )
        plans = [
            _recheck_plan("P1", route, cases, True, summary, "Re-run read-only precheck"),
            _skip_plan("P2", target, cases, observed),
        ]
        return bool(win_str or not _is_window_blocker(evals, item)), (win_why or "stale precheck"), plans

    if _is_window_blocker(evals, item):
        win_str, win_why = compute_window(evals, rules, ref_now, duration_min=task_mins)
        if win_str is not None:
            baseline = f"Record current group, enabled state, and scheduled tasks on {target} before editing"
            cleanup = (
                next(
                    (v for k, v in base_params.items() if "cleanup" in k.lower() and not approvals.is_placeholder(v)),
                    "",
                )
                or f"Restore {target} to recorded baseline immediately after {', '.join(cases)} completes"
            )
            params = _fill_parameters(
                base_params,
                window=win_str,
                baseline=baseline,
                cleanup=cleanup,
                target=target,
                extra={"window": win_str} if not any(_WINDOW_PARAM_RE.search(k) for k in base_params) else None,
            )
            p1: JsonObj = {
                "id": "P1",
                "label": f"Run in earliest free window ({win_str}) (Recommended)",
                "recommended": True,
                "summary": f"Run {', '.join(cases)} on {target} during {win_str} ({win_why})",
                "changes": f"{action_summary} on {target} during {win_str}, then revert to baseline",
                "target": target,
                "window": win_str,
                "baseline": baseline,
                "cleanup": cleanup,
                "residual_risk": (
                    f"Medium: {win_why.split('warning: ', 1)[1]}"
                    if "warning: " in win_why
                    else "Low: window avoids every observed scheduled task and respects project time rules"
                ),
                "unblocks": list(cases),
                "action": "approve",
                "approval_patch": _approval_patch(
                    plan, item, kind=kind, summary=action_summary, target=target, cases=cases, parameters=params
                ),
            }
            if candidates:
                alt = candidates[0]
                alt_base = f"Record current state of {alt} before acting"
                alt_clean = f"Restore {alt} to recorded baseline after {', '.join(cases)} completes"
                alt_params = _fill_parameters(
                    base_params,
                    window=win_str,
                    baseline=alt_base,
                    cleanup=alt_clean,
                    target=alt,
                    extra={"window": win_str} if not any(_WINDOW_PARAM_RE.search(k) for k in base_params) else None,
                    switch_target=True,
                )
                p2: JsonObj = {
                    "id": "P2",
                    "label": f"Use alternate idle record ({core.short(alt, 40)})",
                    "recommended": False,
                    "summary": f"Switch target to eligible record {alt} during {win_str}",
                    "changes": f"{action_summary} on {alt} instead of {target}, then revert",
                    "target": alt,
                    "window": win_str,
                    "baseline": alt_base,
                    "cleanup": alt_clean,
                    "residual_risk": "Low: alternate record verified idle by precheck",
                    "unblocks": list(cases),
                    "action": "approve",
                    "approval_patch": _approval_patch(
                        plan,
                        item,
                        kind=kind,
                        summary=f"{action_summary} (using {alt})",
                        target=alt,
                        cases=cases,
                        parameters=alt_params,
                    ),
                }
            else:
                pause_base = f"Record blocking task enabled flag, cadence, and {target} state before test"
                pause_clean = (
                    f"Re-enable blocking task (enabled: false -> true), restore {target} to baseline, reload to verify"
                )
                pause_win = f"immediate {task_mins}-min run while blocking task paused"
                pause_extra = {"blocking_task_change": "enabled: true -> false during test, restore false -> true"}
                if not any(_WINDOW_PARAM_RE.search(k) for k in base_params):
                    pause_extra["window"] = pause_win
                pause_params = _fill_parameters(
                    base_params,
                    window=pause_win,
                    baseline=pause_base,
                    cleanup=pause_clean,
                    target=target,
                    extra=pause_extra,
                )
                p2 = {
                    "id": "P2",
                    "label": "Temporarily pause blocking task with restore",
                    "recommended": False,
                    "summary": (
                        f"Disable blocking scheduled task (enabled: true -> false), run {', '.join(cases)}, "
                        f"then restore (alt free slot: {win_str})"
                    ),
                    "changes": f"Blocking task on {target}: enabled true -> false before test; {action_summary}; restore false -> true",
                    "target": target,
                    "window": pause_win,
                    "baseline": pause_base,
                    "cleanup": pause_clean,
                    "residual_risk": "Medium: blocking task is paused briefly; missed cleanup would leave it disabled",
                    "unblocks": list(cases),
                    "action": "approve",
                    "approval_patch": _approval_patch(
                        plan,
                        item,
                        kind="operational",
                        summary=f"Temporarily pause blocking task and {action_summary}",
                        target=target,
                        cases=cases,
                        parameters=pause_params,
                    ),
                }
            return True, win_why, [p1, p2, _skip_plan("P3", target, cases, observed)]

        # Always-due / all-day conflict: no task-free window possible (C3)
        pause_base = f"Record blocking schedule/task id, enabled flag, cadence, and {target} state before edit"
        pause_clean = f"Re-enable blocking schedule/task (enabled: false -> true), restore {target} to baseline, and verify reload"
        pause_win = f"none possible; execute immediately for {task_mins} min while blocking task is paused"
        always_extra = {"blocking_task_change": "enabled: true -> false before test, restore false -> true after test"}
        if not any(_WINDOW_PARAM_RE.search(k) for k in base_params):
            always_extra["window"] = pause_win
        pause_params = _fill_parameters(
            base_params,
            window=pause_win,
            baseline=pause_base,
            cleanup=pause_clean,
            target=target,
            extra=always_extra,
        )
        p1 = {
            "id": "P1",
            "label": "Temporarily disable blocking task with restore (Recommended)",
            "recommended": True,
            "summary": f"Pause always-due task on {target} (enabled: true -> false), run {', '.join(cases)}, restore immediately",
            "changes": f"Blocking task on {target}: enabled true -> false; {action_summary}; restore enabled false -> true",
            "target": target,
            "window": pause_win,
            "baseline": pause_base,
            "cleanup": pause_clean,
            "residual_risk": f"Medium: blocking task is paused during the {task_mins}-min test; verify re-enable on cleanup",
            "unblocks": list(cases),
            "action": "approve",
            "approval_patch": _approval_patch(
                plan,
                item,
                kind="operational",
                summary=f"Temporarily disable always-due task on {target} and {action_summary}",
                target=target,
                cases=cases,
                parameters=pause_params,
            ),
        }
        if candidates:
            alt = candidates[0]
            alt_base = f"Record current state of {alt} before acting"
            alt_clean = f"Restore {alt} to recorded baseline after {', '.join(cases)} completes"
            alt_win = f"immediate {task_mins}-min run on task-free candidate {alt}"
            alt_params = _fill_parameters(
                base_params,
                window=alt_win,
                baseline=alt_base,
                cleanup=alt_clean,
                target=alt,
                extra={"window": alt_win} if not any(_WINDOW_PARAM_RE.search(k) for k in base_params) else None,
                switch_target=True,
            )
            p2 = {
                "id": "P2",
                "label": f"Switch to eligible task-free record ({core.short(alt, 38)})",
                "recommended": False,
                "summary": f"Run {', '.join(cases)} against eligible candidate {alt} (no always-due conflict)",
                "changes": f"{action_summary} on {alt} instead of {target}, then restore baseline",
                "target": alt,
                "window": alt_win,
                "baseline": alt_base,
                "cleanup": alt_clean,
                "residual_risk": "Low: candidate record avoids the always-due schedule",
                "unblocks": list(cases),
                "action": "approve",
                "approval_patch": _approval_patch(
                    plan,
                    item,
                    kind=kind,
                    summary=f"{action_summary} (on {alt})",
                    target=alt,
                    cases=cases,
                    parameters=alt_params,
                ),
            }
        else:
            p2 = _recheck_plan(
                "P2",
                route,
                cases,
                False,
                f"Search other records/tenants read-only (free per ADR 0007) for a task-free eligible target on {route}",
                "Read-only search for another eligible record",
            )
        p3 = _oos_plan("P3", target, cases, win_why)
        p4 = _skip_plan("P4", target, cases, observed)
        return False, win_why, [p1, p2, p3, p4]

    # Non-window blocker: missing eligible record, protocol/capability mismatch, or absent existing live data
    ro_only = item is None and all(approvals.case_is_read_only(by_case.get(cid, {})) for cid in cases)
    # Drop unnecessary blank window parameters on non-window saved-record changes
    non_win_base = {k: v for k, v in base_params.items() if not _WINDOW_PARAM_RE.search(k)}
    fixture_name = f"qa-sdet-{cases[0].lower()}-setup"
    fix_base = f"Confirm {fixture_name} does not exist on {route} before creation"
    fix_clean = f"Delete temporary record {fixture_name} on {route} and verify removal after {', '.join(cases)}"
    fix_params = _fill_parameters(
        non_win_base,
        window=NO_WINDOW_LABEL,
        baseline=fix_base,
        cleanup=fix_clean,
        target=f"{fixture_name} on {route}",
        switch_target=True,
    )
    fixture_plan: JsonObj = {
        "id": "P2",
        "label": f"Create temporary fixture ({fixture_name}) with cleanup",
        "recommended": False,
        "summary": f"Create temporary {fixture_name} on {route} to satisfy precondition, run {', '.join(cases)}, then delete it",
        "changes": f"Create temporary record {fixture_name} on {route} (absent -> created -> deleted on cleanup)",
        "target": f"{fixture_name} on {route}",
        "window": NO_WINDOW_LABEL,
        "baseline": fix_base,
        "cleanup": fix_clean,
        "residual_risk": "Low-medium: temporary qa-sdet- record exists briefly during the test and is deleted on cleanup",
        "unblocks": list(cases),
        "action": "approve",
        "approval_patch": _approval_patch(
            plan,
            item,
            kind="data_change",
            summary=f"Create and clean up temporary fixture {fixture_name} on {route} for {', '.join(cases)}",
            target=f"{fixture_name} on {route}",
            cases=cases,
            parameters=fix_params,
        ),
    }

    if candidates:
        alt = candidates[0]
        alt_base = f"Record existing fields of {alt} before running {', '.join(cases)}"
        alt_clean = (
            "None required (read-only)" if ro_only else f"Restore {alt} to recorded baseline after {', '.join(cases)}"
        )
        p1 = {
            "id": "P1",
            "label": f"Use eligible record ({core.short(alt, 42)}) (Recommended)",
            "recommended": True,
            "summary": f"Run {', '.join(cases)} using eligible record {alt} found by precheck",
            "changes": "None (read-only check on eligible record)"
            if ro_only
            else f"{action_summary} on {alt}, then revert",
            "target": alt,
            "window": "immediate (read-only)" if ro_only else NO_WINDOW_LABEL,
            "baseline": alt_base,
            "cleanup": alt_clean,
            "residual_risk": "Low: record verified eligible by precheck",
            "unblocks": list(cases),
            "action": "use_candidate" if ro_only else "approve",
            **(
                {}
                if ro_only
                else {
                    "approval_patch": _approval_patch(
                        plan,
                        item,
                        kind=kind,
                        summary=f"{action_summary} (on {alt})",
                        target=alt,
                        cases=cases,
                        parameters=_fill_parameters(
                            non_win_base,
                            window=NO_WINDOW_LABEL,
                            baseline=alt_base,
                            cleanup=alt_clean,
                            target=alt,
                            switch_target=True,
                        ),
                    )
                }
            ),
        }
    else:
        p1 = _recheck_plan(
            "P1",
            route,
            cases,
            True,
            f"Run read-only search across tenants/pages (free per ADR 0007) to locate an eligible record for {', '.join(cases)}",
            "Read-only search for an eligible record",
        )
    p3 = _oos_plan("P3", target, cases, observed)
    p4 = _skip_plan("P4", target, cases, observed)
    return True, "not window-gated", [p1, fixture_plan, p3, p4]


def propose_plans(
    plan: JsonObj,
    run_dir: str | Path,
    *,
    now: datetime | None = None,
    rules: str | None = None,
    tz: str = "",
) -> list[JsonObj]:
    """Generate 2-4 concrete resolution plans for every failed, errored, or stale live precheck blocker (Issue C).
    Every plan fills target, window, baseline, cleanup, changes, residual risk, and unblocks with zero blank parameters."""
    rule_text = workspace.read_rules(core.project_of(run_dir)) if rules is None else rules
    zi, _ = resolve_timezone(tz, run_dir, rule_text)
    ref_now = now or datetime.now().astimezone()
    if zi is not None:
        ref_now = ref_now.astimezone(zi)
    evals = evaluate(plan, run_dir, now=ref_now)
    if not evals:
        return []
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    already_blocked = blocked_ids(run_dir)
    failing = [
        ev
        for ev in evals
        if ev.state in ("fail", "error", "stale")
        and not has_accept_blocked_override(by_case.get(ev.item.case_id, {}))
        and ev.item.case_id not in already_blocked
    ]
    if not failing:
        return []
    plan_approvals = approvals.read(plan).items

    # Group failing checks by matching approval item (or case id when none) so one blocker = one question (C2)
    groups: dict[str, list[CheckEval]] = {}
    group_item: dict[str, approvals.ApprovalItem | None] = {}
    for ev in failing:
        cid = ev.item.case_id
        match = next(
            (
                it
                for it in plan_approvals
                if it.status != "declined"
                and (
                    cid in it.cases
                    or (not it.cases and it.routes and ev.item.route and workspace.covers(it.routes, [ev.item.route]))
                )
                and not approvals.is_read_only_target_scope(it, plan, rule_text)
            ),
            None,
        )
        gkey = match.id if match else cid
        groups.setdefault(gkey, []).append(ev)
        group_item[gkey] = match

    blockers: list[JsonObj] = []
    for gkey, evs in groups.items():
        item = group_item[gkey]
        cases = list(dict.fromkeys(ev.item.case_id for ev in evs))
        win_ok, win_reason, plans = _plans_for_blocker(plan, cases, evs, item, rule_text, ref_now)
        blockers.append(
            {
                "blocker_id": cases[0],
                "cases": cases,
                "approval_id": item.id if item else "",
                "route": next((ev.item.route for ev in evs if ev.item.route), ""),
                "window_possible": win_ok,
                "window_reason": win_reason,
                "checks": [
                    {
                        "case_id": ev.item.case_id,
                        "index": ev.item.index,
                        "check": ev.item.check,
                        "expect": ev.item.expect,
                        "state": ev.state,
                        "observed": ev.result.observed if ev.result else ev.reason,
                    }
                    for ev in evs
                ],
                "plans": plans,
            }
        )
    return blockers


def format_plans(blockers: list[JsonObj], run_dir: str | Path = "") -> str:
    """Format resolution plans as a Markdown table per blocker to print above AskUserQuestion / qa_ask (C2)."""
    if not blockers:
        return "No failed or stale precheck blockers to resolve."
    parts: list[str] = []
    for b in blockers:
        cases = ", ".join(b["cases"])
        obs = "; ".join(dict.fromkeys(c["observed"] for c in b["checks"] if c.get("observed")))
        head = f"### Blocker: {cases}" + (f" ({b['route']})" if b.get("route") else "")
        lines = [head, f"- **Precheck found:** {obs}"]
        if b.get("window_reason") and b["window_reason"] != "not window-gated":
            lines.append(f"- **Window check:** {b['window_reason']}")
        lines.append("")
        lines.append(
            "| Plan | Changes (from -> to) | Target | Window | Baseline | Cleanup / restore | Residual risk | Unblocks |"
        )
        lines.append("|---|---|---|---|---|---|---|---|")
        for p in b["plans"]:
            unblocks = ", ".join(p["unblocks"]) if p.get("unblocks") else "none"
            cells = [
                f"{p['id']}: {p['label']}",
                p["changes"],
                p["target"],
                p["window"],
                p["baseline"],
                p["cleanup"],
                p["residual_risk"],
                unblocks,
            ]
            lines.append("| " + " | ".join(str(c).replace("|", "\\|") for c in cells) + " |")
        if run_dir:
            lines.append("")
            lines.append(
                f"Apply choice with: `qa-mem precheck-apply '{run_dir}' {b['blocker_id']} <P1..P{len(b['plans'])}>`"
            )
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def _mark_checks_resolved(run: Path, blocker_checks: list[JsonObj], plan_id: str, summary: str) -> None:
    """Update blocker's failed checks in `.data/precheck.json` to `pass`, preserving original `checked_at` for staleness."""
    doc = load(run)
    targets = {(c["case_id"], c["index"]) for c in blocker_checks}
    updated_checks: list[CheckResult] = []
    for r in doc.checks:
        if (r.case_id, r.index) in targets:
            updated_checks.append(
                CheckResult(
                    case_id=r.case_id,
                    index=r.index,
                    route=r.route,
                    check=r.check,
                    expect=r.expect,
                    status="pass",
                    observed=f"{r.observed} [resolved by {plan_id}: {summary}]",
                    checked_at=r.checked_at,
                    build=r.build,
                    tenant=r.tenant,
                    run_id=r.run_id,
                    busy=r.busy,
                    candidates=r.candidates,
                )
            )
        else:
            updated_checks.append(r)
    _save_doc(
        run,
        PrecheckDoc(
            status="ok", block_scope="", summary="", build=doc.build, checks=updated_checks, timezone=doc.timezone
        ),
    )


def apply_plan(
    run_dir: str | Path,
    case_id: str,
    plan_id: str,
    *,
    now: datetime | None = None,
    rules: str | None = None,
    tz: str = "",
) -> str:
    """`qa-mem precheck-apply`: apply a chosen resolution plan directly to `plan.json` (and precheck state) so
    dispatch needs no further question (C4)."""
    run = run_folder.require_dir(run_dir, "precheck-apply")
    cid = workspace.flat(case_id)
    pid = workspace.flat(plan_id).upper()
    if not cid or not pid:
        raise core.BadInput("precheck-apply: give <case-id> and <plan-id> (e.g. TC-1 P1)")
    plan = plan_file.load(run)
    blockers = propose_plans(plan, run, now=now, rules=rules, tz=tz)
    blocker = next((b for b in blockers if b["blocker_id"] == cid or cid in b["cases"]), None)
    if blocker is None:
        raise core.BadInput(f"precheck-apply: no failed or stale precheck blocker found for {cid}")
    chosen = next((p for p in blocker["plans"] if str(p.get("id", "")).upper() == pid), None)
    if chosen is None:
        avail = ", ".join(str(p.get("id")) for p in blocker["plans"])
        raise core.BadInput(f"precheck-apply: unknown plan {pid} for {cid} (available: {avail})")

    action = chosen["action"]
    cases = list(blocker["cases"])
    if action == "recheck":
        route = chosen.get("route") or blocker.get("route") or "<route>"
        return (
            f"precheck-apply: {cid} {pid} selected (read-only search); run "
            f"`qa-mem dispatch '{run}' --route '{route}' --mode precheck` to discover an eligible target, then re-run "
            f"`qa-mem precheck-plans '{run}'`"
        )

    if action == "skip":
        obs = "; ".join(dict.fromkeys(c["observed"] for c in blocker["checks"] if c.get("observed")))
        for c in cases:
            block_case(run, c, obs)
        plan_path = run_folder.plan(run)
        with workspace.qa_out_lock(run):
            raw = json.loads(plan_path.read_text(encoding="utf-8-sig"))
            for c_obj in raw.get("cases") or []:
                if isinstance(c_obj, dict) and workspace.flat(c_obj.get("id")) in cases:
                    c_obj["precheck_override"] = OVERRIDE_ACCEPT_BLOCKED
            approvals.decline_for_cases(raw, cases)
            core.write(plan_path, json.dumps(raw, indent=1, ensure_ascii=False) + "\n")
        return f"precheck-apply: {cid} {pid} skipped; recorded BLOCKED (blocked_by: precheck) for {', '.join(cases)}"

    plan_path = run_folder.plan(run)
    with workspace.qa_out_lock(run):
        raw = json.loads(plan_path.read_text(encoding="utf-8-sig"))
        if action == "out_of_scope":
            reason = workspace.flat(chosen.get("reason")) or "precheck precondition unsatisfied"
            case_set = set(cases)
            raw_cases = [c for c in (raw.get("cases") or []) if isinstance(c, dict)]
            raw_tickets = [
                t for t in (raw.get("tickets") or []) if isinstance(t, dict) and workspace.flat(t.get("key"))
            ]
            single_tkey = plan_file.key(raw_tickets[0]) if len(raw_tickets) == 1 else ""
            # Mark any AC whose covering cases (scoped by ticket) are all being moved out of scope
            case_ac_map: dict[tuple[str, str], set[str]] = {}
            moved_by_ticket: dict[str, list[str]] = {}
            for c_obj in raw_cases:
                ccid = workspace.flat(c_obj.get("id"))
                ctk = workspace.flat(c_obj.get("ticket")).upper() or single_tkey
                if ccid in case_set and ctk:
                    moved_by_ticket.setdefault(ctk, []).append(ccid)
                ac_val = c_obj.get("ac")
                tokens = ac_val if isinstance(ac_val, list) else re.split(r"[,;]", str(ac_val or ""))
                for tok in tokens:
                    k = re.sub(r"\s+", "", str(tok)).upper()
                    if k:
                        case_ac_map.setdefault((ctk, k), set()).add(ccid)
            excluded_labels: list[str] = []
            for t in raw_tickets:
                tkey = plan_file.key(t)
                t_excluded: list[str] = []
                for ac in t.get("acs") or []:
                    if not isinstance(ac, dict):
                        continue
                    aid = workspace.flat(ac.get("id"))
                    akey = re.sub(r"\s+", "", aid).upper()
                    cov = case_ac_map.get((tkey, akey), set())
                    if cov and cov <= case_set:
                        ac["excluded"] = {"reason": reason, "decided_by": "user", "ref": f"precheck {pid}"}
                        t_excluded.append(aid)
                        excluded_labels.append(aid)
                if t_excluded or tkey in moved_by_ticket:
                    t_label = ", ".join(t_excluded or moved_by_ticket[tkey])
                    t_plan = t.get("plan")
                    if not isinstance(t_plan, dict):
                        t_plan = {}
                        t["plan"] = t_plan
                    t_oos = t_plan.get("out_of_scope")
                    if not isinstance(t_oos, list):
                        t_oos = plan_file.texts(t_oos)
                        t_plan["out_of_scope"] = t_oos
                    t_oos.append(f"{t_label}: {reason}")
            label = ", ".join(excluded_labels or cases)
            if not raw_tickets:
                oos = raw.setdefault("out_of_scope", [])
                if isinstance(oos, list):
                    oos.append(f"{label}: {reason}")
            raw["cases"] = [c for c in raw_cases if workspace.flat(c.get("id")) not in case_set]
            for imp in raw.get("impact_map") or []:
                if isinstance(imp, dict) and isinstance(imp.get("covering_cases"), list):
                    ic = [workspace.flat(x) for x in imp["covering_cases"] if workspace.flat(x)]
                    if ic and any(x in case_set for x in ic):
                        kept = [x for x in ic if x not in case_set]
                        imp["covering_cases"] = kept
                        if not kept and not workspace.flat(imp.get("exclusion_reason")):
                            imp["exclusion_reason"] = reason
                            imp["decided_by"] = "user"
                            imp["ref"] = f"precheck {pid}"
            approvals.decline_for_cases(raw, case_set)
            core.write(plan_path, json.dumps(raw, indent=1, ensure_ascii=False) + "\n")
            res_msg = f"precheck-apply: {cid} {pid} marked out_of_scope ({label}: {reason})"
        elif action == "use_candidate":
            chosen_target = chosen["target"]
            for c_obj in raw.get("cases") or []:
                if isinstance(c_obj, dict) and workspace.flat(c_obj.get("id")) in cases:
                    note = f"Precheck target selected ({pid}): {chosen_target}"
                    prev = workspace.flat(c_obj.get("notes"))
                    c_obj["notes"] = f"{prev}; {note}" if prev else note
            approvals.mark_reviewed_if_clear(raw)
            core.write(plan_path, json.dumps(raw, indent=1, ensure_ascii=False) + "\n")
            _mark_checks_resolved(run, blocker["checks"], pid, chosen["summary"])
            res_msg = f"precheck-apply: {cid} {pid} selected eligible read-only target '{chosen_target}'"
        else:
            # action == "approve": fill approval item and mark reviewed only if no sibling pending item remains
            patch = chosen["approval_patch"]
            approvals.upsert_item(raw, patch, reviewed=False)
            approvals.mark_reviewed_if_clear(raw)
            is_reviewed = approvals.read(raw).reviewed is True
            core.write(plan_path, json.dumps(raw, indent=1, ensure_ascii=False) + "\n")
            _mark_checks_resolved(run, blocker["checks"], pid, chosen["summary"])
            res_msg = (
                f"precheck-apply: {cid} {pid} applied to {patch['id']} (target='{patch['target']}', "
                f"window='{chosen['window']}', reviewed={'true' if is_reviewed else 'false'})"
            )
    _unblock_cases(run, cases)
    return res_msg
