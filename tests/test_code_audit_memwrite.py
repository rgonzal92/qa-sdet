"""Code audit of the memory writes (ingest, bug_memory, locators, coverage): one failing test per confirmed bug."""

import json
import os
import time
import unittest

from support import Base, MemBase, core, run

from qa_sdet import ingest, locators, run_folder


def _code(con, page, *pairs):
    with con:
        for label, value in pairs:
            con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                (page, "locator", label, value, "src/F.jsx:1", "/repo", "frontend", core.now(), "src/F.jsx"),
            )


def _settle(f, seconds_ago):
    t = time.time() - seconds_ago
    os.utime(f, (t, t))


class SpotCheckFindings(MemBase):
    def test_a_later_run_on_the_same_build_keeps_what_a_spot_check_confirmed_on_it_fresh(self):
        """Found by the code audit: a spot-check leaves the page row on its old build (ADR 0021), so the next run of the
        same new build takes it for a new deploy and marks stale every fact and locator the spot-check confirmed on
        that very build."""
        first = run("1.0", facts=[{"kind": "rule", "text": "Name is required"}])
        ingest.ingest(self.con, first, "2026-01-01T00:00:00Z")
        spot = run(
            "2.0",
            facts=[{"kind": "rule", "text": "Zone picker lists only active zones"}],
            locators=[{"name": "Zone", "locator": "getByLabel('Zone')"}],
        )
        spot["mode"] = "spot-check"
        ingest.ingest(self.con, spot, "2026-02-01T00:00:00Z")
        explore = run("2.0", facts=[{"kind": "note", "text": "Explore saw this"}])
        ingest.ingest(self.con, explore, "2026-02-02T00:00:00Z")
        fact = self.con.execute("SELECT stale FROM facts WHERE text='Zone picker lists only active zones'").fetchone()
        self.assertEqual(fact[0], 0)  # confirmed on 2.0, the build the page is on now
        loc = self.con.execute("SELECT stale FROM locators WHERE name='Zone'").fetchone()
        self.assertEqual(loc[0], 0)


class MovedLocators(MemBase):
    def test_a_page_the_run_only_linked_to_is_not_marked_verified_or_explored(self):
        """Found by the code audit: locators.owned counts every transition target as visited, and a locator it moves
        there makes _store_page stamp that page verified and explored on the run's build (staling its facts), though
        the run never opened it; probe map adds every same-host link as a transition."""
        _code(self.con, "/rules", ("Rule name", "getByTestId('RuleDialog-name')"))
        r1 = run("1.0", facts=[{"kind": "rule", "text": "Rule names are unique"}])
        r1.update(target="/rules", pages=[{**r1["pages"][0], "route": "/rules", "name": "Rules"}])
        ingest.ingest(self.con, r1, "2026-11-01T10:00:00Z")
        doc = run(
            "2.0",
            locators=[{"name": "Rule name", "locator": "getByTestId('RuleDialog-name')"}],
            transitions=[{"to": "/rules", "trigger": "nav link"}],
        )
        ingest.ingest(self.con, doc, "2026-11-20T10:00:00Z")
        row = self.con.execute("SELECT build, last_verified, explored FROM pages WHERE route='/rules'").fetchone()
        self.assertEqual(tuple(row), ("1.0", "2026-11-01T10:00:00Z", "2026-11-01T10:00:00Z"))
        stale = self.con.execute("SELECT stale FROM facts WHERE text='Rule names are unique'").fetchone()[0]
        self.assertEqual(stale, 0)


class NullLists(Base):
    def test_a_run_file_check_run_accepts_is_not_parked_by_its_auto_locators(self):
        """Found by the code audit: run_folder.check_run accepts `"pages": null` (no pages), but once the run's
        auto-locators sidecar has a line, with_auto_locators appends to that null and the run file is parked
        (AttributeError) instead of ingested."""
        d = self.rundir("2026-11-23-PROJ-2")
        doc = run("1.0")
        doc["pages"] = None
        f = run_folder.run_file(d, "form")
        f.write_text(json.dumps(doc))
        side = locators.auto_locators_path(d, "form")
        side.write_text(json.dumps({"route": "/form", "locator": "getByTestId('save')", "exact": True}) + "\n")
        _settle(f, 50)
        _settle(side, 50)
        ingest.PARKED.clear()
        self.assertEqual(ingest.ingest_pending(self.proj), 1, ingest.PARKED)


if __name__ == "__main__":
    unittest.main()
