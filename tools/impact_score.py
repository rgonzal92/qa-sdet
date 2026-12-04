#!/usr/bin/env python3
"""`python3 tools/impact_score.py <plan.json> [expected-impact.json]`: how a plan did against a fixture's answer key
(default tests/fixture-impact/expected-impact.json), as JSON.

Developer tooling only (the plugin never runs it). Per affected location in the key: `found` when an impact_map entry or
a case on its route says one of its `match` words; `covered` when a case on its route does; `own_entry` when an entry
says it and no other location (one entry per affected location). `cases_per_location`: how many
cases on its route name it. Only what an item claims counts (its area, component, relationship, title, steps, expected
result), never its route or prerequisites. `wrong`: the routes of impact_map entries the key has no location, origin
or acceptable regression route for; `unrouted`: entries with no route. `required`: whether each
of the key's required cases has a case on a page that shows the change (the origin or an affected location's route)
that says one of its words. `gaps_reported`: per discovery gap in
the key, whether the plan's source_analysis says one of its words."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_KEY = Path(__file__).resolve().parents[1] / "tests/fixture-impact/expected-impact.json"


def _route(value):
    """A route as the key writes it: the path only (no origin, query or fragment), with its leading slash."""
    path = urlsplit(str(value or "").strip()).path
    return ("/" + path.lstrip("/")) if path else ""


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


def _says(item, place, routes=None):
    """The item is on the place's route (or one of `routes`) and its own words (SAYS) name the place."""
    said = _text([item.get(k) for k in SAYS])
    on = _route(item.get("route")) in (routes or {place["route"]})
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
    shown = {key["origin"]["route"], *(x["route"] for x in locs)}  # every page that shows the label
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
    }


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__.split("\n", 1)[0])
    key = json.loads(Path(sys.argv[2] if len(sys.argv) == 3 else DEFAULT_KEY).read_text())
    print(json.dumps(score(json.loads(Path(sys.argv[1]).read_text()), key), indent=2))
