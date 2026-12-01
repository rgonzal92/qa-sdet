"""The guard's hosts, paths and hook input: the allowed hosts, the folders it protects (the browser profile, the
data folder, the config), the run marker, an explorer's run files, and the caller's role and working folder."""

import glob
import hashlib
import json
import math
import os
import re
import time
from fnmatch import fnmatch
from itertools import chain, islice
from pathlib import Path

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): dataclasses stays out of the import path
if TYPE_CHECKING:
    from dataclasses import dataclass as record
else:  # lib's core.record, word for word: the guard imports nothing from lib (tests/test_record.py compares the two)

    def record(cls):
        """What `dataclasses.dataclass` is to the type checker, without its import (6 ms on every call): the class's
        annotations name its fields, and it gets an __init__ that takes each of them, by position or by name. A class
        value is the field's default. Fields only: no comparison, no repr, no field(), no inheritance."""
        names = tuple(cls.__annotations__)
        defaults = {n: getattr(cls, n) for n in names if hasattr(cls, n)}
        if any(isinstance(v, (list, dict, set)) for v in defaults.values()):
            raise ValueError(f"{cls.__name__}: a list, dict or set default would be shared by every record")
        if any(a in defaults and b not in defaults for a, b in zip(names, names[1:])):
            raise TypeError(f"{cls.__name__}: a field without a default follows one with a default")

        def __init__(self, *args, **fields):
            given = dict(zip(names, args))
            if len(args) > len(names) or given.keys() & fields.keys() or fields.keys() - set(names):
                raise TypeError(f"{cls.__name__} takes {', '.join(names)}")
            given.update(fields)
            missing = [n for n in names if n not in given and n not in defaults]
            if missing:
                raise TypeError(f"{cls.__name__} needs {', '.join(missing)}")
            vars(self).update({**defaults, **given})

        cls.__init__ = __init__
        return cls


# ---------- constants ----------
CONFIG = Path(os.environ.get("QA_SDET_CONFIG") or "~/.config/qa-sdet/config.json").expanduser()
DATA_DIR = os.path.realpath(Path(os.environ.get("QA_SDET_DATA") or "~/.local/share/qa-sdet").expanduser())
# the project homes (lib's core.PROJECTS, absolute only): the run marker, the plugin log and every run no ticket's
_PROJECTS_ENV = os.path.expanduser(os.environ.get("QA_SDET_PROJECTS") or "")
PROJECTS = os.path.realpath(
    _PROJECTS_ENV if os.path.isabs(_PROJECTS_ENV) else os.path.expanduser("~/.local/share/qa-sdet-projects")
)
PLUGIN_QA_MEM = os.path.realpath(Path(__file__).resolve().parent.parent / "bin" / "qa-mem")
# the explorer's upload checks (docs/GUIDE.md Safety 3): reading one of these writes nothing, so it blocks no approval
UPLOAD_FIXTURES = os.path.realpath(Path(__file__).resolve().parent.parent / "references" / "upload-fixtures")
SECRET_FILE_RE = re.compile(
    r"(?i)^\.env|\.(pem|key|p12|pfx|jks|keystore|crt|cer|kdbx)$|^secrets?\.(json|ya?ml|env|"
    r"properties|ini|toml|txt|xml)$|^credentials?\.(json|xml|ya?ml|ini|toml|txt)$|"
    r"^id_(rsa|ed25519|ecdsa|dsa)|^\.(npmrc|netrc|pgpass|pypirc|dockercfg)$|^appsettings\.\w+\.json$|"
    r"^secrets?\.(py|rb|php|go|java|kt|cs)$|^credentials?\.(py|rb|php|go)$|^wp-config\.php$"
)
SECRET_HOME_PATHS = (
    ".ssh .aws .azure .config/gcloud .kube .docker .gnupg .password-store .config/gh .git-credentials "
    ".claude/.credentials.json .local/share/keyrings .mozilla .config/google-chrome .config/chromium"
).split()
_QA_TOOLS = r"(?<![.\w])playwright-cli|@playwright/cli|(?<![\w.-])qa-mem(?![\w-])"
QA_TOOL_RE = re.compile(_QA_TOOLS)  # checked in every session: setup-permissions allows them globally (in_scope)
GUARDED_TOOL_RE = re.compile(_QA_TOOLS + r"|\bacli\b")
NOT_A_PATH_RE, GLOB_RE = re.compile(r"[\s()'\"`;|<>]"), re.compile(r"[*?\[]")  # code or text in an argument; a glob
EXPLORERS = {"qa-explorer"}  # the agent that reads untrusted pages: R4 holds for it
QA_ROLES = {"qa-explorer", "qa-mapper", "qa-reviewer"}  # the plugin's subagents: each of their calls is QA work
EXPLORER_FILES = {
    "bugs": r"[^/]+",
    "repro": r"[^/]+",
    "evidence": r"[^/]+",  # agents/qa-explorer.md "Files you write"
    "scratch": r"[^/]+",  # a snapshot to grep, a throwaway screenshot: the teardown empties it (ops.prune)
    # never run-<slug>.json: qa-mem case, record and finish write it (a hand-written one was half the finish window)
    ".data": r"(requests|console)-[^/]+\.log|map-\d+\.png",
}
WRITE_TOOLS, PATH_KEYS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}, ("file_path", "notebook_path", "path")
# the words of a held press, as the guard's request line in the call trace has them: posttooluse names each to the explorer
RISKY_WORD = "Delete or Remove click"  # a click, drag or pressing eval on a control named Delete or Remove
POINTER_WORD = "mouse button press"  # a `mousedown`: it clicks whatever is under the pointer


# ---------- hosts and paths ----------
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


def expand(path):
    """~, $VAR, and `${X:-default}` / `${X:=default}` (X's value, else the default); unset variables stay."""
    path = re.sub(r"\$\{(\w+):?[-=]([^{}]*)\}", lambda m: os.environ.get(m.group(1)) or m.group(2), path)
    return os.path.expandvars(os.path.expanduser(path))


PWD_RE = re.compile(r"\$(?:PWD\b|\{PWD\})|^~\+(?=/|$)|^/proc/(?:self|thread-self|\$\$|\$\{?BASHPID\}?)/cwd(?=/|$)")


def at(p, cwd):
    """p with the shell's own words for the folder it runs in ($PWD, ${PWD}, ~+, /proc/self/cwd, /proc/$$/cwd) as cwd:
    the hook's process has its own values for them (Claude Code's folder), not the ones after the call's cd."""
    return PWD_RE.sub(lambda _: cwd, p)


def real(p, cwd):
    return os.path.realpath(os.path.join(cwd, expand(at(p, cwd))))


def under(p, root):
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


def ancestor(p, root):  # p is a folder strictly above root
    return root.startswith(p.rstrip(os.sep) + os.sep)


def same_file(p, root):
    """p is another name of the file root: a hard link writes through to it, whatever its path says."""
    try:
        a, b = os.stat(p), os.stat(root)
    except (OSError, ValueError):
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def home():
    return os.path.realpath(os.path.expanduser("~"))


def profiles():
    """The browser profile folders (`main` holds the QA login): beside the DB, and under XDG_DATA_HOME if set."""
    return {
        os.path.realpath(p)
        for p in (
            os.path.join(DATA_DIR, "profiles"),
            os.environ.get("XDG_DATA_HOME")
            and os.path.join(os.path.expanduser(os.environ["XDG_DATA_HOME"]), "qa-sdet", "profiles"),
        )
        if p
    }


def main_profile():
    return {os.path.join(r, "main") for r in profiles()}


def in_profile(p):
    return any(under(p, r) for r in profiles())


def in_area(p):
    """The data or a profile folder, a path in one, or a folder between one and HOME (~/.local/share)."""
    roots = profiles() | {DATA_DIR}
    return any(under(p, r) for r in roots) or (p.startswith(home() + os.sep) and any(ancestor(p, r) for r in roots))


_GLOB_ANY = "\x01-\U0010ffff"  # every character, as a range in a glob's bracket
_BASH_CLASS_RE = re.compile(r"\[([:=.])[^][]*\1\]")  # [:alpha:], [=e=], [.-.]: bash knows them, Python's glob doesn't
_BASH_NOT_CLASS_RE = re.compile(r"\[[!^](?=\]?[^][]*\[([:=.])[^][]*\1\])")  # a negated bracket that holds one


def bash_glob(pattern):
    """`pattern` as Python's glob and fnmatch read bash's (and find's), or wider: bash's `[^…]` is their `[!…]`, and a
    bracket with a `[:class:]` in it (`[[:alpha:]]`, `[^[:space:]]`), which they don't know, is any one character."""
    return _BASH_CLASS_RE.sub(_GLOB_ANY, _BASH_NOT_CLASS_RE.sub("[", pattern)).replace("[^", "[!")


def path_hits(word, cwd):
    """Real paths a word names: itself, and if a glob near the data or a profile folder, in a qa-out folder or near
    the project homes, its matches (<= 500)."""
    t = re.sub(r"^file:([^?]*).*", r"\1", expand(at(word, cwd)), flags=re.S)
    if not t or "\n" in t or len(t) > 4096:
        return []
    full = os.path.join(cwd, t)
    hits, roots = [os.path.realpath(full)], profiles() | {DATA_DIR}
    if GLOB_RE.search(t):
        fixed = os.path.realpath(os.path.dirname(GLOB_RE.split(full, 1)[0]) or "/")
        in_qa_out = "qa-out" in fixed.split(os.sep)  # the run files and briefs below it
        near_homes = under(fixed, PROJECTS) or ancestor(fixed, PROJECTS)  # the run marker, explore runs' files
        if any(under(fixed, r) or ancestor(fixed, r) for r in roots) or in_qa_out or near_homes:
            # not a vulnerability (S2083): the guard expands a command's paths to check them against protected folders
            found = glob.iglob(bash_glob(full), recursive=any(under(fixed, r) for r in roots))  # NOSONAR
            hits += map(os.path.realpath, islice(found, 500))
            if "**" in t:  # recursive glob rooted above a profile: match inside profiles without walking all of HOME
                pat = bash_glob(os.path.normpath(full))
                for r in profiles():
                    if ancestor(fixed, r):
                        # every file, not the first 500: Cookies sits deep in a profile of thousands (Default/Network)
                        files = (os.path.join(dp, fn) for dp, _, fs in os.walk(r) for fn in fs)
                        cands = chain([r, os.path.join(r, "main")], islice(files, 200_000))
                        hits += islice((c for c in cands if fnmatch(c, pat)), 1)
    return hits


def paths(words, cwds):
    """Every real path the words may name, also after `=` or `@` (`if=<path>`, `--file=<path>`, `-d @<path>`)."""
    return [
        p
        for a in words
        for v in {a, a.split("=", 1)[-1]}
        for w in {v, v.lstrip("@")}
        if w
        for c in cwds
        for p in path_hits(w, c)
    ]


def mentions(text, path):  # absolute, or as ~/…, $HOME/…, ${HOME}/…
    rel = path[len(home()) :] if path.startswith(home() + os.sep) else ""
    return path in text or (bool(rel) and any(f + rel in text for f in ("~", "$HOME", "${HOME}")))


# a path the text may really rewrite rather than write out: a way up; a ${…} with an operator or indirection (${P} is
# P); a command's output ($(…), `…`, <(…)) or $'…'; a command line or a variable built elsewhere (xargs but for one
# that only prints the names, parallel, eval, exec, source or `.`, read, mapfile, IFS, printf -v, +=, =~ and
# BASH_REMATCH, a $VAR right after a / in a word, a cd or pushd to a $VAR); inline code of an interpreter or a shell (not
# --version or --help); vim's commands. awk and sed count in computed() below. Each option list is bounded, and each
# name starts a word: the search stays linear on a long call.
_CODE_NAMES = (
    r"python[\d.]*|pypy[\d.]*|node|nodejs|deno|bun|ruby|perl|php|Rscript|lua|bash|sh|zsh|dash|ksh|mksh|fish|tcsh|csh"
)
# xargs running a program that only prints or lists names; an option that takes a word (-I, -i, -J, -E, -e, -d, -a, a
# long one) is read wide: its value could be read as that program
_XARGS_PRINTS = r"(?:\s+(?:-(?![^\s]*[aEdeiIJ-])\S*|\d+)){0,8}\s+(?:basename|dirname|ls|echo|printf)(?=\s|$|[;&|)])"
COMPUTED_RE = re.compile(
    r"(?<![\w.-])\.\.(?![\w.-])|\$\{(?![A-Za-z_]\w*\})|\$\(|[<>]\(|`|\$'"
    rf"|(?<![\w.-])(?:xargs(?!{_XARGS_PRINTS})|parallel|eval|exec|source|read|mapfile|readarray|IFS)(?![\w.-])"
    r"|(?<![\w.-])printf\s+-v|(?:^|[;&|(\n])\s*\.\s|\w\+=|\s=~\s|BASH_REMATCH|/\$|(?<![\w.-])(?:cd|pushd)(?:\s+-\S+){0,4}\s+\$"
    rf"|(?<![\w.-])(?:{_CODE_NAMES})(?![\w./-])(?!\s+(?:--version|-V|--help|-h)(?![\w-]))"
    r"|(?<![\w+.-])(?:n?vim?|view|ex)(?![\w./-])(?:\s+-(?!c(?![\w-])|-cmd)\S*){0,8}\s+(?:-c|--cmd|\+)"
)
_AWK_RE, _AWK_RUNS_RE = re.compile(r"(?<![\w.-])[gmn]?awk(?![\w./-])"), re.compile(r"system|getline|[|>]|\s-f\b")
_SED_RE = re.compile(r"(?<![\w.-])sed(?![\w./-])")
# s///e, s#…##ge (a flag after a delimiter, never an -e option), 1e cmd, w file
_SED_RUNS_RE = re.compile(r"(?<=\S)[^\w\s-][gIipmM\d]*[ewW](?![A-Za-z])|(?<![A-Za-z_-])[ewW](?=\s|['\";}]|$)")


def unquote(text):
    """text without its quotes and backslashes: `.loc''al` and `sys'"tem"'` are `.local` and `system` to bash."""
    return re.sub(r"""[\\'"]""", "", text)


def computed(text):
    """Whether text, its quotes and backslashes aside, may compute a path rather than write it out (COMPUTED_RE; an
    awk program that runs a command, reads one or writes a file; sed's e or w, whatever its delimiter)."""
    if COMPUTED_RE.search(text):  # as written too: $'…' is a quote
        return True
    text = unquote(text)
    if COMPUTED_RE.search(text):
        return True
    awk, sed = _AWK_RE.search(text), _SED_RE.search(text)
    return bool((awk and _AWK_RUNS_RE.search(text, awk.end())) or (sed and _SED_RUNS_RE.search(text, sed.end())))


def mentions_data_dir(text):
    """The data folder named (absolute, or as ~/…, $HOME/…, ${HOME}/…). Named whole only, followed by no -, . or word
    character, so the project homes beside it (~/.local/share/qa-sdet-projects) or a qa-sdet.bak are not it; but a
    text that may compute a path (computed(): `${P%-projects}`, `$P/../qa-sdet`, inline code, xargs) names it by its
    prefix too. So does a folder above it short of HOME (~/.local/share, ~/.local) in a text with a $ or a backquote,
    where its own name ends (`P=~/.local/share; rm -rf $P/qa-sdet`, `rm -rf ~/.local/share/$X`; not before a name, a
    glob or a brace list), or anywhere in a text with a way up (`$P/../qa-sdet`). Only here: a secret file's name keeps
    plain substring matching."""
    h = home()

    def spelled(p):  # absolute, or as ~/…, $HOME/…, ${HOME}/…
        rel = p[len(h) :] if p.startswith(h + os.sep) else ""
        return [p, *(f + rel for f in ("~", "$HOME", "${HOME}") if rel)]

    whole = r"(?![\w.-])" if not computed(text) else ""
    if any(re.search(re.escape(f) + whole, text) for f in spelled(DATA_DIR)):
        return True
    if not re.search(r"[$`]", text):
        return False
    ups, p = [], os.path.dirname(DATA_DIR)
    while p.startswith(h + os.sep):
        ups, p = ups + spelled(p), os.path.dirname(p)
    end = "" if re.search(r"(?<![\w.-])\.\.(?![\w.-])", unquote(text)) else r"/*(?![\w./{*?\[-])"
    return any(re.search(re.escape(f) + end, text) for f in ups)


def mentions_profile(text):
    return "qa-sdet/profiles" in text or any(mentions(text, r) for r in profiles())


def mentions_config(text):
    return (
        str(CONFIG) in text
        or "cli.config.json" in text
        or re.search(r"\.config/+qa-sdet|QA_SDET_CONFIG", text) is not None
    )


def as_read(text):
    """text as bash reads its names: without quotes, backslashes and line continuations (`pla''ywright-cli`,
    `playwright-cl\\i`, `play\\<newline>wright-cli` and `~/.loc''al` are playwright-cli and ~/.local to it)."""
    return unquote(text.replace("\\\n", ""))


def mentions_guarded(text, explorer=False):
    """Does text, as written or as bash reads it (as_read), name a guarded tool, the data or a profile folder, or (for
    the explorer) the config? Found in audit: `pla''ywright-cli -s=qa ${X:-cookie-list}` named nothing as written, so no
    odd form was looked for, and it was approved."""
    return any(
        GUARDED_TOOL_RE.search(t) or mentions_data_dir(t) or mentions_profile(t) or (explorer and mentions_config(t))
        for t in dict.fromkeys((text, as_read(text)))
    )


_MARKER_RE = re.compile(r"(?:^|[\s/{,=:;|&(<>])\.(?:active|project)(?![\w-])")  # a run marker or .project, as a name
_URL_RE = re.compile(r"(?<![\w+.-])[A-Za-z][\w+.-]*://[^\s'\"/?#{},]*([^\s'\"{},]*)")  # group 1: from its path on
_NAME_SPLIT_RE = re.compile(r"[\s/{},'\"=:;|&()<>@`$\\]+")  # what ends a file's name, a brace list's edges included


def area_roots():
    """The data folder and the project homes' folder, and each folder above either short of HOME (~/.local/share)."""
    out, h = [], home()
    for p in (DATA_DIR, PROJECTS):
        while p not in out and p != h and not ancestor(p, h) and p != os.path.dirname(p):
            out.append(p)
            p = os.path.dirname(p)
    return out


def _named_folders():
    """The folders of the data folder's and the homes' paths a call can name by themselves (`.local`, `qa-sdet`): the
    first below HOME of each, and their own names."""
    tops = {r[len(home()) + 1 :].split(os.sep)[0] for r in (DATA_DIR, PROJECTS) if r.startswith(home() + os.sep)}
    names = sorted(tops | {os.path.basename(DATA_DIR), os.path.basename(PROJECTS)} - {""})
    return re.compile(r"(?:^|[\s/{,=:;|&(<>])(?:" + "|".join(map(re.escape, names)) + r")(?![\w.-])")


def brace_names(text, explorer=False):
    """Whether a call with a brace list names a guarded area, its quotes and backslashes aside and read wide, as the
    shell's words are not the ones written: a guarded tool; the data folder, the homes' folder or one above either, by
    plain prefix (`~/.local/shar{e,x}`), or a folder of their paths by name (`.local`, `qa-sdet`); a profile, a secret
    file or folder; a run marker or .project as a path's name (`x/.active`, not `tab.active`); a URL whose host is not
    allowed or is a brace list; for the explorer, the config."""
    text = unquote(text)
    if GUARDED_TOOL_RE.search(text) or mentions_profile(text) or (explorer and mentions_config(text)):
        return True
    secret_dirs = (os.path.realpath(os.path.join(home(), s)) for s in SECRET_HOME_PATHS)
    if any(mentions(text, a) for a in (*area_roots(), *secret_dirs)) or _MARKER_RE.search(text):
        return True
    if _named_folders().search(text) or any(SECRET_FILE_RE.search(f) for f in _NAME_SPLIT_RE.split(text)):
        return True
    hosts = None
    for m in _URL_RE.finditer(text):  # a URL ends at a brace list's edge: `{https://a/x},https://b/y}` holds two
        hosts = allowed_hosts() if hosts is None else hosts
        if (not m.group(1) and text[m.end() : m.end() + 1] in ("{", "}", ",")) or not host_ok(m.group(0), hosts):
            return True  # a list in the host (`https://qa.example{.evil.com,}/`), or a host not allowed
    return False


def secret_roots():
    """The credentials folders and files in HOME, the browser profiles, the qa-sdet data and config folders."""
    return (
        {os.path.realpath(os.path.join(home(), s)) for s in SECRET_HOME_PATHS}
        | profiles()
        | {DATA_DIR, os.path.realpath(CONFIG.parent)}
    )


def is_secret_path(p):
    """A key/secret file by name, or a path in a credentials, qa-sdet data or config folder."""
    return bool(SECRET_FILE_RE.search(os.path.basename(p))) or any(under(p, r) for r in secret_roots())


def holds_secrets(p):
    """p is a folder above a credentials, qa-sdet data or config folder (~/.local, ~/.config, HOME, /): a folder
    upload sends every file below it."""
    return any(ancestor(p, r) for r in secret_roots())


# ---------- a project's home ----------
def project_home(project):
    """lib's core.project_home without create (tests/test_guard.py LibMirrorsGuard pins the two): <PROJECTS>/
    <basename>-<hash8> of a project folder, or the home a path inside PROJECTS is in."""
    real = os.path.realpath(project)
    if real.startswith(PROJECTS + os.sep):
        return os.path.join(PROJECTS, real[len(PROJECTS) + 1 :].split(os.sep, 1)[0])
    base = re.sub(r"[^A-Za-z0-9._-]", "", os.path.basename(real))[:40] or "root"
    return os.path.join(PROJECTS, f"{base}-{hashlib.sha256(os.fsencode(real)).hexdigest()[:8]}")


def home_of(path):
    """lib's core.home_of (pinned by LibMirrorsGuard): the home of the project of the nearest qa-out folder at or above
    path, else of path itself (a path in a home: that home). A hook's cwd may be qa-out or a ticket's folder in it."""
    real = os.path.realpath(path)
    parts = real.split(os.sep)
    k = next((i for i in range(len(parts) - 1, 0, -1) if parts[i] == "qa-out"), None)
    return project_home(os.sep.join(parts[:k]) or os.sep if k is not None else real)


def run_roots(bases):
    """The folders run folders sit in, for the project folders `bases`: qa-out (tickets, plans) and <home>/runs; a
    base at or below a qa-out folder (a hook's cwd, as home_of reads it) is in that qa-out's project."""
    out = set()
    for b in filter(None, bases):
        out |= {os.path.realpath(os.path.join(b, "qa-out")), os.path.join(home_of(b), "runs")}
        parts = os.path.realpath(b).split(os.sep)
        k = next((i for i in range(len(parts) - 1, 0, -1) if parts[i] == "qa-out"), None)
        if k is not None:
            out.add(os.sep.join(parts[: k + 1]))
    return out


# ---------- run marker ----------
def read_marker(cwd):
    """(path, marker) of the active run, or (None, None): an expired or malformed marker is no run (no faults, no API
    writes)."""
    for base in dict.fromkeys(filter(None, (cwd, os.environ.get("CLAUDE_PROJECT_DIR")))):
        path = Path(home_of(base), ".active")
        try:
            marker = json.loads(path.read_text())
            expires = float(marker["expires"])
            ok = (
                marker.get("faults") in (None, True, False)
                and (
                    marker.get("api_writes") is None or isinstance(marker["api_writes"], bool)
                )  # 1 or "yes" would turn writes on
                and math.isfinite(expires)  # NaN/inf would never expire
                and expires <= time.time() + 2 * 86400  # epoch seconds: ms would never expire
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
        if ok and expires > time.time():
            return path, marker
    return None, None


# ---------- an explorer's run files (R4) ----------
def marker_run(cwds):
    """The real path of the run folder the live marker of these folders names (its run_dir), or None."""
    for c in sorted(filter(None, cwds)) or [""]:  # "": the project's (CLAUDE_PROJECT_DIR), as read_marker reads it
        run_dir = (read_marker(c)[1] or {}).get("run_dir")
        if isinstance(run_dir, str) and run_dir:
            return os.path.realpath(run_dir)
    return None


def run_file(p, cwds):
    """R4: p (a real path) is one of the explorer's run files: <run>/{bugs,repro,evidence}/<file> or its
    .data/requests-/console-*.log, map-<n>.png (never run-*.json, which qa-mem writes, REPORT.md, plan.json, the
    marker or source), of a run in <project>/qa-out or <home>/runs; of the marker's run when it names one (run_dir)."""
    roots = run_roots((*cwds, os.environ.get("CLAUDE_PROJECT_DIR")))
    pinned = marker_run(cwds)
    if pinned and not under(p, pinned):
        return False
    sub = os.path.dirname(p)
    name = EXPLORER_FILES.get(os.path.basename(sub))
    try:
        linked = os.stat(p).st_nlink > 1  # a hard link: a write to it rewrites the other name (the marker, the config)
    except (OSError, ValueError):
        linked = False
    return bool(
        name
        and re.fullmatch(name, os.path.basename(p))
        and os.path.dirname(os.path.dirname(sub)) in roots
        and not linked
    )


PROFILE_REASON = (
    "the qa-sdet browser profile folder holds the signed-in QA session (cookies); only qa-mem browser-open "
    "(playwright-cli open --profile <main profile>) may use it"
)


def config_files(cwds):
    """R4: the qa-sdet config (allowedHosts) and the playwright-cli config files that would pick its browser: the one
    in HOME, and the one of each folder given and of the project, where qa-mem browser-open starts it."""
    bases = {b for b in (*cwds, os.environ.get("CLAUDE_PROJECT_DIR")) if b}
    return {os.path.realpath(CONFIG), real("~/.playwright/cli.config.json", "/")} | {
        real(".playwright/cli.config.json", c) for c in bases
    }


def run_files_reason(role="explorer"):
    return (
        f"the {role} writes only <run>/{{bugs,repro,evidence}}/<file> of its run folder and its .data/ run files (its "
        "run-<slug>.json: through qa-mem case, record and finish); a throwaway file (a snapshot to grep, a screenshot "
        "to look at) goes in <run>/scratch/"
    )


# ---------- the hook's input ----------
def clean(v):
    """A string from the input without NULs and lone surrogates: no path holds them, and os.path raises on them."""
    return str(v).encode("utf-8", "replace").decode("utf-8").replace("\0", "")


def tool_paths(tin):
    """Every path field present: a decoy `file_path` beside the `path` Grep uses must not hide the real target. Each
    also as Claude Code reads it: it resolves `..` before any link (`/bin/../x` is `/x`, not `/usr/x`), and a Grep or
    Glob `path` reaches the hook as written."""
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
    """Whether a tool call is QA work, the only work the guard checks (docs/GUIDE.md, Safety: Scope): a call of a
    qa-explorer, qa-mapper or qa-reviewer; any call while a run marker is live; a Bash call that names playwright-cli
    or qa-mem (acli alone is not QA work: Jira writes are the user's outside it), the data or a profile folder, or a
    folder above the data folder short of HOME (`rm -rf ~/.local`), as written or as bash reads it; a file tool whose
    path is in or above one of those folders, or that names one. Any error here counts as QA work: the guard decides."""
    try:
        if agent_role(data) in QA_ROLES or read_marker(cwd_of(data))[0] is not None:
            return True
        tool, tin = data.get("tool_name"), {} if data.get("tool_input") is None else data["tool_input"]
        if not isinstance(tin, dict):
            return True  # malformed: the guard denies it
        if tool == "Bash":
            text, ups = clean(tin.get("command") or ""), [p for p in area_roots() if ancestor(p, DATA_DIR)]
            return any(
                QA_TOOL_RE.search(t) or mentions_data_dir(t) or mentions_profile(t) or any(mentions(t, p) for p in ups)
                for t in dict.fromkeys((text, as_read(text)))
            )
        if tool in WRITE_TOOLS | {"Read", "Grep", "Glob", "LS"}:
            roots, cwd = profiles() | {DATA_DIR}, cwd_of(data)
            text = " ".join(clean(v) for v in tin.values() if isinstance(v, str))
            return (
                mentions_data_dir(text)
                or mentions_profile(text)
                or any(
                    in_area(p) or any(ancestor(p, r) for r in roots)
                    for p in (real(q or ".", cwd) for q in tool_paths(tin))
                )
            )
        return False
    except Exception:  # noqa: BLE001 - a scope check that fails must not let QA work through unchecked
        return True
