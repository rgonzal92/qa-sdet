"""make bump (tools/bump_version.py): the level the commits since the last tag call for, and the version's four copies."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_a_commit_type_is_not_case_sensitive(self):
        # Conventional Commits 1.0.0, item 15: only BREAKING CHANGE is case sensitive
        for msgs, want in (
            (["Feat: add a flag"], "minor"),
            (["FEAT(cli): add a flag"], "minor"),
            (["Fix!: drop a flag"], "major"),
        ):
            lvl, reason = bv.level(msgs, LIB, "1.2.3")
            self.assertEqual(lvl, want, msgs)
        self.assertEqual(bv.level(["Feat: a", "feat: b"], LIB, "1.2.3")[1].split(";")[0], "minor: 2 feat commits")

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
            "pi/index.ts",
            "package.json",
        ):
            self.assertEqual(bv.level(["chore: x"], [p], "0.5.1")[0], "patch", p)
        self.assertIsNone(bv.level(["chore: x"], ["libs/x.py", "tools/bump_version.py"], "0.5.1")[0])

    def test_the_reason_names_the_level_counts_and_folders(self):
        _, reason = bv.level(["feat: a", "fix: b", "fix: c"], ["lib/a.py", "skills/b/SKILL.md", "tests/t.py"], "0.5.1")
        self.assertEqual(reason, "minor: 1 feat, 2 fix commits; runtime files changed (lib/, skills/)")

    def test_bumped(self):
        self.assertEqual([bv.bumped("0.5.1", lv) for lv in ("patch", "minor", "major")], ["0.5.2", "0.6.0", "1.0.0"])


class TempRepo(unittest.TestCase):
    """`bv.main()` run against a throwaway git repo at 0.9.1, tagged v0.9.1, with `true` standing in for `uv lock`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".claude-plugin").mkdir()
        (self.root / "lib").mkdir()
        (self.root / ".claude-plugin/plugin.json").write_text('{\n  "version": "0.9.1"\n}\n')
        (self.root / "package.json").write_text('{\n  "name": "qa-sdet",\n  "version": "0.9.1"\n}\n')
        (self.root / "pyproject.toml").write_text('[project]\nversion = "0.9.1"\n')
        (self.root / "uv.lock").write_text('name = "qa-sdet"\nversion = "0.9.1"\n')
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.email", "a@a"), ("user.name", "a"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
            self.git("config", k, v)
        self.commit("chore: base")
        self.git("tag", "-a", "v0.9.1", "-m", "v0.9.1")
        for name, value in (
            ("ROOT", self.root),
            ("PLUGIN_JSON", self.root / ".claude-plugin/plugin.json"),
            ("PACKAGE_JSON", self.root / "package.json"),
            ("PYPROJECT", self.root / "pyproject.toml"),
        ):
            patcher = mock.patch.object(bv, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout

    def commit(self, subject, path=None):
        if path:
            (self.root / path).write_text(path)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def bump(self, uv="true"):
        with mock.patch.dict(os.environ, {"UV": uv}), contextlib.redirect_stdout(io.StringIO()):
            return bv.main()

    def version(self):
        return bv.read_version()


class Main(TempRepo):
    def test_a_runtime_file_with_a_non_ascii_name_is_a_runtime_file(self):
        # git quotes such a path in its default output ("lib/\303\251.py"), so it matched no folder
        self.commit("fix: handle a name", "lib/\u00e9.py")
        self.assertEqual(self.bump(), 0)
        self.assertEqual(self.version(), "0.9.2")
        self.assertIn("v0.9.2", self.git("tag").split())

    def assert_failed_bump_changes_nothing(self, uv="true", pre_commit=None):
        self.commit("fix: a", "lib/a.py")
        if pre_commit:  # the hook is installed after the commit it would refuse
            hook = self.root / ".git/hooks/pre-commit"
            hook.write_text(pre_commit)
            hook.chmod(0o755)
        before = (self.git("status", "--porcelain"), self.git("rev-parse", "HEAD"), self.git("tag"))
        with self.assertRaises((subprocess.CalledProcessError, SystemExit)):
            self.bump(uv=uv)
        self.assertEqual((self.git("status", "--porcelain"), self.git("rev-parse", "HEAD"), self.git("tag")), before)
        self.assertEqual(self.version(), "0.9.1")
        self.assertIn('version = "0.9.1"', (self.root / "pyproject.toml").read_text())
        self.assertIn('"version": "0.9.1"', (self.root / "package.json").read_text())

    def test_a_failed_uv_lock_puts_the_version_files_back(self):
        # else the files stay edited and the next `make bump` says "commit or stash your changes first"
        self.assert_failed_bump_changes_nothing(uv="false")

    def test_a_refused_release_commit_puts_the_version_files_back(self):
        self.assert_failed_bump_changes_nothing(pre_commit="#!/bin/sh\nexit 1\n")

    def test_a_tag_left_by_an_undone_bump_is_found_before_anything_is_changed(self):
        self.commit("fix: a", "lib/a.py")
        self.assertEqual(self.bump(), 0)  # the bump the user then undoes with a reset, which leaves its tag
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.assertEqual(self.version(), "0.9.1")
        before = (self.git("status", "--porcelain"), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.bump(), 1)
        self.assertEqual((self.git("status", "--porcelain"), self.git("rev-parse", "HEAD")), before)
        self.assertEqual(self.version(), "0.9.1")


class VersionCopies(unittest.TestCase):
    def test_plugin_json_pyproject_and_uv_lock_agree(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["version"]
        pkg = json.loads((ROOT / "package.json").read_text())["version"]
        pyproject = re.search(r'(?m)^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text()).group(1)
        lock = re.search(r'name = "qa-sdet"\nversion = "([^"]+)"', (ROOT / "uv.lock").read_text()).group(1)
        self.assertEqual(
            (pkg, pyproject, lock), (plugin, plugin, plugin), "run `make bump`, or `uv lock` after a version edit"
        )
        self.assertEqual(bv.read_version(), plugin)


if __name__ == "__main__":
    unittest.main()
