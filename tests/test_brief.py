"""The explorer's brief (qa_sdet.brief), block by block: what a given case's tickets and page bring into it."""

import unittest
from pathlib import Path

import support  # noqa: F401  (puts lib/ on the path)

from qa_sdet import brief


def job(plan, given, page="/form"):
    """A ticket brief's job for `given` on `page`: only the fields the blocks under test read."""
    return brief.Job(
        con=None,
        cfg={},
        plan=plan,
        run=Path("/nonexistent"),
        order=brief.Order(),
        mode="ticket",
        page=page,
        routes=(page,),
        target="https://qa.example.com" + page,
        slug="form",
        used=[],
        run_id="ticket-form-20261209-0000",
        earlier=None,
        done={},
        given=given,
        held=[],
    )


class SharedCase(unittest.TestCase):
    """#197: a case shared by two tickets ("PROJ-1, PROJ-2") brings each ticket's ACs, test data and questions, as
    the report counts it for each (results.ticket_keys)."""

    PLAN = {
        "kind": "plan",
        "tickets": [
            {
                "key": "PROJ-1",
                "acs": [{"id": "AC-1", "text": "Saves 0-130"}],
                "plan": {"test_data": "Zone qa-sdet-zone-1 only"},
            },
            {
                "key": "PROJ-2",
                "acs": [{"id": "AC-1", "text": "Shows the limit"}],
                "plan": {"test_data": "Map qa-sdet-map-2"},
            },
            {"key": "PROJ-3", "acs": [{"id": "AC-1", "text": "Not this one"}], "plan": {"test_data": "Not this data"}},
        ],
        "questions": [
            {"text": "Q1 Is 0 a valid limit?", "ticket": "PROJ-1", "assumption": "0 is rejected"},
            {"text": "Q2 Which tenant?", "ticket": "PROJ-3", "assumption": "the first"},
        ],
    }
    CASE = {
        "id": "TC-1",
        "ticket": "PROJ-1, PROJ-2",
        "ac": "AC-1",
        "route": "/form",
        "title": "Limit",
        "steps": ["Open"],
    }

    def test_test_data_names_each_ticket_of_a_shared_case(self):
        said = "\n".join(brief._test_data(job(self.PLAN, [self.CASE])))
        self.assertIn("- PROJ-1: Zone qa-sdet-zone-1 only", said)
        self.assertIn("- PROJ-2: Map qa-sdet-map-2", said)
        self.assertNotIn("Not this data", said)

    def test_a_shared_case_gets_its_tickets_acs_and_open_questions(self):
        said = "\n".join(brief._brief_cases(job(self.PLAN, [self.CASE])))
        self.assertIn(
            "## Acceptance criteria your cases check\n- PROJ-1 AC-1: Saves 0-130\n- PROJ-2 AC-1: Shows the limit", said
        )
        self.assertNotIn("Not this one", said)
        self.assertIn("- Q1 Is 0 a valid limit?\n  Until answered, judge against: 0 is rejected", said)
        self.assertNotIn("Q2", said)

    def test_a_case_of_one_ticket_is_unchanged(self):
        said = "\n".join(brief._brief_cases(job(self.PLAN, [{**self.CASE, "ticket": "PROJ-1"}])))
        self.assertIn("## Acceptance criteria your cases check\n- PROJ-1 AC-1: Saves 0-130\n", said + "\n")
        self.assertNotIn("Shows the limit", said)  # PROJ-2's: not this case's ticket
        self.assertIn("Q1 Is 0 a valid limit?", said)


class QueryRoutedImpact(unittest.TestCase):
    """#199: on an app that routes by query, a page's Impact focus lists its own affected locations, never another
    query page's of the same path."""

    PLAN = {
        "kind": "plan",
        "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "Shows the limit"}]}],
        "cases": [
            {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/index.php?page=zones"},
            {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-1", "route": "/index.php?page=maps"},
        ],
        "impact_map": [
            {"id": "IMP-1", "route": "/index.php?page=zones", "area": "Zone list", "covering_cases": ["TC-1"]},
            {"id": "IMP-2", "route": "/index.php?page=maps", "area": "Map legend", "covering_cases": ["TC-2"]},
            {"id": "IMP-3", "route": "/index.php?page=maps", "area": "Map popup", "covering_cases": ["TC-2"]},
            {"id": "IMP-4", "route": "/index.php", "area": "Header", "covering_cases": []},  # no query: any page's
        ],
    }

    def ids(self, page, case):
        said = "\n".join(brief._brief_impact(job(self.PLAN, [self.PLAN["cases"][case]], page)))
        return [i for i in ("IMP-1", "IMP-2", "IMP-3", "IMP-4") if f"- {i} " in said]

    def test_each_query_page_lists_its_own_locations(self):
        self.assertEqual(self.ids("/index.php?page=maps", 1), ["IMP-2", "IMP-3", "IMP-4"])
        self.assertEqual(self.ids("/index.php?page=zones", 0), ["IMP-1", "IMP-4"])

    def test_the_component_profile_reads_the_page_alike(self):
        plan = {
            **self.PLAN,
            "impact_map": [{**x, "component": x["area"]} for x in self.PLAN["impact_map"][:3]],
            "source_analysis": {
                "components": [
                    {"component": "Zone list", "mechanics": ["zones render a limit"]},
                    {"component": "Map legend", "mechanics": ["maps render a legend"]},
                ]
            },
        }
        said = "\n".join(brief._brief_component_profile(job(plan, [], "/index.php?page=maps")))
        self.assertIn("Map legend", said)
        self.assertNotIn("Zone list", said)


if __name__ == "__main__":
    unittest.main()
