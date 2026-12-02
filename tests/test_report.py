"""REPORT.md and the run index (qa_sdet.report): what the report says, its layout and its escaping."""

import fcntl
import json
import os
import re
import threading
import unittest
from unittest import mock

from support import PLAN, PLAN1, PLAN1_ANSWERED, RUN1, RUN_FORM, RUN_LIST, Base, Rendering, cli, spacing_problems

from qa_sdet import cards, core, inbox, ingest, report, report_blocks

RUN1_FAIL = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}


class Report(Base):
    """REPORT.md and the index as a whole: report kinds, odd input and the run index."""

    def test_ticket_report_two_tickets_two_routes(self):
        d = self.rundir(plan=PLAN, runs=[("form", RUN_FORM), ("list", RUN_LIST)])
        (d / "bugs/BUG-1.md").write_text("x")
        (d / "bugs/BUG-2.md").write_text("x")
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        code, out, _ = cli("report", str(d))
        self.assertEqual((code, out.strip()), (0, str(d / "REPORT.md")))
        r = (d / "REPORT.md").read_text()
        blocks = r.split("\n\n")
        self.assertEqual(blocks[:2], ["# QA report: PROJ-1, PROJ-2", "ticket · 2026-11-23 · build 1.42"])
        self.assertEqual(  # one line per ticket: its verdict and why, once
            blocks[2],
            "- PROJ-1: ❌ FAIL — TC-2 failed (AC-2); BUG-1 HIGH\n- PROJ-2: ⚠️ PASS WITH NOTES — TC-4 open question; BUG-2 LOW",
        )
        self.assertIn(
            "## PROJ-1: Speed limit form\n\n❌ FAIL · build 1.42 · 1 of 2 cases passed · 1 bug\n\n### Results", r
        )
        self.assertIn("## PROJ-2: Incident list\n\n⚠️ PASS WITH NOTES · build 1.42 · 1 of 2 cases passed · 1 bug", r)
        self.assertIn("#### AC-1 Saves 0-130: PASS\n\n**PASS**\n\n- **TC-1 Save 130: PASS.**\n\n  Saved\n", r)
        self.assertIn(
            "#### AC-2 Rejects 131: FAIL\n\n**FAIL**\n\n- **TC-2 Reject 131: FAIL ([BUG-1](bugs/BUG-1.md)).**\n\n"
            "  131 saved\n",
            r,
        )
        self.assertIn("#### AC-1 Sorted by date: QUESTION\n\n**QUESTION**\n\n- **TC-4 Ties: QUESTION.**", r)
        self.assertIn("- **TC-4 Ties: QUESTION.**\n\n  Order of ties unspecified\n", r)
        self.assertIn("**PASS**\n\n- **TC-3 Sort: PASS.**", r)  # worst first: the question above the pass
        self.assertIn("- **Scope:** speed field\n- **Risks:**\n  - rounding\n- **Out of scope:**\n  - mobile", r)
        self.assertIn("  Page: /form · priority P1\n\n  1. Open form\n  2. Type 130 \\| save\n\n  Expected: Saved", r)
        self.assertIn(  # the case that failed on it, and its AC
            "#### BUG-1 Speed accepts 131 (HIGH, CONFIRMED)\n\n- Page /form · found by TC-2 (AC-2)\n"
            "- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png) · ⚠",
            r,
        )
        self.assertIn(
            "#### BUG-2 Header misaligned (LOW, CONFIRMED)\n\n- Page /list\n- [draft](bugs/BUG-2.md) · ⚠ no repro spec",
            r,
        )
        self.assertIn(
            "3. Answer: Is 0 a valid speed? _(from /form)_\n4. Answer the question TC-4 raised: see Results.", r
        )
        self.assertIn("<details><summary>Other (1)</summary>\n\n- Keyboard only: out of time", r)
        self.assertIn(
            "<details><summary>/form (run-form.json: COMPLETED, build 1.42) — boundary ❌, happy-path ✅</summary>\n\n"
            "Explored the speed field.",
            r,
        )
        self.assertIn("<details><summary>/list (run-list.json: COMPLETED, build 1.42)</summary>", r)
        order = [
            r.index(h)
            for h in (
                "## What to do",
                "## PROJ-1",
                "### Bugs",
                "## PROJ-2",
                "## Not tested",
                "## Exploration notes",
            )
        ]
        self.assertEqual(order, sorted(order))
        self.assertEqual(
            sorted(p.name for p in d.glob("jira-comment*")), ["jira-comment-PROJ-1.txt", "jira-comment-PROJ-2.txt"]
        )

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
        self.assertIn("\n\n❌ FAIL · build 1.42 · ", r)
        self.assertIn("\n\nknown bug Speed accepts 131 HIGH\n\n", r)  # the reason, under the status line

    def test_nothing_run_yet(self):
        d = self.rundir(plan=PLAN)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertEqual(r.count("NOT RUN"), 4 + 3 + 3)  # every case, every covered AC, and the AC's outcome label
        self.assertIn("- PROJ-1: ⏳ NOT STARTED — testing hasn't started yet\n", r)
        self.assertIn("⏳ NOT STARTED · build not run yet · 0 of 2 cases passed · no bugs", r)
        self.assertEqual(list(d.glob("jira-comment*")), [])  # nothing to say yet: no comment
        for absent in ("# Bugs", "## Exploration notes", "## Questions"):
            self.assertNotIn(absent, r)

    def test_empty_folder_and_broken_files(self):
        d = self.rundir("2026-11-20-x")
        self.assertIn("Nothing recorded yet", report.render_report(d))
        (d / ".data/plan.json").write_text("{nope")
        (d / ".data/run-a.json").write_text("[1]")
        r = report.render_report(d)
        self.assertIn(
            "## Problems reading this folder\n\n- plan.json unreadable (JSONDecodeError)\n- run-a.json is not an object",
            r,
        )
        self.assertEqual(cli("report", str(self.proj))[0], 2)  # not a qa-out/<run> folder

    def test_explore_kind(self):
        run = {**RUN_FORM, "mode": "explore", "cases": [], "bugs": [{**RUN_FORM["bugs"][0], "ticket": None}]}
        d = self.rundir(
            "2026-11-23-form",
            plan={"kind": "explore", "title": "/form", "env": {"url": "http://localhost:8765"}},
            runs=[("form", run)],
        )
        r = report.render_report(d)
        self.assertEqual(
            r.split("\n\n")[:2], ["# QA report: /form", "explore · 2026-11-23 · build 1.42 · /form COMPLETED · 1 bug"]
        )
        self.assertNotIn("# Results", r)  # no ACs, no verdict
        self.assertIn("1. Check the bug: BUG-1 Speed accepts 131 (HIGH)\n", r)  # no draft: nothing to file, no link
        self.assertIn(
            "## Bugs\n\n### BUG-1 Speed accepts 131 (HIGH, CONFIRMED)\n\n- Page /form\n- ⚠ no draft bugs/BUG-1.md", r
        )
        self.assertIn("## Exploration notes", r)
        self.assertNotIn("History", r)

    def test_plan_kind(self):
        d = self.rundir("2026-11-23-plan-PROJ-1", plan={**PLAN, "kind": "plan"})
        r = report.render_report(d)
        self.assertEqual(
            r.split("\n\n")[:2], ["# QA report: PROJ-1, PROJ-2", "plan · 2026-11-23 · not run yet · 4 cases"]
        )
        self.assertIn("- PROJ-1: Speed limit form — 2 AC, 2 cases\n- PROJ-2: Incident list — 1 AC, 2 cases\n", r)
        self.assertIn("## PROJ-1: Speed limit form\n\n### Cases\n\n", r)
        self.assertIn("#### AC-1 Saves 0-130\n\n- **TC-1 Save 130.**\n\n  <details><summary>Steps</summary>", r)
        for absent in ("PASS", "NOT RUN", "What to do", "jira-comment"):
            self.assertNotIn(absent, r)
        one = report.render_report(self.rundir("2026-11-23-plan-1", plan={**PLAN1, "kind": "plan", "questions": []}))
        self.assertEqual(
            one.split("\n\n")[:3],
            ["# PROJ-1: Speed limit form", "plan · 2026-11-23 · not run yet · 2 cases", "## Cases"],
        )

    def test_analysis_kind(self):
        acs = [{"id": "AC-1", "text": "Saves 0-130", "route": "/form"}, {"id": "AC-2", "text": "Rejects 131"}]
        t = {**PLAN1["tickets"][0], "acs": acs, "plan": {"risks": ["Rounding at 130.5"]}}
        analysis = {**PLAN1, "kind": "analysis", "tickets": [t], "cases": [], "may_change": []}
        d = self.rundir("PROJ-1", plan=analysis)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertEqual(
            r.split("\n\n")[:2], ["# PROJ-1: Speed limit form", "analysis · 2026-11-23 · not planned yet · 2 ACs"]
        )
        self.assertIn("## Questions\n\n- Q1 [BLOCKING] Is 0 a valid speed?", r)
        self.assertIn("## Acceptance criteria\n\n<details open><summary>Analysis</summary>", r)
        self.assertIn("- **Risks:**\n  - Rounding at 130.5", r)
        self.assertIn("### AC-1 Saves 0-130\n\nPage: /form\n\n### AC-2 Rejects 131", r)
        for absent in ("not covered by a case", "PASS", "NOT RUN", "What to do", "jira-comment"):
            self.assertNotIn(absent, r)
        self.assertFalse((d / "jira-comment.txt").exists())
        self.assertFalse((d / ".data/history.jsonl").exists())
        self.assertEqual(report.run_summary(d)[1:3], ("analysis", "analysis only (2 ACs)"))
        self.assertIn("| analysis | analysis only (2 ACs) |", (self.proj / "qa-out/README.md").read_text())
        both = {**PLAN, "kind": "analysis", "cases": []}
        r = report.render_report(self.rundir("2026-11-23-plan-PROJ-1", plan=both))
        self.assertIn("analysis · 2026-11-23 · not planned yet · 3 ACs", r)
        self.assertIn("- PROJ-1: Speed limit form — 2 AC\n- PROJ-2: Incident list — 1 AC\n", r)

    def test_plan_questions_render(self):
        q = {**PLAN, "kind": "plan", "questions": ["Q1 [BLOCKING] Is 0 a valid speed?", "Q2 [LOW] Units?"]}
        r = report.render_report(self.rundir("2026-11-23-plan-PROJ-1", plan=q))
        self.assertIn("## Questions\n\n- Q1 [BLOCKING] Is 0 a valid speed?\n- Q2 [LOW] Units?", r)
        d = self.rundir(plan={**q, "kind": "ticket"}, runs=[("form", RUN_FORM)])
        # a run's follow-up on plan Q1 read as a second, unnumbered Q1 in one flat list: two labelled lists
        r = report.render_report(d)
        # the run asks the plan's Q1 in its own words: one item, not a second, unnumbered one (found live)
        self.assertIn("Answer: Q1 [BLOCKING] Is 0 a valid speed? _(from test plan, /form)_", r)
        self.assertNotIn("Answer: Is 0 a valid speed?", r)
        self.assertIn("Answer: Q2 [LOW] Units? _(from test plan)_", r)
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
        ]  # TC-1 twice
        runs = [
            {"env": {"url": 7, "browser": 3}, "target": 5, "status": ["x"], "build": {"b": 1}},
            {"bugs": [{"ticket": ["x"], "title": {"a": 1}, "route": "/f", "hash": 5}]},
            {"cases": [{"id": ["x"], "status": "PASS"}, {"id": {"a": 1}, "status": 3}, {"id": "TC-1", "bug": 9}]},
            {"pages": [{"route": "/f", "coverage": [{"heuristic": 5, "result": ["x"]}]}], "notes": ["n"]},
        ]
        for i, plan in enumerate(plans):
            d = self.rundir(f"2026-11-23-fuzz{i}", plan=plan, runs=[(f"r{k}", r) for k, r in enumerate(runs)])
            code, _, err = cli("report", str(d))
            self.assertEqual((code, err), (0, ""), plan)
            self.assertTrue((d / "REPORT.md").read_text().startswith("# "), plan)
            self.assertNotIn("Could not render", (d / "REPORT.md").read_text(), plan)  # rendered, not the fallback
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
        self.assertIn("### 2 a number: PASS\n\n**PASS**\n\n- **TC-2 Reject 131: PASS.**", text)
        self.assertIn("### a list for an id: not covered by a case\n", text)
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
        self.assertIn("## Problems reading this folder", r)
        self.assertIn("`cases` should be a list", r)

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
            mock.patch.object(report, "render_report_parts", side_effect=TypeError("boom")),
        ):
            self.assertEqual(cli("report", str(good))[0], 0)
        self.assertIn("Could not render this report: TypeError: boom", (good / "REPORT.md").read_text())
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
        row = lambda: next(x for x in report.render_index(self.proj / "qa-out").splitlines() if "PROJ-1" in x)
        self.assertIn("PROJ-1 ❌ FAIL", row())  # control: the plan is readable
        (d / ".data/plan.json").write_text('{"kind": "ticket", "tickets": [')
        self.assertIn("PROJ-1 ⛔ BLOCKED", row())
        self.assertNotIn("COMPLETED", row())

    def test_a_ticket_folder_named_by_its_title_is_its_tickets_in_the_index(self):
        """qa-out/<KEY>-<slug>/ is read as the ticket's folder, like qa-out/<KEY>/: a plan that can't be read is that
        ticket's BLOCKED, and its row links the folder by its name."""
        run = {**RUN_FORM, "cases": [{"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}]}
        d = self.rundir("PROJ-1-speed-limit-form", plan=PLAN1, runs=[("form", run)])
        row = lambda: next(x for x in report.render_index(self.proj / "qa-out").splitlines() if "PROJ-1" in x)
        self.assertIn("[PROJ-1 — Speed limit form](PROJ-1-speed-limit-form/REPORT.md)", row())
        (d / ".data/plan.json").write_text("[]")
        self.assertIn("PROJ-1 ⛔ BLOCKED", row())
        self.assertIn("(PROJ-1-speed-limit-form/REPORT.md)", row())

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
        r = report.render_report(d)
        listed = r.split("\n## Bugs\n")[1].split("\n## ")[0]
        self.assertEqual((listed.count("Speed accepts 131"), listed.count("List sorts wrong")), (1, 1))
        self.assertEqual(listed.count("### BUG-1 "), 2)
        self.assertIn("BUG-1 is also the id of another bug", r.split("## Problems reading this folder")[1])

    def test_ac_ids_match_whatever_their_case_and_unknown_ones_are_named(self):
        plan = {
            **PLAN1_ANSWERED,
            "cases": [{**PLAN1["cases"][0], "ac": "ac-1"}, {**PLAN1["cases"][1], "ac": " AC-2 , AC-9"}],
        }
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)])
        r = report.render_report(d)
        self.assertIn("\n\n✅ PASS · ", r)
        self.assertNotIn("not covered", r)
        self.assertIn("TC-2 names AC-9, which PROJ-1 doesn't have", r.split("## Problems reading this folder")[1])

    def test_page_column_when_a_ticket_spans_pages(self):
        cases = [
            {"id": "TC-1", "route": "/a", "status": "PASS", "actual": "", "notes": ""},
            {"id": "TC-2", "route": "/b", "status": "PASS", "actual": "", "notes": "", "priority": "P1"},
        ]
        self.assertIn("\n  Page: /a\n", report_blocks.case_item(cases[0], "/x", True))  # in the case's fold
        self.assertIn("\n  Page: /b · priority P1\n", report_blocks.case_item(cases[1], "/x", False))

    def test_header_browser_comes_from_the_runs(self):
        plan = {"kind": "ticket", "env": {"url": "https://qa", "browser": "chrome"}}
        runs = [("run-form.json", {"env": {"url": "https://qa/form", "browser": "firefox"}})]
        self.assertEqual(report_blocks._env_line(plan, runs), "https://qa · browser firefox")
        self.assertEqual(report_blocks._env_line(plan, []), "https://qa · browser chrome")
        self.assertEqual(report_blocks._env_line({}, []), "")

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
        self.assertIn(" · as site North; role editor / site South; role viewer\n", report.render_report(d))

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
    """The report layout: the verdict block, what needs action, folds, questions, not-tested groups, case images."""

    def test_verdict_block_action_and_draft_for_a_pass(self):
        d, r = self.render_run([("form", RUN1)], plan=PLAN1_ANSWERED)
        self.assertIn(
            "\n\n✅ PASS · build 1.42 · 2026-11-23 · 2 of 2 cases passed · no bugs\n\nall 2 cases passed\n\n", r
        )
        self.assertIn(  # nothing to check first: a pass needs no image (changed 2026-12-02)
            "1. Post the Jira comment: [jira-comment.txt](jira-comment.txt) — run the block below.\n", r
        )
        self.assertNotIn("| Ticket", r)  # one ticket: no table
        self.assertLess(r.index("## What to do"), r.index("## Results"))  # actions come before the detail
        self.assertEqual(
            (d / "jira-comment.txt").read_text(),
            "**QA Status:** Passed (2/2)\n\n"
            "**Build/Version:** 1.42 (Release-A-3.5.0, Release-B-3.5.0)\n\n"
            "### Test Results\n\n"
            "- **TC-01** `[PASS]` — Save 130. Saved.\n"
            "- **TC-02** `[PASS]` — Reject 131. Error shown.\n\n"
            "### Additional Notes\n\n"
            "- **Fixed:** Speed no longer accepts 131.\n",
        )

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
        _, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        self.assertIn("\n\n## Bugs\n\n### bare (LOW, SUSPECTED)\n\n## ", r)  # no empty list, no empty block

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
        _, r = self.render_run(runs)
        todo = r.split("## What to do\n\n")[1].split("\n## ")[0]
        self.assertIn("1. Answer: Q1 [BLOCKING] Is 0 a valid speed? _(from test plan)_\n", todo)
        self.assertIn("\n\nTC-2 failed (AC-2)\n\n", r)  # the failure: named once under the status line
        self.assertEqual(r.count("131 saved"), 1)  # what it saw: once, under its AC
        self.assertIn("### AC-2 Rejects 131: FAIL\n\n**FAIL**\n\n- **TC-2 Reject 131: FAIL.**\n\n  131 saved\n", r)

    def test_same_question_on_two_pages_is_one_line_and_resolved_ones_fold(self):
        a = {**RUN1, "target": "/a", "cases": [], "questions": ["Is the limit inclusive?"] + RUN1["questions"]}
        b = {**RUN1, "target": "/b", "cases": [], "questions": ["is the limit  inclusive?"]}
        _, r = self.render_run([("a", a), ("b", b)], plan={**PLAN1, "questions": []})
        self.assertEqual(r.lower().count("is the limit inclusive?"), 1)  # merged, case and spaces ignored
        self.assertIn("_(from /a, /b)_", r)
        self.assertIn(
            "<details><summary>Resolved questions (1)</summary>\n\n- Units? — answer: km/h, as the label says.", r
        )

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
        _, r = self.render_run([("form", {**RUN1, "cases": cases, "questions": qs})], plan=plan)
        sec = r[r.index("## What to do") : r.index("## Results")]
        self.assertEqual(sec.count("Answer"), 2, sec)  # Q1 once, and Q2, which only mentions Q1: a question of its own
        self.assertIn("1. Answer: Q1 [BLOCKING] Is 130 itself allowed? _(from test plan, /form)_\n", sec)
        self.assertIn("2. Answer: Q2 [HIGH] If Q1 says yes: is 130.5 rounded?", sec)
        other = [{"id": "TC-1", "status": "QUESTION", "notes": "see Q7"}, cases[1]]  # no open question is Q7
        _, r = self.render_run([("form", {**RUN1, "cases": other, "questions": []})], plan=plan)
        self.assertIn("Answer the question TC-1 raised: see Results.", r)

    def test_compact_table_and_folds_open_for_non_pass(self):
        runs = [
            (
                "form",
                {
                    **RUN1,
                    "cases": [
                        {"id": "TC-1", "status": "PASS", "actual": "Saved"},
                        {"id": "TC-2", "status": "FAIL", "actual": "131 saved"},
                    ],
                },
            )
        ]
        _, r = self.render_run(runs)
        self.assertNotIn("| ID", r)  # no case table: each case once, under its AC
        self.assertIn(
            "- **TC-1 Save 130: PASS.**\n\n  Saved\n\n  <details><summary>Steps</summary>", r
        )  # passing: closed
        self.assertIn(
            "- **TC-2 Reject 131: FAIL.**\n\n  131 saved\n\n  <details open><summary>Steps</summary>", r
        )  # failing: open
        self.assertIn("  Expected: Error shown\n", r)

    def test_an_acs_cases_are_grouped_by_outcome_one_block_each(self):
        """Laptop feedback: an AC with many cases read as one wall of text. Under each AC its cases go by outcome, worst
        first (FAIL, BLOCKED, QUESTION, NOT RUN, PASS; a label only for an outcome present), one block per case: what it
        saw on its own line, its image on its own line."""
        plan = {
            **PLAN1,
            "cases": [
                {"id": f"TC-{n}", "ticket": "PROJ-1", "ac": "AC-1", "title": f"t{n}", "route": "/form"}
                for n in range(1, 6)
            ],
        }
        said = {
            1: ("PASS", "ok"),
            2: ("FAIL", "131 saved"),
            3: ("BLOCKED", "no zone"),
            4: ("PASS", ""),
            5: ("FAIL", ""),
        }
        run = {**RUN1, "cases": [{"id": f"TC-{n}", "status": s, "actual": a} for n, (s, a) in said.items()]}
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", run)])
        (d / "evidence").mkdir(exist_ok=True)
        (d / "evidence/TC-2.png").write_bytes(b"png")
        r = report.render_report(d)
        ac = r.split("AC-1 Saves 0-130: FAIL\n\n")[1].split("\n## ")[0]
        labels = re.findall(r"^\*\*(FAIL|BLOCKED|QUESTION|NOT RUN|PASS)\*\*$", ac, re.M)
        self.assertEqual(labels, ["FAIL", "BLOCKED", "PASS"])
        self.assertEqual(re.findall(r"^- \*\*(TC-\d)", ac, re.M), ["TC-2", "TC-5", "TC-3", "TC-1", "TC-4"])
        self.assertIn(
            "**FAIL**\n\n- **TC-2 t2: FAIL.**\n\n  131 saved\n\n  [image](evidence/TC-2.png)\n\n  <details open>", ac
        )
        self.assertIn("  </details>\n\n- **TC-5 t5: FAIL.**\n\n  <details open>", ac)  # a blank line between cases
        self.assertIn("**PASS**\n\n- **TC-1 t1: PASS.**\n\n  ok\n\n  <details><summary>", ac)

    def test_a_failed_cases_image_is_linked_only_when_the_file_exists(self):
        """Only a FAIL links its image (changed 2026-12-02: every checked case did). A passing case's image left on
        disk, from an earlier failed run in a reused ticket folder, is never linked."""
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        r = report.render_report(d)
        self.assertIn("- **TC-2 Reject 131: FAIL.**\n\n  131 saved\n\n  <details open>", r)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", r)
        (d / "evidence" / "TC-1.png").write_bytes(b"png")
        (d / "evidence" / "TC-2.png").write_bytes(b"png")
        r = report.render_report(d)
        self.assertIn("- **TC-2 Reject 131: FAIL.**\n\n  131 saved\n\n  [image](evidence/TC-2.png)\n", r)
        self.assertEqual(r.count("evidence/TC-2.png"), 1)  # linked once, never embedded
        self.assertNotIn("![", r)
        self.assertNotIn("has no evidence image", r)
        self.assertIn("- **TC-1 Save 130: PASS.**\n\n  Saved\n\n  <details>", r)
        self.assertNotIn("evidence/TC-1.png", r)
        # annotated=False on a failed case result must surface as "(not highlighted)"
        nohl = {**RUN1_FAIL, "cases": [RUN1_FAIL["cases"][0], {**RUN1_FAIL["cases"][1], "annotated": False}]}
        d2 = self.rundir("2026-11-23-PROJ-1-nohl", plan=PLAN1, runs=[("form", nohl)])
        (d2 / "evidence" / "TC-2.png").write_bytes(b"png")
        self.assertIn("[image](evidence/TC-2.png) (not highlighted)", report.render_report(d2))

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
        _, r = self.render_run(runs)
        self.assertIn(
            "\n\n⚠️ PASS WITH NOTES · build 1.42 · 2026-11-23 · 2 of 2 cases passed · 1 bug\n\n"
            "Q1 open blocking question; Broken HIGH found on its page, not by its cases\n\n",
            r,
        )
        self.assertIn("### Broken (HIGH, CONFIRMED)\n\n- Page /form\n", r)  # PROJ-1's bug, as the verdict counts it
        self.assertNotIn("none", r.split("## Bugs")[1])

    def test_a_folder_named_like_a_case_image_is_not_one(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        (d / "evidence" / "TC-2.png").mkdir(parents=True)
        r = report.render_report(d)
        self.assertIn("- **TC-2 Reject 131: FAIL.**\n\n  131 saved\n\n  <details open>", r)
        self.assertNotIn("evidence/TC-2.png", r)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", r)

    def test_an_empty_case_image_is_no_image(self):  # an interrupted screenshot
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1_FAIL)])
        (d / "evidence" / "TC-1.png").write_bytes(b"")
        (d / "evidence" / "TC-2.png").write_bytes(b"")
        r = report.render_report(d)
        self.assertIn("   - TC-2 has no evidence image: take it or say why.\n", r)
        self.assertNotIn("evidence/TC-2.png", r)
        self.assertNotIn("TC-1 has no evidence image", r)  # it passed: it needs none
        self.assertNotIn("No screenshot", r)

    def test_case_fold_opens_when_a_case_did_not_pass(self):  # the outer fold was never checked
        runs = [("form", {**RUN1, "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "FAIL"}]})]
        _, r = self.render_run(runs)
        self.assertIn("- **TC-2 Reject 131: FAIL.**\n\n  <details open><summary>Steps</summary>", r)
        self.assertIn("- **TC-1 Save 130: PASS.**\n\n  <details><summary>Steps</summary>", r)
        _, r = self.render_run([("form", RUN1)])
        self.assertNotIn("<details open>", r)

    def test_open_beats_resolved_and_blocking_comes_first(self):
        a = {
            **RUN1,
            "target": "/a",
            "cases": [],
            "questions": [{"text": "Same?", "status": "resolved", "answer": "x"}, "[HIGH] B?", "C?"],
        }
        b = {**RUN1, "target": "/b", "cases": [], "questions": ["same?", "[BLOCKING] A?"]}
        _, r = self.render_run([("a", a), ("b", b)], plan={**PLAN1, "questions": []})
        self.assertNotIn("Resolved questions", r)  # asked open on /b: still open
        opened = r.split("## What to do", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(opened.count("Answer: "), 4)
        self.assertLess(opened.index("[BLOCKING] A?"), opened.index("[HIGH] B?"))
        self.assertLess(opened.index("[HIGH] B?"), opened.index("C?"))
        self.assertIn("Same?", opened)

    def test_plan_only_lists_a_resolved_question_once(self):  # once bare (looked open), once answered
        plan = {**PLAN1, "kind": "plan", "questions": [{"text": "Units?", "status": "resolved", "answer": "km/h"}]}
        r = report.render_report(self.rundir("2026-11-23-PROJ-1", plan=plan))
        self.assertEqual(r.count("Units?"), 1, r)
        self.assertIn("- Units? — answer: km/h", r)

    def test_bug_evidence_naming_a_folder_has_no_image(self):
        bugs = [
            {"title": t, "severity": "LOW", "classification": "CONFIRMED", "evidence": ev}
            for t, ev in (("b1", ".."), ("b2", "."), ("b3", "/"))
        ]
        r = report.render_report(
            self.rundir(
                "2026-11-24-r", runs=[("f", {"mode": "explore", "target": "/f", "status": "COMPLETED", "bugs": bugs})]
            )
        )
        self.assertIn("### b1 (LOW, CONFIRMED)\n\n- Page /f\n", r)
        self.assertNotIn("[image](evidence/", r)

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
        d, r = self.render_run([("form", found)], plan=PLAN1_ANSWERED)
        self.assertIn("\n\n❌ FAIL · ", r)
        (d / "bugs/BUG-1.md").write_text("# Save drops data on /form\n\nbody\n")
        (d / "bugs/BUG-3.md").write_text("# Named by a case\n")
        (d / "bugs/notes.md").write_text("# not a draft\n")
        (d / ".data/run-form.json").write_text(
            json.dumps({**found, "cases": [{**RUN1["cases"][0], "bug": "see BUG-3"}, RUN1["cases"][1]]})
        )
        report.write_report(d)
        self.assertNotIn("did not see", (d / "REPORT.md").read_text())  # its bugs or a case name both: not repeated
        (d / "bugs/BUG-3.md").unlink()
        (d / "bugs/BUG-2.md").write_text("# Toast <b>overlaps</b> Save\n")
        (d / ".data/run-form.json").write_text(json.dumps(RUN1))  # the resumed explorer didn't see it again
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertIn("\n\n✅ PASS · ", r)  # drafts alone never change a verdict
        self.assertIn(  # its history holds this run's line alone, which the status line says: no table
            "## History\n\nEarlier bugs this run did not see",
            r,
        )
        self.assertIn(
            "\n\nEarlier bugs this run did not see (no verdict counts them; file one if it still applies):\n\n"
            "- [BUG-1](bugs/BUG-1.md) Save drops data on /form\n- [BUG-2](bugs/BUG-2.md) Toast &lt;b>overlaps&lt;/b> Save\n",
            r,
        )
        self.assertNotIn("not a draft", r)
        self.assertNotIn("File the bug", r)  # no verdict counts them: in the history, not in What to do

    def test_test_data_left_in_the_app_is_something_to_act_on(self):  # it was only in the folded exploration notes
        run = {**RUN1, "notes": "Explored the form.\nLeft in the app: qa-sdet-zone-1 (delete refused: budget used up)"}
        _, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        sec = r[r.index("## What to do") : r.index("## Results")]
        self.assertIn(
            "1. Delete the test data left in the app on /form: qa-sdet-zone-1 (delete refused: budget used up)\n", sec
        )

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
        """REPORT.md of one run on /form with this brief, this saved request log and these run fields."""
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, **run})])
        (d / ".data/brief-form.md").write_text(brief)
        (d / ".data/requests-form.log").write_text(log)
        self.config(allowedHosts=["qa.example"])
        report.write_report(d)
        return (d / "REPORT.md").read_text()

    def test_what_a_run_changed_in_the_app_is_said_at_the_top(self):
        """Found live: a shared record an explorer created and deleted was on line 261 of its report, in a not-tested
        line. What a run changed is under the status line: its own account, the calls its saved log shows, and what
        it was approved to change."""
        r = self.changed(self.NOTHING, self.WROTE, changes=["created zone qa-sdet-zone-1", "deleted it again"])
        top = r[: r.index("## What to do")]
        self.assertIn(
            "**Changes made in the app** on /form: created zone qa-sdet-zone-1; deleted it again. Calls that can "
            "change data, as the saved request log shows: POST /api/zones; DELETE /api/zones/:id; 1 GraphQL or RPC "
            "call nobody read. Approved for this run: nothing.\n",
            top,
        )
        sec = r[r.index("## What to do") : r.index("## Results")]
        self.assertIn(
            "1. Check what the run on /form changed in the app: it was approved to change nothing and lists: created "
            "zone qa-sdet-zone-1; deleted it again\n",
            sec,
        )
        r = self.changed(self.NOTHING, self.WROTE)  # it lists nothing: the calls are what is known
        self.assertIn("**Changes made in the app** on /form: none listed. Calls that can change data,", r)
        sec = r[r.index("## What to do") : r.index("## Results")]
        self.assertIn(
            "Check what the run on /form changed in the app: it was approved to change nothing and sent 2 kinds of "
            "call that can change data (Changes made in the app, above)\n",
            sec,
        )
        # found by audit: a GraphQL call nobody read is counted (docs/GUIDE.md) also when it is the only call that can
        r = self.changed(self.NOTHING, "1. [POST] https://qa.example/graphql => [200] OK\n")
        self.assertIn(
            "**Changes made in the app** on /form: none listed. Calls that can change data, as the saved request log "
            "shows: 1 GraphQL or RPC call nobody read. Approved for this run: nothing.\n",
            r,
        )
        r = self.changed(self.APPROVED, self.WROTE, changes=["created zone qa-sdet-zone-1; deleted"])
        self.assertIn("Approved for this run: create zones named qa-sdet-….\n", r)
        self.assertNotIn("Check what the run", r)  # the reader compares the two lists

    def test_a_write_call_the_notes_name_read_only_changed_nothing(self):
        """Found by audit: a run approved to change nothing whose one write call was a search sent as POST got a What to
        do item, though its notes named the call read-only as run-json.md asks."""
        search = "1. [POST] https://qa.example/api/search?q=north => [200] OK\n"
        r = self.changed(self.NOTHING, search)
        self.assertIn("Calls that can change data, as the saved request log shows: POST /api/search.", r)  # control
        self.assertIn("Check what the run on /form changed in the app", r)
        r = self.changed(self.NOTHING, search, notes="Explored the list.\nRead-only: POST /api/search")
        self.assertNotIn("Changes made in the app", r)
        self.assertNotIn("Check what the run", r)
        r = self.changed(self.NOTHING, self.WROTE + search.replace("1.", "4."), notes="Read-only: POST /api/search")
        self.assertIn(
            "Calls that can change data, as the saved request log shows: POST /api/zones; DELETE /api/zones/:id; 1 "
            "GraphQL or RPC call nobody read. Approved",
            r,
        )
        self.assertIn("approved to change nothing and sent 2 kinds of call that can change data", r)

    def test_a_run_that_changed_nothing_and_one_from_before_the_rule_say_nothing(self):
        quiet = (
            "1. [GET] https://qa.example/api/zones => [200] OK\n2. [POST] https://qa.example/api/zones => [400] Bad\n"
        )
        self.assertNotIn("Changes made in the app", self.changed(self.NOTHING, quiet))
        old = self.changed("# Explorer brief: /form\nmode: ticket\n\n## Card\n", self.WROTE, changes=["created a zone"])
        self.assertNotIn("Changes made in the app", old)  # its brief promised nothing: nothing is held against it
        self.assertNotIn("Check what the run", old)

    def test_a_change_an_earlier_attempt_made_is_judged_by_what_that_attempt_was_approved(self):
        """Found by audit: `may_change` is asked anew at every run, and the merge keeps an earlier attempt's `changes`.
        Judged by the newest brief, a resume approved to create notes hid the note an attempt approved for nothing had
        created (its bug said to file it), and a re-run approved for nothing flagged a change that had been approved."""
        from support import GOOD_SPEC, good_draft

        from qa_sdet import results

        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        bug.update(draft_path="bugs/BUG-1.md", hash="abc123", ticket="PROJ-1")
        failed = [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}]

        def resumed(first, then):
            """REPORT.md after a run on /form approved `first` and its resume approved `then`."""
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
            return (d / "REPORT.md").read_text()

        r = resumed([], ["create notes named qa-sdet-…"])
        self.assertIn("lists: created note qa-sdet-note-1\n", r)  # Check what the run on /form changed in the app
        self.assertIn("Check before filing: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH): found on a page whose", r)
        self.assertIn(
            "Approved for this run: create notes named qa-sdet-…. An earlier attempt was approved: nothing.", r
        )
        r = resumed(["create notes named qa-sdet-…"], [])
        self.assertNotIn("Check what the run", r)
        self.assertIn("File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)\n", r)
        self.assertIn(
            "Approved for this run: nothing. An earlier attempt was approved: create notes named qa-sdet-….", r
        )
        r = resumed([], [])  # control: neither attempt was approved
        self.assertIn("lists: created note qa-sdet-note-1\n", r)
        self.assertNotIn("An earlier attempt", r)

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
                report.write_report(d)
                self.assertEqual(results.earlier_attempt(d / ".data", "form"), not written)  # the batch stops
                said = "Check what the run on /form changed in the app" in (d / "REPORT.md").read_text()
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
        r = self.changed(self.NOTHING, not_tested=lacked)
        sec = r[r.index("## What to do") : r.index("## Results")]
        self.assertIn(
            "Approve or set up what the run on /form lacked, then run it again (`--may-change '<what>'`): create a "
            "note named qa-sdet-note-1; group North: switch Mixed on\n",
            sec,
        )
        self.assertNotIn("read-only page", sec)
        old = self.changed("mode: ticket\n\n## Card\n", not_tested=lacked)  # a run from before the rule: as before
        self.assertNotIn("Approve or set up", old)

    def test_nothing_left_in_the_app_is_nothing_to_do(self):  # a live run wrote "Left in the app: none."
        for none in ("none", "None.", "nothing", "n/a", "-", "none. Browser closed.", "nothing (no write was sent)"):
            run = {**RUN1, "notes": f"Explored the form.\nLeft in the app: {none}\nOld test data in the app: {none}"}
            _, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
            self.assertNotIn("Delete the test data", r, none)
            self.assertNotIn("old test data", r, none)

    def test_old_test_data_an_explorer_saw_is_something_to_act_on(self):
        """Found live: two `qa-sdet-` records of runs a week old were still in the app, and nothing listed them. An
        explorer names the ones it sees and did not make; it never deletes them."""
        run = {**RUN1, "notes": "Explored the form.\nOld test data in the app: qa-sdet-zone-1123, qa-sdet-zone-1125"}
        _, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        sec = r[r.index("## What to do") : r.index("## Results")]
        self.assertIn(
            "1. Delete the old test data still in the app, seen on /form (an earlier run's): qa-sdet-zone-1123, "
            "qa-sdet-zone-1125\n",
            sec,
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
        r = (d / "REPORT.md").read_text()
        tail = r[r.index("did not see") :]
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
        r = report.render_report(d)
        self.assertIn(
            "### BUG-1 image and video (HIGH, CONFIRMED)\n\n- Page /f\n- [image](evidence/BUG-1.png) · [video](evidence/BUG-1.webm) · ⚠",
            r,
        )
        self.assertIn("### BUG-2 video only (HIGH, CONFIRMED)\n\n- Page /f\n- [video](evidence/BUG-2.webm) · ⚠", r)
        self.assertIn(
            "### BUG-3 folder named like a video (HIGH, CONFIRMED)\n\n- Page /f\n- ⚠ no draft", r
        )  # the badge stays

    def test_odd_not_tested_shapes(self):  # a string listed its letters; a list category raised TypeError
        _, r = self.render_run([("form", {**RUN1, "not_tested": "keyboard"})])
        self.assertNotIn("## Not tested", r)  # each case alone: one failure must not hide the other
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
        sec = r[r.index("## Not tested") :]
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


class Details(Rendering):
    """What a reader sees in a bug's entry, the status lines and What to do, detail by detail."""

    def folder(self, name, plan, runs, files=(), **cfg):
        d = self.rundir(name, plan=plan, runs=runs)
        for rel, body in dict(files).items():
            (d / rel).write_bytes(body if isinstance(body, bytes) else body.encode())
        self.config(**cfg)
        report.write_report(d)
        return d, (d / "REPORT.md").read_text()

    def test_confirmed_bugs_come_first_in_what_to_do(self):
        bugs = [
            {"route": "/form", "title": "Flaky toast", "severity": "LOW", "classification": "SUSPECTED"},
            {"route": "/form", "title": "Saves 131", "severity": "HIGH", "classification": "Confirmed (2/2)"},
        ]
        _, r = self.folder("2026-11-23-PROJ-1", PLAN1_ANSWERED, [("form", {**RUN1, "bugs": bugs})])
        todo = r.split("## What to do\n\n")[1].split("\n\n")[0]
        self.assertEqual(
            todo.splitlines()[:2],
            ["1. Check the bug: Saves 131 (HIGH)", "2. Check the bug: Flaky toast (LOW, SUSPECTED)"],
        )

    def test_a_bug_entry_names_its_cases_image_and_duplicates(self):
        plan = {**PLAN1_ANSWERED, "cases": [*PLAN1["cases"], {"id": "TC-3", "ticket": "PROJ-1", "title": "Paste"}]}
        cases = [{"id": f"TC-{n}", "status": "FAIL", "bug": "BUG-1"} for n in (1, 2, 3)]
        bug = {"route": "/form", "severity": "LOW", "classification": "suspected  flaky", "draft_path": "bugs/BUG-1.md"}
        dups = {"BUG-1": [{"summary": "no key"}, "PROJ-9", {"key": "PROJ-77", "summary": "Similar"}]}
        _, r = self.folder(
            "2026-11-23-PROJ-1",
            plan,
            [("form", {**RUN1, "cases": cases, "bugs": [{**bug, "annotated": False}]})],
            {
                "bugs/BUG-1.md": "# From the draft\n",
                "evidence/BUG-1.png": b"png",
                ".data/jira-dups.json": json.dumps(dups),
            },
        )
        entry = r.split("\n## Bugs\n\n")[1].split("\n## ")[0]
        self.assertTrue(entry.startswith("### BUG-1 From the draft (LOW, SUSPECTED FLAKY)\n\n"), entry)  # no title
        self.assertIn("\n- Page /form · found by TC-1 (AC-1); TC-2 (AC-2); TC-3\n", entry)  # TC-3 names no AC
        self.assertIn("\n- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png) (not highlighted) · ⚠", entry)
        self.assertEqual(  # only a hit with a key
            [x for x in entry.splitlines() if "duplicate" in x],
            ["- possible duplicate: PROJ-77 Similar (check it before filing)"],
        )

    def test_a_bug_no_ticket_counts_is_said_so_and_filed_to_the_configured_project(self):
        bug = {"route": "/other", "severity": "LOW", "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        files = {"bugs/BUG-1.md": "no heading line\n", "evidence/BUG-1.png": b"png"}
        files.update(dict.fromkeys(("evidence/BUG-1.webm", "evidence/BUG-1-network.txt", "repro/BUG-1.spec.ts"), b""))
        for n, (title, cfg, project, summary) in enumerate(
            (("Fallback title", {"jiraProject": " ZZ "}, "ZZ", "'Fallback title'"), (None, {}, "'<PROJ>'", "BUG-1"))
        ):
            with self.subTest(cfg=cfg):
                b = {**bug, "title": title} if title else bug
                d, r = self.folder(
                    f"2026-11-2{n}-PROJ-1",
                    PLAN1_ANSWERED,
                    [("form", {**RUN1, "target": "/other", "bugs": [b]})],
                    files,
                    **cfg,
                )
                self.assertIn(
                    "\n- Page /other · no ticket's verdict counts it\n", r
                )  # its run's page is none of theirs
                self.assertIn(
                    f"\nacli jira workitem create --project {project} --type Bug --summary {summary} --description-file ",
                    r,
                )  # its draft has no title line: the bug's title, else its id
                self.assertNotIn("workitem link create", r)  # no ticket to link it to
                # an empty file (an interrupted video, log or spec) is nothing to attach, as an empty image is not
                self.assertIn(f"\n# attach (look at images and videos first): {d / 'evidence/BUG-1.png'}\n", r)

    def test_a_bug_of_two_tickets_names_both_under_the_first(self):
        form = {**RUN_FORM, "bugs": [{k: v for k, v in RUN_FORM["bugs"][0].items() if k != "ticket"}]}
        cases = [RUN_LIST["cases"][0], {**RUN_LIST["cases"][1], "bug": "BUG-1"}]
        _, r = self.folder("2026-11-23-two", PLAN, [("form", form), ("list", {**RUN_LIST, "cases": cases})])
        self.assertIn("\n- Page /form · found by TC-2 (AC-2); TC-4 (AC-1) · ticket PROJ-1, PROJ-2\n", r)

    def test_status_lines_say_builds_runs_and_bugs(self):
        explore = {**RUN_FORM, "mode": "explore", "cases": [], "bugs": [], "questions": [], "not_tested": []}
        runs = [("form", explore), ("list", {**explore, "target": "/list", "status": None, "build": "1.43"})]
        _, r = self.folder("2026-11-24-a", {}, runs)
        self.assertIn(
            "\n\nexplore · 2026-11-24 · build 1.42, 1.43 · /form COMPLETED; /list ? · no bugs\n\n"
            "## What to do\n\nNothing needs your action.\n\n",
            r,
        )
        _, r = self.folder("2026-11-24-b", {"kind": "explore", "title": "x"}, [])  # a plan, no run yet
        self.assertIn("\n\nexplore · 2026-11-24 · build not run yet · no bugs\n\n## What to do\n\nNothing", r)
        _, r = self.folder("2026-11-24-c", PLAN, [("form", RUN_FORM), ("list", {**RUN_LIST, "build": "1.43"})])
        self.assertIn("\n\nticket · 2026-11-24 · build 1.42, 1.43\n\n", r)
        _, r = self.folder("2026-11-24-d", PLAN, [])
        self.assertIn("\n\nticket · 2026-11-24 · build not run yet\n\n", r)
        _, r = self.folder("2026-11-24-e", {**PLAN, "kind": "plan", "questions": ["Units?"]}, [])
        self.assertIn("# QA report: PROJ-1, PROJ-2\n\nplan · 2026-11-24 · not run yet · 4 cases\n\n", r)

    def test_setup_a_run_lacked_lists_five_then_counts_the_rest(self):
        for n, more in ((5, ""), (6, "; +1 more under Not tested")):
            with self.subTest(n=n):
                lacked = [{"category": "needs_setup", "text": f"s{i}"} for i in range(1, n + 1)]
                run = {**RUN1, "not_tested": lacked, "changes": []}
                brief = {".data/brief-form.md": Layout.NOTHING}  # the run's brief: what it was approved to change
                _, r = self.folder(f"2026-11-2{n}-PROJ-1", PLAN1_ANSWERED, [("form", run)], brief)
                line = next(x for x in r.splitlines() if "Approve or set up" in x)
                self.assertTrue(line.endswith(": s1; s2; s3; s4; s5" + more), line)


class Escaping(Rendering):
    """Text from a run or a plan can't break the Markdown or add HTML."""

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
        self.assertEqual(
            headings,
            [
                "# PROJ-1: s # H1 \\| x",
                "## What to do",
                "## Results",
                "### AC-1 - x t: FAIL",
                "## Bugs",
                "### known bug ab\\|cd ef t (unrated)",
                "## Exploration notes",
            ],
        )
        self.assertIn("\n\n❌ FAIL · build 1 ## b · ", r)  # in a line, not a heading
        self.assertIn(
            "- **TC-1 t: FAIL (BUG-9 \\| &lt;img src=x> new).**\n\n  [image](evidence/TC-1.png)", r
        )  # not a link: not exactly BUG-n
        self.assertNotIn("](bugs/BUG-9", r)
        self.assertIn("1. Check the bug: known bug ab\\|cd ef t (unrated)\n", r)
        self.assertNotIn("<img", r)
        explore = self.rundir("2026-11-24-x", plan={"kind": "explore", "title": "T\n## injected"}, runs=[("f", run)])
        self.assertTrue(report.render_report(explore).startswith("# QA report: T ## injected\n\nexplore · "))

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
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("<!--", r)
        self.assertNotIn("<script>", r)
        self.assertIn("q &lt;details>", r)  # the run's own text is escaped; our folds are the only real tags
        self.assertIn("&lt;script>alert(1)&lt;/script>", r)
        self.assertIn("saw ![p]\\(https://evil.example/t.png) [here]\\(https://evil.example)", r)  # links stay text
        self.assertIn("— other:", r)  # the coverage line is in the folded page title now
        self.assertIn("\n\\```<br>rest\n", r)
        self.assertIn(
            "### BUG-1 bad @@ title (LOW)\n\n- Page /f\n- [draft](bugs/BUG-1.md) · [image](evidence/BUG-1.png)\n", r
        )
        self.assertIn("### two (LOW)\n\n- Page /f\n- [image](evidence/shot%20%281%29.png)\n", r)
        self.assertIn("--body-file '", r)  # a folder name with a space is quoted inside the command
        self.assertEqual(spacing_problems(r), [])
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn("| [PROJ-1](2026-11-23-odd%20name/REPORT.md) |", idx)  # one ticket: its key; the target quoted

    def test_string_steps_cannot_fence_off_the_report(self):
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "steps": "```js\nalert(1)"}, PLAN1["cases"][1]]}
        _, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertIn("\n  \\```js<br>alert(1)\n", r)  # escaped, inside the case's fold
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
        self.assertIn("  1. 1\\. Open form\n  2. 2\\) Type 130\n", r)
        self.assertIn("  - \\- rounding\n  - \\# loud\n- **Out of scope:**\n  - \\```x\n", r)
        self.assertIn("- 1\\. Keyboard only\n- \\---\n", r)
        self.assertIn("- \\- Units?\n", r)

    def test_a_heading_ending_in_a_hash_keeps_it(self):
        """`Add column #` as a summary, a plan title or an AC text: a trailing ` #` closes an ATX heading and is dropped."""
        plan = {**PLAN1, "title": "Rows #", "tickets": [{**PLAN1["tickets"][0], "summary": "Add column #"}]}
        plan["tickets"][0]["acs"] = [{"id": "AC-1", "text": "Shows vehicle #"}]
        _, r = self.render_run([], plan={**plan, "kind": "plan"})
        self.assertTrue(r.startswith("# PROJ-1: Add column \\#\n"), r)
        self.assertIn("\n### AC-1 Shows vehicle \\#\n", r)
        many = {**plan, "tickets": [*plan["tickets"], {"key": "PROJ-2", "summary": "x"}]}
        _, r = self.render_run([], plan=many)
        self.assertTrue(r.startswith("# QA report: Rows \\#\n"), r)

    def test_summary_lines_are_html_escaped_once(self):  # `\|` showed as typed; a case title was escaped twice
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "title": "a|b <i>x</i> & c\\d"}, PLAN1["cases"][1]]}
        _, r = self.render_run([("form", {**RUN1, "target": "/f|g"})], plan=plan)
        self.assertIn("- **TC-1 a\\|b &lt;i>x&lt;/i> & c\\\\d: PASS.**", r)  # Markdown escapes once, in a list line
        self.assertIn("<summary>/f|g (run-form.json: COMPLETED, build 1.42)</summary>", r)  # HTML escapes in a summary
        self.assertNotIn("<i>", r)

    def test_reason_and_case_lines_escape_case_id_and_ac(self):  # the only place ids reached the report unescaped
        plan = {**PLAN1, "cases": [{**PLAN1["cases"][0], "id": "<img src=x onerror=alert(1)>", "ac": "<b>AC</b>"}]}
        _, r = self.render_run(
            [("form", {**RUN1, "cases": [{"id": "<img src=x onerror=alert(1)>", "status": "FAIL"}]})], plan=plan
        )
        self.assertIn("\n\n&lt;img src=x onerror=alert(1)> failed (&lt;b>AC&lt;/b>)\n\n", r)  # the reason line
        self.assertIn("- **&lt;img src=x onerror=alert(1)> Save 130: FAIL.**", r)
        self.assertNotIn("<img", r)
        self.assertNotIn("<b>", r)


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
        self.assertIn("<summary>Suggested follow-up leads (1)</summary>", r)
        self.assertIn("- HIGH /zones/:id/history (child-route): History tab: edits keep a log", r)

    def test_stop_reason_is_checked_at_ingest_and_shown_in_the_exploration_notes(self):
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
        notes = r.split("## Exploration notes")[1]
        self.assertIn("Stopped: diminishing_returns", notes)
        self.assertIn("tried the form", notes)
        d, r = self.render_run([("form", {**RUN_FORM, "notes": "tried the form"})])
        self.assertNotIn("Stopped:", r)  # without the field the notes read as before


if __name__ == "__main__":
    unittest.main()
