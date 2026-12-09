"""The edge-case audit's ingest findings (F11): a plan's memory corrections are applied once, a held trace is never
anchored against a repo that moved, every repo of a trace is checked for a dirty tree, a dropped location takes its
hints and routes along, hints are capped per page and kind, and the SubagentStop hook finds qa-out from a run folder."""

import json
import os
import subprocess
from pathlib import Path

import test_trace_memory

from support import ROOT, MemBase, core, git, git_repo, run

from qa_sdet import cli, ingest, plugin_log, run_folder, trace_memory


class CorrectionsOnce(MemBase):
    def test_a_later_edit_of_the_plan_never_stales_a_fact_again(self):
        ingest.ingest(
            self.con, run(route="/zones", facts=[{"kind": "rule", "text": "A"}, {"kind": "rule", "text": "B"}])
        )
        a, b = (r[0] for r in self.con.execute("SELECT id FROM facts ORDER BY id"))
        fix = lambda fid: {"text": f"fact {fid} moved", "fact_id": fid}
        plan = {"kind": "plan", "tickets": [{"key": "PROJ-1"}], "source_analysis": {"memory_corrections": [fix(a)]}}
        d = self.rundir("tickets/PROJ-1-x", plan=plan)
        stale = lambda: dict(self.con.execute("SELECT id, stale FROM facts").fetchall())
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d)), 1)
        self.assertEqual(stale(), {a: 1, b: 0})
        with self.con:
            self.con.execute("UPDATE facts SET stale=0 WHERE id=?", (a,))  # a run saw it again
        run_folder.plan(d).write_text(json.dumps({**plan, "questions": ["Q1 [LOW] Units?"]}))  # Stage 3 edits it
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d)), 1)
        self.assertEqual(stale(), {a: 0, b: 0})
        plan["source_analysis"]["memory_corrections"].append(fix(b))  # a new correction is still applied
        run_folder.plan(d).write_text(json.dumps(plan))
        self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d)), 1)
        self.assertEqual(stale(), {a: 0, b: 1})


class HeldTrace(MemBase):
    make_repo = test_trace_memory.PlanIngestAndLifecycle.make_repo
    make_plan = test_trace_memory.PlanIngestAndLifecycle.make_plan

    def held(self, name):
        repo = self.make_repo(name)
        self.config(sourcePaths=[str(repo)])
        (repo / "api/zones.js").write_text("// work in progress\n")
        d = self.rundir(f"tickets/PROJ-45-{name}", plan=self.make_plan(repo))
        self.assertEqual(ingest.ingest_pending(self.home), 1)
        self.assertTrue(ingest.held_trace(run_folder.plan(d)).startswith("dirty repo:"))
        return repo, d

    def traces(self):
        return self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0]

    def test_a_held_trace_is_dropped_once_its_repo_moved_to_another_commit(self):
        repo, d = self.held("moved")
        git(repo, "commit", "-qam", "later work")  # clean now, at another commit than the plan read
        self.assertEqual(ingest.ingest_pending(self.home), 1)
        self.assertEqual((self.traces(), ingest.held_trace(run_folder.plan(d))), (0, ""))
        self.assertEqual(ingest.ingest_pending(self.home), 0)  # given up: never retried

    def test_a_held_trace_is_kept_once_its_repo_is_clean_at_the_same_commit(self):
        repo, _ = self.held("same")
        git(repo, "checkout", "-q", "--", "api/zones.js")  # a scratch repo of this test
        self.assertEqual(ingest.ingest_pending(self.home), 1)
        self.assertEqual(self.traces(), 1)

    def test_held_trace_cooldown_skips_repeat_retries_until_expiry_clean_or_explicit(self):
        import time
        from unittest import mock

        repo, d = self.held("cool")
        plan_path = run_folder.plan(d)
        # First retry while still dirty records the cooldown stamp
        self.assertEqual(ingest.ingest_pending(self.home), 1)
        # Subsequent hook calls inside cooldown skip without touching the DB or running git status
        with mock.patch.object(core, "connect", side_effect=AssertionError("DB opened during cooldown")):
            self.assertEqual(ingest.pending(self.home), [])
            self.assertEqual(ingest.ingest_pending(self.home), 0)
        # Explicit only= or held_cooldown=0 still retries immediately
        self.assertEqual(ingest.ingest_pending(self.home, only=plan_path), 1)
        self.assertEqual(ingest.ingest_pending(self.home, held_cooldown=0), 1)
        # Once cooldown elapses, pending() retries automatically
        future = time.time() + ingest.HELD_RETRY_SECONDS + 5
        with mock.patch.object(time, "time", return_value=future):
            self.assertEqual([p.file for p in ingest.pending(self.home)], [plan_path])
        # Cleaning the repo via git bypasses cooldown immediately and stores the trace
        git(repo, "checkout", "-q", "--", "api/zones.js")
        self.assertEqual(ingest.ingest_pending(self.home), 1)
        self.assertEqual(self.traces(), 1)

    def test_ingest_plan_skips_discover_repos_with_explicit_repos_and_caches_batch(self):
        from unittest import mock

        from qa_sdet import backend_trace

        ws = self.t / "ws_roots"
        repo = self.make_repo("rootcache")
        ws_repo = ws / "app"
        git_repo(ws_repo, {"src/a.ts": "export const a = 1;\n", "src/b.ts": "export const b = 2;\n"})
        self.config(sourceRoots=[str(ws)])

        # Explicit repo on every tracked file -> discover_repos is never called
        d_explicit = self.rundir("tickets/PROJ-50-explicit", plan=self.make_plan(repo, components=[]))
        with mock.patch.object(backend_trace, "discover_repos", wraps=backend_trace.discover_repos) as spy:
            self.assertEqual(ingest.ingest_pending(self.home, only=run_folder.plan(d_explicit)), 1)
        self.assertEqual(spy.call_count, 0)

        # Two plans with relative paths (no explicit repo) in one batch -> discover_repos runs once
        for idx, rel in ((51, "src/a.ts"), (52, "src/b.ts")):
            p = {
                "kind": "plan",
                "tickets": [{"key": f"PROJ-{idx}", "summary": f"Item {idx}"}],
                "source_analysis": {"summary": f"Summary {idx}", "files": [rel]},
            }
            self.rundir(f"tickets/PROJ-{idx}-rel", plan=p)
        with mock.patch.object(backend_trace, "discover_repos", wraps=backend_trace.discover_repos) as spy:
            self.assertEqual(ingest.ingest_pending(self.home), 2)
        self.assertEqual(spy.call_count, 1)


class TraceFiles(MemBase):
    def test_a_dirty_repo_past_the_file_cap_still_holds_the_trace(self):
        a = git_repo(self.t / "a", {f"src/f{i}.js": f"export const f{i} = {i};\n" for i in range(35)})
        b = git_repo(self.t / "b", {"src/b.js": "export const b = 1;\n"})
        (b / "src/b.js").write_text("export const b = 2;\n")
        raw = [{"repo": str(a), "src": f"src/f{i}.js"} for i in range(35)] + [{"repo": str(b), "src": "src/b.js"}]
        self.assertEqual(trace_memory._anchor_files(raw), ([], {}, f"dirty repo: {os.path.realpath(b)}"))

    def test_a_plan_whose_files_are_its_impact_maps_alone_is_kept(self):
        repo = test_trace_memory.PlanIngestAndLifecycle.make_repo(self, "impactonly")
        files = [{"repo": str(repo), "src": "src/zones/ZoneList.tsx"}]
        plan = {
            "kind": "plan",
            "tickets": [{"key": "PROJ-1"}],
            "source_analysis": {"summary": "The list reads the limit."},
            "impact_map": [{"area": "Zone list", "route": "/zones", "evidence": "Source-verified", "files": files}],
        }
        self.assertTrue(trace_memory.ingest_plan_trace(self.con, plan, core.now())["stored"])


class TraceHints(MemBase):
    make_repo = test_trace_memory.TraceMemoryCore.make_repo

    def save(self, repo, title, hints, **extra):
        payload = {
            "title": title,
            "summary": f"{title} summary",
            "routes": ["/zones"],
            "files": [{"repo": str(repo), "src": "src/SpeedZoneForm.jsx"}],
            "hints": hints,
            **extra,
        }
        return trace_memory.save_trace(self.con, payload)["id"]

    def hints(self, *where):
        sql = "SELECT trace_id, page, kind, text FROM trace_hints" + (f" WHERE {where[0]}" if where else "")
        return [tuple(r) for r in self.con.execute(sql + " ORDER BY id", where[1:]).fetchall()]

    def test_a_dropped_location_takes_its_hint_and_its_route_along(self):
        repo = self.make_repo()
        consumers = [
            {"area": "Zone list", "route": "/zones", "relationship": "Renders the badge"},
            {"area": "Badge", "component": "SpeedBadge", "route": "/form.html", "relationship": "Shows the limit"},
        ]
        hints = [
            {"page": "/zones", "kind": "consumer", "text": "Zone list: Renders the badge"},
            {"page": "/form.html", "kind": "consumer", "text": "Badge: Shows the limit"},
        ]
        tid = self.save(repo, "Badge", hints, consumers=consumers, routes=["/zones", "/form.html"])
        with self.con:
            self.assertEqual(trace_memory.invalidate_consumer(self.con, tid, location="SpeedBadge"), 1)
        self.assertEqual(self.hints(), [(tid, "/zones", "consumer", "Zone list: Renders the badge")])
        routes = self.con.execute("SELECT routes FROM trace_knowledge WHERE id=?", (tid,)).fetchone()[0]
        self.assertEqual(json.loads(routes), ["/zones"])

    def test_a_hint_two_traces_share_is_the_newest_ones_and_outlives_the_older(self):
        repo = self.make_repo()
        nav = [{"page": "/zones", "kind": "navigation", "text": "Settings -> Zones"}]
        old = self.save(repo, "Old", nav)
        new = self.save(repo, "New", nav)
        self.assertEqual([h[0] for h in self.hints()], [new])
        trace_memory.forget_trace(self.con, old)
        self.assertEqual(self.hints(), [(new, "/zones", "navigation", "Settings -> Zones")])

    def test_many_hints_of_one_kind_never_push_out_another_kinds(self):
        repo = self.make_repo()
        self.save(repo, "Nav", [{"page": "/zones", "kind": "navigation", "text": "Settings -> Zones"}])
        many = [{"page": "/zones", "kind": "consumer", "text": f"Place {i}"} for i in range(core.MAX_TRACE_HINTS + 5)]
        self.save(repo, "Many", many)
        self.assertEqual(len(self.hints("kind=?", "navigation")), 1)
        self.assertEqual(len(self.hints("kind=?", "consumer")), core.MAX_TRACE_HINTS)


class HookFolders(MemBase):
    def test_a_qa_out_named_under_a_run_folder_is_the_run_folders_own(self):
        d = self.rundir("tickets/PROJ-1-x")
        self.assertEqual(cli._qa_outs([str(d / "qa-out")]), [os.path.realpath(self.proj / "qa-out")])

    def test_the_subagent_stop_hook_ingests_from_a_run_folder_with_no_project_dir(self):
        d = self.rundir(
            "tickets/PROJ-1-x", plan={"kind": "plan", "tickets": [{"key": "PROJ-1"}], "questions": ["Q1 Units?"]}
        )
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        cmd = hooks["SubagentStop"][0]["hooks"][0]["command"]
        env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT), "CLAUDE_PROJECT_DIR": ""}
        done = subprocess.run(["bash", "-c", cmd], cwd=d, env=env, input="{}", capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(Path(str(run_folder.plan(d)) + ".ingested").exists())

    def test_a_legacy_top_level_run_file_logs_its_run_folders_name(self):
        d = self.rundir("tickets/PROJ-1-x")
        for f in (d / "run-form.json", run_folder.run_file(d, "form")):
            ingest._log_feedback({"run_id": f.parent.name, "plugin_feedback": ["the tip failed"]}, f)
        runs = [e.get("run") for _, e in plugin_log.read_events(self.home)[0] if e.get("type") == "agent_note"]
        self.assertEqual(runs, ["PROJ-1-x", "PROJ-1-x"])
