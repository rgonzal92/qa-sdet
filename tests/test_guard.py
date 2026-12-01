"""hooks/guard.py, the PreToolUse guard (or the file named in env GUARD): the hook plumbing, lib's copies of its rules,
its import boundaries and its known limits. The rules themselves are in test_guard_*.py; guard_support.py holds the
sandbox they share (HOME, the config and the data folder in temp folders)."""

import ast
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from guard_support import (
    ACLI_W,
    CFG,
    CK,
    DB,
    EX,
    GUARD,
    HOME,
    MAIN,
    MAPPER,
    MK,
    PROJ,
    RH,
    ROOT,
    RUN,
    TMP,
    Case,
    D,
    Q,
    bash,
    call,
    decision,
    g,
    gl,
    gp,
    home,
    hook,
    marker,
    project,
    restore_env,
    tool,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox


DEV_ALLOW = [
    "git status && npm test",
    "cat README.md | grep acli",
    "echo 'acli create' > notes.txt",
    "make -j4 2>&1 | tee build.log",
    "npm run build",
    "docker ps -a",
    "sed -i 's/a/b/' f.txt",
    "rm -rf node_modules dist",
    "find . -name '*.pyc' -delete",
    "rm -f ~/*.log",
    "tar xzf a.tgz -C ~",
    "mv notes.txt ~/",
    "grep -rn 'qa-sdet/profiles' skills agents",
    "git commit -m 'guard: deny acli create'",
    'for f in *.md; do wc -l "$f"; done',
    "sqlite3 -readonly ~/.local/share/qa-sdet/app.db .tables",
    "command -v playwright-cli && playwright-cli --version",
    'claude --plugin-dir . -p "/qa-sdet:qa-explore http://localhost:8765/form.html"',
    "ls -la | grep foo",
    "git log --oneline -5 # recent",
    "echo 'a#b' user@host",
    "grep -rn 'https://x.com' src",
    "ssh host 'uptime'",
    "cat > notes.md <<EOF\nDon't forget qa-sdet and acli create\nEOF",
    "echo To file run: acli jira workitem create --summary x",
    "# don't run playwright-cli here\nls",
    "echo $((2+3))",
    "n=$((x>>1)); m=$((a<b))",
    "git log \\\n  --oneline -3",
    "git commit -m \"$(cat <<'EOF'\ndocs: sign out by deleting ~/.local/share/qa-sdet/profiles/\nEOF\n)\"",
    "gh pr create --title x --body=\"$(cat <<'EOF'\nthe guard keeps ~/.local/share/qa-sdet closed\nEOF\n)\"",
]


class DevWork(Case):
    def test_normal_dev_work_passes(self):
        self.table(DEV_ALLOW, False, agents=(False,))


class Plumbing(Case):
    def test_pretooluse_gives_guard_output(self):
        for d in [  # QA work: RUN has a live run marker
            {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(RUN)},
            {"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(RUN)},
            "not json",
        ]:
            want = hook(d, "guard.py")
            self.assertEqual(hook(d, "pretooluse.py"), want, d)
            self.assertEqual(hook(d, "pretooluse.py", PYTHONSAFEPATH="1"), want, d)
        no_cwd = {"tool_name": "Bash", "tool_input": {"command": ACLI_W}}  # the marker found through the project
        self.assertIn('"deny"', hook(no_cwd, "pretooluse.py", project=str(RUN), PYTHONSAFEPATH="1"))
        # outside QA work (no marker, no QA tool or folder named) the hook decides nothing: test_guard.QaScope
        outside = {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(PROJ)}
        self.assertIn('"deny"', hook(outside, "guard.py"))
        self.assertEqual(hook(outside, "pretooluse.py"), "")
        self.assertEqual(hook(no_cwd, "pretooluse.py", PYTHONSAFEPATH="1"), "")

    def test_a_denial_never_waits_on_a_held_log_lock(self):  # found in an audit: the hook hung to its 10 s timeout
        import fcntl
        import os
        import subprocess

        proj = TMP / "lock-held"
        proj.mkdir(exist_ok=True)
        marker(proj)  # QA work: outside it the hook decides nothing and logs nothing (QaScope)
        fd = os.open(home(proj), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)  # another process holding it and asleep (`flock <home> sleep 600`)
            t0 = time.monotonic()
            out = subprocess.run(
                [sys.executable, str(ROOT / "hooks/pretooluse.py")],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(proj)}),
                capture_output=True,
                text=True,
                timeout=9,
                env={**os.environ, "CLAUDE_PROJECT_DIR": str(proj)},
            ).stdout
            took = time.monotonic() - t0
        finally:
            os.close(fd)
        self.assertIn('"deny"', out)
        self.assertLess(took, 5)
        self.assertIn('"type":"denial"', (home(proj) / "plugin-log.jsonl").read_text())  # appended, only not trimmed

    def test_crash_fallback(self):
        def run(data):
            out = io.StringIO()
            with (
                mock.patch.object(g, "evaluate", side_effect=RuntimeError("x"), create=True),
                mock.patch.object(g, "verdict", side_effect=RuntimeError("x"), create=True),
                mock.patch.object(g, "decide", side_effect=RuntimeError("x")),
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(data))),
                contextlib.redirect_stdout(out),
            ):
                g.main()
            return "deny" in out.getvalue()

        bashd = lambda cmd, **kw: {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(PROJ), **kw}
        self.assertTrue(run(bashd("playwright-cli goto x")))
        self.assertTrue(run(bashd(f"cat {D}/x")))
        self.assertTrue(run(bashd("cat ~/.local/share/qa-sdet/profiles/main/x")))
        self.assertTrue(run(bashd(f"cat {CFG}", agent_type=EX)))
        # any Bash call of QA work, guarded or not (was: passed through): found in review, a crash on a call that named
        # nothing guarded ran it unchecked, and a word that names nothing can still be a guarded path to the shell.
        # Outside QA work the hook never runs the guard (QaScope), so its crash can't deny `ls` there
        self.assertTrue(run({**bashd("ls"), "cwd": str(RUN)}))
        with mock.patch.object(g, "verdict", side_effect=RuntimeError("x")):
            self.assertIsNone(call(bashd("ls")))
        self.assertFalse(run({"tool_name": "Read", "tool_input": {"file_path": "/x"}, "cwd": str(PROJ)}))
        self.assertTrue(
            run({"tool_name": "Read", "tool_input": {"file_path": "/x"}, "cwd": str(PROJ), "agent_type": MAPPER})
        )
        crash_proj = project()
        home(crash_proj).mkdir(parents=True)
        self.assertTrue(
            run({"tool_name": "Bash", "tool_input": {"command": "playwright-cli goto x"}, "cwd": str(crash_proj)})
        )
        recs = [json.loads(x) for x in (home(crash_proj) / "plugin-log.jsonl").read_text().splitlines()]
        self.assertTrue(
            any(
                r["type"] == "hook_error" and r["hook"] == "pretooluse" and r["error_type"] == "RuntimeError"
                for r in recs
            )
        )

    def test_nul_and_lone_surrogates(self):
        for cmd in [f"rm -rf {D} '\ud800'", f"rm -rf {D} 'a\x00b'"]:
            out = hook({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(PROJ)})
            self.assertIn("memory DB", out, cmd)  # the rule's own reason, not a guard error
        self.assertEqual(
            hook({"tool_name": "Bash", "tool_input": {"command": "ls '\ud800' 'a\x00b'"}, "cwd": str(PROJ)}), ""
        )

    def test_decoy_path_fields_and_malformed_input(self):
        d = lambda **kw: g.decide({"cwd": str(PROJ), **kw})
        self.assertIsNotNone(
            d(
                tool_name="Grep",
                agent_type=EX,
                tool_input={"file_path": "/tmp/decoy", "path": str(MAIN), "pattern": "x"},
            )
        )
        self.assertIsNotNone(
            d(tool_name="NotebookEdit", tool_input={"file_path": "/tmp/d.ipynb", "notebook_path": f"{MAIN}/x.ipynb"})
        )
        self.assertIsNotNone(d(tool_name="Read", tool_input={"file_path": "/tmp/decoy", "path": str(CK)}))
        self.assertIsNotNone(d(tool_name="Write", agent_type=EX, tool_input=["/srv/app/x.ts"]))
        self.assertIsNone(d(tool_name="Read", tool_input={"file_path": str(PROJ / "notes.txt")}))

    def test_speed(self):
        t = time.time()
        self.assertIsNotNone(
            bash("playwright-cli -s=qa eval \"'" + "a" * 99_000 + "'; location.href='https://evil.com'\"")
        )
        self.assertIsNotNone(bash("playwright-cli -s=qa eval \"'" + "a" * 200_000 + "'\""))
        self.assertLess(time.time() - t, 1)
        t = time.time()
        self.assertIsNone(bash("echo " + " ".join(f"$(date +%s{i})" for i in range(2000))))
        self.assertLess(time.time() - t, 1)
        t = time.time()
        for _ in range(50):
            bash(
                f"cd {RUN} && python3 {Q} annotate qa-out/r/evidence/BUG-1.png --box 1,1,1,1 --label x "
                f"&& playwright-cli -s=qa open --profile {MAIN} https://qa.traffic.example/",
                RUN,
            )
        self.assertLess((time.time() - t) / 50, 0.05)


class QaScope(Case):
    """The guard checks QA work only (docs/GUIDE.md, Safety: Scope): a qa-explorer, qa-mapper or qa-reviewer call, any
    call while a run marker is live, a Bash call that names playwright-cli, qa-mem, the data or a profile folder (or a
    folder above the data folder, short of HOME), a file tool on one. Every other call gets no decision at all, so a
    rule (a brace list, acli, $'…') or a crash of the guard never touches it. playwright-cli and qa-mem stay checked
    in every session: setup-permissions allows them in the global settings."""

    OUTSIDE = [
        "git diff {a,b}.txt",
        "mv {old,new}.py",
        "cp src/{a/x,b/y}.ts dist/",
        "ls ~/{Downloads,Documents}",
        "gh pr create --title 'fix acli' --body $'line1\\nline2'",
        "bash scripts/run.sh # uses acli",
        ACLI_W,
        "acli jira workitem comment create --key X-1 --body hi",
    ]
    MCP_W = "mcp__atlassian__createJiraIssue"

    def bash(self, cmd, cwd, **data):
        return call({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), **data})

    def test_a_call_outside_qa_work_gets_no_decision(self):
        cwd = project()
        for cmd in self.OUTSIDE:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.bash(cmd, cwd))
        self.assertIsNone(call({"tool_name": self.MCP_W, "tool_input": {"summary": "x"}, "cwd": str(cwd)}))
        self.assertIsNone(call({"tool_name": "Read", "tool_input": {"file_path": str(cwd / "x")}, "cwd": str(cwd)}))

    def test_qa_tools_and_the_data_folder_stay_checked_in_every_session(self):
        cwd = project()
        for cmd, want in (
            ("playwright-cli -s=qa cookie-list", "deny"),  # setup-permissions allows `playwright-cli -s=qa *`
            ("playwright-cli -s=qa goto https://google.com", "deny"),
            ("pla''ywright-cli -s=qa cookie-list", "deny"),  # named as bash reads it
            ("qa-mem forget findings", "ask"),
            ("qa-mem keys", "allow"),
            (f"rm -rf {D}", "deny"),
            ("rm -rf ~/.local/share/qa-sdet", "deny"),
            ("rm -rf ~/.local/share", "deny"),  # a folder that holds the data folder
            ("cat ~/.local/share/qa-sdet/profiles/main/Default/Cookies", "deny"),
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd, cwd), want)
        self.assertEqual(call({"tool_name": "Read", "tool_input": {"file_path": str(CK)}, "cwd": str(cwd)}), "deny")
        write = {"tool_name": "Write", "tool_input": {"file_path": str(D / "app.db"), "content": ""}, "cwd": str(cwd)}
        self.assertEqual(call(write), "deny")
        grep = {"tool_name": "Grep", "tool_input": {"pattern": "x", "path": str(HOME)}, "cwd": str(cwd)}
        self.assertEqual(call({**grep, "tool_input": {**grep["tool_input"], "output_mode": "content"}}), "deny")

    def test_jira_writes_are_denied_during_qa_work(self):
        run = project(run_dir="x")
        for data in (
            {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(run)},  # a live marker
            {"tool_name": self.MCP_W, "tool_input": {"summary": "x"}, "cwd": str(run)},
            {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(project()), "agent_type": EX},
            {"tool_name": self.MCP_W, "tool_input": {}, "cwd": str(project()), "agent_type": EX},
            {"tool_name": self.MCP_W, "tool_input": {}, "cwd": str(project()), "agent_type": "qa-sdet:qa-reviewer"},
        ):
            with self.subTest(data=data):
                self.assertEqual(call(data), "deny")
        self.assertEqual(self.bash("acli jira workitem view X-1", run), "allow")

    def test_a_crash_of_the_guard_denies_qa_work_only(self):
        with mock.patch.object(g, "verdict", side_effect=RuntimeError("x")):
            self.assertIsNone(self.bash("ls", project()))
            self.assertEqual(self.bash("ls", project(run_dir="x")), "deny")
            self.assertEqual(self.bash("playwright-cli -s=qa snapshot", project()), "deny")
        with mock.patch.object(gp, "read_marker", side_effect=RuntimeError("x")):  # an error in the scope check
            self.assertTrue(gp.in_scope({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(PROJ)}))

    def test_the_hook_loads_no_rule_for_a_call_outside_qa_work(self):
        """pretooluse.py imports guard_paths only, and the rest of the guard (about 22 ms) only for QA work."""
        probe = (
            "import runpy, sys; runpy.run_path(sys.argv[1], run_name='__main__'); "
            "print(sorted(m for m in sys.modules if m.startswith('guard')))"
        )

        def loaded(cmd, cwd):
            data = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd)})
            r = subprocess.run(
                [sys.executable, "-c", probe, str(ROOT / "hooks/pretooluse.py")],
                input=data,
                capture_output=True,
                text=True,
                env={**os.environ, "CLAUDE_PROJECT_DIR": ""},
                check=True,
            )
            return r.stdout.splitlines()

        cwd = project()
        self.assertEqual(loaded("git diff {a,b}.txt", cwd), ["['guard_paths']"])
        out = loaded(ACLI_W, project(run_dir="x"))
        self.assertIn('"deny"', out[0])
        self.assertIn("guard_bash", out[-1])


class LibMirrorsGuard(Case):
    """The guard imports nothing from lib (it is the trust root and starts fast); lib's copy of its host rules, used by
    `session-check` and `doctor`, must decide exactly as it does, and lib's plugin-log writer (every other hook and
    qa-mem) must mask and mute like the guard's."""

    def test_lib_plugin_log_keeps_out_the_secrets_the_guard_masks(
        self,
    ):  # a Basic credential reached the log and digest
        from qa_sdet import plugin_log as pl

        cred = "dXNlcjpTM2NyM3RQYXNz"
        for text in (
            f"curl -H 'Authorization: Bearer {cred}' https://qa.example",
            f"playwright-cli -s=qa eval \"fetch(u, {{headers: {{'X-Auth': 'Basic {cred}='}}}})\"",
            f"qa-mem api-probe GET https://qa.example/api --header 'X-Upstream: Bearer {cred}'",
            f"JIRA_API_TOKEN={cred} acli jira workitem view X-1",
            f"acli jira workitem view X-1 --password {cred}",
            f"curl -u bob:{cred} https://qa.example",
            f"curl https://bob:{cred}@qa.example/",
            f"curl -H 'Cookie: sid={cred}' https://qa.example",
            f"curl -H 'X-Api-Key: {cred}' https://qa.example",
            f"curl 'https://qa.example/api?authorization={cred}'",
            f"curl -d 'authorization=Token {cred}' https://qa.example",
            # a session cookie given as curl's -b/--cookie, and a key named for what it opens (the auto-mode denials
            # of the main session are logged too, layer claude-code)
            f"curl -b 'sid={cred}' https://qa.example/api",
            f'curl --cookie "session={cred}; theme=dark" https://qa.example/api',
            f"curl -bJSESSIONID={cred} https://qa.example/api",
            f"AWS_SECRET_ACCESS_KEY={cred} aws s3 ls",
            f"SECRET_KEY={cred} python3 manage.py runserver",
        ):
            with self.subTest(text=text):
                self.assertNotIn(cred, gl.mask(text))
                self.assertNotIn(cred, pl.scrub_text(text, 0))
        for prose in ("the basic search drops results", "Bearer of bad news on /closures"):  # user notes stay readable
            self.assertEqual(pl.scrub_text(prose, 0), prose)
        for cmd in ("git checkout -b fix-login", "curl -b cookies.txt https://qa.example"):  # a branch, a cookie jar
            self.assertEqual(gl.mask(cmd), cmd)
            self.assertEqual(pl.scrub_text(cmd, 0), cmd)

    def test_the_guards_log_masks_the_token_shapes_the_lib_log_does(self):
        """A denial's call is logged by the guard, not lib: a token of a known shape in it (a GitHub token in a clone
        URL, an AWS key, a JWT) must not stay in plugin-log.jsonl, where `plugin-log show` prints it."""
        from qa_sdet import plugin_log as pl

        body = "Ab3dEf6hIj9lMn2pQr5tUv8xYz1BcDeFgHi"  # built here: a test file holds no secret-shaped string
        shapes = (
            "gh" + "p_" + body,
            "github_" + "pat_" + body,
            "AK" + "IA" + body[:16].upper(),
            "ey" + "J" + body[:12] + "." + body[:12] + "." + body[:10],
            "xo" + "xb-" + "123456789012-" + body[:12],
            "ATA" + "TT" + body,
            "gl" + "pat-" + body,
            "sk" + "-proj-" + body,
        )
        for token in shapes:
            for text in (
                f"git clone https://{token}@github.com/x/y",
                f"curl -H 'X-Custom: {token}' https://qa.example",
            ):
                with self.subTest(text=text):
                    self.assertNotIn(token, pl.scrub_text(text, 0), "lib's own mask")
                    self.assertNotIn(token, gl.mask(text))
        self.assertEqual(gl.mask("the sk-folding-cube-container spins"), "the sk-folding-cube-container spins")

    def test_the_guards_log_masks_the_secret_parameters_and_keys_lib_does(self):
        """The rest of lib's LITERAL_REDACTIONS: an explorer steered to a page's presigned S3 download link was denied
        `goto`, and plugin-log.jsonl kept its X-Amz-Signature, which lib masks when the same call only fails."""
        from qa_sdet import plugin_log as pl

        value = "opensesame42"
        names = "X-Amz-Signature X-Amz-Credential X-Goog-Signature sig signature session_id access_key private_key"
        texts = [f"playwright-cli -s=qa goto 'https://files.example/r.pdf?{n}={value}&x=1'" for n in names.split()]
        texts += [
            f"curl -sI 'https://files.example/cb?subscription-key={value}'",
            f"curl -d 'api_key={value}' https://files.example",
            "echo '-----BEGIN " + "RSA PRIVATE KEY-----\n" + f"MIIEow{value * 3}\n" + "-----END RSA PRIVATE KEY-----'",
        ]
        for text in texts:
            with self.subTest(text=text):
                self.assertNotIn(value, pl.scrub_text(text, 0), "lib's own mask")
                self.assertNotIn(value, gl.mask(text))
        for text in (
            "curl 'https://qa.example/roads?code=A12&page=2&q=signature'",
            "curl 'https://qa.example/?sig=${SIG}'",
        ):
            self.assertEqual(gl.mask(text), text)  # an ordinary parameter, a placeholder

    def test_the_run_file_commands_take_the_options_the_guard_reads(self):
        """The guard reads the run folder and --slug of qa-mem case, record and finish as lib parses them: an option it
        doesn't know takes a value would make that value look like the run folder."""
        import re

        from qa_sdet import cli_memory, cli_run, usage

        gt = g.guard_bash
        self.assertLessEqual(gt.RUN_FILE_CMDS, set(cli_run.HANDLERS) | set(cli_memory.HANDLERS))
        # body-check's `--all` is a flag: the words that follow it in the usage text only look like its value
        takes = lambda c: set(re.findall(r"(--[a-z][a-z-]*[a-z])\s+[^|\[\]]", usage.COMMANDS[c])) - {"--all"}
        self.assertEqual(set().union(*map(takes, gt.RUN_FILE_CMDS)), gt.RUN_FILE_VALUED)

    def test_the_image_commands_take_the_options_the_guard_reads(self):
        """The guard finds the image of qa-mem evidence, annotate and console-card as lib reads it: an option it doesn't
        know takes a value would make that value look like the image, and the image land elsewhere."""
        import re

        from qa_sdet import cli_run, usage

        gt = g.guard_bash
        self.assertLessEqual(set(gt.QAMEM_IMAGE_CMDS), set(cli_run.HANDLERS))
        takes = lambda c: set(re.findall(r"(--[a-z][a-z-]*[a-z])\s+[^|\[\]]", usage.COMMANDS[c]))
        self.assertEqual(set().union(*map(takes, gt.QAMEM_IMAGE_CMDS)), gt.QAMEM_IMAGE_VALUED)

    def test_lib_plugin_log_writes_and_mutes_like_the_guard(self):
        from qa_sdet import plugin_log as pl

        self.assertEqual((gl.PLUGIN_LOG_NAME, gl.DENIAL_LOG_LINES), (pl.LOG_NAME, pl.MAX_EVENTS))
        cfg = TMP / "mirror-plugin-log.json"
        for body in ("{}", '{"pluginLog": false}', '{"pluginLog": 0}', '{"pluginLog": "false"}', "[]", "not json"):
            cfg.write_text(body)
            with self.subTest(config=body), mock.patch.object(gp, "CONFIG", cfg):
                self.assertEqual(gl._plugin_log_enabled(), pl.enabled(cfg))

    def test_the_guards_trim_cuts_lib_events_at_newlines_only(self):  # lib keeps U+2028 raw in an event's text
        from qa_sdet import plugin_log as pl

        proj = TMP / "trim-sep"
        proj.mkdir(exist_ok=True)
        home(proj).mkdir(parents=True, exist_ok=True)
        log = home(proj) / gl.PLUGIN_LOG_NAME
        seed = [json.dumps({"ts": "2026-11-20T00:00:00Z", "type": "tool_fail", "error": "x\u2028" * 60, "n": i},
                           ensure_ascii=False) for i in range(gl.DENIAL_LOG_LINES + 5)]  # fmt: skip
        log.write_text("\n".join(seed) + "\n", encoding="utf-8")
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(proj)}):
            gl.log_event({}, "denial", {"reason": "newest"})
        items, bad = pl.read_events(home(proj))
        self.assertEqual((len(items), bad), (gl.DENIAL_LOG_LINES, 0))
        self.assertEqual((items[0][1]["n"], items[-1][1]["reason"]), (6, "newest"))

    def test_lib_and_the_guard_find_a_projects_home_alike(self):
        """The guard reads the run marker and the explorer's run files in a project's home: it must name the home lib
        writes, and take the same run folders for runs."""
        from qa_sdet import core

        root, proj = TMP / "mirror-projects", TMP / "mirror-proj"
        (proj / "qa-out").mkdir(parents=True, exist_ok=True)
        link = TMP / "mirror-link"
        if not link.is_symlink():
            link.symlink_to(proj)
        with mock.patch.object(gp, "PROJECTS", str(root)), mock.patch.object(core, "PROJECTS", root):
            home = core.project_home(proj)
            cases = (proj, link, home / "runs" / "r", home, Path("/"), TMP / "a b!é$c", TMP / ("x" * 60), TMP / "ééé")
            inside = (
                proj / "qa-out",
                proj / "qa-out" / "PROJ-1",
                proj / "qa-out" / "PROJ-1" / "evidence",
                link / "qa-out",
            )
            for p in cases + inside:
                with self.subTest(p=p):
                    self.assertEqual(gp.project_home(str(p)), str(core.project_home(p)))
                    self.assertEqual(gp.home_of(str(p)), str(core.home_of(p)))  # a cwd in qa-out is its project's
                    want = {os.path.realpath(p / "qa-out"), str(core.home_of(p) / "runs")}
                    want |= {os.path.realpath(proj / "qa-out")} if p in inside else set()  # is_run_dir's qa-out/<run>
                    self.assertEqual(gp.run_roots({str(p), None, ""}), want)
            runs = (proj / "qa-out" / "PROJ-1", home / "runs" / "r", home / "r", home / "runs", proj / "r")
            for run in runs + (proj / "runs" / "r", home / "x" / "runs" / "r"):
                with self.subTest(run=run):
                    self.assertEqual(core.is_run_dir(run), os.path.dirname(run) in gp.run_roots({str(proj)}))
        code = (
            "import sys; sys.path[:0] = [sys.argv[1], sys.argv[2]]; import guard_paths; from qa_sdet import core; "
            "print(guard_paths.PROJECTS); print(core.PROJECTS)"
        )
        default = os.path.realpath(HOME / ".local/share/qa-sdet-projects")
        for value, want in (("rel/x", default), ("", default), (str(root), str(root)), ("~/p", str(HOME / "p"))):
            with self.subTest(env=value):  # a relative value would name another folder in every cwd
                out = subprocess.run(
                    [sys.executable, "-c", code, str(ROOT / "hooks"), str(ROOT / "lib")],
                    capture_output=True,
                    text=True,
                    env={**os.environ, "HOME": str(HOME), "QA_SDET_PROJECTS": value},
                    check=True,
                ).stdout.split("\n")
                self.assertEqual((out[0], os.path.realpath(out[1])), (want, want))

    def test_lib_reads_hosts_and_urls_by_the_guards_rules(self):  # session-check took user@host and a backslash host
        from qa_sdet import core

        lists = [
            ["qa.example.com"],
            ["QA.Example.com.", "*.api.example.com"],
            ["localhost"],
            [" ", 7],
            "qa.example.com",
        ]
        urls = [
            "https://qa.example.com/x",
            "http://sub.qa.example.com",
            "HTTPS://QA.EXAMPLE.COM",
            "https://evilqa.example.com/",
            "https://evil.com\\.qa.example.com/",
            "https://qa.example.com@evil.com/",
            "https://user@qa.example.com/",
            "https://a%2f.qa.example.com/",
            "javascript://qa.example.com/%0Aalert(1)",
            "ftp://qa.example.com/",
            "qa.example.com/x",
            "http://127.0.0.1:8765/",
            "http://[::1]:8765/",
            "https://api.example.com/v1",
            "http://[bad/",
            "https://qa.example.com./x",  # a trailing-dot host is the same host
            "https://qa.example.com/x?email=qa@example.com&next=https://other@x",  # @ and :// after the host
            "not a url",
            "",
        ]
        mirror = TMP / "mirror.json"
        for listed in lists:
            mirror.write_text(json.dumps({"allowedHosts": listed}))
            with mock.patch.object(gp, "CONFIG", mirror):
                hosts = gp.allowed_hosts()
            self.assertEqual(core.allowed_hosts({"allowedHosts": listed}), hosts, listed)
            for (
                url
            ) in urls:  # lib takes http(s) only (a QA URL to open or fetch); the guard also lets ws:// and about:blank
                with self.subTest(listed=listed, url=url):
                    want = gp.host_ok(url, hosts) and url.lower().startswith(("http://", "https://"))
                    self.assertEqual(core.url_allowed(url, hosts), want)
        for whole in ([], ["qa.example.com"], "qa.example.com", 7, None):  # a config that is no object allows no host
            mirror.write_text(json.dumps(whole))
            with self.subTest(config=whole), mock.patch.object(gp, "CONFIG", mirror):
                self.assertEqual((core.allowed_hosts(whole), gp.allowed_hosts()), (set(), set()))


def runtime_imports(path):
    """Module names a file imports when it runs: imports under `if TYPE_CHECKING:` are for the type checker only."""
    names, todo = [], list(ast.parse(Path(path).read_text(encoding="utf-8")).body)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
            todo += node.orelse
            continue
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names += ["." * node.level + (node.module or a.name) for a in node.names]
        todo += [c for c in ast.iter_child_nodes(node) if isinstance(c, ast.stmt)]
    return names


class ImportBoundaries(unittest.TestCase):
    """make architecture: the guard is the trust root and imports nothing from lib; core and scrub, which every
    module uses, import no other qa_sdet module (no cycle can start there)."""

    def test_the_guard_imports_nothing_from_lib(self):
        files = [GUARD, *sorted(GUARD.parent.glob("guard_*.py"))]
        self.assertEqual(len(files), 5)  # the hook and its four modules
        for f in files:
            with self.subTest(file=f.name):
                found = runtime_imports(f)
                self.assertEqual([n for n in found if n.split(".")[0] == "qa_sdet" or n.startswith(".")], [])

    def test_core_and_scrub_import_no_other_qa_sdet_module(self):
        for name in ("core", "scrub"):
            with self.subTest(module=name):
                found = runtime_imports(ROOT / f"lib/qa_sdet/{name}.py")
                self.assertEqual([n for n in found if n.startswith(".") or n.startswith("qa_sdet")], [])

    def test_the_check_sees_imports_in_functions_and_skips_type_checking_blocks(self):
        src = TMP / "boundary_probe.py"
        src.write_text(
            "from . import ops\nTYPE_CHECKING = False\nif TYPE_CHECKING:\n    from . import contracts\n\n"
            "def f():\n    from qa_sdet import core\n"
        )
        self.assertEqual(sorted(runtime_imports(src)), [".ops", "qa_sdet"])


class KnownLimits(Case):
    """Given up on purpose (docs/GUIDE.md, Safety: Known guard limits): pinned so a change here is a decision, not an accident."""

    def test_known_limits(self):
        self.table(
            [
                "$'\\x70laywright-cli' -s=qa goto https://evil.com",
                'p=play; $p"wright-cli" goto https://evil.com',
                f"find {D} | cpio -o > /tmp/x.cpio",
                "cat ~/.config/qa-sdet/qa-state.json",
            ],
            False,
            agents=(False,),
        )
        # a brace list is not expanded (0.8.0 checked each word written out: found in review, it misread forms bash
        # reads otherwise, crashed and ran past the hook's time). The explorer is refused any list; the main session is
        # asked only when the call runs a guarded tool or names a guarded folder (guard_bash.Ctx.area); otherwise it is left to Claude
        # Code's own check, never approved
        cookies = f"cat {D}/{{profiles,x}}/main/Default/Cookies"
        self.assertEqual((decision(cookies), decision(cookies, agent_type=EX)), ("ask", "deny"))
        self.assertEqual((decision("cat src/{a,b}.ts"), decision("cat src/{a,b}.ts", agent_type=EX)), (None, "deny"))
        self.assertEqual(decision("playwright-cli -s=qa {cookie-list,x}"), "ask")  # an allow rule would run it
        # a limit again since 0.9.5: a list that cuts every folder name of a path names none of them, and one whose
        # words lead through a link into the data folder, or that runs in or above it, is not walked (0.9.4 read each
        # list as a glob, and held a call near a guarded folder)
        cut = "rm -rf /h{o,x}me/u/.l{o,x}cal/s{h,x}are/q{a,x}-sdet"
        self.assertEqual((decision(cut), decision(cut, agent_type=EX)), (None, "deny"))
        linked = project()
        (linked / "dd").symlink_to(D)
        self.assertEqual((decision("rm -rf {dd,x}/app.db", linked), decision("ls x{a,b}", HOME)), (None, None))
        # Claude Code's Glob lists file names with ripgrep, which reads its pattern wider than Python's glob: a name
        # at any depth, `*`, `?` and `[.]` matching a leading dot, `!x` for every file but x. A Glob over a profile
        # by those forms lists the QA login's file names (never their contents: a Read or a Grep of them is denied)
        for root, pattern in [
            (D, "Cookies"),
            (HOME / ".local", "C*"),
            (HOME, "Cookies"),
            (HOME, "?local/share/qa-sdet/profiles/main/Default/Cookies"),
            (HOME, "[.]local/share/qa-sdet/profiles/main/Default/Cookies"),
            (HOME, "*/share/qa-sdet/profiles/*/*/Cookies"),
            (D, "!app.db"),
            (D, "qa-sdet/profiles/main/**"),
        ]:
            self.assertIsNone(tool("Glob", pattern=pattern, path=str(root)), (root, pattern))
        self.assertIsNone(tool("Glob", pattern=f"{D}/!app.db"))
        self.assertIsNone(tool("mcp__playwright__browser_navigate", url="https://evil.com"))
        self.table(
            [
                "playwright-cli -s=qa --raw eval \"fetch(u, {method: ['PO', 'ST'].join('')})\"",  # the raw-eval write deny is
                "playwright-cli -s=qa --raw eval \"const m = 'POST'; fetch(u, {method: m})\"",
            ],  # pattern-based
            False,
            agents=(False,),
        )
        cwd = project()
        (cwd / ".env").write_text("K=v")
        self.assertIsNone(tool("Grep", MAPPER, cwd, pattern="K", path=str(cwd), output_mode="content"))

    # the rules cut when the guard became a QA-scoped mistake-preventer (2026-12-01): each gets no decision, so Claude
    # Code's own permission check decides it. (call, agent_type)
    CUT = [
        # unusual tools against the profile and the memory DB: archivers, xxd, cpio, gpg, compressors, patch, a file
        # server, curl's cookie jar, git, tar -C, cp's backup suffix, ln
        (f"bsdtar -xf /tmp/a.tar --cd {D}", ""),
        (f"unzip -o /tmp/a.zip -d {D}", ""),
        (f"xxd -r /tmp/x {DB}", ""),
        (f"cpio -idm -D {D} < /tmp/x.cpio", ""),
        (f"gpg -o {DB} -d /tmp/x.gpg", ""),
        (f"zstd -d /tmp/x.zst -o {DB}", ""),
        (f"patch -d {D} -p1 -i /tmp/x.diff", ""),
        (f"cd {D.parent} && python3 -m http.server", ""),
        (f"curl -sc {DB} https://qa.traffic.example/x", ""),
        (f"git -C {D} add -A", ""),
        (f"tar czf /tmp/x.tgz -C {HOME} .local", ""),
        (f"cp /tmp/x {DB} -S .bak", ""),
        (f"ln -s {D} /tmp/q", ""),
        (f"sqlite3 -cmd -readonly {DB} 'DELETE FROM bugs'", ""),  # -readonly as another option's value
        (f"find {HOME} -name app.db -delete", ""),  # the data folder rule reaches up to HOME, not HOME itself
        # unusual writers of the explorer's files (the marker, its run file): sort -o, gzip, sponge, find -fprint,
        # patch, git clean, unpacking, a download named after its URL; and xargs handing a program its paths
        (f"sort -o {MK} /tmp/x", EX),
        (f"gzip {MK}", EX),
        (f"sponge {MK} < /tmp/m", EX),
        (f"find . -fprint {MK}", EX),
        (f"patch {MK} /tmp/p", EX),
        (f"git clean -fX {RH}", EX),
        ("unzip /tmp/a.zip -d qa-out/r/.data", EX),
        (f"curl -O --output-dir {CFG.parent} https://qa.traffic.example/config.json", EX),
        (f"ls {MK} | xargs rm", EX),
        ("find ~/.local -type f | xargs cat", ""),
        ("sed 'e acli jira workitem create' f", ""),  # a guarded tool run by sed's e command
        # the explorer's network: proxies or option files inside a cluster of short options or by a prefix of their
        # name, curl's URL globs naming the files it writes
        ("curl -Oxevil.example:8080 https://qa.traffic.example/api/x", EX),
        ("wget --input=/tmp/urls.txt https://qa.traffic.example/", EX),
        (f"curl -O --output-dir {CFG.parent} 'https://qa.traffic.example/{{config.json,x}}'", EX),
        # odd shell forms (O1, O3-O9): a program from a variable, a path computed by the shell, a command string handed
        # to env -S or another program, inline code or a piped text naming a guarded tool, xargs; an expansion that
        # evaluates a value; a cd that CDPATH sends elsewhere; a positional parameter after the verb
        ("P=playwright-cli; $P goto https://evil.com", ""),
        (f"D={D}; rm -rf $D", ""),
        (f"CDPATH={D.parent} cd qa-sdet && rm app.db", ""),
        ("env -S 'acli jira workitem create'", ""),
        ("env -S \"python3 -c 'x'\"", EX),
        ("python3 -c \"import os; os.system('acli jira workitem create')\"", ""),
        ("echo evil.com | xargs playwright-cli goto", ""),
        ('watch "playwright-cli -s=qa goto https://evil.com"', ""),
        ("echo 'acli jira workitem create' | bash", ""),
        ("playwright-cli -s=qa fill e1 ${_@P}", ""),
        ('playwright-cli -s=qa fill e5 "$5"', ""),
        ("cat qa-out/{,../.env}", ""),  # a brace list naming a secret file: no longer held
    ]
    # cut too, but a qa-mem or playwright-cli call the guard approves (R8): qa-mem itself refuses api-probe's other
    # hosts, credential headers and writes without --api-writes, browser-open's and page-start's other hosts and a
    # run-cases step outside its verbs (lib probe.py, session.py, steps.py); deep URL decoding in page JS (a tab or a
    # control character a URL parser drops, a bare scheme, a backslash for a slash) is not read
    CUT_APPROVED = [
        ("qa-mem api-probe GET https://evil.com/api", ""),
        ("qa-mem api-probe GET https://qa.traffic.example/api --header 'Cookie: a=b'", ""),
        ("qa-mem api-probe POST https://qa.traffic.example/api/zones --json '{}'", ""),
        ("qa-mem browser-open https://evil.com", ""),
        ("qa-mem page-start https://evil.com/", ""),
        ("playwright-cli -s=qa eval \"location.href = '/\\t/evil.example/x'\"", ""),
        ("playwright-cli -s=qa eval \"fetch('http:evil.example/api')\"", ""),
        ("playwright-cli -s=qa eval \"location.href = '\\\\\\\\evil.example'\"", ""),
        ("playwright-cli -s=qa fill e3 $'O\\'Brien'", ""),  # $'…' read as a quote, never refused
    ]

    def test_cut_rules_get_no_decision(self):
        for cmd, agent in self.CUT:
            with self.subTest(cmd=cmd, agent=agent):
                self.assertIsNone(decision(cmd, agent_type=agent), cmd)
        for cmd, agent in self.CUT_APPROVED:
            with self.subTest(cmd=cmd, agent=agent):
                self.assertEqual(decision(cmd, agent_type=agent), "allow", cmd)
        steps = '{"TC-1": [["screenshot"]]}'  # no step verb: lib's steps.py refuses it
        cwd = project(run_dir=str(TMP / "cut-run"), slug="form")
        cmd = f"qa-mem run-cases {TMP / 'cut-run'} --slug form --steps '{steps}'"
        self.assertEqual(decision(cmd, cwd, agent_type=EX), "allow")


if __name__ == "__main__":
    unittest.main()
