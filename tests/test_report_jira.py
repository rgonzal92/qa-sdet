"""The Jira comment, and the filing blocks of the handoff (`qa-mem report --handoff`) (qa_sdet.report)."""

import copy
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
    report_jira,
    results,
    run_folder,
    runstate,
)


class JiraDraft(Rendering):
    """jira-comment.txt: the ticket's Jira comment, for every verdict, and what to check before posting it."""

    def test_a_fail_gets_a_failed_comment_and_stale_drafts_are_removed(self):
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
        for old in ("jira-comment-PROJ-1.md", "jira-comment-PROJ-1.txt", "jira-comment-PROJ-9.md", "jira-comment.md"):
            (d / old).write_text("old draft")  # the .md twin and the old per-key name, or a ticket gone from the plan
        report.write_report(d)
        draft = (d / "jira-comment.txt").read_text()  # a FAILED comment now, never the old or a pass one
        self.assertTrue(draft.startswith("**QA Status: FAILED** ❌\n"), draft)
        self.assertIn("\n- ❌ TC-2 Reject 131 — Failed; see Failure details.\n", draft)
        self.assertIn("\n- Expected: Error shown.\n- Actual: 131 saved.\n", draft)
        self.assertEqual(sorted(p.name for p in d.glob("jira-comment*")), ["jira-comment.txt"])  # stale: removed
        self.assertIn("\n\n❌ FAIL · ", self.handoff(d))
        self.assertIn("\n**FAILED** · ", (d / "REPORT.md").read_text())

    def test_a_failed_render_leaves_no_earlier_pass_draft(self):  # "Passed on …" stayed postable after a FAIL
        d, _ = self.render_run([("form", RUN1)])
        self.assertIn("**QA Status: BLOCKED** ⚠️", (d / "jira-comment.txt").read_text())  # PLAN1's open Q1
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        run_folder.run_file(d, "form").write_text(json.dumps(failed))
        with mock.patch.object(report, "render_report_bundle", side_effect=TypeError("boom")):
            report.write_report(d)
        self.assertEqual(sorted(p.name for p in d.glob("jira-comment-*")), [])  # no verdict vouches for them now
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
                draft = (d / "jira-comment.txt").read_text()
                self.assertIn("**QA Status: BLOCKED** ⚠️", draft)  # never a pass
                self.assertIn("\n**Blocker**\n\n- The results of one test run could not be read.\n", draft)
                self.assertIn("- Re-run the test run whose results could not be read.\n", draft)
                self.assertNotIn(".json", draft)  # by no file name
                if not runs:  # no run file read gave a build: REPORT.md, the comment and the handoff all say so
                    self.assertIn(
                        "- The build under test is unknown: no run could read it.\n", (d / "REPORT.md").read_text()
                    )
                    self.assertIn("\n**Build:** could not be determined\n", draft)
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
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(  # every case passed: the reason says why it is no pass
            draft.startswith(
                "**QA Status: BLOCKED** ⚠️\n\n**Environment:** qa.example\n\n**Build:** 1.42 (Release-A-3."
            ),
            draft,
        )
        self.assertIn("- Total: 2\n- Passed: 2\n", draft)
        self.assertIn("\n**Blocker**\n\n- The run on /form ended BLOCKED: session expired.\n", draft)
        self.assertIn("\n**Required resolution**\n\n- Clear what stopped the run, then re-run it.\n", draft)
        self.assertIn("\n**Conclusion:** QA verification is incomplete. Testing resumes once the blocker", draft)
        self.assertIn("⛔ BLOCKED", (d.parent / "README.md").read_text())  # the run index agrees

    def test_a_blocked_comment_gives_every_reason_its_verdict_has(self):
        """Found in an audit: a BLOCKED comment whose ACs all passed said nothing of why. It gives the verdict's reason
        as REPORT.md does, but whole and naming no file: REPORT.md's line keeps two and counts the rest. A blocked or
        unrun case's reason is its own line's."""
        more = [
            {**PLAN1["cases"][1], "title": "Reject 132"},  # TC-2 again
            {**PLAN1["cases"][0], "id": "TC-3", "ac": "", "title": "List", "route": "/list"},
        ]
        plan = {**PLAN1_ANSWERED, "cases": PLAN1["cases"] + more}
        d, _ = self.render_run([("form", {**RUN1, "status": "BLOCKED", "summary": "session expired"})], plan=plan)
        r = self.handoff(d)
        why = "TC-2 repeats an id in plan.json: its result can't be told apart; TC-3 not run: no result reported for /list"
        self.assertIn(f"\n\n{why}; +1 more\n\n", r)
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn(
            "\n**Blocker**\n\n- TC-2 repeats an id in the test plan: its result can't be told apart.\n"
            "- The run on /form ended BLOCKED: session expired.\n- TC-3 not executed.\n",
            draft,
        )
        self.assertIn("\n- ⏭️ TC-3 List — No result reported for /list.\n", draft)
        self.assertIn("\n- Run TC-3.\n", draft)
        nameless = {k: v for k, v in RUN1.items() if k != "target"} | {"status": "BLOCKED"}  # its file names it
        d, _ = self.render_run([("form", nameless)], plan=PLAN1_ANSWERED)
        self.assertIn("\n\nthe run on run-form.json ended BLOCKED\n\n", self.handoff(d))
        self.assertIn("\n**Blocker**\n\n- A run ended BLOCKED.\n", (d / "jira-comment.txt").read_text())

    def test_a_comment_says_the_requirements_changed_since_the_plan(self):
        """Found in an audit: REPORT.md's PASS WITH NOTES said `requirements changed: …` and the comment, every AC
        passed, said nothing of why. Any verdict's comment says it after the result, whole and naming no file: what
        failed or blocked was tested against the earlier requirements too."""
        drifted = lambda drift: {**PLAN1_ANSWERED, "tickets": [{**PLAN1["tickets"][0], "drift": drift}]}
        plan = drifted("description changed in Jira\nsince 2026-11-20")
        said = (
            ", covering 2 of 2 acceptance criteria. Requirements changed: description changed in Jira since 2026-11-20."
        )
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        blocked = {**RUN1, "status": "BLOCKED", "summary": "session expired"}
        changed = "- The requirements changed after the test plan was made.\n"
        for run, head, reason in (
            (RUN1, "BLOCKED", changed),  # every case passed against requirements that changed: unverified
            (failed, "FAILED", changed),
            (blocked, "BLOCKED", "- The run on /form ended BLOCKED: session expired.\n"),
        ):
            with self.subTest(head):
                d, report_md = self.render_run([("form", run)], plan=plan)
                r = self.handoff(d)
                draft = (d / "jira-comment.txt").read_text()
                self.assertTrue(draft.startswith(f"**QA Status: {head}** "), draft)
                self.assertIn(f"\n**{head}** · ", report_md)  # the comment's QA Status
                self.assertIn(said, draft)
                self.assertIn(reason, draft)
                if run is RUN1:  # REPORT.md says it in the PASS WITH NOTES reason, in the same words
                    self.assertIn("\n\nrequirements changed: description changed in Jira since 2026-11-20\n\n", r)
        for odd in (True, ["AC-1 reworded"]):  # drift that is not text: REPORT.md points to plan.json, Jira can't
            with self.subTest(odd):
                d, _ = self.render_run([("form", RUN1)], plan=drifted(odd))
                self.assertIn("requirements changed: see `drift` in plan.json", self.handoff(d))
                draft = (d / "jira-comment.txt").read_text()
                self.assertIn(" Requirements changed: the ticket changed in Jira after its test plan was made.", draft)
                self.assertNotIn("plan.json", draft)
        for none in (False, "", " \n"):  # control: no drift, no line, and a plain pass
            with self.subTest(none=none):
                d, _ = self.render_run([("form", RUN1)], plan=drifted(none))
                draft = (d / "jira-comment.txt").read_text()
                self.assertTrue(draft.startswith("**QA Status: PASSED** ✅\n"), draft)
                self.assertNotIn("Requirements changed", draft)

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
            d, _ = self.render_run(runs, plan=plan)
            one, two = (
                self.handoff(d).split("Post the Jira comment for PROJ-1")[1].split("Post the Jira comment for PROJ-2")
            )
            self.assertIn("- The build is unknown in this run: confirm the QA app runs 3.5.0,", one, unk)
            self.assertNotIn("build is unknown", two.split("\n## ")[0], unk)
            self.assertIn("\n**Build:** could not be determined\n", (d / "jira-comment-PROJ-1.txt").read_text())
            self.assertIn("\n**Build:** 3.4.0 (Release-A-3.4.0, ", (d / "jira-comment-PROJ-2.txt").read_text())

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
                    self.assertIn(
                        "Post the Jira comment: [jira-comment.txt](jira-comment.txt) — run the block below.\n", r
                    )
                    self.assertNotIn("has no evidence image", r + rep)
                    for cid in ("TC-1", "TC-2", "TC-3"):
                        self.assertIn(f"evidence/{cid}.png", rep)
                else:
                    self.assertIn("TC-2 has no evidence image", r)
                    self.assertIn("TC-3 has no evidence image", r)
                    self.assertNotIn("TC-1 has no evidence image", r)  # QUESTION does not trigger a gap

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
        r, draft = (d / "REPORT.md").read_text(), (d / "jira-comment.txt").read_text()
        self.assertIn("\n**Build:** 1.42\n\n**Browser:** Chrome\n", draft)  # JSON true is no fix version: no release
        self.assertNotIn("\ninjected", r)
        self.assertNotIn("Add TC-1's image", r)
        self.assertNotIn("- True", r)
        self.assertIn("Real gap", r)
        self.config(releaseTemplates=["Rel-\n{version}"])
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        report.write_report(d)
        self.assertIn("\n**Build:** 1.42 (Rel- 3.5.0)\n", (d / "jira-comment.txt").read_text())

    def test_draft_is_paste_ready_markdown_and_asks_for_no_passing_image(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        (d / "evidence").mkdir(exist_ok=True)
        (d / "evidence" / "TC-1.png").write_bytes(b"png")
        (d / "evidence" / "TC-2.png").write_bytes(b"png")
        self.config(releaseTemplates=TEMPLATES)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("'s image (", r)  # both cases passed: no image to add
        self.assertNotIn("No screenshot", r)
        draft = (d / "jira-comment.txt").read_text()
        self.assertRegex(  # Jira Cloud's paste: blocks a blank line apart, bold labels, one-level bullets
            draft,
            r"\A\*\*QA Status: \w+\*\* \S+\n(\n\*\*[\w ]+:\*\* [^\n]+\n)+\n\*\*Test Summary\*\*\n\n[^\n]+\n"
            r"(\n\*\*[^\n]+\*\*\n\n(- [^\n]+\n)+)+(\n\*\*[\w ]+:\*\* [^\n]+\n)+\Z",
        )
        self.assertEqual(re.findall(r"(?m)^- ✅ (TC-\d) ", draft), ["TC-1", "TC-2"])  # what QA did, passes too
        self.assertNotRegex(draft, r"BUG-\d|/qa-out/|plan\.json|run-[\w-]*\.json|&lt;|<[A-Za-z]|!\[")

    def test_missing_templates_or_fix_version_leave_no_line_and_no_placeholder(self):
        d = self.rundir(
            "2026-11-23-PROJ-1",
            plan={**PLAN1, "tickets": [{**PLAN1["tickets"][0], "fix_version": None, "fixed_note": ""}]},
            runs=[("form", RUN1)],
        )
        self.config()  # no releaseTemplates at all
        report.write_report(d)
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(
            draft.startswith("**QA Status: BLOCKED** ⚠️\n\n**Environment:** qa.example\n\n**Build:** 1.42\n\n**Browser"),
            draft,
        )
        for absent in ("Release", "Fixed", "<"):
            self.assertNotIn(absent, draft)

    def test_pass_with_notes_comment_says_what_is_open(self):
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
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn("\n\nRan 2 cases on /form, covering 2 of 2 acceptance criteria.\n", draft)  # no Fixed: unverified
        self.assertIn("\n\n**Test Results**\n\n- ✅ TC-1 Save 130\n- ⚠️ TC-2 Reject 131 — Order unclear.\n\n", draft)
        self.assertIn(
            "\n- ⚠️ AC-1 Saves 0-130 — Needs answer: Q1\n- ⚠️ AC-2 Rejects 131 — Needs answer: Q3 (TC-2)\n", draft
        )
        self.assertIn(  # PLAN1's Q1, still open, and TC-2's question, as REPORT.md numbers them (Q2 is resolved)
            "\n\n**Open questions**\n\n- Q1 (Blocking) Is 0 a valid speed?\n- Q3 What should TC-2 (Reject 131) expect?\n",
            draft,
        )
        self.assertIn(
            "\n**Blocker**\n\n- TC-2 inconclusive: the requirement is unclear.\n- Open blocking question Q1.\n", draft
        )

    def test_the_comment_lists_every_blocking_question_its_verdict_counts(self):
        """docs/GUIDE.md, PASS WITH NOTES: an open [BLOCKING] question is the ticket's when its `ticket` names it or names no
        plan ticket. The comment lists the same ones its verdict counts."""
        q = {"text": "Q1 [BLOCKING] Is 0 a valid speed?", "ticket": "PROJ-9"}  # a key outside the plan
        d, _ = self.render_run([("form", RUN1)], plan={**PLAN1, "questions": [q]})
        self.assertIn("\n\nQ1 open blocking question\n\n", self.handoff(d))  # the verdict's reason
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n**Open questions**\n\n- Q1 (Blocking) Is 0 a valid speed?\n\n", draft)
        two = {**PLAN1, "tickets": [*PLAN1["tickets"], {"key": "PROJ-2"}], "questions": [{**q, "ticket": " proj-2"}]}
        d, _ = self.render_run([("form", RUN1)], plan=two)  # control: another plan ticket's question
        self.assertNotIn("Open questions", (d / "jira-comment-PROJ-1.txt").read_text())
        self.assertIn("\n- Q1 (Blocking) Is 0 a valid speed?\n", (d / "jira-comment-PROJ-2.txt").read_text())
        high = {"text": "Q1 [HIGH] Is 0 a valid speed?", "assumption": "0 is valid"}
        low = "Q2 [LOW] Units?"
        d, _ = self.render_run([("form", RUN1)], plan={**PLAN1, "questions": [high, low]})  # a high one too, not low
        self.assertIn(
            "\n**Open questions**\n\n- Q1 (High) Is 0 a valid speed? Tested as: 0 is valid.\n\n",
            (d / "jira-comment.txt").read_text(),
        )

    def test_a_question_is_quoted_without_its_id_and_tags_however_they_are_punctuated(self):
        """The plan writes `Q1 [BLOCKING] text`; `Q1: [BLOCKING] text`, `q1 [blocking] …` and `[BLOCKING] Q1 …` are the
        same question (results.QUESTION_TAG reads them so): the Jira comment quoted the leftover tag and colon."""
        for said in ("Q1 [BLOCKING] Is 0 a valid speed?", "Q1: [BLOCKING] Is 0 a valid speed?",
                     "q1. [blocking] Is 0 a valid speed?", "[BLOCKING] Q1 Is 0 a valid speed?",
                     "Q1 - [BLOCKING] [HIGH] Is 0 a valid speed?"):  # fmt: skip
            with self.subTest(said):
                d, _ = self.render_run([("form", RUN1)], plan={**PLAN1, "questions": [said]})
                draft = (d / "jira-comment.txt").read_text()
                self.assertIn("\n**Open questions**\n\n- Q1 (Blocking) Is 0 a valid speed?\n\n", draft)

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
        self.assertIn("| ❌ Failed | 0. |", r2)  # a 0 is shown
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

    def test_a_bug_on_the_page_of_a_pass_not_re_run_is_in_the_comment(self):  # its verdict named it; the comment didn't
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
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn(  # found on its page, not by its cases: listed, never counted against the ticket
            "\n**Other defects found (not counted against this ticket)**\n\n"
            "- Header misaligned (HIGH) — not filed yet; its link to this change was not established\n",
            draft,
        )

    def test_a_bug_not_confirmed_names_its_classification_in_the_comment(self):  # as REPORT.md's What to do does
        bug = {"route": "/form", "title": "Odd thing", "severity": "HIGH", "classification": "suspected"}
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "PASS"}], "bugs": [bug]}
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        txt = (d / "jira-comment.txt").read_text()
        self.assertIn(
            "\n- Odd thing (HIGH, SUSPECTED) — not filed yet; its link to this change was not established\n", txt
        )

    def test_a_kept_pass_is_not_said_to_be_un_run_on_its_build(self):  # "passed on 1.42, not re-run on 1.42"
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        run_form = {**RUN1, "build": "1.42", "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"}]}
        kept = {"id": "TC-2", "status": "PASS", "actual": "Error shown", "build": "1.42", "ran": "2026-11-22"}
        run_list = {**RUN1, "target": "/list", "build": "1.43", "status": "BLOCKED", "cases": [kept]}  # sign-in lost
        d, _ = self.render_run([("form", run_form), ("list", run_list)], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn("\n**Build:** 1.42, 1.43 (Release-A-", draft)
        self.assertIn("\n- Total: 2\n- Passed: 2\n", draft)  # the passes are counted
        self.assertIn("\n\nKept 2 results from an earlier build, covering 2 of 2 acceptance criteria", draft)
        self.assertIn("\n- ✅ TC-1 Save 130 — Saved. (verified on build 1.42, not re-run on 1.43)\n", draft)
        self.assertNotIn("not re-run on 1.42", draft)

    def test_a_fail_kept_from_an_earlier_build_says_its_build(self):
        """A FAIL the new build's run never reached is the earlier build's: REPORT.md and the comment say so, as for a
        kept pass, so nobody reads it as seen on the new build."""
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
        self.assertIn("| ❌ Failed (build 1.42) | 131 saved. (BUG-1) |", r)
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn(
            "- ❌ TC-2 Reject 131 — Failed (BUG-1); see Failure details. (observed on build 1.42, not re-run on 1.43)\n",
            draft,
        )
        now = {**kept, "build": "1.43"}  # control: failed on the build run here
        d, r = self.render_run([("form", run_form), ("list", {**run_list, "cases": [now]})], plan=plan)
        self.assertNotIn("not re-run", r + (d / "jira-comment.txt").read_text())
        self.assertIn("| ❌ Failed | 131 saved. (BUG-1) |", r)

    def test_passes_kept_from_two_builds_each_name_their_own(self):  # REPORT.md said "1.40, 1.41", the comment "1.40"
        """REPORT.md names each kept pass's build; the comment counts them, and its AC line says which passed earlier."""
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
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n- ⚠️ AC-1 Saves 0-130 — Partially met: TC-7, TC-8 passed on an earlier build only\n", draft)
        self.assertTrue(draft.startswith("**QA Status: PASSED** ✅\n"), draft)
        self.assertIn("\n- Total: 3\n- Passed: 3\n", draft)
        self.assertIn("\n\nRan 1 case on /form and kept 2 results from an earlier build, covering 2 of 2 ", draft)
        self.assertIn(  # each listed, with the build it passed on, so the list adds up to the count
            "\n- ✅ TC-7 — (verified on build 1.40, not re-run on 1.42)\n"
            "- ✅ TC-8 — (verified on build 1.41, not re-run on 1.42)\n",
            draft,
        )

    def test_a_result_kept_from_an_earlier_build_is_not_said_to_have_run_on_this_one(self):
        """Found by the audit of the new comment: a FAIL carried from build 1.42 (its page's 1.43 run ended BLOCKED
        before reaching it) was counted in `Ran 2 cases on /form and /list`, as if it had run on 1.43."""
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        run_form = {**RUN1, "build": "1.43", "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"}]}
        kept = {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "build": "1.42"}
        run_list = {**RUN1, "target": "/list", "build": "1.43", "status": "BLOCKED", "cases": [kept]}
        d, _ = self.render_run([("form", run_form), ("list", run_list)], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n\nRan 1 case on /form and kept 1 result from an earlier build, covering 2 of 2 ", draft)

    def test_a_long_ticket_stays_under_jiras_comment_limit_and_a_failure_stays_whole(self):
        """Found by the audit of the new comment: 80 passing cases, each with a 400-character actual, made a 34,429-
        character comment, over Jira Cloud's 32,767. A pass's actual is cut to PASS_SAID characters; a failure, block
        or question keeps its whole text."""
        long = "The page saved the record and showed the banner with the new values in every field. " * 5
        cases = [{**PLAN1["cases"][0], "id": f"TC-{n}", "title": f"Check {n} of the form"} for n in range(1, 81)]
        ran = [{"id": f"TC-{n}", "status": "PASS", "actual": long} for n in range(1, 80)]
        ran.append({"id": "TC-80", "status": "FAIL", "actual": long})
        d, _ = self.render_run([("form", {**RUN1, "cases": ran})], plan={**PLAN1, "questions": [], "cases": cases})
        draft = (d / "jira-comment.txt").read_text()
        self.assertLess(len(draft), 32_767)
        self.assertIn("\n- Total: 80\n- Passed: 79\n- Failed: 1\n", draft)  # each counted
        self.assertIn("\n- ✅ AC-1 Saves 0-130 — TC-1, TC-2, ", draft)  # 79 passes, said by their AC
        self.assertNotRegex(draft, r"(?m)^- ✅ TC-1 ")
        cases = [{**c, "ac": ""} for c in cases]  # tied to no AC, they are still said by their ids, once
        d, _ = self.render_run([("form", {**RUN1, "cases": ran})], plan={**PLAN1, "questions": [], "cases": cases})
        self.assertIn("\n- ✅ TC-1, TC-2, ", (d / "jira-comment.txt").read_text())
        few = [{"id": f"TC-{n}", "status": "PASS", "actual": long} for n in range(1, 16)]  # at the line: each its own
        d, _ = self.render_run([("form", {**RUN1, "cases": few})], plan={**PLAN1, "questions": [], "cases": cases[:15]})
        draft = (d / "jira-comment.txt").read_text()
        (one,) = re.findall(r"(?m)^- ✅ TC-1 .*", draft)
        self.assertLessEqual(len(one.split(" — ", 1)[1]), report_jira.PASS_SAID)
        self.assertTrue(one.endswith("…"), one)
        d, _ = self.render_run([("form", {**RUN1, "cases": ran})], plan={**PLAN1, "questions": [], "cases": cases})
        self.assertIn(md.jira_text(long.strip()), (d / "jira-comment.txt").read_text())  # the failure, whole

    def test_a_comment_says_what_was_not_tested(self):
        """Not tested: the ticket's out of scope, the runs' checks left out (for safety, or not reached) and each AC no
        case covers, the comment's last part; a run problem stays under Why blocked, a left-out place under Affected
        locations."""
        plan = copy.deepcopy(PLAN1_ANSWERED)
        plan["tickets"][0]["acs"].append({"id": "AC-3", "text": "Shows km/h"})
        plan["tickets"][0]["plan"] = {"out_of_scope": ["mobile"]}
        left = [
            {"category": "safety", "text": "Delete all zones"},
            {"category": "not_reached", "text": "History tab"},
            "Keyboard only: out of time",
        ]
        d, _ = self.render_run([("form", {**RUN1, "not_tested": left})], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n\nRan 2 cases on /form, covering 2 of 3 acceptance criteria.\n", draft)  # BLOCKED: no Fixed
        self.assertIn(
            "\n\n**Not tested**\n\n"
            "- Out of scope: mobile\n"
            "- Not done on purpose (safety): Delete all zones\n"
            "- Not reached: History tab\n"
            "- Keyboard only: out of time\n"
            "- AC-3 has no case.\n\n**Conclusion:** ",
            draft,
        )
        self.assertIn("\n**Blocker**\n\n- AC-3 has no test case.\n", draft)
        self.assertIn("\n**Required resolution**\n\n- Add a test case for AC-3.\n", draft)

    def test_a_case_under_two_acs_is_listed_once(self):
        plan = {**PLAN1, "questions": [], "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "ac": "AC-1, AC-2"}]}
        d, _ = self.render_run([("form", RUN1)], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n- ✅ AC-1 Saves 0-130 — Met\n- ✅ AC-2 Rejects 131 — Met\n", draft)
        self.assertEqual(draft.count(" TC-2 "), 1, draft)
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        d, _ = self.render_run([("form", failed)], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertEqual(
            re.findall(r"(?m)^- ❌ TC-2 .*", draft), ["- ❌ TC-2 Reject 131 — Failed; see Failure details."]
        )
        self.assertEqual(draft.count("131 saved"), 1, draft)
        self.assertIn("\n- Acceptance criterion: AC-1 Saves 0-130; AC-2 Rejects 131\n", draft)  # its details name both
        self.assertIn(
            "- ❌ AC-1 Saves 0-130 — Not met: TC-2 failed\n- ❌ AC-2 Rejects 131 — Not met: TC-2 failed\n", draft
        )

    def test_a_kept_pass_beside_a_case_run_here_says_its_build_on_its_own_line(self):
        old = {"id": "TC-7", "ticket": "PROJ-1", "ac": "AC-1", "title": "Save 0", "route": "/form"}
        plan = {**PLAN1, "questions": [], "cases": [*PLAN1["cases"], old]}
        kept = {"id": "TC-7", "status": "PASS", "build": "1.40"}  # carry_prior kept it from build 1.40
        d, _ = self.render_run([("form", {**RUN1, "cases": [*RUN1["cases"], kept]})], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n- Total: 3\n- Passed: 3\n", draft)
        self.assertIn("\n- ✅ TC-7 Save 0 — (verified on build 1.40, not re-run on 1.42)\n", draft)
        self.assertIn("\n- ⚠️ AC-1 Saves 0-130 — Partially met: TC-7 passed on an earlier build only\n", draft)

    def test_a_case_of_no_plan_ticket_that_did_not_pass_is_named(self):
        """No verdict counts a case whose `ticket` is no plan ticket's ('PROJ-1, PROJ-2', a typo): REPORT.md's reason
        says so, and a comment that said only PASSED WITH NOTES hid a failure from its Jira reader."""
        stray = {**PLAN1["cases"][0], "id": "TC-3", "ticket": "PROJ-1, PROJ-2", "ac": "AC-1", "title": "Both"}
        plan = {**PLAN1, "questions": [], "cases": PLAN1["cases"] + [stray]}
        ran = RUN1["cases"] + [{"id": "TC-3", "status": "FAIL", "actual": "boom"}]
        d, r = self.render_run([("form", {**RUN1, "cases": ran})], plan=plan)
        self.assertIn("TC-3 failed and names no plan ticket", self.handoff(d))
        self.assertIn("- TC-3 failed but belongs to no ticket of the plan, so no verdict counts it.\n", r)
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(draft.startswith("**QA Status: PASSED** ✅\n"), draft)  # its own cases all passed
        self.assertIn(
            "\n**Other defects found (not counted against this ticket)**\n\n- TC-3 Both — Expected Saved, got boom. Not counted: its ticket is not in this plan; its link to this change was not"
            " established.\n",
            draft,
        )
        ran[-1]["status"] = "PASS"  # control: it passed, nothing to say
        d, _ = self.render_run([("form", {**RUN1, "cases": ran})], plan=plan)
        self.assertNotIn("Not counted", (d / "jira-comment.txt").read_text())

    def test_a_case_of_no_ac_is_in_the_one_list(self):
        more = [
            {**PLAN1["cases"][0], "id": i, "ac": "", "title": t} for i, t in (("TC-3", "Tab order"), ("TC-4", "Paste"))
        ]
        ran = [
            {"id": "TC-3", "status": "PASS", "actual": "In order"},
            {"id": "TC-4", "status": "BLOCKED", "notes": "No clipboard"},
        ]
        plan = {**PLAN1, "questions": [], "cases": PLAN1["cases"] + more}
        d, _ = self.render_run([("form", {**RUN1, "cases": RUN1["cases"] + ran})], plan=plan)
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn("\n- ✅ TC-3 Tab order — In order.\n- ⚠️ TC-4 Paste — No clipboard.\n", draft)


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


class JiraTemplate(Rendering):
    """jira-comment.txt for Jira Cloud's paste: one layout for a story and a Defect fix, worded for each, every part
    from the plan and run files (no agent writes any of it), a part with nothing to say left out. Its goldens are the
    five templates: a story PASSED (A) or FAILED (B, test_report_sample), a Defect fix PASSED (C) or FAILED (D), and
    BLOCKED (E). Text from a ticket or a page is escaped so it can't turn into a link or italics."""

    def comment(self, runs, plan=NO_FIX, files=None):
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=runs)
        for name, data in (files or {}).items():
            (d / name).write_bytes(data) if isinstance(data, bytes) else (d / name).write_text(data)
        self.config(releaseTemplates=[])
        report.write_report(d)
        import report_invariants  # imports support: here, not at the top

        self.assertEqual(report_invariants.written(d), [])
        return (d / "jira-comment.txt").read_text()

    def test_template_a_a_story_that_passed(self):
        self.assertEqual(
            self.comment([("form", RUN1)]),
            "**QA Status: PASSED** ✅\n\n"
            "**Environment:** qa.example\n\n"
            "**Build:** 1.42\n\n"
            "**Browser:** Chrome\n\n"
            "**Date:** 2026-11-23\n\n"
            "**Test Summary**\n\n"
            "Ran 2 cases on /form, covering 2 of 2 acceptance criteria.\n\n"
            "**Test Execution Summary**\n\n"
            "- Total: 2\n"
            "- Passed: 2\n"
            "- Failed: 0\n"
            "- Blocked: 0\n"
            "- Not Executed: 0\n\n"
            "**Acceptance criteria**\n\n"
            "- ✅ AC-1 Saves 0-130 — Met\n"
            "- ✅ AC-2 Rejects 131 — Met\n\n"
            "**Test Results**\n\n"
            "- ✅ TC-1 Save 130 — Saved.\n"
            "- ✅ TC-2 Reject 131 — Error shown.\n\n"
            "**Conclusion:** Every acceptance criterion was met and every case passed. No defect preventing acceptance was found within the tested scope; the ticket can move on.\n",
        )

    def test_template_c_a_defect_fix_that_passed(self):
        self.assertEqual(
            self.comment([("form", {**RUN1, "cases": [PASS1, PASS2]})], DEFECT),
            "**QA Status: PASSED** ✅\n\n"
            "**Environment:** qa.example\n\n"
            "**Build:** 1.42\n\n"
            "**Browser:** Chrome\n\n"
            "**Date:** 2026-11-23\n\n"
            "**Test Summary**\n\n"
            "Retested the reported defect with its original steps (TC-1). Ran 2 cases on /form, covering 1 of 1 acceptance criterion.\n\n"
            "**Test Execution Summary**\n\n"
            "- Total: 2\n"
            "- Passed: 2\n"
            "- Failed: 0\n"
            "- Blocked: 0\n"
            "- Not Executed: 0\n\n"
            "**Acceptance criteria**\n\n"
            "- ✅ AC-1 Rejects 131 with an error — Met\n\n"
            "**Test Results**\n\n"
            "- ✅ Original reported defect is no longer reproducible (TC-1) — Error shown: max 130.\n"
            "- ✅ TC-2 Save 130 still works — Saved.\n\n"
            "**Conclusion:** The original reported defect no longer reproduces and every case passed. No defect preventing acceptance was found within the tested scope; the ticket can move on.\n",
        )

    def test_template_d_a_defect_fix_whose_defect_still_reproduces(self):
        failed = {"id": "TC-1", "status": "FAIL", "actual": "131 saved, no error", "bug": "BUG-1"}
        h = core.bug_hash("/form", "131 saved")
        files = {"bugs/BUG-1.md": good_draft(h), "evidence/BUG-1.png": b"png", "evidence/TC-1.png": b"png"}
        self.assertEqual(
            self.comment([("form", {**RUN1, "cases": [failed, PASS2], "bugs": [STILL]})], DEFECT, files),
            "**QA Status: FAILED** ❌\n\n"
            "**Environment:** qa.example\n\n"
            "**Build:** 1.42\n\n"
            "**Browser:** Chrome\n\n"
            "**Date:** 2026-11-23\n\n"
            "**Test Summary**\n\n"
            "Retested the reported defect with its original steps (TC-1). Ran 2 cases on /form, covering 1 of 1 acceptance criterion.\n\n"
            "**Test Execution Summary**\n\n"
            "- Total: 2\n"
            "- Passed: 1\n"
            "- Failed: 1\n"
            "- Blocked: 0\n"
            "- Not Executed: 0\n\n"
            "**Acceptance criteria**\n\n"
            "- ❌ AC-1 Rejects 131 with an error — Not met: TC-1 failed (BUG-1)\n\n"
            "**Test Results**\n\n"
            "- ❌ Original reported defect still reproduces (TC-1) — Failed (BUG-1); see Failure details.\n"
            "- ✅ TC-2 Save 130 still works — Saved.\n\n"
            "**Failure details**\n\n"
            "**Failure: TC-1 Reported repro: save 131**\n\n"
            "- Affected component: /form\n"
            "- Acceptance criterion: AC-1 Rejects 131 with an error\n"
            "- Expected: Error shown.\n"
            "- Actual: 131 saved, no error.\n"
            "- Defect: BUG-1 (HIGH) Speed accepts 131 — not filed yet\n"
            "- Evidence: TC-1.png, BUG-1.png\n\n"
            "Steps to reproduce:\n\n"
            "1. Open /form\n"
            "2. Type 131 in Speed\n"
            "3. Click Save\n\n"
            "**Evidence:** available locally for manual attachment (not attached): TC-1.png, BUG-1.png.\n\n"
            "**Conclusion:** The original reported defect still reproduces (TC-1). Fix BUG-1, then retest TC-1.\n",
        )

    def test_template_e_a_defect_fix_blocked_before_its_repro_ran(self):
        stuck = {"id": "TC-1", "status": "BLOCKED", "notes": "The form would not load: 503 from the server"}
        run = {**RUN1, "status": "BLOCKED", "summary": "the form returned 503", "cases": [stuck]}
        self.assertEqual(
            self.comment([("form", run)], DEFECT),
            "**QA Status: BLOCKED** ⚠️\n\n"
            "**Environment:** qa.example\n\n"
            "**Build:** 1.42\n\n"
            "**Browser:** Chrome\n\n"
            "**Date:** 2026-11-23\n\n"
            "**Test Summary**\n\n"
            "No case ran to a result.\n\n"
            "**Test Execution Summary**\n\n"
            "- Total: 2\n"
            "- Passed: 0\n"
            "- Failed: 0\n"
            "- Blocked: 1\n"
            "- Not Executed: 1\n\n"
            "**Acceptance criteria**\n\n"
            "- ⚠️ AC-1 Rejects 131 with an error — Not verified: TC-1 blocked, TC-2 not run\n\n"
            "**Test Results**\n\n"
            "- ⚠️ Original reported defect could not be retested (TC-1) — The form would not load: 503 from the server.\n"
            "- ⏭️ TC-2 Save 130 still works — No result reported for /form.\n\n"
            "**Blocker**\n\n"
            "- The run on /form ended BLOCKED: the form returned 503.\n"
            "- TC-1 blocked: The form would not load: 503 from the server.\n"
            "- TC-2 not executed.\n\n"
            "**Affected scope**\n\n"
            "- AC-1 Rejects 131 with an error (not verified)\n"
            "- Cases not verified: TC-1 and TC-2\n\n"
            "**Required resolution**\n\n"
            "- Clear what stopped the run, then re-run it.\n"
            "- Resolve what blocked TC-1, then retest TC-1.\n"
            "- Run TC-2.\n\n"
            "**Conclusion:** QA verification is incomplete. Testing resumes once the blocker above is resolved.\n",
        )

    def test_a_fix_that_breaks_something_else_fails_and_says_the_defect_is_gone(self):
        broke = {"id": "TC-2", "status": "FAIL", "actual": "Error shown for 130"}
        draft = self.comment([("form", {**RUN1, "cases": [PASS1, broke]})], DEFECT)
        self.assertTrue(draft.startswith("**QA Status: FAILED** ❌\n"), draft)
        self.assertIn(
            "\n- ✅ Original reported defect is no longer reproducible (TC-1) — Error shown: max 130.\n", draft
        )
        self.assertIn(
            "\n**Conclusion:** The original reported defect no longer reproduces, but the fix fails TC-2. Fix the "
            "failures above, then retest TC-2.\n",
            draft,
        )

    def test_a_defect_fix_with_no_repro_marked_guesses_none(self):
        plan = {**DEFECT, "cases": [{k: v for k, v in c.items() if k != "category"} for c in DEFECT["cases"]]}
        draft = self.comment([("form", {**RUN1, "cases": [PASS1, PASS2]})], plan)
        self.assertNotIn("reported defect", draft)
        self.assertIn("\n**Conclusion:** Every acceptance criterion was met and every case passed.", draft)
        story = {
            **DEFECT,
            "tickets": [{**DEFECT["tickets"][0], "issue_type": "Story"}],
        }  # a story: never the repro line
        self.assertNotIn("reported defect", self.comment([("form", {**RUN1, "cases": [PASS1, PASS2]})], story))

    def test_each_verdict_maps_to_one_qa_status(self):
        failed = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}]}
        asked = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "QUESTION", "notes": "Order?"}]}
        open_q = {**NO_FIX, "questions": PLAN1["questions"]}
        drifted = {**NO_FIX, "tickets": [{**NO_FIX["tickets"][0], "drift": "AC-2 reworded"}]}
        text_acs = {**NO_FIX, "tickets": [{**NO_FIX["tickets"][0], "acs": ["Saves 0-130", "Rejects 131"]}]}
        minor = {"route": "/form", "title": "Label clipped", "severity": "LOW", "classification": "CONFIRMED"}
        for runs, plan, status, why in (
            ([("form", failed)], NO_FIX, "FAILED", ""),
            ([("form", asked)], NO_FIX, "BLOCKED", "- TC-2 inconclusive: the requirement is unclear.\n"),
            ([("form", RUN1)], open_q, "BLOCKED", "- Open blocking question Q1.\n"),
            ([("form", RUN1)], drifted, "BLOCKED", "- The requirements changed after the test plan was made.\n"),
            ([("form", RUN1)], text_acs, "BLOCKED", "- 2 acceptance criteria with no id.\n"),  # none numbered
            ([("form", {**RUN1, "bugs": [minor]})], NO_FIX, "PASSED", ""),  # a bug beside the change: listed
        ):
            with self.subTest(status=status, why=why):
                draft = self.comment(runs, plan)
                self.assertTrue(draft.startswith(f"**QA Status: {status}** "), draft)
                self.assertEqual("\n**Blocker**\n\n" in draft, bool(why), draft)
                self.assertIn(why, draft)
        draft = self.comment([("form", {**RUN1, "cases": []})], {**NO_FIX, "cases": []})
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertIn("\n- ⏭️ AC-1 Saves 0-130 — Not verified: no case\n", draft)
        self.assertIn("\n\nNo case ran.\n\n", draft)
        self.assertNotIn("Test Execution Summary", draft)  # no case: no counts to give
        self.assertIn("\n**Blocker**\n\n- No test cases.\n- AC-1 and AC-2 have no test case.\n", draft)
        self.assertIn("\n**Required resolution**\n\n- Plan and run test cases for this ticket.\n", draft)

    def test_a_failure_beside_a_block_shows_both(self):
        """A blocker never hides a failure, nor a failure a blocker: FAILED, its failure's details, and what is still
        unverified with what it needs."""
        run = {**RUN1, "cases": [{"id": "TC-1", "status": "BLOCKED", "notes": "No zone"}, RUN1["cases"][1]]}
        run["cases"][1] = {"id": "TC-2", "status": "FAIL", "actual": "131 saved"}
        draft = self.comment([("form", run)])
        self.assertTrue(draft.startswith("**QA Status: FAILED** ❌\n"), draft)
        self.assertIn("\n**Failure details**\n\n**Failure: TC-2 Reject 131**\n\n", draft)
        self.assertIn("\n**Blocker**\n\n- TC-1 blocked: No zone.\n", draft)
        self.assertIn("\n**Affected scope**\n\n- AC-1 Saves 0-130 (not verified)\n- Cases not verified: TC-1\n", draft)
        self.assertIn("\n**Required resolution**\n\n- Resolve what blocked TC-1, then retest TC-1.\n", draft)
        self.assertIn("- Total: 2\n- Passed: 0\n- Failed: 1\n- Blocked: 1\n- Not Executed: 0\n", draft)

    def test_a_blocked_case_needs_what_its_reason_says(self):
        """GLOSSARY, Block reason: Required resolution says what each reason's cases need, one line per reason."""
        cases = [
            {"id": "TC-1", "status": "BLOCKED", "notes": "create a zone", "blocked_by": "approval"},
            {"id": "TC-2", "status": "BLOCKED", "notes": "no zone with signals", "blocked_by": "setup"},
        ]
        draft = self.comment([("form", {**RUN1, "cases": cases})])
        self.assertIn(
            "\n**Blocker**\n\n- TC-1 blocked: Needs your approval: create a zone.\n"
            "- TC-2 blocked: Needs test data or setup first: no zone with signals.\n",
            draft,
        )
        self.assertIn(
            "\n**Required resolution**\n\n- Approve the change TC-1 needs, then retest TC-1.\n"
            "- Set up the test data TC-2 needs, then retest TC-2.\n",
            draft,
        )

    def test_a_failure_beside_a_run_that_ended_blocked_says_both(self):
        """A run that ended BLOCKED on another page is said beside a failure: its cases may have passed, yet the run
        stopped before it was done (found in the review of the new comment: FAILED hid it)."""
        plan = {**NO_FIX, "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        form = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "Nothing saved"}]}
        stopped = {**RUN1, "target": "/list", "status": "BLOCKED", "summary": "signed out"}
        stopped["cases"] = [{"id": "TC-2", "status": "PASS", "actual": "Error shown"}]
        draft = self.comment([("form", form), ("list", stopped)], plan)
        self.assertTrue(draft.startswith("**QA Status: FAILED** ❌\n"), draft)
        self.assertIn("\n**Blocker**\n\n- The run on /list ended BLOCKED: signed out.\n", draft)
        self.assertIn("\n**Required resolution**\n\n- Clear what stopped the run, then re-run it.\n", draft)
        draft = self.comment([("form", form), ("list", {**stopped, "status": "COMPLETED"})], plan)  # control
        self.assertNotIn("**Blocker**", draft)

    def test_each_failure_has_its_own_details(self):
        two = [{"id": "TC-1", "status": "FAIL", "actual": "Nothing saved"}, {"id": "TC-2", "status": "FAIL"}]
        draft = self.comment([("form", {**RUN1, "cases": two})])
        self.assertEqual(re.findall(r"(?m)^\*\*Failure: (TC-\d)", draft), ["TC-1", "TC-2"])
        self.assertIn("\n- Expected: Saved.\n- Actual: Nothing saved.\n", draft)
        self.assertIn(
            "\n**Failure: TC-2 Reject 131**\n\n- Affected component: /form\n- Acceptance criterion: AC-2", draft
        )
        self.assertNotIn("- Actual: \n", draft)  # TC-2 said nothing: no Actual line, never a blank one
        self.assertIn("Fix the failures above, then retest TC-1 and TC-2.", draft)

    def test_what_is_unknown_is_left_out_or_said_so(self):
        """No environment, browser or build recorded: no line invented for the first two, the build said unknown; no
        evidence file: no Evidence part; never a reproduction count (no run records one) or a `[…]` or `<…>` to fill."""
        plan = {k: v for k, v in NO_FIX.items() if k != "env"}
        run = {k: v for k, v in RUN1.items() if k not in ("build", "env")}
        draft = self.comment([("form", run)], plan)
        for absent in ("**Environment:**", "**Browser:**", "**Evidence", "Reproducib", "<", "[", "TBD"):
            self.assertNotIn(absent, draft)
        self.assertIn("\n**Build:** could not be determined\n", draft)

    def test_evidence_is_named_as_local_files_never_as_attached(self):
        files = {"evidence/TC-1.png": b"png", "evidence/TC-2-error.png": b"png"}
        draft = self.comment([("form", RUN1)], files=files)
        self.assertIn(
            "\n**Evidence:** available locally for manual attachment (not attached): TC-1.png, TC-2-error.png.\n", draft
        )
        self.assertNotIn("evidence/", draft)  # a file's name, never its path

    def test_a_retest_after_a_block_says_what_was_blocked_before(self):
        blocked = {**RUN1, "status": "BLOCKED", "summary": "signed out", "cases": [RUN1["cases"][0]]}
        d = self.rundir("2026-11-23-PROJ-1", plan=NO_FIX, runs=[("form", blocked)])
        self.config(releaseTemplates=[])
        report.write_report(d)
        self.assertIn("**QA Status: BLOCKED**", (d / "jira-comment.txt").read_text())
        self.assertNotIn("**Retest:**", (d / "jira-comment.txt").read_text())  # its own build: no earlier QA
        run_folder.run_file(d, "form").write_text(json.dumps({**RUN1, "build": "1.43"}))
        report.write_report(d)
        draft = (d / "jira-comment.txt").read_text()
        self.assertTrue(draft.startswith("**QA Status: PASSED** ✅\n"), draft)
        day = json.loads(run_folder.history(d).read_text().splitlines()[0])["date"]
        self.assertIn(
            f"\n**Retest:** QA was BLOCKED on build 1.42 ({day}); TC-2 did not pass then, passed now.\n", draft
        )

    def test_every_case_status_has_its_symbol_and_says_what_it_saw(self):
        line = lambda c, builds=("1.42",): report_jira._case_line({"id": "TC-1", "title": "Save 130", **c}, builds)
        for c, want in (
            ({"status": "PASS", "actual": "Saved"}, "Save 130 — Saved."),
            ({"status": "FAIL", "notes": "Saved anyway", "bug": "BUG-2"}, "Save 130 — Failed (BUG-2); see Failure details."),
            ({"status": "FAIL", "title": ""}, "— Failed; see Failure details."),
            ({"status": "BLOCKED", "notes": "No clipboard"}, "Save 130 — No clipboard."),
            ({"status": "BLOCKED"}, "Save 130 — No reason recorded."),
            ({"status": "BLOCKED", "blocked_by": "approval", "notes": "create a zone"}, "Save 130 — Needs your approval: create a zone."),
            ({"status": "BLOCKED", "blocked_by": "setup"}, "Save 130 — Needs test data or setup first."),
            ({"status": "BLOCKED", "blocked_by": "bug", "bug": "BUG-3", "notes": "Save crashed"}, "Save 130 — Another bug stopped it: BUG-3. Save crashed."),
            ({"status": "NOT_RUN", "route": "/list"}, "Save 130 — No result reported for /list."),
            ({"status": "NOT_RUN"}, "Save 130 — Not executed."),
            ({"status": "QUESTION"}, "Save 130 — Needs clarification."),
            ({"status": "QUESTION", "notes": "Order?"}, "Save 130 — Order?"),
        ):  # fmt: skip
            with self.subTest(c):
                self.assertEqual(line(c), f"TC-1 {want}")
        expected_got = lambda c: report_jira._expected_got({"id": "TC-1", **c})
        self.assertEqual(
            expected_got({"expected": "Error shown.", "notes": "Saved anyway"}),
            "Expected Error shown, got Saved anyway.",
        )
        self.assertEqual(expected_got({"actual": "x" * 400}), f"{'x' * 400}.")  # whole
        self.assertEqual(expected_got({"expected": "Error shown"}), "Expected Error shown.")
        kept = {"status": "BLOCKED", "kept": True, "build": "1.42", "notes": "Signed out"}
        self.assertEqual(
            line(kept, ["1.42", "unknown", "1.43"]), "TC-1 Save 130 — Signed out. (blocked on build 1.42, not re-run on 1.43)"
        )  # fmt: skip

    def test_cases_are_listed_once_in_id_order_as_the_plan_numbers_them(self):
        tenth = {**PLAN1["cases"][0], "id": "TC-10", "title": "Save 10"}
        plan = {**NO_FIX, "cases": [tenth, *PLAN1["cases"]]}
        ran = [{"id": "TC-10", "status": "FAIL"}, {"id": "TC-2", "status": "BLOCKED"}, {"id": "TC-1", "status": "PASS"}]
        draft = self.comment([("form", {**RUN1, "cases": ran})], plan)
        self.assertIn(
            "\n\n**Test Results**\n\n- ✅ TC-1 Save 130\n- ⚠️ TC-2 Reject 131 — No reason recorded.\n"
            "- ❌ TC-10 Save 10 — Failed; see Failure details.\n",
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
        draft = self.comment([("form", {**RUN1, "build": "1.43.0+2.7.1"})])
        self.assertIn("\n**Build:** 1.43.0+2.7.1\n", draft)

    def test_an_ac_no_case_covers_is_not_verified(self):
        acs = [*PLAN1["tickets"][0]["acs"], {"id": "AC-3", "text": "Shows units"}]
        plan = {**NO_FIX, "tickets": [{**NO_FIX["tickets"][0], "acs": acs}]}
        draft = self.comment([("form", RUN1)], plan)
        self.assertIn("\n- ✅ AC-2 Rejects 131 — Met\n- ⏭️ AC-3 Shows units — Not verified: no case\n", draft)
        self.assertIn("\n**Not tested**\n\n- AC-3 has no case.\n", draft)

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
        cases = [{"id": "TC-1", "status": "FAIL", "actual": "Saw [link](https://qa.example.com)\nand `err`"}]
        draft = self.comment([("form", {**RUN1, "cases": cases + RUN1["cases"][1:], "bugs": [bug]})], plan)
        self.assertIn("\n**Failure: TC-1 Check foo\\_bar \\* 2**\n", draft)
        self.assertIn(r"- Actual: Saw [link]\(https://qa.example.com) and \`err\`." "\n", draft)
        self.assertIn(r"- Saves \*all\* (LOW) — not filed yet; its link to this change was not established" "\n", draft)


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
        txt = (d / "jira-comment.txt").read_text()
        self.assertTrue(txt.startswith("**QA Status: FAILED** ❌\n"), txt)
        self.assertIn("\n- ❌ TC-2 Reject 131 — Failed (BUG-1); see Failure details.\n", txt)
        self.assertIn("\n- Defect: BUG-1 (HIGH) Speed accepts 131 — not filed yet\n", txt)
        self.assertNotIn("**Defects**", txt)  # said under the failure it caused, once
        self.assertNotIn("bugs/", txt)  # by REPORT.md's id, never its draft's path
        self.assertIn(
            f"\n\n```sh\nacli jira workitem comment create --key PROJ-1 --body-file {d / 'jira-comment.txt'}\n```\n\n",
            self.handoff(d),
        )
        self.assertNotIn("acli", r)  # never in REPORT.md
        d2, _ = self.render_run([("form", {**RUN1})], plan=PLAN1_ANSWERED)
        self.assertTrue((d2 / "jira-comment.txt").read_text().startswith("**QA Status: PASSED** ✅\n"))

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
            "\n- BUG-1 (HIGH) untitled — not filed yet; its link to this change was not established\n",
            (d / "jira-comment.txt").read_text(),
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
            "\n**Defects**\n\n- BUG-2 (LOW) t2 — not filed yet\n\n**Other defects found (not counted against this ticket)**"
            "\n\n- BUG-1 (HIGH) t1 — PROJ-55; its link to this change was not established\n",  # the draft's title, as REPORT.md says it
            (d / "jira-comment.txt").read_text(),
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
        self.assertIn("- Defect: BUG-1 (HIGH) Speed accepts 131 — PROJ-77\n", (d / "jira-comment.txt").read_text())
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

    def test_a_drafts_title_and_actual_are_searched_as_the_report_reads_them(self):
        """The duplicate search reads a draft as every reader does (bug_draft): its first `# ` line is its title and
        `## Actual behaviour` is its Actual, so their words are searched."""
        (self.d / "bugs/BUG-1.md").write_text(
            "\n# Speed accepts 131 on the zone form\n\n## Actual behaviour\nVelocity ceiling ignored.\n"
        )
        sig = jira_dups._draft_signals_map(self.d, results.load_run(self.d), skip_linked=False)["BUG-1"]
        self.assertEqual(sig.title, "Speed accepts 131 on the zone form")
        self.assertIn("velocity", sig.symptom_terms)
        self.assertIn("ceiling", sig.symptom_terms)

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

    def test_jira_conclusion_on_bug_only_failure_partial_acs_and_prior_repro(self):
        """#103 & #105: bug-only failure gets grammatical Conclusion; Partially Met ACs don't claim every AC met;
        prior-build original-defect PASS is not called Retested."""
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
        c1 = (d1 / "jira-comment.txt").read_text()
        self.assertIn("QA Status: FAILED", c1)
        self.assertNotIn(":  failed.", c1)
        self.assertNotIn("retest .", c1)
        self.assertIn("Save button crashes on reload", c1.split("**Conclusion:**")[1])

        # #105(1): PASSED ticket with Partially met ACs (carried pass from earlier build)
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
        c2 = (d2 / "jira-comment-PROJ-1.txt").read_text()
        self.assertIn("QA Status: PASSED", c2)
        self.assertIn("Partially met", c2)
        self.assertNotIn("Every acceptance criterion was met", c2)

        # #105(2): Defect fix whose original-defect repro passed only on an earlier build (prior)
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
        c3 = (d3 / "jira-comment.txt").read_text()
        self.assertNotIn("Retested the reported defect", c3)
        self.assertNotIn("no longer reproduces", c3)


if __name__ == "__main__":
    unittest.main()
