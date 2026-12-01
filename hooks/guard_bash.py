"""The guard's check of one Bash command: the odd forms it won't read, each segment's rules, and the calls it
approves at once."""

from __future__ import annotations

import glob
import json
import os
import re
from itertools import takewhile

import guard_paths
import guard_shell
import guard_tools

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
)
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
    pos = guard_tools.pw_args(rest)
    if name == "playwright-cli" and not guard_tools.pw_help(rest):  # also where the call reads as naming none
        if live_target(pos, ctx.live):  # (`play''wright-cli`): the target is what the Delete hold reads
            return ODD.format('a playwright-cli verb, eval text or arguments from $VAR, $(...) or "$@"')
        if globbed_target(pos, cmd.cwds):
            return ODD.format("a click or eval target that is a glob matching a file (the shell passes its name)")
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
            and not guard_tools.pw_help(rest)
            and (
                any(map(guard_shell.computed_word, guard_tools.pw_lead(rest)))  # the verb, a word before it
                or any(POS_PARAM_RE.match(a) and a in ctx.live for a in rest)  # O2; '$5' is text (live_target)
                or (pos[:1] == ["eval"] and any(ONLY_VARS_RE.fullmatch(a) for a in pos[1:]))
            ),
            'a playwright-cli verb, an option before it, eval text or arguments from $VAR, $(...) or "$@"',
        ),
        (  # the shell makes it the names of files where the call runs: a saved file named cookie-list, as the verb
            name == "playwright-cli"
            and not guard_tools.pw_help(rest)
            and any(guard_paths.GLOB_RE.search(w) for w in guard_tools.pw_lead(rest)),
            "a glob (*, ?, [) in a playwright-cli verb or an option before it",
        ),
        (
            name == "acli" and any(map(guard_shell.computed_word, guard_tools.acli_head(rest))),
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
        return guard_tools.MARKER_REASON
    if any(near(p, configs) or os.path.basename(p) == "cli.config.json" for p in bad):
        return CONFIG_REASON
    return guard_paths.run_files_reason() if bad else None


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


def _acli_approvable(rest):
    """Strictly read-only acli calls that never mutate auth state or open a browser (`--web` / `-w`, also in a cluster
    of short options: acli reads `-wf summary` as `--web --fields summary`, `-w=true` as `--web`)."""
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


RISKY_CLICK = {"delete", "remove"}  # a control's name holds one of them, as a word
# the words of a name or an id: zone-remove-button, btn_delete, deleteButton, DELETE_ROW ("Removed" is another word)
_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_REF_RE = re.compile(r"(?:f\d+)?e\d+")  # a snapshot's ref (e15), behind its frame's (f2e15)
REF_LOOKUPS = 2  # refs one call's targets may name and have looked up; a pressing call that names more is held
# refs the click steps of one `qa-mem run-cases` call may name in all and have looked up; a script that names more is
# held unread (found in an audit: 250 steps of refs took 19 s with big snapshots, past the hook's 10 s)
RUN_CASE_REFS = 8
# a ref spelled as a locator, in each language playwright-cli reads one in: getByRef('e15'), get_by_ref(r'e15'),
# GetByRef(@"e15"), getByRef ("e15"), aria-ref=e15 (alone or in locator('…')); matched with its JS escapes decoded
_REF_SPELLED_RE = re.compile(
    r"get_?by_?ref\s*\(\s*[r@]?(['\"`])((?:f\d+)?e\d+)\1\s*\)|aria-ref\s*=\s*['\"`]?((?:f\d+)?e\d+)", re.I
)
# a ref method or engine: each needs its ref read (_REF_SPELLED_RE), or the call is held (not `#aria-reference`)
_REF_METHOD_RE = re.compile(r"(?<![\w$])get_?by_?ref\s*\(|(?<![\w-])aria-ref\s*=", re.I)
RISKY_WORD = guard_paths.RISKY_WORD  # Ctx.block's word for it: PostToolUse tells the explorer, the trace counts it
POINTER_WORD = guard_paths.POINTER_WORD  # likewise, for a click on whatever is under the pointer
MEMORY_WORD = "qa-mem removal or setup"  # likewise, for guard_tools.qamem_asks
HELD = {  # why the user is asked (Ctx.hold)
    BRACE_WORD: "a {a,b} brace list makes other words than the ones the guard checked, in a call that names a guarded "
    "tool, folder, file or host: confirm the words it makes",
    RISKY_WORD: "a click or drag on a control named Delete or Remove: confirm that it is yours to remove",
    POINTER_WORD: "a press of the mouse button clicks whatever is under the pointer, which the guard can't name",
    MEMORY_WORD: "this qa-mem command removes what memory holds or changes Claude Code's settings",
}
LOCATORS_CLICK = (
    "a locators run saves nothing and deletes nothing: no click or drag on a control named Delete or Remove"
)
SNAPSHOTS, SNAPSHOT_CAP = 5, 2 << 20  # the newest page-*.yml files read for a ref's name, and how much of each


def ref_label(ref, cwd):
    """The line the newest snapshot playwright-cli saved (.playwright-cli/page-*.yml, under the call's folder or the
    project's) has for `ref`, without the ref, or "": the element's role and name, and its text when it has no name
    (`- generic [ref=e15]: Delete`). After another page loads the refs start again, so the newest file that holds the
    ref stands. Never through a link, never more than SNAPSHOT_CAP of a file; any trouble is no line."""
    files = []
    for base in dict.fromkeys(b for b in (cwd, os.environ.get("CLAUDE_PROJECT_DIR")) if b):
        try:
            with os.scandir(os.path.join(base, ".playwright-cli")) as found:
                files += [
                    (e.stat(follow_symlinks=False).st_mtime, e.path)
                    for e in found
                    if e.name.startswith("page-") and e.name.endswith(".yml") and e.is_file(follow_symlinks=False)
                ]
        except OSError:
            continue
    mark = f"[ref={ref}]"
    for _, path in sorted(files, reverse=True)[:SNAPSHOTS]:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                text = f.read(SNAPSHOT_CAP).decode("utf-8", "replace")
        except OSError:
            continue
        line = next((x for x in text.splitlines() if mark in x), "")
        if line:
            return line.replace(mark, " ")
    return ""


def risky_click(rest, cwd):
    """Whether a playwright-cli click, dblclick, drag (its source or target) or pressing eval (_risky_eval) is on a
    control named Delete or Remove: its locator says so, or a saved snapshot gives its ref that name (ref_label). Such a call is never approved, so Claude Code's own permission
    check decides it (found live: an approved click opened a Delete dialog on another user's record). A ref no saved
    snapshot holds is not held back: `find` prints refs and saves none. A call that only prints help presses nothing."""
    args = guard_tools.pw_args(rest)
    if guard_tools.pw_help(rest):
        return False
    if args[:1] == ["eval"]:
        return _risky_eval(rest, args, cwd)
    if len(args) < 2 or args[0] not in PRESS_VERBS:
        return False
    named = _target_names(args[1 : 1 + PRESS_VERBS[args[0]]], cwd)
    return named is None or _names_risky(named)


def _risky_eval(rest, args, cwd):
    """risky_click for an eval, the same click by another door (found in an audit: `eval
    "document.querySelector('#deleteButton').click()"` was approved): its code (the word after `eval`) calls a press
    (guard_tools.EVAL_PRESS_RE), and the call's words, less the code's own removing method calls
    (guard_tools.js_strip_removals), or a target ref a saved snapshot names (`eval "el => el.click()" e15`), say Delete
    or Remove. JS escapes are read as JS reads them, and the press also with the code's comments taken out
    (guard_tools.js_strip_comments); a name built at run time ('Del' + 'ete') is not seen."""
    if len(args) < 2:
        return False
    code = guard_shell.unmark(args[1])
    if not any(
        guard_tools.EVAL_PRESS_RE.search(guard_tools.js_unescape(c))
        for c in (code, guard_tools.js_strip_comments(code))
    ):
        return False
    named = _target_names(args[2:], cwd)
    others = list(rest)
    others.remove(args[1])
    return named is None or _names_risky(
        " ".join(
            [guard_tools.js_unescape(guard_tools.js_strip_removals(code)), guard_shell.unmark(" ".join(others)), named]
        )
    )


def _target_names(words, cwd):
    """The text that names what these target words point at: the words, as written and with their escapes decoded
    (found in an audit: `name: '\\u0044elete'` was approved; playwright-cli decodes it), and the line a saved snapshot
    has for each ref among them (ref_label), bare or spelled as a locator (_REF_SPELLED_RE). None when they name more
    than REF_LOOKUPS refs: each lookup reads the snapshots again (found in review: an eval with 4500 refs ran past the
    hook's time); and when a ref method names a ref it can't read (found in an audit: `get_by_ref('\\U00000065…')`)."""
    words = [guard_shell.unmark(w) for w in words]
    refs = target_refs(words)
    if refs is None or len(refs) > REF_LOOKUPS:
        return None
    decoded = [guard_tools.js_unescape(w) for w in words]
    css = [guard_tools.css_unescape(w) for w in words]  # a selector as written: `#\64 elete`
    readings = dict.fromkeys(d for d in (*decoded, *css) if d not in words)
    return " ".join([*words, *readings, *(ref_label(r, cwd) for r in refs)])


def target_refs(words):
    """The refs these target words name, bare or spelled as a locator (_REF_SPELLED_RE, read with its JS escapes
    decoded), or None when a ref method names a ref it can't read."""
    refs = [w for w in words if _REF_RE.fullmatch(w)]
    for w in map(guard_tools.js_unescape, words):
        spelled = [m.group(2) or m.group(3) for m in _REF_SPELLED_RE.finditer(w)]
        if len(spelled) < len(_REF_METHOD_RE.findall(w)):
            return None
        refs += spelled
    return refs


def _names_risky(named):
    """Whether a name, an id or a text holds Delete or Remove as a word (_WORD_RE)."""
    return any(w.lower() in RISKY_CLICK for w in _WORD_RE.findall(named))


def held_word(rest, cwd):
    """Ctx.hold's word for a playwright-cli call the user is asked about, or None: a click on Delete or Remove (risky_click), and a `mousedown`. That one clicks whatever is under
    the pointer, which the guard can't name (found live: a click by screen coordinates the first rule never saw).
    Moving the pointer, `mouseup` and the wheel press nothing."""
    if guard_tools.pw_args(rest)[:1] == ["mousedown"]:
        return POINTER_WORD
    return RISKY_WORD if risky_click(rest, cwd) else None


def held_in(rest, cwds, start, ctx):
    """held_word over the folders playwright-cli may have saved its snapshots in: where the call runs, where it started
    and the run folder (an earlier call that ran `cd <run> && playwright-cli …` saved them there)."""
    run_dir = (ctx.marker or {}).get("run_dir")
    folders = {*cwds, start, *([run_dir] if isinstance(run_dir, str) and run_dir else [])}
    return next(filter(None, (held_word(rest, c) for c in sorted(folders))), None)


def run_case_steps(q, ctx, cwds, start):
    """qa-mem run-cases runs a step script from Python, out of the guard's sight: each step is checked here as the
    playwright-cli call it becomes (check_pw: allowedHosts, the denied verbs, the eval rules, its files), and a step a
    direct call would hold for the user (held_word: a Delete or Remove click) holds the whole call. A script the
    guard can't read as lib reads it is denied."""
    values = guard_shell.opt_values(q, "--steps")
    # any `$`, not only one dynamic() can't resolve: the shell expands `$_` or `$HOME` in "…" with values the call
    # itself may set (`echo Delete >/dev/null && …`), and the words lose their quotes before the guard reads them
    if len(values) != 1 or "$" in values[0] or guard_shell.dynamic(values[0]):
        return guard_tools.STEPS_REASON
    try:
        script = json.loads(guard_shell.unmark(values[0]))
    except (ValueError, RecursionError):
        return guard_tools.STEPS_REASON
    if not isinstance(script, dict) or not all(isinstance(v, list) for v in script.values()):
        return guard_tools.STEPS_REASON
    ctx.runs_pw, named = True, 0  # named: the refs the click steps so far name (RUN_CASE_REFS)
    for cid, steps in script.items():
        for k, step in enumerate(steps, 1):
            words, why = guard_tools.step_words(step)
            rest, files = ["-s=qa", *(words or [])], []
            why = why or guard_tools.check_pw(rest, ctx, cwds, files)
            if why or files:
                return f"qa-mem run-cases {cid} step {k}: {why or 'a step writes no file'}"
            args = guard_tools.pw_args(rest)
            if args[:1] in (["click"], ["dblclick"]):
                refs = target_refs([guard_shell.unmark(w) for w in args[1:2]])
                named += RUN_CASE_REFS + 1 if refs is None else len(refs)  # an unreadable ref is held
            if named > RUN_CASE_REFS:
                ctx.hold(RISKY_WORD)  # each lookup reads the snapshots again: past the cap, held unread
            elif held := held_in(rest, cwds, start, ctx):
                ctx.hold(held)
    return None


# `~-` is the shell's OLDPWD (the folder a cd left: where the call started) and `~1`, `~-1`, `~+1` its directory stack:
# words the guard reads as a name under the folder the command runs in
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
        or (cmd.name == "acli" and _acli_approvable(cmd.rest))
        or (cmd.name in ("head", "tail", "grep") and _filter_ok(cmd.name, cmd.rest, cwd, bases, explorer))
        or (
            cmd.name == "sleep"
            and len(cmd.rest) == 1
            and bool(re.fullmatch(r"\d+(?:\.\d+)?", cmd.rest[0]))
            and float(cmd.rest[0]) <= 30
        )
        or (
            q is not None
            and not guard_tools.qamem_asks(q)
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
            else guard_tools.check_pw(rest, ctx, local, outs)
            if name == "playwright-cli"
            else guard_tools.check_acli(rest)
            if name == "acli"
            else guard_tools.check_qamem(q, ctx, local, start)
            if q is not None
            else None
        )
        or (guard_tools.explorer_net(name, rest, ctx.raw) if ctx.explorer and name in NET_CLIS else None)
        or (
            SOCKET_REASON  # found in audit: bash opens a connection for `< /dev/tcp/<host>/<port>`, any program reads it
            if ctx.explorer and any(guard_shell.unmark(p).startswith(("/dev/tcp/", "/dev/udp/")) for p in outs + ins)
            else None
        )
    )
    if not r and q is not None and q[:1] == ["run-cases"]:
        r = run_case_steps(q, ctx, local, start)
    if name == "playwright-cli" and (held := held_in(rest, local, start, ctx)):
        ctx.hold(held)
        if held == RISKY_WORD and ctx.explorer and (ctx.marker or {}).get("mode") == "locators":
            r = r or LOCATORS_CLICK
    if q is not None and guard_tools.qamem_asks(q):
        ctx.hold(MEMORY_WORD)
    if not approvable(cmd, start, ctx.explorer):
        ctx.block(name if i == 0 and name else "a prefix or wrapper")
    if r:
        return r
    writes, removes = changed(name, rest, redirects, local)
    if name == "playwright-cli":
        writes += pw_written(rest)
    # R4 holds the explorer to the changers it names: a find that deletes and sqlite3 count for the data folder only
    mine = ([w for w in redirects if w not in STREAMS], []) if name in ("find", "sqlite3") else (writes, removes)
    return (
        profile_rule(
            name, rest, outs, ins, local, guard_tools.pw_profile_values(rest) if name == "playwright-cli" else ()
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


def pw_written(rest):
    """The files a playwright-cli command writes (not the ones upload, drop or state-load read)."""
    args = guard_tools.pw_args(rest)
    return guard_shell.opt_values(rest, "--filename") + (
        args[1:] if (args or [""])[0] in ("video-start", "pdf") else []
    )
