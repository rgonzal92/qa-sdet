"""What memory says a page's checks covered (qa_sdet.coverage): one page and every page read the same rows."""

import unittest
from unittest import mock

from support import MemBase, core, run

from qa_sdet import cli, coverage, ingest


def page_run(route, build="1.0", **page):
    r = run(build, **page)
    r["target"], r["pages"][0]["route"] = route, route
    return r


class OnePageAndEveryPage(MemBase):
    def setUp(self):
        super().setUp()
        check = lambda h, result: [{"target": "speed", "heuristic": h, "result": result}]
        ingest.ingest(self.con, page_run("/form", coverage=check("boundary", "fail")), "2026-01-02T00:00:00Z")
        ingest.ingest(self.con, page_run("/list", coverage=check("empty-null", "blocked")), "2026-01-02T00:00:00Z")

    def test_page_coverage_of_one_page_is_its_entry_of_every_page(self):
        every = coverage.page_coverage(self.con, "1.0", {})
        self.assertEqual(sorted(every), ["/form", "/list"])
        for route in every:
            one = coverage.page_coverage(self.con, "1.0", {}, [route])
            self.assertEqual(vars(one[route]), vars(every[route]))
        form = every["/form"]
        self.assertEqual(
            (form.on_build, form.tried, form.targets), ({"boundary": ["speed:fail"]}, {"boundary"}, {"speed"})
        )
        self.assertEqual(every["/list"].tried, set())  # only blocked: still untried
        self.assertEqual(vars(coverage.page_coverage(self.con, "1.0", {}, ["/none"])["/none"])["tried"], set())

    def test_checks_on_another_build_count_only_when_carried(self):
        self.assertEqual(coverage.page_coverage(self.con, "2.0", {}), {})
        carried = coverage.page_coverage(self.con, "2.0", {"/form": "2026-01-01T00:00:00Z"}, ["/form"])["/form"]
        self.assertEqual(
            (carried.on_build, carried.earlier, carried.builds), ({}, {"boundary": ["speed:fail"]}, ["1.0"])
        )

    def test_states_and_visits_of_one_page_are_its_entry_of_every_page(self):
        self.assertEqual(coverage.states_by_page(self.con, ["/form"]), {})
        pages = self.con.execute("SELECT route, last_verified FROM pages ORDER BY route").fetchall()
        every = coverage.last_visits(self.con, pages)
        self.assertEqual(sorted(every), ["/form", "/list"])
        self.assertEqual(coverage.last_visits(self.con, pages[:1]), {"/form": every["/form"]})


class FixedBugs(MemBase):
    def setUp(self):
        super().setUp()
        bug = {"route": "/form", "title": "t", "symptom": "speed 999 saved"}
        ingest.ingest(self.con, run(bugs=[bug]), "2026-01-01T00:00:00Z")
        self.h = core.bug_hash("/form", "speed 999 saved")
        with mock.patch.object(core, "now", return_value="2026-01-01T12:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [self.h, "FIXED"])

    def recheck(self, build, day):
        ingest.ingest(
            self.con,
            run(build, coverage=[{"target": self.h, "heuristic": "regression", "result": "pass"}]),
            f"2026-01-{day:02}T00:00:00Z",
        )

    def test_a_recheck_on_a_later_build_clears_the_bug_on_that_build_and_settles_it(self):
        self.assertEqual(coverage.unrechecked([self.h], [], {}, "1.0"), 1)
        self.recheck("2.0", 2)
        rows = coverage.rechecks(self.con)
        self.assertEqual(coverage.rechecks(self.con, ["/form"]), rows)
        self.assertEqual(coverage.rechecks(self.con, []), {})
        self.assertEqual(coverage.rechecked_in(rows["/form"], "2.0"), {self.h})
        self.assertEqual(coverage.rechecked_in(rows["/form"], "3.0"), set())
        settled = coverage.settled(self.con)
        self.assertEqual(settled, {"/form": {self.h: "2.0"}})
        self.assertEqual(coverage.settled(self.con, None, ["/form"]), settled)
        self.assertEqual(coverage.unrechecked([self.h], rows["/form"], settled["/form"], "3.0"), 0)

    def test_the_git_floor_reaches_back_to_the_oldest_recheck(self):
        self.recheck("2.0", 2)
        self.assertEqual(coverage.git_floor(self.con, {}, None, ["/form"]), "2026-01-02T00:00:00Z")
        self.assertEqual(coverage.git_floor(self.con, {}, None), "2026-01-02T00:00:00Z")
        self.assertEqual(coverage.git_floor(self.con, {}, None, ["/list"]), "")
        self.assertEqual(coverage.git_floor(self.con, {"/x": "2025-01-01T00:00:00Z"}, None), "2025-01-01T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
