"""qa-out holds tickets only: a project's other output (the plugin log, INBOX.md, the init map, the run marker,
explore and crawl runs) goes to its home under QA_SDET_PROJECTS. The home helpers, and every writer end to end."""

import hashlib
import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base, core


def sha8(p):
    return hashlib.sha256(os.fsencode(os.path.realpath(p))).hexdigest()[:8]


class ProjectHome(Base):
    """core.project_home, home_of and is_run_dir."""

    def test_a_project_gets_its_basename_and_the_hash_of_its_real_path(self):
        root = Path(os.path.realpath(core.PROJECTS))
        self.assertEqual(core.project_home(self.proj), root / f"proj-{sha8(self.proj)}")
        self.assertFalse(core.project_home(self.proj).exists())  # no create: nothing is made
        link = self.t / "via-link"
        link.symlink_to(self.proj)
        self.assertEqual(core.project_home(link), core.project_home(self.proj))
        other = self.t / "other" / "proj"
        other.mkdir(parents=True)
        self.assertNotEqual(core.project_home(other), core.project_home(self.proj))  # same name, other folder

    def test_a_path_in_a_home_maps_back_to_that_home(self):
        home = core.project_home(self.proj, create=True)
        run = home / "runs" / "2026-11-30-explore"
        run.mkdir(parents=True)
        for p in (home, run, run / "evidence" / "x.png", home / "INBOX.md"):
            with self.subTest(p=p):
                self.assertEqual(core.project_home(p), home)
                self.assertEqual(core.home_of(p), home)

    def test_odd_basenames_are_cut_down_and_capped(self):
        root = Path(os.path.realpath(core.PROJECTS))
        self.assertEqual(core.project_home("/"), root / f"root-{sha8('/')}")
        odd = self.t / "a b!é$c"
        self.assertEqual(core.project_home(odd).name, f"abc-{sha8(odd)}")
        long = self.t / ("x" * 60)
        self.assertEqual(core.project_home(long).name, "x" * 40 + f"-{sha8(long)}")
        none = self.t / "ééé"
        self.assertEqual(core.project_home(none).name, f"root-{sha8(none)}")
        keep = self.t / "A-z_0.9"
        self.assertEqual(core.project_home(keep).name, f"A-z_0.9-{sha8(keep)}")

    def test_create_makes_an_owner_only_home(self):
        home = core.project_home(self.proj, create=True)
        self.assertTrue(home.is_dir())
        self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(Path(core.PROJECTS).stat().st_mode), 0o700)
        self.assertEqual(core.project_home(self.proj, create=True), home)  # made once, reused
        self.assertEqual([p.name for p in home.iterdir()], [core.PROJECT_FILE])

    def test_create_refuses_a_link_or_a_file_in_the_homes_place(self):
        home = core.project_home(self.proj)
        home.parent.mkdir(parents=True)
        elsewhere = self.t / "elsewhere"
        elsewhere.mkdir()
        home.symlink_to(elsewhere)
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.project_home(self.proj, create=True)
        home.unlink()
        home.write_text("x")
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            core.project_home(self.proj, create=True)

    def test_create_refuses_a_home_that_overlaps_the_data_folder(self):
        core.DATA_DIR.mkdir(parents=True)
        with mock.patch.object(core, "PROJECTS", core.DATA_DIR / "projects"):  # a root inside the data folder
            with self.assertRaisesRegex(core.BadInput, "data folder"):
                core.project_home(self.proj, create=True)
            self.assertFalse((core.DATA_DIR / "projects").exists())
        with mock.patch.object(core, "PROJECTS", core.DATA_DIR.parent):  # the data folder would be a home
            with self.assertRaisesRegex(core.BadInput, "data folder"):
                core.project_home(core.DATA_DIR, create=True)
            with self.assertRaisesRegex(core.BadInput, "data folder"):
                core.project_home(core.DATA_DIR / "profiles", create=True)
            with (
                mock.patch.object(core, "DATA_DIR", core.DATA_DIR / "profiles" / "main"),  # a home holding it
                self.assertRaisesRegex(core.BadInput, "data folder"),
            ):
                core.project_home(core.DATA_DIR.parent.parent, create=True)
            self.assertTrue(core.project_home(self.proj, create=True).is_dir())  # a sibling of it is fine

    def test_a_home_made_for_a_project_names_it(self):
        """A home's name holds a hash: it keeps its project's real path, so a run in it finds the project's files
        (qa-rules.md)."""
        link = self.t / "via-link"
        link.symlink_to(self.proj)
        home = core.project_home(link, create=True)
        self.assertEqual((home / core.PROJECT_FILE).read_text(), os.path.realpath(self.proj))
        run = home / "runs" / "r"
        run.mkdir(parents=True)
        core.project_home(run, create=True)  # a path in the home: no project to name, the record stays
        self.assertEqual((home / core.PROJECT_FILE).read_text(), os.path.realpath(self.proj))
        self.assertEqual(core.project_of(run), Path(os.path.realpath(self.proj)))
        self.assertEqual(core.project_of(self.proj / "qa-out" / "PROJ-1"), Path(os.path.realpath(self.proj)))
        self.assertIsNone(core.project_of(home / "init"))  # no run folder
        (home / core.PROJECT_FILE).write_text("relative/path")
        self.assertIsNone(core.project_of(run))  # never a relative path
        (home / core.PROJECT_FILE).unlink()
        self.assertIsNone(core.project_of(run))
        core.project_home(self.proj, create=True)  # made again by a writer that knows it
        self.assertEqual(core.project_of(run), Path(os.path.realpath(self.proj)))

    def test_a_record_that_names_no_project_of_this_home_is_ignored(self):  # found in review
        """.project is trusted only for a path outside the homes whose own home this is: a planted record (a folder in
        the run, another project) never lends its qa-rules.md to a brief."""
        home = core.project_home(self.proj, create=True)
        run = home / "runs/r"
        (run / "scratch").mkdir(parents=True)
        other = self.t / "other"
        other.mkdir()
        for planted in (run / "scratch", home, other, Path("/")):
            with self.subTest(planted=planted):
                (home / core.PROJECT_FILE).write_bytes(os.fsencode(str(planted)))
                self.assertIsNone(core.project_of(run))
        (home / core.PROJECT_FILE).unlink()
        (home / core.PROJECT_FILE).mkdir()  # a folder in its place: refused, not a crash
        with self.assertRaisesRegex(core.BadInput, "can't record"):
            core.project_home(self.proj, create=True)

    def test_the_record_keeps_any_folder_name_and_is_written_once(self):
        odd = Path(os.fsdecode(bytes(self.t) + b"/caf\xe9"))  # not UTF-8: a Latin-1 folder name
        os.mkdir(odd)
        home = core.project_home(odd, create=True)
        self.assertEqual((home / core.PROJECT_FILE).read_bytes(), os.fsencode(os.path.realpath(odd)))
        (home / "runs/r").mkdir(parents=True)
        self.assertEqual(core.project_of(home / "runs/r"), Path(os.path.realpath(odd)))
        before = os.stat(home / core.PROJECT_FILE).st_ino
        core.project_home(odd, create=True)
        self.assertEqual(os.stat(home / core.PROJECT_FILE).st_ino, before)  # unchanged: not written again
        self.assertEqual(core.project_of(self.t / "fresh" / "qa-out" / "PROJ-1"), self.t / "fresh")  # no home needed

    def test_create_says_why_it_cannot_make_the_home(self):
        (self.t / "file").write_text("x")
        with (
            mock.patch.object(core, "PROJECTS", self.t / "file" / "projects"),
            self.assertRaisesRegex(core.BadInput, "can't create the project's home"),
        ):
            core.project_home(self.proj, create=True)
        with mock.patch.object(core, "DATA_DIR", Path("/")), self.assertRaisesRegex(core.BadInput, "data folder"):
            core.project_home(self.proj, create=True)  # a data folder at / holds every home

    def test_home_of_finds_the_project_from_its_qa_out(self):
        home = core.project_home(self.proj)
        for p in (
            self.proj,
            self.proj / "qa-out",
            self.proj / "qa-out" / "PROJ-1",
            self.proj / "qa-out" / "PROJ-1" / "evidence" / "a.png",
        ):
            with self.subTest(p=p):
                self.assertEqual(core.home_of(p), home)
        inner = self.proj / "qa-out" / "x" / "qa-out" / "y"  # the nearest qa-out names the project
        self.assertEqual(core.home_of(inner), core.project_home(self.proj / "qa-out" / "x"))
        self.assertEqual(core.home_of(self.proj / "src"), core.project_home(self.proj / "src"))

    def test_is_run_dir(self):
        home = core.project_home(self.proj)
        root = Path(core.PROJECTS)
        yes = [self.proj / "qa-out" / "PROJ-1", self.proj / "qa-out" / "2026-11-30-plan-x", home / "runs" / "r"]
        no = [
            self.proj / "qa-out",
            self.proj / "PROJ-1",
            self.proj / "runs" / "r",
            home / "r",
            home / "init",
            home / "runs",
            root / "runs" / "r",
            home / "runs" / "r" / "evidence",
        ]
        for p in yes + no:
            with self.subTest(p=p):
                self.assertEqual(core.is_run_dir(p), p in yes)


class Layout(Base):
    """The done-when: a ticket run, an explore run, a text plan, the inbox, an init scan, the plugin log and the hooks
    leave only ticket and plan folders and README.md in qa-out; everything else is in the project's home."""

    def qa(self, *argv, stdin=None):
        from support import cli

        code, out, err = cli(*argv, stdin=stdin)
        self.assertEqual(code, 0, (argv, out, err))
        return out

    def run_page(self, run, plan, route="/form", slug="form", status="COMPLETED", wrote=()):
        """A run through dispatch, an explorer's run file, the files it wrote (`wrote`, relative to the run) and
        leftovers, the report, the teardown."""
        (run / ".data/plan.json").write_text(json.dumps(plan))
        brief = json.loads(self.qa("dispatch", str(run), "--route", route))
        self.assertEqual(json.loads((self.home / ".active").read_text())["run_dir"], str(run))
        for rel in wrote:  # into the folders dispatch gave the explorer (a shell redirect makes no folder)
            self.assertTrue((run / rel).parent.is_dir(), rel)
            (run / rel).write_text("x")
        done = {"run_id": "r", "mode": plan["kind"], "target": route, "build": "1.0", "status": status, "summary": "s"}
        (run / f".data/run-{brief['slug']}.json").write_text(json.dumps(done))
        for left in (
            run / "scratch/page.yml",
            run / ".playwright-cli/page-1.yml",
            self.proj / "qa-out/.playwright-cli/x.yml",
        ):
            left.parent.mkdir(parents=True, exist_ok=True)
            left.write_text("raw page text")
        self.qa("report", str(run))
        self.qa("prune", str(self.proj), str(run))
        self.qa("marker", "stop", str(self.proj))

    def test_qa_out_holds_tickets_only(self):
        from support import FIX, PLAN1

        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        ticket = Path(self.qa("rundir", str(self.proj), "--keys", "PROJ-1").strip())
        self.run_page(ticket, PLAN1)
        explore = Path(self.qa("rundir", str(self.proj), "--label", "explore-1page").strip())
        self.run_page(explore, {"kind": "explore", "title": "/form", "tickets": [], "cases": []})
        plan = Path(self.qa("rundir", str(self.proj), "--label", "x", "--prefix", "plan-").strip())
        (plan / ".data/plan.json").write_text(json.dumps({**PLAN1, "kind": "plan"}))
        self.qa("report", str(plan))
        self.qa("inbox", str(self.proj), stdin=json.dumps([{"key": "PROJ-1", "fields": {"summary": "s"}}]))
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
        hook = subprocess.run(
            [
                "sh",
                str(ROOT / "hooks/when-qa.sh"),
                sys.executable,
                str(ROOT / "bin/qa-mem"),
                "ingest-pending",
                "qa-out",
            ],
            cwd=self.proj,
            input="{}",
            capture_output=True,
            text=True,
            env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT)},
        )
        self.assertEqual(hook.returncode, 0, hook.stderr)

        qa_out = self.proj / "qa-out"
        self.assertEqual(sorted(p.name for p in qa_out.iterdir()), sorted(["PROJ-1", plan.name, "README.md"]))
        self.assertRegex(plan.name, r"^\d{4}-\d{2}-\d{2}-plan-x$")
        leftovers = [p for p in qa_out.rglob("*") if p.name in ("scratch", ".playwright-cli")]
        self.assertEqual(leftovers, [])
        index = (qa_out / "README.md").read_text()
        self.assertIn("PROJ-1", index)
        self.assertIn(plan.name, index)
        self.assertNotIn("explore", index)

        self.assertEqual(explore.parent, self.home / "runs")
        self.assertFalse((explore / "scratch").exists() or (explore / ".playwright-cli").exists())
        self.assertTrue((explore / "REPORT.md").is_file())
        self.assertEqual(scan["init_dir"], str(self.home / "init"))
        self.assertTrue((self.home / "init/scan-frontend.json").is_file())
        top = {p.name for p in self.home.iterdir()}
        for want in (
            "plugin-log.jsonl",
            "INBOX.md",
            "init",
            "runs",
            ".scrubbed-qa-out",
            ".scrubbed",
            core.PROJECT_FILE,
        ):
            self.assertIn(want, top)
        self.assertTrue(any(n.startswith("plugin-digest-") for n in top), top)
        self.assertFalse(top & {".active", ".active.progress"})  # the marker is gone with the run
        log = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        self.assertIn("denial", [e["type"] for e in log])  # after the export: the guard's line is new
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)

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
        for top in (self.proj / "qa-out", self.home / "runs"):
            self.assertEqual(self.empty_dirs(top), [], top)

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


class HomeRuns(Base):
    """A run in the project's home is a run folder to every command that takes one."""

    def setUp(self):
        super().setUp()
        from qa_sdet import ops

        self.run = ops.make_rundir(self.proj, "explore-form")
        (self.run / ".data/plan.json").write_text(json.dumps({"kind": "explore", "title": "/form", "cases": []}))

    def test_the_run_file_tools_and_the_crawl_take_it(self):
        from qa_sdet import crawl, runfile

        self.assertEqual(runfile._run_dir(self.run, "case"), self.run)
        self.assertEqual(crawl._run_dir(self.run, "run-cases"), self.run)
        for bad in (self.home, self.home / "runs", self.proj):
            with self.subTest(bad=bad), self.assertRaises(core.BadInput):
                runfile._run_dir(bad, "case")
            with self.subTest(bad=bad), self.assertRaises(core.BadInput):
                crawl._run_dir(bad, "crawl")

    def test_evidence_of_a_home_run_stays_in_that_home(self):
        from qa_sdet import evidence

        png = self.run / "evidence/TC-1.png"
        self.assertEqual(evidence.evidence_png(png, must_exist=False), png)
        other = core.project_home(self.t / "other", create=True) / "runs/r/evidence"
        other.mkdir(parents=True)
        (other / "a.png").write_bytes(b"png")
        (self.run / "evidence").mkdir()  # dispatch makes it for the explorer
        (self.run / "evidence/a.png").symlink_to(other / "a.png")  # a link to another project's home
        with self.assertRaisesRegex(core.BadInput, "of this project"):
            evidence.evidence_png(self.run / "evidence/a.png")
        with self.assertRaises(core.BadInput):
            evidence.evidence_png(self.home / "evidence/x.png", must_exist=False)  # the home is no run

    def test_plan_find_and_explore_next_read_it(self):
        from qa_sdet import runstate

        for given in (str(self.run), self.run.name):  # a name alone: qa-out's, else the home's
            with self.subTest(given=given):
                st = runstate.plan_find(self.proj, run_dir=given)["latest_run"]
                self.assertEqual(st["run_dir"], str(self.run))
        out = runstate.explore_next(self.proj)
        self.assertEqual(out["run"], str(self.run))
        with self.assertRaises(core.BadInput):
            runstate.plan_find(self.proj, run_dir=str(self.home))

    def test_the_hooks_lint_a_file_written_into_it(self):
        data = {
            "tool_name": "Write",
            "tool_input": {"file_path": str(self.run / ".data/plan.json")},
            "cwd": str(self.proj),
        }
        (self.run / ".data/plan.json").write_text("{not json")
        r = subprocess.run(
            [sys.executable, str(ROOT / "hooks/posttooluse.py")], input=json.dumps(data), capture_output=True, text=True
        )
        self.assertIn("plan.json is not valid JSON", r.stdout)
        nudges = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual([(n["kind"], n["run"]) for n in nudges], [("file_lint", self.run.name)])


if __name__ == "__main__":
    unittest.main()
