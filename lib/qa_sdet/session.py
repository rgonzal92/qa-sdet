"""The `qa` browser session: `browser-open`, `session-check`, `page-start`, the sign-in state and the build read."""

from __future__ import annotations

import contextlib
import glob
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import core, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Sequence

    from .contracts import JsonObj

# ---------- the browser profiles: one per app, qaBaseUrl origin and browser ----------
LEGACY = "main"  # the one profile of versions before 0.42: moved to its config's own the first time a browser opens


def profiles_root() -> Path:
    return core.DATA_DIR / "profiles"


def _origin(base: str) -> str:
    """scheme://host[:port] of qaBaseUrl (no default port; an IPv6 host in brackets), or 'default' when it is no
    http(s) URL."""
    try:
        u = urlsplit(base.strip())
        port = u.port
    except ValueError:
        return "default"
    if u.scheme not in ("http", "https") or not u.hostname:
        return "default"
    keep = port and port != {"http": 80, "https": 443}[u.scheme]
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{u.scheme}://{host}{f':{port}' if keep else ''}"


def profile_key(cfg) -> str:
    """The profile a config's browser signs in to: one per app, qaBaseUrl origin and browser, so two apps, two QA
    environments or two browsers never share (or lock) one sign-in. `main` when the config names none of them.
    hooks/guard_paths.py keeps a copy (tests/test_guard.py LibMirrorsGuard pins the two)."""
    cfg = cfg if isinstance(cfg, dict) else {}
    app, browser = (str(cfg.get(k) or "").strip().lower() for k in ("app", "browser"))
    base = str(cfg.get("qaBaseUrl") or "").strip()
    if not (app or base or browser):
        return LEGACY
    origin = _origin(base)
    app, browser = app or "default", browser or "default"
    digest = hashlib.sha1(f"{app}\0{origin}\0{browser}".encode(), usedforsecurity=False).hexdigest()[:8]
    slug = lambda t: re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:20].strip("-") or "x"
    host = (urlsplit(origin).hostname or "default") if origin != "default" else "default"
    return f"{slug(app)}-{slug(host)}-{slug(browser)}-{digest}"


def _cfg(cfg):
    return core.config() if cfg is None else cfg


def profile_dir(cfg=None) -> Path:
    """The persistent browser profile of the config (`cfg`, else the config file): the QA sign-in lives here; the guard
    protects it."""
    return profiles_root() / profile_key(_cfg(cfg))


def _beside(cfg, suffix) -> Path:
    """A file of the profile's own next to it (.<key>.<suffix>): out of agents' reach, as the profiles folder is."""
    return profiles_root() / f".{profile_key(_cfg(cfg))}.{suffix}"


def signed_in_stamp(cfg=None) -> Path:
    """Written once qa-login's sign-in is verified (login-finish, session-check --record); removed when a new qa-login
    starts."""
    return _beside(cfg, "signed-in")


def open_stamp() -> Path:
    """How the `qa` browser open now was opened, {browser, settle, headed, profile_key, cwd, idle_ms, has_ua}:
    browser_open writes it, a close removes it. One for the one `qa` browser, whichever profile it holds (one per
    profile outlived its browser when the config changed); page-start reuses only a browser the explorer's own way
    opened for this config (warm_open)."""
    return profiles_root() / ".qa.open.json"


def profile_meta_path(cfg=None) -> Path:
    """The profile's non-secret facts (app, origin, browser, the sign-in window's User-Agent): never a cookie or token."""
    return _beside(cfg, "meta.json")


def read_profile_meta(cfg=None) -> dict:
    try:
        meta = json.loads(profile_meta_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def write_profile_meta(cfg, updates) -> None:
    cfg = _cfg(cfg)
    meta = {**read_profile_meta(cfg), **updates, "updated_at": core.now()}
    meta.update(app=cfg.get("app"), origin=_origin(str(cfg.get("qaBaseUrl") or "")), browser=cfg.get("browser"))
    _private_write(profile_meta_path(cfg), json.dumps(meta, indent=1) + "\n")


def _private_write(path: Path, text: str) -> None:
    """core.write, owner-only: the profiles folder's files say when you signed in and how."""
    core.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    core.write(path, text)
    os.chmod(path, 0o600)


_ENGINES = {"chrome": "chromium", "msedge": "chromium", "firefox": "firefox", "webkit": "webkit"}


def _engine_of(profile: Path, root: Path) -> str:
    """The engine a profile folder was made by: the old open stamp's browser, else its own files ('' unknown)."""
    try:
        said = json.loads((root / ".qa-open.json").read_text(encoding="utf-8")).get("browser")
        if said in _ENGINES:
            return _ENGINES[said]
    except (OSError, ValueError, AttributeError):
        pass
    if (profile / "Local State").exists() or (profile / "Default").is_dir():
        return "chromium"
    return "firefox" if (profile / "prefs.js").exists() else ""


def legacy_profile(cfg=None) -> Path | None:
    """The old `main` profile when it would become this config's on the next open: this config has none of its own,
    `main` is the only profile there is, and its engine fits the config's browser. Read only."""
    cfg = _cfg(cfg)
    root, key = profiles_root(), profile_key(cfg)
    legacy = root / LEGACY
    if key == LEGACY or os.path.lexists(root / key) or legacy.is_symlink() or not legacy.is_dir():
        return None
    try:
        others = [p for p in root.iterdir() if not p.name.startswith(".") and p.name != LEGACY and p.is_dir()]
    except OSError:
        return None
    engine = _engine_of(legacy, root)
    want = _ENGINES.get(str(cfg.get("browser") or ""), "")
    return legacy if not others and (not engine or not want or engine == want) else None


def ensure_profile_dir(cfg=None) -> Path:
    """The config's profile folder, owner-only; the old `main` one moved into its place when it fits (legacy_profile),
    with its sign-in stamp: the sign-in survives the upgrade."""
    cfg = _cfg(cfg)
    root, p = profiles_root(), profile_dir(cfg)
    core.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    if (legacy := legacy_profile(cfg)) is not None:
        with _flocked(root / ".migrate.lock"):
            if legacy_profile(cfg) is not None:  # still: another process may have moved it meanwhile
                os.rename(legacy, p)
                if (root / ".signed-in").is_file():
                    os.replace(root / ".signed-in", signed_in_stamp(cfg))
                (root / ".qa-open.json").unlink(missing_ok=True)
                write_profile_meta(cfg, {"migrated_from": LEGACY})
    p.mkdir(mode=0o700, exist_ok=True)
    os.chmod(p, 0o700)
    return p


@contextlib.contextmanager
def _flocked(path: Path, timeout: float = 15.0):
    """An exclusive flock on `path` (made owner-only), waited for up to `timeout` seconds, else BadInput."""
    import fcntl
    import time

    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise core.BadInput(
                        f"browser profile busy: another qa-mem call is opening, closing or resetting it ({path.name}); "
                        "try again in a moment"
                    ) from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


_HELD: set[str] = set()  # the profiles this process holds the lock of (profile_lock nests: login-finish opens one)


@contextlib.contextmanager
def profile_lock(cfg=None, timeout: float = 15.0):
    """The profile's lifecycle lock (open, close, sign-in hand-off, reset), so two terminals never open, close or wipe
    one profile at once; held by a whole explorer run it is not (the run marker serializes those). Re-entrant within a
    process."""
    key = profile_key(_cfg(cfg))
    if key in _HELD:
        yield
        return
    profiles_root().mkdir(mode=0o700, parents=True, exist_ok=True)
    with _flocked(profiles_root() / f".{key}.lock", timeout):
        _HELD.add(key)
        try:
            yield
        finally:
            _HELD.discard(key)


# ---------- the playwright-cli client ----------
# playwright-cli's entry loads ~7 MB of bundles (and on `open` an update check) before it runs its client: ~200 ms a
# call. The client started with node directly is the same code, with the same output and exit codes: ~35 ms.
CLIENT_ENV = "QA_SDET_PW_CLIENT"  # "0": start playwright-cli itself (the tests' sandbox; a client that misbehaves)
CLIENT = ("playwright-core", "lib", "tools", "cli-client", "cli.js")
# what Node prints when the client can't load (a module moved in an update, a syntax this Node can't read)
STARTUP_FAILED = re.compile(r"Cannot find module|ERR_MODULE_NOT_FOUND|ERR_REQUIRE_ESM|internal/modules/")
_client_found: dict[str, list[str] | None] = {}  # {"argv": [node, client] or None}
_client_lock = threading.Lock()


def _client():
    """[node, the client script] playwright-cli's entry would run, or None: switched off, no node, an entry that is not
    the @playwright/cli package's, or no client where Node's require from it looks (its own node_modules, then the
    folder the package sits in)."""
    if os.environ.get(CLIENT_ENV) == "0":
        return None
    with _client_lock:
        if "argv" not in _client_found:
            import shutil  # (tempfile, which core imports, has loaded it)

            entry, node, found = shutil.which("playwright-cli"), shutil.which("node"), None
            real = Path(os.path.realpath(entry)) if entry else None
            if real and node and real.name == "playwright-cli.js":
                for base in (real.parent / "node_modules", real.parent.parent.parent):
                    if base.joinpath(*CLIENT).is_file():
                        found = [node, str(base.joinpath(*CLIENT))]
                        break
            _client_found["argv"] = found
        return _client_found["argv"]


def pw_argv(args):
    """The command line of one playwright-cli command: its client through node when there is one, else playwright-cli."""
    return [*(_client() or ["playwright-cli"]), *args]


def pw_run(args, env, timeout=None, cwd=None):
    """One playwright-cli command (pw_argv), as subprocess.run gives it with its output as text: through the client. A
    client that fails to start runs it again through playwright-cli, as every later call of this process does. OSError
    and TimeoutExpired from playwright-cli itself reach the caller. `cwd`: the folder it runs in (playwright-cli keys
    its sessions by the nearest folder with a .playwright/ in it)."""
    argv = pw_argv(args)
    run = lambda cmd: subprocess.run(
        cmd, env=env, capture_output=True, text=True, errors="replace", timeout=timeout, cwd=cwd
    )
    if argv[0] == "playwright-cli":
        return run(argv)
    try:
        r = run(argv)
    except OSError:
        r = None
    if r is None or (r.returncode and not (r.stdout or "").strip() and STARTUP_FAILED.search(r.stderr or "")):
        with _client_lock:
            first = _client_found.get("argv") is not None
            _client_found["argv"] = None
        if first:
            notice("pw_client_fallback", {"detail": r.stderr if r is not None else "the client did not start"})
        return run(["playwright-cli", *args])
    return r


def pw_client_way():
    """How playwright-cli commands start here, for doctor."""
    c = _client()
    if not c:
        return "through playwright-cli"
    return f"started directly ({c[1]})"


DEFAULT_IDLE_MINUTES = 480  # the warm `qa` browser closes itself after 8 hours with no command (sessionIdleMinutes)


def idle_timeout_ms(cfg) -> int:
    """How long the warm headless `qa` browser waits unused before it closes itself: config sessionIdleMinutes (a whole
    number >= 0; 0: never, until qa-mem session-close), else 8 hours. Kept open, its session cookies and session
    storage last as long as the app's sign-in does."""
    v = (cfg or {}).get("sessionIdleMinutes")
    minutes = v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else DEFAULT_IDLE_MINUTES
    return minutes * 60_000


def browser_cmd(session, headed, url, browser, profile, idle_ms=DEFAULT_IDLE_MINUTES * 60_000):
    """The arguments of the `open` of a session on the profile (pw_run adds the program). A run's headless browser gets
    `idle_ms` (none when 0); a headed one (the user's sign-in window) never shuts by itself."""
    cmd = [f"-s={session}", "open", f"--browser={browser}", "--profile", str(profile)]
    idle = [f"--idle-timeout={idle_ms}"] if session == "qa" and not headed and idle_ms else []
    return cmd + (["--headed"] if headed else []) + idle + ([url] if url else [])


_URL_SPAN_RE = re.compile(r"https?://\S+", re.I)
_ENC_OAUTH_RE = re.compile(
    r"(?i)(%3f|%26|%23)(client_id|state|nonce|code|code_verifier|session_state)(%3d)"
    r"(?:[^&\s'\"<>)\]#%]+|%(?!26|23|22|27|20|3e|3c|29|5d)[0-9a-f]{2})+"
)


def _own_queries(text, hosts, sso=""):
    """playwright-cli's output with the query and fragment dropped from every URL outside allowedHosts or on ssoHost
    (case-insensitive scheme, IPv6 hosts, unencoded ()[]'\"<> in queries, and nested off-host/SSO URLs inside allowed
    URLs' queries). Found live: the sign-in page's URL was printed with its client id, state and nonce."""
    sso_hosts = {
        h for h in (_norm_host(sso)[1],) if h
    }  # "login.example.com:8443" is that host, as page_signed_in reads it

    def strip_tail(raw):
        tail = ""
        while raw and raw[-1] in ".,;:'\">)]}":
            if raw[-1] == "]" and re.fullmatch(r"https?://\[[0-9a-fA-F:.]+\]", raw, re.I):
                break
            tail = raw[-1] + tail
            raw = raw[:-1]
        return raw, tail

    def cut(m):
        raw, tail = strip_tail(m.group(0))
        if core.url_allowed(raw, hosts) and not core.url_allowed(raw, sso_hosts):
            if "?" in raw or "#" in raw:
                head, sep, rest = re.split(r"([?#])", raw, maxsplit=1)
                if re.search(r"https?://", rest, re.I):
                    rest = _URL_SPAN_RE.sub(cut, rest)
                if re.search(r"https?%3a%2f%2f", rest, re.I):
                    rest = _ENC_OAUTH_RE.sub(r"\1\2\3[REDACTED]", rest)
                return head + sep + rest + tail
            return raw + tail
        head = re.split(r"[?#]", raw, maxsplit=1)[0]
        return head + ("?…" if head != raw else "") + tail

    return _URL_SPAN_RE.sub(cut, text)


def _is_sign_in_capture(raw: bytes, sso_hosts: set[str], filename: str) -> bool:
    """Whether a `.playwright-cli/` capture file belongs to `sso_hosts` (#125): page snapshots check `- Page URL:`
    only (never an app page's logout link), network logs require no non-SSO app calls alongside the token request, and
    other captures check URL host boundaries (never raw substrings like `mylogin.example.com.cdn.net`)."""
    text = raw.decode("utf-8", errors="ignore")
    page_urls = re.findall(r"(?im)^[ \t]*-?[ \t]*Page URL:\s*(https?://\S+)", text)
    if page_urls:
        return any(core.url_allowed(u.rstrip(".,;:'\">)]}"), sso_hosts) for u in page_urls)
    urls = [m.group(0).rstrip(".,;:'\">)]}") for m in _URL_SPAN_RE.finditer(text)]
    if not urls:
        return False
    hits = [core.url_allowed(u, sso_hosts) for u in urls]
    if not any(hits):
        return False
    if filename.lower().startswith("network-") or re.search(r"^\s*\d+\.\s+\[[A-Z]+\]\s+https?://", text, re.M):
        return all(hits)
    return True


def _drop_sign_in_captures(cfg):
    """Delete the page captures that belong to ssoHost (workspace.capture_dirs), once a sign-in is recorded: a sign-in
    page's snapshot and console log hold its URL, and prune keeps a capture for 7 days (found live: 33 such files).
    Best effort; returns the count."""
    from . import plugin_log  # ops sits below this module

    sso = _norm_host(cfg.get("ssoHost"))[1]  # the host as page_signed_in reads it: no port, no trailing dot
    sso_hosts = {sso} if sso else set()
    n = 0
    for top in workspace.capture_dirs(plugin_log.resolve_project()) if sso_hosts else ():
        for dirpath, _, files in os.walk(top):
            for fn in files:
                f = os.path.join(dirpath, fn)
                try:
                    st = os.lstat(f)
                    if stat.S_ISREG(st.st_mode) and st.st_size < 20_000_000:
                        with open(f, "rb") as fh:
                            named = _is_sign_in_capture(fh.read(), sso_hosts, fn)
                        if named:
                            os.unlink(f)
                            n += 1
                except OSError:
                    continue
    return n


def session_open(name):
    """Whether playwright-cli holds session `name` open (in any project folder): its socket exists while it is open, and
    `close` removes it. playwright-cli puts them in $XDG_RUNTIME_DIR/playwright/cli, else <tmp>/pw-<user hash>/cli;
    where it can't be told (Windows), it is open."""
    if os.name == "nt":
        return True
    runtime = os.environ.get("XDG_RUNTIME_DIR") or ""
    if os.path.isabs(runtime):
        base = os.path.join(runtime, "playwright")
    else:
        import tempfile  # TMPDIR, else /tmp: Node's os.tmpdir()

        user = os.environ.get("USERNAME") or os.environ.get("USER") or "default"
        base = os.path.join(
            tempfile.gettempdir(), "pw-" + hashlib.sha1(user.encode(), usedforsecurity=False).hexdigest()[:8]
        )
    return bool(glob.glob(os.path.join(glob.escape(base), "cli", "?" * 16 + f"-{name}.sock")))


def _session_workspaces(name, recorded=None):
    """The folders to run a `close` of session `name` in when one in this folder left it open: playwright-cli keys a
    session by the nearest folder with a .playwright/ in it, so it was opened from another one. The folder its open was
    run in (`recorded`), then each its daemon files name (a folder with no .playwright/ above it: '/')."""
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright" / "daemon"
    found = [recorded] if recorded else []
    for f in glob.glob(os.path.join(glob.escape(str(base)), "*", f"{glob.escape(name)}.session")):
        try:
            cfg = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found.append(cfg.get("workspaceDir") or "/" if isinstance(cfg, dict) else "/")
    return [d for d in dict.fromkeys(found) if isinstance(d, str) and os.path.isdir(d)]


def _close(session, env, cfg=None):
    """Close session `name`; when it stays open (opened from another workspace), close it from there too."""
    stamp = {}
    if session == "qa":
        with contextlib.suppress(OSError, ValueError):
            stamp = json.loads(open_stamp().read_text(encoding="utf-8"))
        open_stamp().unlink(missing_ok=True)
    try:
        pw_run([f"-s={session}", "close"], env, 60)
    except (OSError, subprocess.TimeoutExpired):
        return  # the open reports a missing playwright-cli or a profile still in use
    for cwd in _session_workspaces(session, stamp.get("cwd") if isinstance(stamp, dict) else None):
        if not session_open(session):
            break
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            pw_run([f"-s={session}", "close"], env, 60, cwd=cwd)


PROC = Path("/proc")  # where a hung browser's processes are found (tests point it at a fake one)
STOP_GRACE = 3.0  # seconds a SIGTERM gets to let the browser write its cookies and storage before SIGKILL
KILL_GRACE = 1.0  # seconds to wait for /proc/<pid> teardown after SIGKILL


def _profile_pids(profile: Path) -> list[int]:
    """Your processes whose command line names `profile` (the daemon and the browser it launched on it)."""
    want, pids = str(profile), []
    for d in PROC.glob("[0-9]*"):
        try:
            if d.stat().st_uid != os.getuid():
                continue
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(a.decode("utf-8", "replace") in (want, f"--user-data-dir={want}", f"--profile={want}") for a in argv):
            pids.append(int(d.name))
    return pids


def _force_stop_profile(profile: Path) -> bool:
    """Stop a browser that hangs on close, and only it: SIGTERM to your processes on this profile, STOP_GRACE seconds
    to exit (a clean exit writes the cookie and storage databases; SIGKILL alone may lose a rotated refresh token),
    then SIGKILL to the ones left. Never playwright-cli kill-all, which kills every Playwright browser of the machine.
    True when none is left."""
    import signal
    import time

    pids = _profile_pids(profile)
    if not pids:  # none found: whatever hangs, it was not stopped
        return False
    for pid in pids:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    end = time.monotonic() + STOP_GRACE
    while pids and time.monotonic() < end:
        time.sleep(0.1)
        pids = [p for p in pids if (PROC / str(p)).exists()]
    still = set(_profile_pids(profile)) if pids else set()  # a pid freed and reused meanwhile is someone else's
    killed_pids = []
    for pid in pids:
        if pid in still:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
            killed_pids.append(pid)
    pids = [p for p in killed_pids if (PROC / str(p)).exists()]
    if pids:
        end = time.monotonic() + KILL_GRACE
        while pids and time.monotonic() < end:
            time.sleep(0.05)
            pids = [p for p in pids if (PROC / str(p)).exists()]
    return not pids


CLOSE_SECONDS = 60
OPEN_SECONDS = 90


def close_qa_safely(cfg=None, reason="") -> str:
    """Close the `qa` browser: `close` (from its own workspace too); one that hangs is stopped on its profile alone
    (_force_stop_profile). What happened, in a few words; a `session_closed` notice says why when `reason` does."""
    from . import plugin_log  # ops sits below this module

    cfg = _cfg(cfg)
    was_open = session_open("qa")
    try:
        ok, why = pw(["close"], CLOSE_SECONDS)
        hung = not ok and "timed out" in why
        if not hung and session_open("qa"):  # opened from another workspace
            was_open = True
            _close("qa", pw_env(), cfg)
            hung = os.name != "nt" and session_open("qa")
        if hung:
            killed = _force_stop_profile(profile_dir(cfg))
            plugin_log.notice(None, "browser_close_hung", {"killed": killed, "targeted": True})
            said = "browser close hung: stopped" if killed else "browser close hung; could not stop it"
        else:
            said = "browser closed" if ok or was_open else "no browser open"
    finally:
        open_stamp().unlink(missing_ok=True)
    if reason and said != "no browser open":
        plugin_log.notice(None, "session_closed", {"reason": reason})
    return said


def _open_locked(cfg, url, session, headed, settle, user_agent):
    """browser_open's open, under the profile lock: (exit code, playwright-cli's result or None when it could not run)."""
    browser = cfg["browser"]
    ua = (user_agent or read_profile_meta(cfg).get("headed_user_agent")) if session == "qa" and not headed else None
    env = pw_env(settle, ua if isinstance(ua, str) else None)
    # both sessions use the config's profile, which opens in one browser only: the other one stops first. A sign-in
    # always stops a run's browser; a run stops qa-login only when it is open, or when the open finds the profile in use
    other = "qa-login" if session == "qa" else "qa"
    closed = other == "qa" or session_open(other)
    if closed:
        _close(other, env, cfg)
    profile = ensure_profile_dir(cfg)  # after the close: the old `main` profile never moves under a running browser
    if session == "qa-login":  # a new sign-in starts: until it is verified (login-finish), doctor says to sign in
        signed_in_stamp(cfg).unlink(missing_ok=True)
    if session == "qa":  # the browser it replaces, if any, was opened some other way
        open_stamp().unlink(missing_ok=True)
    idle = idle_timeout_ms(cfg)
    for _ in range(2):
        try:  # captured (the daemon gets its own stdio, so this returns) to translate the profile-in-use error
            # not a vulnerability (S6350): an argument list (no shell) from the user's own config, which agents can't
            # write
            r = pw_run(browser_cmd(session, headed, url, browser, profile, idle), env, OPEN_SECONDS)  # NOSONAR
        except OSError as e:
            print(f"browser tool failed: can't run playwright-cli ({e}); npm i -g @playwright/cli", file=sys.stderr)
            return 2, None
        except subprocess.TimeoutExpired:
            print(f"browser tool failed: playwright-cli open timed out after {OPEN_SECONDS}s", file=sys.stderr)
            return 2, None
        if closed or "browser is already in use" not in f"{r.stderr}\n{r.stdout}".lower():
            break
        _close(other, env, cfg)  # its socket wasn't where it was looked for
        closed = True
    code_ = r.returncode if r.returncode >= 0 else 128 - r.returncode  # killed by signal N: exit 128+N like a shell
    if session == "qa" and not code_:
        stamp = {"browser": browser, "settle": settle, "headed": headed, "profile_key": profile_key(cfg)}
        stamp |= {"cwd": os.getcwd(), "idle_ms": idle, "has_ua": bool(ua)}
        _private_write(open_stamp(), json.dumps(stamp))
    return code_, r


def browser_open(url=None, session="qa", headed=False, settle=None, user_agent=None):
    """`qa-mem browser-open [url] [--session qa|qa-login] [--headed]`; `settle` (ms) is how long each action of the
    session waits for what it set off (pw_env). The headless `qa` browser runs with the sign-in window's User-Agent
    (`user_agent`, else the one login-finish kept in the profile's meta)."""
    if session not in ("qa", "qa-login"):
        raise core.BadInput("browser-open: --session must be qa or qa-login")
    browser, where, cfg = None, f'set "browser" in {core.CONFIG}', {}
    try:
        cfg = core.config(strict=True)
        browser = cfg.get("browser")
    except OSError:
        where = f'{core.CONFIG} is missing; create it with a "browser" key'
    except ValueError as e:
        where = f"{core.CONFIG} isn't valid JSON ({e}); fix it"
    if browser not in core.BROWSERS:
        raise core.BadInput(
            f"browser-open: config browser must be one of {', '.join(core.BROWSERS)} (got {browser!r}): "
            f"{where} (`qa-mem browsers` lists what's installed)"
        )
    with profile_lock(cfg):
        code_, r = _open_locked(cfg, url, session, headed, settle, user_agent)
    if r is None:
        return code_
    hosts = core.allowed_hosts(cfg)
    sso = core.as_text(cfg.get("ssoHost"))
    r_out, r_err = _own_queries(r.stdout or "", hosts, sso), _own_queries(r.stderr or "", hosts, sso)
    text = f"{r_err}\n{r_out}"
    # the category is the first stderr line, as the explorer and the skills report it
    if "browser is already in use" in text.lower():
        # playwright-cli's hint (--isolated) would drop the sign-in; say what actually holds the profile
        print(
            "browser profile in use: another qa-sdet browser holds this app's profile (a /qa-sdet:qa-login window not "
            "finished, or a run in another project folder). Close it with `qa-mem session-close` and retry; never use "
            "--isolated, it has no login.",
            file=sys.stderr,
        )
        code_ = code_ or 1
    elif code_:
        first = next(
            (x.strip() for x in text.splitlines() if x.strip() and not x.lstrip().startswith("#")),
            f"playwright-cli exited {code_}",
        )  # (not a Markdown heading such as "### Error")
        kind = (
            f"browser {browser} can't start" if browser in text.lower() else "browser tool failed"
        )  # the error names it
        print(f"{kind}: {core.short(first, 200)}", file=sys.stderr)
    sys.stdout.write(r_out)
    sys.stderr.write(r_err)
    return code_


def _norm_host(raw):
    s = str(raw or "").strip().lower()
    if not s:
        return "", ""
    try:
        # not a vulnerability (S5332): a scheme added only to parse a bare host; nothing is fetched
        u = urlsplit(s if "://" in s else "http://" + s)  # NOSONAR
        port = u.port
    except ValueError:
        return "", ""
    hostname = (u.hostname or "").rstrip(".")
    host = f"[{hostname}]" if ":" in hostname else hostname  # an IPv6 address keeps its brackets
    # location.host leaves the default port out; a trailing dot goes from the name, before its port too
    return (host + (f":{port}" if port and port not in (80, 443) else "")), hostname


def unwrap_raw(text):
    t = (text or "").strip()
    try:
        v = json.loads(t)
        return v if isinstance(v, (dict, str)) else t
    except ValueError:
        return t


# playwright-cli settings every session qa-sdet opens gets: the session's daemon reads them when it opens, so they hold
# for every later call on it, the explorer's own too (checked in a real browser, playwright-cli 0.1.24). 0.1.24 sets
# snapshotMode "full" over any env or config (resolveCLIConfigForCLI): each action still writes a page-*.yml there.
PW_TUNING = {
    "PLAYWRIGHT_MCP_WEBMCP": "false",  # no scan of each frame for tools the page registers, after every action
    "PLAYWRIGHT_MCP_CONSOLE_LEVEL": "error",  # its console log file keeps errors only (`console` reads the browser's)
    "PLAYWRIGHT_MCP_CODEGEN": "none",  # no "### Ran Playwright code" in each action's output (recording-stop keeps it)
    "NO_UPDATE_NOTIFIER": "1",  # an `open` never waits on `npm view` (once a day, up to 1.5 s)
    # .playwright-cli/ kept under 20 MB, oldest first (never this call's files; evidence/ and scratch/ are elsewhere)
    "PLAYWRIGHT_MCP_OUTPUT_MAX_SIZE": str(20 * 1024 * 1024),
}


def pw_env(settle=None, user_agent=None):
    """The environment playwright-cli runs with: no PLAYWRIGHT_MCP_* / PWTEST_* of the user's (storage state, isolated,
    browser, user data dir… would override the profile or break the launch), PW_TUNING, and Node's compile cache (each
    playwright-cli call starts Node; a call of the explorer's own, which this env doesn't reach, compiles as before).
    `settle` (ms): how long each action waits for what it set off, read when the session opens. None keeps
    playwright-cli's 500, which the explorer's session needs (at 200 a click on a filter that waits 300 ms read the old
    list); 0 for a session nobody clicks in (session-check)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PLAYWRIGHT_MCP_", "PWTEST_"))}
    env.update(PW_TUNING, NODE_COMPILE_CACHE=str(core.DATA_DIR / "node-cache"))
    if settle is not None:
        env["PLAYWRIGHT_MCP_TIMEOUT_SETTLE"] = str(settle)
    if user_agent:  # the sign-in window's: an app or IdP that binds a session to it keeps it in the headless browser
        env["PLAYWRIGHT_MCP_USER_AGENT"] = user_agent
    return env


def close_qa(env, cfg=None):
    _close("qa", env, cfg)


# The page as a sign-in check reads it. A password field counts only when it is shown (not hidden, disabled,
# zero-size, see-through or under aria-hidden/inert), and on the app only when it is no change-password form (two
# password fields, or a settings/profile/account page that says "new password" and never "sign in", "log on" or the
# like, its submit inputs' values read too): found live, a hidden one in a modal and a settings page's Change password
# read as an expired session. One field with autocomplete new-password is still a sign-in (a common way to block
# autofill, issue #228).
PAGE_STATE_JS = r"""(() => {
  const shown = el => { if (el.disabled || el.closest('[aria-hidden="true"],[inert]')) return false;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  const pw = [...document.querySelectorAll('input[type="password"]')].filter(shown);
  const words = el => { const form = el.closest('form'), at = form || document;
    const values = [...at.querySelectorAll('input[type=submit], input[type=button], input[type=image]')].map(b => b.value || b.alt || '');
    return [((form || document.body || {}).innerText || ''), ...values].join(' ').toLowerCase(); };
  const signIn = t => /sign ?in|log ?in|logon|(?:sign|log) ?on\b/.test(t);
  const change = el => { const form = el.closest('form') || document;
    const t = words(el) + ' ' + location.pathname.toLowerCase();
    return [...form.querySelectorAll('input[type="password"]')].filter(shown).length > 1 || (!signIn(t)
      && /new password|change password|confirm password/.test(t) && /settings|profile|account|users|password/.test(t)); };
  const nav = performance.getEntriesByType('navigation')[0] || {};
  return {host: location.host, path: location.pathname, hasPassword: pw.length > 0, login: pw.some(el => !change(el)),
    code: (q => /[?&]SAMLResponse=/.test(q) || (/[?&]code=/.test(q) && /[?&]state=/.test(q)))(location.search + '&' + location.hash.slice(1)),
    readyState: document.readyState,
    status: nav.responseStatus || 0, netError: location.protocol === 'chrome-error:' || location.href === 'about:neterror'};
})()"""


def page_signed_in(cfg, parsed):
    """(signed_in, status) of a PAGE_STATE_JS result: signed_in is False on ssoHost or on a page that shows a sign-in
    password field (`login`; an older result's `hasPassword`)."""
    sso_netloc, sso_host = _norm_host(cfg.get("ssoHost"))
    cur_netloc, cur_host = _norm_host(parsed.get("host"))
    is_sso = bool(sso_host) and (
        (":" in sso_netloc and cur_netloc == sso_netloc) or (":" not in sso_netloc and cur_host == sso_host)
    )
    status = parsed.get("status") if isinstance(parsed.get("status"), int) else 0
    return not (is_sso or parsed.get("login", parsed.get("hasPassword"))), status


def stored_build():
    """The build the user last recorded with `qa-mem stale`, or None. Read-only: never creates the DB."""
    try:
        con = core.connect_ro(timeout=1)
        if con is None:
            return None
        try:
            row = con.execute("SELECT value FROM meta WHERE key='build'").fetchone()
        finally:
            con.close()
    except (OSError, sqlite3.Error):
        return None
    build = core.norm_build(row[0]) if row else core.UNKNOWN
    return None if build == core.UNKNOWN else build


BUILD_PART = 60  # characters of one buildSource's text kept in a joined build; a longer one goes in as its digest


def build_js(bs, hosts):
    """The eval that reads one buildSource ({type: selector|url|header, value}), or None for anything else."""
    bs = bs if isinstance(bs, dict) else {}
    btype, bval = bs.get("type"), str(bs.get("value") or "").strip()
    if btype == "selector" and bval:  # up to 2 s for a page that draws it after loading (page-start reads it early)
        return (
            "(async () => { for (let i = 0; i < 20; i++) { "
            f"const t = (document.querySelector({json.dumps(bval)})?.textContent || '').trim(); "
            "if (t) return t; await new Promise(r => setTimeout(r, 100)); } return ''; })()"
        )
    own_path = bval.startswith("/") and bval[1:2] not in ("/", "\\")  # "//host" and "/\\host" fetch that host
    # an answer that is not ok (a 404 or 500 page) is no build: the eval fails, and the build is unknown
    failed = "{ throw new Error('the build source answered HTTP ' + r.status); }"
    if btype == "url" and bval and (own_path or core.url_allowed(bval, hosts)):
        return f"fetch({json.dumps(bval)}).then(r => {{ if (!r.ok) {failed} return r.text(); }})"
    if btype == "header" and bval:
        return (
            f"fetch(location.href).then(r => {{ if (!r.ok) {failed} return r.headers.get({json.dumps(bval)}) || ''; }})"
        )
    return None


def _build_notice(bs, error):
    """A `build_unreadable` notice in the project's plugin log: the run goes on with build `unknown`, which hides
    nothing on the page but makes every page look stale; the eval's first line says why. Best effort."""
    first = next((x.strip() for x in str(error).splitlines() if x.strip()), "")
    notice("build_unreadable", {"source": str(bs.get("type")), "detail": first[:200]})


def notice(kind, fields):
    """A notice in the plugin log of the project qa-mem runs for (plugin_log.notice: the live run's, never raises)."""
    from . import plugin_log

    plugin_log.notice(None, kind, fields)


def _build_sources(cfg, hosts):
    """([(buildSource, its eval)], build): the sources the build is read from in the page, or none and the build
    itself: with no buildSource, the build recorded by `qa-mem stale`; with one not readable as written, unknown (and a
    notice)."""
    listed = cfg.get("buildSource")
    if listed is None or listed == "":  # unset, as doctor reads it
        return [], stored_build() or core.UNKNOWN
    sources = listed if isinstance(listed, list) else [listed]
    scripts = [build_js(bs, hosts) for bs in sources]
    if not scripts or not all(scripts):  # configured but not readable as written: no build is claimed
        bad = next((bs for bs, bjs in zip(sources, scripts, strict=True) if not bjs), None)
        _build_notice(
            bad if isinstance(bad, dict) else {}, "not {type: selector|url|header, value} (a url on allowedHosts)"
        )
        return [], core.UNKNOWN
    return list(zip(sources, scripts, strict=True)), None


def _joined_build(sources, reads):
    """The build from each source's read, in order ((text, None), or (None, why) for one that failed): joined with '+';
    a part that failed or read empty leaves it unknown, with a notice naming its source. A text too long to keep (one
    source: over core.MAX_TEXT; a list's part: over BUILD_PART) goes in as the digest of all of it, so a `url` source on
    the app's own page is a fingerprint of the page: its hashed bundle names sit past the first 300 characters."""
    parts = []
    whole = core.MAX_TEXT if len(sources) == 1 else BUILD_PART
    for bs, (text, error) in zip(sources, reads, strict=False):  # reads stop at the first that failed
        if error is not None:
            _build_notice(bs, error)
            return core.UNKNOWN  # as a timeout: session-check --build prints it, page-start too
        flat = " ".join(core.as_text(text).split())
        part = core.norm_build(flat)
        if part != core.UNKNOWN and len(flat) > whole:
            part = hashlib.sha1(flat.encode(), usedforsecurity=False).hexdigest()[:10]
        parts.append(part)
        if part == core.UNKNOWN:
            _build_notice(bs, "the source read as empty (no such element, or no text)")
    return core.UNKNOWN if core.UNKNOWN in parts else "+".join(parts)


def _read_build(cfg, hosts, env):
    """The build per config buildSource (selector, url or header), or core.UNKNOWN. With no buildSource, the build
    recorded by `qa-mem stale`; with one, only the live read, so a broken buildSource isn't hidden by an old build.
    A list of sources (an app shell and the modules deployed on their own) is read in order and joined with '+': a
    deploy of any part is a new build, and a part that can't be read leaves the build unknown. An eval per source:
    page-start reads them all in its sign-in check's run-code (start_code).
    shortcut: one build for the whole app, so a module's deploy marks every page stale; keep a build per module
    (compared per page in memory) when re-verifying the other modules costs too much."""
    pairs, build = _build_sources(cfg, hosts)
    reads: list[tuple[str | None, str | None]] = []
    for _, bjs in pairs:
        try:
            br = pw_run(["-s=qa", "--raw", "eval", bjs], env, 20)
        except (OSError, subprocess.TimeoutExpired) as e:
            reads.append((None, str(e)))
            break
        # an error playwright-cli prints as its answer, exit 0, is no build (found by the code audit: `### Error
        # TypeError...` was printed as the build), as pw_raw reads it
        if br.returncode != 0 or (br.stdout or "").lstrip().startswith("### Error"):
            reads.append((None, br.stderr or br.stdout or f"the eval exited {br.returncode}"))
            break
        raw_b = unwrap_raw(br.stdout)
        reads.append((raw_b if isinstance(raw_b, str) else br.stdout, None))
    return _joined_build([bs for bs, _ in pairs], reads) if pairs else build


# the iframes session.FRAME can enter (`iframe:visible`: a box, and not hidden): an app shell keeps hidden modules mounted
VISIBLE_FRAMES_JS = (
    "[...document.querySelectorAll('iframe')].filter(f => { const r = f.getBoundingClientRect(); "
    "return r.width > 0 && r.height > 0 && (f.checkVisibility ? f.checkVisibility() : true) "
    "&& getComputedStyle(f).visibility !== 'hidden'; }).length"
)


# The keyboard walk (PAGE_RC kind keyboard): real Tab presses (page.keyboard, as a person's keys), never Enter, Space or a
# click, so nothing is pressed or sent. Each document first notes every control's look before it has the focus, kept
# under a symbol on its window (no attribute is set); then each Tab reads what has the focus (inside the frame that
# holds it): its label, whether its look changed (a focus ring, a shadow, a colour; a transition is waited out), whether
# it left the open dialog. Focus that stays put, or comes back to a stop but the first, is a trap (Shift+Tab says
# whether it lets go); back at the first stop, the walk wrapped: the controls never reached are listed, and Shift+Tab
# must retrace up to 5 stops.
KEYBOARD_RC = r"""
  const keyboard = async () => { const kb = D.kb, top = page.mainFrame(), K = 'qa-sdet-keyboard';
    const base = ([K, cand, dlg]) => {
      const look = el => { const c = getComputedStyle(el);
        return [c.outlineStyle === 'none' ? '' : c.outlineStyle + ' ' + c.outlineWidth + ' ' + c.outlineColor, c.boxShadow,
          c.borderColor, c.backgroundColor, c.color, c.textDecorationLine].join('|'); };
      const vis = el => { const r = el.getBoundingClientRect(), c = getComputedStyle(el);  // checkVisibility: a closed <details>
        return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none' && (!el.checkVisibility || el.checkVisibility()); };
      const label = el => { const by = id => (document.getElementById(id) || {}).textContent || '';
        const role = el.getAttribute('role'), field = /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);
        const own = l => [...l.childNodes].filter(n => !(n.nodeType === 1 && n.matches('input, select, textarea, output, button')))
          .map(n => n.textContent).join(' ');  // a label's words, not those of the control inside it
        const name = (el.getAttribute('aria-label') || (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(by).join(' ')
          || (el.labels && el.labels.length ? own(el.labels[0]) : '') || el.getAttribute('placeholder')
          || (field ? '' : el.textContent) || el.getAttribute('title') || el.getAttribute('name') || (el.id ? '#' + el.id : ''))
          .replace(/\s+/g, ' ').trim().slice(0, 40);
        return el.tagName.toLowerCase() + (role ? '[role=' + role + ']' : '') + (name ? ' "' + name + '"' : ''); };
      const M = window[Symbol.for(K)] = {map: new WeakMap(), els: [], seen: new Set(), look, vis, label};
      const note = el => { const now = el === document.activeElement;
        M.map.set(el, {i: M.els.push(el) - 1, look: now ? null : look(el), up: now || !el.parentElement ? null : look(el.parentElement)}); };
      for (const el of document.querySelectorAll(cand)) note(el);
      M.note = note;
      const ds = dlg ? [...document.querySelectorAll(dlg)].filter(vis) : [];
      M.modal = ds[ds.length - 1] || null;
      return M.modal ? label(M.modal) : null; };
    const active = async K => { const M = window[Symbol.for(K)], el = document.activeElement;
      if (!M) return {gone: true};
      if (!el || el === document.body || el === document.documentElement) return {body: true};
      const outside = Boolean(M.modal && !M.modal.contains(el));
      if (/^I?FRAME$/.test(el.tagName)) { M.seen.add(el);
        return {frame: [...document.querySelectorAll('iframe')].indexOf(el), outside, label: M.label(el),
          ident: [[...document.querySelectorAll('iframe')].filter(M.vis).indexOf(el), el.id, el.getAttribute('name') || '']}; }
      if (!M.map.has(el)) M.note(el);
      const e = M.map.get(el); M.seen.add(el);
      await Promise.race([Promise.all(el.getAnimations().map(a => a.finished.catch(() => {}))), new Promise(r => setTimeout(r, 300))]);
      const c = getComputedStyle(el), up = el.parentElement;
      const ring = e.look === null ? (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) > 0) || c.boxShadow !== 'none'
        : M.look(el) !== e.look || (e.up !== null && Boolean(up) && M.look(up) !== e.up);
      return {i: e.i, label: M.label(el), ring, outside}; };
    const unreached = K => { const M = window[Symbol.for(K)]; if (!M) return [];
      const seen = [...M.seen], group = '[role=menu], [role=menubar], [role=listbox], [role=tablist], [role=grid], [role=tree], [role=treegrid], [role=radiogroup], [role=toolbar]';
      return M.els.filter(el => el.isConnected && !M.seen.has(el) && M.vis(el) && (!M.modal || M.modal.contains(el))
        && !el.matches(':disabled, [aria-disabled=true], iframe, [tabindex^="-"]') && !el.closest('[inert], [aria-hidden=true]')
        && !seen.some(s => s.contains(el) || el.contains(s))
        && !(el.closest(group) && seen.some(s => el.closest(group).contains(s)))
        && !(el.type === 'radio' && seen.some(s => s.type === 'radio' && s.name === el.name && s.form === el.form)))
        .map(M.label).slice(0, 20); };
    const dialog = await top.evaluate(base, [K, kb.cand, kb.dlg]);
    const iframes = await page.$$('iframe'), docs = new Map(), idents = new Map();
    const frameOf = async i => { if (!docs.has(i)) { let f = null;
        try { f = await iframes[i].contentFrame(); if (f) await f.evaluate(base, [K, kb.cand, '']); } catch (e) { f = null; }
        docs.set(i, f); }
      return docs.get(i); };
    const read = async () => { let r; try { r = await top.evaluate(active, K); } catch (e) { return {error: said(e)}; }
      if (r.frame === undefined || r.frame < 0) return r.i === undefined ? r : {...r, key: 't' + r.i, frame: null};
      const f = await frameOf(r.frame), at = {frame: r.ident, outside: r.outside}; idents.set(r.frame, r.ident);
      let x = {body: true}; try { x = f ? await f.evaluate(active, K) : x; } catch (e) {}
      if (x.i === undefined) return {...at, key: 'f' + r.frame, label: r.label, ring: true};  // the frame's own document
      return {...x, ...at, key: r.frame + ':' + x.i}; };
    const out = {in_modal: Boolean(dialog), dialog, wrapped: false, stops: [], traps: [], escaped_modal: [], no_focus_ring: [],
      unreachable: [], reverse_mismatch: []};
    const keys = [], entry = r => [r.label, r.frame];
    let bodies = 0, last = null, trapped = false;
    for (let n = 0; n < kb.stops; n++) {
      await page.keyboard.press('Tab');
      const r = await read();
      if (r.error) { out.error = r.error; break; }
      if (r.body || r.gone) { if (++bodies > 2) break; last = null; continue; }
      bodies = 0;
      const j = keys.indexOf(r.key);
      if (r.key === last) { await page.keyboard.press('Shift+Tab'); const b = await read(); trapped = true;
        out.traps.push([r.label + ': Tab keeps the focus here' + (b.key === r.key ? ', Shift+Tab too' : ' (Shift+Tab lets go)'), r.frame]); break; }
      if (j === 0) { out.wrapped = true; break; }
      if (j > 0) { trapped = true;
        out.traps.push(['Tab cycles through ' + out.stops.slice(j).map(s => s[0]).join(' > ') + ' and never reaches the rest', r.frame]); break; }
      keys.push(r.key); last = r.key; out.stops.push(entry(r));
      if (!r.ring) out.no_focus_ring.push(entry(r));
      if (r.outside) out.escaped_modal.push(entry(r)); }
    if (!trapped && keys.length > 1) { let at = out.wrapped ? 0 : keys.length - 1;
      for (let n = 0; n < Math.min(5, keys.length - 1); n++) { const want = (at - 1 + keys.length) % keys.length;
        await page.keyboard.press('Shift+Tab'); let r = await read();
        for (let b = 0; b < 2 && (r.body || r.gone); b++) { await page.keyboard.press('Shift+Tab'); r = await read(); }
        if (r.key !== keys[want]) { out.reverse_mismatch.push(['Shift+Tab from ' + out.stops[at][0] + ' went to '
          + (r.label || 'the page') + ', not ' + out.stops[want][0], out.stops[at][1]]); break; }
        at = want; } }
    if (out.wrapped && !trapped) { out.unreachable = (await top.evaluate(unreached, K)).map(l => [l, null]);
      for (const [i, f] of docs) if (f && !dialog) {
        try { out.unreachable.push(...(await f.evaluate(unreached, K)).map(l => [l, idents.get(i)])); } catch (e) {} } }
    return out; };"""


# One run-code call (Node, with Playwright's page) reads a page script in the top document and in each shown iframe at
# once, with each iframe's [id, name] and host in the same pass: playwright-cli waits its settle (500 ms) after every
# call, so an eval per frame waited it again for each frame. A look is {top, expr}: the expression the top document
# answers ({v, frames} or the harvester's own) and the one each frame answers. The scripts and every value enter as one
# JSON literal (__DATA__), never as code; the scripts run in the page, as an eval's do. Kind narrow and dark set the
# window size or the color scheme and put it back in a `finally`; kind start is page-start's first look
# (session.start_code): the page state, then, on the target's own host, signed in, with no HTTP error, the build
# sources (a url or header read through the context's own request, which the page's request log doesn't list and the
# settle doesn't wait for; the page's fetch when that fails; an answer that is not ok is no build) and the looks.
PAGE_RC = r"""async page => { const D = __DATA__;
  const said = e => String((e && e.message) || e).slice(0, 300);
  const settle = async () => { const t0 = Date.now(); let s = null, last = '', since = Date.now(), via = false, seen = '';
    for (;;) { let wait = D.poll; try { s = await page.evaluate(D.state); } catch (e) { s = null; }  // a navigation in flight
      if (s) { const onTarget = s.host === D.host, passing = s.code || /(^|[\/._-])(sso|signin-oidc|[a-z0-9]*callback)([\/._-]|$)/i.test(s.path);
        if ((D.sso && s.host.split(':')[0] === D.sso) || passing) via = true;  // a sign-in round trip, on its way back
        const key = s.host + s.path + (s.login ? '!' : '');
        if (onTarget && !s.login && !passing && s.readyState !== 'loading') {  // the same page a moment later: it stays
          if (seen === key) return {...s, refreshed: via};
          seen = key; wait = D.confirm; } else seen = '';
        if (key !== last) { last = key; since = Date.now(); }
        else if (s.login && s.readyState === 'complete' && Date.now() - since >= D.stable) return {...s, refreshed: via, stable: true};
        if (!onTarget) via = true; } else seen = '';
      if (Date.now() - t0 >= D.settle) return s ? {...s, refreshed: via, unsettled: true} : {error: 'the page never answered'};
      await page.waitForTimeout(wait); } };
  const frame = async (h, i, expr) => { try { const f = await h.contentFrame(); if (!f) return {i, gone: true};
      const [v, ident] = await Promise.all([f.evaluate(expr), h.evaluate(el => [el.id, el.getAttribute('name') || ''])]);
      let host = ''; try { host = new URL(f.url()).host; } catch (e) {}
      return {i, v, ident, host}; } catch (e) { return {i, error: said(e)}; } };
  const everywhere = async look => { const top = await page.evaluate(look.top);
      const n = Math.min(Number(top && top.frames) || 0, D.max);
      const hs = (await page.locator('iframe:visible').elementHandles()).slice(0, n);
      return {top, frames: await Promise.all(hs.map((h, i) => frame(h, i, look.expr)))}; };
  const fetched = async b => { const u = new URL(b.type === 'url' ? b.value : page.url(), page.url()).href;
      let r = null; try { r = await page.context().request.get(u, {timeout: 10000}); } catch (e) {}
      if (r && r.ok()) return b.type === 'url' ? r.text()
        : r.headersArray().filter(h => h.name.toLowerCase() === b.value.toLowerCase()).map(h => h.value).join(', ');
      return page.evaluate(([u, url, h]) => fetch(u).then(r => { if (!r.ok) throw new Error('the build source answered HTTP ' + r.status);
        return url ? r.text() : (r.headers.get(h) || ''); }), [u, b.type === 'url', b.value]); };
__KEYBOARD__
  const build = async b => { try { const t = b.type === 'selector' ? await page.evaluate(async sel => {
        for (let i = 0; i < 20; i++) { const t = ((document.querySelector(sel) || {}).textContent || '').trim(); if (t) return t;
          await new Promise(r => setTimeout(r, 100)); } return ''; }, b.value) : await fetched(b);
      return {text: String(t ?? '')}; } catch (e) { return {error: said(e)}; } };
  if (D.kind === 'start') { let s = await settle(), retried = false;
    if (!s.error && (s.netError || !s.host || (s.host === D.host && s.status >= 500))) {
      await page.waitForTimeout(1500); await page.goto(D.url).catch(() => {}); s = {...await settle(), retried: true}; }
    else if (!s.error && s.refreshed && s.host === D.host && D.path && s.path !== D.path) {
      await page.goto(D.url).catch(() => {}); s = {...await settle(), refreshed: true}; }
    if (s.error || s.host !== D.host || s.login || s.status >= 400 || s.netError) return s;
    const builds = await Promise.all(D.builds.map(build));
    return {...s, builds, looks: await Promise.all(D.looks.map(l => everywhere(l).catch(e => ({error: said(e)}))))}; }
  if (D.kind === 'narrow') { const size = await page.evaluate('[innerWidth, innerHeight]');
    try { await page.setViewportSize(D.size); return {size, ...(await everywhere(D.looks[0]))}; }
    finally { await page.setViewportSize({width: size[0] || 1280, height: size[1] || 800}); } }
  if (D.kind === 'dark') { const light = await everywhere(D.looks[0]);
    try { await page.emulateMedia({colorScheme: 'dark'}); return {light, dark: await everywhere(D.looks[0])}; }
    finally { await page.emulateMedia({colorScheme: null}); } }
  if (D.kind === 'keyboard') return keyboard();
  return everywhere(D.looks[0]); }""".replace("__KEYBOARD__", KEYBOARD_RC)


def look(expr):
    """The look of a page script whose value is JSON: {v, frames} in the top document, the value in a frame."""
    return {"top": f"({{v: {expr}, frames: {VISIBLE_FRAMES_JS}}})", "expr": expr}


def page_data(kind, looks, **data):
    """The data of a PAGE_RC kind, as page_script puts it in."""
    return {"kind": kind, "looks": looks, "max": MAX_FRAMES, **data}


def page_code(kind, looks, **data):
    """The run-code script of a PAGE_RC kind: its data in one JSON literal (ASCII: every other character escaped)."""
    return PAGE_RC.replace("__DATA__", json.dumps(page_data(kind, looks, **data)))


AUTH_SETTLE_MS, POLL_MS, STABLE_LOGIN_MS = 10_000, 250, 2_500  # a silent sign-in redirect's time to land back
# A page of the target with no sign-in field is accepted only when a second read this long after the first still shows
# it: an app shell that finds no session goes to the sign-in page a moment after it loads (issue #227). Every sign-in
# check of a signed-in page costs this, and one more read.
CONFIRM_MS = 500


def start_code(url, pairs, looks, sso=""):
    """The sign-in check's one run-code (PAGE_RC, kind start), page-start's and session-check's: the page state
    (PAGE_STATE_JS) once it settles (a page of the target with no sign-in field read twice, CONFIRM_MS apart; a silent
    sign-in redirect lands back within AUTH_SETTLE_MS; a sign-in page that stays STABLE_LOGIN_MS is one; a navigation in
    flight is waited out, `refreshed` when it went through the sign-in host or a callback); an HTTP 5xx or an app it
    could not reach tried once more after 1.5 s; a silent sign-in that landed elsewhere sent back to the url once. Then, on the target's own host, signed in with no HTTP error, every build
    source in order (`builds`: [{text} or {error}]) and the probes' looks (`looks`, in the order given): one call, so
    playwright-cli's settle is waited once, not once a read. Every value enters as JSON data."""
    sources = [{"type": bs.get("type"), "value": str(bs.get("value") or "").strip()} for bs, _ in pairs]
    parts = urlsplit(url)
    data = {"host": _norm_host(parts.netloc)[0], "url": url, "path": parts.path or "/", "sso": _norm_host(sso)[1]}
    data |= {"settle": AUTH_SETTLE_MS, "poll": POLL_MS, "stable": STABLE_LOGIN_MS, "confirm": CONFIRM_MS}
    return page_code("start", looks, state=PAGE_STATE_JS, builds=sources, **data)


def _start_build(cfg, hosts, env, pairs, parsed):
    """The build of a page that opened signed in: from start_code's `builds`; read source by source when they didn't run
    there (the page went on to another allowed host than the target's)."""
    builds = parsed.get("builds")
    if not isinstance(builds, list) or len(builds) != len(pairs):
        return _read_build(cfg, hosts, env)
    reads: list[tuple[str | None, str | None]] = []
    for b in builds:
        b = b if isinstance(b, dict) else {}
        reads.append((str(b["text"]), None) if isinstance(b.get("text"), str) else (None, str(b.get("error") or b)))
    return _joined_build([bs for bs, _ in pairs], reads)


def _expired_reason(signed_in, off):
    """Why a page is no signed-in page of the app: a sign-in page (ssoHost, a password field), or a host that is none of
    allowedHosts (the sign-in page of another provider, a redirect away): the page is named, its address is not."""
    if not signed_in:
        return "session expired, run /qa-sdet:qa-login"
    return (
        f"session expired, run /qa-sdet:qa-login: the page is on {core.short(off, 80)}, outside allowedHosts "
        "(add that host to allowedHosts if it is the app)"
    )


SIGNED_IN, EXPIRED = ("valid", "refreshed"), ("expired", "missing_auth", "off_host")  # SignIn.state's
DISCONNECTED_RE = re.compile(
    r"\bbrowser(?:\s+['\"][^'\"]+['\"])?\s+is not open"
    r"|target (?:page, context or browser )?(?:has been )?closed"
    r"|browser has been closed"
    r"|has been disconnected"
    r"|broken pipe|econnrefused|econnreset|socket hang up",
    re.I,
)


@core.record
class SignInAsk:
    """What a caller asks of check_sign_in: the choices that are its own."""

    url: str  # the page checked: qaBaseUrl, or page-start's url
    stage: str = ""  # the plugin log's name of the step asking: the check's notices go under it; "": it says none
    session: str = "qa"  # the playwright-cli session checked: `qa`, or qa-login's sign-in window
    read_build: bool = False  # read the build of a signed-in page (buildSource): in the check's own call when it can
    page_errors_block: bool = False  # page-start's: a page's own HTTP error (403, 404) blocks it, so no build is read
    looks: Sequence[JsonObj] = ()  # page-start's probes, read in the same call on a signed-in page of the app
    reopen: Callable[[], None] | None = None  # the caller's cold open, run once if the browser went away; None: never


@core.record
class SignIn:
    """A sign-in check's answer (check_sign_in)."""

    state: str  # SIGNED_IN's, EXPIRED's, transient_error (an outage), browser_disconnected or browser_error
    reason: str  # why the page is no signed-in one of the app, in words; "" when it is
    status: int  # the HTTP status of the page's own document: 0 when the browser doesn't expose it or nothing answered
    build: str | None  # the build, when asked and the page is signed in (none of a page its own HTTP error blocks)
    page: JsonObj  # start_code's whole answer: the page state, its `builds` and `looks`; {} when the check failed


def check_sign_in(cfg, hosts, env, ask: SignInAsk) -> SignIn:
    """The one sign-in check (session-check, page-start, login-finish's sign-in window and its hand-off): start_code's
    run-code on the page `ask.session` shows, read as a state (_state_of) and said in the plugin log under `ask.stage`
    (_said); then, when asked, the build of a signed-in page (_start_build). A browser that went away under the check
    (browser_disconnected) opens again once with the caller's `ask.reopen`, after a session_recovered notice; a reopen
    that fails raises, and the check ends with it."""
    for attempt in range(2):
        pairs, build = _build_sources(cfg, hosts) if ask.read_build else ([], None)
        sign = _page_state(cfg, hosts, env, start_code(ask.url, pairs, ask.looks, cfg.get("ssoHost")), ask.session)
        if sign.state != "browser_disconnected" or attempt or ask.reopen is None:
            break
        notice("session_recovered", {"cause": "browser_reopened", "stage": ask.stage})
        ask.reopen()
    if ask.stage:
        _said(sign.state, ask.stage, sign.page)
    if ask.read_build and sign.state in SIGNED_IN and not (ask.page_errors_block and sign.status >= 400):
        sign = core.replace(sign, build=_start_build(cfg, hosts, env, pairs, sign.page) if pairs else build)
    return sign


def _page_state(cfg, hosts, env, js, session) -> SignIn:
    """One read of the page `session` shows (`js`: start_code's run-code) and its state (_state_of); a read that got no
    page is a browser state, its reason a 'browser tool failed: …' line."""
    try:
        r = pw_run([f"-s={session}", "--raw", "run-code", js], env, 60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return _no_page(f"browser tool failed: session-check eval failed ({e})")
    if r.returncode != 0:
        detail = core.short((r.stderr or r.stdout or f"exited {r.returncode}").strip(), 200)
        return _no_page(f"browser tool failed: session-check eval failed ({detail})")
    parsed = unwrap_raw(r.stdout)
    if isinstance(parsed, str):
        parsed = unwrap_raw(parsed)
    if not isinstance(parsed, dict) or "host" not in parsed:
        return _no_page(f"browser tool failed: unexpected session-check output ({core.short(r.stdout.strip(), 120)})")
    return _state_of(cfg, hosts, parsed)


def _no_page(problem) -> SignIn:
    """A check that got no page: browser_disconnected when the browser went away under it, else browser_error."""
    return SignIn("browser_disconnected" if DISCONNECTED_RE.search(problem) else "browser_error", problem, 0, None, {})


def _state_of(cfg, hosts, parsed) -> SignIn:
    """The state of the page start_code read: valid; refreshed (a silent sign-in redirect landed back); expired (ssoHost,
    a page with a sign-in password field, an HTTP 401); missing_auth (that, with no sign-in on record: /qa-sdet:qa-login
    never ran for this profile); off_host (a host outside allowedHosts: another provider's sign-in page, a redirect away
    from the app, not a page to test); transient_error (HTTP 5xx, the app unreachable: an outage is no sign-in);
    browser_error (the page script failed). A sign-in is said expired only for expired, missing_auth and off_host."""
    signed_in, status = page_signed_in(cfg, parsed)
    host = str(parsed.get("host") or "")
    off = "" if core.url_allowed(f"https://{host}/", hosts) else host or "?"
    said = lambda state, reason="": SignIn(state, reason, status, None, parsed)
    if parsed.get("error"):
        return said("browser_error", f"browser tool failed: {core.short(str(parsed['error']), 200)}")
    if parsed.get("netError") or not parsed.get("host"):
        return said("transient_error", "the app could not be reached (a network error, not a sign-in): try again later")
    if signed_in and not off and 500 <= status < 600:
        return said("transient_error", f"the app answered HTTP {status} (an outage, not a sign-in): try again later")
    if not signed_in or off or status == 401:
        if not signed_in and not signed_in_stamp(cfg).is_file():
            return said("missing_auth", "not signed in yet: run /qa-sdet:qa-login")
        if off and signed_in:
            return said("off_host", _expired_reason(True, off))
        return said("expired", _expired_reason(False, off))
    return said("refreshed" if parsed.get("refreshed") else "valid")


def _said(state, stage, parsed):
    """The plugin-log notice of a sign-in check's state (never a URL, cookie or token: its kind and numbers)."""
    if state == "refreshed":
        notice("session_recovered", {"cause": "silent_sso_redirect", "stage": stage})
    elif state in EXPIRED:
        cause = "missing_auth" if state == "missing_auth" else "off_host" if state == "off_host" else "sso_or_form"
        notice("session_expired", {"stage": stage, "cause": cause})
    elif state == "transient_error":
        notice("session_transient_error", {"stage": stage, "status": parsed.get("status") or 0})


def _stamp_sign_in(cfg):
    """A sign-in on record: its stamp (the user's local date: stored times use core.now(), UTC), and the sign-in page's
    captures deleted (_drop_sign_in_captures)."""
    _private_write(signed_in_stamp(cfg), datetime.now().strftime("%Y-%m-%d %H:%M") + "\n")  # noqa: DTZ005
    _drop_sign_in_captures(cfg)


class _NotOpened(Exception):
    """A caller's cold open of the `qa` browser failed; its one argument says why (none: browser-open said it)."""


def qa_config(what):
    try:
        cfg = core.config(strict=True)
    except (OSError, ValueError) as e:
        raise core.BadInput(f"{what}: unreadable {core.CONFIG} ({e})") from e
    return cfg, core.allowed_hosts(cfg)


def session_check(record=False, read_build=False, keep_open=False):
    """Headless check that the config's browser profile is signed in at qaBaseUrl (not redirected to ssoHost or a login
    form). Exit 0 = signed in, 1 = session expired (or never signed in), 2 = config/browser/tool error or the app down
    (HTTP 5xx, unreachable: not a sign-in). A warm `qa` browser (open the explorer's way) is checked in place and kept;
    else one opens (with the explorer's settle and kept with `keep_open`, else none and closed after). A browser that
    went away under the check opens again, once. `record` (qa-login) writes the sign-in stamp and deletes the captures
    of the sign-in page."""
    cfg, hosts = qa_config("session-check")
    base_url = str(cfg.get("qaBaseUrl") or "").strip()
    if not core.url_allowed(base_url, hosts):
        raise core.BadInput(
            f"session-check: qaBaseUrl {base_url!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})"
        )
    env, ok, opened = pw_env(), False, False
    sign: SignIn | None = None

    def open_cold():  # browser-open says on stderr why it could not
        nonlocal opened
        if session_open("qa"):
            close_qa_safely(cfg)
        with contextlib.redirect_stdout(io.StringIO()):
            if browser_open(base_url, settle=None if keep_open else 0):
                raise _NotOpened
        opened = True

    try:
        try:
            if not warm_start(cfg, base_url, env):
                open_cold()
            ask = SignInAsk(base_url, "session_check", read_build=read_build, reopen=open_cold)
            sign = check_sign_in(cfg, hosts, env, ask)
        except _NotOpened:
            return 2
        if sign.state not in SIGNED_IN:
            print(sign.reason, file=sys.stderr)
            return 1 if sign.state in EXPIRED else 2
        if record:
            ensure_profile_dir(cfg)
            _stamp_sign_in(cfg)
        print(f"ok  build={sign.build}" if read_build else "ok")
        ok = True
        return 0
    finally:
        if (opened and not (ok and keep_open)) or (sign and sign.state in EXPIRED):  # its own browser, a dead sign-in
            close_qa(env, cfg)


WARM_SECONDS = 15  # each command of a warm start; one that takes longer: a cold start


def _tabs(out):
    """[(index, current)] of the tab list a tab command printed (its `### Result` block: tab-new prints the list
    twice)."""
    block = out.split("### Result", 1)[-1].split("\n###", 1)[0]
    return [(int(m.group(1)), bool(m.group(2))) for m in re.finditer(r"^- (\d+): (\(current\) )?", block, re.M)]


def warm_open(cfg) -> bool:
    """Whether the `qa` browser open now was opened the explorer's way for this config (open_stamp: its browser and
    profile, headless, the default settle) and is still open: the one a run reuses."""
    try:
        stamp = json.loads(open_stamp().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    want = {"browser": cfg.get("browser"), "settle": None, "headed": False, "profile_key": profile_key(cfg)}
    return isinstance(stamp, dict) and all(stamp.get(k) == v for k, v in want.items()) and session_open("qa")


# One call that readies tab 0 for the next page: the media emulation a probe may have left undone, and the page
# itself left through about:blank when the next url is the one open now (a goto to it would keep its script state).
RESET_RC = """async page => { const D = __DATA__;
  await page.emulateMedia({colorScheme: null, reducedMotion: null, forcedColors: null}).catch(() => {});
  const bare = u => { const x = new URL(u); return x.origin + x.pathname + x.search; };
  let same = false; try { same = bare(page.url()) === bare(D.url); } catch (e) {}
  await page.evaluate(() => { window.onbeforeunload = null;  // the page asked before it is left: it is left anyway
    addEventListener('beforeunload', e => e.stopImmediatePropagation(), true); }).catch(() => {});
  if (same) await page.goto('about:blank').catch(() => {});
  return {ok: true}; }"""


def warm_start(cfg, url, env):
    """Open url in tab 0 of the warm `qa` browser (warm_open): the browser, its sign-in, its session cookies and tab 0's
    session storage stay, while the page left by the run before goes: a recording or video stopped, routes and offline
    mode undone, the other tabs closed, a dialog left open dismissed, media emulation reset, the console and request
    lists cleared, and the page left through about:blank when it is the same one. True when the page is open in the
    only tab; False on anything unexpected: the caller starts cold."""
    if not warm_open(cfg):
        return False
    ok = lambda r: r.returncode == 0 and not (r.stdout or "").lstrip().startswith("### Error")
    run = lambda *a, t=WARM_SECONDS: pw_run(["-s=qa", *a], env, t)
    try:
        for cmd, idle in (("video-stop", "No videos were recorded"), ("recording-stop", "No recording in progress")):
            r = run(cmd)
            if not ok(r) and idle not in f"{r.stdout}{r.stderr}":  # one that was running and stopped cleanly is fine
                return _cold(cmd)
        if not all(ok(run(*c)) for c in (["unroute"], ["network-state-set", "online"])):
            return _cold("unroute")
        step, r = "tab-select", run("tab-select", "0")
        for _ in range(20):  # the explorer's popups and tabs
            others = [i for i, _ in _tabs(r.stdout) if i] if ok(r) else []
            if not others:
                break
            step, r = "tab-close", run("tab-close", str(max(others)))
        if not (ok(r) and [i for i, _ in _tabs(r.stdout)] in ([0], [])):
            return _cold(step)
        if "### Modal state" in r.stdout:  # an alert or confirm the explorer left open: it blocks every command below
            run("dialog-dismiss")
        if not ok(run("--raw", "run-code", RESET_RC.replace("__DATA__", json.dumps({"url": url})))):
            return _cold("reset")
        if not all(ok(run(c, "--clear")) for c in ("console", "requests")):
            return _cold("clear")
        r = run("goto", url, t=60)
        if ok(r) and "### Modal state" in r.stdout and "beforeunload" in r.stdout:  # a handler the reset missed
            r = run("dialog-accept")
        return (ok(r) and "### Modal state" not in r.stdout) or _cold("goto")
    except (OSError, subprocess.TimeoutExpired) as e:
        return _cold(type(e).__name__)


def _cold(step):
    """False, with a `warm_start_fallback` notice: the browser an earlier page-start left open could not be reused at
    `step` (a warm start's command, or the error that ended it), so it starts cold."""
    notice("warm_start_fallback", {"step": step})
    return False


def start_at(cfg, hosts, url, settle=None):
    """page-start's result for an allowed url: {status: ok, build, url} or {status: blocked, block_scope, reason}, plus
    the browser it opens (a run file records it). `settle`: as pw_env's (0 for a session that clicks nothing); with
    the explorer's (None) a browser an earlier page-start left open is reused (warm_start), else it is closed and the
    browser opens again."""
    return start_page(cfg, hosts, url, settle)[0]


def start_page(cfg, hosts, url, settle=None, looks=()):
    """(start_at's result, start_code's whole answer: {} when the browser didn't open); `looks` are read in the same
    call when the page is the app's, signed in. A warm browser is reused (warm_start); one that went away under the
    check opens again, once. A dead sign-in closes the browser; an outage (HTTP 5xx, the app unreachable) or a page's
    own HTTP error keeps it: the next page, or the next run, still has the session."""
    out = lambda d, sign=None: (d | {"browser": cfg.get("browser")}, sign.page if sign else {})
    env = pw_env()

    def open_cold():
        if session_open("qa"):
            close_qa_safely(cfg)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = browser_open(url, settle=settle)
        if rc:
            first = next((x.strip() for x in err.getvalue().splitlines() if x.strip()), f"browser-open exited {rc}")
            raise _NotOpened(core.short(first, 300))

    ask = SignInAsk(url, "page_start", read_build=True, page_errors_block=True, looks=looks, reopen=open_cold)
    try:
        if settle is not None or not warm_start(cfg, url, env):
            open_cold()
        sign = check_sign_in(cfg, hosts, env, ask)
    except _NotOpened as e:
        return out({"status": "blocked", "block_scope": "browser", "reason": str(e)})
    state, reason = sign.state, sign.reason
    if state in ("browser_disconnected", "browser_error") or state in EXPIRED:
        close_qa(env, cfg)
        scope = "session" if state in EXPIRED else "browser"
        return out({"status": "blocked", "block_scope": scope, "reason": reason}, sign)
    if state == "transient_error":  # the session stays: an outage is no sign-in
        scope = "page" if sign.page.get("status") else "browser"
        return out({"status": "blocked", "block_scope": scope, "reason": reason}, sign)
    if sign.status >= 400:  # this page only (a 403, 404): the coordinator goes on with the other pages
        reason = f"the page returned HTTP {sign.status}"
        return out({"status": "blocked", "block_scope": "page", "reason": reason}, sign)
    return out({"status": "ok", "build": sign.build or core.UNKNOWN, "url": url}, sign)


# ---------- qa-login's hand-off to the warm headless browser, and the session's close and reset ----------
STORAGE_CAP = 256 * 1024  # characters of one origin's session storage handed over (a bigger one is left behind)
HANDOFF_SECONDS = 45

# On the sign-in window, still open: its User-Agent, its session cookies (no expiry: Chromium keeps them in memory
# only, so they die with the window) and the session storage of each tab's frames on allowedHosts (never ssoHost's: an
# app frame of another origin keeps its own, found by audit; one that throws costs only itself). Its answer
# holds secrets: qa-mem reads it from the pipe and never prints or logs it.
CAPTURE_RC = """async page => { const D = __DATA__; const ctx = page.context();
  const ua = await page.evaluate(() => navigator.userAgent);
  const keep = ({name, value, domain, path, expires, httpOnly, secure, sameSite, partitionKey}) =>
    ({name, value, domain, path, expires: -1, httpOnly, secure, sameSite, ...(partitionKey ? {partitionKey} : {})});
  const cookies = (await ctx.cookies()).filter(c => c.expires === -1 || c.expires === 0).map(keep);
  const ours = h => h !== D.sso && D.hosts.some(a => h === a || h.endsWith('.' + a));
  const storage = {};
  for (const p of ctx.pages()) for (const f of p.frames()) { let u; try { u = new URL(f.url()); } catch (e) { continue; }
    if (!ours(u.hostname) || storage[u.origin]) continue;
    try { const e = await f.evaluate(() => Object.entries(sessionStorage));
      if (e.reduce((n, [k, v]) => n + k.length + v.length, 0) <= D.cap) storage[u.origin] = Object.fromEntries(e);
    } catch (e) {} }
  return {ua, cookies, storage}; }"""

# On the headless browser, opened at about:blank: the session cookies in before the app's first request, then each
# origin's session storage set on that origin from a page qa-mem answers itself (one short route, gone at once), so the
# app's scripts find it on their first load. Only counts come back.
INJECT_RC = """async page => { const D = __DATA__; const ctx = page.context(); let added = 0, failed = 0;
  try { await ctx.addCookies(D.cookies); added = D.cookies.length; }
  catch (e) { for (const c of D.cookies) { try { await ctx.addCookies([c]); added++; } catch (e2) { failed++; } } }
  let origins = 0, keys = 0;
  const fill = (origin, e) => new URL(page.url()).origin !== origin ? Promise.reject(new Error('elsewhere'))  // a redirect
    : page.evaluate(e => { for (const [k, v] of Object.entries(e)) sessionStorage.setItem(k, v); }, e);
  for (const [origin, entries] of Object.entries(D.storage)) {
    const at = origin + '/__qa_sdet_hydrate__';
    const answer = route => route.fulfill({status: 200, contentType: 'text/html', body: '<!doctype html>'});
    try { await page.route(at, answer); await page.goto(at); await fill(origin, entries); origins++; keys += Object.keys(entries).length; }
    catch (e) { try { await page.goto(origin); await fill(origin, entries); origins++; keys += Object.keys(entries).length; } catch (e2) {} }
    finally { await page.unroute(at, answer).catch(() => {}); } }
  return {cookies_added: added, cookies_failed: failed, storage_origins: origins, storage_keys: keys}; }"""


def _handoff_dir() -> Path:
    """An owner-only folder for the hand-off script: $XDG_RUNTIME_DIR/qa-sdet (memory, gone at logout), else
    profiles/.tmp (which the guard closes to every agent). Refused when it is a link or someone else's."""
    rt = os.environ.get("XDG_RUNTIME_DIR") or ""
    d = Path(rt) / "qa-sdet" if os.path.isabs(rt) and os.path.isdir(rt) else profiles_root() / ".tmp"
    d.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(FileExistsError):
        os.mkdir(d, 0o700)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise core.BadInput(f"login-finish: {d} is no folder of yours (move it away)")
    os.chmod(d, 0o700)
    return d


@contextlib.contextmanager
def _secret_script(text: str):
    """A file holding `text` (secrets) for `run-code --filename`: created new and owner-only (never through a link),
    removed however the call ends."""
    import secrets
    import signal
    import time

    d = _handoff_dir()
    for old in d.glob(".handoff-*.js"):  # one a SIGKILLed qa-mem left (a live hand-off lasts HANDOFF_SECONDS at most)
        with contextlib.suppress(OSError):
            if time.time() - old.lstat().st_mtime > 2 * HANDOFF_SECONDS:
                old.unlink()
    path = d / f".handoff-{secrets.token_hex(8)}.js"
    before = signal.signal(signal.SIGTERM, _terminated)  # a Bash-tool timeout's SIGTERM still runs the `finally`
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            yield path
        finally:
            path.unlink(missing_ok=True)
    finally:
        signal.signal(signal.SIGTERM, before)


def _terminated(*_):
    raise SystemExit(143)


def _capture(cfg, hosts, env):
    """The sign-in window's User-Agent, session cookies and app session storage (CAPTURE_RC), or None."""
    data = {"hosts": sorted(hosts), "sso": _norm_host(cfg.get("ssoHost"))[1], "cap": STORAGE_CAP}
    try:
        r = pw_run(["-s=qa-login", "--raw", "run-code", CAPTURE_RC.replace("__DATA__", json.dumps(data))], env, 45)
    except (OSError, subprocess.TimeoutExpired):
        return None
    got = raw_json(r.stdout) if r.returncode == 0 else None
    if got is None or not isinstance(got.get("cookies"), list) or not isinstance(got.get("storage"), dict):
        return None
    return got if isinstance(got.get("ua"), str) else None


def login_finish(read_build=False) -> int:
    """`qa-mem login-finish [--build]`, after /qa-sdet:qa-login's `done`: the sign-in window (qa-login), still open, is
    checked; signed in, its session cookies, the app's session storage and its User-Agent go to a headless `qa` browser
    on the same profile (CAPTURE_RC, INJECT_RC), which is checked at qaBaseUrl and left open, warm; the window closes.
    Exit 0 = signed in and handed over (prints `ok`, with --build its build), 1 = not signed in yet (the window stays
    open: finish signing in and run it again) or the hand-off didn't sign the headless browser in, 2 = config, browser
    or tool error, or the app is down. A window closed before `done`: the profile alone is checked (session-check
    --record --keep-open)."""
    cfg, hosts = qa_config("login-finish")
    base_url = str(cfg.get("qaBaseUrl") or "").strip()
    if not core.url_allowed(base_url, hosts):
        raise core.BadInput(f"login-finish: qaBaseUrl {base_url!r} must be an http(s) URL in allowedHosts")
    env = pw_env()
    with profile_lock(cfg):
        if not session_open("qa-login"):
            notice("session_handoff", {"mode": "profile_only_fallback"})
            return session_check(record=True, read_build=read_build, keep_open=True)
        sign = check_sign_in(cfg, hosts, env, SignInAsk(base_url, session="qa-login"))  # no notice, never reopened
        if sign.state in EXPIRED:  # the window stays open: MFA or a consent page may still wait
            print(
                "still on the sign-in page: finish signing in (and MFA) in the browser window, then reply done",
                file=sys.stderr,
            )
            return 1
        if sign.state not in SIGNED_IN:
            print(sign.reason, file=sys.stderr)
            return 2
        _handoff_dir()  # a refusal comes now, while the window still holds the sign-in
        got = _capture(cfg, hosts, env)
        if got is None:
            print("browser tool failed: the sign-in window's session could not be read", file=sys.stderr)
            return 2
        write_profile_meta(cfg, {"headed_user_agent": got["ua"]})
        _close("qa-login", env, cfg)  # its persistent cookies and storage are on disk once it closes
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = browser_open("about:blank", user_agent=got["ua"])
        if rc:
            print("browser tool failed: the headless browser did not open after the sign-in", file=sys.stderr)
            return 2
        return _handed_over(cfg, hosts, got, read_build)


def _handed_over(cfg, hosts, got, read_build) -> int:
    """login_finish's second half, on the headless browser at about:blank: the session put in, the app checked."""
    env, base_url = pw_env(), str(cfg.get("qaBaseUrl")).strip()
    try:
        with _secret_script(
            INJECT_RC.replace("__DATA__", json.dumps({"cookies": got["cookies"], "storage": got["storage"]}))
        ) as f:
            r = pw_run(["-s=qa", "--raw", "run-code", "--filename", str(f)], env, HANDOFF_SECONDS)
        counts = raw_json(r.stdout) if r.returncode == 0 else None
        pw_run(["-s=qa", "goto", base_url], env, 60)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"browser tool failed: the hand-off to the headless browser failed ({type(e).__name__})", file=sys.stderr)
        close_qa(env, cfg)
        return 2
    # never reopened; it says nothing itself: a sign-in that failed is said below, an outage and a silent redirect never
    sign = check_sign_in(cfg, hosts, env, SignInAsk(base_url, read_build=read_build))
    if sign.state == "transient_error":  # the app is down, not the sign-in: the warm browser keeps the session
        _stamp_sign_in(cfg)
        print(f"{sign.reason}; the sign-in is kept in the warm browser: run qa-mem session-check once the app is back",
              file=sys.stderr)  # fmt: skip
        return 2
    if sign.state not in SIGNED_IN:
        _said(sign.state, "login_finish", sign.page)  # an expiry's cause as the other stages say it; an error: none
        close_qa(env, cfg)
        print(
            f"the headless browser was not signed in after the hand-off ({sign.reason}): run /qa-sdet:qa-login again",
            file=sys.stderr,
        )
        return 1 if sign.state in EXPIRED else 2
    _stamp_sign_in(cfg)
    for c in ("console", "requests"):  # the sign-in's noise is no page's
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            pw_run(["-s=qa", c, "--clear"], env, WARM_SECONDS)
    counts = counts or {}
    fields = {
        k: counts.get(k)
        for k in ("cookies_added", "cookies_failed", "storage_origins")
        if isinstance(counts.get(k), int)
    }
    notice("session_handoff", {"mode": "full" if fields else "unconfirmed", "ua_matched": True, **fields})
    print(f"ok  build={sign.build}" if read_build else "ok")
    return 0


def session_close() -> int:
    """`qa-mem session-close`: the warm `qa` browser and a sign-in window left open, closed (the sign-in stays in the
    profile: the next run opens it again)."""
    cfg = core.config()
    with profile_lock(cfg):
        said = close_qa_safely(cfg, reason="manual")
        login = session_open("qa-login")
        if login:
            _close("qa-login", pw_env(), cfg)
    print(said + ("; the sign-in window closed" if login else ""))
    return 0


def session_reset() -> int:
    """`qa-mem session-reset`: both browsers closed, then this config's profile deleted with its stamps and meta
    (never another app's or environment's; a link in its place is removed, never followed): the next run signs in
    anew with /qa-sdet:qa-login."""
    import shutil

    cfg = qa_config("session-reset")[0]  # a broken config would name `main`, maybe another config's profile
    with profile_lock(cfg):
        close_qa_safely(cfg, reason="reset")
        if session_open("qa-login"):
            _close("qa-login", pw_env(), cfg)
        p, legacy = profile_dir(cfg), legacy_profile(cfg)  # main, when the next open would make it this one
        for d in (p, legacy):
            if d is not None and (d.is_symlink() or d.is_file()):
                d.unlink()
            elif d is not None and d.is_dir():
                shutil.rmtree(d)
        stamps = [signed_in_stamp(cfg), open_stamp(), profile_meta_path(cfg)]
        for f in stamps + ([profiles_root() / ".signed-in", profiles_root() / ".qa-open.json"] if legacy else []):
            f.unlink(missing_ok=True)
    print(f"browser profile {p.name} deleted: sign in again with /qa-sdet:qa-login")
    return 0


# ---------- the playwright-cli runner of qa-mem's own browser calls (probe, run-cases, finish, body-check) ----------
EVAL_SECONDS = 30
MAX_FRAMES = 5  # shown iframes read per page, by index
# eval inside a frame, cross-origin too. Only a frame that is shown: an app shell keeps every module's iframe mounted
# and hides all but one, and a hidden module's elements are not this page's
FRAME = "iframe:visible >> nth={} >> internal:control=enter-frame >> :root"


def pw_raw(args, timeout, env=None):
    """One `playwright-cli -s=qa` command as subprocess.run gives it, every failure an exit 1: one that could not start
    or hung (its error in stderr), and an error playwright-cli prints as its answer (`### Error`, exit 0). `env`:
    pw_env()'s, unless given."""
    try:
        r = pw_run(["-s=qa", *args], pw_env() if env is None else env, timeout)
    except (OSError, subprocess.TimeoutExpired) as e:  # not installed, or hung: a failed command like any other
        return subprocess.CompletedProcess(["playwright-cli", "-s=qa", *args], 1, "", str(e))
    if r.returncode == 0 and (r.stdout or "").lstrip().startswith("### Error"):
        return subprocess.CompletedProcess(r.args, 1, r.stdout, r.stderr or r.stdout)
    return r


def pw(args, timeout):
    """(ok, output) of one `playwright-cli -s=qa` command (pw_raw): its stdout, or the error text."""
    r = pw_raw(args, timeout)
    if r.returncode:
        return False, (r.stderr or r.stdout or f"exited {r.returncode}").strip()
    return True, r.stdout or ""


def raw_json(out):
    """The dict a `--raw` command printed (as a JSON string, quoted or not), or None."""
    v = unwrap_raw(out)
    v = unwrap_raw(v) if isinstance(v, str) else v  # --raw prints the JSON string, quoted or not
    return v if isinstance(v, dict) else None


# ---------- one page script: its data in, the page's answer (or a named failure) out ----------
CLOSED, TOOL_FAILED, NO_ANSWER = "closed", "tool failed", "no answer"  # PageAnswer.failure


@core.record
class PageAnswer:
    """What one page script came back with: the page's answer, decoded, or a named failure."""

    data: object = None  # the answer: a dict, or the string an eval's script returned; None on a failure
    failure: str = ""  # "": the page answered; CLOSED (no browser open), TOOL_FAILED or NO_ANSWER
    said: str = ""  # the tool's own message (closed, tool failed), or what it printed instead of an answer

    @property
    def obj(self) -> dict | None:
        """The answer when it is an object (a run-code's, or an eval's JSON.stringify); None otherwise."""
        return self.data if isinstance(self.data, dict) else None

    def why(self) -> str:
        """Why there is no answer, in words: the tool's own message, or what the page printed instead of one."""
        if self.failure in ("", NO_ANSWER):  # it printed something else, or an answer that is no object
            got = self.said if self.failure else str(self.data or "")
            return f"no answer from the page: {' '.join(got.split()) or 'it printed nothing'}"
        return self.said or "the browser tool printed nothing"


def _json(text):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def page_script(script, data=None, target=None, timeout=EVAL_SECONDS, env=None) -> PageAnswer:
    """Run one page script in the `qa` browser and decode its answer. A script that holds `__DATA__` is a run-code
    (Node, with Playwright's page): `data` enters it as one JSON literal, never as code, and its answer is an object.
    Any other script is an eval in the page, on `target` (a locator or a ref) when given; its answer is an object (a
    script that returns JSON.stringify) or a string. A failure is named: CLOSED when the browser is gone (every wording
    DISCONNECTED_RE knows), TOOL_FAILED with the tool's message (a command that could not start or hung too), NO_ANSWER
    when it printed something else. `env`: pw_env()'s, unless given."""
    if "__DATA__" in script:
        args = ["--raw", "run-code", script.replace("__DATA__", json.dumps(data))]
    else:
        args = ["--raw", "eval", script, *([target] if target else [])]
    r = pw_raw(args, timeout, env)
    if r.returncode:
        said = (r.stderr or r.stdout or "").strip()
        return PageAnswer(failure=CLOSED if DISCONNECTED_RE.search(said) else TOOL_FAILED, said=said)
    out = (r.stdout or "").strip()
    v = _json(out)
    if isinstance(v, str):  # --raw prints a script's string quoted: an object JSON.stringify made, or the string
        inner = _json(v)
        v = inner if isinstance(inner, dict) else v
    if isinstance(v, dict) or (isinstance(v, str) and args[1] == "eval"):
        return PageAnswer(data=v)
    return PageAnswer(failure=NO_ANSWER, said=out)


# The harvester of references/playwright-cli-tips.md ("Map the page's states and links"), verbatim: tests/test_docs.py
# pins the two together. A link is its path, plus its hash when the hash is a route (#/zones, #!/zones): an app routed
# by the hash is many pages at one path. A plain anchor (#top) is the page itself. A state is an element with an ARIA
# state, or a shown button named like an opener and not like one that acts at once: a write, an import, a command to
# a device (found live: an app whose dialogs open from plain buttons gave 0 to 2 states a page). Such a button's kind
# is `button-by-word`, a guess, and the buttons that share one test id are one state (found live: status chips with
# one test id were 7 of a page's 9 hits). A menu's item is none (core.MENU_ITEM): it acts or navigates; its opener is
# one, named by its text, else its aria-label or title (an icon-only opener); a trigger not shown, disabled or with
# aria-haspopup=false is none.
HARVESTER_JS = """(() => { const out = {links: [], states: []}, seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) { try { const u = new URL(a.href, location.href), t = (a.textContent || a.getAttribute('aria-label') || '').trim(),
      to = u.pathname + (u.hash.startsWith('#/') || u.hash.startsWith('#!/') ? u.hash.split('?')[0] : '');
    if (u.host === location.host && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove/i.test(to + ' ' + t) && !seen.has(to)) { seen.add(to); out.links.push([to, t.slice(0, 40)]); } } catch (e) {} }
  for (const el of document.querySelectorAll('[role=tab], [aria-haspopup]:not([aria-haspopup=false]), [aria-expanded], details > summary')) { const t = (el.textContent.trim() || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
    if (!el.disabled && el.getAttribute('aria-disabled') !== 'true' && (el.checkVisibility ? el.checkVisibility() : el.getClientRects().length) && !(el.getAttribute('role') || '').startsWith('menuitem') && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove/i.test(t + ' ' + (el.getAttribute('aria-label') || ''))) out.states.push([el.getAttribute('role') || el.tagName.toLowerCase(), t.slice(0, 40)]); }
  const words = new Map();
  for (const el of document.querySelectorAll('button:not([role]):not([aria-haspopup]):not([aria-expanded]), [role=button]:not([aria-haspopup]):not([aria-expanded])')) {
    const t = (el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim(), id = el.getAttribute('data-testid') || '', name = (' ' + t + ' ' + id + ' ').replace(/[^a-zA-Z]+|(?<=[a-z])(?=[A-Z])/g, ' ');
    if (!el.disabled && (el.checkVisibility ? el.checkVisibility() : el.getClientRects().length) && / (create|add|new|edit|settings?|views?|filters?|more) /i.test(name)
      && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove|save|send|export|upload|download|import|sync|deploy|publish|share|apply|reset|clear|submit|activate/i.test(name)) { const k = id ? 'id ' + id : 'text ' + t, g = words.get(k) || {label: t || id, id, n: 0}; g.n++; words.set(k, g); } }
  for (const g of words.values()) out.states.push(['button-by-word', (g.n > 1 && g.id ? g.id.slice(0, 33) + ' (x' + g.n + ')' : g.label).slice(0, 40)]);
  return JSON.stringify({links: out.links.slice(0, 40), states: out.states.slice(0, 40)}); })()"""
