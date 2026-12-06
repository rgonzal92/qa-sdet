"""A plan's run approvals (workspace.plan_approvals): the needed approvals planning records and the user's decision on
each, read without raising, and the lines the brief passes on from them."""

import unittest

import support  # noqa: F401  (puts lib/ on the path)

from qa_sdet import workspace


def item(**kw):
    base = {
        "id": "APR-1",
        "kind": "data_change",
        "summary": "Create and delete zone qa-sdet-zone-10",
        "target": "zone qa-sdet-zone-10 (tenant North)",
        "cases": ["TC-1"],
        "parameters": {"cleanup": "delete via UI and reload"},
        "rule": "Temporary fixture rule",
        "status": "approved",
    }
    return {**base, **kw}


def plan(*items, reviewed=True, **rest):
    return {"kind": "ticket", "approvals": {"reviewed": reviewed, "items": list(items)}, **rest}


class Read(unittest.TestCase):
    def test_a_valid_block_is_read_field_by_field(self):
        a = workspace.plan_approvals(plan(item()))
        self.assertTrue(a.present)
        self.assertIs(a.reviewed, True)
        self.assertEqual(a.malformed, [])
        (i,) = a.items
        self.assertEqual((i.id, i.kind, i.status, i.cases), ("APR-1", "data_change", "approved", ["TC-1"]))
        self.assertEqual(i.parameters, {"cleanup": "delete via UI and reload"})
        self.assertEqual(i.missing_params, [])

    def test_no_block_is_absent_not_malformed(self):
        a = workspace.plan_approvals({"kind": "ticket"})
        self.assertFalse(a.present)
        self.assertIsNone(a.reviewed)
        self.assertEqual((a.items, a.malformed), ([], []))

    def test_malformed_json_never_raises_and_is_named(self):
        for bad, said in (
            ([], "`approvals` must be an object"),
            ({"reviewed": "yes", "items": []}, "`approvals.reviewed`"),
            ({"reviewed": True, "items": {}}, "`approvals.items`"),
            ({"reviewed": True, "items": ["x"]}, "item 1"),
            ({"reviewed": True, "items": [item(kind="write")]}, "`kind`"),
            ({"reviewed": True, "items": [item(status="ok")]}, "`status`"),
            ({"reviewed": True, "items": [item(cases="TC-1")]}, "`cases`"),
            ({"reviewed": True, "items": [item(parameters=["x"])]}, "`parameters`"),
        ):
            with self.subTest(said):
                a = workspace.plan_approvals({"approvals": bad})
                self.assertTrue(any(said in m for m in a.malformed), a.malformed)

    def test_blank_and_placeholder_parameters_are_missing(self):
        params = {"window": "", "baseline": "TBD", "device": "?", "cleanup": "<how>", "target": "zone 10"}
        (i,) = workspace.plan_approvals(plan(item(parameters=params))).items
        self.assertEqual(i.missing_params, ["window", "baseline", "device", "cleanup"])

    def test_an_item_without_an_id_gets_its_place(self):
        raw = item()
        del raw["id"]
        (i,) = workspace.plan_approvals(plan(item(id="APR-7"), raw)).items[1:]
        self.assertEqual(i.id, "APR-2")


class Lines(unittest.TestCase):
    def test_approved_writes_join_the_legacy_may_change_lines_once(self):
        p = plan(
            item(),
            item(id="APR-2", kind="operational", summary="Send one test command", parameters={"window": "10:00"}),
            item(id="APR-3", kind="target_scope", summary="Read device D-2", parameters={}),
            item(id="APR-4", summary="Delete all zones", status="declined"),
            item(id="APR-5", summary="Edit group", status="pending"),
            may_change=["create a note named qa-sdet-note-1", "create a note named qa-sdet-note-1"],
        )
        lines, malformed = workspace.may_change(p)
        self.assertFalse(malformed)
        self.assertEqual(
            lines,
            [
                "create a note named qa-sdet-note-1",
                "Create and delete zone qa-sdet-zone-10 (target: zone qa-sdet-zone-10 (tenant North); cleanup: delete "
                "via UI and reload; rule: Temporary fixture rule)",
                "Send one test command (target: zone qa-sdet-zone-10 (tenant North); window: 10:00; rule: Temporary "
                "fixture rule)",
            ],
        )
        self.assertEqual(workspace.approved_scope(p), ["Read device D-2 (target: zone qa-sdet-zone-10 (tenant North); "
                                                       "rule: Temporary fixture rule)"])  # fmt: skip
        self.assertEqual(len(workspace.declined_approvals(p)), 1)
        self.assertIn("Delete all zones", workspace.declined_approvals(p)[0])

    def test_target_scope_alone_changes_nothing(self):
        p = plan(item(kind="target_scope"))
        self.assertEqual(workspace.may_change(p), ([], False))
        self.assertEqual(len(workspace.approved_scope(p)), 1)

    def test_a_long_target_or_parameter_is_not_cut_away(self):
        long = "x" * 250
        (line,) = workspace.may_change(plan(item(target=long, parameters={"cleanup": "reload " + long})))[0]
        self.assertIn(long, line)
        self.assertIn("cleanup: reload", line)

    def test_declined_lines_are_those_of_the_given_cases(self):
        p = plan(item(status="declined", cases=["TC-1"]), item(id="APR-2", status="declined", cases=["TC-2"]))
        self.assertEqual(len(workspace.declined_approvals(p, ["TC-2"])), 1)
        self.assertIn("TC-2", workspace.declined_approvals(p, ["TC-2"])[0])

    def test_the_cut_counts_approved_lines_too(self):
        items = [item(id=f"APR-{n}", summary=f"change {n}") for n in range(15)]
        p = plan(*items, may_change=[f"line {n}" for n in range(10)])
        self.assertEqual(workspace.may_change_cut(p), (5, 0))
        self.assertEqual(len(workspace.may_change(p)[0]), workspace.MAY_CHANGE_LINES)


if __name__ == "__main__":
    unittest.main()
