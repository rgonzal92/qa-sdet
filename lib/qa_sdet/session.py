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
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import core, workspace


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
_client_found: dict[str, list[str] | None] = {}  # {"argv": [node, client] or None}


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
    """One playwright-cli command (pw_argv), as subprocess.run gives it with its output as text: through the client. A
    client that fails to start runs it again through playwright-cli, as every later call of this process does. OSError
    and TimeoutExpired from playwright-cli itself reach the caller."""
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
        notice("pw_client_fallback", {"detail": r.stderr if r is not None else "the client did not start"})
        return run(["playwright-cli", *args])
    return r


def pw_client_way():
    """How playwright-cli commands start here, for doctor."""
    c = _client()
    if not c:
        return "through playwright-cli"
    return f"started directly ({c[1]})"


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
    """Delete the page captures that name ssoHost (workspace.capture_dirs), once a sign-in is recorded: a sign-in page's
    snapshot and console log hold its URL, and prune keeps a capture for 7 days (found live: 33 such files). Best
    effort; returns the count."""
    from . import plugin_log  # ops sits below this module

    sso = _norm_host(cfg.get("ssoHost"))[1].encode()  # the host as page_signed_in reads it: no port, no trailing dot
    n = 0
    for top in workspace.capture_dirs(plugin_log.resolve_project()) if sso else ():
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
      const vis = el => { const r = el.getBoundingClientRect(), c = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none'; };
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
# settle doesn't wait for; the page's fetch when that fails) and the looks.
PAGE_RC = """async page => { const D = __DATA__;
  const said = e => String((e && e.message) || e).slice(0, 300);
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
      return page.evaluate(([u, url, h]) => fetch(u).then(r => url ? r.text() : (r.headers.get(h) || '')), [u, b.type === 'url', b.value]); };
__KEYBOARD__
  const build = async b => { try { const t = b.type === 'selector' ? await page.evaluate(async sel => {
        for (let i = 0; i < 20; i++) { const t = ((document.querySelector(sel) || {}).textContent || '').trim(); if (t) return t;
          await new Promise(r => setTimeout(r, 100)); } return ''; }, b.value) : await fetched(b);
      return {text: String(t ?? '')}; } catch (e) { return {error: said(e)}; } };
  if (D.kind === 'start') { const s = await page.evaluate(D.state);
    if (s.host !== D.host || s.hasPassword || s.status >= 400) return s;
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


def page_code(kind, looks, **data):
    """The run-code script of a PAGE_RC kind: its data in one JSON literal (ASCII: every other character escaped)."""
    return PAGE_RC.replace("__DATA__", json.dumps({"kind": kind, "looks": looks, "max": MAX_FRAMES, **data}))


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
    """page-start's one run-code (PAGE_RC, kind start): the page state (PAGE_STATE_JS); then, on the target's own
    host with no password field and no HTTP error, every build source in order (`builds`, as start_js gives them) and
    the probes' looks (`looks`, in the order given): one call, so playwright-cli's settle is waited once, not once a
    read. A sign-in page or another host gets neither. Every value enters as JSON data."""
    sources = [{"type": bs.get("type"), "value": str(bs.get("value") or "").strip()} for bs, _ in pairs]
    host = _norm_host(urlsplit(url).netloc)[0]
    return page_code("start", looks, state=f"({PAGE_STATE_JS})", host=host, builds=sources)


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
