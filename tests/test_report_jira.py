"""The Jira comment, and the filing blocks of the handoff (`qa-mem report --handoff`) (qa_sdet.report)."""

import json
import re
import unittest
from unittest import mock

from support import PLAN, PLAN1, PLAN1_ANSWERED, RUN1, RUN_FORM, TEMPLATES, Rendering, cli, good_draft, section

from qa_sdet import (
    core,
    inbox,
    ingest,
    jira_dups,
    md,
    report,
    report_blocks,
    results,
    run_folder,
    runstate,
)


class JiraDraft(Rendering):
    """JIRA.md: the ticket's Jira comment, for every verdict, and what to check before posting it."""

    def test_a_fail_gets_a_fail_comment_and_stale_jira_drafts_are_removed_while_legacy_files_stay(self):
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
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=runs)
        for old in ("JIRA-PROJ-1.md", "JIRA-PROJ-9.md"):
            (d / old).write_text("old draft")  # stale per-key JIRA drafts removed
        for legacy in ("jira-comment.txt", "jira-comment-PROJ-1.txt"):
            (d / legacy).write_text("legacy draft")  # previously generated files left alone
        report.write_report(d)
        draft = (d / "JIRA.md").read_text()  # a FAIL comment now, never the old or a pass one
        self.assertTrue(draft.startswith("**QA Status: FAIL** ❌\n"), draft)
        self.assertIn("\n- ❌ TC-2 Reject 131\n", draft)
        self.assertEqual(sorted(p.name for p in d.glob("JIRA*.md")), ["JIRA.md"])  # stale: removed
        self.assertEqual((d / "jira-comment.txt").read_text(), "legacy draft")
        self.assertEqual((d / "jira-comment-PROJ-1.txt").read_text(), "legacy draft")
        self.assertIn("\n\n❌ FAIL · ", self.handoff(d))
        self.assertIn("\n**FAILED** · ", (d / "REPORT.md").read_text())

    def test_a_failed_render_leaves_no_earlier_pass_draft(self):  # "Passed on …" stayed postable after a FAIL
        d, _ = self.render_run([("form", RUN1)])
        self.assertIn("**QA Status: BLOCKED** ⚠️", (d / "JIRA.md").read_text())  # PLAN1's open Q1
        legacy = d / "jira-comment.txt"
        legacy.write_text("legacy comment")
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        run_folder.run_file(d, "form").write_text(json.dumps(failed))
        with mock.patch.object(report, "render_report_bundle", side_effect=TypeError("boom")):
            report.write_report(d)
        self.assertEqual(sorted(p.name for p in d.glob("JIRA*.md")), [])  # no verdict vouches for them now
        self.assertEqual(legacy.read_text(), "legacy comment")  # previously generated file stays untouched
        r = (d / "REPORT.md").read_text()
        self.assertIn("Could not render this report: TypeError: boom", r)
        self.assertIn("Jira comment drafts", r)  # says they are gone and why

    def test_an_unreadable_run_file_blocks_the_ticket(self):  # its FAIL and its bug were dropped: a pass draft
        cut = json.dumps({**RUN1, "cases": [{"id": "TC-2", "status": "FAIL"}]})[:-20]  # cut off mid-write
        for runs, why in (([("form", RUN1)], "all cases passed elsewhere"), ([], "the only run file")):
            with self.subTest(why):
                d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=runs)
                run_folder.run_file(d, "form-resume").write_text(cut)
                report.write_report(d)
                r = self.handoff(d)
                self.assertIn("\n\n⛔ BLOCKED · ", r)
                report_md = (d / "REPORT.md").read_text()
                self.assertIn("\n**BLOCKED** · ", report_md)
                self.assertIn(
                    "Fix or remove run-form-resume.json: it could not be read, so its results are not counted.",
                    section(report_md, "What to do next"),
                )
                self.assertIn("\n\nrun-form-resume.json unreadable: its results are not counted\n\n", r)
                draft = (d / "JIRA.md").read_text()
                self.assertIn("**QA Status: BLOCKED** ⚠️", draft)  # never a pass
                self.assertNotIn(".json", draft)  # by no file name
                if not runs:  # no run file read gave a build: REPORT.md and the handoff say so
                    self.assertIn(
                        "- The build under test is unknown: no run could read it.\n", (d / "REPORT.md").read_text()
                    )
                    self.assertIn("could not be verified", draft)
                    self.assertIn("The build is unknown in this run: confirm", r)
                self.assertIn("PROJ-1 ⛔ BLOCKED", (d.parent / "README.md").read_text())  # the run index agrees
                # a partial --retest must not carry a pass this verdict didn't trust
                self.assertEqual(runstate.plan_find(core.project_of(d), run_dir=d)["latest_run"]["passed_cases"], [])
                for f in run_folder.run_files(d):
                    f.unlink()
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", failed)])
        run_folder.run_file(d, "form-resume").write_text(cut)
        report.write_report(d)
        self.assertIn("\n\n❌ FAIL · ", self.handoff(d))  # a failure it did read still wins

    def test_a_blocked_run_gets_no_pass_draft(self):  # its cases said PASS; the run said BLOCKED
        d, report_md = self.render_run([("form", {**RUN1, "status": "BLOCKED", "summary": "session expired"})])
        r = self.handoff(d)
        self.assertIn("\n\n⛔ BLOCKED · build 1.42 · ", r)
        self.assertIn("Clear what stopped the run on /form, then run it again.", section(report_md, "What to do next"))
        self.assertIn("- The run on /form ended blocked: session expired.\n", report_md)
        self.assertIn("\n\nthe run on /form ended BLOCKED: session expired\n\n", r)
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertNotIn("1.42", draft)  # tested build stays in REPORT.md
        self.assertIn("Build 1.42", report_md)
        self.assertIn("⛔ BLOCKED", (d.parent / "README.md").read_text())  # the run index agrees

    def test_a_blocked_ticket_with_duplicate_and_unrun_cases_stays_blocked(self):
        more = [
            {**PLAN1["cases"][1], "title": "Reject 132"},  # TC-2 again
            {**PLAN1["cases"][0], "id": "TC-3", "ac": "", "title": "List", "route": "/list"},
        ]
        plan = {**PLAN1_ANSWERED, "cases": PLAN1["cases"] + more}
        d, _ = self.render_run([("form", {**RUN1, "status": "BLOCKED", "summary": "session expired"})], plan=plan)
        r = self.handoff(d)
        why = "TC-2 repeats an id in plan.json: its result can't be told apart; TC-3 not run: no result reported for /list"
        self.assertIn(f"\n\n{why}; +1 more\n\n", r)
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn("\n- ⏭️ TC-3 List\n", draft)
        self.assertNotIn("Open form", draft)  # unexecuted plan step is never claimed
        nameless = {k: v for k, v in RUN1.items() if k != "target"} | {"status": "BLOCKED"}  # its file names it
        d, _ = self.render_run([("form", nameless)], plan=PLAN1_ANSWERED)
        self.assertIn("\n\nthe run on run-form.json ended BLOCKED\n\n", self.handoff(d))
        self.assertTrue((d / "JIRA.md").read_text().startswith("**QA Status: BLOCKED** ⚠️\n"))

    def test_requirements_drift_blocks_pass_in_both_report_and_jira_md(self):
        drifted = lambda drift: {**PLAN1_ANSWERED, "tickets": [{**PLAN1["tickets"][0], "drift": drift}]}
        plan = drifted("description changed in Jira\nsince 2026-11-20")
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        blocked = {**RUN1, "status": "BLOCKED", "summary": "session expired"}
        for run, report_head, jira_head in (
            (RUN1, "BLOCKED", "BLOCKED"),  # every case passed against requirements that changed: unverified
            (failed, "FAILED", "FAIL"),
            (blocked, "BLOCKED", "BLOCKED"),
        ):
            with self.subTest(jira_head):
                d, report_md = self.render_run([("form", run)], plan=plan)
                r = self.handoff(d)
                draft = (d / "JIRA.md").read_text()
                self.assertTrue(draft.startswith(f"**QA Status: {jira_head}** "), draft)
                self.assertIn(f"\n**{report_head}** · ", report_md)
                if run is RUN1:  # REPORT.md says it in the PASS WITH NOTES reason
                    self.assertIn("\n\nrequirements changed: description changed in Jira since 2026-11-20\n\n", r)
        for odd in (True, ["AC-1 reworded"]):  # drift that is not text: REPORT.md points to plan.json, Jira can't
            with self.subTest(odd):
                d, _ = self.render_run([("form", RUN1)], plan=drifted(odd))
                self.assertIn("requirements changed: see `drift` in plan.json", self.handoff(d))
                draft = (d / "JIRA.md").read_text()
                self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
                self.assertNotIn("plan.json", draft)
        for none in (False, "", " \n"):  # control: no drift, plain pass
            with self.subTest(none=none):
                d, _ = self.render_run([("form", RUN1)], plan=drifted(none))
                draft = (d / "JIRA.md").read_text()
                self.assertTrue(draft.startswith("**QA Status: PASS** ✅\n"), draft)

    def test_build_check_uses_the_builds_of_the_tickets_own_runs(self):  # another ticket's build hid it
        plan = {
            **PLAN1,
            "tickets": PLAN1["tickets"]
            + [{"key": "PROJ-2", "summary": "List", "fix_version": "3.4", "fixed_note": "The list loads."}],
            "cases": PLAN1["cases"] + [{"id": "TC-3", "ticket": "PROJ-2", "title": "List loads", "route": "/list"}],
        }
        for unk in ("unknown", "Unknown", "unknown (missing footer)", "N/A", "undefined", ""):
            runs = [
                ("form", {**RUN1, "build": unk}),
                ("list", {**RUN1, "target": "/list", "build": "3.4.0", "cases": [{"id": "TC-3", "status": "PASS"}]}),
            ]
            d, rep = self.render_run(runs, plan=plan)
            one, two = (
                self.handoff(d).split("Post the Jira comment for PROJ-1")[1].split("Post the Jira comment for PROJ-2")
            )
            self.assertIn(
                "- The build is unknown in this run: confirm the QA app runs 3.5.0 (see REPORT.md).", one, unk
            )
            self.assertNotIn("build is unknown", two.split("\n## ")[0], unk)
            # Tested builds stay in REPORT.md; JIRA-*.md never substitutes tested build or guessed releaseTemplates
            self.assertIn("Build 3.4.0", rep)
            for key in ("PROJ-1", "PROJ-2"):
                c = (d / f"JIRA-{key}.md").read_text()
                self.assertIn("Latest releases could not be verified", c)
                self.assertNotIn("Release-A-", c)
                self.assertNotIn("3.4.0", c)

    def test_a_passing_ticket_asks_for_no_image_before_posting(self):
        """Only a failed case needs its image (changed 2026-12-02: a pass asked for one passing image per page, and
        for "a screenshot" when there was none)."""
        plan = {
            **PLAN1,
            "cases": PLAN1["cases"]
            + [{"id": "TC-3", "ticket": "PROJ-1", "ac": "AC-1", "title": "List", "route": "/list"}],
        }
        runs = [
            (
                "form",
                {
                    **RUN1,
                    "cases": [
                        {"id": "TC-1", "status": "QUESTION", "notes": "Order?"},
                        {"id": "TC-2", "status": "PASS"},
                    ],
                },
            ),
            ("list", {**RUN1, "target": "/list", "cases": [{"id": "TC-3", "status": "PASS"}]}),
        ]
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=runs)
        self.config(releaseTemplates=TEMPLATES)
        for images in (False, True):
            with self.subTest(images=images):
                for cid in ("TC-1", "TC-2", "TC-3"):
                    (d / "evidence" / f"{cid}.png").write_bytes(b"png" if images else b"")
                report.write_report(d)
                r = self.handoff(d)
                rep = (d / "REPORT.md").read_text()
                if images:
                    self.assertIn("Post the Jira comment: [JIRA.md](JIRA.md) — run the block below.\n", r)
                    self.assertNotIn("has no evidence image", r + rep)
                    for cid in ("TC-1", "TC-2", "TC-3"):
                        self.assertIn(f"evidence/{cid}.png", rep)
                else:
                    self.assertNotIn("has no evidence image", r)  # a pass and a QUESTION take none (2026-12-09)

    def test_draft_lines_stay_single_and_true_is_no_text(self):
        plan = {
            **PLAN1,
            "tickets": [{**PLAN1["tickets"][0], "fix_version": True}],
            "cases": [{**c, "route": "/form\ninjected"} for c in PLAN1["cases"]],
        }
        d = self.rundir(
            "2026-11-23-PROJ-1",
            plan=plan,
            runs=[("form", {**RUN1, "not_tested": [True, "Real gap"], "questions": [True]})],
        )
        (d / "evidence/TC-1.png").write_bytes(b"png")
        report.write_report(d)
        r, draft = (d / "REPORT.md").read_text(), (d / "JIRA.md").read_text()
        self.assertIn("Build 1.42 ·", r)  # JSON true is no fix version: no release on REPORT.md either
        self.assertNotIn("Release-A-", r + draft)
        self.assertNotIn("\ninjected", r + draft)
        self.assertNotIn("Add TC-1's image", r)
        self.assertNotIn("- True", r)
        self.assertIn("Real gap", r)
        self.config(releaseTemplates=["Rel-\n{version}"])
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        report.write_report(d)
        self.assertIn("Build 1.42 (Rel- 3.5.0)", (d / "REPORT.md").read_text())
        self.assertNotIn("Rel-", (d / "JIRA.md").read_text())  # JIRA.md never guesses tags from releaseTemplates

    def test_draft_is_paste_ready_markdown_and_asks_for_no_passing_image(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
        (d / "evidence").mkdir(exist_ok=True)
        (d / "evidence" / "TC-1.png").write_bytes(b"png")
        (d / "evidence" / "TC-2.png").write_bytes(b"png")
        self.config(releaseTemplates=TEMPLATES)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("'s image (", r)  # both cases passed: no image to add
        self.assertNotIn("No screenshot", r)
        draft = (d / "JIRA.md").read_text()
        self.assertRegex(
            draft,
            r"\A\*\*QA Status: PASS\*\* ✅\nTested 2 of 2 ticket ACs\n\n"
            r"\*\*Build \(latest releases\)\*\*\n\n(?:- [^\n]+\n)+\n"
            r"\*\*Acceptance Criteria\*\*\n\n(?:- [^\n]+\n)+\n"
            r"\*\*Test Cases / Results\*\*\n\n(?:- [^\n]+\n)+\Z",
        )
        self.assertEqual(re.findall(r"(?m)^- ✅ (TC-\d) ", draft), ["TC-1", "TC-2"])
        self.assertNotRegex(draft, r"BUG-\d|/qa-out/|plan\.json|run-[\w-]*\.json|&lt;|<[A-Za-z]|!\[")

    def test_missing_templates_or_fix_version_leave_no_placeholder_and_report_keeps_tested_build(self):
        d = self.rundir(
            "2026-11-23-PROJ-1",
            plan={**PLAN1, "tickets": [{**PLAN1["tickets"][0], "fix_version": None, "fixed_note": ""}]},
            runs=[("form", RUN1)],
        )
        self.config()  # no releaseTemplates at all
        report.write_report(d)
        rep, draft = (d / "REPORT.md").read_text(), (d / "JIRA.md").read_text()
        self.assertIn("Build 1.42 ·", rep)
        self.assertTrue(
            draft.startswith("**QA Status: BLOCKED** ⚠️\nTested 2 of 2 ticket ACs\n\n**Build (latest releases)**\n"),
            draft,
        )
        self.assertIn("Latest releases could not be verified (no release metadata supplied).", draft)
        for absent in ("1.42", "Release-A", "<"):
            self.assertNotIn(absent, draft)

    def test_pass_with_notes_open_question_renders_blocked_in_jira_md(self):
        runs = [
            (
                "form",
                {
                    **RUN1,
                    "cases": [
                        {"id": "TC-1", "status": "PASS"},
                        {"id": "TC-2", "status": "QUESTION", "notes": "Order unclear"},
                    ],
                },
            )
        ]
        d, _ = self.render_run(runs)
        self.assertIn("\n\n⚠️ PASS WITH NOTES · ", self.handoff(d))
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn("\n- ⚠️ AC-1 Saves 0-130\n- ⚠️ AC-2 Rejects 131\n", draft)
        self.assertIn("\n\n**Test Cases / Results**\n\n- ✅ TC-1 Save 130\n- ⚠️ TC-2 Reject 131\n", draft)

    def test_plan_comment_lists_every_blocking_or_high_question_its_verdict_counts(self):
        """Before a run, plan_comment lists blocking and high questions (never low), respecting ticket ownership."""
        q = {"text": "Q1 [BLOCKING] Is 0 a valid speed?", "ticket": "PROJ-9"}  # a key outside the plan
        d, _ = self.render_run([], plan={**PLAN1, "kind": "plan", "questions": [q]})
        draft = (d / "JIRA.md").read_text()
        self.assertIn("\n**Questions before testing**\n\n- Q1 (Blocking) Is 0 a valid speed?\n", draft)
        two = {
            **PLAN1,
            "kind": "plan",
            "tickets": [*PLAN1["tickets"], {"key": "PROJ-2"}],
            "questions": [{**q, "ticket": " proj-2"}],
        }
        d, _ = self.render_run([], plan=two)  # control: another plan ticket's question
        self.assertNotIn("Questions before testing", (d / "JIRA-PROJ-1.md").read_text())
        self.assertIn("\n- Q1 (Blocking) Is 0 a valid speed?\n", (d / "JIRA-PROJ-2.md").read_text())
        high = {"text": "Q1 [HIGH] Is 0 a valid speed?", "assumption": "0 is valid"}
        low = "Q2 [LOW] Units?"
        d, _ = self.render_run([], plan={**PLAN1, "kind": "plan", "questions": [high, low]})
        self.assertIn(
            "\n**Questions before testing**\n\n- Q1 (High) Is 0 a valid speed?\n",
            (d / "JIRA.md").read_text(),
        )
        # After a run, blocking question still blocks verdict and JIRA.md QA Status
        d_run, _ = self.render_run([("form", RUN1)], plan={**PLAN1, "questions": [q]})
        self.assertIn("\n\nQ1 open blocking question\n\n", self.handoff(d_run))
        self.assertTrue((d_run / "JIRA.md").read_text().startswith("**QA Status: BLOCKED** ⚠️\n"))

    def test_a_question_is_quoted_without_its_id_and_tags_however_they_are_punctuated(self):
        """The plan writes `Q1 [BLOCKING] text`; `Q1: [BLOCKING] text`, `q1 [blocking] …` and `[BLOCKING] Q1 …` are the
        same question (results.QUESTION_TAG reads them so)."""
        for said in ("Q1 [BLOCKING] Is 0 a valid speed?", "Q1: [BLOCKING] Is 0 a valid speed?",
                     "q1. [blocking] Is 0 a valid speed?", "[BLOCKING] Q1 Is 0 a valid speed?",
                     "Q1 - [BLOCKING] [HIGH] Is 0 a valid speed?"):  # fmt: skip
            with self.subTest(said):
                d, _ = self.render_run([], plan={**PLAN1, "kind": "plan", "questions": [said]})
                draft = (d / "JIRA.md").read_text()
                self.assertIn("\n**Questions before testing**\n\n- Q1 (Blocking) Is 0 a valid speed?\n", draft)

    def test_release_names_fill_the_version(self):
        self.assertEqual(report_blocks.release_names(["A-{version}"], "3.5"), (["A-3.5.0"], ""))
        self.assertEqual(report_blocks.release_names(["A-{version}"], "3.5.1"), (["A-3.5.1"], ""))
        self.assertEqual(
            report_blocks.release_names(["A-{version}"], None)[1],
            "the ticket has no single fix version (plan.json fix_version)",
        )
        self.assertEqual(report_blocks.release_names("x", "3.5")[1], "set releaseTemplates in the qa-sdet config")

    def test_round2_report_resilience_types_and_prefixes(self):
        # M2: broken symlink and deeply nested run JSON do not crash report or index
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
        run_folder.run_file(d, "broken").symlink_to(self.t / "missing-target.json")
        run_folder.run_file(d, "deep").write_text("[" * 3000 + "]" * 3000)
        r = report.render_handoff(d)
        self.assertIn("\n\n⛔ BLOCKED · ", r)  # rendered; what they held is unknown
        self.assertIn("run-broken.json unreadable", r)
        self.assertIn("run-deep.json unreadable", r)
        self.assertIn("- run-deep.json could not be read: its results are not counted.\n", report.render_report(d))
        # M5: bool/list case IDs warned & dropped, numeric 0 actual kept, non-string ticket keys ignored in run_summary
        plan_odd = {
            **PLAN1,
            "tickets": [{"key": ["bad"]}, {"key": 12}, *PLAN1["tickets"]],
            "cases": [{"id": True, "title": "bool id"}, {"id": ["x"], "title": "list id"}, *PLAN1["cases"]],
        }
        run_zero = {
            **RUN1,
            "cases": [{"id": "TC-1", "status": "FAIL", "actual": 0}, {"id": "TC-2", "status": "PASS", "actual": "ok"}],
            "pages": [{"route": "/form", "coverage": [{"heuristic": "   ", "result": "pass"}]}],
        }
        d2 = self.rundir("2026-11-23-ODD", plan=plan_odd, runs=[("form", run_zero)])
        r2 = report.render_report(d2)
        self.assertIn("| ❌ Failed | Saved. | 0. |", r2)  # a 0 is shown
        self.assertNotIn("True", r2)
        self.assertNotIn("['x']", r2)
        self.assertNotIn("other:", r2)
        summary = report.run_summary(d2)
        self.assertNotIn("['bad']", summary[2])
        # L4: non-ASCII jiraKeyPrefix 'ß' does not strip 'SS-' in inbox
        con = core.connect()
        try:
            out = inbox.inbox(
                con, self.proj, [{"key": "SS-12", "fields": {"summary": "x", "status": {"name": "Open"}}}], prefix="ß"
            )
            self.assertIn("Next: /qa-sdet:qa-verify SS-12", out)
        finally:
            con.close()

    def test_a_confirmed_bug_on_the_page_of_a_pass_not_re_run_is_in_defects(self):
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        bug = {"route": "/list", "title": "Header misaligned", "severity": "HIGH", "classification": "CONFIRMED"}
        run_list = {"mode": "ticket", "target": "/list", "build": "1.42", "status": "COMPLETED"}
        run_list |= {"cases": [{"id": "TC-2", "status": "PASS"}], "bugs": [bug]}
        run_form = {**RUN1, "build": "1.43", "cases": [{"id": "TC-1", "status": "PASS"}]}
        d, report_md = self.render_run([("list", run_list), ("form", run_form)], plan=plan)
        r = self.handoff(d)
        self.assertIn("Header misaligned HIGH found on its page, not by its cases", r)  # the verdict counts it
        self.assertIn(" · 1 bug", r)
        self.assertNotIn("no ticket's verdict counts it", r + report_md)
        draft = (d / "JIRA.md").read_text()
        self.assertIn("\n**Defects**\n\n- New finding: (HIGH) Header misaligned\n", draft)

    def test_a_suspected_bug_is_omitted_from_defects(self):
        """Only confirmed defects appear under Defects; a suspected bug alone omits the Defects section."""
        bug = {"route": "/form", "title": "Odd thing", "severity": "HIGH", "classification": "suspected"}
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "PASS"}], "bugs": [bug]}
        d, _ = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        txt = (d / "JIRA.md").read_text()
        self.assertNotIn("**Defects**", txt)
        self.assertNotIn("Odd thing", txt)

    def test_kept_and_multi_build_results_stay_in_report_md_while_jira_md_preserves_ids_and_status(self):
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        run_form = {**RUN1, "build": "1.43", "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"}]}
        kept = {
            "id": "TC-2",
            "status": "FAIL",
            "actual": "131 saved",
            "bug": "BUG-1",
            "build": "1.42",
            "ran": "2026-11-22",
        }
        run_list = {**RUN1, "target": "/list", "build": "1.43", "status": "INCOMPLETE", "cases": [kept]}
        d, r = self.render_run([("form", run_form), ("list", run_list)], plan=plan)
        self.assertIn("| ❌ Failed (build 1.42) | Error shown. | 131 saved. (BUG-1) |", r)
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: FAIL** ❌\n"), draft)
        self.assertIn("\n- ✅ TC-1 Save 130\n- ❌ TC-2 Reject 131\n", draft)
        self.assertNotIn("1.42", draft)
        self.assertNotIn("1.43", draft)
        now = {**kept, "build": "1.43"}  # control: failed on the build run here
        d, r = self.render_run([("form", run_form), ("list", {**run_list, "cases": [now]})], plan=plan)
        self.assertNotIn("not re-run", r)
        self.assertIn("| ❌ Failed | Error shown. | 131 saved. (BUG-1) |", r)

    def test_passes_kept_from_two_builds_each_name_their_own_in_report_md(self):
        old = {"ticket": "PROJ-1", "ac": "AC-1", "route": "/form"}
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][1], {**old, "id": "TC-7"}, {**old, "id": "TC-8"}]}
        kept = [{"id": "TC-7", "status": "PASS", "build": "1.40"}, {"id": "TC-8", "status": "PASS", "build": "1.41"}]
        d, r = self.render_run([("form", {**RUN1, "cases": [{"id": "TC-2", "status": "PASS"}, *kept]})], plan=plan)
        self.assertIn("| TC-7 (AC-1) | ✅ Passed (build 1.40) |  |  |", r)
        self.assertIn("| TC-8 (AC-1) | ✅ Passed (build 1.41) |  |  |", r)
        self.assertIn(
            "- TC-7 passed on build 1.40 and was not re-run on this build.\n"
            "- TC-8 passed on build 1.41 and was not re-run on this build.\n",
            section(r, "Not checked"),
        )
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: PASS** ✅\n"), draft)
        self.assertIn("\n- ⚠️ AC-1 Saves 0-130\n- ✅ AC-2 Rejects 131\n", draft)
        self.assertIn("\n- ✅ TC-2 Reject 131\n- ✅ TC-7\n- ✅ TC-8\n", draft)

    def test_a_case_under_two_acs_is_listed_once(self):
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "ac": "AC-1, AC-2"}]}
        d, _ = self.render_run([("form", RUN1)], plan=plan)
        draft = (d / "JIRA.md").read_text()
        self.assertIn("\n- ✅ AC-1 Saves 0-130\n- ✅ AC-2 Rejects 131\n", draft)
        self.assertEqual(draft.count(" TC-2 "), 1, draft)
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        d, _ = self.render_run([("form", failed)], plan=plan)
        draft = (d / "JIRA.md").read_text()
        self.assertEqual(re.findall(r"(?m)^- ❌ TC-2 .*", draft), ["- ❌ TC-2 Reject 131"])
        self.assertIn("\n- ❌ AC-1 Saves 0-130\n- ❌ AC-2 Rejects 131\n", draft)

    def test_a_failed_case_of_no_plan_ticket_blocks_the_ticket(self):
        """Found by audit: its failure was a note under Not checked, and the Jira comment said PASS. PROJ-2 is no
        ticket of this plan: the case is no ticket's, so the ticket can't be PASSED while it fails."""
        stray = {**PLAN1["cases"][0], "id": "TC-3", "ticket": "PROJ-1, PROJ-2", "ac": "AC-1", "title": "Both"}
        plan = {**PLAN1, "questions": [], "cases": PLAN1["cases"] + [stray]}
        ran = RUN1["cases"] + [{"id": "TC-3", "status": "FAIL", "actual": "boom"}]
        d, r = self.render_run([("form", {**RUN1, "cases": ran})], plan=plan)
        self.assertIn("TC-3 failed and names no plan ticket (PROJ-1, PROJ-2)", self.handoff(d))
        self.assertTrue(r.split("\n\n")[1].startswith("**BLOCKED** · "), r)
        self.assertIn(
            'Fix TC-3\'s ticket in the test plan: "PROJ-1, PROJ-2" names no ticket of this plan.\n',
            section(r, "What to do next"),
        )
        self.assertIn("- TC-3 failed but names no ticket of the plan, so no ticket can pass until it does.\n", r)
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertNotIn("PASS", draft.splitlines()[0])
        self.assertNotIn("TC-3", draft)  # no case of this ticket's

    def test_a_case_shared_by_two_tickets_fails_each_or_blocks_each_when_misspelt(self):
        """Found by audit: TC-3 naming `PROJ-1, PROJ-2` (or a misspelt `PROJ1`) failed with a CONFIRMED CRITICAL bug,
        and both tickets read PASSED, their Jira comments PASS with no failed case and no defect."""
        acs = [{"id": "AC-1", "text": "Works"}]
        bug = {"route": "/a", "title": "Crash", "severity": "CRITICAL", "classification": "CONFIRMED"}
        run = {
            **RUN1,
            "target": "/a",
            "build": "1.0",
            "cases": [
                {"id": "TC-1", "status": "PASS", "actual": "Saved"},
                {"id": "TC-2", "status": "PASS", "actual": "Saved"},
                {"id": "TC-3", "status": "FAIL", "bug": "BUG-1", "actual": "Crashed"},
            ],
            "bugs": [{**bug, "draft_path": "bugs/BUG-1.md"}],
        }
        for tk in ("PROJ-1, PROJ-2", "PROJ1"):
            with self.subTest(ticket=tk):
                plan = {
                    **PLAN1,
                    "questions": [],
                    "tickets": [{"key": "PROJ-1", "acs": acs}, {"key": "PROJ-2", "acs": acs}],
                    "cases": [
                        {**PLAN1["cases"][0], "id": f"TC-{n}", "ticket": t, "ac": "AC-1", "route": "/a"}
                        for n, t in ((1, "PROJ-1"), (2, "PROJ-2"), (3, tk))
                    ],
                }
                d, r = self.render_run([("a", run)], plan=plan)
                todo = section(r, "What to do next")
                drafts = [(d / f"JIRA-{k}.md").read_text() for k in ("PROJ-1", "PROJ-2")]
                if tk == "PROJ1":
                    self.assertTrue(r.split("\n\n")[1].startswith("**BLOCKED** · "), r)
                    self.assertIn('Fix TC-3\'s ticket in the test plan: "PROJ1" names no ticket of this plan.', todo)
                    for draft in drafts:
                        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
                        self.assertIn("- New finding: BUG-1 (CRITICAL) Crash", draft)  # found on its page
                    continue
                self.assertTrue(r.split("\n\n")[1].startswith("**FAILED** · "), r)
                self.assertIn("Fix BUG-1 (Crash), then retest TC-3.", todo)
                self.assertIn("**FAILED** · 1 of 2 tests passed", section(r, "Tests: PROJ-2"))  # TC-3 counted
                self.assertIn("Shared with PROJ-1, and listed there: TC-3.", section(r, "Tests: PROJ-2"))
                for draft in drafts:
                    self.assertTrue(draft.startswith("**QA Status: FAIL** ❌\n"), draft)
                    self.assertIn("\n- ❌ TC-3 ", draft)
                    self.assertIn("\n- ❌ AC-1 Works", draft)
                    self.assertIn("- New finding: BUG-1 (CRITICAL) Crash", draft)

    def test_a_case_of_no_ac_is_in_test_cases_results(self):
        more = [
            {**PLAN1["cases"][0], "id": i, "ac": "", "title": t} for i, t in (("TC-3", "Tab order"), ("TC-4", "Paste"))
        ]
        ran = [
            {"id": "TC-3", "status": "PASS", "checks": ["Pressed Tab across all fields in the speed form"]},
            {"id": "TC-4", "status": "BLOCKED", "notes": "No clipboard"},
        ]
        plan = {**PLAN1, "questions": [], "cases": PLAN1["cases"] + more}
        d, _ = self.render_run([("form", {**RUN1, "cases": RUN1["cases"] + ran})], plan=plan)
        draft = (d / "JIRA.md").read_text()
        self.assertIn(
            "\n- ✅ TC-3 Tab order\n  - Pressed Tab across all fields in the speed form\n- ⚠️ TC-4 Paste\n", draft
        )


NO_FIX = {**PLAN1_ANSWERED, "tickets": [{**PLAN1["tickets"][0], "fixed_note": ""}]}  # nothing for the notes


# a Defect fix (GLOSSARY): a Jira Bug, its original repro marked, and a regression case beside it
DEFECT = {
    **NO_FIX,
    "tickets": [
        {
            **NO_FIX["tickets"][0],
            "summary": "Speed accepts 131",
            "issue_type": "Bug",
            "acs": [{"id": "AC-1", "text": "Rejects 131 with an error"}],
        }
    ],
    "cases": [
        {**PLAN1["cases"][1], "id": "TC-1", "ac": "AC-1", "title": "Reported repro: save 131",
         "category": "original-defect", "steps": ["Open /form", "Type 131 in Speed", "Click Save"]},
        {**PLAN1["cases"][0], "id": "TC-2", "ac": "AC-1", "title": "Save 130 still works", "category": "regression"},
    ],
}  # fmt: skip
STILL = {"route": "/form", "title": "Speed still accepts 131", "symptom": "131 saved", "severity": "HIGH"}
STILL.update(classification="CONFIRMED", draft_path="bugs/BUG-1.md")
PASS1 = {"id": "TC-1", "status": "PASS", "actual": "Error shown: max 130"}
PASS2 = {"id": "TC-2", "status": "PASS", "actual": "Saved"}


FICTIONAL_RELEASES = [
    {
        "label": "Product Alpha",
        "tag": "v2.4.0",
        "url": "https://releases.example.test/product-alpha/releases/tag/v2.4.0",
    },
    {
        "label": "Product Beta",
        "tag": "beta_2026.12.1",
        "url": "https://releases.example.test/product-beta/releases/tag/beta_2026.12.1",
    },
]


class JiraTemplate(Rendering):
    """JIRA.md five-section layout:
    1. QA Status
    2. Build (latest releases)
    3. Acceptance Criteria
    4. Test Cases / Results
    5. Defects (omitted when none)."""

    def comment(self, runs, plan=NO_FIX, files=None, releases=None, cfg=None):
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=runs)
        for name, data in (files or {}).items():
            (d / name).write_bytes(data) if isinstance(data, bytes) else (d / name).write_text(data)
        self.config(releaseTemplates=[], **(cfg or {}))
        report.write_report(d, releases=releases)
        import report_invariants  # imports support: here, not at the top

        self.assertEqual(report_invariants.written(d), [])
        return (d / "JIRA.md").read_text()

    def test_pass_renders_four_sections_in_order_and_omits_defects(self):
        run = {
            **RUN1,
            "cases": [
                {
                    "id": "TC-1",
                    "status": "PASS",
                    "actual": "Saved",
                    "checks": [
                        "Opened the speed limit form for the active zone",
                        "Entered boundary value 130 and clicked Save",
                        "Reloaded the page to verify the saved speed limit",
                    ],
                },
                {
                    "id": "TC-2",
                    "status": "PASS",
                    "actual": "Error shown",
                    "checks": [
                        "Entered out-of-range boundary value 131 and clicked Save",
                        "Reloaded the page to confirm the prior limit remained unchanged",
                    ],
                },
            ],
        }
        got = self.comment([("form", run)], releases=FICTIONAL_RELEASES)
        self.assertEqual(
            got,
            "**QA Status: PASS** ✅\n"
            "Tested 2 of 2 ticket ACs\n\n"
            "**Build (latest releases)**\n\n"
            "- Product Alpha: [v2.4.0](https://releases.example.test/product-alpha/releases/tag/v2.4.0)\n"
            "- Product Beta: [beta_2026.12.1](https://releases.example.test/product-beta/releases/tag/beta_2026.12.1)\n\n"
            "**Acceptance Criteria**\n\n"
            "- ✅ AC-1 Saves 0-130\n"
            "- ✅ AC-2 Rejects 131\n\n"
            "**Test Cases / Results**\n\n"
            "- ✅ TC-1 Save 130\n"
            "  - Opened the speed limit form for the active zone\n"
            "  - Entered boundary value 130 and clicked Save\n"
            "  - Reloaded the page to verify the saved speed limit\n"
            "- ✅ TC-2 Reject 131\n"
            "  - Entered out-of-range boundary value 131 and clicked Save\n"
            "  - Reloaded the page to confirm the prior limit remained unchanged\n",
        )
        self.assertNotIn("**Defects**", got)
        self.assertNotIn("— Met", got)
        self.assertNotIn("1.42", got)  # tested build stays in REPORT.md

    def test_fail_renders_all_five_sections_in_order_with_confirmed_defects(self):
        failed = {
            "id": "TC-1",
            "status": "FAIL",
            "actual": "131 saved, no error",
            "bug": "BUG-1",
            "checks": [
                "Opened the speed limit form and entered 131",
                "Submitted the form and reloaded to check persistence",
            ],
        }
        h = core.bug_hash("/form", "131 saved")
        files = {"bugs/BUG-1.md": good_draft(h)}
        got = self.comment([("form", {**RUN1, "cases": [failed, PASS2], "bugs": [STILL]})], DEFECT, files)
        self.assertEqual(
            got,
            "**QA Status: FAIL** ❌\n"
            "Tested 1 of 1 ticket ACs\n\n"
            "**Build (latest releases)**\n\n"
            "- Latest releases could not be verified (no release metadata supplied).\n\n"
            "**Acceptance Criteria**\n\n"
            "- ❌ AC-1 Rejects 131 with an error\n\n"
            "**Test Cases / Results**\n\n"
            "- ❌ TC-1 Reported repro: save 131\n"
            "  - Opened the speed limit form and entered 131\n"
            "  - Submitted the form and reloaded to check persistence\n"
            "- ✅ TC-2 Save 130 still works\n\n"
            "**Defects**\n\n"
            "- New finding: BUG-1 (HIGH) Speed accepts 131\n",
        )
        heads = [
            "**QA Status: FAIL** ❌",
            "**Build (latest releases)**",
            "**Acceptance Criteria**",
            "**Test Cases / Results**",
            "**Defects**",
        ]
        self.assertEqual([got.index(x) for x in heads], sorted(got.index(x) for x in heads))

    def test_non_final_blocked_status_preserves_label_and_icon_and_never_claims_unexecuted_steps(self):
        plan = {
            **DEFECT,
            "cases": [
                {
                    **DEFECT["cases"][0],
                    "steps": ["PLAN_STEP_OPEN_FORM", "PLAN_STEP_TYPE_131", "PLAN_STEP_CLICK_SAVE"],
                },
                {
                    **DEFECT["cases"][1],
                    "steps": ["PLAN_STEP_SHOULD_NEVER_APPEAR"],
                    "checks": ["PLAN_INJECTED_CHECK_MUST_BE_IGNORED"],
                },
            ],
        }
        stuck = {
            "id": "TC-1",
            "status": "BLOCKED",
            "notes": "The form would not load: 503 from the server",
            "checks": ["Navigated to the speed limit form"],
        }
        run = {**RUN1, "status": "BLOCKED", "summary": "the form returned 503", "cases": [stuck]}
        got = self.comment([("form", run)], plan)
        self.assertEqual(
            got,
            "**QA Status: BLOCKED** ⚠️\n"
            "Tested 0 of 1 ticket ACs\n\n"
            "**Build (latest releases)**\n\n"
            "- Latest releases could not be verified (no release metadata supplied).\n\n"
            "**Acceptance Criteria**\n\n"
            "- ⚠️ AC-1 Rejects 131 with an error\n\n"
            "**Test Cases / Results**\n\n"
            "- ⚠️ TC-1 Reported repro: save 131\n"
            "  - Navigated to the speed limit form\n"
            "- ⏭️ TC-2 Save 130 still works\n",
        )
        for never in (
            "PLAN_STEP_OPEN_FORM",
            "PLAN_STEP_TYPE_131",
            "PLAN_STEP_CLICK_SAVE",
            "PLAN_STEP_SHOULD_NEVER_APPEAR",
            "PLAN_INJECTED_CHECK_MUST_BE_IGNORED",
        ):
            self.assertNotIn(never, got)

    def test_release_metadata_inputs_unverified_entries_and_no_fallback_to_tested_build(self):
        # 1. Mixed verified + unverified (with and without index_url) via .data/releases.json
        mixed = {
            "index_url": "https://releases.example.test/all",
            "releases": [
                {
                    "label": "Product Alpha",
                    "tag": "v2.4.0",
                    "url": "https://releases.example.test/alpha/v2.4.0",
                },
                {
                    "label": "Product Beta",
                    "verified": False,
                    "index_url": "https://releases.example.test/beta",
                },
                {
                    "label": "Product Gamma",
                    "status": "unverified",
                },
                {
                    "label": "Product Delta",
                    "tag": "v9.9.9",  # missing URL -> unverified, never guessed
                },
            ],
        }
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
        self.config(releaseTemplates=TEMPLATES)
        run_folder.releases(d).write_text(json.dumps(mixed))
        report.write_report(d)
        jira_md = (d / "JIRA.md").read_text()
        report_md = (d / "REPORT.md").read_text()
        self.assertIn(
            "**Build (latest releases)**\n\n"
            "- Product Alpha: [v2.4.0](https://releases.example.test/alpha/v2.4.0)\n"
            "- Product Beta: could not be verified ([release index](https://releases.example.test/beta))\n"
            "- Product Gamma: could not be verified ([release index](https://releases.example.test/all))\n"
            "- Product Delta: could not be verified ([release index](https://releases.example.test/all))\n",
            jira_md,
        )
        self.assertNotIn("v9.9.9", jira_md)
        self.assertNotIn("1.42", jira_md)
        self.assertNotIn("Release-A-3.5.0", jira_md)
        self.assertIn("Build 1.42 (Release-A-3.5.0, Release-B-3.5.0)", report_md)  # REPORT.md keeps tested build

        # 2. Missing metadata with only top-level release index
        only_index = {"index_url": "https://releases.example.test/releases"}
        got_idx = self.comment([("form", RUN1)], releases=only_index)
        self.assertIn(
            "- Latest releases could not be verified ([release index](https://releases.example.test/releases)).\n",
            got_idx,
        )

        # 3. Unverified single item without any index URL
        got_no_idx = self.comment([("form", RUN1)], releases=[{"label": "Product Omega", "verified": False}])
        self.assertIn("- Product Omega: could not be verified\n", got_no_idx)
        self.assertNotIn("release index", got_no_idx)

        # 4. Unsafe URLs (javascript:, credentials, spaces) are rejected -> unverified
        got_unsafe = self.comment(
            [("form", RUN1)],
            releases=[
                {"label": "Bad Link", "tag": "v1.0.0", "url": "javascript:alert(1)"},
                {"label": "Cred Link", "tag": "v1.0.1", "url": "https://user:pass@releases.example.test/v1.0.1"},
            ],
        )
        self.assertIn("- Bad Link: could not be verified\n- Cred Link: could not be verified\n", got_unsafe)
        self.assertNotIn("javascript:", got_unsafe)
        self.assertNotIn("user:pass", got_unsafe)

        # 5. CLI `--releases <file>` overrides .data/releases.json and validates bad paths
        rel_file = self.t / "releases-input.json"
        rel_file.write_text(json.dumps(FICTIONAL_RELEASES))
        code, out, err = cli("report", str(d), "--releases", str(rel_file), "--handoff")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"--key PROJ-1 --body-file {d.resolve() / 'JIRA.md'}", out)
        self.assertIn(
            "- Product Alpha: [v2.4.0](https://releases.example.test/product-alpha/releases/tag/v2.4.0)\n",
            (d / "JIRA.md").read_text(),
        )
        self.assertEqual(cli("report", str(d), "--releases", str(self.t / "missing.json"))[0], 2)
        sym = self.t / "rel-link.json"
        sym.symlink_to(rel_file)
        self.assertEqual(cli("report", str(d), "--releases", str(sym))[0], 2)

        # 6. Multi-ticket per-ticket release map
        per_ticket = {
            "PROJ-1": [{"label": "Web App", "tag": "web-3.1.0", "url": "https://releases.example.test/web/3.1.0"}],
            "PROJ-2": [{"label": "List API", "tag": "api-1.8.0", "url": "https://releases.example.test/api/1.8.0"}],
        }
        d_multi = self.rundir("2026-11-23-multi", plan=PLAN, runs=[("form", RUN_FORM)])
        report.write_report(d_multi, releases=per_ticket)
        self.assertIn(
            "- Web App: [web-3.1.0](https://releases.example.test/web/3.1.0)\n",
            (d_multi / "JIRA-PROJ-1.md").read_text(),
        )
        self.assertIn(
            "- List API: [api-1.8.0](https://releases.example.test/api/1.8.0)\n",
            (d_multi / "JIRA-PROJ-2.md").read_text(),
        )

    def test_case_bullets_omit_fixtures_incidental_dates_and_outcomes_and_cap_at_four(self):
        run = {
            **RUN1,
            "cases": [
                {
                    "id": "TC-1",
                    "status": "PASS",
                    "actual": "Saved",
                    "checks": [
                        "PASS: Created zone qa-sdet-zone-1 on 2026-11-23 using fixture_alpha_01",
                        "Uploaded references/upload-fixtures/sample.png and compared date column sorting on Nov 23, 2026",
                        "Entered boundary values 0 and 130, clicked Save, and reloaded — Passed",
                        "Cleaned up qa-sdet-zone-1 after reload (2026-11-23T14:30:00Z)",
                        "Fifth check beyond the four-bullet cap",
                        "Expected 200, got 200",
                        "Saved",
                    ],
                },
                {
                    "id": "TC-2",
                    "status": "PASS",
                    # Fallback when explicit checks are omitted: extracts action clauses from recorded actual, drops outcomes
                    "actual": "Opened /form and entered 131; clicked Save and reloaded; Error shown",
                },
            ],
        }
        got = self.comment([("form", run)])
        tc_section = got.split("**Test Cases / Results**\n\n", 1)[1]
        self.assertIn(
            "- ✅ TC-1 Save 130\n"
            "  - Created zone using test data\n"
            "  - Uploaded a sample file and compared date column sorting\n"
            "  - Entered boundary values 0 and 130, clicked Save, and reloaded\n"
            "  - Cleaned up the temporary test record after reload\n",
            tc_section,
        )
        self.assertIn(
            "- ✅ TC-2 Reject 131\n  - Opened /form and entered 131\n  - Clicked Save and reloaded\n",
            tc_section,
        )
        for omitted in (
            "qa-sdet-zone-1",
            "fixture_alpha_01",
            "upload-fixtures",
            "2026-11-23",
            "Nov 23, 2026",
            "Fifth check",
            "Expected 200",
            "— Passed",
            "Error shown",
        ):
            self.assertNotIn(omitted, tc_section)

    def test_qa_mem_case_check_flag_records_checks_and_refuses_not_run(self):
        self.config(qaBaseUrl="https://qa.example", allowedHosts=["qa.example"], browser="chrome")
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED)
        code, out, err = cli("dispatch", str(d), "--route", "/form", "--mode", "ticket")
        self.assertEqual((code, err), (0, ""))
        slug = json.loads(out)["slug"]
        code, _, err = cli(
            "case",
            str(d),
            "--slug",
            slug,
            "TC-1",
            "PASS",
            "--note",
            "Saved",
            "--check",
            "Opened speed form and entered 130",
            "--check",
            "Saved and reloaded to confirm value persisted",
        )
        self.assertEqual((code, err), (0, ""))
        # NOT_RUN with --check is refused so unexecuted cases cannot claim execution steps
        bad_code, _, bad_err = cli(
            "case", str(d), "--slug", slug, "TC-2", "NOT_RUN", "--note", "Skipped", "--check", "Never ran this"
        )
        self.assertEqual(bad_code, 2)
        self.assertIn("NOT_RUN", bad_err)
        self.assertEqual(cli("case", str(d), "--slug", slug, "TC-2", "PASS", "--note", "Error shown")[0], 0)
        # qa-mem record also refuses checks on NOT_RUN and accepts checks on executed cases
        bad_rec = cli(
            "record",
            str(d),
            "--slug",
            slug,
            json.dumps({"cases": [{"id": "TC-2", "status": "NOT_RUN", "notes": "skipped", "checks": ["Not run"]}]}),
        )
        self.assertEqual(bad_rec[0], 2)
        self.assertIn("NOT_RUN", bad_rec[2])
        self.assertEqual(
            cli(
                "record",
                str(d),
                "--slug",
                slug,
                json.dumps(
                    {
                        "build": "1.42",
                        "cases": [
                            {
                                "id": "TC-2",
                                "status": "PASS",
                                "actual": "Error shown",
                                "checks": ["Submitted boundary value 131 and inspected validation error"],
                            }
                        ],
                    }
                ),
            )[0],
            0,
        )
        rf = run_folder.run_file(d, slug)
        rf.write_text(json.dumps({**json.loads(rf.read_text()), "status": "COMPLETED"}))
        report.write_report(d)
        jira_md = (d / "JIRA.md").read_text()
        self.assertIn(
            "- ✅ TC-1 Save 130\n"
            "  - Opened speed form and entered 130\n"
            "  - Saved and reloaded to confirm value persisted\n"
            "- ✅ TC-2 Reject 131\n"
            "  - Submitted boundary value 131 and inspected validation error\n",
            jira_md,
        )

    def test_each_verdict_maps_to_one_qa_status(self):
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        asked = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "QUESTION", "notes": "Order?"}]}
        open_q = {**NO_FIX, "questions": PLAN1["questions"]}
        drifted = {**NO_FIX, "tickets": [{**NO_FIX["tickets"][0], "drift": "AC-2 reworded"}]}
        text_acs = {**NO_FIX, "tickets": [{**NO_FIX["tickets"][0], "acs": ["Saves 0-130", "Rejects 131"]}]}
        minor = {"route": "/form", "title": "Label clipped", "severity": "LOW", "classification": "CONFIRMED"}
        for runs, plan, status in (
            ([("form", failed)], NO_FIX, "**QA Status: FAIL** ❌"),
            ([("form", asked)], NO_FIX, "**QA Status: BLOCKED** ⚠️"),
            ([("form", RUN1)], open_q, "**QA Status: BLOCKED** ⚠️"),
            ([("form", RUN1)], drifted, "**QA Status: BLOCKED** ⚠️"),
            ([("form", RUN1)], text_acs, "**QA Status: BLOCKED** ⚠️"),
            ([("form", {**RUN1, "bugs": [minor]})], NO_FIX, "**QA Status: PASS** ✅"),
        ):
            with self.subTest(status=status, plan_keys=list(plan)):
                draft = self.comment(runs, plan)
                self.assertTrue(draft.startswith(f"{status}\n"), draft)
        draft = self.comment([("form", {**RUN1, "cases": []})], {**NO_FIX, "cases": []})
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn("\n- ⏭️ AC-1 Saves 0-130\n- ⏭️ AC-2 Rejects 131\n", draft)
        self.assertNotIn("**Test Cases / Results**", draft)

    def test_cases_are_listed_once_in_id_order_as_the_plan_numbers_them(self):
        tenth = {**PLAN1["cases"][0], "id": "TC-10", "title": "Save 10"}
        plan = {**NO_FIX, "cases": [tenth, *PLAN1["cases"]]}
        ran = [{"id": "TC-10", "status": "FAIL"}, {"id": "TC-2", "status": "BLOCKED"}, {"id": "TC-1", "status": "PASS"}]
        draft = self.comment([("form", {**RUN1, "cases": ran})], plan)
        self.assertIn(
            "\n\n**Test Cases / Results**\n\n- ✅ TC-1 Save 130\n- ⚠️ TC-2 Reject 131\n- ❌ TC-10 Save 10\n",
            draft,
        )

    def test_the_build_line(self):
        rel = ["Release-A-3.5.0", "Release-B-3.5.0"]
        for builds, names, want in (
            (["2.4.1"], [], "2.4.1"),
            (["1.43.0+2.7.1"], [], "1.43.0+2.7.1"),  # two services' buildSource
            (["1.42 (manual)"], [], "1.42 (manual)"),  # qa-mem stale
            (["1.42", "1.43"], [], "1.42, 1.43"),
            (["1.42", "unknown"], [], "1.42 (plus an unknown build)"),
            (["unknown"], [], "Unknown"),
            ([], [], "Unknown"),
            (["1.42"], rel, "1.42 (Release-A-3.5.0, Release-B-3.5.0)"),
        ):
            with self.subTest(builds=builds, names=names):
                self.assertEqual(report_blocks.build_said(builds, names), want)
        d = self.rundir("2026-11-23-PROJ-1", plan=NO_FIX, runs=[("form", {**RUN1, "build": "1.43.0+2.7.1"})])
        report.write_report(d)
        self.assertIn("Build 1.43.0+2.7.1", (d / "REPORT.md").read_text())
        self.assertNotIn("1.43.0+2.7.1", (d / "JIRA.md").read_text())

    def test_an_ac_no_case_covers_renders_with_skip_icon_and_no_verdict_suffix(self):
        acs = [*PLAN1["tickets"][0]["acs"], {"id": "AC-3", "text": "Shows units"}]
        plan = {**NO_FIX, "tickets": [{**NO_FIX["tickets"][0], "acs": acs}]}
        draft = self.comment([("form", RUN1)], plan)
        self.assertIn("\n- ✅ AC-2 Rejects 131\n- ⏭️ AC-3 Shows units\n", draft)
        self.assertNotIn("Not verified", draft)

    def test_a_known_issue_is_a_key_of_a_project_memory_the_plan_or_the_config_knows(self):
        """#231: HTTP-500, UTF-8, the plan's AC-2 and TC-1, and a key of a project nobody knows were listed as Known
        issues; a key of memory's, the plan's or the config's project still is one."""
        con = core.connect()
        try:
            ingest.ingest(
                con, {**RUN1, "run_id": "earlier", "bugs": [{"route": "/form", "title": "x", "symptom": "x"}]}
            )
            con.execute("UPDATE bugs SET status='FILED', jira_key='MEM-9' WHERE hash=?", (core.bug_hash("/form", "x"),))
            con.commit()
        finally:
            con.close()
        said = "BUG-1 (server answers HTTP-500, body not UTF-8), AC-2, TC-1, TC-40, OPS-3, MEM-4, PROJ-55, KB-7"
        run = {**RUN_FORM, "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": said}]}
        plan = {**NO_FIX, "known_bugs": [{"key": "KB-1", "summary": "Export times out"}]}
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        self.config(jiraKeyPrefix="TC")
        report.write_report(d)
        defects = (d / "JIRA.md").read_text().split("**Defects**\n\n", 1)[1]
        self.assertEqual(
            defects,
            "- New finding: BUG-1 (HIGH) Speed accepts 131\n- Known issue: KB-7\n- Known issue: MEM-4\n"
            "- Known issue: PROJ-55\n- Known issue: TC-40\n",
        )
        cell = re.search(r"131 saved\. \(([^)]*)\)", (d / "REPORT.md").read_text()).group(1)
        self.assertNotRegex(cell, r"HTTP|UTF|AC-2")  # REPORT.md lists the case's bugs alike

    def test_defects_distinguish_known_issues_from_new_findings_and_link_jira_keys(self):
        con = core.connect()
        try:
            ingest.ingest(
                con,
                {
                    **RUN1,
                    "run_id": "earlier",
                    "bugs": [{"route": "/form", "title": "Old crash", "symptom": "old crash"}],
                },
            )
            h_known = core.bug_hash("/form", "old crash")
            con.execute("UPDATE bugs SET status='FILED', jira_key='PROJ-55' WHERE hash=?", (h_known,))
            con.commit()
        finally:
            con.close()
        plan = {
            **NO_FIX,
            "known_bugs": [{"key": "PROJ-99", "summary": "Export times out on large zones"}],
        }
        bugs = [
            {
                "route": "/form",
                "title": "Old crash",
                "symptom": "old crash",
                "hash": h_known,
                "severity": "HIGH",
                "classification": "CONFIRMED",
                "draft_path": "bugs/BUG-1.md",
            },
            {
                "route": "/form",
                "title": "Duplicate form bug",
                "symptom": "dup form",
                "severity": "MEDIUM",
                "classification": "CONFIRMED",
                "draft_path": "bugs/BUG-2.md",
            },
            {
                "route": "/form",
                "title": "Brand new defect",
                "symptom": "new defect",
                "severity": "HIGH",
                "classification": "CONFIRMED",
                "draft_path": "bugs/BUG-3.md",
            },
            {
                "route": "/form",
                "title": "Unconfirmed glitch",
                "symptom": "glitch",
                "severity": "LOW",
                "classification": "SUSPECTED",
                "draft_path": "bugs/BUG-4.md",
            },
        ]
        run = {
            **RUN1,
            "cases": [
                {"id": "TC-1", "status": "PASS"},
                {"id": "TC-2", "status": "FAIL", "bug": "PROJ-99"},
            ],
            "bugs": bugs,
        }
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", run)])
        for n, b in enumerate(bugs, 1):
            (d / f"bugs/BUG-{n}.md").write_text(f"# {b['title']}\n")
        jira_dups.save_dups_v2(
            d,
            {
                "BUG-2": jira_dups.DupSearchResult(
                    status="complete",
                    assessment=jira_dups.DupAssessment(
                        verdict="confirmed_duplicate", match="PROJ-77", reason="same root cause"
                    ),
                )
            },
        )
        self.config(jiraBaseUrl="https://jira.example.test")
        report.write_report(d)
        draft = (d / "JIRA.md").read_text()
        self.assertIn(
            "**Defects**\n\n"
            "- Known issue: [PROJ-55](https://jira.example.test/browse/PROJ-55) (HIGH) Old crash\n"
            "- Known issue: [PROJ-77](https://jira.example.test/browse/PROJ-77) (MEDIUM) Duplicate form bug\n"
            "- New finding: BUG-3 (HIGH) Brand new defect\n"
            "- Known issue: [PROJ-99](https://jira.example.test/browse/PROJ-99) — Export times out on large zones\n",
            draft,
        )
        self.assertNotIn("Unconfirmed glitch", draft)

        # Without jiraBaseUrl: keys render plainly, never broken links
        self.config()
        report.write_report(d)
        plain = (d / "JIRA.md").read_text()
        self.assertIn("- Known issue: PROJ-55 (HIGH) Old crash\n", plain)
        self.assertIn("- Known issue: PROJ-77 (MEDIUM) Duplicate form bug\n", plain)
        self.assertIn("- Known issue: PROJ-99 — Export times out on large zones\n", plain)

    def test_text_from_a_ticket_or_a_page_is_escaped_for_jira_cloud(self):
        for raw, want in (
            ("Check foo_bar * 2", r"Check foo\_bar \* 2"),
            (
                "Saw [link](https://qa.example.com) and `err`\nnext",
                r"Saw [link]\(https://qa.example.com) and \`err\` next",
            ),
            ("a\\b ~x~", r"a\\b \~x\~"),
            ("Plain sentence, 1.43.0+2.7.1 (ok) - fine.", "Plain sentence, 1.43.0+2.7.1 (ok) - fine."),  # untouched
            ("<b>x</b> & y", "<b>x</b> & y"),  # no HTML entities: they'd paste literally
            (None, ""),
            (True, ""),
            (0, "0"),
        ):
            with self.subTest(raw):
                self.assertEqual(md.jira_text(raw), want)
        plan = {**NO_FIX, "cases": [{**PLAN1["cases"][0], "title": "Check foo_bar * 2"}, PLAN1["cases"][1]]}
        bug = {"route": "/form", "title": "Saves *all*", "severity": "LOW", "classification": "CONFIRMED"}
        cases = [
            {
                "id": "TC-1",
                "status": "FAIL",
                "checks": ["Opened [link](https://qa.example.com)\nand typed `err`"],
            }
        ]
        draft = self.comment([("form", {**RUN1, "cases": cases + RUN1["cases"][1:], "bugs": [bug]})], plan)
        self.assertIn("\n- ❌ TC-1 Check foo\\_bar \\* 2\n", draft)
        self.assertIn(r"  - Opened [link]\(https://qa.example.com) and typed \`err\`" "\n", draft)
        self.assertIn(r"- New finding: (LOW) Saves \*all\*" "\n", draft)


class JiraBundles(Rendering):
    """A Jira comment for every verdict and the command to post it; filed bugs get a comment, not a new bug."""

    def test_a_fail_gets_a_failed_comment_and_a_printed_command(self):
        run = {
            **RUN1,
            "cases": [
                {"id": "TC-1", "status": "PASS"},
                {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"},
            ],
            "bugs": [
                {
                    "route": "/form",
                    "title": "Speed accepts 131",
                    "symptom": "131 saved",
                    "severity": "HIGH",
                    "classification": "CONFIRMED",
                    "draft_path": "bugs/BUG-1.md",
                }
            ],
        }
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        txt = (d / "JIRA.md").read_text()
        self.assertTrue(txt.startswith("**QA Status: FAIL** ❌\n"), txt)
        self.assertIn("\n- ❌ TC-2 Reject 131\n", txt)
        self.assertIn("\n**Defects**\n\n- New finding: BUG-1 (HIGH) Speed accepts 131\n", txt)
        self.assertNotIn("bugs/", txt)  # by REPORT.md's id, never its draft's path
        self.assertIn(
            f"\n\n```sh\nacli jira workitem comment create --key PROJ-1 --body-file {d / 'JIRA.md'}\n```\n\n",
            self.handoff(d),
        )
        self.assertNotIn("acli", r)  # never in REPORT.md
        d2, _ = self.render_run([("form", {**RUN1})], plan=PLAN1_ANSWERED)
        self.assertTrue((d2 / "JIRA.md").read_text().startswith("**QA Status: PASS** ✅\n"))

    def test_an_untitled_bug_goes_by_its_id_or_as_untitled(self):
        """A bug whose draft has no title and whose run file gives none has no name: each output says so its own way,
        and none prints its id twice."""
        bug = {"route": "/form", "severity": "HIGH", "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "bugs": [bug]})])
        (d / "bugs/BUG-1.md").write_text("no title line\n\n## Steps\n1. Open https://qa.example/form\n")
        report.write_report(d)
        rep, r = (d / "REPORT.md").read_text(), self.handoff(d)
        self.assertIn("\n### BUG-1 untitled · HIGH\n", rep)
        self.assertIn("1. Fix BUG-1.\n", section(rep, "What to do next"))
        self.assertIn(
            "\n**Defects**\n\n- New finding: BUG-1 (HIGH) untitled\n",
            (d / "JIRA.md").read_text(),
        )
        self.assertIn("1. File the bug: [BUG-1](bugs/BUG-1.md) (HIGH)\n", r)
        self.assertIn("\n### BUG-1 (HIGH, CONFIRMED)\n", r)
        self.assertIn("--summary BUG-1 --description-file", r)

    def test_a_bug_already_filed_gets_a_comment_and_a_new_one_a_link_when_configured(self):
        from qa_sdet import ingest

        con = core.connect()
        ingest.ingest(
            con,
            {
                **RUN1,
                "run_id": "old",
                "bugs": [{"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved"}],
            },
        )
        h = core.bug_hash("/form", "131 saved")
        con.execute("UPDATE bugs SET status='REGRESSED', jira_key='PROJ-55' WHERE hash=?", (h,))
        con.commit()
        con.close()
        bugs = [
            {
                "route": "/form",
                "title": "Speed accepts 131",
                "symptom": "131 saved",
                "hash": h,
                "severity": "HIGH",
                "classification": "CONFIRMED",
                "draft_path": "bugs/BUG-1.md",
            },
            {
                "route": "/form",
                "title": "Name accepts 300 chars",
                "symptom": "300 chars",
                "severity": "LOW",
                "classification": "CONFIRMED",
                "draft_path": "bugs/BUG-2.md",
                "ticket": "PROJ-1",
            },
        ]
        self.config(releaseTemplates=TEMPLATES, jiraBugLinkType="Blocks")
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "bugs": bugs})])
        for i in (1, 2):
            (d / f"bugs/BUG-{i}.md").write_text(f"# t{i}\n")
        run_folder.jira_dups(d).write_text(
            json.dumps({"BUG-2": [{"key": "PROJ-77", "summary": "Name too long saved"}]})
        )
        report.write_report(d)
        r = self.handoff(d)
        # one bug, one name: its draft's title (t1), never its run file's (Speed accepts 131) beside it
        rep = (d / "REPORT.md").read_text()
        self.assertIn("\n### BUG-1 t1 · HIGH\n\nOn /form, in Jira as PROJ-55 (REGRESSED).\n", rep)
        self.assertIn("1. Fix BUG-1 (t1).\n2. Fix BUG-2 (t2).\n", section(rep, "What to do next"))
        self.assertNotIn("Speed accepts 131", rep)
        self.assertNotIn("Name accepts 300 chars", rep)
        self.assertIn("1. Comment on PROJ-55 (already in Jira, REGRESSED): [BUG-1](bugs/BUG-1.md) t1 (HIGH)\n", r)
        self.assertIn("\n### BUG-1 t1 (HIGH, CONFIRMED)\n", r)
        self.assertNotIn("Speed accepts 131", r)
        self.assertIn("--summary t2 --description-file", r)
        self.assertIn(
            "\n**Defects**\n\n"
            "- Known issue: PROJ-55 (HIGH) t1\n"
            "- New finding: BUG-2 (LOW) t2\n",  # the draft's title, as REPORT.md says it
            (d / "JIRA.md").read_text(),
        )
        one, two = r.split("\n## Bugs\n")[1].split("### BUG-2 ")
        self.assertIn(
            "- already in Jira as PROJ-55 (REGRESSED): add this draft there as a comment with the block below.\n", one
        )
        self.assertIn(f"acli jira workitem comment create --key PROJ-55 --body-file {d / 'bugs/BUG-1.md'}", one)
        self.assertNotIn("workitem create --project", one)
        self.assertIn("acli jira workitem link create --out <JIRA-KEY> --in PROJ-1 --type Blocks --yes", two)
        self.assertIn("possible duplicate: PROJ-77 Name too long saved", two)
        self.config(releaseTemplates=TEMPLATES)  # no jiraBugLinkType: no link command
        report.write_report(d)
        self.assertNotIn("link create", self.handoff(d))

    def test_a_draft_filed_from_this_report_asks_for_no_comment_until_a_later_run_sees_it_again(self):
        """Found in an audit: after the filing block's `qa-mem bug-status <hash> FILED PROJ-77`, the next `qa-mem
        report` (qa-run --report-only re-renders it on every call) told the user to add the same draft to PROJ-77 as a comment."""
        run = {**RUN_FORM, "bugs": [{**RUN_FORM["bugs"][0], "symptom": "131 saved"}]}
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        self.assertEqual(cli("ingest", str(run_folder.run_file(d, "form")))[0], 0)
        h = core.bug_hash("/form", "131 saved")
        self.assertEqual(cli("bug-status", h, "FILED", "PROJ-77")[0], 0)
        report.write_report(d)
        r = self.handoff(d)
        self.assertNotIn("Comment on PROJ-77", r)
        self.assertNotIn("--key PROJ-77", r)
        self.assertNotIn("workitem create --project", r)  # filed: no second filing either
        self.assertIn("- filed in Jira as PROJ-77 (FILED)", r)
        self.assertIn("- New finding: BUG-1 (HIGH) Speed accepts 131 (PROJ-77)\n", (d / "JIRA.md").read_text())
        again = {**run, "run_id": "ticket-form-2", "build": "1.43"}  # a later run sees it again
        run_folder.run_file(d, "form").write_text(json.dumps(again))
        self.assertEqual(cli("ingest", str(run_folder.run_file(d, "form")))[0], 0)
        report.write_report(d)
        r = self.handoff(d)
        self.assertIn("1. Comment on PROJ-77 (already in Jira, FILED)", r)
        self.assertIn("--key PROJ-77 --body-file", r)

    def test_a_draft_another_run_saw_before_it_was_filed_asks_for_no_comment(self):
        """Found by audit: a draft that a second page sharing its endpoint re-sighted by its hash (or a fixed bug's
        earlier run had seen), filed from this report, was then to be added to its own issue as a comment: a run that
        saw it before it was filed is no later run."""
        bug = {"route": "/form", "title": "Zones empty on 500", "symptom": "zones 500 empty", "severity": "HIGH"}
        bug.update(classification="CONFIRMED", draft_path="bugs/BUG-1.md", endpoint="GET /api/zones")
        h = core.bug_hash("/form", "zones 500 empty")
        seen = {"route": "/list", "title": "Zones empty on 500", "hash": h, "severity": "HIGH"}
        explore = lambda rid, target, bugs: {
            **{"run_id": rid, "mode": "explore", "target": target, "build": "1.42", "status": "COMPLETED"},
            "bugs": bugs,
        }
        runs = [
            ("form", explore("explore-form-1", "/form", [bug])),
            ("list", explore("explore-list-1", "/list", [seen])),
        ]
        d = self.rundir("2026-11-23-explore", plan={"kind": "explore"}, runs=runs)
        (d / "bugs/BUG-1.md").write_text("# Zones empty on 500\n\nbody\n")
        for slug in ("form", "list"):
            self.assertEqual(cli("ingest", str(run_folder.run_file(d, slug)))[0], 0)
        self.assertEqual(cli("bug-status", h, "FILED", "PROJ-80")[0], 0)
        report.write_report(d)
        r = self.handoff(d)
        self.assertNotIn("Comment on PROJ-80", r)
        self.assertNotIn("--key PROJ-80", r)
        self.assertIn("- filed in Jira as PROJ-80 (FILED)", r)
        run_folder.run_file(d, "list").write_text(json.dumps(explore("explore-list-2", "/list", [seen])))  # seen again
        self.assertEqual(cli("ingest", str(run_folder.run_file(d, "list")))[0], 0)
        report.write_report(d)
        self.assertIn("1. Comment on PROJ-80 (already in Jira, FILED)", self.handoff(d))

    def test_dup_check_saves_the_search_hits_for_the_report(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
        hits = json.dumps([{"key": "PROJ-77", "fields": {"summary": "Name too long saved"}}])
        self.assertEqual(cli("dup-check", str(d), "BUG-2", stdin=hits)[0], 0)
        saved = json.loads(run_folder.jira_dups(d).read_text())
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["bugs"]["BUG-2"]["status"], "complete")
        self.assertEqual(
            [(x["key"], x["summary"]) for x in saved["bugs"]["BUG-2"]["items"]],
            [("PROJ-77", "Name too long saved")],
        )
        # found live: the ticket under test is a Bug itself, and its own search hit was the possible duplicate
        own = [{"key": "proj-1", "fields": {"summary": "Speed limit form"}}, *json.loads(hits)]
        code, out, _ = cli("dup-check", str(d), "BUG-3", stdin=json.dumps(own))
        self.assertEqual(code, 0)
        self.assertIn("BUG-3: 1 possible duplicate(s) saved", out)
        self.assertIn("qa-mem report --handoff shows them above its filing command", out)
        saved = json.loads(run_folder.jira_dups(d).read_text())
        self.assertEqual([x["key"] for x in saved["bugs"]["BUG-3"]["items"]], ["PROJ-77"])

        # Soft JSON error envelope on stdin is saved as failed, never clean 0 hits
        soft_err = json.dumps({"errorMessages": ["Field does not exist"]})
        code, out, _ = cli("dup-check", str(d), "BUG-4", stdin=soft_err)
        self.assertEqual(code, 0)
        saved = json.loads(run_folder.jira_dups(d).read_text())
        self.assertEqual(saved["bugs"]["BUG-4"]["status"], "failed")

        # Truncated stdin payload is saved as partial with truncated=True
        trunc = json.dumps({"isLast": False, "issues": [{"key": "PROJ-80", "fields": {"summary": "Truncated hit"}}]})
        code, out, _ = cli("dup-check", str(d), "BUG-5", stdin=trunc)
        self.assertEqual(code, 0)
        saved = json.loads(run_folder.jira_dups(d).read_text())
        self.assertEqual(saved["bugs"]["BUG-5"]["status"], "partial")
        self.assertTrue(saved["bugs"]["BUG-5"]["truncated"])


class DupCheckAll(Rendering):
    """`qa-mem dup-check`: batch `--all` (with `--json`, `--no-report`), single-bug `--search`, `--assess`, and
    standalone `--query`."""

    def setUp(self):
        super().setUp()
        self.config(jiraProject="PROJ", jiraKeyPrefix="PROJ")
        bug = lambda n, cls, title: {
            "route": "/form",
            "title": title,
            "symptom": title,
            "severity": "HIGH",
            "classification": cls,
            "draft_path": f"bugs/BUG-{n}.md",
        }
        bugs = [
            bug(1, "CONFIRMED", "Speed accepts 131 on the zone form"),
            bug(2, "SUSPECTED", "Maybe slow"),
            bug(3, "CONFIRMED", "Zone name over 60 characters saved"),
        ]
        self.d = self.rundir(
            "PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "run_id": "ticket-form-1", "bugs": bugs})]
        )
        for b in bugs:
            (self.d / b["draft_path"]).write_text(f"# {b['title']}\n\n**Route:** /form\n\n## Actual\nValue persists.\n")

    def fake(self, calls, *, resolved=None, extra_open=None):
        from support import done

        def run(argv, **kw):
            calls.append(list(argv))
            if argv[1:4] == ["jira", "workitem", "search"]:
                jql = argv[argv.index("--jql") + 1]
                if "statusCategory = Done" in jql:
                    return done(0, out=json.dumps(resolved or []))
                if extra_open and any(k in jql.lower() for k in extra_open):
                    for k, payload in extra_open.items():
                        if k in jql.lower():
                            return done(0, out=json.dumps(payload))
                if "speed" in jql.lower():
                    hit, key = "Speed over limit saved", "PROJ-70"
                elif "characters" in jql.lower() or "name" in jql.lower():
                    hit, key = "Long names saved", "PROJ-71"
                else:
                    return done(0, out="[]")
                return done(
                    0,
                    out=json.dumps(
                        [
                            {
                                "key": "PROJ-1",
                                "fields": {
                                    "summary": "self",
                                    "status": {"name": "Open", "statusCategory": {"key": "new"}},
                                },
                            },
                            {
                                "key": key,
                                "fields": {
                                    "summary": hit,
                                    "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
                                },
                            },
                        ]
                    ),
                )
            if argv[1:4] == ["jira", "workitem", "view"]:
                key = argv[4]
                if key == "PROJ-42":
                    return done(
                        0,
                        out=json.dumps(
                            {
                                "key": key,
                                "fields": {
                                    "summary": "Previously fixed speed bug",
                                    "description": "Fixed in 1.41",
                                    "status": {"name": "Closed", "statusCategory": {"key": "done"}},
                                    "resolution": {"name": "Fixed"},
                                    "issuetype": {"name": "Bug"},
                                    "priority": {"name": "High"},
                                    "labels": [],
                                    "components": [],
                                    "issuelinks": [],
                                    "updated": "2026-11-20T00:00:00Z",
                                },
                            }
                        ),
                    )
                summary = {
                    "PROJ-70": "Speed over limit saved",
                    "PROJ-71": "Long names saved",
                    "PROJ-88": "Velocity ceiling ignored",
                }.get(key, f"Summary {key}")
                return done(
                    0,
                    out=json.dumps(
                        {
                            "key": key,
                            "fields": {
                                "summary": summary,
                                "description": f"Detailed behavior of {key}",
                                "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
                                "resolution": None,
                                "issuetype": {"name": "Bug"},
                                "priority": {"name": "High"},
                                "labels": ["zones"],
                                "components": [{"name": "forms"}],
                                "issuelinks": [],
                                "updated": "2026-11-28T00:00:00Z",
                            },
                        }
                    ),
                )
            raise AssertionError(f"unexpected call: {argv}")

        return run

    def test_every_confirmed_draft_is_searched_enriched_and_reported_once(self):
        import subprocess

        calls = []
        resolved = [
            {
                "key": "PROJ-42",
                "fields": {
                    "summary": "Previously fixed speed bug",
                    "status": {"name": "Closed", "statusCategory": {"key": "done"}},
                },
            }
        ]
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls, resolved=resolved)),
            mock.patch.object(report, "write_report", wraps=report.write_report) as written,
        ):
            code, out, err = cli("dup-check", str(self.d), "--all")
        self.assertEqual(code, 0, err)
        self.assertEqual(written.call_count, 1)
        search_jqls = [c[c.index("--jql") + 1] for c in calls if c[1:4] == ["jira", "workitem", "search"]]
        self.assertTrue(all("AND key != PROJ-1" in j for j in search_jqls))
        self.assertTrue(any("statusCategory = Done" in j for j in search_jqls))
        saved = json.loads(run_folder.jira_dups(self.d).read_text())
        self.assertEqual(saved["version"], 2)
        self.assertIn("BUG-1", saved["bugs"])
        self.assertIn("BUG-3", saved["bugs"])
        self.assertNotIn("BUG-2", saved["bugs"])  # SUSPECTED is skipped
        bug1_keys = [x["key"] for x in saved["bugs"]["BUG-1"]["items"]]
        self.assertIn("PROJ-70", bug1_keys)
        self.assertIn("PROJ-42", bug1_keys)
        self.assertNotIn("PROJ-1", bug1_keys)
        self.assertIn("BUG-1:", out)
        self.assertIn("PROJ-70", out)
        self.assertNotIn("PROJ-70", (self.d / "REPORT.md").read_text())  # stakeholder report stays clean

    def test_all_with_no_report_saves_dups_without_rendering_report_and_supports_json(self):
        import subprocess

        calls = []
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls)),
            mock.patch.object(report, "write_report", wraps=report.write_report) as written,
        ):
            code, out, err = cli("dup-check", str(self.d), "--all", "--json", "--no-report")
        self.assertEqual(code, 0, err)
        self.assertEqual(written.call_count, 0)
        self.assertFalse((self.d / "REPORT.md").exists())
        parsed = json.loads(out)
        self.assertEqual(parsed["version"], 2)
        self.assertEqual(parsed["bugs"]["BUG-1"]["status"], "complete")
        self.assertTrue(parsed["bugs"]["BUG-1"]["items"][0]["enriched"])
        self.assertTrue(run_folder.jira_dups(self.d).is_file())

    def test_skips_confirmed_draft_already_linked_in_memory(self):
        import subprocess

        # Link BUG-1 in memory DB as already FILED under PROJ-55
        self.assertEqual(cli("ingest", str(run_folder.run_file(self.d, "form")))[0], 0)
        h1 = core.bug_hash("/form", "Speed accepts 131 on the zone form")
        self.assertEqual(cli("bug-status", h1, "FILED", "PROJ-55")[0], 0)
        calls = []
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls)),
        ):
            code, out, err = cli("dup-check", str(self.d), "--all", "--no-report")
        self.assertEqual(code, 0, err)
        saved = json.loads(run_folder.jira_dups(self.d).read_text())
        self.assertNotIn("BUG-1", saved["bugs"])  # already linked in memory
        self.assertIn("BUG-3", saved["bugs"])

    def test_without_acli_persists_skipped_records_and_warns(self):
        with mock.patch("shutil.which", return_value=None):
            code, out, err = cli("dup-check", str(self.d), "--all", "--no-report")
        self.assertEqual(code, 0, err)
        self.assertIn("not checked against Jira", out)
        saved = json.loads(run_folder.jira_dups(self.d).read_text())
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["bugs"]["BUG-1"]["status"], "skipped")
        self.assertEqual(saved["bugs"]["BUG-1"]["skip_reason"], "no_acli")

    def test_single_bug_search_expansion_and_assess_persist(self):
        import subprocess

        calls = []
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls)),
        ):
            self.assertEqual(cli("dup-check", str(self.d), "--all", "--no-report")[0], 0)

        extra = {
            "velocity": [
                {
                    "key": "PROJ-88",
                    "fields": {
                        "summary": "Velocity ceiling ignored",
                        "status": {"name": "Open", "statusCategory": {"key": "new"}},
                    },
                }
            ]
        }
        calls.clear()
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls, extra_open=extra)),
        ):
            code, out, err = cli("dup-check", str(self.d), "BUG-1", "--search", "velocity ceiling", "--json")
        self.assertEqual(code, 0, err)
        merged = json.loads(out)
        self.assertEqual({x["key"] for x in merged["items"]}, {"PROJ-70", "PROJ-88"})

        # Persist assessment
        code, out, err = cli(
            "dup-check",
            str(self.d),
            "BUG-1",
            "--assess",
            "confirmed_duplicate",
            "--match",
            "PROJ-88",
            "--reason",
            "same POST /api/zones ceiling bypass",
        )
        self.assertEqual(code, 0, err)
        saved = json.loads(run_folder.jira_dups(self.d).read_text())
        self.assertEqual(saved["bugs"]["BUG-1"]["assessment"]["verdict"], "confirmed_duplicate")
        self.assertEqual(saved["bugs"]["BUG-1"]["assessment"]["match"], "PROJ-88")

    def test_standalone_query_mode_with_no_enrich(self):
        import subprocess

        calls = []
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls)),
        ):
            code, out, err = cli(
                "dup-check",
                "--query",
                "Speed accepts 131 on zone form",
                "--jira-project",
                "PROJ",
                "--exclude",
                "PROJ-1",
                "--no-enrich",
                "--json",
            )
        self.assertEqual(code, 0, err)
        parsed = json.loads(out)
        self.assertEqual(parsed["status"], "complete")
        self.assertFalse(any(c[1:4] == ["jira", "workitem", "view"] for c in calls))
        self.assertEqual([x["key"] for x in parsed["items"]], ["PROJ-70"])

    def test_usage(self):
        for args in (
            ("--all", "BUG-1"),
            ("--all", "--nope"),
            (),
            ("BUG-1", "--no-report"),  # --no-report without --all
            ("--all", "--assess", "confirmed_duplicate", "--match", "PROJ-1"),
            ("--query", "speed", "--all"),
            ("BUG-1", "--assess", "bogus", "--match", "PROJ-1"),
            ("BUG-1", "--assess", "confirmed_duplicate"),  # missing --match
        ):
            self.assertEqual(cli("dup-check", str(self.d), *args)[0], 2, args)
        self.assertEqual(cli("dup-check", "--query", "speed", "--no-report")[0], 2)

    def test_handoff_renders_all_four_assessments_and_suppresses_create_only_on_confirmed_duplicate(self):
        self.config(jiraProject="PROJ", jiraBugLinkType="Blocks")
        d = self.d
        from qa_sdet import jira_dups  # a verdict judges a search (the edge-case audit)

        jira_dups.save_dups_v2(d, {"BUG-1": jira_dups.DupSearchResult(status="complete")})

        def assess_and_handoff(verdict, match="", reason="same POST /api/zones bug"):
            args = ["dup-check", str(d), "BUG-1", "--assess", verdict, "--reason", reason]
            if match:
                args += ["--match", match]
            code, _, err = cli(*args)
            self.assertEqual(code, 0, err)
            report.write_report(d)
            return self.handoff(d), (d / "REPORT.md").read_text()

        # 1. confirmed_duplicate: suppresses workitem create, prints comment create, updates What to do
        h, rep = assess_and_handoff("confirmed_duplicate", "PROJ-70")
        bug1 = h.split("\n## Bugs\n")[1].split("### BUG-2")[0]
        self.assertIn("Duplicate of PROJ-70 (comment if new evidence applies):", h)
        self.assertIn("- confirmed duplicate of PROJ-70", bug1)
        self.assertIn("acli jira workitem comment create --key PROJ-70 --body-file", bug1)
        self.assertNotIn("workitem create --project", bug1)
        self.assertNotIn("PROJ-70", rep)
        self.assertNotIn("acli", rep)

        # 2. regression: offers BOTH comment/reopen on PROJ-42 AND linked regression create
        h, rep = assess_and_handoff("regression", "PROJ-42", "fixed in 1.41, reproduces on 1.42")
        bug1 = h.split("\n## Bugs\n")[1].split("### BUG-2")[0]
        self.assertIn("Regression of PROJ-42 (reopen/comment or file linked):", h)
        self.assertIn("- regression of previously resolved PROJ-42", bug1)
        self.assertIn("acli jira workitem comment create --key PROJ-42 --body-file", bug1)
        self.assertIn("acli jira workitem create --project PROJ", bug1)
        self.assertIn("--in PROJ-42", bug1)
        self.assertNotIn("PROJ-42", rep)

        # 3. likely_duplicate: keeps create command behind Check before filing warning
        h, rep = assess_and_handoff("likely_duplicate", "PROJ-71", "overlapping form validation")
        bug1 = h.split("\n## Bugs\n")[1].split("### BUG-2")[0]
        self.assertIn(
            "Check before filing: [BUG-1](bugs/BUG-1.md) Speed accepts 131 on the zone form (HIGH): likely duplicate of PROJ-71",
            h,
        )
        self.assertIn("- Check before filing: likely duplicate of PROJ-71", bug1)
        self.assertIn("acli jira workitem create --project PROJ", bug1)
        self.assertNotIn("PROJ-71", rep)

        # 4. related_distinct: notes verified distinction and keeps normal filing command
        h, rep = assess_and_handoff("related_distinct", "PROJ-91", "different route and root cause")
        bug1 = h.split("\n## Bugs\n")[1].split("### BUG-2")[0]
        self.assertIn("File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 on the zone form (HIGH)", h)
        self.assertIn("- duplicate check: distinct from PROJ-91 (different route and root cause)", bug1)
        self.assertIn("acli jira workitem create --project PROJ", bug1)
        self.assertNotIn("PROJ-91", rep)

    def test_genuinely_new_defect_and_distinct_500_symptom_end_to_end(self):
        """Validation scenarios 4 & 7: clean 0-hit search produces no false warnings in handoff; similar 500 symptom
        exposes components/description for related_distinct assessment while keeping normal filing."""
        import subprocess

        from support import done

        # Scenario 7: clean 0-hit dup-check --all -> handoff has normal File the bug with no warnings
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", return_value=done(0, out="[]")),
        ):
            code, out, err = cli("dup-check", str(self.d), "--all", "--json", "--no-report")
        self.assertEqual(code, 0, err)
        parsed = json.loads(out)
        self.assertEqual(parsed["bugs"]["BUG-1"]["status"], "complete")
        self.assertEqual(parsed["bugs"]["BUG-1"]["items"], [])
        report.write_report(self.d)
        h = self.handoff(self.d)
        self.assertIn("File the bug: [BUG-1](bugs/BUG-1.md)", h)
        self.assertNotIn("duplicate check not completed", h)
        self.assertNotIn("duplicate check partial", h)

        # Scenario 4: similar HTTP 500 symptom, distinct root cause exposed by components/labels/description
        def fake_500(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                return done(
                    0,
                    out=json.dumps(
                        [
                            {
                                "key": "PROJ-91",
                                "fields": {
                                    "summary": "500 error exporting incident CSV",
                                    "status": {"name": "Open", "statusCategory": {"key": "new"}},
                                },
                            }
                        ]
                    ),
                )
            return done(
                0,
                out=json.dumps(
                    {
                        "key": "PROJ-91",
                        "fields": {
                            "summary": "500 error exporting incident CSV",
                            "description": "GET /api/incidents/export fails with 500 on CSV serializer.",
                            "status": {"name": "Open", "statusCategory": {"key": "new"}},
                            "resolution": None,
                            "issuetype": {"name": "Bug"},
                            "priority": {"name": "Medium"},
                            "labels": ["incidents", "csv"],
                            "components": [{"name": "export-service"}],
                            "issuelinks": [],
                            "updated": "2026-11-29T00:00:00Z",
                        },
                    }
                ),
            )

        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=fake_500),
        ):
            code, out, err = cli("dup-check", str(self.d), "--all", "--json", "--no-report")
        self.assertEqual(code, 0, err)
        cand = json.loads(out)["bugs"]["BUG-1"]["items"][0]
        self.assertEqual(cand["components"], ["export-service"])
        self.assertIn("CSV serializer", cand["description"])
        self.assertEqual(
            cli(
                "dup-check",
                str(self.d),
                "BUG-1",
                "--assess",
                "related_distinct",
                "--match",
                "PROJ-91",
                "--reason",
                "zone schedule vs incident CSV export",
            )[0],
            0,
        )
        report.write_report(self.d)
        h2 = self.handoff(self.d)
        self.assertIn("- duplicate check: distinct from PROJ-91 (zone schedule vs incident CSV export)", h2)
        self.assertIn("acli jira workitem create --project PROJ", h2)


class FilingBundle(Rendering):
    """Shell-safe filing commands and attachments, in the handoff only."""

    def test_bug_owners_are_found_once_per_ticket_not_once_per_bug(self):  # bugs x tickets x cases: 5 s at 800 cases
        def lookups(n):
            bugs = [
                {
                    "route": "/form",
                    "title": f"Bug {i}",
                    "severity": "HIGH",
                    "classification": "CONFIRMED",
                    "draft_path": f"bugs/BUG-{i}.md",
                }
                for i in range(1, n + 1)
            ]
            d = self.rundir(f"2026-11-23-PROJ-1+PROJ-2-{n}", plan=PLAN, runs=[("form", {**RUN_FORM, "bugs": bugs})])
            for i in range(1, n + 1):
                (d / f"bugs/BUG-{i}.md").write_text(f"# Bug {i}\n")
            with mock.patch.object(results, "_ticket_bugs", wraps=results._ticket_bugs) as spy:
                r = report.render_handoff(d)
            mine = r.split("## PROJ-1")[1].split("## PROJ-2")[0]
            self.assertEqual(mine.count("- Page /form"), n)  # every untagged bug on /form still counts for PROJ-1
            return spy.call_count

        self.assertEqual(lookups(1), lookups(12))

    def test_confirmed_draft_gets_safe_filing_block_and_suspected_does_not(self):
        import subprocess

        self.config(jiraProject="DEMO")
        title = "Can't save `id` and $(echo INJECTED) at 131"
        bugs = [
            {
                "route": "/form",
                "title": title,
                "symptom": "131 saved",
                "severity": "HIGH",
                "classification": "CONFIRMED",
                "draft_path": "bugs/BUG-1.md",
                "ticket": "PROJ-1",
            },
            {
                "route": "/form",
                "title": "Flaky toast",
                "symptom": "toast",
                "severity": "LOW",
                "classification": "SUSPECTED",
                "draft_path": "bugs/BUG-2.md",
            },
        ]
        d = self.rundir("2026-11-24-PROJ-1", plan=PLAN1, runs=[("form", {**RUN1, "bugs": bugs})])
        (d / "bugs/BUG-1.md").write_text(f"# {title}\n\nbody\n")
        (d / "bugs/BUG-2.md").write_text("# Flaky toast\n\nbody\n")
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        (d / "evidence/BUG-1.webm").write_bytes(b"webm")
        (d / "evidence/BUG-1-console.png").write_bytes(b"png")  # qa-mem console-card: its console errors
        (d / "evidence/BUG-2-console.png").write_bytes(b"")  # an interrupted write: no image
        (d / "repro/BUG-1.spec.ts").write_text("test('x', () => {});")
        report.write_report(d)
        r = self.handoff(d)
        self.assertNotIn("acli", (d / "REPORT.md").read_text())
        one, two = r.split("\n## Bugs\n")[1].split("### BUG-2 ")
        self.assertIn(
            "- File it: run the first line of the block below, then put the key it prints in place of `<JIRA-KEY>` in the other lines.\n\n```sh\nacli jira workitem create --project PROJ ",
            one,
        )
        self.assertNotIn("acli", two)  # SUSPECTED: confirm it first
        self.assertIn("Check the bug: [BUG-2](bugs/BUG-2.md) Flaky toast (LOW, SUSPECTED)", r)
        h = core.bug_hash("/form", "131 saved")
        self.assertIn(f"\nqa-mem bug-status {h} FILED <JIRA-KEY>\n", one)
        attach = next(ln for ln in one.splitlines() if ln.startswith("# attach"))
        for name in ("evidence/BUG-1.png", "evidence/BUG-1.webm", "repro/BUG-1.spec.ts"):
            self.assertIn(f"{d}/{name}", attach)
        self.assertIn(f"{d}/evidence/BUG-1.png {d}/evidence/BUG-1-console.png ", attach)  # beside the screenshot
        self.assertIn(" · [console](evidence/BUG-1-console.png) · ", one)
        self.assertNotIn("console", two)
        # Verify the printed acli command is shell-safe (does not execute $(echo INJECTED) or backticks)
        cmd = next(ln.strip() for ln in r.splitlines() if ln.strip().startswith("acli jira workitem create "))
        out = subprocess.run(
            ["bash", "-c", cmd.replace("acli ", "printf '%s\\n' ", 1)], capture_output=True, text=True
        ).stdout
        self.assertNotIn("INJECTED\n", out)
        self.assertIn("$(echo INJECTED)", out)
        # Draft file itself stays clean (no filing command injected into --description-file)
        self.assertNotIn("acli jira", (d / "bugs/BUG-1.md").read_text())

    def test_a_blank_symptom_hashes_the_title_like_ingest(self):
        bug = {
            "route": "/form",
            "title": "Speed accepts 999",
            "symptom": "   ",
            "severity": "HIGH",
            "classification": "CONFIRMED",
            "draft_path": "bugs/BUG-1.md",
        }
        d = self.rundir("2026-11-24-PROJ-1", plan=PLAN1, runs=[("form", {**RUN1, "bugs": [bug]})])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 999\n")
        report.write_report(d)
        self.assertIn(f"qa-mem bug-status {core.bug_hash('/form', 'Speed accepts 999')} FILED", self.handoff(d))

    def test_a_resighted_bugs_follow_up_names_the_hash_memory_stores(self):  # a reworded regression named no bug
        con = core.connect()
        try:
            ingest.ingest(
                con,
                {
                    "run_id": "r-old",
                    "target": "/form",
                    "build": "1.40",
                    "bugs": [{"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved"}],
                },
                "2026-11-01T00:00:00Z",
            )
            h = core.bug_hash("/form", "131 saved")
            con.execute("UPDATE bugs SET status='FIXED' WHERE hash=?", (h,))
            con.commit()
        finally:
            con.close()
        back = {
            "route": "/form",
            "title": "Speed accepts 131 again",
            "symptom": "131 is saved once more",
            "hash": h,
            "severity": "HIGH",
            "classification": "CONFIRMED",
            "draft_path": "bugs/BUG-1.md",
        }
        jira = {**back, "title": "Known Jira bug", "symptom": "x", "hash": "CAFE-12", "draft_path": "bugs/BUG-2.md"}
        d = self.rundir(
            "2026-11-24-PROJ-1", plan=PLAN1, runs=[("form", {**RUN1, "run_id": "r-new", "bugs": [back, jira]})]
        )
        for n in (1, 2):
            (d / f"bugs/BUG-{n}.md").write_text(f"# Draft {n}\n")
        report.write_report(d)
        handoff = self.handoff(d)
        follow = re.findall(r"qa-mem bug-status (\S+) FILED", handoff)
        # a Jira key in `hash` is a bug already in Jira, which ingest stores none of: no FILED line, not hash 'cafe'
        self.assertEqual(follow, [h])
        self.assertIn("- already in Jira as CAFE-12: add this draft there as a comment with the block below.", handoff)
        self.assertIn("acli jira workitem comment create --key CAFE-12 --body-file ", handoff)
        self.assertIn("Comment on CAFE-12 (already in Jira): [BUG-2](bugs/BUG-2.md) Draft 2 (HIGH)", handoff)
        self.assertEqual(
            cli("ingest", str(run_folder.run_file(d, "form")))[:2], (0, "ingested\n")
        )  # what the hook stores
        code, out, _ = cli("bug-status", follow[0], "FILED", "PROJ-9")
        self.assertEqual((code, out.strip()), (0, f"updated {h} -> FILED (PROJ-9)"))

    def test_bug_only_failure_partial_acs_and_prior_repro_in_jira_md(self):
        # #103: all cases PASS, ticket fails on its own CONFIRMED HIGH bug
        bug = {
            "title": "Save button crashes on reload",
            "route": "/form",
            "severity": "HIGH",
            "classification": "CONFIRMED",
            "ticket": "PROJ-1",
        }
        d1 = self.rundir("tickets/PROJ-1-bug-only", plan=PLAN1, runs=[("form", {**RUN1, "bugs": [bug]})])
        report.write_report(d1)
        c1 = (d1 / "JIRA.md").read_text()
        self.assertTrue(c1.startswith("**QA Status: FAIL** ❌\n"), c1)
        self.assertIn("\n**Defects**\n\n- New finding: (HIGH) Save button crashes on reload\n", c1)

        # #105(1): PASS ticket with Partially met ACs (carried pass from earlier build)
        plan2 = {
            **PLAN1,
            "questions": [],
            "tickets": [
                PLAN1["tickets"][0],
                {"key": "PROJ-2", "summary": "Other", "acs": [{"id": "AC-1", "text": "Other works"}]},
            ],
            "cases": [
                *PLAN1["cases"],
                {"id": "TC-3", "ticket": "PROJ-2", "ac": "AC-1", "title": "Other", "route": "/other", "expected": "ok"},
            ],
        }
        d2 = self.rundir(
            "tickets/PROJ-1-partial",
            plan=plan2,
            runs=[
                ("form", {**RUN1, "build": "1.42"}),
                (
                    "other",
                    {
                        "run_id": "r2",
                        "target": "/other",
                        "build": "1.43",
                        "status": "COMPLETED",
                        "cases": [{"id": "TC-3", "status": "PASS", "actual": "ok"}],
                    },
                ),
            ],
        )
        report.write_report(d2)
        c2 = (d2 / "JIRA-PROJ-1.md").read_text()
        self.assertTrue(c2.startswith("**QA Status: PASS** ✅\n"), c2)
        self.assertIn("- ⚠️ AC-1 Saves 0-130\n", c2)
        self.assertNotIn("— Met", c2)

        # #105(2): Defect fix whose original-defect repro passed on an earlier build while TC-2 failed here
        bug_plan = {
            **PLAN1,
            "tickets": [{**PLAN1["tickets"][0], "issue_type": "Bug"}],
            "cases": [
                {**PLAN1["cases"][0], "category": "original-defect"},
                {**PLAN1["cases"][1], "route": "/other"},
            ],
        }
        d3 = self.rundir(
            "tickets/PROJ-1-defect",
            plan=bug_plan,
            runs=[
                (
                    "form",
                    {
                        "run_id": "r1",
                        "target": "/form",
                        "build": "1.42",
                        "status": "COMPLETED",
                        "cases": [{"id": "TC-1", "status": "PASS", "actual": "ok"}],
                    },
                ),
                (
                    "other",
                    {
                        "run_id": "r2",
                        "target": "/other",
                        "build": "1.43",
                        "status": "COMPLETED",
                        "cases": [{"id": "TC-2", "status": "FAIL", "actual": "broke"}],
                    },
                ),
            ],
        )
        report.write_report(d3)
        c3 = (d3 / "JIRA.md").read_text()
        self.assertTrue(c3.startswith("**QA Status: FAIL** ❌\n"), c3)
        self.assertIn("- ✅ TC-1 Save 130\n- ❌ TC-2 Reject 131\n", c3)


if __name__ == "__main__":
    unittest.main()
