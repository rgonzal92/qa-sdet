"""The edge-case audit's duplicate-check findings (F9): a verdict needs a search it judged, `related_distinct` a
finished one, a later search that finds a new candidate drops it, and an unfinished check never says "File it"."""

import json
import unittest
from unittest import mock

from test_code_audit_reports import FAILING_RUN

from support import PLAN1_ANSWERED, Base

from qa_sdet import core, jira_dups, report, run_folder
from qa_sdet.jira_dups import DupAssessment, DupCandidate, DupSearchResult

DISTINCT = DupAssessment(verdict="related_distinct", reason="other page")


def hit(key):
    return DupCandidate.from_dict({"key": key, "summary": "x"})


class Reading(unittest.TestCase):
    def test_an_unknown_verdict_or_status_is_not_trusted(self):
        self.assertIsNone(DupAssessment.from_dict({"verdict": "looks fine"}))
        self.assertEqual(DupSearchResult.from_dict({"status": "done", "items": []}).status, "failed")
        self.assertEqual(DupSearchResult.from_dict({"status": "partial", "items": []}).status, "partial")


class Assess(Base):
    def setUp(self):
        super().setUp()
        self.d = self.rundir("2026-12-07-PROJ-1", plan=PLAN1_ANSWERED)

    def save(self, **entry):
        jira_dups.save_dups_v2(self.d, {"BUG-1": DupSearchResult(**{"status": "complete", **entry})})

    def test_no_search_no_verdict(self):
        with self.assertRaises(core.BadInput):
            jira_dups.record_assessment(self.d, "BUG-1", "related_distinct")

    def test_related_distinct_needs_a_finished_search(self):
        for entry in ({"status": "failed"}, {"status": "skipped"}, {"status": "partial"}, {"truncated": True}):
            with self.subTest(entry=entry):
                self.save(**entry)
                with self.assertRaises(core.BadInput):
                    jira_dups.record_assessment(self.d, "BUG-1", "related_distinct")
        self.save(status="complete", truncated=False)
        self.assertEqual(jira_dups.record_assessment(self.d, "BUG-1", "related_distinct").verdict, "related_distinct")

    def test_a_new_candidate_drops_a_distinct_verdict_and_keeps_a_duplicate(self):
        self.save(items=(hit("PROJ-1"),), assessment=DISTINCT)
        self.save(items=(hit("PROJ-1"),))
        self.assertEqual(jira_dups.load_dups(self.d)["BUG-1"].assessment.verdict, "related_distinct")
        self.save(items=(hit("PROJ-1"), hit("PROJ-2")))
        self.assertIsNone(jira_dups.load_dups(self.d)["BUG-1"].assessment)
        dup = DupAssessment(verdict="confirmed_duplicate", match="PROJ-1")
        self.save(items=(hit("PROJ-1"),), assessment=dup)
        self.save(items=(hit("PROJ-1"), hit("PROJ-3")))
        self.assertEqual(jira_dups.load_dups(self.d)["BUG-1"].assessment.verdict, "confirmed_duplicate")

    def test_bug_context_drops_a_distinct_verdict_a_new_candidate_was_not_judged_by(self):
        cached = DupSearchResult(status="complete", items=(hit("PROJ-1"),), assessment=DISTINCT).to_dict()
        found = DupSearchResult(status="complete", items=(hit("PROJ-1"), hit("PROJ-2")))
        run = {"tickets": ["PROJ-1"], "cached_duplicates": cached}
        with mock.patch.object(jira_dups, "search_duplicates", return_value=found):
            res = jira_dups.for_bug_context(None, {}, run, searches=("speed limit",))
        self.assertIsNone(res["assessment"])


class Handoff(Base):
    def test_an_unfinished_check_says_check_jira_before_filing(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", FAILING_RUN)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        for entry in ({"status": "failed", "errors": ["boom"]}, {"status": "skipped", "skip_reason": "no_acli"}):
            with self.subTest(entry=entry):
                run_folder.jira_dups(d).write_text(
                    json.dumps({"version": 2, "bugs": {"BUG-1": {**entry, "items": []}}})
                )
                h = report.render_handoff(d)
                self.assertIn("Check Jira before filing", h)
                self.assertNotIn("File it:", h)


if __name__ == "__main__":
    unittest.main()
