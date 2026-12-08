"""`qa-mem code`, `--repos` and `codemap-forget` (qa_sdet.codemap): a page's calls linked to backend rows."""

import os
import unittest

from support import FIX, CodeMapCase, core, git_repo

from qa_sdet import cards, codemap, ingest, memory


class Code(CodeMapCase):
    """`qa-mem code`, `--repos` and `codemap-forget`; linking a page's calls to backend rows."""

    def test_code_lists_totals_even_with_only_a_backend(self):
        """with only backend rows, `code` printed a bare header; qa-init's reply takes its counts from it."""
        api = git_repo(self.dir / "backend", {"routes/zones.js": "router.post('/api/zones', h)\n"})
        self.scan(api)
        self.write_map(
            "backend",
            [{"page": "*", "kind": "api", "label": "POST /api/zones", "value": "x", "file": "routes/zones.js:1"}],
        )
        self.ingest_all()
        out = codemap.code(self.con)
        self.assertIn("(none: no frontend routes mapped yet)", out)
        self.assertIn("TOTAL: 0 routes, 0 locators, 0 rules, 1 endpoints (1 backend", out)

    def test_code_tags_router_vs_shell_routes_and_flags_unmatched_shell_entries(self):
        rows = [
            ("/zones", "route", "Zones", "ZonesPage", "src/routes.tsx:1"),
            ("/app/zones", "route", "App Zones", "module m1 at /zones", "public/config.json:2"),
            ("/app/legacy-report", "route", "Legacy Report", "module m2 at /old-print", "public/config.json:5"),
        ]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(p, k, lab, v, f, "/repo", "frontend", "t", f.split(":")[0]) for p, k, lab, v, f in rows],
            )
        out = codemap.code(self.con)
        self.assertIn("/zones  Zones  [router]  (src/routes.tsx:1)", out)
        self.assertIn("/app/zones  App Zones  [shell -> /zones]  (public/config.json:2)", out)
        self.assertIn(
            "/app/legacy-report  Legacy Report  [shell -> /old-print; no router entry]  (public/config.json:5)", out
        )
        # `qa-mem code --kind route` works without a route argument as an alias for bare `qa-mem code`
        import contextlib
        import io

        from qa_sdet import cli

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.run_cmd(self.con, "code", ["--kind", "route"]), 0)
        self.assertEqual(buf.getvalue().strip(), out.strip())

    def test_a_tab_route_finds_the_rows_of_the_route_pattern_it_matches(self):
        """Found live: a router defines a detail page as /x/y/:recordId/:tabId, the code map keeps its rows under
        /x/y/:id/:id, and the routes runs open (/x/y/:id/history, /x/y/:id) found none: `code`, the card and
        `locators` said nothing about them. A route without rows of its own takes those of the most specific
        pattern it matches: as long as itself, or one parameter longer (the tab left out)."""
        rows = [
            ("/x/y/:id/:id", "locator", "Save", "getByTestId('save')"),
            ("/x/y/:id/:id", "rule", "Name", "max 40"),
            ("/x/:id/:id/:id", "locator", "Wide", "getByTestId('wide')"),  # matches too, but less specific
            ("/x/y/:id/settings", "locator", "Theme", "getByLabel('Theme')"),  # a page with rows of its own
        ]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/Detail.tsx:1", "/repo", "frontend", "t", "src/Detail.tsx") for r in rows],
            )
        page = lambda route, *locs: {"route": route, "locators": [{"name": n, "locator": v} for n, v in locs]}
        ingest.ingest(self.con, {"run_id": "r1", "build": "1.0", "pages": [page("/x/y/42/history", ("Tab", "#t"))]})
        for route in ("/x/y/:id/history", "/x/y/:id"):
            out = codemap.code(self.con, route)
            self.assertIn("[locator] Save = getByTestId('save')", out, route)
            self.assertIn("[rule] Name = max 40", out, route)
            self.assertNotIn("Wide", out, route)
        self.assertIn("Save=getByTestId('save')", cards.card(self.con, "/x/y/:id/history"))  # under FROM CODE
        self.assertNotIn("Save", codemap.code(self.con, "/x/y/:id/settings"))  # its own rows stand
        for route in ("/z/y/:id/history", "/x/y/:id/history/more", "/x/y"):
            self.assertIn("no code-map rows", codemap.code(self.con, route), route)

    def test_a_tab_routes_card_shows_what_runs_saved_under_its_route_pattern_apart(self):
        """Found live: one screen kept what runs learned under three page keys: 48 confirmed locators and 7 facts
        under its route pattern, the rest under two tab routes. A tab's card listed the pattern's confirmed locators
        as unconfirmed code, without their frame, and none of its facts."""
        rows = [
            ("/x/y/:id/:id", "locator", "Save", "getByTestId('save')"),
            ("/x/y/:id/:id", "locator", "Tabs", "getByTestId('tabs')"),
            ("/x/y/:id/settings", "locator", "Theme", "getByLabel('Theme')"),  # a page with rows of its own
        ]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/Detail.tsx:1", "/repo", "frontend", "t", "src/Detail.tsx") for r in rows],
            )
        framed = lambda test_id: f"locator('#module').contentFrame().getByTestId('{test_id}')"
        page = lambda route, loc, fact: {
            "route": route,
            "locators": [{"name": loc[0], "locator": loc[1]}],
            "facts": [{"kind": "rule", "text": fact}],
        }
        pages = [
            page("/x/y/42/history", ("Log", framed("log")), "The log lists the newest edit first"),
            page("/x/y/42/77", ("Save", framed("save")), "A name holds at most 40 characters"),
            page("/x/y/42/settings", ("Theme", "getByLabel('Theme')"), "Settings need the admin role"),
        ]
        ingest.ingest(self.con, {"run_id": "r1", "build": "1.0", "pages": pages})
        card = cards.card(self.con, "/x/y/:id/history")
        own, screen = card.split("SAME SCREEN, saved under /x/y/:id/:id")
        self.assertIn(f"LOCATORS (fresh): Log={framed('log')}", own)
        self.assertIn("The log lists the newest edit first", own)
        self.assertNotIn("Save", own)  # not called fresh for this tab
        screen, code = screen.split("FROM CODE")
        self.assertIn("confirm it here before you rely on it", screen)
        self.assertIn(f"- locators: Save={framed('save')}", screen)
        self.assertIn("- [rule] A name holds at most 40 characters", screen)
        self.assertIn("Tabs=getByTestId('tabs')", code)
        self.assertNotIn("Save", code)  # once on the card, with its frame
        self.assertNotIn("Settings need", card)  # another tab's own knowledge is not this screen's
        for route in ("/x/y/:id/settings", "/x/y/:id/:id"):  # a page with code rows of its own; the pattern itself
            self.assertNotIn("SAME SCREEN", cards.card(self.con, route), route)
        # found live: a tab no run had opened yet answered NO CARD, although its screen's pattern held code rows,
        # 30 locators and 13 facts: only a page with a row of its own got a card
        unvisited = cards.card(self.con, "/x/y/:id/audit")
        self.assertIn('PAGE /x/y/:id/audit "" build=None verified=never', unvisited)
        self.assertIn("known from source code", unvisited)
        screen, code = unvisited.split("SAME SCREEN, saved under /x/y/:id/:id")[1].split("FROM CODE")
        self.assertIn(f"- locators: Save={framed('save')}", screen)
        self.assertIn("Tabs=getByTestId('tabs')", code)
        self.assertEqual(self.con.execute("SELECT count(*) FROM pages WHERE route='/x/y/:id/audit'").fetchone()[0], 0)
        self.assertIn("NO CARD for '/z/y/:id/audit'", cards.card(self.con, "/z/y/:id/audit"))  # no screen maps it
        # found in an audit: once a newer build is deployed the pattern's own card says "re-verify" and shows no
        # fresh locator, and the tab's card went on listing the older build's as confirmed
        ingest.ingest(self.con, {"run_id": "r2", "build": "2.0", "pages": [pages[0]]})
        self.assertIn("everything below is from build 1.0: re-verify", cards.card(self.con, "/x/y/:id/:id"))
        card = cards.card(self.con, "/x/y/:id/history")
        screen, code = card.split("SAME SCREEN, saved under /x/y/:id/:id")[1].split("FROM CODE")
        self.assertNotIn("locators:", screen)
        self.assertIn("- [rule] A name holds at most 40 characters *", screen)  # stale, as on its own card
        self.assertIn("Save=getByTestId('save')", code)  # a locator to try again, as the code writes it

    def test_a_tab_routes_card_keeps_the_screens_stale_facts_with_their_mark(self):
        """Found in an audit: a fact of the screen's pattern page that memory marked stale (`qa-mem stale <build>`,
        or a run of the pattern page on a newer build that did not restate it) left the tab's card, while the pattern's
        own card lists it with the stale mark."""
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                ("/x/y/:id/:id", "locator", "Save", "getByTestId('save')", "src/D.tsx:1", "/repo", "frontend", "t", "src/D.tsx"),
            )  # fmt: skip
        fact = lambda route, text: {"route": route, "facts": [{"kind": "rule", "text": text}]}
        pages = [fact("/x/y/42/history", "The log lists the newest edit first"), fact("/x/y/42/77", "A name holds 40")]
        ingest.ingest(self.con, {"run_id": "r1", "build": "1.0", "pages": pages}, ts="2026-11-29T00:00:00Z")
        ingest.ingest(self.con, {"run_id": "r2", "build": "2.0", "pages": [pages[0]]}, ts="2026-11-29T01:00:00Z")
        screen = lambda: cards.card(self.con, "/x/y/:id/history").partition("SAME SCREEN")[2].split("FROM CODE")[0]
        self.assertIn("- [rule] A name holds 40 *", screen())  # the control: the deployed build moved on
        memory.set_build(self.con, "2.0")  # qa-mem stale 2.0
        self.assertIn("- [rule] A name holds 40 *", cards.card(self.con, "/x/y/:id/:id"))
        self.assertIn("- [rule] A name holds 40 *", screen())
        ingest.ingest(
            self.con, {"run_id": "r3", "build": "2.0", "pages": [{"route": "/x/y/42/77"}]}, ts="2026-11-29T02:00:00Z"
        )
        self.assertIn("- [rule] A name holds 40 *", screen())  # the pattern seen on 2.0, the fact not restated

    def test_a_tab_routes_card_links_the_endpoints_its_screen_calls(self):
        """Found in an audit: a tab's card listed its screen's endpoints under FROM CODE, and left out what the card
        derives from them: the endpoints no run observed and the bugs recorded on an endpoint the screen calls."""
        rows = [
            ("/x/y/:id/:id", "api", "PUT /api/records/:id", "api.put(`/api/records/${id}`)", "src/D.tsx"),
            ("/x/y/:id/:id", "api", "GET /api/records/:id", "api.get(`/api/records/${id}`)", "src/D.tsx"),
            ("/x/y/:id/:id", "rule", "name", "max 40", "src/D.tsx"),
            ("/records/new", "api", "POST /api/records", "api.post('/api/records')", "src/New.tsx"),
            ("/records/new", "rule", "name", "max 60", "src/New.tsx"),
            ("/list", "api", "GET /api/records", "api.get('/api/records')", "src/List.tsx"),
        ]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(p, k, lab, v, f"{s}:1", "/repo", "frontend", "t", s) for p, k, lab, v, s in rows],
            )
            for route in ("/x/y/:id/history", "/x/y/:id/:id"):  # each saw the screen's read only
                self.con.execute(
                    "INSERT INTO observed_endpoints(method,path,status_class,route,build,ts) VALUES(?,?,?,?,?,?)",
                    ("GET", "/api/records/:id", "2xx", route, "1.0", "2099-01-01T00:00:00Z"),
                )
        bug = {"title": "Saving drops the name", "route": "/list", "endpoint": "PUT /api/records/:id", "symptom": "x"}
        run = {"run_id": "r1", "build": "1.0", "pages": [{"route": "/x/y/42/history"}, {"route": "/x/y/42/77"}]}
        ingest.ingest(self.con, {**run, "bugs": [bug]})
        for route in ("/x/y/:id/:id", "/x/y/:id/history"):  # the screen's own card is the control
            card = cards.card(self.con, route)
            self.assertIn("UNEXERCISED ENDPOINTS", card, route)
            self.assertIn("PUT /api/records/:id", card.partition("UNEXERCISED ENDPOINTS")[2], route)
            self.assertIn("Saving drops the name", card.partition("BUGS ON PAGES SHARING")[2], route)

    def test_repos_listing_and_forget(self):
        gone = str(self.dir / "old-clone")
        self.scan(FIX / "frontend")
        self.write_map(
            "frontend",
            [{"page": "/form.html", "kind": "route", "label": "Speed zone", "value": "F", "file": "src/routes.js:4"}],
        )
        self.ingest_all()
        self.con.execute(
            "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) "
            "VALUES('/old.html','route','Old','Old','a.js:1',?,'frontend','t','a.js')",
            (gone,),
        )
        self.con.execute("INSERT INTO pages(route, name) VALUES('/old.html', 'Old')")
        self.con.commit()
        listing = codemap.code(self.con, "--repos")
        self.assertIn(str((FIX / "frontend").resolve()) + "  1 rows", listing)
        self.assertIn(gone + "  1 rows  (folder no longer exists", listing)
        self.assertEqual(codemap.codemap_forget(self.con, gone), 1)
        self.assertIsNone(codemap.find_page(self.con, "/old.html"))  # its code-only page went with it
        self.assertIsNotNone(codemap.find_page(self.con, "/form.html"))

    def test_forget_a_moved_folder_as_typed_and_say_when_unknown(self):
        """a folder that is gone was matched only byte-for-byte: `~/old-clone/` removed 0 rows, said nothing."""
        os.environ["HOME"] = str(self.dir)  # restored by the sandbox
        gone = str(self.dir / "old-clone")
        self.con.execute(
            "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) "
            "VALUES('/old.html','route','Old','Old','a.js:1',?,'frontend','t','a.js')",
            (gone,),
        )
        core.set_meta(self.con, f"codemap_commit:frontend:{gone}", "a" * 40)
        self.con.commit()
        self.assertIsNone(codemap.codemap_forget(self.con, "~/never-mapped"))
        self.assertEqual(codemap.codemap_forget(self.con, "~/old-clone/"), 1)
        self.assertNotIn("old-clone", codemap.code(self.con, "--repos"))  # its bookkeeping went too

    def test_backend_linking_is_method_aware_and_handles_more_path_shapes(self):
        ui = git_repo(self.dir / "ui", {"src/Z.jsx": "fetch('/zones')"})
        api = git_repo(self.dir / "backend", {"r.js": "router.get('/zones', h)"})
        self.scan(ui, api)
        self.write_map(
            "frontend",
            [
                {
                    "repo": str(ui),
                    "page": "/zones",
                    "kind": "api",
                    "label": "list",
                    "value": "GET https://qa.example.com/zones",
                    "file": "src/Z.jsx:1",
                }
            ],
        )
        self.write_map(
            "backend",
            [
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "api",
                    "label": "GET /zones",
                    "value": "list",
                    "file": "r.js:1",
                },
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "api",
                    "label": "DELETE /zones",
                    "value": "drop all",
                    "file": "r.js:1",
                },
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "rule",
                    "label": "POST /zones name",
                    "value": "max 80",
                    "file": "r.js:1",
                },
            ],
        )
        self.ingest_all()
        c = codemap.code(self.con, "/zones")
        self.assertIn("GET /zones = list", c)  # single segment, absolute URL on the frontend side
        self.assertNotIn("DELETE /zones", c)  # different method
        self.assertNotIn("POST /zones name", c)
        self.assertEqual(codemap.api_ref("fetch(`${BASE}/zones/${id}`)"), ("GET", "zones/:id"))  # complete, no method

    def test_backend_links_need_the_same_resource(self):
        ui = git_repo(self.dir / "ui", {"src/I.jsx": "fetch('/api/incidents/1/status', {method: 'PATCH'})"})
        api = git_repo(self.dir / "backend", {"r.js": "router.patch('/:id/status', h)"})
        self.scan(ui, api)
        self.write_map(
            "frontend",
            [
                {
                    "repo": str(ui),
                    "page": "/incidents/:id",
                    "kind": "api",
                    "label": "set status",
                    "value": "PATCH /api/incidents/:id/status",
                    "file": "src/I.jsx:1",
                },
                {
                    "repo": str(ui),
                    "page": "/zones",
                    "kind": "api",
                    "label": "list",
                    "value": "fetch(`${API}/zones`)",
                    "file": "src/I.jsx:1",
                },
            ],
        )
        self.write_map(
            "backend",
            [
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "rule",
                    "label": "PATCH /:id/status status",
                    "value": "one of: ACTIVE",
                    "file": "r.js:1",
                },
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "rule",
                    "label": "PATCH /api/incidents/:id/status status",
                    "value": "one of: OPEN, CLOSED",
                    "file": "r.js:1",
                },
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "api",
                    "label": "GET /api/admin/zones",
                    "value": "admin",
                    "file": "r.js:1",
                },
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "api",
                    "label": "GET /api/v1/zones",
                    "value": "list",
                    "file": "r.js:1",
                },
            ],
        )
        self.ingest_all()
        i, z = codemap.code(self.con, "/incidents/:id"), codemap.code(self.con, "/zones")
        self.assertIn("OPEN, CLOSED", i)
        self.assertNotIn("ACTIVE", i)  # a router-relative tail could be any resource
        self.assertIn("GET /api/v1/zones", z)
        self.assertNotIn("admin", z)

    def test_api_path_shapes(self):
        p = lambda text: codemap.api_ref(text)[1]
        self.assertEqual(p("GET /api/incidents?x=1"), "api/incidents")
        self.assertEqual(p("fetch('api/incidents.json')"), "api/incidents")
        self.assertEqual(p("PUT /api/zones/{id}"), "api/zones/:id")
        self.assertEqual(p("getIncidents"), "")
        r = codemap.api_ref
        self.assertEqual(r("fetch('/api/zones/' + id + '/detours')"), ("", "api/zones/:id/detours"))
        self.assertEqual(r("api.get<Zone[]>('/zones')"), ("GET", "zones"))
        self.assertEqual(r("http.post<Zone>('/api/zones', z)"), ("POST", "api/zones"))

    def test_fetch_methods(self):
        """A method in the options is read; a complete fetch without one is a GET; a cut or variable call stays open."""
        r = codemap.api_ref
        self.assertEqual(r("fetch(`${API}/zones`, {method: 'PUT'})"), ("PUT", "zones"))
        self.assertEqual(r("axios({ method: 'delete', url: '/api/zones' })"), ("DELETE", "api/zones"))
        self.assertEqual(r("fetch('api/incidents.json', { headers: { 'x-api-key': k } })"), ("GET", "api/incidents"))
        self.assertEqual(r("fetch(`${API}/zones`)"), ("GET", "zones"))
        for open_call in (
            "fetch(`${API}/zones`, opts)",
            "fetch(`${API}/zones`, {method})",
            "fetch(`${API}/zones`",
            "fetch('/api/zones/' + id + '/detours')",
        ):
            self.assertEqual(r(open_call)[0], "", open_call)  # the method may be elsewhere: matches any

    def test_round1_codemap_stale_card_star_and_hash_routes(self):
        repo = git_repo(self.dir / "ui", {"src/A.jsx": "<button data-testid='save'/>"})
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {"page": "/a", "kind": "route", "label": "A", "value": "A", "file": "src/A.jsx:1"},
                {
                    "page": "/a",
                    "kind": "locator",
                    "label": "Save",
                    "value": "getByTestId('save')",
                    "file": "src/A.jsx:1",
                },
                {"page": "/*", "kind": "route", "label": "Catchall", "value": "C", "file": "src/A.jsx:1"},
                {"page": "/#/zones/:id", "kind": "route", "label": "Zone", "value": "Z", "file": "src/A.jsx:1"},
            ],
        )
        api = git_repo(self.dir / "backend", {"r.js": "router.get('/api/x', h)"})
        self.scan(repo, api, stamp="s2")
        self.write_map(
            "frontend",
            [
                {"repo": str(repo), "page": "/a", "kind": "route", "label": "A", "value": "A", "file": "src/A.jsx:1"},
                {
                    "repo": str(repo),
                    "page": "/a",
                    "kind": "locator",
                    "label": "Save",
                    "value": "getByTestId('save')",
                    "file": "src/A.jsx:1",
                },
                {
                    "repo": str(repo),
                    "page": "/*",
                    "kind": "route",
                    "label": "Catchall",
                    "value": "C",
                    "file": "src/A.jsx:1",
                },
                {
                    "repo": str(repo),
                    "page": "/#/zones/:id",
                    "kind": "route",
                    "label": "Zone",
                    "value": "Z",
                    "file": "src/A.jsx:1",
                },
            ],
        )
        self.write_map(
            "backend",
            [
                {"repo": str(api), "page": "*", "kind": "api", "label": "GET /api/x", "value": "x", "file": "r.js:1"},
            ],
        )
        self.ingest_all()
        # 1. Stale build card still prints FROM CODE locators when LOCATORS (fresh) was skipped
        ingest.ingest(
            self.con,
            {
                "run_id": "r1",
                "build": "1.0",
                "pages": [{"route": "/a", "locators": [{"name": "Save", "locator": "getByTestId('save')"}]}],
            },
            "2026-01-01T00:00:00Z",
        )
        ingest.ingest(
            self.con, {"run_id": "r2", "build": "2.0", "pages": [{"route": "/other"}]}, "2026-01-02T00:00:00Z"
        )
        self.assertIn("getByTestId('save')", cards.card(self.con, "/a"))
        # 2. code('*') returns backend rows even when a '/*' frontend route exists
        self.assertTrue(codemap.code(self.con, "*").startswith("CODE MAP * "))
        # 3. find_page resolves SPA hash routes without a leading slash
        self.assertEqual(codemap.find_page(self.con, "#/zones/42")["route"], "/#/zones/:id")


if __name__ == "__main__":
    unittest.main()
