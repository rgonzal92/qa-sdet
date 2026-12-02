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
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import core


def profile_dir():
    """The persistent `main` browser profile (the QA sign-in lives here; the guard protects it)."""
    return core.DATA_DIR / "profiles" / "main"


def signed_in_stamp():
    """Written by `qa-mem session-check --record` once qa-login's sign-in is verified; removed when a new qa-login starts."""
    return core.DATA_DIR / "profiles" / ".signed-in"


def ensure_profile_dir():
    p = profile_dir()
    core.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    for d in (p.parent, p):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    return p


# ---------- the playwright-cli client ----------
# playwright-cli's entry loads ~7 MB of bundles (and on `open` an update check) before it runs its client: ~200 ms a
# call. The client started with node directly is the same code, with the same output and exit codes: ~35 ms.
CLIENT_ENV = "QA_SDET_PW_CLIENT"  # "0": start playwright-cli itself (the tests' sandbox; a client that misbehaves)
CLIENT = ("playwright-core", "lib", "tools", "cli-client", "cli.js")
# what Node prints when the client can't load (a module moved in an update, a syntax this Node can't read)
STARTUP_FAILED = re.compile(r"Cannot find module|ERR_MODULE_NOT_FOUND|ERR_REQUIRE_ESM|internal/modules/")
_client_found: dict[str, list[str] | dict | None] = {}  # {"argv": [node, client] or None, "info": _client_info()}


def _client():
    """[node, the client script] playwright-cli's entry would run, or None: switched off, no node, an entry that is not
    the @playwright/cli package's, or no client where Node's require from it looks (its own node_modules, then the
    folder the package sits in)."""
    if os.environ.get(CLIENT_ENV) == "0":
        return None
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


def pw_run(args, env, timeout=None):
    """One playwright-cli command (pw_argv), as subprocess.run gives it with its output as text: over the daemon's
    socket when the browser is open (_socket_run), else through the client. A client that fails to start runs it again
    through playwright-cli, as every later call of this process does. OSError and TimeoutExpired from playwright-cli
    itself reach the caller (TimeoutExpired from the socket too)."""
    r = _socket_run(args, env, timeout)
    if r is not None:
        return r
    argv = pw_argv(args)
    run = lambda cmd: subprocess.run(cmd, env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
    if argv[0] == "playwright-cli":
        return run(argv)
    try:
        r = run(argv)
    except OSError:
        r = None
    if r is None or (r.returncode and not (r.stdout or "").strip() and STARTUP_FAILED.search(r.stderr or "")):
        _client_found["argv"] = None
        _notice("pw_client_fallback", {"detail": r.stderr if r is not None else "the client did not start"})
        return run(["playwright-cli", *args])
    return r


def pw_client_way():
    """How playwright-cli commands start here, for doctor."""
    c = _client()
    if not c:
        return "through playwright-cli"
    return f"started directly ({c[1]})" + ("; an open browser's commands over its socket" if _socket_on() else "")


# ---------- the daemon's socket ----------
# playwright-cli's client does little for a command of an open browser: it finds the session's file (<daemon
# folder>/<workspace hash>/<session>.session), connects to the socket the file names, sends the command as one JSON
# line and prints the line the daemon answers. qa-mem sends it there itself: ~1 ms a command instead of a ~35 ms Node
# start, on one connection a process (the daemon reads each line on it as it reads the client's). Read from the
# cli-client of playwright-cli 0.1.24 (registry.js, session.js, program.js, minimist.js, output.js). What this can't
# send exactly as the client would (a verb the client runs itself, an option it doesn't know, a daemon of another
# version, no daemon) goes through the client; so does all of it with CLIENT_ENV "node" (or "0").
CLIENT_VERBS = set("open attach close close-all delete-data kill-all list install install-browser show detach".split())
CLIENT_BOOLEANS = ("all", "g", "help", "json", "raw", "version")  # booleans the client adds to help.json's
_SOCKETS: dict[str, _DaemonLink] = {}  # {socket path: the open connection}: this process's


class _DaemonLink:
    """An open connection to a session's daemon: the socket, the id of the next message, what came after a reply."""

    def __init__(self, sock):
        self.sock, self.next_id, self.buf = sock, 1, b""


def _socket_on():
    return os.environ.get(CLIENT_ENV) not in ("0", "node") and os.name != "nt" and _client_info() is not None


def _client_info():
    """{root, version, booleans, commands} of the client _client() found (its package's root and version, help.json's
    boolean options and commands), or None: looked up once a process."""
    if "info" not in _client_found:
        c, info = _client(), None
        if c:
            root = Path(os.path.realpath(c[1])).parents[3]  # <playwright-core>/lib/tools/cli-client/cli.js
            try:
                version = json.loads((root / "package.json").read_text(encoding="utf-8"))["version"]
                book = json.loads((Path(c[1]).parent / "help.json").read_text(encoding="utf-8"))
                booleans = {*book["booleanOptions"], *CLIENT_BOOLEANS}
                info = {"root": str(root), "version": str(version), "booleans": booleans, "commands": book["commands"]}
            except (OSError, ValueError, KeyError, TypeError):
                info = None
        _client_found["info"] = info
    return _client_found["info"]


def _minimist(args, booleans):
    """(session, the parsed words) of a command line as the client's minimist reads it, or None for a form this reads
    only roughly: a short option but -s=<name>, --, --no-x, a boolean given a value, a string option with none, an
    option given twice."""
    parsed: dict = {"_": []}
    name, i = None, 0
    while i < len(args):
        a, nxt = args[i], args[i + 1] if i + 1 < len(args) else None
        if a.startswith("-s=") and len(a) > 3:
            name = a[3:]
        elif a == "--" or a.startswith(("--no-", "---", "--session")) or re.match(r"-[A-Za-z]", a):
            return None
        elif a.startswith("--"):
            key, eq, value = a[2:].partition("=")
            if key in parsed or (eq and key in booleans) or (not eq and key in booleans and nxt in ("true", "false")):
                return None
            if not eq and key not in booleans:
                if nxt is None or re.match(r"-[^-]|--", nxt):
                    return None
                value, i = nxt, i + 1
            parsed[key] = value if eq or key not in booleans else True
        else:
            parsed["_"].append(a)
        i += 1
    return name, parsed


def _socket_args(args, env, info):
    """(session, raw, the arguments the client would send) of a command for the daemon, or None: a verb the client
    runs itself, an option or argument the command doesn't take (the client says which), --json, help."""
    read = _minimist(args, info["booleans"])
    if read is None:
        return None
    name, parsed = read
    cmd = parsed["_"][0] if parsed["_"] else ""
    command = info["commands"].get(cmd) if cmd not in CLIENT_VERBS else None
    if not isinstance(command, dict) or {"json", "help", "version"} & parsed.keys():
        return None
    flags, takes = command.get("flags") or {}, command.get("args") or []
    if any(k not in ("_", "raw") and k not in flags for k in parsed) or (
        len(parsed["_"]) - 1 > len(takes) and not command.get("variadicArg")
    ):
        return None
    raw = bool(parsed.pop("raw", False) or command.get("raw"))
    return name or env.get("PLAYWRIGHT_CLI_SESSION") or "default", raw, parsed


def _daemon_dir(env):
    """Where the client looks for session files (registry.js baseDaemonDir), or None on a system it isn't read for."""
    if env.get("PWTEST_DAEMON_SESSION_DIR"):
        return Path(env["PWTEST_DAEMON_SESSION_DIR"])
    home = env.get("HOME") or os.path.expanduser("~")
    if sys.platform.startswith("linux"):
        return Path(env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"), "ms-playwright", "daemon")
    if sys.platform == "darwin":
        return Path(home, "Library", "Caches", "ms-playwright", "daemon")
    return None


def _workspace(root):
    """(the workspace folder, its hash) as the client reads them: the nearest folder with a .playwright in it, at most
    10 up from here; with none, the hash is of the client's own package."""
    d, found = os.getcwd(), None
    for _ in range(10):
        if os.path.exists(os.path.join(d, ".playwright")):
            found = d
            break
        if os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    return found, hashlib.sha1((found or root).encode(), usedforsecurity=False).hexdigest()[:16]


def _session_socket(name, env, info):
    """The socket of session `name` as the client finds it: the path its session file names, when that file is of this
    client's own version (another one: the client says what to do) and of this workspace. None otherwise."""
    base = _daemon_dir(env)
    try:
        found, key = _workspace(info["root"])
        cfg = json.loads((base / key / f"{name}.session").read_text(encoding="utf-8")) if base else None
    except (OSError, ValueError, UnicodeError):
        return None
    version = env.get("PLAYWRIGHT_CLI_VERSION_FOR_TEST") or info["version"]
    if not isinstance(cfg, dict) or cfg.get("version") != version or cfg.get("workspaceDir") != found:
        return None
    return cfg["socketPath"] if isinstance(cfg.get("socketPath"), str) else None


def _link(path):
    """This process's connection to the daemon at path, opened when there is none or the daemon left it; None when
    nothing answers there."""
    import socket  # here: only a command for an open browser needs it

    link = _SOCKETS.get(path)
    if link is not None:
        try:  # readable with no reply owed: the daemon closed its end (the browser was closed), or it is out of step
            link.sock.settimeout(0)  # (with a timeout, recv would first wait for it)
            link.sock.recv(1, socket.MSG_PEEK)
            _drop(path)
            link = None
        except BlockingIOError:  # nothing to read: open, and quiet
            pass
        except OSError:
            _drop(path)
            link = None
    if link is None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(5)
            sock.connect(path)
        except OSError:
            sock.close()
            return None
        if not _SOCKETS:
            import atexit

            atexit.register(_close_sockets)
        link = _SOCKETS[path] = _DaemonLink(sock)
    return link


def _drop(path):
    link = _SOCKETS.pop(path, None)
    if link is not None:
        link.sock.close()


def _close_sockets():
    for path in list(_SOCKETS):
        _drop(path)


def _socket_run(args, env, timeout):
    """The command over its session's socket, as the client's run gives it (_reply), or None where it doesn't go there
    (_socket_on, _socket_args, _session_socket, no connection): pw_run starts the client then. A command sent is never
    sent again: a daemon that hangs up before its reply gives the client's own error, and one that outlasts `timeout`
    raises TimeoutExpired."""
    info = _client_info() if _socket_on() else None
    read = _socket_args(args, env, info) if info else None
    path = _session_socket(read[0], env, info) if read else None
    link = _link(path) if path and read else None
    if link is None or read is None:
        return None
    msg_id, line = link.next_id, {"args": read[2], "cwd": os.getcwd(), "raw": read[1], "json": False}
    link.next_id += 1
    try:
        link.sock.settimeout(timeout)
        link.sock.sendall(json.dumps({"id": msg_id, "method": "run", "params": line}).encode() + b"\n")
    except OSError:  # its last byte, the newline, never went: the daemon ran nothing
        _drop(path)
        return None
    return _reply(link, path, msg_id, pw_argv(args), timeout)


def _reply(link, path, msg_id, argv, timeout):
    """The daemon's answer to message msg_id, printed as the client prints it: the text with a newline (console.log),
    exit 1 when it is an error; an error the daemon threw goes to stderr."""
    import socket

    end = None if timeout is None else time.monotonic() + timeout
    try:
        while b"\n" not in link.buf:
            if end is not None:
                link.sock.settimeout(max(0.001, end - time.monotonic()))
            chunk = link.sock.recv(1 << 16)
            if not chunk:
                raise ConnectionResetError
            link.buf += chunk
        line, link.buf = link.buf.split(b"\n", 1)
        msg = json.loads(line)
    except socket.timeout:
        _drop(path)
        raise subprocess.TimeoutExpired(argv, timeout) from None
    except (OSError, ValueError):
        msg = None
    if not isinstance(msg, dict) or msg.get("id") != msg_id:
        _drop(path)
        return subprocess.CompletedProcess(argv, 1, "", "Session closed\n")  # the client's words for it
    if "error" in msg:
        return subprocess.CompletedProcess(argv, 1, "", f"{msg['error']}\n")
    res = msg.get("result")
    res = res if isinstance(res, dict) else {}
    text = res.get("text")
    return subprocess.CompletedProcess(
        argv, 1 if res.get("isError") else 0, f"{text if isinstance(text, str) else 'undefined'}\n", ""
    )


IDLE_MS = 600_000  # a run's headless browser shuts itself after 10 minutes with no command (page-start keeps it open)


def browser_cmd(session, headed, url, browser, profile):
    """The arguments of the `open` of a session on the profile (pw_run adds the program). A run's headless browser gets
    IDLE_MS: the backstop when no teardown closes it; a headed one (the user's sign-in window) never shuts by itself."""
    cmd = [f"-s={session}", "open", f"--browser={browser}", "--profile", str(profile)]
    idle = [f"--idle-timeout={IDLE_MS}"] if session == "qa" and not headed else []
    return cmd + (["--headed"] if headed else []) + idle + ([url] if url else [])


def _own_queries(text, hosts, sso=""):
    """playwright-cli's output with the query and fragment dropped from every URL outside allowedHosts or on ssoHost.
    Found live: the sign-in page's URL was printed with its client id, state and nonce (also with ssoHost allowed)."""
    sso_hosts = {
        h for h in (_norm_host(sso)[1],) if h
    }  # "login.example.com:8443" is that host, as page_signed_in reads it

    def cut(m):
        url = m.group(0)
        if core.url_allowed(url, hosts) and not core.url_allowed(url, sso_hosts):
            return url
        head = re.split(r"[?#]", url, maxsplit=1)[0]
        return head + ("?…" if head != url else "")

    return re.sub(r"https?://[^\s'\"<>)\]]+", cut, text)


def _drop_sign_in_captures(cfg):
    """Delete the page captures that name ssoHost (ops.capture_dirs), once a sign-in is recorded: a sign-in page's
    snapshot and console log hold its URL, and prune keeps a capture for 7 days (found live: 33 such files). Best
    effort; returns the count."""
    from . import ops, plugin_log  # ops sits below this module

    sso = _norm_host(cfg.get("ssoHost"))[1].encode()  # the host as page_signed_in reads it: no port, no trailing dot
    n = 0
    for top in ops.capture_dirs(plugin_log.resolve_project()) if sso else ():
        for dirpath, _, files in os.walk(top):
            for fn in files:
                f = os.path.join(dirpath, fn)
                try:
                    st = os.lstat(f)
                    if stat.S_ISREG(st.st_mode) and st.st_size < 20_000_000:
                        with open(f, "rb") as fh:
                            named = sso in fh.read().lower()
                        if named:
                            os.unlink(f)
                            n += 1
                except OSError:
                    continue
    return n


def _session_open(name):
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


def open_stamp():
    """How the `qa` browser open now was opened, {browser, settle, headed}: browser_open writes it, a close removes it.
    page-start reuses only a browser the explorer's own way opened (warm_start). Next to the profile, out of agents'
    reach (the guard protects the profiles folder)."""
    return core.DATA_DIR / "profiles" / ".qa-open.json"


def _close(session, env):
    if session == "qa":
        open_stamp().unlink(missing_ok=True)
    try:
        pw_run([f"-s={session}", "close"], env, 60)
    except (OSError, subprocess.TimeoutExpired):
        pass  # the open reports a missing playwright-cli or a profile still in use


def browser_open(args, settle=None):
    """`qa-mem browser-open`; `settle` (ms) is how long each action of the session waits for what it set off
    (pw_env)."""
    session, headed, url = "qa", False, None
    it = iter(args)
    for a in it:
        if a == "--headed":
            headed = True
        elif a == "--session" or a.startswith("--session="):
            session = a.split("=", 1)[1] if "=" in a else next(it, "")
        elif a.startswith("-") or url:
            raise core.BadOption(f"browser-open: unexpected argument {a!r}")
        else:
            url = a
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
    env = pw_env(settle)
    profile = ensure_profile_dir()
    if (
        session == "qa-login"
    ):  # a new sign-in starts: until it is verified (session-check --record), doctor says to sign in
        signed_in_stamp().unlink(missing_ok=True)
    # both sessions use profiles/main, which opens in one browser only: the other one stops first. A sign-in always
    # stops a run's browser; a run stops qa-login only when it is open, or when the open finds the profile in use
    other = "qa-login" if session == "qa" else "qa"
    closed = other == "qa" or _session_open(other)
    if closed:
        _close(other, env)
    if session == "qa":  # the browser it replaces, if any, was opened some other way
        open_stamp().unlink(missing_ok=True)
    for _ in range(2):
        try:  # captured (the daemon gets its own stdio, so this returns) to translate the profile-in-use error
            # not a vulnerability (S6350): an argument list (no shell) from the user's own config, which agents can't
            # write
            r = pw_run(browser_cmd(session, headed, url, browser, profile), env)  # NOSONAR
        except OSError as e:
            print(f"browser tool failed: can't run playwright-cli ({e}); npm i -g @playwright/cli", file=sys.stderr)
            return 2
        if closed or "browser is already in use" not in f"{r.stderr}\n{r.stdout}".lower():
            break
        _close(other, env)  # its socket wasn't where it was looked for
        closed = True
    code_ = r.returncode if r.returncode >= 0 else 128 - r.returncode  # killed by signal N: exit 128+N like a shell
    if session == "qa" and not code_:
        core.write(open_stamp(), json.dumps({"browser": browser, "settle": settle, "headed": headed}))
    hosts = core.allowed_hosts(cfg)
    sso = core.as_text(cfg.get("ssoHost"))
    r_out, r_err = _own_queries(r.stdout or "", hosts, sso), _own_queries(r.stderr or "", hosts, sso)
    text = f"{r_err}\n{r_out}"
    # the category is the first stderr line, as the explorer and the skills report it
    if "browser is already in use" in text.lower():
        # playwright-cli's hint (--isolated) would drop the sign-in; say what actually holds the profile
        print(
            "browser profile in use: another qa-sdet browser holds the main profile (a /qa-sdet:qa-login window not "
            "finished, or a run in another project folder). Close the other qa-sdet browser (or run `playwright-cli "
            "close-all` in that folder) and retry; never use --isolated, it has no login.",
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
# for every later call on it, the explorer's own too (checked in a real browser, playwright-cli 0.1.24)
PW_TUNING = {
    "PLAYWRIGHT_MCP_WEBMCP": "false",  # no scan of each frame for tools the page registers, after every action
    "PLAYWRIGHT_MCP_CONSOLE_LEVEL": "error",  # its console log file keeps errors only (`console` reads the browser's)
    "PLAYWRIGHT_MCP_CODEGEN": "none",  # no "### Ran Playwright code" in each action's output (recording-stop keeps it)
    "NO_UPDATE_NOTIFIER": "1",  # an `open` never waits on `npm view` (once a day, up to 1.5 s)
}


def pw_env(settle=None):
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
    return env


def close_qa(env):
    _close("qa", env)


PAGE_STATE_JS = (
    "{host: location.host, hasPassword: Boolean(document.querySelector('input[type=\"password\"]')), "
    "status: (performance.getEntriesByType('navigation')[0] || {}).responseStatus || 0}"
)


def page_signed_in(cfg, parsed):
    """(signed_in, status) of a PAGE_STATE_JS result: signed_in is False on ssoHost or a page with a password field."""
    sso_netloc, sso_host = _norm_host(cfg.get("ssoHost"))
    cur_netloc, cur_host = _norm_host(parsed.get("host"))
    is_sso = bool(sso_host) and (
        (":" in sso_netloc and cur_netloc == sso_netloc) or (":" not in sso_netloc and cur_host == sso_host)
    )
    status = parsed.get("status") if isinstance(parsed.get("status"), int) else 0
    return not (is_sso or parsed.get("hasPassword")), status


def _sign_in_state(cfg, hosts, env, js=None, verb="eval"):
    """(signed_in, problem, status, off, parsed) of the page the `qa` session shows: problem is a 'browser tool failed:
    …' line when the check itself failed; signed_in is False on ssoHost or a page with a password field; status is the
    HTTP status of the page's own document (0 when the browser doesn't expose it); off is the page's host when it is
    outside allowedHosts (a sign-in page of a host other than ssoHost, a redirect away from the app: not a page to test),
    else ''; parsed is the eval's whole result. `js`: an eval whose result holds PAGE_STATE_JS's (start_js), else that
    alone; with `verb` run-code, page-start's whole first look (start_code)."""
    js = js or f"JSON.stringify({PAGE_STATE_JS})"
    try:
        r = pw_run(["-s=qa", "--raw", verb, js], env, 30 if verb == "eval" else 60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"browser tool failed: session-check eval failed ({e})", 0, "", {}
    if r.returncode != 0:
        detail = core.short((r.stderr or r.stdout or f"exited {r.returncode}").strip(), 200)
        return None, f"browser tool failed: session-check eval failed ({detail})", 0, "", {}
    parsed = unwrap_raw(r.stdout)
    if isinstance(parsed, str):
        parsed = unwrap_raw(parsed)
    if not isinstance(parsed, dict) or "host" not in parsed:
        return (
            None,
            f"browser tool failed: unexpected session-check output ({core.short(r.stdout.strip(), 120)})",
            0,
            "",
            {},
        )
    signed_in, status = page_signed_in(cfg, parsed)
    host = str(parsed.get("host") or "")
    return signed_in, None, status, "" if core.url_allowed(f"https://{host}/", hosts) else host or "?", parsed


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
    if btype == "url" and bval and (own_path or core.url_allowed(bval, hosts)):
        return f"fetch({json.dumps(bval)}).then(r => r.text())"
    if btype == "header" and bval:
        return f"fetch(location.href).then(r => r.headers.get({json.dumps(bval)}) || '')"
    return None


def _build_notice(bs, error):
    """A `build_unreadable` notice in the project's plugin log: the run goes on with build `unknown`, which hides
    nothing on the page but makes every page look stale; the eval's first line says why. Best effort."""
    first = next((x.strip() for x in str(error).splitlines() if x.strip()), "")
    _notice("build_unreadable", {"source": str(bs.get("type")), "detail": first[:200]})


def _notice(kind, fields):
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
        bad = next((bs for bs, bjs in zip(sources, scripts) if not bjs), None)
        _build_notice(
            bad if isinstance(bad, dict) else {}, "not {type: selector|url|header, value} (a url on allowedHosts)"
        )
        return [], core.UNKNOWN
    return list(zip(sources, scripts)), None


def _joined_build(sources, reads):
    """The build from each source's read, in order ((text, None), or (None, why) for one that failed): joined with '+';
    a part that failed or read empty leaves it unknown, with a notice naming its source."""
    parts = []
    for bs, (text, error) in zip(sources, reads):
        if error is not None:
            _build_notice(bs, error)
            return core.UNKNOWN  # as a timeout: session-check --build prints it, page-start too
        parts.append(core.norm_build(text))
        if parts[-1] == core.UNKNOWN:
            _build_notice(bs, "the source read as empty (no such element, or no text)")
    if len(parts) == 1 or core.UNKNOWN in parts:
        return parts[0] if len(parts) == 1 else core.UNKNOWN
    digest = lambda p: hashlib.sha1(p.encode(), usedforsecurity=False).hexdigest()[:10]
    return "+".join(p if len(p) <= BUILD_PART else digest(p) for p in parts)


def _read_build(cfg, hosts, env):
    """The build per config buildSource (selector, url or header), or core.UNKNOWN. With no buildSource, the build
    recorded by `qa-mem stale`; with one, only the live read, so a broken buildSource isn't hidden by an old build.
    A list of sources (an app shell and the modules deployed on their own) is read in order and joined with '+': a
    deploy of any part is a new build, and a part that can't be read leaves the build unknown. An eval per source:
    page-start reads them all in its sign-in check's eval (start_js).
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
        if br.returncode != 0:
            reads.append((None, br.stderr or br.stdout or f"the eval exited {br.returncode}"))
            break
        raw_b = unwrap_raw(br.stdout)
        reads.append((raw_b if isinstance(raw_b, str) else br.stdout, None))
    return _joined_build([bs for bs, _ in pairs], reads) if pairs else build


def start_js(url, scripts):
    """page-start's one eval: the page state (PAGE_STATE_JS) and, on the target's own host with no password field and
    no HTTP error, every build source's script at once (`builds`: [{text} or {error}] in order; null where they didn't
    run, so a sign-in page or another host never gets them). Each script fails on its own."""
    host = _norm_host(urlsplit(url).netloc)[0]
    reads = ", ".join(f"async () => ({bjs})" for bjs in scripts)
    return (
        f"(async () => {{ const s = {PAGE_STATE_JS}; let builds = null; "
        f"if (location.host === {json.dumps(host)} && !s.hasPassword && !(s.status >= 400)) "
        f"builds = await Promise.all([{reads}].map(async f => {{ try {{ return {{text: String((await f()) ?? '')}}; }} "
        "catch (e) { return {error: String((e && e.message) || e)}; } })); "
        "return JSON.stringify({...s, builds}); })()"
    )


def start_code(url, pairs, looks):
    """page-start's one run-code (probe.PAGE_RC, kind start): the page state (PAGE_STATE_JS); then, on the target's own
    host with no password field and no HTTP error, every build source in order (`builds`, as start_js gives them) and
    the probes' looks (`looks`, in the order given): one call, so playwright-cli's settle is waited once, not once a
    read. A sign-in page or another host gets neither. Every value enters as JSON data."""
    from . import probe  # it sits below this module

    sources = [{"type": bs.get("type"), "value": str(bs.get("value") or "").strip()} for bs, _ in pairs]
    host = _norm_host(urlsplit(url).netloc)[0]
    return probe.page_code("start", looks, state=f"({PAGE_STATE_JS})", host=host, builds=sources)


def _start_build(cfg, hosts, env, pairs, parsed):
    """The build of a page that opened signed in: from start_js's `builds`; read source by source when they didn't run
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


def qa_config(what):
    try:
        cfg = core.config(strict=True)
    except (OSError, ValueError) as e:
        raise core.BadInput(f"{what}: unreadable {core.CONFIG} ({e})") from e
    return cfg, core.allowed_hosts(cfg)


def session_check(record=False, read_build=False, keep_open=False):
    """Headless check that the `main` browser profile is signed in at qaBaseUrl (not redirected to ssoHost or a login
    form). Exit 0 = signed in, 1 = session expired, 2 = config/browser/tool error. `record` (qa-login) writes the
    sign-in stamp and deletes the captures of the sign-in page. `keep_open`: the browser opens the explorer's way (the
    default settle) and, signed in, stays open for the first page-start to reuse (warm_start); else it opens with no
    settle (nobody clicks in it) and closes."""
    cfg, hosts = qa_config("session-check")
    base_url = str(cfg.get("qaBaseUrl") or "").strip()
    if not core.url_allowed(base_url, hosts):
        raise core.BadInput(
            f"session-check: qaBaseUrl {base_url!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})"
        )
    with contextlib.redirect_stdout(io.StringIO()):
        rc = browser_open([base_url], settle=None if keep_open else 0)
    if rc:
        return 2
    env, ok = pw_env(), False
    try:
        pairs, build = _build_sources(cfg, hosts) if read_build else ([], None)  # read in the sign-in check's eval
        js = start_js(base_url, [bjs for _, bjs in pairs]) if pairs else None
        signed_in, problem, _, off, parsed = _sign_in_state(cfg, hosts, env, js)
        if problem:
            print(problem, file=sys.stderr)
            return 2
        if not signed_in or off:
            print(_expired_reason(signed_in, off), file=sys.stderr)
            return 1
        build = _start_build(cfg, hosts, env, pairs, parsed) if pairs else build
        if record:
            ensure_profile_dir()
            core.write(signed_in_stamp(), datetime.now().strftime("%Y-%m-%d %H:%M") + "\n")  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
            _drop_sign_in_captures(cfg)
        print(f"ok  build={build}" if read_build else "ok")
        ok = True
        return 0
    finally:
        if not (ok and keep_open):
            close_qa(env)


def page_start(url):
    """The explorer's start in one call: open the `qa` session at `url` in the signed-in profile, check the sign-in, read
    the build, then look for broken output (`probe broken`, its frames too) and, in explore mode, map the page's states
    and links (`probe map`) into the run file. Prints one JSON line: {status: ok, build, url, broken, map} with the
    browser left open (exit 0), or {status: blocked, block_scope: browser|session|page, reason} (exit 1; a sign-in page
    closes the browser, an HTTP error page leaves it open for the explorer's finish)."""
    from . import probe  # it sits below this module

    cfg, hosts = qa_config("page-start")
    if not core.url_allowed(url, hosts):
        raise core.BadInput(f"page-start: {url!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})")
    live = _live_brief(url)
    explore = live if live and live[2].get("mode") == "explore" else None
    looks = [probe.look(probe.BROKEN_JS), *([probe.MAP_LOOK] if explore else [])]
    started, parsed = _start(cfg, hosts, url, looks=looks)
    mapped: dict = {}
    if started["status"] == "ok":
        mapped = _start_probes(cfg, hosts, started, explore, parsed.get("looks"))
        if started.get("probe_failed"):
            _notice("probe_failed", {"detail": started["probe_failed"]})
    if live and (f := _record_start(live, started, mapped)):
        started["recorded"] = f
    print(json.dumps(started))
    return 0 if started["status"] == "ok" else 1


def _live_brief(url):
    """(run, slug, brief fields) of the page the live run marker names, when its brief targets url; else None."""
    from . import ops  # it sits below this module

    found = ops.live_run()
    if not found:
        return None
    _, run, slug = found
    fields = ops.brief_fields(run, slug)
    if fields.get("target") != url or fields.get("mode") not in ("explore", "ticket"):
        return None
    return run, slug, fields


def _start_probes(cfg, hosts, started, explore, looks):
    """The page's first look, added to `started`: `broken` (probe broken's hits, the explorer's step 5 first check), and
    with `explore` (an explore run's live brief) `map`: the states and same-host links probe map found, as the run-file
    fragment returned (states unvisited, links as transitions). `looks`: what start_code read of them (a probe it
    didn't read, on a page that went on to another allowed host, runs now). A probe that fails leaves the start as it
    is: it finds leads, it judges nothing."""
    from . import probe  # it sits below this module

    looks = looks if isinstance(looks, list) else []
    res, problem = probe.broken_result(looks[0]) if looks else probe.page_probe("broken")
    started["broken"] = res["hits"] if res else []
    if problem or (res or {}).get("notes"):
        started["probe_failed"] = problem or "; ".join(res["notes"])
    if not explore:
        return {}
    res, problem = probe.map_result(looks[1], hosts) if len(looks) > 1 else probe.page_probe("map")
    if res is None:
        started["probe_failed"] = "; ".join(x for x in (started.get("probe_failed"), problem) if x)
        return {}
    states = [{"key": f"{k}: {t}", "kind": k, "trigger": t, "status": "unvisited"} for k, t in res["states"]]
    links = probe.map_transitions(res["links"], cfg.get("qaBaseUrl"), hosts, explore[2].get("route") or "")
    started["map"] = {"states": [x["key"] for x in states][:15], "links": len(links)}
    return {"states": states, "transitions": links}


def _record_start(live, started, mapped):
    """What page-start found, recorded in the run file of the page the live run marker names (live: _live_brief): a
    blocker (status BLOCKED, block_scope, the reason as summary: its explorer only closes the run, `qa-mem finish
    --close`), or the build of a page that opened (the explorer's step 3 was a turn to copy it) with the states and links
    an explore run's page-start mapped (one the run file has already keeps its own entry). Found in review: the reason
    pasted into a quoted JSON fragment or argument (`can't start`) broke the shell. The run file's name, or "" (none)."""
    from . import runfile  # it sits below this module

    run, slug, fields = live
    if started["status"] != "blocked":
        fragment = {"build": started.get("build") or core.UNKNOWN}
        try:
            have = json.loads((Path(run) / ".data" / f"run-{slug}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            have = {}
        pages = have.get("pages") if isinstance(have, dict) else None
        pages = pages if isinstance(pages, list) else []
        page = next(
            (
                p
                for p in pages
                if isinstance(p, dict) and core.norm_route(p.get("route")) == core.norm_route(fields.get("route"))
            ),
            {},
        )
        for key, field, norm in (("states", "key", str), ("transitions", "to", core.norm_route)):
            known = {norm(x.get(field)) for x in page.get(key) or [] if isinstance(x, dict)}
            if new := [x for x in mapped.get(key) or [] if norm(x[field]) not in known]:
                fragment[key] = new
    else:
        fragment = {"status": "BLOCKED", "block_scope": started["block_scope"], "summary": started["reason"]}
    try:
        runfile.merge(run, slug, json.dumps(fragment))
    except core.BadInput as e:
        _notice("start_record_failed", {"detail": str(e)})
        return ""
    return f"run-{slug}.json"


WARM_SECONDS = 15  # each command of a warm start; one that takes longer: a cold start


def _tabs(out):
    """[(index, current)] of the tab list a tab command printed (its `### Result` block: tab-new prints the list
    twice)."""
    block = out.split("### Result", 1)[-1].split("\n###", 1)[0]
    return [(int(m.group(1)), bool(m.group(2))) for m in re.finditer(r"^- (\d+): (\(current\) )?", block, re.M)]


def warm_start(cfg, url, env):
    """Open url in a fresh tab of the `qa` browser an earlier page-start left open, and close its other tabs: the new
    page has its own requests, console, session storage and window size, while the browser, its sign-in and its
    cache stay warm. Only for a browser opened the explorer's way (open_stamp: this config's browser, headless, the
    default settle; session-check's waits for nothing after a click). A recording or video still running is stopped and
    reported as not reusable, routes and offline mode (browser-wide) are undone first. True when the page is open in
    the only tab; False on anything unexpected: the caller starts cold."""
    try:
        stamp = json.loads(open_stamp().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stamp = None
    if stamp != {"browser": cfg.get("browser"), "settle": None, "headed": False} or not _session_open("qa"):
        return False
    ok = lambda r: r.returncode == 0 and not (r.stdout or "").lstrip().startswith("### Error")
    try:
        r = pw_run(["-s=qa", "video-stop"], env, WARM_SECONDS)
        if not ok(r) or "No videos were recorded" not in r.stdout:
            return _cold("video-stop")
        r = pw_run(["-s=qa", "recording-stop"], env, WARM_SECONDS)
        if "No recording in progress" not in f"{r.stdout}{r.stderr}":
            return _cold("recording-stop")
        if not all(
            ok(pw_run(["-s=qa", *c], env, WARM_SECONDS)) for c in (["unroute"], ["network-state-set", "online"])
        ):
            return _cold("unroute")
        step, r = "tab-new", pw_run(["-s=qa", "tab-new", url], env, 60)
        for _ in range(20):  # the explorer's popups too
            others = [i for i, current in _tabs(r.stdout) if not current] if ok(r) else []
            if not others:
                break
            step, r = "tab-close", pw_run(["-s=qa", "tab-close", str(max(others))], env, WARM_SECONDS)
        return (ok(r) and [current for _, current in _tabs(r.stdout)] == [True]) or _cold(step)
    except (OSError, subprocess.TimeoutExpired) as e:
        return _cold(type(e).__name__)


def _cold(step):
    """False, with a `warm_start_fallback` notice: the browser an earlier page-start left open could not be reused at
    `step` (a warm start's command, or the error that ended it), so it starts cold."""
    _notice("warm_start_fallback", {"step": step})
    return False


def start_at(cfg, hosts, url, settle=None):
    """page-start's result for an allowed url: {status: ok, build, url} or {status: blocked, block_scope, reason}, plus
    the browser it opens (a run file records it). `settle`: as pw_env's (0 for a session that clicks nothing); with
    the explorer's (None) a browser an earlier page-start left open is reused (warm_start), else it is closed and the
    browser opens again."""
    return _start(cfg, hosts, url, settle)[0]


def _start(cfg, hosts, url, settle=None, looks=()):
    """(start_at's result, start_code's whole answer: {} when the browser didn't open); `looks` are read in the same
    call when the page is the app's, signed in."""
    out = lambda d: (d | {"browser": cfg.get("browser")}, parsed)
    parsed: dict = {}
    if settle is None and warm_start(cfg, url, pw_env()):
        rc, err = 0, io.StringIO()
    else:
        if _session_open("qa"):
            close_qa(pw_env())
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = browser_open([url], settle=settle)
    if rc:
        first = next((x.strip() for x in err.getvalue().splitlines() if x.strip()), f"browser-open exited {rc}")
        return out({"status": "blocked", "block_scope": "browser", "reason": core.short(first, 300)})
    env = pw_env()
    pairs, build = _build_sources(cfg, hosts)
    signed_in, problem, status, off, parsed = _sign_in_state(cfg, hosts, env, start_code(url, pairs, looks), "run-code")
    if problem or not signed_in or off:
        close_qa(env)
        return out(
            {
                "status": "blocked",
                "block_scope": "browser" if problem else "session",
                "reason": problem or _expired_reason(signed_in, off),
            }
        )
    if status >= 400:  # this page only (a 403, 404 or 500): the coordinator goes on with the other pages
        return out({"status": "blocked", "block_scope": "page", "reason": f"the page returned HTTP {status}"})
    build = _start_build(cfg, hosts, env, pairs, parsed) if pairs else build
    return out({"status": "ok", "build": build or core.UNKNOWN, "url": url})


# ---------- the playwright-cli runner of qa-mem's own browser calls (probe, run-cases, finish, body-check) ----------
EVAL_SECONDS = 30
MAX_FRAMES = 5  # shown iframes read per page, by index
# eval inside a frame, cross-origin too. Only a frame that is shown: an app shell keeps every module's iframe mounted
# and hides all but one, and a hidden module's elements are not this page's
FRAME = "iframe:visible >> nth={} >> internal:control=enter-frame >> :root"
FRAME_EL = "iframe:visible >> nth={}"  # the iframe element FRAME enters, in the page that holds it
FRAME_ID_JS = "el => JSON.stringify([el.id, el.getAttribute('name') || ''])"


def pw(args, timeout):
    """(ok, output) of one `playwright-cli -s=qa` command: its stdout, or the error text."""
    try:
        r = pw_run(["-s=qa", *args], pw_env(), timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode or (r.stdout or "").lstrip().startswith("### Error"):
        return False, (r.stderr or r.stdout or f"exited {r.returncode}").strip()
    return True, r.stdout or ""


def raw_json(out):
    """The dict a `--raw` command printed (as a JSON string, quoted or not), or None."""
    v = unwrap_raw(out)
    v = unwrap_raw(v) if isinstance(v, str) else v  # --raw prints the JSON string, quoted or not
    return v if isinstance(v, dict) else None


def frame_ident(f):
    """[id, name] of the nth shown iframe, read on the iframe element in the page that holds it ([] when it can't be
    read). From inside, a frame of another origin sees neither: its `frameElement` is null (found live: every framed
    locator a crawl saved kept the frame's place)."""
    ok, out = pw(["--raw", "eval", FRAME_ID_JS, FRAME_EL.format(f)], EVAL_SECONDS)
    v = unwrap_raw(out) if ok else ""  # --raw prints the JSON string, quoted or not
    try:
        v = json.loads(v) if isinstance(v, str) else v
    except ValueError:
        v = None
    return [x for x in v[:2] if isinstance(x, str)] if isinstance(v, list) else []


# The harvester of references/playwright-cli-tips.md ("Map the page's states and links"), verbatim: tests/test_docs.py
# pins the two together. A link is its path, plus its hash when the hash is a route (#/zones, #!/zones): an app routed
# by the hash is many pages at one path. A plain anchor (#top) is the page itself. A state is an element with an ARIA
# state, or a shown button named like an opener and not like one that acts at once: a write, an import, a command to
# a device (found live: an app whose dialogs open from plain buttons gave 0 to 2 states a page). Such a button's kind
# is `button-by-word`, a guess, and the buttons that share one test id are one state (found live: status chips with
# one test id were 7 of a page's 9 hits).
HARVESTER_JS = """(() => { const out = {links: [], states: []}, seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) { try { const u = new URL(a.href, location.href), t = (a.textContent || a.getAttribute('aria-label') || '').trim(),
      to = u.pathname + (u.hash.startsWith('#/') || u.hash.startsWith('#!/') ? u.hash.split('?')[0] : '');
    if (u.host === location.host && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove/i.test(to + ' ' + t) && !seen.has(to)) { seen.add(to); out.links.push([to, t.slice(0, 40)]); } } catch (e) {} }
  for (const el of document.querySelectorAll('[role=tab], [aria-haspopup], [aria-expanded], [role=menuitem], details > summary')) { const t = (el.textContent || el.getAttribute('aria-label') || '').trim();
    if (!/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove/i.test(t + ' ' + (el.getAttribute('aria-label') || ''))) out.states.push([el.getAttribute('role') || el.tagName.toLowerCase(), t.slice(0, 40)]); }
  const words = new Map();
  for (const el of document.querySelectorAll('button:not([role]):not([aria-haspopup]):not([aria-expanded]), [role=button]:not([aria-haspopup]):not([aria-expanded])')) {
    const t = (el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim(), id = el.getAttribute('data-testid') || '', name = (' ' + t + ' ' + id + ' ').replace(/[^a-zA-Z]+|(?<=[a-z])(?=[A-Z])/g, ' ');
    if (!el.disabled && (el.checkVisibility ? el.checkVisibility() : el.getClientRects().length) && / (create|add|new|edit|settings?|views?|filters?|more) /i.test(name)
      && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove|save|send|export|upload|download|import|sync|deploy|publish|share|apply|reset|clear|submit|activate/i.test(name)) { const k = id ? 'id ' + id : 'text ' + t, g = words.get(k) || {label: t || id, id, n: 0}; g.n++; words.set(k, g); } }
  for (const g of words.values()) out.states.push(['button-by-word', (g.n > 1 && g.id ? g.id.slice(0, 33) + ' (x' + g.n + ')' : g.label).slice(0, 40)]);
  return JSON.stringify({links: out.links.slice(0, 40), states: out.states.slice(0, 40)}); })()"""
# run on FRAME's element: `document` and `location` are the frame's
FRAME_HARVEST_JS = f"el => JSON.stringify({{...JSON.parse({HARVESTER_JS}), host: location.host}})"
