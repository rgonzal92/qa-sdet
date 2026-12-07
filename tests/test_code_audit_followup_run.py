"""Follow-up pass of the code audit, reviewer A (run, plan, report and browser side): one failing test per bug the
fixes in 966061e..HEAD introduced or left behind. Each fails on the audited commit because of the bug its docstring
names."""

import copy
import json
import unittest
from unittest import mock

from test_evidence import sample_png

from support import PLAN1, PLAN1_ANSWERED, RUN1, Base, FakeBrowser, cli, core, done  # noqa: F401 - core: config

from qa_sdet import approvals, evidence, impact_map, plan_lint, report, results, run_folder

LABEL = "Saved 131 although the max is 130"


def ran(target, status="COMPLETED", cases=(), bugs=(), **extra):
    """A run file on `target`: `cases` as (id, status), each with an evidence error note (no image needed)."""
    said = [{"id": cid, "status": st, "evidence_error": "not needed here"} for cid, st in cases]
    return {
        "target": target,
        "build": "1.42",
        "status": status,
        "cases": said,
        "bugs": list(bugs),
        "summary": "down",
        **extra,
    }


def explore_items(page, n):
    """`n` approved writes an exploration's check needs on `page`: each names its page in `routes`, no case."""
    return [
        {"id": f"APR-{page[1:]}-{k}", "kind": "data_change", "summary": f"Create zone {k} on {page}",
         "target": f"qa-sdet-zone-{k}", "routes": [page], "status": "approved"}
        for k in range(1, n + 1)
    ]  # fmt: skip


class MayChangeCutExploration(Base):
    def test_the_cut_warning_counts_an_explorations_per_page_items(self):
        """Found by the follow-up pass (9095b57): approvals.may_change_cut builds its briefs from the plan's case pages
        only, though for_cases scopes an exploration's items by their `routes` (references/run-setup.md: an
        exploration's items name their pages in `routes`). With no case it counts every page's items as one brief:
        15 per page on two target pages read as "30 lines for one page ... the other 10 are not passed"; with a case on
        one target page only, the 25 items of the other target page are never counted, and the lint stays silent
        while that page's brief cuts 5 of them."""
        base = {"kind": "explore", "title": "Zones", "targets": ["/a", "/b"]}
        no_case = {**base, "approvals": {"reviewed": True, "items": explore_items("/a", 15) + explore_items("/b", 15)}}
        per_page = {r: len(approvals.for_cases(no_case, [], [r]).may_change) for r in ("/a", "/b")}
        self.assertEqual(per_page, {"/a": 15, "/b": 15})  # each brief gets all of its own
        risk = {"id": "TC-1", "route": "/a", "title": "Zone limit", "steps": ["x"], "expected": "y", "priority": "P1"}
        one_page = {**base, "cases": [risk], "approvals": {"reviewed": True, "items": explore_items("/b", 25)}}
        self.assertEqual(len(approvals.for_cases(one_page, [], ["/b"]).may_change), approvals.MAY_CHANGE_LINES)
        cut = lambda plan: [w for w in plan_lint.write_warnings(plan, d) if "a brief passes on only" in w]
        d = self.rundir("2026-11-23-explore-zones")
        with self.subTest("no case: no page's brief is cut"):
            self.assertEqual(cut(no_case), [])
        with self.subTest("a target page with no case: its brief is cut"):
            self.assertEqual(len(cut(one_page)), 1)


class LeftoverNotes(Base):
    def test_a_leftover_named_after_nothing_left_behind_is_still_a_delete_todo(self):
        """Found by the follow-up pass (1ac4674): _NOTHING_RE reads `nothing left behind` and `no records left` as
        naming nothing and then, as the old `none` rule did, takes any text after a comma, semicolon or bracket as
        part of it, so `Left in the app: nothing left behind, except zone qa-sdet-9 (its delete failed)` gives no
        Delete to-do; before the fix that note was listed (docs/GUIDE.md: What to do lists the test records the
        explorer couldn't delete)."""
        notes = "Explored.\nLeft in the app: nothing left behind, except zone qa-sdet-9 (its delete failed)"
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "notes": notes})])
        self.assertIn("qa-sdet-9", report.render_handoff(d))


class CommentFiles(Base):
    def test_a_render_keeps_a_users_numbered_copy_of_the_comment(self):
        """Found by the follow-up pass (1ac4674): _COMMENT_FILE_RE takes `jira-comment-<KEY>.txt` with re.I, so any
        `jira-comment-<word>-<n>.txt` reads as a render's: a copy the user saved to edit before posting,
        `jira-comment-draft-2.txt`, is deleted by the next `qa-mem report`, the very loss the fix was for
        (`jira-comment-edited.txt`)."""
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", RUN1)])
        report.write_report(d)
        mine = d / "jira-comment-draft-2.txt"
        mine.write_text("my edited comment")
        report.write_report(d)
        self.assertTrue(mine.is_file())


class HandoffDigest(Base):
    def test_the_digest_of_a_long_plan_handoff_keeps_its_validation_warnings_whole(self):
        """Found by the follow-up pass (1ac4674): handoff_digest adds the validation warnings only when the cut head
        lacks their heading; a plan's handoff (no What to do) whose heading falls just inside DIGEST_CHARS keeps the
        heading but loses the warnings to the cut (`- IMP-1 (Export, /export) has no case …`), where before the fix
        they were added whole (its docstring: the head, `then any report validation warnings`)."""
        plan = {**copy.deepcopy(PLAN1), "kind": "plan"}
        plan["impact_map"] = [
            {"id": "IMP-1", "area": "Export", "component": "CSV", "expected": "x", "route": "/export"}
        ]
        plan["questions"] = [
            f"Q{n} [BLOCKING] Does the speed limit of zone type {n} apply to every vehicle class, including the "
            f"emergency and maintenance fleets that the depot manages on behalf of region {n}?"
            + (" Ask the depot lead before the run starts." if n == 1 else "")
            for n in range(1, 15)
        ]
        d = self.rundir("2026-11-23-PROJ-1", plan=plan)
        _, h = report.write_report_with_handoff(d)
        warning = "- IMP-1 (Export, /export) has no case on its route and no exclusion_reason"
        self.assertIn(warning, h)
        self.assertIn(warning, report.handoff_digest(h))


class FailedImageLetterCase(Base):
    def take_failing(self, name):
        missing = {"status": "missing", "target": "#msg"}
        with (
            FakeBrowser(lambda cmd: done(0, out=json.dumps(missing) + "\n")),
            mock.patch.object(evidence, "has_pillow", return_value=True),
        ):
            return cli("evidence", str(self.ev / name), "--selector", "#msg", "--label", LABEL)

    def test_a_failed_image_leaves_no_earlier_image_named_png_in_upper_case(self):
        """Found by the follow-up pass (f46b5f4): finish's failure rule now looks for the image's spellings with
        `glob("*.png")`, which is case-sensitive, so an earlier `TC-1.PNG` (an image of TC-1: run_folder.image_slug
        reads `.png` in any case, and `qa-mem evidence` takes it) stays after a failed capture. Given the very name
        `TC-1.PNG`, the fix even leaves it, where the exact unlink before it removed it; the report cites it."""
        self.ev = self.proj / "qa-out/r/evidence"
        self.ev.mkdir(parents=True)
        (self.ev / "TC-1.PNG").write_bytes(sample_png(1280, 720))
        code, _, _ = self.take_failing("TC-1.PNG")
        self.assertEqual(code, 1)
        names = run_folder.evidence_names(self.ev.parent)
        self.assertNotIn(run_folder.find_image(names, "TC-1"), names)


class NotRunPage(Base):
    def test_a_not_run_case_on_a_query_page_names_its_page(self):
        """Found by the follow-up pass (9095b57): the fix made a blocked run's reason name its page with its query
        (blocked_said: core.keyed_route), but results._blocked's NOT_RUN reason still takes core.norm_route, so a
        query-routed app's case no run reported reads `TC-1 not run: no result reported for /index.php`, the page
        dispatch would never key, and two such pages' cases are one reason."""
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "x"}, {"id": "AC-2", "text": "y"}]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/index.php?page=zones", "title": "Sort"},
                {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-2", "route": "/index.php?page=maps", "title": "Pan"},
            ],
        }
        d = self.rundir("PROJ-1-not-run", plan=plan, runs=[("other", ran("/other"))])
        t = results.folder_results(d, results.load_run(d)).tickets["PROJ-1"]
        self.assertIn("/index.php?page=zones", t.why)


class ImpactIdSpelling(Base):
    def test_a_case_id_with_a_space_agrees_with_its_impact_entry(self):
        """Found by the follow-up pass (9095b57): the fix keys the plan's cases by workspace.flat (`TC-1 ` is TC-1, as
        dispatch and the brief spell it) in impact_map._own_cases, but _entry_warnings' last check still compares the
        raw `str(c.get("id"))`, so a case `TC-1 ` that IMP-1 lists as its covering case gets the plan lint's warning
        `TC-1  names IMP-1, but IMP-1's covering_cases don't list TC-1 : the two must agree`."""
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "x"}]}],
            "impact_map": [{"id": "IMP-1", "route": "/form", "area": "Speed form", "covering_cases": ["TC-1"]}],
            "cases": [{"id": "TC-1 ", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "impact_ids": ["IMP-1"]}],
        }
        m = impact_map.read(plan)
        self.assertEqual((m.locations[0].cases[0]["route"], m.locations[0].status), ("/form", "covered"))
        self.assertEqual([w for w in m.warnings if "must agree" in w], [])


if __name__ == "__main__":
    unittest.main()
