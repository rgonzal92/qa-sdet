"""What every hook shares about qa-sdet's folders and the hook input: the allowed hosts, the data and profile folders,
a project's home and run marker, the caller's role and folder, and whether a call is QA work at all (in_scope)."""

import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

CONFIG = Path(os.environ.get("QA_SDET_CONFIG") or "~/.config/qa-sdet/config.json").expanduser()
DATA_DIR = os.path.realpath(Path(os.environ.get("QA_SDET_DATA") or "~/.local/share/qa-sdet").expanduser())
# the project homes (lib's core.PROJECTS, absolute only): the run marker, the plugin log and every run no ticket's
_PROJECTS_ENV = os.path.expanduser(os.environ.get("QA_SDET_PROJECTS") or "")
PROJECTS = os.path.realpath(
    _PROJECTS_ENV if os.path.isabs(_PROJECTS_ENV) else os.path.expanduser("~/.local/share/qa-sdet-projects")
)
PLUGIN_QA_MEM = os.path.realpath(Path(__file__).resolve().parent.parent / "bin" / "qa-mem")
_QA_TOOLS = r"(?<![.\w])playwright-cli|@playwright/cli|(?<![\w.-])qa-mem(?![\w-])"
QA_TOOL_RE = re.compile(_QA_TOOLS)  # checked in every session: setup-permissions allows them globally (in_scope)
GUARDED_TOOL_RE = re.compile(_QA_TOOLS + r"|\bacli\b")
EXPLORERS = {"qa-explorer"}  # the agent that reads untrusted pages
QA_ROLES = {"qa-explorer", "qa-mapper"}  # the plugin's subagents: each of their calls is QA work
WRITE_TOOLS, PATH_KEYS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}, ("file_path", "notebook_path", "path")
FILE_TOOLS = WRITE_TOOLS | {"Read", "Grep", "Glob", "LS"}
RISKY_WORD = "Delete or Remove click"  # the guard's word for a held press in the call trace: posttooluse names it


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


# ---------- paths ----------
def real(p, cwd):
    """p as a real path, read from cwd, with ~ and $VAR expanded."""
    return os.path.realpath(os.path.join(cwd, os.path.expandvars(os.path.expanduser(p))))


def under(p, root):
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


def ancestor(p, root):  # p is a folder strictly above root
    return root.startswith(p.rstrip(os.sep) + os.sep)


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
    return any(under(p, r) for r in profiles())


def spelled(p):
    """The ways a call writes path p: absolute, or under HOME as ~/…, $HOME/…, ${HOME}/…."""
    rel = p[len(home()) :] if p.startswith(home() + os.sep) else ""
    return [p, *(f + rel for f in ("~", "$HOME", "${HOME}") if rel)]


def mentions_data_dir(text, folder=DATA_DIR):
    """A folder named whole (spelled): followed by no -, . or word character, so the project homes beside the data
    folder (~/.local/share/qa-sdet-projects) or a qa-sdet.bak are not it."""
    return any(re.search(re.escape(f) + r"(?![\w.-])", text) for f in spelled(folder))


def mentions_profile(text):
    return "qa-sdet/profiles" in text or any(mentions_data_dir(text, r) for r in profiles())


def as_read(text):
    """text as bash reads its names: without quotes, backslashes and line continuations (`pla''ywright-cli`)."""
    return re.sub(r"""[\\'"]""", "", text.replace("\\\n", ""))


def mentions_guarded(text):
    """Does text, as written or as bash reads it, name a guarded tool (acli too), the data or a profile folder?"""
    return any(
        GUARDED_TOOL_RE.search(t) or mentions_data_dir(t) or mentions_profile(t)
        for t in dict.fromkeys((text, as_read(text)))
    )


# ---------- a project's home and run marker ----------
def project_home(project):
    """lib's core.project_home without create (tests/test_guard.py LibMirrorsGuard pins the two): <PROJECTS>/
    <basename>-<hash8> of a project folder, or the home a path inside PROJECTS is in."""
    path = os.path.realpath(project)
    if path.startswith(PROJECTS + os.sep):
        return os.path.join(PROJECTS, path[len(PROJECTS) + 1 :].split(os.sep, 1)[0])
    base = re.sub(r"[^A-Za-z0-9._-]", "", os.path.basename(path))[:40] or "root"
    return os.path.join(PROJECTS, f"{base}-{hashlib.sha256(os.fsencode(path)).hexdigest()[:8]}")


def _qa_out_at(path):
    """The index of the nearest qa-out folder in path's parts, or None."""
    parts = path.split(os.sep)
    return next((i for i in range(len(parts) - 1, 0, -1) if parts[i] == "qa-out"), None)


def home_of(path):
    """lib's core.home_of (pinned by LibMirrorsGuard): the home of the project of the nearest qa-out folder at or above
    path, else of path itself (a path in a home: that home). A hook's cwd may be qa-out or a ticket's folder in it."""
    path = os.path.realpath(path)
    k = _qa_out_at(path)
    return project_home(os.sep.join(path.split(os.sep)[:k]) or os.sep if k is not None else path)


def run_roots(bases):
    """The folders run folders sit in, for the project folders `bases`: qa-out (tickets, plans) and <home>/runs; a
    base at or below a qa-out folder (a hook's cwd, as home_of reads it) is in that qa-out's project."""
    out = set()
    for b in filter(None, bases):
        out |= {os.path.realpath(os.path.join(b, "qa-out")), os.path.join(home_of(b), "runs")}
        k = _qa_out_at(os.path.realpath(b))
        if k is not None:
            out.add(os.sep.join(os.path.realpath(b).split(os.sep)[: k + 1]))
    return out


def read_marker(cwd):
    """(path, marker) of the active run, or (None, None): an expired or malformed marker is no run (no faults). The
    api_writes key older versions wrote may stay: such a marker is still the run's."""
    for base in dict.fromkeys(filter(None, (cwd, os.environ.get("CLAUDE_PROJECT_DIR")))):
        path = Path(home_of(base), ".active")
        try:
            marker = json.loads(path.read_text())
            expires = float(marker["expires"])
            ok = (
                marker.get("faults") in (None, True, False)
                and (marker.get("api_writes") is None or isinstance(marker["api_writes"], bool))
                and math.isfinite(expires)  # NaN/inf would never expire
                and expires <= time.time() + 2 * 86400  # epoch seconds: ms would never expire
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
        if ok and expires > time.time():
            return path, marker
    return None, None


# ---------- the hook's input ----------
def clean(v):
    """A string from the input without NULs and lone surrogates: no path holds them, and os.path raises on them."""
    return str(v).encode("utf-8", "replace").decode("utf-8").replace("\0", "")


def tool_paths(tin):
    """Every path field present: a decoy `file_path` beside the `path` Grep uses must not hide the real target. Each
    also as Claude Code reads it: it resolves `..` before any link (`/bin/../x` is `/x`)."""
    raw = [clean(tin[k]) for k in PATH_KEYS if tin.get(k)] or [""]
    return list(dict.fromkeys(q for p in raw for q in (p, os.path.normpath(p) if p else p)))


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
    or qa-mapper; any call while a run marker is live; a Bash call that names playwright-cli or qa-mem
    (acli alone is not QA work: Jira writes are the user's outside it), the data or a profile folder, or a folder above
    the data folder short of HOME (`rm -rf ~/.local`); a file tool on or above one of those folders, or that names one.
    Any error here counts as QA work: the guard decides."""
    try:
        if agent_role(data) in QA_ROLES or read_marker(cwd_of(data))[0] is not None:
            return True
        tool, tin = data.get("tool_name"), {} if data.get("tool_input") is None else data["tool_input"]
        if not isinstance(tin, dict):
            return True  # malformed: the guard denies it
        roots = profiles() | {DATA_DIR}
        if tool == "Bash":
            text, ups = (
                clean(tin.get("command") or ""),
                [p for p in _parents(DATA_DIR) if p.startswith(home() + os.sep)],
            )
            return any(
                QA_TOOL_RE.search(t) or mentions_profile(t) or any(mentions_data_dir(t, p) for p in [DATA_DIR, *ups])
                for t in dict.fromkeys((text, as_read(text)))
            )
        if tool in FILE_TOOLS:
            text, cwd = " ".join(clean(v) for v in tin.values() if isinstance(v, str)), cwd_of(data)
            paths = [real(q or ".", cwd) for q in tool_paths(tin)]
            return (
                mentions_data_dir(text)
                or mentions_profile(text)
                or any(under(p, r) or ancestor(p, r) for p in paths for r in roots)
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
