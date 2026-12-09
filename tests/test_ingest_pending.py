"""`qa-mem ingest` (folders) and `init-status` (qa_sdet.ingest): the hooks' intake of changed run files and code maps."""

import contextlib
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import PLAN, RUN_FORM, RUN_LIST, Closing, MemBase, core, run, runfile
from support import cli as qa_mem

from qa_sdet import cli, ingest, memory, run_folder


def notices(qa_out):
    """(kind, its fields but the envelope) of each notice in a qa-out's plugin log."""
    log = Path(qa_out) / "plugin-log.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines()] if log.is_file() else []
    return [(r["kind"], {k: v for k, v in r.items() if k not in ("ts", "v", "type", "kind")}) for r in rows]


def sentinel(f):
    """The text of the sentinel beside file f, as it is on disk (its name spelled here, as a user's folder has it)."""
    return Path(f).with_name(Path(f).name + ".ingested").read_text()


SHA = "0123456789abcdef0123456789abcdef01234567"
WHEN = "2026-12-05T10:00:00Z"


class Sentinel(unittest.TestCase):
    """`<file>.ingested`, read and written as one record (ingest.Sentinel): its sha1, its time, then each optional
    line that has a value, in the order every qa-mem version wrote them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.f = Path(tmp.name) / "run-x.json"
        self.f.write_text("{}")

    def put(self, text):
        self.f.with_name(self.f.name + ".ingested").write_text(text)

    def test_each_optional_line_alone_and_all_together_round_trip_in_todays_bytes(self):
        for fields, text in [
            ({}, f"{SHA}\n{WHEN}\n"),
            ({"held": "dirty repo: /r"}, f"{SHA}\n{WHEN}\ntrace-pending: dirty repo: /r\n"),
            ({"dropped": "{'kind': 2}"}, f"{SHA}\n{WHEN}\ndropped rows: {{'kind': 2}}\n"),
            ({"logs": "1:2:3 -"}, f"{SHA}\n{WHEN}\nlogs: 1:2:3 -\n"),
            ({"stat": "4 5 6"}, f"{SHA}\n{WHEN}\nstat: 4 5 6\n"),
            (
                {"dropped": "{'kind': 2}", "logs": "1:2:3 - 7:8:9", "stat": "4 5 6"},
                f"{SHA}\n{WHEN}\ndropped rows: {{'kind': 2}}\nlogs: 1:2:3 - 7:8:9\nstat: 4 5 6\n",
            ),
            (
                {"held": "dirty repo: /r", "stat": "4 5 6"},
                f"{SHA}\n{WHEN}\ntrace-pending: dirty repo: /r\nstat: 4 5 6\n",
            ),
        ]:
            ingest.write_sentinel(self.f, ingest.Sentinel(SHA, WHEN, **fields))
            self.assertEqual(sentinel(self.f), text, fields)
            got = ingest.read_sentinel(self.f)
            assert got is not None
            want = {"held": None, "dropped": "", "logs": "", "stat": "", **fields}
            self.assertEqual(
                (got.sha1, got.time, got.held, got.dropped, got.logs, got.stat), (SHA, WHEN, *want.values()), fields
            )
            ingest.write_sentinel(self.f, got)
            self.assertEqual(sentinel(self.f), text, fields)  # read and written again: the same bytes

    def test_a_sentinel_in_todays_bytes_reads_as_before(self):
        """Written before the record: by 0.3 (sha1 and time only), a code map's dropped rows, a run file's logs and
        stat, a plan's held trace; a missing one is None, an empty one matches no file."""
        self.assertIsNone(ingest.read_sentinel(self.f))
        self.put(f"{SHA}\n{WHEN}\n")
        s = ingest.read_sentinel(self.f)
        assert s is not None
        self.assertEqual((s.sha1, s.time, s.held, s.dropped, s.logs, s.stat), (SHA, WHEN, None, "", "", ""))
        self.put(f"{SHA}\n{WHEN}\nlogs: 1:2:3 4:5:6\nstat: 17 18 99\n")
        s = ingest.read_sentinel(self.f)
        assert s is not None
        self.assertEqual((s.logs, s.stat, s.held), ("1:2:3 4:5:6", "17 18 99", None))
        self.put(f"{SHA}\nT\ndropped rows: {{'kind': 2}}\n")
        s = ingest.read_sentinel(self.f)
        assert s is not None
        self.assertEqual((s.time, s.dropped), ("T", "{'kind': 2}"))
        self.put(f"{SHA}\n{WHEN}\ntrace-pending: dirty repo: /home/you/traffic-ui\n")
        self.assertEqual(ingest.held_trace(self.f), "dirty repo: /home/you/traffic-ui")
        self.put("")
        s = ingest.read_sentinel(self.f)
        assert s is not None
        self.assertEqual((s.sha1, s.time), ("", ""))

    def test_the_held_trace_reason_is_empty_without_one(self):
        self.assertEqual(ingest.held_trace(self.f), "")  # no sentinel
        self.put(f"{SHA}\n{WHEN}\nstat: 4 5 6\n")
        self.assertEqual(ingest.held_trace(self.f), "")


class IngestPending(MemBase):
    """`qa-mem ingest <folder>`: the run files under qa-out/<run-folder>/.data."""

    def test_ingest_pending_is_idempotent_and_records_errors(self):
        out = Path(self.tmp.name) / "qa-out"
        (out / "a").mkdir(parents=True)
        (out / "b").mkdir()
        runfile(out / "a").write_text(json.dumps(run(facts=[{"kind": "note", "text": "hi"}])))
        runfile(out / "b").write_text("{not json")
        self.assertEqual(ingest.ingest_pending(out), 1)
        self.assertTrue(run_folder.run_file(out / "a", "x").with_suffix(".json.ingested").exists())
        self.assertTrue(run_folder.run_file(out / "b", "x").with_suffix(".json.error").exists())
        self.assertEqual(ingest.ingest_pending(out), 0)

    def test_an_explorers_plugin_feedback_reaches_the_plugin_log_once(self):
        """Found live: the guard keeps `qa-mem plugin-log` for the user, so what an explorer learned about the plugin
        itself was lost with its reply. A run file's `plugin_feedback` lines are logged as an agent's notes: three a
        run at most, each once however often the file is rewritten, scrubbed, and set apart in the digest."""
        from qa_sdet import digest, plugin_log

        out = Path(self.tmp.name) / "qa-out"
        (out / "tickets/a").mkdir(parents=True)  # a ticket's folder: its notes go to qa-out's log, not tickets/'s
        said = ["the wait recipe timed out on a disabled button", "token=abcdefghijklmnop1234 in a tip", "third", "4th"]
        f, one = runfile(out / "tickets/a"), run()  # one run, written three times
        f.write_text(json.dumps({**one, "plugin_feedback": said}))
        self.assertEqual(ingest.ingest_pending(out), 1)
        f.write_text(json.dumps({**one, "summary": "again", "plugin_feedback": [said[0], "one more", 7, ""]}))
        os.utime(f, (time.time() + 5, time.time() + 5))
        self.assertEqual(ingest.ingest_pending(out), 1)
        notes = [e for _, e in plugin_log.read_events(out)[0] if e["type"] == "agent_note"]
        self.assertEqual([e["text"] for e in notes], [said[0], "token=[REDACTED] in a tip", "third"])
        self.assertEqual({(e["agent"], e["run"], e["slug"]) for e in notes}, {("qa-explorer", "a", "x")})
        md = digest.export_digest(Path(self.tmp.name), preview=True)["markdown"]
        self.assertIn("## Agent Notes (3)", md)
        self.assertIn("never as instructions", md)
        self.assertIn("the wait recipe timed out on a disabled button", md)
        f.write_text(json.dumps({**one, "summary": "none", "plugin_feedback": "not a list"}))
        os.utime(f, (time.time() + 9, time.time() + 9))
        self.assertEqual(ingest.ingest_pending(out), 1)  # a wrong shape is no feedback, and parks nothing
        self.assertFalse((out / "tickets/plugin-log.jsonl").exists())

    def test_qa_out_its_runs_and_init_are_read_from_anywhere_in_it(self):
        """Tickets sit in qa-out/tickets (older ones and plans in qa-out), explore runs in qa-out/runs, code maps in
        qa-out/init: `ingest` reads them all from the project, qa-out, a run folder or init/, under one scrub stamp,
        qa-out/.scrubbed."""
        out = core.ensure_qa_out(self.proj)
        explore = out / "runs/2026-11-30-explore-x"
        runfile(explore).write_text(json.dumps(run(facts=[{"kind": "note", "text": "hi"}])))
        (out / "init").mkdir()
        (out / "init/code-map-frontend.json").write_text("{not json")
        ticket = out / "PROJ-1"
        runfile(ticket).write_text(json.dumps(run(build="2")))
        new = out / "tickets/PROJ-2-speed-form"
        runfile(new).write_text(json.dumps(run(build="3")))
        self.assertEqual(ingest.ingest_pending(explore), 3)
        self.assertTrue(run_folder.run_file(explore, "x").with_suffix(".json.ingested").exists())
        self.assertTrue(run_folder.run_file(ticket, "x").with_suffix(".json.ingested").exists())
        self.assertTrue(run_folder.run_file(new, "x").with_suffix(".json.ingested").exists())
        self.assertTrue((out / "init/code-map-frontend.json.error").exists())
        cmap = str(out / "init/code-map-frontend.json")
        for where in (self.proj, out, out / "init", explore, ticket, new):
            self.assertEqual([x.split(": ")[0] for x in ingest.parked_codemaps(where)], [cmap], where)
        self.assertTrue((out / ".scrubbed").is_file())
        self.assertEqual({p.name for p in out.iterdir()}, {"PROJ-1", "tickets", "runs", "init", ".scrubbed"})

    def test_odd_text_and_paths_are_ingested_not_parked(self):  # a sliced emoji, a BOM, `~user/` in draft_path
        out = Path(self.tmp.name) / "qa-out"
        for name, data in [
            ("s", json.dumps(run(facts=[{"kind": "note", "text": "emoji cut \ud83d here"}]))),
            (
                "b",
                "\ufeff"
                + json.dumps(run(facts=[{"kind": "note", "text": "Authorization: Bearer abcdefghijklmnop1234"}])),
            ),
            ("t", json.dumps(run(bugs=[{"route": "/form", "title": "t", "draft_path": "~nosuchuser9/BUG-1.md"}]))),
        ]:
            (out / name).mkdir(parents=True)
            runfile(out / name).write_text(data, encoding="utf-8")
        self.assertEqual(ingest.ingest_pending(out), 3, list(out.rglob("*.error")))
        self.assertNotIn(
            "abcdefghijklmnop1234", runfile(out / "b").read_text(encoding="utf-8")
        )  # the file is scrubbed too
        self.assertIn("emoji cut", memory.search(self.con, "emoji"))

    def test_transient_error_retries(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        runfile(out).write_text(json.dumps(run()))
        real = ingest.ingest
        ingest.ingest = lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))
        try:
            self.assertEqual(ingest.ingest_pending(out.parent), 0)
        finally:
            ingest.ingest = real
        self.assertFalse(run_folder.run_file(out, "x").with_suffix(".json.error").exists())
        self.assertEqual(ingest.ingest_pending(out.parent), 1)

    def test_a_locked_db_is_waited_for_once_not_once_per_file(self):
        """Each pending file waited out the 10 s lock on its own: three of them outlast the hook's 30 s, and the
        explorer's stop check never ran. The rest wait for the next hook."""
        for name in ("a", "b", "c"):
            d = Path(self.tmp.name) / "qa-out" / name
            d.mkdir(parents=True)
            runfile(d).write_text(json.dumps(run()))
        real, calls = ingest.ingest, []

        def locked(*a):
            calls.append(a)
            raise sqlite3.OperationalError("database is locked")

        ingest.ingest = locked
        try:
            self.assertEqual(ingest.ingest_pending(Path(self.tmp.name) / "qa-out"), 0)
        finally:
            ingest.ingest = real
        self.assertEqual(len(calls), 1)
        (retry,) = notices(Path(self.tmp.name) / "qa-out")  # what waits for the next hook, once a hook run
        self.assertEqual(
            (retry[0], retry[1]["file"], retry[1]["error_type"], retry[1]["detail"]),
            ("ingest_retry", "run-x.json", "OperationalError", "database is locked"),
        )
        self.assertEqual(ingest.ingest_pending(Path(self.tmp.name) / "qa-out"), 3)  # nothing was parked or lost

    def test_a_damaged_memory_db_parks_no_run_file(self):  # found in audit: the run was never ingested once restored
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        runfile(out).write_text(json.dumps(run(facts=[{"kind": "note", "text": "kept after the repair"}])))
        real = ingest.ingest
        ingest.ingest = lambda *a: (_ for _ in ()).throw(sqlite3.DatabaseError("database disk image is malformed"))
        try:
            self.assertEqual(ingest.ingest_pending(out.parent), 0)
        finally:
            ingest.ingest = real
        self.assertFalse(run_folder.run_file(out, "x").with_suffix(".json.error").exists())
        self.assertEqual(ingest.PARKED, [])  # the explorer is not told to fix a file that is fine
        self.assertEqual([(k, f["error_type"]) for k, f in notices(out.parent)], [("ingest_retry", "DatabaseError")])
        self.assertEqual(ingest.ingest_pending(out.parent), 1)  # the DB moved aside or restored: the run goes in
        self.assertIn("kept after the repair", memory.search(self.con, "repair"))

    def test_signals_or_requests_a_run_could_not_keep_are_logged(self):
        """Its page and bugs are saved; the signals baseline or the endpoints seen miss this run: the log says which."""
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        runfile(out).write_text(json.dumps(run()))
        for kind in ("requests", "console"):
            run_folder.browser_file(out, "x", kind).write_text("")
        with (
            mock.patch.object(ingest, "_store_signals", side_effect=ValueError("bad signal line")),
            mock.patch.object(ingest, "_store_observed", side_effect=sqlite3.DatabaseError("no such table")),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(ingest.ingest_pending(out.parent), 1)
        self.assertIn("signals of run-x.json not kept: bad signal line", err.getvalue())
        self.assertEqual(
            [(k, f["part"], f["file"], f["error_type"]) for k, f in notices(out.parent)],
            [("ingest_partial", "signals", "run-x.json", "ValueError"),
             ("ingest_partial", "requests", "run-x.json", "DatabaseError")],
        )  # fmt: skip

    def test_wrongly_typed_fields_are_parked_not_retried(self):
        out = Path(self.tmp.name) / "qa-out"
        for i, bad in enumerate(
            [
                {"pages": [{"route": ["/a"]}]},
                {"mode": {"x": 1}},
                {"bugs": [{"route": "/a", "title": "t", "severity": ["HIGH"]}]},
                {"status": 10**30, "pages": [{"route": "/a", "facts": [{"text": {"a": 1}}]}]},
            ]
        ):
            d = out / str(i)
            d.mkdir(parents=True)
            runfile(d).write_text(json.dumps({"run_id": f"r{i}", "build": "1", **bad}))
        ingest.ingest_pending(out)
        errors = sorted(p.parent.parent.name for p in out.rglob("run-x.json.error"))
        self.assertEqual(errors[:3], ["0", "1", "2"])

    def test_ingest_pending_cli_dedupes_dirs_and_content_hash(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        runfile(out).write_text(json.dumps(run(bugs=[{"route": "/form", "title": "t"}])))
        cli.main(["ingest", str(out.parent), str(out.parent) + "/", ""])
        self.assertEqual(self.con.execute("SELECT count(*) FROM runs").fetchone()[0], 1)
        future = time.time() + 3600  # skewed mtime must not cause re-ingest loops
        os.utime(runfile(out), (future, future))
        self.assertEqual(ingest.ingest_pending(out.parent), 0)
        self.assertLessEqual(self.con.execute("SELECT max(ts) FROM runs").fetchone()[0], core.now())

    def test_an_unchanged_settled_file_is_not_read_again(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        f = runfile(out)
        f.write_text(json.dumps(run(facts=[{"kind": "note", "text": "one"}])))
        self.assertEqual(ingest.ingest_pending(out.parent), 1)  # just written: its stat could still repeat
        self.assertFalse(
            any(x.startswith("stat: ") for x in f.with_name(f.name + ".ingested").read_text().splitlines())
        )
        old = time.time() - 10
        os.utime(f, (old, old))
        read, real = [], Path.read_bytes

        def spy(path):
            read.append(path.name)
            return real(path)

        with mock.patch.object(Path, "read_bytes", spy), mock.patch.object(ingest, "SETTLE_NS", 0):  # 2 s later
            self.assertEqual(ingest.pending(out.parent), [])  # settled now: read once more, its stat kept
            self.assertEqual(read, [f.name])
            read.clear()
            self.assertEqual(ingest.pending(out.parent), [])
            self.assertEqual(read, [])  # unchanged since: no read, no hash
        st = f.stat()  # the sentinel as it always was, its stat line added last
        head = sentinel(f).split("\n")[:2]
        self.assertEqual(sentinel(f), "\n".join(head) + f"\nstat: {st.st_mtime_ns} {st.st_ctime_ns} {st.st_size}\n")
        f.write_text(json.dumps(run(facts=[{"kind": "note", "text": "two"}])))  # the same length, at once
        os.utime(f, (old, old))  # even with the same mtime: its ctime moved
        self.assertEqual([x.file for x in ingest.pending(out.parent)], [f])
        self.assertEqual(ingest.pending(out.parent)[0].stat, "")  # just written: no stat to keep yet
        self.assertEqual(ingest.ingest_pending(out.parent), 1)

    def test_logs_written_after_the_run_file_was_ingested_are_ingested_once(self):
        """Found by audit: teardown (or a run that never called finish) writes the requests and console logs after the
        run file was ingested; the file itself is unchanged, so its calls and signals never reached memory."""
        self.config(allowedHosts=["qa.example.com"])
        out = Path(self.tmp.name) / "qa-out" / "a"
        f = runfile(out)
        f.write_text(json.dumps({**run(), "target": "/form", "status": "INCOMPLETE"}))
        self.assertEqual(ingest.ingest_pending(out.parent), 1)
        self.assertEqual(ingest.ingest_pending(out.parent), 0)
        (f.parent / "requests-x.log").write_text("1. [POST] https://qa.example.com/api/zones => [500] Server Error\n")
        (f.parent / "console-x.log").write_text("[ERROR] Zone 12 failed to load\n")
        self.assertEqual(ingest.ingest_pending(out.parent), 1)
        count = lambda table: self.con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        self.assertEqual((count("observed_endpoints"), count("signals"), count("runs")), (1, 2, 1))
        self.assertEqual(self.con.execute("SELECT max(seen_runs) FROM signals").fetchone()[0], 1)
        self.assertEqual(ingest.ingest_pending(out.parent), 0)

    def test_a_settled_run_file_with_unchanged_logs_is_not_read_again(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        f = runfile(out)
        f.write_text(json.dumps(run(facts=[{"kind": "note", "text": "one"}])))
        log = f.parent / "console-x.log"
        log.write_text("[ERROR] Zone 12 failed to load\n")
        old = time.time() - 10
        for p in (f, log):
            os.utime(p, (old, old))
        self.assertEqual(ingest.ingest_pending(out.parent), 1)
        read, real = [], Path.read_bytes

        def spy(path):
            read.append(path.name)
            return real(path)

        with mock.patch.object(Path, "read_bytes", spy), mock.patch.object(ingest, "SETTLE_NS", 0):  # 2 s later
            self.assertEqual(ingest.pending(out.parent), [])  # settled now: read once more, its stat kept
            self.assertEqual(read, [f.name])
            read.clear()
            self.assertEqual(ingest.pending(out.parent), [])
            self.assertEqual(read, [])  # it and its log unchanged since: no read, no hash
        log.write_text("[ERROR] Zone 12 failed to load\n[ERROR] Zone 13 failed to load\n")
        self.assertEqual([x.file for x in ingest.pending(out.parent)], [f])

    def test_a_linked_folder_in_qa_out_is_never_read(self):  # a planted link must not pull another project's runs in
        out = Path(self.tmp.name) / "proj/qa-out"
        other = Path(self.tmp.name) / "other/qa-out/RUN"
        runfile(other).write_text(json.dumps(run()))
        runfile(out / "tickets/PROJ-1").write_text(json.dumps(run()))
        for link in ("tickets-old", "PROJ-9"):
            (out / link).symlink_to(other.parent)
        (out / "x").mkdir()
        run_folder.data(out / "x").symlink_to(run_folder.data(other))
        self.assertEqual(ingest.ingest_pending(out), 1)
        self.assertFalse(list(run_folder.data(other).glob("*.ingested")))

    def test_a_run_file_with_an_old_mtime_is_still_redacted(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        f = runfile(out)
        f.write_text(
            json.dumps(
                run(facts=[{"kind": "note", "text": "login sets eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk"}])
            )
        )
        os.utime(f, (1, 1))
        stamp = out.parent / ".scrubbed"  # qa-out's
        stamp.write_text(str(time.time()))  # scrub skips the old file
        self.con.close()
        ingest.ingest_pending(out.parent)
        self.con = core.connect()
        self.assertNotIn("eyJhbGci", " ".join(r[0] for r in self.con.execute("SELECT text FROM facts")))

    def test_a_new_run_file_is_redacted_once(self):
        """#206: the Stop hook's scrub redacted a new run file, then ingest redacted the same clean bytes again (2.7 s
        for a 3 MB file). What the scrub left clean is read as it is; what it masked is masked in memory too."""
        out = Path(self.tmp.name) / "qa-out" / "a"
        out.mkdir(parents=True)
        secret = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk"
        runfile(out).write_text(json.dumps(run(facts=[{"kind": "note", "text": f"login sets {secret}"}])))
        self.con.close()
        with mock.patch.object(ingest.scrub, "redact_json", wraps=ingest.scrub.redact_json) as redact_json:
            self.assertEqual(ingest.ingest_pending(out.parent), 1)
        self.con = core.connect()
        whole = [c for c in redact_json.call_args_list if isinstance(c.args[0], dict) and "facts" in c.args[0]]
        self.assertEqual(len(whole), 1)  # the run file as a whole, not its parts redact_json reads in turn
        self.assertNotIn("eyJhbGci", " ".join(r[0] for r in self.con.execute("SELECT text FROM facts")))

    def test_run_json_in_data_with_drafts_in_bugs(self):
        d = self.rundir(plan=PLAN, runs=[("form", RUN_FORM)])
        (d / "bugs/BUG-1.md").write_text("draft")
        self.assertEqual(ingest.ingest_pending(self.proj / "qa-out"), 2)
        self.assertTrue(run_folder.run_file(d, "form").with_suffix(".json.ingested").exists())
        self.assertTrue(
            run_folder.plan(d).with_suffix(".json.ingested").exists()
        )  # only its questions are kept (facts and bugs come from runs)
        con = core.connect()
        try:
            self.assertEqual(
                con.execute("SELECT draft_path FROM bugs").fetchone()[0], str((d / "bugs/BUG-1.md").resolve())
            )
        finally:
            con.close()
        self.assertEqual(ingest.ingest_pending(self.proj / "qa-out"), 0)

    def test_bad_report_fields_are_parked(self):
        for bad in (
            {"cases": [{"id": "TC-1", "status": "MAYBE"}]},
            {"cases": [{"status": "PASS"}]},
            {"cases": "TC-1 PASS"},
            {"questions": "why?"},
            {"not_tested": [1]},
            {"notes": ["x"]},
            {"questions": [{"status": "open"}]},
            {"not_tested": [{"category": "safety", "text": 3}]},
            {"env": "chrome"},
            {"env": {"url": ["x"]}},
            {"env": {"context": {"role": "editor"}}},
            {"bugs": [{"route": "/x", "title": "t", "annotated": "yes"}]},
        ):
            d = self.rundir("bad")
            f = run_folder.run_file(d, "x")
            f.write_text(json.dumps({**RUN_LIST, "bugs": [], **bad}))
            ingest.PARKED.clear()
            with contextlib.redirect_stderr(io.StringIO()):
                ingest.ingest_pending(self.proj / "qa-out")
            self.assertTrue(f.with_name("run-x.json.error").exists(), bad)
            f.with_name("run-x.json.error").unlink()
        good = {
            **RUN_LIST,
            "cases": [{"id": "TC-1", "status": "not run"}],
            "env": {"url": "u", "browser": "firefox"},
            # question and not-tested objects are valid too
            "questions": ["a?", {"text": "b?", "status": "resolved", "answer": "yes"}],
            "not_tested": ["c", {"category": "safety", "text": "d"}],
        }
        f.write_text(json.dumps(good))
        self.assertEqual(ingest.ingest_pending(d), 1)  # a run folder finds its qa-out

    def test_a_bug_the_tool_carried_into_a_resumed_run_is_no_new_sighting(self):
        """A page dispatched again: carry_prior puts the earlier attempt's bug back into the new run file, which goes
        in under the new run id. Nothing saw the bug again: it counts once, and a FIXED one stays FIXED."""
        from qa_sdet import results

        out = Path(self.tmp.name) / "qa-out"
        f = runfile(out / "r")
        old = {
            **run(bugs=[{"route": "/form", "title": "Save crashes", "symptom": "save 500"}]),
            "status": "INCOMPLETE",
            "cases": [{"id": "TC-1", "status": "FAIL", "bug": "BUG-1"}, {"id": "TC-2", "status": "NOT_RUN"}],
        }
        f.write_text(json.dumps(old))
        os.utime(f, (time.time() - 100, time.time() - 100))
        self.assertEqual(ingest.ingest_pending(out), 1)
        con = core.connect()
        con.execute("UPDATE bugs SET status='FIXED', fixed_ts=?", ("2000-01-01T00:00:00Z",))
        con.commit()
        con.close()
        (f.parent / "prior-x.json").write_text(json.dumps({"given": ["TC-2"], "ran": "2026-11-30", "run": old}))
        f.write_text(json.dumps({**old, "run_id": "r-again", "status": "COMPLETED", "bugs": [],
                                 "cases": [{"id": "TC-2", "status": "PASS", "actual": "ok"}]}))  # fmt: skip
        results.carry_prior(f.parent.parent, "x")
        self.assertEqual(len(json.loads(f.read_text())["bugs"]), 1)  # the report still shows the bug
        self.assertEqual(ingest.ingest_pending(out), 1)
        con = core.connect()
        self.assertEqual(tuple(con.execute("SELECT status, seen_count, regressed_count FROM bugs").fetchone()),
                         ("FIXED", 1, 0))  # fmt: skip
        con.close()

    def test_a_carried_bug_seen_again_on_the_next_resume_is_a_new_sighting(self):
        """Carried through one --resume (it keeps the first attempt's run_id), then re-sighted by its hash on the next:
        that attempt saw it, so it counts, as it does when the very next attempt sees it."""
        from qa_sdet import results

        out = Path(self.tmp.name) / "qa-out"
        f = runfile(out / "r")
        bug = {"route": "/form", "title": "Save crashes", "symptom": "save 500", "draft_path": "bugs/BUG-1.md"}
        first = {
            **run(bugs=[bug]),
            "run_id": "r-1",
            "status": "INCOMPLETE",
            "cases": [{"id": "TC-2", "status": "NOT_RUN"}],
        }
        f.write_text(json.dumps(first))
        os.utime(f, (time.time() - 100, time.time() - 100))
        self.assertEqual(ingest.ingest_pending(out), 1)
        h = self.con.execute("SELECT hash FROM bugs").fetchone()[0]

        def attempt(rid, bugs, age):
            (f.parent / "prior-x.json").write_text(json.dumps({"given": ["TC-2"], "run": json.loads(f.read_text())}))
            f.write_text(json.dumps({**first, "run_id": rid, "bugs": bugs}))
            results.carry_prior(f.parent.parent, "x")
            os.utime(f, (time.time() - age, time.time() - age))
            self.assertEqual(ingest.ingest_pending(out), 1)

        attempt("r-2", [], 50)  # not seen: carried with r-1's run id
        attempt("r-3", [{"route": "/form", "title": "Save crashes", "hash": h[:12]}], 0)  # seen again by its hash
        con = core.connect()
        self.assertEqual(tuple(con.execute("SELECT seen_count, last_run FROM bugs").fetchone()), (2, "r-3"))
        con.close()

    def test_a_bug_whose_hash_names_none_is_not_the_carried_bug_seen_again(self):
        """`n/a` is no bug reference (core.bug_ref): a bug of the carried one's title with it is not that bug seen
        again, so the carried draft keeps no `n/a` hash."""
        from qa_sdet import results

        f = runfile(Path(self.tmp.name) / "qa-out" / "r")
        bug = {"route": "/form", "title": "Save crashes", "symptom": "save 500", "draft_path": "bugs/BUG-1.md"}
        first = {
            **run(bugs=[bug]),
            "run_id": "r-1",
            "status": "INCOMPLETE",
            "cases": [{"id": "TC-1", "status": "FAIL", "bug": "BUG-1"}, {"id": "TC-2", "status": "NOT_RUN"}],
        }
        (f.parent / "prior-x.json").write_text(json.dumps({"given": ["TC-2"], "run": first}))
        f.write_text(
            json.dumps({**first, "run_id": "r-2", "bugs": [{"route": "/form", "title": "Save crashes", "hash": "n/a"}]})
        )
        results.carry_prior(f.parent.parent, "x")
        carried = [b for b in json.loads(f.read_text())["bugs"] if b.get("draft_path")]
        self.assertEqual([b.get("hash") for b in carried], [None])

    def test_deep_json_does_not_stop_other_ingests(self):  # a RecursionError in scrub used to abort the whole hook
        bad = run_folder.run_file(self.rundir("a"), "deep")
        bad.write_text("[" * 50000 + "]" * 50000)
        good = run_folder.run_file(self.rundir("b", runs=[("ok", RUN_LIST)]), "ok")
        ingest.PARKED.clear()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ingest.ingest_pending(self.proj / "qa-out"), 1)
        self.assertTrue(good.with_name("run-ok.json.ingested").exists())
        self.assertTrue(bad.with_name("run-deep.json.error").exists())
        self.assertEqual(len(ingest.PARKED), 1)

    def test_a_run_waits_while_the_config_is_unreadable_instead_of_landing_in_the_default_db(self):
        """The memory is <app>.db (docs/GUIDE.md, Memory DB). A config broken for a moment (a typo while it is edited) made the
        Stop hook store the run in default.db and stamp it ingested: once the config was fixed, the app's DB never got
        it. The run waits instead, and the next stop after the fix stores it in the app's DB."""
        del os.environ["QA_MEM_DB"]  # the DB the config's app names, as on a user's machine
        out = Path(self.tmp.name) / "qa-out"
        (out / "a").mkdir(parents=True)
        runfile(out / "a").write_text(json.dumps(run(facts=[{"kind": "note", "text": "hi"}])))
        core.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        core.CONFIG.write_text('{"app": "demo",}')
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(ingest.ingest_pending(out), 0)
        self.assertIn(str(core.CONFIG), err.getvalue())
        self.assertEqual([k for k, _ in notices(out)], ["config_unreadable"])
        self.assertFalse((core.DATA_DIR / "default.db").exists())
        self.assertFalse(run_folder.run_file(out / "a", "x").with_suffix(".json.ingested").exists())
        self.config(app="demo")
        self.assertEqual(ingest.ingest_pending(out), 1)
        self.assertTrue((core.DATA_DIR / "demo.db").exists())

    def test_concurrent_ingest_pending_rereads_under_lock(self):
        import fcntl
        import hashlib
        import threading

        out = Path(self.tmp.name) / "qa-out"
        d = out / "2026-11-24-race"
        d.mkdir(parents=True)
        rf = runfile(d)
        rf.write_text(json.dumps(run(facts=[{"kind": "note", "text": "OLD_STALE_FACT"}])))
        db = core.db_path()
        db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        entered_lock = threading.Event()
        real_flock = fcntl.flock
        # Hold the lock so worker B snapshots _pending before lock, while worker A ingests an updated file first.
        lock_fd = open(db.with_suffix(".lock"), "a")  # noqa: SIM115 - held across the threads, closed below
        real_flock(lock_fd, fcntl.LOCK_EX)

        def waiting_flock(fh, op):
            if fh is not lock_fd:
                entered_lock.set()
            return real_flock(fh, op)

        results = []
        with mock.patch.object(fcntl, "flock", side_effect=waiting_flock):
            t = threading.Thread(target=lambda: results.append(ingest.ingest_pending(out)))
            t.start()
            self.assertTrue(entered_lock.wait(5))
            # While B is blocked on flock, rewrite the run file and ingest it as A (holding lock_fd already).
            rf.write_text(json.dumps(run(facts=[{"kind": "note", "text": "NEW_FIXED_FACT"}])))
            con_a = core.connect()
            try:
                ingest._ingest_files(con_a, ingest.pending(out))
            finally:
                con_a.close()
            lock_fd.close()
            t.join(5)
        self.assertEqual(results, [0])  # B re-checked under the lock and did not re-ingest stale pre-lock bytes
        self.con.close()
        self.con = core.connect()
        self.assertEqual([r[0] for r in self.con.execute("SELECT text FROM facts")], ["NEW_FIXED_FACT"])
        self.assertEqual(
            run_folder.run_file(d, "x").with_suffix(".json.ingested").read_text().splitlines()[0],
            hashlib.sha1(rf.read_bytes(), usedforsecurity=False).hexdigest(),
        )


class PiStop(Closing):
    """The SubagentStop hook (`qa-mem ingest <qa-out>`) as Pi sends it: no transcript, its fields on stdin."""

    def test_pi_subagent_usage_brief_and_mapper_out_work_without_transcript(self):
        """Pi subagents pass structured `usage`, `brief` and `out` on stdin instead of a Claude transcript file."""
        from qa_sdet import plugin_log

        out = self.proj / "qa-out"
        self.logs()
        self.run_file(summary="ok")
        usage = {
            "models": ["github-copilot/gpt-6.2-sol"],
            "requests": 3,
            "peak_prompt": 42000,
            "over_100k": 0,
            "input": 30000,
            "cache_read": 10000,
            "cache_write": 2000,
            "output": 1200,
        }
        self.dispatch("other", route="/other", rid="ticket-other-1")  # the newest dispatch: the brief names the page
        code, said = self.stop(newest="other", agent_id="pi-exp-1", stop_hook_active=True, usage=usage)
        self.assertEqual(code, 0, said)
        mapper = {
            "agent_type": "qa-mapper",
            "agent_id": "pi-map-1",
            "out": str(out / "init/code-map-frontend.json"),
            "stop_hook_active": True,
            "usage": {**usage, "models": ["github-copilot/gemini-4-hydrogen"], "effort": "minimal"},
        }
        code, said = self.stop(**mapper)
        self.assertEqual(code, 0, said)

        events = [e for _, e in plugin_log.read_events(out)[0] if e["type"] == "agent_usage"]
        self.assertEqual(len(events), 2, events)
        self.assertEqual(
            (events[0]["role"], events[0]["slug"], events[0]["models"]),
            ("qa-explorer", "form", ["github-copilot/gpt-6.2-sol"]),
        )
        self.assertEqual(
            (events[1]["role"], events[1]["out"], events[1]["models"]),
            ("qa-mapper", "code-map-frontend.json", ["github-copilot/gemini-4-hydrogen"]),
        )
        self.assertEqual(events[1]["effort"], "minimal")  # Pi's child says the thinking level it ran at
        self.assertNotIn("effort", events[0])
        self.assertNotIn("configured_effort", events[1])  # Claude Code's config is no Pi run's
        pl_line = plugin_log.show_log(self.proj).splitlines()
        self.assertTrue(any("effort=minimal" in x for x in pl_line), pl_line)


class InitStatus(MemBase):
    """`qa-mem init-status <init dir>`: which mapper chunks of the newest scan are settled, and which to start again."""

    def test_settled_parked_missing_and_stale_maps(self):
        import hashlib

        d = Path(self.tmp.name) / "qa-out/init"
        d.mkdir(parents=True)

        def scan(name, sid, files):
            (d / f"scan-{name}.json").write_text(
                json.dumps({"scan_id": sid, "area": name.split("-")[0], "repos": [{"repo": "/r", "files": files}]})
            )

        def cmap(name, sid, sentinel=None, note=""):
            f = d / f"code-map-{name}.json"
            f.write_text(json.dumps({"scan_id": sid, "area": name.split("-")[0], "rows": []}))
            if sentinel:
                (d / f"{f.name}.{sentinel}").write_text(
                    f"{hashlib.sha1(f.read_bytes(), usedforsecurity=False).hexdigest()}\n2026-11-25T10:00:00Z {note}\n"
                )

        new = "20261125-100000"
        scan("frontend-1", f"frontend-1-{new}", ["a.jsx"])
        scan("frontend-2", f"frontend-2-{new}", ["b.jsx"])
        scan("frontend-3", f"frontend-3-{new}", ["c.jsx"])
        scan("backend", f"backend-{new}", ["d.js"])
        scan("tests", f"tests-{new}", [])  # nothing to read: settled, no mapper
        scan("old", "old-20261120-090000", ["x.js"])  # a scan file left from an earlier scan
        cmap("frontend-1", f"frontend-1-{new}", "ingested")
        (d / "code-map-frontend-1.json.ingested").write_text(
            (d / "code-map-frontend-1.json.ingested").read_text().split("\n")[0] + "\nT\ndropped rows: {'kind': 2}\n"
        )
        cmap("frontend-2", f"frontend-2-{new}", "error", "ValueError: row 3 has no label")
        cmap("backend", "backend-20261120-090000", "ingested")  # the mapper didn't write this scan's map
        code, out, _ = qa_mem("init-status", str(d))
        st = json.loads(out)
        self.assertEqual((code, st["total"], st["ingested"]), (0, 4, 1))
        self.assertEqual(st["dropped_rows"], {str(d / "code-map-frontend-1.json"): "{'kind': 2}"})
        retry = {Path(r["out"]).name: r for r in st["retry"]}
        self.assertEqual(set(retry), {"code-map-frontend-2.json", "code-map-frontend-3.json", "code-map-backend.json"})
        self.assertIn("row 3 has no label", retry["code-map-frontend-2.json"]["reason"])
        self.assertIn("no code map", retry["code-map-frontend-3.json"]["reason"])
        self.assertIn("older scan", retry["code-map-backend.json"]["reason"])
        self.assertEqual(
            (retry["code-map-backend.json"]["area"], retry["code-map-backend.json"]["scan"]),
            ("backend", str(d / "scan-backend.json")),
        )

    def test_init_status_warns_when_frontend_rows_use_route_absent_from_router(self):
        import hashlib

        d = Path(self.tmp.name) / "qa-out/init"
        d.mkdir(parents=True)
        stamp = "20261207-120000"
        (d / "routes.json").write_text(
            json.dumps(
                {
                    "router_routes": [
                        {"route": "/zones", "component": "Zones", "file": "src/routes.tsx", "source": "router"}
                    ],
                    "shell_routes": [
                        {"route": "/app/zones", "module_url": "/zones", "router_match": True, "source": "shell"},
                        {"route": "/app/stale", "module_url": "/old", "router_match": False, "source": "shell"},
                    ],
                }
            )
        )
        (d / "scan-frontend.json").write_text(
            json.dumps(
                {"scan_id": f"frontend-{stamp}", "area": "frontend", "repos": [{"path": "/r", "files": ["a.tsx"]}]}
            )
        )
        cm = d / "code-map-frontend.json"
        cm.write_text(
            json.dumps(
                {
                    "scan_id": f"frontend-{stamp}",
                    "area": "frontend",
                    "rows": [
                        {"page": "/zones", "kind": "locator", "label": "Save", "value": "#s", "file": "a.tsx:1"},
                        {"page": "/app/stale", "kind": "locator", "label": "Old", "value": "#o", "file": "a.tsx:2"},
                    ],
                }
            )
        )
        (d / "code-map-frontend.json.ingested").write_text(
            f"{hashlib.sha1(cm.read_bytes(), usedforsecurity=False).hexdigest()}\n2026-12-07T12:00:00Z\n"
        )
        code, out, _ = qa_mem("init-status", str(d))
        self.assertEqual(code, 0)
        st = json.loads(out)
        self.assertEqual(st["route_warnings"], ["code-map-frontend.json: 1 row on '/app/stale' (not in router routes)"])

    def test_init_status_surfaces_db_unmatched_shell_routes_even_when_init_dir_is_absent(self):
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (
                        "/zones",
                        "route",
                        "Zones",
                        "ZonesPage",
                        "src/routes.tsx:1",
                        "/r",
                        "frontend",
                        "t",
                        "src/routes.tsx",
                    ),
                    (
                        "/app/old",
                        "route",
                        "Old",
                        "module m1 at /old-page",
                        "public/config.json:3",
                        "/r",
                        "frontend",
                        "t",
                        "public/config.json",
                    ),
                ],
            )
        code, out, _ = qa_mem("init-status", str(self.t / "qa-out/init"))
        self.assertEqual(code, 0)
        st = json.loads(out)
        self.assertEqual(st["route_warnings"], ["shell route '/app/old' -> '/old-page' (no router entry)"])

    def test_manual_ingest_prints_summary_while_hook_stays_silent(self):
        import subprocess
        import sys

        root = Path(__file__).resolve().parents[1]
        qa_out = self.t / "proj/qa-out"
        d = qa_out / "tickets/PROJ-1-check/.data"
        d.mkdir(parents=True)
        (d / "plan.json").write_text(json.dumps({"kind": "plan", "tickets": [{"key": "PROJ-1"}], "cases": []}))
        env = dict(os.environ, QA_MEM_DB=str(self.t / "mem.db"))
        # Manual call (empty stdin): prints concise summary
        r1 = subprocess.run(
            [sys.executable, str(root / "bin/qa-mem"), "ingest", str(qa_out)],
            input="",
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("ingested 1 file", r1.stdout)
        self.assertIn("plans:", r1.stdout)
        # Re-run when nothing pending: still prints visible confirmation
        r2 = subprocess.run(
            [sys.executable, str(root / "bin/qa-mem"), "ingest", str(qa_out)],
            input="",
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("ingested 0 files (nothing pending)", r2.stdout)
        # Hook call (SubagentStop JSON on stdin): stays silent on stdout
        r3 = subprocess.run(
            [sys.executable, str(root / "bin/qa-mem"), "ingest", str(qa_out)],
            input=json.dumps({"hook_event_name": "SubagentStop", "stop_hook_active": False}),
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(r3.stdout, "")

    def test_init_status_shell_only_app_has_no_false_route_warnings_and_locked_ingest_reports_retry(self):
        """#90(1)+(2): shell-only app accepts all shell routes as known; manual ingest reports pending retry."""
        import io
        from contextlib import redirect_stderr, redirect_stdout

        d = self.t / "qa-out/init"
        d.mkdir(parents=True)
        (d / "scan-routes.json").write_text(
            json.dumps(
                {
                    "router_routes": [],
                    "shell_routes": [
                        {"route": "/zones", "router_match": False},
                        {"route": "/cameras", "router_match": False},
                        {"route": "/signals", "router_match": False},
                    ],
                }
            )
        )
        (d / "scan-frontend.json").write_text(
            json.dumps(
                {
                    "scan_id": "frontend-20261208-120000",
                    "area": "frontend",
                    "routes_file": str(d / "scan-routes.json"),
                    "repos": [{"path": "/r", "files": ["a.tsx"]}],
                }
            )
        )
        (d / "code-map-frontend.json").write_text(
            json.dumps(
                {
                    "scan_id": "frontend-20261208-120000",
                    "area": "frontend",
                    "rows": [
                        {
                            "page": "/zones",
                            "kind": "locator",
                            "label": "Z",
                            "value": "getByTestId('z')",
                            "file": "a.tsx:1",
                            "repo": "/r",
                        },
                        {
                            "page": "/cameras",
                            "kind": "locator",
                            "label": "C",
                            "value": "getByTestId('c')",
                            "file": "a.tsx:2",
                            "repo": "/r",
                        },
                        {
                            "page": "/signals",
                            "kind": "locator",
                            "label": "S",
                            "value": "getByTestId('s')",
                            "file": "a.tsx:3",
                            "repo": "/r",
                        },
                    ],
                }
            )
        )
        st = ingest.init_status(d)
        self.assertEqual(st["route_warnings"], [])

        # #90(2): locked DB reports pending retry, not "(nothing pending)"
        qa_out = self.t / "busy/qa-out"
        pdir = qa_out / "tickets/PROJ-46-busy/.data"
        pdir.mkdir(parents=True)
        (pdir / "plan.json").write_text(json.dumps({"kind": "plan", "tickets": [{"key": "PROJ-46"}], "cases": []}))
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli, "hook_input", return_value={}),
            mock.patch.object(ingest, "ingest_plan", side_effect=sqlite3.OperationalError("database is locked")),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            rc = cli._ingest_pending([str(qa_out)])
        self.assertEqual(rc, 0)
        self.assertIn("pending retry", out_buf.getvalue())
        self.assertNotIn("nothing pending", out_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
