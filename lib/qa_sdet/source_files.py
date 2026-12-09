"""Which source files may be read and how: the secret paths and names never read, the folders a scan skips, the one
classifier of a file name (`classes`: secret, generated, test, noise, config, backend, walked and the rest of
`CLASSES`), the server signals the scanner and the consumer finder share (`EXPRESS_RECEIVERS`, `GRAPHQL_SERVER`), and the
readers every source walk shares (`rel_files`, `decode_source`). No DB, no code map: `scan`, `consumers`, `trace_memory`
and `bug_ticket` read source through it."""

from __future__ import annotations

import os
import re

from . import core

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Collection, Iterator
    from pathlib import Path

MAX_FILE_BYTES = 400_000  # bigger files are generated or data, not hand-written source
SECRET_HOME_PATHS = (  # the guard's own list (tests/test_guard.py LibMirrorsGuard pins the two)
    ".ssh .aws .azure .config/gcloud .kube .docker .gnupg .password-store .config/gh .git-credentials "
    ".claude/.credentials.json .local/share/keyrings .mozilla .config/google-chrome .config/chromium"
).split()
SECRET_DIRS = {".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".password-store"}  # anywhere in a path
# Never read: secret stores and keys (source files are judged on content; literal secrets are scrubbed at ingest).
SECRET_FILE_RE = re.compile(
    r"(?i)^\.env|\.(pem|key|p12|pfx|jks|keystore|crt|cer|kdbx)$|^secrets?\.(json|ya?ml|env|"
    r"properties|ini|toml|txt|xml)$|^credentials?\.(json|xml|ya?ml|ini|toml|txt)$|"
    r"^id_(rsa|ed25519|ecdsa|dsa)|^\.(npmrc|netrc|pgpass|pypirc|dockercfg)$|^appsettings\.\w+\.json$|"
    r"^secrets?\.(py|rb|php|go|java|kt|cs)$|^credentials?\.(py|rb|php|go)$|^wp-config\.php$|"
    r"^(secrets?|credentials?)\.(ts|tsx|js|jsx|mjs|cjs|vue|svelte)$"
)
SCAN_SKIP_DIRS = {
    "node_modules",
    ".git",
    "dist",
    "build",
    "out",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".angular",
    "coverage",
    "vendor",
    "__pycache__",
    ".venv",
    "venv",
    "target",
    "bin",
    "obj",
    ".cache",
    ".turbo",
    "storybook-static",
    "qa-out",
    ".playwright-cli",
    ".playwright-mcp",
    ".idea",
    ".vscode",
}
# folders named like a page of the app (/vendor, /build, /coverage) are routes inside these, not build output
ROUTE_NAMED_DIRS = {"dist", "build", "out", "target", "bin", "obj", "vendor", "coverage"}
ROUTE_ROOT_DIRS = {"app", "pages", "routes", "views", "screens"}  # where file-system routing starts
FRONTEND_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte", ".html"}
BACKEND_SUFFIXES = {".py", ".java", ".kt", ".cs", ".go", ".rb", ".php"}
GRAPHQL_SUFFIXES = {".graphql", ".gql"}  # a schema (SDL) or an operation document
# the modules the consumer finder parses, exact case: its imports resolve them by their exact names
WALKED_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
UI_SUFFIXES = {".jsx", ".tsx", ".vue", ".svelte"}
UI_COMPONENT_RE = re.compile(r"\.component\.(ts|html)$")  # an Angular component's class or template
GENERATED_FILE_RE = re.compile(
    r"(?i)\.min\.(js|css)$|\.map$|^(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|"
    r"composer\.lock|Gemfile\.lock|poetry\.lock|Cargo\.lock)$|\.(bundle|chunk)\.js$|\.d\.ts$|"
    r"\.generated\.|\.g\.(ts|cs)$"
)
# a test folder by its whole name, its separators dropped (`__tests__`, `page-objects`, `qa-automation`), and the kinds
# of test a `<kind>-test` folder holds
TEST_FOLDERS = {
    "test", "tests", "spec", "specs", "cypress", "playwright", "selenium", "pageobject", "pageobjects", "pom",
    "automation", "qaautomation", "uiautomation", "testautomation",
}  # fmt: skip
TEST_KINDS = {"unit", "integration", "ui", "api", "acceptance", "functional", "smoke", "regression", "component"}
TEST_NAME_RE = re.compile(r"(?i)\.(spec|test|cy|e2e|po)\.\w+$")
NOISE_FILE_RE = re.compile(
    r"(?i)\.(stories|story|fixtures?|mocks?)\.\w+$|(^|/)(__mocks__|mocks|__fixtures__|test-utils|"
    r"testing)/|(^|/)setupTests\.\w+$"
)
SPEC_VERSION_RE = re.compile(
    r"(?m)(?:^\s*['\"]?(openapi|swagger)['\"]?\s*:\s*['\"]?\d)|(?:[{,]\s*\"(openapi|swagger)\"\s*:\s*\"\d)"
)
CONFIG_FILE_RE = re.compile(
    r"(?i)(^|/)(application|bootstrap)[\w.-]*\.(ya?ml|properties)$|(^|/)docker-compose[\w.-]*\.ya?ml$|"
    r"(^|/)values[\w.-]*\.ya?ml$|"
    r"\.tfvars$|(^|/)config\.(json|ya?ml)$|(^|/)(next|nuxt|vite|vitest|vue|svelte|astro|remix|webpack|jest|eslint|"
    r"tailwind|postcss|babel|prettier|rollup|esbuild|tsup|playwright|cypress|karma|stylelint|craco|rspack)"
    r"\.config\.\w+$|"
    r"(^|/)environments?/environment[\w.-]*\.ts$|(^|/)(config|configuration|settings|secrets?|"
    r"credentials?)\.(js|ts|mjs|cjs)$|(^|/)config/(default|production|development|staging|local|test|"
    r"custom-environment-variables)[\w.-]*\.(js|ts|mjs|cjs)$"
)
CONFIG_SECRET_RE = re.compile(
    r"(?:\b|(?<=[a-z])(?=[A-Z])|(?<=_))(?i:secret\w*|pass(word|wd|phrase)?|pwd|private_?key\w*|api_?key\w*|\w*token)"
    r"['\"]?\s*[:=]\s*['\"][^'\"\s]{6,}['\"]"
)  # in a config/ folder: a literal credential, its word alone or ending a name (jwtSecret, DB_PASSWORD)
# where a JS/TS file is server code: a framework's API route (Next pages/api and route.ts, SvelteKit +server, Nuxt
# server/), or a server's own folder. Elsewhere a JS server file goes to the frontend mapper, which writes page `*` rows
SERVER_PATH_RE = re.compile(
    r"(?i)(^|/)(server|backend|controllers?|middlewares?)/|(^|/)(pages/api/|app/(.*/)?route\.(ts|js)$|"
    r"[^/]*\+server\.(ts|js)$)"
)
# Server signals in a file's text that the scanner (scan.SERVER_RE) and the consumer finder (a route a handler defines,
# a GraphQL resolver) both read, written once. The receivers of an express-style route: `router.get('/x', ...)`.
EXPRESS_RECEIVERS = r"router|app|server|fastify|v1|api_router|blueprint"
GRAPHQL_SERVER = (  # a C# (HotChocolate, GraphQL.NET) or Spring GraphQL resolver
    r"\[(?:Query|Mutation|Subscription|ExtendObject|Object)Type\b|\bOperationTypeNames\.|\[GraphQLName\b|"
    r"\b(?:Object|InputObject|Interface)GraphType\b|\bObjectType<|\bHotChocolate\b|@(?:Query|Mutation|Schema)Mapping\b"
)

Roots = tuple[str, str, str, list[str]]  # home, the data folder, the config folder, the secret folders (all real)


# ---------- secret paths
def under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def forbidden_roots() -> Roots:
    home = os.path.realpath(os.path.expanduser("~"))
    data = os.path.realpath(core.DATA_DIR)
    cfg_dir = os.path.realpath(core.CONFIG.parent)
    secrets = [os.path.realpath(os.path.join(home, rel)) for rel in SECRET_HOME_PATHS]
    return home, data, cfg_dir, secrets


def repo_forbidden(real_repo: str, roots: Roots | None = None) -> bool:
    """A folder never read as a repo: /, home, qa-sdet's data or config, a credential folder, or one holding them."""
    home, data, cfg_dir, secrets = roots or forbidden_roots()
    if real_repo in ("/", home):
        return True
    if under(real_repo, data) or under(data, real_repo):
        return True
    if cfg_dir not in ("/", home) and under(real_repo, cfg_dir):
        return True
    return any(under(real_repo, s) or under(s, real_repo) for s in secrets)


def file_forbidden(real_file: str, roots: Roots | None = None) -> bool:
    """A file inside qa-sdet's data or config, or a credential folder of home."""
    home, data, cfg_dir, secrets = roots or forbidden_roots()
    if under(real_file, data):
        return True
    if cfg_dir not in ("/", home) and under(real_file, cfg_dir):
        return True
    return any(under(real_file, s) for s in secrets)


def is_secret_path(path: str | Path) -> bool:
    """A file never read: a secret store by name, in a credential folder anywhere, or one file_forbidden names."""
    real = os.path.realpath(path)
    return bool(
        SECRET_FILE_RE.search(os.path.basename(real)) or SECRET_DIRS & set(real.split(os.sep)) or file_forbidden(real)
    )


def has_symlink_component(real_repo: str, rel: str) -> bool:
    cur = real_repo
    for part in rel.split("/"):
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return True
    return False


# ---------- walking and reading source
def skipped(rel: str, is_dir: bool = False) -> bool:
    """Whether a path (relative, '/'-separated) lies in a folder the scan skips (SCAN_SKIP_DIRS). Not a source file of a
    page folder under a routing folder: `app/vendor/page.tsx` is the /vendor page, not vendor code."""
    parts = rel.split("/") if is_dir else rel.split("/")[:-1]
    page_code = is_dir or os.path.splitext(rel)[1] in FRONTEND_SUFFIXES
    routed = False
    for part in parts:
        if part in SCAN_SKIP_DIRS and not (routed and page_code and part in ROUTE_NAMED_DIRS):
            return True
        routed = routed or part in ROUTE_ROOT_DIRS
    return False


def rel_files(root: str) -> Iterator[str]:
    """Relative paths of regular files under root. In a git repo: tracked and untracked-but-not-ignored files, the
    same set incremental scans see (so ignored generated code is never mapped); otherwise a walk of the tree."""
    listed = core.git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    rels = [rel.rstrip("/") for rel in (listed or "").split("\0") if rel and os.path.normpath(rel) != "."]
    if rels:  # (nothing listed: not a repo, or a folder a parent repo ignores: walk it)
        for rel in rels:
            if not (rel.isprintable() and rel.encode("utf-8", "ignore").decode() == rel):
                continue  # a name the DB can't hold: skipped (including submodules under such a dir)
            if os.path.isdir(os.path.join(root, rel)) and not os.path.islink(os.path.join(root, rel)):
                # (an empty, uninitialised submodule lists nothing of its own: git answers for the parent there)
                if not skipped(rel, True) and os.path.exists(os.path.join(root, rel, ".git")):
                    yield from (f"{rel}/{sub}" for sub in rel_files(os.path.join(root, rel)))  # a submodule's own
            elif not skipped(rel):
                yield rel
        return
    for dirpath, dirs, files in os.walk(root):
        routed = bool(ROUTE_ROOT_DIRS & set(os.path.relpath(dirpath, root).split(os.sep)))  # files are judged below
        dirs[:] = [
            d for d in dirs if (d not in SCAN_SKIP_DIRS or (routed and d in ROUTE_NAMED_DIRS)) and not d.startswith(".")
        ]
        for d in [d for d in dirs if os.path.exists(os.path.join(dirpath, d, ".git"))]:
            dirs.remove(d)  # a repo inside a plain folder: its files as git lists them (its ignores hold)
            sub = os.path.join(dirpath, d)
            prefix = os.path.relpath(sub, root).replace(os.sep, "/")
            if not os.path.islink(sub) and prefix.isprintable() and prefix.encode("utf-8", "ignore").decode() == prefix:
                yield from (f"{prefix}/{rel}" for rel in rel_files(sub))
        for name in files:
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            if rel.isprintable() and rel.encode("utf-8", "ignore").decode() == rel and not skipped(rel):
                yield rel


def decode_source(data: bytes) -> str:
    """Source text: UTF-16/32 when a BOM says so (Visual Studio can save .cs that way), else UTF-8 (BOM dropped); bytes
    that don't decode are dropped (a Latin-1 file still classifies by its ASCII)."""
    for bom, enc in (
        (b"\xff\xfe\0\0", "utf-32"),
        (b"\0\0\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ):
        if data.startswith(bom):
            return data.decode(enc, "ignore")
    return data.decode("utf-8-sig", "ignore")


# ---------- file-name rules
CLASSES = (  # what classes() can say a file is, each by its name or path alone
    "secret",  # a secret store or key (SECRET_FILE_RE): never read
    "generated",  # a lockfile, bundle, minified or source-map file, a declaration, codegen output
    "declaration",  # a TypeScript declaration (.d.ts, exact case as WALKED_SUFFIXES): types, no code
    "config",  # app, build or deploy configuration (CONFIG_FILE_RE)
    "test-name",  # a test or page object by its name (TEST_NAME_RE: .spec., .test., .cy., .e2e., .po.)
    "test-path",  # in a folder named as a test folder, or named as a test itself (tests_path)
    "noise",  # a story, fixture, mock or test helper (NOISE_FILE_RE)
    "ui",  # a UI component file by its type: .jsx, .tsx, .vue, .svelte, an Angular .component.ts or .html
    "frontend",  # a frontend-language file (FRONTEND_SUFFIXES, any case)
    "walked",  # a module the consumer finder parses (WALKED_SUFFIXES, exact case)
    "backend",  # backend-language source (BACKEND_SUFFIXES, any case), not a .blade.php template
    "graphql",  # a GraphQL schema or operation document (GRAPHQL_SUFFIXES, any case)
    "server-path",  # in a server's folder, or a framework's API route file (SERVER_PATH_RE)
)


def classes(rel: str, folder: str = "", among: Collection[str] = CLASSES) -> frozenset[str]:
    """Which CLASSES a source file is in, by its name alone, never its content; only those `among` are asked (a reader
    names the classes it reads, and a walk over every file of a repo runs no rule it ignores). rel: '/'-separated,
    relative to the folder read; folder: that folder's own name, which counts as a segment of the path for test-path and
    server-path (the scanner gives it: a folder given as `e2e/` is tests; the consumer finder for server-path alone)."""
    name = rel.rsplit("/", 1)[-1]
    suffix = os.path.splitext(name)[1].lower()
    rules = {
        # by its name, or in a credential folder anywhere (found by the code audit: codemap-scan opened and listed
        # `deploy/.aws/handler.py`, which is_secret_path never reads)
        "secret": lambda: SECRET_FILE_RE.search(name) or SECRET_DIRS & set(rel.split("/")[:-1]),
        "generated": lambda: GENERATED_FILE_RE.search(name),
        "declaration": lambda: name.endswith(".d.ts"),
        "config": lambda: CONFIG_FILE_RE.search(rel),
        "test-name": lambda: TEST_NAME_RE.search(name),
        "test-path": lambda: tests_path(f"{folder}/{rel}" if folder else rel),
        "noise": lambda: NOISE_FILE_RE.search(f"/{rel}"),
        "ui": lambda: suffix in UI_SUFFIXES or UI_COMPONENT_RE.search(name),
        "frontend": lambda: suffix in FRONTEND_SUFFIXES,
        "walked": lambda: name.endswith(WALKED_SUFFIXES),
        "backend": lambda: suffix in BACKEND_SUFFIXES and not name.endswith(".blade.php"),
        "graphql": lambda: suffix in GRAPHQL_SUFFIXES,
        "server-path": lambda: SERVER_PATH_RE.search(f"/{folder}/{rel}"),
    }
    return frozenset(c for c in among if rules[c]())


def _words(name: str) -> list[str]:
    """A name's words, lower case: `UiTests` and `ui-tests` are ui, tests."""
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name)]


def test_folder(seg: str) -> bool:
    """A folder named as a test folder as a whole: one of TEST_FOLDERS whatever its separators (`__tests__`,
    `page-objects`, `qa-automation`), one ending in `tests` (`ui-tests`, `UiTests`, `Orders.IntegrationTests`), a kind
    of test (`integration-test`), or one naming e2e; never a feature folder with a test word in it (`speed-test`,
    `TestResults`)."""
    words = _words(seg)
    return bool(words) and (
        "".join(words) in TEST_FOLDERS
        or words[-1] == "tests"
        or (len(words) == 2 and words[1] == "test" and words[0] in TEST_KINDS)
        or "e2e" in seg.lower()
    )


def test_file_name(name: str) -> bool:
    """A file named as a test: a test word between its dots (`Form.test.tsx`, `a.e2e.ts`), a `test_`/`_test`/`_spec`
    name (`test_zones.py`, `zones_test.go`), a name ending in `Tests` (`OrdersTests.cs`, `setupTests.js`), or backend
    source ending in `Test` (`OrdersTest.java`); never a component with a test word in its name (`SelfTest.tsx`,
    `ProductSpecs.tsx`)."""
    stem, *inner = name.split(".")[:-1] or [name]
    low = stem.lower()
    words = _words(stem)
    return bool(
        {p.lower() for p in inner} & {"test", "tests", "spec", "specs", "e2e"}
        or low.startswith("test_")
        or low.endswith(("_test", "_tests", "_spec"))
        or words[-1:] == ["tests"]
        or (words[-1:] == ["test"] and os.path.splitext(name)[1].lower() in BACKEND_SUFFIXES)
    )


def tests_path(path: str) -> bool:
    """A test's path: a folder named as a test folder (test_folder) or a file named as a test (test_file_name); a test
    word inside an app component's or feature folder's name is none (inspections, LatestIncidents, speedtest,
    SelfTest.tsx, TestResults/, #215)."""
    *folders, name = path.split("/")
    return any(test_folder(seg) for seg in folders) or test_file_name(name)


def shell_menu(rel: str, text: str) -> bool:
    """The app shell's menu config (a config.json with a nav of module urls and keys). Not credentials: no secret
    words. Not an API spec that merely has module and key properties (openapi-config.json). Not a test's stub of it
    (cypress/fixtures/config.json, __mocks__/): its module urls would bind the shell routes instead."""
    return (
        rel.endswith("config.json")
        and not tests_path(rel)
        and not NOISE_FILE_RE.search(f"/{rel}")
        and '"module"' in text
        and '"key"' in text
        and '"nav"' in text
        and not CONFIG_SECRET_RE.search(text)
        and not SPEC_VERSION_RE.search(text[:4000])
    )
