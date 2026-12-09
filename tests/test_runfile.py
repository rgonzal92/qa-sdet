"""The explorer's run file, written by the tool (qa_sdet.runfile): `qa-mem case` records a case's result as it ends,
`qa-mem record` merges everything else, `qa-mem finish` saves the browser signals, triages them once, closes the run
and the browser. No model writes the run JSON by hand (found live: the hand-written file was half the finish window).
A fake playwright-cli stands in for the browser."""

import json
import os
import re
import threading
import time
import unittest
from unittest import mock

import report_invariants

import support
from support import BASE, CFG, PLAN, RID, Browser, Closing, FakeBrowser, brief, cli, triage

from qa_sdet import core, report, report_blocks, results, run_folder, session


class BriefFields(Closing):
    def test_it_reads_the_brief_dispatch_writes(self):  # the head only: page text below it never names the run
        code, out, err = cli("dispatch", str(self.d), "--route", "/form", "--mode", "ticket")
        self.assertEqual(code, 0, err)
        slug = json.loads(out)["slug"]
        f = run_folder.brief_fields(self.d, slug)
        self.assertEqual((f.route, f.mode, f.out), ("/form", "ticket", str(self.d)))
        self.assertTrue(f.run_id.startswith(f"ticket-{slug}-"), vars(f))


class Case(Closing):
    def test_the_first_case_starts_the_file_from_the_brief(self):
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved 130, shown after a reload")
        self.assertEqual(code, 0, out)
        run = self.doc()
        self.assertEqual(
            (run["run_id"], run["mode"], run["target"], run["build"], run["status"]),
            (RID, "ticket", "/form", "unknown", "INCOMPLETE"),
        )
        self.assertEqual(run["env"], {"url": f"{BASE}/form", "browser": "chrome"})
        self.assertEqual(run["cases"], [{"id": "TC-1", "status": "PASS", "actual": "Saved 130, shown after a reload"}])
        self.assertIn("TC-1 PASS", out)

    def test_a_pass_or_fail_says_what_was_seen_the_others_why(self):
        self.given("TC-1", "TC-2", "TC-3")
        self.d.joinpath("bugs/BUG-1.md").write_text("# x\n")
        self.assertEqual(
            self.qa("case", "TC-1", "BLOCKED", "--note", "no MAY CHANGE line for a save", "--blocked-by", "approval")[
                0
            ],
            0,
        )
        self.assertEqual(self.qa("case", "TC-2", "FAIL", "--note", "131 saved", "--bug", "BUG-1")[0], 0)
        self.assertEqual(self.qa("case", "TC-3", "QUESTION", "--note", "see Q1")[0], 0)
        cases = {c["id"]: c for c in self.doc()["cases"]}
        self.assertEqual(
            cases["TC-1"],
            {"id": "TC-1", "status": "BLOCKED", "notes": "no MAY CHANGE line for a save", "blocked_by": "approval"},
        )
        self.assertEqual(cases["TC-2"], {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"})
        self.assertEqual(cases["TC-3"]["notes"], "see Q1")

    def test_a_case_recorded_again_takes_its_new_result(self):
        self.qa("case", "TC-1", "BLOCKED", "--note", "page did not load", "--blocked-by", "page")
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.assertEqual(self.doc()["cases"], [{"id": "TC-1", "status": "PASS", "actual": "Saved"}])

    def test_a_blocked_case_says_why_from_a_fixed_list(self):
        """GLOSSARY, Block reason: a BLOCKED case names one of core.BLOCK_REASONS (the report words it), only a BLOCKED
        case names one, and `bug` names the bug that stopped it."""
        refused = (
            ("TC-1", "BLOCKED", "--note", "no save line"),
            ("TC-1", "BLOCKED", "--note", "no save line", "--blocked-by", "permission"),
            ("TC-1", "PASS", "--note", "Saved", "--blocked-by", "approval"),
            ("TC-1", "BLOCKED", "--note", "the save crashed first", "--blocked-by", "bug"),
        )
        for args in refused:
            with self.subTest(args=args):
                code, out = self.qa("case", *args)
                self.assertEqual(code, 2, out)
                self.assertIn("--blocked-by", out)
        self.assertFalse(self.f.exists())
        for reason in core.BLOCK_REASONS:
            with self.subTest(reason=reason):
                bug = ("--bug", "BUG-1") if reason == "bug" else ()
                code, out = self.qa("case", "TC-1", "BLOCKED", "--note", "x", "--blocked-by", reason.upper(), *bug)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.doc()["cases"][0]["blocked_by"], reason)

    def test_a_blocked_case_with_no_reason_reads_as_other(self):
        """A legacy run file from before the reasons reads BLOCKED without `blocked_by` as `other`; `qa-mem record`
        now enforces `qa-mem case`'s rules (#145) and refuses both missing and unknown `blocked_by`."""
        for bad in (
            {"id": "TC-1", "status": "BLOCKED"},
            {"id": "TC-1", "status": "BLOCKED", "notes": "no page"},
            {"id": "TC-1", "status": "BLOCKED", "notes": "no page", "blocked_by": "x"},
            {"id": "TC-1", "status": "PASS", "actual": "ok", "blocked_by": "bug"},
        ):
            with self.subTest(bad=bad):
                code, out = self.qa("record", json.dumps({"cases": [bad]}))
                self.assertEqual(code, 2, out)
        # legacy run file on disk (written before the check) still reads blocked_by="other"
        run_folder.save(
            self.d, "form", {"run_id": RID, "cases": [{"id": "TC-1", "status": "BLOCKED", "notes": "no page"}]}
        )
        loaded = results.load_run(self.d)
        case = next(c for c in results.merged_cases(loaded.plan, loaded.runs) if c["id"] == "TC-1")
        self.assertEqual(case["blocked_by"], "other")

    def test_a_fail_names_its_bug(self):
        code, out = self.qa("case", "TC-2", "FAIL", "--note", "131 saved")
        self.assertEqual(code, 2)
        self.assertIn("--bug", out)
        self.assertFalse(self.f.exists())

    def test_a_fail_names_a_bug_not_a_placeholder(self):
        """The bug is BUG-<n>, a known bug's hash or a Jira key (the error says so): `n/a` or `none` named no bug, and
        the stop check let the run close with a FAIL that traces to nothing."""
        # a Jira key is upper case, 2+ letters; a standard's name or a case's id is none (#231)
        for bug in (
            "n/a",
            "none",
            "TBD",
            "see below",
            "proj-9",
            "A-1",
            "server answered HTTP-500",
            "breaks AC-2",
            "TC-12",
        ):
            with self.subTest(bug=bug):
                code, out = self.qa("case", "TC-2", "FAIL", "--note", "131 saved", "--bug", bug)
                self.assertEqual(code, 2, out)
                self.assertFalse(self.f.exists())
        self.config(**CFG, jiraKeyPrefix="TC")  # TC-12 is a key once the config names a project TC
        for bug in ("BUG-1", "see BUG-2", "bug-3", "a1b2c3d4e5f6", "PROJ-9", "TC-12"):
            with self.subTest(bug=bug):
                self.assertEqual(self.qa("case", "TC-2", "FAIL", "--note", "131 saved", "--bug", bug)[0], 0)
        # #145: qa-mem record enforces the same bug-reference rule as qa-mem case
        code, out = self.qa(
            "record", json.dumps({"cases": [{"id": "TC-2", "status": "FAIL", "actual": "x", "bug": "n/a"}]})
        )
        self.assertEqual(code, 2, out)
        # a legacy file on disk is still held to it by the stop check
        run_folder.save(
            self.d, "form", {"run_id": RID, "cases": [{"id": "TC-2", "status": "FAIL", "actual": "x", "bug": "n/a"}]}
        )
        self.assertTrue(any("TC-2 failed without a `bug`" in t for t in self.owed().todo))

    def test_145_record_refuses_borrowed_or_outside_evidence_images(self):
        ev = self.d / "evidence"
        (ev / "TC-1.png").write_bytes(support.png(annotated=True))
        (ev / "TC-2.png").write_bytes(support.png(annotated=True))
        for bad_ev in ("evidence/TC-2.png", "../x.png", "/etc/hostname", "evidence/missing.png"):
            with self.subTest(bad_ev=bad_ev):
                frag = {"cases": [{"id": "TC-1", "status": "PASS", "actual": "ok", "evidence": [bad_ev]}]}
                code, out = self.qa("record", json.dumps(frag))
                self.assertEqual(code, 2, out)
        ok = {"cases": [{"id": "TC-1", "status": "PASS", "actual": "ok", "evidence": ["evidence/TC-1.png"]}]}
        code, out = self.qa("record", json.dumps(ok))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["cases"][0]["evidence_annotated"], {"evidence/TC-1.png": True})

    def test_bad_input_changes_nothing(self):
        for args in (
            ("TC-1", "PASSED", "--note", "x"),
            ("TC-1", "PASS"),
            ("TC-1", "PASS", "--note", " "),
            ("PASS", "--note", "x"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.qa("case", *args)[0], 2)
        self.assertFalse(self.f.exists())

    def test_the_evidence_is_the_cases_image_in_the_run_folder(self):
        ev = self.d / "evidence"
        (ev / "TC-1.png").write_bytes(b"png")
        (ev / "TC-2.png").write_bytes(b"png")
        outside = self.t / "TC-1.png"
        outside.write_bytes(b"png")
        failed = ("TC-1", "FAIL", "--note", "131 saved", "--bug", "BUG-1", "--evidence")
        for path in (str(outside), str(ev / "TC-2.png"), str(ev / "TC-3.png"), str(self.d / "scratch/TC-1.png")):
            with self.subTest(path=path):
                code, out = self.qa("case", *failed, path)
                self.assertEqual(code, 2, out)
                self.assertIn("evidence/TC-1.png", out)
        (ev / "TC-1.png").write_bytes(b"")
        code, out = self.qa("case", *failed, str(ev / "TC-1.png"))
        self.assertEqual(code, 2, out)
        self.assertIn("no image", out)
        self.assertFalse(self.f.exists())
        (ev / "TC-1.png").write_bytes(b"png")
        self.assertEqual(self.qa("case", *failed, str(ev / "TC-1.png"))[0], 0)

    def test_a_fail_may_cite_its_bugs_image(self):
        """Found live: a FAIL with --bug BUG-1 gave the BUG-1.png it had just taken and case refused it (exit 2). The
        FAIL's own bug's image (BUG-<m>.png, BUG-<m>-<slug>.png) is its evidence too; another bug's, an image outside
        evidence/, or the bug's image on a case that doesn't FAIL with that bug stays refused."""
        ev = self.d / "evidence"
        for name in ("BUG-1.png", "BUG-1-after.png", "BUG-2.png", "BUG-10.png", "TC-2.png"):
            (ev / name).write_bytes(b"png")
        (self.t / "BUG-1.png").write_bytes(b"png")
        failed = ("case", "TC-1", "FAIL", "--note", "131 saved", "--bug", "BUG-1", "--evidence")
        for name in ("BUG-1.png", "BUG-1-after.png"):
            with self.subTest(name=name):
                code, out = self.qa(*failed, str(ev / name))
                self.assertEqual(code, 0, out)
                self.assertEqual(self.doc()["cases"][0]["evidence"], [f"evidence/{name}"])
        for path in (ev / "BUG-2.png", ev / "BUG-10.png", ev / "TC-2.png", self.t / "BUG-1.png"):
            with self.subTest(path=path):
                code, out = self.qa(*failed, str(path))
                self.assertEqual(code, 2, out)
                self.assertIn("evidence/TC-1.png", out)
                self.assertIn("evidence/BUG-1.png", out)  # the error names the bug's image this FAIL may give
        for args in (
            ("PASS", "--note", "Saved"),
            ("QUESTION", "--note", "see Q1", "--bug", "BUG-1"),
            ("FAIL", "--note", "131 saved", "--bug", "PROJ-9"),
        ):
            with self.subTest(args=args):
                code, out = self.qa("case", "TC-1", *args, "--evidence", str(ev / "BUG-1.png"))
                self.assertEqual(code, 2, out)
                self.assertIn("evidence/TC-1.png", out)
                self.assertNotIn("BUG-1.png", out)  # no bug image is this case's to give

    def test_a_fail_citing_its_bugs_image_renders_one_evidence_entry(self):
        """The case and its bug share evidence/BUG-1.png: REPORT.md links the file once and keeps its structure."""
        self.given("TC-1")
        (self.d / "evidence/BUG-1.png").write_bytes(support.png())
        (self.d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED",
               "ticket": "PROJ-1", "draft_path": "bugs/BUG-1.md", "evidence": "evidence/BUG-1.png"}  # fmt: skip
        self.assertEqual(self.qa("record", json.dumps({"bugs": [bug]}))[0], 0)
        png = str(self.d / "evidence/BUG-1.png")
        code, out = self.qa("case", "TC-1", "FAIL", "--note", "131 saved", "--bug", "BUG-1", "--evidence", png)
        self.assertEqual(code, 0, out)
        report.write_report(self.d)
        text = (self.d / "REPORT.md").read_text()
        self.assertEqual(report_invariants.written(self.d), [])
        self.assertEqual(text.count("](evidence/BUG-1.png)"), 1, text)
        self.assertIn("| 131 saved. (BUG-1) | [screenshot](evidence/BUG-1.png) |", text)  # the case's row, not the bug
        self.assertIn("Files: [bug draft](bugs/BUG-1.md)\n", text)

    def test_a_plain_screenshot_is_said_unannotated(self):
        """references/*-tips.md "Evidence image": when qa-mem evidence exits 1 the explorer takes a plain screenshot and
        says so; REPORT.md then marks the image "(not highlighted)". Only with the image it is about."""
        png = self.d / "evidence/TC-1.png"
        png.write_bytes(b"png")
        failed = ("case", "TC-1", "FAIL", "--note", "131 saved", "--bug", "BUG-1")
        code, out = self.qa(*failed, "--unannotated")
        self.assertEqual(code, 2, out)
        self.assertIn("--evidence", out)
        self.assertEqual(self.qa(*failed, "--evidence", str(png), "--unannotated")[0], 0)
        self.assertIs(self.doc()["cases"][0]["annotated"], False)
        png.write_bytes(support.png(annotated=True))
        self.assertEqual(self.qa(*failed, "--evidence", str(png))[0], 0)  # boxed after all: the flag goes
        self.assertNotIn("annotated", self.doc()["cases"][0])

    def test_case_and_record_auto_detect_plain_and_mixed_pngs(self):
        """Real PNGs without the qa-sdet annotation marker are recorded per-screenshot as unannotated even if
        --unannotated was omitted; mixed cases track each image independently."""
        import base64

        from qa_sdet import evidence

        plain_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        ev = self.d / "evidence"
        p_plain = ev / "TC-1.png"
        p_plain.write_bytes(plain_bytes)
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(p_plain))
        self.assertEqual(code, 0, out)
        self.assertIn("unannotated", out)
        c0 = self.doc()["cases"][0]
        self.assertEqual(c0["evidence_annotated"], {"evidence/TC-1.png": False})
        self.assertIs(c0["annotated"], False)

        # Annotated PNG -> evidence_annotated True, no annotated=False
        evidence.stamp_png_annotated(p_plain)
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(p_plain))
        self.assertEqual(code, 0, out)
        self.assertNotIn("unannotated", out)
        c1 = self.doc()["cases"][0]
        self.assertEqual(c1["evidence_annotated"], {"evidence/TC-1.png": True})
        self.assertNotIn("annotated", c1)

        # Mixed multi-screenshot case: one annotated, one plain
        p_a, p_b = ev / "TC-1-a.png", ev / "TC-1-b.png"
        p_a.write_bytes(plain_bytes)
        evidence.stamp_png_annotated(p_a)
        p_b.write_bytes(plain_bytes)
        code, out = self.qa(
            "case", "TC-1", "PASS", "--note", "Both states", "--evidence", str(p_a), "--evidence", str(p_b)
        )
        self.assertEqual(code, 0, out)
        self.assertIn("evidence/TC-1-b.png", out)
        c2 = self.doc()["cases"][0]
        self.assertEqual(c2["evidence_annotated"], {"evidence/TC-1-a.png": True, "evidence/TC-1-b.png": False})
        self.assertNotIn("annotated", c2)

        # qa-mem record on a bug with a plain PNG records evidence_annotated and annotated=False
        bug_png = ev / "BUG-1.png"
        bug_png.write_bytes(plain_bytes)
        frag = json.dumps(
            {
                "bugs": [
                    {
                        "route": "/form",
                        "title": "Plain bug shot",
                        "severity": "MEDIUM",
                        "classification": "CONFIRMED",
                        "draft_path": "bugs/BUG-1.md",
                        "evidence": "evidence/BUG-1.png",
                        "annotated": True,
                    }
                ]
            }
        )
        code, out = self.qa("record", frag)
        self.assertEqual(code, 0, out)
        b0 = self.doc()["bugs"][0]
        self.assertEqual(b0["evidence_annotated"], {"evidence/BUG-1.png": False})
        self.assertIs(b0["annotated"], False)

    def test_executed_cases_take_repeatable_evidence_and_evidence_error(self):
        """PASS, FAIL, QUESTION and BLOCKED accept one or more case screenshots (TC-1.png or TC-1-<slug>.png) and/or
        --evidence-error; NOT_RUN rejects --evidence; TC-10.png never matches TC-1."""
        ev = self.d / "evidence"
        for name in ("TC-1.png", "TC-1-open.png", "TC-1-saved.png", "TC-10.png"):
            (ev / name).write_bytes(support.png())
        # Multi-screenshot PASS (deduplicated in order)
        code, out = self.qa(
            "case",
            "TC-1",
            "PASS",
            "--note",
            "Dropdown updated and saved",
            "--evidence",
            str(ev / "TC-1-open.png"),
            "--evidence",
            str(ev / "TC-1-saved.png"),
            "--evidence",
            str(ev / "TC-1-open.png"),
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.doc()["cases"][0],
            {
                "id": "TC-1",
                "status": "PASS",
                "actual": "Dropdown updated and saved",
                "evidence": ["evidence/TC-1-open.png", "evidence/TC-1-saved.png"],
                "evidence_annotated": {"evidence/TC-1-open.png": True, "evidence/TC-1-saved.png": True},
            },
        )
        # QUESTION and BLOCKED accept --evidence too
        for status, why in (("QUESTION", ()), ("BLOCKED", ("--blocked-by", "setup"))):
            with self.subTest(status=status):
                code, out = self.qa(
                    "case", "TC-1", status, "--note", "needs check", *why, "--evidence", str(ev / "TC-1.png")
                )
                self.assertEqual(code, 0, out)
                self.assertEqual(self.doc()["cases"][0]["evidence"], ["evidence/TC-1.png"])
        # NOT_RUN rejects --evidence
        code, out = self.qa("case", "TC-1", "NOT_RUN", "--note", "ended", "--evidence", str(ev / "TC-1.png"))
        self.assertEqual(code, 2, out)
        self.assertIn("NOT_RUN", out)
        # TC-10.png must NOT match TC-1
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(ev / "TC-10.png"))
        self.assertEqual(code, 2, out)
        # --evidence-error persisted on PASS without flipping status
        code, out = self.qa(
            "case", "TC-1", "PASS", "--note", "Saved", "--evidence-error", "element occluded by cookie banner"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.doc()["cases"][0],
            {
                "id": "TC-1",
                "status": "PASS",
                "actual": "Saved",
                "evidence_error": "element occluded by cookie banner",
            },
        )
        # Blank --evidence-error is refused
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence-error", "   ")
        self.assertEqual(code, 2, out)

    def test_a_case_or_bug_image_in_another_letter_case_is_taken(self):  # #74 decision 7
        ev = self.d / "evidence"
        for name in ("tc-1-open.png", "Bug-1.png", "tc-10.png"):
            (ev / name).write_bytes(support.png())
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Opened", "--evidence", str(ev / "tc-1-open.png"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["cases"][0]["evidence"], ["evidence/tc-1-open.png"])
        code, out = self.qa(
            "case", "TC-1", "FAIL", "--note", "131 saved", "--bug", "BUG-1", "--evidence", str(ev / "Bug-1.png")
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["cases"][0]["evidence"], ["evidence/Bug-1.png"])
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(ev / "tc-10.png"))
        self.assertEqual(code, 2, out)

    def test_an_earlier_attempts_file_is_started_over(self):
        """A route dispatched again keeps its earlier run file (dispatch saved a copy for carry_prior): the first case
        of this attempt starts a file of its own."""
        self.f.write_text(json.dumps({"run_id": "ticket-form-1", "mode": "ticket", "status": "COMPLETED",
                                      "cases": [{"id": "TC-9", "status": "PASS", "actual": "x"}]}))  # fmt: skip
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.assertEqual((self.doc()["run_id"], [c["id"] for c in self.doc()["cases"]]), (RID, ["TC-1"]))
        self.qa("case", "TC-2", "PASS", "--note", "Error shown")  # now this attempt's: kept
        self.assertEqual([c["id"] for c in self.doc()["cases"]], ["TC-1", "TC-2"])

    def test_a_file_with_no_run_id_is_started_over_even_when_newer_than_the_brief(self):  # #22 review
        """The tool writes the brief's run id into every run file: one without it is no file of this attempt's, however
        new (a hand-written or older plugin's file); its first case starts a file of its own."""
        self.f.write_text(json.dumps({"mode": "ticket", "cases": [{"id": "TC-9", "status": "PASS", "actual": "x"}]}))
        os.utime(self.f, (time.time() + 60, time.time() + 60))
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.assertEqual((self.doc()["run_id"], [c["id"] for c in self.doc()["cases"]]), (RID, ["TC-1"]))

    def test_a_case_the_brief_did_not_give_is_refused(self):  # found in review: any id was taken
        code, out = self.qa("case", "TC-3", "PASS", "--note", "Newest first")  # /list's case, not this page's
        self.assertEqual(code, 2, out)
        self.assertIn("TC-1, TC-2", out)
        self.assertFalse(self.f.exists())
        brief(self.d, slug="zones", route="/zones")  # a page the plan gives no case: its own checks are cases
        code, out = self.qa("case", "TC-9", "PASS", "--note", "Shown", slug="zones")
        self.assertEqual(code, 0, out)

    def test_a_brief_from_before_the_cases_line_gives_the_plans_cases_on_its_route(self):
        """A run folder dispatched before dispatch wrote `cases:` (#44): its brief gives the plan's cases on its
        `route:`, to `qa-mem case` and to the stop check alike."""
        brief(self.d, cases=None)
        self.assertNotIn("\ncases: ", self.brief.read_text().split("## ")[0])
        code, out = self.qa("case", "TC-3", "PASS", "--note", "Newest first")
        self.assertEqual(code, 2, out)
        self.assertIn("your brief gives (TC-1, TC-2)", out)
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.assertIn("TC-2 missing", " ".join(self.owed().todo))

    def test_not_run_says_why(self):  # the stop check asks for it when the run ended before a case
        code, out = self.qa("case", "TC-2", "NOT_RUN", "--note", "the session expired before it")
        self.assertEqual(code, 0, out)
        self.assertEqual(
            self.doc()["cases"], [{"id": "TC-2", "status": "NOT_RUN", "notes": "the session expired before it"}]
        )

    def test_the_words_the_reports_show_are_taken_as_the_status(self):
        """REPORT.md shows QUESTION as INCONCLUSIVE and NOT_RUN as NOT EXECUTED, and references/run-json.md says either
        word is read back: `qa-mem case` takes them too (found by the plan audit, 2026-12-02)."""
        self.given("TC-1", "TC-2", "TC-3")
        for cid, said in (("TC-1", "INCONCLUSIVE"), ("TC-2", "NOT_EXECUTED"), ("TC-3", "not executed")):
            with self.subTest(said=said):
                code, out = self.qa("case", cid, said, "--note", "see Q1")
                self.assertEqual(code, 0, out)
        statuses = {c["id"]: c["status"] for c in self.doc()["cases"]}
        self.assertEqual(statuses, {"TC-1": "QUESTION", "TC-2": "NOT_RUN", "TC-3": "NOT_RUN"})
        code, out = self.qa("case", "TC-1", "MAYBE", "--note", "x")
        self.assertNotEqual(code, 0)
        self.assertIn("the status is one of", out)

    def test_a_case_after_finish_opens_the_run_again(self):
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.f.write_text(json.dumps({**self.doc(), "status": "COMPLETED"}))
        self.qa("case", "TC-2", "PASS", "--note", "Error shown")
        self.assertEqual(self.doc()["status"], "INCOMPLETE")  # finish closes it again

    def test_no_brief_or_an_older_versions_locators_brief_writes_nothing(self):
        code, out = self.qa("case", "TC-1", "PASS", "--note", "x", slug="other")
        self.assertEqual(code, 2)
        self.assertIn("brief-other.md", out)
        brief(self.d, slug="zones-locators", route="/zones", mode="locators")
        code, out = self.qa("case", "TC-1", "PASS", "--note", "x", slug="zones-locators")
        self.assertEqual(code, 2)
        self.assertIn("the locators mode was removed", out)  # an older version's brief: the way on, no traceback
        self.assertIn("qa-mem locators", out)
        self.assertIn("--mode explore", out)
        self.assertFalse(run_folder.run_file(self.d, "zones-locators").exists())

    def test_cases_recorded_at_once_are_all_kept(self):  # calls sent together run in parallel
        self.given(*(f"TC-{n}" for n in range(1, 9)))

        def one(n):
            cli("case", str(self.d), "--slug", "form", f"TC-{n}", "PASS", "--note", f"seen {n}")

        with FakeBrowser(Browser()):
            threads = [threading.Thread(target=one, args=(n,)) for n in range(1, 9)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(sorted(c["id"] for c in self.doc()["cases"]), [f"TC-{n}" for n in range(1, 9)])


class PlainImage(Closing):
    """#72 A4/E3, fail closed: the image on disk decides whether REPORT.md says "(not highlighted)", one that is no
    readable PNG is plain, and the run file's `evidence_annotated` map is read only for a file that can't be opened."""

    def setUp(self):
        super().setUp()
        self.given("TC-1")
        self.png = self.d / "evidence/TC-1.png"

    def test_record_refuses_the_annotated_map_on_a_case(self):
        """The map is `qa-mem case`'s, from each image it reads: `record` took one as written."""
        self.png.write_bytes(support.png(annotated=False))
        case = {"id": "TC-1", "status": "PASS", "actual": "Saved", "evidence": ["evidence/TC-1.png"]}
        frag = {"cases": [{**case, "evidence_annotated": {"evidence/TC-1.png": True}}]}
        code, out = self.qa("record", json.dumps(frag))
        self.assertEqual(code, 2, out)
        self.assertIn("evidence_annotated", out)
        self.assertFalse(self.f.exists())  # nothing saved
        self.assertEqual(self.qa("record", json.dumps({"cases": [case]}))[0], 0)  # a case without it is taken

    def test_a_plain_image_is_said_plain_whatever_the_run_file_claims(self):
        self.png.write_bytes(support.png(annotated=False))
        case = {"id": "TC-1", "evidence_annotated": {"evidence/TC-1.png": True}}
        self.assertTrue(report_blocks.is_plain_screenshot(self.d, case, "evidence/TC-1.png"))

    def test_an_image_recaptured_plain_after_case_is_said_plain(self):
        """case stamps the map once; a later plain re-shoot of the same file (exit 1 of `qa-mem evidence`, then
        `playwright-cli screenshot --filename`) is read again by the report."""
        self.png.write_bytes(support.png(annotated=True))
        self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(self.png))
        self.assertEqual(self.doc()["cases"][0]["evidence_annotated"], {"evidence/TC-1.png": True})
        self.png.write_bytes(support.png(annotated=False))
        case = self.doc()["cases"][0]
        self.assertTrue(report_blocks.is_plain_screenshot(self.d, case, "evidence/TC-1.png"))

    def test_case_records_an_image_that_is_no_png_as_plain(self):
        """runfile.set_case took png_annotated's None (no readable PNG) as nothing to say, and the report as boxed."""
        self.png.write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 64)  # JPEG bytes under .png
        code, out = self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(self.png))
        self.assertEqual(code, 0, out)
        self.assertIn("unannotated: evidence/TC-1.png", out)
        self.assertEqual(self.doc()["cases"][0]["evidence_annotated"], {"evidence/TC-1.png": False})

    def test_record_says_a_bug_image_that_is_no_png_plain(self):
        """runfile._stamp_bug_evidence took None as annotated unless the bug said `annotated: false`."""
        bug = self.d / "evidence/BUG-1.png"
        bug.write_bytes(b"png")
        frag = {"bugs": [{"route": "/form", "title": "t", "draft_path": "bugs/BUG-1.md", "annotated": True}]}
        self.assertEqual(self.qa("record", json.dumps(frag))[0], 0)
        self.assertEqual(self.doc()["bugs"][0]["evidence_annotated"], {"evidence/BUG-1.png": False})

    def test_a_console_card_is_judged_by_its_stamp_not_its_name(self):
        """#73 change 8: a `-console.png` was never a plain screenshot, whatever it held; the card is now stamped an
        Annotated image, so the file decides as it does for every other image."""
        card, other = self.d / "evidence/BUG-2-console.png", self.d / "evidence/BUG-3-console.png"
        card.write_bytes(support.png(annotated=True))
        other.write_bytes(support.png(annotated=False))  # a plain screenshot saved under a card's name
        frag = {"bugs": [{"route": "/form", "title": f"t{i}", "draft_path": f"bugs/BUG-{i}.md", "evidence": f"evidence/{n}"}
                         for i, n in ((1, card.name), (4, other.name))]}  # fmt: skip
        self.assertEqual(self.qa("record", json.dumps(frag))[0], 0)
        said = [b.get("evidence_annotated") for b in self.doc()["bugs"]]
        self.assertEqual(said, [{"evidence/BUG-2-console.png": True}, {"evidence/BUG-3-console.png": False}])
        self.assertFalse(report_blocks.is_plain_screenshot(self.d, {}, "evidence/BUG-2-console.png"))
        self.assertTrue(report_blocks.is_plain_screenshot(self.d, {}, "evidence/BUG-3-console.png"))

    def test_the_map_is_read_only_for_a_file_that_cant_be_opened(self):
        self.png.write_bytes(support.png(annotated=True))
        said = {"id": "TC-1", "evidence_annotated": {"evidence/TC-1.png": True}}
        self.png.chmod(0)
        try:
            self.assertFalse(report_blocks.is_plain_screenshot(self.d, said, "evidence/TC-1.png"))
            self.assertTrue(report_blocks.is_plain_screenshot(self.d, {"id": "TC-1"}, "evidence/TC-1.png"))
        finally:
            self.png.chmod(0o644)


class Record(Closing):
    def record(self, fragment):
        return self.qa("record", fragment if isinstance(fragment, str) else json.dumps(fragment))

    def test_notes_sent_again_are_not_added_twice_whatever_their_lines(self):
        """`notes` gets the text as a new line unless it is there already: a resend (a retry after a lost answer) of
        several lines was added a second time, and every `Read-only:` line with it."""
        for text in ("Explored the speed field.", "Explored the speed field.\nRead-only: POST /api/search"):
            with self.subTest(text=text):
                self.record({"notes": text})
                self.record({"notes": text})
                self.assertEqual(self.doc()["notes"].count("Explored the speed field."), 1)
                self.f.unlink()

    def test_notes_sent_as_a_list_of_lines_are_saved_as_its_lines(self):
        """Found in a user's digest: explorers sent `notes` as a list (the procedure speaks of notes lines) and record
        refused it, costing a turn to resend."""
        self.assertEqual(self.record({"notes": ["Explored the speed field.", "Read-only: POST /api/search"]})[0], 0)
        self.assertEqual(self.doc()["notes"], "Explored the speed field.\nRead-only: POST /api/search")
        for bad in ({"notes": ["a", 1]}, {"notes": {"a": 1}}, {"notes": 3}, {"env": "role editor"}):
            with self.subTest(bad=bad):
                code, err = self.record(bad)
                self.assertEqual(code, 2)
                self.assertIn("`env` is an object and `notes` a string", err)

    def test_it_merges_each_field_by_its_rule(self):
        bug = {"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved", "severity": "HIGH",
               "classification": "SUSPECTED", "draft_path": str(self.d / "bugs/BUG-1.md")}  # fmt: skip
        self.assertEqual(self.record({"build": "1.42", "bugs": [bug], "questions": ["Units?"]})[0], 0)
        self.assertEqual(
            self.record(
                {
                    "bugs": [
                        {**bug, "classification": "CONFIRMED"},
                        {"route": "/form", "title": "k", "hash": "abc123def456"},
                    ],
                    "questions": ["Units?", {"text": "Max?", "status": "open"}],
                    "notes": "Explored the speed field.",
                    "not_tested": [{"category": "heuristic", "text": "unicode: read-only page"}],
                    "changes": ["created zone qa-sdet-zone-1; deleted in finish"],
                    "leads": [{"route": "/zones", "kind": "shared-endpoint", "reason": "same API", "priority": "HIGH"}],
                    "coverage": [{"target": "Speed", "heuristic": "boundary", "result": "fail"}],
                    "facts": [{"kind": "rule", "text": "Speed is 0-130", "source": "AC"}],
                    "locators": [{"name": "Save", "locator": "getByRole('button', { name: 'Save' })"}],
                    "stop_reason": "saturated",
                    "summary": "1 bug in the speed field",
                    "env": {"context": "site North; role editor"},
                    "plugin_feedback": ["the tips recipe for frames failed"],
                }
            )[0],
            0,
        )
        code, out = self.record(
            {
                "notes": "Read-only: POST /api/search",
                "coverage": [{"target": "Speed", "heuristic": "boundary", "result": "pass"}],
                "pages": [
                    {
                        "route": "/zones",
                        "name": "Zones",
                        "states": [
                            {"key": "tab: Map", "kind": "tab", "trigger": "getByRole('tab')", "status": "visited"}
                        ],
                    }
                ],
            }
        )
        self.assertEqual(code, 0, out)
        run = self.doc()
        self.assertEqual((run["run_id"], run["build"], run["status"]), (RID, "1.42", "INCOMPLETE"))
        self.assertEqual(
            run["bugs"],
            [{**bug, "classification": "CONFIRMED"}, {"route": "/form", "title": "k", "hash": "abc123def456"}],
        )
        self.assertEqual(run["questions"], ["Units?", {"text": "Max?", "status": "open"}])
        self.assertEqual(run["notes"], "Explored the speed field.\nRead-only: POST /api/search")
        self.assertEqual(run["env"], {"url": f"{BASE}/form", "browser": "chrome", "context": "site North; role editor"})
        pages = {p["route"]: p for p in run["pages"]}
        self.assertEqual(pages["/form"]["coverage"], [{"target": "Speed", "heuristic": "boundary", "result": "pass"}])
        self.assertEqual(pages["/form"]["facts"], [{"kind": "rule", "text": "Speed is 0-130", "source": "AC"}])
        self.assertEqual(pages["/form"]["locators"][0]["name"], "Save")
        self.assertEqual((pages["/zones"]["name"], pages["/zones"]["states"][0]["key"]), ("Zones", "tab: Map"))
        self.assertEqual((run["stop_reason"], run["summary"]), ("saturated", "1 bug in the speed field"))
        self.assertEqual(len(run["changes"]) + len(run["leads"]) + len(run["not_tested"]), 3)
        self.assertEqual(run["plugin_feedback"], ["the tips recipe for frames failed"])

    def test_a_bug_recorded_again_with_more_identity_updates_its_entry(self):
        """Found in review: a bug first recorded by route and title, then again with its draft_path or hash, was keyed
        by the new identity and added a second time, and the undrafted copy could not be cleared."""
        bug = {"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved", "severity": "HIGH",
               "classification": "SUSPECTED"}  # fmt: skip
        draft = str(self.d / "bugs/BUG-1.md")
        self.record({"bugs": [bug]})
        self.assertEqual(self.record({"bugs": [{**bug, "draft_path": draft}]})[0], 0)
        self.assertEqual(self.doc()["bugs"], [{**bug, "draft_path": draft}])
        self.record({"bugs": [{"route": "/form", "title": "Speed accepts 131 km/h", "draft_path": draft}]})  # its id
        self.assertEqual(self.doc()["bugs"], [{**bug, "draft_path": draft, "title": "Speed accepts 131 km/h"}])
        known = {"route": "/form", "title": "Zones list empty"}
        self.record({"bugs": [known]})
        self.record({"bugs": [{**known, "hash": "abc123def456", "severity": "LOW"}]})  # a known bug's hash, later
        self.record({"bugs": [{"route": "/form", "title": "Zones list is empty", "hash": "abc123def456"}]})
        self.assertEqual(
            self.doc()["bugs"][1:],
            [{"route": "/form", "title": "Zones list is empty", "hash": "abc123def456", "severity": "LOW"}],
        )
        # the same title under another draft is another bug
        self.record({"bugs": [{**bug, "draft_path": str(self.d / "bugs/BUG-2.md")}]})
        self.assertEqual(len(self.doc()["bugs"]), 3)

    def test_cases_and_a_blocked_status(self):
        self.record({"cases": [{"id": "TC-1", "status": "NOT_RUN", "notes": "session expired"}]})
        code, out = self.record(
            {"status": "BLOCKED", "block_scope": "session", "summary": "session expired, run /qa-sdet:qa-login"}
        )
        self.assertEqual(code, 0, out)
        run = self.doc()
        self.assertEqual((run["status"], run["block_scope"]), ("BLOCKED", "session"))
        self.qa("case", "TC-2", "PASS", "--note", "Error shown")
        self.assertEqual(self.doc()["status"], "BLOCKED")  # a case recorded after keeps the run blocked

    def test_a_bug_severity_or_classification_outside_the_known_values_is_refused(self):
        """Found in the docs audit: "Major" was stored, and the verdict, which knows CRITICAL and HIGH only, made a
        CONFIRMED "Major" bug of the ticket a PASS WITH NOTES instead of a FAIL."""
        self.record({"summary": "s"})
        before = self.f.read_bytes()
        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        for field, bad, allowed in (
            ("severity", "Major", "CRITICAL, HIGH, MEDIUM, LOW"),
            ("severity", "Blocker", "CRITICAL, HIGH, MEDIUM, LOW"),
            ("severity", "P1", "CRITICAL, HIGH, MEDIUM, LOW"),
            ("severity", 3, "CRITICAL, HIGH, MEDIUM, LOW"),
            ("classification", "LIKELY", "CONFIRMED, SUSPECTED"),
            ("classification", "Confirmed (2/2)", "CONFIRMED, SUSPECTED"),
        ):
            with self.subTest(field=field, bad=bad):
                code, out = self.record({"bugs": [{**bug, field: bad}]})
                self.assertEqual(code, 2, out)
                for said in (f"bugs.{field}", str(bad), allowed):
                    self.assertIn(said, out)
                self.assertEqual(self.f.read_bytes(), before)

    def test_a_bug_severity_and_classification_in_any_case_are_stored_upper_case_and_judged(self):
        """A "high" is HIGH: stored upper-case, and a CONFIRMED one the ticket's own case found FAILs the ticket."""
        bug = {"route": "/form", "title": "Speed accepts 131", "ticket": "PROJ-1",
               "severity": " high", "classification": "confirmed"}  # fmt: skip
        code, out = self.record({"bugs": [bug]})
        self.assertEqual(code, 0, out)
        stored = self.doc()["bugs"]
        self.assertEqual(stored, [{**bug, "severity": "HIGH", "classification": "CONFIRMED"}])
        case = {"id": "TC-1", "ticket": "PROJ-1", "route": "/form", "status": "PASS", "notes": "", "actual": ""}
        self.assertEqual(results.verdict("PROJ-1", [case], stored)[0], "FAIL")

    def test_a_run_file_that_already_holds_an_old_severity_still_takes_records(self):
        """Only what a fragment sends is checked: an earlier "Major" (written before the check) blocks nothing."""
        self.record({"bugs": [{"route": "/form", "title": "t", "severity": "HIGH"}]})
        doc = self.doc()
        doc["bugs"][0]["severity"] = "Major"
        self.f.write_text(json.dumps(doc))
        code, out = self.record({"summary": "s"})
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["bugs"][0]["severity"], "Major")

    def test_what_the_tool_owns_or_a_bad_fragment_is_refused_and_leaves_the_file_as_it_was(self):
        self.record({"summary": "s"})
        before = self.f.read_bytes()
        for fragment, said in (
            ({"run_id": "mine"}, "run_id"),
            ({"mode": "explore"}, "mode"),
            ({"target": "/x"}, "target"),
            ({"status": "COMPLETED"}, "BLOCKED"),
            ({"verdict": "PASS"}, "verdict"),
            ({"block_scope": "everything"}, "block_scope"),
            ({"stop_reason": "tired"}, "stop_reason"),
            ({"bugs": [{"title": "no route"}]}, "route"),
            ({"cases": [{"id": "TC-1", "status": "MAYBE"}]}, "status"),
            ({"questions": "Units?"}, "questions"),
            ({"coverage": {"target": "x"}}, "coverage"),
            ({"changes": [{"x": 1}]}, "changes"),
            ("[1, 2]", "object"),
            ("{not json", "JSON"),
        ):
            with self.subTest(fragment=fragment):
                code, out = self.record(fragment)
                self.assertEqual(code, 2, out)
                self.assertIn(said, out)
                self.assertEqual(self.f.read_bytes(), before)


class Finish(Closing):
    FAILED = "1. [GET] https://qa.example.com/api/zones => [500] Internal Server Error\n"

    def ready(self, **fields):
        for n, said in ((1, "Saved"), (2, "Error shown")):
            png = self.d / f"evidence/TC-{n}.png"
            png.write_bytes(b"png")
            self.qa("case", f"TC-{n}", "PASS", "--note", said, "--evidence", str(png))
        self.qa("record", json.dumps({"stop_reason": "saturated", "summary": "2 cases pass", **fields}))

    def test_ticket_finish_soft_enforces_screenshot_or_evidence_error_without_flipping_a_result(self):
        """A case blocked on the page needs an image or why, as a FAIL does; a pass needs none (2026-12-09)."""
        self.qa("case", "TC-1", "BLOCKED", "--note", "no zone to edit", "--blocked-by", "setup")
        self.qa("case", "TC-2", "BLOCKED", "--note", "page did not load", "--blocked-by", "page")
        self.qa("record", json.dumps({"stop_reason": "saturated", "summary": "1 failed, 1 blocked"}))
        code, out = self.qa("finish", browser=Browser())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["status"], "INCOMPLETE")
        self.assertIn("TC-1, TC-2", out)
        self.assertIn("--evidence-error", out)
        self.assertEqual([c["status"] for c in self.doc()["cases"]], ["BLOCKED", "BLOCKED"])  # never flipped
        # Satisfy TC-1 with a screenshot and TC-2 with --evidence-error -> closes cleanly
        (self.d / "evidence/TC-1-saved.png").write_bytes(b"png")
        self.qa(
            "case", "TC-1", "BLOCKED", "--note", "no zone to edit", "--blocked-by", "setup",
            "--evidence", str(self.d / "evidence/TC-1-saved.png"),
        )  # fmt: skip
        self.qa(
            "case", "TC-2", "BLOCKED", "--note", "page did not load", "--blocked-by", "page",
            "--evidence-error", "the tab crashed before capture",
        )  # fmt: skip
        code, out = self.qa("finish", "--close", browser=Browser())
        self.assertEqual((code, self.doc()["status"]), (0, "COMPLETED"), out)
        self.assertEqual([c["status"] for c in self.doc()["cases"]], ["BLOCKED", "BLOCKED"])

    def test_a_pass_and_a_case_blocked_before_the_browser_need_no_image(self):
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.qa("case", "TC-2", "BLOCKED", "--note", "no approval", "--blocked-by", "approval")
        self.qa("record", json.dumps({"stop_reason": "saturated", "summary": "1 pass, 1 blocked"}))
        code, out = self.qa("finish", "--close", browser=Browser())
        self.assertEqual((code, self.doc()["status"]), (0, "COMPLETED"), out)

    def test_nothing_to_judge_closes_the_run_in_one_call_and_keeps_the_browser(self):
        self.ready()
        b = Browser(console="")
        code, out = self.qa("finish", browser=b)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["status"], "COMPLETED")
        self.assertFalse(b.closed())  # changed 2026-12-01: page-start reuses it; teardown closes it after the last page
        self.assertIn("the browser stays open for the next page", out)
        self.assertTrue(run_folder.browser_file(self.d, "form", "console").is_file())
        self.assertTrue(run_folder.browser_file(self.d, "form", "requests").is_file())
        self.assertIn("COMPLETED", out)
        self.assertEqual(self.owed().todo, [])  # the stop check has nothing to send back

    def test_an_app_signal_is_printed_and_the_browser_stays_open(self):
        self.ready()
        b = Browser(requests=self.FAILED)
        code, out = self.qa("finish", browser=b)
        self.assertEqual(code, 0, out)
        self.assertIn("GET /api/zones → 500", out)
        self.assertIn("--close", out)  # what to run once each is judged
        self.assertFalse(b.closed())
        self.assertEqual(self.doc()["status"], "INCOMPLETE")
        # judged: a note names it, and the next finish has nothing left
        self.qa("record", json.dumps({"notes": "GET /api/zones → 500: the QA env lacks zones (asked in Q1)"}))
        b = Browser(requests=self.FAILED)
        code, out = self.qa("finish", browser=b)
        self.assertEqual((self.doc()["status"], b.closed()), ("COMPLETED", False), out)

    def test_finish_triages_the_request_log_once_and_never_redacts_all_of_it(self):
        """#212: finish triaged a 20 MB log twice (the body sweep, then the stop check), each pass redacting the whole
        log: 37 s. It triages once; the sweep's list of bodies to read is the same read's, and only what triage shows of
        the log is redacted."""
        from qa_sdet import scrub, signals

        self.ready()
        log = "".join(f"{n}. [GET] https://qa.example.com/api/zones/{n} => [200] OK\n" for n in range(1, 400))
        log += "400. [GET] https://qa.example.com/api/zones => [500] Internal Server Error\n"
        with (
            mock.patch.object(signals, "triage_signals", wraps=signals.triage_signals) as triaged,
            mock.patch.object(scrub, "redact_evidence", wraps=scrub.redact_evidence) as redacted,
        ):
            code, out = self.qa("finish", browser=Browser(requests=log, console=""))
        self.assertEqual(code, 0, out)
        self.assertIn("#400 GET /api/zones → 500", out)
        self.assertEqual(triaged.call_count, 1)
        self.assertEqual([c for c in redacted.call_args_list if len(c.args[0]) >= 1000], [])

    def test_a_signal_the_user_ignored_needs_no_judgement(self):
        """Found by the perf review: finish and signals-triage asked the explorer to judge a signal the user had ignored
        (`qa-mem signals ignore`), which the report leaves out: a bounce of finish over nothing."""
        from qa_sdet import signals

        self.ready()
        ignored = {("/form", "request", "GET /api/zones 500"): ("IGNORED", 3, "r0")}
        with mock.patch.object(signals, "signal_baseline", return_value=ignored):
            b = Browser(requests=self.FAILED)
            code, out = self.qa("finish", browser=b)
            self.assertEqual((self.doc()["status"], b.closed()), ("COMPLETED", False), out)
            self.assertNotIn("app signal", out)
            code, out, _ = triage(str(self.d), "--slug", "form")
        self.assertNotIn("/api/zones", out)
        code, out, _ = triage(str(self.d), "--slug", "form")  # not ignored: it is named
        self.assertIn("GET /api/zones → 500", out)

    def test_writes_the_stop_check_asks_about_are_printed_with_it(self):
        """Found by the perf review: finish said `signals-triage --writes` lists the calls a run sent that can change
        data, and the explorer spent a turn running it, at its largest context. finish prints them."""
        brief(self.d, extra="\nMAY CHANGE: nothing (the user approved no change to the app's data)\n")
        self.ready()
        wrote = "1. [POST] https://qa.example.com/api/zones => [201] Created\n"
        code, out = self.qa("finish", browser=Browser(requests=wrote))
        self.assertIn("kind(s) of call that can change the app's data", out)
        self.assertIn("WRITES SENT (the fetch and XHR calls of this run that change data):\n- POST /api/zones", out)
        self.assertEqual(self.doc()["status"], "INCOMPLETE")
        code, out = self.qa("finish", "--close", browser=Browser(requests=wrote))
        self.assertIn("- POST /api/zones", out)  # still owed after --close: said again, with the calls
        self.qa("record", json.dumps({"changes": ["created zone qa-sdet-1, deleted it again"]}))
        code, out = self.qa("finish", browser=Browser(requests=wrote))
        self.assertNotIn("WRITES SENT", out)
        self.assertEqual(self.doc()["status"], "COMPLETED", out)

    def test_an_explore_run_is_covered_for_console_errors_and_failed_calls_by_finish(self):
        """Found by the perf review: an explorer read `console error` and `requests` after each step to cover those
        heuristics, though finish saves and triages both once. finish records the two in `coverage`: a fail while a
        signal of its kind is still unexplained. A ticket run tries no heuristics: none."""
        cover = lambda: {
            c["heuristic"]: c["result"]
            for pg in self.doc().get("pages") or []
            for c in pg.get("coverage") or []
            if c.get("target") == "every step (qa-mem finish)"
        }
        self.ready()
        self.qa("finish", browser=Browser(console=""))
        self.assertEqual(cover(), {})  # ticket mode
        brief(self.d, mode="explore", rid="explore-form-1")
        self.ready()
        self.qa("finish", "--close", browser=Browser(requests=self.FAILED, console=""))
        self.assertEqual(cover(), {"console-errors": "pass", "network-failures": "fail"})
        self.qa("record", json.dumps({"notes": "GET /api/zones → 500: the QA env lacks zones"}))
        self.qa("finish", browser=Browser(requests=self.FAILED, console=""))
        self.assertEqual(
            (self.doc()["status"], cover()), ("COMPLETED", {"console-errors": "pass", "network-failures": "pass"})
        )

    def test_close_never_completes_a_run_with_no_summary_stop_reason_or_unexplained_severe_signal(self):
        """Found by audit: these lived only in finish's judgement, so `finish --close` closed a run COMPLETED with a
        blank summary and stop_reason and a 500 nobody explained."""
        for n, said in ((1, "Saved"), (2, "Error shown")):
            (png := self.d / f"evidence/TC-{n}.png").write_bytes(b"png")
            self.qa("case", f"TC-{n}", "PASS", "--note", said, "--evidence", str(png))
        code, out = self.qa("finish", "--close", browser=Browser(console=""))
        self.assertEqual(self.doc()["status"], "INCOMPLETE", out)
        self.assertIn("`summary`", out)
        self.assertNotIn("`stop_reason`", " ".join(self.owed().todo))  # a ticket run stops after its cases
        self.qa("record", json.dumps({"summary": "2 cases pass"}))
        code, out = self.qa("finish", "--close", browser=Browser(requests=self.FAILED, console=""))
        self.assertEqual(self.doc()["status"], "INCOMPLETE", out)
        self.assertIn("explain each severe app signal", out)
        self.qa("record", json.dumps({"notes": "GET /api/zones → 500: the QA env lacks zones"}))
        code, out = self.qa("finish", "--close", browser=Browser(requests=self.FAILED, console=""))
        self.assertEqual(self.doc()["status"], "COMPLETED", out)
        for n, mode in enumerate(("explore", "spot-check"), 2):  # each says why its loop ended (run_folder.MODES)
            brief(self.d, mode=mode, rid=f"{mode}-form-{n}")
            self.ready(stop_reason="")
            code, out = self.qa("finish", "--close", browser=Browser(console=""))
            self.assertEqual(self.doc()["status"], "INCOMPLETE", (mode, out))
            self.assertIn("record why the loop ended in `stop_reason`", out)

    NOTHING = "\nMAY CHANGE: nothing (the user approved no change to the app's data)\n"
    DUPLICATE = {
        "category": "needs_setup",
        "text": "duplicate: saving a record twice is a change, and MAY CHANGE approves none (recorded by qa-mem finish)",
    }

    def test_finish_records_no_duplicate_line_when_nothing_may_change(self):
        """The card says duplicate doesn't apply; a line in not_tested would be one more blind spot on every such page
        (decided 2026-12-01: the card skip alone)."""
        for mode in ("ticket", "explore"):
            brief(self.d, mode=mode, rid=f"{mode}-form-1", extra=self.NOTHING)
            self.ready()
            code, out = self.qa("finish", browser=Browser())
            self.assertEqual(self.doc()["status"], "COMPLETED", out)
            self.assertFalse([x for x in self.doc().get("not_tested") or [] if "duplicate" in str(x)], mode)
            self.assertEqual(self.owed().todo, [])

    def test_no_duplicate_line_when_a_change_is_approved_or_duplicate_was_tried(self):
        brief(self.d, extra="\nMAY CHANGE (the user approved exactly these):\n- create zones named qa-sdet-1\n")
        self.ready()
        self.qa("finish", browser=Browser())
        self.assertNotIn(self.DUPLICATE, self.doc().get("not_tested") or [])
        brief(self.d, mode="explore", rid="explore-form-1", extra=self.NOTHING)
        self.ready(coverage=[{"target": "Save", "heuristic": "duplicate", "result": "pass"}])
        self.qa("finish", browser=Browser())
        self.assertEqual(self.doc()["status"], "COMPLETED")
        self.assertNotIn(self.DUPLICATE, self.doc().get("not_tested") or [])

    def test_what_finish_records_itself_never_satisfies_the_empty_run_check(self):
        """An explore run with nothing in coverage or not_tested is sent back, however often it closes: what finish
        records itself (the console-errors and network-failures coverage) is not the explorer's.
        Found here: a second `finish --close` counted the first one's console-errors coverage and closed the run."""
        unvisited = "UNVISITED STATES (on this page, not opened on build 1): tab: Layers"
        f = brief(self.d, mode="explore", rid="explore-form-1", extra=self.NOTHING)
        f.write_text(f.read_text() + unvisited)  # the card is the brief's last section
        self.ready()
        for _ in range(2):
            code, out = self.qa("finish", "--close", browser=Browser())
            self.assertEqual(self.doc()["status"], "INCOMPLETE", out)
            self.assertIn("UNVISITED STATES", out)
            self.assertFalse(self.doc().get("not_tested"))
        self.qa("record", json.dumps({"not_tested": [{"category": "time", "text": "tab: Layers: out of time"}]}))
        self.qa("finish", browser=Browser())
        self.assertEqual(self.doc()["status"], "COMPLETED")
        self.assertNotIn(self.DUPLICATE, self.doc()["not_tested"])

    def test_a_missing_field_is_asked_once_and_only_of_a_run_that_owes_it(self):
        """Found by the 2026-12-06 review: finish asked for a missing summary and stop_reason twice, as a judge line and
        in the stop check, and asked a ticket run for a stop_reason it never owes (it stops after its cases)."""
        for n, said in ((1, "Saved"), (2, "Error shown")):
            self.qa("case", f"TC-{n}", "PASS", "--note", said)
        b = Browser()
        code, out = self.qa("finish", browser=b)
        self.assertEqual((out.count("`summary`"), out.count("stop_reason")), (1, 0), out)
        self.assertFalse(b.closed())
        brief(self.d, mode="explore", rid="explore-form-2")
        code, out = self.qa("finish", browser=Browser())
        self.assertEqual((out.count("`summary`"), out.count("`stop_reason`")), (1, 1), out)

    def test_a_blocked_run_with_no_summary_is_asked_why_once(self):
        """Found by audit: when the missing fields became stop-check items (a completed run's), a BLOCKED run with a
        blank summary was no longer asked for one, and its report said only that it ended blocked."""
        self.qa("record", json.dumps({"status": "BLOCKED", "block_scope": "page"}))
        code, out = self.qa("finish", browser=Browser())
        self.assertEqual((self.doc()["status"], out.count("`summary`")), ("BLOCKED", 1), out)
        self.assertIn("why the run was blocked", out)
        self.qa("record", json.dumps({"summary": "the zones list answers 403 for this role"}))
        code, out = self.qa("finish", browser=Browser())
        self.assertNotIn("`summary`", out)

    def test_close_with_stop_check_items_left_keeps_the_run_incomplete(self):  # Q20
        self.qa("case", "TC-1", "PASS", "--note", "Saved")
        self.qa("record", json.dumps({"stop_reason": "saturated", "summary": "s"}))
        b = Browser()
        code, out = self.qa("finish", "--close", browser=b)
        self.assertEqual(code, 0, out)
        self.assertFalse(b.closed())  # changed 2026-12-01: the browser stays for the next page
        self.assertEqual(self.doc()["status"], "INCOMPLETE")
        self.assertIn("TC-2", out)  # the case its brief gave and the run never recorded
        self.assertEqual(b.calls[0][:2], ["console", "error"])  # the signals are saved again before the close

    def test_finish_checks_the_run_as_it_would_close_it(self):
        """Found in review: finish ran the stop check on the INCOMPLETE file, so a check of a completed run (an explore
        card's open items with no coverage and no not_tested line) never fired: finish printed COMPLETED, and the stop
        hook then sent the explorer back."""
        unvisited = "UNVISITED STATES (on this page, not opened on build 1): tab: Layers"
        f = brief(self.d, mode="explore", rid="explore-form-1")
        f.write_text(f.read_text() + unvisited)  # the card is the brief's last section
        self.ready()
        b = Browser()
        code, out = self.qa("finish", browser=b)
        self.assertIn("UNVISITED STATES", out)
        self.assertEqual((self.doc()["status"], b.closed()), ("INCOMPLETE", False), out)
        code, out = self.qa("finish", "--close", browser=Browser())
        self.assertEqual((code, self.doc()["status"]), (0, "INCOMPLETE"), out)
        self.assertIn("UNVISITED STATES", out)
        self.assertNotIn("COMPLETED", out)
        self.qa("record", json.dumps({"not_tested": [{"category": "time", "text": "tab: Layers: out of time"}]}))
        code, out = self.qa("finish", browser=Browser())
        self.assertEqual(self.doc()["status"], "COMPLETED", out)
        self.assertEqual(self.owed().todo, [])

    def test_the_earlier_attempt_is_merged_back_under_the_lock(self):  # found in review: it ran outside it
        import fcntl

        held = []

        def carry(run, slug, keep=False):
            fd = os.open(run_folder.data(self.d) / ".run-form.lock", os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except BlockingIOError:
                held.append(True)
            finally:
                os.close(fd)

        self.ready()
        with mock.patch.object(results, "carry_prior", side_effect=carry):
            self.qa("finish", browser=Browser())
        self.assertEqual(held, [True])

    def test_close_with_a_minor_signal_still_unexplained_completes_the_run(self):  # the report lists it
        """A console error nobody explained still closes; a severe one (a 5xx) keeps the run open (found by audit)."""
        self.ready()
        b = Browser(console="[error] Zone list slow")
        code, out = self.qa("finish", "--close", browser=b)
        self.assertEqual((code, self.doc()["status"], b.closed()), (0, "COMPLETED", False), out)
        code, out = self.qa("finish", "--close", browser=Browser(requests=self.FAILED))
        self.assertEqual(self.doc()["status"], "INCOMPLETE", out)

    def test_a_blocked_run_closes_blocked_with_its_cases_not_run(self):
        self.qa("record", json.dumps({"status": "BLOCKED", "block_scope": "session",
                                       "summary": "session expired, run /qa-sdet:qa-login"}))  # fmt: skip
        b = Browser(is_open=False)  # page-start never opened it
        code, out = self.qa("finish", "--close", browser=b)
        self.assertEqual(code, 0, out)
        run = self.doc()
        self.assertEqual((run["status"], run["stop_reason"]), ("BLOCKED", "blocked"))
        self.assertEqual({c["id"]: c["status"] for c in run["cases"]}, {"TC-1": "NOT_RUN", "TC-2": "NOT_RUN"})
        self.assertIn("session expired", run["cases"][0]["notes"])
        self.assertEqual(run_folder.browser_file(self.d, "form", "console").read_text(), "")
        self.assertEqual(self.owed().todo, [])

    def test_no_browser_keeps_the_signals_an_earlier_finish_saved(self):
        self.ready()
        self.qa("finish", browser=Browser(requests=self.FAILED, console="[error] boom"))
        code, out = self.qa("finish", "--close", browser=Browser(is_open=False))
        self.assertEqual(code, 0, out)
        self.assertIn("boom", run_folder.browser_file(self.d, "form", "console").read_text())
        self.assertIn("/api/zones", run_folder.browser_file(self.d, "form", "requests").read_text())

    def test_a_close_that_hangs_stops_its_own_browser(self):  # teardown's close; 0.42: never kill-all
        stop = mock.patch.object(session, "_force_stop_profile", return_value=True)
        with (
            FakeBrowser(Browser(hangs=True)),
            stop as stopped,
            mock.patch("subprocess.run") as run,
        ):
            self.assertEqual(session.close_qa_safely(), "browser close hung: stopped")
        self.assertEqual(stopped.call_args[0][0], session.profile_dir())
        self.assertFalse(run.called)

    def test_a_close_that_hung_is_logged_with_whether_it_was_killed(self):
        self.home.mkdir(exist_ok=True)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        for stopped in (True, False):
            with (
                FakeBrowser(Browser(hangs=True)),
                mock.patch.object(session, "_force_stop_profile", return_value=stopped),
            ):
                said = session.close_qa_safely()
        self.assertEqual(said, "browser close hung; could not stop it")
        with FakeBrowser(Browser()):
            session.close_qa_safely()  # a close that went through: nothing to say
        log = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(
            [(r["kind"], r["killed"]) for r in log], [("browser_close_hung", True), ("browser_close_hung", False)]
        )

    def test_the_readers_take_a_file_the_tool_wrote(self):
        self.ready(bugs=[{"route": "/form", "title": "t", "draft_path": "bugs/BUG-1.md"}])
        self.qa("finish", browser=Browser())
        loaded = results.load_run(self.d)
        self.assertEqual((loaded.unread, loaded.warnings), ([], []))
        self.assertEqual([name for name, _ in loaded.runs], ["run-form.json"])
        code, out, err = cli("ingest", str(self.f))
        self.assertEqual(code, 0, out + err)


if __name__ == "__main__":
    unittest.main()


class RecordWarnings(Closing):
    def test_record_warns_of_a_locator_ingest_skips_and_of_one_after_another_page(self):
        code, out = self.qa(
            "record", json.dumps({"locators": [{"name": "Row", "locator": "getByText('qa-sdet-note-1')"}]})
        )
        self.assertEqual(code, 0, out)
        self.assertIn("not saved to memory: Row (a test fixture's name)", out)
        self.qa("record", json.dumps({"pages": [{"route": "/other", "facts": []}]}))
        code, out = self.qa("record", json.dumps({"locators": [{"name": "Save", "locator": "getByTestId('save')"}]}))
        self.assertEqual(code, 0, out)
        self.assertIn('go on /form; one found on another page goes in "pages"', out)
        code, out = self.qa("record", json.dumps({"locators": [{"name": "Save", "locator": "getByTestId('save')"}]}))
        self.assertIn('"pages"', out)  # each time


class TenantNotice(Closing):
    """#29, ADR 0016: page-start can't read the tenant (the explorer reads the app's switcher), so `record` says it when
    the run's env.tenant is not the tenant the brief's card was filtered for."""

    def notices(self, frag):
        code, out = self.qa("record", json.dumps(frag))
        self.assertEqual(code, 0, out)
        return [x for x in out.splitlines() if "tenant" in x.lower()]

    def test_record_says_once_when_the_live_tenant_is_not_the_briefs(self):
        self.dispatch(extra="tenant: Tenant A\n")
        said = self.notices({"env": {"tenant": "Tenant B"}})
        self.assertEqual(len(said), 1, said)
        self.assertIn("'Tenant A'", said[0])
        self.assertIn("'Tenant B'", said[0])
        self.assertEqual(self.notices({"env": {"tenant": " tenant  a"}}), [])  # one tenant, whatever its case
        self.assertEqual(self.notices({"notes": "no tenant in this fragment"}), [])

    def test_no_last_tenant_no_notice(self):
        self.assertEqual(self.notices({"env": {"tenant": "Tenant B"}}), [])

    def test_a_fact_marked_for_the_tenant_before_env_tenant_gets_a_note(self):
        said = self.notices({"facts": [{"kind": "rule", "text": "Limit is 5", "scope": "tenant"}]})
        self.assertEqual(len(said), 1, said)
        self.assertIn("env.tenant", said[0])
        self.assertEqual(self.notices({"env": {"tenant": "Tenant B"}}), [])


class GivenCases(Closing):
    """#44: the cases `dispatch` gives are the ones `qa-mem case`, `run-cases`, the stop check and close_blocked use.
    The brief's `cases:` line carries them; the close used to work them out again from its `route:` line alone."""

    def plan(self, *routes):
        """A plan of PROJ-1 with one case per route: TC-1 on the first, TC-2 on the next, …"""
        cases = [{**PLAN["cases"][0], "id": f"TC-{n}", "ac": f"AC-{n}", "route": r} for n, r in enumerate(routes, 1)]
        run_folder.plan(self.d).write_text(json.dumps({**PLAN, "tickets": PLAN["tickets"][:1], "cases": cases}))

    def dispatched(self, route, *flags):
        """The slug `qa-mem dispatch` gave the page."""
        code, out, err = cli("dispatch", str(self.d), "--route", route, *flags)
        self.assertEqual(code, 0, err)
        return json.loads(out)["slug"]

    def run_cases(self, slug, cid):
        """(exit code, what it printed) of `run-cases` with one step for `cid`, no browser open: a refused id is exit 2
        before any browser call, an accepted one reaches the browser and finds it closed (exit 1)."""
        from test_steps import Clock, Page

        from qa_sdet import steps

        clock = Clock()
        with FakeBrowser(Page(clock, is_open=False)), mock.patch.object(steps, "time", clock):
            code, out, err = cli("run-cases", str(self.d), "--slug", slug, "--steps", json.dumps({cid: [["reload"]]}))
        return code, out + err

    def missing(self, slug):
        """The ids the stop check says have no status yet."""
        m = re.search(
            r"give every case of your brief a status in `cases`: (.+?) missing", " ".join(self.owed(slug).todo)
        )
        return m.group(1).split(", ") if m else []

    def assert_given(self, slug, *ids):
        """Each id is accepted by run-cases and `qa-mem case`, and the close owes exactly those."""
        for cid in ids:
            code, out = self.run_cases(slug, cid)
            self.assertEqual(code, 1, out)
            self.assertIn("no browser open", out)
        self.qa("record", '{"summary": "started"}', slug=slug)  # the run file the stop check reads
        self.assertEqual(self.missing(slug), list(ids))
        for cid in ids:
            code, out = self.qa(
                "case", cid, "BLOCKED", "--note", "no record to open", "--blocked-by", "setup", slug=slug
            )
            self.assertEqual(code, 0, out)
        self.assertEqual(self.missing(slug), [])

    def assert_refused(self, slug, cid):
        code, out = self.run_cases(slug, cid)
        self.assertEqual(code, 2, out)
        self.assertIn(f"{cid} is no case the brief gives", out)
        code, out = self.qa("case", cid, "PASS", "--note", "x", slug=slug)
        self.assertEqual(code, 2, out)
        self.assertIn(f"{cid} is not one of the cases your brief gives", out)

    def test_a_module_page_gives_the_cases_on_its_shell_and_module_routes(self):
        """`dispatch --route /m/zones` opens the shell route /traffic/zones: a case written on the module route is
        recorded and run, and the close asks for it (change 2)."""
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "/traffic/zones",
                    "route",
                    "Zones",
                    "module m1 at /m/zones",
                    "menu.json:1",
                    "/repo",
                    "frontend",
                    "t",
                    "menu.json",
                ),
            )
        con.close()
        self.plan("/traffic/zones", "/m/zones")
        slug = self.dispatched("/m/zones")
        self.assertEqual(run_folder.brief_fields(self.d, slug).route, "/traffic/zones")
        self.assert_given(slug, "TC-1", "TC-2")

    def test_a_route_split_with_cases_owes_only_the_cases_each_dispatch_gave(self):
        """`--cases TC-1`, then `--cases TC-2` (references/run-setup.md, for a route with many cases): the first
        explorer closes without TC-2, which waits for the dispatch that gives it (change 1)."""
        self.plan("/form", "/form")
        slug = self.dispatched("/form", "--cases", "TC-1")
        self.assert_refused(slug, "TC-2")
        self.qa("record", '{"summary": "started"}')
        self.assertEqual(self.missing(slug), ["TC-1"])
        (self.d / "evidence/TC-1.png").write_bytes(b"png")
        self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(self.d / "evidence/TC-1.png"))
        self.qa("record", '{"summary": "s", "stop_reason": "saturated"}')
        code, out = self.finish()
        self.assertEqual((code, self.doc()["status"]), (0, "COMPLETED"), out)
        self.assertEqual(self.dispatched("/form", "--cases", "TC-2"), slug)
        self.qa("record", '{"summary": "started"}')
        self.assertEqual(self.missing(slug), ["TC-2"])
        self.assertEqual(self.run_cases(slug, "TC-2")[0], 1)

    def test_open_record_gives_the_list_pages_cases_on_the_detail_pages_brief(self):
        """--open-record: the list page's cases, given on the detail page's brief, are owed at the close and accepted
        by `qa-mem case` and run-cases (change 3)."""
        self.plan("/incidents", "/incidents/:id")
        slug = self.dispatched("/incidents", "--open-record", "--target-route", "/incidents/:id")
        self.assertEqual(run_folder.brief_fields(self.d, slug).route, "/incidents/:id")
        self.assert_given(slug, "TC-1", "TC-2")

    def test_open_record_names_the_detail_page_its_target_and_the_list_page_its_way_in(self):
        """The run file's target is the page it tests: the list page an --open-record run starts on is its entry_route
        (found by audit: memory filed the detail page's questions, signals and blind spots on the list page)."""
        self.plan("/incidents", "/incidents/:id")
        slug = self.dispatched("/incidents", "--open-record", "--target-route", "/incidents/:id")
        self.assertEqual(self.qa("record", '{"summary": "started"}', slug=slug)[0], 0)
        doc = json.loads(run_folder.run_file(self.d, slug).read_text())
        self.assertEqual((doc["target"], doc["entry_route"]), ("/incidents/:id", "/incidents"))
        plain = self.dispatched("/incidents")
        self.assertEqual(self.qa("record", '{"summary": "started"}', slug=plain)[0], 0)
        doc = json.loads(run_folder.run_file(self.d, plain).read_text())
        self.assertEqual(doc["target"], "/incidents")
        self.assertNotIn("entry_route", doc)

    def test_a_blocked_run_closes_only_the_given_cases_as_not_run(self):
        """close_blocked marks NOT_RUN the given cases a BLOCKED run never recorded: the brief's, not the route's."""
        self.plan("/form", "/form", "/form")
        self.dispatched("/form", "--cases", "TC-1,TC-3")
        self.qa("record", '{"status": "BLOCKED", "block_scope": "session", "summary": "the session expired"}')
        self.finish("--close")
        self.assertEqual({c["id"]: c["status"] for c in self.doc()["cases"]}, {"TC-1": "NOT_RUN", "TC-3": "NOT_RUN"})
