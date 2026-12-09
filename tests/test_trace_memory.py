"""Trace-to-memory integration (qa_sdet.trace_memory): schema, extraction, dedup, freshness ladder,
dirty-repo guard, trust/boundary isolation, security/privacy redaction, caps/cleanup/upgrade, and latency."""

import contextlib
import json
import os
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
    """Schema, upsert/dedup, the dirty-repo guard, caps, and pre-upgrade DBs."""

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

    def test_a_folder_outside_git_still_sees_an_edit(self):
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

    def test_per_trace_and_page_wide_hint_caps_eviction_and_ingested_at(self):
        repo = self.make_repo("sharedpage", {"src/form.jsx": "export const f = 1;\n"})
        # 4 traces on the same route with 25 behavior hints each (100 <= MAX_PAGE_TRACE_HINTS 120): none evicted
        ids = []
        for idx in range(4):
            res = trace_memory.save_trace(
                self.con,
                {
                    "title": f"Shared route trace {idx}",
                    "summary": f"Behavior notes batch {idx}",
                    "routes": ["/shared"],
                    "files": [{"repo": str(repo), "src": "src/form.jsx"}],
                    "hints": [
                        {"page": "/shared", "kind": "behavior", "text": f"Batch {idx} behavior {j}"} for j in range(25)
                    ],
                },
                ts=f"2026-01-10T00:0{idx}:00Z",
            )
            self.assertTrue(res["stored"])
            self.assertNotIn("evicted", res)
            ids.append(res["id"])
        self.assertEqual(
            self.con.execute("SELECT count(*) FROM trace_hints WHERE trace_id=?", (ids[0],)).fetchone()[0], 25
        )
        # 5th trace pushes total to 125 > 120 -> evicts 5 oldest hints and reports evicted count
        res5 = trace_memory.save_trace(
            self.con,
            {
                "title": "Shared route trace 4",
                "summary": "Behavior notes batch 4",
                "routes": ["/shared"],
                "files": [{"repo": str(repo), "src": "src/form.jsx"}],
                "hints": [{"page": "/shared", "kind": "behavior", "text": f"Batch 4 behavior {j}"} for j in range(25)],
            },
            ts="2026-01-10T00:04:00Z",
        )
        self.assertEqual(res5.get("evicted"), 5)
        self.assertEqual(
            self.con.execute("SELECT count(*) FROM trace_hints WHERE page='/shared' AND kind='behavior'").fetchone()[0],
            core.MAX_PAGE_TRACE_HINTS,
        )

        # traced_at (passed ts) vs ingested_at (wall clock) in JSON and text output
        listed_json = json.loads(trace_memory.list_traces(self.con, "/shared", as_json=True))
        self.assertEqual(listed_json[0]["traced_at"], "2026-01-10T00:04:00Z")
        ing_ts = listed_json[0]["ingested_at"]
        self.assertTrue(ing_ts and ing_ts != "2026-01-10T00:04:00Z")
        listed_text = trace_memory.list_traces(self.con, "/shared")
        self.assertIn(f"(ingested {ing_ts[:10]})", listed_text)

        # Pre-upgrade DB missing ingested_at column: read-only stays safe and connect() adds it cleanly
        self.con.executescript(
            "CREATE TABLE trace_knowledge_old (id INTEGER PRIMARY KEY, topic_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL, "
            "summary TEXT NOT NULL, routes TEXT NOT NULL, flow TEXT, consumers TEXT, repos TEXT NOT NULL, files TEXT NOT NULL, "
            "source_kind TEXT NOT NULL, source_ref TEXT, ts TEXT NOT NULL);"
            "INSERT INTO trace_knowledge_old SELECT id, topic_key, title, summary, routes, flow, consumers, repos, files, "
            "source_kind, source_ref, ts FROM trace_knowledge;"
            "DROP TRIGGER IF EXISTS trace_ai; DROP TRIGGER IF EXISTS trace_ad; DROP TRIGGER IF EXISTS trace_au;"
            "DROP TABLE trace_knowledge;"
            "ALTER TABLE trace_knowledge_old RENAME TO trace_knowledge;"
            "DELETE FROM meta WHERE key='schema_sig';"
        )
        self.con.close()
        ro = core.connect_ro()
        self.assertIsNotNone(ro)
        try:
            old_items = json.loads(trace_memory.list_traces(ro, "/shared", as_json=True))
            self.assertEqual(old_items[0]["ingested_at"], "2026-01-10T00:04:00Z")
            self.assertNotIn("(ingested ", trace_memory.list_traces(ro, "/shared"))
        finally:
            ro.close()
        self.con = core.connect()
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(trace_knowledge)")}
        self.assertIn("ingested_at", cols)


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

    def test_plan_component_profile_ingests_mechanics_preconditions_compatibility_and_files(self):
        repo = self.make_repo("profapp")
        plan = self.make_plan(
            repo,
            compatibility=[{"route": "/zones/new", "text": "Device firmware >= 5.0 required for speed push"}],
            components=[
                {
                    "component": "QuickCommandDialog",
                    "route": "/zones/new",
                    "files": [{"repo": str(repo), "src": "src/zones/ZoneList.tsx"}],
                    "mechanics": [
                        "Picking a target auto-fires dry-run validation; ineligible items are silently hidden"
                    ],
                    "preconditions": ["Target must have an assigned profile before sending commands"],
                    "compatibility": ["Requires supportsQuickCommands boolean (firmware >= 5.0)"],
                }
            ],
        )
        res = trace_memory.ingest_plan_trace(self.con, plan, core.now(), fallback_repos=[str(repo)])
        self.assertTrue(res["stored"])
        hints = [
            (h["page"], h["kind"], h["text"])
            for h in self.con.execute("SELECT page, kind, text FROM trace_hints").fetchall()
        ]
        self.assertIn(
            (
                "/zones/new",
                "behavior",
                "QuickCommandDialog: Picking a target auto-fires dry-run validation; ineligible items are silently hidden",
            ),
            hints,
        )
        self.assertIn(
            (
                "/zones/new",
                "precondition",
                "QuickCommandDialog: Target must have an assigned profile before sending commands",
            ),
            hints,
        )
        self.assertIn(
            (
                "/zones/new",
                "compatibility",
                "QuickCommandDialog: Requires supportsQuickCommands boolean (firmware >= 5.0)",
            ),
            hints,
        )
        self.assertIn(("/zones/new", "compatibility", "Device firmware >= 5.0 required for speed push"), hints)
        stored_files = json.loads(self.con.execute("SELECT files FROM trace_knowledge").fetchone()[0])
        self.assertIn("src/zones/ZoneList.tsx", {f["src"] for f in stored_files})
        card = cards.card(self.con, "/zones/new")
        self.assertIn("[behavior] QuickCommandDialog: Picking a target", card)
        self.assertIn("[compatibility] QuickCommandDialog: Requires supportsQuickCommands", card)

    def test_plan_ingest_records_trace_sentinel_and_uses_source_roots_fallback(self):
        ws = self.t / "roots_ws"
        ws.mkdir()
        sib = git_repo(
            ws / "inventory-svc", {"Models/Device.cs": "public class Device { public bool CanRun => true; }\n"}
        )
        self.config(sourcePaths=[], sourceRoots=[str(ws)])
        plan = {
            "kind": "plan",
            "title": "PROJ-88 Device gate",
            "tickets": [{"key": "PROJ-88", "summary": "Gate"}],
            "cases": [],
            "source_analysis": {
                "summary": "Checks capability getter in inventory-svc.",
                "files": ["Models/Device.cs"],
                "compatibility": [{"route": "/devices", "text": "Requires CanRun capability"}],
            },
        }
        d = self.rundir("tickets/PROJ-88-gate", plan=plan)
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d)), 1)
        st = ingest.plan_trace_status(run_folder.plan(d))
        self.assertEqual(st["state"], "stored")
        self.assertIn("stored #", st["detail"])
        self.assertIn("1 hints, 1 files", st["detail"])
        self.assertIn(" at ", st["detail"])
        stored = json.loads(self.con.execute("SELECT files FROM trace_knowledge").fetchone()[0])
        self.assertEqual(stored[0]["repo"], os.path.realpath(sib))

        # Evictions from page-wide cap are recorded on plan.json.ingested and surfaced in plan_trace_status
        for idx in range(4):
            trace_memory.save_trace(
                self.con,
                {
                    "title": f"Older devices batch {idx}",
                    "summary": f"Devices batch {idx}",
                    "routes": ["/devices"],
                    "files": [{"repo": str(sib), "src": "Models/Device.cs"}],
                    "hints": [
                        {"page": "/devices", "kind": "compatibility", "text": f"Older compat {idx}-{j}"}
                        for j in range(30)
                    ],
                },
                ts=f"2026-01-01T00:0{idx}:00Z",
            )
        ev_plan = {
            **plan,
            "title": "PROJ-90 Evict test",
            "tickets": [{"key": "PROJ-90", "summary": "Evict"}],
            "source_analysis": {
                "summary": "Adds 3 more compatibility hints on /devices.",
                "files": ["Models/Device.cs"],
                "compatibility": [{"route": "/devices", "text": f"New compat {j}"} for j in range(3)],
            },
        }
        d_ev = self.rundir("tickets/PROJ-90-evict", plan=ev_plan)
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d_ev)), 1)
        st_ev = ingest.plan_trace_status(run_folder.plan(d_ev))
        self.assertEqual(st_ev["state"], "stored")
        self.assertIn("evicted 3 older hints", st_ev["detail"])

        # Editing plan.json directly (simulating Bash/Python script write) flags pending status
        plan["source_analysis"]["summary"] = "Updated summary outside Write tool."
        run_folder.plan(d).write_text(json.dumps(plan))
        self.assertEqual(ingest.plan_trace_status(run_folder.plan(d))["state"], "pending")

        # Unanchored files record skipped reason and surface through skipped_trace
        bad = {
            **plan,
            "source_analysis": {"summary": "Missing file", "files": ["does/not/exist.cs"]},
        }
        d2 = self.rundir("tickets/PROJ-89-missing", plan=bad)
        ingest.ingest_pending(self.home, only=run_folder.plan(d2))
        self.assertEqual(ingest.skipped_trace(run_folder.plan(d2)), "no valid source files anchored")

    def test_a_dirty_repo_trace_skip_is_shown_and_kept_once_the_repo_is_clean(self):
        """Roadmap 1.3.4: the skip was swallowed and the sentinel blocked every retry. The hook now says it, and the
        next ingest after the repo is clean at the commit the plan read keeps the trace, without asking the plan's
        questions twice or applying its memory corrections again (a repo that moved drops it: test_edge_audit_ingest)."""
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
        git(repo, "checkout", "-q", "--", "api/zones.js")  # this test's own scratch repo, clean at the same commit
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
        self.assertIn("2 hints", out)
        rc, out_f, _ = cli("traces", "/form.html")
        self.assertEqual(rc, 0)
        self.assertIn("Speed zone workflow", out_f)
        rc, out_j, _ = cli("traces", "--json")
        self.assertEqual(rc, 0)
        items = json.loads(out_j)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["freshness"], "fresh")
        self.assertEqual(items[0]["hint_counts"], {"navigation": 1, "precondition": 1})

        # qa-mem forget trace <id>
        rc, out, err = cli("forget", "trace", f"#{tid}")
        self.assertEqual(rc, 0, err)
        self.assertIn(f"forgot trace #{tid}", out)
        self.assertEqual(cli("forget", "trace", str(tid))[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0], 0)

    def test_card_trust_isolation_caps_aliasing_and_dedup(self):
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
                    {"page": "/form", "kind": "behavior", "text": "Auto-runs dry-run validation on target pick"},
                    {"page": "/form", "kind": "compatibility", "text": "Requires firmware >= 5.0 capability flag"},
                    {"page": "/form", "kind": "navigation", "text": "Seventh hint line"},
                    {"page": "/form", "kind": "navigation", "text": "Eighth hint line"},
                    {"page": "/form", "kind": "navigation", "text": "Ninth hint line exceeds 8-line cap"},
                    {"page": "/form", "kind": "navigation", "text": "Tenth hint line exceeds 8-line cap"},
                    # consumer hints must NOT appear on card
                    {"page": "/form", "kind": "consumer", "text": "Consumer hint must stay off card"},
                    {"page": "*", "kind": "compatibility", "text": "Global controller firmware >= 5.0 gate"},
                ],
            },
        )
        self.assertTrue(res["stored"])

        # Shell route resolves module page's trace hints via codemap.code_group
        card = cards.card(self.con, "/app/form", focus="controller firmware")
        self.assertIn("FROM TRACE (static source hints, not requirements; confirm in the live browser):", card)
        trace_sec = card.split("FROM TRACE", 1)[1].split("\n\n")[0]
        trace_lines = [ln for ln in trace_sec.splitlines()[1:] if ln.startswith("- [")]
        self.assertLessEqual(len(trace_lines), trace_memory.CARD_MAX_LINES)
        self.assertLessEqual(
            len(trace_memory.CARD_HEADER) + sum(len(x) + 1 for x in trace_lines), trace_memory.CARD_MAX_CHARS
        )
        self.assertIn("[precondition, role:admin] Hidden when SPEED_ZONES flag is off", trace_sec)
        self.assertIn("[behavior] Auto-runs dry-run validation on target pick", trace_sec)
        self.assertIn("[compatibility] Requires firmware >= 5.0 capability flag", trace_sec)
        self.assertIn("[compatibility] Global controller firmware >= 5.0 gate", trace_sec)
        self.assertNotIn("Consumer hint must stay off card", card)
        self.assertNotIn("Tenth hint line", card)
        # Deduped against runtime FACTS on /form
        form_card = cards.card(self.con, "/form")
        form_trace = form_card.split("FROM TRACE", 1)[1].split("KNOWN BUGS")[0]
        self.assertNotIn("Requires editor role to create speed zones", form_trace)
        # NoGraph & trust-boundary checks
        for forbidden in ("CLIENT/SERVER", "CROSS-PAGE", "RELATED PAGES", "qa-mem impact"):
            self.assertNotIn(forbidden, form_card)
        for runtime_sec in ("UNVISITED STATES", "LEADS TO", "DECISIONS", "UNTESTED TARGETS"):
            self.assertNotIn(runtime_sec, form_card)

        # bug_match ignores trace consumers, 600-char cap holds on long hints, and unvisited NO CARD route still
        # receives FROM TRACE hints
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

        bundle = trace.trace_context(self.proj, query="speed zone /form.html", repos=[str(repo)])
        self.assertEqual([x["title"] for x in bundle["memory"]["prior_traces"]], ["Speed zone creation"])

        # memory.search includes [trace:<kind>] and respects -exclude (its '*': FreshnessReaders)
        hit = memory.search(self.con, "Traffic Zones")
        self.assertIn("/form.html [trace:navigation] Traffic -> Speed Zones -> Create", hit)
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

    def test_traces_flag_a_branch_switch_without_spawning_git(self):  # card and search: FreshnessReaders
        repo = self.make_repo()
        res = trace_memory.save_trace(self.con, self.sample_payload(repo))
        git(repo, "checkout", "-q", "-b", "feature")
        with mock.patch("subprocess.run", side_effect=AssertionError("git spawned")), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("git spawned")):  # fmt: skip
            listed = json.loads(trace_memory.list_traces(self.con, as_json=True))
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

    def test_a_newer_trace_takes_an_older_traces_hint_and_keeps_its_role(self):
        repo = self.make_repo()
        a = trace_memory.save_trace(self.con, self.sample_payload(repo))["id"]
        hint = {"page": "/form.html", "kind": "precondition", "text": "Requires editor role and SPEED_ZONES flag"}
        b = trace_memory.save_trace(self.con, self.sample_payload(repo, title="Zone list", routes=["/zones"],
                                                                  hints=[hint]))["id"]  # fmt: skip
        self.assertNotEqual(a, b)
        row = self.con.execute("SELECT trace_id, role FROM trace_hints WHERE text=?", (hint["text"],)).fetchone()
        self.assertEqual((row["trace_id"], row["role"]), (b, "editor"))  # the newer one's, its role not blanked
        trace_memory.forget_trace(self.con, a)  # the older trace goes: the newer one's hint stays (edge-case audit)
        self.assertIsNotNone(self.con.execute("SELECT 1 FROM trace_hints WHERE text=?", (hint["text"],)).fetchone())


class FreshnessLadder(MemBase):
    """trace_memory.freshness_of, the one ladder, for a whole trace (check_freshness) and for one location's files."""

    make_repo = TraceMemoryCore.make_repo
    sample_payload = TraceMemoryCore.sample_payload

    # (files changed, expired, HEAD moved, repo missing) -> the freshness of the trace (files A and B) and of a location
    # confirmed from A alone. Another branch is no rung of it: each reader decides (FreshnessReaders).
    LADDER = (
        ("", False, False, False, "fresh", "fresh"),
        ("", False, True, False, "fresh", "fresh"),  # a moved HEAD alone: the files decide
        ("", True, False, False, "aging", "aging"),
        ("", True, True, False, "stale", "stale"),
        ("B", False, False, False, "changed", "fresh"),
        ("B", True, False, False, "changed", "aging"),
        ("A", False, False, False, "changed", "stale"),
        ("AB", False, False, False, "stale", "stale"),
        ("", False, False, True, "unverified", "unverified"),
        ("A", True, True, True, "unverified", "unverified"),
    )

    def test_the_freshness_ladder_of_a_trace_and_of_a_location(self):
        repo = self.make_repo()
        tid = trace_memory.save_trace(self.con, self.sample_payload(repo))["id"]
        row = self.con.execute("SELECT * FROM trace_knowledge WHERE id=?", (tid,)).fetchone()
        real = os.path.realpath(repo)
        stored = json.loads(row["repos"])[real]
        files = {"A": "src/SpeedZoneForm.jsx", "B": "routes/zones.js"}
        original = {k: (repo / f).read_text() for k, f in files.items()}
        later = datetime.now(UTC) + timedelta(days=core.TRACE_TTL_DAYS + 1)
        for edited, expired, moved, missing, of_trace, of_location in self.LADDER:
            with self.subTest(edited=edited, expired=expired, head_moved=moved, repo_missing=missing):
                for k, f in files.items():
                    (repo / f).write_text(original[k] + ("// edited\n" if k in edited else ""))
                head = "deadbee" if moved else stored["head"]
                live = {real: {"exists": not missing, "branch": stored["branch"], "head": head}}
                st = trace_memory.check_freshness(row, live, later if expired else None)
                changed = sorted(f for k, f in files.items() if missing or k in edited)
                self.assertEqual((st["freshness"], sorted(st["changed_files"])), (of_trace, changed))
                location = trace_memory.freshness_of([files["A"]], st)
                self.assertEqual(location, (of_location, [files["A"]] if files["A"] in changed else []))


class FreshnessReaders(MemBase):
    """What each reader does with a trace's freshness (trace_memory.READERS), one test per reader over every state:
    the page card hides what it cannot trust and stars the rest, search shows every hit and stars any not fresh;
    neither spawns git. prep and trace-context pass it on: test_trace_locations. The ladder: FreshnessLadder."""

    FILES = ("src/Form.jsx", "src/Service.js", "src/Model.js")
    STATES = {  # state of a trace on 3 files -> (page card, search)
        "fresh": ("shown", "shown"),
        "other branch": ("starred", "starred"),
        "aging": ("starred", "starred"),
        "changed, 1 of 3": ("starred", "starred"),
        "changed, 2 of 3": ("hidden", "starred"),
        "stale": ("hidden", "starred"),
        "unverified": ("hidden", "starred"),
    }

    def setUp(self):
        super().setUp()
        self.repo = TraceCLIAndRetrieval.make_repo(self, "readers")
        self.tid = trace_memory.save_trace(
            self.con,
            {
                "title": "Speed form",
                "summary": "Saves speed limits",
                "routes": ["/form"],
                "files": [{"repo": str(self.repo), "src": f} for f in self.FILES],
                "hints": [{"page": "/form", "kind": "navigation", "text": "Open Traffic -> Speed Zones -> Create"}],
            },
        )["id"]

    @contextlib.contextmanager
    def state(self, name):
        repo, gone = self.repo, self.t / "readers-gone"
        for f in self.FILES[: {"changed, 1 of 3": 1, "changed, 2 of 3": 2, "stale": 3}.get(name, 0)]:
            (repo / f).write_text("// edited\n")
        if name == "other branch":
            git(repo, "checkout", "-qb", "other")
        ts = self.con.execute("SELECT ts FROM trace_knowledge WHERE id=?", (self.tid,)).fetchone()[0]
        if name == "aging":
            with self.con:
                self.con.execute("UPDATE trace_knowledge SET ts='2020-01-01T00:00:00Z' WHERE id=?", (self.tid,))
        if name == "unverified":
            os.rename(repo, gone)
        try:
            yield
        finally:
            if name == "unverified":
                os.rename(gone, repo)
            with self.con:
                self.con.execute("UPDATE trace_knowledge SET ts=? WHERE id=?", (ts, self.tid))
            git(repo, "checkout", "-q", "--", ".")
            if name == "other branch":
                git(repo, "checkout", "-q", "-")
                git(repo, "branch", "-qD", "other")

    def read(self, reader):
        with mock.patch("subprocess.run", side_effect=AssertionError("git spawned")), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("git spawned")):  # fmt: skip
            lines = reader()
        stars = {x.endswith(" *") for x in lines}
        return {frozenset(): "hidden", frozenset({True}): "starred", frozenset({False}): "shown"}.get(
            frozenset(stars), f"mixed: {lines}"
        )

    def test_the_page_card_hides_what_it_cannot_trust_and_stars_the_rest(self):
        for name, (card, _) in self.STATES.items():
            with self.subTest(name), self.state(name):
                self.assertEqual(self.read(lambda: trace_memory.card_trace_block(self.con, "/form")[1:]), card)

    def test_search_shows_every_trace_and_stars_one_not_fresh(self):
        for name, (_, search) in self.STATES.items():
            with self.subTest(name), self.state(name):
                found = lambda: trace_memory.search_traces(self.con, ["traffic"], [], ["traffic"], [])
                self.assertEqual(self.read(found), search)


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

    def test_named_repos_dedups_fallbacks_and_save_trace_bookkeeping(self):
        """#87, #88, #90(3): deduplicated fallbacks, evicted trace returns stored=False, per-page consumer hint
        invalidation, first-listed hint cap with stored count, and reftable HEAD fallback."""
        repo = self.make_repo()
        real_repo = os.path.realpath(repo)
        # #87: duplicate fallback entries still resolve cleanly
        self.assertEqual(
            trace_memory._named_repos(["src/SpeedZoneForm.jsx"], [str(repo), str(repo)]),
            [real_repo],
        )

        # #88(2): invalidate_consumer filters consumer hints by page
        consumers = [
            {"area": "SpeedZoneForm", "component": "SpeedZoneForm", "route": "/zones/new", "relationship": "Create"},
            {"area": "SpeedZoneForm", "component": "SpeedZoneForm", "route": "/zones/:id/edit", "relationship": "Edit"},
        ]
        hints = [
            {"page": "/zones/new", "kind": "consumer", "text": "SpeedZoneForm: Create"},
            {"page": "/zones/:id/edit", "kind": "consumer", "text": "SpeedZoneForm: Edit"},
        ]
        tid = trace_memory.save_trace(
            self.con,
            self.sample_payload(
                repo, title="Shared form", routes=["/zones/new", "/zones/:id/edit"], consumers=consumers, hints=hints
            ),
        )["id"]
        self.assertEqual(trace_memory.invalidate_consumer(self.con, tid, route="/zones/new"), 1)
        left_hints = [
            (r[0], r[1])
            for r in self.con.execute("SELECT page, text FROM trace_hints WHERE trace_id=?", (tid,)).fetchall()
        ]
        self.assertEqual(left_hints, [("/zones/:id/edit", "SpeedZoneForm: Edit")])

        # #88(3): reported hint count matches stored rows and cap keeps first-listed hints
        many = [{"page": "/zones", "kind": "behavior", "text": f"Rule {i}"} for i in range(40)] + [
            {"page": "/zones", "kind": "behavior", "text": "Rule 0"}
        ]
        res_many = trace_memory.save_trace(
            self.con, self.sample_payload(repo, title="Many hints", routes=["/zones"], hints=many)
        )
        self.assertEqual(res_many["hints"], core.MAX_TRACE_HINTS)
        kept = [
            r[0]
            for r in self.con.execute(
                "SELECT text FROM trace_hints WHERE trace_id=? ORDER BY id ASC", (res_many["id"],)
            ).fetchall()
        ]
        self.assertEqual(kept[0], "Rule 0")
        self.assertEqual(kept[-1], f"Rule {core.MAX_TRACE_HINTS - 1}")

        # #88(1): save_trace reports stored=False when new trace is immediately evicted by MAX_TRACES
        for i in range(core.MAX_TRACES):
            trace_memory.save_trace(
                self.con,
                self.sample_payload(
                    repo,
                    title=f"Fresh {i}",
                    routes=["/zones"],
                    hints=[{"page": "/zones", "kind": "behavior", "text": "Shared hint"}],
                ),
                ts="2026-12-08T10:00:00Z",
            )
        old_res = trace_memory.save_trace(
            self.con,
            self.sample_payload(
                repo,
                title="Ancient trace",
                routes=["/zones"],
                hints=[{"page": "/zones", "kind": "behavior", "text": "Shared hint"}],
            ),
            source_kind="plan",
            ts="2026-12-01T10:00:00Z",
        )
        self.assertFalse(old_res["stored"])
        # Shared hint on newer trace must not have been stolen/deleted
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints WHERE text='Shared hint'").fetchone()[0], 1)

        # #90(3): reftable dummy HEAD (`ref: refs/heads/.invalid`) falls back to git rev-parse
        fake_reftable = self.t / "reftable-repo"
        (fake_reftable / ".git").mkdir(parents=True)
        (fake_reftable / ".git/HEAD").write_text("ref: refs/heads/.invalid\n")
        fake_sha = "a" * 40

        def fake_git(r, *args, **kwargs):
            if args == ("rev-parse", "--abbrev-ref", "HEAD"):
                return "main\n"
            if args == ("rev-parse", "HEAD"):
                return fake_sha + "\n"
            return None

        with mock.patch.object(core, "git", side_effect=fake_git):
            meta = trace_memory.live_repo_meta([str(fake_reftable)])
        self.assertEqual(meta[str(fake_reftable)], {"exists": True, "branch": "main", "head": fake_sha})


class PlaceThroughLinks(MemBase):
    """#195: an absolute path is cut as the operating system reads it: a `..` that steps back out of a link is never
    undone by its text alone."""

    def test_a_dotdot_after_a_link_is_never_placed_in_the_folder_it_is_written_under(self):
        w = self.t / "W"
        for name in ("app", "ui"):
            (w / name / "src").mkdir(parents=True)
            (w / name / "src/x.ts").write_text(f"export const where = '{name}';\n")
        (w / "app/link").symlink_to(w / "ui/src")
        fallbacks = [os.path.realpath(w / "app"), os.path.realpath(w / "ui")]
        roots = source_files.forbidden_roots()
        placed = trace_memory._place(str(w / "app/link/../src/x.ts"), fallbacks, roots)
        self.assertIn(placed, {("", ""), (os.path.realpath(w / "ui"), "src/x.ts")})
        # a `..` out of a real folder is the folder above it, as written
        self.assertEqual(
            trace_memory._place(str(w / "app/src/../src/x.ts"), fallbacks, roots),
            (os.path.realpath(w / "app"), "src/x.ts"),
        )
