#!/usr/bin/env python3
"""`python3 tools/impact_score.py <plan.json> [expected-impact.json]`: how a plan did against a fixture's answer key
(default tests/fixture-impact/expected-impact.json), as JSON.

Developer tooling only (the plugin never runs it). Per affected location in the key: `found` when an impact_map entry or
a case on its route says one of its `match` words; `covered` when a case on its route does; `own_entry` when an entry
says it and no other location (one entry per affected location). `wrong`: the routes of
impact_map entries the key has no location or origin for; `unrouted`: entries with no route. `required`: whether each
of the key's required cases has a case on its route that says one of its words. `gaps_reported`: per discovery gap in
the key, whether the plan's source_analysis says one of its words."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_KEY = Path(__file__).resolve().parent.parent / "tests/fixture-impact/expected-impact.json"


def _route(value):
    """A route as the key writes it: the path only (no origin, query or fragment), with its leading slash."""
    path = urlsplit(str(value or "").strip()).path
    return ("/" + path.lstrip("/")) if path else ""


def _text(x):
    """Every string a plan item holds, lowercased: an area, a title, its steps, its expected result."""
    if isinstance(x, str):
        return x.lower()
    if isinstance(x, dict):
        return " ".join(_text(v) for v in x.values())
    if isinstance(x, list):
        return " ".join(_text(v) for v in x)
    return ""


def _says(item, route, words):
    return _route(item.get("route")) == route and any(w.lower() in _text(item) for w in words)


def score(plan, key):
    plan = plan if isinstance(plan, dict) else {}
    entries = [x for x in plan.get("impact_map") or [] if isinstance(x, dict)]
    cases = [x for x in plan.get("cases") or [] if isinstance(x, dict)]
    found, covered, own = [], [], []
    locs = key["locations"]
    for loc in locs:
        if any(
            _says(e, loc["route"], loc["match"])
            and not any(_says(e, o["route"], o["match"]) for o in locs if o is not loc)
            for e in entries
        ):
            own.append(loc["id"])
        on_case = any(_says(c, loc["route"], loc["match"]) for c in cases)
        if on_case or any(_says(e, loc["route"], loc["match"]) for e in entries):
            found.append(loc["id"])
        if on_case:
            covered.append(loc["id"])
    known = {key["origin"]["route"], *(x["route"] for x in locs)}
    analysis = _text(plan.get("source_analysis"))
    routes = [_route(e.get("route")) for e in entries]
    return {
        "found": found,
        "missed": [x["id"] for x in key["locations"] if x["id"] not in found],
        "covered": covered,
        "own_entry": own,
        "uncovered": [x["id"] for x in key["locations"] if x["id"] not in covered],
        "wrong": sorted({r for r in routes if r and r not in known}),
        "unrouted": sum(1 for r in routes if not r),
        "required": {r["kind"]: any(_says(c, r["route"], r["match"]) for c in cases) for r in key["required_cases"]},
        "gaps_reported": {g["file"]: any(w.lower() in analysis for w in g["match"]) for g in key["discovery_gaps"]},
        "entries": len(entries),
        "cases": len(cases),
    }


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__.split("\n", 1)[0])
    key = json.loads(Path(sys.argv[2] if len(sys.argv) == 3 else DEFAULT_KEY).read_text())
    print(json.dumps(score(json.loads(Path(sys.argv[1]).read_text()), key), indent=2))
