"""The `qa` browser session (qa_sdet.session): `browser-open`, `session-check` and `page-start`."""

import json
import os
import shutil
import socket
import stat
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import SESSION_CFG, Base, FakeBrowser, cli, cli_mod, core, done

from qa_sdet import run_folder, session

NO_HITS = done(0, out=json.dumps({"top": {"v": [], "frames": 0}, "frames": []}) + "\n")  # probe broken: nothing


def notices(home):
    """The notices in a project's plugin log."""
    log = home / "plugin-log.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines()] if log.is_file() else []
    return [r for r in rows if r["type"] == "notice"]


def raw(value):
    """What `playwright-cli --raw eval` prints for a script that returns JSON.stringify(value)."""
    return done(0, out=json.dumps(json.dumps(value)) + "\n")


class PageScript(Base):
    """session.page_script, the one call that runs a page script: its data enters as one JSON literal, its answer comes
    back decoded, or as a named failure (the browser closed, the tool failed with its message, no answer)."""

    def answer(self, *replies, script="async page => { const D = __DATA__; return D; }", **kw):
        with FakeBrowser(list(replies)) as b:
            return session.page_script(script, **kw), b.calls

    def test_a_run_code_gets_its_data_as_one_json_literal_and_its_object_decoded(self):
        data = {"x": "'); process.exit(1); //"}
        for out in (json.dumps(json.dumps({"n": 2})), json.dumps({"n": 2})):  # --raw prints it quoted or not
            with self.subTest(out=out):
                got, calls = self.answer(done(0, out=out + "\n"), data=data)
                self.assertEqual((got.data, got.failure, got.said), ({"n": 2}, "", ""))
                self.assertEqual(
                    calls,
                    [["playwright-cli", "-s=qa", "--raw", "run-code",
                      f"async page => {{ const D = {json.dumps(data)}; return D; }}"]],
                )  # fmt: skip

    def test_an_eval_runs_on_its_target_and_its_string_or_object_comes_back(self):
        got, calls = self.answer(done(0, out='"https://qa.example.com/form"\n'), script="location.href")
        self.assertEqual(got.data, "https://qa.example.com/form")
        self.assertEqual(calls, [["playwright-cli", "-s=qa", "--raw", "eval", "location.href"]])
        got, calls = self.answer(raw({"v": "Saved"}), script="el => el.innerText", target="getByRole('status')")
        self.assertEqual(got.data, {"v": "Saved"})
        self.assertEqual(calls[0][3:], ["eval", "el => el.innerText", "getByRole('status')"])

    def test_every_closed_browser_wording_is_closed(self):
        for reply in (
            done(0, out="### Error: The browser 'qa' is not open, please run open first\n"),
            done(1, err="Error: Target page, context or browser has been closed"),
            done(1, err="browser has been closed"),
            done(1, err="Error: connect ECONNREFUSED /tmp/pw.sock"),
        ):
            said = (reply.stderr or reply.stdout).strip()
            with self.subTest(said=said):
                got, _ = self.answer(reply)
                self.assertEqual((got.data, got.failure, got.said), (None, session.CLOSED, said))

    def test_a_tool_that_failed_says_so_with_its_message(self):
        for reply, said in (
            (done(1, err="boom\n"), "boom"),
            (done(0, out="### Error\nstrict mode violation"), "### Error\nstrict mode violation"),
            (
                done(
                    1,
                    err='Error: strict mode violation: getByText("Store") resolved to 2 elements:\n 1) <p>The store is not open today</p>',
                ),
                "The store is not open today",
            ),
            (done(1, err="Error: page.evaluate: Error: The dialog is not open"), "The dialog is not open"),
            (subprocess.TimeoutExpired("playwright-cli", 30), "timed out"),
            (FileNotFoundError("playwright-cli"), "playwright-cli"),
        ):
            with self.subTest(said=said):
                got, _ = self.answer(reply)
                self.assertEqual((got.data, got.failure), (None, session.TOOL_FAILED))
                self.assertIn(said, got.said)
                self.assertEqual(got.why(), got.said)
        got, _ = self.answer(done(2))  # it printed nothing: say so, not its exit code alone
        self.assertEqual(
            (got.failure, got.said, got.why()), (session.TOOL_FAILED, "", "the browser tool printed nothing")
        )

    def test_anything_but_an_answer_is_no_answer(self):
        for out, script in (("", None), ("Ran it", None), ('"text"', None), ("3", "1 + 2"), ("Ran it", "1")):
            with self.subTest(out=out, script=script):
                kw = {"script": script} if script else {}
                got, _ = self.answer(done(0, out=out + "\n"), **kw)
                self.assertEqual((got.data, got.failure, got.said), (None, session.NO_ANSWER, out))
                self.assertEqual(got.why(), f"no answer from the page: {out or 'it printed nothing'}")
                self.assertIsNone(got.obj)
        self.assertEqual(session.PageAnswer(data={"n": 1}).obj, {"n": 1})
        self.assertIsNone(session.PageAnswer(data="text").obj)


class DirectClient(Base):
    """playwright-cli's own entry loads ~7 MB of bundles before it runs the client (~200 ms a call); the client started
    with node directly runs the same command in ~35 ms. A missing client or one that fails to start falls back."""

    def setUp(self):
        super().setUp()
        os.environ.pop(session.CLIENT_ENV, None)  # the sandbox switches it off for the other tests
        session._client_found.clear()
        self.addCleanup(session._client_found.clear)
        bin_dir, pkg = self.t / "bin", self.t / "lib/node_modules/@playwright/cli"
        self.client = pkg / "node_modules/playwright-core/lib/tools/cli-client/cli.js"
        self.client.parent.mkdir(parents=True)
        self.client.write_text("// the client")
        (pkg / "playwright-cli.js").write_text("#!/usr/bin/env node\n")
        bin_dir.mkdir()
        (bin_dir / "playwright-cli").symlink_to(pkg / "playwright-cli.js")
        self.node = bin_dir / "node"
        self.node.write_text("#!/bin/sh\n")
        for f in (self.node, pkg / "playwright-cli.js"):
            f.chmod(0o755)
        os.environ["PATH"] = str(bin_dir)

    def test_the_client_is_started_with_node_when_it_is_there(self):
        self.assertEqual(
            session.pw_argv(["-s=qa", "snapshot"]), [str(self.node), str(self.client), "-s=qa", "snapshot"]
        )
        with mock.patch.object(subprocess, "run", return_value=done(0, out="### Page")) as run:
            self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page"))
        self.assertEqual(run.call_args.args[0][:3], [str(self.node), str(self.client), "-s=qa"])

    def test_playwright_cli_itself_when_the_client_is_missing_or_switched_off(self):
        os.environ[session.CLIENT_ENV] = "0"
        self.assertEqual(session.pw_argv(["-s=qa", "snapshot"]), ["playwright-cli", "-s=qa", "snapshot"])
        del os.environ[session.CLIENT_ENV]
        self.client.unlink()
        self.assertEqual(session.pw_argv(["-s=qa", "snapshot"]), ["playwright-cli", "-s=qa", "snapshot"])

    def test_a_client_that_fails_to_start_falls_back_for_the_rest_of_the_call(self):
        broken = done(
            1,
            err=f"node:internal/modules/cjs/loader:1228\nError: Cannot find module '../../bootstrap'\nRequire stack:\n- {self.client}",
        )
        with mock.patch.object(subprocess, "run", side_effect=[broken, done(0, out="### Page")]) as run:
            r = session.pw_run(["-s=qa", "snapshot"], {}, 5)
        self.assertEqual((r.returncode, r.stdout), (0, "### Page"))
        self.assertEqual([c.args[0][0] for c in run.call_args_list], [str(self.node), "playwright-cli"])
        self.assertEqual(session.pw_argv(["-s=qa", "snapshot"])[0], "playwright-cli")  # remembered
        session._client_found.clear()
        with mock.patch.object(subprocess, "run", side_effect=[OSError("no node"), done(0)]) as run:
            session.pw_run(["-s=qa", "snapshot"], {}, 5)
        self.assertEqual([c.args[0][0] for c in run.call_args_list], [str(self.node), "playwright-cli"])

    def test_a_client_that_fails_to_start_is_logged_once(self):  # every call after it pays playwright-cli's start
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        broken = done(1, err="Error: Cannot find module '../../bootstrap'")
        with mock.patch.object(subprocess, "run", side_effect=[broken, done(0), done(0)]):
            session.pw_run(["-s=qa", "snapshot"], {}, 5)
            session.pw_run(["-s=qa", "snapshot"], {}, 5)
        self.assertEqual([n["kind"] for n in notices(self.home)], ["pw_client_fallback"])
        self.assertIn("Cannot find module", notices(self.home)[0]["detail"])

    def test_concurrent_fallback_switches_once_and_logs_one_notice(self):
        """Concurrent workers hitting a broken direct client simultaneously switch _client_found['argv'] = None
        without raising and log pw_client_fallback once (never once per worker)."""
        import threading
        from concurrent.futures import ThreadPoolExecutor

        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)

        def run_case(fail_direct):
            session._client_found.clear()
            (self.home / "plugin-log.jsonl").unlink(missing_ok=True)
            barrier = threading.Barrier(4, timeout=5)
            seen_node = 0
            lock = threading.Lock()

            def fake_run(cmd, **kw):
                nonlocal seen_node
                if cmd[0] == str(self.node):
                    with lock:
                        seen_node += 1
                    barrier.wait()
                    return fail_direct()
                self.assertEqual(cmd[0], "playwright-cli")
                return done(0, out="### Page")

            with (
                mock.patch.object(subprocess, "run", side_effect=fake_run),
                ThreadPoolExecutor(max_workers=4) as pool,
            ):
                futs = [pool.submit(session.pw_run, ["-s=qa", "snapshot"], {}, 5) for _ in range(4)]
                results = [f.result() for f in futs]
            self.assertEqual([(r.returncode, r.stdout) for r in results], [(0, "### Page")] * 4)
            self.assertEqual(seen_node, 4)
            self.assertIsNone(session._client_found["argv"])
            self.assertEqual(session.pw_argv(["-s=qa", "snapshot"])[0], "playwright-cli")
            self.assertEqual([n["kind"] for n in notices(self.home)], ["pw_client_fallback"])
            # later calls skip the broken direct client altogether
            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                r = session.pw_run(["-s=qa", "snapshot"], {}, 5)
            self.assertEqual((r.returncode, r.stdout, seen_node), (0, "### Page", 4))

        for label, fail_direct in (
            ("module", lambda: done(1, err="Error: Cannot find module '../../bootstrap'")),
            ("oserror", lambda: (_ for _ in ()).throw(OSError("no node"))),
        ):
            with self.subTest(kind=label):
                run_case(fail_direct)

    def test_no_command_goes_over_the_daemons_socket(self):  # 0.37: its private protocol is no longer spoken

        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("a socket was opened")),
            mock.patch.object(subprocess, "run", return_value=done(0, out="### Page")) as run,
        ):
            self.assertEqual(session.pw_run(["-s=qa", "snapshot"], {}, 5).stdout, "### Page")
        self.assertEqual(run.call_args.args[0][:2], [str(self.node), str(self.client)])
        for name in ("_socket_run", "_DaemonLink", "_minimist", "_client_info", "_workspace", "_close_sockets"):
            self.assertFalse(hasattr(session, name), name)

    def test_a_command_that_fails_is_not_run_again(self):
        closed = done(1, err="The browser 'qa' is not open, please run open first")
        with mock.patch.object(subprocess, "run", return_value=closed) as run:
            r = session.pw_run(["-s=qa", "click", "e1"], {}, 5)
        self.assertEqual((r.returncode, run.call_count), (1, 1))

    def test_doctor_says_which_way_it_runs(self):
        import contextlib
        import io

        from qa_sdet import doctor

        for switch, said in (("1", f"started directly ({self.client})"), ("0", "through playwright-cli")):
            os.environ[session.CLIENT_ENV] = switch
            out = io.StringIO()
            with (
                mock.patch.object(subprocess, "run", return_value=done(0, out="0.1.24")),
                contextlib.redirect_stdout(out),
            ):
                doctor.doctor()
            self.assertIn(f"info playwright-cli client: {said}", out.getvalue())


class BrowserOpen(Base):
    """`qa-mem browser-open`: playwright-cli on the qa-sdet profile."""

    def test_command_env_and_profile(self):
        self.config(browser="msedge")
        with (
            mock.patch.object(subprocess, "run", return_value=done(3)) as run,
            mock.patch.dict(os.environ, PLAYWRIGHT_MCP_STORAGE_STATE="/tmp/s.json", PLAYWRIGHT_MCP_ISOLATED="true"),
        ):
            code = cli_mod.main(["browser-open", "--session", "qa-login", "--headed", "https://qa.example/"])
        self.assertEqual(code, 3)  # playwright-cli's exit code
        profile = session.profile_dir({"browser": "msedge"})  # this config's own profile (0.42: no shared `main`)
        self.assertEqual(profile.parent, core.DATA_DIR / "profiles")
        argv, kw = run.call_args
        self.assertEqual(
            argv[0],
            [
                "playwright-cli",
                "-s=qa-login",
                "open",
                "--browser=msedge",
                "--profile",
                str(profile),
                "--headed",
                "https://qa.example/",
            ],
        )
        self.assertNotIn("PLAYWRIGHT_MCP_STORAGE_STATE", kw["env"])
        self.assertNotIn("PLAYWRIGHT_MCP_ISOLATED", kw["env"])  # made the profile launch fail live
        close = run.call_args_list[0][0][0]
        self.assertEqual(close, ["playwright-cli", "-s=qa", "close"])  # the other session on profiles/main stops
        self.assertEqual(run.call_count, 2)
        for d in (profile, profile.parent):
            self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        with mock.patch.object(subprocess, "run", return_value=done(0)) as run:
            self.assertEqual(cli_mod.main(["browser-open"]), 0)
        self.assertEqual(
            run.call_args[0][0],
            [
                "playwright-cli",
                "-s=qa",
                "open",
                "--browser=msedge",
                "--profile",
                str(profile),
                "--idle-timeout=28800000",
            ],
        )  # the warm run browser, kept open between runs, shuts itself after 8 idle hours (the sign-in window never)
        self.assertEqual(run.call_count, 1)  # qa-login isn't open: nothing to close (the test after next)

    TUNED = {
        "PLAYWRIGHT_MCP_WEBMCP": "false",
        "PLAYWRIGHT_MCP_CONSOLE_LEVEL": "error",
        "PLAYWRIGHT_MCP_CODEGEN": "none",
        "NO_UPDATE_NOTIFIER": "1",
        "PLAYWRIGHT_MCP_OUTPUT_MAX_SIZE": str(20 * 1024 * 1024),  # .playwright-cli/ stays bounded on a long run
    }

    @staticmethod
    def socket(name):  # a session playwright-cli holds open: its socket, where it puts them
        d = Path(os.environ["XDG_RUNTIME_DIR"]) / "playwright" / "cli"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"0123456789abcdef-{name}.sock").touch()

    def test_every_session_opens_tuned_and_the_explorers_waits_the_default_settle(self):
        """Found by the perf review: every action printed its Playwright code, scanned each frame for tools the page
        registers and logged every console message to disk, and an open could wait on `npm view`. The session's daemon
        reads these when it opens (the explorer's own calls get them too); Node caches its compiled code. The explorer's
        session keeps playwright-cli's 500 ms settle: at 200 ms a click on a filter that waits 300 ms (debounced) read
        the old list (tests/fixture/search.html); a session nobody clicks in waits none."""
        self.config(browser="chrome")
        want = {**self.TUNED, "NODE_COMPILE_CACHE": str(core.DATA_DIR / "node-cache")}
        with (
            mock.patch.object(subprocess, "run", return_value=done(0)) as run,
            mock.patch.dict(
                os.environ,
                PLAYWRIGHT_MCP_TIMEOUT_SETTLE="9",
                PLAYWRIGHT_MCP_CODEGEN="python",
                PLAYWRIGHT_MCP_OUTPUT_MAX_SIZE="1",  # the user's: replaced by ours
            ),
        ):
            self.assertEqual(cli_mod.main(["browser-open"]), 0)
            env = run.call_args[1]["env"]
            self.assertEqual({k: env.get(k) for k in want}, want)
            self.assertNotIn("PLAYWRIGHT_MCP_TIMEOUT_SETTLE", env)  # inherited: gone; the default holds
            self.assertEqual({k: session.pw_env().get(k) for k in want}, want)
            self.assertNotIn("PLAYWRIGHT_MCP_TIMEOUT_SETTLE", session.pw_env())
            self.assertEqual(session.pw_env(settle=0)["PLAYWRIGHT_MCP_TIMEOUT_SETTLE"], "0")
            self.config(**SESSION_CFG)
            run.reset_mock()
            run.return_value = done(0, out='{"host":"qa.example.com","hasPassword":false}')
            cli("session-check")  # opens, checks and closes: nothing to wait for
            opened = next(c for c in run.call_args_list if c[0][0][2] == "open")
            self.assertEqual(opened[1]["env"]["PLAYWRIGHT_MCP_TIMEOUT_SETTLE"], "0")
            run.reset_mock()
            cli("page-start", "https://qa.example.com/app/form")  # the explorer's session
            opened = next(c for c in run.call_args_list if c[0][0][2] == "open")
            self.assertNotIn("PLAYWRIGHT_MCP_TIMEOUT_SETTLE", opened[1]["env"])
            run.reset_mock()
            cfg, hosts = session.qa_config("test")
            session.start_at(cfg, hosts, "https://qa.example.com/app/form", settle=0)  # the crawl's
            opened = next(c for c in run.call_args_list if c[0][0][2] == "open")
            self.assertEqual(opened[1]["env"]["PLAYWRIGHT_MCP_TIMEOUT_SETTLE"], "0")

    def test_the_qa_login_session_is_closed_only_when_it_is_open(self):
        """Found by the perf review: every open of the `qa` session ran `playwright-cli -s=qa-login close` (a Node
        start) though qa-login is almost never open. It runs when its socket exists, or when the profile is in use."""
        self.config(browser="chrome")
        opens = lambda run: [c[0][0][1:3] for c in run.call_args_list]
        with mock.patch.object(subprocess, "run", return_value=done(0)) as run:
            self.assertEqual(cli("browser-open")[0], 0)
        self.assertEqual(opens(run), [["-s=qa", "open"]])
        self.socket("qa-login")
        with mock.patch.object(subprocess, "run", return_value=done(0)) as run:
            self.assertEqual(cli("browser-open")[0], 0)
        self.assertEqual(opens(run), [["-s=qa-login", "close"], ["-s=qa", "open"]])
        for f in (Path(os.environ["XDG_RUNTIME_DIR"]) / "playwright" / "cli").iterdir():
            f.unlink()
        in_use = done(1, err="Error: Browser is already in use for /x/profiles/main, use --isolated")
        with mock.patch.object(subprocess, "run", side_effect=[in_use, done(0), done(0, out="opened")]) as run:
            self.assertEqual(cli("browser-open")[:2], (0, "opened"))  # no socket seen: closed on the retry
        self.assertEqual(opens(run), [["-s=qa", "open"], ["-s=qa-login", "close"], ["-s=qa", "open"]])
        with mock.patch.object(subprocess, "run", side_effect=[in_use, done(0), in_use]) as run:
            code, _, err = cli("browser-open")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("browser profile in use"), err)  # one retry, then the reason
        with mock.patch.object(subprocess, "run", return_value=done(0)) as run:
            cli("browser-open", "--session", "qa-login", "--headed")
        self.assertEqual(opens(run), [["-s=qa", "close"], ["-s=qa-login", "open"]])  # a sign-in closes a run's browser

    def test_profile_in_use_says_close_the_other_browser(self):  # playwright-cli's hint was --isolated (no login)
        self.config(browser="chrome")
        msg = "Error: Browser is already in use for /x/profiles/main, use --isolated to run multiple instances"
        with mock.patch.object(subprocess, "run", side_effect=[done(0, out=msg), done(0), done(0, out=msg)]):
            code, out, err = cli("browser-open", "https://qa.example/")  # in use after qa-login's close too
        self.assertEqual(code, 1)  # an error even if playwright-cli exited 0
        self.assertTrue(err.startswith("browser profile in use: another qa-sdet browser holds this app's profile"), err)
        self.assertIn("qa-mem session-close", err)
        self.assertIn(msg, out)  # the original output is still shown
        self.socket("qa-login")
        with mock.patch.object(subprocess, "run", side_effect=[OSError("gone"), done(0, out="opened")]):
            self.assertEqual(cli("browser-open")[:2], (0, "opened"))  # a failing close never blocks the open

    def test_errors_start_with_their_category(self):  # the explorer and qa-login report these three as they are
        self.config(browser="chrome")
        for out, err, code, first in (
            (
                "### Error\nbrowserType.launchPersistentContext: Chromium distribution 'chrome' is not found at "
                "/opt/google/chrome/chrome\n",
                "",
                1,
                "browser chrome can't start: browserType.launchPersistentContext: Chromium distribution 'chrome' is not found",
            ),
            (
                "",
                "Error: Executable doesn't exist at /x/ms-playwright/chrome-1/chrome\n",
                1,
                "browser chrome can't start: Error: Executable doesn't exist",
            ),
            ("", "Error: daemon is not responding\n", 1, "browser tool failed: Error: daemon is not responding"),
            ("", "", 7, "browser tool failed: playwright-cli exited 7"),
        ):
            with mock.patch.object(subprocess, "run", side_effect=[done(code, out=out, err=err)]):
                got, _, e = cli("browser-open", "https://qa.example/")
            self.assertEqual(got, code)
            self.assertTrue(e.startswith(first), (e, first))
            self.assertTrue(e.splitlines()[0].startswith(first), e)  # the first line, not just somewhere
            self.assertIn(err.strip(), e)  # playwright-cli's own text follows the category line
        with mock.patch.object(subprocess, "run", side_effect=[OSError("gone")]):
            code, _, e = cli("browser-open")
        self.assertEqual(code, 2)
        self.assertTrue(e.startswith("browser tool failed: can't run playwright-cli (gone)"), e)
        with mock.patch.object(subprocess, "run", side_effect=[done(0, out="opened", err="warning: x\n")]):
            self.assertEqual(cli("browser-open"), (0, "opened", "warning: x\n"))  # success: no category line

    def test_refusals(self):
        with mock.patch.object(subprocess, "run") as run:
            self.config(browser="safari")
            self.assertEqual(cli("browser-open", "https://x")[0], 2)
            self.config(browser="chrome")
            self.assertEqual(cli("browser-open", "--session", "other")[0], 2)
            self.assertEqual(cli("browser-open", "--profile", "/tmp/x")[0], 2)
            self.assertEqual(cli("browser-open", "a", "b")[0], 2)
        run.assert_not_called()

    def test_config_errors_say_where_and_signal_exit(self):  # "got None" named no file; -15 became exit 241
        with mock.patch.object(subprocess, "run") as run:
            core.CONFIG.unlink(missing_ok=True)
            code, _, err = cli("browser-open")
            self.assertEqual(code, 2)
            self.assertIn(f"{core.CONFIG} is missing", err)
            core.CONFIG.parent.mkdir(parents=True, exist_ok=True)
            core.CONFIG.write_text("{bad")
            self.assertIn("isn't valid JSON", cli("browser-open")[2])
            self.config(browser="opera")
            self.assertIn(f'set "browser" in {core.CONFIG}', cli("browser-open")[2])
        run.assert_not_called()
        self.config(browser="chrome")
        with mock.patch.object(subprocess, "run", return_value=done(-15)):
            self.assertEqual(cli_mod.main(["browser-open"]), 143)


class ScopedProfiles(Base):
    """One profile per app, qaBaseUrl origin and browser, under DATA_DIR/profiles/<key>; the old shared `main` moves
    into the config's place once; a profile lock for its open, close and reset; the warm browser's idle time; the sign-in
    window's User-Agent for the headless browser."""

    def test_each_app_environment_and_browser_signs_in_on_its_own(self):
        base = {"app": "traffic-ui", "qaBaseUrl": "https://qa.example.com/app", "browser": "chrome"}
        keys = {
            session.profile_key(base),
            session.profile_key({**base, "app": "billing"}),
            session.profile_key({**base, "qaBaseUrl": "https://staging.example.com"}),
            session.profile_key({**base, "browser": "msedge"}),
            session.profile_key({**base, "qaBaseUrl": "http://qa.example.com"}),  # another scheme: another origin
        }
        self.assertEqual(len(keys), 5)
        for same in (
            "https://QA.example.com:443/other",
            "https://qa.example.com",
        ):  # an origin, any path, the default port
            self.assertEqual(session.profile_key({**base, "qaBaseUrl": same}), session.profile_key(base))
        for key in keys | {session.profile_key({"app": "x" * 90, "qaBaseUrl": "not a url", "browser": "webkit"})}:
            self.assertRegex(key, r"^[a-z0-9][a-z0-9_-]{1,79}$")
        self.assertTrue(session.profile_key(base).startswith("traffic-ui-qa-example-com-chrome-"))
        self.assertEqual(session.profile_key({}), "main")
        self.assertEqual(session.profile_key(None), "main")

    def test_the_old_main_profile_becomes_the_configs_once_with_its_sign_in(self):
        cfg = {"app": "x", "qaBaseUrl": "https://qa.example.com", "browser": "chrome"}
        root = core.DATA_DIR / "profiles"
        (root / "main/Default").mkdir(parents=True)
        (root / "main/Default/Cookies").write_text("c")
        (root / ".signed-in").write_text("2026-12-01 09:00\n")
        (root / ".qa-open.json").write_text(json.dumps({"browser": "chrome", "settle": None, "headed": False}))
        self.assertEqual(session.legacy_profile(cfg), root / "main")  # read only: nothing moved yet
        self.assertTrue((root / "main").is_dir())
        p = session.ensure_profile_dir(cfg)
        self.assertEqual(p, root / session.profile_key(cfg))
        self.assertEqual((p / "Default/Cookies").read_text(), "c")
        self.assertFalse((root / "main").exists())
        self.assertEqual(session.signed_in_stamp(cfg).read_text(), "2026-12-01 09:00\n")
        self.assertFalse((root / ".qa-open.json").exists())
        self.assertEqual(session.read_profile_meta(cfg)["migrated_from"], "main")
        for f in (p, root):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(session.profile_meta_path(cfg).stat().st_mode), 0o600)

    def test_main_stays_when_it_is_another_engines_or_another_profile_exists(self):
        root = core.DATA_DIR / "profiles"
        (root / "main").mkdir(parents=True)
        (root / "main/prefs.js").write_text("firefox")
        chrome = {"app": "x", "qaBaseUrl": "https://qa.example.com", "browser": "chrome"}
        self.assertIsNone(session.legacy_profile(chrome))
        session.ensure_profile_dir(chrome)
        self.assertTrue((root / "main/prefs.js").exists())  # a Firefox profile never becomes Chrome's
        firefox = {**chrome, "browser": "firefox"}
        self.assertIsNone(session.legacy_profile(firefox))  # Chrome's own profile exists now: main isn't the only one

    def test_a_browser_opened_for_another_config_is_never_reused_as_this_ones(self):  # review: a stamp per profile
        a, b = dict(SESSION_CFG), {**SESSION_CFG, "app": "billing"}  # outlived its browser: one `qa` browser is open
        for cfg in (a, b):
            self.config(**cfg)
            with mock.patch.object(subprocess, "run", return_value=done(0)):
                self.assertEqual(cli("browser-open")[0], 0)
        with mock.patch.object(session, "session_open", return_value=True):
            self.assertTrue(session.warm_open(core.config()))  # billing's, open now
            self.config(**a)
            self.assertFalse(session.warm_open(core.config()))

    def test_the_old_main_profile_moves_only_once_the_browser_on_it_closed(self):
        self.config(**SESSION_CFG)
        root = session.profiles_root()
        (root / "main/Default").mkdir(parents=True)
        (root / ".signed-in").write_text("2026-12-01 09:00\n")
        seen = []

        def run(cmd, **kw):
            if cmd[-2:] == ["-s=qa", "close"]:
                seen.append((root / "main").is_dir())
            return done(0)

        with (
            mock.patch.object(subprocess, "run", side_effect=run),
            mock.patch.object(session, "session_open", side_effect=lambda n: n == "qa" and not seen),
        ):
            self.assertEqual(cli("browser-open", "--session", "qa-login", "--headed")[0], 0)
        self.assertEqual(seen, [True])  # closed while main was still where its browser had it
        self.assertFalse((root / "main").exists())
        self.assertFalse(session.signed_in_stamp().exists())  # a new sign-in starts, whatever main said

    def test_the_lock_waits_then_says_the_profile_is_busy_and_nests_in_one_process(self):
        import fcntl

        cfg = {"app": "x", "browser": "chrome"}
        with session.profile_lock(cfg), session.profile_lock(cfg):  # login-finish opens a browser inside its own lock
            pass
        session.profiles_root().mkdir(parents=True, exist_ok=True)
        held = os.open(session.profiles_root() / f".{session.profile_key(cfg)}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(held, fcntl.LOCK_EX)  # another process's open, close or reset
            with self.assertRaisesRegex(core.BadInput, "browser profile busy"), session.profile_lock(cfg, timeout=0.2):
                pass
        finally:
            os.close(held)

    def test_the_warm_browser_waits_eight_hours_or_as_configured(self):
        cmd = lambda cfg, **kw: session.browser_cmd(
            "qa", False, None, "chrome", "/p", session.idle_timeout_ms(cfg), **kw
        )
        self.assertIn("--idle-timeout=28800000", cmd({}))
        self.assertIn("--idle-timeout=3600000", cmd({"sessionIdleMinutes": 60}))
        self.assertFalse([a for a in cmd({"sessionIdleMinutes": 0}) if a.startswith("--idle")])  # 0: until closed
        for odd in (True, -5, "60", 1.5):
            self.assertIn("--idle-timeout=28800000", cmd({"sessionIdleMinutes": odd}))
        headed = session.browser_cmd("qa-login", True, None, "chrome", "/p", 3_600_000)
        self.assertFalse([a for a in headed if a.startswith("--idle")])  # the sign-in window: never on its own

    def test_the_headless_browser_runs_with_the_sign_in_windows_user_agent(self):
        self.config(**{**SESSION_CFG, "sessionIdleMinutes": 30})
        session.write_profile_meta(core.config(), {"headed_user_agent": "Mozilla/5.0 Chrome/150"})
        with mock.patch.object(subprocess, "run", return_value=done(0)) as run:
            self.assertEqual(cli("browser-open")[0], 0)
        self.assertEqual(run.call_args.kwargs["env"]["PLAYWRIGHT_MCP_USER_AGENT"], "Mozilla/5.0 Chrome/150")
        self.assertIn("--idle-timeout=1800000", run.call_args[0][0])
        stamp = json.loads(session.open_stamp().read_text())
        self.assertEqual(
            (stamp["has_ua"], stamp["profile_key"], stamp["idle_ms"]),
            (True, session.profile_key(core.config()), 1_800_000),
        )
        with mock.patch.object(subprocess, "run", return_value=done(0)) as run:
            cli("browser-open", "--session", "qa-login", "--headed")
        self.assertNotIn("PLAYWRIGHT_MCP_USER_AGENT", run.call_args.kwargs["env"])  # the real window keeps its own


class TargetedClose(Base):
    """A browser that hangs on close is stopped on its own profile (SIGTERM, a grace, then SIGKILL), never with
    playwright-cli kill-all; a session another workspace opened is closed from there."""

    def fake_proc(self, procs):
        root = self.t / "proc"
        for pid, argv in procs.items():
            (root / str(pid)).mkdir(parents=True)
            (root / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        return root

    def test_a_hung_close_stops_only_the_profiles_processes_gently_first(self):
        self.config(**SESSION_CFG)
        profile = str(session.profile_dir())
        root = self.fake_proc(
            {
                101: ["chrome", f"--user-data-dir={profile}"],
                102: ["node", "cli-daemon", "--profile", profile],
                103: ["chrome", "--user-data-dir=/home/you/.config/google-chrome"],  # the user's own browser
            }
        )
        sent = []

        def kill(pid, sig):
            sent.append((pid, sig))
            if pid == 101:  # exits on SIGTERM; 102 ignores it
                (root / "101" / "cmdline").unlink()
                (root / "101").rmdir()

        hung = FakeBrowser(lambda cmd: done(1, err="Command timed out after 60 seconds"))
        with (
            hung as browser,
            mock.patch.object(session, "PROC", root),
            mock.patch.object(session, "STOP_GRACE", 0.3),
            mock.patch.object(session, "KILL_GRACE", 0.1),
            mock.patch("os.kill", side_effect=kill),
            mock.patch("subprocess.run") as run,
        ):
            said = session.close_qa_safely()
        import signal

        self.assertEqual(set(sent[:2]), {(101, signal.SIGTERM), (102, signal.SIGTERM)})  # every one asked first
        self.assertEqual(sent[2:], [(102, signal.SIGKILL)])  # then only the one that stayed, after the grace
        self.assertNotIn(103, [p for p, _ in sent])
        self.assertFalse([c for c in [*browser.calls, *(c.args[0] for c in run.call_args_list)] if "kill-all" in c])
        self.assertIn("browser close hung", said)

    def test_a_hung_close_with_no_process_of_the_profile_says_it_could_not_stop_it(self):
        self.config(**SESSION_CFG)
        hung = FakeBrowser(lambda cmd: done(1, err="Command timed out after 60 seconds"))
        with hung, mock.patch.object(session, "PROC", self.t / "no-proc"), mock.patch("os.kill") as kill:
            said = session.close_qa_safely()
        self.assertEqual(said, "browser close hung; could not stop it")
        kill.assert_not_called()

    def test_a_session_left_open_by_another_workspace_is_closed_from_it(self):
        self.config(**SESSION_CFG)
        ws = self.t / "ws-with-playwright"
        (ws / ".playwright").mkdir(parents=True)
        daemon = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright/daemon/abc"
        daemon.mkdir(parents=True)
        (daemon / "qa.session").write_text(json.dumps({"name": "qa", "workspaceDir": str(ws)}))
        self.assertIn(str(ws), session._session_workspaces("qa"))
        still = iter([True, False])
        with (
            mock.patch.object(session, "session_open", side_effect=lambda n: next(still, False)),
            mock.patch.object(subprocess, "run", return_value=done(0)) as run,
        ):
            session._close("qa", session.pw_env())
        self.assertEqual([c.kwargs.get("cwd") for c in run.call_args_list], [None, str(ws)])

    def test_close_qa_safely_keeps_open_stamp_for_workspace_fallback_and_unlinks_after(self):
        self.config(**SESSION_CFG)
        session.ensure_profile_dir()
        ws = self.t / "other-ws"
        ws.mkdir()
        session.open_stamp().write_text(json.dumps({"cwd": str(ws)}))
        is_open = True

        def run(cmd, **kw):
            nonlocal is_open
            if kw.get("cwd") == str(ws):
                is_open = False
                return done(0)
            return done(1, err="not open")

        with (
            mock.patch.object(session, "session_open", side_effect=lambda n: n == "qa" and is_open),
            mock.patch.object(subprocess, "run", side_effect=run) as mrun,
        ):
            said = session.close_qa_safely()
        self.assertEqual(said, "browser closed")
        self.assertIn(str(ws), [c.kwargs.get("cwd") for c in mrun.call_args_list])
        self.assertFalse(session.open_stamp().exists())

    def test_close_qa_safely_force_stops_when_fallback_close_leaves_session_open(self):
        self.config(**SESSION_CFG)
        session.ensure_profile_dir()
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        session.open_stamp().write_text(json.dumps({"cwd": str(self.t)}))
        with (
            mock.patch.object(session, "session_open", return_value=True),
            mock.patch.object(subprocess, "run", return_value=done(1, err="not open")),
            mock.patch.object(session, "_force_stop_profile", return_value=True) as stop,
        ):
            said = session.close_qa_safely(reason="manual")
        self.assertEqual(said, "browser close hung: stopped")
        stop.assert_called_once_with(session.profile_dir(core.config()))
        self.assertFalse(session.open_stamp().exists())
        kinds = [(n["kind"], n.get("killed")) for n in notices(self.home)]
        self.assertIn(("browser_close_hung", True), kinds)
        self.assertIn(("session_closed", None), kinds)

    def test_force_stop_profile_polls_briefly_for_proc_teardown_after_sigkill(self):
        import signal

        self.config(**SESSION_CFG)
        profile = session.profile_dir()
        root = self.fake_proc({201: ["chrome", f"--user-data-dir={profile}"]})
        killed_sig = []
        sleeps = []

        def fake_kill(pid, sig):
            killed_sig.append((pid, sig))

        def fake_sleep(dt):
            sleeps.append(dt)
            if (201, signal.SIGKILL) in killed_sig and len([s for s in sleeps if s == 0.05]) >= 2:
                if (root / "201" / "cmdline").exists():
                    (root / "201" / "cmdline").unlink()
                if (root / "201").exists():
                    (root / "201").rmdir()

        clock = [0.0]

        def monotonic():
            clock[0] += 0.2
            return clock[0]

        with (
            mock.patch.object(session, "PROC", root),
            mock.patch.object(session, "STOP_GRACE", 0.3),
            mock.patch.object(session, "KILL_GRACE", 1.0),
            mock.patch("os.kill", side_effect=fake_kill),
            mock.patch("time.sleep", side_effect=fake_sleep),
            mock.patch("time.monotonic", side_effect=monotonic),
        ):
            stopped = session._force_stop_profile(profile)
        self.assertTrue(stopped)
        self.assertEqual(killed_sig, [(201, signal.SIGTERM), (201, signal.SIGKILL)])

    def test_open_locked_uses_timeout_and_releases_lock_on_timeout_expired(self):
        self.config(**SESSION_CFG)
        with mock.patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired("playwright-cli", session.OPEN_SECONDS)
        ) as mrun:
            code, _, err = cli("browser-open")
        self.assertEqual(code, 2)
        self.assertIn("timed out", err)
        self.assertEqual(mrun.call_args.kwargs["timeout"], session.OPEN_SECONDS)
        with session.profile_lock(core.config(), timeout=0.1):
            pass

    def test_session_check_and_start_page_recover_hung_warm_browser_via_close_qa_safely(self):
        self.config(**SESSION_CFG)
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        signed_in = done(0, out='{"host":"qa.example.com","status":200}')

        def make_env(seq):
            qa_open = [True]
            it = iter(seq)

            def run(cmd, **kw):
                r = next(it)
                if isinstance(r, Exception):
                    raise r
                if cmd[-2:] == ["-s=qa", "close"] and r.returncode == 0:
                    qa_open[0] = False
                elif "-s=qa" in cmd and "open" in cmd and r.returncode == 0:
                    qa_open[0] = True
                return r

            def force_stop(profile):
                qa_open[0] = False
                return True

            return qa_open, run, force_stop

        # start_page recovers when closing a failed warm browser hangs
        qa_open, run, force_stop = make_env(
            [subprocess.TimeoutExpired("playwright-cli", 60), opened, signed_in, done(0, out="1.0\n"), NO_HITS]
        )
        with (
            mock.patch.object(session, "warm_start", return_value=False),
            mock.patch.object(session, "session_open", side_effect=lambda n: n == "qa" and qa_open[0]),
            mock.patch.object(session, "_force_stop_profile", side_effect=force_stop) as stop,
            mock.patch.object(subprocess, "run", side_effect=run),
        ):
            code, out, err = cli("page-start", "https://qa.example.com/app/form")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["status"], "ok")
        stop.assert_called_once()

        # session_check recovers when closing a failed warm browser hangs
        qa_open, run, force_stop = make_env(
            [subprocess.TimeoutExpired("playwright-cli", 60), opened, signed_in, done(0)]
        )
        with (
            mock.patch.object(session, "warm_start", return_value=False),
            mock.patch.object(session, "session_open", side_effect=lambda n: n == "qa" and qa_open[0]),
            mock.patch.object(session, "_force_stop_profile", side_effect=force_stop) as stop2,
            mock.patch.object(subprocess, "run", side_effect=run),
        ):
            code, out, err = cli("session-check")
        self.assertEqual((code, out.strip()), (0, "ok"), err)
        stop2.assert_called_once()


class SessionCheck(Base):
    """`qa-mem session-check`: headless SSO check, optional --record and --build."""

    CFG = SESSION_CFG

    def test_valid_session_record_and_build(self):
        self.config(**self.CFG)
        # browser_open (close qa-login, open qa) -> eval host/form -> eval build -> close qa
        seq = [
            done(0, out="opened"),
            done(0, out='{"host":"qa.example.com","hasPassword":false}\n'),
            done(0, out="1.43.0\n"),
            done(0),
        ]
        with mock.patch.object(subprocess, "run", side_effect=seq) as mrun:
            code, out, err = cli("session-check", "--record", "--build")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("ok", out)
        self.assertIn("build=1.43.0", out)
        self.assertTrue(session.signed_in_stamp().exists())
        self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])

    def test_keep_open_leaves_the_browser_for_the_first_page_start(self):
        """--keep-open: the check's browser opens the explorer's way (the default settle, recorded) and stays open, so
        the first page-start reuses it; without it the check opens with no settle and closes."""
        self.config(**self.CFG)
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}\n')]
        with mock.patch.object(subprocess, "run", side_effect=signed_in) as mrun:
            code, out, err = cli("session-check", "--keep-open")
        self.assertEqual((code, out.strip()), (0, "ok"), err)
        self.assertEqual(mrun.call_count, 2)  # no close
        self.assertNotIn("PLAYWRIGHT_MCP_TIMEOUT_SETTLE", mrun.call_args_list[0].kwargs["env"])
        self.assertEqual(json.loads(session.open_stamp().read_text())["settle"], None)
        with mock.patch.object(subprocess, "run", side_effect=[*signed_in, done(0)]) as mrun:
            self.assertEqual(cli("session-check")[0], 0)
        self.assertEqual(mrun.call_args_list[0].kwargs["env"]["PLAYWRIGHT_MCP_TIMEOUT_SETTLE"], "0")
        self.assertEqual(mrun.call_args_list[-1].args[0], ["playwright-cli", "-s=qa", "close"])
        expired = [done(0), done(0, out='{"host":"login.microsoftonline.com","hasPassword":false}'), done(0)]
        with mock.patch.object(subprocess, "run", side_effect=expired) as mrun:
            self.assertEqual(cli("session-check", "--keep-open")[0], 1)
        self.assertEqual(mrun.call_args_list[-1].args[0], ["playwright-cli", "-s=qa", "close"])  # nothing to keep

    def test_a_page_that_is_no_signed_in_one_exits_1_records_nothing_and_closes(self):
        """Expired, never signed in, or another host (an account picker of another provider was `ok` and recorded as
        the sign-in): exit 1 with the check's reason, no stamp, the browser closed. An outage is no sign-in: exit 2.
        Each state itself: SignInCheck."""
        self.config(**self.CFG)
        for page, said in (
            ({"host": "login.microsoftonline.com"}, "session expired, run /qa-sdet:qa-login"),
            ({"host": "qa.example.com", "hasPassword": True}, "session expired"),
            ({"host": "idp.corp.example", "status": 200}, "outside allowedHosts"),
            ({"host": "qa.example.com", "status": 503}, "HTTP 503 (an outage, not a sign-in)"),
        ):
            session.ensure_profile_dir()
            session.signed_in_stamp().write_text("2026-12-01 09:00\n")  # signed in before: kept unless signed in now
            stamp = session.signed_in_stamp().stat().st_mtime_ns
            with mock.patch.object(
                subprocess, "run", side_effect=[done(0), done(0, out=json.dumps(page)), done(0)]
            ) as mrun:
                code, out, err = cli("session-check", "--record")
            self.assertEqual((code, out), (2 if "503" in said else 1, ""), page)
            self.assertIn(said, err)
            self.assertEqual(session.signed_in_stamp().stat().st_mtime_ns, stamp)
            self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])
        session.signed_in_stamp().unlink()
        with mock.patch.object(
            subprocess, "run", side_effect=[done(0), done(0, out='{"host":"qa.example.com","login":true}'), done(0)]
        ):
            code, _, err = cli("session-check", "--record")
        self.assertEqual(
            (code, err.strip(), session.signed_in_stamp().exists()),
            (1, "not signed in yet: run /qa-sdet:qa-login", False),
        )

    def test_a_browser_that_went_away_opens_again_once(self):  # as page-start's; login-finish's never
        self.config(**self.CFG)
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        closed = done(1, err="Error: Target page, context or browser has been closed")
        page = done(0, out='{"host":"qa.example.com","hasPassword":false}')
        seq = [done(0, out="opened"), closed, done(0, out="opened"), page, done(0)]
        with mock.patch.object(subprocess, "run", side_effect=seq) as mrun:
            code, out, err = cli("session-check")
        self.assertEqual((code, out, err), (0, "ok\n", ""))
        verbs = [c.args[0][2] if c.args[0][2] != "--raw" else c.args[0][3] for c in mrun.call_args_list]
        self.assertEqual(verbs, ["open", "run-code", "open", "run-code", "close"])
        self.assertEqual(
            [(n["kind"], n["cause"]) for n in notices(self.home)], [("session_recovered", "browser_reopened")]
        )
        seq = [done(0, out="opened"), closed, done(1, err="Error: chrome can't start"), done(0)]
        with mock.patch.object(subprocess, "run", side_effect=seq) as mrun:
            code, _, err = cli("session-check")
        self.assertEqual(code, 2)
        self.assertIn("can't start", err)
        self.assertEqual(mrun.call_args_list[-1].args[0], ["playwright-cli", "-s=qa", "close"])  # the one it opened

    def test_error_paths_profile_in_use_non_allowlisted_and_close_on_eval_error(self):
        self.config(**{**self.CFG, "allowedHosts": ["other.example.com"]})
        with mock.patch.object(subprocess, "run") as mrun:
            code, _, err = cli("session-check")
        self.assertEqual(code, 2)
        self.assertIn("allowedHosts", err)
        mrun.assert_not_called()

        self.config(**self.CFG)
        in_use = "Error: Browser is already in use for /x/profiles/main"
        with mock.patch.object(subprocess, "run", side_effect=[done(0, out=in_use), done(0), done(0, out=in_use)]):
            code, _, err = cli("session-check")
        self.assertEqual(code, 2)
        self.assertIn("browser profile in use", err)

        # Eval failure still closes the browser and returns 2
        with mock.patch.object(subprocess, "run", side_effect=[done(0), done(1, err="boom"), done(0)]) as mrun:
            code, _, err = cli("session-check")
        self.assertEqual(code, 2)
        self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])


class PageStart(Base):
    """`qa-mem page-start <url>`: the explorer's steps 1-3 in one call (open, sign-in check, build); the browser stays open."""

    CFG = SESSION_CFG

    def start(self, seq, url="https://qa.example.com/app/form"):
        """page-start with the browser's answers in seq, then a clean broken-output probe (an open page gets one)."""
        with mock.patch.object(subprocess, "run", side_effect=[*seq, NO_HITS]) as mrun:
            code, out, err = cli("page-start", url)
        return code, (json.loads(out) if out.strip() else None), mrun

    def test_open_signed_in_page_reads_the_build_and_stays_open(self):
        self.config(**self.CFG)
        code, out, mrun = self.start(
            [
                done(0, out="opened"),
                done(0, out='{"host":"qa.example.com","hasPassword":false}'),
                done(0, out="1.43.0\n"),
            ]
        )
        self.assertEqual(
            (code, out),
            (
                0,
                {
                    "status": "ok",
                    "build": "1.43.0",
                    "url": "https://qa.example.com/app/form",
                    "browser": "chrome",
                    "broken": [],
                },
            ),
        )
        self.assertNotIn(["playwright-cli", "-s=qa", "close"], [c[0][0] for c in mrun.call_args_list])

    def test_a_section_url_opens_its_host_page_and_prints_the_click_path(self):
        """#28, ADR 0015: on a host route sectionHosts lists, `#/section/...` is a key, not an address: page-start opens
        the host page without it and prints the section's click path (its group, then its titles)."""
        section = "https://qa.example.com/app/workspace#/section/group-a/settings/general"
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        self.config(**self.CFG, sectionHosts=["/workspace"])
        code, out, mrun = self.start([*signed_in, done(0, out="1.43.0\n")], url=section)
        self.assertEqual((code, out["status"]), (0, "ok"))
        self.assertEqual(out["url"], "https://qa.example.com/app/workspace")
        self.assertEqual(
            out["section"],
            {
                "route": "/workspace#/section/group-a/settings/general",
                "group": "group-a",
                "titles": ["settings", "general"],
            },
        )
        said = " ".join(" ".join(c[0][0]) for c in mrun.call_args_list)
        self.assertIn("https://qa.example.com/app/workspace", said)
        self.assertNotIn("#/section", said)
        self.config(**self.CFG)  # without sectionHosts nothing changes: the URL is opened as given
        code, out, mrun = self.start([*signed_in, done(0, out="1.43.0\n")], url=section)
        self.assertEqual((code, out["url"], "section" in out), (0, section, False))
        self.assertIn("#/section/group-a", " ".join(" ".join(c[0][0]) for c in mrun.call_args_list))

    def test_an_explore_page_start_on_a_section_maps_nothing_of_its_host(self):
        """The host page page-start opens is not the section: its states and links are the host's, so an explore run
        on a section asks for no `probe map` look and its run file gets none."""
        from qa_sdet import ops

        self.config(**self.CFG, sectionHosts=["/workspace"])
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        route = "/workspace#/section/group-a/settings/general"
        url = f"https://qa.example.com/app{route}"
        d = self.rundir("2026-12-04-explore-workspace")
        run_folder.brief(d, "sec").write_text(
            f"# Explorer brief\nroute: {route}\ntarget: {url}\nslug: sec\nrun_id: explore-sec-1\nmode: explore\n"
        )
        ops.marker_start(self.proj, run_dir=d, slug="sec")
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        looks = [{"top": {"v": [], "frames": 0}, "frames": []}]
        code, out, mrun = self.start(
            [done(0, out="opened"), done(0, out=json.dumps({**state, "looks": looks}))], url=url
        )
        self.assertEqual((code, out["recorded"], "map" in out), (0, "run-sec.json", False))
        asked = json.loads(mrun.call_args_list[1][0][0][-1].split("const D = ", 1)[1].split(";\n", 1)[0])["looks"]
        self.assertEqual(len(asked), 1)  # the broken-output look only
        doc = json.loads(run_folder.run_file(d, "sec").read_text())
        self.assertEqual((doc["target"], doc["build"]), (route, "1.43.0"))
        self.assertFalse([p for p in doc.get("pages") or [] if p.get("states") or p.get("transitions")])

    def test_an_open_record_page_start_maps_nothing_of_the_list_page(self):
        """Found by audit: an --open-record explore run starts on its list page, whose states and links probe map
        merged into the detail page's run file."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/incidents"
        d = self.rundir("2026-12-06-explore-incidents")
        run_folder.brief(d, "rec").write_text(
            f"# Explorer brief\nroute: /incidents/:id\ntarget: {url}\nslug: rec\nrun_id: explore-rec-1\nmode: explore\n"
        )
        ops.marker_start(self.proj, run_dir=d, slug="rec")
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        looks = [{"top": {"v": [], "frames": 0}, "frames": []}]
        code, out, mrun = self.start(
            [done(0, out="opened"), done(0, out=json.dumps({**state, "looks": looks}))], url=url
        )
        self.assertEqual((code, "map" in out), (0, False))
        asked = json.loads(mrun.call_args_list[1][0][0][-1].split("const D = ", 1)[1].split(";\n", 1)[0])["looks"]
        self.assertEqual(len(asked), 1)  # the broken-output look only
        doc = json.loads(run_folder.run_file(d, "rec").read_text())
        self.assertEqual((doc["target"], doc["entry_route"]), ("/incidents/:id", "/incidents"))

    def test_an_open_record_page_start_on_a_query_routed_app_maps_nothing_of_the_list_page(self):
        """#222: on an app that routes by query, the list page and the detail page share a path; page-start compared
        paths alone and mapped the list page's states into the detail page's run file."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/index.php?page=incidents"
        route = "/index.php?id=%3Aid&page=incident"
        d = self.rundir("2026-12-09-explore-incidents")
        run_folder.brief(d, "rec").write_text(
            f"# Explorer brief\nroute: {route}\ntarget: {url}\nslug: rec\nrun_id: explore-rec-1\nmode: explore\n"
        )
        ops.marker_start(self.proj, run_dir=d, slug="rec")
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        looks = [{"top": {"v": [], "frames": 0}, "frames": []}]
        code, out, mrun = self.start(
            [done(0, out="opened"), done(0, out=json.dumps({**state, "looks": looks}))], url=url
        )
        self.assertEqual((code, "map" in out), (0, False))
        asked = json.loads(mrun.call_args_list[1][0][0][-1].split("const D = ", 1)[1].split(";\n", 1)[0])["looks"]
        self.assertEqual(len(asked), 1)  # the broken-output look only
        doc = json.loads(run_folder.run_file(d, "rec").read_text())
        self.assertFalse([p for p in doc.get("pages") or [] if p.get("states") or p.get("transitions")])

    def test_a_spot_check_page_start_maps_nothing_of_its_page(self):
        """ADR 0021: a spot-check checks one component of a secondary page; page-start maps the page only for a run
        that explores it whole (run_folder.MODES: open_ended). Found by the 2026-12-06 review: no test said so."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/zones"
        d = self.rundir("2026-12-06-explore-maps")
        run_folder.brief(d, "zones").write_text(
            f"# Explorer brief\nroute: /zones\ntarget: {url}\nslug: zones\nrun_id: spot-check-zones-1\nmode: spot-check\n"
        )
        ops.marker_start(self.proj, run_dir=d, slug="zones")
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        looks = [{"top": {"v": [], "frames": 0}, "frames": []}]
        code, out, mrun = self.start(
            [done(0, out="opened"), done(0, out=json.dumps({**state, "looks": looks}))], url=url
        )
        self.assertEqual((code, out["recorded"], "map" in out), (0, "run-zones.json", False))
        asked = json.loads(mrun.call_args_list[1][0][0][-1].split("const D = ", 1)[1].split(";\n", 1)[0])["looks"]
        self.assertEqual(len(asked), 1)  # the broken-output look only
        doc = json.loads(run_folder.run_file(d, "zones").read_text())
        self.assertEqual((doc["mode"], doc["build"]), ("spot-check", "1.43.0"))

    def test_without_build_source_the_build_from_qa_mem_stale_is_used(self):  # no browser-readable build
        cfg = {k: v for k, v in self.CFG.items() if k != "buildSource"}
        self.config(**cfg)
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        db = Path(os.environ["QA_MEM_DB"])
        code, out, _ = self.start(list(signed_in))
        self.assertEqual((code, out["build"]), (0, "unknown"))
        self.assertFalse(db.exists())  # reading the build never creates the DB
        self.assertEqual(cli("stale", "2.14.0")[0], 0)
        code, out, _ = self.start(list(signed_in))
        self.assertEqual((code, out["build"]), (0, "2.14.0"))
        with mock.patch.object(subprocess, "run", side_effect=[*signed_in, done(0)]):
            code, out, _ = cli("session-check", "--build")
        self.assertEqual(code, 0)
        self.assertIn("build=2.14.0", out)

    def test_a_configured_build_source_is_not_masked_by_the_stored_build(self):  # a broken buildSource stays visible
        self.config(**self.CFG)
        self.assertEqual(cli("stale", "2.14.0")[0], 0)
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        code, out, _ = self.start([*signed_in, done(0, out="1.43.0\n")])
        self.assertEqual((code, out["build"]), (0, "1.43.0"))
        code, out, _ = self.start([*signed_in, done(1, err="boom")])
        self.assertEqual((code, out["build"]), (0, "unknown"))

    def test_a_build_source_that_cant_be_read_as_configured_is_not_masked_by_the_stored_build(self):
        """An unknown type, a url off allowedHosts or an empty value read the build `qa-mem stale` stored long ago:
        every later deploy looked like that build."""
        self.assertEqual(cli("stale", "2.14.0")[0], 0)
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        for bs in (
            {"type": "meta", "value": "version"},
            {"type": "url", "value": "https://api.other.example/version"},
            {"type": "url", "value": "//api.other.example/version"},  # the browser fetches that host
            {"type": "url", "value": "/\\api.other.example/version"},  # a backslash is a slash to the browser
            {"type": "selector", "value": " "},
            [{"type": "selector", "value": "footer .version"}, {"type": "nope", "value": "x"}],
            [],
        ):
            self.config(**{**self.CFG, "buildSource": bs})
            code, out, _ = self.start(list(signed_in))
            self.assertEqual((code, out["build"]), (0, "unknown"), bs)

    def test_a_build_source_that_cant_be_read_leaves_a_notice_in_the_plugin_log(self):
        """The run goes on with build `unknown`; the notice keeps why, so a broken buildSource gets fixed."""
        self.config(**self.CFG)
        self.home.mkdir(parents=True)  # a project with a home: the notice goes in its plugin log
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        log = self.home / "plugin-log.jsonl"
        notices = lambda: [r for r in map(json.loads, log.read_text().splitlines()) if r["type"] == "notice"]
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        self.start([*signed_in, done(0, out="1.43.0\n")])
        self.assertFalse(log.exists())  # read: nothing to say
        err = "Error: no element at https://qa.example.com/x?token=s3cr3tvalue " + "x" * 300 + "\n    at stack line"
        code, out, _ = self.start([*signed_in, done(1, err=err)])
        self.assertEqual((code, out["build"]), (0, "unknown"))
        (n,) = notices()
        self.assertEqual((n["kind"], n["source"]), ("build_unreadable", "selector"))
        self.assertTrue(n["detail"].startswith("Error: no element at"))
        self.assertLessEqual(len(n["detail"]), 200)
        for leak in ("s3cr3tvalue", "stack line"):
            self.assertNotIn(leak, n["detail"])
        self.start([*signed_in, done(0, out="\n")])  # read, but empty: the selector found nothing
        self.assertEqual(notices()[-1]["kind"], "build_unreadable")
        self.assertIn("empty", notices()[-1]["detail"])
        with mock.patch.object(
            subprocess, "run", side_effect=[*signed_in, subprocess.TimeoutExpired("x", 20), NO_HITS]
        ):
            cli("page-start", "https://qa.example.com/app/form")
        self.assertEqual(len(notices()), 3)

    def test_a_list_of_build_sources_is_one_build_that_any_part_changes(self):  # a shell and its own modules
        sources = [
            {"type": "selector", "value": "footer .version"},
            {"type": "url", "value": "/modules/schedules/version.txt"},
        ]
        self.config(**{**self.CFG, "buildSource": sources})
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        code, out, mrun = self.start([*signed_in, done(0, out="1.43.0\n"), done(0, out="mod-1.0\n")])
        self.assertEqual((code, out["build"]), (0, "1.43.0+mod-1.0"))
        evals = [c[0][0][-1] for c in mrun.call_args_list if "eval" in c[0][0]]  # the check itself is a run-code
        self.assertEqual(["footer .version" in evals[0], "version.txt" in evals[1]], [True, True])
        code, out, _ = self.start([*signed_in, done(0, out="1.43.0\n"), done(0, out="mod-1.1\n")])
        self.assertEqual(out["build"], "1.43.0+mod-1.1")  # the module was deployed alone: a new build
        long = "window.__version = " + "x" * 80
        code, out, _ = self.start([*signed_in, done(0, out="1.43.0\n"), done(0, out=long)])
        self.assertRegex(out["build"], r"^1\.43\.0\+[0-9a-f]{10}$")  # a long part goes in as its digest
        for unreadable in (done(0, out="\n"), done(1, err="boom")):  # a part that can't be read: no build is claimed
            code, out, _ = self.start([*signed_in, done(0, out="1.43.0\n"), unreadable])
            self.assertEqual((code, out["build"]), (0, "unknown"))
        self.config(**{**self.CFG, "buildSource": [sources[0], {"type": "nope", "value": "x"}]})
        code, out, mrun = self.start(list(signed_in))
        self.assertEqual(out["build"], "unknown")  # a source that can't be read as configured: none is read

    def test_the_apps_own_page_as_a_build_source_is_a_fingerprint_of_all_of_it(self):
        """Found live: an `etag` build changed on every restart (a static server's ETag is the file's time), and the app's
        page in its place was its first 300 characters: the bundle names below them never changed the build."""
        self.config(**{**self.CFG, "buildSource": {"type": "url", "value": "/"}})
        signed_in = [done(0, out="opened"), done(0, out='{"host":"qa.example.com","hasPassword":false}')]
        page = lambda bundle: (
            "<!doctype html><html><head><style>" + "a{b:c}" * 70 + f"</style><script src=/main.{bundle}.js></script>"
        )
        build = lambda text: self.start([*signed_in, done(0, out=json.dumps(text))])[1]["build"]
        first = build(page("a1b2"))
        self.assertRegex(first, r"^[0-9a-f]{10}$")
        self.assertEqual(build(page("a1b2")), first)  # the same page after a restart: the same build
        self.assertNotEqual(build(page("c3d4")), first)  # a bundle past character 300 changed: a new build
        self.assertEqual(build("1.43.0"), "1.43.0")  # a short text is kept as it reads
        self.assertEqual(build("v" * 200), "v" * 200)  # up to 300 characters, as before
        self.config(**{**self.CFG, "buildSource": [{"type": "selector", "value": "f"}, {"type": "url", "value": "/"}]})
        parts = lambda b: self.start([*signed_in, done(0, out="1.43.0\n"), done(0, out=json.dumps(page(b)))])[1][
            "build"
        ]
        self.assertNotEqual(parts("a1b2"), parts("c3d4"))  # in a list too

    def test_the_sign_in_check_every_build_source_and_the_first_probe_are_one_call(self):
        """Found by the perf review: the sign-in check, each build source and the broken-output probe (its top
        document and each frame) were a call each, and playwright-cli waits its settle after every call. One run-code
        checks the sign-in and, on the target's own host with no password field, reads every source, then the probe;
        a source that fails is named in the notice, and leaves the build unknown."""
        from qa_sdet import probe

        sources = [{"type": "selector", "value": "footer .version"}, {"type": "url", "value": "/version.txt"}]
        self.config(**{**self.CFG, "buildSource": sources})
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200}
        look = {"top": {"v": [], "frames": 0}, "frames": []}
        both = {**state, "builds": [{"text": "1.43.0\n"}, {"text": "mod-1.0"}], "looks": [look]}
        code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps(both))])
        self.assertEqual((code, out["status"], out["build"], out["broken"]), (0, "ok", "1.43.0+mod-1.0", []))
        self.assertEqual(len(mrun.call_args_list), 2)  # open, then one run-code
        cmd = mrun.call_args_list[1][0][0]
        self.assertEqual(cmd[:4], ["playwright-cli", "-s=qa", "--raw", "run-code"])
        data = json.loads(cmd[4].split("const D = ", 1)[1].split(";\n", 1)[0])
        self.assertEqual((data["kind"], data["host"]), ("start", "qa.example.com"))
        self.assertEqual(data["builds"], sources)
        self.assertIn("hasPassword", data["state"])
        self.assertEqual(data["looks"], [probe.look(probe.BROKEN_JS)])
        self.assertEqual(cmd[4].replace(json.dumps(data), "__DATA__"), session.PAGE_RC)  # the code itself is fixed
        failed = {**both, "builds": [{"text": "1.43.0"}, {"error": "TypeError: Failed to fetch"}]}
        self.home.mkdir(parents=True)  # a project with a home: the notice goes in its plugin log
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps(failed))])
        self.assertEqual((code, out["build"], len(mrun.call_args_list)), (0, "unknown", 2))
        notice = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()][-1]
        self.assertEqual((notice["kind"], notice["source"]), ("build_unreadable", "url"))
        self.assertIn("Failed to fetch", notice["detail"])

    def test_an_open_page_records_its_build_in_the_run_file(self):
        """Found by the perf review: the explorer's step 3 was a turn of its own to copy page-start's build into its
        run file. page-start records it there, for the page the live run marker names, as it records a blocker."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/form"
        d = self.rundir("2026-11-30-PROJ-1")
        for mode in ("ticket", "locators"):
            run_folder.brief(d, "form").write_text(
                f"# Explorer brief\nroute: /form\ntarget: {url}\nslug: form\nrun_id: {mode}-form-1\nmode: {mode}\n"
            )
            ops.marker_start(self.proj, run_dir=d, slug="form")
            state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
            code, out, _ = self.start([done(0, out="opened"), done(0, out=json.dumps(state))], url=url)
            self.assertEqual((code, out["build"]), (0, "1.43.0"))
            if mode == "locators":  # an older version's locators brief: no run file of an explorer's to record in
                self.assertNotIn("recorded", out)
                self.assertFalse(run_folder.run_file(d, "form").exists())
                continue
            self.assertEqual(out["recorded"], "run-form.json")
            run = json.loads(run_folder.run_file(d, "form").read_text())
            self.assertEqual((run["run_id"], run["build"], run["status"]), ("ticket-form-1", "1.43.0", "INCOMPLETE"))
            run_folder.run_file(d, "form").unlink()

    def test_a_page_that_is_no_signed_in_one_is_a_session_blocker_that_closes_with_no_build(self):
        """A sign-in page, or a redirect to another host (the explorer would test, and click in, a page that is not the
        app): blocked on the session, the browser closed, no build reported (one that came back anyway included). Each
        state itself: SignInCheck."""
        self.config(**self.CFG)
        for page, said in (
            ({"host": "login.microsoftonline.com", "hasPassword": False, "builds": None}, "/qa-sdet:qa-login"),
            ({"host": "qa.example.com", "hasPassword": True, "builds": [{"text": "1.43.0"}]}, "/qa-sdet:qa-login"),
            (
                {"host": "idp.corp.example", "hasPassword": False, "status": 200},
                "idp.corp.example, outside allowedHosts",
            ),
        ):
            code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps(page)), done(0)])
            self.assertEqual(
                (code, out["status"], out["block_scope"], out["browser"], "build" in out),
                (1, "blocked", "session", "chrome", False),
            )
            self.assertIn(said, out["reason"])
            self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])  # no build eval

    def test_an_error_status_is_a_page_blocker_that_leaves_the_browser_open(self):  # the explorer's step 9 closes it
        self.config(**self.CFG)
        code, out, mrun = self.start(
            [done(0), done(0, out='{"host":"qa.example.com","hasPassword":false,"status":404}')]
        )
        self.assertEqual(
            (code, out),
            (
                1,
                {
                    "status": "blocked",
                    "block_scope": "page",
                    "reason": "the page returned HTTP 404",
                    "browser": "chrome",
                },
            ),
        )  # a crawl's run file names the browser from here
        self.assertNotIn(["playwright-cli", "-s=qa", "close"], [c[0][0] for c in mrun.call_args_list])
        code, out, _ = self.start(
            [
                done(0),
                done(0, out='{"host":"qa.example.com","hasPassword":false,"status":0}'),
                done(0, out="1.43.0\n"),
            ]
        )  # 0: the browser doesn't expose it, so no blocker
        self.assertEqual((code, out["status"]), (0, "ok"))

    def test_an_open_page_gets_the_broken_output_probe_and_a_blocked_one_none(self):
        """Found by the perf plan: every explorer's first look at a page was the broken-output probe, retyped from the
        tips file. page-start runs it once the page opened (its frames too) and prints what it found."""
        self.config(**self.CFG)
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        frame = {"i": 0, "v": ["over 100%: 800%"], "ident": ["module", ""], "host": "qa.example.com"}
        hits = {"top": {"v": ["text: NaN km/h"], "frames": 1}, "frames": [frame]}
        code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps({**state, "looks": [hits]}))])
        self.assertEqual((code, out["status"]), (0, "ok"))
        self.assertEqual(
            out["broken"], ["text: NaN km/h", "in frame locator('#module').contentFrame().: over 100%: 800%"]
        )
        self.assertIn("elementFromPoint", mrun.call_args_list[1][0][0][-1])
        self.assertEqual(len(mrun.call_args_list), 2)
        code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps({**state, "status": 404}))])
        self.assertEqual((code, out["block_scope"], "broken" in out, len(mrun.call_args_list)), (1, "page", False, 2))
        crashed = {**state, "looks": [{"error": "Target crashed"}]}  # the probe's own failure, caught in the call
        with mock.patch.object(
            subprocess, "run", side_effect=[done(0, out="opened"), done(0, out=json.dumps(crashed))]
        ):
            code, out, _ = cli("page-start", "https://qa.example.com/app/form")
        out = json.loads(out)
        self.assertEqual((code, out["status"], out["broken"]), (0, "ok", []))  # a lead finder: the start stands
        self.assertIn("Target crashed", out["probe_failed"])
        failed = done(1, err="Error: Target crashed")  # a page that went on to another allowed host: probed on its own
        moved = {"host": "api.qa.example.com", "hasPassword": False, "status": 200}
        with mock.patch.object(
            subprocess, "run", side_effect=[done(0, out="opened"), done(0, out=json.dumps(moved)), done(0), failed]
        ):
            code, out, _ = cli("page-start", "https://qa.example.com/app/form")
        out = json.loads(out)
        self.assertEqual((code, out["status"], out["broken"]), (0, "ok", []))
        self.assertIn("Target crashed", out["probe_failed"])

    def test_a_probe_or_a_record_that_failed_is_logged(self):
        """page-start goes on without them (a lead finder; a run file the explorer still writes): the log says so."""
        from qa_sdet import ops, runfile

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/form"
        d = self.rundir("2026-11-30-PROJ-1")
        run_folder.brief(d, "form").write_text(
            f"# Explorer brief\nroute: /form\ntarget: {url}\nslug: form\nrun_id: ticket-form-1\nmode: ticket\n"
        )
        ops.marker_start(self.proj, run_dir=d, slug="form", run_id="ticket-form-1")
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        seq = [done(0, out="opened"), done(0, out=json.dumps(state)), done(1, err="Error: Target crashed")]
        with (
            mock.patch.object(subprocess, "run", side_effect=seq),
            mock.patch.object(runfile, "merge", side_effect=core.BadInput("run-form.json is not JSON")),
        ):
            code, out, _ = cli("page-start", url)
        self.assertEqual((code, "recorded" in json.loads(out)), (0, False))
        got = {n["kind"]: n for n in notices(self.home)}
        self.assertIn("Target crashed", got["probe_failed"]["detail"])
        self.assertIn("not JSON", got["start_record_failed"]["detail"])
        for n in got.values():
            self.assertEqual((n["run"], n["slug"], n["run_id"]), (d.name, "form", "ticket-form-1"))

    def test_an_explore_page_start_maps_the_page_into_its_run_file(self):
        """Explore mode: page-start also maps the page's in-page states and same-host links, as unvisited states and
        transitions in the run file (one the explorer already recorded keeps its status); a ticket run gets none."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/form"
        d = self.rundir("2026-12-01-explore-form")
        state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        harvest = {
            "links": [["/app/list", "List"], ["/app/logout", "Log out"], ["/other/x", "X"], ["/app/form", "Form"]],
            "states": [["tab", "Details"], ["tab", "History"], ["button", "Delete all"]],
            "frames": 0,
        }
        for mode in ("explore", "ticket"):
            run_folder.brief(d, "form").write_text(
                f"# Explorer brief\nroute: /form\ntarget: {url}\nslug: form\nrun_id: {mode}-form-1\nmode: {mode}\n"
            )
            ops.marker_start(self.proj, run_dir=d, slug="form")
            rf = run_folder.run_file(d, "form")
            rf.write_text(
                json.dumps(
                    {
                        "run_id": f"{mode}-form-1",
                        "mode": mode,
                        "target": "/form",
                        "build": "unknown",
                        "status": "INCOMPLETE",
                        "pages": [
                            {
                                "route": "/form",
                                "states": [
                                    {"key": "tab: History", "kind": "tab", "trigger": "History", "status": "visited"}
                                ],
                            }
                        ],
                    }
                )
            )
            looks = [{"top": {"v": [], "frames": 0}, "frames": []}, {"top": harvest, "frames": []}]
            seq = [
                done(0, out="opened"),
                done(0, out=json.dumps({**state, "looks": looks[: 2 if mode == "explore" else 1]})),
            ]
            code, out, mrun = self.start(seq, url=url)
            self.assertEqual((code, out["recorded"]), (0, "run-form.json"))
            (page,) = json.loads(rf.read_text())["pages"]
            asked = json.loads(mrun.call_args_list[1][0][0][-1].split("const D = ", 1)[1].split(";\n", 1)[0])["looks"]
            self.assertEqual(len(asked), 2 if mode == "explore" else 1)
            if mode == "ticket":
                self.assertNotIn("map", out)
                self.assertEqual(len(mrun.call_args_list), 2)  # open, then the sign-in, build and broken in one call
                self.assertEqual((len(page["states"]), "transitions" in page), (1, False))
                continue
            self.assertEqual(out["map"], {"states": ["tab: Details", "tab: History"], "links": 1})
            states = {x["key"]: x["status"] for x in page["states"]}
            self.assertEqual(states, {"tab: History": "visited", "tab: Details": "unvisited"})
            self.assertEqual(
                page["transitions"], [{"to": "/list", "trigger": "List", "kind": "link", "sample_path": "/list"}]
            )

    def test_a_page_dispatched_again_keeps_its_mapped_states_in_its_new_run_file(self):
        """#22: page-start filtered what it mapped against the run file on disk, the earlier attempt's, then recorded
        the rest in a new file: every state and link that attempt had listed was lost. Only this attempt's run file
        (the brief's run id) counts as already holding them."""
        from qa_sdet import ops, run_folder

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/form"
        d = self.rundir("2026-12-01-explore-form")
        run_folder.brief(d, "form").write_text(
            f"# Explorer brief\nroute: /form\ntarget: {url}\nslug: form\nrun_id: explore-form-2\nmode: explore\n"
        )
        ops.marker_start(self.proj, run_dir=d, slug="form")
        state = {"key": "tab: Details", "kind": "tab", "trigger": "Details", "status": "visited"}
        link = {"to": "/list", "trigger": "List", "kind": "link", "sample_path": "/list"}
        earlier = {"run_id": "explore-form-1", "mode": "explore", "target": "/form", "status": "COMPLETED"}
        earlier["pages"] = [{"route": "/form", "states": [state], "transitions": [link]}]
        run_folder.run_file(d, "form").write_text(json.dumps(earlier))
        harvest = {"links": [["/app/list", "List"]], "states": [["tab", "Details"]], "frames": 0}
        looks = [{"top": {"v": [], "frames": 0}, "frames": []}, {"top": harvest, "frames": []}]
        page = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
        code, out, _ = self.start([done(0, out="opened"), done(0, out=json.dumps({**page, "looks": looks}))], url=url)
        self.assertEqual((code, out["recorded"]), (0, "run-form.json"))
        run = run_folder.load(d, "form")
        (pg,) = run["pages"]
        self.assertEqual((run["run_id"], run["build"]), ("explore-form-2", "1.43.0"))
        self.assertEqual([(x["key"], x["status"]) for x in pg["states"]], [("tab: Details", "unvisited")])
        self.assertEqual(pg["transitions"], [link])

    def test_a_blocker_is_recorded_in_the_run_file_of_the_page_the_marker_names(self):
        """Found in review: step 1 had the explorer paste page-start's reason into a JSON fragment in single quotes, and
        a reason with a quote in it (`browser chrome can't start`) broke the shell. page-start records the blocker in
        the run file of the page the live run marker names, when that page's target is the url it opened; the
        explorer only closes the run."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/form"
        d = self.rundir("2026-11-30-PROJ-1")
        brief = lambda slug, target, mode="ticket": run_folder.brief(d, slug).write_text(
            f"# Explorer brief\nroute: /form\ntarget: {target}\nslug: {slug}\nrun_id: ticket-{slug}-1\nmode: {mode}\n"
        )
        rf = run_folder.run_file(d, "form")
        cant = [done(1, err="Error: chrome can't start: executable doesn't exist at /opt/x")]
        brief("form", url)
        ops.marker_start(self.proj, run_dir=d, slug="form")
        code, out, _ = self.start(list(cant), url=url)
        self.assertEqual((code, out["block_scope"], out["recorded"]), (1, "browser", "run-form.json"), out)
        self.assertIn("can't start", out["reason"])
        run = json.loads(rf.read_text())
        self.assertEqual(
            (run["run_id"], run["status"], run["block_scope"], run["summary"]),
            ("ticket-form-1", "BLOCKED", "browser", out["reason"]),
        )
        rf.unlink()
        login = [done(0), done(0, out='{"host":"login.microsoftonline.com","hasPassword":false}'), done(0)]
        for why, setup in (
            ("another page's target", lambda: brief("form", "https://qa.example.com/app/list")),
            ("an expired marker", lambda: ops.marker_start(self.proj, t=0, run_dir=d, slug="form")),
            ("a marker without a run", lambda: ops.marker_start(self.proj)),
        ):
            with self.subTest(why):
                brief("form", url)
                ops.marker_start(self.proj, run_dir=d, slug="form")
                setup()
                code, out, _ = self.start(list(login), url=url)
                self.assertEqual((code, out["block_scope"]), (1, "session"))
                self.assertNotIn("recorded", out)
                self.assertFalse(rf.exists())

    def test_browser_trouble_is_a_browser_blocker_and_bad_hosts_are_refused(self):
        self.config(**self.CFG)
        in_use = done(0, out="Error: Browser is already in use for /x/profiles/main")
        code, out, _ = self.start([in_use, done(0), in_use])
        self.assertEqual((code, out["block_scope"]), (1, "browser"))
        self.assertTrue(out["reason"].startswith("browser profile in use"), out)
        code, out, mrun = self.start([], url="https://evil.example.com/")
        self.assertEqual((code, out), (2, None))
        mrun.assert_not_called()

    def start_warm(self, seq):
        """page-start in a warm browser, with the browser's answers in seq: (its JSON, each command's verb and args)."""
        self.config(**self.CFG)
        session.ensure_profile_dir()
        session.signed_in_stamp().write_text("2026-12-01 09:00\n")
        session.open_stamp().write_text(json.dumps(
            {"browser": "chrome", "settle": None, "headed": False, "profile_key": session.profile_key(core.config())}
        ))  # fmt: skip
        opened = {"qa"}
        it = iter(seq)

        def run(cmd, **kw):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            if cmd[-2:] == ["-s=qa", "close"] and r.returncode == 0:
                opened.discard("qa")
            elif "-s=qa" in cmd and "open" in cmd and r.returncode == 0:
                opened.add("qa")
            return r

        with (
            mock.patch.object(subprocess, "run", side_effect=run) as mrun,
            mock.patch.object(session, "session_open", side_effect=lambda n: n in opened),
            mock.patch.object(session, "warm_start", return_value=True),
        ):
            code, out, err = cli("page-start", "https://qa.example.com/app/form")
        return json.loads(out), [c.args[0][2:] for c in mrun.call_args_list]

    def test_an_outage_keeps_the_warm_browser_and_says_no_expiry(self):
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        down = done(0, out=json.dumps({"host": "qa.example.com", "status": 503, "retried": True}))
        out, calls = self.start_warm([down])
        self.assertEqual((out["status"], out["block_scope"]), ("blocked", "page"), out)
        self.assertIn("HTTP 503", out["reason"])
        self.assertNotIn("expired", out["reason"])
        self.assertNotIn(["close"], calls)  # the session stays for the next page
        gone = done(0, out=json.dumps({"host": "", "netError": True}))
        out, calls = self.start_warm([gone])
        self.assertEqual((out["block_scope"], ["close"] in calls), ("browser", False), out)
        said = [(n["kind"], n["stage"]) for n in notices(self.home)]
        self.assertEqual(said, [("session_transient_error", "page_start")] * 2)

    def test_a_browser_that_went_away_opens_again_once(self):  # as session-check's; login-finish's never
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        closed = done(1, err="Error: Target page, context or browser has been closed")
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        signed_in = done(0, out='{"host":"qa.example.com","status":200}')
        out, calls = self.start_warm([closed, done(0), opened, signed_in, done(0, out="1.43.0\n"), NO_HITS])
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual([c[0] for c in calls if c and c[0] in ("close", "open")], ["close", "open"])
        said = [(n["kind"], n["cause"], n["stage"]) for n in notices(self.home)]
        self.assertEqual(said, [("session_recovered", "browser_reopened", "page_start")])
        out, calls = self.start_warm([closed, done(0), done(1, err="Error: chrome can't start")])
        self.assertEqual((out["status"], out["block_scope"]), ("blocked", "browser"), out)  # it did not open again
        self.assertIn("can't start", out["reason"])


class WarmStart(Base):
    """page-start reuses tab 0 of the warm `qa` browser an earlier page-start or run left open: its sign-in, session
    cookies and tab 0's session storage stay, while the last page's leftovers go (a video or recording stopped, routes
    and offline mode undone, other tabs closed, media emulation reset, console and request lists cleared). Anything
    unexpected, or a browser opened another way (the crawl's settle, headed, another browser or profile): a cold start."""

    URL = "https://qa.example.com/app/form"
    SIGNED_IN = [done(0, out='{"host":"qa.example.com","hasPassword":false}'), done(0, out="1.43.0\n"), NO_HITS]
    LIST = lambda *names: done(
        0,
        out="### Result\n" + "".join(f"- {i}: {'(current) ' if i == 0 else ''}[{n}](x)\n" for i, n in enumerate(names)),
    )
    IDLE = [
        done(0, out="### Result\nNo videos were recorded.\n"),
        done(1, out="### Error\nNo recording in progress, use recording-start to start one.\n"),
        done(0, out="### Result\nRemoved all 1 route(s)\n"),
        done(0, out="### Result\nNetwork is now online\n"),
        LIST("Old", "Pop", "Form"),  # tab-select 0
        LIST("Old", "Pop"),  # tab-close 2
        LIST("Old"),  # tab-close 1
        done(0, out='{"ok":true}'),  # the reset run-code
        done(0),  # console --clear
        done(0),  # requests --clear
        done(0, out="### Page\n- Page URL: https://qa.example.com/app/form\n"),  # goto
    ]
    WARM_CALLS = [
        ["video-stop"], ["recording-stop"], ["unroute"], ["network-state-set", "online"], ["tab-select", "0"],
        ["tab-close", "2"], ["tab-close", "1"], ["--raw", "run-code"], ["console", "--clear"],
        ["requests", "--clear"], ["goto", URL],
    ]  # fmt: skip

    def setUp(self):
        super().setUp()
        self.config(**SESSION_CFG)
        session.ensure_profile_dir()

    def start(self, seq, stamp=None, is_open=True):
        if stamp is not None:
            session.open_stamp().write_text(json.dumps(stamp))
        opened = {"qa"} if is_open else set()
        it = iter(seq)

        def run(cmd, **kw):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            if cmd[-2:] == ["-s=qa", "close"] and r.returncode == 0:
                opened.discard("qa")
            elif "-s=qa" in cmd and "open" in cmd and r.returncode == 0:
                opened.add("qa")
            return r

        with (
            mock.patch.object(subprocess, "run", side_effect=run) as mrun,
            mock.patch.object(session, "session_open", side_effect=lambda name: name in opened),
        ):
            code, out, err = cli("page-start", self.URL)
        return code, json.loads(out), [c.args[0][2:] for c in mrun.call_args_list]

    def explorers(self):
        return {"browser": "chrome", "settle": None, "headed": False, "profile_key": session.profile_key(core.config())}

    def cold(self):
        return [
            "open",
            "--browser=chrome",
            "--profile",
            str(session.profile_dir()),
            "--idle-timeout=28800000",
            self.URL,
        ]

    def test_a_warm_browser_is_reused_in_tab_0_with_the_last_pages_leftovers_gone(self):
        code, out, calls = self.start([*self.IDLE, *self.SIGNED_IN], self.explorers())
        self.assertEqual((code, out["status"], out["build"]), (0, "ok", "1.43.0"), out)
        warm = [c[:2] if c[:2] == ["--raw", "run-code"] else c for c in calls[: len(self.WARM_CALLS)]]
        self.assertEqual(warm, self.WARM_CALLS)
        self.assertNotIn("tab-new", [c[0] for c in calls])  # a fresh tab would lose tab 0's session storage
        self.assertNotIn("open", [c[0] for c in calls])
        self.assertIn('"url": "https://qa.example.com/app/form"', calls[7][2])  # the reset knows the next page

    def test_a_page_that_asks_before_it_is_left_is_left(self):  # review: a beforeunload dialog held the goto
        asked = done(0, out=(
            "### Page\n- Page URL: https://qa.example.com/app/old\n### Modal state\n"
            '- ["beforeunload" dialog with message "Leave site?"]: can be handled by dialog-accept or dialog-dismiss\n'
        ))  # fmt: skip
        left = done(0, out="### Page\n- Page URL: https://qa.example.com/app/form\n")
        code, out, calls = self.start([*self.IDLE[:-1], asked, left, *self.SIGNED_IN], self.explorers())
        self.assertEqual((code, out["status"]), (0, "ok"), out)
        self.assertEqual(calls[len(self.WARM_CALLS)], ["dialog-accept"])
        self.assertNotIn("open", [c[0] for c in calls])

    def test_a_recording_that_stops_cleanly_keeps_the_browser_warm(self):  # 0.42: no cold start, no lost session
        stopped = done(0, out="### Result\nRecording stopped. No actions were recorded.\n")
        filmed = done(0, out="### Result\n- [Video](.playwright-cli/video-1.webm)\n")
        code, out, calls = self.start([filmed, stopped, *self.IDLE[2:], *self.SIGNED_IN], self.explorers())
        self.assertEqual((code, out["status"]), (0, "ok"), out)
        self.assertNotIn("open", [c[0] for c in calls])

    def test_a_cold_open_records_how_the_browser_was_opened(self):
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        code, out, calls = self.start([opened, *self.SIGNED_IN], is_open=False)
        self.assertEqual((code, calls[0][0]), (0, "open"), calls)
        stamp = json.loads(session.open_stamp().read_text())
        self.assertEqual({k: stamp[k] for k in self.explorers()}, self.explorers())
        self.assertEqual((stamp["idle_ms"], stamp["has_ua"]), (28_800_000, False))

    def test_anything_unexpected_is_a_cold_start(self):
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        for why, warm in (
            ("a video that would not stop", [done(1, out="### Error\nboom")]),
            ("routes that would not go", [*self.IDLE[:2], done(1, out="### Error\nboom")]),
            ("a tab that would not close", [*self.IDLE[:5], done(1, err="boom")]),
            ("a reset that failed", [*self.IDLE[:7], done(1, out="### Error\nboom")]),
            ("lists that would not clear", [*self.IDLE[:8], done(1, out="### Error\nboom")]),
            ("a page that would not open", [*self.IDLE[:10], done(1, out="### Error\nnet::ERR_FAILED")]),
        ):
            with self.subTest(why):
                code, out, calls = self.start([*warm, done(0), opened, *self.SIGNED_IN], self.explorers())
                self.assertEqual((code, out["status"]), (0, "ok"), out)
                self.assertEqual(calls[len(warm) : len(warm) + 2], [["close"], self.cold()])

    def test_a_browser_that_could_not_be_reused_is_logged_with_the_step_and_a_cold_open_is_not(self):
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        self.start([opened, *self.SIGNED_IN], is_open=False)  # the first page: nothing to reuse
        self.start([done(0), opened, *self.SIGNED_IN], {**self.explorers(), "headed": True})  # the user's window
        self.assertEqual(notices(self.home), [])
        for warm in (
            [done(1, out="### Error\nboom")],
            [*self.IDLE[:2], done(1, out="### Error\nboom")],
            [*self.IDLE[:5], done(1, err="boom")],
            [*self.IDLE[:7], done(1, out="### Error\nboom")],
            [*self.IDLE[:8], done(1, out="### Error\nboom")],
            [*self.IDLE[:10], done(1, out="### Error\nnet::ERR_FAILED")],
        ):
            self.start([*warm, done(0), opened, *self.SIGNED_IN], self.explorers())
        with (
            mock.patch.object(session, "pw_run", side_effect=subprocess.TimeoutExpired("x", 15)),
            mock.patch.object(session, "warm_open", return_value=True),
        ):
            self.assertFalse(session.warm_start(core.config(), self.URL, {}))
        self.assertEqual(
            [n["step"] for n in notices(self.home) if n["kind"] == "warm_start_fallback"],
            ["video-stop", "unroute", "tab-close", "reset", "clear", "goto", "TimeoutExpired"],
        )

    def test_a_browser_opened_another_way_or_gone_is_not_reused(self):
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        for stamp, is_open in (
            ({**self.explorers(), "settle": 0}, True),  # the crawl's: it waits for nothing after a click
            ({**self.explorers(), "headed": True}, True),
            ({**self.explorers(), "browser": "msedge"}, True),
            ({**self.explorers(), "profile_key": "other-app"}, True),  # another app's or environment's sign-in
            (self.explorers(), False),  # closed (the idle timeout, a crash): no session socket
        ):
            with self.subTest(stamp=stamp, is_open=is_open):
                seq = [done(0), opened, *self.SIGNED_IN] if is_open else [opened, *self.SIGNED_IN]
                code, out, calls = self.start(seq, stamp, is_open)
                self.assertEqual((code, out["status"]), (0, "ok"), out)
                self.assertNotIn(["video-stop"], calls)

    def test_closing_the_browser_forgets_how_it_was_opened(self):
        session.open_stamp().write_text(json.dumps(self.explorers()))
        with mock.patch.object(subprocess, "run", return_value=done(0)):
            session.close_qa(session.pw_env())
        self.assertFalse(session.open_stamp().exists())


class SignInCheck(Base):
    """session.check_sign_in, the one sign-in check session-check, page-start and login-finish's two checks ask: one
    run-code reads the page, its state comes back in a SignIn with its reason, HTTP status, build and the page's answer.
    The caller chooses the session, whether the build is read, the stage its notices are said under and whether a
    browser that went away opens again once."""

    URL = "https://qa.example.com/app/form"
    CLOSED = done(1, err="Error: Target page, context or browser has been closed")
    SIGNED_IN = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))

    def setUp(self):
        super().setUp()
        self.config(**SESSION_CFG)
        session.ensure_profile_dir()
        session.signed_in_stamp().write_text("2026-12-01 09:00\n")  # signed in before: a sign-in page is an expiry

    def check(self, *replies, **ask):
        """check_sign_in with the browser's answers in order: (its SignIn, the commands it ran)."""
        cfg = core.config()
        with mock.patch.object(subprocess, "run", side_effect=list(replies)) as mrun:
            got = session.check_sign_in(
                cfg, core.allowed_hosts(cfg), session.pw_env(), session.SignInAsk(ask.pop("url", self.URL), **ask)
            )
        return got, [c.args[0] for c in mrun.call_args_list]

    def state(self, page, **ask):
        got, _ = self.check(done(0, out=json.dumps(page)), **ask)
        return got.state, got.status

    def said(self):
        log = self.home / "plugin-log.jsonl"
        n = len(log.read_text().splitlines()) if log.is_file() else 0
        return lambda: [{k: v for k, v in r.items() if k in ("kind", "cause", "stage", "status")}
                        for r in notices(self.home)[n:]]  # fmt: skip

    def test_each_state_from_what_the_page_shows(self):
        for page, want in (
            ({"host": "qa.example.com", "status": 200}, ("valid", 200)),
            ({"host": "QA.example.com:443", "status": 200}, ("valid", 200)),
            ({"host": "api.qa.example.com", "status": 200}, ("valid", 200)),  # under an allowed host
            ({"host": "qa.example.com", "status": 200, "refreshed": True}, ("refreshed", 200)),
            ({"host": "login.microsoftonline.com", "status": 200}, ("expired", 200)),
            ({"host": "LOGIN.MICROSOFTONLINE.COM:443", "hasPassword": False}, ("expired", 0)),
            ({"host": "qa.example.com", "login": True, "status": 200}, ("expired", 200)),
            ({"host": "qa.example.com", "hasPassword": True}, ("expired", 0)),  # an older answer: no `login`
            ({"host": "qa.example.com", "hasPassword": True, "login": False}, ("valid", 0)),  # a change-password form
            ({"host": "qa.example.com", "status": 401}, ("expired", 401)),
            ({"host": "idp.corp.example", "status": 200}, ("off_host", 200)),  # another provider's sign-in page
            ({"host": "qa.example.com.evil.example", "status": 200}, ("off_host", 200)),
            ({"host": "qa.example.com", "status": 503}, ("transient_error", 503)),
            ({"host": "", "netError": True}, ("transient_error", 0)),
            ({"host": "qa.example.com", "status": 404}, ("valid", 404)),  # the page's own error: page-start blocks it
        ):
            with self.subTest(page=page):
                self.assertEqual(self.state(page), want)
        got, calls = self.check(done(0, out=json.dumps(json.dumps({"host": "idp.corp.example"}))))  # --raw quotes it
        self.assertEqual((got.state, got.page), ("off_host", {"host": "idp.corp.example"}))
        self.assertIn("the page is on idp.corp.example, outside allowedHosts", got.reason)
        self.assertEqual(calls[0][:4], ["playwright-cli", "-s=qa", "--raw", "run-code"])
        self.assertEqual(self.check(self.SIGNED_IN)[0].reason, "")
        self.assertEqual(self.check(self.SIGNED_IN, session="qa-login")[1][0][:2], ["playwright-cli", "-s=qa-login"])
        for page in ({"host": "qa.example.com", "status": 503}, {"host": "", "netError": True}):
            self.assertIn("not a sign-in", self.check(done(0, out=json.dumps(page)))[0].reason)
        got, _ = self.check(done(0, out='{"host":"login.microsoftonline.com"}'))
        self.assertEqual(got.reason, "session expired, run /qa-sdet:qa-login")
        session.signed_in_stamp().unlink()  # never signed in: missing_auth, not expired
        for page in ({"host": "login.microsoftonline.com"}, {"host": "qa.example.com", "login": True}):
            got, _ = self.check(done(0, out=json.dumps(page)))
            self.assertEqual((got.state, got.reason), ("missing_auth", "not signed in yet: run /qa-sdet:qa-login"))
        self.assertEqual(self.state({"host": "idp.corp.example"})[0], "off_host")  # signed in somewhere else

    def test_an_ssoHost_written_with_its_default_port_still_names_the_sign_in_page(self):
        """doctor accepts ssoHost with a port; location.host leaves out 443 and 80, so the sign-in page read as signed in."""
        for sso, host in (
            ("login.example.com:443", "login.example.com"),
            ("login.example.com:8443", "login.example.com:8443"),
            ("login.example.com.:8443", "login.example.com:8443"),  # its trailing dot, as without a port
            ("login.example.com:8443", "login.example.com.:8443"),
            ("login.example.com:", "login.example.com"),
        ):
            self.config(**{**SESSION_CFG, "ssoHost": sso})
            self.assertEqual(self.state({"host": host, "hasPassword": False})[0], "expired", sso)
        # another port of that host is not it (the host is allowed here: a page outside allowedHosts is no sign-in either)
        self.config(
            **{
                **SESSION_CFG,
                "ssoHost": "login.example.com:8443",
                "allowedHosts": ["qa.example.com", "login.example.com"],
            }
        )
        self.assertEqual(self.state({"host": "login.example.com:9443", "hasPassword": False})[0], "valid")

    def test_a_check_that_failed_is_a_browser_state(self):
        for reply, state, said in (
            (done(1, err="boom"), "browser_error", "browser tool failed: session-check eval failed (boom)"),
            (subprocess.TimeoutExpired("playwright-cli", 60), "browser_error", "session-check eval failed"),
            (done(0, out="### Result\nnope"), "browser_error", "unexpected session-check output (### Result"),
            (done(0, out='{"error":"the page never answered"}'), "browser_error", "unexpected session-check output"),
            (done(0, out='{"host":"qa.example.com","error":"boom"}'), "browser_error", "browser tool failed: boom"),
            (self.CLOSED, "browser_disconnected", "has been closed"),
        ):
            with self.subTest(said=said):
                got, calls = self.check(reply)
                self.assertEqual((got.state, got.status, got.build, len(calls)), (state, 0, None, 1))
                self.assertIn(said, got.reason)
        self.assertEqual(self.check(done(1, err="boom"))[0].page, {})

    def test_each_state_is_said_under_the_callers_stage_and_none_without_one(self):
        """The plugin log names a state's kind and numbers, never a URL: an expiry's cause is missing_auth, off_host or
        sso_or_form; a check with no stage (login-finish's) says nothing itself."""
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        expired = lambda cause: [{"kind": "session_expired", "stage": "page_start", "cause": cause}]
        for page, said in (
            ({"host": "qa.example.com", "status": 200}, []),
            ({"host": "qa.example.com", "status": 404}, []),
            ({"host": "qa.example.com", "status": 200, "refreshed": True},
             [{"kind": "session_recovered", "cause": "silent_sso_redirect", "stage": "page_start"}]),
            ({"host": "login.microsoftonline.com"}, expired("sso_or_form")),
            ({"host": "qa.example.com", "status": 401}, expired("sso_or_form")),
            ({"host": "idp.corp.example"}, expired("off_host")),
            ({"host": "qa.example.com", "status": 503},
             [{"kind": "session_transient_error", "stage": "page_start", "status": 503}]),
            ({"host": "", "netError": True}, [{"kind": "session_transient_error", "stage": "page_start", "status": 0}]),
        ):  # fmt: skip
            with self.subTest(page=page):
                new = self.said()
                self.state(page, stage="page_start")
                self.assertEqual(new(), said)
                self.state(page)
                self.assertEqual(new(), said)  # no stage: nothing more
        new = self.said()
        self.check(done(1, err="boom"), stage="session_check")
        self.assertEqual(new(), [])  # a browser error is no sign-in state
        session.signed_in_stamp().unlink()
        self.state({"host": "login.microsoftonline.com"}, stage="session_check")
        self.assertEqual(new(), [{"kind": "session_expired", "stage": "session_check", "cause": "missing_auth"}])

    def test_a_browser_that_went_away_opens_again_once_when_the_caller_asks(self):
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        reopen = mock.Mock()
        new = self.said()
        got, calls = self.check(self.CLOSED, self.SIGNED_IN, stage="page_start", reopen=reopen)
        self.assertEqual((got.state, len(calls), reopen.call_count), ("valid", 2, 1))
        self.assertEqual(new(), [{"kind": "session_recovered", "cause": "browser_reopened", "stage": "page_start"}])
        got, calls = self.check(self.CLOSED, self.CLOSED, stage="session_check", reopen=reopen)
        self.assertEqual((got.state, len(calls), reopen.call_count), ("browser_disconnected", 2, 2))  # once a check
        got, calls = self.check(self.CLOSED, stage="session_check")
        self.assertEqual((got.state, len(calls)), ("browser_disconnected", 1))  # not asked: never
        got, calls = self.check(done(1, err="boom"), stage="session_check", reopen=reopen)
        self.assertEqual((got.state, len(calls), reopen.call_count), ("browser_error", 1, 2))  # gone only

        class Stop(Exception):
            pass

        with self.assertRaises(Stop):  # a reopen that failed ends the check: the caller says why
            self.check(self.CLOSED, stage="page_start", reopen=mock.Mock(side_effect=Stop))
        said = [n["stage"] for n in new() if n["cause"] == "browser_reopened"]
        self.assertEqual(said, ["page_start", "session_check", "page_start"])  # each reopen, under its caller's stage

    def test_the_build_is_read_in_the_same_call_on_a_signed_in_page_when_asked(self):
        """As page-start's: one run-code, not one more a source (each waits the session's settle); a source that failed
        leaves it unknown; none is read for a page that is no signed-in one, nor unless asked."""
        sources = [{"type": "selector", "value": "footer .version"}, {"type": "url", "value": "/version.txt"}]
        self.config(**{**SESSION_CFG, "buildSource": sources})
        page = {"host": "qa.example.com", "hasPassword": False, "builds": [{"text": "1.43.0"}, {"text": "mod-1.0"}]}
        got, calls = self.check(done(0, out=json.dumps(page)), read_build=True)
        self.assertEqual((got.state, got.build, len(calls)), ("valid", "1.43.0+mod-1.0", 1))
        for part in (
            "footer .version",
            "/version.txt",
            '"host": "qa.example.com"',
            "checkVisibility",
            '"settle": 10000',
        ):
            self.assertIn(part, calls[0][-1])
        failed = {**page, "builds": [{"text": "1.43.0"}, {"error": "TypeError: Failed to fetch"}]}
        self.assertEqual(self.check(done(0, out=json.dumps(failed)), read_build=True)[0].build, "unknown")
        got, calls = self.check(done(0, out=json.dumps(page)))
        self.assertEqual((got.build, "footer .version" in calls[0][-1]), (None, False))  # not asked
        for off in ({"host": "login.microsoftonline.com", "builds": None}, {"host": "qa.example.com", "status": 503}):
            got, calls = self.check(done(0, out=json.dumps(off)), read_build=True)
            self.assertEqual((got.build, len(calls)), (None, 1), off)
        # its own HTTP error: the call read none, so each source is read on its own, unless the caller blocks the page
        error = done(0, out='{"host":"qa.example.com","status":404}')
        got, calls = self.check(error, done(0, out="1.43.0\n"), done(0, out="mod-1.0\n"), read_build=True)
        self.assertEqual((got.build, [c[3] for c in calls[1:]]), ("1.43.0+mod-1.0", ["eval", "eval"]))
        got, calls = self.check(error, read_build=True, page_errors_block=True)
        self.assertEqual((got.state, got.status, got.build, len(calls)), ("valid", 404, None, 1))
        self.config(**SESSION_CFG)  # one source, read on its own (another allowed host), that failed: unknown
        moved = done(0, out='{"host":"api.qa.example.com","hasPassword":false}')
        self.assertEqual(self.check(moved, done(1, err="boom"), read_build=True)[0].build, "unknown")


NODE_PAGE = r"""
const t0 = Date.now(), [samples, resp, pageFetch] = ARGS;
const at = () => (samples.find(([until]) => Date.now() - t0 < until) || samples[samples.length - 1])[1];
global.fetch = async () => ({ok: pageFetch.status < 400, status: pageFetch.status, text: async () => pageFetch.body,
  headers: {get: h => (pageFetch.headers || {})[h.toLowerCase()] || null}});
const page = {
  evaluate: async (fn, arg) => typeof fn === 'string' ? at() : fn(arg),
  waitForTimeout: ms => new Promise(r => setTimeout(r, ms)), goto: async () => {}, url: () => 'https://qa.example.com/app',
  context: () => ({request: {get: async () => ({ok: () => resp.status < 400, status: () => resp.status,
    text: async () => resp.body, headersArray: () => Object.entries(resp.headers || {}).map(([name, value]) => ({name, value}))})}}),
  locator: () => ({elementHandles: async () => []}),
};
(CODE)(page).then(r => console.log(JSON.stringify({r, ms: Date.now() - t0})));
"""
SHELL = {"host": "qa.example.com", "path": "/app", "login": False, "readyState": "complete", "status": 200}
IDP = {"host": "login.example.com", "path": "/authorize", "login": True, "readyState": "complete", "status": 200}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class StartCodeInNode(Base):
    """session.start_code's run-code run in Node against a fake page: what it answers as the page changes under it, and
    what a build source that answers an error reads as."""

    def setUp(self):
        super().setUp()
        self.config(**SESSION_CFG)
        session.ensure_profile_dir()
        session.signed_in_stamp().write_text("2026-12-01 09:00\n")

    def run_start(self, samples, sources=(), resp=None, page_fetch=None):
        """start_code's answer on a page that shows each sample until its time (ms), and the ms it took."""
        pairs = [(bs, None) for bs in sources]
        with mock.patch.object(session, "STABLE_LOGIN_MS", 300):  # a sign-in page held this long is one
            code = session.start_code("https://qa.example.com/app", pairs, (), "login.example.com")
        args = [samples, resp or {"status": 200, "body": ""}, page_fetch or {"status": 200, "body": ""}]
        js = NODE_PAGE.replace("ARGS", json.dumps(args)).replace("CODE", code)
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True)
        got = json.loads(r.stdout)
        return got["r"], got["ms"]

    def state(self, page):
        cfg = core.config()
        return session._state_of(cfg, core.allowed_hosts(cfg), page).state

    def test_an_app_shell_that_goes_to_the_sign_in_page_a_moment_later_is_expired(self):  # issue #227
        page, _ = self.run_start([[400, SHELL], [10**9, IDP]])
        self.assertEqual((page["host"], self.state(page)), ("login.example.com", "expired"), page)

    def test_a_settled_signed_in_page_is_accepted_after_one_second_sample(self):  # issue #227: what it costs
        page, ms = self.run_start([[10**9, SHELL]])
        self.assertEqual(self.state(page), "valid", page)
        self.assertGreaterEqual(ms, session.CONFIRM_MS)
        self.assertLess(ms, session.CONFIRM_MS + 400)  # one more sample, never a long wait

    def test_a_build_source_that_answers_an_error_is_no_build(self):  # issue #211
        self.config(**{**SESSION_CFG, "buildSource": {"type": "url", "value": "/version.json"}})
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        cfg = core.config()
        pairs, _ = session._build_sources(cfg, core.allowed_hosts(cfg))
        for body in ('{"error":"Not Found","path":"/version.json"}', "<html>" + "Not found. " * 40 + "</html>"):
            with self.subTest(body=body[:20]):
                page, _ = self.run_start(
                    [[10**9, SHELL]],
                    [bs for bs, _ in pairs],
                    {"status": 404, "body": body},
                    {"status": 404, "body": body},
                )
                self.assertEqual(session._start_build(cfg, core.allowed_hosts(cfg), {}, pairs, page), "unknown", page)
        self.assertIn("build_unreadable", [n["kind"] for n in notices(self.home)])
        good, _ = self.run_start([[10**9, SHELL]], [bs for bs, _ in pairs], {"status": 404, "body": "x"},
                                 {"status": 200, "body": "1.43.0"})  # fmt: skip
        self.assertEqual(session._start_build(cfg, core.allowed_hosts(cfg), {}, pairs, good), "1.43.0")
        for btype in ("url", "header"):  # the eval read source by source checks the answer too
            self.assertIn("r.ok", session.build_js({"type": btype, "value": "/v"}, {"qa.example.com"}))


PAGE_STATE_NODE = r"""
const [forms, path] = ARGS;
const shown = {disabled: false, checkVisibility: () => true, getBoundingClientRect: () => ({width: 100, height: 20})};
const all = [];
for (const f of forms) {
  const form = {innerText: f.text, querySelectorAll: sel => sel.includes('password') ? form.pws
    : form.submits.filter(s => sel.includes(s.type) || sel.includes(s.tag))};
  form.pws = f.passwords.map(ac => ({...shown, autocomplete: ac, closest: s => s === 'form' ? form : null}));
  form.submits = (f.submits || []).map(([tag, type, value]) => ({tag, type, value}));
  all.push(...form.pws);
}
global.getComputedStyle = () => ({visibility: 'visible', display: 'block', opacity: '1'});
global.location = {host: 'qa.example.com', pathname: path, search: '', hash: ''};
global.performance = {getEntriesByType: () => [{responseStatus: 200}]};
global.document = {readyState: 'complete', body: {innerText: ''}, querySelectorAll: () => all};
console.log(JSON.stringify(STATE));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PageStateInNode(Base):
    """session.PAGE_STATE_JS run in Node against fake forms: which password field is a sign-in."""

    def login(self, forms, path="/"):
        js = PAGE_STATE_NODE.replace("ARGS", json.dumps([forms, path])).replace("STATE", session.PAGE_STATE_JS)
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True)
        return json.loads(r.stdout)["login"]

    def test_a_sign_in_form_that_blocks_autofill_is_still_a_sign_in(self):  # issue #228
        one = lambda ac, text, **kw: [{"passwords": [ac], "text": text, **kw}]
        for forms, path, want in (
            (one("new-password", "Username\nPassword\nLog on"), "/", True),
            (one("new-password", "Username\nPassword\nSign on"), "/", True),
            (one("new-password", "Username\nPassword", submits=[["input", "submit", "Sign in"]]), "/auth", True),
            (one("new-password", "Username\nPassword"), "/", True),  # one field and no second: a sign-in
            (one("current-password", "Username\nPassword\nLog on"), "/", True),
            # a change-password form: two fields, or a settings page that says new password
            ([{"passwords": ["current-password", "new-password"], "text": "Change password\nSave"}], "/", False),
            (one("new-password", "New password\nSave"), "/settings/account", False),
        ):
            with self.subTest(forms=forms, path=path):
                self.assertEqual(self.login(forms, path), want)


class LoginFinish(Base):
    """`qa-mem login-finish`: the sign-in window, still open, checked; its session cookies, the app's session storage
    and its User-Agent handed to the warm headless `qa` browser (no secret on a command line, in an output, a log or a
    file that stays); the sign-in window closed and the headless one left warm. Not signed in yet: the window stays."""

    SECRET = "sid-s3cr3t-value"

    def setUp(self):
        super().setUp()
        self.config(**{**SESSION_CFG, "allowedHosts": ["qa.example.com"]})
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        os.environ["XDG_RUNTIME_DIR"] = str(self.t / "run")
        (self.t / "run").mkdir()

    def finish(self, seq, login_open=True, *args):
        self.scripts = []

        sockets = {"qa-login"} if login_open else set()

        def run(cmd, **kw):
            if cmd[-2:] == ["-s=qa-login", "close"]:
                sockets.discard("qa-login")
            if "--filename" in cmd:  # the hand-off script: owner-only, in the runtime folder, while it runs
                f = Path(cmd[cmd.index("--filename") + 1])
                self.scripts.append((f, stat.S_IMODE(f.stat().st_mode), f.read_text()))
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r

        it = iter(seq)
        with (
            mock.patch.object(subprocess, "run", side_effect=run) as mrun,
            mock.patch.object(session, "session_open", side_effect=lambda n: n in sockets),
        ):
            code, out, err = cli("login-finish", *args)
        return (
            code,
            out,
            err,
            [c.args[0] for c in mrun.call_args_list],
            [c.kwargs.get("env") or {} for c in mrun.call_args_list],
        )

    def captured(self):
        return {
            "ua": "Mozilla/5.0 (X11; Linux x86_64) Chrome/150.0 Safari/537.36",
            "cookies": [{"name": "sid", "value": self.SECRET, "domain": "qa.example.com", "path": "/", "expires": -1}],
            "storage": {"https://qa.example.com": {"msal.token": "tok-" + self.SECRET}},
        }

    def test_a_full_hand_off_leaves_the_headless_browser_warm_with_the_session(self):
        signed_in = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))
        injected = done(
            0, out=json.dumps({"cookies_added": 1, "cookies_failed": 0, "storage_origins": 1, "storage_keys": 1})
        )
        seq = [signed_in, done(0, out=json.dumps(self.captured())), done(0), done(0, out="opened"), injected, done(0),
               signed_in, done(0), done(0)]  # fmt: skip
        code, out, err, calls, envs = self.finish(seq)
        self.assertEqual((code, out, err), (0, "ok\n", ""))
        verbs = [c[c.index(next(a for a in c if a.startswith("-s="))) :][:2] for c in calls]
        self.assertEqual(verbs[:5], [["-s=qa-login", "--raw"], ["-s=qa-login", "--raw"], ["-s=qa-login", "close"],
                                     ["-s=qa", "open"], ["-s=qa", "--raw"]])  # fmt: skip
        self.assertIn("about:blank", calls[3])  # opened blank: the cookies are in before the app's first request
        self.assertEqual(envs[3]["PLAYWRIGHT_MCP_USER_AGENT"], self.captured()["ua"])
        [(script, mode, text)] = self.scripts
        self.assertEqual((mode, script.parent), (0o600, self.t / "run/qa-sdet"))
        self.assertIn(self.SECRET, text)  # it was in the script while it ran...
        self.assertFalse(script.exists())  # ...and the script is gone
        for c in calls:
            self.assertNotIn(self.SECRET, " ".join(c))  # never on a command line
        self.assertNotIn(self.SECRET, out + err)
        self.assertNotIn(self.SECRET, (self.home / "plugin-log.jsonl").read_text())
        meta = session.profile_meta_path().read_text()
        self.assertIn("Chrome/150.0", meta)
        self.assertNotIn(self.SECRET, meta)
        self.assertTrue(session.signed_in_stamp().is_file())
        self.assertNotIn(["-s=qa", "close"], [c[-2:] for c in calls])  # the headless browser stays open
        said = [e for e in notices(self.home) if e["kind"] == "session_handoff"]
        self.assertEqual((said[0]["mode"], said[0]["cookies_added"], said[0]["storage_origins"]), ("full", 1, 1))

    def test_not_signed_in_yet_keeps_the_window_open_for_mfa(self):
        on_sso = done(0, out=json.dumps({"host": "login.microsoftonline.com", "status": 200, "login": True}))
        code, out, err, calls, _ = self.finish([on_sso])
        self.assertEqual(code, 1)
        self.assertIn("finish signing in", err)
        self.assertEqual(len(calls), 1)  # no close, no capture: the user finishes and replies done again
        down = done(0, out=json.dumps({"host": "qa.example.com", "status": 503}))
        self.assertEqual(self.finish([down])[0], 2)

    def test_the_script_goes_even_when_the_hand_off_fails(self):
        signed_in = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))
        seq = [signed_in, done(0, out=json.dumps(self.captured())), done(0), done(0, out="opened"),
               subprocess.TimeoutExpired("run-code", 45), done(0)]  # fmt: skip
        code, out, err, calls, _ = self.finish(seq)
        self.assertEqual(code, 2)
        [(script, _, _)] = self.scripts
        self.assertFalse(script.exists())
        self.assertNotIn(self.SECRET, out + err)

    def test_an_outage_after_the_hand_off_keeps_the_session_in_the_warm_browser(self):  # review: it closed it
        signed_in = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))
        down = done(0, out=json.dumps({"host": "qa.example.com", "status": 503}))
        seq = [signed_in, done(0, out=json.dumps(self.captured())), done(0), done(0, out="opened"), done(0, out="{}"),
               done(0), down]  # fmt: skip
        code, out, err, calls, _ = self.finish(seq)
        self.assertEqual(code, 2)
        self.assertIn("HTTP 503", err)
        self.assertIn("kept", err)
        self.assertNotIn(["-s=qa", "close"], [c[-2:] for c in calls])
        self.assertTrue(session.signed_in_stamp().is_file())  # you did sign in

    def test_a_hand_off_that_did_not_sign_in_is_said_as_the_other_stages_say_it(self):
        """#164: its session_expired notice named the raw state as its cause (expired, browser_error); it is said as
        session-check's and page-start's are: missing_auth, off_host or sso_or_form, and a browser error is no expiry.
        Neither of login-finish's checks opens a browser that went away again."""
        signed_in = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))
        handed = [signed_in, done(0, out=json.dumps(self.captured())), done(0), done(0, out="opened"),
                  done(0, out="{}"), done(0)]  # fmt: skip
        closed = done(1, err="Error: Target page, context or browser has been closed")
        for page, code, cause, stamped in (
            ({"host": "login.microsoftonline.com", "status": 200}, 1, "missing_auth", False),
            ({"host": "login.microsoftonline.com", "status": 200}, 1, "sso_or_form", True),
            ({"host": "idp.corp.example", "status": 200}, 1, "off_host", False),
            (None, 2, None, False),
            (closed, 2, None, False),
        ):
            with self.subTest(page=page, stamped=stamped):
                session.signed_in_stamp().unlink(missing_ok=True)
                if stamped:
                    session.ensure_profile_dir()
                    session.signed_in_stamp().write_text("2026-12-01 09:00\n")
                n = len(notices(self.home))
                answer = (
                    done(1, err="boom") if page is None else page if page is closed else done(0, out=json.dumps(page))
                )
                got, _, err, calls, _ = self.finish([*handed, answer, done(0)])
                self.assertEqual(got, code, err)
                self.assertIn("run /qa-sdet:qa-login again", err)
                self.assertEqual(calls[-1][-2:], ["-s=qa", "close"])  # no second check: it closes
                said = [(e["stage"], e["cause"]) for e in notices(self.home)[n:] if e["kind"] == "session_expired"]
                self.assertEqual(said, [("login_finish", cause)] if cause else [])
        code, _, err, calls, _ = self.finish([closed])  # the sign-in window: checked once
        self.assertEqual((code, len(calls)), (2, 1), err)
        self.assertIn("has been closed", err)

    def test_a_hand_off_whose_counts_never_came_back_is_not_said_full(self):
        signed_in = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))
        seq = [signed_in, done(0, out=json.dumps(self.captured())), done(0), done(0, out="opened"),
               done(1, out="### Error\nboom"), done(0), signed_in, done(0), done(0)]  # fmt: skip
        self.assertEqual(self.finish(seq)[0], 0)
        said = [e for e in notices(self.home) if e["kind"] == "session_handoff"]
        self.assertEqual(said[0]["mode"], "unconfirmed")

    def test_a_runtime_folder_that_is_no_folder_of_yours_stops_it_before_the_window_closes(self):
        (self.t / "elsewhere").mkdir()
        (self.t / "run/qa-sdet").symlink_to(self.t / "elsewhere")
        signed_in = done(0, out=json.dumps({"host": "qa.example.com", "status": 200}))
        code, out, err, calls, _ = self.finish([signed_in])
        self.assertEqual(code, 2)
        self.assertIn("no folder of yours", err)
        self.assertNotIn(["-s=qa-login", "close"], [c[-2:] for c in calls])  # the sign-in is still in the window

    def test_the_script_goes_on_sigterm_and_one_a_killed_run_left_is_swept(self):
        import signal

        class Term(Exception):
            pass

        def term(*_):
            raise Term

        d = session._handoff_dir()
        old = d / ".handoff-0123456789abcdef.js"
        old.write_text("left by a killed qa-mem")
        os.utime(old, (1, 1))
        before = signal.signal(signal.SIGTERM, term)  # a test that fails must not kill the test run
        try:
            with self.assertRaises(SystemExit), session._secret_script("secret") as f:
                path = f
                os.kill(os.getpid(), signal.SIGTERM)  # a Bash-tool timeout mid hand-off
            self.assertEqual(signal.getsignal(signal.SIGTERM), term)  # put back
        finally:
            signal.signal(signal.SIGTERM, before)
        self.assertFalse(path.exists())
        self.assertFalse(old.exists())

    def test_a_window_closed_before_done_falls_back_to_the_profile(self):
        with mock.patch.object(session, "session_check", return_value=0) as check:
            self.assertEqual(self.finish([], False)[0], 0)
        check.assert_called_once_with(record=True, read_build=False, keep_open=True)


class SessionCloseAndReset(Base):
    """`qa-mem session-close` closes the warm browser and a sign-in window; `session-reset` also deletes this config's
    profile and its files (never another app's, never through a link)."""

    def setUp(self):
        super().setUp()
        self.config(**SESSION_CFG)

    def test_close_closes_both_and_reset_deletes_only_this_profile(self):
        mine = session.ensure_profile_dir()
        (mine / "Default").mkdir()
        session.signed_in_stamp().write_text("x")
        session.write_profile_meta(core.config(), {"headed_user_agent": "ua"})
        other = session.profiles_root() / "other-app-x-chrome-12345678"
        other.mkdir()
        (session.profiles_root() / ".other-app-x-chrome-12345678.signed-in").write_text("x")
        with (
            FakeBrowser(lambda cmd: done(0)) as browser,
            mock.patch.object(session, "session_open", side_effect=lambda n: n == "qa-login"),
        ):
            code, out, _ = cli("session-close")
        self.assertEqual(code, 0)
        self.assertIn(["playwright-cli", "-s=qa-login", "close"], browser.calls)
        self.assertTrue(mine.is_dir())  # close keeps the sign-in
        with (
            FakeBrowser(lambda cmd: done(0)),
            mock.patch.object(session, "session_open", return_value=False),
        ):
            code, out, _ = cli("session-reset")
        self.assertEqual(code, 0)
        self.assertIn("/qa-sdet:qa-login", out)
        self.assertFalse(mine.exists())
        self.assertFalse(session.signed_in_stamp().exists())
        self.assertFalse(session.profile_meta_path().exists())
        self.assertTrue(other.is_dir())
        self.assertTrue((session.profiles_root() / ".other-app-x-chrome-12345678.signed-in").exists())

    def test_reset_before_the_first_open_deletes_the_old_profile_that_would_become_this_ones(self):  # review
        root = session.profiles_root()
        (root / "main/Default").mkdir(parents=True)
        (root / ".signed-in").write_text("2026-12-01 09:00\n")
        with (
            FakeBrowser(lambda cmd: done(0)),
            mock.patch.object(session, "session_open", return_value=False),
        ):
            self.assertEqual(cli("session-reset")[0], 0)
        self.assertFalse((root / "main").exists())
        session.ensure_profile_dir()
        self.assertFalse(session.signed_in_stamp().exists())  # no sign-in came back with the next open

    def test_reset_with_a_broken_config_deletes_nothing(self):
        root = session.profiles_root()
        (root / "main/Default").mkdir(parents=True)
        core.CONFIG.write_text("{broken")
        code, _, err = cli("session-reset")
        self.assertEqual(code, 2)
        self.assertIn("unreadable", err)
        self.assertTrue((root / "main/Default").is_dir())

    def test_reset_never_follows_a_link_in_the_profiles_place(self):
        session.profiles_root().mkdir(parents=True)
        elsewhere = self.t / "elsewhere"
        (elsewhere / "keep").mkdir(parents=True)
        session.profile_dir().symlink_to(elsewhere)
        with (
            FakeBrowser(lambda cmd: done(0)),
            mock.patch.object(session, "session_open", return_value=False),
        ):
            cli("session-reset")
        self.assertTrue((elsewhere / "keep").is_dir())
        self.assertFalse(session.profile_dir().is_symlink())


if __name__ == "__main__":
    unittest.main()
