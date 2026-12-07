"""The words REPORT.md and the Jira comment both say (report_blocks), plain; and each output escaping them once."""

import unittest
from types import SimpleNamespace

from support import PLAN1, PLAN1_ANSWERED, RUN1, TEMPLATES, Rendering

from qa_sdet import report_blocks as rb


class Words(unittest.TestCase):
    def test_a_sentence_ends_once(self):
        for text, want in (("Saved", "Saved."), ("Saved.", "Saved."), ("Why?", "Why?"), ("As follows:", "As follows:"),
                           ("", ""), ("Wait…", "Wait…")):  # fmt: skip
            self.assertEqual(rb.sentence(text), want, text)

    def test_the_fix_version_and_its_release_names(self):
        cfg = {"releaseTemplates": TEMPLATES}
        for fix, want in (("3.5", "3.5"), (" 3.5\n.1 ", "3.5 .1"), (3.5, "3.5"), (True, ""), (None, ""), ([1], "")):
            self.assertEqual(rb.fix_version({"fix_version": fix}), want, fix)
        self.assertEqual(rb.releases(cfg, {"fix_version": "3.5"}), ["Release-A-3.5.0", "Release-B-3.5.0"])
        self.assertEqual(rb.releases(cfg, {}), [])
        self.assertEqual(rb.releases({}, {"fix_version": "3.5"}), [])

    def test_counts_said(self):
        self.assertEqual(rb.passed_said(1, 2), "1 of 2 cases passed")
        self.assertEqual(rb.passed_said(1, 1), "1 of 1 case passed")
        items = [SimpleNamespace(status=s) for s in ("verified", "failed", "verified", "uncovered")]
        self.assertEqual(rb.verified_said(items), "2 of 4 verified.")

    def test_a_kept_result_says_its_build_and_the_later_ones(self):
        c = {"status": "PASS", "build": "1.42\n(manual)"}
        self.assertEqual(rb.kept_said(c), "(verified on build 1.42 (manual), not re-run here)")
        self.assertEqual(rb.kept_said({**c, "build": "1.42"}, ["1.42", "unknown", "1.43"]),
                         "(verified on build 1.42, not re-run on 1.43)")  # fmt: skip
        self.assertEqual(rb.kept_said({"status": "QUESTION"}), "(noted on build unknown, not re-run here)")

    def test_the_question_an_inconclusive_case_leaves(self):
        self.assertEqual(
            rb.case_question({"id": "TC-4", "title": " Sort\nby name "}), "What should TC-4 (Sort by name) expect?"
        )
        self.assertEqual(rb.case_question({"id": "TC-4"}), "What should TC-4 expect?")


class EscapedOnce(Rendering):
    HOSTILE = "a_b *c* `d` [e](f) ~g~"

    def test_a_jira_comment_escapes_page_and_ticket_text_once(self):
        t = {**PLAN1["tickets"][0], "summary": "Form " + self.HOSTILE}
        cases = [{**c, "title": c["title"] + " " + self.HOSTILE} for c in PLAN1["cases"]]
        run = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "actual": self.HOSTILE}]}
        d, _ = self.render_run([("form", run)], plan={**PLAN1, "tickets": [t], "cases": cases})
        draft = (d / "jira-comment.txt").read_text()
        said = r"a\_b \*c\* \`d\` [e]\(f) \~g\~"
        self.assertIn(f"\n- ❌ TC-2 Reject 131 {said} — Failed; see Failure details.\n", draft)
        self.assertIn(f"\n**Failure: TC-2 Reject 131 {said}**\n\n", draft)
        self.assertIn(f"\n- Actual: {said}.\n", draft)
        for raw in ("a_b", "*c*", "`d`", "](", "~g~", "\\\\"):
            self.assertNotIn(raw, draft.replace(said, ""), raw)

    def test_each_ticket_of_several_has_its_own_comment(self):
        t2 = {**PLAN1["tickets"][0], "key": "PROJ-2", "summary": "Other form", "acs": []}
        case = {**PLAN1["cases"][1], "id": "TC-3", "ticket": "PROJ-2"}
        run = {**RUN1, "cases": [*RUN1["cases"], {"id": "TC-3", "status": "FAIL", "actual": "Saved"}]}
        plan = {**PLAN1_ANSWERED, "tickets": [PLAN1["tickets"][0], t2], "cases": [*PLAN1["cases"], case]}
        d, _ = self.render_run([("form", run)], plan=plan)
        one, two = ((d / f"jira-comment-PROJ-{n}.txt").read_text() for n in (1, 2))
        rel = " (Release-A-3.5.0, Release-B-3.5.0)"  # each ticket's own fix version
        self.assertTrue(
            one.startswith("**QA Status: PASSED** ✅\n") and f"\n**Build:** 1.42{rel}\n" in one,
            one,
        )
        self.assertTrue(two.startswith("**QA Status: FAILED** ❌\n") and f"\n**Build:** 1.42{rel}\n" in two, two)
        self.assertIn("\nRan 1 case on /form.\n", two)  # its own cases only
        self.assertIn("\nRan 2 cases on /form, covering 2 of 2 acceptance criteria. Fixed: Speed no longer ", one)
        self.assertNotIn("TC-3", one)


if __name__ == "__main__":
    unittest.main()
