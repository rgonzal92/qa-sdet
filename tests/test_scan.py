"""Code-map scan (qa_sdet.scan): which source files go to which mapper, what a re-scan reads again."""

import json
import os
import shutil
import unittest
from datetime import UTC
from pathlib import Path
from unittest import mock

from support import FIX, CodeMapCase, git, git_repo

from qa_sdet import cli, codemap, core, ingest
from qa_sdet import scan as scan_mod


class Classify(unittest.TestCase):
    """scan.classify_source: frontend, backend, tests or nothing, by the file's suffix and folder, with two content
    checks: a backend-language file needs a server signal, a test file a locator call."""

    def areas(self, cases, want, folder=""):
        for rel, text in cases:
            self.assertEqual(scan_mod.classify_source(rel, text, folder), want, rel)

    def test_ui_and_script_files_are_frontend_by_suffix(self):
        form = "export const F = () => <form data-testid='f'/>"
        self.areas(
            [
                ("src/app/app.routes.ts", "export const routes: Routes = [{ path: 'zones' }]"),
                ("src/auth/PasswordReset.tsx", "export const P = () => <form/>"),  # a page, not a secret
                ("src/zones/ZoneTable.vue", "<template><table/></template>"),
                ("src/routes/zones/+page.ts", "export const load = async () => ({})"),
                ("src/api/zones.ts", "export const save = (z) => api.post('/zones', z)"),
                ("src/ApiDocs.tsx", "export const D = () => <SwaggerUI url='/openapi.json'/> // app.get('/x')"),
                (
                    "app/services/zoneService.ts",
                    "export default class ZoneService { find() { return fetch('/api/zones'); } }",
                ),
                ("routes/index.js", "module.exports = require('./zones')"),
                ("src/pages/ZonePage.ts", "export class ZonePage { save = () => this.page.getByRole('button') }"),
                ("app/models/zone.js", "const Zone = new Schema({ name: { type: String, required: true } })"),
                ("Views/Zones/Index.cshtml", "<form asp-action='Create'>"),
                ("resources/views/zones.blade.php", "<input name='speed'>"),
            ],
            "frontend",
        )
        # a UI component file is never a test because of its folder
        for rel in ("tests/components/ZoneForm.tsx", "src/features/inspections/InspectionForm.tsx"):
            self.assertEqual(scan_mod.classify_source(rel, form, "ui-tests"), "frontend", rel)
        self.assertEqual(scan_mod.classify_source("src/pages/Zones.tsx", form, "signal-automation-ui"), "frontend")

    def test_backend_languages_need_a_server_signal(self):
        self.areas(
            [
                ("src/Main.java", '@GetMapping("/api/zones") public List<Zone> all()'),
                ("Program.cs", 'app.MapGet("/api/zones", () => db.Zones);'),
                ("main.go", 'r.GET("/api/zones", listZones)'),
                ("app/zones.py", "@zones.route('/api/zones', methods=['POST'])"),
                ("Dto/ZoneDto.cs", "[Required]\n[Range(0, 130)] public int SpeedLimit"),
                ("models/zone.go", 'type Zone struct { Speed int `validate:"min=0,max=130"` }'),
                ("config/routes.rb", "Rails.application.routes.draw do\n resources :zones\nend"),
                ("routes/api.php", "Route::post('/zones', [ZoneController::class, 'store']);"),
                ("zones/models.py", "class Zone(models.Model):\n    name = models.CharField(max_length=80)"),
                ("app/schemas.py", "class Speed(BaseModel):\n    kmh: conint(le=130)"),  # pydantic, no Field(...)
                ("app/models.py", "from pydantic import BaseModel\nclass Zone(BaseModel):\n    name: str"),
                ("app/zone.py", "class Zone(BaseModel):\n    @field_validator('name')\n    def v(cls, n): return n"),
                ("api/openapi.yaml", "openapi: 3.0.0\npaths:"),  # an API spec by its version key
            ],
            "backend",
        )
        self.areas(
            [
                ("service/ZoneService.java", 'throw new IllegalArgumentException("name is required");'),
                ("app/crud.py", "def get(db, id): return db.query(Zone).get(id)"),
                ("api/notes.yaml", "# about openapi\nname: x"),
            ],
            None,
        )

    def test_js_server_files_are_backend_in_a_server_folder_or_a_framework_api_route(self):
        self.areas(
            [
                ("app/controllers/zoneController.js", "exports.create = async (req, res) => { if (!req.body.name) }"),
                ("server/validation/zone.js", "module.exports = Joi.object({ speed: Joi.number().max(130) })"),
                ("app/api/zones/route.ts", "export async function POST(req: Request) { }"),
                ("src/routes/api/zones/+server.ts", "export const GET = async () => json([])"),
                ("pages/api/zones.ts", "export default function handler(req, res) {}"),
                ("routes/zones.js", "router.post('/api/zones', h)"),  # the scanned folder is named backend
            ],
            "backend",
            folder="backend",
        )
        # elsewhere a JS server file goes to the frontend mapper, which writes its endpoints as page `*` rows
        self.assertEqual(scan_mod.classify_source("routes/zones.js", "router.post('/api/zones', h)", "api"), "frontend")

    def test_graphql_rbac_services_and_sdl_are_backend(self):
        """Roadmap 2.4: a C# GraphQL backend (HotChocolate, GraphQL.NET), FluentValidation, [Authorize] and
        @PreAuthorize, C#/Java service, handler, validator and resolver classes, and a .graphql schema."""
        self.areas(
            [
                (
                    "Api/Zones/ZoneQueries.cs",
                    "[ExtendObjectType(OperationTypeNames.Query)]\npublic class ZoneQueries {}",
                ),
                ("Api/Zones/ZoneType.cs", "public class ZoneType : ObjectType<Zone> { }"),
                ("Api/Zones/ZoneGraph.cs", "public class ZoneGraph : ObjectGraphType<Zone> { }"),
                ("Api/Zones/Named.cs", '[GraphQLName("zone")]\npublic class Named {}'),
                ("Api/Zones/Admin.cs", '[Authorize(Roles = "admin")]\npublic class Admin {}'),
                ("src/main/java/ZoneApi.java", "@PreAuthorize(\"hasRole('ADMIN')\")\npublic void save() {}"),
                ("src/main/java/ZoneGraph.java", "@QueryMapping\npublic List<Zone> zones() { return all; }"),
                ("Domain/ZoneService.cs", "public class ZoneService { public void Save(Zone z) {} }"),
                ("src/main/java/ZoneHandler.java", "public class ZoneHandler { }"),
                ("Domain/ZoneValidator.cs", "public sealed class ZoneValidator { }"),
                ("schema/schema.graphql", "type Query {\n  zones: [Zone!]!\n}\n"),
                ("schema/zones.gql", "schema { query: Query }\n"),
            ],
            "backend",
        )
        self.areas(
            [
                ("web/src/gql/zones.graphql", "query GetZones {\n  zones { id }\n}\n"),  # an operation: the frontend's
                ("Domain/Zone.cs", "public class Zone { public int Id { get; set; } }"),
                ("tests/ZoneServiceTests.cs", "public class ZoneServiceTests { [Fact] public void Saves() {} }"),
                ("schema/__mocks__/schema.graphql", "type Query { a: Int }"),  # a mock schema
            ],
            None,
        )

    def test_page_objects_and_fixture_navigated_specs_need_no_goto(self):
        """brain #32: the e2e repo's page objects sit in pom/ and its specs reach pages through a root fixture."""
        self.areas(
            [
                ("pom/ZonesPage.ts", "export class Zones { save = () => this.page.getByTestId('save') }"),
                (
                    "tests/zones.spec.ts",
                    "import { test } from '../fixtures';\ntest('a', async ({ zones }) => {\n"
                    "  await zones.page.getByTestId('save').click();\n});",
                ),
                (
                    "tests/limits.spec.ts",
                    "import { test } from '../pom/fixture';\ntest('b', async ({ page }) => page.getByTestId('x'));",
                ),
                (
                    "tests/setup.spec.ts",
                    "const test = base.extend({ zones: async ({ page }, use) => use(page) });\n"
                    "test('c', async ({ zones }) => zones.getByTestId('x'));",
                ),
            ],
            "tests",
        )
        self.assertIsNone(
            scan_mod.classify_source(
                "tests/math.spec.ts", "import { test } from '../fixtures';\ntest('d', () => expect(add(1, 2)).toBe(3));"
            )
        )  # no locator call

    def test_test_files_need_a_locator_call_and_a_page_they_open(self):
        self.areas(
            [
                ("e2e/zones.spec.ts", "await page.getByRole('button').click()"),
                ("src/test/ZonePage.java", 'public class ZonePage { @FindBy(id = "speed") WebElement speed; }'),
                (
                    "tests/test_zones.py",
                    "def test_zones(page):\n    page.goto('/zones')\n    page.get_by_role('button')",
                ),
                ("Tests/ZonePage.cs", "public class ZonePage { ILocator Save => _page.GetByRole(AriaRole.Button); }"),
                ("qa-automation/pages/zone.ts", "export class ZonePage { s = page.getByRole('button') }"),
            ],
            "tests",
        )
        # a component's unit test reads locators but opens no page (no goto, no page class, no e2e or pages folder)
        self.assertIsNone(scan_mod.classify_source("src/Form.test.tsx", "render(<Form/>); screen.getByRole('button')"))
        self.assertIsNone(scan_mod.classify_source("tests/test_widget.py", "w.get_by_role('button').click()"))
        self.areas(
            [
                ("src/util.test.ts", "expect(add(1, 2)).toBe(3)"),
                ("tests/test_crud.py", "def test_get(db):\n    assert get(db, 1)"),
                ("e2e/helpers.ts", "export const wait = (ms) => new Promise(r => setTimeout(r, ms))"),
                ("src/test/java/ZoneControllerTest.java", "@Test void lists() { assertEquals(1, 1); }"),
            ],
            None,
        )

    def test_secrets_configs_stories_and_lockfiles_are_never_listed(self):
        for name in (
            "config/secrets.json", ".env.local", "certs/server.pem", "appsettings.Production.json", "credentials.yaml",
            "secrets.py", "app/secrets.rb", "wp-config.php", "package-lock.json", "src/logo.svg",
        ):  # fmt: skip
            self.assertIsNone(scan_mod.classify_source(name, "data-testid password=hunter2 @app.route('/x')"), name)
        self.areas(
            [
                ("src/Button.stories.tsx", "export default { title: 'Button' }"),
                ("src/__mocks__/api.ts", "export const get = () => fetch('/api/x')"),
                ("docker-compose.yml", "services:\n  api:\n    environment: [DB_PASSWORD=x]  # swagger ui"),
                ("application.yml", "openapi: 3.0.0\nspring.datasource.password: x"),
                ("next.config.js", "module.exports = {}"),
                ("app/config.py", "class Settings(BaseSettings):\n    db_password: str"),
                ("app/core.py", "SECRET_KEY = 'abc'\nurlpatterns = []"),
                ("config/production.js", "module.exports = { db: 'mongodb://admin:S3cr3tPass@db:27017/x' }"),
                ("src/config.ts", "export default { apiUrl: '/api/', required: true }"),
                ("src/db.ts", "export const pool = new Pool({ connectionString: 'postgres://app:pw@h/db' })"),
            ],
            None,
        )
        for key in ("jwtSecret", "JWT_SECRET", "dbPassword", "DB_PASSWORD", "stripeApiKey"):  # a word inside a name
            text = f"module.exports = {{ {key}: 'devS3cretValue', api: fetch('/api/x') }}"
            self.assertIsNone(scan_mod.classify_source("client/config/index.js", text), key)
        self.assertEqual(  # letters inside a word are no keyword: bypass, compass
            scan_mod.classify_source(
                "client/config/index.js", "module.exports = { bypassUrl: '/api/abcdef', compassMode: 'northwest' }"
            ),
            "frontend",
        )
        self.assertEqual(
            scan_mod.classify_source("Api/Credentials.cs", "public record Credentials([Required] string User);"),
            "backend",
        )  # a login DTO class, not a store

    def test_the_scanners_choices_among_the_file_classes(self):
        """What the scanner reads of source_files.classes where the consumer finder reads otherwise: generated code is
        never mapped, a UI file in a test folder is the app's, the scanned folder's own name counts as a folder, .html is
        frontend and .mts is not read."""
        form = "export const F = () => <form data-testid='f'/>"
        self.assertIsNone(scan_mod.classify_source("src/gql/zones.generated.ts", form))
        self.assertEqual(scan_mod.classify_source("tests/components/ZoneForm.tsx", form), "frontend")
        self.assertEqual(
            scan_mod.classify_source("src/zones.ts", "export const load = () => fetch('/api/zones')", "web"), "frontend"
        )
        self.assertIsNone(
            scan_mod.classify_source("src/zones.ts", "export const load = () => fetch('/api/zones')", "e2e")
        )  # a test, no locator
        load = "export const run = () => fetch('/api/self-test')"
        for rel in ("src/api/selfTest.ts", "src/speed-test/api.ts", "src/TestResults/api.ts"):  # #215: app code
            self.assertEqual(scan_mod.classify_source(rel, load), "frontend", rel)
        self.assertEqual(scan_mod.classify_source("src/index.html", "<form></form>"), "frontend")
        self.assertIsNone(scan_mod.classify_source("src/n.mts", "export const n = 1"))

    def test_an_api_spec_with_menu_like_properties_is_not_a_menu(self):
        spec = json.dumps(
            {
                "openapi": "3.0.0",
                "paths": {"/api/settings": {}},
                "components": {"schemas": {"S": {"properties": {"module": {}, "key": {}, "nav": {}}}}},
            }
        )
        self.assertEqual(scan_mod.classify_source("api/openapi-config.json", spec), "backend")

    def test_unit_tests_and_signal_free_frontend_files_are_filtered_out(self):
        # DOM/mocked-store unit test under pages/ is skipped even though it uses getByRole + pages/
        self.assertIsNone(
            scan_mod.classify_source(
                "src/pages/Zones.test.tsx",
                "import { render, screen } from '@testing-library/react';\n"
                "jest.mock('./store');\n"
                "test('shows button', () => { render(<Zones />); expect(screen.getByRole('button')).toBeTruthy(); });",
            )
        )
        # Playwright spec under pages/ still maps as tests
        self.assertEqual(
            scan_mod.classify_source(
                "e2e/pages/zones.spec.ts",
                "import { test } from '@playwright/test';\n"
                "test('shows', async ({ page }) => { await page.goto('/zones'); await page.getByRole('button').click(); });",
            ),
            "tests",
        )
        # Pure stores, hooks, types, barrels, build configs, and pure Provider wrappers yield no code-map rows
        self.areas(
            [
                ("src/index.ts", "export * from './store';\nexport { formatDate } from './util';\n"),
                ("src/types.ts", "export interface Zone { id: string; name: string }\nexport type Mode = 'a' | 'b';\n"),
                (
                    "src/store/useZoneStore.ts",
                    "export const useZoneStore = create((set) => ({ count: 0, inc: () => set((s) => ({ count: s.count + 1 })) }));\n",
                ),
                (
                    "src/ThemeWrapper.tsx",
                    "export const ThemeWrapper = ({ children }) => <ThemeProvider theme={t}><Suspense>{children}</Suspense></ThemeProvider>;\n",
                ),
                ("vitest.config.ts", "export default { test: { environment: 'jsdom' } };\n"),
                ("tailwind.config.js", "module.exports = { content: ['./src/**/*.tsx'] };\n"),
            ],
            None,
        )
        # Real UI components, API clients, generated GraphQL hooks/docs, rule constants, large Provider modals stay frontend
        big_modal = (
            "import React from 'react';\n"
            + "".join(f"const step{i} = {i};\n" for i in range(90))
            + "export const ScheduleModal = ({ children }) => <ScheduleModalProvider>{children}</ScheduleModalProvider>;\n"
        )
        self.areas(
            [
                ("src/ZoneButton.tsx", "export const ZoneButton = () => <Button>Save</Button>;\n"),
                ("src/gql/zones.ts", "export const Q = gql`query GetZones { zones { id } }`;\n"),
                ("src/gql/zonesDoc.ts", "export const GetZonesQueryDoc = { kind: 'Document' };\n"),
                ("src/hooks/useZones.ts", "export const useZones = () => useGetZonesQuery({ variables: {} });\n"),
                ("src/constants.ts", "export const MAX_ZONE_NAME_LENGTH = 80;\n"),
                ("src/ScheduleModal.tsx", big_modal),
                ("src/validators/speed.ts", "export const schema = z.object({ speed: z.number().max(130) });\n"),
            ],
            "frontend",
        )


class SuffixFirst(unittest.TestCase):
    """A file the classifier would reject for its name alone is never read (a repo with megabytes of images and data)."""

    TEXTS = (
        "",
        '{"openapi": "3.0.0", "paths": {}}',
        '{"nav": [{"key": "z", "module": {"id": "z", "url": "/z"}}]}',
        "import { test } from '@playwright/test'; await page.getByRole('row').click();",
        "export default function A() { return <input data-testid='x'/> }",
        "app.get('/api/zones', (req, res) => res.json([]))",
        "<template><form><input/></form></template>",
    )
    NAMES = (
        "src/logo.png", "src/data.csv", "README.md", "src/a.txt", "Dockerfile", "src/a.css", "src/a.scss",
        "src/a.lock", "bundle.min.js", "src/a.js.map", "src/types.d.ts", "package-lock.json", ".env", "secrets.json",
        "src/A.jsx", "src/a.TS", "public/config.json", "api/openapi.yaml", "views/a.blade.php", "views/a.cshtml",
        "app/a.py", "src/App.vue", "src/a.html",
    )  # fmt: skip

    def test_a_name_rejected_before_reading_is_rejected_whatever_it_holds(self):
        for rel in self.NAMES:
            if not scan_mod._may_be_source(rel):
                for text in self.TEXTS:
                    self.assertIsNone(scan_mod.classify_source(rel, text, "e2e"), (rel, text))
        for rel in ("src/logo.png", "src/data.csv", "README.md", "bundle.min.js", ".env", "src/types.d.ts"):
            self.assertFalse(scan_mod._may_be_source(rel), rel)
        for rel in ("src/A.jsx", "src/a.TS", "public/config.json", "api/openapi.yaml", "views/a.blade.php"):
            self.assertTrue(scan_mod._may_be_source(rel), rel)


class Scan(CodeMapCase):
    def test_assets_are_never_opened(self):
        repo = git_repo(
            self.dir / "ui",
            {"src/A.jsx": "export const A = () => <input data-testid='x'/>;\n", "src/logo.svgz": "x" * 1000},
        )
        (repo / "data.csv").write_text("a,b\n" * 100)
        opened = []
        real_open = open

        def spy(path, *a, **k):
            opened.append(os.path.basename(str(path)))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy):
            s = self.scan(repo)
        self.assertEqual(s["areas"]["frontend"]["files"], 1)
        self.assertIn("A.jsx", opened)
        self.assertFalse({"logo.svgz", "data.csv"} & set(opened), opened)

    def test_root_and_home_are_refused_not_walked(self):
        with mock.patch.dict(os.environ, HOME=str(self.dir)):  # a real folder, whatever HOME the run has
            out = self.scan("/", "~")
        self.assertEqual(out["total_files"], 0)
        self.assertEqual(len(out["skipped"]), 2)
        self.assertTrue(all("too broad" in x for x in out["skipped"]), out["skipped"])

    def test_scan_classifies_areas_and_skips_secrets_and_generated(self):
        s = self.scan(FIX / "frontend", FIX / "backend", FIX / "e2e")
        files = {
            a: [f for r in json.loads((self.out / f"scan-{a}.json").read_text())["repos"] for f in r["files"]]
            for a in codemap.CODEMAP_AREAS
        }
        self.assertEqual(
            sorted(files["frontend"]),
            [
                "src/api/client.js",
                "src/components/IncidentMap.jsx",
                "src/components/IncidentsTable.jsx",
                "src/components/SpeedZoneForm.jsx",
                "src/routes.js",
            ],
        )
        self.assertEqual(sorted(files["backend"]), ["routes/admin.js", "routes/zones.js"])
        self.assertEqual(files["tests"], ["pages/SpeedZonePage.ts"])
        listed = json.dumps(files)
        for never in (".env", "node_modules", "dist", "bundle.min.js", "app.js", "secrets.json", "README.md"):
            self.assertNotIn(never, listed)
        self.assertEqual(s["total_files"], 8)
        self.assertFalse(s["incremental"])
        self.assertGreater(s["tokens"], 0)
        self.assertTrue(s["areas"]["tests"]["needs_mapper"])
        # Shared routes.json is written once and referenced by frontend & tests scan files
        self.assertTrue(s.get("routes_file"))
        routes_doc = json.loads(Path(s["routes_file"]).read_text())
        self.assertTrue(any(r["source"] == "router" for r in routes_doc["router_routes"]))
        for a in ("frontend", "tests"):
            scan_doc = json.loads((self.out / f"scan-{a}.json").read_text())
            self.assertEqual(scan_doc.get("routes_file"), s["routes_file"])
        backend_doc = json.loads((self.out / "scan-backend.json").read_text())
        self.assertNotIn("routes_file", backend_doc)

    def test_a_scan_drops_the_mock_and_dev_routes_mapped_before_and_says_which(self):
        """Rows a mapper stored on a mock or dev route before (an older plugin, or a segment added to the config since)
        go at the next scan, with the pages only they made; the summary lists the routes. `devRoutes.keep` keeps one."""
        mapped = ["/dev/x", "/ui/MOCK", "/sandbox/a", "/demos", "/developer", "/testing-results", "/internal/y"]
        for route in mapped:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (route, "route", route, "x", "src/routes.js:1", "/gone/ui", "frontend", "t", "src/routes.js"),
            )
            self.con.execute("INSERT INTO pages(route, name) VALUES(?,?)", (route, route))
        self.con.execute("UPDATE pages SET build='1.0' WHERE route='/sandbox/a'")  # a run visited it: the page stays
        self.con.commit()
        self.config(devRoutes={"segments": ["internal"], "keep": ["/ui/mock"]})
        s = self.scan(FIX / "frontend")
        self.assertEqual(s["dev_routes_dropped"], ["/dev/x", "/internal/y", "/sandbox/a"])
        rows = sorted(r[0] for r in self.con.execute("SELECT page FROM codemap WHERE repo='/gone/ui'"))
        self.assertEqual(rows, ["/demos", "/developer", "/testing-results", "/ui/MOCK"])
        pages = {r[0] for r in self.con.execute("SELECT route FROM pages")}
        self.assertTrue({"/demos", "/sandbox/a"} <= pages, pages)
        self.assertFalse({"/dev/x", "/internal/y"} & pages, pages)
        self.assertEqual(self.scan(FIX / "frontend", stamp="s2")["dev_routes_dropped"], [])

    def test_a_keep_added_to_devroutes_maps_the_dropped_routes_again(self):
        """The qa-init skill tells the user `devRoutes.keep` keeps a route. The rows a scan or ingest dropped are gone and
        their files count as mapped, so the next scan lists them again when the config now lets a route through (a
        `keep` added, a segment taken out), and only then."""
        ui = git_repo(
            self.dir / "ui", {"src/routes.js": "export const routes = [{ path: '/zones' }, { path: '/demo/x' }]"}
        )
        rows = [
            {"page": p, "kind": "route", "label": p, "value": "x", "file": "src/routes.js:1"}
            for p in ("/zones", "/demo/x")
        ]
        self.scan(ui)
        self.write_map("frontend", rows)
        self.ingest_all()
        self.assertEqual(self.scan(ui, stamp="s2")["areas"]["frontend"]["files"], 0)  # control: nothing changed
        self.config(devRoutes={"keep": ["/demo"]})
        self.assertEqual(self.scan(ui, stamp="s3")["areas"]["frontend"]["files"], 1)
        self.write_map("frontend", rows)
        self.ingest_all()
        self.assertIsNotNone(codemap.find_page(self.con, "/demo/x"))
        self.assertEqual(self.scan(ui, stamp="s4")["areas"]["frontend"]["files"], 0)  # settled again
        self.config(devRoutes={"keep": ["/demo"], "segments": ["internal"]})  # a stricter config maps nothing again
        self.assertEqual(self.scan(ui, stamp="s5")["areas"]["frontend"]["files"], 0)

    def test_a_worktree_of_a_mapped_repo_maps_only_the_files_that_differ(self):
        """Found live: a git worktree at the deployed tag, 12 files away from the mapped checkout, was scanned as new:
        915 files, about 1.1M tokens and 28 mappers, because what was mapped is kept per folder. A folder never mapped
        that is another checkout of a mapped repo (same git repository, same place in it) starts from that folder's
        rows and file hashes."""
        repo = self.dir / "ui"
        shutil.copytree(FIX / "frontend" / "src", repo / "src")
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "deployed")
        git(repo, "tag", "v1")
        (repo / "src/components/SpeedZoneForm.jsx").write_text(
            "export const F = () => <input data-testid='speed' />;\n"
        )
        git(repo, "commit", "-qam", "ahead of the deployed build")
        self.scan(repo)
        row = {"page": "/index.html", "kind": "locator", "label": "Incidents table", "value": "#t"}
        self.write_map("frontend", [{**row, "file": "src/components/IncidentsTable.jsx:6"}])
        self.ingest_all()
        tag = self.dir / "ui-qa"
        git(repo, "worktree", "add", "-q", str(tag), "v1")
        s = self.scan(tag, stamp="s2")
        r = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertEqual(s["reused"], {str(tag.resolve()): str(repo.resolve())})
        self.assertTrue(s["incremental"])
        self.assertEqual((r["files"], r["deleted"]), (["src/components/SpeedZoneForm.jsx"], []))
        rows = self.con.execute("SELECT label FROM codemap WHERE repo=?", (str(tag.resolve()),)).fetchall()
        self.assertEqual([x[0] for x in rows], ["Incidents table"])  # an unchanged file's row, before any mapper ran
        other = self.dir / "other"
        shutil.copytree(FIX / "frontend" / "src", other / "src")
        git(other, "init", "-q")
        git(other, "add", "-A")
        git(other, "commit", "-qm", "one")
        self.assertNotIn("reused", self.scan(other, stamp="s3"))  # another repository with the same files: new

    def big_page(self, repo):
        """A checkout with a shell menu and one page of 160 mapped locators, half of them mapped later than the rest."""
        shutil.copytree(FIX / "frontend" / "src", repo / "src")
        (repo / "public").mkdir()
        menu = {"nav": [{"key": "index.html", "title": "Home", "module": {"id": "m", "url": "/index.html"}}]}
        (repo / "public/config.json").write_text(json.dumps(menu))
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "one")
        git(repo, "tag", "v1")
        self.scan(repo)
        row = lambda i: {"page": "/index.html", "kind": "locator", "label": f"L{i}", "value": f"#l{i}"}
        self.write_map("frontend", [{**row(i), "file": "src/components/IncidentsTable.jsx:6"} for i in range(160)])
        self.ingest_all()
        with self.con:  # an earlier qa-init mapped half of them
            self.con.execute("UPDATE codemap SET ts='2026-01-01T00:00:00Z' WHERE kind='locator' AND label < 'L5'")
        return lambda: dict(self.con.execute("SELECT repo, count(*) FROM codemap WHERE kind='locator' GROUP BY repo"))

    def test_a_worktrees_rows_never_push_out_the_checkouts(self):
        """Found live: a worktree scan and then codemap-forget of the worktree left the checkout 638 rows short. The
        200-rows-a-page limit counted both folders' rows together, and the worktree's newer rows pushed out the
        checkout's older ones. The limit is per page and folder."""
        repo, tag = self.dir / "ui", self.dir / "ui-qa"
        count = self.big_page(repo)
        self.assertEqual(count(), {str(repo.resolve()): 160})
        git(repo, "worktree", "add", "-q", str(tag), "v1")
        self.assertTrue(self.scan(tag, stamp="s2")["reused"])
        self.assertEqual(count(), {str(repo.resolve()): 160, str(tag.resolve()): 160})
        self.assertEqual(codemap.codemap_forget(self.con, str(tag)), 161)  # its 160 locators and the menu's route
        self.assertEqual(count(), {str(repo.resolve()): 160})

    def test_a_worktree_scanned_once_before_is_still_a_twin(self):
        """Found live: a worktree scanned by an older plugin held the shell menu's rows and empty file lists, so the
        reuse took it for a mapped folder and listed all 915 files again. Only a file a mapper read makes a folder
        mapped."""
        from qa_sdet import scan

        repo, tag = self.dir / "ui", self.dir / "ui-qa"
        self.big_page(repo)
        git(repo, "worktree", "add", "-q", str(tag), "v1")
        with mock.patch.object(scan, "_reuse_twin"):  # as the plugin scanned it before the reuse existed
            first = self.scan(tag, stamp="s2")
        self.assertNotIn("reused", first)
        self.assertGreater(first["total_files"], 3)
        again = self.scan(tag, stamp="s3")
        self.assertEqual(again["reused"], {str(tag.resolve()): str(repo.resolve())})
        self.assertEqual(again["total_files"], 0)  # nothing differs from the checkout

    def test_incremental_rescan_reads_only_changed_files(self):
        repo = self.dir / "ui"
        shutil.copytree(FIX / "frontend" / "src", repo / "src")
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "one")
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {
                    "page": "/form.html",
                    "kind": "route",
                    "label": "Speed zone",
                    "value": "SpeedZoneForm",
                    "file": "src/routes.js:4",
                },
                {
                    "page": "/index.html",
                    "kind": "locator",
                    "label": "Incidents table",
                    "value": "#t",
                    "file": "src/components/IncidentsTable.jsx:6",
                },
            ],
        )
        self.ingest_all()
        (repo / "src/components/SpeedZoneForm.jsx").write_text(
            "export const F = () => <input data-testid='speed' />;\n"
        )
        (repo / "src/components/Detours.jsx").write_text("export const D = () => <button aria-label='Add detour' />;\n")
        (repo / "src/components/IncidentsTable.jsx").unlink()
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "two")
        s = self.scan(repo, stamp="s2")
        r = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertTrue(s["incremental"])
        self.assertFalse(r["full"])
        self.assertEqual(r["files"], ["src/components/Detours.jsx", "src/components/SpeedZoneForm.jsx"])
        self.assertEqual(r["deleted"], ["src/components/IncidentsTable.jsx"])
        self.assertEqual(s["areas"]["tests"]["deleted"], 0)  # a changed frontend file isn't "deleted" for tests
        self.assertFalse((self.out / "scan-tests.json").exists())  # nothing to read: settled, no scan file
        self.write_map("frontend", [])  # the mapper found nothing new
        self.ingest_all()
        self.assertNotIn("Incidents table", codemap.code(self.con, "/index.html"))  # its file is gone
        self.assertIn("Speed zone", codemap.code(self.con))  # untouched file: kept
        full = self.scan(repo, full=True, stamp="s3")
        self.assertFalse(full["incremental"])

    def test_prefilter_preserves_existing_mapped_rows_and_dry_run_is_read_only(self):
        import hashlib

        repo = git_repo(
            self.dir / "ui-safe",
            {
                "src/MappedHelper.ts": "export const helper = (x: number) => x + 1;\n",
                "src/ZeroRowHelper.ts": "export const noop = () => {};\n",
                "src/Form.tsx": "export const Form = () => <input data-testid='name' />;\n",
            },
        )
        real_repo = os.path.realpath(repo)
        # Seed existing mapped rows + hashes as if an older plugin mapped all three files
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (
                        "/form",
                        "rule",
                        "HelperRule",
                        "x + 1",
                        "src/MappedHelper.ts:1",
                        real_repo,
                        "frontend",
                        "t",
                        "src/MappedHelper.ts",
                    ),
                    (
                        "/form",
                        "locator",
                        "Name",
                        "getByTestId('name')",
                        "src/Form.tsx:1",
                        real_repo,
                        "frontend",
                        "t",
                        "src/Form.tsx",
                    ),
                ],
            )
            codemap.set_file_hashes(
                self.con,
                "frontend",
                real_repo,
                {
                    "src/MappedHelper.ts": hashlib.sha1(
                        (repo / "src/MappedHelper.ts").read_bytes(), usedforsecurity=False
                    ).hexdigest(),
                    "src/ZeroRowHelper.ts": "old2",
                    "src/Form.tsx": hashlib.sha1(
                        (repo / "src/Form.tsx").read_bytes(), usedforsecurity=False
                    ).hexdigest(),
                },
            )
        # Keep a sentinel file in init/ to confirm --dry-run does not touch out_dir or DB
        self.out.mkdir(parents=True, exist_ok=True)
        marker = self.out / "scan-frontend.json"
        marker.write_text("{}")

        preview = scan_mod.codemap_preview(self.con, [str(repo)], self.out)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["areas"]["frontend"]["files"], 0)
        self.assertEqual(preview["areas"]["frontend"]["deleted"], 0)
        self.assertEqual(preview["areas"]["frontend"]["filtered"], 1)  # ZeroRowHelper.ts only
        self.assertTrue(marker.exists())  # out_dir untouched by dry-run
        self.assertIn("src/ZeroRowHelper.ts", codemap.file_hashes(self.con, "frontend", real_repo))

        # Live incremental scan keeps MappedHelper.ts's existing row and only prunes ZeroRowHelper.ts's stale hash
        live = self.scan(repo, stamp="s2")
        self.assertEqual(live["areas"]["frontend"]["deleted"], 0)
        self.assertEqual(live["areas"]["frontend"]["filtered"], 1)
        rows = {r[0] for r in self.con.execute("SELECT src FROM codemap WHERE repo=?", (real_repo,))}
        self.assertIn("src/MappedHelper.ts", rows)
        self.assertNotIn("src/ZeroRowHelper.ts", codemap.file_hashes(self.con, "frontend", real_repo))

    def test_incremental_handles_renames_unicode_ignored_and_new_candidates(self):
        repo = git_repo(
            self.dir / "ui",
            {
                "src/A.jsx": "<b data-testid='a'/>",
                "src/Zoné café.jsx": "<b/>",
                ".gitignore": "src/gen/\n",
                "src/gen/Gen.jsx": "<b data-testid='gen'/>",
            },
        )
        self.scan(repo)
        files = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"]
        self.assertNotIn("src/gen/Gen.jsx", files)  # ignored: generated code
        self.assertIn("src/Zoné café.jsx", files)
        self.write_map(
            "frontend", [{"page": "/a", "kind": "locator", "label": "A", "value": "#a", "file": "src/A.jsx:1"}]
        )
        self.ingest_all()
        git(repo, "mv", "src/A.jsx", "src/B.jsx")
        (repo / "src/Zoné café.jsx").write_text("<b data-testid='z'/>")
        git(repo, "commit", "-qam", "rename + edit")
        self.scan(repo, stamp="s2")
        r = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertEqual(r["files"], ["src/B.jsx", "src/Zoné café.jsx"])
        self.assertEqual(r["deleted"], ["src/A.jsx"])

    def test_scan_stays_in_the_repo_reads_any_encoding_and_lists_a_folder_once(self):
        route = "router.get('/api/zones', (req, res) => res.json([]))\n"
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "zones.js").write_text("// not this repo\n" + route)
        repo = git_repo(self.dir / "backend", {"server/zones.js": route, "src/app.js": route})
        shutil.rmtree(repo / "server")
        (repo / "server").symlink_to(outside)  # a tracked folder replaced by a link out of the repo
        (repo / "Zones.cs").write_bytes(
            '[ApiController]\n[Route("api/zones")]\npublic class Z { [HttpGet] void G(){} }'.encode("utf-16")
        )  # Visual Studio can save UTF-16 with a BOM
        (repo / "legacy.php").write_bytes("<?php Route::get('/caf\xe9', fn() => 1);".encode("latin-1"))
        self.scan(repo, str(repo) + "/")  # the same folder twice
        repos = json.loads((self.out / "scan-backend.json").read_text())["repos"]
        self.assertEqual([r["files"] for r in repos], [["Zones.cs", "legacy.php", "src/app.js"]])
        self.write_map("backend", [])
        self.ingest_all()
        (repo / "legacy.php").write_bytes("<?php Route::get('/caf\xf6', fn() => 1);".encode("latin-1"))  # é -> ö only
        self.scan(repo, stamp="s2")
        self.assertEqual(json.loads((self.out / "scan-backend.json").read_text())["repos"][0]["files"], ["legacy.php"])

    def test_edited_files_are_read_by_content_not_git_state(self):
        repo = git_repo(self.dir / "ui", {"src/A.jsx": "<b data-testid='a'/>"})
        self.scan(repo)
        self.write_map("frontend", [])
        self.ingest_all()
        (repo / "src/A.jsx").write_text("<b data-testid='a2'/>")  # edited, not committed
        self.assertEqual(self.scan(repo, stamp="s2")["areas"]["frontend"]["files"], 1)
        self.write_map(
            "frontend", [{"page": "/a", "kind": "locator", "label": "A", "value": "#a2", "file": "src/A.jsx:1"}]
        )
        self.ingest_all()
        self.assertEqual(self.scan(repo, stamp="s3")["areas"]["frontend"]["files"], 0)  # same content: not again
        self.assertFalse((self.out / "scan-frontend.json").exists())  # settled: no scan file, no mapper
        git(repo, "checkout", "--", "src/A.jsx")  # the edit is discarded
        self.assertEqual(self.scan(repo, stamp="s4")["areas"]["frontend"]["files"], 1)  # its rows came from the edit
        plain = self.dir / "plain"  # not a git repo at all: content still decides
        (plain / "src").mkdir(parents=True)
        (plain / "src/B.jsx").write_text("<b/>")
        self.scan(plain, stamp="p1")
        self.write_map("frontend", [])
        self.ingest_all()
        self.assertEqual(self.scan(plain, stamp="p2")["areas"]["frontend"]["files"], 0)

    def test_bad_commit_values_never_reach_git(self):
        repo = git_repo(self.dir / "ui", {"src/A.jsx": "<b data-testid='a'/>"})
        self.con.execute("INSERT INTO meta VALUES(?, ?)", (f"codemap_commit:frontend:{repo}", "--output=/tmp/x"))
        self.con.commit()
        s = self.scan(repo)
        self.assertFalse(s["incremental"])  # an invalid commit means a full scan, never a git option

    def test_the_scan_files_and_summary_a_skill_and_its_mappers_read(self):
        """scan_id is <area>-<UTC stamp> (init-status reads the stamp; local time would differ from the hook's), the
        scan file one-space indented JSON (the mapper Reads it) without the per-file sizes, an area's tokens its
        listed bytes // 4 and the summary's their sum; an area with nothing to read needs no mapper. A re-scan is
        incremental unless asked for in full."""
        import time
        from datetime import datetime

        try:
            with mock.patch.dict(os.environ, {"TZ": "Asia/Kolkata"}):  # local time far from UTC
                time.tzset()
                s = scan_mod.codemap_scan(self.con, [str(FIX)], self.out)
        finally:
            time.tzset()  # the TZ restored: later tests keep the machine's local time
        total = 0
        for area in ("frontend", "backend", "tests"):
            f = self.out / f"scan-{area}.json"
            text = f.read_text()
            self.assertTrue(text.startswith('{\n "scan_id": '), text[:30])
            scan = json.loads(text)
            stamp = datetime.strptime(scan["scan_id"].removeprefix(f"{area}-") + "+0000", "%Y%m%d-%H%M%S%z")
            self.assertLess(abs(stamp - datetime.now(UTC)).total_seconds(), 120)
            self.assertFalse([r for r in scan["repos"] if "sizes" in r])
            self.assertFalse(
                [r for r in scan["repos"] if "hashes" in r]
            )  # the tool's, not the mapper's: kept in the DB
            tokens = s["areas"][area]["tokens"]
            self.assertIsInstance(tokens, int)
            self.assertEqual(tokens, sum(r["bytes"] for r in scan["repos"]) // 4, area)
            self.assertGreater(tokens, 0)
            total += tokens
            self.write_map(area, [])
        self.assertEqual(s["tokens"], total)
        self.ingest_all()
        again = scan_mod.codemap_scan(self.con, [str(FIX)], self.out)
        self.assertTrue(again["incremental"])
        self.assertEqual((again["areas"]["backend"]["files"], again["areas"]["backend"]["needs_mapper"]), (0, False))

    def test_the_scan_names_the_mapper_call_and_a_bad_subagent_config_maps_nothing(self):
        self.config(subagents={"qa-mapper": {"model": "sonnet", "effort": "medium"}})
        s = self.scan(FIX / "frontend")
        self.assertEqual(
            (s["agent"]["type"], s["agent"]["model"], s["agent"]["effort"]), ("qa-sdet:qa-mapper", "sonnet", "medium")
        )
        self.config(subagents={"qa-mapper": {"model": "github-copilot/claude-haiku-4.5"}})  # a Pi id on Claude Code
        with mock.patch.dict(os.environ, {"QA_SDET_HOST": ""}), self.assertRaisesRegex(core.BadInput, "subagents.pi"):
            self.scan(FIX / "backend", full=True)
        self.assertFalse((self.out / "scan-backend.json").exists())  # failed before any scan file

    def test_an_old_file_gone_before_the_scan_removes_it_is_no_error(self):  # a hook's ingest, a second scan
        self.scan(FIX / "frontend")
        gone = self.out / "code-map-frontend.json"  # listed, then removed by someone else before its unlink
        real_glob = Path.glob
        with mock.patch.object(
            Path, "glob", lambda d, pat: [*real_glob(d, pat), *([gone] if "code-map" in pat else [])]
        ):
            self.scan(FIX / "frontend", stamp="s2")
        self.assertTrue((self.out / "scan-frontend.json").is_file())

    def test_a_new_scan_clears_old_maps(self):
        self.scan(FIX / "frontend")
        self.write_map("frontend", [])
        (self.out / "code-map-frontend.json.error").write_text("x")
        self.scan(FIX / "frontend", stamp="s2")
        self.assertFalse((self.out / "code-map-frontend.json").exists())
        self.assertFalse((self.out / "code-map-frontend.json.error").exists())

    def test_a_new_scan_keeps_files_it_did_not_write(self):  # --out <folder> held the user's own scan-*.json
        mine = ["scan-results.json", "code-map-notes.json.bak", "scan-frontend-notes.json"]
        self.out.mkdir(parents=True, exist_ok=True)
        for name in mine + ["scan-tests-2.json", "code-map-backend-3.json.ingested"]:
            (self.out / name).write_text("{}")
        self.scan(FIX / "frontend", stamp="s3")
        self.assertTrue(all((self.out / n).exists() for n in mine))
        self.assertFalse((self.out / "scan-tests-2.json").exists())
        self.assertFalse((self.out / "code-map-backend-3.json.ingested").exists())

    def test_submodule_and_ignored_folder_are_scanned(self):
        sub = git_repo(self.dir / "web", {"src/A.jsx": "export const A = () => <b/>;\n"})
        top = self.dir / "top"
        top.mkdir()
        git(top, "init", "-q")
        git(top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "web")
        git(top, "commit", "-qm", "sub")
        self.assertEqual(self.scan(top)["areas"]["frontend"]["files"], 1)
        outer = git_repo(
            self.dir / "outer", {".gitignore": "gen/\n", "gen/app/B.jsx": "export const B = () => <i/>;\n"}
        )
        self.assertEqual(self.scan(outer / "gen" / "app", stamp="s2")["areas"]["frontend"]["files"], 1)

    def test_a_repo_inside_a_plain_folder_keeps_its_ignores(self):
        web = git_repo(
            self.dir / "work" / "web",
            {".gitignore": "src/gen/\n", "src/A.jsx": "export const A = () => <b/>;\n"},
        )
        (web / "src/gen").mkdir()
        (web / "src/gen/Gen.jsx").write_text("export const G = () => <i/>;\n")  # ignored: generated code
        (web.parent / "notes").mkdir()
        (web.parent / "notes/C.jsx").write_text("export const C = () => <u/>;\n")  # the plain folder's own file
        self.scan(web.parent)
        files = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"]
        self.assertEqual(files, ["notes/C.jsx", "web/src/A.jsx"])

    def test_uninitialised_submodule_is_skipped(self):
        sub = git_repo(self.dir / "web", {"src/A.jsx": "export const A = () => <b/>;\n"})
        top = git_repo(self.dir / "top", {"src/B.jsx": "export const B = () => <i/>;\n"})
        git(top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "web")
        git(top, "commit", "-qm", "sub")
        clone = self.dir / "clone"
        git(self.dir, "clone", "-q", str(top), str(clone))  # without --recurse-submodules: web/ is empty
        self.assertEqual(self.scan(clone)["areas"]["frontend"]["files"], 1)

    def test_a_file_name_that_is_not_utf8_is_scanned(self):
        repo = git_repo(self.dir / "ui", {"src/Login.jsx": 'export const L = () => <input data-testid="pw"/>;\n'})
        (repo / "src").joinpath(b"bad\xffname.tsx".decode("utf-8", "surrogateescape")).write_text(
            "export const X = () => <b/>;\n"
        )
        self.scan(repo)  # used to raise UnicodeDecodeError
        files = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"]
        self.assertEqual(files, ["src/Login.jsx"])
        # non-git folder too: non-UTF-8 names must stay out of scan files and shell menus (SQLite refuses surrogates)
        plain = self.dir / "plain-nonutf8"
        (plain / "src").mkdir(parents=True)
        (plain / "src/Good.jsx").write_text("export const G = () => <b/>;\n")
        (plain / "src").joinpath(b"bad\xff.tsx".decode("utf-8", "surrogateescape")).write_text(
            "export const X = () => <b/>;\n"
        )
        plain.joinpath(b"bad\xffconfig.json".decode("utf-8", "surrogateescape")).write_text(
            json.dumps({"nav": [{"key": "a", "title": "A", "module": {"id": "m", "url": "/u"}}]})
        )
        self.scan(plain, stamp="s2")
        files2 = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"]
        self.assertEqual(files2, ["src/Good.jsx"])

    def test_third_party_code_under_vendor_stays_out(self):
        lib = git_repo(self.dir / "lib", {"src/A.jsx": "export const A = () => <b/>;\n"})
        top = git_repo(self.dir / "top", {"src/Login.jsx": "export const L = () => <i/>;\n"})
        git(top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "vendor/lib")
        git(top, "commit", "-qm", "sub")
        self.scan(top)
        files = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"]
        self.assertEqual(files, ["src/Login.jsx"])

    def test_out_option_with_equals_and_repos_listing(self):
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["codemap-scan", f"--out={self.out}", str(FIX)]), 0)
        self.assertEqual(json.loads(buf.getvalue())["skipped"], [])
        self.assertTrue((self.out / "scan-frontend.json").exists())
        self.assertIn(
            os.path.realpath(FIX), codemap.code(self.con, "--repos")
        )  # bookkeeping only: no map has landed yet


class InitDir(CodeMapCase):
    def test_the_scan_goes_to_the_projects_qa_out_and_says_where(self):
        """Without --out the scan files go to <home>/init of the project (CLAUDE_PROJECT_DIR, else the cwd), never to
        qa-out; the summary's init_dir names the folder the mappers write their maps to."""
        import contextlib
        import io

        proj = self.t / "proj"
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(proj)}), contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["codemap-scan", str(FIX)]), 0)
        init = core.qa_out_of(proj) / "init"
        out = json.loads(buf.getvalue())
        self.assertEqual(out["init_dir"], str(init))
        self.assertTrue((init / "scan-frontend.json").is_file())
        self.assertTrue(all(m["out"].startswith(str(init) + "/") for m in out["areas"]["frontend"]["mappers"]))
        given = self.t / "elsewhere"
        with contextlib.redirect_stdout(io.StringIO()) as b2:
            cli.main(["codemap-scan", f"--out={given}", str(FIX)])
        self.assertEqual(json.loads(b2.getvalue())["init_dir"], str(given.resolve()))


class Remap(CodeMapCase):
    """Route rows decide a re-map, once a repo's frontend map has landed: a route gone or renamed re-maps that repo's
    frontend and every repo's tests (the next scan lists them); a new route re-lists the frontend files named like it.
    Chunks that never land are listed again."""

    def remap(self):
        """init-status's `remap` entries, as {repo folder name: (why, scan_again)}."""
        return {Path(x["repo"]).name: (x["why"], x["scan_again"]) for x in ingest.init_status(self.out)["remap"]}

    def test_a_file_with_two_path_keys_that_defines_no_route_does_not_remap(self):
        """Found live: a breadcrumbs config with two `path:` keys was taken for a router, so each edit of it re-mapped
        the whole frontend."""
        repo = git_repo(
            self.dir / "ui",
            {
                "src/routes.js": "export const routes = [{ path: '/zones' }, { path: '/map' }]",
                "src/Breadcrumbs.jsx": "const trail = [{ path: '/', label: 'Home' }, { path: '/zones', label: 'Zones' }]",
                "src/Zones.jsx": "<input data-testid='speed'/>",
            },
        )
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {"page": p, "kind": "route", "label": p, "value": "Zones", "file": "src/routes.js:1"}
                for p in ("/zones", "/map")
            ],
        )
        self.ingest_all()
        (repo / "src/Breadcrumbs.jsx").write_text(
            "const trail = [{ path: '/', label: 'Start' }, { path: '/zones', label: 'Speed zones' }]"
        )
        git(repo, "commit", "-qam", "rename a crumb")
        self.scan(repo, stamp="s2")
        r = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertEqual((r["full"], r["files"]), (False, ["src/Breadcrumbs.jsx"]))
        self.write_map("frontend", [])
        self.ingest_all()
        self.assertEqual(self.remap(), {})
        self.assertEqual(self.scan(repo, stamp="s3")["areas"]["frontend"]["files"], 0)

    def test_a_page_file_edit_does_not_remap_everything(self):
        repo = git_repo(
            self.dir / "ui",
            {
                "src/pages/zones.jsx": "export default function Zones() { return <b/> }",
                "src/pages/home.jsx": "export default function Home() { return <b/> }",
            },
        )
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {"page": p, "kind": "route", "label": p, "value": "X", "file": f"src/pages{p}.jsx:1"}
                for p in ("/zones", "/home")
            ],
        )
        self.ingest_all()
        (repo / "src/pages/zones.jsx").write_text("export default function Zones() { return <i/> }")
        git(repo, "commit", "-qam", "edit page")
        self.scan(repo, stamp="s2")
        r = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertFalse(r["full"])
        self.assertEqual(r["files"], ["src/pages/zones.jsx"])

    def test_a_new_route_no_file_name_matches_is_named_and_remaps_nothing(self):
        files = {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(3)}
        files["src/routes.js"] = "export const routes = [{ path: '/zones' }, { path: '/map' }]"
        repo = git_repo(self.dir / "ui", files)
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {"page": p, "kind": "route", "label": p, "value": "X", "file": "src/routes.js:1"}
                for p in ("/zones", "/map")
            ],
        )
        self.ingest_all()
        (repo / "src/routes.js").write_text(
            "export const routes = [{ path: '/zones' }, { path: '/map' }, { path: '/debug' }]"
        )
        self.assertEqual(self.scan(repo, stamp="s2")["areas"]["frontend"]["files"], 1)  # the router alone
        self.write_map(
            "frontend",
            [
                {"page": p, "kind": "route", "label": p, "value": "X", "file": "src/routes.js:1"}
                for p in ("/zones", "/map", "/debug")
            ],
        )
        self.ingest_all()
        why, again = self.remap()["ui"]
        self.assertIn("/debug", why)
        self.assertFalse(again)
        self.assertEqual(self.scan(repo, stamp="s3")["areas"]["frontend"]["files"], 0)  # still dirty, mapped as is
        self.assertEqual(self.remap(), {})  # a new scan clears the note

    def test_a_new_route_relists_the_files_named_like_it(self):
        repo = self.dir / "ui"
        (repo / "src/zones").mkdir(parents=True)
        (repo / "src/routes.js").write_text(
            "export default [{ path: '/a', component: A }, { path: '/b', component: A }];\n"
        )
        (repo / "src/A.jsx").write_text('export const A = () => <input data-testid="x"/>;\n')
        (repo / "src/zones/index.jsx").write_text('export const Z = () => <input data-testid="z"/>;\n')
        (repo / "src/Other.jsx").write_text('export const O = () => <input data-testid="o"/>;\n')
        self.scan(repo)
        self.write_map(
            "frontend",
            [{"page": p, "kind": "route", "label": "A", "value": "A", "file": "src/routes.js:1"} for p in ("/a", "/b")]
            + [
                {"page": p, "kind": "locator", "label": "x", "value": "getByTestId('x')", "file": "src/A.jsx:1"}
                for p in ("/a", "/b")
            ],
        )
        self.ingest_all()
        # a second router file sends new pages to unchanged components: the files named like them are read again
        (repo / "src/admin.routes.js").write_text(
            "export default [{ path: '/c', component: A }, { path: '/admin/zones', component: Zones }];\n"
        )
        self.scan(repo, stamp="s2")
        entry = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertEqual((entry["full"], entry["files"]), (False, ["src/admin.routes.js"]))
        self.write_map(
            "frontend",
            [
                {"page": "/c", "kind": "route", "label": "C", "value": "A", "file": "src/admin.routes.js:1"},
                {
                    "page": "/admin/zones",
                    "kind": "route",
                    "label": "Z",
                    "value": "Zones",
                    "file": "src/admin.routes.js:1",
                },
            ],
        )
        self.ingest_all()
        self.assertTrue(self.remap()["ui"][1])
        entry = json.loads((self.scan(repo, stamp="s3") and (self.out / "scan-frontend.json")).read_text())["repos"][0]
        self.assertEqual(entry["files"], ["src/A.jsx", "src/zones/index.jsx"])  # by the component and the last segment

    def test_a_moved_route_remaps_only_its_own_repos_frontend(self):
        """Two UI repos: a router change in one re-maps that repo's frontend in full, not the other's. The tests area
        stays full everywhere: a spec may open a page of any repo."""
        repos = {}
        for name in ("one", "two"):
            repos[name] = git_repo(
                self.dir / name,
                {
                    "src/routes.js": f"export const routes = [{{ path: '/{name}-a' }}, {{ path: '/{name}-b' }}]",
                    "src/A.jsx": "export const A = () => <input data-testid='a'/>;\n",
                    "e2e/a.spec.ts": "import { test } from '@playwright/test';\n"
                    f"test('a', async ({{ page }}) => {{ await page.goto('/{name}-a'); "
                    "await page.getByRole('row').click(); });\n",
                },
            )
        self.scan(*repos.values())
        rows = {"frontend": [], "tests": []}
        for name, repo in repos.items():
            rows["frontend"] += [
                {"repo": str(repo), "page": f"/{name}-{x}", "kind": "route", "label": x, "value": "A",
                 "file": "src/routes.js:1"}
                for x in "ab"
            ] + [{"repo": str(repo), "page": f"/{name}-a", "kind": "locator", "label": "A", "value": "#a",
                  "file": "src/A.jsx:1"}]  # fmt: skip
            rows["tests"].append(
                {
                    "repo": str(repo),
                    "page": f"/{name}-a",
                    "kind": "locator",
                    "label": "Row",
                    "value": "getByRole('row')",
                    "file": "e2e/a.spec.ts:2",
                }
            )
        for area, r in rows.items():
            self.write_map(area, r)
        self.ingest_all()
        (repos["one"] / "src/routes.js").write_text("export const routes = [{ path: '/one-a' }, { path: '/one-c' }]")
        git(repos["one"], "commit", "-qam", "rename a route")
        s = self.scan(*repos.values(), stamp="s2")
        self.assertEqual((s["areas"]["frontend"]["files"], s["areas"]["tests"]["files"]), (1, 0))  # the router alone
        one = str(repos["one"].resolve())
        self.write_map(
            "frontend",
            [
                {"repo": one, "page": p, "kind": "route", "label": "x", "value": "A", "file": "src/routes.js:1"}
                for p in ("/one-a", "/one-c")
            ],
        )
        self.ingest_all()
        self.assertEqual(list(self.remap()), ["one"])
        self.assertIn("/one-b", self.remap()["one"][0])
        self.scan(*repos.values(), stamp="s3")
        scan = {
            a: {Path(r["path"]).name: r for r in json.loads((self.out / f"scan-{a}.json").read_text())["repos"]}
            for a in ("frontend", "tests")
        }
        self.assertEqual(scan["frontend"]["one"]["files"], ["src/A.jsx", "src/routes.js"])
        self.assertEqual(scan["frontend"]["two"]["files"], [])  # its routes stand: nothing of it to read again
        self.assertEqual({k: r["files"] for k, r in scan["tests"].items()}, {k: ["e2e/a.spec.ts"] for k in repos})

    def test_route_rename_moves_component_rows(self):
        repo = git_repo(
            self.dir / "ui",
            {
                "src/routes.js": "export const routes = [{ path: '/zones' }, { path: '/map' }]",
                "src/Zones.jsx": "<input data-testid='speed'/>",
            },
        )
        self.scan(repo)
        self.write_map(
            "frontend",
            [
                {
                    "page": "/zones",
                    "kind": "route",
                    "label": "Speed zones",
                    "value": "Zones",
                    "file": "src/routes.js:1",
                },
                {"page": "/map", "kind": "route", "label": "Map", "value": "Map", "file": "src/routes.js:1"},
                {
                    "page": "/zones",
                    "kind": "locator",
                    "label": "Speed",
                    "value": "getByTestId('speed')",
                    "file": "src/Zones.jsx:1",
                },
            ],
        )
        self.ingest_all()
        (repo / "src/routes.js").write_text("export const routes = [{ path: '/speed-zones' }, { path: '/map' }]")
        git(repo, "commit", "-qam", "rename route")
        self.scan(repo, stamp="s2")
        r = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]
        self.assertEqual(r["files"], ["src/routes.js"])
        routes = [
            {
                "page": "/speed-zones",
                "kind": "route",
                "label": "Speed zones",
                "value": "Zones",
                "file": "src/routes.js:1",
            },
            {"page": "/map", "kind": "route", "label": "Map", "value": "Map", "file": "src/routes.js:1"},
        ]
        self.write_map("frontend", routes)
        self.ingest_all()
        self.assertTrue(self.remap()["ui"][1])  # /zones is gone: the components are placed again by the next scan
        r = json.loads((self.scan(repo, stamp="s3") and (self.out / "scan-frontend.json")).read_text())["repos"][0]
        self.assertEqual(r["files"], ["src/Zones.jsx", "src/routes.js"])
        self.write_map(
            "frontend",
            [
                {
                    "page": "/speed-zones",
                    "kind": "route",
                    "label": "Speed zones",
                    "value": "Zones",
                    "file": "src/routes.js:1",
                },
                {"page": "/map", "kind": "route", "label": "Map", "value": "Map", "file": "src/routes.js:1"},
                {
                    "page": "/speed-zones",
                    "kind": "locator",
                    "label": "Speed",
                    "value": "getByTestId('speed')",
                    "file": "src/Zones.jsx:1",
                },
            ],
        )
        self.ingest_all()
        self.assertIsNone(codemap.find_page(self.con, "/zones"))
        self.assertEqual(codemap.find_page(self.con, "speed zones")["route"], "/speed-zones")

    def test_a_page_renamed_inside_its_own_one_route_file_remaps_the_tests(self):  # was an accepted loss
        ui = git_repo(
            self.dir / "ui",
            {
                "src/routes.js": "export const routes = [{ path: '/zones' }]",
                "e2e/zones.spec.ts": "import { test } from '@playwright/test';\n"
                "test('z', async ({ page }) => { await page.goto('/zones'); await page.getByRole('row').click(); });\n",
            },
        )
        self.scan(ui)
        self.write_map(
            "frontend", [{"page": "/zones", "kind": "route", "label": "Zones", "value": "Z", "file": "src/routes.js:1"}]
        )
        self.write_map(
            "tests",
            [
                {
                    "page": "/zones",
                    "kind": "locator",
                    "label": "Row",
                    "value": "getByRole('row')",
                    "file": "e2e/zones.spec.ts:2",
                }
            ],
        )
        self.ingest_all()
        (ui / "src/routes.js").write_text("export const routes = [{ path: '/areas' }]")
        git(ui, "commit", "-qam", "rename")
        s = self.scan(ui, stamp="s2")
        self.assertEqual((s["areas"]["frontend"]["files"], s["areas"]["tests"]["files"]), (1, 0))
        self.write_map(
            "frontend", [{"page": "/areas", "kind": "route", "label": "Areas", "value": "A", "file": "src/routes.js:1"}]
        )
        self.ingest_all()
        self.assertIn("/zones", self.remap()["ui"][0])
        s = self.scan(ui, stamp="s3")  # the same scan again, as qa-init runs it
        self.assertEqual(s["areas"]["tests"]["files"], 1)
        self.write_map(
            "tests",
            [
                {
                    "page": "/areas",
                    "kind": "locator",
                    "label": "Row",
                    "value": "getByRole('row')",
                    "file": "e2e/zones.spec.ts:2",
                }
            ],
        )
        self.ingest_all()
        self.assertNotIn("Row", codemap.code(self.con, "/zones"))
        self.assertIn("Row", codemap.code(self.con, "/areas"))

    def test_large_areas_are_chunked_and_chunks_ingest_in_any_order(self):
        repo = git_repo(self.dir / "ui", {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(5)})
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s1", chunk_files=2, chunk_tokens=10**9)
        mappers = s["areas"]["frontend"]["mappers"]
        self.assertEqual([m["files"] for m in mappers], [2, 2, 1])
        self.assertEqual(
            [(Path(m["scan_file"]).name, m["scan_id"], Path(m["out"]).name) for m in mappers],
            [(f"scan-frontend-{n}.json", f"frontend-{n}-s1", f"code-map-frontend-{n}.json") for n in (1, 2, 3)],
        )
        for m in reversed(mappers):  # ingested in reverse order: nothing may wipe another chunk's rows
            scan = json.loads(Path(m["scan_file"]).read_text())
            rows = [
                {"page": "/c", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}
                for r in scan["repos"]
                for f in r["files"]
            ]
            Path(m["out"]).write_text(json.dumps({"scan_id": m["scan_id"], "area": "frontend", "rows": rows}))
            self.ingest_all()
        self.assertEqual(self.con.execute("SELECT count(*) FROM codemap").fetchone()[0], 5)
        (repo / "src/C4.jsx").unlink()
        git(repo, "commit", "-qam", "drop C4")
        s = scan_mod.codemap_scan(
            self.con, [str(repo)], self.out, True, "s2", chunk_files=2, chunk_tokens=10**9
        )  # --full
        for m in s["areas"]["frontend"]["mappers"]:
            scan = json.loads(Path(m["scan_file"]).read_text())
            rows = [
                {"page": "/c", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}
                for r in scan["repos"]
                for f in r["files"]
            ]
            Path(m["out"]).write_text(json.dumps({"scan_id": m["scan_id"], "area": "frontend", "rows": rows}))
        self.ingest_all()
        self.assertEqual(
            sorted(r[0] for r in self.con.execute("SELECT src FROM codemap")), [f"src/C{i}.jsx" for i in range(4)]
        )

    @staticmethod
    def entries(*repos):
        """Repo entries as _area_entries makes them: repos = (path, {file: bytes}, deleted)."""
        return [
            {
                "path": path,
                "commit": "",
                "full": False,
                "files": sorted(sizes),
                "deleted": deleted,
                "hashes": dict.fromkeys(sizes, "h"),
                "sizes": sizes,
                "bytes": sum(sizes.values()),
            }
            for path, sizes, deleted in repos
        ]

    def test_a_large_area_is_split_into_even_chunks_of_about_38k_tokens(self):
        shape = lambda chunks: [(sum(len(p["files"]) for p in c), sum(p["bytes"] for p in c) // 4) for c in chunks]
        # 47 small files: two chunks of about half each, not 40 + 7
        chunks = scan_mod._chunk(self.entries(("/r", {f"f{i:02}.js": 400 for i in range(47)}, [])), 40, 38_000)
        self.assertEqual(shape(chunks), [(24, 2400), (23, 2300)])
        # 50K tokens in 10 files: over the 38K target, so two chunks of 25K (one chunk of 60K was allowed before)
        self.assertEqual((scan_mod.CHUNK_FILES, scan_mod.CHUNK_TOKENS), (40, 38_000))  # what the skill's scan uses
        chunks = scan_mod._chunk(self.entries(("/r", {f"f{i}.js": 20_000 for i in range(10)}, [])), 40, 38_000)
        self.assertEqual(shape(chunks), [(5, 25_000), (5, 25_000)])
        # a file bigger than the target is a chunk of its own; the rest still share evenly
        sizes = {"a.js": 8_000, "big.js": 200_000, "c.js": 8_000, "d.js": 8_000}
        chunks = scan_mod._chunk(self.entries(("/r", sizes, [])), 40, 38_000)
        self.assertIn(["big.js"], [[f for p in c for f in p["files"]] for c in chunks])
        self.assertEqual(sum(len(p["files"]) for c in chunks for p in c), 4)

    def test_even_chunks_keep_their_limits_and_deletions(self):
        import random

        rnd = random.Random(7)  # noqa: S311 - a fixed seed for test data, not for secrets
        for _ in range(200):
            repos = [
                (f"/r{k}", {f"f{i}.js": rnd.choice((50, 2_000, 30_000, 150_000)) for i in range(rnd.randint(0, 90))},
                 [f"gone{k}.js"] if rnd.random() < 0.5 else [])
                for k in range(rnd.randint(1, 3))
            ]  # fmt: skip
            entries = self.entries(*repos)
            if not any(e["files"] for e in entries):
                continue
            chunks = scan_mod._chunk(entries, 40, 38_000)
            files = sum(len(e["files"]) for e in entries)
            n = max(-(-files // 40), -(-sum(e["bytes"] for e in entries) // 4 // 38_000))
            self.assertEqual(sorted(f for c in chunks for p in c for f in p["files"]),
                             sorted(f for e in entries for f in e["files"]))  # fmt: skip
            for c in chunks:
                self.assertTrue(sum(len(p["files"]) for p in c), "no empty chunk")
                self.assertLessEqual(sum(len(p["files"]) for p in c), 40)
                many = sum(len(p["files"]) for p in c) > 1
                self.assertTrue(not many or sum(p["bytes"] for p in c) // 4 <= 38_000, "only a lone file is bigger")
            if n > 1 and all(s < 30_000 for e in entries for s in e["sizes"].values()):
                self.assertEqual(len(chunks), n)  # small files: exactly the chunks the totals call for
            for e in entries:  # each repo's deletions ride in its first chunk, and only there
                parts = [p for c in chunks for p in c if p["path"] == e["path"]]
                self.assertEqual(parts[0]["deleted"], e["deleted"])
                self.assertFalse([d for p in parts[1:] for d in p["deleted"]])

    def test_file_hashes_reach_ingest_without_the_mappers_scan_file(self):
        import hashlib

        repo = git_repo(self.dir / "ui", {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(4)})
        sha = {
            f"src/C{i}.jsx": hashlib.sha1(f"<b data-testid='c{i}'/>".encode(), usedforsecurity=False).hexdigest()
            for i in range(4)
        }
        row = lambda f: [{"page": "/c", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}]
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s1", chunk_files=2, chunk_tokens=10**9)
        mappers = self.map_chunks(s, row)
        for m in mappers:
            self.assertNotIn("hashes", Path(m["scan_file"]).read_text())
        self.ingest_all()
        self.assertEqual(codemap.file_hashes(self.con, "frontend", str(repo.resolve())), sha)
        # a map written again after it landed (a mapper's late fix) keeps the hashes its first landing stored
        m = mappers[0]
        Path(m["out"]).write_text(Path(m["out"]).read_text().replace('"rows"', '"note": 1, "rows"'))
        self.ingest_all()
        self.assertEqual(codemap.file_hashes(self.con, "frontend", str(repo.resolve())), sha)
        self.assertEqual(self.scan(repo, stamp="s2")["areas"]["frontend"]["files"], 0)

    def test_a_waiting_list_from_an_older_plugin_still_lands(self):  # a list of files, no hashes: listed again later
        repo = git_repo(self.dir / "ui", {"src/A.jsx": "<b data-testid='a'/>", "src/B.jsx": "<b data-testid='b'/>"})
        self.scan(repo)
        key = str(repo.resolve())
        core.set_meta(self.con, f"codemap_waiting:frontend:{key}", json.dumps(["src/A.jsx", "src/B.jsx"]))
        self.con.commit()
        self.write_map(
            "frontend", [{"page": "/a", "kind": "locator", "label": "A", "value": "#a", "file": "src/A.jsx:1"}]
        )
        self.ingest_all()
        self.assertEqual(codemap.code(self.con, "/a").count("#a"), 1)
        self.assertIsNone(core.meta(self.con, f"codemap_waiting:frontend:{key}"))
        self.assertEqual(self.scan(repo, stamp="s2")["areas"]["frontend"]["files"], 2)  # unknown hashes: read again

    def test_a_db_from_an_older_plugin_has_no_route_snapshot_and_raises_no_flag(self):
        repo = git_repo(self.dir / "ui", {"src/routes.js": "export const r = [{ path: '/a' }]", "src/A.jsx": "<b/>"})
        self.scan(repo)
        self.write_map(
            "frontend", [{"page": "/a", "kind": "route", "label": "A", "value": "A", "file": "src/routes.js:1"}]
        )
        self.ingest_all()
        with self.con:  # as an older plugin left it: rows and hashes, no snapshot
            self.con.execute("DELETE FROM meta WHERE key LIKE 'codemap_routes:%'")
        (repo / "src/routes.js").write_text("export const r = [{ path: '/b' }]")
        self.scan(repo, stamp="s2")
        self.write_map(
            "frontend", [{"page": "/b", "kind": "route", "label": "B", "value": "B", "file": "src/routes.js:1"}]
        )
        self.ingest_all()
        self.assertEqual(ingest.init_status(self.out)["remap"], [])  # no snapshot to compare: saved now, no flag
        self.assertIsNotNone(core.meta(self.con, f"codemap_routes:{repo.resolve()}"))

    def test_route_moving_between_chunks_keeps_component_rows(self):
        files = {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(2)}
        files["src/routes.js"] = "export const routes = [{ path: '/zones' }, { path: '/map' }]"
        repo = git_repo(self.dir / "ui", files)
        route_rows = lambda f: (
            [{"page": p, "kind": "route", "label": p, "value": "X", "file": f + ":1"} for p in ("/zones", "/map")]
            if "rout" in f
            else []
        )
        comp = lambda f: (
            [{"page": "/zones", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}] if "/C" in f else []
        )
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s1", chunk_files=10**6)
        self.map_chunks(s, lambda f: route_rows(f) + comp(f))
        self.ingest_all()
        git(repo, "mv", "src/routes.js", "src/router.js")  # the routes move to a file that lands in another chunk
        for i in range(2):
            (repo / f"src/C{i}.jsx").write_text(f"<b data-testid='c{i}x'/>")
        git(repo, "commit", "-qam", "rename router")
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s2", chunk_files=2, chunk_tokens=10**9)
        mappers = self.map_chunks(s, lambda f: route_rows(f) + comp(f))
        self.assertGreater(len(mappers), 1)
        for _ in mappers:  # the chunk without the router first: the route seems gone until the other chunk lands
            self.ingest_all()
        self.assertEqual(
            sorted(r[0] for r in self.con.execute("SELECT label FROM codemap WHERE kind='locator'")),
            ["src/C0.jsx", "src/C1.jsx"],
        )
        self.assertEqual(self.remap(), {})  # the same routes, from another file: nothing to re-map

    def test_a_chunk_that_never_lands_is_listed_again(self):
        repo = git_repo(self.dir / "ui", {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(4)})
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s1", chunk_files=2, chunk_tokens=10**9)
        mappers = self.map_chunks(
            s, lambda f: [{"page": "/c", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}]
        )
        Path(mappers[1]["out"]).unlink()  # the second mapper never wrote its map
        self.ingest_all()
        s2 = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s2", chunk_files=10, chunk_tokens=10**9)
        listed = json.loads(Path(s2["areas"]["frontend"]["mappers"][0]["scan_file"]).read_text())["repos"][0]["files"]
        self.assertTrue({"src/C2.jsx", "src/C3.jsx"} <= set(listed))  # never hashed: the missing chunk comes back
        self.assertFalse({"src/C0.jsx", "src/C1.jsx"} & set(listed))

    def test_a_chunk_that_never_lands_keeps_the_map_behind(self):  # the first chunk in moved the commit to HEAD
        repo = git_repo(self.dir / "ui", {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(4)})
        row = lambda f: [{"page": "/c", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}]
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s1", chunk_files=10, chunk_tokens=10**9)
        self.map_chunks(s, row)
        self.ingest_all()
        first = core.meta(self.con, f"codemap_commit:frontend:{repo.resolve()}")
        for i in range(4):
            (repo / f"src/C{i}.jsx").write_text(f"<b data-testid='c{i}x'/>")
        git(repo, "commit", "-qam", "edit all")
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s2", chunk_files=2, chunk_tokens=10**9)
        mappers = self.map_chunks(s, row)
        Path(mappers[1]["out"]).unlink()  # the second mapper never wrote its map
        self.ingest_all()
        self.assertEqual(core.meta(self.con, f"codemap_commit:frontend:{repo.resolve()}"), first)
        self.assertIn("1 commits behind", codemap.codemap_block(self.con, "/c", lambda _: False)[0])
        mappers = self.map_chunks(s, row)  # it lands: now the map is at HEAD
        self.ingest_all()
        self.assertNotIn("behind", codemap.codemap_block(self.con, "/c", lambda _: False)[0])

    def test_a_remap_chunk_that_never_lands_is_listed_again_on_the_next_scan(self):
        files = {f"src/C{i}.jsx": f"<b data-testid='c{i}'/>" for i in range(3)}
        files["src/routes.js"] = "export const routes = [{ path: '/zones', c: A }, { path: '/map', c: B }]"
        repo = git_repo(self.dir / "ui", files)
        s = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s1", chunk_files=10, chunk_tokens=10**9)
        route_rows = lambda f: (
            [{"page": p, "kind": "route", "label": p, "value": "X", "file": f + ":1"} for p in ("/zones", "/map")]
            if f.endswith("routes.js")
            else []
        )
        self.map_chunks(
            s,
            lambda f: (
                route_rows(f) or [{"page": "/zones", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}]
            ),
        )
        self.ingest_all()
        (repo / "src/routes.js").write_text("export const routes = [{ path: '/zones', c: A }, { path: '/maps', c: B }]")
        git(repo, "commit", "-qam", "rename")  # a route renamed: frontend is mapped again in full, in two chunks
        s2 = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s2", chunk_files=10, chunk_tokens=10**9)
        renamed = lambda f: (
            [{"page": p, "kind": "route", "label": p, "value": "X", "file": f + ":1"} for p in ("/zones", "/maps")]
            if f.endswith("routes.js")
            else [{"page": "/maps", "kind": "locator", "label": f, "value": "#" + f, "file": f + ":1"}]
        )
        self.map_chunks(s2, renamed)
        self.ingest_all()
        s2 = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s2b", chunk_files=2, chunk_tokens=10**9)
        mappers = self.map_chunks(s2, renamed)
        self.assertEqual(len(mappers), 2)
        Path(mappers[0]["out"]).unlink()  # the components' chunk never landed; the router's did
        self.ingest_all()
        s3 = scan_mod.codemap_scan(self.con, [str(repo)], self.out, False, "s3", chunk_files=10, chunk_tokens=10**9)
        listed = json.loads(Path(s3["areas"]["frontend"]["mappers"][0]["scan_file"]).read_text())["repos"][0]["files"]
        self.assertTrue({"src/C0.jsx", "src/C1.jsx"} <= set(listed), listed)
        self.assertNotIn("src/routes.js", listed)  # the chunk that landed is settled

    def test_round1_scan_fixes(self):
        # 1. _apply_shell_menu does not prematurely advance codemap_commit before frontend mappers run
        ui = git_repo(
            self.dir / "shell-ui",
            {
                "public/config.json": json.dumps(
                    {"nav": [{"key": "z", "title": "Z", "module": {"id": "z", "url": "/z"}}]}
                ),
                "src/A.jsx": "export const A = () => <b/>;\n",
            },
        )
        self.scan(ui)
        self.assertIsNone(core.meta(self.con, f"codemap_commit:frontend:{ui.resolve()}"))
        # 2. 0-route file edited into a multi-route router: its new routes re-list the files named like them
        ui2 = git_repo(
            self.dir / "zero-route",
            {
                "src/routes.js": "export const x = fetch('/api/x');\n",
                "src/A.jsx": "export const A = () => <b/>;\n",
            },
        )
        self.scan(ui2, stamp="z1")
        self.write_map("frontend", [])
        self.ingest_all()
        (ui2 / "src/routes.js").write_text("export const r = [{ path: '/a' }, { path: '/b' }];\n")
        self.scan(ui2, stamp="z2")
        self.assertEqual(
            json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"], ["src/routes.js"]
        )
        self.write_map(
            "frontend",
            [{"page": p, "kind": "route", "label": p, "value": "X", "file": "src/routes.js:1"} for p in ("/a", "/b")],
        )
        self.ingest_all()
        self.scan(ui2, stamp="z3")
        self.assertEqual(json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"], ["src/A.jsx"])
        # 3. _chunk never emits an empty 0-file chunk before a large file
        entries = [
            {
                "path": "/r1",
                "commit": "",
                "full": False,
                "files": [],
                "deleted": [],
                "hashes": {},
                "sizes": {},
                "bytes": 0,
            },
            {
                "path": "/r2",
                "commit": "",
                "full": False,
                "files": ["big.js"],
                "deleted": [],
                "hashes": {"big.js": "h"},
                "sizes": {"big.js": 300000},
                "bytes": 300000,
            },
        ]
        chunks = scan_mod._chunk(entries, 40, 60000)
        self.assertTrue(all(sum(len(e["files"]) for e in ch) > 0 for ch in chunks), chunks)
        # 4. non-UTF-8 submodule/nested repo dir is skipped without crashing
        sub = git_repo(self.dir / "sub", {"src/S.jsx": "export const S = () => <b/>;\n"})
        top = git_repo(self.dir / "nonutf-top", {"src/A.jsx": "export const A = () => <b/>;\n"})
        bad_dir = top / b"sub\xffdir".decode("utf-8", "surrogateescape")
        shutil.copytree(sub, bad_dir)
        self.scan(top, stamp="nu1")
        listed = json.loads((self.out / "scan-frontend.json").read_text())["repos"][0]["files"]
        self.assertEqual(listed, ["src/A.jsx"])
        # M1: URL with port + @ in query string does not falsely trigger SECRET_CONTENT_RE
        self.assertEqual(
            scan_mod.classify_source("src/Mail.tsx", "export const u = 'http://localhost:8765?email=qa@example.com';"),
            "frontend",
        )
        # M6: planted symlink at scan-frontend.json is not written through
        victim = self.dir / "scan-victim"
        victim.write_text("keep")
        (self.out / "scan-frontend.json").unlink(missing_ok=True)
        (self.out / "scan-frontend.json").symlink_to(victim)
        self.scan(top, stamp="sym1")
        self.assertEqual(victim.read_text(), "keep")

    def test_scan_preserves_user_routes_json_and_writes_scan_routes_json(self):
        """#85: codemap-scan --out DIR must never delete or overwrite a user's routes.json."""
        user_routes = self.out / "routes.json"
        self.out.mkdir(parents=True, exist_ok=True)
        user_routes.write_text('{"mine": "user route table"}\n')
        plain = git_repo(self.dir / "plain-api", {"util.py": "def add(a, b): return a + b\n"})
        s0 = self.scan(plain, stamp="r0")
        self.assertEqual(s0["total_files"], 0)
        self.assertEqual(user_routes.read_text(), '{"mine": "user route table"}\n')
        s1 = self.scan(FIX / "frontend", stamp="r1")
        self.assertEqual(user_routes.read_text(), '{"mine": "user route table"}\n')
        self.assertTrue(s1["routes_file"].endswith("scan-routes.json"), s1["routes_file"])
        self.assertTrue((self.out / "scan-routes.json").is_file())

    def test_edited_file_rejected_by_classifier_drops_old_rows(self):
        """#86: incremental scan drops rows of a file edited so the classifier no longer selects it."""
        import hashlib

        repo = git_repo(
            self.dir / "api-edit",
            {
                "zones.py": '@app.get("/api/zones")\ndef zones(): return []\n',
                "ping.py": '@app.get("/api/ping")\ndef ping(): return "ok"\n',
            },
        )
        real_repo = os.path.realpath(repo)
        self.scan(repo, stamp="e1")
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    ("*", "api", "GET /api/zones", "list zones", "zones.py:1", real_repo, "backend", "t", "zones.py"),
                    ("*", "api", "GET /api/ping", "ping", "ping.py:1", real_repo, "backend", "t", "ping.py"),
                ],
            )
            codemap.set_file_hashes(
                self.con,
                "backend",
                real_repo,
                {
                    f: hashlib.sha1((repo / f).read_bytes(), usedforsecurity=False).hexdigest()
                    for f in ("zones.py", "ping.py")
                },
            )
        (repo / "zones.py").write_text("def zones(): return []\n")
        s2 = self.scan(repo, stamp="e2")
        self.assertEqual(s2["areas"]["backend"]["deleted"], 1)
        self.assertNotIn("filtered", s2["areas"]["backend"])
        rows = [r[0] for r in self.con.execute("SELECT label FROM codemap WHERE repo=?", (real_repo,))]
        self.assertEqual(rows, ["GET /api/ping"])

    def test_dry_run_cli_is_read_only_and_matches_live_scan_selection(self):
        """#89: CLI --dry-run creates no qa-out/, .git/info/exclude, or DB, and previews twin/devRoutes/shell-menu."""
        import subprocess
        import sys

        root = Path(__file__).resolve().parents[1]
        proj = git_repo(self.dir / "fresh-proj", {"src/App.tsx": "export const App = () => <button>Go</button>;\n"})
        fresh_db = self.dir / "never-created.db"
        env = dict(os.environ, QA_MEM_DB=str(fresh_db), QA_SDET_CONFIG=str(core.CONFIG))
        res = subprocess.run(
            [sys.executable, str(root / "bin/qa-mem"), "codemap-scan", "--dry-run", str(proj)],
            cwd=str(proj),
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["total_files"], 1)
        self.assertFalse((proj / "qa-out").exists())
        self.assertFalse(fresh_db.exists())
        exclude = proj / ".git/info/exclude"
        if exclude.exists():
            self.assertNotIn("qa-out/", exclude.read_text())

        # Worktree twin preview matches live scan (reused -> 0 files)
        main_repo = git_repo(
            self.dir / "twin-main",
            {
                "src/routes.tsx": "export const R = () => <Route path='/zones' />;\n",
                "src/Zones.tsx": "export const Z = () => <button data-testid='z'>Z</button>;\n",
            },
        )
        self.scan(main_repo, stamp="tw1")
        self.write_map(
            "frontend",
            [
                {
                    "repo": os.path.realpath(main_repo),
                    "page": "/zones",
                    "kind": "route",
                    "label": "Zones",
                    "value": "Z",
                    "file": "src/routes.tsx:1",
                }
            ],
        )
        self.ingest_all()
        twin = self.dir / "twin-wt"
        subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "add", "--detach", str(twin)], check=True, capture_output=True
        )
        prev = scan_mod.codemap_preview(self.con, [str(twin)], self.out)
        live = self.scan(twin, stamp="tw2")
        self.assertEqual(prev["total_files"], 0)
        self.assertEqual(live["total_files"], 0)
        self.assertEqual(prev.get("reused"), live.get("reused"))

        # Shell-menu rename preview matches live scan (re-lists frontend files)
        shell_repo = git_repo(
            self.dir / "shell-dry",
            {
                "public/config.json": json.dumps(
                    {"nav": [{"key": "old-zones", "title": "Zones", "module": {"id": "z", "url": "/zones"}}]}
                ),
                "src/Zones.tsx": "export const Z = () => <button data-testid='z'>Z</button>;\n",
            },
        )
        self.scan(shell_repo, stamp="sh1")
        self.write_map(
            "frontend",
            [
                {
                    "repo": os.path.realpath(shell_repo),
                    "page": "/zones",
                    "kind": "locator",
                    "label": "Z",
                    "value": "getByTestId('z')",
                    "file": "src/Zones.tsx:1",
                }
            ],
        )
        self.ingest_all()
        (shell_repo / "public/config.json").write_text(
            json.dumps({"nav": [{"key": "new-zones", "title": "Zones", "module": {"id": "z", "url": "/zones"}}]})
        )
        prev_sh = scan_mod.codemap_preview(self.con, [str(shell_repo)], self.out)
        live_sh = self.scan(shell_repo, stamp="sh2")
        self.assertEqual(prev_sh["areas"]["frontend"]["files"], 1)
        self.assertEqual(live_sh["areas"]["frontend"]["files"], 1)

        # Loosened devRoutes preview matches live scan (full remap)
        self.config(devRoutes={"segments": ["internal"], "keep": []})
        self.scan(main_repo, stamp="dr1")
        self.config(devRoutes={"segments": ["internal"], "keep": ["/internal/ok"]})
        prev_dr = scan_mod.codemap_preview(self.con, [str(main_repo)], self.out)
        self.assertEqual(prev_dr["areas"]["frontend"]["files"], 2)
        # DB codemap_devroutes must not have been overwritten by dry-run
        live_dr = self.scan(main_repo, stamp="dr2")
        self.assertEqual(live_dr["areas"]["frontend"]["files"], 2)

    def test_scan_routes_json_keeps_real_router_file_when_later_files_exist(self):
        """scan-routes.json records src/routes.tsx instead of a later non-router file like src/z_utils.ts."""
        repo = git_repo(
            self.dir / "router-where",
            {
                "src/routes.tsx": (
                    "import { Zones } from './Zones';\n"
                    "export const routes = createBrowserRouter([{ path: '/zones', element: <Zones /> }]);\n"
                ),
                "src/Zones.tsx": "export const Zones = () => <div>Zones</div>;\n",
                "src/z_utils.ts": "export const helper = (x: number) => x + 1;\n",
            },
        )
        s = self.scan(repo, stamp="rw1")
        routes_doc = json.loads(Path(s["routes_file"]).read_text())
        self.assertEqual([(r["route"], r["file"]) for r in routes_doc["router_routes"]], [("/zones", "src/routes.tsx")])


if __name__ == "__main__":
    unittest.main()
