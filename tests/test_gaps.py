"""`qa-mem gaps`, `blindspots`, `hotspots` and `history` (qa_sdet.gaps), and the observed endpoints they read."""

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from support import MemBase, core, git, git_repo, run
from support import cli as qa_mem

from qa_sdet import cards, cli, coverage, gaps, ingest, memory, run_folder


class Gaps(MemBase):
    """`qa-mem gaps`: every page, the most urgent to explore first."""

    def row(self, page, kind, label, value, src, repo="/repo", area="frontend"):
        with self.con:
            if page != "*":
                self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (page,))
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (page, kind, label, value, f"{src}:1", repo, area, core.now(), src),
            )

    def visit(self, route, build, ts):
        ingest.ingest(self.con, {"run_id": f"r-{route}-{ts}", "build": build, "pages": [{"route": route}]}, ts)

    @staticmethod
    def lines(out):
        return [x for x in out.splitlines() if x.startswith("- ")]

    def commit(self, repo, rel, when):
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = when  # restored by the sandbox
        (repo / rel).write_text(when)
        git(repo, "commit", "-qam", when)

    def test_no_pages_is_a_hint(self):
        self.assertIn("/qa-sdet:qa-init", gaps.gaps(self.con))

    def test_order_never_explored_then_old_build_then_the_rest(self):
        self.row("/new", "rule", "speed", "max 130", "src/New.jsx")
        self.visit("/old", "1.0", "2026-01-01T00:00:00Z")
        self.visit("/cur", "2.0", "2026-01-02T00:00:00Z")
        self.visit("/unread", "unknown", "2026-01-03T00:00:00Z")
        out = gaps.gaps(self.con)
        self.assertIn("current build 2.0", out.splitlines()[0])
        lines = self.lines(out)
        self.assertTrue(lines[0].startswith('- /new "": never explored; 1 untested field'), lines)
        # no form or write call: no duplicate save to try
        self.assertTrue(lines[1].startswith('- /old "": verified on build 1.0: re-verify; 14 untried'), lines)
        self.assertEqual({x.split()[1] for x in lines[2:]}, {"/cur", "/unread"})
        self.assertIn("build never read", next(x for x in lines if "/unread" in x))
        self.assertTrue(out.rstrip().endswith("Next: /qa-sdet:qa-explore '/new'"), out)

    def test_source_changed_since_the_last_visit(self):
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        repo = git_repo(self.t / "app", {"src/Form.jsx": "a", "src/Other.jsx": "b", "api/zones.js": "c"})
        rp = os.path.realpath(repo)
        self.row("/form", "api", "save", "POST /api/zones", "src/Form.jsx", rp)
        self.row("*", "api", "POST /api/zones", "create zone", "api/zones.js", rp, "backend")
        self.visit("/form", "1.0", "2026-01-05T00:00:00Z")  # after the first commit: nothing changed since
        self.commit(repo, "src/Other.jsx", "2026-01-06T00:00:00Z")  # another page's file
        self.assertNotIn("source changed", gaps.gaps(self.con))
        self.commit(repo, "api/zones.js", "2026-01-07T00:00:00Z")  # the backend of an endpoint the page calls
        self.assertIn("source changed (api/zones.js)", gaps.gaps(self.con))
        self.commit(repo, "src/Form.jsx", "2026-01-08T00:00:00Z")
        self.assertIn("source changed (api/zones.js, +1)", gaps.gaps(self.con))

    def test_a_tab_routes_card_names_the_source_change_gaps_ranks_it_by(self):
        """A tab route takes its screen's code-map rows (codemap.pattern_page): gaps ranked the tab first for a change to
        the screen's file, and the tab's card, the explorer's brief, had no CHANGED SINCE LAST VISIT line."""
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        repo = git_repo(self.t / "app", {"src/Settings.tsx": "a"})
        rp = os.path.realpath(repo)
        self.row("/settings/:id", "rule", "Name", "max 40", "src/Settings.tsx", rp)
        self.con.execute("DELETE FROM pages WHERE route='/settings/:id'")  # known from code only
        self.visit("/settings/general", "1.0", "2026-01-05T00:00:00Z")
        self.commit(repo, "src/Settings.tsx", "2026-01-07T00:00:00Z")
        self.assertIn('- /settings/general "": build 1.0; source changed (src/Settings.tsx)', gaps.gaps(self.con))
        self.assertIn(
            "CHANGED SINCE LAST VISIT (git; source HEAD may be ahead of the deployed build: attack these first): "
            "src/Settings.tsx; defined there: Name",
            cards.card(self.con, "/settings/general"),
        )

    def test_a_change_inside_a_submodule_counts(self):
        """The scan maps a submodule's files under the parent repo; the parent's log names only the submodule folder."""
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        kit = git_repo(self.t / "kit", {"Button.jsx": "a"})
        app = git_repo(self.t / "app", {"src/Form.jsx": "a"})
        git(app, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(kit), "lib/kit")
        git(app, "commit", "-qm", "add kit")
        self.row("/form", "locator", "Save", "getByLabel('Save')", "lib/kit/Button.jsx", os.path.realpath(app))
        self.row("/other", "locator", "Name", "getByLabel('Name')", "lib/kitchen.js", os.path.realpath(app))
        self.visit("/form", "1.0", "2026-01-05T00:00:00Z")
        self.visit("/other", "1.0", "2026-01-05T00:00:00Z")
        self.commit(kit, "Button.jsx", "2026-01-06T00:00:00Z")
        git(app / "lib/kit", "fetch", "-q")
        git(app / "lib/kit", "checkout", "-q", "FETCH_HEAD")
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-07T00:00:00Z"
        git(app, "commit", "-qam", "bump kit")  # the parent's log lists only 'lib/kit'
        out = gaps.gaps(self.con)
        self.assertIn(
            "source changed (lib/kit/Button.jsx)", next(x for x in out.splitlines() if x.startswith("- /form "))
        )
        self.assertNotIn(
            "source changed", next(x for x in out.splitlines() if x.startswith("- /other "))
        )  # 'lib/kitchen.js'

    def test_source_changes_on_a_page_whose_build_was_never_read(self):
        """No last_verified (build unreadable): the last run on the page is the visit to compare commits against."""
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        repo = git_repo(self.t / "app", {"src/Form.jsx": "a"})
        self.row("/form", "rule", "speed", "max 130", "src/Form.jsx", os.path.realpath(repo))
        ingest.ingest(
            self.con,
            {"run_id": "r1", "target": "http://qa/form", "build": "unknown", "pages": [{"route": "/form"}]},
            "2026-01-05T00:00:00Z",
        )
        self.assertNotIn("source changed", gaps.gaps(self.con))
        self.commit(repo, "src/Form.jsx", "2026-01-06T00:00:00Z")
        self.assertIn("source changed (src/Form.jsx)", gaps.gaps(self.con))

    def test_routes_with_an_id_are_not_batch_picks(self):
        """'/incidents/:id' can't be opened as is: gaps marks it, Next: and --json skip it."""
        self.row("/incidents/:id", "rule", "title", "required", "src/Detail.jsx")
        self.row("/incidents", "rule", "q", "max 50", "src/List.jsx")
        out = gaps.gaps(self.con)
        self.assertIn("(needs a record id)", next(x for x in self.lines(out) if "/incidents/:id" in x))
        self.assertTrue(out.rstrip().endswith("Next: /qa-sdet:qa-explore '/incidents'"), out)
        data = json.loads(gaps.gaps(self.con, top=1, as_json=True))
        self.assertEqual(([p["route"] for p in data["pages"]], data["needs_id"]), (["/incidents"], ["/incidents/:id"]))

    def test_a_run_that_reached_a_detail_page_from_a_list_page_is_its_way_in(self):
        """Found live: a detail page with 48 verified locators stayed under needs_id: the run that opened a record
        from the list wrote no transition, so nothing knew how to get there again."""
        self.row("/incidents/:id", "rule", "title", "required", "src/Detail.jsx")
        self.row("/incidents", "rule", "q", "max 50", "src/List.jsx")
        seen = {"route": "/incidents/42", "locators": [{"name": "Title", "locator": "getByLabel('Title')"}]}
        ingest.ingest(
            self.con, {"run_id": "r1", "target": "https://qa.example.com/incidents", "build": "1", "pages": [seen]}
        )
        data = json.loads(gaps.gaps(self.con, as_json=True))
        self.assertEqual(data["needs_id"], [])
        detail = next(p for p in data["pages"] if p["route"] == "/incidents/:id")
        self.assertEqual(detail["entry_route"], "/incidents")
        # a run that started on a record, or saw nothing there, tells no way in
        self.row("/zones/:id", "rule", "name", "required", "src/Zone.jsx")
        ingest.ingest(
            self.con, {"run_id": "r2", "target": "/zones/7", "build": "1", "pages": [{**seen, "route": "/zones/7"}]}
        )
        ingest.ingest(
            self.con, {"run_id": "r3", "target": "/incidents", "build": "1", "pages": [{"route": "/zones/9"}]}
        )
        self.assertEqual(json.loads(gaps.gaps(self.con, as_json=True))["needs_id"], ["/zones/:id"])

    def test_a_route_the_coordinator_cannot_single_quote_is_no_batch_pick(self):
        """A route the map holds can carry a quote: qa-explore puts `pages` routes in `--route '<route>'`, so gaps
        --json and Next: offer only routes it can quote."""
        bad = "/zones';id;'"
        self.row(bad, "rule", "name", "required", "src/Zones.jsx")
        self.row("/incidents/:id", "rule", "title", "required", "src/Detail.jsx")
        self.row("/incidents", "locator", "Help", "getByText('Help')", "src/List.jsx")
        with self.con:  # the way into the detail page starts on a page whose route has a quote too
            self.con.execute(
                "INSERT INTO transitions(from_route, to_route, trigger, ts) VALUES(?,?,?,?)",
                ("/list'$(id)'", "/incidents/:id", "row click", core.now()),
            )
        data = json.loads(gaps.gaps(self.con, as_json=True))
        self.assertEqual([p["route"] for p in data["pages"]], ["/incidents"])
        self.assertEqual((data["needs_id"], data["unsafe"]), (["/incidents/:id"], [bad]))  # a quote needs no id
        self.assertTrue(gaps.gaps(self.con).rstrip().endswith("Next: /qa-sdet:qa-explore '/incidents'"))

    def test_next_offers_a_detail_page_it_knows_the_way_into(self):
        """Found by audit: Next: skipped every /:id route, saying they need a record id, though memory knew one's
        way in from its list page."""
        self.row("/incidents/:id", "rule", "title", "required", "src/Detail.jsx")
        with self.con:
            self.con.execute("UPDATE pages SET explored='2026-01-01T00:00:00Z' WHERE route != '/incidents/:id'")
            self.con.execute(
                "INSERT INTO transitions(from_route, to_route, trigger, ts) VALUES(?,?,?,?)",
                ("/incidents", "/incidents/:id", "row click", core.now()),
            )
            self.con.execute("INSERT OR IGNORE INTO pages(route, explored) VALUES('/incidents', '2026-01-01')")
        out = gaps.gaps(self.con, top=1)
        self.assertTrue(
            out.rstrip().endswith("Next: /qa-sdet:qa-explore '/incidents/:id' (opened from '/incidents')"), out
        )

    def test_the_card_names_what_changed_since_the_last_visit(self):
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        repo = git_repo(self.t / "app", {"src/Form.jsx": "a"})
        self.row("/form", "rule", "speed", "max 130", "src/Form.jsx", os.path.realpath(repo))
        self.visit("/form", "1.0", "2026-01-05T00:00:00Z")
        self.assertNotIn("CHANGED SINCE", cards.card(self.con, "/form"))
        self.commit(repo, "src/Form.jsx", "2026-01-06T00:00:00Z")
        line = next(x for x in cards.card(self.con, "/form").splitlines() if x.startswith("CHANGED SINCE"))
        self.assertIn("src/Form.jsx", line)
        self.assertIn("speed", line)  # the rule defined in the changed file

    def test_a_crawl_is_no_visit(self):
        """Found by the perf review: a crawl or locators run (mode map) that read the build set last_verified, so a page
        tested before a commit and crawled after it no longer said CHANGED SINCE LAST VISIT, and gaps dropped its
        'source changed'. A map run tests nothing: it takes the page's build, never its visit, whether the test run
        before it read the build or not."""
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        repo = git_repo(self.t / "app", {"src/Form.jsx": "a", "src/List.jsx": "a"})
        self.row("/form", "rule", "speed", "max 130", "src/Form.jsx", os.path.realpath(repo))
        self.row("/list", "rule", "rows", "max 50", "src/List.jsx", os.path.realpath(repo))
        self.visit("/form", "1.0", "2026-01-05T00:00:00Z")
        listed = {"run_id": "r-list", "target": "http://qa/list", "build": "unknown", "pages": [{"route": "/list"}]}
        ingest.ingest(self.con, listed, "2026-01-05T00:00:00Z")  # its build was never read: its run is the visit
        self.commit(repo, "src/Form.jsx", "2026-01-06T00:00:00Z")
        self.commit(repo, "src/List.jsx", "2026-01-06T00:00:00Z")
        for route, build in (("/form", "1.1"), ("/list", "unknown")):
            crawl = {"run_id": f"map-{route}", "mode": "map", "target": f"http://qa{route}", "build": build}
            ingest.ingest(self.con, {**crawl, "pages": [{"route": route}]}, "2026-01-07T00:00:00Z")
        self.assertEqual(
            tuple(self.con.execute("SELECT build, last_verified FROM pages WHERE route='/form'").fetchone()),
            ("1.1", "2026-01-05T00:00:00Z"),  # the crawl's build, the test run's visit
        )
        for route, src in (("/form", "src/Form.jsx"), ("/list", "src/List.jsx")):
            line = next((x for x in cards.card(self.con, route).splitlines() if x.startswith("CHANGED SINCE")), "")
            self.assertIn(src, line, route)
        out = gaps.gaps(self.con)
        self.assertIn("source changed (src/Form.jsx)", next(x for x in self.lines(out) if x.startswith("- /form ")))
        crawled = {"run_id": "map-new", "mode": "map", "target": "http://qa/new", "build": "1.1"}
        ingest.ingest(self.con, {**crawled, "pages": [{"route": "/new"}]}, "2026-01-07T00:00:00Z")
        self.assertIn("verified=never", cards.card(self.con, "/new"))  # crawled, never tested

    def test_a_state_visited_on_an_unread_build_is_due_again_after_a_week(self):
        """Found by audit: due_states took 'unknown' == 'unknown' as the same build, so a state a run that couldn't read
        the build visited stayed visited for good, while locators and coverage expire after a week (on_build)."""
        self.visit("/p", "unknown", core.now())
        with self.con:
            self.con.executemany(
                "INSERT INTO page_states(page, state_key, status, build, ts) VALUES('/p', ?, 'visited', 'unknown', ?)",
                [("tab: Old", "2025-01-01T00:00:00Z"), ("tab: New", core.now())],
            )
        for states in (None, coverage.states_by_page(self.con)):
            due = coverage.due_states(self.con, "/p", core.UNKNOWN, states)
            self.assertEqual([x["state_key"] for x in due], ["tab: Old"])
        self.assertIn("UNVISITED STATES", cards.card(self.con, "/p"))
        self.assertIn("tab: Old", cards.card(self.con, "/p"))
        (pg,) = json.loads(gaps.gaps(self.con, as_json=True))["pages"]
        self.assertEqual(pg["unvisited_states"], 1)

    def test_gaps_and_the_card_agree_on_the_last_visit_after_a_crawl_then_an_unread_build(self):
        """Found by audit: a crawl gave the page a build, then a test run that couldn't read it left last_verified
        empty; the card took that run as the visit, gaps took none (it wanted the page's build unread too)."""
        crawl = {"run_id": "map-p", "mode": "map", "target": "http://qa/p", "build": "1.0", "pages": [{"route": "/p"}]}
        ingest.ingest(self.con, crawl, "2026-01-05T00:00:00Z")
        tested = {"run_id": "r-p", "target": "http://qa/p", "build": "unknown", "pages": [{"route": "/p"}]}
        ingest.ingest(self.con, tested, "2026-01-06T00:00:00Z")
        pg = self.con.execute("SELECT * FROM pages WHERE route='/p'").fetchone()
        self.assertIsNone(pg["last_verified"])
        self.assertEqual(coverage.last_visits(self.con, [pg]), {"/p": "2026-01-06T00:00:00Z"})

    def test_a_spot_check_is_no_visit_of_a_page_no_run_verified(self):
        """ADR 0021: a spot-check checked one component of a secondary page. Found by the 2026-12-06 review: on a page
        no run had verified, its time became the page's last visit, so CHANGED SINCE LAST VISIT counted from it."""
        spot = {"run_id": "s-q", "mode": "spot-check", "target": "http://qa/q", "build": "1.0", "status": "COMPLETED",
                "pages": [{"route": "/q"}]}  # fmt: skip
        ingest.ingest(self.con, spot, "2026-01-07T00:00:00Z")
        pg = self.con.execute("SELECT * FROM pages WHERE route='/q'").fetchone()
        self.assertIsNone(pg["last_verified"])
        self.assertEqual(coverage.last_visits(self.con, [pg]), {})
        explored = {**spot, "run_id": "e-q", "mode": "explore", "build": "unknown"}
        ingest.ingest(self.con, explored, "2026-01-08T00:00:00Z")
        pg = self.con.execute("SELECT * FROM pages WHERE route='/q'").fetchone()
        self.assertEqual(coverage.last_visits(self.con, [pg]), {"/q": "2026-01-08T00:00:00Z"})

    def test_tiers_changed_new_with_forms_old_build_current_and_history_breaks_ties(self):
        self.row("/static", "locator", "Help", "getByText('Help')", "src/Help.jsx")  # never explored, nothing to submit
        self.row("/new-form", "rule", "speed", "max 130", "src/New.jsx")  # never explored, a validated form
        self.visit("/old", "1.0", "2026-01-01T00:00:00Z")
        for route in ("/quiet", "/fragile", "/regressed"):
            self.visit(route, "2.0", "2026-01-02T00:00:00Z")
        ingest.ingest(
            self.con,
            {
                "run_id": "b",
                "build": "2.0",
                "pages": [{"route": "/fragile"}],
                "bugs": [
                    {"route": "/fragile", "title": f"t{i}", "symptom": f"s{i}", "severity": "HIGH"} for i in range(2)
                ],
            },
            "2026-01-02T00:00:00Z",
        )
        ingest.ingest(
            self.con,
            {
                "run_id": "c",
                "build": "2.0",
                "pages": [{"route": "/regressed"}],
                "bugs": [{"route": "/regressed", "title": "r", "symptom": "r"}],
            },
            "2026-01-02T00:00:00Z",
        )
        self.con.execute("UPDATE bugs SET status='REGRESSED' WHERE page='/regressed'")
        self.con.execute("UPDATE bugs SET status='FILED' WHERE page='/fragile'")
        routes = [p["route"] for p in json.loads(gaps.gaps(self.con, as_json=True))["pages"]]
        self.assertEqual(routes[:3], ["/regressed", "/new-form", "/old"])
        self.assertLess(routes.index("/fragile"), routes.index("/quiet"))  # 2 HIGH bugs: a hotspot first in its tier
        self.assertEqual(routes[-1], "/static")
        info = json.loads(gaps.gaps(self.con, as_json=True))["pages"][0]
        self.assertEqual((info["tier"], info["hotspot"] >= 0), ("changed or regressed", True))

    def test_a_repo_git_cannot_read_is_named_not_fatal(self):
        self.row("/form", "rule", "speed", "max 130", "src/Form.jsx", "/nowhere/repo")
        self.visit("/form", "1.0", "2026-01-05T00:00:00Z")
        out = gaps.gaps(self.con)
        self.assertIn("/form", out)
        self.assertIn("source changes not checked for /nowhere/repo", out)

    def test_cli(self):
        self.visit("/form", "1.0", "2026-01-05T00:00:00Z")
        code, out, _ = qa_mem("gaps")
        self.assertEqual(code, 0)
        self.assertIn("/form", out)

    def test_gaps_changed_top_json_and_unrechecked_fixed(self):
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = "2026-01-01T00:00:00Z"
        repo = git_repo(self.t / "app", {"src/A.jsx": "a", "src/B.jsx": "b", "src/C.jsx": "c"})
        rp = os.path.realpath(repo)
        for route, src in (("/a", "src/A.jsx"), ("/b", "src/B.jsx"), ("/c", "src/C.jsx")):
            self.row(route, "rule", "x", "req", src, rp)
            self.visit(route, "1.0", "2026-01-05T00:00:00Z")
        # Before any source changes: --changed reports none cleanly
        code, out, _ = qa_mem("gaps", "--changed")
        self.assertEqual(code, 0)
        self.assertIn("no pages with source changes", out)
        code, jout, _ = qa_mem("gaps", "--changed", "--json")
        self.assertEqual((code, json.loads(jout)["pages"]), (0, []))
        # Modify A and C; mark a FIXED bug on B (un-rechecked)
        self.commit(repo, "src/A.jsx", "2026-01-06T00:00:00Z")
        self.commit(repo, "src/C.jsx", "2026-01-07T00:00:00Z")
        ingest.ingest(
            self.con,
            {
                "run_id": "fb",
                "build": "1.0",
                "pages": [{"route": "/b"}],
                "bugs": [{"route": "/b", "title": "old", "symptom": "old"}],
            },
            "2026-01-05T00:00:00Z",
        )
        h = core.bug_hash("/b", "old")
        self.con.execute("UPDATE bugs SET status='FIXED' WHERE hash=?", (h,))
        self.con.commit()
        code, jout, _ = qa_mem("gaps", "--changed", "--json")
        data = json.loads(jout)
        self.assertEqual(code, 0)
        self.assertEqual([p["route"] for p in data["pages"]], ["/a", "/c"])
        self.assertTrue(all(p["changed"] for p in data["pages"]))
        code, jtop, _ = qa_mem("gaps", "--top", "2", "--json")
        self.assertEqual((code, len(json.loads(jtop)["pages"])), (0, 2))
        code, jall, _ = qa_mem("gaps", "--json")
        by_route = {p["route"]: p for p in json.loads(jall)["pages"]}
        self.assertEqual(by_route["/b"]["unrechecked_fixed"], 1)
        self.assertIn("1 fixed bug to re-check", qa_mem("gaps")[1])
        for bad in ("0", "-2", "abc"):
            self.assertEqual(qa_mem("gaps", "--top", bad)[0], 2, bad)


def days_ago(n):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - n * 86400))


class CarryOver(MemBase):
    """Coverage of an earlier build still counts on a new one when git shows no mapped source file of the page changed
    since, for 14 days after each test (P10). States are never carried."""

    row, commit = Gaps.row, Gaps.commit

    def setUp(self):
        super().setUp()
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = days_ago(20)
        self.repo = git_repo(self.t / "app", {"src/Form.jsx": "a", "src/Other.jsx": "b"})
        self.row("/form", "rule", "speed", "max 130", "src/Form.jsx", os.path.realpath(self.repo))
        self.row("/form", "rule", "name", "required", "src/Form.jsx", os.path.realpath(self.repo))

    def tested(self, days=3, build="1.0", coverage=None, states=None):
        page = {"route": "/form", "name": "Form", "states": states or []}
        page["coverage"] = coverage or [
            {"target": "speed", "heuristic": "boundary", "result": "pass"},
            {"target": "name", "heuristic": "empty-null", "result": "fail"},
            {"target": "x", "heuristic": "sequence-repeat", "result": "blocked"},
            {"target": "abc123", "heuristic": "regression", "result": "pass"},
        ]
        at = days_ago(days)  # read once: a second boundary between two reads made the test flaky
        ingest.ingest(self.con, {"run_id": f"r{days}{build}", "build": build, "pages": [page]}, at)
        return at

    def new_build(self):  # another page's run reads the new build: /form was last verified on 1.0
        ingest.ingest(self.con, {"run_id": "r2", "build": "2.0", "pages": [{"route": "/other"}]}, days_ago(1))

    def untried(self):
        """(the card's UNTRIED, gaps' untried count for /form)."""
        card = cards.card(self.con, "/form")
        line = card.split("UNTRIED: ")[1].splitlines()[0]
        info = {p["route"]: p for p in json.loads(gaps.gaps(self.con, as_json=True))["pages"]}["/form"]
        return line.split(", "), info["untried"], info["untested_fields"], card

    def test_unchanged_source_carries_coverage_to_the_new_build(self):
        at = self.tested()
        self.new_build()
        untried, n, untested, card = self.untried()
        self.assertNotIn("boundary", untried)
        self.assertNotIn("empty-null", untried)
        self.assertIn("sequence-repeat", untried)  # only blocked: retried
        self.assertEqual((n, untested), (len(untried), 0))  # gaps agrees with the card
        self.assertNotIn("UNTESTED TARGETS", card)  # speed and name were checked on 1.0
        line = next(x for x in card.splitlines() if x.startswith("COVERED EARLIER"))
        self.assertTrue(
            line.startswith(
                f"COVERED EARLIER (builds 1.0; no mapped source changed since {at[:10]}; each expires 14 days "
                "after its test): "
            ),
            line,
        )
        self.assertIn("boundary(speed:pass)", line)
        self.assertIn("empty-null(name:fail)", line)
        self.assertNotIn("regression", line)  # a fixed bug's re-check belongs to its build
        self.assertNotIn("sequence-repeat", line)
        self.assertNotIn("COVERED on build", card)  # nothing on 2.0 itself
        self.assertIn("NOTE: current build is 2.0; facts and locators below are from build 1.0: re-verify", card)
        self.assertEqual(coverage.carried_since(self.con, "2.0", ["/form"]).get("/form"), at)

    def test_a_commit_to_a_mapped_file_since_the_test_carries_nothing(self):
        self.tested()
        self.new_build()
        self.commit(self.repo, "src/Other.jsx", days_ago(2))  # another page's file: still carried
        self.assertNotIn("boundary", self.untried()[0])
        self.commit(self.repo, "src/Form.jsx", days_ago(2))
        untried, n, untested, card = self.untried()
        self.assertIn("boundary", untried)
        self.assertEqual((n, untested), (len(untried), 2))
        self.assertNotIn("COVERED EARLIER", card)
        self.assertIn("NOTE: current build is 2.0; everything below is from build 1.0: re-verify.", card)

    def test_nothing_is_carried_past_14_days_or_without_a_known_build(self):
        self.tested(days=15)
        self.new_build()
        self.assertIn("boundary", self.untried()[0])
        self.assertIsNone(coverage.carried_since(self.con, "2.0", ["/form"]).get("/form"))
        self.tested(days=3, build="unknown")  # a run that couldn't read its build: counts for a week as it is
        self.assertIsNone(coverage.carried_since(self.con, "2.0", ["/form"]).get("/form"))
        self.tested(days=3)
        self.assertIsNone(
            coverage.carried_since(self.con, "unknown", ["/form"]).get("/form")
        )  # the current build unknown
        self.assertIsNone(coverage.carried_since(self.con, None, ["/form"]).get("/form"))

    def test_each_row_expires_14_days_after_its_test(self):
        self.tested(days=15, coverage=[{"target": "speed", "heuristic": "boundary", "result": "pass"}])
        self.tested(days=3, coverage=[{"target": "name", "heuristic": "empty-null", "result": "pass"}])
        self.new_build()
        untried = self.untried()[0]
        self.assertIn("boundary", untried)
        self.assertNotIn("empty-null", untried)

    def test_no_code_map_or_git_that_cannot_answer_carries_nothing(self):
        with self.con:
            self.con.execute("UPDATE codemap SET repo='/nowhere/repo'")  # git can't read it: counts as changed
        self.tested()
        self.new_build()
        self.assertIsNone(coverage.carried_since(self.con, "2.0", ["/form"]).get("/form"))
        with self.con:
            self.con.execute("UPDATE codemap SET repo=?", (os.path.realpath(self.repo),))
        self.assertIsNotNone(coverage.carried_since(self.con, "2.0", ["/form"]).get("/form"))
        with mock.patch.object(core, "GIT_SLOW", True):  # a slow or hung git: as unreadable
            self.assertIsNone(coverage.carried_since(self.con, "2.0", ["/form"]).get("/form"))
            self.assertIn("boundary", self.untried()[0])
        with self.con:
            self.con.execute("DELETE FROM codemap")
        self.assertIsNone(
            coverage.carried_since(self.con, "2.0", ["/form"]).get("/form")
        )  # no mapped file: nothing to compare

    def test_a_card_asks_git_once_per_repo_and_sees_the_next_commit(self):
        self.tested()  # last verified, and checks to carry, 3 days ago
        with self.con:
            for h, days in (("aaaa11112222", 5), ("bbbb33334444", 4)):  # two fixed bugs, re-checked on another build
                self.con.execute(
                    "INSERT INTO bugs(hash, page, title, symptom, status, fixed_build, fixed_ts, last_seen) "
                    "VALUES(?, '/form', ?, ?, 'FIXED', '1.0', ?, ?)",
                    (h, f"bug {h}", f"bug {h}", days_ago(6), days_ago(6)),
                )
                self.con.execute(
                    "INSERT INTO coverage(page, target, heuristic, result, build, run_id, ts) "
                    "VALUES('/form', ?, 'other:regression', 'pass', '1.5', 'rx', ?)",
                    (h, days_ago(days)),
                )
        self.new_build()
        logs, real = [], core.git

        def counted(repo, *args, **kwargs):
            logs.extend([repo] if args[:1] == ("log",) else [])
            return real(repo, *args, **kwargs)

        with mock.patch.object(core, "git", side_effect=counted):
            card = cards.card(self.con, "/form")
        self.assertEqual(len(logs), 1, logs)
        self.assertIn("COVERED EARLIER", card)
        self.assertEqual(card.count("settled: re-checked on build 1.5"), 2)
        self.commit(self.repo, "src/Form.jsx", days_ago(1))
        card = cards.card(self.con, "/form")  # the commit shows: no cache outlives a call
        self.assertNotIn("COVERED EARLIER", card)
        self.assertNotIn("settled", card)
        self.assertIn("CHANGED SINCE LAST VISIT", card)

    def test_the_card_reads_its_coverage_once(self):
        self.tested()
        self.new_build()
        cov = [{"target": "speed", "heuristic": "boundary", "result": "fail"}]  # re-checked on 2.0: not EARLIER
        ingest.ingest(self.con, {"run_id": "r3", "build": "2.0", "pages": [{"route": "/form", "coverage": cov}]})
        seen = []
        self.con.set_trace_callback(seen.append)
        card = cards.card(self.con, "/form")
        self.con.set_trace_callback(None)
        lines = {x.split(" ")[0] + x.split(" ")[1]: x for x in card.splitlines() if " " in x}
        self.assertEqual(
            lines["COVEREDon"],
            "COVERED on build 2.0 (only-blocked ones are retried, listed in UNTRIED): boundary(speed:fail)",
        )
        earlier = next(x for x in card.splitlines() if x.startswith("COVERED EARLIER"))
        self.assertTrue(earlier.endswith("): empty-null(name:fail)"), earlier)  # blocked is never carried
        self.assertNotIn("boundary", card.split("UNTRIED: ")[1].splitlines()[0])
        self.assertIn("sequence-repeat", card.split("UNTRIED: ")[1].splitlines()[0])
        self.assertEqual(len([q for q in seen if "heuristic, target, result, build, ts" in q]), 1)

    def test_shell_route_card_carries_earlier_coverage_from_its_module_route(self):
        """#132(2): card carries earlier-build checks over the whole page_group, matching gaps."""
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page, kind, label, value, file, repo, area, src, ts) "
                "VALUES('/shell/form', 'route', 'Form Shell', 'module form at /form', 'config.json:1', ?, 'frontend', 'config.json', ?)",
                (str(self.repo), days_ago(10)),
            )
            self.con.execute(
                "INSERT OR IGNORE INTO pages(route, name, build) VALUES('/shell/form', 'Form Shell', '1.0')"
            )
        self.tested()  # records build 1.0 boundary/empty-null coverage under module route /form
        self.new_build()
        card = cards.card(self.con, "/shell/form")
        self.assertIn("COVERED EARLIER", card)
        untried_line = card.split("UNTRIED: ")[1].splitlines()[0]
        self.assertNotIn("boundary", untried_line)
        self.assertNotIn("empty-null", untried_line)

    def test_a_blocked_check_keeps_the_carried_pass_and_an_unread_builds_pass_is_not_carried_too(self):
        """Found by audit: a check blocked on this build hid the carried pass of the same target from COVERED EARLIER,
        and a pass on an unread build this week was listed both as COVERED and as COVERED EARLIER."""
        self.tested()
        self.new_build()
        check = lambda result: [{"target": "speed", "heuristic": "boundary", "result": result}]
        ingest.ingest(
            self.con, {"run_id": "r3", "build": "2.0", "pages": [{"route": "/form", "coverage": check("blocked")}]}
        )
        since = coverage.carried_since(self.con, "2.0", ["/form"]).get("/form")
        pc = coverage.page_coverage(self.con, "2.0", {"/form": since}, ["/form"])["/form"]
        self.assertIn("speed:pass", pc.earlier.get("boundary", []))
        self.assertIn("boundary", pc.tried)
        ingest.ingest(
            self.con, {"run_id": "r4", "build": "unknown", "pages": [{"route": "/form", "coverage": check("pass")}]}
        )
        pc = coverage.page_coverage(self.con, "2.0", {"/form": since}, ["/form"])["/form"]
        self.assertIn("speed:pass", pc.on_build["boundary"])
        self.assertNotIn("boundary", pc.earlier)

    def test_states_are_not_carried(self):
        self.tested(states=[{"key": "tab: Layers", "status": "visited"}])
        self.new_build()
        self.assertEqual([x["state_key"] for x in coverage.due_states(self.con, "/form", "2.0")], ["tab: Layers"])
        self.assertIn("UNVISITED STATES", cards.card(self.con, "/form"))


class Bulk(MemBase):
    """gaps, blindspots, hotspots and history read each table once, whatever the page count; git once per repo."""

    PER_PAGE = (  # what a per-page read looks like
        "FROM bugs WHERE page=",
        "FROM page_states WHERE page=",
        "FROM observed_endpoints WHERE route IN",
        "FROM coverage WHERE page=",
        "FROM transitions WHERE to_route=",
        "FROM blind_spots WHERE page=",
        "FROM runs WHERE build=",
    )

    def build(self, n):
        os.environ["GIT_AUTHOR_DATE"] = os.environ["GIT_COMMITTER_DATE"] = days_ago(30)
        repo = os.path.realpath(git_repo(self.t / f"app{n}", {f"src/P{i}.jsx": "x" for i in range(n)}))
        with self.con:
            for i in range(n):
                page = f"/p{i}" if i % 4 else f"/d{i}/:id"
                for kind, label, value in (("rule", "name", "required"), ("api", "c", f"POST /api/r{i % 3}")):
                    self.con.execute(
                        "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                        (page, kind, label, value, f"src/P{i}.jsx:1", repo, "frontend", "t", f"src/P{i}.jsx"),
                    )
                self.con.execute("INSERT INTO transitions VALUES(?, ?, 'open', NULL, 'link', '1', ?)",
                                 (f"/p{i + 1}", page, days_ago(1)))  # fmt: skip
                self.con.execute("INSERT INTO observed_endpoints VALUES('GET', 'api/x', '2xx', ?, '2.0', ?)",
                                 (page, days_ago(1)))  # fmt: skip
                self.con.execute("INSERT INTO blind_spots VALUES(?, 'role', 'admin', '2.0', ?, ?, 2, 'r', 0)",
                                 (page, days_ago(2), days_ago(1)))  # fmt: skip
        for i in range(n):
            page = f"/p{i}" if i % 4 else f"/d{i}/:id"
            bug = {"route": page, "title": f"b{i}", "symptom": f"b{i}", "severity": "HIGH"}
            states = [{"key": "tab: A", "status": "seen"}]
            run = {"run_id": f"r{i}", "build": "2.0", "target": page, "bugs": [bug],
                   "pages": [{"route": page, "states": states, "coverage": [
                       {"target": "name", "heuristic": "boundary", "result": "fail"}]}]}  # fmt: skip
            ingest.ingest(self.con, run, days_ago(3))
            h = core.bug_hash(page, f"b{i}")
            with self.con:
                if i % 2:
                    self.con.execute(
                        "UPDATE bugs SET status='FIXED', fixed_build='1.0', fixed_ts=? WHERE hash=?", (days_ago(9), h)
                    )
                    self.con.execute(
                        "INSERT INTO coverage VALUES(?, ?, 'other:regression', 'pass', '1.5', 'rx', ?)",
                        (page, h, days_ago(8 - i % 5)),
                    )

    def traced(self, fn, *args, **kwargs):
        self.con.close()
        self.con = core.connect()  # nothing cached
        seen, logs, real = [], [], core.git

        def counted(repo, *a, **k):
            logs.extend([repo] if a[:1] == ("log",) else [])
            return real(repo, *a, **k)

        self.con.set_trace_callback(seen.append)
        with mock.patch.object(core, "git", side_effect=counted):
            out = fn(self.con, *args, **kwargs)
        self.con.set_trace_callback(None)
        return out, [q for q in seen if not q.startswith("PRAGMA")], logs

    def test_gaps_reads_no_table_per_page_and_asks_git_once(self):
        self.build(12)
        out, queries, logs = self.traced(gaps.gaps)
        self.assertIn("/p1", out)
        self.assertEqual(len(logs), 1, logs)
        self.assertEqual([q for q in queries if any(x in q for x in self.PER_PAGE)], [])
        self.assertEqual(len([q for q in queries if "value LIKE 'module %at %'" in q]), 1)

    def test_blindspots_hotspots_and_history_read_each_table_once(self):
        self.build(12)
        for fn, args, most in (
            (gaps.blindspots, (), 10),
            (gaps.blindspots, ("/p1",), 10),
            (gaps.hotspots, (), 2),
            (gaps.history, (), 5),
            (gaps.history, ("/p1",), 1),
        ):
            out, queries, _ = self.traced(fn, *args)
            self.assertEqual([q for q in queries if any(x in q for x in self.PER_PAGE)], [], fn)
            self.assertLessEqual(len(queries), most, (fn, args, queries))
            self.assertNotIn("no ", out[:3], (fn, out))


class History(MemBase):
    """Bug build lifecycle, run counters, `qa-mem history` (build over build, a page's timeline) and `qa-mem hotspots`."""

    def go(self, build, ts, cases=(), bugs=(), route="/form", status="COMPLETED"):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{route}-{ts}",
                "mode": "ticket",
                "target": route,
                "build": build,
                "status": status,
                "summary": "s",
                "pages": [{"route": route}],
                "cases": list(cases),
                "bugs": list(bugs),
            },
            ts,
        )

    def test_a_bug_knows_its_builds_and_regressions_and_runs_their_counts(self):
        bug = {"route": "/form", "title": "t", "symptom": "s", "severity": "HIGH"}
        self.go(
            "1.0",
            "2026-01-01T00:00:00Z",
            [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "FAIL"}, {"id": "TC-3", "status": "BLOCKED"}],
            [bug],
        )
        h = core.bug_hash("/form", "s")
        with mock.patch.object(core, "now", return_value="2026-01-02T00:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [h, "FIXED"])
        self.go("1.1", "2026-01-03T00:00:00Z", bugs=[{**bug, "hash": h}])
        row = self.con.execute(
            "SELECT first_build, last_build, fixed_build, regressed_count, status FROM bugs"
        ).fetchone()
        self.assertEqual(tuple(row), ("1.0", "1.1", "1.0", 1, "REGRESSED"))
        counts = self.con.execute(
            "SELECT cases_pass, cases_fail, cases_blocked, bugs_found FROM runs WHERE build='1.0'"
        ).fetchone()
        self.assertEqual(tuple(counts), (1, 1, 1, 1))

    def test_a_regression_stays_on_the_build_it_happened_on(self):
        """Issue #214: history counted a regression on the bug's last build, and only while it was REGRESSED: seen
        again on 1.2 it moved there, and fixed again it was gone. It belongs to the build of the run that regressed it."""
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        h = core.bug_hash("/form", "s")
        regressed = lambda: {
            b["build"]: b["regressed"] for b in json.loads(gaps.history(self.con, as_json=True))["builds"]
        }
        self.go("1.0", "2026-01-01T00:00:00Z", bugs=[bug])
        with mock.patch.object(core, "now", return_value="2026-01-02T00:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [h, "FIXED"])
        self.go("1.1", "2026-01-03T00:00:00Z", bugs=[bug])
        self.assertEqual(regressed(), {"1.1": 1, "1.0": 0})
        self.go("1.2", "2026-01-04T00:00:00Z", bugs=[bug])
        self.assertEqual(regressed(), {"1.2": 0, "1.1": 1, "1.0": 0})
        with mock.patch.object(core, "now", return_value="2026-01-05T00:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [h, "FIXED"])
        self.go("1.3", "2026-01-06T00:00:00Z")
        self.assertEqual(regressed(), {"1.3": 0, "1.2": 0, "1.1": 1, "1.0": 0})
        self.assertIn("1 regressed", next(x for x in gaps.history(self.con).splitlines() if "build 1.1" in x))

    def test_history_by_build_and_by_page_and_hotspots(self):
        self.go(
            "1.0",
            "2026-01-01T00:00:00Z",
            [{"id": "TC-1", "status": "PASS"}],
            [{"route": "/form", "title": "a", "symptom": "a", "severity": "HIGH"}],
        )
        self.go(
            "1.1",
            "2026-01-05T00:00:00Z",
            [{"id": "TC-1", "status": "FAIL"}],
            [{"route": "/form", "title": "b", "symptom": "b", "severity": "LOW"}],
        )
        self.go("1.1", "2026-01-05T01:00:00Z", route="/list")
        out = gaps.history(self.con)
        lines = [x for x in out.splitlines() if x.startswith("- build")]
        self.assertTrue(
            lines[0].startswith("- build 1.1: 2 runs on 2 pages; cases 0 pass / 1 fail / 0 blocked; 1 new bug"), out
        )
        self.assertTrue(lines[1].startswith("- build 1.0: 1 run on 1 page"), out)
        page = gaps.history(self.con, "/form")
        self.assertLess(page.index("build 1.1"), page.index("build 1.0"))  # newest first
        self.assertEqual(json.loads(qa_mem("history", "--json")[1])["builds"][0]["build"], "1.1")
        hot = gaps.hotspots(self.con)
        self.assertTrue(hot.splitlines()[1].startswith("- /form: 4"), hot)  # HIGH 3 + LOW 1
        self.assertEqual(json.loads(qa_mem("hotspots", "--json")[1])[0]["page"], "/form")


class ObservedEndpoints(MemBase):
    """The calls a run's browser really made (requests-<slug>.log), kept as shapes, against the endpoints the code maps."""

    def setUp(self):
        super().setUp()
        self.config(allowedHosts=["localhost"])
        self.n = 0

    def calls(self, page, *values):
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (page,))
            for v in values:
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, "api", v, v, f"a{page}.js:1", "/repo", "frontend", core.now(), f"a{page}.js"),
                )

    def explore(self, lines, target="/map", build="1.0", ts=None, bodies=None, **extra):
        """A run of `target` whose browser made these requests ("GET /api/x => [200]" lines), ingested as the hook does;
        `bodies`: its bodies file (what `qa-mem body-check` wrote)."""
        self.n += 1
        r = Path(self.tmp.name) / "proj/qa-out" / f"r{self.n}"
        run_folder.data(r).mkdir(parents=True)
        if bodies is not None:
            run_folder.browser_file(r, "x", "bodies").write_text(json.dumps(bodies))
        run_folder.plan(r).write_text(json.dumps({"kind": "explore", "title": target, "tickets": [], "cases": []}))
        run_folder.browser_file(r, "x", "requests").write_text(
            "".join(
                f"{i}. [{line.split()[0]}] http://localhost:8765{line.split()[1]} => {line.split('=> ')[1]} OK\n"
                for i, line in enumerate(lines, 1)
            )
        )
        f = run_folder.run_file(r, "x")
        f.write_text(
            json.dumps(
                {**run(build=build), "run_id": f"r{self.n}", "target": target, "pages": [{"route": target}], **extra}
            )
        )
        t = ts or time.time() - 1000 + self.n
        os.utime(f, (t, t))
        ingest.ingest_pending(r.parent)
        return r

    def seen(self, route="/map"):
        return [
            tuple(x)
            for x in self.con.execute(
                "SELECT method, path, status_class, build FROM observed_endpoints WHERE route=? "
                "ORDER BY method, path, status_class",
                (route,),
            )
        ]

    def test_a_run_keeps_the_shape_and_status_class_of_each_call_never_the_query(self):
        self.explore(
            [
                "GET /api/incidents.json?token=abc123secretvalue&page=2 => [200]",
                "GET /api/zones/4521 => [404]",
                "POST /api/zones => [500]",
                "GET /api/units => [FAILED]",
                "GET /api/zones/4522 => [404]",
                "GET /api/other => [302]",
            ]
        )
        self.assertEqual(
            self.seen(),
            [
                ("GET", "/api/incidents.json", "2xx", "1.0"),
                ("GET", "/api/other", "3xx", "1.0"),
                ("GET", "/api/units", "failed", "1.0"),
                ("GET", "/api/zones/:id", "4xx", "1.0"),
                ("POST", "/api/zones", "5xx", "1.0"),
            ],
        )
        dump = json.dumps([tuple(x) for x in self.con.execute("SELECT * FROM observed_endpoints")])
        self.assertNotIn("abc123secretvalue", dump)
        self.assertNotIn("page=2", dump)

    def test_only_the_apps_own_hosts_and_no_static_files_are_kept(self):
        d = self.explore(["GET /api/x => [200]"])
        run_folder.browser_file(d, "x", "requests").write_text(
            "1. [GET] http://localhost:8765/api/mine => [200] OK\n2. [GET] https://cdn.example.net/api/theirs => [200] OK\n"
            "3. [GET] http://localhost:8765/static/app.js => [200] OK\n4. [GET] http://localhost:8765/logo.png => [200] OK\n"
        )
        os.utime(run_folder.run_file(d, "x"), (time.time(), time.time() + 1))
        run_folder.run_file(d, "x").with_suffix(".json.ingested").unlink()
        ingest.ingest_pending(d.parent)
        self.assertEqual(
            {x[1] for x in self.seen()}, {"/api/x", "/api/mine"}
        )  # /api/x: the first ingest of this folder

    def test_a_run_without_a_request_log_or_a_crawl_adds_nothing_and_never_fails(self):
        d = self.explore(["GET /api/x => [200]"], target="/a")
        run_folder.browser_file(d, "x", "requests").unlink()
        self.assertEqual(self.seen("/a"), [("GET", "/api/x", "2xx", "1.0")])  # the first run's rows stay
        self.explore(
            ["GET /api/crawl => [200]"], target="/c", mode="map"
        )  # the read-only crawl: one log for many pages
        self.assertEqual(self.seen("/c"), [])

    def test_a_graphql_call_is_kept_with_its_operation_too(self):
        """A GraphQL app's calls are all `POST /graphql`: the operation body-check read (the bodies file's `ops`) names
        each one, so a code map that names its operations (`POST /graphql#SaveNote`) sees which ones a run made."""
        self.calls("/map", "POST /graphql#SaveNote", "POST /graphql#DeleteNote", "POST /api/graphql")
        self.explore(
            ["POST /graphql => [200]", "POST /graphql => [200]", "GET /api/x => [200]"],
            bodies={"ops": {"1": "SaveNote", "3": "Nope"}, "2": []},
        )  # 3: not a GraphQL call, whatever the file says
        self.assertEqual(
            self.seen(),
            [
                ("GET", "/api/x", "2xx", "1.0"),
                ("POST", "/graphql", "2xx", "1.0"),
                ("POST", "/graphql#savenote", "2xx", "1.0"),
            ],
        )
        line = next(x for x in cards.card(self.con, "/map").splitlines() if x.startswith("UNEXERCISED"))
        self.assertIn("POST /graphql#deletenote", line)
        self.assertNotIn("savenote", line)
        self.assertNotIn("POST /api/graphql", line)  # the bare call was made

    def test_a_rewritten_run_does_not_duplicate_and_each_build_has_its_own_rows(self):
        self.explore(["GET /api/x => [200]"])
        self.explore(["GET /api/x => [200]"])
        self.explore(["GET /api/x => [200]"], build="2.0")
        self.assertEqual(self.seen(), [("GET", "/api/x", "2xx", "1.0"), ("GET", "/api/x", "2xx", "2.0")])

    def test_a_page_keeps_its_100_freshest_rows(self):
        self.explore([f"GET /api/r{i} => [200]" for i in range(130)])
        self.assertEqual(len(self.seen()), 100)

    def test_gaps_and_the_card_name_mapped_endpoints_the_run_never_made(self):
        self.calls(
            "/map",
            "GET /api/incidents.json",
            "GET /api/closures.json",
            "DELETE /api/zones/{id}",
            "POST /api/zones",
            "GET /api/a",
            "GET /api/b",
            "GET /api/c",
        )
        self.explore(["GET /api/incidents.json => [200]", "POST /api/zones => [200]"])
        card = cards.card(self.con, "/map")
        line = next(x for x in card.splitlines() if x.startswith("UNEXERCISED ENDPOINTS"))
        self.assertIn("not yet observed on build 1.0", line)
        self.assertIn("DELETE /api/zones/:id", line)  # writes first
        self.assertNotIn("incidents", line)  # seen, though the code writes it .json-less
        self.assertEqual(line.split("oracle): ")[1].count(";"), 3)  # at most 4 named
        self.assertIn("(+1 more)", line)
        listing = next(p for p in json.loads(gaps.gaps(self.con, as_json=True))["pages"] if p["route"] == "/map")
        self.assertEqual(len(listing["unexercised_apis"]), 5)
        self.assertEqual(listing["unexercised_apis"][0], "DELETE /api/zones/:id")
        self.assertIn("5 unexercised endpoints", gaps.gaps(self.con))
        self.assertIn("5 unexercised endpoints", listing["risk_reasons"])

    def test_nothing_is_flagged_for_a_page_with_no_observations_on_this_build_or_after_the_call_is_made(self):
        self.calls("/map", "GET /api/closures.json")
        self.assertNotIn(
            "UNEXERCISED", cards.card(self.con, "/map")
        )  # never explored with a request log: unknown, not a gap
        self.explore(["GET /api/other => [200]"])
        self.assertIn("UNEXERCISED ENDPOINTS", cards.card(self.con, "/map"))
        self.explore(["GET /api/closures.json => [200]"])
        self.assertNotIn("UNEXERCISED", cards.card(self.con, "/map"))
        self.explore(["GET /api/other => [200]"], build="2.0")  # a new build: the call is due again
        self.assertIn("GET /api/closures", cards.card(self.con, "/map"))

    def test_a_method_the_code_does_not_show_matches_any_observed_method(self):
        self.calls("/map", "api.get('zones')", "fetch(`${BASE}/units/${id}`)")
        self.explore(["GET /api/zones => [200]"])
        line = next(x for x in cards.card(self.con, "/map").splitlines() if x.startswith("UNEXERCISED"))
        self.assertNotIn("zones", line)
        self.assertIn("units", line)

    def test_unexercised_apis_order_pages_inside_their_tier_never_across_tiers(self):
        for r, n in (("/a", 2), ("/b", 4)):
            self.calls(r, *[f"GET /api/{r[1]}{i}" for i in range(n)])
        self.explore(["GET /api/other => [200]"], target="/a")
        self.explore(["GET /api/other => [200]"], target="/b")
        order = lambda: [p["route"] for p in json.loads(gaps.gaps(self.con, as_json=True))["pages"]]
        self.assertEqual(order(), ["/b", "/a"])  # the same tier: more unexercised calls first
        with self.con:
            self.con.execute(
                "INSERT INTO bugs(hash,page,title,status,severity,first_seen,last_seen,symptom) "
                "VALUES('h','/a','t','REGRESSED','HIGH','x','x','s')"
            )
        self.assertEqual(order(), ["/a", "/b"])  # a regressed bug is a higher tier, whatever /b leaves untried

    def test_an_old_database_gains_the_table_and_forgetting_a_page_clears_it(self):
        self.con.execute("DROP TABLE observed_endpoints")
        self.con.commit()
        con = core.connect()  # as a 0.4 DB of before this table: created on connect
        self.assertEqual(con.execute("SELECT count(*) FROM observed_endpoints").fetchone()[0], 0)
        con.close()
        self.explore(["GET /api/x => [200]"])
        memory.forget_page(self.con, "/map", force=True)
        self.assertEqual(self.seen(), [])


class BlindSpots(ObservedEndpoints):
    """What the runs keep leaving unchecked: the not_tested ledger and `qa-mem blindspots`."""

    def defer(self, *items, target="/map", status="COMPLETED", **extra):
        return self.explore(["GET /api/x => [200]"], target=target, not_tested=list(items), status=status, **extra)

    def rows(self, page="/map"):
        return [
            tuple(x)
            for x in self.con.execute(
                "SELECT category, text, seen_runs, resolved FROM blind_spots WHERE page=? ORDER BY category, text",
                (page,),
            )
        ]

    def test_a_deferral_repeated_by_later_runs_is_counted_once_per_run(self):
        item = {"category": "needs_setup", "text": "error-handling needs --faults"}
        d = self.defer(item, "no second account")
        self.assertEqual(
            self.rows(), [("needs_setup", "error-handling needs --faults", 1, 0), ("other", "no second account", 1, 0)]
        )
        run_folder.run_file(d, "x").with_suffix(".json.ingested").unlink()
        ingest.ingest_pending(d.parent)  # the same run again: not a second sighting
        self.assertEqual(self.rows()[0][2], 1)
        self.defer({**item, "text": "Error-handling  needs --faults"})  # a later run, the same words
        self.assertEqual(self.rows()[0], ("needs_setup", "error-handling needs --faults", 2, 0))

    def test_a_deferral_a_completed_later_run_no_longer_makes_is_resolved_and_comes_back_unresolved(self):
        self.defer({"category": "not_reached", "text": "the export dialog"})
        self.defer({"category": "needs_setup", "text": "admin role"})
        self.assertEqual(
            self.rows(), [("needs_setup", "admin role", 1, 0), ("not_reached", "the export dialog", 1, 1)]
        )  # gone
        self.defer({"category": "not_reached", "text": "the export dialog"})
        self.assertEqual(self.rows(), [("needs_setup", "admin role", 1, 1), ("not_reached", "the export dialog", 2, 0)])
        self.defer(status="INCOMPLETE")  # an unfinished run proves nothing
        self.assertEqual([r[3] for r in self.rows()], [1, 0])

    def test_a_crawl_and_a_blocked_run_leave_the_ledger_alone_and_it_is_capped_per_page(self):
        self.defer("x", mode="map")
        self.defer("y", status="BLOCKED")
        self.assertEqual(self.rows(), [])
        self.defer(*[f"item {i}" for i in range(60)])
        self.assertEqual(len(self.rows()), 50)

    def test_blindspots_lists_the_four_kinds_for_a_page_and_as_json(self):
        self.calls("/map", "GET /api/closures.json", "POST /api/zones")
        with self.con:
            self.con.execute(
                "INSERT INTO page_states(page,state_key,kind,trigger,status,build,ts) VALUES('/map','tab: Layers','tab','t','unvisited','1.0','x')"
            )
        faults = {"category": "needs_setup", "text": "error-handling needs --faults"}
        self.explore(
            [
                "POST /api/zones => [200]",
                "POST /api/zones => [200]",
                "PUT /api/units => [200]",
                "PUT /api/units => [422]",
            ],
            not_tested=[faults, {"category": "safety", "text": "bulk delete"}],
        )
        self.defer(faults)
        out = gaps.blindspots(self.con, "/map")
        self.assertIn("/map", out)
        self.assertIn("GET /api/closures", out)  # mapped, never observed
        self.assertIn(
            "POST /api/zones", out.split("write")[1]
        )  # only ever 2xx: its server-side validation was never provoked
        self.assertNotIn("PUT /api/units", out.split("write")[1])  # saw a 422
        self.assertIn("tab: Layers", out)
        self.assertIn("error-handling needs --faults (2 runs)", out)
        self.assertNotIn("bulk delete", out)  # told once only: not recurring
        page = json.loads(gaps.blindspots(self.con, "/map", as_json=True))["pages"][0]
        self.assertEqual(page["route"], "/map")
        self.assertEqual(page["unexercised_apis"], ["GET /api/closures"])
        self.assertEqual(page["untested_write_errors"], ["POST /api/zones"])
        self.assertEqual(page["unvisited_states"], ["tab: Layers"])
        self.assertEqual(
            [(x["category"], x["text"], x["runs"]) for x in page["not_tested"]],
            [("needs_setup", "error-handling needs --faults", 2)],
        )

    def test_blindspots_across_the_app_name_the_blockers_that_hit_several_pages(self):
        faults = {"category": "needs_setup", "text": "error-handling needs --faults"}
        for page in ("/a", "/b", "/c"):
            self.defer(faults, target=page)
        self.defer(faults, {"category": "needs_setup", "text": "another"}, target="/a")
        data = json.loads(gaps.blindspots(self.con, as_json=True))
        self.assertEqual(
            data["systemic"], [{"category": "needs_setup", "text": "error-handling needs --faults", "pages": 3}]
        )
        self.assertIn("error-handling needs --faults (3 pages)", gaps.blindspots(self.con))
        self.assertEqual(gaps.blindspots(self.con, "/nope"), "no blind spots recorded for /nope")

    def test_nothing_recorded_says_so_and_an_old_database_gains_the_table(self):
        self.assertEqual(gaps.blindspots(self.con), "no blind spots recorded yet")
        self.con.execute("DROP TABLE blind_spots")
        self.con.commit()
        con = core.connect()
        self.assertEqual(con.execute("SELECT count(*) FROM blind_spots").fetchone()[0], 0)
        con.close()

    def test_forgetting_a_page_clears_its_ledger(self):
        self.defer("x")
        memory.forget_page(self.con, "/map", force=True)
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()


class RouteRisk(MemBase):
    """prep's `context.route_risk`: per candidate route, what memory says makes it risky, compact (empty keys left
    out, routes with nothing left out), never the browser's console signals."""

    def test_a_routes_bug_history_rules_states_and_deferrals_in_one_compact_entry(self):
        with self.con:
            for kind, label, value, page in (
                ("rule", "end date", "after start", "/zones"),
                ("api", "save", "POST /api/zones", "/zones"),
                ("rule", "POST /api/zones end", "must follow start", "*"),
            ):
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, kind, label, value, "src/Z.jsx:1", "/repo", "frontend" if page != "*" else "backend",
                     core.now(), "src/Z.jsx"),
                )  # fmt: skip
        ingest.ingest(
            self.con,
            {
                "run_id": "r1",
                "build": "2.0",
                "target": "/zones",
                "pages": [{"route": "/zones", "states": [{"key": "tab: History", "status": "seen"}],
                           "not_tested": []}],
                "bugs": [
                    {"route": "/zones", "title": "End date lost", "symptom": "lost", "severity": "HIGH"},
                    {"route": "/zones", "title": "Old crash", "symptom": "crash", "severity": "LOW"},
                ],
            },
            "2026-01-05T00:00:00Z",
        )  # fmt: skip
        with self.con:
            self.con.execute("UPDATE bugs SET status='FIXED' WHERE title='Old crash'")
            self.con.execute(
                "INSERT INTO blind_spots VALUES('/zones', 'role', 'viewer role', '2.0', 't', 't', 2, 'r2', 0)"
            )
            self.con.execute("INSERT INTO pages(route) VALUES('/quiet')")
            self.con.execute(
                "INSERT INTO signals(page, kind, sig_key, sample, seen_runs) "
                "VALUES('/zones', 'console', 'k', 'TypeError: x is undefined', 3)"
            )
        risk = gaps.route_risk(self.con, ["/zones", "/quiet", "/nowhere"])
        self.assertEqual([r["route"] for r in risk], ["/zones"])  # nothing to say of /quiet: left out
        z = risk[0]
        self.assertGreaterEqual(z["hotspot"], 4)
        self.assertEqual(z["open_bugs"], 1)
        self.assertEqual(z["unrechecked_fixed"], 1)
        self.assertIn("end date", z["untested_rules"])
        self.assertIn("[server] POST /api/zones end", z["untested_rules"])
        self.assertIn("tab: History", z["unvisited_states"])
        self.assertEqual(z["not_tested"], ["role: viewer role (2 runs)"])
        self.assertNotIn("TypeError", json.dumps(risk))  # console noise never reaches a plan
        self.assertTrue(all(v not in ([], {}, "", 0, False, None) for v in z.values()), z)
