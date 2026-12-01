"""`qa-mem locators`: the page's code-map locators, confirmed or not, and the module routes the crawl and dispatch
open at the shell route that shows them."""

import json
import unittest

from test_crawl import BASE, CFG, page

from support import Base, cli

from qa_sdet import core, ingest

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
        self.pages = {BASE: page(), f"{BASE}/zones": page(found=["getByRole('button', { name: 'Add zone' })", "#msg"])}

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
        from qa_sdet import codemap, crawl, gaps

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
        plan, skipped = crawl._crawl_plan(con, (), BASE)
        mine = [p for p in plan if p[0] != "/zones"]  # the setup's own page
        self.assertEqual([p[0] for p in mine], ["/admin/x/zones/import"])
        self.assertEqual(mine[0][3], {0})  # the module's locator: only its frame confirms it
        opened = [x.split(":")[0] for x in skipped]
        self.assertFalse([x for x in opened if x.startswith(("/admin/x-admin", "/a-b"))], skipped)  # never opened as is
        self.assertEqual(
            [p[0] for p in crawl._crawl_plan(con, ("/admin/x-admin/zones/import",), BASE)[0]], ["/admin/x/zones/import"]
        )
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
        from qa_sdet import codemap, crawl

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
        given = crawl._crawl_plan(con, ("/admin/x-admin/reports",), BASE)[0]
        self.assertEqual([(p[0], p[3]) for p in given], [("/admin/x/reports", {0})])  # its frame confirms it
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
        self.assertIn("\n/zones: 1 of 5 confirmed, 1 the tool can't check, 1 saved by its frame's place\n", out + "\n")
        self.assertIn("VERIFIED IN MEMORY: 1 locator on 1 page", out)

    def test_locators_lists_what_is_confirmed_and_what_is_not(self):
        code, out, _ = cli("locators", "/zones")
        self.assertEqual(code, 0)
        self.assertIn("LOCATORS /zones: 0 of 5 mapped locators confirmed on this build", out)
        con = core.connect()  # what a crawl of the page confirmed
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
        self.assertIn("- Hi = getByTestId('hi').first()  (src/zones/Zones.tsx:31; a form the tool can't check)\n", out)
        self.assertIn("CONFIRMED (2): Add zone; Msg", out)
        self.assertIn("no code-map locators for '/nope'", cli("locators", "/nope")[1])


if __name__ == "__main__":
    unittest.main()
