"""hooks/guard.py, the PreToolUse guard (or the file named in env GUARD): the hook plumbing, its scope (QA work only),
lib's copies of its rules, its import boundaries and its known limits. The rules themselves are in
test_guard_rules.py; guard_support.py holds the sandbox they share (HOME, the config and the data folder in temp
folders)."""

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
    CK,
    EX,
    FORMS,
    GUARD,
    HAZARDS,
    MAIN,
    MAPPER,
    PROJ,
    ROOT,
    RUN,
    TMP,
    UNREAD_FORMS,
    D,
    Q,
    bash,
    call,
    continued,
    decision,
    g,
    gl,
    gp,
    hazard,
    hazard_decisions,
    home,
    hook,
    marker,
    project,
    restore_env,
    tool,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox


class Plumbing(unittest.TestCase):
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
        # outside QA work (no marker, no QA tool or folder named) the hook decides nothing: QaScope
        outside = {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(PROJ)}
        self.assertIn('"deny"', hook(outside, "guard.py"))
        self.assertEqual(hook(outside, "pretooluse.py"), "")
        self.assertEqual(hook(no_cwd, "pretooluse.py", PYTHONSAFEPATH="1"), "")

    def test_a_denial_never_waits_on_a_held_log_lock(self):  # found in an audit: the hook hung to its 10 s timeout
        import fcntl

        proj = TMP / "lock-held"
        proj.mkdir(exist_ok=True)
        marker(proj)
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

    def test_a_crash_denies_qa_work_and_is_logged(self):
        def run(data):
            out = io.StringIO()
            with (
                mock.patch.object(g, "verdict", side_effect=RuntimeError("x")),
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(data))),
                contextlib.redirect_stdout(out),
            ):
                g.main()
            return "deny" in out.getvalue()

        bashd = lambda cmd, **kw: {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(PROJ), **kw}
        self.assertTrue(run(bashd("playwright-cli goto x")))
        self.assertTrue(run(bashd(f"cat {D}/x")))
        self.assertTrue(run(bashd("ls", agent_type=EX)))
        self.assertTrue(run({**bashd("ls"), "cwd": str(RUN)}))  # any call while a run marker is live
        self.assertFalse(run(bashd("ls")))  # no QA work: the hook never runs the guard for it (QaScope)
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
        self.assertTrue(any(r["type"] == "hook_error" and r["error_type"] == "RuntimeError" for r in recs))

    def test_nul_and_lone_surrogates(self):
        for cmd in [f"rm -rf {D} '\ud800'", f"rm -rf {D} 'a\x00b'"]:
            out = hook({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(PROJ)})
            self.assertIn("memory DB", out, cmd)  # the rule's own reason, not a guard error
        out = hook({"tool_name": "Bash", "tool_input": {"command": "ls '\ud800' 'a\x00b'"}, "cwd": str(PROJ)})
        self.assertNotIn("deny", out)  # read, not a guard error

    def test_decoy_path_fields_and_malformed_input(self):
        d = lambda **kw: g.decide({"cwd": str(PROJ), **kw})
        grep = {"file_path": "/tmp/decoy", "path": str(MAIN), "pattern": "x"}
        self.assertIsNotNone(d(tool_name="Grep", agent_type=EX, tool_input=grep))
        self.assertIsNotNone(
            d(tool_name="NotebookEdit", tool_input={"file_path": "/tmp/d.ipynb", "notebook_path": f"{MAIN}/x.ipynb"})
        )
        self.assertIsNotNone(d(tool_name="Read", tool_input={"file_path": "/tmp/decoy", "path": str(CK)}))
        self.assertIsNotNone(d(tool_name="Write", agent_type=EX, tool_input=["/srv/app/x.ts"]))
        self.assertIsNone(d(tool_name="Read", tool_input={"file_path": str(PROJ / "notes.txt")}))

    def test_the_command_cap_and_speed(self):
        t = time.time()
        self.assertIsNotNone(
            bash("playwright-cli -s=qa eval \"'" + "a" * 99_000 + "'; location.href='https://evil.com'\"")
        )
        self.assertIn("too long", bash("playwright-cli -s=qa eval \"'" + "a" * 200_000 + "'\""))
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


class QaScope(unittest.TestCase):
    """The guard checks QA work only (docs/GUIDE.md, Safety): a qa-explorer or qa-mapper call, any call
    while a run marker is live, a Bash call that names playwright-cli, qa-mem, the data or a profile folder (or a folder
    above the data folder, short of HOME), a file tool on one. Every other call gets no decision at all, so a rule or a
    crash of the guard never touches it. playwright-cli and qa-mem stay checked in every session: setup-permissions
    allows them in the global settings."""

    OUTSIDE = [
        "git diff {a,b}.txt",
        "mv {old,new}.py",
        "ls ~/{Downloads,Documents}",
        "gh pr create --title 'fix acli' --body $'line1\\nline2'",
        "bash scripts/run.sh # uses acli",
        ACLI_W,
        "acli jira workitem comment create --key X-1 --body hi",
        "python3 -c 'print(1)'",
    ]
    MCP_W = "mcp__atlassian__createJiraIssue"

    def bash(self, cmd, cwd, **data):
        return call({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), **data})

    def test_an_agent_call_is_no_qa_work(self):  # rule 9 (model and effort) was dropped in 0.51
        agent = lambda sub: {"tool_name": "Agent", "tool_input": {"subagent_type": sub}, "cwd": str(project())}
        for sub in ("qa-sdet:qa-explorer", "qa-sdet:qa-mapper", "qa-explorer", "Explore", "", None):
            with self.subTest(sub=sub):
                self.assertFalse(gp.in_scope(agent(sub)))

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
            ("qa-mem where", "allow"),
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
        # Bash when cwd is already inside the profile or data folder stays in scope and denied
        self.assertEqual(self.bash("cat Default/Cookies", MAIN), "deny")
        self.assertEqual(self.bash("rm app.db", D), "deny")
        # Glob targeting a custom QA_SDET_DATA/profiles via relative pattern stays in scope and denied
        custom = TMP / "custom-data"
        (custom / "profiles/main").mkdir(parents=True, exist_ok=True)
        rel_pat = os.path.relpath(custom / "profiles/**", cwd)
        with mock.patch.object(gp, "DATA_DIR", str(custom)):
            glob_custom = {"tool_name": "Glob", "tool_input": {"path": ".", "pattern": rel_pat}, "cwd": str(cwd)}
            self.assertEqual(call(glob_custom), "deny")
        # Symlinked HOME path to the data folder stays in scope and denied
        link_home = TMP / "link-home"
        if not link_home.is_symlink():
            link_home.symlink_to(Path(gp.home()))
        with mock.patch.dict(os.environ, {"HOME": str(link_home)}):
            self.assertEqual(self.bash(f"rm -rf '{link_home}/.local/share/qa-sdet'", cwd), "deny")

    def test_jira_writes_are_denied_during_qa_work(self):
        run = project(run_dir="x")
        for data in (
            {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(run)},  # a live marker
            {"tool_name": self.MCP_W, "tool_input": {"summary": "x"}, "cwd": str(run)},
            {"tool_name": "Bash", "tool_input": {"command": ACLI_W}, "cwd": str(project()), "agent_type": EX},
            {"tool_name": self.MCP_W, "tool_input": {}, "cwd": str(project()), "agent_type": EX},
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
        """pretooluse.py imports guard_paths only, and the rules (guard.py) only for QA work."""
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

        self.assertEqual(loaded("git diff {a,b}.txt", project()), ["['guard_paths']"])
        out = loaded(ACLI_W, project(run_dir="x"))
        self.assertIn('"deny"', out[0])
        self.assertEqual(out[-1], "['guard', 'guard_log', 'guard_paths']")

    def test_an_approved_call_reads_the_marker_once_and_loads_no_log_writer(self):
        """The hook runs before every tool call: an approved explorer call read the run marker three times, and
        loaded tempfile and the log's masks, which only a denial or an error writes with."""
        probe = (
            "import runpy, sys; sys.path.insert(0, sys.argv[2]); import guard_paths as gp; reads = []; "
            "real = gp.read_marker; gp.read_marker = lambda cwd: reads.append(cwd) or real(cwd); "
            "runpy.run_path(sys.argv[1], run_name='__main__'); import guard_log; "
            "print(len(reads), 'tempfile' in sys.modules, guard_log._masks.cache_info().currsize)"
        )
        cwd = project(run_dir=str(RUN), slug="form")
        data = {"tool_name": "Bash", "tool_input": {"command": "playwright-cli -s=qa snapshot"}, "cwd": str(cwd)}
        r = subprocess.run(
            [sys.executable, "-c", probe, str(ROOT / "hooks/pretooluse.py"), str(ROOT / "hooks")],
            input=json.dumps({**data, "agent_type": EX}),
            capture_output=True,
            text=True,
            env={**os.environ, "CLAUDE_PROJECT_DIR": ""},
            check=True,
        )
        decision, counts = r.stdout.splitlines()
        self.assertIn('"allow"', decision)
        self.assertEqual(counts, "1 False 0")
        self.assertEqual(gl.mask("Authorization: Bearer abc"), "Authorization: [masked]")


class LibMirrorsGuard(unittest.TestCase):
    """The guard imports nothing from lib (it is the trust root and starts fast); lib's copy of its host rules, used by
    `session-check` and `doctor`, must decide exactly as it does, and lib's plugin-log writer (every other hook and
    qa-mem) must mask and mute like the guard's."""

    def test_lib_reads_a_run_marker_as_live_exactly_when_the_guard_does(self):  # lib took inf for live forever
        from qa_sdet import core, workspace

        now = time.time()
        expiries = [
            now + 3600,
            now - 1,
            now + 3 * 86400,
            (now + 3600) * 1000,
            "Infinity",
            "NaN",
            '"soon"',
            "null",
            "true",
        ]
        for expires in expiries:
            for faults in ("false", "true", '"yes"', None, "0"):
                m = f'{{"expires": {expires}' + ("}" if faults is None else f', "faults": {faults}}}')
                cwd = project()
                home(cwd).mkdir(parents=True, exist_ok=True)
                (home(cwd) / ".active").write_text(m)
                with self.subTest(marker=m), mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": ""}):
                    guard = gp.read_marker(str(cwd))[1] is not None
                    self.assertEqual(workspace.live_marker(core.qa_out_of(cwd)) is not None, guard)

    def test_the_guard_names_qa_mems_files_as_lib_does(self):  # #22, #39: the explorer writes any other in qa-out
        from qa_sdet import plugin_log, run_folder

        owned = [
            run_folder.run_file("r", "form"),
            run_folder.plan("r"),
            run_folder.precheck("r"),
            run_folder.brief("r", "form"),
        ]
        owned += [run_folder.prior("r", "form"), run_folder.consumers("r"), run_folder.consumers_routes("r")]
        owned += [run_folder.jira_dups("r"), run_folder.releases("r")]
        owned += [run_folder.history("r"), run_folder.next_action("r"), run_folder.browser_file("r", "form", "bodies")]
        names = [p.name for p in owned] + [
            "REPORT.md",
            "JIRA.md",
            "JIRA-PROJ-1.md",
            "jira-comment.txt",
            "jira-comment-PROJ-1.txt",
            ".active",
        ]
        for name in [*names, plugin_log.LOG_NAME]:
            self.assertTrue(g.OWNED.fullmatch(name), name)
        for kind in ("requests", "console"):  # the logs the explorer saves itself
            self.assertFalse(g.OWNED.fullmatch(run_folder.browser_file("r", "form", kind).name), kind)
        for name in ("BUG-1.md", "TC-1.png", "map-1.png", "page.yml", run_folder.DATA):
            self.assertFalse(g.OWNED.fullmatch(name), name)
        from qa_sdet import bug_ticket

        self.assertEqual(g.DRAFTS, bug_ticket.BUG_DRAFTS_DIR)

    def test_lib_refuses_the_guards_secret_folders(self):  # bug-context and trace-save read files the guard can't see
        from qa_sdet import source_files

        self.assertEqual(source_files.SECRET_HOME_PATHS, g.SECRET_HOME_PATHS)
        self.assertEqual(source_files.SECRET_DIRS, g.SECRET_DIRS)

    def test_lib_plugin_log_keeps_out_the_secrets_the_guard_masks(self):  # a Basic credential reached the log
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
            f"headers = {{'Cookie': 'sid={cred}', 'Set-Cookie': 's={cred}'}}",
            f'{{"Cookie": "sid={cred}", "Set-Cookie": "s={cred}"}}',
            f'Write {{"content": "{{\\"Cookie\\": \\"sid={cred}\\"}}"}}',
            f"curl -H 'X-Api-Key: {cred}' https://qa.example",
            f"curl 'https://qa.example/api?authorization={cred}'",
            f"curl -d 'authorization=Token {cred}' https://qa.example",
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

    def test_98_guard_log_mirrors_lib_on_full_secret_corpus(self):
        """#98: guard_log.mask covers every secret shape lib/plugin_log masks (no drift)."""
        from qa_sdet import plugin_log as pl

        sec = "S3cr3tFAKEvalue42"
        corpus = (
            f"https://other.example.net/orders;jsessionid={sec}",
            f"https://other.example.net/cb?jwt={sec}",
            f"{{headers: {{'Authorization': 'Token {sec}'}}}}",
            f'{{"Authorization": "{sec}"}}',
            f'{{"proxy-authorization": "Basic {sec}"}}',
            f"X-Session-Id: {sec}",
            f"https://other.example.net/cb#sig={sec}",
            f"https://other.example.net/cb?bearer={sec}&phpsessid={sec}",
            f"export JWT={sec}",
            f"export SESSION_ID={sec}",
            f'{{"session_id": "{sec}"}}',
            f'document.cookie="sid={sec}"',
            f"new_password1={sec}&new_password2={sec}",
            f"PASSWORD='my secret {sec}'",
            f"Server=db;User Id=sa;Password={sec};",
            f"curl -H 'Cookie: a=1; session={sec}; theme=dark' https://qa.example/api",
            f"Set-Cookie: theme=dark; sid={sec}; Path=/; HttpOnly",
            f"curl -b 'a=1; sid={sec}' https://qa.example/api",
            f'curl --cookie "theme=dark; session={sec}" https://qa.example/api',
            f'curl --cookie="theme=dark; session={sec}" https://qa.example/api',
            # the critical-bug audit: a token after an escape, curl's other credential forms, an empty URL user
            "user=%7B%22jwt%22%3A%22eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.Sfl"
            + sec
            + "%22%7D",
            '{"stdout": "your session:\\neyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.Sfl'
            + sec
            + '"}',
            "q=%22ghp_" + "A" * 26 + sec[:10] + "%22",
            f"curl -uadmin:{sec} https://qa.example/api",
            f"connect ECONNREFUSED redis://:{sec}@cache.example.com:6379",
            f"curl -H 'x-access-token: {sec}' https://qa.example/api",
            f"curl --data 'password={sec}' https://qa.example/api",
        )
        for text in corpus:
            with self.subTest(text=text):
                lib_out = pl.scrub_text(text, 0)
                guard_out = gl.mask(text)
                self.assertNotIn(sec, lib_out, "lib mask")
                self.assertNotIn(sec, guard_out, "guard_log mask")
                self.assertEqual(gl.mask(guard_out), guard_out, "guard_log idempotent")
                self.assertEqual(pl.scrub_text(lib_out, 0), lib_out, "lib idempotent")
        jar = "curl -b 'cookies.txt' 'https://qa.example/api?page=2'"
        self.assertEqual(gl.mask(jar), jar)
        self.assertEqual(pl.scrub_text(jar, 0), jar)

    def test_a_quote_inside_a_header_value_ends_neither_mask(self):
        """Found by the audit: both masks stopped at the first quote of a header's value, so a session cookie after a
        quoted one (`Cookie: lang="en"; sid=…`) reached plugin-log.jsonl and the digest."""
        from qa_sdet import plugin_log as pl

        sec = "S3cr3tFAKEvalue42"
        for text in (
            f'Cookie: lang="en"; connect.sid={sec}',
            f'Cookie: prefs={{"theme":"dark"}}; sid={sec}',
            f'Set-Cookie: sid="{sec}"; Path=/; HttpOnly',
            f"cookie: it's=1; sid={sec}",
            f'Authorization: Digest username="bob", realm="r", response="{sec}"',
            f"curl -H 'Cookie: a=\"x\"; session={sec}' https://qa.example/api",
            f"curl -H \"Cookie: a='x'; session={sec}\" https://qa.example/api",
            f'curl -H "Cookie: a=\\"x\\"; session={sec}" https://qa.example/api',
            f'curl: (22) error 401; sent Cookie: lang="en"; sid={sec}',
        ):
            with self.subTest(text=text):
                lib_out, guard_out = pl.scrub_text(text, 0), gl.mask(text)
                self.assertNotIn(sec, lib_out, "lib mask")
                self.assertNotIn(sec, guard_out, "guard_log mask")
                self.assertEqual(gl.mask(guard_out), guard_out, "guard_log idempotent")
                self.assertEqual(pl.scrub_text(lib_out, 0), lib_out, "lib idempotent")
        for text, want in (  # a shell argument's value ends at its own closing quote: what follows stays readable
            (
                f"curl -H 'Cookie: a=\"x\"; session={sec}' https://qa.example/api",
                "curl -H 'Cookie: [masked]' https://qa.example/api",
            ),
            (
                f"curl -H 'Cookie: a=\"x\"; sid={sec}' -H 'X-Api-Key: {sec}' https://qa.example",
                "curl -H 'Cookie: [masked]' -H 'X-Api-Key: [masked]' https://qa.example",
            ),
            (f"curl -d 'authorization=Token {sec}&next=1' https://qa.example", None),  # `&` still ends a form value
        ):
            with self.subTest(text=text):
                out = gl.mask(text)
                self.assertNotIn(sec, out)
                if want is None:
                    self.assertIn("&next=1' https://qa.example", out)
                else:
                    self.assertEqual(out, want)

    def test_lib_plugin_log_writes_and_mutes_like_the_guard(self):
        from qa_sdet import plugin_log as pl

        self.assertEqual(gl.PLUGIN_LOG_NAME, pl.LOG_NAME)
        self.assertGreater(gl.HARD_CAP, pl.MAX_BYTES)  # lib trims the log; the guard's cap is a runaway's only
        cfg = TMP / "mirror-plugin-log.json"
        for body in ("{}", '{"pluginLog": false}', '{"pluginLog": 0}', '{"pluginLog": "false"}', "[]", "not json"):
            cfg.write_text(body)
            with self.subTest(config=body), mock.patch.object(gp, "CONFIG", cfg):
                self.assertEqual(gl._plugin_log_enabled(), pl.enabled(cfg))

    def test_the_guard_appends_and_leaves_the_trim_to_lib(self):
        """One trimmer (lib's plugin_log, on its own writes): the guard appends one line under the log's lock and
        writes nothing to a log past HARD_CAP (a runaway), through a link or into a FIFO."""
        from qa_sdet import plugin_log as pl

        proj = TMP / "append-only"
        proj.mkdir(exist_ok=True)
        home(proj).mkdir(parents=True, exist_ok=True)
        log = home(proj) / gl.PLUGIN_LOG_NAME
        seed = [json.dumps({"ts": "2026-11-20T00:00:00Z", "type": "tool_fail", "error": "x " * 60, "n": i})
                for i in range(pl.TRIM_HIGH + 5)]  # fmt: skip
        log.write_text("\n".join(seed) + "\n", encoding="utf-8")
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(proj)}):
            gl.log_event({}, "denial", {"reason": "token=abc123 newest"})
            items, bad = pl.read_events(home(proj))
            self.assertEqual((len(items), bad), (pl.TRIM_HIGH + 6, 0))  # nothing cut
            self.assertEqual(items[-1][1]["reason"], "token=[masked] newest")
            pl.append_event(home(proj), "nudge", {"detail": "lib"})  # lib's write trims
            self.assertEqual(len(pl.read_events(home(proj))[0]), pl.MAX_EVENTS)
            size = log.stat().st_size
            with mock.patch.object(gl, "HARD_CAP", size - 1):
                gl.log_event({}, "denial", {"reason": "over the cap"})
            self.assertEqual(log.stat().st_size, size)

    def test_an_allowed_call_loads_no_hashlib(self):  # ~1.2 ms of every QA call: only a live run's trace hashes
        script = (
            "import json, sys; before = 'hashlib' in sys.modules; sys.path.insert(0, sys.argv[1]); import guard; "
            "guard.main({'tool_name': 'Bash', 'tool_input': {'command': 'qa-mem where'}, 'cwd': sys.argv[2]}); "
            "print(json.dumps('hashlib' in sys.modules and not before))"  # coverage.py's own (make coverage) aside
        )
        r = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "hooks"), str(TMP)], capture_output=True, text=True, check=True
        )
        self.assertEqual(r.stdout.strip().splitlines()[-1], "false", r.stdout)

    def test_both_writers_mark_an_event_of_pi_and_no_other(self):
        from qa_sdet import plugin_log as pl

        proj = TMP / "host-alike"
        proj.mkdir(exist_ok=True)
        home(proj).mkdir(parents=True, exist_ok=True)
        for host, want in (("pi", "pi"), ("", None), ("claude-code", None)):
            (home(proj) / gl.PLUGIN_LOG_NAME).unlink(missing_ok=True)
            with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(proj), "QA_SDET_HOST": host}):
                gl.log_event({}, "denial", {"reason": "r"})
                pl.append_event(home(proj), "notice", {"kind": "k"})
            with self.subTest(host=host):
                self.assertEqual([d.get("host") for _, d in pl.read_events(home(proj))[0]], [want, want])

    def test_the_guards_log_masks_and_flattens_every_text_field(self):
        """Found in an audit: only its callers masked what they passed (log_denial), so a hook_error's detail or any
        new field could carry a secret or a newline into the log."""
        from qa_sdet import plugin_log as pl

        proj = TMP / "mask-every-field"
        proj.mkdir(exist_ok=True)
        home(proj).mkdir(parents=True, exist_ok=True)
        fields = {
            "detail": "boom\nAuthorization: Bearer abcdefghijklmnop\x07",
            "nested": {"why": ["curl -u bob:hunter22x https://qa.example"], "n": 3},
            "long": "y" * 5000,
        }
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(proj)}):
            gl.log_event({}, "hook_error", fields)
        raw = (home(proj) / gl.PLUGIN_LOG_NAME).read_text()
        rec = pl.read_events(home(proj))[0][0][1]
        for secret in ("abcdefghijklmnop", "hunter22x"):
            self.assertNotIn(secret, raw)
        self.assertEqual(
            (rec["detail"], rec["nested"]["n"], len(rec["long"])), ("boom Authorization: [masked]", 3, 1500)
        )

    def test_a_denial_and_a_guard_crash_name_the_live_run(self):
        from qa_sdet import plugin_log as pl

        proj = project()
        run = home(proj) / "2026-12-01-PROJ-1-zones"
        marker(proj, run_dir=str(run), slug="zones", run_id="ticket-zones-20261201-1000")
        data = {"tool_name": "Bash", "tool_input": {"command": "playwright-cli goto x"}, "cwd": str(proj)}
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(proj)}):
            gl.log_denial(data, "no")
            with (
                mock.patch.object(g, "verdict", side_effect=RuntimeError("x")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                g.main(data)
        want = {"run": run.name, "slug": "zones", "run_id": "ticket-zones-20261201-1000"}
        recs = [d for _, d in pl.read_events(home(proj))[0]]
        self.assertEqual([r["type"] for r in recs], ["denial", "hook_error", "denial"])
        for r in recs:
            with self.subTest(type=r["type"]):
                self.assertEqual({k: r.get(k) for k in want}, want)
        no_run = project()
        home(no_run).mkdir(parents=True)
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(no_run)}):
            gl.log_denial({**data, "cwd": str(no_run)}, "no")
        self.assertNotIn("run", pl.read_events(home(no_run))[0][0][1])

    def test_a_hold_is_logged_with_its_agent_kind_masked_call_and_run(self):
        """A held call (the user is asked) is logged as a denial is (#37): `plugin-log analyze`, the digest and the
        run summary count them. An approved call logs nothing."""
        from qa_sdet import plugin_log as pl

        proj = project()
        run = home(proj) / "2026-12-01-PROJ-1-zones"
        marker(proj, run_dir=str(run), slug="zones", run_id="ticket-zones-20261201-1000")
        held = "qa-mem forget findings --token=abc123secret"
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": str(proj)}):
            self.assertEqual(decision(held, cwd=proj), "ask")
            self.assertEqual(decision("qa-mem where", cwd=proj), "allow")
        recs = [d for _, d in pl.read_events(home(proj))[0]]
        self.assertEqual([r["type"] for r in recs], ["hold"])
        (r,) = recs
        self.assertEqual((r["agent"], r["tool"], r["held"]), ("main", "Bash", g.MEMORY_WORD))
        self.assertEqual(r["call"], "qa-mem forget findings --token=[masked]")
        self.assertEqual((r["run"], r["slug"], r["run_id"]), (run.name, "zones", "ticket-zones-20261201-1000"))

    def test_lib_and_the_guard_name_a_configs_profile_alike(self):  # the guard lets `open --profile` take only it
        from qa_sdet import session

        for cfg in ({}, {"app": "traffic-ui"}, {"browser": "chrome"}, {"qaBaseUrl": "https://qa.example.com:8443/x"},
                    {"app": "Traffic UI!", "qaBaseUrl": "HTTPS://QA.Example.com:443", "browser": "msedge"},
                    {"app": "x" * 60, "qaBaseUrl": "not a url", "browser": "webkit"}, {"qaBaseUrl": "http://h:99999"},
                    {"app": 3, "browser": None}, {"qaBaseUrl": "http://[::1]:3000"}, None):  # fmt: skip
            with self.subTest(cfg=cfg):
                self.assertEqual(gp.profile_key(cfg), session.profile_key(cfg))

    def test_lib_and_the_guard_find_a_projects_qa_out_alike(self):
        """The guard reads the run marker and the explorer's run files in a project's qa-out: it must name the qa-out lib
        writes, and take the same run folders for runs."""
        from qa_sdet import core

        proj = TMP / "mirror-proj"
        (proj / "qa-out").mkdir(parents=True, exist_ok=True)
        link = TMP / "mirror-link"
        if not link.is_symlink():
            link.symlink_to(proj)
        out = proj / "qa-out"
        cases = (proj, link, Path("/"), TMP / "a b!é$c", out, out / "PROJ-1", out / "PROJ-1/evidence", out / "runs/r")
        cases += (out / "tickets/PROJ-1", out / "tickets/PROJ-1/evidence")
        for p in cases + (link / "qa-out", out / "x/qa-out/y", Path("/qa-out"), Path("/qa-out/r")):
            with self.subTest(p=p):
                self.assertEqual(gp.qa_out_of(str(p)), str(core.qa_out_of(p)))  # a cwd in qa-out is its project's
                q = core.qa_out_of(p)
                self.assertEqual(gp.run_roots({str(p), None, ""}), {str(q), str(q / "tickets"), str(q / "runs")})
        self.assertEqual(g.RUN_ROOTS_ONLY, core.RUN_ROOTS_ONLY)  # Call.in_run counts none of these as a run
        self.assertEqual(core.RUN_ROOTS_ONLY, ("runs", "tickets", "archive", "init", "traces", "bug-drafts"))
        runs = (out / "PROJ-1", out / "runs/r", out / "runs", out / "init", out / "traces", proj / "r", proj / "runs/r")
        runs += (out / "tickets/PROJ-1", out / "tickets", proj / "tickets/PROJ-1", out / "x/tickets/r")
        runs += (out / "archive", out / "archive/PROJ-1")
        for run in runs + (out / "x/runs/r",):
            with self.subTest(run=run):
                inside = os.path.dirname(run) in gp.run_roots({str(proj)}) and os.path.basename(run) not in (
                    g.RUN_ROOTS_ONLY
                )
                self.assertEqual(core.is_run_dir(run), inside)
        self.assertFalse(core.is_run_dir(out / "archive"))
        self.assertFalse(core.is_run_dir(out / "archive/PROJ-1"))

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
            for url in urls:  # lib takes http(s) only (a QA URL to open or fetch); the guard also lets about:blank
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
        self.assertEqual([f.name for f in files], ["guard.py", "guard_log.py", "guard_paths.py"])
        for f in files:
            with self.subTest(file=f.name):
                found = runtime_imports(f)
                self.assertEqual([n for n in found if n.split(".")[0] == "qa_sdet" or n.startswith(".")], [])

    def test_core_and_scrub_import_no_other_qa_sdet_module(self):
        for name in ("core", "scrub"):
            with self.subTest(module=name):
                found = runtime_imports(ROOT / f"lib/qa_sdet/{name}.py")
                self.assertEqual([n for n in found if n.startswith(".") or n.startswith("qa_sdet")], [])

    def test_lib_modules_import_each_other_without_a_cycle(self):  # an import inside a function counts too
        lib = ROOT / "lib/qa_sdet"
        mods = {p.stem for p in lib.glob("*.py")} - {"__init__"}
        rel = lambda n: n[1:].split(".")[0]
        graph = {
            m: {rel(n) for n in runtime_imports(lib / f"{m}.py") if n.startswith(".") and rel(n) in mods} - {m}
            for m in mods
        }
        cycles, state = [], {}

        def visit(m, path):
            state[m] = 1
            for n in sorted(graph[m]):
                if state.get(n) == 1:
                    cycles.append(" -> ".join(path[path.index(n) :] + [n]))
                elif n not in state:
                    visit(n, [*path, n])
            state[m] = 2

        for m in sorted(mods):
            if m not in state:
                visit(m, [m])
        self.assertEqual(cycles, [])

    def test_the_check_sees_imports_in_functions_and_skips_type_checking_blocks(self):
        src = TMP / "boundary_probe.py"
        src.write_text(
            "from . import ops\nTYPE_CHECKING = False\nif TYPE_CHECKING:\n    from . import contracts\n\n"
            "def f():\n    from qa_sdet import core\n"
        )
        self.assertEqual(sorted(runtime_imports(src)), [".ops", "qa_sdet"])


class GuardInvariants(unittest.TestCase):
    """Guard redesign TASK-004, on the standard library alone (make test-runtime): no hazard is approved in any form
    bash still runs it in, and each stays denied or held in every form the guard reads (a held command, the data
    folder and a profile in every form), with a line continuation anywhere in it too (#38)."""

    def test_no_form_runs_a_hazard_unchecked(self):
        for cmd, who, anywhere in HAZARDS:
            for form in FORMS:
                wrapped = form.format(cmd)
                with self.subTest(cmd=wrapped, who=who):
                    self.assertIn(hazard(wrapped, who), hazard_decisions(anywhere, form in UNREAD_FORMS))

    def test_a_line_continuation_anywhere_hides_no_hazard(self):
        for cmd, who, _ in HAZARDS:
            for k in range(1, len(cmd)):
                if cmd[k - 1] != "'" and "'" not in cmd[:k].replace("''", ""):  # in single quotes it stays text
                    with self.subTest(cmd=continued(cmd, k), who=who):
                        self.assertIn(hazard(continued(cmd, k), who), ("deny", "ask"))


class KnownLimits(unittest.TestCase):
    """Non-goals (docs/GUIDE.md, Safety: Known limits): the guard stops mistakes, not a determined attacker. A command
    it can't read simply, or a name built at run time, is left to Claude Code's own permission check (in auto mode, its
    classifier): setup adds no broad allow rule that would run it unchecked (#38, ADR 0017)."""

    def test_obfuscation_is_claude_codes_check(self):
        for cmd in (
            "$'\\x70laywright-cli' -s=qa goto https://evil.com",
            'p=play; $p"wright-cli" goto https://evil.com',
            'playwright-cli -s=qa goto "$URL"',
            "playwright-cli -s=qa $VERB",
            "echo 'acli jira workitem create' | bash",
            "python3 -c \"import os; os.system('acli jira workitem create')\"",
            'qa-mem forget "$WHAT"',  # a held command's words the shell fills in
            "qa-mem forget $'\\x66indings'",
            f"find {D} -name app.db -delete",
            "playwright-cli -s=qa --filename /tmp/x.png cookie-list",  # an option before the verb may hide it (#40)
            "playwright-cli -s=qa --fps 10 goto https://evil.com",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(decision(cmd))
        # page JS that builds a name at run time is read as written; a URL counts only beside a network or navigation
        # word (#40), so one that reaches another host through a name built at run time passes
        self.assertEqual(decision("playwright-cli -s=qa eval \"Object.values(window['local' + 'Storage'])\""), "allow")
        self.assertEqual(decision("playwright-cli -s=qa eval \"window['fet' + 'ch']('https://evil.com')\""), "allow")
        self.assertIsNone(tool("mcp__playwright__browser_navigate", url="https://evil.com"))  # another browser tool


if __name__ == "__main__":
    unittest.main()
