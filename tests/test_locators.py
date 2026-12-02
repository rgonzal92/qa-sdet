"""`qa-mem locators`: the page's code-map locators, confirmed or not, and the module routes dispatch opens at the
shell route that shows them."""

import json
import re
import unittest

from support import Base, MemBase, cli

from qa_sdet import cards, core, ingest

CFG = dict(
    app="x",
    browser="chrome",
    qaBaseUrl="https://qa.example.com/app",
    allowedHosts=["qa.example.com"],
    ssoHost="login.microsoftonline.com",
    buildSource={"type": "selector", "value": "footer .version"},
)
BASE = CFG["qaBaseUrl"]

PLAN = {"kind": "explore", "title": "/zones", "tickets": [], "cases": [], "questions": []}
ROWS = [
    ("/zones", "route", "Zones", "", "src/zones/Zones.tsx:1"),
    ("/zones", "locator", "Add zone", "getByRole('button', { name: 'Add zone' })", "src/zones/Zones.tsx:8"),
    ("/zones", "locator", "Msg", "#msg", "src/zones/Zones.tsx:30"),
    ("/zones", "locator", "Hi", "getByTestId('hi').first()", "src/zones/Zones.tsx:31"),  # a form code can't check
    ("/zones", "locator", "Save", "this.page.getByTestId('save')", "src/zones/ZoneDialog.tsx:12"),
    ("/zones", "locator", "Speed", "getByLabel('Speed limit')", "src/zones/ZoneDialog.tsx:20"),
]


class Locators(Base):
    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.run_dir = self.rundir("2026-11-28-zones", plan=PLAN)
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(pg, kind, label, value, file, "/repo", "frontend", "t", file.split(":")[0]) for pg, kind, label, value, file in ROWS],
            )  # fmt: skip
        con.close()

    def test_a_shell_page_and_its_module_page_count_their_confirmations_together(self):
        """Found live: a shell route and the module page it mounts map the same locators, but each counted only what
        was confirmed under its own route, so the module page looked like the page with the most left to confirm."""
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                ("/shell/zones", "route", "Zones", "module zones at /zones", "menu.json:3", "/repo", "frontend", "t", "menu.json"),
            )  # fmt: skip
        page = {"route": "/shell/zones", "locators": [{"name": "Msg", "locator": "#msg"}]}
        ingest.ingest(con, {"run_id": "r1", "build": "1.43.0", "pages": [page]})
        con.close()
        for route in ("/zones", "/shell/zones"):
            self.assertIn("LOCATORS", cli("locators", route)[1], route)
            self.assertIn(": 1 of 5 mapped locators confirmed", cli("locators", route)[1], route)
        self.assertIn("\nOPENED AS: /shell/zones (the module page is shown there)\n", cli("locators", "/zones")[1])
        self.assertNotIn("OPENED AS", cli("locators", "/shell/zones")[1])

    def test_a_module_route_the_menu_does_not_name_is_opened_at_its_area_in_the_shell(self):
        """Found live: the module router mounts an area at /admin/x-admin/..., the shell serves it at /admin/x/...,
        and a module route no menu item names answered 404 when opened as it is. The menu's own bindings show the
        swap: each item's module path and shell path share their end and differ in the area before it."""
        from qa_sdet import codemap, gaps

        rows = [
            ("/admin/x/zones", "route", "Zones", "module z at /admin/x-admin/zones"),
            ("/admin/x/alarms", "route", "Alarms", "module a at /admin/x-admin/alarms"),
            ("/d/c", "route", "C", "module c at /a-b/c"),
            ("/admin/x-admin/zones", "route", "Zones module", ""),  # the module router's own route of a menu item
            ("/admin/x-admin/zones/import", "route", "Import", ""),  # one no menu item names
            ("/admin/x-admin/zones/import", "locator", "Upload", "getByTestId('upload')"),
            ("/a-b/c/history", "route", "History", ""),
            ("/home", "route", "Home", "module h at /m/home"),  # /m is served at the root here ...
            ("/reports/daily", "route", "Daily", "module d at /m/daily"),  # ... and under /reports here: no swap
            ("/m/other", "route", "Other", ""),
        ]
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/r.tsx:1", "/repo", "frontend", "t", "src/r.tsx") for r in rows],
            )
        self.assertEqual(codemap.shell_alias(con, "/admin/x-admin/zones/import"), ["/admin/x/zones/import"])
        self.assertEqual(codemap.shell_alias(con, "/a-b/c/history"), ["/d/c/history"])
        self.assertEqual(codemap.shell_alias(con, "/m/other"), [])  # two swaps for one area: none is guessed
        self.assertIn("Upload", {x["label"] for x in codemap.codemap_rows(con, "/admin/x/zones/import")})
        ingest.ingest(con, {"run_id": "r1", "build": "1.43.0", "pages": [{"route": "/a-b/c/history"}]})
        self.assertIn("/a-b/c/history", gaps.gaps(con))  # its shell route is no page yet: it stays listed
        con.close()
        code, out, err = cli(
            "dispatch", str(self.run_dir), "--route", "/admin/x-admin/zones/import", "--mode", "explore"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["target"], f"{BASE}/admin/x/zones/import")

    def test_a_menu_item_at_an_area_root_gives_the_swap_to_the_pages_under_it(self):
        """Found live: the menu binds only area roots (/admin/x -> /admin/x-admin), which share no end, and the pages
        under them have locator rows but no route row: none got a shell path, and the crawl opened them as they are
        (a 'Page not found' page)."""
        from qa_sdet import codemap

        rows = [
            ("/admin/x", "route", "Admin", "module ax at /admin/x-admin"),
            ("/admin/x-admin/reports", "locator", "Run", "getByTestId('run')"),  # no route row of its own
            ("/modules/a.html", "locator", "A", "getByTestId('a')"),  # a page no binding's area holds
        ]
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/r.tsx:1", "/repo", "frontend", "t", "src/r.tsx") for r in rows],
            )
        self.assertEqual(codemap.shell_alias(con, "/admin/x-admin/reports"), ["/admin/x/reports"])
        self.assertEqual(codemap.shell_alias(con, "/admin/x-admin"), ["/admin/x"])  # the binding itself
        self.assertEqual(codemap.shell_alias(con, "/modules/a.html"), [])
        con.close()

    def test_locators_with_no_route_gives_every_pages_totals(self):
        """Found live: to count what was confirmed the coordinator read the memory DB with sqlite3, which the guard
        held back, and totals could not be compared between rounds."""
        con = core.connect()
        place = "locator('iframe:visible').nth(0).contentFrame()."
        page = {"route": "/zones", "locators": [{"name": "Msg", "locator": f"{place}locator('#msg')"}]}
        ingest.ingest(con, {"run_id": "r1", "build": "1.43.0", "pages": [page]})
        con.close()
        out = cli("locators")[1]
        self.assertIn("LOCATORS on build 1.43.0: 1 of 5 mapped locators confirmed on 1 page", out)
        self.assertIn("\n/zones: 1 of 5 confirmed, 1 saved by its frame's place\n", out + "\n")
        self.assertIn("VERIFIED IN MEMORY: 1 locator on 1 page", out)

    def test_locators_lists_what_is_confirmed_and_what_is_not(self):
        code, out, _ = cli("locators", "/zones")
        self.assertEqual(code, 0)
        self.assertIn("LOCATORS /zones: 0 of 5 mapped locators confirmed on this build", out)
        con = core.connect()  # what a crawl of an older version confirmed: its map run still loads
        found = [
            {"name": "Add zone", "locator": "getByRole('button', { name: 'Add zone' })"},
            {"name": "Msg", "locator": "#msg"},
        ]
        ingest.ingest(
            con,
            {"run_id": "map-1", "mode": "map", "build": "1.43.0", "pages": [{"route": "/zones", "locators": found}]},
        )
        con.close()
        out = cli("locators", "/zones")[1]
        self.assertIn("LOCATORS /zones: 2 of 5 mapped locators confirmed on build 1.43.0", out)
        self.assertIn("NOT CONFIRMED (3):\n", out)
        self.assertIn("- Save = this.page.getByTestId('save')  (src/zones/ZoneDialog.tsx:12)\n", out)
        self.assertIn("- Hi = getByTestId('hi').first()  (src/zones/Zones.tsx:31)\n", out)
        self.assertIn("CONFIRMED (2): Add zone; Msg", out)
        self.assertIn("no code-map locators for '/nope'", cli("locators", "/nope")[1])


class LocatorCap(Base):
    def test_two_hundred_confirmed_locators_on_one_page_survive_ingest(self):
        con = core.connect()
        locs = [{"name": f"L{n}", "locator": f"getByTestId('l{n}')"} for n in range(200)]
        ingest.ingest(
            con,
            {
                "run_id": "map-1",
                "mode": "map",
                "target": BASE,
                "build": "1.0",
                "status": "COMPLETED",
                "summary": "s",
                "pages": [{"route": "/zones", "locators": locs}],
            },
        )
        self.assertEqual(con.execute("SELECT count(*) FROM locators WHERE page='/zones'").fetchone()[0], 200)
        con.close()


class Totals(MemBase):
    """`qa-mem locators` with no route: the same counts as each page's own, read in a few queries for any page count."""

    def setUp(self):
        super().setUp()
        rows = []
        for i in range(20):
            rows += [(f"/p{i}", "locator", f"L{k}", f"getByTestId('p{i}-{k}')", f"src/P{i}.tsx") for k in range(3)]
        rows += [(f"/s/p{i}", "route", "Shell", f"module m{i} at /p{i}", "menu.json") for i in range(5)]
        rows += [("/s/p1", "locator", "Own", "getByTestId('own')", "menu.tsx")]  # a shell route's own row too
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r[:4], r[4] + ":1", "/repo", "frontend", "t", r[4]) for r in rows],
            )
        framed = "locator('iframe:visible').nth(0).contentFrame()."
        for i in range(0, 20, 2):
            locs = [{"name": "L0", "locator": f"getByTestId('p{i}-0')"}]
            locs += [{"name": "L1", "locator": f"{framed}getByTestId('p{i}-1')"}] if i % 4 == 0 else []
            route = f"/s/p{i}" if i < 5 else f"/p{i}"
            build = "unknown" if i % 6 == 0 else "2.0"
            ingest.ingest(self.con, {"run_id": f"r{i}", "build": build, "pages": [{"route": route, "locators": locs}]})

    def test_every_pages_totals_match_its_own_count_in_a_few_queries(self):
        self.con.close()
        self.con = core.connect()  # nothing cached yet
        seen = []
        self.con.set_trace_callback(seen.append)
        out = cards.locators(self.con, "")
        self.con.set_trace_callback(None)
        self.assertLessEqual(len([q for q in seen if not q.startswith("PRAGMA")]), 10)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2 + 20)  # header, one line per page (a module page under its shell), verified
        for line in lines[1:-1]:
            route, done, n = re.match(r"(\S+): (\d+) of (\d+) confirmed", line).groups()
            own = cards.locators(self.con, route).splitlines()[0]
            self.assertIn(f": {done} of {n} mapped locators confirmed", own, route)
            placed = sum(core.by_place(v) for v in cards.confirmed_locators(self.con, route)[0].values())
            self.assertEqual(f"{placed} saved by" in line, placed > 0, line)
        self.assertTrue(any("saved by its frame's place" in x for x in lines), out)


class TotalsOfSharedModules(MemBase):
    def test_every_shell_route_of_a_module_is_listed_and_the_header_names_no_one_pages_build(self):
        """Found by audit: a module two shell routes mount was listed under one of them, and with no deployed build
        the header named whichever page's build the loop read last."""
        rows = [
            ("/s1", "route", "One", "module m1 at /mod"),
            ("/s2", "route", "Two", "module m2 at /mod"),
            ("/mod", "locator", "Save", "getByTestId('save')"),
            ("/z", "locator", "Add", "getByTestId('add')"),
        ]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,'f:1','/repo','frontend','t','f')",
                rows,
            )
            self.con.executemany(
                "INSERT INTO pages(route, build) VALUES(?, ?)", [("/s1", "1.0"), ("/s2", "1.0"), ("/z", "2.0")]
            )
        self.assertIsNone(core.meta(self.con, "build"))
        lines = cards.locators(self.con, "").splitlines()
        self.assertEqual(lines[0], "LOCATORS on this build: 0 of 3 mapped locators confirmed on 3 pages")
        self.assertEqual(lines[1:4], ["/s1: 0 of 1 confirmed", "/s2: 0 of 1 confirmed", "/z: 0 of 1 confirmed"])
        with self.con:
            self.con.execute("UPDATE pages SET build='1.0' WHERE route='/z'")
        self.assertTrue(cards.locators(self.con, "").startswith("LOCATORS on build 1.0:"))  # every page's build


if __name__ == "__main__":
    unittest.main()
