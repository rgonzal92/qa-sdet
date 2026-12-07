"""Code audit of the tracing flow: the consumer finder, trace memory, the ticket bundle and the ticket's change. Each test
fails on the audited commit because of the bug its docstring names."""

import json
from unittest import mock

from support import Base, MemBase, cli, git, git_repo

from qa_sdet import trace_memory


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


ROUTER = (
    "import { A } from './A';\nimport { B } from './B';\n"
    "export const routes = [{ path: '/a', element: <A /> }, { path: '/b', element: <B /> }];\n"
)


class Narrowing(Base):
    """Narrowing per export (ADR 0014): a commit that changed one export of several seeds only that export."""

    def test_an_apostrophe_in_jsx_text_does_not_hand_the_next_export_to_the_one_before(self):
        """Found by the code audit: `_chunks` reads an apostrophe in JSX text (`Can't`) as a quote that hides the `}`
        after it, so the next top-level export is read as part of the one before; a commit that changed only `Beta`
        is narrowed to `Alpha`, and the page that imports `Beta` is silently missed."""
        app = self.t / "app"
        app.mkdir()
        git_repo(
            app,
            {
                "src/routes.tsx": ROUTER,
                "src/A.tsx": "import { Alpha } from './ui';\nexport const A = () => <Alpha ok />;\n",
                "src/B.tsx": "import { Beta } from './ui';\nexport const B = () => <Beta />;\n",
                "src/ui.tsx": "export function Alpha({ ok }: { ok: boolean }) {\n"
                "  return <div>{ok && <span>Can't save</span>}</div>;\n"
                "}\n\n"
                "export function Beta() {\n  return <p>beta</p>;\n}\n",
            },
        )
        f = app / "src/ui.tsx"
        commit(app, "PROJ-21 beta says more", {"src/ui.tsx": f.read_text().replace("<p>beta</p>", "<p>beta two</p>")})
        found = walk(self, "--ticket", "PROJ-21", "--repo", str(app))
        self.assertEqual(sorted(r["route"] for r in found["routes"]), ["/b"])

    def test_a_user_s_diff_mnemonic_prefix_does_not_read_a_later_change_as_none(self):
        """Found by the code audit: `ticket_change.since` reads only `+++ b/` file headers, but with the user's
        `diff.mnemonicPrefix` (a common git config) `git diff <sha>` names the file `+++ w/...`; the file reads as
        unchanged since the commit, the commit's hunks are laid on today's lines, and a later commit that moved them
        narrows the change to the wrong export: the page of the export the ticket changed is silently missed."""
        app = self.t / "app"
        app.mkdir()
        store = "export function alpha() {\n  return 1;\n}\n\nexport const beta = () => {\n  return 2;\n};\n"
        git_repo(
            app,
            {
                "src/routes.tsx": ROUTER,
                "src/A.tsx": "import { alpha } from './store';\nexport const A = () => alpha();\n",
                "src/B.tsx": "import { beta } from './store';\nexport const B = () => beta();\n",
                "src/store.ts": store,
            },
        )
        git(app, "config", "diff.mnemonicPrefix", "true")  # as a user's ~/.gitconfig sets it
        store = store.replace("return 2;", "return 3;")
        commit(app, "PROJ-40 beta returns three", {"src/store.ts": store})
        gamma = "export function gamma() {\n  return 0;\n}\n\n"  # a later commit, above both: their lines move down
        commit(app, "PROJ-41 gamma", {"src/store.ts": gamma + store})
        found = walk(self, "--ticket", "PROJ-40", "--repo", str(app))
        self.assertEqual([r["route"] for r in found["routes"]], ["/b"])

    def test_an_export_that_reads_the_changed_one_through_a_private_helper_is_seeded(self):
        """Found by the code audit: `_readers` adds the exports whose own statements name a changed export, but never
        looks through a module-private function: `validate` calls `clamp`, which reads `LIMIT`; a commit that changed
        only `LIMIT` seeds `LIMIT` alone, and the page that imports `validate` is silently missed."""
        app = self.t / "app"
        app.mkdir()
        rules = (
            "export const LIMIT = 100;\n\n"
            "function clamp(v: number) {\n  return Math.min(v, LIMIT);\n}\n\n"
            "export function validate(v: number) {\n  return clamp(v) === v;\n}\n"
        )
        git_repo(
            app,
            {
                "src/routes.tsx": ROUTER,
                "src/A.tsx": "import { LIMIT } from './rules';\nexport const A = () => <p>{LIMIT}</p>;\n",
                "src/B.tsx": "import { validate } from './rules';\nexport const B = () => <p>{validate(5)}</p>;\n",
                "src/rules.ts": rules,
            },
        )
        commit(app, "PROJ-42 the limit is 130", {"src/rules.ts": rules.replace("100", "130")})
        found = walk(self, "--ticket", "PROJ-42", "--repo", str(app))
        self.assertEqual(sorted(r["route"] for r in found["routes"]), ["/a", "/b"])


class MergeCommit(Base):
    """`--ticket`: the commits on HEAD naming the key seed the walk with the files they changed (GUIDE section 7)."""

    def test_a_merge_commit_naming_the_key_seeds_the_files_its_branch_changed(self):
        """Found by the code audit: `git log --name-only` lists no files for a merge commit, so a ticket whose key is
        only in the merge's message (`Merge pull request #12 from org/PROJ-30-fix`) seeds nothing: no route, no
        discovery gap, and a commit entry with `files: []`."""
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
        git(app, "checkout", "-q", "-b", "PROJ-30-fix")
        commit(app, "say more on b", {"src/B.tsx": "export const B = () => <p>b two</p>;\n"})
        git(app, "checkout", "-q", "main")
        git(app, "merge", "-q", "--no-ff", "-m", "Merge pull request #12 from org/PROJ-30-fix", "PROJ-30-fix")
        found = walk(self, "--ticket", "PROJ-30", "--repo", str(app))
        self.assertEqual(found["ticket"]["commits"][0]["files"], ["src/B.tsx"])
        self.assertEqual([r["route"] for r in found["routes"]], ["/b"])

    def test_a_merge_of_main_into_the_ticket_s_branch_seeds_none_of_main_s_files(self):
        """The fix's other side: `Merge branch 'main' into PROJ-31-fix` names the key too, and what it changed against
        its first parent is main's work, never the ticket's: it seeds nothing, as before the fix."""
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
        git(app, "checkout", "-q", "-b", "PROJ-31-fix")
        commit(app, "say more on b", {"src/B.tsx": "export const B = () => <p>b two</p>;\n"})
        git(app, "checkout", "-q", "main")
        commit(app, "say more on a", {"src/A.tsx": "export const A = () => <p>a two</p>;\n"})
        git(app, "checkout", "-q", "PROJ-31-fix")
        git(app, "merge", "-q", "--no-ff", "-m", "Merge branch 'main' into PROJ-31-fix", "main")
        found = walk(self, "--ticket", "PROJ-31", "--repo", str(app))
        self.assertEqual(found["ticket"]["commits"][0]["files"], [])
        self.assertEqual(found["routes"], [])


class RouterText(Base):
    """Route discovery: a child route's path joined to its parent's (`_entries`)."""

    def test_an_apostrophe_in_a_router_s_jsx_text_keeps_nested_routes_under_their_parent(self):
        """Found by the code audit: `_spans` reads the apostrophe of `doesn't` in a not-found element as a quote that
        runs to the end of the line, hides the `}` after it, finds the braces unbalanced and returns none; with no
        route objects every child path is read alone: `/zones/new` is reported as `new`."""
        app = self.t / "web"
        app.mkdir()
        git_repo(
            app,
            {
                "src/router.tsx": "import { Zones } from './Zones';\nimport { NewZone } from './NewZone';\n"
                "export const router = createBrowserRouter([\n"
                "  { path: '/zones', element: <Zones />, children: [\n"
                "    { path: 'new', element: <NewZone /> },\n"
                "  ] },\n"
                "  { path: '*', element: <p>This page doesn't exist</p> },\n"
                "]);\n",
                "src/Zones.tsx": "export const Zones = () => <ul />;\n",
                "src/NewZone.tsx": "import { label } from './label';\nexport const NewZone = () => <p>{label}</p>;\n",
                "src/label.ts": "export const label = 'x';\n",
            },
        )
        found = walk(self, "src/label.ts", "--repo", str(app))
        self.assertEqual([r["route"] for r in found["routes"]], ["/zones/new"])


class SameFolderName(MemBase):
    """Trace knowledge: a location's freshness is the freshness of the files it was confirmed from (freshness_of)."""

    def test_a_file_of_another_repo_with_the_same_folder_name_leaves_a_location_fresh(self):
        """Found by the code audit: check_freshness and suggested_locations label a file `<repo folder name>/<src>`, so
        two repos named `web` (/a/web, /b/web) give their `src/Badge.jsx` one label; a change in /b/web marks the
        location confirmed from /a/web's unchanged file `stale`, and the whole trace `stale` (the card hides it)."""
        repos = []
        for parent in ("a", "b"):
            (self.t / parent).mkdir()
            repos.append(git_repo(self.t / parent / "web", {"src/Badge.jsx": f"export const Badge = '{parent}';\n"}))
        a, b = repos
        payload = {
            "title": "Badge",
            "summary": "The badge on the zone list.",
            "routes": ["/zones"],
            "files": [{"repo": str(a), "src": "src/Badge.jsx"}, {"repo": str(b), "src": "src/Badge.jsx"}],
            "consumers": [{"area": "Badge", "route": "/zones", "files": [{"repo": str(a), "src": "src/Badge.jsx"}]}],
        }
        self.assertTrue(trace_memory.save_trace(self.con, payload)["stored"])
        (b / "src/Badge.jsx").write_text("export const Badge = 'b2';\n")
        locs, _ = trace_memory.suggested_locations(self.con, ["/zones"], [])
        self.assertEqual(locs[0]["freshness"], "fresh")
        row = self.con.execute("SELECT files, repos, ts FROM trace_knowledge").fetchone()
        self.assertEqual(trace_memory.check_freshness(row)["freshness"], "changed")


class DeletedDocument(Base):
    """Robustness of the walk on a working tree as git lists it."""

    def test_a_graphql_document_deleted_and_not_committed_does_not_crash_the_route_walk(self):
        """Found by the code audit: `Index._read` keeps every `.graphql` file `git ls-files --cached` lists, a tracked
        one deleted in the working tree too, and `_operations` calls `os.path.getsize` on it unguarded: `consumers
        --route` (qa-explore's trace) dies with a FileNotFoundError traceback."""
        app = self.t / "web"
        app.mkdir()
        git_repo(
            app,
            {
                "src/routes.tsx": ROUTER,
                "src/A.tsx": "export const A = () => <p>a</p>;\n",
                "src/B.tsx": "export const B = () => <p>b</p>;\n",
                "src/zones.graphql": "query Zones { zones { id } }\n",
            },
        )
        (app / "src/zones.graphql").unlink()
        try:
            found = walk(self, "--route", "/a", "--repo", str(app))
        except OSError as e:
            self.fail(f"consumers --route crashed: {e!r}")
        self.assertEqual(found["entry_files"], ["src/A.tsx"])


CRUD = {
    "package.json": '{"dependencies": {"react-router-dom": "6"}}',
    "src/routes.tsx": "import { ZoneList } from './ZoneList';\nimport { NewZone } from './NewZone';\n"
    "import { ZoneDetail } from './ZoneDetail';\n"
    "export const routes = [\n"
    "  { path: '/zones', element: <ZoneList /> },\n"
    "  { path: '/zones/new', element: <NewZone /> },\n"
    "  { path: '/zones/:id', element: <ZoneDetail /> },\n"
    "];\n",
    "src/ZoneList.tsx": "export const ZoneList = () => <ul />;\n",
    "src/NewZone.tsx": "import { ZoneForm } from './ZoneForm';\nexport const NewZone = () => <ZoneForm />;\n",
    "src/ZoneDetail.tsx": "import { ZoneForm } from './ZoneForm';\nexport const ZoneDetail = () => <ZoneForm />;\n",
    "src/ZoneForm.tsx": "export const ZoneForm = () => <form />;\n",
}


class RouteEntry(Base):
    """`consumers --route`: the page's own route files are where the walk starts (docs/GUIDE.md section 7)."""

    def test_a_record_page_is_not_entered_through_its_static_sibling_and_the_sibling_sharing_a_form_is_listed(self):
        """Found by the code audit: `_same_route` lets a `:param` segment match any segment both ways, so the walk of
        `/zones/42` (masked `/zones/:id`) also starts from `/zones/new`'s file; the sibling page that shares ZoneForm is
        then an entry, dropped from `routes`, and no gap says so."""
        app = self.t / "web"
        app.mkdir()
        git_repo(app, CRUD)
        found = walk(self, "--route", "/zones/42", "--repo", str(app))
        self.assertEqual(found["entry_files"], ["src/ZoneDetail.tsx"])
        self.assertIn("/zones/new", [r["route"] for r in found["routes"]])
