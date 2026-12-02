"""The `qa` browser session (qa_sdet.session): `browser-open`, `session-check` and `page-start`."""

import hashlib
import json
import os
import socket
import stat
import subprocess
import threading
import unittest
from pathlib import Path
from unittest import mock

from support import SESSION_CFG, Base, cli, cli_mod, core, done

from qa_sdet import session

NO_HITS = done(0, out=json.dumps({"top": {"v": [], "frames": 0}, "frames": []}) + "\n")  # probe broken: nothing


def notices(home):
    """The notices in a project's plugin log."""
    log = home / "plugin-log.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines()] if log.is_file() else []
    return [r for r in rows if r["type"] == "notice"]


def raw(value):
    """What `playwright-cli --raw eval` prints for a script that returns JSON.stringify(value)."""
    return done(0, out=json.dumps(json.dumps(value)) + "\n")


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


class FakeDaemon:
    """A session's daemon as playwright-cli 0.1.24 runs it: a Unix socket that answers each JSON line with one.
    answer(message) gives the reply's fields ({"result": …} or {"error": …}), None to hang up, or "hold" to keep
    silent. `got` holds each message with the number of the connection it came on."""

    def __init__(self, path, answer):
        self.answer, self.got, self.conns = answer, [], 0
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.conns += 1
            threading.Thread(target=self.talk, args=(conn, self.conns), daemon=True).start()

    def talk(self, conn, n):
        buf = b""
        with conn:
            while chunk := conn.recv(65536):
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    msg = json.loads(line)
                    self.got.append((n, msg))
                    reply = self.answer(msg)
                    if reply is None:
                        return
                    if reply != "hold":
                        conn.sendall(json.dumps({"id": msg["id"], **reply}).encode() + b"\n")

    def close(self):
        self.srv.close()


HELP = {
    "booleanOptions": ["all", "submit", "hide", "headed"],
    "commands": {
        **{c: {"flags": {}, "args": []} for c in ("open", "close", "list", "kill-all", "install-browser")},
        "eval": {"flags": {"filename": "string"}, "args": ["func", "target"]},
        "requests": {"flags": {"all": "boolean", "filter": "string"}, "args": []},
        "response-body": {"flags": {"filename": "string"}, "args": ["index"], "raw": True},
        "screenshot": {"flags": {"filename": "string"}, "args": ["target"]},
        "highlight": {"flags": {"hide": "boolean", "style": "string"}, "args": ["target"]},
        "snapshot": {"flags": {"filename": "string"}, "args": ["target"]},
        "click": {"flags": {"modifiers": "string"}, "args": ["target", "button"]},
    },
}
VERSION = "1.66.0-alpha-1794252756000"


class DaemonSocket(Base):
    """A command for a browser that is open goes to its daemon's socket, as playwright-cli's client sends it: one
    connection a process, ~1 ms a command instead of a ~35 ms Node start. Whatever the socket can't carry exactly as
    the client would goes through the client, and a command that reached the daemon is never sent again."""

    def setUp(self):
        super().setUp()
        os.environ.pop(session.CLIENT_ENV, None)
        os.environ["XDG_CACHE_HOME"] = str(self.t / "cache")
        session._client_found.clear()
        self.addCleanup(session._client_found.clear)
        self.addCleanup(session._close_sockets)
        bin_dir, pkg = self.t / "bin", self.t / "lib/node_modules/@playwright/cli"
        self.core = pkg / "node_modules/playwright-core"
        client = self.core / "lib/tools/cli-client/cli.js"
        client.parent.mkdir(parents=True)
        client.write_text("// the client")
        (client.parent / "help.json").write_text(json.dumps(HELP))
        (self.core / "package.json").write_text(json.dumps({"version": VERSION}))
        (pkg / "playwright-cli.js").write_text("#!/usr/bin/env node\n")
        bin_dir.mkdir()
        (bin_dir / "playwright-cli").symlink_to(pkg / "playwright-cli.js")
        (bin_dir / "node").write_text("#!/bin/sh\n")
        for f in (bin_dir / "node", pkg / "playwright-cli.js"):
            f.chmod(0o755)
        os.environ["PATH"] = str(bin_dir)
        self.cwd = os.getcwd()
        os.chdir(self.proj)
        self.addCleanup(os.chdir, self.cwd)
        self.sock = self.t / "qa.sock"
        self.answers = []  # the daemon's next replies, in order; when none is left: a page, "### Page"
        self.daemon = FakeDaemon(self.sock, lambda msg: self.answers.pop(0) if self.answers else self.page)
        self.addCleanup(self.daemon.close)
        self.page = {"result": {"text": "### Page"}}
        self.session_file()
        self.no_client = mock.patch.object(subprocess, "run", side_effect=AssertionError("the client was started"))

    def session_file(self, workspace=None, version=VERSION, name="qa", base=None):
        """The .session file the daemon of `name` writes where the client looks for it."""
        key = hashlib.sha1(str(workspace or self.core).encode(), usedforsecurity=False).hexdigest()[:16]
        folder = (base or self.t / "cache") / "ms-playwright" / "daemon" / key
        folder.mkdir(parents=True, exist_ok=True)
        cfg = {"name": name, "version": version, "socketPath": str(self.sock), "cli": {"persistent": True}}
        (folder / f"{name}.session").write_text(
            json.dumps(cfg | ({"workspaceDir": str(workspace)} if workspace else {}))
        )
        return folder / f"{name}.session"

    def sent(self):
        """The `params` of each command the daemon got."""
        return [m["params"] for _, m in self.daemon.got]

    def test_commands_of_an_open_browser_go_over_one_connection(self):
        with self.no_client:
            for _ in range(3):
                self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page\n"))
        self.assertEqual(self.daemon.conns, 1)
        self.assertEqual(
            [(n, m["id"], m["method"]) for n, m in self.daemon.got], [(1, 1, "run"), (1, 2, "run"), (1, 3, "run")]
        )
        self.assertEqual(
            self.sent()[0], {"args": {"_": ["snapshot"]}, "cwd": str(self.proj), "raw": False, "json": False}
        )

    def test_the_answer_reads_as_the_clients_output(self):
        """The client prints the text with console.log (a newline after it), exits 1 on isError, and prints an error
        the daemon threw on stderr."""
        self.answers = [
            {"result": {"isError": True, "text": "### Error\nError: locator.click: Timeout"}},
            {"error": "Command is required"},
            {"result": {"text": '"done"'}},
        ]
        with self.no_client:
            failed = session.pw_run(["-s=qa", "click", "e9"], session.pw_env(), 5)
            threw = session.pw_run(["-s=qa", "click", "e9"], session.pw_env(), 5)
            ok = session.pw_run(["-s=qa", "--raw", "eval", "1"], session.pw_env(), 5)
        self.assertEqual(
            (failed.returncode, failed.stdout, failed.stderr), (1, "### Error\nError: locator.click: Timeout\n", "")
        )
        self.assertEqual((threw.returncode, threw.stdout, threw.stderr), (1, "", "Command is required\n"))
        self.assertEqual((ok.returncode, ok.stdout, ok.stderr), (0, '"done"\n', ""))
        self.assertTrue(session.pw(["click", "e9"], 5)[1].startswith("### Page"))  # pw's own reading unchanged

    def test_options_are_read_as_the_client_reads_them(self):
        lines = [
            ["-s=qa", "--raw", "eval", "() => 1", "e3"],
            ["-s=qa", "response-body", "7"],  # help.json marks it raw
            ["-s=qa", "screenshot", "--filename=/tmp/x.png"],
            ["-s=qa", "requests", "--all"],
            ["-s=qa", "highlight", "e2", "--style", "outline: 3px solid red"],
            ["-s=qa", "highlight", "--hide"],
            ["-s=qa", "click", "getByRole('button', { name: '-x' })", "--modifiers=Shift"],
        ]
        with self.no_client:
            for line in lines:
                self.assertEqual(session.pw_run(line, session.pw_env(), 5).returncode, 0, line)
        self.assertEqual(
            [(p["args"], p["raw"]) for p in self.sent()],
            [
                ({"_": ["eval", "() => 1", "e3"]}, True),
                ({"_": ["response-body", "7"]}, True),
                ({"_": ["screenshot"], "filename": "/tmp/x.png"}, False),
                ({"_": ["requests"], "all": True}, False),
                ({"_": ["highlight", "e2"], "style": "outline: 3px solid red"}, False),
                ({"_": ["highlight"], "hide": True}, False),
                ({"_": ["click", "getByRole('button', { name: '-x' })"], "modifiers": "Shift"}, False),
            ],
        )

    def test_the_session_file_is_found_where_the_client_looks(self):
        """Under XDG_CACHE_HOME, else ~/.cache; in the folder of the hash of the workspace (the nearest folder with a
        .playwright, up to 10 up), else of the client's own package."""
        self.session_file().unlink()
        ws = self.proj / "app"
        (ws / ".playwright").mkdir(parents=True)
        (ws / "src").mkdir()
        os.chdir(ws / "src")
        self.session_file(workspace=ws)
        with self.no_client:
            self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page\n"))
        os.chdir(self.proj)
        del os.environ["XDG_CACHE_HOME"]
        session._close_sockets()
        self.session_file(base=Path(os.environ["HOME"]) / ".cache")
        with self.no_client:
            self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page\n"))
        self.assertEqual(self.daemon.conns, 2)

    def test_what_the_socket_cant_carry_goes_through_the_client(self):
        lines = [
            ["-s=qa", "open", "--browser=chrome"],
            ["-s=qa", "close"],
            ["list"],
            ["kill-all"],
            ["install-browser"],
            ["-s=qa", "snapshot", "--bogus"],  # the client says which option is unknown
            ["-s=qa", "no-such-verb"],
            ["-s=qa", "snapshot", "e1", "e2"],  # one argument too many
            ["-s=qa", "--json", "snapshot"],
            ["-s=qa", "-h"],
            ["-s=qa", "snapshot", "--", "--x"],
            ["-s=qa", "requests", "--all=true"],  # minimist throws on a boolean with =
            ["-s=qa", "requests", "--filter"],  # a string option with no value
            ["-s=qa", "screenshot", "--filename=a", "--filename=b"],
            ["-s=qa-login", "snapshot"],  # no daemon of that session
        ]
        for line in lines:
            with mock.patch.object(subprocess, "run", return_value=done(0, out="via client")) as run:
                self.assertEqual(session.pw_run(line, session.pw_env(), 5).stdout, "via client", line)
            self.assertEqual(run.call_count, 1, line)
        self.assertEqual(self.daemon.got, [])
        for switch in ("0", "node"):
            os.environ[session.CLIENT_ENV] = switch
            with mock.patch.object(subprocess, "run", return_value=done(0, out="via client")):
                self.assertEqual(session.pw(["snapshot"], 5), (True, "via client"))
        self.assertEqual(self.daemon.got, [])

    def test_a_daemon_of_another_version_or_none_at_all_goes_through_the_client(self):
        for setup in (
            lambda: self.session_file(version="1.67.0"),
            lambda: self.session_file(version="1.65.0"),
            lambda: self.session_file().unlink(),
            lambda: (self.session_file(), self.daemon.close(), self.sock.unlink()),  # the browser was closed
        ):
            setup()
            with mock.patch.object(subprocess, "run", return_value=done(0, out="via client")) as run:
                self.assertEqual(session.pw(["snapshot"], 5), (True, "via client"))
            self.assertEqual(run.call_count, 1)
        self.assertEqual(self.daemon.got, [])

    def test_a_connection_the_daemon_dropped_is_opened_again(self):
        self.answers = [self.page, None]  # the second command: the daemon hangs up (it went away mid-command)
        with self.no_client:
            self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page\n"))
            r = session.pw_run(["-s=qa", "click", "e1"], session.pw_env(), 5)
            self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page\n"))
        self.assertEqual((r.returncode, r.stderr), (1, "Session closed\n"))  # as the client says it; never resent
        self.assertEqual([m["params"]["args"]["_"][0] for _, m in self.daemon.got], ["snapshot", "click", "snapshot"])
        self.assertEqual(self.daemon.conns, 2)

    def test_a_command_that_outlasts_its_timeout_is_a_timeout(self):
        self.answers = ["hold"]
        with self.no_client:
            with self.assertRaises(subprocess.TimeoutExpired):
                session.pw_run(["-s=qa", "eval", "1"], session.pw_env(), 0.3)
            self.assertEqual(session.pw(["snapshot"], 5), (True, "### Page\n"))  # a new connection, not its answer
        self.assertEqual(self.daemon.conns, 2)

    def test_doctor_says_the_socket_is_used(self):
        client = self.core / "lib/tools/cli-client/cli.js"
        for switch, said in (
            ("1", f"started directly ({client}); an open browser's commands over its socket"),
            ("node", f"started directly ({client})"),
            ("0", "through playwright-cli"),
        ):
            os.environ[session.CLIENT_ENV] = switch
            session._client_found.clear()
            self.assertEqual(session.pw_client_way(), said)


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
        profile = core.DATA_DIR / "profiles" / "main"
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
            ["playwright-cli", "-s=qa", "open", "--browser=msedge", "--profile", str(profile), "--idle-timeout=600000"],
        )  # a run's browser, kept open between pages, shuts itself after 10 idle minutes (the sign-in window never)
        self.assertEqual(run.call_count, 1)  # qa-login isn't open: nothing to close (the test after next)

    TUNED = {
        "PLAYWRIGHT_MCP_WEBMCP": "false",
        "PLAYWRIGHT_MCP_CONSOLE_LEVEL": "error",
        "PLAYWRIGHT_MCP_CODEGEN": "none",
        "NO_UPDATE_NOTIFIER": "1",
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
            mock.patch.dict(os.environ, PLAYWRIGHT_MCP_TIMEOUT_SETTLE="9", PLAYWRIGHT_MCP_CODEGEN="python"),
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
        self.assertTrue(err.startswith("browser profile in use: another qa-sdet browser holds the main profile"), err)
        self.assertIn("Close the other qa-sdet browser", err)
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

    def test_the_sign_in_check_reads_every_build_source_in_its_own_eval(self):
        """As page-start's: one eval, not one more a source (each waits the session's settle)."""
        sources = [{"type": "selector", "value": "footer .version"}, {"type": "url", "value": "/version.txt"}]
        self.config(**{**self.CFG, "buildSource": sources})
        state = {"host": "qa.example.com", "hasPassword": False, "builds": [{"text": "1.43.0"}, {"text": "mod-1.0"}]}
        seq = [done(0, out="opened"), done(0, out=json.dumps(state)), done(0)]
        with mock.patch.object(subprocess, "run", side_effect=seq) as mrun:
            code, out, err = cli("session-check", "--build")
        self.assertEqual((code, out, err), (0, "ok  build=1.43.0+mod-1.0\n", ""))
        js = mrun.call_args_list[1][0][0][-1]
        self.assertEqual(mrun.call_args_list[1][0][0][:4], ["playwright-cli", "-s=qa", "--raw", "eval"])
        for part in ("footer .version", "/version.txt", 'location.host === "qa.example.com"', "hasPassword"):
            self.assertIn(part, js)
        failed = {**state, "builds": [{"text": "1.43.0"}, {"error": "TypeError: Failed to fetch"}]}
        with mock.patch.object(subprocess, "run", side_effect=[done(0), done(0, out=json.dumps(failed)), done(0)]):
            self.assertEqual(cli("session-check", "--build")[1], "ok  build=unknown\n")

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

    def test_expired_sso_host_or_password_form_returns_1_without_stamp(self):
        self.config(**self.CFG)
        for payload in (
            '{"host":"login.microsoftonline.com","hasPassword":false}',
            '{"host":"LOGIN.MICROSOFTONLINE.COM:443","hasPassword":false}',
            '{"host":"qa.example.com","hasPassword":true}',
        ):
            session.signed_in_stamp().unlink(missing_ok=True)
            seq = [done(0), done(0, out=payload), done(0)]
            with mock.patch.object(subprocess, "run", side_effect=seq) as mrun:
                code, out, err = cli("session-check", "--record")
            self.assertEqual(code, 1, payload)
            self.assertIn("session expired", err)
            self.assertFalse(session.signed_in_stamp().exists())
            self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])

    def test_a_page_on_a_host_outside_allowedHosts_is_no_sign_in(self):
        """An expired session that lands on a sign-in page of a host other than ssoHost, with no password field (an
        account picker), was `ok` and recorded as the sign-in: the page is not the app (crawl's _land skips it)."""
        self.config(**self.CFG)
        for payload in (
            '{"host":"idp.corp.example","hasPassword":false,"status":200}',
            '{"host":"qa.example.com.evil.example","hasPassword":false,"status":200}',
        ):
            session.signed_in_stamp().unlink(missing_ok=True)
            seq = [done(0), done(0, out=payload), done(0)]
            with mock.patch.object(subprocess, "run", side_effect=seq) as mrun:
                code, out, err = cli("session-check", "--record")
            self.assertEqual(code, 1, payload)
            self.assertIn("outside allowedHosts", err)
            self.assertFalse(session.signed_in_stamp().exists())
            self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])

    def test_an_ssoHost_written_with_its_default_port_still_names_the_sign_in_page(self):
        """doctor accepts ssoHost with a port; location.host leaves out 443 and 80, so the sign-in page read as signed in."""
        for sso, host in (
            ("login.example.com:443", "login.example.com"),
            ("login.example.com:8443", "login.example.com:8443"),
            ("login.example.com.:8443", "login.example.com:8443"),  # its trailing dot, as without a port
            ("login.example.com:8443", "login.example.com.:8443"),
            ("login.example.com:", "login.example.com"),
        ):
            self.config(**{**self.CFG, "ssoHost": sso})
            seq = [done(0), done(0, out=json.dumps({"host": host, "hasPassword": False})), done(0)]
            with mock.patch.object(subprocess, "run", side_effect=seq):
                code, _, err = cli("session-check")
            self.assertEqual((code, "session expired" in err), (1, True), sso)
        # another port of that host is not it (the host is allowed here: a page outside allowedHosts is no sign-in either)
        self.config(
            **{**self.CFG, "ssoHost": "login.example.com:8443", "allowedHosts": ["qa.example.com", "login.example.com"]}
        )
        seq = [done(0), done(0, out='{"host":"login.example.com:9443","hasPassword":false}'), done(0)]
        with mock.patch.object(subprocess, "run", side_effect=seq):
            self.assertEqual(cli("session-check")[0], 0)

    def test_a_build_eval_that_fails_prints_build_unknown_as_page_start_does(self):
        """qa-run picks `--all` for a known build not run before: `build=None` was such a build."""
        self.config(**self.CFG)
        seq = [
            done(0),
            done(0, out='{"host":"qa.example.com","hasPassword":false}'),
            done(1, err="boom"),
            done(0),
        ]
        with mock.patch.object(subprocess, "run", side_effect=seq):
            code, out, _ = cli("session-check", "--build")
        self.assertEqual((code, out.strip()), (0, "ok  build=unknown"))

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
        self.assertEqual(cmd[4].replace(json.dumps(data), "__DATA__"), probe.PAGE_RC)  # the code itself is fixed
        failed = {**both, "builds": [{"text": "1.43.0"}, {"error": "TypeError: Failed to fetch"}]}
        self.home.mkdir(parents=True)  # a project with a home: the notice goes in its plugin log
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps(failed))])
        self.assertEqual((code, out["build"], len(mrun.call_args_list)), (0, "unknown", 2))
        notice = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()][-1]
        self.assertEqual((notice["kind"], notice["source"]), ("build_unreadable", "url"))
        self.assertIn("Failed to fetch", notice["detail"])

    def test_a_page_sign_in_blocks_reports_no_build(self):
        """The build sources run only on the target's own host with no password field: a sign-in page (or a host
        outside allowedHosts) never gets them, and a build that came back anyway is not reported."""
        self.config(**self.CFG)
        sso = {"host": "login.microsoftonline.com", "hasPassword": False, "builds": None}
        code, out, mrun = self.start([done(0, out="opened"), done(0, out=json.dumps(sso)), done(0)])
        self.assertEqual((code, out["block_scope"], "build" in out), (1, "session", False))
        self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])  # no build eval
        form = {"host": "qa.example.com", "hasPassword": True, "builds": [{"text": "1.43.0"}]}
        code, out, _ = self.start([done(0, out="opened"), done(0, out=json.dumps(form)), done(0)])
        self.assertEqual((code, out["block_scope"], "build" in out), (1, "session", False))

    def test_an_open_page_records_its_build_in_the_run_file(self):
        """Found by the perf review: the explorer's step 3 was a turn of its own to copy page-start's build into its
        run file. page-start records it there, for the page the live run marker names, as it records a blocker."""
        from qa_sdet import ops

        self.config(**self.CFG)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        url = "https://qa.example.com/app/form"
        d = self.rundir("2026-11-30-PROJ-1")
        for mode in ("ticket", "locators"):
            (d / ".data/brief-form.md").write_text(
                f"# Explorer brief\nroute: /form\ntarget: {url}\nslug: form\nrun_id: {mode}-form-1\nmode: {mode}\n"
            )
            ops.marker_start(self.proj, run_dir=d, slug="form")
            state = {"host": "qa.example.com", "hasPassword": False, "status": 200, "builds": [{"text": "1.43.0"}]}
            code, out, _ = self.start([done(0, out="opened"), done(0, out=json.dumps(state))], url=url)
            self.assertEqual((code, out["build"]), (0, "1.43.0"))
            if mode == "locators":  # an older version's locators brief: no run file of an explorer's to record in
                self.assertNotIn("recorded", out)
                self.assertFalse((d / ".data/run-form.json").exists())
                continue
            self.assertEqual(out["recorded"], "run-form.json")
            run = json.loads((d / ".data/run-form.json").read_text())
            self.assertEqual((run["run_id"], run["build"], run["status"]), ("ticket-form-1", "1.43.0", "INCOMPLETE"))
            (d / ".data/run-form.json").unlink()

    def test_sign_in_page_is_a_session_blocker_and_closes(self):
        self.config(**self.CFG)
        code, out, mrun = self.start(
            [done(0), done(0, out='{"host":"login.microsoftonline.com","hasPassword":false}'), done(0)]
        )
        self.assertEqual((code, out["status"], out["block_scope"], out["browser"]), (1, "blocked", "session", "chrome"))
        self.assertIn("/qa-sdet:qa-login", out["reason"])
        self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])

    def test_a_page_that_lands_outside_allowedHosts_is_a_session_blocker_and_closes(self):
        """The redirect of an expired session to a sign-in host that is not ssoHost, or of the page to another host:
        the explorer would test (and click in) a page that is not the app. A host on allowedHosts, or under one, is fine."""
        self.config(**self.CFG)
        code, out, mrun = self.start(
            [done(0), done(0, out='{"host":"idp.corp.example","hasPassword":false,"status":200}'), done(0)]
        )
        self.assertEqual((code, out["status"], out["block_scope"]), (1, "blocked", "session"), out)
        self.assertIn("idp.corp.example", out["reason"])
        self.assertIn("allowedHosts", out["reason"])
        self.assertEqual(mrun.call_args_list[-1][0][0], ["playwright-cli", "-s=qa", "close"])
        for host in ("qa.example.com", "QA.example.com:443", "api.qa.example.com"):
            code, out, _ = self.start(
                [
                    done(0),
                    done(0, out=json.dumps({"host": host, "hasPassword": False, "status": 200})),
                    done(0, out="1.43.0\n"),
                ]
            )
            self.assertEqual((code, out["status"]), (0, "ok"), host)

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
        (d / ".data/brief-form.md").write_text(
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
            "states": [["tab", "Details"], ["tab", "History"], ["menuitem", "Delete all"]],
            "frames": 0,
        }
        for mode in ("explore", "ticket"):
            (d / ".data/brief-form.md").write_text(
                f"# Explorer brief\nroute: /form\ntarget: {url}\nslug: form\nrun_id: {mode}-form-1\nmode: {mode}\n"
            )
            ops.marker_start(self.proj, run_dir=d, slug="form")
            rf = d / ".data/run-form.json"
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
        brief = lambda slug, target, mode="ticket": (d / f".data/brief-{slug}.md").write_text(
            f"# Explorer brief\nroute: /form\ntarget: {target}\nslug: {slug}\nrun_id: ticket-{slug}-1\nmode: {mode}\n"
        )
        rf = d / ".data/run-form.json"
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


class WarmStart(Base):
    """page-start reuses the `qa` browser an earlier page-start left open: a fresh tab at the url (its own requests,
    console and session storage), the routes and offline mode undone, the other tabs closed. Anything unexpected, a
    recording or video still running, or a browser opened another way (the crawl's settle, headed): a cold start."""

    URL = "https://qa.example.com/app/form"
    SIGNED_IN = [done(0, out='{"host":"qa.example.com","hasPassword":false}'), done(0, out="1.43.0\n"), NO_HITS]
    IDLE = [
        done(0, out="### Result\nNo videos were recorded.\n"),
        done(1, out="### Error\nNo recording in progress, use recording-start to start one.\n"),
        done(0, out="### Result\nRemoved all 1 route(s)\n"),
        done(0, out="### Result\nNetwork is now online\n"),
        done(
            0,
            out=f"### Result\n- 0: [Old](https://qa.example.com/app/old)\n- 1: [Pop](about:blank)\n- 2: (current) [Form]({URL})\n",
        ),
        done(0, out=f"### Result\n- 0: [Old](https://qa.example.com/app/old)\n- 1: (current) [Form]({URL})\n"),
        done(0, out=f"### Result\n- 0: (current) [Form]({URL})\n"),
    ]

    def setUp(self):
        super().setUp()
        self.config(**SESSION_CFG)
        session.ensure_profile_dir()

    def start(self, seq, stamp=None, is_open=True):
        if stamp is not None:
            session.open_stamp().write_text(json.dumps(stamp))
        with (
            mock.patch.object(subprocess, "run", side_effect=seq) as mrun,
            mock.patch.object(session, "_session_open", side_effect=lambda name: is_open and name == "qa"),
        ):
            code, out, err = cli("page-start", self.URL)
        return code, json.loads(out), [c.args[0][2:] for c in mrun.call_args_list]

    def explorers(self):
        return {"browser": "chrome", "settle": None, "headed": False}

    def test_a_browser_left_open_is_reused_in_a_fresh_tab(self):
        code, out, calls = self.start([*self.IDLE, *self.SIGNED_IN], self.explorers())
        self.assertEqual((code, out["status"], out["build"]), (0, "ok", "1.43.0"), out)
        self.assertEqual(
            calls[:7],
            [["video-stop"], ["recording-stop"], ["unroute"], ["network-state-set", "online"], ["tab-new", self.URL],
             ["tab-close", "1"], ["tab-close", "0"]],
        )  # fmt: skip
        self.assertNotIn("open", [c[0] for c in calls])

    def test_a_cold_open_records_how_the_browser_was_opened(self):
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        code, out, calls = self.start([opened, *self.SIGNED_IN], is_open=False)
        self.assertEqual((code, calls[0][0]), (0, "open"), calls)
        self.assertEqual(json.loads(session.open_stamp().read_text()), self.explorers())

    def test_anything_unexpected_is_a_cold_start(self):
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        filming = done(0, out="### Result\n- [Video](.playwright-cli/video-1.webm)\n")
        recording = done(0, out="### Result\nRecording stopped. No actions were recorded.\n")
        for why, warm in (
            ("a video still running", [filming]),
            ("a recording still running", [self.IDLE[0], recording]),
            ("the tab would not open", [*self.IDLE[:4], done(1, out="### Error\nnet::ERR_FAILED")]),
            ("a tab would not close", [*self.IDLE[:5], done(1, err="boom")]),
        ):
            with self.subTest(why):
                code, out, calls = self.start([*warm, done(0), opened, *self.SIGNED_IN], self.explorers())
                self.assertEqual((code, out["status"]), (0, "ok"), out)
                self.assertEqual(
                    calls[len(warm) : len(warm) + 2],
                    [
                        ["close"],
                        [
                            "open",
                            "--browser=chrome",
                            "--profile",
                            str(session.profile_dir()),
                            "--idle-timeout=600000",
                            self.URL,
                        ],
                    ],
                )

    def test_a_browser_that_could_not_be_reused_is_logged_with_the_step_and_a_cold_open_is_not(self):
        self.home.mkdir()
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        self.start([opened, *self.SIGNED_IN], is_open=False)  # the first page: nothing to reuse
        self.start([done(0), opened, *self.SIGNED_IN], {**self.explorers(), "headed": True})  # the user's window
        self.assertEqual(notices(self.home), [])
        filming = done(0, out="### Result\n- [Video](.playwright-cli/video-1.webm)\n")
        recording = done(0, out="### Result\nRecording stopped. No actions were recorded.\n")
        for warm in (
            [filming],
            [self.IDLE[0], recording],
            [*self.IDLE[:2], done(1, out="### Error\nboom")],
            [*self.IDLE[:4], done(1, out="### Error\nnet::ERR_FAILED")],
            [*self.IDLE[:5], done(1, err="boom")],
        ):
            self.start([*warm, done(0), opened, *self.SIGNED_IN], self.explorers())
        with (
            mock.patch.object(session, "pw_run", side_effect=subprocess.TimeoutExpired("x", 15)),
            mock.patch.object(session, "_session_open", return_value=True),
        ):
            self.assertFalse(session.warm_start({"browser": "chrome"}, self.URL, {}))
        self.assertEqual(
            [(n["kind"], n["step"]) for n in notices(self.home)],
            [
                ("warm_start_fallback", "video-stop"),
                ("warm_start_fallback", "recording-stop"),
                ("warm_start_fallback", "unroute"),
                ("warm_start_fallback", "tab-new"),
                ("warm_start_fallback", "tab-close"),
                ("warm_start_fallback", "TimeoutExpired"),
            ],
        )

    def test_a_browser_opened_another_way_or_gone_is_not_reused(self):
        opened = done(0, out="### Browser `qa` opened with pid 7.")
        for stamp, is_open in (
            ({**self.explorers(), "settle": 0}, True),  # the crawl's: it waits for nothing after a click
            ({**self.explorers(), "headed": True}, True),
            ({**self.explorers(), "browser": "msedge"}, True),
            (self.explorers(), False),  # closed (finish, the idle timeout): no session socket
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


if __name__ == "__main__":
    unittest.main()
