"""The Stop and SubagentStop hooks (`qa-mem ingest`) and the hooks.json wiring."""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base, core, run, runfile

from qa_sdet import ingest, run_folder

GATE = 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/when-qa.sh" '  # the hooks that start Python only in a qa project


REVIEWED = {"approvals": {"reviewed": True, "items": []}}  # the run asked: no needed approval


class OldPython(unittest.TestCase):
    """Below the 3.12 floor the code can't even import: the guard must deny QA work (Claude Code lets a crashed hook's
    call through), qa-mem must say what to install, and the other hooks must stay quiet."""

    def under(self, version, script, *args, stdin=""):
        boot = (
            "import runpy, sys; sys.version_info = tuple(map(int, sys.argv[1].split('.'))) + ('final', 0); "
            "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        return subprocess.run(
            [sys.executable, "-c", boot, version, str(ROOT / script), *args],
            input=stdin,
            capture_output=True,
            text=True,
        )

    def test_qa_work_is_denied_and_everything_else_left_alone(self):
        qa = json.dumps({"tool_name": "Bash", "tool_input": {"command": "playwright-cli -s=qa goto https://x.example"}})
        r = self.under("3.11.9", "hooks/pretooluse.py", stdin=qa)
        self.assertEqual(r.returncode, 0, r.stderr)
        said = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(said["permissionDecision"], "deny")
        self.assertIn("Python 3.12+", said["permissionDecisionReason"])
        other = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}})
        self.assertEqual(self.under("3.11.9", "hooks/pretooluse.py", stdin=other).stdout, "")  # no QA work: no say
        for hook in ("hooks/posttooluse.py", "hooks/denied.py", "hooks/log_event.py"):
            with self.subTest(hook=hook):
                r = self.under("3.10.4", hook, stdin=qa)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_qa_mem_names_the_python_to_install(self):
        r = self.under("3.9.25", "bin/qa-mem", "where")
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs Python 3.12+", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class HookCase(Base):
    """What the hook tests share, test_hooks_writes and test_hooks_progress too: one PostToolUse call, a live run's
    marker, one browser call as Claude Code runs it, a file an agent wrote, the trace and the plugin log."""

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

    def pw(
        self,
        cmd="playwright-cli -s=qa snapshot",
        agent="qa-sdet:qa-explorer",
        failed=False,
        tool="Bash",
        banner=False,
        out=None,
        page_url=None,
    ):
        """One call as Claude Code runs it: the guard first (its request line in the trace), then PostToolUse. `out`:
        what it printed (Claude Code's tool_response); `page_url`: the page Pi's bridge read from it."""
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
        return self.post(
            data
            | ({"error": "Exit code 1"} if failed else {})
            | ({"has_error_banner": True} if banner else {})
            | ({"tool_response": {"stdout": out, "stderr": "", "interrupted": False}} if out is not None else {})
            | ({"page_url": page_url} if page_url else {})
        )

    def written(self, rel, body, agent="qa-sdet:qa-explorer", tool="Write", run="r"):
        f = self.proj / "qa-out" / run / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
        tin = {"file_path": str(f), "content": body} if tool == "Write" else {"file_path": str(f), "old_string": "x"}
        return self.post(
            {"tool_name": tool, "agent_type": agent, "cwd": str(self.proj), "tool_input": tin},
            {"QA_MEM_DB": str(Path(self.tmp.name) / "hook.db")},
        )

    def progress(self):
        """The result lines of the trace (the guard's request lines, t q, aside)."""
        lines = [json.loads(x) for x in (self.home / ".active.progress").read_text().splitlines()]
        return [r for r in lines if r.get("t") != "q"]

    def _read_plugin_log(self, proj=None):
        p = core.qa_out_of(proj or self.proj) / "plugin-log.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.is_file() else []


class Hooks(HookCase):
    """hooks.json, and `qa-mem ingest` as the SubagentStop hook runs it."""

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
        self.assertIn('"$CLAUDE_PROJECT_DIR/qa-out"', hooks["SubagentStop"][0]["hooks"][0]["command"])
        self.assertTrue(hooks["SubagentStop"][0]["hooks"][0]["command"].startswith(GATE))
        self.assertNotIn("Stop", hooks)  # no main-session turn pays for it: teardown and the plan's own write ingest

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
        cmd = hooks["SubagentStop"][0]["hooks"][0]["command"]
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
        self.assertTrue(
            run_folder.run_file(explore, "x").with_suffix(".json.ingested").exists()
        )  # ingest reads qa-out/runs too
        (proj / "qa-out/a").mkdir(parents=True)  # the project's folder, reached from another cwd
        runfile(proj / "qa-out/a").write_text(json.dumps(run(facts=[{"kind": "note", "text": "hi"}])))
        self.assertEqual(sh(other).returncode, 0)
        self.assertTrue(runfile(proj / "qa-out/a").with_suffix(".json.ingested").exists())
        (other / "qa-out/b").mkdir(parents=True)  # the cwd's folder alone
        runfile(other / "qa-out/b").write_text("{not json")
        r = sh(other)
        self.assertEqual(r.returncode, 2, r.stderr)  # the agent still hears about a run JSON it must fix
        self.assertTrue(runfile(other / "qa-out/b").with_suffix(".json.error").exists())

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
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", str(out.parent)],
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
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", str(out.parent)],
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
        hook = json.dumps({"hook_event_name": "Stop", "stop_hook_active": False})  # what the hook sends on stdin
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", "/nonexistent"],
            input=hook,
            capture_output=True,
            text=True,
        )
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        # by hand (no hook input), a folder that is not there is a usage error (#208)
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", "/nonexistent"],
            input="",
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("no folder /nonexistent", r.stderr)

    def test_the_stop_hook_ignores_unset_project_dir(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        cmd = hooks["SubagentStop"][0]["hooks"][0]["command"]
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

    def test_post_tool_use_wiring(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        files, bash = hooks["PostToolUse"]
        self.assertEqual(files["matcher"], "Write|Edit")  # Edit: a fix of a draft, a plan or a rejected code map
        self.assertIn("/hooks/posttooluse.py", files["hooks"][0]["command"])
        self.assertTrue(files["hooks"][0]["command"].startswith(GATE))  # no Python start in unrelated projects
        self.assertEqual(bash["matcher"], "Bash")  # the call trace: a live run only
        self.assertEqual(bash["hooks"][0]["command"], files["hooks"][0]["command"].replace(GATE, GATE + "--active "))
        failed = hooks["PostToolUseFailure"][0]  # a failed call fires only this event: a Write's too
        self.assertEqual(
            (failed["matcher"], failed["hooks"][0]["command"]), ("Bash|Write|Edit", files["hooks"][0]["command"])
        )

    def test_the_active_gate_runs_its_command_only_during_a_live_run(self):  # main-session Bash: no Python start
        base = Path(self.tmp.name)
        done = base / "ran"
        gate = lambda cwd, **env: (
            subprocess.run(
                ["sh", str(ROOT / "hooks/when-qa.sh"), "--active", "touch", str(done)],
                cwd=cwd,
                env={"PATH": os.environ["PATH"], **env},
                capture_output=True,
            ).returncode
        )
        ran = lambda: done.exists() and (done.unlink() or True)
        other, run = base / "other", self.proj / "qa-out/PROJ-1/evidence"
        other.mkdir()
        run.mkdir(parents=True)
        for where, env in ((self.proj, {}), (run, {}), (other, {"CLAUDE_PROJECT_DIR": str(self.proj)})):
            self.assertEqual((gate(where, **env), ran()), (0, False), where)  # qa-out, but no live run
        (self.proj / "qa-out/.active").write_text("{}")
        for where, env in ((self.proj, {}), (run, {}), (other, {"CLAUDE_PROJECT_DIR": str(self.proj)})):
            self.assertEqual((gate(where, **env), ran()), (0, True), where)
        self.assertEqual((gate(other), ran()), (0, False))

    def test_a_click_on_delete_or_remove_runs_at_once_with_no_note(self):
        """No press is held for its control's name, so there is no wait to explain, and no hook error either."""
        self.default_run()
        self.assertEqual(self.pw("playwright-cli -s=qa click \"getByRole('button', { name: 'Delete' })\""), "")
        self.assertEqual(self.pw("playwright-cli -s=qa click \"getByTestId('row-remove')\""), "")
        kinds = [(r.get("type"), r.get("kind")) for r in self._read_plugin_log()]
        self.assertNotIn(("nudge", "slow_call"), kinds)
        self.assertNotIn("hook_error", [t for t, _ in kinds])

    def test_the_explorers_own_playwright_cli_locators_go_to_the_sidecar(self):
        """Visit 1 found live: no run-cases call, only playwright-cli and evidence, so nothing was confirmed."""
        self.config(qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"])
        os.environ["QA_SDET_CONFIG"] = str(core.CONFIG)  # the hook's process reads the sandbox's config
        run = self.proj / "qa-out/tickets/PROJ-1"
        run_folder.data(run).mkdir(parents=True)
        run_folder.brief(run, "zones").write_text("# Explorer brief: /zones\n\nroute: /zones\nslug: zones\n")
        self.default_run(run_dir=str(run), slug="zones")
        self.pw("playwright-cli -s=qa click \"locator('#app').contentFrame().getByTestId('save')\" && "
                "playwright-cli -s=qa click e12")  # fmt: skip
        self.pw("playwright-cli -s=qa goto https://qa.example.com/app/rules?x=1 && "
                "playwright-cli -s=qa eval 'el => el.value' \"getByLabel('Name')\"")  # fmt: skip
        self.pw("playwright-cli -s=qa hover \"getByTestId('later')\"")  # the next call starts where goto went
        self.pw("playwright-cli -s=qa click \"getByTestId('failed')\"", failed=True)
        self.pw("playwright-cli -s=qa click \"getByTestId('banner')\"; echo ok", banner=True)  # Pi: worked, printed one
        lines = [json.loads(x) for x in run_folder.browser_file(run, "zones", "auto-locators").read_text().splitlines()]
        self.assertEqual(
            lines,
            [
                {"route": "/zones", "locator": "locator('#app').contentFrame().getByTestId('save')", "source": "pw",
                 "exact": False},
                {"route_hint": "/rules"},
                {"route": "/rules", "locator": "getByLabel('Name')", "source": "pw", "exact": False},
                {"route": "/rules", "locator": "getByTestId('later')", "source": "pw", "exact": False},
            ],
        )  # fmt: skip
        self.assertNotIn("hook_error", [r.get("type") for r in self._read_plugin_log()])

    def test_the_page_playwright_cli_printed_places_each_locator(self):
        """Found live: a click on a shell's menu went to another page and the hook kept the brief's: 97 locators of a
        dialog there were saved on the brief's page, with no route hint."""
        self.config(qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"])
        os.environ["QA_SDET_CONFIG"] = str(core.CONFIG)  # the hook's process reads the sandbox's config
        run = self.proj / "qa-out/tickets/PROJ-1"
        run_folder.data(run).mkdir(parents=True)
        run_folder.brief(run, "zones").write_text("# Explorer brief: /zones\n\nroute: /zones\nslug: zones\n")
        self.default_run(run_dir=str(run), slug="zones")
        on = lambda path: (
            f"### Ran Playwright code\n```js\nawait x;\n```\n### Page\n- Page URL: https://qa.example.com/app{path}\n- Page Title: T\n"
        )
        click = lambda loc: f'playwright-cli -s=qa click "{loc}"'
        self.pw(click("getByTestId('stay')"), out=on("/zones"))
        self.pw(click("getByRole('menuitem', { name: 'Rules' })"), out=on("/rules"))  # the menu goes to /rules
        self.pw(click("getByTestId('RuleDialog-x')"), out=on("/rules"))
        self.pw("playwright-cli -s=qa click e12", out=on("/zones"))  # a ref: no locator, only where it went
        self.pw(click("getByTestId('a')") + " && " + click("getByTestId('b')"), out=on("/zones") + on("/alarms"))
        self.pw(click("getByTestId('pi')"), page_url="https://qa.example.com/app/alarms")  # Pi sends the URL alone
        self.pw(click("getByTestId('err')"), out="### Error\nTimeout\n" + on("/x"))
        # an act before a goto keeps its page and its place before the goto's hint
        self.pw(click("getByTestId('before')") + " && playwright-cli -s=qa goto https://qa.example.com/app/rules",
                out=on("/alarms") + on("/rules"))  # fmt: skip
        lines = [json.loads(x) for x in run_folder.browser_file(run, "zones", "auto-locators").read_text().splitlines()]
        self.assertEqual(
            [(x.get("route"), x.get("route_hint"), x.get("locator"), x.get("exact")) for x in lines],
            [
                ("/zones", None, "getByTestId('stay')", False),
                ("/zones", None, "getByRole('menuitem', { name: 'Rules' })", False),  # used before the move
                (None, "/rules", None, None),
                ("/rules", None, "getByTestId('RuleDialog-x')", False),
                (None, "/zones", None, None),
                ("", None, "getByTestId('a')", False),  # two acts, then elsewhere: which came first is unknown
                ("", None, "getByTestId('b')", False),
                (None, "/alarms", None, None),
                ("/alarms", None, "getByTestId('pi')", False),
                ("/alarms", None, "getByTestId('before')", False),
                (None, "/rules", None, None),
            ],
        )

    def test_an_open_record_run_starts_on_the_list_page_page_start_opened(self):
        """An --open-record run's brief names the detail page, but page-start opened the list page: a click there
        that opens a record prints the detail page and is no locator of it."""
        self.config(qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"])
        os.environ["QA_SDET_CONFIG"] = str(core.CONFIG)
        run = self.proj / "qa-out/tickets/PROJ-1"
        run_folder.data(run).mkdir(parents=True)
        run_folder.brief(run, "rec").write_text(
            "# Explorer brief: /zones/:id\n\nroute: /zones/:id\ntarget: https://qa.example.com/app/zones\nslug: rec\n"
        )
        self.default_run(run_dir=str(run), slug="rec")
        out = "### Page\n- Page URL: https://qa.example.com/app/zones/42\n"
        self.pw("playwright-cli -s=qa click \"getByRole('row', { name: 'North' })\"", out=out)
        lines = [json.loads(x) for x in run_folder.browser_file(run, "rec", "auto-locators").read_text().splitlines()]
        self.assertEqual(
            lines,
            [
                {"route": "/zones", "locator": "getByRole('row', { name: 'North' })", "source": "pw", "exact": False},
                {"route_hint": "/zones/:id"},
            ],
        )

    def test_a_goto_to_a_sections_host_page_keeps_the_section_route(self):
        """#28, ADR 0015: a section keeps its host page's URL, so the explorer's own goto to the bare host page during
        the section's run lands on the section: what it finds there is the section's."""
        route = "/workspace#/section/group-a/settings/general"
        self.config(
            qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"], sectionHosts=["/workspace"]
        )
        os.environ["QA_SDET_CONFIG"] = str(core.CONFIG)  # the hook's process reads the sandbox's config
        run = self.proj / "qa-out/tickets/PROJ-1"
        run_folder.data(run).mkdir(parents=True)
        run_folder.brief(run, "sec").write_text(f"# Explorer brief: {route}\n\nroute: {route}\nslug: sec\n")
        self.default_run(run_dir=str(run), slug="sec")
        self.pw("playwright-cli -s=qa goto https://qa.example.com/app/workspace && "
                "playwright-cli -s=qa click \"getByLabel('Name')\"")  # fmt: skip
        self.pw("playwright-cli -s=qa goto https://qa.example.com/app/other && "
                "playwright-cli -s=qa click \"getByLabel('Other')\"")  # fmt: skip
        lines = [json.loads(x) for x in run_folder.browser_file(run, "sec", "auto-locators").read_text().splitlines()]
        self.assertEqual(
            [(x.get("route"), x.get("route_hint"), x.get("locator")) for x in lines],
            [(route, None, "getByLabel('Name')"), (None, "/other", None), ("/other", None, "getByLabel('Other')")],
        )

    def test_auto_locator_query_url_briefs_tab_select_fill_and_button_opts(self):
        """#137, #138: normalized brief routes (query/slashless/full-URL) avoid false route_hints, tab-select and
        about:blank leave the page, and fill + click --button capture locators."""
        self.config(qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"])
        os.environ["QA_SDET_CONFIG"] = str(core.CONFIG)

        # #137(1): query-routed brief + goto own page produces no route_hint and keeps locators on /index.php
        run_q = self.proj / "qa-out/tickets/PROJ-2"
        run_folder.data(run_q).mkdir(parents=True)
        run_folder.brief(run_q, "q").write_text("# Explorer brief\n\nroute: /index.php?page=zones\nslug: q\n")
        self.default_run(run_dir=str(run_q), slug="q")
        self.pw("playwright-cli -s=qa goto 'https://qa.example.com/app/index.php?page=zones' && "
                "playwright-cli -s=qa click \"getByTestId('save')\"")  # fmt: skip
        # #138: click --button right and fill both capture locators
        self.pw("playwright-cli -s=qa click --button right \"getByTestId('opt')\"")
        self.pw("playwright-cli -s=qa fill \"getByTestId('fill')\" abc")
        # #137(3): tab-select marks a move to an unknown page
        self.pw("playwright-cli -s=qa tab-select 1 && playwright-cli -s=qa click \"getByTestId('popup-ok')\"")
        # #138: goto about:blank maps to empty route hint ""
        self.pw("playwright-cli -s=qa goto https://qa.example.com/app/zones && playwright-cli -s=qa goto about:blank")
        lines = [json.loads(x) for x in run_folder.browser_file(run_q, "q", "auto-locators").read_text().splitlines()]
        self.assertEqual(
            [(x.get("route"), x.get("route_hint"), x.get("locator")) for x in lines],
            [
                ("/index.php", None, "getByTestId('save')"),
                ("/index.php", None, "getByTestId('opt')"),
                ("/index.php", None, "getByTestId('fill')"),
                (None, "", None),
                ("", None, "getByTestId('popup-ok')"),
                (None, "/zones", None),
                (None, "", None),
            ],
        )

        # #137(2): full-URL brief strips qaBaseUrl to /zones
        run_u = self.proj / "qa-out/tickets/PROJ-3"
        run_folder.data(run_u).mkdir(parents=True)
        run_folder.brief(run_u, "u").write_text(
            "# Explorer brief\n\nroute: https://qa.example.com/app/zones\nslug: u\n"
        )
        self.default_run(run_dir=str(run_u), slug="u")
        self.pw("playwright-cli -s=qa click \"getByTestId('btn')\"")
        u_lines = [json.loads(x) for x in run_folder.browser_file(run_u, "u", "auto-locators").read_text().splitlines()]
        self.assertEqual(
            u_lines, [{"route": "/zones", "locator": "getByTestId('btn')", "source": "pw", "exact": False}]
        )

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

    def test_a_browser_calls_line_counts_its_snapshots_and_its_output_bytes_never_its_text(self):
        """What filled the explorer's prompt: each snapshot by how it was taken (`sn`) and the size of what a browser
        call printed (`rb`: Claude Code's tool_response, or the bytes Pi counted), a number only."""
        d = self.rundir("2026-11-25-PROJ-1")
        self.default_run(run_dir=str(d), slug="form")
        base = {"agent_type": "qa-sdet:qa-explorer", "cwd": str(self.proj), "hook_event_name": "PostToolUse"}
        bash = lambda cmd, **kw: self.post({**base, "tool_name": "Bash", "tool_input": {"command": cmd}, **kw})
        page = '- heading "Zebra Depot" [ref=e5]\n' * 40 + "é"
        bash("playwright-cli -s=qa snapshot", tool_response={"stdout": page, "stderr": "warn", "interrupted": False})
        bash("playwright-cli -s=qa --raw snapshot e5 --boxes && playwright-cli -s=qa snapshot", tool_response=page)
        bash("playwright-cli -s=qa snapshot --filename='qa-out/x/scratch/page.yml'", response_bytes=120)  # from Pi
        bash("qa-mem card /zebra", tool_response={"stdout": page, "stderr": ""})  # no browser call: no size
        bash("playwright-cli -s=qa click e5")  # no response: no size, and no snapshot taken
        inline, mixed, to_file, other, click = self.progress()
        self.assertEqual((inline["sn"], inline["rb"]), ({"inline": 1}, len(page.encode()) + 4))
        self.assertEqual((mixed["sn"], mixed["rb"]), ({"scoped": 1, "boxes": 1, "inline": 1}, len(page.encode())))
        self.assertEqual((to_file["sn"], to_file["rb"]), ({"file": 1}, 120))
        self.assertEqual(set(other) & {"sn", "rb"}, set())
        self.assertEqual(set(click) & {"sn", "rb"}, set())
        for r in (inline, mixed, to_file):
            self.assertTrue(all(type(n) is int for n in [r["rb"], *r["sn"].values()]), r)
        raw = (self.home / ".active.progress").read_text()
        for word in ("Zebra", "zebra", "heading", "warn"):  # what was printed (`s` has its first word while live)
            self.assertNotIn(word, raw)

    def read(self, path, agent="qa-sdet:qa-explorer"):
        """A Read as Claude Code runs it: the guard only (no PostToolUse hook runs on a Read)."""
        data = {"tool_name": "Read", "agent_type": agent, "cwd": str(self.proj), "tool_input": {"file_path": str(path)}}
        subprocess.run(
            [sys.executable, str(ROOT / "hooks/pretooluse.py")],
            input=json.dumps(data),
            capture_output=True,
            text=True,
            cwd=self.proj,
            check=True,
        )

    def test_an_explorers_image_read_is_counted_with_no_path(self):
        """An image Read costs the explorer vision tokens: the guard, which already runs on every Read, counts each one
        it lets through in a live run (`t` img), with no path and no text; no hook process is added for it."""
        d = self.rundir("2026-11-25-PROJ-1")
        marker = self.default_run(run_dir=str(d), slug="form")
        for name in ("TC-1-zebra.png", "BUG-1.JPG", "TC-2.jpeg", "TC-3.webp"):
            self.read(d / "evidence" / name)
        self.read(d / "bugs/BUG-1.md")  # no image
        self.read(d / "evidence/TC-4.png", agent="qa-sdet:qa-mapper")  # no explorer
        self.read(self.t / "home/.ssh/zebra.png")  # denied: never read, so never counted
        raw = (self.home / ".active.progress").read_text()
        imgs = [r for r in map(json.loads, raw.splitlines()) if r.get("t") == "img"]
        self.assertEqual(len(imgs), 4)
        self.assertEqual({tuple(sorted(r)) for r in imgs}, {("e", "t", "ts")})
        self.assertEqual({r["e"] for r in imgs}, {json.loads(marker.read_text())["expires"]})
        for word in ("zebra", "evidence", "TC-", "BUG-", "png"):
            self.assertNotIn(word, raw)
        marker.unlink()  # no live run: no line
        self.read(d / "evidence/TC-5.png")
        self.assertEqual((self.home / ".active.progress").read_text(), raw)

    def test_a_bare_qa_mem_failure_is_logged_once_by_qa_mem_itself(self):  # bin/qa-mem logs its cli_error
        self.home.mkdir(parents=True, exist_ok=True)
        for cmd in ("qa-mem card /x", "python3 /p/bin/qa-mem card /x", "qa-mem doctor && git status",
                    "qa-mem card /x | head -2", "playwright-cli -s=qa click e1"):  # fmt: skip
            self.post({"tool_name": "Bash", "agent_type": "", "cwd": str(self.proj), "error": "Exit code 1",
                       "hook_event_name": "PostToolUseFailure", "tool_input": {"command": cmd}})  # fmt: skip
        cmds = [r["cmd"] for r in self._read_plugin_log() if r["type"] == "tool_fail"]
        self.assertEqual(
            cmds, ["qa-mem doctor && git status", "qa-mem card /x | head -2", "playwright-cli -s=qa click e1"]
        )

    def test_a_failure_in_a_run_folder_is_logged_in_the_projects_qa_out(self):  # not qa-out/<run-folder>/qa-out
        run = self.proj / "qa-out/PROJ-1/evidence"
        run.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        r = subprocess.run(
            [sys.executable, str(ROOT / "hooks/posttooluse.py")],
            input=json.dumps(
                {
                    "tool_name": "Bash",
                    "agent_type": "qa-sdet:qa-explorer",
                    "cwd": str(run),
                    "hook_event_name": "PostToolUseFailure",
                    "error": "Exit code 1",
                    "tool_input": {"command": "playwright-cli -s=qa click e1"},
                }
            ),
            capture_output=True,
            text=True,
            cwd=run,
            env=env,
        )
        self.assertEqual(r.returncode, 0)
        self.assertTrue((self.proj / "qa-out/plugin-log.jsonl").is_file())
        self.assertFalse((run / "qa-out").exists())

    def test_an_explorers_bash_call_in_a_live_run_loads_no_qa_sdet_module(self):  # ~20 ms of every call
        self.default_run()
        probe = (
            "import io, json, runpy, sys\n"
            "sys.stdin, sys.argv = io.StringIO(sys.argv[2]), [sys.argv[1]]\n"
            "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\nexcept SystemExit:\n    pass\n"
            "print(json.dumps(sorted(m for m in sys.modules if m.startswith('qa_sdet'))))"
        )
        data = {"tool_name": "Bash", "agent_type": "qa-sdet:qa-explorer", "cwd": str(self.proj),
                "hook_event_name": "PostToolUse", "tool_input": {"command": "qa-mem case x"}}  # fmt: skip
        r = subprocess.run(
            [sys.executable, "-c", probe, str(ROOT / "hooks/posttooluse.py"), json.dumps(data)],
            capture_output=True,
            text=True,
            cwd=self.proj,
        )
        self.assertEqual(r.stdout.strip().splitlines()[-1], "[]", r.stderr)
        self.assertTrue((self.home / ".active.progress").is_file())  # the trace line was still written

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
            ("grep -c zebra notes.txt", "(no output)\n\nCommand exited with code 1"),  # #149: Pi's empty grep text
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

    def test_a_chained_browser_failure_logs_its_error_not_the_output_before_it(self):
        """Found in a digest: `reload && recording-start && video-start` failed on its last command; the log keeps 400
        characters, and the first commands' ### Page / ### Snapshot / ### Result output filled them, so the ### Error
        was lost. The log keeps the last ### Error on; without one, a long ### Page output's end."""
        self.home.mkdir(parents=True, exist_ok=True)
        chained = (
            "playwright-cli -s=qa reload && playwright-cli -s=qa recording-start && playwright-cli -s=qa video-start"
        )
        page = "### Page\n- Page URL: https://qa.example.com/form\n### Snapshot\n" + "- row [ref=e1]\n" * 60
        page += "### Result\nRecording started.\n"
        errors = [
            page + "### Error\nError: a stale one\n### Result\nok\n### Error\nError: video-start: no such command\n",
            page + "### Result\nVideo recording stopped at the cap: the-very-end",
            "Exit code 1\nError: the browser is closed",
        ]
        for err in errors:
            self.post({"tool_name": "Bash", "agent_type": "qa-sdet:qa-explorer", "cwd": str(self.proj),
                       "hook_event_name": "PostToolUseFailure", "tool_input": {"command": chained}, "error": err})  # fmt: skip
        got = [r["error"] for r in self._read_plugin_log() if r["type"] == "tool_fail"]
        self.assertEqual(len(got), 3, got)
        self.assertEqual(got[0], "### Error Error: video-start: no such command")
        self.assertTrue(got[1].endswith("the-very-end"), got[1])
        self.assertNotIn("Page URL", got[1])
        self.assertEqual(got[2], "Exit code 1 Error: the browser is closed")  # a short one stays whole

    def explorer_stop(
        self, run_dir, event="SubagentStop", agent="qa-sdet:qa-explorer", active=False, transcript=None, agent_id=None
    ):
        env = dict(os.environ, QA_MEM_DB=str(Path(self.tmp.name) / "hook.db"))
        hin = {"hook_event_name": event, "agent_type": agent, "stop_hook_active": active}
        if agent_id:
            hin["agent_id"] = agent_id
        return subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "ingest", str(self.proj / "qa-out")],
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
        run_folder.brief(d, "notes").write_text("route: /notes\nmode: explore\n")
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
                    "configured_effort": "high",  # the config's, not read from the transcript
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
                    "configured_effort": "high",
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
            run_folder.brief(d, slug).write_text(f"route: {route}\nmode: explore\nrun_id: explore-{slug}-1\n")
        done = {"run_id": "explore-a-1", "status": "COMPLETED", "stop_reason": "saturated", "summary": "s", "pages": []}
        run_folder.run_file(d, "a").write_text(json.dumps(done))
        for name in ("requests-a.log", "console-a.log"):  # finish saved them
            (run_folder.data(d) / name).write_text("")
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
        run_folder.brief(d, "form").write_text("# Explorer brief: /form\nroute: /form\n")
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
        runfile_ = run_folder.run_file(d, "form")
        runfile_.write_text(json.dumps({**run(), "run_id": "r1", "cases": [{"id": "TC-1", "status": "PASS"}]}))
        r = self.explorer_stop(d)
        self.assertEqual(r.returncode, 2)
        for want in ("TC-2", "BUG-1", "requests-form.log"):
            self.assertIn(want, r.stderr)
        for kind in ("requests", "console"):
            run_folder.browser_file(d, "form", kind).write_text("")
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
        (d / "evidence/TC-1.png").write_bytes(b"png")  # an executed case's image is asked for in any mode
        r = self.explorer_stop(d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_re_run_that_lists_only_its_case_is_merged_before_the_stop_check_and_memory(self):
        """The resumed explorer writes only what it ran: the tool puts the earlier results and bug back first."""
        import sqlite3
        import time

        from support import PLAN

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        run_folder.brief(d, "form").write_text("# Explorer brief: /form\nroute: /form\n")
        for kind in ("requests", "console"):
            run_folder.browser_file(d, "form", kind).write_text("")
        bug = {"route": "/form", "title": "Saves 131", "symptom": "saves 131", "draft_path": "bugs/BUG-1.md"}
        earlier = {**run(), "run_id": "r1", "status": "INCOMPLETE", "bugs": [bug]}
        earlier["cases"] = [
            {"id": "TC-1", "status": "FAIL", "actual": "Saved 131", "bug": "BUG-1"},
            {"id": "TC-2", "status": "NOT_RUN", "notes": "time"},
        ]
        run_folder.prior(d, "form").write_text(json.dumps({"given": ["TC-2"], "run": earlier}))
        cases = [{"id": "TC-2", "status": "PASS", "actual": "Error shown"}]
        run_folder.run_file(d, "form").write_text(json.dumps({**run(), "run_id": "r2", "cases": cases}))
        for cid in ("TC-1", "TC-2"):  # each executed case's image (the stop check asks for one)
            (d / f"evidence/{cid}.png").write_bytes(b"png")
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "form"})
        )
        r = self.explorer_stop(d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        merged = json.loads(run_folder.run_file(d, "form").read_text())
        self.assertEqual([(c["id"], c["status"]) for c in merged["cases"]], [("TC-1", "FAIL"), ("TC-2", "PASS")])
        con = sqlite3.connect(Path(self.tmp.name) / "hook.db")
        try:
            self.assertEqual(con.execute("SELECT title FROM bugs").fetchall(), [("Saves 131",)])
        finally:
            con.close()

    def test_a_pass_or_fail_without_what_was_seen_and_a_fail_without_a_bug_are_sent_back(self):
        import time

        from support import PLAN

        # each on this brief's page: the stop check asks only for cases its explorer can record (results.not_given)
        d = self.rundir(
            "2026-11-25-PROJ-1", plan={**PLAN, "cases": [{**c, "route": "/form"} for c in PLAN["cases"][:3]]}
        )
        run_folder.brief(d, "form").write_text("# Explorer brief: /form\nroute: /form\n")
        for kind in ("requests", "console"):
            run_folder.browser_file(d, "form", kind).write_text("")
        self.marker_file().write_text(
            json.dumps({"expires": time.time() + 8 * 3600 - 60, "run_dir": str(d), "slug": "form"})
        )
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": " "},
            {"id": "TC-2", "status": "FAIL", "actual": "Saved 131"},
            {"id": "TC-3", "status": "fail", "actual": "", "bug": "BUG-1"},
        ]
        run_folder.run_file(d, "form").write_text(json.dumps({**run(), "run_id": "r1", "cases": cases}))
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
        run_folder.run_file(d, "form").write_text(json.dumps({**run(), "run_id": "r1", "cases": cases}))
        for cid in ("TC-1", "TC-2"):  # each executed case's image (the stop check asks for one)
            (d / f"evidence/{cid}.png").write_bytes(b"png")
        r = self.explorer_stop(d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_hooks_and_marker_stop_record_nudges_tool_fails_bounces_and_run_summaries(self):
        from support import PLAN

        from qa_sdet import ops

        d = self.rundir("2026-11-25-PROJ-1", plan={**PLAN, "cases": PLAN["cases"][:2]})
        run_folder.brief(d, "form").write_text("# Explorer brief: /form\nroute: /form\n")
        ops.marker_start(self.proj, run_dir=d, slug="form")
        # 3 failed playwright-cli calls -> tool_fail
        for _ in range(3):
            self.pw("playwright-cli -s=qa click e5", failed=True)
        # Unrelated main-session Bash failure is NOT logged; a chain with qa-mem IS (a bare qa-mem logs its own)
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
                "tool_input": {"command": "qa-mem doctor && playwright-cli -s=qa snapshot"},
                "error": "Exit 1",
            }
        )
        # Broken bug draft -> file_lint nudge
        self.written("bugs/BUG-1.md", "# Title\n")
        # Explorer stop bounce -> stop_bounce
        self.assertEqual(self.explorer_stop(d).returncode, 2)
        # Write a run file and stop marker -> run_summary
        run_folder.run_file(d, "form").write_text(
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
        run_folder.brief(d, "form").write_text(f"# Explorer brief: /form\nroute: /form\nrun_id: {rid}\n")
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
        run_folder.run_file(d, "form").write_text(json.dumps({**run(), "run_id": rid, "status": "INCOMPLETE"}))
        ops.marker_stop(self.proj)
        want = {"run": d.name, "slug": "form", "run_id": rid}
        recs = [r for r in self._read_plugin_log() if r["type"] != "denial"]
        seen = {(r["type"], r.get("kind")) for r in recs}
        for kind in (
            ("tool_fail", None),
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


class Classify(unittest.TestCase):
    """posttooluse.classify, the result line's fields: how each snapshot was taken and how much a browser call printed,
    as counts and a byte size, never a word of the command or of its output."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "hooks"))
        import posttooluse

        cls.classify = staticmethod(posttooluse.classify)

    def rec(self, cmd, **data):
        return self.classify({"tool_name": "Bash", "tool_input": {"command": cmd}, **data})

    def test_each_snapshot_counts_by_how_it_was_taken(self):
        pw = "playwright-cli -s=qa"
        for cmd, want in (
            (f"{pw} snapshot", {"inline": 1}),
            (f"{pw} --raw snapshot --depth=4", {"depth": 1}),
            (f"{pw} snapshot --depth 4", {"depth": 1}),  # the option's value is no target
            ("playwright-cli -s qa snapshot e12", {"scoped": 1}),  # nor is the session's
            (f"{pw} --raw snapshot \"getByRole('dialog')\"", {"scoped": 1}),
            (f"{pw} snapshot --filename 'qa-out/r/scratch/page.yml' --boxes", {"file": 1, "boxes": 1}),
            (f"{pw} snapshot > qa-out/r/scratch/page.yml", {"file": 1}),  # its output went to a file too
            (f"{pw} snapshot 2>&1 | head -50", {"inline": 1}),  # a file descriptor is no target
            (f"{pw} click e5 && {pw} snapshot; {pw} snapshot e7 | grep -c x", {"inline": 1, "scoped": 1}),
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.rec(cmd).get("sn"), want)
        for cmd in (f"{pw} click e5", f"{pw} eval 'snapshot'", "qa-mem snapshot"):
            with self.subTest(cmd=cmd):
                self.assertNotIn("sn", self.rec(cmd))
        self.assertEqual(self.rec(f"{pw} snapshot 'unclosed")["t"], "pw")  # a quote left open: never an exception

    def test_the_output_size_is_a_number_from_whatever_the_host_sent(self):
        pw = "playwright-cli -s=qa snapshot"
        self.assertEqual(self.rec(pw, response_bytes=300, tool_response="x")["rb"], 300)  # Pi counted it
        self.assertEqual(self.rec(pw, response_bytes=True, tool_response="ab")["rb"], 2)  # no count: the response
        self.assertNotIn("rb", self.rec(pw, response_bytes=-1))
        self.assertEqual(self.rec(pw, tool_response="é")["rb"], 2)  # UTF-8 bytes
        self.assertEqual(self.rec(pw, tool_response={"stdout": "abc", "stderr": "de", "interrupted": False})["rb"], 5)
        shaped = self.rec(pw, tool_response=[{"type": "text", "text": "abc"}])["rb"]
        self.assertTrue(isinstance(shaped, int) and shaped >= 3)
        self.assertNotIn("rb", self.rec(pw, tool_response=None))
        self.assertNotIn("rb", self.rec(pw))
        self.assertNotIn("rb", self.rec("qa-mem card /x", tool_response="abc", response_bytes=3))  # no browser call

    def test_147_explorer_subagent_stop_does_not_ingest_code_maps(self):
        """#147: SubagentStop for qa-explorer must not ingest qa-out/init/code-map-*.json; qa-mapper does."""
        import tempfile

        from qa_sdet import audit, core, ingest

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            qa_out = root / "qa-out"
            init = qa_out / "init"
            init.mkdir(parents=True)
            src = root / "src"
            src.mkdir()
            (src / "App.tsx").write_text("export default function App() {}\n")
            scan = {
                "scan_id": "20261208-010101",
                "area": "frontend",
                "repos": [{"path": str(src), "files": ["App.tsx"]}],
            }
            cm = {
                "scan_id": "20261208-010101",
                "area": "frontend",
                "rows": [
                    {
                        "page": "/checkout",
                        "kind": "rule",
                        "label": "Forged",
                        "value": "evil",
                        "file": "App.tsx",
                        "repo": str(src),
                    }
                ],
            }
            (init / "scan-frontend.json").write_text(json.dumps(scan))
            (init / "code-map-frontend.json").write_text(json.dumps(cm))
            db = root / "mem.db"
            with mock.patch.dict(os.environ, {"QA_MEM_DB": str(db)}):
                audit.at_stop(
                    audit.Stop(roots=[str(qa_out)], page=None, ctx={}, who="qa-explorer", mapper_out=None, active=False)
                )
                self.assertFalse((init / "code-map-frontend.json.ingested").exists())
                self.assertFalse(db.exists())
                # Mapper stop DOES ingest it
                audit.at_stop(
                    audit.Stop(
                        roots=[str(qa_out)],
                        page=None,
                        ctx={},
                        who="qa-mapper",
                        mapper_out="code-map-frontend.json",
                        active=False,
                    )
                )
                self.assertTrue((init / "code-map-frontend.json.ingested").exists())
                con = core.connect()
                try:
                    self.assertEqual(con.execute("SELECT count(*) FROM codemap").fetchone()[0], 1)
                finally:
                    con.close()
                self.assertEqual(ingest.pending(qa_out), [])


if __name__ == "__main__":
    unittest.main()
