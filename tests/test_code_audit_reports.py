"""The code audit's findings on the reports flow (qa_sdet.report and its blocks): each test fails on the commit it was
found on and passes once the behaviour is right."""

import copy
import json
import re
import shlex
import unittest

from support import PLAN1, PLAN1_ANSWERED, RUN1, Base, png, section

from qa_sdet import report, run_folder, workspace

FAILING_RUN = {
    **RUN1,
    "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}],
    "bugs": [
        {
            "route": "/form",
            "title": "Speed accepts 131",
            "severity": "HIGH",
            "classification": "CONFIRMED",
            "draft_path": "bugs/BUG-1.md",
            "ticket": "PROJ-1",
        }
    ],
}


def sh_lines(text):
    """The lines of the handoff's ```sh blocks."""
    return [ln for block in re.findall(r"```sh\n(.*?)\n```", text, re.S) for ln in block.splitlines()]


class AuditReports(Base):
    def test_a_duplicate_assessment_match_reaches_the_filing_command_unquoted(self):
        """Found by the code audit: `_filing` and `_create_commands` put a saved assessment's `match` into the printed
        `acli` lines unquoted and unvalidated (`DupAssessment.from_dict` reads any text), so a hand-edited
        `.data/jira-dups.json` makes the handoff print a command the shell expands: the block is meant to be shell-safe."""
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", FAILING_RUN)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        assessment = {"verdict": "confirmed_duplicate", "match": "PROJ-9 $(id)", "reason": "same"}
        run_folder.jira_dups(d).write_text(
            json.dumps({"version": 2, "bugs": {"BUG-1": {"status": "complete", "items": [], "assessment": assessment}}})
        )
        h = report.render_handoff(d)
        for line in sh_lines(h):
            if line.startswith("acli "):
                tokens = shlex.split(line)
                self.assertFalse([t for t in tokens if "$(" in t], line)  # nothing the shell would expand
                if "--key" in tokens:
                    self.assertTrue(workspace.KEY_RE.fullmatch(tokens[tokens.index("--key") + 1]), line)

    def test_the_jira_comment_cuts_the_overview_at_an_abbreviation(self):
        """Found by the code audit: the Jira comment's What was tested (`report_jira._tested`) splits the overview at the
        first `.` and a space, so `e.g. ` ends its "first sentence" and the comment says `The speed field, e.g.`
        (docs/GUIDE.md: "What was tested, one sentence: the first of the ticket's `overview`")."""
        plan = copy.deepcopy(PLAN1_ANSWERED)
        plan["tickets"][0]["overview"] = "The speed field, e.g. on the zone form, now rejects 131. Users see an error."
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", RUN1)])
        report.write_report(d)
        comment = (d / "jira-comment.txt").read_text()
        self.assertIn("The speed field, e.g. on the zone form, now rejects 131.", comment)

    def test_a_plan_from_a_description_is_given_a_comment_command_for_no_jira_issue(self):
        """Found by the code audit: a plan from a description has one ticket keyed `FEATURE` (references/planning.md, A
        plan from a description), and the handoff tells the user to post its Jira comment with `acli jira workitem
        comment create --key FEATURE`: there is no such Jira issue (`_fill_tickets` checks only `_safe_key`)."""
        plan = copy.deepcopy(PLAN1_ANSWERED)
        plan["tickets"][0]["key"] = "FEATURE"
        for c in plan["cases"]:
            c["ticket"] = "FEATURE"
        d = self.rundir("plan-2026-11-23-speed-limit", plan=plan, runs=[("form", RUN1)])
        (d / "evidence/TC-1.png").write_bytes(png())
        (d / "evidence/TC-2.png").write_bytes(png())
        h = report.render_handoff(d)
        self.assertNotIn("--key FEATURE", h)
        self.assertNotIn("Post the Jira comment", h)

    def test_an_executed_case_of_another_id_shape_has_its_image_linked(self):
        """Found by the code audit: a passing case `TC-1.1` with its image `evidence/TC-1.1.png` counts as having its
        evidence (no caveat; Confidence High "every case ran on a known build, with its evidence"), yet its Evidence cell
        is `—` and REPORT.md links the image nowhere: `build_evidence` registered only ids results.CASE_ID_RE matches
        (docs/GUIDE.md, Test cases: "evidence is each executed case's screenshot(s)")."""
        plan = copy.deepcopy(PLAN1_ANSWERED)
        plan["cases"][0]["id"] = "TC-1.1"
        run = copy.deepcopy(RUN1)
        run["cases"][0]["id"] = "TC-1.1"
        d = self.rundir("2026-11-23-PROJ-1", plan=plan, runs=[("form", run)])
        (d / "evidence/TC-1.1.png").write_bytes(png())
        (d / "evidence/TC-2.png").write_bytes(png())
        text = report.render_report(d)
        self.assertIn("with its evidence", text)  # the caveat counts the image
        self.assertIn("(evidence/TC-1.1.png)", section(text, "Test cases"))

    def test_a_leftover_note_that_names_nothing_is_a_delete_todo(self):
        """Found by the code audit: `_leftovers` reads `Left in the app: nothing left behind` (and `Old test data in the
        app: no old records seen`) as test data, and the handoff's What to do says `Delete the test data left in the app
        on /form: nothing left behind`; only `none`, `nothing` or `n/a` followed by punctuation name nothing."""
        notes = "Explored.\nLeft in the app: nothing left behind\nOld test data in the app: no old records seen"
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "notes": notes})])
        h = report.render_handoff(d)
        self.assertNotIn("Delete the test data", h)
        self.assertNotIn("Delete the old test data", h)
        # any other wording still names something: a real leftover is never dropped
        notes = "Left in the app: none of the zones went, qa-sdet-9 is left"
        d = self.rundir("2026-11-24-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "notes": notes})])
        self.assertIn("qa-sdet-9 is left", report.render_handoff(d))

    def test_the_handoff_digest_repeats_the_validation_warnings_of_a_plan(self):
        """Found by the code audit: `handoff_digest` takes the handoff through `## What to do`, else all of it, then adds
        `## Report validation warnings` again: a plan's or an analysis's handoff has no What to do, so teardown's digest
        prints the warnings twice."""
        plan = {**copy.deepcopy(PLAN1), "kind": "plan"}
        plan["impact_map"] = [
            {"id": "IMP-1", "area": "Export", "component": "CSV", "expected": "x", "route": "/export"}
        ]
        d = self.rundir("2026-11-23-PROJ-1", plan=plan)
        _, h = report.write_report_with_handoff(d)
        self.assertEqual(h.count("## Report validation warnings"), 1)
        self.assertEqual(report.handoff_digest(h).count("## Report validation warnings"), 1)

    def test_a_render_removes_a_users_own_jira_comment_file(self):
        """Found by the code audit: `write_report_with_handoff` removes every `jira-comment*.txt` the render did not
        write, so a copy the user saved beside it to edit before posting (`jira-comment-edited.txt`) is deleted by the
        next `qa-mem report`, though no render ever wrote that name."""
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
        report.write_report(d)
        mine = d / "jira-comment-edited.txt"
        mine.write_text("my edited comment")
        report.write_report(d)
        self.assertTrue(mine.is_file())


if __name__ == "__main__":
    unittest.main()
