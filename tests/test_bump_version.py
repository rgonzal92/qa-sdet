"""make bump (tools/bump_version.py): the level the commits since the last tag call for, and the version's three copies."""

import json
import re
import sys
import unittest

from support import ROOT

sys.path.insert(0, str(ROOT / "tools"))

import bump_version as bv

LIB = ["lib/qa_sdet/core.py"]


class Level(unittest.TestCase):
    def test_the_highest_commit_type_wins(self):
        cases = [
            (["fix: a", "docs: b"], "patch"),
            (["perf(scan): faster"], "patch"),
            (["fix: a", "feat(cli): b"], "minor"),
            (["feat!: drop a flag"], "major"),
            (["fix(guard)!: refuse more"], "major"),
            (["fix: a\n\nBREAKING CHANGE: the log format changed"], "major"),
            (["refactor: split a module"], "patch"),  # a runtime file changed: at least a patch
        ]
        for msgs, want in cases:
            self.assertEqual(bv.level(msgs, LIB, "1.2.3")[0], want, msgs)

    def test_a_breaking_change_is_a_minor_while_the_version_is_0x(self):
        lvl, reason = bv.level(["feat!: new log format"], LIB, "0.5.1")
        self.assertEqual(lvl, "minor")
        self.assertIn("breaking", reason)

    def test_an_agent_prompt_edited_in_a_docs_commit_is_a_patch(self):
        self.assertEqual(bv.level(["docs: reword"], ["skills/qa-feedback/SKILL.md"], "0.5.1")[0], "patch")

    def test_no_runtime_file_changed_no_bump(self):
        lvl, reason = bv.level(["feat: a test helper"], ["tests/test_x.py", "README.md", "docs/GUIDE.md"], "0.5.1")
        self.assertIsNone(lvl)
        self.assertTrue(reason.startswith("no bump"), reason)
        self.assertIsNone(bv.level([], [], "0.5.1")[0])

    def test_every_runtime_folder_triggers(self):
        for p in (
            "lib/x.py",
            "hooks/guard.py",
            "bin/qa-mem",
            "skills/a/SKILL.md",
            "agents/a.md",
            "references/r.md",
            ".claude-plugin/plugin.json",
        ):
            self.assertEqual(bv.level(["chore: x"], [p], "0.5.1")[0], "patch", p)
        self.assertIsNone(bv.level(["chore: x"], ["libs/x.py", "tools/bump_version.py"], "0.5.1")[0])

    def test_the_reason_names_the_level_counts_and_folders(self):
        _, reason = bv.level(["feat: a", "fix: b", "fix: c"], ["lib/a.py", "skills/b/SKILL.md", "tests/t.py"], "0.5.1")
        self.assertEqual(reason, "minor: 1 feat, 2 fix commits; runtime files changed (lib/, skills/)")

    def test_bumped(self):
        self.assertEqual([bv.bumped("0.5.1", lv) for lv in ("patch", "minor", "major")], ["0.5.2", "0.6.0", "1.0.0"])


class VersionCopies(unittest.TestCase):
    def test_plugin_json_pyproject_and_uv_lock_agree(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["version"]
        pyproject = re.search(r'(?m)^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text()).group(1)
        lock = re.search(r'name = "qa-sdet"\nversion = "([^"]+)"', (ROOT / "uv.lock").read_text()).group(1)
        self.assertEqual((pyproject, lock), (plugin, plugin), "run `make bump`, or `uv lock` after a version edit")
        self.assertEqual(bv.read_version(), plugin)


if __name__ == "__main__":
    unittest.main()
