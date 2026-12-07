"""The edge-case audit's run-approval and live-brief findings (F4): a run's approvals never reach the next run unasked
(ADR 0007), and page-start finds its brief when the target holds a secret the brief redacted."""

import json
import unittest
from unittest import mock

from support import PLAN1, Base, Browser, Closing, FakeBrowser, cli, core

from qa_sdet import approvals, ops, run_folder, runstate

APPROVED = {
    "reviewed": True,
    "items": [
        {
            "id": "APR-1",
            "kind": "data_change",
            "summary": "Save a zone",
            "target": "Zone 7",
            "cases": ["TC-1"],
            "parameters": {"cleanup": "delete it after"},
            "status": "approved",
        },
        {"id": "APR-2", "kind": "operational", "summary": "Reboot", "cases": ["TC-2"], "status": "declined"},
        {"id": "APR-3", "kind": "data_change", "summary": "Add a note", "cases": ["TC-3"], "status": "pending"},
    ],
}


def approvals_of(d):
    return json.loads(run_folder.plan(d).read_text())["approvals"]


class Reset(Base):
    def test_a_decided_plan_is_pending_again_with_its_parameters_kept(self):
        d = self.rundir("PROJ-1", plan={**PLAN1, "approvals": APPROVED})
        self.assertTrue(approvals.reset_run_approvals(d))
        got = approvals_of(d)
        self.assertFalse(got["reviewed"])
        self.assertEqual([i["status"] for i in got["items"]], ["pending", "pending", "pending"])
        self.assertEqual(got["items"][0]["parameters"], {"cleanup": "delete it after"})
        self.assertEqual(got["items"][0]["target"], "Zone 7")
        self.assertFalse(approvals.reset_run_approvals(d))  # nothing decided: nothing written

    def test_a_reviewed_ticket_plan_with_no_item_is_reviewed_again(self):
        d = self.rundir("PROJ-1", plan=PLAN1)  # reviewed, no item
        self.assertTrue(approvals.reset_run_approvals(d))
        self.assertEqual(approvals_of(d), {"reviewed": False, "items": []})

    def test_a_new_explorations_empty_block_and_a_plan_without_one_are_left(self):
        explore = {"kind": "explore", "tickets": [], "cases": [], "approvals": {"reviewed": True, "items": []}}
        d = self.rundir("explore-form", plan=explore)
        self.assertFalse(approvals.reset_run_approvals(d))
        self.assertEqual(approvals_of(d), explore["approvals"])
        old = {k: v for k, v in PLAN1.items() if k != "approvals"}
        e = self.rundir("PROJ-2", plan=old)
        self.assertFalse(approvals.reset_run_approvals(e))
        self.assertNotIn("approvals", json.loads(run_folder.plan(e).read_text()))
        self.assertFalse(approvals.reset_run_approvals(self.rundir("PROJ-3")))  # no plan at all


class Boundaries(Closing):
    """Each place a batch of pages ends resets the approvals; a page between two of one batch (--no-index) does not."""

    def setUp(self):
        super().setUp()
        run_folder.plan(self.d).write_text(json.dumps({**PLAN1, "approvals": APPROVED}))
        self.dispatch(extra="MAY CHANGE: nothing\n")

    def down(self, *flags):
        self.run_file(status="COMPLETED")
        code, out = self.teardown(*flags, browser=Browser())
        self.assertEqual(code, 0, out)
        return approvals_of(self.d)

    def test_the_last_pages_teardown_resets_and_a_middle_one_does_not(self):
        self.assertTrue(self.down("--no-index")["reviewed"])
        self.assertFalse(self.down()["reviewed"])

    def test_an_aborted_runs_teardown_resets(self):
        with mock.patch.object(runstate, "next_action", return_value={"action": "abort", "reason": "down"}):
            self.assertFalse(self.down("--no-index")["reviewed"])

    def test_report_with_its_handoff_resets_and_without_it_does_not(self):
        with FakeBrowser(Browser()):
            self.assertEqual(cli("report", str(self.d))[0], 0)
        self.assertTrue(approvals_of(self.d)["reviewed"])
        with FakeBrowser(Browser()):
            code, out, _ = cli("report", str(self.d), "--handoff")
        self.assertEqual(code, 0)
        self.assertIn("Reboot", out)  # the handoff still says this run's approvals
        self.assertFalse(approvals_of(self.d)["reviewed"])

    def test_a_manual_marker_stop_of_a_named_run_resets(self):
        self.marker("form")
        self.assertEqual(cli("marker", "stop", str(self.proj))[0], 0)
        self.assertFalse(approvals_of(self.d)["reviewed"])


class LiveBrief(Base):
    def test_a_target_whose_secret_the_brief_redacted_is_still_this_runs(self):
        url = "https://qa.example.com/form?token=s3cr3tvalue99"
        fields = mock.Mock(target="https://qa.example.com/form?token=[REDACTED]", mode="ticket")
        live = mock.Mock(run=self.t, slug="form")
        with (
            mock.patch.object(run_folder, "live_run", return_value=live),
            mock.patch.object(run_folder, "brief_fields", return_value=fields),
        ):
            self.assertIsNotNone(ops._live_brief(url))
            self.assertIsNone(ops._live_brief("https://qa.example.com/other?token=s3cr3tvalue99"))
        self.assertIn("[REDACTED]", core.short(fields.target, 200))


if __name__ == "__main__":
    unittest.main()
