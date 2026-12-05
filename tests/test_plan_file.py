"""plan.json's one reader (qa_sdet.plan_file): each shape rule against a missing key, a wrong type, one object and a
list, and each behaviour change the rules made, through the command that shows it."""

import json
import unittest

from support import PLAN1, Base, cli

from qa_sdet import plan_file, run_folder

CASES = [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "steps": ["Open"], "expected": "Saved"}]


class Kind(unittest.TestCase):
    """A plan's kind: as written when it is one of the four, else what it holds (analysis with no cases, plan with
    cases); an older version's map and locators read as explore."""

    def test_the_kind_table(self):
        for plan, want in (
            ({"kind": "analysis", "cases": CASES}, "analysis"),  # written: as written
            ({"kind": "plan", "cases": []}, "plan"),
            ({"kind": "ticket"}, "ticket"),
            ({"kind": "explore", "cases": CASES}, "explore"),
            ({"kind": "map"}, "explore"),  # an older version's
            ({"kind": "locators", "cases": CASES}, "explore"),
            ({}, "analysis"),  # missing: what it holds
            ({"cases": CASES}, "plan"),
            ({"kind": None, "cases": CASES}, "plan"),
            ({"kind": 3}, "analysis"),  # a wrong type
            ({"kind": ["ticket"], "cases": CASES}, "plan"),
            ({"kind": {"name": "ticket"}}, "analysis"),  # one object
            ({"kind": "Ticket", "cases": CASES}, "plan"),  # none of the four
            ({"cases": CASES[0]}, "analysis"),  # one case, not in a list: no case
            ({"cases": ["TC-1"]}, "analysis"),  # a list of no objects
            ([], "analysis"),  # no plan
            (None, "analysis"),
        ):
            self.assertEqual(plan_file.kind(plan), want, plan)

    def test_runs_in_the_folder_make_an_analysis_or_a_plan_a_ticket_run(self):
        for plan, want in (
            ({"kind": "analysis"}, "ticket"),
            ({"kind": "plan"}, "ticket"),
            ({"cases": CASES}, "ticket"),  # no kind: a plan, and it ran
            ({}, "ticket"),
            ({"kind": "explore"}, "explore"),
            ({"kind": "map"}, "explore"),
        ):
            self.assertEqual(plan_file.kind(plan, ran=True), want, plan)

    def test_entries_are_the_objects_of_the_list_under_a_key(self):
        for obj, want in (
            ({"cases": [{"id": "TC-1"}, "TC-2", None, {"id": "TC-3"}]}, [{"id": "TC-1"}, {"id": "TC-3"}]),
            ({}, []),  # missing
            ({"cases": {"id": "TC-1"}}, []),  # one object
            ({"cases": "TC-1"}, []),  # a wrong type
            (["cases"], []),  # no object to read
        ):
            self.assertEqual(plan_file.entries(obj, "cases"), want, obj)


class NoKind(Base):
    """Named change 1: a plan with no `kind` reads as what it holds, in every reader."""

    def plan(self, **fields):
        plan = {k: v for k, v in PLAN1.items() if k != "kind"}
        return {**plan, **fields}

    def test_a_plan_with_cases_and_no_kind_is_listed_in_the_index(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=self.plan())
        code, _, err = cli("report", str(d))
        self.assertEqual((code, err), (0, ""))
        rows = [x for x in (self.home / "README.md").read_text().splitlines() if d.name in x]
        self.assertEqual(len(rows), 1, (self.home / "README.md").read_text())
        self.assertIn("| plan | plan only (2 cases) |", rows[0])

    def test_plan_find_offers_a_plan_with_cases_and_no_kind_for_reuse(self):
        d = self.rundir("PROJ-1", plan=self.plan())
        code, out, err = cli("plan-find", str(self.proj), "--keys", "PROJ-1")
        self.assertEqual((code, err), (0, ""))
        found = json.loads(out)["reusable_plan"]
        self.assertEqual((found["run_dir"], found["kind"]), (str(d.resolve()), "plan"))

    def test_dispatch_refuses_a_plan_with_no_kind_and_no_cases_as_an_analysis(self):
        self.config(qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], browser="chrome")
        d = self.rundir("2026-11-23-PROJ-1", plan=self.plan(cases=[]))
        code, _, err = cli("dispatch", str(d), "--route", "/form")
        self.assertEqual(code, 2)
        self.assertIn("kind 'analysis'", err)
        self.assertEqual(sorted(run_folder.data(d).glob("brief-*.md")), [])

    def test_the_plan_lint_says_how_it_reads_a_kind_it_does_not_know(self):
        from qa_sdet import plan_lint

        said = lambda plan: [w for w in plan_lint.plan_shape_warnings(plan) if "`kind`" in w]
        self.assertEqual(said(self.plan()), ["`kind` is missing: read as `plan` (it has cases)"])
        self.assertEqual(said(self.plan(cases=[])), ["`kind` is missing: read as `analysis` (it has no cases)"])
        self.assertEqual(
            said(self.plan(kind="Ticket")),
            ["`kind` 'Ticket' is none of analysis, plan, ticket, explore: read as `plan` (it has cases)"],
        )
        self.assertEqual(said(self.plan(kind="map")), ["`kind` 'map' is an older version's: read as `explore`"])
        self.assertEqual(said(self.plan(kind="ticket")), [])


if __name__ == "__main__":
    unittest.main()
