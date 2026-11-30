"""Locators mode: `qa-mem dispatch --mode locators` hands an explorer the page's code-map locators nobody confirmed yet,
`qa-mem locators-check` confirms them in the page as the browser shows it and writes the run file, and `qa-mem locators`
lists both sides. A fake playwright-cli (test_crawl's) stands in for the browser."""

import json
import re
import subprocess
import unittest
from unittest import mock

from test_crawl import BASE, CFG, Browser, page

from support import Base, cli

from qa_sdet import core, ingest

PLAN = {"kind": "explore", "title": "/zones", "tickets": [], "cases": [], "questions": []}
ROWS = [
    ("/zones", "route", "Zones", "", "src/zones/Zones.tsx:1"),
    ("/zones", "locator", "Add zone", "getByRole('button', { name: 'Add zone' })", "src/zones/Zones.tsx:8"),
    ("/zones", "locator", "Msg", "#msg", "src/zones/Zones.tsx:30"),
    ("/zones", "locator", "Hi", "getByTestId('hi').first()", "src/zones/Zones.tsx:31"),  # a form code can't check
    ("/zones", "locator", "Save", "this.page.getByTestId('save')", "src/zones/ZoneDialog.tsx:12"),
    ("/zones", "locator", "Speed", "getByLabel('Speed limit')", "src/zones/ZoneDialog.tsx:20"),
]


class LocatorsMode(Base):
    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.run_dir = self.rundir("2026-11-28-zones", plan=PLAN)
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(pg, kind, label, value, file, "/repo", "frontend", "t", file.split(":")[0]) for pg, kind, label, value, file in ROWS],
            )  # fmt: skip
        con.close()
        self.pages = {BASE: page(), f"{BASE}/zones": page(found=["getByRole('button', { name: 'Add zone' })", "#msg"])}

    def dispatch(self, *more):
        code, out, err = cli("dispatch", str(self.run_dir), "--route", "/zones", "--mode", "locators", *more)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def check(self, *more, browser=None, slug="zones-locators"):
        """(exit code, stdout + stderr, the run file, the browser) of one `qa-mem locators-check`."""
        browser = browser or Browser(self.pages, start=f"{BASE}/zones")
        with mock.patch.object(subprocess, "run", side_effect=browser):
            code, out, err = cli("locators-check", str(self.run_dir), "--slug", slug, *more)
        f = self.run_dir / f".data/run-{slug}.json"
        return code, out + err, (json.loads(f.read_text()) if f.exists() else None), browser

    def test_the_brief_names_every_locator_still_to_confirm_and_nothing_to_test(self):
        """Found live: explore mode was used to confirm locators, at about 15 minutes and 200k tokens a page: the card
        showed 15 of a page's 137 mapped locators and the explorer hunted bugs besides. The locators brief lists what
        is still to confirm, by the file each comes from, and no card."""
        d = self.dispatch()
        self.assertEqual((d["mode"], d["slug"], d["case_count"]), ("locators", "zones-locators", 0))
        marker = json.loads((self.run_dir.parent / ".active").read_text())
        self.assertEqual(marker["mode"], "locators")  # the guard refuses such a run a click on Delete or Remove
        brief = (self.run_dir / ".data/brief-zones-locators.md").read_text()
        self.assertIn("\nmode: locators\n", brief)
        self.assertIn("## Locators to confirm: 4 (of 5 mapped, 0 confirmed; 1 more the tool can't check)", brief)
        self.assertIn("- src/zones/ZoneDialog.tsx: Save; Speed\n", brief)
        self.assertIn("- src/zones/Zones.tsx: Add zone; Msg\n", brief)
        for part in ("## Card", "UNTRIED", "FROM CODE", "getByTestId"):  # nothing to test with, no locator to retype
            self.assertNotIn(part, brief)
        run_id = re.search(r"^run_id: (\S+)$", brief, re.M).group(1)
        self.assertTrue(run_id.startswith("locators-zones-locators-"), run_id)

    def test_a_check_confirms_what_the_page_shows_and_the_tool_writes_the_run_file(self):
        self.dispatch()
        code, out, run, b = self.check("--build", "1.43.0")
        self.assertEqual(code, 0, out)
        # one set of totals, as `qa-mem locators` counts them (found live: 63 of 109 here, 68 of 137 there)
        self.assertIn(
            "locators-check: 2 new, 2 of 5 confirmed; 2 left to find, 1 the tool can't check\nMISSING: Save; Speed\n",
            out,
        )
        brief = (self.run_dir / ".data/brief-zones-locators.md").read_text()
        self.assertEqual(
            (run["mode"], run["status"], run["build"], run["target"], run["run_id"]),
            ("map", "INCOMPLETE", "1.43.0", "/zones", re.search(r"^run_id: (\S+)$", brief, re.M).group(1)),
        )
        self.assertEqual(run["env"]["url"], f"{BASE}/zones")  # the URL it opened; `target` is the route, as any run's
        self.assertEqual(
            {x["name"]: x["locator"] for x in run["pages"][0]["locators"]},
            {"Add zone": "getByRole('button', { name: 'Add zone' })", "Msg": "#msg"},
        )
        # the explorer opened the dialog: it sits in the module's frame, and only the two still missing are asked for
        self.pages[f"{BASE}/zones"].update(
            frames=[["this.page.getByTestId('save')", "getByLabel('Speed limit')"]],
            frame_ids=[["module", ""]],
            many={"getByLabel('Speed limit')"},
        )
        code, out, run, b = self.check()
        self.assertIn("locators-check: 2 new, 4 of 5 confirmed; 0 left to find, 1 the tool can't check\n", out)
        self.assertEqual(
            [len(json.loads(re.search(r"const spec = (\[.*?\]);", c[4]).group(1))) for c in b.evals()], [2, 2]
        )
        self.assertEqual(
            {x["name"]: x["locator"] for x in run["pages"][0]["locators"]},
            {
                "Add zone": "getByRole('button', { name: 'Add zone' })",
                "Msg": "#msg",
                "Save": "locator('#module').contentFrame().getByTestId('save')",
                "[several] Speed": "locator('#module').contentFrame().getByLabel('Speed limit')",
            },
        )
        self.assertEqual(run["build"], "1.43.0")  # kept from the first call
        code, out, run, b = self.check("--done", "the Import dialog: it uploads")
        self.assertEqual((code, run["status"], b.evals()), (0, "COMPLETED", []), out)  # nothing left to look for
        self.assertEqual(run["summary"], "4 of 5 mapped locators confirmed; 1 the tool can't check")
        self.assertEqual(
            run["notes"],
            "4 of 5 mapped locators confirmed; 1 the tool can't check. Stayed closed: the Import dialog: it uploads. "
            "Writes sent: not known (no request log: run body-check --all before --done)",
        )
        self.assertEqual(cli("ingest", str(self.run_dir / ".data/run-zones-locators.json"))[0], 0)
        con = core.connect()
        self.assertEqual(con.execute("SELECT count(*) FROM locators WHERE page='/zones' AND stale=0").fetchone()[0], 4)
        self.assertEqual(con.execute("SELECT build FROM pages WHERE route='/zones'").fetchone()[0], "1.43.0")
        con.close()
        again = self.dispatch()  # what memory holds is not asked for twice
        brief = (self.run_dir / f".data/brief-{again['slug']}.md").read_text()
        self.assertIn("## Locators to confirm: 0 (of 5 mapped, 4 confirmed;", brief)
        self.assertEqual(
            cli("locators", "/zones")[1].splitlines()[0],
            "LOCATORS /zones: 4 of 5 mapped locators confirmed on build 1.43.0",
        )
        # the frame its openers sit in: an explorer clicking a bare locator in a framed page matched nothing (found live)
        self.assertIn("FRAME: this page loads in a frame: put `locator('#module').contentFrame().` in front of", brief)

    def test_a_locators_run_takes_no_case_and_leaves_the_pages_test_run_alone(self):
        plan = {**PLAN, "kind": "ticket", "tickets": [{"key": "PROJ-1", "acs": []}]}
        plan["cases"] = [{"id": "TC-1", "ticket": "PROJ-1", "route": "/zones", "title": "Saves", "steps": ["x"]}]
        (self.run_dir / ".data/plan.json").write_text(json.dumps(plan))
        tested = {"run_id": "ticket-zones-1", "build": "1.43.0", "status": "COMPLETED", "pages": [{"route": "/zones"}]}
        tested["cases"] = [{"id": "TC-1", "status": "PASS", "actual": "saved"}]
        (self.run_dir / ".data/run-zones.json").write_text(json.dumps(tested))
        d = self.dispatch()
        self.assertEqual((d["slug"], d["case_count"], d["held"]), ("zones-locators", 0, 0))
        self.assertNotIn("TC-1", (self.run_dir / ".data/brief-zones-locators.md").read_text())
        self.check("--build", "1.43.0")
        self.dispatch()  # again: the tool's earlier file is no earlier test result to carry over
        self.assertEqual(sorted(p.name for p in (self.run_dir / ".data").glob("prior-*")), [])
        self.assertEqual(json.loads((self.run_dir / ".data/run-zones.json").read_text()), tested)

    def test_the_coordinator_goes_on_and_the_report_renders_after_a_locators_run(self):
        self.dispatch()
        self.check("--build", "1.43.0")
        self.check("--done", "nothing")
        code, out, err = cli("next-action", str(self.run_dir), "zones-locators")
        self.assertEqual((code, json.loads(out)["action"]), (0, "continue"), err)
        code, out, err = cli("report", str(self.run_dir))
        self.assertEqual(code, 0, err)
        report = (self.run_dir / "REPORT.md").read_text()
        self.assertIn(
            "2 of 5 mapped locators confirmed; not found in the states opened: Save; Speed; 1 the tool", report
        )

    def test_done_saves_the_writes_the_run_sent_in_its_run_file(self):
        """Found live: explorers quoted the WRITES SENT and TELEMETRY lines from memory, and nothing in the run folder
        could check them. `--done` reads the request log body-check saved and keeps both in the run file."""
        self.dispatch()
        self.check()
        (self.run_dir / ".data/requests-zones-locators.log").write_text(
            "1. [POST] https://qa.example.com/v1/traces => [200] OK\n"
            "2. [POST] https://qa.example.com/v1/traces => [200] OK\n"
            "3. [GET] https://qa.example.com/api/zones => [200] OK\n"
        )
        code, out, run, _ = self.check("--done", "nothing")
        self.assertEqual(code, 0, out)
        self.assertIn("WRITES SENT: none (fetch and XHR calls; a form posted as a page load is not listed)\n", out)
        self.assertIn("TELEMETRY (the page's own traces, metrics and logs: no app data): POST /v1/traces (×2)\n", out)
        self.assertTrue(
            run["notes"].endswith("Stayed closed: nothing. Writes sent: none; telemetry: POST /v1/traces (×2)"),
            run["notes"],
        )
        with (self.run_dir / ".data/requests-zones-locators.log").open("a") as f:
            f.write("4. [PUT] https://qa.example.com/api/zones/7 => [200] OK\n")
        run = self.check("--done", "nothing")[2]
        self.assertIn("Writes sent: PUT /api/zones/:id;", run["notes"])

    def test_a_locator_memory_has_by_the_frames_place_is_saved_again_by_the_frames_id(self):
        """Found live: 189 locators saved by the frame's place before the crawl read frame ids were never saved
        again, because a locators run skips what memory has. It looks for those too, and saves the ones it finds in
        a frame with an id; they still count as confirmed all along."""
        place = "locator('iframe:visible').nth(0).contentFrame()."
        con = core.connect()
        page = {"route": "/zones", "locators": [{"name": "Msg (old)", "locator": f"{place}locator('#msg')"}]}
        ingest.ingest(con, {"run_id": "r0", "build": "1.43.0", "pages": [page]})
        con.close()
        self.pages[f"{BASE}/zones"].update(found=[], frames=[["#msg"]], frame_ids=[["module", ""]])
        self.dispatch()
        code, out, run, b = self.check("--build", "1.43.0")
        self.assertIn("locators-check: 0 new, 1 of 5 confirmed; 3 left to find, 1 the tool can't check", out)
        self.assertIn("1 saved again by its frame's id", out)
        self.assertEqual(
            run["pages"][0]["locators"],
            [{"name": "Msg", "locator": "locator('#module').contentFrame().locator('#msg')"}],
        )
        cli("ingest", str(self.run_dir / ".data/run-zones-locators.json"))
        con = core.connect()
        self.assertEqual([r[0] for r in con.execute("SELECT name FROM locators WHERE page='/zones'")], ["Msg"])
        con.close()
        code, out, run, b = self.check()
        self.assertNotIn("saved again", out)  # once

    def test_a_run_that_opens_a_record_teaches_the_way_into_the_detail_page(self):
        """Found on review: the tool wrote its start page as a full URL. Under a qaBaseUrl with a path that is no
        route memory knows, so the way into a detail page it learned led nowhere."""
        from qa_sdet import gaps

        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [("/zones/:id", "route", "Zone", "", "d.tsx:1", "/repo", "frontend", "t", "d.tsx"),
                 ("/zones/:id", "locator", "Edit", "getByTestId('edit')", "d.tsx:2", "/repo", "frontend", "t", "d.tsx")],
            )  # fmt: skip
        con.close()
        code, out, err = cli(
            "dispatch",
            str(self.run_dir),
            "--route",
            "/zones",
            "--mode",
            "locators",
            "--open-record",
            "--target-route",
            "/zones/:id",
        )
        self.assertEqual(code, 0, err)
        slug = json.loads(out)["slug"]
        self.pages[f"{BASE}/zones"] = page(found=["getByTestId('edit')"])  # the record's page, once opened
        run = self.check("--build", "1.43.0", slug=slug)[2]
        self.assertEqual((run["target"], run["pages"][0]["route"]), ("/zones", "/zones/:id"))
        self.check("--done", "nothing", slug=slug)
        cli("ingest", str(self.run_dir / f".data/run-{slug}.json"))
        con = core.connect()
        data = json.loads(gaps.gaps(con, as_json=True))
        con.close()
        self.assertEqual(data["needs_id"], [])
        self.assertEqual(next(p for p in data["pages"] if p["route"] == "/zones/:id")["entry_route"], "/zones")

    def test_done_says_what_was_not_found(self):
        self.dispatch()
        self.check()
        code, out, run, _ = self.check("--done", "")
        self.assertEqual((code, run["status"]), (0, "COMPLETED"), out)
        self.assertEqual(
            run["summary"],
            "2 of 5 mapped locators confirmed; not found in the states opened: Save; Speed; 1 the tool can't check",
        )

    def test_a_check_needs_the_brief_of_a_locators_run(self):
        code, out, run, b = self.check()  # no dispatch
        self.assertEqual((code, run, b.calls), (2, None, []), out)
        self.assertIn("brief-zones-locators.md", out)
        cli("dispatch", str(self.run_dir), "--route", "/zones", "--mode", "explore")
        code, out, run, b = self.check(slug="zones")  # an explore run's file is the explorer's to write
        self.assertEqual((code, run, b.calls), (2, None, []), out)
        self.assertIn("mode: locators", out)

    def test_a_sign_in_page_or_a_closed_browser_is_said_not_counted_as_nothing_found(self):
        self.dispatch()
        self.pages[f"{BASE}/zones"]["password"] = True
        code, out, run, _ = self.check()
        self.assertEqual((code, run["status"], run["block_scope"]), (1, "BLOCKED", "session"), out)
        self.assertIn("session expired, run /qa-sdet:qa-login", out)
        closed = mock.Mock(
            side_effect=lambda cmd, **kw: mock.Mock(returncode=1, stdout="", stderr="Browser 'qa' is not open")
        )
        with mock.patch.object(subprocess, "run", closed):
            code, out, err = cli("locators-check", str(self.run_dir), "--slug", "zones-locators")
        self.assertEqual(code, 1, out + err)
        self.assertIn("is not open", out + err)

    def test_a_page_that_never_opened_is_closed_as_blocked(self):
        self.dispatch()
        code, out, run, b = self.check("--blocked", "the target answered HTTP 404", "--scope", "page")
        self.assertEqual((code, b.calls), (0, []), out)
        self.assertEqual(
            (run["status"], run["block_scope"], run["stop_reason"], run["summary"]),
            ("BLOCKED", "page", "blocked", "the target answered HTTP 404"),
        )
        self.assertEqual(self.check("--blocked", "x", "--scope", "moon")[0], 2)

    def test_a_shell_page_and_its_module_page_count_their_confirmations_together(self):
        """Found live: a shell route and the module page it mounts map the same locators, but each counted only what
        was confirmed under its own route, so the module page looked like the page with the most left to confirm."""
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                ("/shell/zones", "route", "Zones", "module zones at /zones", "menu.json:3", "/repo", "frontend", "t", "menu.json"),
            )  # fmt: skip
        page = {"route": "/shell/zones", "locators": [{"name": "Msg", "locator": "#msg"}]}
        ingest.ingest(con, {"run_id": "r1", "build": "1.43.0", "pages": [page]})
        con.close()
        for route in ("/zones", "/shell/zones"):
            self.assertIn("LOCATORS", cli("locators", route)[1], route)
            self.assertIn(": 1 of 5 mapped locators confirmed", cli("locators", route)[1], route)
        self.assertIn("\nOPENED AS: /shell/zones (the module page is shown there)\n", cli("locators", "/zones")[1])
        self.assertNotIn("OPENED AS", cli("locators", "/shell/zones")[1])

    def test_a_module_route_the_menu_does_not_name_is_opened_at_its_area_in_the_shell(self):
        """Found live: the module router mounts an area at /admin/x-admin/..., the shell serves it at /admin/x/...,
        and a module route no menu item names answered 404 when opened as it is. The menu's own bindings show the
        swap: each item's module path and shell path share their end and differ in the area before it."""
        from qa_sdet import codemap, crawl, gaps

        rows = [
            ("/admin/x/zones", "route", "Zones", "module z at /admin/x-admin/zones"),
            ("/admin/x/alarms", "route", "Alarms", "module a at /admin/x-admin/alarms"),
            ("/d/c", "route", "C", "module c at /a-b/c"),
            ("/admin/x-admin/zones", "route", "Zones module", ""),  # the module router's own route of a menu item
            ("/admin/x-admin/zones/import", "route", "Import", ""),  # one no menu item names
            ("/admin/x-admin/zones/import", "locator", "Upload", "getByTestId('upload')"),
            ("/a-b/c/history", "route", "History", ""),
            ("/home", "route", "Home", "module h at /m/home"),  # /m is served at the root here ...
            ("/reports/daily", "route", "Daily", "module d at /m/daily"),  # ... and under /reports here: no swap
            ("/m/other", "route", "Other", ""),
        ]
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/r.tsx:1", "/repo", "frontend", "t", "src/r.tsx") for r in rows],
            )
        self.assertEqual(codemap.shell_alias(con, "/admin/x-admin/zones/import"), ["/admin/x/zones/import"])
        self.assertEqual(codemap.shell_alias(con, "/a-b/c/history"), ["/d/c/history"])
        self.assertEqual(codemap.shell_alias(con, "/m/other"), [])  # two swaps for one area: none is guessed
        self.assertIn("Upload", {x["label"] for x in codemap.codemap_rows(con, "/admin/x/zones/import")})
        plan, skipped = crawl._crawl_plan(con, (), BASE)
        mine = [p for p in plan if p[0] != "/zones"]  # the setup's own page
        self.assertEqual([p[0] for p in mine], ["/admin/x/zones/import"])
        self.assertEqual(mine[0][3], {0})  # the module's locator: only its frame confirms it
        opened = [x.split(":")[0] for x in skipped]
        self.assertFalse([x for x in opened if x.startswith(("/admin/x-admin", "/a-b"))], skipped)  # never opened as is
        self.assertEqual(
            [p[0] for p in crawl._crawl_plan(con, ("/admin/x-admin/zones/import",), BASE)[0]], ["/admin/x/zones/import"]
        )
        ingest.ingest(con, {"run_id": "r1", "build": "1.43.0", "pages": [{"route": "/a-b/c/history"}]})
        self.assertIn("/a-b/c/history", gaps.gaps(con))  # its shell route is no page yet: it stays listed
        con.close()
        code, out, err = cli(
            "dispatch", str(self.run_dir), "--route", "/admin/x-admin/zones/import", "--mode", "locators"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["target"], f"{BASE}/admin/x/zones/import")

    def test_a_menu_item_at_an_area_root_gives_the_swap_to_the_pages_under_it(self):
        """Found live: the menu binds only area roots (/admin/x -> /admin/x-admin), which share no end, and the pages
        under them have locator rows but no route row: none got a shell path, and the crawl opened them as they are
        (a 'Page not found' page)."""
        from qa_sdet import codemap, crawl

        rows = [
            ("/admin/x", "route", "Admin", "module ax at /admin/x-admin"),
            ("/admin/x-admin/reports", "locator", "Run", "getByTestId('run')"),  # no route row of its own
            ("/modules/a.html", "locator", "A", "getByTestId('a')"),  # a page no binding's area holds
        ]
        con = core.connect()
        with con:
            con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [(*r, "src/r.tsx:1", "/repo", "frontend", "t", "src/r.tsx") for r in rows],
            )
        self.assertEqual(codemap.shell_alias(con, "/admin/x-admin/reports"), ["/admin/x/reports"])
        self.assertEqual(codemap.shell_alias(con, "/admin/x-admin"), ["/admin/x"])  # the binding itself
        self.assertEqual(codemap.shell_alias(con, "/modules/a.html"), [])
        given = crawl._crawl_plan(con, ("/admin/x-admin/reports",), BASE)[0]
        self.assertEqual([(p[0], p[3]) for p in given], [("/admin/x/reports", {0})])  # its frame confirms it
        con.close()

    def test_locators_with_no_route_gives_every_pages_totals(self):
        """Found live: to count what was confirmed the coordinator read the memory DB with sqlite3, which the guard
        held back, and totals could not be compared between rounds."""
        con = core.connect()
        place = "locator('iframe:visible').nth(0).contentFrame()."
        page = {"route": "/zones", "locators": [{"name": "Msg", "locator": f"{place}locator('#msg')"}]}
        ingest.ingest(con, {"run_id": "r1", "build": "1.43.0", "pages": [page]})
        con.close()
        out = cli("locators")[1]
        self.assertIn("LOCATORS on build 1.43.0: 1 of 5 mapped locators confirmed on 1 page", out)
        self.assertIn("\n/zones: 1 of 5 confirmed, 1 the tool can't check, 1 saved by its frame's place\n", out + "\n")
        self.assertIn("VERIFIED IN MEMORY: 1 locator on 1 page", out)

    def test_locators_lists_what_is_confirmed_and_what_is_not(self):
        code, out, _ = cli("locators", "/zones")
        self.assertEqual(code, 0)
        self.assertIn("LOCATORS /zones: 0 of 5 mapped locators confirmed on this build", out)
        self.dispatch()
        self.check("--build", "1.43.0")
        cli("ingest", str(self.run_dir / ".data/run-zones-locators.json"))
        out = cli("locators", "/zones")[1]
        self.assertIn("LOCATORS /zones: 2 of 5 mapped locators confirmed on build 1.43.0", out)
        self.assertIn("NOT CONFIRMED (3):\n", out)
        self.assertIn("- Save = this.page.getByTestId('save')  (src/zones/ZoneDialog.tsx:12)\n", out)
        self.assertIn("- Hi = getByTestId('hi').first()  (src/zones/Zones.tsx:31; a form the tool can't check)\n", out)
        self.assertIn("CONFIRMED (2): Add zone; Msg", out)
        self.assertIn("no code-map locators for '/nope'", cli("locators", "/nope")[1])

    def test_a_run_on_a_new_build_looks_again_for_what_memory_confirmed_on_the_old_one(self):
        """locators-check is told the build page-start read: what memory confirmed on another build is not confirmed
        on this one, so it is looked for, never counted as found."""
        self.dispatch()
        self.check("--build", "1.43.0")
        self.check("--done", "nothing")
        self.assertEqual(cli("ingest", str(self.run_dir / ".data/run-zones-locators.json"))[0], 0)
        self.pages[f"{BASE}/zones"] = page(found=["#msg"])  # 1.44.0: Add zone is gone
        slug = self.dispatch()["slug"]
        code, out, run, b = self.check("--build", "1.44.0", slug=slug)
        self.assertIn("locators-check: 1 new, 1 of 5 confirmed; 3 left to find", out)
        self.assertIn("MISSING: Add zone", out)
        code, out, run, b = self.check("--done", "nothing", slug=slug)
        self.assertTrue(run["summary"].startswith("1 of 5 mapped locators confirmed"), run["summary"])

    def test_two_locators_with_one_label_are_both_kept_in_memory(self):
        """A label is what an element is ("Save button"): two dialogs' Save buttons share one. Memory keeps a page's
        locators by name, so the run file names each apart, and both stay confirmed."""
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                ("/zones", "locator", "Save", "getByTestId('filter-save')", "src/zones/Filters.tsx:4", "/repo",
                 "frontend", "t", "src/zones/Filters.tsx"),
            )  # fmt: skip
        con.close()
        self.pages[f"{BASE}/zones"] = page(found=["this.page.getByTestId('save')", "getByTestId('filter-save')"])
        self.dispatch()
        self.check("--build", "1.43.0")
        code, out, run, b = self.check("--done", "nothing")
        self.assertEqual(len({x["name"] for x in run["pages"][0]["locators"]}), 2, run["pages"][0]["locators"])
        self.assertEqual(cli("ingest", str(self.run_dir / ".data/run-zones-locators.json"))[0], 0)
        self.assertEqual(
            cli("locators", "/zones")[1].splitlines()[0],
            "LOCATORS /zones: 2 of 6 mapped locators confirmed on build 1.43.0",
        )


if __name__ == "__main__":
    unittest.main()
