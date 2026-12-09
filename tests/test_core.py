"""core's bug references: which words in a case's `bug` name a bug."""

import unittest

from support import Base

from qa_sdet import core, results


class KeyShapedWords(unittest.TestCase):
    """#231: any `LETTERS-digits` word was read as a Jira key: HTTP-500, UTF-8, ISO-8601 and the plan's own AC-2."""

    def refs(self, text, projects=()):
        return [(r.kind, r.value) for r in core.bug_refs_in(text, projects)]

    def test_a_standards_or_the_plans_id_is_no_jira_key(self):
        for text in ("server answered HTTP-500", "name not UTF-8", "breaks AC-2", "see ISO-8601 date", "SHA-256 off",
                     "per RFC-3339", "TLS-1 refused", "CVE-2021 in the log", "TC-12", "UTC-5 clock"):  # fmt: skip
            with self.subTest(text=text):
                self.assertEqual(self.refs(text), [])
                self.assertFalse(results.names_bug(text, ()))

    def test_a_bug_named_beside_them_is_read_alone(self):
        self.assertEqual(
            self.refs("BUG-1 (server answers HTTP-500, body not UTF-8), PROJ-12"),
            [("draft", "BUG-1"), ("jira", "PROJ-12")],
        )

    def test_a_project_the_caller_knows_is_a_key_whatever_its_name(self):
        self.assertEqual(self.refs("TC-12", ("TC",)), [("jira", "TC-12")])
        self.assertEqual(self.refs("ISO-12 and AC-2", ("ISO",)), [("jira", "ISO-12")])

    def test_names_bug_with_the_callers_projects_takes_their_keys_only(self):
        self.assertTrue(results.names_bug("PROJ-12", {"PROJ"}))
        self.assertFalse(results.names_bug("OPS-12", {"PROJ"}))
        self.assertTrue(results.names_bug("OPS-12 and BUG-2", {"PROJ"}))  # a draft needs no project
        self.assertTrue(results.names_bug("TC-12", {"TC"}))
        self.assertEqual(results.case_bugs({"bug": "BUG-1, HTTP-500, PROJ-55"}, ()), {"BUG-1", "PROJ-55"})


class ConfigProjects(Base):
    """With no projects given, a key-shaped word is a key when the config names its project."""

    def test_the_config_names_the_project(self):
        self.config(jiraKeyPrefix="TC")
        self.assertEqual([r.value for r in core.bug_refs_in("TC-12, HTTP-500")], ["TC-12"])
        self.assertTrue(results.names_bug("TC-12"))
        self.config(jiraProject="proj")
        self.assertEqual(core.config_projects(), frozenset({"PROJ"}))
        self.assertEqual(core.bug_refs_in("TC-12"), ())
        self.assertFalse(results.names_bug("server answered HTTP-500"))
        self.assertTrue(results.names_bug("OPS-7"))  # any other key, as before


if __name__ == "__main__":
    unittest.main()
