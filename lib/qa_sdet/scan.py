"""Source classifier, `codemap-scan` and the shell menu."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import codemap, core, scrub, source_files, subagents

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any


TEMPLATE_SUFFIXES = {
    ".cshtml",
    ".razor",
    ".erb",
    ".jsp",
    ".twig",
    ".hbs",
    ".njk",
}  # server-rendered UI (.blade.php: name)
SPEC_SUFFIXES = {".yaml", ".yml", ".json"}
SDL_RE = re.compile(r"^\s*(?:extend\s+)?(?:type\s+(?:Query|Mutation|Subscription)\b|schema\s*\{)", re.M)
SOURCE_SUFFIXES = (
    source_files.FRONTEND_SUFFIXES
    | TEMPLATE_SUFFIXES
    | source_files.BACKEND_SUFFIXES
    | SPEC_SUFFIXES
    | source_files.GRAPHQL_SUFFIXES  # a schema (SDL) is backend; an operation file is the frontend's, not mapped
)  # (.blade.php is .php)
TESTS_RE = re.compile(
    r"get_by_(test_id|role|label|text|placeholder|alt_text|title)\(|GetBy(TestId|Role|Label|Text|Placeholder|"
    r"AltText|Title)\(|\.Locator\(|By\.(ID|CSS_SELECTOR|XPATH|NAME|CLASS_NAME|LINK_TEXT)\b|"
    r"By\.(Id|CssSelector|XPath|Name|ClassName|LinkText)\(|\[FindsBy|"
    r"getBy(TestId|Role|Label|Text|Placeholder|AltText|Title)\(|page\.(locator|fill|click|check|type|"
    r"selectOption)\(|\.locator\(|cy\.(get|findBy\w+|contains)\(|By\.(id|css|cssSelector|xpath|name|"
    r"className|linkText|tagName)\(|@FindBy\(|\$\$?\(['\"`]|data-testid|data-test|data-cy"
)
SERVER_RE = re.compile(  # a server signal in a backend-language file: a route, a server import, validation
    r"@(Get|Post|Put|Patch|Delete|RequestMapping|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|Controller|"
    r"RestController|Path|GET|POST|PUT|DELETE|PATCH)\b|"  # Spring, Nest, JAX-RS
    # express-ish, a receiver after `this.` and `.route(` too: the scanner asks only "is this a server file"
    rf"\b({source_files.EXPRESS_RECEIVERS})\.(get|post|put|patch|delete|route)\(\s*['\"`]/|"
    r"express\.Router\(|from\s+['\"](express|fastify|koa|@nestjs/\w+|hapi)['\"]|require\(\s*['\"](express|fastify|koa)['\"]|"
    r"\[Http(Get|Post|Put|Patch|Delete)|\[Route\(|\.Map(Get|Post|Put|Patch|Delete)\(|"  # ASP.NET
    r"\[(Required|StringLength|MaxLength|MinLength|Range|RegularExpression|EmailAddress)\b|AbstractValidator<|RuleFor\(|"
    r"@\w+\.(get|post|put|patch|delete|route)\(|\burlpatterns\b|viewsets\.|APIView\b|generics\.\w+View|"  # Flask, FastAPI, Django
    r"\.(GET|POST|PUT|PATCH|DELETE|Handle|HandleFunc|Get|Post|Put|Patch|Delete|Route|Group|Mount)\(\s*\"|"  # Go routers
    r"\b(validate|binding):\"|@(field:|get:|param:)\w+|\[property:\s*\w+|@api_view\(|\bserializers\.\w+(Field|Serializer)\b|"
    r"\bforms\.\w+Field\(|from\s+['\"]hono['\"]|"
    r"@(Min|Max|Size|NotNull|NotBlank|NotEmpty|Length|Pattern|Range|Positive|Email|Valid)\b|"
    r"@(Is\w+|MaxLength|MinLength|Matches)\(|\bField\([^)]*\b(ge|le|max_length)=|"
    r"Rails\.application\.routes|\bresources\s+:|\bvalidates\s+:|params\.require\(|"  # Rails
    r"Route::(get|post|put|patch|delete|resource|apiResource)\(|extends\s+FormRequest|->validate\(\[|"  # Laravel
    r"\bmodels\.\w+Field\(|forms\.ModelForm|\bmarshmallow\b|\brouting\s*\{|"  # Django, Ktor
    r"\b(body|query|param|check)\(\s*['\"][\w.]+['\"]\s*\)\s*\.(is\w+|not\w*|matches|exists)|"
    r"\bmongoose\.(Schema|model)\b|new\s+Schema\(|sequelize\.define|\bDataTypes\.|@(Column|Entity|"
    r"PrimaryGeneratedColumn)\b|@prisma/client|\bknex\.schema|\(\s*req\s*,\s*res\b|\breq\.(body|params|query)\b|"
    r"module\.exports\s*=\s*\{?\s*\w*(Controller|Service|Model|Repository)|"
    r"\bpydantic\b|\bcon(int|str|float)\(|@(validator|field_validator)\b|"  # pydantic limits without Field(...)
    + source_files.GRAPHQL_SERVER  # C# and Spring GraphQL
    + r"|\[Authorize\b|@PreAuthorize\b|"  # who may call it
    # the business rules a page shows the effect of: the scanner's alone (the consumer finder crosses from a resolver
    # only by the GraphQL signals that say what it serves)
    r"\bclass\s+\w+(Service|Handler|Validator|Resolver)\b"
)
# a test file that opens a page: a spec or page object, not a component's unit test (which reads locators too)
PAGE_SIGNAL_RE = re.compile(
    r"\.goto\(|GotoAsync\(|GoToUrl\(|cy\.visit\(|\bnavigate(To)?\(|driver\.get\(|browser\.url\(|"
    r"\bclass\s+\w*(Page|Screen|Po|PO|Component|Dialog|Modal|Form|Panel|Section|Widget)(Object)?\b|"
    r"(?i:(^|/)(pages|pom|po|steps?|page-?objects?|e2e|cypress|playwright)/)|"
    r"\bfrom\s+['\"][^'\"]*\b(pom|fixtures?)\b[^'\"]*['\"]|\.extend\(\s*\{"  # a spec a fixture takes to its page
)
# DOM / unit-test runners (Testing Library, Vitest, Jest mocks) without a browser runner: skip even under pages/
_UNIT_TEST_RE = re.compile(
    r"@testing-library/|@vue/test-utils|from\s+['\"](?:vitest|enzyme|@angular/core/testing)['\"]|"
    r"\b(?:jest|vi)\.mock\s*\(|\bscreen\.get(?:All)?By|\brender\s*\(\s*<"
)
_BROWSER_RUNNER_RE = re.compile(
    r"@playwright/test|playwright|cypress|\bcy\.|selenium|webdriver|\.goto\(|GotoAsync\(|GoToUrl\(|"
    r"cy\.visit\(|driver\.get\(|browser\.url\("
)
_ROUTER_FILE_RE = re.compile(r"(?i)(?:^|/)(?:routes?|router)/|rout(?:e|er|es|ing)\.\w+$|\+page\.")
_FRONTEND_SIGNAL_RE = re.compile(
    r"(?:data-testid|data-test|data-cy|aria-label|aria-labelledby|placeholder=|role=|getBy\w+\(|locator\(|"
    r"fetch\s*\(|axios\b|\bapi\.\w+\s*\(|HttpClient\b|/api/|/graphql\b|gql`|useQuery\b|useMutation\b|"
    r"useLazyQuery\b|useSubscription\b|use[A-Z]\w*(?:Query|Mutation|LazyQuery|Subscription)\b|"
    r"(?:gql|graphql)\s*\(|\b\w*(?:Query|Mutation|Subscription)Doc\b|\bDocumentNode\b|\bclient\.(?:query|mutate)\s*\(|"
    r"https?://|createBrowserRouter|createHashRouter|useRoutes|RouteObject|"
    r"<(?:Route|Routes|Switch|Router|form|input|button|select|textarea|table|dialog|a|label|nav)\b|"
    r"\bpath\s*:\s*['\"`/]|(?:required|minLength|maxLength|min|max|pattern)\s*[:=]|"
    r"\bexport\s+const\s+[A-Z][A-Z0-9_]*(?:MAX|MIN|LIMIT|LENGTH|REGEX|PATTERN|ROUTE|URL|ENDPOINT|TIMEOUT|VERSION|FLAG|"
    r"CAPABILITY|CONFIG)[A-Z0-9_]*\b|"
    r"\b(?:yup|zod|joi|AbstractValidator|Schema|validate\w*|validator|RegExp)\b|"
    r"\b(?:z|yup|Joi)\.\w+\s*\(|\.(?:min|max|length|minLength|maxLength|required|regex|matches)\s*\(|"
    r"\b(?:onClick|onSubmit|onChange|onBlur|onKeyDown|asp-action|href=)\b|"
    rf"\b(?:{source_files.EXPRESS_RECEIVERS})\.(?:get|post|put|patch|delete|route|use)\s*\()"
)
_JSX_TAG_RE = re.compile(r"<([A-Za-z][A-Za-z0-9_.-]*)\b")
_WRAPPER_TAG_RE = re.compile(
    r"^(?:.*Provider|Suspense|Fragment|StrictMode|ErrorBoundary|React\.Fragment|Theme|Router|BrowserRouter|"
    r"HashRouter|MemoryRouter)$"
)
SECRET_CONTENT_RE = re.compile(
    r"(?m)^\s*(SECRET_KEY|INSTALLED_APPS|DATABASES)\s*=|class\s+\w+\(\s*BaseSettings\s*\)|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b[a-z][\w+.-]*://[^\s:/?#'\"@]+:[^\s@'\"/?#]+@"
)
# Django settings, pydantic settings, keys, connection URIs with a password (mongodb://user:pass@host)


def _shell_nav_routes(nav, parent, lines, rel):
    """(page, label, module id, url, line) for every menu item with a module, children included."""
    out = []
    for it in nav if isinstance(nav, list) else []:
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "")
        path = f"{parent}/{key}" if parent else f"/{key}"
        mod = it.get("module")
        if isinstance(mod, dict) and isinstance(mod.get("url"), str):
            ln = next((i + 1 for i, line in enumerate(lines) if f'"url": "{mod["url"]}"' in line), 1)
            out.append((path, str(it.get("title") or key)[:120], str(mod.get("id") or "")[:60], mod["url"], ln))
        out += _shell_nav_routes(it.get("children"), path, lines, rel)
    return out


def _shell_routes(cfg, lines, rel):
    """_shell_nav_routes of every menu in the shell config: `nav`, then each other top-level list (a profile menu
    beside the main one has the same item shape and path rule). A page an earlier menu gave stays that menu's."""
    seen, out = set(), []
    for menu in [cfg.get("nav")] + [v for k, v in cfg.items() if k != "nav" and isinstance(v, list)]:
        rows = [r for r in _shell_nav_routes(menu, "", lines, rel) if r[0] not in seen]
        seen |= {r[0] for r in rows}
        out += rows
    return out


def _apply_shell_menu(con, repos):
    """The app shell's menu maps shell page paths to module page paths. Code writes its route rows, in memory and
    straight into the DB, not a mapper: a mapper can fail to write them, and a full re-map deletes its rows. Never raises."""
    for repo, _head, candidates in repos:
        for rel, (area, _size, h) in candidates.items():
            if area != "shell":
                continue
            try:
                text = source_files.decode_source((Path(repo) / rel).read_bytes())
            except OSError:
                continue
            try:
                found = _shell_routes(json.loads(text), text.splitlines(), rel)
            except (
                ValueError,
                AttributeError,
                RecursionError,
            ):  # broken, or too deep (json and the walk both recurse):
                found = []  # no routes, so its old ones go and its hash lands (else every scan re-maps in full)
            if (
                not found
                and not con.execute(
                    "SELECT 1 FROM codemap WHERE repo=? AND area='frontend' AND src=? LIMIT 1", (repo, rel)
                ).fetchone()
            ):
                continue  # (a menu that lost all its modules still ingests: its old rows go; the frontend keeps them)
            cm = scrub.redact_json(
                {
                    "area": "frontend",
                    "rows": [  # as the hook does for a mapper's
                        {
                            "repo": repo,
                            "page": page,
                            "kind": "route",
                            "label": label,
                            "value": f"module {mid} at {url}"[:300],
                            "file": f"{rel}:{ln}",
                        }
                        for page, label, mid, url, ln in found
                    ],
                }
            )
            scan = {
                "area": "frontend",
                "repos": [
                    # its hash: without it the next scan sees a changed multi-route file and re-maps frontend in full;
                    # leave commit empty so unmapped frontend files don't look up-to-date before a mapper runs
                    {"path": repo, "commit": "", "full": False, "files": [rel], "deleted": [], "hashes": {rel: h}}
                ],
            }
            try:
                codemap.apply_codemap(con, cm, scan, core.now())
            except (ValueError, sqlite3.Error) as e:
                print(f"qa-mem: shell menu not applied: {e}", file=sys.stderr)


# What the scanner reads of a file's name: source_files.classes. Its choices where the consumer finder reads otherwise:
# generated code is never mapped (what a mapper reads is hand-written); a test is one by its name, or by a test folder in
# its path unless it is a UI file (a component in a test folder is the app's); the scanned folder's own name counts as
# a segment of the path (a folder given as `e2e/` is tests); .html is frontend and .mts/.cts are not read.
_NEVER_MAPPED = frozenset({"secret", "generated"})


def _may_be_source(rel):
    """Whether classify_source could take a file with this path, whatever it holds: checked before a file is read (a
    repo's images and data files are never opened)."""
    if source_files.classes(rel, among=_NEVER_MAPPED):
        return False
    return os.path.splitext(rel.rsplit("/", 1)[-1])[1].lower() in SOURCE_SUFFIXES


def classify_source(rel, text, folder=""):
    """The code-map area a source file feeds, or None, by its name's classes (source_files.classes) and folder. folder =
    the scanned folder's own name (a folder given as `e2e/` still counts as tests). Two content checks: a test file (by
    name or folder) needs a locator call and a page it opens (PAGE_SIGNAL_RE), and a backend-language file a server
    signal (a route, a server import, request validation). A UI component file is never a test because of its folder; a
    JS/TS file is backend in a server folder or a framework's API route, frontend elsewhere."""
    name = rel.rsplit("/", 1)[-1]
    classes = source_files.classes(rel, folder)
    if (
        classes & _NEVER_MAPPED
        or ("config" in classes and not source_files.shell_menu(rel, text))
        or SECRET_CONTENT_RE.search(text[:20000])
    ):
        return None  # secret stores, generated code, config that holds credentials
    if source_files.shell_menu(rel, text):
        return "frontend"  # the app shell's menu: maps shell page paths to module page paths
    suffix = os.path.splitext(name)[1].lower()
    if "graphql" in classes:
        return "backend" if SDL_RE.search(text) and "noise" not in classes else None
    if suffix in SPEC_SUFFIXES:  # only real API specs among data files (a version key), never config that holds secrets
        return "backend" if source_files.SPEC_VERSION_RE.search(text[:4000]) else None
    if suffix in TEMPLATE_SUFFIXES or name.endswith(".blade.php"):
        return "frontend"  # server-rendered pages: the UI lives in the template
    if not classes & {"frontend", "backend"}:
        return None
    if re.search(r"(^|/)config/", rel) and source_files.CONFIG_SECRET_RE.search(text):
        return None  # a config module holding credentials (config/index.js with a jwt secret)
    ui_file = "ui" in classes
    if "test-name" in classes or (not ui_file and "test-path" in classes):
        if _UNIT_TEST_RE.search(text) and not _BROWSER_RUNNER_RE.search(text):
            return None  # DOM / mocked-store unit tests (even under pages/) open no browser page
        return (
            "tests" if TESTS_RE.search(text) and PAGE_SIGNAL_RE.search(f"{folder}/{rel}\n{text}") else None
        )  # specs and page objects; tests without locators, or that open no page (unit tests), teach nothing
    if "noise" in classes:
        return None  # stories, mocks, fixtures, test helpers: not what users see
    if "backend" in classes:
        return "backend" if SERVER_RE.search(text) else None
    if not ui_file and "server-path" in classes:
        return "backend"
    return "frontend" if _has_frontend_signal(rel, text, ui_file) else None


def _has_frontend_signal(rel, text, ui_file):
    """Whether a frontend file can yield routes, locators, rules or API calls: keeps routers, files with explicit
    UI/API/rule/locator signals, and UI files that render non-wrapper tags; drops pure stores, utilities, types,
    barrels and short presentational Provider/Context wrappers."""
    if _ROUTER_FILE_RE.search(rel) or _FRONTEND_SIGNAL_RE.search(text):
        return True
    if ui_file:
        tags = _JSX_TAG_RE.findall(text)
        if not tags:
            return False
        if any(not _WRAPPER_TAG_RE.fullmatch(t) for t in tags):
            return True
        return len(text) > 2500 or text.count("\n") > 80  # keep large feature modals wrapping <...Provider>
    return False


# what one qa-mapper reads well (Haiku slows down well before 100K tokens of input); bigger areas are split evenly
CHUNK_FILES, CHUNK_TOKENS = 40, 38_000


def _clear_old_scans(out_dir):
    """A new scan: the scan and code-map files of older scans go (only files with our names: the folder may hold others).
    Returns whether any went."""
    own = re.compile(
        rf"(scan-({'|'.join(codemap.CODEMAP_AREAS)})(-\d+)?\.json|code-map-({'|'.join(codemap.CODEMAP_AREAS)})(-\d+)?\.json(\..+)?|scan-routes\.json)"
    )
    # --out may be a folder holding the user's own files (never touch a generic routes.json)
    stale = [
        f
        for f in [*out_dir.glob("scan-*.json"), *out_dir.glob("code-map-*.json*")]
        if f.exists() and own.fullmatch(f.name)
    ]
    for old in stale:  # a new scan: maps of older scans are stale (and the Write tool won't overwrite them)
        old.unlink(missing_ok=True)
    return bool(stale)


def _scan_repo(raw, summary, repos):
    """One source folder: its files classified by area and hashed, added to `repos` as (repo, HEAD commit, {file: (area,
    size, hash)}); a folder that can't be scanned is noted in the summary instead."""
    repo = os.path.realpath(os.path.expanduser(str(raw)))
    if not os.path.isdir(repo):
        summary["skipped"].append(f"{raw}: not a folder")
        return
    if os.path.dirname(repo) == repo or repo == os.path.realpath(os.path.expanduser("~")):
        # walking the whole disk or home folder takes minutes and maps unrelated code
        summary["skipped"].append(f"{raw}: too broad (the whole disk or home folder); give the app's repo folders")
        return
    if any(r[0] == repo for r in repos):
        return  # the same folder given twice (. and ./): listed once
    head = (core.git(repo, "rev-parse", "HEAD") or "").strip()
    head = head if core.COMMIT_RE.fullmatch(head) else ""
    scanned = {}  # rel -> [area, bytes, text]
    for rel in source_files.rel_files(repo):
        if not _may_be_source(rel):
            continue  # images, data, docs: rejected by name, so never read
        full_path = os.path.join(repo, rel)
        try:
            if (
                os.path.islink(full_path)
                or not os.path.isfile(full_path)
                or not os.path.realpath(full_path).startswith(repo.rstrip(os.sep) + os.sep)
            ):
                continue  # links (also a linked parent folder) can point out of the repo or at /dev/zero; FIFOs hang
            size = os.path.getsize(full_path)
            if size > source_files.MAX_FILE_BYTES:
                continue
            with open(full_path, "rb") as fh:
                raw_bytes = fh.read()
        except OSError:
            continue
        text = source_files.decode_source(raw_bytes)
        area = classify_source(rel, text, os.path.basename(repo))
        if area == "frontend" and source_files.shell_menu(rel, text):
            area = "shell"  # written by code (_write_shell_menu), not by a mapper
        if area:
            scanned[rel] = [area, size, text, hashlib.sha1(raw_bytes, usedforsecurity=False).hexdigest()]
    # hashed by bytes: an edit to a non-UTF-8 character is still an edit
    repos.append((repo, head, {rel: (c[0], c[1], c[3]) for rel, c in scanned.items()}))


def _git_place(repo):
    """(the git repository a folder belongs to, the folder's place in it), or None outside git: a worktree and its
    main checkout share the first."""
    common, prefix = core.git(repo, "rev-parse", "--git-common-dir"), core.git(repo, "rev-parse", "--show-prefix")
    if common is None or prefix is None or not common.strip():
        return None
    return os.path.realpath(os.path.join(repo, common.strip())), prefix.strip()


def _reuse_twin(con, repos, summary, dry_run=False):
    """A folder never mapped that is another checkout of a mapped one (a git worktree at the deployed tag: same
    repository, same place in it) starts from that folder's rows and file hashes, so the scan lists only the files
    whose content differs (found live: a worktree 12 files away scanned as 915 new files, about 1.1M tokens).
    Notes {folder: the folder it reused} in the summary. With `dry_run`, writes nothing and returns {repo: twin}."""
    mapped, twin_of = None, {}
    if con is None:
        return twin_of
    for repo, _head, candidates in repos:
        # mapped already: a mapper read one of its files. The shell menu's rows are written by every scan, so a
        # folder scanned once and never mapped holds only those (found live: it was taken for mapped, 915 files again)
        menus = {rel for rel, (area, _, _) in candidates.items() if area == "shell"}
        read = {src for (src,) in con.execute("SELECT DISTINCT src FROM codemap WHERE repo=?", (repo,))}
        for a in codemap.CODEMAP_AREAS:
            read |= set(codemap.file_hashes(con, a, repo))
        if read - menus:
            continue
        place = _git_place(repo)
        if place is None:
            continue
        if mapped is None:
            mapped = [(n, r) for r, n, exists in codemap.codemap_repos(con) if exists and n]
        twin = max(((n, r) for n, r in mapped if r != repo and _git_place(r) == place), default=None)
        if twin is None:
            continue
        twin_of[repo] = twin[1]
        if not dry_run:
            with con:
                con.execute(
                    "INSERT OR IGNORE INTO codemap(page,kind,label,value,file,repo,area,ts,src) "
                    "SELECT page,kind,label,value,file,?,area,ts,src FROM codemap WHERE repo=?",
                    (repo, twin[1]),
                )
                for a in codemap.CODEMAP_AREAS:
                    codemap.set_file_hashes(con, a, repo, codemap.file_hashes(con, a, twin[1]))
        summary.setdefault("reused", {})[repo] = twin[1]
    return twin_of


def _preview_shell_remap(con, repos, twin_of):
    """Simulate `_apply_shell_menu`'s `check_routes` effect without writing the DB: returns (repos whose frontend
    hashes would be cleared, whether tests hashes across repos would be cleared)."""
    clear_frontend, clear_tests = set(), False
    if con is None:
        return clear_frontend, clear_tests
    cfg = core.config()
    for repo, _head, candidates in repos:
        if codemap._waiting(con, "frontend", repo):
            continue
        try:
            was = json.loads(core.meta(con, f"codemap_routes:{repo}") or "null")
        except ValueError:
            was = None
        if not isinstance(was, dict):
            continue
        src_repo = twin_of.get(repo, repo)
        replaced: set[str] = set()
        shell_pages: set[str] = set()
        for rel, (area, _size, _h) in candidates.items():
            if area != "shell":
                continue
            try:
                text = source_files.decode_source((Path(repo) / rel).read_bytes())
            except OSError:
                continue
            try:
                found = _shell_routes(json.loads(text), text.splitlines(), rel)
            except (ValueError, AttributeError, RecursionError):
                found = []
            if (
                not found
                and not con.execute(
                    "SELECT 1 FROM codemap WHERE repo=? AND area='frontend' AND src=? LIMIT 1", (src_repo, rel)
                ).fetchone()
            ):
                continue
            replaced.add(rel)
            for page, _label, _mid, _url, _ln in found:
                if not codemap.dev_route(page, cfg):
                    shell_pages.add(core.norm_route(page) or "/")
        if not replaced:
            continue
        kept_pages = {
            page
            for (page, src) in con.execute(
                "SELECT page, src FROM codemap WHERE repo=? AND area='frontend' AND kind='route' AND page!='*'",
                (src_repo,),
            )
            if src not in replaced
        }
        if set(was) - (kept_pages | shell_pages):
            clear_frontend.add(repo)
            clear_tests = True
    return clear_frontend, clear_tests


def _disk_file_state(repo, rel, folder):
    """(drop_now, sha1_or_none): `drop_now` is True when absent, symlinked, escaping `repo`, unreadable, or
    secret/generated; otherwise returns the file's byte SHA-1 (or None if larger than MAX_FILE_BYTES)."""
    full_path = os.path.join(repo, *rel.split("/"))
    if (
        os.path.islink(full_path)
        or not os.path.isfile(full_path)
        or not os.path.realpath(full_path).startswith(repo.rstrip(os.sep) + os.sep)
        or (source_files.classes(rel, folder) & _NEVER_MAPPED)
    ):
        return True, None
    try:
        if os.path.getsize(full_path) > source_files.MAX_FILE_BYTES:
            return False, None
        raw = Path(full_path).read_bytes()
    except OSError:
        return True, None
    text = source_files.decode_source(raw[:20000])
    if SECRET_CONTENT_RE.search(text) or (
        re.search(r"(^|/)config/", rel) and source_files.CONFIG_SECRET_RE.search(text)
    ):
        return True, None
    return False, hashlib.sha1(raw, usedforsecurity=False).hexdigest()


def _split_removed(repo, rels, candidates, mapped_srcs, full, stored=None):
    """Split `had - keep` into (`deleted`, `filtered`):
    - `deleted`: absent from disk, symlinked, now secret/generated, moved to another area, `--full` remap, or a mapped
      file whose content changed since it was mapped (removed endpoints/routes must not linger).
    - `filtered`: still on disk (safe, no other area) and excluded by the classifier with 0 existing mapped rows
      (existing mapped files whose content is unchanged keep their rows on incremental scans so pre-filter tweaks
      never wipe data)."""
    stored = stored or {}
    folder = os.path.basename(repo)
    deleted, filtered = [], []
    for rel in sorted(rels):
        if full or rel in candidates:
            deleted.append(rel)
            continue
        drop_now, sha1 = _disk_file_state(repo, rel, folder)
        if drop_now:
            deleted.append(rel)
        elif rel not in mapped_srcs:
            filtered.append(rel)
        elif not sha1 or stored.get(rel) != sha1:
            deleted.append(rel)
    return deleted, filtered


def _area_entries(con, repos, full, summary, preview=None):
    """{area: one entry per repo}: the files a mapper must read and those whose rows must go. An area with nothing to
    read is settled here (a frontend settled so checks its routes: codemap.check_routes). With `preview` (dict from
    `codemap_preview`), computes entries without touching the DB."""
    dry_run = preview is not None
    twin_of = preview["twin_of"] if preview else {}
    clear_frontend = preview["clear_frontend"] if preview else set()
    clear_tests = preview["clear_tests"] if preview else False
    areas = {a: [] for a in codemap.CODEMAP_AREAS}
    for repo, head, candidates in repos:
        src_repo = twin_of.get(repo, repo)
        for a in codemap.CODEMAP_AREAS:
            mine = {rel: (size, h) for rel, (area, size, h) in candidates.items() if area == a}
            keep = set(mine) | (
                {rel for rel, (ar, _, _) in candidates.items() if ar == "shell"} if a == "frontend" else set()
            )
            if con is None:
                stored, mapped_srcs = {}, set()
            else:
                if dry_run and ((a == "frontend" and repo in clear_frontend) or (a == "tests" and clear_tests)):
                    stored = {}
                else:
                    stored = codemap.file_hashes(con, a, src_repo)
                mapped_srcs = {
                    r[0] for r in con.execute("SELECT DISTINCT src FROM codemap WHERE repo=? AND area=?", (src_repo, a))
                }
            had = mapped_srcs | set(stored)
            is_full_repo = full or not had - (keep - set(mine))
            deleted, filtered = _split_removed(repo, had - keep, candidates, mapped_srcs, is_full_repo, stored)
            if is_full_repo:  # the menu's own rows (written just before) make no map
                # with a shell menu, replaced file by file (files + deleted cover the rest): its code-written rows stay
                entry: dict[str, Any] = {
                    "path": repo,
                    "commit": head,
                    "full": keep == set(mine),
                    "files": sorted(mine),
                    "deleted": deleted,
                    "filtered": filtered,
                }  # used when the area is chunked
            else:
                summary["incremental"] = True
                entry = {
                    "path": repo,
                    "commit": head,
                    "full": False,
                    "files": sorted(rel for rel, (_, h) in mine.items() if stored.get(rel) != h),
                    # renamed away, deleted, reverted out, secret, or moved to another area: their rows must go
                    "deleted": deleted,
                    "filtered": filtered,
                }
            entry["hashes"] = {rel: mine[rel][1] for rel in entry["files"]}  # to the waiting list, not the scan file
            entry["sizes"] = {rel: mine[rel][0] for rel in entry["files"]}
            entry["bytes"] = sum(entry["sizes"].values())
            if dry_run:
                pass
            elif entry["files"]:  # listed, not yet mapped: no stored hash, so a map that never lands lists them again
                drop_hashes = set(entry["files"]) | set(filtered)
                with con:
                    codemap.set_file_hashes(con, a, repo, {k: v for k, v in stored.items() if k not in drop_hashes})
                    codemap.set_waiting(con, a, repo, entry["hashes"])
            else:  # nothing for a mapper: settle it now so cards don't say "behind" forever
                drop_hashes = set(entry["deleted"]) | set(filtered)
                with con:
                    if entry["full"]:
                        con.execute("DELETE FROM codemap WHERE repo=? AND area=?", (repo, a))
                    for rel in entry["deleted"]:
                        con.execute("DELETE FROM codemap WHERE repo=? AND area=? AND src=?", (repo, a, rel))
                    codemap.set_waiting(con, a, repo, {})
                    if head:
                        core.set_meta(con, f"codemap_commit:{a}:{repo}", head)
                    codemap.set_file_hashes(
                        con,
                        a,
                        repo,
                        {} if entry["full"] else {k: v for k, v in stored.items() if k not in drop_hashes},
                    )
                    if a == "frontend":
                        codemap.check_routes(con, repo)
                entry["settled"] = True
            areas[a].append(entry)
    return areas


def _write_routes_file(repos, out_dir):
    """Build and write `qa-out/init/scan-routes.json`: deterministic router routes + shell menu routes across `repos`,
    shared by every frontend and tests mapper so sibling chunks don't each grep for the router."""
    from . import consumers

    router_rows = consumers.source_routes([r[0] for r in repos])
    router_paths = {core.norm_route(r["route"]) for r in router_rows}
    shell_rows: list[dict[str, Any]] = []
    for repo, _head, candidates in repos:
        for rel, (area, _size, _h) in candidates.items():
            if area != "shell":
                continue
            try:
                text = source_files.decode_source((Path(repo) / rel).read_bytes())
                found = _shell_routes(json.loads(text), text.splitlines(), rel)
            except (OSError, ValueError, AttributeError, RecursionError):
                continue
            for page, label, mid, url, ln in found:
                norm_url = core.norm_route(url)
                shell_rows.append(
                    {
                        "route": page,
                        "label": label,
                        "module": mid,
                        "module_url": url,
                        "file": f"{rel}:{ln}",
                        "repo": repo,
                        "source": "shell",
                        "router_match": bool(router_paths and norm_url in router_paths),
                    }
                )
    if not router_rows and not shell_rows:
        return ""
    routes_path = out_dir / "scan-routes.json"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "router_routes": router_rows,
        "shell_routes": shell_rows,
        "unmatched_shell_routes": [r["route"] for r in shell_rows if router_paths and not r["router_match"]],
    }
    core.write(routes_path, json.dumps(payload, indent=1))
    return str(routes_path)


def _write_scans(areas, chunk_files, chunk_tokens, stamp, out_dir, summary, routes_file=""):
    """Writes scan-<area>[-<n>].json, one per mapper (none for an area with nothing to read: it is settled, and
    out_dir is made only for a file), and adds each area's counts to the summary."""
    for a, entries in areas.items():
        chunks = _chunk(entries, chunk_files, chunk_tokens)
        info = []
        for n, chunk in enumerate(chunks, 1):
            suffix = "" if len(chunks) == 1 else f"-{n}"
            data: dict[str, Any] = {
                "scan_id": f"{a}{suffix}-{stamp}",
                "area": a,
                "repos": [{k: v for k, v in r.items() if k not in ("sizes", "hashes", "filtered")} for r in chunk],
            }
            if routes_file and a in ("frontend", "tests"):
                data["routes_file"] = routes_file
            scan_file = out_dir / f"scan-{a}{suffix}.json"
            files = sum(len(r["files"]) for r in chunk)
            if files:
                out_dir.mkdir(parents=True, exist_ok=True)
                core.write(scan_file, json.dumps(data, indent=1))
                info.append(
                    {
                        "scan_file": str(scan_file),
                        "scan_id": data["scan_id"],
                        "out": str(out_dir / f"code-map-{a}{suffix}.json"),
                        "files": files,
                    }
                )
        n = sum(len(r["files"]) for r in entries)
        tokens = sum(r["bytes"] for r in entries) // 4
        n_filt = sum(len(r.get("filtered") or ()) for r in entries)
        summary["areas"][a] = {
            "files": n,
            "deleted": sum(len(r["deleted"]) for r in entries),
            **({"filtered": n_filt} if n_filt else {}),
            "tokens": tokens,
            "needs_mapper": n > 0,
            "mappers": info,
        }
        summary["total_files"] += n
        summary["tokens"] += tokens


def _has_codemap_tables(con):
    if con is None:
        return False
    try:
        have = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('codemap','meta')")
        }
        return have == {"codemap", "meta"}
    except sqlite3.Error:
        return False


def codemap_preview(con, paths, out_dir, full=False):
    """Read-only preview (`qa-mem codemap-scan --dry-run`): scans `paths` and computes files, deleted, filtered and
    token estimates without writing the DB, deleting rows, or touching `out_dir`. Matches `codemap_scan`'s selection
    (twin reuse, loosened `devRoutes`, shell-menu route removals) in memory; `con` may be None or read-only."""
    db = con if _has_codemap_tables(con) else None
    agent = subagents.agent_payload("qa-mapper", core.config())
    summary: dict[str, Any] = {
        "dry_run": True,
        "incremental": False,
        "total_files": 0,
        "tokens": 0,
        "areas": {},
        "skipped": [],
        "agent": agent,
        "init_dir": str(Path(out_dir).resolve()),
    }
    repos = []
    for raw in paths:
        _scan_repo(raw, summary, repos)
    if db is not None:
        full = full or codemap.dev_routes_loosened(db, core.config(), record=False)
    twin_of = _reuse_twin(db, repos, summary, dry_run=True)
    clear_frontend, clear_tests = _preview_shell_remap(db, repos, twin_of)
    areas = _area_entries(
        db,
        repos,
        full,
        summary,
        preview={"twin_of": twin_of, "clear_frontend": clear_frontend, "clear_tests": clear_tests},
    )
    for a, entries in areas.items():
        n = sum(len(r["files"]) for r in entries)
        tokens = sum(r["bytes"] for r in entries) // 4
        n_filt = sum(len(r.get("filtered") or ()) for r in entries)
        summary["areas"][a] = {
            "files": n,
            "deleted": sum(len(r["deleted"]) for r in entries),
            **({"filtered": n_filt} if n_filt else {}),
            "tokens": tokens,
            "needs_mapper": n > 0,
            "mappers": [],
        }
        summary["total_files"] += n
        summary["tokens"] += tokens
    summary["remap"] = codemap.remap_notes(db, {r[0] for r in repos}) if db is not None else []
    return summary


def codemap_scan(con, paths, out_dir, full=False, stamp=None, chunk_files=CHUNK_FILES, chunk_tokens=CHUNK_TOKENS):
    """List the source files each qa-mapper must read and write <out_dir>/scan-<area>[-<n>].json (one per mapper; the
    project's qa-out/init/ unless --out names one).
    Incremental by content: per area and repo, a file is listed when its content differs from what was last mapped
    (new, edited, uncommitted), which also lists files whose map never landed. Files with
    rows that are gone or no longer this area's are listed as deleted. Whether routes moved is read from the route rows
    once a frontend map lands (codemap.check_routes): its file hashes go, so this scan lists those files again, and
    `remap` names why (notes of the scan before are cleared). Areas with nothing to read are settled here. Rows on mock and dev routes (codemap.dev_route) go; `dev_routes_dropped` lists
    those routes. Returns a summary dict for the skill (`init_dir`: the folder, where the maps go too; made only when a
    mapper has files to read, and removed when the old files it held were all and nothing is left to read)."""
    agent = subagents.agent_payload("qa-mapper", core.config())  # a config that can't run the mappers: nothing scanned
    stamp = stamp or datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(out_dir)
    cleared = _clear_old_scans(out_dir)
    summary: dict[str, Any] = {"incremental": False, "total_files": 0, "tokens": 0, "areas": {}, "skipped": []}
    summary["agent"] = agent  # each mapper's Agent call: subagent_type, model and effort
    summary["init_dir"] = str(out_dir.resolve())
    repos = []
    for raw in paths:
        _scan_repo(raw, summary, repos)
    with con:
        full = full or codemap.dev_routes_loosened(con, core.config())  # rows dropped before come back by a full pass
    _reuse_twin(con, repos, summary)
    # the menu first: a route it renames clears the hashes of the files its rows may sit on, and this scan lists them
    # (found by audit: applied after, a menu-only change took a second scan)
    _apply_shell_menu(con, repos)
    with con:  # a note of the last map's, or the menu's just now: this scan lists what it asked for
        con.executemany("DELETE FROM meta WHERE key=?", [(f"codemap_remap:{r[0]}",) for r in repos])
    areas = _area_entries(con, repos, full, summary)
    with con:
        summary["dev_routes_dropped"] = codemap.drop_dev_routes(con, core.config())
        codemap.drop_code_only_pages(con)
    need_routes = any(r["files"] for a in ("frontend", "tests") for r in areas[a])
    routes_file = _write_routes_file(repos, out_dir) if need_routes else ""
    if routes_file:
        summary["routes_file"] = routes_file
    _write_scans(areas, chunk_files, chunk_tokens, stamp, out_dir, summary, routes_file)
    summary["remap"] = codemap.remap_notes(con, {r[0] for r in repos})  # routes moved as an area settled: scan again
    if cleared and not summary["total_files"]:  # nothing for a mapper: the folder the old files left empty goes
        try:
            out_dir.rmdir()
        except OSError:
            pass
    return summary


def _chunk(entries, chunk_files, chunk_tokens):
    """Split an area's repo entries into mapper-sized chunks: as few as the limits allow (chunk_files files, chunk_tokens
    estimated tokens), filled evenly (47 files are 24 + 23, not 40 + 7); a file bigger than the limit is a chunk of its
    own. A chunked area is replaced file by file: each chunk re-maps its own files, and the deletions (files gone or no
    longer this area's) ride in the repo's first chunk, so chunks can be ingested in any order without wiping each
    other's rows."""
    left_files = sum(len(e["files"]) for e in entries)  # not yet in a closed chunk (the open one's included)
    left_bytes = sum(e["sizes"].get(rel, 0) for e in entries for rel in e["files"])
    if left_files <= chunk_files and left_bytes // 4 <= chunk_tokens:
        return [entries]
    n = max(-(-left_files // chunk_files), -(-left_bytes // 4 // chunk_tokens))  # ceilings: the chunks needed
    chunks, cur, n_files, n_bytes = [], [], 0, 0

    def part_for(e, first):
        part = next((x for x in cur if x["path"] == e["path"]), None)
        if part is None:
            part = {
                "path": e["path"],
                "commit": e["commit"],
                "full": False,
                "files": [],
                "deleted": e["deleted"] if first else [],
                "bytes": 0,
            }
            cur.append(part)
        return part

    for e in entries:
        first = True
        if not e["files"]:
            part_for(e, True)
            continue
        for rel in e["files"]:
            size = e["sizes"].get(rel, 0)
            share = max(1, n - len(chunks))  # the open chunk takes 1/share of what is left
            if n_files and (
                n_files + 1 > min(chunk_files, -(-left_files // share))
                or (n_bytes + size) // 4 > chunk_tokens
                or n_bytes + size / 2 > left_bytes / share  # most of this file lies past the share: the next chunk's
            ):
                chunks.append(cur)
                left_files, left_bytes = left_files - n_files, left_bytes - n_bytes
                cur, n_files, n_bytes = [], 0, 0
            part = part_for(e, first)
            first = False
            part["files"].append(rel)
            part["bytes"] += size
            n_files += 1
            n_bytes += size
    if cur:
        chunks.append(cur)
    return chunks
