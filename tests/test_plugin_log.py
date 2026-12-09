"""The plugin log (qa_sdet.plugin_log, digest): JSONL capture, scrubbing, anonymization, digest export, cursor, show and
clear."""

import json
import os
import re
import stat
import sys
import time
import unittest

from support import ROOT, Base, FakeBrowser, cli, core

from qa_sdet import digest, run_folder, usage


class PluginLogCore(Base):
    def _mod(self):
        from qa_sdet import plugin_log

        return plugin_log

    def test_a_secret_names_value_is_masked(self):  # #69: a log, as evidence is; its own masks miss these names
        pl = self._mod()
        for text, want in (
            (
                "tool_fail: Set-Cookie refused JSESSIONID=1A2B3C4D5E",
                "tool_fail: Set-Cookie refused JSESSIONID=[REDACTED]",
            ),
            ("Session ID: 4711 expired", "Session ID: [REDACTED] expired"),
            (
                "curl -H 'Cookie: a=1; sid=S3cr3tVal99' https://qa.example/api",
                "curl -H 'Cookie: [REDACTED]' https://qa.example/api",
            ),
            (
                "curl -b 'a=1; sid=S3cr3tVal99' https://qa.example/api",
                "curl -b '[REDACTED]' https://qa.example/api",
            ),
            (
                'curl --cookie "theme=dark; sid=S3cr3tVal99" https://qa.example/api',
                'curl --cookie "[REDACTED]" https://qa.example/api',
            ),
            ("X-Session-Id: S3cr3tVal99", "X-Session-Id: [REDACTED]"),
            (
                "curl -b 'cookies.txt' 'https://qa.example/api?page=2'",
                "curl -b 'cookies.txt' 'https://qa.example/api?page=2'",
            ),
        ):
            self.assertEqual(pl.scrub_text(text, 0), want)

    def test_append_scrubs_secrets_stamps_version_and_caps(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        version = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["version"]
        ok = pl.append_event(
            home,
            "denial",
            {
                "agent": "qa-explorer",
                "layer": "guard",
                "reason": "blocked with Bearer eyJhbGciOiJIUzI1NiJ9.payload123.sig123",
                "call": "curl -u bob:pw123 -H 'Authorization: Bearer tok9999999999999999' "
                "'https://u:pw456@qa.corp.example/?token=s3cr3t' --password hiddenpw JIRA_API_TOKEN=tokxyz",
            },
        )
        self.assertTrue(ok)
        log = home / pl.LOG_NAME
        rec = json.loads(log.read_text().strip())
        self.assertEqual(
            (rec["v"], rec["type"], rec["agent"], rec["layer"]), (version, "denial", "qa-explorer", "guard")
        )
        self.assertRegex(rec["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        raw = log.read_text()
        for secret in (
            "eyJhbGciOiJIUzI1NiJ9",
            "payload123",
            "pw123",
            "tok9999999999999999",
            "pw456",
            "s3cr3t",
            "hiddenpw",
            "tokxyz",
        ):
            self.assertNotIn(secret, raw, secret)

    def test_rotation_caps_jsonl_to_max_events(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        log = home / pl.LOG_NAME
        seed = [
            json.dumps(
                {
                    "ts": "2026-11-20T00:00:00Z",
                    "v": "0.4.0",
                    "type": "nudge",
                    "kind": "spin",
                    "detail": "x" * 120,
                    "n": i,
                }
            )
            for i in range(pl.MAX_EVENTS + 350)
        ]
        log.write_text("\n".join(seed) + "\n")
        self.assertTrue(pl.append_event(home, "nudge", {"kind": "stuck", "detail": "click e5"}))
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), pl.MAX_EVENTS)
        last = json.loads(lines[-1])
        self.assertEqual((last["type"], last["detail"]), ("nudge", "click e5"))

    def test_an_event_holding_a_unicode_line_separator_stays_one_event(self):
        # JSON keeps U+2028, U+2029 and U+0085 raw (ensure_ascii=False): only "\n" ends a JSONL line
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        for ch in ("\u2028", "\u2029", "\x85"):
            pl.append_event(home, "tool_fail", {"agent": "qa-explorer", "error": f"button{ch}Save failed"})
        items, bad = pl.read_events(home)
        self.assertEqual((len(items), bad), (3, 0))
        self.assertIn("Save failed", pl.show_log(self.proj))
        self.assertEqual(digest.export_digest(self.proj, preview=True)["events"], 3)

    def test_a_trim_cuts_the_log_at_event_boundaries_only(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        log = home / pl.LOG_NAME
        seed = [json.dumps({"ts": "2026-11-20T00:00:00Z", "type": "nudge", "detail": "x\u2028" * 60, "n": i},
                           ensure_ascii=False) for i in range(pl.TRIM_HIGH + 5)]  # fmt: skip
        log.write_text("\n".join(seed) + "\n", encoding="utf-8")
        pl.append_event(home, "nudge", {"detail": "newest"})
        items, bad = pl.read_events(home)
        self.assertEqual((len(items), bad), (pl.MAX_EVENTS, 0))
        self.assertEqual((items[0][1]["n"], items[-1][1]["detail"]), (pl.TRIM_HIGH + 6 - pl.MAX_EVENTS, "newest"))

    def _seed(self, home, n, notes=(), detail="x" * 120):
        """n events in the log, oldest first, numbered `n`: nudges, and user notes at the numbers in `notes`."""
        pl = self._mod()
        rows = [
            {"ts": "2026-11-20T00:00:00Z", "type": "user_note" if i in notes else "nudge", "detail": detail, "n": i}
            for i in range(n)
        ]
        (home / pl.LOG_NAME).write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))

    def test_a_log_just_past_its_cap_is_not_rewritten_on_every_append(self):
        """Found in an audit: past MAX_EVENTS lines every append read, decoded and rewrote the whole log. It is left
        alone until TRIM_HIGH lines, then cut back to MAX_EVENTS."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        log = home / pl.LOG_NAME
        self._seed(home, pl.MAX_EVENTS + 50)
        inode = log.stat().st_ino
        self.assertGreater(log.stat().st_size, pl.TRIM_BYTES)
        pl.append_event(home, "nudge", {"detail": "newest"})
        self.assertEqual((len(log.read_text().splitlines()), log.stat().st_ino), (pl.MAX_EVENTS + 51, inode))
        self._seed(home, pl.TRIM_HIGH + 5)
        pl.append_event(home, "nudge", {"detail": "newest"})
        items, _ = pl.read_events(home)
        self.assertEqual(len(items), pl.MAX_EVENTS)
        self.assertEqual((items[0][1]["n"], items[-1][1]["detail"]), (pl.TRIM_HIGH + 6 - pl.MAX_EVENTS, "newest"))

    def test_a_trim_keeps_the_users_notes_a_flood_of_errors_would_push_out(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self._seed(home, 2300, notes=range(3))
        pl.append_event(home, "nudge", {"detail": "newest"})
        items, _ = pl.read_events(home)
        notes = [d["n"] for _, d in items if d["type"] == "user_note"]
        self.assertEqual((len(items), notes, items[-1][1]["detail"]), (pl.MAX_EVENTS, [0, 1, 2], "newest"))
        self._seed(home, pl.TRIM_HIGH + 100, notes=range(pl.MAX_PINNED_NOTES + 50))  # the newest MAX_PINNED_NOTES
        pl.append_event(home, "nudge", {"detail": "newest"})
        items, _ = pl.read_events(home)
        notes = [d["n"] for _, d in items if d["type"] == "user_note"]
        self.assertEqual((len(items), notes), (pl.MAX_EVENTS, list(range(50, pl.MAX_PINNED_NOTES + 50))))

    def test_a_trim_holds_the_log_under_its_byte_cap(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self._seed(home, 40, detail="x" * 100_000)  # 4 MB in 40 events
        pl.append_event(home, "nudge", {"detail": "newest"})
        items, bad = pl.read_events(home)
        self.assertLessEqual((home / pl.LOG_NAME).stat().st_size, pl.MAX_BYTES)
        kept = [d.get("n") for _, d in items[:-1]]
        self.assertEqual((items[-1][1]["detail"], bad), ("newest", 0))
        self.assertEqual(kept, list(range(40 - len(kept), 40)))  # the newest, as many as fit
        self.assertGreater(len(kept), pl.MAX_BYTES // 100_100 - 2)

    def test_a_log_over_the_read_cap_keeps_and_shows_its_newest_events(self):
        """Found in an audit: a log over READ_CAP was read from its start, so the reader saw only its oldest events
        and a trim kept those, dropping every newer one."""
        from unittest import mock

        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self._seed(home, 3000)
        with mock.patch.object(pl, "READ_CAP", 50_000):
            items, bad = pl.read_events(home)
            self.assertEqual((items[-1][1]["n"], bad), (2999, 0))  # the newest, and no half line
            with mock.patch.object(pl, "MAX_BYTES", 100_000):
                pl.append_event(home, "nudge", {"detail": "newest"})
        items, bad = pl.read_events(home)
        self.assertEqual((items[-1][1]["detail"], items[-2][1]["n"], bad), ("newest", 2999, 0))
        self.assertLessEqual((home / pl.LOG_NAME).stat().st_size, 100_000)

    def test_an_event_appended_during_a_trim_is_kept(self):  # parallel hooks: the trim's rewrite dropped it
        import subprocess
        import tempfile
        import time
        from unittest import mock

        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        seed = [json.dumps({"ts": "2026-11-20T00:00:00Z", "type": "nudge", "detail": "x" * 120, "n": i})
                for i in range(pl.TRIM_HIGH)]  # fmt: skip
        (home / pl.LOG_NAME).write_text("\n".join(seed) + "\n")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from qa_sdet import plugin_log as pl; "
                "pl.append_event(sys.argv[2], 'nudge', {'detail': 'other hook'})")  # fmt: skip
        real, other = tempfile.mkstemp, []

        def mkstemp(*a, **k):  # between the trim's read and its replace, another hook appends
            if not other:
                other.append(subprocess.Popen([sys.executable, "-c", code, str(ROOT / "lib"), str(home)]))
                time.sleep(0.5)
            return real(*a, **k)

        with mock.patch.object(pl.tempfile, "mkstemp", mkstemp):
            pl.append_event(home, "nudge", {"detail": "this hook"})
        other[0].wait(10)
        details = [d.get("detail") for _, d in pl.read_events(home)[0]]
        self.assertEqual(details[-2:], ["this hook", "other hook"])

    def test_an_append_never_waits_on_a_held_log_lock(self):  # found in an audit: qa-mem and the hooks hung on it
        import fcntl
        import subprocess
        import time

        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from qa_sdet import plugin_log as pl; "
                "print(pl.append_event(sys.argv[2], 'nudge', {'detail': 'while held'}))")  # fmt: skip
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            t0 = time.monotonic()
            out = subprocess.run([sys.executable, "-c", code, str(ROOT / "lib"), str(home)], capture_output=True,
                                 text=True, timeout=9).stdout  # fmt: skip
            took = time.monotonic() - t0
        finally:
            os.close(fd)
        self.assertEqual(out.strip(), "True")
        self.assertLess(took, 5)
        self.assertEqual([d.get("detail") for _, d in self._mod().read_events(home)[0]], ["while held"])

    def test_disabled_via_config_writes_nothing_and_refuses_manual_note(self):
        pl = self._mod()
        self.config(pluginLog=False)
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self.assertFalse(pl.append_event(home, "nudge", {"kind": "spin"}))
        self.assertFalse((home / pl.LOG_NAME).exists())
        with self.assertRaises(core.BadInput) as ctx:
            pl.add_note(self.proj, "annoying report layout")
        self.assertIn("pluginLog", str(ctx.exception))
        self.assertFalse((home / pl.LOG_NAME).exists())

    def test_symlink_and_fifo_never_followed_or_raise(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        victim = self.t / "victim.txt"
        victim.write_text("keep\n")
        log = home / pl.LOG_NAME
        log.symlink_to(victim)
        self.assertFalse(pl.append_event(home, "nudge", {"kind": "spin"}))
        self.assertEqual(victim.read_text(), "keep\n")
        log.unlink()
        os.mkfifo(log)
        self.assertFalse(pl.append_event(home, "nudge", {"kind": "spin"}))

    def test_the_log_sits_in_the_projects_qa_out(self):
        """Every writer and reader of the log, given the project, qa-out or a run folder, uses the project's qa-out; a
        writer that may not create it makes nothing."""
        pl = self._mod()
        self.assertFalse(pl.append_event(self.proj, "nudge", {"kind": "spin"}))  # no qa-out yet
        self.assertFalse(self.home.exists())
        self.assertTrue(pl.append_event(self.proj, "nudge", {"kind": "spin"}, create=True))
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        ticket = self.rundir("PROJ-1")
        self.assertTrue(pl.append_event(ticket, "nudge", {"kind": "stuck"}))
        self.assertEqual([d["kind"] for _, d in pl.read_events(self.proj)[0]], ["spin", "stuck"])
        self.assertEqual(pl.read_events(ticket), pl.read_events(self.home))
        self.assertTrue((self.home / pl.LOG_NAME).is_file())
        pl.write_cursor(ticket, "abc", "t")
        self.assertEqual(pl.read_cursor(self.home), {"ts": "t", "line_hash": "abc"})
        self.assertEqual(pl.drop_lines(self.proj, [pl.read_events(self.home)[0][0][0]]), 1)
        self.assertFalse((self.home / pl.CURSOR_NAME).exists())
        explore = self.home / "runs/2026-11-30-explore"
        run_folder.data(explore).mkdir(parents=True)
        self.assertTrue(pl.append_event(explore, "notice", {"kind": "x"}))
        self.assertEqual([d["kind"] for _, d in pl.read_events(self.home)[0]], ["stuck", "x"])

    def test_a_note_names_the_newest_run_in_qa_out_or_its_runs(self):
        pl = self._mod()
        ticket = self.rundir("PROJ-1", runs=[("form", {"run_id": "t", "mode": "ticket", "target": "/form"})])
        explore = self.home / "runs/2026-11-30-explore-zones"
        run_folder.data(explore).mkdir(parents=True)
        run_folder.run_file(explore, "zones").write_text(json.dumps({"mode": "explore", "target": "/zones"}))
        os.utime(ticket, (1, 1))
        rec = pl.add_note(self.proj, "first")
        self.assertEqual((rec["run"], rec["mode"], rec["route"]), ("2026-11-30-explore-zones", "explore", "/zones"))
        os.utime(explore, (1, 1))
        os.utime(ticket, None)
        self.assertEqual(pl.add_note(self.proj, "second")["run"], "PROJ-1")
        live = {"expires": time.time() + 60, "run_dir": str(explore), "slug": "zones"}
        (self.home / ".active").write_text(json.dumps(live))  # a live marker names its run
        self.assertEqual(pl.add_note(self.proj, "third")["run"], "2026-11-30-explore-zones")

    def test_a_page_dispatched_again_is_named_by_its_brief_before_its_first_record(self):  # #22 review
        """The earlier attempt's run file is no record of this one: until the explorer records, its brief says the
        page's mode and route."""
        pl = self._mod()
        run = self.home / "runs/2026-11-30-explore-zones"
        run_folder.data(run).mkdir(parents=True)
        run_folder.run_file(run, "zones").write_text(json.dumps({"run_id": "r1", "mode": "ticket", "target": "/old"}))
        run_folder.brief(run, "zones").write_text(
            "# Explorer brief: /zones\n\nroute: /zones\nrun_id: r2\nmode: explore\n"
        )
        live = {"expires": time.time() + 60, "run_dir": str(run), "slug": "zones"}
        (self.home / ".active").write_text(json.dumps(live))
        rec = pl.add_note(self.proj, "stuck on the map")
        self.assertEqual((rec["run"], rec["mode"], rec["route"]), ("2026-11-30-explore-zones", "explore", "/zones"))

    def test_manual_note_attaches_latest_run_context_and_validates(self):
        pl = self._mod()
        self.rundir(
            "2026-11-25-PROJ-42",
            runs=[
                (
                    "incidents",
                    {
                        "run_id": "ticket-incidents-1",
                        "mode": "ticket",
                        "target": "/incidents/99",
                        "status": "INCOMPLETE",
                    },
                )
            ],
        )
        rec = pl.add_note(self.proj, "Explorer retried disabled Save button 3 times", kind="nuisance", severity="med")
        self.assertEqual((rec["type"], rec["kind"], rec["severity"]), ("user_note", "nuisance", "med"))
        self.assertEqual(rec["run"], "2026-11-25-PROJ-42")
        self.assertEqual(rec["slug"], "incidents")
        self.assertEqual(rec["mode"], "ticket")
        self.assertEqual(rec["route"], "/incidents/:id")
        with self.assertRaises(core.BadInput):
            pl.add_note(self.proj, "bad kind", kind="rant")
        with self.assertRaises(core.BadInput):
            pl.add_note(self.proj, "bad sev", severity="urgent")
        with self.assertRaises(core.BadInput):
            pl.add_note(self.proj, "   ")

    def test_a_note_names_the_newest_run_in_tickets_too(self):
        pl = self._mod()
        old = self.rundir("2026-11-25-PROJ-42", runs=[("a", {"run_id": "r-1", "mode": "ticket", "target": "/a"})])
        os.utime(old, (1, 1))
        self.rundir("tickets/PROJ-43-zones", runs=[("zones", {"run_id": "r-2", "mode": "ticket", "target": "/zones"})])
        rec = pl.add_note(self.proj, "the zones table loads slowly")
        self.assertEqual((rec["run"], rec["slug"]), ("PROJ-43-zones", "zones"))
        self.assertNotEqual(rec["run"], "tickets")  # tickets/ itself is no run


class PluginLogAnonymizerAndExport(Base):
    def _mod(self):
        from qa_sdet import plugin_log

        return plugin_log

    def test_anonymizer_strips_work_identifiers_but_keeps_structure_and_tech_tokens(self):
        self.config(
            app="TrafficControl",
            qaBaseUrl="https://qa.acme-corp.internal",
            allowedHosts=["qa.acme-corp.internal", "api.acme-corp.internal"],
            ssoHost="login.microsoftonline.com",
            jiraProject="TRAF",
            jiraKeyPrefix="TRAF",
            sourcePaths=["/home/alice/work/traffic-ui", "/home/alice/work/traffic-api"],
        )
        anon = digest.Anonymizer(self.proj, core.config())
        txt = anon.text(
            "TrafficControl failed on https://qa.acme-corp.internal/incidents/4521?owner=alice&tab=2 "
            "and https://api.acme-corp.internal/v1/items/550e8400-e29b-41d4-a716-446655440000 "
            "via login.microsoftonline.com for TRAF-1234 and OPS-99 (TC-1, AC-2, BUG-3, HTTP-500, UTF-8, SHA-256) "
            f"at {self.proj}/qa-out/2026-11-25-TRAF-1234 and /home/alice/work/traffic-ui/src/App.tsx "
            "contact alice@acme-corp.internal localhost:8765"
        )
        for leak in (
            "TrafficControl",
            "qa.acme-corp.internal",
            "api.acme-corp.internal",
            "login.microsoftonline.com",
            "TRAF-1234",
            "OPS-99",
            "/home/alice",
            "alice@acme-corp.internal",
            "4521",
            "550e8400-e29b-41d4-a716-446655440000",
            "owner=alice",
            "incidents",
            "/items",
            "App.tsx",
        ):
            self.assertNotIn(leak, txt, f"leaked {leak!r} in: {txt}")
        for keep in (
            "<app>",
            "<host-1>",
            "<host-2>",
            "<sso-host>",
            "TICKET-1",
            "TICKET-2",
            "TC-1",
            "AC-2",
            "BUG-3",
            "HTTP-500",
            "UTF-8",
            "SHA-256",
            "<project>/qa-out/2026-11-25-TICKET-1",
            "<src-1>/w",
            ".tsx",
            "/:id",
            "<email>",
            "localhost:8765",
        ):
            self.assertIn(keep, txt, f"missing {keep!r} in: {txt}")

        cmd = anon.command(
            "playwright-cli -s=qa fill e12 'Secret Customer Name' && "
            "playwright-cli -s=qa eval \"document.querySelector('.corp-secret').textContent\" && "
            "acli jira workitem search --jql 'project = TRAF AND summary ~ \"payroll\"' --json && "
            "qa-mem dispatch /home/alice/proj/qa-out/r --route /incidents/42 --focus 'payroll totals' --known-bugs"
        )
        for leak in ("Secret Customer Name", "corp-secret", "payroll", "/home/alice", "TRAF"):
            self.assertNotIn(leak, cmd, f"leaked {leak!r} in cmd: {cmd}")
        for keep in (
            "playwright-cli",
            "fill e12",
            "eval",
            "acli jira workitem search",
            "--jql",
            "qa-mem dispatch",
            "--known-bugs",
        ):
            self.assertIn(keep, cmd, f"missing {keep!r} in cmd: {cmd}")

    def test_a_url_with_a_credential_in_it_still_loses_its_host(self):
        """The credential is masked first (`https://[REDACTED]@host/`, or the guard's `[masked]`): the URL that is left
        has its host aliased as any other, not kept because an `@` stands before it."""
        guard_mask = "curl https://[masked]@db.acmefin.net/payroll"  # hooks/guard_log.mask of a call with user:pass@
        anon = digest.Anonymizer(self.proj, core.config())
        for text in (
            "curl https://admin:hunter22@db.acmefin.net/payroll",
            "net::ERR_NAME_NOT_RESOLVED at https://admin:hunter22@db.acmefin.com/",
            guard_mask,
        ):
            for fn in (anon.text, anon.command, anon.excerpt):
                out = fn(text)
                self.assertNotIn("acmefin", out, f"{fn.__name__}: {out}")
                self.assertNotIn("hunter22", out)
        fresh = digest.Anonymizer(self.proj, core.config())
        self.assertEqual(fresh.text("curl https://admin:hunter22@db.acmefin.net/x"), "curl https://<host-1>/w1")

    def test_a_url_of_any_scheme_loses_its_host_and_its_path(self):
        """Found by the audit: only an http(s) URL had its host aliased, so a database's connection URL kept it (the
        credential masked, `[REDACTED]@db.…`, which the bare-host rule never reads after an `@`)."""
        sec = "S3cr3tFAKEvalue42"
        anon = digest.Anonymizer(self.proj, {})
        for text in (
            f"connect postgres://qa_app:{sec}@db.acmetransit.com:5432/roster failed",
            f"redis://:{sec}@cache.acmetransit.com:6379/0",
            "mongodb+srv://cluster0.acmetransit.net/roster?retryWrites=true",
            "git clone ssh://git@code.acmetransit.com/roster.git",
        ):
            for fn in (anon.text, anon.command, anon.excerpt):
                with self.subTest(text=text, fn=fn.__name__):
                    out = fn(text)
                    self.assertNotIn("acmetransit", out)
                    self.assertNotIn("roster", out)
                    self.assertNotIn(sec, out)
        self.assertEqual(
            digest.Anonymizer(self.proj, {}).text(f"postgres://qa_app:{sec}@db.acmetransit.com:5432/roster"),
            "postgres://<host-1>/w1",
        )

    def test_an_excerpt_redacts_quoted_text_past_an_apostrophe_a_length_or_the_logs_cut(self):
        """Found by the audit: a quote ended at the first apostrophe (`can't`), a quote over 200 characters stayed,
        and one the log's 400-character cut left open stayed: each from its first quote to the last of its kind on
        the line, an unclosed one to the end."""
        anon = digest.Anonymizer(self.proj, {})
        long = "Northgate " * 30
        for text in (
            "run-cases: case TC-2 step 3: can't parse capture target 'Northgate crew roster total'",
            "bug 'Depot manager can't reassign Northgate crews': no draft",
            f"evidence: no element matches '{long}'",
            f'evidence: no element matches "{long}"',
            "evidence: no element matches 'Northgate crew roster tot",
            'fill e5 "Northgate',
        ):
            with self.subTest(text=text[:40]):
                out = anon.excerpt(text)
                self.assertNotIn("Northgate", out)
                self.assertIn("<redacted>", out)
        self.assertEqual(
            anon.excerpt("bug 'Depot can't move' and \"Northgate\" kept"), "bug '<redacted>' and '<redacted>' kept"
        )

    def test_a_stop_bounce_item_shows_no_quoted_text(self):
        """Found by the audit: a stop_bounce item went through text(), not excerpt() as a notice's items do, so what
        it quoted (a bug's title) reached the digest, and the bounce normalizer's quote stopped at an apostrophe."""
        item = "bug 'Depot manager can't reassign Northgate crews' has no draft"
        events = [
            {"type": "stop_bounce", "agent": "qa-explorer", "kind": "verify_run", "items": [item], "ts": f"t{i}"}
            for i in range(2)
        ]
        events.append({"type": "notice", "kind": "bounce_unresolved", "agent": "qa-explorer", "items": [item]})
        md = digest.render_digest(events, digest.Anonymizer(self.proj, {}))
        self.assertIn("Stop-Hook Bounces", md)
        self.assertIn("`recurring_stop_bounces`", md)
        self.assertNotIn("Northgate", md)
        self.assertNotIn("Depot", md)

    def test_a_command_aliases_a_one_level_relative_path(self):
        """Found by the audit: a word that starts with `./` or `../` was kept whole as a path, and text() keeps a
        short relative path, so a sibling repo's name (`../acme-billing-api`) reached the digest."""
        anon = digest.Anonymizer(self.proj, {})
        for cmd in (
            "cd ../acme-billing-api && git status",
            "./acme-billing-tool --help",
            "ls ../../acme-billing-api/src",
        ):
            with self.subTest(cmd=cmd):
                self.assertNotIn("acme", anon.command(cmd))
        self.assertEqual(
            digest.Anonymizer(self.proj, {}).command("cd ../acme-billing-api && git status"), "cd ../w1 && git status"
        )

    def test_an_excerpt_shows_nothing_of_a_snapshot(self):
        """Found by the audit: page text after `### Snapshot` (playwright-cli's output, the log's line breaks gone) is
        unquoted, so it stayed in a failed call's excerpt."""
        anon = digest.Anonymizer(self.proj, {})
        out = anon.excerpt(
            "### Page - Page URL: https://qa.example.com/depots ### Snapshot - paragraph [ref=e4]: Northgate Depot is closed"
        )
        self.assertNotIn("Northgate", out)
        self.assertTrue(out.endswith("### Snapshot <redacted>"), out)

    def test_the_projects_qa_out_shows_under_the_project_alias(self):
        """A path in the project's qa-out shows as <project>/qa-out/… with the plugin's own names below it kept."""
        self.proj = self.t / "zone-planner"
        self.proj.mkdir()
        out = core.qa_out_of(self.proj)
        anon = digest.Anonymizer(self.proj, {})
        txt = anon.text(
            f"wrote {out}/runs/2026-11-30-explore-depots/.data/run-depots.json, {out}/INBOX.md, "
            f"{out}/init/code-map-frontend.json, {out}/tickets/PROJ-7-depot-hours/REPORT.md, "
            f"{out}/archive/PROJ-8-old-zone/REPORT.md and {out}/traces/2026-12-02-depot-closures.md"
        )
        for leak in ("zone-planner", "depots", "closures", "hours", "old-zone"):
            self.assertNotIn(leak, txt, f"leaked {leak!r} in: {txt}")
        for keep in (
            "<project>/qa-out/runs/2026-11-30-",
            "/.data/run-",
            "<project>/qa-out/INBOX.md",
            "<project>/qa-out/init/",
            "<project>/qa-out/tickets/",  # a ticket's folder: its name aliased, the folder it sits in kept
            "<project>/qa-out/archive/",  # an archived ticket's folder: its name aliased, archive/ kept
            "/REPORT.md",
            "<project>/qa-out/traces/2026-12-02-",  # a saved /qa-sdet:qa-plan --trace report
        ):
            self.assertIn(keep, txt)

    def test_the_digest_keeps_no_word_of_the_app_its_routes_its_source_or_its_locators(self):
        """Found live: of a digest's 202 lines, 82 held real route words, 7 test ids or component names, 2 record names,
        1 the source host with the company's name and a repository path, 1 a source path. Routes were kept by design,
        and only the configured hosts were masked. One word gets one alias in an export, so shapes still compare."""
        self.config(qaBaseUrl="https://qa.acme-corp.internal", sourcePaths=["/home/alice/work/traffic-ui"])
        anon = digest.Anonymizer(self.proj, core.config())
        txt = anon.text(
            "the card for /zones/4521/schedule and /zones/9/history lists /incidents twice; "
            "git clone git.acme-corp.com/traffic/ui.git failed, see gitlab.acme.io and "
            "/home/alice/work/traffic-ui/src/zones/ZoneDialog.tsx; "
            f"{self.proj}/qa-out/2026-11-28-zones/.data/run-zones-locators.json has "
            """locator('#zone-frame').contentFrame().getByTestId('zone-save-button') and """
            "getByRole('button', { name: 'Delete Zone 7' }) not getByText(\"Main Street\"); "
            "/usr/bin/python3 /dev/null and qa-out/plan.json stay"
        )
        for leak in ("zones", "schedule", "history", "incidents", "acme", "traffic", "ZoneDialog", "zone-", "Zone 7"):
            self.assertNotIn(leak, txt, f"leaked {leak!r} in: {txt}")
        self.assertNotIn("Main Street", txt)
        route = re.search(r"card for (/w\d+)/:id/(w\d+) and (/w\d+)/:id/(w\d+) lists (/w\d+) twice", txt)
        self.assertTrue(route, txt)
        self.assertEqual(route.group(1), route.group(3))  # the same word, the same alias
        self.assertEqual(len({route.group(1)[1:], route.group(2), route.group(4), route.group(5)[1:]}), 4)
        for keep in (
            f"<project>/qa-out/2026-11-28-{route.group(1)[1:]}/.data/run-",
            ".json",
            "<src-1>/",
            ".tsx",
            "locator('<redacted>').contentFrame().getByTestId('<redacted>')",
            "getByRole('button', <redacted>)",
            "getByText('<redacted>')",
            "/usr/bin/python3 /dev/null",
            "qa-out/plan.json",
        ):
            self.assertIn(keep, txt, f"missing {keep!r} in: {txt}")
        self.assertNotIn(
            "ZoneDialog", anon.text("ZoneDialog.tsx throws; see guard_log.py and src/zones/ZoneDialog.tsx")
        )
        self.assertIn("see guard_log.py and ", anon.text("ZoneDialog.tsx throws; see guard_log.py and x"))
        self.assertEqual(anon.text("PASS/FAIL and/or 3/4 hooks/guard.py"), "PASS/FAIL and/or 3/4 hooks/guard.py")
        # found in an audit: the same words outside a path: a run file or a run id named alone, a dotted file name, a
        # selector by attribute
        bare = anon.text(
            "write run-zones-locators.json, read brief-zones.md and requests-zones.log of ticket-zones-20261129-1733; "
            "zones.component.ts:12 throws at [data-testid=zones-save] and [id^='zones']"
        )
        self.assertNotIn("zones", bare)
        for keep in ("run-w", ".json", "brief-w", "requests-w", ".log", "ticket-w", "-20261129-1733", ".ts:12"):
            self.assertIn(keep, bare, bare)
        self.assertIn("[data-testid=<redacted>] and [id^=<redacted>]", bare)
        # every page file run_folder names, bodies and auto-locators too (#22 review: the anonymizer's own list missed them)
        files = anon.text("read bodies-zones.json and auto-locators-zones.jsonl")
        self.assertNotIn("zones", files)
        self.assertIn("bodies-w", files)
        self.assertIn("auto-locators-w", files)
        self.assertEqual(
            anon.text("run-1.json plan.json BUG-3.md TC-2 map-4.png"), "run-1.json plan.json BUG-3.md TC-2 map-4.png"
        )
        self.assertEqual(anon.name("2026-11-28-zones"), f"2026-11-28-{route.group(1)[1:]}")
        self.assertEqual(anon.name("2026-11-28-TRAF-12"), "2026-11-28-TICKET-1")
        self.assertNotIn("zones", anon.name("zones-locators"))
        self.assertEqual(anon.route("/zones/4521"), f"{route.group(1)}/:id")
        got = anon.excerpt("Error: locator.click: Timeout 5000ms exceeded waiting for 'North Depot' row \"Zone 7\"")
        self.assertEqual(got, "Error: locator.click: Timeout 5000ms exceeded waiting for '<redacted>' row '<redacted>'")
        # found live in the re-check of the digest: the slug a command was given, and the program of a text tool in a
        # refused call (the log keeps a call's first 300 characters, so its quote may never close)
        slug = anon.text("bounce: qa-mem locators-check '<out>' --slug zones-schedule; --slug=zones kept nothing")
        self.assertNotIn("zones", slug)
        self.assertRegex(slug, r"--slug w\d+; --slug=w\d+ kept")
        # found in a real digest: dispatch's refusal names the live run's page by its slug
        live = anon.text(
            "dispatch: another run is live: /p/qa-out/runs/r (page zones-schedule). One explorer at a time"
        )
        self.assertNotIn("zones", live)
        self.assertRegex(live, r"\(page w\d+\)\. One explorer")
        closed = anon.text(
            "the run in /p/qa-out/runs/r (page zones-schedule): `qa-mem teardown '/p' '/r' 'zones-schedule'`"
        )
        self.assertNotIn("zones", closed)  # the slug quoted again, masked by value
        sed = """sed -i 's/{"target": "Zone number", "n": 1}/x/' qa-out/2026-11-28-a/.data/plan.json"""
        self.assertIn("sed -i '<redacted>' qa-out/", anon.command(sed))
        for cmd in (
            sed,
            sed[:34],
            'grep -n -A 2 "Zone number" qa-out/2026-11-28-a/REPORT.md',
            """jq '.cases[] | select(.title == "Zone number")' qa-out/2026-11-28-a/.data/plan.json""",
            """qa-mem card /a | awk -F: '/Zone number/ {print $1}'""",
        ):
            self.assertNotIn("Zone", anon.command(cmd), cmd)
        self.assertEqual(anon.command("grep -c FAIL qa-out/plan.json"), "grep -c FAIL qa-out/plan.json")

    def test_a_jira_project_key_that_is_also_a_tech_prefix_is_still_masked(self):
        """#99(4): Overbroad prefixes (`API-123`, `ES-5`, `SSO-9`) are masked even when not configured; true standards
        (`HTTP-500`, `UTF-8`) stay unless named as the project's key."""
        text = "API-123 failed after ES-5 and SSO-9 (HTTP-500, UTF-8)"
        self.config(jiraKeyPrefix="PROJ", jiraProject="PROJ")
        out = digest.Anonymizer(self.proj, core.config()).text(text)
        self.assertEqual(out, "TICKET-1 failed after TICKET-2 and TICKET-3 (HTTP-500, UTF-8)")
        self.config(jiraKeyPrefix="HTTP")
        self.assertIn("TICKET-4", digest.Anonymizer(self.proj, core.config()).text(text))
        # #79: Jira keys with underscores are masked whole (no leaking MY_ prefix)
        anon_u = digest.Anonymizer(self.proj, {"jiraKeyPrefix": "MY_PROJ"})
        self.assertEqual(anon_u.text("see MY_PROJ-12 and MY_PROJ-12_notes"), "see TICKET-1 and TICKET-1_notes")
        self.assertNotIn("MY_", anon_u.command("qa-mem rundir proj --keys MY_PROJ-12"))

    def test_99_100_139_digest_leaks_malformed_events_and_db_fail_wording(self):
        # #99(1): page title containing ' - ' masked completely up to '- Console:'
        anon = digest.Anonymizer(self.proj, {"jiraProject": "PROJ"})
        t1 = anon.excerpt("Page Title: Zones - Acmecorp Portal - Console: 1 errors")
        self.assertNotIn("Acmecorp", t1)
        self.assertIn("Console: 1 errors", t1)
        # #99(2): host:port, localhost:port, label:/route, bare-route query, git@host:org/repo.git
        for raw, leak in (
            ("could not reach intra.acmecorp.com:8443/zones/north-depot", "north-depot"),
            ("localhost:3000/zones/north-depot", "north-depot"),
            ("route:/zones/north-depot", "north-depot"),
            ("GET /api/zones?owner=jdoe&name=NorthDepot returned 500", "NorthDepot"),
            ("git@github.com:acmecorp/zones-portal.git", "acmecorp"),
        ):
            out = anon.text(raw)
            self.assertNotIn(leak, out, raw)
        # #99(3): slash-separated dates/numbers in commands
        for raw, leak in (
            ("playwright-cli -s=qa fill e7 12/31/1985", "1985"),
            ("playwright-cli -s=qa fill e7 '555/1234'", "555/1234"),
        ):
            self.assertNotIn(leak, anon.command(raw), raw)
        # #100(1): hand-edited events with non-string/non-list fields don't traceback
        bad_events = [
            {"type": "user_note", "ts": "2026-12-08T10:00:00Z", "kind": ["bug"], "severity": {"a": 1}, "text": "hi"},
            {
                "type": "agent_usage",
                "ts": "2026-12-08T10:00:00Z",
                "role": ["qa-explorer"],
                "agent": {"x": 1},
                "models": 42,
            },
        ]
        md = digest.render_digest(bad_events, anon)
        self.assertIn("# qa-sdet Plugin Digest", md)
        # #139: single usage error whose echoed route contains 'database' is NOT a confirmed DB failure
        from qa_sdet import diagnostics

        res = diagnostics.analyze(
            [
                {
                    "ts": "2026-12-01T10:00:01Z",
                    "v": "0.92.0",
                    "type": "cli_error",
                    "cmd": "dispatch",
                    "exit_code": 2,
                    "reason": "dispatch: '/admin/database/7' names no record; open one from its list page with --open-record",
                }
            ]
        )
        self.assertEqual([f.code for f in res.findings], [])
        res_real = diagnostics.analyze(
            [
                {
                    "ts": "2026-12-01T10:00:01Z",
                    "v": "0.92.0",
                    "type": "cli_error",
                    "cmd": "card",
                    "exit_code": 1,
                    "reason": "sqlite3.OperationalError: database is locked",
                }
            ]
        )
        self.assertEqual([f.code for f in res_real.findings], ["recurring_cli_errors"])

    def test_a_command_keeps_only_what_is_known_safe(self):
        """Found in an audit: the mask of a command hid the shapes it knew (a `fill` value, a `--jql`), so every other
        typed text showed in the digest's failed and refused calls: a `type` value, a `hasText` filter, a bug's
        symptom, search words, a page's name, a quoted slug. Now a word stays only when it is known to be safe: the
        tool, the verb, a flag, a path or a locator as a shape, a ref, a number, a word of the plugin's own."""
        self.config(app="CorpApp", qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        anon = digest.Anonymizer(self.proj, core.config())
        typed = (
            "playwright-cli -s=qa type 'North Depot'",
            "playwright-cli -s=qa type Depot",
            "playwright-cli -s=qa fill \"getByLabel('First depot')\" 'North'",
            "playwright-cli -s=qa click \"getByRole('row').filter({ hasText: 'North Depot' }).getByRole('button')\"",
            "playwright-cli -s=qa click \"getByRole('row', { name: 'Depot' }).describe('North depot row')\"",
            "playwright-cli -s=qa find 'Depot'",
            "qa-mem bug-match '/zones' 'North Depot shows twice'",
            "qa-mem remember '/zones' rule 'North Depot closes at night'",
            "qa-mem search depot closes",
            "qa-mem card depot",
            "qa-mem locators-check qa-out/2026-11-28-a --slug 'depot-list'",
            'qa-mem locators-check qa-out/2026-11-28-a --slug="depot-list"',
            "sed -e 's/a/b/' -e 's/North Depot/x/' qa-out/2026-11-28-a/.data/plan.json",
            "awk -v want='North Depot' '$0 ~ want' qa-out/2026-11-28-a/REPORT.md",
            "grep -c Depot qa-out/2026-11-28-a/REPORT.md",
            "egrep 'North|Depot' qa-out/2026-11-28-a/REPORT.md | tr 'Depot' 'x'",
            "python3 -c 'print(\"North Depot\")'",
            "depotctl deploy north",
            "DEPOT_HOME=/srv/depot depotctl status",
            "python3 - <<'EOF'\nimport depot\nprint(depot.north)\nEOF",
            "playwright-cli -s=qa fill e12 'North Dep",  # the log's 300-character cap left the quote open
            "playwright-cli -s=qa click .depot-row",
            "cat North/Depot /tmp/depot/north.csv",  # a short relative path, a temp file named after a record
            "grep -eDepot qa-out/plan.json",
            "depotctl --depot-mode on",
            "qa-mem remember / note \"depot('north')\"",  # shaped like a call, and no locator
        )
        for cmd in typed:
            got = anon.command(cmd)
            for word in ("north", "depot", "closes", "night"):
                self.assertNotIn(word, got.lower(), f"{cmd!r} -> {got!r}")
        kept = {
            "playwright-cli -s=qa click e12 && playwright-cli -s=qa press Control+a; playwright-cli -s=qa press Tab": None,
            "playwright-cli -s=qa --raw eval 'document.title' | head -5": "playwright-cli -s=qa --raw eval '<redacted>' | head -5",
            "playwright-cli -s=qa console error --all > qa-out/2026-11-28-a/.data/console-a.log 2>&1": (
                "playwright-cli -s=qa console error --all > qa-out/2026-11-28-w1/.data/console-w1.log 2>&1"
            ),
            "qa-mem bug-status ab12cd34 FILED PROJ-12": "qa-mem bug-status ab12cd34 FILED TICKET-1",
            "qa-mem forget question 12; qa-mem questions resolved": None,
            "acli jira workitem view PROJ-12 --fields summary,status --json": (
                "acli jira workitem view TICKET-1 --fields summary,status --json"
            ),
            "grep -c FAIL qa-out/plan.json": None,
            "qa-mem card '/zones/12' --focus 'depot'": "qa-mem card '/w1/:id' --focus '<redacted>'",
        }
        for cmd, want in kept.items():  # a new export each: its first word is `w1`
            self.assertEqual(digest.Anonymizer(self.proj, core.config()).command(cmd), cmd if want is None else want)
        # found live: the bare ticket numbers given to `prep` stayed readable, and so would a typed phone number
        numbers = anon.command(
            "qa-mem prep '/home/u/proj' 12345 6789 > /home/u/proj/qa-out/x.txt; playwright-cli -s=qa fill e12 "
            "4155550123; qa-mem rundir /home/u/proj --keys 12345,6789 --top='9999'"
        )
        for number in ("12345", "6789", "4155550123", "9999"):
            self.assertNotIn(number, numbers)
        self.assertIn("' <n> <n> > ", numbers)
        self.assertIn("fill e12 <n>; ", numbers)
        small = "playwright-cli -s=qa resize 800 600; sleep 2; qa-mem gaps --top 5; qa-mem forget question 12"
        self.assertEqual(anon.command(small), small)  # the plugin's own counts and ids stay
        click = anon.command("playwright-cli -s=qa click \"getByRole('button', { name: 'Depot' }).nth(1)\"")
        self.assertEqual(click, "playwright-cli -s=qa click \"getByRole('button', <redacted>).nth(1)\"")
        # the whole way: a failed call the hook logged, as the exported digest shows it
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        for i, cmd in enumerate(typed[:10]):
            self._mod().append_event(
                home,
                "tool_fail",
                {"agent": "qa-explorer", "cmd": cmd, "error": "Timeout"},
                ts=f"2026-11-25T10:0{i}:00Z",
            )
        code, out, _ = cli("plugin-log", "export", "--project", str(self.proj), "--all", "--preview")
        self.assertEqual(code, 0)
        calls = out.split("### Failed Tool Calls")[1].split("\n## ")[0].lower()
        for word in ("north", "depot", "closes"):
            self.assertNotIn(word, calls)

    def test_dispatchs_refusals_export_with_no_slug_and_the_plugins_words_whole(self):
        """Found in a user's digest: dispatch's refusal named the live run's page by its slug, and its teardown command
        quotes the slug again. A slug that is a common word (`marker`) leaves the plugin's own words whole."""
        run = f"{self.proj}/qa-out/runs/2026-12-04-zones"
        for slug in ("zones-schedule", "marker"):
            reasons = (
                f"dispatch: another run is live: {run} (page {slug}). One explorer at a time: let it finish (its "
                f"teardown stops its marker), or stop it with `qa-mem marker stop '{self.proj}'`",
                f"dispatch: the run in {run} (page {slug}) is closed but was never torn down: run `qa-mem teardown "
                f"'{self.proj}' '{run}' '{slug}'` (it writes its report and stops its marker), then dispatch again",
            )
            events = [{"type": "cli_error", "cmd": "dispatch", "exit_code": 2, "reason": r} for r in reasons]
            md = digest.render_digest(events, digest.Anonymizer(self.proj, core.config()))
            with self.subTest(slug=slug):
                self.assertNotIn("zones", md)
                self.assertNotIn("(page marker)", md)
                self.assertNotIn("'marker'", md)
                self.assertIn("stops its marker", md)

    def test_a_stuck_call_and_a_failed_qa_mem_command_show_no_typed_value_or_locator(self):
        """Found in an audit: the masks of a failed call's command and of what it quotes left two sibling fields alone.
        A `stuck` nudge holds the repeated call's verb and first argument (posttooluse.classify), and a CLI error what
        the command printed first, such as the selector `qa-mem evidence` found nothing for."""
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        stuck = ("type Depot", "find 'North", "click .depot-row", "click \"getByText('North")
        events = [{"type": "nudge", "agent": "qa-explorer", "kind": "stuck", "detail": d} for d in stuck]
        events += [{"type": "nudge", "agent": "qa-explorer", "kind": "spin", "detail": "8 calls without progress"}]
        events += [{"type": "nudge", "agent": "qa-explorer", "kind": "stuck", "trigger": "x", "detail": "click e5"}]
        events += [
            {"type": "cli_error", "cmd": "evidence", "exit_code": 1, "reason": reason}
            for reason in ("evidence: no element matches '.depot-row td.north' (in a frame? use --ref from `find`)",)
        ]
        events += [{"type": "cli_error", "cmd": "page-start", "exit_code": 1, "reason": "session expired"}]
        for event in events:
            md = digest.render_digest([event], digest.Anonymizer(self.proj, core.config()))
            self.assertNotRegex(md.lower(), r"north|depot", md)
        md = digest.render_digest(events, digest.Anonymizer(self.proj, core.config()))
        for keep in (
            "— click e5",
            "— 8 calls without progress",
            "— session expired",
            "— type w",
            "no element matches '",
        ):
            self.assertIn(keep, md)

    def test_a_lint_nudge_keeps_its_own_words_and_hides_what_it_quotes_from_the_file(self):
        """Found in a laptop digest: the plan lint quotes an entry's `component` (the app's component and store names)
        and the export kept every word of it. A lint nudge keeps only the plugin's own words, numbers and plan ids."""
        from qa_sdet import impact_map

        pl = self._mod()
        home = core.ensure_qa_out(self.proj)
        plan = {"impact_map": [{"id": "IMP-1", "route": "/depots", "component": "DepotGrid and NorthStore.getTitles (sections 4-1)",
                                "covering_cases": [], "exclusion_reason": "x"}]}  # fmt: skip
        note = "qa-sdet: plan.json: " + " ".join(i.text + "." for i in impact_map.read(plan).lint)
        for _ in range(2):  # twice: the Diagnostic Findings quote it too
            pl.append_event(home, "nudge", {"agent": "main", "kind": "file_lint", "file_kind": "plan", "detail": note})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertNotRegex(md.lower(), r"depot|north|gettitles", md)
        for kept in ("IMP-1", "names several components", "give each one that shows the change its own entry", "4-1"):
            self.assertIn(kept, md)
        # plan_lint.py and approvals.py messages also keep their own wording (not aliased to w1/w2)
        lint_note = (
            "qa-sdet: plan.json: TC-1 has a conditional step (if DepotBox shows): the explorer can't choose a branch; "
            "APR-1 has placeholder `target` (TBD): name the concrete record, device, tenant or page."
        )
        pl.append_event(home, "nudge", {"agent": "main", "kind": "file_lint", "file_kind": "plan", "detail": lint_note})
        md2 = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertNotIn("DepotBox", md2)
        for kept in ("conditional step", "explorer", "placeholder", "concrete record"):
            self.assertIn(kept, md2)

    def test_the_name_of_an_agent_of_the_users_own_is_aliased_the_plugins_stay(self):
        """denied.py and the hooks log the agent type of any agent in a project that uses qa-sdet: a name the user gave
        their own agent (`acmefin-payroll-reviewer`) is theirs, not the plugin's."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        for who in ("qa-explorer", "qa-mapper", "main", "acmefin-payroll-reviewer"):
            pl.append_event(home, "denial", {"layer": "claude-code", "agent": who, "reason": "r", "call": "ls"})
            pl.append_event(home, "tool_fail", {"agent": who, "cmd": "ls", "error": "e"})
            pl.append_event(home, "nudge", {"agent": who, "kind": "spin", "detail": "d"})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertNotIn("acmefin", md)
        for kept in ("[claude-code/qa-explorer]", "[claude-code/main]", "[qa-mapper] `spin`", "[main] `ls`"):
            self.assertIn(kept, md)

    def test_a_file_extension_named_alone_stays(self):
        """Found in an audit: the mask of a class selector named alone (`.depot-row`) also took a note's file type, so
        `the .json and .md files` read `the .w1 and .w2 files`."""
        anon = digest.Anonymizer(self.proj, {})
        kept = "the .json, .jsonl and .md files, (.tsx), .png"
        self.assertEqual(anon.text(kept), kept)
        self.assertNotIn("depot", anon.text("the .depot-row and #depot-save"))

    def test_a_failed_browser_call_shows_no_element_text_or_page_title(self):
        """Found in an audit: Playwright's error names the element it hit by its markup, the element's text with it
        (`<span>North Depot</span> intercepts pointer events`), and playwright-cli's output the page's title; neither
        is quoted, so the mask of what a failed call quotes let both through."""
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        errors = (
            "Exit code 1 ### Error TimeoutError: locator.click: Timeout 5000ms exceeded. Call log: - retrying click "
            'action - <span class="x">North Depot closes</span> intercepts pointer events',
            "Exit code 1 ### Error Ref e12 not found ### Page - Page URL: https://qa.corp.example/zones - Page Title: "
            "North Depot Zones",
            "Exit code 1 ### Error strict mode violation: resolved to 2 elements: 1) <button>North Depot</button> aka "
            "getByRole('button', { name: 'North' })",
        )
        for err in errors:
            event = {"type": "tool_fail", "agent": "qa-explorer", "cmd": "playwright-cli -s=qa click e12", "error": err}
            md = digest.render_digest([event], digest.Anonymizer(self.proj, core.config()))
            self.assertNotRegex(md.lower(), r"north|depot", md)
            self.assertIn("### Error", md)
        md = digest.render_digest(
            [{"type": "tool_fail", "agent": "qa-explorer", "cmd": "x", "error": "Error: Element is not an <input>"}],
            digest.Anonymizer(self.proj, core.config()),
        )
        self.assertIn("is not an <input>", md)

    def test_free_text_masks_a_run_folder_and_a_css_selector_named_alone(self):
        """Found in an audit: the masks of a slug and an attribute selector named outside a path left a run folder's
        name (`2026-11-30-depot-zones`) and a selector by id or class (`#depot-save`, `.depot-row`) alone."""
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        anon = digest.Anonymizer(self.proj, core.config())
        out = anon.text("qa-mem report 2026-11-30-depot-zones failed; the card's #depot-save and .depot-row were stale")
        self.assertNotIn("depot", out.lower(), out)
        for keep in ("2026-11-30-w", "#w", ".w"):
            self.assertIn(keep, out, out)
        under = anon.text("a bounce under qa-out/2026-11-30-depot-zones")  # one slash: a path text() leaves whole
        self.assertNotIn("depot", under, under)
        self.assertRegex(under, r"qa-out/2026-11-30-w\d+$")
        for same in ("see #12 and C# in plan.json, run.json, ### Error, 2026-11-30, a .5s wait", "hooks/guard.py"):
            self.assertEqual(anon.text(same), same)

    def test_a_ticket_folder_keeps_its_ticket_alias_and_loses_its_title_words(self):
        """A ticket's folder is <KEY>-<slug>: the slug is the Jira title's words. They left a digest whole in free text
        and a short path, and a full path turned the folder into one word, losing which ticket it was."""
        anon = digest.Anonymizer(self.proj, core.config())
        name = "PROJ-456-fix-intermittent-api-timeout"
        cases = {
            f"{self.proj}/qa-out/{name}/REPORT.md": "<project>/qa-out/TICKET-1-w1/REPORT.md",
            f"wrote qa-out/{name} and {name}/bugs/BUG-1.md": "wrote qa-out/TICKET-1-w1 and TICKET-1-w1/bugs/BUG-1.md",
            f"qa-mem rundir: renamed PROJ-456 -> {name}": "qa-mem rundir: renamed TICKET-1 -> TICKET-1-w1",
        }
        for raw, want in cases.items():
            self.assertEqual(anon.text(raw), want, raw)
        self.assertEqual(anon.name(name), "TICKET-1-w1")
        self.assertEqual(anon.name("TICKET-1-w1"), "TICKET-1-w1")  # already masked: as it is
        cmd = anon.command(f"qa-mem rundir '{self.proj}' --keys PROJ-456 --title 'Fix intermittent API timeout'")
        outs = [*(anon.text(r) for r in cases), anon.name(name), cmd]
        for word in ("fix", "intermittent", "api", "timeout"):
            for out in outs:
                self.assertNotIn(word, out.lower(), out)
        for same in ("TICKET-1-TICKET-2", "TICKET-1-w1", "2026-11-24-TICKET-1"):
            self.assertEqual(anon.text(same), same)

    def test_a_program_or_mcp_server_the_guard_names_is_aliased(self):
        """Found in an audit: the blocking word of a call (a program's name) and the MCP tool in a denial's reason kept
        the names the same call's command, masked, turned into aliases."""
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        events = [
            {
                "type": "denial",
                "agent": "qa-explorer",
                "reason": "the qa-explorer works through Bash (playwright-cli, qa-mem); mcp__depotcorp_wiki__search is "
                "not one of its tools",
                "call": 'mcp__depotcorp_wiki__search {"q": "x"}',
            },
            {"type": "nudge", "agent": "qa-explorer", "kind": "slow_call", "detail": "depotctl"},
            {
                "type": "run_summary",
                "run": "r",
                "status": "COMPLETED",
                "calls": 3,
                "unapproved": 3,
                "blockers": {"depotctl": 1, "jq": 1, "a brace expansion": 1},
            },
        ]
        md = digest.render_digest(events, digest.Anonymizer(self.proj, core.config()))
        self.assertNotIn("depot", md.lower(), md)
        for keep in ("`jq` 1", "`a brace expansion` 1", "mcp__w", "__search is not one of its tools"):
            self.assertIn(keep, md)

    def test_the_host_a_denial_refused_is_aliased_as_in_its_call(self):
        """Found in an audit: the guard's reason quotes the host it refused (`curl to non-allowlisted host: payroll-db
        (allowed: …)`); a bare host with no common suffix stayed whole there while the same call's command aliased it."""
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        tail = " (allowed: ['qa.corp.example']); the explorer fetches only from the QA app"
        events = [
            {"type": "denial", "agent": "qa-explorer", "reason": f"curl to non-allowlisted host: {u}{tail}", "call": c}
            for u, c in (
                ("payroll-db", "curl payroll-db"),
                ("billing-svc:8080/v1/accounts", "curl -s billing-svc:8080/v1/accounts"),
            )
        ] + [
            {
                "type": "denial",
                "agent": "qa-explorer",
                "reason": "playwright-cli goto to non-allowlisted host: payroll-wiki (allowed: ['qa.corp.example'])",
                "call": "playwright-cli -s=qa goto payroll-wiki",
            }
        ]
        md = digest.render_digest(events, digest.Anonymizer(self.proj, core.config()))
        for gone in ("payroll", "billing"):
            self.assertNotIn(gone, md, md)
        self.assertIn("curl to non-allowlisted host: w1 (allowed: ['<host-1>'])", md)
        self.assertIn("playwright-cli goto to non-allowlisted host: w", md)

    def test_export_dedup_run_health_cursor_and_non_clobbering_files(self):
        pl = self._mod()
        self.config(
            app="CorpApp", qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"], jiraProject="CORP"
        )
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        t1, t2, t3 = "2026-11-25T10:00:00Z", "2026-11-25T10:05:00Z", "2026-11-25T10:10:00Z"
        pl.append_event(
            home,
            "user_note",
            {
                "kind": "bug",
                "severity": "high",
                "run": "2026-11-25-CORP-9",
                "route": "/zones/7",
                "text": "CORP-9 report missed https://qa.corp.example/zones/7",
            },
            ts=t1,
        )
        pl.append_event(
            home,
            "denial",
            {
                "layer": "guard",
                "agent": "qa-explorer",
                "reason": "host not allowed",
                "call": "playwright-cli -s=qa goto https://evil.corp.example/x",
            },
            ts=t1,
        )
        pl.append_event(
            home,
            "denial",
            {
                "layer": "guard",
                "agent": "qa-explorer",
                "reason": "host not allowed",
                "call": "playwright-cli -s=qa goto https://evil.corp.example/y",
            },
            ts=t1,
        )
        pl.append_event(
            home, "nudge", {"agent": "qa-explorer", "kind": "stuck", "detail": "click e5", "count": 3}, ts=t2
        )
        pl.append_event(
            home,
            "stop_bounce",
            {
                "agent": "qa-explorer",
                "kind": "verify_run",
                "items": ["TC-2 need `actual`", "missing requests-form.log"],
            },
            ts=t2,
        )
        pl.append_event(home, "cli_error", {"cmd": "page-start", "exit_code": 1, "reason": "session expired"}, ts=t2)
        pl.append_event(
            home, "hook_error", {"hook": "posttooluse", "error_type": "KeyError", "detail": "'slug'"}, ts=t2
        )
        pl.append_event(
            home,
            "tool_fail",
            {"agent": "qa-explorer", "cmd": "playwright-cli -s=qa click e5", "error": "Timeout 30000ms exceeded"},
            ts=t2,
        )
        pl.append_event(
            home,
            "run_summary",
            {
                "run": "2026-11-25-CORP-9",
                "slug": "zones",
                "mode": "ticket",
                "route": "/zones/7",
                "status": "INCOMPLETE",
                "stop_reason": "diminishing_returns",
                "turns": 38,
                "duration_s": 140,
                "build_known": False,
                "bugs_found": 1,
                "audit_issues": 2,
                "missing_run_file": False,
                "cases": {"pass": 2, "fail": 1, "blocked": 0, "not_run": 1, "question": 0},
            },
            ts=t2,
        )

        # Preview does not write a file or advance the cursor
        prev = digest.export_digest(self.proj, preview=True, day="2026-11-25")
        self.assertIsNone(prev["path"])
        self.assertEqual(prev["events"], 9)
        self.assertFalse((home / pl.CURSOR_NAME).exists())
        md = prev["markdown"]
        self.assertIn("×2", md)
        self.assertIn("## User Notes (1)", md)
        self.assertIn("TICKET-1", md)
        self.assertNotIn("CORP-9", md)
        self.assertNotIn("qa.corp.example", md)
        self.assertIn("diminishing_returns", md)
        self.assertIn("unknown", md)

        # Real export writes dated file and advances cursor
        first = digest.export_digest(self.proj, day="2026-11-25")
        self.assertEqual(first["path"], home / "plugin-digest-2026-11-25.md")
        self.assertTrue(first["path"].is_file())
        self.assertTrue((home / pl.CURSOR_NAME).is_file())

        # Immediate re-export finds 0 new events and writes no file
        empty = digest.export_digest(self.proj, day="2026-11-25")
        self.assertEqual(empty["events"], 0)
        self.assertIsNone(empty["path"])

        # Same-second event appended AFTER cursor must still be picked up; dated file becomes -2.md
        pl.append_event(home, "user_note", {"kind": "idea", "text": "add export shortcut"}, ts=t2)
        pl.append_event(home, "nudge", {"agent": "qa-explorer", "kind": "spin", "detail": "8 calls"}, ts=t3)
        second = digest.export_digest(self.proj, day="2026-11-25")
        self.assertEqual(second["events"], 2)
        self.assertEqual(second["path"], home / "plugin-digest-2026-11-25-2.md")
        self.assertTrue(first["path"].is_file())  # not clobbered
        self.assertIn("add export shortcut", second["markdown"])

        # --all includes everything again; --since filters by timestamp
        all_res = digest.export_digest(self.proj, all_events=True, preview=True)
        self.assertEqual(all_res["events"], 11)
        since_res = digest.export_digest(self.proj, since=t3, preview=True)
        self.assertEqual(since_res["events"], 1)

    def test_an_export_since_a_time_leaves_the_cursor_alone_so_older_events_are_still_to_report(self):
        """A window is a look at part of the log, not a report of all of it: `export --since X` writes its digest but
        moves no cursor (as --preview), so the events before X still come out of the next plain export."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)
        t1, t2, t3 = "2026-11-25T10:00:00Z", "2026-11-25T10:05:00Z", "2026-11-25T10:10:00Z"
        for n, ts in enumerate((t1, t2, t3)):
            pl.append_event(home, "user_note", {"kind": "idea", "text": f"note number {n}"}, ts=ts)
        window = digest.export_digest(self.proj, since=t3, day="2026-11-25")
        self.assertEqual(window["events"], 1)
        self.assertTrue(window["path"].is_file())  # the digest is written, unlike --preview
        self.assertFalse((home / pl.CURSOR_NAME).exists())
        plain = digest.export_digest(self.proj, day="2026-11-25")
        self.assertEqual(plain["events"], 3)  # the two older events were never reported
        self.assertTrue((home / pl.CURSOR_NAME).is_file())  # a plain export moves it, as before

    def test_build_detection_counts_only_runs_that_read_a_build(self):  # a code map reads source, never a build
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        for i in range(3):
            pl.append_event(home, "run_summary", {"run": "init", "slug": f"code-map-{i}", "mode": "map"})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("**Build detection:** n/a (code-map runs only)", md)
        for slug in ("a", "b"):
            pl.append_event(home, "run_summary", {"run": "r", "slug": slug, "mode": "explore", "build_known": False})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("**Build detection:** 0/2 known (2 `unknown`)", md)

    def test_run_stats_exclude_missing_runs_from_build_detection_and_maps_from_audit_bugs(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)
        # Missing run files never read a build; code-map dropped_rows are not audit-bugs issues
        pl.append_event(
            home,
            "run_summary",
            {"run": "r", "slug": "ghost", "status": "MISSING", "missing_run_file": True, "build_known": False},
        )
        pl.append_event(
            home,
            "run_summary",
            {"run": "init", "slug": "code-map-frontend", "mode": "map", "status": "COMPLETED", "audit_issues": 3},
        )
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("**Build detection:** n/a (no run files with build data)", md)
        self.assertIn("runs with `audit-bugs` issues 0, missing run files 1", md)
        pl.append_event(
            home,
            "run_summary",
            {"run": "r", "slug": "ok", "mode": "ticket", "status": "COMPLETED", "build_known": True, "audit_issues": 0},
        )
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("**Build detection:** 1/1 known (0 `unknown`)", md)
        self.assertIn("runs with `audit-bugs` issues 0, missing run files 1", md)

    def test_the_digest_shows_where_run_time_went_and_the_notices(self):
        pl = self._mod()
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self.assertIn("notice", pl.EVENT_TYPES)
        totals = lambda **kw: {
            "calls": 40,
            "approved": 30,
            "unapproved": 8,
            "denied": 2,
            "approved_s": 21.0,
            "unapproved_s": 44.5,
            "model_s": 300.25,
            "after_cases_s": 0,
            "denials": {"playwright-cli goto to non-allowlisted": 2},
            "blockers": {"jq": 5, "a loop": 3},
            **kw,
        }
        for slug, kw in (("a", {}), ("b", {"after_cases_s": 90.0, "blockers": {"jq": 1}})):
            pl.append_event(home, "run_summary", {"run": "r", "slug": slug, "status": "COMPLETED", **totals(**kw)})
        pl.append_event(home, "run_summary", {"run": "init", "slug": "code-map-1", "mode": "map"})  # no trace
        for detail in ("selector not found", "selector not found at https://qa.corp.example/x"):
            pl.append_event(home, "notice", {"kind": "build_unreadable", "detail": detail})
        pl.append_event(home, "notice", {"kind": "bug_dropped", "hash": "abc123def456", "route": "/form/7"})
        rec = json.loads((home / pl.LOG_NAME).read_text().splitlines()[0])
        self.assertEqual((rec["blockers"], rec["model_s"]), ({"jq": 5, "a loop": 3}, 300.25))  # through the scrubber
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("### Notices (3)", md)
        self.assertIn("`build_unreadable` (×2)", md)
        self.assertIn("`bug_dropped` (×1)", md)
        self.assertRegex(md, r"/w\d+/:id")  # the route's shape, not its word
        self.assertNotIn("/form", md)
        self.assertNotIn("qa.corp.example", md)
        self.assertIn(
            "- **Calls:** 80 in 2 runs: 60 approved (42s), 16 unapproved (89s), 4 denied; model 600s\n",
            md,
        )
        self.assertIn("- **Unapproved by:** `jq` 6, `a loop` 3", md)
        self.assertIn("- **Denied by:** `playwright-cli goto to non-allowlisted` 4", md)

    def test_the_digest_counts_holds_beside_denials_and_each_runs_holds(self):
        """A hold (the guard asked the user, #37): a section of its own by agent and held kind, the call anonymized as
        a denial's; the runs' holds in Run Health."""
        pl = self._mod()
        self.assertIn("hold", pl.EVENT_TYPES)
        self.config(qaBaseUrl="https://qa.corp.example", allowedHosts=["qa.corp.example"])
        home = core.ensure_qa_out(self.proj)
        submit = "qa-mem bug-submit 'CORP' 'qa-out/bug-drafts/zebra-depot.json' --confirm-hash abc123"
        for held, cmd in (("Jira bug creation", submit), ("Jira bug creation", submit), ("profile reset", "qa-mem session-reset")):  # fmt: skip
            pl.append_event(home, "hold", {"agent": "main", "tool": "Bash", "held": held, "call": cmd})
        pl.append_event(home, "denial", {"layer": "guard", "agent": "main", "reason": "no", "call": "ls"})
        base = {"run": "r", "status": "COMPLETED", "calls": 4, "approved": 4}
        pl.append_event(home, "run_summary", {**base, "slug": "a", "holds": 2})
        pl.append_event(home, "run_summary", {**base, "slug": "b", "holds": 1})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("### Guard & Auto-Mode Denials (1)", md)
        self.assertIn("### Guard Holds: the user was asked (3)", md)
        self.assertIn("[main] Jira bug creation (×2)", md)
        self.assertIn("[main] profile reset (×1)", md)
        self.assertIn("`qa-mem session-reset`", md)
        self.assertNotIn("zebra", md)
        self.assertIn("- **Holds:** 3 in 2 runs\n", md)
        pl.clear_log(self.proj)
        home = core.ensure_qa_out(self.proj)
        pl.append_event(home, "run_summary", {**base, "slug": "c"})  # a summary from before holds, or with none
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertNotIn("Holds", md)

    def test_the_digest_says_what_browser_output_filled_the_prompt_in_numbers_only(self):
        """Snapshots by how they were taken, the bytes browser calls printed and the images read
        (workspace.browser_totals): one line of fixed labels and numbers, none for runs from before them."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)
        base = {"run": "2026-12-01-ZEBRA-1", "status": "COMPLETED", "calls": 10, "approved": 10}
        pl.append_event(home, "run_summary", {**base, "slug": "old"})  # a summary from before the totals
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("- **Calls:** 10 in 1 runs", md)
        self.assertNotIn("**Browser output:**", md)
        browser = {"pw_bytes": 50000, "pw_max_bytes": 40000, "image_reads": 9}
        snaps = {"inline": 4, "scoped": 2, "boxes": 1, "zebra-depot": 7}  # a key it doesn't know is never shown
        pl.append_event(home, "run_summary", {**base, "slug": "a", **browser, "snapshots": snaps})
        pl.append_event(home, "run_summary", {**base, "slug": "b", "snapshots": {"file": 3}, "image_reads": 1})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn(
            "- **Browser output:** snapshots 4 inline, 3 to a file, 2 scoped (1 with boxes); 50,000 bytes printed by "
            "browser calls, the largest 40,000; 10 image reads\n",
            md,
        )
        self.assertNotIn("zebra", md.lower())

    def test_the_digest_shows_each_agents_token_use_once(self):
        """A bounced explorer stops twice: its transcript totals grow, so its last line counts and the first doesn't."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self.assertIn("agent_usage", pl.EVENT_TYPES)
        use = lambda role, agent, peak, over, reqs, **kw: {
            "role": role,
            "agent": agent,
            "models": ["claude-haiku-5-5"],
            "requests": reqs,
            "peak_prompt": peak,
            "over_100k": over,
            "input": 10,
            "cache_read": 1000,
            "cache_write": 100,
            "output": 50,
            **kw,
        }
        pl.append_event(home, "agent_usage", use("qa-explorer", "a", 90000, 0, 20, slug="zebrapage"))
        pl.append_event(home, "agent_usage", use("qa-explorer", "a", 128000, 3, 30, slug="zebrapage"))  # its 2nd stop
        pl.append_event(home, "agent_usage", use("qa-explorer", "b", 40000, 0, 10, slug="yakpage"))
        pl.append_event(home, "agent_usage", use("qa-mapper", "m", 60000, 0, 8, out="code-map-tests.json"))
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("## Model Usage (3 agents)", md)
        self.assertIn(
            "- **qa-explorer:** 2 agents (claude-haiku-5-5), 40 requests; peak prompt 40,000 to 128,000; "
            "3 requests over 100K; tokens: input 20, cache read 2,000, cache write 200, output 100",
            md,
        )
        self.assertIn("- **qa-mapper:** 1 agent (claude-haiku-5-5), 8 requests; peak prompt 60,000", md)
        self.assertNotIn("zebrapage", md)
        self.assertNotIn("code-map-tests", md)

    def test_the_digest_shows_the_ticket_bundles_sizes_by_its_blocks_names_only(self):
        """prep's bundle_size events (ADR 0008's keep-list): a block the table names shows with its numbers; any other
        key, or a value that is no number, never reaches the digest."""
        from qa_sdet import ticket_bundle

        pl = self._mod()
        home = core.ensure_qa_out(self.proj)
        self.assertIn(ticket_bundle.EVENT, pl.EVENT_TYPES)
        for tickets, total in ((30000, 41000), (1000, 9000), (2000, 12000)):
            blocks = {"tickets": tickets, "rules": 40, "zebrablock": 7, "context": "yak words"}
            parts = {"source": {"codemap_hits": tickets // 2, "zebrapart": 9}, "yakblock": {"terms": 5}}
            pl.append_event(home, ticket_bundle.EVENT, {"blocks": blocks, "total": total, "parts": parts})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("- `source.codemap_hits`: largest 15,000 bytes, median 1,000", md)
        for gone in ("zebrapart", "yakblock"):
            self.assertNotIn(gone, md)
        self.assertIn("## Ticket Bundle Sizes (3 prep calls)", md)
        self.assertIn("- **total:** largest 41,000 bytes, median 12,000", md)
        self.assertIn("- `tickets`: largest 30,000 bytes, median 2,000", md)
        self.assertIn("- `rules`: largest 40 bytes, median 40", md)
        self.assertLess(md.index("`tickets`"), md.index("`rules`"))  # the largest block first
        for gone in ("zebrablock", "yak", "`context`"):
            self.assertNotIn(gone, md)

    def test_show_gives_every_event_a_detail_and_filters_by_run(self):
        """Found in an audit: `show` printed no detail for agent_usage, cases_held and bug_dropped, and an agent's id
        where its role belongs."""
        from unittest import mock

        from qa_sdet import plugin_log as pl

        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        usage = {"role": "qa-explorer", "agent": "a1b2c3d4e5f6", "requests": 12, "peak_prompt": 104000}
        events = [
            ("agent_usage", {**usage, "over_100k": 2, "models": ["claude-haiku-4-5"], "run": "r1"}),
            ("notice", {"kind": "cases_held", "run": "r1", "slug": "zones", "given": 2, "held": 3}),
            ("notice", {"kind": "bug_dropped", "hash": "abc123def456", "route": "/zones"}),
            ("tool_fail", {"agent": "qa-mapper", "tool": "Write", "file": "qa-out/init/code-map-frontend.json"}),
            ("notice", {"kind": "warm_start_fallback", "step": "tab-new", "run": "r2"}),
            ("bundle_size", {"blocks": {"rules": 40, "tickets": 30000}, "total": 41000}),
        ]
        for event_type, fields in events:
            pl.append_event(home, event_type, fields)
        with mock.patch.dict(os.environ, {"QA_SDET_HOST": "pi"}):
            pl.append_event(home, "hook_error", {"hook": "pi-pretooluse", "detail": "timed out", "run": "r1"})
        out = pl.show_log(self.proj).splitlines()
        self.assertEqual(len(out), 7)
        for line, want in zip(
            out,
            (
                "qa-explorer  [r1] 12 reqs peak=104,000 over100k=2 (claude-haiku-4-5)",
                "[r1] given=2 held=3 (zones)",
                "abc123def456 /zones",
                "Write qa-out/init/code-map-frontend.json",
                "[r2] step=tab-new",
                "total=41,000 bytes, largest tickets=30,000",
                "[r1] (pi) timed out",
            ),
            strict=True,
        ):
            with self.subTest(line=line):
                self.assertIn(want, line)
        self.assertEqual(len(pl.show_log(self.proj, run="r1").splitlines()), 3)
        self.assertEqual(pl.show_log(self.proj, run="r9"), "no plugin-log events")

    def test_the_live_run_names_its_run_slug_and_run_id(self):
        from qa_sdet import plugin_log as pl

        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        marker = home / ".active"
        live = {"expires": time.time() + 600, "run_dir": str(home / "PROJ-1-zones"), "slug": "zones"}
        marker.write_text(json.dumps({**live, "run_id": "ticket-zones-20261201-1000"}))
        want = {"run": "PROJ-1-zones", "slug": "zones", "run_id": "ticket-zones-20261201-1000"}
        self.assertEqual(pl.active_run_context(self.proj), want)
        self.assertEqual(pl.active_run_context(home / "PROJ-1-zones"), want)  # from a run folder: its project's
        marker.write_text(json.dumps(live))  # a marker from before run_id
        self.assertEqual(pl.active_run_context(self.proj), {"run": "PROJ-1-zones", "slug": "zones"})
        for body in ({**live, "expires": time.time() - 1}, {"expires": time.time() + 600}, ["x"]):
            marker.write_text(json.dumps(body))
            self.assertEqual(pl.active_run_context(self.proj), {}, body)
        marker.unlink()
        marker.symlink_to(self.t / "elsewhere.json")
        (self.t / "elsewhere.json").write_text(json.dumps(live))
        self.assertEqual(pl.active_run_context(self.proj), {})

    def test_show_and_clear(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        pl.append_event(home, "user_note", {"kind": "nuisance", "text": "too verbose"}, ts="2026-11-25T10:00:00Z")
        pl.append_event(
            home, "nudge", {"agent": "qa-explorer", "kind": "spin", "detail": "8 calls"}, ts="2026-11-25T10:01:00Z"
        )
        written = digest.export_digest(self.proj, day="2026-11-25")["path"]
        out = pl.show_log(self.proj, limit=10, event_type="user_note")
        self.assertIn("too verbose", out)
        self.assertNotIn("spin", out)
        pl.clear_log(self.proj)
        self.assertFalse((home / pl.LOG_NAME).exists())
        self.assertFalse((home / pl.CURSOR_NAME).exists())
        self.assertTrue(written.is_file())  # exported digest preserved

    def test_export_clear_drops_only_the_reported_lines(self):
        from unittest import mock

        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        pl.append_event(home, "user_note", {"kind": "bug", "text": "first"}, ts="2026-11-25T10:00:00Z")
        pl.append_event(home, "user_note", {"kind": "bug", "text": "second"}, ts="2026-11-25T10:00:00Z")
        render = digest.render_digest

        def late_event(*a, **k):  # a hook logs while the export runs: that line was never reported
            pl.append_event(home, "user_note", {"kind": "idea", "text": "late"}, ts="2026-11-25T10:00:00Z")
            return render(*a, **k)

        with mock.patch.object(digest, "render_digest", side_effect=late_event):
            res = digest.export_digest(self.proj, clear=True, day="2026-11-25")
        self.assertTrue(res["path"].is_file())
        self.assertIn("first", res["path"].read_text())
        self.assertEqual(res["cleared"], 2)
        self.assertIn("cleared 2 reported event(s) from the log", res["summary"])
        left = [json.loads(x)["text"] for x in (home / pl.LOG_NAME).read_text().splitlines()]
        self.assertEqual(left, ["late"])
        self.assertFalse((home / pl.CURSOR_NAME).exists())
        self.assertEqual(oct((home / pl.LOG_NAME).stat().st_mode & 0o777), oct(0o600))
        nxt = digest.export_digest(self.proj, preview=True)  # the late line, same second as the reported ones
        self.assertEqual(nxt["events"], 1)

    def test_export_clear_leaves_what_an_earlier_export_reported_out_of_the_next_one(self):
        """`export` moves the cursor past what it reported and leaves those lines in the log; a later `export --clear`
        drops only its own, so the cursor still holds, or the next export would report the first batch a second time."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        pl.append_event(home, "user_note", {"kind": "bug", "text": "first"}, ts="2026-11-25T10:00:00Z")
        pl.append_event(home, "user_note", {"kind": "bug", "text": "second"}, ts="2026-11-25T10:01:00Z")
        digest.export_digest(self.proj, day="2026-11-25")  # plain: both reported, both stay in the log
        pl.append_event(home, "user_note", {"kind": "bug", "text": "third"}, ts="2026-11-25T10:02:00Z")
        res = digest.export_digest(self.proj, clear=True, day="2026-11-25")
        self.assertEqual((res["events"], res["cleared"]), (1, 1))
        pl.append_event(home, "user_note", {"kind": "bug", "text": "fourth"}, ts="2026-11-25T10:03:00Z")
        nxt = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("fourth", nxt)
        self.assertNotIn("first", nxt)
        self.assertNotIn("second", nxt)

    def test_export_clear_with_nothing_new_changes_nothing(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        self.assertIn("no new plugin-log events", digest.export_digest(self.proj, clear=True)["summary"])
        self.assertEqual(sorted(p.name for p in home.iterdir()), [])  # nothing written
        pl.append_event(home, "user_note", {"kind": "bug", "text": "once"})
        digest.export_digest(self.proj, day="2026-11-25")
        before = (home / pl.LOG_NAME).read_text()
        res = digest.export_digest(self.proj, clear=True, day="2026-11-26")
        self.assertEqual((res["events"], res["path"]), (0, None))
        self.assertEqual((home / pl.LOG_NAME).read_text(), before)
        self.assertTrue((home / pl.CURSOR_NAME).exists())

    def test_since_takes_a_timestamp_without_seconds_as_that_minute_exactly(self):
        """`--since 2026-11-25T10:00Z` is 10:00:00: a stored `2026-11-25T10:00:30Z` is after it (the Z of the bare form
        sorted above the `:` of the seconds, so the whole minute was left out)."""
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        for ts, text in (("09:59:59", "before"), ("10:00:00", "on the minute"), ("10:00:30", "inside it")):
            pl.append_event(home, "user_note", {"kind": "bug", "text": text}, ts=f"2026-11-25T{ts}Z")
        for since in ("2026-11-25T10:00Z", "2026-11-25T10:00", "2026-11-25T10:00:00Z"):
            md = digest.export_digest(self.proj, since=since, preview=True)["markdown"]
            self.assertIn("on the minute", md, since)
            self.assertIn("inside it", md, since)
            self.assertNotIn("before", md.split("## User Notes")[1], since)

    def seed_work_log(self):
        """A window of every kind of trouble, its fields full of the app's own words: hosts, routes, run folders, slugs,
        locators, typed values, record names, a Jira key."""
        pl = self._mod()
        self.config(app="Acmefleet", qaBaseUrl="https://qa.acmefleet.example", allowedHosts=["qa.acmefleet.example"])
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        run, rid = "2026-12-01-FLEET-42-depot-zones", "ticket-depot-zones-20261201-1000"
        at = {"run": run, "slug": "depot-zones", "run_id": rid}
        failed = {**at, "status": "INCOMPLETE", "route": "/depot/zones", "stop_reason": "blocked", "mode": "ticket"}
        for i in range(3):
            pl.append_event(home, "run_summary", {**failed, "build_known": False, "missing_run_file": i == 0})
        cmd = "playwright-cli -s=qa fill e{} 'North Depot Weekend'"
        for i in (5, 12, 19):
            pl.append_event(
                home, "tool_fail", {"agent": "qa-explorer", "cmd": cmd.format(i), "error": "Ref not found", **at}
            )
        pl.append_event(
            home,
            "hook_error",
            {
                "hook": "posttooluse",
                "error_type": "KeyError",
                "detail": "KeyError at https://qa.acmefleet.example/depot/zones",
                **at,
            },
        )
        pl.append_event(
            home,
            "notice",
            {
                "kind": "bounce_unresolved",
                "agent": "qa-explorer",
                "items": [f"TC-4 has no status in run-depot-zones.json under qa-out/{run}"],
                **at,
            },
        )
        pl.append_event(
            home,
            "notice",
            {"kind": "report_error", "error_type": "TypeError", "detail": "'North Depot' is not a list", **at},
        )
        pl.append_event(home, "notice", {"kind": "warm_start_fallback", "step": "tab-new", **at})
        pl.append_event(home, "notice", {"kind": "cases_held", "given": 2, "held": 3, **at})
        pl.append_event(
            home,
            "denial",
            {"layer": "claude-code", "agent": "main", "reason": "denied", "call": "qa-mem card /depot/zones"},
        )
        pl.append_event(home, "user_note", {"agent": "user", "kind": "bug", "text": "the FLEET-42 report lost a case"})
        for item in ("TC-4 has no status in run-depot-zones.json", "BUG-2 is not in bugs"):
            pl.append_event(
                home,
                "stop_bounce",
                {"agent": "qa-explorer", "kind": "verify_run", "items": [item, "record stop_reason"], **at},
            )
        for kind in ("draft", "draft", "spec"):
            pl.append_event(
                home, "nudge", {"agent": "qa-explorer", "kind": "file_lint", "file_kind": kind, "detail": "x", **at}
            )
        return home

    def test_the_digest_shows_the_diagnostic_findings_with_no_word_of_the_app(self):
        self.seed_work_log()
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        found = md.split("## Diagnostic Findings", 1)[1].split("\n## Recurring Friction", 1)[0]
        for tier in ("### Confirmed Problems", "### Suspected Issues", "### Improvement Opportunities"):
            self.assertIn(tier, found)
        for code in ("missing_run_files", "hook_errors", "bounce_unresolved", "ingest_or_report_failures",
                     "recurring_tool_failures", "recurring_denials", "build_detection_broken"):  # fmt: skip
            self.assertIn(f"`{code}`", found)
        self.assertIn("**What to do:**", found)
        self.assertIn("<ref>", found)  # the three refs: one failed call
        for word in ("acmefleet", "Acmefleet", "depot", "Depot", "zones", "FLEET-42", "North", "Weekend"):
            self.assertNotIn(word, md, word)
        self.assertLess(md.index("## Diagnostic Findings"), md.index("## Recurring Friction"))
        self.assertNotIn(  # a window with nothing to fix: no such section
            "## Diagnostic Findings",
            digest.render_digest([{"type": "nudge", "kind": "spin", "ts": "t"}], digest.Anonymizer(self.proj, {})),
        )

    def test_the_digest_groups_one_failure_once_and_by_what_recurs(self):
        """Refs of one failed call are one group; a failed qa-mem call logged as both tool_fail and cli_error counts
        once; each stop-check item counts on its own; a lint nudge names its file's kind; a held-cases notice says
        how many."""
        self.seed_work_log()
        pl = self._mod()
        pl.append_event(
            self.home,
            "tool_fail",
            {"agent": "qa-explorer", "cmd": "qa-mem case /r --slug a TC-1 PASS", "error": "exit 2"},
            ts="2026-12-01T11:00:00Z",
        )
        pl.append_event(
            self.home, "cli_error", {"cmd": "case", "exit_code": 2, "reason": "bad status"}, ts="2026-12-01T11:00:01Z"
        )
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("### Failed Tool Calls (3; 1 that mirrored a CLI error left out)", md)
        self.assertRegex(md, r"- \[qa-explorer\] `playwright-cli -s=qa fill <ref> '<redacted>'` \(×3\)")
        self.assertIn(": record stop_reason (×2)", md)
        self.assertRegex(md, r"\[qa-explorer\] verify_run: TC-<n> has no status in run-<slug>\.json \(×1\)")
        self.assertIn("[qa-explorer] `file_lint/draft` (×2)", md)
        self.assertIn("[qa-explorer] `file_lint/spec` (×1)", md)
        self.assertRegex(md, r"`cases_held` \(×1\) — given=2 held=3 \(w\d+\)")
        self.assertIn("`warm_start_fallback` (×1) — step=tab-new", md)

    def test_the_digest_says_when_its_cursor_was_trimmed_away(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        pl.append_event(home, "nudge", {"agent": "qa-explorer", "kind": "spin"}, ts="2026-12-01T10:00:00Z")
        pl.write_cursor(home, "0123456789ab", "2026-11-30T00:00:00Z")  # a line the trim took
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("- **Log trimmed before export:**", md)
        self.assertIn("`log_integrity`", md)
        pl.write_cursor(home, pl.read_events(home)[0][0][0], "2026-12-01T10:00:00Z")  # the cursor's line stands
        pl.append_event(home, "nudge", {"agent": "qa-explorer", "kind": "spin"}, ts="2026-12-01T10:01:00Z")
        self.assertNotIn("trimmed", digest.export_digest(self.proj, preview=True)["markdown"])

    def test_the_run_health_names_pi_runs_and_the_slowest_verbs(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        verbs = {"click": {"n": 12, "s": 8.4, "fail": 2}, "qa-mem:case": {"n": 4, "s": 1.0, "fail": 0}}
        trace = {"calls": 16, "approved": 16, "unapproved": 0, "denied": 0, "verbs": verbs}
        pl.append_event(home, "run_summary", {"run": "r", "slug": "a", "status": "COMPLETED", **trace})
        pl.append_event(home, "run_summary", {"run": "r", "slug": "b", "status": "COMPLETED", "host": "pi", **trace})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        self.assertIn("- **Hosts:** claude-code 1, pi 1", md)
        self.assertIn("- **Slowest verbs:** `click` 24 calls 17s (4 failed), `qa-mem:case` 8 calls 2s", md)

    def test_the_digest_lists_every_group_with_up_to_three_full_samples(self):
        pl = self._mod()
        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        cmds = list(usage.COMMANDS)[:20]  # real commands: any other first word is the user's text, and aliased
        for cmd in cmds:
            pl.append_event(home, "cli_error", {"cmd": cmd, "exit_code": 2, "reason": "bad"})
        details = [f"failure number {n} " + "word " * 60 for n in range(4)]
        for d in details + details[:1]:  # a repeated sample is shown once
            pl.append_event(home, "hook_error", {"hook": "posttooluse", "error_type": "KeyError", "detail": d})
        md = digest.export_digest(self.proj, preview=True)["markdown"]
        for cmd in cmds:
            self.assertIn(f"`qa-mem {cmd}` exit 2 (×1)", md)
        line = next(x for x in md.splitlines() if x.startswith("- `posttooluse: KeyError` (×5)"))
        for d in details[:3]:
            self.assertEqual(line.count(d.strip()), 1, d[:20])
        self.assertNotIn(details[3].strip(), line)


class PluginLogCli(Base):
    def test_an_events_name_fields_of_another_type_are_read_without_a_traceback(self):
        """Issue #205: a tool_fail event whose `run` is a list (or `cmd` an object) ended analyze and export in a
        TypeError. Such a field goes, as a count of another type does (_as_written)."""
        self.home.mkdir(parents=True)
        lines = [
            {"v": 1, "ts": "2026-12-01T10:00:00Z", "type": "tool_fail", "cmd": "qa-mem x", "run": ["a"]},
            {"v": 1, "ts": "2026-12-01T10:00:01Z", "type": "tool_fail", "cmd": "qa-mem x", "run": {"r": 1}},
            {"v": 1, "ts": "2026-12-01T10:00:02Z", "type": "tool_fail", "cmd": "qa-mem x", "run": "r"},
            {"v": 1, "ts": "2026-12-01T10:00:03Z", "type": "tool_fail", "cmd": {"x": 1}, "agent": ["a"], "run": "r"},
        ]
        (self.home / "plugin-log.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        for argv in (["analyze"], ["export", "--all", "--stdout"], ["show"]):
            with self.subTest(argv=argv):
                try:
                    code, out, err = cli("plugin-log", *argv, "--project", str(self.proj))
                except TypeError as e:
                    self.fail(f"plugin-log {argv[0]} raised {e}")
                self.assertEqual(code, 0, err)
        self.assertIn("recurring_tool_failures", cli("plugin-log", "analyze", "--project", str(self.proj))[1])

    def test_cli_error_logs_what_the_command_printed_not_just_its_exit_code(self):
        from unittest import mock

        from support import cli, done

        self.home.mkdir(parents=True)  # a project with a home: a failed command is logged there
        self.config(
            app="x",
            browser="chrome",
            qaBaseUrl="https://qa.example.com/app",
            allowedHosts=["qa.example.com"],
            ssoHost="login.microsoftonline.com",
        )
        expired = '{"host":"login.microsoftonline.com","hasPassword":false}'
        leak = lambda *a, **k: (print("qa-mem: Authorization: Bearer abcdefghijklmnopqrst", file=sys.stderr), 1)[1]
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.proj)}):
            with FakeBrowser([done(0), done(0, out=expired), done(0)]):
                code, _, err = cli("session-check")
            self.assertEqual(code, 1)
            self.assertIn("run /qa-sdet:qa-login", err)  # still printed for the caller (never signed in here)
            with mock.patch("qa_sdet.session.session_check", side_effect=leak):
                self.assertEqual(cli("session-check")[0], 1)
            self.assertEqual(cli("signals", "ignore", "99")[0], 1)  # prints to stdout: the generic reason stays
        recs = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        reasons = [r["reason"] for r in recs if r["type"] == "cli_error"]
        self.assertEqual(len(reasons), 3, reasons)
        self.assertTrue(reasons[0].startswith("not signed in yet"), reasons[0])
        self.assertTrue(reasons[1].startswith("Authorization: [REDACTED]"), reasons[1])
        self.assertNotIn("abcdefghijklmnopqrst", reasons[1])  # scrubbed
        self.assertEqual(reasons[2], "signals exited 1")

    def test_cli_note_show_export_clear_and_cli_error_capture(self):
        from unittest import mock

        from support import cli

        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.proj)}):
            # Project has no qa-out yet: a failing CLI command must NOT create it
            self.assertEqual(cli("stale", "none")[0], 2)
            self.assertFalse(self.home.exists())

            # Manual note creates the project's qa-out and records a user_note
            code, out, err = cli(
                "plugin-log",
                "note",
                "--kind",
                "nuisance",
                "--severity",
                "low",
                "--project",
                str(self.proj),
                "report hides counts",
            )
            self.assertEqual((code, err), (0, ""))
            self.assertIn("logged [nuisance/low]", out)
            self.assertIn(str(self.home / "plugin-log.jsonl"), out)

            # Now qa-out exists: a failing qa-mem command logs cli_error; --help does NOT
            self.assertEqual(cli("stale", "none")[0], 2)
            self.assertEqual(cli("stale", "--help")[0], 0)
            recs = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
            cli_errs = [r for r in recs if r["type"] == "cli_error"]
            self.assertEqual(len(cli_errs), 1)
            self.assertEqual((cli_errs[0]["cmd"], cli_errs[0]["exit_code"]), ("stale", 2))

            # show, export --preview, export, clear
            code, out, _ = cli("plugin-log", "show", "--project", str(self.proj), "--limit", "5")
            self.assertEqual(code, 0)
            self.assertIn("report hides counts", out)

            code, out, _ = cli("plugin-log", "export", "--project", str(self.proj), "--preview")
            self.assertEqual(code, 0)
            self.assertIn("# qa-sdet Plugin Digest", out)
            self.assertIn("report hides counts", out)

            code, out, _ = cli("plugin-log", "export", "--project", str(self.proj))
            self.assertEqual(code, 0)
            self.assertIn("exported 2 event(s)", out)

            code, out, _ = cli("plugin-log", "export", "--project", str(self.proj))
            self.assertEqual(code, 0)
            self.assertIn("no new plugin-log events", out)

            code, out, _ = cli("plugin-log", "clear", "--project", str(self.proj))
            self.assertEqual(code, 0)
            self.assertIn("cleared", out)

            # Bad combinations fail with usage/error exit 2
            self.assertEqual(cli("plugin-log", "export", "--all", "--since", "7d", "--project", str(self.proj))[0], 2)
            self.assertEqual(cli("plugin-log", "export", "--clear", "--preview", "--project", str(self.proj))[0], 2)

            # export --clear: the report, then a log without what it reported
            cli("plugin-log", "note", "--project", str(self.proj), "after the clear")
            code, out, _ = cli("plugin-log", "export", "--clear", "--project", str(self.proj))
            self.assertEqual(code, 0)
            self.assertIn("exported 1 event(s)", out)
            self.assertIn("cleared 1 reported event(s) from the log", out)
            self.assertEqual((self.home / "plugin-log.jsonl").read_text(), "")
            self.assertEqual(cli("plugin-log", "show", "--limit", "0", "--project", str(self.proj))[0], 2)

    def test_cli_analyze_and_show_by_run(self):
        """`analyze` reads the whole log by default (right after an export too), keeps the app's routes and run names
        (it never leaves the machine), and gives JSON with --json; `show --run` shows one run's events."""
        from qa_sdet import plugin_log as pl

        home = core.ensure_qa_out(self.proj)  # the plugin log's folder
        bad = {"run": "2026-12-01-PROJ-7-zones", "slug": "zones", "route": "/zones", "mode": "ticket"}
        pl.append_event(home, "nudge", {"agent": "qa-explorer", "kind": "spin"}, ts="2026-11-01T00:00:00Z")
        for i in range(2):
            pl.append_event(
                home, "run_summary", {**bad, "status": "BLOCKED", "block_scope": "session", "slug": f"z{i}"}
            )
        pl.append_event(
            home, "hook_error", {"hook": "posttooluse", "error_type": "KeyError", "detail": "x", "run": bad["run"]}
        )
        proj = ("--project", str(self.proj))
        code, out, _ = cli("plugin-log", "export", *proj)  # the cursor moves past everything
        code, out, _ = cli("plugin-log", "analyze", *proj)
        self.assertEqual(code, 0)
        for want in ("# qa-sdet plugin log analysis", "## Confirmed Problems", "`hook_errors`", "## Notable Runs",
                     "/zones", "2026-12-01-PROJ-7-zones", "4 events"):  # fmt: skip
            self.assertIn(want, out)
        code, out, _ = cli("plugin-log", "analyze", "--json", "--since", "2026-11-15", *proj)
        doc = json.loads(out)
        self.assertEqual((code, doc["summary"]["total_events"]), (0, 3))  # the November nudge is out of the window
        self.assertIn("hook_errors", {f["code"] for f in doc["findings"]})
        self.assertEqual(cli("plugin-log", "analyze", "--all", *proj)[0], 0)
        for bad_args in (("--all", "--since", "7d"), ("extra",), ("--since", "soon"), ("--limit", "3")):
            self.assertEqual(cli("plugin-log", "analyze", *bad_args, *proj)[0], 2, bad_args)
        code, out, _ = cli("plugin-log", "show", "--run", bad["run"], *proj)
        self.assertEqual((code, len(out.splitlines())), (0, 3))
        self.assertNotIn("spin", out)


if __name__ == "__main__":
    unittest.main()
