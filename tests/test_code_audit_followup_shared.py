"""Follow-up pass of the code audit, reviewer B (shared code, memory, tracing): one failing test per bug the fixes of
966061e..HEAD introduced or left behind."""

import json
import os
from unittest import mock

from support import Base, MemBase, cli, core, git, git_repo, ingest, run

from qa_sdet import cards, scrub

ROUTER = (
    "import { A } from './A';\nimport { B } from './B';\n"
    "export const routes = [{ path: '/a', element: <A /> }, { path: '/b', element: <B /> }];\n"
)


def walk(case, *args):
    """`qa-mem consumers`' JSON, after checking it exited 0 with nothing on stderr; acli is never found."""
    with mock.patch("shutil.which", return_value=None):
        code, out, err = cli("consumers", *args)
    case.assertEqual((code, err), (0, ""))
    return json.loads(out)


def commit(repo, message, files):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


class MergeRequest(Base):
    """`--ticket`: a merge commit naming the key seeds what its branch brought in (46ee732)."""

    def test_a_gitlab_merge_request_naming_the_key_in_its_body_seeds_its_branch_s_files(self):
        """Found by the follow-up pass (46ee732): `_back_merge` reads every merge whose subject has ` into ` and names
        the key only after it, or not at all, as a merge into the ticket's own branch; GitLab's merge commit
        (`Merge branch 'fix-badge' into 'main'`, the MR title `PROJ-32 ...` in its body) is the ticket's work merged
        into main, yet it seeds nothing: no route, no gap."""
        app = self.t / "web"
        app.mkdir()
        git_repo(
            app,
            {
                "src/routes.tsx": ROUTER,
                "src/A.tsx": "export const A = () => <p>a</p>;\n",
                "src/B.tsx": "export const B = () => <p>b</p>;\n",
            },
        )
        git(app, "branch", "-M", "main")
        git(app, "checkout", "-q", "-b", "fix-badge")
        commit(app, "say more on b", {"src/B.tsx": "export const B = () => <p>b two</p>;\n"})
        git(app, "checkout", "-q", "main")
        message = "Merge branch 'fix-badge' into 'main'\n\nPROJ-32 Say more on B\n\nSee merge request group/web!12"
        git(app, "merge", "-q", "--no-ff", "-m", message, "fix-badge")
        found = walk(self, "--ticket", "PROJ-32", "--repo", str(app))
        self.assertEqual(found["ticket"]["commits"][0]["files"], ["src/B.tsx"])
        self.assertEqual([r["route"] for r in found["routes"]], ["/b"])


class DigestOfAnUnknownCommand(Base):
    """`plugin-log export`: the digest is what a user carries off a work laptop (bb0a472 logs an unknown command)."""

    def test_an_unknown_command_s_text_is_anonymized_in_the_digest(self):
        """Found by the follow-up pass (bb0a472): qa-mem now logs an unknown command's own text as the cli_error's
        `cmd`, which the digest prints raw (`qa-mem {cmd}`, written for a command name from usage.COMMANDS): a URL or a
        route an agent passed as the first word reaches the shared digest with the work host in it."""
        core.ensure_qa_out(self.proj)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        code, _, _ = cli("https://payroll.acme.com/x", "y")
        self.assertEqual(code, 2)
        logged = (self.home / "plugin-log.jsonl").read_text()
        self.assertIn("cli_error", logged)  # the fix's event is there
        code, out, err = cli("plugin-log", "export", "--project", str(self.proj), "--all", "--preview")
        self.assertEqual(code, 0, err)
        self.assertNotIn("acme", out.lower(), out)


class PossessiveInJsxText(Base):
    """Narrowing per export (ADR 0014): `_chunks` and `_spans` read an apostrophe of JSX text as none (46ee732)."""

    def test_a_plural_possessive_in_jsx_text_does_not_hand_the_next_export_to_the_one_before(self):
        """Found by the follow-up pass (46ee732): `_quoted` takes a `'` for an apostrophe only inside a word or with no
        partner on its line; a plural possessive (`Students'`) with a quoted word later on the line opens a string that
        hides the `}` between, so `Beta` is read as part of `Alpha`, a commit that changed only `Beta` is narrowed to
        `Alpha`, and the page importing `Beta` is missed: the fix's own case one apostrophe over."""
        app = self.t / "app"
        app.mkdir()
        git_repo(
            app,
            {
                "src/routes.tsx": ROUTER,
                "src/A.tsx": "import { Alpha } from './ui';\nexport const A = () => <Alpha mine />;\n",
                "src/B.tsx": "import { Beta } from './ui';\nexport const B = () => <Beta />;\n",
                "src/ui.tsx": "export function Alpha({ mine }: { mine: boolean }) {\n"
                "  return <div>{mine && <b>Students' work</b>} or the 'draft' one</div>;\n"
                "}\n\n"
                "export function Beta() {\n  return <p>beta</p>;\n}\n",
            },
        )
        f = app / "src/ui.tsx"
        commit(app, "PROJ-33 beta says more", {"src/ui.tsx": f.read_text().replace("<p>beta</p>", "<p>beta two</p>")})
        found = walk(self, "--ticket", "PROJ-33", "--repo", str(app))
        self.assertEqual(sorted(r["route"] for r in found["routes"]), ["/b"])


class SetBuildAfterSpotCheck(MemBase):
    """`qa-mem stale <build>` (memory.set_build) and the spot-check's facts (48270be, 85c215d)."""

    def test_qa_mem_stale_of_the_build_a_spot_check_saw_leaves_its_fact_fresh(self):
        """Found by the follow-up pass (48270be, 85c215d): the fixes keep a fact a spot-check saw on the deployed build
        fresh (ingest stales only what was not seen on the new build; the card and search star only those), but
        set_build, which its docstring says does what _store does, still stales every unpinned fact of a page whose
        row is on another build and clears only the ones of a page row on this build: after a spot-check on 1.1,
        `qa-mem stale 1.1` (GUIDE: `session-check --build` prints it, `qa-mem stale <build>` saves it) stars the fact
        the spot-check had just seen on 1.1."""
        ingest.ingest(self.con, run("1.0", facts=[{"kind": "rule", "text": "Old rule A"}]))
        spot = run("1.1", facts=[{"kind": "rule", "text": "Zone name is required"}])
        spot["mode"] = "spot-check"
        ingest.ingest(self.con, spot)
        self.assertEqual(cli("stale", "1.1")[0], 0)
        card = cards.card(self.con, "/form")
        line = next(x for x in card.splitlines() if "Zone name is required" in x)
        self.assertFalse(line.endswith(" *"), card)


class UserGitConfig(Base):
    """`--ticket` in a folder inside a larger repository, under the user's own git config (46ee732: `_PLAIN_DIFF`)."""

    def test_diff_relative_does_not_read_the_ticket_s_change_as_outside_the_folder(self):
        """Found by the follow-up pass (46ee732): `_PLAIN_DIFF` pins the diff's prefixes "whatever the user's git
        config says", but not `diff.relative`: with it set, `git log --name-only` (`_log`) and `git show`/`git diff`
        name a monorepo folder's files from the folder, not the top level; the commit's own `web/src/store.ts` is read
        as outside the --repo folder: no route, and a `change-not-read` gap that names a wrong path
        (`mono/src/store.ts`)."""
        mono = self.t / "mono"
        mono.mkdir()
        store = "export function alpha() {\n  return 1;\n}\n\nexport const beta = () => {\n  return 2;\n};\n"
        git_repo(
            mono,
            {
                "web/src/routes.tsx": ROUTER,
                "web/src/A.tsx": "import { alpha } from './store';\nexport const A = () => alpha();\n",
                "web/src/B.tsx": "import { beta } from './store';\nexport const B = () => beta();\n",
                "web/src/store.ts": store,
            },
        )
        git(mono, "config", "diff.relative", "true")  # as a user's ~/.gitconfig may set it
        store = store.replace("return 2;", "return 3;")
        commit(mono, "PROJ-40 beta returns three", {"web/src/store.ts": store})
        gamma = "export function gamma() {\n  return 0;\n}\n\n"  # a later commit, above both: their lines move down
        commit(mono, "PROJ-41 gamma", {"web/src/store.ts": gamma + store})
        found = walk(self, "--ticket", "PROJ-40", "--repo", str(mono / "web"))
        self.assertEqual(found["ticket"]["commits"][0]["files"], ["src/store.ts"])
        self.assertEqual([r["route"] for r in found["routes"]], ["/b"])


class SessionInATemplate(Base):
    """The scrub of a repro spec (`CODE_SUFFIXES`: "repro specs must stay runnable") and the `;jsessionid=` rule
    (bb0a472)."""

    def test_a_jsessionid_placeholder_in_a_spec_is_left_as_the_query_rule_leaves_one(self):
        """Found by the follow-up pass (bb0a472): the new `;jsessionid=` redaction has none of the placeholder
        exceptions the query rule beside it has (`<…>`, `${…}`, `{…}`, `:id`), so a repro spec's
        `/orders;jsessionid=${sid}` is rewritten to the literal `[REDACTED]`: the spec then runs with a made-up
        session instead of its own variable, while `?token=${sid}` is left as written."""
        spec = self.t / "repro.spec.ts"
        spec.write_text("await page.goto(`/orders;jsessionid=${sid}`);\nawait page.goto(`/orders?token=${sid}`);\n")
        scrub.scrub_file(spec)
        self.assertIn(";jsessionid=${sid}", spec.read_text())
