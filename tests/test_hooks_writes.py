"""The PostToolUse hook after a Write or Edit: what an agent hears about the code map, plan or bug draft it wrote,
and a mapper sent back for its code map when it stops."""

import json
import os
import subprocess
import sys
from pathlib import Path

from test_hooks import REVIEWED, HookCase

from support import ROOT, run

from qa_sdet import approvals, ingest, memory, workspace


class Writes(HookCase):
    """A file checked the moment it is written: a code map against its scan, a plan's lint, a bug draft's lint and its
    match in memory."""

    def bad_map(self, n):
        init = self.home / "init"
        init.mkdir(parents=True, exist_ok=True)
        f = init / f"code-map-frontend-{n}.json"
        f.write_text('{"area": "frontend", "scan_id": "missing"}')
        return f

    def test_a_mapper_hears_about_its_own_code_map_when_it_writes_it(self):
        db = Path(self.tmp.name) / "hook.db"
        env = {"QA_MEM_DB": str(db)}
        sibling, mine = self.bad_map(1), self.bad_map(2)
        note = self.post(
            {
                "tool_name": "Write",
                "agent_type": "qa-sdet:qa-mapper",
                "cwd": str(self.proj),
                "tool_input": {"file_path": str(mine), "content": "x"},
            },
            env,
        )
        self.assertIn(mine.name, note)
        self.assertIn("scan-frontend-2.json is missing", note)
        self.assertNotIn(sibling.name, note)  # a sibling's file is the sibling's to fix
        # checked in memory: no DB, no lock, no parked file of its own or a sibling's (SubagentStop saves the map)
        self.assertFalse(db.exists())
        self.assertFalse(mine.with_name(mine.name + ".error").exists())
        self.assertFalse(sibling.with_name(sibling.name + ".error").exists())
        # its fix with Edit is read again at once, and a fix that still fails says so
        mine.write_text('{"area": "frontend", "scan_id": "still-missing"}')
        edit = {"file_path": str(mine), "old_string": "missing", "new_string": "still-missing"}
        note = self.post(
            {"tool_name": "Edit", "agent_type": "qa-sdet:qa-mapper", "cwd": str(self.proj), "tool_input": edit}, env
        )
        self.assertIn(mine.name, note)
        self.assertIn("with Edit", note)

    def test_a_code_map_that_fits_its_scan_hears_nothing_and_one_that_does_not_hears_why(self):
        repo = self.proj / "app"
        (repo / "src").mkdir(parents=True)
        (repo / "src/A.tsx").write_text("x")
        init = self.home / "init"
        init.mkdir(parents=True, exist_ok=True)
        (init / "scan-frontend-3.json").write_text(
            json.dumps({"scan_id": "s3", "area": "frontend", "repos": [{"path": str(repo), "files": ["src/A.tsx"]}]})
        )
        f = init / "code-map-frontend-3.json"
        row = {"page": "/a", "kind": "api", "label": "GET /api/a", "value": "list", "file": "src/A.tsx"}
        post = lambda body, tool="Write": (f.write_text(body), self.post(
            {"tool_name": tool, "agent_type": "qa-sdet:qa-mapper", "cwd": str(self.proj),
             "tool_input": {"file_path": str(f), "content": body}},
            {"QA_MEM_DB": str(Path(self.tmp.name) / "hook.db")},
        ))[1]  # fmt: skip
        self.assertEqual(post(json.dumps({"scan_id": "s3", "area": "frontend", "rows": [row]})), "")
        said = post(json.dumps({"scan_id": "s3", "area": "frontend", "rows": [{**row, "file": "src/B.tsx"}]}), "Edit")
        self.assertIn("isn't in the scan file", said)
        self.assertIn("not valid JSON", post("{oops"))
        self.assertIn("rows", post(json.dumps({"scan_id": "s3", "area": "frontend", "rows": "x"})))
        self.assertFalse((Path(self.tmp.name) / "hook.db").exists())

    def test_a_sibling_mappers_stop_no_longer_takes_the_authors_feedback(self):
        env = dict(os.environ, QA_MEM_DB=str(Path(self.tmp.name) / "hook.db"))
        f1, f2 = self.bad_map(1), self.bad_map(2)

        def stop(event, agent="qa-sdet:qa-mapper", **hin):
            return subprocess.run(
                [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", str(self.proj / "qa-out")],
                capture_output=True,
                text=True,
                env=env,
                input=json.dumps({"hook_event_name": event, "agent_type": agent, "stop_hook_active": False, **hin}),
            )

        first = stop("SubagentStop")  # no out= known: the first mapper to stop ingests both and hears of both
        self.assertEqual(first.returncode, 2)
        self.assertIn(f1.name, first.stderr)
        self.assertIn(f2.name, first.stderr)
        later = stop("SubagentStop")  # still unknown: it hears of every map still parked
        self.assertEqual(later.returncode, 2, later.stderr)
        self.assertIn(f1.name, later.stderr)
        self.assertIn(f2.name, later.stderr)
        self.assertEqual(stop("Stop", "").returncode, 0)  # the main session isn't nagged on every turn

    def test_a_mapper_is_sent_back_for_its_own_code_map_only(self):  # parallel mappers: a sibling's map is theirs
        env = dict(os.environ, QA_MEM_DB=str(Path(self.tmp.name) / "hook.db"))
        good = self.home / "init/code-map-frontend-3.json"
        f1, f2 = self.bad_map(1), self.bad_map(2)
        transcript = Path(self.tmp.name) / "m2.jsonl"
        transcript.write_text(json.dumps({"type": "user", "message": {"content": f"Map it.\nout={f2}\n"}}) + "\n")

        def stop(**hin):
            return subprocess.run(
                [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", str(self.proj / "qa-out")],
                capture_output=True,
                text=True,
                env=env,
                input=json.dumps(
                    {"hook_event_name": "SubagentStop", "agent_type": "qa-mapper", "stop_hook_active": False, **hin}
                ),
            )

        healthy = stop(out=str(good))  # Pi gives out= itself; the first to stop ingests both bad maps
        self.assertEqual(healthy.returncode, 0, healthy.stderr)  # exit 0: its stderr (ingest's notes) is not sent back
        author = stop(out=str(f1))
        self.assertEqual(author.returncode, 2, author.stderr)
        self.assertIn(f1.name, author.stderr)
        self.assertNotIn(f2.name, author.stderr)
        other = stop(agent_transcript_path=str(transcript))  # Claude Code: out= from the prompt in its transcript
        self.assertEqual(other.returncode, 2, other.stderr)
        self.assertIn(f2.name, other.stderr)
        self.assertNotIn(f1.name, other.stderr)

    def test_an_edit_is_checked_as_a_write_is(self):  # a draft or plan fixed with Edit heard nothing
        nudge = self.written("bugs/BUG-1.md", "# Title\n", tool="Edit")
        self.assertIn("## Steps", nudge)
        self.assertIn("with Edit or Write.", nudge)
        plan = {"cases": [{"id": "TC-1", "title": "a"}, {"id": "TC-1", "title": "b"}]}
        self.assertIn("TC-1", self.written(".data/plan.json", json.dumps(plan), agent="", tool="Edit"))

    def test_a_plan_written_or_edited_is_in_memory_at_once(self):  # no main-session Stop hook to ingest it later
        import sqlite3

        plan = {"tickets": [{"key": "PROJ-1"}], "cases": [], "questions": [{"text": "Is 130 the maximum?"}]}
        for tool in ("Write", "Edit"):
            with self.subTest(tool=tool):
                plan["questions"][0]["text"] = f"Is 130 the maximum ({tool})?"
                self.written(".data/plan.json", json.dumps(plan), agent="", tool=tool)
                con = sqlite3.connect(Path(self.tmp.name) / "hook.db")
                said = [r[0] for r in con.execute("SELECT text FROM questions")]
                con.close()
                self.assertIn(f"Is 130 the maximum ({tool})?", said)

    def test_a_plan_in_a_tickets_folder_is_in_memory_with_nothing_left_in_tickets(self):
        import sqlite3

        plan = {"tickets": [{"key": "PROJ-1"}], "cases": [], "questions": [{"text": "Is 0 a valid speed?"}]}
        self.written(".data/plan.json", json.dumps(plan), agent="", run="tickets/PROJ-1-speed")
        con = sqlite3.connect(Path(self.tmp.name) / "hook.db")
        said = [r[0] for r in con.execute("SELECT text FROM questions")]
        con.close()
        self.assertIn("Is 0 a valid speed?", said)
        self.assertEqual([p.name for p in (self.proj / "qa-out/tickets").iterdir()], ["PROJ-1-speed"])

    def test_a_broken_file_is_flagged_the_moment_it_is_written(self):
        """While the browser and the context are still there, not after the explorer stopped."""
        spec = "import { test } from '@playwright/test';\ntest.use({ baseURL: 'x', ...(process.env.STORAGE_STATE ? {} : {}) });\n"
        self.assertIn("no expect(", self.written("repro/BUG-1.spec.ts", spec))
        self.assertIn("## Steps", self.written("bugs/BUG-1.md", "# Title\n\n## Expected\nx — **Oracle:** AC-1\n"))
        # the run file is the tool's (qa-mem case, record, finish check it; a Write of it is denied): nothing to lint
        self.assertEqual(self.written(".data/run-form.json", "{oops"), "")
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "P-1"}],
            "cases": [{"id": "TC-1", "title": "a"}, {"id": "TC-1", "title": "b"}],
        }
        self.assertIn("repeats id TC-1", self.written(".data/plan.json", json.dumps(plan), agent=""))
        # an approval the tool can't read approves nothing: the coordinator hears it when it writes the plan
        ticket = {"key": "P-1", "overview": "Speed limits over 130 are refused. A user sees an error."}
        plan = lambda v: json.dumps({"kind": "ticket", "tickets": [ticket], "cases": [], "may_change": v, **REVIEWED})
        for odd in ("create zones", {"zones": "create"}, ["create zones", 7], ["none"]):
            said = self.written(".data/plan.json", plan(odd), agent="")
            self.assertIn("`may_change` must be a list of plain lines", said, odd)
        for fine in ([], ["create zones named qa-sdet-…"]):
            self.assertEqual(self.written(".data/plan.json", plan(fine), agent=""), "", fine)
        good = dict(run(facts=[{"kind": "note", "text": "ok"}]))
        self.assertEqual(self.written(".data/run-form.json", json.dumps(good)), "")

    def test_what_the_gate_refuses_and_what_no_check_reads_is_said_when_the_plan_is_written(self):  # qa-plan audit
        acs = [{"id": "AC-1", "text": "Saves 130"}, {"id": "AC-2", "text": "Rejects 131"}]
        cases = [{"id": "TC-1", "ticket": "P-1", "ac": "AC-1", "route": "/form"}]
        plan = lambda kind, **t: json.dumps(
            {"kind": kind, "tickets": [{"key": "P-1", "acs": acs, **t}], "cases": cases}
        )
        uncovered = "P-1 AC-2 (Rejects 131) has no case: dispatch refuses the plan until it has one."
        self.assertIn(uncovered, self.written(".data/plan.json", plan("plan"), agent=""))
        self.assertNotIn("has no case", self.written(".data/plan.json", plan("analysis"), agent=""))
        for t, want in (
            ({"acs": "AC-1: saves 130"}, "P-1: `acs` must be a list of objects"),
            ({"acs": [*acs, {"text": "Shows units"}]}, "P-1: AC 3 needs an `id`"),
            ({"acs": [*acs, {"id": "ac-1 "}]}, "P-1 repeats AC id ac-1"),
            ({"key": ""}, "ticket 1 needs a text `key`"),
        ):
            with self.subTest(t):
                self.assertIn(want, self.written(".data/plan.json", plan("plan", **t), agent=""))
        odd = json.dumps({"kind": "plan", "tickets": [{"key": "P-1"}], "cases": {"TC-1": {}}})
        self.assertIn("`cases` must be a list of objects", self.written(".data/plan.json", odd, agent=""))

    def test_the_plan_lint_reads_the_scrubbed_plan(self):  # it quoted an AC's text as written, a secret too (#47)
        acs = [
            {"id": "AC-1", "text": "Saves 130"},
            {"id": "AC-2", "text": "Authorization: Bearer abcdefghijklmnopqrst"},
        ]
        cases = [{"id": "TC-1", "ticket": "P-1", "ac": "AC-1", "route": "/form"}]
        plan = json.dumps({"kind": "plan", "tickets": [{"key": "P-1", "acs": acs}], "cases": cases})
        said = self.written(".data/plan.json", plan, agent="")
        self.assertIn("P-1 AC-2 (Authorization: [REDACTED]) has no case", said)
        self.assertNotIn("abcdefghijklmnopqrst", said)
        self.assertIn("is not valid JSON (Expecting", self.written(".data/plan.json", "{", agent=""))

    def test_a_plans_impact_map_is_checked_as_it_is_written(self):  # references/planning.md, "impact_map"
        cases = [{"id": "TC-1", "title": "a", "impact_ids": ["IMP-1", "IMP-9"]}]
        impact = [
            {"id": "IMP-1", "area": "Form", "covering_cases": ["TC-1"]},
            {"id": "IMP-1", "area": "Form again", "covering_cases": ["TC-7"]},
            {"id": "IMP-2", "area": "Reports", "covering_cases": []},
            {"id": "IMP-3", "area": "Billing", "covering_cases": [], "exclusion_reason": "needs production data"},
        ]
        said = self.written(
            ".data/plan.json", json.dumps({"kind": "plan", "cases": cases, "impact_map": impact}), agent=""
        )
        for want in (
            "repeats id IMP-1",
            "TC-7",
            "IMP-9",
            "IMP-2 (Reports) has no case on its route and no exclusion_reason.",  # as the dispatch gate says it
        ):
            self.assertIn(want, said)
        self.assertNotIn("IMP-3", said)
        analysis = {
            "kind": "analysis",
            "cases": [],
            "impact_map": [{"id": "IMP-1", "area": "Form", "covering_cases": []}],
        }
        self.assertEqual(self.written(".data/plan.json", json.dumps(analysis), agent=""), "")  # no cases yet: fine

    def test_a_plan_hears_of_code_names_in_its_plain_fields_and_a_missing_overview(self):  # spec #12, section 5
        impact = [{"id": "IMP-1", "area": "Zones", "component": "Limit column (src/x.js)", "relationship": "main.js",
                   "covering_cases": [], "exclusion_reason": "needs production data"}]  # fmt: skip
        plan = {"kind": "plan", "tickets": [{"key": "P-1"}], "cases": [], "impact_map": impact}
        said = self.written(".data/plan.json", json.dumps(plan), agent="")
        self.assertIn("IMP-1 component names code (src/x.js)", said)
        self.assertIn("P-1 has no overview", said)
        self.assertNotIn("main.js", said)  # `relationship` is the plan's technical record

    def test_a_plan_hears_of_a_finder_route_it_leaves_unaccounted(self):  # ADR 0013: affected or ruled out
        walk = {"routes": [{"route": "/reports", "component": "ReportsPage"}, {"route": "/billing", "component": "B"}]}
        self.written(".data/consumers.json", json.dumps(walk), agent="")
        plan = {"kind": "analysis", "tickets": [{"key": "P-1"}], "cases": []}
        ruled = {"source_analysis": {"ruled_out": [{"route": "/billing", "reason": "shares only the Button"}]}}
        said = self.written(".data/plan.json", json.dumps({**plan, **ruled}), agent="")
        self.assertIn(
            "the consumer finder reached /reports (ReportsPage), which is neither an affected location nor in "
            "source_analysis.ruled_out: make it an affected location, or rule it out with a reason.",
            said,
        )  # as the dispatch gate says it
        self.assertNotIn("/billing", said)

    def test_a_plan_hears_what_of_may_change_its_briefs_leave_out(self):
        """Found by the documentation audit: a brief passes on only the first MAY_CHANGE_LINES `may_change` lines, each
        cut to LINE_CHARS characters. The rest never reached the explorer, and its cases ended BLOCKED with no word why.
        """

        n, chars = approvals.MAY_CHANGE_LINES, workspace.LINE_CHARS
        ticket = {"key": "P-1", "overview": "Speed limits over 130 are refused. A user sees an error."}
        plan = lambda v: json.dumps({"kind": "ticket", "tickets": [ticket], "cases": [], "may_change": v, **REVIEWED})
        said = self.written(".data/plan.json", plan([f"create zone {i}" for i in range(n + 3)]), agent="")
        self.assertIn(f"`may_change` has {n + 3} lines", said)
        self.assertIn(f"only the first {n}", said)
        self.assertIn("the other 3 are not passed to the explorer", said)
        self.assertNotIn("must be a list of plain lines", said)  # they are plain lines, just too many
        said = self.written(".data/plan.json", plan(["create zones", "create a zone named " + "x" * chars]), agent="")
        self.assertIn(f"1 `may_change` line is over {chars} characters", said)
        self.assertIn("the rest of it is not passed to the explorer", said)
        said = self.written(".data/plan.json", plan(["a" * (chars + 1), "b" * (chars + 1)]), agent="")
        self.assertIn(f"2 `may_change` lines are over {chars} characters", said)
        self.assertIn("the rest of each is not passed to the explorer", said)
        for fine in ([f"create zone {i}" for i in range(n)], ["y" * chars]):  # right at the limits
            self.assertEqual(self.written(".data/plan.json", plan(fine), agent=""), "", fine)

    GOOD_DRAFT = (
        "# {title}\n\n**Classification:** CONFIRMED · **Severity:** LOW · **Env:** http://localhost:8765 · "
        "**Route:** {route} · **Build:** 1 · **Browser:** x\n\n## Steps\n1. Open http://localhost:8765{route}\n\n"
        "## Expected\nx — **Oracle:** AC-1\n\n## Actual\n{actual}\n\n## Impact\nx\n\n"
        "## Evidence\n- Network: `{net}` → 500\n\n## Notes\nx\n"
    )

    def stored(self, status, route="/zones/new", title="Speed label typo", symptom="speed field label typo", **extra):
        os.environ["QA_MEM_DB"] = str(Path(self.tmp.name) / "hook.db")  # the DB the hook subprocess opens
        con = memory.core.connect()
        ingest.ingest(
            con,
            {
                "run_id": f"r-{symptom}",
                "build": "1",
                "pages": [{"route": route}],
                "bugs": [{"route": route, "title": title, "symptom": symptom, "severity": "LOW", **extra}],
            },
        )
        con.execute("UPDATE bugs SET status=? WHERE hash=?", (status, memory.core.bug_hash(route, symptom)))
        con.commit()
        con.close()
        return memory.core.bug_hash(route, symptom)

    def draft(self, **kw):
        return self.written(
            "bugs/BUG-3.md",
            self.GOOD_DRAFT.format(
                **{
                    "title": "Typo in the speed field label",
                    "route": "/zones/new",
                    "actual": "The speed field label says speeed",
                    "net": "GET /api/x",
                    **kw,
                }
            ),
        )

    def test_a_draft_matching_a_not_a_bug_or_a_fixed_bug_is_flagged_as_it_is_written(self):
        invalid = self.stored("INVALID")
        note = self.draft()
        self.assertIn("BUG-3", note)
        self.assertIn(invalid, note)
        self.assertIn("NOT A BUG", note)
        self.assertIn("bug-match", note)
        fixed = self.stored("FIXED", title="Speed 131 saved", symptom="speed 131 saved without error")
        note = self.draft(title="Speed 131 is saved again", actual="speed 131 saved without error again")
        self.assertIn(fixed, note)
        self.assertIn("regression", note)
        self.assertNotIn(invalid, note)

    def test_a_fixed_match_says_to_report_the_regression_and_a_not_a_bug_to_drop_the_draft(self):
        """qa-explorer.md: a PREVIOUSLY FIXED bug that is back is a regression, listed with its hash and a short draft;
        NOT BUGS are left out, and the stop check (audit.owed) wants every draft left in bugs/ listed."""
        fixed = self.stored("FIXED", title="Speed 131 saved", symptom="speed 131 saved without error")
        note = self.draft(title="Speed 131 is saved again", actual="speed 131 saved without error again")
        self.assertNotIn("leave this draft out", note)
        self.assertIn(f"record it in `bugs` (qa-mem record) with its hash {fixed}", note)
        # the stop check (audit_bugs) wants a regression's draft to carry the hash it is listed with
        self.assertIn(f"**qa-mem hash:** {fixed}", note)
        invalid = self.stored("INVALID")
        note = self.draft()
        self.assertIn(invalid, note)
        self.assertIn("remove this draft and its spec", note)

    def test_a_draft_with_no_stored_match_or_only_open_ones_hears_nothing(self):
        self.assertEqual(self.draft(), "")  # no DB at all: nothing to say, nothing created
        self.assertFalse((Path(self.tmp.name) / "hook.db").exists())
        self.stored("OPEN")
        self.assertEqual(self.draft(), "")  # an OPEN duplicate is the explorer's bug-match step, not this hook's
        self.assertEqual(self.draft(title="Unrelated crash", actual="the save button throws"), "")

    def test_the_match_never_writes_the_db_or_breaks_the_write(self):
        self.stored("INVALID")
        db = Path(self.tmp.name) / "hook.db"
        before = db.read_bytes()
        self.draft()
        self.assertEqual(db.read_bytes(), before)  # read-only
        db.write_bytes(b"not a database")
        self.assertEqual(self.draft(), "")  # a broken or busy DB: silence, exit 0 (post() asserts both)

    def test_a_draft_with_problems_still_hears_them_and_the_match_too(self):
        invalid = self.stored("INVALID")
        note = self.written(
            "bugs/BUG-3.md", "# Typo in the speed field label\n\n**Route:** /zones/new\n\nspeed field label typo\n"
        )
        self.assertIn("## Steps", note)
        self.assertIn(invalid, note)
        nudges = [r for r in self._read_plugin_log() if r.get("type") == "nudge"]
        self.assertEqual(
            [(r.get("kind"), r.get("file_kind")) for r in nudges], [("file_lint", "draft"), ("draft_match", None)]
        )
        self.assertIn("## Steps", nudges[0]["detail"])
        self.assertNotIn(invalid, nudges[0]["detail"])
        self.assertIn(invalid, nudges[1]["detail"])

    def test_a_draft_whose_first_line_is_no_title_hears_its_form_not_a_match(self):
        """The match reads the title on line 1 only, as the format puts it: a `# ` line further down may be anything
        (a fenced comment), and advice on it would be wrong. The lint asks for the title, and the next write matches."""
        invalid = self.stored("INVALID")
        body = "# Typo in the speed field label\n\n**Route:** /zones/new\n\nspeed field label typo\n"
        note = self.written("bugs/BUG-3.md", "Draft notes\n" + body)
        self.assertIn("draft has no '# <title>' first line", note)
        self.assertNotIn(invalid, note)
        self.assertIn(invalid, self.written("bugs/BUG-3.md", body))
        self.assertIn(invalid, self.written("bugs/BUG-3.md", "\n" + body))  # a blank line first is no line of it

    def test_a_valid_draft_match_logs_draft_match_not_file_lint(self):
        invalid = self.stored("INVALID")
        note = self.draft()
        self.assertIn(invalid, note)
        nudges = [r for r in self._read_plugin_log() if r.get("type") == "nudge"]
        self.assertEqual([(r.get("kind"), r.get("file_kind")) for r in nudges], [("draft_match", None)])
