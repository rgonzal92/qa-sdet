"""The guard's kept rules, one class per rule (docs/GUIDE.md, Safety): each with calls it denies (or asks about) and
calls it lets through. The cases are plain ones on purpose: they pin what the guard protects, not how it reads odd
shell forms (test_guard.KnownLimits lists what it no longer reads)."""

import json

from guard_support import (
    ACLI_W,
    CFG,
    CK,
    DB,
    EVIL,
    EX,
    HOME,
    MAIN,
    MAPPER,
    PROJ,
    ROOT,
    RUN,
    Case,
    D,
    Q,
    g,
    home,
    marker,
    project,
    restore_env,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox

FIXTURE = ROOT / "references/upload-fixtures/qa-sdet-empty.txt"


def said(cmd, cwd=RUN, explorer=False, agent=None):
    """What the hook says about a Bash call: 'deny', 'ask', 'allow' or None (Claude Code decides)."""
    agent = agent if agent is not None else EX if explorer else ""
    data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), "agent_type": agent}
    reason, approve, _, ask = g.verdict(data)
    return "deny" if reason else "ask" if ask else "allow" if approve else None


def tool_said(name, agent="", cwd=PROJ, **tin):
    reason, approve, _, ask = g.verdict({"tool_name": name, "tool_input": tin, "cwd": str(cwd), "agent_type": agent})
    return "deny" if reason else "ask" if ask else "allow" if approve else None


class Rules(Case):
    """A project with a live run marker that names its run folder and slug, as dispatch writes it."""

    def setUp(self):
        self.cwd = project()
        self.run = self.cwd / "qa-out/r"
        for sub in ("evidence", "bugs", "scratch", ".data"):
            (self.run / sub).mkdir(parents=True, exist_ok=True)
        self.mk = marker(self.cwd, run_dir=str(self.run), slug="form")

    def expect(self, cmds, want, explorer=False, cwd=None):
        """Each call gets `want` ('deny', 'ask', 'allow', None), or with want 'pass' anything but a denial."""
        for cmd in cmds:
            with self.subTest(cmd=cmd, explorer=explorer):
                got = said(cmd, cwd or self.cwd, explorer)
                if want == "pass":
                    self.assertNotEqual(got, "deny", cmd)
                else:
                    self.assertEqual(got, want, cmd)


class R1AcliReadsOnly(Rules):
    def test_acli_reads_pass_and_writes_are_denied(self):
        self.expect(
            [
                ACLI_W,
                "acli jira workitem transition --key X-1 --status Done",
                "acli jira workitem comment create --key X-1 --body hi",
                "acli --profile p jira workitem view X-1",  # a flag before the command words hides them
                "acli jira workitem $V X-1",  # command words from a variable: the plain-words rule
            ],
            "deny",
        )
        self.expect(
            [
                "acli jira workitem view X-1",
                "acli jira workitem search --jql 'project = X'",
                "acli jira workitem comment list --key X-1",
                "acli jira auth status",
                "acli --version",
            ],
            "allow",
        )
        self.expect(["acli jira workitem view X-1 --web"], None)  # opens a browser: left to Claude Code


class R1JiraMcp(Rules):
    def test_jira_mcp_writes_are_denied_and_reads_pass(self):
        run = self.cwd
        for name in ("mcp__atlassian__createJiraIssue", "mcp__corp__jira_update_issue", "mcp__atlassian__addComment"):
            self.assertEqual(tool_said(name, cwd=run, summary="x"), "deny", name)
        for name in ("mcp__atlassian__getJiraIssue", "mcp__atlassian__searchJiraIssuesUsingJql", "mcp__github__x"):
            self.assertIsNone(tool_said(name, cwd=run), name)


class R2Browser(Rules):
    def test_navigation_stays_on_allowed_hosts_and_the_qa_browser(self):
        self.expect(
            [
                EVIL,
                "playwright-cli -s=qa open https://evil.com",
                "playwright-cli -s=qa tab-new https://evil.com",
                "playwright-cli -s=qa --config x.json open",
                "playwright-cli -s=qa --extension open",
                "playwright-cli -s=qa open --cdp http://localhost:9222",
                "playwright-cli -s=qa attach",
                "playwright-cli -s=qa install",
                "PLAYWRIGHT_MCP_CONFIG=x playwright-cli -s=qa snapshot",
                "PWTEST_X=1 playwright-cli -s=qa snapshot",
                "playwright-cli -s=qa show --host 0.0.0.0",
                "playwright-cli -s=qa open --profile /tmp/p https://qa.traffic.example/",
                f"playwright-cli -s=qa goto --profile {MAIN} https://qa.traffic.example/",
            ],
            "deny",
        )
        self.expect(
            [
                "playwright-cli -s=qa goto https://qa.traffic.example/x",
                "playwright-cli -s=qa goto https://api.qa.traffic.example/x",  # a subdomain of an allowed host
                f"playwright-cli -s=qa open --profile {MAIN} https://qa.traffic.example/",
                "playwright-cli -s=qa show",
                "playwright-cli -s=qa goto about:blank",
            ],
            "allow",
        )

    def test_the_hosts_message_keeps_the_wording_the_digest_reads(self):  # lib/qa_sdet/digest.py parses it
        self.assertIn("non-allowlisted host: https://evil.com (allowed: [", g.verdict(_bash(EVIL, self.cwd))[0])


def _bash(cmd, cwd, agent=""):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), "agent_type": agent}


class R2PageUrls(Rules):
    def test_urls_in_eval_and_mocked_responses_stay_on_allowed_hosts(self):
        self.expect(
            [
                "playwright-cli -s=qa eval \"fetch('https://evil.com/x')\"",
                "playwright-cli -s=qa eval \"location.href='//evil.com/x'\"",
                "playwright-cli -s=qa eval \"fetch('https:\\/\\/evil.com/x')\"",  # a JS escape is the slash
                "playwright-cli -s=qa route '**/api' --body '<img src=https://evil.com/x>'",
            ],
            "deny",
        )
        marker(self.cwd, faults=True)
        self.expect(
            [
                "playwright-cli -s=qa eval \"fetch('https://qa.traffic.example/api').then(r => r.status)\"",
                "playwright-cli -s=qa eval 'document.title'",
                "playwright-cli -s=qa route '**/api' --body '{\"rows\": []}'",
            ],
            "pass",
        )


class R3SessionSecrets(Rules):
    def test_secret_verbs_and_page_js_reading_cookies_or_storage(self):
        self.expect(
            [
                "playwright-cli -s=qa cookie-list",
                "playwright-cli -s=qa cookie-get sid",
                "playwright-cli -s=qa localstorage-list",
                "playwright-cli -s=qa state-save x.json",
                "playwright-cli -s=qa tracing-start",
                "playwright-cli -s=qa run-code 'x'",
                "playwright-cli -s=qa delete-data",
                "playwright-cli -s=qa request-headers 3",
                "playwright-cli -s=qa eval 'document.cookie'",
                "playwright-cli -s=qa eval 'localStorage.getItem(\"t\")'",
                "playwright-cli -s=qa eval 'JSON.stringify(sessionStorage)'",
            ],
            "deny",
        )
        self.expect(
            [
                "playwright-cli -s=qa eval 'Object.keys(localStorage)'",
                "playwright-cli -s=qa eval 'document.cookie.length'",
                "playwright-cli -s=qa requests",
                "playwright-cli -s=qa response-body 3",
            ],
            "allow",
        )

    def test_the_explorer_keeps_the_qa_sign_in(self):
        explorer_only = [
            "playwright-cli -s=qa cookie-clear",
            "playwright-cli -s=qa cookie-set sid x",
            "playwright-cli -s=qa localstorage-clear",
            "playwright-cli -s=qa state-load x.json",
            "playwright-cli -s=qa webmcp-call x",
            "playwright-cli -s=qa install-browser chrome",
            "playwright-cli -s=qa eval 'localStorage.clear()'",
        ]
        self.expect(explorer_only, "deny", explorer=True)
        self.expect(explorer_only, "pass")  # the user's own session may
        self.expect(['playwright-cli -s=qa eval \'localStorage.setItem("k", "v")\''], "allow", explorer=True)


class R3ProfilePaths(Rules):
    def test_no_command_names_or_runs_in_a_profile(self):
        self.expect(
            [
                f"cat {CK}",
                f"ls {MAIN}",
                f"echo x > {MAIN}/x",
                f"cp {CK} /tmp/c",
                f"cd {MAIN} && ls",
                "cat ~/.local/share/qa-sdet/profiles/main/Default/Cookies",
            ],
            "deny",
        )
        self.expect(["ls"], "deny", cwd=MAIN)
        self.expect(["cat README.md", 'grep -n "qa-sdet/profiles" README.md', f"echo {MAIN}"], "pass")

    def test_no_folder_walk_starts_at_or_above_a_profile_short_of_home(self):
        self.expect(
            [
                "grep -r x ~/.local",
                "rg x ~/.local",
                "tar czf /tmp/x.tgz ~/.local/share",
                "cp -r ~/.local/share/qa-sdet /tmp/x",
                "ls -R ~/.local",
                f"grep -rn x {D}",
            ],
            "deny",
        )
        self.expect(["grep -rn x src", "ls ~/.local", "grep -rn x ~", "tar czf /tmp/x.tgz src"], "pass")


class R3Uploads(Rules):
    def test_no_upload_sends_a_secret_a_glob_or_a_folder_above_one(self):
        (self.cwd / ".env").write_text("K=v")
        self.expect(
            [
                "playwright-cli -s=qa upload ~/.ssh/id_rsa",
                "playwright-cli -s=qa upload .env",
                f"playwright-cli -s=qa upload {CFG}",
                "playwright-cli -s=qa upload 'x/*'",
                "playwright-cli -s=qa upload ~",
            ],
            "deny",
        )
        self.expect(["playwright-cli -s=qa upload notes.txt"], "pass")
        self.expect([f"playwright-cli -s=qa upload '{FIXTURE}'"], "allow")


class R3FileTools(Rules):
    def test_the_file_tools_keep_the_profile_closed_and_the_data_folder_unwritten(self):
        self.assertEqual(tool_said("Read", file_path=str(CK)), "deny")
        self.assertEqual(tool_said("Grep", pattern="x", path=str(D)), "deny")
        self.assertEqual(tool_said("Grep", pattern="x", path=str(HOME / ".local")), "deny")
        self.assertEqual(tool_said("Glob", pattern="*", path=str(MAIN)), "deny")
        self.assertEqual(tool_said("Write", file_path=str(DB), content=""), "deny")
        self.assertEqual(tool_said("Edit", file_path=str(D / "x.json"), old_string="a", new_string="b"), "deny")
        self.assertIsNone(tool_said("Read", file_path=str(ROOT / "README.md")))
        self.assertIsNone(tool_said("Read", file_path=str(DB)))  # reading the DB changes nothing
        self.assertIsNone(tool_said("Grep", pattern="x", path=str(PROJ)))


class R4ExplorerTools(Rules):
    def test_the_explorer_uses_only_its_tools(self):
        for name in ("mcp__github__create_issue", "Edit", "NotebookEdit", "WebFetch", "Agent"):
            self.assertEqual(tool_said(name, EX, self.cwd), "deny", name)
        for name, tin in (("Read", {"file_path": str(ROOT / "README.md")}), ("Grep", {"pattern": "x"})):
            self.assertIsNone(tool_said(name, EX, self.cwd, **tin), name)


class R4ExplorerWrites(Rules):
    def test_the_explorer_writes_only_its_run_files_in_the_markers_run(self):
        for path in ("/srv/app/x.ts", self.run / ".data/run-form.json", self.run / "REPORT.md", self.mk, CFG):
            self.assertEqual(tool_said("Write", EX, self.cwd, file_path=str(path), content="x"), "deny", path)
        other = self.cwd / "qa-out/other/evidence"  # another run of the project: not the marker's
        other.mkdir(parents=True)
        self.assertEqual(tool_said("Write", EX, self.cwd, file_path=str(other / "x.txt"), content="x"), "deny")
        for sub in ("evidence/x.txt", "bugs/BUG-1.md", "repro/x.spec.ts", "scratch/page.yml"):
            path = self.run / sub
            self.assertEqual(tool_said("Write", EX, self.cwd, file_path=str(path), content="x"), "allow", sub)


class R4ExplorerQaMem(Rules):
    def test_the_explorer_runs_none_of_the_coordinators_or_the_users_qa_mem_commands(self):
        self.expect(
            [
                "qa-mem forget x",
                "qa-mem answer 1 x",
                "qa-mem bug-status abcd FIXED",
                "qa-mem dispatch x",
                "qa-mem marker x",
                "qa-mem crawl x",
                "qa-mem discover x",
                "qa-mem report x",
                "qa-mem ingest x",
                "qa-mem prune x",
                "qa-mem setup-permissions --apply --settings x.json",
            ],
            "deny",
            explorer=True,
        )
        self.expect(["qa-mem card /x", "qa-mem search x", f"python3 {Q} card /x"], "allow", explorer=True)
        self.expect(["qa-mem report x", "qa-mem dispatch x"], "pass")  # the main session runs them

    def test_run_file_commands_write_only_the_markers_run_and_slug(self):
        run = str(self.run)
        self.expect(
            [
                f"qa-mem case {run} --slug other TC-1 PASS",
                "qa-mem case /tmp --slug form TC-1 PASS",
                f"qa-mem record {self.cwd}/qa-out/other --slug form '{{}}'",
                f"qa-mem finish {run}",
            ],
            "deny",
            explorer=True,
        )
        self.expect(
            [
                f"qa-mem case {run} --slug form TC-1 PASS --note x",
                f'qa-mem record {run} --slug form \'{{"summary": "s"}}\'',
                f"qa-mem finish {run} --slug form --close",
            ],
            "allow",
            explorer=True,
        )

    def test_an_image_command_writes_one_of_its_run_files(self):
        self.expect(["qa-mem evidence /tmp/x.png --selector body"], "deny", explorer=True)
        self.expect([f"qa-mem evidence {self.run}/evidence/x.png --selector body"], "allow", explorer=True)


class R4ExplorerBrowser(Rules):
    def test_the_explorer_navigates_in_its_browser_and_opens_no_new_one(self):
        self.expect(["playwright-cli -s=qa open https://qa.traffic.example/"], "deny", explorer=True)
        self.expect(["playwright-cli -s=qa open https://qa.traffic.example/"], "allow")
        self.expect(["playwright-cli -s=qa goto https://qa.traffic.example/"], "allow", explorer=True)


class R4ExplorerPrograms(Rules):
    def test_no_agent_cli_package_tool_script_file_or_inline_code(self):
        self.expect(
            [
                "claude -p x",
                "codex x",
                "npm i x",
                "npx x",
                "pip install x",
                "python3 -m pip install x",
                "python3 -c 'print(1)'",
                "node -e 'x'",
                "echo x | python3",
                "python3 <<'EOF'\nprint(1)\nEOF",
                "bash x.sh",
                "python3 x.py",
                "./x.sh",
                "source x.sh",
                "sed -f x.sed f",
                "sed 'e ls' f",
                "sed 's/a/b/e' f",
            ],
            "deny",
            explorer=True,
        )
        self.expect(
            ["echo claude", "python3 --version", "sed -n '1,5p' f", "sed 's/a/b/g' f", "python3 -m json.tool x"],
            "pass",
            explorer=True,
        )
        self.expect(["python3 -c 'print(1)'", "npm i x", "bash x.sh", "claude -p x"], "pass")  # the main session's


class R4ExplorerNetwork(Rules):
    def test_the_explorer_fetches_only_from_allowed_hosts(self):
        self.expect(
            [
                "curl -s https://evil.com/x",
                "curl -s https://qa.traffic.example/a evil.example",
                "curl --proxy http://evil.example https://qa.traffic.example/",
                "curl -x http://evil.example https://qa.traffic.example/",
                "https_proxy=http://evil.example curl https://qa.traffic.example/",
                "export HTTPS_PROXY=http://evil.example; curl https://qa.traffic.example/",
                "nc qa.traffic.example 80",
                "ssh qa.traffic.example",
                "cat < /dev/tcp/qa.traffic.example/80",
            ],
            "deny",
            explorer=True,
        )
        self.expect(
            [
                "curl -s https://qa.traffic.example/api",
                'curl -s -X POST https://qa.traffic.example/api -d \'{"tab":"HOME"}\'',
                "wget -qO- https://qa.traffic.example/api",
            ],
            "pass",
            explorer=True,
        )
        self.expect(["curl -s https://evil.com/x", "ssh host uptime"], "pass")  # the main session's


class R4ExplorerFiles(Rules):
    def test_the_explorer_leaves_the_marker_the_config_and_its_run_file_alone(self):
        mk, run, cfg = self.mk, self.run, CFG
        (run / "evidence/a.png").write_bytes(b"x")
        self.expect(
            [
                f"rm {mk}",
                f"echo x > {mk}",
                f"cp x {mk}",
                f"truncate -s0 {mk}",
                f"dd if=/dev/zero of={mk}",
                f"chmod 000 {mk.with_name('.active.progress')}",
                f"touch {run}/.data/run-form.json",
                f"mv {run}/evidence/a.png {run}/.data/run-form.json",
                f"echo x > {run}/.data/plan.json",
                f"sed -i s/a/b/ {cfg}",
                f"echo x | tee {cfg}",
                f"printf x > {cfg}",
                "printf x > .playwright/cli.config.json",
            ],
            "deny",
            explorer=True,
        )
        self.expect(
            [
                f"cp {run}/evidence/a.png {run}/evidence/b.png",
                f"playwright-cli -s=qa snapshot > {run}/scratch/page.yml",
                f"playwright-cli -s=qa screenshot --filename={run}/evidence/BUG-1.png",
                f"cat {mk}",
                f"cat {cfg}",
            ],
            "pass",
            explorer=True,
        )
        self.expect([f"sed -i s/a/b/ {cfg}", f"printf x > {cfg}"], "pass")  # the user's own config

    def test_the_explorer_makes_no_link(self):
        self.expect(
            [
                f"ln -s ~/.bashrc {self.run}/evidence/b.txt",
                f"ln -s x {self.mk}",
                f"ln {self.mk} {self.run}/scratch/m",
                f"cp -al {self.run}/evidence {self.run}/scratch/e",
                f"rsync -a --link-dest={home(self.cwd)} /tmp/src/ {self.run}/scratch/",
            ],
            "deny",
            explorer=True,
        )
        self.expect(["ln -s a b"], "pass")


class R5DataFolder(Rules):
    def test_nobody_writes_or_removes_the_data_folder(self):
        self.expect(
            [
                f"rm -rf {D}",
                f"rm {DB}",
                f"mv {DB} /tmp/x",
                f"cp x {DB}",
                f"echo x > {DB}",
                f"echo x | tee {DB}",
                f"truncate -s0 {DB}",
                f"dd if=/dev/zero of={DB}",
                f"find {D} -delete",
                f"sqlite3 {DB} 'drop table x'",
                "rm -rf ~/.local/share/qa-sdet",
                "rm -rf ~/.local/share",
            ],
            "deny",
        )
        self.expect(
            [f"sqlite3 -readonly {DB} .tables", f"cp {DB} /tmp/backup.db", f"ls {D}", "rm -rf node_modules"], "pass"
        )

    def test_the_project_homes_beside_it_are_not_it(self):
        (home(self.cwd) / "x.txt").write_text("x")
        self.expect([f"rm {home(self.cwd)}/x.txt"], "pass")


class R6Marker(Rules):
    def test_fault_injection_needs_faults_in_the_marker(self):
        faults = ["playwright-cli -s=qa route '**/api'", "playwright-cli -s=qa network-state-set offline"]
        self.expect(faults, "deny")
        marker(self.cwd, faults=True)
        self.expect(faults, "allow")

    def test_page_js_sends_no_write(self):
        writes = [
            "playwright-cli -s=qa eval \"fetch('/api', {method: 'POST'})\"",
            'playwright-cli -s=qa eval "new XMLHttpRequest()"',
            "playwright-cli -s=qa eval \"navigator.sendBeacon('/x')\"",
        ]
        self.expect(writes, "deny")
        marker(self.cwd, api_writes=True)
        self.expect(writes, "deny")  # api_writes is qa-mem api-probe's, never page JS
        self.expect(["playwright-cli -s=qa eval \"fetch('/api').then(r => r.status)\""], "allow")


class R7Mapper(Rules):
    def test_the_mapper_reads_source_and_writes_only_its_code_map(self):
        src = self.cwd / "src"
        src.mkdir()
        (src / "a.ts").write_text("x")
        (self.cwd / ".env").write_text("K=v")
        init = home(self.cwd) / "init"
        for name, tin in (
            ("Bash", {"command": "ls"}),
            ("Write", {"file_path": str(src / "a.ts"), "content": "x"}),
            ("Write", {"file_path": str(init / "notes.json"), "content": "x"}),
            ("Read", {"file_path": str(self.cwd / ".env")}),
            ("Read", {"file_path": str(HOME / ".ssh/id_rsa")}),
            ("Read", {"file_path": str(DB)}),
            ("Grep", {"pattern": "x", "path": str(HOME / ".config")}),
            ("Glob", {"pattern": "{.env,x}", "path": str(self.cwd)}),
            ("Grep", {"pattern": "x", "path": str(self.cwd), "glob": "{.env,x}"}),
        ):
            self.assertEqual(tool_said(name, MAPPER, self.cwd, **tin), "deny", (name, tin))
        self.assertIsNone(tool_said("Read", MAPPER, self.cwd, file_path=str(src / "a.ts")))
        self.assertIsNone(tool_said("Grep", MAPPER, self.cwd, pattern="x", path=str(src)))
        write = {"file_path": str(init / "code-map-frontend.json"), "content": "{}"}
        self.assertEqual(tool_said("Write", MAPPER, self.cwd, **write), "allow")


class Reviewer(Rules):
    def test_the_reviewer_reads_only_run_folders_and_the_references(self):
        (self.run / "bugs/BUG-1.md").write_text("x")
        rev = "qa-sdet:qa-reviewer"
        for name, tin in (
            ("Bash", {"command": "ls"}),
            ("Read", {"file_path": str(ROOT / "README.md")}),
            ("Read", {"file_path": str(CFG)}),
            ("Write", {"file_path": str(self.run / "bugs/BUG-2.md"), "content": "x"}),
        ):
            self.assertEqual(tool_said(name, rev, self.cwd, **tin), "deny", name)
        for path in (self.run / "bugs/BUG-1.md", ROOT / "references/bug-draft.md"):
            self.assertIsNone(tool_said("Read", rev, self.cwd, file_path=str(path)), path)


class R8Approvals(Rules):
    def test_checked_calls_are_approved(self):
        run = self.run
        self.expect(
            [
                "playwright-cli -s=qa snapshot",
                "playwright-cli -s=qa click e5 | tail -3",
                "playwright-cli -s=qa snapshot | grep -n Save",
                "playwright-cli -s=qa click e1 && sleep 1 && playwright-cli -s=qa find 'Delete item'",
                "qa-mem keys",
                f"python3 {Q} card /x",
                "acli jira workitem view X-1",
                "sleep 30",
                f"playwright-cli -s=qa console > {run}/scratch/c.txt",
                f"head -20 {run}/evidence/x.txt",
            ],
            "allow",
        )
        self.expect(
            [
                "git status",
                "X=1; playwright-cli -s=qa snapshot",
                "playwright-cli -s=qa click e1 &",
                "(playwright-cli -s=qa close)",
                "playwright-cli -s=qa snapshot | grep $(cat p)",
                "sleep 31",
                "playwright-cli -s=qa console > /tmp/c.txt",
                "cd /tmp && playwright-cli -s=qa snapshot",
                "bash -c 'qa-mem card /x'",
                "timeout 5 playwright-cli -s=qa click e1",
            ],
            None,
        )

    def test_the_explorers_read_only_filters_and_cd_into_its_run_are_approved(self):
        run = self.run
        self.expect(
            [
                "playwright-cli -s=qa snapshot | grep x || true",
                "playwright-cli -s=qa snapshot | grep x || :",
                "playwright-cli -s=qa --raw eval 'JSON.stringify(1)' | jq -r .",
                "playwright-cli -s=qa snapshot | sed -n '1,40p' | cut -c1-200 | sort | uniq -c | wc -l",
                "playwright-cli -s=qa fill e5 '$5'",  # single-quoted: the shell's text, no parameter
                f"cd {run} && playwright-cli -s=qa snapshot",
                f"ls {run}/scratch",
                "date -u +%Y%m%d; echo ---",
            ],
            "allow",
            explorer=True,
        )
        self.expect(
            [
                "playwright-cli -s=qa snapshot | jq -f x",
                "playwright-cli -s=qa snapshot || true x",
                "cd /tmp && playwright-cli -s=qa find Save",
            ],
            None,
            explorer=True,
        )

    def test_the_explorers_and_the_mappers_checked_writes_are_approved(self):
        self.assertEqual(
            tool_said("Write", EX, self.cwd, file_path=str(self.run / "bugs/BUG-1.md"), content="x"), "allow"
        )
        self.assertIsNone(tool_said("Write", "", self.cwd, file_path=str(self.run / "bugs/BUG-1.md"), content="x"))


class BraceLists(Rules):
    def test_the_explorer_writes_none_and_the_main_session_is_asked_when_one_names_a_guarded_area(self):
        self.expect(["ls {a,b}", "playwright-cli -s=qa snapshot > x{1,2}"], "deny", explorer=True)
        self.expect(["playwright-cli -s=qa {cookie-list,x}", f"cat {D}/{{profiles,x}}/main/Default/Cookies"], "ask")
        self.expect(["cat src/{a,b}.ts", "echo {1..3}"], None)


class QaMemAsks(Rules):
    def test_removals_and_settings_changes_ask_the_user(self):
        self.expect(
            [
                "qa-mem forget findings",
                "qa-mem forget page /x --force",
                "qa-mem codemap-forget",
                "qa-mem setup-permissions --apply",
            ],
            "ask",
        )
        self.expect(["qa-mem setup-permissions", "qa-mem forget page /x"], "pass")


class DeleteHold(Rules):
    def snapshot(self, line):
        snaps = self.cwd / ".playwright-cli"
        snaps.mkdir(exist_ok=True)
        (snaps / "page-1.yml").write_text(line + "\n")

    def test_a_press_on_delete_or_remove_asks_the_user(self):
        self.snapshot('- button "Delete row" [ref=e7]')
        self.expect(
            [
                "playwright-cli -s=qa click \"getByRole('button', { name: 'Delete' })\"",
                "playwright-cli -s=qa click '#btn_remove'",
                "playwright-cli -s=qa dblclick deleteButton",
                "playwright-cli -s=qa click e7",
                "playwright-cli -s=qa drag e1 '#delete-zone'",
                "playwright-cli -s=qa click \"getByRole('button', { name: '\\u0044elete' })\"",
                "playwright-cli -s=qa eval \"document.querySelector('#deleteButton').click()\"",
                "playwright-cli -s=qa mousedown",
            ],
            "ask",
        )
        self.expect(
            [
                "playwright-cli -s=qa click e3",
                "playwright-cli -s=qa click '#save'",
                "playwright-cli -s=qa find 'Delete item'",
                "playwright-cli -s=qa eval \"document.querySelectorAll('.remove').length\"",
                "playwright-cli -s=qa mousemove 1 2",
            ],
            "allow",
        )

    def test_a_target_the_shell_builds_asks_the_user(self):  # was denied: the user decided it is asked (2026-12-01)
        (self.cwd / "e15").write_text("x")  # a file the glob below makes the target
        built = [
            'playwright-cli -s=qa click "#del$X"',
            "playwright-cli -s=qa click e1?",
            "playwright-cli -s=qa eval \"document.querySelector('#x$Y').click()\"",
            'playwright-cli -s=qa eval "$JS"',  # eval text wholly a variable: was denied, now asked as any built target
        ]
        self.expect(built, "ask")
        self.expect(built, "ask", explorer=True)
        marker(self.cwd, run_dir=str(self.run), slug="form", mode="locators")
        self.expect(built[:1], "deny", explorer=True)  # a locators run presses no control it can't name

    def test_a_run_cases_step_on_delete_asks_and_a_locators_run_never_presses_it(self):
        steps = json.dumps({"TC-1": [["click", "getByRole('button', { name: 'Delete' })"]]})
        cmd = f"qa-mem run-cases {self.run} --slug form --steps '{steps}'"
        self.expect([cmd], "ask", explorer=True)
        ok = json.dumps({"TC-1": [["click", "e3"], ["goto", "https://qa.traffic.example/x"]]})
        self.expect([f"qa-mem run-cases {self.run} --slug form --steps '{ok}'"], "allow", explorer=True)
        bad = json.dumps({"TC-1": [["goto", "https://evil.com/"]]})
        self.expect([f"qa-mem run-cases {self.run} --slug form --steps '{bad}'"], "deny", explorer=True)
        marker(self.cwd, run_dir=str(self.run), slug="form", mode="locators")
        self.expect(["playwright-cli -s=qa click '#delete'"], "deny", explorer=True)


class PlainWords(Rules):
    """A playwright-cli, acli or qa-mem verb or option built from $, a backquote or a glob is denied: an allow rule such
    as `Bash(playwright-cli -s=qa *)` would run it unprompted."""

    def test_a_verb_the_shell_builds_is_denied(self):
        self.expect(
            [
                "playwright-cli -s=qa $V",
                'playwright-cli -s=qa "$(echo cookie-list)"',
                "playwright-cli -s=qa `echo cookie-list`",
                "playwright-cli -s=qa --raw $V",
                "playwright-cli -s=qa cookie-l*",
                "qa-mem $V",
                "acli jira $V view X-1",
            ],
            "deny",
        )
        self.expect(["playwright-cli -s=qa fill e5 '$5'", "playwright-cli -s=qa find 'Sa*'"], "allow", explorer=True)


class FailClosed(Rules):
    def test_a_call_too_long_to_check_is_denied(self):
        self.expect(["echo " + "a" * 100_001], "deny")

    def test_a_crash_on_qa_work_denies_and_is_logged(self):
        from unittest import mock

        from guard_support import call

        data = _bash("ls", self.cwd)
        with mock.patch.object(g, "verdict", side_effect=RuntimeError("x")):
            self.assertEqual(call(data), "deny")
            self.assertIsNone(call(_bash("ls", project())))  # outside QA work the guard never runs
        log = (home(self.cwd) / "plugin-log.jsonl").read_text()
        self.assertIn('"hook_error"', log)


if __name__ == "__main__":
    import unittest

    unittest.main()
