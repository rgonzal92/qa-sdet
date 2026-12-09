"""The code audit's failing tests for the plan, gate and verdicts flow: plan_file, approvals, plan_lint, impact_map,
saved_walk, bug_draft and results. Each test fails on the audited commit because of the bug its docstring names."""

import unittest

from support import Base, core  # noqa: F401 - core: the sandbox's config

from qa_sdet import approvals, impact_map, plan_lint, results, workspace

QUERY_PLAN = {
    "kind": "ticket",
    "tickets": [{"key": "PROJ-1", "overview": "Zones list sorts by name.", "acs": [{"id": "AC-1", "text": "x"}]}],
    "cases": [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/index.php?page=zones", "title": "Sort"}],
}


def ran(target, status="COMPLETED", cases=(), bugs=()):
    """A run file on `target`: `cases` as (id, status), each with an evidence error note (no image needed)."""
    said = [{"id": cid, "status": st, "evidence_error": "not needed here"} for cid, st in cases]
    return {"target": target, "build": "1.42", "status": status, "cases": said, "bugs": list(bugs), "summary": "down"}


class QueryRoutedPages(Base):
    """A query-routed app's pages share a path (/index.php?page=zones, ?page=maps): dispatch gives each page only its
    own cases (core.route_key) and an exploration's targets and approvals tell them apart (workspace.covers, 80fc0d8),
    but the verdict and the impact map compare routes by core.norm_route, which drops the query."""

    def test_a_run_blocked_on_another_query_page_does_not_block_the_ticket(self):
        """Found by the code audit: a run that ended BLOCKED on /index.php?page=maps blocks a ticket whose only case,
        on /index.php?page=zones, passed (results._blocked_runs compares norm_route, which drops the query), and its
        reason names the page as /index.php; an untagged bug found on ?page=maps is likewise counted on the ticket as
        `found on its page`. docs/GUIDE.md: BLOCKED is "a run on one of its pages that ended BLOCKED"."""
        runs = [
            ("zones", ran("/index.php?page=zones", cases=[("TC-1", "PASS")])),
            ("maps", ran("/index.php?page=maps", status="BLOCKED")),
        ]
        d = self.rundir("PROJ-1-query", plan=QUERY_PLAN, runs=runs)
        t = results.folder_results(d, results.load_run(d)).tickets["PROJ-1"]
        self.assertEqual((t.v, t.why), ("PASS", "all 1 cases passed"))

    def test_a_bug_found_on_another_query_page_is_not_the_tickets(self):
        """Found by the code audit: an untagged CONFIRMED HIGH bug found by the run on /index.php?page=maps becomes a
        note on a ticket whose cases all ran on /index.php?page=zones ("found on its page, not by its cases"), since
        results._ticket_bugs matches pages by norm_route, which drops the query. docs/GUIDE.md: a ticket's untagged
        bugs are those "found on its cases' routes"."""
        bug = {"title": "Map tiles", "severity": "HIGH", "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}
        runs = [
            ("zones", ran("/index.php?page=zones", cases=[("TC-1", "PASS")])),
            ("maps", ran("/index.php?page=maps", bugs=[bug])),
        ]
        d = self.rundir("PROJ-1-query-bug", plan=QUERY_PLAN, runs=runs)
        t = results.folder_results(d, results.load_run(d)).tickets["PROJ-1"]
        self.assertEqual((t.v, [b.get("id") for b in t.bugs]), ("PASS", []))

    def test_a_case_on_another_query_page_covers_no_affected_location(self):
        """Found by the code audit: impact_map._on_route compares norm_route, so TC-1 on /index.php?page=maps covers
        IMP-1 on /index.php?page=zones: no off-route warning, and the dispatch gate passes a location no case runs on
        (dispatch gives the zones page none of the maps page's cases). ADR 0013 refuses "an affected location in the
        impact map has no case run on its route"; docs/GUIDE.md: a case on another route covers nothing."""
        plan = {
            **QUERY_PLAN,
            "impact_map": [
                {"id": "IMP-1", "route": "/index.php?page=zones", "area": "Zones list", "covering_cases": ["TC-1"]}
            ],
            "cases": [{**QUERY_PLAN["cases"][0], "route": "/index.php?page=maps", "impact_ids": ["IMP-1"]}],
        }
        m = impact_map.read(plan)
        self.assertEqual((m.locations[0].off_route, m.locations[0].status), (["TC-1"], "uncovered"))
        self.assertTrue([i for i in m.lint if i.refuses])


class CaseIdSpelling(Base):
    def test_a_case_id_with_spaces_gets_the_result_its_explorer_recorded(self):
        """Found by the code audit: dispatch, the brief and `qa-mem case` spell a case id flat (workspace.flat: "TC-1 "
        is TC-1, so the explorer can only record TC-1), but results.merged_cases keys the plan's case by its raw text:
        the plan case gets no result and the ticket reads BLOCKED "TC-1  not run" though TC-1 passed. The plan lint
        says nothing about the id."""
        plan = {
            **QUERY_PLAN,
            "cases": [{**QUERY_PLAN["cases"][0], "id": "TC-1 ", "route": "/form"}],
        }
        given = workspace.flat(plan["cases"][0]["id"])  # what dispatch writes on the brief's `cases:` line
        d = self.rundir("PROJ-1-id", plan=plan, runs=[("form", ran("/form", cases=[(given, "PASS")]))])
        t = results.folder_results(d, results.load_run(d)).tickets["PROJ-1"]
        self.assertEqual(t.v, "PASS", t.why)


class QuestionIds(Base):
    def test_an_ac_names_its_own_question_by_the_id_the_report_lists_it_under(self):
        """Found by the code audit: two open blocking plan questions written with one number (`Q1 [BLOCKING] …` each)
        are listed as Q1 and Q2, but results._entry_of matches by the written number before the words, so AC-2's
        Requires Clarification names Q1, the other AC's question (the AC row and the Jira comment's `Needs answer`
        point at the wrong question)."""
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "a"}, {"id": "AC-2", "text": "b"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/f"},
                {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-2", "route": "/f"},
            ],
            "questions": ["Q1 [BLOCKING] Is AC-1 the maximum length?", "Q1 [BLOCKING] Does AC-2 apply to admins?"],
        }
        d = self.rundir("PROJ-1-q", plan=plan, runs=[("f", ran("/f", cases=[("TC-1", "PASS"), ("TC-2", "PASS")]))])
        fr = results.folder_results(d, results.load_run(d))
        listed = {q.question["text"]: q.id for q in fr.questions}
        ac2 = next(a for a in fr.tickets["PROJ-1"].acs if a.id == "AC-2")
        self.assertEqual(ac2.questions, [listed["Q1 [BLOCKING] Does AC-2 apply to admins?"]])


class ReSightedBug(Base):
    def test_a_drafted_bug_with_a_seen_on_text_does_not_crash_the_report(self):
        """Found by the code audit: `qa-mem record` merges a bug entry field by field and takes any field, so a bug can
        carry `seen_on` as a text; when another page re-sights it by hash, results.run_bugs calls `.extend` on that text
        (AttributeError) and every reader of the folder (REPORT.md, the handoff, the inbox) fails."""
        drafted = {"draft_path": "bugs/BUG-1.md", "title": "Save fails", "route": "/a", "symptom": "500 on save"}
        again = {"title": "Save fails", "hash": results.stored_hash(drafted)}
        runs = [("a", ran("/a", bugs=[{**drafted, "seen_on": "/a"}])), ("b", ran("/b", bugs=[again]))]
        d = self.rundir("PROJ-1-seen", plan=QUERY_PLAN, runs=runs)
        fr = results.folder_results(d, results.load_run(d))
        self.assertEqual([b.get("id") for b in fr.bugs], ["BUG-1"])


class JiraKeyedBug(Base):
    def test_a_case_naming_a_known_bug_by_its_jira_key_is_that_bugs_case(self):
        """Found by the code audit: a known bug recorded by its Jira key (`hash: PROJ-12`, REPORT.md's `PROJ-12
        (Jira)`) was no bug of the ticket whose failing case names PROJ-12: results.case_bugs kept only BUG-n ids and
        hashes, so REPORT.md said `no ticket's verdict counts it` under a bug the summary gave as why AC-1 is not met."""
        plan = {**QUERY_PLAN, "cases": [{**QUERY_PLAN["cases"][0], "route": "/form"}]}
        bug = {"title": "Save fails", "hash": "PROJ-12", "severity": "HIGH", "classification": "CONFIRMED"}
        failed = {"id": "TC-1", "status": "FAIL", "actual": "500", "bug": "PROJ-12", "evidence_error": "not needed"}
        runs = [
            ("form", {**ran("/form"), "cases": [failed]}),
            ("other", ran("/other", bugs=[bug])),
        ]
        d = self.rundir("PROJ-1-jira-bug", plan=plan, runs=runs)
        fr = results.folder_results(d, results.load_run(d))
        self.assertEqual([b.get("hash") for b in fr.tickets["PROJ-1"].bugs], ["PROJ-12"])


class MayChangeCut(Base):
    def test_the_cut_warning_counts_the_lines_a_brief_gets(self):
        """Found by the code audit: approvals.may_change_cut counts every approved write of the whole plan, though each
        brief gets only its own cases' items (for_cases): 25 approvals of one case each, 5 per page, read as 25 lines
        and the plan lint says "the other 5 are not passed to the explorer, so a case that needs one ends BLOCKED.
        Merge or drop lines", while every brief gets all 5 of its own."""
        cases = [
            {"id": f"TC-{n}", "ticket": "PROJ-1", "ac": "AC-1", "route": f"/p{n % 5}", "title": f"Case {n}"}
            for n in range(1, 26)
        ]
        items = [
            {"id": f"APR-{n}", "kind": "data_change", "summary": f"Create zone {n}", "target": f"qa-sdet-zone-{n}",
             "cases": [f"TC-{n}"], "status": "approved"}
            for n in range(1, 26)
        ]  # fmt: skip
        plan = {**QUERY_PLAN, "cases": cases, "approvals": {"reviewed": True, "items": items}}
        per_brief = {len(approvals.for_cases(plan, [c["id"] for c in cases if c["route"] == r]).may_change)
                     for r in {c["route"] for c in cases}}  # fmt: skip
        self.assertEqual(per_brief, {5})
        d = self.rundir("PROJ-1-cut", plan=plan)
        self.assertEqual([w for w in plan_lint.write_warnings(plan, d) if "a brief passes on only" in w], [])


if __name__ == "__main__":
    unittest.main()
