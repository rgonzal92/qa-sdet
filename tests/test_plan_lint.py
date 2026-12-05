"""The plan lint and the dispatch gate (qa_sdet.plan_lint): what the plan hook says when plan.json is written, what
dispatch refuses, and that each refusal is a warning the lint gave first."""

import json
import unittest
from pathlib import Path

from support import PLAN, PLAN1, Base, core

from qa_sdet import impact_map, md, plan_lint, results, run_folder


def plain_words(plan):
    """plan_lint.plain_words_warnings on a plan and its impact map, as the plan hook calls it."""
    return plan_lint.plain_words_warnings(plan, impact_map.read(plan))


class Gated(unittest.TestCase):
    """One rule decides which plans dispatch gates: a ticket run of a plan that has cases (not an analysis)."""

    def test_which_plans_are_gated(self):
        for kind, mode, want in (
            ("plan", None, True),
            ("ticket", None, True),
            (None, None, True),  # dispatch runs it as a ticket run: it is gated, so the lint says so at write
            ("explore", None, False),
            ("analysis", None, False),
            ("explore", "ticket", True),  # a ticket run asked of an explore plan
            ("plan", "explore", False),  # a bug hunt on a plan's page
        ):
            plan = {"kind": kind} if kind else {}
            self.assertEqual(plan_lint.is_gated(plan, mode), want, (kind, mode))

    def test_an_analysis_run_as_a_ticket_run_is_refused_for_having_no_cases(self):
        with self.assertRaisesRegex(core.BadInput, "kind 'analysis'"):
            plan_lint.gate({"kind": "analysis"}, Path("."), "ticket")
        plan_lint.gate({"kind": "analysis"}, Path("."), "explore")


class GateAndLintAgree(Base):
    """Every refusal of the dispatch gate is a warning the plan lint gave when plan.json was written: a planner who
    fixes what the lint says is never refused at dispatch."""

    def setUp(self):
        super().setUp()
        self.plan = json.loads(json.dumps(PLAN))
        self.run_dir = self.rundir("2026-11-25-PROJ-1+PROJ-2", plan=self.plan)

    def plans(self):
        cases = self.plan["cases"]
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": []},
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "covering_cases": ["TC-9"]},
        ]
        walk = {"routes": [{"route": "/billing", "component": "BillingPage"}]}
        yield "an AC with no case", {**self.plan, "cases": [c for c in cases if c["id"] != "TC-2"]}, None
        yield "uncovered locations", {**self.plan, "impact_map": impact}, None
        yield "an unaccounted route", {**self.plan, "impact_map": impact[:1]}, walk
        yield "an unreadable walk", self.plan, '{"routes": ['
        yield "no kind", {k: v for k, v in self.plan.items() if k != "kind"} | {"cases": cases[1:]}, None

    def test_each_refusal_is_a_warning_at_write(self):
        for what, plan, walk in self.plans():
            with self.subTest(what):
                consumers = run_folder.consumers(self.run_dir)
                consumers.unlink(missing_ok=True)
                if walk is not None:
                    consumers.write_text(walk if isinstance(walk, str) else json.dumps(walk))
                refused = plan_lint.refusals(plan, self.run_dir)
                self.assertTrue(refused, what)
                said = plan_lint.write_warnings(plan, self.run_dir)
                for r in refused:
                    self.assertTrue(any(w.startswith(r) for w in said), (r, said))
                with self.assertRaisesRegex(core.BadInput, "is not reconciled"):
                    plan_lint.gate(plan, self.run_dir, "ticket")

    def test_a_reconciled_plan_is_neither_refused_nor_warned_of_a_gap(self):
        self.assertEqual(plan_lint.refusals(self.plan, self.run_dir), [])
        plan_lint.gate(self.plan, self.run_dir, "ticket")
        self.assertFalse([w for w in plan_lint.write_warnings(self.plan, self.run_dir) if "dispatch refuses" in w])


class Shape(unittest.TestCase):
    def test_what_every_check_reads_past_is_named(self):
        plan = {
            "kind": "plan",
            "cases": {},
            "tickets": [{"acs": [{"id": "AC-1"}, {"text": "x"}, {"id": "ac-1"}]}, {"key": "P-2", "acs": "AC-1"}],
        }
        self.assertEqual(
            plan_lint.plan_shape_warnings(plan),
            [
                "`cases` must be a list of objects (references/planning.md)",
                "ticket 1 needs a text `key`: without one it gets no verdict and its ACs are not checked",
                "ticket 1: AC 2 needs an `id` (AC-<n>): an AC without one is not checked",
                "ticket 1 repeats AC id ac-1",
                "P-2: `acs` must be a list of objects, each with its `id`: none is checked as it is",
            ],
        )
        self.assertEqual(plan_lint.plan_shape_warnings(PLAN1), [])
        self.assertEqual(results.plan_tickets(PLAN1)[0]["key"], "PROJ-1")


class UnknownAcs(unittest.TestCase):
    """plan_lint.unknown_acs, what the plan hook says at write: a case names only its ticket's ACs."""

    def test_a_case_naming_an_ac_its_ticket_doesnt_list_is_named(self):
        cases = [
            {"id": "TC-1", "ticket": "PROJ-1", "ac": " ac-1 , AC-9"},
            {"id": "TC-2", "ac": ["AC-2", "AC-7"]},  # a one-ticket plan: a case naming no ticket is its ticket's
        ]
        plan = {**PLAN1, "cases": cases}
        said = lambda p: plan_lint.unknown_acs(results.plan_tickets(p), results.merged_cases(p, [], []))
        self.assertEqual(
            said(plan),
            [
                "TC-1 names AC-9, which PROJ-1 doesn't have: fix the case's `ac` in plan.json",
                "TC-2 names AC-7, which PROJ-1 doesn't have: fix the case's `ac` in plan.json",
            ],
        )
        no_acs = {**plan, "tickets": [{**PLAN1["tickets"][0], "acs": []}]}
        self.assertEqual(said(no_acs), [])  # a ticket with no ACs listed: nothing to check against


class PlainWords(unittest.TestCase):
    """The plan lint's plain-words check (plan_lint.plain_words_warnings, what the plan hook says at write; spec #12
    section 5): a ticket's `overview` and an affected location's `area`, `component` and `expected` are the app's words
    a report shows people, so a source path, a source file, `.data/` or backticked code in them is named, and a plan
    without an overview is told to write one. Warnings only: the technical fields are never read."""

    OVERVIEW = "Admins pick the label. Every page shows it. Other agencies keep theirs."

    @staticmethod
    def plan(kind="plan", overview=OVERVIEW, **entry):
        ticket = {**PLAN1["tickets"][0], **({"overview": overview} if overview is not None else {})}
        impact = [{"id": "IMP-1", "area": "Zone list", "route": "/zones", "covering_cases": ["TC-1"], **entry}]
        return {**PLAN1, "kind": kind, "tickets": [ticket], "impact_map": impact}

    def test_code_names_are_found_and_plain_words_are_not(self):
        for said, want in (
            ("Limit column (src/x.js)", ["src/x.js"]),
            ("frontend/src/widgets/summary.js and main.js", ["frontend/src/widgets/summary.js", "main.js"]),
            ("terms.jsx, Form.tsx, app.py, Zones.cs, Zone.java, App.vue, util.ts", None),
            ("read from .data/consumers.json", [".data/consumers.json"]),
            ("the `patternName` helper", ["`patternName`"]),
            ("lib/qa_sdet/results and src/state", ["lib/qa_sdet/results", "src/state"]),
            ("traced at main@abc1234", ["main@abc1234"]),
        ):
            with self.subTest(said):
                got = md.code_names(said)
                self.assertEqual(got, want, said) if want else self.assertEqual(len(got), 7, got)
        for plain in (
            "Signals list (/agency/signals.html)",
            "Shows '<chosen label> 3' and \"Plan 7\"",
            "patternName and describeSlot",  # camelCase is no tell: it is often a product's own word
            "Rows 3/4, Badge / dropdown, desktop/mobile",
            "https://qa.example.com/agency/ on build 2.8.0, e.g. version 3.5",
            "Header's fourth column reads '<label> #'; see Q1",
            "Record 5f3e2a1b not found; colour #a1b2c3d4",  # app data, not a revision
            "",
            None,
        ):
            self.assertEqual(md.code_names(plain), [], plain)
        self.assertEqual(md.code_names("Type `130` in src/x.js", backticks=False), ["src/x.js"])

    def test_a_source_path_in_an_impact_field_or_the_overview_is_named(self):
        self.assertEqual(plain_words(self.plan()), [])
        said = plain_words(self.plan(component="Limit column in src/x.js"))
        self.assertEqual(
            said,
            [
                "IMP-1 component names code (src/x.js): write it in the app's own words "
                "(references/feature-trace.md, Plain-English output rules)"
            ],
        )
        plan = self.plan(overview="Pages read `terms.jsx` now.", area="Zones (.data/x)", expected="Shows main.js")
        self.assertEqual(
            [w.split(":")[0] for w in plain_words(plan)],
            ["PROJ-1 overview names code (`terms.jsx`)", "IMP-1 area names code (.data/x)",
             "IMP-1 expected names code (main.js)"],
        )  # fmt: skip

    def test_the_technical_fields_are_never_read(self):
        plan = self.plan(
            relationship="terms.jsx builds the term; `describeSlot` reads it",
            files=[{"repo": "/home/you/app", "src": "frontend/src/state/terms.jsx"}],
            layer="ui",
        )
        plan["source_analysis"] = {"summary": "main.js mounts it", "files": [{"src": "src/x.js"}]}
        self.assertEqual(plain_words(plan), [])

    def test_the_trace_lines_the_report_shows_are_named_too(self):
        """REPORT.md's Affected locations shows a ruled-out route's reason and the trace's inaccessible and uncertain
        areas (a code-named one only counted): each is read like an impact field."""
        plan = self.plan()
        plan["source_analysis"] = {
            "ruled_out": [{"route": "/help", "reason": "imports Layout.jsx only"}, {"route": "/a", "reason": "no"}],
            "inaccessible_areas": ["the billing service", "`billingApi`"],
            "uncertain_areas": ["the cache in src/cache.js", 5],
        }
        self.assertEqual(
            [w.split(":")[0] for w in plain_words(plan)],
            ["ruled-out /help reason names code (Layout.jsx)", "inaccessible area 2 names code (`billingApi`)",
             "uncertain area 1 names code (src/cache.js)"],
        )  # fmt: skip
        plan["source_analysis"] = {"ruled_out": "odd", "inaccessible_areas": "src/x.js", "uncertain_areas": None}
        self.assertEqual(
            [w.split(":")[0] for w in plain_words(plan)],
            ["inaccessible area 1 names code (src/x.js)"],
        )  # one text is read as the report reads it; a ruled_out that is no list, the impact map names

    def test_a_ticket_with_no_overview_is_told_to_write_one(self):
        want = [
            "PROJ-1 has no overview: write 2-4 plain sentences on what the ticket changes, why, and what a user sees "
            "after it (references/planning.md)"
        ]
        for kind in ("plan", "ticket", "analysis"):  # an analysis writes the tickets from Jira too
            for overview in (None, "", "  "):
                self.assertEqual(plain_words(self.plan(kind, overview)), want, (kind, overview))
        self.assertEqual(plain_words(self.plan("explore", None)), [])  # no ticket to describe
        self.assertEqual(plain_words({"kind": "plan", "cases": []}), [])
        self.assertEqual(plain_words("odd"), [])

    def test_the_fixture_impact_plans_impact_fields_are_plain(self):
        """tests/fixture-impact's plans, as live planners wrote them: their entries name code only in `relationship`
        and `files`. Those written before v0.69.0 have no overview (written before the field), and some of their trace
        lines the report shows name code (written before the rule): the lint names those, and the report only counts
        them. Later ones say nothing the lint names."""
        from support import ROOT

        plans = sorted((ROOT / "tests/fixture-impact").glob("*-plan.json"))
        self.assertGreater(len(plans), 5)
        trace = 0
        for p in plans:
            with self.subTest(p.name):
                plan = json.loads(p.read_text())
                said = plain_words(plan)
                self.assertEqual([w for w in said if w.startswith("IMP-") or " overview names" in w], [])
                if all(t.get("overview") for t in plan["tickets"]):  # written under the plain-words rule (v0.69.0 on)
                    self.assertEqual(said, [])
                    continue
                self.assertEqual(len([w for w in said if "has no overview" in w]), 1)  # the missing overview, once
                trace += len([w for w in said if w.startswith(("ruled-out ", "inaccessible ", "uncertain "))])
        self.assertGreater(trace, 0)


if __name__ == "__main__":
    unittest.main()
