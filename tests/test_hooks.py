"""The Stop and SubagentStop hooks (`qa-mem ingest-pending`) and the hooks.json wiring."""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base, core, run, runfile

from qa_sdet import ingest, memory

GATE = 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/when-qa.sh" '  # the hooks that start Python only in a qa project


class Hooks(Base):
    """hooks.json, and `qa-mem ingest-pending` as the Stop hook runs it."""

    def test_hooks_config_matches_plugin_and_agent_names(self):
        """SubagentStop matchers are exact agent types (<plugin>:<agent>), verified with a live probe."""
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["name"]
        agent = re.search(r"^name:\s*(\S+)", (ROOT / "agents/qa-explorer.md").read_text(), re.M).group(1)
        self.assertIn(f"{plugin}:{agent}", hooks["SubagentStop"][0]["matcher"].split("|"))
        # every tool: MCP names vary in case and server name, and the explorer's tool allowlist is enforced here
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "*")
        self.assertIn(
            "/hooks/pretooluse.py", hooks["PreToolUse"][0]["hooks"][0]["command"]
        )  # guard.py, bytecode cached
        for event in ("SubagentStop", "Stop"):
            self.assertIn('"$CLAUDE_PROJECT_DIR/qa-out"', hooks[event][0]["hooks"][0]["command"])
            self.assertTrue(hooks[event][0]["hooks"][0]["command"].startswith(GATE), event)

    def test_the_gate_runs_its_command_only_in_a_qa_project(self):
        """hooks/when-qa.sh: the command runs when qa-out is in the cwd or the project, or the cwd is inside a qa-out
        (a run folder); never elsewhere."""
        base = Path(self.tmp.name)
        done = base / "ran"
        gate = lambda cwd, **env: (
            subprocess.run(
                ["sh", str(ROOT / "hooks/when-qa.sh"), "touch", str(done)],
                cwd=cwd,
                env={"PATH": os.environ["PATH"], "HOME": str(base / "home"), **env},
                capture_output=True,
            ).returncode
        )
        ran = lambda: done.exists() and (done.unlink() or True)
        other = base / "other"
        other.mkdir()
        self.assertEqual((gate(other), ran()), (0, False))  # no qa-out anywhere
        self.assertEqual((gate(other, CLAUDE_PROJECT_DIR=str(self.proj)), ran()), (0, False))
        run = self.proj / "qa-out/PROJ-1/evidence"
        run.mkdir(parents=True)
        self.assertEqual((gate(other, CLAUDE_PROJECT_DIR=str(self.proj)), ran()), (0, True))  # the project's qa-out
        self.assertEqual((gate(self.proj), ran()), (0, True))  # the cwd's
        self.assertEqual((gate(run), ran()), (0, True))  # from inside a run folder
        link = base / "link"
        link.symlink_to(self.proj / "qa-out")
        self.assertEqual((gate(link), ran()), (0, True))  # by its real path
        self.assertEqual((gate(other, CLAUDE_PROJECT_DIR=str(base / "gone")), ran()), (0, False))  # a project gone
        unset = subprocess.run(  # no HOME and no CLAUDE_PROJECT_DIR: the cwd alone decides
            ["sh", str(ROOT / "hooks/when-qa.sh"), "touch", str(done)],
            cwd=self.proj,
            env={"PATH": os.environ["PATH"]},
            capture_output=True,
        )
        self.assertEqual((unset.returncode, ran()), (0, True))

    def test_stop_hook_command_skips_python_without_qa_out(self):  # no Python start in unrelated projects
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        cmd = hooks["Stop"][0]["hooks"][0]["command"]
        self.assertEqual(cmd, hooks["SubagentStop"][0]["hooks"][0]["command"])
        base = Path(self.tmp.name)
        proj, other = self.proj, base / "other"
        other.mkdir()
        stub = base / "bin"  # a python3 that notes it was started (the absence of a db alone can't tell)
        stub.mkdir()
        (stub / "python3").write_text(f'#!/bin/sh\ntouch "{base}/python-started"\nexec "{sys.executable}" "$@"\n')
        (stub / "python3").chmod(0o755)
        env = {
            **os.environ,
            "CLAUDE_PLUGIN_ROOT": str(ROOT),
            "CLAUDE_PROJECT_DIR": str(proj),
            "QA_MEM_DB": str(base / "db/x.db"),
            "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '')}",
        }
        sh = lambda cwd: subprocess.run(
            ["bash", "-c", cmd], cwd=cwd, env=env, input="{}", capture_output=True, text=True
        )
        self.assertEqual(sh(other).returncode, 0)
        self.assertFalse((base / "db").exists())
        self.assertFalse((base / "python-started").exists())
        explore = core.ensure_qa_out(proj) / "runs/2026-11-30-explore-x"  # an explore run alone
        runfile(explore).write_text(json.dumps(run(facts=[{"kind": "note", "text": "explore"}])))
        self.assertEqual(sh(other).returncode, 0)
        self.assertTrue((base / "python-started").exists())
        self.assertTrue((explore / ".data/run-x.json.ingested").exists())  # ingest-pending reads qa-out/runs too
        (proj / "qa-out/a").mkdir(parents=True)  # the project's folder, reached from another cwd
        runfile(proj / "qa-out/a").write_text(json.dumps(run(facts=[{"kind": "note", "text": "hi"}])))
        self.assertEqual(sh(other).returncode, 0)
        self.assertTrue((proj / "qa-out/a/.data/run-x.json.ingested").exists())
        (other / "qa-out/b").mkdir(parents=True)  # the cwd's folder alone
        runfile(other / "qa-out/b").write_text("{not json")
        r = sh(other)
        self.assertEqual(r.returncode, 2, r.stderr)  # the agent still hears about a run JSON it must fix
        self.assertTrue((other / "qa-out/b/.data/run-x.json.error").exists())

    def test_hook_in_unrelated_project_creates_no_db(self):
        os.environ["QA_MEM_DB"] = str(Path(self.tmp.name) / "fresh" / "x.db")
        self.assertEqual(ingest.ingest_pending(Path(self.tmp.name) / "nope"), 0)
        self.assertFalse((Path(self.tmp.name) / "fresh").exists())

    def test_parked_run_is_shown_to_the_agent_once(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        runfile(out).write_text(json.dumps({"run_id": "r", "build": "1", "pages": [{"route": "/x", "facts": "oops"}]}))
        env = dict(os.environ, QA_MEM_DB=str(Path(self.tmp.name) / "hook.db"))
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest-pending", str(out.parent)],
            input='{"stop_hook_active": false}',
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("could not save this", r.stderr)
        self.assertIn(str(ROOT / "references" / "run-json.md"), r.stderr)  # absolute, the project has no references/
        self.assertIn("did not write", r.stderr)  # a sibling explorer's parked file is not this agent's to fix
        runfile(out).write_text(json.dumps({"run_id": "r2", "build": "1", "pages": [{"route": "/x", "facts": 5}]}))
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest-pending", str(out.parent)],
            input='{"stop_hook_active": true}',
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(r.returncode, 0)  # already blocked once this turn: no loop
        recs = [json.loads(x) for x in (out.parent / "plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(  # the run and page every parked file is of; what the second stop left open
            [(r["type"], r["kind"], r.get("run"), r.get("slug"), len(r["items"])) for r in recs],
            [("stop_bounce", "parked", "a", "x", 1), ("notice", "bounce_unresolved", "a", "x", 1)],
        )

    def test_hook_entrypoint_never_fails(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest-pending", "/nonexistent"], capture_output=True
        )
        self.assertEqual(r.returncode, 0)

    def test_stop_hook_ignores_unset_project_dir(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        cmd = hooks["Stop"][0]["hooks"][0]["command"]
        other = Path(self.tmp.name) / "empty-cwd"
        other.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
        # Check with trace that unset CLAUDE_PROJECT_DIR never tests /qa-out (the gate script traced too; the
        # plugin's own folder masked: a checkout's path may hold the word)
        traced = cmd.replace(
            'sh "${CLAUDE_PLUGIN_ROOT}/hooks/when-qa.sh"', 'sh -x "${CLAUDE_PLUGIN_ROOT}/hooks/when-qa.sh"'
        )
        self.assertNotEqual(traced, cmd)
        r = subprocess.run(["bash", "-x", "-c", traced], cwd=other, env=env, input="{}", capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        # the gate's trace is there: the cwd's qa-out only (bash's xtrace quotes the brackets, dash's does not)
        self.assertIn("[ -d ./qa-out ]", r.stderr.replace("'", ""))
        self.assertNotIn("/qa-out", r.stderr.replace(str(ROOT), "<plugin>").replace("./qa-out", ""))

    def post(self, data, env=None):
        """Run the PostToolUse hook as Claude Code does: JSON on stdin, from the project folder."""
        r = subprocess.run(
            [sys.executable, str(ROOT / "hooks/posttooluse.py")],
            input=json.dumps(data),
            capture_output=True,
            text=True,
            cwd=self.proj,
            env={**os.environ, **(env or {})},
        )
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        if not r.stdout.strip():
            return ""
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], data.get("hook_event_name") or "PostToolUse")
        return out["additionalContext"]

    def test_post_tool_use_wiring(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        entry = hooks["PostToolUse"][0]
        self.assertEqual(entry["matcher"], "Bash|Write|Edit")  # Edit: a mapper fixing its rejected code map
        self.assertIn("/hooks/posttooluse.py", entry["hooks"][0]["command"])
        self.assertTrue(entry["hooks"][0]["command"].startswith(GATE))  # no Python start in unrelated projects
        failed = hooks["PostToolUseFailure"][0]  # a failed call fires only this event: a Write's too
        self.assertEqual(
            (failed["matcher"], failed["hooks"][0]["command"]), ("Bash|Write|Edit", entry["hooks"][0]["command"])
        )

    def marker_file(self):
        """The project's run marker, where ops.marker_start writes it: its home (made here)."""
        self.home.mkdir(parents=True, exist_ok=True)
        return self.home / ".active"

    def default_run(self, **m):
        """A run marker (a `qa-explore` run), as the hook reads it."""
        import time

        marker = self.marker_file()
        marker.write_text(json.dumps({"expires": time.time() + 3600, **m}))
        return marker

    def pw(self, cmd="playwright-cli -s=qa snapshot", agent="qa-sdet:qa-explorer", failed=False, tool="Bash"):
        """One call as Claude Code runs it: the guard first (its request line in the trace), then PostToolUse."""
        data = {"tool_name": tool, "agent_type": agent, "cwd": str(self.proj), "tool_input": {"command": cmd}}
        subprocess.run(
            [sys.executable, str(ROOT / "hooks/pretooluse.py")],
            input=json.dumps(data),
            capture_output=True,
            text=True,
            cwd=self.proj,
            check=True,
        )
        data["hook_event_name"] = "PostToolUseFailure" if failed else "PostToolUse"
        return self.post(data | ({"error": "Exit code 1"} if failed else {}))

    def test_an_explorer_hears_no_wind_down_however_long_it_runs(self):
        """No limits: a run goes until the agent reaches its verdict, whatever keys an older marker still holds."""
        import time

        self.default_run(max_turns=5, budget=20, used=19, deadline=time.time() + 30)
        self.assertEqual([self.pw(f"playwright-cli -s=qa click e{n}") for n in range(60)], [""] * 60)
        self.assertFalse((self.home / ".active.warned").exists())

    def test_the_progress_count_is_for_explorers_only(self):
        self.default_run()
        for agent in ("", "qa-sdet:qa-mapper", "qa-sdet:qa-reviewer", "qa-sdet:qa-crawler"):
            self.assertEqual([self.pw(f"playwright-cli click e{n}", agent=agent) for n in range(15)], [""] * 15, agent)
        self.assertFalse((self.home / ".active.progress").exists())

    def test_a_new_run_counts_from_zero(self):
        import time

        marker = self.default_run()
        for _ in range(7):
            self.pw()  # a look: no progress
        marker.write_text(json.dumps({"expires": time.time() + 7200}))  # the next explorer; stale progress stays
        self.assertEqual(self.pw(), "")  # the 8th look of the old run would be a spin

    def test_a_planted_or_malformed_progress_file_is_never_followed_and_never_fails(self):
        self.default_run()
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep")
        link = self.home / ".active.progress"
        link.symlink_to(victim)
        for n in range(15):
            self.assertEqual(self.pw(f"playwright-cli -s=qa click e{n}"), "")  # no count: the link is not trusted
        self.assertEqual(victim.read_text(), "keep")
        link.unlink()
        link.write_text("{oops\n[1]\n" + "\x00" * 50 + "\n")
        self.assertEqual(self.pw("playwright-cli -s=qa click e1"), "")
        link.unlink()
        os.mkfifo(link)  # opening it must neither block nor fail the hook
        self.assertEqual(self.pw("playwright-cli -s=qa click e1"), "")

    def bad_map(self, n):
        init = self.home / "init"
        init.mkdir(parents=True, exist_ok=True)
        f = init / f"code-map-frontend-{n}.json"
        f.write_text('{"area": "frontend", "scan_id": "missing"}')
        return f

    def test_a_mapper_hears_about_its_own_code_map_when_it_writes_it(self):
        env = {"QA_MEM_DB": str(Path(self.tmp.name) / "hook.db")}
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
        self.assertNotIn(sibling.name, note)  # a sibling's file is the sibling's to fix
        self.assertTrue(mine.with_name(mine.name + ".error").exists())
        # its fix with Edit is read again at once, and a fix that still fails says so
        mine.write_text('{"area": "frontend", "scan_id": "still-missing"}')
        edit = {"file_path": str(mine), "old_string": "missing", "new_string": "still-missing"}
        note = self.post(
            {"tool_name": "Edit", "agent_type": "qa-sdet:qa-mapper", "cwd": str(self.proj), "tool_input": edit}, env
        )
        self.assertIn(mine.name, note)
        self.assertIn("with Edit", note)

    def test_a_sibling_mappers_stop_no_longer_takes_the_authors_feedback(self):
        env = dict(os.environ, QA_MEM_DB=str(Path(self.tmp.name) / "hook.db"))
        f1, f2 = self.bad_map(1), self.bad_map(2)

        def stop(event, agent="qa-sdet:qa-mapper", **hin):
            return subprocess.run(
                [sys.executable, str(ROOT / "bin/qa-mem"), "ingest-pending", str(self.proj / "qa-out")],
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
                [sys.executable, str(ROOT / "bin/qa-mem"), "ingest-pending", str(self.proj / "qa-out")],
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

    def written(self, rel, body, agent="qa-sdet:qa-explorer"):
        f = self.proj / "qa-out/r" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
        return self.post(
            {
                "tool_name": "Write",
                "agent_type": agent,
                "cwd": str(self.proj),
                "tool_input": {"file_path": str(f), "content": body},
            },
            {"QA_MEM_DB": str(Path(self.tmp.name) / "hook.db")},
        )

    def test_a_broken_file_is_flagged_the_moment_it_is_written(self):
        """While the browser and the context are still there, not after the explorer stopped."""
        spec = "import { test } from '@playwright/test';\ntest.use({ baseURL: 'x', ...(process.env.STORAGE_STATE ? {} : {}) });\n"
        self.assertIn("no expect(", self.written("repro/BUG-1.spec.ts", spec))
        self.assertIn("## Steps", self.written("bugs/BUG-1.md", "# Title\n\n## Expected\nx — **Oracle:** AC-1\n"))
        self.assertIn(
            "facts",
            self.written(
                ".data/run-form.json", json.dumps({"run_id": "r", "pages": [{"route": "/x", "facts": "oops"}]})
            ),
        )
        self.assertIn("not valid JSON", self.written(".data/run-form.json", "{oops"))
        self.assertIn("stop_reason", self.written(".data/run-form.json", json.dumps({**run(), "stop_reason": "bored"})))
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "P-1"}],
            "cases": [{"id": "TC-1", "title": "a"}, {"id": "TC-1", "title": "b"}],
        }
        self.assertIn("repeats id TC-1", self.written(".data/plan.json", json.dumps(plan), agent=""))
        # an approval the tool can't read approves nothing: the coordinator hears it when it writes the plan
        plan = lambda v: json.dumps({"kind": "ticket", "tickets": [{"key": "P-1"}], "cases": [], "may_change": v})
        for odd in ("create zones", {"zones": "create"}, ["create zones", 7], ["none"]):
            said = self.written(".data/plan.json", plan(odd), agent="")
            self.assertIn("`may_change` must be a list of plain lines", said, odd)
        for fine in ([], ["create zones named qa-sdet-…"]):
            self.assertEqual(self.written(".data/plan.json", plan(fine), agent=""), "", fine)
        good = dict(run(facts=[{"kind": "note", "text": "ok"}]))
        self.assertEqual(self.written(".data/run-form.json", json.dumps(good)), "")

    def test_a_plan_hears_what_of_may_change_its_briefs_leave_out(self):
        """Found by the documentation audit: a brief passes on only the first MAY_CHANGE_LINES `may_change` lines, each
        cut to LINE_CHARS characters. The rest never reached the explorer, and its cases ended BLOCKED with no word why.
        """
        from qa_sdet import ops

        n, chars = ops.MAY_CHANGE_LINES, ops.LINE_CHARS
        plan = lambda v: json.dumps({"kind": "ticket", "tickets": [{"key": "P-1"}], "cases": [], "may_change": v})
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
        NOT BUGS are left out, and the stop check (audit.verify_run) wants every draft left in bugs/ listed."""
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

    def test_a_stuck_explorer_is_told_once_to_change_approach(self):
        import time

        self.marker_file().write_text(json.dumps({"expires": time.time() + 3600}))
        call = lambda cmd, failed=True: self.post(
            {
                "tool_name": "Bash",
                "agent_type": "qa-sdet:qa-explorer",
                "cwd": str(self.proj),
                "hook_event_name": "PostToolUseFailure" if failed else "PostToolUse",
                "tool_input": {"command": cmd},
                "error": "Exit code 1",
            }
        )
        click = "playwright-cli -s=qa click e5"
        self.assertEqual((call(click), call(click)), ("", ""))
        self.assertEqual(
            call("playwright-cli -s=qa click e9", failed=False), ""
        )  # real progress in between: it counts again
        self.assertEqual((call(click), call(click)), ("", ""))
        note = call(click)
        self.assertIn("click e5", note)
        self.assertIn("find", note)
        self.assertEqual(call(click), "")  # told once; it counts again from here

    def test_a_failure_that_alternates_with_looking_is_still_stuck(self):
        """snapshot, click e5 (fails), snapshot, click e5 (fails)...: a success that gets nowhere is no progress."""
        self.default_run()
        click, look = "playwright-cli -s=qa click e5", "playwright-cli -s=qa snapshot"
        seen = []
        for _ in range(3):
            seen += [self.pw(look), self.pw(click, failed=True)]
        self.assertEqual(seen[:-1], [""] * 5)
        self.assertIn("click e5", seen[-1])

    def test_a_different_failing_call_is_not_the_same_stuck(self):
        self.default_run()
        for n in range(1, 7):
            self.assertEqual(self.pw(f"playwright-cli -s=qa click e{n}", failed=True), "")

    def test_different_failing_locators_or_chains_are_not_the_same_stuck(self):
        """The explorer clicks by locator (`click "getByRole('button', { name: 'Save' })"`) and chains calls: three
        failing clicks on three buttons, or after one look, are three calls, not one call that failed 3 times."""
        role = "playwright-cli -s=qa click \"getByRole('button', { name: '%s' })\""
        for calls in (
            [role % n for n in ("Save", "Cancel", "Export")],
            [f"playwright-cli -s=qa snapshot | head -3; playwright-cli -s=qa click e{n}" for n in (1, 2, 3)],
        ):
            self.default_run()
            (self.home / ".active.progress").unlink(missing_ok=True)
            self.assertEqual([self.pw(c, failed=True) for c in calls], [""] * 3, calls[0])
        self.default_run()
        (self.home / ".active.progress").unlink(missing_ok=True)
        chain = "playwright-cli -s=qa snapshot | head -3; playwright-cli -s=qa click e7"
        note = [self.pw(chain, failed=True) for _ in range(3)][-1]  # the same chain 3 times is stuck
        self.assertIn("click", note)
        self.assertNotIn("`snapshot |` failed", note)  # never blamed on the look in front of it

    def test_a_spinning_explorer_is_nudged_once(self):
        """Repeating or alternating calls that open no new state and write nothing burn the turns."""
        self.default_run()
        # next page, previous page: the first of each is new, the rest repeat them
        seen = [self.pw(f"playwright-cli -s=qa click e{12 + n % 2}") for n in range(12)]
        self.assertEqual(seen[:9], [""] * 9)
        self.assertIn("8 browser calls", seen[9])
        self.assertEqual(seen[10:], ["", ""])  # once

    def test_a_shortcut_past_a_persons_action_is_named_once_a_kind(self):
        """A fill sets a value with no key, a mousedown presses wherever the pointer is, an eval that clicks, submits or
        sends events skips what a person's action meets: the explorer hears the person's way once a kind (each can be a
        justified exception: a color or date input, setup, a server-boundary probe, so it is never refused)."""
        self.default_run()
        note = self.pw("playwright-cli -s=qa fill \"getByLabel('Name')\" qa-sdet-1")
        for word in ("`fill`", "Control+a", "Backspace", '["type", "<locator>", "<text>"]', "color"):
            self.assertIn(word, note)
        self.assertEqual(self.pw("playwright-cli -s=qa fill e5 x"), "")  # once
        self.assertIn("`mousedown`", self.pw("playwright-cli -s=qa mousemove 10 10 && playwright-cli -s=qa mousedown"))
        self.assertEqual(self.pw("playwright-cli -s=qa mousedown"), "")
        evals = [
            "playwright-cli -s=qa --raw eval \"document.querySelector('form').requestSubmit()\"",
            "playwright-cli -s=qa eval \"el => el.dispatchEvent(new Event('input', {bubbles: true}))\" e5",
            "playwright-cli -s=qa eval \"document.querySelector('#save').click()\"",
            'playwright-cli -s=qa eval "document.forms[0].submit ()"',
            "playwright-cli -s=qa eval \"Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')\"",
        ]
        for i, cmd in enumerate(evals):
            with self.subTest(cmd=cmd):
                if i:
                    self.assertEqual(self.pw(cmd), "")
                else:
                    self.assertIn("Server-boundary probes", self.pw(cmd))
        logged = [e for e in self._read_plugin_log() if e.get("kind") == "interaction_shortcut"]
        self.assertEqual([(e["type"], e["shortcut"], e["agent"]) for e in logged],
                         [("nudge", s, "qa-explorer") for s in ("fill", "mousedown", "eval_dom")])  # fmt: skip
        for cmd in evals[1:]:  # each eval form is one, heard again once the run's trace forgot the first
            with self.subTest(cmd=cmd):
                (self.home / ".active.progress").unlink(missing_ok=True)
                self.assertIn("Server-boundary probes", self.pw(cmd))

    def test_a_persons_actions_and_reads_hear_no_shortcut_note(self):
        self.default_run()
        for cmd in (
            "playwright-cli -s=qa click \"getByLabel('Name')\" && playwright-cli -s=qa press Control+a && "
            "playwright-cli -s=qa press Backspace && playwright-cli -s=qa type 'qa-sdet-1'",
            "playwright-cli -s=qa drag e3 e7 && playwright-cli -s=qa hover e2 && playwright-cli -s=qa mousewheel 0 300",
            "playwright-cli -s=qa --raw eval \"document.querySelector('#count').textContent\"",
            "playwright-cli -s=qa --raw eval \"[...document.querySelectorAll('[onclick]')].length\"",
            'qa-mem run-cases \'/p\' --slug form --steps \'{"TC-1": [["type", "#a", "x"]]}\'',
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.pw(cmd), "")
        self.assertEqual(self.pw("playwright-cli -s=qa fill e5 x", failed=True), "")  # a fill that failed set nothing
        self.assertEqual(self.pw("playwright-cli -s=qa fill e5 x", agent=""), "")  # the user's own session
        self.assertEqual([e for e in self._read_plugin_log() if e.get("kind") == "interaction_shortcut"], [])

    def test_a_word_that_sends_a_call_to_the_slow_check_is_named_once(self):
        """One word the guard doesn't approve (jq reading a file of filters, a loop) makes the whole call wait for Claude
        Code's own permission check, some 5 s against under 1: the explorer hears which word, once per word."""
        self.default_run()
        self.assertEqual(self.pw("playwright-cli -s=qa snapshot | sed -n '1,5p'"), "")  # approved: nothing to say
        self.assertEqual(self.pw("playwright-cli -s=qa snapshot | jq . || true"), "")  # approved too (was: slow)
        note = self.pw("playwright-cli -s=qa snapshot | jq -f x")
        self.assertIn("`jq`", note)
        self.assertIn("grep", note)  # it names the shapes that are approved
        self.assertEqual(self.pw("playwright-cli -s=qa requests | jq env"), "")  # once per word
        self.assertIn("`for`", self.pw("for i in 1 2; do playwright-cli -s=qa find x; done"))
        self.assertEqual(self.pw("playwright-cli -s=qa goto https://evil.example"), "")  # a denial has its own message
        self.assertEqual(self.pw("git status | jq .", agent=""), "")  # the main session isn't the explorer

    def test_pi_hears_no_claude_code_permission_check_note(self):
        """Pi has no permission check of its own to wait for: the note would only cost tokens."""
        self.default_run()
        with mock.patch.dict(os.environ, {"QA_SDET_HOST": "pi"}):
            self.assertEqual(self.pw("playwright-cli -s=qa snapshot | jq -f x"), "")
            self.assertEqual(self.pw("playwright-cli -s=qa click \"getByRole('button', { name: 'Delete' })\""), "")
        self.assertIn("Claude Code's own permission check", self.pw("playwright-cli -s=qa requests | jq -f y"))

    def test_a_click_on_delete_or_remove_runs_at_once_with_no_note(self):
        """No press is held for its control's name, so there is no wait to explain, and no hook error either."""
        self.default_run()
        self.assertEqual(self.pw("playwright-cli -s=qa click \"getByRole('button', { name: 'Delete' })\""), "")
        self.assertEqual(self.pw("playwright-cli -s=qa click \"getByTestId('row-remove')\""), "")
        kinds = [(r.get("type"), r.get("kind")) for r in self._read_plugin_log()]
        self.assertNotIn(("nudge", "slow_call"), kinds)
        self.assertNotIn("hook_error", [t for t, _ in kinds])

    def progress(self):
        """The result lines of the trace (the guard's request lines, t q, aside)."""
        lines = [json.loads(x) for x in (self.home / ".active.progress").read_text().splitlines()]
        return [r for r in lines if r.get("t") != "q"]

    def test_each_result_line_names_the_verbs_its_call_ran(self):
        """Found live: a chain's line named its first browser verb only and a qa-mem call none, so a run's `find`,
        `snapshot` and `generate-locator` calls could not be counted without the transcript. Verbs only, never an
        argument: that can be a word of page text or a typed value."""
        self.default_run()
        self.pw("playwright-cli -s=qa click e1 2>&1 | head -2; sleep 1; playwright-cli -s=qa find 'Delete Variant'")
        self.pw(
            "python3 \"/p/bin/qa-mem\" evidence x.png --label 'Saved 131'; playwright-cli -s=qa --raw generate-locator e1"
        )
        self.pw("grep -c Saved qa-out/x.log")
        chain, mixed, other = [r for r in self.progress() if r["t"] != "n"]  # a slow-call hint aside
        self.assertEqual(chain["v"], "click find")
        self.assertEqual(mixed["v"], "qa-mem:evidence generate-locator")
        self.assertNotIn("v", other)

    def test_each_result_line_carries_its_time_its_call_id_and_the_key_of_its_command(self):
        """The other half of the guard's request line: the trace pairs the two by id (else by key) to time each call."""
        import hashlib
        import time

        d = self.rundir("2026-11-25-PROJ-1")
        self.default_run(run_dir=str(d), slug="form")
        base = {"agent_type": "qa-sdet:qa-explorer", "cwd": str(self.proj), "hook_event_name": "PostToolUse"}
        t = time.time()
        for cmd, n in (("playwright-cli -s=qa click e1", 1), ("qa-mem card  /x", 2)):
            self.post({**base, "tool_name": "Bash", "tool_input": {"command": cmd}, "tool_use_id": f"toolu_{n}"})
        self.pw("playwright-cli -s=qa snapshot")  # no id in the input: none on the line
        pw, other, look = self.progress()
        key = lambda c: hashlib.sha1(" ".join(c.split()).encode(), usedforsecurity=False).hexdigest()[:12]
        self.assertEqual((pw["t"], pw["id"], pw["k"]), ("pw", "toolu_1", key("playwright-cli -s=qa click e1")))
        self.assertEqual((other["t"], other["id"], other["k"]), ("o", "toolu_2", key("qa-mem card /x")))
        self.assertNotIn("id", look)
        for r in (pw, other, look):
            self.assertTrue(t <= r["ts"] <= time.time() and round(r["ts"], 3) == r["ts"])
            self.assertNotIn("f", r)

    def test_the_guards_request_lines_count_for_no_spin_and_no_failure(self):
        marker = self.default_run()
        e = json.loads(marker.read_text())["expires"]
        seen = []
        for _ in range(8):
            with (self.home / ".active.progress").open("a") as f:
                f.write(json.dumps({"e": e, "t": "q", "ts": 1.0, "d": "c", "w": "jq", "k": "k", "p": 1}) + "\n")
            seen.append(self.pw("playwright-cli -s=qa click e5", failed=True))
        self.assertEqual(seen[:2], ["", ""])
        self.assertIn("failed 3 times", seen[2])  # a request line is no progress, even one that says p
        self.assertIn("8 browser calls", seen[7])

    def test_the_write_of_the_run_json_marks_when_the_cases_were_done(self):
        d = self.rundir("2026-11-25-PROJ-1")
        self.default_run(run_dir=str(d), slug="form")
        write = lambda f: self.post(
            {
                "tool_name": "Write",
                "agent_type": "qa-sdet:qa-explorer",
                "cwd": str(self.proj),
                "tool_input": {"file_path": str(f), "content": "{}"},
            }
        )
        write(d / "bugs/BUG-1.md")
        write(d / ".data/run-other.json")  # another page's run file: not this run's checkpoint
        write(Path("qa-out", d.name, ".data/run-form.json"))  # relative to the cwd: the same file
        self.assertEqual([r.get("f") for r in self.progress()], [None, None, "run"])
        self.assertEqual({r["t"] for r in self.progress()}, {"w"})

    def test_the_call_that_gives_the_last_given_case_its_status_marks_when_the_cases_were_done(self):
        """The tool writes the run file now: the trace's mark is the first `qa-mem case` or `record` after which every
        case the brief gave has a status, once. Recording a result is progress, as writing a file was."""
        from support import PLAN

        d = self.rundir("2026-11-30-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        (d / ".data/brief-form.md").write_text("route: /form\n")
        self.default_run(run_dir=str(d), slug="form")
        f = d / ".data/run-form.json"

        def case(n, cmd="case"):  # the run file as that call left it
            f.write_text(
                json.dumps({"run_id": "r", "cases": [{"id": f"TC-{i}", "status": "PASS"} for i in range(1, n + 1)]})
            )
            self.pw(f"qa-mem {cmd} '{d}' --slug form TC-{n} PASS --note x")

        case(1)
        self.pw("playwright-cli -s=qa snapshot")
        case(2)
        self.pw(f"qa-mem record '{d}' --slug form '{{\"summary\": \"s\"}}'")  # a later call: no second mark
        self.pw("qa-mem card /form")
        self.assertEqual([r.get("f") for r in self.progress()], [None, None, "run", None, None])
        self.assertEqual([r.get("p") for r in self.progress()], [1, 0, 1, 1, 0])
        # a resumed page: only the cases given this time (dispatch saved them in prior-<slug>.json)
        (self.home / ".active.progress").unlink()
        (d / ".data/prior-form.json").write_text(json.dumps({"given": ["TC-1"], "run": {}}))
        case(1, cmd="record")
        self.assertEqual([r.get("f") for r in self.progress()], ["run"])

    def cases_recorded(self, mode="ticket"):
        """A run on /form whose one given case the explorer just recorded: the progress file has its cases-done mark."""
        from support import PLAN

        d = self.rundir("2026-11-30-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:1]})
        (d / ".data/brief-form.md").write_text("route: /form\n")
        self.default_run(run_dir=str(d), slug="form", mode=mode)
        (d / ".data/run-form.json").write_text(json.dumps({"run_id": "r", "cases": [{"id": "TC-1", "status": "PASS"}]}))
        self.assertEqual(self.pw(f"qa-mem case '{d}' --slug form TC-1 PASS --note x"), "")
        self.assertEqual([r.get("f") for r in self.progress()], ["run"])
        return d

    def test_a_ticket_run_hears_once_that_its_extras_budget_is_spent_after_10_calls(self):
        """Half of a measured ticket run went to the time after its cases: about 10 calls of boundary values and
        re-checks are worth it, then it closes. A nudge, never a deny, once."""
        d = self.cases_recorded()
        seen = [self.pw(f"playwright-cli -s=qa click e{n}") for n in range(1, 13)]  # new clicks: no spin, no stuck
        self.assertEqual(seen[:9], [""] * 9)
        self.assertEqual(seen[9], f"qa-sdet: extras budget spent: run qa-mem finish '{d}' --slug form")
        self.assertEqual(seen[10:], ["", ""])  # once
        nudges = [e for e in self._read_plugin_log() if e.get("kind") == "extras"]
        self.assertEqual(len(nudges), 1)
        self.assertEqual((nudges[0]["type"], nudges[0]["agent"], nudges[0]["slug"]), ("nudge", "qa-explorer", "form"))

    def test_two_calls_sent_together_that_cross_the_extras_budget_together_get_one_nudge(self):
        """Parallel calls run their hooks side by side: each read the progress file before the other wrote its line, so
        each saw the budget spent by its own call and both said so (two notes, two plugin-log lines)."""
        self.cases_recorded()
        for n in range(1, 10):
            self.pw(f"playwright-cli -s=qa click e{n}")  # 9 calls after the cases: the next one is the 10th
        script = """
import json, sys
sys.path.insert(0, sys.argv[1])
import posttooluse
call = lambda n: {"tool_name": "Bash", "agent_type": "qa-sdet:qa-explorer", "cwd": sys.argv[2],
                  "hook_event_name": "PostToolUse", "tool_input": {"command": f"playwright-cli -s=qa click e{n}"}}
real, state = posttooluse.read_progress, sys.argv[3]
marker = json.load(open(sys.argv[4]))["expires"]
stale = real(__import__("pathlib").Path(state), marker)  # what both hooks read before either wrote its line
heard = [posttooluse.run_feedback(call(10), "qa-explorer")]
reads = iter([stale])  # the second hook's first read is the old one; a later read sees the file as it is
posttooluse.read_progress = lambda path, expires: next(reads, None) or real(path, expires)
heard.append(posttooluse.run_feedback(call(11), "qa-explorer"))
print(json.dumps(heard))
"""
        args = [str(ROOT / "hooks"), str(self.proj), str(self.home / ".active.progress"), str(self.home / ".active")]
        r = subprocess.run([sys.executable, "-c", script, *args], capture_output=True, text=True, cwd=self.proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        heard = json.loads(r.stdout)
        self.assertEqual(len([h for h in heard if h]), 1, heard)
        self.assertEqual(len([e for e in self._read_plugin_log() if e.get("kind") == "extras"]), 1)

    def test_a_ticket_run_hears_it_two_minutes_after_its_cases_by_the_progress_times(self):
        import time

        d = self.cases_recorded()
        self.assertEqual(self.pw("playwright-cli -s=qa click e1"), "")
        lines = self.progress()
        lines[0]["ts"] = round(time.time() - 121, 3)  # the cases were done 121 s ago
        (self.home / ".active.progress").write_text("".join(json.dumps(r) + "\n" for r in lines))
        self.assertIn(f"run qa-mem finish '{d}' --slug form", self.pw("playwright-cli -s=qa click e2"))
        self.assertEqual(self.pw("playwright-cli -s=qa click e3"), "")

    def test_an_explore_run_has_no_extras_budget(self):
        self.cases_recorded("explore")
        self.assertEqual([self.pw(f"playwright-cli -s=qa click e{n}") for n in range(1, 13)], [""] * 12)

    def test_qa_mem_finish_is_never_told_to_run_qa_mem_finish(self):
        d = self.cases_recorded()
        self.assertEqual([self.pw(f"playwright-cli -s=qa click e{n}") for n in range(1, 10)], [""] * 9)
        self.assertEqual(self.pw(f"qa-mem finish '{d}' --slug form"), "")  # the 10th call is the one it asks for
        self.assertEqual(self.pw(f"qa-mem record '{d}' --slug form '{{\"summary\": \"s\"}}'"), "")  # judged after it
        self.assertEqual(self.pw(f"qa-mem finish '{d}' --slug form --close"), "")
        self.assertFalse([e for e in self._read_plugin_log() if e.get("kind") == "extras"])

    def test_a_qa_mem_finish_that_failed_does_not_silence_the_extras_budget(self):
        """Found in audit: any call whose verbs named qa-mem:finish counted as `finish has run`, a failed one too (it
        saved nothing and closed nothing), so the notice that tells the explorer to run it again never came."""
        d = self.cases_recorded()
        self.assertEqual([self.pw(f"playwright-cli -s=qa click e{n}") for n in range(1, 9)], [""] * 8)
        self.assertEqual(self.pw(f"qa-mem finish '{d}' --slug form", failed=True), "")  # the 9th call: failed
        self.assertEqual(
            self.pw("playwright-cli -s=qa click e9"),
            f"qa-sdet: extras budget spent: run qa-mem finish '{d}' --slug form",
        )
        calls = [r for r in self.progress() if r["t"] in ("o", "pw")]
        self.assertEqual([r["ok"] for r in calls][-2:], [0, 1])  # the line says which call failed

    def test_a_qa_mem_finish_chained_with_a_browser_call_that_failed_is_not_one_that_ran(self):
        d = self.cases_recorded()
        self.assertEqual([self.pw(f"playwright-cli -s=qa click e{n}") for n in range(1, 9)], [""] * 8)
        self.pw(f"qa-mem finish '{d}' --slug form; playwright-cli -s=qa click e8", failed=True)
        self.assertIn("extras budget spent", self.pw("playwright-cli -s=qa click e9"))

    def test_an_empty_search_is_not_a_failed_tool_call(self):
        """grep exits 1 when it finds nothing: an answer, not a failure worth a plugin-log line."""
        self.home.mkdir(parents=True, exist_ok=True)  # the plugin log's folder
        fail = lambda cmd, err="Exit code 1": self.post(
            {
                "tool_name": "Bash",
                "agent_type": "qa-sdet:qa-explorer",
                "cwd": str(self.proj),
                "hook_event_name": "PostToolUseFailure",
                "tool_input": {"command": cmd},
                "error": err,
            }
        )
        quiet = [
            "playwright-cli -s=qa snapshot | grep -n Save",
            ("playwright-cli -s=qa snapshot | grep -c 'Save|Cancel'", ""),
            "playwright-cli -s=qa click e1 && playwright-cli -s=qa snapshot | egrep -i 'saved'",
            "fgrep -q x qa-out/r/.data/requests-form.log",
            ("grep Save qa-out/r/scratch/page.yml", "Exit code 1\n"),
        ]
        logged = [
            "playwright-cli -s=qa snapshot | grep -n Save | head -3",  # not grep's exit
            "grep -n Save page.yml; playwright-cli -s=qa click e1",  # the browser call failed
            ("playwright-cli -s=qa snapshot | grep Save", "Exit code 2\ngrep: bad regex"),
            ("playwright-cli -s=qa snapshot | grep Save", "Exit code 1\nError: the browser is closed"),
            "playwright-cli -s=qa find 'grep'",
            "grep 'unclosed",
        ]
        for c in quiet + logged:
            fail(*(c if isinstance(c, tuple) else (c,)))
        cmds = [r["cmd"] for r in self._read_plugin_log() if r["type"] == "tool_fail"]
        self.assertEqual(len(cmds), len(logged), cmds)
        for c in logged:
            self.assertIn(" ".join((c if isinstance(c, tuple) else (c,))[0].split()), cmds)

    def test_a_new_interaction_or_a_file_written_is_progress(self):
        self.default_run()
        for n in range(1, 31):  # 30 different clicks, each looked at: never a spin
            self.assertEqual(self.pw(f"playwright-cli -s=qa click e{n}"), "")
            self.assertEqual(self.pw("playwright-cli -s=qa snapshot"), "")
        for _ in range(7):
            self.pw("playwright-cli -s=qa find 'Save'")
        self.pw(tool="Write", cmd="")  # a file written: the count starts again
        self.assertEqual([self.pw("playwright-cli -s=qa find 'Save'") for _ in range(7)], [""] * 7)
        self.assertEqual(self.pw("qa-mem evidence x.png --selector body --label a"), "")  # an image is a file too
        self.assertEqual([self.pw("playwright-cli -s=qa eval 'document.title'") for _ in range(7)], [""] * 7)

    def test_cases_run_from_a_step_script_are_progress(self):  # qa-mem run-cases: every case's checks to judge
        self.default_run()
        self.assertEqual([self.pw("playwright-cli -s=qa find 'Save'") for _ in range(7)], [""] * 7)
        self.assertEqual(self.pw("qa-mem run-cases x --slug s --steps '{}'"), "")
        self.assertEqual([self.pw("playwright-cli -s=qa find 'Saved'") for _ in range(7)], [""] * 7)

    def test_a_failed_interaction_is_not_progress(self):
        self.default_run()
        seen = [self.pw(f"playwright-cli -s=qa fill e{n} 'x'", failed=True) for n in range(8)]
        self.assertEqual(seen[:7], [""] * 7)
        self.assertIn("8 browser calls", seen[7])

    def test_calls_that_are_not_browser_calls_neither_count_nor_reset_the_spin(self):
        self.default_run()
        seen = []
        for _ in range(8):
            seen += [self.pw("playwright-cli -s=qa snapshot"), self.pw("qa-mem card /x")]
        self.assertEqual(seen[:14], [""] * 14)
        self.assertIn("8 browser calls", seen[14])

    def explorer_stop(
        self, run_dir, event="SubagentStop", agent="qa-sdet:qa-explorer", active=False, transcript=None, agent_id=None
    ):
        env = dict(os.environ, QA_MEM_DB=str(Path(self.tmp.name) / "hook.db"))
        hin = {"hook_event_name": event, "agent_type": agent, "stop_hook_active": active}
        if agent_id:
            hin["agent_id"] = agent_id
        return subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest-pending", str(self.proj / "qa-out")],
            capture_output=True,
            text=True,
            env=env,
            input=json.dumps({**hin, **({"agent_transcript_path": str(transcript)} if transcript else {})}),
        )

    def transcript(self, name, first, later=()):
        """A subagent's transcript as Claude Code keeps it: one JSON record a line, the prompt it was given first."""
        f = Path(self.tmp.name) / "subagents" / f"agent-{name}.jsonl"
        f.parent.mkdir(exist_ok=True)
        lines = [{"type": "user", "message": {"role": "user", "content": first}}]
        lines += [
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": x}]}}
            for x in later
        ]
        f.write_text("".join(json.dumps(x) + "\n" for x in lines))
        return f

    @staticmethod
    def said(f, *usages, model="claude-haiku-5-5"):
        """Append the model's replies to a transcript: (message id, input, cache read, cache write, output) each. Claude
        Code writes one line per content block, so one reply can show up on several lines with the same id."""
        with f.open("a") as fh:
            for mid, i, cr, cw, o in usages:
                usage = {
                    "input_tokens": i,
                    "cache_read_input_tokens": cr,
                    "cache_creation_input_tokens": cw,
                    "output_tokens": o,
                }
                msg = {"id": mid, "role": "assistant", "model": model, "usage": usage, "content": []}
                fh.write(json.dumps({"type": "assistant", "message": msg}) + "\n")

    def test_a_stopping_explorer_or_mapper_logs_what_its_requests_cost_in_tokens(self):
        """The model's token use per agent, from its own transcript: the peak prompt of one request is what Haiku's
        price step at 100K tokens reads, so the work laptop can tell whether its pages cross it."""
        import time

        d = self.rundir("2026-11-30-explore", plan={"kind": "explore", "tickets": [], "cases": []})
        (d / ".data/brief-notes.md").write_text("route: /notes\nmode: explore\n")
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "notes"})
        )
        t = self.transcript("e1", f"brief={d}/.data/brief-notes.md\nRead the brief first: it is your input.")
        self.said(t, ("m1", 3, 20000, 5000, 400), ("m1", 3, 20000, 5000, 400), ("m2", 2, 95000, 10000, 900))
        self.explorer_stop(d, transcript=t, agent_id="e1")  # the stop check may bounce it: the usage is logged anyway
        mapper = self.transcript("m9", "area=frontend\nscan=/x/scan-frontend-2.json\nout=/x/code-map-frontend-2.json")
        self.said(mapper, ("k1", 10, 0, 30000, 2000), model="claude-haiku-5-5")
        self.explorer_stop(d, agent="qa-sdet:qa-mapper", transcript=mapper)
        self.explorer_stop(d, agent="qa-sdet:qa-mapper", transcript=Path(self.tmp.name) / "gone.jsonl")
        self.explorer_stop(d, agent="qa-sdet:qa-mapper", transcript=self.transcript("m0", "no replies yet"))
        self.explorer_stop(d, event="Stop", agent="", transcript=t)  # the main session's stop: not an agent's
        got = [r for r in self._read_plugin_log() if r["type"] == "agent_usage"]
        for r in got:
            del r["ts"], r["v"], r["type"]
        self.assertEqual(
            got,
            [
                {
                    "role": "qa-explorer",
                    "agent": "e1",
                    "slug": "notes",
                    "run": d.name,
                    "models": ["claude-haiku-5-5"],
                    "requests": 2,
                    "peak_prompt": 105002,
                    "over_100k": 1,
                    "input": 5,
                    "cache_read": 115000,
                    "cache_write": 15000,
                    "output": 1300,
                },
                {
                    "role": "qa-mapper",
                    "agent": "agent-m9",
                    "out": "code-map-frontend-2.json",
                    "models": ["claude-haiku-5-5"],
                    "requests": 1,
                    "peak_prompt": 30010,
                    "over_100k": 0,
                    "input": 10,
                    "cache_read": 0,
                    "cache_write": 30000,
                    "output": 2000,
                },
            ],
        )

    def test_a_resumed_explorer_is_checked_on_its_own_page_not_the_newest(self):
        """Found live: an explorer resumed after the next page was dispatched was told by its stop check to close the
        newer page's run (the run marker names the newest dispatch). The explorer's own transcript names its brief
        in its first line; a brief named later (page text, a tool result) is not its own."""
        import time

        d = self.rundir("2026-11-28-explore", plan={"kind": "explore", "tickets": [], "cases": []})
        for slug, route in (("a", "/a"), ("b", "/b")):
            (d / f".data/brief-{slug}.md").write_text(f"route: {route}\nmode: explore\nrun_id: explore-{slug}-1\n")
        done = {"run_id": "explore-a-1", "status": "COMPLETED", "stop_reason": "saturated", "summary": "s", "pages": []}
        (d / ".data/run-a.json").write_text(json.dumps(done))
        for name in ("requests-a.log", "console-a.log"):  # finish saved them
            (d / ".data" / name).write_text("")
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "b"})
        )
        mine = self.transcript("a", f"brief={d}/.data/brief-a.md\nRead the brief first: it is your input.")
        r = self.explorer_stop(d, transcript=mine)
        self.assertEqual((r.returncode, r.stderr), (0, ""))  # its own page is closed: nothing to do
        r = self.explorer_stop(d)  # no transcript: the marker's page, as before
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--slug b", r.stderr)
        steered = self.transcript("x", "brief=/elsewhere/qa-out/r/.data/brief-a.md", [f"brief={d}/.data/brief-a.md"])
        r = self.explorer_stop(d, transcript=steered)  # no brief of this run folder in its prompt: the marker's page
        self.assertIn("--slug b", r.stderr)

    def test_an_explorer_that_stops_unfinished_gets_one_turn_to_finish(self):
        import time

        from support import PLAN

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        (d / ".data/brief-form.md").write_text("# Explorer brief: /form\nroute: /form\n")
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "form"})
        )
        r = self.explorer_stop(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("run-form.json", r.stderr)
        self.assertEqual(self.explorer_stop(d, active=True).returncode, 0)  # one extra turn, never a loop
        self.assertEqual(
            self.explorer_stop(d, event="Stop", agent="").returncode, 0
        )  # the main session isn't the explorer
        (d / "bugs/BUG-1.md").write_text("# t\n")
        runfile_ = d / ".data/run-form.json"
        runfile_.write_text(json.dumps({**run(), "run_id": "r1", "cases": [{"id": "TC-1", "status": "PASS"}]}))
        r = self.explorer_stop(d)
        self.assertEqual(r.returncode, 2)
        for want in ("TC-2", "BUG-1", "requests-form.log"):
            self.assertIn(want, r.stderr)
        for kind in ("requests", "console"):
            (d / f".data/{kind}-form.log").write_text("")
        (d / "bugs/BUG-1.md").unlink()
        runfile_.write_text(
            json.dumps(
                {
                    **run(),
                    "run_id": "r1",
                    "cases": [
                        {"id": "TC-1", "status": "PASS", "actual": "Saved"},
                        {"id": "TC-2", "status": "NOT_RUN", "notes": "time"},
                    ],
                }
            )
        )
        r = self.explorer_stop(d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_re_run_that_lists_only_its_case_is_merged_before_the_stop_check_and_memory(self):
        """The resumed explorer writes only what it ran: the tool puts the earlier results and bug back first."""
        import sqlite3
        import time

        from support import PLAN

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        (d / ".data/brief-form.md").write_text("# Explorer brief: /form\nroute: /form\n")
        for kind in ("requests", "console"):
            (d / f".data/{kind}-form.log").write_text("")
        bug = {"route": "/form", "title": "Saves 131", "symptom": "saves 131", "draft_path": "bugs/BUG-1.md"}
        earlier = {**run(), "run_id": "r1", "status": "INCOMPLETE", "bugs": [bug]}
        earlier["cases"] = [
            {"id": "TC-1", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1"},
            {"id": "TC-2", "status": "NOT_RUN", "notes": "time"},
        ]
        (d / ".data/prior-form.json").write_text(json.dumps({"given": ["TC-2"], "run": earlier}))
        cases = [{"id": "TC-2", "status": "PASS", "actual": "Error shown"}]
        (d / ".data/run-form.json").write_text(json.dumps({**run(), "run_id": "r2", "cases": cases}))
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "form"})
        )
        r = self.explorer_stop(d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        merged = json.loads((d / ".data/run-form.json").read_text())
        self.assertEqual([(c["id"], c["status"]) for c in merged["cases"]], [("TC-1", "FAIL"), ("TC-2", "PASS")])
        con = sqlite3.connect(Path(self.tmp.name) / "hook.db")
        try:
            self.assertEqual(con.execute("SELECT title FROM bugs").fetchall(), [("Saves 131",)])
        finally:
            con.close()

    def test_a_pass_or_fail_without_what_was_seen_and_a_fail_without_a_bug_are_sent_back(self):
        import time

        from support import PLAN

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:3]})
        (d / ".data/brief-form.md").write_text("# Explorer brief: /form\nroute: /form\n")
        for kind in ("requests", "console"):
            (d / f".data/{kind}-form.log").write_text("")
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "form"})
        )
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": " "},
            {"id": "TC-2", "status": "FAIL", "actual": "Saved 131"},
            {"id": "TC-3", "status": "fail", "actual": "", "bug": "BUG-1"},
        ]
        (d / ".data/run-form.json").write_text(json.dumps({**run(), "run_id": "r1", "cases": cases}))
        r = self.explorer_stop(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("TC-1, TC-3 need `actual`", r.stderr)
        self.assertIn("TC-2 failed without a `bug`", r.stderr)
        self.assertNotIn("TC-2 need", r.stderr)
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": "Saved"},
            {"id": "TC-2", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1"},
            {"id": "TC-3", "status": "NOT_RUN", "notes": "time"},
        ]
        (d / ".data/run-form.json").write_text(json.dumps({**run(), "run_id": "r1", "cases": cases}))
        r = self.explorer_stop(d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def _read_plugin_log(self, proj=None):
        p = core.qa_out_of(proj or self.proj) / "plugin-log.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.is_file() else []

    def test_hooks_and_marker_stop_record_nudges_tool_fails_bounces_and_run_summaries(self):
        from support import PLAN

        from qa_sdet import ops

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        (d / ".data/brief-form.md").write_text("# Explorer brief: /form\nroute: /form\n")
        ops.marker_start(self.proj, run_dir=d, slug="form")
        # 3 failed playwright-cli calls -> tool_fail + stuck nudge
        for _ in range(3):
            self.pw("playwright-cli -s=qa click e5", failed=True)
        # Unrelated main-session Bash failure is NOT logged; qa-mem failure IS logged
        self.post(
            {
                "tool_name": "Bash",
                "agent_type": "",
                "cwd": str(self.proj),
                "hook_event_name": "PostToolUseFailure",
                "tool_input": {"command": "git status"},
                "error": "Exit 1",
            }
        )
        self.post(
            {
                "tool_name": "Bash",
                "agent_type": "",
                "cwd": str(self.proj),
                "hook_event_name": "PostToolUseFailure",
                "tool_input": {"command": "qa-mem doctor"},
                "error": "Exit 1",
            }
        )
        # Broken bug draft -> file_lint nudge
        self.written("bugs/BUG-1.md", "# Title\n")
        # Explorer stop bounce -> stop_bounce
        self.assertEqual(self.explorer_stop(d).returncode, 2)
        # Write a run file and stop marker -> run_summary
        (d / ".data/run-form.json").write_text(
            json.dumps(
                {
                    **run(build="unknown"),
                    "run_id": "r1",
                    "mode": "ticket",
                    "status": "INCOMPLETE",
                    "stop_reason": "diminishing_returns",
                    "cases": [{"id": "TC-1", "status": "PASS", "actual": "ok"}, {"id": "TC-2", "status": "NOT_RUN"}],
                }
            )
        )
        ops.marker_stop(self.proj)

        recs = self._read_plugin_log()
        types = [r["type"] for r in recs]
        self.assertIn("tool_fail", types)
        self.assertIn("nudge", types)
        self.assertIn("stop_bounce", types)
        self.assertIn("run_summary", types)
        cmds = [r["cmd"] for r in recs if r["type"] == "tool_fail"]
        self.assertTrue(any("click e5" in c for c in cmds))
        self.assertTrue(any("qa-mem doctor" in c for c in cmds))
        self.assertFalse(any("git status" in c for c in cmds))
        nudges = {(r["kind"], r.get("file_kind")) for r in recs if r["type"] == "nudge"}
        self.assertIn(("stuck", None), nudges)
        self.assertIn(("file_lint", "draft"), nudges)
        summaries = [r for r in recs if r["type"] == "run_summary"]
        self.assertEqual(len(summaries), 1)
        self.assertEqual(
            (
                summaries[0]["status"],
                summaries[0]["stop_reason"],
                summaries[0]["build_known"],
                summaries[0]["missing_run_file"],
            ),
            ("INCOMPLETE", "diminishing_returns", False, False),
        )
        self.assertGreaterEqual(summaries[0]["turns"], 3)

        # Missing run file on marker_stop is explicitly flagged
        ops.marker_start(self.proj, run_dir=d, slug="ghost")
        ops.marker_stop(self.proj)
        summaries = [r for r in self._read_plugin_log() if r["type"] == "run_summary"]
        self.assertEqual((summaries[-1]["status"], summaries[-1]["missing_run_file"]), ("MISSING", True))

    def test_a_live_runs_events_name_its_run_slug_and_run_id(self):
        """The plugin log joins a run's failures, nudges, bounces, token use and summary by its run id (ops.dispatch
        writes it into the brief and the marker); a stop the explorer was already bounced from is never bounced again,
        and what it left open is logged."""
        from support import PLAN, cli

        from qa_sdet import ops

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        rid = "ticket-form-20261125-1000"
        (d / ".data/brief-form.md").write_text(f"# Explorer brief: /form\nroute: /form\nrun_id: {rid}\n")
        ops.marker_start(self.proj, run_dir=d, slug="form", mode="ticket", run_id=rid)
        for _ in range(3):
            self.pw("playwright-cli -s=qa click e5", failed=True)
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.proj)}):
            self.assertEqual(cli("stale", "none")[0], 2)
        t = self.transcript("e1", f"brief={d}/.data/brief-form.md\nRead the brief first: it is your input.")
        self.said(t, ("m1", 3, 20000, 5000, 400))
        self.assertEqual(self.explorer_stop(d, transcript=t, agent_id="e1").returncode, 2)
        r = self.explorer_stop(d, transcript=t, agent_id="e1", active=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))  # bounced once already: never again
        (d / ".data/run-form.json").write_text(json.dumps({**run(), "run_id": rid, "status": "INCOMPLETE"}))
        ops.marker_stop(self.proj)
        want = {"run": d.name, "slug": "form", "run_id": rid}
        recs = [r for r in self._read_plugin_log() if r["type"] != "denial"]
        seen = {(r["type"], r.get("kind")) for r in recs}
        for kind in (
            ("tool_fail", None),
            ("nudge", "stuck"),
            ("cli_error", None),
            ("agent_usage", None),
            ("stop_bounce", "verify_run"),
            ("notice", "bounce_unresolved"),
            ("run_summary", None),
        ):
            self.assertIn(kind, seen)
        for r in recs:
            with self.subTest(event=(r["type"], r.get("kind"))):
                self.assertEqual({k: r.get(k) for k in want}, want)
        unresolved = next(r for r in recs if r.get("kind") == "bounce_unresolved")
        self.assertEqual(unresolved["agent"], "qa-explorer")
        self.assertTrue(any("no run-form.json yet" in x for x in unresolved["items"]), unresolved["items"])
        self.assertLessEqual(len(unresolved["items"]), 5)

    def test_a_qa_agents_failed_write_or_edit_is_logged_and_hears_nothing(self):
        """A failed Write or Edit fires only PostToolUseFailure: an explorer's or mapper's is logged with the file it
        was for, and gets no feedback (it wrote nothing); the main session's is its own business."""
        d = self.rundir("2026-11-25-PROJ-1")
        self.default_run(run_dir=str(d), slug="form", run_id="ticket-form-20261125-1000", mode="ticket")
        failed = lambda tool, agent, f: self.post(
            {
                "tool_name": tool,
                "agent_type": agent,
                "cwd": str(self.proj),
                "hook_event_name": "PostToolUseFailure",
                "tool_input": {"file_path": f, "content": "x"},
                "error": "File has not been read yet. Read it first before writing to it.",
            }
        )
        self.assertEqual(failed("Write", "qa-sdet:qa-explorer", str(d / "bugs/BUG-1.md")), "")
        self.assertEqual(failed("Edit", "qa-sdet:qa-mapper", "qa-out/init/code-map-frontend.json"), "")
        self.assertEqual(failed("Write", "", str(self.proj / "notes.md")), "")
        fails = [r for r in self._read_plugin_log() if r["type"] == "tool_fail"]
        self.assertEqual(
            [(r["agent"], r["tool"], r["file"], r.get("run_id")) for r in fails],
            [
                ("qa-explorer", "Write", str(d / "bugs/BUG-1.md"), "ticket-form-20261125-1000"),
                ("qa-mapper", "Edit", "qa-out/init/code-map-frontend.json", "ticket-form-20261125-1000"),
            ],
        )
        self.assertIn("Read it first", fails[0]["error"])
        self.assertFalse((self.home / ".active.progress").exists())  # no turn counted for a write that never landed

    def test_a_pi_denial_says_pi(self):
        """Found in an audit: denied.py said layer claude-code for a call Pi's own confirmation refused."""
        self.home.mkdir(parents=True)
        call = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(self.proj), "reason": "declined"}
        for data, env in (
            (call, {}),
            (call, {"QA_SDET_HOST": "pi"}),
            ({**call, "layer": "pi"}, {"QA_SDET_HOST": "pi"}),
            ({**call, "layer": "guard"}, {}),  # never a layer the caller makes up
        ):
            subprocess.run(
                [sys.executable, str(ROOT / "hooks/denied.py")],
                input=json.dumps(data),
                capture_output=True,
                text=True,
                check=True,
                env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.proj), **env},
            )
        got = [(r["layer"], r.get("host")) for r in self._read_plugin_log()]
        self.assertEqual(got, [("claude-code", None), ("pi", "pi"), ("pi", "pi"), ("claude-code", None)])

    def log_event(self, payload, **env):
        """hooks/log_event.py as Pi's bridge runs it (QA_SDET_HOST=pi): its exit code."""
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(
            [sys.executable, str(ROOT / "hooks/log_event.py")],
            input=stdin,
            capture_output=True,
            text=True,
            env={**os.environ, "QA_SDET_HOST": "pi", **env},
        ).returncode

    def test_pi_logs_its_own_hook_and_subagent_failures_through_log_event(self):
        """Pi's bridge has no Python of its own: a crashed or timed-out hook, a failed subagent or a model fallback
        reaches the plugin log through hooks/log_event.py, scrubbed, with the live run's context; only those two event
        types, never a qa-out it makes, and never a failed exit."""
        from qa_sdet import ops

        call = lambda t, **f: {"cwd": str(self.proj), "type": t, "fields": f}
        self.assertEqual(self.log_event(call("hook_error", hook="pi-pretooluse", detail="x")), 0)
        self.assertFalse(self.home.exists())  # no qa-out: nothing, and none made
        d = self.rundir("2026-11-25-PROJ-1")
        ops.marker_start(self.proj, run_dir=d, slug="form", run_id="ticket-form-1")
        for payload in (
            call(
                "hook_error",
                hook="pi-pretooluse",
                error_type="Error",
                detail="Authorization: Bearer abcdefghijklmnopqrst",
            ),
            call("notice", kind="pi_model_fallback", agent="qa-explorer", detail="model x not found", type="user_note"),
            call("denial", reason="made up"),
            call("user_note", text="not Pi's to write"),
            {"cwd": str(self.proj), "type": "notice", "fields": ["x"]},
            "not json",
            "[]",
        ):
            self.assertEqual(self.log_event(payload), 0, payload)
        got = self._read_plugin_log()
        self.assertEqual([(r["type"], r.get("hook") or r.get("kind"), r["host"]) for r in got],
                         [("hook_error", "pi-pretooluse", "pi"), ("notice", "pi_model_fallback", "pi")])  # fmt: skip
        self.assertNotIn("abcdefghijklmnopqrst", json.dumps(got))
        for r in got:
            self.assertEqual((r["run"], r["slug"], r["run_id"]), (d.name, "form", "ticket-form-1"))
        self.config(pluginLog=False)
        self.log_event(call("hook_error", hook="pi-posttooluse"), QA_SDET_CONFIG=str(core.CONFIG))
        self.assertEqual(len(self._read_plugin_log()), 2)

    def test_plugin_log_off_switch_silences_hooks(self):
        from qa_sdet import ops

        self.config(pluginLog=False)
        d = self.rundir("2026-11-25-PROJ-2")
        ops.marker_start(self.proj, run_dir=d, slug="form")
        self.post(
            {
                "tool_name": "Bash",
                "agent_type": "qa-sdet:qa-explorer",
                "cwd": str(self.proj),
                "hook_event_name": "PostToolUseFailure",
                "tool_input": {"command": "playwright-cli -s=qa click e1"},
                "error": "Exit 1",
            },
            env={"QA_SDET_CONFIG": str(self.t / "config/config.json")},
        )
        ops.marker_stop(self.proj)
        self.assertFalse((self.home / "plugin-log.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
