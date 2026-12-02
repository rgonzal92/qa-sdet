"""Where a run folder stands (qa_sdet.runstate): `plan-find`, --retest, a ticket's folder and `next-action`."""

import json
import os
import re
import time
import unittest
from pathlib import Path

from support import PLAN, PLAN1, PLAN1_ANSWERED, RUN1, RUN_FORM, Rendering, cli

from qa_sdet import core, inbox, report, results, runstate


class PlanFindAndRetest(Rendering):
    """`qa-mem plan-find` and honest partial-retest reporting (`retest_of` + `prior_passed`)."""

    def test_reusable_plan_includes_zero_execution_blocked_run(self):
        blocked = {
            "run_id": "t-1",
            "mode": "ticket",
            "target": "/form",
            "build": "unknown",
            "status": "BLOCKED",
            "summary": "session expired, run /qa-sdet:qa-login",
            "cases": [{"id": "TC-1", "status": "BLOCKED"}, {"id": "TC-2", "status": "NOT_RUN"}],
        }
        d = self.rundir("2026-11-24-PROJ-1", plan=PLAN1, runs=[("form", blocked)])
        code, out, err = cli("plan-find", str(self.proj), "--keys", "PROJ-1")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["reusable_plan"]["run_dir"], str(d.resolve()))
        self.assertEqual(data["latest_run"]["run_dir"], str(d.resolve()))
        self.assertTrue(data["latest_run"]["can_resume"])
        self.assertEqual(data["latest_run"]["incomplete_routes"], ["/form"])

    def test_latest_run_resume_and_retest_breakdown(self):
        d = self.rundir("2026-11-24-PROJ-1+PROJ-2", plan=PLAN, runs=[("form", RUN_FORM)])
        code, out, err = cli("plan-find", str(self.proj), "--keys", "PROJ-1,PROJ-2")
        self.assertEqual((code, err), (0, ""))
        lr = json.loads(out)["latest_run"]
        self.assertEqual(lr["run_dir"], str(d.resolve()))
        self.assertEqual(lr["builds"], ["1.42"])
        self.assertEqual(lr["counts"], {"PASS": 1, "FAIL": 1, "BLOCKED": 0, "NOT_RUN": 2, "QUESTION": 0})
        self.assertEqual(lr["incomplete_routes"], ["/list"])
        self.assertEqual(lr["completed_routes"], ["/form"])
        self.assertEqual([c["id"] for c in lr["retest_cases"]], ["TC-2", "TC-3", "TC-4"])
        self.assertEqual([c["id"] for c in lr["passed_cases"]], ["TC-1"])
        self.assertTrue(lr["can_resume"])
        self.assertTrue(lr["can_retest"])
        # Inspect directly by --run
        code2, out2, _ = cli("plan-find", str(self.proj), "--run", str(d))
        self.assertEqual((code2, json.loads(out2)["latest_run"]["run_dir"]), (0, str(d.resolve())))
        # Bad args
        self.assertEqual(cli("plan-find", str(self.proj))[0], 2)
        self.assertEqual(cli("plan-find", str(self.proj), "--keys", "PROJ-1", "--run", str(d))[0], 2)
        self.assertEqual(cli("plan-find", str(self.proj), "--run", str(self.proj / "qa-out/missing"))[0], 2)

    def test_retest_reruns_passes_the_prior_verdict_did_not_trust(self):
        # a partial retest turned a run that ended BLOCKED, or a route's CONFIRMED HIGH bug, into "passed on prior build"
        case = lambda cid, t, route: {"id": cid, "ticket": t, "ac": "AC-1", "title": cid, "route": route}
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1"}]}, {"key": "PROJ-2"}],
            "cases": [
                case("TC-1", "PROJ-1", "/form"),
                case("TC-2", "PROJ-1", "/list"),
                case("TC-3", "PROJ-1", "/other"),
                case("TC-4", "PROJ-1", "/zones"),
                case("TC-5", "PROJ-1", "/fail"),
                case("TC-6", "PROJ-2", "/list"),
            ],
        }
        ran = lambda target, status, *cases, bugs=(): {
            "target": target,
            "build": "1.0",
            "status": status,
            "bugs": list(bugs),
            "cases": [{"id": c, "status": s} for c, s in cases],
        }
        bug = lambda sev: {"route": "/x", "title": f"{sev} bug", "severity": sev, "classification": "CONFIRMED"}
        prior = self.rundir(
            "2026-11-20-PROJ-1+PROJ-2",
            plan=plan,
            runs=[
                (
                    "form",
                    ran("/form", "BLOCKED", ("TC-1", "PASS")),
                ),  # session expired after TC-1: its PASS can't be trusted
                (
                    "list",
                    ran(
                        "/list",
                        "COMPLETED",
                        ("TC-2", "PASS"),
                        ("TC-6", "PASS"),
                        bugs=[{**bug("HIGH"), "route": "/list", "ticket": "PROJ-1"}],
                    ),
                ),  # PROJ-1's bug, not PROJ-2's
                ("other", ran("/other", "COMPLETED", ("TC-3", "PASS"), bugs=[{**bug("MEDIUM"), "route": "/other"}])),
                ("zones", ran("/zones", "INCOMPLETE", ("TC-4", "PASS"))),  # budget ran out after the cases: they stand
                ("fail", ran("/fail", "COMPLETED", ("TC-5", "FAIL"))),
            ],
        )
        report.write_report(prior)
        self.assertIn("\n- PROJ-1: ❌ FAIL — ", report.render_handoff(prior))
        self.assertIn("\n- PROJ-1: **Failed** (", (prior / "REPORT.md").read_text())
        lr = json.loads(cli("plan-find", str(self.proj), "--run", str(prior))[1])["latest_run"]
        self.assertEqual([c["id"] for c in lr["retest_cases"]], ["TC-1", "TC-2", "TC-5"])
        self.assertEqual([c["id"] for c in lr["passed_cases"]], ["TC-3", "TC-4", "TC-6"])
        # the retest the skill builds from it: fixing TC-5 alone is no pass while TC-1 and TC-2 wait for a run
        retest = {
            **plan,
            "retest_of": prior.name,
            "cases": [c for c in plan["cases"] if c["id"] in ("TC-1", "TC-2", "TC-5")],
            "prior_passed": lr["passed_cases"],
        }
        d = self.rundir(
            "2026-11-21-PROJ-1+PROJ-2", plan=retest, runs=[("fail", ran("/fail", "COMPLETED", ("TC-5", "PASS")))]
        )
        report.write_report(d)
        self.assertIn("\n- PROJ-1: ⛔ BLOCKED — ", report.render_handoff(d))
        self.assertIn("\n- PROJ-1: **Blocked** (", (d / "REPORT.md").read_text())
        self.assertIn("**QA Status:** Blocked", (d / "jira-comment-PROJ-1.txt").read_text())

    def test_retest_trusts_a_pass_exactly_when_the_verdict_does(self):  # one rule for "a run that ended BLOCKED"
        blocked = lambda **kw: {"status": "BLOCKED", "summary": "session expired", "cases": [], **kw}
        rows = [  # (case route, blocked run): does the run cover the case?
            ("/form", blocked(target="/form")),  # its page
            ("/form", blocked(target="https://qa.example/form?x=1")),  # same page, other spelling
            ("/list", blocked(target="/form", cases=[{"id": "TC-1", "status": "PASS"}])),  # it reported the case
            ("/list", blocked(target="/form")),  # another page: no
            ("http://[bad", blocked()),  # an unparseable route and a run with no target
        ]
        for route, run in rows:
            with self.subTest(route=route, run=run):
                plan = {
                    "kind": "ticket",
                    "tickets": [{"key": "PROJ-1"}],
                    "cases": [{"id": "TC-1", "ticket": "PROJ-1", "title": "t", "route": route}],
                }
                ok = {"target": route, "status": "COMPLETED", "cases": [{"id": "TC-1", "status": "PASS"}]}
                d = self.rundir("2026-11-20-PROJ-1", plan=plan, runs=[("a", ok), ("b", run)])
                cases = results.merged_cases(plan, results.load_run(d)["runs"])
                v = results.verdict({"key": "PROJ-1"}, cases, [], results.Testing(runs=results.load_run(d)["runs"]))[0]
                retested = [c["id"] for c in runstate._run_state(d)["retest_cases"]]
                self.assertEqual((v, retested), ("BLOCKED", ["TC-1"]) if v == "BLOCKED" else ("PASS", []))

    def test_report_index_and_inbox_give_the_same_verdicts(self):  # one place feeds verdict(), not three
        case = lambda cid, t, route: {"id": cid, "ticket": t, "ac": "AC-1", "title": cid, "route": route}
        plan = {
            "kind": "ticket",
            "title": "QA-1, QA-2, QA-3, QA-4",
            "retest_of": "2026-11-20-x",
            "tickets": [{"key": k, "acs": [{"id": "AC-1"}]} for k in ("QA-1", "QA-2", "QA-3", "QA-4")],
            "cases": [case("TC-1", "QA-1", "/a"), case("TC-2", "QA-2", "/b"), case("TC-4", "QA-4", "/d")],
            "prior_passed": [{**case("TC-3", "QA-3", "/c"), "build": "1.0"}],  # QA-3: only a prior-build pass
            "questions": [{"text": "Q1 [BLOCKING] Which role?", "ticket": "QA-1"}],
        }  # QA-1: an open blocking question
        ran = lambda t, s, c: {"target": t, "build": "1.1", "status": s, "cases": [{"id": c, "status": "PASS"}]}
        d = self.rundir(
            "2026-11-24-QA-1+QA-2+QA-3+QA-4",
            plan=plan,  # QA-2: its run ended BLOCKED; QA-4: a plain pass
            runs=[
                ("a", ran("/a", "COMPLETED", "TC-1")),
                ("b", ran("/b", "BLOCKED", "TC-2")),
                ("d", ran("/d", "COMPLETED", "TC-4")),
            ],
        )
        report.write_report(d)
        want = {"QA-1": "⚠️ PASS WITH NOTES", "QA-2": "⛔ BLOCKED", "QA-3": "⚠️ PASS WITH NOTES", "QA-4": "✅ PASS"}
        r = report.render_handoff(d)
        self.assertEqual({k: re.search(rf"^- {k}: (.+?) — ", r, re.M).group(1) for k in want}, want)
        said = (d / "REPORT.md").read_text()  # each outcome as its Jira comment's QA Status says it
        self.assertEqual(
            {k: re.search(rf"^- {k}: \*\*(.+?)\*\*", said, re.M).group(1) for k in want},
            {"QA-1": "Inconclusive", "QA-2": "Blocked", "QA-3": "Partially Passed", "QA-4": "Passed"},
        )  # QA-1: its open blocking question; QA-3: a pass from an earlier build only
        self.assertIn(", ".join(f"{k} {v}" for k, v in want.items()), (d.parent / "README.md").read_text())
        con = core.connect()
        try:
            table = inbox.inbox(con, self.proj, [{"key": k, "fields": {"summary": "s"}} for k in want])
        finally:
            con.close()
        self.assertEqual({k: re.search(rf"\| {k} \|.*\| ([^|]+) \|$", table, re.M).group(1) for k in want}, want)

    def test_a_chained_retest_keeps_the_earlier_prior_passes(self):
        """Run 1 -> retest 2 -> retest 3: what retest 2 carried as prior passes must reach retest 3's plan."""
        plan = {
            **PLAN1,
            "retest_of": "r1",
            "cases": [PLAN1["cases"][1]],
            "prior_passed": [{**PLAN1["cases"][0], "build": "1.42"}],
        }
        d = self.rundir(
            "2026-11-24-PROJ-1",
            plan=plan,
            runs=[("form", {**RUN1, "build": "1.43", "cases": [{"id": "TC-2", "status": "FAIL", "actual": "x"}]})],
        )
        st = runstate._run_state(d)
        self.assertEqual([(c["id"], c["build"]) for c in st["passed_cases"]], [("TC-1", "1.42")])
        self.assertEqual([c["id"] for c in st["retest_cases"]], ["TC-2"])

    def test_a_ticket_carried_only_by_prior_passes_reads_honestly(self):
        """Multi-ticket partial retest: PROJ-2 was not re-run at all. No 0/0/0, no 'unknown build in this run'."""
        plan = {
            **PLAN,
            "retest_of": "2026-11-23-PROJ-1+PROJ-2",
            "cases": [c for c in PLAN["cases"] if c["ticket"] == "PROJ-1"],
            "questions": [],
            "prior_passed": [{**c, "build": "1.42"} for c in PLAN["cases"] if c["ticket"] == "PROJ-2"],
        }
        prior = self.rundir("2026-11-23-PROJ-1+PROJ-2")
        pid = plan["prior_passed"][0]["id"]
        (prior / f"evidence/{pid}.png").write_bytes(b"png")
        run = {**RUN1, "build": "1.43", "cases": [{"id": c["id"], "status": "PASS"} for c in plan["cases"]]}
        d, _ = self.render_run([("form", run)], plan=plan)
        r = report.render_handoff(d)
        self.assertIn("\n\nticket · 2026-11-23 · build 1.43 · retest of 2026-11-23-PROJ-1+PROJ-2\n\n", r)
        self.assertIn(
            "## PROJ-2: Incident list\n\n⚠️ PASS WITH NOTES · build 1.43 · 2 of 2 cases passed (2 on an earlier build) · "
            "no bugs\n",
            r,
        )
        checks = r.split("Post the Jira comment for PROJ-2")[1].split("\n## ")[0]
        self.assertNotIn("unknown in this run", checks)
        for asked in ("No screenshot", "Add ", "evidence/"):  # a pass needs no image (changed 2026-12-02)
            self.assertNotIn(asked, checks)
        self.assertIn(
            "\n- **TC-03** `[PASS]` — Sort. (verified on build 1.42, not re-run on 1.43)\n"
            "- **TC-04** `[PASS]` — Ties. (verified on build 1.42, not re-run on 1.43)\n",
            (d / "jira-comment-PROJ-2.txt").read_text(),
        )

    def test_partial_retest_verdict_is_pass_with_notes_and_honest_draft(self):
        plan = {
            **PLAN1,
            "retest_of": "2026-11-23-PROJ-1",
            "cases": [PLAN1["cases"][1]],  # only TC-2 retested
            "prior_passed": [{**PLAN1["cases"][0], "build": "1.42"}],
        }
        run_pass = {**RUN1, "build": "1.43", "cases": [{"id": "TC-2", "status": "PASS", "actual": "Error shown"}]}
        d, report_md = self.render_run([("form", run_pass)], plan=plan)
        r = report.render_handoff(d)
        self.assertIn(
            "\n\n⚠️ PASS WITH NOTES · build 1.43 · 2026-11-23 · 2 of 2 cases passed (1 on an earlier build) · no bugs · "
            "retest of 2026-11-23-PROJ-1\n\n",
            r,
        )
        self.assertIn("| Activity | Ticket Retest (of 2026-11-23-PROJ-1) |", report_md)
        self.assertIn("1 case verified on prior build 1.42; not re-run here", r)
        self.assertIn(
            "| TC-001 | [AC-001] Save 130 | AC-001 | Saved | (verified on build 1.42, not re-run here) | PASS | — |",
            report_md,
        )
        self.assertIn(
            "   - TC-1 passed on build 1.42 and was not re-run here (retest of 2026-11-23-PROJ-1): the comment says so.\n",
            r,
        )
        draft = (d / "jira-comment.txt").read_text()
        self.assertIn(
            "\n- **TC-01** `[PASS]` — Save 130. (verified on build 1.42, not re-run on 1.43)\n"
            "- **TC-02** `[PASS]` — Reject 131. Error shown.\n",
            draft,
        )
        # If the retested case fails, the verdict is FAIL and so is the comment
        run_fail = {**RUN1, "build": "1.43", "cases": [{"id": "TC-2", "status": "FAIL", "actual": "Still saves 131"}]}
        d2, r2 = self.render_run([("form", run_fail)], plan=plan)
        self.assertIn("\n\n❌ FAIL · ", report.render_handoff(d2))
        self.assertIn("| Outcome | Failed |", r2)
        self.assertTrue(
            (d2 / "jira-comment.txt").read_text().startswith("**QA Status:** Failed (1/2)\n\n**Build/Version:** 1.43")
        )


class NewestRun(Rendering):
    """A ticket's latest run is its newest one, whether it ran alone or with other tickets."""

    def age(self, d, seconds=5000):
        import time

        t = time.time() - seconds
        for f in (d, d / ".data/plan.json", *d.glob(".data/run-*.json")):
            os.utime(f, (t, t))

    def test_a_ticket_folder_nothing_ran_in_does_not_hide_the_results_of_an_older_folder(self):
        """qa-plan or --review makes qa-out/<KEY>/ with a plan and no run: the ticket's results still sit in the older
        dated folder it was tested in (a --retest from there), and latest_run must say so."""
        ran = {"target": "/list", "status": "COMPLETED", "build": "2", "cases": [{"id": "TC-3", "status": "FAIL"}]}
        self.age(self.rundir("2026-11-23-PROJ-1+PROJ-2", plan=PLAN, runs=[("list", ran)]))
        only = {**PLAN, "kind": "plan", "tickets": [PLAN["tickets"][1]]}
        mine = self.rundir("PROJ-2", plan={**only, "cases": [c for c in PLAN["cases"] if c["ticket"] == "PROJ-2"]})
        out = runstate.plan_find(self.proj, keys=["PROJ-2"])
        self.assertEqual(out["reusable_plan"]["run_dir"], str(mine.resolve()))
        self.assertEqual(out["latest_run"]["name"], "2026-11-23-PROJ-1+PROJ-2")
        self.assertEqual([c["id"] for c in out["latest_run"]["retest_cases"]], ["TC-3", "TC-4"])  # FAIL, NOT_RUN

    def test_a_newer_multi_ticket_run_beats_an_older_run_of_the_ticket_alone(
        self,
    ):  # else a retest plans from stale results
        alone = {
            **PLAN,
            "tickets": [PLAN["tickets"][1]],
            "cases": [c for c in PLAN["cases"] if c["ticket"] == "PROJ-2"],
        }
        both = lambda tc3: [
            (
                "list",
                {
                    "target": "/list",
                    "status": "COMPLETED",
                    "build": "2",
                    "cases": [{"id": "TC-3", "status": tc3}, {"id": "TC-4", "status": "PASS"}],
                },
            )
        ]
        self.age(self.rundir("2026-11-20-PROJ-2", plan=alone, runs=both("PASS")))
        self.rundir("2026-11-23-PROJ-1+PROJ-2", plan=PLAN, runs=both("FAIL"))
        lr = runstate.plan_find(self.proj, keys=["PROJ-2"])["latest_run"]
        self.assertEqual((lr["name"], lr["subset_of"]), ("2026-11-23-PROJ-1+PROJ-2", ["PROJ-1", "PROJ-2"]))
        self.assertEqual([c["id"] for c in lr["retest_cases"]], ["TC-3"])
        skill = (
            Path(report.__file__).parents[2] / "references/planning.md"
        ).read_text()  # where the skill sends a retest from an older folder
        self.assertIn("keeps only `latest_run.tickets`", skill)  # not the other ticket of that run: it'd render BLOCKED

    def test_re_rendering_an_older_run_does_not_make_it_the_newest(self):  # nor a vim swap file beside its REPORT.md
        run = lambda st: [
            (
                "form",
                {
                    "target": "/form",
                    "status": "COMPLETED",
                    "build": "1",
                    "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": st}],
                },
            )
        ]
        old = self.rundir("2026-11-20-PROJ-1", plan=PLAN1, runs=run("PASS"))
        self.age(old)
        self.rundir("2026-11-25-PROJ-1", plan=PLAN1, runs=run("FAIL"))
        report.write_report(old)
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]["name"], "2026-11-25-PROJ-1")
        self.assertEqual(inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"}), {"PROJ-1": "❌ FAIL"})

    def test_the_newest_run_wins_when_only_an_older_run_names_the_fix_version(self):
        run = lambda st: [
            (
                "form",
                {
                    "target": "/form",
                    "status": "COMPLETED",
                    "build": "1",
                    "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": st}],
                },
            )
        ]
        self.age(self.rundir("2026-11-20-PROJ-1", plan=PLAN1, runs=run("PASS")))  # fix_version 3.5
        no_version = {**PLAN1, "tickets": [{k: v for k, v in PLAN1["tickets"][0].items() if k != "fix_version"}]}
        self.rundir("2026-11-25-PROJ-1", plan=no_version, runs=run("FAIL"))
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]["name"], "2026-11-25-PROJ-1")
        self.assertEqual(inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"}), {"PROJ-1": "❌ FAIL"})

    def test_a_ticket_whose_newest_run_file_cannot_be_read_is_blocked(self):  # it showed the older folder's PASS
        passed = {"target": "/form", "build": "1.42", "status": "COMPLETED", "cases": RUN1["cases"]}
        self.age(self.rundir("2026-11-20-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", passed)]))
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED)
        for cut in ('{"target": "/form", "cases": [{"id": "TC-2", "status": "FA', "", "null"):
            (d / ".data/run-form.json").write_text(cut)  # the explorer was interrupted while it wrote
            self.assertEqual(inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"})["PROJ-1"], "⛔ BLOCKED", cut)


class TicketFolder(Rendering):
    """qa-out/<KEY>/: one folder per ticket, its run, reused by every re-run; older dated folders keep working."""

    age = NewestRun.age

    ran = staticmethod(
        lambda *cases, build="1.42", status="COMPLETED": {
            "target": "/form",
            "build": build,
            "status": status,
            "cases": [{"id": c, "status": s} for c, s in cases],
        }
    )

    def history(self, d):
        f = d / ".data/history.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def test_plan_find_on_a_ticket_folder(self):
        d = self.rundir("PROJ-1", plan=PLAN1)
        found = runstate.plan_find(self.proj, keys=["PROJ-1"])
        self.assertEqual(found["reusable_plan"]["run_dir"], str(d.resolve()))
        self.assertEqual(found["latest_run"]["name"], "PROJ-1")  # the folder is the run, even before it ran
        self.assertFalse(found["latest_run"]["can_retest"])
        (d / ".data/run-form.json").write_text(json.dumps(self.ran(("TC-1", "PASS"), status="INCOMPLETE")))
        found = runstate.plan_find(self.proj, keys=["PROJ-1"])
        lr = found["latest_run"]
        self.assertIsNone(found["reusable_plan"])  # a case ran: the plan is this run's, re-run in place
        self.assertEqual(
            (lr["run_dir"], lr["can_resume"], lr["incomplete_routes"]), (str(d.resolve()), True, ["/form"])
        )
        self.assertEqual([c["id"] for c in lr["retest_cases"]], ["TC-2"])
        self.assertNotIn("subset_of", lr)

    def test_another_tickets_folder_is_never_this_tickets_latest_run(self):
        """Found by the perf review: the scan's loop variable shadowed the ticket's own state, so a ticket with no runs
        anywhere came back with whichever folder was scanned last, and the inbox checked requirement drift against an
        unrelated ticket's plan."""
        other = {**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-9"}]}
        self.age(self.rundir("PROJ-9", plan=other, runs=[("form", self.ran(("TC-1", "PASS")))]))
        found = runstate.plan_find(self.proj, keys=["PROJ-3"])  # no folder of its own, none tested it
        self.assertEqual((found["reusable_plan"], found["latest_run"]), (None, None))
        self.rundir("PROJ-3", plan={**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-3"}]})
        found = runstate.plan_find(self.proj, keys=["PROJ-3"])  # its own folder scanned first, PROJ-9 last
        self.assertEqual(found["latest_run"]["name"], "PROJ-3")  # its own folder, not the last one scanned
        self.assertEqual(found["reusable_plan"]["name"], "PROJ-3")

    def test_a_module_page_left_on_an_earlier_build_is_still_to_finish(self):
        """A case on a module page (the route qa-mem search names) runs at the shell route dispatch opens it at, which
        its run file names. Found by audit: a new build's re-run that stopped before that page left it out of
        incomplete_routes, and --resume said nothing was run."""
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "/traffic/zones",
                    "route",
                    "Zones",
                    "module m1 at /m/zones",
                    "c.json:1",
                    "/repo",
                    "frontend",
                    "t",
                    "c",
                ),
            )
        con.close()
        plan = {**PLAN1, "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/m/zones"}]}
        module = {**self.ran(("TC-2", "PASS"), build="1.41"), "target": "/traffic/zones"}
        self.rundir("PROJ-1", plan=plan, runs=[("traffic-zones", module), ("form", self.ran(("TC-1", "PASS")))])
        lr = runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]
        self.assertEqual((lr["incomplete_routes"], lr["completed_routes"]), (["/m/zones"], ["/form"]))

    def test_a_retest_dispatches_each_query_route_with_its_own_cases(
        self,
    ):  # ticket-stages.md's --retest row, as written
        self.config(qaBaseUrl="https://qa.example", allowedHosts=["qa.example"], browser="chrome")
        on = lambda q, i: {**PLAN1["cases"][0], "id": i, "route": f"/list?status={q}"}
        plan = {**PLAN1, "cases": [on("open", "TC-1"), on("closed", "TC-2")]}
        ran = lambda q, i: {
            "target": f"/list?status={q}",
            "build": "1.42",
            "status": "COMPLETED",
            "cases": [{"id": i, "status": "FAIL", "actual": "wrong rows", "bug": "PROJ-9"}],
        }
        d = self.rundir("PROJ-1", plan=plan, runs=[("list", ran("open", "TC-1")), ("list-2", ran("closed", "TC-2"))])
        lr = runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]
        by_route = {}
        for c in lr["retest_cases"]:
            by_route.setdefault(c["route"], []).append(c["id"])
        self.assertEqual(by_route, {"/list?status=open": ["TC-1"], "/list?status=closed": ["TC-2"]})
        for route, ids in by_route.items():
            code, out, err = cli("dispatch", str(d), "--route", route, "--cases", ",".join(ids))
            self.assertEqual((code, err), (0, ""), route)
            self.assertEqual(
                (json.loads(out)["target"], json.loads(out)["case_count"]), (f"https://qa.example{route}", 1)
            )

    def test_an_old_combined_folder_is_found_until_the_ticket_has_its_own(self):
        both = self.rundir(plan=PLAN, runs=[("form", RUN_FORM)])
        lr = runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]
        self.assertEqual((lr["name"], lr["subset_of"]), (both.name, ["PROJ-1", "PROJ-2"]))
        # the first run in the new layout retests from it: retest_of names the older folder
        one = {**PLAN1, "retest_of": both.name, "cases": PLAN1["cases"][1:], "prior_passed": lr["passed_cases"]}
        mine = self.rundir("PROJ-1", plan=one, runs=[("form", self.ran(("TC-2", "PASS")))])
        self.age(mine)  # older than the combined run: still the ticket's folder
        found = runstate.plan_find(self.proj, keys=["PROJ-1"])
        self.assertEqual(found["latest_run"]["name"], "PROJ-1")
        self.assertNotIn("subset_of", found["latest_run"])
        self.assertIsNone(found["reusable_plan"])
        self.assertEqual(inbox._case_in_chain(mine, "TC-1")["steps"], ["Open form", "Type 130 | save"])
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-1", "PROJ-2"])["latest_run"]["name"], both.name)
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-2"])["latest_run"]["name"], both.name)

    def test_a_ticket_folder_named_by_its_title_is_the_tickets_own(self):
        """qa-out/<KEY>-<slug>/ is the ticket's folder as qa-out/<KEY>/ was: found before an older combined run, even
        one changed later; two folders for one key are refused (which one holds its results is the user's call)."""
        both = self.rundir(plan=PLAN, runs=[("form", RUN_FORM)])
        mine = self.rundir("PROJ-1-speed-limit-form", plan=PLAN1, runs=[("form", self.ran(("TC-2", "PASS")))])
        self.age(mine)  # older than the combined run: still the ticket's folder
        lr = runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]
        self.assertEqual(lr["name"], mine.name)
        self.assertNotIn("subset_of", lr)
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-2"])["latest_run"]["name"], both.name)
        by_key = runstate.plan_find(self.proj, run_dir="PROJ-1")["latest_run"]  # --run with the key alone
        self.assertEqual(by_key["run_dir"], str(mine.resolve()))
        legacy = self.rundir("PROJ-1", plan=PLAN1)
        with self.assertRaisesRegex(core.BadInput, "PROJ-1, PROJ-1-speed-limit-form"):
            runstate.plan_find(self.proj, keys=["PROJ-1"])
        self.assertEqual(cli("plan-find", str(self.proj), "--keys", "PROJ-1")[0], 2)
        for d in (legacy, mine):  # each still read by its own name or path
            for given in (d.name, str(d)):
                self.assertEqual(runstate.plan_find(self.proj, run_dir=given)["latest_run"]["name"], d.name)
        legacy.rename(legacy.with_name("PROJ-1-old-title"))
        with self.assertRaisesRegex(core.BadInput, "PROJ-1-old-title, PROJ-1-speed-limit-form"):
            runstate.plan_find(self.proj, run_dir="PROJ-1")

    def test_the_newest_ticket_folder_is_the_tickets_latest_qa(self):
        self.age(self.rundir(plan=PLAN, runs=[("form", RUN_FORM)]))
        self.rundir("PROJ-1", plan=PLAN1, runs=[("form", self.ran(("TC-1", "PASS"), ("TC-2", "PASS")))])
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]["name"], "PROJ-1")
        self.assertEqual(
            inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"}), {"PROJ-1": "⚠️ PASS WITH NOTES"}
        )  # the ticket's folder

    def test_index_and_header_date_a_ticket_folder_by_its_newest_run_file(self):
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        t = time.mktime((2026, 11, 20, 12, 0, 0, 0, 0, -1))  # local noon: the date folder names use
        os.utime(d / ".data/run-form.json", (t, t))
        e = self.rundir("2026-11-22-plan-form", plan={"kind": "plan", "title": "/form", "tickets": [], "cases": []})
        report.write_report(e)
        report.write_report(d)
        self.assertIn("| Date | 2026-11-20 |", (d / "REPORT.md").read_text())  # not plan.created (2026-11-23)
        rows = [x for x in (self.proj / "qa-out/README.md").read_text().splitlines() if x.startswith("| 2026")]
        self.assertEqual(
            rows[0].split(" | ")[:2], ["| 2026-11-22", "[2026-11-22-plan-form](2026-11-22-plan-form/REPORT.md)"]
        )
        self.assertEqual(
            rows[1],
            "| 2026-11-20 | [PROJ-1 — Speed limit form](PROJ-1/REPORT.md) | ticket | PROJ-1 ⚠️ PASS WITH NOTES | 0 |",
        )
        self.assertEqual(report.run_summary(self.rundir("PROJ-2", plan=PLAN1))[0], "2026-11-23")  # no run: created

    def test_a_plan_written_over_a_tested_ticket_folder_keeps_its_verdict(self):
        # qa-plan writes the ticket's folder too (rundir --keys): a plan for a ticket tested there before must not
        # turn its FAIL into "not run yet" in REPORT.md, the index, the inbox and trace, nor remove the Jira comment
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN_FORM)])
        report.write_report(d)
        (d / ".data/plan.json").write_text(json.dumps({**PLAN1, "kind": "plan"}))
        report.write_report(d)
        self.assertIn("PROJ-1 ❌ FAIL", report.run_summary(d)[2])
        self.assertTrue((d / "jira-comment.txt").is_file())
        self.assertIn("| Outcome | Failed |", (d / "REPORT.md").read_text())
        self.assertIn("❌ FAIL", report.render_handoff(d).splitlines()[2])
        self.assertIn("kind `plan`", (d / "REPORT.md").read_text())  # said, not hidden: in Coverage and Limitations
        self.assertEqual(len(self.history(d)), 1)
        self.assertEqual(inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"}), {"PROJ-1": "❌ FAIL"})
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-1"])["reusable_plan"], None)
        plan_only = self.rundir("PROJ-2", plan={**PLAN1, "kind": "plan"})  # control: nothing ran, a plan only
        self.assertEqual(report.run_summary(plan_only)[2], "plan only (2 cases)")

    def test_an_analysis_waits_for_its_cases_and_never_hides_a_run(self):
        analysis = {**PLAN1, "kind": "analysis", "cases": []}
        d = self.rundir("PROJ-1", plan=analysis)
        for found in (runstate.plan_find(self.proj, keys=["PROJ-1"]), runstate.plan_find(self.proj, run_dir=str(d))):
            self.assertEqual((found["reusable_plan"]["kind"], found["reusable_plan"]["total_cases"]), ("analysis", 0))
        older = self.rundir("2026-11-20-PROJ-1", plan=PLAN1, runs=[("form", RUN_FORM)])
        self.assertEqual(runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]["run_dir"], str(older))
        t = self.rundir(
            "PROJ-2", plan={**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-2"}]}, runs=[("form", RUN_FORM)]
        )
        report.write_report(t)
        verdict = report.run_summary(t)[2]
        (t / ".data/plan.json").write_text(
            json.dumps({**analysis, "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-2"}]})
        )
        report.write_report(t)
        self.assertEqual(report.run_summary(t)[2], verdict)
        self.assertIn("kind `analysis`", (t / "REPORT.md").read_text())
        self.assertTrue((t / "jira-comment.txt").is_file())
        self.assertIsNone(runstate.plan_find(self.proj, keys=["PROJ-2"])["reusable_plan"])

    def test_history_one_line_per_date_build_and_ticket(self):
        d = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", self.ran(("TC-1", "PASS"), ("TC-2", "PASS")))])
        day = time.strftime("%Y-%m-%d", time.localtime((d / ".data/run-form.json").stat().st_mtime))
        report.write_report(d)
        line = {"date": day, "build": "1.42", "ticket": "PROJ-1", "verdict": "PASS"}
        self.assertEqual(self.history(d), [{**line, "cases": {"pass": 2, "fail": 0, "other": 0}, "bugs": 0}])
        report.write_report(d)  # rendered again (the stop hook, then the skill): still one line
        self.assertEqual(len(self.history(d)), 1)
        (d / ".data/run-form.json").write_text(json.dumps(self.ran(("TC-1", "PASS"), ("TC-2", "FAIL"))))
        report.write_report(d)  # the same day and build, re-run: the line is updated, not added
        failed = {**line, "verdict": "FAIL", "cases": {"pass": 1, "fail": 1, "other": 0}, "bugs": 0}
        self.assertEqual(self.history(d), [failed])
        (d / ".data/run-form.json").write_text(
            json.dumps(self.ran(("TC-1", "PASS"), ("TC-2", "BLOCKED"), build="1.43"))
        )
        report.write_report(d)  # a new build: a new line
        h = self.history(d)
        self.assertEqual(h[0], failed)
        self.assertEqual(
            h[1],
            {**line, "build": "1.43", "verdict": "BLOCKED", "cases": {"pass": 1, "fail": 0, "other": 1}, "bugs": 0},
        )

    def test_history_only_for_a_ticket_run_and_never_through_a_link(self):
        plan_only = self.rundir("PROJ-1", plan=PLAN1)
        report.write_report(plan_only)
        explore = self.rundir(
            "2026-11-22-form", plan={"kind": "explore", "tickets": [], "cases": []}, runs=[("form", RUN1)]
        )
        report.write_report(explore)
        self.assertEqual((self.history(plan_only), self.history(explore)), ([], []))
        d = self.rundir("PROJ-2", plan=PLAN1, runs=[("form", RUN1)])
        outside = self.t / "outside.jsonl"
        outside.write_text("mine\n")
        (d / ".data/history.jsonl").symlink_to(outside)
        report.write_report(d)
        self.assertEqual(outside.read_text(), "mine\n")
        self.assertTrue((d / ".data/history.jsonl").is_symlink())
        self.assertTrue((d / "REPORT.md").read_text().startswith("# QA Report — PROJ-1: "))  # the report is written
        (d / ".data/history.jsonl").unlink()
        (d / ".data/history.jsonl").mkdir()  # can't be read or replaced
        (d / "REPORT.md").unlink()
        self.assertEqual(cli("report", str(d))[0], 0)  # best effort: a history problem never fails the report
        self.assertTrue((d / "REPORT.md").is_file())


class NextAction(Rendering):
    """`qa-mem next-action <run> <slug>`: after each explorer, continue, recover the sign-in once, or stop."""

    def folder(self, *runs):
        import time

        self.n = getattr(self, "n", 0) + 1  # a folder of its own each time: an earlier run file would make a streak
        d = self.rundir(f"2026-11-25-multi-{self.n}", plan={"kind": "ticket", "tickets": [], "cases": []})
        for i, (slug, run) in enumerate(runs):
            f = d / f".data/run-{slug}.json"
            f.write_text(json.dumps(run))
            os.utime(f, (time.time() - 100 + i, time.time() - 100 + i))
        return d

    def test_a_page_blocker_continues_a_session_one_recovers_a_browser_one_stops(self):
        blocked = lambda scope=None, summary="403 for this account": {
            "status": "BLOCKED",
            "summary": summary,
            **({"block_scope": scope} if scope else {}),
        }
        d = self.folder(("ok", {"status": "COMPLETED"}), ("admin", blocked("page")))
        self.assertEqual(runstate.next_action(d, "admin")["action"], "continue")
        self.assertEqual(runstate.next_action(d, "ok")["action"], "continue")
        for scope, summary, action in (
            (None, "session expired, run /qa-sdet:qa-login", "recover_sso"),
            (None, "browser profile in use: another qa-sdet browser", "abort"),
            ("browser", "x", "abort"),
            (None, "the page returned 500", "continue"),
        ):
            d = self.folder(("p", blocked(scope, summary)))
            self.assertEqual(runstate.next_action(d, "p")["action"], action, summary)
        self.assertEqual(runstate.next_action(d, "missing")["action"], "abort")  # no run file: the explorer died
        code, out, _ = cli("next-action", str(d), "p")
        self.assertEqual((code, json.loads(out)["block_scope"]), (0, "page"))

    def test_a_blocked_run_the_tool_closed_is_read_like_a_written_one(self):
        """Step 1's blocked start is a `qa-mem record` of the status, then `qa-mem finish --close`: the coordinator
        reads the same answer from that file as from a hand-written one."""
        import time
        from unittest import mock

        from qa_sdet import session

        self.config(qaBaseUrl="https://qa.example.com")
        d = self.folder()
        brief = d / ".data/brief-p.md"
        brief.write_text("route: /p\ntarget: https://qa.example.com/p\nrun_id: ticket-p-1\nmode: ticket\n")
        os.utime(brief, (time.time() - 60,) * 2)
        q = lambda *a: cli(a[0], str(d), "--slug", "p", *a[1:])
        for scope, summary, action in (
            ("session", "session expired, run /qa-sdet:qa-login", "recover_sso"),
            ("browser", "browser profile in use: another qa-sdet browser", "abort"),
        ):
            with mock.patch.object(session, "pw", return_value=(False, "not open")):
                self.assertEqual(
                    q("record", json.dumps({"status": "BLOCKED", "block_scope": scope, "summary": summary}))[0], 0
                )
                self.assertEqual(q("finish", "--close")[0], 0)
            self.assertEqual(runstate.next_action(d, "p")["action"], action, summary)

    def test_two_page_blockers_in_a_row_stop_the_batch(self):  # the QA app may be down
        d = self.folder(
            ("a", {"status": "BLOCKED", "block_scope": "page", "summary": "500"}),
            ("b", {"status": "BLOCKED", "block_scope": "page", "summary": "500"}),
        )
        self.assertEqual(runstate.next_action(d, "a")["action"], "continue")  # the coordinator asks after each route
        nxt = runstate.next_action(d, "b")
        self.assertEqual(nxt["action"], "abort")
        self.assertIn("2 pages in a row", nxt["reason"])

    def test_a_page_blocker_on_the_ticket_before_counts_in_the_row(self):
        """One folder per ticket: ticket A's last route and ticket B's first, both blocked, are 2 pages in a row."""
        import time

        blocked = {"status": "BLOCKED", "block_scope": "page", "summary": "500"}
        a, b, later = self.folder(("a", blocked)), self.folder(("b", blocked)), self.folder(("c", blocked))
        self.assertEqual(runstate.next_action(a, "a")["action"], "continue")
        (b / ".data/brief-b.md").write_text("route: /b\n")  # dispatched right after that answer
        os.utime(b / ".data/run-b.json", (time.time() + 60,) * 2)
        nxt = runstate.next_action(b, "b")
        self.assertEqual(nxt["action"], "abort", nxt)
        self.assertIn("2 pages in a row", nxt["reason"])
        self.assertEqual(runstate.next_action(a, "a")["action"], "continue")  # control: a blocker from an hour ago
        (later / ".data/brief-c.md").write_text("route: /c\n")
        os.utime(later / ".data/brief-c.md", (time.time() + 3600,) * 2)
        os.utime(later / ".data/run-c.json", (time.time() + 3660,) * 2)
        self.assertEqual(runstate.next_action(later, "c")["action"], "continue")

    def test_a_route_that_ran_since_the_ticket_before_breaks_the_row(self):
        """Ticket A ends on a page blocker; ticket B's first route completes, its second is blocked: not in a row."""
        import time

        blocked, ok = {"status": "BLOCKED", "block_scope": "page", "summary": "500"}, {"status": "COMPLETED"}
        a, b = self.folder(("a", blocked)), self.folder(("b1", ok), ("b2", blocked))
        self.assertEqual(runstate.next_action(a, "a")["action"], "continue")
        (b / ".data/brief-b1.md").write_text("route: /b1\n")
        os.utime(b / ".data/run-b1.json", (time.time() + 30,) * 2)
        self.assertEqual(runstate.next_action(b, "b1")["action"], "continue")
        (b / ".data/brief-b2.md").write_text("route: /b2\n")
        os.utime(b / ".data/brief-b2.md", (time.time() + 40,) * 2)
        os.utime(b / ".data/run-b2.json", (time.time() + 60,) * 2)
        nxt = runstate.next_action(b, "b2")
        self.assertEqual(nxt["action"], "continue", nxt)
        # control, three tickets: A blocked, C's one route completed, then B's first route blocked
        a, c, b = self.folder(("a", blocked)), self.folder(("c", ok)), self.folder(("b", blocked))
        self.assertEqual(runstate.next_action(a, "a")["action"], "continue")
        (c / ".data/brief-c.md").write_text("route: /c\n")
        os.utime(c / ".data/run-c.json", (time.time() + 30,) * 2)
        self.assertEqual(runstate.next_action(c, "c")["action"], "continue")
        (b / ".data/brief-b.md").write_text("route: /b\n")
        os.utime(b / ".data/brief-b.md", (time.time() + 40,) * 2)
        os.utime(b / ".data/run-b.json", (time.time() + 60,) * 2)
        nxt = runstate.next_action(b, "b")
        self.assertEqual(nxt["action"], "continue", nxt)

    def test_a_resumed_run_starts_a_new_streak(self):  # its run files from the stopped session are no streak
        blocked = {"status": "BLOCKED", "block_scope": "page", "summary": "403"}
        d = self.folder(("a", blocked))
        self.assertEqual(runstate.next_action(d, "a")["action"], "continue")
        (d / ".data/run-b.json").write_text(json.dumps({**blocked, "summary": "500"}))
        self.assertEqual(runstate.next_action(d, "b")["action"], "abort")  # 2 in a row: the run stops
        (d / ".data/run-a.json").write_text(json.dumps(blocked))  # --resume: /a first again, still a 403
        os.utime(d / ".data/run-a.json")
        self.assertEqual(runstate.next_action(d, "a")["action"], "continue")
        self.assertEqual(
            runstate.next_action(d, "a")["action"], "continue"
        )  # asked twice about one result: same answer

    def test_a_session_stopped_after_a_page_blocker_does_not_carry_its_streak(self):  # the user interrupted it
        import time

        blocked = {"status": "BLOCKED", "block_scope": "page", "summary": "403"}
        d = self.folder(("a", blocked))
        self.assertEqual(runstate.next_action(d, "a")["action"], "continue")  # one so far
        time.sleep(0.01)
        (d / ".data/brief-b.md").write_text("b")  # /b was dispatched, then the session stopped: no answer for it
        (d / ".data/brief-c.md").write_text("c")  # --resume starts with /c, also blocked
        (d / ".data/run-c.json").write_text(json.dumps(blocked))
        self.assertEqual(runstate.next_action(d, "c")["action"], "continue")
        d2 = self.folder(("a", blocked))
        self.assertEqual(runstate.next_action(d2, "a")["action"], "continue")  # stopped right after this answer
        (d2 / ".data/run-a.json").write_text(json.dumps(blocked))  # --resume runs /a again, still a 403
        os.utime(d2 / ".data/run-a.json", (time.time() + 5, time.time() + 5))
        self.assertEqual(runstate.next_action(d2, "a")["action"], "continue")

    def test_a_sign_in_recovered_mid_row_keeps_the_row(
        self,
    ):  # /b blocked, /c's sign-in recovered, /c blocked: 2 in a row
        import time

        d = self.folder(("b", {"status": "BLOCKED", "block_scope": "page", "summary": "500"}))
        self.assertEqual(runstate.next_action(d, "b")["action"], "continue")
        (d / ".data/run-c.json").write_text(json.dumps({"status": "BLOCKED", "block_scope": "session", "summary": "x"}))
        self.assertEqual(runstate.next_action(d, "c")["action"], "recover_sso")
        (d / ".data/run-c.json").write_text(json.dumps({"status": "BLOCKED", "block_scope": "page", "summary": "500"}))
        os.utime(d / ".data/run-c.json", (time.time() + 5, time.time() + 5))
        self.assertEqual(runstate.next_action(d, "c")["action"], "abort")

    def test_a_route_dispatched_again_whose_explorer_wrote_nothing_stops(self):  # its run file is the earlier one's
        import time

        for status in ("COMPLETED", "INCOMPLETE", "BLOCKED"):
            d = self.folder(("a", {"status": status, "block_scope": "page", "summary": "500"}))
            (d / ".data/brief-a.md").write_text("a")  # --resume / --retest dispatched /a again; its explorer died
            nxt = runstate.next_action(d, "a")
            self.assertEqual((nxt["action"], nxt["reason"]), ("abort", "explorer ended without a run file"), status)
            time.sleep(0.01)
            (d / ".data/run-a.json").write_text(json.dumps({"status": "COMPLETED"}))  # this time it wrote one
            self.assertEqual(runstate.next_action(d, "a")["action"], "continue", status)

    def test_block_scope_is_checked_at_ingest(self):
        from qa_sdet import ingest

        with self.assertRaises(ValueError):
            ingest.check_run({"run_id": "r", "status": "BLOCKED", "block_scope": "planet"})
        ingest.check_run({"run_id": "r", "status": "BLOCKED", "block_scope": "session"})


if __name__ == "__main__":
    unittest.main()
