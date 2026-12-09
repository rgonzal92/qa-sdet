"""`qa-mem consumers`, the consumer finder's frontend walk (ADR 0014): from the files and identifiers a change touches, up
through their importers to the route files, with every spot it could not follow. On the agency-label fixture (its
answer key, tests/fixture-impact/expected-impact.json) and on small repos made here."""

import json
import os
import subprocess
import time
from pathlib import Path
from unittest import mock

import report_invariants

from support import PLAN1_ANSWERED, ROOT, RUN1, Base, Rendering, cli, done, git, git_repo, section

from qa_sdet import core, report, run_folder

APP = ROOT / "tests/fixture-impact/app"  # the traced source; the answer key sits outside it
KEY = json.loads((ROOT / "tests/fixture-impact/expected-impact.json").read_text())
SEEDS = ("frontend/src/state/terms.jsx", "frontend/src/format/patternLabel.js")  # the shared context, the formatter


def walk(case, *args):
    """The command's JSON, after checking it exited 0 with nothing on stderr."""
    code, out, err = cli("consumers", *args)
    case.assertEqual((code, err), (0, ""))
    return json.loads(out)


class FixtureWalk(Base):
    """The agency-label ticket: its change reaches three pages through a shared component behind a barrel alias, a
    context and a formatter, never the pages that share only a generic table or the word "pattern"."""

    def setUp(self):
        super().setUp()
        self.found = walk(self, *SEEDS, "--repo", str(APP))
        self.routes = {r["route"]: r for r in self.found["routes"]}

    def test_it_reaches_every_route_a_frontend_import_chain_leads_to(self):
        frontend = {loc["route"] for loc in KEY["locations"] if loc["id"] != "L5"}  # L5: the backend export (#6)
        self.assertEqual(frontend, {"/agency/signals.html", "/agency/intersection.html", "/agency/schedule.html"})
        self.assertLessEqual(frontend, set(self.routes))
        self.assertLessEqual(set(self.routes), frontend | set(KEY["acceptable_routes"]))

    def test_it_never_reaches_a_page_that_shares_only_a_primitive_or_a_word(self):
        for page in KEY["not_affected"]:
            with self.subTest(page["route"]):
                self.assertNotIn(page["route"], self.routes)

    def test_each_route_names_its_component_file_and_the_chain_from_the_seed(self):
        signals, schedule = self.routes["/agency/signals.html"], self.routes["/agency/schedule.html"]
        self.assertEqual((signals["component"], signals["file"]), ("SignalList", "frontend/src/pages/SignalList.jsx"))
        self.assertEqual(  # through the shared component, renamed by the barrel
            signals["chain"],
            [
                "frontend/src/state/terms.jsx",
                "frontend/src/components/TimingBadge.jsx",
                "frontend/src/components/index.js",
                "frontend/src/pages/SignalList.jsx",
            ],
        )
        self.assertEqual(schedule["chain"], ["frontend/src/state/terms.jsx", "frontend/src/pages/ScheduleView.jsx"])
        self.assertEqual(  # through the formatter
            self.routes["/agency/intersection.html"]["chain"][:2],
            ["frontend/src/format/patternLabel.js", "frontend/src/components/PatternSelect.jsx"],
        )

    def test_the_variable_built_import_is_reported_unresolved_not_dropped(self):
        spots = {(u["kind"], u["file"]): u for u in self.found["unresolved"]}
        dynamic = spots[("dynamic-import", "frontend/src/pages/ReportsPage.jsx")]
        self.assertEqual((dynamic["line"], dynamic["may_load"]), (6, ["frontend/src/widgets/summary.js"]))
        self.assertIn("${name}", dynamic["text"])
        dead_end = spots[("no-route", "frontend/src/widgets/summary.js")]
        self.assertEqual(dead_end["chain"], ["frontend/src/state/terms.jsx", "frontend/src/widgets/summary.js"])
        self.assertNotIn("/agency/reports.html", self.routes)  # a guess is no chain

    def test_the_app_shell_stops_the_climb_without_counting_as_a_gap(self):
        self.assertEqual([s["file"] for s in self.found["shells"]], ["frontend/src/main.js"])
        self.assertNotIn("frontend/src/main.js", {u["file"] for u in self.found["unresolved"]})
        self.assertEqual(self.found["routers"], ["frontend/src/routes.js"])

    def test_the_same_seeds_give_the_same_output_every_time(self):
        again = walk(self, *reversed(SEEDS), "--repo", str(APP))
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(self.found, sort_keys=True))


HANDLER = "backend/routes/agencySettings.js"  # the backend handler that saves the agency label
CLIENT = "frontend/src/api/agencySettings.js"  # the frontend calls to it, through request('agency-settings')


def map_rows(repo, *rows):
    """Code-map rows (page, kind, label, value, file) of `repo` in the memory DB, as the mappers write them."""
    con = core.connect()
    with con:
        for page, kind, label, value, file in rows:
            area = "backend" if page == "*" else "frontend"
            con.execute(
                "INSERT INTO codemap(page, kind, label, value, file, repo, area, src) VALUES (?,?,?,?,?,?,?,?)",
                (page, kind, label, value, file, str(repo.resolve()), area, file.split(":")[0]),
            )
    con.close()


class EndpointBridge(Base):
    """A backend handler as the seed crosses to the frontend files that call its endpoints (the code map's matched
    calls, or a frontend string naming the endpoint's path), and the walk climbs on from them; an endpoint nothing
    calls is unresolved."""

    BACKEND = (  # the backend mapper's rows for the handler
        ("*", "api", "GET /api/agency-settings", "the agency's settings", f"{HANDLER}:6"),
        ("*", "api", "PUT /api/agency-settings", "save the agency's settings (admin only)", f"{HANDLER}:8"),
    )
    GET_CALL = ("/agency/settings.html", "api", "load settings", "GET /api/agency-settings", f"{CLIENT}:3")
    PUT_CALL = ("/agency/settings.html", "api", "save settings", "PUT /api/agency-settings", f"{CLIENT}:5")

    def test_the_handler_reaches_the_pages_that_read_what_it_saves_through_the_code_maps_matched_calls(self):
        map_rows(APP, *self.BACKEND, self.GET_CALL, self.PUT_CALL)
        found = walk(self, HANDLER, "--repo", str(APP))
        routes = {r["route"]: r for r in found["routes"]}
        frontend = {loc["route"] for loc in KEY["locations"] if loc["id"] != "L5"}  # L5: the export's own handler
        self.assertLessEqual(frontend | {KEY["origin"]["route"]}, set(routes))
        self.assertLessEqual(set(routes), frontend | {KEY["origin"]["route"]} | set(KEY["acceptable_routes"]))
        self.assertEqual(
            routes["/agency/settings.html"]["chain"], [HANDLER, CLIENT, "frontend/src/pages/AgencySettings.jsx"]
        )
        self.assertEqual(
            routes["/agency/schedule.html"]["chain"],
            [HANDLER, CLIENT, "frontend/src/state/settingsStore.js", "frontend/src/state/terms.jsx",
             "frontend/src/pages/ScheduleView.jsx"],
        )  # fmt: skip
        self.assertEqual(
            found["endpoints"],
            [
                {"endpoint": "GET /api/agency-settings", "file": HANDLER, "line": 6, "callers": [CLIENT]},
                {"endpoint": "PUT /api/agency-settings", "file": HANDLER, "line": 8, "callers": [CLIENT]},
            ],
        )
        self.assertEqual(  # the handler is no dead end: it crossed
            [u for u in found["unresolved"] if u["file"] == HANDLER], []
        )

    def test_an_endpoint_the_code_map_cannot_match_is_unresolved(self):
        map_rows(APP, *self.BACKEND, self.PUT_CALL)  # no frontend call to the GET in the map
        found = walk(self, HANDLER, "--repo", str(APP))
        self.assertEqual([e["callers"] for e in found["endpoints"]], [[], [CLIENT]])
        spots = [u for u in found["unresolved"] if u["kind"] == "endpoint"]
        self.assertEqual(
            [(u["file"], u["line"], u["endpoint"]) for u in spots], [(HANDLER, 6, "GET /api/agency-settings")]
        )
        self.assertIn("GET /api/agency-settings", spots[0]["text"])
        self.assertIn("/agency/signals.html", {r["route"] for r in found["routes"]})  # the PUT still crossed

    def test_with_no_code_map_the_handlers_own_routes_are_read_and_unmatched_ones_are_unresolved(self):
        found = walk(self, HANDLER, "--repo", str(APP))  # request('agency-settings') names no URL path
        self.assertEqual(
            [(e["endpoint"], e["line"], e["callers"]) for e in found["endpoints"]],
            [("GET /api/agency-settings", 6, []), ("PUT /api/agency-settings", 8, [])],
        )
        spots = [u for u in found["unresolved"] if u["file"] == HANDLER]
        self.assertEqual([(u["kind"], u["line"]) for u in spots], [("endpoint", 6), ("endpoint", 8)])
        self.assertIn("/qa-sdet:qa-init", spots[0]["text"])  # no code map: says how to get one
        self.assertEqual(found["routes"], [])

    def test_a_link_naming_the_whole_path_crosses_to_the_page_that_triggers_the_export(self):
        found = walk(self, "backend/routes/exports.js", "--repo", str(APP))  # L5: href={`/api/exports/timing.csv?...`}
        reports = next(loc for loc in KEY["locations"] if loc["id"] == "L5")
        self.assertEqual(
            [(r["route"], r["chain"]) for r in found["routes"]],
            [(reports["route"], ["backend/routes/exports.js", "frontend/src/pages/ReportsPage.jsx"])],
        )
        self.assertEqual(found["unresolved"], [])

    def test_a_service_crosses_through_the_handlers_that_require_it(self):
        found = walk(self, "backend/services/exportService.js", "--repo", str(APP))
        reports = next(loc for loc in KEY["locations"] if loc["id"] == "L5")
        self.assertEqual(
            [(r["route"], r["chain"]) for r in found["routes"]],
            [
                (
                    reports["route"],
                    ["backend/services/exportService.js", "backend/routes/exports.js",
                     "frontend/src/pages/ReportsPage.jsx"],
                )
            ],
        )  # fmt: skip
        self.assertEqual(
            [(e["endpoint"], e["file"], e["callers"]) for e in found["endpoints"]],
            [("GET /api/exports/timing.csv", "backend/routes/exports.js", ["frontend/src/pages/ReportsPage.jsx"])],
        )
        self.assertEqual(found["unresolved"], [])  # the handler crossed: no dead end

    def test_the_tickets_changed_files_reach_every_affected_location(self):
        map_rows(APP, *self.BACKEND, self.GET_CALL, self.PUT_CALL)
        found = walk(self, *KEY["origin"]["change_files"], "--repo", str(APP))
        expected = {loc["route"] for loc in KEY["locations"]} | {KEY["origin"]["route"]}
        self.assertLessEqual(expected, {r["route"] for r in found["routes"]})
        self.assertLessEqual({r["route"] for r in found["routes"]}, expected | set(KEY["acceptable_routes"]))

    def test_a_frontend_string_naming_the_path_crosses_without_a_code_map(self):
        web = self.t / "web"
        web.mkdir()
        git_repo(
            web,
            {
                "server/routes/zones.js": "const router = require('express').Router();\n"
                "router.get('/api/zones', (req, res) => res.json(list()));\n"
                "router.post('/api/zones', (req, res) => res.json(add(req.body)));\n"
                "router.delete('/api/limits/:id', (req, res) => res.end());\nmodule.exports = router;\n",
                "src/routes.js": "export const routes = [\n  { path: '/zones', component: 'ZoneList' },\n"
                "  { path: '/admin', component: 'Admin' },\n];\n",
                "src/ZoneList.jsx": "import { zones } from './api';\nexport function ZoneList() { return zones(); }\n",
                "src/Admin.jsx": "export function Admin() { return fetch('/api/admin/zones'); }\n",
                "src/api.js": "export const zones = () => fetch(`${BASE}/zones?page=1`);\n"
                "export const addZone = z => fetch('/api/zones', { method: 'PUT', body: z });\n",
            },
        )
        found = walk(self, "server/routes/zones.js", "--repo", str(web))
        self.assertEqual(  # api/admin/zones is another resource; a PUT is no POST
            {r["route"]: r["chain"] for r in found["routes"]},
            {"/zones": ["server/routes/zones.js", "src/api.js", "src/ZoneList.jsx"]},
        )
        self.assertEqual(
            [(e["endpoint"], e["callers"]) for e in found["endpoints"]],
            [("GET /api/zones", ["src/api.js"]), ("POST /api/zones", []), ("DELETE /api/limits/:id", [])],
        )
        self.assertEqual(
            [(u["kind"], u["file"], u["line"]) for u in found["unresolved"]],
            [("endpoint", "server/routes/zones.js", 3), ("endpoint", "server/routes/zones.js", 4)],
        )

    def test_a_handler_that_defines_its_route_on_v1_crosses_to_its_frontend_callers(self):
        """#48: `v1` is an express-style receiver for the consumer finder too, as it is a server signal for the
        scanner (source_files.EXPRESS_RECEIVERS)."""
        web = self.t / "web"
        web.mkdir()
        git_repo(
            web,
            {
                "api/zones.js": "const v1 = require('express').Router();\n"
                "v1.get('/api/v1/zones', (req, res) => res.json([]));\nmodule.exports = v1;\n",
                "src/routes.js": "export const routes = [{ path: '/zones', component: 'ZoneList' }];\n",
                "src/ZoneList.jsx": "export function ZoneList() { return fetch('/api/v1/zones'); }\n",
            },
        )
        found = walk(self, "api/zones.js", "--repo", str(web))
        self.assertEqual(
            {r["route"]: r["chain"] for r in found["routes"]}, {"/zones": ["api/zones.js", "src/ZoneList.jsx"]}
        )
        self.assertEqual(
            [(e["endpoint"], e["line"], e["callers"]) for e in found["endpoints"]],
            [("GET /api/v1/zones", 2, ["src/ZoneList.jsx"])],
        )
        self.assertEqual(found["unresolved"], [])


SPA = {  # a React app: a path alias, a barrel, a namespace import, a lazy route and a <Route> router
    "tsconfig.json": '{\n  // the alias the app imports through\n  "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]},},\n}',
    "package.json": '{"dependencies": {"react": "18", "react-router-dom": "6"}}',
    "src/main.tsx": "import { AppRoutes } from './AppRoutes';\nrender(<AppRoutes />);\n",
    "src/AppRoutes.tsx": (
        "import { Route, Routes } from 'react-router-dom';\n"
        "import { lazy } from 'react';\n"
        "import { Home, Stats } from '@/pages';\n"
        "const Zones = lazy(() => import('./pages/Zones'));\n"
        "export const AppRoutes = () => (\n  <Routes>\n"
        '    <Route path="/" element={<Home />} />\n'
        '    <Route path="/stats" element={<Stats />} />\n'
        '    <Route path="/zones" element={<Zones />} />\n'
        "  </Routes>\n);\n"
    ),
    "src/pages/index.ts": "export { Home } from './Home';\nexport { Stats } from './Stats';\n",
    "src/pages/Home.tsx": "import { Table } from '@/ui';\nexport function Home() { return <Table />; }\n",
    "src/pages/Stats.tsx": "import * as ui from '@/ui';\nexport function Stats() { return <ui.Table />; }\n",
    "src/pages/Zones.tsx": "export default function Zones() { return import('../lib/limits').then(m => m.max); }\n",
    "src/ui/index.ts": "export { Table } from './Table';\nexport { Badge as Pill } from './Badge';\n",
    "src/ui/Table.tsx": "export const Table = () => <table />;\n",
    "src/ui/Badge.tsx": "// import { limit } from '../lib/limits';  (not any more)\nexport const Badge = () => <span />;\n",
    "src/lib/limits.ts": "export const max = 130;\n",
    "src/ui/Badge.test.tsx": "import { Badge } from './Badge';\n",
}


class LongLines(Base):
    """#194: the string scan is linear in a line's length: a generated one-line constants file took a minute."""

    def test_a_long_line_of_strings_is_read_at_once_with_each_call(self):
        from qa_sdet import consumers

        app = self.t / "app"
        paths = ", ".join(f"p{i}: '/area/x{i}/y'" for i in range(8000))
        long_name = "client" + "X" * 300  # a callee longer than any window before its string
        calls = f"api.get('/api/a/' + id); http.post<Row[]>('/api/b', b); {long_name}.put('/api/c');"
        git_repo(
            app, {"src/paths.ts": f"export const PATHS = {{ {paths} }}; export const run = () => {{ {calls} }};\n"}
        )
        idx = consumers.Index([str(app)])
        started = time.monotonic()
        found = consumers._string_calls_at(idx)
        self.assertLess(time.monotonic() - started, 5)  # 8,000 strings: 71 s before
        self.assertEqual(len(found), 8003)
        self.assertEqual(
            [(ref, call) for _, ref, call, _ in found[-3:]],
            [(("GET", "api/a/:id"), True), (("POST", "api/b"), True), (("PUT", "api/c"), True)],
        )


class SmallRepos(Base):
    """The walk on repos made here: what it follows, what it stops at, and what it reports it could not follow."""

    def repo(self, files, name="web"):
        (self.t / name).mkdir()
        return git_repo(self.t / name, files)

    def routes(self, found):
        return {r["route"]: r["chain"] for r in found["routes"]}

    def test_a_barrel_passes_on_only_the_names_it_re_exports(self):
        web = self.repo(SPA)
        found = walk(self, "src/ui/Badge.tsx", "--repo", str(web))  # Home imports only Table; Stats the whole barrel
        self.assertEqual(self.routes(found), {"/stats": ["src/ui/Badge.tsx", "src/ui/index.ts", "src/pages/Stats.tsx"]})
        (web / "src/pages/Stats.tsx").write_text(
            "import { Table } from '@/ui';\nexport const Stats = () => <Table />;\n"
        )
        found = walk(self, "src/ui/Badge.tsx", "--repo", str(web))
        self.assertEqual(found["routes"], [])
        self.assertEqual(  # nothing imports the Pill; its test and an import in a comment are no importers
            [(u["kind"], u["file"]) for u in found["unresolved"]], [("no-route", "src/ui/index.ts")]
        )

    def test_each_package_json_is_read_once_a_walk(self):  # it was read again for every package import
        from qa_sdet import consumers

        with mock.patch.object(consumers, "_json", wraps=consumers._json) as read:
            walk(self, "src/ui/Table.tsx", "--repo", str(self.repo(SPA)))  # react and react-router-dom, from src/
        self.assertEqual([c.args[0].endswith("package.json") for c in read.call_args_list].count(True), 1)

    def test_an_alias_a_namespace_import_and_a_lazy_route_are_followed(self):
        found = walk(self, "src/ui/Table.tsx", "--repo", str(self.repo(SPA)))
        self.assertEqual(
            self.routes(found),
            {
                "/": ["src/ui/Table.tsx", "src/ui/index.ts", "src/pages/Home.tsx"],
                "/stats": ["src/ui/Table.tsx", "src/ui/index.ts", "src/pages/Stats.tsx"],
            },
        )
        self.assertEqual(found["routers"], ["src/AppRoutes.tsx"])
        self.assertEqual(found["unresolved"], [])
        lazy = walk(self, "src/lib/limits.ts", "--repo", str(self.t / "web"))  # a literal dynamic import is an import
        self.assertEqual(self.routes(lazy), {"/zones": ["src/lib/limits.ts", "src/pages/Zones.tsx"]})
        self.assertEqual(lazy["routes"][0]["component"], "Zones")

    def test_an_identifier_starts_from_the_file_that_exports_it(self):
        found = walk(self, "Table", "--repo", str(self.repo(SPA)))
        self.assertEqual(found["seeds"], [{"seed": "Table", "files": ["src/ui/Table.tsx"]}])
        self.assertEqual(sorted(self.routes(found)), ["/", "/stats"])

    def test_files_that_export_star_each_other_export_both_names_whichever_is_asked_first(self):
        from qa_sdet import consumers

        web = self.repo(
            {
                "src/a.ts": "export * from './b';\nexport const a = 1;\n",
                "src/b.ts": "export * from './a';\nexport const b = 1;\n",
            }
        )
        a, b = str(web / "src/a.ts"), str(web / "src/b.ts")
        for order in ((a, b), (b, a)):
            idx = consumers.Index([str(web)])
            self.assertEqual([idx.exported(f) for f in order], [{"a", "b"}, {"a", "b"}])

    def test_a_commonjs_file_two_barrels_export_star_reaches_the_pages_behind_both(self):
        files = {
            **SPA,
            "src/lib/legacy.js": "function helper() {}\nmodule.exports = { helper };\n",
            "src/lib/index.ts": "export * from './legacy';\n",
            "src/ui/index.ts": SPA["src/ui/index.ts"] + "export * from '../lib/legacy';\n",
            "src/pages/Zones.tsx": "import { helper } from '../lib';\nexport default function Zones() { helper(); }\n",
        }
        found = walk(self, "src/lib/legacy.js", "--repo", str(self.repo(files)))  # module.exports: every name passes
        self.assertEqual(sorted(self.routes(found)), ["/", "/stats", "/zones"])

    def test_an_alias_it_cannot_resolve_is_unresolved_when_it_may_name_a_reached_file(self):
        files = {
            **SPA,
            "src/pages/Home.tsx": "import { Table } from '~ui/Table';\nimport x from 'left-pad';\n"
            "export function Home() { return <Table />; }\n",
        }
        found = walk(self, "src/ui/Table.tsx", "--repo", str(self.repo(files)))
        self.assertNotIn("/", self.routes(found))
        alias = [u for u in found["unresolved"] if u["kind"] == "alias"]
        self.assertEqual(  # left-pad names no reached file: a package, not a gap
            [(u["file"], u["line"], u["spec"], u["may_load"]) for u in alias],
            [("src/pages/Home.tsx", 1, "~ui/Table", ["src/ui/Table.tsx"])],
        )

    def test_a_vue_router_names_lazily_imported_single_file_components(self):
        files = {
            "src/main.js": "import { createApp } from 'vue';\nimport router from './router';\ncreateApp(App).use(router);\n",
            "src/router/index.js": "import { createRouter } from 'vue-router';\nexport default createRouter({ routes: [\n"
            "  { path: '/zones', component: () => import('../views/ZoneList.vue') },\n"
            "  { path: '/about', component: About },\n]});\nimport About from '../views/About.vue';\n",
            "src/views/ZoneList.vue": "<template><p>Don't {{ label }}</p></template>\n"
            "<script setup>\nimport { useLabel } from '../composables/useLabel';\nconst label = useLabel();\n</script>\n",
            "src/views/About.vue": "<template><p>About</p></template>\n",
            "src/composables/useLabel.js": "export const useLabel = () => 'Zone';\n",
        }
        found = walk(self, "src/composables/useLabel.js", "--repo", str(self.repo(files)))
        self.assertEqual(
            found["routes"],
            [
                {
                    "route": "/zones",
                    "component": "ZoneList",
                    "file": "src/views/ZoneList.vue",
                    "chain": ["src/composables/useLabel.js", "src/views/ZoneList.vue"],
                }
            ],
        )
        self.assertEqual(found["unresolved"], [])

    def test_nested_route_tags_join_their_parent_paths(self):
        """Found on a real app: a print router nests <Route> tags, and the finder named `:reportId` a route."""
        files = {
            "src/printRoutes.tsx": "import Layout from './Layout';\nimport Report from './Report';\n"
            "import Temp from './Temp';\nexport const PrintRoutes = () => (\n  <Routes>\n"
            '    <Route path="/print" element={<Layout title={"a > b"} />}>\n'
            '      <Route path=":reportId" element={<Report />} />\n'
            '      <Route path="temporary/:reportId" element={<Temp />} />\n'
            "    </Route>\n"
            '    <Route path="/other" element={<Layout />} />\n'
            "  </Routes>\n);\n",
            "src/Layout.tsx": "export default function Layout() { return null; }\n",
            "src/Report.tsx": "import { unit } from './unit';\nexport default function Report() { return unit; }\n",
            "src/Temp.tsx": "import { unit } from './unit';\nexport default function Temp() { return unit; }\n",
            "src/unit.ts": "export const unit = 'mm';\n",
        }
        found = walk(self, "src/unit.ts", "--repo", str(self.repo(files)))
        self.assertEqual([r["route"] for r in found["routes"]], ["/print/:reportId", "/print/temporary/:reportId"])

    def test_a_page_chooser_with_no_router_library_is_a_discovery_gap(self):
        """Found on a real app: a hand-written router picks its page on hashchange from an object map; the finder
        named no route and said nothing about why. It is now one gap: the plan finds those pages from the source."""
        files = {
            "src/app.js": "import { list } from './list';\nconst PAGES = { list };\n"
            "window.addEventListener('hashchange', () => (PAGES[location.hash.slice(1)] ?? list)());\n",
            "src/list.js": "import { unit } from './unit';\nexport const list = () => unit;\n",
            "src/unit.js": "export const unit = 'mm';\n",
        }
        found = walk(self, "src/unit.js", "--repo", str(self.repo(files)))
        kinds = {u["kind"]: u for u in found["unresolved"]}
        self.assertIn("custom-router", kinds)
        self.assertEqual(kinds["custom-router"]["file"], "src/app.js")
        files["src/other.js"] = "export const other = 1;\n"  # a change the chooser never reaches: no gap of its
        found = walk(self, "src/other.js", "--repo", str(self.repo(files, name="web2")))
        self.assertNotIn("custom-router", {u["kind"] for u in found["unresolved"]})

    def test_route_objects_a_helper_returns_with_wrapped_lazy_pages_and_nested_children(self):
        """Found on a real app: RouteObject[] built in a file under a routes folder, handed to useRoutes elsewhere;
        pages are Wrapper(lazy(() => import('pages/X'))) through a baseUrl import; a child's path is its parent's
        plus its own; a redirect or a layout's Outlet names no page."""
        files = {
            "tsconfig.json": '{"compilerOptions": {"baseUrl": "src"}}\n',
            "src/main.tsx": "import { useRoutes } from 'react-router-dom';\nimport { appEntries } from 'routing/main';\n"
            "export const App = () => useRoutes(appEntries());\n",
            "src/routing/main.tsx": "import { lazy } from 'react';\nimport { Navigate, Outlet, RouteObject } from 'react-router-dom';\n"
            "import { withLoader } from 'shared/withLoader';\n"
            "const ZoneList = withLoader(lazy(() => import('pages/ZoneList')));\n"
            "const ZoneEdit = withLoader(lazy(() => import('pages/ZoneEdit')));\n"
            "export const appEntries = (): RouteObject[] => [\n"
            "  { path: '/zones', element: <Outlet />, children: [\n"
            "    { path: '', element: <Navigate to=\"list\" replace /> },\n"
            "    { path: 'list', element: <ZoneList mode={MODES.ALL} />, children: [{ path: ':id', element: <ZoneEdit /> }] },\n"
            "  ] },\n"
            "  { path: '/about', element: <Suspense fallback={<Spinner />}><About /></Suspense> },\n"
            "];\nimport About from 'pages/About';\n",
            "src/shared/withLoader.tsx": "export const withLoader = (C) => C;\n",
            "src/pages/ZoneList.tsx": "import { useLabel } from 'state/label';\nexport default function ZoneList() { return useLabel(); }\n",
            "src/pages/ZoneEdit.tsx": "import { useLabel } from 'state/label';\nexport default function ZoneEdit() { return useLabel(); }\n",
            "src/pages/About.tsx": "export default function About() { return null; }\n",
            "src/state/label.ts": "export const useLabel = () => 'Zone';\n",
        }
        found = walk(self, "src/state/label.ts", "--repo", str(self.repo(files)))
        self.assertEqual(
            [(r["route"], r["file"]) for r in found["routes"]],
            [("/zones/list", "src/pages/ZoneList.tsx"), ("/zones/list/:id", "src/pages/ZoneEdit.tsx")],
        )
        self.assertEqual([u for u in found["unresolved"] if u["kind"] == "route-component"], [])

    def test_a_script_end_tag_with_space_before_its_bracket_still_closes_the_script(self):
        files = {
            "src/main.js": "import { createApp } from 'vue';\nimport router from './router';\ncreateApp(App).use(router);\n",
            "src/router/index.js": "import { createRouter } from 'vue-router';\nexport default createRouter({ routes: [\n"
            "  { path: '/zones', component: () => import('../views/ZoneList.vue') },\n]});\n",
            "src/views/ZoneList.vue": "<script setup>\nimport { useLabel } from '../composables/useLabel';\n</script >\n"
            "<template><p>{{ useLabel() }}</p></template>\n",
            "src/composables/useLabel.js": "export const useLabel = () => 'Zone';\n",
        }
        for n, end in enumerate(("</script >", "</script\t\n bar>")):  # a browser ends the script at either
            files["src/views/ZoneList.vue"] = files["src/views/ZoneList.vue"].replace("</script >", end)
            found = walk(self, "src/composables/useLabel.js", "--repo", str(self.repo(files, f"web{n}")))
            self.assertEqual([r["route"] for r in found["routes"]], ["/zones"], end)

    def test_a_seed_outside_the_repos_is_unresolved_and_never_read(self):
        outside = self.t / "elsewhere.js"
        outside.write_text("export const x = 1;\n")
        found = walk(self, str(outside), "nothing_here", "--repo", str(self.repo(SPA)))
        kinds = {(u["kind"], u["file"]) for u in found["unresolved"]}
        self.assertEqual(kinds, {("outside-repos", str(outside)), ("seed", "nothing_here")})

    def test_several_repos_name_each_file_after_its_folder(self):
        web, other = self.repo(SPA), self.repo({"x.js": "export const y = 1;\n"}, name="api")
        found = walk(self, "src/ui/Table.tsx", "--repo", str(web), "--repo", str(other))
        self.assertEqual(found["routes"][0]["chain"][0], "web/src/ui/Table.tsx")

    def test_the_code_maps_route_rows_name_routes_a_router_builds_at_run_time(self):
        web = self.repo(
            {
                "src/nav.js": "import { ZoneScreen } from './ZoneScreen';\nexport const nav = build([ZoneScreen]);\n",
                "src/ZoneScreen.jsx": "import { max } from './limits';\nexport function ZoneScreen() { return max; }\n",
                "src/limits.js": "export const max = 130;\n",
            }
        )
        found = walk(self, "src/limits.js", "--repo", str(web))
        self.assertEqual((found["routes"], found["routers"]), ([], []))
        self.assertIn("no-router", {u["kind"] for u in found["unresolved"]})
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page, kind, label, value, file, repo, area, src) VALUES (?,?,?,?,?,?,?,?)",
                (
                    "/zones",
                    "route",
                    "Zones",
                    "ZoneScreen",
                    "src/nav.js:2",
                    str(web.resolve()),
                    "frontend",
                    "src/nav.js",
                ),
            )
        con.close()
        found = walk(self, "src/limits.js", "--repo", str(web))
        self.assertEqual(self.routes(found), {"/zones": ["src/limits.js", "src/ZoneScreen.jsx"]})
        self.assertEqual((found["routers"], found["unresolved"]), (["src/nav.js"], []))

    def test_save_needs_a_run_folder_and_writes_nothing_else(self):
        web, folder = str(self.repo(SPA)), self.t / "plain"
        folder.mkdir()
        code, out, err = cli("consumers", "src/ui/Table.tsx", "--repo", web, "--save", str(folder))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not a run folder", err)
        self.assertEqual(list(folder.iterdir()), [])

    def test_it_needs_seeds_and_a_repo_folder(self):
        web = str(self.repo(SPA))
        for args in (("src/ui/Table.tsx",), ("--repo", web), ("x.ts", "--repo", str(self.t / "no-such"))):
            with self.subTest(args):
                code, out, err = cli("consumers", *args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("qa-mem", err)


REAL_RUN = subprocess.run  # git runs for real: the commits are a temporary repo's
# Jira's Development field as a Jira Cloud ticket gives it: a summary string, its id differing per site
DEV_FIELD = (
    '{pullrequest={dataType=pullrequest, state=MERGED, stateCount=2}, json={"cachedValue":{"errors":[],"summary":'
    '{"pullrequest":{"overall":{"count":2,"lastUpdated":null,"stateCount":2,"state":"MERGED","dataType":'
    '"pullrequest","open":false},"byInstanceType":{}}}},"isStale":false}}'
)


class RouterPrecision(Base):
    """Roadmap 2.1: the real router failures (58 route-component gaps over 7 runs): a page wrapped in guards and
    layouts, a lazy import with .then, an index route, an element after children, JSX index routes, and gaps from a
    sibling app the change never reaches."""

    repo = SmallRepos.repo
    routes = SmallRepos.routes

    def test_wrapped_lazy_index_and_late_element_routes_name_their_pages(self):
        label = "import { useLabel } from '../state/label';\n"
        files = {
            "src/App.tsx": "import { useRoutes } from 'react-router-dom';\nimport { routes } from './routes';\n"
            "export const App = () => useRoutes(routes);\n",
            "src/routes.tsx": "import { lazy, Suspense } from 'react';\nimport { AuthGuard } from './guards/AuthGuard';\n"
            "import Layout from './Layout';\nimport Home from './pages/Home';\n"
            "const Signals = lazy(() => import('./pages/Signals').then((m) => ({ default: m.SignalsPage })));\n"
            "const Reports = React.lazy(async () => import('./pages/Reports'));\n"
            "const Audit = lazy(() => { return import('./pages/Audit'); });\n"
            "export const routes = [\n"
            "  { path: '/agency', children: [\n"
            '      { index: true, element: <AuthGuard role="admin"><Suspense fallback={<Spinner />}><Home /></Suspense></AuthGuard> },\n'
            "      { path: 'signals', element: <AuthGuard><Signals /></AuthGuard> },\n"
            "    ], element: <Layout /> },\n"
            "  { path: '/reports', element: <AuthGuard><Layout><Reports /></Layout></AuthGuard> },\n"
            "  { path: '/audit', element: <AuthGuard><div className=\"page\"><Audit /></div></AuthGuard> },\n"
            "];\n",
            "src/guards/AuthGuard.tsx": "export const AuthGuard = ({ children }) => children;\n",
            "src/Layout.tsx": "import { useLabel } from './state/label';\nexport default function Layout() { return useLabel(); }\n",
            "src/pages/Signals.tsx": label + "export function SignalsPage() { return useLabel(); }\n",
            "src/pages/Reports.tsx": label + "export default function Reports() { return useLabel(); }\n",
            "src/pages/Audit.tsx": label + "export default function Audit() { return useLabel(); }\n",
            "src/pages/Home.tsx": label + "export default function Home() { return useLabel(); }\n",
            "src/state/label.ts": "export const useLabel = () => 'Zone';\n",
        }
        found = walk(self, "src/state/label.ts", "--repo", str(self.repo(files)))
        self.assertEqual(
            sorted((r["route"], r["file"]) for r in found["routes"]),
            [
                ("/agency", "src/Layout.tsx"),
                ("/agency", "src/pages/Home.tsx"),
                ("/agency/signals", "src/pages/Signals.tsx"),
                ("/audit", "src/pages/Audit.tsx"),
                ("/reports", "src/pages/Reports.tsx"),
            ],
        )
        self.assertEqual([u for u in found["unresolved"] if u["kind"] in ("route-component", "no-route")], [])

    def test_jsx_routes_unwrap_guards_and_index_routes_take_their_parents_path(self):
        files = {
            "src/AppRoutes.tsx": "import { Routes, Route } from 'react-router-dom';\nimport { RequireAuth } from './RequireAuth';\n"
            "import { Dash } from './Dash';\nimport { Zones } from './Zones';\n"
            "export const AppRoutes = () => (<Routes>\n"
            '  <Route path="/app">\n'
            "    <Route index element={<RequireAuth><Dash /></RequireAuth>} />\n"
            "    <Route path=\"zones\" element={<RequireAuth roles={['a']}><Zones /></RequireAuth>} />\n"
            "  </Route>\n</Routes>);\n",
            "src/RequireAuth.tsx": "export const RequireAuth = ({ children }) => children;\n",
            "src/Dash.tsx": "import { n } from './n';\nexport const Dash = () => n;\n",
            "src/Zones.tsx": "import { n } from './n';\nexport const Zones = () => n;\n",
            "src/n.ts": "export const n = 1;\n",
        }
        found = walk(self, "src/n.ts", "--repo", str(self.repo(files)))
        self.assertEqual(
            sorted((r["route"], r["file"]) for r in found["routes"]),
            [("/app", "src/Dash.tsx"), ("/app/zones", "src/Zones.tsx")],
        )

    def test_a_sibling_apps_unresolved_route_is_no_gap_of_a_change_it_never_reaches(self):
        files = {
            "apps/a/package.json": '{"name": "a"}\n',
            "apps/a/src/routes.tsx": "export const routes = [{ path: '/ghost', element: <Ghost /> }];\n",
            "apps/b/package.json": '{"name": "b"}\n',
            "apps/b/src/routes.tsx": "import { Zones } from './Zones';\nexport const routes = [{ path: '/zones', element: <Zones /> }];\n",
            "apps/b/src/Zones.tsx": "import { n } from './n';\nexport const Zones = () => n;\n",
            "apps/b/src/n.ts": "export const n = 1;\n",
            "apps/a/src/n.ts": "export const m = 1;\n",
        }
        web = self.repo(files)
        found = walk(self, "apps/b/src/n.ts", "--repo", str(web))
        self.assertEqual(self.routes(found), {"/zones": ["apps/b/src/n.ts", "apps/b/src/Zones.tsx"]})
        self.assertEqual([u["kind"] for u in found["unresolved"]], [])
        other = walk(self, "apps/a/src/n.ts", "--repo", str(web))  # a change inside app a: its gap is the walk's
        self.assertIn("route-component", [u["kind"] for u in other["unresolved"]])

    def test_a_route_reached_through_two_components_keeps_both_chains_and_the_repos_head(self):
        files = {
            "src/routes.tsx": "import { Intersection } from './Intersection';\n"
            "export const routes = [{ path: '/agency/intersection', element: <Intersection /> }];\n",
            "src/Intersection.tsx": "import { TimingBadge } from './TimingBadge';\nimport { PatternSelect } from './PatternSelect';\n"
            "export const Intersection = () => <><TimingBadge /><PatternSelect /></>;\n",
            "src/TimingBadge.tsx": "import { label } from './label';\nexport const TimingBadge = () => label;\n",
            "src/PatternSelect.tsx": "import { label } from './label';\nexport const PatternSelect = () => label;\n",
            "src/label.ts": "export const label = 'Agency';\n",
        }
        web = self.repo(files)
        found = walk(self, "src/label.ts", "--repo", str(web))
        (route,) = found["routes"]
        self.assertEqual(route["chain"], ["src/label.ts", "src/PatternSelect.tsx", "src/Intersection.tsx"])
        self.assertEqual(
            route["chains"],
            [route["chain"], ["src/label.ts", "src/TimingBadge.tsx", "src/Intersection.tsx"]],
        )
        head = core.git(str(web), "rev-parse", "HEAD").strip()
        self.assertEqual(found["repo_heads"], {str(web.resolve()): head})
        one = walk(self, "src/TimingBadge.tsx", "--repo", str(web))
        self.assertNotIn("chains", one["routes"][0])  # one chain: no list of one

    def test_mts_files_regex_literals_and_forbidden_repo_folders(self):
        files = {
            "src/routes.tsx": "import { Zones } from './Zones';\nconst brace = /\\{/;\nconst tick = /`/;\n"
            "export const routes = [{ path: '/zones', element: <Zones /> }];\nconst q = /[\"']/g;\n",
            "src/Zones.tsx": "const quote = /[\"`]/;\nimport { n } from './n.mjs';\nexport const Zones = () => n;\n",
            "src/n.mts": "export const n = 1;\n",
        }
        found = walk(self, "src/n.mts", "--repo", str(self.repo(files)))
        self.assertEqual(self.routes(found), {"/zones": ["src/n.mts", "src/Zones.tsx"]})
        data = self.t / "data"  # qa-sdet's own data folder is never read as a repo
        data.mkdir(exist_ok=True)
        with mock.patch.dict("os.environ", {"QA_SDET_DATA": str(data)}):
            code, _, err = cli("consumers", "x", "--repo", str(data))
        self.assertEqual(code, 2)
        self.assertIn("--repo", err)


class FileClasses(Base):
    """#48: what the consumer finder reads of source_files.classes, each difference from the scanner a choice."""

    def test_the_consumer_finders_choices_among_the_file_classes(self):
        """It walks generated code (a codegen hook is what a page imports), never a declaration; .mts and .cts are
        modules, .html is not; a test, fixture or story is no page wherever it sits, a UI file in a test folder too; a
        secret is never read, though a changed secret-named backend file is still a change it does not read."""
        from qa_sdet import consumers

        read_as = {
            "walked": ["src/gql/zones.generated.ts", "src/n.mts", "src/n.cts", "src/Zones.tsx", "src/api.js"],
            "document": ["web/src/gql/sites.graphql", "web/src/gql/sites.gql", "web/src/gql/Sites.GRAPHQL"],
            "backend": ["svc/Orders/Limits.cs", "app/zones.py", "api/Zones/secrets.cs"],
            "": [
                "src/types.d.ts", "src/index.html", "src/Zones.TS", "tests/components/ZoneForm.tsx",
                "src/Form.test.tsx", "src/Button.stories.tsx", "src/__mocks__/api.ts", "src/secrets.ts",
                "svc/OrdersTests.cs", "svc/Api.g.cs", "views/zones.blade.php", "schema/__mocks__/schema.graphql",
                "e2e/ops.graphql", ".env.graphql", "README.md",
            ],
        }  # fmt: skip
        for want, rels in read_as.items():
            for rel in rels:
                self.assertEqual(consumers._read_as(rel), want, rel)
        for rel in ("svc/Orders/Limits.cs", "src/Zones.tsx"):  # a change outside every --repo folder
            self.assertTrue(consumers._outside_source(rel), rel)
        for rel in ("dist/app.js", "src/gql/zones.generated.ts", "svc/Api.g.cs", "README.md"):
            self.assertFalse(consumers._outside_source(rel), rel)


MODULE = {  # a mounted module's own router: the app shell shows /m/zones at /traffic/zones (its menu, in the code map)
    "src/main.tsx": "import { AppRoutes } from './AppRoutes';\nrender(<AppRoutes />);\n",
    "src/AppRoutes.tsx": (
        "import { Route, Routes } from 'react-router-dom';\n"
        "import { Zones } from './pages/Zones';\n"
        "import { Stats } from './pages/Stats';\n"
        "export const AppRoutes = () => (\n  <Routes>\n"
        '    <Route path="/m/zones" element={<Zones />} />\n'
        '    <Route path="/m/stats" element={<Stats />} />\n'
        "  </Routes>\n);\n"
    ),
    "src/pages/Zones.tsx": "import { max } from '../lib/limits';\nexport const Zones = () => max;\n",
    "src/pages/Stats.tsx": "import { max } from '../lib/limits';\nexport const Stats = () => max;\n",
    "src/lib/limits.ts": "export const max = 130;\n",
}
MENU_ROW = ("/traffic/zones", "route", "Zones", "module m1 at /m/zones", "public/config.json:3")  # the shell menu's


class ShellRoutes(Base):
    """#59: a shell route and its module route are one page. The saved walk says, on each route it reached, the shell
    routes the app shows it at (`shown_at`, from the code map's `module <id> at <route>` rows), and a plan that names a
    page by its shell route accounts for the module route the walk reached."""

    def setUp(self):
        super().setUp()
        (self.t / "web").mkdir()
        self.web = git_repo(self.t / "web", MODULE)

    def walked(self, *args):
        return walk(self, "src/lib/limits.ts", "--repo", str(self.web), *args)

    def test_each_reached_route_names_the_shell_routes_the_app_shows_it_at(self):  # change 1
        before = {r["route"]: r for r in self.walked()["routes"]}
        self.assertEqual(sorted(before), ["/m/stats", "/m/zones"])
        self.assertNotIn("shown_at", before["/m/zones"])  # no code map: no shell route
        map_rows(self.web, MENU_ROW)
        after = {r["route"]: r for r in self.walked()["routes"]}
        self.assertEqual(after["/m/zones"]["shown_at"], ["/traffic/zones"])
        self.assertNotIn("shown_at", after["/m/stats"])  # a route no menu shows has none

    def test_a_plan_naming_the_shell_route_passes_the_lint_and_the_gate_with_no_ruled_out_module_route(self):
        """The issue's fixture case: a code map with `module m1 at /m/zones` on /traffic/zones, a saved walk that
        reaches /m/zones, and a plan that names /traffic/zones (behaviour change 1)."""
        from qa_sdet import plan_lint

        map_rows(self.web, MENU_ROW)
        ticket = {"key": "PROJ-1", "summary": "Speed limit", "overview": "The speed limit is now 130."}
        ticket["acs"] = [{"id": "AC-1", "text": "Saves 0-130", "route": "/traffic/zones"}]
        approved = {"id": "APR-1", "kind": "data_change", "summary": "Save speed 130 on zone qa-sdet-zone-1",
                    "target": "zone qa-sdet-zone-1", "cases": ["TC-1"], "status": "approved"}  # fmt: skip
        plan = {
            "kind": "ticket",
            "approvals": {"reviewed": True, "items": [approved]},
            "tickets": [ticket],
            "cases": [
                {
                    "id": "TC-1",
                    "ticket": "PROJ-1",
                    "ac": "AC-1",
                    "title": "Speed 130 saves",
                    "priority": "High",
                    "route": "/traffic/zones",
                    "navigation": ["Sign in", "In the left menu, click Traffic, then Zones"],
                    "steps": ["Type 130", "Click Save"],
                    "expected": "Saved",
                    "impact_ids": ["IMP-1"],
                },
            ],
            "impact_map": [
                {
                    "id": "IMP-1",
                    "area": "Zone list",
                    "component": "Speed column",
                    "route": "/traffic/zones",
                    "expected": "Shows 130",
                    "covering_cases": ["TC-1"],
                },
            ],
            "source_analysis": {"ruled_out": [{"route": "/m/stats", "reason": "shows the count of zones only"}]},
        }
        d = self.rundir("2026-12-05-PROJ-1-speed", plan=plan)
        self.walked("--save", str(d))
        self.assertEqual(plan_lint.refusals(plan, d), [])
        plan_lint.gate(plan, d, "ticket")
        self.assertEqual(plan_lint.write_warnings(plan, d), [])


GQL = {  # an Apollo app on one /graphql endpoint (single operations) and its C# GraphQL backend
    "web/src/routes.tsx": "import { Zones } from './pages/Zones';\nimport { Sites } from './pages/Sites';\n"
    "export const routes = [{ path: '/zones', element: <Zones /> }, { path: '/sites', element: <Sites /> }];\n",
    "web/src/gql/zones.ts": "import { gql } from '@apollo/client';\n"
    "export const GetZonesDocument = gql`\n  query GetZones($a: ID) {\n    zones(agency: $a) { id name }\n  }\n`;\n"
    "export function useGetZonesQuery() { return GetZonesDocument; }\n",
    "web/src/gql/sites.graphql": "query ListSites {\n  sites { id }\n}\nfragment SiteBits on Site { id }\n",
    "web/src/pages/Zones.tsx": "import { useGetZonesQuery } from '../gql/zones';\nexport const Zones = () => useGetZonesQuery();\n",
    "web/src/pages/Sites.tsx": "import { ListSites } from '../gql/sites.graphql';\nexport const Sites = () => ListSites;\n",
    "api/Zones/ZoneQueries.cs": "[ExtendObjectType(OperationTypeNames.Query)]\npublic class ZoneQueries\n{\n"
    "    [Authorize]\n    public IQueryable<Zone> GetZonesAsync(string agency) => null;\n}\n",
    "api/Sites/SiteQueries.cs": "[QueryType]\npublic class SiteQueries\n{\n    public IQueryable<Site> GetSites() => null;\n}\n",
    "api/Util/Clock.cs": "public class Clock { public DateTime Now() => DateTime.UtcNow; }\n",
}


class GraphqlAndSections(Base):
    """Roadmap 2.3.1-2: a changed GraphQL resolver crosses to the operations that select its field (gql literals,
    codegen exports, .graphql files; one operation a request, brain #21), and a component a sectionHosts page's
    dispatcher picks by its tree title (titles hold a literal `/`, brain #15) names that section."""

    repo = SmallRepos.repo
    routes = SmallRepos.routes

    def test_a_resolver_change_crosses_to_the_operations_that_select_its_field(self):
        app = self.repo(GQL, name="app")
        found = walk(self, "api/Zones/ZoneQueries.cs", "api/Sites/SiteQueries.cs", "--repo", str(app))
        self.assertEqual(
            self.routes(found),
            {
                "/sites": ["api/Sites/SiteQueries.cs", "web/src/pages/Sites.tsx"],
                "/zones": ["api/Zones/ZoneQueries.cs", "web/src/gql/zones.ts", "web/src/pages/Zones.tsx"],
            },
        )
        self.assertEqual(
            sorted((e["endpoint"], e["file"], tuple(e["callers"])) for e in found["endpoints"]),
            [
                ("POST /graphql#GetZones", "api/Zones/ZoneQueries.cs", ("web/src/gql/zones.ts",)),
                ("POST /graphql#ListSites", "api/Sites/SiteQueries.cs", ("web/src/pages/Sites.tsx",)),
            ],
        )
        self.assertEqual([u["kind"] for u in found["unresolved"]], [])
        plain = walk(self, "api/Util/Clock.cs", "--repo", str(app))  # no GraphQL in it: a seed the walk can't read
        self.assertEqual((plain["routes"], [u["kind"] for u in plain["unresolved"]]), ([], ["seed"]))

    def test_a_codegen_generated_file_is_walked_though_scan_skips_it(self):
        files = {
            k.replace("gql/zones.ts", "gql/zones.generated.ts"): v.replace("'../gql/zones'", "'../gql/zones.generated'")
            for k, v in GQL.items()
        }
        found = walk(self, "api/Zones/ZoneQueries.cs", "--repo", str(self.repo(files, name="app")))
        self.assertEqual(
            self.routes(found),
            {"/zones": ["api/Zones/ZoneQueries.cs", "web/src/gql/zones.generated.ts", "web/src/pages/Zones.tsx"]},
        )

    def test_a_ticket_commit_to_a_resolver_reaches_its_page(self):
        app = self.repo(GQL, name="app")
        (app / "api/Zones/ZoneQueries.cs").write_text(GQL["api/Zones/ZoneQueries.cs"].replace("null", "Zone.All"))
        git(app, "commit", "-qam", "PROJ-21 zones by agency")
        found = walk(self, "--ticket", "PROJ-21", "--repo", str(app))
        self.assertEqual(sorted(self.routes(found)), ["/zones"])

    SECRET_RESOLVER = GQL["api/Zones/ZoneQueries.cs"].replace("ZoneQueries", "ZoneSecrets")  # serves GetZones

    def test_a_ticket_commit_to_a_secret_named_resolver_is_not_read_and_stays_a_gap(self):
        app = self.repo(GQL, name="app")
        (app / "api/Zones/secrets.cs").write_text(self.SECRET_RESOLVER)
        git(app, "add", "-A")
        git(app, "commit", "-qm", "PROJ-24 zone secrets")
        found = walk(self, "--ticket", "PROJ-24", "--repo", str(app))
        self.assertEqual((found["endpoints"], found["routes"]), ([], []))  # never read for its GraphQL names
        [gap] = found["unresolved"]
        self.assertEqual((gap["kind"], gap["files"]), ("change-not-read", ["api/Zones/secrets.cs"]))

    def test_a_secret_named_resolver_given_as_a_seed_is_not_read(self):
        app = self.repo(GQL | {"api/Zones/secrets.cs": self.SECRET_RESOLVER}, name="app")
        found = walk(self, "api/Zones/secrets.cs", "--repo", str(app))
        self.assertEqual((found["endpoints"], found["routes"]), ([], []))
        self.assertEqual([u["kind"] for u in found["unresolved"]], ["seed"])

    def test_a_ticket_commit_to_a_graphql_document_reaches_the_pages_that_import_it(self):
        app = self.repo(GQL, name="app")
        (app / "web/src/gql/sites.graphql").write_text(
            GQL["web/src/gql/sites.graphql"].replace("{ id }", "{ id name }")
        )
        git(app, "commit", "-qam", "PROJ-22 site names")
        found = walk(self, "--ticket", "PROJ-22", "--repo", str(app))
        self.assertEqual(self.routes(found), {"/sites": ["web/src/pages/Sites.tsx"]})
        self.assertEqual(found["ticket"]["commits"][0]["seeds"], ["web/src/pages/Sites.tsx"])
        self.assertEqual(found["unresolved"], [])

    def test_a_ticket_commit_to_a_graphql_document_nothing_calls_is_a_gap(self):
        app = self.repo(GQL | {"web/src/gql/schema.graphql": "type Site { id: ID }\n"}, name="app")
        (app / "web/src/gql/schema.graphql").write_text("type Site { id: ID name: String }\n")
        git(app, "commit", "-qam", "PROJ-23 site name in the schema")
        found = walk(self, "--ticket", "PROJ-23", "--repo", str(app))
        self.assertEqual(found["routes"], [])
        [gap] = found["unresolved"]
        self.assertEqual((gap["kind"], gap["files"]), ("change-not-read", ["web/src/gql/schema.graphql"]))

    def workspace(self):
        """A workspace folder of sibling repos: the app's frontend (the --repo), its GraphQL API, an unrelated repo,
        a plain folder; the API's commit names the ticket."""
        ws = self.t / "ws"
        app = git_repo(ws / "app", {k[4:]: v for k, v in GQL.items() if k.startswith("web/")})
        api = git_repo(ws / "api", {k[4:]: v for k, v in GQL.items() if k.startswith("api/")})
        git_repo(ws / "billing", {"Bill.cs": "public class Bill {}\n"})
        (ws / "notes").mkdir()
        (api / "Zones/ZoneQueries.cs").write_text(GQL["api/Zones/ZoneQueries.cs"].replace("null", "Zone.All"))
        git(api, "commit", "-qam", "PROJ-31: zones by agency")
        return ws, app, api

    def test_a_workspace_sibling_whose_commit_names_the_ticket_is_walked_too(self):
        ws, app, api = self.workspace()
        found = walk(self, "--ticket", "PROJ-31", "--repo", str(app), "--workspace", str(ws))
        self.assertEqual(
            self.routes(found),
            {"/zones": ["api/Zones/ZoneQueries.cs", "app/src/gql/zones.ts", "app/src/pages/Zones.tsx"]},
        )
        self.assertEqual(found["repos"], [str(app.resolve()), str(api.resolve())])
        sibling = found["siblings"]["repos"]
        self.assertEqual(
            [(s["repo"], [c["subject"] for c in s["commits"]]) for s in sibling],
            [(str(api.resolve()), ["PROJ-31: zones by agency"])],
        )
        self.assertEqual([u["kind"] for u in found["unresolved"]], [])
        alone = walk(self, "--ticket", "PROJ-31", "--repo", str(app))  # no workspace: the API is not looked at
        self.assertEqual((alone["routes"], "siblings" in alone), ([], False))
        self.config(sourceRoots=[str(ws)])  # the config's roots: the same sweep
        self.assertEqual(sorted(self.routes(walk(self, "--ticket", "PROJ-31", "--repo", str(app)))), ["/zones"])

    def test_a_sibling_whose_newest_matches_name_longer_keys_still_names_the_ticket(self):  # #54 change 1
        ws, app, api = self.workspace()
        for n in range(5):  # PROJ-310 to PROJ-314 contain PROJ-31: git's five newest matches, none of them its
            git(api, "commit", "-q", "--allow-empty", "-m", f"PROJ-31{n} another ticket")
        found = walk(self, "--ticket", "PROJ-31", "--repo", str(app), "--workspace", str(ws))
        self.assertEqual(sorted(self.routes(found)), ["/zones"])
        [sibling] = found["siblings"]["repos"]
        self.assertEqual([c["subject"] for c in sibling["commits"]], ["PROJ-31: zones by agency"])

    def test_a_sibling_git_could_not_read_in_its_seconds_is_a_discovery_gap(self):  # #54 change 2
        ws, app, api = self.workspace()
        slow = str(api.resolve())

        def run(argv, **kw):
            if argv[0] == "git" and argv[argv.index("-C") + 1] == slow and "log" in argv:
                raise subprocess.TimeoutExpired("git", kw.get("timeout"))
            return REAL_RUN(argv, **kw)

        try:
            with mock.patch.object(subprocess, "run", side_effect=run):
                found = walk(self, "--ticket", "PROJ-31", "--repo", str(app), "--workspace", str(ws))
        finally:
            core.GIT_SLOW.clear()
        self.assertEqual((found["routes"], "siblings" in found), ([], False))
        [gap] = found["unresolved"]
        self.assertEqual((gap["kind"], gap["file"]), ("history-not-read", "PROJ-31"))
        self.assertEqual(
            gap["text"],
            "git could not read the history of the sibling repo api in 3 s: PROJ-31's commits there are not searched",
        )

    def test_dirty_crosses_from_an_uncommitted_resolver_and_gaps_other_backend_source(self):  # #54 change 3
        app = self.repo(GQL, name="app")
        (app / "api/Zones/ZoneQueries.cs").write_text(GQL["api/Zones/ZoneQueries.cs"].replace("null", "Zone.All"))
        (app / "api/Util/Clock.cs").write_text("public class Clock { public DateTime Now() => DateTime.Now; }\n")
        (app / "api/obj/Gen.cs").parent.mkdir()
        (app / "api/obj/Gen.cs").write_text("class Gen {}\n")  # build output: no seed, no gap
        found = walk(self, "--dirty", "--repo", str(app))
        self.assertEqual(sorted(self.routes(found)), ["/zones"])
        self.assertEqual([e["endpoint"] for e in found["endpoints"]], ["POST /graphql#GetZones"])
        self.assertIn({"seed": "--dirty", "files": ["api/Util/Clock.cs", "api/Zones/ZoneQueries.cs"]}, found["seeds"])
        [gap] = found["unresolved"]
        self.assertEqual(
            (gap["kind"], gap["file"], gap["files"]), ("change-not-read", "--dirty", ["api/Util/Clock.cs"])
        )
        self.assertEqual(
            gap["text"],
            "1 backend source file changed and not committed is one the walk does not read (api/Util/Clock.cs): the "
            "pages it affects are not searched",
        )

    SECTIONS = {
        "src/routes.tsx": "import { Workspace } from './Workspace';\n"
        "export const routes = [{ path: '/workspace', element: <Workspace /> }];\n",
        "src/Workspace.tsx": "import { Panel } from './Panel';\nexport const Workspace = () => <Panel />;\n",
        "src/Panel.tsx": "import { EntryExit } from './EntryExit';\nimport { Io } from './Io';\n"
        "const panels: Record<string, FC> = { 'Entry/Exit': EntryExit, 'I/O': Io };\n"
        "export const Panel = ({ title }) => { switch (title) { case 'Clock/Calendar': return <Io />; default: "
        "return panels[title]; } };\n",
        "src/EntryExit.tsx": "import { label } from './label';\nexport const EntryExit = () => label;\n",
        "src/Io.tsx": "export const Io = () => null;\n",
        "src/label.ts": "export const label = 'x';\n",
    }

    def test_a_section_dispatchers_component_names_its_section_whole_titles_kept(self):
        from qa_sdet import core

        self.config(sectionHosts=["/workspace"])
        web = self.repo(self.SECTIONS)
        found = walk(self, "src/label.ts", "--repo", str(web))
        self.assertEqual(
            [(r["route"], r["section_key"]) for r in found["routes"]], [("/workspace", "Entry/Exit")]
        )  # no section route in memory: the host, with the title as written
        con = core.connect()
        with con:
            con.execute("INSERT INTO pages(route) VALUES('/workspace#/section/rec/settings/entry/exit')")
            con.execute("INSERT INTO pages(route) VALUES('/workspace#/section/rec/settings/exit')")
        con.close()
        found = walk(self, "src/label.ts", "--repo", str(web))
        self.assertEqual(
            [(r["route"], r["section_key"]) for r in found["routes"]],
            [("/workspace#/section/rec/settings/entry/exit", "Entry/Exit")],
        )
        io = walk(self, "src/Io.tsx", "--repo", str(web))  # two titles show it
        self.assertEqual(sorted(r["section_key"] for r in io["routes"]), ["Clock/Calendar", "I/O"])
        con = core.connect()
        with con:  # the route as docs spell a title's own slash (%2F): it wins over the unescaped spelling
            con.execute("INSERT INTO pages(route) VALUES('/workspace#/section/rec/settings/entry%2fexit')")
            con.execute("INSERT INTO pages(route) VALUES('/workspace#/section/rec/i%2fo')")
        con.close()
        found = walk(self, "src/label.ts", "--repo", str(web))
        self.assertEqual([r["route"] for r in found["routes"]], ["/workspace#/section/rec/settings/entry%2fexit"])
        io = walk(self, "src/Io.tsx", "--repo", str(web))
        self.assertEqual(
            sorted((r["route"], r["section_key"]) for r in io["routes"]),
            [("/workspace", "Clock/Calendar"), ("/workspace#/section/rec/i%2fo", "I/O")],
        )

    def test_a_dispatcher_no_route_imports_resolves_to_the_one_section_host(self):
        self.config(sectionHosts=["/workspace"])
        files = dict(self.SECTIONS, **{"src/Workspace.tsx": "export const Workspace = () => null;\n"})
        found = walk(self, "src/label.ts", "--repo", str(self.repo(files)))
        self.assertEqual(
            [(r["route"], r["section_key"], r["chain"]) for r in found["routes"]],
            [("/workspace", "Entry/Exit", ["src/label.ts", "src/EntryExit.tsx", "src/Panel.tsx"])],
        )
        self.assertNotIn("no-route", [u["kind"] for u in found["unresolved"]])


class Crossing(Base):
    """#49: consumers.cross, the one crossing from backend source to the frontend files that call it, its adapter chosen
    by what each file is: a parsed handler's endpoints, a resolver's GraphQL operations, a .graphql document's callers.
    On files in a temp folder and code-map rows, with no git repo."""

    def index(self, files):
        from qa_sdet import consumers

        root = self.t / "src-folder"
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return consumers.Index([os.path.realpath(root)])

    def crossed(self, idx, *rels, after=None):
        from qa_sdet import consumers

        return consumers.cross(idx, [os.path.join(idx.repos[0], r) for r in rels], after)

    def shown(self, idx, crossing):
        return [(e.shown, idx.show(e.file), [idx.show(c) for c in e.callers]) for e in crossing.endpoints]

    def test_a_handler_crosses_by_its_express_routes_else_the_code_maps_rows(self):
        idx = self.index(
            {
                "server/zones.js": "const router = require('express').Router();\n"
                "router.get('/api/zones', list);\nrouter.post('/api/zones', add);\nmodule.exports = router;\n",
                "src/api.js": "export const zones = () => fetch('/api/zones');\n",
                "src/Save.jsx": "export const Save = () => save();\n",
            }
        )
        crossing = self.crossed(idx, "server/zones.js")
        self.assertEqual(
            self.shown(idx, crossing),
            [("GET /api/zones", "server/zones.js", ["src/api.js"]), ("POST /api/zones", "server/zones.js", [])],
        )
        self.assertEqual([(s.kind, s.line) for s in crossing.uncalled_endpoints], [("endpoint", 3)])
        self.assertEqual({idx.show(f) for f in crossing.accounted}, {"server/zones.js"})
        self.assertEqual((crossing.uncalled_documents, crossing.whole), ([], {}))
        root = Path(idx.repos[0])
        map_rows(
            root,
            ("*", "api", "PUT /api/zones/:id", "save a zone", "server/zones.js:3"),
            ("/zones", "api", "save", "PUT /api/zones/:id", "src/Save.jsx:1"),
        )
        mapped = self.crossed(idx, "server/zones.js")  # the code map's rows for the file, not its routes
        self.assertEqual(self.shown(idx, mapped), [("PUT /api/zones/:id", "server/zones.js", ["src/Save.jsx"])])
        self.assertEqual(mapped.uncalled_endpoints, [])

    def test_a_resolver_crosses_by_the_operations_its_names_serve(self):
        idx = self.index(GQL | {"api/Zones/secrets.cs": GraphqlAndSections.SECRET_RESOLVER})
        crossing = self.crossed(idx, "api/Zones/ZoneQueries.cs", "api/Util/Clock.cs", "api/Zones/secrets.cs")
        self.assertEqual(
            self.shown(idx, crossing),
            [("POST /graphql#GetZones", "api/Zones/ZoneQueries.cs", ["web/src/gql/zones.ts"])],
        )
        self.assertEqual({idx.show(f) for f in crossing.accounted}, {"api/Zones/ZoneQueries.cs"})  # nothing else read
        self.assertEqual((crossing.uncalled_endpoints, crossing.uncalled_documents), ([], []))

    def test_a_document_crosses_to_the_files_that_hold_or_call_its_operations(self):
        idx = self.index(GQL | {"web/src/gql/schema.graphql": "type Site { id: ID }\n"})
        crossing = self.crossed(idx, "web/src/gql/sites.graphql", "web/src/gql/schema.graphql")
        self.assertEqual(crossing.endpoints, [])
        self.assertEqual(
            {idx.show(d): sorted(idx.show(c) for c in callers) for d, callers in crossing.whole.items()},
            {"web/src/gql/sites.graphql": ["web/src/pages/Sites.tsx"]},
        )
        self.assertEqual({idx.show(f) for f in crossing.accounted}, {"web/src/gql/sites.graphql"})
        self.assertEqual([idx.show(d) for d in crossing.uncalled_documents], ["web/src/gql/schema.graphql"])

    def test_a_crossing_continued_crosses_a_file_once(self):
        idx = self.index(GQL)
        first = self.crossed(idx, "api/Zones/ZoneQueries.cs")
        both = self.crossed(idx, "api/Zones/ZoneQueries.cs", "api/Sites/SiteQueries.cs", after=first)
        self.assertEqual(
            [e.shown for e in both.endpoints], ["POST /graphql#GetZones", "POST /graphql#ListSites"]
        )  # the first's results, then this one's
        self.assertEqual(
            {idx.show(f) for f in both.accounted}, {"api/Zones/ZoneQueries.cs", "api/Sites/SiteQueries.cs"}
        )


class CommitSeeds(Base):
    """`--ticket KEY`: the commits on HEAD whose message names the key seed the walk with the files they changed; with
    none, Jira's Development field (a read-only acli view) tells a change that is not in the local source (a discovery
    gap) from a ticket with no change info (the named seeds alone, no gap)."""

    def setUp(self):
        super().setUp()
        (self.t / "web").mkdir()
        self.web = git_repo(self.t / "web", SPA)
        self.calls: list[list[str]] = []

    def commit(self, message, files, repo=None):
        repo = repo or self.web
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", message)

    def walk(self, *args, view=None):
        """The command's JSON, every process it starts kept in self.calls: git runs; acli is found only with a `view`,
        and answers `workitem view` with it (a fields object), or fails with it (a string)."""

        def run(argv, **kw):
            self.calls.append(list(argv))
            if argv[0] == "git":
                return REAL_RUN(argv, **kw)
            if argv[1:4] == ["jira", "workitem", "view"] and isinstance(view, dict):
                return done(0, out=json.dumps({"key": argv[4], "fields": view}))
            return done(1, err=view if isinstance(view, str) else "unexpected call")

        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli" if view is not None else None),
            mock.patch.object(subprocess, "run", side_effect=run),
        ):
            return walk(self, *args)

    def routes(self, found):
        return {r["route"]: r["chain"] for r in found["routes"]}

    def git_verbs(self):
        return {c[c.index("-C") + 2] for c in self.calls if c[0] == "git"}

    def acli_calls(self):
        return [c for c in self.calls if c[0] != "git"]

    def test_commits_naming_the_key_seed_the_walk_with_their_changed_files(self):
        self.commit("PROJ-7: a border on the table", {"src/ui/Table.tsx": "export const Table = () => <table b />;\n"})
        self.commit("Tidy the badge\n\nRefs proj-7.", {"src/ui/Badge.tsx": "export const Badge = () => <b />;\n"})
        found = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))  # which commits: test_ticket_change
        self.assertEqual(
            self.routes(found),
            {
                "/": ["src/ui/Table.tsx", "src/ui/index.ts", "src/pages/Home.tsx"],
                "/stats": ["src/ui/Badge.tsx", "src/ui/index.ts", "src/pages/Stats.tsx"],
            },
        )
        commits = found["ticket"]["commits"]
        self.assertEqual(
            [(c["subject"], c["files"], c["seeds"]) for c in commits],
            [
                ("Tidy the badge", ["src/ui/Badge.tsx"], ["src/ui/Badge.tsx"]),
                ("PROJ-7: a border on the table", ["src/ui/Table.tsx"], ["src/ui/Table.tsx"]),
            ],
        )
        self.assertTrue(all(len(c["commit"]) == 12 for c in commits))
        self.assertEqual((found["ticket"]["key"], found["ticket"]["pull_requests"]), ("PROJ-7", None))
        self.assertEqual((found["seeds"], found["unresolved"]), ([], []))
        self.assertEqual(self.acli_calls(), [])  # a local commit names it: Jira is not asked
        self.assertEqual(  # files, commits, where the folder sits, their lines: reads
            self.git_verbs(), {"ls-files", "log", "rev-parse", "show", "diff"}
        )

    STORE = {
        "src/routes.tsx": "import { A } from './A';\nimport { B } from './B';\n"
        "export const routes = [{ path: '/a', element: <A /> }, { path: '/b', element: <B /> }];\n",
        "src/A.tsx": "import { alpha } from './store';\nexport const A = () => alpha();\n",
        "src/B.tsx": "import { beta } from './store';\nexport const B = () => beta();\n",
        "src/store.ts": "import { base } from './base';\n\nconst shared = base;\n\nexport function alpha() {\n  return shared + 1;\n}\n\n"
        "export const beta = () => {\n  return 2;\n};\n\nexport type Row = { id: number };\n",
        "src/base.ts": "export const base = 1;\n",
    }

    def store(self, name="app"):
        (self.t / name).mkdir()
        return git_repo(self.t / name, self.STORE)

    def edit(self, app, old, new):
        f = app / "src/store.ts"
        f.write_text(f.read_text().replace(old, new))

    def test_a_commit_that_changes_one_export_climbs_only_to_the_pages_that_import_it(self):
        app = self.store()
        self.edit(app, "shared + 1", "shared + 2")
        self.commit("PROJ-9 alpha adds two", {}, repo=app)
        found = self.walk("--ticket", "PROJ-9", "--repo", str(app))
        self.assertEqual(self.routes(found), {"/a": ["src/store.ts", "src/A.tsx"]})
        self.assertEqual(found["ticket"]["changed_exports"], {"src/store.ts": ["alpha"]})
        self.assertLessEqual(self.git_verbs(), {"ls-files", "log", "rev-parse", "show", "diff"})  # reads only

    def test_module_code_types_or_two_commits_of_the_key_taint_every_export(self):
        app = self.store()
        for key, old, new in (
            ("PROJ-10", "const shared = base;", "const shared = base * 2;"),  # module code every export may use
            ("PROJ-11", "id: number", "id: string"),  # a type
            ("PROJ-12", "import { base } from './base';", "import { base } from './base.ts';"),  # an import alone
        ):
            self.edit(app, old, new)
            self.commit(f"{key} change", {}, repo=app)
            with self.subTest(key=key):
                found = self.walk("--ticket", key, "--repo", str(app))
                self.assertEqual(sorted(self.routes(found)), ["/a", "/b"])
                self.assertNotIn("changed_exports", found["ticket"])
        self.edit(app, "shared + 1", "shared + 5")
        self.commit("PROJ-14 alpha", {}, repo=app)
        self.edit(app, "return 2;", "return 4;")
        self.commit("PROJ-14 beta too", {}, repo=app)  # two commits of the key change the file: every export
        self.assertEqual(sorted(self.routes(self.walk("--ticket", "PROJ-14", "--repo", str(app)))), ["/a", "/b"])

    def test_a_file_changed_later_in_another_export_only_stays_narrowed(self):  # #54 change 4
        app = self.store()
        self.edit(app, "shared + 1", "shared + 2")
        self.commit("PROJ-15 alpha adds two", {}, repo=app)
        self.edit(app, "return 2;", "return 3;")
        self.commit("PROJ-16 beta", {}, repo=app)  # another ticket, later, in beta
        self.edit(app, "return 3;", "return 4;")  # and not committed, in beta again
        found = self.walk("--ticket", "PROJ-15", "--repo", str(app))
        self.assertEqual(self.routes(found), {"/a": ["src/store.ts", "src/A.tsx"]})
        self.assertEqual(found["ticket"]["changed_exports"], {"src/store.ts": ["alpha"]})
        self.assertLessEqual(self.git_verbs(), {"ls-files", "log", "rev-parse", "show", "diff"})  # reads only

    def test_an_export_renamed_later_seeds_every_export_not_its_old_name(self):  # #216
        app = self.store()
        self.edit(app, "shared + 1", "shared + 2")
        self.commit("PROJ-15 alpha adds two", {}, repo=app)
        self.edit(app, "function alpha()", "function alphaTotal()")
        page = "import { alphaTotal } from './store';\nexport const A = () => alphaTotal();\n"
        self.commit("PROJ-16 rename alpha", {"src/A.tsx": page}, repo=app)
        found = self.walk("--ticket", "PROJ-15", "--repo", str(app))
        self.assertEqual(sorted(self.routes(found)), ["/a", "/b"])
        self.assertNotIn("changed_exports", found["ticket"])
        self.assertEqual(found["unresolved"], [])

    def test_a_later_change_in_the_export_module_code_a_type_an_import_or_between_statements_taints_every_one(self):
        for n, (why, old, new) in enumerate(
            (
                ("the same export", "return shared + 2;", "return shared + 9;"),
                ("module code", "const shared = base;", "const shared = base * 2;"),
                ("a type", "id: number", "id: string"),
                ("an import", "import { base } from './base';", "import { base } from './base.ts';"),
                ("a deletion between statements", "}\n\nexport const beta", "}\nexport const beta"),
            )
        ):
            with self.subTest(why):
                app = self.store(f"app{n}")
                self.edit(app, "shared + 1", "shared + 2")
                self.commit("PROJ-15 alpha adds two", {}, repo=app)
                self.edit(app, old, new)
                self.commit("PROJ-16 later", {}, repo=app)
                found = self.walk("--ticket", "PROJ-15", "--repo", str(app))
                self.assertEqual(sorted(self.routes(found)), ["/a", "/b"])
                self.assertNotIn("changed_exports", found["ticket"])

    def test_an_export_added_later_that_reads_a_changed_one_is_seeded(self):
        app = self.store()
        self.edit(app, "shared + 1", "shared + 2")
        self.commit("PROJ-15 alpha adds two", {}, repo=app)
        self.edit(app, "id: number };\n", "id: number };\n\nexport const gamma = () => alpha() * 2;\n")
        routes = self.STORE["src/routes.tsx"].replace("import { B }", "import { C } from './C';\nimport { B }")
        routes = routes.replace("<B /> }]", "<B /> }, { path: '/c', element: <C /> }]")
        page = "import { gamma } from './store';\nexport const C = () => gamma();\n"
        self.commit("PROJ-16 gamma", {"src/C.tsx": page, "src/routes.tsx": routes}, repo=app)
        found = self.walk("--ticket", "PROJ-15", "--repo", str(app))
        self.assertEqual(sorted(self.routes(found)), ["/a", "/c"])
        self.assertEqual(found["ticket"]["changed_exports"], {"src/store.ts": ["alpha", "gamma"]})

    def test_a_commit_version_over_the_size_limit_taints_every_export(self):
        from qa_sdet import source_files

        app = self.store()
        self.edit(app, "return 2;", "return 2; // " + "x" * 600)
        self.commit("bulk", {}, repo=app)
        self.edit(app, "shared + 1", "shared + 2")
        self.commit("PROJ-15 alpha adds two", {}, repo=app)  # its version: over the limit
        self.edit(app, "return 2; // " + "x" * 600, "return 2;")
        self.commit("PROJ-16 beta trimmed", {}, repo=app)  # later, in beta alone: the file as it is now is small
        with mock.patch.object(source_files, "MAX_FILE_BYTES", 500):
            found = self.walk("--ticket", "PROJ-15", "--repo", str(app))
        self.assertEqual(sorted(self.routes(found)), ["/a", "/b"])
        self.assertNotIn("changed_exports", found["ticket"])

    def test_the_chunker_gives_one_export_only_what_is_surely_its_own(self):
        from qa_sdet import consumers

        text = (
            "export const a = 1, b = 2;\n"  # 1: two names
            "export const x =\n  make(1);\n"  # 2-3: one statement over two lines
            "export default {\n  y: 1,\n};\n"  # 4-6: the default
            "export { a as c };\n"  # 7: an export list
            "export async function* gen() {\n  yield `}\n{`;\n}\n"  # 8-11: braces in a template string
        )
        kinds = [(first, last, kind) for first, last, kind, _ in consumers._chunks(text)]
        self.assertEqual(kinds, [(1, 1, ""), (2, 3, "x"), (4, 6, "default"), (7, 7, ""), (8, 11, "gen")])
        mod = consumers.parse("/r/s.ts", text)
        self.assertEqual(consumers._owned(mod, [(3, 1), (10, 1)]), {"x", "gen"})
        self.assertIsNone(consumers._owned(mod, [(3, 1), (1, 1)]))  # one line is two names'
        self.assertIsNone(consumers._owned(mod, [(7, 0)]))  # a deletion between two statements
        uses = consumers.parse("/r/v.ts", "import { n } from './n';\nexport const MAX = 130;\nexport function check(n) {\n"
                               "  return n > MAX;\n}\nexport const strict = (n) => check(n);\nexport const other = 1;\n")  # fmt: skip
        self.assertEqual(consumers._owned(uses, [(1, 1), (2, 1)]), {"MAX"})  # an import goes with the ticket's export
        self.assertIsNone(consumers._owned(uses, [(1, 1), (2, 1)], imports=False))  # a later one may reach them all
        self.assertEqual(consumers._readers(uses, {"MAX"}), {"MAX", "check", "strict"})  # what reads it changes too

    def test_no_commit_in_a_dirty_tree_is_a_gap_and_dirty_seeds_it_only_when_asked(self):
        (self.web / "src/ui/Table.tsx").write_text("export const Table = () => <table border />;\n")
        (self.web / "src/ui/New.tsx").write_text("export const New = 1;\n")  # untracked
        (self.web / "notes.md").write_text("x\n")  # no source: no gap
        found = self.walk("--ticket", "PROJ-99", "--repo", str(self.web))
        self.assertEqual(found["routes"], [])
        gap = [u for u in found["unresolved"] if u["kind"] == "dirty-tree"]
        self.assertEqual([u["files"] for u in gap], [["src/ui/New.tsx", "src/ui/Table.tsx"]])
        self.assertIn("--dirty", gap[0]["text"])
        dirty = self.walk("--ticket", "PROJ-99", "--dirty", "--repo", str(self.web))
        self.assertEqual(sorted(self.routes(dirty)), ["/", "/stats"])
        self.assertIn({"seed": "--dirty", "files": ["src/ui/New.tsx", "src/ui/Table.tsx"]}, dirty["seeds"])
        self.assertNotIn("dirty-tree", [u["kind"] for u in dirty["unresolved"]])
        alone = self.walk("--dirty", "--repo", str(self.web))  # --dirty is a seed of its own
        self.assertEqual(sorted(self.routes(alone)), ["/", "/stats"])

    def test_a_ticket_that_changes_only_backend_source_is_a_change_not_read_gap(self):
        self.commit(
            "PROJ-7 apply the limit on the server", {"svc/Orders/Limits.cs": "class Limits { int Max = 140; }\n"}
        )
        found = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))
        self.assertEqual(found["routes"], [])
        [gap] = found["unresolved"]
        self.assertEqual(gap["kind"], "change-not-read")
        self.assertEqual(
            gap["text"],
            "PROJ-7's commits change 1 backend source file the walk does not read (svc/Orders/Limits.cs): "
            "the pages it affects are not searched",
        )

    def test_frontend_and_backend_changes_walk_the_frontend_and_gap_the_backend(self):
        self.commit(
            "PROJ-7 table and api",
            {"src/ui/Table.tsx": "export const Table = () => <table b />;\n", "api/views.py": "def table(): ...\n"},
        )
        found = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))
        [commit] = found["ticket"]["commits"]
        self.assertEqual(
            (commit["files"], commit["seeds"]), (["api/views.py", "src/ui/Table.tsx"], ["src/ui/Table.tsx"])
        )
        self.assertEqual(sorted(self.routes(found)), ["/", "/stats"])
        self.assertEqual(
            [(u["kind"], u["files"]) for u in found["unresolved"]], [("change-not-read", ["api/views.py"])]
        )

    def test_styles_data_and_docs_the_walk_does_not_read_are_no_gap(self):
        self.commit(
            "PROJ-7 restyle the table",
            {
                "src/ui/Table.tsx": "export const Table = () => <table b />;\n",
                "src/ui/table.scss": "table { border: 1px; }\n",
                "src/i18n/en.json": '{"table": "Table"}\n',
                "docs/table.md": "# Table\n",
            },
        )
        found = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))
        self.assertEqual(sorted(self.routes(found)), ["/", "/stats"])
        self.assertEqual(found["unresolved"], [])

    def test_backend_tests_and_generated_code_are_no_gap(self):
        self.commit(
            "PROJ-7 limit and its tests",
            {
                "svc/Orders/Limits.cs": "class Limits { int Max = 140; }\n",
                "svc/Orders/OrdersTests.cs": "class OrdersTests {}\n",
                "svc/tests/test_limits.py": "def test_max(): ...\n",
                "svc/Api.g.cs": "class Api {}\n",
                "svc/fixtures/orders.fixture.py": "ORDERS = []\n",
            },
        )
        [gap] = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))["unresolved"]
        self.assertEqual(gap["files"], ["svc/Orders/Limits.cs"])

    def test_a_long_list_of_backend_files_names_three_and_counts_the_rest(self):
        self.commit("PROJ-7 rename the limit", {f"svc/Orders/Step{i}.cs": f"class Step{i} {{}}\n" for i in range(7)})
        [gap] = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))["unresolved"]
        self.assertEqual(len(gap["files"]), 7)
        self.assertIn(
            "change 7 backend source files the walk does not read (svc/Orders/Step0.cs, svc/Orders/Step1.cs, "
            "svc/Orders/Step2.cs and 4 more): the pages they affect",
            gap["text"],
        )

    def test_a_repo_folder_inside_a_larger_git_repository_seeds_its_own_files_and_gaps_the_others(self):
        mono = self.t / "mono"
        mono.mkdir()
        git_repo(mono, {**{f"web/{k}": v for k, v in SPA.items()}, "api/views.py": "def table(): ...\n"})
        self.commit(
            "PROJ-7 table and api",
            {"web/src/ui/Table.tsx": "export const Table = () => <table b />;\n", "api/views.py": "def t(): ...\n"},
            repo=mono,
        )
        found = self.walk("--ticket", "PROJ-7", "--repo", str(mono / "web"))
        self.assertEqual([c["files"] for c in found["ticket"]["commits"]], [["src/ui/Table.tsx"]])
        self.assertEqual(sorted(self.routes(found)), ["/", "/stats"])
        self.assertEqual(  # the backend file outside the folder is no seed, but the plan knows it was not read
            [(u["kind"], u["files"]) for u in found["unresolved"]], [("change-not-read", ["mono/api/views.py"])]
        )
        self.assertEqual(
            self.git_verbs(), {"ls-files", "log", "rev-parse", "show", "diff"}
        )  # where the folder sits: reads only

    def test_a_ticket_that_changes_only_files_outside_a_repo_subfolder_is_a_change_not_read_gap(self):
        mono = self.t / "mono"
        mono.mkdir()
        git_repo(mono, {f"web/{k}": v for k, v in SPA.items()})
        self.commit("PROJ-7 apply the limit on the server", {"api/Orders/Limits.cs": "class Limits {}\n"}, repo=mono)
        found = self.walk("--ticket", "PROJ-7", "--repo", str(mono / "web"))
        self.assertEqual((found["routes"], [c["files"] for c in found["ticket"]["commits"]]), ([], [[]]))
        [gap] = found["unresolved"]
        self.assertEqual(
            (gap["kind"], gap["file"], gap["files"]), ("change-not-read", "PROJ-7", ["mono/api/Orders/Limits.cs"])
        )
        self.assertEqual(
            gap["text"],
            "PROJ-7's commits change 1 backend source file the walk does not read, outside the --repo folders "
            "(mono/api/Orders/Limits.cs): the pages it affects are not searched",
        )

    def test_backend_files_in_dependency_or_build_folders_are_no_gap_but_bin_scripts_are(self):
        mono = self.t / "mono"
        mono.mkdir()
        git_repo(mono, {f"web/{k}": v for k, v in SPA.items()})
        built = {"vendor/foo/Bar.php": "<?php class Bar {}\n", "obj/Gen.cs": "class Gen {}\n"}
        self.commit("PROJ-7 bump the vendored lib", {**built, "web/obj/Gen.cs": "class Gen {}\n"}, repo=mono)
        found = self.walk("--ticket", "PROJ-7", "--repo", str(mono / "web"))
        self.assertNotIn("change-not-read", [u["kind"] for u in found["unresolved"]])
        scripts = {"bin/tool.py": "x = 1\n", "src/api/x.py": "x = 1\n", "web/bin/run.py": "x = 1\n"}
        self.commit("PROJ-8 the scripts and the vendored lib", {**built, **scripts}, repo=mono)
        found = self.walk("--ticket", "PROJ-8", "--repo", str(mono / "web"))
        [gap] = [u for u in found["unresolved"] if u["kind"] == "change-not-read"]
        self.assertEqual(gap["files"], ["mono/bin/tool.py", "mono/src/api/x.py", "mono/web/bin/run.py"])

    def test_files_inside_and_outside_several_repo_subfolders_make_one_gap(self):
        mono = self.t / "mono"
        mono.mkdir()
        admin = {"admin/src/main.ts": "import { x } from './x';\n", "admin/src/x.ts": "export const x = 1;\n"}
        git_repo(mono, {**{f"web/{k}": v for k, v in SPA.items()}, **admin})
        self.commit(
            "PROJ-7 limits everywhere",
            {
                "web/svc/Limits.cs": "class Limits {}\n",  # inside web: backend the walk does not read
                "admin/src/x.ts": "export const x = 2;\n",  # inside admin: a seed, no gap
                "api/views.py": "def t(): ...\n",  # outside both: backend
                "shared/ui/Button.tsx": "export const Button = () => <b />;\n",  # outside both: frontend never read
                "api/tests/test_views.py": "def test_t(): ...\n",  # a test: never counts
                "README.md": "# mono\n",  # docs: never count
            },
            repo=mono,
        )
        found = self.walk("--ticket", "PROJ-7", "--repo", str(mono / "web"), "--repo", str(mono / "admin"))
        [commit] = found["ticket"]["commits"]
        self.assertEqual(commit["seeds"], ["admin/src/x.ts"])
        # admin's seed reaches no route: a no-route spot besides the gap
        [gap] = [u for u in found["unresolved"] if u["kind"] == "change-not-read"]
        self.assertEqual(  # one file outside: every file named from the top-level, on one base
            gap["files"], ["mono/api/views.py", "mono/shared/ui/Button.tsx", "mono/web/svc/Limits.cs"]
        )
        self.assertEqual(
            gap["text"],
            "PROJ-7's commits change 3 source files the walk does not read, 2 of them outside the --repo folders "
            "(mono/api/views.py, mono/shared/ui/Button.tsx, mono/web/svc/Limits.cs): the pages they affect are not "
            "searched",
        )

    def test_built_vendored_and_generated_frontend_files_outside_the_repo_folders_are_no_gap(self):
        mono = self.t / "mono"
        mono.mkdir()
        git_repo(mono, {f"web/{k}": v for k, v in SPA.items()})
        self.commit(
            "PROJ-7 the shared button",
            {
                "dist/app.js": "var a = 1;\n",  # built output: a folder the walk skips
                "node_modules/ui/index.js": "export {};\n",
                "shared/api.generated.ts": "export const api = {};\n",  # generated
                "shared/ui/app.min.js": "var b;\n",
                "shared/ui/Button.tsx": "export const Button = () => <b />;\n",
            },
            repo=mono,
        )
        [gap] = self.walk("--ticket", "PROJ-7", "--repo", str(mono / "web"))["unresolved"]
        self.assertEqual(gap["files"], ["mono/shared/ui/Button.tsx"])

    def test_no_commit_and_a_development_field_with_pull_requests_is_a_discovery_gap(self):
        self.commit("PROJ-90 raise the limit", {"src/lib/limits.ts": "export const max = 140;\n"})
        json_only = DEV_FIELD.split("json=", 1)[1][:-1]  # a site that gives the summary's JSON alone
        for field in (DEV_FIELD, json_only):
            with self.subTest(field[:12]):
                self.calls.clear()
                view = {"summary": "Agency label", "customfield_10000": field, "customfield_10011": "Epic name"}
                found = self.walk("src/ui/Table.tsx", "--ticket", "PROJ-9", "--repo", str(self.web), view=view)
                self.assertEqual(sorted(self.routes(found)), ["/", "/stats"])  # the named seeds still walk
                self.assertEqual(found["ticket"], {"key": "PROJ-9", "commits": [], "pull_requests": 2})
                [gap] = found["unresolved"]
                self.assertEqual((gap["kind"], gap["file"]), ("change-not-local", "PROJ-9"))
                self.assertIn("2 pull requests for PROJ-9", gap["text"])
                self.assertIn("not in the local source", gap["text"])
                self.assertEqual(  # one read-only view, every field: the Development field's id differs per site
                    self.acli_calls(),
                    [["/usr/bin/acli", "jira", "workitem", "view", "PROJ-9", "--fields", "*all", "--json"]],
                )
                self.assertEqual(self.git_verbs(), {"ls-files", "log", "diff"})  # diff: whether the tree is dirty

    def test_no_commit_and_no_development_info_walks_the_named_seeds_without_a_gap(self):
        named = self.walk("src/ui/Table.tsx", "--repo", str(self.web))
        plain = self.t / "plain"  # no git repository: no commit to find
        plain.mkdir()
        (plain / "x.js").write_text("export const x = 1;\n")
        cases = {
            "no acli": None,
            "acli fails": "Error: unauthorized: run acli jira auth login",
            "no Development field": {"summary": "Agency label"},
            "an empty one": {"summary": "Agency label", "customfield_10000": "{}"},
            "no pull request": {
                "customfield_10000": DEV_FIELD.replace("stateCount=2", "stateCount=0").replace('"count":2', '"count":0')
            },
            "the word in a text field": {"customfield_10020": "see pullrequest={stateCount=3}"},
        }
        for name, view in cases.items():
            with self.subTest(name):
                found = self.walk("src/ui/Table.tsx", "--ticket", "PROJ-9", "--repo", str(self.web), view=view)
                self.assertEqual(found["unresolved"], [])
                self.assertEqual(found["ticket"]["commits"], [])
                self.assertIn(found["ticket"]["pull_requests"], (None, 0))
                self.assertEqual({k: v for k, v in found.items() if k != "ticket"}, named)
        found = self.walk("--ticket", "PROJ-9", "--repo", str(plain))
        self.assertEqual((found["routes"], found["ticket"]["commits"]), ([], []))
        self.assertNotIn("change-not-local", {u["kind"] for u in found["unresolved"]})

    def test_a_git_history_that_cannot_be_read_is_a_gap_not_no_commits(self):  # audit: a hung git read as none
        self.commit("PROJ-7: a border", {"src/ui/Table.tsx": "export const Table = () => <table b />;\n"})
        for why, error in (("timed out", subprocess.TimeoutExpired("git", 30)), ("failed", None)):

            def run(argv, error=error, **kw):
                self.calls.append(list(argv))
                if argv[0] == "git" and "log" in argv:
                    if error:
                        raise error
                    return done(128, err="fatal: bad object HEAD")
                return REAL_RUN(argv, **kw)

            with self.subTest(why), mock.patch.object(subprocess, "run", side_effect=run):
                found = walk(self, "--ticket", "PROJ-7", "--repo", str(self.web))
                self.assertEqual(
                    [(u["kind"], u["file"]) for u in found["unresolved"]], [("history-not-read", "PROJ-7")]
                )
                self.assertEqual((found["ticket"]["commits"], found["routes"]), ([], []))
                self.assertEqual(
                    self.acli_calls(), []
                )  # unknown commits: Jira's count can't say the change isn't local
            core.GIT_SLOW.clear()

    def test_a_deleted_page_component_is_a_change_the_walk_does_not_read(self):  # audit: neither seed nor gap
        self.commit("Add a badge", {"src/ui/Old.tsx": "export const Old = () => <i />;\n"})
        git(self.web, "rm", "-q", "src/ui/Old.tsx")
        git(self.web, "commit", "-qm", "PROJ-7: drop the old badge")
        found = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))
        [gap] = found["unresolved"]
        self.assertEqual((gap["kind"], gap["files"]), ("change-not-read", ["src/ui/Old.tsx"]))

    def test_a_component_named_with_a_test_word_is_walked_to_its_page(self):  # #215
        for comp, folder in (("SelfTest", "components"), ("ProductSpecs", "components"), ("Panel", "speed-test")):
            with self.subTest(comp):
                app = self.t / f"diag-{comp}"
                app.mkdir()
                git_repo(app, {
                    "src/routes.tsx": "import { Diag } from './pages/Diag';\n"
                    "export const routes = [{ path: '/diag', element: <Diag /> }];\n",
                    "src/pages/Diag.tsx": f"import {{ {comp} }} from '../{folder}/{comp}';\n"
                    f"export const Diag = () => <{comp} />;\n",
                    f"src/{folder}/{comp}.tsx": f"export const {comp} = () => <button>Run</button>;\n",
                })  # fmt: skip
                self.commit(
                    "PROJ-21 label", {f"src/{folder}/{comp}.tsx": f"export const {comp} = () => <b>Go</b>;\n"}, app
                )
                found = self.walk("--ticket", "PROJ-21", "--repo", str(app))
                self.assertEqual(self.routes(found), {"/diag": [f"src/{folder}/{comp}.tsx", "src/pages/Diag.tsx"]})
                self.assertEqual(found["unresolved"], [])

    def test_a_changed_template_the_walk_has_no_module_for_is_a_gap_a_test_is_not(self):  # #215
        self.commit(
            "PROJ-7: the zone template and its test",
            {
                "src/app/zone.component.html": "<p>zone</p>\n",
                "src/ui/Table.test.tsx": "it('renders', () => {});\n",
                "src/__tests__/table.ts": "it('renders', () => {});\n",
            },
        )
        found = self.walk("--ticket", "PROJ-7", "--repo", str(self.web))
        [gap] = found["unresolved"]
        self.assertEqual((gap["kind"], gap["files"]), ("change-not-read", ["src/app/zone.component.html"]))

    def test_a_ticket_key_is_checked_and_a_walk_needs_seeds_or_a_ticket(self):
        for args in (("--ticket", "not a key", "--repo", str(self.web)), ("--ticket", "--repo", str(self.web))):
            with self.subTest(args):
                code, out, err = cli("consumers", *args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("qa-mem", err)
        self.assertEqual(self.calls, [])

    def test_the_same_commits_give_the_same_output_every_time(self):
        self.commit("PROJ-7: a border", {"src/ui/Table.tsx": "export const Table = () => <table b />;\n"})
        first = self.walk("src/lib/limits.ts", "--ticket", "PROJ-7", "--repo", str(self.web))
        again = self.walk("--ticket", "proj-7", "src/lib/limits.ts", "--repo", str(self.web))
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(first, sort_keys=True))
        self.assertEqual(sorted(self.routes(first)), ["/", "/stats", "/zones"])


class SavedWalk(Rendering):
    """`--save` keeps the walk in the run folder, and REPORT.md counts its unresolved spots as discovery gaps (in plain
    words: their text is code) under Not checked."""

    RUN = {**RUN1, "cases": [{**c, "evidence_error": "no screenshot tool"} for c in RUN1["cases"]]}

    def test_the_saved_walk_is_the_printed_one(self):
        d = self.rundir("2026-11-23-PROJ-1", plan=PLAN1_ANSWERED)
        printed = walk(self, *SEEDS, "--repo", str(APP), "--save", str(d))
        self.assertEqual(json.loads(run_folder.consumers(d).read_text()), printed)

    def test_the_report_lists_its_unresolved_spots_as_discovery_gaps(self):
        d, before = self.render_run([("form", self.RUN)], plan=PLAN1_ANSWERED)
        self.assertNotIn("Could not confirm", before)
        walk(self, *SEEDS, "--repo", str(APP), "--save", str(d))
        report.write_report(d)
        after = (d / "REPORT.md").read_text()
        self.assertIn(
            "\n- Could not confirm: 2 places in the code the automatic dependency search could not follow.\n",
            section(after, "Not checked"),
        )
        for code in ("ReportsPage.jsx", "summary.js", "terms.jsx"):
            self.assertNotIn(code, after)
        self.assertEqual(report_invariants.written(d), [])

    def test_a_walk_with_nothing_unresolved_adds_no_gap(self):
        web = self.t / "web"
        web.mkdir()
        git_repo(web, SPA)
        d, before = self.render_run([("form", self.RUN)], plan=PLAN1_ANSWERED)
        walk(self, "src/ui/Table.tsx", "--repo", str(web), "--save", str(d))
        report.write_report(d)
        self.assertEqual((d / "REPORT.md").read_text(), before)


# ---------- `--route`: the walk from a page down to its components, then up to the other pages sharing them ----------
LAZY_BACKTICK = {  # brain #102: a lazy page imported through a backtick literal, a const's and a route object's
    "src/main.tsx": "import { AppRoutes } from './AppRoutes';\nrender(<AppRoutes />);\n",
    "src/AppRoutes.tsx": (
        "import { Route, Routes } from 'react-router-dom';\n"
        "import React from 'react';\n"
        "const ZonesPage = React.lazy(() => import(`./pages/Zones`));\n"
        "export const more = [{ path: '/sites', lazy: () => import(`./pages/Sites`) }];\n"
        "export const AppRoutes = () => (\n  <Routes>\n"
        '    <Route path="/zones" element={<ZonesPage />} />\n'
        "  </Routes>\n);\n"
    ),
    "src/pages/Zones.tsx": "import { max } from '../lib/limits';\nexport default function Zones() { return max; }\n",
    "src/pages/Sites.tsx": "import { max } from '../lib/limits';\nexport default () => max;\n",
    "src/lib/limits.ts": "export const max = 130;\n",
}
PAGES = ("Zones", "Sites", "Alerts", "Reports", "Users", "Roles", "Maps", "Logs", "Devices", "Plans")
DEPS = '{"dependencies": {"react": "18", "react-router-dom": "6", "@apollo/client": "3"}}'
EXPORT_CALL = "const exportZones = () => fetch('/api/zones/export');\n"  # a REST call two pages make
SHELL = "import { AppRoutes } from './AppRoutes';\nrender(<AppRoutes />);\n"


def router(pages, paths=None):
    """An app's router file: one <Route> per page at /<page> (or `paths`' path), each imported from ./pages/<Page>."""
    paths = paths or {}
    imports = "".join(f"import {{ {p} }} from './pages/{p}';\n" for p in pages)
    tags = "".join(f'    <Route path="{paths.get(p, "/" + p.lower())}" element={{<{p} />}} />\n' for p in pages)
    return (
        "import { Route, Routes } from 'react-router-dom';\n"
        + imports
        + f"export const AppRoutes = () => (\n  <Routes>\n{tags}  </Routes>\n);\n"
    )


def hub_page(name, extra=""):
    """A page of the hub app: the monolithic root store, the primitive barrel's Button and the app-wide CurrentUser
    query, as every page has them."""
    return (
        "import { gql } from '@apollo/client';\n"
        "import { rootStore } from '../store/root';\n"
        "import { Button } from '../ui';\n"
        + extra
        + "const me = gql`query CurrentUser { me { id } }`;\n"
        + f"export const {name} = () => <Button onClick={{() => rootStore.load(me)}} />;\n"
    )


ROUTE_EXTRA = {
    "Zones": "import { ZoneCard } from '../domain/ZoneCard';\nimport { useGetZonesQuery } from '../gql/zones';\n"
    + EXPORT_CALL,
    "Maps": "import { ZoneCard } from '../domain/ZoneCard';\n",
    "Logs": EXPORT_CALL,
}
HUB_WEB = {  # ten pages: every one imports the root store, the primitive barrel's Button and the CurrentUser query
    "package.json": DEPS,
    "src/main.tsx": SHELL,
    "src/AppRoutes.tsx": router(PAGES),
    "src/store/root.ts": "import { gql } from '@apollo/client';\nexport const rootStore = { load: (q) => q };\n",
    "src/ui/index.ts": "export { Button } from './Button';\nexport { Table } from './Table';\n",
    "src/ui/Button.tsx": "export const Button = (p) => <button {...p} />;\n",
    "src/ui/Table.tsx": "export const Table = () => <table />;\n",
    "src/domain/ZoneCard.tsx": "import { Table } from '../ui';\nexport const ZoneCard = () => <Table />;\n",
    "src/gql/zones.ts": "import { gql } from '@apollo/client';\n"
    "export const GetZonesDocument = gql`\n  query GetZones {\n    zones { id }\n  }\n`;\n"
    "export function useGetZonesQuery() { return GetZonesDocument; }\n",
    **{f"src/pages/{p}.tsx": hub_page(p, ROUTE_EXTRA.get(p, "")) for p in PAGES},
}
HUB_ADMIN = {  # a second app (its own iframe in the shell) that runs the same GetZones query
    "package.json": DEPS,
    "src/main.tsx": SHELL,
    "src/AppRoutes.tsx": router(("ZoneReport", "Audit"), {"ZoneReport": "/zone-report"}),
    "src/pages/ZoneReport.tsx": "import { gql } from '@apollo/client';\n"
    "const q = gql`query GetZones { zones { id name } }`;\nexport const ZoneReport = () => q;\n",
    "src/pages/Audit.tsx": "export const Audit = () => null;\n",
}


class RouteWalk(Base):
    """`--route` (roadmap phase 4, ADR 0014 as amended 2026-12-06): from a page's route file down to the components,
    queries and calls it uses, then up to every other page that shares a component or runs the same query or call,
    stopping at structural hubs (a module more than half the app's routes reach, at least 8) and naming them."""

    repo = SmallRepos.repo

    def route(self, *args):
        return walk(self, "--route", *args)

    def hub_apps(self):
        return self.repo(HUB_WEB, name="web"), self.repo(HUB_ADMIN, name="admin")

    def test_a_backtick_quoted_lazy_import_names_its_page(self):  # (a)
        found = walk(self, "src/lib/limits.ts", "--repo", str(self.repo(LAZY_BACKTICK)))
        self.assertEqual(
            {r["route"]: (r["component"], r["file"]) for r in found["routes"]},
            {"/sites": ("Sites", "src/pages/Sites.tsx"), "/zones": ("ZonesPage", "src/pages/Zones.tsx")},
        )
        self.assertEqual(found["unresolved"], [])

    def test_the_walk_stops_at_hubs_and_reaches_only_the_pages_sharing_a_component_or_an_operation(self):  # (b)
        web, admin = self.hub_apps()
        found = self.route("/zones", "--repo", str(web), "--repo", str(admin))
        self.assertEqual((found["mode"], found["route"]), ("route", "/zones"))
        self.assertEqual(found["entry_files"], ["web/src/pages/Zones.tsx"])
        self.assertEqual(
            {c["file"]: c["chain"] for c in found["components"]},
            {
                "web/src/domain/ZoneCard.tsx": ["web/src/pages/Zones.tsx", "web/src/domain/ZoneCard.tsx"],
                "web/src/gql/zones.ts": ["web/src/pages/Zones.tsx", "web/src/gql/zones.ts"],
                "web/src/ui/Table.tsx": [
                    "web/src/pages/Zones.tsx", "web/src/domain/ZoneCard.tsx", "web/src/ui/Table.tsx",
                ],
            },
        )  # fmt: skip
        # not every page of the app, as an unpruned walk through the store or the Button would reach
        self.assertEqual(
            {r["route"]: (r["chain"], r.get("operations")) for r in found["routes"]},
            {
                "/maps": (["web/src/domain/ZoneCard.tsx", "web/src/pages/Maps.tsx"], None),
                "/logs": (["web/src/pages/Logs.tsx"], ["GET /api/zones/export"]),
                "/zone-report": (["admin/src/pages/ZoneReport.tsx"], ["POST /graphql#GetZones"]),
            },
        )
        self.assertEqual(
            found["pruned_hubs"],
            [
                {"file": "POST /graphql#CurrentUser", "routes_reached": 10, "kind": "operation"},
                {"file": "web/src/store/root.ts", "routes_reached": 10, "kind": "module"},
                {"file": "web/src/ui/Button.tsx", "routes_reached": 10, "kind": "module"},
                {"file": "web/src/ui/index.ts", "routes_reached": 10, "kind": "barrel"},
            ],
        )
        self.assertEqual(
            found["shared_operations"],
            [
                {
                    "operation": "GET /api/zones/export", "kind": "rest", "files": ["web/src/pages/Zones.tsx"],
                    "callers": ["web/src/pages/Logs.tsx"], "routes": ["/logs"],
                },
                {
                    "operation": "POST /graphql#GetZones", "kind": "graphql", "files": ["web/src/pages/Zones.tsx"],
                    "callers": ["admin/src/pages/ZoneReport.tsx"], "routes": ["/zone-report"],
                },
            ],
        )  # fmt: skip
        self.assertEqual(found["unresolved"], [])
        self.assertEqual(sorted(found["repo_heads"]), sorted(os.path.realpath(r) for r in (web, admin)))

    def test_a_small_app_below_the_floor_of_8_routes_prunes_nothing(self):
        web = self.repo({**HUB_WEB, "src/AppRoutes.tsx": router(("Zones", "Maps", "Logs"))})
        found = self.route("/zones", "--repo", str(web))
        self.assertEqual(found["pruned_hubs"], [])
        self.assertIn("src/store/root.ts", [c["file"] for c in found["components"]])
        self.assertEqual(sorted(r["route"] for r in found["routes"]), ["/logs", "/maps"])

    def test_a_section_route_is_a_section_host_spot_and_an_unknown_route_a_route_entry_spot(self):  # (c)
        self.config(sectionHosts=["/workspace"])
        web = self.repo(GraphqlAndSections.SECTIONS)
        found = self.route("/workspace#/section/rec/settings/entry%2fexit", "--repo", str(web))
        self.assertEqual(found["entry_files"], ["src/Workspace.tsx"])
        self.assertEqual(
            [(u["kind"], u["file"], u["host"]) for u in found["unresolved"]],
            [("section-host", "/workspace#/section/rec/settings/entry%2fexit", "/workspace")],
        )
        self.assertIn("section tree", found["unresolved"][0]["text"])
        self.assertIn("src/EntryExit.tsx", [c["file"] for c in found["components"]])
        nowhere = self.route("/nowhere", "--repo", str(web))
        self.assertEqual((nowhere["entry_files"], nowhere["components"], nowhere["routes"]), ([], [], []))
        self.assertEqual([(u["kind"], u["file"]) for u in nowhere["unresolved"]], [("route-entry", "/nowhere")])

    def test_a_shell_route_starts_from_its_module_page_and_the_repos_come_from_the_code_map(self):
        web = self.repo(MODULE)
        map_rows(web, MENU_ROW)
        found = self.route("/traffic/zones")  # no --repo: the code map's folder
        self.assertEqual(found["repos"], [os.path.realpath(web)])
        self.assertEqual(found["entry_files"], ["src/pages/Zones.tsx"])
        self.assertEqual(
            [(r["route"], r["chain"]) for r in found["routes"]],
            [("/m/stats", ["src/lib/limits.ts", "src/pages/Stats.tsx"])],
        )

    def test_the_repos_come_from_config_source_paths_and_the_walk_is_saved(self):
        web, _ = self.hub_apps()
        self.config(sourcePaths=[str(web)])
        d = self.rundir()
        found = self.route("/maps", "--save", str(d))
        self.assertEqual(found["repos"], [os.path.realpath(web)])
        self.assertEqual([r["route"] for r in found["routes"]], ["/zones"])
        self.assertEqual(json.loads(run_folder.consumers_routes(d).read_text()), found)

    def test_a_second_routes_walk_joins_the_first_in_the_saved_walk(self):
        """Found by the architecture review (v0.84.0): an exploration of two pages saved each target's walk over the
        last one, so only the last target's routes and discovery gaps reached the lint and the report."""
        from qa_sdet import saved_walk

        web, _ = self.hub_apps()
        self.config(sourcePaths=[str(web)])
        d = self.rundir()
        maps = self.route("/maps", "--save", str(d))
        zones = self.route("/zones", "--save", str(d))
        saved = json.loads(run_folder.consumers_routes(d).read_text())
        self.assertEqual((saved["mode"], saved["targets"]), ("route", [maps, zones]))  # each walk whole, oldest first
        walk = saved_walk.read(d)  # the readers' one read: what both walks reached
        self.assertEqual(
            (walk.state, sorted({r["route"] for r in walk.routes})), ("saved", ["/logs", "/maps", "/zones"])
        )
        again = self.route("/maps", "--save", str(d))  # the same route again replaces its own walk
        saved = json.loads(run_folder.consumers_routes(d).read_text())
        self.assertEqual(saved["targets"], [zones, again])
        keys = [json.dumps(r, sort_keys=True) for r in saved["routes"]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_the_saved_walk_keeps_each_spot_once_and_each_repos_oldest_head(self):
        from qa_sdet import saved_walk

        d = self.rundir()
        spot = lambda text: {"kind": "alias", "file": "src/a.ts", "line": 1, "text": text}
        reached = {"route": "/x", "component": "X", "file": "src/X.tsx", "chain": ["src/Card.tsx", "src/X.tsx"]}
        a = {"mode": "route", "route": "/a", "repos": ["/r"], "repo_heads": {"/r": "h1"}, "routes": [reached],
             "unresolved": [spot("one")]}  # fmt: skip
        b = {**a, "route": "/b", "repo_heads": {"/r": "h2"}, "unresolved": [spot("one"), spot("two")]}
        saved_walk.save(d, a)
        self.assertEqual(json.loads(run_folder.consumers_routes(d).read_text()), a)  # one route: the walk as it is
        saved_walk.save(d, b)
        saved = json.loads(run_folder.consumers_routes(d).read_text())
        self.assertEqual([u["text"] for u in saved["unresolved"]], ["one", "two"])
        self.assertEqual((saved["routes"], saved["repos"]), ([reached], ["/r"]))
        self.assertEqual(saved["repo_heads"], {"/r": "h1"})  # /a's walk is older than HEAD: the lint still says so
        walk = saved_walk.read(d)
        self.assertEqual((walk.unresolved, walk.repo_heads, walk.ticket), (["one", "two"], {"/r": "h1"}, ""))
        change = {"ticket": {"key": "PROJ-1"}, "routes": [], "unresolved": []}
        saved_walk.save(d, change)  # a change's walk is no route's: it is kept in its own file
        self.assertEqual(json.loads(run_folder.consumers(d).read_text()), change)
        self.assertEqual(saved_walk.read(d).ticket, "PROJ-1")
        saved_walk.save(d, a)  # and a route's walk leaves it there (found by audit: it replaced the ticket's)
        self.assertEqual(json.loads(run_folder.consumers(d).read_text()), change)

    def test_a_walk_of_no_target_is_left_out_of_the_read(self):
        """Found by audit: a walk of a mistyped or wrong route stayed joined for good, its `route-entry` spot a
        discovery gap that held the report's Confidence down; read with the plan's targets keeps their walks alone."""
        from qa_sdet import saved_walk

        d = self.rundir()
        spot = lambda text: {"kind": "route-entry", "file": "", "line": 0, "text": text}
        a = {"mode": "route", "route": "/zones", "repos": ["/r"], "repo_heads": {"/r": "h1"},
             "routes": [{"route": "/maps"}], "unresolved": []}  # fmt: skip
        typo = {**a, "route": "/zonez", "routes": [], "unresolved": [spot("no route /zonez")]}
        saved_walk.save(d, typo)
        saved_walk.save(d, a)
        self.assertEqual(saved_walk.read(d).unresolved, ["no route /zonez"])  # no targets: every walk
        walk = saved_walk.read(d, ["/zones/"])  # a target as workspace.page_key reads it
        self.assertEqual(
            (walk.unresolved, walk.routes, walk.walks), ([], [{"route": "/maps"}], {"/zones": {"/r": "h1"}})
        )
        saved_walk.save(d, a | {"route": "/elsewhere"})
        self.assertEqual(saved_walk.read(d, ["/nothing"]).state, "missing")  # the plan's targets have no walk yet

    def test_route_walks_saved_at_once_all_join(self):
        """Found by audit: the read, join and write took no lock, so walks of several routes saved at once (the
        skill's parallel calls) each joined only itself to the old file, and the last write won."""
        import threading
        import time

        from qa_sdet import run_folder as rf
        from qa_sdet import saved_walk

        d, real = self.rundir(), rf.read

        def slow(path):
            said = real(path)
            time.sleep(0.05)  # every writer reads before any writes, as two processes can
            return said

        walks = [{"mode": "route", "route": f"/p{n}", "routes": [], "unresolved": []} for n in range(5)]
        with mock.patch.object(saved_walk.run_folder, "read", side_effect=slow):
            threads = [threading.Thread(target=saved_walk.save, args=(d, w)) for w in walks]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        saved = json.loads(run_folder.consumers_routes(d).read_text())
        self.assertEqual(sorted(w["route"] for w in saved["targets"]), [w["route"] for w in walks])

    def test_route_takes_no_seeds_ticket_or_dirty_and_needs_a_source_folder(self):
        web = str(self.repo(MODULE))
        for args in (
            ("--route", "/m/zones", "src/lib/limits.ts", "--repo", web),
            ("--route", "/m/zones", "--ticket", "PROJ-1", "--repo", web),
            ("--route", "/m/zones", "--dirty", "--repo", web),
            ("--route", "/m/zones"),  # no --repo, no sourcePaths, no code map
        ):
            with self.subTest(args):
                code, out, err = cli("consumers", *args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("--route", err)

    def test_a_ticket_walk_still_reaches_every_page_through_a_hub(self):  # (d): conservative, its output unchanged
        web = self.repo(HUB_WEB, name="web")
        (web / "src/store/root.ts").write_text("export const rootStore = { load: (q) => q, again: 1 };\n")
        git(web, "commit", "-qam", "PROJ-7: the store loads twice")
        with mock.patch("shutil.which", return_value=None):
            found = walk(self, "--ticket", "PROJ-7", "--repo", str(web))
        self.assertEqual(sorted(r["route"] for r in found["routes"]), sorted(f"/{p.lower()}" for p in PAGES))
        self.assertEqual(
            set(found),
            {"repos", "repo_heads", "seeds", "routers", "routes", "shells", "endpoints", "unresolved", "ticket"},
        )

    def test_126_narrowing_falls_back_on_destructuring_and_module_level_statements(self):
        """#126: destructuring or module-level statements referencing a changed export must seed every export."""
        files = {
            "src/lib/rules.js": (
                "export const config = {\n  limit: 5,\n};\n"
                "const { limit } = config;\n"
                "const rules = [];\n"
                "rules.push((n) => n <= config.limit);\n"
                "export function validate(n) { return n <= limit; }\n"
                "export function check(n) { return rules.every((r) => r(n)); }\n"
                "export function other() { return 1; }\n"
            ),
            "src/pages/Orders.js": "import { validate } from '../lib/rules';\nexport const Orders = () => validate(1);\n",
            "src/pages/Users.js": "import { check } from '../lib/rules';\nexport const Users = () => check(1);\n",
            "src/pages/Audit.js": "import { other } from '../lib/rules';\nexport const Audit = () => other();\n",
            "src/routes.js": (
                "import { Orders } from './pages/Orders';\n"
                "import { Users } from './pages/Users';\n"
                "import { Audit } from './pages/Audit';\n"
                "export const r = createBrowserRouter([\n"
                "  { path: '/orders', element: <Orders /> },\n"
                "  { path: '/users', element: <Users /> },\n"
                "  { path: '/audit', element: <Audit /> },\n"
                "]);\n"
            ),
        }
        repo = self.repo(files, name="nar126")
        p = repo / "src/lib/rules.js"
        p.write_text(p.read_text().replace("limit: 5,", "limit: 9,"))
        git(repo, "commit", "-qam", "PROJ-7: bump limit")
        with mock.patch("shutil.which", return_value=None):
            found = walk(self, "--ticket", "PROJ-7", "--repo", str(repo))
        reached = {r["route"] for r in found["routes"]}
        self.assertTrue({"/orders", "/users"}.issubset(reached), reached)

    def test_127_monorepo_workspace_package_import_reaches_app_routes(self):
        """#127: workspace packages imported by package name (`@acme/ui`) resolve to their local source entry."""
        mono = self.repo(
            {
                "package.json": json.dumps({"private": True, "workspaces": ["packages/*", "apps/*"]}),
                "packages/ui/package.json": json.dumps({"name": "@acme/ui", "main": "src/index.ts"}),
                "packages/ui/src/index.ts": 'export * from "./Button";\n',
                "packages/ui/src/Button.tsx": "export function Button() { return null; }\n",
                "apps/web/package.json": json.dumps(
                    {"name": "web", "dependencies": {"@acme/ui": "workspace:*", "react": "18"}}
                ),
                "apps/web/src/routes.tsx": (
                    "import { Orders } from './pages/Orders';\n"
                    "export const r = createBrowserRouter([{ path: '/orders', element: <Orders /> }]);\n"
                ),
                "apps/web/src/pages/Orders.tsx": 'import { Button } from "@acme/ui";\nexport const Orders = () => <Button />;\n',
            },
            name="mono127",
        )
        found = walk(self, "packages/ui/src/Button.tsx", "--repo", str(mono))
        self.assertEqual([r["route"] for r in found["routes"]], ["/orders"])
        self.assertEqual(found["unresolved"], [])

    def test_128_tsconfig_references_and_angular_load_children_parent_path(self):
        """#128: tsconfig `references` path aliases and Angular `loadChildren` preserving parent route path."""
        p_refs = self.repo(
            {
                "tsconfig.json": json.dumps({"files": [], "references": [{"path": "./tsconfig.app.json"}]}),
                "tsconfig.app.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}}),
                "src/lib/fmt.ts": "export const fmt = (x: number) => String(x);\n",
                "src/pages/Orders.tsx": "import { fmt } from '@/lib/fmt';\nexport const Orders = () => fmt(1);\n",
                "src/routes.tsx": "import { Orders } from './pages/Orders';\nexport const r = createBrowserRouter([{ path: '/orders', element: <Orders /> }]);\n",
            },
            name="refs128",
        )
        found = walk(self, "src/lib/fmt.ts", "--repo", str(p_refs))
        self.assertEqual([r["route"] for r in found["routes"]], ["/orders"])
        self.assertEqual(found["unresolved"], [])

        p_ng = self.repo(
            {
                "src/app/lib/fmt.ts": "export const fmt = (x: number) => String(x);\n",
                "src/app/admin/users.component.ts": "import { fmt } from '../lib/fmt';\nexport class UsersComponent { x = fmt(1); }\n",
                "src/app/admin/admin.module.ts": (
                    "import { UsersComponent } from './users.component';\n"
                    "export const m = RouterModule.forChild([{ path: 'users', component: UsersComponent }]);\n"
                ),
                "src/app/app-routing.module.ts": (
                    "export const r = RouterModule.forRoot([\n"
                    "  { path: 'admin', loadChildren: () => import('./admin/admin.module').then(m => m.AdminModule) }\n"
                    "]);\n"
                ),
            },
            name="ng128",
        )
        found_ng = walk(self, "src/app/lib/fmt.ts", "--repo", str(p_ng))
        self.assertEqual(
            [(r["route"], r["file"]) for r in found_ng["routes"]], [("admin/users", "src/app/admin/users.component.ts")]
        )

    def test_136_route_walk_matches_string_concatenated_rest_calls(self):
        """#136: string-concatenated REST calls (`"/api/rules/" + id + "/status"`) match template-literal callers."""
        repo = self.repo(
            {
                "src/pages/Zones.tsx": "export const Zones = (ruleId: string) => api.put(`/api/rules/${ruleId}/status`);\n",
                "src/pages/Rules.tsx": 'export const Rules = (id: string) => api.put("/api/rules/" + id + "/status");\n',
                "src/AppRoutes.tsx": (
                    "import { Zones } from './pages/Zones';\n"
                    "import { Rules } from './pages/Rules';\n"
                    "export const r = createBrowserRouter([\n"
                    "  { path: '/zones', element: <Zones /> },\n"
                    "  { path: '/rules', element: <Rules /> },\n"
                    "]);\n"
                ),
            },
            name="concat136",
        )
        found = self.route("/zones", "--repo", str(repo))
        self.assertIn("/rules", [r["route"] for r in found["routes"]])
        self.assertTrue(any(s["operation"] == "PUT /api/rules/:id/status" for s in found["shared_operations"]))

    def test_140_express_mount_prefix_and_graphql_root_fragment_resolution_and_gap(self):
        """#140: Express routes join their app.use mount prefix; Query fragments resolve or emit graphql-fragment gap."""
        app2 = self.repo(
            {
                "backend/server.js": 'app.use("/api/zones", require("./routes/zones"));\n',
                "backend/routes/zones.js": (
                    'router.get("/export", (req, res) => res.json([]));\n'
                    'router.get("/:id", (req, res) => res.json({}));\n'
                ),
                "frontend/src/pages/Zones.js": (
                    'export const Zones = (id) => { fetch("/api/zones/export"); fetch(`/api/zones/${id}`); };\n'
                ),
                "frontend/src/pages/Reports.js": 'export const Reports = () => fetch("/api/export");\n',
                "frontend/src/routes.js": (
                    "import { Zones } from './pages/Zones';\n"
                    "import { Reports } from './pages/Reports';\n"
                    "export const r = createBrowserRouter([\n"
                    "  { path: '/zones', element: <Zones /> },\n"
                    "  { path: '/reports', element: <Reports /> },\n"
                    "]);\n"
                ),
            },
            name="express140",
        )
        found = walk(self, "backend/routes/zones.js", "--repo", str(app2))
        self.assertEqual([r["route"] for r in found["routes"]], ["/zones"])
        self.assertEqual(found["unresolved"], [])

        # GraphQL root fragment: defined fragment is resolved; undefined fragment emits graphql-fragment gap
        gql_app = self.repo(
            {
                "backend/ZonesResolver.cs": (
                    '[ExtendObjectType("Query")]\n'
                    "public class ZonesResolver { public Task<List<Zone>> GetZonesAsync() => null; }\n"
                ),
                "frontend/src/pages/Zones.js": "export const Zones = () => gql`query ZoneList { all: zones { id } }`;\n",
                "frontend/src/pages/Dash.js": (
                    "export const Dash = () => gql`query Dash { ...DashRoot } fragment DashRoot on Query { zones { id } }`;\n"
                ),
                "frontend/src/pages/Ext.js": "export const Ext = () => gql`query Ext { ...ExternalRoot }`;\n",
                "frontend/src/routes.js": (
                    "import { Zones } from './pages/Zones';\n"
                    "import { Dash } from './pages/Dash';\n"
                    "import { Ext } from './pages/Ext';\n"
                    "export const r = createBrowserRouter([\n"
                    "  { path: '/zones', element: <Zones /> },\n"
                    "  { path: '/dash', element: <Dash /> },\n"
                    "  { path: '/ext', element: <Ext /> },\n"
                    "]);\n"
                ),
            },
            name="gql140",
        )
        found_gql = walk(self, "backend/ZonesResolver.cs", "--repo", str(gql_app))
        self.assertEqual(sorted(r["route"] for r in found_gql["routes"]), ["/dash", "/zones"])
        self.assertTrue(
            any(u["kind"] == "graphql-fragment" and u["fragment"] == "ExternalRoot" for u in found_gql["unresolved"])
        )

    def test_141_hub_pruning_counts_distinct_route_files_not_route_paths(self):
        """#141(1): a single page file bound to 9 routes must not turn its private module into a hub."""
        multi_routes = "\n".join(f"  {{ path: '/r{i}', element: <GenericList /> }}," for i in range(9))
        repo = self.repo(
            {
                "src/GenericTable.js": "export const GenericTable = () => null;\n",
                "src/pages/GenericList.js": "import { GenericTable } from '../GenericTable';\nexport const GenericList = () => <GenericTable />;\n",
                "src/pages/Other.js": "import { GenericTable } from '../GenericTable';\nexport const Other = () => <GenericTable />;\n",
                "src/pages/Solo.js": "export const Solo = () => null;\n",
                "src/routes.js": (
                    "import { GenericList } from './pages/GenericList';\n"
                    "import { Other } from './pages/Other';\n"
                    "import { Solo } from './pages/Solo';\n"
                    "export const r = createBrowserRouter([\n"
                    f"{multi_routes}\n"
                    "  { path: '/zones', element: <GenericList /> },\n"
                    "  { path: '/other', element: <Other /> },\n"
                    "  { path: '/solo', element: <Solo /> },\n"
                    "]);\n"
                ),
            },
            name="hub141",
        )
        found = self.route("/zones", "--repo", str(repo))
        self.assertEqual(found["pruned_hubs"], [])
        self.assertIn("src/GenericTable.js", [c["file"] for c in found["components"]])
        self.assertIn("/other", [r["route"] for r in found["routes"]])

    def test_source_routes_records_each_router_file_not_last_repo_file(self):
        """source_routes must attribute every route to its own router file even when non-router files sort after it."""
        from qa_sdet import consumers

        repo = self.repo(
            {
                "src/a_routes.tsx": (
                    "import { Zones } from './pages/Zones';\n"
                    "export const aRoutes = createBrowserRouter([{ path: '/zones', element: <Zones /> }]);\n"
                ),
                "src/b_routes.tsx": (
                    "import { Reports } from './pages/Reports';\n"
                    "export const bRoutes = createBrowserRouter([{ path: '/reports', element: <Reports /> }]);\n"
                ),
                "src/pages/Zones.tsx": "export const Zones = () => null;\n",
                "src/pages/Reports.tsx": "export const Reports = () => null;\n",
                "src/z_utils.ts": "export const fmt = (v: string) => v.trim();\n",
            },
            name="source_routes_where",
        )
        got = {r["route"]: r["file"] for r in consumers.source_routes([str(repo)])}
        self.assertEqual(got, {"/zones": "src/a_routes.tsx", "/reports": "src/b_routes.tsx"})

    def test_readers_tracks_named_default_exports_and_dollar_prefixed_exports(self):
        """Narrowing keeps 'default' as export key while seeding its local function/class name, and matches $ exports."""
        from qa_sdet import consumers

        named_default = consumers.parse(
            "/r/fmt.ts",
            "export const LIMIT = 100;\n"
            "export default function formatSpeed(v: number) {\n"
            "  return Math.min(v, LIMIT);\n"
            "}\n"
            "export function renderBadge(v: number) {\n"
            "  return `${formatSpeed(v)} km/h`;\n"
            "}\n"
            "export function unrelated() {\n"
            "  return 1;\n"
            "}\n",
        )
        self.assertEqual(consumers._readers(named_default, {"default"}), {"default", "renderBadge"})
        self.assertEqual(consumers._readers(named_default, {"LIMIT"}), {"LIMIT", "default", "renderBadge"})

        named_cls = consumers.parse(
            "/r/cls.ts",
            "export default class ZoneHelper {\n  static clamp(v: number) { return v; }\n}\n"
            "export const useZone = (v: number) => ZoneHelper.clamp(v);\n",
        )
        self.assertEqual(consumers._readers(named_cls, {"default"}), {"default", "useZone"})

        anon_extends = consumers.parse(
            "/r/ext.ts",
            "class Base {}\nexport default class extends Base {}\nexport class Other extends Base {}\n",
        )
        self.assertEqual(consumers._readers(anon_extends, {"default"}), {"default"})

        dollar = consumers.parse(
            "/r/dollar.ts",
            "export const $limit = 10;\n"
            "export const limit = 20;\n"
            "export function checkDollar(v: number) { return v > $limit; }\n"
            "export function checkPlain(v: number) { return v > limit; }\n",
        )
        self.assertEqual(consumers._readers(dollar, {"$limit"}), {"$limit", "checkDollar"})
        self.assertEqual(consumers._readers(dollar, {"limit"}), {"limit", "checkPlain"})

    def test_cross_and_find_down_avoid_duplicate_repo_scans(self):
        """cross() caches _operations_with_spreads once per call; find_down() runs _rest_calls_at once."""
        from qa_sdet import consumers

        app = self.repo(
            {
                "backend/ZonesResolver.cs": (
                    '[ExtendObjectType("Query")]\n'
                    "public class ZonesResolver { public Task<List<Zone>> GetZonesAsync() => null; }\n"
                ),
                "frontend/src/pages/Zones.js": (
                    'export const Zones = () => { fetch("/api/zones"); return gql`query ZoneList { ...MissingFrag }`; };\n'
                ),
                "frontend/src/routes.js": (
                    "import { Zones } from './pages/Zones';\n"
                    "export const r = createBrowserRouter([{ path: '/zones', element: <Zones /> }]);\n"
                ),
            },
            name="dedup_scans",
        )
        idx = consumers.Index([str(app)])
        resolver = os.path.realpath(app / "backend/ZonesResolver.cs")
        with mock.patch.object(
            consumers, "_operations_with_spreads", wraps=consumers._operations_with_spreads
        ) as ops_spy:
            crossed = consumers.cross(idx, [resolver])
        self.assertEqual(ops_spy.call_count, 1)
        self.assertTrue(any(s.kind == "graphql-fragment" for s in crossed.uncalled_endpoints))

        with mock.patch.object(consumers, "_rest_calls_at", wraps=consumers._rest_calls_at) as rest_spy:
            down = consumers.find_down([], [str(app)], route="/zones")
        self.assertEqual(rest_spy.call_count, 1)
        self.assertIn("GET /api/zones", down["endpoints"])
