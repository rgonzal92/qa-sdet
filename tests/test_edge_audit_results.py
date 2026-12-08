"""The edge-case audit's result-merging findings (F7): a newer build's result beats an older build's, an older build's
result in a sibling run file is marked kept, and run files are read in the order they were dispatched."""

import os
import time
import unittest

from support import PLAN1, Base, cli

from qa_sdet import results, run_folder


def run(build, *cases, run_id="", target="/form"):
    return {"run_id": run_id, "build": build, "target": target, "status": "completed", "cases": list(cases)}


def case(cid, status):
    return {"id": cid, "status": status, "actual": "seen"}


def merged(*runs):
    return {c["id"]: c for c in results.merged_cases(PLAN1, list(runs))}


class NewerBuild(unittest.TestCase):
    def test_a_newer_builds_pass_beats_an_older_builds_fail(self):
        got = merged(
            ("run-old.json", run("1.42", case("TC-1", "FAIL"))), ("run-new.json", run("1.43", case("TC-1", "PASS")))
        )
        self.assertEqual(got["TC-1"]["status"], "PASS")

    def test_on_one_build_a_fail_still_beats_a_pass(self):
        got = merged(
            ("run-a.json", run("1.43", case("TC-1", "FAIL"))), ("run-b.json", run("1.43", case("TC-1", "PASS")))
        )
        self.assertEqual(got["TC-1"]["status"], "FAIL")

    def test_a_newer_builds_block_still_beats_an_older_pass(self):  # the existing `since` rule
        got = merged(
            ("run-a.json", run("1.42", case("TC-1", "PASS"))), ("run-b.json", run("1.43", case("TC-1", "BLOCKED")))
        )
        self.assertEqual(got["TC-1"]["status"], "BLOCKED")

    def test_an_older_builds_fail_in_a_sibling_file_is_kept(self):
        got = merged(
            ("run-list.json", run("1.42", case("TC-2", "FAIL"), target="/list")),
            ("run-form.json", run("1.43", case("TC-1", "PASS"))),
        )
        self.assertEqual(
            (got["TC-2"]["status"], got["TC-2"].get("kept"), got["TC-2"].get("build")), ("FAIL", True, "1.42")
        )


class Order(Base):
    def test_run_files_are_read_in_dispatch_order_not_mtime(self):
        """Touching an older run file (an editor, a copy) made it the newest, and its build the folder's."""
        d = self.rundir(
            "tickets/PROJ-1-form",
            plan=PLAN1,
            runs=[
                ("form", run("1.43", case("TC-1", "PASS"), run_id="ticket-form-20261207-1000")),
                ("list", run("1.42", case("TC-2", "PASS"), run_id="ticket-list-20261206-1000", target="/list")),
            ],
        )
        self.assertEqual(results.now_build(results.load_run(d).runs), "1.43")
        now = time.time()
        os.utime(run_folder.run_file(d, "list"), (now, now))
        self.assertEqual(results.now_build(results.load_run(d).runs), "1.43")


class Rendered(Base):
    def test_a_kept_result_says_its_build_in_the_report_and_not_in_jira(self):
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        d = self.rundir(
            "tickets/PROJ-1-form",
            plan=PLAN1,
            runs=[
                ("list", run("1.42", case("TC-2", "FAIL"), run_id="ticket-list-20261206-1000", target="/list")),
                ("form", run("1.43", case("TC-1", "PASS"), run_id="ticket-form-20261207-1000")),
            ],
        )
        code, _, err = cli("report", str(d))
        self.assertIn(code, (0, 1), err)
        self.assertIn("build 1.42", (d / "REPORT.md").read_text())
        jira_md = (d / "JIRA.md").read_text()
        self.assertTrue(jira_md.startswith("**QA Status: FAIL** ❌\n"), jira_md)
        self.assertNotIn("1.42", jira_md)
        self.assertNotIn("1.43", jira_md)


if __name__ == "__main__":
    unittest.main()
