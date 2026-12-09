"""The explorer's brief as a format both sides share: the head keys and block headings brief.py writes (its head lines,
the MAY CHANGE block, the card's heading), locators.py (the card's FRAME: line) and cards.py (the card's open sections),
and the one reader of each: the head (`head`, a BriefHead), the MAY CHANGE lines (`may_change`), the frame prefixes
(`frames`) and the card's open sections (`open_sections`, read from the card alone). brief.py stays the writer; no
other module parses a brief's text. Imports only core."""

from __future__ import annotations

import re

from . import core

# the head's `key: value` lines (head_line), in the order brief._brief_head writes them: each a BriefHead field
ROUTE, TARGET, OUT, SLUG, RUN_ID, REFS = "route", "target", "out", "slug", "run_id", "refs"
MODE, FAULTS, CASES, TENANT, SECTION, LIVE_CHECKS = "mode", "faults", "cases", "tenant", "section", "live_checks"
HEAD_KEYS = (ROUTE, TARGET, OUT, SLUG, RUN_ID, REFS, MODE, FAULTS, CASES, TENANT, SECTION, LIVE_CHECKS)
NO_CASES = "none"  # the `cases:` line of a brief that gives no case: a head line needs a value
HEAD_END = "## "  # the head ends at the first section heading: the card and page text below it never name the run

MAY_CHANGE = "MAY CHANGE"  # the heading of the approved lines: `MAY CHANGE (...):`, one `- ` line each
NOTHING = MAY_CHANGE + ": nothing"  # the heading when the user approved no change
ITEM = "- "  # a MAY CHANGE line

CARD = "## Card"  # the card's heading: it runs to the next `## ` heading or the brief's end

FRAME = "FRAME:"  # the card's line naming the frame prefixes, each in backticks

# the card's open sections: what an explore run must check or say why not (audit's stop check reads them back)
UNVISITED_STATES = "UNVISITED STATES"
UNEXERCISED_ENDPOINTS = "UNEXERCISED ENDPOINTS"
UNTESTED_TARGETS = "UNTESTED TARGETS"
UNTRIED = "UNTRIED"  # written `UNTRIED: <heuristics>` (`none`: every one tried), or a first visit's NO CARD line
OPEN_SECTIONS = (UNVISITED_STATES, UNEXERCISED_ENDPOINTS, UNTESTED_TARGETS, UNTRIED)  # the rest `<name> (...): ...`
_UNTRIED_RE = re.compile(rf"^(?:{UNTRIED}: (?!none$)\S|NO CARD for .+\. Untried heuristics: \S)", re.M)


@core.record
class BriefHead:
    """A brief's head as dispatch wrote it (brief._brief_head): each field its line's value, "" for a line the brief
    lacks (no brief, or one written before that line)."""

    route: str = ""  # the page the explorer tests
    target: str = ""  # the route's URL: page-start opens it
    out: str = ""  # the run folder
    slug: str = ""  # names the brief and the run file
    run_id: str = ""  # this dispatch's run id: the run file, the run marker and the plugin log name it
    refs: str = ""  # the plugin's references folder
    mode: str = (
        ""  # one of run_folder.MODE_NAMES as written (an older version's "locators": run_folder.mode reads None)
    )
    faults: str = ""  # "yes": the run marker lets the explorer inject faults
    cases: list[str] | None = None  # the given cases' ids ([] for `none`); None for a brief written before the line
    tenant: str = ""  # the tenant memory saw last (core.last_tenant)
    section: str = ""  # how the explorer reaches a section that keeps its host page's URL (ADR 0015)
    live_checks: list[str] | None = None  # precheck mode: `TC-1#1, TC-2#1` checks owed by this explorer


def head_line(key: str, value: object) -> str:
    """One head line as the reader reads it back."""
    return f"{key}: {value}"


_HEAD_LINE = re.compile(r"([a-z_]+): (.+)")


def head(text: str) -> BriefHead:
    """The head of a brief's text: its `key: value` lines up to its first `## ` section, the first of each key, keys
    the head doesn't write left out. BriefHead() for no text."""
    said: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith(HEAD_END):
            break
        m = _HEAD_LINE.fullmatch(line)
        if m and m.group(1) in HEAD_KEYS and m.group(1) not in said:
            said[m.group(1)] = m.group(2).strip()
    cases = said.pop(CASES, None)
    ids = (
        None if cases is None else [] if cases == NO_CASES else [x for x in (c.strip() for c in cases.split(",")) if x]
    )
    lc = said.pop(LIVE_CHECKS, None)
    lc_ids = None if lc is None else [] if lc == NO_CASES else [x for x in (c.strip() for c in lc.split(",")) if x]
    return BriefHead(**said, cases=ids, live_checks=lc_ids)


_MAY_CHANGE = re.compile(
    rf"^(?:(?P<nothing>{re.escape(NOTHING)})\b|{re.escape(MAY_CHANGE)} \()[^\n]*\n"
    rf"(?P<items>(?:{re.escape(ITEM)}[^\n]*(?:\n|$))*)",
    re.M,
)


def may_change(text: str) -> list[str] | None:
    """What a brief told its explorer it may change: the approved lines, [] for `MAY CHANGE: nothing`, and None for a
    brief with no such block (one written before the rule, or for an older version's locators run): it promised
    nothing, so nothing a run did under it is held against it. The first block is dispatch's own: the card and the
    rules come after it."""
    m = _MAY_CHANGE.search(text)
    if not m:
        return None
    return [] if m.group("nothing") else [x[len(ITEM) :] for x in m.group("items").splitlines()]


def frames(text: str) -> list[str]:
    """The frame prefixes (`locator('#app').contentFrame().`) the brief's first FRAME: line names, each once, in its
    order: the one most pages load in first."""
    line = re.search(rf"^{re.escape(FRAME)}.*$", text, re.M)
    return list(dict.fromkeys(re.findall(r"`([^`]+\.contentFrame\(\)\.)`", line.group() if line else "")))


def quoted(text: str) -> str:
    """A project's own text (qa-rules.md, the known bugs) as a brief holds it: a line that spells the card's heading
    gets one leading space, still a heading to a reader of Markdown, so the brief's one CARD line is its writer's
    (found by the code audit: `## Card` in qa-rules.md hid the card's open sections from the stop check)."""
    return "".join(" " + x if x.rstrip() == CARD else x for x in text.splitlines(keepends=True))


def _card(text: str) -> str:
    """The brief's card: from its CARD heading line to the next `## ` heading, '' for a brief with none. The project's
    text around it spells no CARD line (quoted)."""
    lines = text.splitlines()
    start = next((i + 1 for i, x in enumerate(lines) if x.rstrip() == CARD), len(lines))
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


def open_sections(text: str) -> list[str]:
    """The names of the card's open sections (OPEN_SECTIONS) its card lists, in that order: a ticket brief has none."""
    said = _card(text)
    has = lambda k: _UNTRIED_RE.search(said) if k == UNTRIED else re.search(rf"^{re.escape(k)} \(", said, re.M)
    return [k for k in OPEN_SECTIONS if has(k)]
