#!/usr/bin/env python3
"""PreToolUse guard for qa-sdet: a mistake-preventer for QA work (guard_paths.in_scope), not a sandbox. Its rules, as
docs/GUIDE.md "Safety" lists them: 1 Jira stays read-only. 2 The browser goes only to allowedHosts and keeps its session
secrets. 3 Nobody reads the browser profile or writes the data folder. 4 The held
qa-mem commands ask, each only as one plain command. 5 The qa-explorer writes only its run, reads no secret, runs no
inline code, no other agent, no coordinator command, and fetches only from allowedHosts. 6 The qa-mapper reads no secret
and writes only its code map. 7 A plain call made of checked QA tools and read-only filters is approved at once. 8 A
guard error on QA work denies it.

A command it can't read simply ($(…), a backquote, a $ the shell fills in, a heredoc, a subshell, &, |&, process
substitution, another program naming a guarded tool) gets no decision: Claude Code's own permission check decides it,
since setup adds no broad allow rule that would run it unchecked (ADR 0017). Such a form naming the data folder or a
browser profile is denied, and a held command runs only as one plain command. Obfuscation is out of scope."""

import json
import os
import re
import shlex
import sys
from itertools import takewhile
from pathlib import Path

import guard_log
import guard_paths

gp = guard_paths  # the rules below use it on almost every line
REFERENCES = os.path.realpath(Path(__file__).resolve().parent.parent / "references")
MAX_TEXT, TOO_LONG = 100_000, "the command is too long to check; split it"
MEMORY_WORD, JIRA_SUBMIT_WORD, PROFILE_RESET_WORD = "qa-mem removal or setup", "Jira bug creation", "profile reset"
HELD = {
    MEMORY_WORD: "this qa-mem command removes what memory holds or changes Claude Code's settings",
    JIRA_SUBMIT_WORD: "this qa-mem command creates a Jira bug ticket from the draft you reviewed",
    PROFILE_RESET_WORD: "this qa-mem command deletes the signed-in QA browser profile; you sign in again with "
    "/qa-sdet:qa-login",
}
PROFILE_REASON = "the qa-sdet browser profile holds the signed-in QA session; only qa-mem browser-open may use it"
DB_REASON = "{} on the qa-sdet memory DB directory is blocked (only qa-mem writes it)"
RUN_FILES = "the explorer writes only in its run folder: <run-folder>/{bugs,repro,evidence,scratch}/<file> and "
RUN_FILES += "its .data/ logs (its run file through qa-mem case, record and finish); a throwaway file goes in "
RUN_FILES += "<run-folder>/scratch/"
NO_RUN = "; no run is live: the session that called the explorer runs `qa-mem rundir` and `qa-mem dispatch` first "
NO_RUN += "(`qa-mem marker stop` if a stale marker is left)"

# ---------- 1 Jira ----------
ACLI_READ = {"view", "search", "list", "get", "help", "version", "whoami"}
ACLI_WRITE = set(
    "create edit delete transition assign update clone archive unarchive move add remove set import upload logout bulk "
    "restore activate deactivate cancel-delete switch change-owner create-bulk feedback run".split()
)
MCP_JIRA_RE = re.compile(r"^mcp__.*(atlassian|jira|confluence)", re.I)  # server or tool name
MCP_JIRA_READ_RE = re.compile(r"^(batch_)?(get|search|lookup|list|fetch|read|view|download)|^atlassianuserinfo$", re.I)
MCP_WRITE_WORDS = set(
    "create edit update delete remove transition add assign archive unarchive move upload post put patch "
    "write set clone restore replace publish rank invoke run execute send import bulk upsert modify change".split()
)


def acli_action(args):
    """(the command word that decides an acli call, or None; the words before its first option): a flag can't hide
    the word."""
    words = list(takewhile(lambda a: not a.startswith("-"), args))
    read_like = re.compile(r"(list|get|view|search)-[a-z-]+")
    return next((a for a in words if a in ACLI_READ | ACLI_WRITE or read_like.fullmatch(a)), None), words


def check_acli(args, unread=frozenset()):
    """Rule 1: acli's reads, `auth status|login`, help and its version only. A command word the shell fills in
    (`unread`) leaves the call to Claude Code's check."""
    action, words = acli_action(args)
    if action is None and unread & set(words):
        return None
    help_only = len(args) == len(words) + 1 and args[-1] in ("--help", "-h")
    if (
        all(a in ("--version", "-v", "--help", "-h") for a in args)
        or help_only
        or (action and not (set(words) & ACLI_WRITE))
        or words[-2:] in (["auth", "login"], ["auth", "status"])
    ):
        return None
    return "acli write command blocked: qa-sdet only reads Jira and drafts content; the user files it"


def check_jira_mcp(tool):
    """An Atlassian/Jira MCP tool that isn't a read is denied; every other MCP tool passes."""
    name = tool[len("mcp__") :].rpartition("__")[2]
    bare = re.sub(r"^(jira|confluence)_", "", name, flags=re.I)
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", bare)]  # getJiraIssue: get jira issue
    if MCP_JIRA_RE.match(tool) and (not MCP_JIRA_READ_RE.search(bare) or MCP_WRITE_WORDS & set(words[1:])):
        return f"{name} writes to Jira/Confluence; Jira writes are yours: the bug draft ends with the command to run"
    return None


# ---------- 2 the browser ----------
PW_VALUE_OPTS = set("-s --session --browser --config --device --profile --user-data-dir --cdp --endpoint".split())
PW_GLOBAL_FLAGS = {"--raw", "--json", "--headed", "--persistent", "--help", "-h", "--version"}
PW_SOURCES = ("--config", "--cdp", "--endpoint", "--extension")  # a config file or someone else's browser
SECRETS = "it prints session secrets; use requests / response-body, or one header with --raw eval and fetch"
PW_DENY = {
    "attach": "it connects to an unverified browser",
    "run-code": "it runs Node with the page object and can reach the host; use eval (page sandbox)",
    "delete-data": "it deletes the browser profile and with it the QA sign-in",
    "tracing-start": "a trace records every request with its headers and cookies; use requests / response-body",
    "state-save": "it writes the session's cookies to a file; the login lives in the main profile",
    "install": "it writes a workspace config or skills; run it yourself (`! playwright-cli install`)",
    **dict.fromkeys("cookie-list cookie-get request request-headers response-headers".split(), SECRETS),
    **dict.fromkeys("localstorage-list localstorage-get sessionstorage-list sessionstorage-get".split(), SECRETS),
}
PW_DENY_EXPLORER = {  # the user's own session may run these; pages steer the explorer
    **dict.fromkeys(
        "cookie-clear cookie-delete cookie-set localstorage-clear localstorage-delete localstorage-set "
        "sessionstorage-clear sessionstorage-delete sessionstorage-set state-load".split(),
        "it could sign the QA browser out or swap its session (the login lives in the main profile)",
    ),
    "webmcp-call": "it runs a tool the page registered; untrusted page text must not act in the QA session",
    "install-browser": "it downloads a browser; installing one is the user's call",
    "open": "it starts a new browser without the QA sign-in; navigate with goto <full URL>",
}
SECRET_JS = re.compile(
    r"document\s*(\.\s*cookie|\[\s*['\"`]cookie['\"`]\s*\])(?!\s*\.\s*length\b)|cookieStore|\bgetItem\b|"
    r"(local|session)Storage\s*(\[|\.\s*(?!(length|key|setItem|removeItem|clear)\b)\w)|"
    r"(JSON\.stringify|Object\.(values|entries|assign))\s*\(\s*(local|session)Storage|\.\.\.\s*(local|session)Storage"
)
WRITE_JS = re.compile(r"\bXMLHttpRequest\b|\bsendBeacon\b")
METHOD_JS = re.compile(r"(?i)\bmethod[^\w=!]*[:=](?!=)\s*['\"`]\s*(post|put|patch|delete)\b")  # not a comparison
URL_JS = re.compile(r"(?i)(?:https?|wss?)://[^\s'\"`)]+")
# where a script reaches the network or navigates; a URL elsewhere (a comparison, a selector) is only read
NET_JS = re.compile(
    r"\b(fetch|XMLHttpRequest|sendBeacon|WebSocket|EventSource|location)\b|\b(import|open)\s*\(|"
    r"(?<![\w\[-])(src|href)\s*=(?!=)|setAttribute\s*\(\s*['\"`](src|href)['\"`]"
)
# '//host' in a string, a call or after = (src=//host), on its own line: not XPath //td, nor a comment after code
SCHEMELESS_JS = re.compile(r"(?i)[\"'`(=][ \t]*//([a-z0-9][a-z0-9.-]*)(:\d+)?")


def pw_words(args):
    """(the verb, the positional words after it) of a playwright-cli call: an option's value is neither."""
    pos, skip = [], False
    for a in args:
        pos += [] if skip or a.startswith("-") else [a]
        skip = not skip and a in PW_VALUE_OPTS
    return (pos or [""])[0], pos[1:]


def check_eval(js, hosts):
    if SECRET_JS.search(js):
        return "playwright-cli eval reading cookie or web storage values blocked; read key names: Object.keys(localStorage)"
    if WRITE_JS.search(js) or (re.search(r"\bfetch\b", js) and METHOD_JS.search(js)):
        return (
            "playwright-cli eval sending a write (fetch with POST/PUT/PATCH/DELETE, XMLHttpRequest, sendBeacon) is "
            "blocked: make the change through the app's UI; GET fetches and UI form submits are fine"
        )
    if not NET_JS.search(js):
        return None
    named = ["http://" + h + p for h, p in SCHEMELESS_JS.findall(js) if "." in h or h == "localhost" or p]
    bad = next((u for u in URL_JS.findall(js) + named if not gp.host_ok(u, hosts)), None)
    return f"playwright-cli eval references non-allowlisted URL: {bad}" if bad else None


def _pw_pre_verb_bad(args):
    """The first option before playwright-cli's verb that isn't a known global option, or None: minimist accepts
    command options like `--filename /tmp/x` before the verb, whose value would otherwise hide the verb from pw_words."""
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if not a.startswith("-"):
            return None
        opt = a.split("=", 1)[0]
        if opt not in PW_VALUE_OPTS and opt not in PW_GLOBAL_FLAGS:
            return opt
        skip = "=" not in a and opt in PW_VALUE_OPTS
    return None


def check_pw(call, args, unread=frozenset()):
    """Rule 2 for one playwright-cli call. A URL or a file the shell fills in (`unread`), or an unknown option before
    the verb, whose value may hide it, leaves the call to Claude Code's check (but one naming the data folder)."""
    (verb, rest), hosts = pw_words(args), call.hosts()
    if opt := next((a.split("=", 1)[0] for a in args if a.split("=", 1)[0] in PW_SOURCES), None):
        return f"playwright-cli {opt} picks another browser or config; open it with qa-mem browser-open"
    if bad_opt := _pw_pre_verb_bad(args):
        call.block(f"playwright-cli {bad_opt}")
        words = {v for a in args for v in (a, a.split("=", 1)[-1])}
        if any(gp.mentions_data_dir(w) or gp.under(call.real(w), gp.DATA_DIR) for w in words):
            return DB_REASON.format("playwright-cli with an option before its command word")
    if verb in PW_DENY:
        return f"playwright-cli {verb} blocked: {PW_DENY[verb]}"
    if call.explorer and verb in PW_DENY_EXPLORER:
        return f"playwright-cli {verb} blocked for the explorer: {PW_DENY_EXPLORER[verb]}"
    rest = [w for w in rest if w not in unread]
    if bad := next((u for u in rest if verb in ("goto", "open", "tab-new") and not gp.host_ok(u, hosts)), None):
        return f"playwright-cli {verb} to non-allowlisted host: {bad} (allowed: {sorted(hosts)})"
    if call.explorer and verb in ("upload", "drop"):
        files = rest if verb == "upload" else [w for w in opt_value(args, "--path") if w not in unread]
        bases = (call.cwd, os.environ.get("CLAUDE_PROJECT_DIR"))
        roots = {os.path.join(REFERENCES, "upload-fixtures"), *(gp.qa_out_of(b) for b in bases if b)}
        for w in files:
            p = call.real(w)  # its real path: a link out of qa-out/ is out
            secret = is_secret(p, call.secrets(config=False))  # config.json is outside qa-out/ anyway
            if not p or secret or os.path.isdir(p) or not any(gp.under(p, r) for r in roots):
                return (
                    f"playwright-cli {verb} blocked for the explorer: upload only non-secret files in qa-out/ or "
                    "references/upload-fixtures/"
                )
    if verb == "eval":
        return check_eval(" ".join(rest), hosts)
    return None


# ---------- 4 qa-mem; 5 what the explorer runs ----------
EXPLORER_BLOCKED_QAMEM = {  # the user's and the coordinator's qa-mem commands: never the explorer's
    *"bug-status bug-sync inbox stale answer remember forget codemap-forget plugin-log setup-permissions bug-submit "
    "session-reset".split(),  # the user's
    "dispatch",  # these three write the run marker
    "marker",
    "teardown",
    "report",
    "ingest",
    "bug-context",
    "bug-stage",
    "codemap-scan",
    "dup-check",
    "rundir",  # makes and renames run folders
    "trace-out",  # a saved /qa-sdet:qa-plan --trace report's path in qa-out/traces/
    "trace-save",  # /qa-sdet:qa-plan --trace --save persisting trace knowledge to memory
    "login-finish",  # qa-login's hand-off of the sign-in to the warm browser
    "session-close",
}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "busybox"}
INTERP_RE = re.compile(r"python[\d.]*|node|nodejs|perl|ruby|php|deno|bun|lua[\d.]*|tclsh|Rscript|pwsh|osascript")
AGENT_RE = re.compile(r"claude(-code)?|codex|gemini(-cli)?|aider(-chat)?")
NET_TOOLS = set("nc ncat netcat socat telnet ssh scp sftp ftp aria2c".split())


def held(args):
    """The HELD kind of a qa-mem call (its words after `qa-mem`), or None."""
    cmd, words = (args or [""])[0], [a for a in args[1:] if not a.startswith("-")]
    memory = {"forget": words[:1] == ["findings"], "codemap-forget": True, "setup-permissions": "--apply" in args}
    return (
        JIRA_SUBMIT_WORD
        if cmd == "bug-submit"
        else PROFILE_RESET_WORD
        if cmd == "session-reset"
        else MEMORY_WORD
        if memory.get(cmd)
        else None
    )


def check_qamem(call, args):
    """Rule 4 (removals, settings, the profile's reset and Jira's one write ask), and rule 5: the explorer runs no
    coordinator or manual command."""
    cmd, words = (args or [""])[0], [a for a in args[1:] if not a.startswith("-")]
    manual = cmd == "signals" and words[:1] in (["ignore"], ["unignore"])  # the user's
    if call.explorer and (manual or cmd in EXPLORER_BLOCKED_QAMEM):
        return f"qa-mem {cmd} is the coordinator's or the user's; your results go through qa-mem case, record, finish"
    if cmd == "bug-submit" and (call.role or call.marker):  # Jira's one write: the user's, never an agent's or a run's
        return "only you create a Jira ticket (qa-mem bug-submit), in the main session and while no QA run is live"
    if kind := held(args):
        call.hold(kind)
    return None


RUNS_CODE = (
    "the explorer runs no interpreter, shell or script (python, node, bash, eval, sqlite3, a pipe into one): a page it "
    "read could have steered it; use qa-mem, playwright-cli and jq"
)


def runs_code(name):
    return name in ("eval", "source", ".", "sqlite3") or name in SHELLS or bool(INTERP_RE.fullmatch(name))


def check_explorer(seg):
    """Rule 5 for one of the explorer's commands: no inline code, other agent, or fetch from another host."""
    name, args = seg.name, seg.plain
    if runs_code(name):  # no code at all
        return RUNS_CODE
    if AGENT_RE.fullmatch(name):
        return "the explorer starts no other agent session (claude, codex, gemini, aider)"
    if name in NET_TOOLS:
        return f"{name} reaches other machines; the explorer fetches only from the QA app (curl to an allowed host)"
    urls = [a.split("=", 1)[-1] for a in args if re.match(r"(?i)(--url=)?https?://", a)]
    hosts = gp.allowed_hosts() if name in ("curl", "wget") else set()
    if name in ("curl", "wget") and (bad := next((u for u in urls if not gp.host_ok(u, hosts)), None if urls else "-")):
        return f"{name} to non-allowlisted host: {bad} (allowed: {sorted(hosts)}); pass the full URL of the QA app"
    return None


# ---------- 3 paths: what a command reads and changes ----------
SECRET_FILE_RE = re.compile(
    r"(?i)^\.env(?!\.(example|sample|template|dist)$)|\.(pem|key|p12|pfx|jks|keystore|crt|cer|kdbx)$|^secrets?\.(json|ya?ml|env|"
    r"properties|ini|toml|txt|xml)$|^credentials?\.(json|xml|ya?ml|ini|toml|txt)$|"
    r"^id_(rsa|ed25519|ecdsa|dsa)|^\.(npmrc|netrc|pgpass|pypirc|dockercfg)$|^appsettings\.\w+\.json$|"
    r"^secrets?\.(py|rb|php|go|java|kt|cs)$|^credentials?\.(py|rb|php|go)$|^wp-config\.php$"
)
SECRET_HOME_PATHS = (
    ".ssh .aws .azure .config/gcloud .kube .docker .gnupg .password-store .config/gh .git-credentials "
    ".claude/.credentials.json .local/share/keyrings .mozilla .config/google-chrome .config/chromium"
).split()
STREAMS = ("/dev/null", "/dev/stdout", "/dev/stderr")


def secret_roots(config=True):
    """The credentials folders in HOME, the browser profiles, the data folder and (config) the config folder: its
    allowedHosts is no secret, so only the mapper is kept out of it."""
    found = {gp.real(s, gp.home()) for s in SECRET_HOME_PATHS} | gp.profiles() | {gp.DATA_DIR}
    return found | {os.path.realpath(gp.CONFIG.parent)} if config else found


def is_secret(p, roots=None):
    """A key or secret file by name, or a path in a secret folder (secret_roots)."""
    return bool(SECRET_FILE_RE.search(os.path.basename(p))) or any(gp.under(p, r) for r in roots or secret_roots())


def opt_value(args, opt):
    """The values args give `opt` (`--opt value` or `--opt=value`)."""
    parts = [a.partition("=") for a in args]
    return [v if eq else (args[k + 1 : k + 2] or [""])[0] for k, (n, eq, v) in enumerate(parts) if n == opt]


def _cp_mv_parts(args):
    """(sources, destinations) of cp or mv, handling -t DIR, -tDIR, -ft DIR, -ftDIR, --target-directory and --."""
    tdir, pos, skip, after_dd = [], [], False, False
    for a in args:
        if skip:
            tdir.append(a)
            skip = False
        elif after_dd:
            pos.append(a)
        elif a == "--":
            after_dd = True
        elif a == "--target-directory":
            skip = True
        elif a.startswith("--target-directory="):
            tdir.append(a.split("=", 1)[1])
        elif m := re.fullmatch(r"-[a-zA-Z]*?t(.*)", a):  # the first t: what follows it is the folder (-ttest)
            tdir += [m[1]] if m[1] else []
            skip = not m[1]
        elif not a.startswith("-"):
            pos.append(a)
    return (pos, tdir) if tdir else (pos[:-1], pos[-1:])


def changes(name, args):
    """(the paths a command writes, the ones it removes), as words: rm and kin, mv, cp's destination, mkdir, tee,
    touch, truncate, sed -i (its script too when -e or -f may hold it), playwright-cli's --filename and video-start file, and the image of qa-mem evidence and
    console-card."""
    pos = [a for a in args if not a.startswith("-")]
    if name in ("cp", "mv"):
        srcs, dsts = _cp_mv_parts(args)
        return (dsts, srcs) if name == "mv" else (dsts, [])
    return (
        ([], pos)
        if name in ("rm", "rmdir", "unlink", "shred")
        else (_pos_skipping(args, {"-m", "--mode", "-Z", "--context"}), [])
        if name == "mkdir"
        else (pos, [])
        if name in ("tee", "touch", "truncate")
        else (pos[0 if any(re.match(r"-[a-zA-Z]*[ef]|--(expression|file)", a) for a in args) else 1 :], [])
        if name == "sed" and any(re.match(r"-[a-zA-Z]*i|--i", a) for a in args)  # --in: GNU's abbreviation
        else (_pw_writes(args), [])
        if name == "playwright-cli"
        else (_qamem_writes(args), [])
        if name == "qa-mem"
        else ([], [])
    )


def _pos_skipping(args, value_opts):
    """The positional words of args, an option in value_opts taking the next word as its value."""
    pos, skip = [], False
    for a in args:
        pos += [] if skip or a.startswith("-") else [a]
        skip = not skip and a in value_opts
    return pos


def _pw_writes(args):
    """playwright-cli's written paths: every --filename, and video-start's positional file (its only such verb); every
    positional word after it counts, so a stray word before the file can't hide it."""
    video = pw_words(args)[0] == "video-start"
    return opt_value(args, "--filename") + (
        _pos_skipping(args, PW_VALUE_OPTS | {"--fps", "--size"})[1:] if video else []
    )


def _qamem_writes(args):
    """The image qa-mem evidence and console-card write: their first positional word."""
    opts = {
        "evidence": {"--selector", "--locator", "--ref", "--label"},
        "console-card": {"--match"},
    }.get(args[0] if args else "")
    return _pos_skipping(args[1:], opts)[:1] if opts is not None else []


def _lexical(call, w):
    """w from call.cwd with ~ expanded, its folder's real path joined with its own name: a link above it (a symlinked
    workspace) resolves, a link that w itself is stays unfollowed, so callers can refuse it."""
    if not w or len(w) >= 4096:
        return ""
    full = os.path.normpath(os.path.join(call.cwd, os.path.expanduser(w)))
    head, leaf = os.path.split(full)
    return os.path.join(os.path.realpath(head), leaf) if leaf else os.path.realpath(full)


def _has_glob(seg):
    return seg.redir_glob or any(c in w for w in seg.words[seg.i + 1 :] for c in GLOBS.values())


def _dir_for_run(p, run):
    """p is run itself, one of its flat explorer dirs, or inside its scratch/."""
    return p in {run, *(os.path.join(run, d) for d in RUN_RM_DIRS)} or gp.under(p, os.path.join(run, "scratch"))


def _valid_unpinned_run(call, p):
    """The project run folder holding p when no marker pins one, or None."""
    for r in sorted(call.roots, key=len, reverse=True):
        prefix = r.rstrip(os.sep) + os.sep
        if p.startswith(prefix):
            first = p[len(prefix) :].split(os.sep, 1)[0]
            if first and first not in RUN_ROOTS_ONLY:
                return os.path.join(r, first)
    return None


def _explorer_dir_ok(call, w):
    """w is an explorer-creatable dir in its run (pinned, or for deny checks a project run), lexically and really."""
    lex, real = _lexical(call, w), call.real(w)
    if not lex or not real:
        return False
    if call.run:
        return _dir_for_run(lex, call.run) and _dir_for_run(real, call.run)
    run_lex, run_real = _valid_unpinned_run(call, lex), _valid_unpinned_run(call, real)
    return bool(run_lex and run_lex == run_real and _dir_for_run(lex, run_lex) and _dir_for_run(real, run_real))


def _pw_capture_file(call, w):
    """w is a flat, non-symlink, non-directory, non-secret file inside <project|run>/.playwright-cli/."""
    lex, real = _lexical(call, w), call.real(w)
    if not lex or not real or os.path.islink(lex) or os.path.isdir(real):
        return False
    dirs = {os.path.join(r, ".playwright-cli") for r in (call.project, call.run) if r}
    return (
        os.path.dirname(lex) in dirs
        and os.path.dirname(real) in dirs
        and not is_secret(real, call.secrets(config=False))
        and not is_secret(lex, call.secrets(config=False))
    )


def _copy_dst_file(call, src_w, dst_w):
    """dst_w is where the explorer may copy or move src_w: one of its run files or /tmp, or a folder (not a link)
    whose entry for src_w's name is."""
    dst_lex, dst_real, src_real = _lexical(call, dst_w), call.real(dst_w), call.real(src_w)
    if not dst_lex or not dst_real or not src_real or os.path.islink(dst_lex) or os.path.isdir(src_real):
        return False
    if os.path.isdir(dst_real):
        base = os.path.basename(src_real)
        target = os.path.join(dst_real, base)
        return base not in ("", ".", "..") and not os.path.islink(target) and _file_ok(call, target)
    return _file_ok(call, dst_real) and _file_ok(call, dst_lex)


def _file_ok(call, p):
    """p, no folder, is one of the explorer's run files."""
    return not os.path.isdir(p) and run_file(call, p)


def _check_explorer_paths(call, seg, cmd_writes, outs, removes):
    """Rule 5 for the explorer's Bash writes and removals: EXPLORER_FILES parity (plus allowed mkdir dirs,
    copy/move artifact targets, and mv of .playwright-cli/ captures; never cp from a secret)."""
    if any(not run_file(call, call.real(w)) for w in outs):
        return RUN_FILES
    if seg.name == "mkdir":
        if any(not _explorer_dir_ok(call, w) for w in cmd_writes):
            return RUN_FILES
    elif seg.name in ("cp", "mv"):
        srcs, _ = _cp_mv_parts(seg.plain)
        if seg.name == "cp" and any(is_secret(call.real(s), call.secrets(config=False)) for s in srcs):
            return "the explorer reads no secret (.env, keys, credentials, qa-sdet data)"
        if any(not any(gp.under(call.real(s), r) for r in explorer_reads(call)) for s in srcs):
            return "the explorer copies and moves only files of its run, .playwright-cli/ and the plugin's references"
        for w in cmd_writes:
            p = call.real(w)
            dst_ok = (not os.path.isdir(p) and run_file(call, p)) or (
                bool(srcs) and all(_copy_dst_file(call, s, w) for s in srcs)
            )
            if not dst_ok:
                return RUN_FILES
    elif any(not run_file(call, call.real(w)) for w in cmd_writes):
        return RUN_FILES
    for w in removes:
        p = call.real(w)
        rm_ok = (
            (not os.path.isdir(p) and run_file(call, p))
            or (os.path.isdir(p) and scratch_of(call, p) is not None)  # a folder inside scratch/, never scratch/
            or (seg.name == "mv" and _pw_capture_file(call, w))
        )
        if not rm_ok:
            return RUN_FILES
    return None


SQLITE_READ_OPTS = {"-readonly", "-header", "-json", "-line", "-csv"}


def sqlite_read(call, args):
    """`sqlite3 -readonly <db> [sql…]` with no option but SQLITE_READ_OPTS, its SQL naming no file in the data folder:
    the DB opened read-only, the way the 12-02 GATE-1 decision inspects it."""
    opts, pos = [a for a in args if a.startswith("-")], [a for a in args if not a.startswith("-")]
    names = lambda w: gp.mentions_data_dir(w) or gp.under(call.real(w), gp.DATA_DIR)
    return "-readonly" in opts and set(opts) <= SQLITE_READ_OPTS and not any(map(names, pos[1:]))


def check_paths(call, seg):
    """Rules 3 and 5 for one command's paths: no word or redirection in a profile (but `open --profile` with `main` or
    the config's own profile), no write into the data folder or removal of it, and the explorer's writes only to its
    EXPLORER_FILES (or allowed mkdir dirs, copy/move targets)."""
    is_open = seg.name == "playwright-cli" and pw_words(seg.plain)[0] == "open"
    names = ("main", gp.profile_key(gp.config_json())) if is_open else ()
    main = {os.path.join(r, n) for r in gp.profiles() for n in names}
    words = [v for a in [w.translate(PLAIN) for w in seg.words] + seg.outs + seg.ins for v in {a, a.split("=", 1)[-1]}]
    if gp.in_profile(call.cwd) or any(gp.in_profile(p) and p not in main for p in map(call.real, words)):
        return PROFILE_REASON
    raw_writes, raw_removes = changes(seg.name, seg.plain)
    raw_cmd_writes = [w for w in raw_writes if w not in STREAMS]
    raw_outs = [o for o in seg.outs if o not in STREAMS]
    writes = [call.real(w) for w in raw_cmd_writes + raw_outs]
    removes = [call.real(w) for w in raw_removes]
    above = [p for p in removes if p.startswith(gp.home() + os.sep) and gp.ancestor(p, gp.DATA_DIR)]
    sql_db = seg.name == "sqlite3" and (  # only qa-mem writes the data folder's DB; a read-only open is Claude Code's
        gp.mentions_data_dir(" ".join(seg.plain)) or any(gp.under(call.real(w), gp.DATA_DIR) for w in words)
    )
    sql_db = sql_db and not sqlite_read(call, seg.plain)
    if above or sql_db or any(gp.under(p, gp.DATA_DIR) for p in writes + removes):
        return DB_REASON.format(seg.name or "a redirection")
    if call.explorer:
        return _check_explorer_paths(call, seg, raw_cmd_writes, raw_outs, raw_removes)
    return None


# ---------- reading a Bash call ----------
DOLLAR, OUT, IN = "", "", ""  # an expansion, an output and an input redirection, as read_bash marks them
GLOBS = dict(zip("*?[", "", strict=True))  # an unquoted glob (an unquoted { or } is a group)
PLAIN = str.maketrans({DOLLAR: "$", **{v: k for k, v in GLOBS.items()}})
REDIRECT_RE = re.compile(r"&>>|&>|>>|>\||>&|<&|<>|<<|<\(|>\(|>|<")
KEYWORDS = set("if then elif else do while until ! { } fi done esac time coproc".split())
WRAPPERS = {
    "env": ("-u", "--unset", "-C", "--chdir", "-a", "--argv0"),
    "timeout": ("-s", "--signal", "-k", "--kill-after"),
    "sudo": tuple(
        "-u --user -g --group -C --close-from -D --chdir -p --prompt -r --role -t --type -U --other-user "
        "-T --command-timeout -h --host".split()
    ),
    "npx": ("-p", "--package"),
    "nice": ("-n", "--adjustment"),
    "nohup": (),
    "command": (),
    "exec": ("-a",),
    "stdbuf": ("-i", "-o", "-e", "--input", "--output", "--error"),
}


class Segment:
    """One simple command of a Bash call: its words (an expansion marked DOLLAR, an unquoted glob or brace by its
    mark), the files it redirects to and from, the operator before it, and its program past VAR=x, env, timeout, npx."""

    def __init__(self, text, after):
        words, self.outs, self.ins, self.after, self.redir_dollar, self.redir_glob = [], [], [], after, False, False
        tokens = iter(shlex.split(text))
        for w in tokens:
            if w in (OUT, IN):
                raw = next(tokens)
                self.redir_dollar = self.redir_dollar or DOLLAR in raw
                self.redir_glob = self.redir_glob or any(g in raw for g in GLOBS.values())
                (self.outs if w == OUT else self.ins).append(raw.translate(PLAIN))
            else:
                words.append(w)
        self.words, self.i = words, program(words)
        self.name = prog_name(words[self.i].translate(PLAIN)) if self.i is not None else ""
        self.plain = [a.translate(PLAIN) for a in words[self.i + 1 :]] if self.i is not None else []


def program(words):
    """The index of the program in words, past VAR=x assignments, keywords and the WRAPPERS, or None."""
    i, assigns = 0, re.compile(r"[A-Za-z_]\w*\+?=")
    while i < len(words):
        plain = words[i].translate(PLAIN)  # a mark never hides a keyword or a wrapper
        w = prog_name(plain)
        if assigns.match(plain) or plain in KEYWORDS:
            i += 1
        elif w in WRAPPERS:
            start = i
            i += 1
            while i < len(words) and (words[i].startswith("-") or assigns.match(words[i].translate(PLAIN))):
                if w == "command" and re.fullmatch(r"-[a-zA-Z]*[vV][a-zA-Z]*", words[i]):
                    return start  # `command -v`/`-V` only queries PATH
                if w == "env" and words[i].startswith(("-S", "--split-string")):
                    raise ValueError("env -S: its string is a command line")  # read_bash: a form it can't read
                if words[i] == "--":
                    i += 1
                    break
                i += 2 if words[i] in WRAPPERS[w] else 1
            i += w == "timeout"  # its duration
        else:
            return i
    return None


def wrapper_chdir(seg):
    """The folder `env -C DIR` or `sudo -D DIR` runs seg's program in, or None."""
    lead, wrapper = [w.translate(PLAIN) for w in seg.words[: seg.i or 0]], ""
    for k, w in enumerate(lead):
        wrapper = prog_name(w) if prog_name(w) in WRAPPERS else wrapper
        flag = {"env": ("-C", "--chdir"), "sudo": ("-D", "--chdir")}.get(wrapper, ())
        if w in flag and k + 1 < len(lead):
            return lead[k + 1]
        if flag and w.startswith((flag[0], "--chdir=")) and w not in flag:
            return w.split("=", 1)[1] if w.startswith("--") else w[2:]
    return None


def prog_name(word):
    """A program word's name: its basename without `@version`; `@playwright/cli` runs playwright-cli."""
    return "playwright-cli" if word.startswith("@playwright/cli") else re.sub(r"@[^/]*$", "", os.path.basename(word))


def strip_continuations(cmd):
    """cmd without its line continuations (a backslash and a newline, outside single quotes and comments): bash removes
    them before it reads a word, so `$\\<newline>X` is $X. A comment (a # where a word starts) runs to its newline,
    a quote or a backslash in it being text: `# ' \\<newline>cmd` still runs cmd."""
    out, q, i, start = [], None, 0, True
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            gone = cmd[i + 1 : i + 2] == "\n"
            out += [] if gone else [cmd[i : i + 2]]
            start, i = start if gone else False, i + 2
            continue
        if c == "$" and q is None and cmd[i + 1 : i + 2] == "'":  # $'…': a backslash escapes its quote
            end = _ansi_end(cmd, i + 2)
            out.append(cmd[i:end])
            start, i = False, end
            continue
        if c == "#" and q is None and start:
            end = cmd.find("\n", i)
            end = len(cmd) if end < 0 else end
            out.append(cmd[i:end])
            i = end
            continue
        q = (None if c == q else q or c) if c in "'\"" and q in (None, c) else q
        start = q is None and c in " \t\n;&|()<>"
        out.append(c)
        i += 1
    return "".join(out)


def _ansi_end(cmd, k):
    """Where a $'…' string that opens before k ends (past its closing quote): a backslash takes the next character."""
    while k < len(cmd) and cmd[k] != "'":
        k += 2 if cmd[k] == "\\" else 1
    return min(k + 1, len(cmd))


def read_bash(cmd):
    """(segments, kind): the call's simple commands cut at its unquoted ;, &&, ||, | and newlines (Segment), or None
    for a form read here only roughly ($(…), a backquote, a heredoc, a subshell or { group }, &, |&, process
    substitution, an unclosed quote); kind is 'subst' for $(…) / backquote, 'grouped' for &, |&, (…), {…}, <(…), >(…),
    ;;, else ''. cmd has no line continuation (strip_continuations)."""
    parts, buf, q, i, odd, subst, grouped, after, start = [], [], None, 0, False, False, False, "", True
    while i < len(cmd):
        c, nxt, step = cmd[i], cmd[i + 1 : i + 2], 1
        word_start, start = start, False  # a # starts a comment only where a word starts
        if q == "'":
            q = None if c == "'" else q
            buf.append(c)
        elif c == "\\":
            buf.append(nxt if q == '"' and nxt in "$`" else cmd[i : i + 2])  # "\$" is a plain $ to bash
            step = 2
        elif c == "`" or (c == "$" and nxt == "("):
            odd = subst = True
        elif c == "$" and nxt == "'" and not q:  # $'…' is an expansion (an escape) to the guard, read whole
            buf.append(DOLLAR)
            step = _ansi_end(cmd, i + 2) - i
        elif c == "$" and nxt == "$":  # the shell's pid: a second $ that would open $'…' to a reader
            odd = True
            buf.append(DOLLAR)
            step = 2
        elif c == "$" and nxt == "{":
            end = cmd.find("}", i)
            odd = odd or not re.match(r"\$\{[A-Za-z_]\w*\}", cmd[i:])  # ${x:-…} holds words of its own
            buf.append(DOLLAR)
            step = (end if end >= 0 else len(cmd)) - i + 1
        elif c == "$" and re.match(r"[\w@*#?$!-]" if q else r"[\w@*#?$!'\"-]", nxt):
            buf.append(DOLLAR)
        elif q == '"' or c in "'\"":
            q = None if c == q else q or c
            buf.append(c)
        elif c == "#" and word_start:  # a comment, to the line's end
            end = cmd.find("\n", i)
            step = (end if end >= 0 else len(cmd)) - i
        elif c in " \t":
            buf.append(c)
            start = True
        elif c in GLOBS:
            buf.append(GLOBS[c])
        elif c in "{}":
            odd = grouped = True  # a brace group, as a subshell: read only roughly
            buf.append(c)
        elif c in "<>" or cmd[i : i + 2] == "&>":
            m = REDIRECT_RE.match(cmd, i)
            op = m.group(0) if m else c
            fd = re.match(r"\s*(\d+|-)(?=[\s;&|)]|$)", cmd[i + 2 :]) if op in (">&", "<&") else None
            k = len(buf)
            while k and buf[k - 1].isdigit():
                k -= 1
            if k == 0 or buf[k - 1][-1:] in " \t":  # the fd number in front: 2>&1, 2>/dev/null
                del buf[k:]
            odd = odd or op in ("<<", "<(", ">(")
            grouped = grouped or op in ("<(", ">(")
            buf.append("" if fd else f" {IN if op in ('<', '<&') else OUT} ")
            step, start = len(op) + (len(fd.group(0)) if fd else 0), True  # `>#x`: a comment to bash
        elif c in ";\n|&()":
            op = cmd[i : i + 2] if cmd[i : i + 2] in ("&&", "||") else c
            if op in ("&", "(", ")") or cmd[i : i + 2] in ("|&", ";;"):
                odd = grouped = True
            parts.append(("".join(buf), after))
            buf, after, step, start = [], op, len(op), True
        else:
            buf.append(c)
        i += step
    parts.append(("".join(buf), after))
    kind = "subst" if subst else "grouped" if grouped else ""
    if odd or q or any(not parts[k][0].strip() and parts[k + 1][1] in ("&&", "||", "|") for k in range(len(parts) - 1)):
        return None, kind
    try:
        return [Segment(t, a) for t, a in parts if t.strip()], kind
    except (ValueError, StopIteration):
        return None, kind


def _cd_target(call, args):
    """(resolved directory or None when unknown/invalid, ok_to_approve) for a `cd` command."""
    i = 0
    while i < len(args) and args[i] in ("-L", "-P", "-e", "-@"):
        i += 1
    if i < len(args) and args[i] == "--":
        i += 1
    rest = args[i:]
    if len(rest) > 1 or (rest and rest[0].startswith("-") and rest[0] != "-"):
        return None, False
    if not rest:
        return gp.home(), True
    if rest[0] == "-":
        return call.oldpwd, call.oldpwd is not None
    return call.real(rest[0]), True


# ---------- 7 approval: a closed grammar ----------
COUNT, NUM, ANY = r"[+-]?\d+[bkmKM]?", r"\d+", r"(?s:.*)"
# a pipe filter's grammar: (short flags, {short option: value}, {long option: value or None for a flag}, operands)
# operands: "pipe" reads only its input; "files" its input or run files (Category D); "file" at most one run file
FILTERS = {
    "head": ("qv0123456789", {"n": COUNT, "c": COUNT}, {"lines": COUNT, "bytes": COUNT, "quiet": None}, "files"),
    "tail": ("qv0123456789", {"n": COUNT, "c": COUNT}, {"lines": COUNT, "bytes": COUNT, "quiet": None}, "files"),
    "wc": ("lwcLm", {}, {"lines": None, "words": None, "bytes": None, "chars": None}, "files"),
    "cat": ("n", {}, {}, "files"),
    "grep": (
        "invcEFoqwxhH",
        {"A": NUM, "B": NUM, "C": NUM, "m": NUM, "e": ANY},
        {"context": NUM, "max-count": NUM, "ignore-case": None, "count": None, "line-number": None, "regexp": ANY},
        "files",
    ),
    "jq": ("rceSMsRn", {}, {}, "file"),
    "cut": ("s", {"c": r"[\d,-]+", "f": r"[\d,-]+", "d": ANY}, {}, "pipe"),
    "tr": ("sdctC", {}, {}, "pipe"),
    "sort": ("urnfbdiMcVh", {"t": ANY, "k": r"[\w.,]+"}, {}, "pipe"),
    "uniq": ("cduiz", {"f": NUM, "s": NUM, "w": NUM}, {}, "pipe"),
}
JQ_BAD = re.compile(r"(?<!\.)\b(env|import|include|modulemeta|ENV)\b|[#\n]")  # the environment, a module, a comment
TEXT_TOOLS = {"true", ":", "pwd", "echo", "printf", "date", "command", "basename", "dirname", "seq"}  # read no file
READ_ONLY = TEXT_TOOLS | set(FILTERS) | {"ls"}
SED_PRINT_RE = re.compile(r"\d+(,\d+)?p")  # sed's one approved script: a line or a range printed, nothing run
GUARDED_TOOLS = ("playwright-cli", "acli", "qa-mem")


def parse_args(spec, args):
    """(options, operands) of a filter's args by its FILTERS grammar, or None: an option it doesn't name (a GNU
    abbreviation included: names match whole), a flag cluster with another letter, or a value that doesn't fit."""
    shorts, valued, longs, _ = spec
    opts, ops, it = [], [], iter(args)
    for a in it:
        if a == "--":
            ops += list(it)
        elif a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            if name not in longs or (longs[name] is None) == bool(eq):
                return None
            val = val if eq or longs[name] is None else next(it, None)
            if val is not None and not re.fullmatch(longs[name], val):
                return None
            opts.append((name, val))
        elif a.startswith("-") and a != "-":
            for k, c in enumerate(a[1:], 2):
                if c in valued:
                    val = a[k:] or next(it, None)
                    if val is None or not re.fullmatch(valued[c], val):
                        return None
                    opts.append((c, val))
                    break
                if c not in shorts:
                    return None
                opts.append((c, None))
        else:
            ops.append(a)
    return opts, ops


def run_read(call, w, folder=False):
    """w is a file (with folder, or a folder) the guard approves a read of: in the run (any run of the project when
    no marker pins one) or a .playwright-cli/ capture folder, as written and really; never a link, a secret, ~+, ~- or
    ~user."""
    lex, real = _lexical(call, w), call.real(w)
    if re.match(r"~[^/]", w) or not lex or not real or os.path.islink(lex) or (os.path.isdir(real) and not folder):
        return False
    secrets = call.secrets(config=False)
    pw = {os.path.join(r, ".playwright-cli") for r in (call.project, call.run) if r}
    inside = lambda p: call.in_run(p) or p in pw or os.path.dirname(p) in pw
    return inside(lex) and inside(real) and not is_secret(real, secrets) and not is_secret(lex, secrets)


def sed_print(seg):
    """`sed -n 'N[,M]p' [file…]`: a line or a range printed, a script that runs, reads or writes nothing more."""
    w = seg.plain
    return len(w) >= 2 and w[0] == "-n" and bool(SED_PRINT_RE.fullmatch(w[1])) and not any(a[:1] == "-" for a in w[2:])


def sed_ok(call, seg):
    """A sed_print command whose files are run reads (run_read), or for the explorer, the plugin's references."""
    if not sed_print(seg):
        return False
    files = seg.plain[2:]  # one or more: piped input is not approved (the user's choice, #34)

    def ref(w):
        lex, real = _lexical(call, w), call.real(w)
        on = lex and real and gp.under(lex, REFERENCES) and gp.under(real, REFERENCES)
        return bool(on) and not os.path.islink(lex) and os.path.isfile(real)

    return bool(files) and all(run_read(call, w) or (call.explorer and ref(w)) for w in files)


def filter_ok(call, seg):
    """A FILTERS command: its flags allowlisted, its operands its input or run files (run_read), jq's program free of
    JQ_BAD."""
    parsed = parse_args(FILTERS[seg.name], seg.plain)
    if parsed is None:
        return False
    opts, ops = parsed
    piped = seg.after == "|" or bool(seg.ins)
    if seg.name == "tr":
        return piped and 1 <= len(ops) <= 2
    if seg.name in ("grep", "jq"):  # the pattern or program: its -e values, else its first operand
        pats = [v for k, v in opts if k in ("e", "regexp")] if seg.name == "grep" else []  # jq's -e is a flag
        if not pats:
            if not ops:
                return False
            pats, ops = ops[:1], ops[1:]
        if seg.name == "jq" and JQ_BAD.search(pats[0]):
            return False
    kind = FILTERS[seg.name][3]
    if not ops:
        return piped
    return kind != "pipe" and (kind == "files" or len(ops) == 1) and all(run_read(call, w) for w in ops)


def text_ok(seg):
    """A TEXT_TOOLS command with the words it takes: plain text, a date's own options, `command -v NAME`."""
    w = seg.plain
    if seg.name in ("true", ":"):
        return not w
    if seg.name == "pwd":
        return w in ([], ["-P"], ["-L"])
    if seg.name in ("echo", "printf"):
        return seg.name == "echo" or not (w[:1] and w[0].startswith("-"))  # printf -v sets a variable
    if seg.name == "command":
        return len(w) == 2 and w[0] in ("-v", "-V") and "/" not in w[1]
    if seg.name in ("basename", "dirname"):
        return 1 <= len(w) <= 2 and not any(a.startswith("-") for a in w)
    if seg.name == "seq":
        return 1 <= len(w) <= 3 and all(re.fullmatch(r"-?\d+(\.\d+)?", a) for a in w)
    it = iter(w)  # date: never -f (a file), -s (the clock), -r (a file's time)
    for a in it:
        if a in ("-d", "--date"):
            a = next(it, None)
            if a is None:
                return False
        elif not re.fullmatch(r"-[uR]+|--(utc|rfc-email)|-I[a-z]*|--iso-8601(=[a-z]+)?|--date=.*|\+.*", a, re.S):
            return False
    return True


RUN_RM_DIRS = ("scratch", "bugs", "repro", "evidence")  # the explorer's own files it may remove (a draft it drops)


def _rm_file_ok(call, w):
    """w is a file the explorer may remove: in its run's bugs/, repro/, evidence/ or scratch/ (any depth), as written
    and as its real path (never through a link out), never a folder."""
    lex, real = _lexical(call, w), call.real(w)
    return bool(
        lex
        and real
        and not os.path.isdir(real)
        and all(run_file(call, x) and os.path.basename(os.path.dirname(x)) != ".data" for x in (lex, real))
    )


def _rm_ok(call, w, folders):
    """w is a file the explorer may remove (_rm_file_ok), or with folders, a folder inside its run's scratch/ (never
    scratch/ itself, never a link)."""
    lex, real = _lexical(call, w), call.real(w)
    folder = folders and lex == real and os.path.isdir(real) and scratch_of(call, real) is not None
    return folder or _rm_file_ok(call, w)


def run_rm(call, seg):
    """The explorer's rm [-f] [-r] of its own files (_rm_ok)."""
    flags = [a for a in seg.plain if a.startswith("-")]
    files = [a for a in seg.plain if not a.startswith("-")]
    if not files or not all(re.fullmatch(r"-[frR]+|--(force|recursive)", f) for f in flags):
        return False
    folders = any(re.fullmatch(r"-[fR]*[rR][frR]*|--recursive", f) for f in flags)
    return all(_rm_ok(call, w, folders) for w in files)


def run_mkdir(call, seg):
    """The explorer's mkdir [-p] of its run folder, flat artifact dirs or folders under scratch/."""
    flags = [w for w in seg.plain if w.startswith("-")]
    dirs = [w for w in seg.plain if not w.startswith("-")]
    return bool(dirs) and all(f in ("-p", "--parents") for f in flags) and all(_explorer_dir_ok(call, w) for w in dirs)


def _src_ok(call, w):
    """w is a file the explorer may copy or move: its run files or a .playwright-cli/ capture; no secret, link or
    folder."""
    lex, real, secrets = _lexical(call, w), call.real(w), call.secrets(config=False)
    if not lex or not real or os.path.islink(lex) or os.path.isdir(real) or is_secret(real, secrets):
        return False
    return not is_secret(lex, secrets) and (all(_file_ok(call, x) for x in (lex, real)) or _pw_capture_file(call, w))


def run_copy_move(call, seg):
    """The explorer's cp/mv [-f] [-n] of files _src_ok takes to one of its run files or a folder of them."""
    if not all(re.fullmatch(r"-[fn]+|--(force|no-clobber)", a) for a in seg.plain if a.startswith("-")):
        return False
    pos = [a for a in seg.plain if not a.startswith("-")]
    srcs, dst = pos[:-1], pos[-1:]
    return bool(srcs) and all(_src_ok(call, s) and _copy_dst_file(call, s, dst[0]) for s in srcs)


def run_tee(call, seg):
    """The explorer's tee [-a] to its own run files."""
    flags = [w for w in seg.plain if w.startswith("-")]
    files = [w for w in seg.plain if not w.startswith("-")]
    ok = lambda w: (
        not os.path.islink(_lexical(call, w)) and _file_ok(call, call.real(w)) and _file_ok(call, _lexical(call, w))
    )
    return bool(files) and all(f in ("-a", "--append") for f in flags) and all(map(ok, files))


def approvable(call, seg):
    """Rule 7 for one command, a closed grammar: its program first, no word the shell fills in, no glob, input only
    from a run file, output only to a run file (EXPLORER_FILES for a pinned explorer); and then a checked
    playwright-cli call, qa-mem, a read of acli, sleep up to 30, a TEXT_TOOLS command, a FILTERS command, ls of the
    run, or the pinned explorer's rm, mkdir, cp/mv or tee of its own files. Anything else is the host's to decide."""
    outs = [call.real(o) for o in seg.outs if o not in STREAMS]
    outs_ok = (
        not outs or (call.run is not None and all(run_file(call, o) for o in outs))
        if call.explorer
        else all(map(call.in_run, outs))
    )
    if seg.i != 0 or seg.redir_dollar or DOLLAR in "".join(seg.words) or _has_glob(seg) or not outs_ok:
        return False
    first = seg.words[0].translate(PLAIN)
    if "/" in first and not (seg.name == "qa-mem" and call.real(first) == gp.PLUGIN_QA_MEM):
        return False  # a program by its path may be any file of that name: only a bare name is approved
    if any(w.startswith(("~+", "~-")) for w in [*seg.plain, *seg.outs, *seg.ins]):
        return False  # bash's $PWD and $OLDPWD, not folders named so
    if not all(run_read(call, i) for i in seg.ins):
        return False
    name, words = seg.name, seg.plain
    if name in ("playwright-cli", "qa-mem"):
        return not (call.explorer and call.run is None and changes(name, words)[0])
    if name == "acli":  # checked already: a read, auth, help or the version; never a sign-in or a browser
        return acli_action(words)[0] not in ACLI_WRITE and not {"--web", "login"} & set(words)
    if name == "sleep":
        return len(words) == 1 and bool(re.fullmatch(r"\d+(\.\d+)?", words[0])) and float(words[0]) <= 30
    if name in TEXT_TOOLS:
        return text_ok(seg)
    if name in FILTERS:
        return filter_ok(call, seg)
    if name == "sed":
        return sed_ok(call, seg)
    if name == "ls":
        flags, targets = [w for w in words if w.startswith("-")], [w for w in words if not w.startswith("-")]
        return all(re.fullmatch(r"-[la1htrS]+", f) for f in flags) and all(
            run_read(call, w, folder=True) for w in targets or [call.cwd]
        )
    pinned = call.explorer and call.run is not None
    edits = {"rm": run_rm, "mkdir": run_mkdir, "cp": run_copy_move, "mv": run_copy_move, "tee": run_tee}
    return pinned and name in edits and edits[name](call, seg)


# ---------- one call ----------
class Call:
    """One tool call being decided: who makes it, where, its run marker, and what it is held for or kept from."""

    def __init__(self, data):
        self.cwd, self.oldpwd, self.role = gp.cwd_of(data), None, gp.agent_role(data)
        _, marker = gp.marker_of(data)
        self.explorer, self.marker = self.role in gp.EXPLORERS, marker or {}
        run, project = self.marker.get("run_dir"), os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or self.cwd)
        self.run = os.path.realpath(run) if isinstance(run, str) and run else None
        self.project = project if project not in ("/", gp.home()) else None  # the files a filter may read
        self.roots = gp.run_roots({self.cwd, os.environ.get("CLAUDE_PROJECT_DIR")})
        self.approve, self.blocker, self.ask = True, None, None
        self._read: dict = {}  # allowedHosts and the secret folders, read once a call (every segment asks)

    def hosts(self):
        return self._read.setdefault("hosts", gp.allowed_hosts())

    def secrets(self, config=True):
        key = f"secrets {config}"
        if key not in self._read:
            self._read[key] = secret_roots(config)
        return self._read[key]

    def real(self, p):
        return gp.real(p, self.cwd) if len(p) < 4096 else ""

    def in_run(self, p):
        """p is in the marker's run folder, or with none, in a run folder of the project."""
        if self.run:
            return gp.under(p, self.run)
        firsts = [p[len(r) + 1 :].split(os.sep) for r in self.roots if p.startswith(r + os.sep)]  # never qa-out's own
        return any(len(f) > 1 and f[0] not in RUN_ROOTS_ONLY and not f[0].startswith(".") for f in firsts)

    def block(self, what):
        """No approval; `what` (a program) is the first that kept it, which PostToolUse names to the explorer."""
        self.blocker, self.approve = self.blocker if not self.approve else what, False

    def hold(self, word):
        """The user is asked (HELD says why): never left undecided, since an allow rule would run it unprompted."""
        self.block(word)
        self.ask = self.ask or word


HOLD_ALONE = (
    "this qa-mem command asks you first, so it runs only as its own plain command (`qa-mem forget findings`, "
    "`qa-mem bug-submit '<project>' '<staged.json>' --confirm-hash <hash>`), with no wrapper, operator, loop, "
    "redirection, group, $ or other program around it: Claude Code's own check could run any other form unasked"
)
# the held commands' words, as the shell reads the call: a call naming one is that one plain command, or names it as text
HELD_TEXT = (
    re.compile(r"bug-submit|codemap-forget|session-reset"),
    re.compile(r"(?<![\w-])forget(?![\w-]).*?findings|findings.*?(?<![\w-])forget(?![\w-])", re.S),
    re.compile(r"setup-permissions.*?--apply|--apply.*?setup-permissions", re.S),
)


def hold_ok(call, cmd, segs):
    """A call naming a held command (HELD_TEXT) is that one plain command, or names it only as text: then every command
    is a plain qa-mem one that holds nothing, or a read-only filter (read_only)."""
    plugin = lambda s: "/" not in s.words[0] or call.real(s.words[0].translate(PLAIN)) == gp.PLUGIN_QA_MEM
    holds = [s for s in segs or [] if s.name == "qa-mem" and held(s.plain)]
    if holds:
        s, bare = holds[0], re.sub(r"'[^']*'", "", cmd)
        alone = len(segs) == 1 and s.i == 0 and plugin(s) and not (s.outs or s.ins)
        return alone and not re.search(r"[&|;<>(){}`$\n\\]", bare)
    return bool(segs) and all(
        s.i == 0
        and not s.redir_dollar
        and DOLLAR not in "".join(s.words)
        and (plugin(s) if s.name == "qa-mem" else s.name in READ_ONLY and (approvable(call, s) or read_only(s)))
        for s in segs
    )


def read_only(seg):
    """A FILTERS or TEXT_TOOLS command whose flags its grammar takes: whatever files it reads, it runs nothing."""
    return (seg.name in TEXT_TOOLS and text_ok(seg)) or (
        seg.name in FILTERS and parse_args(FILTERS[seg.name], seg.plain) is not None
    )


def names_code(call, seg):
    """The explorer's command names an interpreter in a program that may run it (time -p, xargs, env -S): any program
    but a guarded tool, a read-only one (READ_ONLY) or an approved sed."""
    if (
        not call.explorer
        or seg.name in GUARDED_TOOLS
        or seg.name in READ_ONLY
        or (seg.name == "sed" and sed_ok(call, seg))
    ):
        return False
    return any(runs_code(prog_name(w.translate(PLAIN))) for w in seg.words if w != ".")  # `.`: a folder here


def check_bash(call, cmd):
    if re.search("[\ue000-\ue005]", cmd):  # the reader's own marks: a word holding one would be misread
        return "a private-use character (U+E000-U+E005) in a call: spell it in plain text"
    if any((c < " " and c not in "\t\n") or c == "\x7f" for c in cmd):  # shlex splits a word at \r, bash doesn't
        return "a control character (a carriage return, an escape) in a call: the guard and bash would read it apart"
    raw, cmd = cmd.replace("\\\n", ""), strip_continuations(cmd)
    segs, kind = read_bash(cmd)
    if any(r.search(gp.as_read(cmd)) for r in HELD_TEXT) and not hold_ok(call, cmd, segs):
        return HOLD_ALONE
    if segs is None:  # a form read only roughly: Claude Code's check, denied only when it names what the rules keep
        call.block("$(…)" if kind == "subst" else "a form the guard doesn't read")
        texts = (cmd, gp.as_read(cmd), raw, gp.as_read(raw))  # raw: every continuation gone, wherever it stood
        if any(map(gp.mentions_profile, texts)):
            return PROFILE_REASON
        if any(map(gp.mentions_data_dir, texts)):
            return DB_REASON.format("a command the guard can't read")
        if call.explorer:
            return "the explorer runs plain commands joined with ;, &&, || or |: no group, subshell, heredoc, & or $(…)"
        return None
    for seg in segs:
        word = seg.words[seg.i].translate(PLAIN) if seg.i is not None else ""
        if seg.name == "qa-mem" and "/" in word and call.real(word) != gp.PLUGIN_QA_MEM:
            seg.name = ""  # a script of that name, not the plugin's
        name = seg.name
        unread = {w.translate(PLAIN) for w in seg.words[(seg.i or 0) + 1 :] if DOLLAR in w}  # the shell fills these in
        if names_code(call, seg):
            return RUNS_CODE
        chdir, saved = wrapper_chdir(seg), call.cwd
        call.cwd = call.real(chdir) if chdir else call.cwd  # its paths are read from where it runs
        r = (
            (call.explorer and check_explorer(seg))
            or (name == "playwright-cli" and check_pw(call, seg.plain, unread))
            or (name == "acli" and check_acli(seg.plain, unread))
            or (name == "qa-mem" and check_qamem(call, seg.plain))
            or check_paths(call, seg)
        )
        call.cwd = saved
        if r:
            return r
        if not approvable(call, seg):
            call.block(name or (seg.words[0] if seg.words else "a redirection"))
        if name == "cd":
            target, _ = _cd_target(call, seg.plain)
            if target is not None and os.path.isdir(target):  # a cd that fails leaves bash where it was
                call.oldpwd, call.cwd = call.cwd, target
            else:
                call.block("cd")
    return None


# ---------- 3, 5, 6, 7 the file tools ----------
EXPLORER_FILES = {
    "bugs": r"[^/]+",
    "repro": r"[^/]+",
    "evidence": r"[^/]+",  # agents/qa-explorer.md "Files you write"
    "scratch": r"[^/]+",  # a snapshot to grep, a throwaway screenshot, at any depth (scratch_of): teardown empties it
    ".data": r"(requests|console)-[^/]+\.log|map-\d+\.png",  # never run-<slug>.json: qa-mem writes it
}
CODE_MAP_RE = re.compile(r"code-map-(frontend|backend|tests)(-\d+)?\.json")


# lib's core.RUN_ROOTS_ONLY (tests/test_guard.py LibMirrorsGuard pins the two): qa-out's folders that are no run
RUN_ROOTS_ONLY = ("runs", "tickets", "archive", "init", "traces", "bug-drafts")


def _is_run(call, d):
    """d is the marker's run folder, or with none, a run folder of the project."""
    return d == call.run if call.run else os.path.dirname(d) in call.roots and os.path.basename(d) not in RUN_ROOTS_ONLY


def scratch_of(call, p):
    """The run's scratch/ folder p lies inside (at any depth, never the folder itself), or None."""
    d = os.path.dirname(p)
    while d != os.path.dirname(d):
        if os.path.basename(d) == "scratch" and _is_run(call, os.path.dirname(d)):
            return d
        d = os.path.dirname(d)
    return None


def run_file(call, p):
    """One of the explorer's files (EXPLORER_FILES, scratch/ at any depth) in the marker's run folder, or with none, in
    a run of the project."""
    sub = os.path.dirname(p)
    name = EXPLORER_FILES.get(os.path.basename(sub))
    flat = bool(name and re.fullmatch(name, os.path.basename(p)) and _is_run(call, os.path.dirname(sub)))
    return flat or scratch_of(call, p) is not None


def explorer_reads(call):
    """The folders the explorer reads, a black box that never reads the source: its run (any run of the project when
    no marker pins one), the browser's .playwright-cli/ captures and the plugin's references."""
    pw = {os.path.join(r, ".playwright-cli") for r in (call.project, call.run) if r}
    return {*({call.run} if call.run else call.roots), *pw, REFERENCES} - {None}


def check_files(call, tool, tin):
    """(deny reason, approve) for a file tool: rules 3, 5 and 6."""
    paths = [call.real(p or ".") for p in gp.tool_paths(tin)]
    if tool == "Glob" and tin.get("pattern"):
        paths += [call.real(os.path.join(p or ".", gp.clean(tin["pattern"]))) for p in gp.tool_paths(tin)]
    write = tool in gp.WRITE_TOOLS
    if any(map(gp.in_profile, paths)):
        return PROFILE_REASON, False
    if write and any(gp.under(p, gp.DATA_DIR) for p in paths):
        return DB_REASON.format(tool), False
    if call.role == "qa-mapper":
        init = {os.path.join(gp.qa_out_of(b), "init") for b in (call.cwd, os.environ.get("CLAUDE_PROJECT_DIR")) if b}
        if write and not all(os.path.dirname(p) in init and CODE_MAP_RE.fullmatch(os.path.basename(p)) for p in paths):
            return "the qa-mapper writes only qa-out/init/code-map-<area>[-<n>].json, the `out` its prompt names", False
        roots = call.secrets()
        above = tool == "Grep" and any(gp.ancestor(p, r) for p in paths for r in roots)
        if not write and (above or any(is_secret(p, roots) for p in paths)):
            return (
                "the qa-mapper reads source only; secrets (.env, keys, credentials, qa-sdet data, config) stay closed",
                False,
            )
        if not write:  # its project's source, its code maps, the rules it maps by, the configured source folders
            mine = {call.project, *init, REFERENCES, *gp.source_paths()} - {None}
            return None, all(any(gp.under(p, r) for r in mine) for p in paths)  # else Claude Code's check
        return None, tool in ("Write", "Edit")  # Edit: fixing a rejected map
    if call.explorer and write:
        if not all(run_file(call, p) for p in paths):
            return RUN_FILES, False
        return None, tool in ("Write", "Edit") and call.run is not None  # run_file pinned each to the marker's run
    if call.explorer:  # its reads: no secret (Pi runs a read at once, with no permission prompt of its own)
        roots = call.secrets(config=False)
        above = tool in ("Grep", "Glob", "LS") and any(gp.ancestor(p, r) for p in paths for r in roots)
        if above or any(is_secret(p, roots) for p in paths):
            return "the explorer reads no secret (.env, keys, credentials, qa-sdet data)", False
        mine = explorer_reads(call)
        if tool == "Read":
            mine.add(os.path.realpath(gp.CONFIG))
        if not all(any(gp.under(p, r) for r in mine) for p in paths):
            return (
                "the explorer reads only its run, .playwright-cli/ and the plugin's references: it tests as a user",
                False,
            )
        return None, True
    return None, False


# ---------- the verdict, the hook ----------
def verdict(data):
    """(deny reason or None, approve, blocker, ask): the blocker is what kept a Bash call from being approved; ask is
    the held kind the user is asked about, when nothing denies the call."""
    tool, tin = gp.clean(data.get("tool_name") or ""), data.get("tool_input")
    tin = {} if tin is None else tin
    if not isinstance(tin, dict):
        return "malformed tool input (not an object)", False, None, None
    call = Call(data)
    if tool == "Bash":
        cmd = gp.clean(tin.get("command") or "")
        if len(cmd) > MAX_TEXT:
            return TOO_LONG, False, "its length", None
        r = _no_run(call, check_bash(call, cmd))
        return r, not r and call.approve, call.blocker, None if r else call.ask
    if tool in gp.FILE_TOOLS:
        r, approve = check_files(call, tool, tin)
        return _no_run(call, r), approve, None, None
    return check_jira_mcp(tool), False, None, None


def _no_run(call, reason):
    """The explorer's write denial, with how to start a run when none names its folder (it was called by hand)."""
    return reason + NO_RUN if reason == RUN_FILES and not call.marker else reason


def evaluate(data):
    """(deny reason or None, approve) for one tool call."""
    return verdict(data)[:2]


def decide(data):
    return verdict(data)[0]


def main(data=None):
    """The hook's decision on one call: `data` as pretooluse.py parsed it (QA work only), else read from stdin."""
    if data is None:
        try:
            data = json.load(sys.stdin)
        except (ValueError, RecursionError):
            data = None
    if not isinstance(data, dict):
        return 0
    blocker = ask = None
    try:
        reason, approve, blocker, ask = verdict(data)
    except Exception as e:  # noqa: BLE001 - a crashing guard must not mean "allowed" for QA work
        error = {"hook": "pretooluse", "agent": gp.agent_role(data) or "main", "error_type": type(e).__name__}
        error |= guard_log.run_fields(data)
        guard_log.log_event(data, "hook_error", {**error, "detail": " ".join(guard_log.mask(str(e)).split())[:300]})
        reason, approve = (f"guard error ({type(e).__name__}) on QA work" if gp.in_scope(data) else None), False
    why = reason or HELD.get(ask or "")
    if why or approve:
        out = {"hookEventName": "PreToolUse", "permissionDecision": "deny" if reason else "ask" if why else "allow"}
        out["permissionDecisionReason"] = f"qa-sdet guard: {why or 'checked'}"
        print(json.dumps({"hookSpecificOutput": out}), flush=True)  # out before the log: a slow log never costs a deny
    if reason:
        guard_log.log_denial(data, reason)
    elif why:
        guard_log.log_hold(data, ask)
    guard_log.trace_request(data, reason, approve, ask or blocker)  # a held call's word: posttooluse names it
    return 0


if __name__ == "__main__":
    sys.exit(main())
