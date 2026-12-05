"""The agency-label fixture (tests/fixture-impact): the app a planning baseline traces, its served pages and API, and
the hand-written list of affected locations a plan should find (the answer key, kept out of the traced folder)."""

import json
import re
import threading
import unittest
import urllib.error
import urllib.request

from support import ROOT, load_hook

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


if __name__ == "__main__":
    unittest.main()
