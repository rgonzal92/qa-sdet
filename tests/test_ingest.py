"""Ingest of run files (qa_sdet.ingest): build staleness, and what a run's facts, coverage and locators become."""

import contextlib
import io
import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from support import MemBase, core, run
from support import cli as qa_mem

from qa_sdet import cards, cli, coverage, ingest, memory, run_folder


class Caps(MemBase):
    """What ingest keeps per page: pinned facts always, the newest transitions out of a page."""

    def test_pinned_facts_outlive_the_facts_cap(self):
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": f"pinned {i}"} for i in range(4)]))
        with self.con:
            self.con.execute("UPDATE facts SET pinned=1")
        with mock.patch.object(core, "MAX_FACTS", 3):
            ingest.ingest(self.con, run(facts=[{"kind": "note", "text": f"new {i}"} for i in range(4)]))
        texts = sorted(r[0] for r in self.con.execute("SELECT text FROM facts"))
        self.assertEqual(texts, [f"pinned {i}" for i in range(4)])

    def test_a_page_keeps_its_newest_transitions(self):
        for n, ts in ((0, "2026-01-01T00:00:00Z"), (60, "2026-01-02T00:00:00Z")):
            moves = [{"to": f"/t{i}", "trigger": "link"} for i in range(n, n + 60)]
            ingest.ingest(self.con, run(transitions=moves), ts)
        kept = {r[0] for r in self.con.execute("SELECT to_route FROM transitions WHERE from_route='/form'")}
        self.assertEqual(len(kept), ingest.TRANSITIONS_PER_PAGE)
        self.assertLessEqual({f"/t{i}" for i in range(60, 120)}, kept)

    def test_a_detail_pages_way_in_stays_inside_the_transitions_cap(self):  # found by audit: it went past it
        moves = [{"to": f"/t{i}", "trigger": "link"} for i in range(ingest.TRANSITIONS_PER_PAGE)]
        doc = run(transitions=moves)
        doc["pages"] += [
            {"route": r, "facts": [{"kind": "note", "text": "a row"}]} for r in ("/items/:id", "/orders/:id")
        ]
        ingest.ingest(self.con, doc)
        n = self.con.execute("SELECT count(*) FROM transitions WHERE from_route='/form'").fetchone()[0]
        self.assertEqual(n, ingest.TRANSITIONS_PER_PAGE)

    def test_ignored_signals_never_push_out_an_active_one(self):  # found by audit: the cap counted IGNORED ones
        with self.con:
            self.con.executemany(
                "INSERT INTO signals(page, kind, sig_key, status, last_seen) VALUES('/form', 'console', ?, 'IGNORED', ?)",
                [(f"console: noise {i}", "2026-06-01T00:00:00Z") for i in range(3)],
            )
        f = run_folder.run_file(Path(self.tmp.name) / "qa-out/a", "x")
        f.parent.mkdir(parents=True)
        (f.parent / "console-x.log").write_text("[ERROR] Zone 12 failed to load\n")
        with mock.patch.object(ingest, "SIGNALS_PER_PAGE", 3):
            ingest._store_signals(self.con, {**run(), "target": "/form"}, f, "2026-01-01T00:00:00Z")
        rows = sorted(tuple(x) for x in self.con.execute("SELECT status, sig_key FROM signals"))
        self.assertEqual(rows[0], ("ACTIVE", "console: Zone N failed to load"))
        self.assertEqual([x[0] for x in rows[1:]], ["IGNORED"] * 3)


class SignalBaseline(MemBase):
    """#204: the baseline's last values are the newest run's, its first values the oldest's, whatever order runs are
    ingested in, and each run counts once."""

    def store(self, rid, build, ts):
        f = run_folder.run_file(Path(self.tmp.name) / f"qa-out/{rid}", "x")
        f.parent.mkdir(parents=True, exist_ok=True)
        (f.parent / "requests-x.log").write_text("1. [POST] https://qa.example.com/api/zones => [500] Error\n")
        ingest._store_signals(self.con, {**run(build), "run_id": rid, "target": "/form"}, f, ts)

    def row(self):
        cols = "first_build, last_build, first_run, last_run, seen_runs, first_seen, last_seen"
        return [tuple(r) for r in self.con.execute(f"SELECT {cols} FROM signals")]

    def test_a_run_ingested_late_or_again_moves_the_baseline_only_the_right_way(self):
        b, a = ("B", "2.0", "2026-06-02T00:00:00Z"), ("A", "1.0", "2026-06-01T00:00:00Z")
        self.store(*b)
        self.assertEqual(self.row(), [("2.0", "2.0", "B", "B", 1, b[2], b[2])])
        self.store(*a)  # older, ingested late (a crashed attempt's file dispatch saves)
        self.assertEqual(self.row(), [("1.0", "2.0", "A", "B", 2, a[2], b[2])])
        for again in (b, a):  # teardown writes the logs again: the same run ingested again
            self.store(*again)
            self.assertEqual(self.row(), [("1.0", "2.0", "A", "B", 2, a[2], b[2])])
        self.store("C", "3.0", "2026-06-03T00:00:00Z")
        self.assertEqual(self.row(), [("1.0", "3.0", "A", "C", 3, a[2], "2026-06-03T00:00:00Z")])


class OpenRecord(MemBase):
    """An --open-record run tests the detail page: memory files what it found there, and keeps the list page it
    started on only as the way in (found by audit: a COMPLETED run resolved the list page's open blind spots)."""

    def test_the_detail_page_owns_the_run_and_the_list_page_keeps_its_blind_spots(self):
        with self.con:
            self.con.execute(
                "INSERT INTO blind_spots(page,category,text,build,first_seen,last_seen,last_run) "
                "VALUES('/incidents','safety','delete not tried','1.0','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','old')"
            )
        doc = {
            **run(),
            "target": "/incidents/:id",
            "entry_route": "/incidents",
            "questions": ["Is the severity badge meant to be editable?"],
            "pages": [{"route": "/incidents/4521", "facts": [{"kind": "rule", "text": "Detail shows severity"}]}],
        }
        ingest.ingest(self.con, doc)
        self.assertEqual(self.con.execute("SELECT target FROM runs").fetchone()[0], "/incidents/:id")
        self.assertEqual(self.con.execute("SELECT resolved FROM blind_spots WHERE page='/incidents'").fetchone()[0], 0)
        way = self.con.execute("SELECT from_route FROM transitions WHERE to_route='/incidents/:id'").fetchall()
        self.assertEqual([r[0] for r in way], ["/incidents"])
        pages = {r[0] for r in self.con.execute("SELECT page FROM questions")}
        self.assertEqual(pages, {"/incidents/:id"})


class SpotCheck(MemBase):
    """ADR 0021: a COMPLETED spot-check verified one component of a secondary page, not the page: memory keeps what it
    found there, never marks the page freshly explored or verified, and never resolves its blind spots."""

    def test_a_spot_check_keeps_its_findings_and_leaves_the_page_as_it_was(self):
        first = run("1.0", coverage=[{"target": "Name", "heuristic": "boundary", "result": "pass"}])
        first["not_tested"] = [{"category": "safety", "text": "delete not tried"}]
        ingest.ingest(self.con, first, "2026-01-01T00:00:00Z")
        before = tuple(
            self.con.execute("SELECT build, last_verified, explored FROM pages WHERE route='/form'").fetchone()
        )
        spot = run("2.0", facts=[{"kind": "rule", "text": "Zone picker lists only active zones"}])
        spot["mode"] = "spot-check"
        ingest.ingest(self.con, spot, "2026-02-01T00:00:00Z")
        after = tuple(
            self.con.execute("SELECT build, last_verified, explored FROM pages WHERE route='/form'").fetchone()
        )
        self.assertEqual(after, before)  # gaps still sees the page as verified on 1.0 only
        self.assertEqual(self.con.execute("SELECT resolved FROM blind_spots").fetchone()[0], 0)
        self.assertIn("Zone picker lists only active zones", cards.card(self.con, "/form"))
        fresh = {**run("2.0", facts=[{"kind": "note", "text": "x"}]), "mode": "spot-check", "target": "/zones"}
        fresh["pages"] = [
            {
                "route": "/zones",
                "facts": [{"kind": "note", "text": "Zones list loads"}],
                "coverage": [{"target": "picker", "heuristic": "happy-path", "result": "pass"}],
            }
        ]
        ingest.ingest(self.con, fresh)
        # #132(1): unseen page spot-check must not stamp build=2.0 on pages
        zrow = self.con.execute("SELECT build, last_verified, explored FROM pages WHERE route='/zones'").fetchone()
        self.assertEqual(tuple(zrow), (None, None, None))
        zcard = cards.card(self.con, "/zones")
        self.assertIn("NOTE:", zcard)
        # #131: spot-check coverage must not shrink UNTRIED or populate COVERED
        self.assertEqual(self.con.execute("SELECT count(*) FROM coverage WHERE page='/zones'").fetchone()[0], 0)
        self.assertNotIn("COVERED on build 2.0", zcard)
        self.assertIn("happy-path", zcard.split("UNTRIED: ")[1])

        # #131 on an already-explored page: spot-check coverage does not count as page heuristic coverage
        spot_cov = {
            **run("2.0", coverage=[{"target": "picker", "heuristic": "happy-path", "result": "pass"}]),
            "mode": "spot-check",
        }
        ingest.ingest(self.con, spot_cov, "2026-02-02T00:00:00Z")
        self.assertEqual(
            self.con.execute("SELECT count(*) FROM coverage WHERE page='/form' AND build='2.0'").fetchone()[0], 0
        )
        self.assertIn("happy-path", cards.card(self.con, "/form").split("UNTRIED: ")[1])

    def test_a_heuristic_left_out_is_no_blind_spot(self):  # found by audit: `outside the charter` became a blocker
        doc = run()
        doc["not_tested"] = [
            {"category": "heuristic", "text": "outside the charter"},
            {"category": "needs_setup", "text": "no second tenant"},
        ]
        ingest.ingest(self.con, doc)
        self.assertEqual([r[0] for r in self.con.execute("SELECT category FROM blind_spots")], ["needs_setup"])


class Builds(MemBase):
    """A new build marks old knowledge stale; a plan or an unreadable build never does."""

    def test_new_build_marks_old_knowledge_stale(self):
        ingest.ingest(
            self.con,
            run("1.0", facts=[{"kind": "rule", "text": "old rule"}], locators=[{"name": "Save", "locator": "x"}]),
        )
        ingest.ingest(self.con, run("2.0", facts=[{"kind": "rule", "text": "new rule"}]))
        c = cards.card(self.con, "/form")
        self.assertIn("old rule *", c)
        self.assertNotIn("new rule *", c)
        self.assertNotIn("LOCATORS (fresh)", c)  # a stale locator is no confirmed one: offered to try first
        self.assertIn("LOCATORS (seen on build 1.0; try first — a miss means re-find, not a bug): Save=x", c)
        # coverage from build 1.0 no longer counts
        self.assertIn("boundary", c.split("UNTRIED: ")[1])

    def test_stale_command_resets_coverage_view(self):
        ingest.ingest(self.con, run("1.0", coverage=[{"target": "x", "heuristic": "boundary"}]))
        cli.main(["stale", "2.0"])
        c = cards.card(self.con, "/form")
        self.assertIn("re-verify", c)
        self.assertIn("boundary", c.split("UNTRIED: ")[1])

    def test_a_corrected_build_makes_knowledge_current_again(self):
        ingest.ingest(self.con, run("1.43.0", facts=[{"kind": "rule", "text": "speed max 130"}]))
        cli.main(["stale", "1.44.0"])
        self.assertEqual(self.con.execute("SELECT max(stale) FROM facts").fetchone()[0], 1)
        cli.main(["stale", "1.43.0"])  # corrected: what was verified on 1.43.0 is current again
        self.assertEqual(self.con.execute("SELECT max(stale) FROM facts").fetchone()[0], 0)

    def test_unknown_build_plan_does_not_stale_real_knowledge(self):
        ingest.ingest(
            self.con,
            run("1.0", facts=[{"kind": "rule", "text": "real"}], coverage=[{"target": "x", "heuristic": "boundary"}]),
        )
        ingest.ingest(self.con, run("unknown", facts=[{"kind": "rule", "text": "from ticket"}]))
        c = cards.card(self.con, "/form")
        self.assertIn("build=1.0", c)
        self.assertNotIn("real *", c)
        self.assertIn("boundary(", c)

    def test_unreadable_build_spellings(self):
        ingest.ingest(self.con, run("1.42.0", facts=[{"kind": "rule", "text": "real"}]))
        for b in ["undefined", "unknown (footer .version not found)", "Unknown", "UNKNOWN", "null", "N/A", ""]:
            ingest.ingest(self.con, run(b, coverage=[{"target": "t", "heuristic": "duplicate"}]))
        c = cards.card(self.con, "/form")
        self.assertIn("build=1.42.0", c)
        self.assertNotIn("real *", c)
        self.assertEqual({r[0] for r in self.con.execute("SELECT DISTINCT build FROM coverage")}, {"unknown"})
        self.assertIn("duplicate(", c)  # unknown-build coverage visible (within the week)

    def test_build_whitespace_is_not_a_new_deploy(self):
        ingest.ingest(self.con, run("Build:\n   1.42", facts=[{"kind": "rule", "text": "real"}]))
        ingest.ingest(self.con, run("Build: 1.42", facts=[{"kind": "rule", "text": "other"}]))
        self.assertNotIn("real *", cards.card(self.con, "/form"))
        ingest.ingest(self.con, run("x" * 5000, bugs=[{"route": "/form", "title": "t", "severity": "H" * 500}]))
        self.assertLessEqual(len(core.meta(self.con, "build")), core.MAX_TEXT)
        self.assertLessEqual(len(self.con.execute("SELECT severity FROM bugs").fetchone()[0]), 20)

    def test_a_late_run_of_an_older_build_does_not_roll_back_the_page_or_the_build(self):
        ingest.ingest(self.con, run("1.1", facts=[{"kind": "rule", "text": "fresh"}]), "2026-11-22T10:00:00Z")
        ingest.ingest(self.con, run("1.0", facts=[{"kind": "rule", "text": "old"}]), "2026-11-21T10:00:00Z")
        c = cards.card(self.con, "/form")
        self.assertIn("build=1.1", c)
        self.assertEqual(core.meta(self.con, "build"), "1.1")
        self.assertIn("fresh\n", c + "\n")
        self.assertNotIn("fresh *", c)

    def test_a_run_file_loaded_by_hand_goes_in_as_of_when_it_finished(self):  # found in audit
        """`qa-mem ingest <run.json>` (docs/GUIDE.md) dated the run when it was loaded: yesterday's run on 1.0 rolled
        the build back from today's 2.0 and made a bug fixed since REGRESSED. The hook dates it by the file's mtime."""
        bug = {"route": "/form", "title": "Save 500", "symptom": "save gives 500"}
        f = Path(self.tmp.name) / "run-old.json"
        f.write_text(json.dumps(run("1.0", bugs=[bug])))
        os.utime(f, (time.time() - 86400,) * 2)
        ingest.ingest(self.con, run("2.0", bugs=[bug]), core.now())
        self.con.execute("UPDATE bugs SET status='FIXED', fixed_ts=?", (core.now(),))
        self.con.commit()
        self.assertEqual(qa_mem("ingest", str(f))[0], 0)
        self.assertEqual(core.meta(self.con, "build"), "2.0")
        self.assertEqual(self.con.execute("SELECT build FROM pages WHERE route='/form'").fetchone()[0], "2.0")
        self.assertEqual(self.con.execute("SELECT status FROM bugs").fetchone()[0], "FIXED")

    def test_late_run_of_the_current_build_still_adds_what_it_saw(self):
        ingest.ingest(
            self.con,
            run("2.0", locators=[{"name": "Add", "locator": "getByRole('button', { name: 'Add' })"}]),
            "2026-11-22T10:00:00Z",
        )
        ingest.ingest(
            self.con,
            run(
                "2.0",
                facts=[{"kind": "rule", "text": "code max 6"}],
                locators=[{"name": "Code", "locator": "getByLabel('Code')"}],
            ),
            "2026-11-22T09:00:00Z",
        )
        names = {r[0] for r in self.con.execute("SELECT name FROM locators")}
        self.assertEqual(names, {"Add", "Code"})
        self.assertEqual(self.con.execute("SELECT stale FROM facts WHERE text='code max 6'").fetchone()[0], 0)
        ingest.ingest(self.con, run("1.0", locators=[{"name": "Old", "locator": "#old"}]), "2026-11-21T09:00:00Z")
        self.assertNotIn("Old", {r[0] for r in self.con.execute("SELECT name FROM locators")})  # older build: skipped

    def test_a_late_run_of_an_older_build_does_not_roll_back_states_or_transitions(self):  # found in audit
        tab = lambda s: [{"key": "tab: Scheduled", "kind": "tab", "status": s}]
        link = lambda p: [{"to": "/incidents/1", "trigger": "row click", "sample_path": p, "kind": "detail-row"}]
        ingest.ingest(
            self.con, run("2.0", states=tab("visited"), transitions=link("/incidents/9")), "2026-11-22T10:00:00Z"
        )
        for said in ("visited", "unvisited"):
            ingest.ingest(
                self.con, run("1.0", states=tab(said), transitions=link("/incidents/1")), "2026-11-21T10:00:00Z"
            )
            self.assertEqual(coverage.due_states(self.con, "/form", "2.0"), [])
            self.assertNotIn("tab: Scheduled", cards.card(self.con, "/form"))
        self.assertEqual(
            tuple(self.con.execute("SELECT sample_path, build FROM transitions").fetchone()), ("/incidents/9", "2.0")
        )
        ingest.ingest(self.con, run("2.0", states=tab("unvisited")), "2026-11-23T10:00:00Z")  # newer, same build
        ingest.ingest(self.con, run("3.0", states=tab("unvisited")), "2026-11-24T10:00:00Z")  # newer build: due
        ingest.ingest(self.con, run("3.0", states=tab("visited")), "2026-11-23T12:00:00Z")  # late, its build: visited
        self.assertEqual(coverage.due_states(self.con, "/form", "3.0"), [])

    def test_a_late_run_fills_in_what_the_newer_one_left_out_of_a_state_or_transition(self):
        """A late run file rolls nothing back, and still adds what is new: the sample path and the trigger the newer
        run didn't name (the card's ENTRY line and its states' openers), never over what the newer run named."""
        tab = lambda t: [{"key": "tab: History", "status": "unvisited", **({"trigger": t} if t else {})}]
        link = lambda p: [{"to": "/items/:id", "trigger": "row click", **({"sample_path": p} if p else {})}]
        ingest.ingest(self.con, run("2.0", states=tab(None), transitions=link(None)), "2026-11-22T10:00:00Z")
        ingest.ingest(
            self.con, run("1.0", states=tab("History"), transitions=link("/items/12")), "2026-11-21T10:00:00Z"
        )
        self.assertEqual(
            tuple(self.con.execute("SELECT sample_path, build, ts FROM transitions").fetchone()),
            ("/items/12", "2.0", "2026-11-22T10:00:00Z"),
        )
        self.assertEqual(
            tuple(self.con.execute("SELECT trigger, build, ts FROM page_states").fetchone()),
            ("History", "2.0", "2026-11-22T10:00:00Z"),
        )
        ingest.ingest(self.con, run("1.0", states=tab("Old"), transitions=link("/items/1")), "2026-11-20T10:00:00Z")
        self.assertEqual(self.con.execute("SELECT sample_path FROM transitions").fetchone()[0], "/items/12")
        self.assertEqual(self.con.execute("SELECT trigger FROM page_states").fetchone()[0], "History")

    def test_a_plan_does_not_refresh_a_stale_fact(self):
        ingest.ingest(self.con, run("1.0", facts=[{"kind": "rule", "text": "r"}]), "2026-11-20T10:00:00Z")
        ingest.ingest(self.con, run("1.1"), "2026-11-21T10:00:00Z")  # r now stale
        ingest.ingest(self.con, run("unknown", facts=[{"kind": "rule", "text": "r"}]), "2026-11-22T10:00:00Z")
        self.assertEqual(self.con.execute("SELECT stale, build FROM facts").fetchone()[:], (1, "1.0"))

    def test_coverage_of_an_unreadable_build_expires_after_a_week(self):
        ingest.ingest(self.con, run("unknown", coverage=[{"target": "t", "heuristic": "duplicate"}]))
        self.assertIn("duplicate(", cards.card(self.con, "/form"))
        ingest.ingest(
            self.con, run("unknown", coverage=[{"target": "t", "heuristic": "boundary"}]), "2020-01-01T00:00:00Z"
        )
        self.assertNotIn("boundary(", cards.card(self.con, "/form"))

    def test_locators_of_an_unreadable_build_expire_after_a_week(self):  # as its coverage: a later deploy may drop them
        ingest.ingest(self.con, run("unknown", locators=[{"name": "Old", "locator": "#old"}]), "2020-01-01T00:00:00Z")
        ingest.ingest(self.con, run("unknown", locators=[{"name": "New", "locator": "#new"}]))
        self.assertIn("LOCATORS (fresh): New=#new\n", cards.card(self.con, "/form") + "\n")
        ingest.ingest(
            self.con,
            {
                "run_id": "k",
                "build": "1.0",
                "pages": [{"route": "/map", "locators": [{"name": "Layer", "locator": "#layer"}]}],
            },
            "2020-01-01T00:00:00Z",
        )
        self.assertIn("LOCATORS (fresh): Layer=#layer", cards.card(self.con, "/map"))  # a read build: no age limit

    def test_the_cards_locators_are_listed_once_and_frame_safe_ones_first(self):
        """An app shell loads its pages in an iframe: a locator saved without the frame in front fails as given, and the
        same locator saved under three names took three of the card's 20 places."""
        frame = "locator('iframe[name=\"module\"]').contentFrame()."
        locs = lambda *pairs: [{"name": n, "locator": v} for n, v in pairs]
        ingest.ingest(
            self.con, run("1.0", locators=locs(("Save", f"{frame}getByTestId('save')"))), "2026-11-20T10:00:00Z"
        )
        newer = locs(
            ("Save button", "getByTestId('save')"),
            ("Save btn", "getByTestId('save')"),
            ("Save (toolbar)", "getByTestId('save')"),
            ("Name field", "getByLabel('Name')"),
        )
        ingest.ingest(self.con, run("1.0", locators=newer), "2026-11-21T10:00:00Z")
        line = next(x for x in cards.card(self.con, "/form").splitlines() if x.startswith("LOCATORS (fresh)"))
        self.assertEqual(line.count("getByTestId('save')"), 1)  # the framed one: its frameless twins went at ingest
        self.assertLess(line.index(frame), line.index("Name field"))  # the one that works as given comes first
        card = cards.card(self.con, "/form")
        self.assertIn(f"FRAME: this page loads in a frame: put `{frame}` in front of a locator that lacks it", card)

    def test_a_frame_spelled_two_ways_is_one_locator_and_no_code_hint(self):
        """A crawl names the frame by its place among the shown ones, `generate-locator` by its id: the card listed the
        element once for each, and once more under FROM CODE."""
        shown, named = "locator('iframe:visible').nth(0).contentFrame().", "locator('#module').contentFrame()."
        locs = lambda *pairs: [{"name": n, "locator": v} for n, v in pairs]
        crawled = locs(("Save", f"{shown}getByTestId('save')"), ("Msg", f"{shown}locator('#msg')"))
        ingest.ingest(self.con, run("1.0", locators=crawled), "2026-11-20T10:00:00Z")
        ingest.ingest(
            self.con, run("1.0", locators=locs(("Save button", f"{named}getByTestId('save')"))), "2026-11-21T10:00:00Z"
        )
        with self.con:
            for label, value in (("Save", "getByTestId('save')"), ("Msg", "#msg"), ("Name", "getByLabel('Name')")):
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    ("/form", "locator", label, value, "src/F.jsx:1", "/repo", "frontend", core.now(), "src/F.jsx"),
                )
        card = cards.card(self.con, "/form")
        self.assertEqual(card.count("getByTestId('save')"), 1)
        self.assertIn(f"Save button={named}getByTestId('save')", card)  # the newest spelling
        self.assertEqual(card.count("#msg"), 1)
        self.assertIn("- locators to try: Name=getByLabel('Name')\n", card + "\n")  # the one no run has confirmed

    def test_a_page_without_a_framed_locator_borrows_the_frame_of_the_other_pages(self):
        """Found live: an app shell draws every page in one iframe, and the card of a page whose locators were all
        saved without it had no FRAME line, so the explorer acted by refs (21 `find` calls in one run)."""
        frame, widget = "locator('#module').contentFrame().", "locator('#chat').contentFrame()."
        page = lambda route, *pairs: {"route": route, "locators": [{"name": n, "locator": v} for n, v in pairs]}
        save = lambda rid, build, *pages: ingest.ingest(self.con, {"run_id": rid, "build": build, "pages": list(pages)})
        hint = (
            "FRAME: no locator of this page names a frame yet; {} in one: try `{}` in front of a locator that lacks "
            "it (a FROM CODE one too)"
        )
        save("a", "1.0", page("/map", ("Layer", "#layer")))
        self.assertNotIn("FRAME:", cards.card(self.con, "/map"))  # no page names a frame: nothing to say
        self.assertNotIn("FRAME:", cards.card(self.con, "/never-seen"))
        save(
            "b",
            "1.0",
            page("/zones", ("Save", f"{frame}getByTestId('save')")),
            page("/alarms", ("Ack", f"{frame}getByTestId('ack')")),
            page("/help", ("Send", f"{widget}getByTestId('send')")),
        )
        most = hint.format("2 other pages load", frame)  # the frame of most pages, not the help widget's
        self.assertIn(most, cards.card(self.con, "/map").splitlines())
        self.assertIn(most, cards.card(self.con, "/never-seen").splitlines())  # a first visit starts with it too
        own = cards.card(self.con, "/alarms")
        self.assertIn(f"FRAME: this page loads in a frame: put `{frame}` in front", own)  # its own: no borrowing
        self.assertNotIn("other page", own)
        save("c", "2.0", page("/zones"), page("/alarms"))  # a new build: no framed locator confirmed on 2.0 yet (#141)
        self.assertIn(
            f"FRAME: no locator confirmed on this build names a frame; the newest that does (build 1.0) sat in one: "
            f"try `{widget}` in front of a locator that lacks it (a FROM CODE one too)",
            cards.card(self.con, "/map").splitlines(),
        )
        save("d", "2.0", page("/help", ("Send", f"{widget}getByTestId('send')")))  # confirmed on 2.0: counts again
        self.assertIn(hint.format("1 other page loads", widget), cards.card(self.con, "/map").splitlines())

    def test_a_page_whose_earlier_locators_name_a_frame_says_so_after_a_deploy(self):
        """Found live: after a deploy the card listed 40 of the page's framed locators as seen on the last build, and
        the FRAME line under them said no locator of this page names a frame yet."""
        frame = "locator('#module').contentFrame()."
        page = lambda route, *pairs: {"route": route, "locators": [{"name": n, "locator": v} for n, v in pairs]}
        save = lambda rid, build, *pages: ingest.ingest(self.con, {"run_id": rid, "build": build, "pages": list(pages)})
        save("a", "1.0", page("/map", ("Layer", f"{frame}getByTestId('layer')")))
        save("b", "2.0", page("/zones", ("Save", f"{frame}getByTestId('save')")),
             page("/alarms", ("Ack", f"{frame}getByTestId('ack')")))  # fmt: skip
        lines = cards.card(self.con, "/map").splitlines()
        self.assertTrue(any(x.startswith("LOCATORS (seen on build 1.0") and frame in x for x in lines))
        self.assertIn(
            f"FRAME: this page loaded in a frame when last seen (build 1.0): try `{frame}` in front of a locator "
            "that lacks it (a FROM CODE one too)",
            lines,
        )

    def test_a_page_whose_framed_locators_sit_in_a_second_frame_gets_the_apps_frame_first(self):
        """Found live: a page of an app shell opened a panel in a second iframe, a run saved the panel's locators with
        that frame, and the card said to put the panel's frame in front of the page's other locators, which sit in
        the frame every page loads in: none of them matched."""
        frame, panel = "locator('#module').contentFrame().", "locator('#panel').contentFrame()."
        page = lambda route, *pairs: {"route": route, "locators": [{"name": n, "locator": v} for n, v in pairs]}
        save = lambda rid, *pages: ingest.ingest(self.con, {"run_id": rid, "build": "1.0", "pages": list(pages)})
        line = lambda route: next(x for x in cards.card(self.con, route).splitlines() if x.startswith("FRAME:"))
        own = "FRAME: this page loads in a frame: put `{}` in front of a locator that lacks it (a FROM CODE one too)"
        billing = "locator('#billing').contentFrame()."
        save(
            "a",
            page("/billing", ("Pay", f"{billing}getByTestId('pay')")),
            page("/users", ("Add", "locator('#users').contentFrame().getByTestId('add')")),
        )
        self.assertEqual(line("/billing"), own.format(billing))  # no frame is the app's: the page's own stands
        save(
            "b",
            page("/zones", ("Save", f"{frame}getByTestId('save')")),
            page("/alarms", ("Ack", f"{frame}getByTestId('ack')")),
            page("/signals", ("Detail", "getByTestId('detail')"), ("Variant", f"{panel}getByTestId('variant')")),
        )
        self.assertEqual(
            line("/signals"),
            f"FRAME: 2 other pages load in a frame: try `{frame}` in front of a locator that lacks it (a FROM CODE one "
            f"too); only if that matches nothing, `{panel}`, which locators of this page name",
        )
        save("c", page("/signals", ("Tab", f"{frame}getByText('Configuration')")))
        self.assertEqual(line("/signals"), own.format(frame))  # a locator of its own names the app's frame: no guess

    def test_a_locator_saved_by_its_frames_id_replaces_the_one_saved_by_the_frames_place(self):
        """Found live: 243 locators stayed saved by the frame's place after the crawl learned the frame's id, 54 of
        them beside the same locator saved by the id under another name. The place form matches nothing while a
        second frame shows; the id form replaces it, whichever came first."""
        place, by_id = "locator('iframe:visible').nth(0).contentFrame().", "locator('#module').contentFrame()."
        named = lambda *pairs: [{"name": n, "locator": v} for n, v in pairs]
        old = named(("Save (crawl)", f"{place}getByTestId('save')"), ("Msg", f"{place}locator('#msg')"))
        ingest.ingest(self.con, run(locators=old), "2026-11-20T10:00:00Z")
        new = named(("Save", f"{by_id}getByTestId('save')"), ("Other", f"{by_id}getByTestId('other')"))
        ingest.ingest(self.con, run(locators=new), "2026-11-21T10:00:00Z")
        saved = dict(self.con.execute("SELECT name, locator FROM locators WHERE page='/form'"))
        self.assertEqual(sorted(saved), ["Msg", "Other", "Save"])  # Msg has no twin by id yet: it stays
        self.assertEqual(saved["Save"], f"{by_id}getByTestId('save')")
        ingest.ingest(self.con, run(locators=old[:1]), "2026-11-22T10:00:00Z")  # a later run with the place form
        saved = dict(self.con.execute("SELECT name, locator FROM locators WHERE page='/form'"))
        self.assertNotIn("Save (crawl)", saved)  # the id form is known: the place form is not kept beside it

    def test_the_frames_id_replaces_the_frames_place_across_a_shell_page_and_its_module_page(self):
        """Found live: of 54 such pairs only 23 went: an older crawl had saved the place form under the module's own
        path, and the id form now arrives under the shell route that shows it."""
        place, by_id = "locator('iframe:visible').nth(0).contentFrame().", "locator('#module').contentFrame()."
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "/shell/form",
                    "route",
                    "Form",
                    "module f at /form",
                    "menu.json:1",
                    "/repo",
                    "frontend",
                    "t",
                    "menu.json",
                ),
            )
        old = [{"name": "Save (crawl)", "locator": f"{place}getByTestId('save')"}]
        ingest.ingest(self.con, run(locators=old), "2026-11-20T10:00:00Z")  # under /form, the module's path
        new = {"route": "/shell/form", "locators": [{"name": "Save", "locator": f"{by_id}getByTestId('save')"}]}
        ingest.ingest(self.con, {"run_id": "r9", "build": "1.0", "pages": [new]}, "2026-11-21T10:00:00Z")
        left = [tuple(r) for r in self.con.execute("SELECT page, name FROM locators ORDER BY page")]
        self.assertEqual(left, [("/shell/form", "Save")])

    def test_a_locator_saved_with_its_frame_replaces_the_one_saved_without(self):
        """Found live: a crawl saved 124 locators behind their frame beside the same ones an earlier run had saved
        without it under other names. Both stayed fresh, and the one without matches nothing as written."""
        frame = "locator('iframe:visible').nth(0).contentFrame()."
        named = lambda *pairs: [{"name": n, "locator": v} for n, v in pairs]
        ingest.ingest(
            self.con,
            run(
                locators=named(
                    ("Ack all (not History)", "getByTestId('ack-all')"),
                    ("Ack all, page object", "this.page.getByTestId('ack-all')"),
                    ("Message", "#msg"),
                    ("Other", "getByTestId('other')"),
                    ("A class, not the tag", "div.msg"),
                )
            ),
        )
        ingest.ingest(
            self.con,
            run(
                locators=named(
                    ("Ack all", f"{frame}getByTestId('ack-all')"),
                    ("Msg", f"{frame}locator('#msg')"),
                    ("Tag", f"{frame}locator('msg')"),
                )
            ),
        )
        names = {n for (n,) in self.con.execute("SELECT name FROM locators WHERE page='/form'")}
        self.assertEqual(names, {"Ack all", "Msg", "Tag", "Other", "A class, not the tag"})

    def test_the_card_says_how_to_reach_the_locators_it_has_no_room_for(self):
        many = [{"name": f"Row {n}", "locator": f"getByTestId('row-{n}')"} for n in range(25)]
        ingest.ingest(self.con, run("1.0", locators=many))
        line = next(x for x in cards.card(self.con, "/form").splitlines() if x.startswith("LOCATORS (fresh)"))
        self.assertIn("(+5 more verified: `find '<name>'` gives a ref)", line)
        self.assertNotIn("snapshot", line)

    def test_plan_does_not_mark_verified(self):
        ingest.ingest(self.con, {"run_id": "p", "build": "unknown", "pages": [{"route": "/new"}]})
        self.assertIn("verified=never", cards.card(self.con, "/new"))

    def test_unknown_build_page_keeps_its_card(self):
        ingest.ingest(self.con, {"run_id": "a", "build": "1.42.0", "pages": [{"route": "/incidents"}]})
        ingest.ingest(
            self.con,
            {
                "run_id": "b",
                "build": "unknown",
                "pages": [
                    {
                        "route": "/map",
                        "facts": [{"kind": "rule", "text": "layers switch"}],
                        "locators": [{"name": "Layer", "locator": "getByLabel('Layer')"}],
                    }
                ],
            },
        )
        c = cards.card(self.con, "/map")
        self.assertIn("LOCATORS (fresh): Layer=getByLabel('Layer')", c)
        self.assertIn("- [rule] layers switch\n", c + "\n")  # not marked stale
        # found live: "this page's build was never readable" on a page a plan had listed and no run had opened
        self.assertIn(
            "NOTE: no run verified this page on a build it could read; its knowledge may predate build 1.42.0.", c
        )


class Facts(MemBase):
    """What a run's facts, coverage and locators become."""

    def test_coverage_results_normalised(self):
        cov = [
            {"target": "t", "heuristic": h, "result": r}
            for h, r in [
                ("boundary", "BLOCKED"),
                ("duplicate", "blocked (needs --faults)"),
                ("empty-null", "NOT_RUN"),
                ("keyboard-a11y", "skipped"),
                ("happy-path", "PASS"),
                ("invalid-format", "Failed"),
            ]
        ]
        ingest.ingest(self.con, run(coverage=cov))
        untried = cards.card(self.con, "/form").split("UNTRIED: ")[1].splitlines()[0]
        for h in ("boundary", "duplicate", "empty-null", "keyboard-a11y"):
            self.assertIn(h, untried)
        for h in ("happy-path", "invalid-format"):
            self.assertNotIn(h, untried)
        self.assertEqual({r[0] for r in self.con.execute("SELECT result FROM coverage")}, {"pass", "fail", "blocked"})

    def test_heuristic_ids_normalised(self):
        ingest.ingest(
            self.con,
            run(coverage=[{"target": "x", "heuristic": "Boundary"}, {"target": "y", "heuristic": "Traffic time zone"}]),
        )
        c = cards.card(self.con, "/form")
        self.assertIn("other:traffic-time-zone", c)
        self.assertNotIn("boundary", c.split("UNTRIED: ")[1].splitlines()[0])

    def test_blocked_stays_untried_and_paraphrased_facts_collapse(self):
        ingest.ingest(
            self.con,
            run(
                coverage=[{"target": "api", "heuristic": "error-handling", "result": "blocked"}],
                facts=[{"kind": "rule", "text": "ID, Road and Type buttons sort ascending"}],
            ),
            "2026-11-22T10:00:00Z",
        )
        ingest.ingest(
            self.con,
            run(facts=[{"kind": "rule", "text": "ID, Road and Type header buttons sort ascending"}]),
            "2026-11-22T11:00:00Z",
        )
        c = cards.card(self.con, "/form")
        self.assertIn("error-handling", c.split("UNTRIED")[1])
        self.assertIn("header buttons", c)
        self.assertEqual(c.count("sort ascending"), 1)

    def test_distinct_rules_not_collapsed(self):
        facts = [
            "Name field is required",
            "Email field is required",
            "Start date must be before end date",
            "Start time must be before end time",
            "Speed limit must be between 0 and 130 km/h",
            "Speed limit must be between 0 and 120 km/h",
        ]
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": t} for t in facts]))
        c = cards.card(self.con, "/form")
        for t in facts:
            self.assertIn(t, c)

    def both_shown(self, twins):
        said = [t for rule, swap in twins for t in (rule, rule.replace(*swap))]
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": t} for t in said]))
        c = cards.card(self.con, "/form")
        for t in said:
            self.assertIn(f"- [rule] {t}\n", c)

    def test_long_rules_that_differ_in_one_word_are_two_rules(self):  # the card showed one of each pair
        self.both_shown(
            [
                ("The Name field is required before the user can submit the form", ("Name", "Email")),
                ("Admins can delete a zone that has no active closures", ("no active", "active")),
                ("Viewers can't save the form changes on this page", ("can't", "can")),
                ("The list is sorted by date when the page first loads", ("is sorted", "is not sorted")),
                ("Drafts are deleted after thirty days without any change", ("are deleted", "are never deleted")),
                ("Managers can approve a closure request from their own region", ("Managers", "Only managers")),
                ("Admin users can open the audit log of every other user", ("Admin users", "Non-admin users")),
            ]
        )

    def test_a_condition_added_to_a_long_rule_makes_another_rule(self):
        self.both_shown(
            [
                ("A manager can close an incident that has open tasks", ("open tasks", "open tasks without approval")),
                ("Every user can see the closures of every region on the map", ("the map", "the map except drafts")),
                (
                    "An editor can change the end date of a closure that has started",
                    ("started", "started unless locked"),
                ),
            ]
        )

    def test_an_observation_that_says_the_opposite_does_not_hide_the_tickets_rule(self):
        rule = "The Save button is disabled for users with the viewer role"
        facts = lambda: [x for x in cards.card(self.con, "/form").splitlines() if x.startswith("- [rule]")]
        tell = lambda text, hour, **f: ingest.ingest(
            self.con, run(facts=[{"kind": "rule", "text": text, **f}]), f"2026-11-22T{hour}:00:00Z"
        )
        tell(rule, 10, source="PROJ-1")
        opposite = rule.replace("disabled", "enabled")
        tell(opposite, 11)
        self.assertEqual(facts(), [f"- [rule] {opposite}", f"- [rule] {rule} (from PROJ-1)"])
        restated = rule.replace("is disabled", "is always disabled")
        tell(restated, 12)
        self.assertEqual(facts(), [f"- [rule] {restated}", f"- [rule] {opposite}"])  # a restatement still stands in

    def test_ticket_fact_becomes_observed(self):
        ingest.ingest(
            self.con, run("unknown", facts=[{"kind": "rule", "text": "End date after start", "source": "PROJ-1"}])
        )
        self.assertIn("(from PROJ-1)", cards.card(self.con, "/form"))
        ingest.ingest(
            self.con, run("1.0", facts=[{"kind": "rule", "text": "End date after start", "source": "observed"}])
        )
        self.assertNotIn("(from PROJ-1)", cards.card(self.con, "/form"))
        ingest.ingest(
            self.con, run("unknown", facts=[{"kind": "rule", "text": "x", "source": "PROJ-2"}])
        )  # unverified stays 'from'
        self.assertIn("(from PROJ-2)", cards.card(self.con, "/form"))

    def test_size_caps(self):
        core.MAX_FACTS = 5
        try:
            for n in range(8):
                ingest.ingest(
                    self.con,
                    run(facts=[{"kind": "note", "text": f"fact number {n} " + "w" * n}]),
                    f"2026-11-22T10:0{n}:00Z",
                )
            texts = [r[0] for r in self.con.execute("SELECT text FROM facts")]
            self.assertEqual(len(texts), 5)
            self.assertTrue(any("fact number 7" in t for t in texts))
            self.assertEqual(self.con.execute("SELECT count(*) FROM facts_fts").fetchone()[0], 5)
        finally:
            core.MAX_FACTS = 100

    def test_bad_shapes_rejected(self):
        for bad in (
            [],
            {"run_id": "x", "build": "1", "pages": {"route": "/a"}},
            {"run_id": "x", "build": "1", "bugs": ["oops"]},
            {"build": "1"},
            {"run_id": "   ", "build": "1"},
            {"run_id": "x", "pages": {}},
            {"run_id": "x", "bugs": ""},
            {"run_id": "x", "cases": False},
            {"run_id": "x", "env": []},
            {"run_id": "x", "questions": {}},
            {"run_id": "x", "not_tested": ""},
            {"run_id": "x", "changes": "created a zone"},  # what the run changed in the app: one line each
            {"run_id": "x", "changes": [{"created": "zone"}]},
            {"run_id": "x", "changes": [7]},
            {"run_id": "x", "bugs": [{"route": "http://[x", "title": "bad"}]},
            {"run_id": "x", "bugs": [{"route": "/a", "title": "   "}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "annotated": "false"}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "prior": "true"}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "evidence": "evidence/TC-1.png"}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "evidence": [123]}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "evidence_error": ["bad"]}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "evidence_annotated": ["bad"]}]},
            {"run_id": "x", "cases": [{"id": "TC-1", "status": "PASS", "evidence_annotated": {"a.png": "false"}}]},
            {"run_id": "x", "bugs": [{"route": "/a", "title": "b", "evidence_annotated": {"a.png": 0}}]},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                ingest.ingest(self.con, bad)

    def test_round1_memory_and_core_fixes(self):
        # 1. cap/norm/short preserve numeric 0; norm preserves non-ASCII
        self.assertEqual((core.cap(0), core.norm(0), core.short(0, 10)), ("0", "0", "0"))
        self.assertNotEqual(core.bug_hash("/a", "日本語エラー"), core.bug_hash("/a", "한국어오류"))
        self.assertEqual(core.norm("Erreur: échec"), "erreur échec")
        # 2. whitespace symptom falls back to title (distinct bugs don't collide)
        ingest.ingest(
            self.con,
            {
                "run_id": "b1",
                "build": "1.0",
                "bugs": [
                    {"route": "/a", "title": "Bug A", "symptom": "   "},
                    {"route": "/a", "title": "Bug B", "symptom": "   "},
                ],
            },
        )
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 2)
        # 3. unknown-build plan does not overwrite/un-stale verified locators or store blank locators/heuristics
        ingest.ingest(
            self.con,
            {
                "run_id": "r1",
                "build": "1.0",
                "pages": [{"route": "/loc", "locators": [{"name": "Save", "locator": "#old"}]}],
            },
            "2026-01-01T00:00:00Z",
        )
        ingest.ingest(self.con, {"run_id": "r2", "build": "2.0", "pages": [{"route": "/loc"}]}, "2026-01-02T00:00:00Z")
        ingest.ingest(
            self.con,
            {
                "run_id": "p1",
                "build": "unknown",
                "pages": [
                    {
                        "route": "/loc",
                        "locators": [{"name": "Save", "locator": "#guess"}, {"name": "  ", "locator": "  "}],
                        "coverage": [{"target": "t", "heuristic": "   ", "result": "pass"}],
                    }
                ],
            },
            "2026-01-03T00:00:00Z",
        )
        rows = [dict(r) for r in self.con.execute("SELECT name, locator, build, stale FROM locators WHERE page='/loc'")]
        self.assertEqual(rows, [{"name": "Save", "locator": "#old", "build": "1.0", "stale": 1}])
        self.assertEqual(self.con.execute("SELECT count(*) FROM coverage WHERE page='/loc'").fetchone()[0], 0)
        # 4. fact dedup keeps numbers with attached units distinct
        ingest.ingest(
            self.con,
            {
                "run_id": "u1",
                "build": "2.0",
                "pages": [
                    {
                        "route": "/units",
                        "facts": [
                            {"kind": "rule", "text": "Speed limit must be between 0 and 130km/h"},
                            {"kind": "rule", "text": "Speed limit must be between 0 and 120km/h"},
                        ],
                    }
                ],
            },
        )
        cu = cards.card(self.con, "/units")
        self.assertIn("130km/h", cu)
        self.assertIn("120km/h", cu)
        # 5. search multi-word negation excludes only the phrase, not individual words
        ingest.ingest(
            self.con,
            {
                "run_id": "s1",
                "build": "2.0",
                "pages": [
                    {
                        "route": "/s",
                        "facts": [
                            {"kind": "note", "text": "speed chart loads slowly"},
                            {"kind": "rule", "text": "speed-limit max 130"},
                            {"kind": "api", "text": "GET /api/incidents returns 500"},
                            {"kind": "api", "text": "GET /api/zones returns 500"},
                        ],
                    }
                ],
            },
        )
        self.assertIn("speed chart", memory.search(self.con, "speed -speed-limit"))
        self.assertNotIn("speed-limit", memory.search(self.con, "speed -speed-limit"))
        self.assertIn("/api/incidents", memory.search(self.con, "500 -/api/zones"))
        self.assertNotIn("/api/zones", memory.search(self.con, "500 -/api/zones"))
        # 6. MAX_RUNS pruning leaves no orphan sightings
        orig_max = core.MAX_RUNS
        core.MAX_RUNS = 2
        try:
            ingest.ingest(self.con, {"run_id": "m2", "build": "2.0", "bugs": []}, "2026-12-02T00:00:00Z")
            ingest.ingest(self.con, {"run_id": "m3", "build": "2.0", "bugs": []}, "2026-12-03T00:00:00Z")
            ingest.ingest(
                self.con,
                {"run_id": "m1", "build": "2.0", "bugs": [{"route": "/m", "title": "old"}]},
                "2026-01-01T00:00:00Z",
                src="f1",
            )
            orphans = self.con.execute(
                "SELECT count(*) FROM sightings WHERE run_id NOT IN (SELECT id FROM runs)"
            ).fetchone()[0]
            self.assertEqual(orphans, 0)
        finally:
            core.MAX_RUNS = orig_max
        # 7. QA_MEM_DB expands ~ and empty QA_SDET_DATA / QA_SDET_CONFIG do not resolve to '.'
        with mock.patch.dict(os.environ, QA_MEM_DB="~/custom.db"):
            self.assertFalse(str(core.db_path()).startswith("~"))


class RunStatusWords(MemBase):
    """A run status with words after it (`BLOCKED (sign-in expired)`) is read by its first word, as the stop check,
    next-action and the verdict read it: a blocked page stays never explored, a finished run resolves blind spots."""

    def test_a_blocked_run_with_its_reason_explores_nothing(self):
        for i, status in enumerate(("BLOCKED", "BLOCKED (sign-in expired)")):
            r = run("unknown")
            r.update(target=f"/p{i}", status=status, block_scope="session", pages=[{"route": f"/p{i}"}])
            r["not_tested"] = [{"category": "not_reached", "text": "session expired"}]
            ingest.ingest(self.con, r, "2026-11-30T10:00:00Z")
            self.assertIsNone(self.con.execute("SELECT explored FROM pages WHERE route=?", (f"/p{i}",)).fetchone()[0])
        self.assertEqual(self.con.execute("SELECT count(*) FROM blind_spots").fetchone()[0], 0)

    def test_a_completed_run_with_its_reason_resolves_what_it_no_longer_defers(self):
        r1 = run("1.0")
        r1.update(status="INCOMPLETE", not_tested=[{"category": "needs_setup", "text": "needs a second account"}])
        ingest.ingest(self.con, r1, "2026-11-30T10:00:00Z")
        ingest.ingest(self.con, {**run("1.0"), "status": "COMPLETED (saturated)"}, "2026-11-30T11:00:00Z")
        self.assertEqual(self.con.execute("SELECT resolved FROM blind_spots").fetchone()[0], 1)


class Sections(MemBase):
    """#28, ADR 0015: a section of an app that keeps its URL is its own page under its made-up route; the host page's
    rows stay its own."""

    HOST, SECTION = "/workspace", "/workspace#/section/group-a/items/2"

    def setUp(self):
        super().setUp()
        self.config(sectionHosts=[self.HOST])

    def visit(self, route, fact, locator, **page):
        r = run("1.0", facts=[{"kind": "rule", "text": fact}], locators=[{"name": fact, "locator": locator}], **page)
        r.update(target=route, pages=[{**r["pages"][0], "route": route, "name": None}])
        ingest.ingest(self.con, r, "2026-12-04T10:00:00Z")

    def test_a_run_on_a_section_route_is_the_sections_page(self):
        other = "/workspace#/section/group-a/items/3"
        self.visit(self.HOST, "the workspace lists groups", "getByRole('tree')", transitions=[{"to": other}])
        self.visit(self.SECTION, "item 2 size is 1-100", "getByLabel('Size')")
        host, section = cards.card(self.con, self.HOST), cards.card(self.con, self.SECTION)
        self.assertIn(f"PAGE {self.SECTION} ", section)
        self.assertIn("item 2 size is 1-100", section)
        self.assertIn("getByLabel('Size')", section)
        self.assertNotIn("the workspace lists groups", section)
        self.assertIn(f"PAGE {self.HOST} ", host)
        self.assertNotIn("item 2 size", host)
        self.assertNotIn("getByLabel('Size')", host)
        self.assertIn("NO CARD", cards.card(self.con, "/workspace#/section/group-a/items/4"))
        from qa_sdet import gaps  # a section no run explored counts like any page

        line = next(x for x in gaps.gaps(self.con).splitlines() if x.startswith(f"- {other} "))
        self.assertIn("never explored", line)

    def test_a_sections_locator_the_code_map_places_on_its_host_stays_on_the_section(self):
        """A section's code is its host page's: the code map names its fields there. A run on the section that also
        visited the host keeps them on the section (locators.owned moves a locator to the one other page the code map
        places it on)."""
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (self.HOST, "locator", "Size", "getByLabel('Size')", "src/Item.tsx:3", "/repo", "frontend", "t", "src/Item.tsx"),
            )  # fmt: skip
        self.visit(self.SECTION, "item 2 size is 1-100", "getByLabel('Size')", transitions=[{"to": self.HOST}])
        pages = dict(self.con.execute("SELECT name, page FROM locators").fetchall())
        self.assertEqual(pages, {"item 2 size is 1-100": self.SECTION})


class TenantScope(MemBase):
    """#29, ADR 0016: a run's `env.tenant` is the tenant it ran on; a fact the explorer marks `"scope": "tenant"` holds
    for that tenant only, an unmarked one for every tenant. Memory keeps the newest run's tenant as the last tenant."""

    def visit(self, facts, tenant=None, ts="2026-12-04T10:00:00Z"):
        r = run("1.0", facts=facts)
        if tenant is not None:
            r["env"] = {"url": "https://qa.example.com/form", "tenant": tenant}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ingest.ingest(self.con, r, ts)
        return err.getvalue()

    def scopes(self):
        return {r["text"]: r["scope"] for r in self.con.execute("SELECT text, scope FROM facts")}

    def test_a_marked_fact_gets_the_runs_tenant_and_an_unmarked_one_none(self):
        said = self.visit(
            [{"kind": "rule", "text": "Limit is 5", "scope": "tenant"}, {"kind": "rule", "text": "Name is required"}],
            tenant=" Tenant  A ",
        )
        self.assertEqual(said, "")
        self.assertEqual(self.scopes(), {"Limit is 5": "Tenant A", "Name is required": None})
        self.assertEqual(core.meta(self.con, "tenant"), "Tenant A")

    def test_a_marked_fact_without_a_tenant_holds_for_every_tenant_with_a_warning(self):
        said = self.visit([{"kind": "rule", "text": "Limit is 5", "scope": "tenant"}])
        self.assertEqual(self.scopes(), {"Limit is 5": None})
        self.assertIn('1 fact marked "scope": "tenant"', said)
        self.assertIn("no env.tenant", said)
        self.assertIsNone(core.meta(self.con, "tenant"))

    def test_the_same_text_on_two_tenants_is_two_facts(self):
        fact = {"kind": "rule", "text": "Limit is 5", "scope": "tenant"}
        self.visit([fact], tenant="Tenant A")
        self.visit([fact], tenant="Tenant B", ts="2026-12-04T11:00:00Z")
        self.visit([{"kind": "rule", "text": "Limit is 5"}], ts="2026-12-04T12:00:00Z")
        rows = self.con.execute("SELECT scope FROM facts ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], ["Tenant A", "Tenant B", None])

    def test_the_last_tenant_is_the_newest_runs(self):
        self.visit([], tenant="Tenant A", ts="2026-12-04T10:00:00Z")
        self.visit([], tenant="Tenant B", ts="2026-12-04T09:00:00Z")  # ingested late: an older run
        self.assertEqual(core.meta(self.con, "tenant"), "Tenant A")
        self.visit([], ts="2026-12-04T11:00:00Z")  # a run that read no tenant leaves it
        self.assertEqual(core.meta(self.con, "tenant"), "Tenant A")
        self.visit([], tenant="Tenant B", ts="2026-12-04T12:00:00Z")
        self.assertEqual(core.meta(self.con, "tenant"), "Tenant B")

    def test_the_facts_cap_is_per_tenant(self):
        """One tenant's facts never push another's, or the facts for every tenant, out of the page's cap."""
        with mock.patch.object(core, "MAX_FACTS", 3):
            self.visit([{"kind": "rule", "text": f"every tenant {i}"} for i in range(3)], ts="2026-12-04T09:00:00Z")
            self.visit([{"kind": "rule", "text": f"a {i}", "scope": "tenant"} for i in range(3)], tenant="Tenant A")
            for n in range(2):
                facts = [{"kind": "rule", "text": f"b {n} {i}", "scope": "tenant"} for i in range(4)]
                self.visit(facts, tenant="Tenant B", ts=f"2026-12-04T1{n + 1}:00:00Z")
        count = lambda where: self.con.execute(f"SELECT count(*) FROM facts WHERE {where}").fetchone()[0]
        self.assertEqual(count("scope IS NULL"), 3)
        self.assertEqual(count("scope='Tenant A'"), 3)
        self.assertEqual(count("scope='Tenant B'"), 3)
        self.assertEqual(count("text LIKE 'b 1 %'"), 3)  # the newest of B's

    def test_a_tenant_spelled_in_another_case_is_the_same_tenant(self):
        fact = {"kind": "rule", "text": "Limit is 5", "scope": "tenant"}
        self.visit([fact], tenant="Tenant B")
        self.visit([fact, {**fact, "text": "Limit is 9"}], tenant="tenant  b", ts="2026-12-04T11:00:00Z")
        self.assertEqual(self.scopes(), {"Limit is 5": "Tenant B", "Limit is 9": "Tenant B"})
        self.assertEqual(core.meta(self.con, "tenant"), "Tenant B")

    def test_a_scope_other_than_tenant_or_a_tenant_not_text_is_a_bad_run_file(self):
        for bad in ({"facts": [{"kind": "rule", "text": "x", "scope": "Tenant A"}]}, {"env": {"tenant": ["Tenant A"]}}):
            r = run("1.0", **{k: v for k, v in bad.items() if k == "facts"})
            if "env" in bad:
                r["env"] = bad["env"]
            with self.assertRaises(ValueError, msg=bad):
                run_folder.check_run(r)


if __name__ == "__main__":
    unittest.main()


class NumberAsText(MemBase):
    """check_run takes a number for any text field (core.txt): what it lets through must not park the run."""

    def test_a_record_number_as_sample_path_parks_no_run(self):
        link = [{"to": "/incidents/:id", "trigger": "row click", "sample_path": 4521, "kind": "detail-row"}]
        r = run("1.0", transitions=link, facts=[{"kind": "rule", "text": "kept"}])
        ingest.ingest(self.con, r)
        self.assertEqual(
            tuple(self.con.execute("SELECT to_route, sample_path FROM transitions").fetchone()),
            ("/incidents/:id", None),
        )
        self.assertEqual(self.con.execute("SELECT text FROM facts").fetchone()[0], "kept")
