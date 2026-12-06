"""`ticket_change`, what a ticket changed as git and Jira say it (ADR 0014), on real temporary repos: the commits on HEAD
naming the key with their files, the folders git could not read, the sibling repos, the uncommitted files, Jira's pull
request count, and a file's changed lines at a commit. Asserted on the record: no router, no page, no walk."""

import json
import os
import subprocess
from unittest import mock

from support import Base, done, fake_acli, git, git_repo

from qa_sdet import core, ticket_change

REAL_RUN = subprocess.run
DEV_FIELD = "{pullrequest={dataType=pullrequest, state=MERGED, stateCount=2}}"  # Jira's Development field, summarized


class Commits(Base):
    def setUp(self):
        super().setUp()
        self.web = git_repo(self.t / "web", {"src/a.ts": "export const a = 1;\n"})

    def commit(self, message, files, repo=None):
        repo = repo or self.web
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", message)

    def test_the_commits_naming_the_key_as_a_whole_word_any_case_newest_first_with_their_files(self):
        self.commit("PROJ-7: a border", {"src/a.ts": "export const a = 2;\n"})
        self.commit("PROJ-70 raise the limit", {"src/b.ts": "export const b = 1;\n"})  # another ticket
        self.commit("Tidy the badge\n\nRefs proj-7.", {"src/c.ts": "export const c = 1;\n", "api/v.py": "x = 1\n"})
        with fake_acli(installed=False):
            change = ticket_change.read([str(self.web)], "PROJ-7")
        self.assertEqual(
            [(c.subject, c.folder, c.top, c.prefix, c.inside, c.outside) for c in change.commits],
            [
                ("Tidy the badge", str(self.web), str(self.web), "", ["api/v.py", "src/c.ts"], []),
                ("PROJ-7: a border", str(self.web), str(self.web), "", ["src/a.ts"], []),
            ],
        )
        self.assertTrue(all(len(c.sha) == 40 and c.when > 0 for c in change.commits))
        self.assertEqual(
            (change.key, change.folders, change.unread, change.siblings, change.uncommitted, change.pull_requests),
            ("PROJ-7", [str(self.web)], [], None, {}, None),  # a commit names it: Jira is not asked
        )

    def test_a_folder_inside_a_larger_repository_names_its_files_inside_and_the_others_from_the_top(self):
        mono = git_repo(self.t / "mono", {"web/src/a.ts": "export const a = 1;\n", "api/v.py": "x = 1\n"})
        self.commit("PROJ-7 both", {"web/src/a.ts": "export const a = 2;\n", "api/v.py": "x = 2\n"}, repo=mono)
        [c] = ticket_change.read([str(mono / "web")], "PROJ-7").commits
        self.assertEqual(
            (c.folder, c.top, c.prefix, c.inside, c.outside),
            (str(mono / "web"), str(mono.resolve()), "web/", ["src/a.ts"], ["api/v.py"]),
        )

    def test_a_stray_git_folder_inside_a_larger_repository_leaves_its_files_split_by_git(self):
        mono = git_repo(self.t / "mono", {"frontend/src/a.ts": "export const a = 1;\n", "backend/h.py": "x = 1\n"})
        self.commit("PROJ-7 both", {"frontend/src/a.ts": "export const a = 2;\n", "backend/h.py": "x = 2\n"}, repo=mono)
        (mono / "frontend" / ".git").mkdir()  # empty: no repository, git reads the one above
        [c] = ticket_change.read([str(mono / "frontend")], "PROJ-7").commits
        self.assertEqual(
            (c.top, c.prefix, c.inside, c.outside), (str(mono.resolve()), "frontend/", ["src/a.ts"], ["backend/h.py"])
        )

    def test_a_history_git_cannot_read_is_unread_and_jira_is_not_asked(self):
        self.commit("PROJ-7: a border", {"src/a.ts": "export const a = 2;\n"})

        def run(argv, **kw):
            if argv[0] == "git" and "log" in argv:
                return done(128, err="fatal: bad object HEAD")
            return REAL_RUN(argv, **kw)

        with mock.patch.object(subprocess, "run", side_effect=run), fake_acli(installed=False):
            change = ticket_change.read([str(self.web)], "PROJ-7")
        self.assertEqual((change.commits, change.unread, change.pull_requests), ([], [str(self.web)], None))

    def test_with_no_commit_naming_the_key_jira_counts_the_pull_requests(self):
        plain = self.t / "plain"  # no git: no commit, no unread history
        plain.mkdir()
        view = json.dumps({"key": "PROJ-9", "fields": {"customfield_10000": DEV_FIELD}})
        with fake_acli(returns=done(0, out=view)) as acli:
            change = ticket_change.read([str(self.web), str(plain)], "PROJ-9")
        self.assertEqual((change.commits, change.unread, change.pull_requests), ([], [], 2))
        [(argv,), _] = acli.call_args
        self.assertEqual(argv[1:], ["jira", "workitem", "view", "PROJ-9", "--fields", "*all", "--json"])

    def test_the_uncommitted_files_are_read_with_dirty_or_for_a_key_no_commit_names(self):
        (self.web / "src/a.ts").write_text("export const a = 3;\n")
        (self.web / "src/new.ts").write_text("export const n = 1;\n")  # untracked
        want = {str(self.web / "src/a.ts"): "src/a.ts", str(self.web / "src/new.ts"): "src/new.ts"}
        with fake_acli(installed=False):
            self.assertEqual(ticket_change.read([str(self.web)], "PROJ-99").uncommitted, want)
            self.assertEqual(ticket_change.read([str(self.web)], "", dirty=True).uncommitted, want)
            self.assertEqual(ticket_change.read([str(self.web)], "").uncommitted, {})
            git(self.web, "commit", "-q", "--allow-empty", "-m", "PROJ-99 nothing")
            self.assertEqual(ticket_change.read([str(self.web)], "PROJ-99").uncommitted, {})  # a commit names it
            self.assertEqual(ticket_change.read([str(self.web)], "PROJ-99", dirty=True).uncommitted, want)

    def test_a_commits_changed_lines_are_its_new_side_hunks(self):
        lines = [f"export const v{i} = {i};\n" for i in range(8)]
        self.commit("start", {"src/v.ts": "".join(lines)})
        lines[2] = "export const v2 = 20;\n"
        del lines[5]
        self.commit("PROJ-7 v2", {"src/v.ts": "".join(lines)})
        [c] = ticket_change.read([str(self.web)], "PROJ-7").commits
        self.assertEqual(ticket_change.hunks(c, ["src/v.ts"]), {"src/v.ts": [(3, 1), (5, 0)]})

    def test_a_files_text_at_the_commit_and_its_changes_since_against_the_file_now(self):
        self.commit("start", {"src/v.ts": "".join(f"export const v{i} = {i};\n" for i in range(6))})
        self.commit("PROJ-7 v1", {"src/v.ts": (self.web / "src/v.ts").read_text().replace("v1 = 1", "v1 = 10")})
        at = (self.web / "src/v.ts").read_text()
        [c] = ticket_change.read([str(self.web)], "PROJ-7").commits
        self.commit("PROJ-8 v4", {"src/v.ts": at.replace("v4 = 4", "v4 = 40")})  # later, committed
        (self.web / "src/v.ts").write_text((self.web / "src/v.ts").read_text() + "export const v6 = 6;\n")  # and not
        self.assertEqual(ticket_change.text_at(c, "src/v.ts"), at)
        self.assertEqual(ticket_change.since(c, ["src/v.ts", "src/a.ts"]), {"src/v.ts": [(5, 1), (7, 1)]})
        self.assertIsNone(ticket_change.text_at(c, "src/gone.ts"))  # a version git cannot give
        with mock.patch.object(ticket_change.source_files, "MAX_FILE_BYTES", len(at) - 1):
            self.assertIsNone(ticket_change.text_at(c, "src/v.ts"))  # one over the limit


class Siblings(Base):
    def repos(self, messages):
        """A workspace of sibling repos, each with its commits' messages, oldest first."""
        ws = self.t / "ws"
        for name, said in messages.items():
            repo = git_repo(ws / name, {"a.txt": "a\n"})
            for n, message in enumerate(said):
                (repo / "a.txt").write_text(f"{n}\n")
                git(repo, "commit", "-qam", message)
        return ws

    def test_the_sweep_includes_at_most_three_siblings_and_counts_the_rest(self):
        ws = self.repos({f"r{i}": [f"proj-40 part {i}"] for i in range(5)} | {"r9": ["PROJ-400"]})
        found = ticket_change.siblings([str(ws)], "PROJ-40", known=[str((ws / "r0").resolve())])
        self.assertEqual(len(found.repos), 3)
        self.assertEqual(found.more, 1)  # r1-r4 name it; r0 is a --repo already; r9 names another ticket
        self.assertNotIn(str((ws / "r0").resolve()), found.repos)
        self.assertEqual((found.roots, found.unread), ([str(ws.resolve())], []))

    def test_a_siblings_commits_join_the_change_and_its_block_lists_five(self):
        ws = self.repos({"api": [f"PROJ-5 step {i}" for i in range(7)], "billing": ["PROJ-6"]})
        web = git_repo(self.t / "web", {"a.ts": "export const a = 1;\n"})
        with fake_acli(installed=False):
            change = ticket_change.read([str(web)], "PROJ-5", roots=[str(ws)])
        api = str((ws / "api").resolve())
        self.assertEqual(change.folders, [str(web), api])
        self.assertEqual([c.subject for c in change.commits], [f"PROJ-5 step {i}" for i in range(6, -1, -1)])
        self.assertEqual(
            {(c.folder, c.top, c.prefix, tuple(c.inside)) for c in change.commits}, {(api, api, "", ("a.txt",))}
        )
        [entry] = ticket_change.sibling_block(change.siblings)["repos"]
        self.assertEqual((entry["repo"], len(entry["commits"])), (api, ticket_change.SIBLING_COMMITS))

    def test_a_sibling_git_hung_on_is_unread_and_not_asked(self):
        ws = self.repos({"api": ["PROJ-5"], "slow": ["PROJ-5 too"]})
        slow = str((ws / "slow").resolve())

        def run(argv, **kw):
            if argv[0] == "git" and argv[argv.index("-C") + 1] == slow and "log" in argv:
                raise subprocess.TimeoutExpired("git", kw.get("timeout"))
            return REAL_RUN(argv, **kw)

        try:
            with mock.patch.object(subprocess, "run", side_effect=run):
                found = ticket_change.siblings([str(ws)], "PROJ-5")
            self.assertEqual((found.repos, found.unread), ([str((ws / "api").resolve())], [slow]))
            again = ticket_change.siblings([str(ws)], "PROJ-6")  # hung on before: not asked, still named
            self.assertEqual((again.repos, again.unread), ([], [slow]))
        finally:
            core.GIT_SLOW.clear()

    def test_a_sibling_whose_git_fails_fast_is_no_unread_history(self):
        ws = self.t / "ws"
        (ws / "empty").mkdir(parents=True)
        git(ws / "empty", "init", "-q")  # no commit: git log HEAD fails at once
        self.assertEqual(ticket_change.siblings([str(ws)], "PROJ-5").unread, [])
        self.assertFalse(os.listdir(ws / "empty" / ".git" / "refs" / "heads"))
