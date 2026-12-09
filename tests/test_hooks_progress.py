"""The PostToolUse hook in a live run: the call trace an explorer's calls leave, and no nudge from it. Each test makes
dozens of hook calls, so the file is its own: `make test` runs a file per process."""

import os
from pathlib import Path

from test_hooks import HookCase


class Progress(HookCase):
    """The trace is kept for explorers only, says nothing to the agent, and a planted trace file is never followed."""

    def test_an_explorer_hears_no_wind_down_however_long_it_runs(self):
        """No limits: a run goes until the agent reaches its verdict, whatever keys an older marker still holds."""
        import time

        self.default_run(max_turns=5, budget=20, used=19, deadline=time.time() + 30)
        self.assertEqual([self.pw(f"playwright-cli -s=qa click e{n}") for n in range(60)], [""] * 60)
        self.assertFalse((self.home / ".active.warned").exists())

    def test_the_progress_count_is_for_explorers_only(self):
        self.default_run()
        for agent in ("", "qa-sdet:qa-mapper", "qa-sdet:qa-reviewer", "qa-sdet:qa-crawler"):
            self.assertEqual([self.pw(f"playwright-cli click e{n}", agent=agent) for n in range(15)], [""] * 15, agent)
        self.assertFalse((self.home / ".active.progress").exists())

    def test_a_planted_or_malformed_progress_file_is_never_followed_and_never_fails(self):
        self.default_run()
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep")
        link = self.home / ".active.progress"
        link.symlink_to(victim)
        for n in range(15):
            self.assertEqual(self.pw(f"playwright-cli -s=qa click e{n}"), "")  # no count: the link is not trusted
        self.assertEqual(victim.read_text(), "keep")
        link.unlink()
        link.write_text("{oops\n[1]\n" + "\x00" * 50 + "\n")
        self.assertEqual(self.pw("playwright-cli -s=qa click e1"), "")
        link.unlink()
        os.mkfifo(link)  # opening it must neither block nor fail the hook
        self.assertEqual(self.pw("playwright-cli -s=qa click e1"), "")

    def test_an_explorer_hears_no_nudge_and_its_trace_lines_stay_lean(self):
        """No budgets or behaviour nudges (AGENTS.md): only the call trace run-cases and plugin-log analyze read."""
        d = self.rundir("2026-11-25-PROJ-1")
        self.default_run(run_dir=str(d), slug="form", mode="ticket")
        said = [self.pw("playwright-cli -s=qa click e5", failed=True) for _ in range(4)]
        said += [self.pw("playwright-cli -s=qa snapshot") for _ in range(9)]
        said += [self.pw("playwright-cli -s=qa fill e1 'x'"), self.pw("playwright-cli -s=qa eval 'b.click()'")]
        said += [self.pw("playwright-cli -s=qa mousedown"), self.pw("qa-mem case x --slug form TC-1 PASS --note y")]
        said += [self.pw("playwright-cli -s=qa snapshot | jq .") for _ in range(12)]
        self.assertEqual(said, [""] * len(said))
        lines = self.progress()
        self.assertEqual(len(lines), len(said))
        for r in lines:
            self.assertLessEqual(set(r), {"e", "t", "s", "k", "ok", "v", "ts", "id", "sn", "rb"}, r)  # sn, rb: counts
        self.assertEqual({r["t"] for r in lines}, {"pw", "o"})
        self.assertNotIn("nudge", {r.get("type") for r in self._read_plugin_log()})
