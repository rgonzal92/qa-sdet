"""The edge-case audit's trace findings (F10): a traced plan with no impact map and no saved walk is unchecked, an
impact id read stripped, an added `++ ` line never ends a diff's hunks, and a multi-ticket plan's risks and keys are each ticket's own."""

import os
import unittest

import test_consumers

from support import Base, git_repo

from qa_sdet import consumers, impact_map, plan_lint, ticket_change


class Unchecked(Base):
    def test_a_traced_plan_with_no_impact_map_and_no_walk_is_unchecked(self):  # Q8
        d = self.rundir("2026-12-07-PROJ-1")
        plan = {"kind": "plan", "tickets": [{"key": "PROJ-1", "acs": []}], "cases": []}
        traced = {**plan, "source_analysis": {"summary": "read the change"}}
        self.assertTrue(impact_map.read(traced, None, d).unchecked)
        self.assertFalse(impact_map.read({**traced, "kind": "explore"}, None, d).unchecked)
        self.assertFalse(impact_map.read(plan, None, d).unchecked)  # black box or --no-trace: nothing traced

    def test_an_impact_id_is_read_stripped(self):
        self.assertEqual(impact_map._impact_ids({"impact_ids": [" IMP-1 ", "IMP-2"]}), ["IMP-1", "IMP-2"])


class Spans(unittest.TestCase):
    def test_an_added_line_starting_with_two_pluses_keeps_the_next_hunks(self):
        diff = "\n".join(
            [
                "diff --git a/web/src/a.ts b/web/src/a.ts",
                "--- a/web/src/a.ts",
                "+++ b/web/src/a.ts",
                "@@ -3,0 +4,2 @@",
                "++ counter",
                "+++ more",
                "@@ -10 +12 @@",
                "-old",
                "+new",
                "diff --git a/web/src/b.ts b/web/src/b.ts",
                "--- a/web/src/b.ts",
                "+++ b/web/src/b.ts",
                "@@ -1,0 +2 @@",
                "+x",
            ]
        )
        self.assertEqual(ticket_change._spans(diff, "web/"), {"src/a.ts": [(4, 2), (12, 1)], "src/b.ts": [(2, 1)]})


class MultiTicketPlan(unittest.TestCase):
    def plan(self):
        risk = lambda cases: {"id": "R1", "severity": "low", "covering_cases": cases}
        return {
            "kind": "plan",
            "tickets": [
                {"key": "PROJ-1", "plan": {"risks": [risk(["TC-1"])]}, "acs": [{"id": "AC-1", "text": "a"}]},
                {"key": "PROJ-2", "plan": {"risks": [risk(["TC-2"])]}, "acs": [{"id": "AC-1", "text": "b"}]},
            ],
        }

    def test_one_risk_id_in_two_tickets_is_each_tickets_own(self):
        cases = [
            {"id": "TC-1 ", "ticket": "PROJ-1", "risk_ids": ["R1"]},
            {"id": "TC-2", "ticket": "proj-2", "risk_ids": ["R1"]},
        ]
        plan = self.plan()
        self.assertEqual(plan_lint._risk_warnings(plan, cases, plan["tickets"]), [])

    def test_a_case_ticket_in_any_case_covers_its_ac(self):
        plan = self.plan()
        cases = [{"id": "TC-1", "ticket": "proj-1 ", "ac": "AC-1"}, {"id": "TC-2", "ticket": "PROJ-2", "ac": "AC-1"}]
        self.assertEqual(plan_lint.uncovered_said(plan, cases), [])
        wrong = {"id": "TC-3", "ticket": "proj-2", "ac": "AC-9"}
        self.assertEqual(len(plan_lint.unknown_acs(plan["tickets"], [wrong])), 1)


class ConsumerFinder(Base):
    """The consumer finder's false negatives: each a page the walk missed, or a gap it said for no reason."""

    def index(self, files, name="src-folder"):
        root = self.t / name
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return consumers.Index([os.path.realpath(root)]), os.path.realpath(root)

    def test_a_private_declaration_exported_under_another_name_reads_the_change(self):
        text = (
            "export const LIMIT = 130;\nconst clamp = (n) => Math.min(n, LIMIT);\nexport { clamp as validate };\n"
            "export const other = 1;\n"
        )
        self.assertEqual(consumers._readers(consumers.parse("/r/v.ts", text), {"LIMIT"}), {"LIMIT", "validate"})

    def test_a_namespace_re_export_names_its_file_and_a_member_its_component(self):
        idx, root = self.index(
            {
                "src/pages/index.ts": "export * as Pages from './all';\n",
                "src/pages/all.ts": "export { Zones } from './Zones';\n",
                "src/pages/Zones.tsx": "export const Zones = () => null;\n",
                "src/AppRoutes.tsx": "import { Pages } from './pages';\n",
            }
        )
        at = lambda rel: os.path.join(root, rel)
        self.assertEqual(idx.origin(at("src/pages/index.ts"), "Pages"), [at("src/pages/all.ts")])
        self.assertEqual(
            consumers._components(idx, "Pages.Zones", at("src/AppRoutes.tsx")), [at("src/pages/Zones.tsx")]
        )

    def test_a_namespace_import_of_a_codegen_hook_is_the_operations_user(self):
        files = {k[4:]: v for k, v in test_consumers.GQL.items() if k.startswith("web/")}
        files["src/pages/Zones.tsx"] = (
            "import * as Gql from '../gql/zones';\nexport const Zones = () => Gql.useGetZonesQuery();\n"
        )
        idx, root = self.index(files)
        users = consumers._op_users(idx, consumers._operations(idx))
        self.assertEqual(users["GetZones"], {os.path.join(root, "src/pages/Zones.tsx")})

    def test_a_catch_all_path_alias_leaves_a_package_a_package_and_an_aliased_style_an_asset(self):
        idx, root = self.index(
            {
                "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"*": ["src/*"], "@/*": ["src/*"]}}}',
                "package.json": '{"dependencies": {"react": "18"}}',
                "src/a.ts": "export const a = 1;\n",
                "src/lib/util.ts": "export const u = 1;\n",
            }
        )
        a = os.path.join(root, "src/a.ts")
        self.assertEqual(idx.resolve("react", a), (None, "package"))
        self.assertEqual(idx.resolve("@/styles/x.css", a), (None, "asset"))
        self.assertEqual(idx.resolve("lib/util", a), (os.path.join(root, "src/lib/util.ts"), "file"))
        self.assertEqual(idx.resolve("left-pad", a), (None, "alias"))  # no dependency, no file: still a gap

    def test_a_backend_repo_named_like_a_test_folder_still_crosses(self):
        web = self.t / "web"
        web.mkdir()
        git_repo(web, {k[4:]: v for k, v in test_consumers.GQL.items() if k.startswith("web/")})
        api = self.t / "api-tests"
        api.mkdir()
        git_repo(api, {k[4:]: v for k, v in test_consumers.GQL.items() if k.startswith("api/")})
        found = test_consumers.walk(self, str(api / "Zones/ZoneQueries.cs"), "--repo", str(web), "--repo", str(api))
        self.assertEqual([r["route"] for r in found["routes"]], ["/zones"])

    def test_a_handler_known_only_by_the_code_map_is_crossed_when_a_service_climbs_to_it(self):
        web = self.t / "web"
        web.mkdir()
        files = {
            "src/zones/zones.service.ts": "export const listZones = () => [];\n",
            "src/zones/zones.controller.ts": "import { listZones } from './zones.service';\n"
            "export class ZonesController { list() { return listZones(); } }\n",
            "src/pages/Zones.tsx": "export const Zones = () => fetch('/api/zones');\n",
            "src/routes.tsx": "import { Zones } from './pages/Zones';\n"
            "export const routes = [{ path: '/zones', element: <Zones /> }];\n",
        }
        git_repo(web, files)
        test_consumers.map_rows(web, ("*", "api", "GET /api/zones", "list zones", "src/zones/zones.controller.ts:2"))
        found = test_consumers.walk(self, "src/zones/zones.service.ts", "--repo", str(web))
        self.assertEqual(
            [(r["route"], r["chain"]) for r in found["routes"]],
            [("/zones", ["src/zones/zones.service.ts", "src/zones/zones.controller.ts", "src/pages/Zones.tsx"])],
        )

    def test_a_section_host_reached_past_a_hub_by_a_shared_operation_names_its_section(self):
        self.config(sectionHosts=["/workspace"])
        pages = (*test_consumers.PAGES, "Workspace")
        files = {
            **test_consumers.HUB_WEB,
            "src/AppRoutes.tsx": test_consumers.router(pages),
            "src/ui/index.ts": "import { ZonePanel } from './ZonePanel';\nexport { Button } from './Button';\n"
            "export { Table } from './Table';\nexport const Panels = { ZonePanel };\n",  # its own code: the climb stops
            "src/ui/ZonePanel.tsx": "import { gql } from '@apollo/client';\n"  # the same query, its own literal
            "const q = gql`query GetZones { zones { id } }`;\nexport const ZonePanel = () => q;\n",
            "src/pages/Workspace.tsx": "import { Button, Panels } from '../ui';\n"
            "const panels = { 'Zone list': Panels.ZonePanel };\nexport const Workspace = ({ title }) => panels[title] || Button;\n",
        }
        web = self.t / "web"
        web.mkdir()
        git_repo(web, files)
        found = test_consumers.walk(self, "--route", "/zones", "--repo", str(web))
        self.assertIn("src/ui/index.ts", [h["file"] for h in found["pruned_hubs"]])
        self.assertEqual(
            [(r["route"], r.get("section_key")) for r in found["routes"] if r["file"] == "src/pages/Workspace.tsx"],
            [("/workspace", "Zone list")],
        )

    def test_a_route_param_in_brackets_braces_or_a_star_matches(self):
        self.assertEqual(consumers._route_match("/zones/[id]", "/zones/:id"), 2)
        self.assertEqual(consumers._route_match("/zones/{id}", "/zones/42"), 1)
        self.assertEqual(consumers._route_match("/zones/*", "/zones/7/edit"), 1)
        self.assertEqual(consumers._route_match("/zones/[id]", "/sites/7"), 0)


if __name__ == "__main__":
    unittest.main()
