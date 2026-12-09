#!/usr/bin/env python3
"""PreToolUse guard for qa-sdet: a mistake-preventer for QA work (guard_paths.in_scope), not a sandbox. Its rules, as
docs/GUIDE.md "Safety" lists them: 1 Jira stays read-only. 2 The browser goes only to allowedHosts and keeps its session
secrets. 3 Nobody reads the browser profile or writes the data folder. 4 The held
qa-mem commands ask, each only as one plain command. 5 The qa-explorer writes only in qa-out and never a file qa-mem
owns, reads no secret, runs no coordinator command, and fetches only from allowedHosts. 6 The qa-mapper reads no secret
and writes only its code map. 7 A plain call made of checked QA tools and read-only filters is approved at once. 8 A
guard error on QA work denies it.

A command it can't read simply ($(…), a backquote, a $ the shell fills in, a heredoc, a subshell, &, |&, process
substitution, another program naming a guarded tool) gets no decision: Claude Code's own permission check decides it,
since setup adds no broad allow rule that would run it unchecked (ADR 0017). Such a form naming the data folder or a
browser profile is denied, and a held command runs only as one plain command. Obfuscation is out of scope."""

import fnmatch
import json
import os
import re
import shlex
import stat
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
OUTSIDE = "the explorer writes and removes only in the project's qa-out/, never through a link out of it; a throwaway "
OUTSIDE += "file goes in <run-folder>/scratch/"
# the files qa-mem owns, by name (any case: a macOS disk folds it): run files, the plan, briefs, the report and Jira
# comments, the run marker, the plugin log, and the data folder's files dispatch, the consumer finder, the duplicate
# check, the report, the teardown and body-check write (lib's run_folder names them: LibMirrorsGuard)
OWNED = re.compile(
    r"(?i)run-[^/]*\.json|plan\.json|precheck\.json|brief-[^/]*\.md|REPORT\.md|INBOX\.md|JIRA(?:-[^/]*)?\.md|"
    r"jira-comment[^/]*\.txt|\.active|plugin-log\.jsonl|prior-[^/]*\.json|consumers(?:-routes)?\.json|"
    r"jira-dups\.json|releases\.json|history\.jsonl|next-action\.json|bodies-[^/]*\.json|[^/]+\.(?:ingested|error)"
)
OWNED_FILE = "run-*.json, plan.json, precheck.json, brief-*.md, REPORT.md, INBOX.md, JIRA*.md, jira-comment*.txt, the run marker, "
OWNED_FILE += "plugin-log.jsonl, *.ingested/*.error sentinels and the data folder's prior-*, consumers*, "
OWNED_FILE += "jira-dups, releases, history, next-action and bodies-* files are qa-mem's (a folder holding one too): "
OWNED_FILE += "the explorer's results go through qa-mem case, record, precheck-record and finish"
DRAFTS = "bug-drafts"  # qa-bug's folder in qa-out (lib's bug_ticket.BUG_DRAFTS_DIR)
DRAFTS_FILE = "qa-out/bug-drafts/ is qa-bug's (tickets staged for the user's approval): the explorer's draft goes in "
DRAFTS_FILE += "<run-folder>/bugs/"
PROTECTED_QA_OUT_DIRS = ("init", "archive", "traces")  # qa-mem/mapper/coordinator folders in qa-out
PROTECTED_DIR_FILE = (
    "qa-out/init/, qa-out/archive/ and qa-out/traces/ are qa-mem's: the explorer writes only in its run folder"
)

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
# WHATWG special scheme without `//` in a string (`location='http:evil.example/x'`): browsers navigate cross-scheme
SLASHLESS_URL_JS = re.compile(r"(?i)[\"'`]((?:https?|wss?)):(?!//)([a-z0-9][^\s'\"`)]*)")
# where a script reaches the network or navigates; a URL elsewhere (a comparison, a selector) is only read
NET_JS = re.compile(
    r"\b(fetch|XMLHttpRequest|sendBeacon|WebSocket|EventSource|location)\b|\b(import|open)\s*\(|"
    r"(?<![\w\[-])(src|href)\s*=(?!=)|setAttribute\s*\(\s*['\"`](src|href)['\"`]"
)
# '//host' in a string, a call or after = (src=//host), on its own line: not XPath //td, nor a comment after code
SCHEMELESS_JS = re.compile(r"(?i)[\"'`(=][ \t]*//([a-z0-9][a-z0-9.-]*)(:\d+)?")


def pw_words(args):
    """(the verb, the positional words after it) of a playwright-cli call: an option's value is neither."""
    pos = _pos_skipping(args, PW_VALUE_OPTS)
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
    slashless = [f"{scheme}://{rest}" for scheme, rest in SLASHLESS_URL_JS.findall(js)]
    bad = next((u for u in URL_JS.findall(js) + named + slashless if not gp.host_ok(u, hosts)), None)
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
    "plan-lint",  # the coordinator's read before the run approvals: the explorer runs what its brief gives
    "precheck-block",  # coordinator records user-accepted BLOCKED (precheck) without spending an explorer run
    "precheck-plans",  # coordinator generates resolution plans from failed/stale prechecks before asking the user
    "precheck-apply",  # coordinator applies the user's chosen resolution plan into plan.json (ADR 0007)
    "trace-out",  # a saved /qa-sdet:qa-plan --trace report's path in qa-out/traces/
    "trace-save",  # /qa-sdet:qa-plan --trace --save persisting trace knowledge to memory
    "consumers",  # these three read the app's source: the explorer tests black-box
    "trace-context",
    "prep",
    "login-finish",  # qa-login's hand-off of the sign-in to the warm browser
    "session-close",
}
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


def check_explorer(seg):
    """Rule 5 for one of the explorer's commands: no fetch from another host."""
    name, args = seg.name, seg.plain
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
    r"properties|ini|toml|txt|xml)$|^credentials?(?:\.(json|xml|ya?ml|ini|toml|txt))?$|"
    r"^id_(rsa|ed25519|ecdsa|dsa)|^\.(npmrc|netrc|pgpass|pypirc|dockercfg)$|^appsettings\.\w+\.json$|"
    r"^secrets?\.(py|rb|php|go|java|kt|cs)$|^credentials?\.(py|rb|php|go)$|^wp-config\.php$"
)
ENV_SEG_RE = re.compile(r"(?i)^\.env(?!\.(example|sample|template|dist)$)")
SECRET_DIRS = {
    ".ssh",
    ".aws",
    ".azure",
    ".gnupg",
    ".kube",
    ".docker",
    ".password-store",
}  # lib's source_files.SECRET_DIRS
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
    """A key or secret file by name, a path through a credential/env folder or .git/config, or a path in a secret
    folder (secret_roots), case-folded for macOS/Windows filesystems."""
    parts = [x.lower() for x in Path(p).parts if x and x != os.sep]
    if (
        SECRET_FILE_RE.search(os.path.basename(p))
        or any(part in SECRET_DIRS or ENV_SEG_RE.search(part) for part in parts)
        or (len(parts) >= 2 and parts[-2] == ".git" and parts[-1] == "config")
    ):
        return True
    return any(gp.under_ci(p, r) for r in (secret_roots() if roots is None else roots))


def opt_value(args, opt):
    """The values args give `opt` (`--opt value` or `--opt=value`)."""
    parts = [a.partition("=") for a in args]
    return [v if eq else (args[k + 1 : k + 2] or [""])[0] for k, (n, eq, v) in enumerate(parts) if n == opt]


def _cp_mv_parts(args):
    """(sources, destinations) of cp or mv, handling -t/--target-directory, -S/--suffix, --no-preserve, --sparse and --."""
    tdir, pos, skip, after_dd = [], [], "", False
    for a in args:
        if skip:
            if skip == "t":
                tdir.append(a)
            skip = ""
        elif after_dd:
            pos.append(a)
        elif a == "--":
            after_dd = True
        elif a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            if name and "target-directory".startswith(name):
                if eq:
                    tdir.append(val)
                else:
                    skip = "t"
            elif not eq and any(
                full.startswith(name) and len(name) >= n
                for full, n in (("suffix", 2), ("sparse", 2), ("no-preserve", 4))
            ):
                skip = "v"
        elif a.startswith("-") and a != "-":
            for k, c in enumerate(a[1:], 2):
                if c == "t":
                    if a[k:]:
                        tdir.append(a[k:])
                    else:
                        skip = "t"
                    break
                if c == "S":
                    if not a[k:]:
                        skip = "v"
                    break
        else:
            pos.append(a)
    return (pos, tdir) if tdir else (pos[:-1], pos[-1:])


def changes(name, args):
    """(the paths a command writes, the ones it removes), as words: rm and kin, mv, cp's destination, mkdir, tee,
    touch, truncate, sed -i (its script too when -e or -f may hold it), playwright-cli's --filename and video-start file, and the image of qa-mem evidence and
    console-card."""
    pos = _pos_skipping(args, ())
    if name in ("cp", "mv"):
        srcs, dsts = _cp_mv_parts(args)
        return (dsts, srcs) if name == "mv" else (dsts, [])
    return (
        ([], pos)
        if name in ("rm", "rmdir", "unlink", "shred")
        else (_pos_skipping(args, {"-m", "--mode", "-Z", "--context"}), [])
        if name == "mkdir"
        else (pos, [])
        if name in ("tee", "touch")
        else (_pos_skipping(args, {"-s", "--size", "-r", "--reference"}), [])
        if name == "truncate"
        else (pos[0 if any(re.match(r"-[a-zA-Z]*[ef]|--(expression|file)", a) for a in args) else 1 :], [])
        if name == "sed" and any(re.match(r"-[a-zA-Z]*i|--i", a) for a in args)  # --in: GNU's abbreviation
        else (_pw_writes(args), [])
        if name == "playwright-cli"
        else (_qamem_writes(args), [])
        if name == "qa-mem"
        else ([], [])
    )


def _pos_skipping(args, value_opts):
    """The positional words of args, an option in value_opts taking the next word as its value, handling --."""
    pos, skip, after_dd = [], False, False
    for a in args:
        if skip:
            skip = False
        elif after_dd:
            pos.append(a)
        elif a == "--":
            after_dd = True
        elif not a.startswith("-"):
            pos.append(a)
        else:
            skip = a in value_opts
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


def _holds_owned(p):
    """p is a folder holding a file qa-mem owns (OWNED), at any depth; links in it are not followed."""
    return os.path.isdir(p) and any(OWNED.fullmatch(f) for _, _, files in os.walk(p) for f in files)


def explorer_change(call, w, removal=False):
    """Rule 5: why the explorer may not write w (with removal, remove it), or None. It writes in the project's qa-out/,
    as written and as its real path (no link out), under no name qa-mem owns (OWNED), and removes no folder holding
    such a file."""
    lex, real = _lexical(call, w), call.real(w)
    if not lex or not real or not all(any(gp.under(p, q) for q in call.qa_outs) for p in (lex, real)):
        return OUTSIDE
    named = any(OWNED.fullmatch(os.path.basename(p)) for p in (lex, real))
    if named or (removal and _holds_owned(real)):
        return OWNED_FILE
    # by its place, never its name: the explorer's own .json notes are its own (#39)
    drafts = [os.path.join(q, DRAFTS) for q in call.qa_outs]
    if any(gp.under_ci(p, d) or (removal and gp.ancestor_ci(p, d)) for p in (lex, real) for d in drafts):
        return DRAFTS_FILE
    protected = [os.path.join(q, name) for q in call.qa_outs for name in PROTECTED_QA_OUT_DIRS]
    if any(gp.under_ci(p, d) or (removal and gp.ancestor_ci(p, d)) for p in (lex, real) for d in protected):
        return PROTECTED_DIR_FILE
    return None


def _lands(call, src, dst):
    """Where cp or mv puts src given dst: inside dst when dst is a folder, under src's own name."""
    return os.path.join(dst, os.path.basename(src.rstrip("/"))) if os.path.isdir(call.real(dst)) else dst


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


def _check_explorer_paths(call, seg, cmd_writes, outs, removes):
    """Rule 5 for the explorer's Bash writes and removals (explorer_change): a cp or mv source lands under its own name
    in a destination folder, cp copies no secret and no folder holding a file qa-mem owns, and mv may take a
    .playwright-cli/ capture out."""
    if seg.name in ("cp", "mv"):
        srcs, _ = _cp_mv_parts(seg.plain)
        if seg.name == "cp" and any(is_secret(call.real(s), call.secrets(config=False)) for s in srcs):
            return "the explorer reads no secret (.env, keys, credentials, qa-sdet data)"
        if seg.name == "cp" and any(_holds_owned(call.real(s)) for s in srcs):
            return OWNED_FILE
        cmd_writes = [_lands(call, s, d) for d in cmd_writes for s in srcs] or cmd_writes
    for w in cmd_writes + outs:
        if r := explorer_change(call, w):
            return r
    for w in removes:
        if not (seg.name == "mv" and _pw_capture_file(call, w)) and (r := explorer_change(call, w, removal=True)):
            return r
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
    the config's own profile), no write into the data folder or removal of it, and the explorer's writes and removals
    only in qa-out (_check_explorer_paths)."""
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
    above = [p for p in removes if gp.under_ci(p, gp.home()) and gp.ancestor_ci(p, gp.DATA_DIR)]
    sql_db = seg.name == "sqlite3" and (  # only qa-mem writes the data folder's DB; a read-only open is Claude Code's
        gp.mentions_data_dir(" ".join(seg.plain)) or any(gp.under_ci(call.real(w), gp.DATA_DIR) for w in words)
    )
    sql_db = sql_db and not sqlite_read(call, seg.plain)
    if above or sql_db or any(gp.under_ci(p, gp.DATA_DIR) for p in writes + removes):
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

    def __init__(self, text, after, ansi=""):
        words, self.outs, self.ins, self.after, self.redir_dollar, self.redir_glob = [], [], [], after, False, False
        self.ansi = ansi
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


def _env_opt_step(tok):
    """How many words an `env` option consumes (1 or 2), raising ValueError for -S / --split-string."""
    if tok.startswith("--"):
        name, eq, _ = tok[2:].partition("=")
        if name and "split-string".startswith(name) and len(name) >= 2:
            raise ValueError("env -S: its string is a command line")
        if not eq and (
            name in ("unset", "argv0", "env0-from") or (name and "chdir".startswith(name) and len(name) >= 2)
        ):
            return 2
        return 1
    if tok.startswith("-") and len(tok) > 1:
        for k, c in enumerate(tok[1:], 2):
            if c == "S":
                raise ValueError("env -S: its string is a command line")
            if c in ("u", "C", "a"):
                return 1 if tok[k:] else 2
    return 1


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
                tok = words[i].translate(PLAIN)
                if w == "command" and re.fullmatch(r"-[a-zA-Z]*[vV][a-zA-Z]*", tok):
                    return start  # `command -v`/`-V` only queries PATH
                if tok == "--":
                    i += 1
                    break
                if w == "env":
                    i += _env_opt_step(tok)
                    continue
                if w == "sudo" and tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
                    step = 1
                    for k, c in enumerate(tok[1:], 2):
                        if c in "ugCDprtUTh":
                            step = 1 if tok[k:] else 2
                            break
                    i += step
                    continue
                i += 2 if tok in WRAPPERS[w] else 1
            i += w == "timeout"  # its duration
        else:
            return i
    return None


def _join_chdir(base, nxt):
    return nxt if not base or nxt.startswith(("/", "~")) else os.path.join(base, nxt)


def wrapper_chdir(seg):
    """The folder `env -C DIR` or `sudo -D DIR` runs seg's program in, or None (last match wins per wrapper)."""
    lead = [w.translate(PLAIN) for w in seg.words[: seg.i or 0]]
    result, cur, wrapper, i = None, None, "", 0
    while i < len(lead):
        w = lead[i]
        p = prog_name(w)
        if p in WRAPPERS and (not wrapper or not w.startswith("-")):
            if cur is not None:
                result, cur = _join_chdir(result, cur), None
            wrapper = p
            i += 1
            continue
        if w == "--":
            wrapper = ""
            i += 1
            continue
        if wrapper == "env":
            if w.startswith("--"):
                name, eq, val = w[2:].partition("=")
                if name and "chdir".startswith(name) and len(name) >= 2:
                    if eq:
                        cur = val
                    elif i + 1 < len(lead):
                        cur, i = lead[i + 1], i + 1
                elif not eq and name in ("unset", "argv0", "env0-from"):
                    i += 1
            elif w.startswith("-") and len(w) > 1:
                for k, c in enumerate(w[1:], 2):
                    if c == "C":
                        if w[k:]:
                            cur = w[k:]
                        elif i + 1 < len(lead):
                            cur, i = lead[i + 1], i + 1
                        break
                    if c in ("u", "a"):
                        if not w[k:]:
                            i += 1
                        break
        elif wrapper == "sudo":
            if w.startswith("--"):
                name, eq, val = w[2:].partition("=")
                if name == "chdir":
                    if eq:
                        cur = val
                    elif i + 1 < len(lead):
                        cur, i = lead[i + 1], i + 1
                elif not eq and w in WRAPPERS["sudo"]:
                    i += 1
            elif w.startswith("-") and len(w) > 1:
                for k, c in enumerate(w[1:], 2):
                    if c == "D":
                        if w[k:]:
                            cur = w[k:]
                        elif i + 1 < len(lead):
                            cur, i = lead[i + 1], i + 1
                        break
                    if c in "ugCprtUTh":
                        if not w[k:]:
                            i += 1
                        break
        elif wrapper and w in WRAPPERS[wrapper]:
            i += 1
        i += 1
    return _join_chdir(result, cur) if cur is not None else result


def prog_name(word):
    """A program word's name: its basename without `@version`; `@playwright/cli` runs playwright-cli."""
    return "playwright-cli" if word.startswith("@playwright/cli") else re.sub(r"@[^/]*$", "", os.path.basename(word))


def blocker_of(seg, word):
    """What a segment with no program name is called in the call trace: a fixed word or its program's file name, never
    its raw first word, which holds a typed value (`NAME=value` alone) or a path (a qa-mem that is not the plugin's)."""
    if not seg.words:
        return "a redirection"
    if seg.i is None and "=" in seg.words[0]:
        return "an assignment"
    return prog_name(word or seg.words[0].translate(PLAIN)) or "a path"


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
    """Where a $'…' string that opens before k ends (past its closing quote; > len(cmd) when unclosed)."""
    while k < len(cmd) and cmd[k] != "'":
        k += 2 if cmd[k] == "\\" else 1
    return k + 1


def read_bash(cmd):
    """(segments, kind): the call's simple commands cut at its unquoted ;, &&, ||, | and newlines (Segment), or None
    for a form read here only roughly ($(…), a backquote, a heredoc, a subshell or { group }, &, |&, process
    substitution, an unclosed quote); kind is 'subst' for $(…) / backquote, 'grouped' for &, |&, (…), {…}, <(…), >(…),
    ;;, else ''. cmd has no line continuation (strip_continuations)."""
    parts, buf, raw_buf, has_ansi = [], [], [], False
    q, i, odd, subst, grouped, after, start = None, 0, False, False, False, "", True
    while i < len(cmd):
        c, nxt, step, raw_piece = cmd[i], cmd[i + 1 : i + 2], 1, None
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
            end = _ansi_end(cmd, i + 2)
            odd = odd or end > len(cmd)
            buf.append(DOLLAR)
            raw_piece = cmd[i + 2 : end - 1] if end <= len(cmd) else cmd[i + 2 :]
            has_ansi = True
            step = end - i
        elif c == "$" and nxt == "$":  # the shell's pid: a second $ that would open $'…' to a reader
            odd = True
            buf.append(DOLLAR)
            step = 2
        elif c == "$" and nxt == "{":
            end = cmd.find("}", i)
            odd = odd or not re.match(r"\$\{[A-Za-z_]\w*\}", cmd[i:])  # ${x:-…} holds words of its own
            buf.append(DOLLAR)
            step = (end if end >= 0 else len(cmd)) - i + 1
        elif c == "$" and nxt == "[":  # deprecated bash arithmetic expansion $[…]
            end = cmd.find("]", i)
            odd = True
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
            raw_piece = ""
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
            if op == "\n" and not "".join(buf).strip() and after in ("&&", "||", "|"):
                # in bash, a newline (or comment line) right after &&, || or | continues that operator
                buf, raw_buf, has_ansi, step, start = [], [], False, 1, True
            else:
                parts.append(("".join(buf), after, "".join(raw_buf) if has_ansi else ""))
                buf, raw_buf, has_ansi, after, step, start = [], [], False, op, len(op), True
            raw_piece = ""
        else:
            buf.append(c)
        if raw_piece != "":
            raw_buf.append(cmd[i : i + step] if raw_piece is None else raw_piece)
        i += step
    parts.append(("".join(buf), after, "".join(raw_buf) if has_ansi else ""))
    kind = "subst" if subst else "grouped" if grouped else ""
    dangling = not parts[-1][0].strip() and parts[-1][1] in ("&&", "||", "|")
    if (
        odd
        or q
        or dangling
        or any(not parts[k][0].strip() and parts[k + 1][1] in ("&&", "||", "|") for k in range(len(parts) - 1))
    ):
        return None, kind
    try:
        return [Segment(t, a, ansi) for t, a, ansi in parts if t.strip()], kind
    except (ValueError, StopIteration):
        return None, kind


def _cd_operand(args):
    """The operand of `cd [-L|-P|-e|-@]* [--] [DIR]` ('' for bare cd, '-' for OLDPWD, None when invalid)."""
    i = 0
    while i < len(args) and args[i] in ("-L", "-P", "-e", "-@"):
        i += 1
    if i < len(args) and args[i] == "--":
        i += 1
    rest = args[i:]
    if len(rest) > 1 or (rest and rest[0].startswith("-") and rest[0] != "-"):
        return None
    return rest[0] if rest else ""


def _cd_targets(call, args, cwds, oldpwds):
    """(valid resolved target dirs across cwds, is_bare_arg) for a `cd` command."""
    op = _cd_operand(args)
    if op is None:
        return set(), False
    if op == "":
        h = gp.home()
        return ({h} if os.path.isdir(h) else set()), False
    if op == "-":
        return {d for d in oldpwds if os.path.isdir(d)}, False
    bare = not op.startswith(("/", "~", "./", "../")) and op not in (".", "..")
    targets, saved = set(), call.cwd
    try:
        for c in sorted(cwds):
            call.cwd = c
            t = call.real(op)
            if os.path.isdir(t):
                targets.add(t)
    finally:
        call.cwd = saved
    return targets, bare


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
        "invcEFoqwxhHrRlL",  # -r, -R: folders of the read set (walk_ok)
        {"A": NUM, "B": NUM, "C": NUM, "m": NUM, "e": ANY},
        {
            "context": NUM,
            "max-count": NUM,
            "ignore-case": None,
            "count": None,
            "line-number": None,
            "regexp": ANY,
            "include": ANY,  # the files a walk reads, by name
        },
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
TZ_ASSIGN_RE = re.compile(r"TZ=[A-Za-z_]+(/[A-Za-z0-9_+-]+)*")  # one literal IANA zone before bare `date` (ADR 0002)
READ_ONLY = TEXT_TOOLS | set(FILTERS) | {"ls"}
SED_PRINT_RE = re.compile(r"\d+(,\d+)?p")  # sed's one approved script: a line or a range printed, nothing run
SED_SUB_RE = re.compile(r"s/[^/\\\n]*/[^/\\\n]*/g?")  # the explorer's sed -i script: one substitution, no e or w flag
TRUNCATE = ("c", {"s": NUM}, {"size": NUM, "no-create": None}, "files")  # truncate -s N [-c] FILE…, as a FILTERS spec
GLOB_TOOLS = ("ls", "cat", "head", "tail", "wc", "grep", "sed")  # a glob in a path's last part (glob_words)
MAX_MATCHES = 5000  # the entries a glob or grep -r is checked over; past it the call is the host's to decide
# awk's ways out: run (system, |), write (>), read (getline, ARGV/ARGC/SYMTAB naming a file), the environment, gawk's
# @include/@load and indirect calls; a comparison with > is the host's to judge
AWK_BAD = re.compile(r"system|getline|ENVIRON|ARGV|ARGC|SYMTAB|PROCINFO|FUNCTAB|extension|[|>@]")
AWK_ASSIGN = re.compile(r"[A-Za-z_]\w*=")  # an awk operand of this shape sets a variable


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
            if name not in longs or (longs[name] is None and bool(eq)):
                return None
            if longs[name] is None:
                opts.append((name, None))
            else:
                v = val if eq else next(it, None)
                if v is None or not re.fullmatch(longs[name], v):
                    return None
                opts.append((name, v))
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


def read_set(call):
    """The folders the fast path reads, for every caller (ADR 0002, #41): qa-out (and the marker's run), the project's
    and the run's .playwright-cli/ captures, the plugin's references."""
    pw = {os.path.join(r, ".playwright-cli") for r in (call.project, call.run) if r}
    return {*call.qa_outs, call.run, *pw, REFERENCES} - {None}


def run_read(call, w, folder=False):
    """w is a file (with folder, or a folder) the guard approves a read of: in the read set (read_set), as written and
    really; never a link, a secret, ~+, ~- or ~user."""
    lex, real = _lexical(call, w), call.real(w)
    if re.match(r"~[^/]", w) or not lex or not real or os.path.islink(lex) or (os.path.isdir(real) and not folder):
        return False
    secrets, roots = call.secrets(config=False), read_set(call)
    inside = lambda p: any(gp.under(p, r) for r in roots)
    return inside(lex) and inside(real) and not is_secret(real, secrets) and not is_secret(lex, secrets)


def walk_ok(call, w, follow):
    """grep -r's walk of w (a file, or a folder of the read set): no secret in it, at most MAX_MATCHES entries, and
    with -R, which follows links, no link (-r skips one)."""
    secrets, n = call.secrets(config=False), 0
    for top, dirs, files in os.walk(call.real(w)):
        for name in dirs + files:
            n, p = n + 1, os.path.join(top, name)
            if n > MAX_MATCHES or is_secret(p, secrets) or (follow and os.path.islink(p)):
                return False
    return True


def _glob_re(last):
    """A glob's last part (read_bash's marks) as a regex matching a superset of what bash matches with any of its
    options (dotglob, nocaseglob), or None for a bracket it doesn't read ([[:alpha:]], [], a quoted ])."""
    rx, k = [], 0
    while k < len(last):
        c = last[k]
        if c == GLOBS["["]:
            m = re.match(r"([!^]?)([\w.-]+)\]", last[k + 1 :])
            if not m:
                return None
            rx.append(f"[{'^' if m[1] else ''}{m[2]}]")
            k += m.end()
        else:
            rx.append({GLOBS["*"]: ".*", GLOBS["?"]: "."}.get(c) or re.escape(c))
        k += 1
    try:
        return re.compile("".join(rx), re.I | re.S)
    except re.error:  # a range out of order: [z-a]
        return None


def glob_words(call, seg):
    """seg's words with each glob in a path's last part replaced by its matches (a GLOB_TOOLS command, #41), or None:
    a glob in a folder part or a redirection, a bracket it doesn't read, no match, a match it can't read (run_read:
    a link, a secret, outside the read set) or past MAX_MATCHES. Each match is checked, so bash's order doesn't
    matter."""
    if seg.redir_glob or (seg.name not in GLOB_TOOLS and any(g in "".join(seg.words) for g in GLOBS.values())):
        return None
    out = []
    for word, plain in zip(seg.words[(seg.i or 0) + 1 :], seg.plain, strict=True):
        if not any(g in word for g in GLOBS.values()):
            out.append(plain)
            continue
        head, sep, last = word.rpartition("/")
        rx = _glob_re(last)
        if rx is None or any(g in head for g in GLOBS.values()):
            return None
        folder = (head + sep).translate(PLAIN)
        try:
            names = os.listdir(os.path.join(call.cwd, os.path.expanduser(folder or ".")))
        except OSError:
            return None
        names += [".", ".."] if last.startswith(".") else []
        found = sorted(folder + n for n in names if rx.fullmatch(n))
        if (
            not found
            or len(found) > MAX_MATCHES
            or any(f.startswith("-") or not run_read(call, f, True) for f in found)
        ):
            return None
        out += found
    return out


def sed_print(seg):
    """`sed -n 'N[,M]p' [file…]`: a line or a range printed, a script that runs, reads or writes nothing more."""
    w = seg.plain
    return len(w) >= 2 and w[0] == "-n" and bool(SED_PRINT_RE.fullmatch(w[1])) and not any(a[:1] == "-" for a in w[2:])


def sed_ok(call, seg):
    """A sed_print command on a pipe or input redirection, or whose files are in the read set (run_read)."""
    if not sed_print(seg):
        return False
    files = seg.plain[2:]
    return (seg.after == "|" or bool(seg.ins)) if not files else all(run_read(call, w) for w in files)


def awk_ok(call, seg):
    """`awk [-F SEP] [-v NAME=VALUE]… 'PROGRAM' [FILE…]` (#41): a program free of AWK_BAD, on a pipe or on files of
    the read set (run_read); no -f, no other option, no operand that sets a variable."""
    w, k = seg.plain, 0
    while k < len(w) and w[k][:2] in ("-F", "-v"):
        flag, value = w[k][:2], w[k][2:]
        if not value:  # -F SEP, -v NAME=VALUE: the next word
            k += 1
            if k >= len(w):
                return False
            value = w[k]
        k += 1
        if flag == "-v" and not _awk_var(value):
            return False
    if k >= len(w) or w[k].startswith("-") or AWK_BAD.search(w[k]):
        return False
    files = w[k + 1 :]
    if not files:
        return seg.after == "|" or bool(seg.ins)
    return all(not f.startswith("-") and not AWK_ASSIGN.match(f) and run_read(call, f) for f in files)


def _awk_var(value):
    """A -v NAME=VALUE whose NAME is a plain variable, none of AWK_BAD's."""
    return bool(AWK_ASSIGN.match(value)) and not AWK_BAD.search(value.split("=", 1)[0])


def _project_root(call, w):
    """w is the project root itself (no subfolder, symlink, secret, ~+, ~- or ~user): cd into the project root is
    approved so later commands run from there without widening read_set."""
    lex, real = _lexical(call, w), call.real(w)
    return bool(
        call.project
        and not re.match(r"~[^/]", w)
        and lex
        and not os.path.islink(lex)
        and lex == call.project
        and real == call.project
        and not is_secret(real, call.secrets(config=False))
    )


def cd_ok(call, seg):
    """`cd [-P|-L] DIR` (#41, ADR 0002) into a folder of the read set or the project root, with no redirections; a bare
    name only with no CDPATH, which could send bash elsewhere. Not `cd -`, not a bare cd. check_bash approves it only
    as segment 0 followed strictly by `&&`."""
    w = seg.plain
    if seg.ins or seg.outs or not w or w[-1].startswith("-") or any(f not in ("-P", "-L") for f in w[:-1]):
        return False
    d, real = w[-1], call.real(w[-1])
    bare = not d.startswith(("/", "~", "./", "../")) and d not in (".", "..")
    if bare and os.environ.get("CDPATH"):
        return False
    return (
        (run_read(call, d, folder=True) or _project_root(call, d)) and os.path.isdir(real) and os.access(real, os.X_OK)
    )


def filter_ok(call, seg):
    """A FILTERS command: its flags allowlisted, its operands its input or files of the read set (run_read), grep -r's
    folders walked (walk_ok), jq's program free of JQ_BAD."""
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
    if seg.name == "grep" and {"r", "R"} & {k for k, _ in opts}:  # with no operand it walks its folder, not its input
        follow = "R" in {k for k, _ in opts}
        return all(run_read(call, w, folder=True) and walk_ok(call, w, follow) for w in ops or ["."])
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


def explorer_edit(call, seg):
    """The explorer's file commands, approved on qa-out (explorer_change): rm [-f] [-r], mkdir [-p], tee [-a],
    truncate -s N [-c], sed -i 's/A/B/[g]' FILE…, and cp/mv [-f] [-n] SRC… DST of files it reads at once (run_read)."""
    w, name = seg.plain, seg.name
    flags, ops = [a for a in w if a.startswith("-")], [a for a in w if not a.startswith("-")]
    ok = lambda paths, removal=False: bool(paths) and not any(explorer_change(call, p, removal) for p in paths)
    if name == "rm":
        return all(re.fullmatch(r"-[frR]+|--(force|recursive)", f) for f in flags) and ok(ops, True)
    if name in ("mkdir", "tee"):
        return all(f in {"mkdir": ("-p", "--parents"), "tee": ("-a", "--append")}[name] for f in flags) and ok(ops)
    if name == "truncate":
        parsed = parse_args(TRUNCATE, w)
        return parsed is not None and any(k in ("s", "size") for k, _ in parsed[0]) and ok(parsed[1])
    if name == "sed":
        return flags == w[:1] == ["-i"] and len(w) > 2 and bool(SED_SUB_RE.fullmatch(w[1])) and ok(w[2:])
    if name in ("cp", "mv"):
        srcs, dst = ops[:-1], ops[-1:]
        moved = name == "cp" or not any(explorer_change(call, s, True) for s in srcs if not _pw_capture_file(call, s))
        return (
            all(re.fullmatch(r"-[fn]+|--(force|no-clobber)", f) for f in flags)
            and bool(srcs)
            and all(run_read(call, s) for s in srcs)
            and ok([_lands(call, s, dst[0]) for s in srcs])
            and moved
        )
    return False


def approvable(call, seg):
    """Rule 7 for one command, a closed grammar: its program first (or one leading literal `TZ=<IANA>` before bare
    `date`, ADR 0002), no word the shell fills in, a glob only in a path's last part of a GLOB_TOOLS command
    (glob_words), input only from the read set, output only to a run file (the explorer's: anywhere explorer_change
    takes); and then a checked playwright-cli call, qa-mem, a read of acli, sleep up to 120, cd into the read set or
    project root, a TEXT_TOOLS command, a FILTERS command, awk, sed -n, ls of the read set, or the explorer's file
    commands on qa-out (explorer_edit). Anything else is the host's to decide."""
    outs = [o for o in seg.outs if o not in STREAMS]
    outs_ok = (
        not any(explorer_change(call, o) for o in outs)
        if call.explorer
        else all(call.in_run(call.real(o)) for o in outs)
    )
    tz_date = seg.i == 1 and seg.name == "date" and bool(TZ_ASSIGN_RE.fullmatch(seg.words[0]))
    if (seg.i != 0 and not tz_date) or seg.redir_dollar or DOLLAR in "".join(seg.words) or not outs_ok:
        return False
    first = seg.words[seg.i].translate(PLAIN)
    if "/" in first and not (seg.name == "qa-mem" and call.real(first) == gp.PLUGIN_QA_MEM):
        return False  # a program by its path may be any file of that name: only a bare name is approved
    if any(w.startswith(("~+", "~-")) for w in [*seg.plain, *seg.outs, *seg.ins]):
        return False  # bash's $PWD and $OLDPWD, not folders named so
    if not all(run_read(call, i) for i in seg.ins):
        return False
    words = glob_words(call, seg)
    if words is None:
        return False
    if words != seg.plain:  # the command as bash runs it, its globs matched
        view = object.__new__(Segment)
        view.__dict__.update(vars(seg), plain=words)
        seg = view
    name = seg.name
    if name in ("playwright-cli", "qa-mem"):
        return True
    if name == "acli":  # checked already: a read, auth, help or the version; never a sign-in or a browser
        return acli_action(words)[0] not in ACLI_WRITE and not {"--web", "login"} & set(words)
    if name == "sleep":
        return len(words) == 1 and bool(re.fullmatch(r"\d+(\.\d+)?", words[0])) and float(words[0]) <= 120
    if name == "cd":
        return cd_ok(call, seg)
    if name in TEXT_TOOLS:
        return text_ok(seg)
    if name in FILTERS:
        return filter_ok(call, seg)
    if name == "awk":
        return awk_ok(call, seg)
    if name == "sed" and sed_ok(call, seg):
        return True
    if name == "ls":
        flags, targets = [w for w in words if w.startswith("-")], [w for w in words if not w.startswith("-")]
        return all(re.fullmatch(r"-[la1htrS]+", f) for f in flags) and all(
            run_read(call, w, folder=True) for w in targets or [call.cwd]
        )
    return call.explorer and explorer_edit(call, seg)


# ---------- one call ----------
class Call:
    """One tool call being decided: who makes it, where, its run marker, and what it is held for or kept from."""

    def __init__(self, data):
        self.cwd, self.role = gp.cwd_of(data), gp.agent_role(data)
        _, marker = gp.marker_of(data)
        self.explorer, self.marker = self.role in gp.EXPLORERS, marker or {}
        run, project = self.marker.get("run_dir"), os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or self.cwd)
        self.run = os.path.realpath(run) if isinstance(run, str) and run else None
        self.project = project if project not in ("/", gp.home()) else None  # the files a filter may read
        bases = {self.cwd, os.environ.get("CLAUDE_PROJECT_DIR")}
        self.roots = gp.run_roots(bases)
        # where the explorer writes (rule 5) and the fast path reads (read_set)
        self.qa_outs = {os.path.realpath(gp.qa_out_of(b)) for b in bases if b}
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
# the held commands' words, as the shell reads the call: O(n) independent checks (no quadratic .*? backtracking)
_HELD_SINGLE_RE = re.compile(r"bug-submit|codemap-forget|session-reset")
_HELD_FORGET_RE = re.compile(r"(?<![\w-])forget(?![\w-])")


def mentions_held(text):
    """Whether `text` names any held qa-mem command's words."""
    return bool(
        _HELD_SINGLE_RE.search(text)
        or ("findings" in text and _HELD_FORGET_RE.search(text))
        or ("setup-permissions" in text and "--apply" in text)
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


def _unread_path_reason(texts, subject):
    if any(map(gp.mentions_profile, texts)):
        return PROFILE_REASON
    if any(map(gp.mentions_data_dir, texts)):
        return DB_REASON.format(subject)
    return None


def _is_plugin_qa_mem(call, word, cwds):
    saved = call.cwd
    try:
        for c in sorted(cwds):
            call.cwd = c
            if call.real(word) == gp.PLUGIN_QA_MEM:
                return True
        return False
    finally:
        call.cwd = saved


def check_bash(call, cmd):
    if re.search("[\ue000-\ue005]", cmd):  # the reader's own marks: a word holding one would be misread
        return "a private-use character (U+E000-U+E005) in a call: spell it in plain text"
    if any((c < " " and c not in "\t\n") or c == "\x7f" for c in cmd):  # shlex splits a word at \r, bash doesn't
        return "a control character (a carriage return, an escape) in a call: the guard and bash would read it apart"
    raw, cmd = cmd.replace("\\\n", ""), strip_continuations(cmd)
    segs, kind = read_bash(cmd)
    if mentions_held(gp.as_read(cmd)) and not hold_ok(call, cmd, segs):
        return HOLD_ALONE
    if segs is None:  # a form read only roughly: Claude Code's check, denied only when it names what the rules keep
        call.block("$(…)" if kind == "subst" else "a form the guard doesn't read")
        texts = (cmd, gp.as_read(cmd), raw, gp.as_read(raw))  # raw: every continuation gone, wherever it stood
        return _unread_path_reason(texts, "a command the guard can't read")
    orig_cwd = call.cwd
    cwds, oldpwds = {orig_cwd}, set()
    try:
        for k, seg in enumerate(segs):
            word = seg.words[seg.i].translate(PLAIN) if seg.i is not None else ""
            if seg.name == "qa-mem" and "/" in word and not _is_plugin_qa_mem(call, word, cwds):
                seg.name = ""  # a script of that name, not the plugin's
            name = seg.name
            if seg.ansi and (
                r := _unread_path_reason((seg.ansi, gp.as_read(seg.ansi)), name or "a command the guard can't read")
            ):
                return r
            unread = {w.translate(PLAIN) for w in seg.words[(seg.i or 0) + 1 :] if DOLLAR in w}
            chdir = wrapper_chdir(seg)
            for c in sorted(cwds):
                call.cwd = c
                if chdir:
                    call.cwd = call.real(chdir)  # its paths are read from where it runs
                r = (
                    (call.explorer and check_explorer(seg))
                    or (name == "playwright-cli" and check_pw(call, seg.plain, unread))
                    or (name == "acli" and check_acli(seg.plain, unread))
                    or (name == "qa-mem" and check_qamem(call, seg.plain))
                    or check_paths(call, seg)
                )
                if r:
                    return r
            if len(cwds) == 1:
                call.cwd = next(iter(cwds))
                if not approvable(call, seg):
                    call.block(name or blocker_of(seg, word))
            else:
                call.block(name or blocker_of(seg, word))
            if name == "cd":
                later = [s.after for s in segs[k + 1 :]]
                into_pipe = later[:1] == ["|"]  # it runs in the pipe's subshell
                no_redirs = not seg.ins and not seg.outs
                plain_cd = (
                    seg.i == 0
                    and DOLLAR not in "".join(seg.words)
                    and not any(g in "".join(seg.words) for g in GLOBS.values())
                )
                if not into_pipe:
                    targets, bare = _cd_targets(call, seg.plain, cwds, oldpwds)
                    sure_replace = (
                        k == 0
                        and plain_cd
                        and no_redirs
                        and later[:1] == ["&&"]
                        and len(targets) == 1
                        and not (bare and os.environ.get("CDPATH"))
                        and os.access(next(iter(targets)), os.X_OK)
                    )
                    if sure_replace:
                        oldpwds = set(cwds)
                        cwds = targets
                    elif targets:
                        oldpwds |= cwds
                        cwds |= targets
                    else:
                        call.block("cd")
                    if len(cwds) > 8:
                        call.block("cd")
                        texts = (cmd, gp.as_read(cmd), raw, gp.as_read(raw))
                        if r := _unread_path_reason(texts, "a command the guard can't read"):
                            return r
                        if any(gp.in_profile(c) for c in cwds):
                            return PROFILE_REASON
                        if any(gp.under_ci(c, gp.DATA_DIR) for c in cwds):
                            return DB_REASON.format("a command the guard can't read")
                        cwds = {orig_cwd, *sorted(cwds - {orig_cwd})[:7]}
                    if len(oldpwds) > 8:
                        oldpwds = {orig_cwd, *sorted(oldpwds - {orig_cwd})[:7]}
                else:
                    call.block("cd")
                # ADR 0002 (2026-12-08 circuit breaker): approve cd only as segment 0, with no redirections,
                # followed strictly by && (and later segments chained only by && or |)
                if k != 0 or not no_redirs or (later and (later[0] != "&&" or bool(set(later) - {"&&", "|"}))):
                    call.block("cd")
    finally:
        call.cwd = orig_cwd
    return None


# ---------- 3, 5, 6, 7 the file tools ----------
CODE_MAP_RE = re.compile(r"code-map-(frontend|backend|tests)(-\d+)?\.json")


# lib's core.RUN_ROOTS_ONLY (tests/test_guard.py LibMirrorsGuard pins the two): qa-out's folders that are no run
RUN_ROOTS_ONLY = ("runs", "tickets", "archive", "init", "traces", "bug-drafts")


def explorer_reads(call):
    """The folders whose reads the explorer's file tools get at once: its run (any run of the project when no marker
    pins one), the browser's .playwright-cli/ captures and the plugin's references."""
    pw = {os.path.join(r, ".playwright-cli") for r in (call.project, call.run) if r}
    return {*({call.run} if call.run else call.roots), *pw, REFERENCES} - {None}


def reference_files():
    """config explorerReferenceFiles (default none): the files the explorer may Read at once, as real paths. An entry
    counts only as a `.md` regular file under ~/.claude/skills/, spelled ~/… or absolute, normalized, with no `$` and
    reached through no link; any other entry is ignored."""
    listed = gp.config_json().get("explorerReferenceFiles")
    root, found = os.path.join(gp.home(), ".claude", "skills"), set()
    for x in listed if isinstance(listed, list) else []:
        if not (isinstance(x, str) and x.endswith(".md") and "$" not in x):
            continue
        p = os.path.join(gp.home(), x[2:]) if x.startswith("~/") else x
        if not os.path.isabs(p) or os.path.normpath(p) != p or not gp.under(p, root):
            continue
        try:
            if os.path.realpath(p, strict=True) == p and stat.S_ISREG(os.lstat(p).st_mode):
                found.add(p)
        except (OSError, ValueError):  # missing, a link loop: not one
            continue
    return found


def reference_read(tin):
    """A Read of one file reference_files lists: every path the call gives, as written and normalized, names it
    exactly (absolute or ~/), so no relative path, `..`, sibling, folder or link to it counts."""
    files = reference_files()
    paths = gp.tool_paths(tin)
    return (
        bool(files) and bool(paths) and all(p.startswith(("/", "~/")) and os.path.expanduser(p) in files for p in paths)
    )


def _expand_braces(pat, limit=16):
    """Expand one `{a,b}` brace group into up to `limit` alternatives so Glob secret checks catch `~/{.ssh,x}/*`."""
    m = re.search(r"\{([^{}]+)\}", pat)
    if not m or "," not in m.group(1):
        return [pat]
    head, tail = pat[: m.start()], pat[m.end() :]
    return [head + alt + tail for alt in m.group(1).split(",")[:limit]]


def _glob_hits_secret(call, bases, pattern, roots):
    """Whether a Glob pattern with metacharacters (`*`, `?`, `[`, `{`) in a directory segment can match any secret
    folder (`SECRET_DIRS`, `.env*`, `.git/config`, or `roots`)."""
    for alt in _expand_braces(pattern):
        for base in bases:
            full = os.path.join(base, alt) if alt else base
            if is_secret(call.real(full), roots):
                return True
            if not any(c in alt for c in "*?["):
                continue
            parts = Path(os.path.expanduser(full)).parts
            # split at first glob component: everything before it is the static prefix
            idx = next((i for i, part in enumerate(parts) if any(c in part for c in "*?[")), len(parts))
            if idx >= len(parts) - 1:
                continue  # glob only in filename, not in a directory segment
            seg = parts[idx].lower()
            if any(fnmatch.fnmatchcase(sd, seg) for sd in SECRET_DIRS | {".env", ".git"}):
                return True
            prefix = call.real(str(Path(*parts[:idx])) if idx else ".")
            for r in roots:
                if gp.ancestor_ci(prefix, r):
                    rel = os.path.relpath(r.lower(), prefix.lower()).split(os.sep)[0]
                    if fnmatch.fnmatchcase(rel, seg):
                        return True
    return False


MCP_FS_WRITE_WORDS = MCP_WRITE_WORDS | {"mkdir", "rmdir", "unlink", "rename", "copy", "append", "truncate"}


def check_mcp_paths(call, tool, tin):
    """Path protection for MCP filesystem or other path-taking tools outside FILE_TOOLS (rule 3, 5, 6)."""
    raw_paths = gp.explicit_paths(tin)
    if not raw_paths:
        return None
    paths = [call.real(p) for p in raw_paths]
    if any(map(gp.in_profile, paths)):
        return PROFILE_REASON
    bare = tool[len("mcp__") :].rpartition("__")[2] if tool.startswith("mcp__") else tool
    words = {w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", bare)}
    write_like = bool(words & MCP_FS_WRITE_WORDS)
    if write_like and any(gp.under_ci(p, gp.DATA_DIR) for p in paths):
        return DB_REASON.format(tool)
    if call.role == "qa-mapper":
        if write_like:
            return "the qa-mapper writes only qa-out/init/code-map-<area>[-<n>].json, the `out` its prompt names"
        if any(is_secret(p, call.secrets()) for p in paths):
            return (
                "the qa-mapper reads source only; secrets (.env, keys, credentials, qa-sdet data, config) stay closed"
            )
    if call.explorer:
        if write_like:
            return next(filter(None, (explorer_change(call, p) for p in raw_paths)), None)
        if any(is_secret(p, call.secrets(config=False)) for p in paths):
            return "the explorer reads no secret (.env, keys, credentials, qa-sdet data)"
    return None


def check_files(call, tool, tin, exact=True):
    """(deny reason, approve) for a file tool: rules 3, 5 and 6."""
    given, raw_paths = gp.tool_paths(tin), gp.explicit_paths(tin)
    search_bases = raw_paths or (["."] if tool in gp.SEARCH_TOOLS else [])
    paths = [call.real(p) for p in search_bases]
    pat = gp.clean(tin["pattern"]) if tool == "Glob" and tin.get("pattern") else ""
    if pat:
        paths += [call.real(os.path.join(b, pat)) for b in (raw_paths or ["."])]
    write = tool in gp.WRITE_TOOLS
    if any(map(gp.in_profile, paths)):
        return PROFILE_REASON, False
    if write and any(gp.under_ci(p, gp.DATA_DIR) for p in paths):
        return DB_REASON.format(tool), False
    can_approve = exact and not gp.has_extra_path_keys(tin) and (bool(given) or tool in gp.SEARCH_TOOLS)
    if call.role == "qa-mapper":
        init = {os.path.join(gp.qa_out_of(b), "init") for b in (call.cwd, os.environ.get("CLAUDE_PROJECT_DIR")) if b}
        if write:
            if not raw_paths:
                return None, False
            ok_write = all(
                "$" not in raw
                and (lex := _lexical(call, raw))
                and os.path.dirname(lex) in init
                and CODE_MAP_RE.fullmatch(os.path.basename(lex))
                and os.path.dirname(call.real(raw)) in init
                and CODE_MAP_RE.fullmatch(os.path.basename(call.real(raw)))
                for raw in raw_paths
            )
            if not ok_write:
                return (
                    "the qa-mapper writes only qa-out/init/code-map-<area>[-<n>].json, the `out` its prompt names",
                    False,
                )
            return None, can_approve and tool in ("Write", "Edit")
        roots = call.secrets()
        above = tool in ("Grep", "Glob") and any(gp.ancestor_ci(p, r) for p in paths for r in roots)
        glob_secret = bool(pat) and _glob_hits_secret(call, raw_paths or ["."], pat, roots)
        if above or glob_secret or any(is_secret(p, roots) for p in paths):
            return (
                "the qa-mapper reads source only; secrets (.env, keys, credentials, qa-sdet data, config) stay closed",
                False,
            )
        mine = {call.project, *init, REFERENCES, *gp.source_paths()} - {None}
        return None, can_approve and bool(paths) and all(any(gp.under(p, r) for r in mine) for p in paths)
    if call.explorer and write:
        if not raw_paths:
            return None, False
        why = next(filter(None, (explorer_change(call, p) for p in raw_paths)), None)
        return why, not why and can_approve and tool in ("Write", "Edit")
    if call.explorer:  # its reads: no secret; any other outside its own folders is the host's to decide
        roots = call.secrets(config=False)
        above = tool in ("Grep", "Glob", "LS") and any(gp.ancestor_ci(p, r) for p in paths for r in roots)
        glob_secret = bool(pat) and _glob_hits_secret(call, raw_paths or ["."], pat, roots)
        if above or glob_secret or any(is_secret(p, roots) for p in paths):
            return "the explorer reads no secret (.env, keys, credentials, qa-sdet data)", False
        mine = explorer_reads(call)
        if tool == "Read":
            mine.add(os.path.realpath(gp.CONFIG))
        own = can_approve and bool(paths) and all(any(gp.under(p, r) for r in mine) for p in paths)
        return None, own or (exact and tool == "Read" and not gp.has_extra_path_keys(tin) and reference_read(tin))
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
    if canon := gp.canonical_file_tool(tool):
        r, approve = check_files(call, canon, tin, exact=(tool in gp.FILE_TOOLS))
        return r, approve, None, None
    return check_jira_mcp(tool) or check_mcp_paths(call, tool, tin), False, None, None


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
