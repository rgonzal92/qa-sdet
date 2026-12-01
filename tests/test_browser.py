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
import threading
import unittest
from unittest import mock

from support import ROOT, Base, cli, load_hook

from qa_sdet import core, crawl, doctor, probe, session, signals

serve = load_hook("fixture_serve", ROOT / "tests/fixture/serve.py")
# a system browser: Playwright's own builds live under the real HOME, which the sandbox replaces
BROWSER = next((b for b, (ok, _) in doctor.installed_browsers(("chrome", "msedge")).items() if ok), None)
FRAME = crawl.FRAME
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
        del os.environ[session.CLIENT_ENV]  # the real thing: playwright-cli's client started directly, as a run does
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
        ok, out = crawl.pw(list(args), 60)
        self.assertTrue(ok, out)
        return out

    def js(self, script, target=None):
        return session.unwrap_raw(self.pw("--raw", "eval", script, *([target] if target else [])))


class PlaywrightCli(BrowserBase):
    """What qa-sdet relies on playwright-cli to do. One of these failing after an upgrade names the code to revisit."""

    def test_page_start_reads_the_build_in_the_sandboxed_profile(self):
        self.assertEqual(self.open("/index.html")["build"], "1.0.0")
        self.assertIn(str(self.t), self.pw("list"))  # the profile is the sandbox's, never the real one

    def test_commands_start_the_client_directly_and_answer_as_playwright_cli_does(self):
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

    def test_a_shell_version_and_a_module_version_make_one_build(self):
        sources = [{"type": "selector", "value": "#build"}, {"type": "url", "value": "/modules/version.txt"}]
        self.config(**{**json.loads(core.CONFIG.read_text()), "buildSource": sources})
        one_eval = mock.patch.object(session, "_read_build", side_effect=AssertionError("read source by source"))
        with one_eval:  # page-start reads both in its sign-in check's eval
            self.assertEqual(self.open("/console/schedules")["build"], "1.0.0+schedules-1.0")

    def test_a_response_body_is_printed_alone(self):  # the explorer pipes it into `qa-mem body-check`
        self.open("/gql.html")
        calls = [x for x in self.pw("requests", "--all").splitlines() if "/graphql" in x]
        self.assertEqual(len(calls), 4, calls)
        bodies = [json.loads(self.pw("response-body", x.split(".")[0].strip())) for x in calls]
        self.assertIn({"errors": [{"message": "Not allowed to read zones"}], "data": None}, bodies)
        sent = json.loads(self.pw("--raw", "request-body", calls[0].split(".")[0].strip()))
        self.assertIn("operationName", sent)
        ok, out = crawl.pw(["--raw", "response-body", "9999"], 60)  # a request the browser doesn't hold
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
        ok, out = crawl.pw(["--raw", "eval", "el => 1", FRAME.format(1)], 60)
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
        next page-start opens its page in a fresh tab of it and closes the others."""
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

    def test_session_check_keep_open_hands_its_browser_to_the_first_page_start(self):
        self.assertEqual(cli("session-check", "--keep-open")[0], 0)
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.assertEqual(self.open("/form.html")["status"], "ok")
        cold.assert_not_called()

    def test_a_recording_left_running_means_a_cold_start(self):
        self.open("/index.html")
        self.pw("recording-start")
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.assertEqual(self.open("/form.html")["status"], "ok")
        cold.assert_called_once()
        self.assertEqual(self.js("location.pathname"), "/form.html")

    def test_the_crawls_browser_is_not_reused(self):
        """The crawl opens with no wait after an action (settle 0): the explorer's clicks need the default 500 ms."""
        cfg, hosts = session.qa_config("test")
        self.assertEqual(session.start_at(cfg, hosts, self.base + "/index.html", settle=0)["status"], "ok")
        with mock.patch.object(session, "browser_open", wraps=session.browser_open) as cold:
            self.open("/form.html")
        self.assertEqual(cold.call_args.kwargs, {"settle": None})

    def test_role_locators_match_as_the_crawl_assumes(self):
        self.open("/spa.html")
        tag = "el => el.tagName"
        self.assertEqual(self.js(tag, "getByRole('searchbox', { name: 'Find a device' })"), "INPUT")
        self.assertEqual(self.js(tag, '[data-qa-item="close-btn"]'), "BUTTON")
        for missing in ("getByRole('textbox')", "getByRole('button', { name: 'Ghost' })", "getByTestId('close-btn')"):
            ok, out = crawl.pw(["--raw", "eval", tag, missing], 60)
            self.assertEqual((ok, "does not match any elements" in out), (False, True), missing)


class Crawl(BrowserBase):
    """`qa-mem crawl` and `qa-mem discover` on the fixture's shell: three module iframes stay mounted, one is shown."""

    SHELL = (
        ("/console/schedules", "route", "Schedules", "module schedules at /modules/schedules.html"),
        ("/console/preferences", "route", "Preferences", "module preferences at /modules/preferences.html"),
        ("/console/schedules", "locator", "Shell preview", "getByRole('button', { name: 'Preview' })"),
        ("/modules/schedules.html", "locator", "Preview", "getByRole('button', { name: 'Preview' })"),
        ("/modules/schedules.html", "locator", "Save schedule", "getByTestId('schedule-save')"),
        ("/modules/schedules.html", "locator", "Archived tab", "getByRole('tab', { name: 'Archived' })"),
        ("/modules/schedules.html", "locator", "Sign save", "getByTestId('sign-save')"),  # the hidden Signs module's
        ("/modules/schedules.html", "locator", "Signs link", "getByRole('link', { name: 'Signs' })"),  # the shell's
        ("/modules/preferences.html", "locator", "Time zone", "getByLabel('Time zone')"),
        ("/modules/preferences.html", "locator", "UTC", "getByRole('option', { name: 'UTC' })"),
    )

    def codemap(self, *rows):
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/x.tsx", "/repo", "frontend", "t", "s") for r in rows],
            )
        con.close()

    def crawl(self, *routes):
        """{route: the names of its confirmed locators} of a crawl of `routes`."""
        code, _, err = cli("crawl", str(self.run_dir), *routes)
        self.assertEqual(code, 0, err)
        run = json.loads((self.run_dir / ".data/run-init-crawl.json").read_text())
        self.assertEqual(run["status"], "COMPLETED", run["notes"])
        self.assertNotIn("failed", run["notes"])
        return {p["route"]: sorted(x["name"] for x in p["locators"]) for p in run["pages"]}

    def test_a_shell_route_confirms_what_its_shown_module_holds(self):
        self.codemap(*self.SHELL)
        found = self.crawl("/console/schedules", "/console/preferences")
        # not the hidden module's test id, not the shell's own link; each Preview button in its own document
        self.assertEqual(found["/console/schedules"], ["Archived tab", "Preview", "Save schedule", "Shell preview"])
        self.assertEqual(found["/console/preferences"], ["Time zone", "UTC"])  # an option of a closed select counts

    def test_what_a_crawl_saves_acts_as_written(self):
        """A locator confirmed in the module's frame is saved with that frame in front: playwright-cli takes it as
        written and lands in the module. One of the shell's own stays in the shell."""
        self.codemap(*self.SHELL, ("/modules/schedules.html", "locator", "Search box", '[name="q"]'))
        self.crawl("/console/schedules")
        run = json.loads((self.run_dir / ".data/run-init-crawl.json").read_text())
        saved = {x["name"]: x["locator"] for x in run["pages"][0]["locators"]}
        frame = "locator('iframe:visible').nth(0).contentFrame()."
        self.assertEqual(saved["Save schedule"], f"{frame}getByTestId('schedule-save')")
        self.assertEqual(saved["Search box"], f"{frame}locator('[name=\"q\"]')")
        self.assertEqual(saved["Shell preview"], "getByRole('button', { name: 'Preview' })")
        self.open("/console/schedules")
        where = {name: self.js("el => el.ownerDocument.location.pathname", loc) for name, loc in saved.items()}
        self.assertEqual(where.pop("Shell preview"), "/console/schedules")
        self.assertEqual(set(where.values()), {"/modules/schedules.html"}, where)

    def test_the_page_check_counts_what_more_than_one_element_matches(self):
        self.open("/console/schedules")
        specs = [["css", "iframe"], ["role", "link", None, False], ["css", "#build"], ["testid", "nope"]]
        specs.append(["role", "button", "Preview", False])  # the shell's own: the module's is in another document
        (found, invalid, _, many), err = crawl._check(list(range(len(specs))), specs)
        self.assertEqual((found, invalid, many), ({0, 1, 2, 4}, set(), {0, 1}), err)
        self.open("/console/preferences")
        specs = [["label", "Time zone", False], ["role", "option", None, False]]
        (found, _, _, many), err = crawl._check([0, 1], specs, FRAME.format(0))
        self.assertEqual((found, many), ({0, 1}, {1}), err)  # a labelled control is one match; the options are several

    def test_the_page_check_reads_texts_titles_placeholders_and_test_id_patterns(self):
        self.open("/notes.html")
        specs = [
            ["text", "Shift notes", False],  # the heading
            ["text", "note", False],  # several elements hold it
            ["text", "Add note", True],
            ["text", "add note", True],  # exact is case-sensitive
            ["attr", "title", "shift note", False],
            ["attr", "placeholder", "Note name", True],  # in a dialog that is not open: there all the same
            ["attr", "title", "nothing", False],
        ]
        (found, invalid, _, many), err = crawl._check(list(range(len(specs))), specs)
        self.assertEqual((found, invalid, many), ({0, 1, 2, 4, 5}, set(), {1}), err)
        self.open("/console/schedules")
        specs = [
            ["testidre", "-save$", ""],
            ["testidre", "^SCHEDULE", "i"],
            ["testidre", "^zzz", ""],
            ["testidre", "(", ""],
        ]
        (found, invalid, _, many), err = crawl._check([0, 1, 2, 3], specs, FRAME.format(0))
        self.assertEqual((found, invalid, many), ({0, 1}, {3}, set()), err)  # a pattern the page can't read: unchecked

    def test_a_frame_with_an_id_or_a_name_is_saved_by_it_and_acts_as_written(self):
        """A frame's place among the shown ones shifts while a dialog or a panel shows another: its id (read from inside
        through `frameElement`) or its name (`window.name`) goes in front instead, and playwright-cli lands in it."""
        self.codemap(
            *self.SHELL,
            ("/console/signs", "route", "Signs", "module signs at /modules/signs.html"),
            ("/modules/signs.html", "locator", "Sign save", "getByTestId('sign-save')"),
        )
        self.crawl("/console/preferences", "/console/signs")
        run = json.loads((self.run_dir / ".data/run-init-crawl.json").read_text())
        saved = {p["route"]: {x["name"]: x["locator"] for x in p["locators"]} for p in run["pages"]}
        zone, sign = saved["/console/preferences"]["Time zone"], saved["/console/signs"]["Sign save"]
        self.assertEqual(zone, "locator('#prefs').contentFrame().getByLabel('Time zone')")
        self.assertEqual(sign, "locator('iframe[name=signs]').contentFrame().getByTestId('sign-save')")
        where = "el => el.ownerDocument.location.pathname"
        self.open("/console/preferences")
        self.assertEqual(self.js(where, zone), "/modules/preferences.html")
        self.open("/console/signs")
        self.assertEqual(self.js(where, sign), "/modules/signs.html")

    def test_a_locators_run_adds_what_an_opened_dialog_shows_and_saves_nothing(self):
        """Locators mode on a real page: the first look finds what the page shows, the dialog the explorer opens shows
        more, the tool's run file holds both, and the request log shows that nothing was written."""
        self.codemap(
            ("/notes.html", "route", "Shift notes", ""),
            ("/notes.html", "locator", "Add note", "getByRole('button', { name: 'Add note' })"),
            ("/notes.html", "locator", "Note dialog: Save", "getByRole('button', { name: 'Save' })"),
            ("/notes.html", "locator", "Note dialog: Priority", "getByRole('combobox', { name: 'Priority' })"),
        )
        (self.run_dir / ".data/plan.json").write_text(json.dumps({"kind": "explore", "tickets": [], "cases": []}))
        code, out, err = cli("dispatch", str(self.run_dir), "--route", "/notes.html", "--mode", "locators")
        self.assertEqual(code, 0, err)
        slug = json.loads(out)["slug"]
        check = lambda *more: cli("locators-check", str(self.run_dir), "--slug", slug, *more)
        self.open("/notes.html")
        code, out, err = check("--build", "1.0.0")
        self.assertEqual(code, 0, err)
        self.assertIn("1 new, 1 of 3 confirmed; 2 left to find\nMISSING: Note dialog: Priority; Note dialog: Save", out)
        self.pw("click", "getByRole('button', { name: 'Add note' })")
        self.assertIn("2 new, 3 of 3 confirmed; 0 left to find", check()[1])
        self.pw("click", "getByRole('button', { name: 'Cancel' })")
        self.assertEqual(cli("body-check", str(self.run_dir), "--slug", slug, "--all")[0], 0)  # the finish step's order
        code, out, err = check("--done", "nothing")
        self.assertEqual(code, 0, err)
        self.assertIn("WRITES SENT: none", out)
        run = json.loads((self.run_dir / f".data/run-{slug}.json").read_text())
        self.assertEqual((run["mode"], run["status"], run["build"]), ("map", "COMPLETED", "1.0.0"))
        self.assertEqual(len(run["pages"][0]["locators"]), 3)
        self.assertTrue(run["notes"].endswith("Writes sent: none"), run["notes"])

    def test_a_frame_of_another_origin_is_saved_by_its_id_and_acts_as_written(self):
        """Found live: an app shell loads its modules from another origin, so from inside the frame `frameElement` is
        null and the name empty, and the crawl saved every framed locator by the frame's place. The id is read on the
        iframe element, from the shell's page."""
        self.codemap(
            ("/remote.html", "route", "Remote", ""),
            ("/remote.html", "locator", "Sign save", "getByTestId('sign-save')"),
        )
        self.crawl("/remote.html")
        run = json.loads((self.run_dir / ".data/run-init-crawl.json").read_text())
        saved = run["pages"][0]["locators"][0]["locator"]
        self.assertEqual(saved, "locator('#remote-signs').contentFrame().getByTestId('sign-save')")
        self.open("/remote.html")
        self.assertEqual(
            self.js("el => location.host.split(':')[0] + location.pathname", saved), "localhost/modules/signs.html"
        )

    def test_a_role_locator_skips_what_assistive_technology_cannot_see(self):
        self.codemap(
            ("/spa.html", "route", "Devices", ""),
            ("/spa.html", "locator", "Ghost", "getByRole('button', { name: 'Ghost' })"),  # inside aria-hidden
            ("/spa.html", "locator", "Close", "getByRole('button', { name: 'Close' })"),
            ("/spa.html", "locator", "Close by attribute", '[data-qa-item="close-btn"]'),
        )
        self.assertEqual(self.crawl("/spa.html"), {"/spa.html": ["Close", "Close by attribute"]})

    def test_a_search_input_is_a_searchbox_not_a_textbox(self):
        self.codemap(
            ("/spa.html", "route", "Devices", ""),
            ("/spa.html", "locator", "Search", "getByRole('searchbox', { name: 'Find a device' })"),
            ("/spa.html", "locator", "Search as text", "getByRole('textbox', { name: 'Find a device' })"),
        )
        self.assertEqual(self.crawl("/spa.html"), {"/spa.html": ["Search"]})

    def test_the_harvester_lists_plain_buttons_named_like_openers_and_none_that_writes(self):
        """Found live: an app opens its dialogs and menus from plain buttons (no aria-haspopup, no aria-expanded), so
        the harvester found 0 to 2 states on pages where a person counts six or more."""
        self.open("/notes.html")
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
        states = json.loads(self.js(crawl.HARVESTER_JS))["states"]
        self.assertEqual([t for kind, t in states if kind == "button"], ["Filter"])  # the ARIA rule's, listed once
        self.assertEqual(
            [t for kind, t in states if kind == "button-by-word"],  # a guess by its name: a kind of its own
            # not here: the hidden dialog's buttons, a disabled or hidden one, one that also exports or saves, one
            # with no opener's name; the three chips are one state
            ["Add note", "More", "zone-settings-button", "Views", "status-filter-chip (x3)"],
        )

    def test_discover_maps_hash_routes_as_pages(self):
        code, _, err = cli("discover", str(self.run_dir), self.base + "/spa.html", "--depth", "1")
        self.assertEqual(code, 0, err)
        run = json.loads((self.run_dir / ".data/run-discover.json").read_text())
        # one sample of the two device pages; the `#top` anchor is no page
        self.assertEqual([p["route"] for p in run["pages"]], ["/spa.html", "/spa.html#/list", "/spa.html#/items/42"])

    def test_discover_maps_the_shown_modules_states_onto_the_shell_page(self):
        code, _, err = cli("discover", str(self.run_dir), self.base + "/console/schedules", "--depth", "1")
        self.assertEqual(code, 0, err)
        run = json.loads((self.run_dir / ".data/run-discover.json").read_text())
        pages = {p["route"]: p for p in run["pages"]}
        self.assertEqual(sorted(pages), ["/console/preferences", "/console/schedules", "/console/signs"])
        self.assertEqual([s["key"] for s in pages["/console/schedules"]["states"]], ["tab: Active", "tab: Archived"])
        self.assertEqual(pages["/console/signs"]["states"], [])
        links = {t["to"] for p in run["pages"] for t in p["transitions"]}
        self.assertEqual(links, {"/console/signs", "/console/schedules", "/console/preferences"})  # no module URL


class RunCases(BrowserBase):
    """`qa-mem run-cases` on the fixture's shell, where the module sits in an iframe: steps and checks reach into the
    frame their locator names, a count runs in that frame's document, and a failed step leaves a snapshot."""

    def dispatch(self, route, may_change=None):
        case = {"ticket": "P-1", "ac": "AC-1", "route": route, "steps": ["Open"], "expected": "Shown"}
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "P-1", "summary": "Preferences", "acs": [{"id": "AC-1", "text": "A time zone"}]}],
            "cases": [{**case, "id": "TC-1", "title": "Pick a zone"}, {**case, "id": "TC-2", "title": "The zones"}],
            **({"may_change": may_change} if may_change else {}),
        }
        (self.run_dir / ".data/plan.json").write_text(json.dumps(plan))
        code, out, err = cli("dispatch", str(self.run_dir), "--route", route, "--mode", "ticket")
        self.assertEqual(code, 0, err)
        return json.loads(out)["slug"]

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
        for cid in ("TC-1", "TC-2"):
            self.assertTrue((self.run_dir / f"evidence/{cid}.png").stat().st_size, cid)

    def run_script(self, slug, script):
        code, out, err = cli("run-cases", str(self.run_dir), "--slug", slug, "--steps", json.dumps(script))
        self.assertEqual(code, 0, err)
        return out

    def test_a_reload_step_keeps_the_graphql_error_bodies(self):
        """gql.html: the page load's four GraphQL calls answer 200, three with an error in the body. A reload drops
        those answers: the script reads them first."""
        slug = self.dispatch("/gql.html")
        self.open("/gql.html")
        out = self.run_script(slug, {"TC-1": [["reload"], {"check": 'locator("body")', "read": "visible"}]})
        self.assertIn("body-check before step 1 reload: 4 bodies read, 3 with a finding\n", out)
        self.assertRegex(out, r"#\d+ POST /graphql#Zones → 200: error body: errors: Not allowed to read zones")
        self.assertNotIn("no body left", out)
        self.assertEqual(len(signals.triage_signals(self.run_dir, slug, {})["app"]), 3, out)

    def test_a_save_then_a_reload_shows_the_lost_edit(self):
        """notes.html, under an approved MAY CHANGE line: the edit is shown and said saved, and a reload shows the old
        value (planted: it was never stored). The saves' answers are read before the reload."""
        slug = self.dispatch("/notes.html", may_change=["create and edit a note named qa-sdet-rc1"])
        self.open("/notes.html")
        press = lambda name: ["click", f'getByRole("button", {{ name: "{name}" }})']
        row = 'getByRole("row", { name: "qa-sdet-rc1" })'  # the fixture keeps the other tests' notes
        priority = {"check": f'{row}.locator("td").nth(1)', "read": "text", "expect": "normal", "timeout": 2}
        script = {
            "TC-1": [press("Add note"), ["fill", 'getByLabel("Name")', "qa-sdet-rc1"],
                     ["select", 'getByLabel("Priority")', "high"], press("Save"),
                     {"check": 'locator("#toast")', "read": "text", "expect": "Saved note qa-sdet-rc1"},
                     ["click", f'{row}.getByRole("button", {{ name: "Edit" }})'],
                     ["select", 'getByLabel("Priority")', "normal"], press("Save"), priority, ["reload"], priority],
        }  # fmt: skip
        out = self.run_script(slug, script)
        self.assertRegex(out, r"step 9 check text .*: 'normal' match\n", out)
        self.assertRegex(out, r"body-check before step 10 reload: \d+ bodies read", out)
        self.assertRegex(out, r"step 11 check text .*: 'high' NO MATCH \('normal'\)\n", out)  # planted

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


class Signals(BrowserBase):
    """`qa-mem body-check --all` on the fixture's GraphQL page: four calls to one endpoint, all answered 200."""

    def test_body_check_all_names_each_failed_graphql_operation(self):
        self.open("/gql.html")
        code, out, err = cli("body-check", str(self.run_dir), "--slug", "x", "--all")  # it saves the request log too
        self.assertEqual(code, 0, err)
        self.assertIn("4 bodies read, 3 with a finding", out)
        self.assertEqual((self.run_dir / ".data/requests-x.log").read_text().count("/graphql"), 4)
        t = signals.triage_signals(self.run_dir, "x", {})
        self.assertEqual(
            [k for k, _, _ in t["app"]],
            [
                "POST /graphql#Zones → 200 [error body: errors: Not allowed to read zones]",
                "POST /graphql#SaveNote → 200 [error body: data.saveNote.errors: Text is too long]",
                "POST /graphql#BulkUpdate → 200 [partial failure: data.bulkUpdate.failed 1]",
            ],
        )
        self.assertEqual(t["suspect_200"], [])

    def test_an_answer_the_reload_dropped_is_gone_not_clean(self):
        self.open("/gql.html")
        self.pw("reload")  # the first load's four answers are no longer in the browser
        code, out, err = cli("body-check", str(self.run_dir), "--slug", "x", "--all")
        self.assertEqual(code, 0, err)
        self.assertIn("4 bodies read, 3 with a finding, 4 with no body left", out)
        t = signals.triage_signals(self.run_dir, "x", {})
        self.assertEqual((len(t["app"]), t["suspect_200"]), (3, []))


class Fixtures(BrowserBase):
    """The planted behaviour of each fixture page, driven as the tips file tells the explorer to: the answer key in a
    form that fails when a page (or a playwright-cli verb the tips rely on) stops doing what the live runs expect."""

    def text(self, css):
        return self.js(f"(document.querySelector({json.dumps(css)}) || {{}}).textContent || ''")

    def click(self, name, role="button"):
        self.pw("click", f"getByRole('{role}', {{ name: '{name}' }})")

    def test_grid_draws_only_the_rows_in_view_and_a_filter_keeps_a_stale_page(self):
        self.open("/grid.html")
        self.assertEqual(self.text("#range"), "Showing 1-20 of 65")
        self.assertEqual(self.js("document.querySelectorAll('[role=listitem]').length"), "9")  # 20 on the page
        for _ in range(3):
            self.click("Next")
        self.assertEqual(self.text("#range"), "Showing 61-65 of 65")
        self.assertEqual(self.js("document.getElementById('next').disabled"), "true")
        self.pw("fill", "getByRole('searchbox', { name: 'Find a detector' })", "Detector 0")
        self.assertEqual(self.text("#range"), "No detectors")  # planted: 9 match, the page index stayed at 4

    def test_dashboard_filter_leaks_into_the_summary_and_a_failed_panel_says_so(self):
        self.open("/dashboard.html#/signals")
        self.pw("fill", "getByRole('searchbox', { name: 'Filter signals' })", "Signal 10")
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
            self.pw("fill", name, text)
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
        self.pw("fill", "getByLabel('Confirmation')", "delete")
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
        hits = self.probe(crawl.FRAME.format(0))
        for want in (
            "raw timestamp: 2026-11-15T14:30:00Z",
            "internal name: IN_PROGRESS",
            "over 100%: 800%",
            "no accessible name: <button>",
        ):
            self.assertIn(want, hits)

    def test_a_percentage_over_100_is_a_lead(self):
        self.open("/dashboard.html#/signals")
        self.pw("fill", "getByRole('searchbox', { name: 'Filter signals' })", "Signal 10")
        self.pw("click", "getByRole('link', { name: 'Summary' })")
        self.assertIn("over 100%: Active: 8 (800%)", self.probe())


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
        self.pw("fill", "getByRole('searchbox', { name: 'Filter signals' })", "Signal 10")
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


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow not installed: run with the system python3")
class Evidence(BrowserBase):
    """`qa-mem evidence` on a real page: where the red box lands in the image."""

    RED = (224, 0, 0)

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

    def boxed(self, img, box):
        """Whether a red band runs just outside the left and the right side of `box`."""
        x0, y0, x1, y1 = box
        row = (y0 + y1) // 2
        return any(img.getpixel((x, row)) == self.RED for x in range(x0 - 6, x0)) and any(
            img.getpixel((x, row)) == self.RED for x in range(x1 + 1, x1 + 7)
        )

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
        img = Image.open(png).convert("RGB")
        # the button's place in the page: its frame's corner, from the shell, plus its box inside the frame
        fx, fy = json.loads(self.js(
            "(f => JSON.stringify([f.getBoundingClientRect().x + f.clientLeft, f.getBoundingClientRect().y + "
            "f.clientTop]))(document.getElementById('remote-signs'))"
        ))  # fmt: skip
        x, y, w, h = json.loads(self.js("el => JSON.stringify((r => [r.x, r.y, r.width, r.height])(el.getBoundingClientRect()))", ref))  # fmt: skip
        box = (round(fx + x), round(fy + y), round(fx + x + w) - 1, round(fy + y + h) - 1)
        self.assertTrue(self.boxed(img, box), box)
        browser_red = sum(
            img.getpixel((px, py)) == (255, 0, 0) for px in range(0, img.width, 2) for py in range(0, img.height, 2)
        )
        self.assertEqual(browser_red, 0)  # no outline of the browser's own highlight, so no tooltip under the element
        after = self.run_dir / "evidence" / "after.png"
        self.pw("screenshot", f"--filename={after}")
        self.assertFalse(
            any(Image.open(after).convert("RGB").getpixel((px, box[1])) == self.RED for px in range(0, 400))
        )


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
        """Its first call starts the recording, the video at 10 frames a second and 200 ms action labels, and reloads:
        every option exists in this playwright-cli; the last call stops both and prints the recorded code."""
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = PW_CACHE  # read only: its ffmpeg (the sandbox restores the env)
        self.open("/form.html")
        self.recipe("Bug video", 0, out=str(self.run_dir), n="1")
        self.pw("fill", "getByLabel('Speed limit (km/h)')", "131")
        self.assertIn("Recorded actions", self.recipe("Bug video", 1))
        self.assertGreater((self.run_dir / "evidence/BUG-1.webm").stat().st_size, 0)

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
        shown = self.recipe("A grid that draws only the rows in view", 1, **{"css of a row": ".vrow"})  # by hand
        self.assertEqual(json.loads(session.unwrap_raw(shown)), ["A", "B", "C"])
        code, out, err = cli("probe", "rows", ".vrow")  # the recipe's first line
        self.assertEqual((code, json.loads(out)["rows"]), (0, ["A", "B", "C"]), err)

    def test_the_wait_recipe_returns_what_appeared(self):
        self.open("/form.html")
        self.pw("fill", "getByLabel('Zone name')", "qa-sdet-zone")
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


if __name__ == "__main__":
    unittest.main()
