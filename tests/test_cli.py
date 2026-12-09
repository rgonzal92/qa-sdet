"""The qa-mem command line: usage, error messages, and the bin/qa-mem launcher."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base, cli, cli_mod, core

from qa_sdet import run_folder, usage


class Cli(Base):
    """Usage, help and the error messages of the commands."""

    def test_version_prints_the_plugins_version(self):
        """A work agent once had to read the plugin manifest: qa-mem had no way to say its own version."""
        want = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
        self.assertEqual(cli("--version"), (0, want + "\n", ""))
        self.assertIn("qa-mem --version", cli()[1])

    def test_every_command_answers_help_and_bad_options_with_usage(self):
        code, out, _ = cli()
        self.assertEqual(code, 2)
        for name in usage.COMMANDS:
            self.assertIn(f"  qa-mem {name}", out)
        for flag in ("--help", "-h", "help"):
            code, out, err = cli(flag)
            self.assertEqual((code, err), (0, ""), flag)
            self.assertIn("usage: qa-mem", out)
        self.assertEqual(cli("nope")[0], 2)
        for name in usage.COMMANDS:
            for args in (["--help"], ["-h"], ["x", "--help"]):
                code, out, err = cli(name, *args)
                self.assertEqual((code, err), (0, ""), (name, args, out, err))
                self.assertIn(f"usage: qa-mem {name}", out, (name, args))
            code, out, err = cli(name, "--bogus")
            self.assertEqual(code, 2, (name, out, err))
            self.assertIn(f"usage: qa-mem {name}", err, name)
        self.assertEqual(cli("stale", "--help")[0], 0)
        con = core.connect()
        self.addCleanup(con.close)
        self.assertIsNone(core.meta(con, "build"))  # was: the build became "--help"
        self.assertEqual(cli("doctor", "now")[0], 2)
        self.assertEqual(cli("hash", "/form", "shows", "--", "instead")[0], 0)  # a symptom may hold "--"
        self.assertEqual(cli("hash", "/form", "-h")[0], 0)
        self.assertEqual(cli("rundir", str(self.proj), "--label", "--flag-test")[0], 0)
        self.assertEqual(cli("rundir", str(self.proj), "--label", "-h")[0], 0)
        self.assertEqual(cli("code", "--repos")[0], 0)

    def test_a_value_out_of_range_is_refused_never_replaced(self):
        """Issue #208: `history --builds 0` ran as 5, `hotspots --top 0` as 10, `patterns --min-pages 1` as 2, `signals
        --status ''` as ACTIVE, `stale --` set the build to "--", an impossible `--since` date gave an empty window, and
        `ingest` by hand of a folder that does not exist said "nothing pending". Each is a usage error now, exit 2, as
        `gaps --top 0` and `plugin-log show --limit 0` were."""
        for argv in (
            ("history", "--builds", "0"),
            ("hotspots", "--top", "0"),
            ("patterns", "--min-pages", "1"),
            ("patterns", "--min-pages", "0"),
            ("signals", "--status", ""),
            ("stale", "--"),
            ("stale", "--", "--"),
            ("plugin-log", "export", "--since", "2026-13-45", "--preview", "--project", str(self.proj)),
            ("plugin-log", "analyze", "--since", "2026-02-30T10:00", "--project", str(self.proj)),
            ("ingest", str(self.proj / "nonexistent/qa-out")),
        ):
            code, out, err = cli(*argv)
            self.assertEqual(code, 2, (argv, out, err))
            self.assertIn("qa-mem: ", err, argv)
        con = core.connect()
        self.addCleanup(con.close)
        self.assertIsNone(core.meta(con, "build"))
        for argv in (
            ("history", "--builds", "1"),
            ("hotspots", "--top", "1"),
            ("patterns", "--min-pages", "2"),
            ("signals", "--status", "all"),
            ("plugin-log", "export", "--since", "2026-12-01", "--preview", "--project", str(self.proj)),
        ):
            self.assertEqual(cli(*argv)[0], 0, argv)

    def test_the_hooks_ingest_of_a_missing_folder_stays_silent(self):
        """The hook's call names `$CLAUDE_PROJECT_DIR/qa-out`, which may not exist: it is the hook's, never an error."""
        hook = {"hook_event_name": "Stop", "stop_hook_active": False}
        with mock.patch.object(cli_mod, "hook_input", return_value=hook):
            self.assertEqual(cli("ingest", ".", str(self.proj / "nonexistent/qa-out")), (0, "", ""))

    def test_one_dispatch_path_and_one_option_check(self):  # no command is routed or checked in a branch of its own
        import ast
        import inspect

        main = ast.parse(inspect.getsource(cli_mod._main))
        named = {
            c.value
            for n in ast.walk(main)
            if isinstance(n, ast.Compare)
            for c in [n.left, *n.comparators]
            if isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value in usage.COMMANDS
        }
        self.assertEqual(named, set(), "commands routed in cli._main itself")
        self.assertEqual(usage.check_options("stale", ["--bogus"]), "unknown option --bogus")
        self.assertIsNone(usage.check_options("hash", ["/form", "--", "x"]))  # a symptom may hold --
        self.assertIsNone(usage.check_options("rundir", ["p", "--label", "--flag-test"]))  # an option's value
        for args in (["--session"], ["--session=other"], ["a", "b"], ["--bogus"]):
            self.assertEqual(cli("browser-open", *args)[0], 2, args)

    def test_doctor_json_exit_codes_and_no_cli_error_for_setup_gaps(self):
        """Setup gaps are doctor's answer, not a qa-mem failure: they stay out of the plugin log (was: a cli_error each
        run). Bad arguments are still usage errors."""
        from qa_sdet import doctor

        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        (self.proj / "qa-out").mkdir()  # a project whose plugin log takes events
        self.config(app="x")
        with mock.patch("shutil.which", lambda *a, **k: None):
            code, out, _ = cli("doctor", "--json")
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))
        self.assertFalse((self.proj / "qa-out/plugin-log.jsonl").exists())
        for args in (["now"], ["--bogus"], ["--json", "now"], ["--json=yes"]):
            code, _, err = cli("doctor", *args)
            self.assertEqual(code, 2, args)
            self.assertIn("usage: qa-mem doctor [--json]", err, args)
        clean = doctor.DoctorReport([doctor.Check("python", "runtime", "ok", "python 3.x")], 12.0)
        with mock.patch.object(doctor, "run_checks", return_value=clean):
            code, out, _ = cli("doctor")
            self.assertEqual((code, out), (0, "ok   python 3.x\nsummary: 1 ok, 0 to fix, 0 notes (12 ms)\n"))
            code, out, _ = cli("doctor", "--json")
            self.assertEqual((code, json.loads(out)["checks"][0]["severity"]), (0, "ok"))

    def test_the_retired_commands_are_unknown(self):  # 0.37: signals-triage (finish prints it), migrate-folders
        for cmd in ("signals-triage", "migrate-folders"):
            code, _, err = cli(cmd, "x")
            self.assertEqual(code, 2, cmd)
            self.assertIn("unknown command", err)

    def test_rundir_usage_names_one_key(self):  # one folder per ticket: the usage must not invite K1,K2
        self.assertEqual(
            usage.COMMANDS["rundir"],
            "<project-dir> (--keys KEY [--title <text>] [--rename] | --route <route> [--prefix plan-] | --label <text> "
            "[--prefix plan-]) [--init-explore [--title <text>] [--objective <text>] [--target <route>]...]",
        )
        self.config(jiraKeyPrefix="PROJ")
        code, out, _ = cli("rundir", str(self.proj), "--keys", "7")
        self.assertEqual((code, Path(out.strip()).name), (0, "PROJ-7"))
        code, _, err = cli("rundir", str(self.proj), "--label", "x", "--prefix", "plan-", "--keys", "1,2")
        self.assertEqual(code, 2)
        self.assertIn("usage: qa-mem rundir", err)
        code, _, err = cli("prep", "NOT_A_DIR", "PROJ-1")
        self.assertEqual(code, 2)
        self.assertIn("first argument is the project directory", err)

    def test_ingest_of_a_bad_file_is_a_message(self):
        code, _, err = cli("ingest", str(self.t / "missing.json"))
        self.assertEqual(code, 2)
        self.assertIn("can't save", err)
        (self.t / "r.json").write_text("{}")
        code, _, err = cli("ingest", str(self.t / "r.json"))
        self.assertEqual((code, "run_id" in err), (2, True))

    def test_body_check_refuses_a_credential_calls_body(self):
        """A sign-in, token or profile call's answer carries credentials: `body-check <#>` stores and prints none of
        it, whether the path says so or the GraphQL operation `body-check --all` recorded does."""
        d = self.rundir()
        run_folder.browser_file(d, "form", "requests").write_text(
            "1. [GET] http://localhost:8765/api/users/me => [200] OK\n"
            "2. [POST] http://localhost:8765/api/auth/token => [200] OK\n"
            "3. [POST] http://localhost:8765/graphql => [200] OK\n"
            "4. [GET] http://localhost:8765/api/zones => [200] OK\n"
        )
        run_folder.browser_file(d, "form", "bodies").write_text(json.dumps({"ops": {"3": "WhoAmI"}}))
        before = run_folder.browser_file(d, "form", "bodies").read_text()
        for n in "123":
            code, out, err = cli("body-check", str(d), "--slug", "form", n, stdin='{"name": "body-of-the-user"}')
            self.assertEqual(code, 2, (n, out, err))
            self.assertIn("a credential call's body is never read", err)
            self.assertNotIn("body-of-the-user", out + err)
            self.assertEqual(run_folder.browser_file(d, "form", "bodies").read_text(), before)
        code, out, _ = cli("body-check", str(d), "--slug", "form", "4", stdin='{"zones": []}')
        self.assertEqual(code, 0, out)
        self.assertIn("nothing suspicious", out)

    def test_each_command_that_takes_a_run_folder_refuses_a_plain_folder(self):
        """One rule (run_folder.require_dir) for every command: a folder outside qa-out is no run folder, even one
        holding a data folder (body-check and dup-check asked only for that; audit-bugs took any folder)."""
        for sub in ("x", "plain/.data", "plain/bugs"):
            (self.t / sub).mkdir(parents=True)
        given, proj = f"{self.t}/x/../plain", str(self.proj)  # as typed: report named the resolved path
        table = [
            ("dispatch", given, "--route", "/x"),
            ("teardown", proj, given, "form"),
            ("report", given),
            ("report", given, "--handoff"),
            ("audit-bugs", given),
            ("dup-check", given, "--all"),
            ("dup-check", given, "BUG-1", "--search", "zone ceiling"),
            ("dup-check", given, "BUG-1", "--assess", "related_distinct"),
            ("dup-check", given, "BUG-1"),
            ("body-check", given, "--slug", "form", "--all"),
            ("body-check", given, "--slug", "form", "1"),
            ("case", given, "--slug", "form", "TC-1", "PASS", "--note", "Saved"),
            ("record", given, "--slug", "form", "{}"),
            ("finish", given, "--slug", "form"),
            ("run-cases", given, "--slug", "form", "--steps", "{}"),
            ("plan-find", proj, "--run", given),
            ("bug-context", proj, "--run", given, "--bug", "BUG-1"),
            ("consumers", "x", "--repo", proj, "--save", given),
        ]
        for argv in table:
            with self.subTest(argv=argv):
                code, out, err = cli(*argv, stdin="[]")
                self.assertEqual(code, 2, (out, err))
                self.assertIn("not a run folder", err)
        self.assertEqual(cli("report", given)[2], f"qa-mem: report: not a run folder ({core.RUN_DIR_HINT}): {given}\n")

    def test_a_handlers_usage_error_is_the_command_tables_line(self):
        d = self.rundir()
        line = f"qa-mem: usage: qa-mem body-check {usage.COMMANDS['body-check']}\n"
        self.assertEqual(cli("body-check", str(d), "--all")[1:], ("", line))  # no --slug
        self.assertEqual(cli("body-check", str(d), "--slug", "form")[1:], ("", line))  # no request number
        typed = []  # a usage line a handler types itself, instead of the command table's
        for name in ("cli_run.py", "cli_memory.py"):
            text = (Path(usage.__file__).parent / name).read_text(encoding="utf-8")
            for m in re.finditer(r"usage: (?:qa-mem ([\w-]+) )?(.*)", text):
                if not m.group(2).startswith(f"{{usage.COMMANDS['{m.group(1)}']}}"):
                    typed.append(m.group(0))
        self.assertEqual(typed, [])

    def test_busy_db_is_a_message(self):
        with mock.patch.object(cli_mod, "run_cmd", side_effect=sqlite3.OperationalError("database is locked")):
            code, _, err = cli("stale", "1.2")
        self.assertEqual(code, 1)
        self.assertIn("stayed busy", err)

    def test_round2_cli_option_validation_and_stale_norm(self):
        # H5: codemap-scan rejects empty --out, dangling --out, --full=false
        for bad in (
            ("codemap-scan", "--out", "", str(self.proj)),
            ("codemap-scan", "--out=", str(self.proj)),
            ("codemap-scan", str(self.proj), "--out"),
            ("codemap-scan", "--full=false", str(self.proj)),
        ):
            self.assertEqual(cli(*bad)[0], 2, bad)
        # M4: stale uses norm_build and rejects n/a, none, unknown (...)
        for unk in ("n/a", "none", "undefined", "unknown (missing)"):
            self.assertEqual(cli("stale", unk)[0], 2, unk)
        # L6: marker stop rejects flags, code rejects --repos=1 / --repos + route, bugs/ingest reject extra args
        for bad in (
            ("marker", "stop", str(self.proj), "--budget", "10"),
            ("marker", "stop", str(self.proj), "--faults"),
            ("marker", "stop", str(self.proj), "--api-writes"),
            ("code", "--repos=1"),
            ("code", "--repos", "/form"),
            ("bugs", "OPEN", "extra"),
            ("ingest", "a.json", "b.json"),
        ):
            self.assertEqual(cli(*bad)[0], 2, bad)
        # L5: hook_input catches RecursionError on deeply nested stdin
        import io

        deep = io.StringIO("[" * 3000 + "]" * 3000)
        deep.isatty = lambda: False
        with mock.patch.object(sys, "stdin", deep), mock.patch("select.select", return_value=([deep], [], [])):
            self.assertEqual(cli_mod.hook_input(), {})


class OptionSpec(unittest.TestCase):
    """A command's options are named once, in its usage line: the handlers parse by it."""

    def test_the_usage_line_says_which_option_takes_a_value_and_which_repeats(self):
        self.assertEqual(
            usage.spec(usage.COMMANDS["evidence"]),
            ({"--no-box", "--keep-raw"}, {"--label"}, {"--selector", "--locator", "--ref"}),
        )
        self.assertEqual(usage.spec(usage.COMMANDS["api-probe"]), (set(), set(), {"--header"}))
        flags, valued, _ = usage.spec(usage.COMMANDS["body-check"])  # its note's "--all reads" names no value
        self.assertEqual((flags, valued), ({"--all"}, {"--slug"}))

    def test_a_part_of_the_line_takes_only_its_own_options(self):
        self.assertEqual(usage.parse("plugin-log", ["--since", "2d"], "analyze"), {"_": [], "--since": "2d"})
        with self.assertRaises(core.BadOption):
            usage.parse("plugin-log", ["--since", "2d"], "note")
        self.assertEqual(usage.parse("prep", ["p", "--repo", "a", "--repo", "b"])["--repo"], ["a", "b"])

    def test_no_handler_names_its_own_options(self):
        root = Path(usage.__file__).parent
        for name in ("cli_run.py", "cli_memory.py"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"usage\._opts\(|\b(?:flags|valued|multi)=\(", text), [], name)


class BrokenDb(Base):
    def test_a_db_sqlite_cannot_open_is_one_line_not_a_traceback(self):
        Path(os.environ["QA_MEM_DB"]).write_bytes(b"not a database at all" * 100)
        code, _, err = cli("card", "/x")
        self.assertEqual(code, 1)
        self.assertIn("qa-mem:", err)
        self.assertNotIn("Traceback", err)

    def test_a_data_folder_that_cannot_be_made_is_one_line(self):
        ro = self.t / "ro"
        ro.mkdir(mode=0o500)
        os.environ["QA_MEM_DB"] = str(ro / "sub" / "m.db")
        try:
            code, _, err = cli("card", "/x")
        finally:
            ro.chmod(0o700)
        self.assertEqual(code, 2, err)
        self.assertIn("qa-mem:", err)

    def test_ingest_and_settings_take_odd_input(self):
        f = self.t / "run.json"
        f.write_text(
            "\ufeff" + json.dumps({"run_id": "r1", "build": "1", "pages": [{"route": "/a"}]}), encoding="utf-8"
        )
        self.assertEqual(cli("ingest", str(f))[0], 0)  # a BOM, as Windows editors write it
        code, _, err = cli("setup-permissions", "--settings", "~nosuchuser9/settings.json", "--apply")
        self.assertEqual(code, 2, err)


class Launcher(unittest.TestCase):
    """bin/qa-mem finds lib/qa_sdet however it is started: isolated sys.path, through a symlink, from any folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {
            **os.environ,
            "QA_SDET_DATA": str(Path(self.tmp.name) / "data"),
            "QA_SDET_CONFIG": str(Path(self.tmp.name) / "cfg/config.json"),
        }
        for leaked in ("PYTHONPATH", "QA_MEM_DB"):  # a developer's shell may set them
            self.env.pop(leaked, None)

    def where(self, launcher, cwd, env=None, flags=()):
        r = subprocess.run(
            [sys.executable, *flags, str(launcher), "where"],
            cwd=cwd,
            env=env or self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(Path(r.stdout.strip()).parent, Path(self.tmp.name) / "data")

    def test_launcher_runs_with_a_safe_path(self):
        self.where(ROOT / "bin/qa-mem", self.tmp.name, {**self.env, "PYTHONSAFEPATH": "1"})
        self.where(ROOT / "bin/qa-mem", self.tmp.name, flags=("-I",))

    def test_launcher_runs_through_a_symlink(self):
        link = Path(self.tmp.name) / "linked" / "qa-mem"
        link.parent.mkdir()
        link.symlink_to(ROOT / "bin/qa-mem")
        self.where(link, self.tmp.name)

    def test_a_reader_that_left_early_gets_no_traceback(self):  # `qa-mem code '/zones' | head -1`
        gone, out = os.pipe()
        os.close(gone)  # a pipe nobody reads: every write to it fails, as after `head` took its line and left
        try:
            r = subprocess.run(
                [sys.executable, str(ROOT / "bin/qa-mem"), "--help"],
                cwd=self.tmp.name,
                env=self.env,
                stdout=out,
                stderr=subprocess.PIPE,
                text=True,
            )
        finally:
            os.close(out)
        self.assertEqual((r.returncode, r.stderr), (141, ""))

    def test_launcher_runs_from_another_folder(self):
        self.where(ROOT / "bin/qa-mem", "/")
        r = subprocess.run(
            [sys.executable, str(ROOT / "bin/qa-mem"), "--help"],
            cwd=self.tmp.name,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage: qa-mem <command>", r.stdout)

    def test_a_read_command_does_not_load_report_or_doctor(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); from qa_sdet import cli; "
            "assert cli.main(['card', '/x']) == 0; "
            "print(sorted(m for m in sys.modules if m.startswith('qa_sdet.')))"
        )
        r = subprocess.run(
            [sys.executable, "-c", code, str(ROOT / "lib")], env=self.env, capture_output=True, text=True
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        for loaded in ("report", "doctor", "ops", "scan"):
            self.assertNotIn(f"qa_sdet.{loaded}'", r.stdout)

    def test_cli_run_and_cli_memory_handlers_are_disjoint_and_cover_commands(self):
        from qa_sdet import cli as cli_entry
        from qa_sdet import cli_memory, cli_run

        self.assertEqual(set(cli_run.HANDLERS) & set(cli_memory.HANDLERS), set())
        self.assertEqual(set(cli_run.HANDLERS) & set(cli_entry.HOOK_COMMANDS), set())
        self.assertEqual(set(cli_memory.HANDLERS) & set(cli_entry.HOOK_COMMANDS), set())
        self.assertNotIn("codemap-scan", cli_memory.HANDLERS)
        self.assertEqual(
            set(cli_run.HANDLERS) | set(cli_memory.HANDLERS) | set(cli_entry.HOOK_COMMANDS),
            set(usage.COMMANDS),
        )

    def test_cli_memory_loads_only_the_modules_its_command_uses(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); from qa_sdet import cli; "
            "assert cli.main(['bugs']) == 0; "
            "print(sorted(m for m in sys.modules if m.startswith('qa_sdet.')))"
        )
        r = subprocess.run(
            [sys.executable, "-c", code, str(ROOT / "lib")], env=self.env, capture_output=True, text=True
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("'qa_sdet.bug_memory'", r.stdout)
        for skipped in ("cards", "codemap", "gaps", "ingest", "locators", "memory", "scrub", "trace_memory"):
            self.assertNotIn(f"'qa_sdet.{skipped}'", r.stdout)

    def test_where_and_questions_load_no_module_they_do_not_use(self):
        """#207: every call loaded subprocess, tempfile and urllib, and `where` run_folder and workspace; `questions`
        jira and shutil too, and compiled every redaction pattern. A pattern compiles when it is first used. (The
        card's readers `questions` loads read run_folder; pathlib loads urllib.parse on Python 3.12.)"""
        code = (
            "import sys, pathlib; parse = 'urllib.parse' in sys.modules; sys.path.insert(0, sys.argv[1]); "
            "from qa_sdet import cli; assert cli.main([sys.argv[2]]) == 0; from qa_sdet import scrub; "
            "unused = ('subprocess', 'tempfile', 'shutil', 'qa_sdet.jira') + (() if parse else ('urllib.parse',)) + "
            "(('qa_sdet.run_folder', 'qa_sdet.workspace') if sys.argv[2] == 'where' else ()); "
            "print(sorted(m for m in sys.modules if m in unused), type(scrub._TOKEN_RE).__name__, file=sys.stderr)"
        )
        for command in ("where", "questions"):
            with self.subTest(command):
                r = subprocess.run(
                    [sys.executable, "-I", "-c", code, str(ROOT / "lib"), command],
                    env=self.env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stderr.split("\n")[-2], "[] _Lazy")


if __name__ == "__main__":
    unittest.main()
