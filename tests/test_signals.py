"""Browser signals (qa_sdet.signals): `signals-triage`, `body-check` and the report's unexplained signals."""

import json
import unittest
from unittest import mock

from support import PLAN1, RUN1, TEMPLATES, FakeBrowser, Rendering, cli, done, triage

from qa_sdet import core, report, run_folder, signals

# verbatim playwright-cli 0.1.24 output of `requests --all` and `console error --all` (fixture map.html, then form.html)
REQUESTS_LOG = """### Result
2. [GET] http://localhost:8765/api/incidents.json => [200] OK
3. [GET] http://localhost:8765/api/closures.json => [404] File not found
4. [GET] http://localhost:8765/api/incidents.json => [200] OK
5. [GET] http://localhost:8765/api/closures.json => [404] File not found
6. [GET] http://localhost:9/api/x?token=abc123secret => [FAILED] net::ERR_UNSAFE_PORT

Note: 2 static requests not shown, run with --static option to see them.
"""
CONSOLE_LOG = """### Result
Total messages: 7 (Errors: 6, Warnings: 1)
Returning 6 messages for level "error"

[ERROR] Failed to load resource: the server responded with a status of 404 (File not found) @ http://localhost:8765/favicon.ico:1
[ERROR] Failed to load resource: the server responded with a status of 404 (File not found) @ http://localhost:8765/api/closures.json:1
[ERROR] Zone save failed: 500 @ :1
[ERROR] Failed to load resource: net::ERR_UNSAFE_PORT @ http://localhost:9/api/x?token=abc123secret:1
TypeError: rows is undefined
    at eval (eval at <anonymous> (eval at evaluate (:370:30)), <anonymous>:1:35)
"""


class Signals(Rendering):
    """Console errors and failed requests the explorer saved before closing the browser (.data/*-<slug>.log)."""

    def signals_run(self, run=RUN1, requests=REQUESTS_LOG, console=CONSOLE_LOG, drafts=(), probes=None):
        self.config(releaseTemplates=TEMPLATES)
        d = self.rundir(
            "2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", run)]
        )  # nothing else to act on
        for kind, text in (("requests", requests), ("console", console)):
            if text is not None:
                run_folder.browser_file(d, "form", kind).write_text(text)
        for i, text in enumerate(drafts, 1):
            (d / f"bugs/BUG-{i}.md").write_text(text)
        if probes is not None:  # what `qa-mem api-probe` notes of its own requests
            run_folder.browser_file(d, "form", "probes").write_text("".join(json.dumps(x) + "\n" for x in probes))
        for c in run.get("cases") or []:  # every checked case has its image: only signals are under test
            (d / f"evidence/{c['id']}.png").write_bytes(b"png")
        report.write_report(d)
        self.h = report.render_handoff(d)  # its handoff: What to do, the checks before posting
        return (d / "REPORT.md").read_text()

    def test_unexplained_signals_are_listed_once_with_counts(self):
        r = self.signals_run()
        self.assertIn(
            "- Browser errors no bug explains:\n"
            "  - /form: GET /api/closures.json → 404 (×2)\n"
            "  - /form: GET /api/x → FAILED net::ERR_UNSAFE_PORT\n"
            "  - /form: console: Zone save failed: 500\n"
            "  - /form: console: TypeError: rows is undefined\n",
            r,
        )
        for gone in ("incidents.json", "Failed to load resource", "favicon", "at eval", "abc123secret"):
            self.assertNotIn(gone, r)  # 2xx, network lines the requests log carries, stack lines, a token
        self.assertIn("\n\n✅ PASS · ", self.h)  # signals never change a verdict
        self.assertIn("\n**PASSED** · ", r)  # a pass over a severe one, listed under Not checked
        self.assertIn("1. Look into the 1 severe browser signal no bug explains", self.h)  # the failed request
        self.assertIn(
            "1 severe browser signal no bug explains (a 5xx, a failed request, an error body or a leak): see "
            "Browser errors under Not checked in REPORT.md.\n",
            self.h,
        )

    def test_a_request_the_explorers_own_probe_sent_is_no_app_signal(self):
        """Found live: `qa-mem api-probe` to another allowed host failed on CORS, and the report listed its request and
        its console error as new severe app signals; the page's own 26 calls of that endpoint had all answered 200."""
        url = "https://api.qa.example/lock/status"
        ok, failed = f"[GET] {url} => [200] OK", f"[GET] {url} => [FAILED] net::ERR_FAILED"
        console = f"[ERROR] Access to fetch at '{url}' from origin 'https://qa.example' has been blocked by CORS policy: x @ https://qa.example/form:0\n"
        probe = {"method": "GET", "url": url, "status": "FAILED"}
        log = lambda *lines: "".join(f"{i}. {x}\n" for i, x in enumerate(lines, 1))
        r = self.signals_run(requests=log(ok, failed, ok), console=console, probes=[probe])
        self.assertNotIn("Browser errors no bug explains", r)
        self.assertNotIn("severe browser signal", r + self.h)
        r = self.signals_run(requests=log(ok, failed, ok), console=console, probes=[])  # the page's own failure
        self.assertIn("- /form: GET /lock/status → FAILED net::ERR_FAILED\n", r)
        self.assertIn("- /form: console: Access to fetch at", r)
        r = self.signals_run(requests=log(failed, failed, failed), console="", probes=[probe])
        self.assertIn(
            "- /form: GET /lock/status → FAILED net::ERR_FAILED (×2)\n", r
        )  # one was the probe's, two the page's

    def test_a_signal_the_run_or_a_bug_draft_names_is_explained(self):
        r = self.signals_run(
            run={**RUN1, "notes": "The toast says zone save failed: 500, as the ticket expects."},
            drafts=["## Evidence\n- Network: `GET /api/closures.json` → 404"],
        )
        sec = r[r.index("- Browser errors no bug explains:") :].split("\n## ")[0]
        self.assertIn(
            "- Browser errors no bug explains:\n"
            "  - /form: GET /api/x → FAILED net::ERR_UNSAFE_PORT\n"
            "  - /form: console: TypeError: rows is undefined\n",
            sec,
        )

    def test_a_path_alone_explains_no_failed_request(self):
        """The run's own target, or a path a passing note mentions, must not hide another call failing on it."""
        requests = (
            "1. [POST] http://localhost:8765/form => [500] Internal Server Error\n"
            "2. [DELETE] http://localhost:8765/api/zones => [500] Internal Server Error\n"
            "3. [PUT] http://localhost:8765/api/zones => [500] Internal Server Error\n"
            "4. [GET] http://localhost:8765/api/zones/7 => [404] Not Found\n"
        )
        r = self.signals_run(
            run={**RUN1, "notes": "GET /api/zones returns the list."},
            requests=requests,
            console=None,
            drafts=["## Evidence\n- Network: PUT http://localhost:8765/api/zones → 500"],
        )
        self.assertIn("- /form: POST /form → 500", r)
        self.assertIn("- /form: DELETE /api/zones → 500", r)
        self.assertIn("- /form: GET /api/zones/7 → 404", r)
        self.assertNotIn("PUT /api/zones", r)

    def test_passing_facts_and_locators_explain_no_failed_request(self):
        """A passing fact that mentions POST /form (or a locator for it) must not hide POST /form → 500."""
        requests = (
            "1. [POST] http://localhost:8765/form => [500] Internal Server Error\n"
            "2. [GET] http://localhost:8765/api/closures.json => [404] Not Found\n"
            "3. [GET] http://localhost:8765/api/old.json => [404] Not Found\n"
        )
        run = {
            **RUN1,
            "facts": [{"kind": "api", "text": "POST /form saves the zone"}],
            "locators": [{"label": "GET /api/closures.json", "locator": "getByText('GET /api/closures.json')"}],
            "cases": [
                {"id": "TC-1", "status": "PASS", "actual": "POST /form returned 200 earlier"},
                {"id": "TC-2", "status": "FAIL", "actual": "GET /api/old.json gives 404, as the case saw"},
            ],
            "bugs": [{"id": "BUG-1", "title": "x"}],
        }
        r = self.signals_run(run=run, requests=requests, console=None)
        self.assertIn("- /form: POST /form → 500", r)
        self.assertIn("- /form: GET /api/closures.json → 404", r)
        self.assertNotIn("→ 404 (\u00d71)", r)
        self.assertNotIn("/form: GET /api/old.json", r)  # a failed case names it: explained
        run["notes"] = "GET /api/closures.json is known to 404."
        self.assertNotIn("/form: GET /api/closures.json", self.signals_run(run=run, requests=requests, console=None))

    def test_a_draft_naming_an_id_placeholder_explains_the_records_request(self):
        requests = (
            "1. [GET] http://localhost:8765/api/zones/42 => [404] Not Found\n"
            "2. [DELETE] http://localhost:8765/api/zones/42 => [500] Error\n"
        )
        r = self.signals_run(
            requests=requests, console=None, drafts=["## Evidence\n- Network: GET /api/zones/:id → 404"]
        )
        self.assertIn("- /form: DELETE /api/zones/42 → 500", r)
        self.assertNotIn("GET /api/zones", r)

    def test_only_a_repeated_get_is_a_request_loop(self):
        self.config(releaseTemplates=TEMPLATES, allowedHosts=["localhost"])
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", RUN1)])
        posts = "".join(f"{i}. [POST] http://localhost:8765/api/zones => [201] Created\n" for i in range(1, 8))
        gets = "".join(f"{i}. [GET] http://localhost:8765/api/zones/{i} => [200] OK\n" for i in range(8, 14))
        run_folder.browser_file(d, "form", "requests").write_text(posts + gets)
        keys = [k for k, _, _ in signals.triage_signals(d, "form", RUN1).app]
        self.assertEqual(keys, ["GET /api/zones/:id ×6 (the same call 6 times: a request loop?)"])

    def triage_dir(self, requests, console=None, run=RUN1, bodies=None, drafts=()):
        self.config(releaseTemplates=TEMPLATES, allowedHosts=["localhost"])
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", run)])
        run_folder.browser_file(d, "form", "requests").write_text(requests)
        if console is not None:
            run_folder.browser_file(d, "form", "console").write_text(console)
        for i, text in enumerate(drafts, 1):
            (d / f"bugs/BUG-{i}.md").write_text(text)
        return d

    def test_a_console_message_with_quotes_is_explained_by_the_run_note_that_quotes_it(self):
        """The run JSON is read as JSON text: a `"` or `\\` in a note is escaped there, and the message still matches."""
        for msg in (
            "TypeError: rows is undefined",
            "SyntaxError: Unexpected token '<', \"<!DOCTYPE \"... is not valid JSON",
        ):
            d = self.triage_dir("", console=f"[ERROR] {msg} @ http://localhost:8765/app.js:1\n")
            self.assertEqual(len(signals.triage_signals(d, "form", RUN1).app), 1)
            self.assertEqual(signals.triage_signals(d, "form", {**RUN1, "notes": "Known: " + msg}).app, [], msg)

    def test_a_console_message_over_several_lines_is_one_signal(self):
        """playwright-cli prints a message as `[LEVEL] <text> @ <source>:<line>`, its text's own newlines kept (React's
        key warning): the lines up to its source are the same message, and a note on it explains all of it."""
        msg = 'Warning: Each child in a list should have a unique "key" prop.'
        console = (
            f"[ERROR] {msg}\n\nCheck the render method of `ZoneList`. See https://reactjs.org/link/warning-keys.\n"
            "    at li\n    at ZoneList (http://localhost:8765/src/ZoneList.jsx:12:5) @ http://localhost:8765/r.js:5:3\n"
            "TypeError: rows is undefined\n    at eval (<anonymous>:1:35)\n"
        )
        d = self.triage_dir("", console=console)
        keys = [k for k, _, _ in signals.triage_signals(d, "form", RUN1).app]
        self.assertEqual(keys, [f"console: {msg}", "console: TypeError: rows is undefined"])
        keys = [k for k, _, _ in signals.triage_signals(d, "form", {**RUN1, "notes": f"Known: {msg}"}).app]
        self.assertEqual(keys, ["console: TypeError: rows is undefined"])

    def test_observed_calls_keep_the_explorers_own_probe_and_leave_out_static_files_and_other_hosts(self):
        """Triage.observed is what ingest keeps in observed_endpoints: one read of the logs gives the signals and the
        calls. A call `qa-mem api-probe` sent is no app signal, but the endpoint was exercised: it stays observed."""
        log = lambda *lines: "".join(f"{i}. {x}\n" for i, x in enumerate(lines, 1))
        probe = {"method": "POST", "url": "https://qa.example/api/zones/9", "status": "500"}
        self.signals_run(
            requests=log(
                "[POST] https://qa.example/api/zones/9 => [500] Internal",
                "[GET] https://qa.example/api/zones?q=1 => [200] OK",
                "[GET] https://qa.example/app.js => [200] OK",
                "[GET] https://cdn.other.example/x => [404] Not Found",
            ),
            probes=[probe],
        )
        d = self.home / "2026-11-23-PROJ-1"
        t = signals.triage_signals(d, "form", RUN1, hosts=["qa.example"])
        self.assertEqual(t.observed, {("POST", "/api/zones/:id", "5xx"), ("GET", "/api/zones", "2xx")})
        self.assertNotIn("POST /api/zones/9 → 500", " ".join(k for k, _, _ in t.app))  # the probe's own

    def test_a_probes_cors_error_is_known_by_the_url_the_browser_sent(self):
        """The console names a failed probe's URL as the browser sent it (host in lower case, %-escaped, no fragment)."""
        sent = "https://api.qa.example/api/search?q=Z%C3%BCrich%20zone"
        for given in (sent, "https://API.qa.example/api/search?q=Zürich zone", sent + "#top"):
            d = self.triage_dir(
                "",
                console=f"[ERROR] Access to fetch at '{sent}' from origin 'https://qa.example' has been blocked by "
                "CORS policy @ https://qa.example/form:0\n",
            )
            run_folder.browser_file(d, "form", "probes").write_text(
                json.dumps({"method": "GET", "url": given, "status": "FAILED"}) + "\n"
            )
            self.assertEqual(signals.triage_signals(d, "form", RUN1, hosts=[]).app, [], given)

    def test_a_note_on_one_graphql_operation_explains_no_unnamed_call(self):
        """A failed GraphQL call body-check never read is `POST /graphql`: a note on `#SaveNote` does not name it."""
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [FAILED] net::ERR_CONNECTION_RESET\n")
        keys = lambda note: [k for k, _, _ in signals.triage_signals(d, "form", {**RUN1, "notes": note}).app]
        self.assertEqual(keys("POST /graphql#SaveNote: known"), ["POST /graphql → FAILED net::ERR_CONNECTION_RESET"])
        self.assertEqual(keys("POST /graphql fails when offline"), [])

    def test_a_profile_path_is_read_as_a_login_path_is(self):
        """A profile path's body is never read, as a login path's is not (probe.credential_call: the rule's table)."""
        d = self.triage_dir("1. [GET] http://localhost:8765/api/me.json => [200] OK\n")
        self.assertTrue(signals.credential_request(d, "form", "1"))
        d = self.triage_dir("1. [GET] http://localhost:8765/api/profile.json => [500] Server Error\n")
        self.assertEqual(signals.triage_signals(d, "form", RUN1).unchecked, [])  # no sweep reads its body

    def test_a_write_under_an_auth_named_path_is_a_data_change_unless_it_is_a_sign_in_shape(self):
        """POST /api/auth/users, DELETE /api/sessions/7 and PUT /api/passwords/3 change data: the path's auth word does
        not exempt them. Only a path whose LAST segment is a sign-in word (or a POST to /session or /sessions with no id
        after it) is a sign-in, which changes none."""
        writes = [
            "POST /api/auth/users",
            "DELETE /api/sessions/7",
            "PUT /api/passwords/3",
            "PATCH /api/auth/roles/2",
            "POST /api/auth/password/reset",
            "DELETE /api/session",  # only a POST to the collection is a sign-in
            "POST /api/api-keys",
        ]
        signins = [
            "POST /api/login",
            "POST /api/auth/logout",
            "POST /api/Sign-In.json",
            "POST /api/signout",
            "POST /oauth/token",
            "POST /api/auth/refresh-token",
            "POST /api/authenticate",
            "POST /api/sessions",
            "POST /api/session",
            "POST /api/auth/callback",
            "POST /oauth2/callback",
            "POST /api/auth",
        ]
        d = self.triage_dir(
            "".join(
                f"{n}. [{call.split()[0]}] http://localhost:8765{call.split()[1]} => [200] OK\n"
                for n, call in enumerate(writes + signins, 1)
            )
        )
        t = signals.triage_signals(d, "form", {})
        shown = [c for c, _ in t.writes]
        self.assertEqual(
            shown,
            [
                "POST /api/auth/users",
                "DELETE /api/sessions/:id",
                "PUT /api/passwords/:id",
                "PATCH /api/auth/roles/:id",
                "POST /api/auth/password/reset",
                "DELETE /api/session",
                "POST /api/api-keys",
            ],
        )

    def test_a_request_the_page_cancelled_is_no_severe_signal(self):
        """net::ERR_ABORTED is the browser dropping a request on navigation or an AbortController: listed, not severe."""
        sev = signals.signal_severity
        self.assertEqual(sev("GET /api/x → FAILED net::ERR_ABORTED"), "other")
        self.assertEqual(sev("GET /api/x → FAILED net::ERR_ABORTED (×3) [NEW]"), "other")
        self.assertEqual(sev("GET /api/x → FAILED net::ERR_CONNECTION_RESET"), "severe")
        self.assertEqual(sev("GET /api/x → FAILED"), "severe")

    def test_a_graphql_get_names_its_operation_in_the_url(self):
        """A persisted query sent as a GET (`useGETForQueries`) has no request body: its operationName is in the URL,
        and a CurrentUser one is a profile call whose answer nobody reads."""
        url = "http://localhost:8765/graphql?operationName=%s&extensions=%%7B%%22persistedQuery%%22%%3A1%%7D"
        d = self.triage_dir(f"1. [GET] {url % 'CurrentUser'} => [200] OK\n2. [GET] {url % 'Notes'} => [200] OK\n")
        code, out, calls = self.sweep(d, {"1": '{"data": {"me": {"id": 1}}}', "2": '{"data": {"notes": []}}'})
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in calls if c.startswith("response-body")], ["response-body 2"])
        self.assertEqual(
            [signals.credential_request(d, "form", i) for i in "12"], [True, False]
        )  # and `body-check <#>` refuses the first
        self.assertEqual(
            json.loads(run_folder.browser_file(d, "form", "bodies").read_text())["ops"],
            {"1": "CurrentUser", "2": "Notes"},
        )

    def test_a_write_to_the_users_own_profile_is_a_write_sent(self):
        """A profile call's body is never read, but a PUT on it changes data: WRITES SENT lists it. A sign-in is none."""
        d = self.triage_dir(
            "1. [PUT] http://localhost:8765/api/users/me => [200] OK\n"
            "2. [PATCH] http://localhost:8765/api/me/preferences => [200] OK\n"
            "3. [POST] http://localhost:8765/api/login => [200] OK\n"
        )
        t = signals.triage_signals(d, "form", {})
        self.assertEqual(t.writes, [("PUT /api/users/me", 1), ("PATCH /api/me/preferences", 1)])
        self.assertEqual(t.unchecked, [])  # their bodies stay unread

    def test_a_batched_graphql_call_with_a_profile_operation_is_never_read(self):
        """Apollo's BatchHttpLink sends one request for the operations of one tick and gets one answer: when one of them
        is `CurrentUser`, the answer carries the user's profile whatever the first operation is called."""
        batch = [
            {"operationName": "GetZones", "query": "query GetZones { zones { id } }"},
            {"operationName": "CurrentUser", "query": "query CurrentUser { me { id } }"},
        ]
        self.assertEqual(signals._gql_operation(json.dumps(batch)), ("CurrentUser", False))
        self.assertEqual(signals._gql_operation(json.dumps(batch[:1])), ("GetZones", False))
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [200] OK\n")
        code, out, calls = self.sweep(
            d, {"1": '[{"data": {"zones": []}}, {"data": {"me": {"id": 1}}}]'}, {"1": json.dumps(batch)}
        )
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in calls if c.startswith("response-body")], [])
        self.assertTrue(signals.credential_request(d, "form", "1"))

    def test_a_persisted_graphql_query_is_named_by_its_operation(self):
        """Apollo's persisted queries send `operationName` and a hash, no `query`: the call keeps its operation's name
        (a note on one operation explains no other; a sign-in operation is settled unread), and its kind stays unknown."""
        apq = '{"operationName": "%s", "variables": {}, "extensions": {"persistedQuery": {"version": 1, "sha256Hash": "ab"}}}'
        self.assertEqual(signals._gql_operation(apq % "SaveNote"), ("SaveNote", None))
        self.assertEqual(signals._gql_operation(apq % "RefreshToken"), ("RefreshToken", None))
        d = self.triage_dir(
            "1. [POST] http://localhost:8765/graphql => [200] OK\n2. [POST] http://localhost:8765/graphql => [200] OK\n"
        )
        for i, op, got in (("1", "SaveNote", "Too long"), ("2", "Notes", "Forbidden")):
            signals.check_body(d, "form", i, '{"errors": [{"message": "%s"}]}' % got, *signals._gql_operation(apq % op))
        keys = [
            k for k, _, _ in signals.triage_signals(d, "form", {**RUN1, "notes": "POST /graphql#Notes: expected"}).app
        ]
        self.assertEqual(keys, ["POST /graphql#SaveNote → 200 [error body: errors: Too long]"])

    def test_persisted_graphql_post_records_unknown_kind_and_tracks_write(self):
        """Apollo persisted GraphQL POSTs carry operationName with mutation=None: check_body records kind='unknown' so
        they leave unread_rpc and count as writes."""
        apq = '{"operationName": "DeleteZone", "variables": {}, "extensions": {"persistedQuery": {"version": 1}}}'
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [200] OK\n")
        signals.check_body(d, "form", "1", '{"data": {"deleteZone": true}}', *signals._gql_operation(apq))
        bodies = json.loads(run_folder.browser_file(d, "form", "bodies").read_text())
        self.assertEqual((bodies["ops"]["1"], bodies["kinds"]["1"]), ("DeleteZone", "unknown"))
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(t.unread_rpc, 0)
        self.assertEqual(t.writes, [("POST /graphql#DeleteZone", 1)])
        self.assertEqual(t.changing, [("POST /graphql#DeleteZone", 1)])

    def test_get_graphql_credential_op_stays_out_of_suspect_200(self):
        d = self.triage_dir(
            "1. [GET] http://localhost:8765/graphql?operationName=GetCurrentUser&extensions=%7B%7D => [200] OK\n"
            "2. [GET] http://localhost:8765/graphql?operationName=GetZones&extensions=%7B%7D => [200] OK\n"
        )
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(t.suspect_200, [("GET /graphql", "2")])

    def test_suspect_200_dedups_and_stops_at_cap_before_explained(self):
        lines = []
        idx = 1
        for n in range(signals.SUSPECT_200_SHOWN + 5):
            for _ in range(3):
                lines.append(f"{idx}. [POST] http://localhost:8765/api/item-{n}/save => [200] OK\n")
                idx += 1
        d = self.triage_dir("".join(lines))
        orig = signals._names_request
        calls = 0

        def spy(*a, **kw):
            nonlocal calls
            calls += 1
            return orig(*a, **kw)

        with mock.patch.object(signals, "_names_request", side_effect=spy):
            t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(len(t.suspect_200), signals.SUSPECT_200_SHOWN)
        self.assertEqual(calls, signals.SUSPECT_200_SHOWN)

    def test_probes_with_evidence_secret_query_params_are_excluded_by_counter(self):
        urls = [
            "http://localhost:8765/api/verify?otp=123456",
            "http://localhost:8765/api/check?pin=9876",
            "http://localhost:8765/api/session?credentials=demo",
            "http://localhost:8765/api/auth?tokens=sample",
        ]
        # Each probe occurs once, plus one extra non-probe occurrence of the first URL
        log = "".join(f"{i}. [GET] {u} => [500] Internal\n" for i, u in enumerate([*urls, urls[0]], 1))
        d = self.triage_dir(log)
        run_folder.browser_file(d, "form", "probes").write_text(
            "".join(json.dumps({"method": "GET", "url": u, "status": 500}) + "\n" for u in urls)
        )
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual([(k, n) for k, n, _ in t.app], [("GET /api/verify → 500", 1)])

    def test_sweep_one_clamps_pw_timeout_to_remaining_deadline(self):
        seen = []

        def fake_pw(args, timeout):
            seen.append((args[1], timeout))
            if args[1] == "request-body":
                return True, '{"operationName": "Notes", "query": "query Notes { id }"}'
            return True, '{"data": {"id": 1}}'

        with (
            mock.patch.object(signals.session, "pw", side_effect=fake_pw),
            mock.patch.object(signals.time, "monotonic", return_value=100.0),
        ):
            st, op, mut, _ = signals._sweep_one("1", "/graphql", "http://localhost/graphql", 102.5)
        self.assertEqual((st, op, mut), ("ok", "Notes", False))
        self.assertEqual(seen, [("request-body", 2.5), ("response-body", 2.5)])

        seen.clear()
        with (
            mock.patch.object(signals.session, "pw", side_effect=fake_pw),
            mock.patch.object(signals.time, "monotonic", return_value=100.0),
        ):
            signals._sweep_one("1", "/api/zones", "http://localhost/api/zones", 100.2)
            signals._sweep_one("1", "/api/zones", "http://localhost/api/zones", None)
        self.assertEqual(seen, [("response-body", 1.0), ("response-body", signals.SWEEP_CALL_SECONDS)])

    def test_a_probe_is_known_by_the_url_the_browser_sent(self):
        """The browser logs a probe's URL normalized (host in lower case, non-ASCII and spaces %-escaped): still its own."""
        for given in (
            "http://localhost:8765/api/search?q=Z%C3%BCrich%20zone",
            "http://LOCALHOST:8765/api/search?q=Zürich zone",
        ):
            d = self.triage_dir(
                "1. [GET] http://localhost:8765/api/search?q=Z%C3%BCrich%20zone => [500] Internal Server Error\n"
            )
            run_folder.browser_file(d, "form", "probes").write_text(
                json.dumps({"method": "GET", "url": given, "status": 500}) + "\n"
            )
            self.assertEqual(signals.triage_signals(d, "form", RUN1).app, [], given)

    def test_an_error_body_with_a_times_sign_keeps_its_baseline_key(self):
        """Only a request loop has no key; a server message with a times sign is still one request's signal."""
        key = signals.signal_key("PUT /api/zones/7 → 200 [error body: error: image must be 100×100]")
        self.assertEqual(
            [
                signals.signal_key("GET /api/x → FAILED net::ERR_ABORTED"),
                signals.signal_key("GET /api/x → FAILED net::ERR_CONNECTION_REFUSED"),
            ],
            [
                ("request", "GET /api/x FAILED net::ERR_ABORTED"),
                ("request", "GET /api/x FAILED net::ERR_CONNECTION_REFUSED"),
            ],
        )  # #114(1): FAILED keeps net::ERR_* so ignoring ERR_ABORTED never hides ERR_CONNECTION_REFUSED
        self.assertEqual(key, ("request", "PUT /api/zones/:id 200 [error body: error: image must be]"))  # #210
        self.assertIsNone(signals.signal_key("GET /api/zones ×6 (the same call 6 times: a request loop?)"))

    def test_a_console_error_on_a_uuid_record_keeps_one_baseline_key(self):
        """One error seen on two records is one row, whether the record's id is a number or a UUID."""
        key = lambda rid: signals.signal_key(f"console: Zone {rid} failed to load")
        self.assertEqual(key("12"), key("7"))  # the control
        self.assertEqual(key("3fa85f64-5717-4562-b3fc-2c963f66afa6"), key("9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"))
        self.assertEqual(key("a3f9c2e1b4d5e6f7a8b9c0d1e2f3a4b5"), key("b4e0d3f2c5e6f7a8b9c0d1e2f3a4b5c6"))
        self.assertEqual(key("3fa85f64-5717-4562-b3fc-2c963f66afa6"), ("console", "console: Zone N failed to load"))

    def test_body_verdict_reads_error_envelopes_html_and_leaks(self):
        v = signals.body_verdict
        self.assertEqual(v('{"data": {"zones": []}}'), [])
        self.assertEqual(v('{"errors": [{"message": "Forbidden"}], "data": null}'), ["error body: errors: Forbidden"])
        self.assertEqual(
            v('{"success": false, "message": "Zone name taken"}'), ["error body: success false: Zone name taken"]
        )
        self.assertEqual(v('{"error": "invalid input"}'), ["error body: error: invalid input"])
        self.assertEqual(v('{"ok": false}'), ["error body: ok false"])
        self.assertEqual(v('{"status": "error", "detail": "x"}'), ["error body: status error: x"])
        self.assertEqual(v('{"errors": [], "error": null, "success": true}'), [])  # empty or null means none
        self.assertEqual(v("<!doctype html><html><title>Sign in</title>", "/api/zones"), ["HTML on an API endpoint"])
        self.assertEqual(v("<!DOCTYPE html><html>", "/zones"), [])  # a page may be HTML
        self.assertEqual(v("<html>", "/graphql"), ["HTML on an API endpoint"])
        self.assertEqual(v('{"error": "x"}', status=422), [])  # a 4xx saying so is the right answer: leaks only
        for text, label in (
            ('Traceback (most recent call last):\n  File "/srv/app.py", line 4', "stack trace"),
            ("java.lang.NullPointerException\n\tat com.acme.Zone.save(Zone.java:42)", "stack trace"),
            ("at Object.<anonymous> (/srv/app/zones.js:42:11)", "stack trace"),
            ('{"error": "invalid input syntax for type integer: \\"x\\" SQLSTATE 22P02"}', "SQL error"),
            ("ORA-00942: table or view does not exist", "SQL error"),
            ("You have an error in your SQL syntax near", "SQL error"),
            ("Whitelabel Error Page", "framework debug page"),
            ("You're seeing this error because you have DEBUG = True", "framework debug page"),
            ("Server Error in '/' Application.", "framework debug page"),
        ):
            self.assertIn(f"leak: {label}", v(text, status=500), text)
        self.assertEqual(
            v("at https://app.example/main.js:10:5", status=500), []
        )  # browser frames are the app's own JS

    def test_body_verdict_flags_a_mutations_errors_under_data(self):
        v = signals.body_verdict  # a GraphQL mutation reports its failure inside its own payload, in a 200
        failed = '{"data": {"saveNote": {"__typename": "SaveNotePayload", "note": null, "errors": [{"message": "Too long"}]}}}'
        self.assertEqual(v(failed), ["error body: data.saveNote.errors: Too long"])
        self.assertEqual(v('{"data": {"saveNote": {"errors": [{"message": "Too long"}]}}}'), v(failed))
        self.assertEqual(
            v('{"data": {"zoneCreate": {"zone": {"id": 1}, "userErrors": [{"field": ["name"], "message": "Taken"}]}}}'),
            ["error body: data.zoneCreate.userErrors: Taken"],
        )
        self.assertEqual(v(failed, status=422), [])  # a 4xx saying so is the right answer
        for fine in (
            '{"data": {"importJob": {"id": 7, "status": "done", "errors": ["row 3: bad date"]}}}',  # a record's column
            '{"data": {"saveNote": {"note": {"id": 1}, "errors": []}}}',
            '{"data": {"saveNote": {"note": {"id": 1}, "userErrors": []}}}',
            '{"data": {"saveNote": null}}',
            '{"data": {"notes": [{"errors": ["x"]}]}}',
            '{"data": [1, 2]}',
        ):
            self.assertEqual(v(fine), [], fine)

    def test_body_verdict_reads_each_answer_of_a_batched_graphql_call(self):
        v = signals.body_verdict  # Apollo's BatchHttpLink: one POST, a list of operations, a list of answers
        self.assertEqual(
            v('[{"data": {"zones": []}}, {"data": null, "errors": [{"message": "Forbidden"}]}]', "/graphql"),
            ["error body: errors: Forbidden"],
        )
        failed = '[{"data": {"saveNote": {"note": null, "userErrors": [{"message": "Too long"}]}}}]'
        self.assertEqual(v(failed, "/graphql"), ["error body: data.saveNote.userErrors: Too long"])
        for fine in (
            '[{"data": {"zones": []}}, {"data": {"notes": []}}]',
            '[{"id": 1, "error": "row 3: bad date"}]',  # a REST list of records with an error column is data
            '[{"data": {"a": 1}}, 2]',
        ):
            self.assertEqual(v(fine, "/graphql"), [], fine)

    def test_body_verdict_reads_a_body_that_starts_with_a_byte_order_mark(self):
        v = signals.body_verdict  # playwright-cli prints the body as the server sent it, a UTF-8 BOM in front included
        self.assertEqual(v('\ufeff{"errors": [{"message": "Forbidden"}]}'), ["error body: errors: Forbidden"])
        self.assertEqual(v("\ufeff<!DOCTYPE html><html>", "/api/zones"), ["HTML on an API endpoint"])
        self.assertEqual(v('\ufeff{"data": {"zones": []}}'), [])

    def test_a_partial_failure_counts_only_on_a_write(self):
        v = signals.body_verdict
        bulk = '{"data": {"bulkUpdate": {"updated": 2, "failed": 1, "results": [{"ok": true}, {"ok": false, "reason": "Locked"}]}}}'
        self.assertEqual(v(bulk), [])  # in a read, failed is data (a count of failed jobs)
        self.assertEqual(v(bulk, write=True), ["partial failure: data.bulkUpdate.failed 1"])
        self.assertEqual(
            v('{"imported": 3, "items": [{"ok": true}, {"success": false, "message": "Duplicate"}]}', write=True),
            ["partial failure: items: 1 of 2 failed: Duplicate"],
        )
        self.assertEqual(v('{"failedCount": 2}', write=True), ["partial failure: failedCount 2"])
        for fine in (
            '{"failed": 0, "results": [{"ok": true}]}',
            '{"failed": true}',
            '{"failures": [1]}',
            '{"items": [1]}',
        ):
            self.assertEqual(v(fine, write=True), [], fine)

    def test_a_rest_write_is_checked_for_a_partial_failure_and_a_read_is_not(self):
        d = self.triage_dir(
            "1. [POST] http://localhost:8765/api/zones/bulk => [200] OK\n"
            "2. [GET] http://localhost:8765/api/jobs/stats => [200] OK\n"
        )
        _, out, _ = cli("body-check", str(d), "--slug", "form", "1", stdin='{"updated": 2, "failed": 1}')
        self.assertIn("partial failure: failed 1", out)
        _, out, _ = cli("body-check", str(d), "--slug", "form", "2", stdin='{"succeeded": 40, "failed": 3}')
        self.assertIn("nothing suspicious", out)

    GQL_LOG = "".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 5))

    def test_a_clean_graphql_check_clears_only_that_call(self):  # every operation shares one method and path
        d = self.triage_dir(self.GQL_LOG)
        cli("body-check", str(d), "--slug", "form", "1", stdin='{"data": {"notes": []}}')
        self.assertEqual(signals.triage_signals(d, "form", RUN1).suspect_200, [("POST /graphql", "2")])
        for n in "234":
            cli("body-check", str(d), "--slug", "form", n, stdin='{"data": {"notes": []}}')
        self.assertEqual(signals.triage_signals(d, "form", RUN1).suspect_200, [])

    def sweep(self, d, responses, requests=None, log=None):
        """(exit code, stdout, the playwright-cli calls) of `qa-mem body-check --all` with a fake playwright-cli that
        holds these bodies by request number."""
        calls = []

        def fake(cmd, **kw):
            if cmd[2:] == ["requests", "--all"]:  # the sweep saves the log itself: None = the browser is closed
                return done(1, err="Browser 'qa' is not open") if log is None else done(0, out="### Result\n" + log)
            self.assertEqual(cmd[:3], ["playwright-cli", "-s=qa", "--raw"])
            calls.append(f"{cmd[3]} {cmd[4]}")
            held = responses if cmd[3] == "response-body" else (requests or {})
            if cmd[4] not in held:
                return done(1, err=f"Request #{cmd[4]} not found. Run requests to see available numbers.")
            return done(0, out=held[cmd[4]])

        with FakeBrowser(fake):
            code, out, err = cli("body-check", str(d), "--slug", "form", "--all")
        return code, out + err, calls

    SENT = {
        "1": '{"operationName": "Notes", "query": "query Notes { notes { id } }"}',
        "2": '{"operationName": "SaveNote", "query": "mutation SaveNote { saveNote { note { id } errors { message } } }"}',
        "3": '{"query": "mutation BulkUpdate { bulkUpdate { updated failed } }"}',
        "9": '{"operationName": "RefreshToken", "query": "mutation RefreshToken { refreshToken { jwt } }"}',
    }
    GOT = {
        "1": '{"data": {"notes": []}}',
        "2": '{"data": {"saveNote": {"note": null, "errors": [{"message": "Too long"}]}}}',
        "3": '{"data": {"bulkUpdate": {"updated": 2, "failed": 1}}}',
        "4": '{"access_token": "abcdefabcdefabcdef"}',
        "5": '{"error": "a read is no candidate"}',
        "6": '{"ok": false}',
        "7": "PG::SyntaxError: ERROR: syntax error at or near",
        "8": '{"error": "another host"}',
        "9": '{"data": {"refreshToken": {"jwt": "abcdefabcdefabcdef"}}}',
    }
    MIXED_LOG = (
        "1. [POST] http://localhost:8765/graphql => [200] OK\n"
        "2. [POST] http://localhost:8765/graphql => [200] OK\n"
        "3. [POST] http://localhost:8765/graphql => [200] OK\n"
        "4. [POST] http://localhost:8765/api/auth/token => [200] OK\n"
        "5. [GET] http://localhost:8765/api/zones => [200] OK\n"
        "6. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"
        "7. [POST] http://localhost:8765/api/zones => [500] Internal Server Error\n"
        "8. [POST] https://cdn.example.com/rpc => [200] OK\n"
        "9. [POST] http://localhost:8765/graphql => [200] OK\n"
    )

    def test_body_check_all_reads_every_call_triage_would_ask_for(self):
        d = self.triage_dir(self.MIXED_LOG)
        code, out, calls = self.sweep(d, self.GOT, self.SENT)
        self.assertEqual(code, 0, out)
        # never a sign-in path, a read, another host, or the response of an operation named like a sign-in
        self.assertEqual(
            sorted(c for c in calls if c.startswith("response-body")), [f"response-body {n}" for n in "12367"]
        )
        self.assertEqual(
            sorted(c for c in calls if c.startswith("request-body")), [f"request-body {n}" for n in "1239"]
        )
        self.assertIn("#2 POST /graphql#SaveNote → 200: error body: data.saveNote.errors: Too long", out)
        self.assertIn("#3 POST /graphql#BulkUpdate → 200: partial failure: data.bulkUpdate.failed 1", out)
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(
            [k for k, _, _ in t.app],
            [
                "POST /graphql#SaveNote → 200 [error body: data.saveNote.errors: Too long]",
                "POST /graphql#BulkUpdate → 200 [partial failure: data.bulkUpdate.failed 1]",
                "PUT /api/zones/7 → 200 [error body: ok false]",
                "POST /api/zones → 500 [leak: SQL error]",
            ],
        )
        self.assertEqual(t.suspect_200, [])  # the sign-in operation is settled unread
        self.assertNotIn("abcdefabcdef", run_folder.browser_file(d, "form", "bodies").read_text())
        # the baseline keeps one row per operation; a note explains the operation it names, not every GraphQL call
        self.assertEqual(
            signals.signal_key(t.app[0][0]),
            ("request", "POST /graphql#SaveNote 200 [error body: data.saveNote.errors: Too long]"),
        )  # #210: the finding stays in the baseline key
        run = {**RUN1, "notes": "POST /graphql#SaveNote refuses a long text: expected."}
        self.assertEqual(len(signals.triage_signals(d, "form", run).app), 3)
        self.assertEqual(len(signals.triage_signals(d, "form", {**RUN1, "notes": "POST /graphql is fine"}).app), 4)

    def test_triage_lists_the_calls_that_change_data(self):
        """Found live: a run told to save nothing could not show that it had: the log gives a GraphQL call no name and
        no kind. A REST write counts by its method; a GraphQL or RPC call once body-check has read what it sent."""
        d = self.triage_dir(self.MIXED_LOG)
        before = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(before.writes, [("PUT /api/zones/:id", 1), ("POST /api/zones", 1)])
        self.assertEqual(before.unread_rpc, 4)  # query or mutation? nobody has read them yet
        code, out, _ = triage(str(d), "--slug", "form", "--writes")
        self.assertEqual(code, 0)
        self.assertIn(
            "WRITES SENT (the fetch and XHR calls of this run that change data):\n- PUT /api/zones/:id\n", out
        )
        self.assertIn("4 GraphQL or RPC calls not read yet (a query or a mutation?)", out)
        self.assertNotIn("WRITES SENT", triage(str(d), "--slug", "form")[1])  # only when asked for
        self.sweep(d, self.GOT, self.SENT)
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(
            t.writes,  # never a query (Notes), a sign-in (the token call, RefreshToken) or another host's call
            [
                ("POST /graphql#SaveNote", 1),
                ("POST /graphql#BulkUpdate", 1),
                ("PUT /api/zones/:id", 1),
                ("POST /api/zones", 1),
            ],
        )
        self.assertEqual(t.unread_rpc, 0)
        quiet = self.triage_dir("1. [GET] http://localhost:8765/api/zones => [200] OK\n")
        said = triage(str(quiet), "--slug", "form", "--writes")[1]
        # the browser's list leaves out a page load that answered: a form posted that way is not in it
        self.assertIn("WRITES SENT: none (fetch and XHR calls; a form posted as a page load is not listed)", said)

    def test_110_non_graphql_rpc_posts_and_sharpcodes_path_boundary(self):
        """#110: non-GraphQL RPC POSTs and multipart GraphQL uploads count as writes once body-checked; `sharpcodes` is
        not an RPC path."""
        log = (
            "1. [POST] https://qa.example.com/rest/v1/rpc/delete_zone => [200] OK\n"
            "2. [POST] https://qa.example.com/api/trpc/zone.delete => [200] OK\n"
            "3. [POST] https://qa.example.com/graphql => [200] OK\n"
            "4. [POST] https://qa.example.com/api/sharpcodes => [200] OK\n"
        )
        d = self.triage_dir(log)
        for i in ("1", "2", "3"):
            signals.check_body(d, "form", i, '{"ok":true}', "", None)
        t = signals.triage_signals(d, "form", RUN1, hosts={"qa.example.com"})
        self.assertEqual(t.unread_rpc, 0)
        written = dict(t.writes)
        for call in (
            "POST /rest/v1/rpc/delete_zone",
            "POST /api/trpc/zone.delete",
            "POST /graphql",
            "POST /api/sharpcodes",
        ):
            self.assertEqual(written.get(call), 1, written)
        self.assertEqual(dict(t.changing), written)

    def test_112_gql_operation_comments_fragments_large_batches_persisted_and_get_mutations(self):
        """#112: leading comments, leading fragments, >10 batches (mutations & credentials), mixed persisted batches,
        and GET GraphQL mutations."""
        self.assertEqual(
            signals._gql_operation(json.dumps({"query": "# save\nmutation { deleteZone(id: 1) { id } }"})),
            ("", True),
        )
        self.assertEqual(
            signals._gql_operation(
                json.dumps({"query": "fragment F on Zone { id } mutation { deleteZone(id: 1) { ...F } }"})
            ),
            ("", True),
        )
        self.assertEqual(
            signals._gql_operation(json.dumps({"operationName": "Save", "query": "#c\nmutation SaveZone { x }"})),
            ("Save", True),
        )
        batch_mut = [{"operationName": f"Q{i}", "query": f"query Q{i} {{ a }}"} for i in range(10)] + [
            {"operationName": "Del", "query": "mutation Del { d }"}
        ]
        self.assertEqual(signals._gql_operation(json.dumps(batch_mut)), ("Q0", True))
        batch_cred = [{"operationName": f"Q{i}", "query": f"query Q{i} {{ a }}"} for i in range(10)] + [
            {"operationName": "RefreshToken", "query": "mutation RefreshToken { r }"}
        ]
        self.assertEqual(signals._gql_operation(json.dumps(batch_cred)), ("RefreshToken", True))
        batch_mixed = [
            {"operationName": "DeleteZone", "extensions": {"persistedQuery": {"version": 1}}},
            {"operationName": "Q1", "query": "query Q1 { a }"},
        ]
        self.assertEqual(signals._gql_operation(json.dumps(batch_mixed)), ("DeleteZone", None))
        # GET GraphQL mutation counts as a write
        d = self.triage_dir(
            "1. [GET] http://localhost:8765/graphql?query=mutation%20Del%20%7B%20d%20%7D&operationName=Del => [200] OK\n"
        )
        signals.check_body(d, "form", "1", '{"data":{"d":1}}', "Del", True)
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(t.writes, [("GET /graphql#Del", 1)])
        self.assertEqual(t.changing, [("GET /graphql#Del", 1)])

    def test_114_paginated_gets_are_not_a_request_loop(self):
        """#114(2): paginated GETs differ by query and must not flag a request loop; identical query x5 does."""
        paginated = "".join(f"{i}. [GET] http://localhost:8765/api/zones?page={i} => [200] OK\n" for i in range(1, 6))
        t1 = signals.triage_signals(self.triage_dir(paginated), "form", RUN1)
        self.assertEqual(t1.app, [])
        loop = "".join(f"{i}. [GET] http://localhost:8765/api/zones?page=1 => [200] OK\n" for i in range(1, 6))
        t2 = signals.triage_signals(self.triage_dir(loop), "form", RUN1)
        self.assertTrue(any("request loop" in k for k, _, _ in t2.app), t2.app)

    def test_124_console_parse_before_redact_preserves_errors_after_set_cookie(self):
        """#124(1): Set-Cookie redaction must not eat ` @ <source>` and swallow following console errors."""
        from qa_sdet import console_card

        raw = (
            "[ERROR] bad header Set-Cookie: sid=abcdef0123456789abcdef; Path=/ @ https://qa.example.com/a.js:2\n"
            "TypeError: cannot read properties of undefined\n"
            "    at f (https://qa.example.com/a.js:3)\n"
            "ReferenceError: y is not defined\n"
            "    at g (https://qa.example.com/b.js:4)\n"
            "[ERROR] last @ https://qa.example.com/z.js:1\n"
        )
        lines = console_card.console_card_lines(raw)
        self.assertEqual(lines[0], ("head", "4 console errors, 4 different"))
        self.assertEqual(lines[2], ("src", "source: https://qa.example.com/a.js:2"))
        self.assertNotIn("abcdef0123456789abcdef", str(lines))
        d = self.triage_dir("", console=raw)
        t = signals.triage_signals(d, "form", {})
        self.assertEqual(len(t.app), 4, t.app)

    def test_the_pages_own_telemetry_is_no_write_and_no_body_to_read(self):
        """Found live: a locators run that saved nothing listed 15 `POST /v1/traces` calls, the page's own OpenTelemetry
        export, as writes, and body-check read those bodies. They are listed apart, and never asked for."""
        d = self.triage_dir(
            "".join(f"{i}. [POST] http://localhost:8765/otel/v1/traces => [200] OK\n" for i in range(1, 4))
            + "4. [POST] http://localhost:8765/v1/metrics => [200] OK\n"
            + "5. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"
        )
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(t.writes, [("PUT /api/zones/:id", 1)])
        self.assertEqual(t.telemetry, [("POST /otel/v1/traces", 3), ("POST /v1/metrics", 1)])
        self.assertEqual([i for i, _, _ in t.unchecked], ["5"])
        out = triage(str(d), "--slug", "form", "--writes")[1]
        self.assertIn(
            "TELEMETRY (the page's own traces, metrics and logs: no app data): POST /otel/v1/traces (×3); POST /v1/metrics",
            out,
        )

    def test_body_check_all_is_capped_and_says_what_is_left(self):
        d = self.triage_dir("".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 36)))
        code, out, calls = self.sweep(d, {str(i): '{"data": {}}' for i in range(1, 36)})
        self.assertEqual((code, sum(c.startswith("response-body") for c in calls)), (0, signals.SWEEP_CALLS))
        self.assertIn("5 left", out)
        self.assertEqual(signals.triage_signals(d, "form", RUN1).suspect_200, [("POST /graphql", "31")])

    def test_a_sweep_reads_its_files_once_however_many_bodies_it_reads(self):
        """Each body read the request log and the bodies file again (up to five times); run-cases sweeps before every
        navigation, so they are read once a sweep."""
        reads = {}
        for n in (1, 4):
            log = "".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, n + 1))
            d = self.triage_dir(log)
            bodies = mock.patch.object(signals, "_bodies_file", wraps=signals._bodies_file)
            logs = mock.patch.object(signals.results, "read_text", wraps=signals.results.read_text)
            with bodies as b, logs as r:
                code, out, calls = self.sweep(d, {str(i): '{"data": {}}' for i in range(1, n + 1)}, log=log)
            self.assertEqual(code, 0, out)
            reads[n] = (b.call_count, r.call_count, sum(c.startswith("response-body") for c in calls))
        self.assertGreater(reads[4][2], reads[1][2])  # more bodies read ...
        self.assertEqual(reads[1][:2], reads[4][:2], reads)  # ... from files read as often

    def bodies_writes(self, write):
        return [c for c in write.call_args_list if c[0][0].name == "bodies-form.json"]

    def test_a_sweep_saves_the_bodies_file_once_however_many_bodies_it_reads(self):
        """Each body's verdict rewrote the whole file (a fresh temp file and a rename, up to 30 a sweep): a sweep keeps
        them in memory and saves once; one that read nothing new saves nothing; one body read by hand saves at once."""
        log = "".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 5))
        d = self.triage_dir(log)
        with mock.patch.object(signals.core, "write", wraps=signals.core.write) as write:
            code, out, calls = self.sweep(d, {str(i): '{"data": {}}' for i in range(1, 5)}, log=log)
        self.assertEqual((code, sum(c.startswith("response-body") for c in calls)), (0, 4), out)
        self.assertEqual(len(self.bodies_writes(write)), 1)
        saved = json.loads(run_folder.browser_file(d, "form", "bodies").read_text())
        self.assertEqual([saved[str(i)] for i in range(1, 5)], [[]] * 4)  # every verdict, in the one save
        with mock.patch.object(signals.core, "write", wraps=signals.core.write) as write:
            self.sweep(d, {}, log=log)  # every call checked already: nothing left to read
        self.assertEqual(self.bodies_writes(write), [])
        with mock.patch.object(signals.core, "write", wraps=signals.core.write) as write:
            code = cli("body-check", str(d), "--slug", "form", "1", stdin='{"data": {"notes": []}}')[0]
        self.assertEqual((code, len(self.bodies_writes(write))), (0, 1))

    def test_a_sweep_cut_short_keeps_what_it_read(self):
        log = "".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 5))
        d = self.triage_dir(log)
        verdict = signals.body_verdict
        judged = []

        def fails_third(*a, **kw):
            judged.append(a)
            if len(judged) == 3:
                raise RuntimeError("the sweep breaks")
            return verdict(*a, **kw)

        with mock.patch.object(signals, "body_verdict", side_effect=fails_third), self.assertRaises(RuntimeError):
            self.sweep(d, {str(i): '{"data": {}}' for i in range(1, 5)}, log=log)
        saved = json.loads(run_folder.browser_file(d, "form", "bodies").read_text())
        self.assertEqual((saved.get("1"), saved.get("2"), "3" in saved), ([], [], False))

    def test_the_bodies_file_is_saved_through_a_fresh_temp_file(self):
        """A fixed `.bodies-<slug>.tmp` was written through: a link planted under that name sent the verdicts to the
        file it points at, and the bodies file became that link."""
        d = self.triage_dir(self.GQL_LOG)
        outside = d.parent / "outside.txt"
        outside.write_text("mine")
        (run_folder.data(d) / ".bodies-form.tmp").symlink_to(outside)
        code, out = cli("body-check", str(d), "--slug", "form", "1", stdin='{"data": {"notes": []}}')[:2]
        self.assertEqual(code, 0, out)
        self.assertEqual(outside.read_text(), "mine")
        self.assertFalse(run_folder.browser_file(d, "form", "bodies").is_symlink())
        self.assertIn('"1": []', run_folder.browser_file(d, "form", "bodies").read_text())

    def test_a_sweep_with_its_own_time_cap_names_the_calls_it_did_not_reach(self):
        """run-cases sweeps before each navigation with a shorter cap: what it left is named, since the navigation
        drops those answers."""
        d = self.triage_dir(self.GQL_LOG)
        closed = lambda cmd, **kw: done(1, err="Browser 'qa' is not open")
        with FakeBrowser(closed):
            r = signals.sweep_bodies(d, "form", seconds=0)
        self.assertEqual((r["checked"], r["left"]), ([], 4))
        self.assertEqual(r["left_calls"], [f"#{i} POST /graphql" for i in range(1, 5)])

    def test_body_check_all_leaves_a_request_the_browser_dropped_as_a_suspect(self):
        d = self.triage_dir(self.GQL_LOG)
        code, out, _ = self.sweep(d, {"1": '{"data": {}}', "3": '{"data": {}}', "4": '{"data": {}}'})
        self.assertEqual(code, 0, out)
        self.assertIn("1 not read (Request #2 not found", out)
        self.assertEqual(signals.triage_signals(d, "form", RUN1).suspect_200, [("POST /graphql", "2")])

    def test_a_mutation_body_read_by_hand_is_judged_as_the_mutation_body_check_all_saw(self):
        """`body-check --all` read the request of a bulk mutation but not its answer (the browser was slow): the answer
        read by hand later is a write's, whose `failed: 2` is a partial failure."""
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [200] OK\n")
        sent = {"1": '{"query": "mutation BulkUpdate { bulkUpdate { updated failed } }"}'}
        self.sweep(d, {}, sent)  # the request is read, its answer is not
        code, out, _ = cli("body-check", str(d), "--slug", "form", "1", stdin='{"data": {"bulkUpdate": {"failed": 2}}}')
        self.assertEqual(code, 0, out)
        self.assertIn("partial failure", out)

    def test_a_graphql_call_keeps_its_name_and_kind_when_its_answer_cannot_be_read(self):
        """Found live: a create mutation sat in a run's log with no name. Its request had been read and its answer could
        not be, and what the request said was dropped with it."""
        d = self.triage_dir(self.GQL_LOG)
        code, out, _ = self.sweep(d, {"1": '{"data": {}}'}, self.SENT)  # 2: the browser holds the request, no answer
        self.assertEqual(code, 0, out)
        recorded = json.loads(run_folder.browser_file(d, "form", "bodies").read_text())
        self.assertEqual((recorded["ops"].get("2"), recorded["kinds"].get("2")), ("SaveNote", "mutation"))
        self.assertNotIn("2", recorded)  # no verdict: nobody read its answer
        self.assertNotIn("2", recorded.get("gone", []))
        t = signals.triage_signals(d, "form", RUN1)
        self.assertIn(("POST /graphql#SaveNote", 1), t.writes)
        self.assertEqual(t.suspect_200, [("POST /graphql", "2")])  # and it is still asked for

    def test_a_graphql_operation_named_for_the_signed_in_user_is_a_credential_call(self):
        """Found live: `body-check --all` read the answer of `GetCurrentUser`, the user's own profile. A GraphQL
        operation whose name holds a profile word, camel case split, is settled unread like a sign-in; a word that only
        starts like one is not (probe.credential_call: the rule's table)."""
        sent = {
            str(i): '{"operationName": "%s", "query": "%s %s { x }"}' % (op, kind, op)
            for i, (op, kind) in enumerate(
                [("GetCurrentUser", "query"), ("Me", "query"), ("WhoAmI", "query"), ("UpdateMeta", "query")]
                + [("UpdateProfile", "mutation")],
                1,
            )
        }
        d = self.triage_dir("".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 6)))
        code, out, calls = self.sweep(d, {str(i): '{"data": {"x": 1}}' for i in range(1, 6)}, sent)
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in calls if c.startswith("response-body")], ["response-body 4"])
        # each one settled with a verdict, unread: triage lists none of them whether it asks by the operation or, as
        # it did, by the path alone
        recorded = json.loads(run_folder.browser_file(d, "form", "bodies").read_text())
        self.assertEqual({i: recorded.get(i) for i in "1235"}, {i: [] for i in "1235"})
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual((t.suspect_200, t.unchecked), ([], []))  # settled unread
        self.assertIn(("POST /graphql#UpdateProfile", 1), t.writes)  # a profile write still changes data

    def test_a_graphql_sign_in_or_sign_out_operation_is_read_as_the_sign_in_path_is(self):
        """`/sign-in` and `/signin` are one path word; so are the operations SignIn, signIn and LogOut. Their answer
        carries the token, so body-check --all never reads it, and a sign-in changes no data (probe.sign_in_call: the
        rule's table)."""
        sent = {"1": '{"operationName": "SignIn", "query": "mutation SignIn { signIn { token } }"}'}
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [200] OK\n")
        code, out, calls = self.sweep(d, {"1": '{"data": {"signIn": {"token": "x"}}}'}, sent)
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in calls if c.startswith("response-body")], [])
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual((t.writes, t.changing), ([], []))

    def test_a_credential_request_is_known_by_its_path_or_its_recorded_operation(self):
        d = self.triage_dir(
            "1. [GET] http://localhost:8765/api/users/me => [200] OK\n"
            "2. [POST] http://localhost:8765/api/auth/token => [200] OK\n"
            "3. [GET] http://localhost:8765/api/zones => [200] OK\n"
            "4. [POST] http://localhost:8765/graphql => [200] OK\n"
            "5. [POST] http://localhost:8765/graphql => [200] OK\n"
        )
        signals._record(signals.held(d, "form"), "4", "GetCurrentUser", False)
        signals._record(signals.held(d, "form"), "5", "SaveNote", True)
        got = {i: signals.credential_request(d, "form", i) for i in "123456"}
        self.assertEqual(got, {"1": True, "2": True, "3": False, "4": True, "5": False, "6": False})

    def test_triage_lists_the_calls_that_can_have_changed_data(self):
        """What a report says a run changed: a write the server refused changed nothing."""
        d = self.triage_dir(
            "1. [PUT] http://localhost:8765/api/zones/9 => [400] Bad Request\n"
            "2. [DELETE] http://localhost:8765/api/zones/9 => [500] Internal Server Error\n"  # it may have stored
            "3. [POST] http://localhost:8765/api/zones => [201] Created\n"
            "4. [GET] http://localhost:8765/api/zones => [200] OK\n"
            "5. [PATCH] http://localhost:8765/api/zones/9 => [FAILED] net::ERR_FAILED\n"
        )
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(
            t.writes,
            [
                ("PUT /api/zones/:id", 1),
                ("DELETE /api/zones/:id", 1),
                ("POST /api/zones", 1),
                ("PATCH /api/zones/:id", 1),
            ],
        )
        self.assertEqual(
            t.changing,
            [
                ("DELETE /api/zones/:id", 1),
                ("POST /api/zones", 1),
                ("PATCH /api/zones/:id", 1),
            ],
        )

    def test_a_binary_body_playwright_saved_to_a_file_is_removed_not_read(self):
        dump = self.proj / ".playwright-cli" / "response-2026-11-25T10-00-00-000Z.png"
        dump.parent.mkdir()
        dump.write_bytes(b"\x89PNG")
        self.assertEqual(signals._saved_body(f"{dump}\n"), "")
        self.assertFalse(dump.exists())
        keep = self.proj / "response-notes.txt"
        keep.write_text("x")
        for text in ('{"data": {}}', str(keep), f"see {dump}", ""):
            self.assertEqual(signals._saved_body(text), text)
        self.assertTrue(keep.exists())

    def test_concurrent_sweep_runs_in_parallel_with_exact_sequential_parity(self):
        """_sweep runs live browser reads in parallel (up to SWEEP_WORKERS) and produces bit-for-bit identical
        checked/gone/unread/why/left_calls and bodies-<slug>.json as sequential execution, even when a later unread
        item fails before an earlier one."""
        import threading

        self.assertEqual(signals.SWEEP_WORKERS, 6)
        gql_get = "http://localhost:8765/graphql?operationName=GetNotes&extensions=%7B%7D"
        log_lines = [
            "1. [POST] http://localhost:8765/graphql => [200] OK\n",
            "2. [POST] http://localhost:8765/graphql => [200] OK\n",
            "3. [POST] http://localhost:8765/graphql => [200] OK\n",
            "4. [POST] http://localhost:8765/graphql => [200] OK\n",  # unread #1 (slower)
            f"5. [GET] {gql_get} => [200] OK\n",
            "6. [POST] http://localhost:8765/graphql => [200] OK\n",  # unread #2 (faster)
            "7. [POST] http://localhost:8765/graphql => [200] OK\n",  # empty body -> gone
            "8. [POST] http://localhost:8765/graphql => [200] OK\n",  # not in `asked` -> already gone
            "9. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n",
            "10. [POST] http://localhost:8765/api/zones => [500] Internal Server Error\n",
            "11. [GET] http://localhost:8765/api/missing/1 => [404] Not Found\n",  # past SWEEP_CALLS cap
            "12. [GET] http://localhost:8765/api/lost/2 => [404] Not Found\n",  # past the cap (another shape: #209)
        ]
        log = "".join(log_lines)
        # Browser still holds every request except #8 (already dropped before sweep)
        browser_log = "".join(line for line in log_lines if not line.startswith("8. "))
        sent = {
            "1": '{"operationName": "Notes", "query": "query Notes { notes { id } }"}',
            "2": '{"operationName": "SaveNote", "query": "mutation SaveNote { saveNote { errors { message } } }"}',
            "3": '{"operationName": "BulkUpdate", "query": "mutation BulkUpdate { bulkUpdate { failed } }"}',
            "4": '{"operationName": "SlowFail", "query": "mutation SlowFail { x }"}',
            "6": '{"operationName": "FastFail", "query": "query FastFail { x }"}',
            "7": '{"operationName": "NavDropped", "query": "query NavDropped { x }"}',
        }
        got = {
            "1": '{"data": {"notes": []}}',
            "2": '{"data": {"saveNote": {"errors": [{"message": "Too long"}]}}}',
            "3": '{"data": {"bulkUpdate": {"failed": 1}}}',
            "5": '{"data": {"notes": []}}',
            "7": "\n",
            "9": '{"ok": false}',
            "10": "PG::SyntaxError: ERROR: syntax error at or near",
        }
        errs = {"4": "Request #4 timed out first", "6": "Request #6 dropped faster"}

        def make_dir(name):
            self.config(releaseTemplates=TEMPLATES, allowedHosts=["localhost"])
            d = self.rundir(name, plan={**PLAN1, "questions": []}, runs=[("form", RUN1)])
            run_folder.browser_file(d, "form", "requests").write_text(log)
            return d

        def run_sweep(d, *, parallel_barrier):
            lock = threading.Lock()
            in_flight, max_in_flight, arrived = 0, 0, 0
            fast_failed = threading.Event()

            def fake(cmd, **kw):
                nonlocal in_flight, max_in_flight, arrived
                if cmd[2:] == ["requests", "--all"]:
                    return done(0, out="### Result\n" + browser_log)
                verb, idx = cmd[3], cmd[4]
                if parallel_barrier is not None:
                    with lock:
                        in_flight += 1
                        max_in_flight = max(max_in_flight, in_flight)
                        first_wave = verb == "request-body" and arrived < signals.SWEEP_WORKERS
                        if first_wave:
                            arrived += 1
                    try:
                        if first_wave:
                            parallel_barrier.wait()
                        if verb == "response-body" and idx == "4":
                            fast_failed.wait(timeout=2)  # force #6 to fail before #4 finishes
                        if verb == "response-body" and idx == "6":
                            fast_failed.set()
                        return _answer(verb, idx)
                    finally:
                        with lock:
                            in_flight -= 1
                return _answer(verb, idx)

            def _answer(verb, idx):
                held = got if verb == "response-body" else sent
                if idx not in held:
                    return done(1, err=errs.get(idx, f"Request #{idx} not found"))
                return done(0, out=held[idx])

            with (
                mock.patch.object(signals, "SWEEP_CALLS", 10),
                FakeBrowser(fake),
            ):
                res = signals.sweep_bodies(d, "form")
            return res, max_in_flight

        d_par = make_dir("2026-11-23-PROJ-par")
        par_res, max_in_flight = run_sweep(d_par, parallel_barrier=threading.Barrier(signals.SWEEP_WORKERS, timeout=3))
        self.assertEqual(max_in_flight, signals.SWEEP_WORKERS)

        d_seq = make_dir("2026-11-23-PROJ-seq")
        with mock.patch.object(signals, "SWEEP_WORKERS", 1):
            seq_res, _ = run_sweep(d_seq, parallel_barrier=None)

        self.assertEqual(par_res, seq_res)
        self.assertEqual(par_res["why"], "Request #4 timed out first")  # deterministic batch order, not #6
        self.assertEqual(par_res["left"], 2)
        self.assertEqual(par_res["left_calls"], ["#11 GET /api/missing/1", "#12 GET /api/lost/2"])
        self.assertEqual(
            json.loads(run_folder.browser_file(d_par, "form", "bodies").read_text()),
            json.loads(run_folder.browser_file(d_seq, "form", "bodies").read_text()),
        )

    def test_concurrent_sweep_never_reads_credential_graphql_responses(self):
        """Under concurrency, request-body runs first and credential operations (sign-in, profile, GET, batched)
        NEVER invoke response-body."""
        import threading

        gql_get_cred = "http://localhost:8765/graphql?operationName=CurrentUser&extensions=%7B%7D"
        log = (
            "".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 9))
            + f"9. [GET] {gql_get_cred} => [200] OK\n"
            + "10. [POST] http://localhost:8765/graphql => [200] OK\n"
        )
        d = self.triage_dir(log)
        batch_cred = json.dumps(
            [
                {"operationName": "GetZones", "query": "query GetZones { zones { id } }"},
                {"operationName": "WhoAmI", "query": "query WhoAmI { me { id } }"},
            ]
        )
        sent = {
            "1": '{"operationName": "GetCurrentUser", "query": "query GetCurrentUser { me { id } }"}',
            "2": '{"operationName": "Notes", "query": "query Notes { notes { id } }"}',
            "3": '{"operationName": "RefreshToken", "query": "mutation RefreshToken { refreshToken { jwt } }"}',
            "4": '{"operationName": "Me", "query": "query Me { me { id } }"}',
            "5": '{"operationName": "SaveNote", "query": "mutation SaveNote { saveNote { errors { message } } }"}',
            "6": '{"operationName": "SignIn", "query": "mutation SignIn { signIn { jwt } }"}',
            "7": '{"operationName": "UpdateProfile", "query": "mutation UpdateProfile { updateProfile { ok } }"}',
            "8": '{"operationName": "Zones", "query": "query Zones { zones { id } }"}',
            "10": batch_cred,
        }
        cred_ids = {"1", "3", "4", "6", "7", "9", "10"}
        got = {str(i): f'{{"data": {{"n": {i}, "secret": "never-read-{i}"}}}}' for i in range(1, 11)}
        got["5"] = '{"data": {"saveNote": {"errors": [{"message": "Too long"}]}}}'
        calls, lock = [], threading.Lock()
        barrier = threading.Barrier(signals.SWEEP_WORKERS, timeout=3)
        arrived = 0

        def fake(cmd, **kw):
            nonlocal arrived
            if cmd[2:] == ["requests", "--all"]:
                return done(0, out="### Result\n" + log)
            verb, idx = cmd[3], cmd[4]
            with lock:
                calls.append(f"{verb} {idx}")
                first_wave = verb == "request-body" and arrived < signals.SWEEP_WORKERS
                if first_wave:
                    arrived += 1
            if first_wave:
                barrier.wait()
            if verb == "response-body":
                self.assertNotIn(idx, cred_ids, f"response-body called for credential op #{idx}")
                return done(0, out=got[idx])
            return done(0, out=sent[idx]) if idx in sent else done(1, err="no body")

        with FakeBrowser(fake):
            res = signals.sweep_bodies(d, "form")
        self.assertEqual(
            sorted(c for c in calls if c.startswith("response-body")),
            ["response-body 2", "response-body 5", "response-body 8"],
        )
        self.assertEqual(len(res["checked"]), 10)
        bodies_text = run_folder.browser_file(d, "form", "bodies").read_text()
        self.assertNotIn("never-read-", bodies_text)
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual((t.suspect_200, t.unchecked), ([], []))

    def test_concurrent_sweep_cancels_unstarted_calls_on_deadline_and_lists_left_calls(self):
        """Once the sweep deadline expires, unstarted queued items are cancelled/skipped without spawning pw and
        appear in left_calls in original order alongside calls past SWEEP_CALLS."""
        import threading
        import time

        log = "".join(f"{i}. [POST] http://localhost:8765/graphql => [200] OK\n" for i in range(1, 9))
        d = self.triage_dir(log)
        barrier = threading.Barrier(2, timeout=3)
        calls, lock = [], threading.Lock()
        sweep_seconds = 0.12
        started_at = None

        def fake(cmd, **kw):
            nonlocal started_at
            if cmd[2:] == ["requests", "--all"]:
                started_at = time.monotonic()
                return done(0, out="### Result\n" + log)
            verb, idx = cmd[3], cmd[4]
            with lock:
                calls.append(f"{verb} {idx}")
            if verb == "request-body":
                barrier.wait()
                # hold wave 1 past the sweep deadline so queued wave 2 (#3..#6) cannot start
                while started_at is not None and time.monotonic() < started_at + sweep_seconds + 0.05:
                    time.sleep(0.01)
                return done(0, out='{"operationName": "Notes", "query": "query Notes { notes { id } }"}')
            return done(0, out='{"data": {"notes": []}}')

        with (
            mock.patch.object(signals, "SWEEP_WORKERS", 2),
            mock.patch.object(signals, "SWEEP_CALLS", 6),
            FakeBrowser(fake),
        ):
            r = signals.sweep_bodies(d, "form", seconds=sweep_seconds)
        self.assertEqual([i for i, _, _ in r["checked"]], ["1", "2"])
        self.assertEqual(r["left"], 6)
        self.assertEqual(r["left_calls"], [f"#{i} POST /graphql" for i in range(3, 9)])
        self.assertEqual(sorted(calls), ["request-body 1", "request-body 2", "response-body 1", "response-body 2"])

    def test_concurrent_sweep_cleans_binary_files_on_main_thread_including_duplicates(self):
        """Binary .playwright-cli/response-* paths returned by multiple workers (including duplicate paths from a
        same-millisecond collision) are never unlinked inside worker threads and are cleaned safely on the main
        thread, tolerating OSError."""
        import threading
        from pathlib import Path

        bin_dir = self.proj / ".playwright-cli"
        bin_dir.mkdir()
        shared = bin_dir / "response-2026-12-02T10-00-00-000Z.bin"
        other = bin_dir / "response-2026-12-02T10-00-00-001Z.png"
        shared.write_bytes(b"\x00\x01\x02")
        other.write_bytes(b"\x89PNG")
        log = "".join(f"{i}. [POST] http://localhost:8765/api/upload{i} => [200] OK\n" for i in range(1, 5))  # 4 shapes
        d = self.triage_dir(log)
        got = {"1": f"{shared}\n", "2": f"{shared}\n", "3": f"{other}\n", "4": '{"ok": true}'}
        barrier = threading.Barrier(4, timeout=3)
        exists_in_worker = []

        def fake(cmd, **kw):
            if cmd[2:] == ["requests", "--all"]:
                return done(0, out="### Result\n" + log)
            barrier.wait()
            exists_in_worker.append((shared.exists(), other.exists()))
            return done(0, out=got[cmd[4]])

        saved_threads = []
        orig_saved = signals._saved_body

        def spy_saved(text, *a, **kw):
            saved_threads.append(threading.current_thread() is threading.main_thread())
            return orig_saved(text, *a, **kw)

        with (
            mock.patch.object(signals, "_saved_body", side_effect=spy_saved),
            FakeBrowser(fake),
        ):
            r = signals.sweep_bodies(d, "form")
        self.assertEqual(exists_in_worker, [(True, True)] * 4)  # no worker unlinked files while others ran
        self.assertTrue(saved_threads and all(saved_threads))  # every cleanup ran on the main thread
        self.assertFalse(shared.exists())
        self.assertFalse(other.exists())
        self.assertEqual(([i for i, _, _ in r["checked"]], r["gone"], r["unread"]), (["1", "2", "3", "4"], 0, 0))
        # defensive OSError tolerance (e.g., locked file on Windows)
        locked = bin_dir / "response-2026-12-02T10-00-00-002Z.bin"
        locked.write_bytes(b"\x00")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("in use")):
            self.assertEqual(signals._saved_body(f"{locked}\n"), "")

    def test_single_live_call_sweep_avoids_thread_pool(self):
        """Fast sequential path: when <= 1 call is live (even alongside already-gone calls), no pool is created."""
        import concurrent.futures

        log = (
            "1. [POST] http://localhost:8765/api/zones => [500] Error\n"
            "2. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"
        )
        d = self.triage_dir(log)
        browser_log = "2. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"  # #1 is already gone
        with mock.patch.object(concurrent.futures, "ThreadPoolExecutor", side_effect=AssertionError("pool created")):
            code, out, calls = self.sweep(d, {"2": '{"ok": true}'}, log=browser_log)
        self.assertEqual((code, calls), (0, ["response-body 2"]), out)
        self.assertIn("1 bodies read, 0 with a finding, 1 with no body left", out)

    def test_an_empty_body_is_not_judged_clean(self):  # the browser drops a response's body when the page navigates
        d = self.triage_dir(self.GQL_LOG + "5. [DELETE] http://localhost:8765/api/zones/9 => [204] No Content\n")
        bad = '{"data": {"saveNote": {"note": null, "errors": [{"message": "Too long"}]}}}'
        code, out, _ = self.sweep(d, {"1": "\n", "2": "", "3": bad, "4": '{"data": {}}', "5": ""})
        self.assertEqual(code, 0, out)
        self.assertIn("3 bodies read, 1 with a finding, 2 with no body left", out)  # the 204 has none to read: read
        recorded = json.loads(run_folder.browser_file(d, "form", "bodies").read_text())
        self.assertEqual((sorted(k for k in recorded if k.isdigit()), recorded["gone"]), (["3", "4", "5"], ["1", "2"]))
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual((len(t.app), t.suspect_200, t.unchecked), (1, [], []))  # nothing left to ask for
        code, out, _ = cli("body-check", str(d), "--slug", "form", "1", stdin="\n")  # by hand: the same answer
        self.assertEqual(code, 0)
        self.assertIn("no body left", out)
        self.assertNotIn("nothing suspicious", out)

    def test_body_check_all_saves_the_request_log_itself(self):  # one command right after a write, before a reload
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", RUN1)])
        self.config(releaseTemplates=TEMPLATES, allowedHosts=["localhost"])
        code, out, calls = self.sweep(
            d, {"1": '{"ok": false}'}, log="1. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"
        )
        self.assertEqual((code, calls), (0, ["response-body 1"]), out)
        self.assertIn("#1 PUT /api/zones/7 → 200: error body: ok false", out)
        self.assertIn("1. [PUT]", run_folder.browser_file(d, "form", "requests").read_text())

    def test_the_saved_request_log_keeps_the_calls_the_browser_has_dropped(self):
        """Found live: the browser tool lists only the last 200 requests from before a navigation, and each save of the
        log replaced the one before, so a long run's log began in its middle and its early failed calls reached no
        triage. A list that numbers a request another way (a restarted browser, another tab) is a new list."""
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", RUN1)])
        self.config(releaseTemplates=TEMPLATES, allowedHosts=["localhost"])
        log = run_folder.browser_file(d, "form", "requests")
        log.write_text(
            "1. [POST] http://localhost:8765/api/zones => [500] Internal Server Error\n"
            "2. [GET] http://localhost:8765/api/zones => [200] OK\n"
            "3. [PUT] http://localhost:8765/api/zones/7\n"  # still under way when the log was saved
        )
        later = (
            "3. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"
            "4. [GET] http://localhost:8765/api/zones => [200] OK\n"
            "\nNote: 12 static requests not shown, run with --static option to see them.\n"
        )
        code, out, calls = self.sweep(d, {"3": '{"ok": true}'}, log=later)
        self.assertEqual(code, 0, out)
        saved = log.read_text()
        self.assertEqual([x.split(".")[0] for x in saved.splitlines() if x[:1].isdigit()], ["1", "2", "3", "4"])
        self.assertIn("3. [PUT] http://localhost:8765/api/zones/7 => [200] OK", saved)  # as the browser has it now
        self.assertEqual(calls, ["response-body 3"])  # #1 is the browser's no more: nothing to ask it for
        self.assertIn("1 bodies read, 0 with a finding, 1 with no body left", out)
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual([k for k, _, _ in t.app], ["POST /api/zones → 500"])  # the early failure reaches triage
        self.assertEqual(t.unchecked, [])  # and is not asked for again
        other = "1. [GET] http://localhost:8765/api/alarms => [200] OK\n"
        self.sweep(d, {}, log=other)
        self.assertEqual(log.read_text(), "### Result\n" + other)

    def test_a_request_list_joins_the_log_only_when_it_is_the_same_list(self):
        line = lambda n, path: f"{n}. [GET] http://localhost:8765{path} => [200] OK\n"
        old = line(5, "/a") + line(6, "/b")
        self.assertEqual(signals.merged_requests(old, line(300, "/z")), old + line(300, "/z"))  # later calls
        self.assertEqual(signals.merged_requests(old, line(1, "/z")), line(1, "/z"))  # numbered from the start again
        self.assertEqual(signals.merged_requests(old, line(6, "/other")), line(6, "/other"))
        self.assertEqual(signals.merged_requests("", line(1, "/z")), line(1, "/z"))
        self.assertEqual(signals.merged_requests(old, "### Result\n"), old + "### Result\n")  # nothing new listed

    def test_body_check_all_needs_the_requests_log(self):
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", RUN1)])
        code, out, calls = self.sweep(d, {})
        self.assertEqual((code, calls), (2, []))
        self.assertIn("requests-form.log", out)

    def test_suspect_200s_are_graphql_rpc_and_writes_without_auth_paths(self):
        d = self.triage_dir(
            "1. [POST] http://localhost:8765/graphql => [200] OK\n"
            "2. [POST] http://localhost:8765/api/auth/token => [200] OK\n"
            "3. [GET] http://localhost:8765/api/zones => [200] OK\n"
            "4. [PUT] http://localhost:8765/api/zones/7 => [200] OK\n"
            "5. [PUT] http://localhost:8765/api/zones/8 => [200] OK\n"
            "6. [POST] http://localhost:8765/api/profile => [200] OK\n"
            "7. [DELETE] http://localhost:8765/api/zones/9 => [204] No Content\n"
            "8. [POST] http://localhost:8765/api/jobs => [200] OK\n"
            "9. [POST] https://cdn.example.com/rpc => [200] OK\n"
        )
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(t.app, [])  # nothing is a signal until a body says so
        self.assertEqual(
            t.suspect_200, [("POST /graphql", "1"), ("PUT /api/zones/:id", "4"), ("DELETE /api/zones/:id", "7")]
        )
        run = {**RUN1, "notes": "PUT /api/zones/:id saves the zone, body checked."}
        self.assertEqual(
            [k for k, _ in signals.triage_signals(d, "form", run).suspect_200],
            ["POST /graphql", "DELETE /api/zones/:id", "POST /api/jobs"],
        )  # a named call is cleared, the next one fills in

    def test_a_checked_body_makes_its_call_a_severe_signal_and_a_clean_one_clears_it(self):
        d = self.triage_dir(
            "1. [POST] http://localhost:8765/graphql => [200] OK\n"
            "2. [POST] http://localhost:8765/api/zones => [200] OK\n"
            "3. [POST] http://localhost:8765/api/zones => [500] Internal Server Error\n"
        )
        code, out, _ = cli("body-check", str(d), "--slug", "form", "1", stdin='{"errors": [{"message": "Forbidden"}]}')
        self.assertEqual(code, 0, out)
        self.assertIn("error body: errors: Forbidden", out)
        code, out, _ = cli("body-check", str(d), "--slug", "form", "2", stdin='{"id": 7, "name": "qa-sdet-z"}')
        self.assertIn("nothing suspicious", out)
        cli("body-check", str(d), "--slug", "form", "3", stdin="PG::SyntaxError: ERROR: syntax error at or near")
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(
            [k for k, _, _ in t.app],
            ["POST /graphql → 200 [error body: errors: Forbidden]", "POST /api/zones → 500 [leak: SQL error]"],
        )
        self.assertEqual(t.suspect_200, [])
        self.assertEqual([signals.signal_severity(k) for k, _, _ in t.app], ["severe", "severe"])
        code, out, _ = triage(str(d), "--slug", "form")
        self.assertLess(out.index("SEVERE"), out.index("#1 POST /graphql → 200"))
        self.assertNotIn("SUSPECT 200", out)

    def test_body_check_text_is_scrubbed_and_a_missing_request_still_checks(self):
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [200] OK\n")
        code, out, _ = cli(
            "body-check",
            str(d),
            "--slug",
            "form",
            "1",
            stdin='{"errors": [{"message": "bad apiKey=sk-12345678901234567890 for x"}]}',
        )
        self.assertNotIn("12345678901234567890", out)
        self.assertNotIn("12345678901234567890", run_folder.browser_file(d, "form", "bodies").read_text())
        code, out, _ = cli("body-check", str(d), "--slug", "form", "99", stdin="<!doctype html>")
        self.assertEqual(code, 0)
        self.assertIn("nothing suspicious", out)  # no such request in the log: no path to call it an API
        code, _, err = cli("body-check", str(d), "--slug", "form", "x", stdin="{}")
        self.assertEqual(code, 2)

    def test_triage_groups_severe_signals_before_client_errors(self):
        d = self.triage_dir(
            "1. [GET] http://localhost:8765/api/closures.json => [404] Not Found\n"
            "2. [POST] http://localhost:8765/form => [500] Error\n"
            "3. [POST] http://localhost:8765/graphql => [200] OK\n",
            console='[ERROR] column "x" does not exist SQLSTATE 42703 @ :1\n[ERROR] plain failure @ :1\n',
        )
        code, out, _ = triage(str(d), "--slug", "form")
        self.assertEqual(code, 0)
        sev, client, other, suspect = (out.index(w) for w in ("SEVERE", "CLIENT 4xx", "OTHER", "SUSPECT 200"))
        self.assertTrue(
            sev
            < out.index("#2 POST /form → 500")
            < client
            < out.index("#1 GET /api/closures.json → 404")
            < other
            < suspect
            < out.index("#3 POST /graphql")
        )
        self.assertIn('console: column "x" does not exist SQLSTATE 42703 [leak: SQL error]', out.split("CLIENT 4xx")[0])
        self.assertIn("qa-mem body-check", out)

    def pass_draft(self, requests, console=None, run=RUN1, **kw):
        d = self.triage_dir(requests, console, run=run, **kw)
        for c in run.get("cases") or []:
            (d / f"evidence/{c['id']}.png").write_bytes(b"png")
        report.write_report(d)
        h = report.render_handoff(d)
        return d, h.split("## What to do")[1].split("\n## ")[0], (d / "JIRA.md").read_text()

    def test_a_pass_draft_warns_about_unexplained_severe_signals_and_the_verdict_stays(self):
        d, check, txt = self.pass_draft(
            "1. [POST] http://localhost:8765/form => [500] Internal Server Error\n"
            "2. [GET] http://localhost:8765/api/closures.json => [404] Not Found\n",
            console="[ERROR] TypeError: rows is undefined @ :1\n",
        )
        self.assertIn(
            "   - 1 severe browser signal on its pages no bug explains (a 5xx, a failed request, an error body or a "
            "leak): a pass over them may hide a bug. Read Browser errors under Not checked in REPORT.md first.\n",
            check,
        )
        self.assertIn(
            "   - 2 other unexplained browser signals (4xx, console errors, request loops): see Browser errors "
            "under Not checked in REPORT.md.\n",
            check,
        )
        r = (d / "REPORT.md").read_text()
        self.assertIn(
            "- /form: POST /form → 500\n", r.split("- Browser errors no bug explains:\n")[1]
        )  # named there, once
        self.assertNotIn("signal", txt)  # the comment stays clean
        self.assertTrue(r.split("\n\n")[1].startswith("**PASSED** · "), r)  # signals never change a verdict
        self.assertIn("\n\n✅ PASS · ", report.render_handoff(d))

    def test_a_severe_signal_past_the_shown_ones_is_still_listed(self):  # the warning sends the reader there
        log = "".join(
            f"{i}. [GET] http://localhost:8765/api/avatars/{i}.png => [404] Not Found\n" for i in range(1, 21)
        )
        d, check, _ = self.pass_draft(
            log + "21. [POST] http://localhost:8765/api/zones => [500] Internal Server Error\n"
        )
        self.assertIn("1 severe browser signal on its pages no bug explains", check)
        sec = (d / "REPORT.md").read_text().split("- Browser errors no bug explains:\n")[1].split("\n## ")[0]
        self.assertIn("- /form: POST /api/zones → 500\n", sec)
        self.assertIn("- /form: GET /api/avatars/15.png → 404\n", sec)
        self.assertNotIn("avatars/16.png", sec)
        self.assertIn("  - \\+5 more in the runs' request and console logs", sec)

    def test_a_pass_draft_has_no_signal_warning_when_the_run_names_the_call_or_the_user_ignored_it(self):
        _, check, _ = self.pass_draft(
            "1. [POST] http://localhost:8765/form => [500] Error\n",
            run={**RUN1, "notes": "POST /form 500 is the known fixture error, bug BUG-9."},
        )
        self.assertNotIn("signal", check)
        core.connect().close()  # the user ignored it with qa-mem signals ignore: a memory DB holds it
        ignored = {("/form", "request", "POST /form 500"): ("IGNORED", 2, "r0")}
        with mock.patch.object(signals, "signal_baseline", return_value=ignored):
            _, check, _ = self.pass_draft("1. [POST] http://localhost:8765/form => [500] Error\n")
        self.assertNotIn("signal", check)

    def test_a_checked_error_body_and_a_leak_reach_the_pass_draft(self):
        d = self.triage_dir("1. [POST] http://localhost:8765/graphql => [200] OK\n")
        cli("body-check", str(d), "--slug", "form", "1", stdin='{"errors": [{"message": "Forbidden"}]}')
        for c in RUN1.get("cases") or []:
            (d / f"evidence/{c['id']}.png").write_bytes(b"png")
        report.write_report(d)
        r = (d / "REPORT.md").read_text()
        self.assertIn("- /form: POST /graphql → 200 [error body: errors: Forbidden]\n", r)
        h = report.render_handoff(d)
        self.assertIn("   - 1 severe browser signal on its pages no bug explains", h)  # under Post the Jira comment

    def test_third_party_failures_fold_into_one_line_and_request_loops_show(self):
        self.config(releaseTemplates=TEMPLATES, allowedHosts=["localhost"])
        d = self.rundir("2026-11-23-PROJ-1", plan={**PLAN1, "questions": []}, runs=[("form", RUN1)])
        loop = "".join(f"{i}. [GET] http://localhost:8765/api/zones/{i} => [200] OK\n" for i in range(4, 10))
        run_folder.browser_file(d, "form", "requests").write_text(
            "1. [POST] http://localhost:8765/form => [500] Error\n"
            "2. [GET] https://cdn.example.com/lib.js => [404] Not Found\n"
            "3. [GET] https://tiles.example.org/1/2/3.png => [FAILED] net::ERR\n" + loop
        )
        report.write_report(d)
        sec = (d / "REPORT.md").read_text().split("- Browser errors no bug explains:\n")[1].split("\n## ")[0]
        self.assertIn("- /form: POST /form → 500", sec)
        self.assertIn("- /form: GET /api/zones/:id ×6 (the same call 6 times: a request loop?)", sec)
        self.assertNotIn("cdn.example.com", sec)
        self.assertIn("- 2 failed requests to sites outside the app (a CDN, map tiles)\n", sec)
        code, out, _ = triage(str(d), "--slug", "form")
        self.assertEqual(code, 0)
        self.assertIn("#1 POST /form → 500", out)  # the index for `response-body 1`
        self.assertIn("2 third-party", out)

    def test_no_logs_or_only_explained_ones_leave_nothing_to_act_on(self):
        for requests, console, drafts in (
            (None, None, ()),
            ("3. [GET] http://h/api/closures.json => [404] Not found\n", None, ["GET /api/closures.json → 404"]),
        ):
            r = self.signals_run(requests=requests, console=console, drafts=drafts)
            self.assertNotIn("Browser errors no bug explains", r)
            self.assertNotIn("signal", self.h.split("## What to do")[1].split("\n## ")[0])
            # a draft no run file lists is still shown (the signal it explains is not)
            self.assertEqual("Earlier bugs this run did not see" in self.h, bool(drafts))
            self.assertNotIn("Problems reading this folder", self.h)
            self.assertNotIn("Problem reading this folder", r)

    def test_page_text_in_a_message_stays_text(self):
        r = self.signals_run(
            requests=None, console="[ERROR] <img src=x onerror=alert(1)> [go](https://evil.example) | x @ :1\n"
        )
        self.assertIn("- /form: console: &lt;img src=x onerror=alert(1)> [go]\\(https://evil.example) \\| x\n", r)

    def test_a_long_list_is_cut_and_says_where_the_rest_is(self):
        rows = [f"row {chr(97 + i % 26) * (1 + i // 26)}" for i in range(30)]  # no number: one signal each (#209)
        r = self.signals_run(requests=None, console="".join(f"[ERROR] {x} failed @ :1\n" for x in rows))
        self.assertIn("- Browser errors no bug explains:\n", r)
        self.assertIn(
            f"  - /form: console: {rows[14]} failed\n  - \\+15 more in the runs' request and console logs\n",
            r,
        )
        self.assertNotIn(f"{rows[15]} failed", r)

    # ---------- #209: one signal per call shape; #210: a body finding stays in the baseline key ----------
    def test_requests_that_differ_only_by_a_record_id_are_one_signal_with_one_body_read(self):
        """#209: 2,000 failing calls of one endpoint, one record each, were 2,000 signals, each with its body to read
        (about 66 more `finish` calls). They are one signal keyed by the masked path, with how many ids it covers and
        one of them, the one its request number reads, so the explorer can repeat it."""
        log = "".join(f"{n}. [GET] http://localhost:8765/api/zones/{1000 + n} => [404] X\n" for n in range(1, 2001))
        t = signals.triage_signals(self.triage_dir(log), "form", RUN1)
        key = "GET /api/zones/:id → 404 (2000 ids, e.g. /api/zones/1001)"
        self.assertEqual([x for x in t.app if "→" in x[0]], [(key, 2000, "1")])  # (and a request loop, as before)
        self.assertEqual(t.unchecked, [("1", "GET", "/api/zones/1001")])  # one body per shape
        said = signals.triage_lines(t, "/r", "form", quiet=True)[0].splitlines()
        self.assertEqual([x for x in said if x.startswith("- ") and "→" in x], [f"- #1 {key} (×2000)"])
        # the memory baseline already masked ids: a row made from one record's failure is the shape's
        self.assertEqual(signals.signal_key(key), signals.signal_key("GET /api/zones/1001 → 404"))
        self.assertEqual(signals.signal_key(key), ("request", "GET /api/zones/:id 404"))
        ignored = {("/form", "request", "GET /api/zones/:id 404"): ("IGNORED", 4, "r0")}
        self.assertEqual([x for x in signals.drop_ignored(t, RUN1, ignored).app if "→" in x[0]], [])
        # a call on one record keeps its own path, as before
        one = signals.triage_signals(self.triage_dir(log.splitlines(True)[0] * 2), "form", RUN1)
        self.assertEqual(one.app, [("GET /api/zones/1001 → 404", 2, "1")])

    def test_one_body_read_settles_its_shape_and_its_finding_is_the_shapes(self):
        log = "".join(f"{n}. [GET] http://localhost:8765/api/zones/{n} => [500] Error\n" for n in range(1, 4))
        log += "4. [GET] http://localhost:8765/api/zones/9 => [404] Not Found\n"
        d = self.triage_dir(log)
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual([i for i, _, _ in t.unchecked], ["1", "4"])  # a 5xx first, then a 4xx: one per shape
        signals.check_body(d, "form", "2", "PG::SyntaxError: ERROR: syntax error at or near")
        t = signals.triage_signals(d, "form", RUN1)
        self.assertEqual(
            t.app[0], ("GET /api/zones/:id → 500 [leak: SQL error] (3 ids, e.g. /api/zones/2)", 3, "2")
        )  # its request number and example are the body that shows the leak
        self.assertEqual([i for i, _, _ in t.unchecked], ["4"])
        signals.check_body(d, "form", "4", None)  # gone: nothing more to read on that shape either
        self.assertEqual(signals.triage_signals(d, "form", RUN1).unchecked, [])

    def test_a_note_naming_the_shape_or_its_example_explains_every_record(self):
        log = "".join(f"{n}. [DELETE] http://localhost:8765/api/zones/{n} => [500] Error\n" for n in range(1, 4))
        for note in ("DELETE /api/zones/:id → 500 is known", "DELETE /api/zones/1 → 500 is known"):
            t = signals.triage_signals(self.triage_dir(log), "form", {**RUN1, "notes": note})
            self.assertEqual(t.app, [], note)

    def test_console_errors_that_differ_only_by_an_id_are_one_signal(self):
        console = "".join(f"[ERROR] Zone {n} failed to load @ :1\n" for n in (12, 13, 12))
        t = signals.triage_signals(self.triage_dir("", console=console), "form", RUN1)
        self.assertEqual(t.app, [("console: Zone 12 failed to load", 3, None)])

    def test_a_secret_in_a_request_path_reaches_no_signal_call_or_shape(self):
        """The log is no longer redacted whole (#212): what triage shows of it is."""
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlc2lnbmF0dXJl"
        calls = (
            f"[POST] http://localhost:8765/api/reset/{jwt} => [500] Error",
            f"[POST] http://localhost:8765/api/reset/{jwt}x => [201] Created",
            f"[GET] http://localhost:8765/api/reset/{jwt} => [200] OK",
        )
        log = "".join(f"{i}. {x}\n" for i, x in enumerate(calls * 3, 1))
        t = signals.triage_signals(self.triage_dir(log), "form", RUN1)
        self.assertNotIn("eyJ", repr(t))
        self.assertIn("POST /api/reset/[REDACTED-JWT] → 500", t.app[0][0])

    def test_an_ignored_failure_hides_no_leak_or_other_error_body_of_that_call(self):
        """#210: ignoring `GET /api/zones → 500` hid a later SQL error in its body, and ignoring one GraphQL error body
        hid every other error body of that operation; finish then closed a run over them."""
        key = lambda k: ("/form", *signals.signal_key(k))
        baseline = {
            key("GET /api/zones → 500"): ("IGNORED", 2, "r0"),
            key("POST /graphql#SaveZone → 200 [error body: errors: Forbidden]"): ("IGNORED", 2, "r0"),
        }
        triaged = lambda *keys: signals.Triage(
            app=[(k, 1, str(i)) for i, k in enumerate(keys, 1)], third_party=0, suspect_200=[], unchecked=[],
            writes=[], changing=[], telemetry=[], unread_rpc=0, observed=frozenset(),
        )  # fmt: skip
        new = (
            "GET /api/zones → 500 [leak: SQL error]",
            "POST /graphql#SaveZone → 200 [leak: stack trace]",
            "POST /graphql#SaveZone → 200 [error body: errors: Internal server error]",
        )
        self.assertEqual([k for k, _, _ in signals.drop_ignored(triaged(*new), RUN1, baseline).app], list(new))
        shown, _ = signals.run_signals("/r", "run-form.json", RUN1, baseline=baseline, triaged=triaged(*new))
        self.assertEqual([k for k, _ in shown], list(new))
        seen = ("GET /api/zones → 500", "POST /graphql#SaveZone → 200 [error body: errors: Forbidden]")
        self.assertEqual(signals.drop_ignored(triaged(*seen), RUN1, baseline).app, [])  # what was ignored stays so
        # a row from before the suffix keeps matching the plain failure it was made from
        old = {("/form", "request", "GET /api/zones 500"): ("IGNORED", 2, "r0")}
        self.assertEqual(signals.drop_ignored(triaged("GET /api/zones → 500"), RUN1, old).app, [])

    def test_the_baseline_key_keeps_the_kind_of_body_finding_with_ids_masked(self):
        k = signals.signal_key
        self.assertEqual(
            k("PUT /api/zones/7 → 200 [error body: errors: Zone 42 is locked by job 7; leak: stack trace]"),
            ("request", "PUT /api/zones/:id 200 [error body: errors: Zone N is; leak: stack trace]"),
        )
        self.assertEqual(
            k("GET /api/zones/:id → 500 [leak: SQL error] (3 ids, e.g. /api/zones/2)"),
            ("request", "GET /api/zones/:id 500 [leak: SQL error]"),
        )
        self.assertEqual(
            k("GET /api/x/:id → FAILED net::ERR_ABORTED (2 ids, e.g. /api/x/1)"),
            ("request", "GET /api/x/:id FAILED net::ERR_ABORTED"),
        )


class ConsoleErrors(unittest.TestCase):
    """signals.console_errors: the error messages of a saved console log with where each came from, the one parser
    triage and `qa-mem console-card` share."""

    def test_triage_reads_a_log_as_its_file_scrub_writes_it(self):  # #69: a secret name's value outside a URL too
        log = '[ERROR] login failed password=hunter2 {"api_key": "k-demo-123"} @ :1\n'
        self.assertEqual(
            signals._redacted(log), '[ERROR] login failed password=[REDACTED] {"api_key": "[REDACTED]"} @ :1\n'
        )

    def test_errors_with_their_source_and_nothing_else(self):
        """A [ERROR] line's source is its ` @ <source>:<line>` end; a page error (an uncaught exception, no [LEVEL]) has
        its first stack line. Headers, warnings, stack lines and "Failed to load resource" (the request log has those)
        are no message."""
        self.assertEqual(
            signals.console_errors(CONSOLE_LOG),
            [
                ("Zone save failed: 500", ":1"),
                (
                    "TypeError: rows is undefined",
                    "at eval (eval at <anonymous> (eval at evaluate (:370:30)), <anonymous>:1:35)",
                ),
            ],
        )
        log = (
            "[WARNING] slow @ a.js:1\n[error] lower case @ http://localhost:8765/b.js:7\nRangeError: bad\n"
            "SyntaxError: x\n    at first (http://localhost:8765/c.js:3:9)\n    at second (c.js:1:1)\n"
        )
        self.assertEqual(
            signals.console_errors(log),
            [
                ("lower case", "http://localhost:8765/b.js:7"),
                ("RangeError: bad", ""),  # no stack line of its own: where it came from is unknown
                ("SyntaxError: x", "at first (http://localhost:8765/c.js:3:9)"),
            ],
        )
        self.assertEqual(signals.console_errors("[ERROR]\n\n### Result\n"), [])

    def test_a_message_over_several_lines_takes_the_source_on_its_last_line(self):
        msg = 'Warning: Each child in a list should have a unique "key" prop.'
        console = (
            f"[ERROR] {msg}\n\nCheck the render method of `ZoneList`.\n"
            "    at li\n    at ZoneList (http://localhost:8765/src/ZoneList.jsx:12:5) @ http://localhost:8765/r.js:5:3\n"
            "[ERROR] after it @ :2\n"
        )
        self.assertEqual(signals.console_errors(console), [(msg, "http://localhost:8765/r.js:5:3"), ("after it", ":2")])
        self.assertEqual(signals.console_errors(f"[ERROR] {msg}\n  never ends\n"), [(msg, "")])
        # its source given as empty: a stack line after it is still not its source
        self.assertEqual(signals.console_errors(f"[ERROR] {msg}\nmore @ \n    at x\n"), [(msg, "")])

    def test_a_stack_line_names_only_the_page_error_just_before_it(self):  # mutation testing
        self.assertEqual(
            signals.console_errors("TypeError: t\n at f (a.js:1:2)\n"), [("TypeError: t", "at f (a.js:1:2)")]
        )
        self.assertEqual(signals.console_errors("[ERROR] a @ \n    at x\n"), [("a", "")])  # its source, given empty
        self.assertEqual(signals.console_errors("[WARNING] w @ :1\n    at x\n### Result\n    at y\n"), [])


if __name__ == "__main__":
    unittest.main()
