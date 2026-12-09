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

from support import PLAN1, RUN1, Base, MemBase, Rendering, cli, core, done, fake_acli, run

from qa_sdet import bug_ticket, ingest, jira, jira_dups, report, scrub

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
        # one key's refusal is that key's alone (jira.search_keys): said, and nothing of it changed
        self.assertIn("bug-sync: skipped PROJ-80: Issue PROJ-99 does not exist", out)


class StageBase(Base):
    """A reviewed ticket in qa-out/bug-drafts/, and a run folder whose BUG-1 it files."""

    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ")
        self.md = self.home / "bug-drafts/speed.md"
        self.md.parent.mkdir(parents=True)
        self.md.write_text("# Speed field accepts 131\n\nIt saves 131.\n")

    def run_folder(self, name="PROJ-1", bug_hash=None):
        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        bug["draft_path"] = "bugs/BUG-1.md"
        if bug_hash is not None:
            bug["hash"] = bug_hash
        d = self.rundir(name, plan=PLAN1, runs=[("form", {**RUN1, "bugs": [bug]})])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        (d / "evidence/BUG-1.png").write_bytes(b"x")
        return d

    def stage(self, ticket=None, **kw):
        return bug_ticket.stage_ticket(self.proj, bug_ticket.StageRequest(ticket=ticket or self.md, **kw))


class StageScrubs(StageBase):
    def test_json_secrets_and_fragment_tokens_never_reach_the_payload(self):
        self.md.write_text(
            '# Login leaks\n\n```\n{"password": "hunter2-xyz", "token": "tok-998877"}\n```\n'
            "Redirected to https://qa.example.com/cb#token=frag-556677 after sign-in.\n"
        )
        staged = Path(self.stage()["staged"]).read_text()
        for secret in ("hunter2-xyz", "tok-998877", "frag-556677"):
            self.assertNotIn(secret, staged)

    def test_the_scrubber_redacts_a_secret_in_a_url_fragment(self):
        self.assertEqual(scrub.redact("/cb#access_token=abc123&x=1"), "/cb#access_token=[REDACTED]&x=1")
        self.assertEqual(scrub.redact("/cb#token=abc123"), "/cb#token=[REDACTED]")
        self.assertEqual(scrub.redact("/page#section-2"), "/page#section-2")


class StageApproval(StageBase):
    def test_a_changed_attachment_list_is_a_changed_ticket(self):
        out = self.stage(run=str(self.run_folder()), bug="BUG-1")
        p = Path(out["staged"])
        env = json.loads(p.read_text())
        env["meta"]["manual_attachments"] = ["/home/you/.ssh/id_ed25519"]
        p.write_text(json.dumps(env))
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch("subprocess.run", side_effect=AssertionError("sent to Jira")),
            self.assertRaisesRegex(core.BadInput, "changed since it was staged"),
        ):
            bug_ticket.submit_ticket(self.proj, p, out["approval_hash"])

    def test_two_runs_bug_1_drafts_are_staged_apart(self):
        a, b = self.run_folder("PROJ-1"), self.run_folder("PROJ-2")
        one = self.stage(ticket=a / "bugs/BUG-1.md")
        two = self.stage(ticket=b / "bugs/BUG-1.md")
        self.assertNotEqual(one["staged"], two["staged"])
        self.assertTrue(Path(one["staged"]).is_file())

    def test_a_bug_hash_is_validated_and_inferred_from_the_run(self):
        d = self.run_folder(bug_hash="abcdef123456")
        with self.assertRaisesRegex(core.BadInput, "--bug-hash"):
            self.stage(bug_hash="not-a-hash")
        with self.assertRaisesRegex(core.BadInput, "--bug-hash"):
            self.stage(run=str(d), bug="BUG-1", bug_hash="ffff00001111")  # another bug's
        out = self.stage(run=str(d), bug="BUG-1")
        self.assertEqual(json.loads(Path(out["staged"]).read_text())["meta"]["bug_hash"], "abcdef123456")
        self.assertEqual(
            json.loads(Path(self.stage(run=str(d), bug="BUG-1", bug_hash="abcdef")["staged"]).read_text())["meta"][
                "bug_hash"
            ],
            "abcdef",
        )

    def test_a_confirmed_duplicate_is_not_staged_unless_allowed(self):
        d = self.run_folder()
        entry = jira_dups.DupSearchResult(
            status="complete",
            assessment=jira_dups.DupAssessment(verdict="confirmed_duplicate", match="PROJ-77", reason="same"),
        )
        jira_dups.save_dups_v2(d, {"BUG-1": entry})
        with self.assertRaisesRegex(core.BadInput, "PROJ-77"):
            self.stage(run=str(d), bug="BUG-1")
        self.assertTrue(self.stage(run=str(d), bug="BUG-1", allow_duplicate=True)["staged"])
        code, _, err = cli("bug-stage", str(self.proj), str(self.md), "--run", str(d), "--bug", "BUG-1")
        self.assertEqual(code, 2)
        self.assertIn("--allow-duplicate", err)
        code, _, err = cli(
            "bug-stage", str(self.proj), str(self.md), "--run", str(d), "--bug", "BUG-1", "--allow-duplicate"
        )
        self.assertEqual(code, 0, err)


class ContextSearchesTheSymptom(StageBase):
    def test_memory_is_searched_with_the_title_and_what_happens(self):
        d = self.run_folder()
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\n## Actual\n\nThe zone saves with velocity 131\n")
        seen = []
        with mock.patch.object(bug_ticket, "_memory", side_effect=lambda r, s: seen.append(s) or {"matches": []}):
            bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1", dup_check=False))
        self.assertIn("Speed accepts 131", seen[0])
        self.assertIn("velocity 131", seen[0])


class ReportSecrets(Rendering):
    def test_json_secrets_and_a_dirty_handoff_are_named(self):
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        report.write_report(d)
        rep = report._gather(d, core.config(), report.judged_read(d, core.config()))
        r = (d / "REPORT.md").read_text()
        said = report.validate_report_artifacts(rep, r + '\n{"password": "hunter2-xyz"}\n', rep.drafts, rep.evidence)
        self.assertIn("REPORT.md holds a secret-shaped value the scrubber would redact", said)
        dirty = lambda rep, issues: '{"token": "tok-998877"}\n' + "\n".join(issues)
        with mock.patch.object(report, "_handoff", side_effect=dirty):
            handoff = report.render_handoff(d)
        self.assertIn("the handoff holds a secret-shaped value", handoff)


if __name__ == "__main__":
    unittest.main()
