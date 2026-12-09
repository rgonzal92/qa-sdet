"""`qa-mem doctor`, browser detection and `qa-mem setup-permissions`."""

import builtins
import contextlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import Base, cli, cli_mod, core, done

from qa_sdet import doctor, session, workspace


class Doctor(Base):
    """`qa-mem doctor`: config and tool checks, each with a FIX line."""

    def doctor_out(self):
        out = io.StringIO()
        with mock.patch("shutil.which", lambda *a, **k: None), contextlib.redirect_stdout(out):
            doctor.doctor()
        return out.getvalue()

    def test_the_memory_db_line_shows_its_size_and_never_asks_a_fix_for_it(self):
        """GATE-1, closed by the user: the size is passive, on the `ok   memory DB` line; space comes back on its own
        (core.reclaim_space, journal_size_limit), so no vacuum or db-stats command and no FIX line."""
        for n, said in ((0, "0 B"), (512, "512 B"), (2048, "2 KB"), (1536 * 1024, "1.5 MB"), (5 << 30, "5120.0 MB")):
            self.assertEqual(doctor._size(n), said)
        db_line = lambda out: next(x for x in out.splitlines() if " memory DB " in x)
        core.connect().close()  # doctor never makes the DB: qa-mem's first use does
        out = self.doctor_out()
        settled = core.db_path().stat().st_size
        self.assertEqual(db_line(out), f"ok   memory DB {core.db_path()} ({doctor._size(settled)})")
        self.assertFalse(Path(f"{core.db_path()}-wal").exists())  # doctor's own connection was the last
        con = core.connect()  # another session writing: its -wal stays while it is open
        try:
            with con:
                con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('doctor-test', 'x')")
            wal = Path(f"{core.db_path()}-wal").stat().st_size
            self.assertGreater(wal, 0)
            line = db_line(self.doctor_out())
            self.assertTrue(line.startswith("ok   memory DB "), line)
            self.assertTrue(line.endswith(f", -wal {doctor._size(wal)})"), line)
            self.assertEqual(Path(f"{core.db_path()}-wal").stat().st_size, wal)  # read only: no checkpoint
        finally:
            con.close()

    def test_python_3_12_is_the_floor(self):  # 0.40: the runtime floor moved from 3.9 (end of life) to 3.12
        for version, status in (((3, 11, 18), "fix"), ((3, 12, 0), "ok"), ((3, 15, 2), "ok")):
            with self.subTest(version=version), mock.patch.object(doctor.sys, "version_info", version):
                [check] = doctor._section("python", "runtime", doctor._check_python)
                self.assertEqual(check.status, status)
                self.assertEqual(
                    check.fix, "install Python 3.12+ as python3 (hooks need it)" if status == "fix" else ""
                )

    def test_doctor_reports_config_problems(self):
        import contextlib
        import io

        cfg = Path(self.tmp.name) / "config.json"
        cfg.write_text(
            json.dumps({"app": "x", "qaBaseUrl": "https://qa.example.com", "allowedHosts": "qa.example.com"})
        )
        real = core.CONFIG
        core.CONFIG = cfg
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                problems = doctor.doctor()
        finally:
            core.CONFIG = real
        out = buf.getvalue()
        self.assertGreater(problems, 0)
        self.assertIn("FIX  allowedHosts is a list", out)
        self.assertIn("FIX  config has app", out)

    def test_doctor_empty_config_and_source_folders(self):
        import contextlib
        import io
        import shutil

        cfg = Path(self.tmp.name) / "config.json"
        real, real_which = core.CONFIG, shutil.which
        core.CONFIG = cfg
        shutil.which = lambda name, *a, **k: None  # no playwright-cli, no acli
        try:
            for body, want in (
                ({}, "FIX  config has app"),
                ({"sourcePaths": "/x"}, "FIX  sourcePaths is a list"),
                ({"sourcePaths": [str(Path(self.tmp.name) / "gone")]}, "not found"),
                ({"sourceRoots": "/x"}, "FIX  sourceRoots is a list"),
                ({"sourceRoots": [str(Path(self.tmp.name) / "gone")]}, "sourceRoots folders exist"),
            ):
                cfg.write_text(json.dumps(body))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    doctor.doctor()
                self.assertIn(want, buf.getvalue(), body)
            self.assertIn("FIX  playwright-cli on PATH  -> npm i -g @playwright/cli", buf.getvalue())
            self.assertIn("info no acli: tickets are pasted", buf.getvalue())
        finally:
            core.CONFIG, shutil.which = real, real_which
        self.assertTrue(doctor.pillow_fix())

    def test_doctor_acli_signed_in_or_out(self):
        import contextlib
        import io
        import shutil
        import subprocess

        real_which, real_run = shutil.which, subprocess.run
        shutil.which = lambda name, *a, **k: "/x/acli" if name == "acli" else None
        try:
            for code, want in (
                (1, "FIX  acli signed in to Jira  -> acli jira auth login"),
                (0, "ok   acli signed in to Jira"),
            ):
                subprocess.run = lambda cmd, *a, code=code, **k: type("R", (), {"returncode": code, "stdout": ""})()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    doctor.doctor()
                self.assertIn(want, buf.getvalue())
        finally:
            shutil.which, subprocess.run = real_which, real_run

    def test_odd_config_types_still_name_the_db_and_pass_the_host_check(self):
        import contextlib
        import io

        cfg = Path(self.tmp.name) / "config.json"
        cfg.write_text(
            json.dumps(
                {
                    "app": 123,
                    "qaBaseUrl": "https://qa.Example.com",
                    "ssoHost": "sso",
                    "buildSource": {},
                    "allowedHosts": [8080, "*.example.com"],
                }
            )
        )
        real, real_data = core.CONFIG, core.DATA_DIR
        core.CONFIG, core.DATA_DIR = cfg, Path(self.tmp.name) / "data"  # never touch the real data dir
        os.environ.pop("QA_MEM_DB")
        try:
            self.assertTrue(str(core.db_path()).endswith("123.db"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                doctor.doctor()
            self.assertIn("ok   qaBaseUrl host is in allowedHosts", buf.getvalue())
        finally:
            core.CONFIG, core.DATA_DIR = real, real_data
            os.environ["QA_MEM_DB"] = str(Path(self.tmp.name) / "t.db")

    def test_doctor_agrees_with_the_guard_and_stops_at_a_json_error(self):
        good = dict(app="x", ssoHost="login.x.com", buildSource={"type": "selector", "value": "footer"})
        for cfg in (
            dict(qaBaseUrl="https://qa_app.example.com", allowedHosts=["qa_app.example.com"]),
            dict(qaBaseUrl="http://127.0.0.1:8765", allowedHosts=["localhost"]),
        ):
            self.config(**good, **cfg)
            out = self.doctor_out()
            self.assertNotIn("FIX  allowedHosts", out, cfg)
            self.assertNotIn("FIX  qaBaseUrl", out, cfg)
        core.CONFIG.write_text('{"app": "x", "qaBaseUrl": "https://qa.example.com",}')
        out = self.doctor_out()
        self.assertIn("JSONDecodeError", out)
        self.assertNotIn("config has app", out)
        self.assertNotIn("FIX  buildSource", out)

    def test_an_allowed_host_no_url_can_match_is_named(self):
        """`.example.com` (the no_proxy habit) matches no host in the guard: doctor says so, as for a host with a port."""
        good = dict(app="x", qaBaseUrl="https://qa.example.com", ssoHost="login.x.com")
        for odd in (".example.com", "qa..example.com", "-qa.example.com"):
            self.config(**good, allowedHosts=["qa.example.com", odd], buildSource={"type": "selector", "value": "f"})
            self.assertIn(f"({odd} can never match)", self.doctor_out(), odd)
        self.config(
            **good, allowedHosts=["qa.example.com", "*.example.com"], buildSource={"type": "selector", "value": "f"}
        )
        self.assertNotIn("can never match", self.doctor_out())

    def test_allowed_hosts_with_scheme_or_port_and_sso_host_with_port(self):
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com:8443/app",
            allowedHosts=["qa.example.com", "*.api.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(**good)
        self.assertNotIn("FIX  allowedHosts", self.doctor_out())
        for bad, want in [
            (
                dict(allowedHosts=["https://qa.example.com/"]),
                "FIX  allowedHosts entries are host names (https://qa.example.com/",
            ),
            (
                dict(allowedHosts=["qa.example.com:8443"]),
                "FIX  allowedHosts entries are host names (qa.example.com:8443",
            ),
            (dict(ssoHost="qa.example.com:8443"), "FIX  ssoHost differs from the qaBaseUrl host"),
            (dict(buildSource={"type": "selector", "value": ["x"]}), "FIX  buildSource is"),
            (dict(buildSource=[]), "FIX  buildSource is"),
            (
                dict(buildSource=[{"type": "selector", "value": "footer"}, {"type": "file", "value": "x"}]),
                "FIX  buildSource is",
            ),
        ]:
            self.config(**{**good, **bad})
            self.assertIn(want, self.doctor_out(), bad)
        both = [{"type": "selector", "value": "footer"}, {"type": "url", "value": "/modules/a/version.txt"}]
        self.config(**{**good, "buildSource": both})  # a shell and a module deployed on its own
        self.assertNotIn("FIX  buildSource", self.doctor_out())

    def test_a_build_url_the_page_start_will_not_read_is_named(self):
        """page-start reads a `url` buildSource only from the app's own path (`/version.txt`) or an allowedHosts URL: any
        other reads `unknown` (a notice in the plugin log) and makes every page look stale. doctor said `ok`."""
        good = dict(app="x", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], ssoHost="login.x.com")
        for value in (
            "https://other.example.org/v.txt",
            "//other.example.org/v.txt",
            "version.txt",
            "qa.example.com/v",
        ):
            for source in (
                {"type": "url", "value": value},
                [{"type": "selector", "value": "f"}, {"type": "url", "value": value}],
            ):
                self.config(**good, buildSource=source)
                self.assertIn("FIX  buildSource", self.doctor_out(), (value, source))
        for value in ("/version.txt", "https://qa.example.com/v.txt", "https://api.qa.example.com/v.txt"):
            self.config(**good, buildSource={"type": "url", "value": value})
            self.assertNotIn("FIX  buildSource", self.doctor_out(), value)

    def test_odd_config_values_get_a_fix_line_not_a_crash(self):
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(**good, sourcePaths=5)  # was: TypeError, no len()
        self.assertNotIn("source folders configured", self.doctor_out())
        for bad, want in [
            (dict(qaBaseUrl="qa.example.com"), 'FIX  qaBaseUrl is a full URL  -> e.g. "qaBaseUrl"'),
            (dict(qaBaseUrl=5), "FIX  qaBaseUrl is a full URL"),
            (dict(ssoHost="https://login.x.com/"), "FIX  ssoHost is a host name  -> just the host"),
            (dict(ssoHost={"x": 1}), "FIX  ssoHost is a host name"),
            (dict(jiraKeyPrefix=["PROJ"]), "FIX  jiraKeyPrefix is a Jira project key"),
            (dict(jiraKeyPrefix="PROJ-1234"), "FIX  jiraKeyPrefix is a Jira project key"),
        ]:
            self.config(**{**good, **bad})
            out = self.doctor_out()
            self.assertIn(want, out, bad)
            self.assertNotIn("add the qaBaseUrl host to allowedHosts", out, bad)  # the wrong fix for a bad URL
        self.config(**good, jiraKeyPrefix="proj-")
        self.assertIn("ok   jiraKeyPrefix is a Jira project key", self.doctor_out())
        with self.assertRaisesRegex(core.BadInput, "jiraKeyPrefix .* must be a Jira project key"):
            workspace.expand_keys(["1234"], "PROJ-1234")
        core.CONFIG.write_text("[1]")
        self.assertIn("must be one JSON object", self.doctor_out())
        core.CONFIG.write_text("{bad")
        self.assertIn("-> fix the JSON (", self.doctor_out())

    def test_pi_config_validation_and_host_info(self):
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(
            **good,
            pi={
                "models": {"explorer": "github-copilot/claude-haiku-4.5", "mapper": "inherit"},
                "thinking": {"explorer": "high", "mapper": "low"},
                "copilotAgentInitiator": True,
            },
        )
        self.assertNotIn("FIX  pi", self.doctor_out())

        for bad_pi in (
            "not-an-object",
            {"models": {"explorer": 123}},
            {"thinking": {"mapper": "turbo"}},
            {"copilotAgentInitiator": "yes"},
        ):
            self.config(**good, pi=bad_pi)
            self.assertIn("FIX  pi", self.doctor_out(), bad_pi)

        self.config(**good)
        pi_says = lambda cmd, *a, **k: done(0, out="1.7.0\n") if "--version" in cmd else done(1, out="not_ready\n")
        with (
            mock.patch.dict(os.environ, {"QA_SDET_HOST": "pi"}),
            mock.patch("shutil.which", side_effect=lambda cmd: "/usr/bin/pi" if cmd == "pi" else None),
            mock.patch("subprocess.run", side_effect=pi_says),  # the two run at once: answered by command
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                doctor.doctor()
        text = buf.getvalue()
        self.assertIn("info pi 1.7.0", text)
        self.assertIn("/login github-copilot", text)

    def test_profile_and_pillow_lines_and_no_old_cookie_check(self):  # qa-state.json: gone since 0.37
        self.config(app="x")
        core.CONFIG.with_name("qa-state.json").write_text("{}")
        with mock.patch("shutil.which", lambda *a, **k: None):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                doctor.doctor()
            self.assertIn("run /qa-sdet:qa-login", out.getvalue())
            self.assertNotIn("qa-state", out.getvalue())
            self.assertIn("Pillow", out.getvalue())
            session.ensure_profile_dir()  # browser-open made the folder, but nobody signed in: still FIX
            (session.profile_dir() / "Default").mkdir()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                doctor.doctor()
            self.assertIn("run /qa-sdet:qa-login", out.getvalue())
            self.assertNotIn("signed-in profile present", out.getvalue())
            self.config(
                app="x",
                browser="chrome",
                qaBaseUrl="https://qa.example.com",
                allowedHosts=["qa.example.com"],
                ssoHost="login.example.com",
            )  # qa-login verifies the sign-in and records it in one call
            seq = [done(0), done(0, out='{"host":"qa.example.com","hasPassword":false}'), done(0)]
            with mock.patch.object(subprocess, "run", side_effect=seq):
                self.assertEqual(cli("session-check", "--record")[0], 0)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                doctor.doctor()
            self.assertIn(
                "ok   signed-in profile present, from /qa-sdet:qa-login (expires with the app's session)",
                out.getvalue(),
            )
            self.assertEqual(cli("login-ok")[0], 2)  # gone: it recorded a sign-in without checking one
            with mock.patch.object(subprocess, "run", return_value=done(0)):
                cli_mod.main(["browser-open"])  # a test run keeps the sign-in
                self.assertTrue(session.signed_in_stamp().exists())
                cli_mod.main(["browser-open", "--session", "qa-login", "--headed"])  # a new sign-in starts: forget it
                self.assertFalse(session.signed_in_stamp().exists())

    def test_no_bytecode_probe(self):  # 0.37: dropped with the typo matcher (roadmap simplify-architecture TASK-006)
        self.assertNotIn("bytecode", self.doctor_out())

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_unreadable_folders_never_crash_and_cookie_file_is_never_read(self):
        self.config(app="x")
        core.CONFIG.with_name("qa-state.json").write_text("SECRET-COOKIE")
        real_open = builtins.open

        def no_cookie(f, *a, **k):
            if "qa-state" in str(f):
                raise AssertionError("doctor opened the cookie file")
            return real_open(f, *a, **k)

        with mock.patch("builtins.open", no_cookie):
            self.assertNotIn("qa-state", self.doctor_out())
        for folder in (core.CONFIG.parent, core.DATA_DIR):  # chmod 0: every check below must still answer, not raise
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(folder, 0)
            try:
                out = self.doctor_out()
            finally:
                os.chmod(folder, 0o700)
            self.assertIn("python", out)
        self.assertIn(
            "make it readable: chmod",
            (os.chmod(core.CONFIG.parent, 0), self.doctor_out(), os.chmod(core.CONFIG.parent, 0o700))[1],
        )

    def test_a_build_source_no_run_could_read_gets_a_fix_line(self):
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(**good)
        want = "FIX  buildSource reads the build"
        con = core.connect()
        add = lambda i, build: con.execute(
            "INSERT INTO runs(id, build, ts) VALUES(?,?,?)", (f"r{i}", build, f"2026-01-0{i}T00:00:00Z")
        )
        add(1, "1.0")
        add(2, core.UNKNOWN)
        add(3, core.UNKNOWN)
        con.commit()
        self.assertNotIn(want, self.doctor_out())  # 2 unread of the newest 3
        add(4, core.UNKNOWN)
        con.commit()
        out = self.doctor_out()
        self.assertIn(want, out)
        self.assertIn("correct buildSource or remove it", out.split(want)[1].splitlines()[0])
        self.config(**{k: v for k, v in good.items() if k != "buildSource"})  # the user records it: qa-mem stale
        self.assertNotIn(want, self.doctor_out())
        con.close()

    def test_an_etag_build_that_is_a_files_time_gets_a_note(self):
        """Found live: a static server's ETag (`"<mtime>-<size>"`) as the build made four builds of one release in six
        days, each resetting every page's memory."""
        etag = {"type": "header", "value": "ETag"}
        good = dict(app="x", qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"], ssoHost="l.x.com")
        self.config(**good, buildSource=etag)
        want = "note buildSource reads an etag header that is a file's time"
        self.assertNotIn(want, self.doctor_out())  # no build in memory yet
        con = core.connect()
        con.execute("INSERT INTO runs(id, build, ts) VALUES('r1', ?, '2026-12-01T00:00:00Z')", ('"65f1a2b3-4c2"',))
        con.commit()
        out = self.doctor_out()
        self.assertIn(want, out)
        self.assertIn('"buildSource": {"type": "url", "value": "/app/"}', out.split(want)[1].splitlines()[0])
        self.assertNotIn("FIX  buildSource", out)  # advice: doctor still exits 0 for it
        self.config(**good, buildSource={"type": "header", "value": "x-build"})
        self.assertNotIn(want, self.doctor_out())  # another header names a build on purpose
        self.config(**good, buildSource={"type": "url", "value": "/"})
        self.assertNotIn(want, self.doctor_out())
        con.close()
        for text, is_time in [
            ('"65f1a2b3-4c2"', True),  # nginx: mtime in seconds, size
            ('W/"3c7-18c5f2a3b40"', True),  # Express: size, mtime in ms
            ('"3c7-60c1e3f4a5b6c"', True),  # Apache: size, mtime in µs
            ("1.43.0", False),
            ("3.5.0-rc.1", False),
            ('"5d41402abc4b2a76b9719d911017c592"', False),  # a content hash
            ('"5d41402abc4b2a76b9719d911017c592-12"', False),  # an object store's multipart hash
            ("123e4567-e89b-12d3-a456-426614174000", False),
            ("abc-123", False),
        ]:
            self.assertEqual(doctor.time_validator(text), is_time, text)

    def test_an_unset_build_source_is_fine_while_a_build_is_stored(self):
        """Found live: an app with no build the browser can read leaves buildSource out and records the build with
        `qa-mem stale`. Every doctor run printed FIX for the missing key, which the build read never needs."""
        self.config(app="x", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], ssoHost="login.x.com")
        out = self.doctor_out()
        self.assertIn("ok   config has app, qaBaseUrl, allowedHosts, ssoHost\n", out)
        self.assertIn(
            "FIX  buildSource unset and no build stored  -> add buildSource, or record the build: qa-mem stale <build>\n",
            out,
        )
        con = core.connect()
        with con:
            core.set_meta(con, "build", "3.5.0")
        con.close()
        out = self.doctor_out()
        self.assertIn("ok   buildSource unset: using the stored build 3.5.0 (qa-mem stale)\n", out)
        self.assertNotIn("FIX  buildSource", out)

    def test_doctor_validates_jira_ac_field_and_inbox_jql(self):
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(
            **good,
            jiraAcField="customfield_10042",
            jiraBugAcField="customfield_10043",
            inboxJql='status = "Ready for QA" ORDER BY updated DESC',
        )
        out = self.doctor_out()
        self.assertIn("ok   jiraAcField is a Jira custom field id", out)
        self.assertIn("ok   jiraBugAcField is a Jira custom field id", out)
        self.assertIn("ok   inboxJql is a single-line JQL query", out)
        for bad, want in [
            (dict(jiraAcField="bad field"), "FIX  jiraAcField"),
            (dict(jiraBugAcField="bad field"), "FIX  jiraBugAcField"),
            (dict(jiraAcField=123), "FIX  jiraAcField"),
            (dict(inboxJql="a\nb"), "FIX  inboxJql"),
            (dict(inboxJql=["x"]), "FIX  inboxJql"),
        ]:
            self.config(**{**good, **bad})
            self.assertIn(want, self.doctor_out(), bad)

    def test_doctor_validates_the_optional_jira_base_url(self):
        """REPORT.md links a ticket key to `<jiraBaseUrl>/browse/<KEY>`: only an http(s) URL with a host, no
        credentials and no whitespace or backslash is one."""
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(**good)
        out = self.doctor_out()
        self.assertNotIn("jiraBaseUrl", out)  # optional: unset says nothing
        for ok in ("https://your-org.atlassian.net", "http://jira.example.com/browse/"):
            self.config(**good, jiraBaseUrl=ok)
            out = self.doctor_out()
            self.assertIn("ok   jiraBaseUrl is the Jira site's http(s) address", out, ok)
            self.assertNotIn("not a key qa-sdet reads", out)
        for bad in (
            "ftp://your-org.atlassian.net",
            "https://user:pw@your-org.atlassian.net",
            "https://your-org.atlassian.net/a b",
            "https://your-org.atlassian.net\\x",
            "javascript:alert(1)",
            "https://",
            42,
        ):
            self.config(**good, jiraBaseUrl=bad)
            self.assertIn("FIX  jiraBaseUrl", self.doctor_out(), bad)

    def test_qa_rules_over_the_brief_limit_or_a_symlink_get_a_fix_line(self):
        """Found in the docs audit: the brief takes the project's qa-rules.md cut at workspace.RULES_CAP characters and skips
        a symlinked one, both silently, so a rule past the cut or in a linked file never reached the explorer."""
        self.config(app="x")
        rules = self.proj / "qa-rules.md"
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        self.assertNotIn("qa-rules.md", self.doctor_out())  # no rules file: nothing to say
        rules.write_text("\n" + "r" * workspace.RULES_CAP + "\n\n")  # the brief strips it first: all of it fits
        out = self.doctor_out()
        self.assertIn(f"ok   qa-rules.md ({workspace.RULES_CAP} of {workspace.RULES_CAP} characters)", out)
        self.assertNotIn("FIX  qa-rules.md", out)
        rules.write_text("r" * (workspace.RULES_CAP + 1))
        out = self.doctor_out()
        self.assertIn(
            f"FIX  qa-rules.md is {workspace.RULES_CAP + 1} characters: runs read only the first {workspace.RULES_CAP}  -> shorten "
            f"{rules} to {workspace.RULES_CAP} characters or fewer (the rest never reaches the explorer)\n",
            out,
        )
        real = self.t / "shared-rules.md"
        real.write_text("never click Confirm\n")
        rules.unlink()
        rules.symlink_to(real)
        out = self.doctor_out()
        self.assertIn(
            f"FIX  qa-rules.md is a symlink: runs ignore it  -> replace the link {rules} with a real file holding "
            "its rules\n",
            out,
        )
        del os.environ["CLAUDE_PROJECT_DIR"]  # without it, the working folder is the project (plugin_log's rule)
        cwd = os.getcwd()
        os.chdir(self.proj)
        try:
            self.assertIn("FIX  qa-rules.md is a symlink", self.doctor_out())
        finally:
            os.chdir(cwd)

    def test_pillow_fix_names_the_package_manager_on_path(self):
        """Found in the docs audit: an OS-managed python3 always got `apt-get`, also on Arch and Fedora."""
        stdlib = self.t / "stdlib"
        stdlib.mkdir()

        def fix(manager):
            which = lambda name, *a, **k: f"/usr/bin/{name}" if name == manager else None
            paths = {"stdlib": str(stdlib)}
            with (
                mock.patch.object(doctor.sysconfig, "get_paths", return_value=paths),
                mock.patch("shutil.which", which),
            ):
                return doctor.pillow_fix()

        self.assertIn("-m pip install --user pillow", fix("apt-get"))  # not OS-managed: pip works
        (stdlib / "EXTERNALLY-MANAGED").write_text("")
        managed = " (this python3 is OS-managed, so pip refuses)"
        self.assertEqual(fix("apt-get"), "sudo apt-get install python3-pil" + managed)
        self.assertEqual(fix("pacman"), "sudo pacman -S python-pillow" + managed)
        self.assertEqual(fix("dnf"), "sudo dnf install python3-pillow" + managed)
        self.assertEqual(fix(None), "install Pillow with your system's package manager" + managed)


GOOD = dict(
    app="x",
    qaBaseUrl="https://qa.example.com",
    allowedHosts=["qa.example.com"],
    ssoHost="login.example.com",
    buildSource={"type": "selector", "value": "footer"},
)


class DoctorRun(Base):
    """How doctor runs: its slow probes at once, each check on its own, the config read once, nothing written."""

    def setUp(self):
        super().setUp()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)  # never the folder the tests run from

    def run_doctor(self, which=lambda *a, **k: None, run=None, **kw):
        out = io.StringIO()
        with (
            mock.patch("shutil.which", which),
            mock.patch("subprocess.run", run or (lambda *a, **k: done(0))),
            contextlib.redirect_stdout(out),
        ):
            problems = doctor.doctor(**kw)
        return problems, out.getvalue()

    def test_installed_browsers_looks_up_playwright_builds_at_once_in_the_playwright_env(self):
        """Both dry-runs start Node (~200 ms each): run together they cost one. They get pw_env (no update check)."""
        meet, seen = threading.Barrier(2, timeout=2), []

        def dry_run(cmd, *a, **k):
            seen.append((cmd[-1], k.get("env") or {}, k.get("errors")))
            meet.wait()  # serial calls never meet: BrokenBarrierError
            return done(0, out="nothing useful\n")

        with mock.patch("shutil.which", return_value="/x/playwright-cli"), mock.patch("subprocess.run", dry_run):
            got = doctor.installed_browsers(("webkit", "chrome", "firefox"))
        self.assertEqual(list(got), ["webkit", "chrome", "firefox"])  # the order asked
        self.assertEqual(sorted(name for name, *_ in seen), ["firefox", "webkit"])
        for _, env, errors in seen:
            self.assertEqual((env.get("NO_UPDATE_NOTIFIER"), errors), ("1", "replace"))
            self.assertNotIn("NODE_COMPILE_CACHE", env)  # no node-cache folder yet: Node would make the data folder

    def test_the_probes_run_at_once_and_print_in_a_fixed_order(self):
        build = self.t / "firefox-9"
        build.mkdir()
        (build / "INSTALLATION_COMPLETE").write_text("")
        self.config(**GOOD, browser="firefox")
        meet = threading.Barrier(5, timeout=2)  # playwright-cli twice, acli, pi twice

        def probe(cmd, *a, **k):
            meet.wait()
            if "install-browser" in cmd:
                return done(0, out=f"Install location: {build}\n")
            return done(0, out="1.7.0\n" if cmd[0].endswith("/pi") and "--version" in cmd else "")

        tools = ("playwright-cli", "acli", "pi")
        os.environ["QA_SDET_HOST"] = "pi"
        problems, out = self.run_doctor(lambda n, *a, **k: f"/x/{n}" if n in tools else None, probe)
        want = [
            "ok   python ",
            "ok   playwright-cli runs (--version)",
            "info playwright-cli client: ",
            f"ok   browser firefox installed (Playwright build {build.name})",
            "ok   acli signed in to Jira",
            "info pi 1.7.0 (github-copilot ready)",
            f"ok   config {core.CONFIG}",
        ]
        at = [next((i for i, x in enumerate(out.splitlines()) if x.startswith(w)), -1) for w in want]
        self.assertEqual(at, sorted(at), out)
        self.assertNotIn(-1, at, out)

    def test_a_check_that_crashes_is_a_fix_line_and_the_rest_still_run(self):
        self.config(**GOOD)
        with mock.patch.object(doctor, "_check_rules", side_effect=RuntimeError("boom")):
            problems, out = self.run_doctor()
        self.assertGreaterEqual(problems, 1)
        self.assertIn("FIX  qa_rules check failed (RuntimeError: boom)  -> re-run qa-mem doctor;", out)
        after = out.split("qa_rules check failed")[1]
        self.assertIn(" memory DB ", after)  # the checks after it ran
        with (
            mock.patch.object(doctor, "_check_rules", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_doctor()  # Ctrl-C still stops it

    def test_the_subagents_block_is_checked_as_read(self):
        self.config(**GOOD, subagents={"defaults": {"effort": "minimal"}}, pi={"models": {"explorer": "inherit"}})
        problems, out = self.run_doctor()
        self.assertGreater(problems, 0)
        self.assertIn("FIX  subagents.defaults.effort: 'minimal' is Pi's", out)
        self.assertIn("pi.models / pi.thinking still work", out)
        self.config(**GOOD, subagents={"qa-mapper": {"model": "sonnet"}})
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_EFFORT_LEVEL": "low"}):
            _, out = self.run_doctor()
        self.assertIn("subagents (claude): qa-explorer haiku/env, qa-mapper sonnet/env", out)  # the env var decides
        self.assertIn("CLAUDE_CODE_EFFORT_LEVEL=low", out)
        self.assertNotIn("unknown config key 'subagents'", out)

    def test_the_config_is_read_once_and_the_db_opened_once_read_only(self):
        self.config(
            app="x", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], ssoHost="sso.x.com",
            subagents={"qa-mapper": {"model": "sonnet"}},
        )  # fmt: skip
        core.connect().close()
        with (
            mock.patch.object(core, "config", wraps=core.config) as config,
            mock.patch.object(core, "db_path", wraps=core.db_path) as db_path,
            mock.patch.object(core, "connect", wraps=core.connect) as connect,
            mock.patch.object(session, "stored_build", wraps=session.stored_build) as stored,
            mock.patch("sqlite3.connect", wraps=sqlite3.connect) as opened,
        ):
            self.run_doctor()
        self.assertEqual((config.call_count, db_path.call_count, connect.call_count), (1, 0, 0))
        self.assertEqual((stored.call_count, opened.call_count), (0, 1))

    def tree(self):
        return {str(p.relative_to(self.t)): p.stat().st_mtime_ns for p in self.t.rglob("*")}

    def test_a_fresh_machine_or_a_broken_config_gets_nothing_made(self):
        """doctor reads only: no data folder, no DB (nor a stray default.db), no qa-out, no plugin log, no stderr."""
        del os.environ["QA_MEM_DB"]
        self.config(**{**GOOD, "app": "Traffic UI/2"})
        db, before, err = core.db_path(), self.tree(), io.StringIO()
        with contextlib.redirect_stderr(err):
            _, out = self.run_doctor()
            self.assertEqual(self.tree(), before)
            self.assertFalse(core.DATA_DIR.exists())
            self.assertIn(f"ok   memory DB {db} (not created yet)\n", out)
            self.assertIn("info no code map yet", out)
            for broken in ("{bad", "[1]"):
                core.CONFIG.write_text(broken)
                before = self.tree()
                _, out = self.run_doctor()
                self.assertEqual(self.tree(), before)
                self.assertIn("info memory DB not checked: the config naming it can't be read\n", out)
                self.assertNotIn("default.db", out)
        self.assertEqual(err.getvalue(), "")  # was: qa-mem: ignoring unreadable …

    def test_a_db_doctor_cannot_use_is_named_and_left_as_it_was(self):
        self.config(**GOOD)
        db = core.db_path()
        old = sqlite3.connect(db)
        old.execute("CREATE TABLE bugs(hash TEXT)")  # from before 0.4
        old.commit()
        old.close()
        for want in (
            f"FIX  memory DB {db}  -> {db} is from before qa-sdet 0.4 (bugs lacks last_run, symptom): move it away",
            f"FIX  memory DB {db} (file is not a database)  -> move {db} away: qa-mem starts a new one",
        ):
            before = db.read_bytes()
            _, out = self.run_doctor()
            self.assertIn(want, out)
            self.assertEqual(db.read_bytes(), before)  # never upgraded or rewritten
            self.assertEqual(sorted(p.name for p in self.t.glob("m.db*")), ["m.db"])
            db.write_bytes(b"not a database, " * 100)
        db.unlink()
        db.mkdir()
        self.assertIn(f"FIX  memory DB {db} is not a file  -> move {db} away", self.run_doctor()[1])
        db.rmdir()
        with mock.patch("sqlite3.connect", side_effect=sqlite3.OperationalError("no such module: fts5")):
            _, out = self.run_doctor()
        self.assertIn(f"FIX  memory DB {db} (no such module: fts5)  -> use a python3 whose sqlite3 has FTS5", out)
        self.assertFalse(db.exists())

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_a_db_folder_others_can_read_is_a_fix(self):
        self.config(**GOOD)
        core.connect().close()
        os.chmod(self.t, 0o755)
        try:
            out = self.run_doctor()[1]
        finally:
            os.chmod(self.t, 0o700)
        self.assertIn(f"FIX  memory DB folder readable only by you  -> chmod 700 {self.t}", out)

    def test_the_other_config_keys_get_checked(self):
        """pluginLog "false" (a string) left the log on; a qaBaseUrl with user:pass@ got "add the host to allowedHosts"."""
        for bad, want in [
            (
                dict(pluginLog="false"),
                'FIX  pluginLog is true or false  -> use true or false, not a string like "false"',
            ),
            (dict(mapRoute="map"), 'FIX  mapRoute is a route path  -> e.g. "mapRoute": "/map"'),
            (dict(mapRoute=["/map"]), "FIX  mapRoute is a route path"),
            (dict(jiraProject="my proj"), 'FIX  jiraProject is a Jira project key  -> e.g. "jiraProject": "PROJ"'),
            (dict(jiraProject=7), "FIX  jiraProject is a Jira project key"),
            (dict(devRoutes=["internal"]), "FIX  devRoutes is an object of segments and keep lists  -> e.g. "),
            (dict(devRoutes={"segments": "internal"}), "FIX  devRoutes is an object"),
            (dict(devRoutes={"keep": ["/demo", ""]}), "FIX  devRoutes is an object"),
            (
                dict(sectionHosts="/workspace"),
                'FIX  sectionHosts is a list of host routes  -> e.g. "sectionHosts": ["/workspace"]',
            ),
            (dict(sectionHosts=["workspace"]), "FIX  sectionHosts is a list of host routes"),
            (dict(sectionHosts=["/workspace#/section/a"]), "FIX  sectionHosts is a list of host routes"),
            (dict(sectionHosts=["/workspace?x=1"]), "FIX  sectionHosts is a list of host routes"),
            (dict(sectionHosts=["/workspace", 7]), "FIX  sectionHosts is a list of host routes"),
            (
                dict(timezone="Not/A_Zone"),
                'FIX  timezone is an IANA timezone name  -> e.g. "timezone": "America/Chicago"',
            ),
            (dict(timezone=42), "FIX  timezone is an IANA timezone name"),
            (
                dict(qaBaseUrl="https://user:pw@qa.example.com"),
                "FIX  qaBaseUrl has no user name, password or backslash",
            ),
            (dict(qaBaseUrl="https://alice@qa.example.com/app"), "FIX  qaBaseUrl has no user name"),
            (dict(qaBaseUrl="https://qa.example.com\\@qa.example.com"), "FIX  qaBaseUrl has no user name"),
        ]:
            self.config(**{**GOOD, **bad})
            out = self.run_doctor()[1]
            self.assertIn(want, out, bad)
            self.assertNotIn("add the qaBaseUrl host to allowedHosts", out, bad)
        dev = {"segments": ["internal"], "keep": ["/demo", "#/mock/ok"]}
        hosts = ["/workspace"]
        self.config(
            **GOOD,
            pluginLog=False,
            mapRoute="/#/map",
            jiraProject="PROJ",
            devRoutes=dev,
            sectionHosts=hosts,
            timezone="America/Chicago",
        )
        out = self.run_doctor()[1]
        self.assertNotIn("unknown config key", out)
        for key in ("pluginLog", "mapRoute", "jiraProject", "devRoutes", "sectionHosts", "timezone"):
            self.assertIn(f"ok   {key} is ", out)
            self.assertNotIn(f"FIX  {key}", out)

    def test_an_unknown_config_key_is_a_note(self):
        self.config(**GOOD)
        clean = self.run_doctor()[0]
        self.config(**GOOD, allowedHost=["qa.example.com"], colour="blue", pi={"model": {"explorer": "inherit"}})
        problems, out = self.run_doctor()
        self.assertIn("note unknown config key 'allowedHost'\n", out)
        self.assertIn("note unknown config key 'colour'\n", out)
        self.assertIn("note unknown pi config key 'model'\n", out)
        self.assertEqual(problems, clean)  # a note is never a problem: a newer key must not fail an older doctor
        self.config(**GOOD, devRoutes={"segment": ["internal"]})
        self.assertIn("note unknown devRoutes key 'segment'\n", self.run_doctor()[1])

    def test_claude_code_allow_rules_are_checked_but_never_required(self):
        """Auto mode needs PERMISSION_RULES in ~/.claude/settings.json; other modes don't: a note, read only."""
        self.config(**GOOD)
        settings, n = self.t / "home/.claude/settings.json", len(doctor.PERMISSION_RULES)
        clean, out = self.run_doctor()
        self.assertIn(
            f"note Claude Code auto mode: no qa-sdet allow rules ({settings} missing)  -> qa-mem setup-permissions "
            "--apply (only auto mode needs them)\n",
            out,
        )
        settings.parent.mkdir(parents=True)
        for allow, want, more in (
            (doctor.PERMISSION_RULES[:3], f"note Claude Code auto mode: {n - 3} of {n} qa-sdet allow rules missing", 0),
            (doctor.PERMISSION_RULES, f"ok   Claude Code auto mode: the qa-sdet allow rules are in {settings}\n", 0),
            ("Bash(ls)", f"FIX  {settings} is valid JSON with a permissions.allow list  -> fix {settings}", 1),
        ):
            settings.write_text(json.dumps({"permissions": {"allow": allow}}))
            problems, out = self.run_doctor()
            self.assertIn(want, out)
            self.assertEqual(problems, clean + more, want)
        for rule in ("Bash(qa-mem *)", "Bash(playwright-cli -s=qa *)", "Bash(playwright-cli -s=qa-login *)"):
            settings.write_text(json.dumps({"permissions": {"allow": [*doctor.PERMISSION_RULES, rule]}}))
            problems, out = self.run_doctor()
            self.assertIn(f"FIX  no broad qa-sdet allow rule in {settings} (found {rule})", out, rule)
            self.assertIn("-> qa-mem setup-permissions --apply (removes it)", out, rule)
            self.assertEqual(problems, clean + 1, rule)
        settings.write_text('{"permissions": ')
        self.assertIn(f"FIX  {settings} is valid JSON", self.run_doctor()[1])
        self.assertEqual(settings.read_text(), '{"permissions": ')
        self.assertEqual([p.name for p in settings.parent.iterdir()], ["settings.json"])  # no backup: nothing written
        os.environ["QA_SDET_HOST"] = "pi"
        self.assertNotIn("settings.json", self.run_doctor()[1])  # Pi has its own permissions

    def test_claude_code_sandbox_and_deny_conflicts_are_read_only_notes(self):
        """sandbox.enabled without playwright-cli/qa-mem excluded and conflicting permissions.deny rules are notes only."""
        self.config(**GOOD)
        settings = self.t / "home/.claude/settings.json"
        settings.parent.mkdir(parents=True)
        base = {"permissions": {"allow": doctor.PERMISSION_RULES}}
        settings.write_text(json.dumps(base))
        clean, out = self.run_doctor()
        self.assertNotIn("sandbox.enabled", out)
        self.assertNotIn("permissions.deny", out)

        for sandbox, want in (
            ({"enabled": True}, ("playwright-cli", "qa-mem")),
            ({"enabled": True, "excludedCommands": ["playwright-cli"]}, ("qa-mem",)),
            ({"enabled": True, "excludedCommands": ["qa-mem"]}, ("playwright-cli",)),
        ):
            body = json.dumps({**base, "sandbox": sandbox})
            settings.write_text(body)
            problems, out = self.run_doctor()
            self.assertEqual(problems, clean, sandbox)
            self.assertIn("note Claude Code sandbox.enabled", out, sandbox)
            self.assertIn("excludedCommands", out, sandbox)
            for cmd in want:
                self.assertIn(cmd, out.split("sandbox.enabled", 1)[1].splitlines()[0], (sandbox, cmd))
            self.assertEqual(settings.read_text(), body)  # strictly read-only

        for sandbox in (
            {"enabled": False},
            {"enabled": True, "excludedCommands": ["playwright-cli", "qa-mem"]},
            {"enabled": True, "excludedCommands": ["playwright-cli *", "qa-mem*"]},
            {"enabled": True, "excludedCommands": ["*"]},
        ):
            settings.write_text(json.dumps({**base, "sandbox": sandbox}))
            problems, out = self.run_doctor()
            self.assertEqual(problems, clean, sandbox)
            self.assertNotIn("sandbox.enabled", out, sandbox)

        for rule in ("Bash(playwright-cli *)", "Bash(qa-mem *)", "Bash(*)", "Bash", "Bash(qa-mem:*)"):
            body = json.dumps({"permissions": {"allow": doctor.PERMISSION_RULES, "deny": [rule]}})
            settings.write_text(body)
            problems, out = self.run_doctor()
            self.assertEqual(problems, clean, rule)
            self.assertIn("note Claude Code permissions.deny", out, rule)
            self.assertIn(rule, out, rule)
            self.assertEqual(settings.read_text(), body)

        settings.write_text(
            json.dumps({"permissions": {"allow": doctor.PERMISSION_RULES, "deny": ["Bash(rm *)", "Read(.env)"]}})
        )
        problems, out = self.run_doctor()
        self.assertEqual(problems, clean)
        self.assertNotIn("permissions.deny", out)
        self.assertEqual([p.name for p in settings.parent.iterdir()], ["settings.json"])
        self.assertEqual(len(doctor.PERMISSION_RULES), 10)  # global allow rules never widened

        settings.write_text(json.dumps({"permissions": {"allow": [], "deny": ["Bash"]}, "sandbox": {"enabled": True}}))
        os.environ["QA_SDET_HOST"] = "pi"
        out = self.run_doctor()[1]
        self.assertNotIn("sandbox.enabled", out)
        self.assertNotIn("permissions.deny", out)

    def test_missing_git_or_node_is_a_note(self):
        self.config(**GOOD)
        problems, out = self.run_doctor()
        self.assertIn("note git not on PATH  -> install git: code-map scans and .git/info/exclude use it\n", out)
        self.assertIn("note node not on PATH  -> install Node.js: playwright-cli runs on it\n", out)
        both, out = self.run_doctor(lambda n, *a, **k: f"/x/{n}" if n in ("git", "node") else None)
        self.assertNotIn(" not on PATH  -> install", out)
        self.assertEqual(both, problems)

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_the_profile_and_the_run_folder_are_looked_at_never_changed(self):
        self.config(**GOOD)
        profile = session.ensure_profile_dir()
        session.signed_in_stamp().write_text("2026-12-01 09:30\n")
        signed = "ok   signed-in profile present, from /qa-sdet:qa-login (expires with the app's session)"
        clean, out = self.run_doctor()
        self.assertIn(f"{signed}: signed in 2026-12-01 09:30\n", out)
        os.chmod(profile, 0o755)
        try:
            out = self.run_doctor()[1]
        finally:
            os.chmod(profile, 0o700)
        self.assertIn(
            f"FIX  browser profile folders readable only by you  -> chmod 700 {profile.parent} {profile}", out
        )
        sock = self.t / "run/playwright/cli" / ("0123456789abcdef-qa.sock")  # playwright-cli's: the session is open
        sock.parent.mkdir(parents=True)
        sock.write_text("")
        problems, out = self.run_doctor()
        self.assertIn("warm QA browser open (qa): runs reuse it and its sign-in; closes after 480 idle minutes", out)
        self.assertNotIn("close-all", out)  # 0.42: never told to close the warm sign-in
        self.assertEqual(problems, clean)
        login = sock.with_name("0123456789abcdef-qa-login.sock")
        login.write_text("")
        self.assertIn("note a /qa-sdet:qa-login sign-in window is open and holds the profile", self.run_doctor()[1])
        login.unlink()
        sock.unlink()
        self.assertFalse(self.home.exists())  # doctor never makes qa-out
        (self.t / "elsewhere").mkdir()
        self.home.symlink_to(self.t / "elsewhere")
        self.assertIn(
            f"FIX  qa-out is a real folder ({self.home} is a link or a file)  -> move {self.home} away",
            self.run_doctor()[1],
        )
        self.home.unlink()
        self.home.mkdir()
        stop = f"qa-mem marker stop {self.proj.resolve()}"
        for body, want in (
            ("{bad", f"note run marker qa-out/.active can't be read  -> {stop}\n"),
            (json.dumps({"expires": int(time.time()) - 60}), f"note run marker qa-out/.active expired  -> {stop}\n"),
            (
                json.dumps({"expires": int(time.time()) + 3600, "run_dir": str(self.home / "PROJ-1"), "slug": "s"}),
                "info QA run in progress (PROJ-1)\n",
            ),
        ):
            (self.home / ".active").write_text(body)
            problems, out = self.run_doctor()
            self.assertIn(want, out)
            self.assertEqual((problems, (self.home / ".active").read_text()), (clean, body))
        (self.home / ".active").unlink()
        (self.home / ".active").symlink_to(self.t / "elsewhere")  # the guard never follows it
        self.assertIn(f"FIX  run marker qa-out/.active is a file, not a link  -> {stop}\n", self.run_doctor()[1])

    def test_recent_trouble_in_the_plugin_log_is_a_note(self):
        self.config(**GOOD)
        self.home.mkdir()
        log = self.home / "plugin-log.jsonl"
        clean, out = self.run_doctor()
        self.assertNotIn("plugin log", out)
        self.assertFalse(log.exists())  # never made
        now = core.now()
        events = [
            {"ts": now, "type": "nudge"},
            {"ts": "2020-01-01T00:00:00Z", "type": "hook_error"},  # older than a week: past
            {"ts": now, "type": "hook_error", "hook": "posttooluse"},
            {"ts": now, "type": "notice", "kind": "build_unreadable", "detail": "first"},
            {"ts": now, "type": "notice", "kind": "build_unreadable", "detail": "no element matches footer .version"},
            *({"ts": now, "type": "denial", "layer": "claude-code"} for _ in range(3)),
            {"ts": now, "type": "denial", "layer": "guard"},  # the guard's own: by design
        ]
        log.write_text(json.dumps(events[0]) + "\n")
        self.assertNotIn("plugin log", self.run_doctor()[1])  # nothing to say
        log.write_text("".join(json.dumps(e) + "\n" for e in events) + "not json\n")
        before = log.read_bytes()
        problems, out = self.run_doctor()
        for want in (
            f"note plugin log has 1 unreadable line(s) ({log})  -> qa-mem plugin-log show",
            "note plugin log: 1 hook error(s) in the last 7 days  -> qa-mem plugin-log show --type hook_error",
            "note plugin log: the build read failed 2 time(s) in the last 7 days (latest: no element matches footer "
            ".version)  -> check buildSource in the config",
            "note plugin log: Claude Code denied 3 qa-sdet call(s) in the last 7 days  -> qa-mem setup-permissions",
        ):
            self.assertIn(want, out)
        # every allow rule in place: the classifier's own denials, which setup-permissions can't clear
        settings = self.t / "home/.claude/settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"permissions": {"allow": list(doctor.PERMISSION_RULES)}}))
        out = self.run_doctor()[1]
        self.assertIn(
            "note plugin log: Claude Code denied 3 qa-sdet call(s) in the last 7 days, with every qa-sdet allow rule "
            "in place  -> qa-mem plugin-log show --type denial",
            out,
        )
        self.assertNotIn("denied 3 qa-sdet call(s) in the last 7 days  -> qa-mem setup-permissions", out)
        self.assertEqual((problems, log.read_bytes()), (clean, before))

    def test_the_report_as_json_and_the_summary_line(self):
        self.config(**GOOD)
        problems, out = self.run_doctor(as_json=True)
        doc = json.loads(out)
        self.assertEqual(set(doc), {"ok", "problems", "warnings", "duration_ms", "checks"})
        self.assertEqual((doc["problems"], doc["ok"]), (problems, problems == 0))
        keys = {"id", "category", "status", "severity", "what", "fix", "ms"}
        self.assertTrue(all(set(c) == keys for c in doc["checks"]), doc["checks"])
        self.assertEqual(sum(c["status"] == "fix" for c in doc["checks"]), problems)
        self.assertEqual(sum(c["status"] == "warn" for c in doc["checks"]), doc["warnings"])
        sev = {"ok": "ok", "fix": "critical", "warn": "warning", "info": "info"}
        self.assertTrue(all(sev[c["status"]] == c["severity"] for c in doc["checks"]))
        self.assertEqual(doc["checks"][0]["id"], "python")
        text = self.run_doctor()[1].splitlines()
        self.assertEqual(len(text), len(doc["checks"]) + 1)
        n_ok = sum(c["status"] == "ok" for c in doc["checks"])
        self.assertRegex(text[-1], rf"^summary: {n_ok} ok, {problems} to fix, {doc['warnings']} notes? \(\d+ ms\)$")


class Browsers(Base):
    """Which browsers are installed, and the chosen one."""

    def test_browser_choice_detection_and_doctor(self):
        """Runs use the browser the user chose from what's installed (config `browser`), never an assumed Firefox."""
        import contextlib
        import io
        import shutil
        import subprocess

        tmp = Path(self.tmp.name)
        chrome = tmp / "chrome"
        chrome.write_text("")
        build = tmp / "webkit-1"
        build.mkdir()
        (build / "INSTALLATION_COMPLETE").write_text("")
        real_isfile, real_which, real_run = os.path.isfile, shutil.which, subprocess.run
        os.path.isfile = lambda x: (
            x == "/opt/google/chrome/chrome" or (str(x).endswith("INSTALLATION_COMPLETE") and real_isfile(x))
        )  # only the stub's browsers, not this machine's
        shutil.which = lambda name, *a, **k: "/x/playwright-cli" if name == "playwright-cli" else None

        def fake_run(cmd, *a, **k):
            out = (
                f"Install location: {build if 'webkit' in cmd else tmp / 'firefox-missing'}\n"
                if "install-browser" in cmd
                else ""
            )
            return type("R", (), {"returncode": 0, "stdout": out})()

        subprocess.run = fake_run
        try:
            got = doctor.installed_browsers()
            self.assertEqual(
                {k: v[0] for k, v in got.items()}, {"chrome": True, "msedge": False, "firefox": False, "webkit": True}
            )
            self.assertIn("playwright-cli install-browser firefox", got["firefox"][1])
            cfg = tmp / "config.json"
            real_cfg = core.CONFIG
            core.CONFIG = cfg
            try:
                for conf, want in (
                    ({}, "FIX  config has browser"),
                    ({"browser": "opera"}, "FIX  config browser 'opera'"),
                    ({"browser": "webkit"}, "ok   browser webkit installed"),
                    (
                        {"browser": "firefox"},
                        "FIX  browser firefox installed  -> playwright-cli install-browser firefox",
                    ),
                ):
                    cfg.write_text(json.dumps(conf))
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        doctor.doctor()
                    self.assertIn(want, buf.getvalue(), conf)
                    self.assertNotIn("Firefox installed", buf.getvalue())
            finally:
                core.CONFIG = real_cfg
        finally:
            os.path.isfile, shutil.which, subprocess.run = real_isfile, real_which, real_run

    def test_browser_detection_edge_cases(self):
        """Review findings: interrupted downloads, failed lookups, the browsers command."""
        import contextlib
        import io
        import shutil
        import subprocess

        tmp = Path(self.tmp.name)
        half = tmp / "firefox-9"
        half.mkdir()  # no INSTALLATION_COMPLETE: an interrupted download
        real_isfile, real_which, real_run = os.path.isfile, shutil.which, subprocess.run

        def runner(mode):
            def fake(cmd, *a, **k):
                if mode == "timeout" and "install-browser" in cmd:  # only the lookup fails; --version works
                    raise subprocess.TimeoutExpired(cmd, 30)
                out = f"Install location: {half}\n" if mode == "half" else "nothing useful\n"
                return type("R", (), {"returncode": 0, "stdout": out})()

            return fake

        shutil.which = lambda name, *a, **k: "/x/playwright-cli" if name == "playwright-cli" else None
        try:
            for mode, want in (
                ("half", "playwright-cli install-browser firefox"),
                ("timeout", "can't check: `playwright-cli"),
                ("noloc", "gave no install location"),
            ):
                subprocess.run = runner(mode)
                ok, how = doctor.installed_browsers(("firefox",))["firefox"]
                self.assertFalse(ok, mode)
                self.assertIn(want, how, mode)
            os.path.isfile = lambda x: x == "/opt/microsoft/msedge/msedge"
            got = doctor.installed_browsers(("chrome", "msedge"))
            self.assertEqual((got["chrome"][0], got["msedge"]), (False, (True, "/opt/microsoft/msedge/msedge")))
            os.path.isfile = real_isfile
            subprocess.run = runner("timeout")
            cfg, real_cfg = tmp / "config.json", core.CONFIG
            core.CONFIG = cfg
            try:
                cfg.write_text(json.dumps({"browser": "firefox"}))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    doctor.doctor()
                out = buf.getvalue()
                self.assertIn("info browser firefox: can't check", out)  # a failed lookup isn't a FIX
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli_mod.main(["browsers"]), 0)
                self.assertRegex(buf.getvalue(), r"(?m)^chrome +(installed|missing)")
            finally:
                core.CONFIG = real_cfg
        finally:
            os.path.isfile, shutil.which, subprocess.run = real_isfile, real_which, real_run


BROAD = ["Bash(qa-mem *)", "Bash(playwright-cli -s=qa *)", "Bash(playwright-cli -s=qa-login *)"]  # before 0.75


class SetupPermissions(Base):
    """`qa-mem setup-permissions`: print or merge the allow rules into Claude Code's settings, and take out the broad
    rules it once wrote (#38, ADR 0017)."""

    def test_print(self):
        code, out, _ = cli("setup-permissions")
        self.assertEqual((code, out.splitlines()), (0, doctor.PERMISSION_RULES))
        self.assertFalse(set(BROAD) & set(doctor.PERMISSION_RULES))  # no broad allow rule
        self.assertFalse((self.t / "home/.claude").exists())  # printing changes nothing

    def test_apply_removes_the_broad_rules_after_the_backup(self):
        s = self.t / "settings.json"
        old = {"permissions": {"allow": ["Bash(ls)", *BROAD, *doctor.PERMISSION_RULES]}}
        s.write_text(json.dumps(old))
        code, out, _ = cli("setup-permissions", "--settings", str(s), "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(s.read_text())["permissions"]["allow"], ["Bash(ls)", *doctor.PERMISSION_RULES])
        self.assertIn("removed from permissions.allow:\n" + "\n".join(BROAD), out)
        (backup,) = self.t.glob("settings.json.bak-*")
        self.assertEqual(json.loads(backup.read_text()), old)
        self.assertIn("nothing changed", cli("setup-permissions", "--settings", str(s), "--apply")[1])

    def test_merge_deep_json_and_same_second_backups(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "settings.json"
            f.write_text("[" * 200000 + "]" * 200000)
            with self.assertRaises(core.BadInput):
                doctor.merge_permissions(f)
            f.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
            doctor.merge_permissions(f, stamp="20261123000000")
            f.write_text(json.dumps({"permissions": {"allow": []}}))
            doctor.merge_permissions(f, stamp="20261123000000")
            self.assertEqual(len(list(Path(d).glob("settings.json.bak-20261123000000*"))), 2)  # first backup kept

    def test_merge_keeps_keys_no_dupes_backup_mode(self):
        s = self.t / "settings.json"
        s.write_text(
            json.dumps(
                {
                    "model": "x",
                    "permissions": {"allow": ["Bash(ls)", "Skill(qa-sdet:*)"], "deny": ["Bash(rm *)"]},
                    "hooks": {"a": 1},
                }
            )
        )
        os.chmod(s, 0o640)
        code, out, _ = cli("setup-permissions", "--settings", str(s), "--apply")
        self.assertEqual(code, 0)
        got = json.loads(s.read_text())
        self.assertEqual(got["model"], "x")
        self.assertEqual(got["hooks"], {"a": 1})
        self.assertEqual(got["permissions"]["deny"], ["Bash(rm *)"])
        allow = got["permissions"]["allow"]
        self.assertEqual(allow[:2], ["Bash(ls)", "Skill(qa-sdet:*)"])
        self.assertEqual(sorted(allow), sorted(set(allow)))
        self.assertEqual(set(allow), {"Bash(ls)"} | set(doctor.PERMISSION_RULES))
        self.assertNotIn("Skill(qa-sdet:*)", out)  # only what was added
        self.assertIn("Bash(acli jira workitem view *)", out)
        self.assertFalse(
            any(r.startswith("Agent(") or "python" in r for r in doctor.PERMISSION_RULES)
        )  # auto mode drops them
        # the config read every run is allowed, but never Edit/Write (allowedHosts is the guard's trust root)
        self.assertIn("Read(~/.config/qa-sdet/config.json)", doctor.PERMISSION_RULES)
        self.assertFalse(any(r.startswith(("Edit(", "Write(", "MultiEdit(")) for r in doctor.PERMISSION_RULES))
        self.assertEqual(stat.S_IMODE(s.stat().st_mode), 0o640)
        backups = list(self.t.glob("settings.json.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0].name, r"\.bak-\d{14}$")
        self.assertEqual(json.loads(backups[0].read_text())["permissions"]["allow"], ["Bash(ls)", "Skill(qa-sdet:*)"])
        code, out, _ = cli("setup-permissions", "--settings", str(s), "--apply")
        self.assertIn("nothing changed", out)
        self.assertEqual(json.loads(s.read_text())["permissions"]["allow"], allow)

    def test_missing_file_and_invalid_json(self):
        s = self.t / "home/.claude/settings.json"
        self.assertEqual(cli("setup-permissions", "--apply")[0], 0)  # default path under HOME
        self.assertEqual(json.loads(s.read_text()), {"permissions": {"allow": doctor.PERMISSION_RULES}})
        bad = self.t / "bad.json"
        bad.write_text('{"permissions": ')
        code, _, err = cli("setup-permissions", "--settings", str(bad), "--apply")
        self.assertEqual(code, 2)
        self.assertIn("isn't valid JSON", err)
        self.assertEqual(bad.read_text(), '{"permissions": ')
        self.assertEqual(list(self.t.glob("bad.json*")), [bad])  # no backup, no temp file
        bad.write_text('{"permissions": {"allow": "Bash(ls)"}}')
        self.assertEqual(cli("setup-permissions", "--settings", str(bad), "--apply")[0], 2)
        for text in (
            '{"x": NaN}',
            '{"x": -Infinity}',
            '{"x": 1e999}',
            '{"x": "\\ud800"}',
        ):  # Claude Code can't read these back
            bad.write_text(text)
            code, _, err = cli("setup-permissions", "--settings", str(bad), "--apply")
            self.assertEqual(code, 2, text)
            self.assertIn("nothing changed", err)
            self.assertEqual(bad.read_text(), text)
            self.assertEqual(
                sorted(p.name for p in self.t.iterdir() if p.name.startswith((".bad", "bad"))), ["bad.json"]
            )

    def test_unwritable_folder_changes_nothing(self):
        d = self.t / "cfg"
        d.mkdir()
        s = d / "settings.json"
        s.write_text("{}")
        os.chmod(d, 0o555)
        try:
            code, _, err = cli("setup-permissions", "--settings", str(s), "--apply")
        finally:
            os.chmod(d, 0o755)
        self.assertEqual((code, s.read_text()), (2, "{}"))
        self.assertIn("can't write", err)
        self.assertEqual([p.name for p in d.iterdir()], ["settings.json"])  # no backup, no temp file

    def test_empty_settings_path_is_an_error(self):
        self.assertEqual(cli("setup-permissions", "--apply", "--settings=")[0], 2)
        self.assertEqual(cli("setup-permissions", "--apply", "--settings", "")[0], 2)
        self.assertFalse((self.t / "home" / ".claude").exists())

    def test_round2_doctor_dangling_backup_prefix_and_decoding(self):
        # M6: dangling backup symlink is never written through
        s = self.t / "settings.json"
        s.write_text("{}")
        victim = self.t / "dangling-victim"
        (self.t / "settings.json.bak-20261124000000").symlink_to(victim)
        doctor.merge_permissions(s, stamp="20261124000000")
        self.assertFalse(victim.exists())
        # L4: non-ASCII jiraKeyPrefix 'ß' fails doctor check (matching workspace.expand_keys)
        good = dict(
            app="x",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.x.com",
            buildSource={"type": "selector", "value": "footer"},
        )
        self.config(**good, jiraKeyPrefix="ß")
        out = io.StringIO()
        with mock.patch("shutil.which", lambda *a, **k: None), contextlib.redirect_stdout(out):
            doctor.doctor()
        self.assertIn("FIX  jiraKeyPrefix is a Jira project key", out.getvalue())
        # L6: installed_browsers passes errors='replace' so non-UTF-8 output never crashes
        with (
            mock.patch("shutil.which", return_value="/x/playwright-cli"),
            mock.patch("subprocess.run", return_value=done(0, out="")) as mrun,
        ):
            doctor.installed_browsers(("firefox",))
        self.assertEqual(mrun.call_args.kwargs.get("errors"), "replace")

    def test_broad_allow_spellings_crlf_backup_dup_keys_and_dangling_symlink(self):
        """#152: all broad allow spellings flagged by doctor and reported by setup-permissions; legacy rules with
        whitespace removed; CRLF backup preserves exact bytes; duplicate JSON keys and dangling symlinks refused."""
        settings = self.t / "home/.claude/settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        other_broad = [
            "Bash(qa-mem:*)",
            "Bash(qa-mem*)",
            "Bash(playwright-cli *)",
            "Bash(playwright-cli:*)",
            "Bash(playwright-cli -s=qa:*)",
            "Bash(*)",
        ]
        legacy_ws = ["Bash(qa-mem *) ", " Bash(playwright-cli -s=qa *)"]
        settings.write_text(
            json.dumps({"permissions": {"allow": [*doctor.PERMISSION_RULES, *other_broad, *legacy_ws]}})
        )

        out = io.StringIO()
        with mock.patch("shutil.which", lambda *a, **k: None), contextlib.redirect_stdout(out):
            doctor.doctor()
        doc_out = out.getvalue()
        for rule in (*other_broad, "Bash(qa-mem *)", "Bash(playwright-cli -s=qa *)"):
            self.assertIn(f"FIX  no broad qa-sdet allow rule in {settings} (found {rule})", doc_out)

        code, apply_out, err = cli("setup-permissions", "--settings", str(settings), "--apply")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("removed from permissions.allow", apply_out)
        self.assertIn("broad allow rule(s) still in permissions.allow", apply_out)
        self.assertNotIn("no broad rule", apply_out)
        # Re-running with only custom broad rules still refuses to claim "no broad rule"
        code2, apply_out2, _ = cli("setup-permissions", "--settings", str(settings), "--apply")
        self.assertEqual(code2, 0)
        self.assertNotIn("no broad rule", apply_out2)
        for rule in other_broad:
            self.assertIn(rule, apply_out2)

        # Exact-byte CRLF backup
        crlf = self.t / "crlf.json"
        raw_crlf = b'{\r\n  "permissions": {\r\n    "allow": []\r\n  }\r\n}\r\n'
        crlf.write_bytes(raw_crlf)
        doctor.merge_permissions(crlf, stamp="20261208000000")
        self.assertEqual((self.t / "crlf.json.bak-20261208000000").read_bytes(), raw_crlf)

        # Duplicate top-level permissions key refused untouched
        dup = self.t / "dup.json"
        dup_text = '{"permissions": {"allow": ["Bash(ls)"]}, "permissions": {"allow": []}}'
        dup.write_text(dup_text)
        with self.assertRaisesRegex(core.BadInput, "duplicate key"):
            doctor.merge_permissions(dup)
        self.assertEqual(dup.read_text(), dup_text)

        # Dangling settings symlink refused by --apply and named by doctor
        dangling = self.t / "home/.claude/settings.json"
        dangling.unlink()
        missing_target = self.t / "nowhere/settings.json"
        dangling.symlink_to(missing_target)
        with self.assertRaisesRegex(core.BadInput, "dangling symlink"):
            doctor.merge_permissions(dangling)
        self.assertFalse(missing_target.exists())
        out2 = io.StringIO()
        with mock.patch("shutil.which", lambda *a, **k: None), contextlib.redirect_stdout(out2):
            doctor.doctor()
        self.assertIn("dangling symlink", out2.getvalue())


if __name__ == "__main__":
    unittest.main()
