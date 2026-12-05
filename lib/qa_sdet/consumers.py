"""The consumer finder (ADR 0014), `consumers`: from the files and identifiers a change touches, up through their
frontend importers (JS, TS, Vue, Svelte: static imports, literal dynamic imports, re-exports, tsconfig/jsconfig path
aliases, index barrels) to the route files, each reached route with its chain, and every spot the walk could not follow
(a discovery gap). A barrel passes on only the names it re-exports; the climb stops at a file that defines a component
the router names, and at the app shell (an entry file whose imports lead to the router). Backend source crosses to the
frontend files that call it (`cross`, the one crossing): a handler, a seed or one the climb reaches (a service's
importer), by its endpoints; a resolver by its GraphQL operations; a changed .graphql document by its operations'
callers. The climb goes on from them; what a handler calls downward is not followed. Read-only: it reads the
--repo folders and the code map's route and endpoint rows, and with `--ticket` the commits naming the key (`git log`, and
`git rev-parse` for a folder inside a larger repository, whose changed files outside it are named but never read) and,
when none does, Jira's Development field count (an acli view), nothing else; `--save` writes the result to `<run-folder>/.data/consumers.json`."""

from __future__ import annotations

import bisect
import fnmatch
import json
import os
import re
import sqlite3
from collections import deque
from pathlib import Path

from . import codemap, core, run_folder, source_files

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterable, Sequence

    from .contracts import JsonObj

CODE_EXTS = source_files.WALKED_SUFFIXES  # what a module name resolves to: './Badge' is Badge.tsx or Badge/index.ts
ALL = "*"  # a taint key, an edge's names: every export of the file
LAZY = "@lazy"  # a router binding to a lazily imported file: the file is the component
SHOWN = 3  # files a gap's text names before "and N more"
CHAINS = 8  # the chains a route keeps, one per file that leads into it
# the pull request count in Jira's Development field: its summary string (`pullrequest={..., stateCount=2}`), or the
# JSON inside it (`"pullrequest":{"overall":{"count":2, ...`)
_PR_COUNT = re.compile(
    r"\bpullrequest=\{[^{}]*?\bstateCount=(\d+)|\"pullrequest\"\s*:\s*\{\s*\"overall\"\s*:\s*\{[^{}]*?\"count\"\s*:\s*(\d+)"
)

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
_LAZY_CONST = re.compile(
    _NOT_AFTER + r"(?:const|let|var)\s+([\w$]+)\s*=\s*(?:[\w$.]+\s*\(\s*)*" + _RETURNS_IMPORT + r"(['\"])([^'\"\n]+)\2"
)
# a router: a file named for routes, or one that builds a router; its entries, an object's or a <Route>'s
_ROUTER_NAME = re.compile(r"(?i)rout")
_ROUTER_MARK = re.compile(
    r"<Route\b|\bcreate(?:Browser|Hash|Memory|Web|WebHash)?Router\s*\(|\bnew\s+VueRouter\b|"
    r"\bRouterModule\.for(?:Root|Child)\b|\buseRoutes\s*\(|\bRouteObject\b"
)
_OBJ_PATH = re.compile(r"\bpath\s*:\s*(['\"`])([^'\"`\n]*)\1")
_OBJ_LAZY = re.compile(
    r"\b(?:component|Component|loadComponent|lazy|element)\s*:\s*(?:[\w$.]+\s*\(\s*)?"
    + _RETURNS_IMPORT
    + r"(['\"])([^'\"\n]+)\1"
)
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
_JSX_ROUTE_TAG = re.compile(r"<(/)?Route\b")
# a page chooser with no router library: it picks the page itself when the URL changes
_CUSTOM_NAV = re.compile(
    r"""\baddEventListener\s*\(\s*['"](?:hashchange|popstate)['"]|\bon(?:hashchange|popstate)\s*="""
)
_JSX_PATH = re.compile(r"\bpath\s*=\s*\{?\s*(['\"`])([^'\"`\n]*)\1")
_JSX_COMPONENT = re.compile(r"\b(?:component|Component)\s*=\s*\{\s*([A-Za-z_$][\w$.]*)\s*\}")
# the endpoint crossing: an express-style route a handler defines (source_files.EXPRESS_RECEIVERS, as the scanner reads
# them); a frontend string, the call it is the first argument of (`fetch(`, `api.post(`) and that call's options
# (`{ method: 'PUT' }`). Unlike the scanner it needs a route's method and whole path (no `.route(`), and it takes no
# receiver after a dot: a route makes its file a server's, and a client's `this.server.get('/api/x')` is a call
_ROUTE_DEF = re.compile(
    _NOT_AFTER + rf"(?:{source_files.EXPRESS_RECEIVERS})\.(get|post|put|patch|delete)\s*\(\s*(['\"`])(/[^'\"`\n]*)\2"
)
_STRING = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`")
_CALLEE = re.compile(r"[\w$.]+\s*(?:<[^()\n]*?>)?\s*\(\s*$")
_OPTIONS = re.compile(r"\s*(?:,\s*\{(?:[^{}]|\{[^{}]*\})*\}\s*)?\)")


# the GraphQL crossing (one operation a request on one /graphql endpoint: no batching, no persisted-query hashes): an
# operation in a gql`...` literal or a .graphql file, a codegen export naming one, and a backend resolver's signals
_GQL_TAG = re.compile(r"\b(?:gql|graphql)\s*(?:\(\s*)?`([^`]*)`")
_GQL_OP = re.compile(r"\b(query|mutation|subscription)\s+([A-Za-z_]\w*)")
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


@core.record
class KeyCommit:
    """One commit on HEAD whose message names a ticket's key, as one --repo folder's git log reads it."""

    sha: str  # its full id
    subject: str  # its message's first line
    top: str  # the git top-level folder the folder sits in (the folder itself when it is the repository's own)
    prefix: str  # the folder relative to `top`, '/'-ended ('' at the top)
    inside: list[str]  # the files it changed inside the folder, relative to the folder
    outside: list[str]  # the files it changed outside the folder, relative to `top`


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
        binds[m.group(1)] = (m.group(3), LAZY)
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
        self._names: dict[str, set[str] | None] = {}
        self._deps_at: dict[tuple[str, str], set[str]] = {}  # (folder, its repo) -> the packages declared from there up
        for repo in self.repos:
            self._read(repo)
        for mod in self.mods.values():
            for e in mod.edges:
                e.target, e.status = self.resolve(e.spec, e.importer)

    def inside(self, path: str) -> bool:
        real = os.path.realpath(path)
        return any(real == r or real.startswith(r.rstrip(os.sep) + os.sep) for r in self.repos)

    def _read(self, repo: str) -> None:
        for rel in source_files.rel_files(repo):
            path = os.path.normpath(os.path.join(repo, rel))
            name, folder, reads = os.path.basename(rel), os.path.dirname(path), _read_as(rel)
            if reads == "document" and self.inside(path):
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
        """A config's (paths base, paths, baseUrl), through `extends` inside the --repo folders."""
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
        if isinstance(paths, dict):
            clean = {k: [t for t in v if isinstance(t, str)] for k, v in paths.items() if isinstance(v, list)}
            return (base_url or folder, clean, base_url)
        if base:
            return (base[0], base[1], base_url)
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
            data = _json(self.packages[here])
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
                for target in paths[pattern]:
                    hit, _ = self._file(os.path.join(folder, target.replace("*", middle, 1)))
                    if hit:
                        return hit, "file"
                return None, "alias"
            if base_url:
                hit, _ = self._file(os.path.join(base_url, spec))
                if hit:
                    return hit, "file"
        parts = spec.split("/")
        package = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
        return None, "package" if package in self._deps(importer) else "alias"

    def exported(self, path: str) -> set[str] | None:
        """Every name a file exports, through its re-exports; None when it exports through module.exports."""
        if path in self._names:
            return self._names[path] or set()  # a cycle: what is known so far
        self._names[path] = set()
        mod = self.mods[path]
        names, unknown = set(mod.exports), False
        for e in mod.edges:
            for src, dst in e.pairs:
                more = self.exported(e.target) if (src, dst) == (ALL, ALL) and e.target else {dst}
                unknown = unknown or more is None
                names |= (more or set()) - ({"default"} if src == ALL else set())
        found = None if unknown or (not names and mod.commonjs) else names
        self._names[path] = found
        return found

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
                elif e.target and (src, dst) == (ALL, ALL) and name != "default":
                    out += self.origin(e.target, name, seen)
        return sorted(set(out))

    def show(self, path: str) -> str:
        """A file as the output names it: relative to its --repo folder, after that folder's name with several."""
        repo = self._repo_of(path)
        rel = os.path.relpath(path, repo).replace(os.sep, "/")
        return f"{os.path.basename(repo)}/{rel}" if len(self.repos) > 1 else rel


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


def _spans(text: str) -> list[tuple[int, int]]:
    """(open, close) of each balanced {...} in the text, strings skipped; [] when the braces don't balance."""
    out, stack, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while j < len(text) and text[j] != c and not (c != "`" and text[j] == "\n"):
                j += 2 if text[j] == "\\" else 1
            i = j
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
            return c.group(2)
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
        comp = _pick_page(tag[el.end() : _close(tag, el.end())], mod.bindings) if el else c.group(1) if c else None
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


def _components(idx: Index, comp: str, router: str) -> list[str]:
    """The files that define the component a router names: through the router's imports and lazy imports, a file path,
    else every file that defines that name."""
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
            return idx.origin(target, member if name == ALL and member else name)
    name = comp.rsplit(".", 1)[-1]
    return sorted(p for p, m in idx.mods.items() if name in m.defines)


def routes(idx: Index) -> tuple[dict[str, list[tuple[str, str]]], list[str], list[Spot]]:
    """({route file: [(route, component)]}, the router files, the spots no route could be named for)."""
    rows = _codemap_rows(idx.repos)
    routers = {f for _, _, f in rows if f in idx.mods}
    entries: list[tuple[str, str, str]] = [(page, value, file) for page, value, file in rows]
    spots: list[Spot] = []
    for path in sorted(idx.mods):
        mod = idx.mods[path]
        where = os.path.relpath(path, idx._repo_of(path))  # its folders count: routes/main.tsx
        if path in routers or _ROUTER_NAME.search(where) or _ROUTER_MARK.search(mod.text):
            found = _entries(mod)
            if found:
                routers.add(path)
                entries += [(route, comp, path) for route, comp in found]
        if (nav := _CUSTOM_NAV.search(mod.text)) and path not in routers:
            line = mod.text.count("\n", 0, nav.start()) + 1
            text = f"{idx.show(path)}:{line} picks its pages itself when the URL changes: no route is read from it"
            spots.append(Spot("custom-router", path, line, text, {}))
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


def walk(
    idx: Index, seeds: dict[str, set[str]], stops: set[str], via: dict[str, str] | None = None
) -> tuple[dict, set[str], dict[str, list[str]]]:
    """({file: {key: (the file and key it came from) or None for a seed}} of every file reached, the files an importer
    went on from, {stop file: each file that led into it, at most CHAINS, in the order reached}). The climb stops at `stops`: route files and the app shell. `via`: {frontend file: the backend handler
    whose endpoint it calls} (the crossing): the climb starts there too, its chain back through the handler,
    which is never climbed from (its importers are the backend's)."""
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
        if g in stops:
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
            if inside and inside[0] not in idx.mods and _backend_source(idx.show(inside[0])):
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
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)


def _chunks(text: str) -> list[list]:
    """[first line, last line, what] of each top-level statement of a parsed file's text (comments gone, strings kept):
    what it exports (one name, 'default'), 'import', or '' for anything else (module code, a type, an export list, a
    statement whose end can't be told): a change there may reach every export."""
    out: list[list] = []
    depth, quote = 0, ""
    for n, line in enumerate(text.split("\n"), 1):
        top = depth == 0 and not quote
        if top and line[:1].strip() and not line.startswith((")", "]", "}")):
            m = _TOP_EXPORT.match(line)
            kind = "import" if _TOP_IMPORT.match(line) else ""
            if m and m.group(2) not in ("interface", "type") and (m.group(1) or (m.group(2) and m.group(3))):
                kind = "default" if m.group(1) else m.group(3)
            out.append([n, n, kind, bool(m and m.group(2) in ("const", "let", "var"))])
        elif out and line.strip():
            out[-1][1] = n
            if top and not line.lstrip().startswith(_GOES_ON) and not out[-1][0] == n - 1 == 0:
                prev = text.split("\n")[n - 2].rstrip() if n > 1 else ""
                if not prev.endswith(("=", "(", ",", "=>", "?", ":", "&&", "||", "+")):
                    out[-1][2] = ""  # a second statement at the top level: no longer one export's
        i = 0
        while i < len(line):
            c = line[i]
            if quote:
                if c == "\\":
                    i += 1
                elif c == quote:
                    quote = ""
            elif c in "'\"`":
                quote = c
            elif c in "{([":
                depth += 1
            elif c in "})]":
                depth = max(depth - 1, 0)
            elif c == "," and depth == 0 and out and out[-1][3]:
                out[-1][2] = ""  # `export const a = 1, b = 2`: two names
            i += 1
        quote = quote if quote == "`" else ""  # a '...' or "..." string ends with its line
    return out


def _changed_exports(mod: Mod, spans: Sequence[tuple[int, int]]) -> set[str] | None:
    """The names a file exports whose own top-level statements hold every changed line (spans: (first new line,
    count), count 0 a deletion after that line), with every export of the file that names one of them; None when any change may reach every export: module code, a type,
    an import alone, a deletion between statements, a Vue/Svelte or CommonJS file."""
    if mod.path.endswith((".vue", ".svelte")) or mod.commonjs or not spans:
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
            if not kind:
                return None
            names |= set() if kind == "import" else {kind}
    lines = mod.text.split("\n")
    while names and (more := {ch[2] for ch in chunks if ch[2] not in names | {"", "import"} and re.search(
            rf"\b(?:{'|'.join(map(re.escape, names))})\b", "\n".join(lines[ch[0] - 1 : ch[1]]))}):  # fmt: skip
        names |= more  # an export that reads a changed one in its own file changes with it
    return names or None


def _hunks(repo: str, sha: str, prefix: str, rels: Sequence[str]) -> dict[str, list[tuple[int, int]]]:
    """{file relative to the folder: its changed new-side lines (first, count)} of one commit's diff of `rels`; a file
    git gave no plain hunk for (a merge's combined diff, a binary) is not in it."""
    out: dict[str, list[tuple[int, int]]] = {}
    diff = core.git(repo, "show", "--no-show-signature", "--no-renames", "--unified=0", "--format=", sha, "--", *rels)
    for part in (diff or "").split("\n+++ ")[1:]:
        head, _, body = part.partition("\n")
        name = head[2:] if head.startswith("b/") else ""
        if name.startswith(prefix) and (spans := [(int(a), int(b or 1)) for a, b in _HUNK.findall(body)]):
            out[name[len(prefix) :]] = spans
    return out


def _narrowed(idx: Index, repo: str, c: KeyCommit, files: dict[str, str]) -> dict[str, set[str]]:
    """{file: the exports the commit changed} of the commit's files ({file: name in the folder}) still as the commit
    left them (`git diff` against the working tree names none of them), each changing only whole exports."""
    rels = sorted(files.values())
    since = core.git(repo, "diff", "--name-only", "--no-renames", c.sha, "--", *rels)
    if since is None:
        return {}
    moved = {n[len(c.prefix) :] for n in since.split("\n") if n.startswith(c.prefix)}
    still = [r for r in rels if r not in moved]
    hunks = _hunks(repo, c.sha, c.prefix, still) if still else {}  # no path: git would show the whole commit
    out = {}
    for f, rel in files.items():
        if rel in still and rel in hunks and (names := _changed_exports(idx.mods[f], hunks[rel])):
            out[f] = names
    return out


def _key_commits(repo: str, key: str) -> list[KeyCommit] | None:
    """Each commit on HEAD whose message names `key` as a whole word, any case, newest first: one read-only `git log`,
    and for a folder inside a larger repository one `git rev-parse` once a commit names the key; [] outside git, None
    for a git folder whose history git could not read (it failed or timed out)."""
    out = core.git(
        repo,
        "log",
        "--no-show-signature",
        "--fixed-strings",
        "--regexp-ignore-case",
        f"--grep={key}",  # PROJ-7 finds PROJ-70 too: the word check below drops it
        "--name-only",  # every file, named from the top-level: a folder inside a larger repository has files outside
        "--format=%x1e%H%x1f%B%x1f",
        "HEAD",
        "--",
    )
    if out is None and (
        repo in core.GIT_SLOW
        or os.path.exists(os.path.join(repo, ".git"))
        or core.git(repo, "rev-parse", "--git-dir") is not None
    ):
        return None
    word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", re.I)
    found = []
    for part in (out or "").split("\x1e")[1:]:
        sha, _, rest = part.partition("\x1f")
        message, _, names = rest.partition("\x1f")
        if word.search(message):
            found.append((sha, message.strip().split("\n")[0], [n for n in names.split("\n") if n.strip()]))
    if os.path.exists(os.path.join(repo, ".git")):  # the repository's own folder: every file is inside it
        top, prefix = repo, ""
    else:
        top_and_prefix = core.git(repo, "rev-parse", "--show-toplevel", "--show-prefix") if found else None
        top, _, prefix = (top_and_prefix or "").rstrip("\n").partition("\n")
    if not top:
        return []
    return [
        KeyCommit(
            sha=sha,
            subject=subject,
            top=top,
            prefix=prefix,
            inside=[n[len(prefix) :] for n in names if n.startswith(prefix)],
            outside=[n for n in names if not n.startswith(prefix)],
        )
        for sha, subject, names in found
    ]


def _origin(idx: Index, key: str, after: Crossing) -> tuple[dict[str, set[str]], JsonObj, list[Spot], Crossing]:
    """({file: keys} the ticket's commits seed, the `ticket` block of the output, its discovery gap, the crossing from
    the change, continuing `after`, the seeds'): each commit on HEAD in a --repo folder whose message names the key,
    with the files it changed inside them; the ones the walk reads are seeds, the backend source and .graphql documents
    among them cross (`cross`), and the source it neither reads nor crosses from, with the source outside every --repo
    folder (_outside_source), is a `change-not-read` gap."""
    seeds: dict[str, set[str]] = {}
    commits: dict[str, JsonObj] = {}
    unread: dict[str, str] = {}  # file -> its name: the commits' source the walk can't parse
    from_top: dict[str, str] = {}  # file -> its name from its git top-level folder, for a gap with files outside
    outside_files: set[str] = set()  # of the unread, those outside every --repo folder
    frontend = False  # one of them is frontend source (outside the folders): not all are backend
    unknown: list[str] = []  # the --repo folders whose history git could not read
    by_file: dict[str, list[tuple[str, KeyCommit, str]]] = {}  # seed -> each (folder, commit, name) that changed it
    documents = set(idx.graphql)
    changed_documents: dict[str, str] = {}  # each .graphql document the commits change -> its name from its top level
    documents_of: dict[str, set[str]] = {}  # commit -> the documents it changed
    for repo in idx.repos:
        if (found := _key_commits(repo, key)) is None:
            unknown.append(repo)
            continue
        for c in found:
            top_name = os.path.basename(c.top)
            in_repo = {os.path.normpath(os.path.join(repo, r)): r for r in c.inside}
            files = [p for p in in_repo if idx.inside(p)]
            seeds |= {f: {ALL} for f in files if f in idx.mods}
            for f in files:
                if f in documents:
                    changed_documents[f] = f"{top_name}/{c.prefix}{in_repo[f]}"
                    documents_of.setdefault(c.sha, set()).add(f)
            for f in files:
                if f in idx.mods:
                    by_file.setdefault(f, []).append((repo, c, in_repo[f]))
            for f in files:
                if _backend_source(idx.show(f)) or (f not in idx.mods and _outside_source(idx.show(f))):
                    # backend source, or frontend source the walk has no file for (deleted, too large to read)
                    unread[f], from_top[f] = idx.show(f), f"{top_name}/{c.prefix}{in_repo[f]}"
                    frontend = frontend or not _backend_source(idx.show(f))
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
            repo, c, rel = made[0]
            per_commit.setdefault((repo, c.sha), {})[f] = rel
    commit_of = {(repo, c.sha): c for made in by_file.values() for repo, c, _ in made}
    for (repo, sha), named in per_commit.items():
        if own := {f: r for f, r in named.items() if f not in calling}:
            changed |= _narrowed(idx, repo, commit_of[(repo, sha)], own)
    seeds |= changed
    # what it neither reads nor crossed from (a resolver it read for its GraphQL: the pages its operations reach are
    # walked): the change it does not read
    not_read = {f: name for f, name in unread.items() if f not in crossed.accounted}
    frontend = frontend and any(not _backend_source(n) for n in not_read.values())
    # a commit names it: the change is local, Jira is not asked; nor when a history is unread (its commits are unknown)
    prs = None if commits or unknown else pull_requests(key)
    spots = [
        Spot(
            "history-not-read",
            key,
            None,
            f"git could not read the history of {os.path.basename(repo)} (it failed or timed out): {key}'s commits "
            "there are not searched",
            {},
        )
        for repo in unknown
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


def _outside_source(rel: str) -> bool:
    """A changed file outside every --repo folder that a page may show the effect of: backend source, or frontend
    source the walk would read if given its folder, not in a folder scan skips (dist, vendor) nor generated."""
    read = _read_as(rel)
    return read == "backend" or (
        read == "walked" and not source_files.skipped(rel) and not source_files.classes(rel, among={"generated"})
    )


def pull_requests(key: str) -> int | None:
    """The pull requests Jira's Development field counts for `key`, from one read-only `acli jira workitem view` of
    every field (the field's id differs per site: the custom field shaped like its summary is read); None with no acli,
    a failed view or no Development field. acli has no dev-status command: the count is all Jira gives."""
    from . import jira

    acli = jira.acli_path()
    data, _ = jira.view_workitem(acli, key, "*all") if acli else (None, None)
    fields = data.get("fields") if isinstance(data, dict) else None
    counts = [
        int(a or b)
        for name, value in (fields.items() if isinstance(fields, dict) else ())
        if name.startswith("customfield_") and isinstance(value, str) and value.startswith("{")
        for a, b in _PR_COUNT.findall(value)
    ]
    return max(counts) if counts else None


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
    kept: list[Operations] = []

    def ops() -> Operations:  # the frontend's operations, read once and only when an adapter needs them
        if not kept:
            kept.append(_operations(idx))
        return kept[0]

    endpoints, uncalled = _endpoint_adapter(idx, [f for f in todo if f in idx.mods])
    backend = [f for f in todo if f not in idx.mods and f not in documents and _backend_source(idx.show(f))]
    served = _operation_adapter(idx, backend, ops)
    changed = [f for f in todo if f in documents]
    whole = {d: callers for d in changed if (callers := _document_adapter(d, ops()))}
    return Crossing(
        [*prior.endpoints, *endpoints, *served],
        [*prior.uncalled_endpoints, *uncalled],
        [*prior.uncalled_documents, *(d for d in changed if d not in whole)],
        prior.accounted | {e.file for e in [*endpoints, *served]} | set(whole),
        prior.whole | whole,
    )


def _server(idx: Index, path: str) -> bool:
    """A backend file, never a frontend caller: on a server path (source_files.classes, the --repo folder's own name a
    segment of it, as the scanner reads it), or one that defines routes."""
    repo = idx._repo_of(path)
    rel = os.path.relpath(path, repo).replace(os.sep, "/")
    return bool(
        source_files.classes(rel, os.path.basename(repo), among={"server-path"})
        or _ROUTE_DEF.search(idx.mods[path].text)
    )


def _string_calls(idx: Index) -> list[tuple[str, tuple[str, str], bool]]:
    """(file, (METHOD or '', path), whether it is a call's first argument) of each frontend string that names a URL path
    ('/api/zones', `${BASE}/zones/${id}`), read with the call it is the first argument of (fetch's default GET,
    `api.post(`, `{ method: 'PUT' }`); a string with no slash (`request('zones')`) names no path."""
    out = []
    for path in sorted(idx.mods):
        if _server(idx, path):
            continue
        text = idx.mods[path].text
        for m in _STRING.finditer(text):
            if "/" not in m.group():
                continue
            callee = _CALLEE.search(text, text.rfind("\n", 0, m.start()) + 1, m.start())
            options = _OPTIONS.match(text, m.end()) if callee else None
            ref = codemap.api_ref((callee.group() if callee else "") + m.group() + (options.group() if options else ""))
            if ref[1]:
                out.append((path, ref, bool(callee)))
    return out


def _endpoint_adapter(idx: Index, files: Iterable[str]) -> tuple[list[Endpoint], list[Spot]]:
    """(the endpoints of each parsed file that is a backend handler, each with the frontend files that call it; a spot
    for each endpoint nothing calls). A handler's endpoints are the code map's backend rows for its file (page `*`),
    else the express-style routes it defines; its callers, the code map's frontend calls of the same endpoint
    (codemap.same_call) and the frontend strings that name its path."""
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
    endpoints: list[Endpoint] = []
    for f in files:
        defined = served.get(f) or [
            (idx.mods[f].text.count("\n", 0, m.start()) + 1, f"{m.group(1).upper()} {m.group(3)}", ("", ""))
            for m in _ROUTE_DEF.finditer(idx.mods[f].text)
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


def _root_fields(body: str, at: int) -> set[str]:
    """The root fields the operation whose header ends at `at` selects (aliases and fragment spreads skipped)."""
    i = body.find("{", at)
    depth, paren, out = 0, 0, set()
    while 0 <= i < len(body):
        c = body[i]
        if c in "{}":
            depth += 1 if c == "{" else -1
            if depth == 0:
                break
        elif c in "()":
            paren += 1 if c == "(" else -1
        elif depth == 1 and not paren and (m := re.match(r"[A-Za-z_]\w*", body[i:])):
            spread = re.search(r"(?:\.\.\.|\bon)\s*$", body[:i])
            if not spread and not body[i + len(m.group()) :].lstrip().startswith(":"):
                out.add(m.group())
            i += len(m.group())
            continue
        i += 1
    return out


def _operations(idx: Index) -> Operations:
    """{operation name: (the root fields it selects, the frontend files that hold or call it)}: gql literals, codegen
    exports (`use<Op>Query`, `<Op>Document`), the importers of a .graphql file, the code map's `POST /graphql#<Op>`."""
    ops: Operations = {}

    def add(body: str, files: Iterable[str]) -> None:
        for o in _GQL_OP.finditer(body):
            fields, callers = ops.setdefault(o.group(2), (set(), set()))
            fields |= _root_fields(body, o.end())
            callers |= set(files)

    for path in sorted(idx.mods):
        if _server(idx, path):
            continue
        text = idx.mods[path].text
        for m in _GQL_TAG.finditer(text):
            add(m.group(1), [path])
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
    return ops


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


def _operation_adapter(idx: Index, files: Iterable[str], operations: Callable[[], Operations]) -> list[Endpoint]:
    """The operations each backend file (a resolver: GraphQL signals in it) serves, by the root field or operation name
    one of its public methods or GraphQL names spells (`GetZonesAsync` serves `zones`), each with the frontend files
    that hold or call it (`operations`, read only once a file has GraphQL signals); a file with no GraphQL or no
    operation it serves has none. A file named like a secret (source_files.classes) is never read, as one too large: a
    changed one stays a `change-not-read` gap."""
    out: list[Endpoint] = []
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
        names = {a or b for a, b in _GQL_NAME.findall(text)}
        for m in _PUBLIC_METHOD.findall(text):
            names |= {m, re.sub(r"Async$", "", m), re.sub(r"^Get(?=[A-Z])|Async$", "", m)}
        served = {n.lower() for n in names}
        for op, (fields, callers) in sorted(operations().items()):
            if callers and (op.lower() in served or {x.lower() for x in fields} & served):
                out.append(
                    Endpoint(
                        f, None, f"POST /graphql#{op}", ("POST", f"graphql#{op.lower()}"), sorted(callers, key=idx.show)
                    )
                )
    return out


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


def _dirty(idx: Index, repo: str) -> list[str]:
    """The source files of a --repo folder changed or added since HEAD and not committed (staged or not), absolute:
    ones the walk reads, and backend source."""
    tracked = core.git(repo, "diff", "--name-only", "--relative", "--no-renames", "HEAD", "--")
    added = core.git(repo, "ls-files", "--others", "--exclude-standard")
    names = {n for n in [*(tracked or "").split("\n"), *(added or "").split("\n")] if n.strip()}
    files = {os.path.normpath(os.path.join(repo, n)): n for n in names}
    return sorted(f for f, n in files.items() if idx.inside(f) and _read_as(n) in ("walked", "backend"))


def find(given: Sequence[str], repos: Sequence[str], ticket: str = "", dirty: bool = False) -> JsonObj:
    """`consumers`: the walk from the seeds (files and identifiers, and with a `ticket` key the files its commits
    changed) over the --repo folders (real paths), as JSON: `routes` (each reached route with its component, file and
    chain), `shells`, `endpoints` (each endpoint a seed or reached handler serves, with its frontend `callers`), `unresolved` (the discovery gaps, each with a one-line `text`), `seeds`, `routers` and, with a
    ticket, `ticket` (its commits and Jira's pull request count). Same seeds, same source: same output."""
    idx = Index(repos)
    route_files, routers, spots = routes(idx)
    shells = _shells(idx, set(routers), set(route_files))
    seeds, listed, seed_spots, crossed = _seeds(idx, given)
    origin: JsonObj = {}
    if ticket:
        from_commits, origin, gap, crossed = _origin(idx, ticket, crossed)
        for f, keys in from_commits.items():
            seeds.setdefault(f, set()).update(keys)
        seed_spots += gap
    if dirty or (ticket and not origin["commits"]):  # never seeded unasked: a dirty tree is no ticket's change
        changed = [f for r in idx.repos for f in _dirty(idx, r)]
        names = sorted(idx.show(f) for f in changed)
        if dirty:
            for f in changed:
                seeds.setdefault(f, set()).update({ALL} if f in idx.mods else set())
            seeds = {f: k for f, k in seeds.items() if k}
            listed.append({"seed": "--dirty", "files": names})
        elif changed:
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
    while True:
        for e in endpoints:
            via |= {c: e.file for c in e.callers if c not in via}
        taint, climbed, into = walk(idx, {f: k for f, k in seeds.items() if f not in handlers}, stops | handlers, via)
        for f in handlers & set(up):  # walk() starts a crossed handler fresh: put back the climb that reached it
            taint[f] = up[f]
        # a handler the climb reached (a service's `require`): it crosses its endpoints too, never climbs on
        more = sorted((f for f in taint if f not in handlers and _server(idx, f)), key=idx.show)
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
    out_routes: list[JsonObj] = []
    hosts, sections = core.section_hosts(), _section_routes()
    for f in sorted(reached & set(route_files)):
        ways = _chains(taint, into, f)
        chains = [[idx.show(x) for x in c] for c in ways]
        extra = {"chains": chains} if len(chains) > 1 else {}
        for r, c in route_files[f]:
            entry = {"route": r, "component": c, "file": idx.show(f), "chain": chains[0]}
            picked = _sections(idx, r, ways, sections) if r in hosts else []
            out_routes += [entry | {"route": route, "section_key": key} | extra for route, key in picked]
            out_routes += [] if picked else [entry | extra]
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
    shown = lambda f: idx.show(f) if f in idx.mods or (os.path.isabs(f) and idx.inside(f)) else f
    unresolved = [
        {"kind": s.kind, "file": shown(s.file)}
        | ({"line": s.line} if s.line else {})
        | {k: [idx.show(x) for x in v] if k == "may_load" else v for k, v in s.extra.items()}
        | {"text": s.text}
        for s in spots
    ]
    unresolved.sort(key=lambda u: (u["file"], u.get("line") or 0, u["kind"], u["text"]))
    from . import trace_memory

    heads = {r: m["head"] for r, m in trace_memory.live_repo_meta(repos).items() if m.get("head")}
    return {
        "repos": list(repos),
        "repo_heads": heads,
        "seeds": listed,
        "routers": [idx.show(r) for r in routers],
        "routes": sorted(out_routes, key=lambda r: (r["route"], r["file"], r["component"])),
        "shells": [
            {"file": idx.show(f), "chain": [idx.show(x) for x in _chain(taint, f)]} for f in sorted(reached & shells)
        ],
        "endpoints": [
            {"endpoint": e.shown, "file": idx.show(e.file)}
            | ({"line": e.line} if e.line else {})
            | {"callers": [idx.show(c) for c in e.callers]}
            for e in endpoints
        ],
        "unresolved": unresolved,
    } | ({"ticket": origin} if ticket else {})


# ---------- the run folder ----------
def save_target(run_dir: str | Path) -> Path:
    """Where `--save` writes in a run folder; BadInput for a folder that is no run folder."""
    run_folder.require_dir(run_dir, "--save", need_data=False)
    return run_folder.consumers(Path(run_dir))


def save(run_dir: str | Path, found: JsonObj) -> Path:
    path = save_target(run_dir)
    path.parent.mkdir(exist_ok=True)
    core.write(path, json.dumps(found, indent=1, ensure_ascii=False) + "\n")
    return path
