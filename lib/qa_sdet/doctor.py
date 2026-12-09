"""Browser checks, `doctor` and the `setup-permissions` rules."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from . import core, plugin_log, session, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .contracts import JsonObj


def _ms(since):
    return round((time.monotonic() - since) * 1000, 1)


def _at_once(jobs):
    """Each job's result, in the order given. Each job waits on a program of its own (playwright-cli starts Node, about
    200 ms), so they run in threads, all at once; a single job runs here."""
    if len(jobs) < 2:
        return [job() for job in jobs]
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return [f.result() for f in [pool.submit(job) for job in jobs]]


def _probe_env():
    """session.pw_env for doctor's and `browsers`' playwright-cli calls (no update check), with Node's compile cache only
    once its folder exists: Node makes a missing one, and every folder above it, readable by all (0755), and these two
    commands create nothing (the data folder must stay owner-only)."""
    env = session.pw_env()
    if not os.path.isdir(env.get("NODE_COMPILE_CACHE", "")):
        env.pop("NODE_COMPILE_CACHE", None)
    return env


def _cmd(cmd, timeout, env=None):
    """(exit code, stdout) of one probe of a tool found on PATH; (None, "") when it timed out or could not start."""
    try:
        # not a vulnerability (S6350): an argument list (no shell) from the user's own config, which agents can't write
        r = subprocess.run(  # NOSONAR
            cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=env
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, ""
    return r.returncode, r.stdout or ""


SYSTEM_BROWSERS = {  # Playwright's channel paths of the system browsers
    "chrome": ("Google Chrome", "/opt/google/chrome/chrome"),
    "msedge": ("Microsoft Edge", "/opt/microsoft/msedge/msedge"),
}


def _system_browser(name):
    label, path = SYSTEM_BROWSERS[name]
    ok = os.path.isfile(path)
    return ok, path if ok else f"install {label} the usual way for this system"


def _pw_build(pw, name, env):
    """(installed, where or how to install) for Playwright's own build of `name`, as its install-browser dry run says."""
    if not pw:
        return (
            False,
            "can't check: playwright-cli isn't working (npm i -g @playwright/cli), then install-browser " + name,
        )
    _, dry = _cmd([pw, "install-browser", "--dry-run", name], 30, env)
    m = re.search(r"Install location:\s*(.+)", dry)
    loc = m.group(1).strip() if m else ""
    # Playwright writes INSTALLATION_COMPLETE last: a folder without it is an interrupted download
    ok = bool(loc) and (Path(loc) / "INSTALLATION_COMPLETE").is_file()
    if ok:
        return True, f"Playwright build {Path(loc).name}"
    return False, (
        f"playwright-cli install-browser {name}"
        if loc
        else f"can't check: `playwright-cli install-browser --dry-run {name}` gave no install location"
    )


def installed_browsers(names=core.BROWSERS):
    """{name: (installed, where or how to install)}, in the order of `names`. chrome and msedge are the system browsers
    (Playwright's channel paths); firefox and webkit are Playwright's own builds, looked up at once: a system Firefox
    can't be driven."""
    pw, env = shutil.which("playwright-cli"), _probe_env()
    builds = [n for n in names if n not in SYSTEM_BROWSERS]
    found = dict(zip(builds, _at_once([lambda n=n: _pw_build(pw, n, env) for n in builds]), strict=True))
    return {n: _system_browser(n) if n in SYSTEM_BROWSERS else found[n] for n in names}


PILLOW_PACKAGES = (  # the OS package of Pillow, by the package manager on PATH
    ("apt-get", "sudo apt-get install python3-pil"),
    ("pacman", "sudo pacman -S python-pillow"),
    ("dnf", "sudo dnf install python3-pillow"),
)


def pillow_fix():
    """The install command that works here: pip refuses an OS-managed python3 (PEP 668), so name the OS package of the
    package manager found on PATH."""
    if not os.path.exists(os.path.join(sysconfig.get_paths()["stdlib"], "EXTERNALLY-MANAGED")):
        return f"{sys.executable} -m pip install --user pillow"
    how = next(
        (cmd for tool, cmd in PILLOW_PACKAGES if shutil.which(tool)),
        "install Pillow with your system's package manager",
    )
    return how + " (this python3 is OS-managed, so pip refuses)"


# ---------- doctor: what it found, and how it runs ----------
SEVERITY = {"ok": "ok", "fix": "critical", "warn": "warning", "info": "info"}
PREFIX = {"ok": "ok  ", "fix": "FIX ", "warn": "note", "info": "info"}  # text mode: skills read these
RERUN = "re-run qa-mem doctor; if it says the same, report it with /qa-sdet:qa-feedback"


@core.record
class Check:
    """One line of doctor's report."""

    id: str  # the check that wrote it (snake_case, stable: python, config, memory_db, ...)
    category: str  # runtime, tools, config, project, profile, memory or telemetry
    status: str  # ok; fix: a problem (counted, exit 1); warn: a note, never counted; info
    what: str  # what was checked, or what was found
    fix: str = ""  # what to do, for a fix or a warn
    ms: float = 0.0  # how long it took: a probe's own time, else the time since the check's line before

    @property
    def severity(self) -> str:
        return SEVERITY[self.status]

    def text(self) -> str:
        return f"{PREFIX[self.status]} {self.what}" + (f"  -> {self.fix}" if self.fix else "")


@core.record
class DoctorReport:
    """Every check doctor ran, in the order it prints them."""

    checks: list[Check]
    duration_ms: float  # the whole run, probes included

    @property
    def problems(self) -> int:
        return sum(c.status == "fix" for c in self.checks)

    @property
    def warnings(self) -> int:
        return sum(c.status == "warn" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.problems == 0,
            "problems": self.problems,
            "warnings": self.warnings,
            "duration_ms": round(self.duration_ms, 1),
            "checks": [
                {
                    "id": c.id,
                    "category": c.category,
                    "status": c.status,
                    "severity": c.severity,
                    "what": c.what,
                    "fix": c.fix,
                    "ms": c.ms,
                }
                for c in self.checks
            ],
        }

    def format_text(self) -> str:
        passed, notes = sum(c.status == "ok" for c in self.checks), self.warnings
        summary = (
            f"summary: {passed} ok, {self.problems} to fix, {notes} note{'' if notes == 1 else 's'} "
            f"({round(self.duration_ms)} ms)"
        )
        return "\n".join([*(c.text() for c in self.checks), summary])


@core.record
class Section:
    """Where one check writes its lines: `line` (ok or FIX), `note`, `info`."""

    id: str  # the check's id and category, given to each of its lines
    category: str
    checks: list[Check]  # its lines so far
    mark: float  # time.monotonic() when it started or wrote its last line

    def add(self, status: str, what: str, fix: str = "", ms: float | None = None) -> None:
        self.checks.append(Check(self.id, self.category, status, what, fix, _ms(self.mark) if ms is None else ms))
        self.mark = time.monotonic()

    def line(self, ok: object, what: str, fix: str = "", ms: float | None = None) -> None:
        self.add("ok" if ok else "fix", what, "" if ok else fix, ms)

    def note(self, what: str, fix: str = "") -> None:
        self.add("warn", what, fix)

    def info(self, what: str) -> None:
        self.add("info", what)


def _section(check_id: str, category: str, fn: Callable[..., None], *args: Any) -> list[Check]:
    """The lines of one check. One that crashes adds a FIX line saying so, and every other check still runs: a doctor
    stopped by a traceback hides what the rest would say. Ctrl-C (KeyboardInterrupt) still stops it."""
    out = Section(check_id, category, [], time.monotonic())
    try:
        fn(out, *args)
    except Exception as e:  # noqa: BLE001 - any error of one check, so the others still run
        out.line(False, f"{check_id} check failed ({type(e).__name__}: {core.short(str(e), 120)})", RERUN)
    return out.checks


@core.record
class DoctorContext:
    """What the checks read, worked out once a run: the config read once, the paths, and the tools on PATH."""

    cfg: JsonObj  # the config; {} when it can't be read
    cfg_err: Exception | None  # why it can't: OSError (missing, unreadable) or ValueError (not one JSON object)
    hosts: set[str]  # core.allowed_hosts(cfg)
    db: Path | None  # the memory DB (core.db_path); None: the config naming it can't be read
    project: Path  # the project folder (plugin_log.resolve_project) and its qa-out, which may not exist
    qa_out: Path
    pi_host: bool  # running inside Pi (QA_SDET_HOST=pi)
    which: dict[str, str | None]  # {tool: its path on PATH, or None}


def _db_of(cfg, cfg_err):
    """core.db_path() from the config already read (no second read, no stderr line); None when the config can't be read
    and QA_MEM_DB is unset: core would fall back to default.db, which no run with a config uses."""
    if os.environ.get("QA_MEM_DB"):
        return Path(os.environ["QA_MEM_DB"]).expanduser()
    if cfg_err is not None:
        return None
    return core.DATA_DIR / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', str(cfg.get('app') or 'default'))}.db"


def _context():
    cfg, cfg_err = {}, None
    try:
        cfg = core.config(strict=True)
    except (OSError, ValueError) as e:
        cfg_err = e
    project = plugin_log.resolve_project()
    pi_host = os.environ.get("QA_SDET_HOST") == "pi"
    tools = ("playwright-cli", "acli", "git", "node", *(("pi",) if pi_host else ()))
    return DoctorContext(
        cfg=cfg,
        cfg_err=cfg_err,
        hosts=core.allowed_hosts(cfg),
        db=_db_of(cfg, cfg_err),
        project=project,
        qa_out=core.qa_out_of(project),
        pi_host=pi_host,
        which={t: shutil.which(t) for t in tools},
    )


PW_BUILDS = ("firefox", "webkit")  # browsers playwright-cli installs itself


def _probe_jobs(ctx):
    """{name: job} for each external probe doctor needs: each starts a program (0.2 s for playwright-cli, more for acli
    and pi), so they run at once. The chosen Playwright build is looked up beside --version, and used if that works."""
    env, w, chosen = _probe_env(), ctx.which, ctx.cfg.get("browser")
    jobs: dict[str, Callable[[], Any]] = {}
    if pw := w.get("playwright-cli"):
        jobs["pw_version"] = lambda: _cmd([pw, "--version"], 15, env)
        if chosen in PW_BUILDS:
            jobs["pw_build"] = lambda: _pw_build(pw, chosen, env)
    if acli := w.get("acli"):
        jobs["acli"] = lambda: _cmd([acli, "jira", "auth", "status"], 30)
    if ctx.pi_host and (pi := w.get("pi")):
        jobs["pi_version"] = lambda: _cmd([pi, "--version"], 5)
        jobs["pi_auth"] = lambda: _cmd([pi, "auth", "check", "--provider", "github-copilot"], 5)
    return jobs


def _timed(job):
    t = time.monotonic()
    return job(), _ms(t)


def _check_python(out):
    out.line(
        sys.version_info >= (3, 12),
        f"python {sys.version.split()[0]}",
        "install Python 3.12+ as python3 (hooks need it)",
    )


def _check_runtime_tools(out, ctx):
    """git and node, which parts of qa-sdet need: a note each when missing (playwright-cli's own line says if it runs)."""
    if not ctx.which.get("git"):
        out.note("git not on PATH", "install git: code-map scans and .git/info/exclude use it")
    if not ctx.which.get("node"):
        out.note("node not on PATH", "install Node.js: playwright-cli runs on it")


def _check_browser_tool(out, ctx, probes):
    """playwright-cli runs, and the browser the config names is installed."""
    pw = ctx.which.get("playwright-cli")
    (code, _), ms = probes["pw_version"].result() if pw else ((None, ""), None)
    runs = code == 0  # on PATH isn't enough: a broken install must be fixed too
    out.line(
        runs,
        "playwright-cli runs (--version)" if pw else "playwright-cli on PATH",
        "reinstall: npm i -g @playwright/cli" if pw else "npm i -g @playwright/cli",
        ms,
    )
    if not runs:
        return
    # runs open the browser the user chose (config `browser`); C1 asks for it from what's installed
    out.info(f"playwright-cli client: {session.pw_client_way()}")
    chosen = ctx.cfg.get("browser")
    if chosen is None:
        out.line(
            False,
            "config has browser (chrome, msedge, firefox or webkit)",
            "qa-explore / qa-verify / qa-run / qa-login ask you which installed browser to use (`qa-mem browsers` lists them)",
        )
    elif chosen not in core.BROWSERS:
        out.line(
            False,
            f"config browser {chosen!r} is one of {', '.join(core.BROWSERS)}",
            "`qa-mem browsers` lists what's installed",
        )
    else:
        (ok_b, how), ms = probes["pw_build"].result() if chosen in PW_BUILDS else (_system_browser(chosen), None)
        if how.startswith("can't check"):  # the CLI works; only the lookup failed
            out.info(f"browser {chosen}: {how}")
        else:
            out.line(ok_b, f"browser {chosen} installed" + (f" ({how})" if ok_b else ""), how, ms)


def _check_acli(out, ctx, probes):
    """acli is signed in to Jira (optional: without it tickets are pasted)."""
    if not ctx.which.get("acli"):
        out.info("no acli: tickets are pasted (optional: install acli)")
        return
    (code, _), ms = probes["acli"].result()
    out.line(code == 0, "acli signed in to Jira", "acli jira auth login", ms)


def _check_pi_host(out, ctx, probes):
    """Info-only Pi host readiness when running inside Pi (never fails a Claude-only setup)."""
    if not ctx.pi_host:
        return
    if not ctx.which.get("pi"):
        out.info("pi CLI not on PATH")
        return
    (code, ver), _ = probes["pi_version"].result()
    (auth, _), _ = probes["pi_auth"].result()
    if code is None or auth is None:
        out.info("pi host detected (version/auth check skipped)")
        return
    v = ver.strip().splitlines()[0] if code == 0 and ver.strip() else "?"
    out.info(
        f"pi {v} ({'github-copilot ready' if auth == 0 else 'github-copilot not signed in (/login github-copilot)'})"
    )


def _check_config(out, ctx, stored):
    """The config file reads, and the keys every run needs (`stored`: the build `qa-mem stale` recorded)."""
    err = ctx.cfg_err
    if err is None:
        _check_config_required(out, ctx, stored)
        return
    out.line(
        False,
        f"config {core.CONFIG} ({err.__class__.__name__})",
        f"fix the JSON ({err})"
        if isinstance(err, ValueError)
        else f"make it readable: chmod u+rwx {core.CONFIG.parent}; chmod u+rw {core.CONFIG}"
        if isinstance(err, PermissionError)
        else "run any qa-sdet skill once; it asks for the values",
    )


def _check_config_required(out, ctx, stored):
    """The config keys every run needs: the app, its URL and hosts, the sign-in host and where the build is read."""
    cfg = ctx.cfg
    out.line(True, f"config {core.CONFIG}")
    missing = [k for k in ("app", "qaBaseUrl", "allowedHosts", "ssoHost") if not cfg.get(k)]
    out.line(not missing, "config has app, qaBaseUrl, allowedHosts, ssoHost", f"add {missing}")
    bs = cfg.get("buildSource")
    if bs is None or bs == "":  # no build the browser can read: session._read_build takes the stored one
        out.line(
            bool(stored),
            f"buildSource unset: using the stored build {stored} (qa-mem stale)"
            if stored
            else "buildSource unset and no build stored",
            "add buildSource, or record the build: qa-mem stale <build>",
        )
    else:
        out.line(
            bool(bs)
            and all(
                isinstance(x, dict)
                and x.get("type") in ("selector", "url", "header")
                and isinstance(x.get("value"), str)
                and bool(x["value"].strip())
                and bool(session.build_js(x, ctx.hosts))  # a url the build read refuses reads `unknown`
                for x in (bs if isinstance(bs, list) else [bs])
            ),
            "buildSource is {type: selector|url|header, value}, or a list of them (a url on this app's path or allowedHosts)",
            'e.g. {"type": "selector", "value": "footer .version"}',
        )
    hosts = cfg.get("allowedHosts")
    out.line(
        isinstance(hosts, list) and all(isinstance(h, str) for h in hosts),
        "allowedHosts is a list of hosts",
        'e.g. "allowedHosts": ["qa.example.com"]',
    )
    odd = sorted(
        h for h in ctx.hosts if not re.fullmatch(r"[a-z0-9._-]+|::1", h) or h.startswith((".", "-")) or ".." in h
    )  # the guard matches host names only: a leading dot (no_proxy's form) or an empty label matches none
    if odd:
        out.line(
            False,
            f"allowedHosts entries are host names ({', '.join(core.short(h, 40) for h in odd[:3])} can never match)",
            'just the host, no https://, port or path: "https://qa.example.com:8443/app" -> "qa.example.com"',
        )
    _check_urls(out, ctx)


def _check_urls(out, ctx):
    """qaBaseUrl opens under the guard's rules, and ssoHost is another host."""
    cfg = ctx.cfg
    try:
        base_url = urlsplit(str(cfg.get("qaBaseUrl") or ""))
        base, base_host = (base_url.hostname or "").rstrip("."), base_url.netloc.rpartition("@")[2].lower()
    except ValueError:
        base = base_host = ""
    raw = str(cfg.get("qaBaseUrl") or "")
    if cfg.get("qaBaseUrl") and not (base and raw.lower().startswith(("http://", "https://"))):
        out.line(False, "qaBaseUrl is a full URL", 'e.g. "qaBaseUrl": "https://qa.example.com"')
    elif base and ("\\" in raw or "@" in re.split(r"[/?#]", raw.split("://", 1)[-1])[0]):  # as core.url_allowed
        out.line(
            False,
            "qaBaseUrl has no user name, password or backslash",
            "remove user:pass@ and backslashes from qaBaseUrl (the guard refuses such URLs; qa-login signs in)",
        )
    elif base:
        out.line(
            core.url_allowed(cfg["qaBaseUrl"], ctx.hosts),  # the guard's rules: what it will let open
            "qaBaseUrl host is in allowedHosts",
            "add the qaBaseUrl host to allowedHosts",
        )
    sso = cfg.get("ssoHost")
    if sso and not (isinstance(sso, str) and re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?\.?", sso.strip())):
        out.line(
            False,
            "ssoHost is a host name",
            'just the host, no https:// or path: e.g. "ssoHost": "login.microsoftonline.com"',
        )
    elif sso:  # runs compare it with location.host
        out.line(
            sso.lower().strip().rstrip(".") not in (base.lower(), base_host),
            "ssoHost differs from the qaBaseUrl host",
            "ssoHost is the login provider's host (e.g. login.microsoftonline.com); every run would end BLOCKED",
        )


def _upper_key(rx, v, tail=""):
    """v is a Jira key (or prefix): ASCII, matching rx once trimmed, upper-cased and `tail` cut off its end."""
    return isinstance(v, str) and v.isascii() and bool(re.fullmatch(rx, v.strip().upper().rstrip(tail)))


def _str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)


def _valid_tz(val: object) -> bool:
    if not isinstance(val, str) or not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+)*", val.strip()):
        return False
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(val.strip())
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return False
    return True


_UNSET = (None, "")
JIRA_KEYS = (  # (key, its unset values, test of a set value, what the line checks, the fix): unset is always fine
    ("jiraKeyPrefix", _UNSET, lambda v: _upper_key(r"[A-Z][A-Z0-9_]+", v, "-"), "jiraKeyPrefix is a Jira project key",
     'the letters before the ticket number: e.g. "jiraKeyPrefix": "PROJ"'),
    ("releaseTemplates", (None, []), lambda v: isinstance(v, list) and all(isinstance(t, str) and "{version}" in t for t in v),
     "releaseTemplates lists release names with {version}",
     'a list such as ["Release-A-{version}"]: the Release line of the Jira comment fills in the fix version'),
    ("jiraAcField", _UNSET, lambda v: isinstance(v, str) and bool(re.fullmatch(r"customfield_\d+", v.strip())),
     "jiraAcField is a Jira custom field id", 'e.g. "jiraAcField": "customfield_10042"'),
    ("jiraBugAcField", _UNSET, lambda v: isinstance(v, str) and bool(re.fullmatch(r"customfield_\d+", v.strip())),
     "jiraBugAcField is a Jira custom field id", 'the field qa-bug fills with a ticket\'s acceptance criteria'),
    ("inboxJql", _UNSET, lambda v: isinstance(v, str) and bool(v.strip()) and not {"\n", "\r"} & set(v),
     "inboxJql is a single-line JQL query", 'e.g. "inboxJql": "status = \\"Ready for QA\\" ORDER BY updated DESC"'),
    ("jiraBugLinkType", _UNSET, lambda v: isinstance(v, str) and bool(v.strip()) and not {"\n", "'"} & set(v),
     "jiraBugLinkType names a Jira link type", 'e.g. "jiraBugLinkType": "Blocks" (acli jira workitem link type)'),
    ("jiraBaseUrl", _UNSET, lambda v: bool(core.jira_base_url(v)), "jiraBaseUrl is the Jira site's http(s) address",
     'e.g. "jiraBaseUrl": "https://your-org.atlassian.net" (no user, password or spaces)'),
)  # fmt: skip
_DEV_KEYS = ("segments", "keep")  # codemap.dev_route
OTHER_KEYS = (
    # plugin_log.enabled reads `is not False`: the string "false" leaves the log on
    ("pluginLog", (None,), lambda v: isinstance(v, bool), "pluginLog is true or false",
     'use true or false, not a string like "false"'),
    ("mapRoute", _UNSET, lambda v: isinstance(v, str) and v.strip().startswith(("/", "#")), "mapRoute is a route path",
     'e.g. "mapRoute": "/map"'),
    ("jiraProject", _UNSET, lambda v: _upper_key(r"[A-Z][A-Z0-9_]+", v), "jiraProject is a Jira project key",
     'e.g. "jiraProject": "PROJ"'),  # the Known bugs search's `project = <jiraProject>`
    ("devRoutes", (None,), lambda v: isinstance(v, dict) and all(_str_list(v.get(k, [])) for k in _DEV_KEYS),
     "devRoutes is an object of segments and keep lists",
     'e.g. "devRoutes": {"segments": ["internal"], "keep": ["/demo"]}'),  # codemap.dev_route skips anything else
    ("sessionIdleMinutes", (None,), lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
     "sessionIdleMinutes is a whole number of minutes",
     "a whole number of minutes >= 0 (default 480; 0: the warm browser stays open until qa-mem session-close)"),
    # core.section_hosts: a host route gets `#/section/...` appended, so it has no fragment or query of its own
    ("sectionHosts", (None, []), lambda v: _str_list(v) and all(x.strip().startswith("/") and not {"#", "?"} & set(x) for x in v),
     "sectionHosts is a list of host routes",
     'e.g. "sectionHosts": ["/workspace"] (route paths under qaBaseUrl, no # or ?: ADR 0015)'),
    ("timezone", _UNSET, _valid_tz, "timezone is an IANA timezone name",
     'e.g. "timezone": "America/Chicago"'),
)  # fmt: skip
_PI_ROLES = ("explorer", "mapper")
_PI_THINKING = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
PI_KEYS = (
    ("models", (None,), lambda v: isinstance(v, dict) and all(k in _PI_ROLES and isinstance(m, str) and m.strip() for k, m in v.items()),
     "pi.models maps explorer/mapper to model strings",
     'e.g. "pi": {"models": {"explorer": "github-copilot/claude-haiku-4.5"}}'),
    ("thinking", (None,), lambda v: isinstance(v, dict) and all(k in _PI_ROLES and isinstance(t, str) and t.strip().lower() in _PI_THINKING for k, t in v.items()),
     "pi.thinking maps explorer/mapper to valid thinking levels",
     "valid levels: off, minimal, low, medium, high, xhigh, max"),
    ("copilotAgentInitiator", (None,), lambda v: isinstance(v, bool), "pi.copilotAgentInitiator is a boolean",
     'set true or false in "pi": {"copilotAgentInitiator": true}'),
)  # fmt: skip
KNOWN_CONFIG_KEYS = tuple(  # every key qa-sdet reads (lib, hooks, pi): docs/GUIDE.md, Config
    "app qaBaseUrl allowedHosts ssoHost browser buildSource sourcePaths jiraProject jiraKeyPrefix jiraAcField inboxJql "
    "jiraBaseUrl jiraBugLinkType jiraBugAcField releaseTemplates mapRoute devRoutes pluginLog pi subagents "
    "sessionIdleMinutes sectionHosts sourceRoots explorerReferenceFiles timezone".split()
)


def _check_keys(out, obj, table):
    """One line for each key of `table` that `obj` sets: ok when its test passes, else FIX with its fix."""
    for key, unset, test, what, fix in table:
        if obj.get(key) not in unset:
            out.line(test(obj[key]), what, fix)


def _note_unknown(out, obj, known, what):
    """A note for each key qa-sdet never reads (a typo leaves its setting off); never a FIX, so a config written for a
    newer qa-sdet still passes."""
    for k in sorted(set(obj) - set(known), key=str)[:5]:
        out.note(f"unknown {what} key {k!r}")


def _check_subagents(out, cfg):
    """The subagents block (and the old pi.models/pi.thinking) as this platform reads it, from the config read once:
    what can't run here is a FIX, the rest notes; then one line with each agent's effective model and effort."""
    from . import subagents

    fixes, notes = subagents.validate_config(cfg)
    for what, fix in fixes:
        out.line(False, what, fix)
    for what, fix in notes:
        out.note(what, fix)
    platform = subagents.active_platform()
    shown = []
    for name in subagents.discover_agents():
        r = subagents.resolve(name, cfg, platform)
        shown.append(f"{name} {subagents.shown(r.model, r.model_source)}/{subagents.shown(r.effort, r.effort_source)}")
    out.info(f"subagents ({platform}): {', '.join(shown)}")


def _check_config_optional(out, ctx):
    """The optional keys: wrong shapes are named, missing ones are fine (jiraBugLinkType's absence is a note)."""
    cfg = ctx.cfg
    if ctx.cfg_err is not None:
        return
    if cfg.get("jiraBugLinkType") in _UNSET:  # team-specific: never guessed
        out.note(
            "jiraBugLinkType not set: filing commands print no command linking a new bug to its story "
            '(set your Jira\'s link type, e.g. "jiraBugLinkType": "Blocks"; `acli jira workitem link type` lists them)'
        )
    _check_keys(out, cfg, JIRA_KEYS)
    pi_cfg = cfg.get("pi")  # subagent model and thinking overrides, the Copilot initiator header
    if pi_cfg is not None and not isinstance(pi_cfg, dict):
        out.line(False, "pi config is an object", 'e.g. "pi": {"models": {"explorer": "inherit"}}')
    elif pi_cfg is not None:
        _note_unknown(out, pi_cfg, [k for k, *_ in PI_KEYS], "pi config")
        _check_keys(out, pi_cfg, PI_KEYS)
    _check_subagents(out, cfg)
    _check_keys(out, cfg, OTHER_KEYS)
    if isinstance(cfg.get("devRoutes"), dict):
        _note_unknown(out, cfg["devRoutes"], _DEV_KEYS, "devRoutes")
    _note_unknown(out, cfg, KNOWN_CONFIG_KEYS, "config")


def _check_rules(out, ctx):
    """The project's qa-rules.md as the brief takes it (ops): a symlink is skipped, a long one cut at RULES_CAP."""

    rules = ctx.project / "qa-rules.md"
    if os.path.islink(rules):
        out.line(
            False,
            "qa-rules.md is a symlink: runs ignore it",
            f"replace the link {rules} with a real file holding its rules",
        )
        return
    if not rules.is_file():
        return
    try:
        size = len(rules.read_text(encoding="utf-8", errors="replace").strip())
    except OSError as e:
        out.line(False, f"qa-rules.md readable ({e.strerror})", f"chmod u+r {rules}")
        return
    out.line(
        size <= workspace.RULES_CAP,
        f"qa-rules.md ({size} of {workspace.RULES_CAP} characters)"
        if size <= workspace.RULES_CAP
        else f"qa-rules.md is {size} characters: runs read only the first {workspace.RULES_CAP}",
        f"shorten {rules} to {workspace.RULES_CAP} characters or fewer (the rest never reaches the explorer)",
    )


def _check_pillow(out):
    try:
        import PIL

        out.line(True, f"Pillow {PIL.__version__}")
    except ImportError:
        out.line(False, "Pillow (annotated bug images need it)", pillow_fix())


def _check_profile(out, ctx):
    """This config's signed-in browser profile (session.profile_key), owner-only; the old shared `main` one that becomes
    it on the next open; the warm `qa` browser (info: runs reuse it) and a sign-in window left open (a note). Reads only:
    the old profile moves on the next browser open, never here."""
    cfg = ctx.cfg or {}
    profile, stamp = session.profile_dir(cfg), session.signed_in_stamp(cfg)
    legacy = session.legacy_profile(cfg)
    if os.path.isfile(stamp) and os.path.isdir(profile):
        out.line(
            True,
            "signed-in profile present, from /qa-sdet:qa-login (expires with the app's session)" + _signed_in_at(stamp),
        )
    elif legacy is not None and (legacy.parent / ".signed-in").is_file():
        out.line(True, f"signed-in profile present (the old `main` one: it becomes {profile.name} on the next run)")
    else:
        out.line(False, "signed-in browser profile", "run /qa-sdet:qa-login")
    folders = [d for d in (profile.parent, profile, legacy) if d is not None and d.is_dir()]
    if any(d.stat().st_mode & 0o077 for d in folders):  # the sign-in's cookies
        out.line(False, "browser profile folders readable only by you", f"chmod 700 {' '.join(map(str, folders))}")
    if os.name == "nt":  # Windows can't tell what is open
        return
    if session.session_open("qa"):
        minutes = session.idle_timeout_ms(cfg) // 60_000
        until = f"closes after {minutes} idle minutes" if minutes else "stays until closed"
        out.info(f"warm QA browser open (qa): runs reuse it and its sign-in; {until}, or qa-mem session-close")
    if session.session_open("qa-login"):
        out.note(
            "a /qa-sdet:qa-login sign-in window is open and holds the profile",
            "finish /qa-sdet:qa-login (reply done), or qa-mem session-close",
        )


def _signed_in_at(stamp):
    """': signed in <when>' from the stamp `session-check --record` writes (the user's local date and time), or ''."""
    try:
        when = stamp.read_text(encoding="utf-8", errors="replace").strip()[:40]
    except OSError:
        return ""
    return f": signed in {when}" if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", when) else ""


_CLAUDE_DENY_CONFLICT = re.compile(r"^Bash(?:\(\s*(?:\*+|(?:qa-mem|playwright-cli)(?:[\s:*).].*)?)\s*\))?$")
_BROAD_ALLOW_RE = re.compile(
    r"^Bash(?:\(\s*(?::?\*+|(?:qa-mem(?:\s+bug-submit)?|playwright-cli(?:\s+(?:-s=|--session=|-s\s+|--session\s+)qa(?:-login)?)?)(?:\s*:?\*+)?)\s*\))?$"
)


def _no_dup_keys(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate key {k!r}")
        obj[k] = v
    return obj


def _broad_allow_rules(allow):
    """(legacy BROAD_RULES matches, other broad allow rules) in `allow`, deduplicated in order."""
    broad_set = set(BROAD_RULES)
    legacy, other = [], []
    for r in allow:
        if not isinstance(r, str):
            continue
        clean = r.strip()
        if clean in broad_set:
            if clean not in legacy:
                legacy.append(clean)
        elif _BROAD_ALLOW_RE.match(clean) and clean not in other:
            other.append(clean)
    return legacy, other


def _sandbox_excludes(entries, cmd):
    return any(e == "*" or e == cmd or e.startswith((f"{cmd} ", f"{cmd}*", f"{cmd}:")) for e in entries)


def _check_claude_permissions(out, ctx):
    """Claude Code's auto mode runs qa-sdet's commands only with PERMISSION_RULES allowed (setup-permissions writes them);
    other modes ask instead, so missing rules are a note. Any broad allow rule covering qa-mem, playwright-cli or all
    Bash is a FIX: it runs a call the guard can't read unchecked. Also notes conflicting permissions.deny rules and an
    OS sandbox missing playwright-cli/qa-mem exclusions. Read only. Pi has permissions of its own: skipped."""
    if ctx.pi_host:
        return
    path, setup = Path(os.path.expanduser("~/.claude/settings.json")), "qa-mem setup-permissions --apply"
    if not os.path.lexists(path):
        out.note(
            f"Claude Code auto mode: no qa-sdet allow rules ({path} missing)", f"{setup} (only auto mode needs them)"
        )
        return
    if os.path.islink(path) and not os.path.exists(path):
        out.line(
            False,
            f"{path} is a valid settings file (dangling symlink to {os.readlink(path)})",
            f"fix or remove the dangling symlink {path}",
        )
        return
    try:
        settings = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_dup_keys)
        if not isinstance(settings, dict):
            raise ValueError("settings is not an object")
        perms = settings.get("permissions", {})
        if not isinstance(perms, dict):
            raise ValueError("permissions is not an object")
        allow = perms.get("allow", [])
        if not isinstance(allow, list):
            raise ValueError("permissions.allow is not a list")
    except (OSError, ValueError, AttributeError, RecursionError):  # as merge_permissions refuses it
        out.line(False, f"{path} is valid JSON with a permissions.allow list", f"fix {path}: Claude Code reads it too")
        return
    legacy_broad, other_broad = _broad_allow_rules(allow)
    for rule in legacy_broad:  # it runs any matching call unchecked (ADR 0017)
        out.line(False, f"no broad qa-sdet allow rule in {path} (found {rule})", f"{setup} (removes it)")
    for rule in other_broad:
        out.line(
            False,
            f"no broad qa-sdet allow rule in {path} (found {rule})",
            f"remove {rule} from permissions.allow in {path} (runs calls unchecked)",
        )
    missing = [r for r in PERMISSION_RULES if r not in allow]
    if missing:
        out.note(
            f"Claude Code auto mode: {len(missing)} of {len(PERMISSION_RULES)} qa-sdet allow rules missing from {path}",
            f"{setup} (only auto mode needs them)",
        )
    else:
        out.line(True, f"Claude Code auto mode: the qa-sdet allow rules are in {path}")
    deny = perms.get("deny")
    if isinstance(deny, list):
        blocked = [r.strip() for r in deny if isinstance(r, str) and _CLAUDE_DENY_CONFLICT.match(r.strip())]
        if blocked:
            shown = ", ".join(blocked[:3]) + (f" (+{len(blocked) - 3} more)" if len(blocked) > 3 else "")
            out.note(
                f"Claude Code permissions.deny in {path} overrides qa-sdet hook approvals ({shown})",
                f"review or remove those deny entries in {path} so qa-mem and playwright-cli can run",
            )
    sandbox = settings.get("sandbox")
    if isinstance(sandbox, dict) and sandbox.get("enabled") is True:
        raw_ex = sandbox.get("excludedCommands")
        excluded = [e.strip() for e in raw_ex if isinstance(e, str) and e.strip()] if isinstance(raw_ex, list) else []
        missing_ex = [c for c in ("playwright-cli", "qa-mem") if not _sandbox_excludes(excluded, c)]
        if missing_ex:
            out.note(
                f"Claude Code sandbox.enabled is true in {path} without {', '.join(missing_ex)} in "
                "sandbox.excludedCommands (blocks Playwright sockets, browser/ffmpeg, or SQLite writes)",
                f'add "sandbox": {{"excludedCommands": ["playwright-cli", "qa-mem"]}} to {path}',
            )


def _check_project_state(out, ctx):
    """The project's qa-out is a real folder, and its run marker (qa-out/.active, which the guard reads) can be read.
    Never made or changed here."""
    qa_out = ctx.qa_out
    if os.path.islink(qa_out) or (os.path.lexists(qa_out) and not qa_out.is_dir()):  # core.ensure_qa_out refuses it
        out.line(
            False, f"qa-out is a real folder ({qa_out} is a link or a file)", f"move {qa_out} away: runs make it again"
        )
        return
    marker, stop = qa_out / ".active", f"qa-mem marker stop {ctx.project}"
    if os.path.islink(marker):
        out.line(False, "run marker qa-out/.active is a file, not a link", stop)
        return
    if not marker.is_file():
        return
    try:
        m = json.loads(marker.read_text(encoding="utf-8"))
        expires = float(m.get("expires") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        out.note("run marker qa-out/.active can't be read", stop)
        return
    if expires <= time.time():
        out.note("run marker qa-out/.active expired", stop)
    else:
        run = Path(str(m.get("run_dir") or "")).name
        out.info("QA run in progress" + (f" ({run})" if run else ""))


def _check_plugin_log(out, ctx):
    """Trouble the project's plugin log recorded in the last 7 days; nothing when it has none, or no log (read only)."""
    log = ctx.qa_out / plugin_log.LOG_NAME
    if os.path.islink(ctx.qa_out) or not log.is_file():
        return
    events, bad = plugin_log.read_events(ctx.project)
    since = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")  # core.now()'s form
    recent = [e for _, e in events if str(e.get("ts") or "") >= since]

    def of(event_type, **fields):
        return [e for e in recent if e.get("type") == event_type and all(e.get(k) == v for k, v in fields.items())]

    hooks, builds = of("hook_error"), of("notice", kind="build_unreadable")
    denied = of("denial", layer="claude-code")  # Claude Code's own (hooks/denied.py); the guard's are by design
    if bad:
        out.note(f"plugin log has {bad} unreadable line(s) ({log})", "qa-mem plugin-log show")
    if hooks:
        out.note(
            f"plugin log: {len(hooks)} hook error(s) in the last 7 days", "qa-mem plugin-log show --type hook_error"
        )
    if builds:
        latest = core.short(builds[-1].get("detail") or "?", 80)
        out.note(
            f"plugin log: the build read failed {len(builds)} time(s) in the last 7 days (latest: {latest})",
            "check buildSource in the config (qa-mem plugin-log show --type notice)",
        )
    expired = of("notice", kind="session_expired")
    if len(expired) >= 3:  # a sign-in that keeps dying: the IdP's lifetime, or a hand-off that fails
        out.note(
            f"plugin log: the QA sign-in expired {len(expired)} time(s) in the last 7 days",
            "qa-mem plugin-log analyze (recurring_session_expiry says why)",
        )
    if len(denied) >= 3:  # one or two: the user said no
        said = f"plugin log: Claude Code denied {len(denied)} qa-sdet call(s) in the last 7 days"
        if _allow_rules_in_place():  # the classifier's own calls: no allow rule clears them
            out.note(f"{said}, with every qa-sdet allow rule in place", "qa-mem plugin-log show --type denial")
        else:
            out.note(said, "qa-mem setup-permissions --apply (auto mode)")


def _allow_rules_in_place() -> bool:
    """Whether ~/.claude/settings.json allows every PERMISSION_RULES entry (False when unreadable)."""
    try:
        allow = json.loads(Path(os.path.expanduser("~/.claude/settings.json")).read_text(encoding="utf-8"))
        allow = allow["permissions"]["allow"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False
    return isinstance(allow, list) and all(r in allow for r in PERMISSION_RULES)


def _size(n):
    return f"{n} B" if n < 1024 else f"{n // 1024} KB" if n < 1 << 20 else f"{n / (1 << 20):.1f} MB"


def _db_size(db):
    """The DB file's size, and its -wal file's while another session keeps one: shown only, never a FIX (space comes
    back on its own: core.reclaim_space after a bulk forget, journal_size_limit for the -wal)."""
    try:
        wal_n = Path(f"{db}-wal").stat().st_size
    except OSError:  # none, or the last other session closed it just now
        wal_n = 0
    return _size(db.stat().st_size) + (f", -wal {_size(wal_n)}" if wal_n else "")


FTS5_FIX = "use a python3 whose sqlite3 has FTS5 (the distro's python3 normally does)"


@core.record
class DbLook:
    """One look at the memory DB, taken before the checks that need it (the config's stored build, the DB's own)."""

    state: str  # skipped (the config naming it can't be read), absent (not made yet), present, or broken
    problem: str = ""  # broken: the FIX line, and its fix
    fix: str = ""
    stored_build: str | None = None  # the build `qa-mem stale` recorded, as session.stored_build reads it
    pages: int = 0  # the code map's pages and rows
    rows: int = 0
    recent: tuple[str, ...] = ()  # the builds of the newest 3 runs


def _fts5_missing():
    """Why this python3's sqlite3 can't make the search index (FTS5), or "": tried in memory, nothing on disk."""
    try:
        mem = sqlite3.connect(":memory:")
        try:
            mem.execute("CREATE VIRTUAL TABLE probe USING fts5(x)")
        finally:
            mem.close()
    except sqlite3.Error as e:
        return str(e)
    return ""


def _db_fix(db, e):
    said = str(e).lower()
    if "fts5" in said:
        return FTS5_FIX
    if "not a database" in said:
        return f"move {db} away: qa-mem starts a new one, and /qa-sdet:qa-init maps the code again"
    return f"check you can write to {db.parent}"


def _look_at_db(db):
    """The memory DB read without changing it: never created (core.connect makes it on first use), never upgraded. It
    is opened read-write with query_only on, not mode=ro: a read-only connection to a WAL database leaves an empty -wal
    and -shm behind, and this one, the last to close, removes them as every qa-mem call does."""
    if db is None:
        return DbLook("skipped")
    try:
        if not db.is_file():
            if os.path.lexists(db):
                return DbLook("broken", f"memory DB {db} is not a file", f"move {db} away: qa-mem starts a new one")
            missing = _fts5_missing()
            return DbLook("broken", f"memory DB {db} ({missing})", FTS5_FIX) if missing else DbLook("absent")
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)
        try:
            con.execute("PRAGMA query_only=1")
            return _read_db(con, db)
        finally:
            con.close()
    except (OSError, sqlite3.Error) as e:
        return DbLook("broken", f"memory DB {db} ({e})", _db_fix(db, e))


def _read_db(con, db):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, cols in (("bugs", {"last_run", "symptom"}), ("codemap", {"src"})):  # core.connect refuses these
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if have and not cols <= have:
            return DbLook(
                "broken",
                f"memory DB {db}",
                f"{db} is from before qa-sdet 0.4 ({table} lacks {', '.join(sorted(cols - have))}): move it "
                "away; qa-mem starts a new one and /qa-sdet:qa-init maps the code again",
            )
    if "facts_fts" in tables:
        con.execute("SELECT 1 FROM facts_fts LIMIT 0").fetchall()  # sqlite3 without FTS5: no such module
    elif missing := _fts5_missing():
        return DbLook("broken", f"memory DB {db} ({missing})", FTS5_FIX)
    pages, rows = (
        con.execute("SELECT count(DISTINCT page), count(*) FROM codemap").fetchone() if "codemap" in tables else (0, 0)
    )
    recent = (
        tuple(r[0] for r in con.execute("SELECT build FROM runs ORDER BY ts DESC LIMIT 3")) if "runs" in tables else ()
    )
    row = con.execute("SELECT value FROM meta WHERE key='build'").fetchone() if "meta" in tables else None
    build = core.norm_build(row[0]) if row else core.UNKNOWN
    return DbLook(
        "present", stored_build=None if build == core.UNKNOWN else build, pages=pages, rows=rows, recent=recent
    )


# a static server's ETag: two hex numbers, one the file's modified time (nginx "<mtime s>-<size>", Express
# W/"<size>-<mtime ms>", Apache "<size>-<mtime µs>")
_TIME_ETAG_RE = re.compile(r'(?:W/)?"?([0-9a-f]{1,16})-([0-9a-f]{1,16})"?', re.I)


def time_validator(text: str) -> bool:
    """Whether a build read from a header is a static server's ETag: the file's time and size, new on every restart or
    redeploy of the same release."""
    m = _TIME_ETAG_RE.fullmatch(text.strip())
    later = time.time() + 86400
    return m is not None and any(946684800 <= int(g, 16) / unit <= later for g in m.groups() for unit in (1, 1e3, 1e6))


def _note_time_validator(out, cfg, look):
    """A note when the build is read from an `etag` header that memory saw is a file's time (found live: four "builds"
    of one release in six days, each resetting every page's memory). A note, not a FIX: it reads stored builds."""
    listed = cfg.get("buildSource")
    sources = listed if isinstance(listed, list) else [listed]
    if not any(
        isinstance(b, dict) and b.get("type") == "header" and str(b.get("value")).lower() == "etag" for b in sources
    ):
        return
    builds = [b for b in (look.stored_build, *look.recent) if isinstance(b, str)]
    if any(time_validator(p) for b in builds for p in b.split("+")):
        path = urlsplit(str(cfg.get("qaBaseUrl") or "")).path.rstrip("/") + "/"
        out.note(
            "buildSource reads an etag header that is a file's time: every restart or redeploy is a new build",
            "read the app's own page instead: "
            + json.dumps({"buildSource": {"type": "url", "value": path}})[1:-1]
            + " (qa-mem session-check --build twice: one build)",
        )


def _check_memory_db(out, ctx, look):
    """The memory DB opens and its size; the build is being read; the source folders exist; the code map's size."""
    db, cfg = ctx.db, ctx.cfg
    if look.state == "skipped":
        out.info("memory DB not checked: the config naming it can't be read")
        return
    if look.state == "broken":
        out.line(False, look.problem, look.fix)
    else:
        out.line(True, f"memory DB {db} ({_db_size(db) if look.state == 'present' else 'not created yet'})")
    if cfg.get("buildSource") and len(look.recent) == 3 and all(b == core.UNKNOWN for b in look.recent):
        # the states, coverage and locators each run confirms are then stored on `unknown`: they count a week only
        out.line(
            False,
            f"buildSource reads the build (the newest 3 runs all recorded {core.UNKNOWN})",
            "correct buildSource or remove it (without it, record the build by hand: qa-mem stale <build>)",
        )
    _note_time_validator(out, cfg, look)
    paths = _check_source_paths(out, cfg)
    _check_source_paths(out, cfg, "sourceRoots")
    if look.state != "broken":
        if look.rows:
            out.line(True, f"code map: {look.rows} rows on {look.pages} pages")
        else:
            out.info(
                "no code map yet: /qa-sdet:qa-init maps routes, locators, rules and endpoints from your source"
                + (f" ({len(paths)} source folders configured)" if paths else "")
            )
    _check_db_folder(out, db)


def _check_source_paths(out, cfg, key="sourcePaths"):
    """sourcePaths (or sourceRoots: the folders holding sibling repos) lists folders that exist; returns the usable
    entries."""
    paths = cfg.get(key)
    if paths is not None and not (isinstance(paths, list) and all(isinstance(x, str) and x for x in paths)):
        out.line(False, f"{key} is a list of folders", f'e.g. "{key}": ["/home/me/work/app-ui"]')
    paths = [x for x in paths if isinstance(x, str) and x] if isinstance(paths, list) else []
    # not a vulnerability (S6549): a local path the user's own project or config names, not agent data
    gone = [x for x in paths if not os.path.isdir(os.path.expanduser(x))]  # NOSONAR
    if gone:
        out.line(
            False,
            f"{key} folders exist ({', '.join(core.short(x, 60) for x in gone)} not found)",
            "fix the path in the config"
            + (", or run /qa-sdet:qa-init with the right folders" if key == "sourcePaths" else ""),
        )
    return paths


def _check_db_folder(out, db):
    """The DB's folder is the user's alone. Not made yet: core.connect makes it owner-only, in a folder it can write."""
    folder = db.parent
    if not folder.is_dir():
        above = next((p for p in folder.parents if p.is_dir()), None)
        if above is not None and not os.access(above, os.W_OK | os.X_OK):
            out.line(False, f"memory DB folder {folder} can be made", f"check you can write to {above}")
        return
    out.line(folder.stat().st_mode & 0o077 == 0, "memory DB folder readable only by you", f"chmod 700 {folder}")


def run_checks():
    """Every check, in the order doctor prints them, as a report; nothing printed, nothing written. The external probes
    (playwright-cli, acli, pi) run at once while the local checks run here."""
    started = time.monotonic()
    ctx = _context()
    from concurrent.futures import ThreadPoolExecutor

    jobs = _probe_jobs(ctx)
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        probes = {name: pool.submit(_timed, job) for name, job in jobs.items()}
        try:
            look = _look_at_db(ctx.db)
        except Exception as e:  # noqa: BLE001 - reported on the memory DB line; the other checks still run
            look = DbLook("broken", f"memory_db check failed ({type(e).__name__}: {core.short(str(e), 120)})", RERUN)
        local = [
            _section("config", "config", _check_config, ctx, look.stored_build),
            _section("config_optional", "config", _check_config_optional, ctx),
            _section("qa_rules", "project", _check_rules, ctx),
            _section("project_state", "project", _check_project_state, ctx),
            _section("claude_permissions", "tools", _check_claude_permissions, ctx),
            _section("pillow", "runtime", _check_pillow),
            _section("profile", "profile", _check_profile, ctx),
            _section("memory_db", "memory", _check_memory_db, ctx, look),
            _section("plugin_log", "telemetry", _check_plugin_log, ctx),
        ]
    head = [
        _section("python", "runtime", _check_python),
        _section("runtime_tools", "runtime", _check_runtime_tools, ctx),
        _section("playwright_cli", "tools", _check_browser_tool, ctx, probes),
        _section("acli", "tools", _check_acli, ctx, probes),
        _section("pi_host", "tools", _check_pi_host, ctx, probes),
    ]
    return DoctorReport([c for group in (*head, *local) for c in group], (time.monotonic() - started) * 1000)


def doctor(as_json=False):
    """Setup check for a new machine. Prints one line per item (or, as_json, the report as JSON); returns the number of
    problems. The probes run at once, so the slowest timeout bounds it (30 s), well within a skill's Bash call."""
    report = run_checks()
    print(json.dumps(report.to_dict(), indent=2) if as_json else report.format_text())
    return report.problems


# ---------- setup-permissions: allow rules so auto mode doesn't block the plugin's own commands ----------
# Narrow rules only: the guard approves every plain qa-mem and playwright-cli call itself, and a broad rule would run a
# call it can't read unchecked (ADR 0017). Auto mode drops Agent rules and wildcarded interpreter rules.
PERMISSION_RULES = [
    "Bash(playwright-cli --version)",
    "Bash(command -v playwright-cli*)",
    "Bash(acli jira auth status*)",
    "Bash(acli jira workitem view *)",
    "Bash(acli jira workitem search *)",
    "Bash(acli jira workitem comment list *)",  # C8 reads a ticket's comments too
    "Bash(playwright-cli kill-all*)",
    "Bash(playwright-cli close-all*)",  # cleanup after a stuck run (C4)
    "Skill(qa-sdet:*)",
    # every skill/explorer reads it (hosts/URLs, no secrets). Read only: allowedHosts is the guard's trust root, so an
    # auto-allowed Edit/Write would let a prompt-injected agent widen it silently
    "Read(~/.config/qa-sdet/config.json)",
]
BROAD_RULES = ["Bash(qa-mem *)", "Bash(playwright-cli -s=qa *)", "Bash(playwright-cli -s=qa-login *)"]  # before #38


def remaining_broad_rules(path):
    """Broad allow rules in `path`'s permissions.allow that `merge_permissions` leaves for the user to remove by hand."""
    expanded = os.path.expanduser(str(path))
    if expanded.startswith("~") or (os.path.islink(expanded) and not os.path.exists(expanded)):
        return []
    p = Path(os.path.realpath(expanded))
    if not p.is_file():
        return []
    try:
        settings = json.loads(p.read_text(encoding="utf-8"), object_pairs_hook=_no_dup_keys)
        allow = settings.get("permissions", {}).get("allow", [])
        return _broad_allow_rules(allow)[1] if isinstance(allow, list) else []
    except (OSError, ValueError, AttributeError, RecursionError):
        return []


def merge_permissions(path, stamp=None):
    """Append the missing PERMISSION_RULES to permissions.allow of a Claude Code settings file and take out the
    BROAD_RULES; every other key stays. Backs the file up first (exact bytes) and writes atomically. A file that isn't
    usable JSON, has duplicate keys, or is a dangling symlink is refused untouched. Returns (the rules added, the rules
    removed)."""
    if (expanded := os.path.expanduser(str(path))).startswith("~"):
        raise core.BadInput(f"can't find the home folder in {path}; give the full path")
    if os.path.islink(expanded) and not os.path.exists(expanded):
        raise core.BadInput(
            f"setup-permissions: {expanded} is a dangling symlink ({os.readlink(expanded)}); "
            "fix or remove it first, nothing changed"
        )
    path = Path(os.path.realpath(expanded))  # a symlinked settings.json (dotfiles) stays a link
    try:
        raw_bytes = path.read_bytes() if path.exists() else None
        settings = (
            json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_no_dup_keys) if raw_bytes is not None else {}
        )
        if not isinstance(settings, dict):
            raise ValueError("settings is not an object")
        perms = settings.get("permissions", {})
        if not isinstance(perms, dict):
            raise ValueError("permissions is not an object")
        allow = perms.get("allow", [])
        if not isinstance(allow, list):
            raise ValueError("permissions.allow is not a list")
        broad_set = set(BROAD_RULES)
        is_legacy_broad = lambda r: isinstance(r, str) and r.strip() in broad_set
        added = [r for r in PERMISSION_RULES if r not in allow]
        removed = [r for r in allow if is_legacy_broad(r)]
        if not added and not removed:
            return [], []
        settings.setdefault("permissions", {})["allow"] = [r for r in allow if not is_legacy_broad(r)] + added
        data = (json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (
        OSError,
        ValueError,
        AttributeError,
        RecursionError,
    ) as e:  # not JSON, duplicate keys, not an object, no allow list, too deep
        raise core.BadInput(
            f"setup-permissions: {path} isn't valid JSON with a permissions.allow list "
            f"({type(e).__name__}: {core.short(str(e), 120)}); fix it first, nothing changed"
        ) from e
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if raw_bytes is not None:
            bak = path.with_name(f"{path.name}.bak-{stamp or datetime.now().strftime('%Y%m%d%H%M%S')}")  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
            while os.path.lexists(bak):  # two applies in one second, or a planted dangling symlink: never write through
                bak = bak.with_name(bak.name + "x")
            bak_fd = os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_EXCL, path.stat().st_mode & 0o7777)
            with os.fdopen(bak_fd, "wb") as bf:
                bf.write(raw_bytes)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, path.stat().st_mode & 0o7777 if raw_bytes is not None else 0o600)
        os.replace(tmp, path)
    except OSError as e:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        raise core.BadInput(f"setup-permissions: can't write {path} ({e}); nothing changed") from e
    return added, removed
