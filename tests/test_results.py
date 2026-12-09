"""What a run folder's files say (qa_sdet.results): the verdict, merged cases, and earlier results a re-run keeps."""

import json
import time
import unittest
from unittest import mock

from support import PLAN1, PLAN1_ANSWERED, RUN1, Base, Rendering, core, section

from qa_sdet import impact_map, report, report_blocks, report_sections, results, run_folder, runstate


def run_state(d):
    """A run folder's state as plan-find --run reports it (its latest_run)."""
    return runstate.plan_find(core.project_of(d), run_dir=d)["latest_run"]


def ticket_results(plan, runs):
    """Each plan ticket's TicketVerdict, as folder_results reads a folder with this plan and these run files."""
    return results.folder_results(
        "qa-out/tickets/x", results.FolderRead(plan=plan, runs=list(runs), warnings=[], unread=[])
    ).tickets


def vw(x: results.TicketVerdict):
    """(verdict, reason) of a ticket's results."""
    return x.v, x.why


class Verdict(unittest.TestCase):
    """results.verdict: PASS, PASS WITH NOTES, FAIL or BLOCKED for one ticket, and which bugs count as its own."""

    def case(self, cid, status, ac="AC-1", route="/form", **kw):
        return {"id": cid, "ticket": "T-1", "ac": ac, "route": route, "status": status, "notes": "", "actual": "", **kw}

    def test_four_outcomes(self):
        v = results.verdict
        self.assertEqual(
            v("T-1", [self.case("TC-1", "PASS"), self.case("TC-2", "PASS")], []), ("PASS", "all 2 cases passed")
        )
        for missing in (None, ""):  # a case with no status was not run: BLOCKED, never a pass (mutation testing)
            self.assertEqual(v("T-1", [self.case("TC-1", "PASS"), self.case("TC-2", missing)], [])[0], "BLOCKED")
        self.assertEqual(
            v(
                {"key": "T-1"},
                [self.case("TC-1", "PASS"), self.case("TC-3", "FAIL", "AC-2")],
                [{"id": "BUG-1", "ticket": "T-1", "severity": "HIGH", "classification": "CONFIRMED"}],
            ),
            ("FAIL", "TC-3 failed (AC-2); BUG-1 HIGH"),
        )
        self.assertEqual(
            v(
                "T-1",
                [self.case("TC-1", "PASS")],
                [{"id": "BUG-4", "route": "/form", "severity": "CRITICAL", "classification": "CONFIRMED"}],
            )[0],
            "PASS WITH NOTES",
        )  # untagged bug on one of its routes: found there, not its own
        self.assertEqual(
            v("T-1", [self.case("TC-1", "PASS"), self.case("TC-5", "NOT_RUN", notes="session expired")], []),
            ("BLOCKED", "TC-5 not run"),  # what it said is under its AC in REPORT.md, once
        )
        self.assertEqual(v("T-1", [self.case("TC-5", "BLOCKED")], [])[0], "BLOCKED")
        same = [self.case(f"TC-{i}", "BLOCKED", notes="browser can't start") for i in range(1, 13)]
        self.assertEqual(v("T-1", same, []), ("BLOCKED", "12 cases (TC-1–TC-12) blocked"))
        self.assertEqual(v("T-1", [self.case("TC-1", "PASS", ticket="T-2")], []), ("BLOCKED", "no test cases"))
        self.assertEqual(v("T-1", [self.case("TC-1", "QUESTION")], []), ("PASS WITH NOTES", "TC-1 open question"))
        self.assertEqual(
            v(
                "T-1",
                [self.case("TC-1", "PASS", bug="BUG-2")],
                [{"id": "BUG-2", "route": "/other", "severity": "HIGH", "classification": "SUSPECTED"}],
            ),
            ("PASS WITH NOTES", "BUG-2 HIGH suspected"),
        )  # referenced by a case; suspected isn't FAIL
        self.assertEqual(
            v(
                "T-1",
                [self.case("TC-1", "PASS")],
                [
                    {
                        "id": "BUG-9",
                        "route": "/other",
                        "ticket": "T-2",
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                    }
                ],
            )[0],
            "PASS",
        )  # another ticket's bug

    def test_an_open_blocking_question_keeps_its_ticket_from_a_plain_pass(self):  # all cases passed, the rule undecided
        cases = [self.case("TC-1", "PASS"), self.case("TC-2", "PASS", ticket="T-2", route="/list")]
        v = lambda key, *qs, cs=cases: results.verdict(
            key,
            cs,
            [],
            results.Testing(
                known=["T-1", "T-2"], questions=results.question_items({"questions": list(qs)}, "test plan")
            ),
        )
        both = "Q1 [BLOCKING] Is 130 itself allowed?"  # untagged (a string can't name a ticket): every ticket's
        self.assertEqual([v(k, both) for k in ("T-1", "T-2")], [("PASS WITH NOTES", "Q1 open blocking question")] * 2)
        mine = {"text": "Q2 [BLOCKING] Which role may edit?", "ticket": " t-2"}
        self.assertEqual(
            (v("T-1", mine)[0], v("T-2", mine)), ("PASS", ("PASS WITH NOTES", "Q2 open blocking question"))
        )
        unknown = {**mine, "ticket": "OTHER-9"}  # a key outside the plan is no tag, as for bugs
        self.assertEqual(v("T-1", unknown)[0], "PASS WITH NOTES")
        for not_blocking in ({"text": both, "status": "Resolved", "answer": "Yes"}, "Q3 [HIGH] Units?", "Q4 [LOW] x"):
            self.assertEqual(v("T-1", not_blocking)[0], "PASS", not_blocking)
        self.assertEqual(
            v("T-1", "[blocking] no number here"),
            ("PASS WITH NOTES", "1 open blocking question"),  # its text is in What to do
        )
        self.assertEqual(v("T-1", "[blocking] no number here", "[BLOCKING] nor here")[1], "2 open blocking questions")
        # it is named first, so the pass draft's Notes line never cuts it off
        busy = [self.case(f"TC-{i}", "QUESTION") for i in range(1, 5)]
        self.assertTrue(v("T-1", both, cs=busy)[1].startswith("Q1 open blocking question; TC-1 open question"))
        self.assertEqual(v("T-1", both, cs=[self.case("TC-1", "FAIL")])[0], "FAIL")  # worse verdicts still win
        self.assertEqual(
            results.verdict(
                "T-1",
                cases,
                [],
                results.Testing(started=False, questions=results.question_items({"questions": [both]}, "")),
            )[0],
            "NOT STARTED",
        )

    def test_a_bug_named_only_by_a_case_of_no_ticket_still_counts_on_its_route(self):  # it was nobody's: a false PASS
        bug = [{"id": "BUG-1", "route": "/form", "severity": "HIGH", "classification": "CONFIRMED"}]
        own = self.case("TC-9", "FAIL", ticket=None, bug="BUG-1", actual="two zones saved")  # an explorer's own case
        for known in ((), ("T-1", "T-2")):
            got = results.verdict("T-1", [self.case("TC-1", "PASS"), own], bug, results.Testing(known=known))
            self.assertEqual(got, ("PASS WITH NOTES", "BUG-1 HIGH found on its page, not by its cases"), known)

    def test_a_ticket_fails_for_its_own_bugs_only(self):
        """Stated by a team: a serious bug on the ticket's page that the ticket did not cause must not fail it. Its
        own: tagged with its key, or named by one of its cases. Any other bug on its routes is a note."""
        bug = lambda **more: [
            {"id": "BUG-1", "route": "/form", "severity": "CRITICAL", "classification": "CONFIRMED", **more}
        ]
        passed = [self.case("TC-1", "PASS")]
        v = lambda cases, bugs: results.verdict("T-1", cases, bugs)
        self.assertEqual(v(passed, bug()), ("PASS WITH NOTES", "BUG-1 CRITICAL found on its page, not by its cases"))
        self.assertEqual(v(passed, bug(ticket=" t-1")), ("FAIL", "BUG-1 CRITICAL"))
        self.assertEqual(v([self.case("TC-1", "PASS", bug="BUG-1")], bug())[0], "FAIL")
        self.assertEqual(v(passed, bug(severity="LOW")), ("PASS WITH NOTES", "BUG-1 LOW"))  # as before
        self.assertEqual(v(passed, bug(severity="LOW", ticket="T-1")), ("PASS WITH NOTES", "BUG-1 LOW"))

    def test_known_bug_named_by_hash_belongs_to_that_ticket_only(self):
        cases = [
            {"id": "TC-1", "ticket": "A-1", "route": "/list", "status": "PASS"},
            {"id": "TC-2", "ticket": "B-1", "route": "/list", "status": "PASS", "bug": "known 0123456789ab"},
        ]
        for raw in ("0123456789abcdef", "#0123456789ab", "0123456789ab (known)"):
            known = [{"hash": raw, "route": "/list", "severity": "HIGH", "classification": "CONFIRMED", "title": "x"}]
            self.assertEqual(results.verdict("A-1", cases, known)[0], "PASS", raw)
            self.assertEqual(results.verdict("B-1", cases, known)[0], "FAIL", raw)

    def test_multi_ticket_runs(self):
        v = results.verdict
        # shared /form: an untagged bug named by T-2's failing case is T-2's, not T-1's
        cases = [self.case("TC-1", "PASS"), self.case("TC-2", "FAIL", ticket="T-2", bug="BUG-1", actual="131 saved")]
        bug = [{"id": "BUG-1", "route": "/form", "severity": "HIGH", "classification": "CONFIRMED"}]
        self.assertEqual(v("T-1", cases, bug), ("PASS", "all 1 cases passed"))
        self.assertEqual(v("T-2", cases, bug), ("FAIL", "TC-2 failed (AC-1); BUG-1 HIGH"))
        # a case covering two AC covers both; an AC without a case is a note, not a PASS
        t = {"key": "T-1", "acs": [{"id": "AC-1"}, {"id": "AC-2"}, {"id": "AC-3", "text": "x"}]}
        two = [self.case("TC-1", "PASS", ac="AC-1, AC-2")]
        self.assertEqual(v(t, two, []), ("PASS WITH NOTES", "AC-3 has no test case"))  # REPORT.md: test_report
        # a route skipped after another explorer was BLOCKED: say which route has no result
        self.assertEqual(
            v("T-1", [self.case("TC-1", "NOT_RUN", route="/list")], []),
            ("BLOCKED", "TC-1 not run: no result reported for /list"),
        )
        said = self.case("TC-1", "NOT_RUN", route="/list", actual="Not testable: faults are off")
        self.assertEqual(v("T-1", [said], []), ("BLOCKED", "TC-1 not run"))  # what it saw is a result too
        # a re-sighted known bug (hash, no draft) says so
        self.assertEqual(
            v(
                "T-1",
                [self.case("TC-1", "PASS")],
                [
                    {
                        "hash": "abc123abc123",
                        "route": "/form",
                        "title": "Save 500",
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                    }
                ],
            ),
            ("PASS WITH NOTES", "known bug Save 500 HIGH found on its page, not by its cases"),
        )

    def test_several_failures_named_and_never_quoted_cut(self):  # "TC-3 failed (AC-1): … at 1…; …; +4 more"
        acts = [
            "Speed 131 shows 'Saved zone \"qa-sdet-zone-c\" at 131 km/h', no error",
            "55.5 saved",
            "blank saved as 0",
            "1000 saved",
        ]
        cases = [self.case(f"TC-{i}", "FAIL", ac="AC-1" if i < 4 else "AC-10", actual=a) for i, a in enumerate(acts, 1)]
        bugs = [
            {"id": f"BUG-{i}", "ticket": "T-1", "severity": "HIGH", "classification": "CONFIRMED"} for i in (1, 2, 3)
        ]
        self.assertEqual(
            results.verdict("T-1", cases, bugs),
            ("FAIL", "4 cases failed (TC-1, TC-2, TC-3, TC-4) on AC-1, AC-10; BUG-1 HIGH; BUG-2 HIGH; +1 more"),
        )
        v, why = results.verdict("T-1", cases[:1], [])
        self.assertEqual(why, "TC-1 failed (AC-1)")  # what it saw is under its AC, whole
        stuck = self.case(
            "TC-12", "NOT_RUN", actual="Not testable: faults are off", notes="The 0 seen comes from the 404"
        )
        self.assertEqual(results.verdict("T-1", [stuck], [])[1], "TC-12 not run")
        said = report_blocks.actual_said({**stuck, "title": "t"})  # its row's Actual
        self.assertEqual(said, "The run ended before this test. Not testable: faults are off.")
        nine = [self.case(f"TC-{i}", "FAIL") for i in range(1, 10)]
        self.assertEqual(
            results.verdict("T-1", nine, [])[1], "9 cases failed (TC-1, TC-2, TC-3, TC-4, TC-5, TC-6, +3) on AC-1"
        )

    def test_an_untagged_or_mistagged_serious_bug_is_a_note_on_its_ticket(self):
        case = {"id": "TC-1", "ticket": "S-1", "route": "/incidents", "status": "PASS", "notes": "", "actual": ""}
        serious = {"severity": "CRITICAL", "classification": "CONFIRMED", "id": "BUG-1"}
        for bug in (
            {**serious, "route": "/incidents/:id", "target": "/incidents"},  # a record opened from the list page
            {**serious, "route": "/incidents", "ticket": "none"},
        ):
            self.assertEqual(results.verdict("S-1", [case], [bug])[0], "PASS WITH NOTES", bug)
        own = {**serious, "route": "/incidents", "ticket": "s-1 "}
        self.assertEqual(results.verdict("S-1", [case], [own])[0], "FAIL")
        other = {**serious, "route": "/elsewhere", "target": "/elsewhere"}
        self.assertEqual(results.verdict("S-1", [case], [other])[0], "PASS")
        self.assertEqual(
            results.run_bugs([("a", {"target": "/incidents", "bugs": [{"route": "/incidents/4521", "title": "t"}]})])[
                0
            ]["target"],
            "/incidents",
        )

    def test_bug_tagged_with_a_plan_ticket_that_has_no_cases_stays_with_it(self):
        case = lambda cid, t: {"id": cid, "ticket": t, "route": "/form", "status": "PASS", "notes": "", "actual": ""}
        cases = [case("TC-1", "S-1"), case("TC-3", "S-2")]
        bug = {"id": "BUG-1", "ticket": "S-3", "route": "/form", "severity": "HIGH", "classification": "CONFIRMED"}
        keys = ["S-1", "S-2", "S-3"]
        self.assertEqual(
            [results.verdict(k, cases, [bug], results.Testing(known=keys))[0] for k in keys], ["PASS", "PASS", "FAIL"]
        )

    def test_a_bug_tagged_with_two_plan_tickets_is_each_ones_own(self):
        """`ticket` written as two keys ("S-1, S-2") names both: read as no tag, a HIGH bug was only a note on each."""
        case = lambda cid, t: {"id": cid, "ticket": t, "route": "/form", "status": "PASS", "notes": "", "actual": ""}
        cases = [case("TC-1", "S-1"), case("TC-3", "S-2"), case("TC-5", "S-3")]
        keys = ["S-1", "S-2", "S-3"]
        for tag in ("S-1, S-2", "s-1 S-2", "S-1/S-2", ["S-1", "S-2"]):
            bug = {"id": "BUG-1", "ticket": tag, "route": "/form", "severity": "HIGH", "classification": "CONFIRMED"}
            got = [results.verdict(k, cases, [bug], results.Testing(known=keys))[0] for k in keys]
            self.assertEqual(got, ["FAIL", "FAIL", "PASS"], tag)

    def test_a_plan_that_strays_from_its_contract_is_no_plain_pass(self):
        """An AC with no id, a drift that is not text, questions written as one string, a failed case naming a ticket
        the plan doesn't have: each was dropped unread, and what it said no longer kept the ticket from a plain PASS."""
        ok = {"id": "TC-1", "ticket": "S-1", "ac": "AC-1", "route": "/f", "status": "PASS", "notes": "", "actual": "x"}
        ac = {"id": "AC-1", "text": "Saves"}
        self.assertEqual(results.verdict({"key": "S-1", "acs": [ac]}, [ok], [])[0], "PASS")  # control
        for acs in ([ac, {"text": "Shows total"}], [ac, {"id": None, "text": "t"}], [ac, "Shows total"]):
            v = results.verdict({"key": "S-1", "acs": acs}, [ok], [])
            self.assertEqual((v[0], "1 AC with no id" in v[1]), ("PASS WITH NOTES", True), v)
        for drift in (True, ["AC-1 reworded"], {"AC-1": "reworded"}):
            v = results.verdict({"key": "S-1", "acs": [ac], "drift": drift}, [ok], [])
            self.assertEqual((v[0], "requirements changed" in v[1]), ("PASS WITH NOTES", True), (drift, v))
        self.assertEqual(results.verdict({"key": "S-1", "acs": [ac], "drift": False}, [ok], [])[0], "PASS")
        qs = results.question_items({"questions": "Q1 [BLOCKING] Is 0 valid?"}, "test plan")
        v = results.verdict({"key": "S-1", "acs": [ac]}, [ok], [], results.Testing(known=["S-1"], questions=qs))
        self.assertEqual(v[0], "PASS WITH NOTES", v)
        known = results.Testing(known=["S-1", "S-2"])
        # a shared case ("S-1, S-2", ["S-1"]) is each named ticket's own: merged_cases decides it (the test below)
        lost = {"id": "TC-2", "ticket": "S1", "ac": "AC-2", "route": "/f", "status": "FAIL", "notes": "", "actual": "x"}
        v = results.verdict({"key": "S-1", "acs": [ac]}, [ok, lost], [], known)
        self.assertEqual((v[0], "TC-2 failed and names no plan ticket (S1)" in v[1]), ("PASS WITH NOTES", True), v)
        passed = {**ok, "id": "TC-3", "ticket": "S1"}
        self.assertEqual(results.verdict({"key": "S-1", "acs": [ac]}, [ok, passed], [], known)[0], "PASS")

        # its PASS results can't be trusted
        cases = [self.case("TC-1", "PASS")]
        blocked = {
            "target": "/form",
            "status": "Blocked",
            "summary": "session expired, run /qa-sdet:qa-login",
            "cases": [{"id": "TC-1", "status": "PASS"}],
        }
        self.assertEqual(
            results.verdict("T-1", cases, [], results.Testing(runs=[("form", blocked)])),
            ("BLOCKED", "the run on /form ended BLOCKED: session expired, run /qa-sdet:qa-login"),
        )
        by_id = {**blocked, "target": "https://qa.example/elsewhere"}  # it reported the ticket's case
        self.assertEqual(results.verdict("T-1", cases, [], results.Testing(runs=[("x", by_id)]))[0], "BLOCKED")
        other = {"target": "/list", "status": "BLOCKED", "cases": []}  # another ticket's page
        self.assertEqual(results.verdict("T-1", cases, [], results.Testing(runs=[("list", other)]))[0], "PASS")
        incomplete = {**blocked, "status": "INCOMPLETE"}  # its stop check was not clean: no clean pass (#225)
        self.assertEqual(
            results.verdict("T-1", cases, [], results.Testing(runs=[("form", incomplete)])),
            ("BLOCKED", "the run on /form did not finish (INCOMPLETE): finish or re-run that page"),
        )
        done = {**blocked, "status": "COMPLETED"}
        self.assertEqual(results.verdict("T-1", cases, [], results.Testing(runs=[("form", done)]))[0], "PASS")

    def test_a_case_naming_no_plan_ticket_that_did_not_pass_is_no_plain_pass(self):
        """Found by audit: such a case counted only when it failed. One a run blocked, or never reached, was dropped
        unread too, and a one-ticket plan whose other case on the same AC passed got a plain PASS."""
        plan = {
            "tickets": [{"key": "S-1", "acs": [{"id": "AC-1", "text": "Saves"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "S-1", "ac": "AC-1", "route": "/f"},
                {"id": "TC-2", "ticket": "S1", "ac": "AC-1", "route": "/f"},
            ],
        }

        def verdict(status):
            cases = [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": status}]
            runs = [("f", {"status": "COMPLETED", "cases": cases})]
            x = ticket_results(plan, runs)["S-1"]
            return x.v, x.why, x.qa_status

        self.assertEqual(
            verdict("PASS"), ("PASS", "all 1 cases passed", "PASSED")
        )  # control: a stray pass hides nothing
        said = {"FAIL": "failed", "BLOCKED": "blocked", "NOT_RUN": "not run", "QUESTION": "has an open question"}
        for status, word in said.items():
            v, why, qa = verdict(status)
            # found by audit: its QA Status read PASSED, so the Jira comment said PASS over a failed case
            self.assertEqual(
                (v, f"TC-2 {word} and names no plan ticket (S1)" in why, qa), ("PASS WITH NOTES", True, "BLOCKED")
            )

    @staticmethod
    def two_tickets(ticket):
        """A plan of PROJ-1 and PROJ-2 (each AC-1) whose TC-3 names `ticket`, and a run on /a where TC-1 and TC-2
        passed and TC-3 failed with BUG-1, a CONFIRMED CRITICAL bug tagged with no ticket."""
        acs = [{"id": "AC-1", "text": "Works"}]
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": acs}, {"key": "PROJ-2", "acs": acs}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/a"},
                {"id": "TC-2", "ticket": "PROJ-2", "ac": "AC-1", "route": "/a"},
                {"id": "TC-3", "ticket": ticket, "ac": "AC-1", "route": "/a"},
            ],
        }
        bug = {"route": "/a", "title": "Crash", "severity": "CRITICAL", "classification": "CONFIRMED"}
        run = {
            "target": "/a",
            "build": "1.0",
            "status": "COMPLETED",
            "cases": [
                {"id": "TC-1", "status": "PASS"},
                {"id": "TC-2", "status": "PASS"},
                {"id": "TC-3", "status": "FAIL", "bug": "BUG-1", "actual": "crashed"},
            ],
            "bugs": [{**bug, "draft_path": "bugs/BUG-1.md"}],
        }
        return plan, [("run-a.json", run)]

    def test_a_case_naming_several_plan_tickets_is_each_ones_own(self):
        """Found by audit: a case whose `ticket` named two plan keys, or one in a list, was no ticket's: its FAIL and
        its CONFIRMED CRITICAL bug left every ticket PASSED, and the Jira comment said PASS."""
        both = ("PROJ-1", "PROJ-2")
        for shared, owners in (
            ("PROJ-1, PROJ-2", both),
            (" proj-2;PROJ-1 ", both),
            (["PROJ-1"], ("PROJ-1",)),
            (["proj-2", "PROJ-1"], both),
        ):
            with self.subTest(shared=shared):
                plan, runs = self.two_tickets(shared)
                tc3 = results.merged_cases(plan, runs)[2]
                self.assertEqual((tc3["ticket"], tc3["tickets"]), (", ".join(owners), list(owners)))
                for key, x in ticket_results(plan, runs).items():
                    mine = key in owners
                    self.assertEqual((x.v, x.qa_status), ("FAIL", "FAILED") if mine else ("PASS", "PASSED"), key)
                    self.assertEqual(("TC-3 failed" in x.why, [b["id"] for b in x.bugs]), (mine, ["BUG-1"] * mine))
                    self.assertEqual((x.passed, x.total), (1, 2) if mine else (1, 1))

    def test_a_case_naming_a_key_the_plan_lacks_keeps_every_ticket_from_passing(self):
        """Found by audit: a misspelt key ("PROJ1", "PROJ-11") left a failed case with a CONFIRMED CRITICAL bug out of
        every verdict but as a note: each ticket read PASSED. Now each is BLOCKED, the case and its key named, and the
        bug it found on their page is theirs as found there (no case of theirs names it)."""
        for stray in ("PROJ1", "PROJ-11", ["PROJ1"], "PROJ-1, PROJ1"):
            with self.subTest(stray=stray):
                plan, runs = self.two_tickets(stray)
                said = stray[0] if isinstance(stray, list) else stray
                self.assertEqual(results.merged_cases(plan, runs)[2]["tickets"], [])
                for key, x in ticket_results(plan, runs).items():
                    self.assertEqual((x.v, x.qa_status), ("PASS WITH NOTES", "BLOCKED"), key)
                    self.assertIn(f"TC-3 failed and names no plan ticket ({said})", x.why)
                    self.assertIn("BUG-1 CRITICAL found on its page, not by its cases", x.why)
                    self.assertEqual([b["id"] for b in x.bugs], ["BUG-1"])
        plan, runs = self.two_tickets("PROJ1")
        runs[0][1]["cases"][2] = {"id": "TC-3", "status": "PASS"}
        runs[0][1]["bugs"] = []
        got = ticket_results(plan, runs)  # control: a stray pass leaves nothing unverified
        self.assertEqual({k: (x.v, x.qa_status) for k, x in got.items()}, dict.fromkeys(got, ("PASS", "PASSED")))

    def test_a_blocked_ticket_names_two_reasons_and_counts_the_rest(self):  # mutation testing: the cut was unchecked
        silent = {"target": "/form", "status": "BLOCKED", "cases": []}  # a run that gave no summary
        testing = results.Testing(runs=[("form", silent)])
        passed = [self.case("TC-3", "PASS")]
        self.assertEqual(results.verdict("T-1", passed, [], testing), ("BLOCKED", "the run on /form ended BLOCKED"))
        stuck = [self.case("TC-1", "BLOCKED"), self.case("TC-2", "NOT_RUN", notes="time")]
        self.assertEqual(
            results.verdict("T-1", stuck + passed, [], testing), ("BLOCKED", "TC-1 blocked; TC-2 not run; +1 more")
        )
        unread = results.Testing(unread=["run-a.json", "run-b.json", "run-c.json"])
        self.assertEqual(
            results.verdict("T-1", passed, [], unread),
            (
                "BLOCKED",
                "run-a.json unreadable: its results are not counted; "
                "run-b.json unreadable: its results are not counted; +1 more",
            ),
        )

    def test_a_case_marked_prior_counts_only_as_a_pass_not_re_run_here(self):  # mutation testing: the mark was unread
        kept = self.case("TC-2", "PASS", prior=True, build="1.42")
        cases = [self.case("TC-1", "PASS"), kept]
        self.assertEqual(results.verdict("T-1", cases, []), ("PASS", "all 1 cases passed"))  # not one of this run's
        self.assertEqual(
            results.verdict("T-1", cases, [], results.Testing(prior_passed=[kept])),
            ("PASS WITH NOTES", "1 case verified on prior build 1.42; not re-run here"),
        )
        older = self.case("TC-3", "PASS", prior=True, build="1.41")
        self.assertEqual(
            results.verdict("T-1", [*cases, older], [], results.Testing(prior_passed=[kept, older]))[1],
            "2 cases verified on prior build 1.41, 1.42; not re-run here",
        )

    def test_severity_and_classification_read_by_their_first_word(self):  # "Confirmed (2/2)" was no CONFIRMED
        cases = [self.case("TC-1", "PASS")]
        bug = {
            "id": "BUG-1",
            "route": "/form",
            "ticket": "T-1",
            "severity": "High ",
            "classification": "Confirmed (2/2)",
        }
        self.assertEqual(results.verdict("T-1", cases, [bug]), ("FAIL", "BUG-1 HIGH"))  # no second class in the reason
        self.assertEqual(results.verdict("T-1", cases, [{**bug, "severity": "critical - data loss"}])[0], "FAIL")
        for weak in (
            {**bug, "classification": "Not confirmed"},
            {**bug, "classification": "SUSPECTED"},
            {**bug, "severity": "MEDIUM (high impact later)"},
        ):
            self.assertEqual(results.verdict("T-1", cases, [weak])[0], "PASS WITH NOTES", weak)


class TicketOutcome(unittest.TestCase):
    """A ticket's outcome, disposition and counts, decided once by ticket_verdict: every report only prints them."""

    T = {"key": "S-1", "acs": [{"id": "AC-1"}]}
    RUN = ("run-a.json", {"target": "/a", "status": "COMPLETED"})

    def got(self, statuses, bugs=(), questions=(), ticket=None, unread=(), prior=()):
        """The TicketVerdict of S-1 with one case per status (TC-1, TC-2, ...), on AC-1."""
        case = lambda n, st, **kw: {"id": f"TC-{n}", "ticket": "S-1", "ac": "AC-1", "status": st, **kw}
        cases = [case(n, st) for n, st in enumerate(statuses, 1)]
        cases += [
            case(n, "PASS", prior=True, build="1.0") for n in range(len(statuses) + 1, len(statuses) + 1 + len(prior))
        ]
        testing = results.Testing(
            known=["S-1"],
            runs=[self.RUN],
            prior_passed=results.prior_passed(cases),
            questions=results.question_items({"questions": list(questions)}, "test plan"),
            unread=unread,
        )
        return results.ticket_verdict(ticket or self.T, cases, list(bugs), testing)

    def outcome(self, *a, **kw):
        x = self.got(*a, **kw)
        return x.v, x.qa_status

    def test_a_pass_passes_and_a_fail_fails(self):
        self.assertEqual(self.outcome(["PASS"]), ("PASS", "PASSED"))
        self.assertEqual(self.outcome(["PASS", "FAIL"]), ("FAIL", "FAILED"))

    def test_an_open_question_leaves_a_pass_with_notes_inconclusive(self):
        self.assertEqual(
            self.outcome(["PASS"], questions=["Q1 [BLOCKING] Is 0 valid?"]),
            ("PASS WITH NOTES", "BLOCKED"),
        )
        self.assertEqual(self.outcome(["PASS", "QUESTION"]), ("PASS WITH NOTES", "BLOCKED"))

    def test_an_unverified_requirement_blocks_and_a_minor_bug_still_passes(self):
        uncovered = {**self.T, "acs": [{"id": "AC-1"}, {"id": "AC-2"}]}
        self.assertEqual(self.outcome(["PASS"], ticket=uncovered), ("PASS WITH NOTES", "BLOCKED"))
        no_id = {**self.T, "acs": [{"id": "AC-1"}, {"text": "Saves"}]}
        self.assertEqual(self.outcome(["PASS"], ticket=no_id)[1], "BLOCKED")
        drifted = {**self.T, "drift": {"detail": "AC-1 changed"}}
        self.assertEqual(self.outcome(["PASS"], ticket=drifted)[1], "BLOCKED")
        self.assertEqual(self.outcome(["PASS"], prior=["TC-3"]), ("PASS WITH NOTES", "PASSED"))
        minor = {"id": "BUG-1", "ticket": "S-1", "classification": "confirmed", "severity": "low"}
        self.assertEqual(self.outcome(["PASS"], bugs=[minor]), ("PASS WITH NOTES", "PASSED"))

    def test_a_blocked_case_no_case_or_an_unread_run_blocks(self):
        self.assertEqual(self.outcome(["PASS", "BLOCKED"]), ("BLOCKED", "BLOCKED"))
        self.assertEqual(self.outcome([]), ("BLOCKED", "BLOCKED"))  # no test cases
        self.assertEqual(self.outcome(["PASS"], unread=["run-b.json"]), ("BLOCKED", "BLOCKED"))

    def test_not_started_is_blocked_and_counts_its_planned_cases(self):
        x = results.ticket_verdict(
            self.T, [{"id": "TC-1", "ticket": "S-1", "ac": "AC-1"}], [], results.Testing(started=False)
        )
        self.assertEqual(
            (x.v, x.qa_status, x.passed, x.total),
            ("NOT STARTED", "BLOCKED", 0, 1),
        )

    def test_kept_passes_count_as_passed(self):
        x = self.got(["PASS", "FAIL"], prior=["TC-3"])
        self.assertEqual((x.passed, x.total), (2, 3))


class FolderResultsEntry(unittest.TestCase):
    """folder_results: a run folder's results worked out once, for every report that prints them."""

    def read(self, plan, runs=(), unread=(), name="qa-out/tickets/PROJ-1-login"):
        d = results.FolderRead(plan=plan, runs=list(runs), warnings=["w"], unread=list(unread))
        fr = results.folder_results(name, d)
        self.assertEqual(d.warnings, ["w"])  # the caller's read is left as it was
        return fr

    def test_the_kind_is_the_plans_else_the_first_runs_mode_else_explore(self):
        run = ("run-a.json", {"mode": "retest", "cases": []})
        self.assertEqual(self.read({"kind": "ticket"}, [run]).kind, "ticket")
        self.assertEqual(self.read({}, [run]).kind, "retest")
        self.assertEqual(self.read({}).kind, "explore")

    def test_an_analysis_has_every_ticket_not_started_with_its_planned_cases(self):
        plan = {"kind": "analysis", "tickets": [{"key": "S-1"}], "cases": [{"id": "TC-1", "ticket": "S-1"}]}
        got = self.read(plan).tickets["S-1"]
        self.assertEqual((got.v, got.total), ("NOT STARTED", 1))

    def test_a_ticket_folder_whose_plan_cant_be_read_names_its_blocked_ticket(self):
        self.assertEqual(self.read({}, unread=["run-a.json"]).lost, "PROJ-1")
        self.assertEqual(self.read({}).lost, "")  # nothing ran: nothing is blocked

    def test_a_kept_pass_is_in_prior_as_a_pass_and_stays_marked_in_cases(self):
        plan = {"kind": "ticket", "tickets": [{"key": "S-1"}], "cases": [{"id": "TC-1", "ticket": "S-1"}]}
        old = (
            "run-a.json",
            {"build": "1.0", "cases": [{"id": "TC-1", "status": "PASS", "build": "1.0", "prior": True}]},
        )
        fr = self.read(plan, [old])
        self.assertEqual([c.get("prior") for c in fr.cases], [True])
        self.assertEqual([(c["id"], c["status"]) for c in fr.prior], [("TC-1", "PASS")])
        self.assertEqual(fr.tickets["S-1"].prior, fr.prior)


class TicketJudgments(Base):
    """What folder_results decides with each verdict (ADR 0010): each AC's status, the questions with their ids, ranks
    and tickets, the caveats, Confidence, the impact map's locations, and why a ticket is BLOCKED; REPORT.md, the Jira
    comment and the handoff only word them."""

    AC = [{"id": f"AC-{n}", "text": f"Rule {n}"} for n in range(1, 7)] + [{"text": "Works offline"}]  # the last no id
    PLAN = {
        "kind": "ticket",
        "tickets": [{"key": "S-1", "acs": AC}],
        "cases": [
            {"id": f"TC-{n}", "ticket": "S-1", "ac": ac, "route": "/form", "title": f"Case {n}"}
            for n, ac in ((1, "AC-1"), (2, "AC-2"), (3, "AC-3"), (5, "AC-5"), (6, "AC-6"), (7, "AC-6"))
        ],
    }
    BUG = {"draft_path": "bugs/BUG-1.md", "route": "/form", "title": "131 saved", "ticket": "S-1"}

    def ran(self, *cases, build="1.42", bugs=(), **kw):
        """A run file on /form: `cases` as (id, status) or (id, status, bug)."""
        said = [{"id": c[0], "status": c[1], **({"bug": c[2]} if len(c) > 2 else {})} for c in cases]
        return {"target": "/form", "build": build, "status": "COMPLETED", "cases": said, "bugs": list(bugs), **kw}

    def read(self, runs, plan=None, checks=None, files=()):
        self.n = getattr(self, "n", 0) + 1  # a folder each: one read's run files are not the next one's
        d = self.rundir(f"S-1-{self.n}", plan=plan or self.PLAN, runs=runs)
        for rel in files:
            (d / rel).write_bytes(b"png")
        return results.folder_results(d, results.load_run(d), checks)

    def acs(self, fr, key="S-1"):
        """Each AC's (id, status, what decided it) as folder_results gives them."""
        why = lambda r: {
            k: v
            for k, v in (
                ("gap", r.gap),
                ("failed", r.failed),
                ("bugs", [b.get("id") for b in r.bugs]),
                ("asked", r.asked),
                ("questions", r.questions),
                ("prior", r.prior),
                ("stuck", r.stuck),
                ("drift", r.drift),
            )
            if v
        }
        return [(r.id, r.status, why(r)) for r in fr.tickets[key].acs]

    def test_each_ac_status_is_decided_with_what_decided_it(self):
        serious = {**self.BUG, "severity": "HIGH", "classification": "CONFIRMED"}
        run = self.ran(
            ("TC-1", "PASS"),
            ("TC-2", "FAIL", "BUG-1"),
            ("TC-3", "QUESTION"),
            ("TC-5", "BLOCKED"),
            ("TC-6", "PASS"),
            ("TC-7", "NOT_RUN"),
            bugs=[serious],
        )
        fr = self.read([("form", run)])
        self.assertEqual(
            self.acs(fr),
            [
                ("AC-1", "Met", {}),
                ("AC-2", "Not Met", {"failed": ["TC-2"], "bugs": ["BUG-1"]}),
                ("AC-3", "Requires Clarification", {"asked": ["TC-3"], "questions": ["Q1"]}),
                ("AC-4", "Not Verified", {"gap": "no case"}),
                ("AC-5", "Not Verified", {"stuck": [("TC-5", "BLOCKED")]}),
                ("AC-6", "Partially Met", {"stuck": [("TC-7", "NOT_RUN")]}),
                ("", "Not Verified", {"gap": "no id"}),
            ],
        )
        self.assertEqual([r.cases for r in fr.tickets["S-1"].acs][:4], [["TC-1"], ["TC-2"], ["TC-3"], []])
        self.assertEqual(set(results.AC_STATUSES), {s for _, s, _ in self.acs(fr)})  # spelled once, as GLOSSARY

    def test_an_ac_status_before_a_run_and_under_an_open_blocking_question(self):
        got = self.acs(self.read([], plan={**self.PLAN, "kind": "plan"}))
        self.assertEqual(got[0], ("AC-1", "Not Verified", {"gap": "not run yet"}))
        self.assertEqual(got[3], ("AC-4", "Not Verified", {"gap": "no case yet"}))
        asked = {**self.PLAN, "questions": ["Q1 [BLOCKING] Does AC-1 allow 0?", "Q2 [BLOCKING] Which role?"]}
        fr = self.read([("form", self.ran(("TC-1", "PASS"), ("TC-2", "PASS")))], plan=asked)
        got = {i: (s, w) for i, s, w in self.acs(fr)}
        self.assertEqual(got["AC-1"], ("Requires Clarification", {"questions": ["Q1", "Q2"]}))  # Q2 names no AC
        self.assertEqual(got["AC-2"], ("Requires Clarification", {"questions": ["Q2"]}))
        # two blocking questions that share an id: each is matched to its AC by its own words, not the other's
        twins = {**self.PLAN, "questions": ["Q1 [BLOCKING] Does AC-1 allow 0?", "Q1 [BLOCKING] Does AC-2 allow 131?"]}
        fr = self.read([("form", self.ran(("TC-1", "PASS"), ("TC-2", "PASS")))], plan=twins)
        got = {i: s for i, s, _ in self.acs(fr)}
        self.assertEqual((got["AC-1"], got["AC-2"], got["AC-3"]), ("Requires Clarification",) * 2 + ("Not Verified",))
        prior = self.ran(("TC-1", "PASS"), build="1.0")
        later = self.ran(("TC-6", "PASS"), ("TC-7", "PASS"))
        fr = self.read([("a", prior), ("form", later)], plan={**self.PLAN, "tickets": [{"key": "S-1", "drift": True,
                       "acs": self.AC}]})  # fmt: skip
        got = {i: (s, w) for i, s, w in self.acs(fr)}
        self.assertEqual(got["AC-1"], ("Partially Met", {"prior": ["TC-1"], "drift": True}))

    def test_a_question_has_its_id_its_rank_and_every_ticket_it_counts_for(self):
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "S-1"}, {"key": "S-2"}],
            "cases": [{"id": "TC-3", "ticket": "S-1", "route": "/form"}],
            "questions": [
                "Q2 [HIGH] Units?",  # untagged: every ticket's (named change 1, #21)
                {"text": "[BLOCKING] Which role?", "ticket": "s-2"},
                {"text": "Q1 [LOW] Colour?", "ticket": "OTHER-9"},  # a key outside the plan is no tag
            ],
        }
        run = self.ran(("TC-3", "QUESTION"), questions=["Is 0 valid?"])
        fr = self.read([("form", run)], plan=plan)
        said = lambda q: (q.question or {}).get("text") or q.case["id"]
        self.assertEqual(
            [(q.id, q.rank, q.tickets, said(q)) for q in fr.questions],
            [
                ("Q3", 0, ["S-2"], "[BLOCKING] Which role?"),
                ("Q2", 1, ["S-1", "S-2"], "Q2 [HIGH] Units?"),
                ("Q1", 2, ["S-1", "S-2"], "Q1 [LOW] Colour?"),
                ("Q4", 2, ["S-1", "S-2"], "Is 0 valid?"),
                ("Q5", 0, ["S-1"], "TC-3"),  # the inconclusive case no open question is about
            ],
        )
        self.assertEqual([q.id for q in fr.tickets["S-1"].questions], ["Q2", "Q1", "Q4", "Q5"])
        self.assertEqual([q.id for q in fr.tickets["S-2"].questions], ["Q3", "Q2", "Q1", "Q4"])

    def caveats(self, x):
        return [(c.kind, c.ids) for c in x.caveats]

    def test_each_caveat_is_decided_once_for_the_ticket_and_the_folder(self):
        plan = {
            **self.PLAN,
            "cases": self.PLAN["cases"][:3],
            "source_analysis": {"inaccessible_areas": ["The billing service"]},
        }
        old = self.ran(("TC-1", "PASS"), build="1.0")
        new = self.ran(("TC-2", "FAIL"), ("TC-3", "QUESTION"), build="1.42")
        checks = results.Checks(severe={"run-form.json": ["GET /api/zones → 500"]})
        fr = self.read([("a", old), ("form", new)], plan=plan, checks=checks)
        want = [
            ("severe signal", ["GET /api/zones → 500"]),
            ("prior", ["TC-1"]),
            ("uncovered ac", ["AC-4", "AC-5", "AC-6"]),
            ("no evidence", ["TC-2"]),
            # a plan that read the source (its source_analysis) with no saved dependency search: Q8, edge-case audit
            ("discovery gap", ["Not traced: The billing service.", impact_map.NOT_RUN]),
            ("unexplained question", ["TC-3"]),
        ]
        self.assertEqual(self.caveats(fr.tickets["S-1"]), want)
        self.assertEqual([(c.kind, c.ids) for c in fr.reasons if c.kind in results.CAVEATS], want)
        self.assertEqual(fr.tickets["S-1"].caveats[1].detail, "1.0")  # the builds the passes came from
        unknown = self.read([("form", self.ran(("TC-1", "PASS"), build="unknown"))], files=["evidence/TC-1.png"])
        self.assertIn(("unknown build", []), self.caveats(unknown.tickets["S-1"]))
        clean = {**self.PLAN, "tickets": [{"key": "S-1", "acs": self.AC[:1]}], "cases": self.PLAN["cases"][:1]}
        fr = self.read([("form", self.ran(("TC-1", "PASS")))], plan=clean, files=["evidence/TC-1.png"])
        self.assertEqual((self.caveats(fr.tickets["S-1"]), fr.tickets["S-1"].v), ([], "PASS"))

    def test_why_a_ticket_is_blocked_and_its_drift_are_data(self):
        said = lambda x: [(r.kind, r.ids, r.detail, r.file) for r in x.blocked]
        run = self.ran(("TC-1", "PASS"), ("TC-2", "NOT_RUN"), ("TC-3", "NOT_RUN"), summary="Signed out")
        fr = self.read([("form", {**run, "status": "BLOCKED"})])
        self.assertEqual(
            said(fr.tickets["S-1"]),
            [
                ("NOT_RUN", ["TC-2", "TC-3", "TC-5", "TC-6", "TC-7"], "/form", ""),  # no result: its page said
                ("run blocked", ["/form"], "Signed out", "run-form.json"),
            ],
        )
        d = self.rundir("S-1-unread", plan=self.PLAN, runs=[("form", run)])
        run_folder.run_file(d, "b").write_text("{")
        fr = results.folder_results(d, results.load_run(d))
        self.assertEqual(said(fr.tickets["S-1"]), [("unread", ["run-b.json"], "", "")])
        for drift, want in (("Now 0-140", "Now 0-140"), (True, ""), (["x"], "")):
            plan = {**self.PLAN, "tickets": [{"key": "S-1", "acs": self.AC, "drift": drift}]}
            x = self.read([("form", run)], plan=plan).tickets["S-1"]
            self.assertEqual((x.drift.kind, x.drift.detail), ("drift", want))
        self.assertIsNone(self.read([("form", run)]).tickets["S-1"].drift)

    def test_each_ticket_carries_its_affected_locations_and_every_discovery_gap(self):
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "S-1"}, {"key": "S-2"}],
            "cases": [
                {"id": "TC-1", "ticket": "S-1", "route": "/form", "impact_ids": ["IMP-1"]},
                {"id": "TC-2", "ticket": "S-2", "route": "/list", "impact_ids": ["IMP-2"]},
            ],
            "impact_map": [
                {"id": "IMP-1", "route": "/form", "covering_cases": ["TC-1"]},
                {"id": "IMP-2", "route": "/list", "covering_cases": ["TC-2"]},
                {"id": "IMP-3", "route": "/help"},  # no case: the first ticket's
            ],
            "source_analysis": {"uncertain_areas": ["The export"]},
        }
        fr = self.read([("form", self.ran(("TC-1", "PASS"), ("TC-2", "FAIL")))], plan=plan)
        got = {k: ([x.id for x in t.locations], [x.status for x in t.locations]) for k, t in fr.tickets.items()}
        self.assertEqual(got, {"S-1": (["IMP-1", "IMP-3"], ["verified", "uncovered"]), "S-2": (["IMP-2"], ["failed"])})
        for t in fr.tickets.values():  # the trace's: every ticket's
            self.assertEqual(t.gaps, fr.impact.discovery_gaps)
        self.assertEqual(fr.impact.discovery_gaps[0], "Uncertain: The export.")
        self.assertEqual([x.id for x in fr.impact.locations], ["IMP-1", "IMP-2", "IMP-3"])


class MergedCases(Base):
    """Several runs' results for one case become one."""

    def test_most_decisive_result_wins(self):
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1"}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "route": "/a"},
                {"id": "TC-2", "ticket": "PROJ-1", "route": "/b"},
                {"id": "TC-3", "ticket": "PROJ-1", "route": "/b"},
            ],
        }
        older = {
            "target": "/a",
            "cases": [
                {"id": "TC-1", "status": "FAIL", "actual": "131 saved"},
                {"id": "TC-2", "status": "NOT_RUN"},
                {"id": "TC-3", "status": "BLOCKED"},
            ],
        }
        newer = {
            "target": "/b",
            "cases": [
                {"id": "TC-2", "status": "PASS"},
                {"id": "TC-3", "status": "PASS"},
                {"id": "TC-1", "status": "NOT_RUN", "notes": "other route"},
            ],
        }
        d = results.load_run(self.rundir(plan=plan, runs=[("a", older), ("b", newer)]))
        cases = results.merged_cases(d.plan, d.runs)
        self.assertEqual(
            [(c["id"], c["status"], c["actual"]) for c in cases],
            [("TC-1", "FAIL", "131 saved"), ("TC-2", "PASS", ""), ("TC-3", "PASS", "")],
        )
        self.assertEqual(results.verdict("PROJ-1", cases, []), ("FAIL", "TC-1 failed"))
        # a PASS from another run never hides a FAIL or a QUESTION, whichever run is newer
        for worse in ("FAIL", "QUESTION"):
            for first, second in ((worse, "PASS"), ("PASS", worse)):
                two = [
                    ("a", {"cases": [{"id": "TC-1", "status": first}]}),
                    ("b", {"cases": [{"id": "TC-1", "status": second}]}),
                ]
                self.assertEqual(results.merged_cases(plan, two)[0]["status"], worse, (first, second))
        # same rank: the newest run wins
        tie = results.merged_cases(
            plan,
            [
                ("a", {"cases": [{"id": "TC-1", "status": "PASS", "actual": "old"}]}),
                ("b", {"cases": [{"id": "TC-1", "status": "pass", "actual": "new"}]}),
            ],
        )
        self.assertEqual(tie[0]["actual"], "new")

    def test_a_blocked_or_not_run_result_on_a_newer_build_beats_a_pass_from_an_older_one(self):  # found in audit
        plan = {
            "tickets": [{"key": "T-1"}],
            "cases": [
                {"id": "TC-1", "ticket": "T-1", "route": "/form"},
                {"id": "TC-2", "ticket": "T-1", "route": "/list"},
            ],
        }
        form = lambda on, s, **c: (
            "run-form.json",
            {
                "build": on,
                "status": "COMPLETED",
                "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": s, **c}],
            },
        )
        listed = lambda on, **c: (
            "run-list.json",
            {"build": on, "status": "COMPLETED", "cases": [{"id": "TC-2", "status": "PASS", **c}]},
        )

        def read(*runs):
            cases = results.merged_cases(plan, runs)
            tc2 = cases[1]
            return tc2["status"], tc2.get("prior", False), vw(ticket_results(plan, runs)["T-1"])

        # 1.42 passed it, the 1.43 run on another page tried it again: it is not a pass verified on 1.42
        self.assertEqual(read(listed("1.42"), form("1.43", "BLOCKED")), ("BLOCKED", False, ("BLOCKED", "TC-2 blocked")))
        self.assertEqual(
            read(listed("1.42"), form("1.43", "NOT_RUN", notes="session expired")),
            ("NOT_RUN", False, ("BLOCKED", "TC-2 not run")),
        )
        kept = listed("1.43", build="1.42")  # a pass carry_prior kept from 1.42 in a 1.43 file: older than its file
        self.assertEqual(read(kept, form("1.43", "BLOCKED"))[:2], ("BLOCKED", False))
        self.assertEqual(read(form("1.43", "BLOCKED"), kept)[:2], ("BLOCKED", False))  # whichever file is newer
        three = (listed("1.41"), form("1.42", "BLOCKED"), ("run-x.json", {"build": "1.43", "cases": []}))
        self.assertEqual(read(*three)[:2], ("BLOCKED", False))  # neither is the newest build: 1.42 is still newer
        # control: the same build keeps the most decisive result, a newer pass stands, even over an older build's FAIL
        # (the edge-case audit: the newer build ran it again)
        self.assertEqual(read(listed("1.43"), form("1.43", "BLOCKED"))[0], "PASS")
        self.assertEqual(read(form("1.42", "BLOCKED"), listed("1.43"))[0], "PASS")
        self.assertEqual(read(listed("1.41"), form("1.42", "BLOCKED"), listed("1.43"))[0], "PASS")
        self.assertEqual(read(form("1.42", "FAIL"), listed("1.43"))[0], "PASS")
        self.assertEqual(read(form("1.43", "FAIL"), listed("1.43"))[0], "FAIL")
        # a pass as new as the blocked result keeps every pass in: dropping one never leaves a plainer pass
        mixed = read(
            listed("1.42"), listed("1.43"), form("1.42", "BLOCKED", build="1.41")
        )  # the newest run reads 1.42, so its 1.42 pass is the newest build's: it beats the 1.43 one
        self.assertEqual(mixed[:2], ("PASS", False))  # a pass on the folder's build, not a prior one
        # an unknown build can't be ordered: the most decisive result, as before
        self.assertEqual(read(listed("unknown"), form("1.43", "BLOCKED"))[0], "PASS")
        self.assertEqual(read(listed("1.42"), form("", "BLOCKED"))[:2], ("PASS", False))  # the newest known is 1.42
        unsure = read(listed("unknown"), listed("1.41"), form("1.42", "BLOCKED"))  # its 1.41 pass still wins the tie
        self.assertEqual(unsure[:2], ("PASS", True))  # dropping it would leave a plain pass from an unknown build

    def test_a_build_only_a_kept_result_names_is_older_than_a_skip_in_a_file_before_the_one_that_kept_it(self):
        plan = {
            "tickets": [{"key": "T-1"}],
            "cases": [
                {"id": "TC-1", "ticket": "T-1", "route": "/form"},
                {"id": "TC-9", "ticket": "T-1", "route": "/c"},
            ],
        }
        passed = {"id": "TC-1", "status": "PASS", "actual": "ok"}
        blocked = {"id": "TC-1", "status": "BLOCKED", "notes": "no record"}
        done = {"status": "COMPLETED"}
        first = ("run-form.json", {**done, "build": "1.42", "cases": [passed]})
        second = ("run-form-record.json", {**done, "build": "1.43", "cases": [blocked]})
        # run-c.json is on 1.44 and keeps TC-9's pass from 1.42: 1.42 sits after 1.43 in the file order, yet it is older
        kept = {"id": "TC-9", "status": "PASS", "actual": "ok", "build": "1.42"}
        runs = [first, second, ("run-c.json", {**done, "build": "1.44", "cases": [kept]})]
        cases = results.merged_cases(plan, runs)
        self.assertEqual(cases[0]["status"], "BLOCKED")  # it was a PASS kept from 1.42: PASS WITH NOTES
        self.assertEqual(vw(ticket_results(plan, runs)["T-1"]), ("BLOCKED", "TC-1 blocked"))
        # control: the same third file with nothing kept from 1.42 gave BLOCKED already
        fresh = ("run-c.json", {"build": "1.44", "cases": [{**kept, "build": "1.44"}]})
        self.assertEqual(results.merged_cases(plan, [first, second, fresh])[0]["status"], "BLOCKED")

    def test_a_pass_kept_from_an_earlier_build_does_not_hide_a_blocked_run_on_its_page(self):  # the verdict skipped it
        plan = {
            "tickets": [{"key": "T-1"}],
            "cases": [
                {"id": "TC-1", "ticket": "T-1", "route": "/form"},
                {"id": "TC-2", "ticket": "T-1", "route": "/list"},
            ],
        }

        def read(*runs):
            cases = results.merged_cases(plan, runs)
            return vw(ticket_results(plan, runs)["T-1"]), [c["id"] for c in cases if c.get("prior")]

        kept_note = ("PASS WITH NOTES", "1 case verified on prior build 1.42; not re-run here")
        # a ticket's folder keeps every re-run's files: /list last ran on 1.42, the 1.43 re-run reached /form only
        done = {"status": "COMPLETED"}
        newer = (
            "run-form.json",
            {**done, "target": "/form", "build": "1.43", "cases": [{"id": "TC-1", "status": "PASS"}]},
        )
        older = {**done, "target": "/list", "build": "1.42", "cases": [{"id": "TC-2", "status": "PASS"}]}
        self.assertEqual(read(("run-list.json", older), newer), (kept_note, ["TC-2"]))
        blocked = ("run-list.json", {**older, "status": "BLOCKED"})
        self.assertEqual(read(blocked, newer), (("BLOCKED", "the run on /list ended BLOCKED"), ["TC-2"]))
        # a pass carry_prior kept from build 1.42, then the page's next attempt ended BLOCKED
        kept = {"target": "/list", "build": "1.43", "cases": [{"id": "TC-2", "status": "PASS", "build": "1.42"}]}
        self.assertEqual(read(("run-list.json", {**kept, "status": "COMPLETED"}), newer), (kept_note, ["TC-2"]))
        unfinished = (("BLOCKED", "the run on /list did not finish (INCOMPLETE): finish or re-run that page"), ["TC-2"])
        self.assertEqual(read(("run-list.json", {**kept, "status": "INCOMPLETE"}), newer), unfinished)  # #225
        again = ("run-list.json", {**kept, "status": "Blocked: session expired"})
        self.assertEqual(read(again, newer), (("BLOCKED", "the run on /list ended BLOCKED"), ["TC-2"]))  # still marked
        # the kept pass is another ticket's: that ticket is blocked, this one is not
        plan = {
            "tickets": [{"key": "T-1"}, {"key": "T-2"}],
            "cases": [plan["cases"][0], {**plan["cases"][1], "ticket": "T-2"}],
        }
        got = ticket_results(plan, [blocked, newer])
        self.assertEqual((vw(got["T-1"]), got["T-2"].v), (("PASS", "all 1 cases passed"), "BLOCKED"))

    def test_a_case_belongs_to_its_ticket_however_the_key_is_written(self):  # a FAIL outside the ticket hid it
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1"}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "route": "/form"},
                {"id": "TC-2", "route": "/form"},
                {"id": "TC-3", "ticket": " proj-1", "route": "/form"},
            ],
        }
        runs = [
            (
                "form",
                {
                    "target": "/form",
                    "cases": [
                        {"id": "TC-1", "status": "PASS"},
                        {"id": "TC-2", "status": "FAIL"},
                        {"id": "TC-3", "status": "PASS"},
                    ],
                },
            )
        ]
        cases = results.merged_cases(plan, runs)
        self.assertEqual([c["ticket"] for c in cases], ["PROJ-1", "PROJ-1", "PROJ-1"])
        self.assertEqual(results.verdict("PROJ-1", cases, [])[0], "FAIL")
        two = {**plan, "tickets": [{"key": "PROJ-1"}, {"key": "PROJ-2"}]}  # two tickets: no guess for TC-2
        self.assertEqual([c.get("ticket") for c in results.merged_cases(two, runs)], ["PROJ-1", None, "PROJ-1"])
        only_run = results.merged_cases(plan, [("form", {"cases": [{"id": "TC-9", "status": "FAIL"}]})])
        self.assertIsNone(only_run[-1].get("ticket"))  # an explorer's own case is never assigned

    def test_a_float_case_id_ingest_accepts_is_reported(self):  # core.txt takes 1.0; the report dropped it silently
        cases = results.merged_cases({}, [("a", {"cases": [{"id": 1.0, "status": "FAIL", "actual": "x"}]})])
        self.assertEqual([(c["id"], c["status"]) for c in cases], [("1.0", "FAIL")])

    def test_case_without_or_with_a_repeated_id_is_named_not_dropped_silently(self):
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1"}, {"id": "AC-2"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "title": "Save 130"},
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-2", "title": "Reject 131"},  # added by hand in --review
                {"ticket": "PROJ-1", "ac": "AC-2", "title": "Reject 0"},
                {"ticket": "PROJ-1", "ac": "AC-2", "title": "Units & <b>"},
            ],
        }
        d = self.rundir(plan=plan)
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertIn("case 'Units &amp; &lt;b>' has no id;", r)  # escaped once: the warning is kept plain (#200)
        self.assertIn("- Problem reading this folder: plan.json: case 'Reject 131' repeats id TC-1", r)
        self.assertIn("## Problems reading this folder", report.render_handoff(d))
        self.assertIn(
            "- Problem reading this folder: plan.json: case 'Reject 131' repeats id TC-1; it is left out of this "
            "report: give it an id of its own (e.g. TC-99)",
            r,
        )
        self.assertIn("- Problem reading this folder: plan.json: case 'Reject 0' has no id;", r)

    def test_a_repeated_case_id_blocks_every_ticket_using_it(
        self,
    ):  # BB-1's FAIL showed under AA-1 and BB-1 got a pass draft
        case = lambda cid, t, route: {"id": cid, "ticket": t, "ac": "AC-1", "title": f"{t} {cid}", "route": route}
        plan = {
            "kind": "ticket",
            "title": "AA-1, BB-1",
            "tickets": [
                {"key": "AA-1", "acs": [{"id": "AC-1"}]},
                {"key": "BB-1", "acs": [{"id": "AC-1"}]},
                {"key": "CC-1", "acs": [{"id": "AC-1"}]},
            ],
            "cases": [
                case("TC-1", "AA-1", "/a"),
                case("TC-1", "BB-1", "/b"),
                case("TC-2", "BB-1", "/b"),
                case("TC-3", "CC-1", "/c"),
            ],
        }
        ran = lambda target, *cases: {
            "target": target,
            "build": "1",
            "status": "COMPLETED",
            "cases": [{"id": c, "status": s, "actual": "x"} for c, s in cases],
        }
        d = self.rundir(
            "2026-11-23-AA-1+BB-1",
            plan=plan,
            runs=[
                ("a", ran("/a", ("TC-1", "PASS"))),
                ("b", ran("/b", ("TC-1", "FAIL"), ("TC-2", "PASS"))),
                ("c", ran("/c", ("TC-3", "PASS"))),
            ],
        )
        report.write_report(d)
        r = report.render_handoff(d)
        why = "TC-1 repeats an id in plan.json: its result can't be told apart"
        self.assertIn(f"- AA-1: ⛔ BLOCKED — {why}\n", r)
        self.assertIn(f"- BB-1: ⛔ BLOCKED — {why}\n", r)
        self.assertIn("- CC-1: ✅ PASS — ", r)  # a ticket with ids of its own is untouched
        passes = sorted(p.name for p in d.glob("JIRA-*.md") if "**QA Status: PASS** " in p.read_text())
        self.assertEqual(passes, ["JIRA-CC-1.md"])  # the others get a BLOCKED comment, never a pass
        self.assertIn(
            "AA-1 ⛔ BLOCKED, BB-1 ⛔ BLOCKED, CC-1 ✅ PASS", (d.parent / "README.md").read_text()
        )  # index agrees
        # a real FAIL of the ticket still wins
        d2 = self.rundir(
            "2026-11-24-AA-1+BB-1",
            plan={**plan, "cases": plan["cases"] + [case("TC-4", "BB-1", "/b")]},
            runs=[("b", ran("/b", ("TC-1", "PASS"), ("TC-2", "PASS"), ("TC-4", "FAIL")))],
        )
        report.write_report(d2)
        self.assertIn("- BB-1: ❌ FAIL — TC-4 failed (AC-1)\n", report.render_handoff(d2))
        self.assertIn("\n## Tests: BB-1\n\n**FAILED** · ", (d2 / "REPORT.md").read_text())

    def test_numeric_id_zero_is_an_id(self):
        warnings = []
        cases = results.merged_cases(
            {"cases": [{"id": 0, "title": "zero"}]}, [("a", {"cases": [{"id": 0, "status": "PASS"}]})], warnings
        )
        self.assertEqual([(c["id"], c["status"]) for c in cases], [("0", "PASS")])
        self.assertEqual(warnings, [])


class CarryPrior(Rendering):
    """carry_prior: a route dispatched again keeps the earlier attempt's results and bugs in its run file."""

    PLAN = {**PLAN1_ANSWERED, "cases": [*PLAN1["cases"], {**PLAN1["cases"][1], "id": "TC-3", "title": "Reject -1"}]}
    BUG = lambda self, n, **kw: {"route": "/form", "title": f"bug {n}", "draft_path": f"bugs/BUG-{n}.md", **kw}
    KNOWN = {"route": "/form", "title": "known", "hash": "abc123def456"}

    def earlier(self, given, build="1.42", **run):
        """The run folder with the earlier attempt's run file and the prior copy dispatch saved; its run file."""
        d = self.rundir("2026-11-25-PROJ-1", plan=self.PLAN)
        old = {**RUN1, "run_id": "r1", "build": build, "status": "INCOMPLETE", **run}
        run_folder.run_file(d, "form").write_text(json.dumps(old))
        prior = {"given": given, "ran": "2026-11-20", "run": old}
        run_folder.prior(d, "form").write_text(json.dumps(prior))
        return run_folder.run_file(d, "form")

    def merged(self, f, **new):
        if new:
            f.write_text(json.dumps({**RUN1, "run_id": "r2", "status": "COMPLETED", **new}))
        results.carry_prior(f.parent.parent, "form")
        self.assertFalse((f.parent / "prior-form.json").exists())
        return json.loads(f.read_text())

    def test_a_merge_that_fails_is_logged_never_raised_and_its_copy_waits(self):  # four callers, four policies
        from qa_sdet import plugin_log

        f = self.earlier(["TC-1"])
        with mock.patch.object(results, "_merge_prior", side_effect=ValueError("bad prior copy")):
            results.carry_prior(f.parent.parent, "form")
        self.assertTrue(run_folder.prior(f.parent.parent, "form").exists())
        errors = [e for _, e in plugin_log.read_events(core.qa_out_of(f.parent.parent))[0] if e["type"] == "hook_error"]
        said = [(e["hook"], e["slug"], e["error_type"], e["detail"]) for e in errors]
        self.assertEqual(said, [("carry_prior", "form", "ValueError", "bad prior copy")])

    def images(self, d, *names, data=b"earlier"):
        (d / "evidence").mkdir(exist_ok=True)
        for n in names:
            (d / "evidence" / n).write_bytes(data + b" " + n.encode())

    def listed(self, d, case_id):
        return results.case_evidence_paths(d, {"id": case_id})

    def test_a_kept_result_of_a_case_given_again_gets_its_earlier_images_back(self):
        """#68: dispatch moved the given cases' images aside (results.set_aside_evidence); a case the new attempt
        never reached keeps its earlier FAIL, and with it its images. One run again shows only this attempt's."""
        fails = [{"id": c, "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"} for c in ("TC-1", "TC-2")]
        f = self.earlier(["TC-1", "TC-2"], cases=fails)
        d = f.parent.parent
        self.images(d, "TC-1.png", "TC-1-menu.png", "TC-2.png", "TC-2-menu.png")
        results.set_aside_evidence(d, ["TC-1", "TC-2"])  # the dispatch
        self.assertEqual((self.listed(d, "TC-1"), self.listed(d, "TC-2")), ([], []))
        self.images(d, "TC-2-new.png", data=b"this attempt's")
        cases = [{"id": "TC-1", "status": "NOT_RUN", "notes": "not reached"},
                 {"id": "TC-2", "status": "PASS", "actual": "Error shown"}]  # fmt: skip
        doc = self.merged(f, cases=cases)
        self.assertEqual([(c["id"], c["status"]) for c in doc["cases"]], [("TC-1", "FAIL"), ("TC-2", "PASS")])
        self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1.png", "evidence/TC-1-menu.png"])
        self.assertEqual((d / "evidence/TC-1.png").read_bytes(), b"earlier TC-1.png")
        self.assertEqual(self.listed(d, "TC-2"), ["evidence/TC-2-new.png"])
        self.assertEqual(results.evidence_gaps(doc["cases"], d), [])

    def test_a_cases_image_in_another_letter_case_is_its_image(self):  # #74 decision 7: bug-1-x.png already was
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"}])
        d = f.parent.parent
        self.images(d, "Tc-1-menu.png", "tc-1.png", "TC-10.png", "tc-1-zoom.PNG")
        self.assertEqual(
            self.listed(d, "TC-1"), ["evidence/tc-1.png", "evidence/Tc-1-menu.png", "evidence/tc-1-zoom.PNG"]
        )
        results.set_aside_evidence(d, ["TC-1"])  # the dispatch that gives TC-1 again
        self.assertEqual(self.listed(d, "TC-1"), [])
        self.assertEqual(run_folder.evidence_names(d), ("TC-10.png",))
        self.merged(f, cases=[{"id": "TC-1", "status": "NOT_RUN", "notes": "not reached"}])  # its FAIL kept
        self.assertEqual(
            self.listed(d, "TC-1"), ["evidence/tc-1.png", "evidence/Tc-1-menu.png", "evidence/tc-1-zoom.PNG"]
        )
        items = report_sections.build_evidence(d, [{"id": "TC-1", "status": "FAIL"}], [])
        self.assertEqual(
            [(i.rel, i.label) for i in items],
            [
                ("evidence/tc-1.png", "screenshot"),
                ("evidence/Tc-1-menu.png", "screenshot (menu)"),
                ("evidence/tc-1-zoom.PNG", "screenshot (zoom)"),
            ],
        )

    def test_a_name_this_attempt_wrote_keeps_its_image(self):
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"}])
        d = f.parent.parent
        self.images(d, "TC-1.png", "TC-1-menu.png")
        results.set_aside_evidence(d, ["TC-1"])
        self.images(d, "TC-1.png", data=b"this attempt's")  # taken, then the case was left unrecorded
        self.merged(f, cases=[{"id": "TC-1", "status": "NOT_RUN", "notes": "not reached"}])
        self.assertEqual((d / "evidence/TC-1.png").read_bytes(), b"this attempt's TC-1.png")
        self.assertEqual((d / "evidence/TC-1-menu.png").read_bytes(), b"earlier TC-1-menu.png")

    def test_an_image_put_back_goes_again_once_the_case_runs(self):
        """The stop hook merges while the explorer may still go on (keep): a case it then runs shows only this
        attempt's images, and the next dispatch keeps aside only the images of the result it keeps."""
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"}])
        d = f.parent.parent
        self.images(d, "TC-1.png")
        results.set_aside_evidence(d, ["TC-1"])
        f.write_text(json.dumps({**RUN1, "run_id": "r2", "status": "INCOMPLETE", "cases": []}))
        results.carry_prior(d, "form", keep=True)  # the stop hook: TC-1 not reached yet
        self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1.png"])
        self.images(d, "TC-1-new.png", data=b"this attempt's")  # the explorer, sent back, runs TC-1
        doc = self.merged(f, cases=[{"id": "TC-1", "status": "PASS", "actual": "Saved"}])
        self.assertEqual(doc["cases"][0]["status"], "PASS")
        self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1-new.png"])
        aside = run_folder.prior_evidence(d)
        self.assertEqual((aside / "TC-1.png").read_bytes(), b"earlier TC-1.png")
        results.set_aside_evidence(d, ["TC-1"])  # given again: the images of the result now kept go aside
        self.assertEqual(sorted(p.name for p in aside.iterdir()), ["TC-1-new.png"])
        self.assertEqual(self.listed(d, "TC-1"), [])

    def test_an_image_put_back_for_a_result_still_kept_stays_aside_at_the_next_dispatch(self):
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"}])
        d = f.parent.parent
        self.images(d, "TC-1.png")
        results.set_aside_evidence(d, ["TC-1"])
        self.merged(f, cases=[{"id": "TC-1", "status": "NOT_RUN", "notes": "not reached"}])
        self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1.png"])
        results.set_aside_evidence(d, ["TC-1"])  # given again, its earlier FAIL still the result kept
        self.assertEqual(self.listed(d, "TC-1"), [])
        self.assertEqual((run_folder.prior_evidence(d) / "TC-1.png").read_bytes(), b"earlier TC-1.png")

    def no_link(self):
        """A disk with no hard links: os.link fails as it does on such a filesystem."""
        import errno
        import os

        return mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "Operation not permitted"))

    def test_with_no_hard_links_a_kept_result_gets_a_copy_of_its_image(self):
        """Found by audit: where os.link fails, a kept result's image stayed only in prior-evidence/ (the run file
        still citing evidence/TC-1.png), and the next dispatch giving the case removed it from there too."""
        fail = {"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9", "evidence": "evidence/TC-1.png"}
        f = self.earlier(["TC-1"], cases=[fail])
        d, aside = f.parent.parent, run_folder.prior_evidence(f.parent.parent)
        self.images(d, "TC-1.png")
        not_reached = [{"id": "TC-1", "status": "NOT_RUN", "notes": "not reached"}]
        with self.no_link():
            for _ in range(3):  # dispatched again and again, its earlier FAIL the result kept each time
                results.set_aside_evidence(d, ["TC-1"])  # the dispatch
                self.assertEqual(self.listed(d, "TC-1"), [])
                self.assertEqual((aside / "TC-1.png").read_bytes(), b"earlier TC-1.png")
                doc = self.merged(f, cases=not_reached)
                self.assertEqual(doc["cases"][0]["status"], "FAIL")
                self.assertEqual((d / "evidence/TC-1.png").read_bytes(), b"earlier TC-1.png")
                self.assertEqual(results.evidence_gaps(doc["cases"], d), [])
                prior = {"given": ["TC-1"], "ran": "2026-11-20", "run": doc}
                run_folder.prior(d, "form").write_text(json.dumps(prior))

    def test_with_no_hard_links_a_copy_put_back_goes_again_once_the_case_runs(self):
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"}])
        d = f.parent.parent
        self.images(d, "TC-1.png")
        with self.no_link():
            results.set_aside_evidence(d, ["TC-1"])
            f.write_text(json.dumps({**RUN1, "run_id": "r2", "status": "INCOMPLETE", "cases": []}))
            results.carry_prior(d, "form", keep=True)  # the stop hook: TC-1 not reached yet
            self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1.png"])
            self.images(d, "TC-1-new.png", data=b"this attempt's")  # the explorer, sent back, runs TC-1
            self.merged(f, cases=[{"id": "TC-1", "status": "PASS", "actual": "Saved"}])
        self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1-new.png"])
        self.assertEqual((run_folder.prior_evidence(d) / "TC-1.png").read_bytes(), b"earlier TC-1.png")

    def test_a_linked_or_planted_prior_evidence_folder_is_never_followed(self):
        """Found by audit: mkdir(exist_ok) and os.replace followed a linked prior-evidence/, moving a case's image out
        of the run folder over a file outside it. A link there, or a file in its place, leaves the images where they
        are; so does a linked data folder."""
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "PROJ-9"}])
        d = f.parent.parent
        aside, data = run_folder.prior_evidence(d), run_folder.data(d)
        self.images(d, "TC-1.png")
        outside = self.t / "outside"
        outside.mkdir()
        (outside / "TC-1.png").write_bytes(b"not the run's")
        aside.symlink_to(outside)
        results.set_aside_evidence(d, ["TC-1"])
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["TC-1.png"])
        self.assertEqual((outside / "TC-1.png").read_bytes(), b"not the run's")
        self.assertEqual((d / "evidence/TC-1.png").read_bytes(), b"earlier TC-1.png")
        aside.unlink()
        aside.write_text("planted")
        results.set_aside_evidence(d, ["TC-1"])  # no folder made over it, nothing raised
        self.assertEqual((aside.read_text(), (d / "evidence/TC-1.png").read_bytes()), ("planted", b"earlier TC-1.png"))
        aside.unlink()
        data.rename(self.t / "data-elsewhere")
        data.symlink_to(self.t / "data-elsewhere")
        results.set_aside_evidence(d, ["TC-1"])
        self.assertFalse((self.t / "data-elsewhere/prior-evidence").exists())
        self.assertEqual((d / "evidence/TC-1.png").read_bytes(), b"earlier TC-1.png")

    def test_123_sibling_hyphenated_case_ids_do_not_collide_on_evidence(self):
        """#123: TC-1-2.png / TC-1-2-after.png and sibling TC-1-a.png must not belong to TC-1 or be moved aside with it."""
        d = self.rundir("t123", plan={"cases": [{"id": "TC-1"}, {"id": "TC-1-2"}, {"id": "TC-1-a"}]})
        self.images(d, "TC-1.png", "TC-1-menu.png", "TC-1-2.png", "TC-1-2-after.png", "TC-1-a.png", "TC-1-a-after.png")
        self.assertEqual(self.listed(d, "TC-1"), ["evidence/TC-1.png", "evidence/TC-1-menu.png"])
        self.assertEqual(self.listed(d, "TC-1-2"), ["evidence/TC-1-2.png", "evidence/TC-1-2-after.png"])
        self.assertEqual(self.listed(d, "TC-1-a"), ["evidence/TC-1-a.png", "evidence/TC-1-a-after.png"])
        results.set_aside_evidence(d, ["TC-1"])
        self.assertEqual(self.listed(d, "TC-1"), [])
        self.assertEqual(self.listed(d, "TC-1-2"), ["evidence/TC-1-2.png", "evidence/TC-1-2-after.png"])
        self.assertEqual(self.listed(d, "TC-1-a"), ["evidence/TC-1-a.png", "evidence/TC-1-a-after.png"])

    def test_an_earlier_bug_the_resumed_explorer_names_by_its_hash_is_one_bug(self):  # a live run counted it twice
        f = self.earlier(
            ["TC-1"],
            cases=[{"id": "TC-1", "status": "NOT_RUN"}, {"id": "TC-2", "status": "FAIL", "bug": "BUG-1"}],
            bugs=[self.BUG(1, title="Speed accepts 131", severity="HIGH")],
        )
        run = self.merged(
            f,
            cases=[{"id": "TC-1", "status": "PASS", "actual": "Saved"}],
            bugs=[{"route": "/form", "title": "Speed  accepts 131", "hash": "abc123def456"}, self.BUG(2)],
        )
        self.assertEqual(
            run["bugs"],
            [self.BUG(2), {**self.BUG(1, title="Speed accepts 131", severity="HIGH"), "hash": "abc123def456"}],
        )
        self.assertEqual(self.merged(f), run)

    def test_a_resumed_run_the_tool_writes_gets_the_earlier_results_back(self):
        """RESUME: the new attempt's first `qa-mem case` starts a file of its own (the earlier one has another run id
        and predates the brief); the stop hook's merge puts the kept results back, as for a hand-written file."""
        import os

        from support import cli

        f = self.earlier(
            ["TC-2"],
            cases=[
                {"id": "TC-1", "status": "PASS", "actual": "Saved"},
                {"id": "TC-2", "status": "NOT_RUN", "notes": "time"},
            ],
        )
        old = time.time() - 3600
        os.utime(f, (old, old))
        self.config(qaBaseUrl="https://qa.example.com")
        (f.parent / "brief-form.md").write_text(
            "route: /form\ntarget: https://qa.example.com/form\nrun_id: ticket-form-2\nmode: ticket\nRESUME: TC-1 kept\n"
        )
        code, out, err = cli(
            "case", str(f.parent.parent), "--slug", "form", "TC-2", "FAIL", "--note", "131 saved", "--bug", "BUG-2"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual([c["id"] for c in json.loads(f.read_text())["cases"]], ["TC-2"])  # only what this one ran
        run = self.merged(f)
        self.assertEqual(run["run_id"], "ticket-form-2")
        self.assertEqual(
            [(c["id"], c["status"], c.get("ran")) for c in run["cases"]],
            [("TC-1", "PASS", "2026-11-20"), ("TC-2", "FAIL", None)],
        )
        loaded = results.load_run(f.parent.parent)
        self.assertEqual((loaded.unread, [n for n, _ in loaded.runs]), ([], ["run-form.json"]))

    def test_the_merge_waits_for_the_run_files_lock(self):
        """#22: every write of a run file takes its lock. carry_prior wrote without it at dispatch, in the stop hook and
        in the report, and could put a file over the one a `qa-mem case` or `record` was writing."""
        import fcntl
        import os
        import threading

        from qa_sdet import run_folder

        f = self.earlier(["TC-1"], changes=["created zone qa-sdet-zone-1"])
        f.write_text(json.dumps({**RUN1, "run_id": "r2", "status": "COMPLETED"}))
        before = f.read_text()
        fd = os.open(f.parent / ".run-form.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)  # a `qa-mem record` in the middle of its step
        t = threading.Thread(target=results.carry_prior, args=(f.parent.parent, "form"))
        try:
            t.start()
            time.sleep(0.3)
            self.assertEqual(f.read_text(), before)  # waiting
        finally:
            os.close(fd)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(run_folder.load(f.parent.parent, "form")["changes"], ["created zone qa-sdet-zone-1"])

    def test_an_earlier_file_put_back_keeps_its_time_so_the_newer_builds_block_stands(self):
        """#22 review: /a passed on 1.0, then /b blocked on 1.1. /a is dispatched again and its explorer records nothing:
        the merge writes /a's earlier file back (its changes get their approvals). That file keeps its time, so it is not
        the newest run file: the build stays 1.1, the ticket BLOCKED, and the next dispatch says /a ran that day."""
        import os
        from datetime import UTC, datetime

        plan = {**self.PLAN, "cases": [{**PLAN1["cases"][0], "route": "/a"}, {**PLAN1["cases"][1], "route": "/b"}]}
        d = self.rundir("2026-11-25-PROJ-1", plan=plan)
        a = {**RUN1, "run_id": "r1", "target": "/a", "build": "1.0", "changes": ["created zone qa-sdet-zone-1"]}
        a["cases"] = [{"id": "TC-1", "status": "PASS", "actual": "Saved"}]
        b = {**RUN1, "run_id": "r2", "target": "/b", "build": "1.1", "status": "BLOCKED", "stop_reason": "blocked"}
        b["cases"] = [{"id": "TC-2", "status": "BLOCKED", "notes": "sign-in lost"}]
        day = lambda n: datetime(2026, 11, n, 12, tzinfo=UTC).timestamp()
        for slug, run, n in (("a", a, 20), ("b", b, 21)):
            run_folder.run_file(d, slug).write_text(json.dumps(run))
            os.utime(run_folder.run_file(d, slug), (day(n), day(n)))
        prior = {"given": ["TC-1"], "ran": "2026-11-20", "run": a, "may_change": ["zones"]}
        run_folder.prior(d, "a").write_text(json.dumps(prior))

        results.carry_prior(d, "a")

        self.assertEqual(run_folder.load(d, "a")["change_approvals"], {"created zone qa-sdet-zone-1": ["zones"]})
        loaded = results.load_run(d)
        self.assertEqual(results.now_build(loaded.runs), "1.1")
        self.assertEqual(results.folder_results(d, loaded).tickets["PROJ-1"].v, "BLOCKED")
        self.assertEqual(
            time.strftime("%Y-%m-%d", time.gmtime(run_folder.run_file(d, "a").stat().st_mtime)), "2026-11-20"
        )

    def test_the_merge_keeps_the_changes_the_earlier_attempt_made(self):
        """A record the earlier attempt created is still in the app when the route runs again: its line stays."""
        f = self.earlier(["TC-1"], changes=["created zone qa-sdet-zone-1", "group North: Mixed on"])
        run = self.merged(f, changes=["group North: Mixed on", "deleted zone qa-sdet-zone-1"])
        want = ["group North: Mixed on", "deleted zone qa-sdet-zone-1", "created zone qa-sdet-zone-1"]
        self.assertEqual(run["changes"], want)
        self.assertEqual(self.merged(f)["changes"], want)  # merged again: the same
        f = self.earlier(["TC-1"], changes=["created zone qa-sdet-zone-1"])
        self.assertEqual(self.merged(f, cases=[])["changes"], ["created zone qa-sdet-zone-1"])  # the new file has none
        f = self.earlier(["TC-1"])
        self.assertNotIn("changes", self.merged(f, cases=[]))

    def test_the_merge_keeps_a_result_and_a_bug_the_new_file_dropped(self):  # the bug a resumed explorer lost
        f = self.earlier(
            ["TC-3"],
            cases=[
                {"id": "TC-1", "status": "PASS", "actual": "Saved"},
                {"id": "TC-2", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1"},
                {"id": "TC-3", "status": "NOT_RUN", "notes": "time"},
            ],
            bugs=[self.BUG(1), self.BUG(3), self.KNOWN],  # BUG-3: no case names it, and the build is the same
            questions=["Units?", {"text": "Rounding?", "status": "open"}],
        )
        prior = (f.parent / "prior-form.json").read_text()
        run = self.merged(
            f,
            cases=[{"id": "TC-3", "status": "PASS", "actual": "Error shown"}],
            bugs=[{**self.KNOWN, "title": "known, again"}],
            questions=["Units?", "Max?"],
        )
        kept = {"build": "1.42", "ran": "2026-11-20"}
        self.assertEqual(
            run["cases"],
            [
                {"id": "TC-1", "status": "PASS", "actual": "Saved", **kept},
                {"id": "TC-2", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1", **kept},
                {"id": "TC-3", "status": "PASS", "actual": "Error shown"},
            ],
        )
        self.assertEqual([b["title"] for b in run["bugs"]], ["known, again", "bug 1", "bug 3"])  # the hash matched
        self.assertEqual(run["questions"], ["Units?", "Max?", {"text": "Rounding?", "status": "open"}])
        self.assertEqual((run["run_id"], run["status"]), ("r2", "COMPLETED"))  # the rest: the new file's
        before = f.read_bytes()
        self.assertEqual(self.merged(f), run)  # no prior copy: nothing to do
        (f.parent / "prior-form.json").write_text(prior)
        self.assertEqual(self.merged(f), run)  # the same copy merged twice: the same file
        self.assertEqual(f.read_bytes(), before)

    def test_a_given_case_takes_its_new_result_unless_it_was_not_run(self):
        f = self.earlier(
            ["TC-1", "TC-2", "TC-3"],
            cases=[
                {"id": "TC-1", "status": "PASS", "actual": "Saved"},
                {"id": "TC-2", "status": "PASS", "actual": "Error shown", "build": "1.40", "ran": "2026-11-01"},
                {"id": "TC-3", "status": "FAIL", "actual": "Saved -1", "bug": "BUG-1"},
            ],
            bugs=[self.BUG(1), self.BUG(3)],
        )
        run = self.merged(
            f,
            build="1.43",
            cases=[
                {"id": "TC-1", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-2"},
                {"id": "TC-2", "status": "NOT_RUN", "notes": "time"},
                {"id": "TC-3", "status": "PASS", "actual": "Error shown"},
            ],
            bugs=[self.BUG(2)],
        )
        self.assertEqual(
            [(c["id"], c["status"], c.get("build"), c.get("ran")) for c in run["cases"]],
            [("TC-1", "FAIL", None, None), ("TC-2", "NOT_RUN", None, None), ("TC-3", "PASS", None, None)],
        )  # TC-2 was given on 1.43, newer than its pass: no pass verified on 1.40 stands for it
        # BUG-1: its only case ran again and passed; BUG-3: named by no case, on another build
        self.assertEqual([b["title"] for b in run["bugs"]], ["bug 2"])

    def test_an_earlier_pass_gives_way_only_to_a_result_the_newer_build_ran(self):
        """A given case not run on a newer build, or any case it blocked, is no pass from the earlier build; a case it
        held back keeps its pass (not re-run here), and on the same or an unknown build an earlier pass stands."""
        older = {"id": "TC-2", "status": "PASS", "actual": "Error shown", "build": "1.40", "ran": "2026-11-01"}
        earlier = [
            {"id": "TC-1", "status": "PASS", "actual": "Saved", "bug": "BUG-3"},
            older,
            {"id": "TC-3", "status": "PASS", "bug": "BUG-4"},
        ]
        late, stuck = {"status": "NOT_RUN", "notes": "time"}, {"status": "BLOCKED", "notes": "no zone"}
        again = [{"id": "TC-1", **late}, {"id": "TC-2", **late}, {"id": "TC-3", **stuck}]  # TC-1 given, the rest held
        read = lambda run: [(c["id"], c["status"], c.get("build")) for c in run["cases"]]
        bugs = [self.BUG(3), self.BUG(4)]
        new = self.merged(self.earlier(["TC-1"], cases=earlier, bugs=bugs), build="1.43", cases=again)
        self.assertEqual(read(new), [("TC-1", "NOT_RUN", None), ("TC-2", "PASS", "1.40"), ("TC-3", "BLOCKED", None)])
        self.assertEqual([b["title"] for b in new["bugs"]], ["bug 3", "bug 4"])  # neither was checked again
        for build in ("1.42", "unknown"):  # the earlier attempt's build, or one that can't be ordered
            run = self.merged(self.earlier(["TC-1"], cases=earlier), build=build, cases=again)
            self.assertEqual(read(run), [("TC-1", "PASS", "1.42"), ("TC-2", "PASS", "1.40"), ("TC-3", "PASS", "1.42")])

    def test_a_pass_not_re_run_on_an_unknown_build_is_kept_as_prior(self):
        """The earlier build and the new one are both unknown: nothing orders them, so a PASS the new run skipped (a
        given case NOT_RUN, or a case it BLOCKED) stays, marked prior: the ticket reads PASS WITH NOTES (not re-run
        here), not a plain PASS. A given case that ran again, and equal known builds, are as before."""
        passed = [{"id": f"TC-{n}", "status": "PASS", "actual": "Ok"} for n in (1, 2, 3)]
        ids = lambda run: [(c["id"], c["status"], c.get("prior")) for c in run["cases"]]
        skip = {"notes": "time"}
        skips = {
            "a given case NOT_RUN": ([{"id": "TC-1", "status": "NOT_RUN", **skip}, *passed[1:]], "TC-1"),
            "a case BLOCKED": ([passed[0], {"id": "TC-2", "status": "BLOCKED", **skip}, passed[2]], "TC-2"),
        }
        for what, (new, skipped) in skips.items():
            f = self.earlier(["TC-1"], build="unknown", cases=passed)
            run = self.merged(f, build="unknown", cases=new)
            want = [(c["id"], "PASS", True if c["id"] == skipped else None) for c in passed]
            self.assertEqual(ids(run), want, what)
            self.assertEqual(self.merged(f), run)  # idempotent
            top = report.render_handoff(f.parent.parent).split("\n")
            self.assertIn("PASS WITH NOTES", top[2], what)  # not a plain PASS
            self.assertIn(f"{skipped} passed on build unknown and was not re-run here", "\n".join(top), what)
        f = self.earlier(["TC-1"], build="unknown", cases=passed)  # given and run again: its new result, not prior
        run = self.merged(f, build="unknown", cases=[{"id": "TC-1", "status": "PASS", "actual": "Again"}])
        self.assertEqual(ids(run), [("TC-1", "PASS", None), ("TC-2", "PASS", None), ("TC-3", "PASS", None)])
        f = self.earlier(["TC-1"], build="1.42", cases=passed)  # equal known builds: as before
        run = self.merged(f, build="1.42", cases=[{"id": "TC-1", "status": "NOT_RUN", **skip}])
        self.assertEqual(ids(run), [("TC-1", "PASS", None), ("TC-2", "PASS", None), ("TC-3", "PASS", None)])

    def test_a_failure_the_explorer_reports_on_a_case_held_back_is_no_pass(self):  # found in audit: a false PASS
        """A --retest of TC-1 holds TC-2 back; the explorer reports TC-2 failed (on a known Jira bug, so no `bugs` entry
        is left to fail the ticket): the earlier PASS must not stand for it. An earlier FAIL it copied stays as it was."""
        jira = {"status": "FAIL", "bug": "PROJ-9"}
        passed = [{"id": "TC-2", "status": "PASS", "actual": "Error shown"}, {"id": "TC-3", "status": "PASS"}]
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", "actual": "Saved 131", **jira}, *passed])
        retested = {"id": "TC-1", "status": "PASS", "actual": "131 rejected"}
        run = self.merged(f, cases=[retested, {"id": "TC-2", "actual": "No error for 131", **jira}])
        read = lambda run: [(c["id"], c["status"], c.get("build")) for c in run["cases"]]
        self.assertEqual(read(run), [("TC-1", "PASS", None), ("TC-2", "FAIL", None), ("TC-3", "PASS", "1.42")])
        self.assertEqual(report.render_handoff(f.parent.parent).split("\n\n")[2], "TC-2 failed (AC-2)")
        failed = {"id": "TC-3", "status": "FAIL", "actual": "Saved -1", "bug": "BUG-1"}
        f = self.earlier(["TC-1"], cases=[{"id": "TC-1", **jira}, passed[0], failed], bugs=[self.BUG(1)])
        run = self.merged(f, cases=[retested, failed])  # the explorer copied the earlier FAIL: it keeps its build
        self.assertEqual(read(run), [("TC-1", "PASS", None), ("TC-2", "PASS", "1.42"), ("TC-3", "FAIL", "1.42")])
        self.assertEqual([b["title"] for b in run["bugs"]], ["bug 1"])

    def test_a_given_case_blocked_again_keeps_its_earlier_failure_bug_and_images(self):  # #201: it read BLOCKED
        """A failure or open question seen is never lost to a BLOCKED re-run (the page did not load): the earlier entry
        stays with its build and its bug, and its images come back from prior-evidence/."""
        for build in ("1.42", "1.43", "unknown"):
            for was in ("FAIL", "QUESTION"):
                with self.subTest(build=build, was=was):
                    earlier = {"id": "TC-2", "status": was, "actual": "Saved 131", "bug": "BUG-1"}
                    f = self.earlier(["TC-2"], cases=[RUN1["cases"][0], earlier], status="COMPLETED",
                                     bugs=[self.BUG(1, severity="HIGH", classification="CONFIRMED", ticket="PROJ-1")])  # fmt: skip
                    d = f.parent.parent
                    self.images(d, "TC-2.png")
                    results.set_aside_evidence(d, ["TC-2"])  # the dispatch
                    blocked = {"id": "TC-2", "status": "BLOCKED", "notes": "form did not load (500)"}
                    run = self.merged(f, build=build, cases=[blocked])
                    self.assertEqual(
                        [(c["id"], c["status"], c.get("build")) for c in run["cases"]],
                        [("TC-1", "PASS", "1.42"), ("TC-2", was, "1.42")],
                    )
                    self.assertEqual([b["title"] for b in run["bugs"]], ["bug 1"])
                    self.assertEqual(self.listed(d, "TC-2"), ["evidence/TC-2.png"])
                    fr = results.folder_results(d, results.load_run(d))
                    if was == "FAIL":
                        self.assertEqual(fr.tickets["PROJ-1"].qa_status, "FAILED")
                    run_folder.run_file(d, "form").unlink()
                    for p in (d / "evidence").iterdir():
                        p.unlink()

    def test_no_new_run_file_leaves_the_earlier_one_as_it_is(self):  # the explorer crashed before writing
        f = self.earlier(["TC-2"], cases=[{"id": "TC-1", "status": "PASS", "actual": "Saved"}])
        before, when = f.read_bytes(), f.stat().st_mtime_ns
        self.merged(f)
        self.assertEqual((f.read_bytes(), f.stat().st_mtime_ns), (before, when))

    def test_the_report_merges_a_prior_copy_the_stop_hook_never_saw(self):
        f = self.earlier(["TC-2", "TC-3"], cases=[{"id": "TC-1", "status": "PASS", "actual": "Saved"}])
        f.write_text(json.dumps({**RUN1, "run_id": "r2", "cases": RUN1["cases"][1:]}))
        report.write_report(f.parent.parent)
        self.assertFalse((f.parent / "prior-form.json").exists())
        self.assertEqual([c["id"] for c in json.loads(f.read_text())["cases"]], ["TC-1", "TC-2"])

    def test_a_report_made_while_the_explorer_still_runs_keeps_the_copy(self):
        """`qa-mem report` in the middle of a page's run merges what is there, but the explorer will write its file
        again: without the copy, that last write would drop the earlier results after all."""
        f = self.earlier(["TC-2", "TC-3"], cases=[{"id": "TC-1", "status": "PASS", "actual": "Saved"}])
        d, copy = f.parent.parent, f.parent / "prior-form.json"
        marker = core.qa_out_of(d) / ".active"  # the run marker: in the project's qa-out
        marker.write_text(json.dumps({"expires": time.time() + 3600, "run_dir": str(d), "slug": "form"}))
        f.write_text(json.dumps({**RUN1, "run_id": "r2", "status": "INCOMPLETE", "cases": RUN1["cases"][1:]}))
        report.write_report(d)
        self.assertTrue(copy.exists())  # the run is live: the stop hook merges again
        f.write_text(json.dumps({**RUN1, "run_id": "r2", "cases": RUN1["cases"][1:]}))  # the explorer's last write
        marker.write_text(json.dumps({"expires": time.time() + 3600, "run_dir": str(d), "slug": "list"}))
        report.write_report(d)  # another page's run is live now: this one is over
        self.assertFalse(copy.exists())
        self.assertEqual([c["id"] for c in json.loads(f.read_text())["cases"]], ["TC-1", "TC-2"])

    def test_a_pass_kept_from_an_earlier_build_is_a_prior_pass(self):
        run = {**RUN1, "build": "1.43", "cases": [{**RUN1["cases"][0], "build": "1.42", "ran": "2026-11-20"}]}
        run["cases"].append(RUN1["cases"][1])
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        draft = (d / "JIRA.md").read_text()
        st = run_state(d)  # a --retest of this folder carries TC-1 on the build it passed on
        self.assertEqual([(c["id"], c["build"]) for c in st["passed_cases"]], [("TC-1", "1.42"), ("TC-2", "1.43")])
        verdict = lambda d: report.render_handoff(d).split("\n\n")[1:3]  # the status line and why
        self.assertEqual(
            verdict(d),
            [
                "⚠️ PASS WITH NOTES · build 1.43 · 2026-11-23 · 2 of 2 cases passed (1 on an earlier build) · no bugs",
                "1 case verified on prior build 1.42; not re-run here",
            ],
        )
        self.assertIn("| TC-1 Save 130 (AC-1) | ✅ Passed (build 1.42) |", r)
        self.assertEqual(sum(ln.startswith("| TC-1 ") for ln in r.splitlines()), 1)  # not also a current pass
        self.assertIn("- TC-1 passed on build 1.42 and was not re-run on this build.\n", section(r, "Not checked"))
        self.assertTrue(draft.startswith("**QA Status: PASS** ✅\n"), draft)
        self.assertIn("\n- ⚠️ AC-1 Saves 0-130\n", draft)
        self.assertIn("\n- ✅ TC-1 Save 130\n", draft)

    def stopped_before_list(self, build="1.42", **list_run):
        """A ticket's folder keeps every re-run's files: the 1.43 re-run stopped after /form, /list last ran on `build`."""
        plan = {**PLAN1_ANSWERED, "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        older = {**RUN1, "target": "/list", "build": build, "cases": RUN1["cases"][1:], **list_run}
        d, _ = self.render_run([("list", older), ("form", {**RUN1, "build": "1.43", "cases": RUN1["cases"][:1]})], plan)
        return d, report.render_handoff(d)  # the status line and its reason: the handoff's

    def test_a_run_that_ended_blocked_on_an_earlier_build_still_blocks_its_ticket(self):  # a false PASS WITH NOTES
        d, r = self.stopped_before_list(status="BLOCKED", summary="session expired")
        self.assertEqual(
            r.split("\n\n")[1:3],
            [
                "⛔ BLOCKED · build 1.43 · 2026-11-23 · 2 of 2 cases passed (1 on an earlier build) · no bugs",
                "the run on /list ended BLOCKED: session expired",
            ],
        )
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
        self.assertNotIn("1.43", draft)  # tested build stays in REPORT.md, never substituted into latest releases
        self.assertIn("Build 1.43", (d / "REPORT.md").read_text())

    def test_a_pass_of_an_attempt_that_ended_blocked_does_not_stand_for_a_case_not_run_again(self):  # a false PASS
        # after a BLOCKED run dispatch gives every case again: its passes aren't trusted
        f = self.earlier(
            ["TC-1", "TC-2", "TC-3"],
            status="BLOCKED",
            cases=[
                {"id": "TC-1", "status": "PASS", "actual": "Saved", "bug": "BUG-3"},
                {"id": "TC-2", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1"},
                {"id": "TC-3", "status": "PASS", "actual": "Error shown", "bug": "BUG-4"},
            ],
            bugs=[self.BUG(1), self.BUG(3), self.BUG(4)],
        )
        prior = (f.parent / "prior-form.json").read_text()
        late = {"status": "NOT_RUN", "notes": "time"}
        again = {"id": "TC-3", "status": "PASS", "actual": "Error shown"}
        run = self.merged(f, cases=[{"id": "TC-1", **late}, {"id": "TC-2", **late}, again])
        kept = {"build": "1.42", "ran": "2026-11-20"}
        self.assertEqual(
            run["cases"],
            [
                {"id": "TC-1", **late},  # what the new attempt says, not the blocked run's PASS
                {"id": "TC-2", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1", **kept},  # a failure seen stays
                again,
            ],
        )
        # BUG-3: its case did not run again. BUG-4: its case did, and no longer names it
        self.assertEqual([b["title"] for b in run["bugs"]], ["bug 1", "bug 3"])
        (f.parent / "prior-form.json").write_text(prior)
        self.assertEqual(self.merged(f), run)  # the same copy merged twice: the same file

    def test_a_ticket_stays_blocked_until_the_passes_of_its_blocked_run_ran_again(self):  # it read: all 3 cases passed
        seen = [{"id": f"TC-{n}", "status": "PASS", "actual": "ok"} for n in (1, 2, 3)]
        again = [{"id": "TC-1", "status": "NOT_RUN", "notes": "time"}, *seen[1:]]
        why = lambda f: report.render_handoff(f.parent.parent).split("\n\n")[2]
        f = self.earlier(["TC-1", "TC-2", "TC-3"], status="BLOCKED", cases=seen)
        self.merged(f, cases=again)
        self.assertEqual(why(f), "TC-1 not run")
        f = self.earlier(["TC-1", "TC-2", "TC-3"], status="BLOCKED", cases=seen)
        self.merged(f, cases=seen[1:])  # the explorer crashed before TC-1: its file doesn't list it
        self.assertEqual(why(f), "TC-1 not run: no result reported for /form")
        f = self.earlier(["TC-1", "TC-2", "TC-3"], status="INCOMPLETE", cases=seen)  # not blocked: its passes stand
        self.merged(f, cases=again)
        self.assertEqual(why(f), "all 3 cases passed")

    def test_a_page_the_new_build_never_reached_holds_passes_not_re_run_here(self):  # found in audit: a false PASS
        d, r = self.stopped_before_list()
        self.assertEqual(
            r.split("\n\n")[1:3],
            [
                "⚠️ PASS WITH NOTES · build 1.43 · 2026-11-23 · 2 of 2 cases passed (1 on an earlier build) · no bugs",
                "1 case verified on prior build 1.42; not re-run here",
            ],
        )
        draft = (d / "JIRA.md").read_text()
        self.assertTrue(draft.startswith("**QA Status: PASS** ✅\n"), draft)
        self.assertIn("\n- ⚠️ AC-2 Rejects 131\n", draft)
        self.assertIn("Build 1.43", (d / "REPORT.md").read_text())
        _, r = self.stopped_before_list("unknown")
        self.assertIn("\n\nall 2 cases passed\n\n", r)  # an unknown build can't be compared: What to do names it

    def test_a_page_the_new_build_never_reached_is_left_to_run(self):  # the same command said: already tested
        st = run_state(self.stopped_before_list()[0])
        self.assertEqual(
            (st["incomplete_routes"], st["completed_routes"], st["can_resume"]), (["/list"], ["/form"], True)
        )
        st = run_state(self.stopped_before_list("unknown")[0])
        self.assertEqual((st["incomplete_routes"], st["completed_routes"]), ([], ["/form", "/list"]))

    def test_every_reader_shows_a_case_blocked_on_the_new_build_as_blocked(self):  # it read: verified on 1.42

        plan = {**PLAN1_ANSWERED, "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        blocked = {"id": "TC-2", "status": "BLOCKED", "notes": "no zone to edit"}
        for kept in (False, True):  # a pass on 1.42 in the list page's own file, or one carry_prior kept from 1.42
            listed = {**RUN1, "target": "/list", "build": "1.43" if kept else "1.42", "cases": RUN1["cases"][1:]}
            if kept:
                listed["cases"] = [{**RUN1["cases"][1], "build": "1.42", "ran": "2026-11-20"}]
            form = {**RUN1, "build": "1.43", "cases": [RUN1["cases"][0], blocked]}
            d, report_md = self.render_run([("list", listed), ("form", form)], plan=plan)
            draft = (d / "JIRA.md").read_text()
            r = report.render_handoff(d)
            self.assertEqual(r.split("\n\n")[2], "TC-2 blocked", kept)
            self.assertIn("| TC-2 Reject 131 (AC-2) | ⛔ Blocked | Error shown. | No zone to edit. |", report_md)
            self.assertNotRegex(report_md, "not re-run|prior build|earlier build|(verified|passed) on build 1.42")
            for text in (r, draft):  # no pass from 1.42 stands for this run
                self.assertNotRegex(text, "not re-run|prior build|(PASS|passed) on build 1.42")
            self.assertTrue(draft.startswith("**QA Status: BLOCKED** ⚠️\n"), draft)
            self.assertIn("\n- ⚠️ TC-2 Reject 131\n", draft)
            self.assertEqual(report.run_summary(d)[2], "PROJ-1 ⛔ BLOCKED")
            self.assertEqual(runstate.qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"}), {"PROJ-1": "BLOCKED"})


class ReSightedDraft(Rendering):
    """A bug one explorer drafted and another re-sighted by its hash (bug-match named it: no new draft) is one bug."""

    SYM = "TypeError: Cannot read properties of undefined"

    def test_a_draft_and_its_re_sighting_are_listed_once(self):
        from qa_sdet import core

        h = core.bug_hash("/form", self.SYM)
        drafted = {"route": "/form", "title": "Save crashes", "symptom": self.SYM, "severity": "HIGH"}
        drafted.update(classification="CONFIRMED", draft_path="bugs/BUG-1.md")
        a = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "x", "bug": "BUG-1"}], "bugs": [drafted]}
        seen = {"route": "/form", "title": "Save crashes", "symptom": self.SYM, "hash": h, "severity": "HIGH"}
        other = {**seen, "title": "Older crash", "hash": "abc123def456"}  # control: a bug memory knew before
        b = {**RUN1, "target": "/form?view=2", "cases": [], "bugs": [{**seen, "classification": "CONFIRMED"}, other]}
        d, r = self.render_run([("form", a), ("form-2", b)])
        self.assertNotIn(f"known bug {h}", r)
        self.assertIn("known bug abc123def456", r)
        comment = (d / "JIRA.md").read_text()
        self.assertEqual(comment.count("Save crashes"), 1, comment)
        bugs = results.run_bugs(
            [("form", a), ("listed", {**b, "target": "/list", "bugs": [{**seen, "route": "/list"}]})]
        )
        self.assertEqual([x["id"] for x in bugs], ["BUG-1"])
        list_case = {"id": "TC-9", "ticket": "PROJ-2", "route": "/list", "status": "PASS"}
        self.assertEqual(
            [x["id"] for x in results._ticket_bugs("PROJ-2", [list_case], bugs)], ["BUG-1"]
        )  # its page too
        named = {
            **list_case,
            "route": "/other",
            "status": "FAIL",
            "bug": h,
        }  # a case calls it by the hash it re-sighted
        self.assertEqual([x["id"] for x in results.own_bugs("PROJ-2", [named], bugs)], ["BUG-1"])

    def test_a_re_sighting_folded_into_its_draft_keeps_its_ticket_and_its_confirmation(self):
        """Seen again is a reproduction rated like a new bug (run-json.md): a re-sighting tagged with the ticket, or
        CONFIRMED where the draft was SUSPECTED, fails the ticket as it would without the draft in the folder."""
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "S-1", "acs": [{"id": "AC-1"}, {"id": "AC-2"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "S-1", "ac": "AC-1", "route": "/a"},
                {"id": "TC-2", "ticket": "S-1", "ac": "AC-2", "route": "/b"},
            ],
        }
        drafted = {"title": "Save 500", "route": "/a", "symptom": "save 500", "severity": "HIGH"}
        drafted.update(classification="CONFIRMED", draft_path="bugs/BUG-1.md")
        seen = {"title": "Save 500", "route": "/b", "hash": results.stored_hash(drafted)[:12], "severity": "HIGH"}
        seen.update(classification="CONFIRMED", ticket="S-1")

        def verdict(draft):
            runs = [
                ("run-a.json", {"target": "/a", "cases": [{"id": "TC-1", "status": "PASS"}], "bugs": [draft]}),
                ("run-b.json", {"target": "/b", "cases": [{"id": "TC-2", "status": "PASS"}], "bugs": [seen]}),
            ]
            bugs = results.run_bugs(runs)
            self.assertEqual([b["id"] for b in bugs], ["BUG-1"])  # still listed once
            return ticket_results(plan, runs)["S-1"].v

        self.assertEqual(verdict({**drafted, "ticket": "S-1"}), "FAIL")  # control
        self.assertEqual(verdict(drafted), "FAIL")  # found around, then by the ticket's AC
        self.assertEqual(verdict({**drafted, "ticket": "S-1", "classification": "SUSPECTED"}), "FAIL")

    def test_a_known_bug_two_pages_re_sight_is_listed_once(self):
        """Two explorers re-sight one known bug by its hash (KNOWN BUG on one card, BUGS ON PAGES SHARING AN ENDPOINT
        on the other), with no draft: one bug, as one drafted here is (docs/GUIDE.md, Reading REPORT.md: Bugs, each bug once)."""
        h = "61e2ff0fb387"
        seen = lambda route, **kw: {"route": route, "title": "Speed accepts 131", "hash": h, "severity": "HIGH", **kw}
        plan = {**PLAN1, "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        form = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": h}]}
        lst = {**RUN1, "target": "/list", "cases": [{"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": h}]}
        other = seen("/list", title="Older crash", hash="abc123def456")  # control: another known bug stays
        d, report_md = self.render_run(
            [("form", {**form, "bugs": [seen("/form")]}), ("list", {**lst, "bugs": [seen("/list"), other]})], plan=plan
        )
        r = report.render_handoff(d)
        found = (report_md.count("\n### Speed accepts 131 · "), report_md.count("\n### Older crash · "))
        self.assertEqual(found, (1, 1), report_md)  # the re-sighted bug once, and the other, each by its title
        self.assertEqual(r.count(f"### known bug {h} Speed accepts 131"), 1, r)
        self.assertEqual(r.count(f"Check the bug: known bug {h}"), 1, r)
        self.assertIn("### known bug abc123def456 Older crash", r)
        self.assertIn(" · 2 bugs", r)
        comment = (d / "JIRA.md").read_text()
        # unconfirmed re-sightings (no classification) are omitted from Defects; confirmed ones are listed once
        self.assertNotIn("**Defects**", comment)
        confirmed = {
            **form,
            "bugs": [seen("/form", classification="CONFIRMED")],
        }
        d2, _ = self.render_run(
            [("form", confirmed), ("list", {**lst, "bugs": [seen("/list", classification="CONFIRMED")]})], plan=plan
        )
        c2 = (d2 / "JIRA.md").read_text()
        self.assertEqual(c2.count("Speed accepts 131"), 1, c2)
        self.assertIn("- Known issue: Speed accepts 131 (HIGH)\n", c2)
        bugs = results.run_bugs(
            [("form", {**form, "bugs": [seen("/form")]}), ("list", {**lst, "bugs": [seen("/list")]})]
        )
        self.assertEqual([(b["route"], b.get("seen_on")) for b in bugs], [("/form", ["/list", "/list"])])


class BugCases(unittest.TestCase):
    """A bug's cases, decided once (results.bug_cases): the cases whose `bug` names its BUG-n id or, for a known bug,
    its 12-character hash."""

    def test_a_case_names_its_bug_by_id_by_hash_or_both(self):
        h = "61e2ff0fb387"
        cases = [
            {"id": "TC-1", "bug": "BUG-2"},
            {"id": "TC-2", "bug": h.upper()},
            {"id": "TC-3", "bug": f"see BUG-2, {h}"},
            {"id": "TC-4", "bug": "BUG-21, 61e2ff0fb388"},  # another bug, another hash
            {"id": "TC-5"},
        ]
        ids = lambda b: [c["id"] for c in results.bug_cases(b, cases)]
        self.assertEqual(ids({"id": "BUG-2", "hash": h}), ["TC-1", "TC-2", "TC-3"])
        self.assertEqual(ids({"id": "BUG-2"}), ["TC-1", "TC-3"])
        self.assertEqual(ids({"hash": f"#{h}aaaa"}), ["TC-2", "TC-3"])  # a longer hash: its first 12 characters
        self.assertEqual(ids({"id": "BUG-9", "hash": ""}), [])


class QuestionsAndStatuses(unittest.TestCase):
    """A question's recorded assumption and resolution impact, and the status words REPORT.md and the Jira comment
    show (INCONCLUSIVE, NOT EXECUTED) read back as the statuses the code keeps."""

    def test_the_shown_status_words_are_read_as_the_kept_ones(self):
        for said, kept in (
            ("INCONCLUSIVE", "QUESTION"),
            ("inconclusive", "QUESTION"),
            ("NOT_EXECUTED", "NOT_RUN"),
            ("Not executed", "NOT_RUN"),
            ("not-executed", "NOT_RUN"),
            ("NOT RUN", "NOT_RUN"),
            ("pass", "PASS"),
        ):
            self.assertEqual(core.case_status(said), kept, said)
        self.assertIsNone(core.case_status("EXECUTED"))
        self.assertEqual(core.CASE_STATUSES, ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "QUESTION"))  # unchanged
        plan = {**PLAN1, "cases": PLAN1["cases"][:1]}
        merged = results.merged_cases(plan, [("run-form.json", {"cases": [{"id": "TC-1", "status": "INCONCLUSIVE"}]})])
        self.assertEqual(merged[0]["status"], "QUESTION")

    def test_merged_cases_preserves_evidence_list_and_evidence_error(self):
        run = {
            "cases": [
                {
                    "id": "TC-1",
                    "status": "PASS",
                    "actual": "Saved",
                    "evidence": ["evidence/TC-1-open.png", "evidence/TC-1-saved.png"],
                },
                {"id": "TC-2", "status": "PASS", "actual": "Shown", "evidence_error": "dropdown closed before capture"},
            ]
        }
        merged = {c["id"]: c for c in results.merged_cases(PLAN1, [("run-form.json", run)])}
        self.assertEqual(merged["TC-1"]["evidence"], ["evidence/TC-1-open.png", "evidence/TC-1-saved.png"])
        self.assertNotIn("evidence_error", merged["TC-1"])
        self.assertEqual(merged["TC-2"]["evidence_error"], "dropdown closed before capture")
        self.assertNotIn("evidence", merged["TC-2"])

    def test_a_questions_assumption_and_resolution_impact_are_kept_through_the_merge(self):
        plan = {
            "questions": [
                {"text": "Q1 [BLOCKING] Is 0 valid?", "assumption": "  0 is   valid "},
                {"text": "Units?", "status": "resolved", "answer": "km/h", "resolution_impact": "TC-2 stands"},
                "Plain?",
            ]
        }
        items = results.question_items(plan, "test plan")
        self.assertEqual(
            [(q["assumption"], q["resolution_impact"]) for q in items],
            [("0 is valid", ""), ("", "TC-2 stands"), ("", "")],
        )
        run = {"questions": [{"text": "Q1 [BLOCKING] Is 0 valid?", "assumption": "later words"}, "units?"]}
        merged = results.merge_questions(items + results.question_items(run, "/form"))
        by_text = {q["text"]: q for q in merged}
        self.assertEqual(by_text["Q1 [BLOCKING] Is 0 valid?"]["assumption"], "0 is valid")  # the first one kept
        self.assertEqual(by_text["Units?"]["resolution_impact"], "TC-2 stands")
        later = results.merge_questions(
            results.question_items({"questions": ["Q2 Why?"]}, "a")
            + results.question_items(
                {"questions": [{"text": "q2 why?", "assumption": "x", "resolution_impact": 3}]}, "b"
            )
        )
        self.assertEqual((later[0]["assumption"], later[0]["resolution_impact"]), ("x", ""))  # filled in; 3 no text

    def test_multi_ticket_ticketless_plan_case_and_prefix_bug_hash_matching(self):
        """#102 & #104: ticketless failing/blocked/unrun plan cases in multi-ticket plans count as unowned;
        own_bugs and pass_trust match hash prefixes via refs_meet."""
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1"}, {"key": "PROJ-2"}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "title": "P1", "route": "/form", "expected": "ok"},
                {"id": "TC-2", "ticket": "PROJ-2", "title": "P2", "route": "/form", "expected": "ok"},
                {"id": "TC-3", "title": "No ticket", "route": "/form", "expected": "ok"},
            ],
        }
        run = {
            "run_id": "r1",
            "target": "/form",
            "build": "1.0",
            "status": "COMPLETED",
            "cases": [
                {"id": "TC-1", "status": "PASS", "actual": "ok"},
                {"id": "TC-2", "status": "PASS", "actual": "ok"},
                {"id": "TC-3", "status": "FAIL", "actual": "broke"},
            ],
        }
        cases = results.merged_cases(plan, [("run-form.json", run)])
        self.assertEqual([c["id"] for c in results.unowned(cases, ("PROJ-1", "PROJ-2"))], ["TC-3"])
        testing = results.Testing(known=("PROJ-1", "PROJ-2"))
        v1 = results.verdict("PROJ-1", cases, [], testing)
        self.assertEqual(v1[0], "PASS WITH NOTES")
        self.assertIn("TC-3", v1[1])

        # #104: own_bugs and pass_trust match full 12-char hash on case against 6-char prefix on bug
        bug = {
            "id": "",
            "hash": "3f9a1c",
            "title": "Crash on save",
            "route": "/other",
            "severity": "HIGH",
            "classification": "CONFIRMED",
        }
        c_blocked = {
            "id": "TC-2",
            "ticket": "PROJ-1",
            "status": "BLOCKED",
            "blocked_by": "bug",
            "bug": "3f9a1c2b4d5e",
            "route": "/form",
        }
        self.assertEqual(len(results.own_bugs("PROJ-1", [c_blocked], [bug])), 1)
        c_pass = {"id": "TC-1", "ticket": "PROJ-1", "status": "PASS", "route": "/other"}
        trust = results.pass_trust(
            [c_pass, c_blocked],
            [("run-other.json", {"target": "/other", "status": "COMPLETED", "bugs": [bug]})],
            ("PROJ-1",),
            unread=[],
        )
        # TC-2 is already non-PASS and cites 3f9a1c2b4d5e (matching bug hash 3f9a1c), so c_pass stays trusted
        self.assertTrue(trust(c_pass))


class SharedBugId(unittest.TestCase):
    """Two pages' explorers each drafted a BUG-1 (run_bugs' `id_collision`): a case names the one on its own page, for
    the verdict and the retest alike (bug_cases' page rule; #226, #249)."""

    def bug(self, route, title, sev, **kw):
        sure = {"severity": sev, "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        return {"title": title, "route": route, **sure, **kw}

    def ran(self, target, cases, bugs):
        return {"target": target, "status": "COMPLETED", "cases": cases, "bugs": bugs}

    def test_a_ticket_is_not_failed_for_another_pages_bug_under_its_bugs_id(self):  # #226
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1"}]}, {"key": "PROJ-2", "acs": [{"id": "AC-1"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/a", "title": "a"},
                {"id": "TC-2", "ticket": "PROJ-2", "ac": "AC-1", "route": "/b", "title": "b"},
            ],
        }
        runs = [
            ("run-a.json", self.ran("/a", [{"id": "TC-1", "status": "PASS", "bug": "BUG-1"}],
                                    [self.bug("/a", "Label spacing", "LOW", ticket="PROJ-1")])),
            ("run-b.json", self.ran("/b", [{"id": "TC-2", "status": "FAIL", "bug": "BUG-1"}],
                                    [self.bug("/b", "Save crashes", "CRITICAL", ticket="PROJ-2")])),
        ]  # fmt: skip
        got = ticket_results(plan, runs)
        self.assertEqual(vw(got["PROJ-1"]), ("PASS WITH NOTES", "BUG-1 LOW"))
        self.assertEqual(got["PROJ-1"].qa_status, "PASSED")
        self.assertEqual([b["title"] for b in got["PROJ-1"].bugs], ["Label spacing"])
        self.assertEqual(got["PROJ-2"].v, "FAIL")
        fr = results.folder_results(
            "qa-out/tickets/x", results.FolderRead(plan=plan, runs=runs, warnings=[], unread=[])
        )
        self.assertEqual(fr.owners, [["PROJ-1"], ["PROJ-2"]])

    def test_a_retest_does_not_trust_a_pass_beside_its_pages_serious_bug(self):  # #249
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/a", "title": "a"},
                {"id": "TC-3", "ticket": "PROJ-1", "ac": "AC-1", "route": "/b", "title": "b"},
            ],
        }
        for low_id in ("BUG-1", "BUG-2"):  # the shared id, and the control
            with self.subTest(low_id=low_id):
                low = self.bug("/b", "Tooltip typo", "LOW", draft_path=f"bugs/{low_id}.md")
                runs = [
                    ("run-a.json", self.ran("/a", [{"id": "TC-1", "status": "PASS"}],
                                            [self.bug("/a", "Saving wipes every zone", "CRITICAL")])),
                    ("run-b.json", self.ran("/b", [{"id": "TC-3", "status": "FAIL", "bug": low_id}], [low])),
                ]  # fmt: skip
                cases = results.merged_cases(plan, runs)
                trusted = results.pass_trust(cases, runs, ["PROJ-1"], [])
                self.assertEqual([c["id"] for c in cases if trusted(c)], [])


class UnfinishedRun(unittest.TestCase):
    """#225: a run of a ticket's page that did not finish (INCOMPLETE, or no known status) leaves the ticket BLOCKED,
    its reason what to do; a FAIL still wins."""

    T = {"key": "S-1", "acs": [{"id": "AC-1"}]}
    PLAN = {"kind": "ticket", "tickets": [T],
            "cases": [{"id": "TC-1", "ticket": "S-1", "ac": "AC-1", "route": "/form", "title": "t"}]}  # fmt: skip

    def got(self, run, case_status="PASS"):
        run = {"target": "/form", "build": "1.0", "cases": [{"id": "TC-1", "status": case_status}], **run}
        return ticket_results(self.PLAN, [("run-form.json", run)])["S-1"]

    def test_a_run_that_did_not_finish_blocks_its_tickets_pass(self):
        for status, said in (
            ("INCOMPLETE", "INCOMPLETE"),
            ("", "no status"),
            (None, "no status"),
            ("ABORTED", "ABORTED"),
        ):
            with self.subTest(status=status):
                x = self.got({} if status is None else {"status": status})
                self.assertEqual(
                    (x.v, x.why, x.qa_status),
                    ("BLOCKED", f"the run on /form did not finish ({said}): finish or re-run that page", "BLOCKED"),
                )
                kind = "run unfinished" if status == "INCOMPLETE" else "run unknown"
                self.assertEqual([(r.kind, r.ids, r.file) for r in x.blocked], [(kind, ["/form"], "run-form.json")])
        self.assertEqual(self.got({"status": "COMPLETED"}).v, "PASS")  # control

    def test_a_failure_still_fails_and_another_pages_unfinished_run_blocks_nothing(self):
        self.assertEqual(self.got({"status": "INCOMPLETE"}, "FAIL").v, "FAIL")
        other = ("run-list.json", {"target": "/list", "status": "INCOMPLETE", "cases": []})
        ran = ("run-form.json", {"target": "/form", "status": "COMPLETED", "cases": [{"id": "TC-1", "status": "PASS"}]})
        self.assertEqual(ticket_results(self.PLAN, [ran, other])["S-1"].v, "PASS")


class OutOfScopeAc(unittest.TestCase):
    """#183: an AC `out_of_scope` names, or an excluded affected location names, is not tested on purpose: never also
    an AC with no test."""

    PLAN = {
        "kind": "plan",
        "tickets": [{"key": "PROJ-1", "acs": [{"id": f"AC-{n}"} for n in (1, 2, 3)],
                     "plan": {"out_of_scope": ["AC-3: mobile is tested by the mobile team"]}}],
        "cases": [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "title": "a"},
                  {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-2", "route": "/form", "title": "b"}],
    }  # fmt: skip

    def test_an_out_of_scope_ac_is_excluded_not_uncovered(self):
        ran = ("run-form.json", {"target": "/form", "status": "COMPLETED", "build": "1.0",
                                 "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}]})  # fmt: skip
        for runs in ([], [ran]):
            with self.subTest(ran=bool(runs)):
                fr = results.folder_results(
                    "qa-out/tickets/x", results.FolderRead(plan=self.PLAN, runs=runs, warnings=[], unread=[])
                )
                x = fr.tickets["PROJ-1"]
                kinds = lambda rs: [(r.kind, r.ids) for r in rs if r.kind in ("uncovered ac", "excluded ac")]
                want = [("excluded ac", ["AC-3"])]
                self.assertEqual((kinds(x.caveats), kinds(fr.reasons)), (want, want))
                self.assertNotIn("has no test case", x.why)


class RouteKeys(unittest.TestCase):
    """#186: a verdict compares pages by route keys worked out once per case and bug, as core.same_page does."""

    def test_a_key_comparison_is_same_page(self):
        routes = ["/form", "/form?x=1", "/form?x=2", "https://qa.example/form/", "/list", "", None, "/#/a?b=1",
                  "/#/a", "/orders/12", "/orders/:id", "http://[bad", "/index.php?page=zones", "/index.php"]  # fmt: skip
        for a in routes:
            for b in routes:
                self.assertEqual(results._same_key(core.route_key(a), core.route_key(b)), core.same_page(a, b), (a, b))

    def test_route_keys_grow_with_cases_and_bugs_not_their_product(self):
        def calls(n):
            routes = [f"/p{i}" for i in range(10)]
            plan = {  # S-1 on five pages, S-2 on the five others: every bug is on a page of one of them
                "kind": "ticket",
                "tickets": [{"key": "S-1", "acs": [{"id": "AC-1"}]}, {"key": "S-2", "acs": [{"id": "AC-1"}]}],
                "cases": [
                    {"id": f"TC-{i}", "ticket": f"S-{1 + (i % 10 >= 5)}", "ac": "AC-1", "route": routes[i % 10]}
                    for i in range(n)
                ],
            }
            runs = [
                (f"run-{k}.json", {"target": routes[k], "status": "COMPLETED", "build": "1.0",
                                   "cases": [{"id": f"TC-{i}", "status": "PASS"} for i in range(k, n, 10)],
                                   "bugs": [{"title": f"b{k}-{j}", "severity": "LOW", "route": routes[k]}
                                            for j in range(n // 20)]})
                for k in range(10)
            ]  # fmt: skip
            with mock.patch.object(core, "route_key", wraps=core.route_key) as spy:
                ticket_results(plan, runs)
            return spy.call_count

        self.assertLess(calls(400), 2.5 * calls(200))


if __name__ == "__main__":
    unittest.main()
