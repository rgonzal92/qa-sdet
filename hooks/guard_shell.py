"""Shell text as the guard reads it: quotes and substitutions normalised, heredocs and redirects split off, and
the program each segment runs."""

import os
import re
import shlex

import guard_paths

_PLUGIN_QAMEM_VAR_RE = re.compile(r"^\$\{?(?:CLAUDE_PLUGIN_ROOT|CLAUDE_SKILL_DIR)\}?(?:/\.\.)*/bin/qa-mem$")
_PY_SAFE_FLAG_RE = re.compile(r"-[ISsEOuBPqvbdix]+")
PUNCT, MAX_TEXT = ";&|()\n", 100_000
QUOTED_GT, QUOTED_LT = "\x01", "\x02"  # quoted '>' / '<' are data, not redirections
FD_DUP, SUBST = "\x03", "\x04"  # `2>&1` -> `2>` FD_DUP `1`: an fd, never a file; SUBST: a $(...), `...` or <(...)
# a quoted or escaped `;&|()` or newline is a word's text, not an operator (found in audit: `grep x f ';' qa-mem …` read
# as two commands was approved): normalize marks it, word() gives it back once tokens() has made the words
_PUNCT_MARKS = dict(zip(PUNCT, "\x05\x06\x07\x0e\x0f\x10"))
_PUNCT_BACK = str.maketrans({m: c for c, m in _PUNCT_MARKS.items()})


def word(tok):
    """A token of tokens() as the shell's word: its quoted or escaped operators given back."""
    return tok.translate(_PUNCT_BACK)


WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-D", "-r", "-t", "-T"},
    "nohup": set(),
    "command": set(),
    "exec": {"-a"},
    "builtin": set(),
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "nice": {"-n", "--adjustment"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "time": {"-o", "-f"},
    "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-L", "-n", "-P", "-d", "-E", "-s", "-a"},
    "npx": {"-p", "--package", "-c", "--call"},
    "setsid": set(),  # these run their arguments as a command too: setsid rm -f <db> is rm
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
    "doas": {"-u", "-C"},
    "chronic": set(),
    "unbuffer": set(),
    "busybox": set(),  # its first word is the applet it runs: busybox sh x.sh is sh x.sh
    # found in audit: `flock /tmp/l rm -rf <data>` was flock's; these run their arguments as a command too
    "flock": {"-w", "--wait", "--timeout", "-E", "--conflict-exit-code", "-c", "--command"},
    "taskset": set(),
    "chrt": {"-T", "--sched-runtime", "-P", "--sched-period", "-D", "--sched-deadline"},
    "prlimit": {"-p", "--pid"},
    "unshare": {"-S", "--setuid", "-G", "--setgid", "-R", "--root", "-w", "--wd", "--propagation", "--setgroups"}
    | {"--map-user", "--map-group", "--map-users", "--map-groups", "--monotonic", "--boottime"},
    "setpriv": {"--reuid", "--regid", "--ruid", "--rgid", "--euid", "--egid", "--groups", "--inh-caps"}
    | {"--ambient-caps", "--bounding-set", "--securebits", "--pdeathsig", "--selinux-label", "--apparmor-profile"},
    "strace": {"-o", "-e", "-p", "-s", "-u", "-E", "-a", "-b", "-I", "-O", "-P", "-S", "-X", "-U", "--output"},
    "toybox": set(),
}  # -> value options
LEADING = {"flock", "taskset", "chrt"}  # one word before the command: the lock file, the CPU mask, the priority
DIR_OPTS = {"env": ("C", "--chdir"), "unshare": ("w", "--wd")}  # the folder the command runs in
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "ash", "mksh", "csh", "tcsh", "rbash", "yash", "source", "."}
SHELL_KEYWORDS = set("if then elif else do while until ! { } fi done esac coproc".split())
HEREDOC_RE = re.compile(
    r"""(?<![<$(\d])<<(?!<)(-?)[ \t]*((?:[^\s<>;&|()'"\\]|\\.|'[^']*'|"[^"]*")+)"""
)  # <<'E"OF' ends at EOF
REDIR_OP_RE = re.compile(r"<<<?|<>|>>?|<")  # unquoted redirection operators (quoted ones are QUOTED_GT/LT)


# ---------- text pre-processing ----------
_QUOTED_MARKS = str.maketrans({">": QUOTED_GT, "<": QUOTED_LT})
_IN_QUOTES = {">": QUOTED_GT, "<": QUOTED_LT, **_PUNCT_MARKS}  # what a quote makes text: redirections and operators


def _backtick_end(cmd, k):
    """Index of the backtick closing the one at cmd[k] (the last character when unclosed); `\\`` closes nothing."""
    j = k + 1
    while j < len(cmd) and cmd[j] != "`":
        j += 2 if cmd[j] == "\\" else 1
    return min(j, len(cmd) - 1)


def normalize(cmd):
    """Drop '#' comments, unquoted newline -> ';', mark quoted '<' '>' and quoted or escaped operators (`';'`, `\\;`) as
    data, `2>&1` -> `2>` FD_DUP `1`, `&>f`/`>|f` -> `>f`.
    A '#' inside backticks or `$((…))` is no comment to the end of the line (bash ends one at the closing backtick and
    reads none in arithmetic): the text after it is left for the guard to read."""
    out, q, i, opened = [], None, 0, []  # opened: the closers of the backtick or `$((` the scan is inside
    while i < len(cmd):
        c, nxt = cmd[i], cmd[i + 1 : i + 2]
        if c == "\\" and nxt and q != "'":
            c, i = "\\" + _PUNCT_MARKS[nxt] if q is None and nxt in ";&|()" else cmd[i : i + 2], i + 1
        elif q == '"' and (
            c == "`" or cmd.startswith("$(", i)
        ):  # a substitution in double quotes has quotes of its own
            j = match_paren(cmd, i + 1) if c == "$" else _backtick_end(cmd, i)
            out.append(cmd[i : j + 1].translate(_QUOTED_MARKS))
            i = j + 1
            continue
        elif q or c in "'\"":
            c, q = _IN_QUOTES.get(c, c) if q else c, None if c == q else q or c
        elif c == "`" or (c == "$" and cmd.startswith("$((", i)) or (opened and cmd.startswith(opened[-1], i)):
            if opened and cmd.startswith(opened[-1], i):
                opened.pop()
            else:
                opened.append("`" if c == "`" else "))")
        elif (
            c == "#"
            and not opened
            and (i == 0 or cmd[i - 1] in " \t\n;&|(")
            and not (out and len(out[-1]) == 2 and out[-1][0] == "\\")
        ):
            end = cmd.find("\n", i)  # the comment runs to the end of the line
            i, c = (end if end >= 0 else len(cmd)) - 1, ""
        elif c == "\n":
            c = ";"
        elif c in "<>" and nxt == "&":
            c, i = c + FD_DUP, i + 1
        elif (c == ">" and nxt == "|") or (c == "&" and nxt == ">" and (i == 0 or cmd[i - 1] != "&")):
            c, i = (">", i + 1) if c == ">" else ("", i)
        out.append(c)
        i += 1
    return "".join(out)


def join_lines(cmd):
    """`cmd` with its line continuations joined as bash joins them: a backslash-newline outside single quotes and
    comments. After an escaped backslash (`\\\\`), or at the end of a comment, the next line is a command of its own."""
    out, q, i, start = [], None, 0, True
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            out.append("" if cmd[i + 1 : i + 2] == "\n" else cmd[i : i + 2])
            i, start = i + 2, False
            continue
        if q:
            q = None if c == q else q
        elif c in "'\"":
            q = c
        elif c == "#" and start:  # the comment runs to the end of the line, its backslash included
            end = cmd.find("\n", i)
            end = len(cmd) if end < 0 else end
            out.append(cmd[i:end])
            i = end
            continue
        start = q is None and c in " \t\n;&|("
        out.append(c)
        i += 1
    return "".join(out)


def ansi_c(cmd):
    """Whether `cmd` holds an unquoted `$'...'`: there `\\'` is a quote that ends nothing, so the words the guard
    reads past it are not the shell's."""
    q, i = None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            i += 2
            continue
        if q:
            q = None if c == q else q
        elif c == "$" and cmd[i + 1 : i + 2] == "'":
            return True
        elif c in "'\"":
            q = c
        i += 1
    return False


def param_hides(cmd):
    """Whether a `${...}` outside single quotes holds a space, a quote or an operator: there bash reads no comment and
    keeps its own quotes (`${x:- #}`, `"${x#'"'}"`), so the words the guard reads past it are not the shell's."""
    q, i = None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            i += 2
            continue
        if q == "'":
            q = None if c == "'" else q
        elif c == "$" and cmd[i + 1 : i + 2] == "{":
            end = cmd.find("}", i)
            if end < 0 or re.search(r"""[\s'"`\\;&|()<>]""", cmd[i + 2 : end]):
                return True
            i = end
        elif c in "'\"":
            q = None if c == q else q or c
        i += 1
    return False


# a ${…} that reads a variable's value as code: `${!x}` (names a variable by it), `${x@P}` (a prompt; any @ transform),
# a subscript or an offset naming a variable (`${a[i]}`, `${y:i}`: arithmetic). Not `${x:-a}`, `${a[@]}`, `${x:1:2}`
_EVAL_PARAM_RE = re.compile(r"^!|@[A-Za-z]$|\[[^]]*[A-Za-z_][^]]*\]|^#?\w+:(?![-=?+])[^}]*[A-Za-z_]")


def evaluates(cmd):
    """Whether an expansion outside single quotes reads a variable's value as code, where bash runs the `$(…)` it holds
    (`a[$(cmd)]` runs cmd): arithmetic naming a variable (`$((x))`, `$[x]`) or an _EVAL_PARAM_RE `${…}`. Found in audit:
    `$_` is the last word of the command before, so `playwright-cli -s=qa fill e1 '$(…)'; playwright-cli -s=qa fill e1
    ${_@P}` ran the command the guard read as quoted text."""
    q, i, budget = None, 0, 4 * len(cmd)  # the characters the scans for a closing `)` may read: past it, yes
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            i += 2
            continue
        if q == "'":
            q = None if c == "'" else q
        elif c == "$" and cmd.startswith(("$((", "$["), i):
            start, end = (i + 2, cmd.find("]", i)) if cmd[i + 1] == "[" else (i + 3, match_paren(cmd, i + 2))
            budget -= end - i
            if end < 0 or end >= len(cmd) or budget < 0:  # unclosed, or nested past reading
                return True
            if cmd[i + 1] == "(" and cmd[end + 1 : end + 2] != ")":
                i += 1  # `$((cmd) )`: a command substitution holding a subshell (substitutions() reads it so)
                continue
            if re.search(r"[A-Za-z_]", cmd[start:end]):
                return True
            i = end  # past it: no letter in it, so no ${…} either (one pass, however deep `$((` nests)
        elif c == "$" and cmd.startswith("${", i):
            end = cmd.find("}", i)
            if end < 0 or _EVAL_PARAM_RE.search(cmd[i + 2 : end]):
                return True
            i = end
        elif c in "'\"":
            q = None if c == q else q or c
        i += 1
    return False


BRACE_WORDS, BRACE_DEPTH = 64, 16  # past either no real command goes: the call is held as one that names a guarded area


def brace_scan(cmd):
    """([the words of `cmd` that may brace-expand], the deepest `{` nesting in one), in one pass. A word may when it
    holds an unquoted `{`, later an unquoted `,` or `..`, and after that an unquoted `}`: a shape bash could expand, read
    wider than bash reads it (`{x},y}` and `{a,${b}}` count). Quotes ('…', "…", $'…', whose `\'` ends nothing) and a
    backslash keep a character from counting; a $(…), `…`, ${…} or <(…) is part of the word around it, spaces included,
    and holds quotes of its own (`"$(echo "'")"`). Run it on the text normalize() leaves: a comment is gone."""
    if "{" not in cmd:  # the fast path: most calls hold no brace at all
        return [], 0
    found, deepest, depth, start = [], 0, 0, 0
    stack = [("", "")]  # (closer, the quote it was opened in) of each context the scan is in; q "": no quote
    q = ""
    opened, sep, hit, i, esc = False, False, False, 0, -1
    while i < len(cmd):
        c, two = cmd[i], cmd[i : i + 2]
        if c == "\\" and q != "'":  # the next character is text (in $'…' too)
            i, esc = i + 2, i + 1
            continue
        if q in ("'", "$'"):
            q = "" if c == "'" else q
        elif q == '"' and c == '"':
            q = ""
        elif two in ("$(", "${") or (not q and two in ("<(", ">(")):  # a context with quotes of its own
            stack.append((")" if two[1] == "(" else "}", q))
            q, i = "", i + 2
            continue
        elif c == "`":
            if stack[-1][0] == "`":
                q = stack.pop()[1]
            else:
                stack.append(("`", q))
                q = ""
        elif q == '"':
            pass
        elif c in "'\"":
            q = "$'" if c == "'" and cmd[i - 1 : i] == "$" and esc != i - 1 else c
        elif c == "(" and stack[-1][0] == ")":
            stack.append((")", ""))
        elif c == ")" and stack[-1][0] == ")":
            q = stack.pop()[1]
        elif c in " \t\n;&|<>" and len(stack) == 1:  # the word ends
            if hit:
                found.append(cmd[start:i].strip())
            opened = sep = hit = False
            depth, start = 0, i + 1
        elif c == "{":
            opened, depth = True, depth + 1
            deepest = max(deepest, depth)
        elif c == "}":
            if opened and sep:
                hit = True
            if stack[-1][0] == "}":
                q = stack.pop()[1]
            else:
                depth = max(depth - 1, 0)
        elif opened and (c == "," or two == ".."):
            sep = True
        i += 1
    if hit:
        found.append(cmd[start:].strip())
    return found, deepest


def fold_ansi_c(cmd):
    """cmd with each unquoted $'…' written as one single-quoted word, its escapes kept as written: there `\\'` is a quote
    that ends nothing, so the words read past it were not bash's (found in review: `echo $'\\'' ; rm -rf <data> ;
    echo \\'` hid the rm). Only where its words end matters here: their text is no path the guard resolves."""
    if "$'" not in cmd:
        return cmd
    out, q, i = [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            out.append(cmd[i : i + 2])
            i += 2
            continue
        if q:
            q = None if c == q else q
        elif c == "$" and cmd[i + 1 : i + 2] == "'":
            j = i + 2
            while j < len(cmd) and cmd[j] != "'":
                j += 2 if cmd[j] == "\\" else 1
            out.append(shlex.quote(cmd[i + 2 : j]))
            i = j + 1
            continue
        elif c in "'\"":
            q = c
        out.append(c)
        i += 1
    return "".join(out)


# a `<<` right after a digit, `$` or `(` (`0<<E`, `sha256<<E`, `$<<E`, `(<<E`): HEREDOC_RE skips it, bash may read a
# heredoc there; not the second `<` of `<<<` (quoted `<` are marked by normalize: none counts)
UNREAD_HEREDOC_RE = re.compile(r"(?<=[\d$(])<<(?!<)")


def brace_shape(word):
    """Whether a word as shlex gives it (its quotes gone) has a brace list's shape: a `{`, later a `,` or `..`, and
    after that a `}`. Wider than brace_scan: a quoted brace counts too."""
    k = word.find("{")
    seps = [j for j in (word.find(",", k), word.find("..", k)) if j >= 0] if k >= 0 else []
    return bool(seps) and word.find("}", min(seps)) >= 0


def match_paren(cmd, k):
    """Index of the ')' closing the '(' at cmd[k] (len(cmd) if unclosed); parens inside quotes close nothing."""
    depth, j, q = 0, k, None
    while j < len(cmd):
        c = cmd[j]
        if c == "\\" and q != "'":
            j += 1
        elif q == '"' and (
            c == "`" or cmd.startswith("$(", j)
        ):  # a substitution in double quotes has quotes of its own
            j = match_paren(cmd, j + 1) if c == "$" else _backtick_end(cmd, j)
        elif q or c in "'\"":
            q = None if c == q else q or c
        elif c in "()":
            depth += 1 if c == "(" else -1
            if depth == 0:
                return j
        j += 1
    return len(cmd)


def substitutions(cmd, heredoc=False):
    """(bodies of $(...), <(...), >(...) and `...`, cmd with each replaced by a placeholder word).
    Single-quoted text is literal (JS template literals in `eval '...'` stay put); inside double quotes
    substitutions still run, as in the shell. In a heredoc's text (`heredoc`) a quote is text: its $(…) runs."""
    bodies, out, i, dq = [], [], 0, False
    while i < len(cmd):
        c = cmd[i]
        if c in "'\"" and heredoc:
            out.append(c)
            i += 1
        elif c == "'" and not dq:  # literal up to the closing quote
            j = cmd.find("'", i + 1)
            j = len(cmd) - 1 if j == -1 else j
            out.append(cmd[i : j + 1])
            i = j + 1
        elif c == "\\" and i + 1 < len(cmd):
            out.append(cmd[i : i + 2])
            i += 2
        elif c == '"':
            dq = not dq
            out.append(c)
            i += 1
        elif c == "$" and cmd[i + 1 : i + 3] == "((":
            outer, inner = match_paren(cmd, i + 1), match_paren(cmd, i + 2)
            if inner + 1 == outer:  # `$((...))`: arithmetic, a number; nested $(...) in it still runs
                bodies += substitutions(cmd[i + 3 : inner])[0]
                out.append("ARITH")
            else:  # `$((cmd) )` is a command substitution holding a subshell
                bodies.append(cmd[i + 2 : outer])
                out.append(SUBST)
            i = outer + 1
        elif c in "$<>" and cmd[i + 1 : i + 2] == "(":
            j = match_paren(cmd, i + 1)
            bodies.append(cmd[i + 2 : j])
            out.append(SUBST)
            i = j + 1
        elif c == "`":
            j = cmd.find("`", i + 1)
            if j == -1:
                out.append(cmd[i:])
                break
            bodies.append(cmd[i + 1 : j])
            out.append(SUBST)
            i = j + 1
        else:
            out.append(c)
            i += 1
    return bodies, "".join(out)


ARITH_OPEN_RE, CLOSER = (
    re.compile(r"\$(?:\(\(|\[|\{)"),
    {"$((": "))", "$[": "]", "${": "}"},
)  # `<<` in them is no heredoc


def heredoc_end(word):
    return re.sub(r"""\\(.)|['"]""", lambda m: m.group(1) or "", word)


def split_heredocs(cmd):
    """(command text without heredoc bodies, [heredoc bodies], [the bodies whose delimiter is unquoted: bash runs their
    $(…) and `…`]). A `<<EOF` inside quotes is text, not a heredoc; quote state carries across lines, like the shell."""
    out, docs, live, pending, q, cont = [], [], [], [], None, False
    for line in cmd.split("\n"):
        if pending and not cont:  # a line continued by a backslash is still the command's: the text starts after it
            strip_tabs, end, body, expands = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == end:
                docs.append("\n".join(body))
                live += [docs[-1]] if expands else []
                pending.pop(0)
            else:
                body.append(line)
            continue
        out.append(line)
        i, cont, opened = 0, False, []  # opened: the closers of the `$((`, `$[` and `${` the scan is inside
        escaped = -1  # the index of the last character a backslash made text
        while i < len(line):
            c = line[i]
            if not q and c == "$" and (m := ARITH_OPEN_RE.match(line, i)):
                opened.append(CLOSER[m.group(0)])
                i = m.end()
                continue
            if not q and opened and line.startswith(opened[-1], i):
                i += len(opened.pop())
                continue
            if q:
                if c == "\\" and q == '"':
                    i, cont = i + 2, i + 1 == len(line)
                    continue
                if c == q:
                    q = None
            elif c in "'\"":
                q = c
            elif c == "\\":
                i, cont, escaped = i + 2, i + 1 == len(line), i + 1
                continue
            elif c == "#" and (i == 0 or (line[i - 1] in " \t;&|(" and escaped != i - 1)):
                break  # comment to end of line (not after an escaped space: `a\ #b` is one word; `\\ #b` is a comment)
            elif (
                line.startswith("<<", i) and not opened and (m := HEREDOC_RE.match(line, i))
            ):  # in `$((x<<EOF))` a shift
                expands = not re.search(r"""['"\\]""", m.group(2))
                if line[m.end() :] != "\\":  # `<<E\` and `X` on the next line: bash's delimiter is EX; the guard reads
                    pending.append((m.group(1) == "-", heredoc_end(m.group(2)), [], expands))  # its lines as commands
                i = m.end()
                continue
            i += 1
    rest = [("\n".join(body), expands) for _, _, body, expands in pending]  # unterminated: bash reads to EOF
    return "\n".join(out), docs + [b for b, _ in rest], live + [b for b, x in rest if x]


def tokens(cmd):
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=PUNCT)
    lex.whitespace_split, lex.commenters = True, ""
    return list(lex)


def split_redirects(seg):
    """(words, output targets, input targets, here-string texts, heredoc count). Fd duplications aren't files."""
    words, outs, ins, here, docs, i = [], [], [], [], 0, 0
    while i < len(seg):
        tok, i = seg[i], i + 1
        ops = list(REDIR_OP_RE.finditer(tok))
        if not ops:
            words.append(tok)
            continue
        lead = tok[: ops[0].start()]
        if lead and not lead.isdigit():  # `2>f` is an fd, `x>f` / `y=>f` keeps the word before `>`
            words.append(lead)
        for idx, m in enumerate(ops):
            kind = m.group(0)
            target = tok[m.end() : ops[idx + 1].start() if idx + 1 < len(ops) else len(tok)]
            if target in ("", FD_DUP) and idx + 1 == len(ops) and i < len(seg):  # `> f`, and `>& f` as bash reads it
                target, i = target + seg[i], i + 1
            if kind == "<<":
                docs += 1
            elif kind == "<<<":
                here.append(unmark(target))
            elif target and not (target[:1] == FD_DUP and re.fullmatch(r"\d+-?|-", target[1:])):
                target = target.removeprefix(FD_DUP)  # `>&file` writes stdout and stderr to a file, not to an fd
                if kind == "<>":  # `<>file` opens it read-write
                    outs.append(target)
                    ins.append(target)
                else:
                    (ins if kind == "<" else outs).append(target)
    return words, outs, ins, here, docs


def unmark(text):
    """A quoted string a shell runs again (bash -c, eval): its '<' '>' are redirections there, its `;` operators."""
    return word(text.replace(QUOTED_GT, ">").replace(QUOTED_LT, "<"))


# ---------- programs ----------
def prog_name(tok):
    """basename without `@version`; `@playwright/cli` runs playwright-cli."""
    return (
        "playwright-cli"
        if tok.startswith("@playwright/cli")
        else re.sub(r"@[^/]*$", "", os.path.basename(tok)).removesuffix(".js")
    )


def short_value(tok, letters):
    """(letter, its value) for the first of `letters` in a cluster of short options, which takes the rest of the
    cluster as its value, or the next word when nothing follows it (`-iu X`: ("u", ""); `-iCdir`: ("C", "dir"));
    None when the cluster holds none of them, or for a long option."""
    if tok.startswith("--"):
        return None
    k = next((k for k, c in enumerate(tok[1:], 1) if c in letters), None)
    return None if k is None else (tok[k], tok[k + 1 :])


def command_word(words):
    """(index of the real program or None, wrappers seen, lookup only (`command -v`), env -C folder)."""
    i, wrappers, env_dir, duration, lookup, lead = 0, [], None, False, False, False
    while i < len(words):
        tok, w = words[i], wrappers[-1] if wrappers else None
        if re.match(r"[A-Za-z_]\w*\+?=", tok) or (tok in SHELL_KEYWORDS and not w):
            i += 1
        elif tok == "function" and not w:  # `function name { body`
            i += 2
        elif w and tok.startswith("-"):
            if w == "command" and re.fullmatch(r"-p*[vV]p*", tok):
                lookup = True
            short = short_value(tok, {o[1] for o in WRAPPERS[w] if len(o) == 2})  # `env -iu X`, `sudo -nu root`
            if w in DIR_OPTS:
                letter, long = DIR_OPTS[w]
                d = (
                    words[i + 1]
                    if (tok == long or short == (letter, "")) and i + 1 < len(words)
                    else tok.split("=", 1)[1]
                    if tok.startswith(long + "=")
                    else short[1]
                    if short and short[0] == letter
                    else None
                )
                if d is not None:  # `env -C a env -C b`: the second runs in a/b
                    env_dir = d if not env_dir or d.startswith(("/", "~")) else os.path.join(env_dir, d)
            i += 2 if tok in WRAPPERS[w] or (short and not short[1]) else 1
        elif duration and re.fullmatch(r"[\d.]+[smhd]?", tok):
            i, duration = i + 1, False
        elif lead:
            i, lead = i + 1, False
        elif prog_name(tok) in WRAPPERS:
            wrappers.append(prog_name(tok))
            i, duration, lead = i + 1, wrappers[-1] == "timeout", wrappers[-1] in LEADING
        else:
            break
    return (i if i < len(words) else None), wrappers, lookup, env_dir


def qamem_args(name, rest, cwds=None, allow_var=True, word=None):
    """The arguments after qa-mem when this command runs it (bare qa-mem, or python3 [-I…] <plugin>/bin/qa-mem), else None.
    word: the program as written, when a path to the plugin's bin/qa-mem by another name (a link) counts too."""
    if name == "qa-mem" or (
        word
        and "/" in word
        and any(guard_paths.real(word, c) == guard_paths.PLUGIN_QA_MEM for c in (cwds or (os.getcwd(),)))
    ):
        return rest
    if not re.fullmatch(r"python[\d.]*", name):
        return None
    k = 0
    while k < len(rest) and _PY_SAFE_FLAG_RE.fullmatch(rest[k]):
        k += 1
    if k >= len(rest):
        return None
    script = rest[k]
    if any(guard_paths.real(script, c) == guard_paths.PLUGIN_QA_MEM for c in (cwds or (os.getcwd(),))) or (
        allow_var and _PLUGIN_QAMEM_VAR_RE.fullmatch(script) and "$" in guard_paths.expand(script)
    ):
        return rest[k + 1 :]
    return None


def dynamic(w):
    """A word the shell computes: an unset $VAR, ${V:-x}, $(...), `...`."""
    return SUBST in w or "$" in os.path.expandvars(w)


def computed_word(w):
    """A program name, verb or subcommand the shell computes: any `$` or substitution in it. Not dynamic(): a variable the
    hook's own environment sets is the call's to set too (found in audit: bash's `$_` is the last word of the command
    before, so `playwright-cli -s=qa fill e1 cookie-list; playwright-cli -s=qa $_` ran cookie-list)."""
    return SUBST in w or "$" in w


LIVE = "\x05"  # live_words' mark of an expansion the shell makes, in front of it
# zsh reads `$~x`, `$=x`, `$^x` and `$+x` as $x (globbed, split, ...); bash leaves them text: counted live either way
_LIVE_PARAM_RE = re.compile(r"\$[~=^+]*(?:\{[^}]*\}?|[A-Za-z_]\w*|[@*#?!$0-9-])")
_LIVE_ANY_RE = re.compile(r"[$`]|[<>]\(")


def live_words(text):
    """The words of text, as tokens() and split_redirects() give them, that the shell changes with an expansion: `$@`,
    `$*`, `$1`, `$!`, `$name`, `${…}` (zsh's `$~name` too), `$(…)`, `…` and `$((…))` or `$[…]` (arithmetic), bare or
    in "…", a bare `<(…)` or `>(…)`, and `$"…"` (bash's locale string, which the guard reads as `$…`); never in '…' or
    after a backslash, where the `$` is text. `$/` and a `$` at the end are text too. Run it on the text normalize()
    leaves (comments gone, lines joined, heredocs split off): a quote in a comment or a heredoc's text quotes nothing."""
    if not _LIVE_ANY_RE.search(text):
        return set()
    out, q, i = [], None, 0
    while i < len(text):
        c, nxt = text[i], text[i + 1 : i + 2]
        if q == "'":
            q = None if c == "'" else q
        elif c == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        elif c == "`" or (c == "$" and nxt in ("(", "[")) or (q is None and c in "<>" and nxt == "("):
            # a substitution or arithmetic, its own quotes inside: its text is checked as a command of its own
            j = _backtick_end(text, i) if c == "`" else match_paren(text, i + 1) if nxt == "(" else text.find("]", i)
            j = len(text) - 1 if j < 0 else j
            out.append(LIVE + text[i : j + 1])
            i = j + 1
            continue
        elif c == "$" and nxt == '"' and q is None:
            out.append(LIVE + c)
            i += 1
            continue
        elif c == "$" and (m := _LIVE_PARAM_RE.match(text, i)):
            out.append(LIVE + m.group())
            i = m.end()
            continue
        elif c == '"':
            q = None if q == '"' else '"'
        elif c == "'" and q is None:
            q = "'"
        out.append(c)
        i += 1
    try:
        toks = tokens(substitutions("".join(out))[1])
    except ValueError:  # an unclosed quote: the call is refused when it names a guarded tool (_check)
        return set()
    return {word(w.replace(LIVE, "")) for t in toks if LIVE in t for w in (t, *REDIR_OP_RE.split(t))}


def opt_values(rest, *opts):
    """Values of these options, given as `--opt value` or `--opt=value` ("" when the value is missing)."""
    return [
        a.split("=", 1)[1] if "=" in a else (rest[k + 1 : k + 2] or [""])[0]
        for k, a in enumerate(rest)
        if a.split("=", 1)[0] in opts
    ]


def how_run(name, rest):
    """("c", text) for `sh -c`; ("code", None) inline, a module or awk's program; ("file", path); ("stdin", None)."""
    if name in ("source", "."):
        return ("file", rest[0]) if rest else (None, None)  # `.)` in a case pattern runs nothing
    shell, awk, c_text = name in SHELLS, "awk" in name, False
    for k, a in enumerate(rest):
        if k and rest[k - 1] in (("-o", "+o", "-O", "+O") if shell else ("-v", "-F", "-W", "-X")):
            continue  # an option's value
        if shell and re.fullmatch(r"-[a-zA-Z]*", a) and "c" in a:  # not -[a-zA-Z]*c[a-zA-Z]*: quadratic backtracking
            c_text = True  # the text is the first word after the options: `bash -c -x -- 'cmd'`
            continue
        if c_text:
            if a in ("--", "-"):
                return ("c", rest[k + 1]) if k + 1 < len(rest) else (None, None)
            if not a.startswith(("-", "+")):
                return "c", a
            continue
        if awk and a == "-f":
            return "file", (rest[k + 1 :] or [""])[0]
        if a in ("-", "/dev/stdin") or (shell and a == "-s"):
            return "stdin", None
        if not shell and (
            a in ("--version", "-V", "--help", "-h")
            or (not awk and re.fullmatch(r"-[A-Za-z]*[cemEpr]|--eval|--print", a))
        ):
            return "code", None
        if not a.startswith(("-", "+")):
            return ("code", None) if awk else ("file", a)
    return ("code", None) if awk else ("stdin", None)
