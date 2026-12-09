"""qa-mem operations (qa_sdet.ops): keys, rundir, the run marker and prune."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from support import PLAN1, RUN1, Base, Browser, Closing, FakeBrowser, cli, core, done

from qa_sdet import bug_memory, evidence, ops, plan_lint, report, run_folder, workspace


class Keys(Base):
    """workspace.expand_keys: ticket numbers and keys become full Jira keys (rundir --keys, prep, plan-find)."""

    def test_expansion_validation_and_order(self):
        self.assertEqual(
            workspace.expand_keys(["1234", "ops-7,1250", "PROJ-1234"], "proj-"), ["PROJ-1234", "OPS-7", "PROJ-1250"]
        )
        self.assertEqual(workspace.expand_keys(["1 2,3"], "PROJ"), ["PROJ-1", "PROJ-2", "PROJ-3"])
        for bad in ("abc", "PROJ-", "1-PROJ", "PROJ-12a", "S-1", "ß-12", "ﬀ-1"):  # ß.upper() is SS
            with self.assertRaises(core.BadInput) as e:
                workspace.expand_keys([bad], "PROJ")
            self.assertIn(repr(bad), str(e.exception))
        with self.assertRaisesRegex(core.BadInput, "jiraKeyPrefix"):
            workspace.expand_keys(["1234"], None)
        self.assertEqual(workspace.expand_keys(["OPS-7"], None), ["OPS-7"])  # full keys need no prefix
        # #79: Jira keys with underscores
        self.assertEqual(workspace.expand_keys(["12", "MY_PROJ-34"], "my_proj-"), ["MY_PROJ-12", "MY_PROJ-34"])
        self.assertEqual(workspace.expand_keys(["MY_PROJ-12"], None), ["MY_PROJ-12"])

    def test_only_ascii_digits(self):  # OPS-١٢٣ was accepted and would go to Jira as is
        for bad in ("OPS-\u0661\u0662", "\u0661\u0662"):
            with self.assertRaises(core.BadInput):
                workspace.expand_keys([bad], "OPS")


class RunDir(Base):
    """`qa-mem rundir`: the qa-out/<KEY> folder of one ticket, or the qa-out/<date>-<label> folder of one run."""

    def test_dot_leading_last_segment_keeps_its_name(self):
        self.assertEqual(
            [workspace.route_slug(r) for r in ("/.well-known", "/form.html", "/", "/a/b.c.d")],
            [".well-known", "form", "home", "a-b.c"],
        )

    def test_init_explore_writes_the_explore_plan_once(self):
        """qa-explore's main session wrote plan.json by hand, with a `date -u` turn for `created`. Found by the
        2026-12-06 review: it started with no `approvals`, so a new exploration was ungated until the coordinator added
        the block, and with `may_change`, whose lines reach every page's brief. It starts reviewed with nothing to
        approve: the brief says MAY CHANGE nothing, and an item added for a page gates that page's dispatch."""
        self.config(qaBaseUrl="https://qa.example/app", browser="chrome")
        code, out, err = cli("rundir", str(self.proj), "--route", "/form", "--init-explore")
        self.assertEqual(code, 0, err)
        plan_file = run_folder.plan(out.strip())
        plan = json.loads(plan_file.read_text())
        self.assertRegex(plan.pop("created"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(
            plan,
            {
                "kind": "explore",
                "title": "/form",
                "env": {"url": "https://qa.example/app/form", "browser": "chrome"},
                "tickets": [],
                "cases": [],
                "questions": [],
                "targets": ["/form"],
                "approvals": {"reviewed": True, "items": []},
            },
        )
        self.assertEqual(plan_lint.write_warnings(plan, plan_file.parent.parent), [])
        plan_lint.gate(plan, plan_file.parent.parent, "explore", None, ("/form",))  # nothing to decide: no refusal
        plan_file.write_text(json.dumps({**plan, "may_change": ["x"]}))  # one there already is never replaced
        ops.init_explore_plan(plan_file.parent.parent, "/form", "/form")
        self.assertEqual(json.loads(plan_file.read_text())["may_change"], ["x"])
        # found by the 2026-12-06 review: an exploration's pages were only its title, comma-separated
        code, out, _ = cli(
            "rundir", str(self.proj), "--label", "explore-2pages", "--init-explore", "--target", "/a", "--target", "/b"
        )
        plan = json.loads(run_folder.plan(out.strip()).read_text())
        self.assertEqual(
            (plan["title"], plan["targets"], plan["env"]["url"]), ("/a, /b", ["/a", "/b"], "https://qa.example/app")
        )
        code, out, _ = cli(
            "rundir", str(self.proj), "--label", "explore-3", "--init-explore", "--target", "", "--target", "/a"
        )  # found by audit: an empty target read as none, so every route was explored
        plan = json.loads(run_folder.plan(out.strip()).read_text())
        self.assertEqual((plan["title"], plan["targets"]), ("/a", ["/a"]))
        code, out, _ = cli("rundir", str(self.proj), "--label", "explore-dates", "--init-explore", "--title", "Dates")
        self.assertEqual(json.loads(run_folder.plan(out.strip()).read_text())["targets"], [])  # no page named
        for bad in (("--keys", "PROJ-1", "--init-explore"), ("--route", "/x", "--prefix", "plan-", "--init-explore"),
                    ("--route", "/x", "--title", "t"), ("--route", "/x", "--init-explore", "--target", "/y"),
                    ("--label", "x", "--target", "/y")):  # fmt: skip
            self.assertEqual(cli("rundir", str(self.proj), *bad)[0], 2, bad)

    def test_make_rundir_refuses_symlink_or_file_at_qa_out_runs(self):
        """#93: qa-out/runs gets the same owner-only non-symlink check as tickets/ and archive/."""
        qa_out = core.ensure_qa_out(self.proj)
        outside = self.t / "outside-runs"
        outside.mkdir()
        (qa_out / "runs").symlink_to(outside)
        code, _, err = cli("rundir", str(self.proj), "--route", "/zones")
        self.assertEqual(code, 2)
        self.assertIn("not a folder", err)
        self.assertEqual(list(outside.iterdir()), [])
        (qa_out / "runs").unlink()
        (qa_out / "runs").write_text("not a dir")
        code2, _, err2 = cli("rundir", str(self.proj), "--label", "smoke")
        self.assertEqual(code2, 2)
        self.assertIn("not a folder", err2)

    def test_init_explore_keeps_a_full_url_and_the_charter(self):  # found by audit: base + full URL, --focus lost
        self.config(qaBaseUrl="https://qa.example/app", browser="chrome")
        url = "https://qa.example/app/settings"
        code, out, err = cli("rundir", str(self.proj), "--route", url, "--init-explore", "--objective", "date fields")
        self.assertEqual(code, 0, err)
        plan = json.loads(run_folder.plan(out.strip()).read_text())
        self.assertEqual((plan["env"]["url"], plan["objective"]), (url, "date fields"))

    def test_labels(self):
        self.assertEqual(workspace.run_label(["A-1", "B-2"]), "A-1+B-2")
        self.assertEqual(workspace.run_label(["A-1", "A-2", "A-3", "A-4", "A-5"]), "A-1+A-2+A-3+2more")
        for route, slug in (
            ("/form.html", "form"),
            ("/incidents/list", "incidents-list"),
            ("/incidents/4521", "incidents-id"),
            ("/#/zones", "zones"),
            ("/#!/zones", "zones"),
            ("/", "home"),
            ("/a?x=1", "a"),
        ):
            self.assertEqual(workspace.run_label(route=route), slug, route)
        self.assertEqual(workspace.run_label(keys=["A-1"], prefix="plan-"), "plan-A-1")
        self.assertEqual(workspace.run_label(label="init crawl/../x"), "init-crawl-..-x")

    def test_folders_suffix_and_git_exclude(self):
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        exclude = self.proj / ".git/info/exclude"
        exclude.write_text("# mine\nqa-out")  # one entry already there, no trailing newline
        code, out, _ = cli("rundir", str(self.proj), "--route", "/form.html")
        run = Path(out.strip())
        self.assertEqual(code, 0)
        self.assertTrue(run.is_absolute())
        self.assertRegex(run.name, r"^\d{4}-\d{2}-\d{2}-form$")
        self.assertEqual(run.parent, self.home / "runs")  # a run that is no ticket's or plan's: qa-out/runs
        # only .data/ (plan.json, the run files): bugs/ evidence/ repro/ scratch/ come with an explorer (dispatch)
        self.assertEqual(sorted(p.name for p in run.iterdir()), [".data"])
        self.assertEqual(stat.S_IMODE(run.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        second = Path(cli("rundir", str(self.proj), "--route", "/form.html")[1].strip())
        third = Path(cli("rundir", str(self.proj), "--route", "/form.html")[1].strip())
        self.assertEqual((second.name, third.name), (run.name + "-2", run.name + "-3"))
        lines = exclude.read_text().splitlines()
        self.assertEqual(lines, ["# mine", "qa-out", ".playwright-cli/"])  # added once, no dupes (qa-out was there)

    def test_a_text_plan_goes_to_qa_out_every_other_label_to_qa_out_runs(self):
        code, out, _ = cli("rundir", str(self.proj), "--label", "speed limits", "--prefix", "plan-")
        plan = Path(out.strip())
        self.assertEqual((code, plan.parent), (0, self.proj.resolve() / "qa-out"))
        self.assertRegex(plan.name, r"^\d{4}-\d{2}-\d{2}-plan-speed-limits$")
        self.assertEqual(sorted(p.name for p in plan.iterdir()), [".data"])  # an empty bugs/ reads as bugs found
        for args in (("--label", "explore-1page"), ("--label", "init-crawl"), ("--route", "/x", "--prefix", "p-")):
            run = Path(cli("rundir", str(self.proj), *args)[1].strip())
            self.assertEqual(run.parent, self.home / "runs", args)
            self.assertTrue(core.is_run_dir(run))
        self.assertEqual(sorted(p.name for p in (self.proj / "qa-out").iterdir()), sorted([plan.name, "runs"]))
        bad = self.t / "bad"
        bad.mkdir()
        (bad / "qa-out").symlink_to(self.t)  # a planted link in qa-out's place takes no run
        code, _, err = cli("rundir", str(bad), "--label", "x")
        self.assertEqual(code, 2)
        self.assertIn("not a folder", err)

    def test_a_ticket_folder_is_its_key_and_reused(self):  # one folder per ticket, updated in place on every re-run
        code, out, err = cli("rundir", str(self.proj), "--keys", "ab-1")
        run = Path(out.strip())
        self.assertEqual((code, err, run), (0, "", self.proj.resolve() / "qa-out/tickets/AB-1"))
        # no bugs/ evidence/ repro/ scratch/ until an explorer runs (dispatch makes them, the teardown drops empty ones)
        self.assertEqual(sorted(p.name for p in run.iterdir()), [".data"])
        self.assertEqual(stat.S_IMODE(run.stat().st_mode), 0o700)
        run_folder.plan(run).write_text("{}")
        (run / "bugs").mkdir()
        (run / "bugs/BUG-1.md").write_text("x")  # an earlier run's bug: kept; the folders it didn't use stay away
        code, out, _ = cli("rundir", str(self.proj), "--keys", "AB-1")
        self.assertEqual((code, Path(out.strip())), (0, run))
        self.assertEqual(run_folder.plan(run).read_text(), "{}")
        self.assertEqual(sorted(p.name for p in run.iterdir()), [".data", "bugs"])
        self.assertEqual((run / "bugs/BUG-1.md").read_text(), "x")
        run_folder.plan(run).unlink()
        run_folder.data(run).rmdir()  # the user removed it: it comes back (plan.json and the run files go there)
        self.assertEqual(cli("rundir", str(self.proj), "--keys", "AB-1")[0], 0)
        self.assertTrue(run_folder.data(run).is_dir())
        self.assertEqual(sorted(p.name for p in run.parent.iterdir()), ["AB-1"])
        self.assertEqual(sorted(p.name for p in (self.proj / "qa-out").iterdir()), ["tickets"])  # none at the top
        self.assertEqual(stat.S_IMODE(run.parent.stat().st_mode), 0o700)

    def test_run_roots_the_name_limit_and_what_git_ignores(self):
        """The runs/ and qa-out/ folders are owner-only; after <date>-<label>-999 a label is refused; every run
        git-excludes qa-out/ and the browser's captures."""
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        exclude = self.proj / ".git/info/exclude"
        ops.make_rundir(self.proj, "x", day="2026-01-01")
        self.assertEqual(stat.S_IMODE((self.home / "runs").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.proj / "qa-out").stat().st_mode), 0o700)
        self.assertEqual(
            [x for x in exclude.read_text().splitlines() if not x.startswith("#")], ["qa-out/", ".playwright-cli/"]
        )
        ops.make_rundir(self.proj, "p", day="2026-01-01", plan=True)
        self.assertEqual(exclude.read_text().count("qa-out/"), 1)
        for n in range(3, 1000):  # -2 is the second call's
            (self.home / f"runs/2026-01-01-y-{n}").mkdir()
        ops.make_rundir(self.proj, "y", day="2026-01-01")
        ops.make_rundir(self.proj, "y", day="2026-01-01")
        with self.assertRaisesRegex(core.BadInput, "too many run folders named 2026-01-01-y$"):
            ops.make_rundir(self.proj, "y", day="2026-01-01")
        other = self.t / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        ops.ticket_rundir(other, "AB-1")
        self.assertIn("qa-out/", (other / ".git/info/exclude").read_text().splitlines())

    def test_a_ticket_folder_takes_one_key_and_no_prefix(self):
        code, out, err = cli("rundir", str(self.proj), "--keys", "AB-1,AB-2")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("one `qa-mem rundir --keys` call per ticket", err)
        code, out, err = cli("rundir", str(self.proj), "--keys", "AB-1", "--prefix", "plan-")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--prefix", err)
        self.assertFalse((self.proj / "qa-out").exists())

    def test_a_ticket_folder_name_that_is_no_folder_is_refused(self):  # a planted link must not take the run's files
        (self.proj / "qa-out").mkdir()
        (self.proj / "qa-out/AB-1").write_text("x")
        (self.t / "elsewhere").mkdir()
        (self.proj / "qa-out/AB-2").symlink_to(self.t / "elsewhere")
        for key in ("AB-1", "AB-2"):
            code, out, err = cli("rundir", str(self.proj), "--keys", key)
            self.assertEqual((code, out), (2, ""), key)
            self.assertIn("not a folder", err)
        self.assertEqual((self.proj / "qa-out/AB-1").read_text(), "x")
        self.assertEqual(list((self.t / "elsewhere").iterdir()), [])
        (self.proj / "qa-out/AB-3").mkdir()
        (self.proj / "qa-out/AB-3/bugs").symlink_to(self.t / "elsewhere")  # not made by rundir, still refused
        (self.proj / "qa-out/AB-4").mkdir()
        (self.proj / "qa-out/AB-4/scratch").write_text("x")
        (self.proj / "qa-out/AB-5").mkdir()
        run_folder.data(self.proj / "qa-out/AB-5").symlink_to(self.t / "elsewhere")  # the run files would land there
        for key in ("AB-3", "AB-4", "AB-5"):
            code, out, err = cli("rundir", str(self.proj), "--keys", key)
            self.assertEqual((code, out), (2, ""), key)
            self.assertIn("not a folder", err)
        self.assertFalse((self.proj / "qa-out/tickets").exists())  # a refused call leaves no empty tickets/

    def test_a_tickets_folder_that_is_no_folder_is_refused(self):  # a planted link must not take every ticket's files
        (self.proj / "qa-out").mkdir()
        (self.t / "elsewhere").mkdir()
        (self.proj / "qa-out/tickets").symlink_to(self.t / "elsewhere")
        (self.proj / "qa-out/AB-9").mkdir()  # a legacy folder: not moved through the link either
        for key in ("AB-1", "AB-9"):
            code, out, err = cli("rundir", str(self.proj), "--keys", key, "--title", "Login")
            self.assertEqual((code, out), (2, ""), key)
            self.assertIn("not a folder", err)
        self.assertEqual(list((self.t / "elsewhere").iterdir()), [])
        self.assertTrue((self.proj / "qa-out/AB-9").is_dir())
        (self.proj / "qa-out/tickets").unlink()
        (self.proj / "qa-out/tickets").write_text("x")
        self.assertEqual(cli("rundir", str(self.proj), "--keys", "AB-1")[0], 2)

    def test_non_git_and_bad_input(self):
        code, out, _ = cli("rundir", str(self.proj), "--route", "/form.html", "--prefix", "plan-")
        self.assertEqual(code, 0)
        self.assertTrue(out.strip().endswith("-plan-form"))
        self.assertEqual(cli("rundir", str(self.proj))[0], 2)  # no label source
        self.assertEqual(cli("rundir", str(self.proj), "--keys", "AB-1", "--route", "/x")[0], 2)
        self.assertEqual(cli("rundir", str(self.t / "nope"), "--label", "x")[0], 2)
        self.assertEqual(cli("rundir", str(self.proj), "--keys", "bad key")[0], 2)

    def test_long_label_and_repeated_flag(self):  # a 300-char label crashed (name too long); --keys twice kept one
        code, out, err = cli("rundir", str(self.proj), "--label", "speed limit form " * 20)
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(Path(out.strip()).is_dir())
        self.assertLessEqual(len(workspace.run_label(route="/" + "a/" * 200, prefix="plan-")), 80)
        code, _, err = cli("rundir", str(self.proj), "--keys", "AB-1", "--keys", "AB-2")
        self.assertEqual(code, 2)
        self.assertIn("--keys given twice", err)


class TicketFolderName(Base):
    """qa-out/<KEY>-<slug>: workspace.ticket_slug, ticket_folder_name, ticket_folder_key and ticket_folders_for are the one
    rule every reader and writer of a ticket's folder goes by."""

    def test_a_title_becomes_a_short_lowercase_slug_after_the_key(self):
        for key, title, name in (
            ("QA-123", "Login validation", "QA-123-login-validation"),
            ("PROJ-456", "Fix intermittent API timeout", "PROJ-456-fix-intermittent-api-timeout"),
            ("BUG-789", "Incorrect traffic signal status", "BUG-789-incorrect-traffic-signal-status"),
            ("PROJ-1", "Café résumé", "PROJ-1-cafe-resume"),  # accents folded, not dropped
            ("PROJ-1", "Can't save user’s form", "PROJ-1-cant-save-users-form"),  # contractions stay whole
            ("PROJ-1", "[FE] Fix: API/UI_timeout!!!", "PROJ-1-fe-fix-api-ui-timeout"),  # separators: one hyphen
            ("PROJ-456", "PROJ-456: Fix timeout", "PROJ-456-fix-timeout"),  # the key is not said twice
            ("PROJ-456", "[proj-456] Fix timeout", "PROJ-456-fix-timeout"),
            ("PROJ-456", "PROJ-4567 follow-up", "PROJ-456-proj-4567-follow-up"),  # another key is a word
            ("proj-7", "Speed form", "PROJ-7-speed-form"),  # a Jira key is upper case: the folder is found by it
        ):
            with self.subTest(title=title):
                self.assertEqual(workspace.ticket_folder_name(key, title), name)
        long = "Speed limit form rejects values above the posted limit on every road type"
        self.assertEqual(
            workspace.ticket_slug(long), "speed-limit-form-rejects-values-above-the-posted"
        )  # a word boundary
        self.assertEqual(workspace.TICKET_SLUG_MAX, 50)
        self.assertEqual(
            workspace.ticket_slug("a" * 70), "a" * 50
        )  # one long word is cut, with no hyphen left at the end
        self.assertEqual(workspace.ticket_slug("ab-" + "c" * 60), "ab-" + "c" * 47)
        for bad in ("", "bad key", "PROJ-", "PROJ-1+PROJ-2", "ß-12"):
            with self.subTest(bad=bad), self.assertRaises(core.BadInput):
                workspace.ticket_folder_name(bad, "x")

    def test_no_title_or_one_with_no_latin_letter_leaves_the_bare_key(self):
        for title in (None, "", "   ", "---!!!", "日本語のタイトル", False):
            with self.subTest(title=title):
                self.assertEqual(workspace.ticket_folder_name("PROJ-1", title), "PROJ-1")  # never PROJ-1-

    def test_the_key_of_a_folder_name_is_read_only_from_a_tickets_folder(self):
        for name, key in (
            ("PROJ-123", "PROJ-123"),
            ("PROJ-123-login-validation", "PROJ-123"),
            ("QA-123-404-error", "QA-123"),
            ("PROJ-1230-other", "PROJ-1230"),
        ):
            self.assertEqual(workspace.ticket_folder_key(name), key, name)
        for name in ("PROJ-1+PROJ-2", "2026-11-24-PROJ-1", "plan-1", "explore-2", "runs", "init", "", "proj-1"):
            self.assertEqual(workspace.ticket_folder_key(name), "", name)

    def test_the_folders_of_one_key_are_its_real_folders_only(self):
        out = self.proj / "qa-out"
        for name in ("PROJ-1", "PROJ-1-login", "PROJ-12-x", "2026-11-24-PROJ-1", "PROJ-1+PROJ-2", "runs", "init"):
            (out / name).mkdir(parents=True)
        (out / "PROJ-1-notes").write_text("x")
        (out / "PROJ-1-link").symlink_to(out / "PROJ-1")
        self.assertEqual([p.name for p in workspace.ticket_folders_for(out, "proj-1")], ["PROJ-1", "PROJ-1-login"])
        self.assertEqual(workspace.ticket_folders_for(out, "PROJ-2"), [])
        for name in ("PROJ-2-speed", "PROJ-1-moved", "runs"):  # tickets/ holds them now; the top is read too
            (out / "tickets" / name).mkdir(parents=True)
        (out / "tickets/PROJ-2-link").symlink_to(out / "PROJ-1")
        got = lambda key: [p.relative_to(out).as_posix() for p in workspace.ticket_folders_for(out, key)]
        self.assertEqual(got("PROJ-2"), ["tickets/PROJ-2-speed"])
        self.assertEqual(got("PROJ-1"), ["PROJ-1", "PROJ-1-login", "tickets/PROJ-1-moved"])  # a conflict to name
        self.assertEqual(workspace.ticket_folders_for(out, "not a key"), [])
        self.assertEqual(workspace.ticket_folders_for(self.t / "nope", "PROJ-1"), [])


class TicketFolderCli(Base):
    """`qa-mem rundir --keys KEY [--title <text>] [--rename]`."""

    def setUp(self):
        super().setUp()
        self.out = workspace.project_dir(self.proj) / "qa-out"
        self.tix = self.out / "tickets"

    def test_rundir_names_a_ticket_folder_by_its_title_and_prints_only_its_path(self):
        self.config(jiraKeyPrefix="PROJ")
        code, out, err = cli("rundir", str(self.proj), "--keys", "123", "--title", "Login validation")
        self.assertEqual((code, out, err), (0, f"{self.tix / 'PROJ-123-login-validation'}\n", ""))
        (self.out / "PROJ-124").mkdir()  # a legacy folder at qa-out's top: moved into tickets/, said on stderr
        code, out, err = cli("rundir", str(self.proj), "--keys", "PROJ-124", "--title=Speed form")
        self.assertEqual((code, out), (0, f"{self.tix / 'PROJ-124-speed-form'}\n"))
        self.assertIn("moved PROJ-124 -> tickets/PROJ-124-speed-form", err)
        code, out, err = cli("rundir", str(self.proj), "--keys", "123", "--title", "Login form", "--rename")
        self.assertEqual((code, out), (0, f"{self.tix / 'PROJ-123-login-form'}\n"))
        self.assertIn("renamed PROJ-123-login-validation -> PROJ-123-login-form", err)
        self.assertEqual(cli("rundir", str(self.proj), "--keys", "123")[1], out)  # no title: the folder there
        for bad in (
            ("--keys", "PROJ-1", "--rename"),  # no name to move to
            ("--label", "x", "--rename"),
            ("--route", "/x", "--title", "t"),  # a title of a dated run's folder: --init-explore's plan only
            ("--keys", "PROJ-1", "--title", "t", "--init-explore"),
        ):
            with self.subTest(bad=bad):
                self.assertEqual(cli("rundir", str(self.proj), *bad)[:2], (2, ""))
        self.assertEqual(sorted(p.name for p in self.tix.iterdir()), ["PROJ-123-login-form", "PROJ-124-speed-form"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["tickets"])


class TicketFolderLife(Base):
    """ops.ticket_rundir: a ticket's folder is made once as tickets/<KEY>-<slug>, kept when the title changes, renamed
    only on request; a legacy bare <KEY> folder is upgraded, and one at qa-out's top moves into tickets/; two folders for
    one key, a link or a live run is refused, and nothing is deleted or overwritten."""

    def setUp(self):
        super().setUp()
        self.out = workspace.project_dir(self.proj) / "qa-out"
        self.tix = self.out / "tickets"

    def rundir(self, key, title=None, rename=False):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            run = ops.ticket_rundir(self.proj, key, title, rename)
        return run, err.getvalue()

    def test_made_once_then_kept_whatever_title_comes_later(self):
        run, err = self.rundir("PROJ-1", "Login validation")
        self.assertEqual((run, err), (self.tix / "PROJ-1-login-validation", ""))
        self.assertEqual(sorted(p.name for p in run.iterdir()), [".data"])
        run_folder.plan(run).write_text("{}")
        for title in ("Login validation", None, "Login form validation (reworded in Jira)"):
            with self.subTest(title=title):
                self.assertEqual(self.rundir("PROJ-1", title), (run, ""))  # no churn: links and tabs keep working
        self.assertEqual([p.name for p in self.tix.iterdir()], [run.name])
        moved, err = self.rundir("PROJ-1", "Login form validation", rename=True)
        self.assertEqual(moved, self.tix / "PROJ-1-login-form-validation")
        self.assertIn("renamed PROJ-1-login-validation -> PROJ-1-login-form-validation", err)
        self.assertEqual(run_folder.plan(moved).read_text(), "{}")
        self.assertEqual([p.name for p in self.tix.iterdir()], [moved.name])
        self.assertEqual(self.rundir("PROJ-1", "!!!", rename=True), (moved, ""))  # no slug: no name to move to

    def test_a_new_ticket_with_no_title_is_its_key_and_upgraded_once_a_title_comes(self):
        bare, _ = self.rundir("PROJ-2")
        self.assertEqual(bare, self.tix / "PROJ-2")
        (bare / "bugs").mkdir()
        (bare / "bugs/BUG-1.md").write_text("draft")
        self.assertEqual(self.rundir("PROJ-2", "")[0], bare)
        run, err = self.rundir("PROJ-2", "Incident list")
        self.assertEqual(run, self.tix / "PROJ-2-incident-list")
        self.assertIn("renamed PROJ-2 -> PROJ-2-incident-list", err)
        self.assertEqual((run / "bugs/BUG-1.md").read_text(), "draft")
        self.assertEqual(sorted(p.name for p in self.tix.iterdir()), ["PROJ-2-incident-list"])

    def test_a_folder_at_qa_outs_top_moves_into_tickets_on_its_next_rundir(self):
        for name in ("PROJ-7-speed-form", "PROJ-8"):
            (self.out / name / "bugs").mkdir(parents=True)
            (self.out / name / "bugs/BUG-1.md").write_text(name)
        run_folder.data(self.out / "2026-11-30-plan-x").mkdir(parents=True)  # a text plan stays at the top
        run, err = self.rundir("PROJ-7")
        self.assertEqual(run, self.tix / "PROJ-7-speed-form")  # its name kept: no title asked for another
        self.assertIn("moved PROJ-7-speed-form -> tickets/PROJ-7-speed-form", err)
        run, err = self.rundir("PROJ-8", "Incident list")  # a bare <KEY> takes its slug as it moves
        self.assertEqual(run, self.tix / "PROJ-8-incident-list")
        self.assertIn("moved PROJ-8 -> tickets/PROJ-8-incident-list", err)
        self.assertEqual((run / "bugs/BUG-1.md").read_text(), "PROJ-8")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["2026-11-30-plan-x", "tickets"])
        self.assertEqual(self.rundir("PROJ-8"), (run, ""))  # found in tickets/ from now on

    def test_a_ticket_in_both_tickets_and_the_top_is_a_conflict(self):
        run_folder.data(self.out / "PROJ-6").mkdir(parents=True)
        run_folder.data(self.tix / "PROJ-6-login").mkdir(parents=True)
        with self.assertRaisesRegex(core.BadInput, r"PROJ-6, tickets/PROJ-6-login"):
            self.rundir("PROJ-6", "Login")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["PROJ-6", "tickets"])
        (self.tix / "PROJ-9-x").symlink_to(self.t)  # a planted link in tickets/ too
        with self.assertRaisesRegex(core.BadInput, "not a folder"):
            self.rundir("PROJ-9")

    def test_two_folders_for_one_key_a_link_or_a_file_is_refused(self):
        for name in ("PROJ-1", "PROJ-1-old-title"):
            run_folder.data(self.out / name).mkdir(parents=True)
        for title in (None, "Old title", "New title"):
            with self.subTest(title=title), self.assertRaisesRegex(core.BadInput, "PROJ-1, PROJ-1-old-title"):
                self.rundir("PROJ-1", title, rename=True)
        (self.t / "elsewhere").mkdir()
        (self.out / "PROJ-3-x").symlink_to(self.t / "elsewhere")
        (self.out / "PROJ-4").mkdir()
        (self.out / "PROJ-4-login").write_text("x")  # the name the title would take
        for key in ("PROJ-3", "PROJ-4"):
            with self.subTest(key=key), self.assertRaisesRegex(core.BadInput, "not a folder"):
                self.rundir(key, "Login")
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()),
            ["PROJ-1", "PROJ-1-old-title", "PROJ-3-x", "PROJ-4", "PROJ-4-login"],  # and no empty tickets/
        )
        self.assertEqual(list((self.t / "elsewhere").iterdir()), [])

    def test_a_folder_a_live_run_works_in_is_not_renamed(self):
        for top in (self.tix, self.out):  # a folder in tickets/, and one at qa-out's top that would move
            run = top / "PROJ-5"
            run_folder.data(run).mkdir(parents=True)
            ops.marker_start(self.proj, run_dir=run, slug="form")
            with self.subTest(top=top.name), self.assertRaisesRegex(core.BadInput, "run is active in it"):
                self.rundir("PROJ-5", "Speed form")
            self.assertTrue(run.is_dir())
            self.assertEqual(self.rundir("PROJ-5")[0], run)  # reused where it is: no rename asked, no move mid-run
            ops.marker_start(self.proj, t=time.time() - 9 * 3600, run_dir=run, slug="form")  # expired
            self.assertEqual(self.rundir("PROJ-5", "Speed form")[0], self.tix / "PROJ-5-speed-form")
            shutil.rmtree(self.tix)

    def test_a_refused_or_postponed_move_makes_no_tickets_folder(self):
        run = self.out / "PROJ-6"
        run_folder.data(run).mkdir(parents=True)
        ops.marker_start(self.proj, run_dir=run, slug="form")
        with self.assertRaisesRegex(core.BadInput, "run is active in it"):
            self.rundir("PROJ-6", "Speed form")
        self.assertEqual(self.rundir("PROJ-6"), (run, ""))  # a run works in it: used where it is, moved later
        self.assertFalse((self.out / "tickets").exists())


class TicketFolderRename(Base):
    """A rename keeps every reference whole: the folder's REPORT.md (its acli paths), qa-out/README.md, the memory
    DB's draft paths and sightings; it never touches the brief and run files (their mtimes
    decide a re-dispatch) and makes no memory DB where there was none."""

    def setUp(self):
        super().setUp()
        self.proj = self.t / "qa_proj%x"  # LIKE would read _ and % as wildcards
        self.proj.mkdir()
        self.config(app="x", qaBaseUrl="https://qa.example", allowedHosts=["qa.example"])
        self.out = workspace.project_dir(self.proj) / "qa-out"

    def ticket(self):
        from support import PLAN1, RUN_FORM

        old = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN_FORM)])
        (old / "bugs/BUG-1.md").write_text("# Speed accepts 131\n")
        run_folder.brief(old, "form").write_text("route: /form\n")
        sib = self.rundir("2026-12-01-PROJ-1", plan=PLAN1)  # an older dated folder of the ticket: left alone
        return old, sib

    def test_every_reference_follows_the_folder(self):
        from qa_sdet import ingest, report

        old, sib = self.ticket()
        ingest.ingest_pending(self.out)
        report.write_report(old)
        report.write_report(sib)
        con = core.connect()
        con.execute(
            "INSERT INTO bugs(hash, draft_path) VALUES('decoy', ?)", (f"{self.t}/qa_projZZZx/qa-out/PROJ-1/b.md",)
        )
        con.execute("INSERT INTO bugs(hash, draft_path) VALUES('ten', ?)", (str(self.out / "PROJ-10/bugs/BUG-1.md"),))
        con.commit()
        self.assertIn(str(old / "bugs/BUG-1.md"), report.render_handoff(old))  # the handoff's acli path, as filed
        self.assertNotIn(str(old), (old / "REPORT.md").read_text())  # REPORT.md names no absolute path
        kept = {f: f.stat().st_mtime_ns for f in (run_folder.brief(old, "form"), run_folder.run_file(old, "form"))}
        sib_plan = run_folder.plan(sib)
        sib_mtime, sib_text = sib_plan.stat().st_mtime_ns, sib_plan.read_text()
        history = run_folder.history(old).read_text()
        with contextlib.redirect_stderr(io.StringIO()):
            new = ops.ticket_rundir(self.proj, "PROJ-1", "Speed limit form")  # moved into tickets/ as it is renamed
        self.assertEqual(new, self.out / "tickets/PROJ-1-speed-limit-form")
        self.assertFalse(old.exists())
        for f, ns in kept.items():
            self.assertEqual((new / f.relative_to(old)).stat().st_mtime_ns, ns, f.name)
        text = report.render_handoff(new)
        self.assertIn(str(new / "bugs/BUG-1.md"), text)
        self.assertNotIn(f"{old}/", text + (new / "REPORT.md").read_text())
        index = (self.out / "README.md").read_text()
        self.assertIn("(tickets/PROJ-1-speed-limit-form/REPORT.md)", index)
        self.assertNotIn("(PROJ-1/REPORT.md)", index)
        self.assertEqual(
            (sib_plan.read_text(), sib_plan.stat().st_mtime_ns), (sib_text, sib_mtime)
        )  # 0.37: no retest_of
        self.assertEqual(run_folder.history(new).read_text(), history)  # the same run: no second line
        rows = dict(con.execute("SELECT hash, draft_path FROM bugs").fetchall())
        self.assertEqual(rows.pop("decoy"), f"{self.t}/qa_projZZZx/qa-out/PROJ-1/b.md")
        self.assertEqual(rows.pop("ten"), str(self.out / "PROJ-10/bugs/BUG-1.md"))
        self.assertEqual(list(rows.values()), [str(new / "bugs/BUG-1.md")])
        srcs = [r[0] for r in con.execute("SELECT src FROM sightings")]
        self.assertEqual(srcs, [str(run_folder.run_file(new, "form"))])
        con.close()

    def test_no_memory_db_is_made_by_a_rename(self):
        self.ticket()
        db = Path(os.environ["QA_MEM_DB"])
        self.assertFalse(db.exists())
        with contextlib.redirect_stderr(io.StringIO()):
            ops.ticket_rundir(self.proj, "PROJ-1", "Speed limit form")
        self.assertFalse(db.exists())

    def test_move_db_paths_updates_an_open_connection_and_skips_missing_db_without_one(self):
        from qa_sdet import ingest

        old, _ = self.ticket()
        new = self.out / "archive/PROJ-1"
        db = Path(os.environ["QA_MEM_DB"])
        self.assertFalse(db.exists())
        bug_memory.move_paths(old, new)  # con=None and no DB file yet: creates nothing
        self.assertFalse(db.exists())
        ingest.ingest_pending(self.out)
        con = core.connect()
        try:
            con.execute(
                "INSERT INTO bugs(hash, draft_path) VALUES('decoy', ?)", (f"{self.t}/qa_projZZZx/qa-out/PROJ-1/b.md",)
            )
            con.execute(
                "INSERT INTO bugs(hash, draft_path) VALUES('ten', ?)", (str(self.out / "PROJ-10/bugs/BUG-1.md"),)
            )
            con.commit()
            bug_memory.move_paths(old, new, con=con)
            rows = dict(con.execute("SELECT hash, draft_path FROM bugs").fetchall())
            self.assertEqual(rows.pop("decoy"), f"{self.t}/qa_projZZZx/qa-out/PROJ-1/b.md")
            self.assertEqual(rows.pop("ten"), str(self.out / "PROJ-10/bugs/BUG-1.md"))
            self.assertEqual(list(rows.values()), [str(new / "bugs/BUG-1.md")])
            srcs = [r[0] for r in con.execute("SELECT src FROM sightings")]
            self.assertEqual(srcs, [str(run_folder.run_file(new, "form"))])
        finally:
            con.close()


class Teardown(Closing):
    """`qa-mem teardown <project> <run-folder> <slug> [--no-index]`: the coordinator's one call after each explorer (the
    close's rescue, marker stop, the report in one pass, prune, next-action), printing what it needs to read instead of
    REPORT.md."""

    def setUp(self):
        super().setUp()
        run_folder.plan(self.d).write_text(json.dumps(PLAN1))
        (self.d / "scratch").mkdir()
        (self.d / "scratch" / "x.txt").write_text("x")
        self.dispatch(extra="MAY CHANGE: nothing (the user approved no change)\n")
        self.logs(requests=self.FAILED)  # an app signal: the report reads the user's ignored ones from the memory DB

    FAILED = "1. [GET] https://qa.example.com/api/zones => [500] Internal Server Error\n"

    def down(self, *extra, status="COMPLETED"):
        """(exit code, what it printed, the rescue's browser calls: 1 for the signals saved, 1 for the close)."""
        self.run_file(**{**RUN1, "status": status})
        b = Browser()
        code, out = self.teardown(*extra, browser=b)
        return code, out, b.saved() + b.closed()

    def test_one_call_stops_the_marker_reports_prunes_and_says_what_next(self):
        code, out, closing = self.down()
        self.assertEqual(code, 0, out)
        self.assertFalse((self.home / ".active").exists())
        self.assertTrue((self.d / "REPORT.md").is_file())
        self.assertTrue((self.proj / "qa-out/README.md").is_file())
        self.assertFalse((self.d / "scratch").exists())  # pruned
        text = (self.d / "REPORT.md").read_text()
        self.assertIn(report.report_digest(text), out)  # REPORT.md's title, result line and What to do next
        self.assertIn("## What to do next", out)
        self.assertNotIn("## Tests", out)  # the digest, not the whole report
        handoff = report.render_handoff(self.d)
        self.assertIn(handoff.split("\n\n")[1], out)  # the handoff's status line
        self.assertIn("## What to do", out)
        self.assertIn(f"REPORT: {self.d / 'REPORT.md'}", out)
        nxt = json.loads(out.strip().splitlines()[-1].removeprefix("next-action: "))
        self.assertEqual(nxt["action"], "continue")
        self.assertEqual(
            closing, 0
        )  # 0.42: a finished run keeps the browser warm for the next run, its sign-in with it
        self.assertIn("the browser stays warm", out)

    def test_the_browser_stays_warm_unless_the_explorer_crashed_or_the_sign_in_died(self):
        """A healthy browser stays open after every page and every run (the next page-start, or the next run, reuses
        it with its sign-in); a page that never finished (its browser state is unknown) or a dead sign-in
        (next-action recover_sso: qa-login starts clean) closes it."""
        from qa_sdet import runstate

        for extra in ((), ("--no-index",)):
            code, out, closing = self.down(*extra)
            self.assertEqual((code, closing), (0, 0), out)
        for action in ("abort", "continue"):  # an app that is down: the sign-in is fine
            with mock.patch.object(runstate, "next_action", return_value={"action": action, "block_scope": "page"}):
                self.assertEqual(self.down()[2], 0)
        expired = {"action": "recover_sso", "block_scope": "session", "reason": "x"}
        with mock.patch.object(runstate, "next_action", return_value=expired):
            self.assertEqual(self.down("--no-index")[2], 1)
        self.assertEqual(self.down("--no-index", status="INCOMPLETE")[2], 2)  # saved and closed

    def test_no_index_leaves_the_qa_out_index_alone(self):
        self.assertEqual(self.down("--no-index")[0], 0)
        self.assertTrue((self.d / "REPORT.md").is_file())
        self.assertFalse((self.proj / "qa-out/README.md").exists())

    def test_an_explorer_that_ended_without_finish_gets_its_signals_saved_and_its_browser_closed(self):
        code, out, closing = self.down(status="INCOMPLETE")
        self.assertEqual((code, closing), (0, 2), out)
        self.assertEqual(self.doc()["status"], "INCOMPLETE")

    def test_the_report_reads_the_run_once(self):
        from qa_sdet import ingest, results, signals

        for call in (report.write_report, report.write_report_with_handoff, lambda run: self.down()):
            self.run_file(**RUN1)
            with (
                mock.patch.object(results, "load_run", wraps=results.load_run) as loads,
                mock.patch.object(signals, "triage_signals", wraps=signals.triage_signals) as triage,
                mock.patch.object(core, "connect_ro", wraps=core.connect_ro) as opened,
                mock.patch.object(ingest, "ingest_pending", return_value=0),  # teardown's own read, after the report
            ):
                call(self.d)
            self.assertEqual((loads.call_count, triage.call_count), (1, 1), call)  # one run file
            self.assertLessEqual(opened.call_count, 1, call)  # the memory DB, read-only, at most once

    def test_a_secret_in_a_signal_log_never_reaches_the_report(self):
        """Found in review: the report took teardown's triage, made before the run's files were scrubbed, and the
        triage masks a secret-shaped value but not one a JSON key names (`"password": …`), which the file scrub
        does: a console error that quoted a request body put its password in REPORT.md. Memory's scrub pass after the
        report (time-boxed, best effort) is left out: the report must not need it."""
        from qa_sdet import ingest

        self.logs(requests=self.FAILED, console='[error] Login failed: {"password": "tiger-lily-42"}\n')
        with mock.patch.object(ingest, "ingest_pending", return_value=0):
            code, out, _ = self.down()
        self.assertEqual(code, 0, out)
        self.assertIn("Login failed", (self.d / "REPORT.md").read_text())  # the signal is there, its value masked
        for said in ((self.d / "REPORT.md").read_text(), out):
            self.assertNotIn("tiger-lily-42", said)

    def test_107_teardown_refuses_while_another_run_or_slug_is_live(self):
        """#107: tearing down an earlier folder or another slug must not stop the live run's marker or close its browser."""
        other = self.proj / "qa-out/tickets/PROJ-2-other"
        run_folder.data(other).mkdir(parents=True)
        run_folder.plan(other).write_text(json.dumps(PLAN1))
        ops.marker_start(self.proj, run_dir=other, slug="form")
        self.run_file(**{**RUN1, "status": "INCOMPLETE"})
        b = Browser()
        with FakeBrowser(b):
            code, out, err = cli("teardown", str(self.proj), str(self.d), "form", "--no-index")
        self.assertEqual(code, 2, out + err)
        self.assertIn("another run is live", out + err)
        self.assertTrue((self.proj / "qa-out/.active").is_file())
        self.assertEqual(b.saved() + b.closed(), 0)
        # Same run folder, different slug is also refused
        ops.marker_start(self.proj, run_dir=self.d, slug="list")
        with FakeBrowser(b):
            code, out, err = cli("teardown", str(self.proj), str(self.d), "form", "--no-index")
        self.assertEqual(code, 2, out + err)
        self.assertIn("another run is live", out + err)
        self.assertTrue((self.proj / "qa-out/.active").is_file())
        self.assertEqual(b.saved() + b.closed(), 0)

    def test_repeat_blocked_case_increments_and_prints_diagnosis_in_teardown(self):
        """Item E: when a case stays BLOCKED across attempts, carry_prior increments blocked_attempts (idempotently
        across keep=True/False, resetting on PASS) and teardown prints REPEAT BLOCKED with recent run denial counts."""
        from qa_sdet import plugin_log, results

        # Attempt 1 ended BLOCKED on TC-1; prior copy simulates a re-dispatch of TC-1
        prior_run = {
            **RUN1,
            "run_id": "ticket-form-20261208-1000",
            "cases": [{"id": "TC-1", "status": "BLOCKED", "blocked_by": "rule", "notes": "time verification denied"}],
        }
        run_folder.prior(self.d, "form").write_text(
            json.dumps({"given": ["TC-1"], "ran": "2026-12-08", "run": prior_run})
        )
        attempt2 = {
            **RUN1,
            "run_id": "ticket-form-20261208-1010",
            "cases": [{"id": "TC-1", "status": "BLOCKED", "blocked_by": "rule", "notes": "time verification denied"}],
        }
        self.run_file(**attempt2)
        # Idempotent across keep=True (SubagentStop) then keep=False (teardown)
        results.carry_prior(self.d, "form", keep=True)
        self.assertEqual(self.doc()["cases"][0]["blocked_attempts"], 2)
        results.carry_prior(self.d, "form", keep=False)
        self.assertEqual(self.doc()["cases"][0]["blocked_attempts"], 2)

        # Log a guard denial for this run so teardown surfaces the plugin-log count
        plugin_log.append_event(
            self.proj, "denial", {"run": self.d.name, "slug": "form", "reason": "TZ=America/Chicago date blocked"}
        )
        b = Browser()
        code, out = self.teardown(browser=b)
        self.assertEqual(code, 0, out)
        self.assertIn("REPEAT BLOCKED: TC-1 (2x, blocked_by=rule: time verification denied)", out)
        self.assertIn("1 denial(s)", out)
        self.assertIn("qa-mem plugin-log note --kind bug", out)
        # next-action remains the last line
        self.assertTrue(out.strip().splitlines()[-1].startswith("next-action: "))

        # Attempt 3 ending PASS resets blocked_attempts
        run_folder.prior(self.d, "form").write_text(
            json.dumps({"given": ["TC-1"], "ran": "2026-12-08", "run": self.doc()})
        )
        self.run_file(
            **{
                **RUN1,
                "run_id": "ticket-form-20261208-1020",
                "cases": [{"id": "TC-1", "status": "PASS", "notes": "deleted"}],
            }
        )
        results.carry_prior(self.d, "form", keep=False)
        self.assertNotIn("blocked_attempts", self.doc()["cases"][0])

    def test_only_a_run_never_closed_is_rescued(self):
        """The rescue fires on a run file missing, an earlier attempt's, with no status or INCOMPLETE: a run closed
        COMPLETED or BLOCKED, or one with a status no tool writes, keeps its browser."""
        for status, rescued in (("INCOMPLETE", 2), ("", 2), ("COMPLETED", 0), ("BLOCKED", 0), ("DONE", 0)):
            self.assertEqual(self.down("--no-index", status=status)[2], rescued, status)

    def test_a_merge_that_fails_holds_no_rescue_back(self):  # found in review: teardown caught OSError only
        from qa_sdet import results

        real, calls = results._merge_prior, []

        def merge(*a, **k):  # teardown's own merge fails; the report's goes through
            calls.append(a)
            if len(calls) == 1:
                raise ValueError("bad prior copy")
            return real(*a, **k)

        with mock.patch.object(results, "_merge_prior", side_effect=merge):
            code, out, rescued = self.down(status="INCOMPLETE")
        self.assertEqual((code, rescued), (0, 2), out)

    def test_teardown_saves_a_run_no_stop_hook_saved_to_memory(self):  # an explorer that ended without its stop
        from qa_sdet import ingest

        with mock.patch.object(ingest, "ingest_pending", wraps=ingest.ingest_pending) as saved:
            self.down()
        saved.assert_called_once()
        self.assertEqual(Path(saved.call_args.args[0]).resolve(), self.d.resolve())
        self.assertTrue(self.f.with_name(self.f.name + ".ingested").exists())

    def test_the_digest_is_the_reports_result_line_and_what_to_do_next(self):
        text = "# X\n\n**FAILED** · 1 of 2 tests passed · 1 bug\n\n## What to do next\n\n1. B\n\n## Tests\n\nC\n"
        self.assertEqual(
            report.report_digest(text), "# X\n\n**FAILED** · 1 of 2 tests passed · 1 bug\n\n## What to do next\n\n1. B"
        )
        clean = "# X\n\n**PASSED** · 2 of 2 tests passed · no bugs\n\n## Tests\n\nC\n"
        self.assertEqual(report.report_digest(clean), "# X\n\n**PASSED** · 2 of 2 tests passed · no bugs")
        self.assertEqual(
            report.report_digest("# QA report: x\n\n_Could not render_\n"), "# QA report: x\n\n_Could not render_"
        )

    def test_stale_run_file_from_earlier_attempt_triggers_crash_cleanup_and_missing_summary(self):
        """Re-dispatched route where the explorer stopped without writing a new run-<slug>.json: teardown treats the
        older COMPLETED run file as missing (saves signals, closes browser, and logs MISSING in plugin-log)."""
        self.run_file(**{**RUN1, "run_id": "ticket-form-1"})
        old = time.time() - 300
        os.utime(self.f, (old, old))
        self.dispatch(rid="ticket-form-2", extra="MAY CHANGE: nothing\n")
        b = Browser()
        code, out = self.teardown(browser=b)
        self.assertEqual(code, 0, out)
        self.assertEqual((b.saved(), b.closed()), (True, True))
        summaries = [
            r
            for r in map(json.loads, (self.home / "plugin-log.jsonl").read_text().splitlines())
            if r["type"] == "run_summary"
        ]
        self.assertEqual((summaries[-1]["status"], summaries[-1]["missing_run_file"]), ("MISSING", True))

    def test_usage(self):
        for args in ((), (str(self.proj),), (str(self.proj), str(self.d)), (str(self.proj), str(self.t), "form")):
            self.assertEqual(cli("teardown", *args)[0], 2, args)


class CrashedAttempt(Base):
    """A route dispatched again after its explorer's session died before its stop hook or teardown ingested its run
    file. Found by audit: the new attempt started a fresh run file over the earlier one, and carry_prior merges back
    only its cases, bugs, questions and changes, so that attempt's facts, locators, coverage and blind spots never
    reached memory."""

    def setUp(self):
        super().setUp()
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        self.run = ops.make_rundir(self.proj, "explore-form")
        ops.init_explore_plan(self.run, "/form", "/form")

    def test_the_earlier_attempts_page_knowledge_reaches_memory(self):
        from qa_sdet import ingest, results, runfile

        first = {  # the run file starts INCOMPLETE: its explorer never called finish
            "facts": [{"text": "Speed takes 0 to 130", "kind": "rule", "source": "observed"}],
            "coverage": [{"target": "Speed", "heuristic": "boundary", "result": "pass"}],
            "locators": [{"name": "Save", "locator": "getByRole('button', { name: 'Save' })"}],
            "not_tested": [{"category": "not_reached", "text": "the map panel"}],
            "bugs": [{"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved", "severity": "HIGH"}],
        }
        con = core.connect()
        try:
            slug = ops.dispatch(con, self.run, "/form")["slug"]
            runfile.merge(self.run, slug, json.dumps(first))
            ops.dispatch(con, self.run, "/form")  # its session died: no stop hook, no teardown
            runfile.merge(self.run, slug, json.dumps({"facts": [{"text": "Save needs a name", "kind": "rule"}]}))
        finally:
            con.close()
        results.carry_prior(self.run, slug, keep=True)  # the second explorer's stop hook
        ingest.ingest_pending(self.run)
        with FakeBrowser(Browser(is_open=False)):
            code, out, err = cli("teardown", str(self.proj), str(self.run), slug, "--no-index")
        self.assertEqual(code, 0, out + err)
        con = core.connect()
        try:
            col = lambda sql: sorted(r[0] for r in con.execute(sql))
            self.assertEqual(
                col("SELECT text FROM facts WHERE page='/form'"), ["Save needs a name", "Speed takes 0 to 130"]
            )
            self.assertEqual(col("SELECT target FROM coverage WHERE page='/form'"), ["Speed"])
            self.assertEqual(col("SELECT name FROM locators WHERE page='/form'"), ["Save"])
            self.assertEqual(col("SELECT text FROM blind_spots WHERE page='/form'"), ["the map panel"])
            self.assertEqual(len(col("SELECT id FROM runs")), 2)  # each attempt once
            # the bug the earlier attempt saw, carried into the new file under its run id: one sighting
            self.assertEqual(col("SELECT seen_count FROM bugs"), [1])
            self.assertEqual(len(col("SELECT hash FROM sightings")), 1)
        finally:
            con.close()


class Marker(Base):
    """`qa-mem marker`: the run marker the guard reads."""

    def test_start_then_stop(self):
        code, out, _ = cli("marker", "start", str(self.proj))
        m = json.loads((self.home / ".active").read_text())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), m)
        self.assertEqual(sorted(m), ["expires", "faults"])  # no budget, deadline or turn count
        self.assertIs(m["faults"], False)
        self.assertAlmostEqual(m["expires"], time.time() + 8 * 3600, delta=5)
        cli("marker", "start", str(self.proj), "--faults")
        self.assertIs(json.loads((self.home / ".active").read_text())["faults"], True)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), [".active"])  # no temp file left
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        (self.home / ".active.progress").write_text("x")
        self.assertEqual(cli("marker", "stop", str(self.proj))[0], 0)
        self.assertEqual([p.name for p in self.home.iterdir()], [])
        self.assertEqual(cli("marker", "stop", str(self.proj))[0], 0)  # already gone: fine

    def start_run(self, slug="form"):
        d = self.proj / "qa-out/2026-11-25-PROJ-1"
        run_folder.data(d).mkdir(parents=True, exist_ok=True)
        return d, ops.marker_start(self.proj, run_dir=d, slug=slug)["expires"]

    def lines(self, e, *recs):
        with (self.home / ".active.progress").open("a") as f:
            f.writelines(json.dumps({"e": e, **r}) + "\n" for r in recs)

    def summaries(self):
        log = self.home / "plugin-log.jsonl"
        return [r for r in map(json.loads, log.read_text().splitlines()) if r["type"] == "run_summary"]

    def test_stop_keeps_the_runs_trace_beside_its_run_file(self):
        """The hooks' lines of this run move to <run-folder>/.data/trace-<slug>.jsonl: a resumed route adds to them."""
        d, e = self.start_run()
        self.lines(e - 1, {"t": "pw", "ts": 1})  # an older run's line
        self.lines(e, {"t": "q", "ts": 2, "d": "a", "k": "k1"}, {"t": "pw", "ts": 3, "k": "k1"})
        with (self.home / ".active.progress").open("a") as f:
            f.write("{oops\n")
        ops.marker_stop(self.proj)
        trace = run_folder.trace(d, "form")
        self.assertEqual([r["ts"] for r in map(json.loads, trace.read_text().splitlines())], [2, 3])
        self.assertEqual(stat.S_IMODE(trace.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in (self.proj / "qa-out").iterdir()), [d.name, "plugin-log.jsonl"])
        _, e2 = self.start_run()  # the route resumed
        self.lines(e2 + 1, {"t": "q", "ts": 4})
        self.lines(e2, {"t": "q", "ts": 5})
        ops.marker_stop(self.proj)
        self.assertEqual([r["ts"] for r in map(json.loads, trace.read_text().splitlines())], [2, 3, 5])

    def test_the_kept_trace_holds_verbs_not_what_was_typed(self):
        """A line's `s` is the verb and its first argument while the run needs it (the stuck nudge); the argument can be
        a word of page text or a typed value, so the trace that stays keeps the verb only."""
        d, e = self.start_run()
        self.lines(
            e, {"t": "pw", "ts": 1, "s": "find 'Saved", "k": "k1"}, {"t": "pw", "ts": 2, "s": "close", "k": "k2"}
        )
        self.lines(e, {"t": "n", "n": "stuck", "s": "fill e5"})
        ops.marker_stop(self.proj)
        kept = run_folder.trace(d, "form").read_text()
        self.assertEqual([r.get("s") for r in map(json.loads, kept.splitlines())], ["find", "close", "fill"])
        self.assertNotIn("Saved", kept)

    def test_a_crawl_or_a_planted_link_leaves_no_trace(self):
        ops.marker_start(self.proj)  # a crawl: no run file to keep it beside
        self.lines(1, {"t": "o"})
        ops.marker_stop(self.proj)
        self.assertEqual([p.name for p in self.home.iterdir()], [])
        victim = self.t / "victim.txt"
        victim.write_text('{"e": 1}\n')
        d, e = self.start_run()
        (self.home / ".active.progress").symlink_to(victim)
        ops.marker_stop(self.proj)
        self.assertFalse(run_folder.trace(d, "form").exists())
        self.assertFalse((self.home / ".active.progress").is_symlink())
        _, e = self.start_run()
        self.lines(e, {"t": "o", "ts": 1})
        run_folder.trace(d, "form").symlink_to(victim)  # never written through
        ops.marker_stop(self.proj)
        self.assertEqual(victim.read_text(), '{"e": 1}\n')
        self.assertFalse((self.home / ".active.progress").exists())

    def test_the_run_summary_has_the_traces_totals(self):
        """Where a run's time went: the guard's approvals, Claude Code's own check, the model, and after the cases."""
        _, e = self.start_run()
        self.lines(
            e,
            {"t": "q", "ts": 100.0, "d": "a", "k": "k1", "id": "i1"},
            {"t": "q", "ts": 100.25, "d": "c", "w": "jq", "k": "k5", "id": "i5"},  # in parallel with i1
            {"t": "pw", "ts": 100.5, "k": "k1", "id": "i1", "ok": 1, "p": 1},
            {"t": "o", "ts": 101.0, "k": "k5", "id": "i5", "p": 0},
            {"t": "q", "ts": 102.0, "d": "c", "w": "jq", "k": "k2"},  # no ids: paired by key
            {"t": "n", "n": "slow:jq"},
            {"t": "o", "ts": 107.5, "k": "k2", "p": 0},
            {"t": "q", "ts": 108.0, "d": "d", "w": "playwright-cli goto to non-allowlisted host", "k": "k3"},
            {"t": "w", "ts": 110.0, "p": 1, "f": "run"},  # an older trace's after-the-cases mark: a result like any
            {"t": "q", "ts": 111.0, "d": "c", "w": "a loop", "k": "k4", "id": "i4"},
            {"t": "pw", "ts": 116.0, "k": "k4", "id": "i4", "ok": 1, "p": 0},
        )
        ops.marker_stop(self.proj)
        (s,) = self.summaries()
        self.assertEqual(s["turns"], 5)  # the results, never the request lines or nudges
        self.assertEqual(
            {k: s[k] for k in ("calls", "approved", "unapproved", "denied", "approved_s", "unapproved_s")},
            {"calls": 5, "approved": 1, "unapproved": 3, "denied": 1, "approved_s": 0.5, "unapproved_s": 11.25},
        )
        self.assertEqual(s["model_s"], 1.0 + 0.5 + 1.0)  # each request after the last result; parallel ones add none
        self.assertEqual(s["denials"], {"playwright-cli goto to non-allowlisted host": 1})
        self.assertEqual(s["blockers"], {"jq": 2, "a loop": 1})
        self.assertNotIn("after_cases_s", s)

    def test_the_run_summary_times_each_verb_and_names_the_run_id(self):
        """Per-verb time and failures from the paired request and result lines (a chain's time split between its
        verbs, its failure its last verb's), the trace's span and failed calls; never a call's arguments."""
        d = self.proj / "qa-out/2026-11-25-PROJ-1"
        run_folder.data(d).mkdir(parents=True, exist_ok=True)
        e = ops.marker_start(self.proj, run_dir=d, slug="form", run_id="ticket-form-20261125-1000")["expires"]
        self.lines(
            e,
            {"t": "q", "ts": 100.0, "d": "a", "k": "k1", "id": "i1"},
            {"t": "pw", "ts": 102.0, "k": "k1", "id": "i1", "ok": 1, "s": "click e5", "v": "click"},
            {"t": "q", "ts": 103.0, "d": "a", "k": "k2", "id": "i2"},
            {"t": "pw", "ts": 104.0, "k": "k2", "id": "i2", "ok": 0, "s": "click e9", "v": "click"},
            {"t": "q", "ts": 105.0, "d": "a", "k": "k3", "id": "i3"},
            {"t": "o", "ts": 105.5, "k": "k3", "id": "i3", "ok": 1, "v": "qa-mem:case"},
            {"t": "q", "ts": 106.0, "d": "c", "w": "a loop", "k": "k4", "id": "i4"},
            {
                "t": "pw",
                "ts": 110.0,
                "k": "k4",
                "id": "i4",
                "ok": 0,
                "s": "fill e1 'Depot North'",
                "v": "fill snapshot",
            },
            {"t": "pw", "ts": 110.5, "k": "k9", "ok": 1, "s": "goto x", "v": "goto"},  # no request line: no time
            {"t": "w", "ts": 111.0, "p": 1},  # a Write: no verb
        )
        ops.marker_stop(self.proj)
        (s,) = self.summaries()
        self.assertEqual((s["run_id"], s["trace_s"], s["fail_calls"]), ("ticket-form-20261125-1000", 11.0, 2))
        self.assertEqual(
            s["verbs"],
            {
                "click": {"n": 2, "s": 3.0, "fail": 1},
                "fill": {"n": 1, "s": 2.0, "fail": 0},
                "snapshot": {"n": 1, "s": 2.0, "fail": 1},
                "qa-mem:case": {"n": 1, "s": 0.5, "fail": 0},
                "goto": {"n": 1, "s": 0, "fail": 0},
            },
        )
        self.assertEqual(list(s["verbs"]), ["click", "fill", "snapshot", "qa-mem:case", "goto"])  # most time first
        self.assertNotIn("Depot", json.dumps(s))

    def test_model_time_counts_each_wait_for_the_model_once(self):
        """Calls sent together after one result, or the call after a denied one, add the model's time once."""
        _, e = self.start_run()
        self.lines(
            e,
            {"t": "pw", "ts": 10.0, "k": "k0", "id": "i0", "ok": 1, "p": 1},
            {"t": "q", "ts": 11.0, "d": "a", "k": "k1", "id": "i1"},  # two calls in one message: 1 s of thinking
            {"t": "q", "ts": 11.1, "d": "a", "k": "k2", "id": "i2"},
            {"t": "pw", "ts": 12.0, "k": "k1", "id": "i1", "ok": 1, "p": 1},
            {"t": "pw", "ts": 12.2, "k": "k2", "id": "i2", "ok": 1, "p": 1},
            {"t": "q", "ts": 14.2, "d": "d", "w": "rule", "k": "k3", "id": "i3"},  # 2 s, then denied at once
            {"t": "q", "ts": 17.2, "d": "a", "k": "k4", "id": "i4"},  # 3 s more after the denial
            {"t": "pw", "ts": 18.0, "k": "k4", "id": "i4", "ok": 1, "p": 1},
        )
        ops.marker_stop(self.proj)
        (s,) = self.summaries()
        self.assertEqual(s["model_s"], 1.0 + 2.0 + 3.0)

    def test_the_run_summary_counts_snapshots_output_bytes_and_image_reads_and_nothing_else_moves(self):
        """What filled the explorer's prompt: snapshots by how they were taken (`sn`), the bytes browser calls printed
        (`rb`) and the images it read (`t` img). An image read is no call, no turn and no time; a trace from before
        them (no sn, rb or img) has none of the new totals."""
        old = [
            {"t": "q", "ts": 10.0, "d": "a", "k": "k1", "id": "i1"},
            {"t": "pw", "ts": 11.0, "k": "k1", "id": "i1", "ok": 1, "v": "snapshot"},
            {"t": "q", "ts": 13.0, "d": "a", "k": "k2", "id": "i2"},
            {"t": "pw", "ts": 14.0, "k": "k2", "id": "i2", "ok": 1, "v": "snapshot snapshot"},
            {"t": "q", "ts": 15.0, "d": "a", "k": "k3", "id": "i3"},
            {"t": "o", "ts": 15.5, "k": "k3", "id": "i3", "ok": 1, "v": "qa-mem:case"},
        ]
        new = [dict(r) for r in old]
        new[1] |= {"sn": {"inline": 1}, "rb": 40000}
        new[3] |= {"sn": {"scoped": 1, "boxes": 1, "file": 1}, "rb": 900}
        new[5] |= {"rb": 7}  # not a browser call: its size is no browser output
        img = {"t": "img", "ts": 0.0}
        new = [img | {"ts": 5.0}, *new[:2], img | {"ts": 12.0}, img | {"ts": 12.5}, *new[2:], img | {"ts": 99.0}]
        for recs in (old, new):
            _, e = self.start_run()
            self.lines(e, *recs)
            ops.marker_stop(self.proj)
        before, after = self.summaries()
        added = {"image_reads": 4, "pw_bytes": 40900, "pw_max_bytes": 40000}
        added["snapshots"] = {"inline": 1, "scoped": 1, "boxes": 1, "file": 1}
        self.assertEqual(set(before) & {*added}, set())
        self.assertEqual({k: after[k] for k in added}, added)
        same = lambda s: {k: v for k, v in s.items() if k not in {*added, "duration_s", "ts"}}  # ts: the log's time
        self.assertEqual(same(after), same(before))
        self.assertEqual((after["turns"], after["calls"], after["model_s"], after["trace_s"]), (3, 3, 3.0, 5.5))

    def test_the_run_summary_counts_the_holds_logged_in_its_run(self):
        """A hold the guard logged (hooks/guard_log.log_hold) names the live run: by its run id, else its folder and
        page. Another run's, or one logged outside a run, is not this run's."""
        from qa_sdet import plugin_log

        d = self.proj / "qa-out/2026-11-25-PROJ-1"
        run_folder.data(d).mkdir(parents=True, exist_ok=True)
        ops.marker_start(self.proj, run_dir=d, slug="form", run_id="ticket-form-20261125-1000")
        hold = lambda **run: plugin_log.append_event(self.home, "hold", {"agent": "main", "held": "x", **run})
        hold(run=d.name, slug="form", run_id="ticket-form-20261125-1000")
        hold(run=d.name, slug="form", run_id="ticket-form-20261125-1000")
        hold(run=d.name, slug="form", run_id="ticket-form-20261124-0900")  # an earlier run of the page
        hold()  # outside a run
        plugin_log.append_event(self.home, "denial", {"run": d.name, "run_id": "ticket-form-20261125-1000"})
        ops.marker_stop(self.proj)
        _, e = self.start_run()  # a marker from before run_id: its folder and page
        hold(run=d.name, slug="form")
        hold(run=d.name, slug="list")
        ops.marker_stop(self.proj)
        self.assertEqual([s["holds"] for s in self.summaries()], [2, 1])

    def test_a_run_without_a_trace_or_a_checkpoint_has_zero_totals(self):
        self.start_run()
        ops.marker_stop(self.proj)
        (s,) = self.summaries()
        self.assertEqual(
            {k: s[k] for k in ("calls", "approved_s", "unapproved_s", "model_s")},
            {"calls": 0, "approved_s": 0, "unapproved_s": 0, "model_s": 0},
        )
        self.assertEqual((s["denials"], s["blockers"], s["verbs"], s["trace_s"], s["fail_calls"]), ({}, {}, {}, 0, 0))
        self.assertNotIn("run_id", s)  # a marker from before run_id

    def test_run_summary_scopes_audit_issues_to_this_slug_only(self):
        """In a multi-page ticket folder, another page's bug draft with audit issues must not be counted on a page with
        zero bugs (or on a different slug's summary)."""
        d = self.proj / "qa-out/tickets/PROJ-1-multi"
        run_folder.data(d).mkdir(parents=True)
        (d / "bugs").mkdir()
        (d / "bugs/BUG-1.md").write_text("# Broken\n\nNo sections here\n")
        run_folder.run_file(d, "pagea").write_text(
            json.dumps(
                {
                    "run_id": "ticket-pagea-1",
                    "mode": "ticket",
                    "target": "/pagea",
                    "status": "COMPLETED",
                    "build": "1.0",
                    "bugs": [
                        {
                            "route": "/pagea",
                            "title": "Broken",
                            "severity": "HIGH",
                            "classification": "CONFIRMED",
                            "draft_path": "bugs/BUG-1.md",
                        }
                    ],
                }
            )
        )
        run_folder.run_file(d, "pageb").write_text(
            json.dumps(
                {
                    "run_id": "ticket-pageb-1",
                    "mode": "ticket",
                    "target": "/pageb",
                    "status": "COMPLETED",
                    "build": "1.0",
                    "bugs": [],
                }
            )
        )
        ops.marker_start(self.proj, run_dir=d, slug="pageb", run_id="ticket-pageb-1")
        ops.marker_stop(self.proj)
        ops.marker_start(self.proj, run_dir=d, slug="pagea", run_id="ticket-pagea-1")
        ops.marker_stop(self.proj)
        by_slug = {s["slug"]: s for s in self.summaries()}
        self.assertEqual((by_slug["pageb"]["bugs_found"], by_slug["pageb"]["audit_issues"]), (0, 0))
        self.assertEqual(by_slug["pagea"]["bugs_found"], 1)
        self.assertGreater(by_slug["pagea"]["audit_issues"], 0)

    def test_bad_input(self):
        for argv in (
            ("marker",),
            ("marker", "go", str(self.proj)),
            ("marker", "start", str(self.proj), "--bogus"),
            ("marker", "start", str(self.proj), "--budget", "5"),  # the run limits are gone
            ("marker", "start", str(self.proj), "--api-writes"),  # and api-probe's writes
            ("marker", "start", str(self.proj), "--minutes", "5"),
            ("marker", "start", str(self.proj), "--max-turns", "5"),
        ):
            self.assertEqual(cli(*argv)[0], 2, argv)
        self.assertFalse((self.home / ".active").exists())

    def test_stop_on_a_missing_project_is_an_error(self):  # `marker stop /typo` said "marker removed"
        code, out, err = cli("marker", "stop", str(self.t / "nope"))
        self.assertEqual(code, 2)
        self.assertNotIn("marker removed", out)

    def test_missing_project_is_not_created(self):  # marker start /typo made /typo/qa-out
        self.assertEqual(cli("marker", "start", str(self.t / "nope" / "proj"))[0], 2)
        self.assertFalse((self.t / "nope").exists())


class Prune(Base):
    """ops.prune (teardown's): old snapshot files and a run's temp files."""

    def test_old_regular_files_only(self):
        cli_dir = self.proj / ".playwright-cli"
        cli_dir.mkdir()
        old = time.time() - 8 * 86400
        (cli_dir / "old.yml").write_text("x")
        os.utime(cli_dir / "old.yml", (old, old))
        (cli_dir / "new.yml").write_text("x")
        outside = self.t / "outside.txt"
        outside.write_text("keep")
        os.utime(outside, (old, old))
        (cli_dir / "link").symlink_to(outside)
        os.utime(cli_dir / "link", (old, old), follow_symlinks=False)
        self.assertEqual(ops.prune(self.proj), 1)  # teardown's call (no qa-mem command since 0.37)
        self.assertEqual(sorted(p.name for p in cli_dir.iterdir()), ["link", "new.yml"])
        self.assertTrue(outside.exists())
        self.assertEqual(ops.prune(self.t / "empty"), 0)  # nothing there: fine
        # with the run folder: this run's temp files go, what the report needs stays
        d = self.proj / "qa-out" / "2026-11-24-r"
        kept = [run_folder.plan(d), run_folder.run_file(d, "form"), d / "REPORT.md", d / "bugs/BUG-1.md"]
        kept += [d / "evidence/TC-1.png", d / "repro/BUG-1.spec.ts"]
        for f in (*kept, run_folder.data(d) / "snapshot.md", run_folder.data(d) / "map-1.png"):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x")
        start = time.time() - 600
        os.utime(run_folder.plan(d), (start, start))  # the run began here
        before = time.time() - 3600
        os.utime(cli_dir / "new.yml", (before, before))  # a snapshot from an earlier run
        (cli_dir / "during.yml").write_text("x")
        self.assertEqual(ops.prune(self.proj, run=d), 3)
        self.assertEqual(sorted(p.name for p in cli_dir.iterdir()), ["link", "new.yml"])
        self.assertEqual(sorted(p for p in d.rglob("*") if p.is_file()), sorted(kept))
        # a transient temp file disappearing between os.walk and os.lstat must not crash prune
        real_lstat = os.lstat
        vanished = run_folder.data(d) / "tmp.scrub"
        vanished.write_text("x")

        def disappearing(p, *a, **k):
            if str(p) == str(vanished):
                raise FileNotFoundError(str(p))
            return real_lstat(p, *a, **k)

        with mock.patch.object(os, "lstat", side_effect=disappearing):
            self.assertEqual(ops.prune(self.proj, run=d), 0)

    def test_a_run_drops_the_evidence_temp_files_a_late_write_left(self):
        """#68: an image is written under a dot-temp name until it is checked (run_folder.staged); one a killed
        call wrote late, or a crash left mid-write, goes with the teardown, so evidence/ can still be pruned when empty."""
        d = self.proj / "qa-out" / "2026-11-24-r"
        ev = d / "evidence"
        ev.mkdir(parents=True)
        late = run_folder.staged(ev / "TC-1.png")
        late.write_bytes(b"late")
        (ev / ".BUG-1.png.a1b2c3.tmp").write_bytes(b"cut")  # annotate's own temp, cut mid-write
        self.assertEqual(ops.prune(self.proj, run=d), 2)
        self.assertFalse(ev.exists())  # nothing else in it: pruned
        ev.mkdir()
        late.write_bytes(b"late")
        (ev / "TC-1.png").write_bytes(b"png")
        self.assertEqual(ops.prune(self.proj, run=d), 1)
        self.assertEqual([p.name for p in ev.iterdir()], ["TC-1.png"])

    def test_round2_ops_browser_open_prune_and_annotate(self):
        # M3: page title containing 'already in use' on exit 0 must not trigger profile-in-use error
        self.config(browser="chrome")
        ok_out = "### Page\n- Page Title: Port already in use\n"
        with FakeBrowser([done(0, out=ok_out)]):
            code, out, err = cli("browser-open", "https://qa.example/")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Port already in use", out)
        # L3: empty crashed run folder still prunes snapshots created since folder creation
        cli_dir = self.proj / ".playwright-cli"
        cli_dir.mkdir(exist_ok=True)
        old_snap = cli_dir / "before.yml"
        old_snap.write_text("old")
        t0 = time.time() - 3600
        os.utime(old_snap, (t0, t0))
        empty_run = self.proj / "qa-out/2026-11-24-crashed"
        empty_run.mkdir(parents=True)
        os.utime(empty_run, (time.time() - 60, time.time() - 60))
        (cli_dir / "after.yml").write_text("new")
        self.assertEqual(ops.prune(self.proj, run=empty_run), 1)
        self.assertTrue(old_snap.exists())
        self.assertFalse((cli_dir / "after.yml").exists())

    def test_a_sign_in_urls_query_stays_out_even_when_allowed_hosts_lists_the_sign_in_host(self):
        """Found live: the config listed ssoHost in allowedHosts, so browser-open printed the sign-in URL whole."""
        self.config(
            app="x",
            browser="chrome",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com", "example.com"],
            ssoHost="login.example.com",
        )
        page = "- Page URL: https://LOGIN.example.com/authorize?client_id=abc123&state=st4te\n- https://qa.example.com/z?tab=2\n"
        with FakeBrowser([done(0, out=page)]):
            code, out, _ = cli("browser-open", "https://qa.example.com/")
        self.assertEqual(code, 0)
        self.assertNotIn("st4te", out)
        self.assertIn("- Page URL: https://LOGIN.example.com/authorize?…\n", out)
        self.assertIn("https://qa.example.com/z?tab=2", out)
        # ssoHost with a port (doctor accepts it, the sign-in check compares it): the same host, so the query goes
        self.config(**{**json.loads(core.CONFIG.read_text()), "ssoHost": "login.example.com:8443"})
        page = "- Page URL: https://login.example.com:8443/authorize?state=st4te\n"
        with FakeBrowser([done(0, out=page)]):
            out = cli("browser-open", "https://qa.example.com/")[1]
        self.assertIn("- Page URL: https://login.example.com:8443/authorize?…\n", out)
        # #122: _own_queries handles ()[]'"<> in query, uppercase scheme, IPv6, and nested SSO URL inside allowed URL
        from qa_sdet import console_card, session

        hosts = {"qa.example.com"}
        for raw, leak in (
            ("https://login.example.com/auth?a=(x)&client_id=CID&state=ST&code=CODE", "CID"),
            ("https://login.example.com/auth?a=[x]&client_id=CID", "CID"),
            ("https://login.example.com/auth?b='y&client_id=CID", "CID"),
            ('https://login.example.com/auth?redirect_uri="x"&client_id=CID', "CID"),
            ("https://login.example.com/auth?a=<x>&client_id=CID", "CID"),
            ("HTTPS://login.example.com/auth?client_id=CID", "CID"),
            ("https://[::1]/auth?client_id=CID", "CID"),
            ("https://qa.example.com/login?redirect=https://login.example.com/auth?client_id=CID&state=ST", "CID"),
        ):
            with self.subTest(raw=raw):
                cleaned = session._own_queries(raw, hosts, "login.example.com")
                self.assertNotIn(leak, cleaned, cleaned)

        card = console_card.console_card_lines(
            "[ERROR] Refused to frame https://login.example.com/authorize?client_id=abc123&state=STATEVAL9f8e&nonce=NONCE1234&code=AUTHCODE987 @ https://qa.example.com/a.js:1"
        )
        for secret in ("abc123", "STATEVAL9f8e", "NONCE1234", "AUTHCODE987"):
            self.assertNotIn(secret, str(card))

    def test_a_sign_in_urls_query_stays_out_of_the_output_and_its_captures_go_once_signed_in(self):
        """Found live: `browser-open` printed the sign-in page's URL with its client id, state and nonce, and 33
        captures of that page stayed in .playwright-cli/ after the sign-in (prune keeps a capture for 7 days)."""
        self.config(
            app="x",
            browser="chrome",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="login.example.com",
        )
        sso = "https://login.example.com/tenant/oauth2/authorize?client_id=abc123&state=st4te&nonce=n0nce#frag"
        page = f"### Page\n- Page URL: {sso}\n- Page Title: Sign in\n- from https://qa.example.com/zones?tab=2\n"
        with FakeBrowser([done(0, out=page, err=f"note: {sso}\n")]):
            code, out, err = cli("browser-open", "https://qa.example.com/")
        self.assertEqual(code, 0)
        for part in ("client_id", "abc123", "st4te", "n0nce", "frag"):
            self.assertNotIn(part, out + err)
        self.assertIn("- Page URL: https://login.example.com/tenant/oauth2/authorize?…\n", out)
        self.assertIn("https://qa.example.com/zones?tab=2", out)  # the app's own URL stays whole
        files = {
            "sign-in snapshot": (self.proj / ".playwright-cli/page-1.yml", f"- Page URL: {sso}"),
            "sign-in console": (
                self.proj / "qa-out/init/.playwright-cli/console-1.log",
                "GET https://LOGIN.example.com/x",
            ),
            "app snapshot": (self.proj / ".playwright-cli/page-2.yml", "- Page URL: https://qa.example.com/zones"),
            "app snapshot with logout": (
                self.proj / ".playwright-cli/page-3.yml",
                '- Page URL: https://qa.example.com/zones\n- link "Sign out" [url=https://login.example.com/logout]',
            ),
            "app network with token": (
                self.proj / ".playwright-cli/network-1.log",
                "1. [GET] https://qa.example.com/api/zones => [200] OK\n2. [POST] https://login.example.com/oauth/token => [200] OK",
            ),
            "other host substring": (
                self.proj / ".playwright-cli/console-2.log",
                "GET https://mylogin.example.com.cdn.net/x",
            ),
            "evidence": (self.proj / "qa-out/init/evidence/BUG-1.png", "login.example.com"),  # no capture folder
        }
        for f, text in files.values():
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        signed_in = [done(0), done(0, out='{"host":"qa.example.com","hasPassword":false}'), done(0)]
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.proj)}):
            with FakeBrowser(list(signed_in)):
                self.assertEqual(cli("session-check")[0], 0)  # a plain check removes nothing
            self.assertTrue(all(f.exists() for f, _ in files.values()))
            with FakeBrowser(list(signed_in)):
                self.assertEqual(cli("session-check", "--record")[0:2], (0, "ok\n"))
        self.assertEqual(
            {name: f.exists() for name, (f, _) in files.items()},
            {
                "sign-in snapshot": False,
                "sign-in console": False,
                "app snapshot": True,
                "app snapshot with logout": True,
                "app network with token": True,
                "other host substring": True,
                "evidence": True,
            },
        )

    def test_a_recorded_sign_in_drops_the_captures_of_ssoHost_written_with_a_trailing_dot_or_its_default_port(self):
        """doctor accepts both forms and the sign-in check reads them as the host; the capture search took them as text."""
        snap = self.proj / ".playwright-cli/page-1.yml"
        for sso in ("login.example.com.", "login.example.com:443", "login.example.com"):
            self.config(
                app="x",
                browser="chrome",
                qaBaseUrl="https://qa.example.com",
                allowedHosts=["qa.example.com"],
                ssoHost=sso,
            )
            snap.parent.mkdir(parents=True, exist_ok=True)
            snap.write_text("- Page URL: https://login.example.com/authorize?state=st4te")
            signed_in = [done(0), done(0, out='{"host":"qa.example.com","hasPassword":false}'), done(0)]
            with (
                mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.proj)}),
                FakeBrowser(signed_in),
            ):
                self.assertEqual(cli("session-check", "--record")[0], 0)
            self.assertFalse(snap.exists(), sso)

    def test_a_runs_scratch_files_go_at_teardown(self):
        """<run-folder>/scratch/ takes the explorer's throwaway snapshots and screenshots: page data nobody scrubbed, so the
        teardown's prune empties it and keeps the evidence."""
        run = self.rundir("2026-11-25-form")
        (run / "scratch").mkdir()
        (run / "scratch/page.yml").write_text("- button Save")
        (run / "scratch/look.png").write_bytes(b"png")
        (run / "evidence/BUG-1.png").write_bytes(b"png")
        self.assertEqual(ops.prune(self.proj, run=run), 2)
        self.assertFalse((run / "scratch").exists())  # the folder goes too: qa-out keeps the ticket's results only
        self.assertTrue((run / "evidence/BUG-1.png").exists())

    def test_a_runs_teardown_leaves_no_scratch_or_capture_folder(self):
        """Run-level prune removes <run-folder>/scratch/, <run-folder>/.playwright-cli/ and qa-out/.playwright-cli/ whole, bottom-up,
        never through a link; the project's own .playwright-cli/ keeps its 7-day rule. An explore run in the home too."""
        outside = self.t / "outside"
        (outside / "keep").mkdir(parents=True)
        (outside / "keep/a.txt").write_text("keep")
        old = time.time() - 3 * 86400
        for run in (ops.ticket_rundir(self.proj, "PROJ-1"), ops.make_rundir(self.proj, "explore-x")):
            with self.subTest(run=run):
                (run / "scratch/deep").mkdir(parents=True)
                (run / "scratch/deep/page.yml").write_text("x")
                (run / "scratch/link").symlink_to(outside / "keep")  # a link: removed, never followed
                (run / ".playwright-cli").mkdir()
                (run / ".playwright-cli/page-1.yml").write_text("x")
                (self.proj / "qa-out/.playwright-cli").mkdir(exist_ok=True)
                (self.proj / "qa-out/.playwright-cli/console-1.log").write_text("x")
                (self.proj / ".playwright-cli").mkdir(exist_ok=True)
                kept = self.proj / ".playwright-cli/page-old.yml"  # before the run, under 7 days: kept
                kept.write_text("x")
                os.utime(kept, (old, old))
                run_folder.brief(run, "x").write_text("route: /x\n")
                os.utime(run_folder.brief(run, "x"), (old + 60, old + 60))
                (run / "evidence").mkdir()  # dispatch makes it for the explorer
                (run / "evidence/TC-1.png").write_bytes(b"png")
                self.assertEqual(ops.prune(self.proj, run=run), 3)
                self.assertFalse((run / "scratch").exists() or (run / ".playwright-cli").exists())
                self.assertFalse((self.proj / "qa-out/.playwright-cli").exists())
                self.assertTrue(kept.exists() and (run / "evidence/TC-1.png").exists())
                self.assertEqual((outside / "keep/a.txt").read_text(), "keep")
        linked = ops.ticket_rundir(self.proj, "PROJ-2")
        (linked / "scratch").symlink_to(outside)  # a scratch that is a link is left alone, and so is its target
        ops.prune(self.proj, run=linked)
        self.assertTrue((outside / "keep/a.txt").exists())

    def test_the_teardown_drops_the_folders_the_run_left_empty(self):
        """An empty bugs/ reads as "bugs were found": the teardown removes bugs/, evidence/ and repro/ when they hold
        nothing (dispatch made them for the explorer). One holding a file stays, so does .data/ (the run folder's
        mark), a folder the run doesn't own, and a link in a folder's place (and what it points to)."""
        outside = self.t / "outside"
        outside.mkdir()
        for run in (ops.ticket_rundir(self.proj, "PROJ-1"), ops.make_rundir(self.proj, "explore-x")):
            with self.subTest(run=run):
                for sub in ("bugs", "evidence", "repro", "scratch", "notes"):
                    (run / sub).mkdir()
                (run / "evidence/TC-1.png").write_bytes(b"png")
                self.assertEqual(ops.prune(self.proj, run=run), 0)  # files removed: none (folders aren't counted)
                self.assertEqual(sorted(p.name for p in run.iterdir()), [".data", "evidence", "notes"])
                (run / "evidence/TC-1.png").unlink()
                ops.prune(self.proj, run=run)
                self.assertEqual(sorted(p.name for p in run.iterdir()), [".data", "notes"])
        linked = ops.ticket_rundir(self.proj, "PROJ-2")
        (linked / "repro").symlink_to(outside)  # empty behind it: the link and its target stay
        ops.prune(self.proj, run=linked)
        self.assertTrue((linked / "repro").is_symlink() and outside.is_dir())

    def test_the_cutoff_is_days_before_t(self):
        """A capture goes when it is older than `days` (7) before t: one that old to the second stays."""
        cli_dir = self.proj / ".playwright-cli"
        cli_dir.mkdir()
        t = int(time.time()) + 10 * 86400  # not now: prune reads the t it is given
        for name, age in (("over.yml", 7 * 86400 + 3), ("at.yml", 7 * 86400), ("under.yml", 7 * 86400 - 3)):
            (cli_dir / name).write_text("x")
            os.utime(cli_dir / name, (t - age, t - age))
        self.assertEqual(ops.prune(self.proj, t=t), 1)
        self.assertEqual(sorted(p.name for p in cli_dir.iterdir()), ["at.yml", "under.yml"])
        week = cli_dir / "week.yml"
        week.write_text("x")
        os.utime(week, (time.time() - 7.5 * 86400,) * 2)
        self.assertEqual(ops.prune(self.proj), 1)  # the default: 7 days before now (the others are newer)
        self.assertFalse(week.exists())

    def test_a_runs_captures_since_its_newest_brief_go(self):
        """The run began at its newest brief: a capture from then on goes (one made that second too), an earlier one
        stays, whatever newer files the run holds (its run file, REPORT.md, a draft). Without a brief: its oldest file;
        without a file: the folder's own time."""
        now = time.time()
        b = int(now) - 3600
        run = ops.ticket_rundir(self.proj, "PROJ-1")
        (run / "bugs").mkdir()
        for f, when in (
            (run_folder.brief(run, "x"), b),
            (run_folder.run_file(run, "x"), b + 200),
            (run / "REPORT.md", b + 200),
        ):
            f.write_text("x")
            os.utime(f, (when, when))
        (run / "bugs/BUG-1.md").write_text("x")
        os.utime(run / "bugs/BUG-1.md", (b + 200, b + 200))
        os.utime(run, (b + 300, b + 300))
        cli_dir = self.proj / ".playwright-cli"
        cli_dir.mkdir()

        def captures():
            for name, when in (("before.yml", b - 100), ("at.yml", b), ("during.yml", b + 100)):
                (cli_dir / name).write_text("x")
                os.utime(cli_dir / name, (when, when))

        captures()
        self.assertEqual(ops.prune(self.proj, run=run), 2)
        self.assertEqual([p.name for p in cli_dir.iterdir()], ["before.yml"])
        captures()
        real_walk = os.walk  # a file listed before the brief that is gone by its lstat: the brief still counts

        def walk(top, *a, **k):
            if str(top) == str(run):
                return iter([(str(run_folder.data(run)), [], ["gone.md", "brief-x.md"])])
            return real_walk(top, *a, **k)

        with mock.patch.object(os, "walk", side_effect=walk):
            self.assertEqual(ops.prune(self.proj, run=run), 2)
        self.assertEqual([p.name for p in cli_dir.iterdir()], ["before.yml"])
        gone = self.proj / "qa-out/PROJ-9"  # no folder at all: only the age cutoff applies
        captures()
        self.assertEqual(ops.prune(self.proj, run=gone), 0)
        self.assertEqual(len(list(cli_dir.iterdir())), 3)

    def test_one_file_that_fails_leaves_the_others_to_go(self):
        """A file that can't be removed (in use, gone) is skipped: the rest of the run's temp files and captures go."""
        run = self.rundir("2026-11-25-form")
        for f in (run_folder.data(run) / "snapshot-1.md", run_folder.data(run) / "map-1.png"):
            f.write_text("x")
        for rel in (".playwright-cli/a.yml", ".playwright-cli/b.yml"):
            (run / rel).parent.mkdir(exist_ok=True)
            (run / rel).write_text("x")
        cli_dir = self.proj / ".playwright-cli"
        cli_dir.mkdir()
        for name in ("a.yml", "b.yml"):
            (cli_dir / name).write_text("x")
        failed, real_unlink = set(), Path.unlink

        def unlink(f, *a, **k):  # the first file of each folder fails
            if f.parent not in failed:
                failed.add(f.parent)
                raise PermissionError(f)
            return real_unlink(f, *a, **k)

        with mock.patch.object(Path, "unlink", unlink):
            ops.prune(self.proj, run=run)
        self.assertEqual(len([*run_folder.data(run).glob("snapshot-*.md"), *run_folder.data(run).glob("map-*.png")]), 1)
        self.assertEqual(len(list(cli_dir.iterdir())), 1)

    def test_a_linked_data_folder_is_not_followed(self):
        outside = self.t / "outside"
        outside.mkdir()
        for name in ("snapshot.md", "map-1.png"):
            (outside / name).write_text("keep")
        run = self.proj / "qa-out/AB-1"
        run.mkdir(parents=True)
        run_folder.data(run).symlink_to(outside)
        ops.prune(self.proj, run=run)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["map-1.png", "snapshot.md"])

    def test_a_runs_teardown_takes_its_capture_folders_whatever_their_age(self):
        """<run-folder>/.playwright-cli/ and qa-out/.playwright-cli/ go whole at the teardown, captures from before this
        explorer's brief too (a younger one than 7 days would stay under the age rule)."""
        run = ops.ticket_rundir(self.proj, "PROJ-1")
        b = time.time() - 3600
        run_folder.brief(run, "x").write_text("route: /x\n")
        os.utime(run_folder.brief(run, "x"), (b, b))
        for top in (run / ".playwright-cli", self.proj / "qa-out/.playwright-cli"):
            top.mkdir()
            (top / "page-0.yml").write_text("x")
            os.utime(top / "page-0.yml", (b - 86400, b - 86400))
        self.assertEqual(ops.prune(self.proj, run=run), 2)
        self.assertFalse((run / ".playwright-cli").exists() or (self.proj / "qa-out/.playwright-cli").exists())

    def test_a_capture_folder_the_cleanup_empties_goes(self):
        """No empty folder is left behind: a .playwright-cli/ (in the project, qa-out, its init/, a run) whose old
        captures all went is removed, with the sub-folders it emptied. One still holding a file stays, and so does a
        link inside one, and what it points to."""
        run = ops.make_rundir(self.proj, "explore-x")
        home = core.qa_out_of(self.proj)
        week_ago = time.time() - 8 * 86400
        emptied = [
            self.proj / ".playwright-cli",
            home / ".playwright-cli",
            home / "init/.playwright-cli",
            run / ".playwright-cli",
        ]
        for top in emptied:
            (top / "deep").mkdir(parents=True)
            for f in (top / "page-1.yml", top / "deep/console-1.log"):
                f.write_text("raw page text")
                os.utime(f, (week_ago, week_ago))
        kept = self.proj / "qa-out/AB-1/.playwright-cli"
        kept.mkdir(parents=True)
        (kept / "old.yml").write_text("x")
        os.utime(kept / "old.yml", (week_ago, week_ago))
        (kept / "new.yml").write_text("x")  # a fresh capture: the folder stays
        (kept / "a/full").mkdir(parents=True)  # the deepest folder still holds a file: the others go all the same
        (kept / "a/full/fresh.yml").write_text("x")
        (kept / "a/empty").mkdir()
        (kept / "b").mkdir()
        outside = self.t / "outside"
        outside.mkdir()
        linked = home / "runs/r/.playwright-cli"
        linked.mkdir(parents=True)
        (linked / "elsewhere").symlink_to(outside)  # a link: not a file to prune, never followed or removed
        self.assertEqual(ops.prune(self.proj), 9)
        self.assertEqual([top.exists() for top in emptied], [False] * 4)
        self.assertEqual(
            sorted(str(p.relative_to(kept)) for p in kept.rglob("*")),
            ["a", "a/full", "a/full/fresh.yml", "new.yml"],
        )
        self.assertTrue((linked / "elsewhere").is_symlink() and outside.is_dir())

    def test_prune_reaches_the_captures_in_the_projects_home(self):
        run = ops.make_rundir(self.proj, "explore-x")
        strays = [self.home / ".playwright-cli/page-1.yml", self.home / "init/.playwright-cli/c.log"]
        week_ago = time.time() - 8 * 86400
        for f in strays:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("raw page text")
            os.utime(f, (week_ago, week_ago))
        self.assertEqual(ops.prune(self.proj), 2)
        self.assertEqual([f.exists() for f in strays], [False, False])
        self.assertIn(
            self.home / ".playwright-cli", [*workspace.capture_dirs(self.proj), self.home / ".playwright-cli"]
        )
        self.assertGreaterEqual(ops.prune(self.proj, run=run), 0)  # a home run is a run folder

    def test_a_ticket_folders_teardown_keeps_the_captures_made_before_this_explorer(self):
        """A ticket's folder is reused by every re-run, so its oldest file is from the first run: the teardown took
        every capture made since then (another run's, the user's), not only this explorer's. Its run began with the
        dispatch that wrote the newest brief."""
        now = time.time()
        run = ops.ticket_rundir(self.proj, "PROJ-1")
        (run / "evidence").mkdir()  # the first run's dispatch made it
        for f in (run_folder.plan(run), run / "evidence/TC-1.png"):  # the ticket's first run, 10 days ago
            f.write_text("x")
            os.utime(f, (now - 10 * 86400,) * 2)
        run_folder.brief(run, "form").write_text("route: /form\n")  # this explorer's dispatch
        os.utime(run_folder.brief(run, "form"), (now - 600,) * 2)
        cli_dir = self.proj / ".playwright-cli"
        cli_dir.mkdir()
        earlier = cli_dir / "page-1.yml"  # another run's, 3 days ago
        earlier.write_text("x")
        os.utime(earlier, (now - 3 * 86400,) * 2)
        (cli_dir / "page-2.yml").write_text("x")  # this explorer's
        self.assertEqual(ops.prune(self.proj, run=run), 1)
        self.assertEqual([p.name for p in cli_dir.iterdir()], ["page-1.yml"])
        self.assertTrue((run / "evidence/TC-1.png").exists())

    def test_prune_clears_the_captures_a_call_left_inside_qa_out(self):
        """playwright-cli writes .playwright-cli/ under the folder it is called from, so a call made from qa-out/ or a
        run folder leaves raw page captures there (a sign-in page's too) that nothing scrubs."""
        run = self.rundir("2026-11-25-form")
        ticket = self.rundir("tickets/PROJ-1-speed-form")
        strays = [
            self.proj / "qa-out/.playwright-cli/page-1.yml",
            self.proj / "qa-out/init/.playwright-cli/console-1.log",
            run / ".playwright-cli/page-2.yml",
            self.proj / "qa-out/tickets/.playwright-cli/page-3.yml",
            ticket / ".playwright-cli/page-4.yml",
        ]
        week_ago = time.time() - 8 * 86400
        for f in strays:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("raw page text")
            os.utime(f, (week_ago, week_ago))
        self.assertEqual(ops.prune(self.proj), 5)
        self.assertEqual([f.exists() for f in strays], [False] * 5)
        self.assertEqual([f.parent.exists() for f in strays], [False] * 5)  # emptied: the folders go too
        strays[1].parent.mkdir()  # playwright-cli makes it again on its next call there
        strays[1].write_text("raw page text")  # made during the run: its teardown takes it
        self.assertEqual(ops.prune(self.proj, run=run), 1)
        self.assertFalse(strays[1].exists())

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow not installed")  # optional at run time
    def test_a_pillow_value_error_is_bad_input_not_a_traceback(self):  # L6: e.g. a huge zTXt chunk
        from PIL import Image

        png = self.t / "run/evidence/BUG-1.png"
        png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (20, 20)).save(png)
        with (
            mock.patch.object(Image, "open", side_effect=ValueError("Decompressed data too large")),
            self.assertRaises(core.BadInput),
        ):
            evidence.annotate(png, [(0, 0, 10, 10)], "x")


if __name__ == "__main__":
    unittest.main()
