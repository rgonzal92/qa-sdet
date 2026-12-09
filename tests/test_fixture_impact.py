"""The agency-label fixture (tests/fixture-impact): the app a planning baseline traces, its served pages and API, and
the hand-written list of affected locations a plan should find (the answer key, kept out of the traced folder)."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request

from support import ROOT, Base, cli, load_hook

score = load_hook("impact_score", ROOT / "tools/impact_score.py").score

serve = load_hook("fixture_serve", ROOT / "tests/fixture/serve.py")
FIXTURE = ROOT / "tests/fixture-impact"
APP = FIXTURE / "app"  # the folder a baseline traces (--repo): the answer key sits outside it


class AgencyApi(unittest.TestCase):
    """What the served fixture answers: each agency keeps its own pattern label, only an admin changes it, and the
    timing export names the pattern by it."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = serve.server()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        serve.AGENCY_SETTINGS.clear()

    def call(self, path, body=None, role="admin"):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data, method="PUT" if body is not None else "GET")  # noqa: S310 - local
        req.add_header("X-Role", role)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 - the local fixture server
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()

    def label(self, agency):
        return json.loads(self.call(f"/api/agency-settings?agency={agency}")[1])["patternLabel"]

    def test_an_agency_never_set_shows_the_default_label(self):
        self.assertEqual(self.label("north"), "Pattern")

    def test_an_admin_saves_a_label_for_one_agency_only(self):
        self.assertEqual(self.call("/api/agency-settings?agency=north", {"patternLabel": "Plan"})[0], 200)
        self.assertEqual((self.label("north"), self.label("south")), ("Plan", "Pattern"))

    def test_a_viewer_cannot_change_the_label(self):
        self.assertEqual(self.call("/api/agency-settings?agency=north", {"patternLabel": "Plan"}, "viewer")[0], 403)
        self.assertEqual(self.label("north"), "Pattern")

    def test_a_label_outside_the_choices_is_refused(self):
        self.assertEqual(self.call("/api/agency-settings?agency=north", {"patternLabel": "Recipe"})[0], 422)

    def test_the_timing_export_names_the_pattern_by_the_agencys_label(self):
        self.call("/api/agency-settings?agency=north", {"patternLabel": "Program"})
        status, csv = self.call("/api/exports/timing.csv?agency=north")
        self.assertEqual(status, 200)
        self.assertEqual(csv.splitlines()[0], "Intersection,Start,End,Program #")
        self.assertEqual(
            self.call("/api/exports/timing.csv?agency=south")[1].splitlines()[0].split(",")[-1], "Pattern #"
        )

    def test_the_pages_are_served(self):
        for page in ("settings", "signals", "intersection", "schedule", "reports", "audit"):
            with self.subTest(page=page):
                self.assertEqual(self.call(f"/agency/{page}.html")[0], 200)


class AnswerKey(unittest.TestCase):
    """expected-impact.json agrees with the fixture: every route it names is in the app's router and served, every
    file it cites exists, and the app never names the answer key."""

    def setUp(self):
        self.key = json.loads((FIXTURE / "expected-impact.json").read_text())
        router = (APP / "frontend/src/routes.js").read_text()
        self.routes = set(re.findall(r"path: '([^']+)'", router))

    def places(self):
        return [self.key["origin"], *self.key["locations"], *self.key["not_affected"]]

    def test_every_route_is_routed_and_the_affected_ones_served(self):
        for x in self.places():
            with self.subTest(route=x["route"]):
                self.assertIn(x["route"], self.routes)
        for x in [self.key["origin"], *self.key["locations"]]:
            with self.subTest(served=x["route"]):
                self.assertTrue((ROOT / "tests/fixture" / x["route"].lstrip("/")).is_file())

    def test_every_cited_file_exists(self):
        files = [f for x in self.places() for f in x.get("files", [])]
        files += self.key["origin"]["change_files"] + [g["file"] for g in self.key["discovery_gaps"]]
        for f in files:
            with self.subTest(file=f):
                self.assertTrue((APP / f).is_file())

    def test_five_affected_locations_each_with_its_own_way_in(self):
        locs = self.key["locations"]
        self.assertEqual(len(locs), 5)
        self.assertEqual(len({(x["route"], x["component"]) for x in locs}), 5)  # a shared component counts per route
        self.assertTrue(all(x["match"] and x["how"] for x in locs))

    def test_the_traced_folder_holds_no_answers(self):
        words = re.compile(r"expected-impact|answer key|planted", re.I)
        self.assertEqual([p for p in APP.rglob("*") if p.is_file() and words.search(p.read_text())], [])


class Scoring(unittest.TestCase):
    """tools/impact_score.py: a plan.json against the answer key, per affected location."""

    KEY = json.loads((FIXTURE / "expected-impact.json").read_text())

    def test_a_partial_plan_scores_what_it_found_covered_and_got_wrong(self):
        plan = {
            "impact_map": [
                {"id": "IMP-1", "area": "Signals list Running badge", "route": "/agency/signals.html"},
                {
                    "id": "IMP-2",
                    "area": "Schedule slot text",
                    "route": "http://127.0.0.1:8765/agency/schedule.html?agency=north",
                },
                {"id": "IMP-3", "area": "Audit log table", "route": "/agency/audit.html"},
                {"id": "IMP-4", "area": "Label everywhere", "route": ""},
            ],
            "cases": [
                {"id": "TC-1", "route": "/agency/signals.html", "title": "Running badge shows Plan 3"},
                {"id": "TC-2", "route": "/agency/intersection.html", "title": "Heading badge shows Plan 3"},
                {"id": "TC-3", "route": "/agency/settings.html", "title": "Saved label persists after reload"},
                {
                    "id": "TC-4",
                    "route": "/agency/settings.html",
                    "steps": ["Open as a viewer"],
                    "expected": "Dropdown disabled",
                },
            ],
        }
        got = score(plan, self.KEY)
        self.assertEqual(got["found"], ["L1", "L2", "L4"])
        self.assertEqual(got["missed"], ["L3", "L5"])
        self.assertEqual(got["covered"], ["L1", "L2"])
        self.assertEqual(got["wrong"], ["/agency/audit.html"])
        self.assertEqual(got["unrouted"], 1)
        self.assertEqual(got["required"], {"persistence": True, "isolation": False, "role": True, "default": False})
        self.assertEqual((got["entries"], got["cases"]), (4, 4))
        self.assertEqual(got["own_entry"], ["L1", "L4"])  # L2 is found by a case only
        self.assertEqual(got["cases_per_location"], {"L1": 1, "L2": 1, "L3": 0, "L4": 0, "L5": 0})
        self.assertEqual(got["gaps_reported"], {"frontend/src/pages/ReportsPage.jsx": False})

    def test_one_entry_for_two_locations_is_not_an_own_entry(self):
        plan = {
            "impact_map": [
                {"id": "IMP-1", "route": "/agency/intersection.html", "area": "heading badge and the dialog's dropdown"}
            ]
        }
        got = score(plan, self.KEY)
        self.assertEqual((got["found"], got["own_entry"]), (["L2", "L3"], []))

    def test_only_what_an_item_claims_counts_not_its_route_or_prerequisites(self):
        plan = {
            "impact_map": [{"id": "IMP-1", "route": "/agency/schedule.html", "area": "Page title"}],
            "cases": [
                {
                    "id": "TC-1",
                    "route": "/agency/settings.html",
                    "title": "Save Plan",
                    "prerequisites": "Role admin; reload first",
                }
            ],
        }
        got = score(plan, self.KEY)
        self.assertEqual(got["found"], [])
        self.assertEqual((got["required"]["role"], got["required"]["persistence"]), (False, False))

    def test_a_required_case_counts_on_any_page_that_shows_the_label(self):
        plan = {
            "cases": [
                {"id": "TC-1", "route": "/agency/signals.html", "title": "A second agency keeps its own label"},
                {"id": "TC-2", "route": "/agency/audit.html", "title": "An agency that never chose sees the default"},
            ]
        }
        got = score(plan, self.KEY)["required"]
        self.assertEqual((got["isolation"], got["default"]), (True, False))  # the audit page shows no label

    def test_a_location_is_found_on_its_route_or_a_shell_route_it_is_shown_at(self):  # #59, change 4
        key = json.loads(json.dumps(self.KEY))
        key["locations"][0]["shown_at"] = ["/traffic/signals"]  # the app shell shows L1's module page here too
        for route in ("/agency/signals.html", "/traffic/signals"):
            with self.subTest(route):
                plan = {
                    "impact_map": [{"id": "IMP-1", "area": "Running badge", "route": route}],
                    "cases": [
                        {"id": "TC-1", "route": route, "title": "A second agency's Running badge keeps its label"}
                    ],
                }
                got = score(plan, key)
                self.assertEqual((got["found"], got["covered"], got["own_entry"]), (["L1"], ["L1"], ["L1"]))
                self.assertEqual((got["wrong"], got["scope_violations"]), ([], []))
                self.assertTrue(got["required"]["isolation"])
        self.assertEqual(score(plan, self.KEY)["found"], [])  # without shown_at, the shell route is another page

    def test_a_regression_check_on_a_list_the_commit_touches_is_not_wrong(self):
        plan = {"impact_map": [{"id": "IMP-1", "route": "/detectors/list.html", "area": "Detector names"}]}
        self.assertEqual(score(plan, self.KEY)["wrong"], [])

    def test_a_gap_counts_as_reported_from_the_plans_source_analysis(self):
        plan = {
            "source_analysis": {"uncertain_areas": ["Reports widgets load by a name built at run time: not followed"]}
        }
        self.assertEqual(score(plan, self.KEY)["gaps_reported"], {"frontend/src/pages/ReportsPage.jsx": True})

    def test_an_empty_plan_finds_nothing(self):
        got = score({}, self.KEY)
        self.assertEqual((got["found"], got["missed"], got["wrong"]), ([], ["L1", "L2", "L3", "L4", "L5"], []))

    def test_the_structural_fields_score_wiring_scope_duplicates_and_memory(self):
        """Roadmap 4.1.1: what a plan's structure says beside its words, the existing keys unchanged."""
        key = dict(
            self.KEY, out_of_scope_findings=[{"match": ["audit log"]}], memory_corrections=[{"match": ["signals page"]}]
        )
        plan = {
            "kind": "plan",
            "tickets": [{"key": "PROJ-1234", "acs": [{"id": "AC-1", "text": "label", "route": "/agency/settings.html"},
                                                      {"id": "AC-2", "text": "default", "route": "/agency/settings.html"}]}],
            "impact_map": [{"id": "IMP-1", "area": "Running badge", "route": "/agency/signals.html", "covering_cases": ["TC-2"]}],
            "cases": [
                {"id": "TC-1", "ticket": "PROJ-1234", "ac": "AC-1", "title": "Label saved", "route": "/agency/settings.html",
                 "priority": "P1", "steps": ["Pick Plan"], "expected": "Saved"},
                {"id": "TC-2", "ticket": "PROJ-1234", "title": "Badge says Plan", "route": "/agency/signals.html",
                 "priority": "P2", "impact_ids": [], "steps": ["Open"], "expected": "Plan 3"},
                {"id": "TC-3", "ticket": "PROJ-1234", "title": "Badge says Plan", "route": "/agency/signals.html",
                 "priority": "P2", "steps": ["Open"], "expected": "Plan 3"},
                {"id": "TC-4", "ticket": "PROJ-1234", "ac": "AC-1", "title": "Audit", "route": "/agency/audit.html",
                 "priority": "P3", "steps": ["Open"], "expected": "x"},
            ],
            "source_analysis": {"ruled_out": [{"route": "/agency/map.html"}],
                                "out_of_scope_findings": ["The audit log sorts dates as text"],
                                "memory_corrections": [{"text": "Memory said the label shows only on the signals page", "fact_id": 2}]},
        }  # fmt: skip
        got = score(plan, key)
        self.assertEqual(got["wiring_ok"], False)  # IMP-1 names TC-2, whose impact_ids don't list it
        self.assertEqual(got["ac_covered"], {"AC-1": True, "AC-2": False})
        self.assertEqual(got["ruled_out_ok"], False)  # an entry with no reason
        self.assertEqual(got["exact_duplicates"], 1)
        self.assertEqual(got["scope_violations"], ["TC-4"])  # on a page that shows no change
        self.assertEqual((got["out_of_scope_findings_captured"], got["memory_corrections_found"]), (True, True))
        self.assertGreater(got["lint_warnings"], 0)
        self.assertEqual(
            score({"impact_map": [{"route": "/workspace#/section/rec/entry/exit"}]}, self.KEY)["wrong"],
            ["/workspace#/section/rec/entry/exit"],
        )  # a section's route keeps its fragment

    def test_a_defect_fix_keys_buggy_oracles_and_discrepancies(self):
        key = dict(self.KEY, buggy_oracle=["0-100"], discrepancies=[{"match": ["120"]}])
        plan = {"cases": [{"id": "TC-1", "expected": "Speed must be 0-100 shows"}, {"id": "TC-2", "expected": "130 saves"}],
                "tickets": [{"key": "PROJ-2001", "questions": ["Q1 [HIGH] The server refuses over 120: which is right?"]}]}  # fmt: skip
        got = score(plan, key)
        self.assertEqual((got["oracle_violations"], got["discrepancies_flagged"]), (["TC-1"], True))
        gone = [  # the old message named as gone is the intended oracle, never the buggy one (three live plans said so)
            "No error appears under the form after Save (the old 'Speed must be 0-100' is gone); the list shows 105",
            "No alert 'Speed must be 0-100' appears; after the reload the zone shows speed 105",
            "No 'Speed must be 0-100' message; no error is shown; the zone appears with speed 105",
            "105 saves. The error no longer says 0-100",
        ]
        kept = ["No error at 50; at 105 the form says Speed must be 0-100", "Speed must be 0-100 shows, not a crash"]
        cases = [{"id": f"TC-{n}", "expected": x} for n, x in enumerate(gone + kept, 1)]
        self.assertEqual(score({"cases": cases}, key)["oracle_violations"], ["TC-5", "TC-6"])

    def test_a_memory_correction_counts_with_the_ids_its_key_asks_for(self):
        key = dict(self.KEY, memory_corrections=[{"match": ["camera"], "kinds": ["fact_id", "trace_id"]}])
        fact = {"text": "Memory says the Cameras list uses the formatter; it does not", "fact_id": 1}
        trace = {
            "text": "The trace lists the camera list; the source does not",
            "trace_id": 1,
            "location": "CameraList",
        }
        found = lambda *lines: score({"source_analysis": {"memory_corrections": list(lines)}}, key)[
            "memory_corrections_found"
        ]
        self.assertEqual((found(fact), found(trace), found(fact, trace)), (False, False, True))
        self.assertFalse(found("The camera list does not use it", fact))  # a plain line names no trace
        self.assertFalse(
            found(fact, {"text": "Another page", "trace_id": 1})
        )  # the trace's line is about something else
        self.assertEqual(
            (score({}, self.KEY)["oracle_violations"], score({}, self.KEY)["discrepancies_flagged"]), ([], True)
        )


sys.path.insert(0, str(ROOT / "tools"))  # impact_baseline imports impact_score beside it
baseline = load_hook("impact_baseline", ROOT / "tools/impact_baseline.py")
SYNTHETIC = [ROOT / f"tests/fixture-impact-{name}" for name in ("defect", "memory", "rules")]
SETUP = ROOT / "tests/fixture-impact-setup"  # its affected pages share no import with the change: not SYNTHETIC's bar


class SyntheticFixtures(Base):
    """The live benchmark's other fixtures (roadmap 4.2): each well formed, its answers outside the traced folder, and
    its affected pages reachable by the consumer finder from the ticket's commit, never its decoys."""

    def build(self, fixture):
        key = json.loads((fixture / "expected-impact.json").read_text())
        return key, baseline.sandbox(self.t / fixture.name, key, fixture)

    def test_every_cited_file_exists_and_the_app_holds_no_answers(self):
        words = re.compile(r"expected-impact|answer key|planted|decoy", re.I)
        for fixture in [*SYNTHETIC, SETUP]:
            with self.subTest(fixture=fixture.name):
                key = json.loads((fixture / "expected-impact.json").read_text())
                places = [key["origin"], *key["locations"], *key.get("not_affected", [])]
                for f in [*key["origin"]["change_files"], *(f for x in places for f in x.get("files", []))]:
                    self.assertTrue((fixture / "app" / f).is_file(), f)
                before = fixture / "before"
                for f in (p for p in before.rglob("*") if p.is_file()) if before.is_dir() else []:
                    self.assertIn(str(f.relative_to(before)), key["origin"]["change_files"])
                app = [p for p in (fixture / "app").rglob("*") if p.is_file()]
                self.assertEqual([p for p in app if words.search(p.read_text())], [])
                self.assertEqual(json.loads((fixture / "ticket.json").read_text())["key"], key["ticket"])

    def test_the_finder_reaches_each_affected_page_from_the_tickets_commit_and_no_decoy(self):
        for fixture in SYNTHETIC:
            with self.subTest(fixture=fixture.name):
                key, (src, *_rest) = self.build(fixture)
                code, out, err = cli("consumers", "--ticket", key["ticket"], "--repo", str(src))
                self.assertEqual((code, err), (0, ""))
                found = json.loads(out)
                routes = {r["route"] for r in found["routes"]}
                wanted = {key["origin"]["route"], *(x["route"] for x in key["locations"])}
                self.assertLessEqual(wanted, routes, (found["unresolved"], found.get("ticket"), found.get("seeds")))
                self.assertFalse(routes & {x["route"] for x in key.get("not_affected", [])} - wanted)
                self.assertNotIn("route-component", [u["kind"] for u in found["unresolved"]])

    def test_a_precondition_set_on_another_page_is_out_of_the_finders_reach_and_in_the_down_walks(self):
        """fixture-impact-setup: the commands dialog and the schedule pick a program the changed page sets up, with no
        import between them. The finder reaches the changed page alone and names the unread C# change; the downward
        walk from the dialog reaches the server rule that refuses a cleared program, with what it checks."""
        key, (src, *_rest) = self.build(SETUP)
        code, out, err = cli("consumers", "--ticket", key["ticket"], "--repo", str(src))
        self.assertEqual((code, err), (0, ""))
        found = json.loads(out)
        self.assertEqual({r["route"] for r in found["routes"]}, {key["origin"]["route"]})
        self.assertIn("change-not-read", [u["kind"] for u in found["unresolved"]])

        code, out, err = cli("consumers", "--down", "--route", "/devices/:id/commands", "--repo", str(src))
        self.assertEqual((code, err), (0, ""))
        backend = json.loads(out)["backend"]
        rules = {f["file"]: f.get("rules", []) for f in backend["files"]}
        self.assertIn("backend/Commands/RunProgramCommandValidator.cs", rules, backend)
        self.assertIn("CycleLength > 0", rules["backend/Commands/RunProgramCommandValidator.cs"])

        def related(route):
            code, out, err = cli("consumers", "--down", "--route", route, "--repo", str(src))
            self.assertEqual((code, err), (0, ""))
            return json.loads(out).get("related_pages", [])

        # from the changed page, the two pages no import joins to it: each shares the record its server code reads
        rows = related(key["origin"]["route"])
        self.assertEqual({r["route"] for r in rows}, {x["route"] for x in key["locations"]}, rows)
        self.assertEqual({r["shares"] for r in rows}, {"IProgramTableRepository"}, rows)
        # and from the dialog that picks a program, the page that sets it up; the log shares nothing
        rows = related("/devices/:id/commands")
        self.assertEqual({r["route"] for r in rows}, {"/devices/:id/programs", "/devices/:id/schedule"}, rows)
        programs = next(r for r in rows if r["route"] == "/devices/:id/programs")
        self.assertEqual(
            (programs["via"], programs["endpoint"], programs["read_by"]),
            (
                "backend/Programs/ProgramsController.cs",
                "PUT /api/devices/{deviceId}/programs/{number}",
                "backend/Commands/RunProgramCommandValidator.cs",
            ),
        )

    def test_a_defect_fix_commit_changes_the_buggy_line_and_the_stub_serves_its_comments(self):
        fixture = ROOT / "tests/fixture-impact-defect"
        key, (src, _project, _data, stub, *_rest) = self.build(fixture)
        diff = subprocess.run(["git", "show", "--unified=0", "HEAD"], cwd=src, capture_output=True, text=True).stdout
        self.assertIn("-export const MAX_SPEED = 100;", diff)
        self.assertIn("+export const MAX_SPEED = 130;", diff)
        said = subprocess.run([str(stub / "acli"), "jira", "workitem", "comment", "list", "--key", key["ticket"]],
                              capture_output=True, text=True, check=True).stdout  # fmt: skip
        self.assertIn("105", json.loads(said)["comments"][0]["body"])

    def test_the_memory_seed_writes_its_trace_facts_bug_state_and_question(self):
        fixture = ROOT / "tests/fixture-impact-memory"
        key, (src, _project, data, _stub, config, plugin) = self.build(fixture)
        env = {**{k: v for k, v in os.environ.items() if not k.startswith(("QA_SDET", "QA_MEM"))},
               "QA_SDET_CONFIG": str(config), "QA_SDET_DATA": str(data)}  # fmt: skip
        baseline.seed_memory(fixture / "seed.py", env, src, plugin, data, json.loads(config.read_text()))
        con = sqlite3.connect(data / "traffic-ui.db")
        q = lambda sql: con.execute(sql).fetchall()
        self.assertEqual(q("SELECT pinned, stale FROM facts ORDER BY pinned"), [(0, 0), (1, 0)])
        self.assertEqual(q("SELECT status FROM bugs"), [("FIXED",)])
        self.assertEqual(q("SELECT status FROM questions"), [("open",)])
        consumers = json.loads(q("SELECT consumers FROM trace_knowledge")[0][0])
        self.assertEqual([c["route"] for c in consumers], ["/detectors", "/detectors/detail", "/cameras"])
        con.close()


if __name__ == "__main__":
    unittest.main()
