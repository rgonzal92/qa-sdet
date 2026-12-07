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


if __name__ == "__main__":
    unittest.main()
