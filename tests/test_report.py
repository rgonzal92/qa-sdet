"""REPORT.md (the stakeholder report), its operator handoff and the run index (qa_sdet.report): what each says, the
report's adaptive sections, its validation, its layout and its escaping."""

import fcntl
import json
import os
import re
import threading
import unittest
from unittest import mock

import report_invariants

from support import (
    GOOD_SPEC,
    PLAN,
    PLAN1,
    PLAN1_ANSWERED,
    RUN1,
    RUN_FORM,
    RUN_LIST,
    Base,
    Rendering,
    cli,
    good_draft,
    section,
    sections,
    spacing_problems,
)

from qa_sdet import cards, core, inbox, ingest, report, report_blocks, report_sections

RUN1_FAIL = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
MANDATORY = ["Overview", "Scope and Methodology", "Results", "Coverage and Limitations"]


def row(text, first):
    """The table row of `text` whose first cell is `first`, as its cells."""
    line = next(x for x in text.splitlines() if x.startswith(f"| {first} |"))
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]


class Report(Base):
    """REPORT.md, its handoff and the index as a whole: report kinds, odd input and the run index."""

    def test_ticket_report_two_tickets_two_routes(self):
        d = self.rundir(plan=PLAN, runs=[("form", RUN_FORM), ("list", RUN_LIST)])
        (d / "bugs/BUG-1.md").write_text("x")
        (d / "bugs/BUG-2.md").write_text("x")
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        code, out, _ = cli("report", str(d))
        self.assertEqual((code, out.strip()), (0, str(d / "REPORT.md")))
        r = (d / "REPORT.md").read_text()
        self.assertTrue(r.startswith("# QA Report — PROJ-1, PROJ-2\n\n## 1. Overview\n\n"), r)
        self.assertEqual(
            [t for _, t in sections(r)],
            [
                "Overview",
                "Scope and Methodology",
                "Acceptance Criteria Traceability",
                "Results",
                "Findings",
                "Coverage and Limitations",
                "Risks and Open Questions",
                "Supporting Evidence",
            ],
        )
        self.assertEqual([n for n, _ in sections(r)], list(range(1, 9)))  # numbered without a gap
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Failed"])  # the worst ticket's
        summary = section(r, "Executive Summary")
        self.assertIn(  # one line per ticket: its outcome, its Jira comment's counts and why, in display ids
            "- PROJ-1: **Failed** (1/2 test cases passed) — TC-2 failed (AC-2); BUG-1 HIGH.\n"
            "- PROJ-2: **Inconclusive** (1/2 test cases passed) — TC-4 open question; BUG-2 LOW.\n",
            summary,
        )
        acs = section(r, "Acceptance Criteria Traceability")
        self.assertEqual(row(acs, "PROJ-1 / AC-1")[2:4], ["TC-1", "Met"])
        self.assertEqual(row(acs, "PROJ-1 / AC-2")[2:4], ["TC-2", "Not Met"])
        self.assertEqual(row(acs, "PROJ-2 / AC-1")[2:4], ["TC-3, TC-4", "Requires Clarification"])
        res = section(r, "Results")
        self.assertEqual(
            row(res, "TC-2"),
            ["TC-2", "[PROJ-1 / AC-2] Reject 131", "PROJ-1 / AC-2", "Error shown", "131 saved", "FAIL", "BUG-1"],
        )
        self.assertEqual(row(res, "TC-4")[4:6], ["Order of ties unspecified", "INCONCLUSIVE"])
        self.assertEqual([row(res, s)[1] for s in ("Passed", "Failed", "Inconclusive", "Total")], ["2", "1", "1", "4"])
        self.assertIn("\n1. Open form\n2. Type 130 \\| save\n", res)  # its steps, in the fold
        findings = section(r, "Findings")
        self.assertIn("### BUG-1 — Speed accepts 131\n\n- **Classification:** Confirmed defect\n", findings)
        self.assertIn("### BUG-2 — Header misaligned\n", findings)
        self.assertIn("- **Evidence:** [bug draft](bugs/BUG-1.md), [screenshot](evidence/BUG-1.png)\n", findings)
        cov = section(r, "Coverage and Limitations")
        self.assertIn("<details><summary>Other (1)</summary>\n\n- Keyboard only: out of time", cov)
        self.assertIn(
            "<details><summary>/form (COMPLETED, build 1.42) — boundary ❌, happy-path ✅</summary>\n\n"
            "Explored the speed field.",
            cov,
        )
        self.assertIn("- PROJ-1: Risk: rounding.", section(r, "Risks and Open Questions"))
        self.assertIn("- mobile\n", section(r, "Scope and Methodology"))  # the plan's out of scope
        for absent in ("acli", "qa-mem", "## What to do", "possible duplicate", "History", "run-form.json"):
            self.assertNotIn(absent, r)
        h = report.render_handoff(d)
        blocks = h.split("\n\n")
        self.assertEqual(blocks[:2], ["# QA handoff — PROJ-1, PROJ-2", "ticket · 2026-11-23 · build 1.42"])
        self.assertEqual(  # one line per ticket: its verdict and why, once
            blocks[2],
            "- PROJ-1: ❌ FAIL — TC-2 failed (AC-2); BUG-1 HIGH\n- PROJ-2: ⚠️ PASS WITH NOTES — TC-4 open question; BUG-2 LOW",
        )
        self.assertIn(
            "## PROJ-1: Speed limit form\n\n❌ FAIL · build 1.42 · 1 of 2 cases passed · 1 bug\n\n### Bugs", h
        )
        self.assertIn("## PROJ-2: Incident list\n\n⚠️ PASS WITH NOTES · build 1.42 · 1 of 2 cases passed · 1 bug", h)
        self.assertIn(  # the case that failed on it, and its AC
            "#### BUG-1 Speed accepts 131 (HIGH, CONFIRMED)\n\n- Page /form · found by TC-2 (AC-2)\n"
            "- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png) · ⚠",
            h,
        )
        self.assertIn(
            "#### BUG-2 Header misaligned (LOW, CONFIRMED)\n\n- Page /list\n- [draft](bugs/BUG-2.md) · ⚠ no repro spec",
            h,
        )
        self.assertIn(
            "3. Answer: Is 0 a valid speed? _(from /form)_\n4. Answer the question TC-4 raised: see Results.", h
        )
        order = [h.index(x) for x in ("## What to do", "## PROJ-1", "### Bugs", "## PROJ-2")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(
            sorted(p.name for p in d.glob("jira-comment*")), ["jira-comment-PROJ-1.txt", "jira-comment-PROJ-2.txt"]
        )

    def test_report_prints_its_path_and_with_handoff_what_the_operator_does_next(self):
        """`qa-mem report <run-folder>` prints REPORT.md's path, as before; `--handoff` prints what to do, the Jira commands
        and the filing blocks REPORT.md no longer holds, then the path."""
        d = self.rundir(plan=PLAN, runs=[("form", RUN_FORM), ("list", RUN_LIST)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        self.assertEqual(cli("report", str(d)), (0, f"{d / 'REPORT.md'}\n", ""))
        code, out, err = cli("report", str(d), "--handoff")
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("# QA handoff — PROJ-1, PROJ-2\n"), out)
        self.assertTrue(out.endswith(f"\nREPORT: {d / 'REPORT.md'}\n"), out)
        for said in (
            "## What to do",
            "1. File the bug: [BUG-1](bugs/BUG-1.md)",
            "--key PROJ-1 --body-file",
            "workitem create",
        ):
            self.assertIn(said, out)
        r = (d / "REPORT.md").read_text()
        for absent in ("acli", "qa-mem bug-status", "## What to do", "possible duplicate", "## History"):
            self.assertNotIn(absent, r)
        self.assertEqual(cli("report", str(d), "--handoff", "--bogus")[0], 2)
        self.assertEqual(cli("report")[0], 2)

    def test_a_known_bug_resighted_as_run_json_says_counts_like_a_new_one(self):
        """run-json.md: a re-sighting carries the hash and severity its card line shows, classification CONFIRMED. Rated
        HIGH, it fails the ticket (docs/GUIDE.md FAIL rule), as a new HIGH bug would."""
        self.rundir(
            name="2026-11-22-PROJ-0",
            runs=[
                (
                    "form",
                    {
                        **RUN1,
                        "run_id": "r-0",
                        "cases": [],
                        "bugs": [
                            {
                                "route": "/form",
                                "title": "Speed accepts 131",
                                "symptom": "131 saved",
                                "severity": "HIGH",
                                "classification": "CONFIRMED",
                            }
                        ],
                    },
                )
            ],
        )
        ingest.ingest_pending(self.proj / "qa-out")
        con = core.connect()
        try:
            line = next(x for x in cards.card(con, "/form").splitlines() if "Speed accepts 131" in x)
        finally:
            con.close()
        h, sev = re.match(r"- ([0-9a-f]{12}) \w+ \[([^\]]+)\]", line).groups()
        resight = {
            "route": "/form",
            "title": "Speed accepts 131",
            "hash": h,
            "severity": sev,
            "classification": "CONFIRMED",
            "ticket": "PROJ-1",
        }
        d = self.rundir(
            name="2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", {**RUN1, "run_id": "r-1", "bugs": [resight]})]
        )
        r = report.render_report(d)
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Failed"])
        self.assertIn(f"- **Classification:** Confirmed defect (known bug {h}, seen again)\n", r)
        handoff = report.render_handoff(d)
        self.assertIn("\n\n❌ FAIL · build 1.42 · ", handoff)
        self.assertIn("\n\nknown bug Speed accepts 131 HIGH\n\n", handoff)  # the reason, under the status line

    def test_nothing_run_yet(self):
        d = self.rundir(plan=PLAN)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertEqual(r.count("| NOT EXECUTED |"), 4)  # every case
        self.assertEqual(row(section(r, "Results"), "Not Executed"), ["Not Executed", "4"])
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Inconclusive"])
        self.assertEqual(row(r, "Build / Version"), ["Build / Version", "Not run yet"])
        self.assertIn("| Confidence | Low |\n| Recommended Disposition | Further Investigation |\n", r)
        h = report.render_handoff(d)
        self.assertIn("- PROJ-1: ⏳ NOT STARTED — testing hasn't started yet\n", h)
        self.assertIn("⏳ NOT STARTED · build not run yet · 0 of 2 cases passed · no bugs", h)
        self.assertEqual(list(d.glob("jira-comment*")), [])  # nothing to say yet: no comment
        for absent in ("Findings", "Test Sessions", "Questions for the Team"):
            self.assertNotIn(absent, r)

    def test_empty_folder_and_broken_files(self):
        d = self.rundir("2026-11-20-x")
        r = report.render_report(d)
        self.assertIn("Nothing recorded yet", r)
        self.assertEqual([t for _, t in sections(r)], MANDATORY)  # an empty folder: the mandatory sections only
        (d / ".data/plan.json").write_text("{nope")
        (d / ".data/run-a.json").write_text("[1]")
        r = report.render_report(d)
        problems = "- plan.json unreadable (JSONDecodeError)\n- run-a.json is not an object"
        self.assertIn(f"### Problems Reading This Folder\n\n{problems}", section(r, "Coverage and Limitations"))
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Blocked"])  # a run file that can't be read
        self.assertIn(f"## Problems reading this folder\n\n{problems}", report.render_handoff(d))
        self.assertEqual(cli("report", str(self.proj))[0], 2)  # not a qa-out/<run-folder> folder

    def test_explore_kind(self):
        run = {**RUN_FORM, "mode": "explore", "cases": [], "bugs": [{**RUN_FORM["bugs"][0], "ticket": None}]}
        d = self.rundir(
            "2026-11-23-form",
            plan={"kind": "explore", "title": "/form", "env": {"url": "http://localhost:8765"}},
            runs=[("form", run)],
        )
        r = report.render_report(d)
        self.assertTrue(r.startswith("# QA Report — /form\n\n"), r)
        self.assertEqual(row(r, "Ticket"), ["Ticket", "N/A (Exploratory)"])
        self.assertEqual(row(r, "Activity"), ["Activity", "Exploratory Testing"])
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Failed"])  # a confirmed HIGH bug
        self.assertIn("| Recommended Disposition | Further Investigation |\n", r)
        self.assertIsNone(section(r, "Acceptance Criteria Traceability"))  # no ACs
        self.assertIn("### BUG-1 — Speed accepts 131\n", section(r, "Findings"))
        self.assertIn("### Test Sessions", r)
        h = report.render_handoff(d)
        self.assertEqual(h.split("\n\n")[1], "explore · 2026-11-23 · build 1.42 · /form COMPLETED · 1 bug")
        self.assertIn("1. Check the bug: BUG-1 Speed accepts 131 (HIGH)\n", h)  # no draft: nothing to file, no link
        self.assertIn(
            "## Bugs\n\n### BUG-1 Speed accepts 131 (HIGH, CONFIRMED)\n\n- Page /form\n- ⚠ no draft bugs/BUG-1.md", h
        )
        self.assertNotIn("History", r + h)

    def test_plan_kind(self):
        d = self.rundir("2026-11-23-plan-PROJ-1", plan={**PLAN, "kind": "plan"})
        r = report.render_report(d)
        self.assertTrue(r.startswith("# QA Report — PROJ-1, PROJ-2\n\n"), r)
        self.assertEqual(row(r, "Activity"), ["Activity", "Test Planning (Not Executed)"])
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Inconclusive"])
        self.assertEqual(row(section(r, "Results"), "TC-1")[4:6], ["Not executed yet", "NOT EXECUTED"])
        self.assertEqual(row(r, "PROJ-1 / AC-1")[3:], ["Not Verified", "not executed yet"])
        self.assertIn("| Medium | Run the test plan (Stage 3). |", r)
        for absent in ("| PASS |", "What to do", "jira-comment", "Test Sessions"):
            self.assertNotIn(absent, r)
        h = report.render_handoff(d)
        self.assertEqual(
            h.split("\n\n")[1:3],
            [
                "plan · 2026-11-23 · not run yet · 4 cases",
                "- PROJ-1: Speed limit form — 2 AC, 2 cases\n- PROJ-2: Incident list — 1 AC, 2 cases",
            ],
        )
        one = self.rundir("2026-11-23-plan-1", plan={**PLAN1, "kind": "plan", "questions": []})
        self.assertTrue(report.render_report(one).startswith("# QA Report — PROJ-1: Speed limit form\n\n"))
        self.assertEqual(
            report.render_handoff(one).rstrip("\n").split("\n\n"),
            ["# QA handoff — PROJ-1: Speed limit form", "plan · 2026-11-23 · not run yet · 2 cases"],
        )

    def test_analysis_kind(self):
        acs = [{"id": "AC-1", "text": "Saves 0-130", "route": "/form"}, {"id": "AC-2", "text": "Rejects 131"}]
        t = {**PLAN1["tickets"][0], "acs": acs, "plan": {"risks": ["Rounding at 130.5"]}}
        analysis = {**PLAN1, "kind": "analysis", "tickets": [t], "cases": [], "may_change": []}
        d = self.rundir("PROJ-1", plan=analysis)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertTrue(r.startswith("# QA Report — PROJ-1: Speed limit form\n\n"), r)
        self.assertEqual(row(r, "Activity"), ["Activity", "Ticket Analysis (Not Planned)"])
        self.assertIn(
            "#### Q1\n\n- **Question:** Is 0 a valid speed? (raised in test plan)\n- **Status:** Open (Blocking)\n",
            section(r, "Questions for the Team"),
        )
        self.assertIn("- Risk: Rounding at 130.5.", section(r, "Risks and Open Questions"))
        res = section(r, "Results")
        self.assertIn("No test cases yet", res)
        self.assertIn("<details open><summary>Acceptance Criteria and Test Steps</summary>", res)  # open: the analysis
        self.assertIn("- AC-1 Saves 0-130 (page: /form)\n- AC-2 Rejects 131\n", res)
        self.assertEqual(row(r, "AC-2")[3:], ["Not Verified", "no test case yet"])
        self.assertIn("| Medium | Plan the test cases (Stage 2: the test plan). |", r)
        for absent in ("| PASS |", "What to do", "jira-comment"):
            self.assertNotIn(absent, r)
        h = report.render_handoff(d)
        self.assertEqual(h.split("\n\n")[1], "analysis · 2026-11-23 · not planned yet · 2 ACs")
        self.assertIn("## Questions\n\n- Q1 [BLOCKING] Is 0 a valid speed?", h)
        self.assertFalse((d / "jira-comment.txt").exists())
        self.assertFalse((d / ".data/history.jsonl").exists())
        self.assertEqual(report.run_summary(d)[1:3], ("analysis", "analysis only (2 ACs)"))
        self.assertIn("| analysis | analysis only (2 ACs) |", (self.proj / "qa-out/README.md").read_text())
        both = {**PLAN, "kind": "analysis", "cases": []}
        h = report.render_handoff(self.rundir("2026-11-23-plan-PROJ-1", plan=both))
        self.assertIn("analysis · 2026-11-23 · not planned yet · 3 ACs", h)
        self.assertIn("- PROJ-1: Speed limit form — 2 AC\n- PROJ-2: Incident list — 1 AC\n", h)

    def test_plan_questions_render(self):
        q = {**PLAN, "kind": "plan", "questions": ["Q1 [BLOCKING] Is 0 a valid speed?", "Q2 [LOW] Units?"]}
        h = report.render_handoff(self.rundir("2026-11-23-plan-PROJ-1", plan=q))
        self.assertIn("## Questions\n\n- Q1 [BLOCKING] Is 0 a valid speed?\n- Q2 [LOW] Units?", h)
        d = self.rundir(plan={**q, "kind": "ticket"}, runs=[("form", RUN_FORM)])
        # a run's follow-up on plan Q1 read as a second, unnumbered Q1 in one flat list: two labelled lists
        h = report.render_handoff(d)
        # the run asks the plan's Q1 in its own words: one item, not a second, unnumbered one (found live)
        self.assertIn("Answer: Q1 [BLOCKING] Is 0 a valid speed? _(from test plan, /form)_", h)
        self.assertNotIn("Answer: Is 0 a valid speed?", h)
        self.assertIn("Answer: Q2 [LOW] Units? _(from test plan)_", h)
        r = report.render_report(d)
        qs = section(r, "Questions for the Team")
        self.assertIn("#### Q1\n\n- **Question:** Is 0 a valid speed? (raised in test plan, /form)", qs)
        self.assertIn("#### Q2\n\n- **Question:** Units? (raised in test plan)\n- **Status:** Open (Low)", qs)
        self.assertIn("Heuristics: ✅ checked, no problem · ❌ problem found · ⛔ could not be checked", r)

    def test_odd_field_types_never_crash(self):
        t = [{"key": "PROJ-1", "summary": "A", "acs": [{"id": "AC-1", "text": "x"}]}]
        c = [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "title": "t", "route": "/f", "steps": ["a"]}]
        plans = [
            {"kind": "ticket", "tickets": t, "cases": c, "env": {"url": 5}},
            {"kind": "ticket", "tickets": t, "cases": c, "env": {"url": ["x"], "browser": {"a": 1}}},
            {"kind": "ticket", "tickets": [{"key": ["a"]}, {"key": 12}], "cases": [{"id": ["x"], "ticket": 12}]},
            {"kind": "plan", "created": 2026, "title": ["x"], "tickets": t, "cases": {"a": 1}, "questions": "q"},
            {"kind": ["x"], "tickets": "x", "cases": [{**c[0], "steps": "do | it\nnow", "ac": ["x"]}]},
            {
                "kind": "ticket",
                "tickets": t,
                "cases": [
                    {**c[0], "ticket": ["PROJ-1"]},
                    {**c[0], "ticket": {"k": 1}},
                    {**c[0], "id": "TC-2", "ticket": ["x"]},
                ],
            },
            {
                "kind": "ticket",
                "tickets": [{**t[0], "plan": {"scope": 5, "risks": {"a": 1}}, "acs": ["text only", 7]}],
                "cases": c,
                "env": {"feature_flags": [1, None], "initial_state": {"x": ["y"]}},
                "source_analysis": {"components": "x", "observations": [None, {"status": 3}], "execution_flow": 5},
                "regression_impact": [{"area": ["a"]}, "x"],
                "automation_opportunities": [{"layer": 1}, "x"],
                "may_change": 4,
            },
        ]  # TC-1 twice
        runs = [
            {"env": {"url": 7, "browser": 3}, "target": 5, "status": ["x"], "build": {"b": 1}},
            {"bugs": [{"ticket": ["x"], "title": {"a": 1}, "route": "/f", "hash": 5}]},
            {"cases": [{"id": ["x"], "status": "PASS"}, {"id": {"a": 1}, "status": 3}, {"id": "TC-1", "bug": 9}]},
            {"pages": [{"route": "/f", "coverage": [{"heuristic": 5, "result": ["x"]}]}], "notes": ["n"]},
            {"questions": [{"text": "q", "assumption": ["x"], "resolution_impact": {"a": 1}}], "changes": "x"},
        ]
        for i, plan in enumerate(plans):
            d = self.rundir(f"2026-11-23-fuzz{i}", plan=plan, runs=[(f"r{k}", r) for k, r in enumerate(runs)])
            code, out, err = cli("report", str(d), "--handoff")
            self.assertEqual((code, err), (0, ""), plan)
            self.assertTrue((d / "REPORT.md").read_text().startswith("# "), plan)
            self.assertNotIn(
                "Could not render", (d / "REPORT.md").read_text() + out, plan
            )  # rendered, not the fallback
            self.assertEqual(cli("plan-find", str(self.proj), "--run", str(d))[0], 0, plan)  # --resume/--retest state
        self.assertEqual((self.proj / "qa-out/README.md").read_text().count("| 2026-11-23 |"), len(plans))
        self.assertEqual(
            cli("plan-find", str(self.proj), "--keys", "PROJ-1")[0], 0
        )  # prep reads every folder like this
        con = core.connect()
        try:
            self.assertIn("| PROJ-1 |", inbox.inbox(con, self.proj, [{"key": "PROJ-1", "fields": {"summary": "s"}}]))
        finally:
            con.close()

    def test_odd_ac_ids_do_not_lose_the_report(self):
        plan = json.loads(json.dumps(PLAN))
        plan["tickets"][0]["acs"] = [{"id": ["AC-1"], "text": "a list for an id"}, {"id": 2, "text": "a number"}]
        plan["cases"][1]["ac"] = 2
        d = self.rundir(
            plan=plan,
            runs=[
                (
                    "form",
                    {
                        **RUN_FORM,
                        "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}],
                        "bugs": [],
                    },
                )
            ],
        )
        text = report.render_report(d)
        self.assertEqual(row(text, "PROJ-1 / 2")[1:4], ["a number", "TC-2", "Met"])
        self.assertEqual(
            row(text, "PROJ-1 / (no id)")[1:],
            ["a list for an id", "—", "Not Verified", "no id: no test case can cover it"],
        )
        self.assertIn("PROJ-1: 1 acceptance criterion with no id: no test case can cover it.", text)
        self.assertNotIn("2 has no test case", text)

    def test_wrong_typed_run_fields_are_named_not_hidden(self):
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "T-1", "acs": [{"id": "AC-1", "text": "a"}]}],
            "cases": [{"id": "TC-1", "ticket": "T-1", "ac": "AC-1", "title": "x", "route": "/f"}],
        }
        d = self.rundir("2026-11-23-types", plan=plan, runs=[("f", {"cases": "TC-1 PASS", "questions": "why?"})])
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertIn("### Problems Reading This Folder", section(r, "Coverage and Limitations"))
        self.assertIn("`cases` should be a list", r)
        self.assertIn("## Problems reading this folder", report.render_handoff(d))

    def test_one_broken_folder_does_not_break_the_index(self):
        good = self.rundir("2026-11-23-good", plan=PLAN)
        bad = self.rundir("2026-11-22-bad", plan=PLAN)
        real = report.run_summary
        with (
            mock.patch.object(
                report,
                "run_summary",
                lambda p: (_ for _ in ()).throw(TypeError("x")) if p.name == bad.name else real(p),
            ),
            mock.patch.object(report, "render_report_bundle", side_effect=TypeError("boom")),
        ):
            code, out, _ = cli("report", str(good), "--handoff")
            self.assertEqual(code, 0)
        self.assertIn("Could not render this report: TypeError: boom", (good / "REPORT.md").read_text())
        self.assertIn("Could not render this report: TypeError: boom", out)  # the handoff says it too
        log = [json.loads(x) for x in (self.proj / "qa-out/plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(
            [(r["kind"], r["run"], r["error_type"], r["detail"]) for r in log],
            [("report_error", good.name, "TypeError", "boom")],
        )
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn(
            "| 2026-11-22 | [2026-11-22-bad](2026-11-22-bad/REPORT.md) | ? | unreadable (TypeError) | ? |", idx
        )
        self.assertIn("2026-11-23-good", idx)

    def test_a_history_line_that_could_not_be_written_is_logged(self):
        d = self.rundir("2026-11-23-good", plan=PLAN, runs=[("form", RUN_FORM)])
        (d / ".data/history.jsonl").mkdir()  # a folder where the history file goes
        self.assertEqual(cli("report", str(d))[0], 0)
        log = [json.loads(x) for x in (self.proj / "qa-out/plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(
            [(r["kind"], r["run"], r["error_type"]) for r in log], [("history_error", d.name, "IsADirectoryError")]
        )

    def test_a_ticket_folder_whose_plan_cant_be_read_is_blocked_in_the_index_as_in_the_inbox(self):
        """The inbox and trace read it as BLOCKED (no verdict can be made); the index said the run's own status."""
        run = {**RUN_FORM, "cases": [{"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}]}
        d = self.rundir("PROJ-1", plan=PLAN, runs=[("form", run)])
        row_of = lambda: next(x for x in report.render_index(self.proj / "qa-out").splitlines() if "PROJ-1" in x)
        self.assertIn("PROJ-1 ❌ FAIL", row_of())  # control: the plan is readable
        (d / ".data/plan.json").write_text('{"kind": "ticket", "tickets": [')
        self.assertIn("PROJ-1 ⛔ BLOCKED", row_of())
        self.assertNotIn("COMPLETED", row_of())

    def test_a_ticket_folder_named_by_its_title_is_its_tickets_in_the_index(self):
        """qa-out/<KEY>-<slug>/ is read as the ticket's folder, like qa-out/<KEY>/: a plan that can't be read is that
        ticket's BLOCKED, and its row links the folder by its name."""
        run = {**RUN_FORM, "cases": [{"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}]}
        d = self.rundir("PROJ-1-speed-limit-form", plan=PLAN1, runs=[("form", run)])
        row_of = lambda: next(x for x in report.render_index(self.proj / "qa-out").splitlines() if "PROJ-1" in x)
        self.assertIn("[PROJ-1 — Speed limit form](PROJ-1-speed-limit-form/REPORT.md)", row_of())
        (d / ".data/plan.json").write_text("[]")
        self.assertIn("PROJ-1 ⛔ BLOCKED", row_of())
        self.assertIn("(PROJ-1-speed-limit-form/REPORT.md)", row_of())

    def test_index_newest_first(self):
        a = self.rundir("2026-11-20-PROJ-1", plan=PLAN, runs=[("form", RUN_FORM)])
        b = self.rundir("2026-11-23-plan-PROJ-9", plan={**PLAN, "kind": "plan"})
        self.rundir("old-layout-slug")  # no REPORT.md, no plan: not listed
        (self.proj / "qa-out/form").mkdir()
        (self.proj / "qa-out/form/run.json").write_text("{}")
        report.write_report(a)
        report.write_report(b)
        idx = (self.proj / "qa-out/README.md").read_text()
        rows = [ln for ln in idx.splitlines() if ln.startswith("| 2026")]
        self.assertEqual(
            rows,
            [
                "| 2026-11-23 | [2026-11-23-plan-PROJ-9](2026-11-23-plan-PROJ-9/REPORT.md) | plan | plan only (4 cases) | 0 |",
                "| 2026-11-20 | [2026-11-20-PROJ-1](2026-11-20-PROJ-1/REPORT.md) | ticket | "
                "PROJ-1 ❌ FAIL, PROJ-2 ⛔ BLOCKED | 1 |",
            ],
        )
        self.assertNotIn("old-layout", idx)

    def test_two_bugs_sharing_a_bug_id_are_both_kept_and_named(self):
        """Two page explorers that both wrote BUG-1: neither bug may vanish from the report."""
        b1 = {
            "route": "/form",
            "title": "Speed accepts 131",
            "draft_path": "bugs/BUG-1.md",
            "severity": "LOW",
            "classification": "SUSPECTED",
        }
        b2 = {
            "route": "/list",
            "title": "List sorts wrong",
            "draft_path": "bugs/BUG-1.md",
            "severity": "LOW",
            "classification": "SUSPECTED",
        }
        d = self.rundir(
            "2026-11-23-PROJ-1",
            plan=PLAN1_ANSWERED,
            runs=[
                ("form", {**RUN1, "bugs": [b1]}),
                ("list", {**RUN1, "target": "/list", "cases": [], "bugs": [b2]}),
                ("form-2", {**RUN1, "cases": [], "bugs": [b1]}),
            ],
        )  # the same bug listed again: once
        h = report.render_handoff(d)
        listed = h.split("\n## Bugs\n")[1].split("\n## ")[0]
        self.assertEqual((listed.count("Speed accepts 131"), listed.count("List sorts wrong")), (1, 1))
        self.assertEqual(listed.count("### BUG-1 "), 2)
        self.assertIn("BUG-1 is also the id of another bug", h.split("## Problems reading this folder")[1])
        findings = section(report.render_report(d), "Findings")
        self.assertIn("### BUG-1 — Speed accepts 131\n", findings)  # the same draft number: named above
        self.assertIn("### BUG-1 — List sorts wrong\n", findings)

    def test_ac_ids_match_whatever_their_case_and_unknown_ones_are_named(self):
        plan = {
            **PLAN1_ANSWERED,
            "cases": [{**PLAN1["cases"][0], "ac": "ac-1"}, {**PLAN1["cases"][1], "ac": " AC-2 , AC-9"}],
        }
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)])
        r = report.render_report(d)
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Passed"])
        self.assertNotIn("not covered", r)
        self.assertEqual(row(section(r, "Results"), "TC-2")[1], "[AC-2, AC-9] Reject 131")
        self.assertIn("TC-2 names AC-9, which PROJ-1 doesn't have", section(r, "Coverage and Limitations"))
        h = report.render_handoff(d)
        self.assertIn("\n\n✅ PASS · ", h)
        self.assertIn("TC-2 names AC-9, which PROJ-1 doesn't have", h.split("## Problems reading this folder")[1])
        self.assertEqual(h.count("TC-2 names AC-9"), 1)  # the plan lint says it too: the handoff, once

    def test_the_steps_fold_names_each_cases_page_and_priority(self):
        plan = {
            **PLAN1,
            "cases": [{**PLAN1["cases"][0], "route": "/a"}, {**PLAN1["cases"][1], "route": "/b", "priority": None}],
        }
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)]))
        res = section(r, "Results")
        self.assertIn(
            "\n**TC-1** — Save 130 · Page: /a · Priority: P1\n\n1. Open form\n2. Type 130\n\nExpected: Saved\n", res
        )
        self.assertIn("\n**TC-2** — Reject 131 · Page: /b\n", res)
        self.assertIn("<details><summary>Acceptance Criteria and Test Steps</summary>", res)  # closed after a run

    def test_the_steps_fold_renders_optional_prerequisites_and_rationale(self):
        plan = {
            **PLAN1,
            "cases": [
                {
                    **PLAN1["cases"][0],
                    "route": "/a",
                    "prerequisites": "Admin role",
                    "rationale": "Shared dropdown labels feed /reports filter",
                },
                {
                    **PLAN1["cases"][1],
                    "route": "/b",
                    "prerequisites": ["Role: editor", "Zone qa-sdet-1 exists"],
                },
                {
                    "id": "TC-3",
                    "ticket": "PROJ-1",
                    "title": "Plain check",
                    "route": "/c",
                    "steps": ["Open"],
                    "expected": "OK",
                },
            ],
        }
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)]))
        res = section(r, "Results")
        self.assertIn(
            "\n**TC-1** — Save 130 · Page: /a · Priority: P1\n\n"
            "Prerequisites: Admin role\n\n"
            "Rationale: Shared dropdown labels feed /reports filter\n\n"
            "1. Open form\n2. Type 130\n\nExpected: Saved\n",
            res,
        )
        self.assertIn(
            "\n**TC-2** — Reject 131 · Page: /b · Priority: P1\n\n"
            "Prerequisites: Role: editor; Zone qa-sdet-1 exists\n\n"
            "1. Type 131\n\nExpected: Error shown\n",
            res,
        )
        self.assertIn("\n**TC-3** — Plain check · Page: /c\n\n1. Open\n\nExpected: OK\n", res)

    def test_the_environment_comes_from_the_runs(self):
        plan = {"kind": "ticket", "env": {"url": "https://qa", "browser": "chrome"}}
        runs = [("run-form.json", {"env": {"url": "https://qa/form", "browser": "firefox"}})]
        self.assertEqual(report_sections._env_parts(plan, runs), ("https://qa", "firefox"))
        self.assertEqual(report_sections._env_parts(plan, []), ("https://qa", "chrome"))
        self.assertEqual(report_sections._env_parts({}, []), ("", ""))

    def test_header_says_what_the_runs_ran_as(self):  # a tenant or role changes what a page shows
        runs = [
            ("run-a.json", {"env": {"url": "https://qa/a", "browser": "chrome", "context": "site North; role editor"}}),
            ("run-b.json", {"env": {"url": "https://qa/b", "browser": "chrome", "context": "site North; role editor"}}),
            (
                "run-c.json",
                {"env": {"url": "https://qa/c", "browser": "chrome", "context": "site South;\nrole viewer"}},
            ),
        ]
        self.assertEqual(report_blocks.ran_as(runs), "as site North; role editor / site South; role viewer")
        self.assertEqual(report_blocks.ran_as(runs[:0]), "")
        # found live: three explorers on one tenant and role made a 300-character line: what they share is said once
        ctx = lambda *said: [(f"run-{i}.json", {"env": {"context": c}}) for i, c in enumerate(said)]
        self.assertEqual(
            report_blocks.ran_as(
                ctx(
                    "site North; role editor; fresh start",
                    "Site north;  role editor; filter Mixed applied",
                    "site North; role editor",
                )
            ),
            "as site North; role editor (fresh start / filter Mixed applied)",
        )
        self.assertEqual(
            report_blocks.ran_as(ctx("site North; role editor", "role editor; site North")),
            "as site North; role editor",
        )
        self.assertEqual(
            report_blocks.ran_as(ctx("site North", "site North; role editor")), "as site North (role editor)"
        )
        d = self.rundir("2026-11-23-T", plan=PLAN1, runs=[(n[4:-5], {**RUN1, **r}) for n, r in runs])
        r = report.render_report(d)
        env = next(x for x in r.splitlines() if x.startswith("| Environment |"))
        self.assertEqual(
            env,
            "| Environment | https://qa.example · browser chrome · as site North; role editor / site South; role viewer |",
        )
        self.assertEqual(row(r, "User Role")[1], "site North; role editor / site South; role viewer")
        self.assertIn(" · as site North; role editor / site South; role viewer\n", report.render_handoff(d))

    def test_the_index_lists_tickets_and_plans_only(self):
        """qa-out holds tickets and plans: an explore folder an older version left there drops out of README.md, and an
        explore run's report, in the project's home, writes no index at all."""
        from qa_sdet import ops

        ticket = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        old = self.rundir("2026-11-20-explore-form", plan={"kind": "explore", "title": "/form"}, runs=[("f", RUN_FORM)])
        report.write_report(old)
        report.write_report(ticket)
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn("[PROJ-1 — Speed limit form](PROJ-1/REPORT.md)", idx)
        self.assertNotIn("explore", idx)
        (self.proj / "qa-out/README.md").unlink()
        explore = ops.make_rundir(self.proj, "explore-form")
        (explore / ".data/plan.json").write_text(json.dumps({"kind": "explore", "title": "/form"}))
        (explore / ".data/run-f.json").write_text(json.dumps({**RUN_FORM, "mode": "explore", "cases": []}))
        self.assertEqual(cli("report", str(explore)), (0, f"{explore / 'REPORT.md'}\n", ""))
        self.assertTrue((explore / "REPORT.md").is_file())
        self.assertFalse((self.proj / "qa-out/README.md").exists() or (self.home / "runs/README.md").exists())
        self.assertEqual(cli("report", str(self.home))[0], 2)  # the home is no run folder

    def test_index_write_waits_for_another_report(self):

        d = self.rundir(plan=PLAN, runs=[("x", {"target": "/x"})])  # a ticket's: the index lists it
        fd = os.open(d.parent, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)  # another report is writing the index
        th = threading.Thread(target=report.write_report, args=(d,))
        th.start()
        th.join(0.5)
        self.assertTrue(th.is_alive())
        self.assertFalse((d.parent / "README.md").exists())
        os.close(fd)
        th.join(5)
        self.assertIn(d.name, (d.parent / "README.md").read_text())


class Layout(Rendering):
    """What the report and the handoff say: the outcome, what needs action, questions, not-tested groups, case images."""

    def test_verdict_block_action_and_draft_for_a_pass(self):
        d, _ = self.render_run([("form", RUN1)], plan=PLAN1_ANSWERED)
        (d / "evidence/TC-1.png").write_bytes(b"png")
        (d / "evidence/TC-2.png").write_bytes(b"png")
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Passed"])
        self.assertIn("| Outcome | Passed |\n| Confidence | High |\n| Recommended Disposition | Close |\n", r)
        self.assertIn("Outcome: **Passed** (2/2 test cases passed) — all 2 cases passed.", r)
        self.assertNotIn("What to do", r)
        h = self.handoff(d)
        self.assertIn(
            "\n\n✅ PASS · build 1.42 · 2026-11-23 · 2 of 2 cases passed · no bugs\n\nall 2 cases passed\n\n", h
        )
        self.assertIn("1. Post the Jira comment: [jira-comment.txt](jira-comment.txt) — run the block below.\n", h)
        self.assertNotIn("| Ticket", h)  # one ticket: no table
        self.assertEqual(
            (d / "jira-comment.txt").read_text(),
            "**QA Status:** Passed (2/2)\n\n"
            "**Build/Version:** 1.42 (Release-A-3.5.0, Release-B-3.5.0)\n\n"
            "### Test Results\n\n"
            "- **TC-1** `[PASS]` — Save 130. Saved.\n"
            "- **TC-2** `[PASS]` — Reject 131. Error shown.\n\n"
            "### Additional Notes\n\n"
            "- **Fixed:** Speed no longer accepts 131.\n",
        )
        self.assertEqual(row(r, "Build / Version"), ["Build / Version", "1.42 (Release-A-3.5.0, Release-B-3.5.0)"])

    def test_lists_are_tight_with_a_blank_line_only_below_a_fence_or_a_fold(self):
        """A multi-line item put a blank line between every item: What to do read as a loose list. A fence or a fold
        still needs one below it (a fold's HTML runs on to the next blank line and would swallow the next item)."""
        fence = "Post it:\n\n```sh\ncmd\n```"
        folded = "- **TC-1.** Saved\n\n  <details><summary>Steps</summary>\n\n  1. Open\n\n  </details>"
        self.assertEqual(
            report_blocks.numbered(["File it", "Check it:\nwhy", "Answer"]),
            "1. File it\n2. Check it:\n   why\n3. Answer",
        )
        self.assertEqual(
            report_blocks.numbered(["a", fence, "b", fence]),
            "1. a\n2. Post it:\n\n   ```sh\n   cmd\n   ```\n\n3. b\n4. Post it:\n\n   ```sh\n   cmd\n   ```",
        )  # nothing below the last item: the report's join puts the blank line there
        self.assertEqual(report_blocks.bullets([folded, "- b"]), folded + "\n\n- b")
        self.assertEqual(report_blocks.bullets(["- a\n  more", "- b"]), "- a\n  more\n- b")
        inline = ["- ```x``` inline", "- a\n  shown as </details>", "- b"]  # a fence or fold's mark inside a line
        self.assertEqual(report_blocks.bullets(inline), "\n".join(inline))
        self.assertEqual((report_blocks.bullets([]), report_blocks.numbered(["only"])), ("", "1. only"))

    def test_a_post_item_says_where_its_command_is(self):
        self.assertEqual(
            report_blocks.post_item("PROJ-1", "jira-comment.txt", [], False),
            "Post the Jira comment: [jira-comment.txt](jira-comment.txt) — run the block below.",
        )
        self.assertEqual(
            report_blocks.post_item("PROJ-2", "c.txt", ["TC-3 has no evidence image: take it or say why."], True),
            "Post the Jira comment for PROJ-2: [c.txt](c.txt) — run its line in the block below after these checks:\n"
            "- TC-3 has no evidence image: take it or say why.",
        )

    def test_a_bug_with_nothing_to_list_is_its_heading_alone(self):
        bare = {"title": "bare", "severity": "LOW", "classification": "SUSPECTED", "ticket": "PROJ-1"}
        run = {**RUN1, "target": "the form", "bugs": [bare]}  # a target that is no path: no page for its bugs
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        self.assertTrue(
            self.handoff(d).endswith("\n\n## Bugs\n\n### bare (LOW, SUSPECTED)\n")
        )  # no empty list or block
        self.assertIn("### bare\n\n- **Classification:** Suspected defect\n", r)  # no draft: its title alone
        self.assertIn("- **Confidence:** Low\n", section(r, "Findings"))
        self.assertIn("- **Evidence:** None attached\n", r)

    def test_history_table_reads_odd_lines_and_leaves_out_this_runs_line_alone(self):
        d = self.rundir("PROJ-1")
        lines = [
            {"date": "2026-11-20", "build": "1.40", "ticket": "PROJ-1", "verdict": "ODD", "cases": [1], "bugs": 0},
            {"date": "2026-11-21", "build": "1.41", "ticket": "PROJ-1", "verdict": "PASS", "cases": {"fail": 1}},
        ]
        (d / ".data/history.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
        self.assertEqual(
            report_blocks.history_table(d, "PROJ-1", ("2026-11-21", "1.41")).splitlines()[2:],
            [  # newest first, past a line it can't read; no counts: 0
                "| 2026-11-21 | 1.41 | ✅ PASS | 0 passed, 1 failed, 0 other |  |",
                "| 2026-11-20 | 1.40 | ODD | 0 passed, 0 failed, 0 other | 0 |",
            ],
        )
        self.assertEqual(report_blocks.history_table(d, "PROJ-2", None), "")  # no line of its own
        (d / ".data/history.jsonl").write_text(json.dumps(lines[1]) + "\n")
        self.assertEqual(report_blocks.history_table(d, "PROJ-1", ("2026-11-21", "1.41")), "")  # this run's alone
        self.assertIn("| 2026-11-21 | 1.41 |", report_blocks.history_table(d, "PROJ-1", ("2026-11-21", "1.42")))

    def test_action_block_lists_failures_and_open_questions(self):
        runs = [
            (
                "form",
                {
                    **RUN1,
                    "cases": [
                        {"id": "TC-1", "status": "PASS"},
                        {"id": "TC-2", "status": "FAIL", "actual": "131 saved"},
                    ],
                },
            )
        ]
        d, r = self.render_run(runs)
        h = self.handoff(d)
        todo = h.split("## What to do\n\n")[1].split("\n## ")[0]
        self.assertIn("1. Answer: Q1 [BLOCKING] Is 0 a valid speed? _(from test plan)_\n", todo)
        self.assertIn("\n\nTC-2 failed (AC-2)\n\n", h)  # the failure: named once under the status line
        self.assertEqual(r.count("131 saved"), 1)  # what it saw: once, in its Results row
        self.assertEqual(
            row(section(r, "Results"), "TC-2"),
            ["TC-2", "[AC-2] Reject 131", "AC-2", "Error shown", "131 saved", "FAIL", "—"],
        )
        self.assertIn("| High | Answer Q1: Is 0 a valid speed? |", r)

    def test_same_question_on_two_pages_is_one_line_and_resolved_ones_are_a_living_record(self):
        a = {**RUN1, "target": "/a", "cases": [], "questions": ["Is the limit inclusive?"] + RUN1["questions"]}
        b = {**RUN1, "target": "/b", "cases": [], "questions": ["is the limit  inclusive?"]}
        d, r = self.render_run([("a", a), ("b", b)], plan={**PLAN1, "questions": []})
        qs = section(r, "Questions for the Team")
        self.assertEqual(qs.lower().count("is the limit inclusive?"), 1)  # merged, case and spaces ignored
        self.assertIn("(raised in /a, /b)", qs)
        self.assertIn(
            "- **Question:** Units? (raised in /a)\n- **Status:** Resolved\n"
            "- **Current Assumption:** None — pending team clarification\n"
            "- **Resolution:** km/h, as the label says.\n",
            qs,
        )
        self.assertLess(qs.index("inclusive"), qs.index("Units?"))  # open first, the resolved after them
        self.assertIn("_(from /a, /b)_", self.handoff(d))
        self.assertNotIn("Units?", self.handoff(d))  # answered: nothing to do

    def test_a_plan_question_an_explorer_restates_is_listed_once(self):
        """Found live: What to do listed the plan's Q1, then the explorer's restatement of it, as two items."""
        plan = {
            **PLAN1,
            "questions": ["Q1 [BLOCKING] Is 130 itself allowed?", "Q2 [HIGH] If Q1 says yes: is 130.5 rounded?"],
        }
        qs = [
            "Is 130 itself allowed?",
            "See Q1: the page accepts 130. Is that right?",
            "q1 [blocking]: is 130 itself allowed",
        ]
        cases = [
            {"id": "TC-1", "status": "QUESTION", "notes": "see Q1"},
            {"id": "TC-2", "status": "PASS", "actual": "x"},
        ]
        d, r = self.render_run([("form", {**RUN1, "cases": cases, "questions": qs})], plan=plan)
        sec = self.handoff(d).split("## What to do")[1].split("\n## ")[0]
        self.assertEqual(sec.count("Answer"), 2, sec)  # Q1 once, and Q2, which only mentions Q1: a question of its own
        self.assertIn("1. Answer: Q1 [BLOCKING] Is 130 itself allowed? _(from test plan, /form)_\n", sec)
        self.assertIn("2. Answer: Q2 [HIGH] If Q1 says yes: is 130.5 rounded?", sec)
        self.assertEqual(re.findall(r"(?m)^#### (Q\d+)", section(r, "Questions for the Team")), ["Q1", "Q2"])
        other = [{"id": "TC-1", "status": "QUESTION", "notes": "see Q7"}, cases[1]]  # no open question is Q7
        d, r = self.render_run([("form", {**RUN1, "cases": other, "questions": []})], plan=plan)
        self.assertIn("Answer the question TC-1 raised: see Results.", self.handoff(d))
        self.assertIn(  # in the report too: a question of its own, the case's
            "### Q3\n\n- **Question:** TC-1 Save 130 is inconclusive: see Q7\n- **Status:** Open (Inconclusive test case)",
            section(r, "Questions for the Team"),
        )

    def test_the_results_are_one_table_each_case_once(self):
        """Laptop feedback: an AC with many cases read as one wall of text. The results are one table now, each case
        once in id order (TC-2 before TC-10), what it saw whole, and an image only for a failure."""
        plan = {
            **PLAN1,
            "cases": [
                {"id": f"TC-{n}", "ticket": "PROJ-1", "ac": "AC-1", "title": f"t{n}", "route": "/form"}
                for n in (1, 2, 3, 4, 10)
            ],
        }
        said = {
            1: ("PASS", "ok"),
            2: ("FAIL", "131 saved"),
            3: ("BLOCKED", "no zone"),
            4: ("PASS", ""),
            10: ("FAIL", ""),
        }
        run = {**RUN1, "cases": [{"id": f"TC-{n}", "status": s, "actual": a} for n, (s, a) in said.items()]}
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", run)])
        (d / "evidence/TC-2.png").write_bytes(b"png")
        r = report.render_report(d)
        res = section(r, "Results")
        self.assertEqual(re.findall(r"(?m)^\| (TC-\d+) \|", res), ["TC-1", "TC-2", "TC-3", "TC-4", "TC-10"])
        self.assertEqual(row(res, "TC-2")[4:], ["131 saved", "FAIL", "[screenshot](evidence/TC-2.png)"])
        self.assertEqual(row(res, "TC-3")[4:], ["no zone", "BLOCKED", "—"])
        self.assertEqual(row(res, "TC-10")[4:], ["—", "FAIL", "—"])
        self.assertEqual(
            [row(res, s)[1] for s in ("Passed", "Failed", "Blocked", "Not Executed", "Total")],
            ["2", "2", "1", "0", "5"],
        )
        self.assertNotIn("| Inconclusive |", res)  # only when a case is
        self.assertEqual(row(r, "AC-1")[2:4], ["TC-1, TC-2, TC-3, TC-4, TC-10", "Not Met"])

    def test_case_images_link_for_pass_and_fail_multi_screenshot_and_evidence_error(self):
        """PASS and FAIL cases link every non-empty screenshot (single or multi-slug), render evidence_error clearly,
        and keep .data/raw/* hidden from REPORT.md and handoff while surfacing secondary BUG-<n>-*.png images."""
        import report_invariants

        from qa_sdet import results

        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        r = report.render_report(d)
        self.assertEqual(row(r, "TC-1")[-1], "—")
        self.assertEqual(row(r, "TC-2")[-1], "—")
        self.assertIn("- TC-1 has no evidence image.\n", section(r, "Coverage and Limitations"))
        self.assertIn("- TC-2 has no evidence image.\n", section(r, "Coverage and Limitations"))
        h = report.render_handoff(d)
        self.assertIn("   - TC-1 has no evidence image: take it or say why.\n", h)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", h)

        # Multi-screenshot PASS case + single-screenshot FAIL case + secondary BUG screenshot + private .data/raw/
        (d / "evidence" / "TC-1-open.png").write_bytes(b"png")
        (d / "evidence" / "TC-1-saved.png").write_bytes(b"png")
        (d / "evidence" / "TC-2.png").write_bytes(b"png")
        (d / "evidence" / "BUG-1.png").write_bytes(b"png")
        (d / "evidence" / "BUG-1-after.png").write_bytes(b"png")
        (d / "evidence" / "BUG-1-console.png").write_bytes(b"png")
        (d / ".data" / "raw").mkdir(parents=True, exist_ok=True)
        (d / ".data" / "raw" / "BUG-1.png").write_bytes(b"raw")
        (d / ".data" / "raw" / "TC-1-open.png").write_bytes(b"raw")
        (d / "bugs" / "BUG-1.md").write_text(NOTES_DRAFT)
        run_multi = {
            **RUN1_FAIL,
            "cases": [
                {**RUN1_FAIL["cases"][0], "evidence": ["evidence/TC-1-open.png", "evidence/TC-1-saved.png"]},
                {**RUN1_FAIL["cases"][1], "evidence": ["evidence/TC-2.png"], "bug": "BUG-1"},
            ],
            "bugs": [
                {
                    "draft_path": "bugs/BUG-1.md",
                    "route": "/form",
                    "title": "Speed accepts 131",
                    "severity": "HIGH",
                    "classification": "CONFIRMED",
                    "ticket": "PROJ-1",
                }
            ],
        }
        (d / ".data" / "run-form.json").write_text(json.dumps(run_multi))
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        h = report.render_handoff(d)
        self.assertEqual(
            row(r, "TC-1")[-1],
            "[screenshot (open)](evidence/TC-1-open.png), [screenshot (saved)](evidence/TC-1-saved.png)",
        )
        self.assertEqual(row(r, "TC-2")[-1], "[screenshot](evidence/TC-2.png), BUG-1")
        ev = section(r, "Supporting Evidence")
        self.assertEqual(
            row(ev, "Screenshot for TC-1 (open)"),
            ["Screenshot for TC-1 (open)", "[evidence/TC-1-open.png](evidence/TC-1-open.png)"],
        )
        self.assertEqual(
            row(ev, "Screenshot for TC-1 (saved)"),
            ["Screenshot for TC-1 (saved)", "[evidence/TC-1-saved.png](evidence/TC-1-saved.png)"],
        )
        self.assertEqual(
            row(ev, "Failure screenshot for TC-2"),
            ["Failure screenshot for TC-2", "[evidence/TC-2.png](evidence/TC-2.png)"],
        )
        self.assertIn("Additional screenshot (after) for BUG-1", ev)
        self.assertIn("[additional screenshot (after)](evidence/BUG-1-after.png)", section(r, "Findings"))
        self.assertIn("evidence/BUG-1-after.png", section(r, "Findings"))
        self.assertIn("[image (after)](evidence/BUG-1-after.png)", h)
        self.assertIn("evidence/BUG-1-after.png", h.split("- File it:")[1])
        self.assertNotIn(".data/raw", r + h)
        self.assertNotIn("![", r)
        self.assertNotIn("has no evidence image", r + h)
        rep = report._gather(d, core.config(), results.load_run(d))
        self.assertEqual(report_invariants.issues(rep, r, rep.drafts), [])

        # annotated=False surfaces as "(not highlighted)"; evidence_error renders cleanly without triggering gaps
        nohl = {
            **RUN1_FAIL,
            "cases": [
                {**RUN1_FAIL["cases"][0], "evidence_error": "canvas blank in headless mode"},
                {**RUN1_FAIL["cases"][1], "annotated": False},
            ],
        }
        d2 = self.rundir("2026-11-23-PROJ-1-nohl", plan=PLAN1, runs=[("form", nohl)])
        (d2 / "evidence" / "TC-2.png").write_bytes(b"png")
        r2, h2 = report.render_report(d2), report.render_handoff(d2)
        self.assertEqual(row(r2, "TC-1")[-1], "evidence capture failed: canvas blank in headless mode")
        self.assertIn("| [screenshot](evidence/TC-2.png) (not highlighted) |", r2)
        self.assertNotIn("has no evidence image", r2 + h2)

        # Per-screenshot evidence_annotated marks only the plain image; disk-discovered plain PNGs are also flagged
        import base64

        from qa_sdet import evidence

        plain_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        mixed = {
            **RUN1,
            "cases": [
                {
                    **RUN1["cases"][0],
                    "evidence": ["evidence/TC-1-a.png", "evidence/TC-1-b.png"],
                    "evidence_annotated": {"evidence/TC-1-a.png": True, "evidence/TC-1-b.png": False},
                },
                RUN1["cases"][1],
            ],
        }
        d3 = self.rundir("2026-11-23-PROJ-1-mixed", plan=PLAN1, runs=[("form", mixed)])
        (d3 / "evidence" / "TC-1-a.png").write_bytes(plain_bytes)
        evidence.stamp_png_annotated(d3 / "evidence" / "TC-1-a.png")
        (d3 / "evidence" / "TC-1-b.png").write_bytes(plain_bytes)
        (d3 / "evidence" / "TC-2.png").write_bytes(plain_bytes)  # disk-discovered plain PNG, no flag on case
        r3 = report.render_report(d3)
        self.assertIn(
            "[screenshot (a)](evidence/TC-1-a.png), [screenshot (b)](evidence/TC-1-b.png) (not highlighted)", r3
        )
        self.assertNotIn("TC-1-a.png) (not highlighted)", r3)
        self.assertIn("[screenshot](evidence/TC-2.png) (not highlighted)", r3)

    def test_mistagged_bug_table_matches_verdict_ticket(self):
        runs = [
            (
                "form",
                {
                    **RUN1,
                    "bugs": [
                        {
                            "route": "/form",
                            "title": "Broken",
                            "severity": "HIGH",
                            "classification": "CONFIRMED",
                            "ticket": "none",
                        }
                    ],
                },
            )
        ]
        d, r = self.render_run(runs)
        h = self.handoff(d)
        self.assertIn(
            "\n\n⚠️ PASS WITH NOTES · build 1.42 · 2026-11-23 · 2 of 2 cases passed · 1 bug\n\n"
            "Q1 open blocking question; Broken HIGH found on its page, not by its cases\n\n",
            h,
        )
        self.assertIn("### Broken (HIGH, CONFIRMED)\n\n- Page /form\n", h)  # PROJ-1's bug, as the verdict counts it
        self.assertNotIn("none", h.split("## Bugs")[1])
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Inconclusive"])  # the open blocking question
        self.assertIn("- **Description:** Broken (on /form).\n", r)

    def test_a_folder_named_like_a_case_image_is_not_one(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        (d / "evidence" / "TC-2.png").mkdir(parents=True)
        r = report.render_report(d)
        self.assertNotIn("evidence/TC-2.png", r)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", report.render_handoff(d))

    def test_an_empty_case_image_is_no_image(self):  # an interrupted screenshot
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        (d / "evidence" / "TC-1.png").write_bytes(b"")
        (d / "evidence" / "TC-2.png").write_bytes(b"")
        r, h = report.render_report(d), report.render_handoff(d)
        self.assertIn("   - TC-1 has no evidence image: take it or say why.\n", h)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", h)
        self.assertNotIn("evidence/TC-1.png", r)
        self.assertNotIn("evidence/TC-2.png", r)
        self.assertNotIn("No screenshot", r + h)

    def test_the_steps_fold_is_closed_except_in_an_analysis(self):  # it lists every case: the table is what's read
        _, r = self.render_run(
            [("form", {**RUN1, "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "FAIL"}]})]
        )
        self.assertIn("<details><summary>Acceptance Criteria and Test Steps</summary>", r)
        self.assertNotIn("<details open>", r)

    def test_open_beats_resolved_and_blocking_comes_first(self):
        a = {
            **RUN1,
            "target": "/a",
            "cases": [],
            "questions": [{"text": "Same?", "status": "resolved", "answer": "x"}, "[HIGH] B?", "C?"],
        }
        b = {**RUN1, "target": "/b", "cases": [], "questions": ["same?", "[BLOCKING] A?"]}
        d, r = self.render_run([("a", a), ("b", b)], plan={**PLAN1, "questions": []})
        qs = section(r, "Questions for the Team")
        self.assertNotIn("Resolved", qs)  # asked open on /b: still open
        self.assertEqual(re.findall(r"\*\*Status:\*\* (.+)", qs), ["Open (Blocking)", "Open (High)", "Open", "Open"])
        opened = self.handoff(d).split("## What to do", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(opened.count("Answer: "), 4)
        self.assertLess(opened.index("[BLOCKING] A?"), opened.index("[HIGH] B?"))
        self.assertLess(opened.index("[HIGH] B?"), opened.index("C?"))
        self.assertIn("Same?", opened)

    def test_plan_only_lists_a_resolved_question_once(self):  # once bare (looked open), once answered
        plan = {**PLAN1, "kind": "plan", "questions": [{"text": "Units?", "status": "resolved", "answer": "km/h"}]}
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan))
        self.assertEqual(r.count("Units?"), 1, r)
        self.assertIn("- **Resolution:** km/h\n", r)

    def test_bug_evidence_naming_a_folder_has_no_image(self):
        bugs = [
            {"title": t, "severity": "LOW", "classification": "CONFIRMED", "evidence": ev}
            for t, ev in (("b1", ".."), ("b2", "."), ("b3", "/"))
        ]
        d = self.rundir(
            "2026-11-24-r", runs=[("f", {"mode": "explore", "target": "/f", "status": "COMPLETED", "bugs": bugs})]
        )
        self.assertIn("### b1 (LOW, CONFIRMED)\n\n- Page /f\n", report.render_handoff(d))
        r = report.render_report(d)
        self.assertNotIn("(evidence/", r)
        self.assertIsNone(section(r, "Supporting Evidence"))

    def test_a_draft_no_run_file_lists_is_an_earlier_bug_in_the_history(
        self,
    ):  # --resume replaced the run that found it
        found = {
            **RUN1,
            "status": "INCOMPLETE",
            "bugs": [
                {
                    "route": "/form",
                    "title": "Save drops data",
                    "severity": "HIGH",
                    "classification": "CONFIRMED",
                    "ticket": "PROJ-1",
                    "draft_path": "bugs/BUG-1.md",
                }
            ],
        }
        d, _ = self.render_run([("form", found)], plan=PLAN1_ANSWERED)
        self.assertIn("\n\n❌ FAIL · ", self.handoff(d))
        (d / "bugs/BUG-1.md").write_text("# Save drops data on /form\n\nbody\n")
        (d / "bugs/BUG-3.md").write_text("# Named by a case\n")
        (d / "bugs/notes.md").write_text("# not a draft\n")
        (d / ".data/run-form.json").write_text(
            json.dumps({**found, "cases": [{**RUN1["cases"][0], "bug": "see BUG-3"}, RUN1["cases"][1]]})
        )
        report.write_report(d)
        self.assertNotIn("did not see", self.handoff(d))  # its bugs or a case name both: not repeated
        (d / "bugs/BUG-3.md").unlink()
        (d / "bugs/BUG-2.md").write_text("# Toast <b>overlaps</b> Save\n")
        (d / ".data/run-form.json").write_text(json.dumps(RUN1))  # the resumed explorer didn't see it again
        report.write_report(d)
        h = self.handoff(d)
        self.assertIn("\n\n✅ PASS · ", h)  # drafts alone never change a verdict
        self.assertIn(  # its history holds this run's line alone, which the status line says: no table
            "## History\n\nEarlier bugs this run did not see",
            h,
        )
        self.assertIn(
            "\n\nEarlier bugs this run did not see (no verdict counts them; file one if it still applies):\n\n"
            "- [BUG-1](bugs/BUG-1.md) Save drops data on /form\n- [BUG-2](bugs/BUG-2.md) Toast &lt;b>overlaps&lt;/b> Save\n",
            h,
        )
        self.assertNotIn("not a draft", h)
        self.assertNotIn("File the bug", h)  # no verdict counts them: in the history, not in What to do
        self.assertNotIn("Save drops data", (d / "REPORT.md").read_text())  # no finding of this run

    def test_test_data_left_in_the_app_is_something_to_act_on(self):  # it was only in the folded exploration notes
        run = {**RUN1, "notes": "Explored the form.\nLeft in the app: qa-sdet-zone-1 (delete refused: budget used up)"}
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        sec = self.handoff(d).split("## What to do")[1]
        self.assertIn(
            "1. Delete the test data left in the app on /form: qa-sdet-zone-1 (delete refused: budget used up)\n", sec
        )
        changes = section(r, "Test Data and Environment Changes")
        self.assertIn(
            "- qa-sdet-zone-1 (delete refused: budget used up) (on /form): left by this run, still to clean up\n",
            changes,
        )
        self.assertIn("| Medium | Delete the test data still in the app, seen on /form:", r)

    NOTHING = "# Explorer brief: /form\nmode: ticket\n\nMAY CHANGE: nothing (the user approved no change)\n\n## Card\n"
    APPROVED = (
        "mode: ticket\n\nMAY CHANGE (the user approved exactly these):\n- create zones named qa-sdet-…\n\n## Card\n"
    )
    WROTE = (
        "1. [POST] https://qa.example/api/zones => [201] Created\n"
        "2. [DELETE] https://qa.example/api/zones/7 => [204] No Content\n"
        "3. [POST] https://qa.example/graphql => [200] OK\n"
    )

    def changed(self, brief, log="", **run):
        """(REPORT.md, the handoff) of one run on /form with this brief, this saved request log and these run fields."""
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, **run})])
        (d / ".data/brief-form.md").write_text(brief)
        (d / ".data/requests-form.log").write_text(log)
        self.config(allowedHosts=["qa.example"])
        report.write_report(d)
        return (d / "REPORT.md").read_text(), self.handoff(d)

    def test_what_a_run_changed_in_the_app_is_said_at_the_top(self):
        """Found live: a shared record an explorer created and deleted was on line 261 of its report, in a not-tested
        line. What a run changed is under the handoff's status line (its own account, the calls its saved log shows,
        what it was approved to change), and in REPORT.md's Test Data and Environment Changes."""
        r, h = self.changed(self.NOTHING, self.WROTE, changes=["created zone qa-sdet-zone-1", "deleted it again"])
        top = h[: h.index("## What to do")]
        self.assertIn(
            "**Changes made in the app** on /form: created zone qa-sdet-zone-1; deleted it again. Calls that can "
            "change data, as the saved request log shows: POST /api/zones; DELETE /api/zones/:id; 1 GraphQL or RPC "
            "call nobody read. Approved for this run: nothing.\n",
            top,
        )
        sec = h[h.index("## What to do") :]
        self.assertIn(
            "1. Check what the run on /form changed in the app: it was approved to change nothing and lists: created "
            "zone qa-sdet-zone-1; deleted it again\n",
            sec,
        )
        changes = section(r, "Test Data and Environment Changes")
        self.assertIn("- created zone qa-sdet-zone-1 (on /form)\n- deleted it again (on /form)\n", changes)  # its words
        self.assertIn(
            "- Calls that can change data on /form, as the saved request log shows: POST /api/zones; DELETE "
            "/api/zones/:id; 1 GraphQL or RPC call nobody read.\n- Approved for the run on /form: nothing.",
            changes,
        )
        self.assertIn(
            "#### Unintended Side Effects\n\n- The run on /form was approved to change nothing and lists:", changes
        )
        self.assertIn("The run on /form was approved to change no app data", section(r, "Risks and Open Questions"))
        r, h = self.changed(self.NOTHING, self.WROTE)  # it lists nothing: the calls are what is known
        self.assertIn("**Changes made in the app** on /form: none listed. Calls that can change data,", h)
        self.assertIn(
            "Check what the run on /form changed in the app: it was approved to change nothing and sent 2 kinds of "
            "call that can change data (Changes made in the app, above)\n",
            h,
        )
        self.assertIn("No run recorded a change to the app's data.", section(r, "Test Data and Environment Changes"))
        # found by audit: a GraphQL call nobody read is counted (docs/GUIDE.md) also when it is the only call that can
        _, h = self.changed(self.NOTHING, "1. [POST] https://qa.example/graphql => [200] OK\n")
        self.assertIn(
            "**Changes made in the app** on /form: none listed. Calls that can change data, as the saved request log "
            "shows: 1 GraphQL or RPC call nobody read. Approved for this run: nothing.\n",
            h,
        )
        r, h = self.changed(self.APPROVED, self.WROTE, changes=["created zone qa-sdet-zone-1; deleted"])
        self.assertIn("Approved for this run: create zones named qa-sdet-….\n", h)
        self.assertNotIn("Check what the run", h)  # the reader compares the two lists
        self.assertNotIn("Unintended Side Effects", r)
        self.assertIn("- Approved for the run on /form: create zones named qa-sdet-….", r)

    def test_a_write_call_the_notes_name_read_only_changed_nothing(self):
        """Found by audit: a run approved to change nothing whose one write call was a search sent as POST got a What to
        do item, though its notes named the call read-only as run-json.md asks."""
        search = "1. [POST] https://qa.example/api/search?q=north => [200] OK\n"
        _, h = self.changed(self.NOTHING, search)
        self.assertIn("Calls that can change data, as the saved request log shows: POST /api/search.", h)  # control
        self.assertIn("Check what the run on /form changed in the app", h)
        r, h = self.changed(self.NOTHING, search, notes="Explored the list.\nRead-only: POST /api/search")
        self.assertNotIn("Changes made in the app", h)
        self.assertNotIn("Check what the run", h)
        self.assertIsNone(section(r, "Test Data and Environment Changes"))
        _, h = self.changed(self.NOTHING, self.WROTE + search.replace("1.", "4."), notes="Read-only: POST /api/search")
        self.assertIn(
            "Calls that can change data, as the saved request log shows: POST /api/zones; DELETE /api/zones/:id; 1 "
            "GraphQL or RPC call nobody read. Approved",
            h,
        )
        self.assertIn("approved to change nothing and sent 2 kinds of call that can change data", h)

    def test_a_run_that_changed_nothing_and_one_from_before_the_rule_say_nothing(self):
        quiet = (
            "1. [GET] https://qa.example/api/zones => [200] OK\n2. [POST] https://qa.example/api/zones => [400] Bad\n"
        )
        r, h = self.changed(self.NOTHING, quiet)
        self.assertNotIn("Changes made in the app", h)
        self.assertIsNone(section(r, "Test Data and Environment Changes"))
        r, h = self.changed(
            "# Explorer brief: /form\nmode: ticket\n\n## Card\n", self.WROTE, changes=["created a zone"]
        )
        self.assertNotIn("Changes made in the app", h)  # its brief promised nothing: nothing is held against it
        self.assertNotIn("Check what the run", h)
        self.assertIsNone(section(r, "Test Data and Environment Changes"))

    def test_a_change_an_earlier_attempt_made_is_judged_by_what_that_attempt_was_approved(self):
        """Found by audit: `may_change` is asked anew at every run, and the merge keeps an earlier attempt's `changes`.
        Judged by the newest brief, a resume approved to create notes hid the note an attempt approved for nothing had
        created (its bug said to file it), and a re-run approved for nothing flagged a change that had been approved."""
        from qa_sdet import results

        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        bug.update(draft_path="bugs/BUG-1.md", hash="abc123", ticket="PROJ-1")
        failed = [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}]

        def resumed(first, then):
            """(REPORT.md, the handoff) after a run on /form approved `first` and its resume approved `then`."""
            self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"], ssoHost="sso.example")
            d = self.rundir(f"PROJ-{len(first)}{len(then)}", plan={**PLAN1_ANSWERED, "may_change": first})
            for name, text in (("bugs/BUG-1.md", good_draft("abc123")), ("repro/BUG-1.spec.ts", GOOD_SPEC)):
                (d / name).write_text(text)
            (d / "evidence/BUG-1.png").write_bytes(b"png")
            for may, run in ((first, {"changes": ["created note qa-sdet-note-1"]}), (then, {})):
                (d / ".data/plan.json").write_text(json.dumps({**PLAN1_ANSWERED, "may_change": may}))
                self.assertEqual(cli("dispatch", str(d), "--route", "/form", "--all")[0], 0)
                run = {**RUN1, "run_id": f"r{len(run)}", "status": "INCOMPLETE", "cases": failed, "bugs": [bug], **run}
                (d / ".data/run-form.json").write_text(json.dumps(run))
                results.carry_prior(d, "form", keep=True)  # the stop hook
            report.write_report(d)
            cli("marker", "stop", str(self.proj))  # its teardown: the next folder's dispatch finds no live run
            return (d / "REPORT.md").read_text(), self.handoff(d)

        r, h = resumed([], ["create notes named qa-sdet-…"])
        self.assertIn("lists: created note qa-sdet-note-1\n", h)  # Check what the run on /form changed in the app
        self.assertIn("Check before filing: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH): found on a page whose", h)
        self.assertIn(
            "Approved for this run: create notes named qa-sdet-…. An earlier attempt was approved: nothing.", h
        )
        self.assertIn("- **Confidence:** Medium\n", section(r, "Findings"))  # the audit doubts it: not High
        self.assertIn("- **Recommendation:** Check before filing: found on a page whose", r)
        self.assertIn("### Unintended Side Effects", r)
        r, h = resumed(["create notes named qa-sdet-…"], [])
        self.assertNotIn("Check what the run", h)
        self.assertIn("File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)\n", h)
        self.assertIn(
            "Approved for this run: nothing. An earlier attempt was approved: create notes named qa-sdet-….", h
        )
        self.assertIn("- **Confidence:** High\n", section(r, "Findings"))
        self.assertNotIn("Unintended Side Effects", r)
        _, h = resumed([], [])  # control: neither attempt was approved
        self.assertIn("lists: created note qa-sdet-note-1\n", h)
        self.assertNotIn("An earlier attempt", h)

    def test_an_earlier_attempts_approval_holds_when_the_next_explorer_writes_nothing(self):
        """Found by audit: a route dispatched again whose explorer ended without writing its run file left the earlier
        attempt's file as it was, and the copy that said what that attempt was approved went with the report: from
        then on its changes were judged by the newest brief, a change approved for nothing cleared once the resume had
        an approval, and an approved one flagged once the resume had none."""
        from qa_sdet import results

        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"], ssoHost="sso.example")
        notes = ["create notes named qa-sdet-…"]
        for first, then in (([], notes), (notes, [])):
            d = self.rundir(f"PROJ-{len(first)}{len(then)}", plan={**PLAN1_ANSWERED, "may_change": first})
            rf, flagged = d / ".data/run-form.json", not first
            self.assertEqual(cli("dispatch", str(d), "--route", "/form")[0], 0)
            cases = [RUN1["cases"][0], {"id": "TC-2", "status": "NOT_RUN"}]  # a resume gives TC-2 and keeps TC-1
            rf.write_text(
                json.dumps({**RUN1, "status": "INCOMPLETE", "cases": cases, "changes": ["created note qa-sdet-note-1"]})
            )
            for f, ago in ((d / ".data/brief-form.md", 120), (rf, 60)):  # written under that brief, before the next
                os.utime(f, (f.stat().st_mtime - ago,) * 2)
            for written in (False, False, True):  # its resume's explorer writes nothing, the next one its file
                (d / ".data/plan.json").write_text(json.dumps({**PLAN1_ANSWERED, "may_change": then}))
                self.assertEqual(cli("dispatch", str(d), "--route", "/form")[0], 0)
                if written:
                    rf.write_text(json.dumps({**RUN1, "status": "COMPLETED"}))
                results.carry_prior(d, "form", keep=True)  # the stop hook
                _, handoff = report.write_report_with_handoff(d)
                self.assertEqual(results.earlier_attempt(d / ".data", "form"), not written)  # the batch stops
                said = "Check what the run on /form changed in the app" in handoff
                self.assertEqual(said, flagged, (first, written))
            cli("marker", "stop", str(self.proj))  # its teardown: the next folder's dispatch finds no live run

    def test_setup_a_run_lacked_is_something_to_approve(self):
        """An explorer builds no setup of its own: what its blocked case needs is the user's to approve or set up, and
        no question (memory would show its answer on every later card of the page)."""
        lacked = [
            {"category": "needs_setup", "text": "create a note named qa-sdet-note-1"},
            {"category": "needs_setup", "text": "group North: switch Mixed on"},
            {"category": "heuristic", "text": "read-only page"},
        ]
        r, h = self.changed(self.NOTHING, not_tested=lacked)
        sec = h[h.index("## What to do") :]
        self.assertIn(
            "Approve or set up what the run on /form lacked, then run it again (`--may-change '<what>'`): create a "
            "note named qa-sdet-note-1; group North: switch Mixed on\n",
            sec,
        )
        self.assertNotIn("read-only page", sec)
        self.assertIn(  # in words in the report: no command, no placeholder
            "| Medium | Approve or set up what the run on /form lacked, then run it again: create a note named "
            "qa-sdet-note-1; group North: switch Mixed on. |",
            r,
        )
        _, old = self.changed("mode: ticket\n\n## Card\n", not_tested=lacked)  # a run from before the rule: as before
        self.assertNotIn("Approve or set up", old)

    def test_nothing_left_in_the_app_is_nothing_to_do(self):  # a live run wrote "Left in the app: none."
        for none in ("none", "None.", "nothing", "n/a", "-", "none. Browser closed.", "nothing (no write was sent)"):
            run = {**RUN1, "notes": f"Explored the form.\nLeft in the app: {none}\nOld test data in the app: {none}"}
            d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
            h = self.handoff(d)
            self.assertIn("## What to do", h)  # control: the handoff has one
            self.assertNotIn("Delete the test data", h, none)
            self.assertNotIn("old test data", h, none)
            self.assertIsNone(section(r, "Test Data and Environment Changes"), none)

    def test_old_test_data_an_explorer_saw_is_something_to_act_on(self):
        """Found live: two `qa-sdet-` records of runs a week old were still in the app, and nothing listed them. An
        explorer names the ones it sees and did not make; it never deletes them."""
        run = {**RUN1, "notes": "Explored the form.\nOld test data in the app: qa-sdet-zone-1123, qa-sdet-zone-1125"}
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        sec = self.handoff(d).split("## What to do")[1]
        self.assertIn(
            "1. Delete the old test data still in the app, seen on /form (an earlier run's): qa-sdet-zone-1123, "
            "qa-sdet-zone-1125\n",
            sec,
        )
        self.assertIn(
            "- qa-sdet-zone-1123, qa-sdet-zone-1125 (on /form): left by an earlier run, still to clean up\n",
            section(r, "Test Data and Environment Changes"),
        )

    def test_a_known_bug_seen_again_is_not_an_earlier_bug_this_run_did_not_see(self):
        # a full re-run names the earlier bug by its memory hash, with the title the card gave it: its draft stays
        known = {
            "hash": "f1ba5beb8c76",
            "title": "Speed accepts  131",
            "severity": "HIGH",
            "classification": "CONFIRMED",
        }
        run = {**RUN1, "bugs": [known]}
        d, _ = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        (d / "bugs/BUG-2.md").write_text("# Another earlier bug\n")
        report.write_report(d)
        h = self.handoff(d)
        tail = h[h.index("did not see") :]
        self.assertNotIn("BUG-1", tail)
        self.assertIn("- [BUG-2](bugs/BUG-2.md) Another earlier bug\n", tail)

    def test_bug_video_is_linked_only_when_the_file_exists(self):
        run = {
            "mode": "explore",
            "target": "/f",
            "status": "COMPLETED",
            "bugs": [
                {"title": t, "severity": "HIGH", "classification": "CONFIRMED", "draft_path": f"/x/bugs/BUG-{n}.md"}
                for n, t in ((1, "image and video"), (2, "video only"), (3, "folder named like a video"))
            ],
        }
        d = self.rundir("2026-11-24-v", runs=[("f", run)])
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        (d / "evidence/BUG-1.webm").write_bytes(b"webm")
        (d / "evidence/BUG-2.webm").write_bytes(b"webm")
        (d / "evidence/BUG-3.webm").mkdir()
        h = report.render_handoff(d)
        self.assertIn(
            "### BUG-1 image and video (HIGH, CONFIRMED)\n\n- Page /f\n- [image](evidence/BUG-1.png) · [video](evidence/BUG-1.webm) · ⚠",
            h,
        )
        self.assertIn("### BUG-2 video only (HIGH, CONFIRMED)\n\n- Page /f\n- [video](evidence/BUG-2.webm) · ⚠", h)
        self.assertIn(
            "### BUG-3 folder named like a video (HIGH, CONFIRMED)\n\n- Page /f\n- ⚠ no draft", h
        )  # the badge stays
        findings = section(report.render_report(d), "Findings")
        evidence = re.findall(r"- \*\*Evidence:\*\* (.+)", findings)
        self.assertEqual(
            evidence,
            [
                "[screenshot](evidence/BUG-1.png), [video](evidence/BUG-1.webm)",
                "[video](evidence/BUG-2.webm)",
                "None attached",
            ],
        )

    def test_odd_not_tested_shapes(self):  # a string listed its letters; a list category raised TypeError
        _, r = self.render_run([("form", {**RUN1, "not_tested": "keyboard"})])
        self.assertNotIn("### Not Tested", r)  # each case alone: one failure must not hide the other
        self.assertIn("run-form.json: `not_tested` should be a list", r)
        _, r = self.render_run(
            [("b", {**RUN1, "target": "/b", "not_tested": [{"category": ["safety"], "text": "t1"}]})]
        )
        self.assertIn("<details><summary>Other (1)</summary>\n\n- t1", r)

    def test_not_tested_groups_by_category_in_order(self):
        items = [
            {"category": "heuristic", "text": "h1"},
            "plain",
            {"category": "safety", "text": "s1"},
            {"category": "safety", "text": "s2"},
            {"category": "bogus", "text": "b1"},
            {"category": "out_of_scope", "text": "o1"},
        ]
        _, r = self.render_run([("form", {**RUN1, "not_tested": items})])
        sec = r[r.index("### Not Tested") :]
        heads = [
            "Safety rules (not done on purpose) (2)",
            "Out of scope for this ticket (1)",
            "Heuristics not run (1)",
            "Other (2)",
        ]
        self.assertEqual(
            [sec.index(f"<summary>{h}</summary>") for h in heads],
            sorted(sec.index(f"<summary>{h}</summary>") for h in heads),
        )
        self.assertIn("<summary>Safety rules (not done on purpose) (2)</summary>\n\n- s1\n- s2", sec)
        self.assertIn("<summary>Other (2)</summary>\n\n- plain\n- b1", sec)  # unknown category: Other
        self.assertNotIn("Not reached", sec)  # empty groups are left out
        self.assertIn("### Out of Scope\n\n- s1\n- s2\n- o1\n", r)  # what was left out on purpose, in the scope


class Details(Rendering):
    """What the handoff says of a bug, the status lines and What to do, detail by detail."""

    def folder(self, name, plan, runs, files=(), **cfg):
        """(the folder, its handoff) once written and rendered."""
        d = self.rundir(name, plan=plan, runs=runs)
        for rel, body in dict(files).items():
            (d / rel).write_bytes(body if isinstance(body, bytes) else body.encode())
        self.config(**cfg)
        report.write_report(d)
        return d, self.handoff(d)

    def test_confirmed_bugs_come_first_in_what_to_do(self):
        bugs = [
            {"route": "/form", "title": "Flaky toast", "severity": "LOW", "classification": "SUSPECTED"},
            {"route": "/form", "title": "Saves 131", "severity": "HIGH", "classification": "Confirmed (2/2)"},
        ]
        _, h = self.folder("2026-11-23-PROJ-1", PLAN1_ANSWERED, [("form", {**RUN1, "bugs": bugs})])
        todo = h.split("## What to do\n\n")[1].split("\n\n")[0]
        self.assertEqual(
            todo.splitlines()[:2],
            ["1. Check the bug: Saves 131 (HIGH)", "2. Check the bug: Flaky toast (LOW, SUSPECTED)"],
        )

    def test_a_bug_entry_names_its_cases_image_and_duplicates(self):
        plan = {**PLAN1_ANSWERED, "cases": [*PLAN1["cases"], {"id": "TC-3", "ticket": "PROJ-1", "title": "Paste"}]}
        cases = [{"id": f"TC-{n}", "status": "FAIL", "bug": "BUG-1"} for n in (1, 2, 3)]
        bug = {"route": "/form", "severity": "LOW", "classification": "suspected  flaky", "draft_path": "bugs/BUG-1.md"}
        dups = {"BUG-1": [{"summary": "no key"}, "PROJ-9", {"key": "PROJ-77", "summary": "Similar"}]}
        d, h = self.folder(
            "2026-11-23-PROJ-1",
            plan,
            [("form", {**RUN1, "cases": cases, "bugs": [{**bug, "annotated": False}]})],
            {
                "bugs/BUG-1.md": "# From the draft\n",
                "evidence/BUG-1.png": b"png",
                ".data/jira-dups.json": json.dumps(dups),
            },
        )
        entry = h.split("\n## Bugs\n\n")[1].split("\n## ")[0]
        self.assertTrue(entry.startswith("### BUG-1 From the draft (LOW, SUSPECTED FLAKY)\n\n"), entry)  # no title
        self.assertIn("\n- Page /form · found by TC-1 (AC-1); TC-2 (AC-2); TC-3\n", entry)  # TC-3 names no AC
        self.assertIn("\n- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png) (not highlighted) · ⚠", entry)
        self.assertEqual(  # only a hit with a key
            [x for x in entry.splitlines() if "duplicate" in x],
            ["- possible duplicate: PROJ-77 Similar (check it before filing)"],
        )
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("duplicate", r)  # a triage prompt: the handoff's
        self.assertIn("### BUG-1 — From the draft\n", r)
        self.assertIn("- **Description:** From the draft (on /form; found by TC-1 (AC-1); TC-2 (AC-2); TC-3).\n", r)
        self.assertIn("[screenshot](evidence/BUG-1.png) (not highlighted)", r)

    def test_v2_unassessed_lifecycles_and_incomplete_warnings_stay_in_handoff_only(self):
        bug = {
            "route": "/form",
            "title": "Speed saves 131",
            "severity": "HIGH",
            "classification": "CONFIRMED",
            "draft_path": "bugs/BUG-1.md",
        }
        v2 = {
            "version": 2,
            "bugs": {
                "BUG-1": {
                    "version": 2,
                    "status": "partial",
                    "truncated": True,
                    "errors": [],
                    "items": [
                        {
                            "key": "PROJ-70",
                            "summary": "Open speed bug",
                            "status": "In Progress",
                            "lifecycle": "open",
                            "enriched": True,
                        },
                        {
                            "key": "PROJ-42",
                            "summary": "Fixed speed bug",
                            "status": "Closed",
                            "resolution": "Fixed",
                            "lifecycle": "resolved_fixed",
                            "updated": "2026-11-20",
                            "enriched": True,
                        },
                        {
                            "key": "PROJ-50",
                            "summary": "Rejected speed bug",
                            "status": "Done",
                            "resolution": "Won't Do",
                            "lifecycle": "resolved_rejected",
                            "updated": "2026-11-10",
                            "enriched": True,
                        },
                        {
                            "key": "PROJ-60",
                            "summary": "Custom closed bug",
                            "status": "Archived",
                            "resolution": "Works as Designed",
                            "lifecycle": "resolved_other",
                            "updated": "2026-11-05",
                            "enriched": True,
                        },
                    ],
                    "assessment": None,
                }
            },
        }
        d, h = self.folder(
            "2026-11-25-PROJ-1",
            PLAN1_ANSWERED,
            [("form", {**RUN1, "bugs": [bug]})],
            {"bugs/BUG-1.md": "# Speed saves 131\n\nbody\n", ".data/jira-dups.json": json.dumps(v2)},
        )
        self.assertIn("- duplicate check partial", h)
        self.assertIn("- possible duplicate (open, In Progress): PROJ-70 Open speed bug", h)
        self.assertIn("- possible regression (resolved/Fixed, 2026-11-20): PROJ-42 Fixed speed bug", h)
        self.assertIn("- prior closed bug (resolved/Won't Do, 2026-11-10): PROJ-50 Rejected speed bug", h)
        self.assertIn("- closed candidate (Works as Designed, 2026-11-05): PROJ-60 Custom closed bug", h)
        rep = (d / "REPORT.md").read_text()
        for forbidden in ("duplicate", "regression", "PROJ-70", "PROJ-42", "acli"):
            self.assertNotIn(forbidden, rep)

        # Failed and skipped searches also warn explicitly in handoff
        for st, extra in (
            ("failed", {"errors": ["Jira authentication failed: run `acli jira auth login`"], "skip_reason": ""}),
            ("skipped", {"errors": [], "skip_reason": "no_acli"}),
        ):
            with self.subTest(status=st):
                v2["bugs"]["BUG-1"] = {
                    "version": 2,
                    "status": st,
                    "truncated": False,
                    "items": [],
                    "assessment": None,
                    **extra,
                }
                (d / ".data/jira-dups.json").write_text(json.dumps(v2))
                h2 = self.handoff(d)
                self.assertIn("- duplicate check not completed", h2)
                self.assertNotIn("duplicate check", (d / "REPORT.md").read_text())

    def test_a_bug_no_ticket_counts_is_said_so_and_filed_to_the_configured_project(self):
        bug = {"route": "/other", "severity": "LOW", "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        files = {"bugs/BUG-1.md": "no heading line\n", "evidence/BUG-1.png": b"png"}
        files.update(dict.fromkeys(("evidence/BUG-1.webm", "evidence/BUG-1-network.txt", "repro/BUG-1.spec.ts"), b""))
        for n, (title, cfg, project, summary) in enumerate(
            (("Fallback title", {"jiraProject": " ZZ "}, "ZZ", "'Fallback title'"), (None, {}, "'<PROJ>'", "BUG-1"))
        ):
            with self.subTest(cfg=cfg):
                b = {**bug, "title": title} if title else bug
                d, h = self.folder(
                    f"2026-11-2{n}-PROJ-1",
                    PLAN1_ANSWERED,
                    [("form", {**RUN1, "target": "/other", "bugs": [b]})],
                    files,
                    **cfg,
                )
                self.assertIn(
                    "\n- Page /other · no ticket's verdict counts it\n", h
                )  # its run's page is none of theirs
                self.assertIn(
                    f"\nacli jira workitem create --project {project} --type Bug --summary {summary} --description-file ",
                    h,
                )  # its draft has no title line: the bug's title, else its id
                self.assertNotIn("workitem link create", h)  # no ticket to link it to
                # an empty file (an interrupted video, log or spec) is nothing to attach, as an empty image is not
                self.assertIn(f"\n# attach (look at images and videos first): {d / 'evidence/BUG-1.png'}\n", h)
                self.assertIn("no ticket's verdict counts it", (d / "REPORT.md").read_text())

    def test_the_handoff_attaches_the_image_the_bug_names_and_links_no_empty_file(self):
        bug = {"route": "/form", "severity": "LOW", "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        files = {"bugs/BUG-1.md": "# Saves twice\n", "evidence/console-panel.png": b"png"}
        files.update(dict.fromkeys(("evidence/BUG-1.webm", "evidence/BUG-1-network.txt", "repro/BUG-1.spec.ts"), b""))
        for n, named in enumerate(("evidence/console-panel.png", "evidence/BUG-1.png", "evidence/BUG-1-console.png")):
            with self.subTest(named=named):
                extra = {"evidence/BUG-1.png": b"png", "evidence/BUG-1-console.png": b"png"} if n else {}
                d, h = self.folder(
                    f"2026-11-1{n}-PROJ-1",
                    PLAN1_ANSWERED,
                    [("form", {**RUN1, "bugs": [{**bug, "evidence": named}]})],
                    {**files, **extra},
                )
                attach = next(x for x in h.splitlines() if x.startswith("# attach"))
                want = (
                    [d / "evidence/console-panel.png"]
                    if not n
                    else [d / "evidence/BUG-1.png", d / "evidence/BUG-1-console.png"]
                )
                self.assertEqual(attach, "# attach (look at images and videos first): " + " ".join(map(str, want)))
                for word in ("[video]", "[repro]", "[network]"):  # empty: an interrupted capture, as REPORT.md says
                    self.assertNotIn(word, h)

    def test_an_unhighlighted_image_is_said_so_whatever_its_name(self):
        bug = {"route": "/form", "severity": "LOW", "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        for n, name in enumerate(("console-panel.png", "SHOT.PNG")):
            with self.subTest(name=name):
                d, _ = self.folder(
                    f"2026-11-1{n}-PROJ-1",
                    PLAN1_ANSWERED,
                    [("form", {**RUN1, "bugs": [{**bug, "annotated": False, "evidence": f"evidence/{name}"}]})],
                    {
                        "bugs/BUG-1.md": "# Saves twice\n",
                        f"evidence/{name}": b"png",
                        "evidence/BUG-1-console.png": b"p",
                    },
                )
                evidence_line = next(x for x in section((d / "REPORT.md").read_text(), "Findings").splitlines()
                                     if x.startswith("- **Evidence:**"))  # fmt: skip
                self.assertIn(f"(evidence/{name}) (not highlighted)", evidence_line)
                self.assertNotIn("BUG-1-console.png) (not highlighted)", evidence_line)  # a console card is no shot

    def test_a_bug_of_two_tickets_names_both_under_the_first(self):
        form = {**RUN_FORM, "bugs": [{k: v for k, v in RUN_FORM["bugs"][0].items() if k != "ticket"}]}
        cases = [RUN_LIST["cases"][0], {**RUN_LIST["cases"][1], "bug": "BUG-1"}]
        d, h = self.folder("2026-11-23-two", PLAN, [("form", form), ("list", {**RUN_LIST, "cases": cases})])
        self.assertIn("\n- Page /form · found by TC-2 (AC-2); TC-4 (AC-1) · ticket PROJ-1, PROJ-2\n", h)
        self.assertIn("ticket PROJ-1, PROJ-2", section((d / "REPORT.md").read_text(), "Findings"))

    def test_status_lines_say_builds_runs_and_bugs(self):
        explore = {**RUN_FORM, "mode": "explore", "cases": [], "bugs": [], "questions": [], "not_tested": []}
        runs = [("form", explore), ("list", {**explore, "target": "/list", "status": None, "build": "1.43"})]
        d, h = self.folder("2026-11-24-a", {}, runs)
        self.assertIn(
            "\n\nexplore · 2026-11-24 · build 1.42, 1.43 · /form COMPLETED; /list ? · no bugs\n\n"
            "## What to do\n\nNothing needs your action.\n",
            h,
        )
        self.assertEqual(row((d / "REPORT.md").read_text(), "Outcome"), ["Outcome", "Inconclusive"])  # /list unfinished
        _, h = self.folder("2026-11-24-b", {"kind": "explore", "title": "x"}, [])  # a plan, no run yet
        self.assertIn("\n\nexplore · 2026-11-24 · build not run yet · no bugs\n\n## What to do\n\nNothing", h)
        _, h = self.folder("2026-11-24-c", PLAN, [("form", RUN_FORM), ("list", {**RUN_LIST, "build": "1.43"})])
        self.assertIn("\n\nticket · 2026-11-24 · build 1.42, 1.43\n\n", h)
        _, h = self.folder("2026-11-24-d", PLAN, [])
        self.assertIn("\n\nticket · 2026-11-24 · build not run yet\n\n", h)
        _, h = self.folder("2026-11-24-e", {**PLAN, "kind": "plan", "questions": ["Units?"]}, [])
        self.assertIn("# QA handoff — PROJ-1, PROJ-2\n\nplan · 2026-11-24 · not run yet · 4 cases\n\n", h)

    def test_setup_a_run_lacked_lists_five_then_counts_the_rest(self):
        for n, more in ((5, ""), (6, "; +1 more under Coverage and Limitations")):
            with self.subTest(n=n):
                lacked = [{"category": "needs_setup", "text": f"s{i}"} for i in range(1, n + 1)]
                run = {**RUN1, "not_tested": lacked, "changes": []}
                brief = {".data/brief-form.md": Layout.NOTHING}  # the run's brief: what it was approved to change
                _, h = self.folder(f"2026-11-2{n}-PROJ-1", PLAN1_ANSWERED, [("form", run)], brief)
                line = next(x for x in h.splitlines() if "Approve or set up" in x)
                self.assertTrue(line.endswith(": s1; s2; s3; s4; s5" + more), line)


class Escaping(Rendering):
    """Text from a run or a plan can't break the Markdown or add HTML, in the report or the handoff."""

    def test_text_cannot_break_the_markdown(self):
        plan = {
            "kind": "ticket",
            "title": "T\n## injected",
            "tickets": [{"key": "PROJ-1", "summary": "s\n# H1 | x", "acs": [{"id": "AC-1\n- x", "text": "t"}]}],
            "cases": [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1\n- x", "title": "t", "route": "/f"}],
        }
        run = {
            "target": "/f",
            "status": "done\n# X",
            "build": "1\n## b",
            "cases": [{"id": "TC-1", "status": "FAIL", "bug": "BUG-9 | <img src=x>\nnew"}],
            "bugs": [{"hash": "ab|cd\nef", "title": "t", "route": "/f"}],
        }
        d = self.rundir(plan=plan, runs=[("f", run)])
        (d / "bugs/BUG-9.md").write_text("x")
        (d / "evidence/TC-1.png").write_bytes(b"png")  # the case has its image: no evidence gap heading
        r = report.render_report(d)
        headings = [ln for ln in r.splitlines() if ln.startswith("#")]
        self.assertEqual(headings[0], "# QA Report — PROJ-1: s # H1 \\| x")
        self.assertTrue(all(re.match(r"#{2,4} (\d+\. |BUG-\d+ — |Q\d+$|[A-Za-z])", h) for h in headings[1:]), headings)
        self.assertIn("### t\n", r)  # no draft: the bug goes by its title
        self.assertEqual(row(r, "Build / Version"), ["Build / Version", "1 ## b"])  # in a cell, not a heading
        self.assertEqual(
            row(section(r, "Results"), "TC-1")[-1], "[screenshot](evidence/TC-1.png), BUG-9 \\| &lt;img src=x><br>new"
        )
        self.assertNotIn("](bugs/BUG-9", r)  # not a link: not exactly BUG-n
        self.assertNotIn("<img", r)
        self.assertEqual(spacing_problems(r), [])
        h = report.render_handoff(d)
        self.assertEqual(
            [ln for ln in h.splitlines() if ln.startswith("#")],
            ["# QA handoff — PROJ-1: s # H1 \\| x", "## What to do", "## Bugs", "### known bug ab\\|cd ef t (unrated)"],
        )
        self.assertIn("\n\n❌ FAIL · build 1 ## b · ", h)  # in a line, not a heading
        self.assertIn("1. Check the bug: known bug ab\\|cd ef t (unrated)\n", h)
        self.assertNotIn("<img", h)
        explore = self.rundir("2026-11-24-x", plan={"kind": "explore", "title": "T\n## injected"}, runs=[("f", run)])
        self.assertTrue(report.render_report(explore).startswith("# QA Report — T ## injected\n\n## 1. Overview"))
        self.assertTrue(report.render_handoff(explore).startswith("# QA handoff — T ## injected\n\nexplore · "))

    def test_hostile_text_stays_text(self):
        """XSS payloads, `<!--`, remote images, a leading ``` and `@@` in run text can't hide or rewire the report."""
        plan = {
            "kind": "ticket",
            "title": "T <!-- x",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "a"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "title": "<script>alert(1)</script>", "route": "/f"}
            ],
        }
        run = {
            "target": "/f",
            "status": "done",
            "notes": "```\nrest",
            "questions": ["q <details>"],
            "cases": [
                {
                    "id": "TC-1",
                    "status": "FAIL",
                    "actual": "saw ![p](https://evil.example/t.png) [here](https://evil.example)",
                }
            ],
            "pages": [
                {"route": "/f", "coverage": [{"target": "x", "heuristic": "<!-- [h](https://e)", "result": "pass"}]}
            ],
            "bugs": [
                {"title": "bad @@ title", "severity": "LOW", "route": "/f", "draft_path": "/x/bugs/BUG-1.md"},
                {"title": "two", "severity": "LOW", "route": "/f", "evidence": "/x/evidence/shot (1).png"},
            ],
        }
        d = self.rundir("2026-11-23-odd name", plan=plan, runs=[("f", run)])
        (d / "bugs/BUG-1.md").write_text("x")
        (d / "evidence/BUG-1.png").write_bytes(b"x")
        (d / "evidence/shot (1).png").write_bytes(b"x")
        report.write_report(d)
        r, h = (d / "REPORT.md").read_text(), report.render_handoff(d)
        for text in (r, h):
            self.assertNotIn("<!--", text)
            self.assertNotIn("<script>", text)
            self.assertEqual(spacing_problems(text), [])
        self.assertIn("q &lt;details>", r)  # the run's own text is escaped; our folds are the only real tags
        self.assertIn("&lt;script>alert(1)&lt;/script>", r)
        self.assertIn("saw ![p]\\(https://evil.example/t.png) [here]\\(https://evil.example)", r)  # links stay text
        self.assertIn("— other:", r)  # the coverage line is in the folded page title
        self.assertIn("\n\\```<br>rest\n", r)
        self.assertIn("| [evidence/shot (1).png](evidence/shot%20%281%29.png) |", r)  # the link quoted
        self.assertIn("### BUG-1 — bad @@ title\n", r)
        self.assertIn(
            "### BUG-1 bad @@ title (LOW)\n\n- Page /f\n- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png)\n", h
        )
        self.assertIn("### two (LOW)\n\n- Page /f\n- [image](evidence/shot%20%281%29.png)\n", h)
        self.assertIn("--body-file '", h)  # a folder name with a space is quoted inside the command
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn("| [PROJ-1](2026-11-23-odd%20name/REPORT.md) |", idx)  # one ticket: its key; the target quoted

    def test_string_steps_cannot_fence_off_the_report(self):
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "steps": "```js\nalert(1)"}, PLAN1["cases"][1]]}
        _, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertIn("\n\\```js<br>alert(1)\n", r)  # escaped, inside the steps fold
        self.assertEqual(spacing_problems(r), [])

    def test_a_list_item_cannot_open_a_list_a_heading_or_a_fence(self):
        """An agent's own `1. `, `- `, `# ` or ``` at the start of a step, a risk, a not-tested item or a resolved question
        shows as typed, not as a list in the list item, a heading or a fence."""
        step = "1. Open form"
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "steps": [step, "2) Type 130"]}, PLAN1["cases"][1]]}
        plan["tickets"] = [
            {**PLAN1["tickets"][0], "plan": {"risks": ["- rounding", "# loud"], "out_of_scope": ["```x"]}}
        ]
        run = {
            **RUN1,
            "not_tested": ["1. Keyboard only", "---"],
            "questions": [{"text": "- Units?", "status": "resolved"}],
        }
        _, r = self.render_run([("form", run)], plan=plan)
        self.assertIn("\n1. 1\\. Open form\n2. 2\\) Type 130\n", r)
        self.assertIn("- Risk: - rounding.\n- Risk: # loud.\n", r)  # after its label: no list, no heading
        self.assertIn("### Out of Scope\n\n- \\```x\n", r)
        self.assertIn("- 1\\. Keyboard only\n- \\---\n", r)
        self.assertIn("- **Question:** - Units? (raised in /form)\n", r)
        self.assertEqual(spacing_problems(r), [])

    def test_a_heading_ending_in_a_hash_keeps_it(self):
        """`Add column #` as a summary, a plan title or a bug title: a trailing ` #` closes an ATX heading and is dropped."""
        plan = {**PLAN1, "title": "Rows #", "tickets": [{**PLAN1["tickets"][0], "summary": "Add column #"}]}
        plan["tickets"][0]["acs"] = [{"id": "AC-1", "text": "Shows vehicle #"}]
        _, r = self.render_run([], plan={**plan, "kind": "plan"})
        self.assertTrue(r.startswith("# QA Report — PROJ-1: Add column \\#\n"), r)
        self.assertIn("| AC-1 | Shows vehicle # |", r)  # a cell: no heading to close
        many = {**plan, "tickets": [*plan["tickets"], {"key": "PROJ-2", "summary": "x"}]}
        _, r = self.render_run([], plan=many)
        self.assertTrue(r.startswith("# QA Report — Rows \\#\n"), r)
        bug = {"route": "/form", "title": "Column #", "severity": "LOW", "classification": "CONFIRMED"}
        _, r = self.render_run([("form", {**RUN1, "bugs": [bug]})], plan=PLAN1_ANSWERED)
        self.assertIn("### Column \\#\n", r)

    def test_summary_lines_are_html_escaped_once(self):  # `\|` showed as typed; a case title was escaped twice
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "title": "a|b <i>x</i> & c\\d"}, PLAN1["cases"][1]]}
        _, r = self.render_run([("form", {**RUN1, "target": "/f|g"})], plan=plan)
        self.assertEqual(row(r, "TC-1")[1], "[AC-1] a\\|b &lt;i>x&lt;/i> & c\\\\d")  # Markdown escapes once, in a cell
        self.assertIn("**TC-1** — a\\|b &lt;i>x&lt;/i> & c\\\\d · Page", r)
        self.assertIn("<summary>/f|g (COMPLETED, build 1.42)</summary>", r)  # HTML escapes in a summary
        self.assertNotIn("<i>", r)

    def test_reason_and_case_lines_escape_case_id_and_ac(self):  # the only place ids reached the report unescaped
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "id": "<img src=x onerror=alert(1)>", "ac": "<b>AC</b>"}]}
        d, r = self.render_run(
            [("form", {**RUN1, "cases": [{"id": "<img src=x onerror=alert(1)>", "status": "FAIL"}]})], plan=plan
        )
        self.assertIn("\n\n&lt;img src=x onerror=alert(1)> failed (&lt;b>AC&lt;/b>)\n\n", self.handoff(d))  # the reason
        self.assertIn("| &lt;img src=x onerror=alert(1)> | [&lt;B>AC&lt;/B>] Save 130 |", r)  # an AC key: upper case
        for text in (r, self.handoff(d)):
            self.assertNotIn("<img", text)
            self.assertNotIn("<b>", text)


class ExplorationNotes(Rendering):
    """What an explore run's explorers leave for later: their leads and why they stopped, as REPORT.md shows them."""

    def test_leads_are_checked_and_shown(self):
        with self.assertRaises(ValueError):
            ingest.check_report_fields({"leads": "look at /zones"})
        plan = {"kind": "explore", "title": "/zones/new, /closures", "tickets": [], "cases": []}
        lead = {
            "route": "/zones/:id/history",
            "kind": "child-route",
            "target": "History tab",
            "reason": "edits keep a log",
            "priority": "HIGH",
        }
        runs = [
            (
                "zones-new",
                {
                    "target": "/zones/new",
                    "status": "COMPLETED",
                    "build": "1",
                    "leads": [lead],
                    "bugs": [
                        {
                            "route": "/zones/new",
                            "title": "Speed 131 saved",
                            "severity": "HIGH",
                            "classification": "CONFIRMED",
                        }
                    ],
                },
            ),
            ("closures", {"target": "/closures", "status": "INCOMPLETE", "build": "1"}),
        ]
        d = self.rundir("2026-11-25-explore-2pages", plan=plan, runs=runs)
        r = report.render_report(d)
        self.assertIn(
            "- Follow-up lead (HIGH) /zones/:id/history (child-route): History tab: edits keep a log.",
            section(r, "Risks and Open Questions"),
        )
        self.assertEqual(
            row(section(r, "Regression Impact Assessment"), "/zones/:id/history History tab"),
            ["/zones/:id/history History tab", "child-route: edits keep a log", "High", "Not Verified"],
        )

    def test_stop_reason_is_checked_at_ingest_and_shown_in_the_test_sessions(self):
        for ok in ingest.STOP_REASONS:
            ingest.check_run({"run_id": "r", "stop_reason": ok})
        self.assertEqual(
            ingest.STOP_REASONS,
            (
                "saturated",
                "charter_complete",
                "diminishing_returns",
                "blocked",
            ),
        )
        ingest.check_run({"run_id": "r"})  # a run file from before the field
        ingest.check_run({"run_id": "r", "stop_reason": ""})
        for bad in ("bored", "Saturated", 5, ["saturated"], "turn_limit", "budget_limit", "time_limit"):
            with self.assertRaises(ValueError, msg=bad):
                ingest.check_run({"run_id": "r", "stop_reason": bad})
        d, r = self.render_run(
            [("form", {**RUN_FORM, "stop_reason": "diminishing_returns", "notes": "tried the form"})]
        )
        notes = r.split("### Test Sessions")[1]
        self.assertIn("Stopped: diminishing_returns", notes)
        self.assertIn("tried the form", notes)
        d, r = self.render_run([("form", {**RUN_FORM, "notes": "tried the form"})])
        self.assertNotIn("Stopped:", r)  # without the field the notes read as before


BUG_FIX_PLAN = {
    "kind": "ticket",
    "title": "PROJ-5",
    "env": {"url": "https://qa.example", "browser": "chrome"},
    "tickets": [{"key": "PROJ-5", "summary": "Toast text typo", "acs": []}],
    "cases": [
        {"id": f"TC-{n}", "ticket": "PROJ-5", "title": t, "route": "/form", "steps": ["Open"], "expected": t}
        for n, t in ((1, "Toast says Saved"), (2, "Toast fades"), (3, "Toast reads well"))
    ],
}
BUG_FIX_RUN = {
    "run_id": "r-fix",
    "mode": "ticket",
    "target": "/form",
    "build": "2.0",
    "status": "COMPLETED",
    "notes": "Checked the toast.",
    "env": {"url": "https://qa.example", "browser": "chrome"},
    "cases": [{"id": f"TC-{n}", "status": "PASS", "actual": "as expected"} for n in (1, 2, 3)],
}
NOTES_DRAFT = (
    "# Speed accepts 131\n\n**Classification:** CONFIRMED · **Severity:** HIGH · **Route:** /form\n"
    "**Ticket:** PROJ-1 · **Repro:** 2/2 · **qa-mem hash:** x\n\n## Steps\n1. Open https://qa.example/form\n"
    "2. Type 131\n3. Save\n\n## Expected\nAn error\n\n## Actual\nSaved\n\n## Impact\nWrong data.\n\n"
    "## Evidence\n- Screenshot\n\n## Notes\nThe check compares with > instead of >=.\n"
)


class Sections(Rendering):
    """The adaptive report: the four mandatory sections always, each optional one only when its data is there, all
    numbered 1.. in the canonical order without a gap (0.37: nine sections at most, from seventeen)."""

    def test_a_clean_bug_fix_is_the_mandatory_sections(self):
        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"])
        d = self.rundir("PROJ-5", plan=BUG_FIX_PLAN, runs=[("form", BUG_FIX_RUN)])
        for n in (1, 2, 3):
            (d / "evidence" / f"TC-{n}.png").write_bytes(b"png")
        path, handoff = report.write_report_with_handoff(d)
        r = path.read_text()
        self.assertEqual(sections(r), list(enumerate([*MANDATORY, "Supporting Evidence"], 1)))
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Passed"])
        self.assertIn("| Outcome | Passed |\n| Confidence | High |\n| Recommended Disposition | Close |\n", r)
        self.assertIn("No further action is required.", r)
        self.assertNotIn("Report validation warnings", handoff)
        # With evidence_error (no files on disk), only the four mandatory sections render
        err_run = {**BUG_FIX_RUN, "cases": [{**c, "evidence_error": "no renderer"} for c in BUG_FIX_RUN["cases"]]}
        d2 = self.rundir("PROJ-5-err", plan=BUG_FIX_PLAN, runs=[("form", err_run)])
        path2, handoff2 = report.write_report_with_handoff(d2)
        self.assertEqual(sections(path2.read_text()), list(enumerate(MANDATORY, 1)))
        self.assertNotIn("Report validation warnings", handoff2)

    def test_a_complex_feature_has_all_nine_sections(self):
        from qa_sdet import codemap

        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"])
        plan = {
            **PLAN1,
            "objective": "Prove the speed limit holds at its edges.",
            "may_change": ["create zones named qa-sdet-…"],
            "questions": [
                {"text": "Q1 [HIGH] Is 0 a valid speed?", "assumption": "0 is valid (the label says 0-130)"},
                {"text": "Q2 Units?", "status": "resolved", "answer": "km/h", "resolution_impact": "TC-1 stands"},
            ],
            "source_analysis": {
                "revision": "main@abc1234",
                "summary": "The limit is checked in the form and again by the API.",
                "components": [{"component": "SpeedField", "location": "src/speed.js:12", "responsibility": "input"}],
                "execution_flow": ["The form posts", "The API validates"],
                "observations": [{"status": "confirmed", "text": "The API rejects 131"}, "Rounding may differ"],
            },
        }
        run = {
            **RUN_FORM,
            "notes": "Explored the speed field.\nLeft in the app: qa-sdet-zone-9",
            "changes": ["created zone qa-sdet-zone-1", "deleted zone qa-sdet-zone-1"],
        }
        d = self.rundir("PROJ-1", plan=plan, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text(NOTES_DRAFT)
        (d / "evidence/TC-2.png").write_bytes(b"png")
        (d / ".data/brief-form.md").write_text(Layout.APPROVED)
        core.connect().close()  # a memory DB: the report opens it read-only for the code map
        with mock.patch.object(codemap, "sharing_pages", return_value={"/zones"}):
            path, handoff = report.write_report_with_handoff(d)
        r = path.read_text()
        self.assertEqual(sections(r), list(enumerate((t for t, _ in report_sections.SECTIONS), 1)))
        self.assertEqual(len(sections(r)), 9)
        self.assertNotIn("Report validation warnings", handoff)
        self.assertEqual(
            row(section(r, "Regression Impact Assessment"), "/zones"),
            ["/zones", "Calls an endpoint /form also calls (code map)", "Medium", "Not Verified"],
        )
        self.assertIn("Prove the speed limit holds at its edges.", section(r, "Scope and Methodology"))

    def test_every_kind_renders_clean_numbered_sections_and_validates(self):
        d1 = self.rundir("2026-11-23-two", plan=PLAN, runs=[("form", RUN_FORM), ("list", RUN_LIST)])
        d2 = self.rundir(
            "2026-11-23-explore",
            plan={"kind": "explore", "title": "/form"},
            runs=[("f", {**RUN_FORM, "mode": "explore", "cases": []})],
        )
        d3 = self.rundir("2026-11-23-plan", plan={**PLAN, "kind": "plan"})
        d4 = self.rundir(
            "2026-11-23-analysis", plan={**PLAN, "kind": "analysis", "cases": [], "questions": ["Q1 [BLOCKING] Units?"]}
        )
        d5 = self.rundir("2026-11-23-empty")
        for d in (d1, d2, d3, d4, d5):
            with self.subTest(d=d.name):
                path, handoff = report.write_report_with_handoff(d)
                r = path.read_text()
                self.assertEqual([n for n, _ in sections(r)], list(range(1, len(sections(r)) + 1)))
                self.assertTrue(set(MANDATORY) <= {t for _, t in sections(r)})
                self.assertEqual(spacing_problems(r), [])
                self.assertEqual(spacing_problems(handoff), [])
                self.assertNotIn("\n\n\n", r + handoff)
                self.assertNotIn("Report validation warnings", handoff)


class Traceability(Rendering):
    """Acceptance Criteria Traceability: every AC with its covering cases and one of five statuses, just before Results."""

    def test_each_ac_gets_its_status(self):
        acs = [{"id": f"AC-{n}", "text": f"rule {n}"} for n in range(1, 6)]
        plan = {
            **PLAN1,
            "questions": [],
            "tickets": [{**PLAN1["tickets"][0], "acs": acs}],
            "cases": [
                {"id": f"TC-{n}", "ticket": "PROJ-1", "ac": ac, "title": f"t{n}", "route": "/form"}
                for n, ac in ((1, "AC-1"), (2, "AC-2"), (3, "AC-3"), (4, "AC-3"), (5, "AC-5"))
            ],
        }
        said = {1: "PASS", 2: "FAIL", 3: "PASS", 4: "BLOCKED", 5: "INCONCLUSIVE"}
        run = {**RUN1, "cases": [{"id": f"TC-{n}", "status": s} for n, s in said.items()]}
        _, r = self.render_run([("form", run)], plan=plan)
        acs_sec = section(r, "Acceptance Criteria Traceability")
        self.assertEqual(
            [row(acs_sec, f"AC-{n}")[3] for n in range(1, 6)],
            ["Met", "Not Met", "Partially Met", "Not Verified", "Requires Clarification"],
        )
        self.assertEqual(row(acs_sec, "AC-3")[2:], ["TC-3, TC-4", "Partially Met", "TC-4 not executed or blocked"])
        self.assertEqual(row(acs_sec, "AC-4")[2:], ["—", "Not Verified", "not covered by a test case"])
        self.assertIn("- Not covered by a test case: AC-4.\n", acs_sec)
        titles = [t for _, t in sections(r)]
        self.assertEqual(titles.index("Acceptance Criteria Traceability") + 1, titles.index("Results"))

    def test_an_open_blocking_question_makes_its_ac_require_clarification(self):
        plan = {**PLAN1, "questions": ["Q1 [BLOCKING] Does AC-2 count 131 as valid?"]}
        _, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertEqual(row(r, "AC-1")[3], "Met")  # the question names another AC
        self.assertEqual(row(r, "AC-2")[3:], ["Requires Clarification", "an open blocking question"])
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Inconclusive"])
        self.assertIn("| Recommended Disposition | Further Investigation |\n", r)

    def test_an_earlier_builds_pass_leaves_its_ac_partly_met(self):
        kept = {"id": "TC-1", "status": "PASS", "build": "1.40"}  # carry_prior kept it: a --retest ran TC-2 only
        _, r = self.render_run([("form", {**RUN1, "cases": [kept, RUN1["cases"][1]]})], plan=PLAN1_ANSWERED)
        self.assertEqual(row(r, "AC-1")[3:], ["Partially Met", "TC-1 verified on an earlier build"])
        self.assertEqual(row(section(r, "Results"), "TC-1")[4:6], ["(verified on build 1.40, not re-run here)", "PASS"])
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Partially Passed"])
        self.assertIn("| Recommended Disposition | Retest |\n", r)
        self.assertEqual(
            row(section(r, "Regression Impact Assessment"), "/form"),
            ["/form", "TC-1 passed on an earlier build and was not re-run on this one", "Medium", "Not Verified"],
        )

    def test_an_exploration_has_no_traceability(self):
        d = self.rundir(
            "2026-11-23-e", plan={"kind": "explore"}, runs=[("f", {**RUN_FORM, "mode": "explore", "cases": []})]
        )
        self.assertIsNone(section(report.render_report(d), "Acceptance Criteria Traceability"))


class Preconditions(Rendering):
    """Methodology's Preconditions and Test Configuration: only the fields the plan and the runs fill, never a secret."""

    def test_only_the_populated_fields_are_listed_and_secrets_are_redacted(self):
        plan = {
            **PLAN1_ANSWERED,
            "env": {
                "url": "https://qa.example",
                "browser": "chrome",
                "feature_flags": ["speed-v2 on"],
                "dependencies": "",
                "initial_state": None,
            },
            "tickets": [
                {
                    **PLAN1["tickets"][0],
                    "plan": {"test_data": "zone qa-sdet-zone-1; Authorization: Bearer abcdefghijklmnopqrst"},
                }
            ],
        }
        run = {**RUN1, "env": {"url": "https://qa.example", "browser": "edge", "context": "role editor"}}
        _, r = self.render_run([("form", run)], plan=plan)
        rows = re.findall(r"(?m)^\| ([^|]+) \|", section(r, "Preconditions and Test Configuration"))
        self.assertEqual(
            rows,
            [
                "Field",
                "Application URL",
                "Build / Version",
                "Browser / Version",
                "User Role",
                "Test Data",
                "Feature Flags",
            ],
        )
        self.assertEqual(row(r, "Browser / Version")[1], "edge")  # the run's, not the plan's
        self.assertEqual(row(r, "Test Data")[1], "zone qa-sdet-zone-1; Authorization: [REDACTED]")
        self.assertNotIn("abcdefghijklmnopqrst", r)

    def test_a_plan_with_nothing_recorded_says_so(self):
        _, r = self.render_run([], plan={**PLAN1, "kind": "plan", "env": {}})
        self.assertIn(
            "### Preconditions and Test Configuration\n\nNo preconditions or test configuration were recorded.", r
        )


class ResultsColumns(Rendering):
    """Results: seven columns, where each expected result comes from, the five status words, and their summary."""

    def test_the_expected_behavior_source_follows_its_chain(self):
        base = {"ticket": "PROJ-1", "route": "/form", "steps": ["s"]}
        cases = [
            {**base, "id": "TC-1", "title": "given", "ac": "AC-1", "expected_source": "Design doc v3"},
            {**base, "id": "TC-2", "title": "an AC", "ac": "AC-1, AC-2"},
            {**base, "id": "TC-3", "title": "asked", "expected": "See Q1 for the rule"},
            {**base, "id": "TC-4", "title": "read (from code)", "expected": "x"},
            {**base, "id": "TC-5", "title": "guard", "technique": "negative"},
            {**base, "id": "TC-6", "title": "plain"},
        ]
        _, r = self.render_run([("form", {**RUN1, "cases": []})], plan={**PLAN1, "cases": cases})
        res = section(r, "Results")
        self.assertEqual(
            [row(res, f"TC-{n}")[2] for n in range(1, 7)],
            [
                "Design doc v3",
                "AC-1, AC-2",
                "Unconfirmed assumption (open question)",
                "Source code (unconfirmed as requirement)",
                "Defensive invariant / past defect history",
                "Test plan / general QA heuristic",
            ],
        )
        self.assertEqual(
            re.findall(r"(?m)^\| ID \| (.+) \|$", res),
            ["Scenario | Expected Behavior Source | Expected Result | Actual Result | Status | Evidence"],
        )
        self.assertIn("inferred (from code or an unconfirmed assumption)", r)
        self.assertIn("TC-3, TC-4", section(r, "Acceptance Criteria Traceability"))

    def test_expected_behavior_source_covers_impact_ids_and_expanded_techniques(self):
        base = {"ticket": "PROJ-1", "route": "/form", "steps": ["s"]}
        cases = [
            {**base, "id": "TC-1", "title": "impact wins", "impact_ids": ["IMP-1", "IMP-2"], "technique": "fuzz"},
            {**base, "id": "TC-2", "title": "filters bad id", "impact_ids": ["nope", "IMP-3"]},
            {**base, "id": "TC-3", "title": "fuzz", "technique": "fuzz"},
            {**base, "id": "TC-4", "title": "rand", "technique": "randomized"},
            {**base, "id": "TC-5", "title": "edge cat", "category": "edge-case"},
            {**base, "id": "TC-6", "title": "edge tech", "technique": "Edge Case"},
            {**base, "id": "TC-7", "title": "reg tech", "technique": "targeted-regression"},
            {**base, "id": "TC-8", "title": "reg cat", "category": "regression"},
            {**base, "id": "TC-9", "title": "reg space", "technique": "Targeted Regression"},
            {**base, "id": "TC-10", "title": "fallback", "impact_ids": ["bad"], "technique": "exploratory"},
        ]
        _, r = self.render_run([("form", {**RUN1, "cases": []})], plan={**PLAN1, "cases": cases})
        res = section(r, "Results")
        self.assertEqual(
            [row(res, f"TC-{n}")[2] for n in range(1, 11)],
            [
                "Impact trace (IMP-1, IMP-2)",
                "Impact trace (IMP-3)",
                "Defensive invariant / past defect history",
                "Defensive invariant / past defect history",
                "Defensive invariant / past defect history",
                "Defensive invariant / past defect history",
                "Targeted regression (existing behavior)",
                "Targeted regression (existing behavior)",
                "Targeted regression (existing behavior)",
                "Test plan / general QA heuristic",
            ],
        )

    def test_the_five_statuses_and_their_aliases_read_alike_in_the_report_and_the_comment(self):
        cases = [{"id": f"TC-{n}", "ticket": "PROJ-1", "title": f"t{n}", "route": "/form"} for n in range(1, 8)]
        said = ["PASS", "FAIL", "BLOCKED", "NOT_RUN", "QUESTION", "INCONCLUSIVE", "not executed"]
        run = {**RUN1, "cases": [{"id": f"TC-{n}", "status": s, "actual": "x"} for n, s in enumerate(said, 1)]}
        d, r = self.render_run([("form", run)], plan={**PLAN1_ANSWERED, "cases": cases})
        res = section(r, "Results")
        words = ["PASS", "FAIL", "BLOCKED", "NOT EXECUTED", "INCONCLUSIVE", "INCONCLUSIVE", "NOT EXECUTED"]
        self.assertEqual([row(res, f"TC-{n}")[5] for n in range(1, 8)], words)
        self.assertEqual(
            [row(res, s)[1] for s in ("Passed", "Failed", "Blocked", "Inconclusive", "Not Executed", "Total")],
            ["1", "1", "1", "2", "2", "7"],
        )
        comment = (d / "jira-comment.txt").read_text()
        for n, word in enumerate(words, 1):
            self.assertIn(f"- **TC-{n}** `[{word}]`", comment)
        self.assertIn("**QA Status:** Failed (1/7)", comment)
        self.assertIn("**Failed** (1/7 test cases passed)", r)


class FindingsSection(Rendering):
    """Findings: one entry per bug with eleven fields, read from its draft; a cause is never stated as fact."""

    def test_a_drafts_parts_fill_the_finding(self):
        draft = report_sections.parse_bug_draft
        self.config()
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED)
        (d / "bugs/BUG-1.md").write_text(NOTES_DRAFT)
        p = draft(d / "bugs/BUG-1.md")
        self.assertEqual(
            (p.title, p.steps, p.expected, p.actual, p.impact, p.notes, p.repro),
            (
                "Speed accepts 131",
                ["Open https://qa.example/form", "Type 131", "Save"],
                "An error",
                "Saved",
                "Wrong data.",
                "The check compares with > instead of >=.",
                "2/2",
            ),
        )
        empty = draft(d / "bugs/none.md")
        self.assertEqual((empty.title, empty.steps, empty.notes), ("", [], ""))

    def test_eleven_fields_and_root_cause_discipline(self):
        bug = {**RUN_FORM["bugs"][0]}
        run = {
            **RUN_FORM,
            "bugs": [
                bug,
                {"route": "/form", "title": "Toast flickers", "severity": "LOW", "classification": "SUSPECTED"},
            ],
        }
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text(NOTES_DRAFT)
        (d / "repro/BUG-1.spec.ts").write_text(GOOD_SPEC)
        report.write_report(d)
        f = section((d / "REPORT.md").read_text(), "Findings")
        first = f.split("### Toast flickers")[0]
        self.assertEqual(
            re.findall(r"(?m)^- \*\*([A-Za-z ]+):\*\*", first),
            [
                "Classification",
                "Severity",
                "Confidence",
                "Description",
                "Expected Behavior",
                "Actual Behavior",
                "Impact",
                "Root Cause",
                "Reproduction Steps",
                "Evidence",
                "Recommendation",
            ],
        )
        self.assertIn(
            "- **Root Cause:** Suspected: The check compares with &gt;".replace("&gt;", ">") + " instead of >=.\n",
            first,
        )
        self.assertIn("- **Reproduction Steps:**\n  1. Open https://qa.example/form\n  2. Type 131\n  3. Save\n", first)
        self.assertIn(
            "- **Recommendation:** Fix it, then retest TC-2 and keep its repro spec as a regression test.\n", first
        )
        second = f.split("### Toast flickers")[1]
        self.assertIn("- **Classification:** Suspected defect\n", second)
        self.assertIn("- **Confidence:** Low\n", second)
        self.assertIn(
            "- **Root Cause:** Undetermined (black-box QA testing; developer investigation required)\n", second
        )
        self.assertIn("- **Recommendation:** Reproduce it from a clean state", second)
        self.assertNotIn("acli", f)

    def test_a_drafts_ids_are_the_ones_the_report_shows(self):
        """A draft's Oracle line names AC-2 and its steps TC-2 (references/bug-draft.md): Findings shows them as
        written, as every other section does (found by the plan audit, 2026-12-02)."""
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN_FORM)])
        (d / "bugs/BUG-1.md").write_text(
            NOTES_DRAFT.replace("1. Open", "1. As in TC-2, open").replace(
                "## Expected\nAn error", '## Expected\nAn error — **Oracle:** AC-2: "Rejects 131"'
            )
        )
        report.write_report(d)
        f = section((d / "REPORT.md").read_text(), "Findings")
        self.assertIn('- **Expected Behavior:** An error — **Oracle:** AC-2: "Rejects 131"\n', f)
        self.assertIn("  1. As in TC-2, open https://qa.example/form\n", f)
        self.assertNotRegex(f, r"\b(?:TC|AC)-0")  # no padded form beside them

    def test_a_clean_run_has_no_findings(self):
        _, r = self.render_run([("form", RUN1)], plan=PLAN1_ANSWERED)
        self.assertIsNone(section(r, "Findings"))


class SourceAnalysis(Rendering):
    """Source Code Analysis only when the plan holds one: never made up from the code map on a black-box run."""

    def test_a_black_box_run_has_none_and_a_plan_with_one_shows_it(self):
        from qa_sdet import codemap

        core.connect().close()
        with mock.patch.object(codemap, "sharing_pages", return_value={"/zones"}):
            _, r = self.render_run([("form", RUN1)], plan=PLAN1_ANSWERED)
        self.assertIsNone(section(r, "Source Code Analysis"))
        self.assertIsNotNone(section(r, "Regression Impact Assessment"))  # the code map was read
        sa = {
            "revision": "main@abc1234",
            "summary": "Checked twice.",
            "components": [
                {
                    "component": "SpeedField",
                    "location": "src/speed.js:12",
                    "responsibility": "input",
                    "observations": "max 130",
                }
            ],
            "execution_flow": "The form posts, the API validates.",
            "observations": [
                {"status": "hypothesis", "text": "Rounding happens client side"},
                {"status": "confirmed", "text": "The API rejects 131"},
            ],
        }
        _, r = self.render_run([("form", RUN1)], plan={**PLAN1_ANSWERED, "source_analysis": sa})
        src = section(r, "Source Code Analysis")
        self.assertIn("Source inspected at revision main@abc1234. Checked twice.", src)
        self.assertEqual(row(src, "SpeedField"), ["SpeedField", "src/speed.js:12", "input", "max 130"])
        self.assertIn("### Execution Flow\n\nThe form posts, the API validates.", src)
        self.assertIn(
            "### Technical Observations\n\n- Hypothesis: Rounding happens client side\n- Confirmed: The API rejects 131",
            src,
        )
        self.assertIn("source code analysis", section(r, "Methodology"))


class QuestionsSection(Rendering):
    """Questions for the Team: a living record of every question, with its current assumption and its resolution."""

    def test_assumption_and_resolution_are_shown(self):
        plan = {
            **PLAN1,
            "questions": [
                {"text": "Q1 [BLOCKING] Is 0 a valid speed?", "assumption": "0 is valid"},
                {"text": "Q2 [LOW] Units?", "status": "resolved", "answer": "km/h", "resolution_impact": "TC-1 stands"},
            ],
        }
        _, r = self.render_run([("form", {**RUN1, "questions": []})], plan=plan)
        qs = section(r, "Questions for the Team")
        self.assertIn(
            "### Q1\n\n- **Question:** Is 0 a valid speed? (raised in test plan)\n"
            "- **Status:** Open (Blocking)\n- **Current Assumption:** 0 is valid\n- **Resolution:** Pending\n",
            qs,
        )
        self.assertIn(
            "- **Status:** Resolved\n- **Current Assumption:** None — pending team clarification\n- **Resolution:** km/h; Impact: TC-1 stands",
            qs,
        )
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Inconclusive"])
        self.assertIn("Open blocking questions: Q1.", r)

    def test_no_question_and_no_inconclusive_case_leaves_the_section_out(self):
        _, r = self.render_run([("form", {**RUN1, "questions": []})], plan={**PLAN1, "questions": []})
        self.assertIsNone(section(r, "Questions for the Team"))


class OptionalSections(Rendering):
    """Regression Impact Assessment and Test Data and Environment Changes, from their data."""

    def test_explicit_regression_rows_and_their_coverage(self):
        said = [
            {"area": "/zones list", "reason": "shares the speed rule", "risk": "high", "coverage_status": "verified"},
            {"area": "/map"},
        ]
        _, r = self.render_run([("form", RUN1)], plan={**PLAN1_ANSWERED, "regression_impact": said})
        reg = section(r, "Regression Impact Assessment")
        self.assertEqual(row(reg, "/zones list"), ["/zones list", "shares the speed rule", "High", "Verified"])
        self.assertEqual(row(reg, "/map"), ["/map", "—", "Medium", "Not Verified"])
        self.assertIn("Not verified on this build: /map.", reg)


class JiraLinks(Rendering):
    """The Overview's ticket key links to Jira only under a valid jiraBaseUrl."""

    def test_the_key_links_only_under_a_valid_base_url(self):
        for base, want in (
            ("https://your-org.atlassian.net", "[PROJ-1](https://your-org.atlassian.net/browse/PROJ-1)"),
            ("https://your-org.atlassian.net/browse/", "[PROJ-1](https://your-org.atlassian.net/browse/PROJ-1)"),
            (None, "PROJ-1"),
            ("javascript:alert(1)", "PROJ-1"),
            ("https://x.example/a)(b", "PROJ-1"),
            ("https://user:pw@x.example", "PROJ-1"),
        ):
            with self.subTest(base=base):
                self.config(**({"jiraBaseUrl": base} if base else {}))
                d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
                r = report.render_report(d)
                self.assertEqual(row(r, "Ticket"), ["Ticket", want])
                self.assertNotIn("javascript", r)
                self.assertEqual(spacing_problems(r), [])


class Validation(Rendering):
    """report.validate_report_artifacts (agent text and files on disk) and report_invariants (the renderer's structure,
    the tests' check since 0.37): [] on every clean render, one named issue for each planted defect; the runtime ones
    surface in the handoff and the plugin log."""

    def rendered(self):
        from qa_sdet import results

        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1_FAIL)])
        (d / "evidence/TC-2.png").write_bytes(b"png")
        report.write_report(d)
        rep = report._gather(d, core.config(), results.load_run(d))
        return d, rep, (d / "REPORT.md").read_text()

    def test_a_clean_render_has_no_issue_and_each_defect_is_named(self):
        d, rep, r = self.rendered()
        runtime = lambda text: report.validate_report_artifacts(rep, text, rep.drafts, rep.evidence)
        check = lambda text, drafts=None: report_invariants.issues(rep, text, drafts or rep.drafts)
        self.assertEqual((runtime(r), check(r)), ([], []))
        at_runtime = {
            "uncited file": (
                r.replace("[screenshot](evidence/TC-2.png)", "[screenshot](evidence/x.png)"),
                "evidence/x.png is cited but is no evidence file",
            ),
            "placeholder": (r.replace("Reject 131", "[Scenario]", 1), "unfilled placeholder: [Scenario]"),
            "command": (r + "\nacli jira workitem create --project PROJ\n", "holds a command (acli jira"),
            "secret": (r + "\nAuthorization: Bearer abcdefghijklmnopqrst\n", "REPORT.md holds a secret-shaped value"),
        }
        for name, (text, said) in at_runtime.items():
            with self.subTest(name):
                self.assertTrue(any(said in x for x in runtime(text)), runtime(text))
        structure = {
            "uncited": (
                r.replace("[evidence/TC-2.png](evidence/TC-2.png)", "evidence/TC-2.png"),
                "evidence/TC-2.png is cited but missing from Supporting Evidence",
            ),
            "count": (r.replace("| Failed | 1 |", "| Failed | 2 |"), "Results Summary"),
            "outcome": (r.replace("| Outcome | Failed |", "| Outcome | Passed |"), "Overview Outcome is not Failed"),
            "disposition": (
                "\n".join(x for x in r.splitlines() if not x.startswith("| Recommended Disposition |")),
                "the Overview gives no Outcome or no Recommended Disposition",
            ),
            "numbering": (r.replace("## 2. Scope and", "## 3. Scope and"), "numbered out of sequence"),
        }
        for name, (text, said) in structure.items():
            with self.subTest(name):
                self.assertTrue(any(said in x for x in check(text)), check(text))
        comment = {"jira-comment.txt": rep.drafts["jira-comment.txt"].replace("Failed (1/2)", "Passed (2/2)")}
        self.assertTrue(
            any("jira-comment.txt says **QA Status:** Passed (2/2)" in x for x in check(r, comment)), check(r, comment)
        )
        self.assertEqual(
            runtime(r.replace("| Failed | 1 |", "| Failed | 2 |")), []
        )  # structure: not checked at runtime
        missing = report_sections.EvidenceItem(label="screenshot", desc="x", rel="evidence/TC-2.png")
        (d / "evidence/TC-2.png").write_bytes(b"")
        self.assertIn(
            "evidence/TC-2.png is missing or empty",
            report.validate_report_artifacts(rep, r, rep.drafts, [missing]),
        )

    def test_a_passed_outcome_over_an_open_blocking_question_is_named(self):
        _, rep, r = self.rendered()
        rep.folder.plan = {**rep.folder.plan, "questions": ["Q1 [BLOCKING] Is 0 valid?"]}
        text = r.replace("| Outcome | Failed |", "| Outcome | Passed |").replace(
            "**Overall Outcome:** Failed", "**Overall Outcome:** Passed"
        )
        issues = report_invariants.issues(rep, text, {})
        self.assertIn("the outcome is Passed (Reopen) despite an open blocking question", issues)

    def lock_free_at_each_notice(self, run_dir):
        """write_report_with_handoff on run_dir, noting at each plugin-log notice whether qa-out's lock was free (the
        log's writer takes it too: held by the report, each notice would wait a second on it)."""
        import fcntl

        from qa_sdet import plugin_log

        free, notice = [], plugin_log.notice

        def check(*a, **kw):
            fd = os.open(core.qa_out_of(run_dir), os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(True)
            except BlockingIOError:
                free.append(False)
            finally:
                os.close(fd)
            return notice(*a, **kw)

        with mock.patch.object(plugin_log, "notice", check):
            out = report.write_report_with_handoff(run_dir)
        return out, free

    def test_issues_go_in_the_handoff_and_the_plugin_log(self):
        plan = {**PLAN1_ANSWERED, "cases": [{**PLAN1["cases"][0], "title": "[Scenario]"}, PLAN1["cases"][1]]}
        d = self.rundir("tickets/PROJ-1", plan=plan, runs=[("form", RUN1)])  # a template placeholder left in a case
        (path, handoff), free = self.lock_free_at_each_notice(d)
        self.assertEqual(free, [True])  # its notice never waits on the report's own qa-out lock
        self.assertIn(
            "## Report validation warnings\n\n- REPORT.md holds an unfilled placeholder: [Scenario]\n"
            "- jira-comment.txt holds an unfilled placeholder: [Scenario]\n",
            handoff,
        )  # each placeholder once per file, however often it shows
        self.assertIn("[Scenario]", path.read_text())  # said, not hidden: the report is still written
        log = [json.loads(x) for x in (self.proj / "qa-out/plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(
            [(e["kind"], e["issues"]) for e in log if e.get("kind") == "report_validation"], [("report_validation", 2)]
        )

        self.assertIn("## Report validation warnings", report.handoff_digest(handoff))  # teardown prints them too

    def test_a_failed_render_or_history_is_noticed_outside_the_lock(self):
        d = self.rundir("runs/2026-12-01-form", plan=PLAN1, runs=[("form", RUN1)])
        with (
            mock.patch.object(report, "render_report_bundle", side_effect=ValueError("boom")),
            mock.patch.object(report.results, "folder_results", side_effect=KeyError("history")),
        ):
            _, free = self.lock_free_at_each_notice(d)
        self.assertEqual(free, [True, True])  # history_error and report_error


if __name__ == "__main__":
    unittest.main()


class ImpactMap(Rendering):
    """plan.json's impact_map (references/planning.md): each impacted area's coverage from its cases' results."""

    def plan(self, kind="ticket", impact=None):
        cases = [*PLAN1["cases"], {"id": "TC-3", "ticket": "PROJ-1", "title": "List", "route": "/list"}]
        impact = impact or [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "dependency_kind": "direct", "risk": "High",
             "relationship": "The form saves the limit", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Limit validation", "dependency_kind": "upstream", "risk": "High",
             "relationship": "Shared rule", "covering_cases": ["TC-2"]},
            {"id": "IMP-3", "area": "Zone list", "route": "/list", "dependency_kind": "downstream", "risk": "Medium",
             "relationship": "Shows the saved limit", "covering_cases": ["TC-3"]},
            {"id": "IMP-4", "area": "Billing export", "dependency_kind": "indirect", "risk": "Low",
             "relationship": "Reads limits nightly", "covering_cases": [], "exclusion_reason": "needs production data"},
            {"id": "IMP-5", "area": "Reports", "route": "/reports", "dependency_kind": "transitive", "risk": "Medium",
             "relationship": "Sums limits", "covering_cases": []},
        ]  # fmt: skip
        source = {
            "summary": "Traced the limit from the form to the list.",
            "circular_dependencies": ["zones -> limits -> zones"],
            "inaccessible_areas": ["the billing service (no repo)"],
            "uncertain_areas": ["the cache's time to live"],
            "memory_verified": "the code map matched the source at HEAD",
        }
        return {**PLAN1_ANSWERED, "kind": kind, "cases": cases, "impact_map": impact, "source_analysis": source}

    def test_each_impacted_area_shows_its_cases_outcome_and_the_traces_limits(self):
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"},
                                 {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"},
                                 {"id": "TC-3", "status": "BLOCKED", "notes": "no zone"}],
               "bugs": [{"route": "/form", "title": "Saves 131", "severity": "HIGH", "classification": "CONFIRMED"}]}  # fmt: skip
        _, r = self.render_run([("form", run)], plan=self.plan())
        impact = section(r, "Regression Impact Assessment")
        for imp, cov in (("IMP-1", "Verified"), ("IMP-2", "Failed"), ("IMP-3", "Blocked"), ("IMP-4", "Excluded"),
                         ("IMP-5", "Uncovered")):  # fmt: skip
            line = next(x for x in impact.splitlines() if imp in x)
            self.assertTrue(line.rstrip().endswith(f"| {cov} |"), line)
        self.assertIn("needs production data", impact)
        self.assertIn("TC-1", next(x for x in impact.splitlines() if "IMP-1" in x))
        source = section(r, "Source Code Analysis")
        for said in ("zones -> limits -> zones", "the billing service (no repo)", "the cache's time to live",
                     "the code map matched the source at HEAD"):  # fmt: skip
            self.assertIn(said, source)
        limits = section(r, "Coverage and Limitations")
        self.assertIn("IMP-5 (Reports) has no covering test case and no exclusion reason.", limits)
        self.assertNotIn("IMP-4 (", limits)
        self.assertIn("the billing service (no repo)", limits)

    def test_only_a_case_on_its_route_verifies_an_affected_location_and_the_count_says_n_of_m(self):
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Limit rule", "covering_cases": ["TC-2"]},  # no route: an older plan's entry
            {"id": "IMP-3", "area": "Zone list", "route": "/list", "covering_cases": ["TC-3"]},
            {"id": "IMP-4", "area": "Zones", "route": "/zones", "covering_cases": ["TC-1"]},  # TC-1 runs on /form
            {"id": "IMP-5", "area": "Reports", "route": "/reports", "covering_cases": ["TC-1", "TC-3"]},
        ]
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"},
                                 {"id": "TC-3", "status": "PASS"}]}  # fmt: skip
        _, r = self.render_run([("form", run)], plan=self.plan(impact=impact))
        impact_text = section(r, "Regression Impact Assessment")
        line = lambda imp: next(x for x in impact_text.splitlines() if f"| {imp} " in x)
        for imp, cov in (("IMP-1", "Verified"), ("IMP-2", "Verified"), ("IMP-3", "Verified"), ("IMP-4", "Uncovered"),
                         ("IMP-5", "Uncovered")):  # fmt: skip
            self.assertTrue(line(imp).rstrip().endswith(f"| {cov} |"), line(imp))
        self.assertIn("off its route: TC-1", line("IMP-4"))
        self.assertNotIn("covered by", line("IMP-4"))
        self.assertIn("Impact coverage: 3 of 5 affected locations verified on their route.", impact_text)
        limits = section(r, "Coverage and Limitations")
        self.assertIn("IMP-4 (Zones) has no test case on its route (/zones) and no exclusion reason.", limits)
        self.assertNotIn("IMP-1 (", limits)

    def test_an_affected_location_shows_its_component_what_a_user_should_see_and_what_it_needs(self):
        """references/planning.md, "Impact map": `component`, `expected` and `context` (text or a list) reach the
        reason cell; an entry without them (an older plan) keeps its row."""
        impact = self.plan()["impact_map"]
        impact[0] = {**impact[0], "component": "Pattern label badge", "expected": "Badge reads 'Zone pattern'",
                     "context": ["role editor", "agency North"]}  # fmt: skip
        _, r = self.render_run([("form", RUN1)], plan=self.plan(impact=impact))
        rows = section(r, "Regression Impact Assessment").splitlines()
        self.assertIn(
            "| IMP-1 Speed form (/form) | direct: The form saves the limit; component: Pattern label badge; "
            "expected: Badge reads 'Zone pattern'; context: role editor; agency North; covered by TC-1 |",
            next(x for x in rows if "IMP-1" in x),
        )
        self.assertIn(
            "| IMP-3 Zone list (/list) | downstream: Shows the saved limit; covered by TC-3 |",
            next(x for x in rows if "IMP-3" in x),
        )

    def test_an_unrun_plan_or_an_analysis_shows_its_areas_not_verified_and_asks_no_cases_of_an_analysis(self):
        d, r = self.render_run([], plan=self.plan(kind="plan"))
        impact = section(r, "Regression Impact Assessment")
        self.assertTrue(next(x for x in impact.splitlines() if "IMP-1" in x).rstrip().endswith("| Not Verified |"))
        self.assertIn("IMP-5 (Reports) has no covering test case", section(r, "Coverage and Limitations"))
        analysis = {**self.plan(kind="analysis"), "cases": []}
        for x in analysis["impact_map"]:
            x["covering_cases"] = []
        d, r = self.render_run([], plan=analysis)
        impact = section(r, "Regression Impact Assessment")
        self.assertTrue(next(x for x in impact.splitlines() if "IMP-5" in x).rstrip().endswith("| Not Verified |"))
        self.assertNotIn("no covering test case", r)  # an analysis has no cases yet
        self.assertNotIn(
            "IMP-",
            self.handoff(d).split("Report validation warnings")[-1]
            if "Report validation warnings" in self.handoff(d)
            else "",
        )

    def test_the_handoff_warns_of_an_impacted_area_with_no_case_and_no_reason(self):
        d, _ = self.render_run([("form", RUN1)], plan=self.plan())
        h = self.handoff(d)
        self.assertIn("IMP-5", h)
        self.assertIn("no covering case and no exclusion_reason", h)

    def test_a_shared_endpoints_page_the_impact_map_names_is_listed_once(self):
        impact = [{"id": "IMP-1", "area": "Reports page", "route": "/reports", "dependency_kind": "downstream",
                   "risk": "Medium", "relationship": "Same endpoint", "covering_cases": ["TC-1"]}]  # fmt: skip
        real = report._db_report_context
        shared = lambda routes: (lambda got: (got[0], {"/form": ["/reports", "/list"]}, got[2]))(real(routes))
        with mock.patch.object(report, "_db_report_context", side_effect=shared):
            _, r = self.render_run([("form", RUN1)], plan=self.plan(impact=impact))
        rows = section(r, "Regression Impact Assessment").splitlines()
        # its impact row, not the code map's again (TC-1 runs on /form: the note below the table names it unverified)
        self.assertEqual(len([x for x in rows if x.startswith("|") and "/reports" in x]), 1)
        self.assertTrue(any(x.startswith("| /list |") for x in rows))

    def test_out_of_scope_findings_render_in_source_analysis_without_affecting_limitations_or_verdict(self):
        note = "Pre-existing rounding bug in /billing widget (outside this ticket)"
        plan = {**PLAN1_ANSWERED, "source_analysis": {"out_of_scope_findings": [note]}}
        _, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertEqual(row(r, "Outcome"), ["Outcome", "Passed"])
        source = section(r, "Source Code Analysis")
        self.assertIn("### Dependency Notes", source)
        self.assertIn(f"- Out-of-scope observation (not part of this ticket's scope): {note}", source)
        limits = section(r, "Coverage and Limitations")
        self.assertNotIn(note, limits)
        self.assertNotIn("Out-of-scope observation", limits)


class DiscoveryGaps(Rendering):
    """Discovery gaps (GLOSSARY): the places the plan's dependency trace could not follow or confirm, listed in Coverage
    and Limitations apart from what the cases covered; any open one caps the report's Confidence at Medium."""

    RUN = {**RUN1, "cases": [{**c, "evidence_error": "no screenshot tool"} for c in RUN1["cases"]]}  # High without gaps
    GAPS = {
        "inaccessible_areas": ["the billing service (no repo)"],
        "uncertain_areas": ["the cache's time to live"],
        "memory_corrections": ["the code map put the zone list on /zones; it is on /list"],
    }

    def render(self, source=None, runs=None, **plan):
        plan = {**PLAN1_ANSWERED, **plan, **({"source_analysis": source} if source is not None else {})}
        return self.render_run([("form", self.RUN)] if runs is None else runs, plan=plan)[1]

    def test_the_plans_inaccessible_and_uncertain_areas_and_memory_corrections_are_listed(self):
        r = self.render({"summary": "Traced the limit.", **self.GAPS})
        gaps = section(r, "Discovery Gaps")
        self.assertIsNotNone(gaps)
        self.assertIn("### Discovery Gaps", section(r, "Coverage and Limitations"))
        for line in (
            "- Not traced (inaccessible): the billing service (no repo).",
            "- Uncertain: the cache's time to live.",
            "- Memory corrected: the code map put the zone list on /zones; it is on /list.",
        ):
            self.assertIn(line, gaps)
        self.assertEqual(section(r, "Coverage and Limitations").count("the cache's time to live"), 1)  # listed once

    def test_any_open_gap_caps_a_high_confidence_at_medium(self):
        self.assertEqual(row(self.render(), "Confidence"), ["Confidence", "High"])
        for key, lines in self.GAPS.items():
            with self.subTest(key):
                r = self.render({key: lines})
                self.assertEqual(row(r, "Confidence"), ["Confidence", "Medium"])
                self.assertEqual(row(r, "Outcome"), ["Outcome", "Passed"])  # the verdict is not the trace's

    def test_a_plan_with_no_gap_keeps_its_confidence_and_lists_none(self):
        notes = {
            "summary": "Traced the limit.",
            "circular_dependencies": ["zones -> limits -> zones"],
            "memory_verified": "the code map matched the source at HEAD",
            "out_of_scope_findings": ["a rounding bug in /billing"],
        }
        bare = self.render()
        for r in (bare, self.render(notes)):
            self.assertEqual(row(r, "Confidence"), ["Confidence", "High"])
            self.assertNotIn("Discovery Gaps", r)
        self.assertEqual(
            section(self.render(notes), "Coverage and Limitations"), section(bare, "Coverage and Limitations")
        )

    def test_a_gap_caps_confidence_but_never_raises_a_low_one(self):
        r = self.render(self.GAPS, runs=[], kind="plan")
        self.assertEqual(row(r, "Confidence"), ["Confidence", "Low"])
        self.assertIn("- Uncertain: the cache's time to live.", section(r, "Discovery Gaps"))

    def test_a_new_gap_source_is_listed_and_caps_confidence_with_no_other_report_change(self):
        later = {("finder", "unresolved"): "Not followed by the finder"}
        with mock.patch.dict(report_sections.GAP_SOURCES, later):
            r = self.render(finder={"unresolved": ["import(widgetName) in ReportsPage.jsx"]})
        self.assertIn(
            "- Not followed by the finder: import(widgetName) in ReportsPage.jsx.", section(r, "Discovery Gaps")
        )
        self.assertEqual(row(r, "Confidence"), ["Confidence", "Medium"])

    def test_a_traced_plan_without_saved_finder_output_lists_it_as_a_gap(self):  # issue 9, ADR 0013
        """A plan with an impact map was traced; with no .data/consumers.json (made before the finder existed, or
        without `--save`) nothing cross-checked the trace. A plan with no impact map (--no-trace) expects none."""
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "exclusion_reason": "the ticket's own page"}]
        d, r = self.render_run([("form", self.RUN)], plan={**PLAN1_ANSWERED, "impact_map": impact})
        self.assertEqual(
            section(r, "Discovery Gaps").strip().splitlines()[-1],
            "- Not cross-checked by the consumer finder: no saved finder output (.data/consumers.json).",
        )
        self.assertEqual(row(r, "Confidence"), ["Confidence", "Medium"])
        (d / ".data/consumers.json").write_text(json.dumps({"routes": [], "unresolved": []}))
        self.assertEqual(cli("report", str(d))[0], 0)
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("Discovery Gaps", r)
        self.assertEqual(row(r, "Confidence"), ["Confidence", "High"])
        explore = self.render(kind="explore", impact_map=impact)
        self.assertNotIn("Discovery Gaps", explore)  # a bug hunt traces nothing

    def test_ruled_out_routes_are_listed_with_their_reasons_and_cap_nothing(self):  # issue 8, ADR 0014
        d = self.rundir("2026-11-23-PROJ-1", runs=[("form", self.RUN)])
        ruled = [
            {"route": "/billing/", "reason": "shares only the Button primitive"},
            {"route": "/admin"},  # no reason: rules nothing out, the plan lint says so
            {"route": "/help", "reason": "imports the  layout wrapper, not the label."},
        ]
        bare = self.render()
        for source, want in (({"summary": "x"}, None), ({"ruled_out": ruled}, True)):
            with self.subTest(want):
                (d / ".data/plan.json").write_text(json.dumps({**PLAN1_ANSWERED, "source_analysis": source}))
                self.assertEqual(cli("report", str(d))[0], 0)
                r = (d / "REPORT.md").read_text()
                self.assertEqual(row(r, "Confidence"), ["Confidence", "High"])  # a ruled-out route is no gap
                if not want:
                    self.assertNotIn("Ruled-out Routes", r)
                    self.assertEqual(section(r, "Coverage and Limitations"), section(bare, "Coverage and Limitations"))
                    continue
                self.assertIn("### Ruled-out Routes", section(r, "Coverage and Limitations"))
                self.assertEqual(
                    section(r, "Ruled-out Routes").strip().splitlines(),
                    [
                        "Routes the consumer finder reached that the dependency trace ruled out: no case covers them.",
                        "",
                        "- /billing: shares only the Button primitive.",
                        "- /help: imports the layout wrapper, not the label.",
                    ],
                )

    def test_the_handoff_names_a_finder_route_the_plan_leaves_unaccounted(self):
        d, _ = self.render_run([("form", self.RUN)], plan=PLAN1_ANSWERED)
        (d / ".data/consumers.json").write_text(json.dumps({"routes": [{"route": "/reports", "component": "Reports"}]}))
        self.assertIn("- the consumer finder reached /reports (Reports), which is neither", self.handoff(d))

    def test_the_structure_check_names_a_high_confidence_over_a_listed_gap(self):
        from qa_sdet import results

        d, r = self.render_run([("form", self.RUN)], plan={**PLAN1_ANSWERED, "source_analysis": self.GAPS})
        rep = report._gather(d, core.config(), results.load_run(d))
        high = r.replace("| Confidence | Medium |", "| Confidence | High |")
        self.assertIn(
            "Coverage and Limitations lists discovery gaps, but Confidence is High",
            report_invariants.issues(rep, high, rep.drafts),
        )
