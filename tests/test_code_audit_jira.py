"""The code audit's Jira findings (acli reads, the duplicate check, bug-stage and bug-submit, the inbox and prep): one
failing test per bug."""

import json
import subprocess
import threading
import time
import unittest
from unittest import mock

from test_inbox import acli

from support import PLAN, PLAN1, RUN1, Base, cli, core, done, fake_acli

from qa_sdet import bug_ticket, jira, jira_dups, run_folder


def _texts(node):
    """Every text node's text in an ADF tree."""
    if isinstance(node, dict):
        own = [node["text"]] if node.get("type") == "text" else []
        return own + [t for c in node.get("content", []) for t in _texts(c)]
    return []


class Staged(Base):
    """A reviewed ticket staged in qa-out/bug-drafts/, as the qa-bug skill leaves it before bug-submit."""

    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ", jiraBugLinkType="Blocks")
        drafts = self.home / "bug-drafts"
        drafts.mkdir(parents=True)
        self.md = drafts / "speed.md"
        self.md.write_text("# Speed field accepts 131\n\n## Summary\n\nThe form saves 131.\n")

    def stage(self, **kw):
        return bug_ticket.stage_ticket(self.proj, bug_ticket.StageRequest(ticket=self.md, **kw))


class SubmitTwiceAtOnce(Staged):
    def test_two_submits_of_one_staged_ticket_at_once_create_one_jira_ticket(self):
        """Found by the code audit: submit_ticket checks `submitted_key`, sends the create and only then marks the
        staged file, with no lock between, so two `bug-submit` runs of the same approved ticket at once both pass the
        check and file it twice in Jira."""
        out = self.stage()
        creates = []

        def run(argv, **kw):
            creates.append(list(argv))
            n = len(creates)
            time.sleep(0.3)  # Jira takes its time: the other submit starts meanwhile
            return subprocess.CompletedProcess(argv, 0, json.dumps({"key": f"PROJ-{40 + n}"}), "")

        said = []

        def submit():
            try:
                said.append(bug_ticket.submit_ticket(self.proj, out["staged"], out["approval_hash"]))
            except core.BadInput as e:
                said.append(str(e))

        with mock.patch("shutil.which", return_value="/usr/bin/acli"), mock.patch("subprocess.run", side_effect=run):
            both = [threading.Thread(target=submit) for _ in range(2)]
            for t in both:
                t.start()
            for t in both:
                t.join()
        self.assertEqual(len(creates), 1, f"Jira was asked to create the ticket {len(creates)} times: {said}")


class SubmitAfterCreate(Staged):
    def test_a_story_link_that_times_out_still_reports_the_new_key_and_marks_memory(self):
        """Found by the code audit: once Jira created the ticket, a story link whose acli call times out raises
        TimeoutExpired out of bug-submit: the new key is never printed and the memory bug is never marked FILED, so the
        handoff still offers to file it again (_after_create's own docstring: each outcome reported on its own)."""
        out = self.stage(link="PROJ-1", bug_hash="f1ba5beb8c76")
        con = core.connect()
        con.execute("INSERT INTO bugs(hash, title, status) VALUES('f1ba5beb8c76', 't', 'OPEN')")
        con.commit()
        con.close()
        answers = iter([subprocess.CompletedProcess([], 0, json.dumps({"key": "PROJ-42"}), "")])

        def run(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "link"]:
                raise subprocess.TimeoutExpired(argv, 60)
            return next(answers)

        with mock.patch("shutil.which", return_value="/usr/bin/acli"), mock.patch("subprocess.run", side_effect=run):
            try:
                said = bug_ticket.submit_ticket(self.proj, out["staged"], out["approval_hash"])
            except subprocess.TimeoutExpired:
                said = None
        self.assertIsNotNone(said, "bug-submit crashed after Jira created PROJ-42, and never said its key")
        self.assertEqual(said["key"], "PROJ-42")
        con = core.connect()
        self.assertEqual(con.execute("SELECT status, jira_key FROM bugs").fetchone()[:], ("FILED", "PROJ-42"))
        con.close()


class PrepDrift(Base):
    def test_a_view_that_failed_once_is_no_change_in_the_ticket(self):
        """Found by the code audit: when the first `workitem view` (with jiraAcField) fails for any reason but
        sign-in (a timeout, a 503), prep reads the ticket again without the AC field and fingerprints it without it,
        so an unchanged ticket reads as drift and every carried pass moves to retest (the fingerprint's docstring:
        only case and spacing are noise; a read that left a field out is no change in what the ticket asks)."""
        self.config(jiraKeyPrefix="PROJ", jiraAcField="customfield_100")
        runs = [
            (
                "form",
                {
                    **{"target": "/form", "status": "COMPLETED", "build": "1"},
                    "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}],
                },
            )
        ]
        self.rundir("PROJ-1", plan={**PLAN, "tickets": [PLAN["tickets"][0]], "cases": PLAN["cases"][:2]}, runs=runs)
        plan_path = run_folder.plan(self.proj / "qa-out/PROJ-1")
        fields = {"summary": "Speed", "description": "Speed must be <= 130", "customfield_100": "AC-1: at most 130"}
        whole = done(0, out=json.dumps({"key": "PROJ-1", "fields": fields}))
        no_ac = {k: v for k, v in fields.items() if k != "customfield_100"}
        without_ac = done(0, out=json.dumps({"key": "PROJ-1", "fields": no_ac}))

        def prep(views):
            with fake_acli(acli({"PROJ-1": views})):
                code, out, err = cli("prep", str(self.proj), "1")
            self.assertEqual(code, 0, err)
            return json.loads(out)

        plan = json.loads(plan_path.read_text())
        plan["tickets"][0]["source_snapshot"] = prep(whole)["tickets"][0]["source_snapshot"]
        plan_path.write_text(json.dumps(plan))
        self.assertEqual(prep(whole)["plan_state"]["drift"], {})  # control: the same ticket read whole
        # the same ticket; its first read timed out. Jira answers by what is asked: the read again, whole, has the AC
        # field, and only a read without it (never sent here: a third answer would be `without_ac`) leaves it out
        again = prep([done(1, err="read timed out"), whole, without_ac])
        self.assertEqual(again["plan_state"]["drift"], {})
        self.assertEqual([c["id"] for c in again["plan_state"]["latest_run"]["retest_cases"]], [])


class DupCheck(Base):
    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ")
        bug = {"title": "Speed accepts 131", "symptom": "131 saved", "classification": "CONFIRMED"}
        drafted = {**bug, "route": "/form", "severity": "MEDIUM", "draft_path": "bugs/BUG-1.md"}
        form = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}]}
        self.d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", {**form, "bugs": [drafted]})])
        (self.d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\n**Route:** /form\n\n## Actual\n131 saved.\n")

    def test_searching_every_draft_again_keeps_the_verdict_recorded_for_one(self):
        """Found by the code audit: `dup-check --all` saves each draft's new search over its whole entry, dropping the
        `--assess` verdict recorded for it, while `--search` keeps it (DupSearchResult.merged): a second Stage 4 (a new
        bug after --resume) turns a confirmed duplicate's comment command back into a filing command."""
        with fake_acli(returns=done(0, out="[]")):
            self.assertEqual(cli("dup-check", str(self.d), "--all", "--no-report")[0], 0)
            code, _, err = cli(
                "dup-check", str(self.d), "BUG-1", "--assess", "confirmed_duplicate", "--match", "PROJ-70"
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(cli("dup-check", str(self.d), "--all", "--no-report")[0], 0)
        kept = jira_dups.load_dups(self.d)["BUG-1"].assessment
        self.assertIsNotNone(kept, "the confirmed_duplicate verdict was dropped")
        self.assertEqual((kept.verdict, kept.match), ("confirmed_duplicate", "PROJ-70"))

    def test_two_verdicts_recorded_at_once_both_stay(self):
        """Found by the code audit: `dup-check --assess` reads `.data/jira-dups.json`, adds its bug's verdict and
        writes the whole file back with no lock, so two verdicts recorded at once (one per draft, run side by side)
        leave only the last writer's: the other draft's confirmed duplicate goes back to a filing command."""
        searched = jira_dups.DupSearchResult(status="complete")  # a verdict judges a search (the edge-case audit)
        jira_dups.save_dups_v2(self.d, {"BUG-1": searched, "BUG-2": searched})
        real = jira_dups.load_dups
        both_read = threading.Barrier(2, timeout=1)

        def read_then_wait(run_dir):
            got = real(run_dir)
            try:
                both_read.wait()  # each has read the file before either writes it
            except threading.BrokenBarrierError:
                pass  # serialized (a lock): the other never reads meanwhile
            return got

        def assess(bid, key):
            jira_dups.record_assessment(self.d, bid, "confirmed_duplicate", match=key, reason="same bug")

        with mock.patch.object(jira_dups, "load_dups", side_effect=read_then_wait):
            pair = [
                threading.Thread(target=assess, args=("BUG-1", "PROJ-70")),
                threading.Thread(target=assess, args=("BUG-2", "PROJ-71")),
            ]
            for t in pair:
                t.start()
            for t in pair:
                t.join()
        saved = real(self.d)
        self.assertEqual(
            {bid: e.assessment.match for bid, e in saved.items() if e.assessment},
            {"BUG-1": "PROJ-70", "BUG-2": "PROJ-71"},
        )


class AcliErrors(Base):
    def test_a_jira_error_naming_a_project_with_auth_in_its_key_is_no_sign_in_failure(self):
        """Found by the code audit: ACLI_AUTH_RE has no word boundaries, so Jira's JQL error for a project key that
        holds AUTH (`The value 'OAUTH' does not exist for the field 'project'.`) is read as signed out: the duplicate
        check fails every search as `Jira authentication failed ... run acli jira auth login` instead of a query
        error."""
        said = "The value 'OAUTH' does not exist for the field 'project'."
        self.assertEqual(jira.classify_acli_error(said), "query")
        self.config(app="x")
        with fake_acli(returns=done(1, err=said)):
            out = jira_dups.dup_query("Speed field accepts 131 on the zone form", jira_project="OAUTH")
        self.assertNotIn("auth login", out)


class AdfKeepsTheApprovedText(unittest.TestCase):
    """bug-stage shows the Markdown (`description_md`) for approval and sends its ADF: the two must say the same."""

    def test_a_numbered_step_after_a_code_block_keeps_its_number(self):
        """Found by the code audit: an ordered list that a code block interrupts restarts at 1 in the ADF (no `order`
        attribute), so the approved `3. Reload the page` reaches Jira as step 1."""
        md = '1. Open /form\n2. Send this body:\n\n   ```json\n   {"speed": 131}\n   ```\n\n3. Reload the page\n'
        lists = [n for n in bug_ticket.markdown_to_adf(md)["content"] if n["type"] == "orderedList"]
        self.assertEqual(len(lists), 2)
        self.assertEqual((lists[1].get("attrs") or {}).get("order", 1), 3)

    def test_a_line_that_opens_with_inline_code_is_kept(self):
        """Found by the code audit: a paragraph line opening with triple-backtick inline code (```npm test``` fails)
        is read as a fence (CommonMark: a backtick fence's info string holds no backtick): the line's text is dropped
        and the next paragraph becomes code."""
        doc = bug_ticket.markdown_to_adf("```npm test``` fails on CI\n\nNext paragraph\n")
        words = " ".join(_texts(doc))
        self.assertIn("fails on CI", words)
        self.assertNotIn("codeBlock", [n["type"] for n in doc["content"]])


if __name__ == "__main__":
    unittest.main()
