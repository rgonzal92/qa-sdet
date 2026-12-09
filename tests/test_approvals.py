"""A plan's run approvals (qa_sdet.approvals): the needed approvals planning records and the user's decision on each,
read without raising, and what they say for one dispatch's given cases (`for_cases`): the gate's refusals and the
brief's MAY CHANGE, APPROVED SCOPE and DECLINED APPROVALS lines, one scoping rule for all four."""

import ast
import unittest

from support import ROOT

from qa_sdet import approvals


def item(id, kind="data_change", status="approved", cases=(), **kw):
    return {"id": id, "kind": kind, "summary": f"{id} act", "target": "t", "cases": list(cases), "parameters": {},
            "status": status} | kw  # fmt: skip


def plan(*items, reviewed=True, **rest):
    return {"kind": "ticket", "approvals": {"reviewed": reviewed, "items": list(items)}, **rest}


class ForCases(unittest.TestCase):
    """approvals.for_cases: an item covers a dispatch when it names one of its given cases or names none."""

    PLAN = plan(
        item("A1", cases=["TC-1"]),  # a write of TC-1
        item("A2", cases=["TC-2"]),  # a write of another case
        item("A3", "operational", cases=[]),  # names no case: every dispatch
        item("A4", "target_scope", cases=["TC-1"]),  # read only
        item("A5", status="declined", cases=["TC-1"]),
        item("A6", status="declined", cases=["TC-2"]),
        item("A7", status="pending", cases=["TC-2"]),
        item("A8", cases=["TC-3"], target=""),  # approved, no target
        item("A9", cases=["TC-3"], parameters={"window": "TBD"}),  # approved, a placeholder parameter
        may_change=["create a note", "create a note", "none", 7],  # legacy lines name no case
    )

    def test_one_rule_scopes_refusals_writes_scope_and_declined(self):
        legacy = "create a note"
        a = lambda n: f"A{n} act (target: t)"
        refused = {
            7: "A7 (A7 act) is pending: ask the user to approve or decline it",
            8: "A8 (A8 act) is approved with no `target`: name what it acts on",
            9: "A9 (A9 act) is approved with no value for window: ask the user for it",
        }
        for given, want in (
            (["TC-1"], ([], [legacy, a(1), a(3)], [a(4)], [f"TC-1: {a(5)}"])),
            (["TC-2"], ([refused[7]], [legacy, a(2), a(3)], [], [f"TC-2: {a(6)}"])),
            (["TC-3"], ([refused[8], refused[9]], [legacy, a(3), "A8 act", "A9 act (target: t; window: TBD)"], [], [])),
            (["TC-1", "TC-2"], ([refused[7]], [legacy, a(1), a(2), a(3)], [a(4)], [f"TC-1: {a(5)}", f"TC-2: {a(6)}"])),
            ([], ([], [legacy, a(3)], [], [])),  # every case held: the items naming none
            (
                None,  # the whole plan: the plan lint and the handoff
                (
                    list(refused.values()),
                    [legacy, a(1), a(2), a(3), "A8 act", "A9 act (target: t; window: TBD)"],
                    [a(4)],
                    [f"TC-1: {a(5)}", f"TC-2: {a(6)}"],
                ),
            ),
        ):
            with self.subTest(given=given):
                s = approvals.for_cases(self.PLAN, given)
                said = [r.text for r in s.refusals]
                self.assertEqual((said, s.may_change, s.scope, s.declined), want)
                self.assertTrue(all(r.refuses and r.source == "approval" for r in s.refusals), s.refusals)

    def test_the_plans_own_refusals_reach_every_dispatch(self):
        for p, want in (
            ({"kind": "ticket"}, ["`approvals` is missing"]),
            (plan(reviewed=False), ["`approvals.reviewed` is not true"]),
            (plan(item("A1", status="pending", cases=["TC-2"]), reviewed=False), ["`approvals.reviewed` is not true"]),
            (plan(item("A1", status="ok", cases=["TC-1"])), ["A1 (A1 act) is ok: ask the user"]),
        ):
            with self.subTest(want=want):
                said = [r.text for r in approvals.for_cases(p, ["TC-1"]).refusals]
                self.assertEqual(len(said), len(want), said)
                self.assertTrue(all(r.startswith(w) for r, w in zip(said, want, strict=True)), said)

    def test_the_plan_lint_leaves_out_only_the_decisions_the_run_asks_for(self):
        """#163: decided by condition where the refusal is worded, never by its words: `reviewed: false` and a
        `pending` item; an unreadable `reviewed` and any other undecided status still refuse at write."""
        items = (item("A1", status="pending", cases=["TC-1"]), item("A2", status="maybe", cases=["TC-2"]),
                 item("A3", cases=["TC-3"], target=""))  # fmt: skip
        whole = lambda p: [r.text for r in approvals.for_cases(p, None).refusals]
        p = plan(*items, reviewed=False)
        self.assertEqual([r.text for r in approvals.standing_refusals(p)], whole(p)[2:])  # not unreviewed, nor A1
        p = plan(*items, reviewed="yes")
        self.assertEqual([r.text for r in approvals.standing_refusals(p)], [whole(p)[0], *whole(p)[2:]])
        (missing,) = approvals.standing_refusals({"kind": "ticket"})
        self.assertTrue(missing.text.startswith("`approvals` is missing"), missing.text)

    def test_a_long_target_or_parameter_is_not_cut_away(self):
        long = "x" * 250
        p = plan(item("A1", target=long, parameters={"cleanup": "reload " + long}))
        (line,) = approvals.for_cases(p, None).may_change
        self.assertIn(long, line)
        self.assertIn("cleanup: reload", line)

    def test_the_cap_counts_approved_lines_too(self):
        p = plan(*[item(f"A{n}") for n in range(15)], may_change=[f"line {n}" for n in range(10)])
        self.assertEqual(approvals.may_change_cut(p), (5, 0))
        self.assertEqual(len(approvals.for_cases(p, None).may_change), approvals.MAY_CHANGE_LINES)

    def test_a_may_change_that_is_not_plain_lines_is_unreadable(self):
        for v, bad in ((None, False), ([], False), (["a"], False), ("a", True), (["none"], True), ({"a": 1}, True)):
            with self.subTest(v=v):
                self.assertIs(approvals.may_change_unreadable({"may_change": v}), bad)


class Read(unittest.TestCase):
    """approvals.read: the block as planning wrote it, never raising (the plan lint and the handoff list every item)."""

    def test_a_valid_block_is_read_field_by_field(self):
        a = approvals.read(plan(item("APR-1", cases=["TC-1"], parameters={"cleanup": "reload"})))
        self.assertEqual((a.present, a.reviewed, a.malformed), (True, True, []))
        (i,) = a.items
        self.assertEqual((i.id, i.kind, i.status, i.cases), ("APR-1", "data_change", "approved", ["TC-1"]))
        self.assertEqual((i.parameters, i.missing_params), ({"cleanup": "reload"}, []))

    def test_no_block_is_absent_not_malformed(self):
        a = approvals.read({"kind": "ticket"})
        self.assertEqual((a.present, a.reviewed, a.items, a.malformed), (False, None, [], []))

    def test_malformed_json_never_raises_and_is_named(self):
        for bad, said in (
            ([], "`approvals` must be an object"),
            ({"reviewed": "yes", "items": []}, "`approvals.reviewed`"),
            ({"reviewed": True, "items": {}}, "`approvals.items`"),
            ({"reviewed": True, "items": ["x"]}, "item 1"),
            ({"reviewed": True, "items": [item("A1", kind="write")]}, "`kind`"),
            ({"reviewed": True, "items": [item("A1", status="ok")]}, "`status`"),
            ({"reviewed": True, "items": [item("A1") | {"cases": "TC-1"}]}, "`cases`"),
            ({"reviewed": True, "items": [item("A1", parameters=["x"])]}, "`parameters`"),
        ):
            with self.subTest(said):
                a = approvals.read({"approvals": bad})
                self.assertTrue(any(said in m for m in a.malformed), a.malformed)

    def test_blank_and_placeholder_parameters_are_missing(self):
        params = {"window": "", "baseline": "TBD", "device": "?", "cleanup": "<how>", "target": "zone 10"}
        (i,) = approvals.read(plan(item("A1", parameters=params))).items
        self.assertEqual(i.missing_params, ["window", "baseline", "device", "cleanup"])

        for bad in (
            {"cases": "TC-2"},
            {"cases": [None]},
            {"cases": [["TC-2"]]},
            {"cases": ["TC-2", ""]},
            {"routes": "/list"},
            {"routes": [None]},
            {"routes": [["/list"]]},
        ):
            with self.subTest(bad=bad):
                p = plan(item("APR-1", target="zone 12", cases=[]) | bad)
                scoped = approvals.for_cases(p, ["TC-1"], ["/form"])
                self.assertEqual(scoped.may_change, [], bad)
                (bad_scope,) = scoped.refusals  # the item covers nothing: its refusal is the plan's own
                self.assertEqual((bad_scope.cases, bad_scope.refuses), ((), True))
                self.assertIn("malformed", bad_scope.text)
                self.assertTrue(approvals.read(p).malformed, bad)

    def test_an_item_without_an_id_gets_its_place(self):
        raw = item("A1")
        del raw["id"]
        (i,) = approvals.read(plan(item("APR-7"), raw)).items[1:]
        self.assertEqual(i.id, "APR-2")


class Targets(unittest.TestCase):
    """approvals.is_placeholder and is_vague_target. Found live: approved items with the target `TBD` or `One approved
    QA receiver` passed the dispatch gate, and their runs ended BLOCKED."""

    BLANK = (
        *("", "TBD", "?", "<device>", "none", "N/A", "na", "to be confirmed", "unknown", " Fill in "),
        # #238: the blank spellings that passed as filled values
        *("TBD.", "TBD - ask user", "tbc: the lead decides", "[window]", "{window}", "-", "—", "...", "…", "n.a."),
    )

    def test_a_blank_or_placeholder_value_is_missing_as_a_target_or_a_parameter(self):
        for v in self.BLANK:
            with self.subTest(v=v):
                self.assertTrue(approvals.is_placeholder(v))
                (i,) = approvals.read(plan(item("A1", parameters={"window": v}))).items
                self.assertEqual(i.missing_params, ["window"])
        (said,) = approvals.for_cases(
            plan(item("A1", cases=["TC-1"], parameters={"cleanup": "TBD."})), ["TC-1"]
        ).refusals
        self.assertEqual(said.text, "A1 (A1 act) is approved with no value for cleanup: ask the user for it")
        for v in (
            *("zone 10", "t", "reload", "nonexistent", "nab", "none needed after a reload", "10:00-10:30"),
            "[REDACTED]",  # a value the scrub masked is filled: plan_file.read gives the gate its scrubbed copy
            "tbdx",
        ):
            with self.subTest(v=v):
                self.assertFalse(approvals.is_placeholder(v))

    def test_an_approved_placeholder_target_is_refused_and_a_declined_one_is_not(self):
        for v in self.BLANK[1:]:
            with self.subTest(v=v):
                (said,) = approvals.for_cases(plan(item("A1", cases=["TC-1"], target=v)), ["TC-1"]).refusals
                self.assertEqual(said.cases, ("TC-1",))
                self.assertTrue(said.text.startswith("A1 (A1 act) is approved with placeholder `target`"), said)
        (said,) = approvals.for_cases(plan(item("A1", cases=["TC-1"], target="")), ["TC-1"]).refusals
        self.assertEqual(said.text, "A1 (A1 act) is approved with no `target`: name what it acts on")  # as before
        declined = plan(item("A1", status="declined", cases=["TC-1"], target="TBD"))
        self.assertEqual(approvals.for_cases(declined, ["TC-1"]).refusals, [])

    def test_a_target_that_picks_a_record_by_kind_alone_is_vague(self):
        for t in (
            "One approved QA receiver",
            "Any enabled alarm definition",
            "One existing ungrouped/standalone signal",
            "An existing device",
            "First available schedule",
            "Any receiver",
            "One receiver",
        ):
            with self.subTest(t=t):
                self.assertTrue(approvals.is_vague_target(t))
        for t in (
            "zone qa-sdet-zone-10",
            "device D-2",
            "Zone 7",
            "receiver 'North Primary'",
            "/receivers",
            "t",
            "y",
            "",
            "TBD",
            "a device",  # an article alone is how a planner names one record
            "another device",
        ):
            with self.subTest(t=t):
                self.assertFalse(approvals.is_vague_target(t))
        self.assertEqual(approvals.for_cases(plan(item("A1", target="One receiver")), None).refusals, [])  # a warning


class StepClassifier(unittest.TestCase):
    """Shared step-action classifier (`step_acts`, `case_is_read_only`, `is_read_only_target_scope`) used by both
    approvals and plan_lint so the two never disagree."""

    def test_case_is_read_only_handles_chained_writes_exports_and_quoted_titles(self):
        for steps, want in (
            (["Verify the list, then click Save"], False),
            (["Export the active alarms CSV"], False),
            (["Verify row exists, then click 'Edit' button"], False),  # edit mode entered and never cancelled
            (["Open the edit form", "Type 5 in Speed limit", "Click Cancel"], True),  # cancelled: free like a read
            (["Click 'Edit' button", "Verify the dialog title", "Close the dialog without saving"], True),
            (["Click 'Add schedule'", "Verify the dialog opens", "Press Escape"], True),
            (["Open the edit form", "Type 5 in Speed limit", "Click Save"], False),
            (["View 'Update History' page"], True),
            (["Select 'Time Sync' in Mode dropdown"], True),
            (["Verify Save button is disabled"], True),
            (["Toggle quick filter", "Observe Export button stays hidden"], True),
        ):
            with self.subTest(steps=steps):
                self.assertIs(approvals.case_is_read_only({"steps": steps}), want, steps)
        self.assertFalse(
            approvals.case_is_read_only({"steps": ["Open the list"], "prerequisites": "Setup: create record qa-sdet-1"})
        )
        self.assertTrue(
            approvals.case_is_read_only({"steps": ["Open the list"], "prerequisites": "Setup: zone qa-sdet-1 exists"})
        )

    # one step -> its change cue (write_cue), '' for none. #173's missed changes and #178's false ones in one table, so
    # the patterns are tuned against both lists at once (ADR 0007: reads are free, a change needs an approved line)
    CUES = (
        # #173: a device command or a control-mode change (GLOSSARY, Live device effect: windows.is_live_device_effect)
        ("Set the controller to flash mode", "set the controller to flash mode"),
        ("Put the controller into manual mode", "put the controller into manual mode"),
        ("Send a quick command to controller qa-sdet-1", "send a quick command"),
        ("Download the database to the controller", "download the database to the controller"),
        ("Push the timing plan to the controller", "push the timing plan to the controller"),
        ("Issue a device command to the controller", "issue a device command"),
        ("Click 'Reboot' on device qa-sdet-1", "reboot"),
        ("Open device qa-sdet-1 and set it to flash mode", "set it to flash mode"),
        # #173: a change chained after an assertion, by any press verb or sentence break
        ("Verify the status, then press Save", "save"),
        ("Verify the status, then tap Save", "save"),
        ("Verify the status, then select Delete", "delete"),
        ("Verify the status, then hit Save", "save"),
        ("Verify the status and choose Delete", "delete"),
        ("Verify the row exists. Delete it", "delete"),
        ("Verify the form: click Save", "save"),
        ("Verify the list, then click Save", "save"),
        ("Verify the list; delete row 2", "delete"),
        # ... and what a read-only clause must not hide
        ("Filter by status and delete the first row", "delete"),
        ("Delete record 'Old zone'", "delete"),
        ("Click the button named 'Delete'", "delete"),
        ("Export the active alarms CSV", "export"),
        ("Add a zone named qa-sdet-zone-1", "add a zone"),
        ("Add schedule and save", "add schedule and save"),
        ("Export column data to CSV", "export"),
        ("Open /zones/import", "import"),  # recorded plans': choosing a file there saves the rows
        ("Open the zone import page", "import"),
        # #178: a read: a filter, a column, a tab, a search term, a route and a record's name are no verbs
        ("Add a filter for status and verify the list", ""),
        ("Add the 'Status' column via column chooser", ""),
        ("Click the Export tab", ""),
        ("Search for 'delete'", ""),
        ("Navigate to /devices/edit/7 and verify the fields are read-only", ""),
        ("Click the device name 'Reset Test Unit'", ""),
        ("Open device qa-sdet-1", ""),
        ("Open record qa-sdet-1", ""),
        ("Open report qa-sdet-weekly", ""),
        ("Open zone 7", ""),
        # ... and a read that names a mode, a device or a command
        ("Verify the controller shows flash mode", ""),
        ("Click the Manual mode tab", ""),
        ("Filter by control mode", ""),
        ("Sort by name", ""),
        ("Verify the label reads: Save changes", ""),
        ("Verify the toast says 'Saved'. Save button is disabled", ""),
        ("Open the device's command history", ""),
        ("Open the tasks due during the test window", ""),
        ("Run the search in the test tenant", ""),
        ("View 'Update History' page", ""),
        ("Select 'Time Sync' in Mode dropdown", ""),
        ("Verify Save button is disabled", ""),
    )

    def test_a_change_is_named_and_a_read_is_none(self):
        for step, cue in self.CUES:
            with self.subTest(step):
                self.assertEqual(approvals.write_cue([step]), cue)
                self.assertIs(approvals.case_is_read_only({"steps": [step]}), not cue)

    def test_is_read_only_target_scope_never_drops_chained_write_or_export_and_drops_quoted_view(self):
        cases = [
            {"id": "TC-1", "route": "/a", "steps": ["Verify the list, then click Save"]},
            {"id": "TC-2", "route": "/a", "steps": ["Export the active alarms CSV"]},
            {"id": "TC-3", "route": "/a", "steps": ["View 'Update History' page"]},
        ]
        p = plan(
            item("A1", kind="target_scope", status="pending", cases=["TC-1"]),
            item("A2", kind="target_scope", status="pending", cases=["TC-2"]),
            item("A3", kind="target_scope", status="pending", cases=["TC-3"]),
            cases=cases,
        )
        scoped = approvals.for_cases(p, ["TC-1", "TC-2", "TC-3"])
        self.assertEqual([i.id for i in scoped.dropped], ["A3"])
        self.assertEqual([r.cases for r in scoped.refusals], [("TC-1",), ("TC-2",)])  # A1 and A2; A3 dropped


class OneReader(unittest.TestCase):
    def test_only_approvals_spells_the_plans_approvals_key(self):
        """#64: plan.json's `approvals` is read in one module, so the gate and the brief can't scope it two ways."""
        for f in sorted((ROOT / "lib/qa_sdet").glob("*.py")):
            if f.stem == "approvals":
                continue
            tree = ast.parse(f.read_text(encoding="utf-8"))
            said = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == "approvals"]
            self.assertEqual(said, [], f"{f.name} spells plan.json's `approvals` key: read it through approvals")


if __name__ == "__main__":
    unittest.main()
