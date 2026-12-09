"""plan.json, read one way and written one way. Its one read, scrubbed, for every reader (`read`, `load`, and `parse`
for a caller that holds the text), its one write, of the raw file (`edit`), and the shape rules every reader of a plan
shares: the plan's kind (`kind`: as written when it is one of KINDS, else what the plan holds), a field written as a
text or a list of them (`text`, `texts`), memory_corrections and known_bugs as lists (`corrections`, `known_bugs`: no
other module spells them), the tickets that have a key and a key spelled one way (`tickets`, `key`), and the dict
entries under a key (`entries`); the edit that moves cases out of scope (`move_out_of_scope`); and what the plan lint
says of a plan, a record each (`LintItem`, its source one of LINT_SOURCES). Callers pass the
plan object; a field with one reader stays a plain read there. Imports only run_folder and workspace (scrub when it
reads, safety_rules for a `decided_by: "rule"` exclusion's hard-ban reading)."""

from __future__ import annotations

import json
import re

from . import core, run_folder, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from .contracts import JsonObj, LintSource


KINDS = ("analysis", "plan", "ticket", "explore")  # what a plan's `kind` says (references/planning.md)
OLDER_EXPLORE = ("map", "locators")  # an older version's explore kinds: read as explore (the run index skips them)
# the part of a plan a LintItem is about, by the check that says it: an AC no case covers or covers wrongly; the plan's
# ACs against the ticket's (`ac fidelity`); the impact map (impact_map.read); the run approvals and what the approval
# lint names of each case (approvals, plan_lint.approval_warnings); the kinds of rule qa-rules.md declares; a case's
# live checks (precheck); a case citing an open question with no assumption; the rest of the plan's shape and words
LINT_SOURCES = ("ac", "ac fidelity", "impact", "approval", "rule", "live check", "question", "quality")


@core.record
class LintItem:
    """One plan-lint result (GLOSSARY: Plan lint, Dispatch gate): a warning, or a refusal the dispatch gate makes (ADR
    0013). Built by the check that says it; a consumer selects by field, never by the sentence's words."""

    text: str  # the sentence, as its check words it
    source: LintSource  # what of the plan it is about: one of LINT_SOURCES
    refuses: bool = False  # the dispatch gate refuses on it when it gates the plan; else a warning only
    cases: tuple[str, ...] = ()  # the case ids it is about (a needed approval's: the item's cases); () for the plan
    refused: str = ""  # what the plan hook adds after `dispatch refuses` (`the plan until fixed`); '' adds nothing
    stop: bool = True  # the plan hook ends it with a full stop; False for a sentence it says as written


# ---------- the one read
def parse(text: str | bytes) -> object:
    """plan.json's text as every reader gets it: parsed and scrubbed (scrub.redact_json). Raises ValueError for text
    that is no JSON, RecursionError for JSON nested too deep to read or scrub."""
    from . import scrub  # ~2 ms where it is not loaded yet: only a read pays it

    return scrub.redact_json(json.loads(text))


def read(run: str | Path) -> tuple[object, str]:
    """(the run folder's plan.json, parsed and scrubbed, '') or (None, why): 'missing', or the name of the error that
    kept it unread. One encoding (UTF-8, a byte-order mark read past) for every reader. A plan that is no object is
    returned as it is: load() reads it as no plan."""
    try:
        # not a vulnerability (S2083): the path is run_folder's name for the plan inside the run folder
        return parse(run_folder.plan(run).read_text(encoding="utf-8-sig")), ""  # NOSONAR
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, RecursionError) as e:
        return None, type(e).__name__


def load(run: str | Path) -> JsonObj:
    """The run folder's plan (read()), or {} when it is missing, unreadable or no object."""
    plan, _ = read(run)
    return plan if isinstance(plan, dict) else {}


def ticket_keys(run: str | Path) -> list[str] | None:
    """The keys of the run folder's plan tickets (`tickets`, `key`), read without the scrub: a key only compared, never
    shown, so a folder of other tickets is passed over before its scrubbed read (#181). None for a plan that is
    missing or unreadable."""
    try:
        # not a vulnerability (S2083): the path is run_folder's name for the plan inside the run folder
        plan = json.loads(run_folder.plan(run).read_text(encoding="utf-8-sig"))  # NOSONAR
    except (OSError, ValueError, RecursionError):
        return None
    return [key(t) for t in tickets(plan)]


# ---------- the one write
def edit(run: str | Path, change: Callable[[JsonObj], bool], *, new: bool = False) -> bool:
    """plan.json's one write, every writer's: under the run folder's lock (workspace.qa_out_lock), the file read raw,
    never its scrubbed copy (a value the scrub masks is written back as it is), `change` edits the object in place and
    says whether it changed it, and the whole object is written back (one format: indent 1, text as it reads). `new`:
    only a plan that is not there yet (no file and no link in its place), `change` filling an empty object. A plan that
    is missing (without `new`), unreadable or no object is left as it is, and a `change` that raises writes nothing.
    Whether it wrote."""
    f = run_folder.plan(run)
    with workspace.qa_out_lock(run_folder.require_dir(run, "plan.json", need_data=False)):
        if new:
            if f.exists() or f.is_symlink():
                return False
            plan: object = {}
        else:
            try:
                # not a vulnerability (S2083): the path is run_folder's name for the plan inside the run folder
                plan = json.loads(f.read_text(encoding="utf-8-sig"))  # NOSONAR
            except (OSError, ValueError, RecursionError):
                return False
        if not isinstance(plan, dict) or not change(plan):
            return False
        core.write(f, json.dumps(plan, indent=1, ensure_ascii=False) + "\n")
    return True


# ---------- its shape
def targets(plan: object) -> list[str]:
    """An exploration's target pages (GLOSSARY: Target page), each route as written; [] for a plan that names none (an
    older plan, or one of no page): dispatch then explores every route of it."""
    v = plan.get("targets") if isinstance(plan, dict) else None
    return [x.strip() for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


def entries(obj: object, key: str) -> list[JsonObj]:
    """The objects of the list under `key` of `obj`; [] when it holds no list (one object written alone too)."""
    v = obj.get(key) if isinstance(obj, dict) else None
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _listed(v: object) -> list[object]:
    """A field that holds a list, read as one: one item written alone is a list of one; [] for none."""
    return v if isinstance(v, list) else [] if v is None else [v]


def corrections(plan: object) -> list[object]:
    """The plan's `source_analysis.memory_corrections` (ADR 0018), each a plain line or a {text, fact_id | trace_id}
    object, as a list: one written alone is a list of one."""
    sa = plan.get("source_analysis") if isinstance(plan, dict) else None
    return _listed(sa.get("memory_corrections")) if isinstance(sa, dict) else []


def known_bugs(plan: object) -> tuple[str, list[object]]:
    """(the plan's `known_bugs` text as written, '' for none; the known bugs listed on the plan and on each ticket,
    each a text or a {key, status, summary} object). One object written alone is a list of one; a plan-level text
    still combines with tickets' lists, while a ticket's text is not read."""
    said = plan.get("known_bugs") if isinstance(plan, dict) else None
    plan_text = said if isinstance(said, str) else ""
    items = [*_listed(said)] if isinstance(said, (list, dict)) else []  # a copy: the plan's list stays as it is
    for t in entries(plan, "tickets"):
        if isinstance(own := t.get("known_bugs"), (list, dict)):
            items += _listed(own)
    return plan_text, items


def _merge_ticket(base: JsonObj, extra: JsonObj) -> JsonObj:
    """Merge a duplicate-key ticket entry `extra` into `base` (case-duplicate keys in `tickets`, #156)."""
    merged = dict(base)
    if isinstance(extra.get("acs"), list):
        base_acs = list(merged["acs"]) if isinstance(merged.get("acs"), list) else []
        seen_ids = {
            str(a["id"]).strip().upper()
            for a in base_acs
            if isinstance(a, dict) and isinstance(a.get("id"), (str, int)) and not isinstance(a["id"], bool)
        }
        for a in extra["acs"]:
            aid = (
                str(a["id"]).strip().upper()
                if isinstance(a, dict) and isinstance(a.get("id"), (str, int)) and not isinstance(a["id"], bool)
                else ""
            )
            if not aid or aid not in seen_ids:
                base_acs.append(a)
                if aid:
                    seen_ids.add(aid)
        merged["acs"] = base_acs
    for k, v in extra.items():
        if k in ("key", "acs"):
            continue
        if k not in merged or merged[k] in (None, "", [], {}):
            merged[k] = v
    return merged


def tickets(plan: object) -> list[JsonObj]:
    """The plan's tickets that have a key: a text that is not blank. Only these get a verdict. Duplicate entries for
    the same key (ignoring case and spaces) are merged into the first entry (#156)."""
    out: list[JsonObj] = []
    by_key: dict[str, int] = {}
    for t in entries(plan, "tickets"):
        if not (isinstance(t.get("key"), str) and t["key"].strip()):
            continue
        k = key(t)
        if k in by_key:
            out[by_key[k]] = _merge_ticket(out[by_key[k]], t)
        else:
            by_key[k] = len(out)
            out.append(t)
    return out


DEFECT_TYPES = ("bug", "defect")  # a ticket's Jira issue_type that makes it a Defect fix (GLOSSARY)
ORIGINAL_REPRO = "original-defect"  # the `category` of a Defect fix's case that repeats the reported steps


def defect_fix(ticket: JsonObj) -> bool:
    """The ticket is a Defect fix: its `issue_type` is a Bug or Defect (case and spaces ignored)."""
    return text(ticket.get("issue_type")).strip().lower() in DEFECT_TYPES


def original_repro(case: JsonObj) -> bool:
    """The case is its Defect fix's original repro: its `category` says so (case and spaces ignored)."""
    return text(case.get("category")).strip().lower() == ORIGINAL_REPRO


def key(ticket: JsonObj) -> str:
    """A ticket's key spelled one way, to compare keys by: case and spaces ignored (tickets() has given it one)."""
    return str(ticket["key"]).strip().upper()


def texts(v: object) -> list[str]:
    """A field written as one text or a list of them, as its non-empty texts, each on one line. A number counts as
    text, and an object in the list as its `text` (a structured memory correction's shape, ADR 0018); true, false,
    null, any other object or a list inside the list do not."""
    items = [x.get("text") if isinstance(x, dict) else x for x in (v if isinstance(v, list) else [v])]
    return [
        said
        for x in items
        if isinstance(x, (str, int, float)) and not isinstance(x, bool) and (said := " ".join(str(x).split()))
    ]


def text(v: object) -> str:
    """A field written as one text or a list of them, on one line: a list's texts joined with '; ', one object as its
    `key: value` pairs; '' for none."""
    if isinstance(v, dict):
        return "; ".join(f"{k}: {said}" for k, x in v.items() if (said := text(x)))
    return "; ".join(texts(v))


def kind(plan: object, ran: bool = False) -> str:
    """The plan's kind: its `kind` when that is one of KINDS, explore for an older version's map or locators, else what
    the plan holds: `plan` with cases, `analysis` with none. `ran`: the run folder holds run files, which make an
    analysis or a plan a ticket run (qa-plan writes the ticket's folder, which may hold its earlier runs)."""
    said = plan.get("kind") if isinstance(plan, dict) else None
    if isinstance(said, str) and said in KINDS:
        out = said
    elif isinstance(said, str) and said in OLDER_EXPLORE:
        out = "explore"
    else:
        out = "plan" if entries(plan, "cases") else "analysis"
    return "ticket" if ran and out in ("analysis", "plan") else out


# ---------- AC ids and structured exclusions (shared by impact_map, results, plan_lint)
AC_ID_RE = re.compile(r"\bAC-(\d+)\b", re.I)
EXCLUDED_DECIDERS = ("user", "rule")
SHARES_CODE_RE = re.compile(
    r"\b(?:shares?\s+(?:the\s+)?same\s+(?:underlying\s+)?(?:code|component|widget|handler|logic|implementation|view"
    r"|module|endpoint|service|query)"
    r"|same\s+(?:underlying\s+)?(?:code|component|widget|handler|logic|implementation|view|module)\s+as\b"
    r"|already\s+(?:covered|tested|verified)\s+(?:by|via|on|in)\s+(?:the\s+)?same\s+(?:code|component|widget|handler"
    r"|logic|implementation)"
    r"|shared\s+(?:code|component|implementation)\s+(?:already\s+)?(?:tested|covered|verified))\b",
    re.I,
)
GENERIC_UI_NOUNS = frozenset(
    "page form list table view panel tab modal dialog drawer button header footer menu card "
    "column field badge label icon section screen row item input link widget control".split()
)
_Q_LEAD_RE = re.compile(r"(?:\s*(?:q\d+\b|\[(?:blocking|high|low)\])[\s:.)–-]*)*", re.I)


@core.record
class Exclusion:
    """An AC's or impact_map entry's structured exclusion (`excluded` or `exclusion_reason` + `decided_by` + `ref`)."""

    present: bool  # an exclusion field is present
    reason: str  # plain-English reason, single-line
    decided_by: str  # "user", "rule", or whatever was written (lower-cased)
    ref: str  # Q<n>, user confirmation, or quoted hard-ban rule line
    malformed: str = ""  # non-empty when the field's shape cannot be read


def ac_ids_in(s: object) -> list[str]:
    """Canonical `AC-<n>` ids mentioned in `s`, deduplicated in order of appearance."""
    return list(dict.fromkeys(f"AC-{m.group(1)}" for m in AC_ID_RE.finditer(text(s))))


def source_ac_ids(ticket: JsonObj) -> list[str]:
    """Ticket's original `source_ac_ids` (from prep), normalized to unique uppercase `AC-<n>` ids in order."""
    raw = ticket.get("source_ac_ids")
    out: list[str] = []
    if isinstance(raw, list):
        for x in raw:
            if isinstance(x, str) and (s := " ".join(x.split()).upper()) and s not in out:
                out.append(s)
    if not out and isinstance(sac := ticket.get("source_acs"), dict):
        for k in sac:
            if isinstance(k, str) and (s := " ".join(k.split()).upper()) and s not in out:
                out.append(s)
    return out


def source_acs(ticket: JsonObj) -> dict[str, str]:
    """Ticket's original `{AC-ID: text}` map (from prep), keys upper-cased and trimmed."""
    raw = ticket.get("source_acs")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and (aid := " ".join(k.split()).upper()) and (said := text(v)):
            out[aid] = said
    return out


def ac_exclusion(ac: JsonObj) -> Exclusion:
    """Read an AC's optional `excluded` object (`{"reason", "decided_by", "ref"}`)."""
    raw = ac.get("excluded") if isinstance(ac, dict) else None
    if raw is None or raw is False:
        return Exclusion(False, "", "", "")
    if not isinstance(raw, dict):
        return Exclusion(True, text(raw), "", "", '`excluded` must be an object `{"reason", "decided_by", "ref"}`')
    return Exclusion(
        present=True,
        reason=text(raw.get("reason")),
        decided_by=text(raw.get("decided_by")).lower(),
        ref=text(raw.get("ref")),
    )


def impact_exclusion(entry: JsonObj) -> Exclusion:
    """Read an `impact_map` entry's exclusion: sibling `exclusion_reason`/`decided_by`/`ref` or nested `excluded`."""
    raw = entry.get("excluded") if isinstance(entry, dict) else None
    reason_field = text(entry.get("exclusion_reason")) if isinstance(entry, dict) else ""
    if isinstance(raw, dict):
        reason = text(raw.get("reason")) or reason_field
        decided_by = (text(raw.get("decided_by")) or text(entry.get("decided_by"))).lower()
        ref = text(raw.get("ref")) or text(entry.get("ref"))
        return Exclusion(bool(reason or decided_by or ref), reason, decided_by, ref)
    if raw is not None and raw is not False and not reason_field:
        return Exclusion(True, text(raw), "", "", '`excluded` must be an object `{"reason", "decided_by", "ref"}`')
    if not reason_field:
        return Exclusion(False, "", "", "")
    return Exclusion(
        present=True,
        reason=reason_field,
        decided_by=text(entry.get("decided_by")).lower(),
        ref=text(entry.get("ref")),
    )


def is_shared_code_reason(reason: str) -> bool:
    """Whether an `impact_map` exclusion reason relies on a 'shares the same code' inference."""
    return bool(SHARES_CODE_RE.search(reason))


def open_question_nums(plan: JsonObj) -> set[int]:
    """Question numbers (`Q3` -> 3) that are still open in `plan.json` (status != 'resolved')."""
    raw = plan.get("questions") if isinstance(plan, dict) else None
    items = [raw] if isinstance(raw, str) and raw.strip() else raw if isinstance(raw, list) else []
    out: set[int] = set()
    for x in items:
        if isinstance(x, dict):
            if str(x.get("status") or "").strip().lower() == "resolved":
                continue
            said = str(x.get("text") or "")
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):
            said = str(x)
        else:
            continue
        lead = _Q_LEAD_RE.match(said)
        if m := re.search(r"q(\d+)", lead.group(0) if lead else "", re.I):
            out.add(int(m.group(1)))
    return out


def exclusion_error(ex: Exclusion, rules: str = "", open_qs: set[int] | None = None) -> str:
    """Why a structured exclusion is refused by the dispatch gate, or '' when valid: a `decided_by: "rule"` one's
    `ref` against `rules`, qa-rules.md's text (safety_rules.exclusion_error)."""
    if not ex.present:
        return ""
    if ex.malformed:
        return ex.malformed
    if not ex.reason:
        return "needs a non-empty `reason`"
    if ex.decided_by not in EXCLUDED_DECIDERS:
        return '`decided_by` must be `"user"` or `"rule"`'
    if not ex.ref:
        return "needs a `ref` (`Q<n>`, user confirmation, or quoted hard-ban rule line)"
    if ex.decided_by == "rule":
        from . import safety_rules  # ~3 ms where it is not loaded yet: only a rule exclusion's check pays it

        return safety_rules.exclusion_error(ex.ref, rules)
    if open_qs and (m := re.match(r"Q(\d+)\b", ex.ref.strip(), re.I)) and int(m.group(1)) in open_qs:
        return f"`ref` cites {m.group(0).upper()}, which is still open: mark it resolved after the user answers"
    return ""


def impact_ac_text_matches(entry: JsonObj, acs: list[JsonObj]) -> list[str]:
    """AC ids whose text names `entry`'s non-generic `area` or `component` (whole phrase, >=4 chars)."""
    phrases = [
        p
        for field in ("area", "component")
        if (p := " ".join(text(entry.get(field)).lower().split())) and len(p) >= 4 and p not in GENERIC_UI_NOUNS
    ]
    if not phrases:
        return []
    pats = [re.compile(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])") for p in phrases]
    out: list[str] = []
    for ac in acs:
        raw_id = ac.get("id")
        aid = str(raw_id).strip() if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool) else ""
        if not aid:
            continue
        ac_text = " ".join(text(ac.get("text")).lower().split())
        if ac_text and any(pat.search(ac_text) for pat in pats) and aid not in out:
            out.append(aid)
    return out


def impact_named_acs(entry: JsonObj, acs: list[JsonObj]) -> list[str]:
    """AC ids named explicitly in an excluded `impact_map` entry (reason/area/component/relationship) or matched by
    area/component in AC text."""
    ex = impact_exclusion(entry)
    explicit: list[str] = []
    for part in (ex.reason, text(entry.get("area")), text(entry.get("component")), text(entry.get("relationship"))):
        for aid in ac_ids_in(part):
            if aid not in explicit:
                explicit.append(aid)
    # Match canonical case to plan's AC id when present
    by_upper = {
        str(a["id"]).strip().upper(): str(a["id"]).strip()
        for a in acs
        if isinstance(a.get("id"), (str, int)) and not isinstance(a["id"], bool) and str(a["id"]).strip()
    }
    out = [by_upper.get(a.upper(), a) for a in explicit]
    for aid in impact_ac_text_matches(entry, acs):
        if aid.upper() not in {x.upper() for x in out}:
            out.append(aid)
    return out


def out_of_scope_acs(ticket: JsonObj) -> list[tuple[str, str]]:
    """[(AC-ID, out_of_scope line)] for each line of `ticket.plan.out_of_scope` that names an `AC-<n>` id."""
    own = ticket.get("plan")
    lines = texts(own.get("out_of_scope")) if isinstance(own, dict) else []
    out: list[tuple[str, str]] = []
    for line in lines:
        for aid in ac_ids_in(line):
            out.append((aid, line))
    return out


# ---------- moving cases out of scope (an edit of the raw plan, inside `edit`)
# A COPY of results' AC id rule (results.ac_id, ac_key, case_acs), the report's: results imports plan_file, so an import
# back would be a cycle. tests/test_plan_file.py (AcIdsAsTheReportReadsThem) pins the copy to results' rule.
def _ac_key(a: object) -> str:
    return re.sub(r"\s+", "", str(a)).upper()


def _ac_id(ac: JsonObj) -> str:
    said = ac.get("id")
    return str(said).strip() if isinstance(said, (str, int)) and not isinstance(said, bool) else ""


def _case_acs(c: JsonObj) -> set[str]:
    ac = c.get("ac")
    ids = ac if isinstance(ac, list) else re.split(r"[,;]", str(ac or ""))
    return {_ac_key(a) for a in ids if isinstance(a, (str, int)) and not isinstance(a, bool) and str(a).strip()}


def _case_tickets(c: JsonObj, keys: Sequence[str]) -> list[str]:
    """The plan tickets case `c` counts for, of the plan's upper-cased `keys` in their order (results.merged_cases'
    `tickets`): each a shared case names, none when it names a key the plan lacks, the plan's one ticket for a case
    that names none."""
    t = c.get("ticket")
    words = t if isinstance(t, (list, tuple)) else re.split(r"[\s,;/|&+]+", str(t or ""))
    named = {str(w).strip().upper() for w in words if str(w).strip()}  # results.ticket_keys
    if not named:
        return list(keys[:1]) if len(keys) == 1 else []
    return [k for k in keys if k in named] if named <= set(keys) else []


def move_out_of_scope(plan: JsonObj, cases: Sequence[str], reason: str, ref: str) -> str:
    """Move `cases` out of `plan` (the raw object `edit` gives) for `reason`, the user's decision cited by `ref`: an AC
    whose covering cases, its ticket's, are all among them is `excluded` (decided by the user); each ticket with such
    an AC or a moved case gets an `out_of_scope` line (the plan, when it has no ticket); the cases go; an impact entry
    they alone covered keeps the reason as its exclusion. A case's AC ids and tickets are read as the report reads them
    (`_case_acs`, `_case_tickets`: a shared case counts for each of its tickets). The label the lines start with: the
    excluded ACs, else the cases."""
    case_set = set(cases)
    raw_cases = entries(plan, "cases")
    raw_tickets = [t for t in entries(plan, "tickets") if workspace.flat(t.get("key"))]
    keys = [key(t) for t in tickets(plan)]  # the report's plan tickets
    case_ac_map: dict[tuple[str, str], set[str]] = {}  # (ticket, AC) -> the cases that cover it
    moved_by_ticket: dict[str, list[str]] = {}
    for c in raw_cases:
        cid = workspace.flat(c.get("id"))
        for tkey in _case_tickets(c, keys):
            if cid in case_set:
                moved_by_ticket.setdefault(tkey, []).append(cid)
            for said in _case_acs(c):
                case_ac_map.setdefault((tkey, said), set()).add(cid)
    excluded: list[str] = []
    for t in raw_tickets:
        tkey = key(t)
        mine: list[str] = []
        for ac in entries(t, "acs"):
            aid = _ac_id(ac)
            cov = case_ac_map.get((tkey, _ac_key(aid)), set())
            if cov and cov <= case_set:
                ac["excluded"] = {"reason": reason, "decided_by": "user", "ref": ref}
                mine.append(aid)
        excluded += mine
        if mine or tkey in moved_by_ticket:
            own = t.get("plan")
            if not isinstance(own, dict):
                own = t["plan"] = {}
            lines = own.get("out_of_scope")
            if not isinstance(lines, list):
                lines = own["out_of_scope"] = texts(lines)
            lines.append(f"{', '.join(mine or moved_by_ticket[tkey])}: {reason}")
    label = ", ".join(excluded or cases)
    if not raw_tickets and isinstance(oos := plan.setdefault("out_of_scope", []), list):
        oos.append(f"{label}: {reason}")
    plan["cases"] = [c for c in raw_cases if workspace.flat(c.get("id")) not in case_set]
    for imp in entries(plan, "impact_map"):
        if not isinstance(imp.get("covering_cases"), list):
            continue
        covering = [x for v in imp["covering_cases"] if (x := workspace.flat(v))]
        if covering and any(x in case_set for x in covering):
            imp["covering_cases"] = kept = [x for x in covering if x not in case_set]
            if not kept and not workspace.flat(imp.get("exclusion_reason")):
                imp |= {"exclusion_reason": reason, "decided_by": "user", "ref": ref}
    return label
