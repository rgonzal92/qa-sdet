"""The guard's playwright-cli rules: where the browser goes (R2), the session secrets it keeps (R3), fault injection and
page writes (R6), the files it reads and writes, and the presses the user is asked about (a Delete or Remove control,
the mouse button, a run-cases step on one). The words it gets are the shell's, quotes already gone."""

import json
import os
import re

import guard_paths

PW_VALUE_OPTS = set(
    "-s --session --browser --config --device --profile --idle-timeout --filename --depth --domain --path "
    "--host --port --isolated-context --user-data-dir --type --filter --data --size --fps "
    "--status --body --content-type --header --remove-header --position --duration "
    "--modifiers --regex --max-results --frame --params --expires --sameSite --description --style "
    "--highlight-style --point-style --title-style --skills --cdp --endpoint --extension".split()
)  # every option playwright-cli 0.1.24 gives the next word (minimist: all but help.json's booleanOptions and its own
# all/g/help/json/raw/version), so else a value passes as the verb or the target (`click --modifiers Shift e15`).
# `--cursor` is a boolean there: the word after it is no value (`video-start --cursor <file>`)
NAV_VERBS, FAULT_VERBS = {"goto", "open", "tab-new"}, {"route", "network-state-set"}
PW_SOURCE_OPTS = ("--config", "--extension", "--cdp", "--endpoint")  # a config file or someone else's browser
_SECRET_HINT = "it prints session secrets; use requests / response-body, or one header: --raw eval \"fetch(url).then(r => r.headers.get('n'))\""  # noqa: S105 - a pattern of secret names, not a secret
PW_DENY = {
    "attach": "attach connects to an unverified browser",
    "run-code": "run-code runs Node with the page object and can reach the host; use eval (page sandbox)",
    "delete-data": "it deletes the browser profile and with it the QA sign-in; to sign out for good see the user guide's Privacy section (docs/GUIDE.md)",
    "tracing-start": "a trace records every request with its headers and cookies into a file; use requests / response-body",
    "state-save": "it writes the session's cookies to a file; the login lives in the main profile (qa-mem browser-open)",
    "install": "it writes a workspace config that picks the browser (.playwright/cli.config.json) or skills into .claude; "
    "run it yourself (`! playwright-cli install`), or install a browser yourself (`! playwright-cli install-browser <name>`)",
    **dict.fromkeys(
        (
            "cookie-list cookie-get localstorage-list localstorage-get sessionstorage-list sessionstorage-get "
            "request request-headers response-headers"
        ).split(),
        _SECRET_HINT,
    ),
}  # response: Set-Cookie
# denied to the explorer only (pages steer it); the user's own session may still run these
PW_DENY_EXPLORER = {
    "webmcp-call": "webmcp-call runs a tool the page registered; untrusted page text must not act in the QA session",
    "cookie-clear": "cookie-clear would sign the QA browser out; the login lives in the main profile (qa-mem browser-open)",
    "cookie-delete": "cookie-delete would sign the QA browser out; the login lives in the main profile (qa-mem browser-open)",
    "cookie-set": "cookie-set could sign the QA browser out or swap its session; the login lives in the main profile (qa-mem browser-open)",
    "localstorage-clear": "localstorage-clear could sign the QA browser out (an app may keep its sign-in there)",
    "sessionstorage-clear": "sessionstorage-clear could sign the QA browser out (an app may keep its sign-in there)",
    "localstorage-delete": "localstorage-delete could sign the QA browser out (an app may keep its sign-in there)",
    "sessionstorage-delete": "sessionstorage-delete could sign the QA browser out (an app may keep its sign-in there)",
    "state-load": "state-load replaces the QA session's cookies and storage with a file's",
    "install-browser": "install-browser downloads a browser from Playwright's servers; installing one is the user's call",
}
UPLOAD_REASON = (
    "an upload of a secret (key, .env, credentials, qa-sdet data or config) or a glob; upload a test file, by name"
)
OPEN_REASON = (
    "playwright-cli open starts a new browser without the QA sign-in and drops the request and console history "
    "qa-mem finish saves; navigate with goto <full URL> (qa-mem browser-open starts the run's browser)"
)
STEPS_REASON = (
    "qa-mem run-cases: --steps is one JSON object written out in '…', {\"TC-1\": [step, ...]}: each step a "
    'playwright-cli argument list or a {"check": "<locator>", "read": ...} object, with no $ in it (write a $ in a '
    "value as the JSON escape \\u0024)"
)
LOCATORS_CLICK = (
    "a locators run saves nothing and deletes nothing: no click or drag on a control named Delete or Remove"
)


# ---------- playwright-cli's words, as it parses them ----------
def opt_values(rest, *opts):
    """Values of these options, given as `--opt value` or `--opt=value` ("" when the value is missing)."""
    return [
        a.split("=", 1)[1] if "=" in a else (rest[k + 1 : k + 2] or [""])[0]
        for k, a in enumerate(rest)
        if a.split("=", 1)[0] in opts
    ]


_PW_CLUSTER_RE = re.compile(r"-[A-Za-z]+")  # short options with nothing glued on (`-s=qa` and `-s1` hold their value)
_PW_OPTION_RE = re.compile(r"--.|-[A-Za-z]")  # minimist: an option word; `-/x`, `-1` and `-` are arguments
_PW_NOT_VALUE_RE = re.compile(r"--?[^-]")  # minimist gives no option a word that starts so: `--x`, `-x`, `-1`


def pw_takes_value(a):
    """Whether playwright-cli gives option word `a` the next word as its value: a value option, or a cluster of letters
    whose last letter is no flag (minimist: `-ss qa` is the session qa; of the letters only `g` is a flag). `-h` is
    read as a flag too: given a word or not, it makes the CLI print help, so the words after it are checked as a call."""
    return a in PW_VALUE_OPTS or (_PW_CLUSTER_RE.fullmatch(a) is not None and a[-1] not in "gh")


def pw_help(rest):
    """True when playwright-cli would only print help: -h/--help before `--`, not an option's value, not `--help false`."""
    skip = False
    for k, a in enumerate(rest):
        if a == "--":
            return False
        if not skip and a in ("--help", "-h") and rest[k + 1 : k + 2] != ["false"]:
            return True
        skip = not skip and pw_takes_value(a)
    return False


def _pw_positions(rest):
    """The indexes in rest of playwright-cli's positional words (the verb first), as it parses them."""
    out, skip, flag, end, short = [], False, False, False, False
    for k, a in enumerate(rest):
        if end:
            out.append(k)
        elif a == "--":
            end = True
        elif skip and not _PW_NOT_VALUE_RE.match(a) and (a or not short):
            skip = flag = False  # `--session --raw x`: --raw is an option, no value; `-1`, `-/x`: arguments; `-s ''`
        elif _PW_OPTION_RE.match(a):
            skip, short = pw_takes_value(a), _PW_CLUSTER_RE.fullmatch(a) is not None  # a cluster takes no ''
            flag = short or (a.startswith("--") and "=" not in a and not a.startswith("--no-"))  # reads true/false
        else:
            out += [] if flag and a in ("true", "false") else [k]  # the CLI reads `--raw true` as the option's value
            skip = flag = False
    first = rest[out[0]] if out else ""
    return out[1:] if os.path.basename(first) == "playwright-cli" or first.startswith("@playwright/cli") else out


def pw_args(rest):
    """playwright-cli's positional words (the verb first), as it parses them."""
    return [rest[k] for k in _pw_positions(rest)]


def pw_lead(rest):
    """The indexes of the words up to playwright-cli's verb and the verb itself (all of them when it has none): the
    shell must hand these over as written, a word it builds moves the verb (`--session$x qa cookie-list`)."""
    at = _pw_positions(rest)
    return range(at[0] + 1 if at else len(rest))


def pw_profile_values(rest):
    return opt_values(rest, "--profile", "--user-data-dir")


def pw_written(rest):
    """The files a playwright-cli command writes (not the ones upload, drop or state-load read)."""
    args = pw_args(rest)
    return opt_values(rest, "--filename") + (args[1:] if (args or [""])[0] in ("video-start", "pdf") else [])


# ---------- page JS: eval, and a mocked response's body ----------
EVAL_FETCH_RE = re.compile(r"\bfetch\b")  # any use: `window['fetch'](`, `fetch.call(`, `f = fetch` call it too
EVAL_METHOD_RE = re.compile(
    r"(?i)\bmethod[^\w=!]*[:=](?!=)\s*['\"`]\s*(post|put|patch|delete)\b"
)  # {method: 'POST'}, "method" : `put`, o.method = 'Patch'; not a comparison (f.method === 'post')
EVAL_WRITE_RE = re.compile(r"\bXMLHttpRequest\b|\bsendBeacon\b")  # a method built at run time is not seen
EVAL_WRITE_REASON = (
    "playwright-cli eval sending a write (fetch with POST/PUT/PATCH/DELETE, XMLHttpRequest, sendBeacon) blocked: "
    "qa-mem api-probe is the way to send one (with --api-writes, on qa-sdet- records); GET fetches and UI form submits are fine"
)
SECRET_JS = re.compile(
    r"[dD]ocument\s*(\.\s*cookie|\[\s*['\"`]cookie)|cookieStore|"  # also el.ownerDocument.cookie
    r"\.\s*cookie\b(?![-\w'\"`])|['\"`]cookie['\"`]|[{,]\s*cookie\s*(?:[,}:]|=(?!=))|"  # d.cookie, Reflect.get(d,'cookie'), ({cookie}) =>
    r"(local|session)Storage\s*(\.\s*getItem\b|\[)|\.\.\.\s*(local|session)Storage|"
    r"(JSON\.stringify|Object\.(values|entries|assign|fromEntries))\s*\(\s*(local|session)Storage"
)
_JS_MEMBER = r"['\"`]?\]?(?:\??\.|(?:\?\.)?\[['\"`])"  # .m, ?.m, ['m'], after x or ['x']
EVAL_RESET_JS = re.compile(  # pattern-based: a name built at run time (window['local' + 'Storage']) is not seen
    rf"(?:(?:local|session)Storage{_JS_MEMBER}(?:clear|removeItem)|indexedDB{_JS_MEMBER}deleteDatabase"
    rf"|caches{_JS_MEMBER}delete|cookieStore{_JS_MEMBER}(?:delete|set))\b"
    r"|(?:\.cookie|\[['\"`]cookie['\"`]\])\+?=(?!=)"  # document.cookie = / += (not ==)
)  # matched in the JS with its whitespace taken out (`localStorage .clear ()`): no `\s*` to backtrack over
EVAL_RESET_REASON = (
    "playwright-cli eval clearing web storage, cookies, IndexedDB or caches blocked for the explorer: it could sign "
    "the QA browser out (an app may keep its sign-in there); setItem and reads of key names are fine"
)
_JS_ESCAPE_RE = re.compile(
    r"\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([0-3][0-7]{0,2}|[4-7][0-7]?)|(.))", re.S
)  # the 4th: a legacy octal escape, which a sloppy-mode string still reads (`'\143'` is 'c')
_CSS_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\n]?")  # `#\64 elete` as querySelector reads it
_JS_COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*|<!--[^\n]*|^[ \t]*-->[^\n]*", re.S | re.M)  # a script's <!-- too
URL_RE = re.compile(r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}://[^\s'\"`)]+", re.I)
# '//host:port/path' in JS, or in markup it writes as a bare attribute (`<img src=//host>`, `srcset="a 1x, //host"`)
SCHEMELESS_URL_RE = re.compile(r"[\"'`(=,]\s*//([a-z0-9][a-z0-9.-]*)(:\d+)?", re.I)


def _char(hexa):
    n = int(hexa, 16)
    return chr(n) if n <= 0x10FFFF else " "


def css_unescape(text):
    """text with each CSS escape (`#\\64 elete`) the character a selector reads in it."""
    return _CSS_ESCAPE_RE.sub(lambda m: _char(m.group(1)), text)


def js_unescape(code):
    """The text JS reads in code's escapes: `\\x69`, `\\u0069`, `\\u{69}` and the octal `\\151` are the character, `\\n`
    and the other control escapes a space, any other escaped character itself; then a CSS escape left in a selector
    (`'#\\\\64 elete'`) its character. The press, the name, the URL and the eval read, reset and write checks read it."""
    one = lambda m: (
        _char(h)
        if (h := m.group(1) or m.group(2) or m.group(3))
        else (chr(n) if (n := int(m.group(4), 8)) >= 32 else " ")
        if m.group(4)
        else " "
        if m.group(5) in "nrtbfv\n"
        else m.group(5)
    )
    return css_unescape(_JS_ESCAPE_RE.sub(one, code))


def js_strip_comments(code):
    """code with each JS comment a space, as JS reads it (`document./**/cookie` is document.cookie). Strings are not
    told apart: a `//` in a URL drops the rest of its line, which only takes text out of this extra reading."""
    return _JS_COMMENT_RE.sub(" ", code)


def js_urls(text):
    """The full URLs and `//host` references in page JS or arguments, its JS escapes read (`https:\\/\\/host`)."""
    text = js_unescape(text)
    hosts = [  # not XPath //td: no XPath name has a digit first, a dot or a port
        h + port
        for h, port in SCHEMELESS_URL_RE.findall(text)
        if "." in h or h.lower() == "localhost" or h[0].isdigit() or port
    ]
    return URL_RE.findall(text) + ["http://" + h for h in hosts]  # NOSONAR - a scheme only to parse a bare host


_KEY_READ_RE = re.compile(r"(Object\.keys\(\s*(window\.)?|\bin\s+(window\.)?|typeof\s+(window\.)?)$")
_QUOTE_END_RE = re.compile(r"['\"`]$")
_TEXT_SEARCH_END_RE = re.compile(
    r"(\.(includes|indexOf|lastIndexOf|startsWith|endsWith|match|search|split)\s*\(|[!=]==?)\s*$"
)


def storage_value_read(js):
    """Any use of localStorage/sessionStorage except key names, .length and writes: returning the Storage object prints
    every value, and `localStorage.token` reads one. Of indexedDB, where auth libraries keep tokens, only `databases()`
    (the names) is no read."""
    for m in re.finditer(r"\b((local|session)Storage|indexedDB)\b", js):
        # at most 200 characters back (pos/endpos keep \b honest at the window's edge): long evals stay linear
        lo, after = max(0, m.start() - 200), js[m.end() : m.end() + 200]
        if _KEY_READ_RE.search(js, lo, m.start()) and not re.match(r"\s*(\?\.|\.|\[)", after):
            continue  # key names / existence checks; not `'x' in localStorage.token`
        if re.match(
            r"\s*\??\.\s*databases\b"
            if m.group(1) == "indexedDB"
            else r"\s*\.\s*(length|key|clear|setItem|removeItem)\b",
            after,
        ):
            continue
        if (
            _QUOTE_END_RE.search(js, lo, m.start())
            and re.match(r"['\"`]", after)
            and _TEXT_SEARCH_END_RE.search(js, max(0, m.start() - 41), m.start() - 1)
        ):
            continue  # the word searched for in text, e.g. innerText.includes('localStorage')
        return True
    return False


def secret_js(js):
    """Page JS that reads cookie or web-storage values. A length (`document.cookie.length`) or the word searched for
    in page text (`body.innerText.includes('cookie')`, `x === 'cookie'`) reads no value."""
    if re.search(r"(?<![\w$.])with\s*\(", js) and re.search(r"(?<![\w$])cookie\b", js):
        return True  # `with (document) cookie` reads it without naming document.cookie
    for m in SECRET_JS.finditer(js):
        if "ookie" in m.group(0) and re.match(r"\s*\.\s*length\b", js[m.end() : m.end() + 40]):
            continue
        if re.fullmatch(r"['\"`]cookie['\"`]", m.group(0)) and _TEXT_SEARCH_END_RE.search(
            js[max(0, m.start() - 40) : m.start()]
        ):
            continue
        return True
    return storage_value_read(js)


def eval_rule(js, explorer):
    """Deny reason for page JS (R3, R6): the explorer clearing storage or cookies, any role reading their values or
    sending a write itself; else None. Read as written, with its JS escapes read, and its comments out too."""
    codes = (js, js_unescape(js), js_unescape(js_strip_comments(js)))
    if explorer and any(EVAL_RESET_JS.search(re.sub(r"\s+", "", c)) for c in codes):
        return EVAL_RESET_REASON
    if any(map(secret_js, codes)):
        return "playwright-cli eval reading cookie or web storage values blocked; read key names: Object.keys(localStorage)"
    if any(EVAL_WRITE_RE.search(c) or (EVAL_FETCH_RE.search(c) and EVAL_METHOD_RE.search(c)) for c in codes):
        return EVAL_WRITE_REASON
    return None


# ---------- one playwright-cli call ----------
def check_pw(rest, explorer, marker, cwds, outs):
    """R2, R3, R6 for one playwright-cli command (`marker`: the live run's); the files it reads and writes go to outs."""
    if pw_help(rest):
        return None  # help text only
    args = pw_args(rest)
    verb, hosts = (args or [""])[0], guard_paths.allowed_hosts()
    if opt := next((o for o in PW_SOURCE_OPTS if any(a.split("=", 1)[0] == o for a in rest)), None):
        return f"playwright-cli {opt} picks another browser, profile or config file; open the browser with qa-mem browser-open [<url>]"
    if verb in PW_DENY:
        return f"playwright-cli {verb} blocked: {PW_DENY[verb]}"
    if verb in PW_DENY_EXPLORER and explorer:
        return f"playwright-cli {verb} blocked for the explorer: {PW_DENY_EXPLORER[verb]}"
    if verb == "open" and explorer and not pw_profile_values(rest):
        return OPEN_REASON
    if verb == "show" and any(
        h.strip("[]").lower() not in ("localhost", "127.0.0.1", "::1") for h in opt_values(rest, "--host")
    ):
        return "playwright-cli show --host would expose the logged-in QA browser to the network; keep it on localhost"
    # the page JS the call hands the browser: an eval's, or a mocked response's (a goto renders a route's --body on the
    # QA host, its script running with the session, and a --header such as Location sends the browser on)
    js = (
        " ".join(rest)
        if verb == "eval"
        else " ".join(opt_values(rest, "--body", "--header"))
        if verb == "route"
        else ""
    )
    if js and (r := eval_rule(js, explorer)):
        return r if verb == "eval" else f"playwright-cli route --body/--header is page JS the browser runs: {r}"
    if any(
        verb != "open"
        or not v
        or "$" in guard_paths.expand(v)  # a variable the hook cannot resolve: not spelled out
        or any(guard_paths.real(v, c) not in guard_paths.main_profile() for c in cwds)
        for v in pw_profile_values(rest)
    ):
        return "playwright-cli --profile/--user-data-dir: only `open` with the qa-sdet main profile, spelled out (qa-mem browser-open)"
    sent = args[1:] + opt_values(rest, "--path") if verb in ("upload", "drop") else []
    if any(guard_paths.GLOB_RE.search(f) for f in sent) or any(  # a folder sends every file below it
        guard_paths.is_secret_path(p) or guard_paths.holds_secrets(p) for p in guard_paths.paths(sent, cwds)
    ):
        return UPLOAD_REASON
    files = opt_values(rest, "--filename", "--path") + (
        args[1:] if verb in ("video-start", "upload", "drop", "state-load", "pdf") else []
    )
    outs += [  # the plugin's own upload fixtures are read, never written: R8 may approve them
        f
        for f in files
        if not (f in sent and all(guard_paths.under(guard_paths.real(f, c), guard_paths.UPLOAD_FIXTURES) for c in cwds))
    ]
    if bad := next((t for t in args[1:] if verb in NAV_VERBS and not guard_paths.host_ok(t, hosts)), None):
        return f"playwright-cli {verb} to non-allowlisted host: {bad} (allowed: {sorted(hosts)})"
    if bad := next(  # a route's pattern sends nothing anywhere: only what it serves is read
        (u for u in js_urls(" ".join(rest) if verb in NAV_VERBS else js) if not guard_paths.host_ok(u, hosts)), None
    ):
        return f"playwright-cli {verb} references non-allowlisted URL: {bad}"
    if verb in FAULT_VERBS and not (marker and marker.get("faults") is True):
        return f"playwright-cli {verb} is fault injection; rerun the skill with --faults to allow it"
    return None


# ---------- presses the user is asked about ----------
RISKY_CLICK = {"delete", "remove"}  # a control's name holds one of them, as a word
# the words of a name or an id: zone-remove-button, btn_delete, deleteButton, DELETE_ROW ("Removed" is another word)
_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_REF_RE = re.compile(r"(?:f\d+)?e\d+")  # a snapshot's ref (e15), behind its frame's (f2e15)
# playwright-cli verbs that press a control, and how many words after the verb name one: a drag presses its source
# and lets go on its target (a row dropped on a Delete zone deletes it as a click would)
PRESS_VERBS = {"click": 1, "dblclick": 1, "drag": 2}
TARGET_VERBS = {*PRESS_VERBS, "eval"}  # their words after the verb name the control pressed or the code run
REF_LOOKUPS = 2  # refs one call's targets may name and have looked up; a pressing call that names more is held
RUN_CASE_REFS = 8  # refs the click steps of one `qa-mem run-cases` call may name in all; more are held unread
# a ref spelled as a locator, in each language playwright-cli reads one in: getByRef('e15'), get_by_ref(r'e15'),
# GetByRef(@"e15"), getByRef ("e15"), aria-ref=e15 (alone or in locator('…')); matched with its JS escapes decoded
_REF_SPELLED_RE = re.compile(
    r"get_?by_?ref\s*\(\s*[r@]?(['\"`])((?:f\d+)?e\d+)\1\s*\)|aria-ref\s*=\s*['\"`]?((?:f\d+)?e\d+)", re.I
)
_REF_METHOD_RE = re.compile(r"(?<![\w$])get_?by_?ref\s*\(|(?<![\w-])aria-ref\s*=", re.I)  # each needs its ref read
_PRESS = r"(?:click|dblclick|onclick|submit|requestSubmit|dispatchEvent|trigger)"
# an eval's code calling a press: `.click(`, `?.click(`, `.click?.(`, `['click'](`, `.click.call(`, `.trigger(`,
# `.submit(`, `.requestSubmit(`, `.dispatchEvent(`. Only a call: `/delete|remove|submit/i`, `[type=submit]` press nothing
EVAL_PRESS_RE = re.compile(
    rf"(?:\.\s*{_PRESS}|\[\s*(['\"`]){_PRESS}\1\s*\])\s*(?:\.\s*(?:call|apply|bind)\s*)?(?:\?\.\s*)?\("
)
_REMOVER = (
    r"(?:remove|delete|removeAttribute(?:NS|Node)?|removeChild|removeEventListener|removeProperty|removeAllRanges)"
)
# a call of a DOM or JS method that removes on the page and names no control: `e.removeAttribute(a)`,
# `classList.remove(…)`, `classList['remove'](…)`, `.removeAttribute?.(…)`, `m.delete(…)`
JS_REMOVAL_CALL_RE = re.compile(rf"(?:\.\s*{_REMOVER}|\[\s*(['\"`]){_REMOVER}\1\s*\])\s*(?:\?\.\s*)?\(")
SNAPSHOTS, SNAPSHOT_CAP = 5, 2 << 20  # the newest page-*.yml files read for a ref's name, and how much of each


def _in_js_strings(code):
    """For each character of code, whether it stands in a '…', "…" or `…` literal (a template's ${…} counted in)."""
    inside, q, i = [False] * len(code), None, 0
    while i < len(code):
        c = code[i]
        if q or c in "'\"`":
            inside[i] = True
            if q and c == "\\" and i + 1 < len(code):
                inside[i + 1], i = True, i + 2
                continue
            q = None if c == q else q or c
        i += 1
    return inside


def js_strip_removals(code):
    """code less the calls of JS_REMOVAL_CALL_RE in the code itself: in a string literal the same text names a control
    (`'[ng-click="vm.delete(item)"]'`)."""
    inside, out, last = _in_js_strings(code), [], 0
    for m in JS_REMOVAL_CALL_RE.finditer(code):
        if not inside[m.start()]:
            out += [code[last : m.start()], " "]
            last = m.end()
    return "".join([*out, code[last:]])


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


def target_refs(words):
    """The refs these target words name, bare or spelled as a locator (_REF_SPELLED_RE, read with its JS escapes
    decoded), or None when a ref method names a ref it can't read."""
    refs = [w for w in words if _REF_RE.fullmatch(w)]
    for w in map(js_unescape, words):
        spelled = [m.group(2) or m.group(3) for m in _REF_SPELLED_RE.finditer(w)]
        if len(spelled) < len(_REF_METHOD_RE.findall(w)):
            return None
        refs += spelled
    return refs


def _target_names(words, cwd):
    """The text that names what these target words point at: the words, as written and with their escapes decoded
    (playwright-cli decodes `name: '\\u0044elete'`), and the line a saved snapshot has for each ref among them
    (ref_label). None when they name more than REF_LOOKUPS refs (each lookup reads the snapshots again), or a ref
    method names a ref it can't read."""
    refs = target_refs(words)
    if refs is None or len(refs) > REF_LOOKUPS:
        return None
    readings = dict.fromkeys(d for w in words for d in (js_unescape(w), css_unescape(w)) if d not in words)
    return " ".join([*words, *readings, *(ref_label(r, cwd) for r in refs)])


def _names_risky(named):
    """Whether a name, an id or a text holds Delete or Remove as a word (_WORD_RE)."""
    return any(w.lower() in RISKY_CLICK for w in _WORD_RE.findall(named))


def risky_click(rest, cwd):
    """Whether a playwright-cli click, dblclick, drag (its source or target) or pressing eval is on a control named
    Delete or Remove: its locator says so, or a saved snapshot gives its ref that name (ref_label). Such a call is
    never approved: the user is asked (found live: an approved click opened a Delete dialog on another user's record).
    An eval presses when its code calls a press (EVAL_PRESS_RE, also with its comments out); then the call's words,
    less the code's own removing method calls, or a target ref, say Delete or Remove. A ref no saved snapshot holds is
    not held back; a call that only prints help presses nothing; a name built at run time ('Del' + 'ete') is not seen."""
    args = pw_args(rest)
    if pw_help(rest) or len(args) < 2:
        return False
    if args[0] == "eval":
        code = args[1]
        if not any(EVAL_PRESS_RE.search(js_unescape(c)) for c in (code, js_strip_comments(code))):
            return False
        named = _target_names(args[2:], cwd)
        others = list(rest)
        others.remove(code)
        return named is None or _names_risky(" ".join([js_unescape(js_strip_removals(code)), *others, named]))
    if args[0] not in PRESS_VERBS:
        return False
    named = _target_names(args[1 : 1 + PRESS_VERBS[args[0]]], cwd)
    return named is None or _names_risky(named)


def held_word(rest, cwd):
    """The word of a playwright-cli call the user is asked about, or None: a press on Delete or Remove (risky_click),
    and a `mousedown`, which clicks whatever is under the pointer (found live: a click by screen coordinates). Moving
    the pointer, `mouseup` and the wheel press nothing."""
    if pw_args(rest)[:1] == ["mousedown"]:
        return guard_paths.POINTER_WORD
    return guard_paths.RISKY_WORD if risky_click(rest, cwd) else None


def held_in(rest, cwds, start, marker):
    """held_word over the folders playwright-cli may have saved its snapshots in: where the call runs, where it started
    and the marker's run folder (an earlier `cd <run> && playwright-cli …` saved them there)."""
    run_dir = (marker or {}).get("run_dir")
    folders = {*cwds, start, *([run_dir] if isinstance(run_dir, str) and run_dir else [])}
    return next(filter(None, (held_word(rest, c) for c in sorted(folders))), None)


def run_case_steps(q, explorer, marker, cwds, start):
    """(deny reason, held word) for `qa-mem run-cases`: its step script runs from Python, out of the guard's sight, so
    each step is checked here as the playwright-cli call it becomes (check_pw: allowedHosts, the denied verbs, the eval
    rules, no file), and a step a direct call would hold (held_word) holds the whole call; past RUN_CASE_REFS refs the
    call is held unread. lib's steps.py keeps which verbs and options a step may use. A script the guard can't read as
    JSON, or one with a `$` the shell may expand, is denied."""
    values = opt_values(q, "--steps")
    if len(values) != 1 or "$" in values[0]:
        return STEPS_REASON, None
    try:
        script = json.loads(values[0])
    except (ValueError, RecursionError):
        return STEPS_REASON, None
    if not isinstance(script, dict) or not all(isinstance(v, list) for v in script.values()):
        return STEPS_REASON, None
    named, held = 0, None  # named: the refs the click steps so far name
    for cid, steps in script.items():
        for k, step in enumerate(steps, 1):
            if isinstance(step, dict) and isinstance(step.get("check"), str):
                words = ["eval", "el => el.textContent", step["check"]]  # read as an eval on its locator
            elif isinstance(step, list) and step and all(isinstance(w, str) for w in step):
                words = step
            else:
                return f"qa-mem run-cases {cid} step {k}: {STEPS_REASON}", None
            rest, files = ["-s=qa", *words], []
            if (why := check_pw(rest, explorer, marker, cwds, files)) or files:
                return f"qa-mem run-cases {cid} step {k}: {why or 'a step writes no file'}", None
            if words[0] in ("click", "dblclick"):
                refs = target_refs(words[1:2])
                named += RUN_CASE_REFS + 1 if refs is None else len(refs)  # an unreadable ref is held
            # each lookup reads the snapshots again: past the cap, held unread
            held = guard_paths.RISKY_WORD if named > RUN_CASE_REFS else held or held_in(rest, cwds, start, marker)
    return None, held
