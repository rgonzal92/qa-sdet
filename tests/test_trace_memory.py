"""Trace-to-memory integration (qa_sdet.trace_memory): schema, extraction, dedup, staleness state machine,
dirty-repo guard, trust/boundary isolation, security/privacy redaction, caps/cleanup/upgrade, and latency."""

import json
import os
import shutil
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from support import FIX, MemBase, cli, core, git, git_repo, load_hook, run

from qa_sdet import cards, codemap, ingest, memory, run_folder, source_files, trace, trace_memory, usage

# Synthetic test credentials for redaction verification (reviewed in .gitleaks.toml)
SYNTH_JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ0ZXN0LXVzZXIifQ.sig1234567890"
SYNTH_BEARER = "Bearer tok_1234567890abcdef1234"
SYNTH_API_KEY = "sk-test99999999999999999999"


class TraceMemoryCore(MemBase):
    """Schema, upsert/dedup, staleness state machine, dirty-repo guard, caps, and pre-upgrade DBs."""

    def make_repo(self, name="app", files=None):
        files = files or {
            "src/SpeedZoneForm.jsx": "export function SpeedZoneForm() { return 'ok'; }\n",
            "routes/zones.js": "app.post('/api/zones', () => {});\n",
        }
        return git_repo(self.t / name, files)

    def sample_payload(self, repo, **extra):
        base = {
            "title": "Speed zone creation",
            "summary": "Saves per-zone speed limits from /form.html and lists them in /zones.",
            "routes": ["/form.html", "/zones"],
            "flow": "UI /form.html -> POST /api/zones -> ZoneService -> zones table -> /zones list",
            "files": [
                {"repo": str(repo), "src": "src/SpeedZoneForm.jsx"},
                {"repo": str(repo), "src": "routes/zones.js"},
            ],
            "hints": [
                {"page": "/form.html", "kind": "navigation", "text": "Open Traffic -> Speed Zones -> New Zone"},
                {
                    "page": "/form.html",
                    "kind": "precondition",
                    "text": "Requires editor role and SPEED_ZONES flag",
                    "role": "editor",
                },
                {
                    "page": "/form.html",
                    "kind": "behavior",
                    "text": "Form permits blank speed; server requires integer 0-130",
                },
            ],
            "consumers": [
                {"area": "Zone list", "route": "/zones", "layer": "ui", "relationship": "Renders saved speed limit"}
            ],
            "source_ref": "PROJ-1234",
        }
        base.update(extra)
        return base

    def test_save_upsert_and_dedup_in_place(self):
        repo = self.make_repo()
        res1 = trace_memory.save_trace(self.con, self.sample_payload(repo))
        self.assertTrue(res1["stored"])
        self.assertEqual((res1["hints"], res1["files"]), (3, 2))
        tid1 = res1["id"]

        # Upsert on same topic_key updates in place and replaces hints rather than duplicating
        updated = self.sample_payload(
            repo,
            summary="Updated speed limit summary.",
            hints=[{"page": "/form.html", "kind": "navigation", "text": "Settings -> Speed Zones -> Create"}],
        )
        res2 = trace_memory.save_trace(self.con, updated)
        self.assertTrue(res2["stored"])
        self.assertEqual(res2["id"], tid1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)
        hints = self.con.execute("SELECT text FROM trace_hints WHERE trace_id=?", (tid1,)).fetchall()
        self.assertEqual([h[0] for h in hints], ["Settings -> Speed Zones -> Create"])

    def test_dirty_repo_guard_skips_cleanly(self):
        repo = self.make_repo()
        (repo / "src/SpeedZoneForm.jsx").write_text("// dirty uncommitted edit\n")
        res = trace_memory.save_trace(self.con, self.sample_payload(repo))
        self.assertFalse(res["stored"])
        self.assertIn("dirty", res["reason"])
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0], 0)

    def test_staleness_state_machine_and_non_git_detection(self):
        repo = self.make_repo()
        res = trace_memory.save_trace(self.con, self.sample_payload(repo))
        tid = res["id"]
        row = lambda: self.con.execute("SELECT * FROM trace_knowledge WHERE id=?", (tid,)).fetchone()
        real_repo = os.path.realpath(repo)
        stored_repos = json.loads(row()["repos"])
        branch = stored_repos[real_repo]["branch"]
        head = stored_repos[real_repo]["head"]

        # 1. Clean -> fresh
        st = trace_memory.check_freshness(
            row(), live_repos={real_repo: {"exists": True, "branch": branch, "head": head}}
        )
        self.assertEqual(st["freshness"], "fresh")
        self.assertEqual(st["changed_files"], [])
        self.assertFalse(st["branch_mismatch"])
        self.assertFalse(st["head_moved"])

        # 2. Branch switch -> branch_mismatch: True (files still match -> fresh + mismatch flag)
        st_br = trace_memory.check_freshness(
            row(), live_repos={real_repo: {"exists": True, "branch": "feat/other", "head": head}}
        )
        self.assertTrue(st_br["branch_mismatch"])

        # 3. Age > 30 days -> aging (files match, head same)
        old_ts = (datetime.now(UTC) - timedelta(days=core.TRACE_TTL_DAYS + 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.con:
            self.con.execute("UPDATE trace_knowledge SET ts=? WHERE id=?", (old_ts, tid))
        st_age = trace_memory.check_freshness(
            row(), live_repos={real_repo: {"exists": True, "branch": branch, "head": head}}
        )
        self.assertEqual(st_age["freshness"], "aging")
        # Age > 30 days AND head_moved -> stale
        st_old_moved = trace_memory.check_freshness(
            row(), live_repos={real_repo: {"exists": True, "branch": branch, "head": "deadbee"}}
        )
        self.assertEqual(st_old_moved["freshness"], "stale")
        self.assertTrue(st_old_moved["head_moved"])

        # Restore fresh timestamp
        with self.con:
            self.con.execute("UPDATE trace_knowledge SET ts=? WHERE id=?", (core.now(), tid))

        # 4. Edit 1 of 2 files -> changed naming exact changed_files
        (repo / "src/SpeedZoneForm.jsx").write_text("export function SpeedZoneForm() { return 'v2'; }\n")
        st_partial = trace_memory.check_freshness(row())
        self.assertEqual(st_partial["freshness"], "changed")
        self.assertEqual(st_partial["changed_files"], ["src/SpeedZoneForm.jsx"])

        # 5. Edit all tracked files -> stale
        (repo / "routes/zones.js").write_text("app.post('/api/zones', () => 'v2');\n")
        st_stale = trace_memory.check_freshness(row())
        self.assertEqual(st_stale["freshness"], "stale")
        self.assertEqual(sorted(st_stale["changed_files"]), ["routes/zones.js", "src/SpeedZoneForm.jsx"])

        # 6. Delete repo -> unverified
        shutil.rmtree(repo)
        st_unv = trace_memory.check_freshness(row())
        self.assertEqual(st_unv["freshness"], "unverified")
        self.assertIn(real_repo, st_unv["missing_repos"])

        # 7. Non-git folder still detects edits via SHA-1
        plain = self.t / "plain_app"
        plain.mkdir()
        (plain / "form.js").write_text("const max = 130;\n")
        r_plain = trace_memory.save_trace(
            self.con,
            {
                "title": "Plain form",
                "summary": "Non-git folder trace.",
                "routes": ["/plain"],
                "files": [{"repo": str(plain), "src": "form.js"}],
            },
        )
        self.assertTrue(r_plain["stored"])
        prow = lambda: self.con.execute("SELECT * FROM trace_knowledge WHERE id=?", (r_plain["id"],)).fetchone()
        self.assertEqual(trace_memory.check_freshness(prow())["freshness"], "fresh")
        (plain / "form.js").write_text("const max = 150;\n")
        self.assertEqual(trace_memory.check_freshness(prow())["freshness"], "stale")

    def test_security_and_privacy_rejection_and_redaction(self):
        repo = self.make_repo(
            "sec",
            {
                "src/form.jsx": "export const x = 1;\n",
                ".env": "SECRET=topsecret\n",
                "secrets.json": '{"token":"abc"}\n',
                "cert.pem": "-----BEGIN CERTIFICATE-----\n",
                "config.json": '{"apiKey": "1234567890abcdef"}\n',
            },
        )
        outside = self.t / "outside.py"
        outside.write_text("secret = 1\n")
        link = repo / "src/link.py"
        link.symlink_to(outside)
        big = repo / "src/huge.js"
        big.write_bytes(b"a" * (source_files.MAX_FILE_BYTES + 10))
        # Commit so repo is clean? Note .env / big / link are untracked -> commit clean subset in a second repo
        clean_repo = git_repo(
            self.t / "sec_clean",
            {
                "src/form.jsx": "export const x = 1;\n",
                ".env": "SECRET=topsecret\n",
                "secrets.json": '{"token":"abc"}\n',
                "cert.pem": "cert\n",
                "config.json": '{"apiKey": "1234567890abcdef"}\n',
                "src/huge.js": "a" * (source_files.MAX_FILE_BYTES + 10),
            },
        )
        # Add symlink in non-git copy so symlink test isn't blocked by git dirty check
        plain_sec = self.t / "plain_sec"
        plain_sec.mkdir()
        (plain_sec / "ok.js").write_text("ok\n")
        (plain_sec / "escape.js").symlink_to(outside)

        # All rejected files -> 0 valid files -> stored: False
        only_bad = trace_memory.save_trace(
            self.con,
            {
                "title": "Bad files only",
                "summary": "Should reject every bad file.",
                "routes": ["/sec"],
                "files": [
                    {"repo": str(clean_repo), "src": ".env"},
                    {"repo": str(clean_repo), "src": "secrets.json"},
                    {"repo": str(clean_repo), "src": "cert.pem"},
                    {"repo": str(clean_repo), "src": "config.json"},
                    {"repo": str(clean_repo), "src": "../outside.py"},
                    {"repo": str(clean_repo), "src": str(outside)},
                    {"repo": str(clean_repo), "src": "src/huge.js"},
                    {"repo": str(plain_sec), "src": "escape.js"},
                ],
            },
        )
        self.assertFalse(only_bad["stored"])
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)

        # Valid file + secret-laden text -> secrets & PII redacted before SQLite write
        res = trace_memory.save_trace(
            self.con,
            {
                "title": f"Auth flow for alice.smith@example.com with {SYNTH_API_KEY}",
                "summary": f"Uses {SYNTH_BEARER} and {SYNTH_JWT} and https://admin:pass123@qa.example.com/zones?token=supersecret99",
                "routes": ["https://admin:pass123@qa.example.com/zones/42?api_key=leak999"],
                "flow": "Authorization: SecretHeaderVal999 -> api_key=MySecretKey12345 -> contact bob@corp.io",
                "files": [
                    {"repo": str(clean_repo), "src": "src/form.jsx:10-20"},
                    {"repo": str(clean_repo), "src": ".env"},
                ],
                "hints": [
                    {
                        "page": "https://qa.example.com/zones/42?token=leak123",
                        "kind": "precondition",
                        "text": f"Email qa@company.org with jwt_secret = Abc123def456ghi and {SYNTH_BEARER}",
                        "role": "admin",
                    }
                ],
            },
        )
        self.assertTrue(res["stored"])
        self.assertEqual(res["files"], 1)  # .env rejected, src/form.jsx anchored
        row = self.con.execute("SELECT * FROM trace_knowledge WHERE id=?", (res["id"],)).fetchone()
        hint = self.con.execute("SELECT * FROM trace_hints WHERE trace_id=?", (res["id"],)).fetchone()
        blob = json.dumps(dict(row)) + json.dumps(dict(hint))
        for leaked in (
            "alice.smith@example.com",
            "bob@corp.io",
            "qa@company.org",
            "tok_1234567890abcdef1234",
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            "sk-test99999999999999999999",
            "pass123",
            "supersecret99",
            "leak999",
            "leak123",
            "SecretHeaderVal999",
            "MySecretKey12345",
            "Abc123def456ghi",
            ".env",
        ):
            self.assertNotIn(leaked, blob, leaked)
        self.assertEqual(json.loads(row["routes"]), ["/zones/:id"])
        self.assertEqual(hint["page"], "/zones/:id")
        self.assertIn("[REDACTED-EMAIL]", hint["text"])

    def test_caps_eviction_and_pre_upgrade_db_read_only(self):
        repo = self.make_repo("caprepo", {f"src/f{i}.js": f"export const f{i} = {i};\n" for i in range(35)})
        # MAX_TRACE_FILES = 30
        res = trace_memory.save_trace(
            self.con,
            {
                "title": "Many files",
                "summary": "Has more files than cap.",
                "routes": ["/many"],
                "files": [{"repo": str(repo), "src": f"src/f{i}.js"} for i in range(35)],
                "hints": [
                    {"page": "/many", "kind": "navigation", "text": f"Nav path {i}"}
                    for i in range(core.MAX_TRACE_HINTS + 5)
                ],
            },
        )
        self.assertEqual(res["files"], core.MAX_TRACE_FILES)
        self.assertEqual(
            self.con.execute("SELECT count(*) FROM trace_hints WHERE page='/many'").fetchone()[0],
            core.MAX_TRACE_HINTS,
        )

        # MAX_TRACES = 100 eviction leaves zero orphan trace_hints
        for i in range(core.MAX_TRACES + 5):
            ts = f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z"
            trace_memory.save_trace(
                self.con,
                {
                    "title": f"Feature {i}",
                    "summary": f"Summary {i}",
                    "routes": [f"/r{i}"],
                    "files": [{"repo": str(repo), "src": "src/f0.js"}],
                    "hints": [{"page": f"/r{i}", "kind": "navigation", "text": f"Open r{i}"}],
                },
                ts=ts,
            )
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], core.MAX_TRACES)
        orphans = self.con.execute(
            "SELECT count(*) FROM trace_hints WHERE trace_id NOT IN (SELECT id FROM trace_knowledge)"
        ).fetchone()[0]
        self.assertEqual(orphans, 0)

        # Pre-upgrade DB (drop trace_* tables) -> read-only readers return [] without error, connect() upgrades cleanly
        self.con.executescript(
            "DROP TRIGGER IF EXISTS trace_ai; DROP TRIGGER IF EXISTS trace_ad; DROP TRIGGER IF EXISTS trace_au; "
            "DROP TABLE IF EXISTS trace_fts; DROP TABLE IF EXISTS trace_hints; DROP TABLE IF EXISTS trace_knowledge; "
            "DELETE FROM meta WHERE key IN ('schema_sig', 'fts');"
        )
        self.con.close()
        ro = core.connect_ro()
        self.assertIsNotNone(ro)
        try:
            self.assertEqual(trace_memory.prior_traces(ro, ["feature"], ["/r1"]), [])
            self.assertEqual(trace_memory.card_trace_block(ro, "/r1"), [])
            self.assertEqual(trace_memory.search_traces(ro, ["feature"], [], ["feature"], []), [])
            self.assertEqual(trace_memory.list_traces(ro, as_json=True), "[]")
        finally:
            ro.close()
        # Re-open with connect() upgrades cleanly
        self.con = core.connect()
        tables = {
            r[0]
            for r in self.con.execute(
                "SELECT name FROM sqlite_master WHERE name IN ('trace_knowledge', 'trace_hints', 'trace_fts')"
            )
        }
        self.assertEqual(tables, {"trace_knowledge", "trace_hints", "trace_fts"})


class PlanIngestAndLifecycle(MemBase):
    """TASK-002: auto-ingest from plan.json, PostToolUse integration, forget_page, forget_findings, codemap_forget."""

    def make_repo(self, name="planapp"):
        return git_repo(
            self.t / name,
            {
                "src/zones/SpeedZoneForm.tsx": "export function SpeedZoneForm() { return 1; }\n",
                "src/zones/ZoneList.tsx": "export function ZoneList() { return 2; }\n",
                "api/zones.js": "app.post('/api/zones', () => {});\n",
            },
        )

    def make_plan(self, repo, **sa_overrides):
        sa = {
            "summary": "Speed zones save from /zones/new and render in /zones list.",
            "execution_flow": ["UI /zones/new", "POST /api/zones", "zones table", "/zones list"],
            "files": [
                {"repo": str(repo), "src": "src/zones/SpeedZoneForm.tsx"},
                {"repo": str(repo), "src": "api/zones.js"},
            ],
            "components": [
                {"component": "ZoneList", "location": "src/zones/ZoneList.tsx:1", "responsibility": "Displays list"}
            ],
            "navigation": [{"route": "/zones/new", "text": "Settings -> Traffic -> Zones -> New Zone"}],
            "preconditions": [
                {"route": "/zones/new", "text": "Requires editor role and SPEED_ZONES flag", "role": "editor"}
            ],
            "out_of_scope_findings": ["Unrelated typo in footer copyright year"],
        }
        sa.update(sa_overrides)
        return {
            "kind": "plan",
            "title": "PROJ-42 Speed zone limits",
            "created": core.now(),
            "tickets": [
                {
                    "key": "PROJ-42",
                    "summary": "Enforce speed zone upper bound",
                    "acs": [{"id": "AC-1", "text": "Secret AC-only requirement text 9988", "route": "/zones/new"}],
                }
            ],
            "cases": [
                {
                    "id": "TC-1",
                    "ticket": "PROJ-42",
                    "ac": "AC-1",
                    "title": "Case-only title 7766",
                    "route": "/zones/new",
                    "priority": "P1",
                    "steps": ["Type 131"],
                    "expected": "Rejected",
                }
            ],
            "impact_map": [
                {
                    "id": "IMP-1",
                    "area": "Zone list table",
                    "route": "/zones",
                    "layer": "ui",
                    "dependency_kind": "downstream",
                    "relationship": "Displays newly created speed limit",
                    "risk": "High",
                    "evidence": "Source-verified",
                    "covering_cases": ["TC-1"],
                },
                {
                    "id": "IMP-2",
                    "area": "Speculative dashboard",
                    "route": "/dash",
                    "layer": "ui",
                    "dependency_kind": "indirect",
                    "relationship": "Unverified ticket assumption",
                    "risk": "Low",
                    "evidence": "Intended",
                    "covering_cases": [],
                    "exclusion_reason": "not verified",
                },
            ],
            "questions": ["Q1 [BLOCKING] Is 130 inclusive?"],
            "may_change": ["create and delete zones named qa-sdet-zone-1"],
            "source_analysis": sa,
        }

    def test_plan_json_auto_ingest_via_ingest_pending_excludes_ticket_artifacts(self):
        repo = self.make_repo()
        self.config(sourcePaths=[str(repo)])
        d = self.rundir("tickets/PROJ-42-speed", plan=self.make_plan(repo))
        n = ingest.ingest_pending(self.home, only=run_folder.plan(d))
        self.assertEqual(n, 1, ingest.PARKED)
        self.assertEqual(ingest.PARKED, [])

        # Questions ingested AND trace knowledge extracted
        self.assertEqual(self.con.execute("SELECT count(*) FROM questions").fetchone()[0], 1)
        row = self.con.execute("SELECT * FROM trace_knowledge").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["source_kind"], "plan")
        self.assertEqual(row["source_ref"], "PROJ-42")
        files = json.loads(row["files"])
        self.assertEqual(
            {f["src"] for f in files}, {"src/zones/SpeedZoneForm.tsx", "api/zones.js", "src/zones/ZoneList.tsx"}
        )
        consumers = json.loads(row["consumers"])
        self.assertEqual([c["area"] for c in consumers], ["Zone list table"])  # Intended entry excluded
        # Ticket-specific artifacts never persisted
        all_text = json.dumps(dict(row)) + json.dumps([dict(h) for h in self.con.execute("SELECT * FROM trace_hints")])
        for excluded in (
            "Secret AC-only requirement text 9988",
            "Case-only title 7766",
            "qa-sdet-zone-1",
            "Unrelated typo in footer",
            "Speculative dashboard",
        ):
            self.assertNotIn(excluded, all_text, excluded)

    def test_dirty_repo_and_partial_plan_still_ingest_questions_without_parking(self):
        repo = self.make_repo("dirtyapp")
        (repo / "api/zones.js").write_text("// dirty uncommitted change\n")
        d1 = self.rundir("tickets/PROJ-43-dirty", plan=self.make_plan(repo))
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d1)), 1)
        self.assertEqual(ingest.PARKED, [])
        self.assertEqual(self.con.execute("SELECT count(*) FROM questions").fetchone()[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)

        # Plan with malformed optional source_analysis subfields never blocks questions or parks plan.json
        bad_plan = self.make_plan(repo, navigation="not-a-list", files="bad-files-type")
        bad_plan["questions"] = ["Q2 [HIGH] Does zero work?"]
        d2 = self.rundir("tickets/PROJ-44-partial", plan=bad_plan)
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d2)), 1)
        self.assertEqual(ingest.PARKED, [])
        self.assertEqual(self.con.execute("SELECT count(*) FROM questions").fetchone()[0], 2)

    def test_a_dirty_repo_trace_skip_is_shown_and_kept_once_the_repo_is_clean(self):
        """Roadmap 1.3.4: the skip was swallowed and the sentinel blocked every retry. The hook now says it, and the
        next ingest after the repo is clean keeps the trace, without asking the plan's questions twice or applying
        its memory corrections again."""
        repo = self.make_repo("dirtyhook")
        self.config(sourcePaths=[str(repo)])
        (repo / "api/zones.js").write_text("// work in progress\n")
        d = self.rundir("tickets/PROJ-45-dirty", plan=self.make_plan(repo))
        plan_path = run_folder.plan(d)
        post = load_hook("posttooluse_dirty_test", Path(FIX).parents[1] / "hooks/posttooluse.py")
        note = post.file_lint(
            {"tool_name": "Write", "tool_input": {"file_path": str(plan_path)}, "cwd": str(self.proj)}
        )
        self.assertIn("not kept in memory", note or "")
        self.assertIn("dirty repo", note or "")
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)
        self.assertEqual(ingest.ingest_pending(self.home), 1)  # still dirty: tried again, still pending
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)
        git(repo, "commit", "-qam", "done")
        with mock.patch.object(ingest, "_apply_corrections", side_effect=AssertionError("applied twice")):
            self.assertEqual(ingest.ingest_pending(self.home), 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM questions").fetchone()[0], 1)
        self.assertEqual(ingest.ingest_pending(self.home), 0)  # kept: nothing pending any more

    def test_forget_findings_preserves_traces_while_forget_page_and_codemap_forget_clean(self):
        repo = self.make_repo("cleanapp")
        real_repo = os.path.realpath(repo)
        ingest.ingest(
            self.con, {**run(), "bugs": [{"route": "/form", "title": "B1", "symptom": "b1", "severity": "HIGH"}]}
        )
        trace_memory.save_trace(
            self.con,
            {
                "title": "Form trace",
                "summary": "Only on /form",
                "routes": ["/form"],
                "files": [{"repo": str(repo), "src": "api/zones.js"}],
                "hints": [{"page": "/form", "kind": "navigation", "text": "Open Form tab"}],
            },
        )
        # forget findings preserves trace_knowledge and trace_hints
        backup, _ = memory.forget_findings(self.con)
        self.assertIsNotNone(backup)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0], 1)

        # forget page removes page trace hints and orphaned single-route trace
        ok, _ = memory.forget_page(self.con, "/form", force=True)
        self.assertTrue(ok)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints WHERE page='/form'").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)

        # codemap_forget cleans traces anchored to that repo
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) VALUES('/zones','route','Zones','Z','a:1',?,'frontend','a')",
                (real_repo,),
            )
        trace_memory.save_trace(
            self.con,
            {
                "title": "Zones trace",
                "summary": "Anchored in cleanapp",
                "routes": ["/zones"],
                "files": [{"repo": str(repo), "src": "api/zones.js"}],
                "hints": [{"page": "/zones", "kind": "navigation", "text": "Zones menu"}],
            },
        )
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)
        self.assertEqual(codemap.codemap_forget(self.con, str(repo)), 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0], 0)

    def test_posttooluse_hook_ingests_plan_trace_and_multi_route_forget_page_keeps_remaining(self):
        repo = self.make_repo("hookapp")
        self.config(sourcePaths=[str(repo)])
        d = self.rundir("tickets/PROJ-99-hook", plan=self.make_plan(repo))
        plan_path = run_folder.plan(d)
        post = load_hook("posttooluse_trace_test", Path(FIX).parents[1] / "hooks/posttooluse.py")
        post.file_lint({"tool_name": "Write", "tool_input": {"file_path": str(plan_path)}, "cwd": str(self.proj)})
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)

        # Multi-route trace (/zones/new and /zones): forgetting /zones/new removes its hints but keeps /zones
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO pages(route) VALUES('/zones/new')")
        ok, _ = memory.forget_page(self.con, "/zones/new")
        self.assertTrue(ok)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints WHERE page='/zones/new'").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)
        remaining_routes = json.loads(self.con.execute("SELECT routes FROM trace_knowledge").fetchone()[0])
        self.assertEqual(remaining_routes, ["/zones"])


class TraceCLIAndRetrieval(MemBase):
    """TASK-003 & TASK-004: trace-save, traces, forget trace, prep, trace-context, card, search, NoGraph, perf."""

    def make_repo(self, name="cliapp"):
        return git_repo(
            self.t / name,
            {
                "src/Form.jsx": "export function Form() { return 1; }\n",
                "src/Service.js": "export function saveZone() { return 2; }\n",
                "src/Model.js": "export const table = 'zones';\n",
            },
        )

    def test_cli_trace_save_traces_and_forget_trace(self):
        repo = self.make_repo()
        payload = {
            "title": "Speed zone workflow",
            "summary": "Validates and saves speed limits from /form.html",
            "routes": ["/form.html"],
            "flow": "UI /form.html -> POST /api/zones -> zones table",
            "files": [{"repo": str(repo), "src": "src/Form.jsx"}],
            "hints": [
                {"page": "/form.html", "kind": "navigation", "text": "Traffic -> Speed Zones -> New"},
                {"page": "/form.html", "kind": "precondition", "text": "Requires editor role", "role": "editor"},
            ],
        }
        # Inline JSON
        rc, out, err = cli("trace-save", str(self.proj), json.dumps(payload))
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertTrue(res["stored"])
        tid = res["id"]

        # Stdin
        rc, out, err = cli("trace-save", str(self.proj), "--stdin", stdin=json.dumps(payload))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["id"], tid)

        # Bad JSON / bad schema -> exit 2
        self.assertEqual(cli("trace-save", str(self.proj), "{bad json")[0], 2)
        self.assertEqual(cli("trace-save", str(self.proj), json.dumps({"title": "Only title"}))[0], 2)
        self.assertEqual(
            cli(
                "trace-save",
                str(self.proj),
                json.dumps({**payload, "hints": [{"page": "/form.html", "kind": "bogus", "text": "x"}]}),
            )[0],
            2,
        )

        # Dirty repo -> exit 0 with stored: false
        (repo / "src/Form.jsx").write_text("// dirty\n")
        rc, out, err = cli("trace-save", str(self.proj), json.dumps({**payload, "title": "Dirty run"}))
        self.assertEqual(rc, 0, err)
        self.assertFalse(json.loads(out)["stored"])
        git(repo, "checkout", "--", "src/Form.jsx")

        # qa-mem traces (text, filtered, --json)
        rc, out, err = cli("traces")
        self.assertEqual(rc, 0, err)
        self.assertIn(f"#{tid} [fresh]", out)
        self.assertIn("Speed zone workflow", out)
        rc, out_f, _ = cli("traces", "/form.html")
        self.assertEqual(rc, 0)
        self.assertIn("Speed zone workflow", out_f)
        rc, out_j, _ = cli("traces", "--json")
        self.assertEqual(rc, 0)
        items = json.loads(out_j)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["freshness"], "fresh")

        # qa-mem forget trace <id>
        rc, out, err = cli("forget", "trace", f"#{tid}")
        self.assertEqual(rc, 0, err)
        self.assertIn(f"forgot trace #{tid}", out)
        self.assertEqual(cli("forget", "trace", str(tid))[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0], 0)

    def test_card_trust_isolation_caps_aliasing_dedup_and_staleness(self):
        repo = self.make_repo("cardapp")
        ingest.ingest(
            self.con,
            run(
                facts=[{"kind": "precondition", "text": "Requires editor role to create speed zones"}],
                locators=[{"name": "Save", "locator": "getByRole('button', { name: 'Save' })"}],
            ),
        )
        # Mount shell route /app/form -> module /form
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO pages(route, name) VALUES('/app/form', 'App Form')")
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,src) "
                "VALUES('/app/form','route','App Form','module m1 at /form','public/config.json',?,'frontend','public/config.json')",
                (os.path.realpath(repo),),
            )
        res = trace_memory.save_trace(
            self.con,
            {
                "title": "Form trace",
                "summary": "Speed form workflow",
                "routes": ["/form"],
                "files": [
                    {"repo": str(repo), "src": "src/Form.jsx"},
                    {"repo": str(repo), "src": "src/Service.js"},
                    {"repo": str(repo), "src": "src/Model.js"},
                ],
                "hints": [
                    # Duplicate of existing runtime fact -> must be deduped!
                    {"page": "/form", "kind": "precondition", "text": "Requires editor role to create speed zones"},
                    {"page": "/form", "kind": "navigation", "text": "Open Traffic -> Speed Zones -> Create"},
                    {
                        "page": "/form",
                        "kind": "precondition",
                        "text": "Hidden when SPEED_ZONES flag is off",
                        "role": "admin",
                    },
                    {"page": "/form", "kind": "navigation", "text": "Click Advanced tab for override fields"},
                    {"page": "/form", "kind": "navigation", "text": "Fourth nav hint line"},
                    {"page": "/form", "kind": "navigation", "text": "Fifth nav hint line exceeds 4-line cap"},
                    # behavior & consumer hints must NOT appear on card
                    {"page": "/form", "kind": "behavior", "text": "Behavior hint must stay off card"},
                    {"page": "/form", "kind": "consumer", "text": "Consumer hint must stay off card"},
                ],
            },
        )
        self.assertTrue(res["stored"])

        # Shell route resolves module page's trace hints via codemap.code_group
        card = cards.card(self.con, "/app/form")
        self.assertIn("FROM TRACE (static source hints, not requirements; confirm in the live browser):", card)
        trace_sec = card.split("FROM TRACE", 1)[1].split("\n\n")[0]
        trace_lines = [ln for ln in trace_sec.splitlines()[1:] if ln.startswith("- [")]
        self.assertLessEqual(len(trace_lines), trace_memory.CARD_MAX_LINES)
        self.assertLessEqual(
            len(trace_memory.CARD_HEADER) + sum(len(x) + 1 for x in trace_lines), trace_memory.CARD_MAX_CHARS
        )
        self.assertIn("[precondition, role:admin] Hidden when SPEED_ZONES flag is off", trace_sec)
        self.assertNotIn("Behavior hint must stay off card", card)
        self.assertNotIn("Consumer hint must stay off card", card)
        self.assertNotIn("Fifth nav hint line", card)
        # Deduped against runtime FACTS on /form
        form_card = cards.card(self.con, "/form")
        form_trace = form_card.split("FROM TRACE", 1)[1].split("KNOWN BUGS")[0]
        self.assertNotIn("Requires editor role to create speed zones", form_trace)
        # NoGraph & trust-boundary checks
        for forbidden in ("CLIENT/SERVER", "CROSS-PAGE", "RELATED PAGES", "qa-mem impact"):
            self.assertNotIn(forbidden, form_card)
        for runtime_sec in ("UNVISITED STATES", "LEADS TO", "DECISIONS", "UNTESTED TARGETS"):
            self.assertNotIn(runtime_sec, form_card)

        # 1 of 3 files changed (<= 50%) -> marked with '*'
        (repo / "src/Form.jsx").write_text("// changed 1 of 3\n")
        card_1 = cards.card(self.con, "/form")
        self.assertIn("FROM TRACE", card_1)
        self.assertTrue(
            any(ln.endswith(" *") for ln in card_1.split("FROM TRACE", 1)[1].splitlines()[1:3]),
            card_1,
        )

        # 2 of 3 files changed (> 50%) -> omitted completely from card
        (repo / "src/Service.js").write_text("// changed 2 of 3\n")
        self.assertNotIn("FROM TRACE", cards.card(self.con, "/form"))

        # Restore clean repo and verify: bug_match ignores trace consumers, 600-char cap holds on long hints,
        # and unvisited NO CARD route still receives FROM TRACE hints
        git(repo, "checkout", "--", "src/Form.jsx", "src/Service.js")
        ingest.ingest(
            self.con,
            {
                "run_id": "r-zones",
                "build": "1.0",
                "pages": [{"route": "/zones"}],
                "bugs": [
                    {
                        "route": "/zones",
                        "title": "Zone table clips speed limit",
                        "symptom": "Zone table clips speed limit",
                        "severity": "HIGH",
                        "classification": "CONFIRMED",
                    }
                ],
            },
        )
        trace_memory.save_trace(
            self.con,
            {
                "title": "Long hints & consumer isolation",
                "summary": "Links /form and /zones in trace only (no shared HTTP endpoint)",
                "routes": ["/brand-new", "/form"],
                "files": [{"repo": str(repo), "src": "src/Form.jsx"}],
                "hints": [
                    {"page": "/brand-new", "kind": "navigation", "text": "A " + "longhint " * 25},
                    {"page": "/brand-new", "kind": "navigation", "text": "B " + "longhint " * 25},
                    {"page": "/brand-new", "kind": "navigation", "text": "C " + "longhint " * 25},
                    {"page": "/brand-new", "kind": "navigation", "text": "D " + "longhint " * 25},
                    {"page": "/form", "kind": "consumer", "text": "Zone table clips speed limit on /zones"},
                ],
                "consumers": [
                    {"area": "Zone table", "route": "/zones", "layer": "ui", "relationship": "Shows speed limit"}
                ],
            },
        )
        # bug_match must stay strictly endpoint/same-page/thrown-error scoped (NoGraph invariant)
        self.assertEqual(memory.bug_matches(self.con, "/form", "Zone table clips speed limit"), [])
        # First-visit NO CARD route still gets bounded <= 600-char FROM TRACE block
        no_card = cards.card(self.con, "/brand-new")
        self.assertIn("NO CARD for '/brand-new'", no_card)
        self.assertIn(trace_memory.CARD_HEADER, no_card)
        block = trace_memory.card_trace_block(self.con, "/brand-new")
        self.assertLessEqual(len("\n".join(block)), trace_memory.CARD_MAX_CHARS)
        self.assertLessEqual(len(block) - 1, trace_memory.CARD_MAX_LINES)

        # Missing repo -> unverified -> omitted from card
        shutil.rmtree(repo)
        self.assertEqual(trace_memory.card_trace_block(self.con, "/brand-new"), [])

        # Usage option parsing & constant sync
        self.assertIsNone(usage.check_options("trace-save", [str(self.proj), "--stdin"]))
        self.assertIsNotNone(usage.check_options("trace-save", [str(self.proj), "--bogus"]))

    def test_prep_trace_context_and_search_surface_prior_traces(self):
        repo = self.make_repo("retapp")
        self.config(sourcePaths=[str(repo)])
        trace_memory.save_trace(
            self.con,
            {
                "title": "Speed zone creation",
                "summary": "Creates and validates speed limits on /form.html",
                "routes": ["/form.html"],
                "flow": "UI /form.html -> POST /api/zones -> zones table",
                "files": [
                    {"repo": str(repo), "src": "src/Form.jsx"},
                    {"repo": str(repo), "src": "src/Service.js"},
                ],
                "hints": [
                    {"page": "/form.html", "kind": "navigation", "text": "Traffic -> Speed Zones -> Create"},
                    {"page": "/form.html", "kind": "precondition", "text": "Requires editor role", "role": "editor"},
                ],
                "consumers": [
                    {"area": "Zone list", "route": "/zones", "layer": "ui", "relationship": "Renders speed limit"}
                ],
            },
        )
        # qa-mem prep exposes source.prior_traces
        rc, out, err = cli("prep", str(self.proj), "--query", "speed zone form /form.html")
        self.assertEqual(rc, 0, err)
        prep_data = json.loads(out)
        self.assertEqual(len(prep_data["source"]["prior_traces"]), 1)
        pt = prep_data["source"]["prior_traces"][0]
        self.assertEqual(pt["freshness"], "fresh")
        self.assertEqual(pt["changed_files"], [])
        self.assertEqual(pt["title"], "Speed zone creation")

        # Mutate 1 of 2 files -> prep and trace-context flag changed + exact changed_files
        (repo / "src/Form.jsx").write_text("// edited\n")
        bundle = trace.trace_context(self.proj, query="speed zone /form.html", repos=[str(repo)])
        self.assertEqual(len(bundle["memory"]["prior_traces"]), 1)
        self.assertEqual(bundle["memory"]["prior_traces"][0]["freshness"], "changed")
        self.assertEqual(bundle["memory"]["prior_traces"][0]["changed_files"], ["src/Form.jsx"])

        # memory.search includes [trace:<kind>] with '*' for non-fresh and respects -exclude
        hit = memory.search(self.con, "Traffic Zones")
        self.assertIn("/form.html [trace:navigation] Traffic -> Speed Zones -> Create *", hit)
        excl = memory.search(self.con, "Traffic -Zones")
        self.assertNotIn("Speed Zones", excl)

    def test_performance_guardrail_at_full_cap(self):
        repo = self.make_repo("perfapp")
        for i in range(25):
            (repo / f"src/mod_{i}.js").write_text(f"export const m{i} = {i};\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "add 25 files")
        files_25 = [{"repo": str(repo), "src": f"src/mod_{i}.js"} for i in range(25)]
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO pages(route, name, build) VALUES('/form', 'Form', '1.0')")
        for i in range(core.MAX_TRACES):
            trace_memory.save_trace(
                self.con,
                {
                    "title": f"Feature trace {i}",
                    "summary": f"Summary for speed zone area {i}",
                    "routes": ["/form" if i == 0 else f"/p{i}"],
                    "files": files_25 if i == 0 else [{"repo": str(repo), "src": "src/Form.jsx"}],
                    "hints": [
                        {"page": "/form" if i == 0 else f"/p{i}", "kind": "navigation", "text": f"Nav {i}-{k}"}
                        for k in range(5)
                    ],
                },
                ts=f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z",
            )
        t0 = time.perf_counter()
        _ = cards.card(self.con, "/form")
        _ = trace_memory.prior_traces(self.con, ["speed", "zone", "feature"], ["/form"])
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 500.0)  # generous CI ceiling; local is ~1-3 ms

    def test_audit_hardening_route_email_plan_title_empty_stem_and_git_status_fail_closed(self):
        repo = self.make_repo("auditapp")
        # 1. Email PII in routes is masked before SQLite persistence
        res = trace_memory.save_trace(
            self.con,
            {
                "title": "User profile",
                "summary": "Displays user details.",
                "routes": [
                    "/users/alice@example.com/profile",
                    "https://qa.example.com/users/bob@example.org?token=secret123456",
                ],
                "files": [{"repo": str(repo), "src": "src/Form.jsx"}],
                "hints": [
                    {"page": "/users/carol@example.com/settings", "kind": "navigation", "text": "Open User Settings"},
                    {"page": "*", "kind": "precondition", "text": "Requires user's admin role", "role": "admin"},
                ],
                "consumers": [
                    {"area": "Profile card", "route": "/users/dave@example.net", "layer": "ui", "relationship": "Shows"}
                ],
            },
        )
        self.assertTrue(res["stored"])
        row = self.con.execute(
            "SELECT topic_key, routes, consumers FROM trace_knowledge WHERE id=?", (res["id"],)
        ).fetchone()
        hint_pages = [r[0] for r in self.con.execute("SELECT page FROM trace_hints WHERE trace_id=?", (res["id"],))]
        blob = f"{row['topic_key']} {row['routes']} {row['consumers']} {hint_pages}"
        for addr in ("alice@example.com", "bob@example.org", "carol@example.com", "dave@example.net"):
            self.assertNotIn(addr, blob)
        self.assertIn("/users/:id/profile", row["routes"])
        self.assertIn("/users/:id/settings", hint_pages)

        # 2. Empty stem ('sss' -> '') must not spuriously match global '*' possessive preconditions
        self.assertEqual(trace_memory.card_trace_block(self.con, "/unrelated", focus_words=["sss"]), [])

        # 3. Standard ticket plan.json uses tickets[0].summary instead of bare key plan.title
        plan = {
            "kind": "ticket",
            "title": "PROJ-1234, PROJ-1250",
            "tickets": [{"key": "PROJ-1234", "summary": "Speed zone limit validation"}],
            "source_analysis": {
                "summary": "Validates speed limits on /zones.",
                "files": [{"repo": str(repo), "src": "src/Form.jsx"}],
                "navigation": [{"route": "/zones", "text": "Settings -> Zones"}],
            },
        }
        p_res = trace_memory.ingest_plan_trace(self.con, plan, "2026-12-03T00:00:00Z")
        self.assertTrue(p_res["stored"])
        prow = self.con.execute("SELECT title, topic_key FROM trace_knowledge WHERE id=?", (p_res["id"],)).fetchone()
        self.assertEqual(prow["title"], "Speed zone limit validation")
        self.assertIn("speed-zone-limit-validation", prow["topic_key"])

        # 4. Confirmed git repo where `git status` fails (returns None) fails closed instead of storing
        orig_git = core.git

        def flaky_git(path, *args, **kw):
            if "status" in args:
                return None
            return orig_git(path, *args, **kw)

        with mock.patch.object(core, "git", side_effect=flaky_git):
            g_res = trace_memory.save_trace(
                self.con,
                {
                    "title": "Unreadable status trace",
                    "summary": "Should not store when git status fails.",
                    "routes": ["/zones"],
                    "files": [{"repo": str(repo), "src": "src/Form.jsx"}],
                },
            )
        self.assertFalse(g_res["stored"])
        self.assertIn("git status", g_res["reason"])


if __name__ == "__main__":
    unittest.main()


class FreshnessParityAndOwnership(MemBase):
    """Roadmap 1.3.1-2: card, search and traces see a branch switch and a moved HEAD as prep does, without a git
    spawn; consumer files are anchored before the 30-file cap; a newer trace never takes an older trace's hint away."""

    make_repo = TraceMemoryCore.make_repo
    sample_payload = TraceMemoryCore.sample_payload

    def test_live_repo_meta_reads_head_refs_and_packed_refs_without_git(self):
        repo = self.make_repo()
        full = (core.git(str(repo), "rev-parse", "HEAD") or "").strip()
        branch = (core.git(str(repo), "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
        with mock.patch("subprocess.run", side_effect=AssertionError("git spawned")), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("git spawned")):  # fmt: skip
            meta = trace_memory.live_repo_meta([str(repo), str(self.t / "gone")])
        self.assertEqual(meta[str(repo)], {"exists": True, "branch": branch, "head": full})
        self.assertEqual(meta[str(self.t / "gone")], {"exists": False})
        git(repo, "pack-refs", "--all")  # the branch now lives in packed-refs only
        self.assertEqual(trace_memory.live_repo_meta([str(repo / "src")])[str(repo / "src")]["head"], full)
        git(repo, "checkout", "-q", "--detach")
        self.assertEqual(trace_memory.live_repo_meta([str(repo)])[str(repo)]["branch"], "HEAD")

    def test_card_search_and_traces_flag_a_branch_switch_without_spawning_git(self):
        repo = self.make_repo()
        res = trace_memory.save_trace(self.con, self.sample_payload(repo))
        git(repo, "checkout", "-q", "-b", "feature")
        with mock.patch("subprocess.run", side_effect=AssertionError("git spawned")), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("git spawned")):  # fmt: skip
            card = trace_memory.card_trace_block(self.con, "/form.html")
            found = trace_memory.search_traces(self.con, ["speed"], [], ["speed"], [])
            listed = json.loads(trace_memory.list_traces(self.con, as_json=True))
        self.assertTrue(any(x.endswith(" *") for x in card[1:]), card)  # same files, other branch: marked
        self.assertTrue(found and all(x.endswith(" *") for x in found), found)
        self.assertEqual((listed[0]["id"], listed[0]["branch_mismatch"]), (res["id"], True))

    def test_consumer_files_are_anchored_before_the_trace_files_cap(self):
        files = {f"src/f{i:02}.js": f"export const f{i} = {i};\n" for i in range(core.MAX_TRACE_FILES + 5)}
        files["src/Badge.jsx"] = "export function Badge() {}\n"
        repo = self.make_repo(files=files)
        payload = self.sample_payload(
            repo,
            files=[{"repo": str(repo), "src": f"src/f{i:02}.js"} for i in range(core.MAX_TRACE_FILES + 5)],
            consumers=[{"area": "Badge", "route": "/zones", "files": [{"repo": str(repo), "src": "src/Badge.jsx"}]}],
        )
        trace_memory.save_trace(self.con, payload)
        locs, _ = trace_memory.suggested_locations(self.con, ["/zones"], [])
        self.assertEqual(locs[0]["files"], ["src/Badge.jsx"])  # kept: its freshness is its own file's

    def test_a_newer_trace_keeps_an_older_traces_hint_and_its_role(self):
        repo = self.make_repo()
        a = trace_memory.save_trace(self.con, self.sample_payload(repo))["id"]
        hint = {"page": "/form.html", "kind": "precondition", "text": "Requires editor role and SPEED_ZONES flag"}
        b = trace_memory.save_trace(self.con, self.sample_payload(repo, title="Zone list", routes=["/zones"],
                                                                  hints=[hint]))["id"]  # fmt: skip
        self.assertNotEqual(a, b)
        row = self.con.execute("SELECT trace_id, role FROM trace_hints WHERE text=?", (hint["text"],)).fetchone()
        self.assertEqual((row["trace_id"], row["role"]), (a, "editor"))  # not taken, role not blanked
        trace_memory.forget_trace(self.con, b)  # the newer trace goes: the older one's hint stays
        self.assertIsNotNone(self.con.execute("SELECT 1 FROM trace_hints WHERE text=?", (hint["text"],)).fetchone())


class MemoryCorrections(MemBase):
    """Roadmap 1.3.3 (ADR 0018): a plan's structured memory_corrections mark the contradicted unpinned fact stale
    (never deleted, never a pinned one) and drop only the contradicted consumer from its trace."""

    make_repo = TraceMemoryCore.make_repo
    sample_payload = TraceMemoryCore.sample_payload

    def test_a_correction_stales_one_unpinned_fact_and_prunes_one_consumer(self):
        ingest.ingest(self.con, run(route="/zones", facts=[{"kind": "rule", "text": "Badge shows on /zones"}]))
        cli("remember", "/zones", "rule", "The user's own rule")
        fact, mine = (r[0] for r in self.con.execute("SELECT id FROM facts ORDER BY id"))
        repo = self.make_repo()
        consumers = [
            {"area": "Zone list", "route": "/zones", "layer": "ui", "relationship": "Renders the badge"},
            {"area": "Badge", "component": "SpeedBadge", "route": "/form.html", "relationship": "Shows the limit"},
        ]
        tid = trace_memory.save_trace(self.con, self.sample_payload(repo, consumers=consumers))["id"]
        plan = {
            "kind": "ticket",
            "tickets": [{"key": "PROJ-1"}],
            "source_analysis": {
                "memory_corrections": [
                    {"text": "Memory said the badge shows on the zone list; it moved", "fact_id": fact},
                    {"text": "The user's rule no longer holds", "fact_id": mine},
                    {"text": "The badge is not on the form any more", "trace_id": tid, "location": "SpeedBadge"},
                    "A plain line changes nothing",
                    {"text": "An unknown fact", "fact_id": 9999},
                ]
            },
        }
        res = ingest.ingest_plan(self.con, plan, core.now())
        self.assertEqual(res["corrected"], {"facts": 1, "consumers": 1})
        stale = dict(self.con.execute("SELECT id, stale FROM facts").fetchall())
        self.assertEqual((stale[fact], stale[mine]), (1, 0))  # the pinned fact untouched
        self.assertEqual(self.con.execute("SELECT count(*) FROM facts").fetchone()[0], 2)  # nothing deleted
        left = json.loads(self.con.execute("SELECT consumers FROM trace_knowledge WHERE id=?", (tid,)).fetchone()[0])
        self.assertEqual([c["area"] for c in left], ["Zone list"])
        self.assertEqual(trace_memory.invalidate_consumer(self.con, tid, route="/nowhere"), 0)

    def test_a_correction_written_alone_not_in_a_list_is_applied_too(self):
        ingest.ingest(self.con, run(route="/zones", facts=[{"kind": "rule", "text": "Badge shows on /zones"}]))
        fact = self.con.execute("SELECT id FROM facts").fetchone()[0]
        correction = {"text": "Memory said the badge shows on the zone list; it moved", "fact_id": fact}
        plan = {"kind": "ticket", "tickets": [{"key": "PROJ-1"}], "source_analysis": {"memory_corrections": correction}}
        res = ingest.ingest_plan(self.con, plan, core.now())
        self.assertEqual(res["corrected"], {"facts": 1, "consumers": 0})
        self.assertEqual(self.con.execute("SELECT stale FROM facts WHERE id=?", (fact,)).fetchone()[0], 1)
