"""Bounded multi-hop backend & schema chaser for `qa-mem consumers --down` (ADR 0014): given a frontend component's
GraphQL operations, REST endpoints and capability/version fields, chases the ~6-hop backend chain across cloned
`sourceRoots` / `--workspace` repos without requiring all repos to be `qa-init`-indexed. Pure Python stdlib + `git grep`
(with Python fallback); strictly secret-safe through `source_files`."""

from __future__ import annotations

import os
import re
import stat
import subprocess
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from . import core, source_files

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Mapping, Sequence

    from .contracts import JsonObj

MAX_HOPS = 6
MAX_FILES = 25
MAX_WORKERS = 6
MAX_UNRESOLVED = 12
MAX_REPOS = 40
GIT_TIMEOUT_S = 8
_TERM_CHUNK = 24
_REPO_MARKERS = frozenset(
    {
        "package.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "go.mod",
        "cargo.toml",
        "pyproject.toml",
        "setup.py",
        "gemfile",
        "composer.json",
    }
)

_ALLOWED_SUFFIXES = source_files.BACKEND_SUFFIXES | source_files.GRAPHQL_SUFFIXES | {".json"}
_SKIP_JSON = {
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "jsconfig.json",
    "composer.json",
    "manifest.json",
    "biome.json",
    "launchsettings.json",
    "global.json",
    "omnisharp.json",
}

_MIGRATION_RE = re.compile(
    r"(?i)(?:^|/)(?:migrations?|db/migrate|flyway|liquibase|seeds?|seeding)/|"
    r"(?:migration|modelsnapshot|designer)\.cs$|\d{10,14}_[^/]+\.(?:cs|sql|java|py|rb|go)$"
)
_GENERIC_STEMS = frozenset(
    "create update delete remove search status detail details items config configs values index list query health "
    "groups settings common shared default".split()
)
_KIND_RANK = {
    "resolver": 0,
    "controller": 1,
    "validator": 2,
    "capability": 3,
    "schema": 3,
    "service": 4,
    "client": 5,
    "backend": 6,
}

_GQL_SERVER_RE = re.compile(source_files.GRAPHQL_SERVER)
_CTRL_ATTR_RE = re.compile(
    r"\[(?:Route|Http(?:Get|Post|Put|Patch|Delete))\s*\(\s*\"([^\"]+)\""
    r"|@(?:Request|Get|Post|Put|Patch|Delete)Mapping\s*\([^)]*\"([^\"]+)\""
    r"|\.Map(?:Get|Post|Put|Patch|Delete|Methods)\s*\(\s*\"([^\"]+)\""  # a minimal-API endpoint
)
# a code-first GraphQL type with no attribute: `class Mutation`, `class DeviceMutations`, `class ZoneResolvers`
_GQL_CLASS_RE = re.compile(r"\bclass\s+(?:Mutation|Query|Subscription|\w+(?:Mutations|Queries|Resolvers?))\b")
_OUTBOUND_ROUTE_RE = re.compile(
    r"(?:\[(?:Get|Post|Put|Patch|Delete)\s*\(\s*\"([^\"]+)\")"
    r"|(?:(?:Get|Post|Put|Patch|Delete)(?:AsJson|FromJson)?Async|SendAsync|Request|fetch|axios\.\w+)\s*\(\s*\$?\"([^\"]+)\""
    r"|\"((?:/?api|/?v\d+)/[A-Za-z0-9_/{}.-]{3,})\""
)
_DYNAMIC_CALL_RE = re.compile(
    r"(?:Get|Post|Put|Patch|Delete)(?:AsJson|FromJson)?Async\s*\(\s*(?:\$\"\{[^/\"]+\}\"|([a-z_]\w*)\s*[,)+])"
)
_INJECTED_FIELD_RE = re.compile(
    r"\b(?:(?:private|protected|internal)\s+(?:readonly\s+|final\s+)*|(?:readonly|final)\s+)"
    r"(I?[A-Z]\w*(?:Service|Client|Api|Validator|Handler|Provider|Repository))\b"
)
_INJECTED_PARAM_RE = re.compile(
    r"[(,]\s*(?:\[[^\]]+\]\s*|@\w+(?:\([^)]*\))?\s*|final\s+)*"
    r"(I?[A-Z]\w*(?:Service|Client|Api|Validator|Handler|Provider|Repository))\s+[a-z_]\w*\b"
)
_DTO_TYPE = r"([A-Z]\w*(?:Request|Command|Input|Dto|Payload|Query))"
_DTO_DIRECT_RE = re.compile(
    rf"(?:\[FromBody\]\s*|@RequestBody\s+|@Valid\s+|Validate(?:AndThrow)?Async?\s*\(\s*)"
    rf"(?:\[[^\]]+\]\s*|@\w+(?:\([^)]*\))?\s*)*{_DTO_TYPE}\b"
)
# a parameter marked as the request body is one whatever it is called (`[FromBody] ProgramRowBody body`)
_DTO_MARKED_RE = re.compile(
    r"(?:\[FromBody\]\s*|@RequestBody\s+|@Valid\s+)(?:\[[^\]]+\]\s*|@\w+(?:\([^)]*\))?\s*)*([A-Z]\w{3,})\s+[a-z_]\w*\b"
)
_NOT_A_DTO = frozenset(
    {
        "String",
        "Guid",
        "Boolean",
        "Integer",
        "Long",
        "Double",
        "Decimal",
        "Object",
        "List",
        "Dictionary",
        "JsonElement",
        "JObject",
        "IFormFile",
        "Stream",
    }
)
_DTO_SIG_RE = re.compile(
    r"\b(?:(?:public|private|protected|internal)\s+(?:(?:async|virtual|override|static|sealed)\s+)*"
    r"(?:Task|ValueTask|ActionResult|IActionResult|ResponseEntity|[A-Z]\w*)(?:<[^;{\n]{1,120}>)?\s+\w+\s*\(([^){;\n]{1,300})\))"
)
_DTO_NEW_RE = re.compile(rf"\bnew\s+{_DTO_TYPE}\s*[({{]")  # `mediator.Send(new RunZoneCommand(...))`
_DTO_IN_PARAMS_RE = re.compile(rf"(?<![A-Za-z0-9_]){_DTO_TYPE}\s+[a-z_]\w*\b")
_FLUENT_VAL_RE = re.compile(r"\bAbstractValidator\s*<\s*([A-Z]\w*)\s*>")
_CAP_ACCESS_RE = re.compile(r"\.\s*((?:Is|Can|Has|Supports|Allow|Enable|Requires)[A-Z]\w{2,})\b")
_FRAMEWORK_ACCESSORS = frozenset(
    {
        "IsValid",
        "IsNullOrEmpty",
        "IsNullOrWhiteSpace",
        "IsSuccessStatusCode",
        "IsCompleted",
        "IsCompletedSuccessfully",
        "IsFaulted",
        "IsCanceled",
        "IsCancelled",
        "IsEmpty",
        "IsPresent",
        "IsDefined",
        "IsEnabled",
        "IsAuthenticated",
        "IsInRole",
        "IsDigit",
        "IsLetter",
        "IsUpper",
        "IsLower",
        "IsWhiteSpace",
        "IsNaN",
        "IsInfinity",
        "IsFinite",
        "HasValue",
        "HasRows",
        "HasFlag",
        "HasChanges",
        "HasNext",
        "HasKey",
        "CanRead",
        "CanWrite",
        "CanSeek",
        "CanTimeout",
        "CanConvert",
        "CanBeCanceled",
        "EnableSensitiveDataLogging",
    }
)
_CAP_DECL_RE = re.compile(
    r"\b(?:public|internal)\s+(?:virtual\s+|override\s+)?bool(?:ean)?\s+"
    r"((?:Is|Can|Has|Supports|Allow|Enable|Requires|get(?:Is|Can|Has|Supports|Allow|Enable))\w+)\b"
)
_VERSION_SIG_RE = re.compile(
    r"\b(?:AtLeast|Version\.Parse|SemVersion|MinVersion|MinimumVersion|FirmwareVersion|SoftwareVersion|"
    r"unsupported version)\b|\bversion\b[^;\n]{0,40}(?:>=|<=|>|<)\s*['\"]?\d+\.\d+",
    re.I,
)
_VALIDATOR_SIG_RE = re.compile(
    r"\b(?:AbstractValidator<|RuleFor\s*\(|ProblemDetails|ValidationResult|FluentValidation)\b|"
    r"\[(?:Required|Range|StringLength|MaxLength|RegularExpression)\b|@(?:NotNull|NotBlank|Size|Min|Max|Valid)\b"
)
# what a validator's rules name: the field, a comparison it makes, the message it gives
_RULE_FIELD_RE = re.compile(r"\bRuleFor(?:Each)?\s*\(\s*\w+\s*=>\s*\w+\.([A-Z]\w*)")
_RULE_CHECK_RE = re.compile(r"\.([A-Z]\w*)\s*(>=|<=|==|!=|>|<)\s*(-?\d[\d.]*|null|true|false)\b")
_RULE_MESSAGE_RE = re.compile(r"\bWithMessage\s*\(\s*\$?\"([^\"]{3,120})\"")
MAX_RULES = 8
# who else uses what a chain reads (`shared`): the endpoints a file serves, and what a file that serves none stands behind
# what `served` reads: a C# attribute or Java annotation, a run of them, the class they head and the method they mark
_ATTR = r'\[(?:[^\[\]";{}]|"[^"]*")*\]|@\w+(?:\.\w+)*(?:\s*\((?:[^()"]|"[^"]*")*\))?'
_ATTR_RUN_RE = re.compile(rf"(?:(?:{_ATTR})\s*)+")
_CLASS_HEAD_RE = re.compile(
    rf"((?:(?:{_ATTR})\s*)*)(?:(?:public|internal|private|protected|sealed|abstract|partial|static|final)\s+)*"
    r"class\s+(\w+)"
)
_CONTROLLER_HEAD_RE = re.compile(r"\bRoute\s*\(|@RequestMapping\b|\bApiController\b|@(?:Rest)?Controller\b")
_ACTION_NAME_RE = re.compile(r"[^;{}()=]*?\b(\w+)\s*\(")
_CS_VERB_RE = re.compile(r'\bHttp(Get|Post|Put|Patch|Delete)\b(?:\s*\(\s*"([^"]*)")?')
_CS_ROUTE_RE = re.compile(r'\bRoute\s*\(\s*"([^"]*)"')
_SPRING_MAPPING_RE = re.compile(r'@(Get|Post|Put|Patch|Delete|Request)Mapping\b(?:\s*\(((?:[^()"]|"[^"]*")*)\))?')
_SPRING_PATH_RE = re.compile(r'\b(?:value|path)\s*=\s*\{?\s*"([^"]*)"|^\s*\{?\s*"([^"]*)"')
_SPRING_METHOD_RE = re.compile(r"\bRequestMethod\.(GET|POST|PUT|PATCH|DELETE)\b")
_MAP_VERB_RE = re.compile(r'\.Map(Get|Post|Put|Patch|Delete)\s*\(\s*"([^"]+)"')
_API_VERSION_RE = re.compile(r'\bApiVersion\s*\(\s*"?(\d+(?:\.\d+)?)')
_VERSION_TOKEN_RE = re.compile(r"\{\w+:apiVersion\}")
_VERSION_SEG_RE = re.compile(r"v\d+(?:\.\d+)?", re.I)
_STANDS_FOR_RE = re.compile(r"\b(?:IRequestHandler|INotificationHandler|AbstractValidator|IValidator)\s*<\s*([A-Z]\w*)")
_CLASS_NAME_RE = re.compile(r"\bclass\s+([A-Z]\w*)")
_PATH_PARAM_RE = re.compile(r":\w+|\{[^}]*\}|\*")
MAX_SHARED_TYPES = 6  # the injected types whose other users are looked up
MAX_SHARED_USERS = 6  # the serving files listed for one type
MAX_SHARED_SCAN = 30  # a type more files than this name is a hub: said, not listed
MAX_SHARED_BEHIND = 12  # the handlers, validators and services of one type whose callers are looked up
MAX_SERVED = 8  # the endpoints listed for one serving file
# injected framework types: no class of the app's to look for
_FRAMEWORK_TYPES = frozenset(
    "HttpClient IHttpClientFactory HttpClientHandler HttpMessageHandler DelegatingHandler IServiceProvider "
    "ServiceProvider RestClient WebClient".split()
)
_SCHEMA_SIG_RE = re.compile(r'"if"\s*:\s*\{[^}]{0,300}(?:version|firmware|protocol|software)', re.I | re.S)


@core.record
class ChaseQuery:
    """What the frontend component hands the backend chaser: GraphQL ops + root fields, REST paths, capability names."""

    operations: dict[str, tuple[str, ...]]  # {op_name: (root_fields...)}
    endpoints: tuple[str, ...] = ()  # ("POST /api/...", "/api/...")
    capability_fields: tuple[str, ...] = ()  # ("supportsQuickCommands", "firmwareVersion", ...)


def _looks_like_repo(path: str) -> bool:
    """Whether `path` is a real repo or source folder (not an empty directory under a sourceRoot): has `.git`, a
    project manifest, or at least one backend/schema source file."""
    if os.path.exists(os.path.join(path, ".git")):
        return True
    try:
        entries = list(os.scandir(path))
    except OSError:
        return False
    if not entries:
        return False
    for e in entries:
        low = e.name.lower()
        if low in _REPO_MARKERS or low.endswith((".sln", ".csproj", ".fsproj")):
            return True
    for _, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in source_files.SCAN_SKIP_DIRS]
        for fn in files:
            if os.path.splitext(fn)[1].lower() in _ALLOWED_SUFFIXES:
                return True
    return False


def _discover_repos_info(roots: Sequence[str], extra_repos: Sequence[str] = ()) -> tuple[list[str], int, list[str]]:
    """(repos, skipped_over_cap, missing_roots): secret-safe deduplicated real paths of real repos under `roots` (plus
    `extra_repos`), counting only real repos toward MAX_REPOS and tracking any missing root or repos past the cap."""
    forbidden = source_files.forbidden_roots()
    found: list[str] = []
    seen: set[str] = set()
    skipped = 0
    missing: list[str] = []

    def add(path: str, *, require_repo: bool = False) -> None:
        nonlocal skipped
        real = os.path.realpath(os.path.expanduser(path))
        if real in seen or not os.path.isdir(real) or source_files.repo_forbidden(real, forbidden):
            return
        if require_repo and not _looks_like_repo(real):
            return
        seen.add(real)
        if len(found) >= MAX_REPOS:
            skipped += 1
            return
        found.append(real)

    for r in extra_repos:
        add(r)
    for raw in roots:
        real = os.path.realpath(os.path.expanduser(raw))
        if not os.path.isdir(real):
            if raw not in missing:
                missing.append(raw)
            continue
        if source_files.repo_forbidden(real, forbidden):
            continue
        if os.path.exists(os.path.join(real, ".git")):
            add(real)
            continue
        try:
            entries = sorted(os.scandir(real), key=lambda e: e.name)
        except OSError:
            continue
        has_subdir = False
        for entry in entries:
            if entry.name.startswith(".") or entry.name in source_files.SCAN_SKIP_DIRS:
                continue
            if entry.is_dir(follow_symlinks=False):
                has_subdir = True
                add(entry.path, require_repo=True)
        if not has_subdir:
            add(real, require_repo=True)
    return found, skipped, missing


def discover_repos(roots: Sequence[str], extra_repos: Sequence[str] = ()) -> list[str]:
    """Secret-safe, deduplicated real paths of repos directly under `roots` (plus `extra_repos` and a root that is a
    repo itself), capped at MAX_REPOS."""
    return _discover_repos_info(roots, extra_repos)[0]


def _safe_backend_rel(repo: str, rel: str, forbidden: source_files.Roots) -> str | None:
    """Normalized POSIX relative path when `rel` is a readable, non-secret backend/graphql/schema file, else None."""
    rel = rel.replace("\\", "/").lstrip("./")
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        return None
    low_name = os.path.basename(rel).lower()
    ext = os.path.splitext(low_name)[1]
    if ext not in _ALLOWED_SUFFIXES:
        return None
    if ext == ".json" and (low_name in _SKIP_JSON or "lock" in low_name):
        return None
    if _MIGRATION_RE.search(rel):
        return None
    cls = source_files.classes(rel)
    if cls & {"secret", "generated", "test-name", "test-path", "noise"}:
        return None
    if source_files.has_symlink_component(repo, rel):
        return None
    full = os.path.join(repo, *rel.split("/"))
    try:
        st = os.lstat(full)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > source_files.MAX_FILE_BYTES:
        return None
    real_file = os.path.realpath(full)
    if not source_files.under(real_file, repo) or source_files.file_forbidden(real_file, forbidden):
        return None
    return rel


def _read_text(repo: str, rel: str) -> str:
    try:
        data = Path(repo, *rel.split("/")).read_bytes()
    except OSError:
        return ""
    return source_files.decode_source(data)


def _git_binary_backend_files(repo: str, forbidden: source_files.Roots) -> tuple[str, ...]:
    """Tracked backend/schema files that `git grep -I` skips as binary (e.g. UTF-16 `.cs` saved by Visual Studio)."""
    try:
        ls = subprocess.run(
            ["git", "-c", "core.quotePath=false", "-C", repo, "ls-files", "-z"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
        if ls.returncode != 0:
            return ()
        all_files = {p for p in ls.stdout.split("\0") if p and os.path.splitext(p)[1].lower() in _ALLOWED_SUFFIXES}
        if not all_files:
            return ()
        gr = subprocess.run(
            ["git", "-c", "core.quotePath=false", "-C", repo, "grep", "-z", "-l", "-I", "-F", "-e", ""],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
        if gr.returncode not in (0, 1):
            return ()
        text_files = {p for p in gr.stdout.split("\0") if p}
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(
        safe for rel in sorted(all_files - text_files) if (safe := _safe_backend_rel(repo, rel, forbidden)) is not None
    )


def _search_one_repo(
    repo: str,
    terms: tuple[str, ...],
    forbidden: source_files.Roots,
    utf16_cache: dict[str, tuple[str, ...]] | None = None,
) -> list[tuple[str, str]]:
    """[(repo, rel), ...] matching any fixed-string term in `terms` inside `repo`, using `git grep -c
    core.quotePath=false -z` when tracked (plus decoded fallback for UTF-16 tracked files) and `_python_grep`
    otherwise."""
    if not terms:
        return []
    hits: list[str] = []
    if os.path.exists(os.path.join(repo, ".git")):
        cmd = ["git", "-c", "core.quotePath=false", "-C", repo, "grep", "-z", "-l", "-I", "-F"]
        for t in terms:
            cmd += ["-e", t]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
            if r.returncode in (0, 1):
                hits = [p for p in r.stdout.split("\0") if p]
                bins = (
                    utf16_cache[repo]
                    if utf16_cache is not None and repo in utf16_cache
                    else _git_binary_backend_files(repo, forbidden)
                )
                if utf16_cache is not None and repo not in utf16_cache:
                    utf16_cache[repo] = bins
                for rel in bins:
                    text = _read_text(repo, rel)
                    if text and any(t in text for t in terms):
                        hits.append(rel)
            else:
                hits = _python_grep(repo, terms, forbidden)
        except (OSError, subprocess.SubprocessError):
            hits = _python_grep(repo, terms, forbidden)
    else:
        hits = _python_grep(repo, terms, forbidden)
    out: list[tuple[str, str]] = []
    for rel in dict.fromkeys(hits):
        safe = _safe_backend_rel(repo, rel, forbidden)
        if safe:
            out.append((repo, safe))
    return out


def _python_grep(repo: str, terms: tuple[str, ...], forbidden: source_files.Roots) -> list[str]:
    """Fallback fixed-string search over non-secret backend/schema files in `repo` when `git` is absent. Runs the full
    safety check (`_safe_backend_rel`: no symlinks, inside repo, non-secret, regular file <= MAX_FILE_BYTES) before
    reading any file (#83)."""
    matched: list[str] = []
    for rel in source_files.rel_files(repo):
        safe = _safe_backend_rel(repo, rel, forbidden)
        if not safe:
            continue
        text = _read_text(repo, safe)
        if text and any(t in text for t in terms):
            matched.append(safe)
    return matched


def _search_repos(
    repos: Sequence[str],
    terms: Iterable[str],
    forbidden: source_files.Roots,
    utf16_cache: dict[str, tuple[str, ...]] | None = None,
) -> list[tuple[str, str]]:
    clean = tuple(dict.fromkeys(t.strip() for t in terms if len(t.strip()) >= 4))
    if not clean or not repos:
        return []
    chunks = tuple(clean[i : i + _TERM_CHUNK] for i in range(0, len(clean), _TERM_CHUNK))

    def search_repo(repo: str) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        for chunk in chunks:
            found.extend(_search_one_repo(repo, chunk, forbidden, utf16_cache))
        return found

    if len(repos) == 1:
        return sorted(set(search_repo(repos[0])))
    out: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(repos))) as pool:
        for batch in pool.map(search_repo, repos):
            out.extend(batch)
    return sorted(set(out))


def _route_stems(path: str) -> list[str]:
    """Concrete multi-segment or distinctive route stems from an HTTP path or URL
    (`/api/v1/schedules/{id}/validate` -> `['schedules/validate', 'v1/schedules', 'schedules', 'validate']`,
    `/api/zones/{id}` -> `['api/zones', 'zones']`). Drops any URL scheme/host before extracting segments (#81, #82, #84)."""
    clean = re.sub(r"^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+", "", path.strip(), flags=re.I)
    if re.match(r"^[a-z][a-z0-9+.-]*://", clean, re.I):
        clean = urlsplit(clean).path
    clean = clean.split("?", 1)[0].split("#", 1)[0].strip("/")
    raw_segs = [s for s in clean.split("/") if s]
    is_meta = lambda s: bool(re.fullmatch(r"(?:api|v\d+|:\w+|\{[^}]+\}|\*)", s, re.I))
    segs = [s for s in raw_segs if not is_meta(s)]
    stems: list[str] = []
    if len(segs) >= 2:
        stems.append("/".join(segs[-2:]))
    # Preserve `api/<resource>` or `v<N>/<resource>` prefixes for short/ordinary REST resources (`api/zones`, `v1/users`)
    for i, s in enumerate(raw_segs):
        if i > 0 and not is_meta(s) and re.fullmatch(r"(?:api|v\d+)", raw_segs[i - 1], re.I) and len(s) >= 2:
            stems.append(f"{raw_segs[i - 1]}/{s}")
    for s in segs:
        if len(s) >= 4 and s.lower() not in _GENERIC_STEMS:
            stems.append(s)
    return list(dict.fromkeys(stems))


def _pascal(name: str) -> str:
    return name[0].upper() + name[1:] if name else ""


def _classify(rel: str, text: str) -> tuple[str, list[str]]:
    """(kind, signals) describing a matched backend or schema file."""
    signals: list[str] = []
    ext = os.path.splitext(rel)[1].lower()
    if ext == ".json":
        if _SCHEMA_SIG_RE.search(text):
            signals.append("version-schema")
        return "schema", signals
    if _VERSION_SIG_RE.search(text):
        signals.append("version-check")
    if _VALIDATOR_SIG_RE.search(text):
        signals.append("validator")
    caps = list(dict.fromkeys(_CAP_DECL_RE.findall(text)))[:4]
    for c in caps:
        signals.append(f"capability:{c}")
    if _FLUENT_VAL_RE.search(text) or "Validator" in os.path.basename(rel):
        return "validator", signals
    if _GQL_SERVER_RE.search(text) or _GQL_CLASS_RE.search(text):
        return "resolver", signals
    if _CTRL_ATTR_RE.search(text) or "Controller" in os.path.basename(rel):
        return "controller", signals
    if caps and ("Entity" in rel or "Model" in rel or "Dto" in rel or _VERSION_SIG_RE.search(text)):
        return "capability", signals
    if "Client" in os.path.basename(rel):
        return "client", signals
    if "Service" in os.path.basename(rel) or "Handler" in os.path.basename(rel):
        return "service", signals
    return ("capability" if caps else "backend"), signals


def _rules(text: str) -> list[str]:
    """What a validator checks, for its entry: the fields its rules name, the comparisons it makes and the messages it
    gives, each once, at most MAX_RULES: the planner reads what must be set without opening the file."""
    said = [m.group(1) for m in _RULE_FIELD_RE.finditer(text)]
    said += [f"{a} {op} {b}" for a, op, b in _RULE_CHECK_RE.findall(text)]
    said += [f'"{m}"' for m in _RULE_MESSAGE_RE.findall(text)]
    return list(dict.fromkeys(said))[:MAX_RULES]


def _extract_next_hops(
    repo: str,
    rel: str,
    text: str,
    unresolved: list[JsonObj],
) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """Return ([(search_term, why, same_repo_first), ...], [capability_props...]) from one backend file."""
    next_terms: list[tuple[str, str, bool]] = []
    cap_props: list[str] = []

    # Adapter A: outbound HTTP/REST routes -> controllers in sibling repos
    for m in _OUTBOUND_ROUTE_RE.finditer(text):
        raw = m.group(1) or m.group(2) or m.group(3) or ""
        for stem in _route_stems(raw):
            next_terms.append((stem, f"outbound route {core.short(raw, 60)} from {rel}", False))
    for m in _DYNAMIC_CALL_RE.finditer(text):
        if len(unresolved) < MAX_UNRESOLVED:
            line = text.count("\n", 0, m.start()) + 1
            unresolved.append(
                {
                    "kind": "dynamic-endpoint",
                    "repo": repo,
                    "file": rel,
                    "line": line,
                    "text": f"{rel}:{line} builds an outbound endpoint URL dynamically; read it manually",
                }
            )

    # Adapter B: constructor-injected services / clients / validators (all params + C# readonly + Java private final)
    base = os.path.splitext(os.path.basename(rel))[0]
    injected: list[str] = []
    for rx in (_INJECTED_FIELD_RE, _INJECTED_PARAM_RE):
        for m in rx.finditer(text):
            typ = m.group(1) or ""
            if typ and typ not in injected:
                injected.append(typ)
    for typ in injected:
        if typ == base or typ in _FRAMEWORK_TYPES:
            continue
        impl = typ[1:] if len(typ) > 2 and typ.startswith("I") and typ[1].isupper() else typ
        if impl == base:
            continue
        next_terms.append((f"class {impl}", f"injected {typ} from {rel}", True))
        if typ.endswith(("Client", "Api")):
            next_terms.append((f"interface {typ}", f"client {typ} from {rel}", False))

    # Adapter C: request DTOs -> FluentValidation and Bean/DataAnnotation validated DTO definitions
    dtos: list[str] = []
    for m in _DTO_DIRECT_RE.finditer(text):
        dto = m.group(1)
        if dto and dto not in dtos:
            dtos.append(dto)
    for m in _DTO_SIG_RE.finditer(text):
        for pm in _DTO_IN_PARAMS_RE.finditer(m.group(1)):
            dto = pm.group(1)
            if dto and dto not in dtos:
                dtos.append(dto)
    for m in _DTO_NEW_RE.finditer(text):
        if m.group(1) not in dtos:
            dtos.append(m.group(1))
    for m in _DTO_MARKED_RE.finditer(text):
        if m.group(1) not in dtos and m.group(1) not in _NOT_A_DTO:
            dtos.append(m.group(1))
    for dto in dtos:
        next_terms.append((f"AbstractValidator<{dto}>", f"validator for {dto} from {rel}", True))
        if dto != base:
            next_terms.append((f"class {dto}", f"validated DTO {dto} from {rel}", True))
            next_terms.append((f"record {dto}", f"validated DTO {dto} from {rel}", True))

    # Adapter D: capability property accesses -> entity getter definitions (skipping generic framework accessors)
    for prop in dict.fromkeys(_CAP_ACCESS_RE.findall(text)):
        if prop in _FRAMEWORK_ACCESSORS:
            continue
        cap_props.append(prop)
        next_terms.append((f"bool {prop}", f"capability property {prop} from {rel}", False))
    return next_terms, cap_props


def served(text: str) -> list[str]:
    """The endpoints a backend file serves, as `VERB /path`, in the order written: each controller's (a class with a
    route, `[ApiController]`, `@RestController` or a `Controller` name; one file may hold several) class route joined
    with each action's (`_action_routes`; `[controller]` and `[action]` read from the class and method names,
    `{version:apiVersion}` each `[ApiVersion]` the class declares, else the default 1), and a minimal API's `MapVerb`.
    A typed client's `[Get("...")]` calls one and serves none."""
    found = [(m.start(), m.group(1).upper(), m.group(2).strip("/")) for m in _MAP_VERB_RE.finditer(text)]
    heads = [
        m
        for m in _CLASS_HEAD_RE.finditer(text)
        if _CONTROLLER_HEAD_RE.search(m.group(1)) or m.group(2).endswith("Controller")
    ]
    starts = [h.start() for h in heads] + [len(text)]  # a controller's actions end where the next one starts
    for head, end in [(None, starts[0]), *zip(heads, starts[1:], strict=True)]:
        attrs, name = (head.group(1), head.group(2)) if head else ("", "")
        bases = [m.group(1) for m in _CS_ROUTE_RE.finditer(attrs)]
        bases += [_spring_path(m.group(2) or "") for m in _SPRING_MAPPING_RE.finditer(attrs) if m.group(1) == "Request"]
        versions = [v.removesuffix(".0") for v in _API_VERSION_RE.findall(attrs)] or ["1"]
        for run in _ATTR_RUN_RE.finditer(text, head.end() if head else 0, end):
            action = m.group(1) if (m := _ACTION_NAME_RE.match(text, run.end(), end)) else ""
            for verb, template, alone in _action_routes(run.group(0)):
                for base in [""] if alone else (bases or [""]):
                    path = "/".join(p.strip("/") for p in (base, template.lstrip("~")) if p.strip("/"))
                    if name:
                        path = re.sub(r"\[controller\]", name.removesuffix("Controller"), path, flags=re.I)
                    if action:
                        path = re.sub(r"\[action\]", action, path, flags=re.I)
                    for v in versions if _VERSION_TOKEN_RE.search(path) else [""]:
                        found.append((run.start(), verb, _VERSION_TOKEN_RE.sub(v, path)))
    out = dict.fromkeys(f"{verb} /{path.strip('/')}" for _, verb, path in sorted(found, key=lambda x: x[0]))
    return list(out)[:MAX_SERVED]


def _spring_path(args: str) -> str:
    """The path a Spring mapping's arguments give: `"/x"`, `value = "/x"`, `path = {"/x"}` (the first); '' for none."""
    m = _SPRING_PATH_RE.search(args)
    return (m.group(1) or m.group(2) or "") if m else ""


def _action_routes(run: str) -> list[tuple[str, str, bool]]:
    """(verb, template, stands alone) for each route one action's attributes give: ASP.NET's `[HttpVerb("t")]`, its
    `[Route("t")]` for a verb with no template of its own (GET with none: a route alone answers every verb), a
    template that starts with `/` or `~/` standing alone; Spring's `@VerbMapping` and `@RequestMapping` with its
    `RequestMethod`s (GET with none), joined to the class's."""
    out: list[tuple[str, str, bool]] = []
    routes = _CS_ROUTE_RE.findall(run)
    for verb, template in _CS_VERB_RE.findall(run) or ([("Get", "")] if routes else []):
        for t in [template] if template else routes or [""]:
            out.append((verb.upper(), t, t.startswith(("/", "~/"))))
    for m in _SPRING_MAPPING_RE.finditer(run):
        args = m.group(2) or ""
        verbs = (_SPRING_METHOD_RE.findall(args) or ["GET"]) if m.group(1) == "Request" else [m.group(1).upper()]
        out += [(verb, _spring_path(args), False) for verb in verbs]
    return out


def _path_words(endpoint: str) -> tuple[str, ...]:
    """An endpoint's fixed segments, lowercase: its method, parameters, wildcards and version (`v1`) left out."""
    path = re.sub(r"^[A-Za-z]+\s+", "", endpoint.strip()).split("?", 1)[0]
    return tuple(
        s.lower()
        for s in path.strip("/").split("/")
        if s and not _PATH_PARAM_RE.fullmatch(s) and not _VERSION_SEG_RE.fullmatch(s)
    )


def _own_chain(
    found: Sequence[JsonObj], query: ChaseQuery, leads: Mapping[tuple[str, str], Sequence[str]]
) -> list[JsonObj]:
    """The files the query's own requests reach, in the order read, judged by every lead that reached a file (`leads`,
    its first one `via`), not the first alone: a file an endpoint's words matched only when it serves that endpoint (a
    route stem alone names many files), one an operation or its field matched, and each file a lead from one of these
    reached, whichever lead found it first."""
    asked = [w for e in query.endpoints if (w := _path_words(e))]
    serves: dict[int, bool] = {}

    def serves_asked(i: int, e: JsonObj) -> bool:
        if i not in serves:
            routes = [w for r in served(_read_text(str(e["repo"]), str(e["file"]))) if (w := _path_words(r))]
            serves[i] = any(a[-len(w) :] == w or w[-len(a) :] == a for w in routes for a in asked)
        return serves[i]

    own = [False] * len(found)
    names: set[str] = set()
    grew = True
    while grew:  # a lead from a file read later makes an earlier one own: until nothing changes
        grew = False
        for i, e in enumerate(found):
            if own[i]:
                continue
            for via in dict.fromkeys([str(e["via"]), *leads.get((str(e["repo"]), str(e["file"])), ())]):
                if via.startswith("REST endpoint "):
                    ok = serves_asked(i, e)
                elif via.startswith("GraphQL "):
                    ok = True  # a resolver by its operation or field; never a capability word
                else:
                    ok = " from " in via and via.rsplit(" from ", 1)[-1] in names
                if ok:
                    own[i] = grew = True
                    names.add(str(e["file"]))
                    break
    return [e for i, e in enumerate(found) if own[i]]


def _shared(
    repos: Sequence[str],
    found: Sequence[JsonObj],
    query: ChaseQuery,
    leads: Mapping[tuple[str, str], Sequence[str]],
    forbidden: source_files.Roots,
    utf16_cache: dict[str, tuple[str, ...]],
) -> tuple[list[JsonObj], list[JsonObj]]:
    """Who else uses what the query's own chain reads: (entries, spots). For each type a file of the chain has injected
    (a rule's first), the other backend files that name it and serve endpoints, or that stand behind a file that does
    (a mediator handler or validator by its request type, a service by its class: one step). A page that calls one of
    those endpoints sets up, shows or picks the same record (consumers' `related_pages`). A type more than
    MAX_SHARED_SCAN files name is a hub: a spot, no entry."""
    texts: dict[tuple[str, str], str] = {}

    def text_of(repo: str, rel: str) -> str:
        if (repo, rel) not in texts:
            texts[(repo, rel)] = _read_text(repo, rel)
        return texts[(repo, rel)]

    def named(name: str, text: str) -> bool:
        return bool(re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", text))

    readers: dict[str, str] = {}  # an injected type -> the chain file that reads it
    for e in sorted(_own_chain(found, query, leads), key=lambda e: "validator" not in (e.get("signals") or ())):
        rel = str(e["file"])
        base = os.path.splitext(os.path.basename(rel))[0]
        for rx in (_INJECTED_FIELD_RE, _INJECTED_PARAM_RE):
            for m in rx.finditer(text_of(str(e["repo"]), rel)):
                typ = m.group(1)
                if typ != base and typ not in _FRAMEWORK_TYPES and not typ.endswith("Validator"):
                    readers.setdefault(typ, rel)
    types = list(readers)[:MAX_SHARED_TYPES]
    if not types:
        return [], []
    out: list[JsonObj] = []
    spots: list[JsonObj] = []
    for typ in types:
        reader = readers[typ]
        hits = _search_repos(repos, [typ], forbidden, utf16_cache)  # one search a type: a hub is known before a read
        users = (
            []
            if len(hits) > MAX_SHARED_SCAN
            else [(r, f) for r, f in hits if f != reader and named(typ, text_of(r, f))]
        )
        if len(hits) > MAX_SHARED_SCAN:
            said = f"{typ} (read by {reader}) is named by {len(hits)} files: too widely used to list who shares it"
            spots.append({"kind": "shared-hub", "file": reader, "text": said})
            continue
        impl = typ[1:] if len(typ) > 2 and typ.startswith("I") and typ[1].isupper() else typ
        serving: dict[tuple[str, str], str] = {}  # a serving file -> the file it stands in front of ('': itself)
        behind: dict[str, str] = {}  # a name to look up -> the file that stands behind it
        for r, f in users:
            text = text_of(r, f)
            if served(text):
                serving.setdefault((r, f), "")
                continue
            stands_for = _STANDS_FOR_RE.findall(text) or [
                n for n in _CLASS_NAME_RE.findall(text) if n not in (typ, impl)
            ]
            for name in stands_for[:2]:
                behind.setdefault(name, f)
        behind = dict(list(behind.items())[:MAX_SHARED_BEHIND])
        for r, f in _search_repos(repos, behind, forbidden, utf16_cache)[: 2 * MAX_SHARED_SCAN] if behind else ():
            text = text_of(r, f)
            if (r, f) in serving or f == reader or not served(text):
                continue
            if through := next((src for name, src in behind.items() if src != f and named(name, text)), ""):
                serving[(r, f)] = through
        for (r, f), through in sorted(serving.items(), key=lambda x: (x[0][1], x[0][0]))[:MAX_SHARED_USERS]:
            entry: JsonObj = {"type": typ, "read_by": reader, "repo": r, "file": f, "serves": served(text_of(r, f))}
            out.append({**entry, **({"through": through} if through else {})})
    return out, spots


def _seed_terms(query: ChaseQuery) -> list[tuple[str, str, int]]:
    """Initial Hop-1 search terms as `(term, why, tier)` (tier 0 strongest, 2 fallback)."""
    out: list[tuple[str, str, int]] = []
    for op, roots in query.operations.items():
        if len(op) >= 4:
            out.append((op, f"GraphQL operation {op}", 0))
        for rf in roots:
            if len(rf) >= 4:
                out.append((_pascal(rf), f"GraphQL field {_pascal(rf)}", 1))
                out.append((rf, f"GraphQL field {rf}", 1))
    for ep in query.endpoints:
        for stem in _route_stems(ep):
            out.append((stem, f"REST endpoint {ep}", 0 if "/" in stem else 1))
    for field in query.capability_fields:
        p = _pascal(field)
        if len(p) >= 5:
            out.append((f"bool {p}", f"capability field {field}", 0))
            out.append((field, f"capability/version field {field}", 2))
            if p != field:
                out.append((p, f"capability/version field {p}", 2))
    # Dedup keeping strongest tier (lowest number) and first reason
    best: dict[str, tuple[str, int]] = {}
    for term, why, tier in out:
        prev = best.get(term)
        if prev is None or tier < prev[1]:
            best[term] = (why, tier)
    return [(term, why, tier) for term, (why, tier) in best.items()]


def _rank_hop1(
    hits: Sequence[tuple[str, str]],
    seed_map: dict[str, tuple[str, int]],
) -> list[tuple[str, str, str, str, tuple[str, ...]]]:
    """Classify, filter out unanchored DTO/noise files, and rank Hop-1 candidates so real resolvers, controllers,
    validators, capability entities and version schemas are always dequeued ahead of generic matches. Each is
    (repo, rel, its best term, that term's lead, every seed lead that names it)."""
    scored: list[tuple[int, int, int, str, str, str, str, tuple[str, ...]]] = []
    for repo, rel in hits:
        text = _read_text(repo, rel)
        if not text:
            continue
        matched = [t for t in seed_map if t in text]
        if not matched:
            continue
        kind, signals = _classify(rel, text)
        if kind == "schema" and not signals and not any(w in rel.lower() for w in ("schema", "version", "firmware")):
            continue
        # Drop plain un-annotated DTO/model files on Hop 1 so unrelated services never fill the 25-file cap
        if kind == "backend" and not signals:
            continue
        matched.sort(key=lambda t: (seed_map[t][1], -len(t), t))
        best_term = matched[0]
        best_why, best_tier = seed_map[best_term]
        # Tier-2 bare capability strings require a capability, version or schema signal (never a generic validator hit)
        has_cap_sig = any(s.startswith("capability:") or s in ("version-check", "version-schema") for s in signals)
        if best_tier >= 2 and not has_cap_sig and kind not in ("capability", "schema"):
            continue
        whys = tuple(dict.fromkeys(seed_map[t][0] for t in matched))
        scored.append((best_tier, _KIND_RANK.get(kind, 6), -len(matched), rel, repo, best_term, best_why, whys))
    scored.sort()
    return [(repo, rel, term, why, whys) for _, _, _, rel, repo, term, why, whys in scored]


def _unanswered(
    query: ChaseQuery, seed_map: dict[str, tuple[str, int]], first: Sequence[tuple[str, str, str, str, tuple[str, ...]]]
) -> list[JsonObj]:
    """A spot for each GraphQL operation and REST endpoint of `query` that no kept hop-1 file names: without it the
    chase reads as complete while the chain to that call's server side was never started."""
    got = {t for repo, rel, *_ in first for t in seed_map if t in _read_text(repo, rel)}
    asked = [
        (f"GraphQL operation {op}", "resolver", {op, *roots, *map(_pascal, roots)})
        for op, roots in query.operations.items()
    ] + [(f"REST endpoint {ep}", "handler", set(_route_stems(ep))) for ep in query.endpoints]
    return [
        {"kind": "missing-implementation", "text": f"{what}: no {served_by} found in local sourceRoots"}
        for what, served_by, terms in asked
        if terms & seed_map.keys() and not terms & got
    ]


def chase(
    roots: Sequence[str],
    query: ChaseQuery,
    *,
    extra_repos: Sequence[str] = (),
    max_hops: int = MAX_HOPS,
    max_files: int = MAX_FILES,
) -> JsonObj:
    """Run bounded multi-hop backend tracing across `roots` (plus `extra_repos`) starting from `query`."""
    repos, skipped_repos, missing_roots = _discover_repos_info(roots, extra_repos)
    unresolved: list[JsonObj] = []
    for mr in missing_roots:
        if len(unresolved) < MAX_UNRESOLVED:
            unresolved.append({"kind": "missing-root", "text": f"source root not found: {mr}"})
    capped = skipped_repos > 0
    if skipped_repos and len(unresolved) < MAX_UNRESOLVED:
        unresolved.append(
            {
                "kind": "repo-cap",
                "text": f"skipped {skipped_repos} repo(s) past the {MAX_REPOS}-repo cap",
            }
        )
    if not repos:
        return {"repos_searched": [], "files": [], "unresolved": unresolved, "capped": capped}
    forbidden = source_files.forbidden_roots()
    seeds = _seed_terms(query)
    if not seeds:
        return {"repos_searched": repos, "files": [], "unresolved": unresolved, "capped": capped}

    found_order: list[JsonObj] = []
    visited: set[tuple[str, str]] = set()
    searched_terms: set[tuple[str, str]] = set()
    utf16_cache: dict[str, tuple[str, ...]] = {}
    queue: deque[tuple[str, str, int, str, str]] = deque()  # (repo, rel, hop, via, matched_term)
    leads: dict[tuple[str, str], list[str]] = {}  # a file -> every lead that reached it, not its first alone (#190)
    reached: dict[str, set[tuple[str, str]]] = {}  # a file's lead term -> the files its search kept

    # Hop 1 across all discovered repos, structurally filtered and ranked before enqueueing
    seed_map = {t: (why, tier) for t, why, tier in seeds}
    searched_terms.update(("*", t) for t in seed_map)
    first = _rank_hop1(_search_repos(repos, seed_map.keys(), forbidden, utf16_cache), seed_map)
    for repo, rel, hit_term, hit_why, whys in first:
        if (repo, rel) in visited:
            continue
        visited.add((repo, rel))
        leads[(repo, rel)] = list(whys)
        queue.append((repo, rel, 1, hit_why, hit_term))
    unresolved += _unanswered(query, seed_map, first)[: MAX_UNRESOLVED - len(unresolved)]

    while queue:
        repo, rel, hop, via, matched_term = queue.popleft()
        if len(found_order) >= max_files:
            capped = True
            if len(unresolved) < MAX_UNRESOLVED:
                unresolved.append(
                    {
                        "kind": "cap-reached",
                        "repo": repo,
                        "file": rel,
                        "text": f"backend chase hit the {max_files}-file cap before reading {rel} ({via})",
                    }
                )
            break
        text = _read_text(repo, rel)
        if not text:
            continue
        kind, signals = _classify(rel, text)
        found_order.append(
            {
                "repo": repo,
                "file": rel,
                "hop": hop,
                "kind": kind,
                "via": via,
                "matched_term": matched_term,
                **({"signals": signals} if signals else {}),
                **({"rules": rules} if "validator" in signals and (rules := _rules(text)) else {}),
            }
        )
        next_terms, _ = _extract_next_hops(repo, rel, text, unresolved)
        for term, why, same_only in next_terms:  # a lead searched before reaches what that search kept, from here too
            if ("*", term) in searched_terms or (same_only and (repo, term) in searched_terms):
                hits = reached.get(term, set())
                if same_only:  # the same repo's first; its siblings' only where the search falls back to them
                    probe = why.startswith(("validator for ", "validated DTO "))
                    hits = {h for h in hits if h[0] == repo} or (set() if probe else hits)
                for hit in hits - {(repo, rel)}:
                    leads.setdefault(hit, []).append(why)
        unseen_next = [
            (term, why, same_only)
            for term, why, same_only in next_terms
            if ("*", term) not in searched_terms and not (same_only and (repo, term) in searched_terms)
        ]
        if hop >= max_hops:
            if unseen_next:
                capped = True
                if len(unresolved) < MAX_UNRESOLVED:
                    unresolved.append(
                        {
                            "kind": "hop-cap",
                            "repo": repo,
                            "file": rel,
                            "text": f"backend chase hit the {max_hops}-hop cap at {rel} with {len(unseen_next)} unfollowed lead(s)",
                        }
                    )
            continue

        batch_same: dict[str, str] = {}
        batch_all: dict[str, str] = {}
        missing: list[tuple[str, str]] = []  # (what was not found, its lead's why)
        for term, why, same_only in unseen_next:
            if ("*", term) in searched_terms or (same_only and (repo, term) in searched_terms):
                continue
            searched_terms.add((repo if same_only else "*", term))
            if same_only:
                batch_same[term] = why
            else:
                batch_all[term] = why

        elsewhere: set[str] = set()  # the leads another file than the one being read names

        def enqueue(
            hits: list[tuple[str, str]],
            mapping: dict[str, str],
            next_hop: int,
            here: tuple[str, str] = (repo, rel),
            elsewhere: set[str] = elsewhere,
        ) -> set[str]:
            matched_terms: set[str] = set()
            ranked: list[tuple[int, int, int, str, str, str, str]] = []
            for r2, f2 in hits:
                t2 = _read_text(r2, f2)
                if not t2:
                    continue
                found_here = [t for t in mapping if t in t2]
                if not found_here:
                    continue
                k2, s2 = _classify(f2, t2)
                # Drop unanchored DTO/plain backend files on Hop 2+ too (#81), while keeping explicit injected class/interface
                # implementations and validated/versioned DTOs (#82).
                direct_impl = any(
                    t.startswith(("class ", "interface ")) and not mapping[t].startswith("validated DTO ")
                    for t in found_here
                )
                if k2 == "schema" and not s2 and not any(w in f2.lower() for w in ("schema", "version", "firmware")):
                    continue
                if k2 == "backend" and not s2 and not direct_impl:
                    continue
                matched_terms.update(found_here)
                if (r2, f2) != here:
                    elsewhere.update(found_here)
                    for t in found_here:
                        reached.setdefault(t, set()).add((r2, f2))
                        leads.setdefault((r2, f2), []).append(mapping[t])
                ranked.append(
                    (
                        _KIND_RANK.get(k2, 6),
                        0 if s2 else 1,
                        -len(found_here),
                        f2,
                        r2,
                        found_here[0],
                        mapping[found_here[0]],
                    )
                )
            ranked.sort()
            for _, _, _, f2, r2, term0, why0 in ranked:
                if (r2, f2) in visited:
                    continue
                visited.add((r2, f2))
                queue.append((r2, f2, next_hop, why0, term0))
            return matched_terms

        if batch_same:
            got_same = enqueue(_search_repos([repo], batch_same.keys(), forbidden, utf16_cache), batch_same, hop + 1)
            # Fall back to sibling repos for injected interfaces not implemented in the same repo (not optional validator/DTO probes)
            missed_same = {
                t: w
                for t, w in batch_same.items()
                if t not in got_same and not w.startswith(("validator for ", "validated DTO "))
            }
            if missed_same:
                other = [r for r in repos if r != repo]
                if other:
                    searched_terms.update(("*", t) for t in missed_same)
                got_sib = (
                    enqueue(_search_repos(other, missed_same.keys(), forbidden, utf16_cache), missed_same, hop + 1)
                    if other
                    else set()
                )
                missing += [(f"{missed_same[t]}: `{t}`", missed_same[t]) for t in missed_same if t not in got_sib]
        got_all = (
            enqueue(_search_repos(repos, batch_all.keys(), forbidden, utf16_cache), batch_all, hop + 1)
            if batch_all
            else set()
        )
        # a typed client is its interface alone (no class to find), and an outbound route no other file names leads
        # to no handler: said, so the chain never just ends
        found_clients = {f"injected {t.removeprefix('interface ')} from {rel}" for t in got_all}
        answered = {batch_all[t] for t in got_all & elsewhere}  # the file that names a route does not serve it
        answered |= {  # nor is a route this file serves itself an outbound call
            f"outbound route {core.short(r, 60)} from {rel}"
            for m in _CTRL_ATTR_RE.finditer(text)
            for r in m.groups()
            if r
        }
        missing = [m for m in missing if m[1] not in found_clients] + [
            (w, w) for w in dict.fromkeys(batch_all.values()) if w.startswith("outbound route ") and w not in answered
        ]
        for said, _ in missing[: MAX_UNRESOLVED - len(unresolved)]:
            unresolved.append(
                {
                    "kind": "missing-implementation",
                    "repo": repo,
                    "file": rel,
                    "text": f"{said} not found in local sourceRoots",
                }
            )

    shared, hubs = _shared(repos, found_order, query, leads, forbidden, utf16_cache)
    unresolved += hubs[: MAX_UNRESOLVED - len(unresolved)]
    return {
        "repos_searched": repos,
        "files": found_order,
        **({"shared": shared} if shared else {}),
        "unresolved": unresolved,
        "capped": capped,
    }
