"""The code map on the page card (qa_sdet.codemap, cards): the FROM CODE block, `qa-mem search`, and bugs on other pages
that call the same endpoint."""

import shutil
import unittest

from support import FIX, CodeMapCase, cli, core, git, git_repo

from qa_sdet import cards, codemap, ingest, locators, memory


class Card(CodeMapCase):
    """The FROM CODE block of a page's card, and `qa-mem search`."""

    def test_card_block_is_compact_and_separate(self):
        self.scan(FIX / "frontend")
        rows = [{"page": "/form.html", "kind": "route", "label": "Speed zone", "value": "F", "file": "src/routes.js:4"}]
        rows += [
            {
                "page": "/form.html",
                "kind": "locator",
                "label": f"field {i:02}",
                "value": f"#f{i}",
                "file": "src/components/SpeedZoneForm.jsx:8",
            }
            for i in range(17)
        ]
        rows += [
            {
                "page": "/form.html",
                "kind": "rule",
                "label": "speed",
                "value": "min 0, max 130",
                "file": "src/components/SpeedZoneForm.jsx:8",
            }
        ]
        self.write_map("frontend", rows)
        self.ingest_all()
        c = cards.card(self.con, "speed zone")
        self.assertIn("NOTE: known from source code (or a link) only", c)
        self.assertNotIn("re-verify", c)
        self.assertIn("FROM CODE (hints from source, not requirements; unverified;", c)
        self.assertIn("speed: min 0, max 130", c)
        self.assertIn("+2 more", c)  # 17 locators, 15 shown
        self.assertNotIn("(from ", c.split("FROM CODE")[0])  # never shown as a stated requirement
        ingest.ingest(
            self.con,
            {
                "run_id": "r1",
                "build": "1.0",
                "pages": [{"route": "/form.html", "locators": [{"name": "field 00", "locator": "#f0"}]}],
            },
        )
        c = cards.card(self.con, "speed zone")
        self.assertIn("LOCATORS (fresh): field 00=#f0", c)
        self.assertNotIn("field 00=#f0;", c.split("FROM CODE")[1])  # confirmed: not repeated as a hint
        self.assertIn("+1 more", c)

    def test_rule_and_api_overflow_is_its_own_line_and_a_brief_card_prints_them_all(self):
        """Found by the perf plan: one `+N more` line summed locators, rules and endpoints, so an explorer ran
        `qa-mem code` for a rule it could not tell was missing. Rules and endpoints get their own overflow line (with
        `--kind rule,api`), and a card with no caps on rules and endpoints prints every one."""
        self.scan(FIX / "frontend")
        rows = [{"page": "/form.html", "kind": "route", "label": "Speed zone", "value": "F", "file": "src/routes.js:4"}]
        rows += [
            {
                "page": "/form.html",
                "kind": "locator",
                "label": f"field {i:02}",
                "value": f"#f{i}",
                "file": "src/components/SpeedZoneForm.jsx:8",
            }
            for i in range(17)
        ]
        rows += [
            {
                "page": "/form.html",
                "kind": "rule",
                "label": f"rule {i:02}",
                "value": "max 9",
                "file": "src/components/SpeedZoneForm.jsx:8",
            }
            for i in range(8)
        ]
        rows += [
            {
                "page": "/form.html",
                "kind": "api",
                "label": f"GET api/x{i}",
                "value": "load",
                "file": "src/components/SpeedZoneForm.jsx:8",
            }
            for i in range(5)
        ]
        self.write_map("frontend", rows)
        self.ingest_all()
        c = cards.card(self.con, "speed zone")
        self.assertIn("- (+2 more locators: qa-mem code '/form.html')", c)
        self.assertIn("- (+3 more rules and endpoints: qa-mem code '/form.html' --kind rule,api)", c)
        rules_in_code = lambda card: next(x for x in card.splitlines() if x.startswith("- rules in code: "))
        self.assertNotIn("rule 07", rules_in_code(c))
        full = cards.card(
            self.con, "speed zone", opts=cards.CardOpts(caps=codemap.Caps(codemap.Caps().locators, None, None))
        )
        self.assertIn("rule 07", rules_in_code(full))
        for i in range(8):
            self.assertIn(f"rule {i:02}: max 9", full)
        for i in range(5):
            self.assertIn(f"GET api/x{i}: load", full)
        self.assertIn("- (+2 more locators: qa-mem code '/form.html')", full)
        self.assertNotIn("more rules and endpoints", full)
        only = codemap.code(self.con, "/form.html", kinds={"rule", "api"})
        self.assertIn("[rule] rule 07 = max 9", only)
        self.assertIn("[api] GET api/x4 = load", only)
        self.assertNotIn("[locator]", only)
        self.assertNotIn("[route]", only)
        code, out, _ = cli("code", "/form.html", "--kind", "rule,api")
        self.assertEqual((code, out.strip()), (0, only))
        self.assertEqual(cli("code", "/form.html", "--kind", "rule,nope")[0], 2)

    def test_card_says_when_the_map_is_behind(self):
        repo = self.dir / "ui"
        shutil.copytree(FIX / "frontend" / "src", repo / "src")
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "one")
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {"page": "/form.html", "kind": "route", "label": "Speed zone", "value": "F", "file": "src/routes.js:4"},
                {
                    "page": "/form.html",
                    "kind": "rule",
                    "label": "speed",
                    "value": "max 130",
                    "file": "src/components/SpeedZoneForm.jsx:8",
                },
            ],
        )
        self.ingest_all()
        for i in range(2):
            (repo / f"n{i}.txt").write_text(str(i))
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", f"c{i}")
        self.assertIn("2 commits behind", cards.card(self.con, "/form.html"))

    def test_behind_note_covers_the_backend_rows_on_the_card(self):
        """the note named only the page's own repo, so a backend 3 commits on looked current beside its rules."""
        ui = git_repo(self.dir / "ui", {"src/routes.js": "const r = [{ path: '/zones', element: <Z/> }]\n"})
        api = git_repo(self.dir / "backend", {"routes/zones.js": "router.post('/api/zones', h)\n"})
        self.scan(ui, api)
        self.write_map(
            "frontend",
            [
                {"page": "/zones", "kind": "route", "label": "Zones", "value": "Z", "file": "src/routes.js:1"},
                {
                    "page": "/zones",
                    "kind": "api",
                    "label": "save",
                    "value": "POST /api/zones",
                    "file": "src/routes.js:1",
                },
            ],
        )
        self.write_map(
            "backend",
            [
                {
                    "page": "*",
                    "kind": "rule",
                    "label": "POST /api/zones speed",
                    "value": "max 130",
                    "file": "routes/zones.js:1",
                }
            ],
        )
        self.ingest_all()
        for i in range(3):
            (api / "routes/zones.js").write_text(f"// {i}\n")
            git(api, "commit", "-qam", f"c{i}")
        (ui / "src/routes.js").write_text("// x\n")
        git(ui, "commit", "-qam", "u")
        c = cards.card(self.con, "/zones")
        self.assertIn("POST /api/zones speed: max 130", c)
        self.assertRegex(c, r"backend [0-9a-f]{7}, 3 commits behind; ui [0-9a-f]{7}, 1 commits behind")
        self.assertIn("backend ", codemap.code(self.con, "/zones").splitlines()[0])

    def test_behind_note_clears_and_ignores_other_folders(self):
        mono = self.dir / "mono"
        git_repo(mono, {"web/src/routes.js": "export const routes = [{ path: '/z' }]", "api/r.js": "x"})
        web = mono / "web"
        self.scan(web)
        self.write_map(
            "frontend",
            [
                {"page": "/z", "kind": "route", "label": "Z", "value": "Z", "file": "src/routes.js:1"},
                {"page": "/z", "kind": "rule", "label": "z", "value": "max 3", "file": "src/routes.js:1"},
            ],
        )
        self.ingest_all()
        (mono / "api/r.js").write_text("y")  # a commit outside the mapped folder
        git(mono, "commit", "-qam", "api only")
        self.assertNotIn("behind", cards.card(self.con, "/z"))
        (web / "README.md").write_text("docs")  # inside the folder, but no mapped file changes
        git(mono, "add", "-A")
        git(mono, "commit", "-qm", "web docs")
        self.assertIn("1 commits behind", cards.card(self.con, "/z"))
        s = self.scan(web, stamp="s2")  # nothing to map: the scan settles it
        self.assertFalse(s["areas"]["frontend"]["needs_mapper"])
        self.assertNotIn("behind", cards.card(self.con, "/z"))

    def test_empty_map_tips(self):
        self.assertIn("tip: /qa-sdet:qa-init", cards.card(self.con, "closures"))
        self.assertIn("no code map yet", codemap.code(self.con))
        self.scan(FIX / "frontend")
        self.write_map(
            "frontend",
            [{"page": "/form.html", "kind": "route", "label": "Speed zone", "value": "F", "file": "src/routes.js:4"}],
        )
        self.ingest_all()
        self.assertNotIn("tip:", cards.card(self.con, "closures"))
        self.assertIn("/form.html  Speed zone", codemap.code(self.con))

    def test_route_params_meet_run_pages(self):
        repo = git_repo(self.dir / "ui", {"src/Detail.jsx": "<h1 data-testid='title'/>"})
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {
                    "page": "/incidents/:incidentId",
                    "kind": "locator",
                    "label": "Title",
                    "value": "getByTestId('title')",
                    "file": "src/Detail.jsx:1",
                }
            ],
        )
        self.ingest_all()
        ingest.ingest(self.con, {"run_id": "r1", "build": "1.0", "pages": [{"route": "/incidents/4521"}]})
        c = cards.card(self.con, "/incidents/4521")
        self.assertIn("Title=getByTestId('title')", c)  # one page: /incidents/:id
        for r in ("/zones/{zoneId}", "/zones/[id]", "/zones/<int:pk>", "/zones/42"):
            self.assertEqual(core.norm_route(r), "/zones/:id", r)

    def test_page_known_only_from_locators_has_a_card(self):
        repo = git_repo(
            self.dir / "e2e", {"pages/Zones.ts": "import { test } from '@playwright/test'; page.getByRole('row')"}
        )
        self.scan(repo)
        self.write_map(
            "tests",
            [
                {
                    "page": "/zones",
                    "kind": "locator",
                    "label": "Rows",
                    "value": "getByRole('row')",
                    "file": "pages/Zones.ts:1",
                }
            ],
        )
        self.ingest_all()
        self.assertIn("Rows=getByRole('row')", cards.card(self.con, "/zones"))

    def test_a_shell_routes_card_lists_what_was_confirmed_under_its_module_page(self):
        """Found in an audit: an older crawl saved its confirmations under the module page, and `qa-mem locators` on
        the shell route counted them (cards.confirmed_locators reads the page group), while the shell route's card
        listed the same locator under FROM CODE as unverified, without the frame it was confirmed in."""
        rows = [
            ("/zones", "route", "Zones", ""),
            ("/zones", "locator", "Msg", "#msg"),
            ("/shell/zones", "route", "Zones", "module zones at /zones"),
        ]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/Z.tsx:1", "/repo", "frontend", "t", "src/Z.tsx") for r in rows],
            )
        framed = "locator('#module').contentFrame().locator('#msg')"
        saved = lambda route, name, loc, ts: ingest.ingest(
            self.con,
            {"run_id": ts, "build": "1.0", "pages": [{"route": route, "locators": [{"name": name, "locator": loc}]}]},
            ts=ts,
        )
        saved("/zones", "Msg", framed, "2026-11-29T00:00:00Z")
        saved("/shell/zones", "Add", "getByRole('button')", "2026-11-29T01:00:00Z")
        self.assertIn(framed, locators.confirmed_locators(self.con, "/shell/zones")[0].values())
        card = cards.card(self.con, "/shell/zones")
        self.assertIn(f"Msg={framed}", card.split("FROM CODE")[0])
        self.assertNotIn("Msg=#msg", card)
        self.assertIn("FRAME: this page loads in a frame: put `locator('#module').contentFrame().`", card)
        ingest.ingest(self.con, {"run_id": "r9", "build": "2.0", "pages": [{"route": "/shell/zones"}]}, ts="2026-11-30")
        self.assertNotIn(framed, cards.card(self.con, "/shell/zones"))  # the module page was seen on 1.0 only

    def test_crawl_names_dont_break_lookup_by_code_name(self):
        repo = git_repo(self.dir / "ui", {"src/routes.js": "export const routes = [{ path: '/zones' }]"})
        self.scan(repo)
        self.write_map(
            "frontend",
            [{"page": "/zones", "kind": "route", "label": "Speed zones", "value": "Z", "file": "src/routes.js:1"}],
        )
        self.ingest_all()
        self.con.execute("UPDATE pages SET name='Traffic QA' WHERE route='/zones'")  # a crawl wrote document.title
        self.con.commit()
        self.assertEqual(codemap.find_page(self.con, "speed zones")["route"], "/zones")

    def test_search_lists_page_rows_before_backend_rows(self):
        repo = git_repo(self.dir / "ui", {"src/Z.jsx": "<input name='speed'/>"})
        api = git_repo(self.dir / "backend", {"r.js": "router.get('/x', h)"})
        self.scan(repo, api)
        self.write_map(
            "backend",
            [
                {
                    "repo": str(api),
                    "page": "*",
                    "kind": "rule",
                    "label": f"POST /r{i} speed",
                    "value": "max 130",
                    "file": "r.js:1",
                }
                for i in range(12)
            ],
        )
        self.write_map(
            "frontend",
            [
                {
                    "repo": str(repo),
                    "page": "/zones",
                    "kind": "rule",
                    "label": "speed",
                    "value": "max 130",
                    "file": "src/Z.jsx:1",
                }
            ],
        )
        self.ingest_all()
        self.assertTrue(memory.search(self.con, "speed").splitlines()[0].startswith("/zones [code:rule]"))

    def test_a_visit_with_an_unreadable_build_counts_as_a_visit(self):
        repo = git_repo(self.dir / "ui", {"src/routes.js": "export const routes = [{ path: '/map' }]"})
        self.scan(repo)
        self.write_map(
            "frontend", [{"page": "/map", "kind": "route", "label": "Map", "value": "M", "file": "src/routes.js:1"}]
        )
        self.ingest_all()
        ingest.ingest(self.con, {"run_id": "r1", "build": "", "pages": [{"route": "/map"}]})
        self.assertNotIn("no run has visited", cards.card(self.con, "/map"))


class FocusRanked(CodeMapCase):
    """Found by the memory audit: FROM CODE cut its locators at 15 in alphabetical order, so a page with 100+ `Add …`
    modal fields never showed the dialog a ticket was about. A focus (a charter, a ticket's cases) ranks the locators,
    rules and endpoints it names first, camelCase test ids included; a plain card keeps its alphabetical order."""

    def rows(self, page, kind, *pairs):
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (page,))
            for i, (label, value) in enumerate(pairs):
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, kind, label, value, f"src/T.jsx:{i}", "/repo", "frontend", core.now(), "src/T.jsx"),
                )

    @staticmethod
    def line(card, head):
        return next(x for x in card.splitlines() if x.startswith(head))[len(head) :].split("; ")

    def tasks_page(self):
        adds = [(f"Add item {i:03}", f"getByTestId('AddItemDialog-field{i:03}')") for i in range(120)]
        mine = [
            ("Status dropdown", "getByTestId('ActionDialog-dropdown')"),
            ("Name input", "getByTestId('TaskDialog-nameInput')"),
            ("Create", "getByTestId('TasksPage-createBtn')"),
        ]  # labels after `Add` in the alphabet: the test ids name the dialog
        self.rows("/tasks", "locator", *adds, *mine)

    def test_a_focus_puts_its_camel_case_locators_above_a_hundred_add_ones(self):
        self.tasks_page()
        tried = lambda card: self.line(card, "- locators to try: ")
        plain = cards.card(self.con, "/tasks")
        self.assertEqual(tried(plain), [f"Add item {i:03}=getByTestId('AddItemDialog-field{i:03}')" for i in range(15)])
        self.assertIn("- (+108 more locators: qa-mem code '/tasks')", plain)
        for focus in ("Action dialog dropdown", "action dropdown"):
            focused = tried(cards.card(self.con, "/tasks", focus=focus))
            self.assertEqual(focused[0], "Status dropdown=getByTestId('ActionDialog-dropdown')", focus)
            self.assertEqual(len(focused), 15)
        self.assertEqual(
            tried(cards.card(self.con, "/tasks", focus="task dialog"))[0],
            "Name input=getByTestId('TaskDialog-nameInput')",
        )
        self.assertEqual(
            tried(cards.card(self.con, "/tasks", focus="create tasks"))[0],
            "Create=getByTestId('TasksPage-createBtn')",
        )

    def test_a_brief_sets_the_caps(self):
        self.tasks_page()
        c = cards.card(self.con, "/tasks", focus="action dropdown", opts=cards.CardOpts(caps=codemap.Caps(locators=25)))
        self.assertEqual(len(self.line(c, "- locators to try: ")), 25)
        self.assertIn("- (+98 more locators: qa-mem code '/tasks')", c)

    def test_a_focus_ranks_rules_and_endpoints_too(self):
        self.rows("/tasks", "rule", *[(f"amount {i:02}", "max 9") for i in range(8)], ("dropdownChoice", "required"))
        self.rows("/tasks", "api", *[(f"GET api/a{i}", "load") for i in range(5)], ("POST api/actions", "save one"))
        plain = cards.card(self.con, "/tasks")
        self.assertNotIn("dropdownChoice", "; ".join(self.line(plain, "- rules in code: ")))
        self.assertNotIn("POST api/actions", "; ".join(self.line(plain, "- endpoints called: ")))
        focused = cards.card(self.con, "/tasks", focus="the dropdown choice of actions")
        self.assertEqual(self.line(focused, "- rules in code: ")[0], "dropdownChoice: required")
        self.assertEqual(self.line(focused, "- endpoints called: ")[0], "POST api/actions: save one")
        self.assertEqual(len(self.line(focused, "- rules in code: ")), 6)
        self.assertIn("- (+5 more rules and endpoints: qa-mem code '/tasks' --kind rule,api)", focused)
        caps = codemap.Caps(locators=25, rules=10, apis=6)
        brief = cards.card(self.con, "/tasks", focus="dropdown actions", opts=cards.CardOpts(caps=caps))
        self.assertEqual(
            (len(self.line(brief, "- rules in code: ")), len(self.line(brief, "- endpoints called: "))), (9, 6)
        )
        self.assertNotIn("more rules and endpoints", brief)

    def test_a_focus_word_matches_camel_kebab_and_snake_case_and_filler_matches_nothing(self):
        self.tasks_page()
        self.rows("/tasks", "locator", ("Save", "getByTestId('HTMLEditor_save')"))
        tried = lambda focus: self.line(cards.card(self.con, "/tasks", focus=focus), "- locators to try: ")
        self.assertEqual(tried("html editor saves")[0], "Save=getByTestId('HTMLEditor_save')")
        self.assertEqual(tried("the Tasks should show Dialogs of")[0], "Name input=getByTestId('TaskDialog-nameInput')")
        self.assertEqual(tried("the should show of"), self.line(cards.card(self.con, "/tasks"), "- locators to try: "))


class SharedEndpoints(CodeMapCase):
    """Bugs on other pages that call the same endpoint: one backend bug stays one record, re-checked on each page."""

    SECTION = "BUGS ON PAGES SHARING AN ENDPOINT"

    def calls(self, page, *values):
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (page,))
            for i, v in enumerate(values):
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        page,
                        "api",
                        f"call {i}",
                        v,
                        f"src{page}.jsx:{i}",
                        "/repo",
                        "frontend",
                        core.now(),
                        f"src{page}.jsx",
                    ),
                )

    def bug(self, page, symptom, status="OPEN"):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{page}-{symptom}",
                "build": "1",
                "pages": [{"route": page}],
                "bugs": [
                    {
                        "route": page,
                        "title": symptom,
                        "symptom": symptom,
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                    }
                ],
            },
        )
        h = core.bug_hash(page, symptom)
        with self.con:
            self.con.execute("UPDATE bugs SET status=? WHERE hash=?", (status, h))
        return h

    def shared(self, route):
        card = cards.card(self.con, route)
        return card.split(self.SECTION, 1)[1] if self.SECTION in card else ""

    def test_card_shows_a_bug_from_a_page_calling_the_same_endpoint(self):
        self.calls("/zones/new", "POST /api/zones")
        self.calls("/zones/:id", "POST /api/zones", "GET /api/zones/:id")
        h = self.bug("/zones/new", "server accepts speed 131")
        self.assertIn(h, self.shared("/zones/:id"))
        self.assertIn("/zones/new", self.shared("/zones/:id"))
        self.assertEqual(self.shared("/zones/new"), "")  # its own bug is under KNOWN BUGS, not here

    def test_other_methods_and_endpoints_are_not_shared(self):
        self.calls("/zones/new", "POST /api/zones")
        self.calls("/zones", "GET /api/zones")
        self.calls("/incidents", "GET /api/incidents")
        self.bug("/zones/new", "server accepts speed 131")
        self.assertEqual(self.shared("/zones"), "")
        self.assertEqual(self.shared("/incidents"), "")
        self.assertEqual(codemap.sharing_pages(self.con, "*"), [])
        self.assertEqual(codemap.sharing_pages(self.con, "/nowhere"), [])

    def test_a_plain_fetch_is_a_get_and_shares_only_with_gets(self):
        self.calls("/zones", "fetch(`${API}/zones`)")
        self.calls("/zones/admin", "DELETE /api/zones")
        self.calls("/zones/report", "GET /api/zones")
        self.bug("/zones/admin", "purge deletes every zone")
        self.assertEqual(codemap.sharing_pages(self.con, "/zones"), ["/zones/report"])
        self.assertEqual(self.shared("/zones"), "")

    def test_an_endpoint_most_pages_call_links_nothing(self):
        for i in range(7):
            self.calls(f"/p{i}", "GET /api/me")
        self.bug("/p0", "profile call fails")
        self.assertEqual(self.shared("/p1"), "")

    def endpoint_bug(self, page, symptom, endpoint, title=None):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{page}-{symptom}",
                "build": "1",
                "pages": [{"route": page}],
                "bugs": [
                    {
                        "route": page,
                        "title": title or symptom,
                        "symptom": symptom,
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                        "endpoint": endpoint,
                    }
                ],
            },
        )
        return core.bug_hash(page, symptom)

    def test_a_bug_on_an_endpoint_most_pages_call_reaches_every_caller(self):  # APP_WIDE_CALLERS hid it
        for i in range(8):
            self.calls(f"/p{i}", "GET /api/corridors")
        self.calls("/detours", "fetch('/api/corridors')")
        h = self.endpoint_bug("/p0", "corridors list empty on 500", "GET /api/corridors")
        self.assertIn(h, self.shared("/detours"))
        self.assertIn("GET api/corridors", self.shared("/detours"))

    def test_an_unscoped_graphql_bug_does_not_reach_every_graphql_page(self):
        """Found by the memory audit: every call of a GraphQL app is `POST /graphql`, so one bug recorded on it showed on
        every page. An endpoint that carries many operations links no more pages than sharing_pages does."""
        for i in range(8):
            self.calls(f"/p{i}", "POST /graphql")
        h = self.endpoint_bug("/p0", "notes list empty on 500", "POST /graphql")
        for i in range(1, 8):
            self.assertNotIn(h, self.shared(f"/p{i}"), i)
        for i in range(3):  # a small app's few callers still share it
            self.calls(f"/s{i}", "POST /api/gql")
        h = self.endpoint_bug("/s0", "shift list empty on 500", "POST /api/gql")
        self.assertIn(h, self.shared("/s1"))

    def test_a_graphql_bug_named_by_its_operation_reaches_only_that_operations_callers(self):
        self.calls("/notes", "POST /graphql#SaveNote")
        self.calls("/notes/:id", "POST /api/graphql#SaveNote", "POST /graphql#GetNote")
        for i in range(7):
            self.calls(f"/p{i}", "POST /graphql#GetUsers", "POST /graphql")
        h = self.endpoint_bug("/notes", "note text lost on save", "POST /graphql#SaveNote")
        self.assertEqual(
            self.con.execute("SELECT endpoint FROM bugs WHERE hash=?", (h,)).fetchone()[0], "POST graphql#savenote"
        )
        self.assertIn(h, self.shared("/notes/:id"))
        self.assertIn("endpoint POST graphql#savenote", self.shared("/notes/:id"))
        for i in range(7):
            self.assertNotIn(h, self.shared(f"/p{i}"), i)

    def test_a_graphql_operation_is_part_of_the_endpoint(self):
        self.assertEqual(codemap.api_ref("POST /graphql#SaveNote"), ("POST", "graphql#savenote"))
        self.assertEqual(codemap.api_ref("POST /api/graphql#SaveNote"), ("POST", "api/graphql#savenote"))
        self.assertEqual(codemap.api_ref("POST https://qa.example.com/gql#GetUsers"), ("POST", "gql#getusers"))
        self.assertEqual(codemap.api_ref("GET /app#/zones"), ("GET", "app"))  # an SPA route, not an operation
        self.assertEqual(codemap.api_ref("POST /rpc#!/x"), ("POST", "rpc"))
        self.assertEqual(codemap.api_ref("GET /api/docs#intro"), ("GET", "api/docs"))  # an anchor the server never sees
        self.assertEqual(codemap.endpoint_tail("api/graphql#savenote"), "graphql#savenote")
        self.assertTrue(codemap.same_call(("POST", "api/graphql#savenote"), ("POST", "graphql#savenote")))
        self.assertFalse(codemap.same_call(("POST", "graphql#savenote"), ("POST", "graphql#getusers")))
        self.assertFalse(codemap.same_call(("POST", "graphql#savenote"), ("POST", "graphql")))
        for path in ("graphql", "api/graphql", "gql", "api/v1/rpc"):
            self.assertTrue(codemap.is_multiplex_endpoint(path), path)
        for path in ("graphql#savenote", "api/zones", "graphqlx", "api/rpc/:id", ""):
            self.assertFalse(codemap.is_multiplex_endpoint(path), path)

    def test_an_endpoint_bug_does_not_leak_to_pages_that_share_another_call(self):  # a CSS bug rode on a shared GET
        self.calls("/zones/new", "POST /api/zones", "GET /api/units")
        self.calls("/closures", "GET /api/units")
        h = self.endpoint_bug("/zones/new", "speed 131 saved", "POST /api/zones")
        self.assertNotIn(h, self.shared("/closures"))

    def test_a_bug_sighted_on_this_page_is_known_here(self):
        self.calls("/zones/new", "POST /api/zones")
        h = self.endpoint_bug("/zones/new", "speed 131 saved", "POST /api/zones")
        ingest.ingest(
            self.con,
            {
                "run_id": "r-edit",
                "build": "1",
                "pages": [{"route": "/zones/:id"}],
                "bugs": [{"route": "/zones/:id", "title": "x", "hash": h}],
            },
        )
        known = cards.card(self.con, "/zones/:id").split("KNOWN BUGS", 1)[1]
        self.assertIn(h, known)
        self.assertEqual(
            self.con.execute("SELECT page FROM sightings WHERE run_id='r-edit'").fetchone()[0], "/zones/:id"
        )

    def test_fixed_bugs_show_and_invalid_ones_do_not(self):
        self.calls("/zones/new", "POST /api/zones")
        self.calls("/zones/:id", "POST /api/zones")
        fixed, invalid = (
            self.bug("/zones/new", "speed 131 saved", "FIXED"),
            self.bug("/zones/new", "label typo", "INVALID"),
        )
        self.assertIn(fixed, self.shared("/zones/:id"))
        self.assertNotIn(invalid, self.shared("/zones/:id"))

    def test_a_sighting_on_the_other_page_stays_one_bug(self):
        self.calls("/zones/new", "POST /api/zones")
        self.calls("/zones/:id", "POST /api/zones")
        h = self.bug("/zones/new", "server accepts speed 131")
        ingest.ingest(
            self.con,
            {
                "run_id": "r-edit",
                "build": "1",
                "pages": [{"route": "/zones/:id"}],
                "bugs": [
                    {
                        "route": "/zones/4521",
                        "title": "Server accepts speed 131 on edit",
                        "hash": h,
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                    }
                ],
            },
        )
        rows = self.con.execute("SELECT hash, page, seen_count FROM bugs").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(h, "/zones/new", 2)])


if __name__ == "__main__":
    unittest.main()
