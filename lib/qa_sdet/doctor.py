"""Browser checks, `doctor` and the `setup-permissions` rules."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import core, plugin_log, session


def installed_browsers(names=core.BROWSERS):
    """{name: (installed, where or how to install)}. chrome and msedge are the system browsers (Playwright's
    channel paths); firefox and webkit are Playwright's own builds: a system Firefox can't be driven."""
    system = {
        "chrome": ("Google Chrome", "/opt/google/chrome/chrome"),
        "msedge": ("Microsoft Edge", "/opt/microsoft/msedge/msedge"),
    }
    pw, out = shutil.which("playwright-cli"), {}
    for name in names:
        if name in system:
            label, path = system[name]
            ok = os.path.isfile(path)
            out[name] = (ok, path if ok else f"install {label} the usual way for this system")
            continue
        loc, why = (
            "",
            "can't check: playwright-cli isn't working (npm i -g @playwright/cli), then install-browser " + name,
        )
        if pw:
            why = f"can't check: `playwright-cli install-browser --dry-run {name}` gave no install location"
            try:
                # not a vulnerability (S6350): an argument list (no shell) from the user's own config, which agents can't write
                dry = subprocess.run(  # NOSONAR
                    [pw, "install-browser", "--dry-run", name],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=30,
                ).stdout
                m = re.search(r"Install location:\s*(.+)", dry)
                loc = m.group(1).strip() if m else ""
            except (subprocess.TimeoutExpired, OSError):
                pass
        # Playwright writes INSTALLATION_COMPLETE last: a folder without it is an interrupted download
        ok = bool(loc) and (Path(loc) / "INSTALLATION_COMPLETE").is_file()
        out[name] = (
            ok,
            f"Playwright build {Path(loc).name}" if ok else f"playwright-cli install-browser {name}" if loc else why,
        )
    return out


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


def _check_browser_tool(line, cfg):
    """playwright-cli runs, and the browser the config names is installed."""
    chosen = cfg.get("browser")
    pw = shutil.which("playwright-cli")
    on_path = bool(pw)
    if pw:  # on PATH isn't enough: a broken install must be fixed too
        try:
            pw = pw if subprocess.run([pw, "--version"], capture_output=True, timeout=15).returncode == 0 else None
        except (subprocess.TimeoutExpired, OSError):
            pw = None
    line(
        bool(pw),
        "playwright-cli runs (--version)" if on_path else "playwright-cli on PATH",
        "reinstall: npm i -g @playwright/cli" if on_path else "npm i -g @playwright/cli",
    )
    if pw:  # runs open the browser the user chose (config `browser`); C1 asks for it from what's installed
        print(f"info playwright-cli client: {session.pw_client_way()}")
        if chosen is None:
            line(
                False,
                "config has browser (chrome, msedge, firefox or webkit)",
                "qa-explore / qa-verify / qa-run / qa-login ask you which installed browser to use (`qa-mem browsers` lists them)",
            )
        elif chosen not in core.BROWSERS:
            line(
                False,
                f"config browser {chosen!r} is one of {', '.join(core.BROWSERS)}",
                "`qa-mem browsers` lists what's installed",
            )
        else:
            ok_b, how = installed_browsers((chosen,))[chosen]
            if how.startswith("can't check"):  # the CLI works; only the lookup failed
                print(f"info browser {chosen}: {how}")
            else:
                line(ok_b, f"browser {chosen} installed" + (f" ({how})" if ok_b else ""), how)


def _check_acli(line):
    """acli is signed in to Jira (optional: without it tickets are pasted)."""
    acli = shutil.which("acli")
    if acli:
        try:
            ok = (
                subprocess.run(
                    [acli, "jira", "auth", "status"],
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                ).returncode
                == 0
            )
        except (subprocess.TimeoutExpired, OSError):
            ok = False
        line(ok, "acli signed in to Jira", "acli jira auth login")
    else:
        print("info no acli: tickets are pasted (optional: install acli)")


def _check_config_required(line, cfg):
    """The config keys every run needs: the app, its URL and hosts, the sign-in host and where the build is read."""
    line(True, f"config {core.CONFIG}")
    missing = [k for k in ("app", "qaBaseUrl", "allowedHosts", "ssoHost") if not cfg.get(k)]
    line(not missing, "config has app, qaBaseUrl, allowedHosts, ssoHost", f"add {missing}")
    bs = cfg.get("buildSource")
    if bs is None or bs == "":  # no build the browser can read: session._read_build takes the stored one
        stored = session.stored_build()
        line(
            bool(stored),
            f"buildSource unset: using the stored build {stored} (qa-mem stale)"
            if stored
            else "buildSource unset and no build stored",
            "add buildSource, or record the build: qa-mem stale <build>",
        )
    else:
        line(
            bool(bs)
            and all(
                isinstance(x, dict)
                and x.get("type") in ("selector", "url", "header")
                and isinstance(x.get("value"), str)
                and bool(x["value"].strip())
                and bool(session.build_js(x, core.allowed_hosts(cfg)))  # a url the build read refuses reads `unknown`
                for x in (bs if isinstance(bs, list) else [bs])
            ),
            "buildSource is {type: selector|url|header, value}, or a list of them (a url on this app's path or allowedHosts)",
            'e.g. {"type": "selector", "value": "footer .version"}',
        )
    hosts = cfg.get("allowedHosts")
    line(
        isinstance(hosts, list) and all(isinstance(h, str) for h in hosts),
        "allowedHosts is a list of hosts",
        'e.g. "allowedHosts": ["qa.example.com"]',
    )
    odd = sorted(
        h
        for h in core.allowed_hosts(cfg)
        if not re.fullmatch(r"[a-z0-9._-]+|::1", h) or h.startswith((".", "-")) or ".." in h
    )  # the guard matches host names only: a leading dot (no_proxy's form) or an empty label matches none
    if odd:
        line(
            False,
            f"allowedHosts entries are host names ({', '.join(core.short(h, 40) for h in odd[:3])} can never match)",
            'just the host, no https://, port or path: "https://qa.example.com:8443/app" -> "qa.example.com"',
        )
    try:
        base_url = urlsplit(str(cfg.get("qaBaseUrl") or ""))
        base, base_host = (base_url.hostname or "").rstrip("."), base_url.netloc.rpartition("@")[2].lower()
    except ValueError:
        base = base_host = ""
    if cfg.get("qaBaseUrl") and not (base and str(cfg["qaBaseUrl"]).lower().startswith(("http://", "https://"))):
        line(False, "qaBaseUrl is a full URL", 'e.g. "qaBaseUrl": "https://qa.example.com"')
    elif base:
        line(
            core.url_allowed(cfg["qaBaseUrl"], core.allowed_hosts(cfg)),  # the guard's rules: what it will let open
            "qaBaseUrl host is in allowedHosts",
            "add the qaBaseUrl host to allowedHosts",
        )
    sso = cfg.get("ssoHost")
    if sso and not (isinstance(sso, str) and re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?\.?", sso.strip())):
        line(
            False,
            "ssoHost is a host name",
            'just the host, no https:// or path: e.g. "ssoHost": "login.microsoftonline.com"',
        )
    elif sso:  # runs compare it with location.host
        line(
            sso.lower().strip().rstrip(".") not in (base.lower(), base_host),
            "ssoHost differs from the qaBaseUrl host",
            "ssoHost is the login provider's host (e.g. login.microsoftonline.com); every run would end BLOCKED",
        )


def _check_config_optional(line, cfg):
    """The optional Jira keys: wrong shapes are named, missing ones are fine."""
    prefix = cfg.get("jiraKeyPrefix")
    if prefix not in (None, ""):  # optional: lets the user type ticket numbers without the project key
        line(
            isinstance(prefix, str)
            and prefix.isascii()
            and bool(re.fullmatch(r"[A-Z][A-Z0-9]+", prefix.strip().upper().rstrip("-"), re.ASCII)),
            "jiraKeyPrefix is a Jira project key",
            'the letters before the ticket number: e.g. "jiraKeyPrefix": "PROJ"',
        )
    temps = cfg.get("releaseTemplates")
    if temps not in (None, []):  # optional: the Jira comment's Release line fills {version} into these
        ok_t = isinstance(temps, list) and all(isinstance(t, str) and "{version}" in t for t in temps)
        line(
            ok_t,
            "releaseTemplates lists release names with {version}",
            'a list such as ["Release-A-{version}"]: the Release line of the Jira comment fills in the fix version',
        )
    ac_field = cfg.get("jiraAcField")
    if ac_field not in (None, ""):
        line(
            isinstance(ac_field, str) and bool(re.fullmatch(r"customfield_\d+", ac_field.strip())),
            "jiraAcField is a Jira custom field id",
            'e.g. "jiraAcField": "customfield_10042"',
        )
    jql = cfg.get("inboxJql")
    if jql not in (None, ""):
        line(
            isinstance(jql, str) and bool(jql.strip()) and "\n" not in jql and "\r" not in jql,
            "inboxJql is a single-line JQL query",
            'e.g. "inboxJql": "status = \\"Ready for QA\\" ORDER BY updated DESC"',
        )
    link = cfg.get("jiraBugLinkType")
    if link in (None, ""):  # optional, and team-specific: never guessed
        print(
            "note jiraBugLinkType not set: filing commands print no command linking a new bug to its story "
            '(set your Jira\'s link type, e.g. "jiraBugLinkType": "Blocks"; `acli jira workitem link type` lists them)'
        )
    else:
        line(
            isinstance(link, str) and bool(link.strip()) and "\n" not in link and "'" not in link,
            "jiraBugLinkType names a Jira link type",
            'e.g. "jiraBugLinkType": "Blocks" (acli jira workitem link type)',
        )
    _check_config_pi(line, cfg)


_PI_ROLES = ("explorer", "mapper")
_PI_THINKING = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}


def _check_config_pi(line, cfg):
    """Optional `pi` config block: subagent model/thinking overrides and Copilot initiator header toggle."""
    pi_cfg = cfg.get("pi")
    if pi_cfg is None:
        return
    if not isinstance(pi_cfg, dict):
        line(False, "pi config is an object", 'e.g. "pi": {"models": {"explorer": "inherit"}}')
        return
    models = pi_cfg.get("models")
    if models is not None:
        ok_m = isinstance(models, dict) and all(
            k in _PI_ROLES and isinstance(v, str) and bool(v.strip()) for k, v in models.items()
        )
        line(
            ok_m,
            "pi.models maps explorer/mapper to model strings",
            'e.g. "pi": {"models": {"explorer": "github-copilot/claude-haiku-4.5"}}',
        )
    thinking = pi_cfg.get("thinking")
    if thinking is not None:
        ok_t = isinstance(thinking, dict) and all(
            k in _PI_ROLES and isinstance(v, str) and v.strip().lower() in _PI_THINKING for k, v in thinking.items()
        )
        line(
            ok_t,
            "pi.thinking maps explorer/mapper to valid thinking levels",
            "valid levels: off, minimal, low, medium, high, xhigh, max",
        )
    init = pi_cfg.get("copilotAgentInitiator")
    if init is not None:
        line(
            isinstance(init, bool),
            "pi.copilotAgentInitiator is a boolean",
            'set true or false in "pi": {"copilotAgentInitiator": true}',
        )


def _check_pi_host():
    """Info-only Pi host readiness when running inside Pi (never fails a Claude-only setup)."""
    if os.environ.get("QA_SDET_HOST") != "pi":
        return
    if not shutil.which("pi"):
        print("info pi CLI not on PATH")
        return
    try:
        ver = subprocess.run(["pi", "--version"], capture_output=True, text=True, errors="replace", timeout=5)
        v = (ver.stdout or "").strip().splitlines()[0] if ver.returncode == 0 and (ver.stdout or "").strip() else "?"
        auth = subprocess.run(
            ["pi", "auth", "check", "--provider", "github-copilot"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
        )
        copilot = (
            "github-copilot ready" if auth.returncode == 0 else "github-copilot not signed in (/login github-copilot)"
        )
        print(f"info pi {v} ({copilot})")
    except (OSError, subprocess.TimeoutExpired):
        print("info pi host detected (version/auth check skipped)")


def _check_rules(line):
    """The project's qa-rules.md as the brief takes it (ops): a symlink is skipped, a long one cut at RULES_CAP."""
    from . import ops

    rules = plugin_log.resolve_project() / "qa-rules.md"
    if os.path.islink(rules):
        line(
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
        line(False, f"qa-rules.md readable ({e.strerror})", f"chmod u+r {rules}")
        return
    line(
        size <= ops.RULES_CAP,
        f"qa-rules.md ({size} of {ops.RULES_CAP} characters)"
        if size <= ops.RULES_CAP
        else f"qa-rules.md is {size} characters: runs read only the first {ops.RULES_CAP}",
        f"shorten {rules} to {ops.RULES_CAP} characters or fewer (the rest never reaches the explorer)",
    )


def _check_pillow_and_profile(line):
    """Pillow, the signed-in browser profile, and the cookie file of older versions."""
    try:
        import PIL

        line(True, f"Pillow {PIL.__version__}")
    except ImportError:
        line(False, "Pillow (annotated bug images need it)", pillow_fix())
    if os.path.isfile(session.signed_in_stamp()) and os.path.isdir(session.profile_dir()):
        line(True, "signed-in profile present, from /qa-sdet:qa-login (expires with the app's session)")
    else:
        line(False, "signed-in browser profile", "run /qa-sdet:qa-login")
    old_state = core.CONFIG.with_name("qa-state.json")  # never opened: it holds cookies
    if os.path.lexists(old_state):
        line(False, f"old cookie file {old_state} (nothing uses it any more)", f"delete {old_state} yourself")


PLUGIN_CODE = (Path(__file__).resolve().parent, Path(__file__).resolve().parents[2] / "hooks")


def _check_bytecode(line, folders=PLUGIN_CODE):
    """Python can cache the plugin's compiled modules: the hooks and qa-mem import them so every tool call reuses the
    cached bytecode; without it each call compiles them again (about 100 ms). PYTHONPYCACHEPREFIX caches elsewhere."""
    if sys.pycache_prefix:
        line(True, f"bytecode cached under {sys.pycache_prefix}")
        return
    if sys.dont_write_bytecode:
        line(
            False,
            "bytecode cache off (PYTHONDONTWRITEBYTECODE or python3 -B): every hook and qa-mem call compiles the "
            "plugin again (about 100 ms each)",
            "unset PYTHONDONTWRITEBYTECODE where Claude Code starts",
        )
        return
    cant = []
    for folder in folders:
        cache = Path(folder) / "__pycache__"
        where = cache if cache.is_dir() else Path(folder)
        if not os.access(where, os.W_OK | os.X_OK):
            cant.append(cache)
    line(
        not cant,
        "bytecode cache writable"
        if not cant
        else f"Python can't write {', '.join(map(str, cant))}: every hook and qa-mem call compiles the plugin again "
        "(about 100 ms each)",
        "chmod u+w " + " ".join(str(c if c.is_dir() else c.parent) for c in cant),
    )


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


def _check_memory_db(line, cfg):
    """The memory DB opens and its size; the build is being read; the source folders exist; the code map's size."""
    con = core.connect()
    n_pages, n_rows = con.execute("SELECT count(DISTINCT page), count(*) FROM codemap").fetchone()
    recent = [r[0] for r in con.execute("SELECT build FROM runs ORDER BY ts DESC LIMIT 3")]
    con.close()
    line(True, f"memory DB {core.db_path()} ({_db_size(core.db_path())})")
    if cfg.get("buildSource") and len(recent) == 3 and all(b == core.UNKNOWN for b in recent):
        # the states, coverage and locators each run confirms are then stored on `unknown`: they count a week only
        line(
            False,
            f"buildSource reads the build (the newest 3 runs all recorded {core.UNKNOWN})",
            "correct buildSource or remove it (without it, record the build by hand: qa-mem stale <build>)",
        )
    paths = cfg.get("sourcePaths") if isinstance(cfg, dict) else None
    if paths is not None and not (isinstance(paths, list) and all(isinstance(x, str) and x for x in paths)):
        line(False, "sourcePaths is a list of folders", 'e.g. "sourcePaths": ["/home/me/work/app-ui"]')
    paths = [x for x in paths if isinstance(x, str) and x] if isinstance(paths, list) else []
    # not a vulnerability (S6549): a local path the user's own project or config names, not agent data
    gone = [x for x in paths if not os.path.isdir(os.path.expanduser(x))]  # NOSONAR
    if gone:
        line(
            False,
            f"sourcePaths folders exist ({', '.join(core.short(x, 60) for x in gone)} not found)",
            "fix the path in the config, or run /qa-sdet:qa-init with the right folders",
        )
    print(
        f"ok   code map: {n_rows} rows on {n_pages} pages"
        if n_rows
        else "info no code map yet: /qa-sdet:qa-init maps routes, locators, rules and endpoints from your source"
        + (f" ({len(paths)} source folders configured)" if paths else "")
    )
    line(
        core.db_path().parent.stat().st_mode & 0o077 == 0,
        "memory DB folder readable only by you",
        f"chmod 700 {core.db_path().parent}",
    )


def doctor():
    """Setup check for a new machine. Prints one line per item; returns the number of problems.
    Subprocess timeouts sum to under 2 minutes (15 + 30 + 30 s) so a skill's Bash call never cuts it off."""
    problems = 0

    def line(ok, what, fix=""):
        nonlocal problems
        problems += not ok
        print(f"{'ok  ' if ok else 'FIX '} {what}" + (f"  -> {fix}" if fix and not ok else ""))

    line(
        sys.version_info >= (3, 9), f"python {sys.version.split()[0]}", "install Python 3.9+ as python3 (hooks need it)"
    )
    cfg, cfg_err = {}, None
    try:
        cfg = core.config(strict=True)
    except (OSError, ValueError) as e:
        cfg_err = e
    _check_browser_tool(line, cfg)
    _check_acli(line)
    _check_pi_host()
    if cfg_err:
        line(
            False,
            f"config {core.CONFIG} ({cfg_err.__class__.__name__})",
            f"fix the JSON ({cfg_err})"
            if isinstance(cfg_err, ValueError)
            else f"make it readable: chmod u+rwx {core.CONFIG.parent}; chmod u+rw {core.CONFIG}"
            if isinstance(cfg_err, PermissionError)
            else "run any qa-sdet skill once; it asks for the values",
        )
    else:
        _check_config_required(line, cfg)
        _check_config_optional(line, cfg)
    _check_rules(line)
    _check_pillow_and_profile(line)
    _check_bytecode(line)
    try:
        _check_memory_db(line, cfg)
    except core.BadInput as e:  # a DB from before 0.4
        line(False, f"memory DB {core.db_path()}", str(e))
    except (OSError, sqlite3.Error) as e:
        line(
            False,
            f"memory DB {core.db_path()} ({e})",
            "use a python3 whose sqlite3 has FTS5 (the distro's python3 normally does)"
            if "fts5" in str(e).lower()
            else f"check you can write to {core.db_path().parent}",
        )
    return problems


# ---------- setup-permissions: allow rules so auto mode doesn't block the plugin's own commands ----------
# Auto mode drops Agent rules and wildcarded interpreter rules (`Bash(python3 *...)`), so qa-mem is allowed as the bare
# command: the plugin's bin/ folder is on the Bash tool's PATH while the plugin is enabled.
PERMISSION_RULES = [
    "Bash(qa-mem *)",
    "Bash(playwright-cli -s=qa *)",
    "Bash(playwright-cli -s=qa-login *)",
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


def merge_permissions(path, stamp=None):
    """Append the missing PERMISSION_RULES to permissions.allow of a Claude Code settings file; every other key stays.
    Backs the file up first and writes atomically. A file that isn't usable JSON is refused untouched.
    Returns the rules added."""
    if (expanded := os.path.expanduser(str(path))).startswith("~"):
        raise core.BadInput(f"can't find the home folder in {path}; give the full path")
    path = Path(os.path.realpath(expanded))  # a symlinked settings.json (dotfiles) stays a link
    try:
        old = path.read_text(encoding="utf-8") if path.exists() else None
        settings = json.loads(old) if old is not None else {}
        allow = settings.get("permissions", {}).get("allow", [])
        if not isinstance(allow, list):
            raise ValueError("permissions.allow is not a list")
        added = [r for r in PERMISSION_RULES if r not in allow]
        if not added:
            return []
        settings.setdefault("permissions", {})["allow"] = allow + added
        data = (json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (
        OSError,
        ValueError,
        AttributeError,
        RecursionError,
    ) as e:  # not JSON, not an object, no allow list, too deep
        raise core.BadInput(
            f"setup-permissions: {path} isn't valid JSON with a permissions.allow list "
            f"({type(e).__name__}: {core.short(str(e), 120)}); fix it first, nothing changed"
        ) from e
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if old is not None:
            bak = path.with_name(f"{path.name}.bak-{stamp or datetime.now().strftime('%Y%m%d%H%M%S')}")  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
            while os.path.lexists(bak):  # two applies in one second, or a planted dangling symlink: never write through
                bak = bak.with_name(bak.name + "x")
            bak_fd = os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_EXCL, path.stat().st_mode & 0o7777)
            with os.fdopen(bak_fd, "wb") as bf:
                bf.write(old.encode("utf-8"))
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, path.stat().st_mode & 0o7777 if old is not None else 0o600)
        os.replace(tmp, path)
    except OSError as e:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        raise core.BadInput(f"setup-permissions: can't write {path} ({e}); nothing changed") from e
    return added
