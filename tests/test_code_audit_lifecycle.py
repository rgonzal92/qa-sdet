"""The code audit's run-lifecycle findings (run folder, brief, dispatch, next-action): one failing test per bug."""

import json
import os
import time
import unittest

from support import PLAN, Base, brief, cli

from qa_sdet import brief_format, run_folder, runstate


def case(cid, route):
    return {
        "id": cid,
        "ticket": "PROJ-1",
        "ac": "AC-1",
        "route": route,
        "title": f"title of {cid}",
        "priority": "P1",
        "steps": ["Open the page"],
        "expected": "It shows",
    }


def ticket_plan(*cases):
    return {
        "kind": "ticket",
        "approvals": {"reviewed": True, "items": []},
        "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "The page shows"}]}],
        "cases": list(cases),
    }


class AuditLifecycle(Base):
    def setUp(self):
        super().setUp()
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])

    def dispatch(self, run, *args):
        code, out, err = cli("dispatch", str(run), *args)
        return code, (json.loads(out) if code == 0 else None), err

    def test_a_drifted_pass_keeps_the_query_its_retest_dispatch_takes(self):
        """Found by the code audit: drifted_retest moves a drifted ticket's passes into retest_cases with the route
        passed_cases spells (norm_route, its query dropped), so `--retest` dispatches `/index.php --cases TC-1` and
        dispatch refuses it: TC-1's route is /index.php?page=zones."""
        d = self.rundir(
            "tickets/PROJ-1-zones",
            plan=ticket_plan(case("TC-1", "/index.php?page=zones")),
            runs=[
                (
                    "index",
                    {
                        "run_id": "ticket-index-20261201-1200",
                        "mode": "ticket",
                        "target": "/index.php?page=zones",
                        "build": "1.0",
                        "status": "COMPLETED",
                        "cases": [{"id": "TC-1", "status": "PASS", "actual": "it showed"}],
                    },
                )
            ],
        )
        latest = runstate.plan_find(self.proj, run_dir=str(d))["latest_run"]
        moved = runstate.drifted_retest(latest, ["PROJ-1"])
        route = next(c["route"] for c in moved["retest_cases"] if c["id"] == "TC-1")
        code, _, err = self.dispatch(d, "--route", route, "--cases", "TC-1")  # ticket-stages.md, the --retest row
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(route, "/index.php?page=zones")

    def test_a_drifted_tickets_shared_pass_is_retested(self):
        """Found by audit: a pass of a case shared with the drifted ticket (`PROJ-1, PROJ-2`) was kept: it was checked
        against the old requirements too."""
        d = self.rundir("tickets/PROJ-1-zones", plan=ticket_plan(case("TC-1", "/zones")))
        passed = [{"id": "TC-1", "ticket": "PROJ-1, PROJ-2"}, {"id": "TC-2", "ticket": "PROJ-2"}]
        moved = runstate.drifted_retest({"run_dir": str(d), "passed_cases": passed, "retest_cases": []}, ["proj-1"])
        self.assertEqual(([c["id"] for c in moved["retest_cases"]], moved["passed_cases"]), (["TC-1"], passed[1:]))

    def test_a_target_route_with_a_query_gives_that_detail_pages_cases(self):
        """Found by the code audit: --target-route goes through norm_route, which drops the query, so the brief of a
        query-routed app's detail page (/index.php?page=incident) names /index.php and gives none of that page's cases
        (GUIDE: --target-route makes --open-record open that exact detail page)."""
        d = self.rundir(
            "tickets/PROJ-1-incidents",
            plan=ticket_plan(case("TC-1", "/index.php?page=incidents"), case("TC-2", "/index.php?page=incident")),
        )
        code, out, err = self.dispatch(
            d,
            "--route",
            "/index.php?page=incidents",
            "--open-record",
            "--target-route",
            "/index.php?page=incident",
        )
        self.assertEqual((code, err), (0, ""))
        head = brief_format.head(run_folder.brief(d, out["slug"]).read_text())
        self.assertIn("TC-2", head.cases)
        self.assertEqual(head.route, "/index.php?page=incident")

    def test_a_card_heading_in_the_rules_hides_the_cards_open_sections(self):
        """Found by the code audit: brief_format._card starts at the first `## Card` line, and the brief prints
        qa-rules.md above the card, so a rule file with that heading makes open_sections read the rules and miss the
        explore card's UNTRIED line: the stop check never asks for the untried heuristics."""
        plan = {
            "kind": "explore",
            "title": "form",
            "targets": ["/form"],
            "approvals": {"reviewed": True, "items": []},
            "tickets": [],
            "cases": [],
            "questions": [],
        }
        d = self.rundir("runs/2026-12-07-form", plan=plan)
        (self.proj / "qa-rules.md").write_text("## Card\n- never pay with a real card\n")
        code, out, err = self.dispatch(d, "--route", "/form")
        self.assertEqual((code, err), (0, ""))
        text = run_folder.brief(d, out["slug"]).read_text()
        self.assertIn("Untried heuristics: ", text)  # the card lists them: a first visit's NO CARD line
        self.assertEqual(brief_format.open_sections(text), [brief_format.UNTRIED])

    def _blocked_page(self, d, slug, rid, at):
        brief(d, slug=slug, route=f"/{slug}", rid=rid)
        f = run_folder.run_file(d, slug)
        f.write_text(
            json.dumps(
                {
                    "run_id": rid,
                    "mode": "ticket",
                    "target": f"/{slug}",
                    "status": "BLOCKED",
                    "block_scope": "page",
                    "summary": f"no test data on /{slug}",
                }
            )
        )
        os.utime(run_folder.brief(d, slug), (at - 60, at - 60))
        os.utime(f, (at, at))

    def test_a_page_blocked_days_ago_starts_no_row_of_blocked_pages(self):
        """Found by the code audit: next_action carries the folder's last page-blocker streak with no time limit, so a
        new build's run days later aborts on its first blocked page with "2 pages in a row blocked (the QA app may be
        down)" and skips every other route (the sibling-folder row counts only an answer at most 5 minutes old)."""
        d = self.rundir("tickets/PROJ-1-form", plan=PLAN)
        days_ago = time.time() - 3 * 86400
        self._blocked_page(d, "list", "ticket-list-20261204-1200", days_ago)
        self.assertEqual(runstate.next_action(d, "list")["action"], "continue")
        state = json.loads(run_folder.next_action(d).read_text())
        run_folder.next_action(d).write_text(json.dumps({**state, "at": days_ago + 1}))  # it answered then
        self._blocked_page(d, "form", "ticket-form-20261207-1200", time.time())  # today's run, its first page
        self.assertEqual(runstate.next_action(d, "form")["action"], "continue")

    def test_a_page_blocker_whose_summary_has_signin_inside_a_word_is_no_sign_in(self):
        """Found by the code audit: block_scope reads a run with no block_scope as a sign-in blocker when its summary
        holds `signin` inside a word (`assigning`, `designing`), so next-action says recover_sso for a page blocker."""
        run = {"status": "BLOCKED", "summary": "the assigning dialog never opens: no agents in this tenant"}
        self.assertEqual(runstate.block_scope(run), "page")


if __name__ == "__main__":
    unittest.main()
