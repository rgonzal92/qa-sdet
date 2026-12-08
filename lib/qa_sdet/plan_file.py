"""plan.json, read one way. Its one read, scrubbed, for every reader (`read`, `load`, and `parse` for a caller that
holds the text), and the shape rules every reader of a plan shares: the plan's kind (`kind`: as written when it is one
of KINDS, else what the plan holds), a field written as a text or a list of them (`text`, `texts`), memory_corrections
and known_bugs as lists (`corrections`, `known_bugs`: no other module spells them), the tickets that have a key and a
key spelled one way (`tickets`, `key`), and the dict entries under a key (`entries`). Callers pass the plan object; a
field with one reader stays a plain read there. Imports only run_folder (scrub when it reads)."""

from __future__ import annotations

import json

from . import run_folder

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
