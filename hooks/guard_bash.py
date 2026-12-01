"""The guard's check of one Bash command: the odd forms it won't read, each segment's rules, and the calls it
approves at once."""

from __future__ import annotations

import glob
import os
import re
from itertools import takewhile

import guard_browser
import guard_paths
import guard_shell

URL_RE = guard_browser.URL_RE

INTERP_RE, GUARDED = (
    re.compile(
        r"python[\d.]*|pypy[\d.]*|node|nodejs|perl|ruby|php|deno|bun|Rscript|R|lua[\d.]*|luajit|tclsh[\d.]*|wish[\d.]*"
        r"|expect|jshell|osascript|[gmn]?awk"
    ),
    {"playwright-cli", "acli", "qa-mem"},
)
PKG_RE = re.compile(  # they download code and run it
    r"npm|npx|pnpm|pnpx|yarn|bunx|corepack|volta|pipx?[\d.]*|uvx?|poetry|pdm|hatch|conda|mamba|micromamba|pixi|gem"
    r"|bundler?|cargo|go|nix(-shell|-env)?|brew"
)
AGENT_RE = re.compile(r"claude(-code)?|codex|gemini(-cli)?|aider(-chat)?")  # agent CLIs: a session of their own
AGENT_REASON = (
    "the explorer starts no other agent session (claude, codex, gemini, aider): a page could steer it into one that "
    "has none of its limits; test the page yourself, with playwright-cli and qa-mem"
)
TEXT_TOOLS = set(
    "echo printf cat tee head tail less wc sort uniq cut tr grep egrep fgrep rg ag sed jq diff ls stat file du "
    "realpath readlink basename dirname which type whereis man git gh test [ [[ true false : cp mv ln rm mkdir "
    "touch chmod install".split()
)
NET_CLIS = set(
    "curl wget http https xh httpie nc ncat netcat telnet socat aria2c ssh scp sftp ftp lynx w3m links elinks".split()
)  # aria2c, ssh and the rest: no HTTP client the guard reads
SOCKET_REASON = (
    "a /dev/tcp or /dev/udp redirection reaches other machines outside the browser; the explorer fetches only from "
    "the QA app (the browser, or curl/wget to an allowed host)"
)
PW_ENV_RE = re.compile(r"(?<![\w$])(?:PLAYWRIGHT_MCP_|PWTEST_)")  # any name of theirs, however it is set: NAME=,
# NAME+=, env, export or declare, read or printf -v under `set -a`, ${NAME:=…} (found in an audit: all but `=` passed)
_PW_ENV_UNSET_RE = re.compile(r"(?<!\S)(?:-u\s*|--unset[=\s]\s*)(?:PLAYWRIGHT_MCP_|PWTEST_)\w*(?![\w+:=])")


def pw_env(cmd):
    """Whether the call names a PLAYWRIGHT_MCP_* or PWTEST_* variable, read as the shell joins its words (quotes,
    backslashes and backslash-newlines out: `env PLAYWRIGHT""_MCP_CONFIG=x`), other than one `env -u` unsets."""
    return PW_ENV_RE.search(_PW_ENV_UNSET_RE.sub("", re.sub(r"\\\n|['\"\\]", "", cmd))) is not None


MSG_OPT_RE = re.compile(r"(-m|--message|--body|--title)(=|$)")  # its value is text (a commit message), not a path
POS_PARAM_RE = re.compile(r"^\$(\{?[@*]\}?|\{?[1-9]\}?)$")  # "$@", $1: a function passing its arguments through
ONLY_VARS_RE = re.compile(r"(?:\s*(?:\$\{?\w+\}?|\x04))+\s*")  # wholly $VAR / $(...); one way to split spaces: linear
ODD = "{} can't be checked; run the guarded command directly (spell out program, verb and paths)"
SCRIPT_PIPE_REASON = (
    "the explorer runs no script files (a page it read could have steered it to write one): a shell or eval that runs "
    'what another command prints (`cat x.sh | bash`, `eval "$(cat x.sh)"`) runs one; run the commands directly'
)
CONFIG_REASON = (
    "the qa-sdet config holds allowedHosts (cli.config.json picks the browser): read them, but leave them unchanged"
)
DB_REASON = "{} on the qa-sdet memory DB directory is blocked (only qa-mem writes it)"


# ---------- odd forms ----------
INLINE_REASON = (
    "the explorer runs no inline code (python -c, node -e, perl -e, a pipe or heredoc into an interpreter): a "
    "page it read could have steered it, and the guard can't read what the code does (rewrite the run marker, "
    "reach another host); read files with Read or jq, and use qa-mem and playwright-cli for the rest"
)
SED_REASON = (
    "the explorer runs sed only to read: sed -n 'N,Mp', or one s/…/…/ without the e or w flag (its w and e commands, "
    "a script file with -f, write or run what they say, unread by the guard)"
)


@guard_paths.record
class Command:
    """One simple command of a Bash call, as check_segment read it."""

    words: list[str]  # every word of it, the wrappers in front included
    i: int | None  # where its program is in `words`; None: it runs none
    name: str  # the program, without its folder; "" for none
    rest: list[str]  # the words after the program
    wrappers: list[str]  # the wrappers in front of the program: env, xargs, npx, ...
    outs: list[str]  # the files it redirects output to; check_pw adds the ones playwright-cli reads and writes
    ins: list[str]  # the files it redirects input from
    feeds: list[str]  # what it reads on stdin from here-strings and heredocs
    ndocs: int  # how many heredocs it reads
    run: tuple[str | None, str | None]  # how a shell or an interpreter gets its code: guard_shell.how_run
    q: list[str] | None  # the arguments after qa-mem when it runs qa-mem
    cwds: set[str]  # the folders it may run in


def inline_code(name, rest, kind):
    """An interpreter (not awk) given its code inline or on stdin, as how_run reads it; a module (python -m json.tool) and
    --version/--help are not inline code."""
    if not INTERP_RE.fullmatch(name) or "awk" in name or kind not in ("code", "stdin"):
        return False
    # python's -m, alone or after flags (-Im): the first of its options that takes a value, as -c, -W and -X take the
    # rest of a cluster as theirs (`-Xm` is the -X option m, `-cm` runs the code m: no module)
    for a in rest:
        if a in ("--version", "-V", "--help", "-h") or (
            name.startswith("python") and (m := re.match(r"-[A-Za-z]*?([cmWX])", a)) and m[1] == "m"
        ):
            return False
        if not a.startswith("-"):
            break
    return True


_SED_OPTS = re.compile(r"-[nErsuz]*i\S*|-[nErsuz]+|--in-place\S*|--quiet|--silent|--regexp-extended")


def sed_plain(rest):
    """Whether a sed call is in a form the explorer runs: options from _SED_OPTS, and -e scripts or one script, each a
    print (`1,40p`, `/x/,$p`) or one s/…/…/ without the e or w flag (_SED_PRINT, _SED_SUBST). Any other script (a w or e
    command, y, d, a), or one from a file (-f), is refused: sed runs or writes what it says, unread by the guard."""
    scripts, operands, k = [], [], 0
    while k < len(rest):
        a = rest[k]
        if a in ("-e", "--expression") and k + 1 < len(rest):
            scripts.append(rest[k + 1])
            k += 1
        elif a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
        elif a.startswith("-") and a != "-":
            if not _SED_OPTS.fullmatch(a):
                return False
        else:
            operands.append(a)
        k += 1
    texts = [guard_shell.unmark(t) for t in scripts or operands[:1]]
    return bool(texts) and all(_SED_PRINT.fullmatch(t) or _SED_SUBST.fullmatch(t) for t in texts)


def command_string(cmd: Command):
    """Whether a wrapper runs a command string the guard reads as one word: `env -S 'cmd'`, `npx -c 'cmd'`,
    `flock l -c 'cmd'`."""
    before = cmd.words[: cmd.i]
    return (
        ("env" in cmd.wrappers and any(re.match(r"-[A-Za-z0-9]*S|--split-string", w) for w in before))
        or ("npx" in cmd.wrappers and any(w.split("=", 1)[0] in ("-c", "--call") for w in before))
        or ("flock" in cmd.wrappers and any(w.split("=", 1)[0] in ("-c", "--command") for w in before))
    )


def explorer_runs_code(cmd: Command, ctx):
    """Deny reason when the explorer runs a script file, inline code or a package (a page it read could have steered it to
    write or name one), or another agent CLI (AGENT_RE); None otherwise."""
    kind = cmd.run[0]
    if ctx.explorer and AGENT_RE.fullmatch(cmd.name):  # by any path or wrapper: the name is the program's basename
        return AGENT_REASON
    by_path = (
        cmd.i is not None
        and "/" in cmd.words[cmd.i]
        and not (
            any(guard_paths.real(cmd.words[cmd.i], c) == guard_paths.PLUGIN_QA_MEM for c in cmd.cwds)
            or re.match(r"/(usr|bin|sbin|opt|snap)/", os.path.normpath(cmd.words[cmd.i]))  # /usr/../tmp/x is /tmp/x
        )
    )
    if ctx.explorer and (kind == "file" or (kind == "stdin" and cmd.ins) or by_path):  # ./x.sh: may not exist yet
        return "the explorer runs no script files (a page it read could have steered it to write one); run the commands directly"
    if ctx.explorer and inline_code(cmd.name, cmd.rest, kind):
        return INLINE_REASON
    if ctx.explorer and cmd.name in ("sed", "gsed") and not sed_plain(cmd.rest):
        return SED_REASON
    if (
        ctx.explorer
        and (  # `eval "$(cat x.sh)"`, `bash -c "$(cat x.sh)"`: the text is a script file's, the guard reads none
            (cmd.name == "eval" and any(map(guard_shell.dynamic, cmd.rest)))
            or (kind == "c" and guard_shell.dynamic(cmd.run[1] or ""))
        )
    ):
        return SCRIPT_PIPE_REASON
    if ctx.explorer and command_string(cmd):  # `env -S 'python3 -c x'`: env splits the string and runs its words
        return ODD.format("a command string given to env -S, npx -c or flock -c")
    if ctx.explorer and (
        PKG_RE.fullmatch(cmd.name)
        or "npx" in cmd.wrappers
        or (
            re.fullmatch(r"python[\d.]*", cmd.name)  # npx is a wrapper
            and re.search(r"(^|\s)-m\s*(pip[\d.]*|pipx|uv|ensurepip)\b", " ".join(cmd.rest))
        )
    ):
        return (
            "the explorer installs and runs no packages (npm, npx, pip, ...: they download code from other hosts and run "
            "it); test through the browser, or curl to an allowed host"
        )


# playwright-cli verbs whose words after the verb name the control a click presses or the code an eval runs (a fill's
# text and a goto's path may hold a variable: the host check reads the URL, the text presses nothing)
TARGET_VERBS = {"click", "dblclick", "drag", "eval"}
# playwright-cli verbs that press a control, and how many words after the verb name one: a drag presses its source
# and lets go on its target (a row dropped on a Delete zone deletes it as a click would)
PRESS_VERBS = {"click": 1, "dblclick": 1, "drag": 2}


def live_target(pos, live):
    """Whether a word after one of TARGET_VERBS is one the shell changes with an expansion (`live`: Ctx.live, from
    guard_shell.live_words): the page then gets other text than the guard read (found in review: `click
    "#del$@eteButton"` clicked #deleteButton, `eval "document.coo$@kie"` read the cookies)."""
    return pos[:1] != [] and pos[0] in TARGET_VERBS and any(w in live for w in pos[1:])


def globbed_target(pos, cwds):
    """Whether a click, dblclick or drag target or an eval's target (the words after its code) is a glob that matches a
    file where the call runs (_expands): the shell passes the file's name instead (found in an audit: with a file e15
    in the evidence folder, `click e1?` clicked e15, Delete, while the guard looked up `e1?`). Quoted or not: the guard
    can't tell, and a glob that matches nothing is one word either way."""
    targets = pos[1:] if pos[:1] and pos[0] in PRESS_VERBS else pos[2:] if pos[:1] == ["eval"] else []
    return any(_expands(targets, c) for c in cwds)


def odd_form(cmd: Command, ctx):
    """Deny reason for a form the guard doesn't read (O1-O9, in a guarded call), or the explorer running a script file or inline code."""
    name, rest, words, i, q, wrappers = cmd.name, cmd.rest, cmd.words, cmd.i, cmd.q, cmd.wrappers
    kind, val = cmd.run
    reason = explorer_runs_code(cmd, ctx)
    if reason is not None:
        return reason
    pos = guard_browser.pw_args(rest)
    if (  # the page gets other words than the ones read here: asked, as a press on Delete is
        name == "playwright-cli"
        and not guard_browser.pw_help(rest)
        and (live_target(pos, ctx.live) or globbed_target(pos, cmd.cwds))
    ):
        ctx.hold(RISKY_WORD)
        if ctx.explorer and (ctx.marker or {}).get("mode") == "locators":
            return guard_browser.LOCATORS_CLICK
    if not ctx.guarded:
        return None
    runs_pkg = name in ("bunx", "pnpx") or bool({"exec", "x", "dlx"} & set(rest))  # `npm i @playwright/cli` installs it
    hidden = lambda t: guard_paths.mentions_guarded(t, ctx.explorer) or (ctx.area and guard_shell.dynamic(t))
    forms = [
        (
            i is not None and (guard_shell.dynamic(words[i]) or guard_shell.computed_word(os.path.basename(words[i]))),
            "a program name from $VAR or $(...)",
        ),  # O1: `$HOME/bin/qa-mem` writes its name; `$_` does not
        (
            name == "playwright-cli"
            and not guard_browser.pw_help(rest)
            and (
                any(
                    guard_shell.computed_word(rest[k]) for k in guard_browser.pw_lead(rest)
                )  # the verb, a word before it
                or any(POS_PARAM_RE.match(a) and a in ctx.live for a in rest)  # O2; '$5' is text (live_target)
                or (pos[:1] == ["eval"] and any(ONLY_VARS_RE.fullmatch(a) for a in pos[1:]))
            ),
            'a playwright-cli verb, an option before it, eval text or arguments from $VAR, $(...) or "$@"',
        ),
        (  # the shell makes it the names of files where the call runs: a saved file named cookie-list, as the verb
            name == "playwright-cli"
            and not guard_browser.pw_help(rest)
            and any(guard_paths.GLOB_RE.search(rest[k]) for k in guard_browser.pw_lead(rest)),
            "a glob (*, ?, [) in a playwright-cli verb or an option before it",
        ),
        (
            name == "acli" and any(map(guard_shell.computed_word, rest[: acli_head(rest)])),
            "acli command words from $VAR or $(...)",
        ),
        (q and guard_shell.computed_word(q[0]), "a qa-mem subcommand from $VAR or $(...)"),
        (name == "alias" and guard_paths.GUARDED_TOOL_RE.search(" ".join(rest)), "an alias for a guarded tool"),
        (name == "eval" and any(map(guard_shell.dynamic, rest)), "eval of $VAR or $(...)"),  # O3
        (command_string(cmd), "a command string given to env -S, npx -c or flock -c"),  # O4
        (
            name in guard_shell.SHELLS and kind in ("file", "stdin"),
            f"{name} running a script file, a pipe, a heredoc or stdin",
        ),
        (
            INTERP_RE.fullmatch(name) and q is None and kind == "file" and guard_shell.dynamic(val),
            f"{name} running a script from $VAR",
        ),
        (
            INTERP_RE.fullmatch(name)
            and q is None
            and guard_paths.mentions_guarded(  # O5: inline code, its interpreter named; stdin: the whole call
                ctx.raw if kind == "stdin" else " ".join([name, *rest, *cmd.feeds]), ctx.explorer
            ),
            f"{name} code that names a guarded tool or path",
        ),
        ("xargs" in wrappers and (name in GUARDED or q is not None or ctx.area), f"{name} run by xargs"),  # O6
        (
            name
            and name not in TEXT_TOOLS | guard_shell.SHELLS | GUARDED | {"eval", "alias"}
            and not INTERP_RE.fullmatch(name)
            and any(  # O7
                (
                    guard_shell.prog_name(a.split("=", 1)[-1]) in GUARDED
                    and (a[:1] != "@" or runs_pkg)
                    and k + 1 < len(rest)
                    and (rest[k + 1].startswith("-") or "/" not in rest[k + 1])
                )
                or (re.search(r"\s", a) and hidden(a))
                or guard_shell.prog_name(a) in guard_shell.SHELLS - {".", "source"}
                for k, a in enumerate(rest)
            ),
            f"a guarded tool or command string run by {name}",
        ),
        (
            name not in TEXT_TOOLS and any(map(hidden, cmd.feeds)),  # O8
            f"{name or 'a command'} reading a heredoc or here-string",
        ),
        (
            ctx.area
            and any(
                map(
                    guard_shell.dynamic,
                    cmd.outs
                    + cmd.ins
                    + (
                        []
                        if name in PRINTERS
                        else [
                            a
                            for k, a in enumerate(rest)
                            if not (
                                guard_paths.NOT_A_PATH_RE.search(a)
                                or MSG_OPT_RE.match(a)
                                or (k and MSG_OPT_RE.match(rest[k - 1]))
                            )
                        ]
                    ),
                )
            ),
            "a path from $VAR or $(...) in a call that names the qa-sdet data folder",
        ),
    ]  # O9
    return next((ODD.format(form) for hit, form in forms if hit), None)


# ---------- Bash commands ----------
class Ctx:
    """One Bash call: its run marker, what it names (worked out once), whether it can be approved."""

    def __init__(self, cwd, explorer=False, raw=""):
        self.explorer, self.raw = explorer, raw
        self.marker = guard_paths.read_marker(cwd)[1]
        self.guarded = guard_paths.mentions_guarded(raw, explorer)
        self.area = any(  # as written or as bash reads it: `D=~/.loc''al/share/qa-sdet; rm -rf $D`
            guard_paths.mentions_data_dir(t)
            or guard_paths.mentions_profile(t)
            or (explorer and guard_paths.mentions_config(t))
            for t in dict.fromkeys((raw, guard_paths.as_read(raw)))
        )
        self.runs_pw, self.approve, self.segments, self.blocker, self.ask = False, True, 0, None, None
        self.braces = False  # a word may brace-expand: never approved; held when it names a guarded area
        self.piped: list[str] | None = None  # the words of the command whose output the segment being read takes in
        self.live: set[str] = set()  # the words an expansion changes, in each text of the call the shell runs (_check)

    def block(self, what):
        """No approval for this call. `what` (a program, or a shape) is kept from the first time only: it is what
        PostToolUse names to the explorer and the run's trace counts."""
        if self.approve:
            self.blocker = what
        self.approve = False

    def hold(self, word):
        """The user is asked about this call (HELD says why). Never "no decision": found live, an allow rule for
        `qa-mem *` or `playwright-cli -s=qa *` (the ones `setup-permissions` writes) ran such a call unprompted."""
        self.block(word)
        self.ask = self.ask or word


TOO_LONG = "the command is too long to check; split it"


def check(cmd, cwd, ctx=None, depth=0, explorer=False):
    """Deny reason for a Bash command, or None. Past MAX_TEXT: denied before anything reads it (found in review: the
    reading itself ran past the hook's time)."""
    if len(cmd) > guard_shell.MAX_TEXT:
        if ctx:
            ctx.block("its length")
        return TOO_LONG
    ctx = ctx or Ctx(cwd, explorer, cmd)
    if not depth and (r := braces(cmd, ctx)):
        return r
    if not depth and guard_shell.ansi_c(cmd):
        ctx.block("ANSI-C quoting")  # `$'O\\'Brien'`: the guard's quotes end where the shell's don't
        if ctx.guarded:  # read as bash reads it (fold_ansi_c), but its escapes aren't: no $'…' in a guarded call
            return ODD.format("ANSI-C quoting ($'…') in a call that names a guarded tool or path")
    if not depth and guard_shell.param_hides(cmd):
        ctx.block("a ${...} expansion")  # `${x:- #}`: no comment to the shell, and its quotes are its own
        if ctx.guarded:  # what the guard reads past it is not what the shell runs: no such ${…} in a guarded call
            return ODD.format("a ${…} with a space, quote or operator in a call that names a guarded tool or path")
    if not depth and guard_shell.evaluates(cmd):
        ctx.block("an expansion that evaluates a value")  # `${_@P}`, `$((_))`: a `$(…)` in the value runs
        if ctx.guarded:
            return ODD.format(
                "an expansion that reads a variable's value as code ($((x)), $[x], ${a[x]}, ${y:x}, ${!x}, ${x@P}) "
                "in a call that names a guarded tool or path"
            )
    if (reason := _check(cmd, cwd, ctx, depth)) or depth:
        return reason
    if ctx.runs_pw and pw_env(cmd):
        return "PLAYWRIGHT_MCP_*/PWTEST_* variables change playwright-cli's browser or profile; use qa-mem browser-open without them"
    # the words the shell makes are not the ones checked: the user confirms them when they name a guarded area (an
    # allow rule for `playwright-cli -s=qa *` would run `playwright-cli -s=qa {cookie-list,x}` unprompted)
    if ctx.braces and guard_paths.brace_names(ctx.raw, ctx.explorer):
        if ctx.explorer:
            return BRACE_REASON
        ctx.hold(BRACE_WORD)
    return None


# ---------- brace lists ----------
BRACE_WORD = "a brace expansion"  # Ctx.block's and Ctx.hold's word for it: PostToolUse names it, the trace counts it
BRACE_REASON = (
    "the explorer writes no {a,b} or {1..3} brace list (the shell makes other words of it than the ones checked "
    "here): write each word out"
)


def braces(cmd, ctx):
    """A brace list in cmd or its heredocs (guard_shell.brace_scan, on the text normalize() leaves): no approval, since
    the guard reads each word as written and the shell makes others of it. The explorer's deny reason: it writes no
    list (second review: each exception let one reach a guarded file). The main session's call is held at the end of
    check() when it names a guarded area (guard_paths.brace_names); otherwise Claude Code's own check decides it."""
    if "{" not in cmd:  # the fast path: most calls hold no brace
        return None
    text, docs, _ = guard_shell.split_heredocs(cmd)
    found = []
    for t in (guard_shell.normalize(guard_shell.join_lines(guard_shell.fold_ansi_c(text))), *docs):
        found += guard_shell.brace_scan(t)[0]
    if not found:
        return None
    ctx.block(BRACE_WORD)
    ctx.braces = True
    return BRACE_REASON if ctx.explorer else None


# ---------- what a command changes: the profile (R3), the data folder (R5), the explorer's files (R4) ----------
PRINTERS = set("echo printf test [ [[ true :".split())  # they name a path without opening it
GREP_TOOLS = {"grep", "egrep", "fgrep", "rg", "ag"}  # their first operand is a pattern, not a path
WALKERS = {"tar", "rsync", "rg", "ag", "tree", "7z"}  # they read every file below the folders they get
RECURSIVE = {"cp": "rRa", "scp": "r", "ls": "R", "du": "a", "grep": "rR", "egrep": "rR", "fgrep": "rR", "zip": "r"}
RECURSIVE |= {"diff": "r"}  # and their flag that walks
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
REMOVERS = {"rm", "rmdir", "unlink", "shred", "trash", "trash-put"}
COPIERS = {"cp", "mv", "install", "rsync", "ln", "scp"}
TOUCHERS = {"tee", "touch", "truncate"}  # they change each operand
MODERS = {"chmod", "chown", "chgrp", "chattr", "setfacl"}  # each operand after the mode, owner or ACL
STREAMS = {"/dev/null", "/dev/stdout", "/dev/stderr", "-", ""}  # no file
MARKER_NAMES = {
    ".active",
    ".active.progress",
    ".project",
}  # the run marker, the hooks' count beside it, the home's project
AWK_WRITES = re.compile(r"\bprintf?\b[^>]*>|\bsystem\s*\(|\|")  # print > file, a command run, a pipe
LINK_REASON = (
    "the explorer makes no link (ln, link, cp -s/-l, rsync --link-dest): a later write through it lands outside its "
    "run files, and a hard link writes through to its file"
)


def walks(name, rest):
    """Whether a command reads every file below the folders it gets: a walker, a RECURSIVE one with its flag (short, in
    a cluster, or long: --recursive, cp's --archive, grep's --dereference-recursive and -d recurse, by any prefix), a find
    that deletes or runs a command."""
    flags, text = RECURSIVE.get(name, ""), " " + " ".join(rest)
    longs = (
        r"--rec|--arc"
        if name == "cp"
        else r"--rec|--deref| -d ?rec| --d[a-z]*[= ]rec"
        if name in GREP_TOOLS
        else "--rec"
    )
    return (
        name in WALKERS
        or (name == "find" and bool(FIND_ACTIONS & set(rest)))
        or (
            bool(flags)
            and (re.search(rf" -[a-zA-Z]*[{flags}]", text) is not None or re.search(longs, text) is not None)
        )
    )


def profile_rule(name, rest, outs, ins, cwds, skip=()):
    """R3: no command runs in a profile folder or names a path in one (echo, printf and test only as text), and no folder
    walk starts in or above the data or a profile folder short of HOME (`grep -r x ~/.local`). skip: the --profile
    values check_pw allowed."""
    if any(map(guard_paths.in_profile, cwds)):
        return guard_paths.PROFILE_REASON
    words = [] if name in PRINTERS else [a for a in rest if a not in skip and a.split("=", 1)[-1] not in skip]
    if name in GREP_TOOLS and not any(re.match(r"-[a-zA-Z]*[ef]|--re|--file(?!s)", a) for a in words):
        pattern = next((a for a in words if not a.startswith("-")), None)  # `grep -n "<profile path>" README.md`
        if pattern is not None and not guard_paths.GLOB_RE.search(pattern):
            words.remove(pattern)
    glued = [a[2:] for a in words if re.match(r"-[a-zA-Z].", a)]  # a value glued to its option: -f/<path>
    if any(map(guard_paths.in_profile, guard_paths.paths(words + glued + outs + ins, cwds))):
        return guard_paths.PROFILE_REASON
    srcs = [a for a in words if not a.startswith("-")]
    srcs = (srcs[:-1] if name in COPIERS and not short_values(rest, "t", "--target-directory") else srcs) or ["."]
    if walks(name, rest) and any(map(guard_paths.in_area, guard_paths.paths(srcs, cwds))):
        return guard_paths.PROFILE_REASON
    return None


def short_values(rest, letter, *longs):
    """The values of a short option (`-o f`, `-of`, `-so f`) and of its long forms, by any prefix of five letters or
    more (`--output f`, `--out=f`)."""
    out = []
    for k, a in enumerate(rest):
        name, eq, value = a.partition("=")
        nxt = (rest[k + 1 : k + 2] or [""])[0]
        m = None if a.startswith("--") else re.fullmatch(rf"-[a-zA-Z]*{letter}(.*)", a, re.S)
        if m:
            out.append(m.group(1) or nxt)
        elif a.startswith("--") and len(name) > 4 and any(full.startswith(name) for full in longs):
            out.append(value if eq else nxt)
    return out


def changed(name, rest, outs, cwds):
    """(the words of the paths a command writes, of the ones it removes): its output redirections; the operands of rm
    and its kin; the destination of a copy, move or link (in a folder: each source's name there) and a move's sources;
    each operand of tee, touch, truncate and the mode changers; dd's of=; the files of sed -i and perl -i; where a find
    that deletes or runs a command starts; sqlite3's DB unless -readonly; the file curl -o or wget -O writes."""
    pos = [a for a in rest if not a.startswith("-")]
    writes, removes = list(outs), []
    if name in REMOVERS or (name == "gio" and pos[:1] in (["trash"], ["remove"])):
        removes += pos
    elif name == "find" and FIND_ACTIONS & set(rest):
        removes += list(takewhile(lambda a: a[:1] not in "-(!", rest)) or ["."]
    elif name in COPIERS:
        tdir = short_values(rest, "t", "--target-directory")
        dest, srcs = (tdir, pos) if tdir else (pos[-1:], pos[:-1])
        into = [d for d in dest if any(os.path.isdir(guard_paths.real(d, c)) for c in cwds)]
        writes += [d for d in dest if d not in into]
        writes += [os.path.join(d, os.path.basename(s.rstrip("/"))) for d in into for s in srcs]
        removes += srcs if name == "mv" else dest if name == "rsync" and any("--delete" in a for a in rest) else []
    elif name in TOUCHERS | MODERS:
        writes += pos[1:] if name in MODERS else pos
    elif name == "dd":
        writes += [a[3:] for a in rest if a.startswith("of=")]
    elif name in ("sed", "gsed", "perl") and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in rest):
        files = pos_args(rest, {"-e", "-E", "--expression", "-f", "--file"})  # the script aside
        scripted = name == "perl" or any(re.fullmatch(r"-[a-zA-Z]*[ef]|--expression|--file", a) for a in rest)
        writes += files if scripted else files[1:]
    elif name == "sqlite3" and not {"-readonly", "--readonly"} & set(takewhile(lambda a: a != "--", rest)):
        writes += pos[:1]  # the DB, opened for writing
    elif name == "curl":  # -o, in its --output-dir if given
        outdir = (guard_shell.opt_values(rest, "--output-dir") or [""])[0]
        writes += [os.path.join(outdir, f) for f in short_values(rest, "o", "--output")]
    elif name == "wget":
        writes += short_values(rest, "O", "--output-document")
    return [w for w in writes if w not in STREAMS], [w for w in removes if w not in STREAMS]


def data_rule(name, writes, removes, cwds):
    """R5: nobody writes into the data folder (the memory DB), or removes it or a folder above it short of HOME."""
    h, d = guard_paths.home() + os.sep, guard_paths.DATA_DIR
    if any(guard_paths.under(p, d) for p in guard_paths.paths(writes, cwds)) or any(
        guard_paths.under(p, d) or (p.startswith(h) and guard_paths.ancestor(p, d))
        for p in guard_paths.paths(removes, cwds)
    ):
        return DB_REASON.format(name or "a redirection")
    return None


def explorer_files(name, rest, writes, removes, cwds, start):
    """R4: the explorer makes no link, and changes only its run files (guard_paths.run_file): never the run marker, the
    config, its run file, brief or plan, or a file outside its run folder (of a folder the command runs in, or of
    `start`, where the call started). The reason names what it would change."""
    if (
        name in ("ln", "link")
        or (name == "cp" and any(re.match(r"-[a-zA-Z]*[sl]", a) or a in ("--link", "--symbolic-link") for a in rest))
        or (name == "rsync" and any(a.startswith("--link-dest") for a in rest))
    ):
        return LINK_REASON
    bases = {*cwds, start}
    bad = [p for p in guard_paths.paths(writes + removes, cwds) if not guard_paths.run_file(p, bases)]
    marks = {os.path.join(guard_paths.home_of(b), n) for b in bases for n in MARKER_NAMES}
    configs = guard_paths.config_files(bases)
    near = lambda p, files: p in files or any(guard_paths.ancestor(p, f) for f in files)  # it, or a folder above it
    if any(guard_paths.under(p, guard_paths.DATA_DIR) for p in bad):
        return DB_REASON.format(name or "a redirection")
    if any(near(p, marks) or os.path.basename(p) in MARKER_NAMES for p in bad):
        return MARKER_REASON
    if any(near(p, configs) or os.path.basename(p) == "cli.config.json" for p in bad):
        return CONFIG_REASON
    return guard_paths.run_files_reason() if bad else None


# ---------- acli (R1), qa-mem, other network clients (R4) ----------
ACLI_READ, ACLI_AUTH_OK = {"view", "search", "list", "get", "help", "version", "whoami"}, {"login", "status"}
ACLI_WRITE = set(  # acli 1.3's verbs that write, so a read word after one (`project restore view`) decides nothing
    "create edit delete transition assign update clone archive unarchive link unlink move add remove set import upload "
    "logout bulk restore activate deactivate cancel-delete switch change-owner reset-columns add-favourite "
    "create-bulk visibility feedback run gov-cloud".split()
)  # feedback sends files to Atlassian, rovodev run is an agent that edits files, gov-cloud switches the site
MANUAL_WRITES = set(  # the user's own memory writes; bug-sync's Jira JSON marks filed bugs FIXED: bug-status again
    "bug-status bug-sync stale answer remember forget signal-ignore signal-unignore codemap-forget plugin-log".split()
)
MARKER_REASON = (
    "the run marker (<home>/.active) is the coordinator's: it sets fault injection and API writes; "
    "finish with what you have (qa-mem finish)"
)
MARKER_WRITES = {"dispatch", "marker"}  # qa-mem commands that (re)write or remove the run marker
# qa-mem commands that write the explorer's run file (lib runfile, crawl's locators-check, steps, body-check's bodies)
RUN_FILE_CMDS = {"case", "record", "finish", "run-cases", "locators-check", "body-check"}
# their options that take a value (cli_run, cli_memory)
RUN_FILE_VALUED = {"--slug", "--note", "--evidence", "--bug", "--steps", "--build", "--done", "--blocked", "--scope"}
CRAWLS = {"crawl", "discover"}  # whole browser passes run from Python, out of the guard's sight
# the coordinator's run commands: they write REPORT.md, memory, a run folder's files or the project's init/ folder;
# dup-check (the Jira hits REPORT.md shows) and next-action (whether the batch goes on) are its steps between pages
COORDINATOR_CMDS = {"report", "ingest", "ingest-pending", "prune", "codemap-scan", "dup-check", "next-action"}
QAMEM_IMAGE_CMDS = ("evidence", "annotate", "console-card")  # qa-mem commands that write one image, their positional
QAMEM_IMAGE_VALUED = {"--selector", "--ref", "--label", "--box", "--match"}  # their options with a value (cli_run)
HTTP_CLIENTS = {"curl", "wget", "http", "https", "xh", "httpie"}  # the explorer may fetch from allowedHosts
# options that send a request elsewhere, or take URLs or options from a file or a variable the guard doesn't read;
# read at a word's start (`--proxy=x`, `-xhost`), not inside a cluster of short options
REROUTE_OPTS = (
    "-x --proxy --preproxy --socks --resolve --connect-to --doh-url --dns-servers --alt-svc -K --config "
    "--unix-socket --abstract-unix-socket --variable".split()
)
WGET_REROUTE = ("-i", "--input-file", "-e", "--execute", "--use-askpass")  # wget's: URL files, commands, a program
HTTP_VALUE_OPTS = set(
    "--output --data --data-raw --data-binary --data-urlencode --header --request --user --user-agent --referer "
    "--cookie --cookie-jar --form --upload-file --write-out --max-time --connect-timeout --range --dump-header --cert "
    "--cacert --key --output-document --directory-prefix --post-data --post-file --password --tries --timeout --retry "
    "--retry-delay --retry-max-time --limit-rate --output-dir --json --max-filesize --url-query --wait --level".split()
)  # not hosts
HTTP_SHORT_VALUES = {"curl": "AbcCdDeEFhHKmoPQrtTuUwxXyYz", "wget": "aABeiIDloOPQRtTUwX"}  # as their --help lists them
PROXY_ENV_RE = re.compile(
    r"(?:^|(?<=[\s;&|(`]))['\"\\]*((?i:(https?|all|ftp)_proxy)|CURL_HOME|(SYSTEM_)?WGETRC|XDG_CONFIG_HOME|HOME)(?![\w-])"
)  # or an rc file ($HOME/.curlrc, .wgetrc), named as the shell sets it, at a word's start (never `-d '{"tab":"HOME"}'`)
HOSTISH_RE = re.compile(
    r"(?i)(localhost|\d{1,3}(?:\.\d{1,3}){3}|\[[0-9a-f:.]+\]|[\w-]+(\.[\w-]+)*\.[a-z]{2,})(:\d+)?([/?#]\S*)?"
)


def is_acli_read(word):
    """view, list, ... and their hyphenated forms (list-sprints, get-transitions, list-workitems)."""
    return word in ACLI_READ or re.fullmatch(r"(list|get|view|search)-[a-z-]+", word) is not None


def acli_words(positional):
    """Positional words with entity nouns that look like verbs dropped: `workitem link list` -> the action is
    `list`; `link type` lists link types."""
    out = []
    for k, a in enumerate(positional):
        nxt = positional[k + 1] if k + 1 < len(positional) else ""
        if a == "link" and (is_acli_read(nxt) or nxt in ACLI_WRITE or nxt == "type"):
            continue
        out.append("list" if a == "type" and not nxt and positional[k - 1 : k] == ["link"] else a)
    return out


def acli_head(rest):
    """How many acli words, up to and including the action (view, create, ...), decide read vs write."""
    head = []
    for a in rest:
        if a.startswith("-"):
            break
        head.append(a)
        if (is_acli_read(a) or a in ACLI_WRITE) and acli_words(head)[-1:] == [a]:
            break
    return len(head)


def check_acli(rest):
    """R1: acli reads Jira only (its command words first, so a flag can't hide them)."""
    positional = list(takewhile(lambda a: not a.startswith("-"), rest))
    # help only when it isn't the value of a preceding flag (`--summary -h` would create the issue)
    if rest and rest[-1] in ("--help", "-h") and (len(rest) < 2 or not rest[-2].startswith("-")) and "--" not in rest:
        return None
    words = [a for k, a in enumerate(acli_words(positional)) if k == 0 or a not in ("help", "version")]
    action = next((a for a in words if is_acli_read(a) or a in ACLI_WRITE), None)
    if not positional and all(a in ("--version", "-v", "--help", "-h") for a in rest):  # `acli --version`
        return None
    if not positional:  # `acli --profile p jira workitem create …`: a flag before the verb hides it
        return "acli: put the command words first (acli jira workitem view KEY …); a flag before them can't be checked"
    if action and is_acli_read(action):  # reads; the first action word decides
        return None
    if action is None and "auth" in positional:  # never after a write action (`workitem create auth login`)
        nxt = positional[positional.index("auth") + 1 : positional.index("auth") + 2]
        if nxt and nxt[0] in ACLI_AUTH_OK:
            return None
    return "acli write command blocked: qa-sdet only reads Jira and drafts content; the user files it"


def acli_approvable(rest):
    """Strictly read-only acli calls that never change the sign-in or open a browser (`--web`, `-w` in a cluster)."""
    if any(a == "--web" or a.startswith("--web=") or re.match(r"-[^-=]*w", a) for a in rest):
        return False
    pos = list(takewhile(lambda a: not a.startswith("-"), rest))
    if not pos and rest and all(a in ("--version", "-v", "--help", "-h") for a in rest):
        return True
    return (
        pos[:3] == ["jira", "auth", "status"]
        or pos[:3] in (["jira", "workitem", "view"], ["jira", "workitem", "search"])
        or pos[:4] == ["jira", "workitem", "comment", "list"]
    )


def qamem_asks(q):
    """Whether a qa-mem call is never approved at once and the user is asked about it (Ctx.hold): it changes Claude
    Code's settings (`setup-permissions --apply`) or removes what memory holds (`forget findings`, `forget page …
    --force`, `codemap-forget`)."""
    words = [a for a in q[1:] if not a.startswith("-")]
    return (
        (q[:1] == ["setup-permissions"] and "--apply" in q)
        or q[:1] == ["codemap-forget"]
        or (q[:1] == ["forget"] and (words[:1] == ["findings"] or (words[:1] == ["page"] and "--force" in q)))
    )


def check_qamem(args, ctx, cwds, start):
    """The explorer's qa-mem (R4): no manual memory write, no marker write, no crawl, no coordinator command; the image
    of evidence, annotate and console-card is one of its run files (in a run folder of a folder the command may run
    in, or of `start`, where the call started); the run-file commands only for the marker's run folder and slug."""
    cmd = args[0] if args else ""
    if not ctx.explorer:
        return None
    if cmd in MANUAL_WRITES:
        return (
            f"qa-mem {cmd} is the user's call (a manual memory write); record what you saw in `notes` (qa-mem record)"
        )
    if cmd in MARKER_WRITES:
        return MARKER_REASON
    if cmd == "setup-permissions" and "--apply" in args and any(a.split("=", 1)[0] == "--settings" for a in args):
        return "qa-mem setup-permissions --settings writes the file it names; setting up permissions is the user's"
    if cmd in CRAWLS:
        return f"qa-mem {cmd} drives a whole browser pass the guard can't see; it is the coordinator's. Test your page with playwright-cli"
    if cmd in COORDINATOR_CMDS:
        return (
            f"qa-mem {cmd} is the coordinator's (it writes the report, memory or a folder beyond your run file); "
            "your results go through qa-mem case, record and finish"
        )
    if cmd in QAMEM_IMAGE_CMDS:  # its positionals as usage.opts reads them: an option's value is none of them
        pos, skip = [], False
        for a in args[1:]:
            if skip:
                skip = False
            elif a.split("=", 1)[0] in QAMEM_IMAGE_VALUED:
                skip = "=" not in a
            elif not a.startswith("--"):
                pos.append(a)
        png = pos[0] if len(pos) == 1 else ""
        homes = {*cwds, start} - {None}
        if not png or "$" in png or not any(guard_paths.run_file(guard_paths.real(png, c), homes) for c in cwds):
            return guard_paths.run_files_reason()
    if cmd in RUN_FILE_CMDS:
        return check_run_file_cmd(args, ctx, cwds)
    return None


def check_run_file_cmd(args, ctx, cwds):
    """qa-mem case, record, finish and kin of the explorer write .data/run-<slug>.json (body-check its bodies file), so
    only for the run folder and slug the run marker names (dispatch wrote them): page text must not steer a write
    into another page's file or another project's."""
    m = ctx.marker or {}
    run_dir, slug = str(m.get("run_dir") or ""), str(m.get("slug") or "")
    pos, slugs, skip = [], [], None
    for a in args[1:]:  # as usage.opts reads them: an option's value is no positional
        name, eq, value = a.partition("=")
        if skip:
            slugs += [a] if skip == "--slug" else []
            skip = None
        elif name in RUN_FILE_VALUED:
            slugs += [value] if eq and name == "--slug" else []
            skip = None if eq else name
        elif not a.startswith("--"):
            pos.append(a)
    if (
        run_dir
        and slug
        and pos
        and "$" not in pos[0]
        and slugs == [slug]
        and all(guard_paths.real(pos[0], c) == os.path.realpath(run_dir) for c in cwds)
    ):
        return None
    if slugs != [slug]:  # an explorer of another page, resumed after this one was dispatched: never steered into it
        return (
            f"qa-mem {args[0]} writes your own run file only: give it the `out` folder of your brief and --slug with "
            "the `slug:` line of your brief as written, never another page's"
        )
    return (
        f"qa-mem {args[0]} writes your own run file only: give it the `out` folder and slug of your brief, "
        f"'{run_dir or '<out>'}' --slug {slug or '<slug>'}"
    )


def _valued(a, short_val):
    """Does the word after a take a value: a long option that has one, or a short cluster that ends in one (-so)?"""
    if a.startswith("--"):
        return a in HTTP_VALUE_OPTS
    return bool(re.fullmatch(r"-[A-Za-z]+", a)) and a[-1] in short_val and not set(a[1:-1]) & set(short_val)


def explorer_net(name, rest, raw):
    """R4: deny reason for a network program the explorer runs, or None. An HTTP client may fetch from the allowed hosts
    (an API check), with no proxy, resolve override, option file or proxy variable; nothing else reaches out."""
    if name not in HTTP_CLIENTS:
        return (
            f"{name} reaches other machines outside the browser; the explorer fetches only from the QA app "
            "(the browser, or curl/wget to an allowed host)"
        )
    opts = (*REROUTE_OPTS, *(WGET_REROUTE if name == "wget" else ()))
    if PROXY_ENV_RE.search(raw) or any(
        a == o or a.startswith(o + "=") or (len(o) == 2 and a.startswith(o)) or (len(o) > 2 and a.startswith(o))
        for a in takewhile(lambda x: x != "--", rest)
        for o in opts
    ):
        return (
            f"{name} with a proxy, a resolve override, an option file or a program it runs can send the request "
            "elsewhere; call the URL directly"
        )
    short_val, urls, end = HTTP_SHORT_VALUES.get(name, ""), [], False
    for k, a in enumerate(rest):  # bare hosts and IPs too (`curl -s qa.example/api`, `169.254.169.254`)
        if not end and a == "--":
            end = True
        elif not end and a.startswith("--url="):
            urls.append(a[6:])
        elif (
            (end or not a.startswith("-"))
            and not (not end and k and _valued(rest[k - 1], short_val))
            and (name in ("curl", "wget") or URL_RE.match(a) or HOSTISH_RE.fullmatch(a))
        ):
            urls.append(a)  # every bare word curl and wget get is a URL (curl reads `intranet` as a host)
    if not urls:
        return f"{name} without a URL the guard can check; pass the full URL (https://<allowed host>/…)"
    hosts = guard_paths.allowed_hosts()
    for u in urls:
        full = u if URL_RE.match(u) else "http://" + u  # NOSONAR - a scheme only to parse a bare host
        if re.search(r"[$`\x04]", re.split(r"[/?#]", full.split("://", 1)[-1])[0]):
            return f"{name} to a host the shell fills in ($VAR, $(...)): {u}; write the allowed host out"
        if not guard_paths.host_ok(full, hosts):
            return f"{name} to non-allowlisted host: {u} (allowed: {sorted(hosts)}); the explorer fetches only from the QA app"
    return None


def _check(cmd, cwd, ctx, depth, carried=(), dirs=None):
    """The check of one command text; `dirs`: the folders of the call it runs in (eval's text moves the call)."""
    if depth:
        ctx.block("a nested command")
        if r := braces(cmd, ctx):  # a command string's own lists (`bash -c '… {a,b}'`)
            return r
    if (
        depth > 4
    ):  # was: denied only when it named a guarded path (review: `cd <share>; eval eval … rm -rf qa-sdet` passed)
        return ODD.format("nesting deeper than 4 levels")
    cmd, docs, live = guard_shell.split_heredocs(cmd)  # first: a quote in a heredoc's text quotes nothing
    cmd = guard_shell.fold_ansi_c(guard_shell.join_lines(cmd))  # line continuations joined; $'…' as bash reads it
    cmd = cmd[:-1] if (len(cmd) - len(cmd.rstrip("\\"))) % 2 else cmd  # a lone trailing backslash: bash drops it
    docs += carried  # a substitution's heredoc bodies were split off the text around it
    cmd = guard_shell.normalize(cmd)
    ctx.live |= guard_shell.live_words(cmd)  # in this text, as the shell runs it: odd_form refuses such a target
    bodies, cmd = guard_shell.substitutions(cmd)
    bodies += [b for doc in live for b in guard_shell.substitutions(doc, heredoc=True)[0]]  # `cat <<E` runs its $(…)
    if docs or bodies:
        ctx.block("$(...) or a heredoc")
    if guard_shell.UNREAD_HEREDOC_RE.search(cmd):  # `0<<E`, `sha256<<E`: its text or a command, the guard can't tell
        ctx.block("a heredoc the guard can't line up")
        if ctx.guarded or ctx.explorer:
            return ODD.format("a heredoc right after a digit, $ or ( (`0<<E`, `x1<<E`)")
    for body in bodies:
        if r := _check(guard_shell.unmark(body), cwd, ctx, depth + 1, docs):
            return r
    try:
        toks = guard_shell.tokens(cmd)
    except ValueError:
        ctx.block("an unclosed quote")
        return ODD.format("text the shell can't parse (an unclosed quote)") if ctx.guarded else None
    cwds, stack, seg, after, prev = dirs if dirs is not None else Dirs({cwd}), [], [], ";", []
    for tok in toks + [";"]:  # sentinel flushes the last segment
        if not tok or not set(tok) <= set(guard_shell.PUNCT):
            seg.append(guard_shell.word(tok))  # a quoted `';'` is a word: normalize marked it
            continue
        if tok not in (";", "&&", "||", "|") or (not seg and tok != ";"):
            ctx.block("a subshell or &")  # subshells, background jobs, a pipe with nothing before it
        if seg:
            ctx.segments += 1
            piped = any("|" in t and t != "||" for t in (after, tok))  # a stage of a pipeline runs in a subshell
            ctx.piped = prev if after == "|" else None
            if r := check_segment(seg, cwds, cwd, ctx, depth, (docs, after == "||", piped)):
                return r
            seg, prev = [], seg
        after = tok
        for ch in tok:  # subshells: a cd inside ( ) doesn't leak out
            if ch == "(":
                stack.append(cwds.snapshot())
            elif ch == ")" and stack:
                cwds = stack.pop()


_HEAD_VAL_OPTS = {"-n", "-c", "--lines", "--bytes", "--sleep-interval", "--pid"}
_HEAD_SAFE_LONG = {"--quiet", "--silent", "--verbose", "--zero-terminated"}


def _run_roots(cwd, bases):
    """The folders an approved filter may read: the run folders' (run_roots) and the snapshots in .playwright-cli/."""
    return bases | {
        os.path.realpath(os.path.join(b, ".playwright-cli")) for b in (cwd, os.environ.get("CLAUDE_PROJECT_DIR")) if b
    }


# R8, explorer only: the text tools explorers chain after a browser command. Per tool: the short options that take no
# value, the short options whose value is glued on or the next word, and the long options. An option outside these
# could write a file or run a program (sort -o, sort --compress-program, wc --files0-from): no approval then.
_READ_ONLY = {
    "cat": ("AbEensTtuv", "", set()),
    "wc": ("clLmw", "", {"--bytes", "--chars", "--lines", "--words", "--max-line-length"}),
    "cut": ("nsz", "bcdf", {"--complement", "--only-delimited", "--output-delimiter"}),
    "sort": ("bdfghiMnRrsuVz", "kt", {"--reverse", "--numeric-sort", "--unique", "--ignore-case", "--stable"}),
    "uniq": ("cdiuz", "fsw", {"--count", "--repeated", "--unique", "--ignore-case"}),
    "ls": ("1AaCcdFhklmnopqrSstUuvXx", "", set()),
}
_PLAIN_RE = re.compile(rf"[^$`{guard_shell.SUBST}]*")  # a word the shell passes on as written, quoted or not
# a sed regex: one line, and a `$` only as an anchor (in double quotes `$VAR` would be the shell's)
_SED_RE = r"(?:[^/\\$\n]|\\.|\$(?![\w{(]))*"
_SED_ADDR = rf"(?:\d+|\$|/{_SED_RE}/)"
_SED_PRINT = re.compile(rf"{_SED_ADDR}(?:,{_SED_ADDR})?p")  # 1,40p  5p  /dialog/,$p
_SED_SUBST = re.compile(rf"s/{_SED_RE}/{_SED_RE}/[gIip\d]*")  # s/a/b/g: no w (a file) or e (a command) flag
# other files, the environment, loaded code; gawk's SYMTAB reaches any of those by a name built at run time
_AWK_READS = re.compile(r"getline|ENVIRON|ARGV|ARGC|PROCINFO|SYMTAB|close|@")
# a `**` folder: any depth to zsh, and to bash with globstar (`**/.env` is `.env` and `pk/a/.env`, not `*/.env`)
_RECURSIVE_RE = re.compile(r"(?:^|/)\*{2,}(?:/|$)")


def _expands(words, cwd):
    """Whether the shell makes several words of one of these: an unquoted glob that matches a file. The guard reads
    a pattern or an option's value as one word; the shell's other words are files (`grep .[a-e]* qa-out/x` reads
    .env). The guard can't tell a quoted glob from one that isn't: one that matches nothing is one word either way.
    `~+`, $PWD and ${PWD} are the folder the command runs in (guard_paths.at), not a folder so named or the hook's.
    A `**` folder counts as many words: the walk that would tell has no bound."""
    return any(
        guard_paths.GLOB_RE.search(a)
        and (
            bool(_RECURSIVE_RE.search(a))
            or next(
                glob.iglob(guard_paths.bash_glob(os.path.join(cwd, guard_paths.expand(guard_paths.at(a, cwd))))), None
            )
            is not None
        )
        for a in words
    )


def _file_operands(name, rest):
    """The operands of a _READ_ONLY tool (`-`, stdin, is one), or None for an option the table doesn't list."""
    flags, valued, longs = _READ_ONLY[name]
    files, skip, end = [], False, False
    for a in rest:
        if skip:
            skip = False
        elif end or not a.startswith("-") or a == "-":
            files.append(a)
        elif a == "--":
            end = True
        elif a.startswith("--"):
            if a.split("=", 1)[0] not in longs:
                return None
        elif a[1] in valued:  # -c1-200, -k2,2n, -d ' '
            skip = len(a) == 2
        elif not set(a[1:]) <= set(flags):
            return None
    return None if skip else files


def _read_only(name, rest, cwd, bases):
    """A text tool in a form that reads stdin or a file in a run folder (qa-out/, <home>/runs/) or .playwright-cli/ and
    writes only stdout."""
    roots = _run_roots(cwd, bases)
    in_roots = lambda f, strict=True: (
        bool(_PLAIN_RE.fullmatch(f))
        and not guard_paths.GLOB_RE.search(f)
        and any(
            guard_paths.real(f, cwd).startswith(b + os.sep) or (not strict and guard_paths.real(f, cwd) == b)
            for b in roots
        )
    )
    plain = lambda words: all(_PLAIN_RE.fullmatch(a) for a in words)
    if _expands(rest, cwd):
        return False
    if name in _READ_ONLY:
        files = _file_operands(name, rest)
        if files is None or not plain(rest) or (name == "uniq" and len(files) > 1):  # uniq IN OUT writes OUT
            return False
        if name == "ls":  # a folder of the run, never the project or a walk down the tree (-R is not in the table)
            return all(in_roots(f, strict=False) for f in files or ["."])  # no operand: the folder it runs in
        return all(f == "-" or in_roots(f) for f in files)
    if name == "tr":  # stdin to stdout, whatever its sets say
        return plain(rest)
    if name in ("true", ":"):  # `|| true`: with an argument it is no longer the no-op explorers write
        return not rest
    if name == "jq":
        return plain(rest) and _jq_read_only(rest, in_roots)
    if name == "echo":
        return plain(rest) and not any(guard_paths.GLOB_RE.search(a) for a in rest)
    if name == "date":  # the time, in a format: -f, -r and -s read a file or set the clock
        return plain(rest) and all(a in ("-u", "--utc", "--universal") or a.startswith("+") for a in rest)
    if name not in ("sed", "awk"):
        return False
    valued, flags = (("-e",), r"-[nEr]+") if name == "sed" else (("-F", "-v"), r"-F.+")
    code, files, k = [], [], 0  # the script: sed's -e value, else the first operand; the operands after it are files
    while k < len(rest):
        a = rest[k]
        if a in valued and k + 1 < len(rest):
            k += 1
            if name == "sed":
                code.append(rest[k])
            elif not plain([rest[k]]):
                return False
        elif re.fullmatch(flags, a) and plain([a]):
            pass
        elif a.startswith("-"):
            return False  # -i, -f, --file: a file written in place, or code the guard hasn't read
        elif code or (name == "sed" and "-e" in rest):
            files.append(a)
        else:
            code.append(a)
        k += 1
    if len(code) != 1 or len(files) > 1 or not all(map(in_roots, files)):
        return False
    text = guard_shell.unmark(code[0])
    if name == "sed":
        return bool(_SED_PRINT.fullmatch(text) or _SED_SUBST.fullmatch(text))
    return (  # awk: `$1` and `$NF` are fields; any other `$` could be the shell's inside double quotes
        plain([text.replace("$", "")])
        and not re.search(r"\$(?!\d|NF\b)", text)
        and not AWK_WRITES.search(text)
        and not _AWK_READS.search(text)
    )


_JQ_FLAGS = "rcesnjaSM"  # jq's printing options, alone or in a cluster (-rc), and their long forms below
_JQ_LONG = set(
    "--raw-output --compact-output --exit-status --slurp --null-input --join-output --ascii-output --sort-keys "
    "--monochrome-output".split()
)
# a variable ($ENV, $__loc__, --arg's), the environment, a module, or the name of the file it reads
_JQ_READS = re.compile(r"\$|env|import|include|modulemeta|input_filename")


def _jq_read_only(rest, in_roots):
    """A jq call with only its printing options (never -f, --rawfile, --slurpfile, --arg, -L: a file read or a value
    from elsewhere), a filter that reads no variable, environment or module (_JQ_READS), and files only in the run
    folders (in_roots); none: stdin."""
    words = []
    for a in rest:
        if a.startswith("--"):
            if a not in _JQ_LONG:
                return False
        elif a.startswith("-") and len(a) > 1:
            if not set(a[1:]) <= set(_JQ_FLAGS):
                return False
        else:
            words.append(guard_shell.unmark(a))
    if words and _JQ_READS.search(words[0]):
        return False
    return all(map(in_roots, words[1:]))


SNAPSHOTS_GLOB = "page-*.yml"  # the snapshots playwright-cli saves, as agents/qa-explorer.md has the explorer grep them


def _snapshots_glob(word, cwd):
    """Whether a word is `.playwright-cli/page-*.yml` of the folder the call runs in (or the project's), and every file
    the shell makes of it is a snapshot there, no link out of it."""
    head, tail = os.path.split(word)
    if tail != SNAPSHOTS_GLOB or not head or "$" in head or guard_paths.GLOB_RE.search(head):
        return False
    snaps = guard_paths.real(head, cwd)
    found = glob.iglob(os.path.join(snaps, SNAPSHOTS_GLOB))
    return snaps in _run_roots(cwd, set()) and all(os.path.realpath(f).startswith(snaps + os.sep) for f in found)


GREP_FLAGS, GREP_VALUED = set("EFGPivwxclLnohHsqabTZzU"), set("emABC")  # a grep's flags; options that take a value
GREP_LONG = set(
    "--extended-regexp --fixed-strings --basic-regexp --perl-regexp --ignore-case --no-ignore-case --word-regexp "
    "--line-regexp --count --files-with-matches --files-without-match --only-matching --quiet --silent --no-messages "
    "--invert-match --line-number --with-filename --no-filename --text --null --color --colour".split()
)


def grep_files(rest):
    """The files a grep reads, its pattern aside, or None when an option may walk a folder or read a pattern file: one
    outside GREP_FLAGS, GREP_VALUED and GREP_LONG (-r, -f, -d, and ugrep's -2: Claude Code's Bash runs ugrep as grep,
    which reads a digit as a walk that deep)."""
    files, pattern, k = [], False, 0
    while k < len(rest):
        a, k = rest[k], k + 1
        if a == "--":
            files += rest[k:]
            break
        if a == "-" or not a.startswith("-"):
            files.append(a)
        elif a.startswith("--"):
            if a.split("=", 1)[0] not in GREP_LONG:
                return None
        else:
            for j, c in enumerate(a[1:], 2):
                if c in GREP_VALUED:  # its value: the rest of the word, else the next one
                    pattern, k = pattern or c == "e", k + (j == len(a))
                    break
                if c not in GREP_FLAGS:
                    return None
    return files if pattern else files[1:]


def pos_args(rest, valued):
    """The operands of a command: its words but its options and the values of the `valued` ones."""
    out, skip = [], False
    for a in rest:
        if skip:
            skip = False
        elif a.startswith("-") and a != "-":
            skip = a in valued
        else:
            out.append(a)
    return out


def _filter_ok(name, rest, cwd, bases, explorer=False):
    """head/tail/grep auto-approve only as stdin filters, or reading files in a run folder or .playwright-cli/; for the
    explorer, grep also over the snapshots' glob (_snapshots_glob), as a file it reads."""
    roots = _run_roots(cwd, bases)
    if name in ("head", "tail"):
        if any(
            a.startswith("--") and a.split("=", 1)[0] not in _HEAD_VAL_OPTS | _HEAD_SAFE_LONG
            for a in takewhile(lambda x: x != "--", rest)
        ):
            return False
        files = pos_args(rest, _HEAD_VAL_OPTS)
    elif (found := grep_files(rest)) is None:
        return False  # a walk: with no path the whole cwd, with one a link inside it leads out (`grep -R`)
    else:
        files = found
    snaps = [f for f in files if name == "grep" and explorer and rest.count(f) == 1 and _snapshots_glob(f, cwd)]
    if _expands([a for a in rest if a not in snaps], cwd):
        return False
    return all(
        f in snaps
        or (
            "$" not in f
            and not guard_paths.GLOB_RE.search(f)
            and any(guard_paths.real(f, cwd).startswith(b + os.sep) for b in roots)
        )
        for f in files
    )


RISKY_WORD = guard_paths.RISKY_WORD  # Ctx.block's word for it: PostToolUse tells the explorer, the trace counts it
POINTER_WORD = guard_paths.POINTER_WORD  # likewise, for a click on whatever is under the pointer
MEMORY_WORD = "qa-mem removal or setup"  # likewise, for qamem_asks
HELD = {  # why the user is asked (Ctx.hold)
    BRACE_WORD: "a {a,b} brace list makes other words than the ones the guard checked, in a call that names a guarded "
    "tool, folder, file or host: confirm the words it makes",
    RISKY_WORD: "a click or drag on a control named Delete or Remove: confirm that it is yours to remove",
    POINTER_WORD: "a press of the mouse button clicks whatever is under the pointer, which the guard can't name",
    MEMORY_WORD: "this qa-mem command removes what memory holds or changes Claude Code's settings",
}
_OLD_TILDE_RE = re.compile(r"~(?:-|[+-]?\d+)(?=/|$)")


def approvable(
    cmd: Command, start, explorer=False
):  # R8: playwright-cli, qa-mem, read-only acli, head/tail/grep, sleep <=30; for the explorer also _read_only
    """Whether the guard approves this command at once: in every folder it may run in (after an approved cd into the
    run folder, cmd.cwds), its paths read from there; the run folders are those of the folder the call started in
    (qa-out/ and <home>/runs/, never the home itself: the marker and the plugin log sit there)."""
    bases = guard_paths.run_roots({start, os.environ.get("CLAUDE_PROJECT_DIR")})
    if cmd.i != 0 or cmd.ins or cmd.feeds or cmd.ndocs or any(map(_OLD_TILDE_RE.match, (*cmd.words, *cmd.outs))):
        return False
    return bool(cmd.cwds) and all(_approvable_in(cmd, cwd, bases, explorer) for cwd in cmd.cwds)


def _approvable_in(cmd: Command, cwd, bases, explorer):
    """approvable for one folder the command may run in."""
    if any(
        o not in ("/dev/null", "/dev/stdout", "/dev/stderr")
        and ("$" in o or not any(guard_paths.real(o, cwd).startswith(b + os.sep) for b in bases))
        for o in map(guard_shell.unmark, cmd.outs)
    ):
        return False
    q = guard_shell.qamem_args(cmd.name, cmd.rest, {cwd}, allow_var=False)
    return (
        cmd.name == "playwright-cli"
        or (cmd.name == "acli" and acli_approvable(cmd.rest))
        or (cmd.name in ("head", "tail", "grep") and _filter_ok(cmd.name, cmd.rest, cwd, bases, explorer))
        or (
            cmd.name == "sleep"
            and len(cmd.rest) == 1
            and bool(re.fullmatch(r"\d+(?:\.\d+)?", cmd.rest[0]))
            and float(cmd.rest[0]) <= 30
        )
        or (
            q is not None
            and not qamem_asks(q)
            # the plugin's qa-mem: bare (its bin/ on PATH) or by a path to it, never another file of that name
            and (
                cmd.name != "qa-mem"
                or (
                    cmd.i is not None
                    and (
                        "/" not in cmd.words[cmd.i]
                        or guard_paths.real(cmd.words[cmd.i], cwd) == guard_paths.PLUGIN_QA_MEM
                    )
                )
            )
        )
        or (  # never with a file redirect: `echo … > run-x.json` would be a write the guard hasn't read
            explorer
            and all(guard_shell.unmark(o) in ("/dev/null", "/dev/stdout", "/dev/stderr") for o in cmd.outs)
            and _read_only(cmd.name, cmd.rest, cwd, bases)
        )
    )


MAX_DIRS = 32  # the folders a call's later commands may run in: past it, `cd a || cd b` fans out past checking


class Dirs(set):
    """The folders a call's later commands may run in, and the ones `cd -` returns to after a cd (None: unknown, as
    the shell's OLDPWD before this call). Without it `cd a; cd -` grew the set, and every path in it, pair by pair."""

    old: set[str] | None = None
    pushed: tuple[frozenset[str], ...] = ()  # the folders each pushd of this call left, the last on top

    def snapshot(self):
        """A copy for a subshell's `( … )`: a cd inside it doesn't leak out."""
        d = Dirs(self)
        d.old, d.pushed = self.old, self.pushed
        return d


def cdpath_dirs(target, raw):
    """Where `cd target` may go through CDPATH (the hook's, or one the call sets): a relative target that doesn't
    start with `.` is looked up in each CDPATH folder first."""
    if target.startswith(("/", "~", ".", "$")):
        return set()
    listed = [os.environ.get("CDPATH") or ""] + re.findall(r"\bCDPATH=['\"]?([^\s;&|'\"]*)", raw)
    return {guard_paths.real(os.path.join(d, target), "/") for v in listed for d in v.split(":") if d}


def logical(target, cwd):
    """Where a cd lands as bash and zsh cd by default (-L): `lnk/..` is dropped before any link is followed, so
    `cd ~/lnk/../.local` is ~/.local whatever lnk points at (guard_paths.real follows lnk first)."""
    return os.path.realpath(os.path.normpath(os.path.join(cwd, guard_paths.expand(guard_paths.at(target, cwd)))))


def cd_words(rest):
    """(the folder words of a cd, pushd or popd, zsh's (old, new) pair or (), whether it may fail and leave the shell
    where it was). bash takes option clusters of -L, -P, -e and -@ (`cd -PL dir`), zsh of -q, -s, -L and -P; a word
    either one rejects (bash: `cd -q dir`, `cd a b`; pushd's -n moves nothing) leaves the shell where it was. zsh reads
    the first word that isn't one of its options as a folder: given two, `cd old new` replaces old with new in the
    folder the shell is in."""
    k = 0
    while k < len(rest) and re.fullmatch(r"-[A-Za-z@]+", rest[k]):
        k += 1
    operands = rest[k + 1 if rest[k : k + 1] == ["--"] else k :]
    z = 0
    while z < len(rest) and re.fullmatch(r"-[qsLP]+", rest[z]):
        z += 1
    zsh = rest[z + 1 if rest[z : z + 1] == ["--"] else z :]
    letters = set("".join(w[1:] for w in rest[:k]))
    swaps = tuple(guard_shell.unmark(w) for w in zsh) if len(zsh) == 2 else ()
    return operands, swaps, len(operands) > 1 or not letters <= {"L", "P"}


def into_run(rest, new, cwds, ctx, after_or):
    """The explorer's first and only cd of a call, into the run folder its marker names or below it: every folder it
    may reach (CDPATH's too, links and `..` resolved) is there and exists, so the cd can't fail and leave the rest
    where the call started. Never after `||`, never a word the shell rewrites ($VAR, a glob)."""
    run_dir = (ctx.marker or {}).get("run_dir")
    k = 0  # only the options both bash and zsh take, and only before the folder: after it `-P` or `--` is a second
    while k < len(rest) and rest[k] in ("-L", "-P"):  # operand, the cd fails ("too many arguments"), and what follows
        k += 1  # `;` runs where the call started
    words = rest[k + 1 if rest[k : k + 1] == ["--"] else k :]
    return (
        isinstance(run_dir, str)
        and bool(run_dir)
        and not after_or
        and getattr(cwds, "old", None) is None  # no cd before it
        and len(words) == 1
        and bool(_PLAIN_RE.fullmatch(words[0]))
        and not guard_paths.GLOB_RE.search(words[0])
        and not words[0].startswith("~")
        and bool(new)
        and all(guard_paths.under(d, os.path.realpath(run_dir)) and os.path.isdir(d) for d in new)
    )


def check_segment(seg, cwds, start, ctx, depth, docs_or):
    """Check one simple command. Mutates cwds on cd. docs_or: the heredoc bodies, whether it runs after `||`, whether it
    is a stage of a pipeline."""
    docs, after_or, piped = docs_or
    words, outs, ins, here, ndocs = guard_shell.split_redirects(seg)
    redirects = list(outs)  # check_pw adds the files playwright-cli reads and writes to outs
    feeds = here + (list(docs) if ndocs else [])  # what it reads on stdin from here-strings and heredocs
    i, wrappers, lookup, env_dir = guard_shell.command_word(words)
    name, rest = (guard_shell.prog_name(words[i]), words[i + 1 :]) if i is not None else ("", [])
    local = {guard_paths.real(env_dir, c) for c in cwds} if env_dir else cwds
    if words[:1] in (["case"], ["for"], ["select"]) and not (outs or ins or feeds):
        ctx.block(words[0])
        return None  # a list of words (a $(...) in it was checked as its own command)
    # found in audit: a link of another name to the plugin's qa-mem ran exempt as the plugin's, read as no qa-mem
    q = guard_shell.qamem_args(name, rest, local, word=words[i] if i is not None else None)
    run = (
        guard_shell.how_run(name, rest)
        if name in guard_shell.SHELLS or (INTERP_RE.fullmatch(name) and q is None)
        else (None, None)
    )
    plain = [guard_shell.unmark(a) for a in rest]  # the words playwright-cli gets
    cmd = Command(
        words=words,
        i=i,
        name=name,
        rest=rest,
        wrappers=wrappers,
        outs=outs,
        ins=ins,
        feeds=feeds,
        ndocs=ndocs,
        run=run,
        q=q,
        cwds=local,
    )
    if (r := odd_form(cmd, ctx)) or lookup:
        ctx.block(name or "its form")
        return r  # `command -v x` runs nothing
    if name in ("cd", "pushd", "popd"):  # where the later commands run
        operands, swaps, may_stay = cd_words(rest)
        target = operands[0] if operands else "~"
        if target in ("$OLDPWD", "${OLDPWD}", "~-"):  # the shell's, not the hook's: where `cd -` goes
            target = "-"
        old = getattr(cwds, "old", None)  # where `cd -` goes, once a cd in this call set it
        pushed = getattr(cwds, "pushed", ())
        new = (
            set(pushed[-1])
            if name == "popd" and pushed
            else old
            if target == "-" and old is not None
            else {start} | (cwds if target == "-" else set())
            if target == "-" or name == "popd"
            else {guard_paths.real(target, c) for c in cwds}
            | {logical(target, c) for c in cwds}
            | cdpath_dirs(target, ctx.raw)
            | {guard_paths.real(c.replace(*swaps, 1), "/") for c in cwds if swaps and swaps[0] in c}
        ) | (
            set(cwds) if after_or or piped or may_stay else set()
        )  # `cd a || cd b`: b only when a failed; `x | cd a`: a subshell's
        if not all(map(os.path.isdir, new)):  # a cd into a missing folder fails: after `;` the call stays where it was
            new |= set(cwds)
        if len(new) > MAX_DIRS:  # found in review: 16 `cd a || cd b` made 2^16 folders, 23 s for every path in them
            ctx.block(name)
            return ODD.format(f"a {name} that may land in more than {MAX_DIRS} folders")
        here = {os.path.realpath(start)}  # the explorer's `cd <where the call already runs> && …` changes nothing
        # a redirection is made before the cd runs, in the folders the call was in: `cd <run> > file` truncates file
        quiet = not (ins or feeds) and all(
            guard_shell.unmark(o) in ("/dev/null", "/dev/stdout", "/dev/stderr") for o in outs
        )
        first = ctx.explorer and i == 0 and name == "cd" and target != "-" and set(cwds) == {start} and quiet
        if not (first and (new == here or into_run(rest, new, cwds, ctx, after_or))):
            ctx.block(name)
        before = set(cwds)
        if isinstance(cwds, Dirs):
            cwds.old = set(cwds)
            cwds.pushed = pushed[:-1] if name == "popd" else (*pushed, frozenset(cwds)) if name == "pushd" else pushed
        cwds.clear()
        cwds.update(new)
        if quiet:
            return None
        local = (
            before  # its redirections go through the checks below (a file of the data folder, the config, a run file)
        )
    here_cwd = next(iter(local))  # `bash -c '…'` and `eval '…'`: their text is a command
    r = (
        (
            _check(guard_shell.unmark(run[1]), here_cwd, ctx, depth + 1, docs)
            if run[0] == "c"
            else _check(guard_shell.unmark(" ".join(rest)), here_cwd, ctx, depth + 1, docs, cwds)
            if name == "eval"  # it runs in this shell: its cd moves the call (found in review: `eval cd share`)
            else _check(guard_shell.unmark(rest[0]), here_cwd, ctx, depth + 1, docs, cwds.snapshot())
            if name == "trap" and rest and rest[0][:1] != "-" and isinstance(cwds, Dirs)  # its text runs at the signal
            else shell_text(cmd, ctx, here_cwd, depth, docs)
            if name in guard_shell.SHELLS and run[0] == "stdin"
            else guard_browser.check_pw(plain, ctx.explorer, ctx.marker, local, outs)
            if name == "playwright-cli"
            else check_acli(rest)
            if name == "acli"
            else check_qamem(q, ctx, local, start)
            if q is not None
            else None
        )
        or (explorer_net(name, rest, ctx.raw) if ctx.explorer and name in NET_CLIS else None)
        or (
            SOCKET_REASON  # found in audit: bash opens a connection for `< /dev/tcp/<host>/<port>`, any program reads it
            if ctx.explorer and any(guard_shell.unmark(p).startswith(("/dev/tcp/", "/dev/udp/")) for p in outs + ins)
            else None
        )
    )
    ctx.runs_pw = ctx.runs_pw or name == "playwright-cli" or q is not None
    if not r and q is not None and q[:1] == ["run-cases"]:
        r, held = guard_browser.run_case_steps(
            [guard_shell.unmark(a) for a in q], ctx.explorer, ctx.marker, local, start
        )
        if held:
            ctx.hold(held)
    if name == "playwright-cli" and (held := guard_browser.held_in(plain, local, start, ctx.marker)):
        ctx.hold(held)
        if held == RISKY_WORD and ctx.explorer and (ctx.marker or {}).get("mode") == "locators":
            r = r or guard_browser.LOCATORS_CLICK
    if q is not None and qamem_asks(q):
        ctx.hold(MEMORY_WORD)
    if not approvable(cmd, start, ctx.explorer):
        ctx.block(name if i == 0 and name else "a prefix or wrapper")
    if r:
        return r
    writes, removes = changed(name, rest, redirects, local)
    if name == "playwright-cli":
        writes += guard_browser.pw_written(plain)
    # R4 holds the explorer to the changers it names: a find that deletes and sqlite3 count for the data folder only
    mine = ([w for w in redirects if w not in STREAMS], []) if name in ("find", "sqlite3") else (writes, removes)
    return (
        profile_rule(
            name, rest, outs, ins, local, guard_browser.pw_profile_values(plain) if name == "playwright-cli" else ()
        )
        or data_rule(name, writes, removes, local)
        or (explorer_files(name, rest, mine[0], mine[1], local, start) if ctx.explorer else None)
    )


def shell_text(cmd: Command, ctx, cwd, depth, docs):
    """A shell that reads its commands on stdin (`bash <<EOF`, `bash <<< '…'`, `echo '…' | bash`) runs text no segment
    of the call spells as a command: each text it reads is checked as one (a `bash -c` string's way). What the guard
    can't read, a file piped in (`cat x.sh | bash`), is a script file to the explorer."""
    texts, src = list(cmd.feeds), ctx.piped
    if src is not None:
        words, _, _, _, _ = guard_shell.split_redirects(src)
        k, _, _, _ = guard_shell.command_word(words)
        prog, args = (guard_shell.prog_name(words[k]), words[k + 1 :]) if k is not None else ("", [])
        if prog in ("echo", "printf"):
            fmt = prog == "printf" and "%" in "".join(args[:1])  # printf '%s\n' 'cmd': the format is no command
            texts.append(" ".join(args[fmt:]))
        elif prog == "cat" and not [a for a in args if not a.startswith("-")]:
            texts += list(docs)  # `cat <<EOF | bash`
        elif ctx.explorer:
            return SCRIPT_PIPE_REASON
    for text in texts:
        if r := _check(guard_shell.unmark(text), cwd, ctx, depth + 1, docs):
            return r
    return None
