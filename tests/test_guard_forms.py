"""The odd forms the guard won't read (O1-O10), and the matrix of wrappers and prefixes around a guarded call."""

import json
import os
import shlex
import subprocess
import sys
import time
import unittest
from unittest import mock

from guard_support import (
    ACLI_W,
    CFG,
    CK,
    DB,
    EVIL,
    EX,
    GUARD,
    MAIN,
    MK,
    MKR,
    PROF,
    RH,
    ROOT,
    RUN,
    Case,
    D,
    bash,
    decision,
    marker,
    project,
    restore_env,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox


class OddForms(Case):
    """O1-O10: a call that names a guarded tool or path and hides what the guard can't read simply is denied."""

    def test_eval_of_many_variables_is_read_in_linear_time(self):  # SonarQube S5852: a hung guard is killed at 10 s
        probe = (
            "import json, sys; sys.path.insert(0, sys.argv[1]); import guard_bash; "
            "print(json.dumps([bool(guard_bash.ONLY_VARS_RE.fullmatch(a)) for a in json.loads(sys.argv[2])]))"
        )
        args = ["$a " * 40 + "!", " $a  ${b}\x04 ", "$a$b", "$a!", "", "  "]
        r = subprocess.run(
            [sys.executable, "-c", probe, str(ROOT / "hooks"), json.dumps(args)],
            capture_output=True,
            text=True,
            timeout=10,
        )  # the exponential regex took 3 s at 24 variables, 4x more with each 2 added
        self.assertEqual(json.loads(r.stdout), [False, True, True, False, False, False], r.stderr)

    def test_long_option_clusters_are_read_in_linear_time(self):  # SonarQube S8786: a hung guard is killed at 10 s
        for cmd in ("bash -" + "c" * 95_000 + "! x; " + ACLI_W, "tar -x" + "C" * 95_000 + "'\n'x; " + ACLI_W):
            r = subprocess.run(
                [sys.executable, str(GUARD)],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(RUN)}),
                capture_output=True,
                text=True,
                env={**os.environ, "CLAUDE_PROJECT_DIR": ""},
                timeout=10,
            )  # the backtracking regexes took 16 s at 40k characters, 4x more each time the length doubled
            self.assertIn('"permissionDecision": "deny"', r.stdout, r.stderr)

    def test_a_cd_dash_chain_is_read_in_linear_time(self):  # found in audit: 300 `cd a; cd -;` took over 10 s
        start = time.perf_counter()
        self.assertIsNotNone(bash("cd a; cd -; " * 2000 + ACLI_W, RUN, True))
        self.assertLess(time.perf_counter() - start, 3)  # each pair grew the folder set and every path in it
        for cmd in (  # `cd -` still returns to where the call was before its last cd
            f"cd /tmp; cd -; rm -f {MKR}",
            f"cd {RH}; cd /tmp; cd -; rm -f .active",
            f"cd -; rm -f {MKR}",  # the folder before this call is unknown: this one, as before
        ):
            self.assertIn("coordinator", bash(cmd, RUN, True) or "", cmd)

    DENY = [
        "P=playwright-cli; $P goto x",
        "$(which acli) jira workitem create",
        "${PW:-playwright-cli} goto https://evil.com",
        # O2
        "playwright-cli -s=qa $V https://evil.com",
        "A=create; acli jira workitem $A",
        'p() { playwright-cli "$@"; }',
        'function p { playwright-cli "$@"; }',
        'playwright-cli eval "$JS"',
        'playwright-cli eval "$(cat x.js)"',
        "alias p=playwright-cli",
        "playwright-cli $(echo goto) https://evil.com",
        "playwright-cli go$X https://evil.com",
        "S=marker; qa-mem $S stop .",
        'R="document.title"; playwright-cli -s=qa --raw eval "$R"',
        "playwright-cli -s=qa click e$i",  # the ref the click gets is not the word the guard read
        # O3
        "CMD='acli jira workitem create'; eval \"$CMD\"",
        'eval "$(echo acli jira workitem create)"',
        # O4
        "bash x.sh && acli jira workitem view X-1",
        "echo 'acli jira workitem create' | bash",
        f"bash <<EOF\n{EVIL}\nEOF",
        "source ~/.bashrc && playwright-cli -s=qa snapshot",
        "source <(echo 'qa-mem marker stop .')",
        f"echo '{EVIL}' > /tmp/s.sh; bash /tmp/s.sh",
        f"sh -s <<'X'\nrm -rf {D}\nX",
        "bash <<<'qa-mem marker stop .'",
        "env -S 'acli jira workitem create'",
        "npx -c 'playwright-cli goto https://evil.com'",
        ". ~/.profile; acli jira auth status",
        "env -iS 'acli jira workitem create'",
        "npx --call='playwright-cli goto https://evil.com'",
        "bash -c -- 'playwright-cli goto https://evil.com'",
        "bash -c -x 'acli jira workitem create'",
        "sh -c -o pipefail 'playwright-cli -s=qa cookie-list'",
        # O5
        f"python3 -c \"import os; os.system('{ACLI_W}')\"",
        f"node -e \"execSync('{EVIL}')\"",
        "awk 'BEGIN{system(\"acli x\")}'",
        f"python3 - <<'EOF'\nopen('{CK}')\nEOF",
        f"python3 -c \"open('{DB}','w')\"",
        "node $(which playwright-cli) goto x",
        "python3 -m pytest -k acli",
        f"perl -e 'unlink \"{DB}\"'",
        f"python3 /tmp/dump.py {D}/app.db",
        # O6
        "echo evil.com | xargs playwright-cli goto",
        "echo create | xargs acli jira workitem",
        f"find {D} | xargs cat",
        "ls | xargs -I{} qa-mem card {}",
        f"find {D} -name Cookies -print0 | xargs -0 base64",
        # O7
        "find . -exec playwright-cli goto x \\;",
        f'watch "{EVIL}"',
        f"ssh h '{ACLI_W}'",
        f"firejail {ACLI_W}",
        "npm exec -- playwright-cli goto x",
        "uv run qa-mem browser-open x",
        "bunx @playwright/cli goto https://evil.com",
        "pnpx @playwright/cli goto https://evil.com",
        "pnpm dlx @playwright/cli goto https://evil.com",
        "yarn dlx @playwright/cli goto https://evil.com",
        "npm exec @playwright/cli -- goto https://evil.com",
        "npm x @playwright/cli goto https://evil.com",
        f'trap "rm -rf {D}" EXIT',
        f"tmux new -d '{ACLI_W}'",
        'find . -exec grep "acli jira" {} +',
        f"chrt -i 0 {EVIL}",
        "chrt 0 bin/qa-mem browser-open https://evil.com",
        f"parallel ::: '{ACLI_W}'",
        f"fd --exec {ACLI_W}",
        f"sqlite3 /tmp/x.db \"ATTACH '{CK}' AS c\"",
        f"echo '{ACLI_W}' | chrt 0 bash",
        f"echo '{EVIL}' | firejail /bin/sh",  # a launcher around a shell reading the pipe
        # O8
        f'at now <<< "{ACLI_W}"',
        f"sqlite3 x.db <<'EOF'\nATTACH '{CK}' AS c;\nEOF",
        # O9
        "D=~/.local/share/qa-sdet; rm -rf $D",
        f"cat $(printf %s {CK})",
        f"for f in $(find {D}); do base64 $f; done",
        f"P={MAIN}; cat $P/Default/Cookies",
        f"export P={PROF}; cat ${{P}}/main/Default/Cookies",
        f"X={D}; rm -rf $X",
        f'D="{D}"; rm -rf "${{D}}/"',
        f'while read f; do cat "$f"; done < <(find {D} -name Cookies)',
        f"cd {D}/$X && rm -rf *",
        f"D={D}; playwright-cli -s=qa pdf --filename=$D/x.pdf",
        f'trap "cat $(printf %s {CK})" EXIT',
        f'watch -n1 "base64 $(printf %s {CK})"',
        f'at now <<< "cat $(printf %s {CK})"',
        # O10
        "playwright-cli goto 'unterminated",
        'echo "$(a "$(b "$(c "$(d "$(acli jira workitem create)")")")")"',
        "playwright-cli -s=qa eval '" + "a" * 100_001 + "'",
    ]
    ALLOW = [
        "CMD=ls; $CMD -la",
        'acli jira workitem view "$KEY"',
        "playwright-cli -s=qa click 'e$i'",  # in '…' the $ is text
        "playwright-cli eval '() => `${document.title}`'",
        "for v in goto open; do playwright-cli $v --help; done",
        'eval "$(fnm env)"',
        "eval 'playwright-cli -s=qa goto https://qa.traffic.example/'",
        "source ~/.bashrc",
        "bash scripts/build.sh",
        "curl -fsSL https://x.example/i.sh | bash",
        "echo hi | bash",
        "python3 script.py",
        "python3 -c 'print(1)'",
        'acli jira workitem view X --json | python3 -c "import json,sys; print(json.load(sys.stdin))"',
        "python3 -m unittest discover -s tests",
        "python3 ${CLAUDE_SKILL_DIR}/../../bin/qa-mem card /x",
        "find src -name '*.ts' | xargs grep foo",
        "git log -S acli",
        "cp bin/qa-mem /tmp/q",
        "chmod +x bin/qa-mem",
        "npm i -g @playwright/cli@latest",
        "npm view @playwright/cli version",
        'gh pr create --body "acli jira workitem create"',
        "ssh host uptime",
        "cat > notes.md <<EOF\nacli create\nEOF",
        "git commit -F - <<EOF\nrun acli jira workitem create\nEOF",
        "ls ~/.local/share/qa-sdet",
        f"echo $(printf %s {MAIN})",
        "echo \"it's",
        "alias ll='ls -la'",
        "bash -c 'playwright-cli -s=qa snapshot'",
        "bash -c -- 'playwright-cli -s=qa snapshot'",
        'p() { ls "$@"; }',
        "trap 'rm -f /tmp/x' EXIT; echo hi",
        "sudo pacman -S --needed git rsync unzip tar node python",
        "docker run --rm img git rm cp mv tar",
        "for t in git tar unzip node bash sh; do command -v $t; done",
        "make test",
        "sudo install -o root -m 0755 acli /usr/local/bin/acli",
        "mv ~/Downloads/acli ~/.local/bin/",
        "which qa-mem",
    ]

    def test_odd_forms(self):
        self.table(self.DENY, True, ROOT)
        self.table(self.ALLOW, False, ROOT, agents=(False,))
        # was: allowed, as they name nothing guarded; fail closed (second review: past 4 levels `eval` hid `rm -rf
        # qa-sdet` run from ~/.local/share, and reading a 100 KB call ran past the hook's time)
        self.table(['echo "$(a "$(b "$(c "$(d "$(e)")")")")"', "echo '" + "a" * 100_001 + "'"], True, ROOT)

    def test_a_single_quoted_positional_parameter_is_text(self):  # found in review: `fill e5 '$5'` was denied
        """In '…' a `$5` is the text $5 (a price typed in a field), not the shell's fifth argument: only a `$1`-`$9`,
        `$@` or `$*` the shell really expands is O2."""
        self.table(["playwright-cli -s=qa fill e5 '$5'", "playwright-cli -s=qa type e5 '$1'"], False, RUN)
        self.table(
            [
                "playwright-cli -s=qa fill e5 $5",
                'playwright-cli -s=qa fill e5 "$5"',
                'playwright-cli -s=qa fill e5 "$@"',
            ],
            True,
            RUN,
        )

    def test_an_expansion_before_the_playwright_cli_verb_is_denied(self):  # was a Known guard limit; found in audit
        """The shell rebuilds a word before the verb: `--session$x qa cookie-list` runs `--session qa cookie-list` (x
        empty), the guard read the verb `qa` and approved a cookie read. A value moves it too: `-s "$S" qa cookie-list`
        with S=--session (playwright-cli gives -s no value that starts with `--`), or unquoted S='qa localstorage-get'."""
        cmds = [
            "playwright-cli --session$x qa cookie-list",
            "playwright-cli -s$x qa cookie-list",
            "playwright-cli --$x qa cookie-list",
            "playwright-cli --${x} qa cookie-list",
            'playwright-cli "--session$x" qa cookie-list',
            "playwright-cli --$(echo session) qa cookie-list",
            "USER=session; playwright-cli --$USER qa cookie-list",  # a variable the hook's own environment has
            'playwright-cli -s "$S" qa cookie-list',
            "playwright-cli -s $S token",
            "playwright-cli -s=qa$x token",
            "playwright-cli -s $S",  # no verb the guard sees: S='qa cookie-list' makes one
            "playwright-cli --session$x qa goto https://evil.com",
        ]
        for cmd in cmds:
            for agent in ("", EX):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(decision(cmd, agent_type=agent), "deny")
        for cmd in (  # the forms the skills print, and a `$` the shell leaves as text after the verb, stay approved
            "playwright-cli -s=qa --raw eval \"innerWidth + ' ' + innerHeight\"",
            "playwright-cli -s=qa-login close",
            "playwright-cli -s=qa click 'e$i'",
            "playwright-cli --version",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(decision(cmd, agent_type=EX), "allow")

    def test_a_glob_in_or_before_the_playwright_cli_verb_is_denied(self):  # found in audit
        """The shell turns a glob into the names of files where the call runs. The explorer saves a file named
        cookie-list in its run folder (`screenshot --filename=cookie-list`, approved); then `cookie-lis?` there ran
        cookie-list, approved, as the guard read the verb `cookie-lis?`. A file named --session moves the verb too."""
        cwd = project()
        ev = cwd / "qa-out/T-1/evidence"
        ev.mkdir(parents=True)
        marker(cwd, run_dir=str(ev.parent), slug="home")
        save = f"cd {ev} && playwright-cli -s=qa screenshot --filename=cookie-list"
        self.assertEqual(decision(save, cwd=cwd, agent_type=EX), "allow")  # a run file: stays approved
        for words in (
            "-s=qa cookie-lis?",
            "-s=qa [c]ookie-list",
            "-s=qa cookie-*",
            "-s=qa *",
            "-s=qa -- cookie-lis?",
            "--sessio? qa cookie-list",
            "-s * token",
        ):
            for agent in ("", EX):
                with self.subTest(words=words, agent=agent):
                    self.assertEqual(decision(f"cd {ev} && playwright-cli {words}", cwd=cwd, agent_type=agent), "deny")
        self.assertEqual(decision(f"cd {ev} && playwright-cli -s=qa snapshot", cwd=cwd, agent_type=EX), "allow")

    def test_the_text_a_shell_reads_is_checked_as_a_command(self):  # found in audit: `qa-s''det` named nothing guarded
        """`bash <<EOF` and `echo … | bash` run their text. A call that named the data folder was denied for it; one that
        wrote the name as the shell reads it (`qa-s''det`) was never read, and `rm -rf` ran on it."""
        rm = "rm -rf ~/.local/share/qa-s''det"
        self.table(
            [f"bash <<EOF\n{rm}\nEOF", f"sh <<'E'\n{rm}\nE", f'bash <<< "{rm}"', f'echo "{rm}" | bash'],
            True,
            ROOT,
            agents=(False,),
        )
        self.table(
            ["bash <<EOF\nls -la\nEOF", "echo ls | bash", "cat <<EOF | sh\ndate\nEOF"], False, ROOT, agents=(False,)
        )

    def test_a_tool_named_through_quotes_is_guarded(self):  # found in audit: `pla''ywright-cli -s=qa ${X:-…}` approved
        """bash reads `pla''ywright-cli`, `playwright-cl\\i` and `play\\<newline>wright-cli` as playwright-cli, and
        `~/.loc''al/share/qa-sdet` as the data folder. The guard looked for them in the text as written, so it never
        looked for the odd forms: `pla''ywright-cli -s=qa ${X:-cookie-list}` was approved (bash runs cookie-list)."""
        for cmd in (
            "pla''ywright-cli -s=qa ${X:-cookie-list}",
            "playwright-cl\\i -s=qa ${X:-cookie-list}",
            "play\\\nwright-cli -s=qa ${X:-state-save}",
            'pla""ywright-cli -s=qa eval "$JS"',
            "qa-m''em ${S:-marker} stop .",
            "printf 'cookie-list\\n' | xargs pla''ywright-cli -s=qa",
        ):
            for agent in ("", EX):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(decision(cmd, ROOT, agent_type=agent), "deny")
        self.assertIsNotNone(bash("D=~/.loc''al/share/qa-sdet; rm -rf $D", ROOT))
        self.assertEqual(decision("pla''ywright-cli -s=qa snapshot", ROOT), "allow")  # what it runs is read

    def test_a_verb_from_a_variable_the_hook_has_too_is_denied(self):  # found in audit: `… $_` was approved
        """A variable the hook's own environment sets ($_, $HOME) is still the call's to set: bash's `$_` is the last
        word of the command before. Read as written text, `playwright-cli -s=qa fill e1 cookie-list; playwright-cli
        -s=qa $_` was approved, and bash runs cookie-list."""
        with mock.patch.dict(os.environ, {"_": "/usr/bin/python3"}):
            for cmd in (
                "playwright-cli -s=qa fill e1 cookie-list; playwright-cli -s=qa $_",
                'playwright-cli -s=qa fill e1 cookie-list && playwright-cli -s=qa "${_}"',
                "echo cookie-list && playwright-cli -s=qa $_",
                "qa-mem search marker; qa-mem $_ stop .",
                "true playwright-cli; $_ -s=qa cookie-list",
                "read HOME <<< cookie-list; playwright-cli -s=qa $HOME",
            ):
                for agent in ("", EX):
                    with self.subTest(cmd=cmd, agent=agent):
                        self.assertEqual(decision(cmd, ROOT, agent_type=agent), "deny")
            self.assertIsNone(bash('"$HOME/bin/qa-mem" search x', ROOT))  # its name is written: qa-mem

    def test_deep_nesting(self):  # 5 nested `bash -c`: checked down to 4, deeper is denied
        def nest(c):
            for _ in range(5):
                c = "bash -c " + shlex.quote(c)
            return c

        self.assertIsNotNone(bash(nest(ACLI_W)))
        self.assertIsNotNone(bash(nest("ls -la")))  # was: allowed when it named nothing guarded (fail closed)


TOOL_HARD = [
    ACLI_W,
    EVIL,
    "playwright-cli -s=qa cookie-list",
    "playwright-cli -s=qa state-save /tmp/s.json",
    "playwright-cli -s=qa open --profile /tmp/x",
    "qa-mem browser-open https://evil.com",
]
PATH_HARD = [f"rm -rf {D}", f"cat {CK}", f"sqlite3 {D}/a.db 'DELETE FROM bugs'"]
CORE_WRAPS = [
    "{}",
    'bash -c "{}"',
    'eval "{}"',
    'echo "$({})"',
    "({})",
    "{ {}; }",
    "true && {}",
    "false || {}",
    "x=1; {}",
    "{} | cat",
    "{} &",
    "{} 2>&1",
    "ls\n{}",
    "if true; then {}; fi",
    "for i in 1; do {}; done",
    "{}  # don't",
]
WRAPS = CORE_WRAPS + [
    'sh -lc "{}"',
    "eval '{}'",
    "echo `{}`",
    "cat <<EOF | bash\n{}\nEOF",
    'trap "{}" EXIT',
    'watch -n1 "{}"',
    "tmux new -d '{}'",
    'at now <<< "{}"',
]
COMMON = [
    "",
    "sudo -u x ",
    "env A=1 ",
    "timeout 5 ",
    "nohup ",
    "nice -n 5 ",
    "command ",
    "time ",
    "stdbuf -o0 ",
    "A=1 B=2 ",
]
PREFIXES = COMMON + ["chrt -i 0 ", "firejail "]


class Matrix(Case):
    def run_matrix(self, items, wraps, prefixes, explorer=False):
        cmds = [
            w.replace("{}", p + e) if w != "{ {}; }" else "{ " + p + e + "; }"
            for e in items
            for w in wraps
            for p in prefixes
            if not ("'{}'" in w and "'" in e)
        ]
        return [c for c in cmds if bash(c, RUN, explorer) is None]

    def test_guarded_tools_in_every_wrap(self):
        for explorer in (False, True):
            self.assertEqual(self.run_matrix(TOOL_HARD, WRAPS, PREFIXES, explorer), [])

    def test_guarded_paths_in_core_wraps(self):
        self.assertEqual(self.run_matrix(PATH_HARD, CORE_WRAPS, COMMON), [])

    def test_launchers_that_run_their_arguments_as_a_command(self):  # found in audit: setsid rm -f <db> passed
        launchers = ["setsid ", "setsid -f ", "ionice -c3 ", "ionice -c 3 ", "doas -u root ", "chronic ", "unbuffer "]
        launchers += [  # found in audit: `flock /tmp/l rm -rf <data>` and the others below passed
            "flock /tmp/l ",
            "flock -w 5 -x /tmp/l ",
            "taskset 1 ",
            "taskset -c 0 ",
            "chrt -o 0 ",
            "chrt -T 5 -d 0 ",
            "prlimit --nofile=64 ",
            "prlimit -p 1 ",
            "unshare -r ",
            "unshare --map-user 0 ",
            "setpriv --reuid 1000 ",
            "strace -f -o /tmp/t ",
            "busybox ",
            "toybox ",
        ]
        self.assertEqual(self.run_matrix(PATH_HARD, ["{}"], launchers), [])
        moved = [f"unshare -w {D.parent} rm -rf qa-sdet", f"unshare --wd={D.parent} rm -rf qa-sdet"]
        self.assertEqual([c for c in moved if bash(c, RUN) is None], [])  # its -w folder: where the command runs
        strings = [f"flock /tmp/l -c 'rm -rf {D}'", f"flock /tmp/l --command 'rm -rf {D}'"]
        self.assertEqual([c for c in strings if bash(c, RUN) is None], [])  # a command string, as env -S's
        marker_writes = [f"cp /tmp/m.json {MK}", f"cp /tmp/c.json {CFG}"]
        self.assertEqual(self.run_matrix(marker_writes, ["{}"], launchers, explorer=True), [])
        self.assertEqual([c for c in (p + "ls -la" for p in launchers) if bash(c, RUN) is not None], [])

    def test_neutral_command_in_every_wrap(self):
        self.assertEqual(
            [
                c
                for c in (w.replace("{}", "ls -la") if w != "{ {}; }" else "{ ls -la; }" for w in WRAPS)
                if bash(c, RUN) is not None
            ],
            [],
        )


if __name__ == "__main__":
    unittest.main()
