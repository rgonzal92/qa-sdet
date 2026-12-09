"""Stored bugs (qa_sdet.ingest, memory): what a run's bugs become, `bug-status`, `bug-sync` and `bug-match`."""

import contextlib
import io
import json
import os
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import MemBase, core, done, fake_acli, run
from support import cli as qa_mem

from qa_sdet import bug_memory, cards, cli, ingest, jira, memory, run_folder, scrub


def resolution_view(name):
    """acli's answer to `workitem view <key> --fields resolution --json` for an item resolved as `name`."""
    return done(0, out=json.dumps({"key": "PROJ-1", "fields": {"resolution": {"name": name}}}))


def acli_down():
    """A failed acli call: signed out."""
    return done(1, err="401 Unauthorized")


class Bugs(MemBase):
    """How a bug in a run becomes one record: dedup, hash, sightings, status."""

    def test_bug_dedup_increments_seen_count(self):
        bug = {
            "route": "/form",
            "title": "Speed accepts 999",
            "symptom": "speed accepts 999",
            "severity": "HIGH",
            "classification": "CONFIRMED",
        }
        ingest.ingest(self.con, run(bugs=[bug]))
        ingest.ingest(self.con, run(bugs=[{**bug, "symptom": "Speed  accepts 999!"}]))
        rows = self.con.execute("SELECT seen_count FROM bugs").fetchall()
        self.assertEqual([r[0] for r in rows], [2])

    def test_reingesting_same_run_does_not_inflate_seen_count(self):
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        r = run(bugs=[bug])
        ingest.ingest(self.con, r)
        ingest.ingest(self.con, r)
        self.assertEqual(self.con.execute("SELECT seen_count FROM bugs").fetchone()[0], 1)

    def test_rewritten_run_replaces_its_bugs_and_counts_runs_once(self):
        """A run.json rewritten mid-run (or ingested by a sibling explorer's hook first) replaces its earlier version."""
        bugs = lambda: [tuple(r) for r in self.con.execute("SELECT title, seen_count FROM bugs ORDER BY title")]
        x, y = {"route": "/f", "title": "X", "symptom": "x"}, {"route": "/f", "title": "Y", "symptom": "y"}
        a = lambda *b: {"run_id": "explore-f-1", "build": "1", "bugs": list(b)}
        ingest.ingest(self.con, a({**x, "symptom": "first guess"}))
        ingest.ingest(self.con, a(x))  # symptom corrected: the first guess was never a separate bug
        self.assertEqual(bugs(), [("X", 1)])
        ingest.ingest(self.con, {"run_id": "explore-g-1", "build": "1", "bugs": [x]})
        ingest.ingest(self.con, a(x, y))  # run A rewritten after run B saw X: still two runs
        self.assertEqual(bugs(), [("X", 2), ("Y", 1)])
        ingest.ingest(self.con, a())  # A drops both: Y was only A's, X stays B's sighting
        self.assertEqual(bugs(), [("X", 1)])
        ingest.ingest(self.con, a(x))  # and back again
        self.assertEqual(bugs(), [("X", 2)])
        self.con.execute("UPDATE bugs SET status='FILED'")
        ingest.ingest(self.con, {"run_id": "explore-h-1", "build": "1", "bugs": [y]})
        ingest.ingest(self.con, {"run_id": "explore-h-1", "build": "1", "bugs": []})
        self.assertEqual(bugs(), [("X", 2)])
        # two files that reuse one run id are separate files, not rewrites of each other
        ingest.ingest(self.con, {"run_id": "same", "build": "1", "bugs": [y]}, src="qa-out/r/.data/run-a.json")
        ingest.ingest(self.con, {"run_id": "same", "build": "1", "bugs": [x]}, src="qa-out/r/.data/run-b.json")
        self.assertEqual(bugs(), [("X", 3), ("Y", 1)])

    def test_a_re_run_under_a_new_run_id_keeps_the_bug_the_earlier_attempt_found(self):
        """dispatch gives each attempt its own run_id: a re-run's file that doesn't list the bug is another run's file,
        not a rewrite of the earlier one (reusing the id deleted a bug on a real machine)."""
        src = run_folder.run_file(self.proj / "qa-out/2026-11-25-PROJ-1", "form")
        x = {"route": "/form", "title": "Saves 131", "symptom": "saves 131"}
        ingest.ingest(self.con, {"run_id": "ticket-form-20261125-1000", "build": "1", "bugs": [x]}, src=src)
        ingest.ingest(self.con, {"run_id": "ticket-form-20261125-1100", "build": "1", "bugs": []}, src=src)
        self.con.commit()
        code, out, _ = qa_mem("bugs")
        self.assertEqual(code, 0)
        self.assertIn("Saves 131", out)

    def test_bugs_all_lists_every_status(self):
        """`qa-mem bugs ALL` lists bugs across OPEN, FILED, FIXED, etc., while an unknown status still exits 2."""
        self.assertEqual(qa_mem("bugs", "ALL"), (0, "no bugs\n", ""))
        a = {"route": "/form", "title": "Open bug", "symptom": "open bug"}
        b = {"route": "/list", "title": "Filed bug", "symptom": "filed bug"}
        ingest.ingest(self.con, {"run_id": "r1", "build": "1", "bugs": [a, b]})
        h_b = self.con.execute("SELECT hash FROM bugs WHERE title='Filed bug'").fetchone()[0]
        bug_memory.set_status(self.con, h_b, "FILED", "PROJ-9")
        self.con.commit()
        code, out, _ = qa_mem("bugs", "all")
        self.assertEqual(code, 0)
        self.assertIn("OPEN", out)
        self.assertIn("Open bug", out)
        self.assertIn("FILED PROJ-9", out)
        self.assertIn("Filed bug", out)
        self.assertEqual(qa_mem("bugs", "BOGUS")[0], 2)

    def test_a_bug_dropped_because_no_run_lists_it_leaves_a_notice(self):
        """Memory deletes it on its own (a checkpoint listed it, the final run file didn't): the plugin log says so."""
        src = run_folder.run_file(self.proj / "qa-out/2026-11-25-PROJ-1", "form")
        src.parent.mkdir(parents=True)
        log = core.ensure_qa_out(self.proj) / "plugin-log.jsonl"
        notices = lambda: [r for r in map(json.loads, log.read_text().splitlines()) if r["type"] == "notice"]
        x, y = {"route": "/form/7", "title": "X", "symptom": "x"}, {"route": "/form", "title": "Y", "symptom": "y"}
        a = lambda *b: {"run_id": "explore-f-1", "build": "1", "bugs": list(b)}
        ingest.ingest(self.con, a(x, y), src=src)
        ingest.ingest(self.con, {"run_id": "explore-g-1", "build": "1", "bugs": [y]}, src="other")
        ingest.ingest(self.con, a(x, y), src=src)
        self.assertFalse(log.exists())
        ingest.ingest(self.con, a(), src=src)  # X was only this run's: dropped; Y another run still lists
        (n,) = notices()
        self.assertEqual(
            (n["kind"], n["hash"], n["route"], n["run"]),
            ("bug_dropped", core.bug_hash("/form/:id", "x"), "/form/:id", "explore-f-1"),
        )
        ingest.ingest(self.con, {"run_id": "r2", "build": "1", "bugs": [x]}, src="nowhere/run-x.json")
        ingest.ingest(self.con, {"run_id": "r2", "build": "1", "bugs": []}, src="nowhere/run-x.json")
        self.assertEqual(len(notices()), 1)  # no run folder to tell: dropped all the same
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 1)

    def test_late_run_keeps_newer_coverage_and_bug_dates(self):
        cov = lambda r: [{"target": "speed", "heuristic": "boundary", "result": r}]
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        ingest.ingest(self.con, run(coverage=cov("fail"), bugs=[bug]), ts="2026-02-01T00:00:00Z")
        ingest.ingest(
            self.con, run(coverage=cov("pass"), bugs=[bug]), ts="2026-01-01T00:00:00Z"
        )  # an older file, ingested late
        self.assertEqual(
            self.con.execute("SELECT result, ts FROM coverage").fetchall()[0][:], ("fail", "2026-02-01T00:00:00Z")
        )
        self.assertEqual(
            tuple(self.con.execute("SELECT first_seen, last_seen, seen_count FROM bugs").fetchone()),
            ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z", 2),
        )
        ingest.ingest(self.con, run(coverage=cov("pass")), ts="2026-03-01T00:00:00Z")
        self.assertEqual(self.con.execute("SELECT result FROM coverage").fetchone()[0], "pass")

    def test_a_late_run_keeps_the_newer_runs_severity_classification_and_endpoint(self):
        """A late run file still counts as a sighting and fills in what the newer run left out, never over what it
        named (found in audit: it turned the card's [HIGH] into [LOW], which the next explorer copies into its run)."""
        bug = lambda **kw: {"route": "/form", "title": "t", "symptom": "s", **kw}
        row = lambda: tuple(
            self.con.execute("SELECT severity, classification, endpoint, seen_count FROM bugs").fetchone()
        )
        ingest.ingest(self.con, run(bugs=[bug(severity="HIGH", endpoint="POST /api/save")]), ts="2026-02-01T00:00:00Z")
        late = bug(severity="LOW", classification="SUSPECTED", endpoint="GET /api/list")
        ingest.ingest(self.con, run(bugs=[late]), ts="2026-01-01T00:00:00Z")  # an older file, ingested late
        self.assertEqual(row(), ("HIGH", "SUSPECTED", "POST api/save", 2))
        self.assertIn("[HIGH] t", cards.card(self.con, "/form"))
        ingest.ingest(
            self.con, run(bugs=[bug(severity="MEDIUM", classification="CONFIRMED")]), ts="2026-03-01T00:00:00Z"
        )
        self.assertEqual(row(), ("MEDIUM", "CONFIRMED", "POST api/save", 3))

    def test_a_late_run_keeps_the_newer_runs_pattern_heuristic_ticket_and_draft(self):
        """The tags a sighting gives its bug follow its severity: a late run (an older file) fills a gap, never replaces
        what the newer run named (RECURRING APP PATTERNS and `qa-mem bugs` read them)."""
        bug = lambda **kw: {"route": "/form", "title": "t", "symptom": "s", **kw}
        row = lambda: tuple(self.con.execute("SELECT pattern, heuristic, ticket, draft_path FROM bugs").fetchone())
        new = bug(pattern="double-submit", heuristic="boundary", ticket="PROJ-2", draft_path="/new/BUG-1.md")
        ingest.ingest(self.con, run(bugs=[new]), ts="2026-02-01T00:00:00Z")
        old = bug(pattern="timezone-offset", heuristic="empty-null", ticket="PROJ-1", draft_path="/old/BUG-7.md")
        ingest.ingest(self.con, run(bugs=[old]), ts="2026-01-01T00:00:00Z")  # an older file, ingested late
        self.assertEqual(row(), ("double-submit", "boundary", "PROJ-2", "/new/BUG-1.md"))
        ingest.ingest(self.con, run(bugs=[bug(pattern="n-plus-one")]), ts="2026-03-01T00:00:00Z")
        self.assertEqual(row(), ("n-plus-one", "boundary", "PROJ-2", "/new/BUG-1.md"))

    def test_a_sighting_older_than_the_last_one_predates_the_fix(self):
        # a sighting older than the last one (ingested late) predates the fix
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        ingest.ingest(self.con, run(bugs=[bug]), ts="2026-11-10T00:00:00Z")
        h = self.con.execute("SELECT hash FROM bugs").fetchone()[0]
        self.con.execute("UPDATE bugs SET status='FIXED'")
        newest = self.con.execute("SELECT last_run FROM bugs").fetchone()[0]
        ingest.ingest(self.con, run(bugs=[bug]), ts="2026-11-05T00:00:00Z")
        self.assertEqual(tuple(self.con.execute("SELECT status, last_run FROM bugs").fetchone()), ("FIXED", newest))
        ingest.ingest(self.con, run(bugs=[bug]), ts="2026-11-20T00:00:00Z")
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h,)).fetchone()[0], "REGRESSED")

    def test_a_run_from_before_the_fix_ingested_late_does_not_regress(self):
        """A run that finished after the last sighting but before the fix, ingested after the fix, predates it."""
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        ingest.ingest(self.con, run(bugs=[bug]), ts="2026-11-10T00:00:00Z")
        h = core.bug_hash("/form", "s")
        with mock.patch.object(core, "now", return_value="2026-11-15T00:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [h, "FIXED"])
        status = lambda: self.con.execute("SELECT status FROM bugs WHERE hash=?", (h,)).fetchone()[0]
        ingest.ingest(self.con, run(bugs=[bug]), ts="2026-11-12T00:00:00Z")
        self.assertEqual(status(), "FIXED")
        ingest.ingest(self.con, run(bugs=[bug]), ts="2026-11-16T00:00:00Z")
        self.assertEqual(status(), "REGRESSED")

    def test_reopening_a_bug_no_run_lists_removes_it(self):
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        r = run(bugs=[bug])
        ingest.ingest(self.con, r, src="a")
        h = self.con.execute("SELECT hash FROM bugs").fetchone()[0]
        cli.run_cmd(self.con, "bug-status", [h, "FILED"])
        ingest.ingest(self.con, {**r, "bugs": []}, src="a")  # the run file was rewritten without it; triaged, so kept
        self.assertEqual(self.con.execute("SELECT status, seen_count FROM bugs").fetchone()[:], ("FILED", 0))
        cli.run_cmd(self.con, "bug-status", [h, "OPEN"])
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 0)

    def test_fixed_bug_seen_again_regresses_and_symptom_shown(self):
        bug = {"route": "/form", "title": "t", "symptom": "speed 999 saved"}
        ingest.ingest(self.con, run(bugs=[bug]))
        h = core.bug_hash("/form", "speed 999 saved")
        self.assertEqual(cli.main(["bug-status", h[:6], "fixed"]), 0)
        self.assertIn(
            f"PREVIOUSLY FIXED (seen again = regression: put its hash in run.json):\n- {h} FIXED",
            cards.card(self.con, "/form"),
        )
        ingest.ingest(self.con, run("1.1", bugs=[{"route": "/form", "title": "other words", "hash": h}]))
        c = cards.card(self.con, "/form")
        self.assertIn(f"{h} REGRESSED", c)
        self.assertIn("symptom: speed 999 saved", c)

    def test_empty_or_numeric_draft_path(self):
        bug = {"route": "/form", "title": "t", "symptom": "s", "draft_path": "/abs/bugs/BUG-1.md"}
        ingest.ingest(self.con, run(bugs=[bug]))
        ingest.ingest(
            self.con, run(bugs=[{**bug, "draft_path": ""}]), run_dir=Path(self.tmp.name)
        )  # a re-sighting without one
        self.assertEqual(self.con.execute("SELECT draft_path FROM bugs").fetchone()[0], "/abs/bugs/BUG-1.md")
        ingest.ingest(self.con, run(bugs=[{**bug, "symptom": "other", "draft_path": 7}]), run_dir=Path(self.tmp.name))
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 2)

    def test_a_hash_prefix_finds_the_bug(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]))
        h = core.bug_hash("/form", "s")
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "x", "hash": h[:8]}]))
        self.assertEqual(self.con.execute("SELECT count(*), max(seen_count) FROM bugs").fetchone()[:], (1, 2))

    def test_hash_field_variants(self):
        # a draft's id, or no hash and no Jira key (upper case, two characters or more before its dash): a new bug
        for i, junk in enumerate(["n/a", "none", "new", "TBD", "", "proj-9", "A-1", "BUG-2"]):
            ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": f"t{i}", "symptom": f"s{i}", "hash": junk}]))
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 8)
        h = core.bug_hash("/form", "s0")
        self.con.execute("UPDATE bugs SET status='FIXED' WHERE hash=?", (h,))
        self.con.commit()
        for variant in [f"{h} ", f"#{h}", f"{h} (known)"]:
            ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "x", "hash": variant}]))
        self.assertEqual(
            self.con.execute("SELECT status, seen_count FROM bugs WHERE hash=?", (h,)).fetchone()[:], ("REGRESSED", 4)
        )
        for key in ("PROJ-9", "CAFE-12"):  # a bug Jira tracks, never the prefix 'cafe'
            ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "jira dup", "symptom": key, "hash": key}]))
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 8)

    def test_invalid_bugs_listed_as_not_bugs(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "plural wording"}]))
        h = core.bug_hash("/form", "plural wording")
        self.con.close()
        cli.main(["bug-status", h, "INVALID"])
        self.con = core.connect()
        self.assertIn(
            f"NOT BUGS (the user marked these INVALID: don't report them):\n- {h} INVALID",
            cards.card(self.con, "/form"),
        )

    def test_filed_bugs_stay_visible(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t"}]))
        h = self.con.execute("SELECT hash FROM bugs").fetchone()[0]
        cli.main(["bug-status", h, "FILED"])
        self.assertIn("FILED", cards.card(self.con, "/form"))


class BugLines(MemBase):
    def test_bugs_lines_name_the_status(self):
        """prep joins OPEN, FILED and REGRESSED lists into one: each line must say which it is."""
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]))
        self.con.execute("UPDATE bugs SET status='REGRESSED'")
        self.assertIn(" REGRESSED ", bug_memory.listing(self.con, "REGRESSED"))

    def test_a_bug_without_severity_or_classification_prints_no_none(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "Bare bug"}]))
        self.assertNotIn("None", bug_memory.listing(self.con))
        self.assertNotIn("None", cards.card(self.con, "/form"))


class BugStatus(MemBase):
    """`qa-mem bug-status` and `qa-mem hash`."""

    def test_bug_status_requires_prefix_and_valid_status(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t"}]))
        self.assertEqual(cli.main(["bug-status", "", "FIXED"]), 2)
        self.assertEqual(cli.main(["bug-status", "abcd", "WHATEVER"]), 2)
        self.assertEqual(self.con.execute("SELECT status FROM bugs").fetchone()[0], "OPEN")

    def test_bug_status_refuses_ambiguous_prefix(self):
        with self.con:
            for h in ("abcd11111111", "abcd22222222"):
                self.con.execute("INSERT INTO bugs(hash,page,title) VALUES(?,?,?)", (h, "/form", "t"))
        self.assertEqual(cli.main(["bug-status", "abcd", "FIXED"]), 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs WHERE status='FIXED'").fetchone()[0], 0)
        self.assertEqual(cli.main(["bug-status", "abcd1", "FIXED"]), 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs WHERE status='FIXED'").fetchone()[0], 1)

    def test_bug_status_wildcards_and_stale_extra_args(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "a"}, {"route": "/form", "title": "b"}]))
        self.assertEqual(cli.main(["bug-status", "____", "INVALID"]), 2)
        self.assertEqual(cli.main(["stale", "2.0", "x"]), 0)

    def test_hash_cli_matches_ingest_normalisation(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["hash", "http://localhost:8765/form/", "speed", "999"])
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "speed 999"}]))
        self.assertEqual(buf.getvalue().strip(), self.con.execute("SELECT hash FROM bugs").fetchone()[0])

    def test_hash_cli_redacts_like_ingest(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["hash", "/form", "500 with cookie: sid=abc123"])
        ingest.ingest(
            self.con,
            scrub.redact_json(run(bugs=[{"route": "/form", "title": "t", "symptom": "500 with cookie: sid=abc123"}])),
        )
        self.assertEqual(buf.getvalue().strip(), self.con.execute("SELECT hash FROM bugs").fetchone()[0])

    def test_bug_status_with_jira_key_and_v04_schema_upgrade(self):
        # Existing v0.4 DB (has last_run + symptom, lacks jira_key) upgrades in place
        v04 = Path(self.tmp.name) / "v04.db"
        c = sqlite3.connect(v04)
        c.execute(
            "CREATE TABLE bugs(hash TEXT PRIMARY KEY, page TEXT, title TEXT, severity TEXT, classification TEXT, "
            "status TEXT DEFAULT 'OPEN', draft_path TEXT, first_seen TEXT, last_seen TEXT, seen_count INTEGER DEFAULT 1, "
            "last_run TEXT, symptom TEXT)"
        )
        c.execute(
            "INSERT INTO bugs(hash,page,title,status,last_run,symptom) VALUES('abcd12345678','/form','old','OPEN','r1','s')"
        )
        c.commit()
        c.close()
        os.environ["QA_MEM_DB"] = str(v04)
        upgraded = core.connect()
        try:
            cols = {r[1] for r in upgraded.execute("PRAGMA table_info(bugs)")}
            self.assertIn("jira_key", cols)
            self.assertEqual(upgraded.execute("SELECT title FROM bugs WHERE hash='abcd12345678'").fetchone()[0], "old")
        finally:
            upgraded.close()
        # bug-status stores jira_key (positional or --jira) and displays it on bugs & card
        code, out, _ = qa_mem("bug-status", "abcd1234", "FILED", "proj-99")
        self.assertEqual(code, 0)
        self.assertIn("PROJ-99", out)
        self.assertIn("PROJ-99", qa_mem("bugs", "FILED")[1])
        self.assertIn("PROJ-99", qa_mem("card", "/form")[1])
        code, out, _ = qa_mem("bug-status", "abcd1234", "FILED", "--jira", "OPS-7")
        self.assertEqual((code, "OPS-7" in out), (0, True))
        self.assertEqual(qa_mem("bug-status", "abcd1234", "FILED", "not-a-key")[0], 2)
        # #151(4): refuse Jira key for OPEN or INVALID (bug-sync only tracks FILED/FIXED/REGRESSED)
        self.assertEqual(qa_mem("bug-status", "abcd1234", "OPEN", "--jira", "PROJ-12")[0], 2)
        self.assertEqual(qa_mem("bug-status", "abcd1234", "INVALID", "PROJ-12")[0], 2)
        self.assertEqual(qa_mem("bug-status", "abcd1234", "FIXED", "--jira", "PROJ-12")[0], 0)


class BugSync(MemBase):
    """`qa-mem bug-sync`: read-only Jira status sync for FILED bugs."""

    def add_bug(self, route, symptom, status="FILED", jira_key=None):
        ingest.ingest(self.con, run(bugs=[{"route": route, "title": symptom, "symptom": symptom}]))
        h = core.bug_hash(route, symptom)
        with self.con:
            self.con.execute("UPDATE bugs SET status=?, jira_key=? WHERE hash=?", (status, jira_key, h))
        return h

    def test_jql_and_transitions(self):
        # found live: it printed nothing at all; the pipe's stdout stays empty, and the reason is said beside it
        self.assertEqual(qa_mem("bug-sync", "--jql"), (0, "", "no FILED bugs with a Jira key to sync\n"))
        h_done = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-10")
        h_wont = self.add_bug("/list", "header align", "FILED", "PROJ-11")
        h_open = self.add_bug("/map", "zoom drift", "FILED", "PROJ-12")
        h_local = self.add_bug("/form", "local open", "OPEN", "PROJ-13")
        code, jql, err = qa_mem("bug-sync", "--jql")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(jql.strip(), "key in (PROJ-10, PROJ-11, PROJ-12)")
        payload = json.dumps(
            [
                {
                    "key": "PROJ-10",
                    "fields": {
                        "status": {"name": "Done", "statusCategory": {"key": "done"}},
                        "resolution": {"name": "Fixed"},
                    },
                },
                {
                    "key": "PROJ-11",
                    "fields": {
                        "status": {"name": "Closed", "statusCategory": {"key": "done"}},
                        "resolution": {"name": "Won't Do"},
                    },
                },
                {
                    "key": "PROJ-12",
                    "fields": {"status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}}},
                },
                {"key": "PROJ-13", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}},
            ]
        )
        code, out, err = qa_mem("bug-sync", stdin=payload)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("PROJ-10", out)
        self.assertIn("/form", out)
        self.assertIn(f"qa-mem bug-status {h_wont} INVALID", out)
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual(statuses[h_done], "FIXED")
        self.assertEqual(statuses[h_wont], "FILED")
        self.assertEqual(statuses[h_open], "FILED")
        self.assertEqual(statuses[h_local], "OPEN")
        self.assertEqual(qa_mem("bug-sync", stdin="{bad")[0], 2)

    def test_a_key_missing_from_jiras_answer_is_named(self):
        """Issue #220: a filed bug whose key Jira's answer lacks (moved to another project, deleted, hidden) was passed
        over without a word and stayed FILED for good. It still stays as it is, and the key is named."""
        moved = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-10")
        self.add_bug("/list", "header align", "FILED", "PROJ-11")
        gone_fixed = self.add_bug("/map", "zoom drift", "FIXED", "PROJ-12")
        answer = [
            {"key": "OPS-5", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}},
            {
                "key": "proj-11",
                "fields": {"status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}}},
            },
        ]
        out = memory.bug_sync(self.con, answer)
        self.assertIn("bug-sync: 0 changes (1 still open)", out)
        self.assertIn(
            "Not in Jira's answer (moved, deleted or hidden, or the search was cut short; left as they are):\n"
            f"- PROJ-10: {moved} FILED (/form)\n- PROJ-12: {gone_fixed} FIXED (/map)",
            out,
        )
        self.assertNotIn("PROJ-11:", out)
        statuses = {r[0] for r in self.con.execute("SELECT status FROM bugs WHERE jira_key IN ('PROJ-10', 'PROJ-12')")}
        self.assertEqual(statuses, {"FILED", "FIXED"})

    def test_a_rejected_status_with_no_category_goes_to_triage(self):
        """bug-sync reads 'done' as jira.classify_jira_state does: a status that says rejected and has no category is
        closed, so the bug goes to triage instead of staying FILED."""
        h = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-20")
        payload = json.dumps([{"key": "PROJ-20", "fields": {"status": {"name": "Rejected"}, "resolution": None}}])
        code, out, err = qa_mem("bug-sync", stdin=payload)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"qa-mem bug-status {h} INVALID", out)
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h,)).fetchone()[0], "FILED")

    def test_no_write_lock_is_held_while_acli_reads_a_resolution(self):
        """Found by the perf review: a resolution the search left out is read with acli (up to 20 s each) inside the
        write transaction, after an earlier bug's UPDATE took the lock: every other qa-mem write waited, or failed
        after its 10 s busy timeout. Resolutions are read first; the DB is written after."""
        done = {"name": "Done", "statusCategory": {"key": "done"}}
        h_fixed = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-50")
        h_viewed = self.add_bug("/list", "header align", "FILED", "PROJ-51")
        h_unread = self.add_bug("/map", "zoom drift", "FILED", "PROJ-52")
        locked = []
        one_writer = threading.Lock()  # bug_sync reads resolutions in threads: the stand-in writers must not race

        def view(argv, **kw):  # another qa-mem process writes while acli runs
            key = argv[4]
            with one_writer, contextlib.closing(sqlite3.connect(core.db_path(), timeout=0)) as other:
                try:
                    other.execute("BEGIN IMMEDIATE")
                    other.rollback()
                except sqlite3.OperationalError as e:
                    locked.append((key, str(e)))
            return {"PROJ-51": resolution_view("Fixed"), "PROJ-52": acli_down()}[key]

        items = [
            {"key": "PROJ-50", "fields": {"status": done, "resolution": {"name": "Fixed"}}},
            {"key": "PROJ-51", "fields": {"status": done}},
            {"key": "PROJ-52", "fields": {"status": done}},
        ]
        with fake_acli(view) as viewed:
            out = memory.bug_sync(self.con, items)
        self.assertEqual(locked, [])
        self.assertEqual(sorted(c.args[0][4] for c in viewed.call_args_list), ["PROJ-51", "PROJ-52"])
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual([statuses[h] for h in (h_fixed, h_viewed, h_unread)], ["FIXED", "FIXED", "FILED"])
        self.assertIn("Marked FIXED (2;", out)
        self.assertIn("couldn't read the resolution of PROJ-52", out)

    def test_a_bug_closed_without_a_resolution_in_a_status_of_the_team_is_never_marked_fixed(self):
        """Found live: a team closes a rejected bug in its own status (category Done, no resolution). bug-sync marked
        it FIXED and offered it for a regression re-check. A status that says rejected goes to triage as one; a status
        bug-sync doesn't know, with no resolution, goes there with both ways out; a known one stays FIXED. A resolution
        of the team's own (Test Signed Off) is no word bug-sync reads as a fix either: triage, under that name."""
        item = lambda key, status, res: {
            "key": key,
            "fields": {"status": {"name": status, "statusCategory": {"key": "done"}}, "resolution": res},
        }
        h_obsolete = self.add_bug("/list", "header align", "FILED", "PROJ-20")
        h_odd = self.add_bug("/map", "zoom drift", "FILED", "PROJ-21")
        h_done = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-22")
        h_signed = self.add_bug("/form", "label cut", "FILED", "PROJ-23")
        out = memory.bug_sync(
            self.con,
            [
                item("PROJ-20", "Obsolete", None),
                item("PROJ-21", "Shelved", None),
                item("PROJ-22", "Done", None),
                item("PROJ-23", "Shelved", {"name": "Test Signed Off"}),
            ],
        )
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual(
            [statuses[h] for h in (h_obsolete, h_odd, h_done, h_signed)], ["FILED", "FILED", "FIXED", "FILED"]
        )
        self.assertIn(
            f"- {h_obsolete} PROJ-20 (/list) closed as Obsolete -> qa-mem bug-status {h_obsolete} INVALID", out
        )
        self.assertIn(f"- {h_odd} PROJ-21 (/map) closed as Shelved with no resolution", out)
        self.assertIn(f"qa-mem bug-status {h_odd} FIXED PROJ-21", out)
        self.assertIn(f"qa-mem bug-status {h_odd} INVALID", out)
        self.assertIn(
            f"- {h_signed} PROJ-23 (/form) closed as Test Signed Off -> qa-mem bug-status {h_signed} FIXED", out
        )
        self.assertIn("Marked FIXED (1;", out)

    def test_a_bug_closed_in_a_rejected_status_is_never_marked_fixed_whatever_its_resolution(self):
        """A workflow that sets the resolution Done on every closing status (a Won't Do column too) says nothing of a
        fix: the status that says rejected sends the bug to triage, as with no resolution (skills/qa-memory)."""
        item = lambda key, status, res: {
            "key": key,
            "fields": {"status": {"name": status, "statusCategory": {"key": "done"}}, "resolution": res},
        }
        h_wont = self.add_bug("/list", "header align", "FILED", "PROJ-30")
        h_done = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-31")
        out = memory.bug_sync(
            self.con, [item("PROJ-30", "Won't Do", {"name": "Done"}), item("PROJ-31", "Done", {"name": "Done"})]
        )
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual([statuses[h_wont], statuses[h_done]], ["FILED", "FIXED"])
        self.assertIn(f"- {h_wont} PROJ-30 (/list) closed as Won't Do -> qa-mem bug-status {h_wont} INVALID", out)

    def test_a_close_that_says_nothing_was_fixed_is_never_marked_fixed(self):
        """Incomplete and Cancelled say the work was not done, and a Won't Do typed with a curly apostrophe is a Won't
        Do: each goes to triage, as the other rejected closes."""
        item = lambda key, status, res: {
            "key": key,
            "fields": {"status": {"name": status, "statusCategory": {"key": "done"}}, "resolution": res},
        }
        closes = [("Closed", {"name": "Incomplete"}), ("Cancelled", {"name": "Done"}), ("Canceled", None)]
        closes += [("Won\u2019t Do", {"name": "Done"}), ("Done", {"name": "Won\u2019t Fix"})]
        hashes = [self.add_bug(f"/p{n}", f"symptom {n}", "FILED", f"PROJ-4{n}") for n in range(len(closes))]
        h_done = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-31")
        out = memory.bug_sync(
            self.con,
            [item(f"PROJ-4{n}", st, res) for n, (st, res) in enumerate(closes)]
            + [item("PROJ-31", "Done", {"name": "Done"})],
        )
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual([statuses[h] for h in hashes], ["FILED"] * len(closes), out)
        self.assertEqual(statuses[h_done], "FIXED")
        for h in hashes:
            self.assertIn(f"qa-mem bug-status {h} INVALID", out)

    def test_a_rejected_close_spelled_another_way_is_never_marked_fixed(self):
        """Found by audit: a rejected name with another apostrophe, a doubled or non-breaking space, a hyphen or none
        at all (a WONTFIX kept from another tracker) was marked FIXED. Each goes to triage under the name Jira gave."""
        item = lambda key, res: {
            "key": key,
            "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}, "resolution": {"name": res}},
        }
        names = ["Won‘t Do", "Won't  Fix", "Not a bug", "Won't-Fix", "WONTFIX", "Cannot  Reproduce"]
        hashes = [self.add_bug(f"/p{n}", f"symptom {n}", "FILED", f"PROJ-5{n}") for n in range(len(names))]
        h_done = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-31")
        out = memory.bug_sync(
            self.con, [item(f"PROJ-5{n}", res) for n, res in enumerate(names)] + [item("PROJ-31", "Fixed")]
        )
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual([statuses[h] for h in hashes], ["FILED"] * len(names), out)
        self.assertEqual(statuses[h_done], "FIXED")
        self.assertIn(f"- {hashes[4]} PROJ-54 (/p4) closed as WONTFIX -> qa-mem bug-status {hashes[4]} INVALID", out)

    def test_a_done_name_that_holds_a_rejection_word_is_never_marked_fixed(self):
        """Policy: a status or resolution that only CONTAINS duplicate, won't, invalid, cancel, obsolete, rejected,
        not a bug or cannot reproduce is a rejection too ("Closed as Duplicate" with the resolution Done), however it
        is cased or punctuated. It goes to triage with INVALID as the way out, not to a regression re-check."""
        item = lambda key, status, res: {
            "key": key,
            "fields": {"status": {"name": status, "statusCategory": {"key": "done"}}, "resolution": res},
        }
        closes = [
            ("Closed as Duplicate", {"name": "Done"}),
            ("Resolved - WON\u2019T FIX", {"name": "Done"}),
            ("Wont-do (PM)", {"name": "Fixed"}),
            ("Cancelled by PM", None),
            ("Closed: invalid ticket", {"name": "Done"}),
            ("Done", {"name": "Duplicate of PROJ-1"}),
            ("Done", {"name": "Obsolete after redesign"}),
            ("Closed as Not-A-Bug", {"name": "Done"}),
            ("Closed - cannot reproduce", {"name": "Done"}),
            ("Rejected by QA", {"name": "Done"}),
        ]
        hashes = [self.add_bug(f"/p{n}", f"symptom {n}", "FILED", f"PROJ-7{n}") for n in range(len(closes))]
        h_done = self.add_bug("/form", "speed 131 saved", "FILED", "PROJ-31")
        out = memory.bug_sync(
            self.con,
            [item(f"PROJ-7{n}", st, res) for n, (st, res) in enumerate(closes)]
            + [item("PROJ-31", "Closed", {"name": "Done"})],
        )
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual([statuses[h] for h in hashes], ["FILED"] * len(closes), out)
        self.assertEqual(statuses[h_done], "FIXED")  # Closed + Done is still a fix
        self.assertIn(
            f"- {hashes[0]} PROJ-70 (/p0) closed as Closed as Duplicate -> qa-mem bug-status {hashes[0]} INVALID", out
        )
        self.assertIn(
            f"- {hashes[5]} PROJ-75 (/p5) closed as Duplicate of PROJ-1 -> qa-mem bug-status {hashes[5]} INVALID", out
        )
        for h in hashes:
            self.assertIn(f"qa-mem bug-status {h} INVALID", out)
            self.assertNotIn(f"bug-status {h} FIXED", out)

    def test_a_resolution_bug_sync_does_not_know_as_a_fix_is_the_users_to_triage(self):
        """Found by audit: any resolution but a rejected one marked the bug FIXED, so Can't Reproduce, Works as Designed
        or a translated Won't Fix sent it to a regression re-check. Only a fixed resolution marks FIXED, however it is
        spelled; any other goes to triage under the name Jira gave, with both ways out."""
        item = lambda key, res: {
            "key": key,
            "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}, "resolution": {"name": res}},
        }
        others = ["Can't Reproduce", "Works as Designed", "Not a Defect", "Wird nicht behoben"]
        fixes = ["Fixed", "Done", "Resolved", "Complete", "Completed", "FIXED", "done."]
        names = others + fixes
        hashes = [self.add_bug(f"/p{n}", f"symptom {n}", "FILED", f"PROJ-{60 + n}") for n in range(len(names))]
        out = memory.bug_sync(self.con, [item(f"PROJ-{60 + n}", res) for n, res in enumerate(names)])
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual([statuses[h] for h in hashes], ["FILED"] * len(others) + ["FIXED"] * len(fixes), out)
        for n, (h, res) in enumerate(zip(hashes, others, strict=False)):
            self.assertIn(
                f"- {h} PROJ-{60 + n} (/p{n}) closed as {res} -> "
                f"qa-mem bug-status {h} FIXED PROJ-{60 + n}, or qa-mem bug-status {h} INVALID",
                out,
            )

    def test_bug_sync_fetches_resolution_via_view_when_search_omits_it(self):
        h_dup = self.add_bug("/form", "dup bug", "FILED", "PROJ-20")
        search_out = json.dumps(
            [{"key": "PROJ-20", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}}]
        )
        with fake_acli(returns=resolution_view("Duplicate")) as acli:
            code, out, err = qa_mem("bug-sync", stdin=search_out)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("closed as Duplicate", out)
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h_dup,)).fetchone()[0], "FILED")
        self.assertEqual(
            acli.call_args.args[0],
            ["/usr/bin/acli", "jira", "workitem", "view", "PROJ-20", "--fields", "resolution", "--json"],
        )
        self.assertEqual(acli.call_args.kwargs["timeout"], 20)

    def test_a_resolution_that_cannot_be_read_leaves_the_bug_filed(self):
        """A failed lookup is no 'Fixed' resolution: a Won't Do / Duplicate must not become FIXED because acli failed."""
        h = self.add_bug("/form", "dup bug", "FILED", "PROJ-20")
        h_ok = self.add_bug("/list", "fixed bug", "FILED", "PROJ-21")
        search_out = json.dumps(
            [
                {"key": "PROJ-20", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}},
                {
                    "key": "PROJ-21",
                    "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}, "resolution": None},
                },
            ]
        )
        with fake_acli(returns=acli_down()):
            code, out, err = qa_mem("bug-sync", stdin=search_out)
        self.assertEqual((code, err), (0, ""))
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual(statuses[h], "FILED")
        self.assertIn("PROJ-20", out.split("couldn't read", 1)[1])
        self.assertEqual(statuses[h_ok], "FIXED")  # Done with an empty resolution, read fine: fixed, as before
        self.assertIsNotNone(self.con.execute("SELECT fixed_ts FROM bugs WHERE hash=?", (h_ok,)).fetchone()[0])

    def test_an_error_reply_to_the_resolution_view_leaves_the_bug_filed(self):
        """Found by the architecture review (#45): acli can answer an error object with exit 0. It was read as "no
        resolution", so a Done item in a known done status became FIXED, a Won't Do among them. It is unread."""
        h = self.add_bug("/form", "dup bug", "FILED", "PROJ-20")
        search = [{"key": "PROJ-20", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}}]
        error = done(0, out=json.dumps({"errorMessages": ["Issue does not exist or you do not have permission"]}))
        with fake_acli(returns=error):
            out = memory.bug_sync(self.con, search)
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h,)).fetchone()[0], "FILED")
        self.assertIn("Left FILED, couldn't read the resolution of PROJ-20", out)
        self.assertNotIn("Marked FIXED", out)

    def test_no_acli_leaves_a_missing_resolution_unread(self):
        h = self.add_bug("/form", "dup bug", "FILED", "PROJ-20")
        search = [{"key": "PROJ-20", "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}}}]
        with fake_acli(installed=False):
            out = memory.bug_sync(self.con, search)
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h,)).fetchone()[0], "FILED")
        self.assertIn("couldn't read the resolution of PROJ-20", out)

    def test_bug_sync_reads_missing_resolutions_concurrently_deduped_and_in_input_order(self):
        import threading

        done_st = {"name": "Done", "statusCategory": {"key": "done"}}
        h1 = self.add_bug("/p1", "bug 101", "FILED", "PROJ-101")
        h2 = self.add_bug("/p2", "bug 102", "FILED", "PROJ-102")
        h3 = self.add_bug("/p3", "bug 103", "FILED", "PROJ-103")
        h4 = self.add_bug("/p4", "bug 104", "FILED", "PROJ-104")
        h5 = self.add_bug("/p5", "bug 105", "FILED", "PROJ-105")
        h6 = self.add_bug("/p6", "bug 106", "FILED", "PROJ-106")
        barrier = threading.Barrier(5, timeout=3)
        lock = threading.Lock()
        seen_calls = []
        answers = {
            "PROJ-101": "Fixed",
            "PROJ-102": None,
            "PROJ-103": "Won't Do",
            "PROJ-104": "Done",
            "PROJ-106": None,
        }

        def fake_view(argv, **kw):
            key = argv[4]
            with lock:
                seen_calls.append(key)
            barrier.wait()
            return acli_down() if answers[key] is None else resolution_view(answers[key])

        items = [
            {"key": "PROJ-101", "fields": {"status": done_st}},
            {"key": "PROJ-102", "fields": {"status": done_st}},
            {"key": "PROJ-105", "fields": {"status": done_st, "resolution": {"name": "Fixed"}}},
            {"key": "PROJ-103", "fields": {"status": done_st}},
            {"key": "PROJ-104", "fields": {"status": done_st}},
            {"key": "PROJ-106", "fields": {"status": done_st}},
            {"key": "PROJ-101", "fields": {"status": done_st}},  # duplicate key in payload: view called once
        ]
        with fake_acli(fake_view):
            out = memory.bug_sync(self.con, items)
        self.assertEqual(sorted(seen_calls), ["PROJ-101", "PROJ-102", "PROJ-103", "PROJ-104", "PROJ-106"])
        self.assertEqual(seen_calls.count("PROJ-101"), 1)
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual(
            [statuses[h] for h in (h1, h2, h3, h4, h5, h6)],
            ["FIXED", "FILED", "FILED", "FIXED", "FIXED", "FILED"],
        )
        # Deterministic output order matches input order
        fixed_lines = [ln for ln in out.splitlines() if "-> FIXED" in ln]
        self.assertEqual([ln.split()[2] for ln in fixed_lines[:3]], ["PROJ-101", "PROJ-105", "PROJ-104"])
        self.assertIn("couldn't read the resolution of PROJ-102, PROJ-106", out)
        self.assertIn(f"- {h3} PROJ-103 (/p3) closed as Won't Do", out)

    def test_bug_sync_single_missing_resolution_runs_inline_without_pool(self):
        done_st = {"name": "Done", "statusCategory": {"key": "done"}}
        h = self.add_bug("/p1", "single bug", "FILED", "PROJ-201")
        with (
            fake_acli(returns=resolution_view("Fixed")) as viewed,
            mock.patch("concurrent.futures.ThreadPoolExecutor", side_effect=AssertionError("pool not needed")),
        ):
            out = memory.bug_sync(self.con, [{"key": "PROJ-201", "fields": {"status": done_st}}])
        self.assertEqual(viewed.call_count, 1)
        self.assertIn("PROJ-201 -> FIXED", out)
        self.assertEqual(self.con.execute("SELECT status FROM bugs WHERE hash=?", (h,)).fetchone()[0], "FIXED")

    def test_bug_sync_skips_items_without_status_and_recognizes_done_status_names(self):
        """#121(1): items missing status are never treated as open/reopened; Completed, Deployed and Closed - Fixed
        without a statusCategory read as done."""
        h_fixed = self.add_bug("/form", "speed 131 saved", "FIXED", "PROJ-301")
        h_reg = self.add_bug("/list", "header align", "REGRESSED", "PROJ-302")
        out = memory.bug_sync(self.con, [{"key": "PROJ-301"}, {"key": "PROJ-302", "fields": {"summary": "x"}}])
        self.assertIn("0 changes", out)
        statuses = dict(self.con.execute("SELECT hash, status FROM bugs").fetchall())
        self.assertEqual((statuses[h_fixed], statuses[h_reg]), ("FIXED", "REGRESSED"))
        for name in ("Completed", "Deployed", "Closed - Fixed"):
            self.assertEqual(jira.classify_jira_state({"name": name})[0], "resolved_fixed", name)


class BugMatch(MemBase):
    """`qa-mem bug-match <route> <symptom> [--endpoint]`: a likely duplicate before a new draft is written."""

    def test_only_the_bugs_that_could_match_are_read(self):
        with self.con:
            for h, page, ep in (
                ("a1", "/here", None), ("a2", "/far", None), ("a3", "/far", "GET api/zones"), ("a4", "/seen", None),
                ("a5", "/far", "TypeError"),
            ):  # fmt: skip
                title = "TypeError: save fails on zones list" if h == "a5" else "save fails on zones list"
                self.con.execute(
                    "INSERT INTO bugs(hash, page, title, symptom, status, endpoint) VALUES(?, ?, ?, ?, 'OPEN', ?)",
                    (h, page, title, title, ep if ep != "TypeError" else None),
                )
            self.con.execute("INSERT INTO sightings VALUES('r', 's', 'a4', '/here', '1')")
        seen = []
        self.con.set_trace_callback(seen.append)
        got = [
            x["hash"] for _, x in memory.bug_matches(self.con, "/here", "save fails on zones list", "GET /api/zones")
        ]
        self.con.set_trace_callback(None)
        self.assertEqual(sorted(got), ["a1", "a3", "a4"])  # a2: same words, nothing shared
        read = [q for q in seen if "FROM bugs" in q and "endpoint" in q.split("FROM")[0]]
        self.assertTrue(read and all(" WHERE " in q for q in read), read)
        thrown = [x["hash"] for _, x in memory.bug_matches(self.con, "/here", "TypeError: save fails on zones list")]
        self.assertIn("a5", thrown)  # a thrown error matches on any page: every bug is read

    def setUp(self):
        super().setUp()
        with self.con:
            for page in ("/zones/new", "/zones/:id"):
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, "api", "save", "POST /api/zones", "a.js:1", "/repo", "frontend", core.now(), "a.js"),
                )

    def bug(self, page, title, symptom, status="OPEN", **extra):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{symptom}",
                "build": "1",
                "pages": [{"route": page}],
                "bugs": [{"route": page, "title": title, "symptom": symptom, "severity": "HIGH", **extra}],
            },
        )
        h = core.bug_hash(page, symptom)
        self.con.execute("UPDATE bugs SET status=? WHERE hash=?", (status, h))
        return h

    def test_an_unscoped_graphql_endpoint_links_nothing_but_an_operation_does(self):
        """Found by the memory audit: every call of a GraphQL app is `POST /graphql`, so the endpoint linked any two
        pages' bugs. Only the operation (`POST /graphql#SaveNote`) names one call."""
        bare = self.bug("/far", "Note save fails", "note save fails with 500", endpoint="POST /graphql")
        op = self.bug(
            "/other", "Note save drops text", "note save drops text with 500", endpoint="POST /graphql#SaveNote"
        )
        got = lambda ep: [x["hash"] for _, x in memory.bug_matches(self.con, "/here", "note save fails with 500", ep)]
        self.assertNotIn(bare, got("POST /graphql"))
        self.assertIn(op, got("POST /graphql#SaveNote"))
        self.assertIn(op, got("POST /api/graphql#SaveNote"))
        self.assertNotIn(op, got("POST /graphql#GetUsers"))
        self.assertNotIn(op, got("POST /graphql"))

    def test_a_reworded_bug_seen_from_another_page_is_found(self):
        h = self.bug("/zones/new", "Speed 131 saved", "speed 131 saved without error", endpoint="POST /api/zones")
        self.bug("/zones/new", "Header misaligned", "header misaligned on narrow screens")
        out = memory.bug_match(self.con, "/zones/:id", "form saves speed limit above 130 (131)", "POST /api/zones")
        self.assertIn(h, out)
        self.assertIn("report a sighting with its hash", out)
        self.assertNotIn("Header misaligned", out)
        code, cli_out, _ = qa_mem(
            "bug-match", "/zones/:id", "form saves speed limit above 130 (131)", "--endpoint", "POST /api/zones"
        )
        self.assertEqual(code, 0)
        self.assertIn(h, cli_out)

    def test_it_names_a_new_bugs_hash_and_its_draft_number(self):
        """Found by the perf review: the explorer filmed a bug before bug-match told it the bug was known, then ran
        `qa-mem hash` and listed bugs/ for its number. bug-match runs first and says both: the hash of this route and
        symptom, and in a live run the next free BUG-<n> of its folder."""
        from qa_sdet import ops

        h = core.bug_hash("/zones/new", "speed 131 saved")
        self.assertIn(
            f"NEW BUG (no match above is the same): hash {h}\n",
            memory.bug_match(self.con, "/zones/new", "speed 131 saved") + "\n",
        )
        known = self.bug("/zones/new", "Speed 131 saved", "speed 131 saved without error")
        d = self.rundir("2026-11-30-explore")
        for n in (1, 3):
            (d / f"bugs/BUG-{n}.md").write_text("draft")
        (d / "bugs/BUG-x.md").write_text("not a number")
        ops.marker_start(self.proj, run_dir=d, slug="form")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        code, out, _ = qa_mem("bug-match", "/zones/new", "speed 131 is saved")
        self.assertEqual(code, 0)
        self.assertIn(known, out)  # the duplicate first: no draft, no video
        self.assertTrue(
            out.rstrip().endswith(
                f"NEW BUG (no match above is the same): hash {core.bug_hash('/zones/new', 'speed 131 is saved')}; "
                f"its draft is BUG-4 ({d.resolve()}/bugs/BUG-4.md)"
            ),
            out,
        )
        ops.marker_start(self.proj, t=0, run_dir=d, slug="form")  # expired: no run to number in
        self.assertNotIn("BUG-4", qa_mem("bug-match", "/zones/new", "speed 131 is saved")[1])

    def test_fixed_and_invalid_matches_say_what_to_do(self):
        fixed = self.bug("/zones/new", "Speed 131 saved", "speed 131 saved", "FIXED")
        invalid = self.bug("/zones/new", "Speed label typo", "speed field label typo", "INVALID")
        self.assertIn("regression", memory.bug_match(self.con, "/zones/new", "speed 131 is saved again"))
        out = memory.bug_match(self.con, "/zones/new", "typo in the speed field label")
        self.assertIn(invalid, out)
        self.assertIn("NOT A BUG", out)
        self.assertNotIn(fixed, out)

    def test_an_uncaught_error_is_matched_on_whatever_page_throws_it(self):
        """Found live: one uncaught TypeError from shared code was drafted three times in a run folder. Its pages share
        no call and no component file the code map knows, so bug-match offered none of the earlier drafts. An error's
        own message names the defect on any page; another error, or the same words without one, is no match."""
        h = self.bug(
            "/incidents",
            "Uncaught TypeError when the grid loads",
            "TypeError: Cannot read properties of undefined (reading 'rows') in the console when the grid loads",
        )
        seen = "console shows Uncaught TypeError: Cannot read properties of undefined (reading 'rows') on opening it"
        out = memory.bug_match(self.con, "/zones/new", seen)
        self.assertIn(f"- {h} OPEN [HIGH] /incidents Uncaught TypeError", out)  # with the page it was drafted on
        for other in (
            "TypeError: items.map is not a function when the list opens",  # another error
            "the grid reads rows of undefined properties and the console stays empty when it loads",  # no error named
        ):
            self.assertIn("no likely duplicate", memory.bug_match(self.con, "/zones/new", other), other)
        self.bug("/reports", "Grid rows undefined", "the grid loads rows of undefined properties, console clean")
        self.assertNotIn("/reports", memory.bug_match(self.con, "/zones/new", seen))  # a bug that names no error

    def test_a_bug_on_an_unrelated_page_is_no_match(self):
        self.bug("/incidents", "Speed 131 saved", "speed 131 saved")  # same words, a page sharing nothing
        self.assertIn("no likely duplicate", memory.bug_match(self.con, "/zones/new", "speed 131 saved"))


if __name__ == "__main__":
    unittest.main()


class BugMemory(MemBase):
    """bug_memory's own interface: a sighting stored, and a bug only one rewritten run file ever listed dropped."""

    STAMP = dict(build="1.0", known=True, ts="2026-12-03T00:00:00Z", run_dir=None, src="/r/run.json")

    def row(self, **kw):
        cols = ("severity", "classification", "draft_path", "heuristic", "endpoint", "pattern", "ticket")
        return {
            "given": "",
            "route": "/a",
            "title": "Boom",
            "symptom": "Boom",
            "run_id": "",
            **dict.fromkeys(cols),
            **kw,
        }

    def test_a_bug_only_one_run_file_listed_goes_when_the_file_no_longer_lists_it(self):
        stamp = ingest.Stamp(rid="r1", **self.STAMP)
        self.assertEqual(bug_memory.store(self.con, [self.row()], stamp), [])
        h = core.bug_hash("/a", "Boom")
        self.assertIn(h, bug_memory.listing(self.con))
        self.assertEqual(bug_memory.store(self.con, [], stamp), [(h, "/a")])
        self.assertEqual(bug_memory.listing(self.con), "no OPEN bugs")

    def test_status_moves_by_a_unique_prefix_only(self):
        bug_memory.store(self.con, [self.row(), self.row(route="/b")], ingest.Stamp(rid="r1", **self.STAMP))
        h = core.bug_hash("/a", "Boom")
        self.assertEqual(bug_memory.set_status(self.con, h[:8], "FIXED"), (True, f"updated {h} -> FIXED"))
        self.assertFalse(bug_memory.set_status(self.con, "", "FIXED")[0])  # every bug matches '': none changes


class BugOnAnotherPage(MemBase):
    """Issue #182: core.bug_hash reads the route as core.norm does (lower case, punctuation as spaces), so two pages
    memory keeps apart (`/Admin/Users` and `/admin/users`) gave one hash for one symptom. The newcomer is another bug
    with a hash that also covers its route; a FIXED bug turns REGRESSED only when seen again on its own page."""

    SYMPTOM = "Save button does nothing"

    def sight(self, route, title="Users: save does nothing", **extra):
        bug = {"route": route, "title": title, "symptom": self.SYMPTOM, **extra}
        run = {"run_id": f"r-{time.time_ns()}", "build": "1.0", "pages": [{"route": route}], "bugs": [bug]}
        ingest.ingest(self.con, run)

    def rows(self):
        return [tuple(r) for r in self.con.execute("SELECT hash, page, status, seen_count FROM bugs ORDER BY rowid")]

    def test_a_bug_on_another_page_with_the_same_hash_is_a_new_bug(self):
        first = core.bug_hash("/Admin/Users", self.SYMPTOM)
        self.assertEqual(first, core.bug_hash("/admin/users", self.SYMPTOM))  # the collision this fixes
        second = core.page_bug_hash("/admin/users", self.SYMPTOM)
        self.assertNotEqual(first, second)
        self.sight("/Admin/Users")
        self.assertEqual(bug_memory.set_status(self.con, first, "FIXED", "PROJ-7")[0], True)
        self.sight("/admin/users", title="Lower-case page: save does nothing")
        self.assertEqual(self.rows(), [(first, "/Admin/Users", "FIXED", 1), (second, "/admin/users", "OPEN", 1)])
        self.sight("/admin/users")  # seen again on its page: the second bug's sighting
        self.sight("/Admin/Users")  # and the first page's: its own bug regresses
        self.assertEqual(self.rows(), [(first, "/Admin/Users", "REGRESSED", 2), (second, "/admin/users", "OPEN", 2)])
        self.assertEqual(
            core.page_bug_hash("/reports/daily-summary", "x"), core.page_bug_hash("/reports/daily-summary", "x")
        )
        self.assertNotEqual(core.page_bug_hash("/a/b", "x"), core.page_bug_hash("/a-b", "x"))

    def test_the_hash_the_explorer_is_given_is_the_one_memory_stores(self):
        """`qa-mem hash` and bug-match hand the explorer its new bug's hash: the run file gives it back as `hash`."""
        self.sight("/reports/daily-summary")
        self.con.commit()
        second = core.page_bug_hash("/reports/daily/summary", self.SYMPTOM)
        self.assertEqual(qa_mem("hash", "/reports/daily/summary", self.SYMPTOM), (0, f"{second}\n", ""))
        own = core.bug_hash("/reports/daily-summary", self.SYMPTOM)
        self.assertEqual(qa_mem("hash", "/reports/daily-summary", self.SYMPTOM), (0, f"{own}\n", ""))
        self.assertIn(f"hash {second}", memory.bug_match(self.con, "/reports/daily/summary", self.SYMPTOM))
        self.sight("/reports/daily/summary", hash=second)
        self.assertEqual(
            self.rows(), [(own, "/reports/daily-summary", "OPEN", 1), (second, "/reports/daily/summary", "OPEN", 1)]
        )
        self.assertNotIn(own, cards.card(self.con, "/reports/daily/summary"))

    def test_the_first_hash_given_on_another_page_is_still_the_newcomer(self):
        """A run file written before memory had the first page's bug holds the first hash for its own bug."""
        first = core.bug_hash("/#/zones", self.SYMPTOM)
        self.sight("/#/zones")
        self.sight("/zones", hash=first)
        self.assertEqual(
            self.rows(),
            [(first, "/#/zones", "OPEN", 1), (core.page_bug_hash("/zones", self.SYMPTOM), "/zones", "OPEN", 1)],
        )

    def test_a_fixed_bug_named_from_another_page_is_sighted_there_without_regressing(self):
        """An explorer that names a known bug's hash on another page (a shared endpoint) reports a sighting: it counts,
        and the FIXED bug stays FIXED until it shows on its own page."""
        first = core.bug_hash("/zones", self.SYMPTOM)
        self.sight("/zones")
        bug_memory.set_status(self.con, first, "FIXED")
        self.sight("/maps", hash=first)
        self.assertEqual(self.rows(), [(first, "/zones", "FIXED", 2)])
        self.sight("/zones")
        self.assertEqual(self.rows(), [(first, "/zones", "REGRESSED", 3)])


class BugReference(unittest.TestCase):
    """A bug reference, read once (core.bug_ref for a bug's `hash`, core.bug_refs_in for a case's `bug`): a draft's
    BUG-n, a known bug's hash, a Jira key as written (core.KEY_RE, never upper-cased) or nothing."""

    def test_a_bugs_hash_names_one_reference(self):
        h = "61e2ff0fb387"
        for raw, want in (
            (h, ("hash", h)),
            (f" {h} ", ("hash", h)),
            (f"#{h}", ("hash", h)),
            (f"# {h}", ("hash", h)),
            (f"{h} (known)", ("hash", h)),
            (h.upper(), ("hash", h)),
            ("#61E2FF0F", ("hash", "61e2ff0f")),  # a 4-12 character prefix
            ("face", ("hash", "face")),
            (f"{h}aaaa", ("hash", h)),  # longer: its first 12 characters
            ("abc", ("none", "")),  # too short for a prefix
            ("CAFE-12", ("jira", "CAFE-12")),  # a Jira key, never the prefix 'cafe'
            ("PROJ-12", ("jira", "PROJ-12")),
            ("TC-12", ("jira", "TC-12")),
            ("BUG-3", ("draft", "BUG-3")),
            ("bug-3", ("draft", "BUG-3")),
            ("Bug-3", ("draft", "BUG-3")),
            ("proj-12", ("none", "")),  # a Jira key is upper case
            ("A-1", ("none", "")),  # and has two characters or more before its dash
            ("cafe-12", ("hash", "cafe")),  # lower case is no key: its hex start is a prefix, as `<hash> (known)`
            ("n/a", ("none", "")),
            ("TBD", ("none", "")),
            ("new", ("none", "")),
            ("none", ("none", "")),
            ("", ("none", "")),
            (None, ("none", "")),
            (12, ("none", "")),
        ):
            ref = core.bug_ref(raw)
            self.assertEqual((ref.kind, ref.value), want, raw)
            self.assertEqual(core.given_hash(raw), want[1] if want[0] == "hash" else "", raw)

    def test_a_cases_bug_names_its_references_in_order(self):
        h = "61e2ff0fb387"
        for text, want in (
            ("BUG-2", [("draft", "BUG-2")]),
            (f"see BUG-2, {h}, see BUG-2", [("draft", "BUG-2"), ("hash", h)]),
            (h.upper(), [("hash", h)]),
            ("bug-3", [("draft", "BUG-3")]),
            ("PROJ-12 and BUG-1", [("jira", "PROJ-12"), ("draft", "BUG-1")]),
            ("MY_PROJ-12 and BUG-2", [("jira", "MY_PROJ-12"), ("draft", "BUG-2")]),  # #79: underscore in Jira key
            ("TC-12", []),  # a case's id: a Jira key only when the caller's projects name TC (#231, test_core)
            ("CAFE-12", [("jira", "CAFE-12")]),
            ("BUG-9 | <img src=x>", [("draft", "BUG-9")]),
            ("proj-12", []),
            ("A-1", []),
            ("face, beef, cafe1234", []),  # a hash in free text is 12 characters exactly
            (h + "1", []),
            ("debug-3", []),
            ("n/a", []),
            ("TBD", []),
            ("", []),
            (None, []),
        ):
            self.assertEqual([(r.kind, r.value) for r in core.bug_refs_in(text, ())], want, text)

    def test_no_other_module_spells_a_jira_key(self):
        """One Jira-key rule for what the plugin reads: core.KEY_RE (workspace.KEY_RE is it)."""
        import re

        key = re.compile(r"\[A-Z(?:a-z)?\]\[A-Z(?:a-z)?0-9[^\]]*\](?:[*+]|\{[\d,]*\})\)?-\(?\\d\+")
        lib = Path(core.__file__).parent
        for f in sorted(lib.glob("*.py")):
            # digest: the anonymizer's own mask; bug_ticket: Jira's own key grammar (an underscore) for the one Jira write
            if f.name in ("core.py", "digest.py", "bug_ticket.py"):
                continue
            self.assertIsNone(key.search(f.read_text()), f"{f.name} spells a Jira key: use core.KEY_RE")
