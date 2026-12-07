"""The edge-case audit's bug-identity findings (F8): two bugs under one BUG-n never share an assessment, its cases or its
audit; a hash prefix matches both ways and only when it is unique; a bug filed before ingest is still filed here; a
draft's leading blank line or `#hash` reads alike everywhere."""

import json
import unittest

from test_code_audit_reports import FAILING_RUN, sh_lines

from support import PLAN1_ANSWERED, Base

from qa_sdet import audit, bug_draft, core, report, report_blocks, results, run_folder


def bug(bid, route, title, **more):
    return {"id": bid, "draft_path": f"bugs/{bid}.md", "route": route, "title": title, "classification": "CONFIRMED",
            "severity": "HIGH", **more}  # fmt: skip


def two_bug_ones():
    return [
        ("run-form.json", {"target": "/form", "bugs": [bug("BUG-1", "/form", "Speed accepts 131")]}),
        ("run-list.json", {"target": "/list", "bugs": [bug("BUG-1", "/list", "List is unsorted")]}),
    ]


class Collision(unittest.TestCase):
    def test_both_bugs_under_one_id_are_marked_and_keep_their_own_cases(self):
        bugs = results.run_bugs(two_bug_ones())
        self.assertEqual([b.get("id_collision") for b in bugs], [True, True])
        cases = [{"id": "TC-1", "route": "/form", "bug": "BUG-1"}, {"id": "TC-3", "route": "/list", "bug": "BUG-1"}]
        self.assertEqual([c["id"] for c in results.bug_cases(bugs[0], cases)], ["TC-1"])
        self.assertEqual([c["id"] for c in results.bug_cases(bugs[1], cases)], ["TC-3"])

    def test_the_audit_keeps_both_bugs_problems(self):
        out = audit._audited(run_folder.Path("/nonexistent"), two_bug_ones(), {}, {}, [])
        said = " ".join(p for _, p in out["BUG-1"])
        self.assertIn("share", said)


class CollisionReport(Base):
    def test_a_shared_ids_duplicate_assessment_never_hides_the_filing_commands(self):
        other = {**FAILING_RUN, "target": "/list", "bugs": [bug("BUG-1", "/list", "List is unsorted", ticket="PROJ-1")]}
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", FAILING_RUN), ("list", other)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        assessment = {"verdict": "confirmed_duplicate", "match": "PROJ-9", "reason": "same"}
        run_folder.jira_dups(d).write_text(
            json.dumps({"version": 2, "bugs": {"BUG-1": {"status": "complete", "items": [], "assessment": assessment}}})
        )
        h = report.render_handoff(d)
        self.assertTrue(any(ln.startswith("acli jira workitem create") for ln in sh_lines(h)), h)


class Prefix(unittest.TestCase):
    def test_match_hash_unique_is_symmetric_and_refuses_two_hits(self):
        self.assertEqual(core.match_hash_unique("61e2ff", ["61e2ff0fb387", "aaaaaaaaaaaa"]), "61e2ff0fb387")
        self.assertEqual(core.match_hash_unique("61e2ff0fb387", ["61e2ff"]), "61e2ff")
        self.assertIsNone(core.match_hash_unique("61e2", ["61e2ff0fb387", "61e2aa0fb387"]))
        self.assertIsNone(core.match_hash_unique("", ["61e2ff0fb387"]))

    def test_a_short_then_long_resighting_merges_like_long_then_short(self):
        def merged(first, then):
            runs = [
                ("run-a.json", {"target": "/a", "bugs": [{"hash": first, "title": "x", "route": "/a"}]}),
                ("run-b.json", {"target": "/b", "bugs": [{"hash": then, "title": "x", "route": "/b"}]}),
            ]
            got = results.run_bugs(runs)
            return len(got), core.given_hash(got[0]["hash"]), sorted(set(got[0].get("seen_on", [])))

        self.assertEqual(merged("61e2ff", "61e2ff0fb387"), merged("61e2ff0fb387", "61e2ff"))
        self.assertEqual(merged("61e2ff", "61e2ff0fb387")[:2], (1, "61e2ff0fb387"))

    def test_a_case_naming_the_full_hash_is_a_short_known_bugs(self):
        b = {"hash": "61e2ff", "route": "/a"}
        self.assertEqual(len(results.bug_cases(b, [{"id": "TC-1", "bug": "61e2ff0fb387"}])), 1)

    def test_an_ambiguous_prefix_takes_no_jira_key(self):
        states = {
            "61e2ff0fb387": ("FILED", "PROJ-1", frozenset(), None),
            "61e2aa0fb387": ("FILED", "PROJ-2", frozenset(), None),
        }
        self.assertEqual(report_blocks.jira_of({"hash": "61e2"}, states), (None, None))
        self.assertEqual(report_blocks.jira_of({"hash": "61e2ff"}, states), ("FILED", "PROJ-1"))


class FiledBeforeIngest(unittest.TestCase):
    def test_a_bug_filed_before_its_run_was_ingested_is_filed_here(self):
        run = run_folder.Path("/home/you/proj/qa-out/tickets/PROJ-1-form")
        b = bug("BUG-1", "/form", "Speed accepts 131", run_id="r1", hash="61e2ff0fb387")
        draft = str(bug_draft.file(run, "BUG-1"))
        states = {"61e2ff0fb387": ("FILED", "PROJ-9", frozenset({"r1"}), frozenset(), draft)}
        self.assertTrue(report_blocks.filed_here(b, states, run))
        elsewhere = {"61e2ff0fb387": ("FILED", "PROJ-9", frozenset({"r1"}), frozenset(), "/other/bugs/BUG-1.md")}
        self.assertFalse(report_blocks.filed_here(b, elsewhere, run))


class Drafts(unittest.TestCase):
    TEXT = "\n\n# Speed accepts 131\n\n**qa-mem hash:** #61e2ff0fb387\n\n## Steps\n1. Open https://qa.example.com\n"

    def test_a_leading_blank_line_and_a_hash_with_its_mark_read_alike(self):
        self.assertEqual(bug_draft.first_title(self.TEXT), "Speed accepts 131")
        parsed = bug_draft.parse(self.TEXT)
        self.assertEqual((parsed.title, parsed.hash), ("Speed accepts 131", "61e2ff0fb387"))
        self.assertIn(
            (False, "draft starts with a blank line: put its '# <title>' on line 1"), bug_draft.lint(self.TEXT)
        )


class StagedDraft(Base):
    def test_bug_stage_reads_a_title_after_a_blank_line(self):
        from qa_sdet import bug_ticket

        self.config(jiraProject="PROJ")
        src = self.t / "ticket.md"
        src.write_text("\n# Speed accepts 131\n\nBody.\n")
        staged = bug_ticket.stage_ticket(self.proj, bug_ticket.StageRequest(ticket=src))
        self.assertEqual(staged["summary"], "Speed accepts 131")


if __name__ == "__main__":
    unittest.main()
