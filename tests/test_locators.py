"""`qa-mem locators`: the page's code-map locators, confirmed or not, and the module routes dispatch opens at the
shell route that shows them."""

import json
import re
import unittest

from support import Base, MemBase, cli

from qa_sdet import cards, codemap, core, ingest, locators, run_folder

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
        out = locators.listing(self.con, "")
        self.con.set_trace_callback(None)
        self.assertLessEqual(len([q for q in seen if not q.startswith("PRAGMA")]), 10)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2 + 20)  # header, one line per page (a module page under its shell), verified
        for line in lines[1:-1]:
            route, done, n = re.match(r"(\S+): (\d+) of (\d+) confirmed", line).groups()
            own = locators.listing(self.con, route).splitlines()[0]
            self.assertIn(f": {done} of {n} mapped locators confirmed", own, route)
            placed = sum(locators.by_place(v) for v in locators.confirmed_locators(self.con, route)[0].values())
            self.assertEqual(f"{placed} saved by" in line, placed > 0, line)
        self.assertTrue(any("saved by its frame's place" in x for x in lines), out)

    def test_a_locator_the_apps_tests_map_again_counts_once_under_the_apps_name(self):
        """Found live: a test page object (`page.getByTestId(…)`) named the app's own locator a second time, so it
        counted and listed twice, under two names."""
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "/p3",
                    "locator",
                    "AaPageObject",
                    'page.getByTestId("p3-0")',
                    "e2e/P3.ts:1",
                    "/e2e",
                    "tests",
                    "t",
                    "x",
                ),
            )
        own = locators.listing(self.con, "/p3")
        self.assertIn("0 of 3 mapped locators confirmed", own)
        self.assertNotIn("AaPageObject", own)  # the app's name, L0, stays
        self.assertIn("/p3: 0 of 3 confirmed", locators.listing(self.con, ""))
        block = "\n".join(codemap.codemap_block(self.con, "/p3", lambda v: False, key=locators.bare_locator))
        self.assertEqual(block.count("p3-0"), 1, block)
        self.assertIn("L0=getByTestId('p3-0')", block)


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
        lines = locators.listing(self.con, "").splitlines()
        self.assertEqual(lines[0], "LOCATORS on this build: 0 of 3 mapped locators confirmed on 3 pages")
        self.assertEqual(lines[1:4], ["/s1: 0 of 1 confirmed", "/s2: 0 of 1 confirmed", "/z: 0 of 1 confirmed"])
        with self.con:
            self.con.execute("UPDATE pages SET build='1.0' WHERE route='/z'")
        self.assertTrue(locators.listing(self.con, "").startswith("LOCATORS on build 1.0:"))  # every page's build


if __name__ == "__main__":
    unittest.main()


def _code(con, page, *pairs):
    with con:
        for label, value in pairs:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (page, "locator", label, value, "src/F.jsx:1", "/repo", "frontend", core.now(), "src/F.jsx"),
            )


def _save(con, ts, route, *pairs, build="1.0"):
    page = {"route": route, "locators": [{"name": n, "locator": v} for n, v in pairs]}
    ingest.ingest(con, {"run_id": ts, "build": build, "pages": [page]}, ts)


class MisplacedLocators(MemBase):
    """Found live: earlier versions saved a clicked-to page's controls on the page the run started on, and the card kept
    listing them (with another module's frame) after 0.99.2 stopped new ones."""

    def test_the_card_leaves_out_another_pages_locators(self):
        frame, other = "locator('#app').contentFrame().", "locator('#reports').contentFrame()."
        _code(self.con, "/zones", ("Save", "getByTestId('save')"), ("Shared", "getByTestId('shared')"))
        _code(self.con, "/rules", ("Rule name", "getByTestId('rule-name')"), ("Shared", "getByTestId('shared')"))
        page = {
            "route": "/zones",
            "locators": [
                {"name": "Save", "locator": f"{frame}getByTestId('save')"},
                {"name": "Rule name", "locator": f"{other}getByTestId('rule-name')"},  # /rules' own, in its frame
                {"name": "Shared", "locator": f"{frame}getByTestId('shared')"},  # on both pages: stays
                {"name": "Unmapped", "locator": f"{frame}getByTestId('unmapped')"},  # no evidence: stays
            ],
        }
        ingest.ingest(self.con, {"run_id": "r1", "build": "1.0", "pages": [page]}, "2026-01-01T00:00:00Z")
        with self.con:  # run-cases found it outside every frame (only its sidecar says so): the shell's own, stays
            self.con.execute(
                "INSERT INTO locators(page, name, locator, build, last_verified, stale, top) VALUES(?,?,?,?,?,0,1)",
                ("/zones", "Close", "getByTestId('rule-name')", "1.0", "2026-01-01T00:00:00Z"),
            )
        lines = locators.card_locators(self.con, "/zones", "1.0", True).lines
        text = "\n".join(lines)
        self.assertNotIn(f"{other}getByTestId('rule-name')", text)
        self.assertNotIn("#reports", text)  # nor its frame on the FRAME line
        for kept in ("getByTestId('save')", "getByTestId('shared')", "getByTestId('unmapped')", "Close"):
            self.assertIn(kept, text)
        ingest.ingest(
            self.con, {"run_id": "r2", "build": "2.0", "pages": [{"route": "/alarms"}]}, "2026-01-02T00:00:00Z"
        )
        seen = "\n".join(locators.card_locators(self.con, "/zones", "2.0", False).lines)  # after a deploy: seen on 1.0
        self.assertIn("LOCATORS (seen on build 1.0", seen)
        self.assertNotIn("#reports", seen)
        self.assertIn("getByTestId('save')", seen)


class OneSpellingPerLocator(MemBase):
    """Found live: a run saved `"…"` and the code map `'…'`, so 2,611 of 2,618 mapped locators never counted as
    confirmed, FROM CODE listed the confirmed ones again, and a frame spelled with `"` was a second frame."""

    def test_quotes_and_option_spacing_make_one_key(self):
        same = locators.bare_locator
        self.assertEqual(same('locator("#f").contentFrame().getByTestId("Foo")'), same("getByTestId('Foo')"))
        self.assertEqual(
            same('getByRole("button", {name:"Save",exact:true})'),
            same("getByRole('button', { name: 'Save', exact: true })"),
        )
        self.assertEqual(same('page.getByRole( "tab" , { name : "A", } )'), "getByRole('tab', { name: 'A' })")
        self.assertEqual(locators.frame_tail('locator("#f").contentFrame().locator("#msg")'), "#msg")
        self.assertEqual(same('locator("#f").contentFrame().locator("div > a[x=\'1\']")'), "div > a[x='1']")
        self.assertEqual(same('getByText("it\'s")'), same("getByText('it\\'s')"))
        self.assertEqual(same("getByText(/Save\\s+all/i)"), "getByText(/Save\\s+all/i)")  # a regex stays whole
        self.assertEqual(same("#a, #b"), "#a, #b")  # plain CSS is not a call: as written
        self.assertEqual(same('getByText("a, b: {c}")'), "getByText('a, b: {c}')")  # text in quotes keeps its spacing
        self.assertEqual(
            locators.canonical_frame('locator("#app-frame").contentFrame().'), "locator('#app-frame').contentFrame()."
        )
        self.assertEqual(locators.canonical_locator('getByText("unclosed'), 'getByText("unclosed')  # unread: as written
        for s in ('getByRole("button", {name:"Save",exact:true})', "getByText({})", 'getByText("a\\"b")',
                  "locator('#a').filter({ has: page.getByText(/x/) }).nth(-1)", "getByText(`plain`)"):  # fmt: skip
            once = locators.canonical_locator(s)
            self.assertEqual(locators.canonical_locator(once), once, s)  # a stored one reads back as itself

    def test_only_the_page_receiver_is_dropped_a_containers_stays(self):  # #217
        same = locators.bare_locator
        self.assertEqual(same("page.getByRole('button', { name: 'Save' })"), "getByRole('button', { name: 'Save' })")
        self.assertEqual(same("this.page.locator('#delete')"), "#delete")
        dialog = same("this.dialog.getByRole('button', { name: 'Save' })")
        self.assertEqual(dialog, "this.dialog.getByRole('button', { name: 'Save' })")
        self.assertNotEqual(dialog, same("this.toolbar.getByRole('button', { name: 'Save' })"))
        self.assertEqual(same("rowMenu.locator('#delete')"), "rowMenu.locator('#delete')")
        self.assertNotEqual(same("rowMenu.locator('#delete')"), same("page.locator('#delete')"))
        self.assertEqual(same("mypage.locator('#x')"), "mypage.locator('#x')")  # a name ending in `page` is no page

    def test_a_double_quoted_run_counts_against_single_quoted_code(self):
        _code(self.con, "/form", ("Name", "getByTestId('CreateDialog-name-field')"), ("Speed", "getByLabel('Speed')"))
        _save(
            self.con,
            "2026-11-20T10:00:00Z",
            "/form",
            ("Name", 'locator("#app").contentFrame().getByTestId("CreateDialog-name-field")'),
        )
        have, _ = locators.confirmed_locators(self.con, "/form")
        self.assertIn("getByTestId('CreateDialog-name-field')", have)
        card = cards.card(self.con, "/form")
        self.assertEqual(card.count("CreateDialog-name-field"), 1)  # not again under FROM CODE
        self.assertIn("locator('#app').contentFrame().getByTestId('CreateDialog-name-field')", card)  # stored canonical

    def test_a_frame_spelled_with_either_quote_is_one_frame(self):
        _save(self.con, "2026-11-20T10:00:00Z", "/a", ("Save", "locator('#app-frame').contentFrame().getByTestId('a')"))
        _save(self.con, "2026-11-20T11:00:00Z", "/b", ("Save", 'locator("#app-frame").contentFrame().getByTestId("b")'))
        _save(self.con, "2026-11-20T12:00:00Z", "/c", ("Name", "getByLabel('Name')"))
        frame = [x for x in cards.card(self.con, "/c").splitlines() if x.startswith("FRAME:")]
        self.assertEqual(len(frame), 1)
        self.assertIn("2 other pages load in one: try `locator('#app-frame').contentFrame().`", frame[0])

    def test_a_frameless_twin_saved_in_another_run_or_on_the_shell_route_goes(self):
        framed = "locator('#app').contentFrame().getByTestId('save')"
        _save(
            self.con, "2026-11-20T10:00:00Z", "/form", ("Save", 'getByTestId("save")'), ("Name", "getByLabel('Name')")
        )
        _save(self.con, "2026-11-21T10:00:00Z", "/form", ("Save button", framed))
        rows = {x[0] for x in self.con.execute("SELECT locator FROM locators WHERE page='/form'")}
        self.assertEqual(rows, {framed, "getByLabel('Name')"})  # the twin went; another element stays
        _save(self.con, "2026-11-22T10:00:00Z", "/form", ("Save again", "getByTestId('save')"))  # saved again later
        rows = {x[0] for x in self.con.execute("SELECT locator FROM locators WHERE page='/form'")}
        self.assertEqual(rows, {framed, "getByLabel('Name')"})

    def test_an_older_db_heals_on_read(self):
        """Rows saved by an older version: double quotes, and a frameless twin beside its framed one."""
        with self.con:
            for name, loc in (
                ("Save", 'locator("#app").contentFrame().getByTestId("save")'),
                ("Save old", "getByTestId('save')"),
                ("Name", "getByLabel('Name')"),
            ):
                self.con.execute(
                    "INSERT INTO locators(page, name, locator, build, last_verified) VALUES(?,?,?,?,?)",
                    ("/form", name, loc, "1.0", "2026-11-20T10:00:00Z"),
                )
            self.con.execute("INSERT OR REPLACE INTO pages(route, build) VALUES('/form', '1.0')")
        _code(self.con, "/form", ("Save", "getByTestId('save')"))
        line = next(x for x in cards.card(self.con, "/form").splitlines() if x.startswith("LOCATORS (fresh)"))
        self.assertEqual(line.count("getByTestId("), 1)  # the framed one stands for both
        self.assertIn("; unframed (add FRAME if inside iframe): Name=getByLabel('Name')", line)

    def test_the_locators_line_ends_on_a_locator_whatever_mix_it_shows(self):
        """Found live: a card whose fresh locators were all framed ended `…getByTestId('…'); `."""
        frame = "locator('#app').contentFrame()."

        def line(route):
            return next(x for x in cards.card(self.con, route).splitlines() if x.startswith("LOCATORS (fresh)"))

        _save(
            self.con, "2026-11-20T10:00:00Z", "/framed", *((f"F{i}", f"{frame}getByTestId('f{i}')") for i in range(3))
        )
        self.assertRegex(line("/framed"), r"getByTestId\('f\d'\)$")
        _save(self.con, "2026-11-20T10:00:00Z", "/many", *((f"F{i}", f"{frame}getByTestId('f{i}')") for i in range(25)))
        self.assertRegex(line("/many"), r"\)\)? \(\+5 more verified")  # no "; " before the count either
        _save(self.con, "2026-11-20T10:00:00Z", "/bare", ("A", "getByTestId('a')"), ("B", "getByLabel('B')"))
        self.assertRegex(line("/bare"), r"^LOCATORS \(fresh\): \w=getBy\w+\('\w'\); \w=getBy\w+\('\w'\)$")
        _save(self.con, "2026-11-20T10:00:00Z", "/mixed", ("A", f"{frame}getByTestId('a')"), ("B", "getByLabel('B')"))
        self.assertTrue(line("/mixed").endswith("; unframed (add FRAME if inside iframe): B=getByLabel('B')"))


class OnlyLocatorsThatLast(MemBase):
    """Found live: a card listed a gridcell named by today's date, a fixture note's text and a combobox filtered by the
    value it showed: none matched on the next visit, and the explorer ran them as written."""

    PASSING = (
        "getByRole('gridcell', { name: 'Report 2026-12-03' }).first()",
        "getByRole('combobox').filter({ hasText: 'Current' })",
        "getByText('qa-sdet-note-1')",
        "e12",
        "f2e7",
        ":root",
        "locator('body')",
        "getByText('Due 12/03/2026')",
        "getByTestId('row-0b5e7f0c-1a2b-4c3d-8e9f-0123456789ab')",
        "getByRole('option', { name: 'Order 40412' })",
    )
    LASTING = (
        "getByTestId('save')",
        "getByLabel('Speed limit')",
        "getByRole('button', { name: 'Save' })",
        "#msg",
        "getByRole('combobox', { name: 'Status' })",
        "locator('#app').contentFrame().getByTestId('save')",
    )

    def test_what_names_one_moment_is_an_issue(self):
        for loc in self.PASSING:
            self.assertTrue(locators.locator_issue(loc), loc)
        for loc in self.LASTING:
            self.assertIsNone(locators.locator_issue(loc), loc)

    def test_a_locator_seen_once_in_a_run_must_be_a_stable_form(self):
        for loc in ("getByRole('combobox', { name: 'Status' })", "getByText('Saved')", "getByRole('gridcell', { name: 'A' })",
                    "getByRole('button').nth(2)", "div:nth-child(3) > a"):  # fmt: skip
            self.assertTrue(locators.locator_issue(loc, strict_auto=True), loc)
        for loc in ("getByTestId('save')", "getByLabel('Speed limit')", "getByRole('tab', { name: 'Zones' })", "#msg"):
            self.assertIsNone(locators.locator_issue(loc, strict_auto=True), loc)

    def test_a_role_seen_once_needs_its_name(self):
        """Found live: an unmapped getByRole('dialog') was saved, and on the next visit matched any dialog or none."""
        for loc in ("locator('#f').contentFrame().getByRole('dialog')", "getByRole('button')",
                    "getByRole('button', { exact: true })", "getByRole('dialog', { name: '' })",
                    "locator('#p').getByRole('dialog')", "getByRole('dialog', { name: 'Edit' }).getByRole('button')",
                    "getByRole('dialog', { exact: true }).getByRole('button', { name: 'x' })"):  # fmt: skip
            self.assertEqual(locators.locator_issue(loc, strict_auto=True), "a role without a name", loc)
        for loc in ("getByRole('dialog', { name: 'Create Item' })", "getByRole('button', { exact: true, name: /Save/i })",
                    'getByRole("button", { name: "Can\'t save" })',
                    "locator('#f').contentFrame().getByRole('dialog', { name: 'Create' })"):  # fmt: skip
            self.assertIsNone(locators.locator_issue(loc, strict_auto=True), loc)
        self.assertIsNone(locators.locator_issue("getByRole('dialog')"))  # a recorded or mapped one is the run's word

    def test_ingest_skips_them_and_the_card_hides_older_ones(self):
        _save(
            self.con,
            "2026-11-20T10:00:00Z",
            "/form",
            *((f"n{i}", x) for i, x in enumerate(self.PASSING + self.LASTING)),
        )
        stored = {x[0] for x in self.con.execute("SELECT locator FROM locators")}
        self.assertEqual(stored, set(self.LASTING) - {"getByTestId('save')"})  # the framed one stands for its twin
        with self.con:  # an older version saved one
            self.con.execute(
                "INSERT INTO locators(page, name, locator, build, last_verified) VALUES(?,?,?,?,?)",
                ("/form", "Row", self.PASSING[0], "1.0", "2026-11-20T10:00:00Z"),
            )
        card = cards.card(self.con, "/form")
        self.assertNotIn("Report 2026-12-03", card)
        self.assertIn("getByLabel('Speed limit')", card)
        self.assertNotIn(self.PASSING[0], locators.confirmed_locators(self.con, "/form")[0].values())

    def test_a_locator_of_another_page_the_run_visited_goes_to_that_page(self):
        """Top-level `locators` land on the brief's page: one the code map places only on another page the run went
        to is that page's."""
        _code(self.con, "/notes", ("New", "getByRole('button', { name: 'New note' })"))
        _code(self.con, "/notes/:id", ("Body", "getByTestId('NoteEditor-body')"))
        page = lambda route, *locs: {"route": route, "locators": [{"name": n, "locator": v} for n, v in locs]}
        ingest.ingest(self.con, {"run_id": "r1", "build": "1.0", "target": "/notes", "pages": [
            page("/notes", ("New", "getByRole('button', { name: 'New note' })"), ("Body", "getByTestId('NoteEditor-body')")),
            page("/notes/:id"),
        ]}, "2026-11-20T10:00:00Z")  # fmt: skip
        where = dict(self.con.execute("SELECT name, page FROM locators").fetchall())
        self.assertEqual(where, {"New": "/notes", "Body": "/notes/:id"})


class AutoLocators(MemBase):
    """The locators a run's tools saw work reach memory with no `record`: Visit 1 confirms them, Visit 2 lists them."""

    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.d = self.rundir("2026-11-30-zones", plan=PLAN)
        self.f = run_folder.run_file(self.d, "zones")
        self.f.write_text(json.dumps({"run_id": "r1", "build": "1.0", "target": "/zones", "pages": []}))
        _code(
            self.con,
            "/zones",
            ("Add zone", "getByRole('button', { name: 'Add zone' })"),
            ("Speed", "getByLabel('Speed limit')"),
        )
        _code(self.con, "/rules", ("Rule name", "getByTestId('RuleDialog-name')"))

    def side(self, *recs):
        with run_folder.browser_file(self.d, "zones", "auto-locators").open("a") as f:
            f.writelines(json.dumps(r) + "\n" for r in recs)

    def ingest(self):
        ingest.ingest(self.con, json.loads(self.f.read_text()), "2026-11-30T10:00:00Z", self.f.parent, self.f)
        return {
            (x["page"], x["name"], x["locator"]) for x in self.con.execute("SELECT page, name, locator FROM locators")
        }

    def test_exact_ones_are_saved_under_their_page_with_the_code_maps_name(self):
        frame = "locator('#app').contentFrame()."
        self.side(
            {"route": "/zones", "locator": f'{frame}getByRole("button", {{name: "Add zone"}})', "source": "run-cases", "exact": True},
            {"route": "/zones", "locator": "getByTestId('zone-filter')", "source": "evidence", "exact": True},
            {"route": "/zones", "locator": "getByText('qa-sdet-zone-1')", "source": "run-cases", "exact": True},
        )  # fmt: skip
        self.assertEqual(
            self.ingest(),
            {("/zones", "Add zone", f"{frame}getByRole('button', {{ name: 'Add zone' }})"),
             ("/zones", "zone-filter", "getByTestId('zone-filter')")},
        )  # fmt: skip
        have, _ = locators.confirmed_locators(self.con, "/zones")
        self.assertIn("getByRole('button', { name: 'Add zone' })", have)  # 1 of 2 confirmed now

    def test_a_hooks_guess_is_corrected_by_the_code_map_or_dropped(self):
        self.side(
            {"route": "/zones", "locator": "getByTestId('RuleDialog-name')", "source": "pw", "exact": False},
            {"route": "/zones", "locator": "getByLabel('Speed limit')", "source": "pw", "exact": False},
            {"route": "/zones", "locator": "getByTestId('unmapped')", "source": "pw", "exact": False},
            {"route": "/zones", "locator": "getByText('Saved')", "source": "pw", "exact": False},  # unmapped, unstable
        )
        self.assertEqual(
            self.ingest(),
            {("/rules", "Rule name", "getByTestId('RuleDialog-name')"), ("/zones", "Speed", "getByLabel('Speed limit')"),
             ("/zones", "unmapped", "getByTestId('unmapped')")},
        )  # fmt: skip

    def test_an_unnamed_role_is_saved_only_when_the_code_map_names_it(self):
        _code(self.con, "/rules", ("Rule dialog", "getByRole('dialog')"))
        self.side(
            {"route": "/zones", "locator": "locator('#app').contentFrame().getByRole('dialog')", "source": "pw", "exact": True},
            {"route": "/rules", "locator": "getByRole('dialog')", "source": "run-cases", "exact": True},
        )  # fmt: skip
        self.assertEqual(self.ingest(), {("/rules", "Rule dialog", "getByRole('dialog')")})

    def test_after_the_run_went_elsewhere_an_unmapped_guess_is_dropped(self):
        self.side(
            {"route_hint": "/other"},
            {"route": "/other", "locator": "getByTestId('unmapped')", "source": "pw", "exact": False},
            {"route": "/other", "locator": "getByLabel('Speed limit')", "source": "pw", "exact": False},
        )
        self.assertEqual(self.ingest(), {("/zones", "Speed", "getByLabel('Speed limit')")})

    def test_after_a_click_went_elsewhere_the_pages_own_locators_land_there(self):
        """Found live: a click on a shell's menu went to another page, and a dialog's locators there were saved on the
        brief's page. The hook now writes the hint from the page playwright-cli printed: the code map places what it
        names, the rest is dropped, and nothing of the other page lands on the brief's."""
        self.side(
            {"route": "/zones", "locator": "getByTestId('menu-rules')", "source": "pw", "exact": False},
            {"route_hint": "/rules"},
            {"route": "/rules", "locator": "getByTestId('RuleDialog-name')", "source": "pw", "exact": False},
            {"route": "/rules", "locator": "getByTestId('RuleDialog-unmapped')", "source": "pw", "exact": False},
        )  # fmt: skip
        self.assertEqual(
            self.ingest(),
            {("/zones", "menu-rules", "getByTestId('menu-rules')"), ("/rules", "Rule name", "getByTestId('RuleDialog-name')")},
        )  # fmt: skip

    def test_a_guess_from_before_the_run_went_elsewhere_stays(self):
        guess = {"route": "/zones", "locator": "getByTestId('home-a')", "source": "pw", "exact": False}
        self.side(guess, {"route_hint": "/other"})
        self.assertEqual(self.ingest(), {("/zones", "home-a", "getByTestId('home-a')")})

    def test_a_locator_used_again_and_again_leaves_room_for_the_next_ones(self):
        """A step every case repeats wrote one line each; ingest read 400 lines, so a later case's locator was lost."""
        again = {"route": "/zones", "locator": "getByTestId('tab')", "source": "run-cases", "exact": True}
        self.side(
            *[again] * 419, {"route": "/zones", "locator": "getByTestId('late')", "source": "run-cases", "exact": True}
        )
        self.assertIn(("/zones", "late", "getByTestId('late')"), self.ingest())

    def test_one_found_outside_the_frame_stays_beside_its_framed_twin(self):
        """A Close in the shell and one in the frame are two controls: dropping the shell's left the card naming only
        the frame's, for the explorer to press in its place."""
        close, frame = "getByRole('button', { name: 'Close' })", "locator('#app').contentFrame()."
        self.side(
            {"route": "/zones", "locator": close, "source": "run-cases", "exact": True, "top": True},
            {"route": "/zones", "locator": frame + close, "source": "run-cases", "exact": True},
        )
        self.assertEqual(
            self.ingest(),
            {("/zones", "Close button (outside the frame)", close), ("/zones", "Close button", frame + close)},
        )
        ingest.ingest(self.con, {"run_id": "r2", "build": "1.0", "pages": [{"route": "/zones", "locators": [
            {"name": "Close", "locator": frame + close}]}]}, "2026-11-30T11:00:00Z")  # fmt: skip
        line = next(x for x in cards.card(self.con, "/zones").splitlines() if x.startswith("LOCATORS (fresh)"))
        self.assertIn(f"Close button (outside the frame)={close}", line.split("unframed")[0])  # runs as written
        self.assertEqual(line.count("name: 'Close'"), 2)

    def test_a_database_from_before_the_top_column_gets_it(self):
        import os
        import sqlite3

        old = self.d / "old.db"
        with sqlite3.connect(old) as c:
            c.execute(
                "CREATE TABLE locators(page TEXT, name TEXT, locator TEXT, build TEXT, last_verified TEXT, "
                "stale INTEGER DEFAULT 0, PRIMARY KEY(page, name))"
            )
            c.execute("INSERT INTO locators VALUES('/zones', 'Save', 'getByTestId(''save'')', '1.0', '2026-11-20', 0)")
        c.close()
        os.environ["QA_MEM_DB"] = str(old)
        con = core.connect()
        try:
            self.assertEqual(tuple(con.execute("SELECT name, top FROM locators").fetchone()), ("Save", 0))
        finally:
            con.close()

    def test_the_runs_own_record_wins_but_a_framed_one_replaces_its_frameless_twin(self):
        doc = json.loads(self.f.read_text())
        doc["pages"] = [{"route": "/zones", "locators": [{"name": "Mine", "locator": "getByLabel('Speed limit')"}]}]
        self.f.write_text(json.dumps(doc))
        framed = "locator('#app').contentFrame().getByLabel('Speed limit')"
        self.side({"route": "/zones", "locator": framed, "source": "run-cases", "exact": True})
        self.assertEqual(self.ingest(), {("/zones", "Mine", framed)})

    def test_a_new_sidecar_line_makes_the_hook_ingest_the_run_again(self):
        stamp = ingest._logs_stamp(self.f)
        self.side({"route": "/zones", "locator": "getByTestId('x')", "source": "evidence", "exact": True})
        self.assertNotEqual(ingest._logs_stamp(self.f), stamp)

    def test_with_auto_locators_indexes_by_bare_locator_preserving_merge_and_frame_upgrade(self):
        from unittest import mock

        frame = "locator('#app').contentFrame()."
        close = "getByRole('button', { name: 'Close' })"
        run = {
            "run_id": "r1",
            "build": "1.0",
            "pages": [
                {
                    "route": "/zones",
                    "locators": [
                        {"name": "Existing", "locator": "getByLabel('Speed limit')"},
                        {"name": "Shell Close", "locator": close},
                    ],
                }
            ],
        }
        lines = [
            {"route": "/zones", "locator": frame + "getByLabel('Speed limit')", "source": "run-cases", "exact": True},
            {"route": "/zones", "locator": close, "source": "run-cases", "exact": True, "top": True},
            {"route": "/zones", "locator": frame + close, "source": "run-cases", "exact": True},
            *(
                {"route": "/zones", "locator": f"getByTestId('item-{i}')", "source": "run-cases", "exact": True}
                for i in range(200)
            ),
        ]
        self.side(*lines)
        orig = locators.bare_locator
        calls = 0

        def spy(s):
            nonlocal calls
            calls += 1
            return orig(s)

        with mock.patch.object(locators, "bare_locator", side_effect=spy):
            merged = locators.with_auto_locators(self.con, run, self.f)
        by_name = {x["name"]: x for x in merged["pages"][0]["locators"]}
        self.assertEqual(by_name["Existing"]["locator"], frame + "getByLabel('Speed limit')")
        self.assertEqual(by_name["Shell Close (outside the frame)"]["locator"], close)
        self.assertTrue(by_name["Shell Close (outside the frame)"]["top"])
        self.assertEqual(by_name["Close button"]["locator"], frame + close)
        self.assertEqual(len(by_name), 203)
        # O(N) bare_locator calls (constant per sidecar line), nowhere near O(N^2) ~40,000
        self.assertLess(calls, len(lines) * 6 + 10)


class Memory(MemBase):
    """locators' own interface to memory: save, mark_stale, cap_page and the fresh read every card shares."""

    def names(self, page="/form"):
        return [x["name"] for x in locators.fresh(self.con, [page])]

    def test_saved_locators_are_fresh_until_a_new_build_marks_them_stale(self):
        items = [
            {"name": "Save", "locator": 'getByTestId("save")'},  # kept in the canonical spelling
            {"name": "Ref", "locator": "e12"},  # a snapshot ref matches nothing next time
            {"name": "", "locator": "getByTestId('x')"},  # no name: not saved
        ]
        locators.save(self.con, "/form", items, "1.0", core.now(), keep_old=False)
        self.assertEqual([tuple(x) for x in locators.fresh(self.con, ["/form"])], [("Save", "getByTestId('save')")])
        locators.mark_stale(self.con, "/form", "2.0")
        self.assertEqual(self.names(), [])
        self.assertEqual([x["name"] for x in locators.seen(self.con, ["/form"], stale_only=True)], ["Save"])

    def test_a_frameless_twin_of_a_framed_locator_goes(self):
        framed = "locator('#app').contentFrame().getByTestId('save')"
        locators.save(self.con, "/form", [{"name": "Save", "locator": "getByTestId('save')"}], "1.0", core.now(), False)
        locators.save(self.con, "/form", [{"name": "Save framed", "locator": framed}], "1.0", core.now(), False)
        self.assertEqual(self.names(), ["Save framed"])
        self.assertEqual([x["locator"] for x in locators.framed_elsewhere(self.con, "/other")], [framed])

    def test_an_unknown_build_vouches_for_a_week(self):
        locators.save(
            self.con,
            "/form",
            [{"name": "Save", "locator": "getByTestId('save')"}],
            core.UNKNOWN,
            "2000-01-01T00:00:00Z",
            False,
        )
        self.assertEqual(self.names(), [])
        self.assertEqual(locators.fresh(self.con, []), [])

    def test_a_card_lists_the_best_framed_spelling_first_and_its_frame(self):
        by_id = "locator('iframe[name=\"module\"]').contentFrame().getByTestId('save')"
        by_place = "locator('iframe:visible').nth(0).contentFrame().getByTestId('save')"
        for name, loc in (("Save", by_id), ("Save here", by_place), ("Close", "getByTestId('close')")):
            locators.save(self.con, "/form", [{"name": name, "locator": loc}], "1.0", core.now(), False)
        got = locators.card_locators(self.con, "/form", "1.0", True)
        self.assertEqual(
            got.lines,
            [
                f"LOCATORS (fresh): Save={by_id}; unframed (add FRAME if inside iframe): Close=getByTestId('close')",
                "FRAME: this page loads in a frame: put `locator('iframe[name=\"module\"]').contentFrame().` in front "
                "of a locator that lacks it (a FROM CODE one too)",
            ],
        )
        self.assertTrue(got.listed("page.getByTestId('save')"))  # as the code map may write it
        self.assertFalse(got.listed("getByTestId('other')"))
        self.assertEqual((got.screen, got.screen_line), ("", ""))

    def test_after_a_deploy_a_card_lists_the_last_builds_locators_to_try_first(self):
        locators.save(self.con, "/form", [{"name": "Save", "locator": "getByTestId('save')"}], "1.0", core.now(), False)
        locators.mark_stale(self.con, "/form", "2.0")
        got = locators.card_locators(self.con, "/form", "2.0", True)
        self.assertEqual(
            got.lines[0],
            "LOCATORS (seen on build 1.0; try first — a miss means re-find, not a bug): Save=getByTestId('save')",
        )

    def test_a_page_keeps_its_freshest_locators(self):
        items = [{"name": f"L{n:03}", "locator": f"getByTestId('l{n}')"} for n in range(core.MAX_LOCATORS + 5)]
        locators.save(self.con, "/form", items, "1.0", core.now(), keep_old=False)
        locators.cap_page(self.con, "/form")
        self.assertEqual(len(self.names()), core.MAX_LOCATORS)

    def test_141_spot_check_build_labels_and_frame_line_respect_current_build(self):
        """#141(2,3): spot-check on B2 shows B2 fresh and B1 prior (not B2 as prior); FRAME line doesn't count B1
        unvisited pages as confirmed on B2."""
        now = core.now()
        # /zones has B1 locators (page still on B1 after a B2 spot-check) plus a B2 spot-checked locator
        locators.save(
            self.con,
            "/zones",
            [{"name": "OldBtn", "locator": "getByTestId('old')"}],
            "B1",
            "2026-11-01T00:00:00Z",
            False,
        )
        locators.save(self.con, "/zones", [{"name": "NewBtn", "locator": "getByTestId('new')"}], "B2", now, True)
        # /users has a framed locator confirmed only on B1 (stale=0 because /users wasn't visited on B2)
        framed = "locator('#app').contentFrame().getByTestId('users-save')"
        locators.save(self.con, "/users", [{"name": "Save", "locator": framed}], "B1", "2026-11-01T00:00:00Z", False)

        got = locators.card_locators(self.con, "/zones", "B2", False)
        self.assertTrue(
            any(line.startswith("LOCATORS (fresh): NewBtn=getByTestId('new')") for line in got.lines), got.lines
        )
        self.assertTrue(
            any("seen on build B1" in line and "OldBtn=getByTestId('old')" in line for line in got.lines), got.lines
        )
        self.assertFalse(any("seen on build B2" in line for line in got.lines), got.lines)
        frame = next(line for line in got.lines if line.startswith("FRAME:"))
        self.assertIn("no locator confirmed on this build names a frame", frame)
        self.assertIn("build B1", frame)
