"""The 10 validation scenarios of the test-planning-intelligence roadmap (Task 4.1), deterministic and token-free: each
runs the pieces a plan of that kind leans on, end to end on small synthetic traffic-ui sources: the consumer finder,
prep, the plan lint, ingest, trace memory and the impact scorer. A live run measures what the planner does with them
(tools/impact_baseline.py); these pin what it is given."""

import json
from unittest import mock

import test_consumers
import test_inbox
import test_plan_lint
import test_trace_memory

from support import ROOT, MemBase, cli, done, fake_acli, git, git_repo, load_hook, run

from qa_sdet import core, inbox, ingest, plan_lint, trace_memory

score = load_hook("impact_score", ROOT / "tools/impact_score.py").score
walk = test_consumers.walk
NO_KEY = {"origin": {"route": "/zones"}, "locations": [], "required_cases": [], "discovery_gaps": []}


def case(cid, route, **extra):
    return {"id": cid, "ticket": "PROJ-7", "title": f"{cid} check", "route": route, "priority": "P1",
            "navigation": ["Sign in"], "steps": [f"Open {route}", f"Check {cid}"], "expected": f"{cid} shown"} | extra  # fmt: skip


def ticket(*acs, **extra):
    return {"key": "PROJ-7", "acs": [{"id": a, "text": a, "route": r} for a, r in acs]} | extra


class Scenarios(MemBase):
    def routes(self, found):
        return sorted(r["route"] for r in found["routes"])

    def quiet(self, plan, run_dir=None):
        """The plan lint's quality warnings on `plan` in a fresh run folder, as sentences."""
        return [
            i.text for i in plan_lint.quality_warnings(plan, run_dir or self.rundir("2026-12-05-PROJ-7", plan=plan))
        ]

    def test_1_a_narrow_ui_change_reaches_one_page_and_plans_no_bloat(self):
        web = git_repo(self.t / "web", {
            "src/routes.tsx": "import { Home } from './Home';\nimport { Zones } from './Zones';\n"
                              "export const routes = [{ path: '/', element: <Home /> }, { path: '/zones', element: <Zones /> }];\n",
            "src/Home.tsx": "export const Home = () => 'Home';\n",
            "src/Zones.tsx": "import { ZoneTitle } from './ZoneTitle';\nexport const Zones = () => <ZoneTitle />;\n",
            "src/ZoneTitle.tsx": "export const ZoneTitle = () => 'Speed zones';\n",
        })  # fmt: skip
        found = walk(self, "src/ZoneTitle.tsx", "--repo", str(web))
        self.assertEqual((self.routes(found), found["unresolved"]), (["/zones"], []))
        plan = {"kind": "plan", "tickets": [ticket(("AC-1", "/zones"))], "cases": [case("TC-1", "/zones", ac="AC-1")]}
        self.assertEqual(self.quiet(plan), [])
        got = score(plan, NO_KEY)
        self.assertEqual((got["cases"], got["exact_duplicates"], got["scope_violations"]), (1, 0, []))

    def test_2_a_shared_component_reaches_every_page_through_its_chains(self):
        found = walk(self, *test_consumers.SEEDS, "--repo", str(test_consumers.APP))
        key = test_consumers.KEY
        known = {x["route"] for x in key["locations"]} | {key["origin"]["route"], *key.get("acceptable_routes", [])}
        self.assertTrue({"/agency/signals.html", "/agency/intersection.html"} <= set(self.routes(found)) <= known)
        self.assertNotIn("route-component", [u["kind"] for u in found["unresolved"]])
        for r in found["routes"]:
            for chain in r.get("chains", [r["chain"]]):
                self.assertIn(chain[0], test_consumers.SEEDS)  # every chain leads back to the change

    def test_3_a_graphql_resolver_in_a_sibling_repo_reaches_the_apollo_page(self):
        ws, app, _ = test_consumers.GraphqlAndSections.workspace(self)
        self.config(sourceRoots=[str(ws)])
        found = walk(self, "--ticket", "PROJ-31", "--repo", str(app))
        (route,) = found["routes"]
        self.assertEqual((route["route"], route["chain"][0]), ("/zones", "api/Zones/ZoneQueries.cs"))
        self.assertEqual([e["endpoint"] for e in found["endpoints"]], ["POST /graphql#GetZones"])

    def test_4_a_tenant_role_flag_rule_is_a_decision_table_with_its_high_risk_covered(self):
        risks = [{"id": "R-1", "text": "A viewer of another tenant edits limits", "severity": "High",
                  "covering_cases": ["TC-1", "TC-2", "TC-3"]}]  # fmt: skip
        cases = [
            case(f"TC-{n}", "/zones", ac="AC-1", technique="decision-table", risk_ids=["R-1"],
                 title=f"{tenant} {role} with SPEED_ZONES {flag}", prerequisites=f"Tenant {tenant}, role {role}")
            for n, (tenant, role, flag) in enumerate((("North", "editor", "on"), ("North", "viewer", "on"),
                                                      ("South", "editor", "off")), 1)
        ]  # fmt: skip
        plan = {"kind": "plan", "tickets": [ticket(("AC-1", "/zones"), plan={"risks": risks})], "cases": cases}
        self.assertEqual(self.quiet(plan), [])
        risks[0]["covering_cases"] = []
        for c in cases:
            c["risk_ids"] = []
        self.assertEqual(
            self.quiet(plan), ["PROJ-7 risk R-1 is High and no case covers it: cover it, or give an exclusion_reason"]
        )

    def test_5_a_sparse_bug_brings_its_comment_repro_and_needs_a_defect_analysis(self):
        self.config(jiraKeyPrefix="PROJ")
        for route in ("/zones", "/form"):
            ingest.ingest(self.con, {**run(), "target": route, "pages": [{"route": route, "name": route[1:]}]})
        view = {
            "key": "PROJ-7",
            "fields": {"summary": "Limit lost", "description": "It breaks.", "issuetype": {"name": "Bug"}},
        }
        comments = {"PROJ-7": done(0, out=json.dumps([{"body": "Repro: save 130 on /form, then open /zones"}]))}
        with fake_acli(test_inbox.acli({"PROJ-7": done(0, out=json.dumps(view))}, comments)):
            data = json.loads(cli("prep", str(self.proj), "7")[1])
        self.assertEqual(data["plan_skeleton"]["tickets"][0]["issue_type"], "Bug")
        self.assertTrue({"/zones", "/form"} <= {x["route"] for x in data["context"]["candidate_routes"]})
        plan = {"kind": "plan", "tickets": [ticket(("AC-1", "/form"), issue_type="Bug")],
                "cases": [case("TC-1", "/form", ac="AC-1"), case("TC-2", "/zones", ac="AC-1")]}  # fmt: skip
        self.assertEqual(len(self.quiet(plan)), 2)  # the Defect fix asks for its analysis and its original repro
        plan["tickets"][0]["defect_analysis"] = {"root_cause": "rounding", "trigger_conditions": ["130", "130.5"],
                                                 "sibling_paths": ["/zones"]}  # fmt: skip
        plan["cases"][0]["category"] = "original-defect"
        self.assertEqual(self.quiet(plan), [])

    def test_6_a_bug_in_shared_code_reaches_its_consumers_never_the_decoy(self):
        web = git_repo(self.t / "web", {
            "src/routes.tsx": "import { A } from './A';\nimport { B } from './B';\nimport { Decoy } from './Decoy';\n"
                              "export const routes = [{ path: '/a', element: <A /> }, { path: '/b', element: <B /> },"
                              " { path: '/decoy', element: <Decoy /> }];\n",
            "src/shared/index.ts": "export { clamp } from './clamp';\nexport { Button } from './Button';\n",
            "src/shared/clamp.ts": "export const clamp = (n) => Math.min(n, 130);\n",
            "src/shared/Button.tsx": "export const Button = () => null;\n",
            "src/A.tsx": "import { clamp } from './shared';\nexport const A = () => clamp(1);\n",
            "src/B.tsx": "import { clamp, Button } from './shared';\nexport const B = () => clamp(2);\n",
            "src/Decoy.tsx": "import { Button } from './shared';\nexport const Decoy = () => <Button />;\n",
        })  # fmt: skip
        found = walk(self, "src/shared/clamp.ts", "--repo", str(web))
        self.assertEqual(self.routes(found), ["/a", "/b"])  # the decoy shares only the Button
        plan = {"kind": "plan", "tickets": [ticket(("AC-1", "/a"))],
                "impact_map": [{"id": "IMP-1", "area": "B limit", "route": "/b", "covering_cases": ["TC-2"], "evidence": "Source-verified"}],
                "cases": [case("TC-1", "/a", ac="AC-1"), case("TC-2", "/b", impact_ids=["IMP-1"])]}  # fmt: skip
        got = score(
            plan, dict(NO_KEY, origin={"route": "/a"}, locations=[{"id": "L1", "route": "/b", "match": ["limit"]}])
        )
        self.assertEqual((got["wiring_ok"], got["scope_violations"]), (True, []))
        self.assertEqual(self.quiet(plan), [])

    def test_7_boundary_rules_keep_the_server_rules_beside_a_busy_pages_client_rules(self):
        with self.con:
            self.con.execute("INSERT INTO pages(route) VALUES('/zones')")
            rows = [("/zones", "rule", f"field {i:02}", "max 130", "frontend") for i in range(60)]
            rows += [("/zones", "api", "save", "POST /api/zones", "frontend")]  # the page's call: its server rules
            rows += [("*", "rule", f"POST /api/zones speed {i}", "server rule", "backend") for i in range(20)]
            for page, kind, label, value, area in rows:
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, kind, label, value, "src/Z.jsx:1", "/repo", area, core.now(), "src/Z.jsx"),
                )
        code = inbox._route_code(self.con, ["/zones"], ["speed"])["/zones"]
        self.assertEqual(sum("POST /api/zones speed" in x for x in code), 15)
        self.assertEqual(self.quiet(test_plan_lint.BVA), [])  # 130 and 131: two cases, never duplicates

    def test_8_strict_scope_routes_the_unrelated_bug_to_findings_and_no_orphan_case(self):
        key = dict(NO_KEY, out_of_scope_findings=[{"match": ["footer"]}])
        plan = {"kind": "plan", "tickets": [ticket(("AC-1", "/zones"))],
                "cases": [case("TC-1", "/zones", ac="AC-1"), case("TC-2", "/zones", title="Footer year")],
                "source_analysis": {"out_of_scope_findings": ["The footer shows last year"]}}  # fmt: skip
        self.assertEqual(
            self.quiet(plan),
            ["TC-2 names no AC, impact entry or risk and has no rationale: tie it to one, or say why it is in scope"],
        )
        plan["cases"].pop()
        got = score(plan, key)
        self.assertEqual((self.quiet(plan), got["out_of_scope_findings_captured"]), ([], True))

    def test_9_stale_memory_is_corrected_the_users_word_kept_and_a_branch_switch_seen_without_git(self):
        ingest.ingest(self.con, run(route="/zones", facts=[{"kind": "rule", "text": "Badge shows on /zones"}]))
        cli("remember", "/zones", "rule", "The user's own rule")
        fact, mine = (r[0] for r in self.con.execute("SELECT id FROM facts ORDER BY id"))
        repo = test_trace_memory.TraceMemoryCore.make_repo(self)
        consumers = [{"area": "Zone list", "route": "/zones", "relationship": "Lists it"},
                     {"area": "Badge", "component": "SpeedBadge", "route": "/form.html", "relationship": "Shows it"}]  # fmt: skip
        payload = test_trace_memory.TraceMemoryCore.sample_payload(self, repo, consumers=consumers)
        tid = trace_memory.save_trace(self.con, payload)["id"]
        corrections = [{"text": "The badge left the zone list", "fact_id": fact}, {"text": "Kept", "fact_id": mine},
                       {"text": "The badge left the form", "trace_id": tid, "location": "SpeedBadge"}]  # fmt: skip
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-7"}],
            "source_analysis": {"memory_corrections": corrections},
        }
        self.assertEqual(ingest.ingest_plan(self.con, plan, core.now())["corrected"], {"facts": 1, "consumers": 1})
        self.assertEqual(dict(self.con.execute("SELECT id, stale FROM facts").fetchall()), {fact: 1, mine: 0})
        git(repo, "checkout", "-qb", "other")
        with mock.patch("subprocess.run", side_effect=AssertionError("git spawned")):
            meta = trace_memory.live_repo_meta([str(repo)])[str(repo)]
        self.assertEqual(meta["branch"], "other")
        self.assertEqual(
            score(plan, dict(NO_KEY, memory_corrections=[{"match": ["zone list"]}]))["memory_corrections_found"], True
        )

    def test_10_a_repeated_investigation_starts_from_the_fresh_trace_and_a_dirty_one_waits(self):
        repo = test_trace_memory.TraceMemoryCore.make_repo(self)
        payload = test_trace_memory.TraceMemoryCore.sample_payload(self, repo)
        tid = trace_memory.save_trace(self.con, payload)["id"]
        found, more = trace_memory.suggested_locations(self.con, ["/zones"], [])
        self.assertEqual(([(x["trace_id"], x["route"]) for x in found], more), ([(tid, "/zones")], 0))
        self.assertEqual(found[0]["freshness"], "fresh")
        (repo / "src/SpeedZoneForm.jsx").write_text("export function SpeedZoneForm() { return 'changed'; }\n")
        skipped = trace_memory.save_trace(self.con, dict(payload, summary="Again"))
        self.assertEqual((skipped["stored"], skipped["reason"].startswith("dirty repo")), (False, True))
