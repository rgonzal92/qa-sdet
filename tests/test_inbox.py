"""`qa-mem inbox`, `prep` and `trace` (qa_sdet.inbox): the open Jira tickets, one ticket's bundle, and each ticket's
latest run."""

import json
import stat
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import PLAN1, PLAN1_ANSWERED, RUN1, Base, Rendering, cli, fake_acli, section

from qa_sdet import bug_memory, core, inbox, results, run_folder, runstate, workspace


def next_line(out):
    """The inbox's Next line: the sync and --stdin print the archive lines and the path after it."""
    return next(x for x in reversed(out.splitlines()) if x.startswith("Next:"))


OPEN = {"name": "In Progress", "statusCategory": {"key": "indeterminate"}}
DONE = {"name": "Done", "statusCategory": {"key": "done"}}


MINE = "assignee = currentUser()"


def fake_jira(
    calls,
    items=(),
    *,
    opened=(),
    missing=(),
    status_reply=None,
    filed_status="In Progress",
    assignees=None,
):
    """A read-only Jira behind acli for `qa-mem inbox`: the inbox search answers `items`; bug-sync's search (it names
    the filed bug PROJ-80) answers `filed_status`; the ticket folders' status search answers each key it names as open
    when in `opened`, left out when in `missing`, else done, or `status_reply` (a finished run, done()'s) when given.
    The same search narrowed to `assignee = currentUser()` answers only the keys `assignees` ({KEY: "me" | "other" |
    None}) gives "me" (default: every key in `opened`), or `assignees` itself when it is a finished run (done()'s)."""
    from support import done

    def run(argv, **kw):
        if argv[0] == "git":  # qa-out made for INBOX.md: no repo here, nothing to exclude
            return done(128)
        calls.append(list(argv))
        if argv[1:4] != ["jira", "workitem", "search"]:
            raise AssertionError(f"not a search: {argv}")
        jql = argv[argv.index("--jql") + 1]
        if not jql.startswith("key in ("):
            return done(0, out=json.dumps(items))
        keys_jql, _, where = jql.partition(" AND ")
        keys = keys_jql.removeprefix("key in (").removesuffix(")").split(", ")
        if keys == ["PROJ-80"]:
            return done(0, out=json.dumps([{"key": "PROJ-80", "fields": {"status": {"name": filed_status}}}]))
        if where:
            assert where == MINE, where
            if assignees is not None and not isinstance(assignees, dict):
                return assignees
            mine = dict.fromkeys(opened, "me") if assignees is None else assignees
            keys = [k for k in keys if mine.get(k) == "me"]
        elif status_reply is not None:
            return status_reply
        answer = [{"key": k, "fields": {"status": OPEN if k in opened else DONE}} for k in keys if k not in missing]
        return done(0, out=json.dumps(answer))

    return run


class Inbox(Base):
    """`qa-mem inbox` reads acli's JSON, writes INBOX.md in the project's home and remembers which tickets it has shown."""

    ACLI = [
        {
            "key": "PROJ-5",
            "fields": {
                "summary": "Old one",
                "status": {"name": "In Progress"},
                "priority": {"name": "High"},
                "updated": "2026-11-20T10:00:00.000+0000",
            },
        },
        {
            "key": "PROJ-7",
            "fields": {
                "summary": "Newer | pipe",
                "status": {"name": "To Do"},
                "priority": {"name": "Low"},
                "updated": "2026-11-22T10:00:00.000+0000",
            },
        },
    ]

    def test_shapes(self):
        flat = [{"key": "ops-1", "summary": "Flat", "status": "Open", "priority": "P2", "updated": "2026-11-01"}]
        for data in (self.ACLI, {"issues": self.ACLI}, {"workItems": self.ACLI}, {"values": self.ACLI}):
            self.assertEqual([x["key"] for x in inbox.inbox_items(data)], ["PROJ-5", "PROJ-7"])
        self.assertEqual(
            inbox.inbox_items(flat + [{"nokey": 1}, "junk"]),
            [{"key": "OPS-1", "summary": "Flat", "status": "Open", "priority": "P2", "updated": "2026-11-01"}],
        )
        for bad in ({"x": 1}, "text", 5):
            with self.assertRaises(core.BadInput):
                inbox.inbox_items(bad)

    def test_new_tracking_persists(self):
        self.config(jiraKeyPrefix="PROJ")
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(self.ACLI))
        self.assertEqual(code, 0)
        rows = [ln for ln in out.splitlines() if ln.startswith("| ")][1:]
        self.assertIn("| New | Key | Summary | Status | Priority | Updated |", out)
        self.assertEqual(
            rows,
            [
                "| NEW | PROJ-7 | Newer \\| pipe | To Do | Low | 2026-11-22 |",
                "| NEW | PROJ-5 | Old one | In Progress | High | 2026-11-20 |",
            ],
        )
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify 7 5")
        # INBOX.md, in the project's qa-out, is the table: what to do next is said, never filed
        self.assertEqual((self.home / "INBOX.md").read_text(), out[: out.index("\nNext: ")])
        self.assertNotIn("Next:", (self.home / "INBOX.md").read_text())
        self.assertTrue(out.startswith("# Jira inbox\n"))
        wrapped = {"issues": self.ACLI + [{"key": "OPS-9", "fields": {"summary": "Other", "updated": "2026-11-01"}}]}
        code, out, _ = cli(
            "inbox", str(self.proj), "--stdin", stdin=json.dumps(wrapped)
        )  # an object with `issues` works too
        rows = [ln for ln in out.splitlines() if ln.startswith("| ")][1:]
        self.assertEqual([r.split(" | ")[0:2] for r in rows], [["| NEW", "OPS-9"], ["| ", "PROJ-7"], ["| ", "PROJ-5"]])
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify OPS-9")
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(self.ACLI))
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify 7 5")  # nothing new: top 3
        self.assertNotIn("| NEW", out)

    def test_next_takes_untested_tickets_before_tested_ones_that_did_not_pass(self):
        """Found live: Next named two tickets already tested (PASS WITH NOTES, FAIL) while four untested ones sat lower."""
        from support import PLAN1_ANSWERED as PLAN1
        from support import RUN1

        ran = lambda key, status: self.rundir(
            key,
            plan={
                **PLAN1,
                "title": key,
                "tickets": [{**PLAN1["tickets"][0], "key": key}],
                "cases": [{**c, "ticket": key} for c in PLAN1["cases"]],
            },
            runs=[
                (
                    "form",
                    {
                        **RUN1,
                        "cases": [
                            {"id": "TC-1", "status": status, "actual": "x", "bug": "PROJ-99"},
                            {"id": "TC-2", "status": "PASS", "actual": "x"},
                        ],
                    },
                )
            ],
        )
        ran("PROJ-1", "FAIL")
        ran("PROJ-2", "PASS")
        items = [{"key": f"PROJ-{n}", "fields": {"summary": f"t{n}", "status": {"name": "In QA"}}} for n in range(1, 7)]
        cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))  # the first look: every ticket is NEW
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))
        self.assertIn("| PROJ-1 | t1 | In QA |  | ❌ FAIL |", out)
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify PROJ-3 PROJ-4 PROJ-5")  # never run here
        moved = [{**items[0], "fields": {**items[0]["fields"], "status": {"name": "Ready for QA"}}}, *items[1:]]
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(moved))
        self.assertIn("| CHANGED | PROJ-1 |", out)
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify PROJ-3 PROJ-4 PROJ-5")  # untested first
        code, out, _ = cli(
            "inbox", str(self.proj), "--stdin", stdin=json.dumps(moved[:2])
        )  # nothing untested: as before
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify PROJ-1")

    def test_a_ticket_whose_plan_never_ran_is_untested(self):
        """A plan qa-plan wrote, or a --review, waits for qa-run or qa-verify: Next skipped it for untested tickets below it."""
        from support import PLAN1_ANSWERED as PLAN1
        from support import RUN1

        mine = lambda key, kind: {
            **PLAN1,
            "kind": kind,
            "tickets": [{**PLAN1["tickets"][0], "key": key}],
            "cases": [{**c, "ticket": key} for c in PLAN1["cases"]],
        }
        self.rundir("PROJ-1", plan=mine("PROJ-1", "ticket"), runs=[("form", RUN1)])
        self.rundir("PROJ-2", plan=mine("PROJ-2", "plan"))  # qa-plan
        self.rundir("PROJ-3", plan=mine("PROJ-3", "ticket"))  # a --review: nothing ran
        self.rundir("PROJ-4", plan={**mine("PROJ-4", "analysis"), "cases": []})  # qa-plan --analyze-only
        items = [{"key": f"PROJ-{n}", "fields": {"summary": f"t{n}", "status": {"name": "In QA"}}} for n in range(1, 6)]
        cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))[1]
        self.assertIn("| PROJ-2 | t2 | In QA |  | plan |", out)
        self.assertIn("| PROJ-3 | t3 | In QA |  | ⏳ NOT STARTED |", out)
        self.assertIn("| PROJ-4 | t4 | In QA |  | analysis |", out)
        self.assertEqual(runstate.qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-4"}), {"PROJ-4": "analysis"})
        # a plan that never ran is qa-run's to run; an analysis still needs its cases, qa-verify's
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-run PROJ-2 PROJ-3 · /qa-sdet:qa-verify PROJ-4")

    def test_next_says_nothing_to_test_when_every_ticket_already_passed_here(self):
        """Found by audit: with every listed ticket PASS, Next fell back to the first 3, as if they needed testing."""
        from support import PLAN1_ANSWERED as PLAN1
        from support import RUN1

        passed = [{"id": "TC-1", "status": "PASS", "actual": "x"}, {"id": "TC-2", "status": "PASS", "actual": "x"}]
        for key in ("PROJ-1", "PROJ-2"):
            self.rundir(
                key,
                plan={
                    **PLAN1,
                    "title": key,
                    "tickets": [{**PLAN1["tickets"][0], "key": key}],
                    "cases": [{**c, "ticket": key} for c in PLAN1["cases"]],
                },
                runs=[("form", {**RUN1, "cases": passed})],
            )
        items = [{"key": f"PROJ-{n}", "fields": {"summary": f"t{n}", "status": {"name": "In QA"}}} for n in (1, 2, 3)]
        cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))  # the first look: every ticket is NEW
        passing = items[:2]
        nothing = "Next: nothing to test: every listed ticket already passed QA here (they are still open in Jira)"
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(passing))[1]
        self.assertIn("| PROJ-1 | t1 | In QA |  | ✅ PASS |", out)
        self.assertEqual(next_line(out), nothing)
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))[
            1
        ]  # one never run here: it is the one to test
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify PROJ-3")
        moved = {**passing[0], "fields": {**passing[0]["fields"], "status": {"name": "Ready for QA"}}}
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps([moved, passing[1]]))[
            1
        ]  # a changed ticket still counts
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify PROJ-1")

    def test_bad_input(self):
        self.assertEqual(cli("inbox", str(self.proj), "--stdin", stdin="not json")[0], 2)
        code, _, err = cli(
            "inbox", str(self.proj), "--stdin", stdin='[{"id": "10001", "self": "https://x/issue/10001"}]'
        )
        self.assertEqual((code, "none of the 1 items has a Jira key" in err), (2, True))
        self.assertEqual(cli("inbox", str(self.proj), "--stdin", stdin='{"x": 1}')[0], 2)
        self.assertEqual(cli("inbox")[0], 2)
        self.assertFalse((self.proj / "qa-out").exists() or self.home.exists())
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin="[]")
        self.assertIn("No open tickets in the inbox search.", out)
        self.assertEqual(next_line(out), "Next: nothing to test")
        code, out, _ = cli(
            "inbox", str(self.proj), "--stdin", stdin='[{"key": "AB-1", "summary": "bad \\ud800 char"}]'
        )  # was: UnicodeEncodeError
        self.assertEqual((code, "AB-1" in out), (0, True))

    def test_duplicates_typo_project_deep_garbage_big_inbox(self):
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(self.ACLI + self.ACLI[:1]))
        self.assertIn("2 open, 2 new", out)  # PROJ-5 listed twice is one ticket
        self.assertEqual(sum(ln.count("PROJ-5") for ln in out.splitlines() if ln.startswith("| ")), 1)
        self.assertEqual(cli("inbox", str(self.t / "typo/p"), "--stdin", stdin="[]")[0], 2)
        self.assertFalse((self.t / "typo").exists())
        code, _, err = cli("inbox", str(self.proj), "--stdin", stdin="[" * 100000)
        self.assertEqual(code, 2)
        self.assertIn("can't read Jira JSON", err)
        big = json.dumps([{"key": f"ZZ-{i}"} for i in range(6000)])
        self.assertIn("6000 open, 6000 new", cli("inbox", str(self.proj), "--stdin", stdin=big)[1])
        self.assertIn("6000 open, 0 new", cli("inbox", str(self.proj), "--stdin", stdin=big)[1])  # was 1000 new forever

    def test_a_full_search_page_says_the_list_may_be_cut(self):
        """Found by the documentation audit: the skill's search stops at SEARCH_LIMIT tickets, and `N open` gave no sign
        the list was cut. Exactly that many in: the count line, and so INBOX.md, says so and how to see the rest."""
        n = inbox.SEARCH_LIMIT
        for count, cut in ((n, True), (n - 1, False), (n + 1, False)):  # more than the limit: a search that paged
            with self.subTest(count=count):
                code, out, _ = cli(
                    "inbox", str(self.proj), "--stdin", stdin=json.dumps([{"key": f"ZZ-{i}"} for i in range(count)])
                )
                self.assertEqual(code, 0)
                counts = out.splitlines()[1]
                self.assertIn(f"{count} open", counts)
                self.assertEqual(f"may be cut at {n}" in counts, cut, counts)
                self.assertEqual("narrow `inboxJql`" in counts, cut, counts)
                self.assertEqual(inbox.inbox_path(self.proj).read_text(), out[: out.rindex("\nNext: ")])

    def test_failed_write_keeps_tickets_new(self):  # keys were remembered before INBOX.md was written
        real = core.write
        full = lambda p, t: (_ for _ in ()).throw(OSError("disk full")) if Path(p).name == "INBOX.md" else real(p, t)
        with mock.patch.object(core, "write", side_effect=full), self.assertRaises(OSError):  # INBOX.md's write only
            cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(self.ACLI))
        self.assertIn("2 open, 2 new", cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(self.ACLI))[1])

    def test_planted_temp_link_is_not_written_through(self):  # core.write opened .INBOX.md.tmp following links
        victim = self.t / "victim"
        victim.write_text("keep")
        self.home.mkdir(parents=True)
        for name in (".INBOX.md.tmp", ".README.md.tmp", ".REPORT.md.tmp"):
            (self.home / name).symlink_to(victim)
        code, out, err = cli("inbox", str(self.proj), "--stdin", stdin="[]")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines()[-1], f"qa-mem inbox: wrote {self.home / 'INBOX.md'}")  # where it went
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse((self.home / "INBOX.md").is_symlink())
        self.assertEqual(stat.S_IMODE((self.home / "INBOX.md").stat().st_mode), 0o644)
        self.assertEqual(sorted(p.name for p in self.home.iterdir() if ".tmp" in p.name and not p.is_symlink()), [])

    def test_overlapping_inbox_runs_keep_each_others_keys(self):
        a, b = core.connect(), core.connect()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        real = core.write

        def b_runs_meanwhile(path, text):
            core.write = real
            inbox.inbox(b, self.proj, [{"key": "OPS-2"}])
            real(path, text)

        with mock.patch.object(core, "write", b_runs_meanwhile):
            inbox.inbox(a, self.proj, [{"key": "OPS-1"}])
        self.assertEqual(sorted(json.loads(core.meta(a, "inbox_seen"))), ["OPS-1", "OPS-2"])

    def test_status_change_last_qa_column_and_empty_updated_omitted(self):

        self.config(jiraKeyPrefix="PROJ")
        # Legacy list in inbox_seen migrates cleanly without marking PROJ-5 NEW
        con = core.connect()
        try:
            with con:
                core.set_meta(con, "inbox_seen", json.dumps(["PROJ-5"]))
        finally:
            con.close()
        # Local runs: PROJ-1 failed, PROJ-2 passed (use PLAN1-style single runs)
        p_pass = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-5"}],
            "cases": [{"id": "TC-1", "ticket": "PROJ-5", "route": "/form"}],
        }
        r_pass = {"target": "/form", "build": "1.0", "status": "COMPLETED", "cases": [{"id": "TC-1", "status": "PASS"}]}
        self.rundir("2026-11-23-PROJ-5", plan=p_pass, runs=[("form", r_pass)])
        p_fail = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-7"}],
            "cases": [{"id": "TC-1", "ticket": "PROJ-7", "route": "/form"}],
        }
        r_fail = {"target": "/form", "build": "1.0", "status": "COMPLETED", "cases": [{"id": "TC-1", "status": "FAIL"}]}
        self.rundir("2026-11-23-PROJ-7", plan=p_fail, runs=[("form", r_fail)])
        # Items without `updated` (as real acli returns): Updated column omitted; Last QA shown
        items = [
            {
                "key": "PROJ-5",
                "fields": {"summary": "Passed one", "status": {"name": "In QA"}, "priority": {"name": "Low"}},
            },
            {
                "key": "PROJ-7",
                "fields": {"summary": "Failed one", "status": {"name": "In Progress"}, "priority": {"name": "High"}},
            },
        ]
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))
        self.assertEqual(code, 0)
        self.assertNotIn("| Updated |", out)
        self.assertIn("| New | Key | Summary | Status | Priority | Last QA |", out)
        self.assertIn("|  | PROJ-5 | Passed one | In QA | Low | ✅ PASS |", out)
        self.assertIn("| NEW | PROJ-7 | Failed one | In Progress | High | ❌ FAIL |", out)
        self.assertEqual(next_line(out), "Next: /qa-sdet:qa-verify 7")
        # Next check: PROJ-7 status changes In Progress -> Ready for QA -> flagged CHANGED; unchanged PASS PROJ-5 skipped
        items2 = [
            items[0],
            {
                "key": "PROJ-7",
                "fields": {"summary": "Failed one", "status": {"name": "Ready for QA"}, "priority": {"name": "High"}},
            },
        ]
        code, out2, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items2))
        self.assertEqual(code, 0)
        self.assertIn("| CHANGED | PROJ-7 |", out2)
        self.assertEqual(next_line(out2), "Next: /qa-sdet:qa-verify 7")
        # Next check: nothing new or changed -> Next skips ✅ PASS PROJ-5 and picks PROJ-7
        code, out3, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items2))
        self.assertEqual(code, 0)
        self.assertEqual(next_line(out3), "Next: /qa-sdet:qa-verify 7")

    def test_last_qa_comes_from_a_newer_ticket_folder_over_an_older_combined_run(self):  # the new layout's re-run
        import os
        import time

        from support import PLAN

        ran = lambda *cases: [
            ("form", {"target": "/form", "build": "1", "status": "COMPLETED", "cases": [dict(c) for c in cases]})
        ]
        both = self.rundir(plan=PLAN, runs=ran({"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}))
        t = time.time() - 5000
        for f in (both, run_folder.plan(both), run_folder.run_file(both, "form")):
            os.utime(f, (t, t))
        one = {**PLAN, "tickets": PLAN["tickets"][:1], "cases": PLAN["cases"][:2]}
        self.rundir("PROJ-1", plan=one, runs=ran({"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}))
        found = runstate.qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1", "PROJ-2"})
        self.assertEqual(found, {"PROJ-1": "PASS", "PROJ-2": "BLOCKED"})  # PROJ-2 still from the combined run
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps([{"key": "PROJ-1"}, {"key": "PROJ-2"}]))[1]
        self.assertIn("| PROJ-1 |  |  |  | ✅ PASS |", out)

    def test_a_ticket_folder_whose_plan_cant_be_read_is_not_spoken_for_by_an_older_pass(self):
        """Found by audit: the ticket's own folder failed, its plan.json was then saved broken (REPORT.md asks for
        hand edits there), and Last QA and trace showed an older folder's PASS as the ticket's latest run."""
        import os
        import time

        ran = lambda status: [
            (
                "form",
                {
                    "target": "/form",
                    "build": "1",
                    "cases": [{"id": "TC-1", "status": status}, {"id": "TC-2", "status": "PASS"}],
                },
            )
        ]
        older = self.rundir("2026-11-01-PROJ-1", plan=PLAN1_ANSWERED, runs=ran("PASS"))
        t = time.time() - 5000
        for f in (older, run_folder.plan(older), run_folder.run_file(older, "form")):
            os.utime(f, (t, t))
        own = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=ran("FAIL"))
        last_qa = lambda: runstate.qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"})
        self.assertEqual(last_qa(), {"PROJ-1": "FAIL"})  # control
        for broken in ('{"kind": "ticket", "tickets": [', "[]"):
            run_folder.plan(own).write_text(broken)
            self.assertEqual(last_qa(), {"PROJ-1": "BLOCKED"})
        own.rename(own.with_name("PROJ-1-speed-limit-form"))  # named by its title: still the ticket's own folder
        self.assertEqual(last_qa(), {"PROJ-1": "BLOCKED"})
        d = results.FolderRead(plan=[], runs=[("form", {})], warnings=[], unread=[])
        for name, key in (("PROJ-1-speed-limit-form", "PROJ-1"), ("2026-11-24-PROJ-1", ""), ("plan-1", "")):
            self.assertEqual(inbox.unread_plan_key(self.proj / "qa-out" / name, d), key, name)


class ParseInbox(Base):
    """inbox.parse_inbox inspects raw Jira payloads before flattening so errors fail and partial pages skip archiving."""

    def items(self, n):
        return [{"key": f"PROJ-{i}", "fields": {"summary": f"t{i}"}} for i in range(1, n + 1)]

    def test_complete_lists_are_marked_complete(self):
        for n in (0, 1, inbox.SEARCH_LIMIT - 1):
            with self.subTest(n=n):
                p = inbox.parse_inbox(self.items(n))
                self.assertEqual((len(p.items), p.raw_count, p.complete, p.skip_reason), (n, n, True, ""))
        empty_ok = inbox.parse_inbox({"issues": [], "errorMessages": [], "errors": {}})
        self.assertEqual(
            (empty_ok.items, empty_ok.raw_count, empty_ok.complete, empty_ok.skip_reason), ([], 0, True, "")
        )

    def test_jira_error_envelopes_raise_bad_input(self):
        envelopes = [
            {"issues": [], "errorMessages": ["bad JQL"]},
            {"issues": [], "errors": {"jql": "invalid"}},
            {"issues": [], "error": "timeout"},
            {"errorMessages": ["unauthorized"]},
        ]
        for data in envelopes:
            with self.subTest(data=data), self.assertRaisesRegex(core.BadInput, "Jira returned an error"):
                inbox.parse_inbox(data)
            with self.subTest(inbox_items=data), self.assertRaises(core.BadInput):
                inbox.inbox_items(data)

    def test_pagination_and_partial_envelopes_disable_archiving(self):
        ten = self.items(10)
        cases = [
            ({"issues": ten, "isLast": False}, "isLast=false"),
            ({"issues": ten, "nextPageToken": "tok-1"}, "nextPageToken"),
            ({"issues": ten, "nextPage": "https://jira.example/next"}, "nextPageToken"),
            ({"issues": ten, "startAt": 50}, "startAt=50"),
            ({"issues": ten, "total": 60}, "10 of 60"),
            ({"issues": ten, "maxResults": 10}, "maxResults=10"),
        ]
        for data, want in cases:
            with self.subTest(want=want):
                p = inbox.parse_inbox(data)
                self.assertEqual((len(p.items), p.raw_count, p.complete), (10, 10, False))
                self.assertIn(want, p.skip_reason)

    def test_explicit_completion_proof_allows_archiving_at_limit(self):
        fifty = self.items(inbox.SEARCH_LIMIT)
        ten = self.items(10)
        for data in (
            {"issues": fifty, "isLast": True},
            {"issues": fifty, "total": inbox.SEARCH_LIMIT, "startAt": 0},
            {"issues": ten, "maxResults": 10, "isLast": True},
            {"issues": ten, "maxResults": 10, "total": 10, "startAt": 0},
        ):
            with self.subTest(keys=sorted(data)):
                for from_sync in (False, True):
                    p = inbox.parse_inbox(data, from_sync=from_sync)
                    self.assertEqual((p.complete, p.skip_reason), (True, ""))

    def test_dropped_malformed_items_disable_archiving(self):
        data = [{"key": "PROJ-1"}, {"nokey": 1}, "junk"]
        p = inbox.parse_inbox(data)
        self.assertEqual([x["key"] for x in p.items], ["PROJ-1"])
        self.assertEqual((p.raw_count, p.complete), (3, False))
        self.assertIn("2 item(s) could not be read", p.skip_reason)
        even_last = inbox.parse_inbox({"issues": data, "isLast": True})
        self.assertFalse(even_last.complete)

    def test_limit_boundary_for_sync_and_stdin(self):
        n = inbox.SEARCH_LIMIT
        at_limit = self.items(n)
        for from_sync in (False, True):
            p = inbox.parse_inbox(at_limit, from_sync=from_sync)
            self.assertFalse(p.complete, from_sync)
            self.assertIn(f"{n}-ticket limit", p.skip_reason)
        above = self.items(n + 1)
        self.assertFalse(inbox.parse_inbox(above, from_sync=True).complete)
        self.assertTrue(inbox.parse_inbox(above, from_sync=False).complete)


REAL_RUN = subprocess.run  # prep's source folders read their git state (git, read-only): never acli's to answer


def acli(views, comments=None, calls=None, barrier=None):
    """A fake read-only acli for prep, as subprocess.run's side_effect: `workitem view <KEY>` answers from views[KEY] (a
    list is answered in order: a retry), `comment list --key <KEY>` from comments[KEY] (default: none). prep sends a
    ticket's calls in parallel, so the answer goes by the call, never by its place; it never asks `auth status`."""
    from support import done

    views = {k: list(v) if isinstance(v, list) else [v] for k, v in views.items()}

    def run(argv, **kw):
        if argv[0] == "git":
            return REAL_RUN(argv, **kw)
        if calls is not None:
            calls.append(list(argv))
        if barrier is not None:
            barrier.wait()
        if argv[1:4] == ["jira", "workitem", "view"]:
            left = views.get(argv[4]) or [done(1, err=f"{argv[4]} not found")]
            return left.pop(0) if len(left) > 1 else left[0]
        if argv[1:5] == ["jira", "workitem", "comment", "list"]:
            return (comments or {}).get(argv[argv.index("--key") + 1], done(0, out="[]"))
        raise AssertionError(f"prep sent an acli call it should not: {argv}")

    return run


class InboxSync(Base):
    """`qa-mem inbox <project>`: qa-inbox's steps in one call: the inbox search, INBOX.md, and the filed bugs'
    Jira states (bug-sync), with read-only acli."""

    def fake(self, calls, filed_status="In Progress", **kw):
        return fake_jira(calls, Inbox.ACLI, filed_status=filed_status, **kw)

    def test_one_call_lists_the_inbox_and_syncs_the_filed_bugs(self):

        from support import run

        from qa_sdet import ingest

        self.config(jiraKeyPrefix="PROJ", inboxJql='project = PROJ AND status = "Ready for QA"')
        calls = []
        with (
            fake_acli(self.fake(calls)),
        ):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        self.assertIn("| New | Key | Summary | Status | Priority | Updated |", out)
        self.assertIn("no FILED bugs with a Jira key to sync", out)
        self.assertEqual(calls[0][calls[0].index("--jql") + 1], 'project = PROJ AND status = "Ready for QA"')
        self.assertEqual(len(calls), 1)
        self.assertTrue(inbox.inbox_path(self.proj.resolve()).is_file())
        con = core.connect()
        ingest.ingest(con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]))
        con.close()
        h = core.bug_hash("/form", "s")
        self.assertEqual(cli("bug-status", h, "FILED", "PROJ-80")[0], 0)
        calls.clear()
        with (
            fake_acli(self.fake(calls)),
        ):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        sync = next(c for c in calls if c[c.index("--jql") + 1].startswith("key in ("))
        self.assertIn("--paginate", sync)
        self.assertIn("PROJ-80", sync[sync.index("--jql") + 1])
        self.assertIn("bug-sync:", out)

    def test_searches_never_ask_for_fields_only_a_view_gives(self):
        """`acli jira workitem search --fields` refuses updated, resolution, fixVersions, issuelinks, components and
        parent, and issuetype is a view's: the inbox search and bug-sync ask only what a search gives."""
        from support import run

        from qa_sdet import ingest

        self.config(jiraKeyPrefix="PROJ", inboxJql="project = PROJ")
        con = core.connect()
        ingest.ingest(con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]))
        con.close()
        self.assertEqual(cli("bug-status", core.bug_hash("/form", "s"), "FILED", "PROJ-80")[0], 0)
        calls = []
        with fake_acli(self.fake(calls)):
            self.assertEqual(cli("inbox", str(self.proj))[0], 0)
        asked = [set(c[c.index("--fields") + 1].split(",")) for c in calls if "--fields" in c]
        self.assertEqual(len(asked), 2)  # the inbox search, bug-sync
        view_only = {"issuetype", "issuelinks", "resolution", "fixVersions", "components", "parent", "updated"}
        self.assertEqual([f & view_only for f in asked], [set(), set()])

    def test_no_acli_or_a_signed_out_one_stops_with_what_to_do(self):

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        with fake_acli(installed=False):
            code, _, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 2)
        self.assertIn("acli", err)
        out_ = done(1, err="Error: unauthorized: run acli jira auth login")
        with (
            fake_acli(returns=out_),
        ):
            code, _, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 2)
        self.assertIn("acli jira auth login", err)

    def test_sync_archives_done_tickets_restores_reopened_ones_and_keeps_the_rest(self):
        """Found by the user: a ticket planned but not assigned to them was archived on the next qa-inbox, as was a
        ticket bounced back to a developer, for being absent from the inbox search. A folder moves by its ticket's
        Jira status alone: done to archive/, open again back to tickets/; nothing Jira didn't say moves anything."""
        from support import done

        self.config(jiraKeyPrefix="PROJ")
        finished = self.rundir("tickets/PROJ-1-old", plan=PLAN1, runs=[("form", RUN1)])
        teammates = self.rundir("tickets/PROJ-9-theirs", plan=PLAN1)  # open, assigned to someone else: not listed
        reopened = self.rundir("archive/PROJ-5-returning", plan=PLAN1, runs=[("form", RUN1)])
        calls = []
        with fake_acli(self.fake(calls, opened=("PROJ-5", "PROJ-9"))):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual((code, err), (0, ""))
        self.assertIn(["--jql", "key in (PROJ-1, PROJ-5, PROJ-9)", "--fields", "key,status"], [c[4:8] for c in calls])
        self.assertFalse(finished.exists())
        self.assertTrue((self.home / "archive/PROJ-1-old").is_dir())
        self.assertTrue(teammates.is_dir())  # the user's case: open, so it stays
        self.assertFalse(reopened.exists())
        self.assertTrue((self.home / "tickets/PROJ-5-returning").is_dir())
        # archive: summary appears between Next: and bug-sync:
        lines = out.splitlines()
        next_i = next(i for i, ln in enumerate(lines) if ln.startswith("Next:"))
        arch_i = next(i for i, ln in enumerate(lines) if ln.startswith("archive: "))
        sync_i = next(i for i, ln in enumerate(lines) if ln.startswith("bug-sync:"))
        self.assertLess(next_i, arch_i)
        self.assertLess(arch_i, sync_i)
        self.assertIn("archived 1 to qa-out/archive/ (PROJ-1-old)", lines[arch_i])
        self.assertIn("restored 1 to qa-out/tickets/ (PROJ-5-returning)", lines[arch_i])
        self.assertNotIn("Next:", (self.home / "INBOX.md").read_text())

        # Steady-state second run prints no archive: line
        with fake_acli(self.fake(calls, opened=("PROJ-5", "PROJ-9"))):
            code2, out2, _ = cli("inbox", str(self.proj))
        self.assertEqual(code2, 0)
        self.assertNotIn("archive:", out2)

        # A failed status search, or one Jira answers with an error, moves nothing and says why
        for reply, why in (
            (done(1, err="Error: request failed"), "the Jira status search failed (Error: request failed)"),
            (done(0, out='{"errorMessages": ["bad key"]}'), "the Jira status search failed (bad key)"),
        ):
            with self.subTest(why=why), fake_acli(self.fake(calls, status_reply=reply)):
                code3, out3, _ = cli("inbox", str(self.proj))
            self.assertEqual(code3, 0)
            self.assertIn(f"archive: skipped archiving ({why}); moved nothing\n", out3)
            self.assertTrue((self.home / "tickets/PROJ-5-returning").is_dir())
            self.assertTrue(teammates.is_dir())

        # The inbox search timing out stops the inbox: nothing moves
        with fake_acli(subprocess.TimeoutExpired(["acli"], 60)):
            code4, _, err4 = cli("inbox", str(self.proj))
        self.assertEqual(code4, 2)
        self.assertIn("timed out", err4)
        self.assertTrue((self.home / "tickets/PROJ-5-returning").is_dir())

        # A full inbox page (the list may be cut) no longer holds archiving back: the status search decides
        fifty = [{"key": f"ZZ-{i}", "fields": {"summary": f"t{i}"}} for i in range(inbox.SEARCH_LIMIT)]
        with fake_acli(fake_jira(calls, fifty, opened=("PROJ-9",))):
            code5, out5, _ = cli("inbox", str(self.proj))
        self.assertEqual(code5, 0)
        self.assertIn("may be cut at 50", out5)
        self.assertIn("archived 1 to qa-out/archive/ (PROJ-5-returning)", out5)
        self.assertTrue(teammates.is_dir())

    def test_restores_only_open_tickets_assigned_to_the_current_user(self):
        """Found by the user: qa-inbox restored eight archived folders of open tickets assigned to someone else. A
        folder comes back only when Jira says its ticket is open and assigned to the signed-in user (its own
        `assignee = currentUser()`, whatever `inboxJql` lists); when that can't be read, nothing comes back."""
        from support import done

        # a custom inboxJql that lists the teammate's ticket and leaves out the user's own
        self.config(jiraKeyPrefix="PROJ", inboxJql="project = PROJ")
        folders = {
            "PROJ-1": "mine",  # open, assigned to me
            "PROJ-2": "unassigned",  # open, no assignee
            "PROJ-3": "theirs",  # open, someone else's
            "PROJ-4": "done-mine",  # done, assigned to me
        }
        plan_of = lambda key: {**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": key}]}
        for key, slug in folders.items():
            self.rundir(f"archive/{key}-{slug}", plan=plan_of(key))
        finished = self.rundir("tickets/PROJ-6-finished", plan=plan_of("PROJ-6"))
        assignees = {"PROJ-1": "me", "PROJ-2": None, "PROJ-3": "other", "PROJ-4": "me"}
        opened = ("PROJ-1", "PROJ-2", "PROJ-3")
        listed = [{"key": "PROJ-3", "fields": {"summary": "Theirs", "status": OPEN}}]

        # Jira can't say who they are assigned to (a failed search, an error answer): nothing comes back, done
        # tickets are still archived, and the reason is said once
        for reply, why in (
            (done(1, err="Error: request failed"), "the Jira assignee search failed (Error: request failed)"),
            (done(0, out='{"errorMessages": ["bad"]}'), "the Jira assignee search failed (bad)"),
        ):
            calls = []
            jira_ = fake_jira(calls, listed, opened=opened, assignees=reply)
            with self.subTest(why=why), fake_acli(jira_):
                code, out, err = cli("inbox", str(self.proj))
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"archive: skipped restoring ({why}); restored nothing\n", out)
            for key, slug in folders.items():
                self.assertTrue((self.home / f"archive/{key}-{slug}").is_dir(), key)
            self.assertFalse(finished.exists())  # done-ticket archiving is unchanged

        calls = []
        with fake_acli(fake_jira(calls, listed, opened=opened, assignees=assignees)):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual((code, err), (0, ""))
        self.assertIn(
            ["--jql", "key in (PROJ-1, PROJ-2, PROJ-3, PROJ-4, PROJ-6) AND assignee = currentUser()"],
            [c[4:6] for c in calls],
        )
        self.assertTrue((self.home / "tickets/PROJ-1-mine").is_dir())  # left out of inboxJql, still mine
        self.assertFalse((self.home / "archive/PROJ-1-mine").exists())
        for key in ("PROJ-2", "PROJ-3", "PROJ-4"):  # unassigned, someone else's (listed by inboxJql), done
            self.assertTrue((self.home / f"archive/{key}-{folders[key]}").is_dir(), key)
            self.assertFalse((self.home / f"tickets/{key}-{folders[key]}").exists(), key)
        self.assertIn("archive: restored 1 to qa-out/tickets/ (PROJ-1-mine)", out)
        self.assertNotIn("skipped restoring", out)


class InboxArchive(Base):
    """Automatic archiving of ticket folders whose ticket is done in Jira (tickets/ -> archive/), and restoration when
    it is open again, whoever it is assigned to."""

    def sync(self, *opened, items=None, missing=(), proj=None):
        """`qa-mem inbox` with a fake Jira: the keys `opened` are open (and the inbox lists them, unless `items` says
        otherwise), those in `missing` Jira does not return, every other ticket folder's ticket is done. (code, the
        printed output: INBOX.md's table, Next, the archive: and bug-sync lines)."""
        listed = [{"key": k} for k in opened] if items is None else items
        with fake_acli(fake_jira([], listed, opened=opened, missing=missing)):
            code, out, err = cli("inbox", str(proj or self.proj))
        self.assertEqual(err, "") if code == 0 else None
        return code, out

    def ticket_plan(self, key, summary="Ticket"):
        return {
            **PLAN1_ANSWERED,
            "title": key,
            "tickets": [{**PLAN1_ANSWERED["tickets"][0], "key": key, "summary": summary}],
            "cases": [{**c, "ticket": key} for c in PLAN1_ANSWERED["cases"]],
        }

    def make_ticket(self, folder_name, key, *, status="PASS", with_report=True, with_bug=False):
        from qa_sdet import report

        cases = [
            {"id": "TC-1", "status": status, "actual": "ok", **({"bug": "BUG-1"} if with_bug else {})},
            {"id": "TC-2", "status": "PASS", "actual": "ok"},
        ]
        bugs = (
            [
                {
                    "id": "BUG-1",
                    "route": "/form",
                    "title": "Bad value",
                    "symptom": f"s-{key}",
                    "draft_path": "bugs/BUG-1.md",
                }
            ]
            if with_bug
            else []
        )
        run_data = {
            **RUN1,
            "run_id": f"ticket-{key.lower()}-1",
            "mode": "ticket",
            "summary": f"Tested {key}",
            "cases": cases,
            "bugs": bugs,
        }
        d = self.rundir(
            f"tickets/{folder_name}",
            plan=self.ticket_plan(key, summary=f"Summary {key}"),
            runs=[("form", run_data)],
        )
        if with_bug:
            (d / "bugs/BUG-1.md").write_text(f"# Bug for {key}\n\nSteps to reproduce {key}.\n")
            (d / "evidence/BUG-1.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
            (d / "repro/BUG-1.spec.ts").write_text("// repro\n")
            run_folder.jira_dups(d).write_text('{"BUG-1": []}\n')
        run_folder.browser_file(d, "form", "requests").write_text("[1] GET /api 200\n")
        if with_report:
            report.write_report(d)
        return d

    def test_done_tickets_archive_lazily_and_open_ones_stay(self):
        self.config(jiraKeyPrefix="PROJ")
        t1 = self.make_ticket("PROJ-1-login", "PROJ-1")
        t2 = self.make_ticket("PROJ-2", "PROJ-2")
        t5 = self.make_ticket("PROJ-5-keep", "PROJ-5")

        # All open: archive/ is NOT created lazily
        code, out = self.sync("PROJ-1", "PROJ-2", "PROJ-5")
        self.assertEqual(code, 0)
        self.assertFalse((self.home / "archive").exists())
        self.assertNotIn("archive:", out)
        self.assertTrue(out.rstrip("\n").endswith(f"qa-mem inbox: wrote {self.home / 'INBOX.md'}"))
        self.assertTrue(out.startswith((self.home / "INBOX.md").read_text()))

        # Open but out of the inbox (another assignee, a bounce back to a developer): it stays
        code, out = self.sync("PROJ-1", "PROJ-2", "PROJ-5", items=[{"key": "PROJ-5"}])
        self.assertEqual(code, 0)
        self.assertTrue(t1.is_dir() and t2.is_dir())
        self.assertNotIn("archive:", out)

        # PROJ-1 and PROJ-2 done in Jira -> archived
        code, out = self.sync("PROJ-5")
        self.assertEqual(code, 0)
        self.assertIn(
            "\nNext: nothing to test: every listed ticket already passed QA here (they are still open in Jira)\n", out
        )
        self.assertFalse(t1.exists())
        self.assertFalse(t2.exists())
        self.assertTrue(t5.is_dir())
        adir = self.home / "archive"
        self.assertTrue(adir.is_dir())
        self.assertEqual(stat.S_IMODE(adir.stat().st_mode), 0o700)
        self.assertTrue((adir / "PROJ-1-login").is_dir())
        self.assertTrue((adir / "PROJ-2").is_dir())
        self.assertIn("archive: archived 2 to qa-out/archive/ (PROJ-1-login, PROJ-2)", out)
        index = (self.home / "README.md").read_text()
        self.assertNotIn("PROJ-1-login", index)
        self.assertNotIn("PROJ-2", index)
        self.assertIn("(tickets/PROJ-5-keep/REPORT.md)", index)

    def test_artifacts_mtimes_db_paths_and_ingest_survive_archive_and_restore(self):
        import os

        from qa_sdet import cards, ingest

        self.config(jiraKeyPrefix="PROJ")
        t1 = self.make_ticket("PROJ-1-login", "PROJ-1", status="FAIL", with_bug=True)
        self.assertEqual(ingest.ingest_pending(self.home), 2)  # plan.json + run-form.json
        ran = run_folder.run_file(t1, "form")
        self.assertTrue(ran.with_name(ran.name + ".ingested").is_file())
        data = [run_folder.plan(t1), ran, ran.with_name(ran.name + ".ingested"), run_folder.history(t1)]
        data += [run_folder.jira_dups(t1), run_folder.browser_file(t1, "form", "requests")]
        tracked = ["REPORT.md", "JIRA.md", "bugs/BUG-1.md", "evidence/BUG-1.png", "repro/BUG-1.spec.ts"]
        tracked += [str(f.relative_to(t1)) for f in data]
        snap = {rel: ((t1 / rel).read_bytes(), (t1 / rel).stat().st_mtime_ns) for rel in tracked}

        # Archive PROJ-1: done in Jira
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("archived 1 to qa-out/archive/ (PROJ-1-login)", out)
        arch = self.home / "archive/PROJ-1-login"
        for rel, (raw, ns) in snap.items():
            self.assertEqual((arch / rel).read_bytes(), raw, rel)
            self.assertEqual((arch / rel).stat().st_mtime_ns, ns, rel)
        # DB paths point to archive/ so bugs and card stay accurate
        con = core.connect()
        try:
            self.assertIn(str(arch / "bugs/BUG-1.md"), bug_memory.listing(con, "OPEN"))
            srcs = [r[0] for r in con.execute("SELECT src FROM sightings")]
            self.assertEqual(srcs, [str(run_folder.run_file(arch, "form"))])
            self.assertIn("Bad value", cards.card(con, "/form"))
        finally:
            con.close()
        # ingest_pending ignores archive/
        run_folder.run_file(arch, "extra").write_text(json.dumps(RUN1))
        self.assertEqual(ingest.ingest_pending(self.home), 0)
        run_folder.run_file(arch, "extra").unlink()

        # Restore PROJ-1 when it is open again (with a status change -> CHANGED + immediate Last QA)
        self.sync("PROJ-1", items=[{"key": "PROJ-1", "fields": {"status": {"name": "In Progress"}}}])
        # Already restored now; check artifacts, DB paths, Last QA, and ingest sentinel
        self.assertTrue(t1.is_dir())
        self.assertFalse(arch.exists())
        for rel, (raw, ns) in snap.items():
            self.assertEqual((t1 / rel).read_bytes(), raw, rel)
            self.assertEqual((t1 / rel).stat().st_mtime_ns, ns, rel)
        con = core.connect()
        try:
            self.assertIn(str(t1 / "bugs/BUG-1.md"), bug_memory.listing(con, "OPEN"))
            srcs = [r[0] for r in con.execute("SELECT src FROM sightings")]
            self.assertEqual(srcs, [str(run_folder.run_file(t1, "form"))])
        finally:
            con.close()
        # Restored folder still has .ingested sentinel -> ingest_pending does not re-ingest
        self.assertEqual(ingest.ingest_pending(self.home), 0)
        self.assertIn("(tickets/PROJ-1-login/REPORT.md)", (self.home / "README.md").read_text())
        self.assertFalse((self.home / "archive/PROJ-1-login").exists())
        # Verify immediate Last QA and CHANGED on a fresh archive -> return with changed status
        self.sync()
        self.assertTrue(arch.is_dir())
        back = [{"key": "PROJ-1", "fields": {"summary": "Back", "status": {"name": "Ready for QA"}}}]
        code, out = self.sync("PROJ-1", items=back)
        self.assertEqual(code, 0)
        self.assertIn("restored 1 to qa-out/tickets/ (PROJ-1-login)", out)
        self.assertIn("| CHANGED | PROJ-1 | Back | Ready for QA |  | ❌ FAIL |", out)
        # No README.md created if it never existed
        (self.home / "README.md").unlink()
        self.sync()
        self.assertFalse((self.home / "README.md").exists())
        self.assertEqual(os.path.isdir(arch), True)

    def test_archiving_moves_ticket_folders_only_and_leaves_other_folders_alone(self):
        t1 = self.make_ticket("PROJ-1-login", "PROJ-1", with_report=False)
        (self.home / "tickets/misc").mkdir(parents=True)
        run_dir = self.rundir("runs/2026-12-01-explore", plan={"kind": "explore", "tickets": [], "cases": []})
        text_plan = self.rundir("2026-11-24-plan-x", plan=self.ticket_plan("PROJ-3"))
        dated = self.rundir("2026-11-23-PROJ-1", plan=self.ticket_plan("PROJ-1"))
        legacy = self.rundir("PROJ-9", plan=self.ticket_plan("PROJ-9"))

        for payload in ("[]", json.dumps({"issues": []})):
            if not t1.exists() and (self.home / "archive/PROJ-1-login").exists():
                (self.home / "archive/PROJ-1-login").rename(t1)
            code, out = self.sync(items=json.loads(payload))
            self.assertEqual(code, 0)
            self.assertIn("No open tickets", out)
            self.assertFalse(t1.exists())
            self.assertTrue((self.home / "archive/PROJ-1-login").is_dir())
            for kept in (self.home / "tickets/misc", run_dir, text_plan, dated, legacy):
                self.assertTrue(kept.is_dir(), kept)

    def test_failed_retrieval_moves_zero_folders_and_touches_nothing(self):
        t1 = self.make_ticket("PROJ-1-login", "PROJ-1")
        cli("inbox", str(self.proj), "--stdin", stdin=json.dumps([{"key": "PROJ-1"}]))
        before_inbox = (self.home / "INBOX.md").read_text()
        con = core.connect()
        before_seen = core.meta(con, "inbox_seen")
        con.close()

        bad_inputs = [
            "",
            "{bad json",
            '{"issues": [], "errorMessages": ["bad JQL"]}',
            '{"issues": [], "errors": {"jql": "invalid"}}',
            '{"issues": [], "error": "server failure"}',
            '[{"id": "10001"}]',
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                code, _, _ = cli("inbox", str(self.proj), "--stdin", stdin=raw)
                self.assertEqual(code, 2)
                self.assertTrue(t1.is_dir())
                self.assertFalse((self.home / "archive").exists())
                self.assertEqual((self.home / "INBOX.md").read_text(), before_inbox)
                con = core.connect()
                self.assertEqual(core.meta(con, "inbox_seen"), before_seen)
                con.close()

    def test_what_jira_did_not_say_moves_nothing(self):
        """A ticket the status search did not return keeps its folder, said once (an archived one stays silent: an old
        deleted ticket would repeat it every run); --stdin reads no status, so nothing moves and it says so; an inbox
        list that may be cut no longer holds archiving back."""
        t_dep = self.make_ticket("PROJ-1-done", "PROJ-1")
        t_gone = self.make_ticket("PROJ-3-gone", "PROJ-3")
        t_ret = self.make_ticket("PROJ-2-returning", "PROJ-2")
        (self.home / "archive").mkdir(mode=0o700)
        t_ret.rename(self.home / "archive/PROJ-2-returning")
        (self.home / "archive/PROJ-4-deleted").mkdir()

        partial = {"issues": [{"key": "PROJ-2"}], "isLast": False}
        code, out = self.sync("PROJ-2", items=partial, missing=("PROJ-3", "PROJ-4"))
        self.assertEqual(code, 0)
        self.assertFalse(t_dep.exists())
        self.assertTrue((self.home / "archive/PROJ-1-done").is_dir())
        self.assertTrue(t_ret.is_dir())
        self.assertTrue(t_gone.is_dir())
        self.assertTrue((self.home / "archive/PROJ-4-deleted").is_dir())
        self.assertIn("archive: skipped archiving of PROJ-3 (Jira did not return it); kept in tickets/\n", out)
        self.assertNotIn("PROJ-4", out)

        code, out, err = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps([{"key": "PROJ-2"}]))
        self.assertEqual(code, 0)
        self.assertIn("archive: skipped archiving (--stdin gives no Jira status of the tickets it does not list)", out)
        self.assertTrue(t_ret.is_dir() and t_gone.is_dir())

        # no ticket folder at all: nothing to say
        other = self.t / "proj2"
        (other / "qa-out").mkdir(parents=True)
        code, out, _ = cli("inbox", str(other), "--stdin", stdin="[]")
        self.assertEqual(code, 0)
        self.assertNotIn("archive:", out)

    def test_naming_conflicts_never_overwrite_on_archive_or_restore(self):
        # 1. Archive collision with existing dir, file, and symlink in archive/
        (self.home / "archive").mkdir(parents=True, mode=0o700)
        existing_dir = self.home / "archive/PROJ-1-login"
        existing_dir.mkdir()
        (existing_dir / "keep.txt").write_text("older-archive")
        (self.home / "archive/PROJ-2-file").write_text("do-not-overwrite")
        outside = self.t / "outside"
        outside.mkdir()
        (self.home / "archive/PROJ-3-link").symlink_to(outside)
        (self.home / "archive/PROJ-4-old").mkdir()

        t1 = self.make_ticket("PROJ-1-login", "PROJ-1", with_report=False)
        t2 = self.make_ticket("PROJ-2-file", "PROJ-2", with_report=False)
        t3 = self.make_ticket("PROJ-3-link", "PROJ-3", with_report=False)
        t4 = self.make_ticket("PROJ-4-new", "PROJ-4", with_report=False)

        code, err = self.sync()
        self.assertEqual(code, 0)
        for t in (t1, t2, t3, t4):
            self.assertFalse(t.exists())
        self.assertEqual((existing_dir / "keep.txt").read_text(), "older-archive")
        self.assertTrue((self.home / "archive/PROJ-1-login-2").is_dir())
        self.assertEqual((self.home / "archive/PROJ-2-file").read_text(), "do-not-overwrite")
        self.assertTrue((self.home / "archive/PROJ-2-file-2").is_dir())
        self.assertTrue((self.home / "archive/PROJ-3-link").is_symlink())
        self.assertTrue((self.home / "archive/PROJ-3-link-2").is_dir())
        self.assertTrue((self.home / "archive/PROJ-4-old").is_dir())
        self.assertTrue((self.home / "archive/PROJ-4-new").is_dir())
        self.assertIn("PROJ-1-login -> PROJ-1-login-2 (existing archive kept)", err)

        # 2. Restore conflict: multiple archived folders for PROJ-1 and PROJ-4 -> skip, never guess
        code, err = self.sync("PROJ-1", "PROJ-4")
        self.assertEqual(code, 0)
        self.assertIn("archive: skipped restore of PROJ-1 (multiple archived folders", err)
        self.assertIn("PROJ-1-login, PROJ-1-login-2", err)
        self.assertIn("archive: skipped restore of PROJ-4 (multiple archived folders", err)
        self.assertEqual(list((self.home / "tickets").iterdir()), [])

        # 3. Restore conflict: active entry already exists in tickets/ or legacy qa-out/ top
        (self.home / "archive/PROJ-5-archived").mkdir()
        (self.home / "tickets/PROJ-5-active").mkdir()
        (self.home / "archive/PROJ-6-archived").mkdir()
        (self.home / "PROJ-6").mkdir()  # legacy top-level folder
        code, err = self.sync("PROJ-5", "PROJ-6")
        self.assertEqual(code, 0)
        self.assertIn(
            "archive: skipped restore of archive/PROJ-5-archived (active entry already exists: tickets/PROJ-5-active)",
            err,
        )
        self.assertIn("archive: skipped restore of archive/PROJ-6-archived (active entry already exists: PROJ-6)", err)
        self.assertTrue((self.home / "archive/PROJ-5-archived").is_dir())
        self.assertTrue((self.home / "archive/PROJ-6-archived").is_dir())

    def test_repeated_transitions_round_trip_and_idempotency(self):
        t1 = self.make_ticket("PROJ-1-login", "PROJ-1")
        arch = self.home / "archive/PROJ-1-login"
        # Open -> done -> reopened -> done -> reopened
        for _ in range(2):
            self.assertEqual(self.sync()[0], 0)
            self.assertTrue(arch.is_dir() and not t1.exists())
            self.assertEqual(self.sync("PROJ-1")[0], 0)
            self.assertTrue(t1.is_dir() and not arch.exists())
        self.assertEqual(list((self.home / "archive").iterdir()), [])
        self.assertEqual([p.name for p in (self.home / "tickets").iterdir()], ["PROJ-1-login"])

        # Consecutive identical runs: zero moves, zero archive: noise, README.md mtime untouched
        readme = self.home / "README.md"
        mtime_before = readme.stat().st_mtime_ns
        code, out = self.sync("PROJ-1")
        self.assertEqual(code, 0)
        self.assertNotIn("archive:", out)
        self.assertEqual(readme.stat().st_mtime_ns, mtime_before)

    def test_live_run_marker_blocks_archiving_until_stopped_or_expired(self):
        import time

        from qa_sdet import ops

        t1 = self.make_ticket("PROJ-1-login", "PROJ-1", with_report=False)
        ops.marker_start(self.proj, run_dir=t1, slug="form")
        code, err = self.sync()
        self.assertEqual(code, 0)
        self.assertTrue(t1.is_dir())
        self.assertFalse((self.home / "archive").exists())
        self.assertIn("archive: skipped archive of tickets/PROJ-1-login (a run is active in it)", err)

        # Expired marker no longer blocks archiving
        ops.marker_start(self.proj, t=time.time() - (workspace.MARKER_HOURS + 1) * 3600, run_dir=t1, slug="form")
        code, _ = self.sync()
        self.assertEqual(code, 0)
        self.assertFalse(t1.exists())
        self.assertTrue((self.home / "archive/PROJ-1-login").is_dir())

        # Restore, start marker, stop marker -> archives cleanly
        self.sync("PROJ-1")
        ops.marker_start(self.proj, run_dir=t1, slug="form")
        self.assertEqual(cli("marker", "stop", str(self.proj))[0], 0)
        code, _ = self.sync()
        self.assertEqual(code, 0)
        self.assertFalse(t1.exists())
        self.assertTrue((self.home / "archive/PROJ-1-login").is_dir())

    def test_an_archived_folder_of_a_stopped_batch_comes_back_with_its_approvals_pending(self):
        """#202: a session stopped mid-batch and its marker expired; the inbox archived that ticket's folder before the
        next dispatch, which ended the batch but could not reset a folder that was gone. Restored, its approvals were
        still approved and the next dispatch went through unasked. Archiving ends the batch's decisions."""
        import time

        from qa_sdet import ops

        t1 = self.make_ticket("PROJ-1-login", "PROJ-1", with_report=False)
        t2 = self.make_ticket("PROJ-2", "PROJ-2", with_report=False)
        plan = json.loads(run_folder.plan(t1).read_text())
        item = {"id": "AP-1", "kind": "data_change", "status": "approved", "cases": ["TC-1"], "target": "Zone 1"}
        plan["approvals"] = {"reviewed": True, "items": [item]}
        run_folder.plan(t1).write_text(json.dumps(plan))
        ops.marker_start(self.proj, run_dir=t1, slug="form", t=time.time() - 9 * 3600)
        self.sync("PROJ-2")  # PROJ-1 done: archived
        self.assertFalse(t1.exists())
        self.assertFalse(ops._end_dead_batch(t2.resolve()))
        self.sync("PROJ-1", "PROJ-2")  # reopened and the user's: restored
        self.assertTrue(t1.is_dir())
        self.assertFalse(ops._end_dead_batch(t1.resolve()))
        block = json.loads(run_folder.plan(t1).read_text())["approvals"]
        self.assertEqual((block["reviewed"], block["items"][0]["status"]), (False, "pending"))

    def test_symlinks_are_never_followed_or_moved(self):
        outside = self.t / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("keep")

        # Symlinked archive/ refuses reconciliation and touches nothing outside
        t1 = self.make_ticket("PROJ-1-login", "PROJ-1", with_report=False)
        (self.home / "archive").symlink_to(outside)
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin="[]")
        self.assertEqual(code, 0)
        self.assertIn("archive: skipped reconciliation", out)
        self.assertTrue(t1.is_dir())
        self.assertEqual([p.name for p in outside.iterdir()], ["secret.txt"])
        (self.home / "archive").unlink()

        # Symlink entry inside tickets/ and archive/ is ignored and never moved
        (self.home / "tickets/PROJ-8-link").symlink_to(outside)
        (self.home / "archive").mkdir(mode=0o700)
        (self.home / "archive/PROJ-9-link").symlink_to(outside)
        code, _ = self.sync("PROJ-1", "PROJ-9")
        self.assertEqual(code, 0)
        self.assertTrue((self.home / "tickets/PROJ-8-link").is_symlink())
        self.assertTrue((self.home / "archive/PROJ-9-link").is_symlink())
        self.assertFalse((self.home / "tickets/PROJ-9-link").exists())
        self.assertFalse((self.home / "archive/PROJ-8-link").exists())
        self.assertEqual([p.name for p in outside.iterdir()], ["secret.txt"])

        # Symlinked tickets/ refuses reconciliation cleanly
        other_proj = self.t / "proj2"
        other_proj.mkdir()
        (other_proj / "qa-out").mkdir()
        (other_proj / "qa-out/tickets").symlink_to(outside)
        code, out, _ = cli("inbox", str(other_proj), "--stdin", stdin="[]")
        self.assertEqual(code, 0)
        self.assertIn("archive: skipped reconciliation", out)
        self.assertEqual([p.name for p in outside.iterdir()], ["secret.txt"])

        # Symlinked qa-out/ itself fails with exit 2 before touching anything
        link_proj = self.t / "proj3"
        link_proj.mkdir()
        (link_proj / "qa-out").symlink_to(outside)
        code, _, err = cli("inbox", str(link_proj), "--stdin", stdin="[]")
        self.assertEqual(code, 2)
        self.assertIn("not a folder", err)
        self.assertEqual([p.name for p in outside.iterdir()], ["secret.txt"])

    def test_restore_creates_missing_tickets_dir_and_rename_errors_skip_gracefully(self):
        import errno
        import os

        # Restoring into a qa-out/ without tickets/ yet creates tickets/ (0o700) lazily
        arch = self.rundir("archive/PROJ-1-login", plan=self.ticket_plan("PROJ-1"))
        self.assertFalse((self.home / "tickets").exists())
        code, err = self.sync("PROJ-1")
        self.assertEqual(code, 0)
        self.assertFalse(arch.exists())
        self.assertTrue((self.home / "tickets/PROJ-1-login").is_dir())
        self.assertEqual(stat.S_IMODE((self.home / "tickets").stat().st_mode), 0o700)
        self.assertIn("restored 1 to qa-out/tickets/ (PROJ-1-login)", err)

        # An OSError (e.g. EXDEV cross-device mount) on one rename skips it without aborting other moves or inbox
        t2 = self.make_ticket("PROJ-2-ok", "PROJ-2", with_report=False)
        real_rename = os.rename

        def flaky(src, dst):
            if Path(src).name == "PROJ-1-login":
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            real_rename(src, dst)

        with mock.patch("os.rename", side_effect=flaky):
            code, out = self.sync()
        err = out
        self.assertEqual(code, 0)
        self.assertIn("No open tickets", out)
        self.assertTrue((self.home / "tickets/PROJ-1-login").is_dir())
        self.assertFalse(t2.exists())
        self.assertTrue((self.home / "archive/PROJ-2-ok").is_dir())
        self.assertIn("archived 1 to qa-out/archive/ (PROJ-2-ok)", err)
        self.assertIn("archive: skipped archive of tickets/PROJ-1-login", err)


class Prep(Base):
    """`qa-mem prep`: single deterministic read-only ticket+plan+rules+memory context bundle."""

    def test_prep_bundles_acli_ac_field_comments_rules_plan_and_scrubs(self):

        from support import PLAN, done

        self.config(
            jiraProject="PROJ", jiraKeyPrefix="PROJ", jiraAcField="customfield_10042", qaBaseUrl="https://qa.example"
        )
        (self.proj / "qa-rules.md").write_text("never click Confirm\n")
        self.rundir(
            "2026-11-23-plan-PROJ-1",
            plan={**PLAN, "kind": "plan", "tickets": [PLAN["tickets"][0]], "cases": PLAN["cases"][:2]},
        )
        view_json = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed", "customfield_10042": "Max 130"}})
        comm_json = json.dumps(
            {
                "comments": [
                    {
                        "author": {"displayName": "Dev"},
                        "created": "2026-11-24",
                        "body": {
                            "type": "doc",
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": "See token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk",
                                        }
                                    ],
                                }
                            ],
                        },
                    }
                ]
            }
        )
        calls = []
        fake = acli({"PROJ-1": done(0, out=view_json)}, {"PROJ-1": done(0, out=comm_json)}, calls)
        with (
            fake_acli(fake),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["keys"], ["PROJ-1"])
        self.assertTrue(data["acli"])
        view_call = next(c for c in calls if "view" in c)
        self.assertIn("customfield_10042", view_call[view_call.index("--fields") + 1])
        self.assertEqual(data["tickets"][0]["fields"]["customfield_10042"], "Max 130")
        self.assertEqual(data["tickets"][0]["comments"][0]["body"], "See token [REDACTED-JWT]")
        self.assertNotIn("eyJhbGci", out)
        self.assertIn("[REDACTED-JWT]", out)
        self.assertIn("never click Confirm", data["rules"])
        self.assertIsNotNone(data["plan_state"]["reusable_plan"])

    def test_prep_takes_qa_rules_as_the_brief_does_blank_lines_first_then_the_cap(self):
        """doctor counts the stripped text against RULES_CAP, as the brief cuts it: prep must not lose rules that fit."""

        from support import done

        self.config(jiraProject="PROJ", jiraKeyPrefix="PROJ", qaBaseUrl="https://qa.example")
        rules = "r" * workspace.RULES_CAP
        (self.proj / "qa-rules.md").write_text("\n\n\n" + rules + "\n")
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed"}})
        fake = acli({"PROJ-1": done(0, out=view)}, {"PROJ-1": done(0, out=json.dumps({"comments": []}))})
        with (
            fake_acli(fake),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["rules"], rules)

    def test_prep_keeps_of_a_linked_issue_what_a_plan_reads(self):
        """Found live: prep was 31 KB for a ticket with 5 links: Jira gives each linked issue its status, priority and
        type as objects with their icon URLs. A plan reads its key, summary, status and how it is linked."""

        from support import done

        self.config(jiraProject="PROJ", jiraKeyPrefix="PROJ", qaBaseUrl="https://qa.example")
        icon = {"self": "https://jira.example/rest/api/3/x/1", "iconUrl": "https://jira.example/images/icon.svg"}
        other = lambda key, summary, status: {
            "id": "1",
            "key": key,
            "self": f"https://jira.example/rest/api/3/issue/{key}",
            "fields": {
                "summary": summary,
                "status": {**icon, "name": status, "statusCategory": {**icon, "key": "done", "colorName": "green"}},
                "priority": {**icon, "name": "High"},
                "issuetype": {**icon, "name": "Bug", "subtask": False, "avatarId": 1},
            },
        }
        kind = {"id": "10000", "name": "Blocks", "inward": "is blocked by", "outward": "blocks", "self": icon["self"]}
        links = [
            {"id": "1", "self": icon["self"], "type": kind, "outwardIssue": other("PROJ-7", "Sort breaks", "Done")},
            {"id": "2", "self": icon["self"], "type": kind, "inwardIssue": other("PROJ-9", "Date filter", "In QA")},
            {"id": "3", "type": {"name": "Relates"}, "inwardIssue": {"key": "PROJ-11"}},  # a link Jira trimmed itself
            "PROJ-12",
        ]
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed", "issuelinks": links}})
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            json.loads(out)["tickets"][0]["fields"]["issuelinks"],
            [
                {"type": "blocks", "key": "PROJ-7", "summary": "Sort breaks", "status": "Done"},
                {"type": "is blocked by", "key": "PROJ-9", "summary": "Date filter", "status": "In QA"},
                {"type": "Relates", "key": "PROJ-11", "summary": "", "status": ""},
            ],
        )
        self.assertNotIn("iconUrl", out)

    def test_prep_fallback_without_acli_and_custom_field_retry(self):

        from support import done

        self.config(jiraKeyPrefix="PROJ", jiraAcField="customfield_99999")
        with fake_acli(installed=False):
            code, out, err = cli("prep", str(self.proj), "12")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual((data["keys"], data["acli"], data["tickets"]), (["PROJ-12"], False, []))
        # Retry without custom field when acli rejects it
        calls = []
        retry = [
            done(1, err="unknown field customfield_99999"),
            done(0, out=json.dumps({"key": "PROJ-12", "fields": {"summary": "Ok"}})),
        ]
        with (
            fake_acli(acli({"PROJ-12": retry}, calls=calls)),
        ):
            code, out, err = cli("prep", str(self.proj), "12")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["tickets"][0]["fields"]["summary"], "Ok")
        views = [c for c in calls if "view" in c]
        self.assertIn("customfield_99999", " ".join(views[0]))
        self.assertNotIn("customfield_99999", " ".join(views[1]))

    def test_prep_flattens_adf_description_and_ac_field(self):
        """Jira Cloud returns description and custom fields as ADF trees: prep gives them as text, words not glued."""

        from support import done

        self.config(jiraKeyPrefix="PROJ", jiraAcField="customfield_10042")
        para = lambda *nodes: {"type": "paragraph", "content": list(nodes)}
        txt = lambda t: {"type": "text", "text": t}
        desc = {
            "type": "doc",
            "content": [
                para(
                    txt("Owner "),
                    {"type": "mention", "attrs": {"id": "1", "text": "@Ann"}},
                    txt(" see "),
                    {"type": "inlineCard", "attrs": {"url": "https://wiki.example/x"}},
                ),
                para(
                    {"type": "status", "attrs": {"text": "IN REVIEW"}},
                    txt(" due "),
                    {"type": "date", "attrs": {"timestamp": "1795478400000"}},
                ),
                {
                    "type": "table",
                    "content": [
                        {
                            "type": "tableRow",
                            "content": [
                                {"type": "tableHeader", "content": [para(txt("Field"))]},
                                {"type": "tableCell", "content": [para(txt("Max"))]},
                            ],
                        }
                    ],
                },
            ],
        }
        acs = {
            "type": "doc",
            "content": [
                {
                    "type": "bulletList",
                    "content": [
                        {"type": "listItem", "content": [para(txt("Saves 130"))]},
                        {"type": "listItem", "content": [para(txt("Rejects 131"))]},
                    ],
                }
            ],
        }
        view = json.dumps(
            {"key": "PROJ-1", "fields": {"summary": "Speed", "description": desc, "customfield_10042": acs}}
        )
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        fields = json.loads(out)["tickets"][0]["fields"]
        self.assertEqual(
            fields["description"], "Owner @Ann see https://wiki.example/x\nIN REVIEW due 2026-11-24\nField | Max"
        )
        self.assertEqual(fields["customfield_10042"], "- Saves 130\n- Rejects 131")

    def test_prep_keeps_the_blocks_of_any_adf_container_apart(self):
        """Action items, decisions and an expand inside a table cell hold blocks too: their words were glued
        ("Saves 130Rejects 131"), so two AC read as one."""

        from support import done

        self.config(jiraKeyPrefix="PROJ", jiraAcField="customfield_10042")
        para = lambda *nodes: {"type": "paragraph", "content": list(nodes)}
        txt = lambda t: {"type": "text", "text": t}
        items = lambda kind, *texts: {
            "type": kind + "List",
            "content": [{"type": kind + "Item", "content": [txt(t)]} for t in texts],
        }
        cell = {
            "type": "tableCell",
            "content": [{"type": "nestedExpand", "content": [para(txt("Max")), para(txt("130"))]}],
        }
        desc = {
            "type": "doc",
            "content": [
                items("decision", "Units are km/h", "Limit per zone"),
                {"type": "table", "content": [{"type": "tableRow", "content": [cell]}]},
            ],
        }
        acs = {"type": "doc", "content": [items("task", "Saves 130", "Rejects 131")]}
        view = json.dumps(
            {"key": "PROJ-1", "fields": {"summary": "Speed", "description": desc, "customfield_10042": acs}}
        )
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        fields = json.loads(out)["tickets"][0]["fields"]
        self.assertEqual(fields["description"], "Units are km/h\nLimit per zone\nMax\n130")
        self.assertEqual(fields["customfield_10042"], "Saves 130\nRejects 131")

    def test_prep_context_matches_the_ticket_text(self):
        """Not 70 routes and every bug: the routes, facts and bugs the ticket's words point at, status kept."""

        from support import done, run

        from qa_sdet import core, ingest

        self.config(jiraKeyPrefix="PROJ")
        con = core.connect()
        r = lambda route, **page: {**run(**page), "target": route, "pages": [{"route": route, **page}]}
        ingest.ingest(
            con,
            {
                **r("/zones", facts=[{"kind": "rule", "text": "Corridor dates display in UTC"}]),
                "bugs": [
                    {
                        "route": "/zones",
                        "title": "Date filter drops the last day",
                        "symptom": "filter end date excluded",
                    }
                ],
            },
        )
        ingest.ingest(
            con,
            {
                **r("/form", facts=[{"kind": "rule", "text": "Speed max 130"}]),
                "bugs": [{"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved"}],
            },
        )
        con.close()
        view = json.dumps(
            {
                "key": "PROJ-1",
                "fields": {
                    "summary": "Date filter timezone rollover on speed zones",
                    "description": "On /zones the end date filter is off by one day.",
                },
            }
        )
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        ctx = json.loads(out)["context"]
        self.assertEqual(ctx["candidate_routes"][0]["route"], "/zones")
        self.assertTrue(any("Corridor dates" in x for x in ctx["relevant_facts"]))
        self.assertTrue(any("OPEN" in x and "Date filter drops" in x for x in ctx["relevant_bugs"]))
        self.assertFalse(any("Speed accepts 131" in x for x in ctx["relevant_bugs"]))
        self.assertIn("bugs_open", json.loads(out))  # the full lists stay while the tickets have no run yet

    def test_prep_names_the_workspace_siblings_whose_commits_name_the_ticket(self):
        from support import done, git, git_repo

        ws = Path(self.tmp.name) / "ws"
        api = git_repo(ws / "api", {"Z.cs": "class Z {}\n"})
        git(api, "commit", "-q", "--allow-empty", "-m", "PROJ-1 fix the zone end date")
        git_repo(ws / "web", {"a.ts": "export const a = 1;\n"})
        self.config(jiraKeyPrefix="PROJ", sourceRoots=[str(ws)])
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Zones end date"}})
        with fake_acli(acli({"PROJ-1": done(0, out=view)})):
            source = json.loads(cli("prep", str(self.proj), "1")[1])["source"]
        self.assertEqual(
            [(s["repo"], [c["subject"] for c in s["commits"]]) for s in source["sibling_commits"]["PROJ-1"]],
            [(str(api.resolve()), ["PROJ-1 fix the zone end date"])],
        )
        self.config(jiraKeyPrefix="PROJ")  # no sourceRoots: --workspace names the folder for this call
        with fake_acli(acli({"PROJ-1": done(0, out=view)})):
            none = json.loads(cli("prep", str(self.proj), "1")[1])["source"]
            code, out, _ = cli("prep", str(self.proj), "1", "--workspace", str(ws))
        self.assertNotIn("sibling_commits", none)
        self.assertEqual(
            [s["repo"] for s in json.loads(out)["source"]["sibling_commits"]["PROJ-1"]], [str(api.resolve())]
        )
        code, _, err = cli("prep", str(self.proj), "--query", "zones end date", "--workspace", str(ws))
        self.assertEqual((code, "--workspace needs a ticket" in err), (2, True))

    def test_prep_reads_the_issue_type_comments_and_linked_summaries(self):
        """A Defect fix's repro often sits only in a comment or a linked ticket: those words reach memory's lookup,
        the view asks for the issue type, and the plan's skeleton carries it as a name (not Jira's icon object)."""
        from support import done, run

        from qa_sdet import core, ingest

        self.config(jiraKeyPrefix="PROJ")
        con = core.connect()
        for route in ("/zones", "/form"):
            ingest.ingest(con, {**run(), "target": route, "pages": [{"route": route, "name": route[1:]}]})
        con.close()
        fields = {
            "summary": "Saving fails",
            "description": "It breaks.",
            "issuetype": {"name": "Bug", "iconUrl": "https://qa.example.com/icon.png"},
            "issuelinks": [{"type": {"outward": "relates to"}, "outwardIssue": {"key": "PROJ-9",
                            "fields": {"summary": "Corridor export on /form"}}}],
        }  # fmt: skip
        comments = {"PROJ-1": done(0, out=json.dumps([{"author": "QA", "body": "Repro: open /zones, pick a zone"}]))}
        calls = []
        with fake_acli(acli({"PROJ-1": done(0, out=json.dumps({"key": "PROJ-1", "fields": fields}))}, comments, calls)):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        view = next(c for c in calls if c[1:4] == ["jira", "workitem", "view"])
        self.assertIn("issuetype", view[view.index("--fields") + 1].split(","))
        self.assertEqual(data["tickets"][0]["fields"]["issuetype"], "Bug")
        self.assertEqual(data["plan_skeleton"]["tickets"][0]["issue_type"], "Bug")
        routes = [x["route"] for x in data["context"]["candidate_routes"]]
        self.assertIn("/zones", routes)  # named only in a comment
        self.assertIn("/form", routes)  # named only in a linked ticket's summary

    def test_ticket_text_keeps_the_last_ten_comments_capped(self):
        from qa_sdet import jira

        t = {"fields": {"summary": "S"}, "comments": [{"body": f"c{i} " + "x" * 900} for i in range(15)]}
        text = jira.ticket_text([t])
        self.assertNotIn("c4 ", text)
        self.assertIn("c5 ", text)
        self.assertIn("c14 ", text)
        self.assertLess(len(text), 6000)
        self.assertEqual(jira.ticket_text([{"fields": {"summary": "S"}}]), "S")  # no comments: as before

    def test_a_signed_out_acli_is_said_from_its_first_failed_call(self):

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        signed_out = done(1, err="Error: you are not logged in; run acli jira auth login")
        with (
            fake_acli(acli({"PROJ-1": signed_out}, {"PROJ-1": signed_out})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        data = json.loads(out)
        self.assertEqual((code, data["acli"], data["tickets"]), (0, False, []))
        self.assertIn("not logged in", data["acli_error"])
        missing = done(1, err="Error: issue PROJ-1 does not exist")  # a ticket's own error stays on the ticket
        with (
            fake_acli(acli({"PROJ-1": missing})),
        ):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        self.assertEqual((data["acli"], "acli_error" in data), (True, False))
        self.assertIn("does not exist", data["tickets"][0]["error"])

    def test_prep_gives_the_plans_skeleton_the_missing_config_and_the_top_routes_rules(self):
        """What the main session wrote and looked up by hand after prep: the plan's created time and each ticket's
        source_snapshot, the config keys a run needs and lacks, and the rules and endpoints of the routes the tickets
        point at (no `qa-mem code` turn per route)."""

        from support import done, run

        from qa_sdet import core, ingest

        self.config(jiraKeyPrefix="PROJ", qaBaseUrl="https://qa.example", browser="chrome", sectionHosts=["/workspace"])
        con = core.connect()
        ingest.ingest(con, {**run(), "target": "/zones", "pages": [{"route": "/zones", "name": "Zones"}]})
        with con:
            for kind, label, value in (
                ("rule", "end date", "after start"),
                ("api", "GET api/zones", "list"),
                ("locator", "Save", "#s"),
            ):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    ("/zones", kind, label, value, "src/Z.jsx:1", "/repo", "frontend", core.now(), "src/Z.jsx"),
                )
        con.close()
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Zones end date", "description": "On /zones"}})
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        skel = data["plan_skeleton"]
        self.assertEqual(skel["kind"], "plan")
        self.assertRegex(skel["created"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(skel["env"], {"url": "https://qa.example", "browser": "chrome"})
        self.assertEqual(skel["tickets"][0]["key"], "PROJ-1")
        self.assertEqual(skel["tickets"][0]["source_snapshot"], data["tickets"][0]["source_snapshot"])
        for key in ("allowedHosts", "ssoHost", "jiraProject", "buildSource"):
            self.assertIn(key, data["config_missing"])
        self.assertNotIn("qaBaseUrl", data["config_missing"])
        self.assertEqual(data["config"]["sectionHosts"], ["/workspace"])  # the plan names its sections (ADR 0015)
        code = data["context"]["code"]["/zones"]
        self.assertEqual(sorted(code), ["[api] GET api/zones: list", "[rule] end date: after start"])  # no locator

    def test_prep_route_code_ranks_by_the_tickets_words_and_keeps_backend_rules(self):
        """Roadmap 1.2.4: a busy page's 60 frontend rows no longer push the linked server rules out of its 40, and the
        rows the ticket's words name come first."""
        from qa_sdet import core, inbox

        con = core.connect()
        with con:
            con.execute("INSERT INTO pages(route) VALUES('/zones')")
            rows = [("/zones", "rule", f"field {i:02}", "required", "frontend") for i in range(60)]
            rows += [("/zones", "api", "save", "POST /api/zones", "frontend")]
            rows += [("*", "rule", f"POST /api/zones check {i}", "server rule", "backend") for i in range(20)]
            rows += [("/zones", "rule", "corridor width", "max 5", "frontend")]
            for page, kind, label, value, area in rows:
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, kind, label, value, "src/Z.jsx:1", "/repo", area, core.now(), "src/Z.jsx"),
                )
        code = inbox._route_code(con, ["/zones"], ["corridor"])["/zones"]
        con.close()
        self.assertEqual(len(code), 40)
        self.assertTrue(code[0].startswith("[rule] corridor width"), code[:2])
        self.assertEqual(sum("server rule" in x for x in code), 15)

    def test_prep_adds_route_risk_open_questions_and_memory_state(self):
        """Roadmap 1.2.3-4: the candidate routes' risk, the open questions on them, the deployed build, the last tenant
        and how far the code map is behind its repos reach the plan in prep's context."""
        from support import done

        from qa_sdet import core, ingest

        self.config(jiraKeyPrefix="PROJ")
        con = core.connect()
        ingest.ingest(
            con,
            {"run_id": "r1", "build": "2.0", "target": "/zones", "env": {"tenant": "North"},
             "pages": [{"route": "/zones", "name": "Zones"}],
             "bugs": [{"route": "/zones", "title": "End date lost", "symptom": "lost", "severity": "HIGH"}]},
        )  # fmt: skip
        with con:
            con.execute(
                "INSERT INTO questions(page, text, status, last_seen) VALUES('/zones', 'Is 0 valid?', 'open', 't')"
            )
        con.close()
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Zones end date", "description": "On /zones"}})
        with fake_acli(acli({"PROJ-1": done(0, out=view)})):
            ctx = json.loads(cli("prep", str(self.proj), "1")[1])["context"]
        self.assertEqual(ctx["route_risk"][0]["route"], "/zones")
        self.assertEqual(ctx["route_risk"][0]["open_bugs"], 1)
        self.assertTrue(any("Is 0 valid?" in x for x in ctx["open_questions"]))
        self.assertEqual((ctx["deployed_build"], ctx["last_tenant"]), ("2.0", "North"))
        self.assertNotIn("codemap_behind", ctx)  # no code map from git: nothing to say

    def test_prep_memory_reads_stay_fast_on_a_busy_database(self):
        """Roadmap 1.2: the context prep adds (ticket_context, route_risk, the code rows) stays under 150 ms on a
        500-row memory, without acli (whose ~2 s dominates prep on a real laptop)."""
        import time

        from qa_sdet import core, inbox, ingest, memory

        con = core.connect()
        for i in range(100):
            ingest.ingest(
                con,
                {"run_id": f"r{i}", "build": "2.0", "target": f"/p{i}",
                 "pages": [{"route": f"/p{i}", "facts": [{"kind": "rule", "text": f"zone {i} limit {i % 7}"}],
                            "states": [{"key": f"tab: T{i}", "status": "seen"}]}],
                 "bugs": [{"route": f"/p{i}", "title": f"zone bug {i}", "symptom": "s", "severity": "LOW"}]},
            )  # fmt: skip
        with con:
            for i in range(300):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (f"/p{i % 100}", "rule", f"zone field {i}", "required", "src/P.jsx:1", "/repo", "frontend", "t", "src/P.jsx"),
                )  # fmt: skip
        times = []
        for _ in range(5):
            t0 = time.perf_counter()
            ctx = memory.ticket_context(con, "Zone limit on /p3 and /p7 zone field")
            routes = [x["route"] for x in ctx["candidate_routes"]]
            inbox._route_code(con, routes, ctx["terms"])
            inbox._memory_state(con, routes)
            times.append(time.perf_counter() - t0)
        con.close()
        self.assertLess(max(times), 0.150, times)  # the first, cold read included

    def zones_map(self):
        """The memory DB with a /zones page and its code-map rows in repo self.proj/app, as qa-init leaves it."""
        from support import run

        from qa_sdet import core, ingest

        repo = self.proj / "app"
        repo.mkdir(exist_ok=True)
        con = core.connect()
        ingest.ingest(con, {**run(), "target": "/zones", "pages": [{"route": "/zones", "name": "Zones"}]})
        with con:
            for page, kind, label, value in (
                ("/zones", "rule", "end date", "after start"),
                ("/zones", "api", "GET /api/zones", "list"),
                ("/reports", "api", "GET /api/zones", "list"),
            ):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, kind, label, value, "src/Z.jsx:1", str(repo), "frontend", core.now(), "src/Z.jsx"),
                )
        con.close()
        return repo

    def test_prep_gives_the_source_folders_and_code_map_with_the_ticket(self):  # one call: no trace-context turn

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        repo, other = self.zones_map(), self.proj / "other-repo"
        other.mkdir()
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Zones end date", "description": "On /zones"}})
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1", "--repo", str(other))
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["keys"], ["PROJ-1"])  # every key prep gave before is still there
        self.assertIn("plan_skeleton", data)
        src = data["source"]
        self.assertEqual(
            sorted(src),
            ["codemap_hits", "prior_traces", "repos", "sharing_pages", "suggested_locations", "terms", "warnings"],
        )
        self.assertEqual(src["prior_traces"], [])
        self.assertEqual(src["suggested_locations"], [])
        paths = {r["path"]: r["sources"] for r in src["repos"]}
        self.assertIn("arg", paths[str(other.resolve())])
        self.assertIn("codemap", paths[str(repo.resolve())])
        self.assertTrue(any(h["page"] == "/zones" for h in src["codemap_hits"]))
        self.assertIn("/reports", src["sharing_pages"]["/zones"])
        traced = json.loads(cli("trace-context", str(self.proj), "--query", "zones", "--repo", str(other))[1])
        self.assertEqual(src["repos"], traced["repos"])  # one source discovery for prep and the read-only trace
        code, out, err = cli("prep", str(self.proj), "1", "--repo", str(self.proj / "no-such-folder"))
        self.assertEqual(code, 2)
        self.assertIn("--repo", err)

    def test_prep_plans_from_a_description_with_no_jira(self):  # natural-language planning: no key, no acli

        self.zones_map()
        with fake_acli(acli({})) as ran:
            code, out, err = cli("prep", str(self.proj), "--query", "zone end date must be after start")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(
            (data["keys"], data["tickets"], data["plan_state"], data["plan_skeleton"]), ([], [], None, None)
        )
        self.assertTrue(any(c["route"] == "/zones" for c in data["context"]["candidate_routes"]))
        for k in ("rules", "routes", "bugs_open", "bugs_fixed", "source"):
            self.assertIn(k, data)
        self.assertFalse([c for c in ran.call_args_list if c.args[0][0] != "git"])  # no acli call
        self.assertEqual(cli("prep", str(self.proj))[0], 2)  # neither a ticket nor a query
        self.assertEqual(cli("prep", str(self.proj), "--query", " ")[0], 2)

    def test_prep_seeds_sharing_pages_from_candidate_routes(self):
        from support import run

        from qa_sdet import core, ingest

        repo = self.proj / "app"
        repo.mkdir(exist_ok=True)
        con = core.connect()
        ingest.ingest(
            con,
            {
                **run(),
                "target": "/settings",
                "pages": [
                    {
                        "route": "/settings",
                        "name": "Settings",
                        "facts": [{"kind": "ui", "text": "dropdown options use catalog labels", "source": "observed"}],
                    }
                ],
            },
        )
        with con:
            for page in ("/settings", "/audit"):
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        page,
                        "api",
                        "GET /api/prefs",
                        "list",
                        "src/P.jsx:1",
                        str(repo),
                        "frontend",
                        core.now(),
                        "src/P.jsx",
                    ),
                )
        con.close()
        code, out, err = cli("prep", str(self.proj), "--query", "catalog labels")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertTrue(any(c["route"] == "/settings" for c in data["context"]["candidate_routes"]))
        self.assertEqual(data["source"]["codemap_hits"], [])  # matched via memory candidate_routes, not codemap_hits
        self.assertIn("/audit", data["source"]["sharing_pages"]["/settings"])

    def test_a_ticket_tested_before_with_no_drift_gets_no_global_route_and_bug_lists(self):

        from support import PLAN1, RUN1, done

        self.config(jiraKeyPrefix="PROJ")
        self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed limit form"}})
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        self.assertTrue(data["plan_state"]["latest_run"]["has_runs"])
        for gone in ("routes", "bugs_open", "bugs_fixed"):
            self.assertNotIn(gone, data)

    def test_prep_fingerprints_tickets_and_a_changed_ticket_is_fully_retested(self):
        """Its requirements changed in Jira since the run: its earlier passes were checked against the old ones."""

        from support import PLAN, done

        self.config(jiraKeyPrefix="PROJ")
        plan = {
            **PLAN,
            "tickets": [
                {
                    **PLAN["tickets"][0],
                    "source_snapshot": {"fields_sha1": "old", "captured_at": "2026-11-20T00:00:00Z"},
                },
                {**PLAN["tickets"][1]},
            ],
        }
        runs = [
            (
                "form",
                {
                    "target": "/form",
                    "status": "COMPLETED",
                    "build": "1",
                    "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "FAIL"}],
                },
            )
        ]
        self.rundir("2026-11-23-PROJ-1+PROJ-2", plan=plan, runs=runs)
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed limit form", "description": "Max is now 120"}})
        view2 = json.dumps({"key": "PROJ-2", "fields": {"summary": "Incident list"}})
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view), "PROJ-2": done(0, out=view2)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1", "2")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertRegex(data["tickets"][0]["source_snapshot"]["fields_sha1"], r"^[0-9a-f]{40}$")
        drift = data["plan_state"]["drift"]
        self.assertEqual(list(drift), ["PROJ-1"])  # PROJ-2 had no snapshot: nothing to compare
        self.assertEqual(drift["PROJ-1"]["prior_captured_at"], "2026-11-20T00:00:00Z")
        lr = data["plan_state"]["latest_run"]
        self.assertIn("TC-1", [c["id"] for c in lr["retest_cases"]])  # its pass is rerun
        self.assertNotIn("TC-1", [c["id"] for c in lr["passed_cases"]])

    def test_a_flipped_operator_or_sign_in_the_ticket_text_is_drift(self):
        """`<= 130` to `>= 130` changes what the ticket asks for; the fingerprint read punctuation as noise, so the
        earlier passes stayed carried against the old requirement. A snapshot an older version took is still read."""
        import hashlib

        from support import PLAN, done

        self.config(jiraKeyPrefix="PROJ")
        self.rundir(
            "PROJ-1",
            plan={**PLAN, "tickets": [PLAN["tickets"][0]], "cases": PLAN["cases"][:2]},
            runs=[
                (
                    "form",
                    {
                        "target": "/form",
                        "status": "COMPLETED",
                        "build": "1",
                        "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}],
                    },
                )
            ],
        )
        plan_file = run_folder.plan(self.proj / "qa-out/PROJ-1")

        def prep(description):
            view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed", "description": description}})
            with (
                fake_acli(acli({"PROJ-1": done(0, out=view)})),
            ):
                return json.loads(cli("prep", str(self.proj), "1")[1])

        def plan_from(snapshot):
            plan = json.loads(plan_file.read_text())
            plan["tickets"][0]["source_snapshot"] = snapshot
            plan_file.write_text(json.dumps(plan))

        plan_from(prep("Speed must be <= 130")["tickets"][0]["source_snapshot"])
        self.assertEqual(prep("Speed  must be <= 130 ")["plan_state"]["drift"], {})  # control: layout is no change
        for later in ("Speed must be >= 130", "Speed must be <= -130", "Speed must be <= 130!"):
            self.assertEqual(list(prep(later)["plan_state"]["drift"]), ["PROJ-1"], later)
        legacy = hashlib.sha1(b"speed\nspeed must be 130\n", usedforsecurity=False).hexdigest()  # the old fingerprint
        plan_from({"fields_sha1": legacy, "captured_at": "2026-11-20T00:00:00Z"})
        self.assertEqual(prep("Speed must be <= 130")["plan_state"]["drift"], {})  # same text: no drift from the format
        self.assertEqual(list(prep("Speed must be 120")["plan_state"]["drift"]), ["PROJ-1"])

    def test_drift_is_found_however_the_plan_writes_the_ticket_key(self):
        """Case and spaces ignored, as plan-find reads the key: a plan key written `PROJ-1 ` hid the changed ticket,
        and its passes, checked against the old requirements, were carried."""

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        key = "PROJ-1 "
        snap = {"fields_sha1": "old", "captured_at": "2026-11-20T00:00:00Z"}
        plan = {
            **PLAN1,
            "tickets": [{**PLAN1["tickets"][0], "key": key, "source_snapshot": snap}],
            "cases": [{**c, "ticket": key} for c in PLAN1["cases"]],
        }
        self.rundir("PROJ-1", plan=plan, runs=[("form", RUN1)])
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed limit form", "description": "Max is now 120"}})
        with (
            fake_acli(acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        state = json.loads(out)["plan_state"]
        self.assertEqual(list(state["drift"]), ["PROJ-1"])
        self.assertEqual([c["id"] for c in state["latest_run"]["retest_cases"]], ["TC-1", "TC-2"])

    def test_prep_gives_its_plan_state_the_rules_and_every_source_folder_in_order(self):
        """Read while Jira and the source folders are (the ticket bundle's `meanwhile`: tests/test_ticket_bundle.py)."""
        from support import done, git_repo

        self.config(jiraKeyPrefix="PROJ", sourcePaths=[str(self.t / "gone-src")])
        repo = self.zones_map()
        extra_repo = git_repo(self.t / "extra-repo", {"src/x.js": "export const x = 1;\n"})
        (self.proj / "qa-rules.md").write_text("never mutate prod\n")
        self.rundir("tickets/PROJ-1-zones", plan=PLAN1, runs=[("form", RUN1)])
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Zones end date", "description": "On /zones"}})
        with fake_acli(acli({"PROJ-1": done(0, out=view)})):
            code, out, err = cli("prep", str(self.proj), "1", "--repo", str(extra_repo))
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["keys"], ["PROJ-1"])
        self.assertEqual(data["rules"], "never mutate prod")
        self.assertTrue(data["plan_state"]["latest_run"]["has_runs"])
        paths = [r["path"] for r in data["source"]["repos"]]
        self.assertEqual(
            paths,
            [str(extra_repo), str(self.t / "gone-src"), str(repo.resolve()), str(self.proj.resolve())],
        )
        self.assertTrue(any("gone-src" in w for w in data["source"]["warnings"]))
        self.assertIn("/reports", data["source"]["sharing_pages"]["/zones"])


class Traceability(Rendering):
    """AC <-> case <-> evidence <-> bug both ways, requirement drift, one ticket out of a multi-ticket run, and trace."""

    def test_acs_name_their_bugs_and_bugs_their_cases(self):
        run = {
            **RUN1,
            "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "FAIL", "bug": "BUG-1"}],
            "bugs": [
                {
                    "route": "/form",
                    "title": "Speed accepts 131",
                    "severity": "HIGH",
                    "classification": "CONFIRMED",
                    "draft_path": "bugs/BUG-1.md",
                }
            ],
        }
        d, r = self.render_run([("form", run)], plan=PLAN1_ANSWERED)
        self.assertRegex(r, r"\| TC-2 Reject 131 \(AC-2\) \| ❌ Failed \| .*\(BUG-1\) \|")  # its bug
        self.assertIn("### BUG-1 Speed accepts 131 · HIGH\n\nOn /form, found by TC-2.\n", r)  # its case
        h = self.handoff(d)
        self.assertIn("### BUG-1 Speed accepts 131 (HIGH, CONFIRMED)\n\n- Page /form · found by TC-2 (AC-2)\n", h)

    def test_a_ticket_whose_requirements_changed_says_so(self):
        plan = {
            **PLAN1_ANSWERED,
            "tickets": [{**PLAN1["tickets"][0], "drift": "description changed in Jira since 2026-11-20"}],
        }
        d, r = self.render_run([("form", RUN1)], plan=plan)
        self.assertIn(
            "\n\n⚠️ PASS WITH NOTES · build 1.42 · 2026-11-23 · 2 of 2 cases passed · no bugs\n\n"
            "requirements changed: description changed in Jira since 2026-11-20\n\n",
            self.handoff(d),
        )
        self.assertIn("\n**BLOCKED** · 2 of 2 tests passed · Tested 2 of 2 ticket ACs · no bugs\n", r)
        self.assertEqual(
            section(r, "What to do next").strip(),
            "1. Update the plan to PROJ-1's changed requirements, then retest it.",
        )
        self.assertIn(
            "- PROJ-1's requirements changed after the plan: description changed in Jira since 2026-11-20.\n",
            section(r, "Not checked"),
        )


if __name__ == "__main__":
    unittest.main()
