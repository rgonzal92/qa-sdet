#!/usr/bin/env python3
"""PreToolUse guard for qa-sdet: a mistake-preventer for QA work (guard_paths.in_scope), not a sandbox. Its rules, as
docs/GUIDE.md "Safety" lists them: 1 Jira stays read-only. 2 The browser goes only to allowedHosts, keeps its session
secrets, and injects faults only with --faults. 3 Nobody reads the browser profile or writes the data folder. 4 qa-mem
removals and settings changes ask. 5 The qa-explorer writes only its run, reads no secret, runs no inline code, no other
agent, no coordinator command, and fetches only from allowedHosts. 6 The qa-mapper reads no secret and writes only its
code map. 7 A plain call made of checked QA tools and read-only filters is approved at once. 8 A guard error on QA work
denies it.

A command it can't read simply ($(…), a backquote, a heredoc, a subshell, &, |&, process substitution) gets no decision:
Claude Code's own permission check decides it — except when it runs playwright-cli, acli or qa-mem with $(…), a
backquote, &, |&, a subshell or process substitution, which is denied so an allow rule can't run it unchecked.
Obfuscation is out of scope."""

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
EXPANDS = "a playwright-cli, acli or qa-mem call with a word the shell fills in ($VAR, $(…), a backquote) can't be "
EXPANDS += "checked, and an allow rule would run it; write the words out, and put text with a $ in single quotes"
UNCHECKED_FORM = (
    "a playwright-cli, acli or qa-mem call with &, |&, a subshell (…), a { group }, a heredoc or process substitution "
    "can't be checked, "
    "and an allow rule would run it; write plain commands joined with ;, &&, || or |"
)
PROFILE_REASON = "the qa-sdet browser profile holds the signed-in QA session; only qa-mem browser-open may use it"
DB_REASON = "{} on the qa-sdet memory DB directory is blocked (only qa-mem writes it)"
RUN_FILES = "the explorer writes only in its run folder: <run>/{bugs,repro,evidence,scratch}/<file> and its .data/ "
RUN_FILES += "logs (its run file through qa-mem case, record and finish); a throwaway file goes in <run>/scratch/"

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


def check_acli(args):
    """Rule 1: acli's reads, `auth status|login`, help and its version only."""
    action, words = acli_action(args)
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
URL_JS = re.compile(r"(?i)https?://[^\s'\"`)]+")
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


def check_pw(call, args):
    """Rule 2 for one playwright-cli call."""
    (verb, rest), hosts = pw_words(args), call.hosts()
    if opt := next((a.split("=", 1)[0] for a in args if a.split("=", 1)[0] in PW_SOURCES), None):
        return f"playwright-cli {opt} picks another browser or config; open it with qa-mem browser-open"
    if bad_opt := _pw_pre_verb_bad(args):
        return f"playwright-cli {bad_opt} goes after the command word, not before it"
    if verb in PW_DENY:
        return f"playwright-cli {verb} blocked: {PW_DENY[verb]}"
    if call.explorer and verb in PW_DENY_EXPLORER:
        return f"playwright-cli {verb} blocked for the explorer: {PW_DENY_EXPLORER[verb]}"
    if bad := next((u for u in rest if verb in ("goto", "open", "tab-new") and not gp.host_ok(u, hosts)), None):
        return f"playwright-cli {verb} to non-allowlisted host: {bad} (allowed: {sorted(hosts)})"
    if verb in ("route", "network-state-set") and call.marker.get("faults") is not True:
        return f"playwright-cli {verb} is fault injection; rerun the skill with --faults to allow it"
    if call.explorer and verb in ("upload", "drop"):
        files = rest if verb == "upload" else opt_value(args, "--path")
        fixtures = os.path.join(REFERENCES, "upload-fixtures")
        for w in files:
            p = call.real(w)
            in_run = run_file(call, p) and (scratch_of(call, p) or os.path.basename(os.path.dirname(p)) == "evidence")
            if (
                not p
                or is_secret(p, call.secrets())
                or os.path.isdir(p)
                or not (gp.under(p, fixtures) or in_run or call.tmp(p))
            ):
                return (
                    f"playwright-cli {verb} blocked for the explorer: upload only files in references/upload-fixtures/, "
                    "your run's scratch/ (any depth) or evidence/ folder, or /tmp"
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
SHELLS, INTERP_RE = {"bash", "sh", "zsh", "dash", "ksh", "fish"}, re.compile(r"python[\d.]*|node|nodejs|perl|ruby")
AGENT_RE = re.compile(r"claude(-code)?|codex|gemini(-cli)?|aider(-chat)?")
NET_TOOLS = set("nc ncat netcat socat telnet ssh scp sftp ftp aria2c".split())


def check_qamem(call, args):
    """Rule 4 (removals and settings ask), and rule 5: the explorer runs no coordinator or manual command."""
    cmd, words = (args or [""])[0], [a for a in args[1:] if not a.startswith("-")]
    manual = cmd == "signals" and words[:1] in (["ignore"], ["unignore"])  # the user's
    if call.explorer and (manual or cmd in EXPLORER_BLOCKED_QAMEM):
        return f"qa-mem {cmd} is the coordinator's or the user's; your results go through qa-mem case, record, finish"
    if cmd == "bug-submit" and (call.role or call.marker):  # Jira's one write: the user's, never an agent's or a run's
        return "only you create a Jira ticket (qa-mem bug-submit), in the main session and while no QA run is live"
    if cmd == "bug-submit":
        call.hold(JIRA_SUBMIT_WORD)
    asks = {"forget": words[:1] == ["findings"], "codemap-forget": True, "setup-permissions": "--apply" in args}
    if asks.get(cmd):
        call.hold(MEMORY_WORD)
    if cmd == "session-reset":
        call.hold(PROFILE_RESET_WORD)
    return None


def check_explorer(seg):
    """Rule 5 for one of the explorer's commands: no inline code, other agent, or fetch from another host."""
    name, args = seg.name, seg.plain
    opts = list(takewhile(lambda a: a.startswith("-"), args))  # the options before its script or code
    stdin_code = seg.after == "|" and len(opts) == len(args)  # `… | python3` reads its code there
    if (
        name == "eval"
        or ((INTERP_RE.fullmatch(name) or name in SHELLS) and stdin_code)
        or (name in SHELLS and any(re.fullmatch(r"-[a-z]*c[a-z]*", a) for a in opts))
        or (re.fullmatch(r"python[\d.]*", name) and any(re.fullmatch(r"-[A-Za-z]*c", a) for a in opts))
        or (name in ("node", "nodejs") and any(re.fullmatch(r"-[a-z]*[ep]|--eval|--print", a) for a in opts))
    ):
        return (
            "the explorer runs no inline code (python -c, node -e, bash -c, eval, a pipe into a shell or "
            "interpreter): a page it read could have steered it; use qa-mem, playwright-cli and jq"
        )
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
TMP_DIRS = {"/tmp", os.path.realpath("/tmp")}  # noqa: S108 - the explorer may write there: no deny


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


def sqlite_ro(args):
    """sqlite3 opens read-only: -readonly first (no option before it can take it as a value), and no dot command
    (.op opens), ATTACH or writefile in its words."""
    text = " ".join(args)
    return args[:1] in (["-readonly"], ["--readonly"]) and not re.search(r"(^|[\s;])\.\w|attach|writefile", text, re.I)


def changes(name, args):
    """(the paths a command writes, the ones it removes), as words: rm and kin, mv, cp's destination, mkdir, tee,
    touch, truncate, sed -i (its script too when -e or -f may hold it), sqlite3 without -readonly (every positional
    word, the SQL too, so a valued option can't hide the file), playwright-cli's --filename and video-start file, and the image of qa-mem evidence and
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
        else (pos, [])
        if name == "sqlite3" and not sqlite_ro(args)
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
    return any(c in w for w in seg.words[seg.i + 1 :] for c in GLOBS.values())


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
    """p, no folder, is one of the explorer's run files or in its /tmp (Call.tmp)."""
    return not os.path.isdir(p) and (run_file(call, p) or call.tmp(p))


def _check_explorer_paths(call, seg, cmd_writes, outs, removes):
    """Rule 5 for the explorer's Bash writes and removals: EXPLORER_FILES parity (plus /tmp, allowed mkdir dirs,
    copy/move artifact targets, and mv of .playwright-cli/ captures; never cp from a secret)."""
    if any(not (call.scratch(call.real(w)) or run_file(call, call.real(w))) for w in outs):
        return RUN_FILES
    if seg.name == "mkdir":
        if any(not (call.scratch(call.real(w)) or _explorer_dir_ok(call, w)) for w in cmd_writes):
            return RUN_FILES
    elif seg.name in ("cp", "mv"):
        srcs, _ = _cp_mv_parts(seg.plain)
        if seg.name == "cp" and any(is_secret(call.real(s), call.secrets(config=False)) for s in srcs):
            return "the explorer reads no secret (.env, keys, credentials, qa-sdet data)"
        for w in cmd_writes:
            p = call.real(w)
            dst_ok = (
                call.scratch(p)
                or (not os.path.isdir(p) and run_file(call, p))
                or (bool(srcs) and all(_copy_dst_file(call, s, w) for s in srcs))
            )
            if not dst_ok:
                return RUN_FILES
    elif any(not (call.scratch(call.real(w)) or run_file(call, call.real(w))) for w in cmd_writes):
        return RUN_FILES
    for w in removes:
        p = call.real(w)
        rm_ok = (
            call.scratch(p)
            or (not os.path.isdir(p) and run_file(call, p))
            or (os.path.isdir(p) and scratch_of(call, p) is not None)  # a folder inside scratch/, never scratch/
            or (seg.name == "mv" and _pw_capture_file(call, w))
        )
        if not rm_ok:
            return RUN_FILES
    return None


def check_paths(call, seg):
    """Rules 3 and 5 for one command's paths: no word or redirection in a profile (but `open --profile` with `main` or
    the config's own profile), no write into the data folder or removal of it, and the explorer's writes only to its
    EXPLORER_FILES (or /tmp, allowed mkdir dirs, copy/move targets)."""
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
    sql_db = seg.name == "sqlite3" and gp.mentions_data_dir(
        " ".join(seg.plain)
    )  # only qa-mem opens it (.op, writefile)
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
KEYWORDS = set("if then elif else do while until ! { } fi done esac time".split())
WRAPPERS = {
    "env": ("-u", "--unset", "-C", "--chdir"),
    "timeout": ("-s", "-k"),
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
        words, self.outs, self.ins, self.after, self.redir_dollar = [], [], [], after, False
        tokens = iter(shlex.split(text))
        for w in tokens:
            if w in (OUT, IN):
                raw = next(tokens)
                self.redir_dollar = self.redir_dollar or DOLLAR in raw
                (self.outs if w == OUT else self.ins).append(raw.translate(PLAIN))
            else:
                words.append(w)
        self.words, self.i = words, program(words)
        self.name = prog_name(words[self.i].translate(PLAIN)) if self.i is not None else ""
        self.plain = [a.translate(PLAIN) for a in words[self.i + 1 :]] if self.i is not None else []


def program(words):
    """The index of the program in words, past VAR=x assignments, keywords and the WRAPPERS, or None."""
    i, assigns = 0, re.compile(r"[A-Za-z_]\w*=")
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
                if words[i] == "--":
                    i += 1
                    break
                i += 2 if words[i] in WRAPPERS[w] else 1
            i += w == "timeout"  # its duration
        else:
            return i
    return None


def prog_name(word):
    """A program word's name: its basename without `@version`; `@playwright/cli` runs playwright-cli."""
    return "playwright-cli" if word.startswith("@playwright/cli") else re.sub(r"@[^/]*$", "", os.path.basename(word))


def strip_continuations(cmd):
    """cmd without its line continuations (a backslash and a newline, outside single quotes): bash removes them before
    it reads a word, so `$\\<newline>X` is $X and `\\<newline>#` starts a comment."""
    out, q, i = [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            out += [] if cmd[i + 1 : i + 2] == "\n" else [cmd[i : i + 2]]
            i += 2
            continue
        q = (None if c == q else q or c) if c in "'\"" and q in (None, c) else q
        out.append(c)
        i += 1
    return "".join(out)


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
        elif c == "$" and nxt == "{":
            end = cmd.find("}", i)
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
            step = len(op) + (len(fd.group(0)) if fd else 0)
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


# ---------- 8 approval ----------
FILTERS = set(
    "grep egrep fgrep rg head tail sed cut sort uniq wc cat tr jq echo printf pwd true : date test [ stat diff ls awk cd "
    "basename dirname file nl comm cmp seq command".split()  # command: only `command -v`/`-V` gets here (program)
)
TEXT_ONLY = set("tr echo printf pwd true : date basename dirname seq command".split())  # words are text, no file read
FILTER_BAD = {  # a form that writes, runs or reads beyond its operands, matched on the words joined by spaces
    "true": r".",
    ":": r".",
    "pwd": r"(^| )(?!-[PL]( |$))\S",
    **dict.fromkeys(("grep", "egrep", "fgrep"), r"(^| )(-[a-zA-Z\d]*f|--file\b|--exclude-from\b)"),
    # jq's env, import and include builtins (`.env` is a key; a "string" holding the word is text, JQ_TEXT)
    "jq": r"(^| )(-[a-zA-Z\d]*[fL]|--from-file|--rawfile|--slurpfile)|\$ENV|(?<![.\w$])(env|import|include)\b",
    "sort": r"(^| )(-[a-zA-Z\d]*o|--output|--compress)",
    "wc": r"--files0",
    # -F and -v (a variable) only; `>` compares, but after print or printf it writes a file
    "awk": r"(^| )-(?![Fv])|system|getline|ENVIRON|ARGV|ARGC|SYMTAB|PROCINFO|close|[|@]|\bprintf?\b[\s\S]*>",  # no > once a print starts
    # --pre and kin run another program; -f/--file read patterns from a file; -z runs decompressors
    "rg": r"(^| )-[a-zA-Z.\d]*[fzu.g]",  # -u, -. and a -g glob reach ignored and hidden files (.env); LONG_BAD
    "uniq": r"(^| )--( |$)",
    "date": r"(^| )(-(?!I)[a-zA-Z\d]*[sfr]|--(set|file|reference)\b)",  # sets the clock, or reads a file
    "file": r"(^| )(-[a-zA-Z\d]*[Cmf]|--(compile|magic-file|files-from)\b)",  # writes or reads a magic or list file
}


# a long option that reads or writes a file or runs a program, by tool: GNU takes any unambiguous prefix (--f, --comp)
LONG_BAD = {
    **dict.fromkeys(("grep", "egrep", "fgrep"), ("file", "exclude-from")),
    "rg": (
        "pre",
        "pre-glob",
        "hostname-bin",
        "search-zip",
        "file",
        "hidden",
        "unrestricted",
        "glob",
        "iglob",
        "ignore-file",
        "type-add",
    )
    + tuple(f"no-ignore{s}" for s in ("", "-vcs", "-parent", "-dot", "-global", "-exclude", "-files")),
    "sort": ("output", "compress-program", "files0-from", "random-source"),
    "wc": ("files0-from",),
    "date": ("set", "file", "reference"),
    "file": ("compile", "magic-file", "files-from"),
    "jq": ("from-file", "rawfile", "slurpfile"),
}


def long_bad(name, args):
    """A word of args that is a prefix of one of the tool's LONG_BAD options."""
    longs = [a[2:].split("=", 1)[0] for a in args if a.startswith("--") and len(a) > 2]
    return any(o.startswith(w) for w in longs if w for o in LONG_BAD.get(name, ()))


STR = -1  # _jq_code: inside a jq string


def _jq_code(word):
    """word without the text of its jq strings, the code of a \\( … ) interpolation kept (it nests); an unclosed
    string keeps word whole."""
    out, stack, i = [], [], 0  # stack: STR inside a string, else the open ( of an interpolation's code
    while i < len(word):
        c, i = word[i], i + 1
        if stack and stack[-1] == STR:
            if c == "\\":
                stack += [0] if word[i : i + 1] == "(" else []
                out += [" ("] if word[i : i + 1] == "(" else []
                i += 1
            elif c == '"':
                stack.pop()
                out.append(c)
        elif c == '"':
            stack.append(STR)
            out.append(c)
        else:
            if stack and c in "()":
                stack[-1] += 1 if c == "(" else -1
                if stack[-1] < 0:
                    stack.pop()  # the interpolation's end: back in its string
            out.append(c)
    return word if stack else "".join(out)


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


# a sed script that only prints: [address][!] then p d q Q = n N l g G h H x z (q and l take a number) or s/…/…/ with
# flags g p i I m M or a count, joined by ; or newlines; never e, w, W, r, R, a block or another command
SED_ADDR = r"(\d+|\$|/(?:\\.|[^/\\\n])*/)(,(\d+|\$|/(?:\\.|[^/\\\n])*/))?"
SED_CMD = re.compile(rf"[ \t]*(?:{SED_ADDR})?[ \t]*!?[ \t]*(?:[pdqQ=nNlgGhHxz]\d*|s(?P<d>[^\\\n ;]))")
UNIQ_VALUED = {"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"}


def _sed_s_end(text, k, d):
    """Where an s command's pattern and replacement end (after its third delimiter d), reading from k; -1: they
    don't. A backslash takes the next character with it."""
    parts = 0
    while k < len(text):
        c, k = text[k], k + (2 if text[k] == "\\" else 1)
        parts += c == d
        if parts == 2:
            return k
    return -1


def sed_script_ok(script):
    """A script of SED_CMD commands only."""
    rest = script
    while rest.strip():
        m = SED_CMD.match(rest)
        k = (_sed_s_end(rest, m.end(), m["d"]) if m["d"] else m.end()) if m else -1
        if k < 0:
            return False
        rest = (rest[k:].lstrip("gpiImM0123456789") if m and m["d"] else rest[k:]).lstrip(" \t")
        if rest[:1] not in ("", ";", "\n"):
            return False
        rest = rest[1:]
    return bool(script.strip())


def sed_parts(args):
    """(scripts, files) of a sed with options -n, -E, -r only, its scripts from -e/--expression or its first word; None
    for another option (-i, -f, -s...)."""
    scripts, files, it = [], [], iter(args)
    for a in it:
        if a in ("-e", "--expression"):
            scripts.append(next(it, ""))
        elif a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
        elif a.startswith("-"):
            if not re.fullmatch(r"-[nEr]+|--(quiet|silent|regexp-extended)", a):
                return None
        else:
            files.append(a)
    return (scripts, files) if scripts else (files[:1], files[1:])


def uniq_ok(args):
    """uniq that reads one input at most: `uniq IN OUT` writes OUT. Its valued options take the next word."""
    pos, skip = [], False
    for a in args:
        pos += [] if skip or a.startswith("-") else [a]
        skip = not skip and a in UNIQ_VALUED
    return len(pos) <= 1


def readable(call, p):
    """p is in the project, a run or the references (or /tmp, the explorer's), and no secret: a filter may read it."""
    roots = {*call.roots, call.run, call.project, REFERENCES} - {None}
    inside = any(gp.under(p, r) for r in roots) or (call.explorer and call.tmp(p))
    return inside and not is_secret(p, call.secrets(config=False))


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


def _expanded(call, seg, keep=False):
    """seg's words with each unquoted glob (glob_ok: in the last part only) expanded to what it matches now, so each
    match is checked; None for another glob or, unless keep, one that matches nothing."""
    import glob

    out = []
    for w, a in zip(seg.words[seg.i + 1 :], map(os.path.expanduser, seg.plain), strict=True):
        if not any(c in w for c in GLOBS.values()):
            out.append(a)
        elif (
            a.startswith("-")
            or not glob_ok(w)
            or "[" in a  # bash's [^x] and [[:alpha:]] are no class to Python's glob: it would check other files
            or sum(map(a.count, "*?")) != sum(map(w.count, (GLOBS["*"], GLOBS["?"])))  # a quoted * or ?
        ):
            return None
        elif found := glob.glob(os.path.join(call.cwd, a)):
            out += sorted(found)
        elif keep:
            out.append(a)  # bash passes a glob that matches nothing as it is: a file that isn't there
        else:
            return None
    return out


def _rm_ok(call, w, folders):
    """w is a file the explorer may remove (_rm_file_ok, or one in /tmp), or with folders, a folder inside its run's
    scratch/ (never scratch/ itself, never a link)."""
    lex, real = _lexical(call, w), call.real(w)
    tmp = bool(lex and call.tmp(lex) and call.tmp(real)) and not os.path.isdir(real)
    folder = folders and lex == real and os.path.isdir(real) and scratch_of(call, real) is not None
    return tmp or folder or _rm_file_ok(call, w)


def run_rm(call, seg):
    """The explorer's rm [-f] [-r] of its own files (_rm_ok); a glob in the last part is expanded."""
    args = _expanded(call, seg) if call.run and call.explorer else None
    flags = [a for a in args or [] if a.startswith("-")]
    files = [a for a in args or [] if not a.startswith("-")]
    if not files or not all(re.fullmatch(r"-[frR]+|--(force|recursive)", f) for f in flags):
        return False
    folders = any(re.fullmatch(r"-[fR]*[rR][frR]*|--recursive", f) for f in flags)
    return all(_rm_ok(call, w, folders) for w in files)


def run_mkdir(call, seg):
    """The explorer's mkdir [-p] of its run folder, flat artifact dirs, folders under scratch/, or in /tmp."""
    if not (call.explorer and call.run) or _has_glob(seg):
        return False
    flags = [w for w in seg.plain if w.startswith("-")]
    dirs = [w for w in seg.plain if not w.startswith("-")]
    ok = lambda w: _explorer_dir_ok(call, w) or (call.tmp(call.real(w)) and call.tmp(_lexical(call, w)))
    return bool(dirs) and all(f in ("-p", "--parents") for f in flags) and all(map(ok, dirs))


def _src_ok(call, w):
    """w is a file the explorer may copy or move: its run files, /tmp or a .playwright-cli/ capture; no secret, link
    or folder."""
    lex, real, secrets = _lexical(call, w), call.real(w), call.secrets(config=False)
    if not lex or not real or os.path.islink(lex) or os.path.isdir(real) or is_secret(real, secrets):
        return False
    return not is_secret(lex, secrets) and (all(_file_ok(call, x) for x in (lex, real)) or _pw_capture_file(call, w))


def run_copy_move(call, seg):
    """The explorer's cp/mv [-f] [-n] [-t DIR] of files _src_ok takes to its run files, /tmp or a folder of either;
    a glob in the last part is expanded."""
    args = _expanded(call, seg) if call.explorer and call.run else None
    opt = r"-[fn]*(t.*)?|--(force|no-clobber)|--target-directory(=.*)?|--"
    if args is None or not all(re.fullmatch(opt, a) for a in args if a.startswith("-")):
        return False
    srcs, dsts = _cp_mv_parts(args)
    return bool(srcs) and len(dsts) == 1 and all(_src_ok(call, s) and _copy_dst_file(call, s, dsts[0]) for s in srcs)


def run_tee(call, seg):
    """The explorer's tee [-a] to its own run files or /tmp."""
    if not (call.explorer and call.run) or _has_glob(seg):
        return False
    flags = [w for w in seg.plain if w.startswith("-")]
    files = [w for w in seg.plain if not w.startswith("-")]
    ok = lambda w: (
        not os.path.islink(_lexical(call, w)) and _file_ok(call, call.real(w)) and _file_ok(call, _lexical(call, w))
    )
    return bool(files) and all(f in ("-a", "--append") for f in flags) and all(map(ok, files))


GREP_FLAGS = {"grep": "EFGPiwxyclLoqsbHhnTZzaUI", "rg": "iSsFvwxclnNoqbHIpaU"}  # short options taking no value


def _filter_files(name, args):
    """The words of a filter that may be files it reads: all but TEXT_ONLY's, less the program of jq and awk and the
    pattern of grep and rg (its -e values, else its first operand) when every option is a known flag; with another
    option no word is taken for the pattern (a valued one could shift it: -g -e <file>)."""
    if name in TEXT_ONLY:
        return []
    if name in ("jq", "awk"):
        pat = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
        return [a for i, a in enumerate(args) if i != pat]
    if name not in ("grep", "egrep", "fgrep", "rg"):
        return args
    flags, pats, ops, it = GREP_FLAGS["rg" if name == "rg" else "grep"], [], [], iter(args)
    for a in it:
        m = re.fullmatch(rf"-[{flags}\d]*e(.*)", a)
        if a == "--":
            ops += list(it)
        elif a == "--regexp" or (m and not m[1]):
            pats.append(next(it, ""))
        elif a.startswith("--regexp=") or m:
            pats.append(a.split("=", 1)[1] if a.startswith("--") else m[1])  # type: ignore[index]
        elif a.startswith("-") and not re.fullmatch(rf"-[{flags}\d]+", a):
            return args
        elif not a.startswith("-"):
            ops.append(a)
    return ops if pats else ops[1:]


def approvable(call, seg):
    """Rule 7 for one command: its program first, no word the shell fills in, no input but from a file a filter may
    read, its outputs in a run folder (EXPLORER_FILES for a pinned explorer); and a checked playwright-cli call,
    qa-mem, a read of acli, sleep up to 30, a plain date, a read-only filter of files in the project or a run (never a
    secret), a cd into one, or the explorer's run-scoped rm, mkdir, single-file cp/mv, or tee."""
    words, outs = seg.words[1:], [call.real(o) for o in seg.outs if o not in STREAMS]
    ins_ok = all(readable(call, call.real(i)) for i in seg.ins)
    outs_ok = (
        not outs or (call.run is not None and all(run_file(call, o) or call.tmp(o) for o in outs))
        if call.explorer
        else all(map(call.in_run, outs))
    )
    if seg.i != 0 or not ins_ok or seg.redir_dollar or DOLLAR in "".join(seg.words) or not outs_ok:
        return False
    if seg.name in ("playwright-cli", "qa-mem"):
        if call.explorer and call.run is None and changes(seg.name, seg.plain)[0]:
            return False
        return not _has_glob(seg)
    if seg.name == "acli":  # checked already: a read, auth, help or the version; never a sign-in or a browser
        return acli_action(seg.plain)[0] not in ACLI_WRITE and not {"--web", "login"} & set(seg.plain)
    if seg.name == "sleep":
        return len(words) == 1 and bool(re.fullmatch(r"\d+(\.\d+)?", words[0])) and float(words[0]) <= 30
    if seg.name == "rm":
        return run_rm(call, seg)
    if seg.name == "mkdir":
        return run_mkdir(call, seg)
    if seg.name in ("cp", "mv"):
        return run_copy_move(call, seg)
    if seg.name == "tee":
        return run_tee(call, seg)
    if seg.name == "cd":
        target, ok = _cd_target(call, seg.plain)
        roots = {*call.roots, call.run, call.project, REFERENCES} - {None}
        inside = target is not None and os.path.isdir(target) and any(gp.under(target, r) for r in roots)
        return ok and inside and all(map(glob_ok, words))
    joined = " ".join(seg.plain)
    if seg.name == "jq":  # each word's strings are text; a comment (#) could hide the rest of the program
        joined = " ".join(_jq_code(w) for w in seg.plain)
        if "#" in joined:
            return False
    if seg.name not in FILTERS or re.search(FILTER_BAD.get(seg.name, "(?!)"), joined) or long_bad(seg.name, seg.plain):
        return False
    sed = sed_parts(seg.plain) if seg.name == "sed" else None
    if (seg.name == "sed" and not (sed and all(map(sed_script_ok, sed[0] or [""])))) or (
        seg.name == "uniq" and not uniq_ok(seg.plain)
    ):
        return False
    args = _expanded(call, seg, keep=True) if _has_glob(seg) else seg.plain  # each file a glob matches, checked
    if args is None:
        return False
    globbed = _has_glob(seg) and seg.name not in ("sed",)  # a glob match is never taken for the pattern
    files = (sed_parts(args) or ([], args))[1] if sed else args if globbed else _filter_files(seg.name, args)
    if any(re.match(r"~[^/]", v) for w in args for v in (w, w.split("=", 1)[-1])):
        return False  # ~+, ~- and ~user: bash's folders, not the guard's
    paths = [call.real(v) for w in files for v in {w, w.split("=", 1)[-1]} if "/" in v or v[:1] in "~."]
    paths += [call.real(w) for w in files if seg.name in ("grep", "egrep", "fgrep") and os.path.isdir(call.real(w))]
    grep = seg.name in ("grep", "egrep", "fgrep")  # -r, -R, -d recurse, --recursive, --directories: a folder walk
    walk = grep and (
        re.search(r"(^| )(-[a-zA-Z\d]*[rRd]|--(r|d|de))", " ".join(args)) or any(map(os.path.isdir, paths))
    )
    in_run = lambda p: bool(call.run) and gp.under(p, call.run)
    secrets = call.secrets(config=False)
    return (
        all(map(glob_ok, words))
        and all(readable(call, p) and (not walk or in_run(p)) for p in paths)
        and not (walk and not paths)  # grep -r with no folder walks the current one
        and not any(is_secret(call.real(v), secrets) for w in files if len(w) < 256 for v in {w, w.split("=", 1)[-1]})
    )


def glob_ok(word):
    """An unquoted glob only in a path's last part, not at its start when that is a dot (`.*` matches `..`); no brace."""
    head, _, tail = word.rpartition("/")
    marks = [c for c in GLOBS.values() if c in tail]
    return not any(c in head for c in GLOBS.values()) and not (marks and tail[:1] == ".")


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
        return gp.under(p, self.run) if self.run else any(p.startswith(r + os.sep) for r in self.roots)

    def scratch(self, p):
        """p is in /tmp, outside the project and HOME: the explorer's writes there are not denied."""
        inside = any(gp.under(p, r) for r in (self.project, gp.home()) if r)
        return any(gp.under(p, d) for d in TMP_DIRS) and not inside

    def tmp(self, p):
        """p is in a /tmp/qa-sdet* folder or file: the explorer's own /tmp, approved like its run (other /tmp files
        can be a credential (krb5cc), another tool's output or Claude Code's own)."""
        return self.scratch(p) and any(re.match(r"qa-sdet", os.path.relpath(p, d)) for d in TMP_DIRS if gp.under(p, d))

    def block(self, what):
        """No approval; `what` (a program) is the first that kept it, which PostToolUse names to the explorer."""
        self.blocker, self.approve = self.blocker if not self.approve else what, False

    def hold(self, word):
        """The user is asked (HELD says why): never left undecided, since an allow rule would run it unprompted."""
        self.block(word)
        self.ask = self.ask or word


# a guarded tool where a command starts: the line's start, after ; & | ( { $( or a backquote, past keywords (if,
# then...), VAR=value words and wrappers with their options (env, timeout 30, npx, nice, command...)
_LEAD = "|".join(sorted({*KEYWORDS, *WRAPPERS, "nice", "nohup", "command", "exec", "xargs", "sudo", "stdbuf"}, key=len))
GUARDED_RUN = re.compile(
    r"(?:^|[;&|({`\n]|\$\()\s*(?:(?:" + "|".join(map(re.escape, _LEAD.split("|"))) + r"|\w+=\S*|-\S*|\d\S*)\s+)*"
    r"(?:\S*/)?(?:" + gp.GUARDED_TOOL_RE.pattern + ")"
)


def _uncommented(cmd):
    """cmd without its comments: a # that starts a word outside quotes, to the end of its line."""
    out, quote, k = [], None, 0
    while k < len(cmd):
        c = cmd[k]
        if quote is None and c == "#" and (not out or out[-1] in (" ", "\t", "\n", ";", "&", "|", "(")):
            end = cmd.find("\n", k)
            k = len(cmd) if end < 0 else end
            continue
        step = 2 if c == "\\" and quote != "'" else 1  # a backslash takes the next character, but in single quotes
        if quote is None and c in "'\"":
            quote = c
        elif c == quote:
            quote = None
        out.append(cmd[k : k + step])
        k += step
    return "".join(out)


def runs_guarded(cmd):
    """Does a command the guard can't read run a guarded tool? Not when the name is only text: in single quotes, a
    comment, or a word of another command (`echo "$(date) qa-mem"`); quotes and backslashes inside a word still hide
    nothing (`q''a-mem`, `'qa-mem'`)."""
    text = re.sub(r"'[^']*\s[^']*'", " ", _uncommented(cmd))  # single-quoted text with a space: no command name
    return bool(GUARDED_RUN.search(gp.as_read(text)))


SUBMIT_ALONE = (
    "qa-mem bug-submit creates a Jira ticket, so it runs only as one plain command: `qa-mem bug-submit '<project>' "
    "'<staged.json>' --confirm-hash <hash>`, with no wrapper, operator, redirection, group or other program around it"
)


def submit_ok(call, cmd, segs):
    """A call naming bug-submit is that one plain command, or names it only as text: then every command is a plain
    qa-mem one but bug-submit, or a read-only filter. Claude Code strips wrappers (nice, nohup, command) and splits at
    & before its `Bash(qa-mem *)` allow rule, which would run a wrapped one unasked."""
    plugin = lambda s: "/" not in s.words[0] or call.real(s.words[0].translate(PLAIN)) == gp.PLUGIN_QA_MEM
    submits = [s for s in segs or [] if s.name == "qa-mem" and s.plain[:1] == ["bug-submit"]]
    if submits:
        s, bare = submits[0], re.sub(r"'[^']*'", "", cmd)
        alone = len(segs) == 1 and s.i == 0 and plugin(s) and not (s.outs or s.ins)
        return alone and not re.search(r"[&|;<>(){}`$\n\\]", bare)
    return bool(segs) and all(
        s.i == 0
        and not s.redir_dollar
        and DOLLAR not in "".join(s.words)
        and (plugin(s) if s.name == "qa-mem" else s.name in FILTERS and approvable(call, s))
        for s in segs
    )


def expands(word):
    """EXPANDS, naming the word (masked, cut short) the shell would fill in."""
    return f"{EXPANDS} (here: {guard_log.mask(word or '')[:40]!r})"


def check_bash(call, cmd):
    cmd = strip_continuations(cmd)
    segs, kind = read_bash(cmd)
    if "bug-submit" in gp.as_read(cmd) and not submit_ok(call, cmd, segs):
        return SUBMIT_ALONE
    if segs is None:  # a form read only roughly: denied when it names what the rules keep
        call.block("$(…)" if kind == "subst" else "a form the guard doesn't read")
        texts = (cmd, gp.as_read(cmd))
        if any(map(gp.mentions_profile, texts)):
            return PROFILE_REASON
        if any(map(gp.mentions_data_dir, texts)):
            return DB_REASON.format("a command the guard can't read")
        if runs_guarded(cmd):
            return (
                expands(cmd[cmd.find("$(") if "$(" in cmd else cmd.find("`") :]) if kind == "subst" else UNCHECKED_FORM
            )
        if call.explorer:
            return "the explorer runs plain commands joined with ;, &&, || or |: no group, subshell, heredoc, & or $(…)"
        return None
    for seg in segs:
        word = seg.words[seg.i].translate(PLAIN) if seg.i is not None else ""
        if seg.name == "qa-mem" and "/" in word and call.real(word) != gp.PLUGIN_QA_MEM:
            seg.name = ""  # a script of that name, not the plugin's
        name = seg.name
        if name in ("playwright-cli", "acli", "qa-mem") and (
            seg.redir_dollar or any(DOLLAR in w for w in seg.words[seg.i :])
        ):
            return expands(next((w.translate(PLAIN) for w in seg.words[seg.i :] if DOLLAR in w), "a redirection"))
        r = (
            (call.explorer and check_explorer(seg))
            or (name == "playwright-cli" and check_pw(call, seg.plain))
            or (name == "acli" and check_acli(seg.plain))
            or (name == "qa-mem" and check_qamem(call, seg.plain))
            or check_paths(call, seg)
        )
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
            return None, all(any(gp.under(p, r) for r in mine) for p in paths)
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
        mine = {call.run, call.project, REFERENCES} - {None}  # its run, its project and the plugin's references
        if tool == "Read":
            mine.add(os.path.realpath(gp.CONFIG))
        return None, all(any(gp.under(p, r) for r in mine) for p in paths)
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
        r = check_bash(call, cmd)
        return r, not r and call.approve, call.blocker, None if r else call.ask
    if tool in gp.FILE_TOOLS:
        return (*check_files(call, tool, tin), None, None)
    return check_jira_mcp(tool), False, None, None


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
    guard_log.trace_request(data, reason, approve, ask or blocker)  # a held call's word: posttooluse names it
    return 0


if __name__ == "__main__":
    sys.exit(main())
