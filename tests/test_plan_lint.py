"""The plan lint and the dispatch gate (qa_sdet.plan_lint): what the plan hook says when plan.json is written, what
dispatch refuses, and that each refusal is a warning the lint gave first."""

import json
import unittest
from pathlib import Path
from unittest import mock

from support import PLAN, PLAN1, ROOT, Base, cli, core, git, git_repo

from qa_sdet import approvals, impact_map, md, plan_file, plan_lint, results, run_folder, saved_walk


def texts(items):
    """The sentences of plan-lint items (plan_file.LintItem), as their checks word them."""
    return [i.text for i in items]


def plain_words(plan):
    """plan_lint.plain_words_warnings on a plan and its impact map, as the plan hook calls it: its sentences."""
    return texts(plan_lint.plain_words_warnings(plan, impact_map.read(plan)))


class Gated(unittest.TestCase):
    """One rule decides which plans dispatch gates: a ticket run of a plan that has cases (not an analysis)."""

    def test_which_plans_are_gated(self):
        for plan, mode, want in (
            ({"kind": "plan"}, None, True),
            ({"kind": "ticket"}, None, True),
            (
                {"cases": [{"id": "TC-1"}]},
                None,
                True,
            ),  # no kind, cases: a plan, run as a ticket run, so the lint says so
            ({}, None, False),  # no kind, no cases: an analysis (plan_file.kind)
            ({"kind": "explore"}, None, False),
            ({"kind": "analysis"}, None, False),
            ({"kind": "explore"}, "ticket", True),  # a ticket run asked of an explore plan
            ({"kind": "plan"}, "explore", False),  # a bug hunt on a plan's page
        ):
            self.assertEqual(plan_lint.is_gated(plan, mode), want, (plan, mode))

    def test_an_analysis_run_as_a_ticket_run_is_refused_for_having_no_cases(self):
        with self.assertRaisesRegex(core.BadInput, "kind 'analysis'"):
            plan_lint.gate({"kind": "analysis"}, Path("."), "ticket")
        plan_lint.gate({"kind": "analysis"}, Path("."), "explore")


class ModeOf(Base):
    """The mode dispatch runs an exploration's page in when not told: explore for a target page, else spot-check."""

    def test_a_target_matches_its_page_written_as_a_url_or_a_route(self):
        """Found in review of the targets change: a target written as a full URL read as /app/zones, a dispatch of
        /zones as /zones, so the target ran as a spot-check and was refused for having no case."""
        self.config(qaBaseUrl="https://qa.example.com/app")
        for target, asked in (
            ("https://qa.example.com/app/zones", "/zones"),
            ("/zones", "https://qa.example.com/app/zones?tab=1"),
            ("/zones", "zones"),
            ("/#/zones", "https://qa.example.com/app/#/zones"),
            ("/incidents/:id", "/incidents/4521"),
        ):
            with self.subTest(target=target, asked=asked):
                self.assertEqual(plan_lint.mode_of({"kind": "explore", "targets": [target]}, [asked]), "explore")
        for target in ("https://admin.example.com/zones", "https://qa.example.com/other/zones"):  # found by audit
            with self.subTest(target=target):  # a URL outside qaBaseUrl matches itself
                self.assertEqual(plan_lint.mode_of({"kind": "explore", "targets": [target]}, [target]), "explore")
        for (
            target,
            asked,
        ) in (  # found by audit: a query-routed app's pages share a path; a target's query names its page
            ("/index.php?page=zones", "/index.php?page=zones"),
            ("/index.php?page=zones", "https://qa.example.com/app/index.php?page=zones"),
            ("/index.php", "/index.php?page=maps"),  # a target with no query: any page on its path
        ):
            with self.subTest(target=target, asked=asked):
                self.assertEqual(plan_lint.mode_of({"kind": "explore", "targets": [target]}, [asked]), "explore")
        for target, asked in (
            ("/zones", "/maps"),
            ("https://other.example.com/zones", "/zones"),
            ("/index.php?page=zones", "/index.php?page=maps"),
            ("/index.php?page=zones", "/index.php"),
        ):
            with self.subTest(target=target, asked=asked):
                self.assertEqual(plan_lint.mode_of({"kind": "explore", "targets": [target]}, [asked]), "spot-check")


class ExploreTargets(Base):
    """Found by audit: dispatch's spot-check default rests on the plan's `targets`; a plan rewritten without them, or
    with ones it can't read, explored every secondary page and the lint said nothing."""

    def setUp(self):
        super().setUp()
        self.run_dir = self.rundir("2026-12-07-explore-2pages")

    def test_an_explore_plan_with_cases_and_no_readable_targets_is_named(self):
        case = {"id": "TC-1", "route": "/b", "steps": ["Open"], "expected": "x", "priority": "P1"}
        base = {"kind": "explore", "tickets": [], "cases": [case], "approvals": {"reviewed": True, "items": []}}
        for targets in (None, [], "/a", [{"route": "/a"}]):
            plan = base if targets is None else {**base, "targets": targets}
            with self.subTest(targets=targets):
                said = [w for w in plan_lint.write_warnings(plan, self.run_dir) if "`targets`" in w]
                self.assertEqual(len(said), 1, said)
        quiet = [w for w in plan_lint.write_warnings({**base, "targets": ["/a"]}, self.run_dir) if "`targets`" in w]
        self.assertEqual(quiet, [])

    def test_an_item_naming_no_case_or_route_is_named_on_a_plan_of_several_targets(self):
        item = {"id": "APR-1", "kind": "data_change", "summary": "x", "target": "y", "cases": [], "routes": [],
                "parameters": {}, "status": "approved"}  # fmt: skip
        plan = {"kind": "explore", "tickets": [], "cases": [], "targets": ["/a", "/b"],
                "approvals": {"reviewed": True, "items": [item]}}  # fmt: skip
        (said,) = plan_lint.approval_warnings(plan)
        self.assertEqual((said.source, said.refuses, said.cases), ("approval", False, ()))
        self.assertTrue(said.text.startswith("APR-1 names no case or route"), said.text)


class GateAndLintAgree(Base):
    """Every refusal of the dispatch gate is a warning the plan lint gave when plan.json was written: a planner who
    fixes what the lint says is never refused at dispatch."""

    def setUp(self):
        super().setUp()
        self.plan = json.loads(json.dumps(PLAN))
        self.run_dir = self.rundir("2026-11-25-PROJ-1+PROJ-2", plan=self.plan)

    def plans(self):
        cases = self.plan["cases"]
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": []},
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "covering_cases": ["TC-9"]},
        ]
        walk = {"routes": [{"route": "/billing", "component": "BillingPage"}]}
        yield "an AC with no case", {**self.plan, "cases": [c for c in cases if c["id"] != "TC-2"]}, None
        yield "uncovered locations", {**self.plan, "impact_map": impact}, None
        yield "an unaccounted route", {**self.plan, "impact_map": impact[:1]}, walk
        yield "an unreadable walk", self.plan, '{"routes": ['
        yield "no kind", {k: v for k, v in self.plan.items() if k != "kind"} | {"cases": cases[1:]}, None
        apr = {"id": "APR-1", "kind": "data_change", "summary": "Save speed 130", "target": "form record qa-sdet-1",
               "cases": ["TC-1"], "parameters": {"cleanup": "set it back"}, "status": "approved"}  # fmt: skip
        yield "no approvals", {k: v for k, v in self.plan.items() if k != "approvals"}, None
        yield (
            "an approved item with no target",
            {**self.plan, "approvals": {"reviewed": True, "items": [apr | {"target": ""}]}},
            None,
        )
        yield "a blank parameter", {**self.plan, "approvals": {"reviewed": True, "items": [apr | {"parameters": {"cleanup": "TBD"}}]}}, None  # fmt: skip
        yield (
            "an approved placeholder target",
            {**self.plan, "approvals": {"reviewed": True, "items": [apr | {"target": "TBD"}]}},
            None,
        )

    def test_each_refusal_is_a_warning_at_write(self):
        for what, plan, walk in self.plans():
            with self.subTest(what):
                consumers = run_folder.consumers(self.run_dir)
                consumers.unlink(missing_ok=True)
                if walk is not None:
                    consumers.write_text(walk if isinstance(walk, str) else json.dumps(walk))
                refused = plan_lint.refusals(plan, self.run_dir)
                self.assertTrue(refused, what)
                self.assertTrue(all(r.refuses for r in refused), refused)
                lint = {i.text for i in plan_lint.read(plan, self.run_dir) if i.refuses}
                self.assertLessEqual({r.text for r in refused}, lint, what)
                with self.assertRaisesRegex(core.BadInput, "is not reconciled"):
                    plan_lint.gate(plan, self.run_dir, "ticket")

    def test_a_reconciled_plan_is_neither_refused_nor_warned_of_a_gap(self):
        self.assertEqual(plan_lint.refusals(self.plan, self.run_dir), [])
        plan_lint.gate(self.plan, self.run_dir, "ticket")
        self.assertFalse([i for i in plan_lint.read(self.plan, self.run_dir) if i.refuses])

    def test_the_one_exception_is_a_plans_approval_review_which_only_the_run_makes(self):
        """Pending and unreviewed approvals wait for Stage 3 (`qa-mem plan-lint` and the dispatch gate) rather than
        emitting PostToolUse write nudges — on `plan`, `ticket` (reset_run_approvals resets them between runs) and
        `explore` alike — while malformed blocks and approved placeholder targets are still warned at write."""
        item = {"id": "APR-1", "kind": "data_change", "summary": "Save speed 130", "target": "form record qa-sdet-1",
                "cases": ["TC-1"], "parameters": {"cleanup": "set it back"}, "status": "pending"}  # fmt: skip
        for kind in ("plan", "ticket"):
            with self.subTest(kind=kind):
                plan = {**self.plan, "kind": kind, "approvals": {"reviewed": False, "items": [item]}}
                said = plan_lint.read(plan, self.run_dir)
                self.assertFalse([i for i in said if i.source in plan_lint.APPROVAL_LINT], texts(said))
                refused = plan_lint.refusals(plan, self.run_dir)
                self.assertEqual([r.source for r in refused], ["approval"] * 2)  # unreviewed, and APR-1 pending
                self.assertEqual(plan_lint.audit_summary(plan, self.run_dir)["gate_refusals"], texts(refused))
                with self.assertRaisesRegex(core.BadInput, "APR-1"):
                    plan_lint.gate(plan, self.run_dir, "ticket")


class Items(Base):
    """#163: a plan-lint result is a record (plan_file.LintItem): its sentence, whether the dispatch gate refuses on it,
    what of the plan it is about and its cases. Each consumer selects by field, never by the sentence's words; the plan
    hook alone words a refusal's `dispatch refuses` clause, from the item's own field."""

    def setUp(self):
        super().setUp()
        self.plan = json.loads(json.dumps(PLAN))
        self.run_dir = self.rundir("2026-11-25-PROJ-1+PROJ-2", plan=self.plan)

    def test_each_item_names_its_source_and_the_plan_hook_says_each_from_its_fields(self):
        plan = {**self.plan, "cases": [c for c in self.plan["cases"] if c["id"] != "TC-2"], "kind": "plan"}
        plan["cases"][0] = {**plan["cases"][0], "priority": ""}
        items = plan_lint.read(plan, self.run_dir)
        self.assertTrue(items)
        self.assertTrue(all(isinstance(i, plan_file.LintItem) and i.source in plan_file.LINT_SOURCES for i in items))
        self.assertEqual(plan_lint.write_warnings(plan, self.run_dir), [plan_lint.sentence(i) for i in items])
        (ac,) = [i for i in items if i.source == "ac" and i.refuses]  # TC-2 covered PROJ-1's AC-2 alone
        self.assertEqual((ac.cases, ac.refused), ((), "the plan until it has one"))
        self.assertEqual(plan_lint.sentence(ac), f"{ac.text}: dispatch refuses the plan until it has one.")
        tc1 = [i for i in items if "TC-1" in i.cases]
        self.assertIn("quality", {i.source for i in tc1})  # its missing priority
        self.assertFalse([i for i in tc1 if i.refuses])

    def test_the_gates_refusals_are_items_that_refuse_and_each_is_one_the_lint_gave(self):
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": []}]
        q = {"id": "Q1", "text": "Q1: which limit?", "status": "open"}
        cases = [{**c, "expected": "See Q1"} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        plan = {**self.plan, "impact_map": impact, "questions": [q], "cases": cases}
        refused = plan_lint.refusals(plan, self.run_dir)
        self.assertEqual({i.source for i in refused}, {"impact", "question"})
        self.assertTrue(all(i.refuses for i in refused))
        (asked,) = [i for i in refused if i.source == "question"]
        self.assertEqual(asked.cases, ("TC-1",))
        lint = [i for i in plan_lint.read(plan, self.run_dir) if i.refuses]
        self.assertEqual([i.text for i in refused], [i.text for i in lint])
        self.assertEqual([i.refused for i in lint], ["", ""])  # the plan hook says these as plain warnings

    def test_the_plan_lint_leaves_out_the_decisions_the_run_asks_for(self):
        """ADR 0013 (amended 2026-12-07): `reviewed: false` and a pending item are planning's normal state; the gate
        refuses on them, the plan hook never says them. Decided where the refusal is worded (approvals), by its
        condition."""
        item = {"id": "APR-1", "kind": "data_change", "summary": "Save speed 130", "target": "", "cases": ["TC-1"],
                "parameters": {}, "status": "pending"}  # fmt: skip
        plan = {**self.plan, "approvals": {"reviewed": False, "items": [item, {**item, "id": "APR-2",
                                                                               "status": "approved"}]}}  # fmt: skip
        gate = approvals.for_cases(plan, None).refusals
        self.assertEqual(
            [(i.source, i.refuses, i.cases) for i in gate],
            [("approval", True, ()), ("approval", True, ("TC-1",)), ("approval", True, ("TC-1",))],
        )
        (standing,) = approvals.standing_refusals(plan)
        self.assertEqual(standing.text, gate[2].text)  # APR-2, approved with no target
        written = [i for i in plan_lint.read(plan, self.run_dir) if i.refuses]
        self.assertEqual([(i.text, i.refused) for i in written], [
            (standing.text, "the plan until the run records the user's decision (qa-plan never sets it)")])  # fmt: skip

    def test_the_impact_maps_items_mark_its_refusals(self):
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-9"]}]
        m = impact_map.read({**self.plan, "impact_map": impact})
        self.assertEqual(
            [(i.source, i.refuses, i.cases) for i in m.lint], [("impact", False, ("TC-9",)), ("impact", True, ())]
        )
        analysis = impact_map.read({**self.plan, "kind": "analysis", "impact_map": impact})
        self.assertFalse([i for i in analysis.lint if i.refuses])  # an analysis is never gated


class Approvals(Base):
    """ADR 0013's fourth refusal and the plan lint's approval warnings (structured run approvals, ADR 0007)."""

    def setUp(self):
        super().setUp()
        self.plan = json.loads(json.dumps(PLAN))
        self.run_dir = self.rundir("2026-11-25-PROJ-1+PROJ-2", plan=self.plan)

    def item(self, **kw):
        return {"id": "APR-1", "kind": "data_change", "summary": "Save speed 130", "target": "form record qa-sdet-1",
                "cases": ["TC-1"], "parameters": {"cleanup": "set it back"}, "status": "approved"} | kw  # fmt: skip

    def with_items(self, *items, reviewed=True, kind="ticket"):
        return {**self.plan, "kind": kind, "approvals": {"reviewed": reviewed, "items": list(items)}}

    def approval_warnings(self, plan):
        """The approval lint's items, after checking the plan hook says each as a sentence."""
        said = plan_lint.approval_warnings(plan)
        written = plan_lint.write_warnings(plan, self.run_dir)
        self.assertTrue(all(plan_lint.sentence(i) in written for i in said), (texts(said), written))
        self.assertEqual({i.source for i in said} - set(plan_lint.APPROVAL_LINT), set())
        return said

    def test_planning_never_pre_approves(self):
        for plan in (
            self.with_items(self.item(status="pending"), reviewed=True, kind="plan"),
            self.with_items(self.item(), reviewed=False, kind="plan"),
        ):
            said = texts(self.approval_warnings(plan))
            self.assertTrue(any("planning never approves" in w for w in said), said)

    def test_a_plan_without_approvals_is_told_to_record_them(self):
        plan = {k: v for k, v in self.plan.items() if k != "approvals"} | {"kind": "plan"}
        self.assertTrue(any(w.startswith("`approvals` is missing") for w in texts(self.approval_warnings(plan))))

    def test_an_explore_run_is_gated_on_its_approvals_alone(self):
        """ADR 0007/0013 (2026-12-06): explore and spot-check runs are gated on run approvals when the plan has them,
        never on ACs or the saved walk; an item scoped to another route or case refuses nothing here."""
        for mode in ("explore", "spot-check"):
            with self.assertRaisesRegex(core.BadInput, "reviewed"):
                plan_lint.gate(self.with_items(reviewed=False, kind="explore"), self.run_dir, mode, [], ["/a"])
        elsewhere = [self.item(status="pending", cases=[], routes=["/b"]), self.item(id="APR-2", status="pending")]
        plan_lint.gate(self.with_items(*elsewhere, kind="explore"), self.run_dir, "explore", [], ["/a"])
        with self.assertRaisesRegex(core.BadInput, "APR-1"):
            plan_lint.gate(self.with_items(*elsewhere, kind="explore"), self.run_dir, "explore", [], ["/b"])
        no_block = {k: v for k, v in self.plan.items() if k != "approvals"} | {"kind": "explore"}
        plan_lint.gate(no_block, self.run_dir, "explore", [], ["/a"])  # an explore plan before the review: ungated
        # #108: a ticket plan without approvals is refused even under --mode explore or --mode spot-check
        ticket_no_approvals = {k: v for k, v in self.plan.items() if k != "approvals"} | {
            "kind": "ticket",
            "may_change": ["Delete zone 12"],
        }
        for mode in ("explore", "spot-check"):
            with self.assertRaisesRegex(core.BadInput, "`approvals` is missing"):
                plan_lint.gate(ticket_no_approvals, self.run_dir, mode, ["TC-1"], ["/a"])

    def test_an_approval_scoped_to_a_route_reaches_that_route_only(self):

        plan = self.with_items(self.item(cases=[], routes=["/a/"]), self.item(id="APR-2", cases=[], summary="Any"))
        self.assertIn("Save speed 130", " ".join(approvals.for_cases(plan, [], ["/a"]).may_change))
        self.assertEqual(
            [x.split(" (")[0] for x in approvals.for_cases(plan, [], ["/b"]).may_change], ["Any"]
        )  # no cases and no routes: every brief
        self.assertEqual(len(approvals.for_cases(plan, None).may_change), 2)  # the whole plan

    def test_an_explore_plans_approvals_are_linted(self):
        cases = [
            {"id": "TC-1", "route": "/a", "steps": ["Open /a", "Save the name qa-sdet-1"], "expected": "x",
             "priority": "P1"},
            {"id": "TC-2", "route": "/b"},
        ]  # fmt: skip
        plan = self.with_items(self.item(cases=[], status="pending"), reviewed=False, kind="explore")
        plan |= {"cases": cases}
        items = self.approval_warnings(plan)
        said = texts(items)
        for want in ("APR-1 names no case or route", "TC-1's steps change data"):
            self.assertTrue(any(want in w for w in said), (want, said))
        self.assertFalse([i for i in items if i.refuses], said)  # unreviewed and pending: the run asks
        with self.assertRaisesRegex(core.BadInput, "reviewed"):
            plan_lint.gate(plan, self.run_dir, "explore", [], ["/a"])
        written = plan_lint.write_warnings(plan, self.run_dir)
        self.assertTrue(any(w.startswith("TC-2 has no steps, expected, priority") for w in written), written)
        self.assertFalse([w for w in written if "names no AC" in w], written)

    def test_an_explore_plans_may_change_line_is_named(self):
        """Found by the architecture review (v0.84.0): a `may_change` line names no page, so in an exploration of
        several pages one page's approved change printed as MAY CHANGE on every brief and hid an unapproved write on
        the others. Route scoping (ADR 0007) covers `approvals` items only: the lint sends the line there."""
        explore = {"kind": "explore", "tickets": [], "cases": [], "may_change": ["Create zone qa-sdet-zone-1"]}
        said = [w for w in plan_lint.write_warnings(explore, self.run_dir) if "`may_change`" in w]
        self.assertEqual(len(said), 1, said)
        self.assertIn("every page's brief", said[0])
        self.assertIn("`routes`", said[0])
        for quiet in ({**explore, "may_change": []}, {**self.plan, "may_change": ["Create zone qa-sdet-zone-1"]}):
            written = plan_lint.write_warnings(quiet, self.run_dir)  # none to scope; a ticket's is its own run's
            self.assertFalse([w for w in written if "every page's brief" in w], written)

    def test_what_planning_misses_is_named(self):
        cases = [
            {**self.plan["cases"][0], "steps": ["Open form", "Click Delete on qa-sdet-zone-1"]},  # no item names it
            {
                **self.plan["cases"][1],
                "prerequisites": "Zone qa-sdet-zone-2 exists",
                "steps": ["Create zone qa-sdet-zone-2", "Type 131"],
            },
            *self.plan["cases"][2:],
        ]
        items = [
            self.item(id="APR-1", status="pending", cases=["TC-2", "TC-9"], target=""),
            self.item(id="APR-2", status="pending", kind="write", cases=[]),
        ]
        plan = self.with_items(*items, reviewed=False, kind="plan") | {"cases": cases}
        said = texts(self.approval_warnings(plan))
        for want in (
            "TC-1's steps change data",
            "TC-2 lists qa-sdet-zone-2 under `prerequisites` and creates it",
            "APR-1 names TC-9, which no case has",
            "APR-1 has no `target`",
            "APR-2: `kind` must be one of",
            "APR-2 names no case",
        ):
            self.assertTrue(any(want in w for w in said), (want, said))

    def test_a_case_whose_write_an_item_names_is_not_warned(self):
        cases = [
            {**self.plan["cases"][0], "steps": ["Open form", "Click Delete on qa-sdet-zone-1"]},
            *self.plan["cases"][1:],
        ]
        plan = self.with_items(self.item(status="pending"), reviewed=False, kind="plan") | {"cases": cases}
        self.assertFalse([i for i in self.approval_warnings(plan) if i.cases == ("TC-1",)])


RULES = """# QA rules
- Use the shortest schedule window possible.
- Never export data.
- Deactivating a receiver, sending an email or SMS, a sync or a live command requires explicit approval.
- Only the dedicated QA receiver may be used.
"""


class ApprovalScope(Base):
    """The patterns that passed the plan lint and the dispatch gate and then ended BLOCKED in the explorer (2026-12-07):
    each is named, and what only looks like one stays silent."""

    def setUp(self):
        super().setUp()
        self.run_dir = self.rundir("2026-12-07-PROJ-1")

    @staticmethod
    def plan(*cases, items=(), test_data=None):
        ticket = {"key": "PROJ-1", "summary": "x", "acs": [{"id": "AC-1", "text": "x"}]}
        if test_data:
            ticket["plan"] = {"test_data": test_data}
        base = {"ticket": "PROJ-1", "ac": "AC-1", "title": "t", "route": "/a", "priority": "P1", "expected": "x"}
        return {
            "kind": "ticket",
            "approvals": {"reviewed": True, "items": list(items)},
            "tickets": [ticket],
            "cases": [{"id": f"TC-{n}", **base, **c} for n, c in enumerate(cases, 1)],
        }

    @staticmethod
    def item(**kw):
        return {"id": "APR-1", "kind": "data_change", "summary": "x", "target": "zone qa-sdet-zone-1", "cases": ["TC-1"],
                "parameters": {}, "status": "approved"} | kw  # fmt: skip

    def warned(self, plan, rules=None):
        f = self.proj / "qa-rules.md"
        f.unlink(missing_ok=True)
        if rules is not None:
            f.write_text(rules)
        return plan_lint.approval_warnings(plan, self.run_dir)

    def said(self, *steps, rules=None, **plan):
        """The sentences of self.steps(...)'s items."""
        return texts(self.steps(*steps, rules=rules, **plan))

    def steps(self, *steps, rules=None, **plan):
        return self.warned(self.plan({"steps": list(steps)}, **plan), rules)

    def test_what_only_opens_reads_or_cancels_is_no_change(self):
        for step in (
            "Toggle quick filter",
            "Toggle dark mode",
            "Verify Save button is disabled",
            "Confirm Delete is not shown",
            "Observe Export button stays hidden",
            "Check the sync status reads OK",
        ):
            with self.subTest(step):
                self.assertEqual(self.steps(step), [])
        for prereq in ("Role: editor", "Feature flag enabled", "Record exists", "Setup: zone qa-sdet-zone-1 exists"):
            with self.subTest(prereq):
                self.assertEqual(self.warned(self.plan({"steps": ["Open the list"], "prerequisites": prereq})), [])
        # a create/edit form opened and left without saving is free like a read (the user's call, 2026-12-08: it was a
        # third of the approval options asked), unless a qa-rules.md line gates or bans opening one
        forms = (
            "Open 'Create Notification Schedule' modal",
            "Click 'Create Schedule' button to open dialog",
            "Open edit form, enter values, click Cancel",
        )
        for step in forms:
            with self.subTest(open_form=step):
                self.assertEqual(self.steps(step), [])
                self.assertEqual(self.steps(step, rules=RULES), [])  # rules that say nothing of forms
                (gated,) = self.steps(step, rules="- Opening edit mode or a create dialog requires approval.")
                self.assertEqual((gated.source, gated.cases), ("rule", ("TC-1",)))
                self.assertIn("(qa-rules.md line 1) allows only with approval (open a create or edit form)", gated.text)
                named = self.steps(step, rules="- Opening an edit form needs approval.", items=[self.item()])
                self.assertEqual(named, [])
                (banned,) = self.steps(step, rules="- Never enter edit mode or open a create form on a shared record.")
                self.assertEqual(banned.source, "rule")
                self.assertIn("bans (open a create or edit form): no approval allows it", banned.text)
        # opened and saved is a change as before; picking another record only to open its form is no acting on it
        self.assertIn("steps change data (", " ".join(self.said("Open the edit form", "Type 5", "Click Save")))
        # a form no step leaves or saves: the lint says how to make it free, and asks for no approval of it
        for steps in (["Click 'Edit' button", "Type 5"], ["Open the edit form", "Verify Speed limit is disabled"]):
            with self.subTest(unclosed=steps):
                (said,) = self.steps(*steps)
                self.assertEqual((said.source, said.refuses, said.cases), ("approval", False, ("TC-1",)))
                self.assertIn("opens a create or edit form (edit) that no step leaves", said.text)
                self.assertIn("cancels or closes it without saving, which needs no approval", said.text)
                for leave in (
                    "Click Cancel",
                    "Close the dialog",
                    "Press Escape",
                    "Leave edit mode",
                    "Dismiss the modal",
                ):
                    self.assertEqual(self.steps(*steps, leave), [], leave)
        # a step that only sounds like leaving a form is none: the edit stays a change
        for stay in ("Exit maintenance mode", "Close the incident", "Cancel the schedule"):
            with self.subTest(stay=stay):
                self.assertIn("steps change data (edit)", " ".join(self.said("Edit the device config", stay)))
        self.assertEqual(
            self.steps("Select an existing receiver", "Open its edit form", "Click Cancel", rules=RULES), []
        )

    def test_each_change_is_named_until_an_approval_names_its_case(self):
        for step, cue in (
            ("Deactivate receiver qa-sdet-r1", "deactivate"),
            ("Disable the rule", "disable"),
            ("Set Enabled to off", "set enabled to off"),
            ("Export CSV", "export"),
            ("Send email to the dispatcher", "send email"),
            ("Send SMS", "send sms"),
            ("Sync the device", "sync"),
            ("Trigger the alarm", "trigger"),
            ("Clear alarm A1", "clear alarm"),
            ("Assign the incident to a unit", "assign"),
            ("Add schedule and save", "add schedule and save"),
            ("Issue live command", "issue live command"),
            ("Open 'Create Schedule' modal and click Save", "save"),
            ("Verify the list, then delete row 2", "delete"),
        ):
            with self.subTest(step):
                said = self.said(step)
                self.assertIn(f"TC-1's steps change data ({cue})", " ".join(said))
                self.assertEqual(self.steps(step, items=[self.item()]), [])
        prereq = {"steps": ["Open the list"], "prerequisites": "Role: editor; Setup: create record qa-sdet-1"}
        said = texts(self.warned(self.plan(prereq)))
        self.assertTrue(any(w.startswith("TC-1's prerequisites change data (setup: create)") for w in said), said)
        self.assertEqual(self.warned(self.plan(prereq, items=[self.item()])), [])

    def test_a_device_command_is_named_and_a_banned_one_as_banned(self):
        """#173: a step that commands a device was read as read-only: no approval asked, and a hard ban on live
        commands missed `quick` and `device` commands (each step's cue: test_approvals' CUES)."""
        said = " ".join(self.said("Open device qa-sdet-1", "Send a quick command to controller qa-sdet-1"))
        self.assertIn("TC-1's steps change data (send a quick command): if they do, add a needed approval", said)
        ban = "- Never send live commands to controllers"
        for step in (
            "Send a quick command to controller qa-sdet-1",
            "Issue a device command to the controller",
            "Send a live command to controller qa-sdet-1",
        ):
            with self.subTest(step):
                (banned,) = self.steps(step, rules=ban)
                self.assertEqual(banned.source, "rule")
                self.assertIn("bans (live command): no approval allows it", banned.text)
        self.assertEqual(self.steps("Run a shell command in the terminal tab", rules=ban), [])  # no device command

    def test_opening_a_record_by_its_name_needs_no_live_check(self):
        """#178: `Open device qa-sdet-1` read `Open` as the adjective (`open alarms`) and asked for a live check."""
        for step in ("Open device qa-sdet-1", "Open record qa-sdet-1", "Open report qa-sdet-weekly", "Open zone 7"):
            with self.subTest(step):
                self.assertEqual(self.steps(step), [])
        for step in ("Count the open alarms", "Verify open incidents are listed first"):
            with self.subTest(still=step):
                self.assertIn("implicitly depend on live data", " ".join(self.said(step)))

    def test_a_conditional_step_is_named_even_under_an_approval_and_a_passive_wait_until_covered(self):
        for step in ("If the Reload button becomes enabled, click Reload", "Click Reload, otherwise skip the step"):
            for items in ((), [self.item()]):
                with self.subTest(step, items=items):
                    self.assertTrue(any("conditional step" in w for w in self.said(step, items=items)))
        wait = "Wait for live background subscription update"
        (said,) = self.steps(wait)  # its `update` is not a change
        self.assertIn("waits for something nothing in the run makes happen", said.text)
        self.assertEqual(self.steps(wait, items=[self.item()]), [])
        self.assertFalse([w for w in self.said("Setup: trigger a test alarm", wait) if "waits for" in w])

    def test_a_second_record_its_test_data_does_not_name_is_named(self):
        # Issue A2/A4: pure read of a second tenant/device/variant yields NO approval warning
        for step in ("Open a second variant in the compare view", "Pick another device", "Open the other receiver"):
            with self.subTest(read_only=step):
                self.assertEqual(self.steps(step), [])
        # Acting on a second record still warns unless test_data or an approval names it
        for step in ("Edit another device", "Update the other receiver"):
            with self.subTest(acting=step):
                said = self.said(step)
                self.assertTrue(any("which its ticket's `test_data` doesn't name" in w for w in said), said)
                self.assertFalse(
                    [
                        w
                        for w in self.said(step, test_data="device D-1 and another device; receivers R1, R2")
                        if "test_data" in w
                    ]
                )
                self.assertEqual(self.steps(step, items=[self.item(kind="data_change")]), [])
        # Explicit view-ban rule in qa-rules.md still guards read-only second-record picks
        view_ban = "- Do not view another device without approval."
        self.assertTrue(
            any(
                "which its ticket's `test_data` doesn't name" in w
                for w in self.said("Pick another device", rules=view_ban)
            )
        )
        for step in ("Type a word, then pick another word", "Choose another value", "Compare its time with UTC"):
            with self.subTest(step):
                self.assertEqual(self.steps(step), [])

    def test_a_vague_target_is_a_warning_never_a_refusal(self):
        vague = self.item(target="One approved QA receiver")
        plan = self.plan({"steps": ["Open the list"]}, items=[vague])
        self.assertTrue(any(w.startswith("APR-1 has a vague `target` (One approved QA receiver)") for w in
                            texts(self.warned(plan))))  # fmt: skip
        self.assertEqual(plan_lint.refusals(plan, self.run_dir), [])
        for quiet in (
            vague | {"parameters": {"Fallback": "the first receiver named qa-sdet-*"}},
            vague | {"status": "declined"},
        ):
            with self.subTest(quiet=quiet):
                said = texts(self.warned(self.plan({"steps": ["Open the list"]}, items=[quiet])))
                self.assertFalse([w for w in said if "vague" in w], said)
        placeholder = self.item(target="TBD", status="pending")
        self.assertTrue(any("APR-1 has placeholder `target` (TBD)" in w for w in
                            texts(self.warned(self.plan({"steps": ["Open the list"]}, items=[placeholder])))))  # fmt: skip

    def test_an_unverified_precondition_is_never_silenced_by_an_approval_and_clears_with_live_checks(self):
        lc = [{"route": "/list", "check": "Group North exists", "expect": "1 matching row"}]
        for case in (
            {"title": "List shows group North (precondition unverified)", "steps": ["Open the list"]},
            {"steps": ["Open the list"], "prerequisites": "Group North; if missing, use another group"},
            {"steps": ["Open the list", "Read group North (unverified precondition)"]},
        ):
            with self.subTest(case=case):
                said = lambda *items, c=case: [
                    w for w in texts(self.warned(self.plan(c, items=items))) if "unverified" in w
                ]
                self.assertEqual(len(said()), 1)
                # An approval covers the action, never the live state: none of these may silence the warning
                self.assertEqual(len(said(self.item(kind="target_scope"))), 1)
                self.assertEqual(len(said(self.item())), 1)
                self.assertEqual(
                    len(said(self.item(kind="operational", parameters={"fallback": "any group of tenant A"}))), 1
                )
                self.assertEqual(len(said(self.item(kind="operational"))), 1)
                # Adding a valid live_check clears the warning
                self.assertEqual(said(c=case | {"live_checks": lc}), [])

    def test_the_project_rules_turn_on_their_own_checks_by_kind(self):
        (window,) = self.steps("Set 08:00 to 12:00", "Set 13:00 to 17:00 in the unsaved preview", rules=RULES)
        self.assertEqual(window.source, "rule")
        self.assertIn("clock window (08:00 to 12:00)", window.text)
        named = self.steps("Type 08:00 to 17:00", rules=RULES, items=[self.item()])
        self.assertEqual([i.source for i in named], ["rule"])  # a window is checked even when approved
        self.assertEqual(self.steps("Type 08:00 to 17:00", rules="- Never export data."), [])  # no window rule
        for step in ("Deactivate receiver qa-sdet-r1", "Send email to ops", "Send SMS", "Sync the device",
                     "Issue live command"):  # fmt: skip
            with self.subTest(step):
                (said,) = self.steps(step, rules=RULES)  # the rule's warning, not the generic one too
                self.assertEqual(said.source, "rule")
                self.assertIn("allows only with approval", said.text)
                self.assertEqual(self.steps(step, rules=RULES, items=[self.item()]), [])
        for items in ((), [self.item()]):
            (said,) = self.steps("Export CSV", rules=RULES, items=items)
            self.assertEqual(said.source, "rule")
            self.assertIn("bans (export): no approval allows it", said.text)
        # Issue A2: default-target rule restricts actions, not pure reads (unless explicit view ban)
        self.assertEqual(self.steps("Select an existing receiver", rules=RULES), [])
        picked = self.said("Select an existing receiver and edit its name", rules=RULES)
        self.assertTrue(any("picks an existing receiver" in w for w in picked), picked)
        self.assertFalse(
            [
                w
                for w in self.said(
                    "Select an existing receiver and edit its name", rules=RULES, test_data="receiver R1"
                )
                if "picks" in w
            ]
        )
        self.assertEqual(
            self.steps("Select an existing receiver and edit its name", rules=RULES, items=[self.item()]), []
        )
        view_ban = RULES + "\n- Do not view other receivers."
        self.assertTrue(
            any("picks an existing receiver" in w for w in self.said("Select an existing receiver", rules=view_ban))
        )
        for step in ("Type 08:00 to 17:00", "Select an existing receiver"):
            self.assertEqual(self.steps(step), [])  # no qa-rules.md: no rule check
        everything = " ".join(
            self.said(
                "Set 08:00 to 17:00", "Export CSV", "Deactivate receiver R", "Select an existing receiver", rules=RULES
            )
        )
        for words in ("shortest", "dedicated", "Never export", "requires explicit"):
            self.assertNotIn(words, everything)  # a kind's label, never the rule's words (they reach the plugin log)

    def test_each_rule_warning_cites_its_line_and_the_reading_of_every_line_is_kept(self):
        """Found in real use: 6 of the 9 kinds the lint read in one project's qa-rules.md were wrong, and nothing said
        which line a warning came from. Each reading is kept by line (test_safety_rules), so a misread line shows and can
        be reworded."""
        self.assertIn("a safety rule (qa-rules.md line 3) bans (export)", self.said("Export CSV", rules=RULES)[0])
        more = RULES + "- Texting a customer costs money: an SMS needs approval.\n- Exports need no approval.\n"
        self.assertIn("(qa-rules.md lines 4, 6) allows only with approval", self.said("Send SMS", rules=more)[0])
        window = self.said("Set 08:00 to 12:00", rules=RULES)
        self.assertIn("a safety rule (qa-rules.md line 2) limits time windows", window[0])
        picked = self.said("Select an existing receiver and edit its name", rules=RULES)
        self.assertTrue(any("a safety rule (qa-rules.md line 5) keeps actions" in w for w in picked), picked)

    def test_a_rule_that_allows_an_action_without_approval_turns_its_warnings_off(self):
        """Found in real use: `Exports are allowed without approval` was read as an approval gate, so the lint asked
        for an approval on every export step the rules had just allowed."""
        for allow in (  # each line's reading: test_safety_rules
            "- Exporting reports is allowed without approval.",
            "- Export needs no approval.",
            "- Exports do not require approval.",
            "- No approval is needed to export a report.",
            "- You may export reports without asking the user.",
            "- Approval is not needed for exports.",
            "- Exports do not need the user's approval.",
        ):
            with self.subTest(allow):
                self.assertEqual(self.steps("Export CSV", rules=allow), [])  # nor the generic change warning
        for gate in ("- Never export data without approval.", "- Exports require explicit approval.",
                     "- Never export what may hold personal data without approval.",
                     "- Exports don't need approval unless they hold personal data.",  # a waiver with a condition
                     "- Export needs no approval if the report is under 100 rows.",
                     "- Exports are not allowed without approval.", "- Export is not permitted without approval.",
                     "- Exports may not happen without approval."):  # fmt: skip
            with self.subTest(gate):
                said = self.said("Export CSV", rules=gate)
                self.assertTrue(any("allows only with approval (export)" in w for w in said), said)
        said = self.said("Export CSV", "Delete row 2", rules="- Export needs no approval.")
        self.assertIn("TC-1's steps change data (delete)", " ".join(said))  # the case's other changes stay named
        # a waiver spares only an action that changes no data: a write still needs its MAY CHANGE line
        self.assertIn(
            "steps change data (delete)", " ".join(self.said("Delete row 2", rules="- Deletes need no approval."))
        )
        self.assertIn("TC-1's steps change data (export)", " ".join(self.said("Export CSV")))  # no rule: still asked

    def test_a_rule_about_opening_an_edit_form_is_no_viewing_ban(self):
        """A rule that keeps the run out of an edit or create form limits an action, not reading. Read as a viewing ban
        it made every read-only pick an approval request and kept old read-only scope approvals (each line's reading:
        test_safety_rules)."""
        rules = RULES + "\n- Do not open the edit dialog on shared receivers."
        self.assertEqual(self.steps("Select an existing receiver", rules=rules), [])  # a read stays free

    def test_conditional_rules_are_gated_and_capitalized_sync_ui_labels_are_not_sync_actions(self):
        """Found in a digest: a conditional safety rule (`Never sync unless ...`) was misread as unconditionally banned,
        and capitalized two-word UI option names (`Time Sync`, `Sync Source`) tripped bare `sync`."""
        cond_rules = (
            "- Never sync a device unless a schedule window is given.\n- Do not delete records without cleanup."
        )
        self.assertEqual(self.steps("Sync the device", rules=cond_rules, items=[self.item()]), [])
        hard_sync = "- Never sync devices."
        for ui_step in (
            "Select 'Time Sync' in Mode dropdown",
            "Choose Auto Sync from the list",
            "Set Sync Source to Primary",
            "Click 'External Sync' option",
        ):
            with self.subTest(ui_step=ui_step):
                self.assertEqual(self.steps(ui_step, rules=hard_sync), [])
        for real_sync in ("Sync the device", "Click Sync", "Click 'Sync Now'", "Force Sync", "Resync controller"):
            with self.subTest(real_sync=real_sync):
                said = self.said(real_sync, rules=hard_sync)
                self.assertTrue(any("bans (sync)" in w for w in said), (real_sync, said))

    def test_saved_record_not_due_needs_no_clock_warning_and_short_window_warns(self):
        """Item B: saved-record CRUD not due during the run does not trigger clock-window warnings or need a
        `window` parameter; a live-effect approval with a <5-min window warns that it will likely run out."""
        # Non-due saved-record deletion mentioning a future clock time does not trigger kinds.clock
        saved_item = self.item(
            kind="data_change",
            summary="Delete saved scheduler task qa-sdet-1 (not due during the run)",
            target="scheduler task qa-sdet-1",
            parameters={"cleanup": "permanent delete approved"},
        )
        said = self.steps(
            "Delete saved scheduler task 'qa-sdet-1' (scheduled 06:00-06:30 tomorrow, not due during the run)",
            rules=RULES,
            items=[saved_item],
        )
        self.assertEqual(said, [])

        # A saved-record change that still carries a window parameter warns to drop it
        bad_saved = self.item(
            kind="data_change",
            summary="Delete saved scheduler task qa-sdet-1 (not due during the run)",
            target="scheduler task qa-sdet-1",
            parameters={"window": "", "cleanup": "permanent delete"},
        )
        warns_saved = self.said(
            "Delete saved scheduler task 'qa-sdet-1' (not due during the run)", rules=RULES, items=[bad_saved]
        )
        self.assertTrue(
            any("saved-record change" in w and "needs no `window` parameter" in w for w in warns_saved), warns_saved
        )

        # A live-effect approval with a 3-min window warns; a 5-min window does not
        short_live = self.item(
            kind="operational",
            summary="Send quick command to Device-101",
            target="Device-101",
            parameters={"window": "2026-12-08 14:00-14:03 -06:00", "cleanup": "restore"},
        )
        warns_short = self.said("Send quick command to Device-101", rules=RULES, items=[short_live])
        self.assertTrue(
            any("will likely run out" in w and "widen it to at least 5 min" in w for w in warns_short), warns_short
        )

        ok_live = self.item(
            kind="operational",
            summary="Send quick command to Device-101",
            target="Device-101",
            parameters={"window": "2026-12-08 14:00-14:05 -06:00", "cleanup": "restore"},
        )
        warns_ok = self.said("Send quick command to Device-101", rules=RULES, items=[ok_live])
        self.assertEqual([w for w in warns_ok if "will likely run out" in w], [])

    def test_given_cases_scope_the_warnings(self):
        plan = self.plan({"steps": ["Delete row 1"]}, {"steps": ["If it shows, click it"]})
        self.assertEqual(len(plan_lint.approval_warnings(plan, self.run_dir)), 2)
        (said,) = plan_lint.approval_warnings(plan, self.run_dir, ["TC-2"])
        self.assertEqual(said.cases, ("TC-2",))
        self.assertIn("has a conditional step", said.text)


class PlanLintCommand(Base):
    """`qa-mem plan-lint`: the plan lint before run approvals, read only, with no memory DB."""

    def setUp(self):
        super().setUp()
        ticket = {"key": "PROJ-1", "summary": "Speed form", "overview": "The form now rejects speeds over 130.",
                  "acs": [{"id": "AC-1", "text": "Rejects 131"}], "plan": {"test_data": "role editor"}}  # fmt: skip
        case = {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "title": "Reject 131", "route": "/form",
                "priority": "P1", "navigation": ["Sign in", "In the left menu, click Form"],
                "steps": ["Open the form", "Type 131 in Speed limit"], "expected": "Error shown"}  # fmt: skip
        self.clean = {
            "kind": "ticket",
            "approvals": {"reviewed": True, "items": []},
            "tickets": [ticket],
            "cases": [case],
        }
        two = {**case, "id": "TC-2", "steps": ["Open the form", "Delete zone qa-sdet-zone-1"]}
        pending = {"id": "APR-1", "kind": "data_change", "summary": "Delete it", "target": "TBD", "cases": ["TC-2"],
                   "parameters": {"cleanup": ""}, "status": "pending"}  # fmt: skip
        self.messy = {**self.clean, "cases": [case, two], "approvals": {"reviewed": False, "items": [pending]}}

    def test_it_shows_how_it_read_each_rules_line(self):
        d = self.rundir("2026-12-07-PROJ-1", plan=self.clean)
        _, out, _ = cli("plan-lint", str(d))
        self.assertNotIn("RULES READ", out)  # no qa-rules.md: nothing to show
        (self.proj / "qa-rules.md").write_text(
            "# Rules\n- Be careful.\n- Never export data.\n- A sync needs approval.\n"
            "- Allowed hours 08:00-17:00; avoid 12:00-13:00\n- Weekdays only.\n- The agency is in America/Chicago.\n"
        )
        code, out, err = cli("plan-lint", str(d))
        self.assertEqual((code, err), (0, ""))
        # #161: the window solver's lines and the timezone's are listed too (they turn the window solver's checks on)
        self.assertIn("RULES READ (qa-rules.md, by line; a line not listed turns no check on):\n"
                      "- 3: banned: export\n- 4: gated: sync\n- 5: window: allowed hours; window: blackout\n"
                      "- 6: window: weekdays only\n- 7: timezone\n", out)  # fmt: skip
        _, out, _ = cli("plan-lint", str(d), "--json")
        self.assertEqual(
            json.loads(out)["rules_read"],
            {"3": ["banned: export"], "4": ["gated: sync"], "5": ["window: allowed hours", "window: blackout"],
             "6": ["window: weekdays only"], "7": ["timezone"]},
        )  # fmt: skip

    def test_it_prints_the_review_and_refusals_and_reads_given_cases(self):
        d = self.rundir("2026-12-07-PROJ-1", plan=self.messy)
        code, out, err = cli("plan-lint", str(d))
        self.assertEqual((code, err), (0, ""))
        for want in ("PLAN LINT (", "TEST DATA:\n- PROJ-1: role editor", "APPROVALS (reviewed: false):",
                     "- APR-1 data_change pending: target TBD; cases TC-2; cleanup: (blank) [placeholder target; no "
                     "value for cleanup]", "DISPATCH GATE REFUSALS:", "APPROVAL & RULE WARNINGS:",
                     "APR-1 has placeholder `target` (TBD)"):  # fmt: skip
            self.assertIn(want, out)
        code, out, _ = cli("plan-lint", str(d), "--json")
        summary = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual((summary["case_count"], summary["rules_loaded"]), (2, False))
        self.assertTrue(summary["run_approvals"]["items"][0]["missing_target"])
        self.assertTrue(summary["gate_refusals"])
        self.assertFalse([w for w in summary["approval_warnings"] if "dispatch refuses" in w])
        _, out, _ = cli("plan-lint", str(d), "--cases", "TC-1", "--json")
        one = json.loads(out)
        self.assertEqual((one["case_count"], one["run_approvals"]["items"]), (1, []))  # APR-1 names TC-2 only
        self.assertFalse(core.DATA_DIR.exists())  # no memory DB made

    def test_a_clean_plan_says_so(self):
        d = self.rundir("2026-12-07-PROJ-1", plan=self.clean)
        code, out, _ = cli("plan-lint", str(d))
        self.assertEqual(code, 0)
        self.assertTrue(out.rstrip().endswith("plan-lint: clean (no refusals or warnings)"), out)
        # Also accepts the run folder's .data/plan.json directly (never a symlink or another file)
        code, out2, err2 = cli("plan-lint", str(run_folder.plan(d)))
        self.assertEqual((code, err2, out2), (0, "", out))
        bad_file = d / "REPORT.md"
        bad_file.write_text("hi")
        self.assertEqual(cli("plan-lint", str(bad_file))[0], 2)

    def test_component_preconditions_and_compatibility_warn_without_gate_refusal(self):
        plan = json.loads(json.dumps(self.clean))
        plan["source_analysis"] = {
            "components": [
                {
                    "component": "QuickCommandDialog",
                    "route": "/form",
                    "preconditions": ["Target controller must have an assigned timing profile"],
                    "compatibility": ["Requires supportsQuickCommands boolean (firmware >= 5.0)"],
                }
            ]
        }
        d = self.rundir("2026-12-07-PROJ-comp", plan=plan)
        code, out, err = cli("plan-lint", str(d))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("COMPONENT PRECONDITIONS & COMPATIBILITY:", out)
        self.assertIn("- QuickCommandDialog (/form):", out)
        self.assertIn("assigned timing profile [not in test_data, live_checks or approvals]", out)
        self.assertIn("compatibility: Requires supportsQuickCommands boolean (firmware >= 5.0)", out)
        self.assertIn("add a read-only `live_checks` entry", out)  # precheck then verifies it before the run
        self.assertIn("warning only", out)
        _, raw_json, _ = cli("plan-lint", str(d), "--json")
        summary = json.loads(raw_json)
        self.assertEqual(summary["gate_refusals"], [])  # ADR 0013: never a new hard dispatch refusal
        self.assertEqual(
            summary["component_checks"][0]["unaddressed_preconditions"],
            ["Target controller must have an assigned timing profile"],
        )
        # Once test_data addresses the precondition, the tag clears and plan-lint is clean
        plan["tickets"][0]["plan"]["test_data"] = "role editor; controller C-1 with assigned timing profile"
        run_folder.plan(d).write_text(json.dumps(plan))
        _, clean_out, _ = cli("plan-lint", str(d))
        self.assertIn("COMPONENT PRECONDITIONS & COMPATIBILITY:", clean_out)
        self.assertNotIn("[not in test_data", clean_out)
        self.assertTrue(clean_out.rstrip().endswith("plan-lint: clean (no refusals or warnings)"), clean_out)
        # A case's live check on the precondition addresses it too: precheck verifies it before the run
        plan["tickets"][0]["plan"]["test_data"] = "role editor"
        plan["cases"][0]["live_checks"] = [
            {"route": "/form", "check": "Controller C-1 has an assigned timing profile", "expect": "a profile is named"}
        ]
        run_folder.plan(d).write_text(json.dumps(plan))
        _, checked, _ = cli("plan-lint", str(d), "--json")
        self.assertEqual(json.loads(checked)["component_checks"][0]["unaddressed_preconditions"], [])
        # a precondition worded as an instruction (cancel, don't press Enter, set a field first) is conduct, not live
        # state: no live check is asked of it; a live-state one still is, even when a step names its words
        plan["cases"][0]["live_checks"] = []
        plan["cases"][0]["steps"] = ["Open the timing profile tab", "Select Mode Fixed", "Click Cancel"]
        plan["source_analysis"]["components"][0]["preconditions"] = [
            "Target controller must have an assigned timing profile",
            "Cancel the dialog without saving",
            "Do not press Enter in the dialog",
            "Set the Mode select first",
            "Set up the controller with a timing profile",
        ]
        run_folder.plan(d).write_text(json.dumps(plan))
        _, steps_json, _ = cli("plan-lint", str(d), "--json")
        self.assertEqual(
            json.loads(steps_json)["component_checks"][0]["unaddressed_preconditions"],
            ["Target controller must have an assigned timing profile", "Set up the controller with a timing profile"],
        )

    def test_its_gate_refusals_are_the_gates_own_for_a_plan_dispatch_does_not_gate(self):
        """An exploration with no `approvals` block (an older plan) and a live check never run: dispatch refuses
        nothing for it, so plan-lint lists no gate refusal; the check still shows among its live checks."""
        check = {"route": "/form", "check": "Controller C-1 has a timing profile", "expect": "a profile is named"}
        plan = {"kind": "explore", "targets": ["/form"], "cases": [{**self.clean["cases"][0], "live_checks": [check]}]}
        d = self.rundir("2026-12-09-form", plan=plan)
        self.assertEqual(plan_lint.refusals(plan, d), [])
        plan_lint.gate(plan, d, "explore")
        summary = plan_lint.audit_summary(plan, d)
        self.assertEqual(summary["gate_refusals"], [])
        self.assertTrue(summary["live_checks"])

    def test_plan_lint_surfaces_pending_and_stored_trace_memory_status(self):
        plan = json.loads(json.dumps(self.clean))
        plan["source_analysis"] = {"summary": "Speed form validates max 130.", "files": ["src/Form.tsx"]}
        d = self.rundir("2026-12-07-PROJ-trace", plan=plan)
        code, out, err = cli("plan-lint", str(d))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("TRACE MEMORY: not ingested since last edit", out)
        self.assertIn("qa-mem ingest", out)
        self.assertFalse(core.DATA_DIR.exists())  # still zero DB created
        _, raw_json, _ = cli("plan-lint", str(d), "--json")
        summary = json.loads(raw_json)
        self.assertEqual(summary["trace_status"]["state"], "pending")
        self.assertEqual(summary["gate_refusals"], [])

    def test_bad_input_exits_2(self):
        d = self.rundir("2026-12-07-PROJ-1")
        code, _, err = cli("plan-lint", str(d))
        self.assertEqual(code, 2)
        self.assertIn("plan.json is missing", err)
        run_folder.plan(d).write_text(json.dumps(self.clean))
        for args in (("--cases", " , "), ()):
            with self.subTest(args=args):
                code, _, err = cli("plan-lint", *((str(d),) if args else ()), *args)
                self.assertEqual(code, 2, err)
                self.assertIn("usage: qa-mem plan-lint", err)


class Shape(unittest.TestCase):
    def test_what_every_check_reads_past_is_named(self):
        plan = {
            "kind": "plan",
            "cases": {},
            "tickets": [{"acs": [{"id": "AC-1"}, {"text": "x"}, {"id": "ac-1"}]}, {"key": "P-2", "acs": "AC-1"}],
        }
        self.assertEqual(
            texts(plan_lint.plan_shape_warnings(plan)),
            [
                "`cases` must be a list of objects (references/planning.md)",
                "ticket 1 needs a text `key`: without one it gets no verdict and its ACs are not checked",
                "ticket 1: AC 2 needs an `id` (AC-<n>): an AC without one is not checked",
                "ticket 1 repeats AC id ac-1",
                "P-2: `acs` must be a list of objects, each with its `id`: none is checked as it is",
            ],
        )
        self.assertEqual(plan_lint.plan_shape_warnings(PLAN1), [])
        self.assertEqual(plan_file.tickets(PLAN1)[0]["key"], "PROJ-1")

    def test_a_case_naming_a_ticket_the_plan_lacks_is_named(self):
        """Found by audit: a misspelt key (`PROJ1`, `PROJ-11`) was said nowhere, in a one-ticket plan too: the case
        counts for no ticket and, until it passes, keeps every ticket from passing (results.ticket_verdict)."""
        two = [{"key": "PROJ-1"}, {"key": "PROJ-2"}]
        for tickets, tk, unknown in (
            ([{"key": "PROJ-1"}], "PROJ1", "PROJ1"),
            (two, "PROJ-11", "PROJ-11"),
            (two, ["PROJ1"], "PROJ1"),
            (two, "proj-1, PROJ-3", "PROJ-3"),
            ([{"key": "PROJ-1"}], "PROJ-1, PROJ-2", "PROJ-2"),
        ):
            with self.subTest(ticket=tk):
                plan = {"kind": "plan", "tickets": tickets, "cases": [{"id": "TC-3", "ticket": tk}]}
                items = [i for i in plan_lint.plan_shape_warnings(plan) if i.cases == ("TC-3",)]
                self.assertEqual(
                    [(i.text, i.refuses) for i in items],
                    [
                        (
                            f"TC-3's `ticket` names {unknown}, which is no ticket of this plan: name only the plan's "
                            "ticket keys (several separated by commas); until then its result counts for no ticket, "
                            "and while it does not pass no ticket can pass",
                            False,
                        )
                    ],
                )
        for tk in ("PROJ-1", " proj-2 ", "PROJ-1, PROJ-2", ["PROJ-2", "PROJ-1"]):  # every key the plan's: nothing said
            plan = {"kind": "plan", "tickets": two, "cases": [{"id": "TC-3", "ticket": tk}]}
            self.assertEqual(plan_lint.plan_shape_warnings(plan), [], tk)


class UnknownAcs(unittest.TestCase):
    """plan_lint.unknown_acs, what the plan hook says at write: a case names only its ticket's ACs."""

    def test_a_case_naming_an_ac_its_ticket_doesnt_list_is_named(self):
        cases = [
            {"id": "TC-1", "ticket": "PROJ-1", "ac": " ac-1 , AC-9"},
            {"id": "TC-2", "ac": ["AC-2", "AC-7"]},  # a one-ticket plan: a case naming no ticket is its ticket's
        ]
        plan = {**PLAN1, "cases": cases}
        said = lambda p: texts(plan_lint.unknown_acs(plan_file.tickets(p), results.merged_cases(p, [], [])))
        self.assertEqual(
            said(plan),
            [
                "TC-1 names AC-9, which PROJ-1 doesn't have: fix the case's `ac` in plan.json",
                "TC-2 names AC-7, which PROJ-1 doesn't have: fix the case's `ac` in plan.json",
            ],
        )
        no_acs = {**plan, "tickets": [{**PLAN1["tickets"][0], "acs": []}]}
        self.assertEqual(said(no_acs), [])  # a ticket with no ACs listed: nothing to check against
        items = plan_lint.unknown_acs(plan_file.tickets(plan), results.merged_cases(plan, [], []))
        self.assertEqual([(i.source, i.refuses, i.cases) for i in items], [("ac", False, ("TC-1",)),
                                                                            ("ac", False, ("TC-2",))])  # fmt: skip


class PlainWords(unittest.TestCase):
    """The plan lint's plain-words check (plan_lint.plain_words_warnings, what the plan hook says at write; spec #12
    section 5): a ticket's `overview` and an affected location's `area`, `component` and `expected` are the app's words
    a report shows people, so a source path, a source file, `.data/` or backticked code in them is named, and a plan
    without an overview is told to write one. Warnings only: the technical fields are never read."""

    OVERVIEW = "Admins pick the label. Every page shows it. Other agencies keep theirs."

    @staticmethod
    def plan(kind="plan", overview=OVERVIEW, **entry):
        ticket = {**PLAN1["tickets"][0], **({"overview": overview} if overview is not None else {})}
        impact = [{"id": "IMP-1", "area": "Zone list", "route": "/zones", "covering_cases": ["TC-1"], **entry}]
        return {**PLAN1, "kind": kind, "tickets": [ticket], "impact_map": impact}

    def test_code_names_are_found_and_plain_words_are_not(self):
        for said, want in (
            ("Limit column (src/x.js)", ["src/x.js"]),
            ("frontend/src/widgets/summary.js and main.js", ["frontend/src/widgets/summary.js", "main.js"]),
            ("terms.jsx, Form.tsx, app.py, Zones.cs, Zone.java, App.vue, util.ts", None),
            ("read from .data/consumers.json", [".data/consumers.json"]),
            ("the `patternName` helper", ["`patternName`"]),
            ("lib/qa_sdet/results and src/state", ["lib/qa_sdet/results", "src/state"]),
            ("traced at main@abc1234", ["main@abc1234"]),
        ):
            with self.subTest(said):
                got = md.code_names(said)
                self.assertEqual(got, want, said) if want else self.assertEqual(len(got), 7, got)
        for plain in (
            "Signals list (/agency/signals.html)",
            "Shows '<chosen label> 3' and \"Plan 7\"",
            "patternName and describeSlot",  # camelCase is no tell: it is often a product's own word
            "Rows 3/4, Badge / dropdown, desktop/mobile",
            "https://qa.example.com/agency/ on build 2.8.0, e.g. version 3.5",
            "Header's fourth column reads '<label> #'; see Q1",
            "Record 5f3e2a1b not found; colour #a1b2c3d4",  # app data, not a revision
            "",
            None,
        ):
            self.assertEqual(md.code_names(plain), [], plain)
        self.assertEqual(md.code_names("Type `130` in src/x.js", backticks=False), ["src/x.js"])

    def test_a_source_path_in_an_impact_field_or_the_overview_is_named(self):
        self.assertEqual(plain_words(self.plan()), [])
        said = plain_words(self.plan(component="Limit column in src/x.js"))
        self.assertEqual(
            said,
            [
                "IMP-1 component names code (src/x.js): write it in the app's own words "
                "(references/feature-trace.md, Plain-English output rules)"
            ],
        )
        plan = self.plan(overview="Pages read `terms.jsx` now.", area="Zones (.data/x)", expected="Shows main.js")
        self.assertEqual(
            [w.split(":")[0] for w in plain_words(plan)],
            ["PROJ-1 overview names code (`terms.jsx`)", "IMP-1 area names code (.data/x)",
             "IMP-1 expected names code (main.js)"],
        )  # fmt: skip
        rev_plan = self.plan(overview="Updated at 484826a83264.", expected="Shows 484826a83264")
        rev_plan["source_analysis"] = {"revision": "main@484826a83264"}
        rev_plan["cases"] = [{**rev_plan["cases"][0], "expected": "Matches 484826a83264"}]
        self.assertEqual(
            [w.split(":")[0] for w in plain_words(rev_plan)],
            [
                "PROJ-1 overview names code (484826a83264)",
                "IMP-1 expected names code (484826a83264)",
                "TC-1 expected names code (484826a83264)",
            ],
        )

    def test_the_technical_fields_are_never_read(self):
        plan = self.plan(
            relationship="terms.jsx builds the term; `describeSlot` reads it",
            files=[{"repo": "/home/you/app", "src": "frontend/src/state/terms.jsx"}],
            layer="ui",
        )
        plan["source_analysis"] = {"summary": "main.js mounts it", "files": [{"src": "src/x.js"}]}
        self.assertEqual(plain_words(plan), [])

    def test_a_ruled_out_reason_the_report_shows_is_named_too(self):
        """REPORT.md's Affected locations shows a ruled-out route's reason: it is read like an impact field."""
        plan = self.plan()
        plan["source_analysis"] = {
            "ruled_out": [{"route": "/help", "reason": "imports Layout.jsx only"}, {"route": "/a", "reason": "no"}]
        }
        self.assertEqual(
            [w.split(":")[0] for w in plain_words(plan)], ["ruled-out /help reason names code (Layout.jsx)"]
        )
        plan["source_analysis"] = {"ruled_out": "odd"}
        self.assertEqual(plain_words(plan), [])  # a ruled_out that is no list, the impact map names

    # a source-analysis discovery gap as a planner may write it, and the lint's warnings on it after the field's name
    GAP_CASES = (
        ("a text", "src/x.js", ["area 1 names code (src/x.js)"]),
        ("a list of texts", ["the billing service", "`billingApi`"], ["area 2 names code (`billingApi`)"]),
        ("an object with text", {"text": "the billingService.ts handler"}, ["area 1 names code (billingService.ts)"]),
        ("a mixed list", [{"text": "the billingService.ts handler"}, "the invoiceApi.ts client", "the cache", 5, None],
         ["area 1 names code (billingService.ts)", "area 2 names code (invoiceApi.ts)"]),
    )  # fmt: skip

    def test_a_code_worded_gap_is_warned_as_the_report_counts_it(self):
        """The trace's inaccessible and uncertain areas (impact_map.GAP_SOURCES), each read as REPORT.md reads it
        (plan_file.texts, an object as its `text`): the report counts a code-worded one instead of showing it, and the
        lint names each of those, so the two agree."""

        def coded(m):  # the report's count of the gaps it hides as worded in code
            line = [g for g in m.discovery_gaps if g.endswith("described in code terms only.")]
            return int(line[0].split()[0]) if line else 0

        for name, said, want in self.GAP_CASES:
            for key, label in (("inaccessible_areas", "inaccessible"), ("uncertain_areas", "uncertain")):
                with self.subTest(name, key=key):
                    plan = {**self.plan(), "source_analysis": {key: said}}
                    warned = [w.split(":")[0] for w in plain_words(plan)]
                    self.assertEqual(warned, [f"{label} {w}" for w in want])
                    self.assertEqual(coded(impact_map.read(plan)), len(warned))
        with mock.patch.dict(impact_map.GAP_SOURCES, {("finder", "unresolved"): "Not followed: {}"}):
            plan = {**self.plan(), "finder": {"unresolved": ["import(widgetName) in ReportsPage.jsx"]}}
            self.assertEqual(  # a new gap source is one more line there, for the lint too
                [w.split(":")[0] for w in plain_words(plan)], ["unresolved area 1 names code (ReportsPage.jsx)"]
            )

    def test_a_ticket_with_no_overview_is_told_to_write_one(self):
        want = [
            "PROJ-1 has no overview: write 2-4 plain sentences on what the ticket changes, why, and what a user sees "
            "after it (references/planning.md)"
        ]
        for kind in ("plan", "ticket", "analysis"):  # an analysis writes the tickets from Jira too
            for overview in (None, "", "  "):
                self.assertEqual(plain_words(self.plan(kind, overview)), want, (kind, overview))
        self.assertEqual(plain_words(self.plan("explore", None)), [])  # no ticket to describe
        self.assertEqual(plain_words({"kind": "plan", "cases": []}), [])
        self.assertEqual(plain_words("odd"), [])

    def test_the_fixture_impact_plans_impact_fields_are_plain(self):
        """tests/fixture-impact's plans, as live planners wrote them: their entries name code only in `relationship`
        and `files`. Those written before v0.69.0 have no overview (written before the field), and some of their trace
        lines the report shows name code (written before the rule): the lint names those, and the report only counts
        them. Later ones say nothing the lint names."""
        from support import ROOT

        plans = sorted((ROOT / "tests/fixture-impact").glob("*-plan.json"))
        self.assertGreater(len(plans), 5)
        trace = 0
        for p in plans:
            with self.subTest(p.name):
                plan = json.loads(p.read_text())
                said = plain_words(plan)
                self.assertEqual([w for w in said if w.startswith("IMP-") or " overview names" in w], [])
                if all(t.get("overview") for t in plan["tickets"]):  # written under the plain-words rule (v0.69.0 on)
                    self.assertEqual(said, [])
                    continue
                self.assertEqual(len([w for w in said if "has no overview" in w]), 1)  # the missing overview, once
                trace += len([w for w in said if w.startswith(("ruled-out ", "inaccessible ", "uncertain "))])
        self.assertGreater(trace, 0)


if __name__ == "__main__":
    unittest.main()


BVA = {  # a valid boundary plan: two values on one field are two cases, never duplicates
    "kind": "ticket",
    "approvals": {"reviewed": True, "items": []},
    "tickets": [{"key": "PROJ-7", "issue_type": "Story", "acs": [{"id": "AC-1", "text": "Speed max 130", "route": "/form"}],
                 "plan": {"risks": [{"id": "R-1", "text": "131 saved", "severity": "High", "covering_cases": ["TC-1", "TC-2"]},
                                    "plain text risks stay valid"]}}],
    "cases": [
        {"id": "TC-1", "ticket": "PROJ-7", "ac": "AC-1", "title": "130 is saved", "route": "/form", "priority": "P1",
         "risk_ids": ["R-1"], "navigation": ["Sign in", "Click Form"], "steps": ["Type 130", "Click Save"], "expected": "Saved"},
        {"id": "TC-2", "ticket": "PROJ-7", "ac": "AC-1", "title": "131 is refused", "route": "/form", "priority": "P1",
         "risk_ids": ["R-1"], "navigation": ["Sign in", "Click Form"], "steps": ["Type 131", "Click Save"], "expected": "Error 'Max 130'"},
        {"id": "TC-3", "ticket": "PROJ-7", "title": "Zone list shows the limit", "route": "/zones", "priority": "P2",
         "rationale": "Regression: the list reads the saved limit", "navigation": ["Sign in", "Click Zones"],
         "steps": ["Open /zones"], "expected": "130 shown"},
    ],
}  # fmt: skip


class Quality(Base):
    """Roadmap 3.1: the lint's quality warnings fire on planted defects and stay silent on valid plans: boundary
    values, regression cases, plain-text risks, the fixture-impact runs' plans, a plan with none of the new fields."""

    def lint(self, plan, walk=None):
        d = self.rundir("2026-12-05-PROJ-7", plan=plan)
        if walk is not None:
            run_folder.consumers(d).write_text(json.dumps(walk))
        return texts(plan_lint.quality_warnings(plan, d))

    def test_a_long_question_or_assumption_is_warned_and_a_short_one_is_not(self):
        long_q = "Q2 [HIGH] How is an agency admin identified? " + "The page and server both trust a role " * 4 + "?"
        plan = {
            "kind": "plan",
            "tickets": [{"key": "PROJ-1"}],
            "cases": [],
            "questions": [
                long_q,
                {"text": "Q3 [LOW] Is 0 a valid speed?", "assumption": "word " * 31},
                {"text": "Q4 [HIGH] Who counts as an admin?", "assumption": "The admin role only."},
                {"text": "Q5 [LOW] " + "word " * 40, "status": "resolved", "answer": "Yes."},
            ],
        }
        said = [i.text for i in plan_lint.quality_warnings(plan, self.t)]
        long = [s for s in said if "short question" in s]
        self.assertEqual([s.split(" is ")[0] for s in long], ["Q2", "Q3's assumption"], said)

    def test_valid_plans_get_no_quality_warning(self):
        self.assertEqual(self.lint(BVA), [])
        self.assertEqual(self.lint({**PLAN1, "cases": [{**c, "navigation": ["Sign in"]} for c in PLAN1["cases"]]}), [])
        for f in sorted((ROOT / "tests/fixture-impact").glob("*-plan.json")):
            with self.subTest(f.name):
                said = self.lint(json.loads(f.read_text()))  # recorded before `navigation` and the short-question rule
                self.assertEqual([w for w in said if " has no navigation: " not in w and "short question" not in w], [])

    def test_each_planted_defect_is_named(self):
        plan = json.loads(json.dumps(BVA))
        t, (c1, c2, c3) = plan["tickets"][0], plan["cases"]
        t["issue_type"] = "Bug"
        t["plan"]["risks"] += [{"id": "R-2", "text": "Other agencies", "severity": "High"},
                               {"id": "R-3", "text": "Copy", "severity": "Low", "covering_cases": ["TC-3"]}]  # fmt: skip
        del c1["priority"], c1["expected"], c1["navigation"]
        c2["risk_ids"] = ["R-1", "R-9"]
        c3.pop("rationale")
        plan["cases"].append(dict(c2, id="TC-4", risk_ids=["R-1"]))
        plan["impact_map"] = [
            {"id": "IMP-1", "area": "Zones", "route": "/zones", "evidence": "Verified", "covering_cases": []}
        ]
        plan["source_analysis"] = {
            "memory_corrections": [{"text": "Memory said src/limits.ts caps at 120", "fact_id": 3}]
        }
        said = self.lint(plan, walk={"ticket": {"key": "PROJ-8"}, "routes": [], "unresolved": []})
        for want in (
            "TC-1 has no expected, priority",
            "TC-1 has no navigation",
            "TC-3 names no AC, impact entry or risk and has no rationale",
            "PROJ-7 risk R-2 is High and no case covers it",
            "risk R-3 names TC-3, whose risk_ids don't list R-3",
            "TC-4 names risk R-1, whose covering_cases don't list TC-4",
            "TC-2 names risk R-9, which no ticket's plan.risks lists",
            "IMP-1 evidence 'Verified' is none of Intended, Source-verified, Runtime-verified",
            "memory correction 1 names code (src/limits.ts)",
            "the saved walk was made for PROJ-8, not PROJ-7",
            "TC-4 repeats TC-2 (the same route, steps and expected result)",
            "PROJ-7 is a Bug: add `defect_analysis`",
            "PROJ-7 is a Bug: mark the case that repeats its reported steps",
        ):
            self.assertTrue(any(w.startswith(want) for w in said), (want, said))
        self.assertEqual(len(said), 13, said)
        t["defect_analysis"] = {"root_cause": "rounding"}
        self.assertFalse([w for w in self.lint(plan) if "defect_analysis" in w])
        plan["cases"][0]["category"] = "Original-Defect"
        self.assertFalse([w for w in self.lint(plan) if "reported steps" in w])
        self.assertFalse([w for w in self.lint(plan) if "has no title" in w])  # every case here has one
        plan["cases"][0]["title"] = " "  # the report and the Jira comment would name it by id alone
        self.assertEqual(
            [w for w in self.lint(plan) if "has no title" in w],
            ["TC-1 has no title: REPORT.md and the Jira comment name it by id alone (references/planning.md, Cases)"],
        )
        analysis = dict(plan, kind="analysis", cases=[])
        self.assertFalse([w for w in self.lint(analysis) if "no case covers" in w])  # an analysis has no cases yet

    def test_a_walk_older_than_the_repos_head_is_named(self):
        repo = git_repo(self.t / "web", {"a.ts": "export const a = 1;\n"})
        head = core.git(str(repo), "rev-parse", "HEAD").strip()
        walk = {"repo_heads": {str(repo.resolve()): head}, "routes": [], "unresolved": []}
        self.assertEqual(self.lint(BVA, walk), [])
        git(repo, "commit", "-q", "--allow-empty", "-m", "later")
        self.assertTrue(any(w.startswith("the saved walk is older than the HEAD of") for w in self.lint(BVA, walk)))

    def test_a_route_walk_older_than_the_repos_head_is_named_by_its_route(self):
        """Found by audit: of several routes' walks the warning named none, and walking again the last one walked left
        it in place."""
        repo = git_repo(self.t / "web", {"a.ts": "export const a = 1;\n"})
        old = core.git(str(repo), "rev-parse", "HEAD").strip()
        git(repo, "commit", "-q", "--allow-empty", "-m", "later")
        now = core.git(str(repo), "rev-parse", "HEAD").strip()
        r = str(repo.resolve())
        walk = {"mode": "route", "targets": [
            {"mode": "route", "route": "/a", "repo_heads": {r: old}, "routes": [], "unresolved": []},
            {"mode": "route", "route": "/b", "repo_heads": {r: now}, "routes": [], "unresolved": []}],
            "repo_heads": {r: old}, "routes": [], "unresolved": []}  # fmt: skip
        said = [w for w in self.lint(BVA, walk) if "older than the HEAD" in w]
        self.assertEqual(
            said,
            [
                f"the saved walk of /a is older than the HEAD of {r}: run qa-mem consumers --route again "
                "with --save for it (overwrites only .data/consumers-routes.json; plan.json and run results stay intact)"
            ],
        )

    def test_one_route_walk_older_than_the_repos_head_is_named_by_its_route(self):
        """#224: one route's walk was told to walk the change again (`consumers --save`, .data/consumers.json), which
        leaves the route's walk in .data/consumers-routes.json as it was, and the warning with it."""
        repo = git_repo(self.t / "web", {"a.ts": "export const a = 1;\n"})
        old = core.git(str(repo), "rev-parse", "HEAD").strip()
        git(repo, "commit", "-q", "--allow-empty", "-m", "later")
        r = str(repo.resolve())
        explore = {"kind": "explore", "targets": ["/zones"], "approvals": {"reviewed": True, "items": []}}
        d = self.rundir("2026-12-05-explore-zones", plan=explore)
        saved_walk.save(d, {"mode": "route", "route": "/zones", "repo_heads": {r: old}, "routes": [], "unresolved": []})
        self.assertEqual(
            plan_lint._trace_said(explore, d, []),
            [
                f"the saved walk of /zones is older than the HEAD of {r}: run qa-mem consumers --route again "
                "with --save for it (overwrites only .data/consumers-routes.json; plan.json and run results stay intact)"
            ],
        )

    def test_a_page_named_by_its_module_route_is_told_its_shell_route(self):  # #59, behaviour change 2
        walk = {
            "routes": [
                {"route": "/m/zones", "component": "Zones", "shown_at": ["/traffic/zones"]},
                {"route": "/m/stats", "component": "Stats"},  # shown at no shell route: its own route is the one
            ],
            "unresolved": [],
        }
        plan = json.loads(json.dumps(BVA))
        plan["cases"][0]["route"] = "/m/zones/"
        plan["impact_map"] = [{"id": "IMP-1", "area": "Zones", "route": "/m/zones", "covering_cases": []}]
        plan["source_analysis"] = {"ruled_out": [{"route": "/m/stats", "reason": "shows the count only"}]}
        said = [w for w in self.lint(plan, walk) if "/m/" in w]
        self.assertEqual(
            said,
            [
                "TC-1 and IMP-1 name /m/zones, the module route of a page the app shows at "
                "/traffic/zones: write /traffic/zones"
            ],
        )
        plan["cases"][0]["route"] = plan["impact_map"][0]["route"] = "/traffic/zones"
        self.assertEqual([w for w in self.lint(plan, walk) if "/m/" in w], [])
        plan["impact_map"][0]["route"] = "/m/zones"
        d = self.rundir("2026-12-05-PROJ-7", plan=plan)
        run_folder.consumers(d).write_text(json.dumps(walk))
        self.assertFalse([r for r in plan_lint.refusals(plan, d) if r.source == "quality"])  # nothing of it refuses

    def test_the_lint_says_them_once_as_sentences_and_the_gate_never_reads_them(self):
        plan = dict(BVA, cases=[dict(c, priority="") for c in BVA["cases"]])
        d = self.rundir("2026-12-05-PROJ-7", plan=plan)
        said = plan_lint.write_warnings(plan, d)
        self.assertEqual(sum("has no priority" in w for w in said), 3)
        self.assertTrue(all(w.endswith(".") for w in said))
        self.assertEqual(plan_lint.refusals(plan, d), [])  # ADR 0013: the gate is unchanged

    def test_prereq_write_precond_walk_case_raw_ac_and_duplicate_ticket_lint(self):
        """#102, #133, #134(2), #135, #156: exact-token same-step prereq check, Send/Apply/Add writes, expanded
        precondition stopwords, case-insensitive walk.ticket, raw AC token in unknown_acs, and duplicate/missing ticket warnings."""
        # #133: no false positive on unrelated 'new' in another step or on substring qa-sdet-zone-1 vs qa-sdet-zone-10
        no_fp = {
            "kind": "plan",
            "tickets": [{"key": "PROJ-1"}],
            "cases": [
                {
                    "id": "TC-1",
                    "ticket": "PROJ-1",
                    "route": "/zones",
                    "prerequisites": "Zone qa-sdet-zone-10 exists with speed 50",
                    "steps": [
                        "Open zone qa-sdet-zone-10",
                        "Type 131 in Speed limit",
                        "Verify no new row appears in the list",
                    ],
                },
                {
                    "id": "TC-2",
                    "ticket": "PROJ-1",
                    "route": "/zones",
                    "prerequisites": "Zone qa-sdet-zone-1 exists",
                    "steps": ["Setup: create zone qa-sdet-zone-10 with speed 50", "Verify it lists"],
                },
                {
                    "id": "TC-3",
                    "ticket": "PROJ-1",
                    "route": "/zones",
                    "prerequisites": "Zone qa-sdet-zone-5 exists",
                    "steps": ["Create zone qa-sdet-zone-5 with speed 50"],
                },
            ],
        }
        w_prereq = [w for w in texts(plan_lint.approval_warnings(no_fp)) if "under `prerequisites` and creates it" in w]
        self.assertEqual(len(w_prereq), 1, w_prereq)
        self.assertIn("TC-3 lists qa-sdet-zone-5", w_prereq[0])

        # #134(2a): Click Send, Click Apply, Click Add zone + Click OK each trigger write warnings
        for cid, steps in (
            ("TC-1", ["Type hello in Message", "Click Send"]),
            ("TC-2", ["Type hello in Name", "Click Apply"]),
            ("TC-3", ["Click Add zone", "Type Z in Name", "Click OK"]),
        ):
            p = {
                "kind": "plan",
                "tickets": [{"key": "PROJ-1"}],
                "cases": [{"id": cid, "ticket": "PROJ-1", "route": "/z", "steps": steps}],
            }
            ws = texts(plan_lint.approval_warnings(p))
            self.assertTrue(any("change data" in w for w in ws), (steps, ws))

        # #134(2b): generic words 'role' and 'flag' alone must not satisfy a precondition
        p_pre = {
            "kind": "plan",
            "tickets": [{"key": "PROJ-1", "plan": {"test_data": "role editor; feature flag DARK_MODE on"}}],
            "cases": [{"id": "TC-1", "ticket": "PROJ-1", "route": "/zones"}],
            "source_analysis": {
                "components": [
                    {
                        "component": "ZoneForm",
                        "route": "/zones",
                        "preconditions": ["Requires admin role and SPEED_ZONES flag"],
                    }
                ]
            },
        }
        d_pre = self.rundir("tickets/PROJ-1-pre", plan=p_pre)
        checks = plan_lint.audit_summary(p_pre, d_pre)["component_checks"]
        self.assertEqual(checks[0]["unaddressed_preconditions"], ["Requires admin role and SPEED_ZONES flag"])

        # #135(1): case-insensitive walk.ticket comparison
        p_case = {
            "kind": "plan",
            "tickets": [{"key": "proj-1"}],
            "cases": [{"id": "TC-1", "ticket": "proj-1", "route": "/zones"}],
        }
        w_walk = self.lint(p_case, {"ticket": {"key": "PROJ-1"}, "routes": [], "unresolved": []})
        self.assertFalse(any("saved walk was made for" in w for w in w_walk), w_walk)

        # #135(2): unknown_acs reports raw token ("AC-1 and AC-2"), not "AC-1ANDAC-2"
        p_ac = {
            "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "a"}, {"id": "AC-2", "text": "b"}]}],
            "cases": [{"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1 and AC-2"}],
        }
        uac = texts(plan_lint.unknown_acs(plan_file.tickets(p_ac), p_ac["cases"]))
        self.assertEqual(len(uac), 1)
        self.assertIn("TC-1 names AC-1 and AC-2", uac[0])
        self.assertNotIn("AC-1ANDAC-2", uac[0])

        # #102 & #156: plan_shape_warnings catches case-duplicate tickets and ticketless cases in multi-ticket plans
        p_dup = {
            "kind": "plan",
            "tickets": [{"key": "PROJ-1"}, {"key": "proj-1"}, {"key": "PROJ-2"}],
            "cases": [{"id": "TC-1", "route": "/zones"}],
        }
        sw = texts(plan_lint.plan_shape_warnings(p_dup))
        self.assertTrue(any("repeats proj-1" in w for w in sw), sw)
        self.assertTrue(any("TC-1 has no `ticket`" in w for w in sw), sw)


class AcExclusionsAndFidelity(Base):
    """Items 2, 5, 6, 7 and the 9-AC fixture: excluded ACs at the dispatch gate, AC extraction & fidelity lint,
    AC-named impact_map exclusions vs 'shares the same code', and prep AC fidelity checks without drift."""

    RULES = (
        "# Project safety rules\n"
        "- Never delete shared tenants or alter production billing settings.\n"
        "- Do not move a device into another group without explicit user approval.\n"
        "- Viewing another tenant read-only requires explicit user approval.\n"
        "- Do not run live device commands unless the user approves the exact time window.\n"
    )

    NINE_AC_DESCRIPTION = (
        "Overview of the device group badge change.\n\n"
        "Acceptance Criteria:\n"
        "- AC-1: Devices list shows the current group badge for each device.\n"
        "- AC-2: Device detail header shows the same group badge and tooltip.\n"
        "- AC-3: Filtering the devices list by group name shows only matching devices.\n"
        "- AC-4: Clearing the group filter restores every device in the default tenant.\n"
        "- AC-5: Moving the test device into a temporary group updates its group badge immediately.\n"
        "- AC-6: Moving the test device back to its original group restores the previous group badge.\n"
        "- AC-7: Viewing another tenant read-only displays that tenant's own group badges with no leak.\n"
        "- AC-8: Cross-screen consistency check confirms the temporary group badge matches on Devices list and Group detail.\n"
        "- AC-9: Exporting the filtered device table after a temporary group move includes the updated group column.\n\n"
        "Out of Scope:\n"
        "- Historical audit log retention policy.\n"
    )

    def _with_rules(self, name: str = "tickets/PROJ-900-device-groups") -> Path:
        (self.proj / "qa-rules.md").write_text(self.RULES)
        return self.rundir(name)

    def _base_plan(self, acs=None, cases=None, questions=None, impact_map_entries=None, **ticket_extra):
        ticket = {
            "key": "PROJ-900",
            "summary": "Device group badge",
            "overview": "Shows the device group badge across device screens.",
            "acs": acs
            if acs is not None
            else [
                {"id": "AC-1", "text": "Devices list shows the current group badge.", "route": "/devices"},
                {"id": "AC-2", "text": "Delete shared tenants option is blocked.", "route": "/devices"},
            ],
            **ticket_extra,
        }
        return {
            "kind": "ticket",
            "tickets": [ticket],
            "cases": cases
            if cases is not None
            else [
                {
                    "id": "TC-1",
                    "ticket": "PROJ-900",
                    "ac": "AC-1",
                    "title": "Devices list shows group badge",
                    "route": "/devices",
                    "priority": "P1",
                    "steps": ["Open /devices"],
                    "expected": "Group badge shown",
                }
            ],
            "questions": questions or [],
            "impact_map": impact_map_entries or [],
            "approvals": {"reviewed": True, "items": []},
        }

    def test_ac_excluded_valid_user_and_hard_ban_rule_pass_dispatch_gate(self):
        d = self._with_rules()
        # 1) decided_by: "rule" quoting an actual hard ban in qa-rules.md
        p_rule = self._base_plan(
            acs=[
                {"id": "AC-1", "text": "Devices list shows the current group badge.", "route": "/devices"},
                {
                    "id": "AC-2",
                    "text": "Deleting a shared tenant removes its devices.",
                    "route": "/devices",
                    "excluded": {
                        "reason": "Hard ban forbids deleting shared tenants",
                        "decided_by": "rule",
                        "ref": "Never delete shared tenants or alter production billing settings.",
                    },
                },
            ]
        )
        self.assertEqual(plan_lint.refusals(p_rule, d), [])
        plan_lint.gate(p_rule, d, "ticket")
        self.assertFalse([i for i in plan_lint.read(p_rule, d) if i.refuses])

        # 2) decided_by: "user" with resolved Q1
        p_q = self._base_plan(
            acs=[
                {"id": "AC-1", "text": "Devices list shows the current group badge.", "route": "/devices"},
                {
                    "id": "AC-2",
                    "text": "Legacy export check.",
                    "route": "/devices",
                    "excluded": {
                        "reason": "User waived legacy export for this release",
                        "decided_by": "user",
                        "ref": "Q1",
                    },
                },
            ],
            questions=[{"text": "Q1 [HIGH] Include legacy export?", "status": "resolved", "answer": "Skip it"}],
        )
        self.assertEqual(plan_lint.refusals(p_q, d), [])
        plan_lint.gate(p_q, d, "ticket")

        # 3) decided_by: "user" with session confirmation ref (no Qn needed)
        p_chat = self._base_plan(
            acs=[
                {"id": "AC-1", "text": "Devices list shows the current group badge.", "route": "/devices"},
                {
                    "id": "AC-2",
                    "text": "Cross-tenant check.",
                    "route": "/devices",
                    "excluded": {
                        "reason": "User deferred cross-tenant check",
                        "decided_by": "user",
                        "ref": "user confirmed in session",
                    },
                },
            ]
        )
        self.assertEqual(plan_lint.refusals(p_chat, d), [])

    def test_ac_excluded_invalid_forms_and_approval_rules_are_refused_and_warned(self):
        d = self._with_rules()
        bad_cases = (
            ("non-object excluded", "not needed", [], "must be an object"),
            ("missing reason", {"decided_by": "user", "ref": "user confirmed"}, [], "non-empty `reason`"),
            ("bad decided_by", {"reason": "skip", "decided_by": "planner", "ref": "Q1"}, [], "`decided_by` must be"),
            ("missing ref", {"reason": "skip", "decided_by": "user"}, [], "needs a `ref`"),
            (
                "approval-gated rule quoted directly",
                {
                    "reason": "Requires approval",
                    "decided_by": "rule",
                    "ref": "Viewing another tenant read-only requires explicit user approval.",
                },
                [],
                "approval-gated or conditional rule",
            ),
            (
                "conditional prohibition rule",
                {
                    "reason": "Needs approval",
                    "decided_by": "rule",
                    "ref": "Do not move a device into another group without explicit user approval.",
                },
                [],
                "approval-gated or conditional rule",
            ),
            (
                "cherry-picked prefix of approval-gated rule in qa-rules.md",
                {
                    "reason": "Device moves",
                    "decided_by": "rule",
                    "ref": "Do not move a device into another group",
                },
                [],
                "matches an approval-gated rule in qa-rules.md",
            ),
            (
                "non-prohibition text",
                {"reason": "Out of scope", "decided_by": "rule", "ref": "Temporary QA records only"},
                [],
                "does not quote a hard-ban",
            ),
            (
                "made-up rule not in qa-rules.md",
                {"reason": "Not allowed", "decided_by": "rule", "ref": "Never test cross-screen consistency"},
                [],
                "does not match a hard-ban rule in qa-rules.md",
            ),
            (
                "user ref citing open Q1",
                {"reason": "Waiting on answer", "decided_by": "user", "ref": "Q1"},
                ["Q1 [BLOCKING] Should AC-2 be tested?"],
                "Q1, which is still open",
            ),
        )
        for label, excluded, qs, want in bad_cases:
            with self.subTest(label):
                plan = self._base_plan(
                    acs=[
                        {"id": "AC-1", "text": "Devices list shows the current group badge.", "route": "/devices"},
                        {
                            "id": "AC-2",
                            "text": "Move device to temporary group.",
                            "route": "/devices",
                            "excluded": excluded,
                        },
                    ],
                    questions=qs,
                )
                refs = plan_lint.refusals(plan, d)
                (ac,) = [r for r in refs if r.source == "ac"]
                self.assertIn(want, ac.text, label)
                lint = {i.text for i in plan_lint.read(plan, d) if i.refuses}
                self.assertLessEqual({r.text for r in refs}, lint, label)
                with self.assertRaises(core.BadInput):
                    plan_lint.gate(plan, d, "ticket")

    def test_a_ban_with_a_waiver_on_its_line_is_a_hard_ban_the_lint_and_the_gate_read_alike(self):
        """#161: for `Never export X; viewing it needs no approval.` the lint advised an out_of_scope item for an export
        step, and the gate then refused the `decided_by: "rule"` exclusion quoting the line as approval-gated."""
        d = self._with_rules()
        line = "Never export customer data; viewing it needs no approval."
        (self.proj / "qa-rules.md").write_text(self.RULES + f"- {line}\n")
        exporting = self._base_plan(
            cases=[
                {
                    "id": "TC-1",
                    "ticket": "PROJ-900",
                    "ac": "AC-1",
                    "title": "Export the list",
                    "route": "/devices",
                    "priority": "P1",
                    "steps": ["Export CSV"],
                    "expected": "A file",
                }
            ],
            acs=[{"id": "AC-1", "text": "Devices list exports.", "route": "/devices"}],
        )
        (said,) = [i.text for i in plan_lint.approval_warnings(exporting, d) if i.source == "rule"]
        self.assertIn("bans (export)", said)
        self.assertIn("make it an out_of_scope item", said)
        excluded = self._base_plan(
            acs=[
                {"id": "AC-1", "text": "Devices list shows the current group badge.", "route": "/devices"},
                {
                    "id": "AC-2",
                    "text": "Exporting customer data is blocked.",
                    "route": "/devices",
                    "excluded": {"reason": "A hard ban forbids the export", "decided_by": "rule", "ref": line},
                },
            ]
        )
        self.assertEqual(plan_lint.refusals(excluded, d), [])
        plan_lint.gate(excluded, d, "ticket")

    def test_ac_both_covered_and_excluded_gets_contradiction_warning(self):
        d = self._with_rules()
        plan = self._base_plan(
            acs=[
                {
                    "id": "AC-1",
                    "text": "Devices list shows the current group badge.",
                    "route": "/devices",
                    "excluded": {"reason": "User skipped", "decided_by": "user", "ref": "user confirmed"},
                }
            ]
        )
        (said,) = [i for i in plan_lint.read(plan, d) if i.source == "ac"]
        self.assertEqual((said.refuses, said.cases), (False, ("TC-1",)))
        self.assertIn("marked `excluded` but is also covered by TC-1", said.text)

    def test_jira_extract_ticket_acs_and_fidelity_lint_missing_and_trimmed(self):
        from qa_sdet import jira

        ids, texts = jira.extract_ticket_acs({"description": self.NINE_AC_DESCRIPTION})
        self.assertEqual(ids, [f"AC-{n}" for n in range(1, 10)])
        self.assertEqual(len(texts), 9)
        self.assertIn("temporary group", texts["AC-5"])
        self.assertNotIn("Historical audit log", texts["AC-9"])  # Out of Scope stopped AC-9

        # jiraAcField takes precedence over description, and bare AC-n fallback works with no line starts
        ac_ids, ac_texts = jira.extract_ticket_acs(
            {
                "customfield_101": "**AC-1:** Custom field text wins.\n**AC-2:** Second custom AC.",
                "description": "AC-1: Old description text.\nAC-3: Extra AC in description.",
            },
            "customfield_101",
        )
        self.assertEqual(ac_ids, ["AC-1", "AC-2", "AC-3"])
        self.assertEqual(ac_texts["AC-1"], "Custom field text wins.")
        bare_ids, bare_texts = jira.extract_ticket_acs({"description": "Covers AC-1, AC-2 and AC-4 only."})
        self.assertEqual((bare_ids, bare_texts), (["AC-1", "AC-2", "AC-4"], {}))
        self.assertEqual(
            jira.extract_ticket_acs({"description": "1. Plain numbered list.\n2. No AC prefix."}), ([], {})
        )
        _, sep_texts = jira.extract_ticket_acs({"description": "- AC-1: First rule.\n\n- Unrelated trailing note."})
        self.assertEqual(sep_texts, {"AC-1": "First rule."})

        # Fidelity warnings: missing IDs (excluded counts as present) + >20% dropped words with dropped phrases
        d = self._with_rules()
        plan = self._base_plan(
            acs=[
                {"id": "AC-1", "text": texts["AC-1"], "route": "/devices"},  # verbatim: quiet
                {
                    "id": "AC-5",
                    "text": "Moving the test device",  # trimmed >20% of content words
                    "route": "/devices",
                },
                {
                    "id": "AC-6",
                    "text": texts["AC-6"],
                    "route": "/devices",
                    "excluded": {
                        "reason": "User deferred",
                        "decided_by": "user",
                        "ref": "user confirmed",
                    },  # excluded counts as present!
                },
            ],
            source_ac_ids=["AC-1", "AC-2", "AC-5", "AC-6"],
            source_acs={k: texts[k] for k in ("AC-1", "AC-2", "AC-5", "AC-6")},
        )
        warns = plan_lint.ac_fidelity_warnings(plan)
        self.assertTrue(any("omits ticket AC AC-2" in w for w in warns), warns)
        self.assertFalse(any("AC-6" in w for w in warns), warns)  # excluded counts as present
        trim = [w for w in warns if "AC-5 trims" in w]
        self.assertEqual(len(trim), 1, warns)
        self.assertIn("temporary group updates", trim[0])
        self.assertFalse(any("AC-1 trims" in w for w in warns), warns)
        # plan-lint audit_summary surfaces AC FIDELITY WARNINGS
        summary = plan_lint.audit_summary(plan, d)
        self.assertEqual(summary["ac_fidelity"], warns)
        self.assertIn("AC FIDELITY WARNINGS:", plan_lint.format_audit(summary))

    def test_impact_map_ac_named_exclusion_requires_decided_by_except_shares_same_code(self):
        d = self._with_rules()
        acs = [
            {
                "id": "AC-1",
                "text": "Verify the Devices list and Group detail both show the new group badge.",
                "route": "/devices",
            }
        ]
        # 1) Plain exclusion_reason on AC-named area ("Group detail") -> refused by dispatch gate & warned at write
        imp_plain = [
            {
                "id": "IMP-1",
                "area": "Group detail",
                "component": "Group badge",
                "route": "/groups",
                "covering_cases": [],
                "exclusion_reason": "Skipped to save time",
            }
        ]
        p_plain = self._base_plan(acs=acs, impact_map_entries=imp_plain)
        refs = plan_lint.refusals(p_plain, d)
        (imp,) = [r for r in refs if r.source == "impact" and "AC-1" in r.text]
        self.assertTrue(imp.text.startswith("IMP-1") and "decided_by" in imp.text, imp.text)
        lint = {i.text for i in plan_lint.read(p_plain, d) if i.refuses}
        self.assertLessEqual({r.text for r in refs}, lint)
        with self.assertRaises(core.BadInput):
            plan_lint.gate(p_plain, d, "ticket")

        # 2) Valid decided_by: "user" + ref (sibling fields OR nested `excluded` alias) -> accepted
        imp_user = [{**imp_plain[0], "decided_by": "user", "ref": "user confirmed in session"}]
        self.assertEqual(plan_lint.refusals(self._base_plan(acs=acs, impact_map_entries=imp_user), d), [])
        imp_nested = [
            {
                "id": "IMP-1",
                "area": "Group detail",
                "component": "Group badge",
                "route": "/groups",
                "covering_cases": [],
                "excluded": {
                    "reason": "Hard ban forbids touching shared tenants",
                    "decided_by": "rule",
                    "ref": "Never delete shared tenants or alter production billing settings.",
                },
            }
        ]
        self.assertEqual(plan_lint.refusals(self._base_plan(acs=acs, impact_map_entries=imp_nested), d), [])

        # 3) decided_by: "rule" citing approval-gated rule -> refused
        imp_bad_rule = [
            {
                **imp_plain[0],
                "decided_by": "rule",
                "ref": "Viewing another tenant read-only requires explicit user approval.",
            }
        ]
        self.assertTrue(plan_lint.refusals(self._base_plan(acs=acs, impact_map_entries=imp_bad_rule), d))

        # 4) "shares the same code" inference without decided_by -> warns ONLY, NOT refused
        imp_shared = [
            {
                "id": "IMP-1",
                "area": "Group detail",
                "component": "Group badge",
                "route": "/groups",
                "covering_cases": [],
                "exclusion_reason": "Shares the same code as Devices list badge",
            }
        ]
        p_shared = self._base_plan(acs=acs, impact_map_entries=imp_shared)
        self.assertEqual(plan_lint.refusals(p_shared, d), [])
        plan_lint.gate(p_shared, d, "ticket")
        (shared,) = [i for i in plan_lint.read(p_shared, d) if i.source == "impact" and "AC-1" in i.text]
        self.assertFalse(shared.refuses)
        self.assertTrue(shared.text.startswith("IMP-1") and "shares the same code" in shared.text, shared.text)

        # 5) Non-AC area or generic single UI noun ("List") keeps legacy plain exclusion_reason compatibility
        imp_other = [
            {
                "id": "IMP-2",
                "area": "Nightly billing export",
                "component": "List",
                "route": "/billing",
                "covering_cases": [],
                "exclusion_reason": "Needs nightly job",
            }
        ]
        self.assertEqual(plan_lint.refusals(self._base_plan(acs=acs, impact_map_entries=imp_other), d), [])

    def test_nine_ac_fixture_prep_and_retest_fidelity_without_drift(self):
        """Done when #1 + Item 7: a 9-AC ticket with 5 approval-gated ACs extracts all 9 IDs in prep, plans to 9 ACs
        with original IDs and 5 pending approvals, and re-checks fidelity on --retest/--all even without drift."""
        from qa_sdet import inbox, jira

        self.config(jiraKeyPrefix="PROJ", jiraProject="PROJ", qaBaseUrl="https://qa.example", browser="chrome")
        (self.proj / "qa-rules.md").write_text(self.RULES)
        fields = {
            "summary": "Device group badge",
            "description": self.NINE_AC_DESCRIPTION,
            "issuetype": {"name": "Story"},
            "fixVersions": [],
            "labels": [],
            "components": [],
            "issuelinks": [],
        }

        def fake_acli(argv, timeout=30):
            payload = {"key": "PROJ-900", "fields": fields} if "view" in argv else {"comments": []}
            return mock.Mock(returncode=0, stdout=json.dumps(payload), stderr="")

        with (
            mock.patch.object(jira, "acli_path", return_value="/usr/bin/acli"),
            mock.patch.object(jira, "acli_run", side_effect=fake_acli),
        ):
            con = core.connect()
            try:
                bundle = inbox.prep(con, self.proj, ["PROJ-900"])
            finally:
                con.close()

        skel_t = bundle["plan_skeleton"]["tickets"][0]
        self.assertEqual(skel_t["source_ac_ids"], [f"AC-{n}" for n in range(1, 10)])
        self.assertEqual(len(skel_t["source_acs"]), 9)

        # Proper 9-AC plan preserving original IDs AC-1..AC-9, 5 approval-gated ACs as cases + pending approvals
        d = self.rundir("tickets/PROJ-900-device-group-badge")
        good_plan = {
            "kind": "plan",
            "tickets": [
                {
                    "key": "PROJ-900",
                    "summary": "Device group badge",
                    "overview": "Shows the device group badge across device screens.",
                    "source_snapshot": skel_t["source_snapshot"],
                    "source_ac_ids": skel_t["source_ac_ids"],
                    "source_acs": skel_t["source_acs"],
                    "acs": [
                        {"id": aid, "text": skel_t["source_acs"][aid], "route": "/devices"}
                        for aid in skel_t["source_ac_ids"]
                    ],
                }
            ],
            "cases": [
                {
                    "id": f"TC-{n}",
                    "ticket": "PROJ-900",
                    "ac": f"AC-{n}",
                    "title": f"Verify AC-{n}",
                    "route": "/devices",
                    "priority": "P1",
                    "steps": [f"Check AC-{n} on /devices"],
                    "expected": skel_t["source_acs"][f"AC-{n}"],
                }
                for n in range(1, 10)
            ],
            "approvals": {
                "reviewed": False,
                "items": [
                    {
                        "id": f"APR-{i}",
                        "kind": "target_scope" if ac_n == 7 else "data_change",
                        "summary": f"Approval for AC-{ac_n}",
                        "target": f"qa-sdet-device-{ac_n}",
                        "cases": [f"TC-{ac_n}"],
                        "parameters": {"cleanup": "restore original group"},
                        "rule": "approval-gated rule",
                        "status": "pending",
                    }
                    for i, ac_n in enumerate((5, 6, 7, 8, 9), 1)
                ],
            },
        }
        self.assertEqual(plan_lint.ac_fidelity_warnings(good_plan), [])
        self.assertEqual(plan_lint.uncovered_said(good_plan, good_plan["cases"], d), [])
        self.assertEqual(len(good_plan["tickets"][0]["acs"]), 9)
        self.assertEqual(len(good_plan["approvals"]["items"]), 5)

        # Item 7: existing tested folder that dropped 5 ACs (no drift, and no source_ac_ids stored in old plan.json)
        old_broken_plan = {
            "kind": "ticket",
            "tickets": [
                {
                    "key": "PROJ-900",
                    "summary": "Device group badge",
                    "source_snapshot": skel_t["source_snapshot"],  # identical snapshot -> drift == {}
                    "acs": [
                        {"id": f"AC-{n}", "text": skel_t["source_acs"][f"AC-{n}"], "route": "/devices"}
                        for n in range(1, 5)
                    ],
                }
            ],
            "cases": good_plan["cases"][:4],
            "approvals": {"reviewed": True, "items": []},
        }
        run_folder.plan(d).write_text(json.dumps(old_broken_plan))
        run_folder.run_file(d, "devices").write_text(
            json.dumps(
                {
                    "target": "/devices",
                    "status": "COMPLETED",
                    "build": "1.42",
                    "cases": [{"id": f"TC-{n}", "status": "PASS"} for n in range(1, 5)],
                }
            )
        )
        with (
            mock.patch.object(jira, "acli_path", return_value="/usr/bin/acli"),
            mock.patch.object(jira, "acli_run", side_effect=fake_acli),
        ):
            con = core.connect()
            try:
                retest_bundle = inbox.prep(con, self.proj, ["PROJ-900"])
            finally:
                con.close()

        self.assertEqual(retest_bundle["plan_state"]["drift"], {})  # no drift!
        fidelity = retest_bundle["plan_state"]["ac_fidelity"]
        self.assertIn("PROJ-900", fidelity)
        self.assertTrue(any("AC-5, AC-6, AC-7, AC-8, AC-9" in w for w in fidelity["PROJ-900"]), fidelity)


class IssueBAssumptionAndUnsourced(Base):
    """Issue B (B3, B6): dispatch refuses a case citing an open question with no assumption; lint warns on concrete
    values, ranges, formats or quoted error messages in `expected` not grounded in the ticket or a resolved question."""

    def _plan(self, cases, questions=(), acs=None):
        return {
            "kind": "ticket",
            "approvals": {"reviewed": True, "items": []},
            "tickets": [
                {
                    "key": "PROJ-810",
                    "summary": "Speed limit input validation",
                    "overview": "Users enter a speed limit on the zone form and save it.",
                    "acs": acs
                    or [
                        {
                            "id": "AC-1",
                            "text": "The speed limit field accepts valid values and saves them.",
                            "route": "/form",
                        }
                    ],
                }
            ],
            "cases": cases,
            "questions": list(questions),
        }

    def test_open_question_without_assumption_warns_and_refuses_dispatch(self):
        case = {
            "id": "TC-1",
            "ticket": "PROJ-810",
            "ac": "AC-1",
            "title": "Negative speed behavior",
            "route": "/form",
            "priority": "P1",
            "steps": ["Type -1", "Click Save"],
            "expected": "See Q1",
        }
        plan_no_a = self._plan([case], questions=[{"text": "Q1 [HIGH] Should -1 be rejected?"}])
        d = self.rundir("2026-12-08-PROJ-810", plan=plan_no_a)
        (ref,) = plan_lint.refusals(plan_no_a, d)
        self.assertEqual((ref.source, ref.cases), ("question", ("TC-1",)))
        self.assertIn("cites open Q1 which has no `assumption`", ref.text)
        lint = [i for i in plan_lint.read(plan_no_a, d) if i.source == "question"]
        self.assertEqual([(i.text, i.refuses) for i in lint], [(ref.text, True)])
        with self.assertRaises(core.BadInput):
            plan_lint.gate(plan_no_a, d, "ticket", ["TC-1"])

        # Adding an assumption on Q1 clears the refusal so the assumption acts as the run oracle
        plan_with_a = self._plan(
            [case],
            questions=[{"text": "Q1 [HIGH] Should -1 be rejected?", "assumption": "Reject negative values"}],
        )
        self.assertEqual(plan_lint.refusals(plan_with_a, d), [])
        plan_lint.gate(plan_with_a, d, "ticket", ["TC-1"])

    def test_unsourced_concrete_values_ranges_formats_and_errors_warn_only(self):
        for label, expected in (
            ("invented boundary", "Value 250 is rejected"),
            ("invented range", "Accepts values 1-50 and rejects anything higher"),
            ("invented format", "Timestamp displays in YYYY-MM-DD format"),
            ("invented error text", "Error 'Quota exceeds monthly allowance' is shown"),
            ("small limit with unit", "Field caps text at 5 characters"),
        ):
            with self.subTest(label=label):
                plan = self._plan(
                    [
                        {
                            "id": "TC-1",
                            "ticket": "PROJ-810",
                            "ac": "AC-1",
                            "title": "Check limit",
                            "route": "/form",
                            "priority": "P1",
                            "steps": ["Enter value", "Click Save"],
                            "expected": expected,
                        }
                    ]
                )
                d = self.rundir("2026-12-08-PROJ-810-u", plan=plan)
                warns = texts(plan_lint.quality_warnings(plan, d))
                self.assertTrue(any("states concrete value(s)" in w for w in warns), (label, warns))
                # Warning-only: never blocks dispatch
                self.assertEqual(plan_lint.refusals(plan, d), [])

        # Sourced values, BVA +-1 offsets, expected_source, (from code), and cited question assumptions stay clean
        ac_with_limit = [{"id": "AC-1", "text": "Speed limit accepts 0 to 130 and rejects higher.", "route": "/form"}]
        for label, case_extra, qs in (
            ("bva offset", {"expected": "131 is rejected"}, []),
            ("expected_source", {"expected": "Value 250 is rejected", "expected_source": "API spec v2"}, []),
            ("from code", {"expected": "Value 250 is rejected (from code)"}, []),
            (
                "question assumption",
                {"expected": "Value 250 is rejected; See Q1"},
                [{"text": "Q1 [HIGH] Upper bound?", "assumption": "Reject values above 250"}],
            ),
        ):
            with self.subTest(clean=label):
                case = {
                    "id": "TC-1",
                    "ticket": "PROJ-810",
                    "ac": "AC-1",
                    "title": "Check limit",
                    "route": "/form",
                    "priority": "P1",
                    "steps": ["Enter value", "Click Save"],
                    **case_extra,
                }
                plan = self._plan([case], questions=qs, acs=ac_with_limit)
                d = self.rundir("2026-12-08-PROJ-810-ok", plan=plan)
                warns = [w for w in texts(plan_lint.quality_warnings(plan, d)) if "concrete value" in w]
                self.assertEqual(warns, [], (label, warns))

    def test_plan_lint_and_approvals_agree_on_chained_writes_exports_and_quoted_titles(self):
        """Shared step-action classifier in approvals keeps plan_lint and approvals.case_is_read_only in lockstep."""

        cases = [
            {"id": "TC-1", "ticket": "PROJ-810", "ac": "AC-1", "title": "Chained", "route": "/a", "priority": "P1",
             "steps": ["Verify the list, then click Save"], "expected": "Saved"},
            {"id": "TC-2", "ticket": "PROJ-810", "ac": "AC-1", "title": "Export", "route": "/a", "priority": "P1",
             "steps": ["Export the active alarms CSV"], "expected": "CSV downloaded"},
            {"id": "TC-3", "ticket": "PROJ-810", "ac": "AC-1", "title": "Quoted", "route": "/a", "priority": "P1",
             "steps": ["View 'Update History' page"], "expected": "History shown"},
        ]  # fmt: skip
        plan = self._plan(cases)
        d = self.rundir("2026-12-08-PROJ-810-classifier", plan=plan)
        warns = plan_lint.approval_warnings(plan, d)
        self.assertEqual({i.cases for i in warns}, {("TC-1",), ("TC-2",)}, texts(warns))  # none of TC-3
        for cid in ("TC-1", "TC-2"):
            self.assertTrue(any(w.startswith(f"{cid}'s steps change data") for w in texts(warns)), texts(warns))
        self.assertFalse(approvals.case_is_read_only(cases[0]))
        self.assertFalse(approvals.case_is_read_only(cases[1]))
        self.assertTrue(approvals.case_is_read_only(cases[2]))
