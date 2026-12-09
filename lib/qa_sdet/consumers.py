"""The consumer finder (ADR 0014), `consumers`: from the files and identifiers a change touches, up through their
frontend importers (JS, TS, Vue, Svelte: static imports, literal dynamic imports, re-exports, tsconfig/jsconfig path
aliases, index barrels) to the route files, each reached route with its chain, and every spot the walk could not follow
(a discovery gap). A barrel passes on only the names it re-exports; the climb stops at a file that defines a component
the router names, and at the app shell (an entry file whose imports lead to the router). Backend source crosses to the
frontend files that call it (`cross`, the one crossing): a handler, a seed or one the climb reaches (a service's
importer), by its endpoints; a resolver by its GraphQL operations; a changed .graphql document by its operations'
callers. The climb goes on from them; what a handler calls downward is not followed. `--route` walks the other way
first (`find_route`): from a page down to the modules it imports, then up to the other pages that share one or run
the same GraphQL operation or REST call, never through a hub (a module more than half the app's routes reach, and more
than 8). Read-only: it reads the --repo folders (with `--route`, config's sourcePaths and the code map's folders too)
and the code map's route and endpoint rows, and with `--ticket` the ticket's change as `ticket_change` reads it from git
and Jira (changed files outside the folders are named but never read), nothing else; `--save` writes the result to
`<run-folder>/.data/consumers.json`."""

from __future__ import annotations

import bisect
import fnmatch
import json
import os
import re
import sqlite3
from collections import deque
from pathlib import Path

from . import backend_trace, codemap, core, source_files, ticket_change

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Collection, Iterable, Sequence

    from .contracts import JsonObj

    Owners = Callable[[str, int], set[str] | None]  # (file, a call's position) -> the exports making it (_call_owners)

CODE_EXTS = source_files.WALKED_SUFFIXES  # what a module name resolves to: './Badge' is Badge.tsx or Badge/index.ts
ALL = "*"  # a taint key, an edge's names: every export of the file
LAZY = "@lazy"  # a router binding to a lazily imported file: the file is the component
SHOWN = 3  # files a gap's text names before "and N more"
CHAINS = 8  # the chains a route keeps, one per file that leads into it

# tokens the import regexes must not look inside: comments (dropped, newlines kept), strings (kept as they are) and
# regex literals (a quote, backtick or brace inside one is no string or block: `/["'`{]/`), read as a regex only after
# a character or `return` that can't end an operand, so `a / b / c` stays a division
_TOKENS = re.compile(
    r"//[^\n]*|/\*.*?\*/|'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`"
    r"|(?P<pre>(?:[=(,:;!&|?{}\[]|\breturn)\s*)(?P<re>/(?![/*])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[A-Za-z]*)",
    re.S,
)
_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script\b[^>]*>", re.S | re.I)  # as a browser ends it: `</script x>` too
_NOT_AFTER = r"(?<![\w$.])"  # a keyword, not a property (`x.import`) or part of a name
_IMPORT = re.compile(_NOT_AFTER + r"import\s+([\w$\s{},*]+?)\s*\bfrom\s*(['\"])([^'\"\n]+)\2")
_SIDE_EFFECT = re.compile(_NOT_AFTER + r"import\s*(['\"])([^'\"\n]+)\1")
_EXPORT_FROM = re.compile(
    _NOT_AFTER + r"export\s+(?:type\s+)?(?:\*\s*(?:as\s+([\w$]+)\s*)?|\{([^}]*)\})\s*from\s*(['\"])([^'\"\n]+)\3"
)
_CALL = re.compile(_NOT_AFTER + r"(?:import|require)\s*\(\s*")  # a dynamic import, or require()
_LITERAL = re.compile(r"(['\"])([^'\"\n]+)\1\s*[,)]|`([^`$]*)`\s*[,)]")
_EXPORT_DECL = re.compile(
    _NOT_AFTER + r"export\s+(default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(?:function\b\s*\*?|class\b|const\b|let\b|var\b|enum\b|interface\b|type\b)\s*([\w$]+)"
)
_EXPORT_DEFAULT = re.compile(_NOT_AFTER + r"export\s+default\b(?:\s+([A-Za-z_$][\w$]*)\s*;?\s*$)?", re.M)
_EXPORT_LIST = re.compile(_NOT_AFTER + r"export\s+(?:type\s+)?\{([^}]*)\}(?!\s*from\b)")
_COMMONJS = re.compile(r"\bmodule\.exports\b|" + _NOT_AFTER + r"exports\.[\w$]+\s*=")
# a function that returns a dynamic import: `() => import(`, `async () => import(`, `() => { return import(`,
# `function () { return import(` (what lazy() and the like wrap; a `.then(...)` after it keeps the file the page)
_RETURNS_IMPORT = (
    r"(?:(?:async\s*)?\(\s*\)\s*=>\s*(?:\{\s*return\s+)?|(?:async\s+)?function\s*\(\s*\)\s*\{\s*return\s+)"
    r"import\s*\(\s*"
)
# the module a lazy import names: a quoted literal, or a backtick one with no `${` in it (brain #102)
_LAZY_SPEC = r"(?:(['\"])([^'\"\n]+)\{q}|`([^`$\n]+)`)"
_LAZY_CONST = re.compile(
    _NOT_AFTER + r"(?:const|let|var)\s+([\w$]+)\s*=\s*(?:[\w$.]+\s*\(\s*)*" + _RETURNS_IMPORT + _LAZY_SPEC.format(q=2)
)
# a router: a file named for routes, or one that builds a router; its entries, an object's or a <Route>'s
_ROUTER_NAME = re.compile(r"(?i)rout")
_ROUTER_MARK = re.compile(
    r"<(?:[A-Z]\w*)?Route\b|\bcreate(?:Browser|Hash|Memory|Web|WebHash)?Router\s*\(|\bnew\s+VueRouter\b|"
    r"\bRouterModule\.for(?:Root|Child)\b|\buseRoutes\s*\(|\bRouteObject\b"
)
_OBJ_PATH = re.compile(r"\bpath\s*:\s*(['\"`])([^'\"`\n]*)\1")
_OBJ_LAZY = re.compile(
    r"\b(?:component|Component|loadComponent|lazy|element)\s*:\s*(?:[\w$.]+\s*\(\s*)?"
    + _RETURNS_IMPORT
    + _LAZY_SPEC.format(q=1)
)
_OBJ_LOAD_CHILDREN = re.compile(r"\bloadChildren\s*:\s*(?:[\w$.]+\s*\(\s*)?" + _RETURNS_IMPORT + _LAZY_SPEC.format(q=1))
_OBJ_INDEX = re.compile(r"\bindex\s*:\s*true\b")  # an index route: its parent's path
_OBJ_CHILDREN = re.compile(r"\bchildren\s*:\s*\[")
_JSX_ELEMENT = re.compile(r"\belement\s*=\s*\{")
_JSX_INDEX = re.compile(r"(?<![\w$-])index(?:\s*=\s*\{\s*true\s*\})?(?=[\s/>])")
_OBJ_ELEMENT = re.compile(r"\belement\s*:")
_TAG = re.compile(r"<\s*([A-Za-z_$][\w$.]*)")
_FALLBACK = re.compile(r"\bfallback\s*=\s*\{[^{}]*\}")  # Suspense's placeholder: never the page
_WRAPPERS = {"Suspense", "React.Suspense", "Fragment", "React.Fragment", "ErrorBoundary"}  # around the page
_NO_PAGE = {"Navigate", "Outlet"}  # a redirect, a layout's slot for its children: no page of its own
_OBJ_STRING = re.compile(r"\b(?:component|Component)\s*:\s*(['\"])([^'\"\n]+)\1")
_OBJ_NAME = re.compile(r"\b(?:component|Component)\s*:\s*(?:[\w$.]+\s*\(\s*)*([A-Za-z_$][\w$.]*)")
_JSX_ROUTE_TAG = re.compile(r"<(/)?(?:[A-Z]\w*)?Route\b")
# a page chooser with no router library: it picks the page itself when the URL changes
_CUSTOM_NAV = re.compile(
    r"""\baddEventListener\s*\(\s*['"](?:hashchange|popstate)['"]|\bon(?:hashchange|popstate)\s*="""
)
_JSX_PATH = re.compile(r"\bpath\s*=\s*\{?\s*(['\"`])([^'\"`\n]*)\1")
_JSX_COMPONENT = re.compile(r"\b(?:component|Component)\s*=\s*\{")
_HOC_IDENT = re.compile(r"\b([A-Z][A-Za-z0-9_$]*(?:\.[A-Z][A-Za-z0-9_$]*)?)\b")
# the endpoint crossing: an express-style route a handler defines (source_files.EXPRESS_RECEIVERS, as the scanner reads
# them); a frontend string, the call it is the first argument of (`fetch(`, `api.post(`) and that call's options
# (`{ method: 'PUT' }`). Unlike the scanner it needs a route's method and whole path (no `.route(`), and it takes no
# receiver after a dot: a route makes its file a server's, and a client's `this.server.get('/api/x')` is a call
_ROUTE_DEF = re.compile(
    _NOT_AFTER + rf"(?:{source_files.EXPRESS_RECEIVERS})\.(get|post|put|patch|delete)\s*\(\s*(['\"`])(/[^'\"`\n]*)\2"
)
_USE_MOUNT = re.compile(
    _NOT_AFTER
    + rf"(?:{source_files.EXPRESS_RECEIVERS})\.use\s*\(\s*(['\"`])(/[^'\"`\n]*)\1\s*,((?:[^;\n()]|\([^()\n]*\))+)\)"
)
_REQUIRE_SPEC = re.compile(r"\brequire\s*\(\s*(['\"])([^'\"\n]+)\1\s*\)")
_STRING = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`")
_CALLEE = re.compile(r"[\w$.]+\s*(?:<[^()\n]*?>)?\s*\(\s*(?:[\w$.]+\s*\+\s*)?$")
_OPTIONS = re.compile(r"\s*(?:,\s*\{(?:[^{}]|\{[^{}]*\})*\}\s*)?\)")
_PLUS = re.compile(r"\s*\+\s*")  # a string concatenated on


# the GraphQL crossing (one operation a request on one /graphql endpoint: no batching, no persisted-query hashes): an
# operation in a gql`...` literal or a .graphql file, a codegen export naming one, and a backend resolver's signals
_GQL_TAG = re.compile(r"\b(?:gql|graphql)\s*(?:\(\s*)?`([^`]*)`")
_GQL_OP = re.compile(r"\b(query|mutation|subscription)\s+([A-Za-z_]\w*)")
_GQL_FRAG = re.compile(r"\bfragment\s+([A-Za-z_]\w*)\s+on\s+(Query|Mutation|Subscription)\b")
_CODEGEN = re.compile(
    _NOT_AFTER + r"export\s+(?:const|function)\s+"
    r"(?:use([A-Z]\w*?)(?:Lazy|Suspense)?(?:Query|Mutation|Subscription)|([A-Z]\w*?)Document)\b"
)
# the scanner's GraphQL signals, and a Netflix DGS data fetcher: the consumer finder's alone (it crosses from one by
# the operations it serves; the scanner takes no DGS annotation as a server signal)
_GQL_SERVER = re.compile(source_files.GRAPHQL_SERVER + r"|@Dgs(?:Query|Mutation|Data)\b")
_GQL_NAME = re.compile(r"\[GraphQLName\(\s*\"(\w+)\"|@(?:Query|Mutation|Schema)Mapping\(\s*(?:name\s*=\s*)?\"(\w+)\"")
_PUBLIC_METHOD = re.compile(
    r"\bpublic\s+(?:(?:static|async|virtual|override)\s+)*[\w<>\[\],.?]+(?:\s*<[^()\n]*>)?\s+(\w+)\s*\("
)
# a section dispatcher: a tree title picks a component (`case 'I/O': return <Io />`, `{ 'Entry/Exit': EntryExit }`)
_DISPATCH = re.compile(
    r"""(?:\bcase\s*|[{,]\s*)(['"])((?:(?!\1)[^\n])+)\1\s*:\s*(?:return\s*)?(?:\(\s*)?(?:<\s*)?([A-Za-z_$][\w$]*)"""
)


@core.record
class Edge:
    """One import, re-export or literal dynamic import a file makes."""

    importer: str  # the file that imports (absolute)
    line: int  # where, 1-based
    spec: str  # the module as written ('./TimingBadge', '@/state/terms')
    names: tuple[str, ...] | None  # the names it imports ('default' for a default import); None: every export
    pairs: tuple[tuple[str, str], ...]  # a re-export's (source name, exported name); ('*', '*'): export *; () an import
    target: str | None = None  # the file it resolves to, once resolved
    status: str = ""  # file | package | alias | missing | asset


@core.record
class Mod:
    """One source file of the walk, parsed."""

    path: str  # absolute
    text: str  # without comments
    edges: list[Edge]  # its imports and re-exports
    dynamic: list[tuple[int, str]]  # (line, the argument as written) of each dynamic import or require of no literal
    exports: set[str]  # the names it exports from its own code ('default' too)
    commonjs: bool  # it exports through module.exports: its names are unknown
    defines: set[str]  # the component names it defines (a router may name them)
    bindings: dict[str, tuple[str, str]]  # local name -> (module, imported name, or '*', or LAZY)


@core.record
class Spot:
    """A place the walk could not follow, before it is shown."""

    # dynamic-import | alias | no-route | seed | outside-repos | change-not-local | change-not-read | history-not-read |
    # route-component | no-router | custom-router | endpoint | dirty-tree
    kind: str
    file: str  # the file it is in (absolute), or the seed, route or ticket key as given
    line: int | None  # where in the file
    text: str  # one line, for the report's discovery gaps
    extra: dict  # chain, may_load, spec, endpoint, route, files


@core.record
class Endpoint:
    """One endpoint a backend handler (a seed, or reached from one) serves, with the frontend files that call it."""

    file: str  # the handler (absolute)
    line: int | None  # where it is defined, when known
    shown: str  # as the code map or the source writes it ('PUT /api/agency-settings')
    ref: tuple[str, str]  # (METHOD or '', path): codemap.api_ref's shape
    callers: list[str]  # the frontend files that call it (absolute)


def _strip(src: str, path: str) -> str:
    """Source without comments, line numbers kept; a .vue or .svelte file's <script> blocks only."""
    if path.endswith((".vue", ".svelte")):
        parts, last = [], 0
        for m in _SCRIPT.finditer(src):
            parts += ["\n" * src.count("\n", last, m.start(1)), m.group(1)]
            last = m.end(1)
        src = "".join(parts) + "\n" * src.count("\n", last)
    return _TOKENS.sub(_token, src)


def _token(m: re.Match) -> str:
    """What _strip keeps of a token: a string as it is, a regex literal as a 0 after what preceded it, a comment's
    newlines."""
    if m.group("re"):
        return m.group("pre") + "0"
    return m.group() if m.group()[0] in "'\"`" else "\n" * m.group().count("\n")


def _items(braces: str) -> list[tuple[str, str]]:
    """[(name, alias)] of `{ a, b as c, type D }`."""
    out = []
    for item in braces.split(","):
        words = item.split()
        if words[:1] == ["type"] and len(words) > 1:
            words = words[1:]
        if len(words) == 3 and words[1] == "as":
            out.append((words[0], words[2]))
        elif len(words) == 1:
            out.append((words[0], words[0]))
    return out


def _clause(clause: str) -> tuple[tuple[str, ...] | None, dict[str, str]]:
    """(names imported, None for a namespace import; {local name: imported name}) of an import clause."""
    clause = re.sub(r"^\s*type\s+(?=[\w${*])", "", clause)
    names: list[str] = []
    binds: dict[str, str] = {}
    star = re.search(r"\*\s*as\s+([\w$]+)", clause)
    if star:
        binds[star.group(1)] = ALL
    braces = re.search(r"\{([^}]*)\}", clause)
    for name, local in _items(braces.group(1)) if braces else []:
        names.append(name)
        binds[local] = name
    default = re.match(r"\s*([\w$]+)\s*(?:,|$)", clause)
    if default:
        names.append("default")
        binds[default.group(1)] = "default"
    return (None if star else tuple(names)), binds


def _call_arg(text: str, at: int) -> tuple[str | None, str]:
    """(the literal module, or None; the argument as written) of the dynamic import or require() whose argument
    starts at `at`."""
    m = _LITERAL.match(text, at)
    if m:
        return (m.group(2) if m.group(2) is not None else m.group(3)), m.group(0)[:-1].strip()
    if text.startswith("`", at):
        end = text.find("`", at + 1)
        return None, text[at : end + 1 if end > 0 else at + 200]
    return None, text[at : at + 200].split(")")[0].split("\n")[0].strip()


def parse(path: str, raw: str) -> Mod:
    """A source file's imports, re-exports, dynamic imports, exports and the component names it defines."""
    text = _strip(raw, path)
    lines = [m.start() for m in re.finditer("\n", text)]
    at = lambda pos: bisect.bisect_left(lines, pos) + 1
    edges, dynamic, binds = [], [], {}
    for m in _IMPORT.finditer(text):
        names, b = _clause(m.group(1))
        edges.append(Edge(path, at(m.start()), m.group(3), names, ()))
        binds |= {k: (m.group(3), v) for k, v in b.items()}
    for m in _SIDE_EFFECT.finditer(text):
        edges.append(Edge(path, at(m.start()), m.group(2), (), ()))
    for m in _EXPORT_FROM.finditer(text):
        pairs = tuple(_items(m.group(2))) if m.group(2) is not None else ((ALL, m.group(1) or ALL),)
        edges.append(Edge(path, at(m.start()), m.group(4), tuple(a for a, _ in pairs), pairs))
    for m in _CALL.finditer(text):
        spec, shown = _call_arg(text, m.end())
        if spec is not None:
            edges.append(Edge(path, at(m.start()), spec, None, ()))
        else:
            dynamic.append((at(m.start()), shown))
    for m in _LAZY_CONST.finditer(text):
        binds[m.group(1)] = (m.group(3) or m.group(4), LAZY)
    exports, defines = set(), set()
    for m in _EXPORT_DECL.finditer(text):
        exports.add("default" if m.group(1) else m.group(2))
        defines.add(m.group(2))
    for m in _EXPORT_DEFAULT.finditer(text):
        exports.add("default")
        defines |= {m.group(1)} if m.group(1) else set()
    for m in _EXPORT_LIST.finditer(text):
        exports |= {alias for _, alias in _items(m.group(1))}
        defines |= {name for name, _ in _items(m.group(1))}
    if path.endswith((".vue", ".svelte")):
        exports.add("default")
        defines.add(Path(path).stem)
    return Mod(path, text, edges, dynamic, exports, bool(_COMMONJS.search(text)), defines, binds)


def _json(path: str) -> dict:
    """A tsconfig, jsconfig or package.json, comments and trailing commas allowed; {} when unreadable."""
    try:
        text = _TOKENS.sub(
            lambda m: m.group() if m.group()[0] == '"' else m.group("pre") or "",
            Path(path).read_text(encoding="utf-8", errors="replace"),
        )
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class Index:
    """The --repo folders' source files, parsed, with what resolves a module: path aliases and package names."""

    def __init__(self, repos: Sequence[str]):
        self.repos = list(repos)
        self.mods: dict[str, Mod] = {}
        self.configs: dict[str, str] = {}  # folder -> its tsconfig.json or jsconfig.json
        self.packages: dict[str, str] = {}  # folder -> its package.json
        self.graphql: list[str] = []  # the .graphql and .gql files, read by the crossing alone (its document adapter)
        self._config_cache: dict[str, tuple | None] = {}
        self._names: dict[str, set[str] | None] = {}  # file -> what it exports (exported), once known
        self._open: set[str] = set()  # the files whose exports are being worked out: a cycle's files
        self._deps_at: dict[tuple[str, str], set[str]] = {}  # (folder, its repo) -> the packages declared from there up
        self._pkg_json: dict[str, JsonObj] = {}  # package.json path -> parsed JSON, read once per walk
        self._origins_at: dict[tuple[str, str], list[tuple[str, str, tuple[str, ...]]]] = {}  # (file, name) -> origins
        self._workspace_pkgs: dict[str, tuple[str, JsonObj]] = {}  # local package name -> (folder, package.json)
        # _string_calls_at's answer, once read: `--down` asks for it twice
        self.string_calls: list[tuple[str, tuple[str, str], bool, int]] | None = None
        for repo in self.repos:
            self._read(repo)
        self._index_workspace_packages()
        for mod in self.mods.values():
            for e in mod.edges:
                e.target, e.status = self.resolve(e.spec, e.importer)

    def _read_pkg(self, pkg_path: str) -> JsonObj:
        if pkg_path not in self._pkg_json:
            self._pkg_json[pkg_path] = _json(pkg_path)
        return self._pkg_json[pkg_path]

    def _index_workspace_packages(self) -> None:
        """Register local monorepo packages (`package.json` with a `name`) so imports by package name (`@acme/ui`)
        resolve to their local source entry instead of being ignored as external npm dependencies (#127)."""
        for folder, pkg_path in sorted(self.packages.items()):
            data = self._read_pkg(pkg_path)
            name = data.get("name")
            if not isinstance(name, str) or not name.strip() or name.strip() in self._workspace_pkgs:
                continue
            has_entry = any(k in data for k in ("main", "module", "exports", "source", "types"))
            prefix = folder.rstrip(os.sep) + os.sep
            has_src = any(p.startswith(prefix) for p in self.mods)
            if has_entry or has_src:
                self._workspace_pkgs[name.strip()] = (folder, data)

    @staticmethod
    def _export_targets(val: object) -> list[str]:
        """Candidate relative file paths from a `package.json` `exports` entry (string or conditional object)."""
        if isinstance(val, str):
            return [val]
        if isinstance(val, dict):
            out: list[str] = []
            for key in ("source", "import", "default", "module", "require", "types"):
                if key in val:
                    out.extend(Index._export_targets(val[key]))
            for k, v in val.items():
                if k not in ("source", "import", "default", "module", "require", "types"):
                    out.extend(Index._export_targets(v))
            return out
        return []

    def _resolve_workspace_pkg(self, package: str, subpath: str) -> tuple[str | None, str]:
        """Resolve a local workspace package import (`@acme/ui` or `@acme/ui/Button`) to a source file, or an `alias`
        gap when its entry cannot be found in source."""
        pkg_dir, data = self._workspace_pkgs[package]
        cands: list[str] = []
        exports = data.get("exports")
        if subpath:
            if isinstance(exports, dict):
                if (exact := exports.get(f"./{subpath}")) is not None:
                    cands.extend(self._export_targets(exact))
                for pat, val in exports.items():
                    if isinstance(pat, str) and "*" in pat and pat.startswith("./"):
                        head, _, tail = pat[2:].partition("*")
                        if (
                            subpath.startswith(head)
                            and subpath.endswith(tail)
                            and len(subpath) >= len(head) + len(tail)
                        ):
                            mid = subpath[len(head) : len(subpath) - len(tail) if tail else len(subpath)]
                            cands.extend(t.replace("*", mid, 1) for t in self._export_targets(val))
            cands += [subpath, os.path.join("src", subpath)]
        else:
            if isinstance(data.get("source"), str):
                cands.append(data["source"])
            if isinstance(exports, str):
                cands.append(exports)
            elif isinstance(exports, dict):
                if "." in exports:
                    cands.extend(self._export_targets(exports["."]))
                elif not any(isinstance(k, str) and k.startswith(".") for k in exports):
                    cands.extend(self._export_targets(exports))
            for key in ("module", "main"):
                if isinstance(data.get(key), str):
                    entry = data[key]
                    cands.append(entry)
                    # Built JS entry (`dist/index.js`, `lib/index.js`): also try sibling `src/...` source
                    rebuilt = re.sub(r"^(?:\./)?(?:dist|build|lib|cjs|esm)/", "src/", entry)
                    if rebuilt != entry:
                        cands.append(rebuilt)
            cands += ["src/index", "index"]
        for cand in dict.fromkeys(cands):
            hit, status = self._file(os.path.join(pkg_dir, cand))
            if hit:
                return hit, "file"
            if status == "asset":
                return None, "asset"
        return None, "alias"

    def inside(self, path: str) -> bool:
        real = os.path.realpath(path)
        return any(real == r or real.startswith(r.rstrip(os.sep) + os.sep) for r in self.repos)

    def _read(self, repo: str) -> None:
        for rel in source_files.rel_files(repo):
            path = os.path.normpath(os.path.join(repo, rel))
            name, folder, reads = os.path.basename(rel), os.path.dirname(path), _read_as(rel)
            if reads == "document" and self.inside(path) and os.path.isfile(path):  # not one deleted, uncommitted
                self.graphql.append(path)
            if name not in ("tsconfig.json", "jsconfig.json", "package.json") and reads != "walked":
                continue
            if path in self.mods or not self.inside(path):  # a link out of the --repo folders is never read
                continue
            if name == "tsconfig.json" or (name == "jsconfig.json" and folder not in self.configs):
                self.configs[folder] = path
            elif name == "package.json":
                self.packages[folder] = path
            if reads != "walked":
                continue
            try:
                if os.path.getsize(path) > source_files.MAX_FILE_BYTES:
                    continue
                with open(path, "rb") as f:
                    self.mods[path] = parse(path, source_files.decode_source(f.read()))
            except OSError:
                continue

    def _repo_of(self, path: str) -> str:
        return max((r for r in self.repos if path == r or path.startswith(r.rstrip(os.sep) + os.sep)), key=len)

    def _config(self, folder: str) -> tuple | None:
        """(the folder `paths` are relative to, paths, baseUrl or None) of the tsconfig/jsconfig nearest `folder`."""
        if folder not in self._config_cache:
            here, top = folder, self._repo_of(folder)
            while here not in self.configs and here != top and os.path.dirname(here) != here:
                here = os.path.dirname(here)
            self._config_cache[folder] = self._compiler(self.configs[here], set()) if here in self.configs else None
        return self._config_cache[folder]

    def _compiler(self, path: str, seen: set[str]) -> tuple | None:
        """A config's (paths base, paths, baseUrl), through `extends` and `references` inside the --repo folders (#128)."""
        if path in seen or not self.inside(path):
            return None
        seen.add(path)
        data, folder = _json(path), os.path.dirname(path)
        base: tuple | None = None
        parents = data.get("extends")
        for parent in [parents] if isinstance(parents, str) else parents if isinstance(parents, list) else []:
            if isinstance(parent, str) and parent.startswith("."):
                file = os.path.normpath(os.path.join(folder, parent))
                base = self._compiler(file if file.endswith(".json") else file + ".json", seen) or base
        opts = data.get("compilerOptions")
        opts = opts if isinstance(opts, dict) else {}
        url = opts.get("baseUrl")
        base_url = os.path.normpath(os.path.join(folder, url)) if isinstance(url, str) else (base[2] if base else None)
        paths = opts.get("paths")
        merged_paths: dict[str, list[str]] = {}
        paths_base = base_url or folder
        if isinstance(paths, dict):
            merged_paths = {k: [t for t in v if isinstance(t, str)] for k, v in paths.items() if isinstance(v, list)}
        elif base:
            paths_base, merged_paths = base[0], dict(base[1])
        # Follow TypeScript project `references` (e.g. Vite's tsconfig.json -> tsconfig.app.json) when no local paths
        refs = data.get("references")
        if not merged_paths and isinstance(refs, list):
            for ref in refs:
                rp = ref.get("path") if isinstance(ref, dict) else None
                if not isinstance(rp, str) or not rp.strip():
                    continue
                target = os.path.normpath(os.path.join(folder, rp))
                if os.path.isdir(target):
                    target = os.path.join(target, "tsconfig.json")
                elif not target.endswith(".json"):
                    target += ".json"
                sub = self._compiler(target, seen)
                if not sub:
                    continue
                sub_base, sub_paths, sub_url = sub
                if sub_url and not base_url:
                    base_url = sub_url
                if sub_paths:
                    if not merged_paths:
                        paths_base = sub_base
                    for pat, targets in sub_paths.items():
                        if pat not in merged_paths:
                            merged_paths[pat] = [
                                t if sub_base == paths_base else os.path.relpath(os.path.join(sub_base, t), paths_base)
                                for t in targets
                            ]
        if merged_paths:
            return (paths_base, merged_paths, base_url)
        return (folder, {}, base_url) if base_url else None

    def _deps(self, importer: str) -> set[str]:
        """The package names the package.json files above a file depend on (read only: each folder's set is kept)."""
        return self._deps_from(os.path.dirname(importer), self._repo_of(importer))

    def _deps_from(self, here: str, top: str) -> set[str]:
        """The packages the package.json in `here` and in each folder above it, up to its repo `top`, declare; each
        package.json is read once a walk."""
        if (kept := self._deps_at.get((here, top))) is not None:
            return kept
        out: set[str] = set()
        if here in self.packages:
            data = self._read_pkg(self.packages[here])
            for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                out |= set(data[key]) if isinstance(data.get(key), dict) else set()
        if here != top and os.path.dirname(here) != here:
            out |= self._deps_from(os.path.dirname(here), top)
        self._deps_at[(here, top)] = out
        return out

    def _file(self, base: str) -> tuple[str | None, str]:
        """(the source file `base` names, by extension or index file; status)."""
        base = os.path.normpath(base)
        stem, ext = os.path.splitext(base)
        tries = [base, *(base + e for e in CODE_EXTS)]
        if ext in (".js", ".jsx", ".mjs", ".cjs"):
            tries += [stem + e for e in (".ts", ".tsx", ".mts", ".cts")]
        tries += [os.path.join(base, "index" + e) for e in CODE_EXTS]
        hit = next((t for t in tries if t in self.mods), None)
        if hit:
            return hit, "file"
        return None, "asset" if ext and ext not in CODE_EXTS else "missing"

    def resolve(self, spec: str, importer: str) -> tuple[str | None, str]:
        """(the file a module names, or None; file | package | alias | missing | asset)."""
        if spec.startswith(("./", "../")) or spec in (".", ".."):
            return self._file(os.path.join(os.path.dirname(importer), spec))
        if spec.startswith("/") or ":" in spec.split("/")[0]:
            return None, "package"  # a URL or node:fs: no source of the repos
        cfg = self._config(os.path.dirname(importer))
        if cfg:
            folder, paths, base_url = cfg
            for pattern in sorted(paths, key=lambda p: (-len(p.split("*")[0]), p)):
                head, star, tail = pattern.partition("*")
                fits = len(spec) >= len(head) + len(tail) and spec.startswith(head) and spec.endswith(tail)
                if not (fits if star else spec == pattern):
                    continue
                middle = spec[len(head) : len(spec) - len(tail)] if star else ""
                status = "alias"
                for target in paths[pattern]:
                    hit, status = self._file(os.path.join(folder, target.replace("*", middle, 1)))
                    if hit:
                        return hit, "file"
                if pattern != "*":  # the catch-all fits every package import too: a miss is no alias of its own
                    return None, "asset" if status == "asset" else "alias"
                break
            if base_url:
                hit, _ = self._file(os.path.join(base_url, spec))
                if hit:
                    return hit, "file"
        parts = spec.split("/")
        if spec.startswith("@"):
            package, subpath = "/".join(parts[:2]), "/".join(parts[2:])
        else:
            package, subpath = parts[0], "/".join(parts[1:])
        if package in self._workspace_pkgs:
            return self._resolve_workspace_pkg(package, subpath)
        return None, "package" if package in self._deps(importer) else "alias"

    def exported(self, path: str) -> set[str] | None:
        """Every name a file exports, through its re-exports; None when it exports through module.exports."""
        return self._exported(path)[0]

    def _exported(self, path: str) -> tuple[set[str] | None, set[str]]:
        """(exported's answer, the files still being worked out it read): a file of a cycle read again before its
        answer is known adds no names, and an answer that read one is not kept: it is worked out again when asked."""
        if path in self._open:
            return set(), {path}
        if path in self._names:
            return self._names[path], set()
        self._open.add(path)
        mod = self.mods[path]
        names, unknown, waits = set(mod.exports), False, set()
        for e in mod.edges:
            for src, dst in e.pairs:
                more, read = self._exported(e.target) if (src, dst) == (ALL, ALL) and e.target else ({dst}, set())
                unknown, waits = unknown or more is None, waits | read
                names |= (more or set()) - ({"default"} if src == ALL else set())
        self._open.discard(path)
        waits.discard(path)
        found = None if unknown or (not names and mod.commonjs) else names
        if not waits:  # shortcut: a file of a cycle is worked out once per path into it; fine for small barrel
            self._names[path] = found  # cycles, treat each cycle as one unit if a repo's dense one gets slow
        return found, waits

    def origin(self, path: str, name: str, seen: set[str] | None = None) -> list[str]:
        """The files that define what `path` exports as `name`, through its re-exports."""
        seen = set() if seen is None else seen
        if path in seen or path not in self.mods:
            return []
        seen.add(path)
        mod = self.mods[path]
        if name in mod.exports:
            return [path]
        out: list[str] = []
        for e in mod.edges:
            for src, dst in e.pairs:
                if e.target and dst == name and src != ALL:
                    out += self.origin(e.target, src, seen)
                elif e.target and src == ALL and dst == name:  # export * as name: the namespace is the whole file
                    out.append(e.target)
                elif e.target and (src, dst) == (ALL, ALL) and name != "default":
                    out += self.origin(e.target, name, seen)
        return sorted(set(out))

    def origins(self, path: str, name: str, seen: set[str] | None = None) -> list[tuple[str, str, tuple[str, ...]]]:
        """[(a file that defines what `path` exports as `name`, its name there (ALL: an `export * as` namespace, the
        whole file), the barrels it passed through)]: origin's files with the name each defines and the way to it."""
        top = seen is None
        if top and (kept := self._origins_at.get((path, name))) is not None:
            return kept
        seen = set() if seen is None else seen
        if path in seen or path not in self.mods:
            return []
        seen.add(path)
        mod = self.mods[path]
        out: list[tuple[str, str, tuple[str, ...]]] = [(path, name, ())] if name in mod.exports else []
        for e in mod.edges if not out else ():
            for src, dst in e.pairs:
                if not e.target or (dst != name and (src, dst) != (ALL, ALL)):
                    continue
                more: list[tuple[str, str, tuple[str, ...]]]
                if src == ALL and dst == name:  # export * as name: the namespace is the whole file
                    more = [(e.target, ALL, ())]
                elif src == ALL:  # export *: the name, when that file exports it (never its default)
                    more = self.origins(e.target, name, seen) if name != "default" else []
                else:
                    more = self.origins(e.target, src, seen)
                out += [(f, n, (path, *way)) for f, n, way in more]
        out = sorted(set(out))
        if top:
            self._origins_at[(path, name)] = out
        return out

    def show(self, path: str) -> str:
        """A file as the output names it: relative to its --repo folder, after that folder's name with several."""
        rel = self.rel(path)
        return f"{os.path.basename(self._repo_of(path))}/{rel}" if len(self.repos) > 1 else rel

    def rel(self, path: str) -> str:
        """A file relative to its --repo folder, as the file classes read it (a folder named `api-tests` is no test
        folder of its files: found by audit)."""
        return os.path.relpath(path, self._repo_of(path)).replace(os.sep, "/")


# ---------- routes ----------
def _read_codemap(sql: str) -> list[tuple]:
    """The rows of one query on the code map; [] with no memory DB or one that can't be read."""
    try:
        con = core.connect_ro()
    except (sqlite3.Error, OSError):
        return []
    if con is None:
        return []
    try:
        return [tuple(r) for r in con.execute(sql).fetchall()]
    except sqlite3.Error:
        return []
    finally:
        con.close()


def _shown_at() -> dict[str, list[str]]:
    """{module route: the shell routes the app shows it at}, from the code map's shell menu rows as memory reads them
    (codemap.module_bindings: a shell route and its module route are one page); {} with no memory DB or one that can't
    be read."""
    try:
        con = core.connect_ro()
    except (sqlite3.Error, OSError):
        return {}
    if con is None:
        return {}
    try:
        out: dict[str, list[str]] = {}
        for shell, (_, module) in sorted(codemap.module_bindings(con).items()):
            out.setdefault(module, []).append(shell)
        return out
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _row_file(repo: str, file: str, repos: Sequence[str]) -> tuple[str, int | None] | None:
    """(the file a code-map row names, absolute, or '' when it names none; its line) for a row in the --repo folders,
    else None."""
    real = os.path.realpath(os.path.expanduser(str(repo)))
    if real not in repos:
        return None
    line = re.search(r":(\d+)[\d:-]*$", file.strip())
    rel = re.sub(r":\d[\d:-]*$", "", file.strip()).removeprefix("./")
    return (os.path.normpath(os.path.join(real, rel)) if rel else ""), int(line.group(1)) if line else None


def _codemap_rows(repos: Sequence[str]) -> list[tuple[str, str, str]]:
    """(route, component, router file) of the code map's frontend route rows in the --repo folders; [] with no memory
    DB or one that can't be read (the router files in the source still name the routes)."""
    rows = _read_codemap(
        "SELECT page, coalesce(value, ''), coalesce(file, ''), repo FROM codemap "
        "WHERE kind='route' AND area='frontend' AND page!='*'"
    )
    out = []
    for page, value, file, repo in rows:
        place = _row_file(repo, file, repos)
        if place is not None and value and not re.search(r"\s", value):
            out.append((str(page), str(value), place[0]))
    return out


# the words a string may follow with no space (`return'x'`, minified code); after any other word a `'` opens none
_BEFORE_STRING = frozenset("return case from import export default typeof in of else throw yield await".split())


def _quoted(text: str, i: int) -> int:
    """Where the string that opens at the quote `text[i]` closes; `i` itself when it opens none: a `'` or `"` with no
    partner on its line, or a `'` right after a word (`Can't`, `Students' work`), is an apostrophe of JSX text (found
    by the code audit: `Can't` hid the `}` after it, and the next export or route object was read as part of the one
    before)."""
    c = text[i]
    if c == "'" and text[i - 1 : i].isalnum():
        word = re.search(r"[A-Za-z]+$", text[max(0, i - 8) : i])
        if not (word and word.group() in _BEFORE_STRING):
            return i
    j = i + 1
    while j < len(text) and text[j] != c and not (c != "`" and text[j] == "\n"):
        j += 2 if text[j] == "\\" else 1
    return j if c == "`" or text[j : j + 1] == c else i


def _spans(text: str) -> list[tuple[int, int]]:
    """(open, close) of each balanced {...} in the text, strings skipped; [] when the braces don't balance."""
    out, stack, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            i = _quoted(text, i)
        elif c == "{":
            stack.append(i)
        elif c == "}":
            if not stack:
                return []
            out.append((stack.pop(), i))
        i += 1
    return out if not stack else []


def _close(text: str, i: int, pairs: str = "{}") -> int:
    """Where the bracket opened just before `i` closes (the index of its closing one), past strings; len(text) when it
    never does."""
    depth, quote, opener, closer = 1, "", pairs[0], pairs[1]
    while i < len(text):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
            i += 2 if c == "\\" and quote else 1
            continue
        if c in "'\"`":
            quote = c
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return i


def _expr_end(text: str, i: int) -> int:
    """Where the object property's value starting at `i` ends: the next `,` or `}` outside brackets and strings."""
    depth, quote = 0, ""
    while i < len(text):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"`":
            quote = c
        elif c in "{([":
            depth += 1
        elif c in "})]":
            if depth == 0:
                return i
            depth -= 1
        elif c == "," and depth == 0:
            return i
        i += 1
    return i


def _pick_page(element: str, bindings: dict[str, tuple[str, str]]) -> str | None:
    """The page a route's element names: past every wrapper around it (Suspense, guards, layouts: the innermost
    component wins, a lazily imported one first), never a fallback or an HTML tag; None for a redirect or a layout's
    Outlet alone."""
    tags = [t for t in _TAG.findall(_FALLBACK.sub("", element)) if t not in _WRAPPERS and (t[0].isupper() or "." in t)]
    if not tags or tags[0] in _NO_PAGE:
        return None
    tags = [t for t in tags if t not in _NO_PAGE]
    lazy = [t for t in tags if bindings.get(t.split(".")[0], ("", ""))[1] == LAZY]
    return (lazy or tags)[-1] if tags else None


def _page(window: str, bindings: dict[str, tuple[str, str]] | None = None) -> str | None:
    """The page an object route's `element: <X ...>` names (_pick_page); None for a redirect, a layout's Outlet or
    no element."""
    m = _OBJ_ELEMENT.search(window)
    if not m:
        return None
    return _pick_page(window[m.end() : _expr_end(window, m.end())], bindings or {})


def _without_children(body: str) -> str:
    """A route object's own text: its `children: [...]` cut out, wherever it sits (an element after it counts)."""
    c = _OBJ_CHILDREN.search(body)
    return body[: c.start()] + body[_close(body, c.end(), "[]") + 1 :] if c else body


def _entries(mod: Mod) -> list[tuple[str, str]]:
    """(route, component) of each route a router file defines: an object's `path` (a child's joined to its parent's)
    with its component, element or lazy import (a lazy import names the file: './pages/X.vue'), or a
    <Route path=... element=...>."""
    out, text = [], mod.text
    starts = list(_OBJ_PATH.finditer(text))
    spans = _spans(text)
    own = {}  # each path's object: the innermost {...} around it
    for m in starts:
        inside = [sp for sp in spans if sp[0] < m.start() < sp[1]]
        own[m.start()] = min(inside, key=lambda sp: sp[1] - sp[0]) if inside else None
    routes = {sp: m for m in starts if (sp := own[m.start()])}  # a route object and its path

    def full(m) -> str:
        path, sp = m.group(2), own[m.start()]
        if path.startswith("/") or not sp:
            return path
        parents = [p for p in routes if p[0] < sp[0] and sp[1] < p[1]]
        if not parents:
            return path
        base = full(routes[max(parents, key=lambda p: p[0])]).rstrip("/")
        return f"{base}/{path}" if path else base or "/"

    def pick(window: str) -> str | None:
        if c := _OBJ_LAZY.search(window):
            return c.group(2) or c.group(3)
        if _OBJ_ELEMENT.search(window):
            return _page(window, mod.bindings)
        for regex, group in ((_OBJ_STRING, 2), (_OBJ_NAME, 1)):
            if c := regex.search(window):
                return c.group(group)
        return None

    for x in _OBJ_INDEX.finditer(text):  # { index: true, element: ... }: the page at its parent's own path
        inside = [sp for sp in spans if sp[0] < x.start() < sp[1]]
        sp = min(inside, key=lambda sp: sp[1] - sp[0]) if inside else None
        around = [p for p in routes if sp and p[0] < sp[0] and sp[1] < p[1]]
        if sp and sp not in routes and around and (page := pick(_without_children(text[sp[0] + 1 : sp[1]]))):
            out.append((full(routes[max(around, key=lambda p: p[0])]), page))
    for i, m in enumerate(starts):
        sp = own[m.start()]
        if sp:
            window = _without_children(text[sp[0] + 1 : sp[1]])
        else:
            lo = text.rfind("{", 0, m.start())
            hi = min(
                x
                for x in (text.find("}", m.end()), starts[i + 1].start() if i + 1 < len(starts) else -1, len(text))
                if x >= 0
            )
            window = text[lo + 1 if lo >= 0 else m.start() : hi]
        if page := pick(window):
            out.append((full(m), page))
    parents: list[str | None] = []  # the path of each <Route> tag still open around the next one
    for m in _JSX_ROUTE_TAG.finditer(text):
        if m.group(1):  # </Route>
            parents = parents[:-1]
            continue
        end = _tag_end(text, m.end())
        tag = text[m.end() : end]
        p, c, el = _JSX_PATH.search(tag), _JSX_COMPONENT.search(tag), _JSX_ELEMENT.search(tag)
        path = p.group(2) if p else None
        base = next((x for x in reversed(parents) if x is not None), None)
        if path is None and base is not None and _JSX_INDEX.search(tag):  # <Route index element=...>: its parent's
            path = ""
        if path is not None and base is not None and not path.startswith("/"):
            path = f"{base.rstrip('/')}/{path}" if path else base
        comp: str | None = None
        if el:
            comp = _pick_page(tag[el.end() : _close(tag, el.end())], mod.bindings)
        elif c:
            expr = tag[c.end() : _close(tag, c.end())].strip()
            comp = _pick_component_expr(expr, mod.bindings)
        if path is not None and comp:
            out.append((path, comp))
        if not tag.rstrip().endswith("/"):  # an open tag: its children nest under its path
            parents.append(path)
    return out


def _tag_end(text: str, i: int) -> int:
    """Where the JSX tag starting before `i` ends (its `>`), past braces and the strings in them."""
    depth, quote = 0, ""
    while i < len(text):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"`":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == ">" and depth <= 0:
            return i
        i += 1
    return i


def _pick_component_expr(expr: str, bindings: dict[str, tuple[str, str]]) -> str | None:
    """Resolve `component={...}`: plain identifier (`Detail`), inline JSX (`() => <Detail />`), or HOC call
    (`observer(Detail)`, `withAuth(observer(Detail))`)."""
    if re.fullmatch(r"[A-Za-z_$][\w$.]*", expr):
        return expr
    if page := _pick_page(expr, bindings):
        return page
    hits = [
        n for n in _HOC_IDENT.findall(expr) if n not in _WRAPPERS and n not in _NO_PAGE and n.split(".")[0] in bindings
    ]
    return hits[-1] if hits else None


def _local_wrapper_targets(mod: Mod, name: str) -> list[str]:
    """Imported component names wrapped by a local `const W = observer(...)` / `function W(...) { return <X />; }`
    declaration inside a router file."""
    pat = re.compile(
        rf"(?:^|[;\n])\s*(?:export\s+)?(?:(?:const|let|var)\s+{re.escape(name)}\s*=|"
        rf"function\s+{re.escape(name)}\s*\()"
    )
    m = pat.search(mod.text)
    if not m:
        return []
    start = m.end()
    depth_b = depth_p = 0
    quote = ""
    i = start
    limit = min(len(mod.text), start + 1500)
    while i < limit:
        ch = mod.text[i]
        if quote:
            if ch == "\\" and i + 1 < limit:
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "'\"`":
            quote = ch
        elif ch == "{":
            depth_b += 1
        elif ch == "}":
            depth_b -= 1
            if depth_b <= 0 and depth_p <= 0 and i > start:
                i += 1
                break
        elif ch == "(":
            depth_p += 1
        elif ch == ")":
            depth_p -= 1
        elif ch == ";" and depth_b <= 0 and depth_p <= 0:
            break
        i += 1
    body = mod.text[start:i]
    found: list[str] = []
    if page := _pick_page(body, mod.bindings):
        found.append(page)
    for ident in _HOC_IDENT.findall(body):
        if ident == name or ident in _WRAPPERS or ident in _NO_PAGE:
            continue
        if ident.split(".")[0] in mod.bindings and ident not in found:
            found.append(ident)
    return found


def _components(idx: Index, comp: str, router: str, _seen: set[str] | None = None) -> list[str]:
    """The files that define the component a router names: through the router's imports and lazy imports, a local HOC
    or arrow wrapper inside the router, a file path, else every file that defines that name."""
    mod = idx.mods.get(router)
    if "/" in comp or comp.endswith(CODE_EXTS):
        hit = idx.resolve(comp, router)[0] if mod else None
        hit = hit or next((f for r in idx.repos if (f := idx._file(os.path.join(r, comp))[0])), None)
        return [hit] if hit else []
    local, _, member = comp.partition(".")
    bound = mod.bindings.get(local) if mod else None
    if bound:
        spec, name = bound
        target, _ = idx.resolve(spec, router)
        if target and name == LAZY:
            return [target]
        if target:
            hits = idx.origin(target, member if name == ALL and member else name)
            if member and name != ALL:  # `Pages.Zones` of an `export * as Pages`: the member's file in the namespace's
                hits = [g for f in hits for g in idx.origin(f, member)] or hits
            return hits
    if mod and not member:
        seen = _seen if _seen is not None else set()
        if local not in seen:
            seen.add(local)
            wrapped: list[str] = []
            for target_name in _local_wrapper_targets(mod, local):
                for f in _components(idx, target_name, router, seen):
                    if f not in wrapped:
                        wrapped.append(f)
            if wrapped:
                return wrapped
    name = comp.rsplit(".", 1)[-1]
    return sorted(p for p, m in idx.mods.items() if name in m.defines)


def _child_mounts(mod: Mod) -> list[tuple[str, str]]:
    """(parent_path, lazy_module_spec) for Angular `loadChildren: () => import(...)` route objects (#128)."""
    out: list[tuple[str, str]] = []
    text = mod.text
    if "loadChildren" not in text:
        return out
    starts = list(_OBJ_PATH.finditer(text))
    spans = _spans(text)
    own = {}
    for m in starts:
        inside = [sp for sp in spans if sp[0] < m.start() < sp[1]]
        own[m.start()] = min(inside, key=lambda sp: sp[1] - sp[0]) if inside else None
    routes = {sp: m for m in starts if (sp := own[m.start()])}

    def full(m) -> str:
        path, sp = m.group(2), own[m.start()]
        if path.startswith("/") or not sp:
            return path
        parents = [p for p in routes if p[0] < sp[0] and sp[1] < p[1]]
        if not parents:
            return path
        base = full(routes[max(parents, key=lambda p: p[0])]).rstrip("/")
        return f"{base}/{path}" if path else base or "/"

    for m in starts:
        sp = own[m.start()]
        if not sp:
            continue
        window = _without_children(text[sp[0] + 1 : sp[1]])
        if lc := _OBJ_LOAD_CHILDREN.search(window):
            spec = lc.group(2) or lc.group(3)
            if spec:
                out.append((full(m), spec))
    return out


def _join_route(prefix: str, route: str) -> str:
    """Join a lazy parent route prefix (`admin` or `/admin`) onto a child route (`users` or ``)."""
    if route.startswith("/"):
        return route
    base = prefix.rstrip("/")
    if not route:
        return base or "/"
    return f"{base}/{route}" if base else route


def _lazy_route_prefixes(idx: Index, router_set: set[str]) -> dict[str, list[str]]:
    """Map child router files loaded via Angular `loadChildren` to their parent route prefix(es) (transitively)."""
    direct: dict[str, list[tuple[str, str]]] = {}  # child_router -> [(parent_router, parent_path)]
    for path in sorted(idx.mods):
        mod = idx.mods[path]
        for parent_path, spec in _child_mounts(mod):
            target = idx.resolve(spec, path)[0]
            if not target:
                continue
            targets = [target] if target in router_set else []
            if target in idx.mods:
                for e in idx.mods[target].edges:
                    if e.target and e.target in router_set and e.target not in targets:
                        targets.append(e.target)
            for t in targets:
                if t != path:
                    direct.setdefault(t, []).append((path, parent_path))
    prefixes: dict[str, list[str]] = {}

    def resolve_prefixes(router: str, seen: set[str]) -> list[str]:
        if router in prefixes:
            return prefixes[router]
        if router in seen or router not in direct:
            return []
        seen.add(router)
        out: list[str] = []
        for parent_router, parent_path in direct[router]:
            anc = resolve_prefixes(parent_router, seen)
            joined = [_join_route(a, parent_path) for a in anc] if anc else [parent_path]
            for p in joined:
                if p not in out:
                    out.append(p)
        prefixes[router] = out
        return out

    for r in sorted(direct):
        resolve_prefixes(r, set())
    return prefixes


def routes(idx: Index) -> tuple[dict[str, list[tuple[str, str]]], list[str], list[Spot]]:
    """({route file: [(route, component)]}, the router files, the spots no route could be named for)."""
    rows = _codemap_rows(idx.repos)
    routers = {f for _, _, f in rows if f in idx.mods}
    entries: list[tuple[str, str, str]] = [(page, value, file) for page, value, file in rows]
    parsed_entries: dict[str, list[tuple[str, str]]] = {}
    spots: list[Spot] = []
    for path in sorted(idx.mods):
        mod = idx.mods[path]
        where = os.path.relpath(path, idx._repo_of(path))  # its folders count: routes/main.tsx
        if path in routers or _ROUTER_NAME.search(where) or _ROUTER_MARK.search(mod.text):
            found = _entries(mod)
            if found:
                routers.add(path)
                parsed_entries[path] = found
            elif _child_mounts(mod):
                routers.add(path)
        if (nav := _CUSTOM_NAV.search(mod.text)) and path not in routers:
            line = mod.text.count("\n", 0, nav.start()) + 1
            text = f"{idx.show(path)}:{line} picks its pages itself when the URL changes: no route is read from it"
            spots.append(Spot("custom-router", path, line, text, {}))
    prefixes = _lazy_route_prefixes(idx, routers)
    for path, found in parsed_entries.items():
        if prefs := prefixes.get(path):
            entries += [(_join_route(pref, route), comp, path) for pref in prefs for route, comp in found]
        else:
            entries += [(route, comp, path) for route, comp in found]
    by_file: dict[str, set[tuple[str, str]]] = {}
    for route, comp, router in sorted(set(entries)):
        files = _components(idx, comp, router)
        for f in files:
            by_file.setdefault(f, set()).add(
                (route, comp.rsplit("/", 1)[-1].rsplit(".", 1)[0] if "/" in comp else comp)
            )
        if not files:
            text = f"route {route} names {comp}, which no file in the --repo folders defines"
            spots.append(Spot("route-component", router, None, text, {"route": route}))
    if not entries:
        spots.append(
            Spot("no-router", "", None, "no router file found in the --repo folders: no route can be named", {})
        )
    return {f: sorted(v) for f, v in by_file.items()}, sorted(routers), spots


def source_routes(repos: Sequence[str]) -> list[JsonObj]:
    """Live routes parsed directly from router files in `repos` (zero DB reads): used by `codemap-scan` to build the
    shared route table every frontend and tests mapper receives."""
    if not repos:
        return []
    idx = Index(repos)
    out: list[JsonObj] = []
    seen: set[tuple[str, str, str]] = set()
    parsed_entries: dict[str, list[tuple[str, str]]] = {}
    router_set: set[str] = set()
    for path in sorted(idx.mods):
        mod = idx.mods[path]
        repo = idx._repo_of(path)
        where = os.path.relpath(path, repo).replace(os.sep, "/")
        if not (_ROUTER_NAME.search(where) or _ROUTER_MARK.search(mod.text)):
            continue
        found = _entries(mod)
        if found:
            router_set.add(path)
            parsed_entries[path] = found
        elif _child_mounts(mod):
            router_set.add(path)
    prefixes = _lazy_route_prefixes(idx, router_set)
    for path, found in parsed_entries.items():
        repo = idx._repo_of(path)
        where = os.path.relpath(path, repo).replace(os.sep, "/")
        expanded = (
            [(_join_route(pref, route), comp) for pref in prefs for route, comp in found]
            if (prefs := prefixes.get(path))
            else found
        )
        for route, comp in expanded:
            key = (repo, route, comp)
            if key in seen:
                continue
            seen.add(key)
            files = [os.path.relpath(f, idx._repo_of(f)).replace(os.sep, "/") for f in _components(idx, comp, path)]
            out.append(
                {
                    "route": route,
                    "component": comp,
                    "file": where,
                    "files": files,
                    "repo": repo,
                    "source": "router",
                }
            )
    return sorted(out, key=lambda r: (str(r["route"]), str(r["file"]), str(r["component"])))


# ---------- the walk ----------
def _match(names: tuple[str, ...] | None, taint: dict) -> str | None:
    """The key of a file's taint an import of `names` (None: every export) consumes, or None."""
    if not taint:
        return None
    if ALL in taint:
        return ALL
    hit = sorted(taint) if names is None else sorted(set(names) & set(taint))
    return hit[0] if hit else None


def _passes(idx: Index, e: Edge, target: str, taint: dict) -> dict[str, str]:
    """{key the importer gains: the key of the imported file (`target`, its `taint`) it comes from} for one edge."""
    if not e.pairs:
        key = _match(e.names, taint)
        return {ALL: key} if key else {}
    out = {}
    for src, dst in e.pairs:
        if (src, dst) == (ALL, ALL):  # export *: every tainted name but the default
            names = idx.exported(target) if ALL in taint else set(taint)
            out |= {ALL: ALL} if names is None else {n: (ALL if ALL in taint else n) for n in names if n != "default"}
        elif src == ALL:  # export * as ns
            key = _match(None, taint)
            out |= {dst: key} if key else {}
        elif ALL in taint or src in taint:
            out[dst] = ALL if ALL in taint else src
    return out


def _chain(taint: dict, path: str) -> list[str]:
    """The files from a seed to `path`, the way the walk first reached it."""
    key = ALL if ALL in taint[path] else min(taint[path])
    out, seen = [path], {(path, key)}
    via = taint[path][key]
    while via and via not in seen:
        seen.add(via)
        out.append(via[0])
        via = taint[via[0]][via[1]]
    return out[::-1]


def _own(idx: Index, path: str, keys: Iterable[str]) -> bool:
    """A file's taint reaches its own code: every export, or one it defines itself (not one it only re-exports)."""
    return any(k == ALL or k in idx.mods[path].exports for k in keys)


def walk(
    idx: Index,
    seeds: dict[str, set[str]],
    stops: set[str],
    via: dict[str, str] | None = None,
    hubs: Collection[str] = (),
) -> tuple[dict, set[str], dict[str, list[str]]]:
    """({file: {key: (the file and key it came from) or None for a seed}} of every file reached, the files an importer
    went on from, {stop file: each file that led into it, at most CHAINS, in the order reached}). The climb stops at `stops`: route files and the app shell. `via`: {frontend file: the backend handler
    whose endpoint it calls} (the crossing): the climb starts there too, its chain back through the handler,
    which is never climbed from (its importers are the backend's). `hubs` (a --route walk's): it stops at one its taint
    reaches the own code of; a barrel passes a name on as ever."""
    importers: dict[str, list[Edge]] = {}
    for mod in idx.mods.values():
        for e in mod.edges:
            if e.target and e.target != mod.path:
                importers.setdefault(e.target, []).append(e)
    for edges in importers.values():
        edges.sort(key=lambda e: (idx.show(e.importer), e.line))
    taint: dict[str, dict] = {f: dict.fromkeys(keys) for f, keys in seeds.items()}
    via = via or {}
    for f, handler in via.items():
        taint.setdefault(handler, {ALL: None})
        taint.setdefault(f, {ALL: (handler, ALL)})  # a seed keeps its own start
    queue = deque(sorted(set(seeds) | set(via), key=idx.show))
    queued, climbed = set(queue), set()
    into: dict[str, list[str]] = {}
    while queue:
        g = queue.popleft()
        queued.discard(g)
        if g in stops or (g in hubs and _own(idx, g, taint[g])):
            continue
        for e in importers.get(g, ()):
            got = _passes(idx, e, g, taint[g])
            if not got:
                continue
            climbed.add(g)
            if e.importer in stops and g not in (led := into.setdefault(e.importer, [])) and len(led) < CHAINS:
                led.append(g)
            have = taint.setdefault(e.importer, {})
            new = {k: (g, gk) for k, gk in got.items() if k not in have}
            have |= new
            if new and e.importer not in queued:
                queue.append(e.importer)
                queued.add(e.importer)
    return taint, climbed, into


def _chains(taint: dict, into: dict[str, list[str]], path: str) -> list[list[str]]:
    """Each way the walk reached `path`: the first, then one through each other file that led into it."""
    out = [_chain(taint, path)]
    for g in into.get(path, ()):
        if (c := [*_chain(taint, g), path]) not in out:
            out.append(c)
    return out[:CHAINS]


# ---------- seeds and gaps ----------
def _seeds(idx: Index, given: Sequence[str]) -> tuple[dict[str, set[str]], list[JsonObj], list[Spot], Crossing]:
    """({file: the keys it starts with}, each seed with its files, the seeds that name nothing the walk reads or crosses
    from, the crossing of the seeds that are backend source). A seed with a slash or an extension is a file (absolute,
    from the working folder, or inside a --repo folder); any other is an identifier: the files that export it, that
    name alone; else every file that mentions it, whole."""
    named: list[tuple[str, dict[str, set[str]], str, Spot]] = []  # (seed, its files, its backend file or '', its gap)
    for arg in sorted(set(given)):
        backend = ""
        if re.fullmatch(r"[A-Za-z_$][\w$]*", arg):
            files = {p: {arg} for p, m in idx.mods.items() if arg in m.exports}
            word = re.compile(rf"(?<![\w$]){re.escape(arg)}(?![\w$])")
            files = files or {p: {ALL} for p, m in idx.mods.items() if word.search(m.text)}
            gap = Spot("seed", arg, None, f"{arg} is named by no JS, TS, Vue or Svelte file in the --repo folders", {})
        else:
            p = Path(arg).expanduser()
            tries = (
                [os.path.abspath(p)]
                if p.is_absolute()
                else [os.path.abspath(p), *(os.path.join(r, p) for r in idx.repos)]
            )
            tries = [os.path.normpath(t) for t in tries if os.path.lexists(t)]
            inside = [t for t in tries if idx.inside(t)]
            files = {t: {ALL} for t in inside[:1] if t in idx.mods}
            if inside and inside[0] not in idx.mods and _backend_source(idx.rel(inside[0])):
                backend = inside[0]
            why = (
                f"{arg} is not a JS, TS, Vue or Svelte source file the walk reads"
                if inside
                else f"{arg} is no file in the --repo folders"
            )
            gap = (
                Spot("outside-repos", arg, None, f"{arg} is outside the --repo folders: not read", {})
                if tries and not inside
                else Spot("seed", arg, None, why, {})
            )
        named.append((arg, files, backend, gap))
    crossed = cross(idx, [backend for _, _, backend, _ in named if backend])
    seeds: dict[str, set[str]] = {}
    listed, spots = [], []
    for arg, files, backend, gap in named:
        crossed_from = backend in crossed.accounted  # read for its GraphQL: the pages its operations reach are walked
        if not (files or crossed_from):
            spots.append(gap)
        for f, keys in files.items():
            seeds.setdefault(f, set()).update(keys)
        listed.append(
            {"seed": arg, "files": [idx.show(backend)] if crossed_from else sorted(idx.show(f) for f in files)}
        )
    return seeds, listed, spots, crossed


# a top-level statement's first line: an import, or an export and what it exports
_TOP_IMPORT = re.compile(r"import\b")
_TOP_EXPORT = re.compile(
    r"export\s+(default\b\s*)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(function\b\s*\*?|class\b|const\b|let\b|var\b|enum\b|interface\b|type\b)?\s*([A-Za-z_$][\w$]*)?"
)
_GOES_ON = tuple(".?:+-*/&|,=)]}>")  # a line at the top level that carries on the statement above it


def _chunks(text: str) -> list[list]:
    """[first line, last line, what, local] of each top-level statement of a parsed file's text (comments gone, strings
    kept): `what` is what it exports (one name, 'default'), 'import', or '' for anything else (module code, a type, an
    export list, a statement whose end can't be told: a change there may reach every export); `local` is the local
    identifier of a named `export default function/class <Name>` ('' otherwise)."""
    out: list[list] = []
    depth, quote, is_var = 0, "", False
    for n, line in enumerate(text.split("\n"), 1):
        top = depth == 0 and not quote
        if top and line[:1].strip() and not line.startswith((")", "]", "}")):
            m = _TOP_EXPORT.match(line)
            kind = "import" if _TOP_IMPORT.match(line) else ""
            local = ""
            if m and m.group(2) not in ("interface", "type") and (m.group(1) or (m.group(2) and m.group(3))):
                kind = "default" if m.group(1) else m.group(3)
                if (
                    m.group(1)
                    and m.group(2)
                    and m.group(2).startswith(("function", "class"))
                    and m.group(3) not in (None, "extends", "implements")
                ):
                    local = m.group(3)
            is_var = bool(m and m.group(2) in ("const", "let", "var"))
            out.append([n, n, kind, local])
        elif out and line.strip():
            out[-1][1] = n
            if top and not line.lstrip().startswith(_GOES_ON) and not out[-1][0] == n - 1 == 0:
                prev = text.split("\n")[n - 2].rstrip() if n > 1 else ""
                if not prev.endswith(("=", "(", ",", "=>", "?", ":", "&&", "||", "+")):
                    out[-1][2] = ""  # a second statement at the top level: no longer one export's
                    out[-1][3] = ""
        i = 0
        while i < len(line):
            c = line[i]
            if quote:
                if c == "\\":
                    i += 1
                elif c == quote:
                    quote = ""
            elif c == "`":
                quote = c
            elif c in "'\"":
                i = _quoted(line, i)  # past the string, or on an apostrophe of JSX text
            elif c in "{([":
                depth += 1
            elif c in "})]":
                depth = max(depth - 1, 0)
            elif c == "," and depth == 0 and out and is_var:
                out[-1][2] = ""  # `export const a = 1, b = 2`: two names
                out[-1][3] = ""
            i += 1
    return out


def _owned(mod: Mod, spans: Sequence[tuple[int, int]], imports: bool = True) -> set[str] | None:
    """The names a file exports whose own top-level statements hold every changed line (spans: (first new line,
    count), count 0 a deletion after that line); None when any change may reach every export: module code, a type, a
    deletion between statements, a Vue/Svelte or CommonJS file, and an import line unless `imports` (the ticket's own
    change, where an import changed with an export goes with it)."""
    if mod.path.endswith((".vue", ".svelte")) or mod.commonjs:
        return None
    chunks = _chunks(mod.text)
    blank = {n for n, line in enumerate(mod.text.split("\n"), 1) if not line.strip()}
    owner = lambda n: next((ch[2] for ch in chunks if ch[0] <= n <= ch[1]), None)
    names: set[str] = set()
    for first, count in spans:
        if count == 0:  # lines deleted after `first`: both its neighbours must be one export's
            kinds = {owner(first), owner(first + 1)}
            if len(kinds) != 1 or kinds & {None, "", "import"}:
                return None
            names |= kinds  # type: ignore[arg-type]
            continue
        for n in range(first, first + count):
            kind = owner(n)
            if kind is None and n in blank:
                continue
            if not kind or (kind == "import" and not imports):
                return None
            names |= set() if kind == "import" else {kind}
    return names


_TOP_PRIVATE = re.compile(r"(?:async\s+)?(?:function\b\s*\*?|class\b|const\b|let\b|var\b)\s*([A-Za-z_$][\w$]*)")


def _readers(mod: Mod, names: set[str]) -> set[str] | None:
    """`names`, with every export of the file that reads one of them in its own statements, and so on: also through
    a declaration the file keeps to itself (found by the code audit: `validate` calls a private `clamp` that reads the
    changed `LIMIT`, and the page importing `validate` was missed). Returns None (fall back to seeding all exports,
    ADR 0014) when an unnamed top-level chunk (destructuring like `const { limit } = config`, or a module-level
    statement like `rules.push(...)`) references a changed identifier (#126)."""
    chunks, lines = _chunks(mod.text), mod.text.split("\n")
    own: list[tuple[str, str, bool, str]] = []  # (export/private name, local identifier, exported, text)
    unnamed: list[str] = []  # top-level destructuring / module statements whose side effects can reach any export
    for first, last, kind, local in chunks:
        chunk_text = "\n".join(lines[first - 1 : last])
        private = _TOP_PRIVATE.match(lines[first - 1]) if not kind else None
        if kind not in ("", "import") or private:
            name = kind or private.group(1)  # type: ignore[union-attr]
            local_id = local or ("" if name == "default" else name)
            own.append((name, local_id, bool(kind), chunk_text))
        elif kind == "" and chunk_text.strip() and not _EXPORT_LIST.match(chunk_text.lstrip()):
            unnamed.append(chunk_text)
    read = set(names)  # the changed names and every declaration that reads one, exported or not
    for name, local_id, _, _ in own:
        if name in read and local_id:
            read.add(local_id)
    while search := read - {"default"}:
        word = re.compile(rf"(?<![\w$])(?:{'|'.join(map(re.escape, search))})(?![\w$])")
        if any(word.search(u) for u in unnamed):
            return None
        more = [
            (name, local_id, exported)
            for name, local_id, exported, text in own
            if name not in read and word.search(text)
        ]
        if not more:
            break
        for name, local_id, exported in more:
            read.add(name)
            if local_id:
                read.add(local_id)
            if exported:
                names = names | {name}  # it changes with the one it reads
    # `export { clamp as validate }`: a declaration that reads the change, exported by a list (found by audit)
    listed = {alias for m in _EXPORT_LIST.finditer(mod.text) for name, alias in _items(m.group(1)) if name in read}
    return names | listed


def _narrowed(idx: Index, c: ticket_change.KeyCommit, files: dict[str, str]) -> dict[str, set[str]]:
    """{file: the exports it seeds} of the commit's files ({file: name in the folder}) narrowed per export (ADR 0014):
    the exports the commit changed, read from its own version of the file with its hunks, with every export that reads
    one of them in the file as it is now; only when each of them still exports under its name and the file's later
    changes (the diff since the commit, against the file now) sit in other whole exports. A version git can't give, or
    one over MAX_FILE_BYTES, narrows nothing."""
    rels = sorted(files.values())
    later = ticket_change.since(c, rels)
    if later is None:
        return {}
    hunks = ticket_change.hunks(c, rels)
    out = {}
    for f, rel in files.items():
        now = idx.mods[f]
        text = None if rel not in later else ticket_change.text_at(c, rel)  # unchanged since: the file now is it
        then = now if rel not in later else parse(f, text) if text is not None else None
        own = _owned(then, hunks[rel]) if then and rel in hunks else None
        if not own or not own <= now.exports:  # one renamed or gone since: its name now is unknown (#216)
            continue
        moved = _owned(now, later.get(rel, ()), imports=False)
        if moved is not None and not moved & own:
            seeded = _readers(now, own)
            if seeded is not None:
                out[f] = seeded
    return out


def _origin(
    idx: Index, change: ticket_change.TicketChange, after: Crossing
) -> tuple[dict[str, set[str]], JsonObj, list[Spot], Crossing]:
    """({file: keys} the ticket's commits seed, the `ticket` block of the output, its discovery gaps, the crossing from
    the change, continuing `after`, the seeds'): each commit naming the key (ticket_change), with the files it changed
    inside the folders; the ones the walk reads are seeds, the backend source and .graphql documents
    among them cross (`cross`), and the source it neither reads nor crosses from, with the source outside every --repo
    folder (_outside_source), is a `change-not-read` gap."""
    seeds: dict[str, set[str]] = {}
    commits: dict[str, JsonObj] = {}
    unread: dict[str, str] = {}  # file -> its name: the commits' source the walk can't parse
    from_top: dict[str, str] = {}  # file -> its name from its git top-level folder, for a gap with files outside
    outside_files: set[str] = set()  # of the unread, those outside every --repo folder
    frontend = False  # one of them is frontend source (outside the folders): not all are backend
    key = change.key
    by_file: dict[str, list[tuple[ticket_change.KeyCommit, str]]] = {}  # seed -> each (commit, name) that changed it
    documents = set(idx.graphql)
    changed_documents: dict[str, str] = {}  # each .graphql document the commits change -> its name from its top level
    documents_of: dict[str, set[str]] = {}  # commit -> the documents it changed
    for c in change.commits:
        repo, top_name = c.folder, os.path.basename(c.top)
        in_repo = {os.path.normpath(os.path.join(repo, r)): r for r in c.inside}
        files = [p for p in in_repo if idx.inside(p)]
        seeds |= {f: {ALL} for f in files if f in idx.mods}
        for f in files:
            if f in documents:
                changed_documents[f] = f"{top_name}/{c.prefix}{in_repo[f]}"
                documents_of.setdefault(c.sha, set()).add(f)
        for f in files:
            if f in idx.mods:
                by_file.setdefault(f, []).append((c, in_repo[f]))
        for f in files:
            if _backend_change(in_repo[f]) or (f not in idx.mods and _outside_source(idx.rel(f))):
                # backend source, or frontend source the walk has no file for (deleted, too large to read)
                unread[f], from_top[f] = idx.show(f), f"{top_name}/{c.prefix}{in_repo[f]}"
                frontend = frontend or not _backend_source(idx.rel(f))
        for name in c.outside:  # one inside another --repo folder is that folder's own commit file
            p = os.path.normpath(os.path.join(c.top, name))
            if p not in unread and not idx.inside(p) and _outside_source(name):
                unread[p] = from_top[p] = f"{top_name}/{name}"
                outside_files.add(p)
                frontend = frontend or not _backend_source(name)
        entry = commits.setdefault(c.sha, {"commit": c.sha[:12], "subject": c.subject, "files": [], "seeds": []})
        entry["files"] = sorted({*entry["files"], *(idx.show(f) for f in files)})
        entry["seeds"] = sorted({*entry["seeds"], *(idx.show(f) for f in files if f in idx.mods)})
    crossed = cross(idx, [*changed_documents, *(f for f in unread if idx.inside(f))], after)
    calling = {f for d in changed_documents for f in crossed.whole.get(d, ())}  # every export of each is a seed
    for f in calling:
        seeds.setdefault(f, {ALL})
    for sha, changed_here in documents_of.items():
        callers = {f for d in changed_here for f in crossed.whole.get(d, ())}
        commits[sha]["seeds"] = sorted({*commits[sha]["seeds"], *(idx.show(f) for f in callers if f in idx.mods)})
    for d in changed_documents:
        if d in crossed.uncalled_documents:  # a schema, a fragment alone, no caller found
            unread[d], from_top[d] = idx.show(d), changed_documents[d]
            frontend = True
    changed: dict[str, set[str]] = {}  # a file one commit changed in whole exports alone: those seed it, not every one
    per_commit: dict[tuple[str, str], dict[str, str]] = {}
    for f, made in by_file.items():
        if len(made) == 1:  # two commits: the older one's lines are not the file's now
            c, rel = made[0]
            per_commit.setdefault((c.folder, c.sha), {})[f] = rel
    commit_of = {(c.folder, c.sha): c for made in by_file.values() for c, _ in made}
    for at, named in per_commit.items():
        if own := {f: r for f, r in named.items() if f not in calling}:
            changed |= _narrowed(idx, commit_of[at], own)
    seeds |= changed
    # what it neither reads nor crossed from (a resolver it read for its GraphQL: the pages its operations reach are
    # walked): the change it does not read
    not_read = {f: name for f, name in unread.items() if f not in crossed.accounted}
    frontend = frontend and any(not _backend_source(n) for n in not_read.values())
    prs = change.pull_requests  # asked only when no commit names it and every history was read
    spots = [
        Spot(
            "history-not-read",
            key,
            None,
            f"git could not read the history of {os.path.basename(repo)} (it failed or timed out): {key}'s commits "
            "there are not searched",
            {},
        )
        for repo in change.unread
    ]
    spots += [
        Spot(
            "history-not-read",
            key,
            None,
            f"git could not read the history of the sibling repo {os.path.basename(repo)} in "
            f"{ticket_change.SIBLING_TIMEOUT} s: {key}'s commits there are not searched",
            {},
        )
        for repo in (change.siblings.unread if change.siblings else ())
    ]
    if prs:
        text = (
            f"Jira's Development field counts {prs} pull request{'s' if prs != 1 else ''} for {key}, but no commit on "
            "HEAD in the --repo folders names it: the change is not in the local source, so the walk starts from the "
            "named seeds alone"
        )
        spots.append(Spot("change-not-local", key, None, text, {}))
    if not_read:
        n, out_n = len(not_read), len(outside_files)  # (a file outside is never crossed from: only --repo source is)
        # files outside: every name on the top-level's base
        names = sorted(from_top[f] if out_n else name for f, name in not_read.items())
        how_many_outside = "outside" if out_n == n else f"{out_n} of them outside"
        outside_clause = f", {how_many_outside} the --repo folders" if out_n else ""
        text = (
            f"{key}'s commits change {n} {'source' if frontend else 'backend source'} file{'' if n == 1 else 's'} the "
            f"walk does not read{outside_clause} ({_listed(names)}): the pages "
            f"{'it affects' if n == 1 else 'they affect'} are not searched"
        )
        spots.append(Spot("change-not-read", key, None, text, {"files": names}))
    block: JsonObj = {"key": key, "commits": list(commits.values()), "pull_requests": prs}
    if changed:
        block["changed_exports"] = {
            idx.show(f): sorted(v) for f, v in sorted(changed.items(), key=lambda x: idx.show(x[0]))
        }
    return seeds, block, spots, crossed


# What the consumer finder reads of a file's name (source_files.classes). Its choices where the scanner reads otherwise:
# it walks generated code (a codegen hook is what a page imports) but never a declaration (types, no code); its modules
# are the walk's extensions, exact case (.mts and .cts in, .html out: it parses no HTML); a test, fixture, mock or story
# is no page wherever it sits, a UI file in a test folder too (a test imports a component), and the --repo folder's own
# name is no segment of a test's path (it is of a server path, `_server`, as for the scanner). It reads no secret; a
# changed secret-named backend file is still a change it does not read, named by its path alone.
_KINDS = frozenset({"walked", "graphql", "backend"})
_TESTS = frozenset({"test-name", "test-path", "noise"})
_EXCLUDED = {
    "walked": _TESTS | {"declaration", "secret"},
    "graphql": _TESTS | {"secret"},
    "backend": _TESTS | {"generated"},
}


def _read_as(rel: str) -> str:
    """What the consumer finder makes of a file by its name: 'walked', a JS, TS, Vue or Svelte module it parses;
    'document', a GraphQL document it reads for its operations; 'backend', backend-language source it doesn't parse (a
    resolver it reads for its GraphQL, a change a page may show the effect of); '' none of them."""
    kind = next(iter(source_files.classes(rel, among=_KINDS)), "")  # one at most: each is its own extensions
    if not kind or source_files.classes(rel, among=_EXCLUDED[kind]):
        return ""
    return "document" if kind == "graphql" else kind


def _backend_source(rel: str) -> bool:
    """A changed file the walk doesn't read but a page may show the effect of: backend-language source."""
    return _read_as(rel) == "backend"


def _backend_change(rel: str) -> bool:
    """A changed backend file (`rel`, from its folder) a page may show the effect of: backend source, not in a folder
    scan skips (vendor, obj: dependencies, build output), a `bin/` folder aside (real scripts in many repos)."""
    return _backend_source(rel) and not source_files.skipped("/".join(p for p in rel.split("/") if p != "bin"))


def _outside_source(rel: str) -> bool:
    """A changed file the walk has no module for (outside every --repo folder, deleted, too large, or a kind it doesn't
    parse) that a page may show the effect of: backend source (_backend_change), or frontend source: a module the walk
    reads, or a template or a name of another case it doesn't (`zone.component.html`, `Zones.TS`, #215); never a test,
    story, mock, declaration, secret or generated file, nor one in a folder scan skips (dist, vendor)."""
    return _backend_change(rel) or (
        bool(source_files.classes(rel, among={"walked", "frontend"}))
        and not source_files.skipped(rel)
        and not source_files.classes(rel, among=_EXCLUDED["walked"] | {"generated"})
    )


# ---------- the crossing ----------
# The consumer finder's one crossing from backend source to the frontend files that call it (ADR 0014): `cross`. Its
# three adapters are fixed, each chosen by what a file is: a parsed handler crosses by its endpoints
# (`_endpoint_adapter`), backend source by the GraphQL operations a resolver serves (`_operation_adapter`), a .graphql
# document by the files that hold or call its operations (`_document_adapter`). C# and Java REST controllers are not
# parsed, so they reach no adapter: switching them on is the endpoint adapter's input.
Operations = dict[str, tuple[set[str], set[str]]]  # operation name -> (its root fields, the frontend files using it)


@core.record
class Crossing:
    """What a crossing found, whichever adapters ran."""

    endpoints: list[Endpoint]  # each endpoint a handler serves, then each operation a resolver serves, with its callers
    uncalled_endpoints: list[Spot]  # the discovery gap of each endpoint nothing calls
    uncalled_documents: list[str]  # the documents nothing calls (a ticket's `change-not-read` gap names them)
    accounted: set[str]  # the files it crossed from: a handler with endpoints, a resolver or document with callers
    whole: dict[str, set[str]]  # each document crossed: the frontend files that hold or call its operations


def cross(idx: Index, files: Iterable[str], after: Crossing | None = None) -> Crossing:
    """The crossing from `files`: each parsed handler by its endpoints, each backend source file by its GraphQL
    operations, each .graphql document by its operations' callers; any other file crosses nowhere. Continued from
    `after` (a set of files crossed before): a file it accounted for is not crossed again, and its results come first."""
    prior = after or Crossing([], [], [], set(), {})
    todo = [f for f in files if f not in prior.accounted]
    documents = set(idx.graphql)
    kept: list[tuple[Operations, list[tuple[str, str, str]]]] = []

    def ops_and_spreads() -> tuple[Operations, list[tuple[str, str, str]]]:  # read once, only when an adapter needs it
        if not kept:
            kept.append(_operations_with_spreads(idx))
        return kept[0]

    endpoints, uncalled = _endpoint_adapter(idx, [f for f in todo if f in idx.mods])
    backend = [f for f in todo if f not in idx.mods and f not in documents and _backend_source(idx.rel(f))]
    served, gql_gaps = _operation_adapter(idx, backend, ops_and_spreads)
    changed = [f for f in todo if f in documents]
    whole = {d: callers for d in changed if (callers := _document_adapter(d, ops_and_spreads()[0]))}
    return Crossing(
        [*prior.endpoints, *endpoints, *served],
        [*prior.uncalled_endpoints, *uncalled, *gql_gaps],
        [*prior.uncalled_documents, *(d for d in changed if d not in whole)],
        prior.accounted | {e.file for e in [*endpoints, *served]} | set(whole),
        prior.whole | whole,
    )


def _mapped_handlers(idx: Index) -> set[str]:
    """The files of the --repo folders the code map's backend rows (page `*`) name as an endpoint's handler."""
    rows = _read_codemap("SELECT coalesce(file, ''), repo FROM codemap WHERE kind='api' AND page='*'")
    return {place[0] for file, repo in rows if (place := _row_file(repo, file, idx.repos)) and place[0]}


def _server(idx: Index, path: str) -> bool:
    """A backend file, never a frontend caller: on a server path (source_files.classes, the --repo folder's own name a
    segment of it, as the scanner reads it), or one that defines routes."""
    return bool(
        source_files.classes(idx.rel(path), os.path.basename(idx._repo_of(path)), among={"server-path"})
        or _ROUTE_DEF.search(idx.mods[path].text)
    )


def _concat_arg(text: str, m: re.Match[str]) -> tuple[str, int]:
    """Reconstruct a string-concatenated URL argument (`"/api/rules/" + id + "/status"` -> `` `/api/rules/${x}/status` ``)
    so `codemap.api_ref` reads it identically to a template literal (#136). Returns (literal_text, end_index)."""
    pos = m.end()
    if not _PLUS.match(text, pos):
        return m.group(), pos
    parts = [m.group()[1:-1]]
    while pm := _PLUS.match(text, pos):  # matched in place: a slice of the rest of the file is quadratic (#194)
        pos = pm.end()
        if sm := _STRING.match(text, pos):
            parts.append(sm.group()[1:-1])
            pos = sm.end()
        else:
            # Consume one expression operand (identifier, member access, call or subscript)
            start, depth = pos, 0
            while pos < len(text):
                ch = text[pos]
                if ch in "([":
                    depth += 1
                elif ch in ")]":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and ch in ",;+\n}":
                    break
                pos += 1
            if pos == start:
                break
            parts.append("${x}")
    return "`" + "".join(parts) + "`", pos


def _string_calls(idx: Index) -> list[tuple[str, tuple[str, str], bool]]:
    """(file, (METHOD or '', path), whether it is a call's first argument) of each frontend string that names a URL path
    ('/api/zones', `${BASE}/zones/${id}`, `"/api/rules/" + id + "/status"`), read with the call it is the first
    argument of (fetch's default GET, `api.post(`, `{ method: 'PUT' }`); a string with no slash (`request('zones')`)
    names no path."""
    return [(f, ref, call) for f, ref, call, _ in _string_calls_at(idx)]


_CALLEE_WINDOW = 256  # how far before a string its callee is looked for: a scan of the whole line is quadratic (#194)


def _callee(text: str, line_start: int, at: int) -> re.Match[str] | None:
    """The call a string at `at` is the first argument of, read back to its line's start at most: in a window before
    it, widened to the line when the callee fills the window (a name longer than it)."""
    lo = max(line_start, at - _CALLEE_WINDOW)
    m = _CALLEE.search(text, lo, at)
    return _CALLEE.search(text, line_start, at) if m and m.start() == lo > line_start else m


def _string_calls_at(idx: Index) -> list[tuple[str, tuple[str, str], bool, int]]:
    """_string_calls with where each string starts in its file. Linear in a line's length (#194): its start is kept as
    the scan goes, and the callee is read in a window before each string (_callee). Read once per index."""
    if idx.string_calls is not None:
        return idx.string_calls
    out = []
    for path in sorted(idx.mods):
        if _server(idx, path):
            continue
        text = idx.mods[path].text
        skip_to = line_start = scanned = 0
        for m in _STRING.finditer(text):
            if m.start() < skip_to or "/" not in m.group():
                continue
            if (nl := text.rfind("\n", scanned, m.start())) >= 0:
                line_start = nl + 1
            scanned = m.start()
            callee = _callee(text, line_start, m.start())
            arg_text, end_pos = _concat_arg(text, m) if callee else (m.group(), m.end())
            if end_pos > m.end():
                skip_to = end_pos
            options = _OPTIONS.match(text, end_pos) if callee else None
            ref = codemap.api_ref((callee.group() if callee else "") + arg_text + (options.group() if options else ""))
            if ref[1]:
                out.append((path, ref, bool(callee), m.start()))
    idx.string_calls = out
    return out


def _express_mounts(idx: Index) -> dict[str, list[str]]:
    """Map Express router files to their `app.use("/prefix", router)` mount prefixes, propagated transitively (#140)."""
    direct: dict[str, list[tuple[str, str]]] = {}  # target_file -> [(parent_file, prefix)]
    for path, mod in idx.mods.items():
        if ".use(" not in mod.text and ".use (" not in mod.text:
            continue
        for m in _USE_MOUNT.finditer(mod.text):
            prefix, args = m.group(2), m.group(3)
            targets: list[str] = []
            for rm in _REQUIRE_SPEC.finditer(args):
                if t := idx.resolve(rm.group(2), path)[0]:
                    targets.append(t)
            for ident in re.findall(r"\b([A-Za-z_$][\w$]*)\b", args):
                if (bound := mod.bindings.get(ident)) and (t := idx.resolve(bound[0], path)[0]):
                    targets.append(t)
            for t in dict.fromkeys(targets):
                if t != path:
                    direct.setdefault(t, []).append((path, prefix))
    mounts: dict[str, list[str]] = {}

    def resolve_mounts(target: str, seen: set[str]) -> list[str]:
        if target in mounts:
            return mounts[target]
        if target in seen or target not in direct:
            return []
        seen.add(target)
        out: list[str] = []
        for parent, pref in direct[target]:
            anc = resolve_mounts(parent, seen)
            joined = [f"{a.rstrip('/')}/{pref.lstrip('/')}" if pref != "/" else a for a in anc] if anc else [pref]
            for p in joined:
                if p not in out:
                    out.append(p)
        mounts[target] = out
        return out

    for t in sorted(direct):
        resolve_mounts(t, set())
    return mounts


def _join_mount(prefix: str, route: str) -> str:
    """Join an Express mount prefix (`/api/zones`) onto a router-relative path (`/export`, `/:id`, `/`)."""
    base = prefix.rstrip("/")
    if not route or route == "/":
        return base or "/"
    return f"{base}/{route.lstrip('/')}"


def _endpoint_adapter(idx: Index, files: Iterable[str]) -> tuple[list[Endpoint], list[Spot]]:
    """(the endpoints of each parsed file that is a backend handler, each with the frontend files that call it; a spot
    for each endpoint nothing calls). A handler's endpoints are the code map's backend rows for its file (page `*`),
    else the express-style routes it defines (with any `app.use` mount prefix joined, #140); its callers, the code
    map's frontend calls of the same endpoint (codemap.same_call) and the frontend strings that name its path."""
    served: dict[str, list[tuple[int | None, str, tuple[str, str]]]] = {}
    mapped: list[tuple[str, tuple[str, str]]] = []  # (file, ref) of the code map's frontend calls
    for page, label, value, file, repo in _read_codemap(
        "SELECT page, coalesce(label, ''), coalesce(value, ''), coalesce(file, ''), repo FROM codemap WHERE kind='api'"
    ):
        place = _row_file(repo, file, idx.repos)
        first, second = (label, value) if page == "*" else (value, label)  # where each side writes the endpoint
        ref = codemap.api_ref(first)
        shown, ref = (first, ref) if ref[1] else (second, codemap.api_ref(second))
        if place and place[0] and ref[1]:
            if page == "*":
                served.setdefault(place[0], []).append((place[1], shown.strip(), ref))
            else:
                mapped.append((place[0], ref))
    mounts = _express_mounts(idx)
    endpoints: list[Endpoint] = []
    for f in files:
        if f in served:
            defined = served[f]
        else:
            prefs = mounts.get(f) or [""]
            defined = [
                (
                    idx.mods[f].text.count("\n", 0, m.start()) + 1,
                    f"{m.group(1).upper()} {_join_mount(pref, m.group(3)) if pref else m.group(3)}",
                    ("", ""),
                )
                for m in _ROUTE_DEF.finditer(idx.mods[f].text)
                for pref in prefs
            ]
        for line, shown, ref in defined:
            endpoints.append(Endpoint(f, line, shown, ref if ref[1] else codemap.api_ref(shown), []))
    if not endpoints:
        return [], []
    handlers = {e.file for e in endpoints}
    # a string outside a call ('/zones' a router's path, a URL constant) counts only with the endpoint's whole path
    calls = [(f, ref, True) for f, ref in mapped if f in idx.mods] + _string_calls(idx)
    spots = []
    endpoints.sort(key=lambda e: (idx.show(e.file), e.line or 0, e.shown))
    for e in endpoints:
        e.callers = sorted(
            {
                f
                for f, ref, call in calls
                if f not in handlers and codemap.same_call(e.ref, ref) and (call or ref[1] == e.ref[1])
            },
            key=idx.show,
        )
        if e.callers:
            continue
        why = (
            "neither a frontend call in the code map nor a frontend string in the --repo folders names it"
            if mapped
            else "no frontend string in the --repo folders names its path, and the code map has no frontend calls "
            "(/qa-sdet:qa-init maps them)"
        )
        where = f"{idx.show(e.file)}:{e.line}" if e.line else idx.show(e.file)
        text = f"{where} serves {e.shown}, but {why}: the walk can't reach the pages that call it"
        spots.append(Spot("endpoint", e.file, e.line, text, {"endpoint": e.shown}))
    return endpoints, spots


def _root_fields_and_spreads(body: str, at: int) -> tuple[set[str], set[str]]:
    """(root fields selected directly, root fragment spreads `...Frag`) of the operation/fragment block starting at `at`."""
    i = body.find("{", at)
    depth, paren, fields, spreads = 0, 0, set(), set()
    while 0 <= i < len(body):
        c = body[i]
        if c in "{}":
            depth += 1 if c == "{" else -1
            if depth == 0:
                break
        elif c in "()":
            paren += 1 if c == "(" else -1
        elif depth == 1 and not paren and (m := re.match(r"[A-Za-z_]\w*", body[i:])):
            if re.search(r"\.\.\.\s*$", body[:i]):
                if m.group() != "on":
                    spreads.add(m.group())
            elif not re.search(r"\bon\s*$", body[:i]) and not body[i + len(m.group()) :].lstrip().startswith(":"):
                fields.add(m.group())
            i += len(m.group())
            continue
        i += 1
    return fields, spreads


def _operations_with_spreads(idx: Index) -> tuple[Operations, list[tuple[str, str, str]]]:
    """(Operations, unresolved root fragment spreads [(file, op_name, fragment_name)]) across all frontend gql literals,
    .graphql documents, codegen exports, and code map rows. Expands root `fragment X on Query|Mutation|Subscription`
    definitions when present and reports any remaining unresolved root spreads so callers are never silently missed (#140)."""
    ops: Operations = {}
    op_spreads: list[tuple[str, str, set[str]]] = []  # (op_name, file, spreads)
    frags: dict[str, tuple[set[str], set[str]]] = {}  # frag_name -> (fields, nested_spreads)

    def add(body: str, files: Iterable[str]) -> None:
        file_list = list(files)
        for fm in _GQL_FRAG.finditer(body):
            ff, fs = _root_fields_and_spreads(body, fm.end())
            cur_f, cur_s = frags.setdefault(fm.group(1), (set(), set()))
            cur_f |= ff
            cur_s |= fs
        for o in _GQL_OP.finditer(body):
            fields, callers = ops.setdefault(o.group(2), (set(), set()))
            of, osp = _root_fields_and_spreads(body, o.end())
            fields |= of
            callers |= set(file_list)
            if osp:
                for f in file_list:
                    op_spreads.append((o.group(2), f, osp))

    for path in sorted(idx.mods):
        if _server(idx, path):
            continue
        text = idx.mods[path].text
        for m in _GQL_TAG.finditer(text):
            add(_strip_graphql(m.group(1)), [path])
        for m in _CODEGEN.finditer(text):
            ops.setdefault(m.group(1) or m.group(2), (set(), set()))[1].add(path)
    importers: dict[str, set[str]] = {}  # each relative import's path: a document's importers are looked up in it
    for mod in idx.mods.values():
        for e in mod.edges:
            if e.spec.startswith("."):
                importers.setdefault(os.path.normpath(os.path.join(os.path.dirname(e.importer), e.spec)), set()).add(
                    e.importer
                )
    for path in idx.graphql:
        if os.path.getsize(path) <= source_files.MAX_FILE_BYTES:
            add(_strip_graphql(Path(path).read_text(encoding="utf-8", errors="replace")), importers.get(path, ()))
    for value, label, file, repo in _read_codemap(
        "SELECT coalesce(value, ''), coalesce(label, ''), coalesce(file, ''), repo FROM codemap "
        "WHERE kind='api' AND page!='*' AND (value LIKE '%/graphql#%' OR label LIKE '%/graphql#%')"
    ):
        place = _row_file(repo, file, idx.repos)
        op = re.search(r"/graphql#(\w+)", f"{value} {label}")
        if place and place[0] in idx.mods and op:
            ops.setdefault(op.group(1), (set(), set()))[1].add(place[0])

    def expand(frag: str, seen: set[str]) -> tuple[set[str], set[str]]:
        if frag in seen:
            return set(), set()
        if frag not in frags:
            return set(), {frag}
        seen.add(frag)
        ff, fs = frags[frag]
        out_f, missing = set(ff), set()
        for sub in fs:
            sf, sm = expand(sub, seen)
            out_f |= sf
            missing |= sm
        return out_f, missing

    unresolved_spreads: list[tuple[str, str, str]] = []
    seen_gap: set[tuple[str, str, str]] = set()
    for op_name, f, spreads in op_spreads:
        for sp in sorted(spreads):
            ef, missing = expand(sp, set())
            if op_name in ops:
                ops[op_name][0].update(ef)
            for mf in sorted(missing):
                key = (f, op_name, mf)
                if key not in seen_gap:
                    seen_gap.add(key)
                    unresolved_spreads.append(key)
    return ops, unresolved_spreads


def _operations(idx: Index) -> Operations:
    """{operation name: (the root fields it selects, the frontend files that hold or call it)}: gql literals, codegen
    exports (`use<Op>Query`, `<Op>Document`), the importers of a .graphql file, the code map's `POST /graphql#<Op>`."""
    return _operations_with_spreads(idx)[0]


def _document_adapter(path: str, ops: Operations) -> set[str]:
    """The frontend files that hold or call the operations a .graphql document defines (_operations: its importers,
    codegen exports, gql literals and code map rows naming them); none for a schema or fragments alone."""
    # shortcut: a document imported through a path alias, not a relative path, is not counted as imported (_operations);
    # its change is then a gap unless another caller names the operation. Upgrade if real tickets show such gaps.
    try:
        if os.path.getsize(path) > source_files.MAX_FILE_BYTES:
            return set()
        text = _strip_graphql(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return set()
    return {f for o in _GQL_OP.finditer(text) if o.group(2) in ops for f in ops[o.group(2)][1]}


def _strip_graphql(text: str) -> str:
    return re.sub(r"#[^\n]*", "", text)  # a GraphQL comment


def _operation_adapter(
    idx: Index, files: Iterable[str], operations: Callable[[], tuple[Operations, list[tuple[str, str, str]]]]
) -> tuple[list[Endpoint], list[Spot]]:
    """(the operations each backend resolver serves, discovery gaps for any unresolved root GraphQL fragment spreads).
    A file named like a secret (source_files.classes) is never read, as one too large: a changed one stays a
    `change-not-read` gap."""
    out: list[Endpoint] = []
    spots: list[Spot] = []
    saw_resolver = False
    for f in sorted(files, key=idx.show):
        if source_files.classes(f, among={"secret"}):
            continue
        try:
            if os.path.getsize(f) > source_files.MAX_FILE_BYTES:
                continue
            text = Path(f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not _GQL_SERVER.search(text):
            continue
        saw_resolver = True
        names = {a or b for a, b in _GQL_NAME.findall(text)}
        for m in _PUBLIC_METHOD.findall(text):
            names |= {m, re.sub(r"Async$", "", m), re.sub(r"^Get(?=[A-Z])|Async$", "", m)}
        served = {n.lower() for n in names}
        ops, _ = operations()
        for op, (fields, callers) in sorted(ops.items()):
            if callers and (op.lower() in served or {x.lower() for x in fields} & served):
                out.append(
                    Endpoint(
                        f, None, f"POST /graphql#{op}", ("POST", f"graphql#{op.lower()}"), sorted(callers, key=idx.show)
                    )
                )
    if saw_resolver:
        _, spreads = operations()
        for src, op_name, frag in spreads:
            spots.append(
                Spot(
                    "graphql-fragment",
                    src,
                    None,
                    f"{idx.show(src)} selects root fields in `{op_name}` via unresolved fragment `...{frag}`: "
                    "check whether it reads a changed resolver field",
                    {"operation": op_name, "fragment": frag},
                )
            )
    return out, spots


def _section_routes() -> list[str]:
    """The sections memory knows: its pages' and the code map's `#/section/` routes."""
    rows = _read_codemap(
        "SELECT route FROM pages WHERE route LIKE '%#/section/%' UNION SELECT page FROM codemap WHERE page LIKE '%#/section/%'"
    )  # core.SECTION_SEGMENT, spelled out: a query is a literal
    return sorted({str(r[0]) for r in rows if f"#/{core.SECTION_SEGMENT}/" in str(r[0])})


def _dispatched(idx: Index, dispatcher: str, picked: str) -> list[str]:
    """The tree titles under which `dispatcher` picks the component `picked` defines, as written (`Entry/Exit` whole)."""
    mod = idx.mods.get(dispatcher)
    keys: list[str] = []
    for m in _DISPATCH.finditer(mod.text if mod else ""):
        bound = mod.bindings.get(m.group(3)) if mod else None
        if bound and idx.resolve(bound[0], dispatcher)[0] == picked and m.group(2) not in keys:
            keys.append(m.group(2))
    return keys


def _section_of(host: str, key: str, sections: Sequence[str]) -> list[str]:
    """The section routes of `host` whose title path ends with the title `key`, whole (never split at its own slash):
    as a section route spells it (core.section_title: `%2f` for the slash), else as one written without the escape;
    else the host itself."""
    mine = [r for r in sections if r.startswith(f"{host}#/{core.SECTION_SEGMENT}/")]
    for tail in dict.fromkeys(("/" + core.section_title(key.strip()), "/" + "-".join(key.lower().split()))):
        if hits := [r for r in mine if r.endswith(tail)]:
            return hits
    return [host]


def _sections(idx: Index, host: str, chains: Sequence[Sequence[str]], sections: Sequence[str]) -> list[tuple[str, str]]:
    """[(route, title)] of the section a chain into a sectionHosts host page passes a dispatcher for, nearest the page
    first; [] when none does."""
    for chain in chains:
        for i in range(len(chain) - 1, 0, -1):
            if keys := _dispatched(idx, chain[i], chain[i - 1]):
                return [(route, key) for key in keys for route in _section_of(host, key, sections)]
    return []


def _names(idx: Index, files: Iterable[str]) -> str:
    return _listed(idx.show(f) for f in files)


def _listed(names: Iterable[str]) -> str:
    """Files as a gap's text names them: SHOWN of them in order, then "and N more"."""
    shown = sorted(names)
    more = f" and {len(shown) - SHOWN} more" if len(shown) > SHOWN else ""
    return ", ".join(shown[:SHOWN]) + more


def _stem(path: str) -> str:
    """'TimingBadge' of '.../TimingBadge.jsx' or './TimingBadge'; 'components' of '.../components/index.js'."""
    parts = [p for p in path.replace(os.sep, "/").split("/") if p not in ("", ".", "..")]
    stem = os.path.splitext(parts[-1])[0] if parts else ""
    return parts[-2] if stem == "index" and len(parts) > 1 else stem


def _may_load(idx: Index, importer: str, pattern: str, reached: Iterable[str]) -> list[str]:
    """The reached files a dynamic import's pattern (`*` where the name is built at run time) may load."""
    if pattern.startswith(("./", "../")):
        glob = os.path.normpath(os.path.join(os.path.dirname(importer), pattern))
        fits = lambda f: fnmatch.fnmatchcase(f, glob) or fnmatch.fnmatchcase(os.path.splitext(f)[0], glob)
    else:
        last = pattern.rsplit("/", 1)[-1] or "*"
        fits = lambda f: fnmatch.fnmatchcase(os.path.basename(f), last) or fnmatch.fnmatchcase(_stem(f), last)
    return sorted(f for f in reached if fits(f))


def _gaps(idx: Index, reached: set[str]) -> list[Spot]:
    """The dynamic imports a reached file may be loaded by (their name built at run time), and the imports through an
    alias the walk can't resolve that may name one."""
    spots, stems = [], {}
    for f in reached:
        stems.setdefault(_stem(f), []).append(f)
    for path in sorted(idx.mods):
        mod = idx.mods[path]
        for line, shown in mod.dynamic:
            pattern = re.sub(r"\$\{[^}]*\}", "*", shown[1:-1]) if shown.startswith("`") else "*"
            if pattern == "*" and (concat := re.match(r"(['\"])([^'\"]*)\1\s*\+", shown)):
                pattern = concat.group(2) + "*"
            hits = _may_load(idx, path, pattern, reached)
            if hits:
                text = (
                    f"{idx.show(path)}:{line} loads a module whose name is built at run time ({shown}): the walk "
                    f"can't tell whether it loads {_names(idx, hits)}"
                )
                spots.append(Spot("dynamic-import", path, line, text, {"spec": shown, "may_load": hits}))
        for e in mod.edges:
            hits = sorted(stems.get(_stem(e.spec), ())) if e.status == "alias" else []
            if hits:
                text = (
                    f"{idx.show(path)}:{e.line} imports '{e.spec}' through an alias the walk can't resolve: it may "
                    f"be {_names(idx, hits)}"
                )
                spots.append(Spot("alias", path, e.line, text, {"spec": e.spec, "may_load": hits}))
    return spots


def _shells(idx: Index, routers: set[str], route_files: set[str]) -> set[str]:
    """The app shell: each entry file (nothing imports it) whose imports lead to a router. The routes render inside it,
    so the climb ends there, and reaching it is no gap."""
    imported = {e.target for m in idx.mods.values() for e in m.edges if e.target and e.target != m.path}
    out = set()
    for root in sorted(set(idx.mods) - imported - route_files - routers):
        todo, seen = [root], {root}
        while todo:
            here = todo.pop()
            if here in routers:
                out.add(root)
                break
            nxt = {e.target for e in idx.mods[here].edges if e.target} - seen
            seen |= nxt
            todo += sorted(nxt)
    return out


def _app_of(idx: Index, path: str) -> str:
    """The app a file belongs to: the nearest folder above it with a package.json, else its --repo folder."""
    here, top = os.path.dirname(path), idx._repo_of(path) if idx.inside(path) else ""
    while here and here not in idx.packages and here != top and os.path.dirname(here) != here:
        here = os.path.dirname(here)
    return here


def _uncommitted_backend(idx: Index, files: Sequence[str], after: Crossing) -> tuple[Crossing, list[Spot]]:
    """(the crossing from the uncommitted backend source `files`, continuing `after`; the `change-not-read` gap of the
    ones it does not cross from), as a ticket's committed backend source is read."""
    crossed = cross(idx, files, after)
    names = sorted(idx.show(f) for f in files if f not in crossed.accounted)
    if not names:
        return crossed, []
    n = len(names)
    text = (
        f"{n} backend source file{'' if n == 1 else 's'} changed and not committed {'is one' if n == 1 else 'are ones'}"
        f" the walk does not read ({_listed(names)}): the pages {'it affects' if n == 1 else 'they affect'} are not "
        "searched"
    )
    return crossed, [Spot("change-not-read", "--dirty", None, text, {"files": names})]


def _route_entries(
    idx: Index,
    route_files: dict[str, list[tuple[str, str]]],
    files: Iterable[str],
    climb: tuple[dict, dict[str, list[str]]],
    hosts: Collection[str],
    sections: Sequence[str],
) -> list[JsonObj]:
    """The output entry of each route the climb (its taint and the files that led into each stop) reached in the route
    `files`: its route, component, file and chain, each other chain into it (`chains`), and on a sectionHosts host the
    section a chain passes a dispatcher for (`section_key`)."""
    taint, into = climb
    out: list[JsonObj] = []
    for f in sorted(files):
        ways = _chains(taint, into, f)
        chains = [[idx.show(x) for x in c] for c in ways]
        extra = {"chains": chains} if len(chains) > 1 else {}
        for r, c in route_files[f]:
            entry = {"route": r, "component": c, "file": idx.show(f), "chain": chains[0]}
            picked = _sections(idx, r, ways, sections) if r in hosts else []
            out += [entry | {"route": route, "section_key": key} | extra for route, key in picked]
            out += [] if picked else [entry | extra]
    return out


def _shown_spots(idx: Index, spots: Iterable[Spot]) -> list[JsonObj]:
    """The discovery gaps as the output lists them, each file as idx.show names it, in order."""
    shown = lambda f: idx.show(f) if f in idx.mods or (os.path.isabs(f) and idx.inside(f)) else f
    out = [
        {"kind": s.kind, "file": shown(s.file)}
        | ({"line": s.line} if s.line else {})
        | {k: [idx.show(x) for x in v] if k == "may_load" else v for k, v in s.extra.items()}
        | {"text": s.text}
        for s in spots
    ]
    return sorted(out, key=lambda u: (u["file"], u.get("line") or 0, u["kind"], u["text"]))


def _heads(repos: Sequence[str]) -> dict[str, str]:
    """{repo: its HEAD} of the folders read, from .git on disk."""
    from . import trace_memory

    return {r: m["head"] for r, m in trace_memory.live_repo_meta(repos).items() if m.get("head")}


def _add_shown_at(entries: Iterable[JsonObj], shown_at: dict[str, list[str]]) -> None:
    """Each route entry's `shown_at`: the shell routes the app shows it at (_shown_at), when it has any."""
    for entry in entries:
        if shells_of := shown_at.get(core.norm_route(entry["route"])):
            entry["shown_at"] = list(shells_of)


def find(given: Sequence[str], change: ticket_change.TicketChange, dirty: bool = False) -> JsonObj:
    """`consumers`: the walk from the seeds (files and identifiers, the files a ticket's commits changed, and with
    `dirty` the uncommitted ones) over the change's folders (real paths: the --repo folders, then the sibling repos that
    joined them), as JSON: `routes` (each reached route with its component, file and chain, and `shown_at` when the app
    shell shows it at routes of its own), `shells`, `endpoints` (each endpoint a seed or reached handler serves, with
    its frontend `callers`), `unresolved` (the discovery gaps, each with a one-line `text`), `seeds`, `routers` and,
    with a ticket, `ticket` (its commits and Jira's pull request count) and `siblings`. Same seeds, same source: same
    output."""
    idx = Index(change.folders)
    ticket = change.key
    route_files, routers, spots = routes(idx)
    shells = _shells(idx, set(routers), set(route_files))
    seeds, listed, seed_spots, crossed = _seeds(idx, given)
    origin: JsonObj = {}
    if ticket:
        from_commits, origin, gap, crossed = _origin(idx, change, crossed)
        for f, keys in from_commits.items():
            seeds.setdefault(f, set()).update(keys)
        seed_spots += gap
    if dirty or (ticket and not change.commits):  # never seeded unasked: a dirty tree is no ticket's change
        files = {
            f: n
            for f, n in change.uncommitted.items()
            if idx.inside(f) and (_read_as(n) == "walked" or _backend_change(n))
        }
        names = sorted(idx.show(f) for f in files)
        if dirty:
            for f in files:
                seeds.setdefault(f, set()).update({ALL} if f in idx.mods else set())
            seeds = {f: k for f, k in seeds.items() if k}
            listed.append({"seed": "--dirty", "files": names})
            crossed, gap = _uncommitted_backend(idx, [f for f, n in files.items() if _read_as(n) == "backend"], crossed)
            seed_spots += gap
        elif files:
            text = (
                f"no commit on HEAD names {ticket}, but {len(names)} source file{'s' if len(names) != 1 else ''} "
                f"{'are' if len(names) != 1 else 'is'} changed and not committed ({_listed(names)}): not walked; "
                "--dirty walks them"
            )
            seed_spots.append(Spot("dirty-tree", ticket, None, text, {"files": names}))
    served = cross(idx, seeds)  # the seeds that are handlers, by their endpoints
    endpoints = [*served.endpoints, *crossed.endpoints]  # then the operations the seeds and the change crossed to
    endpoint_spots = [*served.uncalled_endpoints, *crossed.uncalled_endpoints]
    handlers = {e.file for e in endpoints}
    stops = set(route_files) | shells
    via: dict[str, str] = {}
    up: dict = {}  # how a service seed reached each handler it crossed through: the chain starts at the service
    mapped = _mapped_handlers(idx)  # a NestJS-style handler no express route shows: the code map's backend rows
    while True:
        for e in endpoints:
            via |= {c: e.file for c in e.callers if c not in via}
        taint, climbed, into = walk(idx, {f: k for f, k in seeds.items() if f not in handlers}, stops | handlers, via)
        for f in handlers & set(up):  # walk() starts a crossed handler fresh: put back the climb that reached it
            taint[f] = up[f]
        # a handler the climb reached (a service's `require`): it crosses its endpoints too, never climbs on
        more = sorted((f for f in taint if f not in handlers and (_server(idx, f) or f in mapped)), key=idx.show)
        found = cross(idx, more)
        if not found.endpoints:
            break
        up |= {f: taint[f] for f in {e.file for e in found.endpoints}}
        up |= {f: t for f, t in taint.items() if f not in up and f not in via}
        endpoints += found.endpoints
        endpoint_spots += found.uncalled_endpoints
        handlers |= {e.file for e in found.endpoints}
    for f, t in up.items():
        taint.setdefault(f, t)
    reached = set(taint)
    spots += seed_spots + endpoint_spots + _gaps(idx, reached - handlers)
    spots = [s for s in spots if s.kind != "custom-router" or s.file in reached]  # only a chooser the change reaches
    apps = {_app_of(idx, f) for f in reached}  # a route another app of a monorepo names is no gap of this change
    spots = [s for s in spots if s.kind != "route-component" or _app_of(idx, s.file) in apps]
    hosts, sections = core.section_hosts(), _section_routes()
    out_routes = _route_entries(idx, route_files, reached & set(route_files), (taint, into), hosts, sections)
    for f in sorted(reached - set(route_files) - shells - climbed - handlers):
        chain = _chain(taint, f)
        titles = _dispatched(idx, f, chain[-2]) if len(hosts) == 1 and len(chain) > 1 else []
        if titles:  # a dispatcher of the one sectionHosts page no route file imports: that page's section
            (host,) = hosts
            out_routes += [
                {"route": route, "component": key, "file": idx.show(f), "chain": [idx.show(x) for x in chain]}
                | {"section_key": key}
                for key in titles
                for route in _section_of(host, key, sections)
            ]
            continue
        text = (
            f"{idx.show(f)} is reached from {idx.show(chain[0])}, but no route file imports it"
            if len(chain) > 1
            else f"{idx.show(f)}: no route file imports it"
        )
        spots.append(Spot("no-route", f, None, text, {"chain": [idx.show(x) for x in chain]}))
    unresolved = _shown_spots(idx, spots)
    heads = _heads(change.folders)
    sib = change.siblings
    _add_shown_at(out_routes, _shown_at())
    return (
        {
            "repos": list(change.folders),
            "repo_heads": heads,
            "seeds": listed,
            "routers": [idx.show(r) for r in routers],
            "routes": sorted(out_routes, key=lambda r: (r["route"], r["file"], r["component"])),
            "shells": [
                {"file": idx.show(f), "chain": [idx.show(x) for x in _chain(taint, f)]}
                for f in sorted(reached & shells)
            ],
            "endpoints": [
                {"endpoint": e.shown, "file": idx.show(e.file)}
                | ({"line": e.line} if e.line else {})
                | {"callers": [idx.show(c) for c in e.callers]}
                for e in endpoints
            ],
            "unresolved": unresolved,
        }
        | ({"ticket": origin} if ticket else {})
        | ({"siblings": ticket_change.sibling_block(sib)} if sib and (sib.repos or sib.more) else {})
    )


# ---------- the route walk (`--route`) ----------
# From one page down to the modules it imports, then up to every other page that imports one of them or runs one of
# its GraphQL operations or REST calls (ADR 0014, amended 2026-12-06). A module more of the app's routes reach than
# the hub threshold (a root store, a primitive library: brain #96, #97) is a hub: neither walk goes through it, and
# the output names it. Structural only: no store, library or folder name is known to it.
HUB_FLOOR = 8  # a hub reaches more routes than this, whatever the app's size
HUB_SHARE = 0.5  # ... and more than this share of the routes of the apps that reach it
_GRAPHQL_PATH = re.compile(r"(?:^|/)graphql(?:#|$)")  # the one GraphQL endpoint: its operations are matched instead


@core.record
class Descent:
    """What a walk down from some files reached."""

    used: dict[str, set[str]]  # each module reached -> the names of it used (ALL: every one)
    parent: dict[str, str | None]  # each module reached -> the module whose import reached it first (None: a start)
    barrels: set[str]  # the barrels a name passed through on its way to the module that defines it
    hubs: set[str]  # the hubs met: a module not gone into, a barrel a name passed through


@core.record
class RouteGraph:
    """Which routes reach each module, and the hubs among them."""

    route_files: dict[str, list[tuple[str, str]]]  # route file -> [(route, component)] (routes())
    reach: dict[str, set[str]]  # module -> the route files whose walk down reaches it
    app_routes: dict[str, set[str]]  # app folder (_app_of) -> the routes its route files name
    hubs: dict[str, int]  # hub module -> the routes it reaches


@core.record
class Sharing:
    """The GraphQL operations and REST calls a page runs that other pages run too, and the ones too widely run."""

    shared: list[JsonObj]  # shared_operations: each operation, the page's files and the other pages' callers
    callers: set[str]  # the other pages' files that run one: the climb starts there too
    by_route: dict[str, list[str]]  # other route file -> the shared operations it runs
    runs: dict[str, list[str]]  # each of the page's files -> every operation and call it runs
    hubs: list[JsonObj]  # the operations and calls over the hub threshold, as pruned_hubs lists them


def _resolved(idx: Index, target: str, names: tuple[str, ...] | None) -> list[tuple[str, set[str], tuple[str, ...]]]:
    """(file, the names of it used, the barrels passed) of what an import of `names` from `target` uses: the files that
    define each name (Index.origins), or the whole target for a namespace, dynamic or side-effect import, or a name it
    can't trace."""
    if not names:
        return [(target, {ALL}, ())]
    out: list[tuple[str, set[str], tuple[str, ...]]] = []
    for n in names:
        out += [(f, {m}, way) for f, m, way in idx.origins(target, n)] or [(target, {ALL}, ())]
    return out


def _hops(idx: Index, path: str, keys: set[str]) -> list[tuple[str, set[str], tuple[str, ...]]]:
    """What a module's code imports, each `_resolved` (every import: which code uses which is not read), and when every
    export of it is used (`keys` holds ALL), what it re-exports."""
    out: list[tuple[str, set[str], tuple[str, ...]]] = []
    for e in idx.mods[path].edges:
        if not e.target or e.target == path or e.target not in idx.mods:
            continue  # a package, an asset or an import it can't resolve: the walk down ends there
        if not e.pairs:
            out += _resolved(idx, e.target, e.names)
        elif ALL in keys:
            for src, _ in e.pairs:
                out += _resolved(idx, e.target, None if src == ALL else (src,))
    return out


def _descend(idx: Index, starts: Iterable[str], stops: Collection[str], hubs: Collection[str] = ()) -> Descent:
    """The walk down from `starts` along each module's imports, never into `stops` (other route files, the app shell)
    nor a hub; a barrel is passed through by the names imported from it."""
    down = Descent({s: {ALL} for s in starts}, dict.fromkeys(starts), set(), set())
    queue = deque(sorted(down.used, key=idx.show))
    queued = set(queue)
    while queue:
        f = queue.popleft()
        queued.discard(f)
        for g, names, way in _hops(idx, f, down.used[f]):
            down.barrels.update(way)
            down.hubs.update(b for b in way if b in hubs)
            if g in hubs:
                down.hubs.add(g)
            if g in stops or g in hubs:
                continue
            first, have = g not in down.used, down.used.setdefault(g, set())
            if names <= have:
                continue
            news_all = ALL in names and ALL not in have  # its re-exports are used now too
            have |= names
            down.parent.setdefault(g, f)
            if (first or news_all) and g not in queued:
                queue.append(g)
                queued.add(g)
    return down


def _graph(idx: Index, route_files: dict[str, list[tuple[str, str]]], shells: set[str]) -> RouteGraph:
    """The routes each module is reached from, by the walk down from every route file (stopping at the other route
    files and the app shell, where the climb stops), and the hubs: the modules over the threshold (_hub_size)."""
    reach: dict[str, set[str]] = {}
    stops = set(route_files) | shells
    for rf in sorted(route_files):
        down = _descend(idx, [rf], stops - {rf})
        for f in {*down.used, *down.barrels}:
            reach.setdefault(f, set()).add(rf)
    apps: dict[str, set[str]] = {}
    for rf in route_files:
        apps.setdefault(_app_of(idx, rf), set()).add(rf)
    graph = RouteGraph(route_files, reach, apps, {})
    graph.hubs = {f: n for f, rfs in reach.items() if f not in route_files and (n := _hub_size(idx, graph, rfs))}
    return graph


def _hub_size(idx: Index, graph: RouteGraph, rfs: Iterable[str]) -> int:
    """How many distinct route files `rfs` reach when that is more than the hub threshold (HUB_FLOOR, or HUB_SHARE of
    the distinct route files of the apps they belong to: ADR 0014 amended so one generic page serving many routes never
    prunes its own private module as a hub, #141), else 0."""
    rfs = set(rfs) & set(graph.route_files)
    total = sum(len(graph.app_routes.get(a, ())) for a in {_app_of(idx, f) for f in rfs})
    return len(rfs) if len(rfs) > max(HUB_FLOOR, int(HUB_SHARE * total)) else 0


def _param(segment: str) -> bool:
    """A route segment that stands for any word: `:id`, `[id]` (Next.js), `{id}` (OpenAPI-style), `*`."""
    return segment.startswith(":") or segment == "*" or segment[:1] + segment[-1:] in ("[]", "{}")


def _route_match(declared: str, wanted: str) -> int:
    """How closely a declared route names the wanted page: 2 segment for segment, a word by the same word and a
    `:param` by a `:param` (a masked id); 1 when a `:param` of either stands for the other's word; 0 for another
    page."""
    sa, sb = declared.strip("/").split("/"), wanted.strip("/").split("/")
    if sa[-1] == "*" and len(sb) >= len(sa):  # a trailing star stands for the rest of the path
        sb = [*sb[: len(sa) - 1], "/".join(sb[len(sa) - 1 :])]
    if len(sa) != len(sb):
        return 0
    score = 2
    for x, y in zip(sa, sb, strict=True):
        px, py = _param(x), _param(y)
        if x != y and not (px and py):
            if not (px or py):
                return 0
            score = 1
    return score


def _route_entry(
    idx: Index, route: str, route_files: dict[str, list[tuple[str, str]]], shown_at: dict[str, list[str]]
) -> tuple[list[str], list[Spot]]:
    """(the route files of `route`, its spots): a module route's own, a shell route's module page's (shown_at
    inverted), a section's host page's with a `section-host` spot (its section tree is the app's config, which the
    walk does not read), and a `route-entry` spot when no route file names it."""
    target, spots = core.norm_route(route), []
    wanted = {target}
    if section := core.section_of(route):
        wanted = {section.host}
        text = (
            f"{target} is a section of the sectionHosts page {section.host}: the walk starts from the host's page; which "
            "component the section shows is in the app's own section tree, which it does not read: read the host's "
            "section tree and its dispatcher"
        )
        spots.append(Spot("section-host", target, None, text, {"route": target, "host": section.host}))
    module_of = {shell: module for module, shells in shown_at.items() for shell in shells}
    wanted |= {module_of[w] for w in wanted if w in module_of}
    found: set[str] = set()
    for w in wanted:  # the closest route files alone, as a router picks `/zones/new` before `/zones/:id` (found by the
        # code audit: a record page's walk also started from its static sibling's file, which then left `routes`)
        near = {f: max(_route_match(core.norm_route(r), w) for r, _ in es) for f, es in route_files.items() if es}
        found |= {f for f, score in near.items() if score and score == max(near.values())}
    files = sorted(found, key=idx.show)
    if not files:
        text = (
            f"{target}: no route file in the source folders names it, nor the module page of a shell route: the walk "
            "has no page to start from"
        )
        spots.append(Spot("route-entry", target, None, text, {"route": target}))
    return files, spots


def _members(mod: Mod, spec: str) -> set[str]:
    """The names a file reads off its namespace imports of `spec` (`import * as Gql`, then `Gql.useZonesQuery()`)."""
    aliases = [local for local, (s, name) in mod.bindings.items() if s == spec and name == ALL]
    return {m.group(1) for a in aliases for m in re.finditer(rf"(?<![\w$.]){re.escape(a)}\s*\.\s*([\w$]+)", mod.text)}


def _op_users(idx: Index, ops: Operations) -> dict[str, set[str]]:
    """{GraphQL operation: the frontend files that run it}: _operations' callers, with a file that exports its codegen
    hook or document (`use<Op>Query`, `<Op>Document`: a codegen file exports every operation, no page's use of one)
    replaced by the files that import that export; kept when nothing does."""
    codegen: dict[str, str] = {}  # an exported hook or document -> its operation
    exporters: dict[str, set[str]] = {}
    for path, mod in idx.mods.items():
        for m in _CODEGEN.finditer(mod.text):
            op = m.group(1) or m.group(2)
            codegen[re.findall(r"[\w$]+", m.group())[-1]] = op
            exporters.setdefault(op, set()).add(path)
    users = {op: set(callers) - exporters.get(op, set()) for op, (_, callers) in ops.items()}
    for mod in idx.mods.values():
        for e in mod.edges:
            for n in e.names if e.names is not None else _members(mod, e.spec):
                if (op := codegen.get(n)) and e.target and {f for f, _, _ in idx.origins(e.target, n)} & exporters[op]:
                    users.setdefault(op, set()).add(e.importer)
    return {op: files or set(ops[op][1]) for op, files in users.items() if op in ops}


def _rest_calls(idx: Index) -> list[tuple[str, tuple[str, str]]]:
    """(file, (METHOD or '', path)) of each REST call a frontend file makes: a string a call takes first (_string_calls:
    a router's path is no call) and the code map's frontend calls; the GraphQL endpoint is left to its operations."""
    return [(f, ref) for f, ref, _ in _rest_calls_at(idx)]


def _rest_calls_at(idx: Index) -> list[tuple[str, tuple[str, str], int | None]]:
    """_rest_calls with where each string starts in its file (None: a code map row, which names no place in it)."""
    out: list[tuple[str, tuple[str, str], int | None]] = [
        (f, ref, pos) for f, ref, call, pos in _string_calls_at(idx) if call
    ]
    for value, label, file, repo in _read_codemap(
        "SELECT coalesce(value, ''), coalesce(label, ''), coalesce(file, ''), repo FROM codemap "
        "WHERE kind='api' AND page!='*'"
    ):
        place = _row_file(repo, file, idx.repos)
        ref = codemap.api_ref(value) if codemap.api_ref(value)[1] else codemap.api_ref(label)
        if place and place[0] in idx.mods and ref[1]:
            out.append((place[0], ref, None))
    return [(f, ref, pos) for f, ref, pos in out if not _GRAPHQL_PATH.search(ref[1])]


def _sharing(idx: Index, graph: RouteGraph, mine: set[str], entries: set[str]) -> Sharing:
    """The operations and calls the page's files (`mine`: its route files and the modules below them, hubs aside) run,
    matched against every other page of the indexed apps that runs one: a GraphQL operation by its name, a REST call by
    its endpoint (codemap.same_call). One over the hub threshold is listed as a hub, not matched."""
    named = [(f"POST /graphql#{op}", "graphql", users) for op, users in _op_users(idx, _operations(idx)).items()]
    calls = _rest_calls(idx)
    for ref in sorted({ref for f, ref in calls if f in mine}):
        named.append((f"{ref[0]} /{ref[1]}".strip(), "rest", {f for f, r in calls if codemap.same_call(ref, r)}))
    out = Sharing([], set(), {}, {}, [])
    for shown, kind, users in sorted(named, key=lambda x: (x[0], x[1])):
        if not (here := users & mine):
            continue
        for f in here:
            out.runs.setdefault(f, []).append(shown)
        if n := _hub_size(idx, graph, {rf for f in users for rf in graph.reach.get(f, ())}):
            out.hubs.append(
                {"file": shown, "routes_reached": n, "kind": "operation" if kind == "graphql" else "endpoint"}
            )
            continue
        others = {f for f in users - mine if graph.reach.get(f, set()) - entries}
        theirs = {rf for f in others for rf in graph.reach[f]} - entries
        if not theirs:
            continue
        out.shared.append(
            {
                "operation": shown,
                "kind": kind,
                "files": sorted(idx.show(f) for f in here),
                "callers": sorted(idx.show(f) for f in others),
                "routes": sorted({r for rf in theirs for r, _ in graph.route_files[rf]}),
            }
        )
        out.callers |= others
        for rf in theirs:
            out.by_route.setdefault(rf, []).append(shown)
    return out


def _hub_entry(idx: Index, graph: RouteGraph, path: str) -> JsonObj:
    """A hub module as pruned_hubs lists it: `barrel` for one that only re-exports, else `module`."""
    mod = idx.mods[path]
    barrel = not mod.exports and any(e.pairs for e in mod.edges)
    return {"file": idx.show(path), "routes_reached": graph.hubs[path], "kind": "barrel" if barrel else "module"}


def _down_gaps(idx: Index, files: Iterable[str], found: Iterable[Spot]) -> list[Spot]:
    """Where the walk down from the page's files could not follow: a dynamic import whose name is built at run time,
    an import through an alias it can't resolve; one `found` (_gaps: it may load a reached file) names is not again."""
    told = {(s.kind, s.file, s.line) for s in found}
    spots = []
    for f in sorted(files, key=idx.show):
        mod = idx.mods[f]
        for line, shown in mod.dynamic:
            text = (
                f"{idx.show(f)}:{line} loads a module whose name is built at run time ({shown}): the walk down can't "
                "tell which"
            )
            spots.append(Spot("dynamic-import", f, line, text, {"spec": shown}))
        for e in mod.edges:
            if e.status == "alias":
                text = (
                    f"{idx.show(f)}:{e.line} imports '{e.spec}' through an alias the walk can't resolve: not followed"
                )
                spots.append(Spot("alias", f, e.line, text, {"spec": e.spec}))
    return [s for s in spots if (s.kind, s.file, s.line) not in told]


def find_route(route: str, repos: Sequence[str]) -> JsonObj:
    """`consumers --route`: the page's route files (`entry_files`), the modules below them (`components`, each with its
    chain down and the operations it runs), the other pages sharing a component (`routes`, each with its chain up from
    it) or a GraphQL operation or REST call (`shared_operations`; such a page is in `routes` too, with its
    `operations`), the hubs neither walk went through (`pruned_hubs`) and the discovery gaps (`unresolved`), as JSON.
    Same route, same source: same output."""
    idx = Index(repos)
    route_files, routers, spots = routes(idx)
    shells = _shells(idx, set(routers), set(route_files))
    shown_at = _shown_at()
    entry_files, entry_spots = _route_entry(idx, route, route_files, shown_at)
    entries = set(entry_files)
    graph = _graph(idx, route_files, shells)
    down = _descend(idx, entry_files, (set(route_files) - entries) | shells, graph.hubs)
    mine = set(down.used)
    sharing = _sharing(idx, graph, mine, entries)
    seeds = {f: set(keys) for f, keys in down.used.items() if f not in entries}
    for f in sharing.callers:
        seeds.setdefault(f, set()).add(ALL)
    taint, _, into = walk(idx, seeds, set(route_files) | shells, hubs=graph.hubs)
    reached = (set(taint) & set(route_files)) - entries
    hosts, sections = core.section_hosts(), _section_routes()
    out_routes = _route_entries(idx, route_files, reached, (taint, into), hosts, sections)
    for rf in sorted(set(sharing.by_route) - reached):  # a caller the climb could not take up past a hub
        # the ways to the hubs it stopped at that lead on to it: a section dispatcher there names its section
        ways = [[*_chain(taint, h), rf] for h in sorted(taint) if h in graph.hubs and rf in graph.reach.get(h, ())]
        for r, c in route_files[rf]:
            entry: JsonObj = {"route": r, "component": c, "file": idx.show(rf), "chain": []}
            picked = _sections(idx, r, ways[:CHAINS], sections) if r in hosts else []
            out_routes += [entry | {"route": route, "section_key": key} for route, key in picked] or [entry]
    by_file = {idx.show(rf): ops for rf, ops in sharing.by_route.items()}
    for entry in out_routes:
        if ops := by_file.get(entry["file"]):
            entry["operations"] = sorted(ops)
    _add_shown_at(out_routes, shown_at)
    stopped = {f for f in taint if f in graph.hubs and _own(idx, f, taint[f])}
    apps = {_app_of(idx, f) for f in {*taint, *mine}}
    spots = [s for s in spots if s.kind != "custom-router" or s.file in mine or s.file in taint]
    spots = [s for s in spots if s.kind != "route-component" or _app_of(idx, s.file) in apps]
    gaps = _gaps(idx, set(taint) | mine)  # a dynamic import or an alias elsewhere that may load one of them
    spots += entry_spots + gaps + _down_gaps(idx, mine, gaps)
    return {
        "mode": "route",
        "route": core.norm_route(route),
        "repos": list(repos),
        "repo_heads": _heads(repos),
        "entry_files": [idx.show(f) for f in entry_files],
        "components": [_component(idx, down, f, sharing.runs) for f in sorted(mine - entries, key=idx.show)],
        "shared_operations": sharing.shared,
        "routes": sorted(out_routes, key=lambda r: (r["route"], r["file"], r["component"])),
        "pruned_hubs": sorted(
            [*(_hub_entry(idx, graph, f) for f in down.hubs | stopped), *sharing.hubs], key=lambda h: h["file"]
        ),
        "unresolved": _shown_spots(idx, spots),
    }


def _component(idx: Index, down: Descent, path: str, runs: dict[str, list[str]]) -> JsonObj:
    """A module below the page as `components` lists it: its file, its chain down from the page's route file and the
    operations and calls it runs."""
    chain: list[str] = []
    at: str | None = path
    while at is not None:
        chain.append(idx.show(at))
        at = down.parent[at]
    return {"file": idx.show(path), "chain": chain[::-1]} | ({"operations": runs[path]} if path in runs else {})


DOWN_MAX_COMPONENTS = 60
DOWN_MAX_CAP_FIELDS = 30
# the fields that gate by what a target supports or runs come before the many `is...` booleans when the list is cut
_CAP_FIRST_RE = re.compile(r"^(?:supports|can|allow|enable|requires)[A-Z]|version|firmware|software|capabilit", re.I)
_CAP_FIELD_RE = re.compile(
    r"\b((?:is|can|has|supports|allow|enable|requires)[A-Z][A-Za-z0-9]{2,}|"
    r"[A-Za-z0-9_]*(?:[Vv]ersion|[Ff]irmware|[Ss]oftware|[Cc]apabilit\w*))\b"
)
_LOCAL_GATE_PATTERNS = (
    ("storage-cache", re.compile(r"\b(?:localStorage|sessionStorage)\.(?:getItem|setItem)\b")),
    ("subscription", re.compile(r"\b(?:useSubscription|subscribeToMore|WebSocket|EventSource)\b")),
    ("edit-lock", re.compile(r"\b(?:beforeunload|releaseLock|acquireLock|editLock|unlock)\b", re.I)),
    (
        "version-schema",
        re.compile(r"\b(?:firmware\w*|compareVersions?|semver\w*|schema|unsupported version|AtLeast)\b", re.I),
    ),
    ("capability-gate", re.compile(r"\.\s*(?:is|can|has|supports|allow|enable)[A-Z][A-Za-z0-9]{2,}\b")),
)
_COMMON_UI_BOOLS = {
    "version",
    "software",
    "firmware",
    "isloading",
    "iserror",
    "isopen",
    "isvalid",
    "isdirty",
    "isdisabled",
    "isenabled",
    "isselected",
    "isvisible",
    "isafter",
    "isbefore",
    "issame",
    "issameorafter",
    "issameorbefore",
    "isbetween",
    "isequal",
    "isempty",
    "isnull",
    "isnil",
    "isundefined",
    "isarray",
    "isfinite",
    "isinteger",
    "isnan",
    "isnumber",
    "isstring",
    "isboolean",
    "isobject",
    "isdate",
    "isfunction",
    "ismatch",
    "isactive",
    "ischecked",
    "isfocused",
    "ishovered",
    "ispending",
    "issubmitting",
    "issuccess",
    "isready",
    "haserror",
    "hasvalue",
    "hasdata",
    "hasmore",
    "hasnext",
    "hasprev",
    "hasown",
    "hasownproperty",
}


def _down_signals(
    idx: Index,
    mine: set[str],
    ops: Operations,
    op_users: dict[str, set[str]],
    rest_calls: Sequence[tuple[str, tuple[str, str]]],
) -> tuple[dict[str, list[str]], list[str], list[str], list[JsonObj]]:
    """Extract (operations {op: root_fields}, endpoints, capability_fields, local_gates) from a downward subtree."""
    used_ops: dict[str, list[str]] = {}
    cap_fields: set[str] = set()
    for op, callers in sorted(op_users.items()):
        if callers & mine:
            roots = sorted(ops[op][0]) if op in ops else []
            used_ops[op] = roots
    endpoints = sorted({f"{ref[0]} /{ref[1]}".strip() for f, ref in rest_calls if f in mine})
    local_gates: list[JsonObj] = []
    for path in sorted(mine, key=idx.show):
        text = idx.mods[path].text
        sigs = [name for name, rx in _LOCAL_GATE_PATTERNS if rx.search(text)]
        if sigs:
            local_gates.append({"file": idx.show(path), "signals": sigs})
        for m in _CAP_FIELD_RE.finditer(text):
            w = m.group(1)
            # Skip method calls like dayjs().isAfter(x), Object.hasOwnProperty(k): capability fields are properties
            rest = text[m.end() : m.end() + 4].lstrip()
            if rest.startswith("("):
                continue
            if len(w) <= 60 and w.lower() not in _COMMON_UI_BOOLS:
                cap_fields.add(w)
    for path in idx.graphql:
        if any(
            e.spec.startswith(".") and os.path.normpath(os.path.join(os.path.dirname(e.importer), e.spec)) == path
            for f in mine
            for e in idx.mods[f].edges
        ):
            try:
                if os.path.getsize(path) <= source_files.MAX_FILE_BYTES:
                    body = _strip_graphql(Path(path).read_text(encoding="utf-8", errors="replace"))
                    for m in _CAP_FIELD_RE.finditer(body):
                        if m.group(1).lower() not in _COMMON_UI_BOOLS:
                            cap_fields.add(m.group(1))
            except OSError:
                pass
    return used_ops, endpoints, sorted(cap_fields, key=lambda w: (not _CAP_FIRST_RE.search(w), w)), local_gates[:25]


DOWN_MAX_RELATED = 12  # the related pages `consumers --down` lists


def _call_owners(idx: Index) -> Owners:
    """What answers which exports of a file make the call at a position (#191): the top-level declaration around it,
    with every export that reads it in the file (_readers: a helper the file keeps to itself is followed to the exports
    that use it, an `export { a, b }` list and a default read too); an empty set when no export does; None when every
    importer makes it: module code, a Vue or Svelte file, CommonJS, or a declaration a statement with no name reads.
    Each file's statements are read once."""
    read: dict[str, tuple[list[int], list[list]]] = {}  # file -> (its newlines, its top-level statements)
    known: dict[tuple[str, int], set[str] | None] = {}

    def owners(path: str, pos: int) -> set[str] | None:
        mod = idx.mods[path]
        if mod.path.endswith((".vue", ".svelte")) or mod.commonjs:
            return None
        if path not in read:
            read[path] = ([m.start() for m in re.finditer("\n", mod.text)], _chunks(mod.text))
        newlines, chunks = read[path]
        line = bisect.bisect_left(newlines, pos) + 1
        at = bisect.bisect_right([ch[0] for ch in chunks], line) - 1
        if at < 0 or chunks[at][1] < line:
            return None
        if (path, at) not in known:
            first, _, kind, _ = chunks[at]
            private = _TOP_PRIVATE.match(mod.text.split("\n")[first - 1]) if not kind else None
            name = kind if kind not in ("", "import") else private.group(1) if private else ""
            readers = _readers(mod, {name}) if name else None
            known[(path, at)] = None if readers is None else readers & mod.exports
        return known[(path, at)]

    return owners


def _makes(used: set[str], names: set[str] | None) -> bool:
    """Whether code using `used` of a file (ALL: every export) makes a call its exports `names` make (None: any)."""
    return names is None or ALL in used or bool(used & names)


def _related_pages(
    idx: Index,
    graph: RouteGraph,
    shells: set[str],
    mine: dict[str, set[str]],
    own: Sequence[str],
    shared: Sequence[JsonObj],
    owners: Owners,
) -> list[JsonObj]:
    """The other pages that call an endpoint a backend file serves while it uses what this page's backend chain reads
    (`backend.shared`): where the record this page picks is set up, shown or picked too, with no import between the
    pages. A page counts when its own modules use the export that makes the call (a module two pages import is not one
    call: `owners`), by file when the call sits in no export; a call in a module of this page (`mine`: each with the
    names it uses) counts when this page uses none of its exports (#192). This page's own endpoints are left out."""
    own_refs = [codemap.api_ref(e) for e in own]
    calls = []
    for f, ref, call, pos in _string_calls_at(idx):
        if call and not _GRAPHQL_PATH.search(ref[1]):
            names = owners(f, pos)
            if f not in mine or not _makes(mine[f], names):
                calls.append((f, ref, names))
    used: dict[str, dict[str, set[str]]] = {}  # a route file -> what its walk down uses of each module
    rows: dict[tuple[str, str], JsonObj] = {}
    for s in shared:
        for shown in s.get("serves") or []:
            ref = codemap.api_ref(shown)
            if not ref[1] or any(codemap.same_call(ref, o) for o in own_refs):
                continue
            for f, theirs, names in calls:
                if not codemap.same_call(ref, theirs):
                    continue
                for rf in sorted((graph.reach.get(f, set()) | ({f} & set(graph.route_files))) - set(mine)):
                    if rf not in used:
                        used[rf] = _descend(idx, [rf], (set(graph.route_files) - {rf}) | shells, graph.hubs).used
                    if not _makes(used[rf].get(f, set()), names):
                        continue
                    for route, component in graph.route_files[rf]:
                        row = {"route": route, "component": component, "endpoint": shown, "via": s["file"]}
                        row |= {"shares": s["type"], "read_by": s["read_by"]}
                        rows.setdefault((route, shown), row | ({"through": s["through"]} if s.get("through") else {}))
    return sorted(rows.values(), key=lambda r: (r["route"], r["endpoint"]))[:DOWN_MAX_RELATED]


def find_down(
    given: Sequence[str],
    repos: Sequence[str],
    *,
    route: str = "",
    roots: Sequence[str] = (),
) -> JsonObj:
    """`consumers --down`: hub/barrel-pruned downward FE component tree from a route or component seed(s), its direct
    GraphQL operations, REST endpoints, capability/version fields and local gate signals, plus bounded multi-hop
    backend & schema pointers across `roots` (`backend_trace.chase`)."""
    idx = Index(repos)
    route_files, routers, spots = routes(idx)
    shells = _shells(idx, set(routers), set(route_files))
    shown_at = _shown_at()
    entry_spots: list[Spot] = []
    if route:
        entry_files, entry_spots = _route_entry(idx, route, route_files, shown_at)
        starts = entry_files
    else:
        seeds, _, seed_spots, _ = _seeds(idx, given)
        entry_spots = seed_spots
        starts = sorted(seeds, key=idx.show)
    entries = set(starts)
    graph = _graph(idx, route_files, shells)
    down = _descend(idx, starts, (set(route_files) - entries) | shells, graph.hubs)
    mine = set(down.used)
    ops = _operations(idx)
    op_users = _op_users(idx, ops)
    owners = _call_owners(idx)
    rest_calls = [  # the page's own calls: in its modules, made by an export it uses (#192)
        (f, ref)
        for f, ref, pos in _rest_calls_at(idx)
        if f in mine and _makes(down.used[f], None if pos is None else owners(f, pos))
    ]
    used_ops, endpoints, all_caps, local_gates = _down_signals(idx, mine, ops, op_users, rest_calls)
    cap_fields = all_caps[:DOWN_MAX_CAP_FIELDS]
    runs_by_file: dict[str, list[str]] = {}
    for op, callers in op_users.items():
        for f in callers & mine:
            runs_by_file.setdefault(f, []).append(f"POST /graphql#{op}")
    for f, ref in rest_calls:
        if f in mine:
            runs_by_file.setdefault(f, []).append(f"{ref[0]} /{ref[1]}".strip())
    for k in runs_by_file:
        runs_by_file[k] = sorted(set(runs_by_file[k]))

    start_dirs = {os.path.dirname(s) for s in starts}
    ordered = sorted(
        mine - entries,
        key=lambda p: (
            0 if any(p.startswith(d + os.sep) for d in start_dirs if d) else 1,
            len(_component(idx, down, p, runs_by_file)["chain"]),
            idx.show(p),
        ),
    )
    comps = [_component(idx, down, f, runs_by_file) for f in ordered[:DOWN_MAX_COMPONENTS]]
    omitted = max(0, len(ordered) - DOWN_MAX_COMPONENTS)
    gaps = _down_gaps(idx, mine, ())
    # Dedup repeated alias specs across the downward tree so one unmapped package doesn't flood unresolved
    seen_alias: set[str] = set()
    compact_gaps: list[Spot] = []
    for sp in gaps:
        if sp.kind == "alias":
            spec = str(sp.extra.get("spec") or "")
            if spec in seen_alias:
                continue
            seen_alias.add(spec)
        compact_gaps.append(sp)
    spots = entry_spots + compact_gaps[:25]

    backend = backend_trace.chase(
        roots,
        backend_trace.ChaseQuery(
            operations={op: tuple(rfs) for op, rfs in used_ops.items()},
            endpoints=tuple(endpoints),
            capability_fields=tuple(cap_fields),
        ),
        extra_repos=repos,
    )
    related = _related_pages(idx, graph, shells, down.used, endpoints, backend.get("shared") or [], owners)
    return {
        "mode": "down",
        **({"route": core.norm_route(route)} if route else {"seeds": list(given)}),
        "repos": list(repos),
        "repo_heads": _heads(repos),
        "entry_files": [idx.show(f) for f in starts],
        "components": comps,
        **({"omitted_components": omitted} if omitted else {}),
        "operations": used_ops,
        "endpoints": endpoints,
        "capability_fields": cap_fields,
        **({"omitted_capability_fields": len(all_caps) - len(cap_fields)} if len(all_caps) > len(cap_fields) else {}),
        "local_gates": local_gates,
        "pruned_hubs": sorted((_hub_entry(idx, graph, f) for f in down.hubs), key=lambda h: h["file"]),
        **({"related_pages": related} if related else {}),
        "backend": backend,
        "unresolved": _shown_spots(idx, spots),
    }


def route_repos(given: Sequence[str]) -> list[str]:
    """The source folders a --route walk reads, each once by real path: the --repo folders (`given`, real and checked:
    ticket_bundle.explicit_repos), config's sourcePaths and the code map's folders (ticket_bundle.discover_repos'
    sources, no project named), a folder that is gone or never read as source (source_files.repo_forbidden) left out.
    The code map is read read-only: no memory DB is made."""
    mapped: list[str] = []
    try:
        con = core.connect_ro()
    except (sqlite3.Error, OSError):
        con = None
    if con is not None:
        try:
            mapped = [repo for repo, _, _ in codemap.codemap_repos(con)]
        except sqlite3.Error:
            mapped = []
        finally:
            con.close()
    roots = source_files.forbidden_roots()
    out = list(dict.fromkeys(given))
    for p in [*core.strs(core.config(), "sourcePaths"), *mapped]:
        real = os.path.realpath(os.path.expanduser(p))
        if real not in out and os.path.isdir(real) and not source_files.repo_forbidden(real, roots):
            out.append(real)
    return out
