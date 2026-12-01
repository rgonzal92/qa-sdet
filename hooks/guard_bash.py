"""The guard's check of one Bash command: its text read as the shell splits it (quotes, operators, redirections,
heredocs, $(…) and `…`), each simple command's rules (acli, qa-mem, the explorer's programs, network and files, the
profile and the data folder), and the calls approved at once (R8). It reads plain shell; a form it doesn't read is
never approved, and Claude Code's own permission check decides it."""

from __future__ import annotations

import glob
import os
import re
from itertools import takewhile

import guard_browser
import guard_paths

MAX_TEXT, TOO_LONG = 100_000, "the command is too long to check; split it"
MAX_DIRS = 32  # the folders a call's later commands may run in (cd fan-out)
URL_RE = guard_browser.URL_RE
ODD = "{} can't be checked; run the guarded command directly (spell out program, verb and paths)"
CONFIG_REASON = (
    "the qa-sdet config holds allowedHosts (cli.config.json picks the browser): read them, but leave them unchanged"
)
DB_REASON = "{} on the qa-sdet memory DB directory is blocked (only qa-mem writes it)"
BRACE_WORD = "a brace expansion"  # Ctx.block's and Ctx.hold's word for it: PostToolUse names it, the trace counts it
BRACE_REASON = (
    "the explorer writes no {a,b} or {1..3} brace list (the shell makes other words of it than the ones checked "
    "here): write each word out"
)
RISKY_WORD, POINTER_WORD = guard_paths.RISKY_WORD, guard_paths.POINTER_WORD  # the held presses (guard_browser)
MEMORY_WORD = "qa-mem removal or setup"  # Ctx.hold's word for qamem_asks
HELD = {  # why the user is asked (Ctx.hold)
    BRACE_WORD: "a {a,b} brace list makes other words than the ones the guard checked, in a call that runs a guarded "
    "tool or names the qa-sdet data or a profile folder: confirm the words it makes",
    RISKY_WORD: "a click or drag on a control named Delete or Remove, or on one the shell names: confirm that it is "
    "yours to press",
    POINTER_WORD: "a press of the mouse button clicks whatever is under the pointer, which the guard can't name",
    MEMORY_WORD: "this qa-mem command removes what memory holds or changes Claude Code's settings",
}


# ---------- the text as the shell splits it ----------
@guard_paths.record
class Segment:
    """One simple command of a Bash call, as Scan reads it."""

    words: list[str]  # its words as the shell passes them on, quotes gone, redirections out
    live: list[bool]  # per word: an expansion the shell makes stands in it ($VAR, ${…}, $(…), `…`, <(…))
    globbed: list[bool]  # per word: an unquoted *, ? or [ the shell may make file names of
    outs: list[str]  # the files it redirects output to
    ins: list[str]  # the files it redirects input from
    feeds: list[str]  # the texts it reads on stdin: here-strings and heredocs
    after: str  # the operator before it: "" first, ";", "&&", "||", "|", "&" or a newline
    i: int | None  # where its program is in `words`, wrappers and assignments aside; None: it runs none
    name: str  # the program, without its folder; "" for none
    rest: list[str]  # the words after the program
    wrappers: list[str]  # the wrappers in front of the program (env, sudo, timeout, xargs, ...)


OPERATORS = ("&&", "||", ";;", "|&", ";", "&", "|", "(", ")", "\n")
REDIR_RE = re.compile(r"&>>|&>|>>|>\||>&|<<<|<<-|<<|<>|<&|>|<")
PARAM_RE = re.compile(r"[~=^+]*(?:[A-Za-z_]\w*|[0-9@*#?$!_-])")  # after the $: zsh's $~x, $=x, $^x and $+x too


def match_paren(text, k):
    """Index of the ')' closing the '(' at text[k] (len(text) if unclosed); a paren in quotes closes nothing."""
    depth, j, q = 0, k, None
    while j < len(text):
        c = text[j]
        if c == "\\" and q != "'":
            j += 1
        elif q or c in "'\"":
            q = None if c == q else q or c
        elif c in "()":
            depth += 1 if c == "(" else -1
            if depth == 0:
                return j
        j += 1
    return len(text)


class Scan:
    """A Bash call's text as the shell splits it: `items`, its segments (Segment) and the `(` and `)` between them;
    `subs`, the texts it runs as commands of their own ($(…), `…`, <(…), and the ones a heredoc with an unquoted
    delimiter holds); `odd`, what keeps it from being plain (a subshell, &, an unclosed quote, a heredoc); `braces`,
    whether a word holds an unquoted {a,b} or {1..3} list. A '#' at a word's start begins a comment; a heredoc's
    lines are its command's stdin, never commands."""

    def __init__(self, text):
        self.text, self.items, self.subs, self.odd, self.braces = text, [], [], [], False
        self.docs: list[tuple[bool, str, bool, list[str]]] = []  # heredocs to read: strip tabs, end, live, feeds
        self.q: str | None = None  # the quote the scan is in
        self.after, self.redirect = "", ""  # the operator before this segment; the redirection a word is the target of
        self.new_segment()
        self.new_word()
        i = 0
        while i < len(text):
            i = self.step(i)
        if self.q:
            self.odd.append("an unclosed quote")
        self.end_word()
        self.end_segment("")

    def new_segment(self):
        self.words, self.live, self.globbed = [], [], []
        self.outs, self.ins, self.feeds = [], [], []

    def new_word(self):
        self.buf: list[str] = []
        self.started = self.quoted = self.is_live = self.is_glob = False
        self.depth, self.sep = 0, False  # brace-list state: `{` open, a `,` or `..` seen in it

    def end_word(self):
        if not self.started:
            return
        word, kind = "".join(self.buf), self.redirect
        self.redirect = ""
        if not kind:
            self.words.append(word)
            self.live.append(self.is_live)
            self.globbed.append(self.is_glob)
        elif kind in ("<<", "<<-"):  # a heredoc's delimiter: its lines follow the line's end
            self.docs.append((kind == "<<-", word, not self.quoted, self.feeds))
        elif kind == "<<<":
            self.feeds.append(word)
        elif kind in (">&", "<&") and re.fullmatch(r"\d*-?", word):
            pass  # `2>&1`, `>&-`: an fd, no file
        else:
            (self.ins if kind in ("<", "<&") else self.outs).append(word)
            self.ins += [word] if kind == "<>" else []
        self.new_word()

    def end_segment(self, op):
        if self.words or self.outs or self.ins or self.feeds:
            i, wrappers = program(self.words)
            name = prog_name(self.words[i]) if i is not None else ""
            rest = self.words[i + 1 :] if i is not None else []
            seg = Segment(
                self.words,
                self.live,
                self.globbed,
                self.outs,
                self.ins,
                self.feeds,
                self.after,
                i,
                name,
                rest,
                wrappers,
            )
            self.items.append(seg)
        elif op in ("&", "|", "&&", "||", "|&"):
            self.odd.append("an operator with no command before it")
        if op in ("(", ")", "&"):
            self.odd.append("a subshell or &")
            self.items += [op] if op != "&" else []
        self.after = op
        self.new_segment()

    def step(self, i):
        t, c = self.text, self.text[i]
        nxt = t[i + 1 : i + 2]
        if self.q == "'":
            self.q = None if c == "'" else self.q
            self.buf += [] if c == "'" else [c]
            return i + 1
        if c == "\\":
            if nxt == "\n":
                return i + 2  # a line continuation
            self.buf.append(c + nxt if self.q == '"' and nxt not in '$`"\\\n' else nxt)
            self.started = self.quoted = True
            return i + 2
        if c == "`" or (c == "$" and (self.q == '"' or nxt != "'")) or (not self.q and c in "<>" and nxt == "("):
            return self.expansion(i)
        if self.q == '"':
            self.q = None if c == '"' else self.q
            self.buf += [] if c == '"' else [c]
            return i + 1
        if c == "$":  # $'…': a quote whose escapes stay as written
            j = i + 2
            while j < len(t) and t[j] != "'":
                j += 2 if t[j] == "\\" else 1
            self.buf.append(t[i + 2 : j])
            self.started = self.quoted = True
            return j + 1
        if c in "'\"":
            self.q, self.started, self.quoted = c, True, True
            return i + 1
        if c == "#" and not self.started:
            end = t.find("\n", i)
            return len(t) if end < 0 else end
        if c in " \t":
            self.end_word()
            return i + 1
        if c in "<>" or (c == "&" and nxt == ">"):
            return self.redirection(i)
        if c in ";&|()\n":
            op = next(o for o in OPERATORS if t.startswith(o, i))
            self.end_word()
            self.end_segment(op)
            i += len(op)
            return self.heredocs(i) if op == "\n" and self.docs else i
        self.is_glob = self.is_glob or c in "*?["
        if c == "{":
            self.depth += 1
        elif self.depth and (c == "," or t.startswith("..", i)):
            self.sep = True
        elif c == "}" and self.depth:
            self.braces, self.depth = self.braces or self.sep, self.depth - 1
        self.buf.append(c)
        self.started = True
        return i + 1

    def expansion(self, i):
        """A `…`, $(…), $((…)), ${…}, $NAME, $"…" or <(…) at text[i]: its text stays in the word, which is live; the
        command it holds is one of `subs`."""
        t, c, j = self.text, self.text[i], i + 1
        while c == "$" and t.startswith("\\\n", j):  # a line continuation between the $ and its name: joined
            j += 2
        nxt = t[j : j + 1]
        end, body = j, None
        if c == "`":
            end = i + 1
            while end < len(t) and t[end] != "`":
                end += 2 if t[end] == "\\" else 1
            body, end = t[i + 1 : end], end + 1
        elif nxt == "(":
            close = match_paren(t, j)
            body, end = t[j + 1 : close], close + 1
            if c == "$" and body.startswith("(") and match_paren(t, j + 1) + 1 == close:  # $((…)): arithmetic
                body = body[1:-1] if re.search(r"\$\(|`", body) else None
        elif c == "$" and nxt == "{":
            close = t.find("}", j)
            end = len(t) if close < 0 else close + 1
            body = t[j + 1 : end - 1] if re.search(r"\$\(|`", t[j:end]) else None
        elif c == "$" and nxt == '"':  # $"…": a locale string, read as "…"
            self.q, self.started, self.quoted = '"', True, True
            return i + 2
        elif c == "$" and (m := PARAM_RE.match(t, j)):
            end = m.end()
        else:
            self.buf.append(c)
            self.started = True
            return i + 1
        if body is not None:
            self.subs.append(body)
        self.buf.append(t[i:end])
        self.started = self.is_live = True
        return end

    def redirection(self, i):
        m = REDIR_RE.match(self.text, i)
        op = m.group() if m else self.text[i]
        if self.started and not self.quoted and "".join(self.buf).isdigit() and op[0] != "&":
            self.new_word()  # `2>`: the fd is no word
        else:
            self.end_word()
        self.redirect = "&>" if op in ("&>", "&>>", ">|", ">>") else op
        return i + len(op)

    def heredocs(self, i):
        """Read the lines of the heredocs this line opened, from text[i]: each a feed of its command."""
        lines = self.text[i:].split("\n")
        k = 0
        for strip, end, live, feeds in self.docs:
            body = []
            while k < len(lines) and (lines[k].lstrip("\t") if strip else lines[k]) != end:
                body.append(lines[k])
                k += 1
            k += 1
            feeds.append("\n".join(body))
            self.odd.append("a heredoc")
            if live:  # an unquoted delimiter: the shell runs its $(…) and `…`
                self.subs += [m.group(1) or m.group(2) for m in re.finditer(r"\$\(([^()]*)\)|`([^`]*)`", feeds[-1])]
        self.docs = []
        return min(len(self.text), i + sum(len(x) + 1 for x in lines[:k]))


# ---------- the program each segment runs ----------
WRAPPERS = {  # each with the options of its own that take a value
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-D", "-r", "-t", "-T"},
    "doas": {"-u", "-C"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "nohup": set(),
    "command": set(),
    "exec": {"-a"},
    "builtin": set(),
    "nice": {"-n", "--adjustment"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "time": {"-o", "-f"},
    "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-L", "-n", "-P", "-d", "-E", "-s", "-a"},
    "npx": {"-p", "--package", "-c", "--call"},
    "setsid": set(),
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
    **{w: set() for w in ("chronic", "unbuffer", "busybox", "toybox")},
    **{w: {"-w", "--wait", "-E", "-T", "-P", "-D"} for w in ("flock", "taskset", "chrt")},  # then one word: LEADING
}
LEADING = {"flock", "taskset", "chrt"}  # the lock file, the CPU mask, the priority: a word before the command
KEYWORDS = set("if then elif else do while until ! { } fi done esac coproc".split())
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "ash", "mksh", "csh", "tcsh", "rbash", "yash", "source", "."}
INTERP_RE = re.compile(
    r"python[\d.]*|pypy[\d.]*|node|nodejs|perl|ruby|php|deno|bun|Rscript|R|lua[\d.]*|luajit|tclsh[\d.]*|wish[\d.]*"
    r"|expect|jshell|osascript|[gmn]?awk"
)
GUARDED = {"playwright-cli", "acli", "qa-mem"}
_PLUGIN_QAMEM_VAR_RE = re.compile(r"^\$\{?(?:CLAUDE_PLUGIN_ROOT|CLAUDE_SKILL_DIR)\}?(?:/\.\.)*/bin/qa-mem$")


def prog_name(word):
    """A program word's name: its basename without `@version` or `.js`; `@playwright/cli` runs playwright-cli."""
    if word.startswith("@playwright/cli"):
        return "playwright-cli"
    return re.sub(r"@[^/]*$", "", os.path.basename(word)).removesuffix(".js")


def program(words):
    """(index of the program in words or None, the wrappers in front of it): assignments, keywords, wrappers and their
    options skipped (timeout's duration too). `case`, `for` and `select` run no program of their own; `command -v`
    looks one up."""
    i, wrappers, duration, lead = 0, [], False, False
    if words[:1] in (["case"], ["for"], ["select"]) or words[:2] in (["command", "-v"], ["command", "-V"]):
        return None, ["command"] if words[:1] == ["command"] else []
    while i < len(words):
        w, wrapper = words[i], wrappers[-1] if wrappers else None
        if re.match(r"[A-Za-z_]\w*\+?=", w) or (w in KEYWORDS and not wrapper):  # `env A=1 x` too
            i += 1
        elif wrapper and w.startswith("-"):  # in a cluster (`env -iu X`) the first letter that takes a value ends it
            short = {o[1] for o in WRAPPERS[wrapper] if len(o) == 2}
            at = None if w.startswith("--") else next((k for k, c in enumerate(w[1:], 1) if c in short), None)
            i += 2 if w in WRAPPERS[wrapper] or at == len(w) - 1 else 1
        elif duration and re.fullmatch(r"[\d.]+[smhd]?", w):
            i, duration = i + 1, False
        elif lead:
            i, lead = i + 1, False
        elif prog_name(w) in WRAPPERS:
            wrappers.append(prog_name(w))
            i, duration, lead = i + 1, wrappers[-1] == "timeout", wrappers[-1] in LEADING
        else:
            return i, wrappers
    return None, wrappers


def qamem_args(name, rest, cwds, word):
    """The arguments after qa-mem when this command runs it: bare qa-mem, a path to the plugin's bin/qa-mem (`word`, the
    program as written), or python3 [-I…] <plugin>/bin/qa-mem (by path, or as ${CLAUDE_PLUGIN_ROOT}/bin/qa-mem); else
    None."""
    if name == "qa-mem" and (
        "/" not in word or any(guard_paths.real(word, c) == guard_paths.PLUGIN_QA_MEM for c in cwds)
    ):
        return rest
    if "/" in word and any(guard_paths.real(word, c) == guard_paths.PLUGIN_QA_MEM for c in cwds):
        return rest
    if not re.fullmatch(r"python[\d.]*", name):
        return None
    k = next((k for k, a in enumerate(rest) if not re.fullmatch(r"-[ISsEOuBPqvbdix]+", a)), len(rest))
    script = rest[k] if k < len(rest) else ""
    if script and (
        any(guard_paths.real(script, c) == guard_paths.PLUGIN_QA_MEM for c in cwds)
        or _PLUGIN_QAMEM_VAR_RE.fullmatch(script)
    ):
        return rest[k + 1 :]
    return None


def how_run(name, rest):
    """("c", text) for `sh -c text`; ("code", None) for inline code, a module, a version or awk's program; ("file",
    path) for a script file; ("stdin", None) for code read on stdin."""
    if name in ("source", "."):
        return ("file", rest[0]) if rest else (None, None)
    shell, awk, c_text = name in SHELLS, "awk" in name, False
    for k, a in enumerate(rest):
        if k and rest[k - 1] in (("-o", "+o", "-O", "+O") if shell else ("-v", "-F", "-W", "-X")):
            continue  # an option's value
        if shell and re.fullmatch(r"-[a-zA-Z]*", a) and "c" in a:
            c_text = True  # the text is the first word after the options: `bash -c -x -- 'cmd'`
        elif c_text and not a.startswith(("-", "+")):
            return "c", a
        elif awk and a == "-f":
            return "file", (rest[k + 1 :] or [""])[0]
        elif a in ("-", "/dev/stdin") or (shell and a == "-s"):
            return "stdin", None
        elif not shell and (
            a in ("--version", "-V", "--help", "-h")
            or (not awk and re.fullmatch(r"-[A-Za-z]*[cemEpr]|--eval|--print", a))
        ):
            return "code", None
        elif not a.startswith(("-", "+")) and not c_text:
            return ("code", None) if awk else ("file", a)
    return ("c", "") if c_text else ("code", None) if awk else ("stdin", None)


# ---------- the explorer's programs (R4) ----------
PKG_RE = re.compile(  # they download code and run it
    r"npm|npx|pnpm|pnpx|yarn|bunx|corepack|volta|pipx?[\d.]*|uvx?|poetry|pdm|hatch|conda|mamba|micromamba|pixi|gem"
    r"|bundler?|cargo|go|nix(-shell|-env)?|brew"
)
AGENT_RE = re.compile(r"claude(-code)?|codex|gemini(-cli)?|aider(-chat)?")  # agent CLIs: a session of their own
AGENT_REASON = (
    "the explorer starts no other agent session (claude, codex, gemini, aider): a page could steer it into one that "
    "has none of its limits; test the page yourself, with playwright-cli and qa-mem"
)
SCRIPT_REASON = (
    "the explorer runs no script files (a page it read could have steered it to write one); run the commands directly"
)
INLINE_REASON = (
    "the explorer runs no inline code (python -c, node -e, bash -c, eval, a pipe or heredoc into an interpreter or a "
    "shell): a page it read could have steered it, and the guard can't read what the code does (rewrite the run "
    "marker, reach another host); read files with Read or jq, and use qa-mem and playwright-cli for the rest"
)
SED_REASON = (
    "the explorer runs sed only to read: sed -n 'N,Mp', or one s/…/…/ without the e or w flag (its w and e commands, "
    "a script file with -f, write or run what they say, unread by the guard)"
)
PKG_REASON = (
    "the explorer installs and runs no packages (npm, npx, pip, ...: they download code from other hosts and run it); "
    "test through the browser, or curl to an allowed host"
)
NET_CLIS = set(  # aria2c, ssh and the rest: no HTTP client the guard reads
    "curl wget http https xh httpie nc ncat netcat telnet socat aria2c ssh scp sftp ftp lynx w3m links elinks".split()
)
SOCKET_REASON = (
    "a /dev/tcp or /dev/udp redirection reaches other machines outside the browser; the explorer fetches only from "
    "the QA app (the browser, or curl/wget to an allowed host)"
)
_SED_OPTS = re.compile(r"-[nErsuz]*i\S*|-[nErsuz]+|--in-place\S*|--quiet|--silent|--regexp-extended")
# a sed regex: one line, and a `$` only as an anchor (in double quotes `$VAR` would be the shell's)
_SED_RE = r"(?:[^/\\$\n]|\\.|\$(?![\w{(]))*"
_SED_ADDR = rf"(?:\d+|\$|/{_SED_RE}/)"
_SED_PRINT = re.compile(rf"{_SED_ADDR}(?:,{_SED_ADDR})?p")  # 1,40p  5p  /dialog/,$p
_SED_SUBST = re.compile(rf"s/{_SED_RE}/{_SED_RE}/[gIip\d]*")  # s/a/b/g: no w (a file) or e (a command) flag


def sed_plain(rest):
    """Whether a sed call is in a form the explorer runs: options from _SED_OPTS, and -e scripts or one script, each a
    print (`1,40p`, `/x/,$p`) or one s/…/…/ without the e or w flag. Any other script (a w or e command, y, d, a), or
    one from a file (-f), is refused: sed runs or writes what it says, unread by the guard."""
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
    texts = scripts or operands[:1]
    return bool(texts) and all(_SED_PRINT.fullmatch(t) or _SED_SUBST.fullmatch(t) for t in texts)


def inline_code(name, rest, kind):
    """An interpreter (not awk) given its code inline or on stdin, as how_run reads it; a module (python -m json.tool)
    and --version/--help are not inline code."""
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


def explorer_runs_code(seg: Segment, run, cwds):
    """R4: deny reason when the explorer runs another agent CLI, a script file (also by its path: `./x.sh`), inline code
    of an interpreter or a shell (`bash -c`, `eval`, a pipe or heredoc into one), sed in other than its read forms, or a
    package (a page it read could have steered it to write or name one); None otherwise. `run`: how_run's."""
    name, rest, kind = seg.name, seg.rest, run[0]
    word = seg.words[seg.i] if seg.i is not None else ""
    if AGENT_RE.fullmatch(name):  # by any path or wrapper: the name is the program's basename
        return AGENT_REASON
    by_path = "/" in word and not (
        any(guard_paths.real(word, c) == guard_paths.PLUGIN_QA_MEM for c in cwds)
        or re.match(r"/(usr|bin|sbin|opt|snap)/", os.path.normpath(word))  # /usr/../tmp/x is /tmp/x
    )
    if kind == "file" or (kind == "stdin" and seg.ins) or by_path:  # ./x.sh: may not exist yet
        return SCRIPT_REASON
    if name == "eval" or (name in SHELLS and kind in ("c", "stdin")) or inline_code(name, rest, kind):
        return INLINE_REASON
    if name in ("sed", "gsed") and not sed_plain(rest):
        return SED_REASON
    if (
        PKG_RE.fullmatch(name)
        or "npx" in seg.wrappers
        or (
            re.fullmatch(r"python[\d.]*", name)
            and re.search(r"(^|\s)-m\s*(pip[\d.]*|pipx|uv|ensurepip)\b", " ".join(rest))
        )
    ):
        return PKG_REASON
    return None


# ---------- the plain-words rule and the presses the shell builds ----------
def built(seg: Segment, k):
    """Whether word k of the program's rest is one the shell builds: a live expansion or an unquoted glob."""
    j = seg.i + 1 + k if seg.i is not None else -1
    return 0 <= j < len(seg.words) and (seg.live[j] or seg.globbed[j])


def plain_words(seg: Segment, q):
    """O2, the plain-words rule: a playwright-cli verb or an option before it, acli's command words or a qa-mem
    subcommand the shell builds ($, a backquote, an unquoted glob) is denied. An allow rule such as
    `Bash(playwright-cli -s=qa *)` (the ones setup-permissions writes) would run what it builds unprompted."""
    rest = seg.rest
    if seg.name == "playwright-cli" and not guard_browser.pw_help(rest):
        if any(built(seg, k) for k in guard_browser.pw_lead(rest)):
            return ODD.format("a playwright-cli verb or an option before it from $VAR, $(...) or a glob")
    elif seg.name == "acli" and any(built(seg, k) for k in range(acli_head(rest))):
        return ODD.format("acli command words from $VAR, $(...) or a glob")
    elif q and built(seg, len(rest) - len(q)):
        return ODD.format("a qa-mem subcommand from $VAR, $(...) or a glob")
    return None


def built_target(seg: Segment):
    """Whether a click, dblclick, drag or eval names its control or its code with a word the shell builds: the page
    then gets other text than the guard read (`click "#del$@eteButton"` clicked #deleteButton). The user is asked."""
    at = guard_browser.pw_positions(seg.rest)
    return bool(at) and seg.rest[at[0]] in guard_browser.TARGET_VERBS and any(built(seg, k) for k in at[1:])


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
        outdir = (guard_browser.opt_values(rest, "--output-dir") or [""])[0]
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
        if re.search(r"[$`]", re.split(r"[/?#]", full.split("://", 1)[-1])[0]):
            return f"{name} to a host the shell fills in ($VAR, $(...)): {u}; write the allowed host out"
        if not guard_paths.host_ok(full, hosts):
            return f"{name} to non-allowlisted host: {u} (allowed: {sorted(hosts)}); the explorer fetches only from the QA app"
    return None


# ---------- one Bash call ----------
PW_ENV_RE = re.compile(r"(?<![\w$])(?:PLAYWRIGHT_MCP_|PWTEST_)")  # any name of theirs, however it is set
_PW_ENV_UNSET_RE = re.compile(r"(?<!\S)(?:-u\s*|--unset[=\s]\s*)(?:PLAYWRIGHT_MCP_|PWTEST_)\w*(?![\w+:=])")
PW_ENV_REASON = "PLAYWRIGHT_MCP_*/PWTEST_* variables change playwright-cli's browser or profile; use qa-mem browser-open without them"


def pw_env(cmd):
    """Whether the call names a PLAYWRIGHT_MCP_* or PWTEST_* variable, read as the shell joins its words (quotes,
    backslashes and backslash-newlines out: `env PLAYWRIGHT""_MCP_CONFIG=x`), other than one `env -u` unsets."""
    return PW_ENV_RE.search(_PW_ENV_UNSET_RE.sub("", re.sub(r"\\\n|['\"\\]", "", cmd))) is not None


class Ctx:
    """One Bash call: who runs it, its run marker, whether it can be approved and what the user is asked about."""

    def __init__(self, cwd, explorer=False, raw=""):
        self.explorer, self.raw = explorer, raw
        self.marker = guard_paths.read_marker(cwd)[1]
        self.approve, self.segments, self.blocker, self.ask, self.runs_pw = True, 0, None, None, False
        self.area = any(  # it names the data folder, a profile, or a folder above them short of HOME (as bash reads it)
            guard_paths.mentions_profile(t) or any(guard_paths.mentions(t, p) for p in guard_paths.area_roots())
            for t in dict.fromkeys((raw, guard_paths.as_read(raw)))
        )

    def block(self, what):
        """No approval for this call. `what` (a program, or a shape) is kept from the first time only: it is what
        PostToolUse names to the explorer and the run's trace counts."""
        if self.approve:
            self.blocker = what
        self.approve = False

    def hold(self, word):
        """The user is asked about this call (HELD says why). Never "no decision": an allow rule for `qa-mem *` or
        `playwright-cli -s=qa *` (the ones `setup-permissions` writes) would run such a call unprompted."""
        self.block(word)
        self.ask = self.ask or word


def check(cmd, cwd, ctx=None, depth=0, explorer=False):
    """Deny reason for a Bash command, or None; `ctx` gathers whether it is approved and what is asked."""
    ctx = ctx or Ctx(cwd, explorer, cmd)
    if len(cmd) > MAX_TEXT:  # found in review: the reading itself ran past the hook's time
        ctx.block("its length")
        return TOO_LONG
    if (r := _check(cmd, {cwd}, cwd, ctx, depth)) or depth:
        return r
    return PW_ENV_REASON if ctx.runs_pw and pw_env(cmd) else None


def _check(text, cwds, start, ctx, depth):
    """The check of one command text, run in the folders `cwds` (a cd in it moves them); `start`: where the call
    started. A $(…), `…` or <(…) it holds, and the text of `bash -c`, `eval` or a heredoc a shell reads, is checked as a
    text of its own and never approved."""
    sc = Scan(text)
    if depth:
        ctx.block("a nested command")
    for why in sc.odd:
        ctx.block(why)
    segs = [s for s in sc.items if isinstance(s, Segment)]
    if sc.braces:  # the shell makes other words of it than the ones checked here
        ctx.block(BRACE_WORD)
        if ctx.explorer:
            return BRACE_REASON
        if ctx.area or any(
            s.name in GUARDED or qamem_args(s.name, s.rest, cwds, s.words[s.i]) is not None
            for s in segs
            if s.i is not None
        ):
            ctx.hold(BRACE_WORD)
    for body in sc.subs:
        if r := _check(body, set(cwds), start, ctx, depth + 1):
            return r
    stack: list[set[str]] = []
    for k, item in enumerate(sc.items):
        if not isinstance(item, Segment):  # a subshell: a cd inside it doesn't leak out
            if item == "(":
                stack.append(set(cwds))
            elif stack:
                cwds = stack.pop()
            continue
        ctx.segments += 1
        nxt = sc.items[k + 1] if k + 1 < len(sc.items) else None
        piped = item.after in ("|", "|&") or (isinstance(nxt, Segment) and nxt.after in ("|", "|&"))
        if r := check_segment(item, cwds, start, ctx, depth, piped):
            return r
    return None


def check_segment(seg: Segment, cwds, start, ctx, depth, piped):
    """Check one simple command; a cd moves `cwds`. `piped`: it is a stage of a pipeline (a subshell of its own)."""
    name, rest, i = seg.name, seg.rest, seg.i
    if ctx.explorer and any(p.startswith(("/dev/tcp/", "/dev/udp/")) for p in seg.outs + seg.ins):
        return SOCKET_REASON  # found in audit: bash opens a connection for `< /dev/tcp/<host>/<port>`
    if i is None:  # `case`, `for`, an assignment alone, `command -v x`
        ctx.block(seg.words[0] if seg.words else "a redirection")
        return check_paths(seg, name, cwds, start, ctx)
    q = qamem_args(name, rest, cwds, seg.words[i])
    run = how_run(name, rest) if name in SHELLS or (INTERP_RE.fullmatch(name) and q is None) else (None, None)
    if (r := (explorer_runs_code(seg, run, cwds) if ctx.explorer else None) or plain_words(seg, q)) is not None:
        ctx.block(name)
        return r
    if name == "playwright-cli" and not guard_browser.pw_help(rest) and built_target(seg):
        ctx.hold(RISKY_WORD)
        if ctx.explorer and (ctx.marker or {}).get("mode") == "locators":
            return guard_browser.LOCATORS_CLICK
    if name in ("cd", "pushd", "popd"):
        return change_dir(seg, cwds, start, ctx, piped)
    nested = (
        run[1] if run[0] == "c" else " ".join(rest) if name == "eval" else rest[0] if name == "trap" and rest else None
    )
    if nested is not None and (r := _check(nested, cwds if name == "eval" else set(cwds), start, ctx, depth + 1)):
        return r  # eval runs in this shell: its cd moves the call
    for text in seg.feeds if name in SHELLS and run[0] == "stdin" else []:  # `bash <<EOF`: its text is a command
        if r := _check(text, set(cwds), start, ctx, depth + 1):
            return r
    ctx.runs_pw = ctx.runs_pw or name == "playwright-cli" or q is not None
    outs = list(seg.outs)  # check_pw adds the files playwright-cli reads and writes
    r = (
        guard_browser.check_pw(rest, ctx.explorer, ctx.marker, cwds, outs)
        if name == "playwright-cli"
        else check_acli(rest)
        if name == "acli"
        else check_qamem(q, ctx, cwds, start)
        if q is not None
        else None
    )
    r = r or (explorer_net(name, rest, ctx.raw) if ctx.explorer and name in NET_CLIS else None)
    if not r and q is not None and q[:1] == ["run-cases"]:
        r, held = guard_browser.run_case_steps(q, ctx.explorer, ctx.marker, cwds, start)
        if held:
            ctx.hold(held)
    if name == "playwright-cli" and (held := guard_browser.held_in(rest, cwds, start, ctx.marker)):
        ctx.hold(held)
        if held == RISKY_WORD and ctx.explorer and (ctx.marker or {}).get("mode") == "locators":
            r = r or guard_browser.LOCATORS_CLICK
    if q is not None and qamem_asks(q):
        ctx.hold(MEMORY_WORD)
    if not approvable(seg, q, outs, cwds, start, ctx.explorer):
        ctx.block(name if i == 0 else "a prefix or wrapper")
    return r or check_paths(seg, name, cwds, start, ctx)


def check_paths(seg: Segment, name, cwds, start, ctx):
    """The path rules of one command: the profile (R3), the data folder (R5), the explorer's files (R4)."""
    rest = seg.rest
    writes, removes = changed(name, rest, seg.outs, cwds)
    if name == "playwright-cli":
        writes += guard_browser.pw_written(rest)
    # R4 holds the explorer to the changers it names: a find that deletes and sqlite3 count for the data folder only
    mine = ([w for w in seg.outs if w not in STREAMS], []) if name in ("find", "sqlite3") else (writes, removes)
    skip = guard_browser.pw_profile_values(rest) if name == "playwright-cli" else ()
    return (
        profile_rule(name, rest, seg.outs, seg.ins, cwds, skip)
        or data_rule(name or "a redirection", writes, removes, cwds)
        or (explorer_files(name, rest, mine[0], mine[1], cwds, start) if ctx.explorer else None)
    )


def change_dir(seg: Segment, cwds, start, ctx, piped):
    """A cd, pushd or popd: where the later commands run. One that may fail (a missing folder, after `||`, in a pipe)
    leaves them where they were too; `cd -` and popd go back to where the call started. Approved only as the
    explorer's first command, into the run folder its marker names (into_run). Its redirections are made where the
    call was."""
    words = [a for a in seg.rest if not re.fullmatch(r"-[LPe@qs]+|--", a)]
    target = words[0] if words else "~"
    if seg.name == "popd" or target in ("-", "~-", "$OLDPWD", "${OLDPWD}"):
        new = {start} | set(cwds)
    else:
        new = {guard_paths.real(target, c) for c in cwds}
    if piped or seg.after == "||" or len(words) > 1 or not all(map(os.path.isdir, new)):
        new |= set(cwds)
    if len(new) > MAX_DIRS:  # each later path is read from every folder: past this the reading has no bound
        ctx.block(seg.name)
        return ODD.format(f"a {seg.name} that may land in more than {MAX_DIRS} folders")
    quiet = not (seg.ins or seg.feeds) and all(o in ("/dev/null", "/dev/stdout", "/dev/stderr") for o in seg.outs)
    if not (
        ctx.explorer
        and ctx.segments == 1
        and seg.i == 0
        and seg.name == "cd"
        and quiet
        and into_run(seg, new, start, ctx)
    ):
        ctx.block(seg.name)
    r = None if quiet else check_paths(seg, "", set(cwds), start, ctx)
    cwds.clear()
    cwds.update(new)
    return r


def into_run(seg: Segment, new, start, ctx):
    """The explorer's first cd of a call, into the folder it already runs in, or into the run folder its marker names
    or below it: a plain word (no $, glob or ~), and every folder it may reach exists, so the cd can't fail and leave
    the rest where the call started."""
    run_dir = (ctx.marker or {}).get("run_dir")
    words = list(seg.rest)
    while words[:1] in (["-L"], ["-P"]):  # only the options bash and zsh both take, before the folder
        words = words[1:]
    words = words[1:] if words[:1] == ["--"] else words
    if len(words) != 1 or any(seg.live) or any(seg.globbed) or words[0].startswith("~"):
        return False
    here = new == {os.path.realpath(start)}
    return here or (
        isinstance(run_dir, str)
        and bool(run_dir)
        and all(guard_paths.under(d, os.path.realpath(run_dir)) and os.path.isdir(d) for d in new)
    )


# ---------- what is approved at once (R8) ----------
STREAM_OUTS = ("/dev/null", "/dev/stdout", "/dev/stderr")
# `~-` is the shell's OLDPWD (the folder a cd left: where the call started) and `~1`, `~-1`, `~+1` its directory stack:
# words the guard would read as a name under the folder the command runs in
_OLD_TILDE_RE = re.compile(r"~(?:-|[+-]?\d+)(?=/|$)")
# a `**` folder: any depth to zsh, and to bash with globstar (`**/.env` is `.env` and `pk/a/.env`, not `*/.env`)
_RECURSIVE_RE = re.compile(r"(?:^|/)\*{2,}(?:/|$)")


def _expands(words, cwd):
    """Whether the shell makes several words of one of these unquoted globs: one that matches a file where the call
    runs (`grep .[a-e]* qa-out/x` reads .env), or a `**` folder (the walk that would tell has no bound). A glob that
    matches nothing reaches the program as written."""
    return any(
        _RECURSIVE_RE.search(a)
        or next(glob.iglob(guard_paths.bash_glob(os.path.join(cwd, guard_paths.expand(guard_paths.at(a, cwd))))), None)
        is not None
        for a in words
    )


def approvable(seg: Segment, q, outs, cwds, start, explorer):
    """R8: whether the guard approves this command at once. Its program first (no wrapper or assignment), no word the
    shell builds, no input redirection, here-string or heredoc; and in every folder it may run in (after an approved cd
    into the run folder), its outputs in a run folder of the folder the call started in (qa-out/ and <home>/runs/,
    never the home itself: the marker and the plugin log sit there) or a /dev stream, no unquoted glob that matches a
    file, and: playwright-cli; qa-mem but for the calls that ask; read-only acli; head, tail and grep reading stdin or
    run files; sleep up to 30; for the explorer also the read-only text tools (_read_only), with no file redirect."""
    bases = guard_paths.run_roots({start, os.environ.get("CLAUDE_PROJECT_DIR")})
    if seg.i != 0 or seg.ins or seg.feeds or any(seg.live) or any(map(_OLD_TILDE_RE.match, (*seg.words, *outs))):
        return False
    return bool(cwds) and all(_approvable_in(seg, q, outs, cwd, bases, explorer) for cwd in cwds)


def _approvable_in(seg: Segment, q, outs, cwd, bases, explorer):
    """approvable for one folder the command may run in."""
    name, rest = seg.name, seg.rest
    snaps = [f for f in grep_files(rest) or [] if _snapshots_glob(f, cwd)] if name == "grep" and explorer else []
    globs = [w for w, g in zip(seg.words, seg.globbed) if g and w not in snaps]
    if _expands(globs, cwd) or any(
        o not in STREAM_OUTS and not any(guard_paths.real(o, cwd).startswith(b + os.sep) for b in bases) for o in outs
    ):
        return False
    return (
        name == "playwright-cli"
        or (name == "acli" and acli_approvable(rest))
        or (name in ("head", "tail", "grep") and _filter_ok(name, rest, cwd, bases, explorer))
        or (
            name == "sleep"
            and len(rest) == 1
            and bool(re.fullmatch(r"\d+(?:\.\d+)?", rest[0]))
            and float(rest[0]) <= 30
        )
        or (q is not None and not qamem_asks(q))
        or (explorer and all(o in STREAM_OUTS for o in seg.outs) and _read_only(name, rest, cwd, bases))
    )


def _run_roots(cwd, bases):
    """The folders an approved filter may read: the run folders' (run_roots) and the snapshots in .playwright-cli/."""
    return bases | {
        os.path.realpath(os.path.join(b, ".playwright-cli")) for b in (cwd, os.environ.get("CLAUDE_PROJECT_DIR")) if b
    }


# the explorer's read-only text tools: the short options that take no value, the short options whose value is glued
# on or the next word, and the long options. An option outside these could write a file or run a program (sort -o,
# sort --compress-program, wc --files0-from): no approval then.
_READ_ONLY = {
    "cat": ("AbEensTtuv", "", set()),
    "wc": ("clLmw", "", {"--bytes", "--chars", "--lines", "--words", "--max-line-length"}),
    "cut": ("nsz", "bcdf", {"--complement", "--only-delimited", "--output-delimiter"}),
    "sort": ("bdfghiMnRrsuVz", "kt", {"--reverse", "--numeric-sort", "--unique", "--ignore-case", "--stable"}),
    "uniq": ("cdiuz", "fsw", {"--count", "--repeated", "--unique", "--ignore-case"}),
    "ls": ("1AaCcdFhklmnopqrSstUuvXx", "", set()),
}
# other files, the environment, loaded code; gawk's SYMTAB reaches any of those by a name built at run time
_AWK_READS = re.compile(r"getline|ENVIRON|ARGV|ARGC|PROCINFO|SYMTAB|close|@")
_JQ_FLAGS = "rcesnjaSM"  # jq's printing options, alone or in a cluster (-rc), and their long forms below
_JQ_LONG = set(
    "--raw-output --compact-output --exit-status --slurp --null-input --join-output --ascii-output --sort-keys "
    "--monochrome-output".split()
)
_JQ_READS = re.compile(r"\$|env|import|include|modulemeta|input_filename")  # a variable, the environment, a module
_HEAD_VAL_OPTS = {"-n", "-c", "--lines", "--bytes", "--sleep-interval", "--pid"}
_HEAD_SAFE_LONG = {"--quiet", "--silent", "--verbose", "--zero-terminated"}
SNAPSHOTS_GLOB = "page-*.yml"  # the snapshots playwright-cli saves, as agents/qa-explorer.md has the explorer grep them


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
        not guard_paths.GLOB_RE.search(f)
        and any(
            guard_paths.real(f, cwd).startswith(b + os.sep) or (not strict and guard_paths.real(f, cwd) == b)
            for b in roots
        )
    )
    if name in _READ_ONLY:
        files = _file_operands(name, rest)
        if files is None or (name == "uniq" and len(files) > 1):  # uniq IN OUT writes OUT
            return False
        if name == "ls":  # a folder of the run, never the project or a walk down the tree (-R is not in the table)
            return all(in_roots(f, strict=False) for f in files or ["."])  # no operand: the folder it runs in
        return all(f == "-" or in_roots(f) for f in files)
    if name in ("tr", "echo"):  # stdin to stdout, whatever its sets say; echo prints its words
        return True
    if name in ("true", ":"):  # `|| true`: with an argument it is no longer the no-op explorers write
        return not rest
    if name == "jq":
        return _jq_read_only(rest, in_roots)
    if name == "date":  # the time, in a format: -f, -r and -s read a file or set the clock
        return all(a in ("-u", "--utc", "--universal") or a.startswith("+") for a in rest)
    if name not in ("sed", "awk"):
        return False
    valued, flags = (("-e",), r"-[nEr]+") if name == "sed" else (("-F", "-v"), r"-F.+")
    code, files, k = [], [], 0  # the script: sed's -e value, else the first operand; the operands after it are files
    while k < len(rest):
        a = rest[k]
        if a in valued and k + 1 < len(rest):
            k += 1
            code += [rest[k]] if name == "sed" else []
        elif re.fullmatch(flags, a):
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
    if name == "sed":
        return bool(_SED_PRINT.fullmatch(code[0]) or _SED_SUBST.fullmatch(code[0]))
    return (  # awk: `$1` and `$NF` are fields, no other `$`
        not re.search(r"\$(?!\d|NF\b)", code[0]) and not AWK_WRITES.search(code[0]) and not _AWK_READS.search(code[0])
    )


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
            words.append(a)
    return not (words and _JQ_READS.search(words[0])) and all(map(in_roots, words[1:]))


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
    return all(
        f in snaps
        or (
            "$" not in f
            and not guard_paths.GLOB_RE.search(f)
            and any(guard_paths.real(f, cwd).startswith(b + os.sep) for b in roots)
        )
        for f in files
    )
