"""The edge-case audit's archive findings (F2): a ticket folder in qa-out/archive/ is found by plan-find, rundir and
bug-context, a manual run marker keeps every folder in place, dispatch holds qa-out's lock, and a busy memory DB is
said, not silently skipped."""

import fcntl
import json
import os
import sqlite3
import threading
import unittest
from unittest import mock

from test_edge_audit_inbox import key_search, plan_of
from test_inbox import DONE

from support import Base, MemBase, cli, fake_acli

from qa_sdet import bug_memory, core, ops, workspace


class Archived(Base):
    def setUp(self):
        super().setUp()
        self.config(jiraKeyPrefix="PROJ")
        self.qa_out = self.proj / "qa-out"

    def archived(self, name="PROJ-1-login", key="PROJ-1"):
        d = self.rundir(f"archive/{name}", plan=plan_of(key))
        (d / "bugs" / "BUG-1.md").write_text("# Save button does nothing\n\n## Actual\nNothing happens.\n")
        return d

    def test_archive_folders_for_names_the_real_folders_of_a_key(self):
        own = self.archived()
        self.archived("PROJ-2-other", "PROJ-2")
        (self.qa_out / "archive" / "PROJ-1-link").symlink_to(own)
        self.assertEqual(workspace.archive_folders_for(self.qa_out, "proj-1"), [own])
        self.assertEqual(workspace.archive_folders_for(self.qa_out, "PROJ-9"), [])

    def test_rundir_restores_the_one_archived_folder_and_makes_no_duplicate(self):
        own = self.archived()
        code, out, err = cli("rundir", str(self.proj), "--keys", "PROJ-1", "--title", "Login")
        self.assertEqual(code, 0, err)
        back = self.qa_out / "tickets" / "PROJ-1-login"
        self.assertEqual(out.strip(), str(back.resolve()))
        self.assertIn("restored archive/PROJ-1-login -> tickets/PROJ-1-login", err)
        self.assertFalse(own.exists())
        self.assertTrue((back / "bugs" / "BUG-1.md").is_file())
        code, out, _ = cli("rundir", str(self.proj), "--keys", "PROJ-1", "--title", "Login")
        self.assertEqual((code, sorted(p.name for p in (self.qa_out / "tickets").iterdir())), (0, ["PROJ-1-login"]))

    def test_rundir_refuses_two_archived_folders_for_one_key(self):
        self.archived()
        self.archived("PROJ-1-login-2")
        code, _, err = cli("rundir", str(self.proj), "--keys", "PROJ-1")
        self.assertEqual(code, 2)
        self.assertIn("PROJ-1-login, PROJ-1-login-2", err)
        self.assertFalse((self.qa_out / "tickets").exists() and any((self.qa_out / "tickets").iterdir()))

    def test_plan_find_names_the_archived_folder_rundir_restores(self):
        own = self.archived()
        code, out, err = cli("plan-find", str(self.proj), "--keys", "PROJ-1")
        self.assertEqual(code, 0, err)
        found = json.loads(out)
        self.assertEqual(found["archived_folder"], str(own.resolve()))
        self.assertEqual(found["reusable_plan"]["tickets"], ["PROJ-1"])

    def test_bug_context_reads_an_archived_ticket_draft(self):
        self.archived()
        code, out, err = cli("bug-context", str(self.proj), "--ticket", "PROJ-1", "--bug", "BUG-1")
        self.assertEqual(code, 0, err)
        self.assertIn("Save button does nothing", out)

    def test_a_manual_marker_keeps_every_folder_where_it_is(self):
        folder = self.rundir("tickets/PROJ-1-login", plan=plan_of("PROJ-1"))
        ops.marker_start(self.proj)  # by hand: it names no run folder
        with fake_acli(key_search({"PROJ-1": DONE})):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        self.assertTrue(folder.is_dir())
        self.assertIn("archive: skipped archive of tickets/PROJ-1-login (a run is active in it)", out)


class DispatchLock(Base):
    def test_dispatch_waits_for_qa_outs_lock(self):
        """The inbox moves folders under qa-out's lock; dispatch checked the live run and wrote the marker outside it."""
        run = self.rundir("tickets/PROJ-1-login", plan=plan_of("PROJ-1"))
        fd = os.open(self.proj / "qa-out", os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        t = threading.Thread(target=lambda: self._try(run), daemon=True)
        try:
            t.start()
            t.join(0.5)
            self.assertTrue(t.is_alive(), "dispatch went on while the inbox held qa-out's lock")
        finally:
            os.close(fd)
        t.join(10)
        self.assertFalse(t.is_alive())

    @staticmethod
    def _try(run):
        try:
            ops.dispatch(None, run, "/form")
        except Exception:  # noqa: BLE001, S110 - only whether it waited matters
            pass


class MovePaths(MemBase):
    def test_a_busy_db_is_tried_again_then_said(self):
        old, new = self.t / "a", self.t / "b"
        busy = sqlite3.OperationalError("database is locked")
        with mock.patch.object(core, "connect", side_effect=busy) as conn, mock.patch("time.sleep"):
            self.assertFalse(bug_memory.move_paths(old, new))
        self.assertEqual(conn.call_count, 3)
        self.assertTrue(bug_memory.move_paths(old, new, con=self.con))


class ArchiveRunStateAudit(Base):
    """#91, #92, #94: archived-folder hint, open-queue non-archiving, mid-batch protection, drift order, dispatch notice lock."""

    def setUp(self):
        super().setUp()
        self.config(
            jiraKeyPrefix="PROJ", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], browser="chrome"
        )
        self.qa_out = self.proj / "qa-out"

    def test_require_dir_hints_restore_for_archived_folder(self):
        """#91: commands refused on qa-out/archive/<KEY>-<slug> tell the caller the exact rundir restore command."""
        d = self.rundir("archive/PROJ-1-login", plan=plan_of("PROJ-1"))
        code, _, err = cli("report", str(d))
        self.assertEqual(code, 2)
        self.assertIn("archived ticket folder", err)
        self.assertIn("qa-mem rundir", err)
        self.assertIn("--keys PROJ-1", err)

    def test_inbox_never_archives_ticket_listed_in_its_own_open_queue(self):
        """#92: custom inboxJql listing a Done-category ticket keeps its folder, Last QA, and Next."""
        from support import RUN1, done

        folder = self.rundir("tickets/PROJ-1-login", plan=plan_of("PROJ-1"), runs=[("form", RUN1)])
        listed = [
            {
                "key": "PROJ-1",
                "fields": {
                    "summary": "Login",
                    "status": {"name": "Resolved", "statusCategory": {"key": "done"}},
                    "priority": {"name": "High"},
                },
            }
        ]

        def fake(cmd, **_kw):
            jql = cmd[cmd.index("--jql") + 1] if "--jql" in cmd else ""
            if jql.startswith("key in ("):
                return done(
                    0,
                    out=json.dumps(
                        [
                            {
                                "key": "PROJ-1",
                                "fields": {"status": {"name": "Resolved", "statusCategory": {"key": "done"}}},
                            }
                        ]
                    ),
                )
            return done(0, out=json.dumps(listed))

        with fake_acli(fake):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(folder.is_dir())
        self.assertNotIn("archived 1", out)
        self.assertIn("PASS", out)
        self.assertIn("| Last QA |", out)

    def test_mid_batch_teardown_no_index_blocks_archiving_until_batch_ends(self):
        """#94(1): teardown --no-index keeps a folder from being archived between batch pages."""
        from support import RUN1

        from qa_sdet import runstate

        folder = self.rundir("tickets/PROJ-1-login", plan=plan_of("PROJ-1"), runs=[("form", RUN1)])
        runstate.next_action(folder, "form", batch_open=True)
        with fake_acli(key_search({"PROJ-1": DONE})):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(folder.is_dir())
        self.assertIn("skipped archive of tickets/PROJ-1-login (a run is active in it)", out)

        # Final teardown (batch_open=False) ends the batch and allows archiving
        runstate.next_action(folder, "form", batch_open=False)
        with fake_acli(key_search({"PROJ-1": DONE})):
            code2, out2, err2 = cli("inbox", str(self.proj))
        self.assertEqual((code2, err2), (0, ""))
        self.assertFalse(folder.exists())
        self.assertIn("archived 1 to qa-out/archive/ (PROJ-1-login)", out2)

    def test_with_drift_prefers_tickets_reusable_plan_over_older_dated_folder(self):
        """#94(2): _with_drift compares Jira against tickets/ reusable_plan rather than an older dated latest_run."""
        from qa_sdet import inbox, jira

        fields = {"summary": "Login", "description": "New text"}
        new_sha = jira.ticket_fingerprint(fields)
        old_plan = {
            **plan_of("PROJ-1"),
            "tickets": [{**plan_of("PROJ-1")["tickets"][0], "source_snapshot": {"fields_sha1": "0" * 40}}],
        }
        new_plan = {
            **plan_of("PROJ-1"),
            "kind": "plan",
            "tickets": [{**plan_of("PROJ-1")["tickets"][0], "source_snapshot": {"fields_sha1": new_sha}}],
        }
        old_dir = self.rundir("2026-11-01-PROJ-1", plan=old_plan)
        new_dir = self.rundir("tickets/PROJ-1-login", plan=new_plan)
        state = {
            "latest_run": {"run_dir": str(old_dir), "passed_cases": [], "retest_cases": []},
            "reusable_plan": {"run_dir": str(new_dir)},
        }
        tickets = [{"key": "PROJ-1", "fields": fields, "source_snapshot": {"fields_sha1": new_sha}}]
        res = inbox._with_drift(state, tickets)
        self.assertEqual(res["drift"], {})

    def test_dispatch_held_notice_runs_outside_qa_out_lock(self):
        """#94(3): re-dispatch holding cases does not stall 1 s on qa-out's lock inside plugin_log."""
        import time
        from pathlib import Path

        from support import RUN1

        from qa_sdet import brief

        d = self.rundir("tickets/PROJ-1-login", plan=plan_of("PROJ-1"), runs=[("form", RUN1)])
        con = core.connect()
        try:
            t0 = time.monotonic()
            res = ops.dispatch(con, d, "/form", brief.Order(case_ids=["TC-1"]))
            elapsed = time.monotonic() - t0
            self.assertEqual(res["held"], 1)
            self.assertLess(elapsed, 0.8)
            ops.marker_stop(self.proj)
            self.assertTrue(Path(str(res["brief"])).is_file())
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
