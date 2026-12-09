"""make test (tools/run_tests.py): each test file in its own process; a file that fails, breaks or has no test fails
the run."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "tools"))

import run_tests

PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"
FAILING = PASSING.replace("pass", "self.fail('planted failure')")


class Runner(unittest.TestCase):
    def run_files(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in files.items():
                Path(tmp, name).write_text(body)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run_tests.main(Path(tmp))
        return code, out.getvalue()

    def test_passing_files_pass_with_their_tests_counted(self):
        code, out = self.run_files({"test_a.py": PASSING, "test_b.py": PASSING})
        self.assertEqual(code, 0)
        self.assertIn("Ran 2 tests in 2 files", out)
        self.assertTrue(out.endswith("\nOK\n"), out)

    def test_a_file_that_fails_breaks_or_has_no_test_fails_the_run_and_is_shown(self):
        files = {"test_a.py": PASSING, "test_bad.py": FAILING, "test_broken.py": "import no_such_module\n"}
        code, out = self.run_files({**files, "test_empty.py": ""})
        self.assertEqual(code, 1)
        self.assertIn("planted failure", out)  # the failing file's own output
        self.assertIn("no_such_module", out)
        failed = out.rsplit("FAILED: ", 1)[1].split()
        self.assertEqual(sorted(failed), ["test_bad.py", "test_broken.py", "test_empty.py"])

    def test_per_test_runs_each_test_in_its_own_process_and_names_the_failing_one(self):
        both = PASSING + "\n    def test_bad(self):\n        self.fail('planted failure')\n"
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_two.py").write_text(both)
            Path(tmp, "test_other.py").write_text(FAILING)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run_tests.main(Path(tmp), "test_two.py", per_test=True)
        out = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("Ran 2 tests in 2 processes", out)  # test_other.py is not matched
        self.assertEqual(out.rsplit("FAILED: ", 1)[1].split(), ["test_two.T.test_bad"])


if __name__ == "__main__":
    unittest.main()
