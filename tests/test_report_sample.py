"""Two sample reports, their handoffs and their Jira comments (qa_sdet.report): what each must say, not their exact text
(a wording or spacing change is free; the checks below pin what a reader relies on)."""

import json
import os
import re
import time
import unittest

import report_invariants

from support import (
    GOOD_SPEC,
    PLAN,
    ROOT,
    RUN1,
    RUN_FORM,
    RUN_LIST,
    TEMPLATES,
    Rendering,
    fenced_list_items,
    good_draft,
    loose_lists,
    png,
    section,
    spacing_problems,
)

from qa_sdet import core, md, report, report_blocks, results, run_folder


class Sample(Rendering):
    """The two-ticket fixture as two ticket folders: REPORT.md, the handoff and jira-comment.txt; each fact once."""

    PLANS = {
        "PROJ-1": {**PLAN, "title": "PROJ-1", "tickets": PLAN["tickets"][:1], "cases": PLAN["cases"][:2]},
        "PROJ-2": {**PLAN, "title": "PROJ-2", "tickets": PLAN["tickets"][1:], "cases": PLAN["cases"][2:]},
    }

    def folder(self, key, runs, files=(), plan=None):
        d = self.rundir(key, plan=plan or self.PLANS[key], runs=runs)
        noon = time.mktime((2026, 11, 23, 12, 0, 0, 0, 0, -1))  # local: the day _run_date and the history give
        for f in run_folder.run_files(d):
            os.utime(f, (noon, noon))
        for rel, body in dict(files).items():
            (d / rel).write_bytes(body if isinstance(body, bytes) else body.encode())
        report.write_report(d)
        return d, (d / "REPORT.md").read_text()

    def sample(self):
        h = core.bug_hash("/form", "Speed accepts 131")
        one = self.folder(
            "PROJ-1",
            [("form", RUN_FORM)],
            {
                "bugs/BUG-1.md": good_draft(h),
                "repro/BUG-1.spec.ts": GOOD_SPEC,
                "evidence/BUG-1.png": png(),
                "evidence/TC-2.png": png(),  # RUN_FORM's failed case: a passing one takes no image
            },
        )
        two = self.folder("PROJ-2", [("list", RUN_LIST)], {"bugs/BUG-2.md": "# Header misaligned\n"})
        return one, two

    def test_the_fixture_renders_what_a_reader_relies_on(self):
        (d1, r1), (d2, r2) = self.sample()
        # the title, then the outcome with its confidence and next step, as the Jira comment's QA Status says it
        self.assertTrue(r1.startswith("# PROJ-1 — Speed limit form\n\n"), r1)
        self.assertIn(
            "\n**FAILED** · Confidence: Medium (TC-1 has no screenshot) · Recommended: reopen\n\n"
            "Build 1.42 · https://qa.example · Chrome · 2026-11-23\n",
            r1,
        )
        self.assertIn(
            "\n**BLOCKED** · Confidence: Low (TC-4 is inconclusive) · Recommended: further investigation\n", r2
        )
        summary = section(r1, "Summary")
        self.assertIn(
            "1 of 2 cases passed and 1 failed on build 1.42. 1 of 2 acceptance criteria met. Speed accepts 131"
            " (BUG-1, HIGH), so AC-2 is not met.",
            summary,
        )  # the result in words
        self.assertIn("Needed before sign-off:\n\n- Fix BUG-1 (Speed accepts 131), then retest TC-2.\n", summary)
        # each AC one row with its cases and result; each case one row, then its block with expected and actual
        self.assertIn("| AC-2 | Rejects 131 | TC-2 | Not met: TC-2 failed (BUG-1) |", section(r1, "The ticket"))
        self.assertIn("| TC-2 | Reject 131 | AC-2 | **FAIL** | [screenshot](evidence/TC-2.png), BUG-1 |", r1)
        self.assertIn(
            "### TC-2 Reject 131 · AC-2\n\n1. Type 131\n\n**Expected:** Error shown. **Actual:** 131 saved.\n", r1
        )
        self.assertIn("**Expected:** Stable. **Actual:** inconclusive: Order of ties unspecified.", r2)
        # a defect by its draft's number, severity and classification; where, expected against actual, its evidence
        defect = section(r1, "Defects")
        self.assertTrue(
            defect.startswith("\n### BUG-1 Speed accepts 131 · HIGH · confirmed\n\nOn /form, found by TC-2 (AC-2).\n"),
            defect,
        )
        self.assertIn('- **Expected:** An error — **Oracle:** AC-2: "Rejects 131"\n- **Actual:** Saved\n', defect)
        self.assertIn(
            "Evidence: [bug draft](bugs/BUG-1.md), [screenshot](evidence/BUG-1.png), [repro spec](repro/BUG-1.spec.ts)\n",
            defect,
        )
        self.assertIn("- **Q1 (Low)** Is 0 a valid speed? Raised on /form.\n", r1)
        self.assertIn("- **Q1** What should TC-4 (Ties) expect? It came out inconclusive.\n", r2)
        self.assertEqual(
            section(r1, "Not covered"),
            "\n- Out of scope: mobile\n- Not tested: Keyboard only: out of time\n- TC-1 has no screenshot.\n",
        )
        for gone in (
            "Methodology",
            "Results Summary",
            "Supporting Evidence",
            "Recommendations",
            "Objective",
            "Root Cause",
        ):
            self.assertNotIn(gone, r1 + r2)
        # the handoff: file the bug before posting the comment, and the post is one command on the run's own file
        h1 = self.handoff(d1)
        self.assertEqual(h1.split("\n\n")[1], "❌ FAIL · build 1.42 · 2026-11-23 · 1 of 2 cases passed · 1 bug")
        todo = h1.split("## What to do")[1].split("## Bugs")[0]
        self.assertLess(todo.index("File the bug: [BUG-1](bugs/BUG-1.md)"), todo.index("Post the Jira comment"))
        self.assertIn(f"--key PROJ-1 --body-file {d1.resolve()}/jira-comment.txt", todo)
        # the filing block names the bug's hash for bug-status
        self.assertIn(f"qa-mem bug-status {core.bug_hash('/form', 'Speed accepts 131')} FILED <JIRA-KEY>", h1)
        self.assertEqual(
            self.handoff(d2).split("\n\n")[1],
            "⚠️ PASS WITH NOTES · build 1.42 · 2026-11-23 · 1 of 2 cases passed · 1 bug",
        )
        for r in (r1, r2):
            for absent in ("acli", "qa-mem", "## What to do", "possible duplicate", "## History"):
                self.assertNotIn(absent, r)
        c1, c2 = ((d / "jira-comment.txt").read_text() for d in (d1, d2))
        self.assertEqual(  # Template B: a story that failed, its failure's details and what QA did not test
            c1,
            "**QA Status: FAILED** ❌\n\n"
            "**Environment:** qa.example\n\n"
            "**Build:** 1.42\n\n"
            "**Browser:** Chrome\n\n"
            "**Date:** 2026-11-23\n\n"
            "**Test Summary**\n\n"
            "Ran 2 cases on /form, covering 2 of 2 acceptance criteria.\n\n"
            "**Test Execution Summary**\n\n"
            "- Total: 2\n"
            "- Passed: 1\n"
            "- Failed: 1\n"
            "- Blocked: 0\n"
            "- Not Executed: 0\n\n"
            "**Acceptance criteria**\n\n"
            "- ✅ AC-1 Saves 0-130 — Met\n"
            "- ❌ AC-2 Rejects 131 — Not met: TC-2 failed (BUG-1)\n\n"
            "**Test Results**\n\n"
            "- ✅ TC-1 Save 130 — Saved.\n"
            "- ❌ TC-2 Reject 131 — Failed (BUG-1); see Failure details.\n\n"
            "**Failure details**\n\n"
            "**Failure: TC-2 Reject 131**\n\n"
            "- Affected component: /form\n"
            "- Acceptance criterion: AC-2 Rejects 131\n"
            "- Expected: Error shown.\n"
            "- Actual: 131 saved.\n"
            "- Defect: BUG-1 (HIGH) Speed accepts 131 — not filed yet\n"
            "- Evidence: TC-2.png, BUG-1.png\n\n"
            "Steps to reproduce:\n\n"
            "1. Type 131\n\n"
            "**Evidence:** available locally for manual attachment (not attached): TC-2.png, BUG-1.png.\n\n"
            "**Not tested**\n\n"
            "- Out of scope: mobile\n"
            "- Keyboard only: out of time\n\n"
            "**Conclusion:** The ticket does not meet its requirements: TC-2 failed. Fix BUG-1, then retest TC-2.\n",
        )
        self.assertEqual(  # Template E: blocked by an inconclusive case, as REPORT.md's Questions numbers it
            c2,
            "**QA Status: BLOCKED** ⚠️\n\n"
            "**Environment:** qa.example\n\n"
            "**Build:** 1.42\n\n"
            "**Browser:** Chrome\n\n"
            "**Date:** 2026-11-23\n\n"
            "**Test Summary**\n\n"
            "Ran 2 cases on /list, covering 1 of 1 acceptance criterion.\n\n"
            "**Test Execution Summary**\n\n"
            "- Total: 2\n"
            "- Passed: 1\n"
            "- Failed: 0\n"
            "- Blocked: 1\n"
            "- Not Executed: 0\n\n"
            "**Acceptance criteria**\n\n"
            "- ⚠️ AC-1 Sorted by date — Needs answer: Q1 (TC-4)\n\n"
            "**Test Results**\n\n"
            "- ✅ TC-3 Sort\n"
            "- ⚠️ TC-4 Ties — Order of ties unspecified.\n\n"
            "**Blocker**\n\n"
            "- TC-4 inconclusive: the requirement is unclear.\n\n"
            "**Affected scope**\n\n"
            "- AC-1 Sorted by date (requires clarification)\n"
            "- Cases not verified: TC-4\n\n"
            "**Required resolution**\n\n"
            "- Answer the questions below, then retest TC-4.\n\n"
            "**Other defects found (not counted against this ticket)**\n\n"
            "- BUG-2 (LOW) Header misaligned — not filed yet; its link to this change was not established\n\n"
            "**Open questions**\n\n"
            "- Q1 What should TC-4 (Ties) expect?\n\n"
            "**Conclusion:** QA verification is incomplete. Testing resumes once the blocker above is resolved.\n",
        )
        self.assertEqual(sorted(p.name for p in d1.glob("jira-comment*")), ["jira-comment.txt"])  # no .md twin
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn("| [PROJ-1 — Speed limit form](PROJ-1/REPORT.md) | ticket | PROJ-1 ❌ FAIL | 1 |", idx)

    def test_every_sample_validates(self):
        for d, _ in self.sample():
            rep = report._gather(d, core.config(), results.load_run(d))
            text = (d / "REPORT.md").read_text()
            self.assertEqual(report.validate_report_artifacts(rep, text, rep.drafts, rep.evidence), [], d.name)
            self.assertEqual(report_invariants.written(d), [], d.name)

    def every_kind(self):
        """The sample's two ticket folders, then a two-ticket folder (two comments to post, two bugs to file), an
        exploration's and a plan's: [(REPORT.md, the handoff)]."""
        (d1, r1), (d2, r2) = self.sample()
        both = self.rundir(plan=PLAN, runs=[("form", RUN_FORM), ("list", RUN_LIST)])
        (both / "bugs/BUG-1.md").write_text(good_draft(core.bug_hash("/form", "Speed accepts 131")))
        (both / "bugs/BUG-2.md").write_text("# Header misaligned\n")
        report.write_report(both)
        explore = self.rundir("2026-11-24-form", runs=[("form", {**RUN_FORM, "mode": "explore", "cases": []})])
        plan_only = self.rundir("2026-11-24-plan", plan={**PLAN, "kind": "plan", "questions": ["Units?"]})
        report.write_report(plan_only)  # its plan-stage Jira comments too
        return [(r1, self.handoff(d1)), (r2, self.handoff(d2))] + [
            (report.render_report(d), self.handoff(d)) for d in (both, explore, plan_only)
        ]

    def test_one_id_form_in_every_rendered_sample(self):
        """`TC-1`, `AC-1`, `Q1`, `IMP-1`, `BUG-1` wherever a person reads one: no zero-padded id, no `E-nnn` evidence
        id and no `F-nnn` finding id in REPORT.md, the handoff or a Jira comment."""
        texts = [t for pair in self.every_kind() for t in pair]
        comments = list((self.proj / "qa-out").rglob("jira-comment*.txt"))
        self.assertGreaterEqual(len(comments), 5)  # the plan's too
        for text in texts + [p.read_text() for p in comments]:
            self.assertNotRegex(text, r"\b(?:TC|AC|IMP)-0|\bQ-\d|\b[EF]-\d")

    def test_a_question_shows_its_id_and_rank_once(self):
        """Found reading a report: `Q-001`, then `Q1 [HIGH]` in its text, then `Open (High)`."""
        plan = {**self.PLANS["PROJ-1"], "questions": ["Q1 [HIGH] Is 0 a valid speed?", "Units?"]}
        _, r = self.folder("PROJ-1", [("form", {**RUN_FORM, "questions": []})], plan=plan)
        qs = section(r, "Questions")
        self.assertEqual(qs.strip(), "- **Q1 (High)** Is 0 a valid speed?\n- **Q2 (Low)** Units?")
        self.assertEqual((r.count("Is 0 a valid speed?"), r.count("[HIGH]")), (1, 0))

    def test_a_bug_with_no_draft_goes_by_its_title(self):
        known = {k: v for k, v in RUN_FORM["bugs"][0].items() if k not in ("draft_path", "evidence", "annotated")}
        run = {
            **RUN_FORM,
            "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "61e2ff0fb387"}],
            "bugs": [{**known, "hash": "61e2ff0fb387"}],
        }
        _, r = self.folder("PROJ-1", [("form", run)])
        self.assertIn(
            "\n### Speed accepts 131 · HIGH · confirmed\n\nOn /form, found by TC-2 (AC-2), known bug 61e2ff0fb387, seen again.\n",
            r,
        )
        self.assertIn("| **FAIL** | Speed accepts 131 |", r)  # the case that found it names it

    def test_every_heading_table_fence_and_fold_has_blank_lines_around_it(self):
        for text in (t for pair in self.every_kind() for t in pair):
            self.assertEqual(spacing_problems(text), [], text)
            self.assertNotIn("\n\n\n", text)

    def test_a_command_block_follows_its_list_and_the_list_renders_tight(self):
        """A fenced block inside one item (Post the Jira comment, File it) needs blank lines around it, and a renderer
        showed the whole list loose. REPORT.md holds no command block at all."""
        kinds = self.every_kind()
        handoffs = [h for _, h in kinds]
        said = [
            (
                t.count(" — run the block below"),
                t.count(" — run its line in the block below"),
                t.count("File it: run the"),
            )
            for t in handoffs
        ]  # (comments to post, ones beside another ticket's, bugs to file)
        self.assertEqual(said, [(1, 0, 1), (1, 0, 1), (0, 2, 2), (0, 0, 0), (0, 0, 0)])
        # one per list, none empty; the plan's two optional comments in one block of their own
        self.assertEqual([t.count("```sh\n") for t in handoffs], [2, 2, 3, 0, 1])
        self.assertEqual([r.count("```") for r, _ in kinds], [0] * 5)
        texts = [t for pair in kinds for t in pair]
        for text in texts:
            self.assertEqual(fenced_list_items(text), [], text)
        loose = [loose_lists(text) for text in texts]
        if None in loose:
            self.skipTest("markdown-it-py is not installed (a dev-only package)")
        self.assertEqual(loose, [[]] * len(texts))

    def test_a_long_actual_is_shown_whole_once_in_the_report_and_once_in_the_comment(self):
        long = "The form saved 131 km/h and showed 'Saved'; " * 9 + "after a reload the field still shows 131."
        self.assertGreater(len(long), 400)
        run = {**RUN_FORM, "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "actual": long}]}
        d, r = self.folder("PROJ-1", [("form", run)])
        comment = (d / "jira-comment.txt").read_text()
        self.assertEqual((section(r, "Test cases").count(long), comment.count(long)), (1, 1))
        self.assertIn(f"\n- Actual: {long}\n", comment)  # never cut
        self.assertNotIn("…", r + comment)

    def test_the_comment_lists_a_bug_once_by_its_report_id_and_no_path(self):
        (d1, _), (d2, _) = self.sample()
        for d, n, where in (
            (d1, 1, "- Defect: "),
            (d2, 2, "**Other defects found (not counted against this ticket)**\n\n- "),
        ):
            comment = (d / "jira-comment.txt").read_text()
            self.assertEqual(comment.count(f"BUG-{n} ("), 1, comment)  # a case's BUG-1 is no Jira key
            self.assertRegex(comment, r"\n- \S+ TC-[1-9] ")  # a case goes by the id the plan gives it
            self.assertIn(f"{where}BUG-{n} (", comment)  # a bug by REPORT.md's id: under its failure, or found beside
            self.assertNotRegex(comment, r"bugs/|/qa-out/|&lt;|<[A-Za-z]")
        jira = {**RUN_FORM, "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "BUG-1, PROJ-55"}]}
        d, r = self.folder("PROJ-1", [("form", jira)])
        self.assertIn(
            "\n- Defect: BUG-1 (HIGH) Speed accepts 131 — not filed yet\n- Defect: PROJ-55\n",
            (d / "jira-comment.txt").read_text(),
        )
        self.assertIn(
            "| **FAIL** | [screenshot](evidence/TC-2.png), BUG-1, PROJ-55 |", r
        )  # its bug and the Jira key it names
        # a Jira key as written: `proj-55` is none (the reports upper-cased it into one)
        lower = {**RUN_FORM, "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "BUG-1, proj-55"}]}
        d, r = self.folder("PROJ-1", [("form", lower)])
        self.assertIn(
            "\n- Defect: BUG-1 (HIGH) Speed accepts 131 — not filed yet\n- Evidence: ",
            (d / "jira-comment.txt").read_text(),
        )
        self.assertIn("| **FAIL** | [screenshot](evidence/TC-2.png), BUG-1 |", r)

    def test_a_case_names_its_draft_in_any_case(self):
        """`bug-1` in a case's `bug` names BUG-1 for every reader: the audit read it, results.case_bugs did not, so the
        bug had no case that found it."""
        run = {**RUN_FORM, "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "bug-1"}]}
        d, r = self.folder("PROJ-1", [("form", run)])
        self.assertIn("On /form, found by TC-2 (AC-2).", r)
        self.assertIn("| **FAIL** | BUG-1 |", r)  # was the text `bug-1`
        self.assertIn("- Page /form · found by TC-2 (AC-2)", self.handoff(d))

    def test_a_bugs_hash_reads_alike_in_every_output(self):
        """A re-sighted bug's `hash` names a known bug's hash, a Jira key or nothing, and REPORT.md, the Jira comment
        and the handoff say the same: `n/a` is no "known bug n/a", and `CAFE-12` is that Jira key, never hash `cafe`."""
        known = {k: v for k, v in RUN_FORM["bugs"][0].items() if k not in ("draft_path", "evidence", "annotated")}
        for raw, label in (("61e2ff0fb387", "known bug 61e2ff0fb387"), ("CAFE-12", "CAFE-12 (Jira)"), ("n/a", "")):
            with self.subTest(raw=raw):
                d, r = self.folder("PROJ-1", [("form", {**RUN_FORM, "bugs": [{**known, "hash": raw}]})])
                comment, h = (d / "jira-comment.txt").read_text(), self.handoff(d)
                self.assertIn("### " + " ".join(x for x in (label, "Speed accepts 131 (HIGH, CONFIRMED)") if x), h)
                self.assertNotRegex(r + comment + h, r"known bug (n/a|CAFE|cafe)|\bcafe\b")
                if raw == "CAFE-12":  # in Jira already: nothing to file, and the news goes on that key
                    self.assertIn("\n- Speed accepts 131 (HIGH) — CAFE-12\n", comment)
                    self.assertIn("Comment on CAFE-12 (already in Jira): CAFE-12 (Jira) Speed accepts 131 (HIGH)", h)
                    self.assertIn("On /form, in Jira as CAFE-12.", r)
                else:
                    ref = f"{label}, " if label else ""
                    self.assertIn(f"\n- Speed accepts 131 (HIGH) — {ref}not filed yet\n", comment)
                    self.assertIn(
                        f"On /form, {ref}seen again."
                        if label
                        else "### Speed accepts 131 · HIGH · confirmed\n\nOn /form.",
                        r,
                    )

    def test_the_comment_names_a_known_bug_by_its_hash(self):
        """Found live: a case said "Known bug 61e2ff0fb387" and the Bug line gave a title only: nothing tied the two,
        or the line to REPORT.md's `known bug 61e2ff0fb387`."""
        known = {k: v for k, v in RUN_FORM["bugs"][0].items() if k not in ("draft_path", "evidence", "annotated")}
        run = {
            **RUN_FORM,
            "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "61e2ff0fb387"}],
            "bugs": [{**known, "hash": "61e2ff0fb387"}],
        }
        d, r = self.folder("PROJ-1", [("form", run)])
        self.assertIn("known bug 61e2ff0fb387", r)
        comment = (d / "jira-comment.txt").read_text()
        self.assertIn("\n- Defect: Speed accepts 131 (HIGH) — known bug 61e2ff0fb387, not filed yet\n", comment)

    def test_a_question_case_whose_question_is_listed_is_one_thing_to_do(self):
        """Found live: an explorer marked a case QUESTION and wrote its question in `questions`: What to do said twice
        to answer it, once by its text and once by its case."""
        todo = lambda h: h.split("## What to do")[1].split("\n## ")[0]
        for asked in ("TC-4: do ties keep the order they were added in?", "Order of ties unspecified: which is first?"):
            with self.subTest(asked=asked):
                self.n = getattr(self, "n", 0) + 1
                d = self.rundir(
                    f"PROJ-2-{self.n}", plan=self.PLANS["PROJ-2"], runs=[("list", {**RUN_LIST, "questions": [asked]})]
                )
                report.write_report(d)
                steps = todo(self.handoff(d))
                self.assertIn(f"Answer: {asked}", steps)
                self.assertNotIn("Answer the question TC-4 raised", steps)
                qs = section((d / "REPORT.md").read_text(), "Questions")
                self.assertEqual(len(re.findall(r"(?m)^- \*\*Q\d+", qs)), 1)  # one question, not the case again
        d, r = self.folder("PROJ-2", [("list", {**RUN_LIST, "questions": ["Is the header fixed?"]})])
        self.assertIn(
            "Answer the question TC-4 raised: see Questions in REPORT.md.", todo(self.handoff(d))
        )  # both stand
        self.assertEqual(re.findall(r"(?m)^- \*\*(Q\d+)", section(r, "Questions")), ["Q1", "Q2"])

    def test_no_comment_holds_a_placeholder(self):
        """Release names and the Fixed note only when known; an unknown build said in words; never `<…>` to fill in."""
        quiet = json.loads(json.dumps(self.PLANS["PROJ-1"]))
        quiet["tickets"][0].pop("plan")
        for templates, fix, build in ((None, None, "unknown"), (TEMPLATES, None, ""), (TEMPLATES, "3.5", "1.42")):
            with self.subTest(templates=templates, fix=fix, build=build):
                self.config(**({"releaseTemplates": templates} if templates else {}))
                plan = {
                    **quiet,
                    "tickets": [{**quiet["tickets"][0], "fix_version": fix, "fixed_note": fix and "No 131."}],
                }
                for cases in (RUN1["cases"], RUN_FORM["cases"]):
                    run = {**RUN_FORM, "build": build, "cases": cases, "bugs": []}
                    d, r = self.folder("PROJ-1", [("form", run)], plan=plan)
                    comment = (d / "jira-comment.txt").read_text()
                    self.assertNotRegex(comment, r"<[A-Za-z]", comment)
                    self.assertEqual(" (Release-A-3.5.0, Release-B-3.5.0)\n" in comment, bool(fix), comment)
                    self.assertEqual(" Fixed: No 131.\n" in comment, bool(fix) and cases is RUN1["cases"], comment)
                    if build != "1.42":
                        self.assertTrue(comment.startswith("**QA Status: "), comment)
                        self.assertIn("\n**Build:** could not be determined\n", comment)
                        self.assertIn("The build is unknown in this run: confirm", self.handoff(d))
                        self.assertIn("\nBuild Unknown · ", r)
                        self.assertIn("The build under test is unknown", r)

    def test_a_history_of_this_run_alone_is_left_to_the_status_line(self):
        """Its one row said again what the status line says: the table shows once an earlier run is in it. The history
        is the handoff's: REPORT.md is this run's."""
        d, r = self.folder("PROJ-1", [("form", RUN_FORM)])
        self.assertEqual(len(run_folder.history(d).read_text().splitlines()), 1)
        h = self.handoff(d)
        self.assertNotIn("## History", h + r)
        self.assertIn("❌ FAIL · build 1.42 · 2026-11-23 · 1 of 2 cases passed · 1 bug\n", h)  # what its row said
        row = lambda date, build: json.dumps(
            {"date": date, "build": build, "ticket": "PROJ-1", "verdict": "FAIL", "cases": {}, "bugs": 1}
        )
        for date, build in (("2026-11-23", "1.41"), ("2026-11-22", "1.42")):  # another build, or another day
            with self.subTest(date=date, build=build):
                run_folder.history(d).write_text(row(date, build) + "\n")
                h = self.handoff(d)  # its one row is no line of this run: shown
                self.assertIn(
                    f"## History\n\n| Date | Build | Verdict | Cases | Bugs |\n|---|---|---|---|---|\n| {date} | {build} |",
                    h,
                )
                report.write_report(d)  # this run's line added below the earlier one: both shown
                rows = [x for x in self.handoff(d).splitlines() if x.startswith("| 2026")]
                self.assertEqual([x.split(" | ")[:2] for x in rows], [["| 2026-11-23", "1.42"], [f"| {date}", build]])
                self.assertNotIn("## History", (d / "REPORT.md").read_text())
        run_folder.history(d).unlink()
        d, r = self.folder("PROJ-1", [("form", RUN_FORM), ("again", {**RUN_FORM, "build": "1.43"})])
        self.assertEqual(json.loads(run_folder.history(d).read_text())["build"], "1.42, 1.43")  # every build
        self.assertNotIn("## History", self.handoff(d))  # still this run's line alone

    def test_history_rows_newest_first_and_earlier_bugs_this_run_did_not_see(self):
        d = self.rundir("PROJ-1", plan=self.PLANS["PROJ-1"])
        lines = [
            {
                "date": "2026-11-20",
                "build": "1.40",
                "ticket": "PROJ-1",
                "verdict": "FAIL",
                "cases": {"pass": 0, "fail": 2, "other": 0},
                "bugs": 2,
            },
            {
                "date": "2026-11-22",
                "build": "1.41",
                "ticket": "PROJ-1",
                "verdict": "BLOCKED",
                "cases": {"pass": 1, "fail": 0, "other": 1},
                "bugs": 0,
            },
            {"date": "2026-11-22", "build": "1.41", "ticket": "PROJ-9", "verdict": "PASS", "cases": {}, "bugs": 0},
        ]
        run_folder.history(d).write_text("".join(json.dumps(x) + "\n" for x in lines))
        (d / "bugs/BUG-3.md").write_text("# Old title\n")
        run = {
            **RUN_FORM,
            "build": "1.42",
            "bugs": [],
            "cases": [{**RUN_FORM["cases"][0]}, {"id": "TC-2", "status": "PASS"}],
        }
        d, r = self.folder("PROJ-1", [("form", run)])
        h = self.handoff(d)
        history = h.split("## History\n\n", 1)[1]
        rows = [x for x in history.splitlines() if x.startswith("| 2026")]
        self.assertEqual(
            rows,
            [
                "| 2026-11-23 | 1.42 | ✅ PASS | 2 passed, 0 failed, 0 other | 0 |",
                "| 2026-11-22 | 1.41 | ⛔ BLOCKED | 1 passed, 0 failed, 1 other | 0 |",
                "| 2026-11-20 | 1.40 | ❌ FAIL | 0 passed, 2 failed, 0 other | 2 |",
            ],
        )  # this run's line first, another ticket's left out
        self.assertIn(
            "Earlier bugs this run did not see (no verdict counts them; file one if it still applies):\n\n"
            "- [BUG-3](bugs/BUG-3.md) Old title\n",
            history,
        )
        self.assertNotIn("BUG-3", h.split("## History")[0])  # no verdict counts it: not something to file now
        self.assertNotIn("Old title", r)  # nor a finding of this run
        run_folder.history(d).unlink()
        (d / "bugs/BUG-3.md").unlink()
        self.assertNotIn("## History", self.handoff(d))  # no file and no earlier draft: no section

    # ---------- #12 §9: REPORT.md in the app's words: no code, each fact once, nothing claimed that did not happen
    IMPACT_PLAN = json.loads((ROOT / "tests/fixture-impact/runs-v0.62.0-1-plan.json").read_text())

    def impact(self, runs=(), kind="plan"):
        """The traced fixture plan (tests/fixture-impact), rendered as a plan, or as a ticket run with `runs`."""
        d = self.rundir(f"impact-{kind}-{len(runs)}", plan={**self.IMPACT_PLAN, "kind": kind}, runs=runs)
        report.write_report(d)
        return d, (d / "REPORT.md").read_text()

    def impact_run(self):
        said = {"TC-4": ("FAIL", "Badge reads Pattern 3"), "TC-5": ("BLOCKED", "The schedule page did not load")}
        said |= {"TC-6": ("NOT_RUN", ""), "TC-7": ("QUESTION", "South starts at Plan: is that its own earlier choice?")}
        cases = [
            {
                "id": c["id"],
                "status": said.get(c["id"], ("PASS",))[0],
                "actual": said.get(c["id"], ("", "As expected"))[1],
            }
            for c in self.IMPACT_PLAN["cases"]
        ]
        run = {
            **RUN_FORM,
            "target": "/agency/signals.html",
            "cases": cases,
            "bugs": [],
            "questions": [],
            "not_tested": [],
        }
        return self.impact([("signals", run)], kind="ticket")

    def test_no_report_names_code(self):
        """No source file or path, run-folder data, revision or command; the traced plan's code names stay in it."""
        texts = [r for r, _ in self.every_kind()] + [self.impact()[1], self.impact_run()[1]]
        for text in texts:
            said = re.sub(
                r"\]\([^)]*\)", "]", text
            )  # a link's target is a file of the run folder (repro/BUG-1.spec.ts)
            self.assertEqual([m.group(0) for m in report_invariants.CODE_WORDS_RE.finditer(said)], [], text)
        for text in texts[-2:]:
            for code in ("terms.jsx", "patternName", "describeSlot", "main.js", "consumers.json"):
                self.assertNotIn(code, text)

    def test_a_plan_claims_no_result(self):
        d, r = self.impact()
        self.assertEqual(r.split("\n\n")[1], "**Not tested yet** · test plan ready, 9 cases")
        for word in ("Passed", "Failed", "PASS", "Confidence", "Recommended", "Met", "Verified"):
            self.assertNotRegex(r, rf"\b{word}\b")
        self.assertIn("Nothing has run yet.", section(r, "Summary"))
        self.assertTrue(section(r, "Not covered").startswith("\n- Nothing has run yet.\n"))
        self.assertEqual(report_invariants.written(d), [])

    def test_each_affected_location_is_its_own_row_with_its_own_result(self):
        for d, r in (self.impact(), self.impact_run()):
            rows = report_invariants._rows(section(r, "Affected locations"), "Page")
            self.assertEqual(len(rows), len(self.IMPACT_PLAN["impact_map"]))
            self.assertEqual(report_invariants.written(d), [])
        results_of = [row[-1] for row in rows]
        self.assertEqual(
            results_of,
            [
                "Verified",
                "**Failed: TC-4 failed**",
                "**Failed: TC-4 failed**",
                "**Failed: TC-4 failed**",
                "**Failed: TC-4 failed**",
                "Blocked: TC-5 blocked",
                "Not verified: TC-6 not run",
            ],
        )
        self.assertIn("1 of 7 verified.", section(r, "Affected locations"))

    def test_an_unsure_case_is_never_met_and_says_why(self):
        _, r = self.impact_run()
        acs = {row[0]: row[-1] for row in report_invariants._rows(section(r, "The ticket"), "AC")}
        self.assertEqual(acs["AC-2"], "Not met: TC-4 failed")
        self.assertEqual(acs["AC-3"], "Requires clarification: Q4 (TC-7 inconclusive)")
        self.assertEqual(acs["AC-1"], "Met")
        cases = section(r, "Test cases")
        self.assertIn("**Actual:** blocked: The schedule page did not load.", cases)
        self.assertIn("**Actual:** not run, no reason recorded.", cases)
        self.assertIn("**Actual:** inconclusive: South starts at Plan: is that its own earlier choice?", cases)
        self.assertIn("- TC-5 was blocked.\n- TC-6 was not run.\n", section(r, "Not covered"))

    def test_each_criterion_expectation_and_question_is_said_once(self):
        for _, r in (self.impact(), self.impact_run()):
            plain = r.replace("\\", "")
            for ac in self.IMPACT_PLAN["tickets"][0]["acs"]:
                self.assertEqual(plain.count(ac["text"]), 1, ac["text"])
            for c in self.IMPACT_PLAN["cases"]:
                self.assertEqual(plain.count(f"**Expected:** {c['expected']}"), 1, c["id"])
                self.assertEqual(plain.count(c["expected"]), 1, c["id"])
            for q in self.IMPACT_PLAN["questions"]:
                text = q if isinstance(q, str) else q["text"]
                self.assertLessEqual(plain.count(results.question_said({"text": text})), 1, text)

    def test_no_boilerplate(self):
        for r in [r for r, _ in self.every_kind()] + [self.impact()[1], self.impact_run()[1]]:
            self.assertEqual(report_invariants.BOILERPLATE_RE.findall(r), [], r)

    # ---------- #12 §4 and §9: the Jira comment, after a run and before one
    def comments(self):
        """[(REPORT.md, {comment file name: text}, ran)] of every sample kind with a comment: the two ticket folders, the
        two-ticket folder, the plan folder, the traced plan and its run."""
        self.every_kind()
        out = []
        for d in sorted(p.parent for p in (self.proj / "qa-out").rglob("REPORT.md")):
            drafts = {p.name: p.read_text() for p in d.glob("jira-comment*.txt")}
            if drafts:
                out.append(((d / "REPORT.md").read_text(), drafts, bool(list(run_folder.run_files(d)))))
        for d, r in (self.impact(), self.impact_run()):
            out.append((r, report_invariants.drafts_of(d), bool(results.load_run(d).runs)))
        self.assertEqual([ran for *_, ran in out].count(False), 2, out)  # the plan folder's and the traced plan's
        return out

    def test_a_plan_gets_a_comment_with_no_verdict(self):
        d, _ = self.impact()
        comment = (d / "jira-comment.txt").read_text()
        self.assertTrue(
            comment.startswith("**QA Status:** Not tested yet — test plan ready\n\n9 cases cover "), comment
        )
        self.assertIn("5 of 5 acceptance criteria and 7 of 7 affected locations", comment)
        self.assertIn(
            ": Signals list (Running column badge); Intersection detail (Running badge next to", comment
        )  # by page
        qs = comment.split("**Questions before testing**\n\n")[1]
        self.assertEqual([ln[:9] for ln in qs.splitlines()], ["- Q1 (Hig", "- Q2 (Hig"])  # blocking and high only
        self.assertIn(" Until answered: Role comes from ?role=; admin is the default.\n", qs)
        self.assertNotIn("Q3", comment)
        self.assertEqual((self.proj / "qa-out" / "impact-plan-0" / "jira-comment.txt").read_text(), comment)
        h = self.handoff(self.proj / "qa-out" / "impact-plan-0")
        self.assertNotIn("Post the Jira comment", h)  # no verdict to post
        self.assertIn("Optional: the test plan's Jira comment, [jira-comment.txt](jira-comment.txt),", h)
        self.assertIn("acli jira workitem comment create --key PROJ-1234 --body-file ", h)
        analysis = self.rundir("PROJ-1", plan={**self.PLANS["PROJ-1"], "kind": "analysis", "cases": []})
        report.write_report(analysis)
        self.assertEqual(list(analysis.glob("jira-comment*")), [])  # an analysis has no plan to announce
        self.assertNotIn("acli", self.handoff(analysis))

    def test_a_plan_comment_holds_no_verdict_word(self):
        for _, drafts, ran in self.comments():
            for name, text in drafts.items():
                if not ran:
                    self.assertRegex(text, r"\A\*\*QA Status:\*\* Not tested yet — test plan ready\n", name)
                    self.assertNotRegex(text, r"\b(?:Passed|Failed|Blocked|Inconclusive|PASS|FAIL)\b", text)

    def test_a_comment_lists_every_case_it_ran_and_names_the_places_it_verified(self):
        """What QA did, not only what failed: each case of the ticket is a line of Tested, passes too, and the verified
        affected locations are named, not only counted."""
        d, _ = self.impact_run()
        cases = results.folder_results(d, results.load_run(d)).cases
        self.assertGreater(sum(c["status"] == "PASS" for c in cases), 1)
        comment = (d / "jira-comment.txt").read_text()
        tested = comment.split("\n**Test Results**\n\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(
            [x.split(" ", 3)[2] for x in tested.splitlines()],
            [c["id"] for c in sorted(cases, key=report_blocks.case_sort_key)],
        )
        self.assertRegex(comment, r"\*\*Affected locations:\*\* 1 of 7 verified: [^.\n]+\. Failed: ")
        self.assertIn("Blocked: Schedule, Weekday schedule list (TC-5 blocked)", comment)

    def test_a_comment_asks_no_question_report_md_lacks(self):
        """Every blocking or high question a comment lists is REPORT.md's, by the same Qn and text; no low one."""
        for r, drafts, _ in self.comments():
            plain = r.replace("\\", "")
            for text in drafts.values():
                for qid, rank, said in re.findall(
                    r"(?m)^- (Q\d+) (?:\((\w+)\) )?(.+?)(?: (?:Tested as|Until answered): .*)?$", text
                ):
                    self.assertIn(rank, ("Blocking", "High", ""), text)
                    tag = r"(?:, [A-Z]+-\d+)?" if rank else r"(?: \([A-Z]+-\d+\))?"  # beside others, its ticket
                    head = rf"\*\*{qid}" + (rf" \({rank}{tag}\)" if rank else tag) + r"\*\* "
                    self.assertRegex(plain, head + re.escape(said.replace("\\", "")), text)

    def test_no_comment_names_code(self):
        for _, drafts, _ in self.comments():
            for text in drafts.values():
                said = re.sub(r"\]\([^)]*\)", "]", text)
                self.assertEqual(md.code_names(said), [], text)
                self.assertEqual([m.group(0) for m in report_invariants.CODE_WORDS_RE.finditer(said)], [], text)


if __name__ == "__main__":
    unittest.main()
