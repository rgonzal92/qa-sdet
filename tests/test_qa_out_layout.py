"""One output folder per project: <project>/qa-out holds every run (tickets and text plans at its top, explore runs in
runs/), the code maps (init/), the run marker, INBOX.md and the plugin log, and is listed in the repo's info/exclude.
The helpers (core.qa_out_of, ensure_qa_out, is_run_dir, project_of), and every writer end to end."""

import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base, core

from qa_sdet import ops, run_folder


class QaOut(Base):
    """core.qa_out_of, ensure_qa_out, is_run_dir and project_of."""

    def test_the_nearest_qa_out_at_or_above_a_path_else_the_folders_own(self):
        out = Path(os.path.realpath(self.proj)) / "qa-out"
        for p in (self.proj, out, out / "PROJ-1", out / "runs/r/evidence/a.png", out / "init"):
            with self.subTest(p=p):
                self.assertEqual(core.qa_out_of(p), out)
        self.assertFalse(out.exists())  # found, not made
        link = self.t / "via-link"
        link.symlink_to(self.proj)
        self.assertEqual(core.qa_out_of(link), out)
        self.assertEqual(core.qa_out_of(out / "x/qa-out/y"), out / "x/qa-out")  # the nearest one
        self.assertEqual(core.qa_out_of(self.proj / "src"), out.parent / "src/qa-out")

    def test_ensure_makes_it_once_owner_only_and_git_excluded(self):
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        out = core.ensure_qa_out(self.proj)
        self.assertEqual(out, Path(os.path.realpath(self.proj)) / "qa-out")
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
        self.assertIn("qa-out/", (self.proj / ".git/info/exclude").read_text().splitlines())
        self.assertEqual(core.ensure_qa_out(out / "PROJ-1"), out)  # made once, found from inside

    def test_ensure_refuses_a_link_or_a_file_in_its_place(self):
        elsewhere = self.t / "elsewhere"
        elsewhere.mkdir()
        (self.proj / "qa-out").symlink_to(elsewhere)
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.ensure_qa_out(self.proj)
        (self.proj / "qa-out").unlink()
        (self.proj / "qa-out").write_text("x")
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.ensure_qa_out(self.proj)

    def test_ensure_refuses_to_overlap_the_data_folder(self):
        with (
            mock.patch.object(core, "DATA_DIR", self.proj / "qa-out" / "data"),
            self.assertRaisesRegex(core.BadInput, "data folder"),
        ):
            core.ensure_qa_out(self.proj)
        core.DATA_DIR.mkdir(parents=True)
        with self.assertRaisesRegex(core.BadInput, "data folder"):
            core.ensure_qa_out(core.DATA_DIR)
        self.assertFalse((core.DATA_DIR / "qa-out").exists())

    def test_ensure_tickets_makes_it_once_owner_only_in_a_git_excluded_qa_out(self):
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        tdir = core.ensure_tickets_dir(self.proj)
        self.assertEqual(tdir, Path(os.path.realpath(self.proj)) / "qa-out/tickets")
        for p in (tdir, tdir.parent):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700, p)
        self.assertIn("qa-out/", (self.proj / ".git/info/exclude").read_text().splitlines())
        self.assertEqual(core.ensure_tickets_dir(tdir / "PROJ-1"), tdir)  # made once, found from inside

    def test_ensure_tickets_refuses_a_link_or_a_file_in_its_place(self):
        out = core.ensure_qa_out(self.proj)
        elsewhere = self.t / "elsewhere"
        elsewhere.mkdir()
        (out / "tickets").symlink_to(elsewhere)
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.ensure_tickets_dir(self.proj)
        (out / "tickets").unlink()
        (out / "tickets").write_text("x")
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.ensure_tickets_dir(self.proj)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_ensure_archive_makes_it_once_owner_only_in_a_git_excluded_qa_out(self):
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        adir = core.ensure_archive_dir(self.proj)
        self.assertEqual(adir, Path(os.path.realpath(self.proj)) / "qa-out/archive")
        for p in (adir, adir.parent):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700, p)
        self.assertIn("qa-out/", (self.proj / ".git/info/exclude").read_text().splitlines())
        self.assertEqual(core.ensure_archive_dir(adir / "PROJ-1"), adir)  # made once, found from inside

    def test_ensure_archive_refuses_a_link_or_a_file_in_its_place(self):
        out = core.ensure_qa_out(self.proj)
        elsewhere = self.t / "elsewhere"
        elsewhere.mkdir()
        (out / "archive").symlink_to(elsewhere)
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.ensure_archive_dir(self.proj)
        (out / "archive").unlink()
        (out / "archive").write_text("x")
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.ensure_archive_dir(self.proj)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_ensure_says_why_it_cannot_make_it(self):
        (self.t / "file").write_text("x")
        with self.assertRaisesRegex(core.BadInput, "can't create"):
            core.ensure_qa_out(self.t / "file")

    def test_is_run_dir_takes_tickets_plans_and_explore_runs_not_runs_or_init(self):
        out = self.proj / "qa-out"
        yes = [out / "PROJ-1", out / "2026-11-30-plan-x", out / "runs/2026-12-01-form", out / "tickets/PROJ-1-speed"]
        no = [out, out / "runs", out / "init", out / "traces", self.proj / "PROJ-1", self.proj / "runs/r"]
        no += [out / "runs/r/evidence", out / "tickets", out / "tickets/PROJ-1/bugs", self.proj / "tickets/PROJ-1"]
        no += [out / "archive", out / "archive/PROJ-1", out / "archive/PROJ-1/bugs"]
        for p in yes + no:
            with self.subTest(p=p):
                self.assertEqual(core.is_run_dir(p), p in yes)

    def test_project_of_a_run_folder(self):
        proj = Path(os.path.realpath(self.proj))
        for run in (self.proj / "qa-out/PROJ-1", self.proj / "qa-out/runs/r", self.proj / "qa-out/tickets/PROJ-1"):
            with self.subTest(run=run):
                self.assertEqual(core.project_of(run), proj)
        for no in (
            self.proj / "qa-out/tickets",
            self.proj / "qa-out/archive",
            self.proj / "qa-out/archive/PROJ-1",
            self.proj / "qa-out/archive/PROJ-1/bugs",
            self.proj / "qa-out/init",
            self.proj / "qa-out/runs",
            self.proj / "qa-out/traces",
            self.proj / "qa-out",
        ):
            with self.subTest(no=no):
                self.assertIsNone(core.project_of(no))

    def test_the_index_and_plan_find_skip_runs_and_init(self):
        from qa_sdet import report, runstate

        out = self.proj / "qa-out"
        for sub in ("runs/2026-12-01-form", "init", "traces", "archive", "archive/PROJ-9", "PROJ-1", "tickets/PROJ-2"):
            run_folder.data(out / sub).mkdir(parents=True)
            run_folder.plan(out / sub).write_text(json.dumps({"kind": "ticket", "tickets": [{"key": "PROJ-1"}]}))
        os.utime(run_folder.plan(out / "PROJ-1"), (1, 1))  # older: tickets/'s comes first
        self.assertEqual([p.name for p in runstate.plan_folders(out)], ["PROJ-2", "PROJ-1"])
        index = report.render_index(out)
        self.assertIn("(PROJ-1/REPORT.md)", index)
        self.assertIn("(tickets/PROJ-2/REPORT.md)", index)
        (out / "tickets").rename(out / "real-tickets")
        (out / "tickets").symlink_to(out / "real-tickets")  # a linked tickets/ is never read
        self.assertEqual([p.name for p in runstate.plan_folders(out)], ["PROJ-1"])
        self.assertNotIn("PROJ-2", report.render_index(out))
        self.assertNotIn("(runs/", index)  # no row links into qa-out/runs, qa-out/init, qa-out/traces or qa-out/archive
        self.assertNotIn("(init/", index)
        self.assertNotIn("(traces/", index)
        self.assertNotIn("(archive/", index)
        self.assertNotIn("PROJ-9", index)


class Layout(Base):
    """The done-when: a ticket run, an explore run, a text plan, the inbox, an init scan, the plugin log and the hooks
    all write into the project's qa-out, which git ignores."""

    def qa(self, *argv, stdin=None):
        from support import cli

        code, out, err = cli(*argv, stdin=stdin)
        self.assertEqual(code, 0, (argv, out, err))
        return out

    def run_page(self, run, plan, route="/form", slug="form", status="COMPLETED", wrote=()):
        """A run through dispatch, an explorer's run file, the files it wrote (`wrote`, relative to the run) and
        leftovers, the report, the teardown."""
        run_folder.plan(run).write_text(json.dumps(plan))
        brief = json.loads(self.qa("dispatch", str(run), "--route", route))
        self.assertEqual(json.loads((self.home / ".active").read_text())["run_dir"], str(run))
        for rel in wrote:  # into the folders dispatch gave the explorer (a shell redirect makes no folder)
            self.assertTrue((run / rel).parent.is_dir(), rel)
            (run / rel).write_text("x")
        done = {"run_id": "r", "mode": plan["kind"], "target": route, "build": "1.0", "status": status, "summary": "s"}
        run_folder.run_file(run, brief["slug"]).write_text(json.dumps(done))
        for left in (
            run / "scratch/page.yml",
            run / ".playwright-cli/page-1.yml",
            self.proj / "qa-out/.playwright-cli/x.yml",
        ):
            left.parent.mkdir(parents=True, exist_ok=True)
            left.write_text("raw page text")
        self.qa("report", str(run))
        ops.prune(self.proj, run=run)  # teardown's step
        self.qa("marker", "stop", str(self.proj))

    def test_every_output_of_a_project_is_in_its_qa_out(self):
        from support import FIX, PLAN1

        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        trace = Path(self.qa("trace-out", str(self.proj), "--label", "speed-zones").strip())  # first: the runs after it
        trace.write_text("# Trace: speed zones\n")  # the skill's Write, with --save; prune and the index leave it be
        ticket = Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-1").strip())
        self.run_page(ticket, PLAN1)
        explore = Path(self.qa("rundir", str(self.proj), "--label", "explore-1page").strip())
        self.run_page(explore, {"kind": "explore", "title": "/form", "tickets": [], "cases": []})
        plan = Path(self.qa("rundir", str(self.proj), "--label", "x", "--prefix", "plan-").strip())
        run_folder.plan(plan).write_text(json.dumps({**PLAN1, "kind": "plan"}))
        self.qa("report", str(plan))
        self.qa("inbox", str(self.proj), "--stdin", stdin=json.dumps([{"key": "PROJ-1", "fields": {"summary": "s"}}]))
        scan = json.loads(self.qa("codemap-scan", str(FIX)))
        self.qa("plugin-log", "note", "--project", str(self.proj), "the report hides counts")
        self.qa("plugin-log", "export", "--project", str(self.proj))
        # a call the guard checks in every session (no run is live here: an acli write would be no QA work)
        denied = subprocess.run(
            [sys.executable, str(ROOT / "hooks/pretooluse.py")],
            input=json.dumps(
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "playwright-cli -s=qa cookie-list"},
                    "cwd": str(self.proj),
                }
            ),
            capture_output=True,
            text=True,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.proj)},
        )
        self.assertIn('"deny"', denied.stdout)
        for cwd in (self.proj, ticket):  # the SubagentStop hook, from the project and from inside a run folder
            hook = subprocess.run(
                ["sh", str(ROOT / "hooks/when-qa.sh"), sys.executable, str(ROOT / "bin/qa-mem"), "ingest"],
                cwd=cwd,
                input="{}",
                capture_output=True,
                text=True,
                env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT)},
            )
            self.assertEqual(hook.returncode, 0, hook.stderr)

        qa_out = self.proj / "qa-out"
        self.assertEqual(ticket.parent, qa_out / "tickets")
        self.assertEqual(plan.parent, qa_out)
        self.assertRegex(plan.name, r"^\d{4}-\d{2}-\d{2}-plan-x$")
        self.assertEqual(explore.parent, qa_out / "runs")
        self.assertTrue((explore / "REPORT.md").is_file())
        self.assertEqual(scan["init_dir"], str(qa_out / "init"))
        self.assertTrue((qa_out / "init/scan-frontend.json").is_file())
        top = {p.name for p in qa_out.iterdir()}
        self.assertEqual(trace.parent, qa_out / "traces")
        self.assertEqual(trace.read_text(), "# Trace: speed zones\n")
        self.assertNotIn("PROJ-1", top)  # a ticket's folder is in tickets/ only
        for want in (
            "tickets",
            plan.name,
            "README.md",
            "runs",
            "init",
            "traces",
            "INBOX.md",
            "plugin-log.jsonl",
            ".scrubbed",
        ):
            self.assertIn(want, top)
        self.assertTrue(any(n.startswith("plugin-digest-") for n in top), top)
        self.assertFalse(top & {".active", ".active.progress"})  # the marker is gone with the run
        leftovers = [p for p in qa_out.rglob("*") if p.name in ("scratch", ".playwright-cli")]
        self.assertEqual(leftovers, [])
        index = (qa_out / "README.md").read_text()
        self.assertIn("(tickets/PROJ-1/REPORT.md)", index)
        self.assertIn(f"({plan.name}/REPORT.md)", index)
        self.assertNotIn("explore", index)
        self.assertNotIn("traces", index)
        log = [json.loads(x) for x in (qa_out / "plugin-log.jsonl").read_text().splitlines()]
        self.assertIn("denial", [e["type"] for e in log])  # after the export: the guard's line is new
        excluded = (self.proj / ".git/info/exclude").read_text().splitlines()
        self.assertIn("qa-out/", excluded)
        self.assertIn(".playwright-cli/", excluded)
        status = subprocess.run(["git", "-C", str(self.proj), "status", "--porcelain"], capture_output=True, text=True)
        self.assertEqual(status.stdout, "")
        self.assertTrue(list(run_folder.data(ticket).glob("run-*.json.ingested")))  # memory read the run in tickets/
        self.assertFalse(hasattr(core, "PROJECTS"))  # no folder outside the project any more

    def empty_dirs(self, top):
        return sorted(str(d.relative_to(top)) for d in [top, *top.rglob("*")] if d.is_dir() and not any(d.iterdir()))

    def test_a_finished_run_keeps_only_the_folders_it_used(self):
        """An empty bugs/ reads as "bugs were found": a run makes each folder when it needs it (.data/ with the
        folder, the explorer's when it is set up) and the teardown drops those left empty. A re-run (--resume,
        --retest) of a ticket's folder brings none of them back."""
        from support import PLAN1

        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        clean = Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-1").strip())
        self.run_page(clean, PLAN1)
        self.assertEqual(sorted(p.name for p in clean.iterdir() if p.is_dir()), [".data"])
        found = Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-2").strip())
        self.run_page(found, PLAN1, wrote=("bugs/BUG-1.md", "evidence/BUG-1.png"))
        self.assertEqual(sorted(p.name for p in found.iterdir() if p.is_dir()), [".data", "bugs", "evidence"])
        explore = Path(self.qa("rundir", str(self.proj), "--label", "explore-1page").strip())
        self.run_page(explore, {"kind": "explore", "title": "/form", "tickets": [], "cases": []})
        self.assertEqual(sorted(p.name for p in explore.iterdir() if p.is_dir()), [".data"])
        for run in (clean, found):  # the ticket opened again, run again, reported again after the teardown
            self.assertEqual(Path(self.qa("rundir", str(self.proj), "--keys", run.name).strip()), run)
            self.assertEqual(self.empty_dirs(run), [], run)
            self.run_page(run, PLAN1)
            self.qa("audit-bugs", str(run))
            self.qa("report", str(run))
        self.assertTrue((found / "bugs/BUG-1.md").is_file())
        self.assertEqual(self.empty_dirs(self.proj / "qa-out"), [])

    def test_a_ticket_folder_named_by_its_title_through_its_runs_and_a_legacy_one_renamed(self):
        """rundir --title, a run (dispatch, report, prune), plan-find, the inbox and rundir again: one folder in
        tickets/, never renamed by a later title; a legacy <KEY> folder takes its slug the first time a title is given,
        and a folder from before tickets/ moves in with its report, the index and memory's paths."""
        from support import PLAN1

        self.config(
            app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"],
            jiraKeyPrefix="PROJ",
        )  # fmt: skip
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        run = Path(self.qa("rundir", str(self.proj), "--keys", "1", "--title", "Speed limit form").strip())
        self.assertEqual(run, self.home / "tickets/PROJ-1-speed-limit-form")
        self.run_page(run, PLAN1)
        self.assertEqual(
            json.loads(self.qa("plan-find", str(self.proj), "--keys", "1"))["latest_run"]["run_dir"], str(run)
        )
        inbox = self.qa(
            "inbox", str(self.proj), "--stdin", stdin=json.dumps([{"key": "PROJ-1", "fields": {"summary": "s"}}])
        )
        self.assertIn("PROJ-1", inbox)
        self.assertIn("(tickets/PROJ-1-speed-limit-form/REPORT.md)", (self.home / "README.md").read_text())
        for again in (["--title", "Speed limit form"], ["--title", "Speed limit form, reworded"], []):
            self.assertEqual(Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-1", *again).strip()), run, again)
        legacy = Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-2").strip())  # no title: the bare key
        self.assertEqual(legacy.name, "PROJ-2")
        two = {**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-2", "summary": "Incident list"}]}
        self.run_page(legacy, {**two, "cases": [{**c, "ticket": "PROJ-2"} for c in PLAN1["cases"]]})
        renamed = Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-2", "--title", "Incident list").strip())
        moved = self.home / "tickets/PROJ-2-incident-list"
        self.assertEqual(renamed, moved)
        self.assertNotIn(f"{legacy}/", (moved / "REPORT.md").read_text())
        self.assertIn("(tickets/PROJ-2-incident-list/REPORT.md)", (self.home / "README.md").read_text())
        self.assertEqual(
            json.loads(self.qa("plan-find", str(self.proj), "--keys", "2"))["latest_run"]["name"], moved.name
        )
        old = self.home / "PROJ-3-zones"  # a folder an older version made at qa-out's top, with a run and a report
        three = {**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-3", "summary": "Zones"}]}
        run_folder.data(old).mkdir(parents=True)
        self.run_page(old, {**three, "cases": [{**c, "ticket": "PROJ-3"} for c in PLAN1["cases"]]})
        self.assertIn("(PROJ-3-zones/REPORT.md)", (self.home / "README.md").read_text())
        self.assertEqual(
            Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-3").strip()), self.home / "tickets" / old.name
        )
        index = (self.home / "README.md").read_text()
        self.assertIn("(tickets/PROJ-3-zones/REPORT.md)", index)
        self.assertNotIn("(PROJ-3-zones/REPORT.md)", index)
        self.assertEqual(
            json.loads(self.qa("plan-find", str(self.proj), "--keys", "3"))["latest_run"]["name"], old.name
        )
        tickets = sorted(p.name for p in (self.home / "tickets").iterdir())
        self.assertEqual(tickets, ["PROJ-1-speed-limit-form", "PROJ-2-incident-list", "PROJ-3-zones"])
        self.assertFalse([p for p in self.home.iterdir() if p.name.startswith("PROJ-")])

    def test_a_scan_with_nothing_to_map_makes_no_init_folder(self):
        """init/ holds the scan files a mapper reads and the maps it writes: a scan with nothing for a mapper (no
        folder it could scan, or a repo with no source) leaves no init/ behind."""
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        empty = self.t / "empty-repo"
        empty.mkdir()
        subprocess.run(["git", "init", "-q", str(empty)], check=True)
        for paths in ([str(self.t / "nope")], [str(empty)]):
            with self.subTest(paths=paths):
                scan = json.loads(self.qa("codemap-scan", *paths))
                self.assertEqual(scan["init_dir"], str(self.home / "init"))
                self.assertEqual(scan["total_files"], 0)
                self.assertFalse((self.home / "init").exists())
        from support import FIX

        self.qa("codemap-scan", str(FIX))
        self.assertTrue((self.home / "init/scan-frontend.json").is_file())
        self.qa("codemap-scan", str(empty))  # the earlier scan's files go, and the folder they left empty
        self.assertFalse((self.home / "init").exists())
        mine = self.t / "mine"
        mine.mkdir()  # a folder the user made and named: not this scan's to remove
        self.qa("codemap-scan", "--out", str(mine), str(empty))
        self.assertTrue(mine.is_dir())

    def test_inbox_archives_a_done_ticket_and_restores_it_for_plan_find_and_rundir(self):
        from test_inbox import fake_jira

        from support import PLAN1, fake_acli

        def inbox(*opened, items=None):  # qa-inbox with Jira saying `opened` are open, every other ticket done
            listed = [{"key": k} for k in opened] if items is None else items
            with fake_acli(fake_jira([], listed, opened=opened)):
                return self.qa("inbox", str(self.proj))

        self.config(
            app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"],
            jiraKeyPrefix="PROJ",
        )  # fmt: skip
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        run = Path(self.qa("rundir", str(self.proj), "--keys", "1", "--title", "Speed limit form").strip())
        self.run_page(run, PLAN1)
        # Open -> stays in tickets/, no archive/ made
        out1 = inbox("PROJ-1")
        self.assertIn("PROJ-1", out1)
        self.assertTrue(run.is_dir())
        self.assertFalse((self.home / "archive").exists())
        # Done in Jira -> moves to archive/, dropped from README.md; plan-find names it as the folder rundir restores
        inbox()
        archived = self.home / "archive" / run.name
        self.assertFalse(run.exists())
        self.assertTrue(archived.is_dir())
        self.assertNotIn(run.name, (self.home / "README.md").read_text())
        found = json.loads(self.qa("plan-find", str(self.proj), "--keys", "1"))
        self.assertEqual((found["archived_folder"], found["latest_run"]["run_dir"]), (str(archived), str(archived)))
        # Reopened -> restored to tickets/, Last QA shown immediately, README.md/plan-find/rundir reuse it
        out3 = inbox("PROJ-1", items=[{"key": "PROJ-1", "fields": {"summary": "Back"}}])
        self.assertTrue(run.is_dir())
        self.assertFalse(archived.exists())
        self.assertIn("| PROJ-1 | Back |", out3)
        self.assertIn("| Last QA |", out3)
        self.assertIn(f"(tickets/{run.name}/REPORT.md)", (self.home / "README.md").read_text())
        self.assertEqual(
            json.loads(self.qa("plan-find", str(self.proj), "--keys", "1"))["latest_run"]["run_dir"], str(run)
        )
        self.assertEqual(Path(self.qa("rundir", str(self.proj), "--keys", "1").strip()), run)


class ExploreRuns(Base):
    """An explore run, in qa-out/runs/, is a run folder to every command that takes one."""

    def setUp(self):
        super().setUp()
        from qa_sdet import ops

        self.run = ops.make_rundir(self.proj, "explore-form")
        run_folder.plan(self.run).write_text(json.dumps({"kind": "explore", "title": "/form", "cases": []}))

    def test_the_run_file_tools_and_run_cases_take_it(self):

        self.assertEqual(self.run.parent, self.home / "runs")
        self.assertEqual(run_folder.require_dir(self.run, "case"), self.run)
        for bad in (self.home, self.home / "runs", self.home / "init", self.proj):
            with self.subTest(bad=bad), self.assertRaises(core.BadInput):
                run_folder.require_dir(bad, "run-cases")

    def test_evidence_of_an_explore_run_stays_in_its_project(self):
        from qa_sdet import ops

        png = self.run / "evidence/TC-1.png"
        self.assertEqual(run_folder.evidence_png(png, must_exist=False), png)
        (self.t / "other").mkdir()
        other = ops.make_rundir(self.t / "other", "r") / "evidence"
        other.mkdir()
        (other / "a.png").write_bytes(b"png")
        (self.run / "evidence").mkdir()  # dispatch makes it for the explorer
        (self.run / "evidence/a.png").symlink_to(other / "a.png")  # a link to another project's run
        with self.assertRaisesRegex(core.BadInput, "of this project"):
            run_folder.evidence_png(self.run / "evidence/a.png")
        with self.assertRaises(core.BadInput):
            run_folder.evidence_png(self.home / "runs/evidence/x.png", must_exist=False)  # runs/ is no run

    def test_plan_find_reads_it(self):
        from qa_sdet import runstate

        for given in (str(self.run), self.run.name):  # a name alone: qa-out's, else qa-out/runs/'s
            with self.subTest(given=given):
                st = runstate.plan_find(self.proj, run_dir=given)["latest_run"]
                self.assertEqual(st["run_dir"], str(self.run))
        with self.assertRaises(core.BadInput):
            runstate.plan_find(self.proj, run_dir=str(self.home / "runs"))

    def test_the_hooks_lint_a_file_written_into_it(self):
        data = {
            "tool_name": "Write",
            "tool_input": {"file_path": str(run_folder.plan(self.run))},
            "cwd": str(self.proj),
        }
        run_folder.plan(self.run).write_text("{not json")
        r = subprocess.run(
            [sys.executable, str(ROOT / "hooks/posttooluse.py")], input=json.dumps(data), capture_output=True, text=True
        )
        self.assertIn("plan.json is not valid JSON", r.stdout)
        nudges = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual([(n["kind"], n["run"]) for n in nudges], [("file_lint", self.run.name)])


if __name__ == "__main__":
    unittest.main()
