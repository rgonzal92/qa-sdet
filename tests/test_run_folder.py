"""The run folder's layout and this attempt's run file (qa_sdet.run_folder): every path under a run folder, which run
file belongs to the attempt the brief names (the run id decides; the file's mtime only for a file with none), the one
read and the locked write, and the run file's shape (ADR 0005). On a temp folder."""

import ast
import fcntl
import json
import os
import re
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base

from qa_sdet import brief_format, core, run_folder

RID = "ticket-form-20261204-1000"


def brief(run, slug="form", rid=RID, age=0.0):
    """A brief's head as dispatch writes it, `age` seconds old."""
    f = run_folder.brief(run, slug)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        f"route: /form\ntarget: https://qa.example.com/form\nslug: {slug}\nrun_id: {rid}\nmode: ticket\n\n## Card\nrun_id: planted\n"
    )
    t = time.time() - age
    os.utime(f, (t, t))
    return f


def run_file(run, doc, slug="form", age=0.0):
    f = run_folder.run_file(run, slug)
    f.write_text(json.dumps(doc) if not isinstance(doc, str) else doc)
    t = time.time() - age
    os.utime(f, (t, t))
    return f


class Paths(Base):
    def setUp(self):
        super().setUp()
        self.run = self.home / "tickets" / "PROJ-1-a-title"
        run_folder.data(self.run).mkdir(parents=True)

    def test_each_file_has_one_place_under_the_folder(self):
        data = run_folder.data(self.run)
        self.assertEqual(data.parent, self.run)
        for f, name in (
            (run_folder.plan(self.run), "plan.json"),
            (run_folder.consumers(self.run), "consumers.json"),
            (run_folder.next_action(self.run), "next-action.json"),
            (run_folder.history(self.run), "history.jsonl"),
            (run_folder.jira_dups(self.run), "jira-dups.json"),
            (run_folder.run_file(self.run, "form"), "run-form.json"),
            (run_folder.brief(self.run, "form"), "brief-form.md"),
            (run_folder.prior(self.run, "form"), "prior-form.json"),
            (run_folder.trace(self.run, "form"), "trace-form.jsonl"),
            (run_folder.browser_file(self.run, "form", "requests"), "requests-form.log"),
            (run_folder.browser_file(self.run, "form", "console"), "console-form.log"),
            (run_folder.browser_file(self.run, "form", "bodies"), "bodies-form.json"),
            (run_folder.browser_file(self.run, "form", "probes"), "probes-form.jsonl"),
            (run_folder.browser_file(self.run, "form", "auto-locators"), "auto-locators-form.jsonl"),
        ):
            with self.subTest(name=name):
                self.assertEqual((f.parent, f.name), (data, name))
        self.assertEqual(run_folder.raw(self.run), data / "raw")
        self.assertEqual(
            [p.name for p in run_folder.browser_files(self.run, "form")],
            [
                "requests-form.log",
                "console-form.log",
                "bodies-form.json",
                "probes-form.jsonl",
                "auto-locators-form.jsonl",
            ],
        )

    def test_the_slug_in_a_file_name_reads_back_as_it_was_written(self):
        for slug in ("form", "incidents-id-record", "list-2", ".well-known", "a.b"):
            with self.subTest(slug=slug):
                f = run_folder.run_file(self.run, slug)
                self.assertEqual(run_folder.page_of(f), (self.run, slug))
                self.assertEqual(run_folder.slug_of(f), slug)
                self.assertEqual(run_folder.slug_of(run_folder.prior(self.run, slug)), slug)
        for other in (
            run_folder.plan(self.run),
            run_folder.brief(self.run, "form"),
            Path("run-.json"),
            Path("x/run-a.txt"),
        ):
            with self.subTest(other=other):
                self.assertIsNone(run_folder.page_of(other))
                self.assertEqual(run_folder.slug_of(other), "")

    def test_a_slug_is_one_file_name_word(self):
        for ok in ("form", ".well-known", "list-2", "a_b.c"):
            self.assertTrue(run_folder.is_slug(ok), ok)
        for bad in ("", "a/b", "a b", "../x", "a\n", None, 3):
            self.assertFalse(run_folder.is_slug(bad), bad)

    def test_a_brief_path_names_its_run_folder_and_page(self):
        f = run_folder.brief(self.run, "form")
        self.assertEqual(run_folder.brief_of(str(f)), (self.run, "form"))
        self.assertIsNone(run_folder.brief_of(str(self.run / "brief-form.md")))
        self.assertIsNone(run_folder.brief_of(str(run_folder.run_file(self.run, "form"))))

    def test_the_folder_lists_its_run_files_briefs_and_copies(self):
        for slug in ("b", "a"):
            run_file(self.run, {"run_id": slug}, slug)
            brief(self.run, slug)
        run_folder.prior(self.run, "a").write_text("{}")
        (run_folder.data(self.run) / "run-a.json.ingested").write_text("x")
        self.assertEqual([f.name for f in run_folder.run_files(self.run)], ["run-a.json", "run-b.json"])
        self.assertEqual([f.name for f in run_folder.briefs(self.run)], ["brief-a.md", "brief-b.md"])
        self.assertEqual(run_folder.prior_slugs(self.run), ["a"])
        self.assertEqual(run_folder.run_files(self.home / "none"), [])

    def test_a_brief_head_gives_the_fields_and_never_the_page_text_below_it(self):
        brief(self.run)
        fields = run_folder.brief_fields(self.run, "form")
        self.assertEqual((fields.run_id, fields.mode, fields.route), (RID, "ticket", "/form"))
        self.assertEqual(vars(run_folder.brief_fields(self.run, "none")), vars(brief_format.BriefHead()))


class EvidenceNames(Base):
    """Every evidence image name, built and recognised in one place: a case's (<cid>.png), a capture's
    (<cid>-<slug>.png), a bug's (BUG-<n>.png, BUG-<n>-<slug>.png) and the console card's (BUG-<n>-console.png)."""

    def setUp(self):
        super().setUp()
        self.run = self.home / "tickets" / "PROJ-1-a-title"
        run_folder.data(self.run).mkdir(parents=True)

    def test_a_name_is_written_as_the_plan_gives_the_id(self):
        self.assertEqual(run_folder.evidence_dir(self.run), self.run / "evidence")
        self.assertEqual(run_folder.image_name("TC-1"), "TC-1.png")
        self.assertEqual(run_folder.image_name("TC-1", "menu"), "TC-1-menu.png")
        self.assertEqual(run_folder.image_name("BUG-2"), "BUG-2.png")
        self.assertEqual(run_folder.console_card_name("BUG-2"), "BUG-2-console.png")
        self.assertEqual(run_folder.evidence_rel("TC-1-menu.png"), "evidence/TC-1-menu.png")

    def test_a_name_is_recognised_ignoring_letter_case(self):  # #74 decision 7
        for name, owner, slug in (
            ("TC-1.png", "TC-1", ""),
            ("tc-1.png", "TC-1", ""),
            ("TC-1-menu.png", "TC-1", "menu"),
            ("Tc-1-Menu.PNG", "TC-1", "Menu"),
            ("TC-1-s0.png", "TC-1", "s0"),
            ("TC-1-2.png", "TC-1", None),  # #123: digit-starting slug on a case id could name sibling TC-1-2
            ("TC-1-2-after.png", "TC-1", None),
            ("TC-1-2.png", "TC-1-2", ""),
            ("TC-1-2-after.png", "TC-1-2", "after"),
            ("BUG-1-2.png", "BUG-1", "2"),  # BUG-<n> ids are strictly numeric, so BUG-1-2.png stays BUG-1's
            ("bug-1-x.png", "BUG-1", "x"),
            ("bug-1-console.png", "BUG-1", "console"),
            ("TC-10.png", "TC-1", None),  # another case's
            ("TC-1-.png", "TC-1", None),
            ("TC-1--x.png", "TC-1", None),
            ("TC-1.jpg", "TC-1", None),
            ("xTC-1.png", "TC-1", None),
            ("TC-1.png", "TC-1.", None),
        ):
            with self.subTest(name=name, owner=owner):
                self.assertEqual(run_folder.image_slug(name, owner), slug)
        self.assertTrue(run_folder.is_image_of("tc-2-open.png", ["TC-1", "TC-2"]))
        self.assertFalse(run_folder.is_image_of("TC-12.png", ["TC-1", "TC-2"]))
        self.assertTrue(run_folder.is_console_card("Bug-3-Console.png", "BUG-3"))
        self.assertFalse(run_folder.is_console_card("BUG-3-consoles.png", "BUG-3"))
        for name, bug in (("BUG-1.png", True), ("bug-1-x.png", True), ("TC-1.png", False), ("debug-1.png", False)):
            with self.subTest(name=name):
                self.assertIs(run_folder.is_bug_image(name), bug)

    def test_a_listed_spelling_of_an_image_is_found_in_any_case(self):
        names = ("BUG-1-x.png", "bug-1.png", "Bug-1-Console.png", "BUG-10.png")
        self.assertEqual(run_folder.find_image(names, "BUG-1"), "bug-1.png")
        self.assertEqual(run_folder.find_image(names, "BUG-1", "console"), "Bug-1-Console.png")
        self.assertEqual(run_folder.find_image(("BUG-1.png", "bug-1.png"), "BUG-1"), "BUG-1.png")  # as written first
        self.assertEqual(run_folder.find_image(names, "BUG-2"), "BUG-2.png")  # none listed: as written

    def test_a_new_image_is_made_in_the_evidence_folder_and_confined_to_it(self):
        png = run_folder.new_image(self.run, "TC-1", "menu")
        self.assertEqual(png, (self.run / "evidence/TC-1-menu.png").resolve())
        self.assertTrue(png.parent.is_dir())
        self.assertEqual(run_folder.new_image(self.run, "TC-1"), (self.run / "evidence/TC-1.png").resolve())
        self.assertEqual(run_folder.image_owner("TC-1-2.png", ["TC-1", "TC-1-2"]), "TC-1-2")
        self.assertEqual(run_folder.image_owner("TC-1-a.png", ["TC-1", "TC-1-a"]), "TC-1-a")
        self.assertEqual(run_folder.image_owner("TC-1-a-after.png", ["TC-1", "TC-1-a"]), "TC-1-a")
        self.assertEqual(run_folder.image_owner("TC-1-menu.png", ["TC-1", "TC-1-a"]), "TC-1")
        with self.assertRaises(core.BadInput):
            run_folder.new_image(self.run, "TC-1", "2")
        with self.assertRaises(core.BadInput):
            run_folder.new_image(self.run, "../TC-1")

    def test_an_image_path_is_confined_to_a_run_folders_evidence(self):
        png = self.run / "evidence/TC-1.png"
        png.parent.mkdir()
        self.assertEqual(run_folder.evidence_png(png, must_exist=False), png.resolve())
        with self.assertRaisesRegex(core.BadInput, "no such image"):
            run_folder.evidence_png(png)
        with self.assertRaisesRegex(core.BadInput, "only .png files"):
            run_folder.evidence_png(self.run / "evidence/TC-1.txt", must_exist=False)


class Read(Base):
    def setUp(self):
        super().setUp()
        self.run = self.home / "runs" / "2026-12-04-x"
        run_folder.data(self.run).mkdir(parents=True)

    def test_one_read_says_what_it_found(self):
        f = run_folder.run_file(self.run, "form")
        self.assertEqual(run_folder.read(f), (None, "missing"))
        f.write_text("{not json")
        self.assertEqual(run_folder.read(f), (None, "JSONDecodeError"))
        f.write_bytes(b"\xef\xbb\xbf" + json.dumps({"run_id": "x"}).encode())  # a byte-order mark is read past
        self.assertEqual(run_folder.read(f), ({"run_id": "x"}, ""))
        # how deep json parses depends on the C stack left, so the overflow is planted, not built
        with mock.patch.object(run_folder.json, "loads", side_effect=RecursionError):
            self.assertEqual(run_folder.read(f), (None, "RecursionError"))


class Attempt(Base):
    """Which run file belongs to this attempt: the run id decides; the file's mtime only for a file with none."""

    def setUp(self):
        super().setUp()
        self.run = self.home / "tickets" / "PROJ-1"
        run_folder.data(self.run).mkdir(parents=True)

    def test_the_briefs_run_id_makes_the_file_this_attempts_however_old(self):
        brief(self.run)
        run_file(self.run, {"run_id": RID, "status": "INCOMPLETE"}, age=60)
        self.assertEqual(run_folder.attempt(self.run, "form"), {"run_id": RID, "status": "INCOMPLETE"})

    def test_another_run_id_is_an_earlier_attempt_however_new(self):  # carry_prior put the earlier file back
        brief(self.run, age=60)
        run_file(self.run, {"run_id": "ticket-form-20261201-0900"})
        self.assertEqual(run_folder.attempt_state(self.run, "form"), (None, "earlier"))
        self.assertIsNone(run_folder.attempt(self.run, "form"))

    def test_a_file_with_no_run_id_goes_by_its_time(self):
        brief(self.run, age=30)
        run_file(self.run, {"status": "INCOMPLETE"}, age=60)
        self.assertEqual(run_folder.attempt_state(self.run, "form"), (None, "earlier"))
        run_file(self.run, {"status": "INCOMPLETE"})
        self.assertEqual(run_folder.attempt(self.run, "form"), {"status": "INCOMPLETE"})

    def test_a_brief_with_no_run_id_goes_by_time_too(self):
        brief(self.run, rid="", age=30)
        run_file(self.run, {"run_id": "any"}, age=60)
        self.assertIsNone(run_folder.attempt(self.run, "form"))
        run_file(self.run, {"run_id": "any"})
        self.assertEqual(run_folder.attempt(self.run, "form"), {"run_id": "any"})

    def test_the_run_id_given_stands_in_for_the_briefs(self):  # teardown: the run marker's
        brief(self.run)
        run_file(self.run, {"run_id": "marker-id"})
        self.assertIsNone(run_folder.attempt(self.run, "form"))
        self.assertEqual(run_folder.attempt(self.run, "form", "marker-id"), {"run_id": "marker-id"})

    def test_no_file_or_a_bad_one_is_no_attempt_and_says_why(self):
        brief(self.run)
        self.assertEqual(run_folder.attempt_state(self.run, "form"), (None, "missing"))
        run_file(self.run, "{")
        self.assertEqual(run_folder.attempt_state(self.run, "form"), (None, "JSONDecodeError"))
        run_file(self.run, "[1]")
        self.assertEqual(run_folder.attempt_state(self.run, "form"), (None, "not an object"))

    def test_is_attempt_judges_a_document_already_read(self):
        brief(self.run)
        self.assertTrue(run_folder.is_attempt(self.run, "form", {"run_id": RID}))
        self.assertFalse(run_folder.is_attempt(self.run, "form", {"run_id": "other"}))


class LiveRuns(Base):
    """run_folder.named_run: every reader's one read of the run the marker names."""

    def test_the_brief_names_the_run_id_and_an_expired_marker_is_named_but_not_live(self):
        d, qa_out = self.rundir("2026-11-25-PROJ-1"), self.proj / "qa-out"
        run_folder.brief(d, "form").write_text("route: /form\nrun_id: brief-1\n")
        for brief, want in ((True, "brief-1"), (False, "marker-1")):
            if not brief:
                run_folder.brief(d, "form").unlink()
            for ahead, live in ((3600, True), (-1, False)):
                m = {"expires": time.time() + ahead, "run_dir": str(d), "slug": "form", "run_id": "marker-1"}
                (qa_out / ".active").write_text(json.dumps(m))
                found = run_folder.named_run(qa_out)
                said = (found.run, found.slug, found.run_id, found.live)
                self.assertEqual(said, (d, "form", want, live), (brief, ahead))
                self.assertEqual(run_folder.live_in(qa_out, d), live)


class LockedWrites(Base):
    def setUp(self):
        super().setUp()
        self.run = self.home / "tickets" / "PROJ-1"
        run_folder.data(self.run).mkdir(parents=True)

    def test_a_write_waits_for_the_lock_another_writer_holds(self):
        fd = os.open(run_folder.data(self.run) / ".run-form.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        t = threading.Thread(target=run_folder.save, args=(self.run, "form", {"run_id": RID}))
        try:
            t.start()
            time.sleep(0.3)
            self.assertFalse(run_folder.run_file(self.run, "form").exists())  # still waiting
        finally:
            os.close(fd)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(run_folder.read(run_folder.run_file(self.run, "form")), ({"run_id": RID}, ""))

    def test_a_write_inside_the_writers_own_lock_does_not_wait_for_itself(self):
        done = []

        def step():
            with run_folder.locked(self.run, "form"), run_folder.locked(self.run, "form"):
                done.append(run_folder.save(self.run, "form", {"run_id": RID}))

        t = threading.Thread(target=step)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive(), "a nested write waited for its own lock")
        self.assertEqual(done, [run_folder.run_file(self.run, "form")])

    def test_the_lock_is_never_taken_through_a_link(self):
        (self.t / "elsewhere").write_text("")
        os.symlink(self.t / "elsewhere", run_folder.data(self.run) / ".run-form.lock")
        with self.assertRaises(OSError):
            run_folder.save(self.run, "form", {"run_id": RID})

    def test_a_write_that_keeps_the_time_leaves_the_files_modified_time(self):
        """An earlier attempt's file written back keeps its time (builds and dates go by it); a new file gets now."""
        f = run_folder.save(self.run, "form", {"run_id": "r1"})
        os.utime(f, (1_000_000, 1_000_000))
        run_folder.save(self.run, "form", {"run_id": "r1", "change_approvals": {}}, keep_time=True)
        self.assertEqual((f.stat().st_mtime, run_folder.load(self.run, "form")["change_approvals"]), (1_000_000, {}))
        run_folder.save(self.run, "form", {"run_id": "r2"})
        self.assertGreater(f.stat().st_mtime, 1_000_000)
        f.unlink()
        run_folder.save(self.run, "other", {"run_id": "r3"}, keep_time=True)  # none yet: nothing to keep
        self.assertTrue(run_folder.run_file(self.run, "other").exists())


class Shape(Base):
    """The run file's shape: what the tool writes it from, what `record` takes, and check_run (ADR 0005)."""

    def test_a_skeleton_passes_the_check(self):
        fields = brief_format.BriefHead(run_id=RID, target="https://qa.example.com/app/form?x=1")
        doc = run_folder.skeleton(fields, {"qaBaseUrl": "https://qa.example.com/app", "browser": "chrome"}, "ticket")
        self.assertEqual(
            (doc["run_id"], doc["target"], doc["status"], doc["build"]), (RID, "/form?x=1", "INCOMPLETE", core.UNKNOWN)
        )
        run_folder.check_run(doc)

    def test_every_list_record_takes_has_the_key_its_entries_are_replaced_by(self):
        lists = {*run_folder.LISTS, *run_folder.PAGE_LISTS, "cases", "bugs"}
        self.assertEqual(set(run_folder.KEYS), lists)
        self.assertLessEqual(lists | set(run_folder.TEXTS), set(run_folder.RECORD_KEYS))
        self.assertFalse(set(run_folder.OWNED) & set(run_folder.RECORD_KEYS))
        self.assertLessEqual(set(run_folder.LIST_KEYS), lists | {"pages"})

    def test_the_check_refuses_what_the_shape_has_no_place_for(self):
        for bad in (
            [],
            {},
            {"run_id": " "},
            {"run_id": "r", "block_scope": "planet"},
            {"run_id": "r", "stop_reason": "tired"},
            {"run_id": "r", "pages": [{"name": "x"}]},
            {"run_id": "r", "bugs": [{"title": "t"}]},
            {"run_id": "r", "cases": [{"id": "TC-1", "status": "MAYBE"}]},
            {"run_id": "r", "changes": [{"x": 1}]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                run_folder.check_run(bad)
        for scope in run_folder.BLOCK_SCOPES:
            run_folder.check_run({"run_id": "r", "status": "BLOCKED", "block_scope": scope})

    def test_a_stop_reason_is_one_of_four_or_none(self):
        self.assertEqual(run_folder.STOP_REASONS, ("saturated", "charter_complete", "diminishing_returns", "blocked"))
        for ok in ({}, {"stop_reason": ""}, *({"stop_reason": r} for r in run_folder.STOP_REASONS)):
            run_folder.check_run({"run_id": "r", **ok})  # none: a run file from before the field
        for bad in ("bored", "Saturated", 5, ["saturated"], "turn_limit", "budget_limit", "time_limit"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                run_folder.check_run({"run_id": "r", "stop_reason": bad})

    def test_a_case_may_carry_the_build_and_date_it_ran_on(self):  # carry_prior writes them on a kept result
        case = lambda **kw: {"run_id": "r", "cases": [{"id": "TC-1", "status": "PASS", **kw}]}
        run_folder.check_run(case(build="1.42", ran="2026-11-20"))
        for bad in ({"build": 1.42}, {"ran": ["2026-11-20"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                run_folder.check_run(case(**bad))

    def test_evidence_lists_their_highlight_and_why_capture_failed_pass(self):
        run_folder.check_run(
            {
                "run_id": "ev-ok",
                "cases": [
                    {
                        "id": "TC-1",
                        "status": "PASS",
                        "actual": "Saved",
                        "evidence": ["evidence/TC-1-open.png", "evidence/TC-1-saved.png"],
                        "evidence_annotated": {"evidence/TC-1-open.png": True, "evidence/TC-1-saved.png": False},
                    },
                    {"id": "TC-2", "status": "PASS", "actual": "Shown", "evidence_error": "occluded by banner"},
                ],
                "bugs": [{"route": "/a", "title": "b", "evidence_annotated": {"evidence/BUG-1.png": False}}],
            }
        )

    def test_a_bug_is_known_by_the_id_of_its_draft_or_image(self):
        self.assertEqual(run_folder.bug_id({"draft_path": "bugs/BUG-3.md"}), "BUG-3")
        self.assertEqual(run_folder.bug_id({"evidence": "evidence/BUG-12.png"}), "BUG-12")
        self.assertEqual(run_folder.bug_id({"title": "BUG-1"}), "")


_KIND = r"(?:run|brief|prior|trace|requests|console|bodies|probes|auto-locators)"
_KIND_LIST = re.compile(rf"(?<![\w-]){_KIND}\|{_KIND}(?![\w-])")


def _docstrings(tree):
    """The ids of the module's, functions' and classes' docstring constants: prose, never code."""
    return {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }


def _spellings(path):
    """(line, what) for each place in the file's code (not its docstrings) that spells the run folder's data folder or
    a page file's name around a slug."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = _docstrings(tree)
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            if ".data" in n.value.replace("\\.", "."):
                out.append((n.lineno, n.value))
            if n.value in ("run-", "run-*.json", "prior-", "brief-"):
                out.append((n.lineno, n.value))
            if _KIND_LIST.search(n.value):  # a regex's own list of page kinds: run_folder.PAGE_KINDS has them all
                out.append((n.lineno, n.value))
        if isinstance(n, ast.JoinedStr):
            for a, b in zip(n.values, n.values[1:], strict=False):
                if (
                    isinstance(a, ast.Constant)
                    and isinstance(b, ast.FormattedValue)
                    and str(a.value).endswith(
                        (
                            "run-",
                            "brief-",
                            "prior-",
                            "trace-",
                            "requests-",
                            "console-",
                            "bodies-",
                            "probes-",
                            "auto-locators-",
                        )
                    )
                ):
                    out.append((n.lineno, a.value))
    return out


def _image_spellings(path):
    """(line, what) for each place in the file's code (not its docstrings) that spells an evidence image name: a
    pattern of one (`\\.png`), a name built around an id (`f"{cid}.png"`, `f"{bid}-console.png"`), or a path joined
    into the evidence folder (`run / "evidence"`, `f"evidence/{name}"`)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = _docstrings(tree)
    out = []
    for n in ast.walk(tree):
        code = isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
        if code and ("\\.png" in n.value or "console.png" in n.value):
            out.append((n.lineno, n.value))
        if isinstance(n, ast.JoinedStr):
            parts = [str(v.value) for v in n.values if isinstance(v, ast.Constant)]
            built = any(isinstance(v, ast.FormattedValue) for v in n.values)
            if built and (any(p.startswith((".png", "-console")) for p in parts) or parts[:1] == ["evidence/"]):
                out.append((n.lineno, "".join(parts)))
        if (
            isinstance(n, ast.BinOp)
            and isinstance(n.op, ast.Div)
            and isinstance(n.right, ast.Constant)
            and n.right.value == "evidence"
        ):
            out.append((n.lineno, "/ 'evidence'"))
    return out


class OneOwner(unittest.TestCase):
    """Outside run_folder no code spells `.data`, a page file around its slug or an evidence image's name. The guard
    is the trust root and imports nothing from lib (ADR 0001): it keeps its own spelling."""

    def test_no_other_module_spells_an_evidence_image_name(self):
        files = [p for p in sorted((ROOT / "lib/qa_sdet").glob("*.py")) if p.name != "run_folder.py"]
        found = {str(p.relative_to(ROOT)): s for p in files if (s := _image_spellings(p))}
        self.assertEqual(found, {})

    def test_no_other_module_builds_a_run_folder_path(self):
        files = [
            p
            for p in [
                *sorted((ROOT / "lib/qa_sdet").glob("*.py")),
                *sorted((ROOT / "hooks").glob("*.py")),
                ROOT / "bin/qa-mem",
            ]
            if p.name != "run_folder.py" and not p.name.startswith("guard")
        ]
        found = {str(p.relative_to(ROOT)): s for p in files if (s := _spellings(p))}
        self.assertEqual(found, {})


if __name__ == "__main__":
    unittest.main()


class RunModes(unittest.TestCase):
    """One record per run mode (GLOSSARY: Run mode): every place that differs by mode reads one of its answers (found
    by the 2026-12-06 review: 15 comparisons in 5 modules and 4 copies of the valid set; adding spot-check meant editing
    10 lines in 9 modules)."""

    def test_each_mode_answers_the_five_questions(self):
        said = {m.name: (m.open_ended, m.ticketed, m.visit, m.stop_reason, m.precheck) for m in run_folder.MODES}
        self.assertEqual(
            said,
            {
                "ticket": (False, True, True, False, False),  # its given cases, then bugs around them; a ticket's ACs
                "explore": (True, False, True, True, False),  # the whole page, until its stop condition
                "spot-check": (False, False, False, True, False),  # one component of a secondary page (ADR 0021)
                "precheck": (False, False, False, False, True),  # read-only live checks before approvals (ADR 0013)
            },
        )
        self.assertEqual(run_folder.MODE_NAMES, tuple(said))

    def test_a_name_that_is_no_mode_reads_as_none(self):
        self.assertIs(run_folder.mode("explore"), run_folder.MODES[1])
        for name in ("map", "", None, "Explore", "locators", 3):  # an older version's map and locators runs among them
            with self.subTest(name):
                self.assertIsNone(run_folder.mode(name))

    def test_the_words_for_a_mode_name_every_mode(self):
        from qa_sdet import brief, report_sections

        self.assertEqual(set(report_sections.RUN_KINDS), set(run_folder.MODE_NAMES))
        self.assertLessEqual(set(brief.MODE_LINES), set(run_folder.MODE_NAMES))

    def test_no_module_but_this_one_compares_a_mode_to_its_name(self):
        """A new mode is one row of MODES: a comparison of a mode with its name elsewhere is an answer it skipped."""
        names = set(run_folder.MODE_NAMES)
        found = []
        for f in sorted((ROOT / "lib/qa_sdet").glob("*.py")):
            if f.name == "run_folder.py":
                continue
            for node in ast.walk(ast.parse(f.read_text())):
                if not isinstance(node, ast.Compare):
                    continue
                sides = [node.left, *node.comparators]
                said = {c.value for s in sides for c in ast.walk(s) if isinstance(c, ast.Constant) and c.value in names}
                if said and any("mode" in ast.unparse(s) for s in sides):
                    found.append(f"{f.name}:{node.lineno}: {ast.unparse(node)}")
        self.assertEqual(found, [])
