"""The Jira comment (`JIRA.md`, GLOSSARY): one Markdown file per ticket, ready to paste into a Jira Cloud comment;
never posted (ADR 0009: the handoff prints the command, the user runs it). After a run (`comment`), renders five
sections in order:
1. QA Status (`**QA Status: PASS** ✅`, `**QA Status: FAIL** ❌`, or preserved non-final label and icon)
2. Build (latest releases) from optional externally resolved release metadata (never the tested build or a guessed tag)
3. Acceptance Criteria (result icon, AC ID, plain-language summary; no duplicate verdict text)
4. Test Cases / Results (result icon, case ID, short title, and 2-4 bullets from recorded execution only)
5. Defects (one concise line per confirmed defect observed during the run, distinguishing known issues from new
   findings and linking existing Jira keys when available; omitted when none)
Before a run (`plan_comment`): what the plan covers and the questions to answer before testing, never a verdict. Every
result, id and question is the one results decided and REPORT.md shows: this module only lays them out, never judges
them."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from . import bug_draft, core, md, plan_file, report_blocks, results, scrub, workspace
from .report_blocks import sentence

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj
    from .report_blocks import Folder, TicketResult


# ---------- edges: plain text in, escaped once
def _part(title: str, lines: list[str]) -> str:
    """`**Title**` and its list, each line escaped; '' with nothing to list."""
    return f"**{title}**\n\n" + "\n".join(f"- {md.jira_text(x)}" for x in lines) if lines else ""


def _labelled(label: str, text: str) -> str:
    """`**Label:** <text>`, the text escaped."""
    return f"**{label}:** {md.jira_text(text)}"


def _join(parts: list[str]) -> str:
    return "\n\n".join(x for x in parts if x) + "\n"


_BAD_URL_RE = re.compile(r"[\s\\\"'<>()\[\]`]")


def _safe_url(v: object) -> str:
    """An http(s) URL safe inside a Markdown link target (no credentials, whitespace, quotes, brackets or parens)."""
    if not isinstance(v, str):
        return ""
    s = v.strip()
    if not s or _BAD_URL_RE.search(s) or scrub.redact(s) != s:
        return ""
    try:
        u = urlsplit(s)
        host = u.hostname or ""
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not host or "@" in u.netloc or "%" in host:
        return ""
    return s


_LINK_LABEL_ESCAPE_RE = re.compile(r"([\\*`~\[\]])|(?<![A-Za-z0-9])_(?=[A-Za-z0-9_])|(?<=[A-Za-z0-9_])_(?![A-Za-z0-9])")


def _md_link(label: str, url: str) -> str:
    """`[label](url)` with exact label preserved (intraword `_` kept) and Markdown link/formatting chars escaped."""
    safe = _safe_url(url)
    plain = "" if label is None or isinstance(label, bool) else " ".join(str(label).split())
    text = _LINK_LABEL_ESCAPE_RE.sub(lambda m: "\\" + m.group(0), plain).replace("](", "]\\(")
    return f"[{text}]({safe})" if safe else md.jira_text(label)


def _jira_link(key: str, cfg: JsonObj) -> str:
    """A Jira key linked to `<jiraBaseUrl>/browse/<KEY>` when configured with a valid jiraBaseUrl, else plain key."""
    k = " ".join(core.as_text(key).split())
    base = core.jira_base_url(cfg.get("jiraBaseUrl")) if isinstance(cfg, dict) else ""
    return f"[{k}]({base}/browse/{k})" if base and workspace.KEY_RE.fullmatch(k) else md.jira_text(k)


# ---------- 1. QA Status
STATUS_LABEL = {"PASSED": "PASS", "FAILED": "FAIL"}
STATUS_SYMBOL = {
    "PASSED": "✅",
    "PASS": "✅",
    "FAILED": "❌",
    "FAIL": "❌",
    "BLOCKED": "⚠️",
    "NOT STARTED": "⏳",
}
CASE_SYMBOL = {"PASS": "✅", "FAIL": "❌", "BLOCKED": "⚠️", "QUESTION": "⚠️", "NOT_RUN": "⏭️"}


def _qa_status(v: results.TicketVerdict) -> str:
    """`**QA Status: PASS** ✅`, `**QA Status: FAIL** ❌`, or the preserved non-final label and icon (`BLOCKED` ⚠️),
    with `Tested X of Y ticket ACs` on the line below whenever the ticket has ACs."""
    raw = plan_file.text(v.qa_status)
    label = STATUS_LABEL.get(raw, raw)
    sym = STATUS_SYMBOL.get(raw) or STATUS_SYMBOL.get(label, "")
    head = f"**QA Status: {md.jira_text(label)}** {sym}" if sym else f"**QA Status: {md.jira_text(label)}**"
    return f"{head}\nTested {v.acs_tested} of {v.acs_total} ticket ACs" if v.acs_total else head


# ---------- 2. Build (latest releases)
_UNVERIFIED_STATUSES = {"unverified", "unknown", "error", "failed", "missing", "unavailable"}
_RELEASE_ITEM_KEYS = (
    "label",
    "product",
    "name",
    "tag",
    "release",
    "version",
    "url",
    "release_url",
    "verified",
    "status",
)


def _release_items(raw: object, ticket_key: str) -> tuple[list[JsonObj], str]:
    """Extract (release entry dicts, top-level release index URL) from optional externally resolved release metadata."""
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)], ""
    if not isinstance(raw, dict):
        return [], ""
    top_index = _safe_url(raw.get("index_url") or raw.get("releases_url"))
    want = ticket_key.strip().upper()
    if want:
        for k, v in raw.items():
            if isinstance(k, str) and k.strip().upper() == want and k.lower() not in ("releases", "items"):
                items, sub_index = _release_items(v, "")
                return items, sub_index or top_index
    for field in ("releases", "items"):
        if isinstance(raw.get(field), list):
            return [x for x in raw[field] if isinstance(x, dict)], top_index
    if any(k in raw for k in _RELEASE_ITEM_KEYS):
        return [raw], ""
    return [], top_index


def _releases(raw: object, ticket_key: str) -> str:
    """`**Build (latest releases)**`: each supplied product label and exact release tag as a Markdown link, or an
    unverified notice with its release index link when supplied. Never substitutes the tested build or guesses a tag."""
    items, top_index = _release_items(raw, ticket_key)
    lines: list[str] = []
    for item in items:
        label = scrub.redact(plan_file.text(item.get("label") or item.get("product") or item.get("name")))
        tag = scrub.redact(plan_file.text(item.get("tag") or item.get("release") or item.get("version")))
        url = _safe_url(item.get("url") or item.get("release_url"))
        index_url = _safe_url(item.get("index_url") or item.get("releases_url")) or top_index
        status = plan_file.text(item.get("status")).lower()
        verified = item.get("verified") is not False and status not in _UNVERIFIED_STATUSES and bool(tag) and bool(url)
        if verified:
            link = _md_link(tag, url)
            lines.append(f"- {md.jira_text(label)}: {link}" if label else f"- {link}")
        else:
            idx = f" ({_md_link('release index', index_url)})" if index_url else ""
            if label:
                lines.append(f"- {md.jira_text(label)}: could not be verified{idx}")
            else:
                lines.append(f"- Release could not be verified{idx}")
    if not lines:
        if top_index:
            lines = [f"- Latest releases could not be verified ({_md_link('release index', top_index)})."]
        else:
            lines = ["- Latest releases could not be verified (no release metadata supplied)."]
    return "**Build (latest releases)**\n\n" + "\n".join(lines)


# ---------- 3. Acceptance Criteria
def _ac_symbol(r: results.AcResult) -> str:
    """An AC status's symbol: not met ❌, excluded or not (a test of it ran and failed, #185); excluded/omitted/
    partially-excluded ⚠️; met ✅; never reached ⏭️ (no case, or its cases not run); else ⚠️."""
    if r.status == "Not Met":
        return "❌"
    if r.excluded_reason:
        return "⚠️"
    if r.status == "Met":
        return "✅"
    if r.status == "Not Verified" and (r.gap or all(st == "NOT_RUN" for _, st in r.stuck)):
        return "⏭️"
    return "⚠️"


def _ac_head(r: results.AcResult) -> str:
    """`AC-1 <plain-language summary>`: preserves AC ID and requirement summary without duplicate verdict text;
    appends `— not tested: <reason>` for excluded, omitted or partially-excluded ACs, `— excluded: <reason>` for one a
    test of which ran and failed (Not Met)."""
    base = " ".join(x for x in (plan_file.text(r.id), plan_file.text(r.ac.get("text")).rstrip(".")) if x) or "(no text)"
    if r.excluded_reason:
        said = "excluded" if r.status == "Not Met" else "not tested"
        return f"{base} — {said}: {plan_file.text(r.excluded_reason).rstrip('.')}"
    return base


def _acceptance_criteria(i: TicketResult) -> str:
    """`**Acceptance Criteria**`: one concise line per criterion (icon, AC ID, summary), omitting duplicate verdict text."""
    return _part("Acceptance Criteria", [f"{_ac_symbol(r)} {_ac_head(r)}" for r in i.verdict.acs])


# ---------- 4. Test Cases / Results
MAX_CASE_BULLETS = 4
_CHECK_CHARS = 240  # keep each execution bullet concise

# Fixture identifiers and temporary record names stripped from execution bullets
_QA_SDET_NOUNS = (
    r"zone|record|item|note|entry|user|agency|group|plan|schedule|device|incident|alert|"
    r"corridor|detector|signal|profile|rule|report|view|preset|filter|file|row|test\s+\w+"
)
_FIXTURE_SUBS = (
    (re.compile(r"(?i)\b(?:named|called)\s+['\"`]?qa-sdet-[\w.-]+['\"`]?"), ""),
    (re.compile(rf"(?i)\b({_QA_SDET_NOUNS})\s+['\"`]?qa-sdet-[\w.-]+['\"`]?"), r"\1"),
    (re.compile(r"(?i)['\"`]?\bqa-sdet-[\w.-]+\b['\"`]?"), "the temporary test record"),
    (re.compile(r"(?i)(?:[\w./-]+/)?(?:upload-)?fixtures/[\w.-]+"), "a sample file"),
    (re.compile(r"(?i)\b(?:named|called)\s+['\"`]?[\w.-]*fixtures?[\w.-]*['\"`]?"), ""),
    (re.compile(r"(?i)\bfixture\s+['\"`][^'\"`]+['\"`]"), "test data"),
    (
        re.compile(
            r"\b[Ff]ixture\s+(?:[A-Za-z0-9]*[_-][A-Za-z0-9_-]+|[A-Za-z]+\d+[A-Za-z0-9_-]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)"
        ),
        "test data",
    ),
    (
        re.compile(rf"(?i)\b({_QA_SDET_NOUNS})\s+['\"`]?(?:[\w.-]+[-_]fixtures?|fixtures?[-_][\w.-]+)['\"`]?"),
        r"\1",
    ),
    (re.compile(r"(?i)['\"`]?\b(?:[\w.-]+[-_]fixtures?(?:[-_][\w.-]+)?|fixtures?[-_][\w.-]+)\b['\"`]?"), "test data"),
)

# Incidental calendar dates and timestamps stripped from execution bullets (the generic word "date" stays intact)
_DATE_ATOM = (
    r"(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|\d{4}[-/]\d{2}[-/]\d{2}"
    r"|\d{1,2}/\d{1,2}/\d{4}"
    r"|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4})"
)
_DATE_SUBS = (
    (re.compile(rf"(?i)\s*\(\s*(?:(?:on|at|as of|ran|tested|verified)\s+)?{_DATE_ATOM}\s*\)"), ""),
    (re.compile(rf"(?i)\s*\b(?:ran on|tested on|verified on|as of|on|at|from)\s+{_DATE_ATOM}\b"), ""),
    (re.compile(rf"(?i)\b{_DATE_ATOM}\b"), ""),
)

# Pure verdict/outcome prefixes, suffixes and standalone outcome lines (the icon is the result)
_VERDICT_PREFIX_RE = re.compile(
    r"(?i)^(?:[A-Z]+-\d+\s+)?(?:PASS(?:ED)?|FAIL(?:ED)?|BLOCKED|QUESTION|INCONCLUSIVE|NOT[_ ]RUN|OK)\s*[:—-]\s*"
)
_VERDICT_SUFFIX_RE = re.compile(
    r"(?i)(?:\s*\((?:pass(?:ed)?|fail(?:ed)?|blocked|not run|inconclusive|met|not met)\)"
    r"|\s*(?:—|->|=>)\s*(?:pass(?:ed)?|fail(?:ed)?|blocked|met|not met|error shown|saved|not saved|ok)\b.*)$"
)
_OUTCOME_START_RE = re.compile(
    r"(?i)^(?:expected\b|actual\s*:|got\b|result\s*:|status\s*:|verdict\s*:|bug\s*:|defect\s*:|see\s+)"
)
_PURE_OUTCOME_RE = re.compile(
    r"(?i)^(?:pass(?:ed)?|fail(?:ed)?(?:\s*\([^)]*\))?|blocked|not\s+(?:run|executed)|skipped|inconclusive|unclear|"
    r"ok(?:ay)?|yes|no|done|works?|working|broken|saved|not\s+saved|persisted|did\s+not\s+persist|"
    r"as\s+expected|matches?\s+expected|verified|confirmed|reproduced|still\s+reproduces|"
    r"no\s+longer\s+reproduces|error\s+shown|no\s+error|validation\s+error\s+shown|"
    r"needs?\s+(?:clarification|your\s+approval|test\s+data)|no\s+reason\s+recorded|"
    r"[\w.-]+\s+(?:saved|accepted|rejected|failed|passed)(?:\s+without\s+(?:an?\s+)?error)?|"
    r"(?:the\s+)?(?:form|page|app)\s+(?:accepted|rejected|saved|returned)\b.*)$"
)
# Action/check verbs expected when extracting fallback bullets from free-form recorded `actual`/`notes`
_CHECK_ACTION_RE = re.compile(
    r"(?i)\b(?:open(?:ed)?|navigat(?:ed|ing)|went\s+to|visit(?:ed)?|load(?:ed)?|select(?:ed)?|pick(?:ed)?|"
    r"switch(?:ed)?|sign(?:ed)?\s+in|log(?:ged)?\s+in|configur(?:ed)?|set\s+up|enter(?:ed)?|typ(?:ed|ing)|"
    r"fill(?:ed)?|clear(?:ed)?|submit(?:ted)?|click(?:ed)?|press(?:ed)?|toggl(?:ed)?|check(?:ed)?|uncheck(?:ed)?|"
    r"hover(?:ed)?|drag(?:ged)?|scroll(?:ed)?|upload(?:ed)?|download(?:ed)?|export(?:ed)?|filter(?:ed)?|"
    r"sort(?:ed)?|search(?:ed)?|compar(?:ed)?|reload(?:ed)?|refresh(?:ed)?|creat(?:ed)?|edit(?:ed)?|updat(?:ed)?|"
    r"delet(?:ed)?|remov(?:ed)?|restor(?:ed)?|clean(?:ed)?\s+up|test(?:ed)?|prob(?:ed)?|inspect(?:ed)?|"
    r"attempt(?:ed)?|tri(?:ed)?|us(?:ed|ing)|with\s+boundary|boundary\s+values?|cleanup|re-?open(?:ed)?)\b"
)


_ASSUMED_RE = re.compile(r"\bassum", re.I)


def _sanitize_check(text: str) -> str:
    """Strip fixture names, incidental dates and duplicate verdict wrappers from one recorded check bullet."""
    s = " ".join(scrub.redact(text).split())
    s = _VERDICT_PREFIX_RE.sub("", s)
    s = _VERDICT_SUFFIX_RE.sub("", s)
    for pat, repl in _FIXTURE_SUBS:
        s = pat.sub(repl, s)
    for pat, repl in _DATE_SUBS:
        s = pat.sub(repl, s)
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    s = re.sub(r"\(\s*\)", "", s)
    s = " ".join(s.split()).strip(" ;,.-—:")
    if s:
        s = s[:1].upper() + s[1:]
    return core.short(s, _CHECK_CHARS)


def _clean_check(raw: str, *, explicit: bool) -> str:
    """Clean one candidate check bullet; '' when it is empty or describes an outcome rather than a check."""
    t = " ".join(core.as_text(raw).split())
    if not t or _OUTCOME_START_RE.match(t) or _PURE_OUTCOME_RE.fullmatch(t.rstrip(".")):
        return ""
    s = _sanitize_check(t)
    if len(s) < 3 or _OUTCOME_START_RE.match(s) or _PURE_OUTCOME_RE.fullmatch(s.rstrip(".")):
        return ""
    if _ASSUMED_RE.search(s):  # a working assumption is the team's, never the ticket's comment
        return ""
    if not explicit and not _CHECK_ACTION_RE.search(s):
        return ""
    return s


def _split_clauses(text: str) -> list[str]:
    """Split recorded execution text into candidate check clauses without breaking numbers/versions."""
    out: list[str] = []
    for line in core.as_text(text).splitlines():
        line = re.sub(r"^\s*[-*•]\s+", "", line).strip()
        if not line:
            continue
        parts = [p.strip() for p in re.split(r"\s*;\s*", line) if p.strip()]
        if len(parts) == 1:
            parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z])", parts[0]) if p.strip()]
        out.extend(parts)
    return out


def _case_bullets(c: JsonObj) -> list[str]:
    """Up to MAX_CASE_BULLETS recorded execution check bullets for case `c`, never using unexecuted plan steps."""
    if c.get("status") == "NOT_RUN":
        return []
    raw_checks = c.get("checks")
    explicit_checks = (
        [x for x in raw_checks if isinstance(x, str) and x.strip()] if isinstance(raw_checks, list) else []
    )
    explicit = bool(explicit_checks)
    candidates = (
        explicit_checks
        if explicit
        else (_split_clauses(plan_file.text(c.get("actual"))) + _split_clauses(plan_file.text(c.get("notes"))))
    )
    bullets: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        cleaned = _clean_check(cand, explicit=explicit)
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            bullets.append(cleaned)
            if len(bullets) >= MAX_CASE_BULLETS:
                break
    return bullets


def _case_head(c: JsonObj) -> str:
    """`TC-2 <short title>`: a comment names no assumption (the user's call: REPORT.md says it, Jira stays plain)."""
    return plan_file.text(c["id"]) + (f" {title}" if (title := plan_file.text(c.get("title"))) else "")


def _test_cases(i: TicketResult) -> str:
    """`**Test Cases / Results**`: each case in id order with its result icon, ID, short title and 2-4 recorded check
    bullets as needed (icon is the result; bullets describe checks, not outcomes)."""
    cases = sorted(i.mine + i.prior, key=report_blocks.case_sort_key)
    if not cases:
        return ""
    lines: list[str] = []
    for c in cases:
        sym = CASE_SYMBOL.get(c["status"], "⏭️")
        lines.append(f"- {sym} {md.jira_text(_case_head(c))}")
        for bullet in _case_bullets(c):
            lines.append(f"  - {md.jira_text(bullet)}")
    return "**Test Cases / Results**\n\n" + "\n".join(lines)


# ---------- 5. Defects
def _known_summaries(plan: JsonObj) -> dict[str, str]:
    """{UPPER_JIRA_KEY: summary} from plan.json's structured known_bugs entries."""
    _, items = plan_file.known_bugs(plan)
    out: dict[str, str] = {}
    for item in items:
        if isinstance(item, dict):
            k = plan_file.text(item.get("key")).upper()
            summary = plan_file.text(item.get("summary"))
            if k and summary and workspace.KEY_RE.fullmatch(k):
                out[k] = summary
    return out


def _known_projects(folder: Folder, summaries: dict[str, str]) -> frozenset[str]:
    """The Jira projects the folder knows: the config's, the plan's tickets' and known bugs' (`summaries`:
    _known_summaries), and those of memory's Jira keys. A key a case names is a Known issue only in one of them: any
    `LETTERS-digits` word was one (HTTP-500, UTF-8: #231)."""
    keys = [*folder.keys, *summaries, *(s.jira_key for s in folder.states.values())]
    keys += [k for k in plan_file.known_bugs(folder.plan)[1] if isinstance(k, str)]  # a known bug written as its key
    said = {k.strip().upper() for k in keys if isinstance(k, str)}
    return core.config_projects(folder.cfg) | {k.rsplit("-", 1)[0] for k in said if workspace.KEY_RE.fullmatch(k)}


def _plan_ids(plan: JsonObj) -> set[str]:
    """The plan's own case and AC ids, upper case: never a Known issue's key, whatever projects are known (#231)."""
    acs = [a for t in plan_file.entries(plan, "tickets") for a in plan_file.entries(t, "acs")]
    return {plan_file.text(x.get("id")).upper() for x in [*plan_file.entries(plan, "cases"), *acs]} - {""}


def _bug_jira_and_known(folder: Folder, b: JsonObj) -> tuple[str, bool]:
    """(its Jira key or '', whether `b` is a known issue rather than a new finding): its Jira standing (bug_standing)
    worded. Filed here: a new finding with its key, a known issue when that key is the issue its duplicate check
    matched (`matched`: it was added there); in Jira, a duplicate or a regression: a known issue with its key; any
    other standing: no key, and a known issue only when it was seen before (a re-sighting by hash)."""
    bug = report_blocks.standing(b, folder)
    linked = bug.standing in ("filed here", "in Jira", "duplicate", "regression")
    known = bug.standing in ("in Jira", "duplicate", "regression") or bug.matched or bug.seen_before
    return bug.jira_key if linked else "", known


def _defects(folder: Folder, t: JsonObj, i: TicketResult) -> str:
    """`**Defects**`: one concise line per confirmed defect observed during the run, distinguishing known issues from
    new findings and linking existing Jira keys when available. Omitted when there are none."""
    lines: list[str] = []
    seen_keys: set[str] = set()
    for b in i.bugs:
        if results.first_word(b.get("classification")) != "confirmed":
            continue
        jira_key, is_known = _bug_jira_and_known(folder, b)
        bid = plan_file.text(b.get("id"))
        title = plan_file.text(bug_draft.name(b, folder.run_dir)) or "untitled"
        sev = report_blocks.severity(b)
        sev_part = f"({sev})" if sev and sev != "unrated" else ""
        if is_known:
            if jira_key:
                seen_keys.add(jira_key.upper())
                parts = [_jira_link(jira_key, folder.cfg), sev_part, md.jira_text(title)]
            else:
                parts = [md.jira_text(title), sev_part]
            lines.append("- Known issue: " + " ".join(p for p in parts if p))
        else:
            head = " ".join(p for p in (md.jira_text(bid) if bid else "", sev_part, md.jira_text(title)) if p)
            if jira_key:
                seen_keys.add(jira_key.upper())
                lines.append(f"- New finding: {head} ({_jira_link(jira_key, folder.cfg)})")
            else:
                lines.append(f"- New finding: {head}")
    ticket_upper = plan_file.text(t.get("key")).upper()
    summaries = _known_summaries(folder.plan)
    known, own = _known_projects(folder, summaries), _plan_ids(folder.plan)
    case_jira = {
        r.value
        for c in i.mine
        if c["status"] == "FAIL" or (c["status"] == "BLOCKED" and core.block_reason(c.get("blocked_by")) == "bug")
        for r in core.bug_refs_in(c.get("bug"), known)
        if r.kind == "jira" and r.value not in own and r.value.rsplit("-", 1)[0] in known
    }
    for key in sorted(case_jira - seen_keys - {ticket_upper}):
        link = _jira_link(key, folder.cfg)
        summary = summaries.get(key.upper(), "")
        lines.append(f"- Known issue: {link} — {md.jira_text(summary)}" if summary else f"- Known issue: {link}")
    return "**Defects**\n\n" + "\n".join(lines) if lines else ""


def comment(folder: Folder, t: JsonObj, i: TicketResult, releases: object = None) -> str:
    """A ticket's `JIRA.md` after a run (`i`: its results; `releases`: optional externally resolved release metadata):
    1. QA Status
    2. Build (latest releases)
    3. Acceptance Criteria
    4. Test Cases / Results
    5. Defects (omitted when there are none)."""
    return _join(
        [
            _qa_status(i.verdict),
            _releases(releases, plan_file.text(t.get("key"))),
            _acceptance_criteria(i),
            _test_cases(i),
            _defects(folder, t, i),
        ]
    )


# ---------- before a run (non-final plan-stage comment)
def _places(items: list[JsonObj]) -> str:
    """Affected locations named by page, each page once: `Intersection detail (Running badge, Change pattern button)`."""
    pages: dict[str, list[str]] = {}
    for x in items:
        area, where = plan_file.text(x.get("area")), plan_file.text(x.get("component"))
        pages.setdefault(area or report_blocks.place(x), []).extend([where] if area and where else [])
    return "; ".join(f"{page} ({', '.join(said)})" if said else page for page, said in pages.items())


def _questions(i: TicketResult, title: str) -> str:
    """`Q1 (High) <question>`: open blocking and high questions for plan_comment, without the plan's assumption."""
    lines: list[str] = []
    for x in i.verdict.questions:
        if x.case is not None:
            lines.append(f"{x.id} {report_blocks.case_question(x.case)}")
        elif x.question is not None and not x.question["resolved"] and x.rank < 2:  # blocking and high only
            q = x.question
            lines.append(
                f"{x.id} ({report_blocks.QUESTION_RANK[x.rank]}) {sentence(plan_file.text(results.question_said(q)))}"
            )
    return _part(title, lines)


def plan_comment(t: JsonObj, i: TicketResult) -> str:
    """A ticket's `JIRA.md` before a run: `Not tested yet — test plan ready`, how many cases cover how many of its
    ACs and affected locations (each covered place named, each one left without a case said), and the blocking and high
    questions to answer before testing. No verdict, no result."""
    n_ac, items = i.verdict.acs_total or len(results.entries(t, "acs")), i.verdict.locations
    uncovered = next((r.ids for r in i.verdict.caveats if r.kind == "uncovered ac"), [])
    excluded = [r for r in i.verdict.acs if r.excluded_reason]
    covered = [x.entry for x in items if x.status == "covered"]
    n = len(i.mine + i.prior)
    covered_acs = max(0, n_ac - len(uncovered) - sum(1 for r in excluded if not r.cases))
    said = [
        report_blocks.cover_said(n, n_ac, covered_acs, len(items), len(covered))
        + (f": {_places(covered)}." if covered else ".")
        if n
        else "No cases are planned yet."
    ]
    left = [report_blocks.disp_id(a) for a in uncovered]
    left += [report_blocks.place(x.entry) for x in items if x.status == "uncovered"]
    said += [f"No case yet: {'; '.join(left)}."] if left and n else []
    said += [f"Excluded: {report_blocks.disp_id(r.id)}: {sentence(r.excluded_reason)}" for r in excluded]
    said += [
        f"Left out: {report_blocks.place(x.entry)}: {sentence(x.excluded)}" for x in items if x.status == "excluded"
    ]
    return _join(
        [
            _labelled("QA Status", "Not tested yet — test plan ready"),
            md.jira_text(" ".join(said)),
            _questions(i, "Questions before testing"),
        ]
    )
