"""Text made safe for Markdown (qa_sdet.md): what a table cell, a line and a paragraph show of the text put in them."""

import unittest

import support  # noqa: F401 - puts lib/ on sys.path

from qa_sdet import md


class Cell(unittest.TestCase):
    def test_an_entity_in_page_text_stays_visible(self):
        """#200: `&amp;` on the page is a double-encoding bug's evidence: rendered, it must read `&amp;`, not `&`."""
        self.assertEqual(md.cell("Label shows &amp; instead of &"), "Label shows &amp;amp; instead of &amp;")
        self.assertEqual(md.cell("&lt;b&gt; and &nbsp;"), "&amp;lt;b&amp;gt; and &amp;nbsp;")
        self.assertEqual(md.cell("a < b & c"), "a &lt; b &amp; c")  # each escaped once
        self.assertEqual(md.one_line("x &amp;\ny"), "x &amp;amp; y")
        self.assertEqual(md.paragraph("&copy; 2026"), "&amp;copy; 2026")
        self.assertEqual(md.heading("Fish &amp; chips #"), "Fish &amp;amp; chips \\#")

    def test_a_row_escapes_each_cell_but_a_raw_one(self):
        self.assertEqual(md.row("a & b", md.Raw("[x](y&z)")), "| a &amp; b | [x](y&z) |")


if __name__ == "__main__":
    unittest.main()
