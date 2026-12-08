"""What every hook shares about qa-sdet's folders and the hook input: the allowed hosts, the data and profile folders,
a project's qa-out and run marker, the caller's role and folder, and whether a call is QA work at all (in_scope)."""

import json
import math
import os
import re
import time
from pathlib import Path

CONFIG = Path(os.environ.get("QA_SDET_CONFIG") or "~/.config/qa-sdet/config.json").expanduser()
DATA_DIR = os.path.realpath(Path(os.environ.get("QA_SDET_DATA") or "~/.local/share/qa-sdet").expanduser())
PLUGIN_QA_MEM = os.path.realpath(Path(__file__).resolve().parent.parent / "bin" / "qa-mem")
_QA_TOOLS = r"(?<![.\w])playwright-cli|@playwright/cli|(?<![\w.-])qa-mem(?![\w-])"
QA_TOOL_RE = re.compile(_QA_TOOLS + r"|(?<![\w.-])sqlite3(?![\w-])")  # in every session (in_scope): the guard's
# approval is the QA tools' fast path and their hazards are denied anywhere; sqlite3 may name the data folder by a
# relative path only the guard resolves
GUARDED_TOOL_RE = re.compile(_QA_TOOLS + r"|\bacli\b")
EXPLORERS = {"qa-explorer"}  # the agent that reads untrusted pages
QA_ROLES = {"qa-explorer", "qa-mapper"}  # the plugin's subagents: each of their calls is QA work
WRITE_TOOLS, PATH_KEYS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}, ("file_path", "notebook_path", "path")
EXTRA_PATH_KEYS = ("directory", "dir", "file", "source", "destination", "target", "paths")
FILE_TOOLS = WRITE_TOOLS | {"Read", "Grep", "Glob", "LS"}
FILE_TOOL_ALIASES = {
    "read": "Read",
    "view": "Read",
    "notebookread": "Read",
    "write": "Write",
    "edit": "Edit",
    "multiedit": "MultiEdit",
    "notebookedit": "NotebookEdit",
    "grep": "Grep",
    "glob": "Glob",
    "ls": "LS",
}
SEARCH_TOOLS = {"Grep", "Glob", "LS"}


def canonical_file_tool(tool):
    """Canonical Claude Code file tool name for case/space/alias variants (`WRITE`, `'Write '`, `View`, `NotebookRead`),
    or None."""
    return FILE_TOOL_ALIASES.get(clean(tool or "").strip().lower())


# ---------- hosts ----------
def allowed_hosts():
    """config allowedHosts, read on every call; a broken config allows no navigation. localhost only when listed."""
    try:
        listed = json.loads(CONFIG.read_text()).get("allowedHosts", [])
    except (OSError, ValueError, AttributeError):
        listed = []
    hosts = (
        {h.lower().strip().rstrip(".").removeprefix("*.") for h in listed if isinstance(h, str) and h.strip()}
        if isinstance(listed, list)
        else set()
    )
    return hosts | {"localhost", "127.0.0.1", "::1"} if hosts & {"localhost", "127.0.0.1", "::1"} else hosts


def host_ok(url, hosts):
    if url.strip().lower() == "about:blank":
        return True  # reaches no host
    if (
        ("://" in url and url.split("://", 1)[0].strip().lower() not in ("http", "https", "ws", "wss"))
        or "\\" in url
        or "@" in re.split(r"[/?#]", url.split("://", 1)[-1])[0]
    ):
        return (
            False  # javascript://allowed.host/%0Acode runs code; data:, file: reach no QA host; user@host: don't guess
        )
    from urllib.parse import urlparse  # here: ~2 ms of start-up on every tool call, and only URL checks need it

    try:
        # not a vulnerability (S5332): a scheme added only to parse a bare host; nothing is fetched
        host = (urlparse(url if "://" in url else "http://" + url).hostname or "").lower().rstrip(".")  # NOSONAR
    except ValueError:
        return False  # %23, %2f in the host: browsers decode it first, so what urlparse reads isn't where they go
    return bool(host) and "%" not in host and any(host == h or host.endswith("." + h) for h in hosts)


def config_json():
    """config.json as a dict, {} when missing or broken (as lib's core.config reads it)."""
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def profile_key(cfg):
    """lib's session.profile_key (tests/test_guard.py LibMirrorsGuard pins the two): the profile of a config, one per
    app, qaBaseUrl origin and browser: <app>-<host>-<browser>-<sha1[:8]>, or `main` when it names none of them."""
    import hashlib
    from urllib.parse import urlsplit  # here: only `open --profile` checks need it

    cfg = cfg if isinstance(cfg, dict) else {}
    app, browser = (str(cfg.get(k) or "").strip().lower() for k in ("app", "browser"))
    base = str(cfg.get("qaBaseUrl") or "").strip()
    if not (app or base or browser):
        return "main"
    try:
        u = urlsplit(base)
        port = u.port
        ok = u.scheme in ("http", "https") and u.hostname
    except ValueError:
        ok = False
    if ok:
        keep = port and port != {"http": 80, "https": 443}[u.scheme]
        host = u.hostname or ""  # never empty here: `ok` checked it
        origin = f"{u.scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if keep else ''}"
    else:
        origin = host = "default"
    app, browser = app or "default", browser or "default"
    digest = hashlib.sha1(f"{app}\0{origin}\0{browser}".encode(), usedforsecurity=False).hexdigest()[:8]
    slug = lambda t: re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:20].strip("-") or "x"
    return f"{slug(app)}-{slug(host)}-{slug(browser)}-{digest}"


def source_paths():
    """config sourcePaths: the source folders of a multi-repo project (qa-init maps them), as real paths of folders that
    exist; none from a missing or broken config."""
    try:
        listed = json.loads(CONFIG.read_text()).get("sourcePaths", [])
    except (OSError, ValueError, AttributeError):
        return set()
    found = (os.path.realpath(os.path.expanduser(x)) for x in listed if isinstance(x, str) and x.strip())
    return {p for p in found if os.path.isdir(p)} if isinstance(listed, list) else set()


# ---------- paths ----------
def real(p, cwd):
    """p as a real path, read from cwd, with ~ and $VAR expanded."""
    return os.path.realpath(os.path.join(cwd, os.path.expandvars(os.path.expanduser(p))))


def under(p, root):
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


def under_ci(p, root):
    """Case-insensitive `under` for protection/deny boundaries (macOS APFS and Windows fold folder case)."""
    pl, rl = p.lower(), root.lower()
    return pl == rl or pl.startswith(rl.rstrip(os.sep) + os.sep)


def ancestor(p, root):  # p is a folder strictly above root
    return root.startswith(p.rstrip(os.sep) + os.sep)


def ancestor_ci(p, root):  # case-insensitive `ancestor` for protection/deny boundaries
    pl, rl = p.lower(), root.lower()
    return rl.startswith(pl.rstrip(os.sep) + os.sep)


def home():
    return os.path.realpath(os.path.expanduser("~"))


def profiles():
    """The browser profile folders (`main` holds the QA login): beside the DB, and under XDG_DATA_HOME if set."""
    xdg = os.environ.get("XDG_DATA_HOME")
    found = [os.path.join(DATA_DIR, "profiles")] + (
        [os.path.join(os.path.expanduser(xdg), "qa-sdet", "profiles")] if xdg else []
    )
    return {os.path.realpath(p) for p in found}


def in_profile(p):
    return any(under_ci(p, r) for r in profiles())


def spelled(p):
    """The ways a call writes path p: absolute, or under HOME as ~/…, $HOME/…, ${HOME}/… (and symlinked HOME)."""
    h, raw_h = home(), os.path.expanduser("~").rstrip(os.sep)
    rel = p[len(h) :] if p.startswith(h + os.sep) else ""
    extra = [raw_h + rel] if rel and raw_h and raw_h != h else []
    return [p, *extra, *(f + rel for f in ("~", "$HOME", "${HOME}") if rel)]


def mentions_data_dir(text, folder=DATA_DIR):
    """A folder named whole (spelled): followed by no -, . or word character, so a sibling (qa-sdet.bak) is not it."""
    return any(re.search(re.escape(f) + r"(?![\w.-])", text, re.I) for f in spelled(folder))


def mentions_profile(text):
    return "qa-sdet/profiles" in text.lower() or any(mentions_data_dir(text, r) for r in profiles())


def as_read(text):
    """text as bash reads its names: without quotes, backslashes and line continuations (`pla''ywright-cli`)."""
    return re.sub(r"""[\\'"]""", "", text.replace("\\\n", ""))


def mentions_guarded(text):
    """Does text, as written or as bash reads it, name a guarded tool (acli too), the data or a profile folder?"""
    return any(
        GUARDED_TOOL_RE.search(t) or mentions_data_dir(t) or mentions_profile(t)
        for t in dict.fromkeys((text, as_read(text)))
    )


# ---------- a project's qa-out and run marker ----------
def qa_out_of(path):
    """lib's core.qa_out_of (tests/test_guard.py LibMirrorsGuard pins the two): the nearest folder named qa-out at or
    above path's real path, else <path>/qa-out. A hook's cwd may be the project, qa-out or a run folder in it."""
    parts = os.path.realpath(path).split(os.sep)
    k = next((i for i in range(len(parts) - 1, 0, -1) if parts[i] == "qa-out"), None)
    return os.sep.join(parts[: k + 1]) if k is not None else os.path.join(os.sep.join(parts) or os.sep, "qa-out")


def run_roots(bases):
    """The folders run folders sit in, for the folders `bases`: qa-out (plans, older tickets), qa-out/tickets and
    qa-out/runs."""
    qa_outs = {qa_out_of(b) for b in filter(None, bases)}
    return {r for q in qa_outs for r in (q, os.path.join(q, "tickets"), os.path.join(q, "runs"))}


def read_marker(cwd):
    """(path, marker) of the active run, or (None, None): an expired or malformed marker is no run (no faults)."""
    for base in dict.fromkeys(filter(None, (cwd, os.environ.get("CLAUDE_PROJECT_DIR")))):
        path = Path(qa_out_of(base), ".active")
        try:
            marker = json.loads(path.read_text())
            expires = float(marker["expires"])
            ok = (
                marker.get("faults") in (None, True, False)
                and math.isfinite(expires)  # NaN/inf would never expire
                and expires <= time.time() + 2 * 86400  # epoch seconds: ms would never expire
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
        if ok and expires > time.time():
            return path, marker
    return None, None


_MARKER: list = []  # [the hook input, its marker_of]: the call being decided, its run marker read once


def marker_of(data):
    """read_marker for this tool call's folder, read once a call: the scope check, the rules and the call trace all
    ask (a hook runs once a call; the tests decide many in one process, so only the last call's is kept)."""
    if not _MARKER or _MARKER[0] is not data:
        found = read_marker(cwd_of(data))
        _MARKER[:] = [data, found]
    return _MARKER[1]


# ---------- the hook's input ----------
def clean(v):
    """A string from the input without NULs and lone surrogates: no path holds them, and os.path raises on them."""
    return str(v).encode("utf-8", "replace").decode("utf-8").replace("\0", "")


def _expand_path_variants(raw):
    return list(dict.fromkeys(q for p in raw for q in (p, os.path.normpath(p) if p else p)))


def tool_paths(tin):
    """Every path field present in PATH_KEYS: a decoy `file_path` beside the `path` Grep uses must not hide the real
    target. Each also as Claude Code reads it: it resolves `..` before any link (`/bin/../x` is `/x`). Empty list when
    no PATH_KEYS field is given."""
    raw = [clean(tin[k]) for k in PATH_KEYS if tin.get(k)]
    return _expand_path_variants(raw)


def explicit_paths(tin):
    """Every path value present in PATH_KEYS or EXTRA_PATH_KEYS (including list-valued `paths`), normalized."""
    raw = [clean(tin[k]) for k in PATH_KEYS if tin.get(k)]
    for k in EXTRA_PATH_KEYS:
        v = tin.get(k)
        if isinstance(v, str) and v:
            raw.append(clean(v))
        elif isinstance(v, list):
            raw += [clean(x) for x in v if isinstance(x, str) and x]
    return _expand_path_variants(raw)


def has_extra_path_keys(tin):
    return any(tin.get(k) for k in EXTRA_PATH_KEYS)


def agent_role(data):
    """qa-explorer / qa-mapper / "" from agent_type, tolerant of case and stray spaces ("QA-SDET:qa-explorer ")."""
    return str(data.get("agent_type") or "").strip().lower().split(":")[-1].strip()


def cwd_of(data):
    if data.get("cwd"):
        return clean(data["cwd"])
    try:
        return clean(os.getcwd())
    except OSError:
        return "/"


def in_scope(data):
    """Whether a tool call is QA work, the only work the guard checks (docs/GUIDE.md, Safety): a call of a qa-explorer
    or qa-mapper; any call while a run marker is live; a Bash call that names playwright-cli, qa-mem or sqlite3
    (acli alone is not QA work: Jira writes are the user's outside it), the data or a profile folder, or a folder above
    the data folder short of HOME (`rm -rf ~/.local`); a file tool on or above one of those folders, or that names one. Any error here counts as QA work: the guard decides."""
    try:
        if agent_role(data) in QA_ROLES or marker_of(data)[0] is not None:
            return True
        tool, tin = data.get("tool_name"), {} if data.get("tool_input") is None else data["tool_input"]
        if not isinstance(tin, dict):
            return True  # malformed: the guard denies it
        roots = profiles() | {DATA_DIR}
        if tool == "Bash":
            cwd_real = real(cwd_of(data), "/")
            if any(under_ci(cwd_real, r) for r in roots):
                return True
            text, ups = (
                clean(tin.get("command") or ""),
                [p for p in _parents(DATA_DIR) if p.startswith(home() + os.sep)],
            )
            return any(
                QA_TOOL_RE.search(t) or mentions_profile(t) or any(mentions_data_dir(t, p) for p in [DATA_DIR, *ups])
                for t in dict.fromkeys((text, as_read(text)))
            )
        canon = canonical_file_tool(tool)
        if canon is not None or explicit_paths(tin):
            text, cwd = " ".join(clean(v) for v in tin.values() if isinstance(v, str)), cwd_of(data)
            raw_ps = explicit_paths(tin) or (["."] if canon in SEARCH_TOOLS else [])
            paths = [real(q, cwd) for q in raw_ps]
            if canon == "Glob" and tin.get("pattern"):
                bases = raw_ps or ["."]
                paths += [real(os.path.join(q, clean(tin["pattern"])), cwd) for q in bases]
            return (
                mentions_data_dir(text)
                or mentions_profile(text)
                or any(under_ci(p, r) or ancestor_ci(p, r) for p in paths for r in roots)
            )
        return False
    except Exception:  # noqa: BLE001 - a scope check that fails must not let QA work through unchecked
        return True


def _parents(p):
    """The folders above p, nearest first."""
    out = []
    while os.path.dirname(p) != p:
        p = os.path.dirname(p)
        out.append(p)
    return out
