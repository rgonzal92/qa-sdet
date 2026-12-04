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
    RUN1,
    RUN_FORM,
    RUN_LIST,
    TEMPLATES,
    Rendering,
    fenced_list_items,
    good_draft,
    loose_lists,
    section,
    spacing_problems,
)

from qa_sdet import core, report, results


class Sample(Rendering):
    """The two-ticket fixture as two ticket folders: REPORT.md, the handoff and jira-comment.txt; each fact once."""

    PLANS = {
        "PROJ-1": {**PLAN, "title": "PROJ-1", "tickets": PLAN["tickets"][:1], "cases": PLAN["cases"][:2]},
        "PROJ-2": {**PLAN, "title": "PROJ-2", "tickets": PLAN["tickets"][1:], "cases": PLAN["cases"][2:]},
    }

    def folder(self, key, runs, files=(), plan=None):
        d = self.rundir(key, plan=plan or self.PLANS[key], runs=runs)
        noon = time.mktime((2026, 11, 23, 12, 0, 0, 0, 0, -1))  # local: the day _run_date and the history give
        for f in (d / ".data").glob("run-*.json"):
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
                "evidence/BUG-1.png": b"png",
                "evidence/TC-2.png": b"png",  # RUN_FORM's failed case: a passing one takes no image
            },
        )
        two = self.folder("PROJ-2", [("list", RUN_LIST)], {"bugs/BUG-2.md": "# Header misaligned\n"})
        return one, two

    def test_the_fixture_renders_what_a_reader_relies_on(self):
        (d1, r1), (d2, r2) = self.sample()
        # the outcome first, as the Jira comment's QA Status says it, with what was tested
        self.assertIn("| Outcome | Failed |", r1)
        self.assertIn("| Outcome | Inconclusive |", r2)
        self.assertIn("Outcome: **Failed** (1/2 test cases passed) — TC-2 failed (AC-2); BUG-1 HIGH.", r1)
        # cross-references: the Results row names the AC, its finding and its image; the finding its evidence
        self.assertIn(
            "| TC-2 | [AC-2] Reject 131 | AC-2 | Error shown | 131 saved | FAIL | [screenshot](evidence/TC-2.png), BUG-1 |",
            r1,
        )
        self.assertIn(
            "- **Evidence:** [bug draft](bugs/BUG-1.md), [screenshot](evidence/BUG-1.png), [repro spec](repro/BUG-1.spec.ts)\n",
            r1,
        )
        self.assertIn("### BUG-1 — Speed accepts 131\n", r1)  # a bug goes by its draft's number
        self.assertEqual(
            re.findall(r"(?m)^\| .+? \| \[(.+?)\]\(", section(r1, "Supporting Evidence")),
            ["evidence/TC-2.png", "bugs/BUG-1.md", "evidence/BUG-1.png", "repro/BUG-1.spec.ts"],
        )
        self.assertIn("| TC-4 | [AC-1] Ties | AC-1 | Stable | Order of ties unspecified | INCONCLUSIVE | — |", r2)
        self.assertIn("### Q1\n\n- **Question:** Is 0 a valid speed? (raised in /form)", r1)
        self.assertIn("- **Question:** TC-4 Ties is inconclusive: Order of ties unspecified", r2)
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
        self.assertTrue(c1.startswith("**QA Status:** Failed (1/2)\n\n**Build/Version:** 1.42\n\n"), c1)
        self.assertIn("- **TC-2** `[FAIL]` — Reject 131. **Actual:** 131 saved. **Expected:** Error shown.\n", c1)
        self.assertIn("- **Bug:** Speed accepts 131 (HIGH), not filed yet", c1)
        self.assertTrue(c2.startswith("**QA Status:** Inconclusive (1/2)\n\n**Build/Version:** 1.42\n\n"), c2)
        self.assertIn("- **TC-4** `[INCONCLUSIVE]` — Ties. Order of ties unspecified.\n", c2)
        self.assertEqual(sorted(p.name for p in d1.glob("jira-comment*")), ["jira-comment.txt"])  # no .md twin
        idx = (self.proj / "qa-out/README.md").read_text()
        self.assertIn("| [PROJ-1 — Speed limit form](PROJ-1/REPORT.md) | ticket | PROJ-1 ❌ FAIL | 1 |", idx)

    def test_every_sample_validates(self):
        for d, _ in self.sample():
            rep = report._gather(d, core.config(), results.load_run(d))
            text = (d / "REPORT.md").read_text()
            self.assertEqual(report.validate_report_artifacts(rep, text, rep.drafts, rep.evidence), [], d.name)
            self.assertEqual(report_invariants.issues(rep, text, rep.drafts), [], d.name)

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
        return [(r1, self.handoff(d1)), (r2, self.handoff(d2))] + [
            (report.render_report(d), self.handoff(d)) for d in (both, explore, plan_only)
        ]

    def test_one_id_form_in_every_rendered_sample(self):
        """`TC-1`, `AC-1`, `Q1`, `IMP-1`, `BUG-1` wherever a person reads one: no zero-padded id, no `E-nnn` evidence
        id and no `F-nnn` finding id in REPORT.md, the handoff or a Jira comment."""
        texts = [t for pair in self.every_kind() for t in pair]
        comments = list((self.proj / "qa-out").rglob("jira-comment*.txt"))
        self.assertGreaterEqual(len(comments), 4)
        for text in texts + [p.read_text() for p in comments]:
            self.assertNotRegex(text, r"\b(?:TC|AC|IMP)-0|\bQ-\d|\b[EF]-\d")

    def test_a_question_shows_its_id_and_rank_once(self):
        """Found reading a report: `Q-001`, then `Q1 [HIGH]` in its text, then `Open (High)`."""
        plan = {**self.PLANS["PROJ-1"], "questions": ["Q1 [HIGH] Is 0 a valid speed?", "Units?"]}
        _, r = self.folder("PROJ-1", [("form", {**RUN_FORM, "questions": []})], plan=plan)
        qs = section(r, "Questions for the Team")
        said = "#### Q1\n\n- **Question:** Is 0 a valid speed? (raised in test plan)\n- **Status:** Open (High)\n"
        self.assertIn(said, qs)
        self.assertIn("#### Q2\n\n- **Question:** Units? (raised in test plan)\n- **Status:** Open\n", qs)
        self.assertEqual((qs.count("Q1"), qs.count("High"), r.count("[HIGH]")), (1, 1, 0))
        self.assertIn("| Answer Q1: Is 0 a valid speed? |", r)

    def test_a_bug_with_no_draft_goes_by_its_title(self):
        known = {k: v for k, v in RUN_FORM["bugs"][0].items() if k not in ("draft_path", "evidence", "annotated")}
        run = {
            **RUN_FORM,
            "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "61e2ff0fb387"}],
            "bugs": [{**known, "hash": "61e2ff0fb387"}],
        }
        _, r = self.folder("PROJ-1", [("form", run)])
        self.assertIn("\n### Speed accepts 131\n", r)
        self.assertIn("| FAIL | Speed accepts 131 |", r)  # the case that found it names it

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
        self.assertEqual([t.count("```sh\n") for t in handoffs], [2, 2, 3, 0, 0])  # one per list, none empty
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
        self.assertEqual((section(r, "Results").count(long), comment.count(long)), (1, 1))
        self.assertIn(f"- **TC-2** `[FAIL]` — Reject 131. **Actual:** {long} **Expected:** ", comment)  # never cut
        self.assertNotIn("…", r + comment)

    def test_the_comment_lists_a_bug_once_with_no_draft_id_or_path(self):
        (d1, _), (d2, _) = self.sample()
        for d in (d1, d2):
            comment = (d / "jira-comment.txt").read_text()
            self.assertEqual(comment.count("- **Bug:** "), 1, comment)  # a case's BUG-1 is no Jira key
            self.assertRegex(comment, r"\n- \*\*TC-[1-9]\*\* ")  # a case goes by the id the plan gives it
            self.assertNotRegex(comment, r"BUG-|/qa-out/|&lt;|<[A-Za-z]")
        jira = {**RUN_FORM, "cases": [RUN_FORM["cases"][0], {**RUN_FORM["cases"][1], "bug": "BUG-1, PROJ-55"}]}
        d, r = self.folder("PROJ-1", [("form", jira)])
        self.assertIn(
            "- **Bug:** Speed accepts 131 (HIGH), not filed yet\n- **Bug:** PROJ-55\n",
            (d / "jira-comment.txt").read_text(),
        )
        self.assertIn(
            "| FAIL | [screenshot](evidence/TC-2.png), BUG-1, PROJ-55 |", r
        )  # its bug and the Jira key it names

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
        self.assertTrue(
            comment.endswith("\n- **Bug:** Speed accepts 131 (HIGH), known bug 61e2ff0fb387, not filed yet\n"), comment
        )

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
                qs = section((d / "REPORT.md").read_text(), "Questions for the Team")
                self.assertEqual(len(re.findall(r"(?m)^#### Q\d+$", qs)), 1)  # one question, not the case again
        d, r = self.folder("PROJ-2", [("list", {**RUN_LIST, "questions": ["Is the header fixed?"]})])
        self.assertIn("Answer the question TC-4 raised: see Results.", todo(self.handoff(d)))  # another: both stand
        self.assertEqual(re.findall(r"(?m)^#### (Q\d+)$", section(r, "Questions for the Team")), ["Q1", "Q2"])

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
                    self.assertEqual("- **Fixed:** No 131." in comment, bool(fix) and cases is RUN1["cases"], comment)
                    if build != "1.42":
                        self.assertTrue(comment.startswith("**QA Status:** "), comment)
                        self.assertEqual(comment.splitlines()[2].split(" (")[0], "**Build/Version:** Unknown", comment)
                        self.assertIn("The build is unknown in this run: confirm", self.handoff(d))
                        self.assertIn("| Build / Version | Unknown", r)
                        self.assertIn("The build under test is unknown", r)

    def test_a_history_of_this_run_alone_is_left_to_the_status_line(self):
        """Its one row said again what the status line says: the table shows once an earlier run is in it. The history
        is the handoff's: REPORT.md is this run's."""
        d, r = self.folder("PROJ-1", [("form", RUN_FORM)])
        self.assertEqual(len((d / ".data/history.jsonl").read_text().splitlines()), 1)
        h = self.handoff(d)
        self.assertNotIn("## History", h + r)
        self.assertIn("❌ FAIL · build 1.42 · 2026-11-23 · 1 of 2 cases passed · 1 bug\n", h)  # what its row said
        row = lambda date, build: json.dumps(
            {"date": date, "build": build, "ticket": "PROJ-1", "verdict": "FAIL", "cases": {}, "bugs": 1}
        )
        for date, build in (("2026-11-23", "1.41"), ("2026-11-22", "1.42")):  # another build, or another day
            with self.subTest(date=date, build=build):
                (d / ".data/history.jsonl").write_text(row(date, build) + "\n")
                h = self.handoff(d)  # its one row is no line of this run: shown
                self.assertIn(
                    f"## History\n\n| Date | Build | Verdict | Cases | Bugs |\n|---|---|---|---|---|\n| {date} | {build} |",
                    h,
                )
                report.write_report(d)  # this run's line added below the earlier one: both shown
                rows = [x for x in self.handoff(d).splitlines() if x.startswith("| 2026")]
                self.assertEqual([x.split(" | ")[:2] for x in rows], [["| 2026-11-23", "1.42"], [f"| {date}", build]])
                self.assertNotIn("## History", (d / "REPORT.md").read_text())
        (d / ".data/history.jsonl").unlink()
        d, r = self.folder("PROJ-1", [("form", RUN_FORM), ("again", {**RUN_FORM, "build": "1.43"})])
        self.assertEqual(json.loads((d / ".data/history.jsonl").read_text())["build"], "1.42, 1.43")  # every build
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
        (d / ".data/history.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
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
        (d / ".data/history.jsonl").unlink()
        (d / "bugs/BUG-3.md").unlink()
        self.assertNotIn("## History", self.handoff(d))  # no file and no earlier draft: no section


if __name__ == "__main__":
    unittest.main()
