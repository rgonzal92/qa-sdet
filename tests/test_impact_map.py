"""The impact map (qa_sdet.impact_map, GLOSSARY): one call on a plan, its cases (after a run) and its saved walk decides
each affected location's covering cases, its status and the plan's gaps. The plan lint, the dispatch gate, the brief,
REPORT.md and the Jira comment only read it; their own tests check how they say it."""

import json
import unittest
from unittest import mock

from support import PLAN1, Base, core

from qa_sdet import impact_map, run_folder


def warned(m):
    """The impact map's plan-lint sentences (ImpactMap.lint), as the plan hook and the report's validation say them."""
    return [i.text for i in m.lint]


def refused(m):
    """The dispatch gate's impact part: the sentences of the map's items that refuse."""
    return [i.text for i in m.lint if i.refuses]


CASES = [
    {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "impact_ids": ["IMP-1", "IMP-3"]},
    {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-2", "route": "/list", "impact_ids": ["IMP-2"]},
]


def plan(impact, cases=CASES, kind="plan", **more):
    return {**PLAN1, "kind": kind, "cases": cases, "impact_map": impact, **more}


def ran(*statuses):
    """CASES after a run, with these results in order."""
    return [{**c, "status": s} for c, s in zip(CASES, statuses, strict=True)]


def by_id(m):
    return {x.id: x for x in m.locations}


class Coverage(unittest.TestCase):
    """Only a case the plan has, on the location's route, covers it; an entry with no route takes a case on any."""

    IMPACT = [
        {"id": "IMP-1", "area": "Speed form", "route": "/form/", "covering_cases": ["TC-1"]},
        {"id": "IMP-2", "area": "Limit rule", "covering_cases": ["TC-2"]},  # no route: any case covers it
        {"id": "IMP-3", "area": "Zones", "route": "/zones", "covering_cases": ["TC-1"]},  # TC-1 runs on /form
        {"id": "IMP-4", "area": "Reports", "route": "/reports", "covering_cases": ["TC-9"]},  # no such case
        {"id": "IMP-5", "area": "Export", "covering_cases": [], "exclusion_reason": " needs  production data "},
        {"id": "IMP-6", "area": "Billing", "route": "/billing", "covering_cases": []},
    ]

    def test_before_a_run_each_location_is_covered_excluded_or_uncovered(self):
        m = impact_map.read(plan(self.IMPACT))
        self.assertFalse(m.ran)
        got = {x.id: (x.status, [c["id"] for c in x.cases], x.unknown, x.off_route) for x in m.locations}
        self.assertEqual(
            got,
            {
                "IMP-1": ("covered", ["TC-1"], [], []),
                "IMP-2": ("covered", ["TC-2"], [], []),
                "IMP-3": ("uncovered", [], [], ["TC-1"]),
                "IMP-4": ("uncovered", [], ["TC-9"], []),
                "IMP-5": ("excluded", [], [], []),
                "IMP-6": ("uncovered", [], [], []),
            },
        )
        self.assertEqual(by_id(m)["IMP-1"].route, "/form")
        self.assertEqual(by_id(m)["IMP-5"].excluded, "needs production data")
        self.assertEqual([x.id for x in m.uncovered], ["IMP-3", "IMP-4", "IMP-6"])

    def test_a_case_id_the_plan_lacks_covers_nothing_even_when_a_run_reports_it(self):  # behaviour change 1
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-9"]}]
        before = impact_map.read(plan(impact))
        self.assertEqual((before.locations[0].status, before.locations[0].unknown), ("uncovered", ["TC-9"]))
        extra = {"id": "TC-9", "route": "/form", "status": "PASS"}  # a case only the run file knows
        after = impact_map.read(plan(impact), [*ran("PASS", "PASS"), extra])
        self.assertEqual((after.locations[0].status, after.locations[0].cases), ("uncovered", []))

    def test_after_a_run_the_cases_on_its_route_decide_its_status(self):
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Limit rule", "covering_cases": ["TC-1", "TC-2"]},
            {"id": "IMP-3", "area": "Export", "covering_cases": [], "exclusion_reason": "needs production data"},
            {"id": "IMP-4", "area": "Reports", "route": "/reports", "covering_cases": []},
        ]
        for statuses, one, two in (
            (("PASS", "PASS"), "verified", "verified"),
            (("PASS", "FAIL"), "verified", "failed"),
            (("BLOCKED", "FAIL"), "blocked", "failed"),
            (("PASS", "BLOCKED"), "verified", "blocked"),
            (("PASS", "NOT_RUN"), "verified", "not verified"),
            (("QUESTION", "PASS"), "not verified", "not verified"),
        ):
            with self.subTest(statuses):
                m = impact_map.read(plan(impact), ran(*statuses))
                self.assertTrue(m.ran)
                self.assertEqual(
                    [x.status for x in m.locations], [one, two, "excluded", "uncovered"]
                )  # failed beats blocked beats not verified

    def test_cases_win_over_a_reason_and_only_the_first_entry_of_an_id_counts(self):
        impact = [
            {
                "id": "IMP-1",
                "area": "Speed form",
                "route": "/form",
                "covering_cases": ["TC-1"],
                "exclusion_reason": "x",
            },
            {"id": "IMP-1", "area": "Again", "covering_cases": []},
            {"id": "imp-2", "area": "Bad id", "covering_cases": []},
            "odd",
        ]
        m = impact_map.read(plan(impact))
        self.assertEqual([(x.id, x.entry["area"], x.status) for x in m.locations], [("IMP-1", "Speed form", "covered")])

    def test_an_analysis_has_no_cases_yet_so_no_location_is_a_gap(self):
        impact = [{"id": "IMP-1", "area": "Reports", "route": "/reports", "covering_cases": []}]
        m = impact_map.read(plan(impact, cases=[], kind="analysis"))
        self.assertEqual(m.locations[0].status, "uncovered")
        self.assertEqual((m.uncovered, refused(m), warned(m)), ([], [], []))

    def test_no_plan_or_no_impact_map_is_an_empty_map(self):
        for p in ("odd", {}, PLAN1, {**PLAN1, "impact_map": "odd"}):
            with self.subTest(p):
                m = impact_map.read(p)
                self.assertEqual((m.locations, m.uncovered, m.ruled_out, m.discovery_gaps), ([], [], [], []))


class PlanLint(unittest.TestCase):
    """The map's warnings: the plan lint's impact part (the plan hook says them as the plan is written, the report's
    validation repeats them in the handoff)."""

    def test_an_entry_whose_component_names_several_is_named(self):
        cases = [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/zones", "impact_ids": ["IMP-1", "IMP-2"]}]
        impact = [
            {
                "id": "IMP-1",
                "route": "/zones",
                "component": "Heading badge and Run dropdown",
                "covering_cases": ["TC-1"],
            },
            {"id": "IMP-2", "route": "/zones", "component": "Zone table", "covering_cases": ["TC-1"]},
        ]
        said = lambda: [w for w in warned(impact_map.read(plan(impact, cases))) if "component" in w]
        self.assertEqual(
            said(),
            [
                "IMP-1 (/zones) names several components (Heading badge and Run dropdown): give each one that shows the "
                "change its own entry; one case may cover them all"
            ],
        )
        for one in ("Form.tsx (sections 4-1, 7, 8)", "NumericField in sections 4-1 7 and 8", "Rows 3/4",
                    "Speed column, editable cell", "Page / Store.getTitles", "I/O status"):  # fmt: skip
            impact[0]["component"] = one  # one component: numbers, an aside after a comma, a slash
            self.assertEqual(said(), [], one)
        for joined in ("Badge & dropdown", "Badge + dropdown", "Badge+dropdown", "Badge (top) and dropdown"):
            impact[0]["component"] = joined
            self.assertEqual(len(said()), 1, joined)

    def test_a_covering_case_off_its_route_or_missing_is_named_and_the_location_is_uncovered(self):
        cases = [
            {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "impact_ids": ["IMP-1"]},
            {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-1", "route": "/zones/", "impact_ids": ["IMP-1"]},
            {"id": "TC-3", "ticket": "PROJ-1", "ac": "AC-1", "route": "", "impact_ids": ["IMP-2"]},
            {"id": "TC-4", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "impact_ids": ["IMP-3"]},
        ]
        impact = [
            {"id": "IMP-1", "area": "Zones", "route": "/zones", "covering_cases": ["TC-1", "TC-2", "TC-9"]},
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "covering_cases": ["TC-3"]},
            {"id": "IMP-3", "area": "Limit rule", "covering_cases": ["TC-4"]},  # no route: any case covers it
        ]
        self.assertEqual(
            warned(impact_map.read(plan(impact, cases))),
            [
                "IMP-1 names TC-9, which no case has",
                "IMP-1 (/zones) names TC-1, which runs on /form: a case covers an affected location on its route only",
                "IMP-2 (/reports) names TC-3, which has no route: a case covers an affected location on its route only",
                "IMP-2 (Reports, /reports) has no case on its route and no exclusion_reason",
            ],
        )  # IMP-1 is covered by TC-2, on its route

    def test_a_section_route_is_a_route_of_its_own(self):
        """#28, ADR 0015: a plan names the sections a ticket touches by their made-up routes; a case covers a section's
        location on that section only (item 2's is not item 3's, nor the host page's)."""
        item = "/workspace#/section/group-a/items/{}".format
        cases = [
            {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": item(2), "impact_ids": ["IMP-1"]},
            {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-1", "route": item(3), "impact_ids": ["IMP-2"]},
        ]
        impact = [
            {"id": "IMP-1", "area": "Item 2", "route": item(2) + "/", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "area": "Item 4", "route": item(4), "covering_cases": ["TC-2"]},
        ]
        with mock.patch.dict(core._SECTION_HOSTS, {"": frozenset({"/workspace"})}):  # the config's sectionHosts
            warnings = warned(impact_map.read(plan(impact, cases)))
        self.assertEqual(
            warnings,
            [
                f"IMP-2 ({item(4)}) names TC-2, which runs on {item(3)}: a case covers an affected location on its "
                "route only",
                f"IMP-2 (Item 4, {item(4)}) has no case on its route and no exclusion_reason",
            ],
        )

    def test_a_cases_impact_ids_and_an_entrys_covering_cases_must_agree_both_ways(self):
        cases = [
            {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "impact_ids": ["IMP-1", "IMP-2"]},
            {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-1"},  # no impact_ids at all
            {"id": "TC-3", "ticket": "PROJ-1", "ac": "AC-1", "impact_ids": ["IMP-7"]},
        ]
        impact = [
            {"id": "IMP-1", "area": "Form", "covering_cases": ["TC-1"]},  # both sides agree
            {"id": "IMP-2", "area": "List", "covering_cases": ["TC-2"]},
        ]
        self.assertEqual(
            warned(impact_map.read(plan(impact, cases))),
            [
                "IMP-2 names TC-2, but TC-2's impact_ids don't list IMP-2: the two must agree",
                "TC-1 names IMP-2, but IMP-2's covering_cases don't list TC-1: the two must agree",
                "TC-3 names IMP-7, which impact_map does not list",
            ],
        )

    def test_a_bad_or_repeated_id_and_an_impact_map_that_is_no_list_are_named(self):
        impact = [
            {"id": "IMP-1", "area": "Form", "covering_cases": [], "exclusion_reason": "x"},
            {"id": "IMP-1", "area": "Again", "covering_cases": [], "exclusion_reason": "x"},
            {"area": "No id"},
        ]
        self.assertEqual(
            warned(impact_map.read(plan(impact, []))),
            ["impact_map repeats id IMP-1", "impact_map entry 3 needs an id IMP-<n>"],
        )
        self.assertEqual(
            warned(impact_map.read(plan("odd", []))),
            ["`impact_map` must be a list of objects (references/planning.md)"],
        )

    def test_an_old_plan_with_no_impact_map_or_routes_says_nothing(self):
        self.assertEqual(warned(impact_map.read(PLAN1)), [])
        cases = [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "impact_ids": ["IMP-1"]}]
        impact = [{"id": "IMP-1", "area": "Form", "covering_cases": ["TC-1"]}]
        self.assertEqual(warned(impact_map.read(plan(impact, cases))), [])

    def test_an_uncovered_entry_reads_the_same_in_the_lint_and_the_gate(self):  # behaviour change 3
        impact = [
            {"id": "IMP-1", "area": "Billing", "route": "/billing", "covering_cases": []},
            {"id": "IMP-2", "area": "Zones", "route": "/zones", "covering_cases": ["TC-1"]},  # off its route
        ]
        m = impact_map.read(plan(impact))
        want = [
            "IMP-1 (Billing, /billing) has no case on its route and no exclusion_reason",
            "IMP-2 (Zones, /zones) has no case on its route and no exclusion_reason",
        ]
        self.assertEqual(refused(m), want)
        self.assertLessEqual(set(want), set(warned(m)))  # the lint says each as the gate does


class SavedWalk(Base):
    """The consumer finder's saved walk (.data/consumers.json, ADR 0014): its state, and each route it reached that is
    neither an affected location's route, an AC's route (the ticket's own page) nor ruled out with a reason."""

    WALK = {
        "routes": [
            {"route": "/billing", "component": "BillingPage", "file": "src/routes.jsx", "chain": []},
            {"route": "/form", "component": "FormPage", "file": "src/routes.jsx", "chain": []},
            {"route": "/reports", "component": "ReportsPage", "file": "src/routes.jsx", "chain": []},
            {"route": "/reports", "component": "ReportsTab", "file": "src/admin.jsx", "chain": []},
            {"route": "/zones/", "component": "ZoneList", "file": "src/routes.jsx", "chain": []},
        ],
        "unresolved": [{"file": "src/x.js", "kind": "import", "text": "import(name) in x.js"}],
    }

    def plan(self, **more):
        tickets = [{**PLAN1["tickets"][0], "acs": [{"id": "AC-1", "text": "Saves 0-130", "route": "/form"}]}]
        cases = [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/zones", "impact_ids": ["IMP-1"]}]
        impact = [{"id": "IMP-1", "area": "Zone list", "route": "/zones", "covering_cases": ["TC-1"]}]
        return {**PLAN1, "kind": "plan", "tickets": tickets, "cases": cases, "impact_map": impact, **more}

    def folder(self, walk=None):
        d = self.rundir("PROJ-1-speed")
        if walk is not None:
            run_folder.consumers(d).write_text(walk if isinstance(walk, str) else json.dumps(walk))
        return d

    @staticmethod
    def unaccounted(route, component):
        return (
            f"the consumer finder reached {route} ({component}), which is neither an affected location nor in "
            "source_analysis.ruled_out: make it an affected location, or rule it out with a reason"
        )

    def test_its_state_is_saved_missing_or_unreadable(self):
        self.assertEqual(impact_map.read(self.plan()).walk, "missing")  # no run folder
        self.assertEqual(impact_map.read(self.plan(), None, self.folder()).walk, "missing")
        self.assertEqual(impact_map.read(self.plan(), None, self.folder(self.WALK)).walk, "saved")
        self.assertEqual(impact_map.read(self.plan(), None, self.folder({})).walk, "saved")  # nothing reached
        for odd in ("{oops", "[]", {"routes": "odd"}, {"routes": [], "unresolved": 3}):
            with self.subTest(odd):
                self.assertEqual(impact_map.read(self.plan(), None, self.folder(odd)).walk, "unreadable")

    def test_a_route_neither_affected_nor_ruled_out_is_named_once_in_the_lint_and_the_gate(self):  # change 3
        d = self.folder(self.WALK)
        ruled = [{"route": "/billing/", "reason": "shares only the Button primitive"}]
        m = impact_map.read(self.plan(source_analysis={"summary": "x", "ruled_out": ruled}), None, d)
        self.assertEqual([r["route"] for r in m.unaccounted], ["/reports"])
        self.assertEqual(warned(m), [self.unaccounted("/reports", "ReportsPage")])
        self.assertEqual(refused(m), warned(m))
        self.assertEqual(m.ruled_out, [{"route": "/billing", "reason": "shares only the Button primitive"}])
        analysis = self.plan(kind="analysis", cases=[], source_analysis={"ruled_out": ruled})
        analysis["impact_map"][0]["covering_cases"] = []
        m = impact_map.read(analysis, None, d)
        self.assertEqual((warned(m), refused(m)), ([self.unaccounted("/reports", "ReportsPage")], []))

    def test_ruling_out_every_other_route_quiets_it(self):
        ruled = [
            {"route": "/billing", "reason": "shares only the Button primitive"},
            {"route": "/reports", "reason": "imports the layout wrapper, not the label"},
        ]
        m = impact_map.read(self.plan(source_analysis={"ruled_out": ruled}), None, self.folder(self.WALK))
        self.assertEqual((m.unaccounted, warned(m), refused(m)), ([], [], []))

    def test_a_route_is_accounted_for_by_a_shell_route_it_is_shown_at(self):  # #59, behaviour change 1
        walk = {
            "routes": [
                {"route": "/m/zones", "component": "Zones", "shown_at": ["/traffic/zones/", "/ops/zones"]},
                {"route": "/m/stats", "component": "Stats"},
            ]
        }
        d = self.folder(walk)
        ac = [{"id": "AC-1", "text": "Saves 0-130", "route": "/traffic/zones"}]
        location = [{"id": "IMP-1", "area": "Zone list", "route": "/ops/zones", "covering_cases": []}]
        ruled = {"ruled_out": [{"route": "/traffic/zones", "reason": "shows the total only"}]}
        stats = {"route": "/m/stats", "reason": "shows the count of zones only"}
        for what, more in (
            ("an AC", {"tickets": [{**PLAN1["tickets"][0], "acs": ac}]}),
            ("a location", {"impact_map": location, "cases": []}),
            ("a ruled-out line", {"source_analysis": ruled}),
        ):
            with self.subTest(what):
                plan = self.plan(**more)
                sa = plan.setdefault("source_analysis", {})
                sa["ruled_out"] = [*sa.get("ruled_out", []), stats]
                m = impact_map.read(plan, None, d)
                self.assertEqual(m.unaccounted, [])
        m = impact_map.read(self.plan(source_analysis={"ruled_out": [stats]}), None, d)
        self.assertEqual(refused(m), [self.unaccounted("/m/zones", "Zones")])  # its module route, said as before

    def test_a_ruled_out_entry_without_a_route_or_a_reason_rules_nothing_out(self):
        ruled = [
            {"route": "/billing", "reason": " "},
            "/reports",
            {"reason": "no route"},
            {"route": "/reports", "reason": "imports the  layout wrapper, not the label"},
        ]
        m = impact_map.read(self.plan(source_analysis={"ruled_out": ruled}), None, self.folder(self.WALK))
        self.assertEqual(m.ruled_out, [{"route": "/reports", "reason": "imports the layout wrapper, not the label"}])
        self.assertEqual(
            warned(m),
            [
                "source_analysis.ruled_out entry 1 needs a route and a reason",
                "source_analysis.ruled_out entry 2 needs a route and a reason",
                "source_analysis.ruled_out entry 3 needs a route and a reason",
                self.unaccounted("/billing", "BillingPage"),
            ],
        )
        m = impact_map.read(self.plan(source_analysis={"ruled_out": "/billing"}), None, self.folder(self.WALK))
        self.assertEqual(
            warned(m)[:1],
            [
                "`source_analysis.ruled_out` must be a list of objects with a route and a reason (references/planning.md)"
            ],
        )

    def test_an_explorations_own_target_pages_are_never_unaccounted(self):
        """Found by audit: two targets whose walks reach each other were each called a route the plan must place or
        rule out, though the exploration explores both."""
        walk = {"mode": "route", "route": "/maps", "routes": [{"route": "/zones", "component": "Zones"}, {"route": "/maps/"}],
                "unresolved": []}  # fmt: skip
        plan = {"kind": "explore", "tickets": [], "cases": [], "targets": ["/maps", "/zones"]}
        m = impact_map.read(plan, None, self.folder(walk))
        self.assertEqual(m.unaccounted, [])
        m = impact_map.read({**plan, "targets": ["/maps"]}, None, self.folder(walk))
        self.assertEqual([r["route"] for r in m.unaccounted], ["/zones"])

    def test_no_saved_walk_checks_no_route(self):
        for d in (None, self.folder()):
            with self.subTest(d):
                m = impact_map.read(self.plan(), None, d)
                self.assertEqual((m.unaccounted, warned(m), refused(m)), ([], [], []))

    def test_an_unreadable_walk_is_refused_until_the_finder_runs_again(self):  # behaviour change 2
        for odd in ("{oops", {"routes": "odd"}):
            with self.subTest(odd):
                m = impact_map.read(self.plan(), None, self.folder(odd))
                said = (
                    "the consumer finder's saved walk (.data/consumers.json) could not be read: run qa-mem consumers "
                    "again with --save <run folder>"
                )
                self.assertEqual((refused(m), warned(m)), ([said], [said]))
                self.assertIn(
                    "The automatic dependency search's result could not be read: nothing cross-checked the trace.",
                    m.discovery_gaps,
                )
        analysis = self.plan(kind="analysis", cases=[])
        self.assertEqual(refused(impact_map.read(analysis, None, self.folder("{oops"))), [])  # never gated


class DiscoveryGaps(Base):
    """Each open discovery gap, one plain line: the plan's own (GAP_SOURCES), the spots the saved walk could not follow
    (counted: their text is code), and a traced ticket plan with no saved walk."""

    GAPS = {
        "inaccessible_areas": ["the billing service (no repo)"],
        "uncertain_areas": "the cache's time to live",
        "memory_corrections": ["the code map put the zone list on /zones; it is on /list", "`zoneApi` is v2"],
    }

    def test_the_plans_gaps_as_written_and_those_in_code_terms_counted(self):
        m = impact_map.read({**PLAN1, "source_analysis": self.GAPS})
        self.assertEqual(
            m.discovery_gaps,
            [
                "Not traced: the billing service (no repo).",
                "Uncertain: the cache's time to live.",
                "Memory corrected: the code map put the zone list on /zones; it is on /list.",
                "1 more place the dependency trace could not confirm, described in code terms only.",
            ],
        )

    def test_a_new_gap_source_is_one_more_line(self):
        with mock.patch.dict(impact_map.GAP_SOURCES, {("finder", "unresolved"): "Not followed: {}"}):
            m = impact_map.read({**PLAN1, "finder": {"unresolved": ["the widget the page loads by name"]}})
        self.assertEqual(m.discovery_gaps, ["Not followed: the widget the page loads by name."])

    def test_the_walks_unresolved_spots_are_counted_and_a_missing_walk_said(self):
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "exclusion_reason": "the ticket's own page"}]
        traced = {**PLAN1, "impact_map": impact}
        d = self.rundir("PROJ-1-speed")
        m = impact_map.read(traced, None, d)
        self.assertTrue(m.unchecked)
        self.assertEqual(
            m.discovery_gaps, ["The automatic dependency search was not run: nothing cross-checked the trace."]
        )
        for p in (PLAN1, {**traced, "kind": "explore"}):  # not traced (--no-trace), or a bug hunt
            self.assertEqual((impact_map.read(p, None, d).unchecked, impact_map.read(p, None, d).discovery_gaps),
                             (False, []))  # fmt: skip
        self.assertFalse(impact_map.read(traced).unchecked)  # no run folder to look in
        walk = {"routes": [], "unresolved": [{"text": "import(a) in A.jsx"}, {"text": "import(b) in B.jsx"}, "odd"]}
        run_folder.consumers(d).write_text(json.dumps(walk))
        m = impact_map.read(traced, None, d)
        self.assertFalse(m.unchecked)
        self.assertEqual(m.discovery_gaps, ["2 places in the code the automatic dependency search could not follow."])


if __name__ == "__main__":
    unittest.main()
