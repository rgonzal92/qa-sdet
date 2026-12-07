"""Code audit, shared code and the CLI entry: one failing test per confirmed finding."""

import json
import os
import subprocess
import sys
import unittest

from support import ROOT, Base, MemBase, cli, core, ingest, run

from qa_sdet import cards, scrub


class BugMatchHash(MemBase):
    def test_bug_match_prints_the_hash_qa_mem_hash_and_ingest_give(self):
        """Found by the code audit: `qa-mem bug-match` prints the new bug's hash from the route and symptom as typed,
        while `qa-mem hash` and ingest hash the normalised route (`/incidents/:id`), so a detail page's draft carries a
        hash memory never stores (references/bug-draft.md: "`qa-mem hash` gives the same")."""
        route, symptom = "/incidents/4521", "Save fails"
        code, out, err = cli("bug-match", route, symptom)
        self.assertEqual(code, 0, err)
        printed = out.strip().splitlines()[-1].rsplit("hash ", 1)[1].split(";")[0].strip()
        code, out, err = cli("hash", route, symptom)
        self.assertEqual(code, 0, err)
        self.assertEqual(printed, out.strip())  # the two commands the docs call the same
        bug = {"title": symptom, "symptom": symptom, "route": route, "severity": "HIGH", "classification": "CONFIRMED"}
        ingest.ingest(self.con, run(bugs=[bug]))
        stored = [r[0] for r in self.con.execute("SELECT hash FROM bugs")]
        self.assertEqual(stored, [printed])  # the draft's hash is the one memory keeps


class ScrubSessionInPath(Base):
    def test_a_url_rewritten_session_id_is_scrubbed_from_a_bug_draft(self):
        """Found by the code audit: a Java app's URL-rewritten session (`/orders;jsessionid=<id>`) stays in a bug draft
        and every other text redact() scrubs (run files, plans, memory), though the same id after `?jsessionid=` is
        masked; the draft is what the user pastes into Jira."""
        session = "node01-not-a-secret"
        d = self.rundir()
        draft = d / "bugs" / "BUG-1.md"
        draft.write_text(f"# Save fails\n\n## Steps\n1. Open https://qa.example.com/orders;jsessionid={session}\n")
        scrub.scrub_file(draft)
        self.assertNotIn(session, draft.read_text())


class ScrubDuplicateKey(Base):
    def test_a_secret_under_a_repeated_json_key_is_scrubbed(self):
        """Found by the code audit: a JSON file whose secret-named key appears twice keeps the first value on disk:
        the scrub compares the parsed object (which holds only the last value, blank) and, finding nothing to mask,
        leaves the file's text as it was."""
        d = self.rundir()
        f = d / "evidence" / "BUG-1-body.json"
        f.write_text('{"password": "hunter2-not-a-secret", "password": ""}')
        scrub.scrub_file(f)
        self.assertNotIn("hunter2-not-a-secret", f.read_text())


class CoverageNotApplicable(MemBase):
    def test_a_check_written_n_a_stays_untried(self):
        """Found by the code audit: coverage_result lists `na` among the words for "not done", but norm() reads `N/A`
        as `n a`, so a check the explorer marked N/A is stored as a result and leaves the card's UNTRIED list."""
        cov = [{"target": "Speed field", "heuristic": "boundary", "result": "N/A"}]
        ingest.ingest(self.con, run(coverage=cov))
        untried = cards.card(self.con, "/form").split("UNTRIED: ")[1].splitlines()[0]
        self.assertIn("boundary", untried)


class SectionTitleQuestionMark(Base):
    def test_a_title_with_a_question_mark_keeps_its_own_section_route(self):
        """Found by the code audit: on a sectionHosts page, norm_route cuts a section route at its first `?`, so two
        tree titles that differ after one (`Faults? Active`, `Faults? History`) share one key, and the click path names
        a title the tree doesn't show (ADR 0015: route normalization keeps every title)."""
        self.config(sectionHosts=["/workspace"])
        a = core.norm_route("/workspace#/section/group-a/" + core.section_title("Faults? Active"))
        b = core.norm_route("/workspace#/section/group-a/" + core.section_title("Faults? History"))
        self.assertNotEqual(a, b)
        typed = "/workspace#/section/group-a/faults?-active"  # as a plan may write it, with no escape
        self.assertEqual(core.route_key(typed), (a, ""))  # the title's `?` is no query of the page's
        self.assertEqual(core.section_of(typed).titles, ["faults?-active"])  # the click path names the tree's title
        self.assertEqual(core.route_key("/workspace#/sections?tab=2"), ("/workspace#/sections", "tab=2"))


class FailedCalls(Base):
    def test_a_bare_qa_mem_call_of_an_unknown_command_is_logged_once(self):
        """Found by the code audit: posttooluse skips a failed bare `qa-mem` call because qa-mem logs its own failure
        (bare_qa_mem), but qa-mem logs none for an unknown command (cli._main returns 2 before log_cli_error), so the
        failure is in the plugin log neither way."""
        self.home.mkdir(parents=True)
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.proj)}
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "cse", "x"],
            capture_output=True,
            text=True,
            cwd=self.proj,
            env=env,
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        post = {
            "tool_name": "Bash",
            "agent_type": "qa-sdet:qa-explorer",
            "cwd": str(self.proj),
            "hook_event_name": "PostToolUseFailure",
            "error": "Exit code 2",
            "tool_input": {"command": "qa-mem cse x"},
        }
        subprocess.run(
            [sys.executable, str(ROOT / "hooks/posttooluse.py")],
            input=json.dumps(post),
            capture_output=True,
            text=True,
            cwd=self.proj,
            env=env,
            check=True,
        )
        p = self.home / "plugin-log.jsonl"
        events = [json.loads(x) for x in p.read_text().splitlines()] if p.is_file() else []
        said = [e for e in events if e.get("type") in ("cli_error", "tool_fail")]
        self.assertEqual(len(said), 1, events)


if __name__ == "__main__":
    unittest.main()
