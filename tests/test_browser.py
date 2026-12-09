"""The agent-free commands against the fixture app in a real browser: what the other tests' fake playwright-cli can't
show, because it never runs the page's JavaScript. Opt-in (`make test-browser`): it needs playwright-cli and a system
Chrome or Edge, and it must not run beside a real QA run (a machine has one `qa` browser session)."""

import glob
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from support import ROOT, Base, cli, load_hook

from qa_sdet import core, doctor, probe, run_folder, session, signals
from qa_sdet import steps as run_steps

serve = load_hook("fixture_serve", ROOT / "tests/fixture/serve.py")
# a system browser: Playwright's own builds live under the real HOME, which the sandbox replaces
BROWSER = next((b for b, (ok, _) in doctor.installed_browsers(("chrome", "msedge")).items() if ok), None)
FRAME = session.FRAME
# Playwright's own downloads (ffmpeg, which a video needs) live under the real HOME: read before the sandbox replaces it
PW_CACHE = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.expanduser("~/.cache/ms-playwright")


@unittest.skipUnless(
    os.environ.get("QA_SDET_BROWSER") == "1" and shutil.which("playwright-cli") and BROWSER,
    "real-browser tests: run `make test-browser` (needs playwright-cli and Chrome or Edge)",
)
class BrowserBase(Base):
    """The sandbox plus the fixture app on a free port and a config that points at it."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = serve.server()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        super().setUp()
        self.config(
            app="fixture",
            browser=BROWSER,
            qaBaseUrl=self.base,
            allowedHosts=["127.0.0.1"],
            ssoHost="login.example.com",
            buildSource={"type": "selector", "value": "#build"},
        )
        self.run_dir = self.rundir("2026-11-25-browser")
        # the real thing: playwright-cli's client started directly with node, as a run does;
        # `QA_SDET_PW_CLIENT=0 make test-browser` runs the suite through the playwright-cli wrapper instead
        self.forced = self.saved[2].get(session.CLIENT_ENV)
        os.environ.pop(session.CLIENT_ENV)
        if self.forced:
            os.environ[session.CLIENT_ENV] = self.forced
        self.cwd = os.getcwd()
        os.chdir(self.proj)  # playwright-cli writes .playwright-cli/ into the folder it runs in

    def tearDown(self):
        session.close_qa(session.pw_env())  # before the sandbox goes: the browser's profile lives in it
        os.chdir(self.cwd)
        super().tearDown()

    def open(self, path):
        cfg, hosts = session.qa_config("test")
        started = session.start_at(cfg, hosts, self.base + path)
        self.assertEqual(started["status"], "ok", started)
        return started

    def pw(self, *args):
        """The output of one playwright-cli command on the `qa` session; a failed command fails the test."""
        ok, out = session.pw(list(args), 60)
        self.assertTrue(ok, out)
        return out

    def js(self, script, target=None):
        return session.unwrap_raw(self.pw("--raw", "eval", script, *([target] if target else [])))

    def type_in(self, locator, text):
        """Text typed into an empty field as a person types it (the tips file's "Type key by key"): a click on it,
        then each key."""
        self.pw("click", locator)
        self.pw("type", text)


# a last check that cannot match: the case fails, so its capture images stay (a passing case keeps none, 2026-12-09)
FAILS = {"check": 'locator("body")', "read": "visible", "expect": "false", "timeout": 0.2}


class PlaywrightCli(BrowserBase):
    """What qa-sdet relies on playwright-cli to do. One of these failing after an upgrade names the code to revisit."""

    def test_page_start_reads_the_build_in_the_sandboxed_profile(self):
        self.assertEqual(self.open("/index.html")["build"], "1.0.0")
        self.assertIn(str(self.t), self.pw("list"))  # the profile is the sandbox's, never the real one

    def test_commands_start_the_client_directly_and_answer_as_playwright_cli_does(self):
        if self.forced:
            self.skipTest(f"{session.CLIENT_ENV}={self.forced}")
        self.assertTrue(session.pw_client_way().startswith("started directly"), session.pw_client_way())
        self.open("/form.html")
        direct = session.pw_run(["-s=qa", "--raw", "eval", "document.title"], session.pw_env(), 30)
        wrapped = subprocess.run(
            ["playwright-cli", "-s=qa", "--raw", "eval", "document.title"],
            env=session.pw_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual((direct.returncode, direct.stdout), (wrapped.returncode, wrapped.stdout))
        gone = ["-s=qa-none", "snapshot"]
        direct = session.pw_run(gone, session.pw_env(), 30)
        wrapped = subprocess.run(["playwright-cli", *gone], env=session.pw_env(), capture_output=True, text=True)
        self.assertEqual((direct.returncode, direct.stderr), (wrapped.returncode, wrapped.stderr))

    def test_the_direct_client_answers_as_playwright_cli_does(self):
        """pw_run starts playwright-cli's own client with node (0.37: no socket client of its own): one process per
        command, printing what playwright-cli itself prints, errors and exit codes too."""
        if self.forced:
            self.skipTest(f"{session.CLIENT_ENV}={self.forced}")
        self.assertTrue(session.pw_client_way().startswith("started directly"), session.pw_client_way())
        self.open("/gql.html")
        n = next(x for x in self.pw("requests", "--all").splitlines() if "/graphql" in x).split(".")[0].strip()
        lines = [
            ["--raw", "eval", "document.title"],
            ["requests", "--all"],
            ["--raw", "response-body", n],
            ["response-body", n],
            ["--raw", "response-body", "9999"],  # not found
            ["--raw", "eval", "el => el.id", "#no-such-element"],  # an error the daemon reports
            ["find", "Notes"],
            ["requests", "--bogus"],  # the client's own error: through the client
        ]
        real_run = subprocess.run
        for line in lines:
            with mock.patch.object(subprocess, "run", side_effect=real_run) as spawned:
                direct = session.pw_run(["-s=qa", *line], session.pw_env(), 30)
            wrapped = real_run(["playwright-cli", "-s=qa", *line], env=session.pw_env(), capture_output=True, text=True)
            self.assertEqual(
                (direct.returncode, direct.stdout, direct.stderr),
                (wrapped.returncode, wrapped.stdout, wrapped.stderr),
                line,
            )
            self.assertEqual(spawned.call_count, 1, line)

    def test_a_shell_version_and_a_module_version_make_one_build(self):
        sources = [{"type": "selector", "value": "#build"}, {"type": "url", "value": "/modules/version.txt"}]
        self.config(**{**json.loads(core.CONFIG.read_text()), "buildSource": sources})
        one_eval = mock.patch.object(session, "_read_build", side_effect=AssertionError("read source by source"))
        with one_eval:  # page-start reads both in its sign-in check's call
            self.assertEqual(self.open("/console/schedules")["build"], "1.0.0+schedules-1.0")
        # the url read through the context's own request: the page's request log doesn't list it (the explorer's
        # requests and body-check read that log) and the call's settle doesn't wait a second time for it
        self.assertNotIn("version.txt", self.pw("requests", "--all"))
        code, out, err = cli("page-start", self.base + "/console/schedules")
        self.assertEqual((code, json.loads(out)["build"]), (0, "1.0.0+schedules-1.0"), err)
        self.assertNotIn("version.txt", self.pw("requests", "--all"))

    def test_a_response_body_is_printed_alone(self):  # the explorer pipes it into `qa-mem body-check`
        self.open("/gql.html")
        calls = [x for x in self.pw("requests", "--all").splitlines() if "/graphql" in x]
        self.assertEqual(len(calls), 4, calls)
        bodies = [json.loads(self.pw("response-body", x.split(".")[0].strip())) for x in calls]
        self.assertIn({"errors": [{"message": "Not allowed to read zones"}], "data": None}, bodies)
        sent = json.loads(self.pw("--raw", "request-body", calls[0].split(".")[0].strip()))
        self.assertIn("operationName", sent)
        ok, out = session.pw(["--raw", "response-body", "9999"], 60)  # a request the browser doesn't hold
        self.assertEqual((ok, "not found" in out), (False, True), out)

    def test_a_binary_response_body_is_saved_to_a_file(self):
        self.open("/gql.html")
        n = next(x for x in self.pw("requests", "--all").splitlines() if "pixel.png" in x).split(".")[0].strip()
        out = self.pw("--raw", "response-body", n).strip()
        self.assertRegex(out, r"\.playwright-cli/response-.*\.png$")
        self.assertTrue((self.proj / out).resolve().is_file())

    def test_only_a_visible_frame_matches_the_visible_selector(self):
        self.open("/console/schedules")  # four iframes: two hidden modules, the shown one, a 0x0 session frame
        self.assertEqual(self.js("document.querySelectorAll('iframe').length"), "4")
        self.assertEqual(self.js("el => el.ownerDocument.title", FRAME.format(0)), "Schedules")
        ok, out = session.pw(["--raw", "eval", "el => 1", FRAME.format(1)], 60)
        self.assertEqual((ok, "does not match any elements" in out), (False, True), out)

    def test_an_eval_on_a_frame_reads_the_frames_document(self):  # the tips file's `el => (<script>)` wrap
        self.open("/console/schedules")
        self.assertEqual(self.js("el => document.title + ' ' + location.pathname", FRAME.format(0)),
                         "Schedules /modules/schedules.html")  # fmt: skip
        self.pw("snapshot")
        saved = sorted((self.proj / ".playwright-cli").glob("page-*.yml"), key=lambda f: f.stat().st_mtime)[-1]
        inside = re.search(r"\[ref=(f\d+e\d+)\]", saved.read_text())  # any element of the frame: the script runs in it
        self.assertTrue(inside, saved.read_text()[:1500])
        self.assertEqual(self.js("el => document.title", inside.group(1)), "Schedules")
        frame = re.search(
            r"- iframe[^\n]*\[ref=(e\d+)\]", saved.read_text()
        )  # the iframe itself is the shell's element
        self.assertTrue(frame, saved.read_text()[:1500])
        self.assertEqual(self.js("el => document.title", frame.group(1)), "Console")

    def test_an_eval_reaches_a_frame_by_its_card_prefix_without_a_find(self):  # the tips file's frame recipe
        """The card's FRAME prefix with `locator(':root')` is a target in the frame: no `find` turn for a ref first."""
        self.open("/console/preferences")
        target = "locator('#prefs').contentFrame().locator(':root')"
        self.assertEqual(self.js("el => document.title + ' ' + location.pathname", target),
                         "Preferences /modules/preferences.html")  # fmt: skip

    def test_a_hash_route_is_a_navigation(self):
        self.open("/spa.html#/list")
        self.assertEqual(self.js("document.getElementById('h').textContent"), "Devices")
        self.pw("goto", self.base + "/spa.html#/items/42")
        self.assertEqual(self.js("document.getElementById('h').textContent"), "Device 42")

    def test_the_settings_page_start_opens_with_hold_for_the_explorers_own_calls(self):
        """session.PW_TUNING is read by the session's daemon when it opens: a later call made without it (the
        explorer's own Bash call) prints no Playwright code, its console log file keeps errors only, and `console error
        --all` still lists the errors. The explorer's session waits the default 500 ms after a click: a filter that
        fetches 300 ms after it (debounced) is read with its new list (at 200 ms it was read with the old one)."""
        self.open("/search.html")
        bare = {k: v for k, v in session.pw_env().items() if k not in session.PW_TUNING and k != "NODE_COMPILE_CACHE"}
        own = lambda *a: (
            subprocess.run(  # the explorer's shape: playwright-cli -s=qa <cmd>
                ["playwright-cli", "-s=qa", *a], env=bare, capture_output=True, text=True, timeout=60
            ).stdout
        )
        self.assertEqual(self.js("document.getElementById('count').textContent"), "5 devices")
        self.pw("snapshot")
        saved = sorted((self.proj / ".playwright-cli").glob("page-*.yml"), key=lambda f: f.stat().st_mtime)[-1]
        box = re.search(r'checkbox "Cameras only"[^\n]*\[ref=(e\d+)\]', saved.read_text()).group(1)
        out = own("click", box)
        self.assertNotIn("Ran Playwright code", out)
        self.assertIn("### Page", out)
        shot = re.search(r"\((\.playwright-cli/page-[^)]+\.yml)\)", out).group(1)
        self.assertRegex(
            (self.proj / shot).read_text(), r"status \[ref=e\d+\]: 2 devices"
        )  # the click's own snapshot: the new list
        own("eval", "() => { console.warn('WARN-x'); console.error('ERR-x'); return 1 }")
        logs = "".join(f.read_text() for f in (self.proj / ".playwright-cli").glob("console-*.log"))
        self.assertIn("ERR-x", logs)
        self.assertNotIn("WARN-x", logs)
        self.assertIn("ERR-x", self.pw("console", "error", "--all"))

    def test_a_page_start_reuses_a_browser_an_explorer_left_open(self):
        """An explorer leaves the `qa` browser open (changed 2026-12-01: the next page-start's open stopped it); the
        next page-start opens its page in its first tab (keeping that tab's session storage) and closes the others."""
        self.open("/index.html")
        self.pw("tab-new", self.base + "/form.html")  # a popup the explorer left
        self.assertEqual(self.open("/spa.html#/list")["status"], "ok")
        self.assertEqual(self.js("document.title"), "Devices")
        listed = self.pw("list")
        self.assertEqual(len(re.findall(r"^- qa:", listed, re.M)), 1, listed)  # one `qa` session
        self.assertEqual(len(re.findall(r"^- \d+:", self.pw("tab-list"), re.M)), 1)  # one tab, the new page's

    def test_the_next_page_starts_clean_in_the_warm_browser(self):
        """Page 2 reuses page 1's browser (no new open), yet starts with its own request list and console, and the
        fault injection page 1 set (a route, offline mode; both browser-wide) is gone."""
        self.open("/gql.html")
        self.js("(() => { console.error('PAGE-ONE'); return 1 })()")
        self.pw("route", "**/api/**", "--status=500")
        self.pw("network-state-set", "offline")
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.assertEqual(self.open("/notes.html")["status"], "ok")
        cold.assert_not_called()
        self.assertNotIn("/graphql", self.pw("requests", "--all"))
        self.assertIn("/api/notes", self.pw("requests", "--all"))
        self.assertNotIn("PAGE-ONE", self.pw("console", "error", "--all"))
        self.assertIn("No active routes", self.pw("route-list"))
        self.assertEqual(self.js("fetch('/api/notes').then(r => r.status)"), "200")  # online, and no route

    def test_a_dialog_the_explorer_left_open_is_dismissed_and_the_browser_reused(self):  # issue #66 item 2
        """playwright-cli refuses run-code, console and requests while an alert is open: the warm start dismisses it
        after tab-select instead of falling back to a cold start."""
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        self.open("/index.html")
        self.js("document.body.insertAdjacentHTML('beforeend', '<button id=ask onclick=\"alert(1)\">Ask</button>')")
        self.assertIn("### Modal state", self.pw("click", "#ask"))  # left open, as an explorer may
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.assertEqual(self.open("/form.html")["status"], "ok")
        log = self.home / "plugin-log.jsonl"
        self.assertNotIn('"warm_start_fallback"', log.read_text() if log.exists() else "")
        cold.assert_not_called()
        self.assertEqual(self.js("location.pathname"), "/form.html")

    def test_session_check_keep_open_hands_its_browser_to_the_first_page_start(self):
        self.assertEqual(cli("session-check", "--keep-open")[0], 0)
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.assertEqual(self.open("/form.html")["status"], "ok")
        cold.assert_not_called()

    def test_a_recording_left_running_is_stopped_and_the_browser_reused(self):  # 0.42: a cold start lost the session
        self.open("/index.html")
        self.js("sessionStorage.setItem('kept', 'yes')")
        self.pw("recording-start")
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.assertEqual(self.open("/index.html?again=1")["status"], "ok")
        cold.assert_not_called()
        self.assertEqual(self.js("location.search"), "?again=1")
        self.assertEqual(self.js("sessionStorage.getItem('kept')"), "yes")  # tab 0's session storage stayed

    def test_a_browser_opened_with_no_settle_is_not_reused(self):
        """session-check opens with no wait after an action (settle 0): the explorer's clicks need the default 500 ms."""
        cfg, hosts = session.qa_config("test")
        self.assertEqual(session.start_at(cfg, hosts, self.base + "/index.html", settle=0)["status"], "ok")
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.open("/form.html")
        self.assertEqual(cold.call_args.kwargs, {"settle": None})


class SessionPersistence(BrowserBase):
    """Sign in once, test all day: qa-login's hand-off keeps the session cookie, the app's session storage and the
    sign-in window's User-Agent in the warm headless browser; runs reuse it without a new browser; a silent sign-in
    redirect, a hidden or change-password field and an outage are no expiry; a browser that went away opens again."""

    UA = "QA-Sdet-Test-UA/1.0"

    def setUp(self):
        super().setUp()
        self.config(app="fixture", browser=BROWSER, qaBaseUrl=self.base + "/auth/home", allowedHosts=["127.0.0.1"],
                    ssoHost="login.example.com", buildSource={"type": "selector", "value": "#build"})  # fmt: skip
        self.home.mkdir(exist_ok=True)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)

    def tearDown(self):
        session._close("qa-login", session.pw_env())
        super().tearDown()

    def sign_in(self):
        """The user's sign-in in the qa-login window (headless here, with its own User-Agent), then login-finish."""
        cfg = core.config()
        profile = session.ensure_profile_dir(cfg)
        env = {**session.pw_env(), "PLAYWRIGHT_MCP_USER_AGENT": self.UA}
        opened = session.pw_run(
            session.browser_cmd("qa-login", False, self.base + "/auth/do-login", BROWSER, profile), env
        )
        self.assertEqual(opened.returncode, 0, opened.stderr)
        code, out, err = cli("login-finish")
        self.assertEqual((code, out), (0, "ok\n"), err)

    def state(self):
        return json.loads(self.js("document.getElementById('state').textContent"))

    def start(self, path):
        cfg, hosts = session.qa_config("test")
        return session.start_at(cfg, hosts, self.base + path)

    def test_the_hand_off_keeps_the_session_and_runs_reuse_the_warm_browser(self):
        self.sign_in()
        self.assertFalse(session.session_open("qa-login"))
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as opens:
            for _ in range(3):  # three runs: pre-flight, a page, another page
                self.assertEqual(cli("session-check", "--keep-open")[0], 0)
                self.assertEqual(self.start("/auth/session-only")["status"], "ok")
                self.assertEqual(self.state()["sid"], True)  # the session-only cookie survived the hand-off
                self.assertEqual(self.state()["token"], "tok-1")  # and tab 0's session storage
                self.js("console.error('left-by-the-page-before')")
                started = self.start("/auth/page2")
                self.assertEqual(started["status"], "ok", started)
                self.assertNotIn("left-by-the-page-before", self.pw("console"))  # no leak into the next page
        self.assertEqual(opens.call_count, 0)  # no cold start after the hand-off
        self.assertEqual(self.state()["ua"], self.UA)  # the window's User-Agent, not HeadlessChrome's
        handoff = session._handoff_dir()
        self.assertEqual(list(handoff.glob(".handoff-*")), [])
        log = (self.home / "plugin-log.jsonl").read_text()
        self.assertNotIn("tok-1", log)
        self.assertNotIn("qa_sid", log)
        self.assertIn('"session_handoff"', log)

    def test_redirects_hidden_fields_and_outages_are_no_expiry_and_a_crash_recovers(self):
        self.sign_in()
        self.js("document.cookie = 'qa_sid=; Max-Age=0; path=/'")  # the session cookie ran out: SSO signs in again
        started = self.start("/auth/deep")
        self.assertEqual(started["status"], "ok", started)
        self.assertTrue(self.pw("--raw", "eval", "location.pathname").strip().strip('"').endswith("/auth/deep"))
        self.assertIn('"silent_sso_redirect"', (self.home / "plugin-log.jsonl").read_text())
        for path in ("/auth/home", "/auth/settings-pw"):  # a hidden password field, a change-password form
            self.assertEqual(self.start(path)["status"], "ok", path)
        down = self.start("/auth/outage")
        self.assertEqual((down["status"], down["block_scope"]), ("blocked", "page"), down)
        self.assertNotIn("expired", down["reason"])
        self.assertTrue(session.session_open("qa"))  # the outage kept the session
        self.assertEqual(self.start("/auth/home")["status"], "ok")
        import signal

        for pid in session._profile_pids(session.profile_dir()):  # the browser dies under the next run
            os.kill(pid, signal.SIGKILL)
        recovered = self.start("/auth/home")
        self.assertEqual(recovered["status"], "ok", recovered)  # opened again, on the persistent cookie
        self.assertEqual(self.state()["ua"], self.UA)  # with the saved User-Agent
        login = self.start("/auth/login")
        self.assertEqual((login["status"], login["block_scope"]), ("blocked", "session"), login)  # a real sign-in page

    def test_a_slow_round_trip_off_the_apps_host_lands_back_and_a_look_alike_is_no_sign_in(self):  # review
        self.sign_in()
        self.js("document.cookie = 'qa_sid=; Max-Age=0; path=/'")
        started = self.start("/auth/deep-slow")  # 6 s on another host with no sign-in form: no expiry
        self.assertEqual(started["status"], "ok", started)
        self.assertEqual(self.js("location.href"), self.base + "/auth/deep-slow")  # landed back, not mid-way
        log = self.home / "plugin-log.jsonl"
        said = log.read_text().count('"silent_sso_redirect"')
        self.assertEqual(self.start("/auth/accessories")["status"], "ok")
        self.assertEqual(log.read_text().count('"silent_sso_redirect"'), said)  # "sso" inside a word is no sign-in
        odd = self.start("/auth/login-odd")  # autocomplete new-password and a hidden confirm field: still a sign-in
        self.assertEqual((odd["status"], odd["block_scope"]), ("blocked", "session"), odd)

    def test_a_page_that_asks_before_it_is_left_is_left_in_the_warm_browser(self):  # review: a beforeunload prompt
        self.sign_in()
        self.assertEqual(self.start("/auth/unsaved")["status"], "ok")
        self.pw("click", "#draft")
        self.pw("type", "unsaved text")  # a user gesture: the page may now ask before it is left
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as opens:
            started = self.start("/auth/page2")
        self.assertEqual(started["status"], "ok", started)
        opens.assert_not_called()
        self.assertEqual(self.js("location.pathname"), "/auth/page2")


class FrameNames(BrowserBase):
    """session.PAGE_RC: what the probes find in a frame is named by the frame's id, else its name, before its place
    among the shown ones, read in the same call (moved here from the crawl's tests, 2026-12-01)."""

    def test_a_frame_is_named_by_its_id_or_its_name_and_acts_as_written(self):
        """A frame's place shifts while a dialog or a panel shows another. Found live: a shell loads its modules from
        another origin, where `frameElement` is null from inside: the id is read on the iframe element, from the page."""
        for route, want, path in (
            ("/console/preferences", "locator('#prefs').contentFrame().", "/modules/preferences.html"),
            ("/console/signs", "locator('iframe[name=signs]').contentFrame().", "/modules/signs.html"),
            ("/remote.html", "locator('#remote-signs').contentFrame().", "/modules/signs.html"),  # another origin
        ):
            self.open(route)
            (found, notes, _), err = probe._everywhere("location.pathname")
            self.assertEqual((err, notes, found[1:]), (None, [], [(want, path)]), route)  # the frame's own document
            self.assertEqual(self.js("el => location.pathname", want + "locator(':root')"), path, route)


class Harvester(BrowserBase):
    """`qa-mem probe map`'s harvester (session.HARVESTER_JS) on the fixture's pages."""

    def test_the_harvester_lists_plain_buttons_named_like_openers_and_none_that_writes(self):
        """Found live: an app opens its dialogs and menus from plain buttons (no aria-haspopup, no aria-expanded), so
        the harvester found 0 to 2 states on pages where a person counts six or more."""
        self.open("/notes.html")
        self.js("document.getElementById('rows').replaceChildren()")  # notes another test saved: their Edit buttons
        self.js(
            "document.body.insertAdjacentHTML('beforeend', '<button>More</button><button>More</button>"
            "<button data-testid=zone-settings-button></button><div role=button>Views</div>"
            "<button>Export views</button><button>Save and add</button><button disabled>Edit</button>"
            "<button hidden>Create</button><button aria-haspopup=menu>Filter</button><button>Preview</button>"
            # found in an audit: an opener's word beside a word that acts at once (a command to a device, an import)
            "<button>Upload new schedule</button><button>Download settings</button><button>Deploy new build</button>"
            "<button>Import views</button><button>Reset settings</button><button>Apply filters</button>"
            # found live: status chips that share one test id were 7 of a page's 9 hits
            "<button data-testid=status-filter-chip>Online</button><button data-testid=status-filter-chip>Offline"
            "</button><button data-testid=status-filter-chip>Fault</button>')"
        )
        states = json.loads(self.js(session.HARVESTER_JS))["states"]
        self.assertEqual([t for kind, t in states if kind == "button"], ["Filter"])  # the ARIA rule's, listed once
        self.assertEqual(
            [t for kind, t in states if kind == "button-by-word"],  # a guess by its name: a kind of its own
            # not here: the hidden dialog's buttons, a disabled or hidden one, one that also exports or saves, one
            # with no opener's name; the three chips are one state
            ["Add note", "More", "zone-settings-button", "Views", "status-filter-chip (x3)"],
        )

    def test_a_menus_opener_is_a_state_and_its_items_are_not(self):
        """Found live: a shell's nav, profile menu and each tenant of its switcher are menu items, and every page listed
        them as states to open (opening one switched the tenant)."""
        self.open("/notes.html")
        self.js(
            "document.body.insertAdjacentHTML('beforeend', '<button aria-haspopup=menu aria-expanded=true>Tenant A'"
            "+ '</button><div role=menu><div role=menuitem>Tenant B</div><div role=menuitemradio aria-haspopup=true>'"
            "+ 'Tenant C</div><a role=menuitem href=#>Profile</a></div>')"
        )
        states = json.loads(self.js(session.HARVESTER_JS))["states"]
        self.assertIn(["button", "Tenant A"], states)
        self.assertEqual([s for s in states if s[0].startswith("menuitem")], [])

    def test_an_icon_only_opener_is_a_state_and_a_hidden_or_disabled_one_is_not(self):  # issue #241
        self.open("/form.html")
        self.js(
            'document.body.innerHTML = \'<button aria-haspopup=menu aria-label="Account menu">\\n<svg width=10 '
            'height=10></svg></button><button aria-haspopup=menu style="display:none">Mobile menu</button>'
            "<div role=tablist><button role=tab>Overview</button><button role=tab disabled aria-disabled=true>Billing"
            "</button></div><button aria-haspopup=false>Plain</button><details><summary>More filters</summary></details>"
            '<button aria-expanded=false title="Columns"> </button>\''
        )
        states = json.loads(self.js(session.HARVESTER_JS))["states"]
        self.assertEqual(
            states,
            [["button", "Account menu"], ["tab", "Overview"], ["summary", "More filters"], ["button", "Columns"]],
        )


class PageState(BrowserBase):
    """session.PAGE_STATE_JS, the sign-in check's read of the page, on real forms."""

    def login(self, form):
        self.js(f"document.body.innerHTML = {json.dumps(form)}")
        return json.loads(self.js(f"JSON.stringify({session.PAGE_STATE_JS})"))["login"]

    def test_a_sign_in_form_that_blocks_autofill_is_a_sign_in_and_a_change_password_form_is_not(self):  # issue #228
        self.open("/form.html")
        user, blocked = '<input name="user">', '<input type="password" autocomplete="new-password">'
        for form, want in (
            (f"<form>{user}{blocked}<button>Log on</button></form>", True),
            (f'<form>{user}{blocked}<input type="submit" value="Sign in"></form>', True),
            (
                f'<form>{user}<input type="password" autocomplete="current-password"><button>Log on</button></form>',
                True,
            ),
            (f'<form><h2>Change password</h2><input type="password">{blocked}<button>Save</button></form>', False),
        ):
            with self.subTest(form=form):
                self.assertEqual(self.login(form), want)


class ScriptBase(BrowserBase):
    """A ticket run's page dispatched, and its step script run (`qa-mem run-cases`)."""

    def dispatch(self, route, may_change=None):
        case = {"ticket": "P-1", "ac": "AC-1", "route": route, "steps": ["Open"], "expected": "Shown"}
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "P-1", "summary": "Preferences", "acs": [{"id": "AC-1", "text": "A time zone"}]}],
            "cases": [{**case, "id": "TC-1", "title": "Pick a zone"}, {**case, "id": "TC-2", "title": "The zones"}],
            "approvals": {"reviewed": True, "items": []},  # the run's approval review happened: it needs none
            **({"may_change": may_change} if may_change else {}),
        }
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        code, out, err = cli("dispatch", str(self.run_dir), "--route", route, "--mode", "ticket")
        self.assertEqual(code, 0, err)
        return json.loads(out)["slug"]

    def run_script(self, slug, script):
        code, out, err = cli("run-cases", str(self.run_dir), "--slug", slug, "--steps", json.dumps(script))
        self.assertEqual(code, 0, err)
        return out


class RunCases(ScriptBase):
    """`qa-mem run-cases` on the fixture's shell, where the module sits in an iframe: steps and checks reach into the
    frame their locator names, a count runs in that frame's document, and a failed step leaves a snapshot."""

    def test_checks_read_and_count_inside_a_frame(self):
        slug = self.dispatch("/console/preferences")
        self.open("/console/preferences")
        frame = 'locator("#prefs").contentFrame().'  # a locator's ' written \" inside the JSON, as the explorer does
        script = {
            "TC-1": [
                ["select", frame + 'getByLabel("Time zone")', "Europe/Madrid"],
                {"check": frame + 'getByLabel("Time zone")', "read": "value", "expect": "Europe/Madrid"},
                {"check": frame + 'getByRole("heading")', "read": "text", "expect": "Preferences"},
            ],
            "TC-2": [
                {"check": frame + 'getByRole("option")', "read": "count", "expect": "2"},
                {"check": "locator('iframe:visible').nth(0).contentFrame().getByRole('combobox')", "read": "count",
                 "expect": "1"},
                {"check": 'getByRole("link")', "read": "count", "expect": "3"},  # the shell's own, not the module's
                {"check": frame + 'getByRole("dialog")', "read": "visible", "expect": "false", "timeout": 1},
                ["click", 'getByRole("button", { name: "Ghost" })'],
                ["press", "Tab"],
            ],
        }  # fmt: skip
        code, out, err = cli("run-cases", str(self.run_dir), "--slug", slug, "--steps", json.dumps(script))
        self.assertEqual(code, 0, err)
        self.assertNotIn("NO MATCH", out)
        self.assertEqual(len(re.findall(r"^  step \d check .* match$", out, re.M)), 6, out)
        self.assertIn("'Europe/Madrid'", out)
        self.assertIn("FAILED step 5 click", out)
        self.assertNotIn("step 6", out)  # the rest of that case
        self.assertIn("does not match any elements", out)
        self.assertIn("Preferences", (self.run_dir / "scratch/TC-2-fail.yml").read_text())
        self.assertEqual(out.count("/console/preferences\n"), 2, out)  # each case's end URL
        self.assertFalse((self.run_dir / "evidence/TC-1.png").exists())  # a pass takes no image (2026-12-09)
        self.assertTrue((self.run_dir / "evidence/TC-2.png").stat().st_size)  # the screen as step 5 failed
        self.assertIn("image: ", out)

    def test_a_bare_locator_runs_in_the_briefs_frame_and_is_saved_with_it(self):
        """Found live: on a framed app the explorer skipped FROM CODE's bare locators, so nothing was confirmed."""
        slug = self.dispatch("/console/preferences")
        frame = "locator('#prefs').contentFrame()."
        with run_folder.brief(self.run_dir, slug).open("a") as f:
            f.write(f"FRAME: this page loads in a frame: put `{frame}` in front of a locator that lacks it\n")
        self.open("/console/preferences")
        script = {
            "TC-1": [
                ["select", 'getByLabel("Time zone")', "Europe/Madrid"],
                {"check": 'getByLabel("Time zone")', "read": "value", "expect": "Europe/Madrid"},
                {"check": 'getByRole("link")', "read": "count", "expect": "3"},  # none in the module: the shell's
                {"check": 'getByRole("dialog")', "read": "visible", "expect": "false", "timeout": 3},
            ]
        }
        out = self.run_script(slug, script)
        self.assertNotIn("NO MATCH", out)
        self.assertIn(f"check value {frame}getByLabel(\"Time zone\"): 'Europe/Madrid' match", out)
        self.assertIn("check count getByRole(\"link\"): '3' match", out)
        lines = run_folder.browser_file(self.run_dir, slug, "auto-locators").read_text().splitlines()
        self.assertEqual({json.loads(x)["locator"] for x in lines}, {f'{frame}getByLabel("Time zone")'})

    def test_a_locator_only_the_tool_reads_is_looked_for_in_the_briefs_frame_and_a_select_reads_its_choice(self):
        """#245: a regex name runs on its own and read the top page only: a not-visible check passed while the heading
        showed in the frame. #232: `text` on a select read every option, so a choice it did not show matched."""
        slug = self.dispatch("/console/preferences")
        frame = "locator('#prefs').contentFrame()."
        with run_folder.brief(self.run_dir, slug).open("a") as f:
            f.write(f"FRAME: this page loads in a frame: put `{frame}` in front of a locator that lacks it\n")
        self.open("/console/preferences")
        script = {
            "TC-1": [
                {"check": 'getByRole("heading", { name: /Prefer/ })', "read": "visible", "expect": "false", "timeout": 1},
                {"check": frame + 'getByLabel("Time zone")', "read": "text", "expect": "Europe/Madrid", "timeout": 1},
                ["select", 'getByRole("combobox", { name: /Time/ })', "Europe/Madrid"],
                {"check": frame + 'getByLabel("Time zone")', "read": "text", "expect": "Europe/Madrid", "timeout": 1},
            ]
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn(f"step 1 check visible {frame}getByRole(\"heading\", {{ name: /Prefer/ }}): 'true' NO MATCH", out)
        self.assertIn("step 2 check text " + frame + "getByLabel(\"Time zone\"): 'UTC' NO MATCH ('Europe/Madrid')", out)
        self.assertNotIn("FAILED", out)
        self.assertIn("step 4 check text " + frame + "getByLabel(\"Time zone\"): 'Europe/Madrid' match", out)

    def test_a_failing_case_keeps_its_capture_and_a_passing_one_takes_no_image(self):
        """A failing case with an inline capture step keeps TC-1-dropdown.png, taken before the next step; a passing
        case takes no image (2026-12-09: images only for what failed or was blocked)."""
        slug = self.dispatch("/evidence.html")
        self.open("/evidence.html")
        script = {
            "TC-1": [
                ["click", 'locator("#menu-btn")'],
                {"capture": "dropdown", "target": 'locator("#menu-pop")', "label": "Dropdown options visible"},
                FAILS,
            ],
            "TC-2": [{"check": 'locator("h1")', "read": "text", "expect": "Evidence"}],
        }
        out = self.run_script(slug, script)
        self.assertNotIn("FAILED", out)
        self.assertNotIn("image_error:", out)
        self.assertTrue((self.run_dir / "evidence/TC-1-dropdown.png").stat().st_size > 0)
        self.assertFalse((self.run_dir / "evidence/TC-2.png").exists())  # a pass takes no image
        self.assertIn("evidence/TC-1-dropdown.png", out)
        self.assertNotIn("evidence/TC-2.png", out)

    def test_a_case_given_again_after_its_fail_shows_only_the_new_attempts_image(self):
        """#68 B1: --retest of a FAIL whose image is in evidence/, run again and passing with a capture step: the
        dispatch moved the earlier image aside (.data/prior-evidence/), so REPORT.md shows the new attempt's alone."""
        slug = self.dispatch("/evidence.html")
        self.open("/evidence.html")
        fail = {"TC-1": [{"check": 'locator("h1")', "read": "text", "expect": "Nothing like it", "timeout": 0.2}]}
        self.assertIn("NO MATCH", self.run_script(slug, fail))
        earlier = (self.run_dir / "evidence/TC-1.png").read_bytes()
        code, _, err = cli("case", str(self.run_dir), "--slug", slug, "TC-1", "FAIL", "--note", "h1 says Evidence",
                           "--bug", "PROJ-9")  # fmt: skip
        self.assertEqual(code, 0, err)
        code, _, err = cli("dispatch", str(self.run_dir), "--route", "/evidence.html", "--cases", "TC-1")  # --retest
        self.assertEqual(code, 0, err)
        self.assertFalse((self.run_dir / "evidence/TC-1.png").exists())
        self.assertEqual((run_folder.prior_evidence(self.run_dir) / "TC-1.png").read_bytes(), earlier)
        self.open("/evidence.html")
        script = {
            "TC-1": [
                ["click", 'locator("#menu-btn")'],
                {"capture": "dropdown", "target": 'locator("#menu-pop")', "label": "Dropdown options visible"},
                {"check": 'locator("#menu-pop")', "read": "visible", "expect": "true"},
            ]
        }
        out = self.run_script(slug, script)
        self.assertNotIn("FAILED", out)
        self.assertFalse((self.run_dir / "evidence/TC-1.png").exists())  # a pass takes no image
        self.assertFalse((self.run_dir / "evidence/TC-1-dropdown.png").exists())  # its capture is removed too
        code, _, err = cli("case", str(self.run_dir), "--slug", slug, "TC-1", "PASS", "--note", "the options show")
        self.assertEqual(code, 0, err)
        code, out, err = cli("report", str(self.run_dir))
        self.assertEqual(code, 0, err)
        report = (self.run_dir / "REPORT.md").read_text()
        self.assertNotIn("evidence/TC-1", report)  # neither the earlier failure's image nor one of the pass

    def test_without_pillow_the_browser_draws_the_case_images_box_in_the_batch(self):
        """No Pillow (a locked-down machine): the batch has the browser outline the mismatched element for its
        screenshot (evidence's _shoot, D.mark), takes the overlay down after, and the image is marked annotated."""
        from qa_sdet import evidence

        slug = self.dispatch("/evidence.html")
        self.open("/evidence.html")
        script = {"TC-1": [{"check": 'locator("h1")', "read": "text", "expect": "Nothing like it", "timeout": 0.2}]}
        with (
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(
                evidence, "annotate", return_value=False
            ),  # Pillow draws nothing: any red is the browser's
        ):
            out = self.run_script(slug, script)
        png = self.run_dir / "evidence/TC-1.png"
        self.assertIn(f"image: {png} (no label: Pillow is missing)", out)
        self.assertIs(evidence.png_annotated(png), True)
        self.assertEqual(
            self.pw("--raw", "eval", "document.querySelectorAll('[data-qa-sdet-mark]').length").strip(), "0"
        )
        if importlib.util.find_spec("PIL"):  # the outline itself, in the screenshot
            from PIL import Image

            with Image.open(png) as im:
                rgb = im.convert("RGB")
                red = [(x, y) for x in range(rgb.width) for y in range(0, 120) if rgb.getpixel((x, y)) == (255, 0, 0)]
            self.assertTrue(red, "no red outline in the image")

    def test_without_pillow_the_outline_paints_above_a_modal_dialog(self):
        """Found in review: the outline sat under the top layer, so an element in a modal <dialog> got none, and the
        image was still stamped annotated. It is a popover now, above the dialog; one the page won't paint is not
        stamped."""
        from qa_sdet import evidence

        slug = self.dispatch("/interact.html")
        self.open("/interact.html")
        script = {"TC-1": [["click", 'locator("#settings")'],
                           {"check": 'locator("#every")', "read": "value", "expect": "9", "timeout": 0.2}]}  # fmt: skip
        with (
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(evidence, "annotate", return_value=False),
        ):
            out = self.run_script(slug, script)
        png = self.run_dir / "evidence/TC-1.png"
        self.assertIn("NO MATCH", out)
        self.assertIs(evidence.png_annotated(png), True, out)
        if importlib.util.find_spec("PIL"):
            from PIL import Image

            with Image.open(png) as im:
                rgb = im.convert("RGB")
                red = [
                    1
                    for x in range(0, rgb.width, 2)
                    for y in range(0, rgb.height, 2)
                    if rgb.getpixel((x, y)) == (255, 0, 0)
                ]
            self.assertTrue(red, "no red outline above the dialog")

    def test_a_count_reads_texts_titles_placeholders_and_test_id_patterns(self):
        """A count builds the locator again with Playwright's own calls (moved from the crawl's DOM check, 2026-12-01):
        exact text is case-sensitive, a placeholder in a dialog that is not open counts, a pattern the page can't
        read says so."""
        slug = self.dispatch("/notes.html")
        self.open("/notes.html")
        count = lambda loc, want=None: {"check": loc, "read": "count", **({"expect": want} if want else {})}
        script = {
            "TC-1": [
                count('getByText("Shift notes", { exact: true })', "1"),
                count('getByTitle("shift note")', "1"),
                count('getByPlaceholder("Note name", { exact: true })', "1"),
                count('getByText("add note", { exact: true })', "0"),
                count("getByTestId(/^nothing-/)", "0"),
            ],
            "TC-2": [count("getByTestId(/(/)")],
        }
        out = self.run_script(slug, script)
        self.assertEqual(len(re.findall(r"^  step \d check count .* match$", out, re.M)), 5, out)
        self.assertIn("can't read this locator", out)

    def test_steps_and_checks_are_one_browser_call_that_writes_no_page_snapshot(self):
        """playwright-cli writes the page's snapshot to .playwright-cli/ after each action and waits its settle after
        each check's eval: a batch does neither (the case's load still does)."""
        slug = self.dispatch("/console/preferences")
        self.open("/console/preferences")
        frame = 'locator("#prefs").contentFrame().'
        script = {
            "TC-1": [
                ["select", frame + 'getByLabel("Time zone")', "Europe/Madrid"],
                {"check": frame + 'getByLabel("Time zone")', "read": "value", "expect": "Europe/Madrid"},
                ["press", "Tab"],
                {"check": frame + 'getByRole("option")', "read": "count", "expect": "2"},
            ]
        }
        snapshots = lambda: len(list((self.proj / ".playwright-cli").glob("page-*.yml")))
        before = snapshots()
        with mock.patch.object(session, "pw_run", wraps=session.pw_run) as run:
            out = self.run_script(slug, script)
        self.assertEqual(len(re.findall(r"^  step \d check .* match$", out, re.M)), 2, out)
        verbs = [c.args[0][2] if c.args[0][1] == "--raw" else c.args[0][1] for c in run.call_args_list]
        self.assertEqual(verbs[-2:], ["goto", "run-code"], verbs)  # the case's load, then every step at once
        self.assertNotIn("select", verbs)
        self.assertEqual(snapshots() - before, 1, verbs)  # the load's own

    def test_a_check_out_of_time_still_reports_what_it_read(self):
        """Found by this class: a batched check's last read had no time left, timed out, and an element on the page
        was reported as matching nothing (one save-then-reload run in seven). A read always gets its time."""
        slug = self.dispatch("/notes.html")
        self.open("/notes.html")
        check = {"check": 'locator("h1")', "read": "text", "expect": "nothing like it", "timeout": 0.001}
        out = self.run_script(slug, {"TC-1": [check, check]})
        self.assertEqual(out.count("'Shift notes' NO MATCH ('nothing like it')"), 2, out)

    def test_a_reload_step_keeps_the_graphql_error_bodies(self):
        """gql.html: the page load's four GraphQL calls answer 200, three with an error in the body. A reload drops
        those answers: the script reads them first."""
        slug = self.dispatch("/gql.html")
        self.open("/gql.html")
        out = self.run_script(slug, {"TC-1": [["reload"], {"check": 'locator("body")', "read": "visible"}]})
        self.assertIn("body-check before step 1 reload: 4 bodies read, 3 with a finding\n", out)
        self.assertRegex(out, r"#\d+ POST /graphql#Zones → 200: error body: errors: Not allowed to read zones")
        self.assertNotIn("no body left", out)
        self.assertEqual(len(signals.triage_signals(self.run_dir, slug, {}).app), 3, out)

    def test_a_save_then_a_reload_shows_the_lost_edit(self):
        """notes.html, under an approved MAY CHANGE line: the edit is shown and said saved, and a reload shows the old
        value (planted: it was never stored). The saves' answers are read before the reload."""
        slug = self.dispatch("/notes.html", may_change=["create and edit a note named qa-sdet-rc1"])
        self.open("/notes.html")
        press = lambda name: ["click", f'getByRole("button", {{ name: "{name}" }})']
        row = 'getByRole("row", { name: "qa-sdet-rc1" })'  # the fixture keeps the other tests' notes
        priority = {"check": f'{row}.locator("td").nth(1)', "read": "text", "expect": "normal", "timeout": 2}
        script = {
            "TC-1": [press("Add note"), ["type", 'getByLabel("Name")', "qa-sdet-rc1"],
                     ["select", 'getByLabel("Priority")', "high"], press("Save"),
                     {"check": 'locator("#toast")', "read": "text", "expect": "Saved note qa-sdet-rc1"},
                     ["click", f'{row}.getByRole("button", {{ name: "Edit" }})'],
                     ["select", 'getByLabel("Priority")', "normal"], press("Save"), priority, ["reload"], priority],
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertRegex(out, r"step 9 check text .*: 'normal' match\n", out)
        self.assertRegex(out, r"body-check before step 10 reload: \d+ bodies read", out)
        self.assertRegex(out, r"step 11 check text .*: 'high' NO MATCH \('normal'\)\n", out)  # planted

    def test_a_click_waits_out_a_debounced_filter_before_a_shown_row_or_a_check_with_no_expect(self):
        """search.html refetches its list 300 ms after the filter's click. A check with no expect reads the new list,
        not the old one; a click on a row shown before the filter (Sensor A1, the third) finds it gone, and never
        clicks the stale row."""
        slug = self.dispatch("/search.html")
        self.open("/search.html")
        cams, items = ["click", 'getByLabel("Cameras only")'], 'getByRole("listitem")'
        script = {
            "TC-1": [cams, {"check": items, "read": "count"}],
            "TC-2": [{"check": f"{items}.nth(2)", "read": "text", "expect": "Sensor A1"}, cams,
                     ["click", f"{items}.nth(2)"]],
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn("step 2 check count getByRole(\"listitem\"): '2'\n", out)
        self.assertIn("'Sensor A1' match", out)
        self.assertRegex(out, r'FAILED step 3 click getByRole\("listitem"\)\.nth\(2\): .*does not match any elements')

    def test_a_click_before_a_check_with_its_expect_leaves_the_wait_to_the_check(self):
        """No settle to wait: the check polls until the debounced list came."""
        slug = self.dispatch("/search.html")
        self.open("/search.html")
        script = {"TC-1": [["click", 'getByLabel("Cameras only")'],
                           {"check": 'locator("#count")', "read": "text", "expect": "2 devices"}]}  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn("'2 devices' match", out)

    def test_a_negative_check_right_after_a_failed_save_is_no_false_pass(self):
        """notes.html, under an approved MAY CHANGE line: a name over 60 characters is stored and answered 502, and the
        dialog says so. A check that no error shows already matches before the click: it reads after it, and fails."""
        name = "qa-sdet-" + "w" * 60
        slug = self.dispatch("/notes.html", may_change=[f"create a note named {name}"])
        self.open("/notes.html")
        script = {
            "TC-1": [["click", 'getByRole("button", { name: "Add note" })'], ["type", 'getByLabel("Name")', name],
                     ["click", 'getByRole("button", { name: "Save" })'],
                     {"check": 'locator("#err")', "read": "text", "expect": "", "timeout": 1}],
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn("check text locator(\"#err\"): 'Not saved: Bad gateway' NO MATCH ('')", out)

    def test_a_delete_waits_for_the_list_its_answer_fetches_again(self):
        """notes.html, under an approved MAY CHANGE line: the dialog's Delete answers, then the list is fetched again
        (DELETE, then GET). The check right after it reads the new list."""
        slug = self.dispatch("/notes.html", may_change=["create and delete a note named qa-sdet-del1"])
        self.open("/notes.html")
        row = 'getByRole("row", { name: "qa-sdet-del1" })'
        script = {
            "TC-1": [["click", 'getByRole("button", { name: "Add note" })'],
                     ["type", 'getByLabel("Name")', "qa-sdet-del1"], ["click", 'getByRole("button", { name: "Save" })'],
                     {"check": row, "read": "count", "expect": "1"},
                     ["click", f'{row}.getByRole("button", {{ name: "Delete" }})'],
                     ["type", 'getByLabel("Confirmation")', "delete"],
                     ["click", 'getByRole("dialog", { name: "Delete note" }).getByRole("button", { name: "Delete" })'],
                     {"check": row, "read": "count"}],
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn(f"step 4 check count {row}: '1' match", out)
        self.assertIn(f"step 8 check count {row}: '0'\n", out)

    def test_typing_key_by_key_loses_the_hour(self):
        """timefield.html: `type` and `press` stay step verbs (never a fill), so the planted bug shows."""
        slug = self.dispatch("/timefield.html")
        self.open("/timefield.html")
        hours = 'getByLabel("Hours")'
        script = {
            "TC-1": [["click", 'getByRole("button", { name: "Edit schedule" })'], ["click", hours], ["type", "09"],
                     ["press", "Tab"], ["type", "30"], {"check": hours, "read": "value", "expect": "09", "timeout": 1},
                     {"check": 'locator("#err")', "read": "text", "expect": "Enter a time as HH:MM"}],
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn("check value getByLabel(\"Hours\"): '' NO MATCH ('09')", out)  # planted
        self.assertIn("check text locator(\"#err\"): 'Enter a time as HH:MM' match", out)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow reads the images: make setup puts it in .venv")
class LateImages(ScriptBase):
    """#71 on late.html (flat colours): a NO MATCH's image shows what the check read, and a capture right after a type
    or a hover shows what the act brought."""

    MAGENTA, ORANGE, BLUE, GREEN = (255, 0, 255), (255, 128, 0), (0, 0, 255), (0, 204, 0)

    def colours(self, name):
        from PIL import Image

        with Image.open(self.run_dir / "evidence" / name) as im:
            rgb = im.convert("RGB")
            return {rgb.getpixel((x, y)) for x in range(0, rgb.width, 2) for y in range(0, rgb.height, 2)}

    def run_late(self, steps):
        slug = self.dispatch("/late.html")
        self.open("/late.html")
        return self.run_script(slug, {"TC-1": steps})

    def test_a_no_match_image_shows_the_dialog_a_later_step_closed(self):
        """B2: the image was taken at the case's end, after Close: the page without the dialog, labelled 131."""
        out = self.run_late([["click", 'getByRole("button", { name: "Edit limit" })'],
                             {"check": 'locator("#speed")', "read": "value", "expect": "130", "timeout": 0.5},
                             ["click", 'getByRole("button", { name: "Close" })']])  # fmt: skip
        self.assertIn("'131' NO MATCH ('130')", out)
        self.assertTrue(self.MAGENTA in self.colours("TC-1.png"), out)

    def test_a_capture_after_typing_into_a_debounced_filter_shows_the_filtered_list(self):
        """B3: the capture was taken at once, before the list was drawn again 300 ms after the last key."""
        out = self.run_late([["type", 'getByLabel("Search")', "Camera"],
                             {"capture": "filtered", "target": 'locator("#list")', "label": "List filtered to cameras"},
                             FAILS])  # fmt: skip
        self.assertNotIn("image_error", out)
        got = self.colours("TC-1-filtered.png")
        self.assertTrue(self.BLUE in got, out)
        self.assertFalse(self.GREEN in got, out)  # the list before the filter

    def test_a_capture_after_a_hover_shows_the_tooltip_it_brings(self):
        """B3: the capture was taken at once, before the tooltip came 100 ms after the pointer."""
        out = self.run_late([["hover", 'getByRole("button", { name: "Info" })'],
                             {"capture": "tip", "target": 'locator("#tip")', "label": "Tooltip shown on hover"},
                             FAILS])  # fmt: skip
        self.assertNotIn("image_error", out)
        self.assertTrue(self.ORANGE in self.colours("TC-1-tip.png"), out)


class HumanInteraction(ScriptBase):
    """A run acts on interact.html and timefield.html as a person does, through run-cases and plain playwright-cli: each
    key fires its events, a field is cleared with the keyboard only when it holds text, the pointer and the keys reach
    the real controls, and a control a person can't use stays unusable. What fill or a script hides shows."""

    NAME, PLACE, ZONE = 'getByLabel("Device name")', 'getByLabel("Location")', 'getByLabel("Zone")'

    def log(self, field):
        return {"check": f'locator("#{field}-log")', "read": "text"}

    def script_out(self, *steps, batch=True):
        slug = self.dispatch("/interact.html")
        self.open("/interact.html")
        with mock.patch.object(run_steps, "BATCH", batch):
            return self.run_script(slug, {"TC-1": list(steps)})

    def test_a_typed_field_gets_every_key_event_and_only_a_filled_one_is_cleared(self):
        """In a batch and step by step (a field named by ref or an unread locator runs that way): the same keys."""
        for batch in (True, False):
            with self.subTest(batch=batch):
                out = self.script_out(["type", self.NAME, "ab"], ["press", "Tab"], self.log("name"),
                                      ["type", self.PLACE, "Lane 3"], {"check": self.PLACE, "read": "value"},
                                      self.log("place"), batch=batch)  # fmt: skip
                name_log = re.search(r'check text locator\("#name-log"\): \'([^\']*)\'', out).group(1)
                self.assertEqual(
                    name_log,
                    "focus keydown:a beforeinput input keyup:a keydown:b beforeinput input keyup:b keydown:Tab change "
                    "blur",
                )  # no stray Backspace on an empty field, no delay option: each key as a person presses it
                self.assertIn("check value getByLabel(\"Location\"): 'Lane 3'\n", out)  # Depot 7 cleared first
                place_log = re.search(r'check text locator\("#place-log"\): \'([^\']*)\'', out).group(1)
                self.assertIn("keydown:Backspace", place_log)
                self.assertIn("keydown:L beforeinput input keyup:L", place_log)

    def test_typing_shows_the_suggestions_a_key_behind_and_fill_hides_them(self):
        """Planted: the Zone suggestions are drawn from the text before each key, so `Ce` lists Canal too. A fill fires
        no key: no suggestions at all, nothing wrong to see."""
        count = {"check": 'locator("#zone-count")', "read": "text"}
        out = self.script_out(["type", self.ZONE, "Ce"], count)
        self.assertIn("check text locator(\"#zone-count\"): '3 suggestions'", out)  # planted: Cedar and Central only
        self.pw("fill", "getByLabel('Zone')", "Ce")
        self.assertEqual(self.js("document.getElementById('zone-count').textContent"), "3 suggestions")  # unchanged
        self.pw("reload")
        self.pw("fill", "getByLabel('Zone')", "Ce")
        self.assertEqual(self.js("document.getElementById('zone-count').textContent"), "")  # fill hides it
        self.pw("click", "getByLabel('Zone')")
        self.pw("press", "ControlOrMeta+a")
        self.pw("press", "Backspace")
        self.pw("type", "Ce")  # the tips file's way, by hand: the same bug
        self.assertEqual(self.js("document.getElementById('zone-count').textContent"), "3 suggestions")

    def test_the_pointer_and_held_keys_reach_the_real_controls(self):
        feed = 'getByLabel("Feed")'
        out = self.script_out(
            ["hover", 'getByRole("button", { name: "Lane help" })'],
            {"check": 'getByRole("tooltip")', "read": "visible", "expect": "true"},
            ["dblclick", 'getByText("Lane 1")'],
            {"check": 'getByLabel("Lane name")', "read": "value", "expect": "Lane 1"},
            ["drag", 'getByText("Card 1")', 'getByLabel("Done")'],
            {"check": 'locator("#moved")', "read": "text", "expect": "Card 1 is in Done"},
            ["hover", feed], ["mousewheel", "0", "200"],
            {"check": 'locator("#feed-status")', "read": "text", "expect": "Scrolled to"},
            ["click", self.NAME], ["keydown", "Shift"], ["keyup", "Shift"], self.log("name"),
        )  # fmt: skip
        self.assertEqual(out.count(" match\n"), 4, out)
        self.assertNotIn("NO MATCH", out)
        self.assertIn("keydown:Shift keyup:Shift", out)

    def test_go_forward_returns_to_the_page_left(self):
        out = self.script_out(["goto", self.base + "/search.html"], ["go-back"], ["go-forward"],
                              {"check": 'locator("h1")', "read": "text", "expect": "Device search"})  # fmt: skip
        self.assertIn("'Device search' match", out)

    def test_a_covered_button_stays_unclickable_where_a_script_click_goes_round_it(self):
        """Planted: a transparent layer covers Export lanes. A person's click (Playwright's checks) can't reach it, so
        the step fails and the bug shows; a script's el.click() reaches it and hides the bug."""
        out = self.script_out(["click", 'getByRole("button", { name: "Export lanes" })'],
                              {"check": 'locator("#exported")', "read": "text", "expect": ""})  # fmt: skip
        self.assertRegex(
            out, r"FAILED step 1 click getByRole\(\"button\", \{ name: \"Export lanes\" \}\): locator\.click: Timeout"
        )
        self.assertEqual(self.js("document.getElementById('exported').textContent"), "")
        self.js("document.getElementById('export').click()")
        self.assertEqual(self.js("document.getElementById('exported').textContent"), "Exported")

    def test_a_typed_time_loses_the_hour_in_a_targeted_type(self):
        slug = self.dispatch("/timefield.html")
        self.open("/timefield.html")
        hours = 'getByLabel("Hours")'
        script = {"TC-1": [["click", 'getByRole("button", { name: "Edit schedule" })'], ["type", hours, "09"],
                           ["type", 'getByLabel("Minutes")', "30"],
                           {"check": hours, "read": "value", "expect": "09", "timeout": 1}]}  # fmt: skip
        out = self.run_script(slug, script)
        self.assertIn("check value getByLabel(\"Hours\"): '' NO MATCH ('09')", out)  # planted, as the keys show it


class Signals(BrowserBase):
    """`qa-mem body-check --all` on the fixture's GraphQL page: four calls to one endpoint, all answered 200."""

    def test_body_check_all_names_each_failed_graphql_operation(self):
        self.open("/gql.html")
        code, out, err = cli("body-check", str(self.run_dir), "--slug", "x", "--all")  # it saves the request log too
        self.assertEqual(code, 0, err)
        self.assertIn("4 bodies read, 3 with a finding", out)
        self.assertEqual(run_folder.browser_file(self.run_dir, "x", "requests").read_text().count("/graphql"), 4)
        t = signals.triage_signals(self.run_dir, "x", {})
        self.assertEqual(
            [k for k, _, _ in t.app],
            [
                "POST /graphql#Zones → 200 [error body: errors: Not allowed to read zones]",
                "POST /graphql#SaveNote → 200 [error body: data.saveNote.errors: Text is too long]",
                "POST /graphql#BulkUpdate → 200 [partial failure: data.bulkUpdate.failed 1]",
            ],
        )
        self.assertEqual(t.suspect_200, [])

    def test_an_answer_the_reload_dropped_is_gone_not_clean(self):
        self.open("/gql.html")
        self.pw("reload")  # the first load's four answers are no longer in the browser
        code, out, err = cli("body-check", str(self.run_dir), "--slug", "x", "--all")
        self.assertEqual(code, 0, err)
        self.assertIn("4 bodies read, 3 with a finding, 4 with no body left", out)
        t = signals.triage_signals(self.run_dir, "x", {})
        self.assertEqual((len(t.app), t.suspect_200), (3, []))

    def test_body_check_all_sweeps_many_graphql_calls_in_order(self):
        """More calls than SWEEP_WORKERS (13 > 6) run concurrently against the real daemon: findings match exact
        counts, and CurrentUser (which the fixture answers with an error envelope) stays unread."""
        self.open("/gql.html")
        extra = (
            "Promise.all(["
            "['Notes','query Notes { notes { id } }'],"
            "['Zones','query Zones { zones { id } }'],"
            "['SaveNote','mutation SaveNote { saveNote(text:\"x\") { note { id } errors { message } } }'],"
            "['BulkUpdate','mutation BulkUpdate { bulkUpdate(ids:[1]) { updated failed } }'],"
            "['Notes','query Notes { notes { id } }'],"
            "['Zones','query Zones { zones { id } }'],"
            "['SaveNote','mutation SaveNote { saveNote(text:\"x\") { note { id } errors { message } } }'],"
            "['BulkUpdate','mutation BulkUpdate { bulkUpdate(ids:[1]) { updated failed } }'],"
            "['CurrentUser','query CurrentUser { me { id } }']"
            "].map(([operationName,query])=>fetch('/graphql',{method:'POST',"
            "headers:{'Content-Type':'application/json'},body:JSON.stringify({operationName,query})}).then(r=>r.text())))"
            ".then(a=>a.length)"
        )
        self.assertEqual(self.js(extra), "9")
        code, out, err = cli("body-check", str(self.run_dir), "--slug", "x", "--all")
        self.assertEqual(code, 0, err)
        self.assertIn("13 bodies read, 9 with a finding", out)
        self.assertNotIn("not read", out)
        t = signals.triage_signals(self.run_dir, "x", {})
        self.assertEqual(
            [(k, n) for k, n, _ in t.app],
            [
                ("POST /graphql#Zones → 200 [error body: errors: Not allowed to read zones]", 3),
                ("POST /graphql#SaveNote → 200 [error body: data.saveNote.errors: Text is too long]", 3),
                ("POST /graphql#BulkUpdate → 200 [partial failure: data.bulkUpdate.failed 1]", 3),
            ],
        )
        self.assertEqual(t.suspect_200, [])
        self.assertEqual(t.unchecked, [])


class Fixtures(BrowserBase):
    """The planted behaviour of each fixture page, driven as the tips file tells the explorer to: the answer key in a
    form that fails when a page (or a playwright-cli verb the tips rely on) stops doing what the live runs expect."""

    def text(self, css):
        return self.js(f"(document.querySelector({json.dumps(css)}) || {{}}).textContent || ''")

    def click(self, name, role="button"):
        self.pw("click", f"getByRole('{role}', {{ name: '{name}' }})")

    def test_form_saves_a_speed_over_the_max_it_states(self):
        self.open("/form.html")
        self.type_in("getByLabel('Zone name')", "qa-sdet-zone")
        self.type_in("getByLabel('Speed limit (km/h)')", "131")
        self.click("Save")
        self.assertEqual(self.text("#msg"), 'Saved zone "qa-sdet-zone" at 131 km/h')  # planted: the page says 0-130

    def test_grid_draws_only_the_rows_in_view_and_a_filter_keeps_a_stale_page(self):
        self.open("/grid.html")
        self.assertEqual(self.text("#range"), "Showing 1-20 of 65")
        self.assertEqual(self.js("document.querySelectorAll('[role=listitem]').length"), "9")  # 20 on the page
        for _ in range(3):
            self.click("Next")
        self.assertEqual(self.text("#range"), "Showing 61-65 of 65")
        self.assertEqual(self.js("document.getElementById('next').disabled"), "true")
        self.type_in("getByRole('searchbox', { name: 'Find a detector' })", "Detector 0")
        self.assertEqual(self.text("#range"), "No detectors")  # planted: 9 match, the page index stayed at 4

    def test_dashboard_filter_leaks_into_the_summary_and_a_failed_panel_says_so(self):
        self.open("/dashboard.html#/signals")
        self.type_in("getByRole('searchbox', { name: 'Filter signals' })", "Signal 10")
        self.click("Summary", role="link")
        self.assertIn("Active: 8 (800%)", self.text("[aria-label=Signals]"))  # planted: the total is the filtered list
        self.assertIn("Alarms unavailable: The alarm service answered 404", self.text("#alarms [role=alert]"))
        self.click("Retry")  # a failed section says so and offers a way on: correct, and worth checking

    def test_time_field_loses_the_hour_when_typed_key_by_key_but_not_when_filled(self):
        self.open("/timefield.html")
        self.click("Edit schedule")
        self.pw("fill", "getByLabel('Hours')", "09")
        self.pw("fill", "getByLabel('Minutes')", "30")
        self.assertEqual(
            self.js("document.getElementById('hh').value + ':' + document.getElementById('mm').value"), "09:30"
        )
        self.pw("fill", "getByLabel('Hours')", "")
        self.pw("fill", "getByLabel('Minutes')", "")
        self.pw("click", "getByLabel('Hours')")  # the tips file's "Type key by key"
        self.pw("type", "09")
        self.pw("press", "Tab")
        self.pw("type", "30")
        self.assertEqual(
            self.js("document.getElementById('hh').value + ':' + document.getElementById('mm').value"), ":30"
        )
        self.assertEqual(self.text("#err"), "Enter a time as HH:MM")  # planted: the first minute digit empties the hour

    def test_escape_closes_the_outer_dialog_with_the_inner_one(self):
        self.open("/timefield.html")
        self.click("Edit schedule")
        self.click("Preview")
        self.pw("press", "Escape")
        self.assertEqual(
            self.js("document.getElementById('dialog').hidden"), "true"
        )  # planted: only the preview should close

    def test_a_report_tab_fills_in_and_a_failed_one_stays_blank(self):
        self.open("/export.html")
        self.click("Open daily report")
        self.assertIn("- 1:", self.pw("tab-list"))  # the tips file's "Second tab or popup"
        self.pw("tab-select", "1")
        for _ in range(20):  # the tab opens blank and gets its content when the report is ready
            if self.js("document.title") == "Daily report":
                break
        self.assertEqual(
            self.js("document.title + ' | ' + document.body.innerText.replace(/\\s+/g, ' ')"),
            "Daily report | Daily report 12 rows",
        )
        self.pw("tab-close", "1")
        self.pw("tab-select", "0")
        self.click("Open weekly report")
        self.pw("tab-select", "1")
        self.assertEqual(self.js("location.href + '|' + document.body.innerText"), "about:blank|")  # planted
        self.pw("tab-select", "0")
        self.assertEqual(self.text("#msg"), "")  # and the first tab says nothing

    def test_notes_plants_a_lost_edit_a_lost_draft_and_a_write_behind_an_error(self):
        self.open("/notes.html")
        name, save = "getByLabel('Name')", "Save"

        def add(text, priority="normal"):
            self.click("Add note")
            self.type_in(name, text)
            self.pw("select", "getByLabel('Priority')", priority)
            self.click(save)

        add("qa-sdet-n1", "high")
        self.assertEqual(self.text("#toast"), "Saved note qa-sdet-n1")
        self.click("Edit")
        self.pw("select", "getByLabel('Priority')", "normal")
        self.click(save)
        self.assertEqual(self.text("#rows td:nth-child(2)"), "normal")  # the page shows the edit and says Saved
        self.pw("reload")
        self.assertEqual(self.text("#rows td:nth-child(2)"), "high")  # planted: it was never stored
        add("reserved")
        self.assertEqual(self.text("#toast"), "Something went wrong")  # planted: no reason, the dialog is gone
        self.assertEqual(
            self.js("document.getElementById('edit').hidden + ' ' + document.getElementById('name').value"), "true "
        )
        long = "qa-sdet-" + "w" * 60
        add(long)
        self.assertEqual(self.text("#err"), "Not saved: Bad gateway")
        self.pw("reload")
        self.assertIn(long, self.text("#rows"))  # planted: stored behind the error
        self.pw("click", f"getByRole('row', {{ name: '{long}' }}).getByRole('button', {{ name: 'Delete' }})")
        self.assertEqual(self.js("document.getElementById('del').disabled"), "true")  # correct: a typed confirmation
        self.type_in("getByLabel('Confirmation')", "delete")
        self.pw("click", "getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Delete' })")
        self.assertNotIn(long, self.text("#rows"))


class Probe(BrowserBase):
    """The broken-output probe (`qa-mem probe broken`'s script), run in the page, and inside a frame with the
    `el => (…)` wrap."""

    def probe(self, target=None):
        script = f"({probe.BROKEN_JS}.join(' | ') || 'none')"  # the lib's script returns its hits as a list
        return self.js(f"el => ({script})" if target else script, target)

    def test_raw_machine_values_inside_a_frame_are_leads(self):
        self.open("/leaks.html")
        self.assertEqual(self.probe(), "none")  # the shell document holds none of it
        hits = self.probe(session.FRAME.format(0))
        for want in (
            "raw timestamp: 2026-11-15T14:30:00Z",
            "internal name: IN_PROGRESS",
            "over 100%: 800%",
            "no accessible name: <button>",
        ):
            self.assertIn(want, hits)

    def test_a_percentage_over_100_is_a_lead(self):
        self.open("/dashboard.html#/signals")
        self.type_in("getByRole('searchbox', { name: 'Filter signals' })", "Signal 10")
        self.pw("click", "getByRole('link', { name: 'Summary' })")
        self.assertIn("over 100%: Active: 8 (800%)", self.probe())

    def test_a_percentage_is_read_whole_with_its_decimals(self):  # issue #235
        self.open("/form.html")
        texts = ("Error rate 0.125%", "Battery 2.500%", "Load 100.5%", "Load 250%", "Share 99,5%", "Growth 1,250%")
        self.js(f"document.body.innerHTML = {json.dumps(''.join(f'<p>{t}</p>' for t in texts))}")
        hits = [h for h in json.loads(self.js(f"JSON.stringify({probe.BROKEN_JS})")) if h.startswith("over 100%")]
        self.assertEqual(hits, ["over 100%: Load 100.5%", "over 100%: Load 250%", "over 100%: Growth 1,250%"])


class PageProbe(BrowserBase):
    """`qa-mem probe <kind>` on the fixture pages: the planted bugs it must catch, the frames it reads by itself."""

    def probe(self, *args):
        code, out, err = cli("probe", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_broken_reads_the_shown_frame_by_itself(self):
        self.open("/leaks.html")  # the shell document holds none of it: the job list is in its iframe
        res = self.probe("broken")
        self.assertEqual(res["frames"], 1)
        hits = " | ".join(res["hits"])
        for want in (
            "raw timestamp: 2026-11-15T14:30:00Z",
            "internal name: IN_PROGRESS",
            "over 100%: 800%",
            "no accessible name: <button>",
        ):
            self.assertIn(want, hits)
        self.assertTrue(all(h.startswith("in frame ") for h in res["hits"]), res["hits"])

    def test_page_start_prints_what_the_probe_found_in_the_frame(self):
        code, out, err = cli("page-start", self.base + "/leaks.html")
        self.assertEqual(code, 0, err)
        hits = " | ".join(json.loads(out)["broken"])
        for want in ("raw timestamp: 2026-11-15T14:30:00Z", "internal name: IN_PROGRESS", "over 100%: 800%"):
            self.assertIn(want, hits)

    def test_broken_catches_a_failed_layer_shown_as_zero(self):
        self.open("/map.html")
        self.pw("select", "#layer", "closures")  # its data call answers 404; the page says "0 closures shown"
        self.assertIn("zero count (see the request behind it): 0 closures shown", self.probe("broken")["hits"])

    def test_broken_catches_a_percentage_over_100(self):
        self.open("/dashboard.html#/signals")
        self.type_in("getByRole('searchbox', { name: 'Filter signals' })", "Signal 10")
        self.pw("click", "getByRole('link', { name: 'Summary' })")
        self.assertIn("over 100%: Active: 8 (800%)", self.probe("broken")["hits"])

    def test_a_hidden_module_frame_is_not_read(self):
        self.open("/console/schedules")  # four iframes: two hidden modules, the shown one, a 0x0 session frame
        self.assertEqual(self.probe("broken")["frames"], 1)

    def test_narrow_and_dark_put_the_window_back(self):
        self.open("/form.html")
        size = self.js("innerWidth + 'x' + innerHeight")
        res = self.probe("narrow")
        self.assertEqual((res["size"], res["restored"]), ("390x844", size))
        self.assertEqual(self.js("innerWidth + 'x' + innerHeight"), size)
        res = self.probe("dark")
        self.assertTrue(res["ignores_dark_mode"], res)  # the fixture has no dark theme
        self.assertEqual(self.js("matchMedia('(prefers-color-scheme: dark)').matches"), "false")

    def test_map_lists_links_and_states(self):
        self.open("/map.html")
        res = self.probe("map")
        self.assertIn(["/form.html", "Speed zone"], res["links"])

    def test_rows_and_canary_read_what_is_shown(self):
        self.open("/grid.html")
        rows = "[['C', 44], ['A', 0], ['B', 22]].map(([t, y]) => `<p class=vrow style='position:absolute;top:${y}px'>${t}</p>`)"
        self.js(
            f"document.body.insertAdjacentHTML('beforeend', `<div style='position:relative'>${{{rows}.join('')}}</div>`)"
        )
        self.assertEqual(self.probe("rows", ".vrow")["rows"], ["A", "B", "C"])
        self.js("document.body.insertAdjacentHTML('beforeend', '<p>qa-sdet-canary <b>b</b></p>')")
        self.assertEqual(self.probe("canary", "qa-sdet-canary")["found"][0]["injected"], 1)

    def test_rows_leave_out_the_rows_a_filter_hid(self):  # issue #234: a hidden row's top is 0, so it came first
        self.open("/grid.html")
        self.js(
            "document.body.insertAdjacentHTML('beforeend', '<table style=\"margin-top:400px\"><tr class=frow><td>Bravo"
            '</td></tr><tr class=frow style="display:none"><td>Zulu (filtered out)</td></tr><tr class=frow><td>'
            "Charlie</td></tr></table>')"
        )
        self.assertEqual(self.probe("rows", ".frow")["rows"], ["Bravo", "Charlie"])

    def test_dark_reads_text_on_the_browsers_own_canvas(self):  # issue #243
        """A page that supports dark mode with `color-scheme: light dark` and no background of its own: the browser
        paints a dark canvas and light text, which is readable, and the page does not ignore dark mode."""
        self.open("/form.html")
        self.js("document.head.insertAdjacentHTML('beforeend', '<meta name=color-scheme content=\"light dark\">')")
        count = "document.getElementsByTagName('*').length"
        before = self.js(count)
        res = self.probe("dark")
        self.assertEqual((res["dark"]["faint"], res["light"]["faint"]), ([], []), res)
        self.assertFalse(res["ignores_dark_mode"], res)
        self.assertNotEqual(res["dark"]["background"], "rgb(255, 255, 255)", res)
        self.assertEqual(self.js(count), before)  # the canvas is read from an element that is gone again

    def test_keyboard_leaves_out_the_controls_of_a_closed_disclosure(self):  # issue #242: Tab rightly skips them
        self.open("/form.html")
        self.js(
            "document.body.innerHTML = '<button>Search</button><details><summary>More filters</summary>"
            '<a href="/x">Inner link</a><button>Inner</button></details><button>Apply</button>\''
        )
        res = self.probe("keyboard")
        self.assertTrue(res["wrapped"], res)
        self.assertEqual(res["unreachable"], [], res)

    def test_keyboard_finds_the_missing_focus_ring_and_the_control_tab_never_reaches(self):
        """interact.html: Archive lane hides its focus ring (outline: none); Refresh is a clickable span Tab skips. The
        walk wraps, Shift+Tab retraces it, and the page is left as it was (no value typed, nothing pressed)."""
        self.open("/interact.html")
        res = self.probe("keyboard")
        self.assertTrue(res["wrapped"], res)
        self.assertEqual((res["in_modal"], res["traps"], res["escaped_modal"]), (False, [], []), res)
        for stop in ('input "Device name"', 'button "Lane help"', 'button "Archive lane"', 'button "Open filters"'):
            self.assertIn(stop, res["stops"])
        self.assertLess(res["stops"].index('input "Device name"'), res["stops"].index('button "Open filters"'))
        self.assertEqual(res["no_focus_ring"], ['button "Archive lane"'], res)
        self.assertEqual(res["unreachable"], ['span "Refresh"'], res)
        self.assertEqual(res["reverse_mismatch"], [], res)
        state = (
            "(el => JSON.stringify([el('name').value, / input/.test(el('name-log').textContent), el('refreshed')"
            ".textContent, el('exported').textContent]))(id => document.getElementById(id))"
        )
        self.assertEqual(json.loads(self.js(state)), ["", False, "", ""])  # Tab only moved the focus

    def test_keyboard_follows_the_focus_into_the_shown_frame(self):
        self.open("/console/preferences")
        res = self.probe("keyboard")
        framed = [s for s in res["stops"] if s.startswith("in frame locator('#prefs').contentFrame().: ")]
        self.assertIn("in frame locator('#prefs').contentFrame().: select \"Time zone\"", framed, res)
        self.assertTrue(any(not s.startswith("in frame") for s in res["stops"]), res)  # the shell's own links
        self.assertEqual((res["traps"], res["reverse_mismatch"]), ([], []), res)

    def test_keyboard_finds_a_field_that_keeps_the_focus(self):
        self.open("/interact.html?trap")
        res = self.probe("keyboard")
        self.assertEqual(res["traps"], ['input "Code": Tab keeps the focus here, Shift+Tab too'], res)
        self.assertFalse(res["wrapped"])

    def test_keyboard_holds_a_modal_to_its_dialog(self):
        """A native modal dialog keeps the focus; a dialog that only says aria-modal lets it out to the page."""
        self.open("/interact.html")
        self.pw("click", "getByRole('button', { name: 'Open settings' })")
        res = self.probe("keyboard")
        self.assertEqual((res["in_modal"], res["dialog"], res["escaped_modal"]), (True, 'dialog "Settings"', []), res)
        self.assertEqual(set(res["stops"]), {'input "Refresh every"', 'button "Close"'}, res)
        self.pw("press", "Escape")
        self.pw("click", "getByRole('button', { name: 'Open filters' })")
        res = self.probe("keyboard")
        self.assertEqual(res["dialog"], 'div[role=dialog] "Filters"', res)
        self.assertIn('input "Device name"', res["escaped_modal"])
        self.assertNotIn('button "Close filters"', res["escaped_modal"])
        self.js("document.getElementById('lane-filter').focus()")
        self.pw("press", "Escape")  # planted: it closes the dialog and leaves the focus nowhere, not on its opener
        shown = "[document.getElementById('filters').hidden, document.activeElement.tagName].join()"
        self.assertEqual(self.js(shown), "true,BODY")


class ApiProbe(BrowserBase):
    """`qa-mem api-probe` against the fixture's API on another origin (localhost, not 127.0.0.1)."""

    def setUp(self):
        super().setUp()
        cfg = json.loads(core.CONFIG.read_text())
        self.config(**{**cfg, "allowedHosts": ["127.0.0.1", "localhost"]})
        self.api = self.base.replace("127.0.0.1", "localhost") + "/api/notes"

    def test_a_modules_api_is_read_from_inside_the_frame_its_host_serves(self):
        self.open("/remote.html")  # the shell is 127.0.0.1, its module frame localhost
        code, out, err = cli("api-probe", "GET", self.api)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["status"], 200)

    def test_a_cross_origin_request_no_frame_can_send_is_named_as_one(self):
        self.open("/notes.html")  # no frame: the page itself sends it, and the browser refuses
        code, out, err = cli("api-probe", "GET", self.api)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("to another host", err)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow not installed: make setup puts it in .venv")
class Images:
    """What an evidence image shows: `qa-mem evidence` run on the open page, and its colours read back."""

    RED, BROWSER_RED, BLUE = (224, 0, 0), (255, 0, 0), (0, 0, 255)  # Pillow's box, the browser's own (no Pillow)

    def shot(self, name, *args):
        png = self.run_dir / "evidence" / f"{name}.png"
        code, out, err = cli("evidence", str(png), *args, "--label", "Saved at 131; max is 130")
        return code, (json.loads(out) if out.strip() else None), err, png

    def block(self, img, color):
        """The bounding box of a block of one flat colour in the image."""
        hits = [
            (x, y) for x in range(0, img.width, 2) for y in range(0, img.height, 2) if img.getpixel((x, y)) == color
        ]
        self.assertTrue(hits, f"nothing of colour {color} in the image")
        return min(x for x, _ in hits), min(y for _, y in hits), max(x for x, _ in hits), max(y for _, y in hits)

    def boxed(self, img, box, red=None):
        """Whether a red band (Pillow's, or `red`) runs just outside the left and the right side of `box`."""
        x0, y0, x1, y1 = box
        row, red = (y0 + y1) // 2, red or self.RED
        return any(img.getpixel((x, row)) == red for x in range(x0 - 6, x0)) and any(
            img.getpixel((x, row)) == red for x in range(x1 + 1, x1 + 7)
        )

    def rgb(self, png):
        from PIL import Image

        with Image.open(png) as im:
            return im.convert("RGB")


class Evidence(Images, ScriptBase):
    """`qa-mem evidence` on a real page (and run-cases' images, evidence's too): where the red box lands in the image."""

    def test_the_box_lands_on_the_element_of_a_page_that_scrolls_smoothly(self):
        from PIL import Image

        self.open("/evidence.html")
        code, out, err, png = self.shot("BUG-1", "--selector", "#late")
        self.assertEqual((code, out["method"]), (0, "pillow"), err)
        img = Image.open(png).convert("RGB")
        self.assertTrue(self.boxed(img, self.block(img, (0, 0, 255))))

    def test_a_hidden_twin_is_passed_over_and_an_empty_element_saves_nothing(self):
        from PIL import Image

        self.open("/evidence.html")
        code, out, err, png = self.shot("BUG-2", "--selector", ".err")  # the first .err is hidden
        self.assertEqual((code, out["method"]), (0, "pillow"), err)
        img = Image.open(png).convert("RGB")
        self.assertTrue(self.boxed(img, self.block(img, (0, 204, 0))))
        code, out, err, png = self.shot("BUG-3", "--selector", "#empty")
        self.assertEqual((code, out, png.exists()), (1, None, False), err)
        self.assertIn("has no size on the page", err)

    def test_an_element_in_a_frame_of_another_origin_gets_the_box_and_no_browser_overlay(self):
        from PIL import Image

        self.open("/remote.html")
        self.pw("snapshot")
        saved = sorted((self.proj / ".playwright-cli").glob("page-*.yml"), key=lambda f: f.stat().st_mtime)[-1]
        ref = re.search(r'button "Save sign" \[ref=(f\d+e\d+)\]', saved.read_text()).group(1)
        code, out, err, png = self.shot("TC-1", "--ref", ref)
        self.assertEqual((code, out["method"]), (0, "pillow"), err)
        with Image.open(png) as raw_im:
            img = raw_im.convert("RGB")
        vh = json.loads(self.js("JSON.stringify(innerHeight)"))
        strip = img.height - vh  # top label strip shifts the viewport down
        # the button's place in the page: its frame's corner, from the shell, plus its box inside the frame
        fx, fy = json.loads(self.js(
            "(f => JSON.stringify([f.getBoundingClientRect().x + f.clientLeft, f.getBoundingClientRect().y + "
            "f.clientTop]))(document.getElementById('remote-signs'))"
        ))  # fmt: skip
        x, y, w, h = json.loads(self.js("el => JSON.stringify((r => [r.x, r.y, r.width, r.height])(el.getBoundingClientRect()))", ref))  # fmt: skip
        box = (round(fx + x), round(fy + y) + strip, round(fx + x + w) - 1, round(fy + y + h) - 1 + strip)
        self.assertTrue(self.boxed(img, box), box)
        browser_red = sum(
            img.getpixel((px, py)) == (255, 0, 0) for px in range(0, img.width, 2) for py in range(0, img.height, 2)
        )
        self.assertEqual(browser_red, 0)  # no outline of the browser's own highlight, so no tooltip under the element
        after = self.run_dir / "evidence" / "after.png"
        self.pw("screenshot", f"--filename={after}")
        with Image.open(after) as after_im:
            after_rgb = after_im.convert("RGB")
        self.assertFalse(any(after_rgb.getpixel((px, round(fy + y))) == self.RED for px in range(0, 400)))

    def test_nested_vertical_and_horizontal_scroll_boxes_target(self):
        from PIL import Image

        self.open("/evidence.html")
        code, out, err, png = self.shot("TC-10", "--selector", "#nested-cell")
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 1), err)
        with Image.open(png) as im:
            img = im.convert("RGB")
        self.assertTrue(self.boxed(img, self.block(img, (255, 128, 0))))

    def test_open_dropdown_is_preserved_without_scroll_dismiss(self):
        from PIL import Image

        self.open("/evidence.html")
        self.pw("click", "#menu-btn")
        code, out, err, png = self.shot("TC-11", "--selector", "#menu-pop")
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 1), err)
        with Image.open(png) as im:
            img = im.convert("RGB")
        self.assertTrue(self.boxed(img, self.block(img, (128, 0, 255))))

    def test_sticky_header_occlusion_auto_adjusts_and_permanent_occlusion_fails(self):
        from PIL import Image

        self.open("/evidence.html")
        self.js(
            "(() => { const b = document.getElementById('sticky-box'); "
            "b.scrollIntoView({block:'center', behavior:'instant'}); b.scrollTop = 305; })()"
        )
        code, out, err, png = self.shot("TC-12", "--selector", "#under-sticky")
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 1), err)
        with Image.open(png) as im:
            img = im.convert("RGB")
        self.assertTrue(self.boxed(img, self.block(img, (200, 160, 0))))
        # Permanently covered by an absolute overlay: must fail exit 1 and save nothing
        code, out, err, png = self.shot("TC-13", "--selector", "#trapped")
        self.assertEqual((code, out, png.exists()), (1, None, False), err)
        self.assertIn("occluded", err)

    def test_cross_origin_iframe_below_the_fold_scrolls_and_boxes_accurately(self):
        from PIL import Image

        self.open("/remote.html")
        self.js("document.getElementById('remote-signs').style.marginTop = '1400px'")
        loc = "locator('#remote-signs').contentFrame().getByRole('button', { name: 'Save sign' })"
        code, out, err, png = self.shot("TC-14", "--locator", loc)
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 1), err)
        fx, fy, fw, fh, vh = json.loads(
            self.js(
                "(f => { const r = f.getBoundingClientRect(); "
                "return JSON.stringify([r.left, r.top, r.width, r.height, innerHeight]); })"
                "(document.getElementById('remote-signs'))"
            )
        )
        self.assertTrue(0 <= fy < vh, (fy, vh))  # outer page scrolled the cross-origin iframe into view
        with Image.open(png) as im:
            img = im.convert("RGB")
        strip = img.height - round(vh)
        reds = [
            (px, py)
            for px in range(0, img.width, 2)
            for py in range(strip + 2, img.height, 2)
            if img.getpixel((px, py)) == self.RED
        ]
        self.assertTrue(reds, "expected red box pixels inside scrolled cross-origin iframe")
        rx0, ry0 = min(x for x, _ in reds), min(y for _, y in reds)
        rx1, ry1 = max(x for x, _ in reds), max(y for _, y in reds)
        self.assertGreaterEqual(rx0, round(fx) - 8)
        self.assertLessEqual(rx1, round(fx + fw) + 8)
        self.assertGreaterEqual(ry0, round(fy) + strip - 8)
        self.assertLessEqual(ry1, round(fy + fh) + strip + 8)

    def test_multi_box_no_box_and_raw_defect_originals(self):
        from PIL import Image

        self.open("/evidence.html")
        # Multi-region: two exterior red boxes
        code, out, err, png = self.shot("TC-15", "--selector", "#pair-a", "--selector", "#pair-b")
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 2), err)
        self.assertFalse((run_folder.raw(self.run_dir) / "TC-15.png").exists())  # TC-* does not auto-save raw
        with Image.open(png) as im:
            img = im.convert("RGB")
        self.assertTrue(self.boxed(img, self.block(img, (0, 170, 170))))
        self.assertTrue(self.boxed(img, self.block(img, (170, 0, 170))))

        # --no-box + --keep-raw: top label strip only, raw original saved without strip/boxes
        code, out, err, png = self.shot("TC-16", "--no-box", "--keep-raw")
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 0), err)
        raw_tc = run_folder.raw(self.run_dir) / "TC-16.png"
        self.assertTrue(raw_tc.is_file())
        with Image.open(png) as ann_im, Image.open(raw_tc) as raw_im:
            self.assertGreater(ann_im.height, raw_im.height)
            self.assertNotEqual(raw_im.convert("RGB").getpixel((5, 5)), self.RED)

        # BUG-*.png auto-saves unmodified raw copy before annotation
        code, out, err, png = self.shot("BUG-9", "--selector", "#pair-a")
        self.assertEqual((code, out["method"], out["boxes"]), (0, "pillow", 1), err)
        raw_bug = run_folder.raw(self.run_dir) / "BUG-9.png"
        self.assertTrue(raw_bug.is_file())
        self.assertEqual(out.get("raw_path"), str(raw_bug))
        with Image.open(png) as ann_im, Image.open(raw_bug) as raw_im:
            self.assertGreater(ann_im.height, raw_im.height)
            raw_rgb = raw_im.convert("RGB")
            self.assertNotEqual(raw_rgb.getpixel((5, 5)), self.RED)
            self.assertFalse(self.boxed(raw_rgb, self.block(raw_rgb, (0, 170, 170))))

    def test_a_target_in_a_shadow_root_is_boxed_by_its_locator_and_its_selector(self):
        """#70 C11: the hit test saw the shadow root's host over its own button ("occluded by my-widget"), and the
        selector's lookup (querySelectorAll) found no element inside it."""
        self.open("/shadow.html")
        for how in (("--locator", "getByRole('button', { name: 'Save' })"), ("--selector", "#save")):
            with self.subTest(how[0]):
                code, out, err, png = self.shot("TC-1", *how)
                self.assertEqual((code, out and out["boxes"]), (0, 1), err)
                img = self.rgb(png)
                self.assertTrue(self.boxed(img, self.block(img, self.BLUE)))

    def test_an_opacity_zero_checkbox_drawn_by_its_label_is_boxed(self):
        """#70 C12: a component library's native checkbox, opacity 0 over the box it draws, has a size and Playwright
        reads it as shown; it was refused as "has no size on the page"."""
        self.open("/shadow.html")
        code, out, err, _ = self.shot("TC-2", "--locator", "getByRole('checkbox', { name: 'Agree' })")
        self.assertEqual((code, out and out["boxes"]), (0, 1), err)

    def test_a_selector_found_only_in_a_padded_frame_is_boxed_where_it_shows_with_and_without_pillow(self):
        """#70 C6, C17: without Pillow the browser's outline followed `playwright-cli highlight` on the top page and
        missed a frame's element; the iframe's padding was left out of the frame's place. The hidden iframe's twin is
        passed over."""
        from qa_sdet import evidence

        self.open("/frames.html")
        code, out, err, png = self.shot("TC-3", "--selector", "#msg")
        self.assertEqual((code, out and out["method"]), (0, "pillow"), err)
        img = self.rgb(png)
        self.assertTrue(self.boxed(img, self.block(img, self.BLUE)))
        self.js("document.getElementById('old').remove()")
        with (
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(evidence, "annotate", return_value=False),  # any red is the browser's
        ):
            code, out, err, png = self.shot("TC-4", "--selector", "#msg")
        self.assertEqual((code, out and out["method"]), (0, "highlight"), err)
        img = self.rgb(png)
        self.assertTrue(self.boxed(img, self.block(img, self.BLUE), self.BROWSER_RED))

    def test_a_selector_with_several_shown_matches_is_refused_with_their_count(self):
        """#70 decision 6: three shown `.error`s were boxed by the first, as --locator's strict mode refuses."""
        self.open("/frames.html")
        code, out, err, png = self.shot("TC-5", "--selector", ".error")
        self.assertEqual((code, out, png.exists()), (1, None, False), err)
        self.assertIn("matches 3 shown elements", err)

    def test_a_locator_only_the_tool_reads_is_boxed_in_its_frames_place_and_a_hidden_one_is_not(self):
        """#70 C2, C3: a frameLocator() box was read in the frame's own pixels; a display:none element was read as a
        1x1 box at the page's corner."""
        from qa_sdet import evidence

        self.open("/frames.html")
        png = self.run_dir / "evidence" / "TC-6.png"
        target = evidence.locator_target("frameLocator('#cur').getByText(/Saved at/)")
        self.assertIsNone(target["value"])  # the page script can't build it: the tool's own read
        taken = evidence.capture(evidence.Shot(png=png, label="Saved at 131 in the module", pillow=True), [target], 30)
        self.assertEqual((taken.error, taken.boxes), ("", 1))
        img = self.rgb(png)
        self.assertTrue(self.boxed(img, self.block(img, self.BLUE)))
        self.open("/evidence.html")  # its first .err is hidden
        hidden = evidence.locator_target("getByText(/An earlier error/)")
        taken = evidence.capture(
            evidence.Shot(png=png.with_name("TC-7.png"), label="An earlier error shown", pillow=True), [hidden], 30
        )
        self.assertIn("has no size on the page", taken.error)

    def test_the_box_lands_on_a_frames_element_when_the_page_is_zoomed_or_the_frame_scaled(self):
        """#246: the box was moved by the frame's place but kept the frame's own pixels: with the page zoomed around the
        iframe, or the iframe scaled, it missed the element. Both the page script's lookup and the tool's own read
        (a locator only it reads, #247: looked for in the brief's frame) box it where it shows."""
        from qa_sdet import evidence

        frames = [["locator('#cur').contentFrame().", [["css", "#cur"], ["frame"]]]]
        for n, style in enumerate(("document.documentElement.style.zoom = '0.8'",
                                   "Object.assign(document.getElementById('cur').style, {transform: 'scale(0.5)', "
                                   "transformOrigin: '0 0'})")):  # fmt: skip
            with self.subTest(style=style):
                self.open("/frames.html")
                self.js(f"(() => {{ {style}; document.getElementById('old').remove(); }})()")
                code, out, err, png = self.shot(
                    f"TC-{20 + n}", "--locator", "locator('#cur').contentFrame().locator('#msg')"
                )
                self.assertEqual((code, out and out["boxes"]), (0, 1), err)
                img = self.rgb(png)
                self.assertTrue(self.boxed(img, self.block(img, self.BLUE)))
                shot = evidence.Shot(
                    png=png.with_name(f"TC-{30 + n}.png"), label="Saved at 131 in the module", pillow=True
                )
                taken = evidence.capture(shot, [evidence.locator_target("getByText(/Saved at/)")], 30, frames=frames)
                self.assertEqual((taken.error, taken.boxes), ("", 1))
                img = self.rgb(shot.png)
                self.assertTrue(self.boxed(img, self.block(img, self.BLUE)))

    def test_a_box_read_while_a_panel_slides_in_is_read_again_where_it_ends(self):
        """#70 C7: animations: 'disabled' ran the 1500 ms transition to its end for the screenshot, so the box read
        before it was about 170 px from the button. Read again after the screenshot, the image is taken again."""
        slug = self.dispatch("/slide.html?ms=1500")
        self.open("/slide.html?ms=1500")
        script = {
            "TC-1": [
                ["click", 'getByRole("button", { name: "Open settings" })'],
                {"capture": "panel", "target": 'getByRole("button", { name: "Apply" })', "label": "Settings panel shows Apply"},
                FAILS,
            ]
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertNotIn("image_error", out, out)
        img = self.rgb(self.run_dir / "evidence/TC-1-panel.png")
        self.assertTrue(self.boxed(img, self.block(img, self.BLUE)), out)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow reads the images: make setup puts it in .venv")
class FullViewport(Images, BrowserBase):
    """#73 A1 on full.html: an element as big as the viewport (a full-screen modal) had its band drawn just outside
    it, off the image: no red anywhere, yet an Annotated image. The band goes just inside the edge it would leave."""

    def red_on_the_page(self, png, red):
        img = self.rgb(png)
        top = img.height - int(self.js("innerHeight"))  # Pillow's label strip above the page (none: 0)
        return [(x, y) for y in range(top, img.height) for x in range(img.width) if img.getpixel((x, y)) == red]

    def test_a_whole_viewport_element_is_banded_inside_its_edge_with_pillow(self):
        self.open("/full.html")
        code, out, err, png = self.shot("TC-1", "--selector", "#full")
        self.assertEqual((code, out and out["method"]), (0, "pillow"), err)
        red = self.red_on_the_page(png, self.RED)
        self.assertTrue(red, f"no red on the page part of the image: {out}")
        self.assertTrue({x for x, _ in red} >= {2, 1277}, "a band inside the left and the right edge")

    def test_a_whole_viewport_element_is_banded_inside_its_edge_without_pillow(self):
        from qa_sdet import evidence

        self.open("/full.html")
        with (
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(evidence, "annotate", return_value=False),  # any red is the browser's
        ):
            code, out, err, png = self.shot("TC-2", "--selector", "#full")
        self.assertEqual((code, out and out["method"]), (0, "highlight"), err)
        red = self.red_on_the_page(png, self.BROWSER_RED)
        self.assertTrue(red, f"no browser outline in the image: {out}")
        img = self.rgb(png)
        self.assertEqual(img.getpixel((0, 360)), (255, 255, 255))  # its white edge, then the band
        self.assertEqual(img.getpixel((2, 360)), self.BROWSER_RED)


class ConsoleCard(BrowserBase):
    """#73 A11: `console-card` after the page moved from console-a.html to console-b.html listed page A's error too
    (`console error --all`: every error since the session began)."""

    def test_the_card_holds_only_the_current_pages_errors(self):
        from qa_sdet import console_card, evidence

        self.open("/console-a.html")
        self.pw("goto", self.base + "/console-b.html")
        png = self.run_dir / "evidence/BUG-1-console.png"
        with mock.patch.object(console_card, "_draw_card", wraps=console_card._draw_card) as card:
            code, out, err = cli("console-card", str(png))
        self.assertEqual(code, 0, err)
        text = " | ".join(t for _, t in card.call_args.args[1])
        self.assertIn("from B", text)
        self.assertNotIn("from A", text)
        if json.loads(out)["made"]:
            self.assertIs(evidence.png_annotated(png), True)


class Recipes(BrowserBase):
    """The tips file's recipes, run word for word on the fixture pages they are for."""

    def recipe(self, title, index=0, **fill):
        """The output of the last command of the index-th recipe under `## <title>`, its placeholders filled in; its
        commands joined by `;` or `&&` each run (a failed one fails the test)."""
        section = (ROOT / "references/playwright-cli-tips.md").read_text().split(f"## {title}")[1].split("\n## ")[0]
        cmd = [x for block in section.split("```")[1::2] for x in block.strip().splitlines()][index]
        for mark, value in fill.items():
            cmd = cmd.replace(f"<{mark}>", value)
        words, out = shlex.shlex(cmd, posix=True, punctuation_chars=";&"), ""
        words.whitespace_split = True
        argv = []
        for w in [*words, ";"]:
            if w not in (";", "&&"):
                argv.append(w)
                continue
            self.assertEqual(argv[:2], ["playwright-cli", "-s=qa"], cmd)
            out, argv = self.pw(*argv[2:]), []
        return out

    @unittest.skipUnless(glob.glob(os.path.join(PW_CACHE, "ffmpeg-*")), "a video needs Playwright's ffmpeg")
    def test_the_bug_video_recipe_films_in_one_call(self):
        """Runs the 60 fps visible-cursor Bug Video recipe (reload, recording-start, video-start --size 1280x800
        --fps 60, video-show-actions --duration 800 --point-style ..., repro steps + 1.5 s defect hold, stop line)
        and verifies overlays are hidden cleanly before a subsequent static evidence screenshot."""
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = PW_CACHE  # read only: its ffmpeg (the sandbox restores the env)
        self.open("/form.html")
        self.recipe("Bug video", 0, out=str(self.run_dir), n="1")
        self.type_in("getByLabel('Zone name')", "qa-sdet-zone")
        self.type_in("getByLabel('Speed limit (km/h)')", "131")
        self.pw("click", "getByRole('button', { name: 'Save' })")
        time.sleep(1.5)
        self.assertIn("Recorded actions", self.recipe("Bug video", 1))
        self.assertGreater((self.run_dir / "evidence/BUG-1.webm").stat().st_size, 0)
        png = self.run_dir / "evidence/BUG-1.png"
        code, _, err = cli("evidence", str(png), "--selector", "#msg", "--label", "Saved at 131; max is 130")
        self.assertEqual(code, 0, err)
        self.assertTrue(png.is_file() and png.stat().st_size > 0)

    def test_typing_key_by_key_shows_what_fill_hides(self):
        self.open("/timefield.html")
        self.pw("click", "getByRole('button', { name: 'Edit schedule' })")
        shown = self.recipe(
            "Type key by key", **{"locator of the first part": "getByLabel('Hours')", "css of the parts": "#time input"}
        )
        self.assertEqual(session.unwrap_raw(shown), ":30")  # the hour typed first is gone

    def test_a_count_is_read_once_it_stops_changing(self):
        self.open("/grid.html")
        self.assertEqual(
            session.unwrap_raw(self.recipe("Settled, not just loaded", **{"css of the count": "#range"})),
            "Showing 1-20 of 65",
        )

    def test_rows_are_read_in_the_order_shown_not_the_order_made(self):
        """Found live: a sort was reported as broken from the order of a grid's row elements. A grid that draws only
        the rows in view moves them around: their place on screen is the order the user sees."""
        self.open("/grid.html")
        rows = "[['C', 44], ['A', 0], ['B', 22]].map(([t, y]) => `<p class=vrow style='position:absolute;top:${y}px'>${t}</p>`)"
        self.js(
            f"document.body.insertAdjacentHTML('beforeend', `<div style='position:relative'>${{{rows}.join('')}}</div>`)"
        )
        self.assertEqual(self.js("[...document.querySelectorAll('.vrow')].map(r => r.textContent).join('')"), "CAB")
        self.js("document.body.insertAdjacentHTML('beforeend', '<p class=vrow style=\"display:none\">Z</p>')")  # #234
        shown = self.recipe("A grid that draws only the rows in view", 1, **{"css of a row": ".vrow"})  # by hand
        self.assertEqual(json.loads(session.unwrap_raw(shown)), ["A", "B", "C"])
        code, out, err = cli("probe", "rows", ".vrow")  # the recipe's first line
        self.assertEqual((code, json.loads(out)["rows"]), (0, ["A", "B", "C"]), err)

    def test_the_wait_recipe_returns_what_appeared(self):
        self.open("/form.html")
        self.type_in("getByLabel('Zone name')", "qa-sdet-zone")
        fill = {"locator": "getByRole('button', { name: 'Save' })", "css of what appears": "#msg"}
        shown = session.unwrap_raw(self.recipe("Settled, not just loaded", 1, **fill))
        self.assertEqual(shown, 'Saved zone "qa-sdet-zone" at 0 km/h')

    def test_a_popup_tab_is_read_and_closed(self):
        self.open("/export.html")
        self.pw("click", "getByRole('button', { name: 'Open daily report' })")
        self.assertIn(
            "Daily report | about:blank | Daily report", session.unwrap_raw(self.recipe("Second tab or popup"))
        )
        self.assertIn("- 0: (current) [Reports]", self.recipe("Second tab or popup", 1))
        self.assertNotIn("- 1:", self.pw("tab-list"))


class ExplorerArtifacts(BrowserBase):
    """End-to-end explorer permissions and media persistence: every command passes hooks/pretooluse.py as
    qa-sdet:qa-explorer with permissionDecision == 'allow' before running against the live fixture app."""

    PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

    def test_explorer_creates_evidence_dir_captures_media_and_blocks_violations(self):
        proj_path = self.proj.resolve()
        proj = str(proj_path)
        fresh = proj_path / "qa-out" / "runs" / "explorer-artifacts"
        fresh.mkdir(parents=True, exist_ok=True)
        self.assertFalse((fresh / "evidence").exists())
        (proj_path / "qa-out" / ".active").write_text(
            json.dumps({"expires": time.time() + 3600, "run_dir": str(fresh), "slug": "form", "mode": "explore"}),
            encoding="utf-8",
        )
        hook_env = {
            **os.environ,
            "QA_SDET_CONFIG": str(core.CONFIG),
            "QA_SDET_DATA": str(core.DATA_DIR),
            "CLAUDE_PROJECT_DIR": proj,
        }
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = PW_CACHE  # read by the browser daemon when self.open starts it
        self.open("/form.html")
        exec_env = {
            **session.pw_env(),
            "QA_SDET_CONFIG": str(core.CONFIG),
            "QA_SDET_DATA": str(core.DATA_DIR),
            "CLAUDE_PROJECT_DIR": proj,
            "PLAYWRIGHT_BROWSERS_PATH": PW_CACHE,
            "PATH": f"{ROOT / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
        }

        def pretool(cmd):
            payload = {
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
                "cwd": proj,
                "agent_type": "qa-sdet:qa-explorer",
            }
            r = subprocess.run(
                [sys.executable, str(ROOT / "hooks/pretooluse.py")],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=hook_env,
                timeout=15,
                check=True,
            )
            return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else None

        def run_allowed(cmd):
            self.assertEqual(pretool(cmd), "allow", cmd)
            r = subprocess.run(["bash", "-c", cmd], cwd=proj, env=exec_env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f"{cmd}\nstdout: {r.stdout}\nstderr: {r.stderr}")
            return r.stdout

        run_allowed(f"mkdir -p '{fresh}/evidence'")
        self.assertTrue((fresh / "evidence").is_dir())

        bug1 = fresh / "evidence" / "BUG-1.png"
        run_allowed(f"qa-mem evidence '{bug1}' --selector 'h1' --label 'Speed zone form heading shown'")
        self.assertTrue(bug1.is_file() and bug1.read_bytes().startswith(self.PNG_MAGIC))

        tc1 = fresh / "evidence" / "TC-1.png"
        run_allowed(f"playwright-cli -s=qa screenshot --filename='{tc1}'")
        self.assertTrue(tc1.is_file() and tc1.read_bytes().startswith(self.PNG_MAGIC))

        vid = fresh / "evidence" / "BUG-1.webm"
        start_vid, stop_vid = f"playwright-cli -s=qa video-start '{vid}'", "playwright-cli -s=qa video-stop"
        if glob.glob(os.path.join(PW_CACHE, "ffmpeg-*")):
            run_allowed(start_vid)
            self.type_in("getByLabel('Speed limit (km/h)')", "131")
            run_allowed(stop_vid)
            self.assertTrue(vid.is_file() and vid.stat().st_size > 0)
        else:
            self.assertEqual(pretool(start_vid), "allow")
            self.assertEqual(pretool(stop_vid), "allow")

        pw_dir = proj_path / ".playwright-cli"
        before = set(pw_dir.glob("*.png")) if pw_dir.is_dir() else set()
        shot_out = run_allowed("playwright-cli -s=qa screenshot")
        after = set(pw_dir.glob("*.png")) if pw_dir.is_dir() else set()
        created = sorted(after - before, key=lambda p: p.stat().st_mtime)
        if not created:
            found = re.search(r"(\.playwright-cli/[^\s)'\"]+\.png)", shot_out)
            self.assertTrue(found, shot_out)
            created = [proj_path / found.group(1)]
        captured = created[-1]
        bug2 = fresh / "evidence" / "BUG-2.png"
        run_allowed(f"mv '{captured.relative_to(proj_path).as_posix()}' '{bug2}'")
        self.assertTrue(bug2.is_file() and bug2.read_bytes().startswith(self.PNG_MAGIC))
        self.assertFalse(captured.exists())

        for forbidden in (
            f"playwright-cli -s=qa video-start '{fresh}/.data/plan.json'",
            "playwright-cli -s=qa upload ~/.ssh/id_rsa",
            f"echo '{{}}' > '{fresh}/.data/run-form.json'",
        ):
            self.assertEqual(pretool(forbidden), "deny", forbidden)


if __name__ == "__main__":
    unittest.main()
