#!/usr/bin/env python3
"""`python3 tools/impact_score.py <plan.json> [expected-impact.json]`: how a plan did against a fixture's answer key
(default tests/fixture-impact/expected-impact.json), as JSON.

Developer tooling only (the plugin never runs it). Per affected location in the key: `found` when an impact_map entry or
a case on its route says one of its `match` words (its route, or a shell route its `shown_at` lists: one page, either
route counts); `covered` when a case on its route does; `own_entry` when an entry says it and no other location (one entry per affected location). `cases_per_location`: how many
cases on its route name it. Only what an item claims counts (its area, component, relationship, title, steps, expected
result), never its route or prerequisites. `wrong`: the routes of impact_map entries the key has no location, origin
or acceptable regression route for; `unrouted`: entries with no route. `required`: whether each
of the key's required cases has a case on a page that shows the change (the origin or an affected location's route)
that says one of its words. `gaps_reported`: per discovery gap in
the key, whether the plan's source_analysis says one of its words. Structure beside the words: `wiring_ok` (every
entry's covering_cases and its cases' impact_ids agree), `ac_covered` (per AC, a case names it), `ruled_out_ok` (every
ruled-out entry has a route and a reason), `lint_warnings` (the plan lint's count, plan_lint.write_warnings),
`exact_duplicates`, `scope_violations` (cases on a page that shows no change), and with the key's
`out_of_scope_findings` / `memory_corrections` match words, whether the plan's source_analysis lists them (a
memory correction with the ids its `kinds` name, each on a structured line); a Defect
fix's key adds `oracle_violations` (cases whose expected result says one of its `buggy_oracle` phrases in a clause that
does not deny it) and
`discrepancies_flagged` (each of its `discrepancies` named in a question or the source analysis)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_KEY = Path(__file__).resolve().parents[1] / "tests/fixture-impact/expected-impact.json"


ROOT = Path(__file__).resolve().parents[1]


def _route(value):
    """A route as the key writes it: the path with its leading slash, no origin or query; a fragment only when it is a
    route (`/workspace#/section/rec/entry/exit`: a section's made-up route, ADR 0015)."""
    parts = urlsplit(str(value or "").strip())
    path = ("/" + parts.path.lstrip("/")) if parts.path else ""
    return path + (f"#{parts.fragment}" if path and parts.fragment.startswith("/") else "")


DENIED_BEFORE = re.compile(r"\b(no|not|never|without|old|instead of|rather than)\b|n't\b")
DENIED_AFTER = re.compile(r"\b(gone|no longer|removed|never|disappear\w*)\b|\b(is|are|was|does|do|did)(n't| not)\b")


def _asserts(expected, phrases):
    """Whether an expected result takes one of the buggy phrases as its oracle: said in a clause that does not deny it
    ("No 'Speed must be 0-100' message", "the old … is gone" expect the fix; "… shows, not a crash" expects the bug)."""
    for clause in re.split(r"[.;()]", _text(expected)):
        for p in (x.lower() for x in phrases):
            at = clause.find(p)
            if at >= 0 and not DENIED_BEFORE.search(clause[:at]) and not DENIED_AFTER.search(clause[at + len(p) :]):
                return True
    return False


def _corrected(lines, item):
    """Whether the plan's memory_corrections say what a key item asks: one of its words, and with `kinds`, each id
    (`fact_id`, `trace_id`) on a structured line that says one."""
    says = lambda x: any(w.lower() in _text(x.get("text") if isinstance(x, dict) else x) for w in item["match"])
    told = [x for x in lines if says(x)]
    return bool(told) and all(any(isinstance(x, dict) and x.get(k) for x in told) for k in item.get("kinds", []))


def _lint(plan):
    """(the plan lint's warnings on the plan in an empty run folder, its exact duplicates)."""
    import tempfile

    sys.path.insert(0, str(ROOT / "lib"))
    from qa_sdet import plan_lint

    with tempfile.TemporaryDirectory() as d:
        warnings = plan_lint.write_warnings(plan, d)
    cases = [c for c in plan.get("cases") or [] if isinstance(c, dict)]
    return warnings, plan_lint._duplicates(cases)


def _structure(plan, key, known):
    """The structural fields of score()."""
    entries = [x for x in plan.get("impact_map") or [] if isinstance(x, dict)]
    cases = [x for x in plan.get("cases") or [] if isinstance(x, dict)]
    claims = {(str(c.get("id")), str(i)) for c in cases for i in c.get("impact_ids") or []}
    named = {(str(t), str(e.get("id"))) for e in entries for t in e.get("covering_cases") or []}
    acs = [(t.get("key"), str(a.get("id"))) for t in plan.get("tickets") or [] if isinstance(t, dict)
           for a in t.get("acs") or [] if isinstance(a, dict) and a.get("id")]  # fmt: skip
    case_acs = {(c.get("ticket"), a.strip()) for c in cases for a in str(c.get("ac") or "").split(",") if a.strip()}
    sa = plan.get("source_analysis") if isinstance(plan.get("source_analysis"), dict) else {}
    ruled = sa.get("ruled_out")
    warnings, dupes = _lint(plan)
    corrections = sa.get("memory_corrections") if isinstance(sa.get("memory_corrections"), list) else []
    asked = _text([t.get("questions") for t in plan.get("tickets") or [] if isinstance(t, dict)]) + _text(
        [plan.get("questions"), sa]
    )
    said = lambda field, words: any(w.lower() in _text(sa.get(field)) for w in words)
    return {
        "wiring_ok": claims == named,
        "ac_covered": {a: (k, a) in case_acs or (None, a) in case_acs for k, a in acs},
        "ruled_out_ok": ruled is None
        or (
            isinstance(ruled, list)
            and all(isinstance(r, dict) and r.get("route") and str(r.get("reason") or "").strip() for r in ruled)
        ),
        "lint_warnings": len(warnings),
        "exact_duplicates": len(dupes),
        "scope_violations": [
            c.get("id") for c in cases if _route(c.get("route")) and _route(c.get("route")) not in known
        ],
        "out_of_scope_findings_captured": all(
            said("out_of_scope_findings", f["match"]) for f in key.get("out_of_scope_findings", [])
        ),
        "oracle_violations": [c.get("id") for c in cases if _asserts(c.get("expected"), key.get("buggy_oracle", []))],
        "discrepancies_flagged": all(any(w.lower() in asked for w in d["match"]) for d in key.get("discrepancies", [])),
        "memory_corrections_found": all(_corrected(corrections, m) for m in key.get("memory_corrections", [])),
    }


SAYS = ("area", "component", "relationship", "expected", "title", "steps")  # what an item claims, not where it is


def _text(x):
    """Every string a value holds, lowercased."""
    if isinstance(x, str):
        return x.lower()
    if isinstance(x, dict):
        return " ".join(_text(v) for v in x.values())
    if isinstance(x, list):
        return " ".join(_text(v) for v in x)
    return ""


def _routes(place):
    """A key place's routes: its `route` and each shell route the app shows it at (`shown_at`): one page."""
    return {place["route"], *place.get("shown_at", [])}


def _says(item, place, routes=None):
    """The item is on the place's route (or one of `routes`) and its own words (SAYS) name the place."""
    said = _text([item.get(k) for k in SAYS])
    on = _route(item.get("route")) in (routes or _routes(place))
    return on and any(w.lower() in said for w in place["match"])


def score(plan, key):
    plan = plan if isinstance(plan, dict) else {}
    entries = [x for x in plan.get("impact_map") or [] if isinstance(x, dict)]
    cases = [x for x in plan.get("cases") or [] if isinstance(x, dict)]
    found, covered, own, per = [], [], [], {}
    locs = key["locations"]
    for loc in locs:
        others = [o for o in locs if o is not loc]
        if any(_says(e, loc) and not any(_says(e, o) for o in others) for e in entries):
            own.append(loc["id"])
        per[loc["id"]] = sum(1 for c in cases if _says(c, loc))
        if per[loc["id"]] or any(_says(e, loc) for e in entries):
            found.append(loc["id"])
        if per[loc["id"]]:
            covered.append(loc["id"])
    shown = _routes(key["origin"]).union(*map(_routes, locs))  # every page that shows the label, by either route
    known = shown | set(key.get("acceptable_routes", []))
    analysis = _text(plan.get("source_analysis"))
    routes = [_route(e.get("route")) for e in entries]
    return {
        "found": found,
        "missed": [x["id"] for x in key["locations"] if x["id"] not in found],
        "covered": covered,
        "own_entry": own,
        "cases_per_location": per,
        "uncovered": [x["id"] for x in key["locations"] if x["id"] not in covered],
        "wrong": sorted({r for r in routes if r and r not in known}),
        "unrouted": sum(1 for r in routes if not r),
        "required": {r["kind"]: any(_says(c, r, shown) for c in cases) for r in key["required_cases"]},
        "gaps_reported": {g["file"]: any(w.lower() in analysis for w in g["match"]) for g in key["discovery_gaps"]},
        "entries": len(entries),
        "cases": len(cases),
    } | _structure(plan, key, known)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__.split("\n", 1)[0])
    key = json.loads(Path(sys.argv[2] if len(sys.argv) == 3 else DEFAULT_KEY).read_text())
    print(json.dumps(score(json.loads(Path(sys.argv[1]).read_text()), key), indent=2))
