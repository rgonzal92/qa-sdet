"""A bug draft (qa_sdet.bug_draft, references/bug-draft.md): its text read leniently, its lint strict to the format,
where its file is, a bug's one name and its evidence files. On draft text and a temp run folder."""

import os
import tempfile
import unittest
from pathlib import Path

from support import Base, good_draft

from qa_sdet import bug_draft, core, run_folder

DRAFT = """# Speed accepts 131 on the form

**Classification:** CONFIRMED · **Severity:** HIGH · **Env:** https://qa.example · **Route:** /form · **Build:** 1.42
**Ticket:** PROJ-1 · **Case:** TC-3, tc-6 · **Repro:** 2/2 · **Found:** 2026-12-04 · **qa-mem hash:** `0123abcd4567`

## Steps
1. Open https://qa.example/form
2. Type 131
- Save

## Expected
An error — **Oracle:** AC-2: "Rejects 131"

## Actual
Saved,
no error.

## Impact
Wrong data. HIGH: wrong data saved.

## Evidence (attach these files to the Jira item)
- Network: `POST /api/zones` → 200 (redacted)

## Notes
Possibly the check compares with > instead of >=.
"""


class Reading(unittest.TestCase):
    """`parse`: what a draft says, read leniently; '' or [] for a part it lacks."""

    def test_every_field_a_reader_reads(self):
        d = bug_draft.parse(DRAFT)
        self.assertEqual(d.title, "Speed accepts 131 on the form")
        self.assertEqual(d.steps, ["Open https://qa.example/form", "Type 131", "Save"])  # numbers and bullets go
        self.assertEqual(d.steps_said, "1. Open https://qa.example/form 2. Type 131 - Save")  # as written
        self.assertEqual(d.expected, 'An error — **Oracle:** AC-2: "Rejects 131"')  # on one line, its oracle in it
        self.assertEqual(d.oracle, 'AC-2: "Rejects 131"')
        self.assertEqual(d.actual, "Saved, no error.")
        self.assertEqual(d.impact, "Wrong data. HIGH: wrong data saved.")
        self.assertEqual(d.notes, "Possibly the check compares with > instead of >=.")
        self.assertEqual((d.ticket, d.cases, d.hash), ("PROJ-1", ["TC-3", "TC-6"], "0123abcd4567"))
        self.assertEqual((d.route, d.network), ("/form", "POST /api/zones"))

    def test_a_part_it_lacks_is_empty(self):
        for text in ("", "no heading at all\n", "## Steps\n\n## Actual\n"):
            with self.subTest(text=text):
                d = bug_draft.parse(text)
                self.assertEqual((d.title, d.steps, d.expected, d.actual, d.impact, d.notes), ("", [], "", "", "", ""))
                self.assertEqual((d.oracle, d.ticket, d.cases, d.hash, d.route, d.network), ("", "", [], "", "", ""))
                self.assertEqual(d.steps_said, "")

    def test_the_first_title_line_is_the_title_wherever_it_is(self):
        for text in (
            "# Speed accepts 131\n\n## Steps\n1. Open\n",
            "\n\n# Speed accepts 131\n",  # not on line 1: the lint asks for it, the readers still find it
            "Draft for PROJ-1\n#  Speed   accepts 131 \n# Another title\n",
            "#\tSpeed accepts 131\r\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(bug_draft.parse(text).title, "Speed accepts 131")
        self.assertEqual(bug_draft.parse("## Speed accepts 131\n#\n#nospace\n").title, "")

    def test_what_must_not_guess_reads_the_title_on_line_1_only(self):
        self.assertEqual(bug_draft.first_title("#  Speed   accepts 131\r\n## Steps\n"), "Speed accepts 131")
        # a blank line before it is no line of the draft (the edge-case audit: bug-stage refused what parse read)
        self.assertEqual(bug_draft.first_title("\n# Speed accepts 131\n"), "Speed accepts 131")
        for text in ("Draft\n# Speed accepts 131\n", "#\n", "##  Speed\n", ""):
            with self.subTest(text=text):
                self.assertEqual(bug_draft.first_title(text), "")

    def test_a_heading_counts_by_its_first_word(self):
        d = bug_draft.parse(
            "# t\n\n## Steps to reproduce\n1) Open https://qa.example/form\n* Type 131\n\n## Expected result:\nAn error\n"
            "## ACTUAL behaviour\nSaved\n## Impact on users\nWrong data\n## Notes and hypotheses\nA guess\n"
            "## Stepsfor\nnot a step\n"
        )
        self.assertEqual(d.steps, ["Open https://qa.example/form", "Type 131"])
        self.assertEqual((d.expected, d.actual, d.impact, d.notes), ("An error", "Saved", "Wrong data", "A guess"))

    def test_a_drafts_file_is_read_and_a_missing_one_is_empty(self):
        with self.subTest("a BOM"), tempfile.TemporaryDirectory() as t:
            f = Path(t) / "BUG-1.md"
            f.write_bytes("\ufeff# Speed accepts 131\n".encode())
            self.assertEqual(bug_draft.load(f), "# Speed accepts 131\n")
            self.assertEqual(bug_draft.read(f).title, "Speed accepts 131")
            self.assertEqual(bug_draft.lint(bug_draft.load(f))[:1], [(False, "draft has no ## Steps section")])
        with self.subTest("missing"):
            self.assertEqual(bug_draft.read(Path("/nonexistent/bugs/BUG-1.md")).title, "")
        with self.subTest("a NUL in the path"):
            self.assertEqual(bug_draft.read("/tmp/x\0y").steps, [])


class Lint(unittest.TestCase):
    """`lint`: [(critical, problem)] of a draft's form, strict to references/bug-draft.md."""

    H = core.bug_hash("/form", "131 saved")

    def test_a_draft_in_the_format_passes(self):
        self.assertEqual(bug_draft.lint(good_draft(self.H)), [])
        self.assertEqual(bug_draft.lint(DRAFT), [])

    def test_each_rule_of_the_format(self):
        for change, want in (
            ({"title": "#"}, "draft has no '# <title>' first line"),
            ({"title": "\n# Speed accepts 131"}, "draft starts with a blank line: put its '# <title>' on line 1"),
            ({"step1": "1. Open /form"}, "draft Step 1 doesn't open the full URL"),
            ({"oracle": ""}, "draft names no **Oracle:** (AC, rule or invariant) for the expected result"),
            ({"repro": "1/2"}, "draft says CONFIRMED with Repro 1/…: one hit is SUSPECTED"),
        ):
            with self.subTest(want=want):
                self.assertEqual(bug_draft.lint(good_draft(self.H, **change)), [(False, want)])
        for section in ("Steps", "Expected", "Actual", "Evidence"):
            with self.subTest(section=section):
                text = good_draft(self.H).replace(f"## {section}\n", f"## {section.lower()}x\n")
                self.assertIn((False, f"draft has no ## {section} section"), bug_draft.lint(text))
        self.assertEqual(bug_draft.lint(good_draft(self.H, repro="1/2", cls="SUSPECTED")), [])

    def test_step1_variants_wrapped_url_notes_list_and_fenced_headings(self):
        """#154: Step 1 URL check handles 1)/-/indented steps and wrapped URLs inside ## Steps only; fenced headings
        never count as real title or sections."""
        for bad_step in ("1) Open /form", "- Open /form", " 1. Open /form"):
            with self.subTest(bad_step=bad_step):
                self.assertEqual(
                    bug_draft.lint(good_draft(self.H, step1=bad_step)),
                    [(False, "draft Step 1 doesn't open the full URL")],
                )
        # 1) with full URL followed by a numbered list in Notes must not misfire
        with_notes = (
            good_draft(self.H, step1="1) Open https://qa.example/form") + "\n## Notes\n1. The check uses > not >=\n"
        )
        self.assertEqual(bug_draft.lint(with_notes), [])
        # Wrapped Step 1 with URL on continuation line passes
        wrapped = good_draft(self.H, step1="1. Open\n   https://qa.example/form")
        self.assertEqual(bug_draft.lint(wrapped), [])

        # Headings inside a fenced code block never count for lint or parse
        fenced_only = (
            "# Title\n\n```md\n## Steps\n1. Open https://qa.example/form\n## Expected\n**Oracle:** x\n"
            "## Actual\nfail\n## Evidence\nnone\n```\n"
        )
        msgs = [m for _, m in bug_draft.lint(fenced_only)]
        for h in ("## Steps", "## Expected", "## Actual", "## Evidence"):
            self.assertIn(f"draft has no {h} section", msgs)
        fenced_actual = good_draft(self.H) + "\n## Actual\n```md\n## Zone 4\n```\nStill actual.\n"
        self.assertIn("Still actual.", bug_draft.parse(fenced_actual).actual)
        fenced_title = "```sh\n# clear the cache first\n```\n\nBody\n"
        self.assertEqual(bug_draft.parse(fenced_title).title, "")
        self.assertEqual(bug_draft.first_title(fenced_title), "")


class Paths(Base):
    """`file`: where a bug's draft is in its run folder; `resolve`: the absolute path memory stores for a run file's
    `draft_path`."""

    def test_a_bugs_draft_is_bugs_its_id_md(self):
        self.assertEqual(bug_draft.file(Path("/r"), "BUG-3"), Path("/r/bugs/BUG-3.md"))

    def test_a_relative_path_is_the_projects_then_the_run_folders(self):
        out = self.proj / "qa-out" / "form"
        (out / "bugs").mkdir(parents=True)
        (out / "bugs/BUG-1.md").write_text("x")
        want = str((out / "bugs/BUG-1.md").resolve())
        for given in ("qa-out/form/bugs/BUG-1.md", "bugs/BUG-1.md"):
            with self.subTest(given=given):
                self.assertEqual(bug_draft.resolve(given, out), want)
                self.assertEqual(bug_draft.resolve(given, run_folder.data(out)), want)  # a run file in .data/
        none = str(self.proj.resolve() / "bugs/BUG-9.md")
        self.assertEqual(bug_draft.resolve("bugs/BUG-9.md", out), none)  # none there: the project's

    def test_a_moved_folders_old_absolute_path_is_its_own_draft(self):
        """A run file keeps the absolute draft path it was written with; once rundir moves the folder into tickets/,
        that path is gone and the draft is the folder's own bugs/<name>: memory must not get the dead path back."""
        out = self.proj / "qa-out"
        new = out / "tickets/PROJ-1-speed"
        (new / "bugs").mkdir(parents=True)
        (new / "bugs/BUG-1.md").write_text("x")
        gone = str(out / "PROJ-1-speed/bugs/BUG-1.md")
        elsewhere = str(self.t / "other/bugs/BUG-2.md")  # missing, and no draft of that name here
        self.assertEqual(bug_draft.resolve(gone, run_folder.data(new)), str((new / "bugs/BUG-1.md").resolve()))
        self.assertEqual(bug_draft.resolve(elsewhere, new), elsewhere)
        self.assertEqual(bug_draft.resolve(str(new / "bugs/BUG-1.md"), new), str(new / "bugs/BUG-1.md"))

    def test_no_path_is_none_and_no_folder_keeps_it(self):
        for empty in ("", None):
            self.assertIsNone(bug_draft.resolve(empty, self.proj))  # a re-sighting keeps memory's draft path
        self.assertEqual(bug_draft.resolve("bugs/BUG-1.md", None), "bugs/BUG-1.md")
        self.assertEqual(
            bug_draft.resolve("~/x/bugs/BUG-1.md", self.proj), os.path.expanduser("~/x/bugs/BUG-1.md")
        )  # absolute once expanded


class Naming(Base):
    """`name`: a bug's one name: its draft's title, else its run file's title; '' for neither."""

    def test_the_drafts_title_then_the_run_files_title(self):
        run = self.proj / "run"
        (run / "bugs").mkdir(parents=True)
        b = {"id": "BUG-1", "title": "  Speed   saved "}
        self.assertEqual(bug_draft.name(b, run), "Speed saved")  # no draft
        (run / "bugs/BUG-1.md").write_text("no title line\n\n## Steps\n1. Open\n")
        self.assertEqual(bug_draft.name(b, run), "Speed saved")  # a draft with no title
        (run / "bugs/BUG-1.md").write_text("\n# Speed accepts 131\n")
        self.assertEqual(bug_draft.name(b, run), "Speed accepts 131")  # the draft's, even off line 1
        self.assertEqual(bug_draft.name({"id": "BUG-2", "title": ""}, run), "")  # a renderer names it by its id
        self.assertEqual(bug_draft.name({"title": "Known one"}, run), "Known one")  # a re-sighting: no draft
        self.assertEqual(bug_draft.name({"hash": "abc"}, run), "")


class Evidence(Base):
    """`evidence`: (path in the run folder, kind) of each non-empty evidence file a bug has, each once."""

    def setUp(self):
        super().setUp()
        self.run = self.proj / "run"
        (self.run / "evidence").mkdir(parents=True)
        (self.run / "repro").mkdir()

    def files(self, *names, empty=()):
        for n in names:
            (self.run / n).write_bytes(b"x")
        for n in empty:
            (self.run / n).write_bytes(b"")

    def test_each_file_once_in_one_order(self):
        self.files(
            "evidence/BUG-1.png",
            "evidence/BUG-1-10.png",
            "evidence/BUG-1-2.png",
            "evidence/BUG-1-console.png",
            "evidence/BUG-1.webm",
            "evidence/BUG-1-network.txt",
            "evidence/dark.png",
            "evidence/BUG-12.png",  # another bug's
            "repro/BUG-1.spec.ts",
        )
        self.assertEqual(
            bug_draft.evidence(self.run, {"id": "BUG-1", "evidence": "evidence/dark.png"}),
            [
                ("evidence/BUG-1.png", "image"),
                ("evidence/BUG-1-2.png", "more"),  # natural order: 2 before 10
                ("evidence/BUG-1-10.png", "more"),
                ("evidence/dark.png", "named"),  # the image the bug names
                ("evidence/BUG-1-console.png", "console"),
                ("evidence/BUG-1.webm", "video"),
                ("evidence/BUG-1-network.txt", "network"),
                ("repro/BUG-1.spec.ts", "spec"),
            ],
        )

    def test_a_bugs_images_are_found_in_any_letter_case(self):  # #74 decision 7: bug-1-x.png already counted
        self.files(
            "evidence/bug-1.png",
            "evidence/Bug-1-X.png",
            "evidence/bug-1-Console.PNG",
            "evidence/bug-10.png",
            "evidence/bug-1.WEBM",
            "evidence/Bug-1-Network.TXT",
        )
        self.assertEqual(
            bug_draft.evidence(self.run, {"id": "BUG-1"}),
            [
                ("evidence/bug-1.png", "image"),
                ("evidence/Bug-1-X.png", "more"),
                ("evidence/bug-1-Console.PNG", "console"),
                ("evidence/bug-1.WEBM", "video"),
                ("evidence/Bug-1-Network.TXT", "network"),
            ],
        )

    def test_an_empty_file_or_a_name_out_of_evidence_is_none(self):
        self.files("evidence/BUG-1-2.png", empty=("evidence/BUG-1.png", "evidence/BUG-1.webm"))
        for named in ("..", ".", "", "../../etc/passwd", "evidence/BUG-1-2.png"):
            with self.subTest(named=named):
                self.assertEqual(
                    bug_draft.evidence(self.run, {"id": "BUG-1", "evidence": named}), [("evidence/BUG-1-2.png", "more")]
                )
        self.assertEqual(bug_draft.evidence(self.run, {"hash": "abc"}), [])
        self.files("evidence/BUG-1-console.png")  # named as the bug's evidence: still its console image
        self.assertEqual(
            bug_draft.evidence(self.run, {"id": "BUG-1", "evidence": "evidence/BUG-1-console.png"}),
            [("evidence/BUG-1-2.png", "more"), ("evidence/BUG-1-console.png", "console")],
        )
        self.files("evidence/k.png")
        self.assertEqual(bug_draft.evidence(self.run, {"evidence": "k.png"}), [("evidence/k.png", "named")])

    def test_a_text_file_the_scrub_cant_read_is_left_out_and_named(self):  # #69: it was attached unscrubbed
        self.files("evidence/BUG-1.png", "evidence/BUG-1-network.txt")
        (self.run / "repro/BUG-1.spec.ts").write_bytes(b"// caf\xe9\n")  # not UTF-8: a spec has no fallback
        (self.run / "evidence/calls.json").write_bytes(b'{"token": "abc", ')  # no JSON
        b = {"id": "BUG-1", "evidence": "evidence/calls.json"}
        self.assertEqual(
            bug_draft.evidence(self.run, b),
            [("evidence/BUG-1.png", "image"), ("evidence/BUG-1-network.txt", "network")],
        )
        self.assertEqual(bug_draft.unscrubbable(self.run, b), ["evidence/calls.json", "repro/BUG-1.spec.ts"])
        self.assertEqual(bug_draft.unscrubbable(self.run, {"id": "BUG-2"}), [])
        # #153: unknown suffixes (.xml, no suffix) reported unscrubbable; .har and .log scrubbed by audit.scrub_run
        from qa_sdet import audit

        ev = self.run / "evidence"
        (ev / "resp.xml").write_text("<password>hunter2hunter2</password>")
        (ev / "curl-out").write_text("password=hunter2hunter2")
        (ev / "BUG-3-network.log").write_text("password=hunter2hunter2")
        (ev / "BUG-3.har").write_text('{"postData": {"text": "{\\"password\\": \\"hunter2hunter2\\"}"}}')
        audit.scrub_run(self.run)
        self.assertNotIn("hunter2hunter2", (ev / "BUG-3-network.log").read_text())
        self.assertNotIn("hunter2hunter2", (ev / "BUG-3.har").read_text())
        self.assertEqual(
            bug_draft.unscrubbable(self.run, {"id": "BUG-4", "evidence": "evidence/resp.xml"}), ["evidence/resp.xml"]
        )
        self.assertEqual(
            bug_draft.unscrubbable(self.run, {"id": "BUG-5", "evidence": "evidence/curl-out"}), ["evidence/curl-out"]
        )
        self.assertEqual(bug_draft.evidence(self.run, {"id": "BUG-4", "evidence": "evidence/resp.xml"}), [])

    def test_a_linked_extra_is_left_out(self):
        self.files("evidence/BUG-1.png")
        (self.run / "evidence/BUG-1-x.png").symlink_to(self.run / "evidence/BUG-1.png")
        self.assertEqual(bug_draft.evidence(self.run, {"id": "BUG-1"}), [("evidence/BUG-1.png", "image")])

    def test_a_bug_file_linked_out_of_the_folder_is_no_evidence(self):
        """#72 E6: _more_images and case_evidence_paths refuse links, the bug's own files did not, and scrub_run skips a
        link: an unscrubbed file outside the run folder became an attachment."""
        outside = self.proj / "outside"
        outside.mkdir()
        for name in ("BUG-1.png", "BUG-1-network.txt", "BUG-1.webm", "k.png"):
            (outside / name).write_bytes(b"x")
            (self.run / "evidence" / name).symlink_to(outside / name)
        (self.run / "repro/BUG-1.spec.ts").symlink_to(outside / "BUG-1.png")
        self.assertEqual(bug_draft.evidence(self.run, {"id": "BUG-1", "evidence": "evidence/k.png"}), [])

    def test_files_in_a_linked_evidence_folder_are_no_evidence(self):
        outside = self.proj / "outside"
        outside.mkdir()
        (outside / "BUG-1.png").write_bytes(b"x")
        (self.run / "evidence").rmdir()
        (self.run / "evidence").symlink_to(outside)
        self.assertEqual(bug_draft.evidence(self.run, {"id": "BUG-1"}), [])


if __name__ == "__main__":
    unittest.main()
