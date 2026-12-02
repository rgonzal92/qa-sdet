#!/usr/bin/env python3
"""PreToolUse guard for qa-sdet: a mistake-preventer for QA work (guard_paths.in_scope), not a sandbox. Its rules, as
docs/GUIDE.md "Safety" lists them: 1 Jira stays read-only. 2 The browser goes only to allowedHosts, keeps its session
secrets, injects faults only with --faults, and a press on Delete or Remove asks the user (not a qa-sdet- record's, nor
the explorer's confirm right after one: the call trace keeps that press). 3 Nobody reads the browser
profile or writes the data folder. 4 qa-mem removals and settings changes ask. 5 The qa-explorer writes only its run,
reads no secret, runs no inline code, no other agent, no coordinator command, and fetches only from allowedHosts. 6 The
qa-mapper reads no secret and writes only its code map. 7 A plain call made of checked QA tools and read-only filters is
approved at once. 8 A guard error on QA work denies it.

A command it can't read simply ($(…), a backquote, a heredoc, a subshell, &) gets no decision: Claude Code's own
permission check decides it. Obfuscation is out of scope."""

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
MEMORY_WORD = "qa-mem removal or setup"
HELD = {
    gp.RISKY_WORD: "a click or drag on a control named Delete or Remove: confirm that it is yours to press",
    MEMORY_WORD: "this qa-mem command removes what memory holds or changes Claude Code's settings",
}
EXPANDS = "a playwright-cli, acli or qa-mem call with a word the shell fills in ($VAR, $(…), a backquote) can't be "
EXPANDS += "checked, and an allow rule would run it; write the words out, and put text with a $ in single quotes"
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
    if (
        all(a in ("--version", "-v", "--help", "-h") for a in args)
        or args[-1:] in (["--help"], ["-h"])
        or (action and action not in ACLI_WRITE)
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
PW_SOURCES = ("--config", "--cdp", "--endpoint", "--extension")  # a config file or someone else's browser
SECRETS = "it prints session secrets; use requests / response-body, or one header with --raw eval and fetch"
PW_DENY = {
    "attach": "it connects to an unverified browser",
    "run-code": "it runs Node with the page object and can reach the host; use eval (page sandbox)",
    "delete-data": "it deletes the browser profile and with it the QA sign-in",
    "tracing-start": "a trace records every request with its headers and cookies; use requests / response-body",
    "state-save": "it writes the session's cookies to a file; the login lives in the main profile",
    "install": "it writes a workspace config or skills; run it yourself (`! playwright-cli install`)",
    **dict.fromkeys("cookie-list cookie-get request-headers response-headers".split(), SECRETS),
    **dict.fromkeys("localstorage-list localstorage-get sessionstorage-list sessionstorage-get".split(), SECRETS),
}
PW_DENY_EXPLORER = {  # the user's own session may run these; pages steer the explorer
    **dict.fromkeys(
        "cookie-clear cookie-delete cookie-set localstorage-clear localstorage-delete sessionstorage-clear "
        "sessionstorage-delete state-load".split(),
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
RISKY_RE, PRESSES = re.compile(r"(?i)delete|remove"), {"click", "dblclick", "drag"}
# the control a locator presses is its last part (not the dialog or list it sits in), and its name is its last string
LEAF_RE = re.compile(r"\.contentFrame\(\)\.|>>|\.(?=(?:getBy\w+|locator|filter|first|last|nth)\()")
QUOTED_RE = re.compile(r"""'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)\"""")
DELETES_RE = re.compile(r"(?i)\b(delete|remove)\b")  # the verb itself: `Deleted items` names no action
SAFE_PRESS_RE = re.compile(r"(?i)\s*(cancel|close|no|stay|keep|back|dismiss|undo|restore)\b")
READ_ROLES = {"tab", "heading", "link", "checkbox", "switch", "combobox", "option", "menuitemcheckbox"}
# typed into a delete's confirmation dialog: the word it asks for, the record's name, or into the dialog's own field
CONFIRM_TEXT_RE = re.compile(r"(?i)\s*(delete|remove|confirm|yes)\s*")
# the keys that clear that field before the word is typed (never one that presses, submits or leaves: Enter, Space, Tab)
CONFIRM_KEYS = {"control+a", "controlormeta+a", "meta+a", "backspace", "delete"}
# the field a click focuses to type it: a text field by its label, placeholder or role (the locator's last part)
CONFIRM_FIELD_RE = re.compile(
    r"""\s*\.?\s*(?:getBy(?:Label|Placeholder)\(|getByRole\(\s*['"](?:textbox|searchbox)['"])"""
)
# what may come between a qa-sdet- record's Delete press and its confirm: reads of the page, no action on it
PW_READS = set("snapshot screenshot find console requests network request-body response-body tab-list".split())


def pw_words(args):
    """(the verb, the positional words after it) of a playwright-cli call: an option's value is neither."""
    pos, skip = [], False
    for a in args:
        pos += [] if skip or a.startswith("-") else [a]
        skip = not skip and a in PW_VALUE_OPTS
    return (pos or [""])[0], pos[1:]


def risky_press(words):
    """Whether a press's target names a control that deletes or removes: its last part says Delete or Remove, and is
    not a Cancel, Close, Keep, Undo, Restore… (with no Delete or Remove in its name), nor a tab, filter or link of
    deleted or removed items. `Delete (cannot undo)` and a Delete button in any dialog still are."""
    leaf = LEAF_RE.split(words)[-1]
    if not RISKY_RE.search(leaf):
        return False
    said = [a or b for a, b in QUOTED_RE.findall(leaf)]
    label = said[-1] if said else leaf
    role = said[0] if said and leaf.lstrip(" .").startswith("getByRole") else ""
    if DELETES_RE.search(label) or label == leaf:
        return True
    return not (SAFE_PRESS_RE.match(label) or (role in READ_ROLES and re.search(r"(?i)deleted|removed", label)))


def confirm_typing(verb, rest):
    """A fill or type that answers a delete's confirmation: the word it asks for, the record's qa-sdet- name, or any
    text in a field of a dialog or named for the confirmation (a fill's or a run-cases type's first word)."""
    if verb not in ("fill", "type") or not rest:
        return False
    text, target = rest[-1], rest[0] if len(rest) > 1 else ""
    return bool(CONFIRM_TEXT_RE.fullmatch(text) or "qa-sdet-" in text or re.search(r"(?i)confirm|dialog", target))


def confirm_step(verb, rest):
    """A step of typing a delete's confirmation as a person does: the typing (confirm_typing), a key that clears the
    field (CONFIRM_KEYS), or a click on the field itself: a text field by locator (never a ref, a button or a control
    named like an action, `Confirm`), in a dialog or named for the confirmation."""
    if confirm_typing(verb, rest):
        return True
    if verb == "press":
        return len(rest) == 1 and rest[0].lower() in CONFIRM_KEYS
    if verb != "click" or len(rest) != 1 or risky_press(rest[0]):
        return False
    leaf = LEAF_RE.split(rest[0])[-1]
    said = [a or b for a, b in QUOTED_RE.findall(leaf)]
    return bool(
        CONFIRM_FIELD_RE.match(leaf)
        and not (said and CONFIRM_TEXT_RE.fullmatch(said[-1]))
        and re.search(r"(?i)confirm|dialog", rest[0])
    )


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


def check_pw(call, args):
    """Rule 2 for one playwright-cli call; a press on Delete or Remove is held (call.hold)."""
    (verb, rest), hosts = pw_words(args), call.hosts()
    kept = confirm_step(verb, rest) and call.explorer and (call.own or (call.own is None and call.after_own_delete()))
    if kept:
        call.own = True  # the confirmation typed between a qa-sdet- record's Delete press and its confirm
    elif verb not in PW_READS | PRESSES:  # an action between a Delete press and its confirm (eval included)
        call.own = False
    if opt := next((a.split("=", 1)[0] for a in args if a.split("=", 1)[0] in PW_SOURCES), None):
        return f"playwright-cli {opt} picks another browser or config; open it with qa-mem browser-open"
    if verb in PW_DENY:
        return f"playwright-cli {verb} blocked: {PW_DENY[verb]}"
    if call.explorer and verb in PW_DENY_EXPLORER and not (verb == "open" and "--profile" in " ".join(args)):
        return f"playwright-cli {verb} blocked for the explorer: {PW_DENY_EXPLORER[verb]}"
    if bad := next((u for u in rest if verb in ("goto", "open", "tab-new") and not gp.host_ok(u, hosts)), None):
        return f"playwright-cli {verb} to non-allowlisted host: {bad} (allowed: {sorted(hosts)})"
    if verb in ("route", "network-state-set") and call.marker.get("faults") is not True:
        return f"playwright-cli {verb} is fault injection; rerun the skill with --faults to allow it"
    if verb == "eval":
        return check_eval(" ".join(rest), hosts)
    if verb in PRESSES and risky_press(" ".join(rest)):
        own, confirm = "qa-sdet-" in " ".join(rest), call.explorer and call.after_own_delete()
        if not (own or confirm):
            call.hold(gp.RISKY_WORD)
        call.own = own  # a confirm is no record's delete: the next press asks
    elif verb in PRESSES and not kept:
        call.own = False
    return None


# ---------- 4 qa-mem; 5 what the explorer runs ----------
MANUAL_WRITES = set(
    "bug-status bug-sync inbox-sync stale answer remember forget signal-ignore signal-unignore codemap-forget "
    "plugin-log".split()
)
MARKER_WRITES = {"dispatch", "marker", "teardown"}
COORDINATOR_CMDS = {
    "report",
    "ingest",
    "ingest-pending",
    "prune",
    "codemap-scan",
    "dup-check",
    "next-action",
    "teardown",
    "rundir",  # makes and renames run folders
    "migrate-folders",
}
SHELLS, INTERP_RE = {"bash", "sh", "zsh", "dash", "ksh", "fish"}, re.compile(r"python[\d.]*|node|nodejs|perl|ruby")
AGENT_RE = re.compile(r"claude(-code)?|codex|gemini(-cli)?|aider(-chat)?")
NET_TOOLS = set("nc ncat netcat socat telnet ssh scp sftp ftp aria2c".split())


def check_qamem(call, args):
    """Rule 4 (removals and settings ask), and rule 5: the explorer runs no coordinator or manual command."""
    cmd, words = (args or [""])[0], [a for a in args[1:] if not a.startswith("-")]
    if call.explorer and cmd in MANUAL_WRITES | MARKER_WRITES | COORDINATOR_CMDS:
        return f"qa-mem {cmd} is the coordinator's or the user's; your results go through qa-mem case, record, finish"
    asks = {"forget": words[:1] == ["findings"], "codemap-forget": True, "setup-permissions": "--apply" in args}
    if asks.get(cmd):
        call.hold(MEMORY_WORD)
    if cmd == "run-cases" and any(risky_steps(s, call.explorer) for s in step_scripts(args)):
        call.hold(gp.RISKY_WORD)
    return None


def step_scripts(args):
    """Each --steps value of a run-cases call, in either spelling qa-mem reads (--steps X, --steps=X)."""
    pairs = zip(args, [*args[1:], ""])
    return [v if a == "--steps" else a[len("--steps=") :] for a, v in pairs if a.split("=", 1)[0] == "--steps"]


def risky_steps(text, pair=False):
    """A step script with a press on a control named Delete or Remove (not a qa-sdet- record), read as run-cases reads
    it (JSON): every step list at any depth. With `pair` (the explorer's), a press that follows a qa-sdet- record's
    Delete or Remove press in the same list, with only checks, finds and its typed confirmation between, is its
    confirm. Text that is no JSON is held when it says Delete or Remove at all."""
    try:
        script = json.loads(text)
    except (ValueError, RecursionError):
        return bool(RISKY_RE.search(text))
    todo = [[script]]
    while todo:
        x = todo.pop()
        items = list(x.values()) if isinstance(x, dict) else x if isinstance(x, list) else []
        todo += items
        own = False  # the step before (checks and finds aside) pressed a qa-sdet- record's Delete or Remove
        for step in items:
            press = isinstance(step, list) and bool(step) and isinstance(step[0], str) and step[0] in PRESSES
            words = " ".join(w for w in step[1:] if isinstance(w, str)) if press else ""
            plain = isinstance(step, list) and bool(step) and all(isinstance(w, str) for w in step)
            if press and risky_press(words):
                if "qa-sdet-" not in words and not (pair and own):
                    return True
                own = "qa-sdet-" in words and isinstance(x, list)
            elif not (isinstance(step, dict) or (plain and (step[0] == "find" or confirm_step(step[0], step[1:])))):
                own = False
    return False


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
    r"(?i)^\.env|\.(pem|key|p12|pfx|jks|keystore|crt|cer|kdbx)$|^secrets?\.(json|ya?ml|env|"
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


def changes(name, args):
    """(the paths a command writes, the ones it removes), as words: rm and kin, mv, cp's destination, tee, touch,
    truncate, sed -i, sqlite3 without -readonly, and playwright-cli's --filename."""
    pos = [a for a in args if not a.startswith("-")]
    tdir = opt_value(args, "-t") + opt_value(args, "--target-directory")
    return (
        ([], pos)
        if name in ("rm", "rmdir", "unlink", "shred")
        else (tdir or pos[-1:], pos if tdir else pos[:-1])
        if name == "mv"
        else (tdir or pos[-1:], [])
        if name == "cp"
        else (pos, [])
        if name in ("tee", "touch", "truncate")
        else (pos[1:], [])
        if name == "sed" and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in args)
        else (pos[:1], [])
        if name == "sqlite3" and not {"-readonly", "--readonly"} & set(args)
        else (opt_value(args, "--filename"), [])
        if name == "playwright-cli"
        else ([], [])
    )


def check_paths(call, seg):
    """Rules 3 and 5 for one command's paths: no word or redirection in a profile (but `open --profile <main>`), no
    write into the data folder or removal of it, and the explorer's writes only in its run folder (or /tmp)."""
    is_open = seg.name == "playwright-cli" and pw_words(seg.plain)[0] == "open"
    main = {os.path.join(r, "main") for r in gp.profiles()} if is_open else set()
    words = [v for a in [w.translate(PLAIN) for w in seg.words] + seg.outs + seg.ins for v in {a, a.split("=", 1)[-1]}]
    if gp.in_profile(call.cwd) or any(gp.in_profile(p) and p not in main for p in map(call.real, words)):
        return PROFILE_REASON
    writes, removes = changes(seg.name, seg.plain)
    writes, removes = [call.real(w) for w in writes + seg.outs if w not in STREAMS], list(map(call.real, removes))
    above = [p for p in removes if p.startswith(gp.home() + os.sep) and gp.ancestor(p, gp.DATA_DIR)]
    if above or any(gp.under(p, gp.DATA_DIR) for p in writes + removes):
        return DB_REASON.format(seg.name or "a redirection")
    if call.explorer and not all(call.in_run(p) or call.scratch(p) for p in writes + removes):
        return RUN_FILES
    return None


# ---------- reading a Bash call ----------
DOLLAR, OUT, IN = "", "", ""  # an expansion, an output and an input redirection, as read_bash marks them
GLOBS = dict(zip("*?[{", ""))  # an unquoted glob or brace character
PLAIN = str.maketrans({DOLLAR: "$", **{v: k for k, v in GLOBS.items()}})
REDIRECT_RE = re.compile(r"&>>|&>|>>|>\||>&|<&|<>|<<|<\(|>\(|>|<")
KEYWORDS = set("if then elif else do while until ! { } fi done esac time".split())
WRAPPERS = {"env": ("-u", "--unset", "-C", "--chdir"), "timeout": ("-s", "-k"), "npx": ("-p", "--package")}


class Segment:
    """One simple command of a Bash call: its words (an expansion marked DOLLAR, an unquoted glob or brace by its
    mark), the files it redirects to and from, the operator before it, and its program past VAR=x, env, timeout, npx."""

    def __init__(self, text, after):
        words, self.outs, self.ins, self.after = [], [], [], after
        tokens = iter(shlex.split(text))
        for w in tokens:
            if w in (OUT, IN):
                (self.outs if w == OUT else self.ins).append(next(tokens).translate(PLAIN))
            else:
                words.append(w)
        self.words, self.i = words, program(words)
        self.name = prog_name(words[self.i].translate(PLAIN)) if self.i is not None else ""
        self.plain = [a.translate(PLAIN) for a in words[self.i + 1 :]] if self.i is not None else []


def program(words):
    """The index of the program in words, past VAR=x assignments, keywords and the WRAPPERS, or None."""
    i, assigns = 0, re.compile(r"[A-Za-z_]\w*=")
    while i < len(words):
        w = prog_name(words[i])
        if assigns.match(words[i]) or words[i] in KEYWORDS:
            i += 1
        elif w in WRAPPERS:
            i += 1
            while i < len(words) and (words[i].startswith("-") or assigns.match(words[i])):
                i += 2 if words[i] in WRAPPERS[w] else 1
            i += w == "timeout"  # its duration
        else:
            return i
    return None


def prog_name(word):
    """A program word's name: its basename without `@version`; `@playwright/cli` runs playwright-cli."""
    return "playwright-cli" if word.startswith("@playwright/cli") else re.sub(r"@[^/]*$", "", os.path.basename(word))


def read_bash(cmd):
    """(segments, substitutes): the call's simple commands cut at its unquoted ;, &&, ||, | and newlines (Segment), or
    None for a form read here only roughly ($(…), a backquote, a heredoc, a subshell, &, an unclosed quote);
    substitutes: it holds a $(…) or a backquote outside single quotes."""
    parts, buf, q, i, odd, subst, after = [], [], None, 0, False, False, ""
    while i < len(cmd):
        c, nxt, step = cmd[i], cmd[i + 1 : i + 2], 1
        if q == "'":
            q = None if c == "'" else q
            buf.append(c)
        elif c == "\\":
            buf.append("" if nxt == "\n" else cmd[i : i + 2])
            step = 2
        elif c == "`" or (c == "$" and nxt == "("):
            odd = subst = True
        elif c == "$" and re.match(r"[\w{@*#?$!-]" if q else r"[\w{@*#?$!'\"-]", nxt):
            buf.append(DOLLAR)
        elif q == '"' or c in "'\"":
            q = None if c == q else q or c
            buf.append(c)
        elif c == "#" and (i == 0 or cmd[i - 1] in " \t\n;&|"):  # a comment, to the line's end
            end = cmd.find("\n", i)
            step = (end if end >= 0 else len(cmd)) - i
        elif c in GLOBS:
            buf.append(GLOBS[c])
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
            buf.append("" if fd else f" {IN if op in ('<', '<&') else OUT} ")
            step = len(op) + (len(fd.group(0)) if fd else 0)
        elif c in ";\n|&()":
            op = cmd[i : i + 2] if cmd[i : i + 2] in ("&&", "||") else c
            odd = odd or op in ("&", "(", ")") or cmd[i : i + 2] in ("|&", ";;")
            parts.append(("".join(buf), after))
            buf, after, step = [], op, len(op)
        else:
            buf.append(c)
        i += step
    parts.append(("".join(buf), after))
    if odd or q or any(not parts[k][0].strip() and parts[k + 1][1] in ("&&", "||", "|") for k in range(len(parts) - 1)):
        return None, subst
    try:
        return [Segment(t, a) for t, a in parts if t.strip()], subst
    except (ValueError, StopIteration):
        return None, subst


# ---------- 8 approval ----------
FILTERS = set(
    "grep egrep fgrep head tail sed cut sort uniq wc cat tr jq echo printf true : date test [ stat diff ls awk cd".split()
)
TEXT_ONLY = set("tr echo printf true : date".split())  # their words are text, never a file they read
PATTERN_FIRST = set("grep egrep fgrep sed jq awk".split())  # the first operand is a pattern, script or filter
FILTER_BAD = {  # a form that writes, runs or reads beyond its operands, matched on the words joined by spaces
    "true": r".",
    ":": r".",
    # jq's env, import and include builtins (`.env` is a key)
    "jq": r"(^| )(-[a-zA-Z]*[fL]|--from-file|--rawfile|--slurpfile)|\$ENV|(?<![.\w$])(env|import|include)\b",
    "sort": r"(^| )(-[a-zA-Z]*o|--output|--compress)",
    "uniq": r"(^| )[^-\s]",  # uniq IN OUT writes OUT: stdin only
    "wc": r"--files0",
    "awk": r"(^| )-(?![Fv]( |$))|system|getline|ENVIRON|close|[>|@]",  # -F and -v (a variable) only
    "sed": r"(^| )(-[a-zA-Z]*[ifes]|--)|^(?!-n( -[Er])* (\d+|\$|/[^/]*/)(,(\d+|\$|/[^/]*/))?p( |$))",  # sed -n 'N,Mp' [file]
}
# each word of a `date` (the explorer reads the clock to type a date): never -s/--set, -f/--file, -d or a redirect
DATE_WORD = re.compile(
    r"-u|--utc|-R|-I(date|hours|minutes|seconds|ns)?|--iso-8601(=(date|hours|minutes|seconds|ns))?|\+.*"
)


def readable(call, p):
    """p is in the project, a run or the references, and no secret: a filter may read it."""
    roots = {*call.roots, call.run, call.project, REFERENCES} - {None}
    return any(gp.under(p, r) for r in roots) and not is_secret(p, call.secrets(config=False))


def scratch_rm(call, seg):
    """The explorer's rm (or rm -f) of throwaway files in its own run's scratch/: each operand inside it, as written
    and as its real path (never through a link out of it), never scratch/ itself, no glob."""
    scratch = os.path.join(call.run, "scratch") if call.run and call.explorer else None
    files = [w for w in seg.plain if w != "-f"]
    lexical = lambda w: os.path.normpath(os.path.join(call.cwd, os.path.expanduser(w)))
    inside = lambda p: scratch is not None and p.startswith(scratch + os.sep)
    return bool(scratch and files) and all(
        not w.startswith("-")
        and not any(c in w for c in GLOBS.values())
        and inside(lexical(w))
        and inside(call.real(w))
        for w in files
    )


def approvable(call, seg):
    """Rule 7 for one command: its program first, no word the shell fills in, no input but from a file a filter may
    read, its outputs in a run folder; and a checked playwright-cli call, qa-mem, a read of acli, sleep up to 30, a
    plain date, a read-only filter of files in the project or a run (never a secret), a cd into one, or the
    explorer's rm of a throwaway file in its scratch/."""
    words, outs = seg.words[1:], [call.real(o) for o in seg.outs if o not in STREAMS]
    ins_ok = all(readable(call, call.real(i)) for i in seg.ins)
    if seg.i != 0 or not ins_ok or DOLLAR in "".join(seg.words) or not all(map(call.in_run, outs)):
        return False
    if seg.name in ("playwright-cli", "qa-mem"):
        return not any(c in w for w in words for c in GLOBS.values())
    if seg.name == "acli":  # checked already: a read, auth, help or the version; never a sign-in or a browser
        return acli_action(seg.plain)[0] not in ACLI_WRITE and not {"--web", "login"} & set(seg.plain)
    if seg.name == "sleep":
        return len(words) == 1 and bool(re.fullmatch(r"\d+(\.\d+)?", words[0])) and float(words[0]) <= 30
    if seg.name == "date":
        plain = not seg.outs and not any(c in w for w in words for c in GLOBS.values())
        return plain and all(DATE_WORD.fullmatch(w) for w in seg.plain)
    if seg.name == "rm":
        return scratch_rm(call, seg)
    if seg.name not in FILTERS or re.search(FILTER_BAD.get(seg.name, "(?!)"), " ".join(seg.plain)):
        return False
    files = [] if seg.name in TEXT_ONLY else seg.plain
    if seg.name in PATTERN_FIRST and "-e" not in files:  # the pattern, script or filter is no file
        files = [a for a in files if a is not next((a for a in files if not a.startswith("-")), None)]
    paths = [call.real(w.split("=", 1)[-1]) for w in files if "/" in w or w[:1] in "~." or seg.name == "cd"]
    roots, secrets = {*call.roots, call.run, call.project, REFERENCES} - {None}, call.secrets(config=False)
    return (
        all(map(glob_ok, words))
        and all(any(gp.under(p, r) for r in roots) for p in paths)
        and not any(is_secret(call.real(w), secrets) for w in files if len(w) < 256)  # a pattern is no file
    )


def glob_ok(word):
    """An unquoted glob only in a path's last part, not at its start when that is a dot (`.*` matches `..`); no brace."""
    head, _, tail = word.rpartition("/")
    marks = [c for c in GLOBS.values() if c in tail]
    return GLOBS["{"] not in word and not any(c in head for c in GLOBS.values()) and not (marks and tail[:1] == ".")


# ---------- one call ----------
class Call:
    """One tool call being decided: who makes it, where, its run marker, and what it is held for or kept from."""

    def __init__(self, data):
        self.cwd, self.role = gp.cwd_of(data), gp.agent_role(data)
        self.marker_path, marker = gp.marker_of(data)
        self.explorer, self.marker = self.role in gp.EXPLORERS, marker or {}
        # the last action so far in this call pressed a qa-sdet- record's Delete or Remove (None: no action yet), and
        # what the call trace records of it (guard_log.trace_request)
        self.own, self.mark = None, None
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

    def block(self, what):
        """No approval; `what` (a program) is the first that kept it, which PostToolUse names to the explorer."""
        self.blocker, self.approve = self.blocker if not self.approve else what, False

    def hold(self, word):
        """The user is asked (HELD says why): never left undecided, since an allow rule would run it unprompted."""
        self.block(word)
        self.ask = self.ask or word

    def after_own_delete(self):
        """The action before this one pressed a qa-sdet- record's Delete or Remove: earlier in this call, or with none
        yet, in the explorer's request before this call (guard_log.own_delete_before)."""
        if self.own is None:
            return bool(self.marker_path) and guard_log.own_delete_before(self.marker_path, self.marker.get("expires"))
        return self.own


def check_bash(call, cmd):
    segs, subst = read_bash(cmd)
    if segs is None:
        call.block("$(…)" if subst else "a form the guard doesn't read")
        return EXPANDS if subst and gp.GUARDED_TOOL_RE.search(gp.as_read(cmd)) else None
    for seg in segs:
        word = seg.words[seg.i].translate(PLAIN) if seg.i is not None else ""
        if seg.name == "qa-mem" and "/" in word and call.real(word) != gp.PLUGIN_QA_MEM:
            seg.name = ""  # a script of that name, not the plugin's
        name = seg.name
        if name in ("playwright-cli", "acli", "qa-mem") and any(DOLLAR in w for w in seg.words[seg.i :]):
            return EXPANDS
        r = (
            (call.explorer and check_explorer(seg))
            or (name == "playwright-cli" and check_pw(call, seg.plain))
            or (name == "acli" and check_acli(seg.plain))
            or (name == "qa-mem" and check_qamem(call, seg.plain))
            or check_paths(call, seg)
        )
        if r:
            return r
        ok = approvable(call, seg)
        if not ok:
            call.block(name or (seg.words[0] if seg.words else "a redirection"))
        if name != "playwright-cli" and not (ok and (name in FILTERS or name == "sleep")):
            call.own = False  # something else than a read between a Delete press and its confirm
        call.cwd = call.real(seg.plain[0]) if name == "cd" and seg.plain else call.cwd
    call.mark = "own" if call.own else "ro" if call.own is None else None
    return None


# ---------- 3, 5, 6, 7 the file tools ----------
EXPLORER_FILES = {
    "bugs": r"[^/]+",
    "repro": r"[^/]+",
    "evidence": r"[^/]+",  # agents/qa-explorer.md "Files you write"
    "scratch": r"[^/]+",  # a snapshot to grep, a throwaway screenshot: the teardown empties it (ops.prune)
    ".data": r"(requests|console)-[^/]+\.log|map-\d+\.png",  # never run-<slug>.json: qa-mem writes it
}
CODE_MAP_RE = re.compile(r"code-map-(frontend|backend|tests)(-\d+)?\.json")


def linked(p):
    """A second hard link: a write to it rewrites the other name (the marker, the config)."""
    try:
        return os.stat(p).st_nlink > 1
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def run_file(call, p):
    """One of the explorer's files (EXPLORER_FILES) in the marker's run folder, or with none, in a run of the project."""
    sub = os.path.dirname(p)
    name, run = EXPLORER_FILES.get(os.path.basename(sub)), os.path.dirname(sub)
    pinned = run == call.run if call.run else os.path.dirname(run) in call.roots and os.path.basename(run) != "runs"
    return bool(name and re.fullmatch(name, os.path.basename(p)) and pinned and not linked(p))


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
        if not write:  # its project's source and its code maps: read at once
            return None, all(any(gp.under(p, r) for r in {call.project, *init} - {None}) for p in paths)
        return None, tool in ("Write", "Edit") and not any(map(linked, paths))  # Edit: fixing a rejected map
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
        return None, all(any(gp.under(p, r) for r in mine) for p in paths)
    return None, False


# ---------- the verdict, the hook ----------
def judge(data):
    """(deny reason or None, approve, blocker, ask, mark): the blocker is what kept a Bash call from being approved; ask
    is the held kind the user is asked about, when nothing denies the call; mark what the call trace records of it."""
    tool, tin = gp.clean(data.get("tool_name") or ""), data.get("tool_input")
    tin = {} if tin is None else tin
    if not isinstance(tin, dict):
        return "malformed tool input (not an object)", False, None, None, None
    call = Call(data)
    if tool == "Bash":
        cmd = gp.clean(tin.get("command") or "")
        if len(cmd) > MAX_TEXT:
            return TOO_LONG, False, "its length", None, None
        r = check_bash(call, cmd)
        return r, not r and call.approve, call.blocker, None if r else call.ask, None if r else call.mark
    if tool in gp.FILE_TOOLS:
        return (*check_files(call, tool, tin), None, None, None)
    return check_jira_mcp(tool), False, None, None, None


def verdict(data):
    """(deny reason or None, approve, blocker, ask): judge without the trace's mark."""
    return judge(data)[:4]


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
    blocker = ask = mark = None
    try:
        reason, approve, blocker, ask, mark = judge(data)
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
    guard_log.trace_request(data, reason, approve, ask or blocker, mark)  # a held call's word: posttooluse names it
    return 0


if __name__ == "__main__":
    sys.exit(main())
