"""plan.json, read one way. Its one read, scrubbed, for every reader (`read`, `load`, and `parse` for a caller that
holds the text), and the shape rules every reader of a plan shares: the plan's kind (`kind`: as written when it is one
of KINDS, else what the plan holds), a field written as a text or a list of them (`text`, `texts`), memory_corrections
and known_bugs as lists (`corrections`, `known_bugs`: no other module spells them), the tickets that have a key and a
key spelled one way (`tickets`, `key`), and the dict entries under a key (`entries`). Callers pass the plan object; a
field with one reader stays a plain read there. Imports only run_folder (scrub when it reads)."""

from __future__ import annotations

import json
import re

from . import core, run_folder

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from pathlib import Path

    from .contracts import JsonObj


KINDS = ("analysis", "plan", "ticket", "explore")  # what a plan's `kind` says (references/planning.md)
OLDER_EXPLORE = ("map", "locators")  # an older version's explore kinds: read as explore (the run index skips them)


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


# ---------- AC ids, safety-rule hard-ban checks and structured exclusions (shared by impact_map, results, plan_lint)
AC_ID_RE = re.compile(r"\bAC-(\d+)\b", re.I)
EXCLUDED_DECIDERS = ("user", "rule")
RULE_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|#+)\s*")
BAN_RE = re.compile(r"\b(?:never|do\s+not|don'?t|forbid\w*|prohibit\w*|must\s+not|cannot|can'?t|ban(?:ned)?)\b", re.I)
APPROVAL_RE = re.compile(r"\bapprov\w*|\bexplicit\s+permission\b|\bask\s+(?:the\s+)?user\b", re.I)
# Conditional/gating clause on a prohibition (`never X unless ...`, `do not X without ...`): gated, not a hard ban
CONDITIONAL_RULE_RE = re.compile(
    r"\b(?:unless|without|except\s+(?:with|when|if|for)|only\s+(?:with|when|if|after|under|for))\b",
    re.I,
)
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
_RULE_PREFIX_RE = re.compile(r"^\s*(?:qa-rules\.md\s*[:–—-]\s*|rule\s*[:–—-]\s*)", re.I)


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


def is_hard_ban_line(line: str) -> bool:
    """Whether one `qa-rules.md` line states a hard ban (prohibition with no approval/conditional escape)."""
    clean = RULE_BULLET_RE.sub("", line)
    ban = bool(BAN_RE.search(clean))
    ask = bool(APPROVAL_RE.search(clean) or (ban and CONDITIONAL_RULE_RE.search(clean)))
    return ban and not ask


def _norm_rule(s: str) -> str:
    cleaned = _RULE_PREFIX_RE.sub("", RULE_BULLET_RE.sub("", s))
    return " ".join(cleaned.lower().strip(" .,;:\"'`").split())


def rule_exclusion_error(ref: str, rules: str = "") -> str:
    """Why a `decided_by: "rule"` exclusion's `ref` is invalid, or '' when it quotes a hard-ban rule."""
    clean = _RULE_PREFIX_RE.sub("", RULE_BULLET_RE.sub("", ref)).strip()
    if not clean:
        return "needs a `ref` quoting a hard-ban rule from qa-rules.md"
    ban = bool(BAN_RE.search(clean))
    if APPROVAL_RE.search(clean) or (ban and CONDITIONAL_RULE_RE.search(clean)):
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
        want = _norm_rule(clean)
        matched = []
        for raw_line in rules.splitlines():
            cand = _norm_rule(raw_line)
            if not cand:
                continue
            shorter = min(len(want), len(cand))
            if shorter >= 12 and (want in cand or cand in want):
                matched.append(raw_line)
        if not matched:
            return "does not match a hard-ban rule in qa-rules.md"
        if not any(is_hard_ban_line(line) for line in matched):
            return (
                "matches an approval-gated rule in qa-rules.md, not a hard ban: make it a case with a pending "
                "`approvals` item instead"
            )
    return ""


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
    """Why a structured exclusion is refused by the dispatch gate, or '' when valid."""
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
        return rule_exclusion_error(ex.ref, rules)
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
