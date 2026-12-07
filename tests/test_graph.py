"""The cross-app links the code map gives: shell menu bindings and the entry chain of detail routes, built from the code
map's rows and the stored transitions; and what cards and gaps show from them. Hints, never oracles."""

import json
import unittest
from unittest import mock

from support import MemBase, cli, core

from qa_sdet import cards, codemap, gaps, ingest, locators, memory


class GraphCase(MemBase):
    def row(self, page, kind, label, value, src="src/x.jsx", repo="/repo", area="frontend"):
        with self.con:
            if page != "*":
                self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (page,))
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (page, kind, label, value, f"{src}:1", repo, area, core.now(), src),
            )

    def calls(self, page, *values, src=None):
        for i, v in enumerate(values):
            self.row(page, "api", f"call {i}", v, src or f"src{page}.jsx")

    def mount(self, shell, module, mid="m1"):
        self.row(shell, "route", "Daily", f"module {mid} at {module}", "public/config.json")

    def bug(self, page, symptom, endpoint=None, status="OPEN"):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{page}-{symptom}",
                "build": "1",
                "pages": [{"route": page}],
                "bugs": [
                    {
                        "route": page,
                        "title": symptom,
                        "symptom": symptom,
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                        **({"endpoint": endpoint} if endpoint else {}),
                    }
                ],
            },
        )
        h = core.bug_hash(page, symptom)
        with self.con:
            self.con.execute("UPDATE bugs SET status=? WHERE hash=?", (status, h))
        return h


class ShellModules(GraphCase):
    """The shell menu's `module <id> at <url>` route row binds a shell route to its module page: one page."""

    def setUp(self):
        super().setUp()
        self.mount("/reports/daily", "/m/daily")
        self.row("/m/daily", "locator", "Date from", "getByLabel('Date from')", "src/Daily.jsx")
        self.row("/m/daily", "rule", "speed", "min 0, max 130", "src/Daily.jsx")
        self.calls("/m/daily", "POST /api/zones", src="src/Daily.jsx")
        self.row("*", "rule", "POST /api/zones speed", "integer, min 0, max 150", "routes/zones.js", area="backend")

    def test_the_binding_reads_both_ways(self):
        self.assertEqual(codemap.module_target(self.con, "/reports/daily"), "/m/daily")
        self.assertEqual(codemap.shell_alias(self.con, "/m/daily"), ["/reports/daily"])
        self.assertIsNone(codemap.module_target(self.con, "/m/daily"))
        self.assertEqual(codemap.shell_alias(self.con, "/reports/daily"), [])

    def test_a_url_with_a_host_or_query_binds_to_its_path(self):
        self.mount("/home", "https://qa.example/m/home?x=1", "m0")
        self.assertEqual(codemap.module_target(self.con, "/home"), "/m/home")

    def test_cyclic_mounts_stop_after_one_hop(self):
        self.mount("/a", "/b")
        self.mount("/b", "/a")
        self.assertEqual(codemap.module_target(self.con, "/a"), "/b")
        self.assertEqual(len(codemap.codemap_rows(self.con, "/a")), 2)  # /a's route row and /b's: nothing chained
        self.assertIn("PAGE /a", cards.card(self.con, "/a"))

    def test_the_shell_route_has_its_modules_rows_and_the_backend_rules(self):
        rows = codemap.codemap_rows(self.con, "/reports/daily")
        self.assertEqual(
            {(x["page"], x["kind"]) for x in rows},
            {
                ("/reports/daily", "route"),
                ("/m/daily", "locator"),
                ("/m/daily", "rule"),
                ("/m/daily", "api"),
                ("*", "rule"),
            },
        )
        self.assertIn("/m/daily", codemap.code(self.con, "/reports/daily"))

    def test_the_card_of_the_shell_route_is_not_empty(self):
        card = cards.card(self.con, "/reports/daily")
        self.assertIn("MODULE: m1 at /m/daily", card)
        self.assertIn("getByLabel('Date from')", card)
        self.assertIn("speed: min 0, max 130", card)
        self.assertIn("UNTESTED TARGETS", card)
        self.assertNotIn("MODULE:", cards.card(self.con, "/m/daily"))

    def test_a_bug_on_an_endpoint_the_module_calls_shows_on_the_shell_card(self):
        self.calls("/zones/new", "POST /api/zones")
        ingest.ingest(
            self.con,
            {
                "run_id": "r1",
                "build": "1",
                "pages": [{"route": "/zones/new"}],
                "bugs": [
                    {
                        "route": "/zones/new",
                        "title": "speed 131 saved",
                        "symptom": "speed 131 saved",
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                        "endpoint": "POST /api/zones",
                    }
                ],
            },
        )
        self.assertIn(core.bug_hash("/zones/new", "speed 131 saved"), cards.card(self.con, "/reports/daily"))

    def test_the_module_page_is_hidden_from_gaps_and_the_shell_route_stands_for_both(self):
        out = gaps.gaps(self.con)
        self.assertNotIn("/m/daily", out)
        self.assertIn("/reports/daily", out)
        self.assertIn("untested field", next(x for x in out.splitlines() if "/reports/daily" in x))
        pages = json.loads(gaps.gaps(self.con, as_json=True))["pages"]
        self.assertEqual([p["route"] for p in pages], ["/reports/daily"])
        self.assertEqual(
            pages[0]["tier"], "new, with forms"
        )  # the module's rule and write call count for the shell route

    def test_the_card_of_a_shell_route_reads_its_module_pages_memory_as_gaps_does(self):
        """Found by audit: gaps counted a module page's coverage, states and questions for its shell route, while the
        shell route's card left them out."""
        doc = {
            "run_id": "r-m",
            "mode": "explore",
            "target": "/m/daily",
            "build": "1",
            "status": "COMPLETED",
            "summary": "s",
            "questions": ["Should the date range cap at 31 days?"],
            "pages": [
                {
                    "route": "/m/daily",
                    "facts": [{"kind": "rule", "text": "Date from must precede Date to"}],
                    "coverage": [{"target": "Date from", "heuristic": "boundary", "result": "pass"}],
                    "states": [{"key": "export-dialog", "kind": "dialog", "trigger": "Export", "status": "unvisited"}],
                    "transitions": [{"to": "/reports/weekly", "trigger": "Weekly tab"}],
                }
            ],
        }
        ingest.ingest(self.con, doc)
        card = cards.card(self.con, "/reports/daily")
        for seen in ("Date from must precede Date to", "Should the date range cap at 31 days?", "boundary(Date from",
                     "export-dialog", "LEADS TO: /reports/weekly"):  # fmt: skip
            self.assertIn(seen, card)

    def test_a_module_nobody_mounts_still_shows_in_gaps(self):
        self.row("/other", "rule", "name", "required", "src/Other.jsx")
        self.assertIn("/other", gaps.gaps(self.con))

    def test_sharing_pages_treat_the_pair_as_one_page(self):
        self.calls("/zones/new", "POST /api/zones")
        self.assertEqual(codemap.sharing_pages(self.con, "/reports/daily"), ["/zones/new"])  # not its own module page
        self.assertEqual(sorted(codemap.sharing_pages(self.con, "/zones/new")), ["/m/daily", "/reports/daily"])

    def test_a_ticket_naming_the_modules_words_points_at_the_shell_route(self):
        ctx = memory.ticket_context(self.con, "Daily report date from filter speed")
        self.assertIn("/reports/daily", [x["route"] for x in ctx["candidate_routes"]])
        self.assertNotIn("/m/daily", [x["route"] for x in ctx["candidate_routes"]])

    def state(self, page, key, status="unvisited"):
        with self.con:
            self.con.execute(
                "INSERT INTO page_states(page, state_key, status, ts) VALUES(?,?,?,?)", (page, key, status, core.now())
            )

    def deferral(self, page, text, runs):
        with self.con:
            self.con.execute(
                "INSERT INTO blind_spots(page, category, text, seen_runs) VALUES(?, 'data', ?, ?)", (page, text, runs)
            )

    def test_gaps_counts_the_module_pages_bugs_and_states_on_the_shell_route(self):
        """Found by audit: gaps hid the module page and let the shell route stand for both, but left the module page's
        bugs, regressions, fixed bugs to re-check and states behind."""
        back = self.bug("/m/daily", "total shows a wrong sum", status="REGRESSED")
        self.bug("/m/daily", "export file is empty", status="FIXED")
        with self.con:
            self.con.execute("UPDATE bugs SET regressed_count=1 WHERE hash=?", (back,))
        self.state("/m/daily", "tab:archive")
        self.state("/reports/daily", "tab:archive")  # the same state on both routes: one
        (pg,) = json.loads(gaps.gaps(self.con, as_json=True))["pages"]
        self.assertEqual(pg["route"], "/reports/daily")
        self.assertEqual(pg["tier"], "changed or regressed")
        self.assertEqual(
            (pg["open_bugs"], pg["hotspot"], pg["unrechecked_fixed"], pg["unvisited_states"]), (1, 3 + 4 + 3, 1, 1)
        )
        self.assertIn("a bug regressed", gaps.gaps(self.con))

    def test_blindspots_of_the_shell_route_hold_its_module_pages(self):
        self.state("/m/daily", "tab:archive")
        self.deferral("/m/daily", "no archived reports", 3)
        self.deferral("/reports/daily", "No archived reports", 2)  # one deferral on the page: the most runs kept
        for route in (None, "/reports/daily", "/m/daily"):
            (pg,) = json.loads(gaps.blindspots(self.con, route, as_json=True))["pages"]
            self.assertEqual(pg["route"], "/reports/daily", route)
            self.assertEqual(pg["unvisited_states"], ["tab:archive"], route)
            self.assertEqual(pg["not_tested"], [{"category": "data", "text": "no archived reports", "runs": 3}], route)

    def test_the_shell_card_and_bug_match_hold_the_module_pages_bugs(self):
        plain = self.bug("/m/daily", "total shows a wrong sum")
        on_call = self.bug("/m/daily", "speed 131 saved", endpoint="POST /api/zones")
        fixed = self.bug("/m/daily", "export file is empty", status="FIXED")
        invalid = self.bug("/m/daily", "date is in US format", status="INVALID")
        card = cards.card(self.con, "/reports/daily")
        known, _, rest = card.partition("KNOWN BUGS")[2].partition("PREVIOUSLY FIXED")
        self.assertIn(plain, known)
        self.assertIn(on_call, known)
        self.assertIn(fixed, rest.partition("NOT BUGS")[0])
        self.assertIn(invalid, rest.partition("NOT BUGS")[2])
        self.assertNotIn("BUGS ON PAGES SHARING AN ENDPOINT", card)  # the module's bug is this page's, listed once
        self.assertEqual(card.count(on_call), 1)
        matched = [x["hash"] for _, x in memory.bug_matches(self.con, "/reports/daily", "the total shows a wrong sum")]
        self.assertEqual(matched, [plain])

    def test_a_word_on_the_shell_route_and_its_module_page_counts_once_for_the_page(self):
        """A shell route and its module page are one page: a word of the ticket both their rows hold counts once, as
        a word many rows of one page hold (found by audit: it counted for each of the two)."""
        self.row("/m/daily", "locator", "Daily total", "getByTestId('total')", "src/Daily.jsx")
        self.row("/z-exports", "locator", "Daily export", "getByRole('button')", "src/Exports.jsx")  # two words
        ctx = memory.ticket_context(self.con, "Daily report export")
        self.assertEqual([x["route"] for x in ctx["candidate_routes"]], ["/z-exports", "/reports/daily"])


class NoGraph(GraphCase):
    """The static graph is gone (2026-12-01): no rule-diff or related-page hints, no `qa-mem impact`, and a bug crosses
    to another page only through an endpoint both call, never through a component file they share."""

    def setUp(self):
        super().setUp()
        self.calls("/zones/new", "POST /api/areas")
        self.calls("/zones/:id", "GET /api/areas/:id", "PUT /api/areas/:id")
        self.row("/zones/new", "rule", "speed", "max 130")
        self.row("/zones/:id", "rule", "speed", "max 150")
        self.row("*", "api", "POST /api/areas", "create area", "api/areas.js", area="backend")
        self.row("*", "rule", "POST /api/areas speed", "max 150", "api/areas.js", area="backend")
        for page in ("/incidents", "/schedules"):
            self.row(page, "locator", "Date range", "getByLabel('Range')", "src/components/DateRangePicker.tsx")

    def test_a_card_has_no_rule_diff_or_related_pages_lines(self):
        for route in ("/zones/new", "/zones/:id", "/schedules"):
            card = cards.card(self.con, route)
            for gone in ("CLIENT/SERVER", "CROSS-PAGE", "RELATED PAGES", "qa-mem impact"):
                self.assertNotIn(gone, card, route)
        self.assertIn("[server] POST /api/areas speed", cards.card(self.con, "/zones/new"))  # still a target

    def test_a_bug_on_a_page_sharing_only_a_component_file_stays_there(self):
        h = self.bug("/incidents", "range picker drops the end date")
        self.assertNotIn("BUGS ON PAGES SHARING", cards.card(self.con, "/schedules"))
        self.assertNotIn(h, memory.bug_match(self.con, "/schedules", "the range picker drops the end date"))

    def test_a_bug_without_an_endpoint_on_a_page_sharing_a_call_still_matches(self):
        self.calls("/zones", "POST /api/areas")
        h = self.bug("/zones/new", "area name is cut")
        self.assertIn(h, cards.card(self.con, "/zones").partition("BUGS ON PAGES SHARING AN ENDPOINT")[2])
        self.assertIn(h, memory.bug_match(self.con, "/zones", "the area name is cut"))

    def test_prep_context_has_no_impacted_routes_and_impact_is_no_command(self):
        ctx = memory.ticket_context(self.con, "Speed limit on /zones/new")
        self.assertEqual([x["route"] for x in ctx["candidate_routes"]][:1], ["/zones/new"])
        self.assertNotIn("impacted_routes", ctx)
        self.assertEqual(cli("impact", "/zones/new")[0], 2)


class EntryChain(GraphCase):
    """The way from a page with no record id to a detail page, over the stored transitions (BFS, 4 hops at most)."""

    def go(self, a, b, trigger=""):
        with self.con:
            for r in (a, b):
                self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (r,))
            self.con.execute(
                "INSERT INTO transitions VALUES(?,?,?,?,?,?,?)", (a, b, trigger, None, None, "1", core.now())
            )

    def test_a_two_hop_detail_route_has_its_list_page_as_entry(self):
        self.go("/incidents", "/incidents/:id", "row click")
        self.go("/incidents/:id", "/incidents/:id/history", "History tab")
        self.assertEqual(
            gaps.entry_chain(self.con, "/incidents/:id/history"),
            [
                {"from": "/incidents", "to": "/incidents/:id", "trigger": "row click"},
                {"from": "/incidents/:id", "to": "/incidents/:id/history", "trigger": "History tab"},
            ],
        )
        self.assertEqual(
            gaps.entry_chain(self.con, "/incidents/:id"),
            [{"from": "/incidents", "to": "/incidents/:id", "trigger": "row click"}],
        )

    def test_a_route_with_no_id_needs_no_chain_and_an_unreached_one_has_none(self):
        self.go("/incidents", "/incidents/:id")
        self.assertEqual(gaps.entry_chain(self.con, "/incidents"), [])
        self.assertEqual(gaps.entry_chain(self.con, "/zones/:id"), [])

    def test_cycles_stop(self):
        self.go("/a/:id", "/b/:id")
        self.go("/b/:id", "/a/:id")
        self.assertEqual(gaps.entry_chain(self.con, "/a/:id"), [])
        self.go("/home", "/a/:id")
        self.assertEqual([h["from"] for h in gaps.entry_chain(self.con, "/b/:id")], ["/home", "/a/:id"])

    def test_the_chain_is_four_hops_at_most_and_the_shortest_way_wins(self):
        for a, b in (
            ("/l", "/x1/:id"),
            ("/x1/:id", "/x2/:id"),
            ("/x2/:id", "/x3/:id"),
            ("/x3/:id", "/x4/:id"),
            ("/x4/:id", "/x5/:id"),
        ):
            self.go(a, b)
        self.assertEqual(len(gaps.entry_chain(self.con, "/x4/:id")), 4)
        self.assertEqual(gaps.entry_chain(self.con, "/x5/:id"), [])  # five hops
        self.go("/shortcut", "/x4/:id")
        self.assertEqual(gaps.entry_chain(self.con, "/x4/:id"), [{"from": "/shortcut", "to": "/x4/:id", "trigger": ""}])

    def test_an_entry_on_another_host_is_never_used(self):
        self.go("https://evil.example/list", "/x/:id")
        self.assertEqual(gaps.entry_chain(self.con, "/x/:id"), [])

    def test_gaps_gives_a_deep_route_its_static_entry_page(self):
        self.go("/incidents", "/incidents/:id", "row click")
        self.go("/incidents/:id", "/incidents/:id/history", "History tab")
        self.row("/incidents/:id/history", "rule", "from", "required", "src/History.jsx")
        data = json.loads(gaps.gaps(self.con, as_json=True))
        deep = next(p for p in data["pages"] if p["route"] == "/incidents/:id/history")
        self.assertEqual((deep["entry_route"], deep["entry_trigger"]), ("/incidents", "row click"))
        self.assertEqual([h["to"] for h in deep["entry_chain"]], ["/incidents/:id", "/incidents/:id/history"])
        self.assertNotIn("/incidents/:id/history", data["needs_id"])
        line = next(x for x in gaps.gaps(self.con).splitlines() if "/incidents/:id/history" in x)
        self.assertIn("(open from /incidents: row click, then History tab)", line)

    def test_gaps_names_a_detail_route_nothing_leads_to_as_needing_an_id(self):
        self.go("/a/:id", "/a/:id/x")  # reached only from a detail page nobody reached
        self.row("/a/:id/x", "rule", "from", "required", "src/X.jsx")
        data = json.loads(gaps.gaps(self.con, as_json=True))
        self.assertIn("/a/:id/x", data["needs_id"])


PATHS = [
    "zones", "api/zones", "v1/zones", "v2/zones", "api/v1/zones", "api/v2/zones", "v1/api/zones", ":id", "api/:id",
    "v1/:id", "api/:id/status", "zones/:id", "api/zones/:id", "api", "v1", "api/v1", "admin/zones", "api/admin/zones",
    "x-api/zones", "api-x/zones/:id", "rest/zones", "rest/v1.2/zones/:id",
]  # fmt: skip


class EndpointIndex(GraphCase):
    """codemap_rows and sharing_pages find an endpoint's other spellings through a bucket of the path's tail."""

    def test_every_pair_of_one_endpoint_shares_its_tail(self):
        pairs = [(a, b) for a in PATHS for b in PATHS if codemap.same_call(("", a), ("", b))]
        self.assertIn(("v1/zones", "zones"), pairs)
        self.assertNotIn(("v1/zones", "v2/zones"), pairs)  # not transitive: a bucket is only a shortlist
        self.assertNotIn(("api/:id", ":id"), pairs)
        for a, b in pairs:
            self.assertEqual(codemap.endpoint_tail(a), codemap.endpoint_tail(b), (a, b))

    def test_the_backend_rows_are_those_of_a_scan_in_their_order(self):
        for i, path in enumerate(PATHS):
            method = ("GET", "POST", "")[i % 3]
            self.row("*", "api", f"{method} /{path}".strip(), "handler", f"routes/{i}.js", area="backend")
            self.row("*", "rule", f"POST /{path} name", "required", f"routes/{i}.js", area="backend")
        self.calls("/page", "GET /api/v1/zones", "POST /v2/zones", "/api/:id", "DELETE /rest/zones")
        called = codemap.group_calls(self.con, {"/page"})
        want = []
        for x in self.con.execute(
            "SELECT page,kind,label,value,file,repo,area,src FROM codemap WHERE page='*' ORDER BY kind, label"
        ):
            ref = codemap.api_ref(x["label"])
            if any(codemap.same_call(ref, c) for c in called):
                want.append(tuple(x))
        self.assertGreater(len(want), 4)
        got = [tuple(x) for x in codemap.codemap_rows(self.con, "/page") if x["page"] == "*"]
        self.assertEqual(got, want)
        self.assertEqual(
            [tuple(x) for x in codemap.codemap_rows(self.con, "/page", include_backend=False)],
            [tuple(x) for x in codemap.codemap_rows(self.con, "/page") if x["page"] != "*"],
        )

    def test_a_page_without_its_backend_never_reads_the_backend(self):
        self.calls("/page", "GET /api/zones")
        self.row("*", "api", "GET /api/zones", "handler", "routes/z.js", area="backend")
        seen = []
        self.con.set_trace_callback(seen.append)
        rows = codemap.codemap_rows(self.con, "/page", include_backend=False)
        self.con.set_trace_callback(None)
        self.assertEqual([x["page"] for x in rows], ["/page"])
        self.assertFalse([q for q in seen if "page='*'" in q.replace(" ", "")], seen)

    def test_repeated_lookups_read_the_db_once_until_it_changes(self):
        self.mount("/reports/daily", "/m/daily")
        self.calls("/m/daily", "POST /api/zones")
        self.calls("/zones/new", "POST /api/zones")
        self.row("*", "api", "POST /api/zones", "handler", "routes/z.js", area="backend")
        first = (
            codemap.module_bindings(self.con),
            codemap.codemap_rows(self.con, "/reports/daily"),
            codemap.sharing_pages(self.con, "/reports/daily"),
        )
        seen = []
        self.con.set_trace_callback(seen.append)
        again = (
            codemap.module_bindings(self.con),
            codemap.codemap_rows(self.con, "/reports/daily"),
            codemap.sharing_pages(self.con, "/reports/daily"),
        )
        self.con.set_trace_callback(None)
        self.assertEqual([tuple(x) for x in again[1]], [tuple(x) for x in first[1]])
        self.assertEqual((again[0], again[2]), (first[0], first[2]))
        self.assertEqual([q for q in seen if "codemap" in q], [])
        codemap.module_bindings(self.con)["/x"] = ("", "/y")  # a caller's copy
        self.assertNotIn("/x", codemap.module_bindings(self.con))
        self.calls("/zones/edit", "POST /api/zones")  # a write on this connection
        self.assertIn("/zones/edit", codemap.sharing_pages(self.con, "/reports/daily"))
        other = core.connect()
        with other:
            other.execute("DELETE FROM codemap WHERE page='/zones/edit'")
        other.close()
        self.assertNotIn("/zones/edit", codemap.sharing_pages(self.con, "/reports/daily"))


class Lookups(MemBase):
    """The reads every card and gaps call repeats (measured on a 120-page DB: gaps 641 → 164 ms)."""

    def test_an_endpoint_is_parsed_once_whatever_the_value_holds(self):
        import re
        import types

        parsed = []
        counting = types.SimpleNamespace(**{**vars(re), "match": lambda *a, **k: parsed.append(a) or re.match(*a, **k)})
        text = f"POST /api/zones-{id(self)}/{{id:int}}"  # a text no other test parsed in this process
        with mock.patch.object(codemap, "re", counting):
            self.assertEqual(codemap.api_ref(text), ("POST", f"api/zones-{id(self)}/:id"))
            once = len(parsed)
            for _ in range(2):
                self.assertEqual(codemap.api_ref(text), ("POST", f"api/zones-{id(self)}/:id"))
        self.assertGreater(once, 0)
        self.assertEqual(len(parsed), once)
        self.assertEqual(codemap.api_ref(["GET /api/x"]), codemap.api_ref("['GET /api/x']"))  # a JSON value: its text
        self.assertEqual(codemap.api_ref(None), ("", ""))

    def test_sightings_by_hash_and_transitions_into_a_route_use_an_index(self):
        for sql in (
            "SELECT page FROM sightings WHERE hash = ?",
            "SELECT from_route FROM transitions WHERE to_route = ?",
        ):
            plan = " ".join(str(r[-1]) for r in self.con.execute(f"EXPLAIN QUERY PLAN {sql}", ("x",)))
            self.assertIn("USING INDEX", plan.replace("USING COVERING INDEX", "USING INDEX"), sql)

    def test_the_hot_queries_use_their_own_index(self):
        for sql, index in (
            ("DELETE FROM codemap WHERE repo=? AND area=? AND src=?", "codemap_repo_area_src"),
            ("SELECT page, label FROM codemap WHERE kind=? AND page!='*'", "codemap_kind_page"),
            ("SELECT hash FROM sightings WHERE page=?", "sightings_page"),
            ("SELECT hash FROM bugs WHERE status=? ORDER BY last_seen DESC", "bugs_status_seen"),
            ("SELECT id FROM runs ORDER BY ts DESC LIMIT ?", "runs_ts"),
            (
                f"SELECT locator FROM locators WHERE stale=? AND instr(locator, '{locators.FRAME_MARK}') > 0 "
                "ORDER BY last_verified DESC",
                "locators_framed",
            ),
            ("SELECT hash FROM bugs WHERE hash >= ? AND hash < ?", "sqlite_autoindex_bugs_1"),
            (
                "SELECT id, trace_id, page, kind, text, role, ts FROM trace_hints WHERE page=? ORDER BY ts DESC",
                "trace_hints_page",
            ),
            ("SELECT id FROM trace_knowledge ORDER BY ts DESC", "trace_knowledge_ts"),
            ("SELECT id FROM trace_hints WHERE trace_id=?", "trace_hints_trace"),
        ):
            plan = " ".join(str(r[-1]) for r in self.con.execute(f"EXPLAIN QUERY PLAN {sql}", ("x",) * sql.count("?")))
            self.assertIn(f"INDEX {index}", plan, sql)
            self.assertNotIn("TEMP B-TREE", plan, sql)
        names = {r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertFalse(names & {"facts_page", "codemap_page"})  # prefixes of a UNIQUE / PRIMARY KEY index


if __name__ == "__main__":
    unittest.main()
