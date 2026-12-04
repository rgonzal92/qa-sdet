"""A plan's confirmed affected locations in trace knowledge (GitHub #10): kept with their chain and source files from
clean repos, suggested by `qa-mem prep` for a matching route or file, each with its own freshness label. Driven
through `qa-mem ingest`, `qa-mem traces` and `qa-mem prep`."""

import json
import os
import time
import unittest

from support import MemBase, cli, core, git, git_repo

FILES = {
    "src/shared/AgencyLabel.tsx": "export const AgencyLabel = () => 'Agency';\n",
    "src/pages/Agencies.tsx": "import { AgencyLabel } from '../shared/AgencyLabel';\n",
    "src/pages/Reports.tsx": "import { AgencyLabel } from '../shared/AgencyLabel';\n",
    "src/pages/Unrelated.tsx": "export const Unrelated = 1;\n",
}


class AffectedLocations(MemBase):
    def setUp(self):
        super().setUp()
        self.repo = git_repo(self.t / "app", FILES)
        self.config(sourcePaths=[str(self.repo)])

    def entry(self, n, route, **extra):
        return {
            "id": f"IMP-{n}",
            "area": f"Area {n}",
            "route": route,
            "layer": "ui",
            "dependency_kind": "downstream",
            "relationship": f"AgencyLabel -> page {n}",
            "risk": "High",
            "evidence": "Source-verified",
            "component": f"Label column {n}",
            "covering_cases": [],
            "exclusion_reason": "not run here",
            **extra,
        }

    def plan(self, impact, key="PROJ-7"):
        return {
            "kind": "analysis",
            "created": core.now(),
            "tickets": [{"key": key, "summary": f"Agency label change {key}"}],
            "cases": [],
            "impact_map": impact,
            "source_analysis": {
                "summary": "The agency label is shared by the agencies and reports pages.",
                "files": [{"repo": str(self.repo), "src": "src/shared/AgencyLabel.tsx"}],
            },
        }

    def standard_impact(self):
        return [
            self.entry(1, "/agencies", files=["src/shared/AgencyLabel.tsx", "src/pages/Agencies.tsx"]),
            self.entry(
                2,
                "/reports",
                evidence="Runtime-verified",
                files=[
                    {"repo": str(self.repo), "src": "src/pages/Reports.tsx:3"},
                    {"repo": str(self.repo), "src": "src/shared/AgencyLabel.tsx"},
                ],
            ),
            self.entry(3, "/dash", evidence="Intended", files=["src/pages/Unrelated.tsx"]),
        ]

    def ingest_plan(self, impact, name="tickets/PROJ-7-agency", key="PROJ-7"):
        self.rundir(name, plan=self.plan(impact, key))
        rc, _, err = cli("ingest", str(self.home))
        self.assertEqual(rc, 0, err)

    def traces(self):
        rc, out, err = cli("traces", "--json")
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def prep(self, query):
        rc, out, err = cli("prep", str(self.proj), "--query", query)
        self.assertEqual(rc, 0, err)
        return json.loads(out)["source"]

    # ---------- storage ----------
    def test_confirmed_locations_are_kept_with_component_chain_and_files(self):
        self.ingest_plan(self.standard_impact())
        [trace] = self.traces()
        locs = trace["consumers"]
        self.assertEqual([c["area"] for c in locs], ["Area 1", "Area 2"])  # Intended: not confirmed, not kept
        first, second = locs
        self.assertEqual(first["route"], "/agencies")
        self.assertEqual(first["component"], "Label column 1")
        self.assertEqual(first["relationship"], "AgencyLabel -> page 1")
        repo = os.path.realpath(self.repo)
        self.assertEqual(
            first["files"],
            [{"repo": repo, "src": "src/shared/AgencyLabel.tsx"}, {"repo": repo, "src": "src/pages/Agencies.tsx"}],
        )
        self.assertEqual(
            second["files"],
            [{"repo": repo, "src": "src/pages/Reports.tsx"}, {"repo": repo, "src": "src/shared/AgencyLabel.tsx"}],
        )
        # each location's files are anchored with the trace's, so the trace's freshness covers them
        self.assertEqual(
            {f["src"] for f in trace["files"]},
            {"src/shared/AgencyLabel.tsx", "src/pages/Agencies.tsx", "src/pages/Reports.tsx"},
        )

    def test_a_location_file_in_a_dirty_repo_keeps_nothing(self):
        other = git_repo(self.t / "api", {"routes/agencies.js": "app.get('/api/agencies');\n"})
        (other / "routes/agencies.js").write_text("// uncommitted\n")
        impact = [self.entry(1, "/agencies", files=[{"repo": str(other), "src": "routes/agencies.js"}])]
        self.ingest_plan(impact)
        self.assertEqual(self.traces(), [])

    def test_a_real_feature_fits_the_location_cap(self):
        self.assertEqual(core.MAX_TRACE_LOCATIONS, 40)
        impact = [self.entry(n, f"/page-{n}", files=["src/shared/AgencyLabel.tsx"]) for n in range(1, 46)]
        self.ingest_plan(impact)
        [trace] = self.traces()
        self.assertEqual(len(trace["consumers"]), core.MAX_TRACE_LOCATIONS)
        self.assertEqual(trace["consumers"][-1]["route"], "/page-40")

    # ---------- retrieval ----------
    def test_prep_suggests_locations_by_route_with_their_freshness(self):
        self.ingest_plan(self.standard_impact())
        src = self.prep("The agency label on /agencies shows the pattern label")
        [loc] = src["suggested_locations"]
        self.assertEqual(
            {k: loc[k] for k in ("route", "area", "component", "relationship", "matched", "freshness")},
            {
                "route": "/agencies",
                "area": "Area 1",
                "component": "Label column 1",
                "relationship": "AgencyLabel -> page 1",
                "matched": "route",
                "freshness": "fresh",
            },
        )
        self.assertEqual(loc["files"], ["src/shared/AgencyLabel.tsx", "src/pages/Agencies.tsx"])
        self.assertEqual(loc["changed_files"], [])
        self.assertEqual(loc["source_ref"], "PROJ-7")
        self.assertNotIn("evidence", loc)  # memory is never evidence (ADR 0014)

    def test_prep_suggests_locations_whose_chain_holds_a_named_file(self):
        self.ingest_plan(self.standard_impact())
        src = self.prep("Fix the text in AgencyLabel.tsx")
        self.assertEqual(
            [(x["route"], x["matched"]) for x in src["suggested_locations"]],
            [("/agencies", "file"), ("/reports", "file")],
        )

    def test_prep_suggests_locations_whose_chain_holds_a_code_map_hit_file(self):
        self.ingest_plan(self.standard_impact())
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "*",
                    "rule",
                    "pattern label",
                    "the agency's pattern label",
                    "src/pages/Reports.tsx:1",
                    str(self.repo),
                    "frontend",
                    "t",
                    "src/pages/Reports.tsx",
                ),
            )
        src = self.prep("pattern label wording")
        self.assertEqual([(x["route"], x["matched"]) for x in src["suggested_locations"]], [("/reports", "file")])

    def test_prep_says_how_many_suggestions_it_left_out(self):
        for key in ("PROJ-7", "PROJ-8"):
            impact = [self.entry(n, f"/{key}-{n}", files=["src/shared/AgencyLabel.tsx"]) for n in range(1, 41)]
            self.ingest_plan(impact, name=f"tickets/{key}-agency", key=key)
        src = self.prep("AgencyLabel.tsx")
        self.assertEqual(len(src["suggested_locations"]), core.MAX_TRACE_LOCATIONS)
        self.assertEqual(src["suggested_locations_omitted"], 40)
        self.assertNotIn("suggested_locations_omitted", self.prep("label on /PROJ-7-1"))

    def test_prep_suggests_nothing_for_an_unrelated_ticket(self):
        self.ingest_plan(self.standard_impact())
        self.assertEqual(self.prep("Speed zones on /zones reject 131")["suggested_locations"], [])

    def test_the_newest_plan_wins_a_location_both_confirmed(self):
        self.ingest_plan(self.standard_impact())
        time.sleep(1.1)  # core.now() has second precision: the second plan is the newer trace
        newer = [self.entry(1, "/agencies", relationship="the newer chain", files=["src/pages/Agencies.tsx"])]
        newer[0]["area"] = "area 1"  # the same location, said in another case
        self.ingest_plan(newer, name="tickets/PROJ-8-agency", key="PROJ-8")
        src = self.prep("label on /agencies")
        [loc] = src["suggested_locations"]
        self.assertEqual((loc["relationship"], loc["source_ref"]), ("the newer chain", "PROJ-8"))

    # ---------- freshness ----------
    def test_a_location_whose_file_changed_is_labelled_and_the_others_stay_fresh(self):
        self.ingest_plan(self.standard_impact())
        (self.repo / "src/pages/Agencies.tsx").write_text("// the page moved the label\n")
        git(self.repo, "commit", "-qam", "edit")
        by_route = {x["route"]: x for x in self.prep("AgencyLabel.tsx")["suggested_locations"]}
        self.assertEqual(by_route["/agencies"]["freshness"], "changed")
        self.assertEqual(by_route["/agencies"]["changed_files"], ["src/pages/Agencies.tsx"])
        self.assertEqual(by_route["/reports"]["freshness"], "fresh")

        (self.repo / "src/shared/AgencyLabel.tsx").write_text("// rewritten\n")
        by_route = {x["route"]: x for x in self.prep("AgencyLabel.tsx")["suggested_locations"]}
        self.assertEqual(by_route["/agencies"]["freshness"], "stale")  # every file it was confirmed from changed
        self.assertEqual(by_route["/reports"]["freshness"], "changed")

    def test_an_old_location_is_aging(self):
        self.ingest_plan(self.standard_impact())
        old = "2020-01-01T00:00:00Z"
        with self.con:
            self.con.execute("UPDATE trace_knowledge SET ts=?", (old,))
        [loc] = self.prep("label on /agencies")["suggested_locations"]
        self.assertEqual(loc["freshness"], "aging")
        self.assertEqual(loc["traced_at"], old)

    def test_a_location_without_files_takes_its_trace_freshness(self):
        self.ingest_plan([self.entry(1, "/agencies")])
        (self.repo / "src/shared/AgencyLabel.tsx").write_text("// rewritten\n")
        [loc] = self.prep("label on /agencies")["suggested_locations"]
        self.assertEqual((loc["files"], loc["freshness"]), ([], "stale"))


if __name__ == "__main__":
    unittest.main()
