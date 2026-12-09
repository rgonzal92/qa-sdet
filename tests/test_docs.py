"""The instruction files and the code must agree: drift here makes agents fail quietly. Contracts only: a doc may be
reworded freely, except the explorer's safety lines (test_the_explorer_carries_its_safety_rules)."""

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

from qa_sdet import approvals, core, doctor, plan_lint, report, results, run_folder, runstate, usage

AGENTS = sorted(ROOT.glob("agents/*.md"))
SKILLS = sorted(ROOT.glob("skills/*/SKILL.md"))
TICKET_SKILLS = ("qa-plan", "qa-run", "qa-verify")  # references/ticket-stages.md
REMOVED_SKILLS = tuple("-".join(("qa", s)) for s in ("analyze", "trace", "report", "ticket"))  # built: not named here
DOCS = SKILLS + AGENTS + sorted(ROOT.glob("references/*.md"))
ALL = DOCS + [ROOT / "README.md", ROOT / "docs/GUIDE.md", ROOT / "AGENTS.md"]
text = lambda rel: (ROOT / rel).read_text()
README_LINES = 100  # install, the main commands, where output goes; the rest is in docs/GUIDE.md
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
    }
    with mock.patch.dict(os.environ, env):
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        return load_hook("guard_docs"), env


def bash_denial(g, cmd, cwd, explorer=False):
    """The guard's deny reason for a Bash call, or None, as its verdict gives it (an explorer's, or the main session's)."""
    data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd)}
    return g.verdict({**data, "agent_type": "qa-sdet:qa-explorer" if explorer else ""})[0]


def marker_file(g, proj):
    """The run marker of the project folder proj, in its qa-out as the loaded guard names it (made here)."""
    home = Path(g.guard_paths.qa_out_of(str(proj)))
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
                if name not in ("REPORT.md", "INBOX.md", "JIRA.md", "qa-rules.md", "plugin-digest-YYYY-MM-DD.md"):
                    self.assertTrue(
                        any((ROOT / d / name).exists() for d in ("references", "agents", ".", ".claude"))
                        or any(ROOT.glob(re.sub(r"<[^<>]+>", "*", span))),  # a repo path: `skills/*/SKILL.md`
                        f"{f.name}: {span}",
                    )
            for link in re.findall(r"\]\(([^)#<>\s]+)\)", body):
                self.assertTrue(link.startswith("http") or (f.parent / link).exists(), f"{f.name}: {link}")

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
            run_folder.data(run).mkdir(parents=True)
            run_folder.plan(run).write_text(json.dumps(plan))
            out = report.render_report(run)
        self.assertEqual((plan["cases"][0]["id"], plan["tickets"][0]["acs"][0]["id"]), ("TC-1", "AC-1"))
        self.assertIn("\n<details><summary>TC-1 ", out)  # REPORT.md shows its ids as plan.json gives them
        self.assertRegex(out, r"\n<details><summary>TC-1 .* · AC-1</summary>\n")
        self.assertIn("*Preconditions:* ", out)
        self.assertIn("*Why:* ", out)
        self.assertEqual({c["priority"] for c in plan["cases"]} - {"P1", "P2", "P3"}, set())
        for field in (
            "expected_source",
            "assumption",
            "resolution_impact",
            "objective",
            "source_analysis",
            "rationale",
            "navigation",
            "out_of_scope_findings",
        ):
            self.assertIn(f"`{field}`", text("references/planning.md"), field)  # the optional report fields

    def test_the_handoff_runs_at_once_for_the_main_session_only(self):
        """Stage 4 relays `qa-mem report '<run-folder>' --handoff`: the guard approves it for the main session at once, and
        refuses it to the explorer (a coordinator command); the docs that hand off name it so."""
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            run = Path(os.path.realpath(d)) / "proj/qa-out/PROJ-1"
            run_folder.data(run).mkdir(parents=True)
            cmd = f"qa-mem report '{run}' --handoff"
            ev = lambda role: g.evaluate(
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(run.parent.parent), "agent_type": role}
            )
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                self.assertEqual(ev(""), (None, True))
                self.assertIn("coordinator", ev("qa-sdet:qa-explorer")[0] or "")
        for rel in ("references/ticket-stages.md", "skills/qa-run/SKILL.md", "references/run-setup.md"):
            self.assertIn("qa-mem report '<run-folder>' --handoff", text(rel), rel)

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

    def test_the_explorers_files_never_tell_it_to_run_a_coordinator_command(self):
        """The guard denies the explorer qa-mem report, ingest, codemap-scan and dup-check
        (the coordinator's): what it reads must not send it to them. run-json.md only says what the report renders from."""
        with tempfile.TemporaryDirectory() as d:
            gt = load_guard(os.path.realpath(d))[0]
        files = [
            "agents/qa-explorer.md",
            *(
                f"references/{n}.md"
                for n in ("playwright-cli-tips", "ticket-tips", "heuristics", "bug-draft", "run-json")
            ),
        ]
        for name in files:
            body = text(name).replace("`qa-mem report` renders from it", "")
            for cmd in sorted(gt.EXPLORER_BLOCKED_QAMEM):
                self.assertNotRegex(body, rf"qa-mem[`'\"]?\s+{cmd}\b", f"{name}: qa-mem {cmd}")

    def test_a_ticket_run_reads_the_short_tips_whose_shared_sections_are_the_big_files_own(self):
        """Ticket mode reads ticket-tips.md, under half of playwright-cli-tips.md: a section the two share is the same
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
        self.assertLess(len(tips), len(big) // 2)
        self.assertIn("--evidence", small["Case, record, finish"])
        self.assertIn("--evidence-error", small["Case, record, finish"])
        pointers = small["In playwright-cli-tips.md, when you need it"]
        self.assertIn("offset", pointers)
        named = re.findall(r'"([^"]+)"', pointers)
        for title in (
            "Bug video",
            "Server-boundary probes",
            "Look for broken output",
            "Human-like interaction and exceptions",
            "Keyboard-only accessibility",
            "Type key by key",
        ):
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

    def test_no_guide_line_is_a_wall_of_text(self):  # 0.37: the manual CLI line was 16 KB on one line
        long = [n for n, line in enumerate(text("docs/GUIDE.md").splitlines(), 1) if len(line) > 3000]
        self.assertEqual(long, [])

    def test_the_explorers_first_read_and_the_memory_skill_stay_small(self):  # TEST-014
        """A small model reads the explorer prompt and its explore-mode references on its first turn: every byte is
        context it carries all run. Each rule lives in one file; a duplicate or a long example grows the payload."""
        payload = (
            "agents/qa-explorer.md",
            *(f"references/{n}.md" for n in ("playwright-cli-tips", "heuristics", "run-json")),
        )
        sizes = {rel: len((ROOT / rel).read_bytes()) for rel in payload}
        # 0.37 cut it from 48,120 bytes to 36,810 keeping every rule (the roadmap's 33,500 would have cost rules);
        # raised to 60,000 then 80,000 on 2026-12-07 (the user's call) so rules stay clear rather than squeezed
        self.assertLessEqual(sum(sizes.values()), 80_000, sizes)
        self.assertLessEqual(len((ROOT / "skills/qa-memory/SKILL.md").read_bytes()), 5_000)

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

    def test_playwright_cli_verbs_in_docs_exist(self):
        for f in ALL:
            spans = re.findall(r"`([^`\n]+)`", f.read_text()) + re.findall(r"^playwright-cli .*", f.read_text(), re.M)
            for span in spans:
                for verb in re.findall(r"playwright-cli (?:-s=[\w-]+ )?(?:--raw )?([a-z][a-z-]+)", span):
                    self.assertIn(verb, PW_VERBS, f"{f.name}: `{span}`")

    def test_the_tips_act_as_a_person_and_the_link_harvester_keeps_its_fixes(self):
        """Changed 2026-12-02: the batch eval that set many values with the native setter and submitted by script is
        gone; text is typed key by key, a control is used as a person uses it, and a script submit is a server-boundary
        probe's fallback only."""
        tips = text("references/playwright-cli-tips.md")
        section = lambda title: tips.split(f"\n## {title}")[1].split("\n## ")[0]
        self.assertNotIn("Many values in one eval", tips)
        human = section("Human-like interaction and exceptions")
        for word in ("Control+a", "Backspace", '["type", "<locator>", "<text>"]', "drag", "mousewheel", "keydown",
                     "force: true", 'type="color', "Setup is not the check", "Server-boundary probes"):  # fmt: skip
            self.assertIn(word, human)
        self.assertIn("qa-mem probe keyboard", section("Keyboard-only accessibility"))
        self.assertIn("Escape", section("Keyboard-only accessibility"))
        probes = section("Server-boundary probes (no secrets read)")
        self.assertLess(probes.index("type '131'"), probes.index("requestSubmit()"))  # typed first; script submit last
        for title in (t.split("\n", 1)[0] for t in tips.split("\n## ")[1:]):
            body = section(title)
            if not title.startswith("Server-boundary probes"):
                self.assertNotIn("requestSubmit", body, title)  # no other recipe submits by script
            self.assertNotRegex(body, r"playwright-cli -s=qa fill\b", title)  # no recipe fills a value
        from qa_sdet import session  # `qa-mem probe map` runs this harvester: one copy

        self.assertIn("qa-mem probe map", tips.split("## Map the page's states and links")[1].split("\n## ")[0])
        harvester = said = session.HARVESTER_JS
        self.assertNotIn("u.search", harvester)  # one path is one page: ?page=2 and ?sort=x are not new pages
        self.assertIn("'button-by-word'", harvester)  # a plain button named like an opener: a state, a kind of its own
        self.assertRegex(harvester, r"delete\|remove\|save\|send\|export\|upload\|download\|import\|sync\|deploy")
        self.assertIn("u.hash.startsWith('#/')", said)  # an app routed by the hash is many pages at one path
        states_loop = said.split("out.states.push")[0].rsplit("for (", 1)[1]
        self.assertIn(core.SKIP_LINK_RE.pattern, states_loop)  # a "Delete" button is no state to open
        self.assertNotIn("[role=menuitem]", harvester)  # a menu's item is no state, its opener is (core.MENU_ITEM)
        self.assertIn(f"startsWith('{core.MENU_ITEM}')", states_loop)
        self.assertIn(core.SKIP_LINK_RE.pattern, said.split("for (const el")[0])  # the links keep the same filter
        self.assertNotRegex(said, r'[$`"\\]')  # it sits in a double-quoted shell string

    def test_no_doc_passes_cursor_to_video_show_actions(
        self,
    ):  # 0.1.24 reads `--cursor none` as a boolean plus an argument
        for f in ALL:
            self.assertNotRegex(f.read_text(), r"video-show-actions[^\n`]*--cursor", f.name)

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
            # 0.41: a model or effort here would pin the agent past the config's `subagents` (and `inherit`)
            self.assertNotIn("model", meta, path.name)
            self.assertNotIn("effort", meta, path.name)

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
        self.assertEqual(tools, {"Bash", "Read", "Write", "Edit", "Grep", "Glob"})
        self.assertNotIn("Agent", tools)
        self.assertFalse([t for t in tools if t.startswith("mcp__")], tools)
        for _, name in re.findall(r"`<out>/(bugs|repro|evidence|\.data)/([^`]+)`", text("agents/qa-explorer.md")):
            self.assertIsNone(g.OWNED.fullmatch(name), name)  # no file qa-mem owns: the guard lets it write each
        # the mapper fixes a rejected map with Edit: the guard approves it on its code map, and PostToolUse re-reads it
        self.assertEqual({t.strip() for t in mapper["tools"].split(",")}, {"Read", "Grep", "Glob", "Write", "Edit"})
        self.assertIn("Edit", json.loads(text("hooks/hooks.json"))["hooks"]["PostToolUse"][0]["matcher"].split("|"))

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

    def test_the_documents_state_the_caps_and_the_forget_forms_of_the_code(self):
        guide = text("docs/GUIDE.md")
        self.assertIn(
            f"freshest {core.MAX_FACTS} facts, {core.MAX_LOCATORS} locators, {core.MAX_COVERAGE} coverage rows",
            guide,  # its Memory DB section, moved from README
        )
        self.assertIn(
            f"at most {core.MAX_TRACES} traces app-wide, {core.MAX_TRACE_HINTS} trace hints per trace, page and kind "
            f"({core.MAX_PAGE_TRACE_HINTS} per page and kind), "
            f"{core.MAX_TRACE_FILES} tracked source files and {core.MAX_TRACE_LOCATIONS} affected locations per trace",
            guide,
        )
        hint = text("skills/qa-memory/SKILL.md").split("---\n")[1]
        for form in re.findall(r"forget \w+", "forget " + usage.COMMANDS["forget"]):
            self.assertIn(form, hint)
        self.assertIn("traces [route] [--json]", hint)

    def test_the_user_guide_names_every_command(self):
        guide = text("docs/GUIDE.md")
        for name in usage.COMMANDS:
            self.assertRegex(guide, rf"`qa-mem {re.escape(name)}[ `]", name)
        for skill in SKILLS:
            self.assertIn(f"/qa-sdet:{skill.parent.name}", guide, skill.parent.name)
        self.assertIn("(docs/GUIDE.md)", text("README.md"))

    def test_the_guide_names_the_hooks_hooks_json_runs_and_no_other(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        guide = (ROOT / "docs/GUIDE.md").read_text()
        for event in hooks:
            self.assertIn(f"`{event}`", guide, event)
        self.assertNotIn("Stop", hooks)  # a main-session turn starts nothing
        self.assertIn("(no `Stop` hook)", guide)
        self.assertNotIn("`Stop`/`SubagentStop`", guide)
        self.assertEqual([e["matcher"] for e in hooks["PostToolUse"]], ["Write|Edit", "Bash"])
        self.assertIn("`when-qa.sh --active`", guide)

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

    def test_stop_reason_is_documented(self):
        from qa_sdet import run_folder

        for reason in run_folder.STOP_REASONS:
            self.assertIn(reason, text("references/run-json.md"), reason)
        self.assertIn("stop_reason", text("agents/qa-explorer.md"))

    def test_every_block_reason_is_documented(self):
        """GLOSSARY, Block reason: the explorer picks each reason by its name in step 5, as `qa-mem case` takes it."""
        from qa_sdet import core

        step5 = re.search(r"^   - BLOCKED:.*", text("agents/qa-explorer.md"), re.M).group(0)
        guide_case = next(line for line in text("docs/GUIDE.md").splitlines() if line.startswith("| `qa-mem case "))
        for reason in core.BLOCK_REASONS:
            self.assertIn(f"`{reason}`", step5, reason)
            self.assertRegex(guide_case, rf"\b{re.escape(reason)}\b", reason)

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

    def test_the_spec_template_passes_the_checker(self):  # the contract and qa-mem audit-bugs must not disagree
        from qa_sdet import audit

        tmpl = re.search(r"```ts\n(.*?)```", text("references/bug-draft.md"), re.S).group(1)
        body = (
            tmpl
            + "test('t', async ({ page }) => { await page.goto('/form'); await expect(page.getByRole('status')).toBeVisible(); });\n"
        )
        self.assertEqual(audit.spec_issues(body.replace("<qaBaseUrl>", "https://qa.example")), [])

    def test_the_agents_run_on_haiku_at_high_effort_unless_configured(self):
        from qa_sdet import subagents

        for name in ("qa-explorer", "qa-mapper"):
            r = subagents.resolve(name, {}, "claude", {})
            self.assertEqual((r.model, r.effort, r.model_source), ("haiku", "high", "built-in"), name)
        self.assertIn("By default `qa-explorer` and `qa-mapper` run on Haiku at effort `high`", text("docs/GUIDE.md"))
        delegate = text("references/run-setup.md").split("## Delegate")[1].split("\n## ")[0]
        self.assertIn("`model` and `effort` as dispatch's `agent` gives them", delegate)
        self.assertIn("`model` and `effort` as the scan's `agent` gives them", text("skills/qa-init/SKILL.md"))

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

    def test_pi_package_manifest_matches_plugin(self):
        """package.json exposes qa-sdet as a zero-dependency Pi package aligned with plugin.json and Pi's skill spec."""
        plugin = json.loads(text(".claude-plugin/plugin.json"))
        pkg = json.loads(text("package.json"))
        self.assertEqual(pkg["name"], plugin["name"])
        self.assertEqual(pkg["version"], plugin["version"])
        self.assertIn("pi-package", pkg.get("keywords", []))
        self.assertNotIn("dependencies", pkg)
        pi_manifest = pkg.get("pi", {})
        self.assertTrue(pi_manifest.get("extensions"))
        self.assertTrue(pi_manifest.get("skills"))
        for key in ("extensions", "skills"):
            for rel in pi_manifest[key]:
                self.assertTrue((ROOT / rel).exists(), f"package.json pi.{key}: {rel}")
        for skill in SKILLS:
            fm = skill.read_text().split("---\n", 2)[1]
            meta = dict(re.findall(r"^([\w-]+): (.*)$", fm, re.M))
            self.assertRegex(meta["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$", skill.parent.name)
            self.assertLessEqual(len(meta["name"]), 64, skill.parent.name)
            desc = meta["description"].strip().strip("'\"")
            self.assertLessEqual(len(desc), 1024, skill.parent.name)
            # Pi uses a strict YAML parser: unquoted ': ' inside description or unquoted leading '[' breaks discovery
            if ": " in meta["description"]:
                self.assertTrue(
                    (meta["description"].startswith("'") and meta["description"].endswith("'"))
                    or (meta["description"].startswith('"') and meta["description"].endswith('"')),
                    f"{skill.parent.name}: quote YAML description containing ': '",
                )
            hint = meta.get("argument-hint", "")
            if hint.startswith("["):
                self.assertTrue(
                    (hint.startswith('"') and hint.endswith('"')) or (hint.startswith("'") and hint.endswith("'")),
                    f"{skill.parent.name}: quote YAML argument-hint starting with '['",
                )

    def test_the_broken_output_probe_sees_fixed_elements(self):
        """D#3: `offsetParent` is null for every position: fixed toast and modal: the probe reads the box and style."""
        from qa_sdet import probe

        js = probe.BROKEN_JS
        self.assertNotIn("offsetParent", js)
        for want in ("getBoundingClientRect", "getComputedStyle", "elementFromPoint", "duplicate id", r"\{\{", "NaN"):
            self.assertIn(want, js)
        self.assertIn("zero count", js)

    def test_no_run_retests_from_another_folder(self):
        """0.37 retired the cross-folder retest (retest_of, prior_passed, subset_of): a retest runs in the ticket's own
        folder, whose plan.json holds the whole cases; plan-find's retest_cases only name them."""
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"QA_SDET_CONFIG": f"{d}/c.json"}):
            run = Path(d) / "qa-out/2026-11-24-PROJ-1"
            run_folder.data(run).mkdir(parents=True)
            case = {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "title": "t", "route": "/f", "steps": ["s"]}
            run_folder.plan(run).write_text(
                json.dumps({"kind": "ticket", "tickets": [{"key": "PROJ-1"}], "cases": [{**case, "expected": "e"}]})
            )
            run_folder.run_file(run, "f").write_text(
                json.dumps({"target": "/f", "cases": [{"id": "TC-1", "status": "FAIL"}]})
            )
            entry = runstate.plan_find(core.project_of(run), run_dir=run)["latest_run"]["retest_cases"][0]
        self.assertFalse({"steps", "expected"} & set(entry))
        self.assertNotIn("## Retest from an older folder", text("references/planning.md"))
        for f in ("references/planning.md", "references/ticket-stages.md", "skills/qa-run/SKILL.md", "docs/GUIDE.md"):
            for word in ("retest_of", "prior_passed", "subset_of"):
                self.assertNotIn(word, text(f), f)

    def test_the_ticket_stages_read_only_what_the_cli_gives(self):
        """The rundir and dispatch flags the ticket stages and skills use, and the plan_state fields they read, exist."""
        stages = text("references/ticket-stages.md")
        self.assertIn("--keys KEY [--title <text>] [--rename]", usage.COMMANDS["rundir"])
        for stage in ("## Stage 1", "## Stage 2"):  # a ticket's folder is named by its title: <KEY>-<slug>
            body = stages.split(stage, 1)[1].split("\n## ", 1)[0]
            self.assertIn("qa-mem rundir '<project>' --keys <KEY> --title '<its Jira summary>'", body, stage)
        ticket_docs = ("references/ticket-stages.md", "references/run-setup.md", "references/planning.md", "README.md")
        for f in (*ticket_docs, "skills/qa-verify/SKILL.md", "docs/GUIDE.md"):  # 0.39: ticket folders in tickets/
            self.assertIn("qa-out/tickets/<KEY>-<slug>", text(f), f)
            self.assertIsNone(re.search(r"qa-out/<KEY>(?:-<slug>)?/", text(f).replace("legacy `qa-out/<KEY>", "")), f)
        rows = re.findall(r"\| `(--[a-z-]+)", stages.split("## Stage 3: Execute")[1].split("## Stage 4")[0])
        self.assertLessEqual({"--cases", "--retest", "--all"}, set(rows))
        for flag in rows:
            if flag not in ("--retest", "--resume"):  # the skill's own arguments
                self.assertIn(flag, usage.COMMANDS["dispatch"], flag)
        state = text("lib/qa_sdet/runstate.py")
        for f in ["references/ticket-stages.md"] + [f"skills/{s}/SKILL.md" for s in TICKET_SKILLS]:
            for field in re.findall(r"`(?:latest_run|reusable_plan)\.(\w+)`", text(f)):
                self.assertIn(f'"{field}"', state, f"{f}: {field}")

    def test_qa_inbox_documents_archive_and_restore_layout(self):
        """qa-inbox's automatic archiving (qa-out/tickets/ <-> qa-out/archive/) is documented in the skill and guide."""
        for rel in ("skills/qa-inbox/SKILL.md", "docs/GUIDE.md"):
            doc = text(rel)
            self.assertIn("qa-out/tickets/", doc, rel)
            self.assertIn("qa-out/archive/", doc, rel)
        self.assertIn("archive:", text("skills/qa-inbox/SKILL.md"))

    def test_the_ticket_skills_are_three_and_the_removed_ones_are_gone(self):
        """qa-analyze, qa-trace and qa-report became modes of qa-plan and qa-run (0.36), as qa-ticket became qa-verify
        (0.22): their folders are gone, and no file names them but the guide's one migration line."""
        for skill in TICKET_SKILLS:
            self.assertTrue((ROOT / "skills" / skill / "SKILL.md").is_file(), skill)
        for old in REMOVED_SKILLS:
            self.assertFalse((ROOT / "skills" / old).exists(), old)
        plan, run = text("skills/qa-plan/SKILL.md"), text("skills/qa-run/SKILL.md")
        self.assertRegex(plan.split("---\n", 2)[2], r"[Nn]ever opens? a browser")
        for flag in ("--trace", "--technical", "--save", "--analyze-only", "--no-trace", "--repo", "--faults"):
            self.assertIn(flag, plan, flag)
        for ref in ("references/ticket-stages.md", "references/planning.md", "references/feature-trace.md"):
            self.assertIn(ref, plan, ref)
        self.assertIn("--report-only", run)
        self.assertRegex(run, r"--report-only[^\n]*[Nn]ever opens? a browser")
        for skill in ("qa-run", "qa-verify"):
            body = text(f"skills/{skill}/SKILL.md")
            self.assertIn("references/run-setup.md", body, skill)
            self.assertIn("references/ticket-stages.md", body, skill)
            self.assertIn("Discovery review", body, skill)
        try:
            r = subprocess.run(
                ["git", "-C", str(ROOT), "grep", "-n", "-E", r"qa-(analyze|trace|report|ticket)\b", "--", ":!tests"],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except OSError:
            self.skipTest("no git")
        if r.returncode not in (0, 1):
            self.skipTest("not a git checkout")
        left = [
            x for x in r.stdout.splitlines() if not x.startswith("docs/GUIDE.md:") or "**Replaced in 0.36:**" not in x
        ]
        self.assertEqual(left, [], "files still naming a removed skill")

    def test_the_card_labels_the_stop_check_reads_are_the_ones_the_explorer_reads(self):
        """cards.py prints the open sections from brief_format, whose open_sections the stop check reads back
        (test_dispatch's round trip); the explorer's docs name the same labels."""
        from qa_sdet import brief_format

        for label in brief_format.OPEN_SECTIONS:
            self.assertIn(label, text("references/heuristics.md"), label)
        self.assertIn(brief_format.UNEXERCISED_ENDPOINTS, text("agents/qa-explorer.md"))

    def test_plugin_log_and_feedback_skill_match_code(self):
        from qa_sdet import plugin_log

        self.assertIn("plugin-log", usage.COMMANDS)
        skill, guide = text("skills/qa-feedback/SKILL.md"), text("docs/GUIDE.md")
        self.assertIn("plugin-log.jsonl", guide)
        self.assertIn("pluginLog", guide)
        # found in an audit: the skill's --type list left out agent_usage, so `show --type agent_usage` was never offered
        types = re.search(r"`--type ([a-z_|]+)`", skill)
        self.assertIsNotNone(types, "the skill names the --type values")
        self.assertEqual(types.group(1).split("|"), list(plugin_log.EVENT_TYPES))
        for sub in ("analyze", "export", "show", "note", "clear"):
            self.assertIn(f"{sub} [", usage.COMMANDS["plugin-log"])
            self.assertIn(f"plugin-log {sub}", skill, sub)
            self.assertIn(f"- `{sub}", guide.split("### 7.10 Plugin log", 1)[1].split("\n---", 1)[0], sub)
        for flag in ("--run", "--json"):
            self.assertIn(flag, usage.COMMANDS["plugin-log"])
            self.assertIn(flag, skill)
            self.assertIn(flag, guide)

    def test_every_command_the_docs_give_runs_at_once(self):
        """A documented command the guard doesn't approve sends the whole call to Claude Code's slow permission check (or
        is refused): every recipe and chain the skills, references and explorer give runs at once for the role that
        runs it, and the examples the tool reads parse as the docs write them."""
        import shlex

        from qa_sdet import inbox, steps

        explorer, tips = text("agents/qa-explorer.md"), text("references/playwright-cli-tips.md")
        blocks = (
            lambda doc: [  # a block's commands: a line starting playwright-cli or qa-mem, a script may span lines
                c for b in doc.split("```")[1::2] for c in re.split(r"\n(?=playwright-cli |qa-mem )", b.strip())
            ]
        )
        section = lambda title: tips.split(f"## {title}")[1].split("\n## ")[0]
        fill = {
            "<locator of the first part>": "getByLabel('Hours')",
            "<css of the parts>": "#time input",
            "<css of the count>": "#range",
            "<locator>": "getByRole('button', { name: 'Save' })",
            "<css of what appears>": "[role=status]",
            "<the wait script>": "1",
            "<BUG-n or TC-n>": "TC-1",
            "<css>": "#range",
            "<the label>": "TC-1 FAIL: 131 saved",
            "<what you saw>": "12 rows",
            "<its message>": "TypeError: rows is undefined",
            "<its hash>": "a1b2c3d4",
            "<route>": "/form",
            "<its card title>": "Count is off",
            "<its card severity>": "HIGH",
            "<fragment>": '{"summary": "2 cases pass"}',
            "<STATUS>": "PASS",
            "<slug>": "form",
            "<n>": "1",
            "<#>": "7",
            "<id>": "7",
            "<qaBaseUrl>": "https://qa.example.com",
            "<the width> <the height>": "1280 800",
            "<refs>": str(ROOT / "references"),
        }

        def filled(cmd, out):
            for mark, value in {"<out>": out, **fill}.items():
                cmd = cmd.replace(mark, value)
            return cmd

        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            run = proj / "qa-out/run"
            run_folder.data(run).mkdir(parents=True)
            (run / "scratch").mkdir()
            marker = lambda **m: marker_file(g, proj).write_text(json.dumps({"expires": time.time() + 3600, **m}))
            no_marker = lambda: marker_file(g, proj).unlink(missing_ok=True)
            ev = lambda cmd, role="": g.evaluate(
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj), "agent_type": role}
            )
            ex = "qa-sdet:qa-explorer"
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)

                with self.subTest("run-setup: setup and teardown, the coordinator's alone"):
                    chains = re.findall(r"```\n(.*?)```", text("references/run-setup.md"), re.S)
                    self.assertTrue(chains)
                    for block in chains:
                        cmd = block.strip().replace("<project>", str(proj)).replace("<run-folder>", str(run))
                        cmd = re.sub(r" \[[^\]]*\]", " --faults", cmd.replace("<route>", "/form"))
                        self.assertEqual(ev(cmd), (None, True), cmd)
                        self.assertIn("coordinator", ev(cmd, ex)[0] or "", cmd)  # they set the run marker

                with self.subTest("the main session's Jira reads and memory calls"):
                    hint = next(  # doctor's inboxJql example: a double-quoted JQL broke the --jql word
                        n.value
                        for n in __import__("ast").walk(__import__("ast").parse(text("lib/qa_sdet/doctor.py")))
                        if isinstance(n, __import__("ast").Constant)
                        and isinstance(n.value, str)
                        and '"inboxJql":' in n.value
                    )
                    jql = json.loads("{" + hint.removeprefix("e.g. ") + "}")["inboxJql"]
                    line = next(
                        x
                        for x in text("skills/qa-inbox/SKILL.md").splitlines()
                        if "acli jira workitem search --jql" in x
                    )
                    for value in (jql, "summary ~ 'it''s' ORDER BY updated DESC"):  # each ' written '\''
                        cmd = (
                            line.strip("`")
                            .replace("<JQL>", value.replace("'", "'\\''"))
                            .replace("${CLAUDE_PROJECT_DIR}", str(proj))
                        )
                        words = shlex.split(cmd.split(" | ")[0])
                        self.assertEqual(words[words.index("--jql") + 1], value, cmd)
                        self.assertEqual(ev(cmd), (None, True), cmd)
                    search = re.search(r"`(acli jira workitem search --jql '[^`]+)`", text("references/jira.md")).group(
                        1
                    )
                    cmd = search.replace("<jiraProject>", "DEMO").replace("<2-3 key terms>", "speed limit saved")
                    self.assertIsNone(ev(cmd)[0], cmd)
                    for rel in ("skills/qa-inbox/SKILL.md", "skills/qa-memory/SKILL.md"):
                        bug_sync = next(x for x in text(rel).splitlines() if "| qa-mem bug-sync" in x)
                        found = re.search(r"`(acli jira workitem search [^`]+\| qa-mem bug-sync)`", bug_sync).group(1)
                        self.assertIn("--paginate", found, rel)  # without it acli stops at its first page
                        self.assertEqual(ev(re.sub(r"<(that )?JQL>", "key in (P-1)", found)), (None, True), rel)
                    self.assertEqual(ev("qa-mem session-check --record"), (None, True))
                    note = f"qa-mem plugin-log note --project '{proj}' 'test note'"
                    self.assertEqual(ev(note), (None, True))
                    self.assertIsNotNone(ev(note, ex)[0])  # the user's, not the explorer's
                    self.assertEqual(re.findall(r"--limit (\d+)", line), [str(inbox.SEARCH_LIMIT)], line)

                with self.subTest(
                    "the explorer's run-file calls, step script, bug video and ticket tips, under its marker"
                ):
                    marker(run_dir=str(run), slug="form", mode="ticket")
                    calls = re.findall(r"`(qa-mem (?:case|record|finish|run-cases) '<out>'[^`]*)`", explorer)
                    self.assertTrue(any(c.startswith("qa-mem run-cases ") for c in calls), calls)
                    for call in calls + blocks(text("references/ticket-tips.md")) + blocks(section("Bug video")):
                        cmd = re.sub(r"<[^<>]*>", "x", filled(call, str(run)))
                        self.assertEqual(ev(cmd, ex), (None, True), cmd[:160])
                    script = next(c for c in calls if c.startswith("qa-mem run-cases "))
                    parsed = steps.parse(shlex.split(script)[-1], ["TC-1", "TC-2"], {"qa.example.com"})
                    self.assertEqual(list(parsed), ["TC-1", "TC-2"])  # the example is read as it teaches
                    typed = [s for c in parsed.values() for s in c if isinstance(s, list) and s[0] == "type"]
                    self.assertTrue(typed and all(len(s) == 3 for s in typed), parsed)  # into a field, key by key
                    pipe = "playwright-cli -s=qa response-body 7 | qa-mem body-check '<out>' --slug form 7"
                    self.assertIn("| qa-mem body-check '<out>' --slug <slug> <#>", explorer)
                    self.assertEqual(ev(filled(pipe, str(run)), ex), (None, True))
                    chain = (  # the words the explorer's Bash paragraph says run at once
                        f"pwd; mkdir -p '{run}/evidence'; "
                        "date -u +%Y%m%d-%H%M; echo ---; playwright-cli -s=qa click e3 && sleep 1; "
                        f"playwright-cli -s=qa snapshot > '{run}/scratch/page.yml'; "
                        f"echo hi | tee '{run}/scratch/t.txt'; "
                        f"cp '{run}/scratch/t.txt' '{run}/evidence/BUG-1-network.txt'; "
                        f"grep -e '/api/x' '{run}/scratch/page.yml'; "
                        f"grep -C 2 '/api/x' '{run}/scratch/page.yml'; mkdir -p '{run}/scratch/sub'; "
                        f"playwright-cli -s=qa snapshot > '{run}/scratch/sub/p.yml'; rm '{run}/scratch/sub/p.yml'; "
                        f"grep -n Save '{run}/scratch/page.yml' | head -5 | tail -2; ls '{run}/scratch'; "
                        f"cat '{run}/scratch/page.yml' | wc -l; "
                        "playwright-cli -s=qa snapshot | sed -n 1,5p; "
                        "playwright-cli -s=qa snapshot | head -40 | cut -c1-200 | tr -s ' ' | grep -i save "
                        "| sort | uniq -c | wc -l || true; playwright-cli -s=qa --raw eval 'JSON.stringify(1)' | jq -r ."
                    )
                    self.assertEqual(ev(chain, ex), (None, True))
                    for slow in ("X=1; " + chain, chain + " | jq -f x", "cd /tmp && playwright-cli -s=qa find Save"):
                        self.assertEqual(ev(slow, ex), (None, False), slow[:60])
                    for unapproved in (  # the closed grammar: other tools, a write, a glob in a folder part or a group
                        f"rg Save '{run}/scratch/page.yml'",
                        "playwright-cli -s=qa snapshot | sed -n 's/a/b/p'",
                        "playwright-cli -s=qa snapshot | awk '{print $1 > \"x\"}'",
                        f"diff -r . '{run}/scratch'",
                        f"ls '{run}'/*/page.yml",
                        "{ playwright-cli -s=qa snapshot; }",
                    ):
                        self.assertNotEqual(ev(unapproved, ex), (None, True), unapproved)

                with self.subTest("the explorer's cheap reads (Inspect cheaply), in either mode"):
                    cheap = explorer.split("## Inspect cheaply", 1)[1].split("\n## ", 1)[0]
                    cheap += " ".join(re.findall(r"`--raw generate-locator [^`]+`", explorer))  # step 4's
                    reads = [
                        s
                        for s in re.findall(r"`([^`\n]+)`", cheap)
                        if re.match(r"(--raw (eval|find|snapshot|generate-locator)|snapshot) ", s)
                    ]
                    self.assertGreaterEqual(len(reads), 6, reads)  # 5 rungs, 1 keep
                    self.assertTrue(any("--filename='<out>/scratch/" in s for s in reads), reads)  # never inline
                    for mode in ("ticket", "explore"):
                        marker(run_dir=str(run), slug="form", mode=mode)
                        for span in reads:
                            cmd = filled(f"playwright-cli -s=qa {span}", str(run))
                            cmd = cmd.replace("<expression>", "document.title").replace("<ref or locator>", "e5")
                            cmd = cmd.replace("<ref>", "e5")
                            self.assertNotIn("<", cmd, cmd)
                            self.assertEqual(ev(cmd, ex), (None, True), (mode, cmd))

                with self.subTest("server-boundary probes: reads only, approved"):
                    marker()
                    cmds = [filled(c, str(run)) for c in blocks(section("Server-boundary probes"))]
                    self.assertTrue(cmds)
                    self.assertFalse([c for c in cmds if re.match(r"qa-mem api-probe (POST|PUT|PATCH|DELETE) ", c)])
                    for cmd in cmds:
                        self.assertEqual(ev(cmd, ex), (None, True), cmd)

                with self.subTest("browser conditions, tabs, typing and settling: the explorer's with no run"):
                    no_marker()
                    conditions = section("Browser conditions")
                    fixtures = ROOT / "references/upload-fixtures"
                    names = re.findall(r"upload '<refs>/upload-fixtures/([\w.-]+)'", conditions)
                    self.assertEqual(sorted(names), sorted(p.name for p in fixtures.iterdir()))  # the three, no others
                    titles = (
                        "Browser conditions",
                        "Second tab or popup",
                        "Type key by key",
                        "Keyboard-only accessibility",
                        "Settled, not just loaded",
                    )
                    for title in titles:
                        for cmd in blocks(section(title)):
                            cmd = filled(cmd, str(run))
                            self.assertNotIn("<", cmd.split("--raw eval")[0], cmd)  # every placeholder has a stand-in
                            self.assertIsNone(bash_denial(g, cmd, str(proj), explorer=True), cmd[:120])

                with self.subTest("every eval recipe of the tips is held in no role"):
                    # found in review: the read-only map (its /delete|remove|…/i exclusion) was held as a Delete click
                    cmds = []
                    for rel in ("references/playwright-cli-tips.md", "references/ticket-tips.md"):
                        parts = text(rel).split("```")
                        for block in parts[1::2]:
                            cmds += re.split(r"\n(?=playwright-cli |qa-mem )", block.split("\n", 1)[1].strip())
                        for prose in parts[0::2]:
                            for span in re.findall(r"`((?:playwright-cli |--raw eval |eval )[^`\n]*)`", prose):
                                cmds.append(
                                    span if span.startswith("playwright-cli") else f"playwright-cli -s=qa {span}"
                                )
                    cmds = [
                        c for c in dict.fromkeys(cmds) if c.startswith("playwright-cli") and re.search(r"\beval\b", c)
                    ]
                    self.assertGreaterEqual(len(cmds), 5)
                    for role, mode in ((None, None), (ex, "ticket"), (ex, "explore")):
                        marker(mode=mode)
                        for cmd in cmds:
                            data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj)}
                            reason, approve, _, ask = g.verdict({**data, **({"agent_type": role} if role else {})})
                            self.assertIsNone(ask, (mode, cmd))
                            if not re.search(r"<[A-Za-z][^<>\n]*>", cmd):
                                self.assertEqual((reason, approve), (None, True), (mode, cmd))

    def test_the_trace_skill_reads_and_saves_with_calls_that_run_at_once(self):
        """qa-plan's qa-mem calls (prep; --trace's trace-context, trace-out and trace-save): each runs at once in the
        main session (no permission prompt for a read-only trace) and takes only options its command has."""
        import shlex

        calls = re.findall(r"`(qa-mem (?:trace-(?:context|out|save)|prep) [^`]+)`", text("skills/qa-plan/SKILL.md"))
        self.assertEqual({c.split()[1] for c in calls}, {"trace-context", "trace-out", "trace-save", "prep"})
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            proj.mkdir()
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                for call in calls:
                    cmd = re.sub(r"<[^<>]*>", "speed zones", call.replace("${CLAUDE_PROJECT_DIR}", str(proj)))
                    data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj), "agent_type": ""}
                    self.assertEqual(g.evaluate(data), (None, True), cmd)
                    words = shlex.split(cmd)
                    self.assertEqual(words[2], str(proj), cmd)  # the project, quoted: it may hold a space
                    known = set(re.findall(r"--[a-z][a-z-]*[a-z]", usage.COMMANDS[words[1]]))
                    self.assertLessEqual({w for w in words if w.startswith("--")}, known, cmd)

    def test_the_trace_reference_gives_the_reports_sections_and_its_evidence_labels(self):
        ref, skill = text("references/feature-trace.md"), text("skills/qa-plan/SKILL.md")
        sections = (
            "1. Plain-English Overview",
            "2. Affected Pages, Routes, and Components",
            "3. How to Access and Use It",
            "4. Rules, Behavior, and Edge Cases",
            "5. What Else It Affects",
            "6. Test Cases (When Applicable)",
            "7. Discrepancies, Gaps, and Open Questions",
            "8. Technical Reference (--technical)",
        )
        self.assertEqual(tuple(re.findall(r"^## (\d\. .+)$", ref, re.M)), sections)
        for label in ("Intended", "Source-verified", "Runtime-verified"):
            self.assertIn(f"**{label}**", ref, label)
        self.assertEqual(len(re.findall(r"^### Layer \d", ref, re.M)), 6)  # frontend to tests: read behind the scenes
        # the guide's tables: where each component sits and how to reveal it, and the test cases
        self.assertIn("| Page | Route / URL | Role in This Feature |", ref)
        self.assertIn("| Page & Route | Component / UI Element | Where on the Page | How to View / Reveal It |", ref)
        self.assertIn("| ID | Page / Area | Scenario | Steps | Expected Result | Priority |", ref)
        self.assertIn("| AC | Requirement (Intended) | Current App Behavior (Source-verified) | Status |", ref)
        self.assertIn("| Layer | File:Line | Symbol / Endpoint | What It Does |", ref)
        self.assertIn("Not applicable: <reason>", ref)  # an informational question gets no padded test cases
        # sections 1 to 7 are plain English; code details only in section 8, only with --technical
        rules = ref[ref.index("## Plain-English output rules") :]
        for left_out in ("file names", "line numbers", "code snippets", "API paths", "table", "environment variable"):
            self.assertIn(left_out, rules, left_out)
        self.assertIn("only when the user passed `--technical`", ref)
        self.assertIn("--technical", skill)
        self.assertIn("--technical", text("docs/GUIDE.md"))
        self.assertIn("feature-trace.md", skill)
        self.assertIn("qa-out/traces/", skill)
        trace = ref[ref.index("## Transitive dependency and impact tracing") :]
        for said in (
            "upstream",
            "downstream",
            "Visited set",
            "circular",
            "memory_verified",
            "inaccessible_areas",
            "out_of_scope_findings",
            "Scope Relevance Filter",
            "source_analysis.ruled_out",
        ):
            self.assertIn(said, trace, said)
        # memory's affected locations are where to look, never an entry until re-read in the source (ADR 0014)
        suggested = next(line for line in trace.splitlines() if "`source.suggested_locations`" in line)
        for said in ("`freshness`", "`changed_files`", "`changed`", "`stale`", "re-confirm", "never fills an entry"):
            self.assertIn(said, suggested, said)
        self.assertIn("`suggested_locations`", text("references/ticket-stages.md"))
        tier4 = re.search(r"(?m)^  4\. .+$", trace).group(0)  # a Tier 4 finder route is recorded, never dropped
        self.assertIn("`source_analysis.ruled_out`", tier4)
        self.assertNotIn("omit", tier4)
        planning = text("references/planning.md")
        impact = planning.split("## Impact map", 1)[1]
        for field in (
            "covering_cases",
            "exclusion_reason",
            "dependency_kind",
            "impact_ids",
            "category",
            "prerequisites",
            "rationale",
            "out_of_scope_findings",
            "component",
            "expected",
            "context",
            "source_analysis.ruled_out",
        ):
            self.assertIn(f"`{field}`", impact, field)
        fields = impact.split("Fields: ", 1)[1].split("\n", 1)[0]  # an entry's files: its chain, kept in memory
        self.assertIn("`files`", fields)
        self.assertIn("`chain`", fields)
        self.assertIn("affected location", impact)  # one entry each (GLOSSARY.md)
        self.assertIn("the route of the page that triggers", impact)  # an export or an email
        cases_doc = planning.split("## Cases", 1)[1].split("\n## ", 1)[0]
        for tech in (
            "positive",
            "negative",
            "BVA",
            "EP",
            "randomized",
            "fuzz",
            "edge-case",
            "state-transition",
            "decision-table",
            "integration",
            "targeted-regression",
            "exploratory",
        ):
            self.assertIn(f"`{tech}`", cases_doc, tech)
        for bucket in ("isolation", "persistence"):  # the category list names them where cases are designed too
            self.assertIn(f"`{bucket}`", cases_doc, bucket)
        explorer = text("agents/qa-explorer.md")
        self.assertIn("Impact focus", explorer)
        self.assertIn("`Prerequisites:`", explorer)
        self.assertIn("`Why:`", explorer)

    def test_the_explorer_carries_its_safety_rules(self):
        """The few lines that keep a run from changing or exposing what it must not: a later trim of the explorer's
        prompt must not drop them unnoticed. Everything else in the prompt may be reworded freely."""

        explorer = text("agents/qa-explorer.md")
        brief_input = explorer.split("## Input", 1)[1].split("\n## ", 1)[0]
        labels = ("`MAY CHANGE:`", "`APPROVED SCOPE:`", "`DECLINED APPROVALS:`", "`TEST DATA:`", "`RULES:`")
        for label in labels:  # the brief's labels the explorer must read
            self.assertIn(label, brief_input, label)
        src = text("lib/qa_sdet/brief.py") + text("lib/qa_sdet/brief_format.py")  # the brief writes them
        for head in (
            '"MAY CHANGE',
            '"APPROVED SCOPE (',
            '"DECLINED APPROVALS (',
            '"TEST DATA (',
            "a hard ban outranks",
        ):
            self.assertIn(head, src, head)
        lines = explorer.splitlines()
        shared = next(x for x in lines if x.startswith("- QA data is shared"))
        for word in ("`MAY CHANGE:`", "`needs_setup`", "BLOCKED"):  # only approved changes; a missing setup blocks
            self.assertIn(word, shared, word)
        self.assertTrue(any(x.startswith("- `TEST DATA:`") for x in lines))  # only the records the plan names
        self.assertIn("Before the first change", next(x for x in lines if x.startswith("- The caller's `RULES:`")))
        step9 = re.search(r"^9\. \*\*Finish.*", explorer, re.M).group(0)
        self.assertLess(step9.index("delete each record you created"), step9.index("qa-mem finish"))  # undo, then close
        self.assertIn("never for login, session, token or profile calls", explorer)  # no secret-bearing body read
        self.assertIn("Never open a state that deletes, removes or signs out", explorer)
        self.assertIn("never `fill`", explorer)  # text is typed key by key
        self.assertIn("qa-mem probe keyboard", explorer)  # keyboard-a11y with real Tab presses
        self.assertIn("force: true", explorer)  # never past the checks a person's click meets
        self.assertIn("pressSequentially", text("references/bug-draft.md"))  # a repro types as the run did
        self.assertIn("qa-mem probe keyboard", text("references/heuristics.md"))
        plan = json.loads(re.search(r"```json\n(.*?)```", text("references/planning.md"), re.S).group(1))
        approved = approvals.read(plan)  # the example is a block the tool reads, its change a MAY CHANGE line
        self.assertEqual((approved.reviewed, approved.malformed), (True, []))
        self.assertEqual(approvals.for_cases(plan, None).may_change, [approvals.line(approved.items[0])])
        self.assertFalse(approvals.may_change_unreadable(plan))
        self.assertEqual(plan_lint.approval_warnings(plan), [])
        for skill in ("qa-verify", "qa-run", "qa-explore"):  # they ask the user at every run, or take the flag
            self.assertIn("--may-change", text(f"skills/{skill}/SKILL.md").split("---\n")[1], skill)

    def test_duplicate_detection_docs_and_commands_match_code_and_guard(self):
        """references/jira.md holds the consolidated 4-way duplicate rubric; qa-bug reads it; every documented
        dup-check and bug-context command uses real options and is allowed in the main session (denied to explorer)."""
        import shlex

        from qa_sdet import jira_dups

        jira_doc = text("references/jira.md")
        qa_bug = text("skills/qa-bug/SKILL.md")
        self.assertIn("references/jira.md", qa_bug)
        for verdict in jira_dups.ASSESSMENT_VERDICTS:
            self.assertIn(verdict, jira_doc, verdict)
        for doc_rel in ("references/jira.md", "references/jira-bug-ticket.md", "references/ticket-stages.md"):
            self.assertIn("duplicate", text(doc_rel).lower(), doc_rel)

        # Every dup-check and bug-context example in skills/references uses valid options and passes guard
        check_docs = (
            "references/jira.md",
            "references/ticket-stages.md",
            "references/run-setup.md",
            "skills/qa-bug/SKILL.md",
            "skills/qa-run/SKILL.md",
            "skills/qa-verify/SKILL.md",
        )
        with tempfile.TemporaryDirectory() as d:
            g, env = load_guard(os.path.realpath(d))
            proj = Path(os.path.realpath(d)) / "my project"
            run = proj / "qa-out/tickets/PROJ-1-speed"
            run_folder.data(run).mkdir(parents=True)
            ev = lambda cmd, role="": g.evaluate(
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(proj), "agent_type": role}
            )
            found = 0
            with mock.patch.dict(os.environ, env):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                for rel in check_docs:
                    for span in re.findall(r"`(qa-mem (?:dup-check|bug-context)[^`\n]*)`", text(rel)):
                        found += 1
                        cmd = (
                            span.replace("${CLAUDE_PROJECT_DIR}", str(proj))
                            .replace("<project>", str(proj))
                            .replace("<run-folder>", str(run))
                            .replace("<run-folder>", str(run))
                            .replace("<run-folder>", str(run))
                            .replace("BUG-<n>", "BUG-1")
                            .replace("BUG-n", "BUG-1")
                        )
                        # Drop optional [...] markers while keeping the option inside for option-name checks
                        plain = re.sub(r"\[([^\]]+)\]", r"\1", cmd)
                        plain = re.sub(r"<[^<>]+>", "PROJ-1", plain)
                        words = shlex.split(plain)
                        cmd_name = words[1]
                        known = set(re.findall(r"--[a-z][a-z-]*[a-z]", usage.COMMANDS[cmd_name]))
                        used = {w.split("=")[0] for w in words[2:] if w.startswith("--")}
                        self.assertLessEqual(used, known, f"{rel}: {span}")
                        self.assertEqual(ev(plain), (None, True), f"{rel}: {plain}")
                        self.assertIsNotNone(
                            ev(plain, "qa-sdet:qa-explorer")[0], f"{rel}: explorer must be denied: {plain}"
                        )
            self.assertGreaterEqual(found, 5)

    def test_every_qa_mem_command_the_docs_name_exists(self):
        """A removed command (crawl, impact, explore-next, …) left in a doc sends an agent to a usage error."""
        for f in ALL:
            for span in re.findall(r"`([^`\n]+)`", f.read_text()):
                for name in re.findall(r"\bqa-mem ([a-z][\w-]*)", span):
                    self.assertIn(name, usage.COMMANDS, f"{f.name}: `{span}`")


if __name__ == "__main__":
    unittest.main()


class PlanLintPointsAtDocs(unittest.TestCase):
    """The plan lint's quality warnings send the planner to planning.md: what they name must be there."""

    def test_the_defect_fix_rule_risks_and_evidence_labels_are_documented(self):
        from qa_sdet import plan_lint

        planning = (ROOT / "references/planning.md").read_text()
        self.assertIn("**Defect fix**", planning)
        self.assertIn("`defect_analysis`", planning)
        self.assertIn("`risk_ids`", planning)
        for label in plan_lint.EVIDENCE:
            self.assertIn(f"`{label}`", planning)
        self.assertIn("**Defect fix**:", (ROOT / "GLOSSARY.md").read_text())
