"""Safety rules (GLOSSARY: Safety rule): the project's qa-rules.md read once, into one record (`RuleKinds`) of kinds and
line numbers, never a rule's words (ADR 0007: a warning names a rule's kind and its line; the words would reach the
plugin log). Plain Markdown, no format of its own: each line is read alone, its bullet or heading mark dropped
(`lines`, the one place a line is split and its mark dropped), and a rule worded otherwise turns no check on; the run's
approval review still reads the file itself. One pure parse of a text (`parse`, what tests call) and one read for a run
folder (`read`); and a `decided_by: "rule"` exclusion's quoted `ref` matched against the lines (`exclusion_error`).
Every regex that reads a qa-rules.md line is here. Imports only core and workspace."""

from __future__ import annotations

import re

from . import core, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from pathlib import Path


RULE_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|#+)\s*")
BAN_RE = re.compile(r"\b(?:never|do\s+not|don'?t|forbid\w*|prohibit\w*|must\s+not|cannot|can'?t|ban(?:ned)?)\b", re.I)
APPROVAL_RE = re.compile(r"\bapprov\w*|\bexplicit\s+permission\b|\bask\s+(?:the\s+)?user\b", re.I)
# Conditional/gating clause on a prohibition (`never X unless ...`, `do not X without ...`): gated, not a hard ban
CONDITIONAL_RULE_RE = re.compile(
    r"\b(?:unless|without|except\s+(?:with|when|if|for)|only\s+(?:with|when|if|after|under|for))\b",
    re.I,
)
_RULE_PREFIX_RE = re.compile(r"^\s*(?:qa-rules\.md\s*[:–—-]\s*|rule\s*[:–—-]\s*)", re.I)  # how a `ref` cites a line
WINDOW_RE = re.compile(r"\b(?:window|interval|time\s*range|duration|time\s*slot)s?\b", re.I)
LIMIT_RE = re.compile(
    r"\b(?:earliest|shortest|fastest|nearest|soonest|minimum|minimal|limit\w*|only|must|never|do\s+not|don'?t|avoid"
    r"|restrict\w*)\b",
    re.I,
)
_AN_APPROVAL = r"(?:an?\s+|any\s+|the\s+|prior\s+|explicit\s+|user(?:'?s)?\s+)*(?:approv\w*|permission)"
# an approval a rule line waives rather than asks for (`needs no approval`, `does not require approval`): dropped
# before the line is read, so its `not` bans nothing and its `approval` gates nothing (found in real use: `allowed
# without approval` read as a gate made the lint ask for an approval the rules had just waived)
WAIVED_RE = re.compile(
    rf"\b(?:do(?:es)?\s+not|don'?t|doesn'?t|never)\s+(?:need|require)s?\s+{_AN_APPROVAL}"
    rf"|\b(?:needs?|requires?)\s+no\s+{_AN_APPROVAL}"
    rf"|\bno\s+{_AN_APPROVAL}\s+(?:is\s+)?(?:needed|required|necessary)\b"
    rf"|\b{_AN_APPROVAL}\s+(?:is\s+not|isn'?t|is\s+never)\s+(?:needed|required|necessary)\b",
    re.I,
)
# the same waiver said as a permission (`allowed without approval`, `may export without asking`): only in a line with
# no ban and no negation, where `never X without approval` and `not allowed without approval` are gates
NEGATED_RE = re.compile(r"\b(?:not|never|no|nor)\b|n't\b", re.I)
ALLOWED_WITHOUT_RE = re.compile(
    rf"\b(?:allowed|permitted|fine|ok(?:ay)?|free|can|may)\b[^.;]{{0,40}}?\bwithout\s+(?:asking\b|{_AN_APPROVAL})",
    re.I,
)
# a condition left in a waiver's line (`... unless it holds personal data`, `... if under 100 rows`): the line still asks
WAIVER_LIMIT_RE = re.compile(r"\b(?:unless|except|if|when|only|but)\b", re.I)
ONE_TARGET_RE = re.compile(
    r"\b(?:only|single|one|dedicated|default|approved)\s+(?:\w+\s+){0,2}?(?:device|target|record|receiver|controller"
    r"|unit|tenant|site)s?\b|\btarget\s*scope\b|\bbeyond\s+the\s+default\b|\bother\s+(?:device|record|target|receiver"
    r"|user)s?\b",
    re.I,
)
# a line that explicitly restricts viewing/reading (otherwise reads are free, ADR 0007); opening an edit or create form
# is an action, never a read (`do not open the edit dialog` bans no viewing)
_OPEN_TO_READ = r"open(?!\s+(?:an?\s+|the\s+|any\s+)?(?:edit|create|new|add)\b)"
EXPLICIT_VIEW_BAN_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|must\s+not|cannot|can'?t|forbid\w*|prohibit\w*|restrict\w*)\s+"
    rf"(?:to\s+)?(?:view|read|inspect|{_OPEN_TO_READ}|browse|list|access)\b"
    rf"|\b(?:requires?|needs?)\s+(?:explicit\s+)?(?:user\s+)?approval\s+to\s+(?:view|read|inspect|{_OPEN_TO_READ})\b",
    re.I,
)
FORM_KIND = "open a create or edit form"
ACTION_KINDS = {  # a rule-gated kind of action: how a rule line names it (plan_lint's STEP_KINDS: how a step does it)
    "deactivate or disable": (  # the verb, never `disabled` describing a control (`bypass disabled controls`)
        r"\b(?:deactivat\w*|disabl(?:e|es|ing)\b)"
        r"|\bdisabled\b(?!\s+(?:controls?|buttons?|fields?|inputs?|states?|elements?|options?|tabs?|links?|items?)\b)"
    ),
    "export": r"\bexport\w*",
    "outbound email, SMS or notification": r"\b(?:e-?mail|sms|text\s+message|notification)s?\b",
    "sync": r"\b(?:re)?sync\w*|\bsynchroni[sz]\w*",
    "live command": (  # a command to a device, never any `commands` (`shell commands` is none)
        r"\b(?:live|quick|device|field|control|controller|direct)\s+commands?\b"
        r"|\bcommands?\s+(?:to|on)\s+(?:an?\s+|the\s+|any\s+)?(?:devices?|controllers?|receivers?|units?|field)\b"
        r"|\b(?:send|issue|dispatch)\w*\s+(?:(?!shell\b|terminal\b|cli\b|sql\b|git\b)\w+\s+){0,2}commands?\b"
    ),
    "delete or remove": r"\b(?:delet|remov)\w*",
    # free while no rule names it (ADR 0007); a step of it is read from the steps as written, not a step regex
    FORM_KIND: (  # the form as what a line gates, never as where another action happens (`in`)
        r"\b(?:open|enter|click)\w*\s+(?:an?\s+|the\s+|any\s+|into\s+|on\s+)?['\"]?(?:edit|create)\b"
        r"|(?<!\bin )(?<!\bin an )(?<!\bin a )(?<!\bin the )(?<!\binside )(?<!\bwithin )"
        r"\b(?:edit|create)(?:\s*/\s*(?:edit|create))?\s+(?:mode|forms?|dialogs?|modals?|drawers?|wizards?)\b"
    ),
}
# the ACTION_KINDS that change no data, whose approval a rule may waive: the others change data or a device, which the
# explorer does only under a MAY CHANGE line, so a waiver can't spare their ask
NO_DATA_CHANGE = ("export",)

# the window solver's lines (windows.compute_window): allowed hours, blackouts, a start or end limit, a duration
_RULE_CLOCK_RANGE_RE = re.compile(r"\b(\d{1,2}:\d{2})\s*(?:to|and|[-–—]|through)\s*(\d{1,2}:\d{2})\b", re.I)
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
# each window mark as `read` keeps it, in the order a line's marks are listed
WINDOW_MARKS = (
    "window: allowed hours",
    "window: blackout",
    "window: earliest start",
    "window: latest end",
    "window: max duration",
    "window: min duration",
    "window: weekdays only",
)
TIMEZONE_MARK = "timezone"
# the agency's timezone a line names: `timezone: <IANA>` or `Area/Location` (resolution_plans' agency timezone, tier 2)
_RULES_IANA_RE = re.compile(r"\b([A-Za-z]+/[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)?)\b")
_RULES_TZ_LABEL_RE = re.compile(r"\b(?:time\s*zone|tz)\s*[:=]\s*([A-Za-z_]+(?:/[A-Za-z0-9_+-]+)*)\b", re.I)


@core.record
class WindowRules:
    """The time-window constraints qa-rules.md declares, for windows.compute_window: none for a file with none."""

    allowed_start: tuple[int, int] | None = None  # the latest start any allowed-hours line gives
    allowed_end: tuple[int, int] | None = None  # the earliest end any allowed-hours line gives
    blackouts: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = ()  # each forbidden range (night hours: the day)
    max_minutes: int | None = None  # the shortest maximum length a line gives
    min_minutes: int | None = None  # the longest minimum length a line gives
    weekdays_only: bool = False  # a line keeps the run to weekdays
    lines: tuple[int, ...] = ()  # the lines that set a constraint, by number


@core.record
class RuleKinds:
    """What a project's qa-rules.md declares, by kind and line number only (parse): every check it turns on."""

    clock: bool  # a rule limits time windows (`the shortest window`, `08:00 only`)
    banned: list[str]  # the ACTION_KINDS a rule bans, no approval allowing it
    gated: list[str]  # the ACTION_KINDS a rule allows only with an approval
    allowed: list[str]  # the NO_DATA_CHANGE kinds a rule waives approval for, no other rule gating or banning them
    read: dict[int, list[str]]  # each line that turned a check on (counted from the first line with text): its kinds
    one_target: bool  # a rule keeps actions on a default or dedicated target
    view_ban: bool  # a rule explicitly forbids viewing/reading beyond a target (otherwise reads are free)
    hard_bans: tuple[int, ...]  # the lines that ban with no approval or condition to allow it, by number
    window: WindowRules  # the time-window constraints
    timezone: str  # the first valid IANA timezone a line names, or ''


def lines(rules: str) -> list[tuple[int, str]]:
    """Each line of qa-rules.md (its text, workspace.read_rules) that has text: its number, counted from 1 as `read`
    counts it, and its text with its bullet or heading mark dropped."""
    return [
        (n, plain)
        for n, raw in enumerate(rules.splitlines(), 1)
        if workspace.flat(plain := RULE_BULLET_RE.sub("", raw))
    ]


def read(run_dir: str | Path | None) -> RuleKinds:
    """The rules of the run folder's project (workspace.read_rules), parsed; none without a run folder."""
    return parse(workspace.read_rules(core.project_of(run_dir)) if run_dir else "")


def parse(rules: str) -> RuleKinds:
    """The kinds of rule qa-rules.md (its text) declares, each line read alone: a waiver dropped first (_reading), then
    its kinds, its hard-ban reading, its window constraints and the timezone it names."""
    kinds = RuleKinds(False, [], [], [], {}, False, False, (), WindowRules(), "")
    said = lines(rules)
    window, window_marks = _window(said)
    zone, zone_at = _timezone(said)
    hard: list[int] = []
    for n, plain in said:
        line, limited, waived = _reading(plain)
        kinds.allowed += [k for k in waived if k not in kinds.allowed]
        clock = bool(WINDOW_RE.search(line) and LIMIT_RE.search(line))
        one = bool(ONE_TARGET_RE.search(line))
        view = bool(EXPLICIT_VIEW_BAN_RE.search(line))
        kinds.clock, kinds.one_target, kinds.view_ban = (
            kinds.clock or clock,
            kinds.one_target or one,
            kinds.view_ban or view,
        )
        marks = ["clock limit"] * clock + ["one target"] * one + ["view ban"] * view + [f"allowed: {k}" for k in waived]
        ban, ask = _ban_ask(line, limited)
        hard += [n] * (ban and not ask)
        for label, named in ACTION_KINDS.items():
            if not re.search(named, line, re.I) or not (ban or ask):
                continue
            mine = kinds.gated if ask else kinds.banned
            marks.append(f"{'gated' if ask else 'banned'}: {label}")
            mine += [label] * (label not in mine)
        marks += window_marks.get(n, []) + [TIMEZONE_MARK] * (n == zone_at)
        if marks:
            kinds.read[n] = marks
    kinds.gated = [g for g in kinds.gated if g not in kinds.banned]  # a hard ban outranks an approval
    kinds.allowed = [a for a in kinds.allowed if a not in kinds.gated + kinds.banned]  # so does any gate
    kinds.hard_bans, kinds.window, kinds.timezone = tuple(hard), window, zone
    return kinds


# where a line's clauses end: a `;`, or a sentence's `.`, `!` or `?` before a space or the line's end (never in `08:00`
# or `1.5`); the end kept with its clause
_CLAUSE_END_RE = re.compile(r"(;|[.!?](?=\s|$))")


def _reading(plain: str) -> tuple[str, bool, list[str]]:
    """A line as it is read for bans, gates, the view ban, the clock limit and the one-target rule, whether a waiver's
    condition is left in it (then it still asks), and the NO_DATA_CHANGE kinds it waives approval for. A waiver is
    scoped to its own clause (#161): in a line of two clauses or more, a clause that waives with no condition left
    (_waived) is dropped whole, and only the kinds named in the clauses dropped are waived; the rest of the line, and
    a line with no such clause or of one clause, is read whole as _waived reads it, its kinds waived when it waives
    with no condition left."""
    parts = _CLAUSE_END_RE.split(plain)
    clauses = [(text, end) for text, end in zip(parts[::2], [*parts[1::2], ""], strict=True) if text.strip()]
    free = [text for text, _ in clauses if (said := _waived(text))[0] != text and not said[1]]
    if len(clauses) > 1 and free:
        line, limited = _waived("".join(text + end for text, end in clauses if text not in free))
        return line, limited, [k for k in NO_DATA_CHANGE if any(re.search(ACTION_KINDS[k], c, re.I) for c in free)]
    line, limited = _waived(plain)
    waived = line != plain and not limited
    return line, limited, [k for k in NO_DATA_CHANGE if waived and re.search(ACTION_KINDS[k], plain, re.I)]


def _waived(plain: str) -> tuple[str, bool]:
    """A line with the approval it waives dropped (WAIVED_RE; ALLOWED_WITHOUT_RE in a line with no ban or negation),
    and whether a condition is left in the line it waived (WAIVER_LIMIT_RE): then the line still asks."""
    line = WAIVED_RE.sub(" ", plain)
    line = line if BAN_RE.search(line) or NEGATED_RE.search(line) else ALLOWED_WITHOUT_RE.sub(" ", line)
    return line, line != plain and bool(WAIVER_LIMIT_RE.search(line))


def _ban_ask(line: str, limited: bool) -> tuple[bool, bool]:
    """Whether a line (as _waived leaves it) bans, and whether it asks: an approval, a waiver's condition, or a ban's
    condition (`never X unless ...`). A line that bans and does not ask is a hard ban."""
    ban = bool(BAN_RE.search(line))
    return ban, bool(APPROVAL_RE.search(line) or limited or (ban and CONDITIONAL_RULE_RE.search(line)))


def clock_hm(val: str) -> tuple[int, int] | None:
    """`HH:MM` as (hour, minute), or None for no time of day."""
    h_s, _, m_s = val.partition(":")
    try:
        h, m = int(h_s), int(m_s)
    except ValueError:
        return None
    return (h, m) if 0 <= h <= 23 and 0 <= m <= 59 else None


def _to_minutes(num: str, unit: str) -> int:
    n = int(num)
    return n * 60 if unit.lower().startswith("h") else n


def _window(said: list[tuple[int, str]]) -> tuple[WindowRules, dict[int, list[str]]]:
    """The time-window constraints of the lines (allowed hours, blackouts, a start or end limit, min/max duration,
    weekdays only), each line split into clauses at `;` and `. `, and each line's window marks. Hours that cross
    midnight (`only between 22:00 and 05:00`, or a start limit later than the end limit) are no day range: the day
    between them is a blackout (found by the audit: such a line was dropped whole, and a daytime window proposed)."""
    allowed_start: tuple[int, int] | None = None
    allowed_end: tuple[int, int] | None = None
    not_before: tuple[int, int] | None = None  # the latest start limit (`no ... before`, `only after`)
    not_after: tuple[int, int] | None = None  # the earliest end limit (`no ... after`, `only before`)
    blackouts: list[tuple[tuple[int, int], tuple[int, int]]] = []
    max_min: int | None = None
    min_min: int | None = None
    weekdays = False
    marks: dict[int, list[str]] = {}
    for n, plain in said:
        line = workspace.flat(plain)
        hit: set[str] = set()
        for clause in (c.strip() for c in re.split(r";|\.(?:\s+|$)", line) if c.strip()):
            blackout_m = _BLACKOUT_LINE_RE.search(clause)
            allowed_part = clause[: blackout_m.start()] if blackout_m else clause
            if blackout_m:
                for rm in _RULE_CLOCK_RANGE_RE.finditer(clause[blackout_m.start() :]):
                    hm1, hm2 = clock_hm(rm.group(1)), clock_hm(rm.group(2))
                    if hm1 and hm2 and hm1 != hm2:
                        blackouts.append((hm1, hm2))
                        hit.add("window: blackout")
            if allowed_part and (m := _ALLOWED_HOURS_RE.search(allowed_part)):
                hm1, hm2 = clock_hm(m.group(1)), clock_hm(m.group(2))
                if hm1 and hm2 and hm1 < hm2:
                    allowed_start = max(allowed_start, hm1) if allowed_start else hm1
                    allowed_end = min(allowed_end, hm2) if allowed_end else hm2
                    hit.add("window: allowed hours")
                elif hm1 and hm2 and hm1 > hm2:  # over midnight: the day between is out
                    blackouts.append((hm2, hm1))
                    hit.add("window: allowed hours")
            for pat in (_NO_BEFORE_RE, _ONLY_AFTER_RE):
                if (m := pat.search(clause)) and (hm := clock_hm(m.group(1))):
                    not_before = max(not_before, hm) if not_before else hm
                    hit.add("window: earliest start")
            for pat in (_NO_AFTER_RE, _ONLY_BEFORE_RE):
                if (m := pat.search(clause)) and (hm := clock_hm(m.group(1))):
                    not_after = min(not_after, hm) if not_after else hm
                    hit.add("window: latest end")
            if (m := _MAX_DUR_RE.search(clause)) and (mins := _to_minutes(m.group(1), m.group(2))) > 0:
                max_min = min(max_min, mins) if max_min is not None else mins
                hit.add("window: max duration")
            if (m := _MIN_DUR_RE.search(clause)) and (mins := _to_minutes(m.group(1), m.group(2))) > 0:
                min_min = max(min_min, mins) if min_min is not None else mins
                hit.add("window: min duration")
            if _WEEKDAYS_RE.search(clause):
                weekdays = True
                hit.add("window: weekdays only")
        if hit:
            marks[n] = [m for m in WINDOW_MARKS if m in hit]
    if not_before and not_after and not_before > not_after:
        # shortcut: two limits that cross are one night window, whatever action each line is about; compare the
        # lines' action kinds when a project time-limits different actions
        blackouts.append((not_after, not_before))
        not_before = not_after = None
    if not_before:
        allowed_start = max(allowed_start, not_before) if allowed_start else not_before
    if not_after:
        allowed_end = min(allowed_end, not_after) if allowed_end else not_after
    window = WindowRules(
        allowed_start=allowed_start,
        allowed_end=allowed_end,
        blackouts=tuple(blackouts),
        max_minutes=max_min,
        min_minutes=min_min,
        weekdays_only=weekdays,
        lines=tuple(marks),
    )
    return window, marks


def _timezone(said: list[tuple[int, str]]) -> tuple[str, int]:
    """The first valid IANA timezone the lines name (`timezone: <IANA>` before a bare `Area/Location` on each line)
    and its line's number, or ('', 0)."""
    for n, plain in said:
        line = workspace.flat(plain)
        for m in (*_RULES_TZ_LABEL_RE.finditer(line), *_RULES_IANA_RE.finditer(line)):
            if zone := _zone(m.group(1)):
                return zone, n
    return "", 0


def _zone(name: str) -> str:
    """An IANA timezone's key (stdlib zoneinfo, imported here: only a line that names one pays for it), or ''."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(name).key
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return ""


def exclusion_error(ref: str, rules: str = "") -> str:
    """Why a `decided_by: "rule"` exclusion's `ref` is invalid, or '' when it quotes a hard ban: read as a rule line
    is read (_reading, _ban_ask) and, with qa-rules.md's text, matched against its lines, one of them a hard ban."""
    clean = _RULE_PREFIX_RE.sub("", RULE_BULLET_RE.sub("", ref)).strip()
    if not clean:
        return "needs a `ref` quoting a hard-ban rule from qa-rules.md"
    line, limited, _ = _reading(clean)
    ban, ask = _ban_ask(line, limited)
    if ask:
        return (
            "quotes an approval-gated or conditional rule, not a hard ban: make it a case with a pending `approvals` "
            "item instead"
        )
    if not ban:
        return (
            "does not quote a hard-ban (FORBIDDEN) rule: only hard bans may exclude an AC; approval-gated actions "
            "need a case with a pending `approvals` item"
        )
    if rules.strip():
        want = _norm(RULE_BULLET_RE.sub("", clean))
        matched = [
            n
            for n, plain in lines(rules)
            if (cand := _norm(plain)) and min(len(want), len(cand)) >= 12 and (want in cand or cand in want)
        ]
        if not matched:
            return "does not match a hard-ban rule in qa-rules.md"
        if not set(matched) & set(parse(rules).hard_bans):
            return (
                "matches an approval-gated rule in qa-rules.md, not a hard ban: make it a case with a pending "
                "`approvals` item instead"
            )
    return ""


def _norm(plain: str) -> str:
    """A line (its mark dropped) as a `ref` is matched against it: its `qa-rules.md:` or `rule:` prefix dropped, lower
    case, its edge punctuation and quotes trimmed, one space between words."""
    return " ".join(_RULE_PREFIX_RE.sub("", plain).lower().strip(" .,;:\"'`").split())
