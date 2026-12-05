"""/qa-sdet:qa-plan --trace's two helpers: `qa-mem trace-context` (one read-only bundle: the source folders with their git
state, the Jira tickets, memory and the code map across frontend, backend and tests, qa-rules.md) and `qa-mem trace-out`
(the path of a saved trace in qa-out/traces/, only with --save)."""

import hashlib
import json
import os
import stat
import subprocess
from datetime import datetime
from pathlib import Path
from unittest import mock

from support import FIX, Base, cli, core, done, git, git_repo

from qa_sdet import ingest, trace

FE, BE, E2E = str(FIX / "frontend"), str(FIX / "backend"), str(FIX / "e2e")
# the code map of tests/fixture-src as the qa-mapper writes it: the form's field is `speed`, a text input with no
# `required`; the backend's is `speedLimit`, a required integer (the fixture's planted contract bug)
ROWS = [
    ("/form.html", "route", "Speed zone", "SpeedZoneForm", "src/routes.js:4", FE, "frontend"),
    (
        "/form.html",
        "rule",
        "speed",
        "min 0, max 130, type text, not required",
        "src/components/SpeedZoneForm.jsx:8",
        FE,
    ),
    ("/form.html", "locator", "Save", "getByTestId('speed-zone-save')", "src/components/SpeedZoneForm.jsx:9", FE),
    ("/index.html", "route", "Incidents", "IncidentsTable", "src/routes.js:3", FE, "frontend"),
    (
        "*",
        "rule",
        "POST /api/zones speedLimit",
        "integer, min 0, max 130, required",
        "routes/zones.js:6",
        BE,
        "backend",
    ),
    ("*", "api", "POST /api/zones", "create zone", "routes/zones.js:10", BE, "backend"),
    ("*", "api", "GET /api/admin/stats", "no page calls it", "routes/admin.js:2", BE, "backend"),
    (
        "/form.html",
        "locator",
        "speedLimit",
        "getByLabel('Speed limit (km/h)')",
        "pages/SpeedZonePage.ts:6",
        E2E,
        "tests",
    ),
]
RUN = {  # an earlier run on the form: a fact and a bug, on build 1.44.0
    "run_id": "r-1",
    "mode": "explore",
    "target": "/form.html",
    "build": "1.44.0",
    "status": "COMPLETED",
    "summary": "s",
    "pages": [
        {
            "route": "/form.html",
            "name": "Speed zone",
            "facts": [
                {"kind": "validation", "text": "speed limit field takes 131 with no error", "source": "observed"}
            ],
        }
    ],
    "bugs": [
        {"route": "/form.html", "title": "Speed zone saves 131", "symptom": "speed limit 131 saved", "severity": "HIGH"}
    ],
}
BEARER = "Bearer abc123abc123abc123"  # synthetic: low entropy, shaped only for scrub's bearer rule


def files(top):
    """{path: (size, mtime_ns, sha1)} of every file and link under top: what a read-only call must leave alone."""
    out = {}
    for p in sorted(Path(top).rglob("*")):
        st = os.lstat(p)
        digest = hashlib.sha1(p.read_bytes()).hexdigest() if stat.S_ISREG(st.st_mode) else ""  # noqa: S324
        out[str(p)] = (st.st_size if stat.S_ISREG(st.st_mode) else 0, st.st_mtime_ns, digest)
    return out


def changed(before, after):
    """The paths a call added, removed or changed. A read-only open of the WAL-mode memory DB leaves SQLite's
    shared-memory index (<db>-shm) and an empty <db>-wal beside it, as every core.connect_ro reader does (report,
    plan-find): no write of the DB, whose bytes the callers check."""
    sidecar = lambda p: p.endswith(".db-shm") or (p.endswith(".db-wal") and after.get(p, (0,))[0] == 0)
    return sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p) and not sidecar(p))


def doc(text):
    """A Jira Cloud rich-text (ADF) paragraph."""
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


def fake_acli(views, comments=None):
    """subprocess.run's side_effect for a read-only acli: `workitem view <KEY>` answers from views[KEY], `comment
    list --key <KEY>` from comments[KEY]; any other acli call fails the test. Other programs (the card's `git log`)
    run as they would."""
    real = subprocess.run

    def run(argv, **kw):
        if argv[0] != "/usr/bin/acli":
            return real(argv, **kw)
        if argv[1:4] == ["jira", "workitem", "view"]:
            return views.get(argv[4]) or done(1, err=f"{argv[4]} not found")
        if argv[1:5] == ["jira", "workitem", "comment", "list"]:
            return (comments or {}).get(argv[argv.index("--key") + 1], done(0, out="[]"))
        raise AssertionError(f"trace-context sent an acli call it should not: {argv}")

    return run


class TraceContext(Base):
    """`qa-mem trace-context`: reads, never writes."""

    def context(self, *args, code=0):
        rc, out, err = cli("trace-context", str(self.proj), *args)
        self.assertEqual(rc, code, (out, err))
        return json.loads(out) if code == 0 else err

    def seed(self):
        """A memory DB holding the fixture's code map, a run's fact and bug, then closed."""
        con = core.connect()
        ingest.ingest(con, RUN)
        with con:
            for row in ROWS:
                page, kind, label, value, file, repo, *area = row
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) VALUES(?,?,?,?,?,?,?,?)",
                    (page, kind, label, value, file, repo, area[0] if area else "frontend", file.split(":")[0]),
                )
            con.execute("INSERT OR IGNORE INTO pages(route, name) VALUES ('/index.html', 'Incidents')")
        con.close()

    def test_a_first_trace_on_a_new_machine_writes_nothing(self):  # TEST-001
        before = files(self.t)
        data = self.context("--query", "speed zones")
        self.assertFalse(data["memory"]["db_exists"])
        self.assertEqual(data["memory"]["codemap_hits"], [])
        self.assertIn("speed", data["memory"]["terms"])
        self.assertEqual(data["project"], str(self.proj.resolve()))
        self.assertEqual([r["sources"] for r in data["repos"]], [["project"]])
        self.assertFalse(core.db_path().exists())
        self.assertFalse((self.proj / "qa-out").exists())
        self.assertEqual(files(self.t), before)

    def test_it_needs_a_project_and_something_to_trace(self):
        for args in ((), ("--repo", str(self.proj)), ("--query", "  "), ("--tickets", "")):
            with self.subTest(args=args):
                self.context(*args, code=2)
        self.assertEqual(cli("trace-context", "--query", "x")[0], 2)  # no project
        self.assertEqual(cli("trace-context", str(self.t / "nope"), "--query", "x")[0], 2)
        self.assertEqual(cli("trace-context", str(self.proj), "--query", "x", "--bogus")[0], 2)

    def test_a_component_name_finds_its_page_endpoints_and_tests_and_the_db_stays_as_it_was(self):  # TEST-002
        self.seed()
        (self.proj / "qa-rules.md").write_text(f"never save a zone over 130\nAuthorization: {BEARER}\n")
        before = files(self.t)
        data = self.context("--query", "SpeedZoneForm", "--repo", str(FIX))
        after = files(self.t)
        self.assertEqual(changed(before, after), [])  # the DB, its folder and the project: not a byte changed
        self.assertEqual(after[str(core.db_path())], before[str(core.db_path())])
        self.assertEqual(data["warnings"], [])
        mem = data["memory"]
        self.assertTrue(mem["db_exists"])
        self.assertEqual(mem["deployed_build"], "1.44.0")
        self.assertEqual(mem["terms"][:4], ["speedzoneform", "speed", "zone", "form"])
        hits = mem["codemap_hits"]
        self.assertEqual({h["area"] for h in hits}, {"frontend", "backend", "tests"})
        top = {h["file"] for h in hits[:2]}  # the file named after it first
        self.assertEqual(top, {"src/components/SpeedZoneForm.jsx:8", "src/components/SpeedZoneForm.jsx:9"})
        self.assertIn(("*", "POST /api/zones speedLimit"), [(h["page"], h["label"]) for h in hits])
        self.assertIn("pages/SpeedZonePage.ts:6", [h["file"] for h in hits])
        self.assertNotIn("GET /api/admin/stats", [h["label"] for h in hits])  # no word of the query
        self.assertEqual(mem["routes"][0]["route"], "/form.html")
        route = mem["routes"][0]
        self.assertIn("/form.html", route["card"])
        self.assertIn("Speed zone saves 131", route["card"])  # what runs found: runtime evidence
        self.assertEqual(set(route["blindspots"]), {"build", "pages", "systemic"})
        self.assertIn("speed", [r["label"] for r in route["code_rows"]])
        self.assertTrue(any("131" in b for b in mem["relevant_bugs"]), mem["relevant_bugs"])
        self.assertTrue(any("131" in f for f in mem["relevant_facts"]), mem["relevant_facts"])
        self.assertIn(str(FIX), [r["path"] for r in data["repos"]])
        self.assertIn("never save a zone over 130", data["rules"])
        self.assertNotIn("abc123abc123abc123", json.dumps(data))
        self.assertIn("[REDACTED]", data["rules"])

    def test_a_backend_endpoint_no_page_calls_is_found_by_its_path(self):  # TEST-002 (b)
        self.seed()
        mem = self.context("--query", "/api/admin/stats")["memory"]
        self.assertEqual(
            (mem["codemap_hits"][0]["page"], mem["codemap_hits"][0]["label"]), ("*", "GET /api/admin/stats")
        )
        self.assertEqual(mem["codemap_hits"][0]["file"], "routes/admin.js:2")

    def test_the_hits_and_the_words_are_capped(self):  # RISK-004: a big repo keeps the bundle small
        con = core.connect()
        with con:
            for i in range(trace.MAX_CODEMAP_HITS + 20):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        f"/zone{i}",
                        "rule",
                        f"zone field {i}",
                        "",
                        f"src/Zone{i}.jsx:1",
                        FE,
                        "frontend",
                        f"src/Zone{i}.jsx",
                    ),
                )
        con.close()
        mem = self.context("--query", "zone " + " ".join(f"word{i}" for i in range(30)))["memory"]
        self.assertEqual(len(mem["codemap_hits"]), trace.MAX_CODEMAP_HITS)
        self.assertEqual(len(mem["terms"]), trace.MAX_TERMS)
        self.assertLessEqual(len(mem["routes"]), trace.MAX_ROUTES)

    def test_a_ticket_is_read_from_jira_read_only_and_its_words_lead_the_lookup(self):  # TEST-003 (a)
        self.seed()
        self.config(jiraKeyPrefix="PROJ", jiraAcField="customfield_10010")
        link = {
            "type": {"name": "Blocks", "outward": "blocks", "inward": "is blocked by"},
            "outwardIssue": {
                "key": "PROJ-9",
                "self": "https://jira.example/rest/api/3/issue/PROJ-9",
                "fields": {"summary": "Zones API", "status": {"name": "Done", "iconUrl": "https://jira.example/i.svg"}},
            },
        }
        view = {
            "key": "PROJ-1234",
            "fields": {
                "summary": "Speed zone form",
                "description": doc("A zone's speed limit is saved from the form."),
                "customfield_10010": doc("AC-1: a limit over 130 is refused"),
                "issuelinks": [link],
                "labels": ["zones"],
            },
        }
        comments = {"comments": [{"author": {"displayName": "Dev"}, "created": "2026-12-01", "body": doc(BEARER)}]}
        fake = fake_acli(
            {
                "PROJ-1234": done(0, out=json.dumps(view)),
                "OPS-7": done(0, out=json.dumps({"key": "OPS-7", "fields": {}})),
            },
            {"PROJ-1234": done(0, out=json.dumps(comments))},
        )
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=fake),
        ):
            data = self.context("--tickets", "1234,OPS-7")
        self.assertEqual(data["keys"], ["PROJ-1234", "OPS-7"])
        self.assertIs(data["acli"], True)
        ticket = data["tickets"][0]["fields"]
        self.assertEqual(ticket["description"], "A zone's speed limit is saved from the form.")
        self.assertEqual(ticket["customfield_10010"], "AC-1: a limit over 130 is refused")
        self.assertEqual(
            ticket["issuelinks"], [{"type": "blocks", "key": "PROJ-9", "summary": "Zones API", "status": "Done"}]
        )
        self.assertEqual(data["tickets"][0]["comments"][0]["body"], "Bearer [REDACTED]")
        self.assertIn("speed", data["memory"]["terms"])  # the ticket's words, with no --query
        self.assertEqual(data["memory"]["routes"][0]["route"], "/form.html")

    def test_no_acli_or_a_signed_out_one_still_gives_the_rest(self):  # TEST-003 (b), (c)
        self.config(jiraKeyPrefix="PROJ")
        (self.proj / "qa-rules.md").write_text("read only\n")
        with mock.patch("shutil.which", return_value=None):
            data = self.context("--tickets", "1234", "--query", "speed zones")
        self.assertIs(data["acli"], False)
        self.assertEqual(data["tickets"], [])
        self.assertTrue(any("acli" in w for w in data["warnings"]), data["warnings"])
        self.assertEqual((data["rules"], len(data["repos"])), ("read only", 1))
        out = done(1, err="Error: 401 unauthorized: run acli jira auth login")
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", return_value=out),
        ):
            data = self.context("--tickets", "1234")
        self.assertIs(data["acli"], False)
        self.assertIn("401", data["acli_error"])
        self.assertTrue(any("signed in" in w for w in data["warnings"]), data["warnings"])
        self.assertEqual(len(data["repos"]), 1)
        self.assertIn("memory", data)

    def test_a_bad_ticket_key_is_refused(self):  # TEST-003 (d)
        self.config(jiraKeyPrefix="PROJ")
        self.assertIn("not a ticket number or key", self.context("--tickets", "bad!", code=2))

    def test_the_source_folders_come_once_each_with_their_git_state(self):  # TEST-004
        web = git_repo(self.t / "web", {"src/a.js": "x"})
        (web / "src/a.js").write_text("changed")
        plain = self.t / "plain"
        plain.mkdir()
        (self.t / "web-link").symlink_to(web)
        gone = self.t / "gone"
        self.config(sourcePaths=[str(self.t / "web-link"), str(gone)])
        os.utime(web / "src/a.js", ns=(1, 1))  # its index entry is stale now: a plain `git status` would rewrite it
        before = files(web)
        data = self.context("--query", "zones", "--repo", str(web), "--repo", str(plain), "--repo", str(web) + "/")
        self.assertEqual(changed(before, files(web)), [])  # the traced repo, .git/index too: untouched
        repos = {r["path"]: r for r in data["repos"]}
        self.assertEqual(list(repos), [str(web), str(plain), str(gone), str(self.proj.resolve())])
        self.assertEqual(repos[str(web)]["sources"], ["arg", "config"])
        head = subprocess.run(["git", "-C", str(web), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
        self.assertEqual(repos[str(web)]["head"], head.stdout.strip())
        self.assertTrue(repos[str(web)]["branch"])
        self.assertEqual(
            (repos[str(web)]["git_root"], repos[str(web)]["dirty"], repos[str(web)]["exists"]), (str(web), True, True)
        )
        self.assertEqual(
            {k: repos[str(plain)][k] for k in ("git_root", "branch", "head", "dirty")},
            dict.fromkeys(("git_root", "branch", "head", "dirty")),
        )
        self.assertFalse(repos[str(gone)]["exists"])
        self.assertTrue(any(str(gone) in w for w in data["warnings"]), data["warnings"])
        git(web, "add", "-A")
        git(web, "commit", "-qm", "two")
        self.assertIs(
            {r["path"]: r for r in self.context("--query", "zones", "--repo", str(web))["repos"]}[str(web)]["dirty"],
            False,
        )
        self.assertIn("not a folder", self.context("--query", "zones", "--repo", str(self.t / "typo"), code=2))

    def test_a_subfolders_dirty_is_its_own_not_its_whole_repos(self):
        """Found by the live trace of tests/fixture-src: a --repo inside a bigger repo read `dirty` from changes
        elsewhere in that repo."""
        repo = self.t / "mono"
        (repo / "web/src").mkdir(parents=True)
        (repo / "api").mkdir()
        (repo / "web/src/a.js").write_text("a\n")
        (repo / "api/b.py").write_text("b\n")
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
        (repo / "api/b.py").write_text("changed\n")

        def dirty():
            data = self.context("--query", "zones", "--repo", str(repo / "web"))
            return {r["path"]: r for r in data["repos"]}[str(repo / "web")]["dirty"]

        self.assertIs(dirty(), False)  # the change is in api/, not in the traced web/
        (repo / "web/src/a.js").write_text("changed\n")
        self.assertIs(dirty(), True)

    def test_the_code_maps_source_folders_are_listed_and_a_gone_one_said(self):
        self.seed()
        con = core.connect()
        with con:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) VALUES('/x','route','X','','a.js:1',?,"
                "'frontend','a.js')",
                (str(self.t / "moved"),),
            )
        con.close()
        data = self.context("--query", "zones")
        repos = {r["path"]: r for r in data["repos"]}
        self.assertEqual(repos[FE]["sources"], ["codemap"])
        self.assertEqual(repos[FE]["codemap_rows"], 4)
        self.assertFalse(repos[str(self.t / "moved")]["exists"])
        self.assertTrue(any("codemap-forget" in w for w in data["warnings"]), data["warnings"])

    def test_an_unreadable_memory_db_is_a_warning_not_a_failure(self):  # TEST-006
        core.db_path().write_bytes(b"this is not a SQLite database, just bytes " * 20)
        (self.proj / "qa-rules.md").write_text("read only\n")
        before = files(self.t)
        data = self.context("--query", "speed zones")
        self.assertEqual(changed(before, files(self.t)), [])
        self.assertTrue(any("memory DB" in w for w in data["warnings"]), data["warnings"])
        self.assertEqual(data["memory"]["codemap_hits"], [])
        self.assertEqual(data["memory"]["prior_traces"], [])
        self.assertEqual((data["rules"], len(data["repos"])), ("read only", 1))

    def test_prior_traces_surface_read_only_and_pre_upgrade_db_still_works(self):
        from qa_sdet import trace_memory

        repo = git_repo(self.t / "tr_repo", {"src/SpeedZoneForm.jsx": "export const x = 1;\n"})
        con = core.connect()
        try:
            trace_memory.save_trace(
                con,
                {
                    "title": "Speed zone form",
                    "summary": "Validates speed limit on /form.html",
                    "routes": ["/form.html"],
                    "files": [{"repo": str(repo), "src": "src/SpeedZoneForm.jsx"}],
                    "hints": [{"page": "/form.html", "kind": "navigation", "text": "Traffic -> Speed Zones"}],
                },
            )
        finally:
            con.close()
        before = files(self.t)
        data = self.context("--query", "speed zone /form.html", "--repo", str(repo))
        self.assertEqual(changed(before, files(self.t)), [])
        self.assertEqual(len(data["memory"]["prior_traces"]), 1)
        self.assertEqual(data["memory"]["prior_traces"][0]["freshness"], "fresh")

        # Pre-upgrade DB (without trace_knowledge/trace_hints/trace_fts): still succeeds read-only
        con = core.connect()
        con.executescript(
            "DROP TRIGGER IF EXISTS trace_ai; DROP TRIGGER IF EXISTS trace_ad; DROP TRIGGER IF EXISTS trace_au; "
            "DROP TABLE IF EXISTS trace_fts; DROP TABLE IF EXISTS trace_hints; DROP TABLE IF EXISTS trace_knowledge;"
        )
        con.close()
        before2 = files(self.t)
        data2 = self.context("--query", "speed zone /form.html", "--repo", str(repo))
        self.assertEqual(changed(before2, files(self.t)), [])
        self.assertEqual(data2["warnings"], [])
        self.assertEqual(data2["memory"]["prior_traces"], [])

    def test_terms_split_names_and_paths_into_words(self):
        self.assertEqual(
            trace.extract_terms("SpeedZoneForm on /api/admin/stats, and the max_limits"),
            ["speedzoneform", "speed", "zone", "form", "admin", "stats", "max", "limits"],
        )
        self.assertEqual(trace.extract_terms("rows rows zone rows")[:2], ["rows", "zone"])  # the most said first
        self.assertEqual(trace.named_routes("open /form.html, then #/zones. Or https://x"), ["/form.html", "/#/zones"])
        t = "On qa.example.com since v1.2.3, node 18.x, e.g. a log at /tmp/run/x.log or /home/you/a.txt; see src/App.tsx"
        self.assertEqual(trace.named_files(t), ["src/App.tsx"])  # no domain, version, abbreviation or local path
        self.assertEqual(trace.named_routes(t + " on /zones"), ["/zones"])

    def test_source_bundle_seeds_sharing_pages_from_named_and_extra_routes(self):
        con = core.connect()
        try:
            with con:
                for page, kind, label, value in (
                    ("/alpha", "api", "GET /api/shared", "fetch"),
                    ("/beta", "api", "GET /api/shared", "fetch"),
                    ("/gamma", "api", "GET /api/gamma", "fetch"),
                    ("/delta", "api", "GET /api/gamma", "fetch"),
                    ("/eps", "api", "GET /api/eps", "fetch"),
                    ("/zeta", "api", "GET /api/eps", "fetch"),
                    ("/hit1", "rule", "widget", "first"),
                    ("/hit2", "rule", "widget", "second"),
                    ("/solo", "route", "Solo", "SoloPage"),
                ):
                    con.execute(
                        "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) VALUES(?,?,?,?,?,?,?,?)",
                        (page, kind, label, value, "src/A.jsx:1", FE, "frontend", "src/A.jsx"),
                    )
            bundle = trace.source_bundle(
                con,
                self.proj,
                {},
                "Change widget on /alpha",
                extra_routes=["*", "/gamma/", "/alpha", "/solo"],
            )
            self.assertEqual(
                list(bundle["sharing_pages"]),
                ["/alpha", "/gamma", "/solo", "/hit1"],  # priority: named -> extra -> hits, deduped, capped at 4
            )
            self.assertEqual(bundle["sharing_pages"]["/alpha"], ["/beta"])
            self.assertEqual(bundle["sharing_pages"]["/gamma"], ["/delta"])
            self.assertEqual(bundle["sharing_pages"]["/solo"], [])  # empty-list shape preserved
            self.assertNotIn("*", bundle["sharing_pages"])
            empty = trace.source_bundle(None, self.proj, {}, "on /alpha", extra_routes=["/gamma"])
            self.assertEqual(empty["sharing_pages"], {})
        finally:
            con.close()

    def test_source_bundle_names_the_shared_endpoints_too_many_pages_call(self):
        """Roadmap 1.2.5: an endpoint more than APP_WIDE_CALLERS other pages call links no sharing page (cards stay
        short), but prep says it left one out, with its caller count, so a plan knows the change may reach far."""
        con = core.connect()
        try:
            with con:
                for i in range(8):
                    con.execute(
                        "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) VALUES(?,?,?,?,?,?,?,?)",
                        (f"/p{i}", "api", "GET /api/lookups", "fetch", "src/A.jsx:1", FE, "frontend", "src/A.jsx"),
                    )
            bundle = trace.source_bundle(con, self.proj, {}, "Change lookups on /p0")
            self.assertEqual(bundle["sharing_pages"]["/p0"], [])
            self.assertEqual(bundle["shared_endpoints_omitted"]["/p0"], ["GET api/lookups (7 other pages)"])
            self.assertNotIn("shared_endpoints_omitted", trace.source_bundle(con, self.proj, {}, "on /nowhere"))
        finally:
            con.close()

    def test_discover_repos_runs_multi_repo_info_concurrently_preserving_order(self):
        import threading

        r1 = git_repo(self.t / "r1", {"a.js": "1"})
        r2 = git_repo(self.t / "r2", {"b.js": "2"})
        r3 = git_repo(self.t / "r3", {"c.js": "3"})
        gone = self.t / "gone-repo"
        real_info = trace.repo_info
        barrier = threading.Barrier(5, timeout=3)

        def synced_info(path, sources, rows=0):
            barrier.wait()
            return real_info(path, sources, rows)

        with mock.patch.object(trace, "repo_info", side_effect=synced_info):
            repos, warnings = trace.discover_repos(
                self.proj,
                {"sourcePaths": [str(r2), str(gone)]},
                [(str(r3), 7, True)],
                extra=[str(r1)],
            )
        self.assertEqual(
            [r["path"] for r in repos],
            [str(r1), str(r2), str(gone), str(r3), str(self.proj.resolve())],
        )
        self.assertEqual(repos[3]["codemap_rows"], 7)
        self.assertTrue(all(repos[i]["head"] for i in (0, 1, 3)))
        self.assertEqual(len(warnings), 1)
        self.assertIn(str(gone), warnings[0])

    def test_trace_context_overlaps_jira_and_repo_discovery_preserving_warning_order(self):
        import threading

        from qa_sdet import codemap

        self.seed()
        self.config(jiraKeyPrefix="PROJ", sourcePaths=[str(self.t / "missing-cfg")])
        web = git_repo(self.t / "web", {"src/a.js": "x"})
        (self.proj / "qa-rules.md").write_text(f"never edit prod\nAuthorization: {BEARER}\n")
        view = {"key": "PROJ-1234", "fields": {"summary": "Speed zone form", "description": doc("Check /form.html")}}
        base_acli = fake_acli({"PROJ-1234": done(0, out=json.dumps(view)), "PROJ-9999": done(1, err="not found")})
        barrier = threading.Barrier(2, timeout=3)
        codemap_threads = []
        real_codemap_repos = codemap.codemap_repos
        real_discover = trace.discover_repos

        def wrapped_codemap_repos(con):
            codemap_threads.append(threading.current_thread())
            return real_codemap_repos(con)

        def wrapped_discover(*args, **kwargs):
            barrier.wait()
            return real_discover(*args, **kwargs)

        def synced_acli(argv, **kw):
            if argv[0] == "/usr/bin/acli" and argv[1:5] == ["jira", "workitem", "view", "PROJ-1234"]:
                barrier.wait()
            return base_acli(argv, **kw)

        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=synced_acli),
            mock.patch.object(codemap, "codemap_repos", side_effect=wrapped_codemap_repos),
            mock.patch.object(trace, "discover_repos", side_effect=wrapped_discover),
        ):
            data = self.context("--tickets", "1234,9999", "--repo", str(web))
        self.assertEqual(codemap_threads, [threading.main_thread()])
        self.assertEqual(data["keys"], ["PROJ-1234", "PROJ-9999"])
        self.assertIn(str(web), [r["path"] for r in data["repos"]])
        self.assertNotIn("abc123abc123abc123", json.dumps(data))
        self.assertIn("[REDACTED]", data["rules"])
        # Ticket error warning precedes repo warning
        self.assertTrue(data["warnings"][0].startswith("PROJ-9999:"), data["warnings"])
        self.assertTrue(any("missing-cfg" in w for w in data["warnings"][1:]), data["warnings"])

        # Corrupt DB: warning order stays [ticket warning, memory DB warning, repo warning]
        core.db_path().write_bytes(b"not sqlite bytes" * 20)
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=base_acli),
        ):
            corrupt = self.context("--tickets", "9999", "--repo", str(web))
        self.assertEqual(len(corrupt["warnings"]), 3, corrupt["warnings"])
        self.assertTrue(corrupt["warnings"][0].startswith("PROJ-9999:"))
        self.assertIn("memory DB not readable", corrupt["warnings"][1])
        self.assertIn("missing-cfg", corrupt["warnings"][2])


class TraceOut(Base):
    """`qa-mem trace-out`: a fresh path in qa-out/traces/ for --save, made only there and never one that exists."""

    def out(self, *args, code=0, proj=None):
        rc, out, err = cli("trace-out", str(proj or self.proj), *args)
        self.assertEqual(rc, code, (out, err))
        return Path(out.strip()) if code == 0 else err

    def test_a_saved_trace_gets_a_dated_name_in_a_private_git_excluded_folder(self):  # TEST-005
        git(self.proj, "init", "-q")
        self.config(jiraKeyPrefix="PROJ")
        day = datetime.now().strftime("%Y-%m-%d")  # noqa: DTZ005 - the user's local date, as trace-out names it
        traces = (self.proj / "qa-out/traces").resolve()
        self.assertEqual(
            self.out("--keys", "1234", "--title", "Speed Limit Form"), traces / f"{day}-PROJ-1234-speed-limit-form.md"
        )
        self.assertEqual(self.out("--keys", "1234"), traces / f"{day}-PROJ-1234.md")
        self.assertEqual(self.out("--keys", "1234,1250"), traces / f"{day}-PROJ-1234+PROJ-1250.md")
        self.assertEqual(
            self.out("--keys", "1234,1250", "--title", "Zones"), traces / f"{day}-PROJ-1234+PROJ-1250-zones.md"
        )
        first = self.out("--label", "Speed Zone Validation")
        self.assertEqual(first, traces / f"{day}-speed-zone-validation.md")
        self.assertFalse(first.exists())  # the path only: the skill writes the report there
        self.assertEqual(stat.S_IMODE(os.stat(traces).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(traces.parent).st_mode), 0o700)
        self.assertIn("qa-out/", (self.proj / ".git/info/exclude").read_text().splitlines())
        first.write_text("# trace")
        self.assertEqual(self.out("--label", "Speed Zone Validation"), traces / f"{day}-speed-zone-validation-2.md")
        (traces / f"{day}-speed-zone-validation-2.md").symlink_to(self.t / "nowhere")  # a dangling link: taken too
        self.assertEqual(self.out("--label", "Speed Zone Validation"), traces / f"{day}-speed-zone-validation-3.md")
        self.assertEqual(self.out("--label", "!!!"), traces / f"{day}-trace.md")
        self.assertEqual(
            subprocess.run(
                ["git", "-C", str(self.proj), "status", "--porcelain"], capture_output=True, text=True
            ).stdout,
            "",
        )

    def test_an_existing_qa_out_is_git_excluded_too(self):
        git(self.proj, "init", "-q")
        (self.proj / "qa-out").mkdir(mode=0o700)
        self.out("--label", "zones")
        self.assertIn("qa-out/", (self.proj / ".git/info/exclude").read_text().splitlines())

    def test_a_link_or_a_file_in_the_traces_place_is_refused(self):
        elsewhere = self.t / "elsewhere"
        elsewhere.mkdir()
        (self.proj / "qa-out").mkdir(mode=0o700)
        (self.proj / "qa-out/traces").symlink_to(elsewhere)
        self.assertIn("not a folder", self.out("--label", "zones", code=2))
        self.assertEqual(list(elsewhere.iterdir()), [])
        other = self.t / "other"
        (other / "qa-out").mkdir(parents=True, mode=0o700)
        (other / "qa-out/traces").write_text("x")
        self.assertIn("not a folder", self.out("--label", "zones", code=2, proj=other))
        linked = self.t / "linked"
        linked.mkdir()
        (linked / "qa-out").symlink_to(elsewhere)
        self.out("--label", "zones", code=2, proj=linked)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_keys_or_a_label_but_not_both(self):
        self.config(jiraKeyPrefix="PROJ")
        for args in (
            ("--keys", "1234", "--label", "x"),
            ("--title", "x", "--label", "y"),
            ("--title", "x"),
            (),
            ("--keys", ""),
            ("--label", ""),
            ("--keys", "bad!"),
        ):
            with self.subTest(args=args):
                self.out(*args, code=2)
        self.assertFalse((self.proj / "qa-out").exists())  # a refused call makes nothing
        self.assertEqual(cli("trace-out", str(self.t / "nope"), "--label", "x")[0], 2)
