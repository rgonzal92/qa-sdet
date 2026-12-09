"""REPORT.md (the stakeholder report), its operator handoff and the run index (qa_sdet.report): what each says, the
report's adaptive sections, its validation, its layout and its escaping."""

import fcntl
import json
import os
import re
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import report_invariants

from support import (
    GOOD_SPEC,
    PLAN,
    PLAN1,
    PLAN1_ANSWERED,
    ROOT,
    RUN1,
    RUN_FORM,
    RUN_LIST,
    Base,
    Rendering,
    cli,
    good_draft,
    png,
    section,
    sections,
    spacing_problems,
)

from qa_sdet import (
    cards,
    core,
    impact_map,
    inbox,
    ingest,
    jira_dups,
    report,
    report_blocks,
    report_sections,
    results,
    run_folder,
)

RUN1_FAIL = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}


def row(text, first):
    """The table row of `text` whose first cell is `first`, as its cells."""
    line = next(x for x in text.splitlines() if x.startswith(f"| {first} "))
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]


class Report(Base):
    """REPORT.md, its handoff and the index as a whole: report kinds, odd input and the run index."""

    def test_ticket_report_two_tickets_two_routes(self):
        d = self.rundir(plan=PLAN, runs=[("form", RUN_FORM), ("list", RUN_LIST)])
        (d / "bugs/BUG-1.md").write_text("x")
        (d / "bugs/BUG-2.md").write_text("x")
        (d / "evidence/BUG-1.png").write_bytes(png())
        code, out, _ = cli("report", str(d))
        self.assertEqual((code, out.strip()), (0, str(d / "REPORT.md")))
        r = (d / "REPORT.md").read_text()
        self.assertTrue(r.startswith("# PROJ-1, PROJ-2\n\n**FAILED** · "), r)  # the worst ticket's
        self.assertEqual(
            sections(r),
            [
                "What to do next",
                "Acceptance criteria: PROJ-1",
                "Tests: PROJ-1",
                "Acceptance criteria: PROJ-2",
                "Tests: PROJ-2",
                "Bugs",
                "Questions",
                "Not checked",
            ],
        )
        self.assertIn("1. Fix BUG-1 (Speed accepts 131), then retest TC-2.\n", section(r, "What to do next"))
        one, two = r.split("## Tests: PROJ-1")[1].split("## Tests: PROJ-2")
        self.assertTrue(
            one.startswith("\n\n**FAILED** · 1 of 2 tests passed · Tested 2 of 2 ticket ACs\n\n"), one
        )  # each ticket's QA Status
        self.assertTrue(two.startswith("\n\n**BLOCKED** · 1 of 2 tests passed · Tested 1 of 1 ticket ACs\n\n"), two)
        self.assertEqual(row(one, "TC-1"), ["TC-1 Save 130 (AC-1)", "✅ Passed", "Saved.", "", ""])
        self.assertEqual(
            row(one, "TC-2"), ["TC-2 Reject 131 (AC-2)", "❌ Failed", "Error shown.", "131 saved. (BUG-1)", ""]
        )  # what the test expected beside what it saw
        self.assertEqual(row(two, "TC-4")[1:4:2], ["❓ Unclear", "Order of ties unspecified. See Q2."])
        asked = section(r, "Questions")  # beside other tickets, each names every ticket it counts for: untagged, all
        self.assertIn("- **Q1 (Low, PROJ-1, PROJ-2)** Is 0 a valid speed? Raised on /form.\n", asked)
        self.assertIn("- **Q2 (PROJ-2)** What should TC-4 (Ties) expect?", asked)
        table_end = one.index("| TC-2 ")
        self.assertIn(
            "\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n1. Open form\n", one[table_end:]
        )  # steps below the table
        bugs = section(r, "Bugs")
        self.assertIn("### BUG-1 Speed accepts 131 · HIGH · PROJ-1\n\nOn /form, found by TC-2.\n", bugs)
        self.assertIn("### BUG-2 Header misaligned · LOW · PROJ-2\n", bugs)
        self.assertIn("Files: [bug draft](bugs/BUG-1.md), [screenshot](evidence/BUG-1.png)\n", bugs)
        self.assertIn("- Not tested: Keyboard only: out of time\n", section(r, "Not checked"))
        self.assertIn("- Out of scope: PROJ-1: mobile\n", section(r, "Not checked"))  # the plan's out of scope
        gone = ("acli", "qa-mem", "## What to do\n", "possible duplicate", "History", "run-form.json", "rounding")
        for absent in gone:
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
            "3. Answer: Is 0 a valid speed? _(from /form)_\n4. Answer the question TC-4 raised: see Questions in "
            "REPORT.md.",
            h,
        )
        order = [h.index(x) for x in ("## What to do", "## PROJ-1", "### Bugs", "## PROJ-2")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(sorted(p.name for p in d.glob("JIRA*.md")), ["JIRA-PROJ-1.md", "JIRA-PROJ-2.md"])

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
        for absent in ("acli", "qa-mem bug-status", "## What to do\n", "possible duplicate", "## History"):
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
        self.assertIn("\n**FAILED** · ", r)
        self.assertIn("### Speed accepts 131 · HIGH\n\nOn /form, seen before.\n", r)
        handoff = report.render_handoff(d)
        self.assertIn("\n\n❌ FAIL · build 1.42 · ", handoff)
        self.assertIn("\n\nknown bug Speed accepts 131 HIGH\n\n", handoff)  # the reason, under the status line

    def test_nothing_run_yet(self):
        d = self.rundir(plan=PLAN)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertEqual(
            r.split("\n\n")[1:3],
            ["**Not tested yet** · test plan ready, 4 cases", "https://qa.example · Chrome · 2026-11-23"],
        )
        self.assertEqual(r.count("\n**Expected:** "), 4)  # every case, with no result
        for absent in ("NOT EXECUTED", "Actual", "Confidence", "Recommended", "Build", "| Result |", "## Bugs"):
            self.assertNotIn(absent, r)
        self.assertEqual(
            sections(r),
            [
                "Acceptance criteria: PROJ-1",
                "Tests: PROJ-1",
                "Acceptance criteria: PROJ-2",
                "Tests: PROJ-2",
                "Not checked",
            ],
        )  # the plan to review
        self.assertTrue(section(r, "Not checked").startswith("\n- Nothing has run yet.\n"))
        h = report.render_handoff(d)
        self.assertIn("- PROJ-1: ⏳ NOT STARTED — testing hasn't started yet\n", h)
        self.assertIn("⏳ NOT STARTED · build not run yet · 0 of 2 cases passed · no bugs", h)
        comments = sorted(d.glob("JIRA*.md"))  # the plan-stage comment of each ticket: no verdict yet
        self.assertEqual([p.name for p in comments], ["JIRA-PROJ-1.md", "JIRA-PROJ-2.md"])
        for p in comments:
            self.assertTrue(p.read_text().startswith("**QA Status:** Not tested yet — test plan ready\n\n2 cases "))
        self.assertNotIn("Post the Jira comment", h)  # optional, never a verdict to post
        self.assertIn("Optional: the test plan's Jira comments, [JIRA-PROJ-1.md](JIRA-PROJ-1.md), ", h)

    def test_empty_folder_and_broken_files(self):
        d = self.rundir("2026-11-20-x")
        r = report.render_report(d)
        self.assertIn("Nothing recorded yet", r)
        self.assertEqual(sections(r), ["What to do next"])  # an empty folder: what it lacks
        run_folder.plan(d).write_text("{nope")
        run_folder.run_file(d, "a").write_text("[1]")
        r = report.render_report(d)
        self.assertIn(
            "- run-a.json could not be read: its results are not counted.\n"
            "- Problem reading this folder: plan.json unreadable (JSONDecodeError).\n",
            section(r, "Not checked"),
        )
        self.assertIn("\n**Blocked** · ", r)
        problems = "- plan.json unreadable (JSONDecodeError)\n- run-a.json is not an object"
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
        self.assertTrue(r.startswith("# /form\n\n**Failed** · 1 bug\n"), r)  # a confirmed HIGH bug
        self.assertEqual(sections(r), ["What to do next", "Pages explored", "Bugs", "Questions", "Not checked"])
        self.assertEqual(section(r, "What to do next"), "\n1. Fix BUG-1 (Speed accepts 131).\n\n")
        self.assertEqual(section(r, "Pages explored"), "\n- /form (explored, completed): s.\n\n")
        self.assertIn("### BUG-1 Speed accepts 131 · HIGH\n", section(r, "Bugs"))
        h = report.render_handoff(d)
        self.assertEqual(h.split("\n\n")[1], "explore · 2026-11-23 · build 1.42 · /form COMPLETED · 1 bug")
        self.assertIn("1. Check the bug: BUG-1 Speed accepts 131 (HIGH)\n", h)  # no draft: nothing to file, no link
        self.assertIn(
            "## Bugs\n\n### BUG-1 Speed accepts 131 (HIGH, CONFIRMED)\n\n- Page /form\n- ⚠ no draft bugs/BUG-1.md", h
        )
        self.assertNotIn("History", r + h)

    def test_an_explorations_outcome_charter_modes_and_leads(self):
        """Found by audit: a minor bug made an exploration Partially Passed before an unfinished run could make it
        Inconclusive, a [LOW] question made it Inconclusive at Confidence High, routes already explored or
        spot-checked were listed as Not followed up, the charter was lost and the Summary asked for a sign-off."""
        bug = {"route": "/form", "title": "Label typo", "severity": "LOW", "classification": "CONFIRMED"}
        explore = {"run_id": "e1", "mode": "explore", "target": "/form", "build": "1", "status": "COMPLETED",
                   "summary": "looked", "questions": ["[LOW] Is the label meant to be lower case?"], "bugs": [bug],
                   "leads": [{"route": "/zones", "target": "Zone picker", "priority": "HIGH"},
                             {"route": "/other", "target": "Other picker"}]}  # fmt: skip
        spot = {"run_id": "s1", "mode": "spot-check", "target": "/zones", "build": "1", "status": "INCOMPLETE",
                "summary": "picker only"}  # fmt: skip
        plan = {"kind": "explore", "title": "/form", "objective": "date fields"}
        d = self.rundir("2026-12-06-explore-form", plan=plan, runs=[("form", explore), ("zones", spot)])
        r = report.render_report(d)
        self.assertTrue(r.startswith("# /form\n\n**Inconclusive** · "), r)
        explored = section(r, "Pages explored")
        self.assertIn("date fields", explored)
        self.assertIn("- /form (explored, completed): looked.", explored)
        self.assertIn("- /zones (spot-check, incomplete): picker only.", explored)
        self.assertIn("Not followed up: /other", section(r, "Not checked"))
        self.assertNotIn("Not followed up: /zones", section(r, "Not checked"))
        self.assertNotIn("sign-off", r)
        run_folder.run_file(d, "zones").write_text(json.dumps({**spot, "status": "COMPLETED"}))
        r = report.render_report(d)
        self.assertTrue(r.startswith("# /form\n\n**Partially Passed** · "), r)  # a [LOW] question: no Inconclusive

    def test_a_traced_exploration_lists_its_affected_locations(self):
        impact = [
            {"id": "IMP-1", "area": "Zones", "route": "/zones", "component": "Zone picker",
             "expected": "lists active zones only", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "component": "Zone filter",
             "exclusion_reason": "needs a record id"},
        ]  # fmt: skip
        cases = [{"id": "TC-1", "route": "/zones", "title": "Picker", "steps": ["Open"], "expected": "x",
                  "priority": "P1", "impact_ids": ["IMP-1"]}]  # fmt: skip
        plan = {"kind": "explore", "title": "/form", "impact_map": impact, "cases": cases}
        spot = {"run_id": "s1", "mode": "spot-check", "target": "/zones", "build": "1", "status": "COMPLETED",
                "summary": "picker ok", "cases": [{"id": "TC-1", "status": "PASS", "actual": "active only"}]}  # fmt: skip
        d = self.rundir("2026-12-06-explore-form-2", plan=plan, runs=[("zones", spot)])
        r = report.render_report(d)
        self.assertEqual(row(section(r, "Tests"), "TC-1")[:2], ["TC-1 Picker (Zones, Zone picker)", "✅ Passed"])
        self.assertIn(
            "- Checked 1 of 2 places the change touches.\n- Reports, Zone filter: left out: needs a record id.\n",
            section(r, "Not checked"),
        )

    def test_plan_kind(self):
        d = self.rundir("2026-11-23-plan-PROJ-1", plan={**PLAN, "kind": "plan"})
        r = report.render_report(d)
        self.assertTrue(r.startswith("# PROJ-1, PROJ-2\n\n**Not tested yet** · test plan ready, 4 cases\n"), r)
        self.assertNotIn("| Test |", r)  # no results table before a run
        self.assertEqual(
            section(r, "Acceptance criteria: PROJ-1"),
            "\n- **AC-1** Saves 0-130. Tested by TC-1.\n- **AC-2** Rejects 131. Tested by TC-2.\n\n",
        )  # before a run: no result, the tests that will check each
        self.assertEqual(
            sections(r),
            [
                "Acceptance criteria: PROJ-1",
                "Tests: PROJ-1",
                "Acceptance criteria: PROJ-2",
                "Tests: PROJ-2",
                "Not checked",
            ],
        )
        self.assertIn(
            "\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n1. Open form\n", section(r, "Tests")
        )  # its steps to review
        self.assertTrue(section(r, "Not checked").startswith("\n- Nothing has run yet.\n"))
        for absent in ("PASS", "What to do", "JIRA.md", "jira-comment", "Confidence", "NOT EXECUTED"):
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
        self.assertTrue(report.render_report(one).startswith("# PROJ-1 — Speed limit form\n\n"))
        self.assertEqual(
            report.render_handoff(one).rstrip("\n").split("\n\n"),
            [
                "# QA handoff — PROJ-1: Speed limit form",
                "plan · 2026-11-23 · not run yet · 2 cases",
                "Optional: the test plan's Jira comment, [JIRA.md](JIRA.md), says what the plan covers"
                " and what to answer before testing, with no verdict. To post it, run the block below.",
                f"```sh\nacli jira workitem comment create --key PROJ-1 --body-file {one.resolve() / 'JIRA.md'}\n```",
            ],
        )

    def test_analysis_kind(self):
        acs = [{"id": "AC-1", "text": "Saves 0-130", "route": "/form"}, {"id": "AC-2", "text": "Rejects 131"}]
        t = {**PLAN1["tickets"][0], "acs": acs, "plan": {"risks": ["Rounding at 130.5"]}}
        analysis = {**PLAN1, "kind": "analysis", "tickets": [t], "cases": [], "may_change": []}
        d = self.rundir("PROJ-1", plan=analysis)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertTrue(
            r.startswith(
                "# PROJ-1 — Speed limit form\n\n**Not planned yet** · ticket analysis, 2 acceptance criteria\n"
            ),
            r,
        )
        self.assertEqual(section(r, "Questions"), "\n- **Q1 (Blocking)** Is 0 a valid speed?\n\n")
        self.assertEqual(section(r, "What to do next"), "\n1. Answer Q1.\n\n")
        self.assertEqual(
            sections(r), ["What to do next", "Acceptance criteria", "Questions", "Not checked"]
        )  # no tests
        self.assertIn("- ⏭️ **AC-1** Saves 0-130. No test yet.\n", section(r, "Acceptance criteria"))
        self.assertEqual(  # what each test would check: the analysis's result
            section(r, "Not checked"),
            "\n- Nothing has run yet.\n",
        )
        for absent in ("PASS", "## What to do\n", "JIRA.md", "jira-comment", "## Tests", "Confidence"):
            self.assertNotIn(absent, r)
        h = report.render_handoff(d)
        self.assertEqual(h.split("\n\n")[1], "analysis · 2026-11-23 · not planned yet · 2 ACs")
        self.assertIn("## Questions\n\n- Q1 [BLOCKING] Is 0 a valid speed?", h)
        self.assertFalse((d / "JIRA.md").exists())
        self.assertFalse((d / "jira-comment.txt").exists())
        self.assertFalse(run_folder.history(d).exists())
        self.assertEqual(report.run_summary(d)[1:3], ("analysis", "analysis only (2 ACs)"))
        self.assertIn("| analysis | analysis only (2 ACs) |", (self.proj / "qa-out/README.md").read_text())
        both = {**PLAN, "kind": "analysis", "cases": []}
        h = report.render_handoff(self.rundir("2026-11-23-plan-PROJ-1", plan=both))
        self.assertIn("analysis · 2026-11-23 · not planned yet · 3 ACs", h)
        self.assertIn("- PROJ-1: Speed limit form — 2 AC\n- PROJ-2: Incident list — 1 AC\n", h)

    def test_the_handoff_says_what_the_run_will_ask_approval_for_and_the_report_never_does(self):
        """Structured run approvals: before a run the handoff lists each needed approval (kind, target, cases, a
        parameter still blank); after it, the approved read-only scope and what the user declined. REPORT.md and the
        Jira comment never carry approval ids or mechanics."""
        items = [
            {"id": "APR-1", "kind": "data_change", "summary": "Create zone qa-sdet-zone-10", "target": "zone qa-sdet-zone-10",
             "cases": ["TC-1"], "parameters": {"cleanup": ""}, "status": "pending"},
            {"id": "APR-2", "kind": "target_scope", "summary": "Read device D-2", "target": "device D-2",
             "cases": ["TC-3"], "status": "pending"},
        ]  # fmt: skip
        d = self.rundir(
            "2026-11-23-plan-PROJ-1", plan={**PLAN, "kind": "plan", "approvals": {"reviewed": False, "items": items}}
        )
        h = report.render_handoff(d)
        self.assertIn("## Approvals needed before running", h)
        self.assertIn("- APR-1 (data change): Create zone qa-sdet-zone-10 — on zone qa-sdet-zone-10; cases TC-1; needs a value for cleanup", h)  # fmt: skip
        self.assertIn("- APR-2 (target scope): Read device D-2 — on device D-2; cases TC-3", h)
        self.assertEqual(cli("report", str(d))[0], 0)
        self.assertEqual(report_invariants.written(d), [])
        for name, text in [("REPORT.md", (d / "REPORT.md").read_text()), *report_invariants.drafts_of(d).items()]:
            self.assertNotIn("APR-", text, name)
            self.assertNotIn("approval", text.lower(), name)
        items[0] |= {"status": "declined", "parameters": {"cleanup": "delete it"}}
        items[1] |= {"status": "approved"}
        plan = {**PLAN, "approvals": {"reviewed": True, "items": items}}
        (self.proj / "qa-rules.md").write_text("- Do not view device D-2 without approval.\n")
        d = self.rundir(plan=plan, runs=[("form", RUN_FORM)])
        h = report.render_handoff(d)
        self.assertNotIn("Approvals needed", h)
        self.assertIn("**Approved scope** for this test (read only): Read device D-2 (target: device D-2).", h)
        todo = h.split("## What to do", 1)[1]
        self.assertIn("You declined TC-1: Create zone qa-sdet-zone-10 (target: zone qa-sdet-zone-10; cleanup: delete it)", todo)  # fmt: skip
        self.assertIn("--retest", todo)
        self.assertEqual(cli("report", str(d))[0], 0)
        self.assertEqual(report_invariants.written(d), [])
        for name, text in [("REPORT.md", (d / "REPORT.md").read_text()), *report_invariants.drafts_of(d).items()]:
            self.assertNotIn("APR-", text, name)
            self.assertNotIn("device D-2", text, name)

    def test_a_test_blocked_on_an_approval_nobody_asked_for_is_named_to_approve(self):
        """The run asks about these after the last teardown (run-setup.md): the handoff names each one, its page and
        what it needs; one the user declined, or blocked for another reason, is not offered."""
        cases = [
            {"id": "TC-1", "status": "BLOCKED", "blocked_by": "approval", "notes": "create a test zone named QA-1"},
            {"id": "TC-2", "status": "BLOCKED", "blocked_by": "declined", "notes": "delete zone 9"},
            {"id": "TC-3", "status": "BLOCKED", "blocked_by": "setup", "notes": "no zone with signals"},
        ]
        plan = {
            **PLAN1,
            "cases": [{**c, "route": "/zones"} for c in PLAN1["cases"]] + [{"id": "TC-3", "route": "/zones"}],
        }
        d = self.rundir(plan=plan, runs=[("zones", {**RUN1, "target": "/zones", "cases": cases})])
        todo = report.render_handoff(d).split("## What to do", 1)[1]
        self.assertIn(
            ". TC-1 on /zones needs your approval: Create a test zone named QA-1. Approve it, then retest TC-1.\n", todo
        )
        self.assertNotIn("TC-2 on /zones needs your approval", todo)
        self.assertNotIn("TC-3 on /zones needs your approval", todo)
        self.assertEqual(
            report_blocks.approval_todos([{"id": "TC-4", "status": "BLOCKED", "blocked_by": "approval"}]),
            ["TC-4 needs your approval. Approve it, then retest TC-4."],
        )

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
        qs = section(r, "Questions")
        # a question with no ticket tag counts for every ticket of the folder, and its tag says so
        self.assertIn("- **Q1 (Blocking, PROJ-1, PROJ-2)** Is 0 a valid speed? Raised on /form.\n", qs)
        self.assertIn("- **Q2 (Low, PROJ-1, PROJ-2)** Units?\n", qs)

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
        self.assertEqual(row(text, "TC-2"), ["TC-2 Reject 131 (2)", "✅ Passed", "Error shown.", "", ""])
        self.assertIn("Not tested: it has no id, so no test can cover it.\n", section(text, "Acceptance criteria"))
        self.assertIn(
            "Give PROJ-1's 1 acceptance criterion an id, so a test can cover it.", section(text, "What to do next")
        )
        self.assertNotIn("2 has no case", text)

    def test_wrong_typed_run_fields_are_named_not_hidden(self):
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "T-1", "acs": [{"id": "AC-1", "text": "a"}]}],
            "cases": [{"id": "TC-1", "ticket": "T-1", "ac": "AC-1", "title": "x", "route": "/f"}],
        }
        d = self.rundir("2026-11-23-types", plan=plan, runs=[("f", {"cases": "TC-1 PASS", "questions": "why?"})])
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertIn("- Problem reading this folder: ", section(r, "Not checked"))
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
                lambda p, got=None: (_ for _ in ()).throw(TypeError("x")) if p.name == bad.name else real(p, got),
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
        run_folder.history(d).mkdir()  # a folder where the history file goes
        self.assertEqual(cli("report", str(d))[0], 0)
        log = [json.loads(x) for x in (self.proj / "qa-out/plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(
            [(r["kind"], r["run"], r["error_type"]) for r in log], [("history_error", d.name, "IsADirectoryError")]
        )

    def test_a_report_that_could_not_render_still_writes_its_history_line(self):
        # the judged read fails on what only the render needs (here the signal triage): the verdicts alone still do
        d = self.rundir("2026-11-23-good", plan=PLAN, runs=[("form", RUN_FORM)])
        with mock.patch("qa_sdet.signals.triage_signals", side_effect=TypeError("boom")):
            report.write_report(d)
        self.assertIn("Could not render this report: TypeError: boom", (d / "REPORT.md").read_text())
        lines = [json.loads(x) for x in run_folder.history(d).read_text().splitlines()]
        fr = results.folder_results(d, results.load_run(d), judged=False)
        self.assertEqual({x["ticket"]: x["verdict"] for x in lines}, {k: t.v for k, t in fr.tickets.items()})
        self.assertTrue(lines)

    def test_a_ticket_folder_whose_plan_cant_be_read_is_blocked_in_the_index_as_in_the_inbox(self):
        """The inbox and trace read it as BLOCKED (no verdict can be made); the index said the run's own status."""
        run = {**RUN_FORM, "cases": [{"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}]}
        d = self.rundir("PROJ-1", plan=PLAN, runs=[("form", run)])
        row_of = lambda: next(x for x in report.render_index(self.proj / "qa-out").splitlines() if "PROJ-1" in x)
        self.assertIn("PROJ-1 ❌ FAIL", row_of())  # control: the plan is readable
        run_folder.plan(d).write_text('{"kind": "ticket", "tickets": [')
        self.assertIn("PROJ-1 ⛔ BLOCKED", row_of())
        self.assertNotIn("COMPLETED", row_of())

    def test_a_ticket_folder_whose_plan_cant_be_read_is_blocked_in_report_md_too(self):
        """No verdict can be made for its ticket: REPORT.md says Blocked whatever its cases did, as the inbox and the
        index do, and says what to restore."""
        for name, first, was in (("PROJ-1", "PASS", "Passed"), ("PROJ-2-incident-list", "FAIL", "Failed")):
            run = {**RUN_FORM, "cases": [{"id": "TC-1", "status": first}, {"id": "TC-2", "status": "PASS"}]}
            d = self.rundir(name, plan=PLAN, runs=[("form", run)])
            run_folder.plan(d).write_text('{"kind": "ticket", "tickets": [')
            report.write_report(d)
            r = (d / "REPORT.md").read_text()
            key = name[:6]
            self.assertIn("**Blocked** · ", r, name)
            self.assertNotIn(f"**{was}**", r, name)
            self.assertIn(
                f"1. Restore or fix .data/plan.json: it could not be read, so {key} has no verdict.",
                section(r, "What to do next"),
            )
            self.assertIn(f"{key} ⛔ BLOCKED", (self.proj / "qa-out/README.md").read_text())

    def test_an_exploration_whose_plan_cant_be_read_keeps_its_runs_outcome(self):
        d = self.rundir("2026-11-23-form", plan=PLAN, runs=[("form", RUN_FORM)])
        run_folder.plan(d).write_text("[]")
        report.write_report(d)
        self.assertNotIn("**Blocked**", (d / "REPORT.md").read_text())

    def test_a_ticket_folder_named_by_its_title_is_its_tickets_in_the_index(self):
        """qa-out/<KEY>-<slug>/ is read as the ticket's folder, like qa-out/<KEY>/: a plan that can't be read is that
        ticket's BLOCKED, and its row links the folder by its name."""
        run = {**RUN_FORM, "cases": [{"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}]}
        d = self.rundir("PROJ-1-speed-limit-form", plan=PLAN1, runs=[("form", run)])
        row_of = lambda: next(x for x in report.render_index(self.proj / "qa-out").splitlines() if "PROJ-1" in x)
        self.assertIn("[PROJ-1 — Speed limit form](PROJ-1-speed-limit-form/REPORT.md)", row_of())
        run_folder.plan(d).write_text("[]")
        self.assertIn("PROJ-1 ⛔ BLOCKED", row_of())
        self.assertIn("(PROJ-1-speed-limit-form/REPORT.md)", row_of())

    def test_the_index_reads_again_only_the_folders_whose_files_changed(self):
        """#181: every report re-read and re-scrubbed every folder for its index row. A row is kept, outside qa-out,
        by its plan's and run files' names, times and sizes; one written too recently to tell apart is never kept."""
        qa_out = self.proj / "qa-out"
        a = self.rundir("2026-11-20-PROJ-1", plan=PLAN, runs=[("form", RUN_FORM)])
        b = self.rundir("2026-11-21-PROJ-3", plan={**PLAN, "tickets": [{**PLAN["tickets"][0], "key": "PROJ-3"}]})
        old = time.time() - 3600
        for f in (run_folder.plan(a), run_folder.run_file(a, "form"), run_folder.plan(b)):
            os.utime(f, (old, old))
        real, read = results.load_run, []

        def render():
            read.clear()
            with mock.patch.object(results, "load_run", side_effect=lambda p: read.append(p.name) or real(p)):
                return report.render_index(qa_out)

        first = render()
        self.assertEqual(sorted(read), [a.name, b.name])
        self.assertEqual((render(), read), (first, []))  # nothing changed: nothing read
        self.assertFalse(
            [p for p in qa_out.rglob("*") if "cache" in p.name]
        )  # never in qa-out: an explorer writes there
        run = {**RUN_FORM, "cases": [{**c, "status": "PASS"} for c in RUN_FORM["cases"]], "bugs": []}
        run_folder.run_file(a, "form").write_text(json.dumps(run))
        os.utime(run_folder.run_file(a, "form"), (old + 1, old + 1))
        changed = render()
        self.assertEqual(read, [a.name])
        self.assertNotEqual(changed, first)
        self.assertEqual(changed, report.render_index(qa_out))
        run_folder.plan(b).write_text(run_folder.plan(b).read_text())  # written now: may change again unseen
        render()
        self.assertEqual((render(), read), (changed, [b.name]))
        with mock.patch.object(report, "_index_code", return_value=["another version"]):
            render()  # another qa-sdet reads every folder again
        self.assertEqual(sorted(read), [a.name, b.name])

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
        bugs = section(report.render_report(d), "Bugs")
        self.assertIn("### BUG-1 Speed accepts 131 · LOW\n", bugs)  # the same draft number
        self.assertIn("### BUG-1 List sorts wrong · LOW\n", bugs)

    def test_ac_ids_match_whatever_their_case_and_unknown_ones_are_named(self):
        plan = {
            **PLAN1_ANSWERED,
            "cases": [{**PLAN1["cases"][0], "ac": "ac-1"}, {**PLAN1["cases"][1], "ac": " AC-2 , AC-9"}],
        }
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)])
        r = report.render_report(d)
        self.assertIn("\n**PASSED** · ", r)
        self.assertNotIn("has no case", r)
        self.assertEqual(row(section(r, "Tests"), "TC-2")[0], "TC-2 Reject 131 (AC-2, AC-9)")
        self.assertIn("TC-2 names AC-9, which PROJ-1 doesn't have", section(r, "Not checked"))
        h = report.render_handoff(d)
        self.assertIn("\n\n✅ PASS · ", h)
        self.assertIn("TC-2 names AC-9, which PROJ-1 doesn't have", h.split("## Problems reading this folder")[1])
        self.assertEqual(h.count("TC-2 names AC-9"), 1)  # the plan lint says it too: the handoff, once

    def test_the_steps_fold_names_each_cases_page_and_priority(self):
        plan = {
            **PLAN1,
            "cases": [{**PLAN1["cases"][0], "route": "/a"}, {**PLAN1["cases"][1], "route": "/b", "priority": None}],
        }
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan))  # before a run: the steps to review
        cases = section(r, "Tests")
        self.assertIn(
            "\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n1. Open form\n2. Type 130\n\n**Expected:** Saved.\n",
            cases,
        )
        self.assertIn("\n<details><summary>TC-2 Reject 131 · AC-2</summary>\n", cases)  # no priority: none said
        ran = section(report.render_report(self.rundir("2026-11-23-ran", plan=plan, runs=[("form", RUN1)])), "Tests")
        self.assertIn(
            "\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n1. Open form\n2. Type 130\n", ran
        )  # after a run too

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
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan))
        cases = section(r, "Tests")
        self.assertIn(
            "\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n"
            "*Why:* Shared dropdown labels feed /reports filter\n\n"
            "*Preconditions:* Admin role\n\n"
            "1. Open form\n2. Type 130\n\n**Expected:** Saved.\n",
            cases,
        )
        self.assertIn(
            "\n<details><summary>TC-2 Reject 131 · P1 · AC-2</summary>\n\n"
            "*Preconditions:* Role: editor; Zone qa-sdet-1 exists\n\n"
            "1. Type 131\n\n**Expected:** Error shown.\n",
            cases,
        )
        self.assertIn("\n<details><summary>TC-3 Plain check</summary>\n\n1. Open\n\n**Expected:** OK.\n", cases)

    def test_the_environment_comes_from_the_runs(self):
        plan = {"kind": "ticket", "env": {"url": "https://qa", "browser": "chrome"}}
        runs = [("run-form.json", {"env": {"url": "https://qa/form", "browser": "firefox"}})]
        self.assertEqual(report_blocks.env_parts(plan, runs), ("https://qa", "Firefox"))
        self.assertEqual(report_blocks.env_parts(plan, []), ("https://qa", "Chrome"))
        self.assertEqual(report_blocks.env_parts({}, []), ("", ""))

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
        # #29: the tenant the run recorded (env.tenant) leads, the context after it
        env = lambda *said: [(f"run-{i}.json", {"env": e}) for i, e in enumerate(said)]
        self.assertEqual(
            report_blocks.ran_as(env({"tenant": "Tenant A", "context": "role editor"}, {"tenant": "Tenant A"})),
            "as Tenant A (role editor)",
        )
        self.assertEqual(
            report_blocks.ran_as(env({"tenant": "Tenant A", "context": "role editor"}, {"tenant": "Tenant B"})),
            "as Tenant A; role editor / Tenant B",
        )
        d = self.rundir("2026-11-23-T", plan=PLAN1, runs=[(n[4:-5], {**RUN1, **r}) for n, r in runs])
        r = report.render_report(d)
        self.assertIn(
            "\nBuild 1.42 · https://qa.example · Chrome · as site North; role editor / site South; role viewer · ", r
        )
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
        run_folder.plan(explore).write_text(json.dumps({"kind": "explore", "title": "/form"}))
        run_folder.run_file(explore, "f").write_text(json.dumps({**RUN_FORM, "mode": "explore", "cases": []}))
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
        self.assertEqual(
            r.split("\n\n")[1:3],
            [
                "**PASSED** · 2 of 2 tests passed · Tested 2 of 2 ticket ACs · no bugs",
                "Build 1.42 (Release-A-3.5.0, Release-B-3.5.0) · https://qa.example · Chrome · 2026-11-23",
            ],
        )
        self.assertEqual(sections(r), ["Acceptance criteria", "Tests", "Questions"])  # nothing to do or unchecked
        self.assertNotIn(report_sections.LEGEND, r)  # no failed or blocked test to explain
        h = self.handoff(d)
        self.assertIn(
            "\n\n✅ PASS · build 1.42 · 2026-11-23 · 2 of 2 cases passed · no bugs\n\nall 2 cases passed\n\n", h
        )
        self.assertIn("1. Post the Jira comment: [JIRA.md](JIRA.md) — run the block below.\n", h)
        self.assertNotIn("| Ticket", h)  # one ticket: no table
        self.assertEqual(
            (d / "JIRA.md").read_text(),
            "**QA Status: PASS** ✅\n"
            "Tested 2 of 2 ticket ACs\n\n"
            "**Build (latest releases)**\n\n"
            "- Latest releases could not be verified (no release metadata supplied).\n\n"
            "**Acceptance Criteria**\n\n"
            "- ✅ AC-1 Saves 0-130\n"
            "- ✅ AC-2 Rejects 131\n\n"
            "**Test Cases / Results**\n\n"
            "- ✅ TC-1 Save 130\n"
            "- ✅ TC-2 Reject 131\n",
        )

    def test_lists_are_tight_with_a_blank_line_only_below_a_fence(self):
        """A multi-line item put a blank line between every item: What to do read as a loose list. A fence still
        needs one below it."""
        fence = "Post it:\n\n```sh\ncmd\n```"
        self.assertEqual(
            report_blocks.numbered(["File it", "Check it:\nwhy", "Answer"]),
            "1. File it\n2. Check it:\n   why\n3. Answer",
        )
        self.assertEqual(
            report_blocks.numbered(["a", fence, "b", fence]),
            "1. a\n2. Post it:\n\n   ```sh\n   cmd\n   ```\n\n3. b\n4. Post it:\n\n   ```sh\n   cmd\n   ```",
        )  # nothing below the last item: the report's join puts the blank line there
        self.assertEqual(report_blocks.bullets(["- a\n  more", "- b"]), "- a\n  more\n- b")
        inline = ["- ```x``` inline", "- b"]  # a fence's mark inside a line
        self.assertEqual(report_blocks.bullets(inline), "\n".join(inline))
        self.assertEqual((report_blocks.bullets([]), report_blocks.numbered(["only"])), ("", "1. only"))

    def test_a_post_item_says_where_its_command_is(self):
        self.assertEqual(
            report_blocks.post_item("PROJ-1", "JIRA.md", [], False),
            "Post the Jira comment: [JIRA.md](JIRA.md) — run the block below.",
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
        self.assertIn("\n## Bugs\n\n### bare · LOW\n\n## ", r)  # no draft and no page: its heading alone
        self.assertIn("1. Confirm or rule out bare (suspected).\n", section(r, "What to do next"))

    def test_history_table_reads_odd_lines_and_leaves_out_this_runs_line_alone(self):
        d = self.rundir("PROJ-1")
        lines = [
            {"date": "2026-11-20", "build": "1.40", "ticket": "PROJ-1", "verdict": "ODD", "cases": [1], "bugs": 0},
            {"date": "2026-11-21", "build": "1.41", "ticket": "PROJ-1", "verdict": "PASS", "cases": {"fail": 1}},
        ]
        run_folder.history(d).write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
        self.assertEqual(
            report_blocks.history_table(d, "PROJ-1", ("2026-11-21", "1.41")).splitlines()[2:],
            [  # newest first, past a line it can't read; no counts: 0
                "| 2026-11-21 | 1.41 | ✅ PASS | 0 passed, 1 failed, 0 other |  |",
                "| 2026-11-20 | 1.40 | ODD | 0 passed, 0 failed, 0 other | 0 |",
            ],
        )
        self.assertEqual(report_blocks.history_table(d, "PROJ-2", None), "")  # no line of its own
        run_folder.history(d).write_text(json.dumps(lines[1]) + "\n")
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
        self.assertEqual(r.count("131 saved"), 1)  # what it saw: once, in its row
        self.assertEqual(
            row(section(r, "Tests"), "TC-2"), ["TC-2 Reject 131 (AC-2)", "❌ Failed", "Error shown.", "131 saved.", ""]
        )
        self.assertEqual(
            section(r, "What to do next").strip(),
            "1. Find out why TC-2 failed, then retest it.\n2. Answer Q1.",
        )  # a failure no bug explains stays something to do

    def test_same_question_on_two_pages_is_one_line_and_resolved_ones_are_a_living_record(self):
        a = {**RUN1, "target": "/a", "cases": [], "questions": ["Is the limit inclusive?"] + RUN1["questions"]}
        b = {**RUN1, "target": "/b", "cases": [], "questions": ["is the limit  inclusive?"]}
        d, r = self.render_run([("a", a), ("b", b)], plan={**PLAN1, "questions": []})
        qs = section(r, "Questions")
        self.assertEqual(qs.lower().count("is the limit inclusive?"), 1)  # merged, case and spaces ignored
        self.assertIn("Raised on /a, /b.", qs)
        self.assertIn("- **Q2 (resolved)** Units? Raised on /a.\n  *Answer:* km/h, as the label says.\n", qs)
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
        self.assertEqual(re.findall(r"(?m)^- \*\*(Q\d+)", section(r, "Questions")), ["Q1", "Q2"])
        other = [{"id": "TC-1", "status": "QUESTION", "notes": "see Q7"}, cases[1]]  # no open question is Q7
        d, r = self.render_run([("form", {**RUN1, "cases": other, "questions": []})], plan=plan)
        self.assertIn("Answer the question TC-1 raised: see Questions in REPORT.md.", self.handoff(d))
        self.assertIn(  # in the report too: a question of its own, the case's
            "- **Q3** What should TC-1 (Save 130) expect?\n", section(r, "Questions")
        )

    def test_the_results_are_one_table_each_case_once(self):
        """Laptop feedback: an AC with many cases read as one wall of text. The results are one table, each case once
        in id order (TC-2 before TC-10), and an image only for a failure; what each saw is in its Why cell."""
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
        (d / "evidence/TC-2.png").write_bytes(png())
        r = report.render_report(d)
        cases = section(r, "Tests")
        self.assertEqual(re.findall(r"(?m)^\| (TC-\d+) ", cases), ["TC-1", "TC-2", "TC-3", "TC-4", "TC-10"])
        self.assertEqual(row(cases, "TC-2")[1:], ["❌ Failed", "", "131 saved.", "[screenshot](evidence/TC-2.png)"])
        self.assertEqual(row(cases, "TC-3")[1:], ["⛔ Blocked", "", "No zone.", ""])  # no reason recorded: its note
        self.assertEqual(row(cases, "TC-10")[1:], ["❌ Failed", "", "", ""])  # a failure that said nothing: no words
        self.assertNotIn("<details>", cases)  # no step blocks after a run
        self.assertIn("\n**FAILED** · 2 of 5 tests passed · Tested 0 of 2 ticket ACs · no bugs\n", r)

    def test_case_images_link_for_pass_and_fail_multi_screenshot_and_evidence_error(self):
        """PASS and FAIL cases link every non-empty screenshot (single or multi-slug), render evidence_error clearly,
        and keep .data/raw/* hidden from REPORT.md and handoff while surfacing secondary BUG-<n>-*.png images."""
        import report_invariants

        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        r = report.render_report(d)
        self.assertEqual(row(r, "TC-1")[-1], "")
        self.assertEqual(row(r, "TC-2")[-1], "")
        self.assertIn("- No screenshot: TC-2.\n", section(r, "Not checked"))  # a pass is asked for none
        h = report.render_handoff(d)
        self.assertNotIn("TC-1 has no evidence image", h)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", h)

        # Multi-screenshot PASS case + single-screenshot FAIL case + secondary BUG screenshot + private .data/raw/
        (d / "evidence" / "TC-1-open.png").write_bytes(png())
        (d / "evidence" / "TC-1-saved.png").write_bytes(png())
        (d / "evidence" / "TC-2.png").write_bytes(png())
        (d / "evidence" / "BUG-1.png").write_bytes(png())
        (d / "evidence" / "BUG-1-after.png").write_bytes(png())
        (d / "evidence" / "BUG-1-console.png").write_bytes(png())
        run_folder.raw(d).mkdir(parents=True, exist_ok=True)
        (run_folder.raw(d) / "BUG-1.png").write_bytes(b"raw")
        (run_folder.raw(d) / "TC-1-open.png").write_bytes(b"raw")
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
        run_folder.run_file(d, "form").write_text(json.dumps(run_multi))
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        h = report.render_handoff(d)
        self.assertEqual(
            row(r, "TC-1")[-1],
            "[screenshot (open)](evidence/TC-1-open.png), [screenshot (saved)](evidence/TC-1-saved.png)",
        )
        self.assertEqual(row(r, "TC-2")[3:], ["131 saved. (BUG-1)", "[screenshot](evidence/TC-2.png)"])
        self.assertIn(
            "Files: [bug draft](bugs/BUG-1.md), [screenshot](evidence/BUG-1.png), "
            "[additional screenshot (after)](evidence/BUG-1-after.png), [console image](evidence/BUG-1-console.png)\n",
            section(r, "Bugs"),
        )
        self.assertIn("[image (after)](evidence/BUG-1-after.png)", h)
        self.assertIn("evidence/BUG-1-after.png", h.split("- File it:")[1])
        self.assertNotIn(".data/raw", r + h)
        self.assertNotIn("![", r)
        self.assertNotIn("has no screenshot", r)
        self.assertNotIn("has no evidence image", h)
        self.assertEqual(report_invariants.written(d), [])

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
        self.assertEqual(row(r2, "TC-1")[-1], "capture failed: canvas blank in headless mode")
        self.assertIn("| [screenshot](evidence/TC-2.png) (not highlighted) |", r2)
        self.assertNotIn("has no screenshot", r2)
        self.assertNotIn("has no evidence image", h2)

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
        self.assertIn("\n**BLOCKED** · ", r)  # the open blocking question
        self.assertIn("### Broken · HIGH\n\nOn /form.\n", r)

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
        self.assertNotIn("TC-1 has no evidence image", h)  # a pass is asked for none
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", h)
        self.assertNotIn("evidence/TC-1.png", r)
        self.assertNotIn("evidence/TC-2.png", r)
        self.assertEqual([row(r, f"TC-{n}")[-1] for n in (1, 2)], ["", ""])  # no cell claims an image

    def test_the_steps_show_before_and_after_a_run_each_test_folded(self):  # the user's ask: collapsible tests
        _, r = self.render_run(
            [("form", {**RUN1, "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "FAIL"}]})]
        )
        tests = section(r, "Tests")
        self.assertLess(
            tests.index("| TC-1 "),
            tests.index("\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n1. Open form\n"),
        )
        planned = report.render_report(self.rundir("2026-11-23-plan-PROJ-1", plan=PLAN1))
        self.assertIn("\n<details><summary>TC-1 Save 130 · P1 · AC-1</summary>\n\n1. Open form\n", planned)
        self.assertEqual((r.count("<details>"), planned.count("<details>")), (2, 2))  # one fold per test, each closed
        self.assertEqual((r.count("</details>"), planned.count("</details>")), (2, 2))
        self.assertNotIn("**Expected:**", tests)  # after a run the table's Expected column says it

    def test_navigation_comes_first_and_a_case_with_no_steps_has_no_block(self):
        nav = ["Sign in at the app's home page", "In the left menu, click Zones"]
        plan = {
            **PLAN1,
            "cases": [{**PLAN1["cases"][0], "navigation": nav}, {**PLAN1["cases"][1], "steps": []}],
        }
        want = "\n1. Sign in at the app's home page\n2. In the left menu, click Zones\n3. Open form\n4. Type 130\n"
        for runs in ([], [("form", RUN1)]):  # before and after a run
            tests = section(
                report.render_report(self.rundir(f"2026-11-23-nav-{len(runs)}", plan=plan, runs=runs)), "Tests"
            )
            self.assertIn(want, tests)
        self.assertNotIn("<summary>TC-2", tests)  # after a run: no steps, no block

    def test_open_beats_resolved_and_blocking_comes_first(self):
        a = {
            **RUN1,
            "target": "/a",
            "cases": [],
            "questions": [{"text": "Same?", "status": "resolved", "answer": "x"}, "[HIGH] B?", "C?"],
        }
        b = {**RUN1, "target": "/b", "cases": [], "questions": ["same?", "[BLOCKING] A?"]}
        d, r = self.render_run([("a", a), ("b", b)], plan={**PLAN1, "questions": []})
        qs = section(r, "Questions")
        self.assertNotIn("resolved", qs)  # asked open on /b: still open
        self.assertEqual(re.findall(r"\*\*Q\d+ \((\w+)\)\*\*", qs), ["Blocking", "High", "Low", "Low"])
        opened = self.handoff(d).split("## What to do", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(opened.count("Answer: "), 4)
        self.assertLess(opened.index("[BLOCKING] A?"), opened.index("[HIGH] B?"))
        self.assertLess(opened.index("[HIGH] B?"), opened.index("C?"))
        self.assertIn("Same?", opened)

    def test_plan_only_lists_a_resolved_question_once(self):  # once bare (looked open), once answered
        plan = {**PLAN1, "kind": "plan", "questions": [{"text": "Units?", "status": "resolved", "answer": "km/h"}]}
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan))
        self.assertEqual(r.count("Units?"), 1, r)
        self.assertIn("- **Q1 (resolved)** Units?\n  *Answer:* km/h.\n", r)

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
        self.assertNotIn("Evidence:", r)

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
        run_folder.run_file(d, "form").write_text(
            json.dumps({**found, "cases": [{**RUN1["cases"][0], "bug": "see BUG-3"}, RUN1["cases"][1]]})
        )
        report.write_report(d)
        self.assertNotIn("did not see", self.handoff(d))  # its bugs or a case name both: not repeated
        (d / "bugs/BUG-3.md").unlink()
        (d / "bugs/BUG-2.md").write_text("# Toast <b>overlaps</b> Save\n")
        run_folder.run_file(d, "form").write_text(json.dumps(RUN1))  # the resumed explorer didn't see it again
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
        # a run that did not finish may have drafted them and never listed them: to judge, not an earlier run's (#225)
        run_folder.run_file(d, "form").write_text(json.dumps({**RUN1, "status": "INCOMPLETE"}))
        report.write_report(d)
        h = self.handoff(d)
        self.assertNotIn("Earlier bugs this run did not see", h)
        self.assertIn("\n\nBug drafts a run that did not finish never listed (no verdict counts them; judge each", h)
        self.assertNotIn("Save drops data", (d / "REPORT.md").read_text())  # no finding of this run

    def test_test_data_left_in_the_app_is_something_to_act_on(self):  # it was only in the folded exploration notes
        run = {**RUN1, "notes": "Explored the form.\nLeft in the app: qa-sdet-zone-1 (delete refused: budget used up)"}
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        sec = self.handoff(d).split("## What to do")[1]
        self.assertIn(
            "1. Delete the test data left in the app on /form: qa-sdet-zone-1 (delete refused: budget used up)\n", sec
        )
        self.assertNotIn("qa-sdet-zone-1", r)  # the operator's to clean up: the handoff's, not the stakeholder's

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
        run_folder.brief(d, "form").write_text(brief)
        run_folder.browser_file(d, "form", "requests").write_text(log)
        self.config(allowedHosts=["qa.example"])
        report.write_report(d)
        return (d / "REPORT.md").read_text(), self.handoff(d)

    def test_what_a_run_changed_in_the_app_is_said_at_the_top(self):
        """Found live: a shared record an explorer created and deleted was on line 261 of its report, in a not-tested
        line. What a run changed is under the handoff's status line (its own account, the calls its saved log shows,
        what it was approved to change); REPORT.md's What to do next says first when a run changed data it was not
        approved to."""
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
        self.assertIn(
            "1. The run on /form changed app data without approval (created zone qa-sdet-zone-1; deleted it again): "
            "check the app's data.",
            section(r, "What to do next"),
        )
        r, h = self.changed(self.NOTHING, self.WROTE)  # it lists nothing: the calls are what is known
        self.assertIn("**Changes made in the app** on /form: none listed. Calls that can change data,", h)
        self.assertIn(
            "Check what the run on /form changed in the app: it was approved to change nothing and sent 2 kinds of "
            "call that can change data (Changes made in the app, above)\n",
            h,
        )
        self.assertIn("The run on /form changed app data without approval (2 kinds of call that can change data)", r)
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
        self.assertNotIn("without approval", r)
        self.assertNotIn("qa-sdet-zone-1", r)  # an approved change is the handoff's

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
        self.assertNotIn("without approval", r)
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
        self.assertNotIn("without approval", r)
        r, h = self.changed(
            "# Explorer brief: /form\nmode: ticket\n\n## Card\n", self.WROTE, changes=["created a zone"]
        )
        self.assertNotIn("Changes made in the app", h)  # its brief promised nothing: nothing is held against it
        self.assertNotIn("Check what the run", h)
        self.assertNotIn("without approval", r)

    def test_the_handoff_reads_approved_data_changes_as_dispatch_does(self):
        """Found by review: the handoff read `may_change` itself, so a plan approving `none` printed it as a change."""
        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"])
        for may, said in ((["none"], None), (["create notes named qa-sdet-…"], "create notes named qa-sdet-…")):
            with self.subTest(may=may):
                d = self.rundir(f"PROJ-{len(said or '')}", {**PLAN1_ANSWERED, "may_change": may}, [("form", RUN1)])
                report.write_report(d)
                h = self.handoff(d)
                if said:
                    self.assertIn(f"**Approved data changes** for this test: {said}.", h)
                else:
                    self.assertNotIn("Approved data changes", h)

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
                run_folder.plan(d).write_text(json.dumps({**PLAN1_ANSWERED, "may_change": may}))
                self.assertEqual(cli("dispatch", str(d), "--route", "/form", "--all")[0], 0)
                rid = run_folder.brief_fields(d, "form").run_id  # written by the explorer of that brief
                run = {**RUN1, "run_id": rid, "status": "INCOMPLETE", "cases": failed, "bugs": [bug], **run}
                run_folder.run_file(d, "form").write_text(json.dumps(run))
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
        self.assertIn("1. The run on /form changed app data without approval (created note qa-sdet-note-1)", r)
        r, h = resumed(["create notes named qa-sdet-…"], [])
        self.assertNotIn("Check what the run", h)
        self.assertIn("File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)\n", h)
        self.assertIn(
            "Approved for this run: nothing. An earlier attempt was approved: create notes named qa-sdet-….", h
        )
        self.assertNotIn("In doubt", r)
        self.assertNotIn("without approval", r)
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
            rf, flagged = run_folder.run_file(d, "form"), not first
            self.assertEqual(cli("dispatch", str(d), "--route", "/form")[0], 0)
            cases = [RUN1["cases"][0], {"id": "TC-2", "status": "NOT_RUN"}]  # a resume gives TC-2 and keeps TC-1
            rid = run_folder.brief_fields(d, "form").run_id  # written by the explorer of that brief
            rf.write_text(
                json.dumps(
                    {
                        **RUN1,
                        "run_id": rid,
                        "status": "INCOMPLETE",
                        "cases": cases,
                        "changes": ["created note qa-sdet-note-1"],
                    }
                )
            )
            for f, ago in ((run_folder.brief(d, "form"), 120), (rf, 60)):  # written under that brief, before the next
                os.utime(f, (f.stat().st_mtime - ago,) * 2)
            for written in (False, False, True):  # its resume's explorer writes nothing, the next one its file
                run_folder.plan(d).write_text(json.dumps({**PLAN1_ANSWERED, "may_change": then}))
                self.assertEqual(cli("dispatch", str(d), "--route", "/form")[0], 0)
                if written:
                    rf.write_text(
                        json.dumps({**RUN1, "run_id": run_folder.brief_fields(d, "form").run_id, "status": "COMPLETED"})
                    )
                results.carry_prior(d, "form", keep=True)  # the stop hook
                _, handoff = report.write_report_with_handoff(d)
                self.assertEqual(run_folder.attempt(d, "form") is None, not written)  # the batch stops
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
            "- Needs setup this run lacked: create a note named qa-sdet-note-1\n"
            "- Needs setup this run lacked: group North: switch Mixed on\n"
            "- Check not run: read-only page\n",
            section(r, "Not checked"),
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
        self.assertNotIn("qa-sdet-zone-1123", r)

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

    def test_a_bug_whose_hash_names_none_is_not_a_known_bug_seen_again(self):
        # `n/a` is no bug reference (core.bug_ref): the bug is new, so the earlier draft of the same title stays listed
        new = {"hash": "n/a", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        d, _ = self.render_run([("form", {**RUN1, "bugs": [new]})], plan=PLAN1_ANSWERED)
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        report.write_report(d)
        h = self.handoff(d)
        self.assertIn("- [BUG-1](bugs/BUG-1.md) Speed accepts 131\n", h[h.index("did not see") :])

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
        (d / "evidence/BUG-1.png").write_bytes(png())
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
        bugs = section(report.render_report(d), "Bugs")
        self.assertEqual(
            re.findall(r"(?m)^Files: (.+)", bugs),
            ["[screenshot](evidence/BUG-1.png), [video](evidence/BUG-1.webm)", "[video](evidence/BUG-2.webm)"],
        )  # BUG-3 has none: no line

    def test_odd_not_tested_shapes(self):  # a string listed its letters; a list category raised TypeError
        _, r = self.render_run([("form", {**RUN1, "not_tested": "keyboard"})])
        self.assertNotIn("- Not tested: k", r)  # each case alone: one failure must not hide the other
        self.assertIn("run-form.json: `not_tested` should be a list", r)
        _, r = self.render_run(
            [("b", {**RUN1, "target": "/b", "not_tested": [{"category": ["safety"], "text": "t1"}]})]
        )
        self.assertIn("- Not tested: t1\n", r)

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
        self.assertIn(
            "- Out of scope: o1\n"
            "- Not done on purpose (safety): s1\n"
            "- Not done on purpose (safety): s2\n"
            "- Check not run: h1\n"
            "- Not tested: plain\n"
            "- Not tested: b1\n",  # unknown category: Not tested
            section(r, "Not checked"),
        )
        self.assertNotIn("Not reached", r)  # an empty category says nothing


class Details(Rendering):
    """What the handoff says of a bug, the status lines and What to do, detail by detail."""

    def folder(self, name, plan, runs, files=(), **cfg):
        """(the folder, its handoff) once written and rendered; `files`: {path in it, or a run_folder path of it: body}."""
        d = self.rundir(name, plan=plan, runs=runs)
        for rel, body in dict(files).items():
            f = rel(d) if callable(rel) else d / rel
            f.write_bytes(body if isinstance(body, bytes) else body.encode())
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
                run_folder.jira_dups: json.dumps(dups),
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
        self.assertIn("### BUG-1 From the draft · LOW\n\nOn /form, found by TC-1, TC-2 and TC-3.\n", r)
        self.assertIn("[screenshot](evidence/BUG-1.png) (not highlighted)", r)

    @unittest.skipIf(  # found by the code audit: `make mutation` stopped here before it ran a mutant
        os.environ.get("HYPOTHESIS_PROFILE") == "mutation", "reads lib's source text, which the mutation copy rewrites"
    )
    def test_every_reader_of_the_duplicate_check_reads_it_through_load_dups(self):
        lib = ROOT / "lib/qa_sdet"
        files = {p.name: p.read_text() for p in lib.glob("*.py")}
        self.assertEqual({n for n, t in files.items() if "run_folder.jira_dups(" in t}, {"jira_dups.py"})
        self.assertEqual(files["jira_dups.py"].count("run_folder.jira_dups("), 2)  # load_dups, save_dups_v2
        self.assertEqual({n for n, t in files.items() if re.search(r"\bFolder\(", t)}, {"report.py"})
        d, _ = self.folder(  # the folder the report builds holds load_dups' entries, a v1 file's too
            "2026-11-23-PROJ-1",
            PLAN1_ANSWERED,
            [("form", RUN1)],
            {run_folder.jira_dups: json.dumps({"BUG-1": [{"key": "PROJ-77", "summary": "Similar"}]})},
        )
        got = report.judged_read(d, {})
        folder = report._folder(d, {}, [], [], got.d, got)
        self.assertEqual(list(folder.dups), ["BUG-1"])
        self.assertIsInstance(folder.dups["BUG-1"], jira_dups.DupSearchResult)
        self.assertEqual(folder.dups["BUG-1"].to_dict(), jira_dups.load_dups(d)["BUG-1"].to_dict())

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
            {"bugs/BUG-1.md": "# Speed saves 131\n\nbody\n", run_folder.jira_dups: json.dumps(v2)},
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
                run_folder.jira_dups(d).write_text(json.dumps(v2))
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
                r = (d / "REPORT.md").read_text()
                self.assertIn("\n**PASSED** · 2 of 2 tests passed · Tested 2 of 2 ticket ACs · 1 bug\n", r)
                self.assertNotIn("## What to do next", r)  # no ticket's sign-off waits on it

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
                        "evidence/BUG-1-console.png": png(),
                    },
                )
                evidence_line = next(x for x in section((d / "REPORT.md").read_text(), "Bugs").splitlines()
                                     if x.startswith("Files:"))  # fmt: skip
                self.assertIn(f"(evidence/{name}) (not highlighted)", evidence_line)
                # the console card is stamped an Annotated image (#73 change 8): the file says so, not its name
                self.assertNotIn("BUG-1-console.png) (not highlighted)", evidence_line)
                self.assertLess(evidence_line.index("BUG-1-console.png"), evidence_line.index(name))  # named last
                attach = next(x for x in self.handoff(d).splitlines() if x.startswith("# attach"))
                self.assertLess(attach.index(name), attach.index("BUG-1-console.png"))  # attached with the shots

    def test_a_bug_of_two_tickets_names_both_under_the_first(self):
        form = {**RUN_FORM, "bugs": [{k: v for k, v in RUN_FORM["bugs"][0].items() if k != "ticket"}]}
        cases = [RUN_LIST["cases"][0], {**RUN_LIST["cases"][1], "bug": "BUG-1"}]
        d, h = self.folder("2026-11-23-two", PLAN, [("form", form), ("list", {**RUN_LIST, "cases": cases})])
        self.assertIn("\n- Page /form · found by TC-2 (AC-2); TC-4 (AC-1) · ticket PROJ-1, PROJ-2\n", h)
        self.assertIn(
            "### BUG-1 Speed accepts 131 · HIGH · PROJ-1, PROJ-2\n",
            section((d / "REPORT.md").read_text(), "Bugs"),
        )

    def test_status_lines_say_builds_runs_and_bugs(self):
        explore = {**RUN_FORM, "mode": "explore", "cases": [], "bugs": [], "questions": [], "not_tested": []}
        runs = [("form", explore), ("list", {**explore, "target": "/list", "status": None, "build": "1.43"})]
        d, h = self.folder("2026-11-24-a", {}, runs)
        self.assertIn(
            "\n\nexplore · 2026-11-24 · build 1.42, 1.43 · /form COMPLETED; /list ? · no bugs\n\n"
            "## What to do\n\nNothing needs your action.\n",
            h,
        )
        self.assertIn("\n**Inconclusive** · ", (d / "REPORT.md").read_text())  # /list unfinished
        _, h = self.folder("2026-11-24-b", {"kind": "explore", "title": "x"}, [])  # a plan, no run yet
        self.assertIn("\n\nexplore · 2026-11-24 · build not run yet · no bugs\n\n## What to do\n\nNothing", h)
        _, h = self.folder("2026-11-24-c", PLAN, [("form", RUN_FORM), ("list", {**RUN_LIST, "build": "1.43"})])
        self.assertIn("\n\nticket · 2026-11-24 · build 1.42, 1.43\n\n", h)
        _, h = self.folder("2026-11-24-d", PLAN, [])
        self.assertIn("\n\nticket · 2026-11-24 · build not run yet\n\n", h)
        _, h = self.folder("2026-11-24-e", {**PLAN, "kind": "plan", "questions": ["Units?"]}, [])
        self.assertIn("# QA handoff — PROJ-1, PROJ-2\n\nplan · 2026-11-24 · not run yet · 4 cases\n\n", h)

    def test_setup_a_run_lacked_lists_five_then_counts_the_rest(self):
        for n, more in ((5, ""), (6, "; +1 more under Not checked in REPORT.md")):
            with self.subTest(n=n):
                lacked = [{"category": "needs_setup", "text": f"s{i}"} for i in range(1, n + 1)]
                run = {**RUN1, "not_tested": lacked, "changes": []}
                brief = {lambda d: run_folder.brief(d, "form"): Layout.NOTHING}  # what the run was approved to change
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
            "bugs": [{"hash": "abcd|ef\n# x", "title": "t", "route": "/f"}],  # its hash read as prefix abcd
        }
        d = self.rundir(plan=plan, runs=[("f", run)])
        (d / "bugs/BUG-9.md").write_text("x")
        (d / "evidence/TC-1.png").write_bytes(png())  # the case has its image
        r = report.render_report(d)
        headings = [ln for ln in r.splitlines() if ln.startswith("#")]
        self.assertEqual(headings[0], "# PROJ-1 — s # H1 \\| x")
        self.assertTrue(all(re.match(r"#{2,3} [A-Za-z]", h) for h in headings[1:]), headings)
        self.assertIn("### t · unrated\n", r)  # no draft: the bug goes by its title
        self.assertIn("\nBuild 1 ## b · ", r)  # in a line, not a heading
        self.assertEqual(row(section(r, "Tests"), "TC-1")[3:], ["(BUG-9)", "[screenshot](evidence/TC-1.png)"])
        self.assertNotIn("](bugs/BUG-9", r)  # not a link: not exactly BUG-n
        self.assertNotIn("<img", r)
        self.assertEqual(spacing_problems(r), [])
        h = report.render_handoff(d)
        self.assertEqual(
            [ln for ln in h.splitlines() if ln.startswith("#")],
            ["# QA handoff — PROJ-1: s # H1 \\| x", "## What to do", "## Bugs", "### known bug abcd t (unrated)"],
        )
        self.assertIn("\n\n❌ FAIL · build 1 ## b · ", h)  # in a line, not a heading
        self.assertIn("1. Check the bug: known bug abcd t (unrated)\n", h)
        self.assertNotIn("<img", h)
        explore = self.rundir("2026-11-24-x", plan={"kind": "explore", "title": "T\n## injected"}, runs=[("f", run)])
        self.assertTrue(report.render_report(explore).startswith("# T ## injected\n\n**"))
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
            "not_tested": ["```\nrest"],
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
        (d / "evidence/BUG-1.png").write_bytes(png())
        (d / "evidence/shot (1).png").write_bytes(png())
        report.write_report(d)
        r, h = (d / "REPORT.md").read_text(), report.render_handoff(d)
        for text in (r, h):
            self.assertNotIn("<!--", text)
            self.assertNotIn("<script>", text)
            self.assertEqual(spacing_problems(text), [])
        self.assertIn("q &lt;details>", r)  # the run's own text is escaped
        self.assertIn("&lt;script>alert(1)&lt;/script>", r)
        self.assertIn("Saw ![p]\\(https://evil.example/t.png) [here]\\(https://evil.example).", r)  # links stay text
        self.assertIn("- Not tested: ```<br>rest\n", r)  # mid-line: no fence
        self.assertIn("Files: [screenshot](evidence/shot%20%281%29.png)\n", r)  # the link quoted
        self.assertIn("### BUG-1 bad @@ title · LOW\n", r)
        self.assertIn(
            "### BUG-1 bad @@ title (LOW)\n\n- Page /f\n- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png)\n", h
        )
        self.assertIn("### two (LOW)\n\n- Page /f\n- [image](evidence/shot%20%281%29.png)\n", h)
        self.assertIn("--body-file '", h)  # a folder name with a space is quoted inside the command
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn("| [PROJ-1](2026-11-23-odd%20name/REPORT.md) |", idx)  # one ticket: its key; the target quoted

    def test_string_steps_cannot_fence_off_the_report(self):
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "steps": "```js\nalert(1)"}, PLAN1["cases"][1]]}
        _, r = self.render_run([], plan=plan)  # before a run: the steps to review
        self.assertIn("\n\\```js<br>alert(1)\n", r)  # escaped, in the case's block
        self.assertEqual(spacing_problems(r), [])

    def test_a_list_item_cannot_open_a_list_a_heading_or_a_fence(self):
        """An agent's own `1. `, `- `, `# ` or ``` at the start of a step, an out-of-scope item, a not-tested item or a
        resolved question shows as typed, not as a list in the list item, a heading or a fence."""
        step = "1. Open form"
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "steps": [step, "2) Type 130"]}, PLAN1["cases"][1]]}
        plan["tickets"] = [{**PLAN1["tickets"][0], "plan": {"out_of_scope": ["```x", "# loud"]}}]
        run = {
            **RUN1,
            "not_tested": ["1. Keyboard only", "---"],
            "questions": [{"text": "- Units?", "status": "resolved"}],
        }
        planned = report.render_report(self.rundir("2026-11-23-plan-PROJ-1", plan=plan))  # its steps, before a run
        self.assertIn("\n1. 1\\. Open form\n2. 2\\) Type 130\n", planned)
        self.assertEqual(spacing_problems(planned), [])
        _, r = self.render_run([("form", run)], plan=plan)
        self.assertIn("- Out of scope: ```x\n- Out of scope: # loud\n", r)  # after its label: no fence, no heading
        self.assertIn("- Not tested: 1. Keyboard only\n- Not tested: ---\n", r)
        self.assertIn("- **Q2 (resolved)** - Units? Raised on /form.\n", r)
        self.assertEqual(spacing_problems(r), [])

    def test_a_heading_ending_in_a_hash_keeps_it(self):
        """`Add column #` as a summary, a plan title or a bug title: a trailing ` #` closes an ATX heading and is dropped."""
        plan = {**PLAN1, "title": "Rows #", "tickets": [{**PLAN1["tickets"][0], "summary": "Add column #"}]}
        plan["tickets"][0]["acs"] = [{"id": "AC-1", "text": "Shows vehicle #"}]
        _, r = self.render_run([], plan={**plan, "kind": "plan"})
        self.assertTrue(r.startswith("# PROJ-1 — Add column \\#\n"), r)
        many = {**plan, "tickets": [*plan["tickets"], {"key": "PROJ-2", "summary": "x"}]}
        _, r = self.render_run([], plan=many)
        self.assertTrue(r.startswith("# Rows \\#\n"), r)
        bug = {"route": "/form", "title": "Column #", "severity": "LOW", "classification": "CONFIRMED"}
        _, r = self.render_run([("form", {**RUN1, "bugs": [bug]})], plan=PLAN1_ANSWERED)
        self.assertIn("### Column \\# · LOW\n", r)

    def test_summary_lines_are_html_escaped_once(self):  # `\|` showed as typed; a case title was escaped twice
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "title": "a|b <i>x</i> & c\\d"}, PLAN1["cases"][1]]}
        planned = report.render_report(self.rundir("2026-11-23-plan-PROJ-1", plan=plan))
        self.assertIn("<summary>TC-1 a|b &lt;i&gt;x&lt;/i&gt; &amp; c\\d · P1 · AC-1</summary>", planned)  # HTML
        _, r = self.render_run([("form", {**RUN1, "target": "/f|g"})], plan=plan)
        self.assertEqual(row(r, "TC-1")[0], "TC-1 a\\|b &lt;i>x&lt;/i> &amp; c\\\\d (AC-1)")  # escaped once, in a cell
        self.assertNotIn("<i>", r + planned)

    def test_reason_and_case_lines_escape_case_id_and_ac(self):  # the only place ids reached the report unescaped
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "id": "<img src=x onerror=alert(1)>", "ac": "<b>AC</b>"}]}
        d, r = self.render_run(
            [("form", {**RUN1, "cases": [{"id": "<img src=x onerror=alert(1)>", "status": "FAIL"}]})], plan=plan
        )
        self.assertIn("\n\n&lt;img src=x onerror=alert(1)> failed (&lt;b>AC&lt;/b>)\n\n", self.handoff(d))  # the reason
        self.assertIn("| &lt;img src=x onerror=alert(1)> Save 130 (&lt;B>AC&lt;/B>) | ❌ Failed |", r)  # AC: upper
        for text in (r, self.handoff(d)):
            self.assertNotIn("<img", text)
            self.assertNotIn("<b>", text)


class ExplorationNotes(Rendering):
    """What an explore run's explorers leave for later: their leads and why they stopped, as REPORT.md shows them."""

    def test_leads_are_checked_and_shown(self):
        with self.assertRaises(ValueError):
            run_folder.check_report_fields({"leads": "look at /zones"})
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
            "- Not followed up: /zones/:id/history History tab: edits keep a log.\n", section(r, "Not checked")
        )
        self.assertEqual(r.count("History tab"), 1)

    def test_stop_reason_is_left_out_of_the_report(self):  # run_folder.check_run checks it (test_run_folder.Shape)
        _, r = self.render_run(
            [("form", {**RUN_FORM, "stop_reason": "diminishing_returns", "notes": "tried the form"})]
        )
        self.assertNotIn("diminishing_returns", r)  # the explorer's own field: the stakeholder report leaves it out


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
    """The adaptive report: each section only when it has something to say, in the canonical order, a ticket's own
    sections once per ticket (six sections in plain words, from nine)."""

    def test_a_clean_bug_fix_is_the_mandatory_sections(self):
        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"])
        d = self.rundir("PROJ-5", plan=BUG_FIX_PLAN, runs=[("form", BUG_FIX_RUN)])
        for n in (1, 2, 3):
            (d / "evidence" / f"TC-{n}.png").write_bytes(b"png")
        path, handoff = report.write_report_with_handoff(d)
        r = path.read_text()
        self.assertEqual(sections(r), ["Tests"])  # nothing to do, no bug, question or gap: nothing else
        self.assertIn("\n**PASSED** · 3 of 3 tests passed · no bugs\n\nBuild 2.0 · ", r)
        self.assertNotIn("Report validation warnings", handoff)
        # With evidence_error (no files on disk), the same sections and no gap
        err_run = {**BUG_FIX_RUN, "cases": [{**c, "evidence_error": "no renderer"} for c in BUG_FIX_RUN["cases"]]}
        d2 = self.rundir("PROJ-5-err", plan=BUG_FIX_PLAN, runs=[("form", err_run)])
        path2, handoff2 = report.write_report_with_handoff(d2)
        self.assertEqual(sections(path2.read_text()), ["Tests"])
        self.assertNotIn("Report validation warnings", handoff2)

    def test_a_bugs_title_in_what_to_do_next_is_escaped_once(self):  # one_line, then paragraph: `a\\\|b`
        bug = {"id": "BUG-1", "route": "/form", "title": "Speed a|b cuts\nthe_limit", "severity": "HIGH"}
        run = {**BUG_FIX_RUN, "bugs": [bug]}
        d = self.rundir("PROJ-5", plan=BUG_FIX_PLAN, runs=[("form", run)])
        r = report.write_report_with_handoff(d)[0].read_text()
        said = section(r, "What to do next")
        self.assertIn("1. Fix Speed a\\|b cuts the_limit.\n", said)  # one line, named once
        self.assertNotIn("\\\\", said)
        self.assertNotIn("<br>", said)

    def test_a_complex_feature_has_every_ticket_section(self):
        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"])
        plan = {
            **PLAN1,
            "objective": "Prove the speed limit holds at its edges.",
            "may_change": ["create zones named qa-sdet-…"],
            "cases": [{**PLAN1["cases"][0], "impact_ids": ["IMP-1"]}, PLAN1["cases"][1]],
            "questions": [
                {"text": "Q1 [HIGH] Is 0 a valid speed?", "assumption": "0 is valid (the label says 0-130)"},
                {"text": "Q2 Units?", "status": "resolved", "answer": "km/h", "resolution_impact": "TC-1 stands"},
            ],
            "impact_map": [
                {
                    "id": "IMP-1",
                    "area": "Zones",
                    "component": "Speed column",
                    "expected": "Shows the saved limit",
                    "relationship": "src/speed.js feeds it",
                    "covering_cases": ["TC-1"],
                }
            ],
            "source_analysis": {
                "revision": "main@abc1234",
                "summary": "The limit is checked in the form and again by the API.",
                "components": [{"component": "SpeedField", "location": "src/speed.js:12", "responsibility": "input"}],
                "execution_flow": ["The form posts", "The API validates"],
                "observations": [{"status": "confirmed", "text": "The API rejects 131"}, "Rounding may differ"],
                "ruled_out": [{"route": "/reports", "reason": "Reads the limit only"}],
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
        run_folder.brief(d, "form").write_text(Layout.APPROVED)
        path, handoff = report.write_report_with_handoff(d)
        r = path.read_text()
        self.assertEqual(sections(r), [t for t, _, _ in report_sections.SECTIONS if t != "Pages explored"])
        self.assertNotIn("Report validation warnings", handoff)
        self.assertIn("- Checked 1 of 1 place the change touches.\n", section(r, "Not checked"))
        for code in ("src/speed.js", "SpeedField", "main@abc1234", "The API validates", "qa-sdet-zone", "/reports"):
            self.assertNotIn(code, r)  # the trace's conclusions only; the changes made are the handoff's
        self.assertIn("qa-sdet-zone-9", handoff)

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
                self.assertNotRegex(r, r"(?m)^## \d")  # unnumbered
                names = [x.split(":")[0] for x in sections(r)]
                self.assertTrue(names, r)  # never an empty report
                order = [t for t, _, _ in report_sections.SECTIONS]
                self.assertEqual([t for t in order if t in names], list(dict.fromkeys(names)))  # canonical order
                self.assertEqual(spacing_problems(r), [])
                self.assertEqual(spacing_problems(handoff), [])
                self.assertNotIn("\n\n\n", r + handoff)
                self.assertNotIn("Report validation warnings", handoff)


class Traceability(Rendering):
    """ACs: each test names its ACs, an AC with no test is under Not checked, and the Jira comment words each AC's
    status (the rules: test_results.TicketJudgments)."""

    def test_each_ac_is_named_beside_its_tests_and_its_status_worded_in_the_comment(self):
        acs = [{"id": f"AC-{n}", "text": f"rule {n}"} for n in range(1, 7)]
        plan = {
            **PLAN1,
            "questions": ["Q1 [BLOCKING] Does AC-6 count 0?"],
            "tickets": [{**PLAN1["tickets"][0], "acs": acs}],
            "cases": [
                {"id": f"TC-{n}", "ticket": "PROJ-1", "ac": ac, "title": f"t{n}", "route": "/form"}
                for n, ac in ((1, "AC-1"), (2, "AC-2"), (3, "AC-3"), (4, "AC-3"), (5, "AC-5"), (6, "AC-6"))
            ],
        }
        said = {1: "PASS", 2: "FAIL", 3: "PASS", 4: "BLOCKED", 5: "INCONCLUSIVE", 6: "PASS"}
        run = {**RUN1, "cases": [{"id": f"TC-{n}", "status": s} for n, s in said.items()]}
        d, r = self.render_run([("form", run)], plan=plan)
        self.assertIn(
            "- ✅ AC-1 rule 1\n- ❌ AC-2 rule 2\n- ⚠️ AC-3 rule 3\n- ⏭️ AC-4 rule 4\n- ⚠️ AC-5 rule 5\n- ⚠️ AC-6 rule 6\n",
            (d / "JIRA.md").read_text(),
        )
        self.assertIn("\n**FAILED** · 3 of 6 tests passed · Tested 3 of 6 ticket ACs · no bugs\n", r)
        tests = section(r, "Tests")
        self.assertEqual([row(tests, f"TC-{n}")[0] for n in (3, 4)], ["TC-3 t3 (AC-3)", "TC-4 t4 (AC-3)"])
        self.assertEqual(
            section(r, "Acceptance criteria"),
            "\n- ✅ **AC-1** rule 1. Passed: TC-1.\n- ❌ **AC-2** rule 2. Failed: TC-2.\n"
            "- ⚠️ **AC-3** rule 3. Partly met: TC-3 passed; TC-4 blocked.\n"
            "- ⏭️ **AC-4** rule 4. Not tested: no test covers it.\n- ❓ **AC-5** rule 5. Unclear: see Q3.\n"
            "- ❓ **AC-6** rule 6. Unclear: see Q1.\n\n",
        )  # each criterion once, with its text, its result in the Tests table's words and the tests behind it
        self.assertIn("Add a test for AC-4, then run it.", section(r, "What to do next"))
        self.assertEqual(sections(r)[:2], ["What to do next", "Acceptance criteria"])
        self.assertEqual(r.count("rule 1"), 1)  # an AC's text is said once, in Acceptance criteria; elsewhere its id

    def test_a_pass_from_an_earlier_build_is_said_as_such(self):
        kept = {"id": "TC-1", "status": "PASS", "build": "1.40"}  # carry_prior kept it: a --retest ran TC-2 only
        _, r = self.render_run([("form", {**RUN1, "cases": [kept, RUN1["cases"][1]]})], plan=PLAN1_ANSWERED)
        self.assertEqual(row(section(r, "Tests"), "TC-1")[1:4:2], ["✅ Passed (build 1.40)", ""])
        self.assertIn("\n**PASSED** · 2 of 2 tests passed · Tested 2 of 2 ticket ACs · no bugs\n", r)
        self.assertIn("- TC-1 passed on build 1.40 and was not re-run on this build.\n", section(r, "Not checked"))

    def test_an_exploration_has_no_traceability(self):
        d = self.rundir(
            "2026-11-23-e", plan={"kind": "explore"}, runs=[("f", {**RUN_FORM, "mode": "explore", "cases": []})]
        )
        r = report.render_report(d)
        self.assertIsNone(section(r, "Tests"))  # no cases: no tests and no ACs
        self.assertNotIn("AC-", r)


class Preconditions(Rendering):
    """The environment line: only the fields filled, never a secret; the plan's test data stays out of REPORT.md."""

    def test_the_test_data_stays_out_and_the_environment_is_the_runs(self):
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
        self.assertTrue(section(r, "Tests").startswith("\n| Test |"), r)  # no test data line
        self.assertIn(" · https://qa.example · Edge · as role editor · ", r)  # the run's browser, not the plan's
        for gone in ("abcdefghijklmnopqrst", "Test data", "qa-sdet-zone-1", "speed-v2"):
            self.assertNotIn(gone, r)

    def test_a_plan_with_nothing_recorded_says_so(self):  # nothing recorded: no line
        _, r = self.render_run([], plan={**PLAN1, "kind": "plan", "env": {}})
        self.assertNotIn("Test data:", r)
        self.assertNotIn("No preconditions", r)


class ResultsColumns(Rendering):
    """Tests: where an expected result comes from, the five status words, and their count."""

    def test_the_expected_behavior_source_follows_its_chain(self):
        base = {"ticket": "PROJ-1", "route": "/form", "steps": ["s"]}
        cases = [
            {**base, "id": "TC-1", "title": "given", "ac": "AC-1", "expected": "x", "expected_source": "Design doc v3"},
            {**base, "id": "TC-2", "title": "an AC", "ac": "AC-1, AC-2"},
            {**base, "id": "TC-3", "title": "asked", "expected": "See Q1 for the rule"},
            {**base, "id": "TC-4", "title": "read (from code)", "expected": "x"},
            {**base, "id": "TC-5", "title": "guard", "technique": "negative"},
            {**base, "id": "TC-6", "title": "plain"},
        ]
        _, r = self.render_run([], plan={**PLAN1, "cases": cases})  # before a run: each test's expected result
        tests = section(r, "Tests")
        self.assertIn(
            "\n<details><summary>TC-1 given · AC-1</summary>\n\n1. s\n\n**Expected:** x. (source: Design doc v3)\n",
            tests,
        )
        self.assertIn("\n<details><summary>TC-2 an AC · AC-1, AC-2</summary>\n", tests)
        self.assertIn("\n<details><summary>TC-6 plain</summary>\n", tests)  # no AC and no place: none said

    def test_the_five_statuses_and_their_aliases_read_alike_in_the_report_and_the_comment(self):
        cases = [{"id": f"TC-{n}", "ticket": "PROJ-1", "title": f"t{n}", "route": "/form"} for n in range(1, 8)]
        said = ["PASS", "FAIL", "BLOCKED", "NOT_RUN", "QUESTION", "INCONCLUSIVE", "not executed"]
        run = {**RUN1, "cases": [{"id": f"TC-{n}", "status": s, "actual": "x"} for n, s in enumerate(said, 1)]}
        d, r = self.render_run([("form", run)], plan={**PLAN1_ANSWERED, "cases": cases})
        res = section(r, "Tests")
        words = ["✅ Passed", "❌ Failed", "⛔ Blocked", "Not run", "❓ Unclear", "❓ Unclear", "Not run"]
        self.assertEqual([row(res, f"TC-{n}")[1] for n in range(1, 8)], words)
        self.assertEqual(words, [report_sections.RESULT_CELL[x] for x in core.CASE_STATUSES] + words[5:])
        self.assertIn("\n**FAILED** · 1 of 7 tests passed · Tested 0 of 2 ticket ACs · no bugs\n", r)
        comment = (d / "JIRA.md").read_text()
        symbols = ["✅", "❌", "⚠️", "⏭️", "⚠️", "⚠️", "⏭️"]
        for n, symbol in enumerate(symbols, 1):  # every one, the pass too
            self.assertIn(f"- {symbol} TC-{n} t{n}\n", comment)
        self.assertIn("**QA Status: FAIL** ❌", comment)
        self.assertIn("\n**FAILED** · ", r)


class FindingsSection(Rendering):
    """Bugs: one entry per bug, read from its draft: where, what was expected and what happened, its files."""

    def test_a_bug_says_where_what_was_expected_and_got_and_its_files(self):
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
        f = section((d / "REPORT.md").read_text(), "Bugs")
        first, second = f.split("### Toast flickers")
        self.assertEqual(
            first,
            "\n### BUG-1 Speed accepts 131 · HIGH\n\nOn /form, found by TC-2.\n\n"
            "**Expected:** An error. **Got:** Saved.\n\n"
            "Files: [bug draft](bugs/BUG-1.md), [repro spec](repro/BUG-1.spec.ts)\n\n",
        )  # its steps, impact and cause are the draft's: one link away
        self.assertEqual(second, " · LOW\n\nOn /form.\n\n")  # no draft: no files
        self.assertNotIn("acli", f)

    def test_a_drafts_ids_are_the_ones_the_report_shows(self):
        """A draft's Oracle line names AC-2 (references/bug-draft.md): Bugs shows it as written, as every other section
        does (found by the plan audit, 2026-12-02)."""
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN_FORM)])
        (d / "bugs/BUG-1.md").write_text(
            NOTES_DRAFT.replace("1. Open", "1. As in TC-2, open").replace(
                "## Expected\nAn error", '## Expected\nAn error — **Oracle:** AC-2: "Rejects 131"'
            )
        )
        report.write_report(d)
        f = section((d / "REPORT.md").read_text(), "Bugs")
        self.assertIn('**Expected:** An error — **Oracle:** AC-2: "Rejects 131". **Got:** Saved.\n', f)
        self.assertNotRegex(f, r"\b(?:TC|AC)-0")  # no padded form beside them

    def test_a_clean_run_has_no_findings(self):
        _, r = self.render_run([("form", RUN1)], plan=PLAN1_ANSWERED)
        self.assertIsNone(section(r, "Bugs"))


class SourceAnalysis(Rendering):
    """The plan's source_analysis stays in plan.json: REPORT.md shows only what the trace concluded."""

    def test_a_black_box_run_has_none_and_a_plan_with_one_shows_it(self):
        _, r = self.render_run([("form", RUN1)], plan=PLAN1_ANSWERED)
        self.assertNotIn("Could not confirm", r)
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
        for said in ("main@abc1234", "Checked twice", "SpeedField", "src/speed.js", "The form posts", "Rounding"):
            self.assertNotIn(said, r)  # the trace stays in plan.json: REPORT.md shows what it concluded
        self.assertIn(  # it read the source, and nothing saved the search that cross-checks it (Q8)
            f"\n- Could not confirm: {impact_map.NOT_RUN}\n", section(r, "Not checked")
        )


class QuestionsSection(Rendering):
    """Questions: every question, why it matters and what is assumed until it is answered, and the answered ones."""

    def test_assumption_and_resolution_are_shown(self):
        plan = {
            **PLAN1,
            "questions": [
                {"text": "Q1 [BLOCKING] Is 0 a valid speed?", "assumption": "0 is valid", "resolution_impact": "TC-1"},
                {"text": "Q2 [LOW] Units?", "status": "resolved", "answer": "km/h", "resolution_impact": "TC-1 stands"},
            ],
        }
        _, r = self.render_run([("form", {**RUN1, "questions": []})], plan=plan)
        self.assertEqual(
            section(r, "Questions"),
            "\n- **Q1 (Blocking)** Is 0 a valid speed?\n  *Assumed for now:* 0 is valid.\n"
            "- **Q2 (resolved)** Units?\n  *Answer:* km/h; TC-1 stands.\n",
        )  # no empty label: an unanswered question has no Answer line
        self.assertIn("\n**BLOCKED** · ", r)  # Q1 is open and blocking
        self.assertIn("1. Answer Q1.\n", section(r, "What to do next"))

    def test_no_question_and_no_inconclusive_case_leaves_the_section_out(self):
        _, r = self.render_run([("form", {**RUN1, "questions": []})], plan={**PLAN1, "questions": []})
        self.assertIsNone(section(r, "Questions"))


class OptionalSections(Rendering):
    """Fields an older plan holds that REPORT.md no longer shows."""

    def test_explicit_regression_rows_and_their_coverage(self):  # an older plan's field: the impact map replaced it
        said = [
            {"area": "/zones list", "reason": "shares the speed rule", "risk": "high", "coverage_status": "verified"},
            {"area": "/map"},
        ]
        _, r = self.render_run([("form", RUN1)], plan={**PLAN1_ANSWERED, "regression_impact": said})
        self.assertNotIn("/zones list", r)
        self.assertNotIn("/map", r)


class JiraLinks(Rendering):
    """The title's ticket key links to Jira only under a valid jiraBaseUrl."""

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
                self.assertEqual(r.splitlines()[0], f"# {want} — Speed limit form")
                self.assertNotIn("javascript", r)
                self.assertEqual(spacing_problems(r), [])


class Validation(Rendering):
    """report.validate_report_artifacts (agent text and files on disk) and report_invariants (the renderer's structure,
    the tests' check since 0.37): [] on every clean render, one named issue for each planted defect; the runtime ones
    surface in the handoff and the plugin log."""

    def rendered(self):
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1_FAIL)])
        (d / "evidence/TC-2.png").write_bytes(b"png")
        report.write_report(d)
        rep = report._gather(d, core.config(), report.judged_read(d, core.config()))
        return d, rep, (d / "REPORT.md").read_text()

    def test_a_clean_render_has_no_issue_and_each_defect_is_named(self):
        d, rep, r = self.rendered()
        runtime = lambda text: report.validate_report_artifacts(rep, text, rep.drafts, rep.evidence)
        check = lambda text, drafts=None: report_invariants.issues(d, text, drafts or rep.drafts)
        self.assertEqual((runtime(r), check(r)), ([], []))
        at_runtime = {
            "uncited file": (
                r.replace("[screenshot](evidence/TC-2.png)", "[screenshot](evidence/x.png)"),
                "evidence/x.png is cited but is no evidence file",
            ),
            "placeholder": (r.replace("Reject 131", "[Scenario]", 1), "unfilled placeholder: [Scenario]"),
            "command": (r + "\nacli jira workitem create --project PROJ\n", "holds a command (acli jira"),
            "secret": (r + "\nAuthorization: Bearer abcdefghijklmnopqrst\n", "REPORT.md holds a secret-shaped value"),
            "source file": (r.replace("Reject 131", "Reject 131 in src/form.tsx", 1), "names code (src/form.tsx)"),
            "data folder": (r + "\nSee .data/consumers.json.\n", "names code (.data/consumers.json)"),
            "revision": (r + "\nTraced at main@abc1234.\n", "names code (main@abc1234)"),
        }
        for name, (text, said) in at_runtime.items():
            with self.subTest(name):
                self.assertTrue(any(said in x for x in runtime(text)), runtime(text))
        # a link's target is a file of the folder, not a code name; a comment is checked the same way
        self.assertEqual(
            runtime(r + "\n[repro spec](repro/BUG-1.spec.ts)\n")[-1:],
            ["repro/BUG-1.spec.ts is cited but is no evidence file of this folder"],
        )
        self.assertEqual(runtime(r + "\nType `?role=admin` in the address.\n"), [])  # what a user types, as code
        self.assertEqual(runtime(r + "\nRecord 5f3e2a1b9c not found.\n"), [])  # an app's id is no revision
        rep.folder.plan["source_analysis"] = {"revision": "main@3f9e2c1d8b"}  # the one revision a report can leak
        self.assertIn(
            "REPORT.md names code (3f9e2c1d8b): write it in the app's words", runtime(r + "\nAt 3f9e2c1d8b.\n")
        )
        named = {"JIRA.md": rep.drafts["JIRA.md"] + "\n- see src/pattern.js\n"}
        self.assertIn(
            "JIRA.md names code (src/pattern.js): write it in the app's words",
            report.validate_report_artifacts(rep, r, named, rep.evidence),
        )
        tc2 = next(x for x in r.splitlines() if x.startswith("| TC-2 "))
        structure = {
            "linked twice": (r + "\n[screenshot](evidence/TC-2.png)\n", "evidence/TC-2.png is linked twice"),
            "row twice": (r.replace(tc2, f"{tc2}\n{tc2}"), "case TC-2 is listed twice in Tests"),
            "columns": (r.replace(tc2, tc2 + " x |"), "a Tests row does not have its 5 columns"),
            "outcome": (r.replace("\n**FAILED** · ", "\n**PASSED** · "), "status line is not FAILED"),
            "order": (r.replace("## Tests", "## Not checked"), "not in the canonical order"),
            "unknown": (r.replace("## Tests", "## Overview"), "unknown section 'Overview'"),
            "boilerplate": (r.replace("131 saved.", "Pending."), "boilerplate 'Pending'"),
        }
        for name, (text, said) in structure.items():
            with self.subTest(name):
                self.assertTrue(any(said in x for x in check(text)), check(text))
        comment = {"JIRA.md": rep.drafts["JIRA.md"].replace("QA Status: FAIL", "QA Status: PASS")}
        self.assertTrue(
            any("JIRA.md says PASS; expected FAIL (REPORT.md: FAILED)" in x for x in check(r, comment)),
            check(r, comment),
        )
        self.assertEqual(runtime(r.replace(tc2, f"{tc2}\n{tc2}")), [])  # structure: not checked at runtime
        missing = report_sections.EvidenceItem(label="screenshot", desc="x", rel="evidence/TC-2.png")
        (d / "evidence/TC-2.png").write_bytes(b"")
        self.assertIn(
            "evidence/TC-2.png is missing or empty",
            report.validate_report_artifacts(rep, r, rep.drafts, [missing]),
        )

    def test_an_ac_status_question_or_caveat_printed_otherwise_than_decided_is_named(self):  # #21
        d, rep, r = self.rendered()
        check = lambda text, drafts=None: report_invariants.issues(d, text, drafts or rep.drafts)
        jira = lambda old, new: {"JIRA.md": rep.drafts["JIRA.md"].replace(old, new)}
        planted = {
            "ac status in jira": (
                r,
                jira("- ❌ AC-2 Rejects 131", "- ✅ AC-2 Rejects 131"),
                "JIRA.md missing ❌ AC-2 for AC status Not Met",
            ),
            "question id": (r.replace("**Q2 (resolved)**", "**Q3 (resolved)**"), None, "Questions lists"),
            "question rank": (r.replace("**Q1 (resolved)**", "**Q1 (Low)**"), None, "Questions lists"),
        }
        for name, (text, drafts, said) in planted.items():
            with self.subTest(name):
                self.assertTrue(any(said in x for x in check(text, drafts)), check(text, drafts))
        with self.subTest("caveat line"):  # TC-2's failure with no image: the caveat names it
            (d / "evidence/TC-2.png").unlink()
            report.write_report(d)
            r2 = (d / "REPORT.md").read_text()
            self.assertIn("- No screenshot: TC-2.\n", r2)
            said = report_invariants.issues(d, r2.replace("- No screenshot: TC-2.\n", "- No screenshot: TC-9.\n"), {})
            self.assertTrue(any("- No screenshot: does not name TC-2" in x for x in said), said)

    def test_an_affected_location_printed_otherwise_than_the_impact_map_decided_is_named(self):  # #20

        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "covering_cases": ["TC-9"]},  # no such case
        ]
        d = self.rundir("PROJ-1", plan={**PLAN1_ANSWERED, "impact_map": impact}, runs=[("form", RUN1)])
        report.write_report(d)
        r, drafts = (d / "REPORT.md").read_text(), report_invariants.drafts_of(d)
        check = lambda text, comments=None: report_invariants.issues(d, text, comments or drafts)
        self.assertEqual(check(r), [])
        self.assertIn("- Checked 1 of 2 places the change touches.\n- Reports: no test on its page.\n", r)
        self.assertIn(  # TC-9 is no case of the plan: as before #20, it verified Reports
            "Not checked does not say '- Checked 1 of 2 places the change touches.', as the impact map",
            check(r.replace("Checked 1 of 2 places", "Checked 2 of 2 places")),
        )
        # Plan-stage JIRA.md also reflects the impact map's covered count
        dp = self.rundir("PROJ-1-plan", plan={**PLAN1_ANSWERED, "kind": "plan", "impact_map": impact})
        report.write_report(dp)
        self.assertIn("1 of 2 affected locations: Speed form.", (dp / "JIRA.md").read_text())

    def test_a_passed_outcome_over_an_open_blocking_question_is_named(self):
        d, _, r = self.rendered()
        plan = json.loads(run_folder.plan(d).read_text())
        run_folder.plan(d).write_text(json.dumps({**plan, "questions": ["Q1 [BLOCKING] Is 0 valid?"]}))
        text = r.replace("\n**FAILED** · ", "\n**PASSED** · ")
        issues = report_invariants.issues(d, text, {})
        self.assertIn("the outcome is PASSED despite an open blocking question", issues)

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
        cases = [{**PLAN1["cases"][0], "title": "[Scenario]"}, PLAN1["cases"][1]]
        plan = {**PLAN1_ANSWERED, "cases": cases}
        d = self.rundir("tickets/PROJ-1", plan=plan, runs=[("form", RUN1)])  # a template placeholder left in a title
        (path, handoff), free = self.lock_free_at_each_notice(d)
        self.assertEqual(free, [True])  # its notice never waits on the report's own qa-out lock
        self.assertIn(
            "## Report validation warnings\n\n- REPORT.md holds an unfilled placeholder: [Scenario]\n"
            "- JIRA.md holds an unfilled placeholder: [Scenario]\n",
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
            mock.patch.object(report, "_history_stamp", side_effect=KeyError("history")),
        ):
            _, free = self.lock_free_at_each_notice(d)
        self.assertEqual(free, [True, True])  # history_error and report_error


class JudgedRead(Rendering):
    """report.judged_read, the one read of a run folder the renderer builds its Report from and the invariants check."""

    def test_the_read_holds_what_the_report_prints_the_unknown_ac_warning_included(self):
        cases = [PLAN1["cases"][0], {**PLAN1["cases"][1], "ac": "AC-9"}]  # PROJ-1 has no AC-9
        d = self.rundir("PROJ-1", plan={**PLAN1, "cases": cases}, runs=[("form", RUN1)])
        report.write_report(d)
        got = report.judged_read(d, core.config())
        warning = "TC-2 names AC-9, which PROJ-1 doesn't have: fix the case's `ac` in plan.json"
        self.assertIn(warning, got.fr.warnings)
        self.assertIn(report_sections.sentence(warning), (d / "REPORT.md").read_text())
        self.assertEqual([name for name, _ in got.d.runs], [name for name, _ in results.load_run(d).runs])
        self.assertEqual([target for target, _ in got.triaged], ["/form"])
        self.assertEqual([target for target, _ in got.changed], ["/form"])
        self.assertEqual(got.audited, {})  # no bug, no audit


class EvidenceReaders(Rendering):
    """#72: what REPORT.md and the handoff read of the evidence images."""

    H = core.bug_hash("/form", "131 saved")
    BUG = {
        "route": "/form",
        "title": "Speed accepts 131",
        "symptom": "131 saved",
        "severity": "HIGH",
        "classification": "CONFIRMED",
        "draft_path": "bugs/BUG-1.md",
    }

    def bug_folder(self, cases):
        d = self.rundir(
            "2026-11-25-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "cases": cases, "bugs": [self.BUG]})]
        )
        (d / "bugs/BUG-1.md").write_text(good_draft(self.H))
        (d / "repro/BUG-1.spec.ts").write_text(GOOD_SPEC)
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        return d

    def test_an_image_that_is_not_a_readable_png_is_not_reported_as_annotated(self):
        """A4: png_annotated's None (no PNG, or one cut short) was taken as annotated."""
        from test_evidence import sample_png

        d = self.rundir("r")
        (d / "evidence/TC-1.png").write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 64)  # JPEG bytes under .png
        whole = sample_png(64, 48)
        (d / "evidence/TC-2.png").write_bytes(whole[: len(whole) // 2])
        self.assertTrue(report_blocks.is_plain_screenshot(d, {}, "evidence/TC-1.png"))
        self.assertTrue(report_blocks.is_plain_screenshot(d, {}, "evidence/TC-2.png"))

    def test_two_cases_failing_on_one_bug_link_its_image_once(self):
        """E7: `--evidence BUG-<m>.png` is allowed on each FAIL naming BUG-<m> (qa-explorer.md step 5); both rows linked
        it, which breaks report_invariants' 'each evidence file linked once'. The first case's row links it."""
        cases = [
            {"id": "TC-1", "status": "FAIL", "actual": "x", "bug": "BUG-1", "evidence": ["evidence/BUG-1.png"]},
            {"id": "TC-2", "status": "FAIL", "actual": "y", "bug": "BUG-1", "evidence": ["evidence/BUG-1.png"]},
        ]
        d = self.bug_folder(cases)
        report.write_report(d)
        self.assertEqual(report_invariants.written(d), [])
        text = (d / "REPORT.md").read_text()
        self.assertIn("evidence/BUG-1.png", row(text, "TC-1")[-1])
        self.assertNotIn("evidence/BUG-1.png", row(text, "TC-2")[-1])

    def test_a_kept_pass_links_its_screenshot(self):
        """E8: a pass kept from an earlier build is listed in Tests, but build_evidence was given only this
        build's cases: its screenshot on disk was never registered, so its row showed `—`."""
        old = {**RUN1, "target": "/a", "build": "1.41", "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"}]}
        new = {**RUN1, "build": "1.42", "cases": [{"id": "TC-2", "status": "PASS", "actual": "Error shown"}]}
        d = self.rundir("2026-11-25-PROJ-1", plan=PLAN1_ANSWERED, runs=[("a", old), ("form", new)])
        for cid in ("TC-1", "TC-2"):
            (d / f"evidence/{cid}.png").write_bytes(b"png")
        report.write_report(d)
        cells = row((d / "REPORT.md").read_text(), "TC-1")
        self.assertIn("✅ Passed (build 1.41)", cells)
        self.assertIn("evidence/TC-1.png", cells[-1])
        self.assertEqual(report_invariants.written(d), [])

    def test_the_evidence_folder_is_listed_once_per_report(self):
        """I1: each reader listed evidence/ again: 4 or more times a case (the registry, its row, each defect, the
        caveat), and each bug's every reader."""
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": "Saved"},
            {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"},
        ]
        d = self.bug_folder(cases)
        for name in ("TC-1.png", "TC-2-open.png", "BUG-1-after.png", "BUG-1.webm"):
            (d / "evidence" / name).write_bytes(b"png")
        ev, listed = str(d / "evidence"), []
        real_iterdir, real_listdir, real_scandir = Path.iterdir, os.listdir, os.scandir

        def iterdir(p):
            listed.append(str(p))
            return real_iterdir(p)

        def listdir(p="."):
            listed.append(str(p))
            return real_listdir(p)

        def scandir(p="."):
            listed.append(str(p))
            return real_scandir(p)

        with (
            mock.patch.object(Path, "iterdir", iterdir),
            mock.patch("os.listdir", listdir),
            mock.patch("os.scandir", scandir),
        ):
            text, _, handoff = report.render_report_bundle(d)
        self.assertEqual(listed.count(ev), 1, listed)
        for x in ("TC-1.png", "TC-2-open.png", "BUG-1-after.png", "BUG-1.webm"):
            self.assertIn(f"evidence/{x}", text + handoff)

    def test_a_case_id_of_another_shape_gets_the_caveat_unless_it_has_its_image(self):
        """I2: every FAIL lacking an image is a caveat, whatever its id; a PASS takes none (the user's call)."""
        plan = {**PLAN1_ANSWERED, "cases": [{**PLAN1["cases"][0], "id": "home-search"}]}
        case = {"id": "home-search", "status": "FAIL", "actual": "Not saved"}
        passed = {"id": "home-search", "status": "PASS", "actual": "Saved"}
        d0 = self.rundir("2026-11-25-PROJ-1-pass", plan=plan, runs=[("form", {**RUN1, "cases": [passed]})])
        self.assertNotIn("No screenshot", report.render_report(d0))
        d = self.rundir("2026-11-25-PROJ-1", plan=plan, runs=[("form", {**RUN1, "cases": [case]})])
        self.assertIn("- No screenshot: home-search.\n", report.render_report(d))
        (d / "evidence/shot.png").write_bytes(png())
        run_folder.run_file(d, "form").write_text(
            json.dumps({**RUN1, "cases": [{**case, "evidence": ["evidence/shot.png"]}]})
        )
        self.assertNotIn("has no screenshot", report.render_report(d))

    def test_a_video_over_10_mb_is_said_in_the_handoff(self):
        """I3: the handoff lists a bug's video to attach by hand whatever its size."""
        d = self.bug_folder([{"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}])
        video = d / "evidence/BUG-1.webm"
        video.write_bytes(b"x")
        self.assertNotIn("over 10 MB", report.render_handoff(d))
        with video.open("r+b") as f:
            f.truncate(11 * 1024 * 1024)
        h = report.render_handoff(d)
        self.assertIn("# evidence/BUG-1.webm is 11 MB, over 10 MB:", h)


if __name__ == "__main__":
    unittest.main()


class ImpactMap(Rendering):
    """How REPORT.md, its handoff and the Jira comment word the impact map (qa_sdet.impact_map decides it: its tests are
    tests/test_impact_map.py)."""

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
               "bugs": [{"route": "/form", "title": "Saves 131", "severity": "HIGH", "classification": "CONFIRMED",
                         "draft_path": "bugs/BUG-1.md"}]}  # fmt: skip
        _, r = self.render_run([("form", run)], plan=self.plan())
        limits = section(r, "Not checked")
        self.assertIn(  # the count, then each place not checked with why: blocked, left out, no test, unconfirmed
            "- Checked 1 of 5 places the change touches.\n"
            "- Zone list: not checked (TC-3 blocked).\n"
            "- Billing export: left out: needs production data.\n"
            "- Reports: no test on its page.\n"
            "- Could not confirm: Not traced: the billing service (no repo).\n"
            "- Could not confirm: Uncertain: the cache's time to live.\n",
            limits,
        )
        self.assertNotIn("Speed form", limits)  # verified
        self.assertNotIn("Limit validation", limits)  # its test failed: BUG-1 says why
        for said in ("zones -> limits -> zones", "the code map matched", "Traced the limit", "IMP-", "direct", "High"):
            self.assertNotIn(said, limits)  # the trace's own record stays in plan.json

    def test_sign_off_lists_a_failure_no_defect_explains_beside_one_a_defect_does(self):
        """Found by review: any bug with a case that found it hid every unmet AC and every failed location."""
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "130 refused"},
                                 {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"},
                                 {"id": "TC-3", "status": "PASS"}],
               "bugs": [{"route": "/form", "title": "Saves 131", "severity": "HIGH", "classification": "CONFIRMED",
                         "draft_path": "bugs/BUG-1.md"}]}  # fmt: skip
        _, r = self.render_run([("form", run)], plan=self.plan())
        needed = section(r, "What to do next")
        self.assertIn("1. Fix BUG-1 (Saves 131), then retest TC-2.\n", needed)
        self.assertEqual(needed.count("TC-2"), 1)  # BUG-1's fix line covers it
        self.assertIn("TC-1", needed)  # a failure no bug explains: it stays something to do

    def test_the_jira_comment_records_failed_blocked_and_defect_states(self):
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"},
                                 {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"},
                                 {"id": "TC-3", "status": "BLOCKED", "notes": "no zone"}],
               "bugs": [{"route": "/form", "title": "Saves 131", "severity": "HIGH", "classification": "CONFIRMED",
                         "draft_path": "bugs/BUG-1.md"}]}  # fmt: skip
        d, _ = self.render_run([("form", run)], plan=self.plan())
        comment = (d / "JIRA.md").read_text()
        self.assertTrue(comment.startswith("**QA Status: FAIL** ❌\n"), comment)
        self.assertIn("- ✅ TC-1 Save 130\n- ❌ TC-2 Reject 131\n- ⚠️ TC-3 List\n", comment)
        self.assertIn("\n**Defects**\n\n- New finding: BUG-1 (HIGH) Saves 131\n", comment)

    def test_a_location_the_map_leaves_uncovered_reads_not_covered_everywhere(self):  # #20, behaviour change 1
        """A covering case the plan lacks (TC-9) or one on another page (TC-1 for /zones) covers nothing: before a run,
        in REPORT.md and the plan's Jira comment; after one, in REPORT.md."""
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "covering_cases": ["TC-9"]},
            {"id": "IMP-3", "area": "Zones", "route": "/zones", "covering_cases": ["TC-1"]},
        ]
        d, r = self.render_run([], plan=self.plan(kind="plan", impact=impact))
        self.assertIn("1. Add a test for Reports.\n2. Add a test for Zones.\n", section(r, "What to do next"))
        self.assertIn("- Reports: no test on its page.\n- Zones: no test on its page.\n", section(r, "Not checked"))
        self.assertNotIn("Speed form", section(r, "Not checked"))  # TC-1 covers it
        comment = (d / "JIRA.md").read_text()
        self.assertIn("3 cases cover 2 of 2 acceptance criteria and 1 of 3 affected locations: Speed form.", comment)
        self.assertIn("No case yet: Reports; Zones.", comment)
        run = {**RUN1, "cases": [*RUN1["cases"], {"id": "TC-3", "status": "PASS"}, {"id": "TC-9", "status": "PASS"}]}
        d, r = self.render_run([("form", run)], plan=self.plan(impact=impact))
        self.assertIn(  # TC-9 passed, but no plan case is TC-9
            "- Checked 1 of 3 places the change touches.\n"
            "- Reports: no test on its page.\n"
            "- Zones: no test on its page.\n",
            section(r, "Not checked"),
        )
        self.assertTrue((d / "JIRA.md").read_text().startswith("**QA Status: PASS** ✅\n"))

    def test_a_case_names_only_the_locations_it_covers(self):  # #20: Tests never names one it doesn't cover
        cases = [*PLAN1["cases"], {"id": "TC-3", "ticket": "PROJ-1", "title": "List", "route": "/list",
                                   "impact_ids": ["IMP-1", "IMP-2", "IMP-3"]}]  # fmt: skip
        impact = [
            {"id": "IMP-1", "area": "Zone list", "route": "/list", "covering_cases": ["TC-3"]},
            {"id": "IMP-2", "area": "Zones", "route": "/zones", "covering_cases": ["TC-3"]},  # TC-3 runs on /list
            {"id": "IMP-3", "area": "Reports", "route": "/reports", "covering_cases": ["TC-9"]},  # no such case
        ]
        run = {**RUN1, "cases": [*RUN1["cases"], {"id": "TC-3", "status": "PASS"}]}
        _, r = self.render_run([("form", run)], plan={**self.plan(impact=impact), "cases": cases})
        self.assertEqual(row(section(r, "Tests"), "TC-3")[0], "TC-3 List (Zone list)")

    def test_an_affected_location_shows_its_component_what_a_user_should_see_and_what_it_needs(self):
        """references/planning.md, "Impact map": a place is named by its area and `component`; `relationship`,
        `dependency_kind` and `risk` are the trace's own words and stay out. An entry without a component (an older
        plan) goes by its area."""
        impact = self.plan()["impact_map"]
        impact[0] = {**impact[0], "component": "Pattern label badge", "expected": "Badge reads 'Zone pattern'",
                     "context": ["role editor", "agency North"]}  # fmt: skip
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "BLOCKED", "notes": "no zone"}, RUN1["cases"][1]]}
        _, r = self.render_run([("form", run)], plan=self.plan(impact=impact))
        limits = section(r, "Not checked")
        self.assertIn("- Speed form, Pattern label badge: not checked (TC-1 blocked).\n", limits)
        self.assertIn("- Zone list: not checked (TC-3 not run).\n", limits)
        for said in ("The form saves the limit", "upstream", "Shared rule"):
            self.assertNotIn(said, r)

    def test_an_unrun_plan_or_an_analysis_shows_its_areas_not_verified_and_asks_no_cases_of_an_analysis(self):
        d, r = self.render_run([], plan=self.plan(kind="plan"))
        self.assertNotIn("places the change touches", r)  # nothing checked any yet
        self.assertIn("- Reports: no test on its page.\n", section(r, "Not checked"))
        self.assertIn("Add a test for Reports.", section(r, "What to do next"))
        analysis = {**self.plan(kind="analysis"), "cases": []}
        for x in analysis["impact_map"]:
            x["covering_cases"] = []
        d, r = self.render_run([], plan=analysis)
        self.assertIn("- Billing export: left out: needs production data.\n", section(r, "Not checked"))
        self.assertNotIn("no test on its page", r)  # an analysis has no cases yet
        self.assertNotIn("Add a test for", r)
        self.assertNotIn(
            "IMP-",
            self.handoff(d).split("Report validation warnings")[-1]
            if "Report validation warnings" in self.handoff(d)
            else "",
        )

    def test_the_handoff_warns_of_an_impacted_area_with_no_case_and_no_reason(self):
        d, _ = self.render_run([("form", RUN1)], plan=self.plan())
        h = self.handoff(d)
        self.assertIn("- IMP-5 (Reports, /reports) has no case on its route and no exclusion_reason\n", h)

    def test_a_shared_endpoints_page_the_impact_map_names_is_listed_once(
        self,
    ):  # the code map's pages: no longer listed
        impact = [{"id": "IMP-1", "area": "Reports page", "route": "/reports", "dependency_kind": "downstream",
                   "risk": "Medium", "relationship": "Same endpoint", "covering_cases": ["TC-1"]}]  # fmt: skip
        _, r = self.render_run([("form", RUN1)], plan=self.plan(impact=impact))
        limits = section(r, "Not checked")
        self.assertIn("- Checked 0 of 1 place the change touches.\n- Reports page: no test on its page.\n", limits)
        self.assertNotIn("/list", limits)

    def test_out_of_scope_findings_render_in_source_analysis_without_affecting_limitations_or_verdict(self):
        note = "Pre-existing rounding bug in /billing widget (outside this ticket)"
        plan = {**PLAN1_ANSWERED, "source_analysis": {"out_of_scope_findings": [note]}}
        _, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertIn("\n**PASSED** · ", r)
        self.assertNotIn(note, r)  # the planner's note on other work: plan.json's, not this ticket's report


class DiscoveryGaps(Rendering):
    """Discovery gaps (GLOSSARY): the places the plan's dependency trace could not follow or confirm, listed under Not
    checked as `Could not confirm:`; none changes the result."""

    RUN = {
        **RUN1,
        "cases": [{**c, "evidence_error": "no screenshot tool"} for c in RUN1["cases"]],
    }  # says why: no image
    GAPS = {
        "inaccessible_areas": ["the billing service (no repo)"],
        "uncertain_areas": ["the cache's time to live"],
        "memory_corrections": ["the code map put the zone list on /zones; it is on /list"],
    }

    def render(self, source=None, runs=None, **plan):
        """REPORT.md of the plan, its dependency search saved with nothing left over: the plan's own gaps alone."""
        plan = {**PLAN1_ANSWERED, **plan, **({"source_analysis": source} if source is not None else {})}
        d, _ = self.render_run([("form", self.RUN)] if runs is None else runs, plan=plan)
        run_folder.consumers(d).write_text(json.dumps({"routes": [], "unresolved": []}))
        report.write_report(d)
        return (d / "REPORT.md").read_text()

    def test_the_plans_inaccessible_and_uncertain_areas_and_memory_corrections_are_listed(self):
        r = self.render({"summary": "Traced the limit.", **self.GAPS})
        self.assertEqual(
            section(r, "Not checked"),
            "\n- Could not confirm: Not traced: the billing service (no repo).\n"
            "- Could not confirm: Uncertain: the cache's time to live.\n"
            "- Could not confirm: Memory corrected: the code map put the zone list on /zones; it is on /list.\n",
        )
        self.assertEqual(r.count("the cache's time to live"), 1)  # listed once
        self.assertNotIn("Traced the limit", r)

    def test_an_open_gap_is_listed_and_leaves_the_result_alone(self):
        r = self.render({"uncertain_areas": ["the cache's time to live"]})
        self.assertIn("\n**PASSED** · 2 of 2 tests passed · Tested 2 of 2 ticket ACs · no bugs\n", r)
        self.assertIn("- Could not confirm: Uncertain: the cache's time to live.\n", section(r, "Not checked"))

    def test_a_plan_with_no_gap_keeps_its_confidence_and_lists_none(self):
        notes = {
            "summary": "Traced the limit.",
            "circular_dependencies": ["zones -> limits -> zones"],
            "memory_verified": "the code map matched the source at HEAD",
            "out_of_scope_findings": ["a rounding bug in /billing"],
        }
        bare = self.render()
        self.assertNotIn("Could not confirm", bare)
        self.assertEqual(self.render(notes), bare)  # the trace's own notes are no gap and stay in plan.json

    def test_a_plans_gap_is_listed_before_a_run(self):
        r = self.render(self.GAPS, runs=[], kind="plan")
        self.assertIn("\n**Not tested yet** · ", r)
        self.assertIn("- Could not confirm: Uncertain: the cache's time to live.\n", section(r, "Not checked"))

    def test_a_new_gap_source_is_listed_with_no_other_report_change(self):
        later = {("finder", "unresolved"): "Not followed by the finder: {}"}
        with mock.patch.dict(impact_map.GAP_SOURCES, later):
            r = self.render(finder={"unresolved": ["the widget the reports page loads by name"]})
            coded = self.render(finder={"unresolved": ["import(widgetName) in ReportsPage.jsx"]})
        self.assertIn(
            "- Could not confirm: Not followed by the finder: the widget the reports page loads by name.\n",
            section(r, "Not checked"),
        )
        self.assertIn(
            "- Could not confirm: 1 more place the dependency trace could not confirm, described in code terms only.\n",
            section(coded, "Not checked"),
        )  # counted, never shown in code terms
        self.assertNotIn("ReportsPage", coded)

    def test_a_traced_plan_without_saved_finder_output_lists_it_as_a_gap(self):  # issue 9, ADR 0013
        """A plan with an impact map was traced; with no .data/consumers.json (made before the finder existed, or
        without `--save`) nothing cross-checked the trace. A plan that read no source (black box) expects none."""
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "exclusion_reason": "the ticket's own page"}]
        d, r = self.render_run([("form", self.RUN)], plan={**PLAN1_ANSWERED, "impact_map": impact})
        self.assertEqual(
            section(r, "Not checked").strip().splitlines()[-1],
            "- Could not confirm: The automatic dependency search was not run: nothing cross-checked the trace.",
        )
        run_folder.consumers(d).write_text(json.dumps({"routes": [], "unresolved": []}))
        self.assertEqual(cli("report", str(d))[0], 0)
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("Could not confirm", r)
        explore = self.render(kind="explore", impact_map=impact)
        self.assertNotIn("Could not confirm", explore)  # a bug hunt traces nothing

    def test_ruled_out_routes_stay_out_of_the_report(self):  # issue 8, ADR 0014: plan.json keeps them
        d = self.rundir("2026-11-23-PROJ-1", runs=[("form", self.RUN)])
        ruled = [
            {"route": "/billing/", "reason": "shares only the Button primitive"},
            {"route": "/admin"},  # no reason: rules nothing out, the plan lint says so
            {"route": "/help", "reason": "imports the  layout wrapper, not the label."},
        ]
        run_folder.consumers(d).write_text(json.dumps({"routes": [], "unresolved": []}))  # the search ran
        for source, want in (({"summary": "x"}, None), ({"ruled_out": ruled}, True)):
            with self.subTest(want):
                run_folder.plan(d).write_text(json.dumps({**PLAN1_ANSWERED, "source_analysis": source}))
                self.assertEqual(cli("report", str(d))[0], 0)
                r = (d / "REPORT.md").read_text()
                self.assertIn("\n**PASSED** · ", r)  # a ruled-out route is no gap
                for said in ("/billing", "/admin", "/help", "Button primitive", "not affected", "Could not confirm"):
                    self.assertNotIn(said, r)

    def test_the_handoff_names_a_finder_route_the_plan_leaves_unaccounted(self):
        d, _ = self.render_run([("form", self.RUN)], plan=PLAN1_ANSWERED)
        run_folder.consumers(d).write_text(json.dumps({"routes": [{"route": "/reports", "component": "Reports"}]}))
        self.assertIn("- the consumer finder reached /reports (Reports), which is neither", self.handoff(d))


class ExcludedAndOmittedAcs(Rendering):
    """Items 2, 4, 5, 6 in verdicts, REPORT.md, JIRA.md and explorer briefs: excluded ACs, out_of_scope/impact
    exclusions naming an AC, 'shares the same code' inferences and omitted source_ac_ids never yield PASS."""

    def test_excluded_ac_dispatches_but_caps_verdict_and_renders_warnings_and_counts(self):
        from qa_sdet import brief, plan_lint

        (self.proj / "qa-rules.md").write_text("- Never delete shared tenants.\n")
        plan = {
            **PLAN1_ANSWERED,
            "tickets": [
                {
                    **PLAN1_ANSWERED["tickets"][0],
                    "source_ac_ids": ["AC-1", "AC-2", "AC-3"],
                    "acs": [
                        {"id": "AC-1", "text": "Saves 0-130", "route": "/form"},
                        {"id": "AC-2", "text": "Rejects 131", "route": "/form"},
                        {
                            "id": "AC-3",
                            "text": "Deleting a shared tenant clears its limits",
                            "route": "/form",
                            "excluded": {
                                "reason": "Forbidden by hard ban on shared tenants",
                                "decided_by": "rule",
                                "ref": "Never delete shared tenants.",
                            },
                        },
                    ],
                }
            ],
            "approvals": {"reviewed": True, "items": []},
        }
        d = self.rundir("2026-12-08-PROJ-1", plan=plan, runs=[("form", RUN1)])
        # Dispatches cleanly (valid excluded AC)
        plan_lint.gate(plan, d, "ticket")
        # Brief labels excluded AC so explorer does not test it
        con = core.connect()
        try:
            job = brief.Job(
                con=con,
                cfg={},
                plan=plan,
                run=d,
                order=brief.Order(),
                mode="ticket",
                page="/form",
                routes=("/form",),
                target="https://qa.example/form",
                slug="form",
                used=[],
                run_id="ticket-form-20261208-0000",
                earlier=None,
                done={},
                given=plan["cases"],
                held=[],
            )
            brief_text = "\n".join(brief.lines(job))
        finally:
            con.close()
        self.assertIn(
            "AC-3: Deleting a shared tenant clears its limits (excluded — do not test: Forbidden by hard ban",
            brief_text,
        )

        # Verdict is PASS WITH NOTES (never PASS), QA Status is BLOCKED
        report.write_report(d)
        self.assertEqual(report_invariants.written(d), [])
        r = (d / "REPORT.md").read_text()
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed · Tested 2 of 3 ticket ACs · no bugs\n", r)
        self.assertIn("Not tested: Forbidden by hard ban on shared tenants.\n", section(r, "Acceptance criteria"))
        self.assertNotIn("AC-3", section(r, "What to do next") or "")  # intentionally excluded: no TODO
        j = (d / "JIRA.md").read_text()
        self.assertTrue(j.startswith("**QA Status: BLOCKED** ⚠️\nTested 2 of 3 ticket ACs\n\n"), j)
        self.assertIn(
            "- ⚠️ AC-3 Deleting a shared tenant clears its limits — not tested: Forbidden by hard ban on shared tenants\n",
            j,
        )
        h = self.handoff(d)
        self.assertIn("⚠️ PASS WITH NOTES", h)
        self.assertIn("AC-3 not tested: Forbidden by hard ban on shared tenants", h)

    def test_out_of_scope_naming_ac_caps_verdict_and_marks_jira_warning(self):
        plan = {
            **PLAN1_ANSWERED,
            "tickets": [
                {
                    **PLAN1_ANSWERED["tickets"][0],
                    "plan": {"out_of_scope": ["AC-2: server-side 500 rejection (needs --faults)"]},
                }
            ],
        }
        d, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed · Tested 1 of 2 ticket ACs · no bugs\n", r)
        self.assertIn("Not tested: server-side 500 rejection (needs --faults).\n", section(r, "Acceptance criteria"))
        j = (d / "JIRA.md").read_text()
        self.assertTrue(j.startswith("**QA Status: BLOCKED** ⚠️\nTested 1 of 2 ticket ACs\n\n"), j)
        self.assertIn("- ⚠️ AC-2 Rejects 131 — not tested: server-side 500 rejection (needs --faults)\n", j)
        self.assertIn("AC-2 not tested: server-side 500 rejection (needs --faults)", self.handoff(d))

    def test_impact_exclusion_naming_ac_and_shares_same_code_cap_verdict(self):
        # 1) Impact exclusion naming AC-2 directly
        imp_named = [
            {
                "id": "IMP-1",
                "area": "Reports",
                "route": "/reports",
                "covering_cases": [],
                "exclusion_reason": "AC-2 reports banner skipped for now",
            }
        ]
        d1, r1 = self.render_run([("form", RUN1)], plan={**PLAN1_ANSWERED, "impact_map": imp_named})
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed · Tested 1 of 2 ticket ACs · no bugs\n", r1)
        self.assertIn("Not tested: AC-2 reports banner skipped for now.\n", section(r1, "Acceptance criteria"))
        self.assertIn(
            "- ⚠️ AC-2 Rejects 131 — not tested: AC-2 reports banner skipped for now\n", (d1 / "JIRA.md").read_text()
        )

        # 2) Item 6: AC-named area excluded by "shares the same code" inference -> verdict note lists it
        plan_shared = {
            **PLAN1_ANSWERED,
            "tickets": [
                {
                    **PLAN1_ANSWERED["tickets"][0],
                    "acs": [
                        {"id": "AC-1", "text": "Saves 0-130 on Speed form", "route": "/form"},
                        {"id": "AC-2", "text": "Rejects 131 and updates Group detail badge", "route": "/form"},
                    ],
                }
            ],
            "impact_map": [
                {
                    "id": "IMP-1",
                    "area": "Group detail",
                    "component": "Limit badge",
                    "route": "/groups",
                    "covering_cases": [],
                    "exclusion_reason": "Shares the same code as Speed form badge",
                }
            ],
        }
        d2, r2 = self.render_run([("form", RUN1)], plan=plan_shared)
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed · Tested 1 of 2 ticket ACs · no bugs\n", r2)
        self.assertIn("AC-2 not tested: Shares the same code as Speed form badge", self.handoff(d2))
        self.assertIn(
            "- ⚠️ AC-2 Rejects 131 and updates Group detail badge — not tested: Shares the same code as Speed form badge\n",
            (d2 / "JIRA.md").read_text(),
        )

    def test_omitted_source_ac_ids_never_pass_and_count_in_total_ticket_acs(self):
        """Reproduces the v0.82.1 regression: 9 numbered ticket ACs, planner kept only 4 and moved 5 out of scope."""
        plan = {
            "kind": "ticket",
            "title": "PROJ-900",
            "created": "2026-12-08T00:00:00Z",
            "env": {"url": "https://qa.example", "browser": "chrome"},
            "tickets": [
                {
                    "key": "PROJ-900",
                    "summary": "Device group badge",
                    "source_ac_ids": [f"AC-{n}" for n in range(1, 10)],
                    "acs": [{"id": f"AC-{n}", "text": f"Requirement {n}", "route": "/devices"} for n in range(1, 5)],
                    "plan": {"out_of_scope": ["AC-5: moving test device into temporary group"]},
                }
            ],
            "cases": [
                {"id": f"TC-{n}", "ticket": "PROJ-900", "ac": f"AC-{n}", "title": f"Check {n}", "route": "/devices"}
                for n in range(1, 5)
            ],
        }
        run = {
            "target": "/devices",
            "status": "COMPLETED",
            "build": "1.42",
            "cases": [{"id": f"TC-{n}", "status": "PASS"} for n in range(1, 5)],
        }
        d, r = self.render_run([("devices", run)], plan=plan)
        self.assertIn("\n**BLOCKED** · 4 of 4 tests passed · Tested 4 of 9 ticket ACs · no bugs\n", r)
        self.assertIn("Add AC-5 to PROJ-900's test plan (omitted from the plan).", section(r, "What to do next"))
        self.assertIn("Add AC-9 to PROJ-900's test plan (omitted from the plan).", section(r, "What to do next"))
        self.assertIn(
            "**AC-5** Not tested: moving test device into temporary group.\n", section(r, "Acceptance criteria")
        )
        self.assertIn("**AC-6** Not tested: omitted from test plan.\n", section(r, "Acceptance criteria"))
        j = (d / "JIRA.md").read_text()
        self.assertTrue(j.startswith("**QA Status: BLOCKED** ⚠️\nTested 4 of 9 ticket ACs\n\n"), j)
        self.assertIn("- ⚠️ AC-5 — not tested: moving test device into temporary group\n", j)
        self.assertIn("- ⚠️ AC-6 — not tested: omitted from test plan\n", j)
        self.assertIn("⚠️ PASS WITH NOTES", self.handoff(d))

    def test_cases_judged_on_assumption_render_distinctly_and_cap_verdict(self):
        """Issue B5/B6: cases judged against an open question's assumption show `Passed (on assumption Q<n>)` /
        `Failed (on assumption Q<n>)` in REPORT.md and `(on assumption Q<n>)` in JIRA.md, capping internal verdict at
        PASS WITH NOTES while keeping QA Status PASSED for [HIGH]/[LOW] and BLOCKED for [BLOCKING]."""
        # 1) PASS on [HIGH] question assumption (via explicit `assumption` field AND via `per Q2 assumption` text)
        plan_high = {
            **PLAN1,
            "questions": [
                {"text": "Q1 [HIGH] Is 0 valid?", "assumption": "0 is valid per AC-1"},
                {"text": "Q2 [LOW] Show inline hint?", "assumption": "Inline error text sufficient"},
            ],
        }
        run_pass = {
            "target": "/form",
            "status": "COMPLETED",
            "build": "1.42",
            "cases": [
                {"id": "TC-1", "status": "PASS", "actual": "Saved 0", "assumption": "Q1"},
                {"id": "TC-2", "status": "PASS", "actual": "Rejected 131 (per Q2 assumption)"},
            ],
        }
        d, r = self.render_run([("form", run_pass)], plan=plan_high)
        self.assertIn("| ✅ Passed (on assumption Q1) |", r)
        self.assertIn("| ✅ Passed (on assumption Q2) |", r)
        self.assertIn("\n**PASSED** · 2 of 2 tests passed", r)  # [HIGH]/[LOW] keeps QA Status PASSED
        h = self.handoff(d)
        self.assertIn("⚠️ PASS WITH NOTES", h)
        self.assertIn("TC-1 passed on assumption Q1", h)
        j = (d / "JIRA.md").read_text()
        self.assertIn("- ✅ TC-1 Save 130\n- ✅ TC-2 Reject 131\n", j)  # the handoff says the assumption, Jira never
        self.assertNotIn("assum", j.lower())

        # 2) PASS on [BLOCKING] question assumption -> QA Status stays BLOCKED
        plan_block = {
            **PLAN1,
            "questions": [{"text": "Q1 [BLOCKING] Is 0 valid?", "assumption": "0 is valid"}],
        }
        d2, r2 = self.render_run([("form", run_pass)], plan=plan_block)
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed", r2)
        self.assertIn("| ✅ Passed (on assumption Q1) |", r2)

        # 3) FAIL on assumption -> renders Failed (on assumption Q1), FAIL / FAILED
        run_fail = {
            "target": "/form",
            "status": "COMPLETED",
            "build": "1.42",
            "cases": [
                {"id": "TC-1", "status": "FAIL", "actual": "0 was rejected (per Q1 assumption)", "bug": "BUG-1"},
                {"id": "TC-2", "status": "PASS", "actual": "Rejected 131"},
            ],
        }
        d3, r3 = self.render_run([("form", run_fail)], plan=plan_high)
        self.assertIn("| ❌ Failed (on assumption Q1) |", r3)
        self.assertIn("\n**FAILED** · 1 of 2 tests passed", r3)
        jira3 = (d3 / "JIRA.md").read_text()
        self.assertIn("- ❌ TC-1 Save 130\n", jira3)
        self.assertNotIn("assum", jira3.lower())  # the user's call: no assumption in a Jira comment, its checks too

        # 4) `qa-mem case --assumption Q1` persists `assumption` into the run file
        d4 = self.rundir("2026-12-08-PROJ-case-assump", plan=plan_high)
        run_folder.brief(d4, "form").write_text("mode: ticket\ncases: TC-1\nrun_id: r1\n")
        code, out, err = cli(
            "case", str(d4), "--slug", "form", "TC-1", "PASS", "--note", "Saved 0", "--assumption", "Q1"
        )
        self.assertEqual(code, 0, (out, err))
        saved = json.loads(run_folder.run_file(d4, "form").read_text())
        self.assertEqual(saved["cases"][0]["assumption"], "Q1")

    def test_any_depth_of_read_gives_the_verdict_report_md_states(self):
        """#160: an excluded impact-map entry naming an AC caps the Verdict by the impact map's one rule, so the
        verdicts-only read (the inbox's Last QA, the run index, history.jsonl) states what REPORT.md states. Each shape
        once diverged: a covering case the plan lacks or one on another route covers nothing (the entry is excluded);
        an entry with no IMP-<n> id is no affected location; beside another ticket, the entry is its first named
        case's ticket's, else the first ticket's."""
        from qa_sdet import runstate

        def one(key, entry):  # one ticket, two ACs, both cases PASS, one excluded entry naming AC-2
            t = {**PLAN1_ANSWERED["tickets"][0], "key": key}
            impact = {"area": "Reports", "route": "/reports", "exclusion_reason": "AC-2 banner skipped", **entry}
            plan = {
                **PLAN1_ANSWERED,
                "title": key,
                "tickets": [t],
                "cases": [{**c, "ticket": key} for c in PLAN1_ANSWERED["cases"]],
                "impact_map": [impact],
            }
            return plan, [("form", RUN1)]

        two = {
            **PLAN1_ANSWERED,
            "title": "PROJ-4, PROJ-5",
            "tickets": [
                {"key": "PROJ-4", "summary": "Speed form", "acs": [{"id": "AC-1", "text": "Saves", "route": "/form"}]},
                {"key": "PROJ-5", "summary": "Incidents", "acs": [{"id": "AC-1", "text": "Resets", "route": "/list"}]},
            ],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-4", "ac": "AC-1", "title": "Save speed", "route": "/form"},
                {"id": "TC-2", "ticket": "PROJ-5", "ac": "AC-1", "title": "Reset filter", "route": "/list"},
            ],
            "impact_map": [
                {
                    "id": "IMP-1",
                    "area": "Reports",
                    "route": "/reports",
                    "covering_cases": [],
                    "exclusion_reason": "AC-1 banner skipped",
                    "decided_by": "user",
                }
            ],
        }
        ran = lambda target, cid: {**RUN1, "target": target, "cases": [{"id": cid, "status": "PASS", "actual": "x"}]}
        capped, clean = ("PASS WITH NOTES", "BLOCKED"), ("PASS", "PASSED")
        shapes = {
            "a covering case the plan lacks": (
                *one("PROJ-1", {"id": "IMP-1", "covering_cases": ["TC-9"]}),
                {"PROJ-1": capped},
            ),
            "its case on another route": (
                *one("PROJ-2", {"id": "IMP-1", "covering_cases": ["TC-2"]}),
                {"PROJ-2": capped},
            ),
            "no IMP-<n> id": (*one("PROJ-3", {"id": "X-1", "covering_cases": []}), {"PROJ-3": clean}),
            "beside another ticket": (
                two,
                [("form", ran("/form", "TC-1")), ("list", ran("/list", "TC-2"))],
                {"PROJ-4": capped, "PROJ-5": clean},
            ),
        }
        qa_out = self.proj / "qa-out"
        for n, (name, (plan, runs, want)) in enumerate(shapes.items(), 1):
            with self.subTest(name):
                d = self.rundir(f"2026-12-09-shape-{n}", plan=plan, runs=runs)
                report.write_report(d)
                judged = report.judged_read(d, core.config()).fr  # REPORT.md's
                unjudged = results.folder_results(d, results.load_run(d), judged=False)
                history = {
                    x["ticket"]: (x["verdict"], x["qa_status"])
                    for x in map(json.loads, run_folder.history(d).read_text().splitlines())
                }
                for key, (v, qa_status) in want.items():
                    self.assertEqual((judged.tickets[key].v, judged.tickets[key].qa_status), (v, qa_status), key)
                    self.assertEqual((unjudged.tickets[key].v, unjudged.tickets[key].qa_status), (v, qa_status), key)
                    self.assertEqual(history[key], (v, qa_status), key)
                    self.assertEqual(runstate.qa_verdicts_by_key(qa_out, {key}), {key: v})  # the inbox's Last QA
                row = ", ".join(f"{k} {results.VERDICT_ICON[v]}" for k, (v, _) in want.items())
                self.assertEqual(report.run_summary(d)[2], row)
                self.assertIn(f"| {row} |", (qa_out / "README.md").read_text())
                if len(want) == 1:
                    self.assertIn(f"\n**{next(iter(want.values()))[1]}** · ", (d / "REPORT.md").read_text())

    def test_dead_report_symbols_stay_removed(self):
        # Dead report symbols are removed while tested helpers stay present
        for dead in ("COVERAGE_ICON", "ac_word", "ac_note", "ac_result"):
            self.assertFalse(hasattr(report_blocks, dead), dead)
        self.assertFalse(hasattr(report_sections, "OUTCOMES"))
        for kept in ("verified_said", "kept_said", "KEPT_VERB"):
            self.assertTrue(hasattr(report_blocks, kept), kept)


class ReportReadsAsDecided(Rendering):
    """What REPORT.md and JIRA.md say of a test, a criterion and a question is what results decided of it."""

    def test_a_question_a_test_waits_on_is_answered_first_and_named_in_its_row(self):
        """#184: a test waiting on an open HIGH or LOW question blocks its ticket: What to do next asks for the answer,
        and the test's Actual names the question (once: a note that names it already is not told it again)."""
        plan = {
            **PLAN1,
            "tickets": [{**PLAN1["tickets"][0], "acs": [{"id": "AC-1", "text": "Saves 0-130"}]}],
            "cases": [
                PLAN1["cases"][0],
                {**PLAN1["cases"][0], "id": "TC-4", "title": "Zero"},
                {**PLAN1["cases"][0], "id": "TC-5", "title": "Zero again"},
            ],
            "questions": ["Q1 [LOW] Is zero a valid speed?"],
        }
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": "Saved"},
            {"id": "TC-4", "status": "QUESTION", "notes": "Zero was accepted; waiting on Q1"},
            {"id": "TC-5", "status": "QUESTION", "notes": "Is zero a valid speed?"},  # by its words, no id
        ]
        _, r = self.render_run([("form", {**RUN1, "cases": cases, "questions": []})], plan=plan)
        self.assertIn("\n**BLOCKED** · 1 of 3 tests passed", r)
        self.assertIn("Answer Q1.\n", section(r, "What to do next"))
        tests = section(r, "Tests")
        self.assertEqual(row(tests, "TC-4")[3], "Zero was accepted; waiting on Q1.")
        self.assertEqual(row(tests, "TC-5")[3], "Is zero a valid speed? See Q1.")
        self.assertIn("❓ **AC-1** Saves 0-130. Unclear: see Q1.\n", section(r, "Acceptance criteria"))

    def test_a_renumbered_run_question_keeps_the_tests_that_point_at_it(self):
        """#213: the plan's Q1 and a run's Q1 both kept, the run's renumbered Q2: its test's `see Q1` points at Q2,
        and a test of a run with no Q1 of its own still points at the plan's."""
        plan = {"kind": "explore", "title": "/form", "questions": ["Q1 [HIGH] Should dates show in ISO format?"]}
        form = {
            "mode": "explore",
            "target": "/form",
            "status": "COMPLETED",
            "questions": ["Q1 [HIGH] Is the Save button meant to be disabled for viewers?"],
            "cases": [
                {
                    "id": "TC-9",
                    "title": "Viewer save",
                    "status": "QUESTION",
                    "notes": "Save is disabled for a viewer; unclear if intended, see Q1",
                }
            ],
        }
        dates = {
            "mode": "explore",
            "target": "/list",
            "status": "COMPLETED",
            "cases": [{"id": "TC-8", "title": "Dates", "status": "QUESTION", "notes": "Dates show as 12/09; see Q1"}],
        }
        d = self.rundir("2026-12-09-explore-form", plan=plan, runs=[("form", form), ("list", dates)])
        report.write_report(d)
        self.assertEqual(report_invariants.written(d), [])
        r = (d / "REPORT.md").read_text()
        self.assertEqual(
            section(r, "Questions").strip(),
            "- **Q1 (High)** Should dates show in ISO format?\n"
            "- **Q2 (High)** Is the Save button meant to be disabled for viewers? Raised on /form.",
        )  # each test waits on a question: none asks one of its own
        tests = section(r, "Tests")
        self.assertEqual(row(tests, "TC-9")[3], "Save is disabled for a viewer; unclear if intended, see Q2.")
        self.assertEqual(row(tests, "TC-8")[3], "Dates show as 12/09; see Q1.")
        self.assertIn("Answer Q1 and Q2.\n", section(r, "What to do next"))

    def test_a_failed_test_of_an_excluded_criterion_fails_it(self):
        """#185: an excluded AC whose test ran and failed is Not Met in REPORT.md and JIRA.md, its exclusion beside it;
        a passing test of an excluded AC still reads Not tested (ExcludedAndOmittedAcs)."""
        excluded = {"reason": "Backend only", "decided_by": "user", "ref": "user confirmation"}
        acs = [{"id": "AC-1", "text": "Saves 0-130"}, {"id": "AC-2", "text": "Rejects 131", "excluded": excluded}]
        plan = {**PLAN1_ANSWERED, "tickets": [{**PLAN1["tickets"][0], "acs": acs}]}
        d, r = self.render_run([("form", RUN1_FAIL)], plan=plan)
        self.assertIn("\n**FAILED** · ", r)
        self.assertIn(
            "- ❌ **AC-2** Rejects 131. Failed: TC-2 (excluded: Backend only).\n", section(r, "Acceptance criteria")
        )
        j = (d / "JIRA.md").read_text()
        self.assertTrue(j.startswith("**QA Status: FAIL** ❌"), j)
        self.assertIn("- ❌ AC-2 Rejects 131 — excluded: Backend only\n", j)

    def test_a_tickets_count_is_its_verdicts_and_a_test_of_no_plan_ticket_is_said_apart(self):
        """#187: REPORT.md counts a ticket's tests as its verdict (and the handoff) does; a test naming a ticket the plan
        lacks is listed under the first ticket, and said apart from its count."""
        plan = {
            **PLAN1_ANSWERED,
            "tickets": [*PLAN1["tickets"], {"key": "PROJ-2", "summary": "Other", "acs": [{"id": "AC-1", "text": "x"}]}],
            "cases": [
                PLAN1["cases"][0],
                {**PLAN1["cases"][1], "id": "TC-3", "ticket": "PROJ-9"},
                {**PLAN1["cases"][0], "id": "TC-5", "ticket": "PROJ-2"},
            ],
        }
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": "Saved"},
            {"id": "TC-3", "status": "FAIL", "actual": "131 saved"},
            {"id": "TC-5", "status": "PASS", "actual": "Saved"},
        ]
        d, r = self.render_run([("form", {**RUN1, "cases": cases})], plan=plan)
        one = section(r, "Tests")
        self.assertTrue(one.startswith("\n**BLOCKED** · 1 of 1 test passed · "), one)
        self.assertIn("\n\nNot counted for PROJ-1: TC-3, which names no ticket of this plan.\n", one)
        self.assertEqual(row(one, "TC-3")[1], "❌ Failed")  # still listed
        self.assertIn("1 of 1 case passed", self.handoff(d).split("## PROJ-1")[1])
        single = {**PLAN1_ANSWERED, "cases": [*PLAN1["cases"], {**PLAN1["cases"][1], "id": "TC-3", "ticket": "PROJ-9"}]}
        cases = [*RUN1["cases"], {"id": "TC-3", "status": "FAIL", "actual": "131 saved"}]
        d, r = self.render_run([("form", {**RUN1, "cases": cases})], plan=single)
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed · ", r)
        self.assertIn("2 of 2 cases passed", self.handoff(d))
        self.assertTrue(
            section(r, "Tests").startswith("\nNot counted for PROJ-1: TC-3, which names no ticket of this plan.\n")
        )

    def test_a_run_that_did_not_finish_is_finished_or_run_again(self):
        """#225's follow-up: a run that did not finish (INCOMPLETE) or gave no known status asks for itself in What to
        do next, by its page, else its run file."""
        for status in ("INCOMPLETE", "weird"):
            with self.subTest(status):
                _, r = self.render_run([("form", {**RUN1, "status": status})], plan=PLAN1_ANSWERED)
                self.assertIn("Finish or re-run the run on /form.\n", section(r, "What to do next"))
        run = {k: v for k, v in RUN1.items() if k != "target"}
        _, r = self.render_run([("form", {**run, "status": "INCOMPLETE"})], plan=PLAN1_ANSWERED)
        self.assertIn("Finish or re-run the run on run-form.json.\n", section(r, "What to do next"))

    def test_a_pass_that_saw_what_was_expected_says_it_once_whatever_its_source(self):
        """#188: an expected result with its source, and a pass that saw it: Actual is left blank."""
        plan = {
            **PLAN1_ANSWERED,
            "cases": [{**PLAN1["cases"][0], "expected_source": "Design doc v3"}, PLAN1["cases"][1]],
        }
        _, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertEqual(row(section(r, "Tests"), "TC-1")[2:4], ["Saved. (source: Design doc v3)", ""])

    def test_an_entity_on_the_page_reads_as_typed(self):
        """#200: a double-encoding bug's `&amp;` stays visible in REPORT.md and its handoff, escaped once."""
        run = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "Shows &amp; <b>"}]}
        plan = {**PLAN1_ANSWERED, "cases": [{**PLAN1["cases"][0], "title": "Save & close"}, PLAN1["cases"][1]]}
        d, r = self.render_run([("form", run)], plan=plan)
        self.assertEqual(row(r, "TC-2")[3], "Shows &amp;amp; &lt;b>.")
        self.assertEqual(row(r, "TC-1")[0], "TC-1 Save &amp; close (AC-1)")
        self.assertIn("<summary>TC-1 Save &amp; close · P1 · AC-1</summary>", r)  # HTML already: escaped once
        for text in (r, self.handoff(d)):
            self.assertNotRegex(text, r"&amp;(?:lt|gt|amp;amp);")  # never escaped twice
