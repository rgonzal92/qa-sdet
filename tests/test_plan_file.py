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


class Text(unittest.TestCase):
    """A field written as a text or a list of texts: one line (a list's texts joined with '; ', as REPORT.md always
    did), or its texts."""

    def test_the_text_table(self):
        for v, line, texts in (
            ("Badge  shows\n130", "Badge shows 130", ["Badge shows 130"]),
            (["Badge shows", " count "], "Badge shows; count", ["Badge shows", "count"]),
            (None, "", []),  # missing
            ("", "", []),
            (["", "  ", None], "", []),
            (130, "130", ["130"]),  # a number is text
            (True, "", []),  # a wrong type
            (["a", True, ["b"], {"c": 1}, 2.5], "a; 2.5", ["a", "2.5"]),  # only texts and numbers count in a list
            (
                [{"text": " not in\nthis release "}, "b"],
                "not in this release; b",
                ["not in this release", "b"],
            ),  # its text
            ({"role": "admin", "flag": ["x", "y"], "none": ""}, "role: admin; flag: x; y", []),  # one object
        ):
            self.assertEqual((plan_file.text(v), plan_file.texts(v)), (line, texts), v)


class Lists(unittest.TestCase):
    """memory_corrections and known_bugs as lists (one object is a list of one), and the tickets that have a key."""

    def test_the_corrections_table(self):
        fix = {"text": "Moved", "fact_id": 3}
        for sa, want in (
            (None, []),  # missing
            ({}, []),
            ({"memory_corrections": None}, []),
            (["memory_corrections"], []),  # a wrong type: no source_analysis object
            ({"memory_corrections": fix}, [fix]),  # one object
            ({"memory_corrections": "Moved"}, ["Moved"]),
            ({"memory_corrections": [fix, "Moved"]}, [fix, "Moved"]),  # a list
        ):
            plan = {} if sa is None else {"source_analysis": sa}
            self.assertEqual(plan_file.corrections(plan), want, sa)

    def test_the_known_bugs_table(self):
        bug, other = {"key": "PROJ-77", "status": "open"}, {"key": "PROJ-79"}
        for plan, want in (
            ({}, ("", [])),  # missing
            ({"known_bugs": 7}, ("", [])),  # a wrong type
            ({"known_bugs": "PROJ-77 Sort\nPROJ-79 Typo"}, ("PROJ-77 Sort\nPROJ-79 Typo", [])),  # a text, as written
            ({"known_bugs": bug}, ("", [bug])),  # one object
            ({"known_bugs": [bug, "PROJ-79 Typo"]}, ("", [bug, "PROJ-79 Typo"])),  # a list
            ({"tickets": [{"key": "PROJ-1", "known_bugs": [bug]}, {"known_bugs": other}]}, ("", [bug, other])),
            ({"known_bugs": [bug], "tickets": [{"key": "PROJ-1", "known_bugs": "PROJ-79"}]}, ("", [bug])),
        ):
            self.assertEqual(plan_file.known_bugs(plan), want, plan)

    def test_the_tickets_that_have_a_key_and_a_key_spelled_one_way(self):
        tickets = [{"key": " proj-1 "}, {"key": ""}, {"key": "  "}, {"key": 12}, {"key": ["P-2"]}, "P-3", {}]
        self.assertEqual(plan_file.tickets({"tickets": tickets}), [{"key": " proj-1 "}])
        self.assertEqual(plan_file.key({"key": " proj-1 "}), "PROJ-1")
        for plan in ({}, {"tickets": {"key": "PROJ-1"}}, {"tickets": "PROJ-1"}, None):  # missing, one object, a text
            self.assertEqual(plan_file.tickets(plan), [], plan)

    def test_no_other_module_spells_the_list_fields(self):
        import ast
        from pathlib import Path

        lib = Path(plan_file.__file__).parent
        for f in sorted(lib.glob("*.py")):
            if f.name == "plan_file.py":
                continue
            said = {n.value for n in ast.walk(ast.parse(f.read_text())) if isinstance(n, ast.Constant)}
            self.assertFalse(said & {"memory_corrections", "known_bugs"}, f"{f.name} reads a list field plan_file owns")


class OneObject(Base):
    """A memory correction or known bug written alone, as one object, reads as a list of one in every reader."""

    def test_one_correction_object_is_linted_shown_and_applied(self):
        from support import RUN1, run

        from qa_sdet import core, ingest, plan_lint

        con = core.connect()
        try:
            ingest.ingest(con, run(route="/form", facts=[{"kind": "rule", "text": "Saves 0-130"}]))
            fact = con.execute("SELECT id FROM facts").fetchone()[0]
            fix = {"text": "Memory said SpeedForm.tsx saves 0-130; it moved", "fact_id": fact}
            plan = {**PLAN1, "source_analysis": {"memory_corrections": fix}}
            d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)])
            self.assertIn("memory correction 1 names code", " ".join(plan_lint.write_warnings(plan, d)))
            self.assertEqual(cli("report", str(d))[0], 0)
            self.assertIn("more place the dependency trace could not confirm", (d / "REPORT.md").read_text())
            self.assertEqual(ingest.ingest_plan(con, plan, core.now())["corrected"], {"facts": 1, "consumers": 0})
            self.assertEqual(con.execute("SELECT stale FROM facts WHERE id=?", (fact,)).fetchone()[0], 1)
        finally:
            con.close()

    def test_one_known_bug_object_reaches_the_brief(self):
        self.config(qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], browser="chrome")
        bug = {"key": "PROJ-77", "status": "open", "summary": "Sort breaks on ties"}
        tickets = [{**PLAN1["tickets"][0], "known_bugs": {"key": "PROJ-79", "summary": "Typo"}}]
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "known_bugs": bug, "tickets": tickets})
        code, out, err = cli("dispatch", str(d), "--route", "/form")
        self.assertEqual(code, 0, err)
        known = run_folder.brief(d, json.loads(out)["slug"]).read_text().split("## Known Jira bugs", 1)[1]
        self.assertIn("\n- PROJ-77 [open] Sort breaks on ties\n- PROJ-79 Typo", known)


class ListedText(Base):
    """Named changes 2 to 4: a field written as a list reads as its texts joined with '; ' in the brief, the Jira
    comment, the plan lint, the dispatch gate and stored trace knowledge."""

    def plan(self):
        case = {**PLAN1["cases"][0], "ac": ["AC-1", "AC-2"], "expected": ["Saved", "toast shows"]}
        case |= {"rationale": ["Boundary", "from AC-1"], "impact_ids": ["IMP-1"]}
        entry = {"id": "IMP-1", "area": ["Form", "header"], "component": "Badge", "route": "/form"}
        entry |= {"expected": ["Shows 130"], "relationship": ["Reads the limit", "renders it"]}
        entry |= {"dependency_kind": "direct", "risk": "High", "covering_cases": ["TC-1"]}
        return {**PLAN1, "cases": [case, PLAN1["cases"][1]], "impact_map": [entry]}

    def test_the_brief_prints_a_listed_ac_why_expected_and_impact_field(self):
        self.config(qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], browser="chrome")
        d = self.rundir("2026-11-23-PROJ-1", plan=self.plan())
        code, out, err = cli("dispatch", str(d), "--route", "/form")
        self.assertEqual(code, 0, err)
        brief = run_folder.brief(d, json.loads(out)["slug"]).read_text()
        self.assertIn("- TC-1 [P1] (PROJ-1, AC-1; AC-2) Save 130\n", brief)
        self.assertIn("\n  Why: Boundary; from AC-1\n", brief)
        self.assertIn("\n  Expected: Saved; toast shows\n", brief)
        self.assertIn(
            "\n- IMP-1 [direct, High]: Form; header, Badge — expect: Shows 130 — Reads the limit; renders it", brief
        )

    def test_the_plan_lint_and_the_dispatch_gate_join_a_list(self):
        from qa_sdet import plan_lint

        plan = self.plan()
        plan["tickets"] = [
            {**plan["tickets"][0], "acs": [*plan["tickets"][0]["acs"], {"id": "AC-3", "text": ["No", "negative"]}]}
        ]
        plan["impact_map"].append({**plan["impact_map"][0], "id": "IMP-2", "covering_cases": []})
        d = self.rundir("2026-11-23-PROJ-1", plan=plan)
        gaps = ["PROJ-1 AC-3 (No; negative) has no case", "IMP-2 (Form; header, /form) has no case on its route"]
        warnings = " ".join(plan_lint.write_warnings(plan, d))
        self.config(qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], browser="chrome")
        code, _, err = cli("dispatch", str(d), "--route", "/form")
        self.assertEqual(code, 2)
        for gap in gaps:
            self.assertIn(gap, warnings)
            self.assertIn(gap, err)
        self.assertNotIn("['", warnings + err)

    def test_a_reason_written_as_objects_with_a_text_still_counts(self):
        """An item written as an object (a structured correction's shape, ADR 0018) is its `text`, in a location's
        exclusion_reason and a ruled_out line's reason too."""
        from qa_sdet import plan_lint

        plan = self.plan()
        excluded = {**plan["impact_map"][0], "id": "IMP-2", "covering_cases": []}
        plan["impact_map"].append({**excluded, "exclusion_reason": [{"text": "not in this release"}]})
        plan["source_analysis"] = {"ruled_out": [{"route": "/admin", "reason": [{"text": "another team's page"}]}]}
        warnings = " ".join(plan_lint.write_warnings(plan, self.rundir("2026-11-23-PROJ-1", plan=plan)))
        self.assertNotIn("IMP-2", warnings)
        self.assertNotIn("needs a route and a reason", warnings)

    def test_the_jira_comment_joins_a_list(self):
        from support import RUN1

        plan = self.plan()
        plan["tickets"] = [
            {
                **plan["tickets"][0],
                "acs": [{"id": "AC-1", "text": ["Saves 0-130", "rejects negatives"]}, plan["tickets"][0]["acs"][1]],
            }
        ]
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "Nothing"}, RUN1["cases"][1]]}
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", run)])
        self.assertEqual(cli("report", str(d))[0], 0)
        comment = (d / "JIRA.md").read_text()
        self.assertIn("- ❌ AC-1 Saves 0-130; rejects negatives\n", comment)
        self.assertNotIn("['", comment + (d / "REPORT.md").read_text())


class ListedTrace(Base):
    """Named change 4: stored trace knowledge keeps an affected location's listed area, relationship and component
    as one joined text."""

    def test_a_listed_area_relationship_and_component_are_stored_joined(self):
        from support import git_repo

        from qa_sdet import core, ingest

        repo = git_repo(self.t / "app", {"src/Zones.jsx": "export function Zones() { return 1; }\n"})
        entry = {"id": "IMP-1", "area": ["Zone list", "header"], "relationship": ["Reads", "renders"]}
        entry |= {"component": ["Badge", "count"], "route": "/zones", "evidence": "Source-verified"}
        sa = {"summary": "Zones show the limit.", "files": [{"repo": str(repo), "src": "src/Zones.jsx"}]}
        plan = {"kind": "ticket", "tickets": [{"key": "PROJ-1"}], "source_analysis": sa, "impact_map": [entry]}
        con = core.connect()
        try:
            res = ingest.ingest_plan(con, plan, core.now())
            self.assertTrue(res["trace"]["stored"], res)
            row = con.execute("SELECT consumers FROM trace_knowledge WHERE id=?", (res["trace"]["id"],)).fetchone()
        finally:
            con.close()
        stored = json.loads(row[0])[0]
        self.assertEqual(
            (stored["area"], stored["relationship"], stored["component"]),
            ("Zone list; header", "Reads; renders", "Badge; count"),
        )


TOKEN = "Authorization: Bearer abcdefghijklmnopqrst"  # test_dispatch's planted secret


class Read(Base):
    """The one read of plan.json, scrubbed, for every reader, and what a missing or broken file gives."""

    def test_the_read_table(self):
        d = self.rundir("2026-11-23-PROJ-1")
        f = run_folder.plan(d)
        for body, want, why in (
            (None, None, "missing"),
            ("{", None, "JSONDecodeError"),  # broken
            ("[" * 3000 + "]" * 3000, None, "RecursionError"),  # too deep to read or scrub
            ('["kind"]', ["kind"], ""),  # a wrong type: read, and no plan for load
            (
                "﻿" + json.dumps({"kind": "plan", "note": TOKEN}),
                {"kind": "plan", "note": "Authorization: [REDACTED]"},
                "",
            ),
        ):
            if body is None:
                f.unlink(missing_ok=True)
            else:
                f.write_text(body, encoding="utf-8")
            self.assertEqual(plan_file.read(d), (want, why), body and body[:20])
            self.assertEqual(plan_file.load(d), want if isinstance(want, dict) else {}, body and body[:20])
        self.assertEqual(plan_file.parse(json.dumps({"steps": [TOKEN]})), {"steps": ["Authorization: [REDACTED]"]})
        with self.assertRaises(ValueError):
            plan_file.parse("{")

    def test_no_module_but_plan_file_parses_plan_json(self):
        import re
        from pathlib import Path

        root = Path(plan_file.__file__).parents[2]
        reads = re.compile(r"(\bread|load_json|loads|load)\(\s*(run_folder\.plan\(|Path\(\w+\[.plan_file.\])")
        for f in sorted([*root.glob("lib/qa_sdet/*.py"), *root.glob("hooks/*.py")]):
            if f.name != "plan_file.py":
                self.assertIsNone(reads.search(f.read_text()), f"{f.name} parses plan.json itself")
        for f in ("lib/qa_sdet/ingest.py", "hooks/posttooluse.py"):  # each holds a plan's text before it is read
            self.assertIn("plan_file.parse(", (root / f).read_text(), f)

    def test_dispatch_reads_the_scrubbed_plan(self):
        """Named change 5: the gate's refusal quoted an AC's text as plan.json holds it, a secret too."""
        self.config(qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], browser="chrome")
        ticket = {**PLAN1["tickets"][0], "acs": [*PLAN1["tickets"][0]["acs"], {"id": "AC-3", "text": TOKEN}]}
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "tickets": [ticket]})
        code, _, err = cli("dispatch", str(d), "--route", "/form")
        self.assertEqual(code, 2)
        self.assertIn("PROJ-1 AC-3 (Authorization: [REDACTED]) has no case", err)
        self.assertNotIn("abcdefghijklmnopqrst", err)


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

    def test_known_bugs_combines_plan_text_with_ticket_lists_and_tickets_merges_case_dups(self):
        """#134(1) & #156: plan-level known_bugs text preserves ticket lists; case-duplicate tickets merge."""
        from qa_sdet import brief, report

        plan = {
            "known_bugs": "PROJ-90 Typo in header",
            "tickets": [
                {"key": "PROJ-1", "known_bugs": [{"key": "PROJ-77", "status": "Open", "summary": "Sort wrong"}]}
            ],
        }
        text, items = plan_file.known_bugs(plan)
        self.assertEqual(text, "PROJ-90 Typo in header")
        self.assertEqual(len(items), 1)
        shown = brief._known_bugs(plan)
        self.assertIn("PROJ-90 Typo in header", shown)
        self.assertIn("PROJ-77 [Open] Sort wrong", shown)

        # #156: duplicate ticket entries differing only in case merge into one ticket, one comment file, no false uncovered AC
        dup_plan = {
            "kind": "plan",
            "tickets": [
                {"key": "PROJ-1", "summary": "Speed form", "acs": [{"id": "AC-1", "text": "Saves 0-130"}]},
                {"key": "proj-1", "acs": [{"id": "AC-2", "text": "Rejects 131"}]},
            ],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "title": "Save", "route": "/form", "expected": "ok"},
                {
                    "id": "TC-2",
                    "ticket": "proj-1",
                    "ac": "AC-2",
                    "title": "Reject",
                    "route": "/form",
                    "expected": "err",
                },
            ],
        }
        ts = plan_file.tickets(dup_plan)
        self.assertEqual(len(ts), 1)
        self.assertEqual(ts[0]["key"], "PROJ-1")
        self.assertEqual([a["id"] for a in ts[0]["acs"]], ["AC-1", "AC-2"])
        d = self.rundir("tickets/PROJ-1-dup", plan=dup_plan)
        report.write_report(d)
        rep_text = (d / "REPORT.md").read_text()
        self.assertNotIn("PROJ-1, proj-1", rep_text)
        self.assertNotIn("has no case", rep_text)
        self.assertEqual([p.name for p in d.glob("JIRA*.md")], ["JIRA.md"])


if __name__ == "__main__":
    unittest.main()
