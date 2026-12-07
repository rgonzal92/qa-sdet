"""The code audit's findings in the guard and the other hooks (hooks/): each test fails on the audited commit."""

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

import guard_support as gs
from support import ROOT, Base

KEY_BODY = "MIIEowIBAAKCAQEAx7" + "A" * 46  # one line of a PEM body: base64 text, no real key
PEM = "-----BEGIN " + "RSA PRIVATE KEY-----\n" + "\n".join([KEY_BODY] * 30) + "\n-----END RSA PRIVATE KEY-----\n"


class PluginLogMasks(Base):
    def denied(self, tool, **tool_input):
        """The plugin log after Claude Code denied this file tool's call."""
        self.home.mkdir(parents=True, exist_ok=True)
        data = {
            "tool_name": tool,
            "tool_input": {"file_path": str(self.proj / "deploy/qa.pem"), **tool_input},
            "cwd": str(self.proj),
            "reason": "auto mode denied it",
        }
        subprocess.run(
            [sys.executable, str(ROOT / "hooks/denied.py")],
            input=json.dumps(data),
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.proj)},
        )
        log = (self.home / "plugin-log.jsonl").read_text()
        self.assertIn('"denial"', log)  # the denial is logged
        return log

    def test_a_denied_write_of_a_private_key_leaves_none_of_it_in_the_plugin_log(self):
        """Found by the code audit: guard_log._call_fields cuts a file tool's input to 600 characters before it masks
        it, so a private key longer than that loses its END line and only its BEGIN line is masked: the key's body
        goes into qa-out/plugin-log.jsonl."""
        self.assertNotIn(KEY_BODY[:16], self.denied("Write", content=PEM))

    def test_a_denied_edit_of_part_of_a_private_key_leaves_none_of_it_in_the_plugin_log(self):
        """The same leak with no cut: a key's first lines with no END line (an Edit's old_string). The input is logged
        as JSON, whose escaped line breaks kept the mask from reading the key's lines as one key."""
        for eol in ("\n", "\r\n"):
            with self.subTest(eol=eol):
                part = eol.join(PEM.split("\n")[:4])
                self.assertNotIn(KEY_BODY[:16], self.denied("Edit", old_string=part, new_string=""))
                (self.home / "plugin-log.jsonl").unlink()


class PiPaths(Base):
    def test_a_plan_written_through_a_home_relative_path_is_linted_and_saved(self):
        """Found by the code audit: Pi's write tool expands `~` (and pi/bridge.ts shouldRunPostToolUse does, to decide
        that the file is in qa-out), but posttooluse.file_lint joins the raw `~/…` path to the cwd, finds no run
        folder, and neither lints the plan nor saves it to memory."""
        run = self.proj / "qa-out/r"
        (run / ".data").mkdir(parents=True)
        plan = {"tickets": [{"key": "PROJ-1"}], "cases": [], "questions": [{"text": "Is 130 the maximum?"}]}
        (run / ".data/plan.json").write_text(json.dumps(plan))
        db = Path(self.tmp.name) / "hook.db"
        post = {
            "tool_name": "Write",
            "agent_type": "",
            "cwd": str(self.proj),
            "hook_event_name": "PostToolUse",
            "tool_input": {"file_path": "~/proj/qa-out/r/.data/plan.json", "path": "~/proj/qa-out/r/.data/plan.json"},
        }
        r = subprocess.run(
            [sys.executable, str(ROOT / "hooks/posttooluse.py")],
            input=json.dumps(post),
            capture_output=True,
            text=True,
            cwd=self.proj,
            env={**os.environ, "HOME": str(self.t), "QA_MEM_DB": str(db), "QA_SDET_HOST": "pi"},
        )
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertTrue(db.is_file(), "the plan was not saved to memory")
        con = sqlite3.connect(db)
        said = [x[0] for x in con.execute("SELECT text FROM questions")]
        con.close()
        self.assertIn("Is 130 the maximum?", said)


class CallTrace(unittest.TestCase):
    def setUp(self):
        gs.use_env()
        self.addCleanup(gs.restore_env)

    def test_an_unapproved_word_in_the_trace_is_a_word_never_a_typed_value_or_a_path(self):
        """Found by the code audit: when a command has no program (a lone `NAME=value`) or is a qa-mem by another
        path, check_bash blocks it by its raw first word, and trace_request writes that word as `w` into
        qa-out/.active.progress (and the run summary's `blockers` in the plugin log): the assignment's value or the
        path, where guard_log promises "a rule or a word and a hash only: no command, host, path"."""
        proj = gs.project()
        run = gs.home(proj) / "T-1"
        (run / ".data").mkdir(parents=True)
        gs.marker(proj, run_dir=str(run), slug="form")
        trace = gs.home(proj) / ".active.progress"
        for cmd, said in (
            ("API_TOKEN=hunter2-not-a-secret; playwright-cli -s=qa snapshot", "hunter2"),
            ("/home/you/old-plugin/bin/qa-mem card /x", "you"),
        ):
            with self.subTest(cmd=cmd):
                trace.unlink(missing_ok=True)
                self.assertIsNone(gs.decision(cmd, cwd=proj, agent_type=gs.EX))  # Claude Code's check: as it should
                (line,) = [json.loads(x) for x in trace.read_text().splitlines()]
                self.assertEqual(line["d"], "c")
                self.assertNotIn(said, line.get("w", ""), line)


if __name__ == "__main__":
    unittest.main()
