"""plan.json, read one way: the shape rules every reader of a plan shares. The plan's kind (`kind`: as written when it
is one of KINDS, else what the plan holds) and the dict entries under a key (`entries`: cases, tickets, the impact
entries). Callers pass the plan object; a field with one reader stays a plain read there. Imports only core and
run_folder."""

from __future__ import annotations

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj


KINDS = ("analysis", "plan", "ticket", "explore")  # what a plan's `kind` says (references/planning.md)
OLDER_EXPLORE = ("map", "locators")  # an older version's explore kinds: read as explore (the run index skips them)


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
    each a text or a {key, status, summary} object). One object written alone is a list of one; a ticket's text is
    not read."""
    said = plan.get("known_bugs") if isinstance(plan, dict) else None
    if isinstance(said, str):
        return said, []
    items = [*_listed(said)] if isinstance(said, (list, dict)) else []  # a copy: the plan's list stays as it is
    for t in entries(plan, "tickets"):
        if isinstance(own := t.get("known_bugs"), (list, dict)):
            items += _listed(own)
    return "", items


def tickets(plan: object) -> list[JsonObj]:
    """The plan's tickets that have a key: a text that is not blank. Only these get a verdict."""
    return [t for t in entries(plan, "tickets") if isinstance(t.get("key"), str) and t["key"].strip()]


def key(ticket: JsonObj) -> str:
    """A ticket's key spelled one way, to compare keys by: case and spaces ignored (tickets() has given it one)."""
    return str(ticket["key"]).strip().upper()


def texts(v: object) -> list[str]:
    """A field written as one text or a list of them, as its non-empty texts, each on one line. A number counts as
    text; true, false, null, an object or a list inside the list do not."""
    items = v if isinstance(v, list) else [v]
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
