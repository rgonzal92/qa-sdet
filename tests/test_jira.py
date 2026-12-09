"""jira: a ticket's ADF read as text."""

import unittest

import support  # noqa: F401  (puts lib/ on the path)

from qa_sdet import jira


def _cell(kind, text):
    para = {"type": "paragraph", "content": [{"type": "text", "text": text}] if text else []}
    return {"type": kind, "content": [para]}


def _row(kind, *texts):
    return {"type": "tableRow", "content": [_cell(kind, t) for t in texts]}


class AdfTable(unittest.TestCase):
    def test_an_empty_cell_keeps_its_place_in_the_row(self):
        """#218: an empty cell was dropped with its separator, so `45` read as the Before value."""
        table = {
            "type": "table",
            "content": [
                _row("tableHeader", "Field", "Before", "After"),
                _row("tableCell", "Speed limit", "", "45"),
                _row("tableCell", "Zone name", "North", ""),
            ],
        }
        self.assertEqual(
            jira.adf_text({"type": "doc", "content": [table]}),
            "Field | Before | After\nSpeed limit |  | 45\nZone name | North | ",
        )

    def test_an_empty_block_outside_a_table_is_still_dropped(self):
        doc = {"type": "doc", "content": [{"type": "paragraph", "content": []}, _cell("paragraph", "Saves 130")]}
        self.assertEqual(jira.adf_text(doc), "Saves 130")


if __name__ == "__main__":
    unittest.main()
