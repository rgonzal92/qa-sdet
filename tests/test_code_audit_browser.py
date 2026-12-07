"""Code audit findings in the browser session and evidence flow (session, evidence): each test fails on the audited
commit because of the bug its docstring names."""

import builtins
import json
import subprocess
import unittest
from unittest import mock

from test_evidence import HAVE_PIL, no_pillow, rc_res, sample_png, shot_file

from support import SESSION_CFG, Base, FakeBrowser, cli, done

from qa_sdet import evidence, run_folder

LABEL = "Saved 131 although the max is 130"


class BuildRead(Base):
    """The build read source by source (session._read_build), when the sign-in check's run-code read none."""

    def test_a_build_eval_that_answers_an_error_with_exit_0_is_no_build(self):
        """Found by the code audit: _read_build runs its eval through pw_run, not pw_raw, so playwright-cli's error
        printed as the answer with exit 0 (`### Error`) is taken as the build text and printed as the build."""
        self.config(**SESSION_CFG)
        seq = [
            done(0, out="opened"),  # browser-open
            done(0, out='{"host":"qa.example.com","hasPassword":false}\n'),  # the sign-in check: no `builds` read
            done(0, out="### Error\nTypeError: Cannot read properties of null (reading 'textContent')\n"),
            done(0),  # close
        ]
        with mock.patch.object(subprocess, "run", side_effect=seq):
            code, out, err = cli("session-check", "--build")
        self.assertEqual((code, out), (0, "ok  build=unknown\n"), err)


class StagedName(Base):
    """The dot-temp name an evidence image is written to before finish checks it (Shot.staged)."""

    def setUp(self):
        super().setUp()
        self.png = self.proj / "qa-out/r/evidence/BUG-1.png"
        self.png.parent.mkdir(parents=True)
        self.victim = self.t / "victim.txt"

    def take(self, pillow):
        """`qa-mem evidence` on BUG-1.png with a link planted at its staged name; the fake page writes its screenshot
        to the path its data names, following a link there as the browser's own file write does."""
        self.victim.write_text("keep")
        run_folder.staged(self.png).unlink(missing_ok=True)
        run_folder.staged(self.png).symlink_to(self.victim)

        def fake(cmd):
            if (f := shot_file(cmd)) is not None:
                f.write_bytes(sample_png(1280, 720))
            return rc_res(boxes=[[10, 20, 30, 40]], shot=True)

        with FakeBrowser(fake), mock.patch.object(evidence, "has_pillow", return_value=pillow):
            if pillow:
                return cli("evidence", str(self.png), "--selector", "#speed", "--label", LABEL)
            with mock.patch.object(builtins, "__import__", no_pillow):
                return cli("evidence", str(self.png), "--selector", "#speed", "--label", LABEL)

    def test_a_link_at_the_staged_name_is_not_written_through(self):
        """Found by the code audit: capture hands the page the staged name `.BUG-1.png.tmp` without removing what is
        there, so a link planted at it (the very name test_planted_temp_link_is_not_written_through plants) has the
        screenshot written outside evidence/, and without Pillow the link itself is renamed to the evidence name."""
        for pillow in (True, False) if HAVE_PIL else (False,):
            with self.subTest(pillow=pillow):
                code, out, err = self.take(pillow)
                self.assertEqual(code, 0, err)
                self.assertEqual(self.victim.read_bytes(), b"keep")  # nothing written outside evidence/
                self.assertFalse(self.png.is_symlink())


class LetterCase(Base):
    """An image's name is recognised ignoring letter case (run_folder.find_image: tc-1.png is TC-1's)."""

    def test_a_failed_image_leaves_no_earlier_image_of_its_owner_in_another_letter_case(self):
        """Found by the code audit: finish's one failure rule removes only the exact spelling it was given, so after a
        failed `qa-mem evidence evidence/tc-1.png` an earlier TC-1.png stays, and the report finds it as TC-1's image
        (find_image ignores case): the earlier image is cited as this one, which the rule exists to prevent."""
        ev = self.proj / "qa-out/r/evidence"
        ev.mkdir(parents=True)
        (ev / "TC-1.png").write_bytes(sample_png(1280, 720))
        missing = {"status": "missing", "target": "#msg"}
        with (
            FakeBrowser(lambda cmd: done(0, out=json.dumps(missing) + "\n")),
            mock.patch.object(evidence, "has_pillow", return_value=True),
        ):
            code, _, _ = cli("evidence", str(ev / "tc-1.png"), "--selector", "#msg", "--label", LABEL)
        self.assertEqual(code, 1)
        names = run_folder.evidence_names(ev.parent)
        self.assertNotIn(run_folder.find_image(names, "TC-1"), names)


if __name__ == "__main__":
    unittest.main()
