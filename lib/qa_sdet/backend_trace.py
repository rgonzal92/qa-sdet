"""Bounded multi-hop backend & schema chaser for `qa-mem consumers --down` (ADR 0014): given a frontend component's
GraphQL operations, REST endpoints and capability/version fields, chases the ~6-hop backend chain across cloned
`sourceRoots` / `--workspace` repos without requiring all repos to be `qa-init`-indexed. Pure Python stdlib + `git grep`
(with Python fallback); strictly secret-safe through `source_files`."""

from __future__ import annotations

import os
import re
import subprocess
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import core, source_files

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Sequence

    from .contracts import JsonObj

MAX_HOPS = 6
MAX_FILES = 25
MAX_WORKERS = 6
MAX_UNRESOLVED = 12
MAX_REPOS = 40
GIT_TIMEOUT_S = 8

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
    "users groups settings common shared default".split()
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
)
_OUTBOUND_ROUTE_RE = re.compile(
    r"(?:\[(?:Get|Post|Put|Patch|Delete)\s*\(\s*\"([^\"]+)\")"
    r"|(?:(?:Get|Post|Put|Patch|Delete)(?:AsJson|FromJson)?Async|SendAsync|Request|fetch|axios\.\w+)\s*\(\s*\$?\"([^\"]+)\""
    r"|\"((?:/?api|/?v\d+)/[A-Za-z0-9_/{}.-]{3,})\""
)
_DYNAMIC_CALL_RE = re.compile(
    r"(?:Get|Post|Put|Patch|Delete)(?:AsJson|FromJson)?Async\s*\(\s*(?:\$\"\{[^/\"]+\}\"|([a-z_]\w*)\s*[,)])"
)
_INJECTED_RE = re.compile(
    r"\b(?:private\s+readonly|readonly|private|protected)\s+(I?[A-Z]\w*(?:Service|Client|Validator|Handler|Provider))\b"
    r"|\(\s*[^)]{0,240}\b(I?[A-Z]\w*(?:Service|Client|Validator|Handler|Provider))\s+[a-z_]\w*"
)
_DTO_PARAM_RE = re.compile(
    r"(?:\[FromBody\]\s*|@RequestBody\s+|Validate(?:AndThrow)?Async?\s*\(\s*|"
    r"Task<[^>]+>\s+\w+\s*\([^)]{0,120})([A-Z]\w*(?:Request|Command|Input|Dto|Payload|Query))\b"
)
_FLUENT_VAL_RE = re.compile(r"\bAbstractValidator\s*<\s*([A-Z]\w*)\s*>")
_CAP_ACCESS_RE = re.compile(r"\.\s*((?:Is|Can|Has|Supports|Allow|Enable|Requires)[A-Z]\w{2,})\b")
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
_SCHEMA_SIG_RE = re.compile(r'"if"\s*:\s*\{[^}]{0,300}(?:version|firmware|protocol|software)', re.I | re.S)


@core.record
class ChaseQuery:
    """What the frontend component hands the backend chaser: GraphQL ops + root fields, REST paths, capability names."""

    operations: dict[str, tuple[str, ...]]  # {op_name: (root_fields...)}
    endpoints: tuple[str, ...] = ()  # ("POST /api/...", "/api/...")
    capability_fields: tuple[str, ...] = ()  # ("supportsQuickCommands", "firmwareVersion", ...)


def discover_repos(roots: Sequence[str], extra_repos: Sequence[str] = ()) -> list[str]:
    """Secret-safe, deduplicated real paths of repos directly under `roots` (plus `extra_repos` and a root that is a
    repo itself), capped at MAX_REPOS."""
    forbidden = source_files.forbidden_roots()
    found: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        if len(found) >= MAX_REPOS:
            return
        real = os.path.realpath(os.path.expanduser(path))
        if real in seen or not os.path.isdir(real) or source_files.repo_forbidden(real, forbidden):
            return
        seen.add(real)
        found.append(real)

    for r in extra_repos:
        add(r)
    for raw in roots:
        real = os.path.realpath(os.path.expanduser(raw))
        if not os.path.isdir(real) or source_files.repo_forbidden(real, forbidden):
            continue
        if os.path.exists(os.path.join(real, ".git")):
            add(real)
            continue
        try:
            entries = sorted(os.scandir(real), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.name in source_files.SCAN_SKIP_DIRS:
                continue
            if entry.is_dir(follow_symlinks=False):
                add(entry.path)
    return found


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
    if not os.path.isfile(full) or st.st_size > source_files.MAX_FILE_BYTES:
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


def _search_one_repo(repo: str, terms: tuple[str, ...], forbidden: source_files.Roots) -> list[tuple[str, str]]:
    """[(repo, rel), ...] matching any fixed-string term in `terms` inside `repo`, using `git grep` when tracked and
    falling back to `source_files.rel_files` otherwise."""
    if not terms:
        return []
    hits: list[str] = []
    if os.path.exists(os.path.join(repo, ".git")):
        cmd = ["git", "-C", repo, "grep", "-l", "-I", "-F"]
        for t in terms:
            cmd += ["-e", t]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
            if r.returncode in (0, 1):
                hits = [line.strip() for line in r.stdout.splitlines() if line.strip()]
            else:
                hits = _python_grep(repo, terms)
        except (OSError, subprocess.SubprocessError):
            hits = _python_grep(repo, terms)
    else:
        hits = _python_grep(repo, terms)
    out: list[tuple[str, str]] = []
    for rel in hits:
        safe = _safe_backend_rel(repo, rel, forbidden)
        if safe:
            out.append((repo, safe))
    return out


def _python_grep(repo: str, terms: tuple[str, ...]) -> list[str]:
    """Fallback fixed-string search over non-secret backend/schema files in `repo` when `git` is absent."""
    matched: list[str] = []
    for rel in source_files.rel_files(repo):
        ext = os.path.splitext(rel)[1].lower()
        if ext not in _ALLOWED_SUFFIXES or _MIGRATION_RE.search(rel):
            continue
        cls = source_files.classes(rel)
        if cls & {"secret", "generated", "test-name", "test-path", "noise"}:
            continue
        text = _read_text(repo, rel)
        if text and any(t in text for t in terms):
            matched.append(rel)
    return matched


def _search_repos(repos: Sequence[str], terms: Iterable[str], forbidden: source_files.Roots) -> list[tuple[str, str]]:
    clean = tuple(dict.fromkeys(t.strip() for t in terms if len(t.strip()) >= 4))[:24]
    if not clean or not repos:
        return []
    if len(repos) == 1:
        return _search_one_repo(repos[0], clean, forbidden)
    out: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(repos))) as pool:
        for batch in pool.map(lambda r: _search_one_repo(r, clean, forbidden), repos):
            out.extend(batch)
    return sorted(set(out))


def _route_stems(path: str) -> list[str]:
    """Concrete multi-segment or distinctive route stems from an HTTP path (`/api/v1/schedules/{id}/validate` ->
    `schedules`, `validate`, `schedules/`)."""
    clean = re.sub(r"^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+", "", path.strip(), flags=re.I)
    clean = clean.split("?", 1)[0].strip("/")
    segs = [s for s in clean.split("/") if s and not re.fullmatch(r"(?:api|v\d+|:\w+|\{[^}]+\}|\*)", s, re.I)]
    stems: list[str] = []
    if len(segs) >= 2:
        stems.append("/".join(segs[-2:]))
    for s in segs:
        if len(s) >= 6 and s.lower() not in _GENERIC_STEMS:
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
    if _GQL_SERVER_RE.search(text):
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

    # Adapter B: constructor-injected services / clients / validators
    base = os.path.splitext(os.path.basename(rel))[0]
    for m in _INJECTED_RE.finditer(text):
        typ = m.group(1) or m.group(2) or ""
        if not typ or typ == base:
            continue
        impl = typ[1:] if len(typ) > 2 and typ.startswith("I") and typ[1].isupper() else typ
        if impl == base:
            continue
        next_terms.append((f"class {impl}", f"injected {typ} from {rel}", True))
        if typ.endswith("Client"):
            next_terms.append((f"interface {typ}", f"client {typ} from {rel}", False))

    # Adapter C: request DTOs -> FluentValidation / DataAnnotations
    for m in _DTO_PARAM_RE.finditer(text):
        dto = m.group(1)
        next_terms.append((f"AbstractValidator<{dto}>", f"validator for {dto} from {rel}", True))

    # Adapter D: capability property accesses -> entity getter definitions
    for prop in dict.fromkeys(_CAP_ACCESS_RE.findall(text)):
        cap_props.append(prop)
        next_terms.append((f"bool {prop}", f"capability property {prop} from {rel}", False))
    return next_terms, cap_props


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
) -> list[tuple[str, str, str, str]]:
    """Classify, filter out unanchored DTO/noise files, and rank Hop-1 candidates so real resolvers, controllers,
    validators, capability entities and version schemas are always dequeued ahead of generic matches."""
    scored: list[tuple[int, int, int, str, str, str, str]] = []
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
        scored.append((best_tier, _KIND_RANK.get(kind, 6), -len(matched), rel, repo, best_term, best_why))
    scored.sort()
    return [(repo, rel, term, why) for _, _, _, rel, repo, term, why in scored]


def chase(
    roots: Sequence[str],
    query: ChaseQuery,
    *,
    extra_repos: Sequence[str] = (),
    max_hops: int = MAX_HOPS,
    max_files: int = MAX_FILES,
) -> JsonObj:
    """Run bounded multi-hop backend tracing across `roots` (plus `extra_repos`) starting from `query`."""
    repos = discover_repos(roots, extra_repos)
    if not repos:
        return {"repos_searched": [], "files": [], "unresolved": [], "capped": False}
    forbidden = source_files.forbidden_roots()
    seeds = _seed_terms(query)
    if not seeds:
        return {"repos_searched": repos, "files": [], "unresolved": [], "capped": False}

    found_order: list[JsonObj] = []
    visited: set[tuple[str, str]] = set()
    searched_terms: set[str] = set()
    unresolved: list[JsonObj] = []
    queue: deque[tuple[str, str, int, str, str]] = deque()  # (repo, rel, hop, via, matched_term)
    capped = False

    # Hop 1 across all discovered repos, structurally filtered and ranked before enqueueing
    seed_map = {t: (why, tier) for t, why, tier in seeds}
    searched_terms.update(seed_map)
    for repo, rel, hit_term, hit_why in _rank_hop1(_search_repos(repos, seed_map.keys(), forbidden), seed_map):
        if (repo, rel) in visited:
            continue
        visited.add((repo, rel))
        queue.append((repo, rel, 1, hit_why, hit_term))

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
            }
        )
        if hop >= max_hops:
            capped = True
            continue

        next_terms, _ = _extract_next_hops(repo, rel, text, unresolved)
        batch_same: dict[str, str] = {}
        batch_all: dict[str, str] = {}
        for term, why, same_only in next_terms:
            if term in searched_terms:
                continue
            searched_terms.add(term)
            if same_only:
                batch_same[term] = why
            else:
                batch_all[term] = why

        def enqueue(hits: list[tuple[str, str]], mapping: dict[str, str], next_hop: int) -> set[str]:
            matched_terms: set[str] = set()
            for r2, f2 in hits:
                t2 = _read_text(r2, f2)
                if not t2:
                    continue
                found_here = [t for t in mapping if t in t2]
                if not found_here:
                    continue
                matched_terms.update(found_here)
                if (r2, f2) in visited:
                    continue
                visited.add((r2, f2))
                queue.append((r2, f2, next_hop, mapping[found_here[0]], found_here[0]))
            return matched_terms

        if batch_same:
            got_same = enqueue(_search_repos([repo], batch_same.keys(), forbidden), batch_same, hop + 1)
            # Fall back to sibling repos for interfaces not implemented in the same repo
            missed_same = {
                t: w for t, w in batch_same.items() if t not in got_same and not t.startswith("AbstractValidator<")
            }
            if missed_same:
                other = [r for r in repos if r != repo]
                got_sib = (
                    enqueue(_search_repos(other, missed_same.keys(), forbidden), missed_same, hop + 1)
                    if other
                    else set()
                )
                for t in missed_same:
                    if t not in got_sib and len(unresolved) < MAX_UNRESOLVED:
                        unresolved.append(
                            {
                                "kind": "missing-implementation",
                                "repo": repo,
                                "file": rel,
                                "text": f"{missed_same[t]}: `{t}` not found in local sourceRoots",
                            }
                        )
        if batch_all:
            enqueue(_search_repos(repos, batch_all.keys(), forbidden), batch_all, hop + 1)

    return {
        "repos_searched": repos,
        "files": found_order,
        "unresolved": unresolved,
        "capped": capped,
    }
