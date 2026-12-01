"""`qa-mem crawl` and `qa-mem discover`: the read-only map passes, run by the coordinator in one call (no agent, no turn
limit). A fake playwright-cli stands in for the browser: pages by URL, each with the locators it holds."""

import json
import shutil
import subprocess
import time
import unittest
from unittest import mock

from support import Base, cli, done

from qa_sdet import core, crawl, ingest

CFG = dict(
    app="x",
    browser="chrome",
    qaBaseUrl="https://qa.example.com/app",
    allowedHosts=["qa.example.com"],
    ssoHost="login.microsoftonline.com",
    buildSource={"type": "selector", "value": "footer .version"},
)
BASE = CFG["qaBaseUrl"]
FRAME_0 = "locator('iframe:visible').nth(0).contentFrame()."  # the first iframe a page shows


def page(  # noqa: PLR0913 - a fake: each knob has a default and is named where it is set
    found=(),
    frames=(),
    status=200,
    host="qa.example.com",
    password=False,
    invalid=(),
    links=(),
    states=(),
    hidden=(),
    frame_states=(),
    frame_hosts=(),
    frame_ids=(),
    many=(),
):
    """A fake page: the locator values its top document holds, one set per iframe (`hidden`: the indices of the frames
    that are mounted but not shown; `frame_ids`: each frame's [id, name]; `many`: the values more than one element
    matches), and what the harvester returns in the top document and in each frame."""
    return dict(
        found=set(found),
        frames=[set(f) for f in frames],
        hidden=set(hidden),
        frame_states=[list(s) for s in frame_states],
        frame_hosts=list(frame_hosts),
        frame_ids=list(frame_ids),
        many=set(many),
        status=status,
        host=host,
        password=password,
        invalid=set(invalid),
        links=list(links),
        states=list(states),
        frame_count=None,
    )


class Browser:
    """A fake `playwright-cli`: routes each call by verb and target, never by call order."""

    def __init__(self, pages, start=None, fail=(), on_goto=None):
        self.pages, self.fail, self.on_goto = pages, set(fail), on_goto
        self.url, self.calls = start, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        args = [a for a in cmd[1:] if not a.startswith("-s=")]
        if args[:1] == ["open"]:
            self.url = args[-1] if "://" in args[-1] else self.url
            return done(0)
        if args[:1] == ["goto"]:
            if self.on_goto:
                self.on_goto(args[1])
            if args[1] in self.fail:
                return done(1, err="Error: net::ERR_CONNECTION_REFUSED")
            self.url = args[1]
            return done(0, out=f"### Page\n- Page URL: {args[1]}")
        if args[:1] in (["requests"], ["console"]):
            return done(0, out=f"{args[0]} log\n")
        if args[:1] == ["close"]:
            return done(0)
        if args[:2] == ["--raw", "eval"]:
            return self.eval(args[2], args[3] if len(args) > 3 else None)
        raise AssertionError(f"unexpected playwright-cli call {cmd}")

    def frame(self, pg, target):
        """The index of the iframe a frame target names, as the page orders its frames (`iframe:visible` counts only
        the shown ones), or None when there is no such frame."""
        shown = [k for k in range(max(len(pg["frames"]), len(pg["frame_states"]))) if k not in pg["hidden"]]
        order = shown if ":visible" in target else sorted(set(shown) | pg["hidden"])
        i = int(target.split("nth=")[1].split(" ")[0])
        return order[i] if i < len(order) else None

    def eval(self, js, target):
        pg = self.pages.get(self.url) or page(status=404)
        state = {"host": pg["host"], "hasPassword": pg["password"], "status": pg["status"]}
        gone = done(1, err=f"Error: locator.evaluate: Locator '{target}' does not match any elements")
        count = len(pg["frames"]) if pg["frame_count"] is None else pg["frame_count"]
        if "const spec = " in js:
            spec = json.JSONDecoder().raw_decode(js, js.index("const spec = ") + len("const spec = "))[0]
            if target:
                i = self.frame(pg, target)
                if i is None or i >= len(pg["frames"]):
                    return gone
                held = pg["frames"][i]
            else:
                held = pg["found"]
            have = {json.dumps(crawl.parse_locator(v)) for v in held}
            bad = {json.dumps(crawl.parse_locator(v)) for v in pg["invalid"]}
            many = {json.dumps(crawl.parse_locator(v)) for v in pg["many"]} & have
            out = {
                "found": [k for k, s in enumerate(spec) if json.dumps(s) in have],
                "invalid": [k for k, s in enumerate(spec) if json.dumps(s) in bad],
                "many": [k for k, s in enumerate(spec) if json.dumps(s) in many],
            }
            return done(0, out=json.dumps(out | ({} if target else state | {"frames": count})))
        if "getAttribute('name')" in js and target and "enter-frame" not in target:  # an iframe element, from the page
            i = self.frame(pg, target)
            if i is None:
                return gone
            return done(0, out=json.dumps(json.dumps(pg["frame_ids"][i] if i < len(pg["frame_ids"]) else ["", ""])))
        if "a[href]" in js and target:  # the harvester inside a frame
            i = self.frame(pg, target)
            if i is None or i >= len(pg["frame_states"]):
                return gone
            host = pg["frame_hosts"][i] if i < len(pg["frame_hosts"]) else pg["host"]
            inside = {"links": [["/m/inside", "Inside"]], "states": pg["frame_states"][i], "host": host}
            return done(0, out=json.dumps(inside))
        if "a[href]" in js:
            frames = max(count, len(pg["frame_states"]))
            return done(0, out=json.dumps(state | {"links": pg["links"], "states": pg["states"], "frames": frames}))
        if "hasPassword" in js:  # page-start's sign-in check
            return done(0, out=json.dumps(state))
        if "footer .version" in js:
            return done(0, out="1.43.0\n")
        raise AssertionError(f"unexpected eval {js[:80]}")

    def gotos(self):
        return [c[-1] for c in self.calls if "goto" in c]

    def evals(self):
        return [c for c in self.calls if "eval" in c and "const spec = " in c[4]]


class Translate(unittest.TestCase):
    """parse_locator: the documented forms and the common ones become DOM-check specs; anything else is unchecked."""

    def test_the_four_forms_translate(self):
        p = crawl.parse_locator
        self.assertEqual(p("getByTestId('save')"), ["testid", "save"])
        self.assertEqual(p('getByTestId("save")'), ["testid", "save"])
        self.assertEqual(p("getByRole('button', { name: 'Save' })"), ["role", "button", "Save", False])
        self.assertEqual(p("getByRole('button', { name: 'Save', exact: true })"), ["role", "button", "Save", True])
        self.assertEqual(p("getByRole('heading')"), ["role", "heading", None, False])
        self.assertEqual(p("getByLabel('Speed limit (km/h)')"), ["label", "Speed limit (km/h)", False])
        self.assertEqual(p("getByLabel('Speed', { exact: true })"), ["label", "Speed", True])
        self.assertEqual(p("page.getByTestId('save')"), ["testid", "save"])  # a page object's line, copied as written
        self.assertEqual(p("[name=speed]"), ["css", "[name=speed]"])
        self.assertEqual(p("#msg"), ["css", "#msg"])

    def test_quotes_reach_the_page_as_json_data(self):
        self.assertEqual(crawl.parse_locator(r"""getByLabel('Driver\'s "id"')"""), ["label", 'Driver\'s "id"', False])
        spec = crawl.parse_locator("getByTestId('x\\'); fetch(\\'//evil')")
        self.assertEqual(spec, ["testid", "x'); fetch('//evil"])
        js = crawl.check_js([spec])
        self.assertIn('const spec = [["testid", "x\'); fetch(\'//evil"]];', js)  # a JSON string literal, never code
        self.assertEqual(json.JSONDecoder().raw_decode(js, js.index("const spec = ") + 13)[0], [spec])

    def test_five_more_forms_translate(self):
        """Found live: 246 of 276 unchecked locators of one app were five forms nothing read: a CSS selector in
        locator(), a text, a test id by a pattern, a title and a placeholder."""
        p = crawl.parse_locator
        self.assertEqual(p("page.locator('#x .row')"), ["css", "#x .row"])
        self.assertEqual(p("locator(\"[data-col='name']\")"), ["css", "[data-col='name']"])
        self.assertEqual(p("getByText('Save changes')"), ["text", "Save changes", False])
        self.assertEqual(p("this.page.getByText('Save', { exact: true })"), ["text", "Save", True])
        self.assertEqual(p("getByTestId(/^row-\\d+$/)"), ["testidre", "^row-\\d+$", ""])
        self.assertEqual(p("getByTestId(/save/i)"), ["testidre", "save", "i"])
        self.assertEqual(p("getByTitle('Close')"), ["attr", "title", "Close", False])
        self.assertEqual(p("getByPlaceholder('Search', { exact: true })"), ["attr", "placeholder", "Search", True])
        self.assertEqual(p("getByAltText('Logo')"), ["attr", "alt", "Logo", False])
        for loc in (
            "locator('#x', { hasText: 'a' })",  # an option that filters: not this check's
            "locator('#a').locator('#b')",
            "getByText(/save/i)",
            "getByText('Save', { name: 'x' })",
            "getByTestId(/a/, { exact: true })",
        ):
            self.assertIsNone(p(loc), loc)

    @unittest.skipUnless(shutil.which("node"), "needs node to run the page check")
    def test_a_text_held_only_by_a_script_style_or_noscript_is_not_on_the_page(self):
        """getByText skips the text of <script>, <style> and <noscript>: an app's data script (Next.js puts the page's
        props in one inside <body>) holds strings the page does not show."""
        dom = """class El { constructor(tag, parts) { this.tagName = tag; this.nodeType = 1;
            this.childNodes = parts.map(p => typeof p === 'string' ? {nodeType: 3, data: p} : p); }
          get children() { return this.childNodes.filter(c => c.nodeType === 1); }
          get textContent() { return this.childNodes.map(c => c.nodeType === 3 ? c.data : c.textContent).join(''); } }
        const h = (tag, ...parts) => new El(tag, parts);
        const body = h('BODY', h('NOSCRIPT', 'Enable JavaScript'), h('DIV', h('STYLE', '.x{}'), h('H1', 'Zones')),
          h('SCRIPT', '{"labels": {"del": "Delete zone"}}'));"""
        specs = [["text", "Zones", True], ["text", "Delete zone", False], ["text", "Enable JavaScript", False],
                 ["text", ".x{}", False]]  # fmt: skip
        js = f"{dom}\n({crawl.check_js(specs, frame=True)})({{ownerDocument: {{body, querySelectorAll: () => []}}}})"
        out = subprocess.run(["node", "-e", js + ".then(r => console.log(r))"], capture_output=True, text=True)
        self.assertEqual(json.loads(out.stdout or "{}").get("found"), [0], out.stderr)

    def test_a_locator_in_its_own_call_is_saved_as_written_and_known_again(self):
        """`locator('#msg')` found in a frame keeps its call (CSS alone is wrapped), and the code map's way of writing
        a locator and a run's are one locator, with `page.` and the frame or without."""
        self.assertEqual(crawl._saved([("Msg", "page.locator('#msg')", "f")], [["css", "#msg"]], {0}, {0: "F."}, set()),
                         [{"name": "Msg", "locator": "F.locator('#msg')"}])  # fmt: skip
        self.assertEqual(crawl._saved([("Msg", "#msg", "f")], [["css", "#msg"]], {0}, {0: "F."}, set()),
                         [{"name": "Msg", "locator": "F.locator('#msg')"}])  # fmt: skip
        same = ("#msg", "locator('#msg')", "page.locator('#msg')", "locator('#m').contentFrame().locator('#msg')")
        self.assertEqual({core.bare_locator(x) for x in same}, {"#msg"})
        self.assertEqual(core.bare_locator("this.page.getByTestId('hi').first()"), "getByTestId('hi').first()")
        self.assertEqual(core.bare_locator("locator('#a').locator('#b')"), "locator('#a').locator('#b')")

    def test_other_forms_are_unchecked_never_missing(self):
        for loc in (
            "getByRole('button', { name: /save/i })",
            "getByRole('button', { name: 'Save' }).first()",
            "getByRole('checkbox', { checked: true })",
            "getByTestId(id)",
            "getByRole('b\"]x', { name: 'y' })",
            "",
            "getByLabel(`Name ${n}`)",
        ):
            self.assertIsNone(crawl.parse_locator(loc), loc)


class Crawl(Base):
    """`qa-mem crawl <run> [<route>...]`: every mapped locator of every static route, in one call."""

    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.run_dir = self.rundir("2026-11-25-init-crawl")
        con = core.connect()
        rows = [
            ("/zones", "route", "Zones", ""),
            ("/zones/:id", "route", "Zone", ""),
            ("/about", "route", "About", ""),
            ("/alarms", "route", "Alarms", ""),
            ("/zones", "locator", "Save", "getByTestId('save')"),
            ("/zones", "locator", "Speed", "getByLabel('Speed limit')"),
            ("/zones", "locator", "Name", "getByRole('textbox', { name: 'Name' })"),
            ("/zones", "locator", "Msg", "#msg"),
            ("/zones", "locator", "Hi", "getByTestId('hi').first()"),
            ("/zones/:id", "locator", "Edit", "getByTestId('edit')"),
            ("/alarms", "locator", "Ack", "getByTestId('ack')"),
        ]
        with con:
            for pg, kind, label, value in rows:
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (pg, kind, label, value, "src/x.tsx", "/repo", "frontend", "t", "s"),
                )
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                ("/zones", "locator", "Save", "getByTestId('save')", "e2e/zones.ts", "/repo", "tests", "t", "s"),
            )
        con.close()
        self.pages = {
            BASE: page(),
            f"{BASE}/zones": page(
                found=["getByTestId('save')", "getByLabel('Speed limit')", "#msg"],
                frames=[["getByRole('textbox', { name: 'Name' })"]],
            ),
            f"{BASE}/alarms": page(found=["getByTestId('ack')"]),
        }

    def crawl(self, *routes, browser=None, later=None):
        """`later` runs in place of the crawl's wait before its second look at a page: what the page shows by then."""
        browser = browser or Browser(self.pages, start=BASE)
        with (
            mock.patch.object(subprocess, "run", side_effect=browser),
            mock.patch.object(crawl.time, "sleep", side_effect=later) as self.slept,
        ):
            code, out, err = cli("crawl", str(self.run_dir), *routes)
        f = self.run_dir / ".data/run-init-crawl.json"
        return (
            code,
            (json.loads(out) if out.strip() else None),
            (json.loads(f.read_text()) if f.exists() else None),
            browser,
            err,
        )

    def test_what_a_crawl_confirmed_is_in_memory_when_it_ends(self):
        """Found live: a crawl runs in the background, so the session's Stop hook read its run file after 3 of 18
        routes and nothing read the finished file: memory held 19 of 252 confirmed locators when the skill replied."""
        code, out, _, _, err = self.crawl()
        self.assertEqual(code, 0, err)
        con = core.connect()
        saved = dict(con.execute("SELECT page || ' ' || name, locator FROM locators"))
        con.close()
        self.assertEqual(saved["/alarms Ack"], "getByTestId('ack')")  # the last route's too, with no hook fired
        self.assertEqual(saved["/zones Name"], f"{FRAME_0}getByRole('textbox', {{ name: 'Name' }})")

    def test_sign_in_and_sign_out_routes_are_never_opened(self):  # found in audit: /logout ends the session
        con = core.connect()
        with con:
            for pg in ("/login", "/logout", "/Account/LogOff"):
                for kind, label, value in (("route", pg, ""), ("locator", "Go", "getByTestId('go')")):
                    con.execute(
                        "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                        (pg, kind, label, value, "src/x.tsx", "/repo", "frontend", "t", "s"),
                    )
        con.close()
        code, _, run, b, err = self.crawl()
        self.assertEqual((code, run["status"]), (0, "COMPLETED"), err)
        self.assertEqual(b.gotos(), [f"{BASE}/alarms", f"{BASE}/zones"])
        for pg in ("/login", "/logout", "/Account/LogOff"):
            self.assertIn(f"{pg}: sign-in or sign-out page, not opened", run["notes"])

    def test_an_api_keys_settings_page_is_opened_as_any_page(self):
        """`apikeys` is a credential word for a request (body-check never reads the answer), not a sign-in page: a
        settings page that lists API keys is the app's own page and is crawled (found in review: the shared word list
        dropped it from the code map's crawl)."""
        con = core.connect()
        with con:
            for kind, label, value in (("route", "Keys", ""), ("locator", "New key", "getByTestId('new-key')")):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    ("/settings/api-keys", kind, label, value, "src/x.tsx", "/repo", "frontend", "t", "s"),
                )
        con.close()
        self.pages[f"{BASE}/settings/api-keys"] = page()
        code, _, run, b, err = self.crawl()
        self.assertEqual(code, 0, err)
        self.assertIn(f"{BASE}/settings/api-keys", b.gotos())

    def test_a_sign_in_hash_route_is_never_opened(self):  # found in audit: /#/login blocked the crawl as signed out
        con = core.connect()
        with con:
            for pg in ("/#/login", "/#!/signin", "/#/oauth/callback"):
                for kind, label, value in (("route", pg, ""), ("locator", "Go", "getByTestId('go')")):
                    con.execute(
                        "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                        (pg, kind, label, value, "src/x.tsx", "/repo", "frontend", "t", "s"),
                    )
        con.close()
        self.pages[f"{BASE}/#/login"] = self.pages[f"{BASE}/#!/signin"] = page(password=True)
        code, _, run, b, err = self.crawl()
        self.assertEqual((code, run["status"]), (0, "COMPLETED"), err)
        self.assertEqual(b.gotos(), [f"{BASE}/alarms", f"{BASE}/zones"])
        for pg in ("/#/login", "/#!/signin", "/#/oauth/callback"):
            self.assertIn(f"{pg}: sign-in or sign-out page, not opened", run["notes"])

    def test_crawl_checks_every_mapped_locator_of_every_static_route(self):
        code, out, run, b, err = self.crawl()
        self.assertEqual(code, 0, err)
        self.assertEqual(
            (run["mode"], run["status"], run["build"], run["env"]),
            ("map", "COMPLETED", "1.43.0", {"url": BASE, "browser": "chrome"}),
        )
        self.assertTrue(run["run_id"].startswith("map-init-crawl-"))
        self.assertEqual(b.gotos(), [f"{BASE}/alarms", f"{BASE}/zones"])  # no :id route, no route without locators
        zones = next(p for p in run["pages"] if p["route"] == "/zones")
        self.assertEqual(
            sorted(map(tuple, (x.values() for x in zones["locators"]))),  # the code map's, behind the frame it is in
            sorted(
                [
                    ("Save", "getByTestId('save')"),
                    ("Speed", "getByLabel('Speed limit')"),
                    ("Msg", "#msg"),
                    ("Name", f"{FRAME_0}getByRole('textbox', {{ name: 'Name' }})"),
                ]
            ),
        )
        self.assertNotIn("name", zones)
        self.assertEqual(
            (
                out["status"],
                out["routes"],
                out["loaded"],
                out["locators_checked"],
                out["locators_confirmed"],
                out["unchecked"],
            ),
            ("COMPLETED", 2, 2, 5, 5, 1),
        )
        self.assertIn("1 unchecked", run["notes"])
        self.assertIn("/about", run["notes"])  # skipped without locators: said, not silent
        self.assertIn("crawl 2/2 /zones: 4 of 4 confirmed, 1 unchecked", err)  # progress, one line per route
        ingest.check_run(json.loads(json.dumps(run)))
        self.assertEqual(cli("ingest", str(self.run_dir / ".data/run-init-crawl.json"))[0], 0)
        con = core.connect()
        self.assertEqual(con.execute("SELECT count(*) FROM locators WHERE page='/zones' AND stale=0").fetchone()[0], 4)
        con.close()
        self.assertEqual(b.calls[-1], ["playwright-cli", "-s=qa", "close"])
        self.assertEqual((self.run_dir / ".data/requests-init-crawl.log").read_text(), "requests log\n")
        self.assertEqual((self.run_dir / ".data/console-init-crawl.log").read_text(), "console log\n")

    def test_a_route_where_no_locator_matched_is_flagged_not_just_counted(self):
        """Found live: three module routes opened as they are showed the shell's 'Page not found' page, which answered
        200: the crawl counted them as loaded and said 0 of 22 confirmed like any other route."""
        con = core.connect()
        with con:
            for i in range(5):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    ("/alarms", "locator", f"L{i}", f"getByTestId('l{i}')", "src/x.tsx", "/repo", "frontend", "t", "s"),
                )
        con.close()
        self.pages[f"{BASE}/alarms"] = page()  # it loads, and holds none of them
        code, out, run, _, err = self.crawl()
        self.assertEqual(code, 0, err)
        self.assertIn(
            "/alarms: 0 of 6 confirmed (none matched: is this the page? A 'not found' page can answer 200)",
            run["notes"],
        )
        self.assertEqual(out["matched_none"], 1)
        self.assertIn("1 route matched none of its locators: check that it loads", run["summary"])
        self.assertNotIn("none matched", run["notes"].split("/alarms")[0])  # /zones matched some

    def five_more(self, page_key="/alarms"):
        con = core.connect()
        with con:
            for i in range(5):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page_key, "locator", f"L{i}", f"getByTestId('l{i}')", "src/x.tsx", "/repo", "frontend", "t", "s"),
                )
        con.close()
        return [f"getByTestId('l{i}')" for i in range(5)]

    def test_a_page_that_matched_none_gets_a_second_look_before_it_is_flagged(self):
        """Found live: two pages that render fine by hand matched 0 of 76 and 0 of 19. The load had ended and the page
        drew its content a second later, after the check had seen the count stand still."""
        ids = self.five_more()
        self.pages[f"{BASE}/alarms"] = page()  # loaded, nothing drawn yet
        drawn = lambda _: self.pages.update({f"{BASE}/alarms": page(found=[*ids, "getByTestId('ack')"])})
        code, out, run, _, err = self.crawl("/alarms", later=drawn)
        self.assertEqual(code, 0, err)
        self.assertEqual([c.args for c in self.slept.call_args_list], [(crawl.SECOND_LOOK,)])
        self.assertIn("/alarms: 6 of 6 confirmed (on a second look)", run["notes"])
        self.assertEqual((out["matched_none"], len(run["pages"][0]["locators"])), (0, 6))
        _, _, run, _, _ = self.crawl("/zones")  # a page that matched some is read once
        self.assertEqual((self.slept.call_count, "second look" in run["notes"]), (0, False))

    def test_the_second_look_checks_the_page_as_the_first_does(self):
        """Found in an audit: the second look took a page's answers without the first look's checks. A page that had
        moved to another host by then had its matches saved as confirmed, and one that had become the sign-in page
        (an app that loads, then sends an expired session away) ended the crawl COMPLETED."""
        ids = self.five_more()
        moved = {
            "sign-in": page(password=True),
            "host": page(host="elsewhere.example.net", found=ids),
            "error": page(status=500, found=ids),
        }
        got = {}
        for name, later_page in moved.items():
            self.pages[f"{BASE}/alarms"] = page()
            code, out, run, _, _ = self.crawl(
                "/alarms", later=lambda _, to=later_page: self.pages.update({f"{BASE}/alarms": to})
            )
            got[name] = (code, run["status"], out["locators_confirmed"])
            if name == "host":
                self.assertIn("/alarms: landed on elsewhere.example.net, outside allowedHosts", run["notes"])
        self.assertEqual(got, {"sign-in": (1, "BLOCKED", 0), "host": (0, "COMPLETED", 0), "error": (0, "COMPLETED", 0)})

    def test_a_module_whose_frame_came_late_gets_a_second_look(self):
        """Found live: after a load the shell's document said `complete` with no frame, and one frame a second later.
        The shell's own locators matched at once, so the page did not look empty."""
        self.module()
        ids = self.five_more("/m/zones")
        shell = ["getByLabel('Speed limit')", "#msg"]
        self.pages[f"{BASE}/zones"] = page(found=shell)
        mounted = lambda _: self.pages.update(
            {f"{BASE}/zones": page(found=shell, frames=[[*ids, "getByTestId('save')"]])}
        )
        _, out, run, _, _ = self.crawl("/zones", later=mounted)
        self.assertEqual(self.slept.call_count, 1)
        names = sorted(x["name"] for x in run["pages"][0]["locators"])
        self.assertEqual(names, ["L0", "L1", "L2", "L3", "L4", "Msg", "Save", "Speed"])
        self.assertIn("contentFrame()", next(x["locator"] for x in run["pages"][0]["locators"] if x["name"] == "L0"))
        self.assertIn("/zones: 8 of 9 confirmed (on a second look)", run["notes"])

    def test_the_notes_put_what_needs_a_look_first_and_are_cut_between_pages(self):
        """Found live: the notes of a 28-page crawl were cut at 1500 characters inside a page's line, so the last
        pages could not be read, a page that matched none among them."""
        notes = [f"/page-{i}: 3 of 9 confirmed" for i in range(80)]
        notes[70] = "/page-70: 0 of 9 confirmed (none matched: is this the page? A 'not found' page can answer 200)"
        notes[75] = "/page-75: failed (Error: net::ERR_CONNECTION_REFUSED)"
        out = crawl._notes(notes)
        self.assertLessEqual(len(out), crawl.NOTES_CAP)
        self.assertTrue(out.startswith("/page-70: 0 of 9 confirmed (none matched"), out[:80])
        self.assertLess(out.index("/page-75: failed"), out.index("/page-0: "))
        *shown, more = out.split("; ")
        self.assertEqual(more, f"+{80 - len(shown)} more")
        self.assertTrue(all(n in notes for n in shown))  # every note whole: none cut
        self.assertEqual(crawl._notes(notes[:3]), "; ".join(notes[:3]))
        # the crawl's progress line says how long a page took
        _, _, _, _, err = self.crawl("/alarms")
        self.assertRegex(err, r"crawl 1/1 /alarms: 1 of 1 confirmed, 0 unchecked \(\d+\.\d s\)")

    def test_explicit_routes_limit_the_crawl_and_an_id_route_is_refused(self):
        code, out, run, b, _ = self.crawl("/zones")
        self.assertEqual((code, b.gotos(), [p["route"] for p in run["pages"]]), (0, [f"{BASE}/zones"], ["/zones"]))
        code, out, run, b, err = self.crawl("/zones/:id")
        self.assertEqual((code, b.calls), (2, []))
        self.assertIn("static", err)

    def test_frames_are_checked_by_index_and_a_missing_frame_is_no_error(self):
        self.pages[f"{BASE}/zones"]["frames"] = [[], ["getByRole('textbox', { name: 'Name' })"]]
        code, _, run, b, _ = self.crawl("/zones")
        targets = [c[5] for c in b.evals() if len(c) > 5]
        self.assertEqual(
            targets,
            [
                "iframe:visible >> nth=0 >> internal:control=enter-frame >> :root",
                "iframe:visible >> nth=1 >> internal:control=enter-frame >> :root",
            ],
        )
        self.assertIn("Name", [x["name"] for x in run["pages"][0]["locators"]])
        self.pages[f"{BASE}/zones"].update(frames=[], frame_count=2)  # counted, then gone before its eval
        code, _, run, b, _ = self.crawl("/zones")
        self.assertEqual(
            (code, run["status"], len(b.evals())), (0, "COMPLETED", 2)
        )  # nth=0 said no frame: nth=1 not tried
        self.assertNotIn("failed", run["notes"])

    def test_a_locator_found_in_a_frame_is_saved_with_that_frame_in_front(self):
        """Found live: memory listed 647 of 678 locators as fresh that matched nothing, each one confirmed inside the
        app shell's iframe and saved without it."""
        self.pages[f"{BASE}/zones"].update(
            found=["page.getByTestId('save')"], frames=[[], ["this.page.getByLabel('Speed limit')", "#msg"]]
        )
        con = core.connect()
        with con:  # a page object's locators are written as its tests call them
            con.execute("UPDATE codemap SET value='page.getByTestId(''save'')' WHERE label='Save'")
            con.execute("UPDATE codemap SET value='this.page.getByLabel(''Speed limit'')' WHERE label='Speed'")
        con.close()
        _, _, run, _, _ = self.crawl("/zones")
        frame = "locator('iframe:visible').nth(1).contentFrame()."
        self.assertEqual(
            {x["name"]: x["locator"] for x in run["pages"][0]["locators"]},
            {
                "Save": "page.getByTestId('save')",  # the top document's: as the code map has it
                "Speed": f"{frame}getByLabel('Speed limit')",  # a frame has no `page` to call it on
                "Msg": f"{frame}locator('#msg')",  # CSS is no method: it goes in locator()
            },
        )

    def test_a_locator_that_matches_several_elements_says_so_in_its_name(self):
        """Found live: mapped test ids matched 2 to 34 elements (a control every row repeats, an id two components
        share) and were saved like any other: acting on one fails, or lands on another control."""
        self.pages[f"{BASE}/zones"]["many"] = {"getByTestId('save')", "getByRole('textbox', { name: 'Name' })"}
        _, out, run, _, err = self.crawl("/zones")
        names = {x["locator"]: x["name"] for x in run["pages"][0]["locators"]}
        self.assertEqual(
            names,
            {
                "getByTestId('save')": "[several] Save",
                f"{FRAME_0}getByRole('textbox', {{ name: 'Name' }})": "[several] Name",  # in a frame too
                "getByLabel('Speed limit')": "Speed",
                "#msg": "Msg",
            },
        )
        self.assertIn("/zones: 4 of 4 confirmed (2 match several elements), 1 unchecked", run["notes"])
        self.assertIn("2 match several elements", run["summary"])
        self.assertEqual(out["several"], 2)
        _, out, run, _, _ = self.crawl("/alarms")  # none: nothing said
        self.assertEqual((out["several"], "several" in run["notes"] + run["summary"]), (0, False))

    def test_a_frame_is_named_by_its_id_or_its_name_before_its_place(self):
        """Found live: a crawl named every frame by its place among the shown ones, and those locators matched nothing
        while a dialog or a side panel showed a second frame. A frame's own id or name does not move; they are read
        on the iframe element, from the page that holds it (from inside, a frame of another origin sees neither: found
        live too). Both are page text: only a plain word is used, and never one that looks generated."""
        self.pages[f"{BASE}/zones"].update(
            found=[],
            frames=[
                ["getByTestId('save')"],
                ["getByLabel('Speed limit')"],
                ["#msg"],
                ["getByRole('textbox', { name: 'Name' })"],
            ],
            frame_ids=[["module", "main"], ["", "side-panel"], ["frame-1699999", ""], ['x"; $(id)', "`id`"]],
        )
        _, _, run, _, _ = self.crawl("/zones")
        place = "locator('iframe:visible').nth({}).contentFrame()."
        self.assertEqual(
            {x["name"]: x["locator"] for x in run["pages"][0]["locators"]},
            {
                "Save": "locator('#module').contentFrame().getByTestId('save')",  # its id first
                "Speed": "locator('iframe[name=side-panel]').contentFrame().getByLabel('Speed limit')",  # then its name
                "Msg": place.format(2) + "locator('#msg')",  # an id made for this page load
                "Name": place.format(3) + "getByRole('textbox', { name: 'Name' })",  # no plain word: never copied
            },
        )

    def test_a_framed_locator_gives_back_the_code_maps_locator(self):
        for value, css in (
            ("getByTestId('save')", False),
            ("getByRole('button', { name: 'Save' })", False),
            ("#msg", True),
            ("[title='It\\'s \\\\ here']", True),
        ):
            framed = core.in_frame(value, core.frame_prefix(2), css)
            self.assertTrue(framed.startswith("locator('iframe:visible').nth(2).contentFrame()."), framed)
            self.assertEqual(core.frame_tail(framed), value)
        for bare in ("getByTestId('save')", "#msg", "locator('#msg')"):  # no frame: nothing to take off
            self.assertEqual(core.frame_tail(bare), bare)
        named = "locator('#shell').contentFrame().locator('iframe[name=\"m\"]').contentFrame().locator('#msg')"
        self.assertEqual(core.frame_tail(named), "#msg")  # as `generate-locator` prints a nested frame's element

    def test_a_hidden_frame_is_never_entered(self):  # a shell keeps every module mounted and shows one
        self.pages[f"{BASE}/zones"].update(frames=[{"getByRole('textbox', { name: 'Name' })"}, set()], hidden={0})
        _, _, run, b, _ = self.crawl("/zones")
        self.assertNotIn("Name", [x["name"] for x in run["pages"][0]["locators"]])
        self.assertTrue(all(c[5].startswith("iframe:visible >> ") for c in b.evals() if len(c) > 5))

    def module(self):
        """/zones becomes a shell route that mounts the module page /m/zones, which owns the Save and Name locators."""
        con = core.connect()
        with con:
            con.execute("UPDATE codemap SET value='module zones at /m/zones' WHERE page='/zones' AND kind='route'")
            con.execute("UPDATE codemap SET page='/m/zones' WHERE page='/zones' AND label IN ('Save', 'Name')")
        con.close()

    def test_a_module_locator_is_confirmed_in_its_frame_not_by_the_shell(self):
        self.module()  # the shell document holds a `save` test id of its own: that is not the module's Save
        _, _, run, _, _ = self.crawl("/zones")
        self.assertEqual(sorted(x["name"] for x in run["pages"][0]["locators"]), ["Msg", "Name", "Speed"])

    def same_path(self, menu):
        """/alarms becomes a page the shell's menu binds to a module at the same path; `menu` is the menu file. Its
        rows: one of the shell's own (from the menu's folder) and one of the module's, whose text the shell shows too."""
        rows = [
            ("/alarms", "route", "Alarms", "module al at /alarms", menu),
            ("/alarms", "locator", "Left bar", "getByTestId('nav')", "shell/src/Nav.tsx"),
            ("/alarms", "locator", "Menu entry", "getByText('Alarms', { exact: true })", "modules/alarms/Menu.tsx"),
        ]
        con = core.connect()
        with con:
            con.execute("DELETE FROM codemap WHERE page='/alarms'")
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (pg, kind, label, value, src + ":1", "/repo", "frontend", "t", src)
                    for pg, kind, label, value, src in rows
                ],
            )
        con.close()
        both = ["getByTestId('nav')", "getByText('Alarms', { exact: true })"]
        self.pages[f"{BASE}/alarms"] = page(found=both, frames=[["getByTestId('other')"]])  # the shell shows both

    def test_a_module_at_the_shells_own_path_is_not_confirmed_by_the_shells_menu(self):
        """Found live: on a page whose shell path and module path are the same, a module's menu entry was confirmed on
        the shell's left bar, which shows the same words. The menu file's folder is the shell's: a locator from
        outside it is the module's, and only a frame confirms it."""
        self.same_path("shell/public/config.json")
        saved = lambda: {x["name"]: x["locator"] for x in self.crawl("/alarms")[2]["pages"][0]["locators"]}
        self.assertEqual(saved(), {"Left bar": "getByTestId('nav')"})
        self.pages[f"{BASE}/alarms"]["frames"] = [["getByText('Alarms', { exact: true })"]]  # the module shows it
        self.assertEqual(saved()["Menu entry"], f"{FRAME_0}getByText('Alarms', {{ exact: true }})")
        self.pages[f"{BASE}/alarms"]["frames"] = []  # no frame: the module is drawn in the page itself
        self.assertEqual(sorted(saved()), ["Left bar", "Menu entry"])
        self.same_path("public/config.json")  # the menu at the top of the folder: no telling whose a row is
        self.assertEqual(sorted(saved()), ["Left bar", "Menu entry"])

    def test_a_module_drawn_in_the_page_is_checked_in_the_top_document(self):
        self.module()
        self.pages[f"{BASE}/zones"]["frames"] = []  # no frame: the module renders into the shell's own document
        _, _, run, _, _ = self.crawl("/zones")
        self.assertEqual(sorted(x["name"] for x in run["pages"][0]["locators"]), ["Msg", "Save", "Speed"])

    def test_no_frame_eval_when_the_top_document_confirms_all(self):
        self.pages[f"{BASE}/alarms"]["frames"] = [["x"]]
        _, _, _, b, _ = self.crawl("/alarms")
        self.assertEqual([len(c) for c in b.evals()], [5])  # the top document only

    def test_invalid_css_from_the_page_is_unchecked(self):
        self.pages[f"{BASE}/zones"]["invalid"] = {"#msg"}
        self.pages[f"{BASE}/zones"]["found"].discard("#msg")
        _, out, run, _, _ = self.crawl("/zones")
        self.assertEqual((out["unchecked"], out["locators_checked"]), (2, 3))  # getByText, and the CSS the page refused
        self.assertNotIn("Msg", [x["name"] for x in run["pages"][0]["locators"]])

    def test_a_checkpoint_is_written_after_every_page(self):
        seen = []
        f = self.run_dir / ".data/run-init-crawl.json"

        def on_goto(url):
            if url.endswith("/zones"):
                seen.append(json.loads(f.read_text()))

        self.crawl(browser=Browser(self.pages, start=BASE, on_goto=on_goto))
        self.assertEqual(seen[0]["status"], "INCOMPLETE")
        self.assertEqual([p["route"] for p in seen[0]["pages"]], ["/alarms"])

    def test_a_crawl_is_never_cut_short_by_the_marker(self):  # keys an older marker may still hold mean nothing
        marker = self.proj / "qa-out/.active"
        marker.parent.mkdir(exist_ok=True)
        marker.write_text(json.dumps({"expires": time.time() + 3600, "budget": 1, "deadline": time.time() - 5}))
        before = marker.read_text()
        code, _, run, b, _ = self.crawl()
        self.assertEqual((code, run["status"]), (0, "COMPLETED"))
        self.assertEqual(marker.read_text(), before)
        self.assertEqual(b.calls[-1], ["playwright-cli", "-s=qa", "close"])

    def test_sign_in_page_blocks_and_keeps_the_pages_so_far(self):
        self.pages[f"{BASE}/zones"] = page(host="login.microsoftonline.com")
        code, out, run, b, _ = self.crawl()
        self.assertEqual(
            (code, run["status"], run["block_scope"], run["stop_reason"]), (1, "BLOCKED", "session", "blocked")
        )
        self.assertIn("/qa-sdet:qa-login", run["summary"])
        self.assertEqual([p["route"] for p in run["pages"]], ["/alarms"])
        self.assertEqual(b.calls[-1], ["playwright-cli", "-s=qa", "close"])

    def test_page_start_blocker_writes_a_blocked_run_file(self):
        self.pages[BASE] = page(password=True)
        code, out, run, b, _ = self.crawl()
        self.assertEqual((code, out["status"], run["status"], run["block_scope"]), (1, "BLOCKED", "BLOCKED", "session"))
        self.assertEqual(b.gotos(), [])
        ingest.check_run(run)

    def test_http_error_route_is_noted_and_left_out(self):
        self.pages[f"{BASE}/alarms"] = page(status=500)
        _, out, run, _, _ = self.crawl()
        self.assertEqual([p["route"] for p in run["pages"]], ["/zones"])
        self.assertIn("/alarms: HTTP 500", run["notes"])
        self.assertEqual((run["status"], out["loaded"]), ("COMPLETED", 1))

    def test_off_host_landing_is_skipped(self):
        self.pages[f"{BASE}/alarms"] = page(found=["getByTestId('ack')"], host="evil.example.com")
        _, _, run, _, _ = self.crawl()
        self.assertEqual([p["route"] for p in run["pages"]], ["/zones"])
        self.assertIn("/alarms: landed on evil.example.com", run["notes"])

    def test_three_failures_in_a_row_stop_incomplete(self):
        con = core.connect()
        with con:
            for n in range(4):
                for kind, value in (("route", ""), ("locator", "getByTestId('ack')")):
                    con.execute(
                        "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                        (f"/f{n}", kind, "Ack", value, "f", "/repo", "frontend", "t", "s"),
                    )
        con.close()
        fail = {f"{BASE}/f{n}" for n in range(4)}
        code, out, run, b, _ = self.crawl(browser=Browser(self.pages, start=BASE, fail=fail))
        self.assertEqual((code, run["status"]), (0, "INCOMPLETE"))
        self.assertEqual(b.gotos(), [f"{BASE}/alarms", f"{BASE}/f0", f"{BASE}/f1", f"{BASE}/f2"])
        self.assertIn("3 routes in a row failed", run["summary"])


class Discover(Base):
    """`qa-mem discover <run> [<url>] [--depth D] [--max-pages N]`: breadth-first same-host links, read-only."""

    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.run_dir = self.rundir("2026-11-25-discover")

    def discover(self, pages, *args, start=BASE):
        b = Browser(pages)
        with mock.patch.object(subprocess, "run", side_effect=b):
            code, out, err = cli("discover", str(self.run_dir), *args)
        f = self.run_dir / ".data/run-discover.json"
        return code, (json.loads(f.read_text()) if f.exists() else None), b, err

    def test_what_discover_found_is_in_memory_when_it_ends(self):
        code, _, _, err = self.discover({BASE: page(links=[["/app/zones", "Zones"]]), f"{BASE}/zones": page()})
        self.assertEqual(code, 0, err)
        con = core.connect()
        routes = {r for (r,) in con.execute("SELECT route FROM pages")}
        con.close()
        self.assertLessEqual({"/", "/zones"}, routes)  # as for a crawl: no Stop hook reads a background run's file

    def test_discover_is_breadth_first_to_depth(self):
        pages = {
            BASE: page(
                links=[["/app/zones", "Zones"], ["/app/alarms", "Alarms"]],
                states=[["tab", "Active"], ["tab", "Active"], ["button", ""]],
            ),
            f"{BASE}/zones": page(links=[["/app/zones/new", "New zone"]]),
            f"{BASE}/alarms": page(links=[["/app/alarms/history", "History"]]),
            f"{BASE}/zones/new": page(links=[["/app/deep", "Deep"]]),
        }
        code, run, b, err = self.discover(pages, "--depth", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual(b.gotos(), [f"{BASE}/zones", f"{BASE}/alarms"])  # the start page is already open
        # routes under qaBaseUrl (…/app), as the code map, crawl and dispatch read them: found in audit, /app/zones was
        # dispatched to …/app/app/zones and made a second card for /zones
        self.assertEqual([p["route"] for p in run["pages"]], ["/", "/zones", "/alarms"])
        start = run["pages"][0]
        self.assertEqual(
            start["states"], [{"key": "tab: Active", "kind": "tab", "trigger": "Active", "status": "unvisited"}]
        )
        self.assertEqual(
            start["transitions"][0],
            {"to": "/zones", "trigger": "Zones", "kind": "link", "sample_path": "/zones"},
        )
        self.assertEqual(run["pages"][1]["transitions"][0]["to"], "/zones/new")  # depth 2: recorded, not visited
        self.assertEqual((run["mode"], run["status"]), ("map", "COMPLETED"))
        ingest.check_run(run)

    def test_query_string_dropped_and_one_sample_per_detail_pattern(self):
        pages = {
            BASE: page(
                links=[
                    ["/app/incidents/12", "A"],
                    ["/app/incidents/34", "B"],
                    ["/app/list?page=2", "2"],
                    ["/app/list", "List"],
                ]
            )
        }
        _, run, b, _ = self.discover(pages)
        self.assertEqual(b.gotos(), [f"{BASE}/incidents/12", f"{BASE}/list"])
        self.assertEqual(len(run["pages"][0]["transitions"]), 4)  # every link is a transition; one sample is visited

    def test_logout_delete_and_auth_links_never_followed(self):
        pages = {
            BASE: page(
                links=[
                    ["/app/logout", "Log out"],
                    ["/app/items/7/delete", "x"],
                    ["/app/x", "Delete all"],
                    ["/app/oauth/callback", "SSO"],
                    ["/app/Account/LogOff", "Log Off"],  # found in audit: these signed the session out
                    ["/app/log-off", "x"],
                    ["/app/signoff", "x"],
                    ["/app/end-session", "x"],
                    ["/app/session/end", "Sign out"],
                    ["/app/ok", "OK"],
                ]
            )
        }
        _, run, b, _ = self.discover(pages)
        self.assertEqual(b.gotos(), [f"{BASE}/ok"])
        self.assertEqual([t["to"] for t in run["pages"][0]["transitions"]], ["/ok"])

    def test_hash_routes_are_pages_and_a_plain_anchor_is_not(self):  # an app routed by the hash is not one page
        links = [
            ["/app#/zones", "Zones"],
            ["/app#!/alarms", "Alarms"],
            ["/app#/zones/12", "Zone 12"],
            ["/app#/zones/34", "Zone 34"],
            ["/app", "Back to top"],  # what the harvester gives for href="#top": the page itself
        ]
        pages = {BASE: page(links=links), f"{BASE}#/zones": page(states=[["tab", "Active"]])}
        code, run, b, _ = self.discover(pages, "--depth", "1")
        self.assertEqual(code, 0)
        self.assertEqual(b.gotos(), [f"{BASE}#/zones", f"{BASE}#!/alarms", f"{BASE}#/zones/12"])  # a sample per pattern
        self.assertEqual([p["route"] for p in run["pages"]][:2], ["/", "/#/zones"])
        self.assertEqual(
            [(t["to"], t["sample_path"]) for t in run["pages"][0]["transitions"]][:3],
            [("/#/zones", "/#/zones"), ("/#!/alarms", "/#!/alarms"), ("/#/zones/12", "/#/zones/12")],
        )
        self.assertEqual(run["pages"][1]["states"][0]["key"], "tab: Active")

    def test_a_start_url_keeps_its_hash_route(self):
        pages = {f"{BASE}#/zones": page(links=[["/app#/zones/12", "Zone 12"]])}
        b = Browser(pages)
        with mock.patch.object(subprocess, "run", side_effect=b):
            cli("discover", str(self.run_dir), f"{BASE}#/zones", "--depth", "0")
        run = json.loads((self.run_dir / ".data/run-discover.json").read_text())
        self.assertEqual([p["route"] for p in run["pages"]], ["/#/zones"])

    def test_a_sign_in_or_sign_out_hash_route_is_never_followed(self):
        links = [
            ["/app#/login", "Sign in"],
            ["/app#/oauth/callback", "SSO"],
            ["/app#/account/logout", "Bye"],
            ["/app#/ok", "OK"],
        ]
        _, run, b, _ = self.discover({BASE: page(links=links)})
        self.assertEqual(b.gotos(), [f"{BASE}#/ok"])
        self.assertEqual([t["to"] for t in run["pages"][0]["transitions"]], ["/#/ok"])

    def test_off_host_links_skipped(self):
        pages = {
            BASE: page(links=[["//evil.example.com/x", "x"], ["https://evil.example.com/y", "y"], ["app/rel", "r"]])
        }
        _, run, b, _ = self.discover(pages)
        self.assertFalse([c for c in b.calls if any("evil" in a for a in c)])
        self.assertEqual(run["pages"][0]["transitions"], [])

    def test_a_link_outside_qa_base_url_is_no_route_of_the_app(self):  # found in audit: the portal's / merged with /app
        pages = {
            BASE: page(links=[["/", "Portal"], ["/other/x", "Other"], ["/application", "A"], ["/app/ok", "OK"]]),
            "https://qa.example.com/": page(states=[["tab", "Portal news"]]),
            f"{BASE}/ok": page(),
        }
        code, run, b, err = self.discover(pages, "--depth", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual(b.gotos(), [f"{BASE}/ok"])  # a route is opened at qaBaseUrl + route: / would be /app
        self.assertEqual([p["route"] for p in run["pages"]], ["/", "/ok"])
        self.assertEqual([t["to"] for t in run["pages"][0]["transitions"]], ["/ok"])
        self.assertEqual(run["pages"][0]["states"], [])

    def test_frame_states_land_on_the_shell_page_and_frame_links_do_not(self):
        # a shell page: its module's tabs are states of the page users open; the module's own URLs are not pages
        shell = page(states=[["tab", "Shell tab"]], hidden={0}, frame_states=[[["tab", "Hidden"]], [["tab", "Active"]]])
        code, run, _, _ = self.discover({BASE: shell}, "--depth", "0")
        self.assertEqual((code, run["status"]), (0, "COMPLETED"))
        self.assertEqual([s["key"] for s in run["pages"][0]["states"]], ["tab: Shell tab", "tab: Active"])
        self.assertEqual(run["pages"][0]["transitions"], [])
        self.assertNotIn("failed", run["notes"])  # the frame past the last shown one is no failure

    def test_a_state_that_deletes_or_signs_out_is_left_out(self):  # an explorer opened "Delete" on a record
        shell = page(
            states=[["menuitem", "Delete zone"], ["menuitem", "Sign out"], ["tab", "Active"]],
            frame_states=[[["menuitem", "Remove member"]]],
        )
        code, run, _, err = self.discover({BASE: shell})
        self.assertEqual(code, 0, err)
        self.assertEqual([s["key"] for s in run["pages"][0]["states"]], ["tab: Active"])

    def test_a_third_party_frames_states_are_left_out(self):  # an embedded player or map widget is not the app
        shell = page(
            frame_states=[[["tab", "Ours"]], [["menuitem", "Theirs"]]],
            frame_hosts=["qa.example.com", "cdn.example.net"],
        )
        _, run, _, _ = self.discover({BASE: shell}, "--depth", "0")
        self.assertEqual([s["key"] for s in run["pages"][0]["states"]], ["tab: Ours"])

    def test_stops_at_max_pages(self):
        pages = {
            BASE: page(links=[[f"/app/p{n}", str(n)] for n in range(10)]),
            **{f"{BASE}/p{n}": page() for n in range(10)},
        }
        _, run, b, _ = self.discover(pages, "--max-pages", "3")
        self.assertEqual(len(run["pages"]), 3)
        self.assertEqual(len(b.gotos()), 2)

    def test_url_outside_allowed_hosts_refused_before_the_browser(self):
        code, run, b, _ = self.discover({}, "https://evil.example.com/")
        self.assertEqual((code, run, b.calls), (2, None, []))

    def test_a_blocked_start_page_blocks_the_discover(self):
        code, run, b, _ = self.discover({BASE: page(status=403)})
        self.assertEqual((code, run["status"], run["block_scope"]), (1, "BLOCKED", "page"))


class LocatorCap(Base):
    def test_two_hundred_confirmed_locators_on_one_page_survive_ingest(self):
        con = core.connect()
        locs = [{"name": f"L{n}", "locator": f"getByTestId('l{n}')"} for n in range(200)]
        ingest.ingest(
            con,
            {
                "run_id": "map-1",
                "mode": "map",
                "target": BASE,
                "build": "1.0",
                "status": "COMPLETED",
                "summary": "s",
                "pages": [{"route": "/zones", "locators": locs}],
            },
        )
        self.assertEqual(con.execute("SELECT count(*) FROM locators WHERE page='/zones'").fetchone()[0], 200)
        con.close()


if __name__ == "__main__":
    unittest.main()
