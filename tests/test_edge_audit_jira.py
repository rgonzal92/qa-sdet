"""The edge-case audit's Jira findings (F5: exit-0 soft errors; bug-sync of REGRESSED and FIXED bugs): one failing
test per bug."""

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import test_bugs
import test_code_audit_jira
from test_inbox import acli as prep_acli

from support import Base, MemBase, cli, core, done, fake_acli, run

from qa_sdet import bug_ticket, ingest, jira

ERROR_ENVELOPE = {"errorMessages": ["Issue PROJ-99 does not exist or you do not have permission to see it."]}


class SubmitSoftError(test_code_audit_jira.Staged):
    def submit(self, answers, **kw):
        out = self.stage(**kw)
        replies = iter(answers)
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch("subprocess.run", side_effect=lambda argv, **_: next(replies)),
        ):
            try:
                return out, bug_ticket.submit_ticket(self.proj, out["staged"], out["approval_hash"])
            except core.BadInput as e:
                return out, str(e)

    def test_an_exit_0_error_envelope_naming_another_key_is_no_created_ticket(self):
        """acli can exit 0 with Jira's error JSON; its message may name another ticket (PROJ-99), which the text
        fallback took for the new key: the staged file was marked submitted and memory FILED as PROJ-99."""
        out, said = self.submit([subprocess.CompletedProcess([], 0, json.dumps(ERROR_ENVELOPE), "")], bug_hash="")
        self.assertIsInstance(said, str)
        self.assertIn("does not exist", said)
        self.assertFalse(json.loads(Path(out["staged"]).read_text()).get("submitted_key"))

    def test_a_json_answer_with_no_key_is_never_read_as_text(self):
        """A JSON answer that holds no `key` but quotes one in a message names no new ticket."""
        out, said = self.submit([subprocess.CompletedProcess([], 0, json.dumps({"message": "see PROJ-99"}), "")])
        self.assertIsInstance(said, str)
        self.assertFalse(json.loads(Path(out["staged"]).read_text()).get("submitted_key"))

    def test_a_story_link_answered_with_an_error_envelope_is_not_linked(self):
        _, said = self.submit(
            [
                subprocess.CompletedProcess([], 0, json.dumps({"key": "PROJ-42"}), ""),
                subprocess.CompletedProcess([], 0, json.dumps({"errorMessages": ["No link type named Blocks"]}), ""),
            ],
            link="PROJ-1",
        )
        self.assertEqual(said["key"], "PROJ-42")
        self.assertIn("failed", said["link"])
        self.assertIn("No link type", said["link"])


class TicketViewSoftError(Base):
    def test_an_exit_0_error_envelope_is_the_tickets_error_not_its_fingerprint(self):
        """jira.tickets fingerprinted the blank fields of an exit-0 error envelope into source_snapshot."""
        with fake_acli(prep_acli({"PROJ-1": done(0, out=json.dumps(ERROR_ENVELOPE))})):
            got, signed_out = jira.tickets("/usr/bin/acli", ["PROJ-1"], "")
        self.assertEqual(signed_out, "")
        self.assertIn("does not exist", got[0].get("error", ""))
        self.assertNotIn("source_snapshot", got[0])


class BugSyncSoftError(MemBase):
    add_bug = test_bugs.BugSync.add_bug

    def test_an_error_envelope_with_an_empty_item_list_is_an_error(self):
        self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-10")
        code, _, err = cli("bug-sync", stdin=json.dumps({"issues": [], **ERROR_ENVELOPE}))
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)

    def test_reopened_fixed_and_regressed_bugs_are_filed_again(self):
        """sync_jql read FILED bugs only: a FIXED bug reopened in Jira, or a REGRESSED one whose ticket was reopened,
        never left its status. Both are FILED again while Jira says open; a FILED one then closes as before."""
        h_fixed = self.add_bug("/form", "speed 131 saved", "FIXED", "PROJ-10")
        h_back = self.add_bug("/list", "header align", "REGRESSED", "PROJ-11")
        h_still = self.add_bug("/map", "zoom drift", "REGRESSED", "PROJ-12")
        code, jql, _ = cli("bug-sync", "--jql")
        self.assertEqual(jql.strip(), "key in (PROJ-10, PROJ-11, PROJ-12)")
        opened = {"name": "Reopened", "statusCategory": {"key": "indeterminate"}}
        closed = {"name": "Done", "statusCategory": {"key": "done"}}
        payload = [
            {"key": "PROJ-10", "fields": {"status": opened}},
            {"key": "PROJ-11", "fields": {"status": opened}},
            {"key": "PROJ-12", "fields": {"status": closed, "resolution": {"name": "Fixed"}}},
        ]
        code, out, err = cli("bug-sync", stdin=json.dumps(payload))
        self.assertEqual((code, err), (0, ""))
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual(statuses[h_fixed], "FILED")
        self.assertEqual(statuses[h_back], "FILED")
        self.assertEqual(statuses[h_still], "REGRESSED")  # Jira not reopened yet: QA's regression stands
        self.assertIn("PROJ-10", out)
        payload = [{"key": "PROJ-11", "fields": {"status": closed, "resolution": {"name": "Fixed"}}}]
        self.assertEqual(cli("bug-sync", stdin=json.dumps(payload))[0], 0)
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h_back,)).fetchone()[0], "FIXED")


class InboxBugSyncSoftError(Base):
    def test_a_soft_error_from_the_bug_sync_search_is_said_and_the_inbox_still_written(self):
        self.config(jiraKeyPrefix="PROJ")
        con = core.connect()
        ingest.ingest(con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]))
        con.close()
        self.assertEqual(cli("bug-status", core.bug_hash("/form", "s"), "FILED", "PROJ-80")[0], 0)

        def reply(argv, **kw):
            jql = argv[argv.index("--jql") + 1]
            if jql.startswith("key in ("):
                return done(0, out=json.dumps({"issues": [], **ERROR_ENVELOPE}))
            return done(0, out="[]")

        with fake_acli(reply):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        self.assertIn("bug-sync: the Jira search failed (Issue PROJ-99 does not exist", out)
        self.assertIn("nothing changed", out)


if __name__ == "__main__":
    unittest.main()
