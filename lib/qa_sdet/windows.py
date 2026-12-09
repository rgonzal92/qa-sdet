"""Time windows (GLOSSARY: Live device effect, Saved-record change): whether a text asks for a window (a live device
effect does, a saved-record change not due during the run never does), a window's text read into UTC and a short one
warned, a task's window length, and the solver: the earliest, shortest conflict-free window within the time rules
qa-rules.md declares (safety_rules' `WindowRules`) and the busy times the prechecks saw (`compute_window`). Pure: a
function that needs the clock is given it, and nothing here reads a file. Imports core, workspace and safety_rules."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

from . import core, safety_rules, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Sequence
    from datetime import tzinfo
    from zoneinfo import ZoneInfo


SINGLE_ACTION_WINDOW_MINUTES = 5  # shortest practical window for a single live action after read-only prep
MULTI_STEP_WINDOW_MINUTES = 10  # multi-step live workflow, multiple cases, or a task due during the run
DEFAULT_WINDOW_MINUTES = SINGLE_ACTION_WINDOW_MINUTES
MIN_WINDOW_MINUTES = 5  # floor below which even a prepared live run will likely run out before teardown
WINDOW_STEP_MINUTES = 5  # round proposed window starts to clean 5-minute marks
WINDOW_LEAD_MIN = 2  # minimum lead minutes from now before a proposed window starts
_HORIZON_DAYS = 8  # the days from now the solver tries

_IANA_TZ_RE = re.compile(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+)*")
_DIRECT_LIVE_EFFECT_RE = re.compile(
    r"\b(?:quick|live|direct|field|device)\s+commands?\b"
    r"|\b(?:issue|execute|run|dispatch|send)\s+(?:an?\s+|the\s+)?(?:quick|live|device|control)\s+commands?\b"
    r"|\b(?:upload|download|push|flash|sync|resync)\w*\s+(?:to|from|on|onto)\s+(?:a\s+|the\s+)?(?:device|controller|receiver|unit|field)\b"
    # the same with what is sent named between (`Download the database to the controller`), and a command by its verb
    r"|\b(?:upload|download|push|flash|sync|resync|send)\w*\s[^.;]{0,60}?\b(?:to|from|onto)\s+(?:an?\s+|the\s+)?(?:device|controller|receiver|unit)\b"
    r"|\bcommand(?:s|ed|ing)?\s+(?:an?\s+|the\s+)?(?:device|controller|receiver|unit)s?\b"
    # a control mode or a program the device is put into, no command named (`Set the controller to flash`); a group, a
    # unit of measure or a record's field it is set to is no such thing (found by the audit, #177)
    r"|\b(?:set|put|switch|place)\w*\s+(?:an?\s+|the\s+)?(?:device|controller|receiver|unit)s?\s+(?:back\s+)?(?:to|into)\s+"
    r"(?:an?\s+|the\s+)?(?:flash\w*|manual|program\b|(?:timing\s+)?plan\s+\d|pattern\s+\d|free[- ]?run|preempt\w*"
    r"|override|standby|[\w'-]+\s+(?:mode|operation|control)\b)"
    r"|\b(?:device|controller|receiver|firmware)\s+(?:upload|download|sync|command)\b"
    # a mode by its name, never its label or text being edited (`Edit the manual mode description text`)
    r"|\b(?:control|operating|flash|override|manual)\s*[- ]?mode\b(?!\s+(?:description|label|text|name|title|caption"
    r"|tooltip|help|translation|string|field|column)s?\b)"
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
# a zone written as an offset: `Z`, `UTC`, `GMT`, `UTC+1`, `GMT-05:00`, `+01:00` (found by the audit, #174: `UTC+1`
# was read as UTC); `_OFFSET_PARTS_RE` reads one
_OFFSET = r"(?:Z|UTC|GMT)(?:\s*[+-]\d{1,2}(?::?\d{2})?)?(?![\w:])|[+-]\d{2}:?\d{2}(?![\w:])"
_OFFSET_PARTS_RE = re.compile(r"(?:Z|UTC|GMT)?\s*(?:([+-])(\d{1,2})(?::?(\d{2}))?)?", re.I)
_UTC_WORD = r"\s+(?:UTC|GMT)(?:\s*[+-]\d{1,2}(?::?\d{2})?)?(?![\w:])"
_ISO_TS_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:T(\d{1,2}:\d{2}(?::\d{2})?)(Z|[+-]\d{2}:?\d{2})?"
    rf"| (\d{{1,2}}:\d{{2}}:\d{{2}})(Z|{_UTC_WORD}|[+-]\d{{2}}:?\d{{2}})?"
    rf"| (\d{{1,2}}:\d{{2}})(Z|{_UTC_WORD}|\+\d{{2}}:?\d{{2}})?)",
    re.I,
)
_ISO_SEP_RE = re.compile(r"^(?:to|through|until|and|[-–—/]|[.]{2})$", re.I)
# what may follow a window's clock range: an offset, a label zone in brackets after it (`-06:00 (America/Chicago)`,
# the solver's own), or an IANA zone with its area (`America/Chicago`)
_IANA_AREA = r"[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+"
_ZONE_AFTER_RE = re.compile(
    rf"\s*(?:(?P<off>{_OFFSET})(?:\s*\(\s*{_IANA_AREA}\s*\))?|\(\s*(?P<bzone>{_IANA_AREA})\s*\)|(?P<zone>{_IANA_AREA}))",
    re.I,
)
_WORD_AFTER_RE = re.compile(r"\s*\(?\s*(?:[A-Za-z]|[+-]\d)")  # a word, a bracketed one, or an offset it can't read
_DATE_CLOCK_RANGE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2})\s*(?:to|[-–—]|through)\s*(?:(\d{4}-\d{2}-\d{2})[T ])?(\d{1,2}:\d{2})"
    rf"\s*({_OFFSET})?",
    re.I,
)
_CLOCK_RANGE_RE = re.compile(
    rf"\b(\d{{1,2}}:\d{{2}})\s*(?:to|[-–—]|through)\s*(\d{{1,2}}:\d{{2}})\s*({_OFFSET})?\b",
    re.I,
)
# a busy time's recurrence (`runs daily at 14:00`): read as busy every day (_extract_busy)
_RECURS = r"(?:daily|nightly|every\s+(?:day|night|weekday)|each\s+(?:day|night)|on\s+weekdays)"
_SINGLE_DUE_RE = re.compile(
    rf"\b(?:due|scheduled|fires?|runs?|starts?|executes?|triggers?)\s+(?:{_RECURS}\s+)?(?:at\s+)?(\d{{1,2}}:\d{{2}})"
    rf"\s*({_OFFSET})?\b",
    re.I,
)
_SINGLE_CLOCK_RE = re.compile(rf"(?:\b(\d{{4}}-\d{{2}}-\d{{2}})[T ])?\b(\d{{1,2}}:\d{{2}})\s*({_OFFSET})?", re.I)
_TWELVE_HOUR_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b\.?", re.I)
# a day parse_window can't anchor: a relative word, a weekday or a date in another form than YYYY-MM-DD (found by the
# audit: `tomorrow 14:00-14:10` and `12/10/2026 02:00-02:10` read as today's clock range); read only with no ISO date
_OTHER_DAY_RE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)day|next\s+\w+"
    r"|this\s+(?:morning|afternoon|evening|night|week))\b"
    r"|\b(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b\.?(?=\s*\d)"
    r"|\b\d{1,2}[/.]\d{1,2}(?:[/.]\d{2,4})?\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b",
    re.I,
)
_AM_PM_RE = re.compile(r"\b\d{1,2}(?::\d{2})?\s*[ap]\.?m\b", re.I)  # a 12-hour clock: `2:00 PM` is no 02:00
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# the window texts resolution_plans writes for a run that needs no free time (`immediate 5-min run ...`, `none
# possible; execute immediately ...`): the dispatch gate checks a run from now for them (is_immediate_run)
_IMMEDIATE_RE = re.compile(r"\s*(?:none\s+possible;\s*)?(?:immediate(?:ly)?|execute\s+immediately)\b", re.I)
_ALWAYS_BUSY_RE = re.compile(
    r"\b(?:always(?:[- ]due)?|all[- ]day|24\s*/\s*7|continuous(?:ly)?|non[- ]?stop|every\s+(?:minute|second|5\s*min)|"
    r"no\s+(?:free|open|clear|task[- ]free)\s+(?:window|slot)|targets?\s+[^.;]{0,60}\s+all[- ]day|"
    r"runs?\s+(?:24\s*hours?|all[- ]day|continuously)|entire\s+day)\b",
    re.I,
)


@core.record
class Seen:
    """What one precheck saw of the schedule, as the solver reads it (a recorded result's `busy` and `observed`)."""

    busy: tuple[str, ...]  # each busy range recorded with `precheck-record --busy`, or `always`
    observed: str  # the precheck's observed line, which may name busy times too


# ---------- whether a text asks for a window
def is_window_param(key: str) -> bool:
    """Whether an approval parameter name represents a time window."""
    return bool(_WINDOW_PARAM_RE.search(key))


def is_live_device_effect(text: str) -> bool:
    """Whether `text` describes a live device effect (GLOSSARY: Live device effect) that requires a time window."""
    if _DIRECT_LIVE_EFFECT_RE.search(text):
        return True
    return _due_during_run(text)


def is_non_due_saved_record_change(text: str) -> bool:
    """Whether `text` describes a saved-record change not due during the run (GLOSSARY: Saved-record change)."""
    if is_live_device_effect(text):
        return False
    if _NOT_DUE_RE.search(text):
        return True
    return bool(_SAVED_CRUD_RE.search(text))


def names_busy_time(observed: str) -> bool:
    """Whether a precheck's observed text names a busy time: an always-due task, a task due at a time, a clock range,
    or a window conflict in words."""
    return bool(
        _ALWAYS_BUSY_RE.search(observed)
        or _SINGLE_DUE_RE.search(observed)
        or _DATE_CLOCK_RANGE_RE.search(observed)
        or _CLOCK_RANGE_RE.search(observed)
        or _OBS_WINDOW_CONFLICT_RE.search(observed)
    )


def _due_during_run(text: str) -> bool:
    return bool(_DUE_DURING_RUN_RE.search(_NOT_DUE_RE.sub(" ", text)))


def task_minutes(cases: int, steps: int, said: str) -> int:
    """Shortest practical live-effect window for a task: 5 min for a single quick action, 10 min for several cases
    (`cases`), a multi-step workflow (`steps`, its longest case's, 6 or more) or a task coming due during the run
    (`said`, the task's words: the approval's summary, the cases' titles and steps)."""
    if cases > 1 or steps >= 6 or _due_during_run(said):
        return MULTI_STEP_WINDOW_MINUTES
    return SINGLE_ACTION_WINDOW_MINUTES


# ---------- a window's text
def load_zone(name: str) -> ZoneInfo | None:
    """Load an IANA timezone via stdlib `zoneinfo.ZoneInfo`, or None when invalid/unknown."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # ~1 ms: only a zone named pays for it

    s = workspace.flat(name)
    if not s or not _IANA_TZ_RE.fullmatch(s):
        return None
    try:
        return ZoneInfo(s)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return None


def _zone_after(tail: str, default_tz: tzinfo, strict: bool) -> tzinfo | None:
    """The zone the text right after a clock range names (`tail`): an offset (_OFFSET), an IANA zone with its area, or
    none (`default_tz`). `strict`, an approved window's: a word there that is neither (`EST`, `Eastern`, `(Chicago
    time)`) makes it unreadable, None (found by the audit, #174: such a word was dropped and the window read in the
    agency's zone); else, a busy time's, that word is no zone and the default stands."""
    zi: tzinfo | None = None
    if m := _ZONE_AFTER_RE.match(tail):
        zi = _offset_tz(m.group("off")) if m.group("off") else load_zone(m.group("bzone") or m.group("zone"))
    if zi is not None:
        return zi
    return None if strict and _WORD_AFTER_RE.match(tail) else default_tz


def _offset_tz(tok: str | None) -> tzinfo | None:
    """The zone an offset token names (`Z`, `UTC`, `GMT+1`, `UTC-05:00`, `+0100`), or None: no token, or an offset
    past ±14:59."""
    m = _OFFSET_PARTS_RE.fullmatch(workspace.flat(tok)) if tok else None
    if not m:
        return None
    if not m.group(1):
        return UTC
    hours, minutes = int(m.group(2)), int(m.group(3) or 0)
    if hours > 14 or minutes > 59:
        return None
    return timezone((-1 if m.group(1) == "-" else 1) * timedelta(hours=hours, minutes=minutes))


def is_immediate_run(text: str) -> bool:
    """Whether an approval's window text asks for a run from now: resolution_plans' own (`immediate 5-min run ...`,
    `none possible; execute immediately ...`), which the dispatch gate checks as a run from now, not as a window."""
    return bool(_IMMEDIATE_RE.match(text))


def parse_window(text: str, ref_now: datetime) -> tuple[datetime, datetime] | None:
    """Parse a deterministic time window from an approval parameter value into UTC `(start, end)`, or None.
    Supports ISO timestamps (`2026-12-08T14:00Z to 2026-12-08T14:15Z`), dated ranges (`2026-12-08 14:00-14:15`),
    and same-day clock ranges (`14:00-14:15`, interpreted in `ref_now`'s timezone unless Z/UTC/offset is given). None
    too for a day it can't anchor (`tomorrow`, `Friday`, `12/10/2026`, `Dec 10`), a 12-hour clock (`2:00 PM`) and a
    date with no clock range beside it: never today's clock range by guess (found by the audit)."""
    s = workspace.flat(text)
    if _AM_PM_RE.search(s) or (not _ISO_DATE_RE.search(s) and _OTHER_DAY_RE.search(s)):
        return None
    return _read_window(s, ref_now, strict=True)


def _read_window(text: str, ref_now: datetime, *, strict: bool = False) -> tuple[datetime, datetime] | None:
    """parse_window's reading of `text`, and a busy time's the precheck saw (_extract_busy), read leniently: a word
    after its clock range is no zone, and its day aside, a range is read as today's (the solver repeats an undated one
    on every day). `strict`, an approved window's: a date with no clock range beside it, or a word after the range that
    names no zone it can read, makes it none."""
    s = workspace.flat(text)
    if not s:
        return None
    base_tz = ref_now.tzinfo or UTC
    zone = lambda tok, tail: _offset_tz(tok) if tok else _zone_after(tail, base_tz, strict)
    isos = list(_ISO_TS_RE.finditer(s))
    if len(isos) >= 2 and _ISO_SEP_RE.fullmatch(s[isos[0].end() : isos[1].start()].strip()):
        m1, m2 = isos[0], isos[1]
        tz1 = m1.group(3) or m1.group(5) or m1.group(7)
        tz2 = m2.group(3) or m2.group(5) or m2.group(7)
        if (fallback_tz := zone(tz2 or tz1, s[m2.end() :])) is None:
            return None
        pts: list[datetime] = []
        for iso_m in (m1, m2):
            d_s = iso_m.group(1)
            t_s = iso_m.group(2) or iso_m.group(4) or iso_m.group(6)
            tz_tok = iso_m.group(3) or iso_m.group(5) or iso_m.group(7)
            if (tz := _offset_tz(tz_tok) if tz_tok else fallback_tz) is None:
                return None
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
        hm1, hm2 = safety_rules.clock_hm(t1), safety_rules.clock_hm(t2)
        if hm1 and hm2:
            if (tz := zone(tz_tok, s[m.end() :])) is None:
                return None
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
    if strict and _ISO_DATE_RE.search(s):
        return None
    if m := _CLOCK_RANGE_RE.search(s):
        t1, t2, tz_tok = m.groups()
        hm1, hm2 = safety_rules.clock_hm(t1), safety_rules.clock_hm(t2)
        if hm1 and hm2:
            if (tz := zone(tz_tok, s[m.end() :])) is None:
                return None
            local_now = ref_now.astimezone(tz)
            start = local_now.replace(hour=hm1[0], minute=hm1[1], second=0, microsecond=0)
            end = local_now.replace(hour=hm2[0], minute=hm2[1], second=0, microsecond=0)
            if end < start:
                end += timedelta(days=1)
            return start.astimezone(UTC), end.astimezone(UTC)
    return None


def _window_minutes(text: str, ref_now: datetime | None = None) -> int | None:
    """Duration in minutes of a parseable window string, or None when unparseable (its day aside: a length is the same
    on any day, so `tomorrow 14:00-14:02` is still warned)."""
    win = _read_window(text, ref_now or datetime.now().astimezone())
    if win is None:
        return None
    return round((win[1] - win[0]).total_seconds() / 60)


def short_window_warning(text: str, ref_now: datetime | None = None) -> str:
    """Warning text when `text` names a window shorter than `MIN_WINDOW_MINUTES` (5 min), else ''. `ref_now`: the
    clock a same-day range is read on (the local clock when not given)."""
    mins = _window_minutes(text, ref_now)
    if mins is None or mins >= MIN_WINDOW_MINUTES:
        return ""
    return (
        f"window ({workspace.flat(text)}) is {mins} min, under the {MIN_WINDOW_MINUTES}-min realistic explorer "
        "runtime and will likely run out before the run finishes"
    )


# ---------- the solver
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


def _to_24h(text: str) -> str:
    """`text` with each 12-hour clock written as a 24-hour one (`2:00 PM` -> `14:00`): a busy time's (found by the
    audit, #175: `2:00 PM-2:30 PM` was read as 02:00)."""

    def hm(m: re.Match[str]) -> str:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if not 1 <= hour <= 12 or minute > 59:
            return m.group(0)
        return f"{hour % 12 + (12 if m.group(3).lower() == 'p' else 0):02d}:{minute:02d}"

    return _TWELVE_HOUR_RE.sub(hm, text)


def _parse_single_clock(
    text: str, ref_now: datetime, dur_min: int = DEFAULT_WINDOW_MINUTES
) -> tuple[datetime, datetime] | None:
    """A busy time named by one clock (`due at 14:00`, `2026-12-10 14:00`): `dur_min` from it, on its date when it
    names one, else today."""
    m = _SINGLE_CLOCK_RE.search(text)
    hm = safety_rules.clock_hm(m.group(2)) if m else None
    if not m or not hm:
        return None
    tz = _offset_tz(m.group(3)) or ref_now.tzinfo or UTC
    if m.group(1):
        try:
            y, mo, da = map(int, m.group(1).split("-"))
            start = datetime(y, mo, da, hm[0], hm[1], tzinfo=tz).astimezone(UTC)
        except ValueError:
            return None
    else:
        start = ref_now.astimezone(tz).replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).astimezone(UTC)
    return start, start + timedelta(minutes=dur_min)


@core.record
class _Busy:
    """The busy times the prechecks saw, as the solver keeps clear of them (_extract_busy)."""

    always: str  # why no window is possible (an always-due task), '' for none
    intervals: list[tuple[datetime, datetime]]  # each busy time in UTC, an undated one on every day the solver tries
    unread: list[str]  # each recorded `--busy` entry no time could be read from


def _within(m: re.Match[str], spans: list[tuple[int, int]]) -> bool:
    return any(a <= m.start() and m.end() <= b for a, b in spans)


def _extract_busy(seen: Sequence[Seen], ref_now: datetime) -> _Busy:
    """The busy times of the structured `busy` entries and the `observed` text, a 12-hour clock read as one. A busy time
    with no date (`14:00-14:20`, `tomorrow 14:00-14:20`, `14:00-14:20 daily`, `runs daily at 14:00`) is busy at that
    time on every day the solver considers (found by the audit, #175: read as today's alone, the solver proposed
    tomorrow's window on top of it)."""
    found: list[tuple[tuple[datetime, datetime], bool]] = []  # each with whether its text names its date
    unread: list[str] = []
    for res in seen:
        for raw in res.busy:
            entry = _to_24h(raw)
            if _ALWAYS_BUSY_RE.search(entry):
                return _Busy(res.observed or raw, [], [])
            if win := _read_window(entry, ref_now) or _parse_single_clock(entry, ref_now):
                found.append((win, bool(_ISO_DATE_RE.search(entry))))
            else:
                unread.append(raw)
        obs = _to_24h(res.observed)
        if obs and _ALWAYS_BUSY_RE.search(obs):
            return _Busy(res.observed, [], [])
        spans: list[tuple[int, int]] = []  # the text a busy time was read from: a shorter match inside it is none
        for pattern, dated in ((_DATE_CLOCK_RANGE_RE, True), (_CLOCK_RANGE_RE, False)):
            for m in pattern.finditer(obs):
                if not _within(m, spans) and (win := _read_window(m.group(0), ref_now)):
                    found.append((win, dated))
                    spans.append(m.span())
        for m in _SINGLE_DUE_RE.finditer(obs):
            if not _within(m, spans) and (single := _parse_single_clock(m.group(0), ref_now)):
                found.append((single, False))
    local = ref_now.tzinfo or UTC
    every_day = lambda t, n: (t.astimezone(local) + timedelta(days=n)).astimezone(UTC)  # the same clock, day n
    intervals = [
        (every_day(s, n), every_day(e, n)) if n else (s, e)
        for (s, e), dated in found
        for n in ((0,) if dated else range(-1, _HORIZON_DAYS + 1))
    ]
    return _Busy("", sorted(intervals), unread)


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


def rule_minutes(wr: safety_rules.WindowRules, minutes: int) -> int:
    """A task's `minutes` kept to qa-rules.md's length limits (`wr`): cut to its most, raised to its least, at least 1.
    The solver's window length, and the dispatch gate's run from now (precheck.time_refusals)."""
    if wr.max_minutes is not None:
        minutes = min(minutes, wr.max_minutes)
    if wr.min_minutes is not None:
        minutes = max(minutes, wr.min_minutes)
    return max(1, minutes)


def _on_weekend(start: datetime, end: datetime) -> bool:
    """Whether the time from `start` to `end` runs on a Saturday or Sunday in `start`'s zone: a window that ends as
    Saturday begins runs on none of it."""
    last = max(start, end - timedelta(microseconds=1)).astimezone(start.tzinfo or UTC).date()
    days = min((last - start.date()).days, 6)
    return any((start.date() + timedelta(days=n)).weekday() >= 5 for n in range(days + 1))


def rule_conflict(wr: safety_rules.WindowRules, start: datetime, end: datetime) -> str:
    """Why the time from `start` to `end` (aware, in the agency's zone) breaks qa-rules.md's window constraints (`wr`),
    as compute_window reads them, or '' when it keeps to them: its length too, and every day it runs on (found by the
    audit: a 5-hour window passed `at most 10 minutes`, Friday 23:55 to Saturday 00:05 passed `weekdays only`). Names a
    time, never a rule's words (ADR 0007)."""
    hm = lambda t: f"{t[0]:02d}:{t[1]:02d}"
    # the time that passes, never the wall clock's (found by the audit, #179: across a daylight-saving change the
    # gate refused the solver's own window, and a 120-minute window passed `at most 60 minutes`)
    minutes = (end.astimezone(UTC) - start.astimezone(UTC)).total_seconds() / 60
    if wr.max_minutes is not None and minutes > wr.max_minutes:
        return f"longer than {wr.max_minutes} min"
    if wr.min_minutes is not None and minutes < wr.min_minutes:
        return f"shorter than {wr.min_minutes} min"
    if wr.weekdays_only and _on_weekend(start, end):
        return "on a weekend (weekdays only)"
    if wr.allowed_start and (start.hour, start.minute) < wr.allowed_start:
        return f"before {hm(wr.allowed_start)}"
    if wr.allowed_end and (end.date() != start.date() or (end.hour, end.minute) > wr.allowed_end):
        return f"after {hm(wr.allowed_end)}"
    tz = start.tzinfo or UTC
    for b1, b2 in wr.blackouts:
        for d in {start.date() - timedelta(days=1), start.date(), end.date()}:
            bs = datetime(d.year, d.month, d.day, b1[0], b1[1], tzinfo=tz)
            be = datetime(d.year, d.month, d.day, b2[0], b2[1], tzinfo=tz) + timedelta(days=1 if b2 <= b1 else 0)
            if start < be and end > bs:
                return f"inside the blocked time {hm(b1)}-{hm(b2)}"
    return ""


def compute_window(
    seen: Sequence[Seen],
    rules: str = "",
    *,
    now: datetime,
    duration_min: int | None = None,
    tz: str = "",
) -> tuple[str | None, str]:
    """The earliest, shortest conflict-free window from `now` (in `tz` when given, else in `now`'s own zone), within the
    time rules of qa-rules.md (`rules`, its text) and clear of the busy times the prechecks saw (`seen`), at least
    `duration_min` long (5 min when not given). Returns `(window_text, explanation)`; `window_text` is None when no
    conflict-free window exists."""
    ref_now = now
    if tz:
        zi = load_zone(tz)
        if zi is None:
            raise core.BadInput(f"invalid timezone {tz!r}: use an IANA name like America/Chicago")
        ref_now = ref_now.astimezone(zi)
    local_tz = ref_now.tzinfo or UTC
    local_now = ref_now.astimezone(local_tz)
    seen_busy = _extract_busy(seen, ref_now)
    if seen_busy.always:
        return None, f"no window possible: {seen_busy.always}"
    busy = seen_busy.intervals
    unread = "".join(
        f"; could not read the busy time '{core.short(u, 80)}': check it is clear" for u in seen_busy.unread
    )

    wr = safety_rules.parse(rules).window
    dur_min = rule_minutes(wr, duration_min or DEFAULT_WINDOW_MINUTES)
    dur = timedelta(minutes=dur_min)

    cand = _round_up_step((local_now.astimezone(UTC) + timedelta(minutes=WINDOW_LEAD_MIN)).astimezone(local_tz))
    horizon_utc = local_now.astimezone(UTC) + timedelta(days=_HORIZON_DAYS)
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
        if wr.weekdays_only and _on_weekend(cand, end_local):  # it runs into Saturday: the weekend branch rolls on
            next_d = cand.date() + timedelta(days=1)
            cand = datetime(next_d.year, next_d.month, next_d.day, tzinfo=local_tz).astimezone(UTC).astimezone(local_tz)
            continue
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
        if notes := [core.short(workspace.flat(t), 90) for n, t in safety_rules.lines(rules) if n in wr.lines][:2]:
            why += f" (respects qa-rules.md: {'; '.join(notes)})"
        if dur_min < MIN_WINDOW_MINUTES:
            why += f"; warning: {dur_min} min is under the {MIN_WINDOW_MINUTES}-min realistic explorer runtime and will likely run out"
        return _fmt_window(cand, end_local), why + unread
    return None, "no window possible: busy or blackout intervals cover every allowed slot" + unread
