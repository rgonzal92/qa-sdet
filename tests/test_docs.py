"""The instruction files and the code must agree: drift here makes agents fail quietly. Contracts only, no wording pins."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from support import load_hook

from qa_sdet import core, doctor, report, results, runstate, usage

AGENTS = sorted(ROOT.glob("agents/*.md"))
SKILLS = sorted(ROOT.glob("skills/*/SKILL.md"))
DOCS = SKILLS + AGENTS + sorted(ROOT.glob("references/*.md"))
ALL = DOCS + [ROOT / "README.md", ROOT / "docs/GUIDE.md", ROOT / "AGENTS.md"]
text = lambda rel: (ROOT / rel).read_text()
README_LINES = 60  # one screen: install, the main commands, where output goes; the rest is in docs/GUIDE.md
# every playwright-cli verb the docs may name (`playwright-cli --help`, 0.1.24, plus the hidden config-print)
PW_VERBS = set(
    """attach check clear-color-scheme clear-contrast clear-forced-colors clear-media clear-reduced-motion click close
close-all config-print console cookie-clear cookie-delete cookie-get cookie-list cookie-set dblclick delete-data detach
dialog-accept dialog-dismiss drag drop eval fill find generate-locator go-back go-forward goto highlight hover install
install-browser keydown keyup kill-all list localstorage-clear localstorage-delete localstorage-get localstorage-list
localstorage-set mousedown mousemove mouseup mousewheel network-state-set open pause-at pdf press recording-start
recording-stop reload request request-body request-headers requests resize response-body response-headers resume route
route-list run-code screenshot select sessionstorage-clear sessionstorage-delete sessionstorage-get sessionstorage-list
sessionstorage-set set-color-scheme set-contrast set-forced-colors set-media set-reduced-motion show snapshot state-load
state-save step-over tab-close tab-list tab-new tab-select tracing-start tracing-stop type uncheck unroute upload
video-chapter video-hide-actions video-show-actions video-start video-stop webmcp-call webmcp-list""".split()
)


def load_guard(tmp):
    """The guard as a hook would run it, with a config that allows qa.example.com and no run marker."""
    cfg = Path(tmp) / "config.json"
    cfg.write_text(json.dumps({"allowedHosts": ["qa.example.com"]}))
    env = {
        "HOME": tmp,
        "QA_SDET_DATA": f"{tmp}/data",
        "QA_SDET_CONFIG": str(cfg),
        "QA_SDET_PROJECTS": f"{tmp}/projects",
    }
    with mock.patch.dict(os.environ, env):
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        return load_hook("guard_docs"), env


def bash_denial(g, cmd, cwd, explorer=False):
    """The guard's deny reason for a Bash call, or None, as its verdict gives it (an explorer's, or the main session's)."""
    data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd)}
    return g.verdict({**data, "agent_type": "qa-sdet:qa-explorer" if explorer else ""})[0]


def marker_file(g, proj):
    """The run marker of the project folder proj, in its home as the loaded guard names it (made here)."""
    home = Path(g.guard_paths.project_home(str(proj)))
    home.mkdir(parents=True, exist_ok=True)
    return home / ".active"


class Docs(unittest.TestCase):
    def test_heuristic_ids_match_code(self):
        self.assertEqual(
            re.findall(r"^\| ([a-z][a-z0-9-]+) \|", text("references/heuristics.md"), re.M), core.HEURISTICS
        )

    def test_every_referenced_file_exists(self):
        for f in ALL:
            body = f.read_text()
            for rel in re.findall(r"\$\{CLAUDE_SKILL_DIR\}/\.\./\.\./([\w./-]+)", body):
                self.assertTrue((ROOT / rel).exists(), f"{f.name}: {rel}")
            for span, name in re.findall(
                r"`([^`\s]*?([\w-]+\.md))`", body
            ):  # run outputs and the user's qa-rules.md are not plugin files
                if name not in ("REPORT.md", "INBOX.md", "qa-rules.md", "plugin-digest-YYYY-MM-DD.md"):
                    self.assertTrue(
                        any((ROOT / d / name).exists() for d in ("references", "agents", ".", ".claude"))
                        or any(ROOT.glob(re.sub(r"<[^<>]+>", "*", span))),  # a repo path: `skills/*/SKILL.md`
                        f"{f.name}: {span}",
                    )
            for link in re.findall(r"\]\(([^)#<>\s]+)\)", body):
                self.assertTrue(link.startswith("http") or (f.parent / link).exists(), f"{f.name}: {link}")
        self.assertIn("## Reading REPORT.md", text("docs/GUIDE.md"))  # moved from README: README is one screen
        self.assertIn("## Config", text("references/run-setup.md"))

    def test_every_script_hooks_json_runs_exists_and_compiles(self):
        hooks = json.loads(text("hooks/hooks.json"))["hooks"]
        cmds = [h["command"] for groups in hooks.values() for g in groups for h in g["hooks"]]
        scripts = {rel for c in cmds for rel in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+)", c)}
        self.assertIn("hooks/pretooluse.py", scripts)
        for rel in sorted(scripts):
            with self.subTest(script=rel):
                path = ROOT / rel
                self.assertTrue(path.is_file(), rel)
                if path.suffix == ".sh":  # the gate: POSIX sh, checked by sh itself
                    r = subprocess.run(["sh", "-n", str(path)], capture_output=True, text=True)
                    self.assertEqual((r.returncode, r.stderr), (0, ""), rel)
                    continue
                compile(path.read_text(encoding="utf-8"), str(path), "exec")  # a syntax error would break every call

    def test_step_labels_referenced_exist(self):
        for f in SKILLS + AGENTS:
            body = f.read_text()
            defined = set(re.findall(r"^\s*(\d+)\. ", body, re.M))
            for line in body.splitlines():  # a `>` line is a prompt for the explorer: it names the explorer's steps
                if not line.lstrip().startswith(">"):
                    for step in re.findall(r"\bsteps? (\d+)", line):
                        self.assertIn(step, defined, f"{f.parent.name}/{f.name}: step {step}")

    def test_statuses_and_categories_match_code(self):
        explorer, run_json = text("agents/qa-explorer.md"), text("references/run-json.md")
        listed = re.findall(r"^   - ([A-Z_]+):", explorer, re.M)
        self.assertEqual(
            listed, ["FAIL", "BLOCKED", "QUESTION", "PASS", "NOT_RUN"]
        )  # first that fits: FAIL beats BLOCKED
        self.assertEqual(sorted(listed), sorted(core.CASE_STATUSES))
        self.assertEqual(
            re.search(r'"category": "([\w |]+)"', run_json).group(1).split(" | "),
            [k for k, _ in results.NOT_TESTED_CATEGORIES],
        )
        for status in re.findall(r"\b(OPEN|FILED|FIXED|INVALID|REGRESSED)\b", text("skills/qa-memory/SKILL.md")):
            self.assertIn(status, core.STATUSES)

    def test_explorer_reports_the_categories_browser_open_prints(self):
        step1, session_src = (
            re.search(r"^1\. \*\*Start.*\n2\. \*\*Its result.*", text("agents/qa-explorer.md"), re.M).group(0),
            text("lib/qa_sdet/session.py"),
        )
        for category in ("browser profile in use:", "can't start:", "browser tool failed:"):
            self.assertIn(category, step1)
        for printed in ('"browser profile in use:', "can't start\"", '"browser tool failed'):
            self.assertIn(printed, session_src)

    def test_guide_verdicts_and_permission_rules_match_code(self):  # the README's sections, moved to the guide
        readme = text("docs/GUIDE.md")
        for icon in results.VERDICT_ICON.values():
            self.assertIn(icon, readme)
        rules = readme.split("## Reading REPORT.md", 1)[1].split("**Verdict per ticket**", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(
            re.findall(r"^\d\. \S+ ([A-Z ]+?):", rules, re.M), ["FAIL", "BLOCKED", "PASS WITH NOTES", "PASS"]
        )
        t = {"key": "AB-1", "acs": [{"id": "AC-1"}]}
        case = lambda s: {"id": f"TC-{s}", "ticket": "AB-1", "ac": "AC-1", "status": s}
        self.assertEqual(results.verdict(t, [case("FAIL"), case("BLOCKED")], [])[0], "FAIL")
        self.assertEqual(results.verdict(t, [case("BLOCKED"), case("QUESTION")], [])[0], "BLOCKED")
        self.assertEqual(results.verdict(t, [case("QUESTION")], [])[0], "PASS WITH NOTES")
        blocking = results.question_items({"questions": ["Q1 [BLOCKING] x"]}, "test plan")  # rule 3's plan question
        self.assertEqual(
            results.verdict(t, [case("PASS")], [], results.Testing(questions=blocking))[0], "PASS WITH NOTES"
        )
        block = readme.split("adds these allow rules", 1)[1].split("```", 2)[1]
        self.assertEqual(block.strip().splitlines(), doctor.PERMISSION_RULES)

    def test_planning_example_parses_and_renders(self):
        plan = json.loads(re.search(r"```json\n(.*?)```", text("references/planning.md"), re.S).group(1))
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.dict(os.environ, {"QA_SDET_CONFIG": f"{d}/c.json", "QA_SDET_DATA": f"{d}/data"}),
        ):
            run = Path(d) / "qa-out/2026-11-24-example"
            (run / ".data").mkdir(parents=True)
            (run / ".data/plan.json").write_text(json.dumps(plan))
            out = report.render_report(run)
        self.assertIn(plan["cases"][0]["id"], out)
        self.assertIn(plan["tickets"][0]["acs"][0]["id"], out)
        self.assertEqual({c["priority"] for c in plan["cases"]} - {"P1", "P2", "P3"}, set())

    def test_code_map_examples_ingest_whole(self):
        """Each example in code-map.md is one mapper's file: the hook ingests it with no row rejected or dropped."""
        from qa_sdet import ingest

        blocks = re.findall(r"```json\n(.*?)```", text("references/code-map.md"), re.S)
        self.assertTrue(blocks)
        for n, block in enumerate(blocks):
            with (
                self.subTest(example=n),
                tempfile.TemporaryDirectory() as d,
                mock.patch.dict(os.environ, {"QA_MEM_DB": f"{d}/t.db", "HOME": d}),
            ):
                cm, files = json.loads(block.replace("/abs/path/", f"{d}/")), {}
                for r in cm["rows"]:  # the repo files the rows cite, and a scan listing exactly those
                    src = Path(r["repo"], re.sub(r":\d+$", "", r["file"]))
                    src.parent.mkdir(parents=True, exist_ok=True)
                    src.write_text("x")
                    files.setdefault(r["repo"], set()).add(str(src.relative_to(r["repo"])))
                init = Path(d) / "qa-out/init"
                init.mkdir(parents=True)
                (init / f"scan-{cm['area']}.json").write_text(
                    json.dumps(
                        {
                            "scan_id": cm["scan_id"],
                            "area": cm["area"],
                            "repos": [{"path": p, "files": sorted(f)} for p, f in files.items()],
                        }
                    )
                )
                (init / f"code-map-{cm['area']}.json").write_text(json.dumps(cm))
                self.assertEqual(ingest.ingest_pending(init.parent), 1, ingest.PARKED)
                self.assertTrue(Path(d, "t.db").exists())
                self.assertNotIn("dropped rows", (init / f"code-map-{cm['area']}.json.ingested").read_text())

    def test_run_setup_chains_are_approved_by_the_guard(self):
        """Setup and teardown are one Bash call each: the guard must approve every command in the chain itself."""
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            (proj / "qa-out/run").mkdir(parents=True)
            blocks = re.findall(r"```\n(.*?)```", text("references/run-setup.md"), re.S)
            self.assertEqual(len(blocks), 2)  # setup, teardown
            for block in blocks:
                cmd = (
                    block.strip()
                    .replace("<project>", str(proj))
                    .replace("<run>", f"{proj}/qa-out/run")
                    .replace("<route>", "/form")
                )
                cmd = re.sub(r" \[[^\]]*\]", " --faults", cmd)  # the optional flags
                with mock.patch.dict(os.environ, env):
                    os.environ.pop("CLAUDE_PROJECT_DIR", None)
                    ev = lambda agent: g.evaluate(
                        {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj), "agent_type": agent}  # noqa: B023 - called in this loop pass
                    )
                    self.assertEqual(ev(""), (None, True), cmd)
                    self.assertIn("coordinator", ev("qa-sdet:qa-explorer")[0] or "", cmd)  # they set the run marker
                    self.assertIn(
                        "host", bash_denial(g, "playwright-cli -s=qa goto /form", str(proj))
                    )  # a bare path has no host
                    self.assertIn(
                        "--faults", bash_denial(g, "playwright-cli -s=qa route '**/api/*'", str(proj))
                    )  # also with no run

    def test_inbox_command_passes_a_custom_jql_whole(self):  # doctor's own example broke the double-quoted --jql
        import ast
        import shlex

        hint = next(
            n.value
            for n in ast.walk(ast.parse((ROOT / "lib/qa_sdet/doctor.py").read_text()))
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and '"inboxJql":' in n.value
        )
        jql = json.loads("{" + hint.removeprefix("e.g. ") + "}")[
            "inboxJql"
        ]  # status = "Ready for QA" ORDER BY updated DESC
        self.assertIn('"', jql)
        line = next(x for x in text("skills/qa-inbox/SKILL.md").splitlines() if "acli jira workitem search --jql" in x)
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            (proj / "qa-out").mkdir(parents=True)
            for value in (jql, "summary ~ 'it''s' ORDER BY updated DESC"):  # the skill's rule: each ' written '\''
                cmd = (
                    line.strip("`")
                    .replace("<JQL>", value.replace("'", "'\\''"))
                    .replace("${CLAUDE_PROJECT_DIR}", str(proj))
                )
                words = shlex.split(cmd.split(" | ")[0])
                self.assertEqual(words[words.index("--jql") + 1], value, cmd)
                with mock.patch.dict(os.environ, env):
                    self.assertEqual(
                        g.evaluate({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj)}),
                        (None, True),
                        cmd,
                    )  # still approved without a prompt

    def test_inbox_warns_at_the_skills_search_limit(self):  # `qa-mem inbox` says the list may be cut at that count
        from qa_sdet import inbox

        line = next(x for x in text("skills/qa-inbox/SKILL.md").splitlines() if "acli jira workitem search --jql" in x)
        self.assertEqual(re.findall(r"--limit (\d+)", line), [str(inbox.SEARCH_LIMIT)], line)

    def test_explorer_finish_chain_is_approved_by_the_guard(self):
        """Step 9 is `qa-mem finish`, judged, then `qa-mem finish --close`: the tool saves the console and the request
        list (body-check's sweep, which keeps the calls the browser no longer lists) and closes the browser, so the
        explorer redirects neither and writes no run JSON. Every `qa-mem case|record|finish` call its file shows runs
        at once for the explorer under its run marker."""
        explorer = text("agents/qa-explorer.md")
        for gone in ("console error --all >", "requests --all >", "playwright-cli -s=qa close", "run JSON"):
            self.assertNotIn(gone, explorer)
        calls = re.findall(r"`(qa-mem (?:case|record|finish) '<out>'[^`]*)`", explorer)
        # each finish chained onto the record before it: one call, approved at once as a whole (the loop below)
        self.assertIn("qa-mem record '<out>' --slug <slug> '<fragment>' && qa-mem finish '<out>' --slug <slug>", calls)
        chained_close = (
            "qa-mem record '<out>' --slug <slug> '<fragment>' && qa-mem finish '<out>' --slug <slug> --close"
        )
        self.assertIn(chained_close, calls)
        self.assertTrue(any(c.startswith("qa-mem case ") for c in calls), calls)
        self.assertTrue(any(c.startswith("qa-mem record ") for c in calls), calls)
        step9 = re.search(r"^9\. \*\*Finish.*", explorer, re.M).group(0)
        self.assertLess(step9.index("delete each record you created"), step9.index("qa-mem finish"))  # undo, then close
        self.assertIn("never for login, session, token or profile calls", step9)
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            run = proj / "qa-out/run"
            (run / ".data").mkdir(parents=True)
            marker_file(g, proj).write_text(
                json.dumps({"expires": time.time() + 3600, "run_dir": str(run), "slug": "form"})
            )
            fill = {"<out>": str(run), "<slug>": "form", "<STATUS>": "PASS", "<n>": "1"}
            for call in calls:
                cmd = re.sub(r"<[^<>]*>", lambda m: fill.get(m.group(0), "x"), call)
                with mock.patch.dict(os.environ, env):
                    os.environ.pop("CLAUDE_PROJECT_DIR", None)
                    said = g.evaluate(
                        {
                            "tool_name": "Bash",
                            "tool_input": {"command": cmd},
                            "cwd": str(proj),
                            "agent_type": "qa-sdet:qa-explorer",
                        }
                    )
                self.assertEqual(said, (None, True), cmd)

    def test_the_step_script_example_is_read_by_the_tool_and_runs_at_once(self):
        """Ticket step 5's `qa-mem run-cases` call, quoted as it teaches (a locator's ' as \\" in the JSON): the tool
        reads its script, and the guard approves it at once for an explorer under its run marker."""
        import shlex

        from qa_sdet import steps

        explorer = text("agents/qa-explorer.md")
        step5 = re.search(r"^5\. \*\*Cases.*?(?=^6\. )", explorer, re.M | re.S).group(0)
        calls = re.findall(r"`(qa-mem run-cases '<out>'[^`]*)`", step5)
        self.assertEqual(len(calls), 1, calls)
        for said in (
            "`MAY CHANGE: nothing`",
            "qa-mem case",
            "<out>/scratch/TC-<n>-fail.yml",
            '`\\"`',
            "`'\\''`",
        ):
            self.assertIn(said, step5)
        for doc in (step5, text("references/ticket-tips.md")):  # a single-quoted $ is text: no workaround
            self.assertNotIn("u0024", doc)
        script = steps.parse(shlex.split(calls[0])[-1], ["TC-1", "TC-2"], {"qa.example.com"})
        self.assertEqual(list(script), ["TC-1", "TC-2"])
        self.assertEqual(script["TC-1"][0], ["click", 'getByRole("tab", { name: "Archived" })'])
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            run = proj / "qa-out/run"
            (run / ".data").mkdir(parents=True)
            marker_file(g, proj).write_text(
                json.dumps({"expires": time.time() + 3600, "run_dir": str(run), "slug": "form", "mode": "ticket"})
            )
            cmd = calls[0].replace("<out>", str(run)).replace("<slug>", "form")
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                said = g.evaluate(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": cmd},
                        "cwd": str(proj),
                        "agent_type": "qa-sdet:qa-explorer",
                    }
                )
            self.assertEqual(said, (None, True), cmd)

    def test_the_locators_procedure_runs_as_written_and_the_explorer_is_pointed_at_it(self):
        """Locators mode has a file of its own: the explorer reads it by mode, and every call it prints is one the
        guard approves at once for an explorer, with nothing in it that tests or saves."""
        doc, explorer = text("references/locators.md"), text("agents/qa-explorer.md")
        self.assertIn("- `locators`: `<refs>/locators.md` and nothing else.", explorer)
        self.assertIn("mode (`explore`, `ticket` or `locators`)", explorer)
        calls = re.findall(r"`(qa-mem [^`\s]+ [^`\n]+)`", doc)  # a command with its arguments, not the tool's name
        calls += [x.strip() for x in re.findall(r"```\n(.+?)\n\s*```", doc, re.S)]
        self.assertEqual(len(calls), 5, calls)
        finish = next(c for c in calls if c.endswith("playwright-cli -s=qa close"))
        # body-check saves the request log that --done reads for the writes it keeps in the run file
        self.assertLess(finish.index("qa-mem body-check"), finish.index("--done"))
        for word in (" fill ", " type ", "dialog-accept", "api-probe", "requests --all >"):
            self.assertNotIn(word, doc)
        self.assertNotIn("Edit,", doc.split("**Close it unsaved")[0])  # an explorer opened another user's record
        self.assertIn('click "<locator>"; sleep 1; qa-mem locators-check', doc)  # a dialog needs a moment to draw
        for said in (
            "aria-hidden",  # gaps the last live run found: a drawer roles can't see, an inline edit, a detail page
            "inline",
            "detail page",
            "FRAME:",
            "popover",
            "not on the page",
            "TELEMETRY",
            "left to find",
            "backdrop",
            "select",
            "find` ref",
        ):
            self.assertIn(said, doc)
        fill = {
            "<target>": "https://qa.example.com/zones",
            "<slug>": "zones-locators",
            "<locator>": "getByRole('tab', { name: 'History' })",
            "<its block_scope>": "page",
            "'<its reason>'": "'the target answered HTTP 404'",
            "'<the build page-start printed>'": "'1.43.0'",
            "'<what stayed closed and why, in one line; or: nothing>'": "'nothing'",
        }
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            (proj / "qa-out/run/.data").mkdir(parents=True)
            with mock.patch.dict(os.environ, env):  # dispatch's marker: the run folder and slug of this explorer
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                marker_file(g, proj).write_text(
                    json.dumps(
                        {"expires": time.time() + 3600, "run_dir": f"{proj}/qa-out/run", "slug": "zones-locators"}
                    )
                )
            for call in calls:
                cmd = call.replace("<out>", f"{proj}/qa-out/run")
                for mark, value in fill.items():
                    cmd = cmd.replace(mark, value)
                self.assertNotIn("<", cmd.replace("--all >", ""), cmd)  # every placeholder is filled
                with mock.patch.dict(os.environ, env):
                    os.environ.pop("CLAUDE_PROJECT_DIR", None)
                    said = g.evaluate(
                        {
                            "tool_name": "Bash",
                            "tool_input": {"command": cmd},
                            "cwd": str(proj),
                            "agent_type": "qa-sdet:qa-explorer",
                        }
                    )
                self.assertEqual(said, (None, True), cmd)

    def test_the_bug_console_image_and_network_file_are_listed_where_the_explorer_writes_and_in_the_output_tree(self):
        # report_blocks reads evidence/BUG-<n>-console.png and -network.txt; the docs named neither
        files = text("agents/qa-explorer.md").split("## Files you write")[1].split("\n\n")[0]
        tree = (
            text("docs/GUIDE.md").split("evidence/BUG-1.webm")[0][-400:]
            + text("docs/GUIDE.md").split("evidence/BUG-1.webm")[1][:600]
        )
        for name in ("BUG-<n>-console.png", "BUG-<n>-network.txt"):
            self.assertIn(f"`<out>/evidence/{name}`", files)
        for name in ("BUG-1-console.png", "BUG-1-network.txt"):
            self.assertIn(f"evidence/{name}", tree)

    def test_the_explorer_is_told_which_calls_run_at_once_and_the_guard_agrees(self):
        """One word the guard doesn't approve sends a whole call to Claude Code's slow permission check: the explorer's
        Bash paragraph names the words that run at once, and a chain of them is approved for it."""
        para = next(x for x in text("agents/qa-explorer.md").splitlines() if x.startswith("Write each Bash call"))
        words = "grep head tail cut sort uniq wc tr awk echo date ls jq".split()
        for word in (*words, "sed -n 'N,Mp'", "`|| true`", "`<out>/scratch/`", "slow permission check"):
            self.assertIn(word, para)
        slow = para.split("Anything else in it")[1].split("sends the whole call")[0]
        for word in ("`jq`", "`|| true`"):  # approved for it now: the slow list names neither
            self.assertNotIn(word, slow)
        self.assertNotIn("Read the `.playwright-cli/page-", para)  # a whole snapshot in the context: grep it instead
        self.assertIn("`<out>/scratch/", text("agents/qa-explorer.md").split("## Files you write")[1].split("\n\n")[0])
        steps_row = text("references/playwright-cli-tips.md").split("| Several steps |")[1].split("\n")[0]
        self.assertIn("scratch/", steps_row)
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "proj"
            (proj / "qa-out/run/scratch").mkdir(parents=True)
            chain = (
                "date -u +%Y%m%d-%H%M; echo ---; playwright-cli -s=qa click e3 && sleep 1; "
                f"playwright-cli -s=qa snapshot > '{proj}/qa-out/run/scratch/page.yml'; "
                f"grep -n Save '{proj}/qa-out/run/scratch/page.yml' | head -5 | tail -2; ls '{proj}/qa-out/run/scratch'; "
                "playwright-cli -s=qa snapshot | sed -n '1,40p' | cut -c1-200 | tr -s ' ' | awk '{print $1}' "
                "| sort | uniq -c | wc -l || true; playwright-cli -s=qa --raw eval 'JSON.stringify(1)' | jq -r ."
            )
            call = {"tool_name": "Bash", "tool_input": {"command": chain}, "cwd": str(proj)}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(g.evaluate(call | {"agent_type": "qa-sdet:qa-explorer"}), (None, True))
                find = "playwright-cli -s=qa find Save"
                for slow in ("X=1; " + chain, chain + " | jq -f x", chain + " || true x", "cd /tmp && " + find):
                    self.assertEqual(
                        g.evaluate(call | {"agent_type": "qa-explorer", "tool_input": {"command": slow}}), (None, False)
                    )

    def test_the_body_check_pipeline_is_approved_and_named_by_the_explorer_and_the_tips(self):
        """Step 9 reads a body into `qa-mem body-check`: the verb exists, the guard lets the pipe through, both docs name it."""
        self.assertIn("body-check", usage.COMMANDS)
        for doc in ("agents/qa-explorer.md", "references/playwright-cli-tips.md"):
            self.assertIn("| qa-mem body-check '<out>' --slug <slug> <#>", text(doc), doc)
        cmd = "playwright-cli -s=qa response-body 7 | qa-mem body-check '/p/qa-out/run' --slug form 7"
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "proj"
            (proj / "qa-out/run").mkdir(parents=True)
            (proj / "qa-out/run/.data").mkdir()
            marker_file(g, proj).write_text(  # body-check is held to the marker's run folder and slug
                json.dumps({"expires": time.time() + 3600, "run_dir": str(proj / "qa-out/run"), "slug": "form"})
            )
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                self.assertIsNone(bash_denial(g, cmd.replace("/p/", f"{proj}/"), str(proj), explorer=True), cmd)

    def test_the_explorers_files_never_tell_it_to_run_a_coordinator_command(self):
        """The guard denies the explorer qa-mem report, ingest, ingest-pending, prune, codemap-scan, dup-check and
        next-action (the coordinator's): what it reads must not send it to them. run-json.md only says what the report renders from."""
        with tempfile.TemporaryDirectory() as d:
            gt = load_guard(os.path.realpath(d))[0]
        files = [
            "agents/qa-explorer.md",
            *(
                f"references/{n}.md"
                for n in ("playwright-cli-tips", "ticket-tips", "heuristics", "bug-draft", "locators", "run-json")
            ),
        ]
        for name in files:
            body = text(name).replace("`qa-mem report` renders from it", "")
            for cmd in sorted(gt.COORDINATOR_CMDS):
                self.assertNotRegex(body, rf"qa-mem[`'\"]?\s+{cmd}\b", f"{name}: qa-mem {cmd}")

    def test_the_broken_output_probe_sees_fixed_elements_and_the_explorer_runs_it(self):
        """D#3: the probe was never called, and `offsetParent` is null for every position: fixed toast and modal."""
        from qa_sdet import probe as page_probe  # `qa-mem probe broken` runs it; the tips name the command

        tips = text("references/playwright-cli-tips.md")
        probe = page_probe.BROKEN_JS
        self.assertNotIn("offsetParent", probe)
        for want in (
            "getBoundingClientRect",
            "getComputedStyle",
            "elementFromPoint",
            "duplicate id",
            r"\{\{",
            "NaN",
            "zero count",
        ):
            self.assertIn(want, probe)
        self.assertNotIn("```", tips.split("## Look for broken output")[1].split("\n## ")[0])  # no script to paste
        step5 = text("agents/qa-explorer.md").split("5. **Cases, then the check loop.**")[1].split("\n6. ")[0]
        self.assertIn("Look for broken output", step5)
        self.assertIn("qa-mem probe broken", step5)  # the tool runs it, in the page and each shown frame
        self.assertIn("qa-mem probe broken", tips.split("## Look for broken output")[1].split("\n## ")[0])

    def test_the_browser_condition_recipes_pass_the_guard_and_the_fixtures_are_the_ones_named(self):
        """Narrow window, dark mode, dirty-form dialog and uploads: every command the tips give is allowed to the explorer,
        and an upload from the plugin's references folder needs no guard change."""
        tips = text("references/playwright-cli-tips.md")
        section = tips.split("## Browser conditions")[1].split("\n## ")[0]
        fixtures = ROOT / "references/upload-fixtures"
        names = re.findall(r"upload '<refs>/upload-fixtures/([\w.-]+)'", section)
        self.assertEqual(sorted(names), sorted(p.name for p in fixtures.iterdir()))  # the three, no others
        self.assertTrue(all(p.stat().st_size < 1024 and p.name.startswith("qa-sdet-") for p in fixtures.iterdir()))
        self.assertEqual((fixtures / "qa-sdet-empty.txt").stat().st_size, 0)
        self.assertEqual((fixtures / "qa-sdet-1x1.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertNotIn(b"%PDF", (fixtures / "qa-sdet-fake.pdf").read_bytes())  # text with a .pdf name, not a PDF
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            cmds = []
            for block in section.split("```")[1::2]:  # a command starts at `playwright-cli` or `qa-mem`; a script may
                for line in block.strip().splitlines():  # span lines
                    cmds.append(line) if line.startswith(("playwright-cli", "qa-mem")) else cmds.__setitem__(
                        -1, cmds[-1] + "\n" + line
                    )
            self.assertEqual(len(cmds), 5)  # qa-mem probe narrow, qa-mem probe dark, three uploads
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                for cmd in cmds:
                    cmd = cmd.replace("<refs>", str(ROOT / "references")).replace(
                        "<the width> <the height>", "1280 800"
                    )
                    self.assertIsNone(bash_denial(g, cmd, os.path.realpath(d), explorer=True), cmd[:120])
        self.assertIn("Never `dialog-accept`", section)
        self.assertIn("FOCUS:", section.split("**Dark mode**")[1].split("**Unsaved edits**")[0])
        self.assertIn("Browser conditions", text("agents/qa-explorer.md"))
        for kind in ("narrow", "dark"):  # the tool resizes and restores, sets and clears the scheme
            self.assertIn(f"qa-mem probe {kind}", section)
            self.assertIn(f"qa-mem probe {kind}", text("agents/qa-explorer.md"))

    def test_the_tab_typing_and_settling_recipes_pass_the_guard_and_the_explorer_names_them(self):
        """A popup tab, a field typed key by key, a count read until it settles, a control that moved: the explorer is
        sent to each section by its title, and every command there is allowed to it."""
        tips, explorer = text("references/playwright-cli-tips.md"), text("agents/qa-explorer.md")
        fill = {
            "<locator of the first part>": "getByLabel('Hours')",
            "<css of the parts>": "#time input",
            "<css of the count>": "#range",
            "<locator>": "getByRole('button', { name: 'Save' })",
            "<css of what appears>": "[role=status]",
        }
        settled = tips.split("## Settled, not just loaded")[1].split("\n## ")[0]
        self.assertIn("no `sleep`", settled)  # explorers with no wait recipe slept after clicks and polled with `find`
        self.assertIn("not there after 10 s", settled)
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                for title, commands in (
                    ("Second tab or popup", 2),
                    ("Type key by key", 1),
                    ("Settled, not just loaded", 2),
                    ("A control that moved", 0),
                ):
                    self.assertIn(f'"{title}"', explorer)
                    section = tips.split(f"## {title}")[1].split("\n## ")[0]
                    cmds = [x for block in section.split("```")[1::2] for x in block.strip().splitlines()]
                    self.assertEqual(len(cmds), commands, title)
                    for cmd in cmds:
                        for mark, value in fill.items():
                            cmd = cmd.replace(mark, value)
                        self.assertNotIn("<", cmd.split("--raw eval")[0], cmd)  # every placeholder has a stand-in here
                        self.assertIsNone(bash_denial(g, cmd, os.path.realpath(d), explorer=True), cmd[:120])
        self.assertIn(
            "tab-select 0", tips.split("## Second tab or popup")[1].split("\n## ")[0]
        )  # back to the first tab

    def test_a_ticket_run_reads_the_short_tips_whose_shared_sections_are_the_big_files_own(self):
        """Ticket mode reads ticket-tips.md, under a third of playwright-cli-tips.md: a section the two share is the same
        text, and every section the explorer cites is in the short file or named there for a Read with offset and limit."""
        tips, big = text("references/ticket-tips.md"), text("references/playwright-cli-tips.md")
        explorer = text("agents/qa-explorer.md")
        sections = lambda doc: {s.split("\n", 1)[0]: "## " + s.rstrip("\n") for s in doc.split("\n## ")[1:]}
        small, large = sections(tips), sections(big)
        shared = small.keys() & large.keys()
        for title in (
            "Settled, not just loaded",
            "Evidence image (bug or case)",
            "Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)",
        ):
            self.assertIn(title, shared)
        for title in shared:
            self.assertEqual(small[title], large[title], title)
        frame = next(x for x in big.splitlines() if x.startswith("**A page inside a frame**"))
        self.assertIn(frame, small["A page inside a frame"])
        self.assertLess(len(tips), len(big) // 3)
        pointers = small["In playwright-cli-tips.md, when you need it"]
        self.assertIn("offset", pointers)
        named = re.findall(r'"([^"]+)"', pointers)
        for title in ("Bug video", "Server-boundary probes", "Look for broken output"):
            self.assertIn(title, named)
        heads = lambda titles, t: any(h.startswith(t) for h in titles)
        for title in named:
            self.assertTrue(heads(large, title), title)
        for title in re.findall(r'"([A-Z][^"]+)"', explorer):  # every tips section the explorer sends it to
            if heads(large, title):
                self.assertTrue(heads(small, title) or title in named, title)
        ticket = next(x for x in explorer.splitlines() if x.startswith("- `ticket`:"))
        self.assertTrue(ticket.startswith("- `ticket`: `<refs>/ticket-tips.md`, `run-json.md`"), ticket)
        self.assertIn("offset and limit", ticket)

    def test_every_ticket_tips_recipe_runs_at_once_for_the_explorer(self):
        tips = text("references/ticket-tips.md")
        cmds = []
        for block in tips.split("```")[1::2]:
            for line in block.strip().splitlines():
                cmds.append(line) if line.startswith(("playwright-cli", "qa-mem")) else cmds.__setitem__(
                    -1, cmds[-1] + "\n" + line
                )
        self.assertEqual(len(cmds), 11, cmds)
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            run = proj / "qa-out/run"
            (run / ".data").mkdir(parents=True)
            marker_file(g, proj).write_text(
                json.dumps({"expires": time.time() + 3600, "run_dir": str(run), "slug": "form", "mode": "ticket"})
            )
            fill = {
                "<out>": str(run),
                "<slug>": "form",
                "<n>": "1",
                "<#>": "7",
                "<locator>": "getByRole('button', { name: 'Save' })",
                "<the wait script>": "1",
                "<css of the count>": "#range",
                "<css of what appears>": "[role=status]",
                "<BUG-n or TC-n>": "TC-1",
                "<css>": "#range",
                "<the label>": "TC-1 PASS: 12 rows",
                "<what you saw>": "12 rows",
                "<its message>": "TypeError: rows is undefined",
                "<its hash>": "a1b2c3d4",
                "<route>": "/form",
                "<its card title>": "Count is off",
                "<its card severity>": "HIGH",
                "<fragment>": '{"summary": "2 cases pass"}',
            }
            for cmd in cmds:
                for mark, value in fill.items():
                    cmd = cmd.replace(mark, value)
                self.assertNotRegex(cmd, r"<[\w#][^<>]*>")  # every placeholder has a stand-in here
                with mock.patch.dict(os.environ, env):
                    os.environ.pop("CLAUDE_PROJECT_DIR", None)
                    said = g.evaluate(
                        {
                            "tool_name": "Bash",
                            "tool_input": {"command": cmd},
                            "cwd": str(proj),
                            "agent_type": "qa-sdet:qa-explorer",
                        }
                    )
                self.assertEqual(said, (None, True), cmd[:160])

    def test_the_explorer_saves_turns_on_known_bugs_waits_and_the_time_after_its_cases(self):
        """Found on the laptop: a ticket run spent half its time after its cases, filmed a known bug again, slept after
        clicks and started calls with a variable."""
        explorer = text("agents/qa-explorer.md")
        step4 = explorer.split("4. **Read the card**")[1].split("\n5. ")[0]
        known = next(x for x in step4.splitlines() if "KNOWN BUGS are already reported" in x)
        self.assertIn('qa-mem record \'<out>\' --slug <slug> \'{"bugs": [{"hash":', known)
        self.assertIn("no new video, draft or image", known)
        para = next(x for x in explorer.splitlines() if x.startswith("Write each Bash call"))
        for said in ("`VAR=x`", "no fixed `sleep`", '"Settled, not just loaded"', "one Bash call"):
            self.assertIn(said, para)
        done = next(x for x in explorer.splitlines() if x.startswith("   - ticket mode:"))
        self.assertIn("about 10 calls or 2 minutes", done)
        self.assertIn("qa-mem finish", done)

    def test_filing_command_quotes_page_text(self):
        """A title quoting page text must not run `$(…)` or backticks in the user's shell."""
        cmd = re.search(r"`(acli jira workitem create [^`]+)`", text("references/run-setup.md")).group(1)
        title = "Status shows `id` and $(echo INJECTED) after Save"
        line = (
            cmd.replace("acli ", "printf '%s\\n' ", 1)
            .replace("<the draft's # title>", title)
            .replace("<absolute draft path>", "/p/bugs/BUG-1.md")
            .replace("<PROJ>", "DEMO")
        )
        out = subprocess.run(["bash", "-c", line], capture_output=True, text=True).stdout
        self.assertIn(title + "\n", out)
        self.assertNotIn("INJECTED after", out.replace(title, ""))

    def test_caller_labels_reach_the_explorer(self):
        """Labels the skills pass (`RULES:`, qa-explore's --focus as `FOCUS:`) are ones the explorer's Input names."""
        delegate = text("references/run-setup.md").split("## Delegate", 1)[1].split("\n## ", 1)[0]
        labels = set(re.findall(r"`([A-Z]+):", delegate))
        self.assertTrue({"RULES", "FOCUS"} <= labels, labels)
        explorer_input = text("agents/qa-explorer.md").split("## Input", 1)[1].split("\n## ", 1)[0]
        for label in labels:
            self.assertIn(f"`{label}:", explorer_input, label)
        self.assertIn("FOCUS:", text("skills/qa-explore/SKILL.md"))

    def test_duplicate_check_runs_the_known_bugs_search_before_filing(self):
        """Every filing command is preceded by a read-only Jira search the guard lets through."""
        reply = text("references/run-setup.md").split("## Reply", 1)[1]
        self.assertLess(reply.index("acli jira workitem search"), reply.index("acli jira workitem create"))
        self.assertIn("jira.md", reply)
        search = re.search(r"`(acli jira workitem search --jql '[^`]+)`", text("references/jira.md")).group(1)
        cmd = search.replace("<jiraProject>", "DEMO").replace("<2-3 key terms>", "speed limit saved")
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                self.assertIsNone(bash_denial(g, cmd, os.path.realpath(d)), cmd)

    def test_no_mcp_fallback_and_no_assumed_browser(self):
        for f in DOCS:
            self.assertNotRegex(f.read_text(), r"(?i)\bmcp\b", f.name)
        for f in ALL:
            self.assertNotRegex(
                f.read_text(),
                r"--browser\s*[= ]\s*(chrome|chromium|msedge|firefox|webkit)\b|\"browser\":\s*\"(chrome|msedge|firefox|webkit)\"",
                f.name,
            )

    def test_playwright_cli_verbs_in_docs_exist(self):
        for f in ALL:
            spans = re.findall(r"`([^`\n]+)`", f.read_text()) + re.findall(r"^playwright-cli .*", f.read_text(), re.M)
            for span in spans:
                for verb in re.findall(r"playwright-cli (?:-s=[\w-]+ )?(?:--raw )?([a-z][a-z-]+)", span):
                    self.assertIn(verb, PW_VERBS, f"{f.name}: `{span}`")

    def test_the_batch_eval_recipe_and_the_link_harvester_keep_their_fixes(self):
        tips = text("references/playwright-cli-tips.md")
        recipe = tips.split("Many values in one eval")[1].split("```")[1]
        for want in ("HTMLTextAreaElement", "HTMLSelectElement", "el.tagName", "checkValidity()", "requestSubmit()"):
            self.assertIn(want, recipe)  # the native setter of each tag; a form the browser blocks is never submitted
        self.assertNotIn("setTimeout(r, 300)", recipe)  # a bounded wait for the answer, not a fixed 300 ms
        for region in ("[role=status]", "[role=alert]", "[aria-live]"):  # found live: an app with toasts in a live
            self.assertIn(region, recipe)  # region and no role=status: every value read "undefined (unchanged…)"
        self.assertLess(recipe.index("checkValidity()"), recipe.index("requestSubmit()"))
        # found live: a create dialog built without a <form>, where `el.form.checkValidity()` threw and no value
        # got an answer
        self.assertLess(recipe.index("if (!el.form) return"), recipe.index("el.form.checkValidity()"))
        from qa_sdet import crawl  # `qa-mem probe map` and `qa-mem discover` run this harvester: one copy

        self.assertIn("qa-mem probe map", tips.split("## Map the page's states and links")[1].split("\n## ")[0])
        harvester = said = crawl.HARVESTER_JS
        self.assertNotIn("u.search", harvester)  # one path is one page: ?page=2 and ?sort=x are not new pages
        self.assertIn("'button-by-word'", harvester)  # a plain button named like an opener: a state, a kind of its own
        self.assertRegex(harvester, r"delete\|remove\|save\|send\|export\|upload\|download\|import\|sync\|deploy")
        self.assertIn("u.hash.startsWith('#/')", said)  # an app routed by the hash is many pages at one path
        states_loop = said.split("out.states.push")[0].rsplit("for (", 1)[1]
        self.assertIn(core.SKIP_LINK_RE.pattern, states_loop)  # a "Delete" menu item is no state to open
        self.assertIn(core.SKIP_LINK_RE.pattern, said.split("for (const el")[0])  # the links keep the same filter
        self.assertNotRegex(said, r'[$`"\\]')  # it sits in a double-quoted shell string

    def test_no_doc_passes_cursor_to_video_show_actions(
        self,
    ):  # 0.1.24 reads `--cursor none` as a boolean plus an argument
        for f in ALL:
            self.assertNotRegex(f.read_text(), r"video-show-actions[^\n`]*--cursor", f.name)

    def test_api_writes_flag_reaches_the_marker_the_brief_and_every_doc(self):
        self.assertIn("--api-writes", usage.COMMANDS["dispatch"])
        self.assertIn("--api-writes", usage.COMMANDS["marker"])
        for rel in (
            "skills/qa-explore/SKILL.md",
            "skills/qa-ticket/SKILL.md",
            "references/run-setup.md",
            "docs/GUIDE.md",
        ):
            self.assertIn("--api-writes", text(rel), rel)
        for rel in ("skills/qa-explore/SKILL.md", "skills/qa-ticket/SKILL.md"):
            self.assertIn("--api-writes", text(rel).split("---\n")[1], rel)  # the argument-hint
        self.assertIn("api_writes", text("agents/qa-explorer.md"))  # the brief line it reads

    def test_server_boundary_recipes_pass_the_guard_and_replace_curl(self):
        """Every command of the tips file's "Server-boundary probes" is approved for the explorer (qa-mem api-probe itself
        refuses its writes in a run without api_writes); the explorer no longer sends curl for a server rule."""
        explorer = text("agents/qa-explorer.md")
        self.assertNotIn("curl to an allowed host", explorer)
        for token in ("Server-boundary probes", "qa-mem api-probe", "api_writes: yes", "Left in the app"):
            self.assertIn(token, explorer)
        self.assertIn("Server-boundary probes", text("references/heuristics.md"))
        section = text("references/playwright-cli-tips.md").split("## Server-boundary probes")[1].split("\n## ")[0]
        blocks = re.findall(r"```\n(.*?)```", section, re.S)
        self.assertEqual(len(blocks), 4)  # the UI bypass, the reads, the writes, the encoding canary
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "proj"
            (proj / "qa-out").mkdir(parents=True)
            marker = lambda **m: marker_file(g, proj).write_text(json.dumps({"expires": time.time() + 3600, **m}))
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                ev = lambda cmd: g.evaluate(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": cmd},
                        "cwd": str(proj),
                        "agent_type": "qa-sdet:qa-explorer",
                    }
                )
                cmds = [
                    re.sub("<qaBaseUrl>", "https://qa.example.com", c.replace("<#>", "3").replace("<id>", "7"))
                    for b in blocks
                    for c in re.split(r"\n(?=playwright-cli |qa-mem )", b.strip())
                ]
                writes = [c for c in cmds if re.match(r"qa-mem api-probe (POST|PUT|PATCH|DELETE) ", c)]
                self.assertEqual(len(writes), 2)
                for api_writes in (True, False):  # qa-mem api-probe refuses a write without it (lib probe.py)
                    marker(api_writes=api_writes)
                    for cmd in cmds:
                        self.assertEqual(ev(cmd), (None, True), cmd)

    def test_every_eval_recipe_of_the_tips_passes_the_guard_unheld(self):
        """Found in review: the read-only map of the page (its exclusion /delete|remove|…|submit/i) was held as a Delete
        or Remove click, and refused to every locators run. Every eval call the two tips files show, in a code block or
        inline, is held in no role; one with no <placeholder> left in it is approved at once in each."""
        cmds = []
        for rel in ("references/playwright-cli-tips.md", "references/ticket-tips.md"):
            parts = text(rel).split("```")
            for block in parts[1::2]:
                cmds += re.split(r"\n(?=playwright-cli |qa-mem )", block.split("\n", 1)[1].strip())
            for prose in parts[0::2]:
                for span in re.findall(r"`((?:playwright-cli |--raw eval |eval )[^`\n]*)`", prose):
                    cmds.append(span if span.startswith("playwright-cli") else f"playwright-cli -s=qa {span}")
        cmds = [c for c in dict.fromkeys(cmds) if c.startswith("playwright-cli") and re.search(r"\beval\b", c)]
        self.assertGreaterEqual(len(cmds), 10)
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "proj"
            (proj / "qa-out").mkdir(parents=True)
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                for role, mode in (
                    (None, None),
                    ("qa-sdet:qa-explorer", "ticket"),
                    ("qa-sdet:qa-explorer", "locators"),
                ):
                    marker_file(g, proj).write_text(json.dumps({"expires": time.time() + 3600, "mode": mode}))
                    for cmd in cmds:
                        data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj)}
                        reason, approve, _, ask = g.verdict({**data, **({"agent_type": role} if role else {})})
                        self.assertIsNone(ask, (mode, cmd))
                        if not re.search(r"<[A-Za-z][^<>\n]*>", cmd):
                            self.assertEqual((reason, approve), (None, True), (mode, cmd))

    def test_frontmatter(self):
        fm = lambda p: dict(re.findall(r"^([\w-]+): (.*)$", p.read_text().split("---\n")[1], re.M))
        for path in SKILLS:
            meta, body = fm(path), path.read_text().split("---\n", 2)[2]
            self.assertEqual(meta["name"], path.parent.name)
            if meta.get("disable-model-invocation") != "true":
                self.assertIn("Use when", meta["description"], path.parent.name)
            for flag in re.findall(r"--[a-z]+", meta.get("argument-hint", "")):
                self.assertIn(flag, body, f"{path.parent.name}: {flag}")
        self.assertEqual(
            fm(ROOT / "skills/qa-setup/SKILL.md").get("disable-model-invocation"), "true"
        )  # it edits Claude Code's settings
        for path in AGENTS:
            meta = fm(path)
            self.assertEqual(meta["name"], path.stem)
            self.assertIn(meta["model"], ("haiku", "sonnet", "opus", "inherit"), path.name)
            self.assertIn(meta["effort"], ("low", "medium", "high", "xhigh", "max"), path.name)

    def test_productivity_workflow_contracts_in_docs(self):
        """Skills and references wire the new session-check, batch explore, resume/retest, bug-sync and prep flows."""
        self.assertIn("qa-mem session-check", text("references/run-setup.md"))
        self.assertIn("qa-mem session-check --record", text("skills/qa-login/SKILL.md"))
        for token in ("qa-mem prep", "qa-mem plan-find", "--resume", "--retest", "--all"):
            self.assertIn(token, text("skills/qa-ticket/SKILL.md"))
        for token in ("--changed", "--top", "qa-mem gaps --changed"):
            self.assertIn(token, text("skills/qa-explore/SKILL.md"))
        for token in ("inboxJql", "qa-mem bug-sync"):
            self.assertIn(token, text("skills/qa-inbox/SKILL.md"))
        self.assertIn("jiraAcField", text("references/jira.md"))
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                self.assertEqual(
                    g.evaluate(
                        {
                            "tool_name": "Bash",
                            "tool_input": {"command": "qa-mem session-check --record"},
                            "cwd": os.path.realpath(d),
                        }
                    ),
                    (None, True),
                )

    def test_retest_cases_come_from_the_prior_plan_with_their_steps(self):
        """plan-find's retest_cases name the cases (no steps or expected result); prior_passed entries are complete. The
        skill must copy the prior plan's case objects for those ids, or the explorer gets cases it can't run."""
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"QA_SDET_CONFIG": f"{d}/c.json"}):
            run = Path(d) / "qa-out/2026-11-24-PROJ-1"
            (run / ".data").mkdir(parents=True)
            case = {
                "id": "TC-1",
                "ticket": "PROJ-1",
                "ac": "AC-1",
                "title": "t",
                "route": "/f",
                "steps": ["s"],
                "expected": "e",
            }
            (run / ".data/plan.json").write_text(
                json.dumps({"kind": "ticket", "tickets": [{"key": "PROJ-1"}], "cases": [case]})
            )
            (run / ".data/run-f.json").write_text(
                json.dumps({"target": "/f", "cases": [{"id": "TC-1", "status": "FAIL"}]})
            )
            entry = runstate._run_state(run)["retest_cases"][0]
        self.assertFalse(
            {"steps", "expected"} & set(entry)
        )  # copying these verbatim would drop what the explorer checks
        retest = text("references/planning.md").split("## Retest from an older folder")[1]  # the skill points here
        self.assertIn(
            "the prior plan's case objects (steps and expected included) whose ids are in `retest_cases`", retest
        )

    def test_the_ticket_skill_runs_each_ticket_in_its_own_folder_with_what_the_cli_gives(self):
        """One folder per ticket, re-run in place: the skill's rundir call, its dispatch flags and the plan_state fields it
        reads are the CLI's and plan-find's."""
        skill, plan = text("skills/qa-ticket/SKILL.md"), text("skills/qa-plan/SKILL.md")
        for doc in (skill, plan):
            self.assertIn("rundir '${CLAUDE_PROJECT_DIR}' --keys <KEY>", doc)
            self.assertNotRegex(doc, r"--keys K1,K2")  # the CLI refuses several keys: one folder per ticket
        self.assertIn("--keys KEY", usage.COMMANDS["rundir"])
        table = skill.split("## 2. Plan and cases")[1].split("## 3. Test")[0]
        for flag in ("--all", "--cases"):
            self.assertIn(flag, usage.COMMANDS["dispatch"])
            self.assertIn(f"| `{flag}", table)
        state = text("lib/qa_sdet/runstate.py")
        for field in ("has_runs", "builds", "retest_cases", "incomplete_routes", "run_dir", "subset_of"):
            self.assertIn("`subset_of`" if field == "subset_of" else f"`latest_run.{field}`", skill)
            self.assertIn(f'"{field}"', state)
        self.assertIn("## Retest from an older folder", text("references/planning.md"))
        self.assertIn('planning.md, "Retest from an older folder"', skill)
        # the first row that fits decides: --retest reruns only retest_cases even on a new build (the user asked for those
        # cases); a build that can't be read is not a new build (a live run re-ran every case of an interrupted ticket)
        rows = [r.split("|")[1].strip() for r in table.splitlines() if r.startswith("  | ") and "---" not in r]
        self.assertEqual(
            rows,
            [
                "When",
                "`--retest`",
                "`--all`, or the live build is known (not `unknown`) and not in `latest_run.builds`",
                "`latest_run.incomplete_routes` is not empty (`--resume`, or no flag)",
                "none of these",
            ],
        )
        # --retest with nothing to retest must say so, not end silently (a new build no longer turns it into --all)
        retest_row = next(r for r in table.splitlines() if r.startswith("  | `--retest` |"))
        self.assertIn("`latest_run.retest_cases` is empty: the last row's reply", retest_row)

    def test_batch_explore_skips_routes_that_need_a_record_id(self):
        """`gaps --json` lists detail routes under `needs_id`; the batch must leave them out, not open '/x/:id'."""
        skill = text("skills/qa-explore/SKILL.md")
        self.assertIn("`needs_id`", skill)
        self.assertIn('"needs_id"', text("lib/qa_sdet/gaps.py"))  # the key gaps --json writes

    def test_explorer_tools_are_the_ones_the_guard_allows(self):  # a denylist inherited every MCP server of the session
        meta = dict(re.findall(r"^([\w-]+): (.*)$", text("agents/qa-explorer.md").split("---\n")[1], re.M))
        mapper = dict(re.findall(r"^([\w-]+): (.*)$", text("agents/qa-mapper.md").split("---\n")[1], re.M))
        # beside the allowlist, never instead of it: no MCP tool, however a session or plugin offers one
        for agent in (meta, mapper):
            self.assertEqual(agent.get("disallowedTools"), "mcp__*", agent["name"])
            self.assertIn("tools", agent, agent["name"])
        # the explorer's input is its brief and procedure; the mapper reads the project's CLAUDE.md for its conventions
        self.assertEqual((meta.get("omitClaudeMd"), mapper.get("omitClaudeMd")), ("true", None))
        with tempfile.TemporaryDirectory() as d:
            g, _ = load_guard(os.path.realpath(d))
        tools = {t.strip() for t in meta["tools"].split(",")}  # its only tools: the guard keeps no list of them
        self.assertNotIn("Agent", tools)
        self.assertFalse([t for t in tools if t.startswith("mcp__")], tools)
        for name in re.findall(r"`<out>/(bugs|repro|evidence|\.data)/([^`]+)`", text("agents/qa-explorer.md")):
            self.assertIn(name[0], g.EXPLORER_FILES)
        # the mapper fixes a rejected map with Edit: the guard approves it on its code map, and PostToolUse re-reads it
        self.assertEqual({t.strip() for t in mapper["tools"].split(",")}, {"Read", "Grep", "Glob", "Write", "Edit"})
        self.assertIn("Edit", json.loads(text("hooks/hooks.json"))["hooks"]["PostToolUse"][0]["matcher"].split("|"))
        self.assertIn("at most 10 at a time", text("skills/qa-init/SKILL.md"))  # Haiku mappers, the laptop's cap

    def test_the_guides_scope_names_every_agent_the_guard_checks(self):
        """The guard decides QA work only: the guide's Scope paragraph names each subagent whose every call it checks,
        and the hook the plugin runs is the one that asks in_scope first."""
        scope = text("docs/GUIDE.md").split("**Scope:**")[1].split("\n")[0]
        with tempfile.TemporaryDirectory() as d:
            g, _ = load_guard(os.path.realpath(d))
        for role in g.guard_paths.QA_ROLES:
            self.assertIn(f"`{role}`", scope)
        for word in ("`playwright-cli`", "`qa-mem`", "run marker", "`setup-permissions`"):
            self.assertIn(word, scope)
        hook = json.loads(text("hooks/hooks.json"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("hooks/pretooluse.py", hook)
        self.assertIn("guard_paths.in_scope(data)", text("hooks/pretooluse.py"))

    def test_leftover_test_data_line_is_the_one_the_report_reads(self):
        explorer = text("agents/qa-explorer.md")
        self.assertIn("`Left in the app: ", explorer)
        self.assertIn("Left in the app:", text("lib/qa_sdet/report.py"))
        self.assertIn("`Old test data in the app: ", explorer)  # an earlier run's record it sees: named, never deleted
        self.assertIn("Old test data in the app", text("lib/qa_sdet/report.py"))

    def test_bug_sync_search_reads_every_page_and_is_approved(self):  # without --paginate acli stops at its first page
        for rel in ("skills/qa-inbox/SKILL.md", "skills/qa-memory/SKILL.md"):  # acli's first page: 30 bugs
            line = next(x for x in text(rel).splitlines() if "| qa-mem bug-sync" in x)
            found = re.search(r"`(acli jira workitem search [^`]+\| qa-mem bug-sync)`", line)
            cmd = re.sub(r"<(that )?JQL>", "key in (P-1)", found.group(1))
            self.assertIn("--paginate", cmd, rel)
            with tempfile.TemporaryDirectory() as d:
                g, env = load_guard(os.path.realpath(d))
                (Path(os.path.realpath(d)) / "qa-out").mkdir()
                with mock.patch.dict(os.environ, env):
                    self.assertEqual(
                        g.evaluate({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": os.path.realpath(d)}),
                        (None, True),
                        cmd,
                    )

    def test_the_documents_state_the_caps_and_the_forget_forms_of_the_code(self):
        self.assertIn(
            f"freshest {core.MAX_FACTS} facts, {core.MAX_LOCATORS} locators, {core.MAX_COVERAGE} coverage rows",
            text("docs/GUIDE.md"),  # its Memory DB section, moved from README
        )
        hint = text("skills/qa-memory/SKILL.md").split("---\n")[1]
        for form in re.findall(r"forget \w+", "forget " + usage.COMMANDS["forget"]):
            self.assertIn(form, hint)

    def test_crawl_and_discover_are_qa_mem_commands_not_an_agent(self):
        # found live: one 20-turn agent for 19 routes and ~1,280 locators ran out of turns twice and saved almost nothing
        self.assertFalse((ROOT / "agents/qa-crawler.md").exists())
        init, explore = text("skills/qa-init/SKILL.md"), text("skills/qa-explore/SKILL.md")
        self.assertIn("qa-mem crawl '<run>'", init)
        self.assertIn("qa-mem discover '<run>'", explore)
        for skill in (init, explore):
            self.assertIn("run_in_background", skill)  # minutes long: a foreground Bash call ends at 10 minutes
        self.assertIn("crawl", usage.COMMANDS)
        self.assertIn("discover", usage.COMMANDS)
        hooks = json.loads(text("hooks/hooks.json"))["hooks"]
        self.assertNotIn("qa-crawler", hooks["SubagentStop"][0]["matcher"])
        self.assertNotIn("Mode `map`", text("agents/qa-explorer.md"))
        for f in ALL + sorted((ROOT / "hooks").glob("*.py")):
            self.assertNotIn("qa-crawler", f.read_text(), f.name)

    def test_the_explorer_stops_on_every_page_start_blocker(self):  # found live: it reached a 404 target via goto
        step1 = re.search(r"^1\. \*\*Start.*\n2\. \*\*Its result.*", text("agents/qa-explorer.md"), re.M).group(0)
        for scope in ("`browser`", "`session`", "`page`"):
            self.assertIn(scope, step1)
        self.assertIn("don't reach it another way", step1)
        # page-start records the blocker itself: a reason quoted into a fragment broke the shell (`can't start`)
        self.assertNotIn("<its reason>", step1)
        self.assertIn("qa-mem finish '<out>' --slug <slug> --close", step1)

    def test_continue_and_adaptive_use_explore_next(self):
        skill = text("skills/qa-explore/SKILL.md")
        for flag in ("--continue", "--adaptive"):
            self.assertIn(flag, skill.split("---")[1])  # in argument-hint
            self.assertIn(f"**`{flag}", skill)
        self.assertIn("qa-mem explore-next", skill)
        self.assertIn("up to 2 more pages", skill)  # the settled cap on adaptive expansion
        self.assertIn('"leads"', text("references/run-json.md"))

    def test_the_graph_surfaces_are_documented(self):
        for doc in ("docs/GUIDE.md", "skills/qa-memory/SKILL.md"):
            self.assertIn("impact <route|", text(doc))
        self.assertIn("impact", usage.COMMANDS)
        for doc in ("skills/qa-plan/SKILL.md", "skills/qa-ticket/SKILL.md"):
            self.assertIn("impacted_routes", text(doc))
        self.assertIn("impacted_routes", text("lib/qa_sdet/memory.py"))  # the key prep's context carries

    def test_hypothesis_and_target_route_reach_the_cli_the_skill_the_setup_and_the_explorer(self):
        for flag in ("--hypothesis", "--target-route"):
            for doc in ("docs/GUIDE.md", "skills/qa-explore/SKILL.md", "references/run-setup.md"):
                self.assertIn(flag, text(doc), f"{doc}: {flag}")
            self.assertIn(flag, usage.COMMANDS["dispatch"])
        skill = text("skills/qa-explore/SKILL.md")
        for word in ("`frontier`", "`run_patterns`", "`entry_route`", "`entry_chain`"):
            self.assertIn(word, skill)
        self.assertIn("HYPOTHESIS:", text("agents/qa-explorer.md"))
        self.assertIn("test data", text("agents/qa-explorer.md"))
        for key in ("frontier", "run_patterns"):  # the keys explore-next writes
            self.assertIn(f'"{key}"', text("lib/qa_sdet/runstate.py"))

    def test_the_user_guide_names_every_command(self):
        guide = text("docs/GUIDE.md")
        for name in usage.COMMANDS:
            self.assertRegex(guide, rf"`qa-mem {re.escape(name)}[ `]", name)
        for skill in SKILLS:
            self.assertIn(f"/qa-sdet:{skill.parent.name}", guide, skill.parent.name)
        self.assertIn("(docs/GUIDE.md)", text("README.md"))

    def test_the_readme_is_one_screen_that_links_the_guide_and_agents_md(self):
        readme = text("README.md")
        self.assertLessEqual(len(readme.splitlines()), README_LINES)
        for link in ("(docs/GUIDE.md)", "(AGENTS.md)"):
            self.assertIn(link, readme)

    def test_agents_md_names_only_paths_and_commands_that_exist(self):
        """AGENTS.md is an agent's map of the repo: a path or `qa-mem` command it names that isn't there sends it astray."""
        doc = text("AGENTS.md")
        spans = re.findall(r"`([^`\n]+)`", doc)
        tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        tops = {line.split("/", 1)[0] for line in tracked.splitlines()}
        paths = [s for s in spans if s.split("/", 1)[0] in tops and " " not in s]
        self.assertGreater(len(paths), 20, paths)
        for path in paths:
            self.assertTrue(any(ROOT.glob(re.sub(r"<[^<>]+>", "*", path).rstrip("/"))), path)
        commands = [c for s in spans for c in re.findall(r"\bqa-mem ([a-z][\w-]*)", s)]
        self.assertGreater(len(commands), 5, commands)
        for name in commands:
            self.assertIn(name, usage.COMMANDS, name)

    def test_agents_md_maps_every_folder_skill_agent_and_reference(self):
        doc = text("AGENTS.md")
        spans = set(re.findall(r"`([^`\n]+)`", doc))
        tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        folders = {line.split("/", 1)[0] for line in tracked.splitlines() if "/" in line}
        for folder in sorted(folders):
            self.assertIn(f"{folder}/", spans, folder)
        for skill in SKILLS:
            self.assertIn(f"/qa-sdet:{skill.parent.name}", doc, skill.parent.name)
        for agent in AGENTS:
            self.assertIn(f"`{agent.stem}`", doc, agent.stem)
        for ref in sorted(ROOT.glob("references/*.md")):
            self.assertIn(f"`{ref.name}`", doc, ref.name)

    def test_no_doc_or_agent_offers_a_run_limit(self):  # every run goes until the agent reaches its verdict
        gone = re.compile(
            r"--budget|--minutes|--max-turns|--total-budget|--total-minutes|--more-budget|qa-mem spend"
            r"|turn_limit|budget_limit|time_limit|maxTurns"
        )
        for doc in [ROOT / "README.md", ROOT / "docs/GUIDE.md", ROOT / "AGENTS.md", *DOCS]:
            self.assertIsNone(gone.search(doc.read_text()), doc.name)
        for name in ("marker", "dispatch"):
            self.assertIsNone(gone.search(usage.COMMANDS[name]), name)
        self.assertNotIn("spend", usage.COMMANDS)
        # a run Claude Code or the user cuts short still keeps its results
        self.assertIn("INCOMPLETE", text("agents/qa-explorer.md").split("**Cases, then the check loop.**")[1])

    def test_stop_reason_and_the_expansion_gate_are_documented(self):
        from qa_sdet import ingest

        for reason in ingest.STOP_REASONS:
            self.assertIn(reason, text("references/run-json.md"), reason)
        self.assertIn("stop_reason", text("agents/qa-explorer.md"))
        skill = text("skills/qa-explore/SKILL.md")
        for word in ("expand_recommended", "stop_reason"):
            self.assertIn(word, skill)
        self.assertIn("expand_recommended", text("docs/GUIDE.md"))
        self.assertIn('"expand_recommended"', text("lib/qa_sdet/runstate.py"))

    def test_observed_endpoints_are_documented_where_gaps_and_the_card_are(self):
        self.assertIn("unexercised_apis", text("docs/GUIDE.md"))
        self.assertIn("unexercised_apis", text("skills/qa-memory/SKILL.md"))
        self.assertIn("UNEXERCISED ENDPOINTS", text("agents/qa-explorer.md"))
        self.assertIn("UNEXERCISED ENDPOINTS", text("lib/qa_sdet/cards.py"))  # the card line the explorer prompt names

    def test_a_ticket_run_stops_after_its_cases(self):  # 20 of 63 post-case minutes went to the card's open lists
        explorer = text("agents/qa-explorer.md")
        step4 = explorer.split("4. **Read the card**")[1].split("\n5. ")[0]
        step5 = explorer.split("5. **Cases, then the check loop.**")[1].split("\n6. ")[0]
        for label in ("UNVISITED STATES (", "UNEXERCISED ENDPOINTS ("):  # what dispatch drops from a ticket brief
            self.assertIn(label, text("lib/qa_sdet/ops.py"))
        self.assertIn("explore-mode lists (a ticket brief doesn't carry them)", step4)
        self.assertIn(
            "Never open a state that deletes, removes or signs out.", step4
        )  # nor do card or harvester list it
        # found live: an explorer given one case checked three more AC of its ticket: the brief listed all of them
        # and the run was done only when "every AC has been checked"
        self.assertIn(
            "in ticket mode try only the boundary and negative values of the fields your cases' AC name", step5
        )
        self.assertIn("in ticket mode, only for fields a given case or one of its AC names", step5)  # server boundary
        self.assertIn("in explore mode, or when one of your cases' AC names the condition", step5)  # browser conditions
        done = next(x for x in step5.splitlines() if x.startswith("   - ticket mode:"))
        self.assertIn("every AC your cases name has been checked", done)
        self.assertIn("boundary and negative values of the fields those AC name", done)
        self.assertNotIn("every AC has been checked", explorer)
        self.assertNotIn("risks next to them", done)  # open-ended: the run never knew it was done
        for heading in ("Acceptance criteria your cases check", "Other acceptance criteria of their tickets"):
            self.assertIn(heading, text("lib/qa_sdet/ops.py"))
        self.assertIn("Other acceptance criteria", step5)  # what the explorer does with the AC that are not its own

    def test_the_checks_rules_ask_for_come_before_the_first_approved_change(self):
        """Found live: the project's rules asked for a check before any change, and an explorer made its approved change
        without it. The rule says so, beside the other RULES text, and the explorer reports it in its notes."""
        explorer = text("agents/qa-explorer.md")
        rule = next(x for x in explorer.splitlines() if x.startswith("- The caller's `RULES:`"))
        for word in ("Before the first change", "`MAY CHANGE:`", "`notes`", "make no change"):
            self.assertIn(word, rule, word)

    def test_a_run_changes_only_what_the_user_approved(self):
        """Found live: an explorer whose case lacked its precondition created a shared record nobody had approved. The
        brief's MAY CHANGE lines are the explorer's whole licence, and every file that tells it to save says so."""
        from qa_sdet import ops

        explorer = text("agents/qa-explorer.md")
        self.assertIn("`MAY CHANGE:`", explorer.split("## Input", 1)[1].split("\n## ", 1)[0])  # the brief's label
        self.assertIn("`TEST DATA:`", explorer.split("## Input", 1)[1].split("\n## ", 1)[0])
        self.assertIn('"TEST DATA (', text("lib/qa_sdet/ops.py"))
        self.assertTrue(any(x.startswith("- `TEST DATA:`") for x in explorer.splitlines()))  # its rule, Working style
        self.assertIn("MAY CHANGE", text("lib/qa_sdet/ops.py"))
        self.assertIn("`MAY CHANGE:`", text("references/run-setup.md").split("## Delegate", 1)[1].split("\n## ", 1)[0])
        rule = next(x for x in explorer.splitlines() if x.startswith("- QA data is shared"))
        for word in (
            "`MAY CHANGE:`",
            "`needs_setup`",
            "BLOCKED",
            "COMPLETED",  # a case that lacks its setup blocks the case, never the run
            "`FOCUS:`",  # a charter approves nothing: the incident's limit sat in one
            "a group",
            "a schedule",
            "shared view",
            "setting",
            "a user or role",
            "field devices",
        ):
            self.assertIn(word, rule, word)
        # what let the explorer build its own setup, and the question a later card would show as a decision
        for gone in ("set it up, or test within it", "test data you can't create", "one you created", "QUESTIONs for"):
            self.assertNotIn(gone, explorer, gone)
        step5 = explorer.split("5. **Cases, then the check loop.**")[1].split("\n6. ")[0]
        self.assertIn("is a change", step5)  # the recipes that save, submit or upload
        for doc in ("references/playwright-cli-tips.md", "references/heuristics.md", "references/run-json.md"):
            self.assertIn("MAY CHANGE", text(doc), doc)
        planning = text("references/planning.md")
        plan = json.loads(re.search(r"```json\n(.*?)```", planning, re.S).group(1))
        self.assertEqual(ops.may_change(plan), (plan["may_change"], False))  # the example is lines the tool takes
        self.assertTrue(plan["may_change"])
        self.assertIn("- `may_change`", planning)
        for skill in ("qa-ticket", "qa-explore"):  # they ask the user at every run, or take the flag
            body = text(f"skills/{skill}/SKILL.md")
            self.assertIn("--may-change", body.split("---\n")[1], skill)  # the argument hint
            self.assertIn("`may_change`", body, skill)
        self.assertIn("`may_change`", text("skills/qa-plan/SKILL.md"))  # a plan alone approves nothing
        for doc in ("README.md", "docs/GUIDE.md"):
            self.assertIn("may_change", text(doc), doc)
        # what a run changed is its own to list, and the report says it at the top
        run_json = text("references/run-json.md")
        example = re.search(r"```json\n(.*?)```", run_json, re.S).group(1)
        self.assertIn('"changes": [', example)
        self.assertIn("- `changes`", run_json)
        self.assertIn("`changes`", rule)
        step9 = re.search(r"^9\. \*\*Finish.*", explorer, re.M).group(0)
        self.assertIn("`changes`", step9)
        self.assertIn("Changes made in the app", text("lib/qa_sdet/report_blocks.py"))
        self.assertIn("Changes made in the app", text("docs/GUIDE.md"))

    def test_a_write_call_that_only_read_is_named_in_the_form_the_tool_reads(self):
        """A search sent as POST changed nothing: the explorer says so in `notes` on a `Read-only:` line, the one form
        the stop check and the report read (signals.read_only_calls)."""
        from qa_sdet import signals

        bullet = next(x for x in text("references/run-json.md").splitlines() if x.startswith("- `changes`"))
        example = re.search(r"`(Read-only: [^`]+)`", bullet).group(1)
        self.assertEqual(signals.read_only_calls(example), {("POST", "/api/search"), ("POST", "/api/client-log")})
        step9 = re.search(r"^9\. \*\*Finish.*", text("agents/qa-explorer.md"), re.M).group(0)
        self.assertEqual(
            signals.read_only_calls(re.search(r"`(Read-only: [^`]+)`", step9).group(1)), {("POST", "/api/search")}
        )

    def test_cases_test_the_tickets_acs_merged_where_steps_and_oracle_match(self):
        """Laptop feedback: a plan tested a vendor date picker's own typing and Tab order, split boundary values with one
        oracle into a case each, and built a fixture only to repeat a step another case covered. Cases test the ACs;
        one case holds the values one oracle judges; no cap on the count."""
        cases = text("references/planning.md").split("## Cases")[1].split("\n## ")[0]
        for word in ("third-party", "unless an AC names it", "same steps and oracle", "one oracle", "fixture"):
            self.assertIn(word, cases, word)
        self.assertNotIn("(131 and 1000 are two cases)", cases)  # one oracle (rejected): one case
        self.assertNotRegex(cases, r"(?i)at most \d+ cases|no more than \d+ cases")
        for skill in ("skills/qa-plan/SKILL.md", "skills/qa-ticket/SKILL.md"):
            self.assertIn("same steps and oracle", text(skill), skill)

    def test_a_plan_checks_the_data_facts_its_cases_rest_on(self):
        """Found live: a plan trusted a stale fact about a record's settings, and its explorer went looking for a setup
        that did not exist."""
        planning = text("references/planning.md")
        self.assertIn("precondition unverified", planning)
        self.assertIn("`relevant_facts`", planning)  # where the planner reads each fact's day and build
        self.assertIn("build {x['build']", text("lib/qa_sdet/memory.py"))

    def test_blindspots_is_a_command_and_documented(self):
        self.assertIn("blindspots", usage.COMMANDS)
        for doc in ("docs/GUIDE.md", "skills/qa-memory/SKILL.md"):
            self.assertIn("blindspots", text(doc), doc)
        for section in (
            "UNVISITED STATES",
            "UNEXERCISED ENDPOINTS",
            "UNTESTED TARGETS",
        ):  # what the stop check reads in the brief
            self.assertIn(section, text("lib/qa_sdet/audit.py"))
            self.assertIn(section, text("docs/GUIDE.md") + text("lib/qa_sdet/cards.py"))

    def test_the_spec_template_passes_the_checker(self):  # the contract and qa-mem audit-bugs must not disagree
        from qa_sdet import audit

        tmpl = re.search(r"```ts\n(.*?)```", text("references/bug-draft.md"), re.S).group(1)
        body = (
            tmpl
            + "test('t', async ({ page }) => { await page.goto('/form'); await expect(page.getByRole('status')).toBeVisible(); });\n"
        )
        self.assertEqual(audit.spec_issues(body.replace("<qaBaseUrl>", "https://qa.example")), [])

    def test_a_locators_run_asks_for_low_effort_and_the_others_keep_the_agents_own(self):
        """A locators explorer only opens and closes states (the tool confirms the locators): on the fixture it got the
        same 11 of 15 at low effort as at high, for 22% less. Explore and ticket runs keep the frontmatter's effort."""
        delegate = text("references/run-setup.md").split("## Delegate\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn('a `locators` run passes `effort: "low"` on that Agent call', delegate)
        meta = dict(re.findall(r"^([\w-]+): (.*)$", text("agents/qa-explorer.md").split("---\n")[1], re.M))
        self.assertEqual((meta["model"], meta["effort"]), ("haiku", "high"))

    def test_the_critic_is_opt_in_and_read_only(self):
        meta = dict(re.findall(r"^([\w-]+): (.*)$", text("agents/qa-reviewer.md").split("---\n")[1], re.M))
        self.assertEqual((meta["tools"], meta["model"]), ("Read", "haiku"))
        for skill in ("qa-ticket", "qa-explore"):
            body = text(f"skills/{skill}/SKILL.md")
            self.assertIn("--verify", body.split("---\n")[1])  # in argument-hint
            self.assertIn("qa-sdet:qa-reviewer", body)
            self.assertIn(".data/review.json", body)

    def test_plugin_log_and_feedback_skill_match_code(self):
        self.assertIn("plugin-log", usage.COMMANDS)
        self.assertTrue((ROOT / "skills/qa-feedback/SKILL.md").is_file())
        for rel in ("README.md", "docs/GUIDE.md", "skills/qa-setup/SKILL.md", "hooks/guard_log.py", "hooks/denied.py"):
            self.assertNotIn("guard-denials.log", text(rel), rel)
            self.assertIn("plugin-log.jsonl", text(rel), rel)
        self.assertIn("pluginLog", text("docs/GUIDE.md"))
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            self.assertIn("plugin-log", g.MANUAL_WRITES)
            proj = Path(os.path.realpath(d)) / "proj"
            proj.mkdir()
            with mock.patch.dict(os.environ, env):
                cmd = f"qa-mem plugin-log note --project '{proj}' 'test note'"
                self.assertEqual(
                    g.evaluate({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj)}), (None, True)
                )
                self.assertIsNotNone(
                    g.evaluate(
                        {
                            "tool_name": "Bash",
                            "tool_input": {"command": cmd},
                            "cwd": str(proj),
                            "agent_type": "qa-sdet:qa-explorer",
                        }
                    )[0]
                )

    def test_the_module_map_names_every_module_below_the_ones_it_imports(self):
        import ast

        doc = text(".claude/CLAUDE.md")
        self.assertIn("## Module map", doc)
        section = doc.split("## Module map")[1]
        listed = re.findall(r"^- `(\w+)`:", section, re.M)
        self.assertEqual(sorted(listed), sorted(p.stem for p in (ROOT / "lib/qa_sdet").glob("[!_]*.py")))
        for i, name in enumerate(listed):  # imports that run as the module loads; a function may import any module
            top = ast.parse(text(f"lib/qa_sdet/{name}.py")).body
            needs = {n.module or a.name for n in top if isinstance(n, ast.ImportFrom) and n.level for a in n.names}
            self.assertEqual(needs - set(listed[:i]), set(), f"{name} imports a module the map lists below it")
        for hook in (ROOT / "hooks").glob("*.py"):
            self.assertIn(f"`{hook.stem}`", section)
        guards = re.findall(r"`(guard\w*)`", next(ln for ln in section.splitlines() if "`guard_paths`" in ln))
        for i, name in enumerate(guards):  # the guard's modules, in the order the map gives them
            top = ast.parse(text(f"hooks/{name}.py")).body
            needs = {a.name for n in top if isinstance(n, ast.Import) for a in n.names if a.name.startswith("guard")}
            self.assertEqual(needs - set(guards[:i]), set(), f"{name} imports a guard module the map lists after it")


if __name__ == "__main__":
    unittest.main()
