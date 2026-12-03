"""`qa-mem inbox`, `prep` and `trace` (qa_sdet.inbox): the open Jira tickets, one ticket's bundle, and each ticket's
latest run."""

import json
import stat
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import PLAN1, PLAN1_ANSWERED, RUN1, Base, Rendering, cli

from qa_sdet import core, inbox, runstate, workspace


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
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify 7 5")
        self.assertEqual((self.home / "INBOX.md").read_text(), out)  # in the project's qa-out
        self.assertTrue(out.startswith("# Jira inbox\n"))
        wrapped = {"issues": self.ACLI + [{"key": "OPS-9", "fields": {"summary": "Other", "updated": "2026-11-01"}}]}
        code, out, _ = cli(
            "inbox", str(self.proj), "--stdin", stdin=json.dumps(wrapped)
        )  # an object with `issues` works too
        rows = [ln for ln in out.splitlines() if ln.startswith("| ")][1:]
        self.assertEqual([r.split(" | ")[0:2] for r in rows], [["| NEW", "OPS-9"], ["| ", "PROJ-7"], ["| ", "PROJ-5"]])
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify OPS-9")
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(self.ACLI))
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify 7 5")  # nothing new: top 3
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
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify PROJ-3 PROJ-4 PROJ-5")  # never run here
        moved = [{**items[0], "fields": {**items[0]["fields"], "status": {"name": "Ready for QA"}}}, *items[1:]]
        code, out, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(moved))
        self.assertIn("| CHANGED | PROJ-1 |", out)
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify PROJ-3 PROJ-4 PROJ-5")  # untested first
        code, out, _ = cli(
            "inbox", str(self.proj), "--stdin", stdin=json.dumps(moved[:2])
        )  # nothing untested: as before
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify PROJ-1")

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
        self.assertEqual(inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-4"}), {"PROJ-4": "analysis"})
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify PROJ-2 PROJ-3 PROJ-4")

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
        self.assertEqual(out.splitlines()[-1], nothing)
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items))[
            1
        ]  # one never run here: it is the one to test
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify PROJ-3")
        moved = {**passing[0], "fields": {**passing[0]["fields"], "status": {"name": "Ready for QA"}}}
        out = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps([moved, passing[1]]))[
            1
        ]  # a changed ticket still counts
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify PROJ-1")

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
        self.assertIn("No open tickets", out)
        self.assertEqual(out.splitlines()[-1], "Next: nothing to test")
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
                self.assertEqual(inbox.inbox_path(self.proj).read_text(), out)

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
        code, _, err = cli("inbox", str(self.proj), "--stdin", stdin="[]")
        self.assertEqual((code, err), (0, f"qa-mem inbox: wrote {self.home / 'INBOX.md'}\n"))  # where it went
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
        self.assertEqual(out.splitlines()[-1], "Next: /qa-sdet:qa-verify 7")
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
        self.assertEqual(out2.splitlines()[-1], "Next: /qa-sdet:qa-verify 7")
        # Next check: nothing new or changed -> Next skips ✅ PASS PROJ-5 and picks PROJ-7
        code, out3, _ = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(items2))
        self.assertEqual(code, 0)
        self.assertEqual(out3.splitlines()[-1], "Next: /qa-sdet:qa-verify 7")

    def test_last_qa_comes_from_a_newer_ticket_folder_over_an_older_combined_run(self):  # the new layout's re-run
        import os
        import time

        from support import PLAN

        ran = lambda *cases: [
            ("form", {"target": "/form", "build": "1", "status": "COMPLETED", "cases": [dict(c) for c in cases]})
        ]
        both = self.rundir(plan=PLAN, runs=ran({"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}))
        t = time.time() - 5000
        for f in (both, both / ".data/plan.json", both / ".data/run-form.json"):
            os.utime(f, (t, t))
        one = {**PLAN, "tickets": PLAN["tickets"][:1], "cases": PLAN["cases"][:2]}
        self.rundir("PROJ-1", plan=one, runs=ran({"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}))
        found = inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1", "PROJ-2"})
        self.assertEqual(found, {"PROJ-1": "✅ PASS", "PROJ-2": "⛔ BLOCKED"})  # PROJ-2 still from the combined run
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
        for f in (older, older / ".data/plan.json", older / ".data/run-form.json"):
            os.utime(f, (t, t))
        own = self.rundir("PROJ-1", plan=PLAN1_ANSWERED, runs=ran("FAIL"))
        last_qa = lambda: inbox._qa_verdicts_by_key(self.proj / "qa-out", {"PROJ-1"})
        self.assertEqual(last_qa(), {"PROJ-1": "❌ FAIL"})  # control
        for broken in ('{"kind": "ticket", "tickets": [', "[]"):
            (own / ".data/plan.json").write_text(broken)
            self.assertEqual(last_qa(), {"PROJ-1": "⛔ BLOCKED"})
        own.rename(own.with_name("PROJ-1-speed-limit-form"))  # named by its title: still the ticket's own folder
        self.assertEqual(last_qa(), {"PROJ-1": "⛔ BLOCKED"})
        d = {"runs": [("form", {})], "unread": [], "plan": []}
        for name, key in (("PROJ-1-speed-limit-form", "PROJ-1"), ("2026-11-24-PROJ-1", ""), ("plan-1", "")):
            self.assertEqual(inbox.unread_plan_key(self.proj / "qa-out" / name, d), key, name)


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

    def fake(self, calls, filed_status="In Progress"):
        from support import done

        def run(argv, **kw):
            if argv[0] == "git":  # qa-out made for INBOX.md: no repo here, nothing to exclude
                return done(128)
            calls.append(list(argv))
            if argv[1:4] != ["jira", "workitem", "search"]:
                raise AssertionError(f"not a search: {argv}")
            jql = argv[argv.index("--jql") + 1]
            if jql.startswith("key in ("):
                return done(0, out=json.dumps([{"key": "PROJ-80", "fields": {"status": {"name": filed_status}}}]))
            return done(0, out=json.dumps(Inbox.ACLI))

        return run

    def test_one_call_lists_the_inbox_and_syncs_the_filed_bugs(self):
        import subprocess

        from support import run

        from qa_sdet import ingest

        self.config(jiraKeyPrefix="PROJ", inboxJql='project = PROJ AND status = "Ready for QA"')
        calls = []
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls)),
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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=self.fake(calls)),
        ):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        sync = next(c for c in calls if c[c.index("--jql") + 1].startswith("key in ("))
        self.assertIn("--paginate", sync)
        self.assertIn("PROJ-80", sync[sync.index("--jql") + 1])
        self.assertIn("bug-sync:", out)

    def test_no_acli_or_a_signed_out_one_stops_with_what_to_do(self):
        import subprocess

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        with mock.patch("shutil.which", return_value=None):
            code, _, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 2)
        self.assertIn("acli", err)
        out_ = done(1, err="Error: unauthorized: run acli jira auth login")
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", return_value=out_),
        ):
            code, _, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 2)
        self.assertIn("acli jira auth login", err)


class Prep(Base):
    """`qa-mem prep`: single deterministic read-only ticket+plan+rules+memory context bundle."""

    def test_prep_bundles_acli_ac_field_comments_rules_plan_and_scrubs(self):
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=fake),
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
        import subprocess

        from support import done

        self.config(jiraProject="PROJ", jiraKeyPrefix="PROJ", qaBaseUrl="https://qa.example")
        rules = "r" * workspace.RULES_CAP
        (self.proj / "qa-rules.md").write_text("\n\n\n" + rules + "\n")
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed"}})
        fake = acli({"PROJ-1": done(0, out=view)}, {"PROJ-1": done(0, out=json.dumps({"comments": []}))})
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=fake),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["rules"], rules)

    def test_prep_keeps_of_a_linked_issue_what_a_plan_reads(self):
        """Found live: prep was 31 KB for a ticket with 5 links: Jira gives each linked issue its status, priority and
        type as objects with their icon URLs. A plan reads its key, summary, status and how it is linked."""
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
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
        import subprocess

        from support import done

        self.config(jiraKeyPrefix="PROJ", jiraAcField="customfield_99999")
        with mock.patch("shutil.which", return_value=None):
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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-12": retry}, calls=calls)),
        ):
            code, out, err = cli("prep", str(self.proj), "12")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["tickets"][0]["fields"]["summary"], "Ok")
        views = [c for c in calls if "view" in c]
        self.assertIn("customfield_99999", " ".join(views[0]))
        self.assertNotIn("customfield_99999", " ".join(views[1]))

    def test_prep_flattens_adf_description_and_ac_field(self):
        """Jira Cloud returns description and custom fields as ADF trees: prep gives them as text, words not glued."""
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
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
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        fields = json.loads(out)["tickets"][0]["fields"]
        self.assertEqual(fields["description"], "Units are km/h\nLimit per zone\nMax\n130")
        self.assertEqual(fields["customfield_10042"], "Saves 130\nRejects 131")

    def test_prep_context_matches_the_ticket_text(self):
        """Not 70 routes and every bug: the routes, facts and bugs the ticket's words point at, status kept."""
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        ctx = json.loads(out)["context"]
        self.assertEqual(ctx["candidate_routes"][0]["route"], "/zones")
        self.assertTrue(any("Corridor dates" in x for x in ctx["relevant_facts"]))
        self.assertTrue(any("OPEN" in x and "Date filter drops" in x for x in ctx["relevant_bugs"]))
        self.assertFalse(any("Speed accepts 131" in x for x in ctx["relevant_bugs"]))
        self.assertIn("bugs_open", json.loads(out))  # the full lists stay while the tickets have no run yet

    def test_prep_reads_every_ticket_at_once_and_asks_no_auth_status(self):
        """Found by the perf plan: prep asked `acli jira auth status`, then each ticket's view and comments one after
        another. The four calls of two tickets are in flight together (the fake lets none through until all four
        are), and none asks for the sign-in state."""
        import subprocess
        import threading

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        views = {k: done(0, out=json.dumps({"key": k, "fields": {"summary": k}})) for k in ("PROJ-1", "PROJ-2")}
        calls = []
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(
                subprocess, "run", side_effect=acli(views, calls=calls, barrier=threading.Barrier(4, timeout=10))
            ),
        ):
            code, out, err = cli("prep", str(self.proj), "1", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([t["fields"]["summary"] for t in json.loads(out)["tickets"]], ["PROJ-1", "PROJ-2"])
        self.assertEqual(len(calls), 4)

    def test_a_signed_out_acli_is_said_from_its_first_failed_call(self):
        import subprocess

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        signed_out = done(1, err="Error: you are not logged in; run acli jira auth login")
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": signed_out}, {"PROJ-1": signed_out})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        data = json.loads(out)
        self.assertEqual((code, data["acli"], data["tickets"]), (0, False, []))
        self.assertIn("not logged in", data["acli_error"])
        missing = done(1, err="Error: issue PROJ-1 does not exist")  # a ticket's own error stays on the ticket
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": missing})),
        ):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        self.assertEqual((data["acli"], "acli_error" in data), (True, False))
        self.assertIn("does not exist", data["tickets"][0]["error"])

    def test_prep_gives_the_plans_skeleton_the_missing_config_and_the_top_routes_rules(self):
        """What the main session wrote and looked up by hand after prep: the plan's created time and each ticket's
        source_snapshot, the config keys a run needs and lacks, and the rules and endpoints of the routes the tickets
        point at (no `qa-mem code` turn per route)."""
        import subprocess

        from support import done, run

        from qa_sdet import core, ingest

        self.config(jiraKeyPrefix="PROJ", qaBaseUrl="https://qa.example", browser="chrome")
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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        skel = data["plan_skeleton"]
        self.assertRegex(skel["created"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(skel["env"], {"url": "https://qa.example", "browser": "chrome"})
        self.assertEqual(skel["tickets"][0]["key"], "PROJ-1")
        self.assertEqual(skel["tickets"][0]["source_snapshot"], data["tickets"][0]["source_snapshot"])
        for key in ("allowedHosts", "ssoHost", "jiraProject", "buildSource"):
            self.assertIn(key, data["config_missing"])
        self.assertNotIn("qaBaseUrl", data["config_missing"])
        code = data["context"]["code"]["/zones"]
        self.assertEqual(sorted(code), ["[api] GET api/zones: list", "[rule] end date: after start"])  # no locator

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
        import subprocess

        from support import done

        self.config(jiraKeyPrefix="PROJ")
        repo, other = self.zones_map(), self.proj / "other-repo"
        other.mkdir()
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Zones end date", "description": "On /zones"}})
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1", "--repo", str(other))
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["keys"], ["PROJ-1"])  # every key prep gave before is still there
        self.assertIn("plan_skeleton", data)
        src = data["source"]
        self.assertEqual(sorted(src), ["codemap_hits", "repos", "sharing_pages", "terms", "warnings"])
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
        import subprocess

        self.zones_map()
        with mock.patch.object(subprocess, "run", side_effect=acli({})) as ran:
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

    def test_a_ticket_tested_before_with_no_drift_gets_no_global_route_and_bug_lists(self):
        import subprocess

        from support import PLAN1, RUN1, done

        self.config(jiraKeyPrefix="PROJ")
        self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed limit form"}})
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            data = json.loads(cli("prep", str(self.proj), "1")[1])
        self.assertTrue(data["plan_state"]["latest_run"]["has_runs"])
        for gone in ("routes", "bugs_open", "bugs_fixed"):
            self.assertNotIn(gone, data)

    def test_prep_fingerprints_tickets_and_a_changed_ticket_is_fully_retested(self):
        """Its requirements changed in Jira since the run: its earlier passes were checked against the old ones."""
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(
                subprocess,
                "run",
                side_effect=acli({"PROJ-1": done(0, out=view), "PROJ-2": done(0, out=view2)}),
            ),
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
        import subprocess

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
        plan_file = self.proj / "qa-out/PROJ-1/.data/plan.json"

        def prep(description):
            view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed", "description": description}})
            with (
                mock.patch("shutil.which", return_value="/usr/bin/acli"),
                mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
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

    def test_a_drifted_tickets_carried_pass_comes_back_with_its_case(self):
        """A pass carried by an earlier partial retest has no case object in that plan: the original plan has it."""
        import os
        import subprocess
        import time

        from support import PLAN, done

        self.config(jiraKeyPrefix="PROJ")
        one = {
            **PLAN,
            "tickets": [{**PLAN["tickets"][0], "source_snapshot": {"fields_sha1": "old", "captured_at": "2026-11-20"}}],
            "cases": PLAN["cases"][:2],
        }
        first = self.rundir(
            "2026-11-20-PROJ-1",
            plan=one,
            runs=[
                (
                    "form",
                    {
                        "target": "/form",
                        "status": "COMPLETED",
                        "build": "1",
                        "cases": [{"id": "TC-1", "status": "FAIL"}, {"id": "TC-2", "status": "PASS"}],
                    },
                )
            ],
        )
        t = time.time() - 5000
        for f in (first, first / ".data/plan.json", first / ".data/run-form.json"):
            os.utime(f, (t, t))
        retest = {
            **one,
            "retest_of": "2026-11-20-PROJ-1",
            "cases": PLAN["cases"][:1],
            "prior_passed": [
                {"id": "TC-2", "ticket": "PROJ-1", "ac": "AC-2", "title": "Reject 131", "route": "/form", "build": "1"}
            ],
        }
        self.rundir(
            "2026-11-22-PROJ-1",
            plan=retest,
            runs=[
                (
                    "form",
                    {
                        "target": "/form",
                        "status": "COMPLETED",
                        "build": "2",
                        "cases": [{"id": "TC-1", "status": "PASS"}],
                    },
                )
            ],
        )
        view = json.dumps({"key": "PROJ-1", "fields": {"summary": "Speed limit form", "description": "Max is now 120"}})
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        lr = json.loads(out)["plan_state"]["latest_run"]
        moved = next(c for c in lr["retest_cases"] if c["id"] == "TC-2")
        self.assertEqual(moved["case"]["steps"], ["Type 131"])  # the skill can put it back in the plan's cases

    def test_drift_is_found_however_the_plan_writes_the_ticket_key(self):
        """Case and spaces ignored, as plan-find reads the key: a plan key written `PROJ-1 ` hid the changed ticket,
        and its passes, checked against the old requirements, were carried."""
        import subprocess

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
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch.object(subprocess, "run", side_effect=acli({"PROJ-1": done(0, out=view)})),
        ):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        state = json.loads(out)["plan_state"]
        self.assertEqual(list(state["drift"]), ["PROJ-1"])
        self.assertEqual([c["id"] for c in state["latest_run"]["retest_cases"]], ["TC-1", "TC-2"])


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
        self.assertIn("| AC-002 | Rejects 131 | TC-002 | Not Met | TC-002 failed; 1 serious confirmed defect(s) |", r)
        self.assertIn("| TC-002 | [AC-002] Reject 131 | AC-002 | Error shown | — | FAIL | F-001 |", r)  # its finding
        self.assertIn("- **Description:** Speed accepts 131 (on /form; found by TC-002 (AC-002)).\n", r)  # its case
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
        self.assertIn("**Partially Passed** (2/2 test cases passed) — requirements changed: description changed", r)
        self.assertIn("| AC-001 | Saves 0-130 | TC-001 | Partially Met | requirements changed |", r)

    def test_one_ticket_is_found_inside_a_multi_ticket_run(self):
        from support import PLAN

        runs = [
            (
                "form",
                {
                    "target": "/form",
                    "status": "COMPLETED",
                    "build": "1",
                    "cases": [{"id": "TC-1", "status": "PASS"}, {"id": "TC-2", "status": "PASS"}],
                },
            ),
            (
                "list",
                {
                    "target": "/list",
                    "status": "COMPLETED",
                    "build": "1",
                    "cases": [{"id": "TC-3", "status": "FAIL"}, {"id": "TC-4", "status": "PASS"}],
                },
            ),
        ]
        self.rundir("2026-11-23-PROJ-1+PROJ-2", plan=PLAN, runs=runs)
        lr = runstate.plan_find(self.proj, keys=["PROJ-2"])["latest_run"]
        self.assertEqual(lr["subset_of"], ["PROJ-1", "PROJ-2"])
        self.assertEqual([c["id"] for c in lr["retest_cases"]], ["TC-3"])
        self.assertEqual([c["id"] for c in lr["passed_cases"]], ["TC-4"])  # TC ids kept


if __name__ == "__main__":
    unittest.main()
