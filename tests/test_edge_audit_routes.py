"""The edge-case audit's route findings (F3): a page dispatched at its shell route is the page a plan names by its
module route (its cases, approvals and Impact focus), a module route's query survives its shell spelling, a route's
saved walk is kept apart from a change's, and a target with no walk reads as missing."""

import json
import unittest

import test_dispatch

from support import Base, cli

from qa_sdet import approvals, run_folder, runstate, saved_walk

CASE = {"id": "TC-1", "route": "/m/zones", "steps": ["Open"], "expected": "x", "priority": "P1", "title": "Zones"}
ITEM = {"id": "APR-1", "kind": "data_change", "summary": "Rename zone qa-sdet-1", "target": "zone qa-sdet-1",
        "cases": [], "routes": ["/m/zones"], "parameters": {}, "status": "pending"}  # fmt: skip
IMPACT = {"id": "IMP-1", "route": "/m/zones", "area": "Zones", "component": "ZoneTable", "risk": "high",
          "covering_cases": [], "exclusion_reason": "seen by hand"}  # fmt: skip


class ShellDispatch(Base):
    def setUp(self):
        super().setUp()
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        self.run = self.rundir("2026-12-07-zones")
        test_dispatch.Dispatch.mount(self, "/ops/zones", "/m/zones")

    def write(self, status):
        plan = {"kind": "explore", "tickets": [], "cases": [CASE], "questions": [], "targets": ["/m/zones"],
                "impact_map": [IMPACT], "approvals": {"reviewed": True, "items": [{**ITEM, "status": status}]}}  # fmt: skip
        run_folder.plan(self.run).write_text(json.dumps(plan))

    def test_the_shell_route_gets_the_module_routes_cases_approvals_and_impact(self):
        self.write("pending")
        code, _, err = cli("dispatch", str(self.run), "--route", "/ops/zones")
        self.assertEqual(code, 2, "a pending approval on /m/zones was not asked at its shell route")
        self.assertIn("APR-1", err)
        self.write("approved")
        code, out, err = cli("dispatch", str(self.run), "--route", "/ops/zones")
        self.assertEqual(code, 0, err)
        out = json.loads(out)
        self.assertEqual(out["case_count"], 1)
        brief = open(out["brief"]).read()  # noqa: SIM115
        self.assertIn("Rename zone qa-sdet-1", brief)
        self.assertIn("## Impact focus", brief)
        self.assertIn("IMP-1", brief)


class ShellProgress(unittest.TestCase):
    def test_a_module_routes_query_survives_its_shell_spelling(self):
        cases = [{"id": "TC-1", "route": "/m/zones?tab=2", "status": "PASS"}]
        runs = [("run-ops-zones.json", {"target": "/ops/zones?tab=2", "status": "blocked"})]
        todo, _ = runstate._route_progress(cases, runs, {"/m/zones": "/ops/zones"})
        self.assertEqual(todo, ["/m/zones?tab=2"])  # its run at the shell route ended blocked


class CutAliases(unittest.TestCase):
    def test_one_page_spelled_two_ways_is_one_brief(self):
        n = approvals.MAY_CHANGE_LINES + 1
        items = [{**ITEM, "id": f"APR-{i}", "summary": f"Change {i}", "status": "approved",
                  "routes": ["/m/zones" if i % 2 else "/ops/zones"]} for i in range(1, n + 1)]  # fmt: skip
        plan = {"kind": "explore", "targets": ["/ops/zones"], "cases": [],
                "approvals": {"reviewed": True, "items": items}}  # fmt: skip
        self.assertEqual(approvals.may_change_cut(plan)[0], 0)  # read as two pages
        self.assertEqual(approvals.may_change_cut(plan, {"/m/zones": "/ops/zones"})[0], 1)


class SplitWalks(Base):
    def test_a_route_walk_and_a_change_walk_are_kept_apart(self):
        d = self.rundir()
        route = {"mode": "route", "route": "/a", "repos": [], "routes": [{"route": "/x"}], "unresolved": []}
        change = {"ticket": {"key": "PROJ-1"}, "routes": [{"route": "/y"}], "unresolved": []}
        saved_walk.save(d, change)
        saved_walk.save(d, route)
        self.assertEqual(json.loads(run_folder.consumers(d).read_text()), change)
        self.assertEqual(json.loads(run_folder.consumers_routes(d).read_text()), route)
        self.assertEqual(saved_walk.read(d).ticket, "PROJ-1")
        self.assertEqual(saved_walk.read(d, ["/a"]).routes, [{"route": "/x"}])

    def test_a_target_no_walk_reached_reads_as_missing(self):
        d = self.rundir()
        saved_walk.save(d, {"mode": "route", "route": "/a", "routes": [{"route": "/x"}], "unresolved": []})
        self.assertEqual(saved_walk.read(d, ["/b"]).state, "missing")
        self.assertEqual(saved_walk.read(d, ["/a", "/b"]).state, "saved")

    def test_a_route_walk_saved_before_the_split_is_still_read(self):
        d = self.rundir()
        legacy = {"mode": "route", "route": "/a", "routes": [{"route": "/x"}], "unresolved": []}
        run_folder.consumers(d).write_text(json.dumps(legacy))
        self.assertEqual(saved_walk.read(d, ["/a"]).routes, [{"route": "/x"}])


if __name__ == "__main__":
    unittest.main()
