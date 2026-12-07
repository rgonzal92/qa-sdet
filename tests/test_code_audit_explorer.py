"""Code audit of the explorer commands (`qa-mem case`, `record`, `finish`; audit.owed): one failing test per confirmed
finding. Each fails on the audited commit because of the bug its docstring names."""

import json
import unittest
from unittest import mock

from support import Closing, brief

from qa_sdet import audit, run_folder, runfile


class CaseGate(Closing):
    """Which case ids a run file takes: the brief's given cases (its `cases:` line), as `qa-mem case` and `run-cases`
    check, so another page's plan case can't take a result from a page that never ran it."""

    def test_a_page_given_no_case_refuses_another_pages_plan_case(self):
        """Found by the code audit: `qa-mem case` refuses an id the brief did not give only when the brief gives some;
        a page whose brief says `cases: none` takes any id, a plan case of another page too, and the report then
        passes that page's ticket on a result its page never produced (PROJ-2 Passed, /list never visited)."""
        brief(self.d, slug="zones", route="/zones", rid="ticket-zones-1")  # the plan gives /zones no case
        code, out = self.qa("case", "TC-3", "PASS", "--note", "Newest first", "--evidence-error", "x", slug="zones")
        self.assertEqual(code, 2, out)  # TC-3 is /list's plan case (PLAN)
        run = run_folder.load(self.d, "zones") or {}
        self.assertNotIn("TC-3", [c.get("id") for c in run.get("cases", [])])

    def test_record_refuses_a_case_the_brief_did_not_give(self):
        """Found by the code audit: `qa-mem case` refuses a case its brief did not give (found in review: another page's
        case was taken), but `qa-mem record '{"cases": [...]}'` writes the same result unchecked, so /form's run file
        can pass /list's TC-3 and TC-4 and the report calls PROJ-2 Passed."""
        frag = {"cases": [{"id": "TC-3", "status": "PASS", "actual": "Newest first", "evidence_error": "x"}]}
        code, out = self.qa("record", json.dumps(frag))
        self.assertEqual(code, 2, out)  # /form's brief gives TC-1, TC-2
        run = run_folder.load(self.d, "form") or {}
        self.assertNotIn("TC-3", [c.get("id") for c in run.get("cases", [])])


class StopCheck(Closing):
    """What `finish --close` and the stop hook ask of the explorer: only what it can still do."""

    def test_a_kept_case_the_brief_did_not_give_does_not_keep_the_run_open(self):
        """Found by the code audit: a re-dispatch keeps an earlier PASS (not given again) and carry_prior merges it
        into this attempt's file; when that PASS has no image, the stop check asks this explorer to re-record it with
        `qa-mem case`, which refuses an id the brief did not give. `finish --close` leaves the run INCOMPLETE however
        the explorer finishes, and REPORT.md says Confidence Low, "the run on /form did not finish"."""
        earlier = {
            "run_id": "ticket-form-20261129-1200",
            "mode": "ticket",
            "target": "/form",
            "build": "1.0",
            "status": "INCOMPLETE",
            "cases": [{"id": "TC-1", "status": "PASS", "actual": "Saved"}],
        }
        prior = {"given": ["TC-2"], "ran": "2026-11-29", "run": earlier}
        run_folder.prior(self.d, "form").write_text(json.dumps(prior))
        self.dispatch(cases=["TC-2"])  # a --resume: TC-1 passed before, so only TC-2 is given
        self.assertEqual(self.qa("case", "TC-2", "PASS", "--note", "Error shown", "--evidence-error", "x")[0], 0)
        self.assertEqual(self.qa("record", json.dumps({"summary": "s"}))[0], 0)
        code, out = self.finish("--close")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["status"], "COMPLETED", out)  # INCOMPLETE: it asks for TC-1's image


class FinishRace(Closing):
    """`qa-mem finish` and the calls sent with it (runfile: calls sent together run in parallel)."""

    def test_a_blocked_status_recorded_while_finish_works_stays_blocked(self):
        """Found by the code audit: finish reads whether the run is BLOCKED under its first lock, works out what is
        owed outside it, then writes COMPLETED or INCOMPLETE under a second lock without reading the status again: a
        `qa-mem record '{"status": "BLOCKED", ...}'` that lands in between is saved, then overwritten with COMPLETED."""
        self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence-error", "x")
        self.qa("case", "TC-2", "PASS", "--note", "Error shown", "--evidence-error", "x")
        self.qa("record", json.dumps({"summary": "s"}))
        real = audit.at_finish
        blocked = {"status": "BLOCKED", "block_scope": "session", "summary": "signed out"}

        def at_finish(run, slug):  # a record sent with finish, landing while finish asks what is owed
            end = real(run, slug)
            runfile.merge(run, slug, json.dumps(blocked))
            return end

        with mock.patch.object(audit, "at_finish", side_effect=at_finish):
            code, out = self.finish("--close")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.doc()["status"], "BLOCKED", out)


if __name__ == "__main__":
    unittest.main()
