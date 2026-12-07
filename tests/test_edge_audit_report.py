"""The edge-case audit's report findings (F12): a run that changed app data without approval lowers Confidence and
asks for a follow-up, several tickets' status and disposition come from the same ticket, a bug no ticket owns is no
sign-off step, a page-scoped approval names its page, and the sign-in capture reads an app frame's session storage."""

import json
import shutil
import subprocess
import unittest
from types import SimpleNamespace

import test_approvals

from support import PLAN1_ANSWERED, RUN1, Rendering, section

from qa_sdet import approvals, report, report_blocks, report_sections, run_folder, session


class UnapprovedChange(Rendering):
    NOTHING = "# Explorer brief: /form\nmode: explore\n\nMAY CHANGE: nothing (the user approved no change)\n\n## Card\n"
    WROTE = "1. [POST] https://qa.example/api/zones => [201] Created\n"

    def explored(self, log):
        run = {"run_id": "e1", "mode": "explore", "target": "/form", "build": "1.42", "status": "COMPLETED",
               "summary": "looked"}  # fmt: skip
        d = self.rundir("2026-12-07-explore-form", plan={"kind": "explore", "title": "/form"}, runs=[("form", run)])
        run_folder.brief(d, "form").write_text(self.NOTHING)
        run_folder.browser_file(d, "form", "requests").write_text(log)
        self.config(allowedHosts=["qa.example"])
        return report.render_report(d).split("\n")[2]

    def test_a_clean_exploration_that_wrote_without_approval_is_followed_up(self):
        self.assertEqual(
            self.explored(""), "**Passed** · Confidence: High (every run finished) · Recommended: no action required"
        )
        self.assertEqual(
            self.explored(self.WROTE),
            "**Passed** · Confidence: Medium (changes made in the app without approval) · "
            "Recommended: further investigation",
        )


class FolderOutcome(unittest.TestCase):
    def test_several_tickets_take_the_disposition_of_the_worst_status(self):
        verdict = lambda status, disposition: SimpleNamespace(verdict=SimpleNamespace(qa_status=status,
                                                                                      disposition=disposition))  # fmt: skip
        rep = SimpleNamespace(
            impact=SimpleNamespace(ran=True),
            kind="plan",
            tickets=[{"key": "S-1"}, {"key": "S-2"}],
            info={"S-1": verdict("BLOCKED", "Retest"), "S-2": verdict("PASSED", "Further Investigation")},
        )
        self.assertEqual(report_sections.folder_outcome(rep), ("BLOCKED", "Retest"))


class SignOff(Rendering):
    def test_a_bug_no_ticket_owns_is_no_step_before_sign_off(self):
        bug = {"route": "/zones", "title": "Zone list crashes", "severity": "HIGH", "classification": "CONFIRMED"}
        spot = {"run_id": "s1", "mode": "spot-check", "target": "/zones", "build": "1.42", "status": "COMPLETED",
                "summary": "picker", "bugs": [bug]}  # fmt: skip
        _, r = self.render_run([("form", RUN1), ("zones", spot)], plan=PLAN1_ANSWERED)
        self.assertNotIn("- Fix Zone list crashes", section(r, "Summary"))  # PROJ-1's cases ran on /form alone


class PageScopedApprovals(unittest.TestCase):
    PLAN = test_approvals.plan(
        test_approvals.item("A1", status="pending", routes=["/zones"]),
        test_approvals.item("A2", status="declined", routes=["/zones"]),
    )

    def test_an_approval_for_a_page_names_the_page(self):
        lines = report_blocks.approval_plan_lines(self.PLAN)
        self.assertIn("- A1 (data change): A1 act — on t; page /zones", lines[2])
        self.assertNotIn("no case named", "\n".join(lines))
        self.assertEqual(approvals.for_cases(self.PLAN, None).declined[0].split(":")[0], "/zones")


@unittest.skipUnless(shutil.which("node"), "needs node to run the page script")
class CaptureFrames(unittest.TestCase):
    """CAPTURE_RC on a fake Playwright page: the app's frames on allowedHosts give their session storage, a frame of
    another host is never read, and one that throws costs only itself."""

    FAKE = """
const frame = (url, entries) => ({ url: () => url,
  evaluate: async () => { if (entries instanceof Error) throw entries; return entries; } });
const frames = [frame('https://qa.example.com/app', [['a', '1']]),
  frame('https://reports.qa.example.com/embed', [['tok', '2']]),
  frame('https://ads.example.net/x', [['spy', '3']]),
  frame('https://maps.qa.example.com/', new Error('SecurityError'))];
const page = { url: () => 'https://qa.example.com/app', frames: () => frames,
  evaluate: async () => 'UA', context: () => ctx };
const ctx = { cookies: async () => [], pages: () => [page] };
(CAPTURE)(page).then(r => console.log(JSON.stringify(r.storage)));
"""

    def test_an_app_frame_on_another_origin_gives_its_session_storage(self):
        data = json.dumps({"hosts": ["qa.example.com"], "sso": "sso.example.com", "cap": 100000})
        script = self.FAKE.replace("(CAPTURE)", "(" + session.CAPTURE_RC.replace("__DATA__", data) + ")")
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            json.loads(out.stdout),
            {"https://qa.example.com": {"a": "1"}, "https://reports.qa.example.com": {"tok": "2"}},
        )


if __name__ == "__main__":
    unittest.main()
