"""The guard's rules for the guarded tools: playwright-cli (R2, R3), acli (R1), qa-mem with its api-probe, and other
network clients."""

import os
import re
from itertools import takewhile

import guard_paths
import guard_shell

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
MANUAL_WRITES = {
    "bug-status",
    "bug-sync",  # the Jira JSON it reads on stdin marks filed bugs FIXED: bug-status by another door
    "stale",
    "answer",
    "remember",
    "forget",
    "signal-ignore",
    "signal-unignore",
    "codemap-forget",
    "plugin-log",
}


def qamem_asks(q):
    """Whether a qa-mem call is never approved at once and the user is asked about it (guard_bash.Ctx.hold):
    it changes Claude Code's settings (`setup-permissions --apply`) or removes what memory holds (`forget findings`,
    `forget page … --force`, `codemap-forget`; found in an audit: the guard approved those in the main session)."""
    words = [a for a in q[1:] if not a.startswith("-")]
    return (
        (q[:1] == ["setup-permissions"] and "--apply" in q)
        or q[:1] == ["codemap-forget"]
        or (q[:1] == ["forget"] and (words[:1] == ["findings"] or (words[:1] == ["page"] and "--force" in q)))
    )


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
API_WRITE_METHODS, API_FORBIDDEN_HEADERS = (
    {"POST", "PUT", "PATCH", "DELETE"},
    {"authorization", "cookie", "proxy-authorization"},
)
EVAL_FETCH_RE = re.compile(
    r"\bfetch\b"
)  # any use: `window['fetch'](`, `fetch.call(`, `fetch?.(`, `f = fetch` call it too (found in an audit)
EVAL_METHOD_RE = re.compile(
    r"(?i)\bmethod[^\w=!]*[:=](?!=)\s*['\"`]\s*(post|put|patch|delete)\b"
)  # {method: 'POST'}, "method" : `put`, o.method = 'Patch'; not a comparison (f.method === 'post')
EVAL_WRITE_RE = re.compile(
    r"\bXMLHttpRequest\b|\bsendBeacon\b"
)  # pattern-based: a method built at run time (['PO','ST'].join('')) is not seen
EVAL_WRITE_REASON = (
    "playwright-cli eval sending a write (fetch with POST/PUT/PATCH/DELETE, XMLHttpRequest, sendBeacon) blocked: "
    "qa-mem api-probe is the way to send one (with --api-writes, on qa-sdet- records); GET fetches and UI form submits are fine"
)
SECRET_JS = re.compile(
    r"[dD]ocument\s*(\.\s*cookie|\[\s*['\"`]cookie)|cookieStore|"  # also el.ownerDocument.cookie
    r"\.\s*cookie\b(?![-\w'\"`])|['\"`]cookie['\"`]|[{,]\s*cookie\s*(?:[,}:]|=(?!=))|"  # d=document; d.cookie / Reflect.get(document,'cookie') / ({cookie}) => / {cookie = ''}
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
_PRESS = r"(?:click|dblclick|onclick|submit|requestSubmit|dispatchEvent|trigger)"
# an eval's code calling a press: `.click(`, `?.click(`, `.click?.(`, `['click'](`, `.click.call(`, `.onclick(`,
# `.dblclick(`, jQuery's and htmx's `.trigger(`, `.submit(`, `.requestSubmit(`, `.dispatchEvent(`. Only a call:
# `/delete|remove|submit/i`, `[type=submit]`, 'click Delete to confirm' press nothing
EVAL_PRESS_RE = re.compile(
    rf"(?:\.\s*{_PRESS}|\[\s*(['\"`]){_PRESS}\1\s*\])\s*(?:\.\s*(?:call|apply|bind)\s*)?(?:\?\.\s*)?\("
)
_REMOVER = (
    r"(?:remove|delete|removeAttribute(?:NS|Node)?|removeChild|removeEventListener|removeProperty|removeAllRanges)"
)
# a call of a DOM or JS method that removes on the page and names no control: `e.removeAttribute(a)` (the tips
# file's server-boundary recipe), `classList.remove(…)`, `classList['remove'](…)`, `.removeAttribute?.(…)`, `m.delete(…)`
JS_REMOVAL_CALL_RE = re.compile(rf"(?:\.\s*{_REMOVER}|\[\s*(['\"`]){_REMOVER}\1\s*\])\s*(?:\?\.\s*)?\(")
_JS_ESCAPE_RE = re.compile(
    r"\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([0-3][0-7]{0,2}|[4-7][0-7]?)|(.))", re.S
)  # the 4th: a legacy octal escape, which a sloppy-mode string still reads (`'\143'` is 'c')
_CSS_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\n]?")  # `#\64 elete` as querySelector reads it


def _char(hexa):
    n = int(hexa, 16)
    return chr(n) if n <= 0x10FFFF else " "


def js_unescape(code):
    """The text JS reads in code's escapes, as the words a press or a name is matched in: `\\x69`, `\\u0069`, `\\u{69}`
    and the octal `\\151` are the character, `\\n` and the other control escapes a space, any other escaped character
    itself; then a CSS escape left in a selector (`'#\\\\64 elete'`) its character (found in review: `['cl\\x69ck']()`
    was approved). The eval read, reset and write checks read it too (found in an audit: `document.\\u0063ookie`)."""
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


def css_unescape(text):
    """text with each CSS escape (`#\\64 elete`) the character a selector reads in it."""
    return _CSS_ESCAPE_RE.sub(lambda m: _char(m.group(1)), text)


_JS_COMMENT_RE = re.compile(  # /* … */, // …, and a script's HTML-like <!-- … and --> … (\x02, \x01: a quoted < >)
    r"/\*.*?\*/|//[^\n]*|[<\x02]!--[^\n]*|^[ \t]*--[>\x01][^\n]*", re.S | re.M
)


def js_strip_comments(code):
    """code with each JS comment a space, as JS reads it (`document./**/cookie` is document.cookie). Strings are not
    told apart: a `//` in a URL drops the rest of its line, which only takes text out of this extra reading."""
    return _JS_COMMENT_RE.sub(" ", code)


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
    (`'[ng-click="vm.delete(item)"]'`, found in review: those clicks were approved)."""
    inside, out, last = _in_js_strings(code), [], 0
    for m in JS_REMOVAL_CALL_RE.finditer(code):
        if not inside[m.start()]:
            out += [code[last : m.start()], " "]
            last = m.end()
    return "".join([*out, code[last:]])


ACLI_READ, ACLI_AUTH_OK = {"view", "search", "list", "get", "help", "version", "whoami"}, {"login", "status"}
ACLI_WRITE = {
    "create",
    "edit",
    "delete",
    "transition",
    "assign",
    "update",
    "clone",
    "archive",
    "unarchive",
    "link",
    "unlink",
    "move",
    "add",
    "remove",
    "set",
    "import",
    "upload",
    "logout",
    "bulk",
    # acli 1.3 verbs that write, so a read word after one (`project restore view`) decides nothing
    "restore",
    "activate",
    "deactivate",
    "cancel-delete",
    "switch",
    "change-owner",
    "reset-columns",
    "add-favourite",
    "create-bulk",
    "visibility",
    "feedback",  # sends a request to Atlassian, with files (--attachments)
    "run",  # rovodev run: an AI agent that edits files
    "gov-cloud",  # config gov-cloud: switches the site acli talks to
}
HTTP_CLIENTS = {"curl", "wget", "http", "https", "xh", "httpie", "aria2c"}  # the explorer may fetch from allowedHosts
HTTP_REROUTE_OPTS = set(
    "-x --proxy --proxy1.0 --preproxy --socks4 --socks4a --socks5 --socks5-hostname "
    "--resolve --connect-to --doh-url --alt-svc -K --config --unix-socket "  # elsewhere,
    "--abstract-unix-socket --variable".split()
)  # or URLs / options from a file or variable the guard doesn't see
_URL_FILE_OPTS = {"-i", "--input-file", "-e", "--execute"}  # wget and aria2c only (curl -i/-e: headers, referer)
CLIENT_OPTS = {  # per client, besides HTTP_REROUTE_OPTS: URL or option files, proxies, and a program it runs
    "wget": _URL_FILE_OPTS | {"--use-askpass"},
    "aria2c": _URL_FILE_OPTS
    | set(
        "--all-proxy --http-proxy --https-proxy --ftp-proxy --conf-path --async-dns-server --on-download-start "
        "--on-download-pause --on-download-stop --on-download-complete --on-download-error "
        "--on-bt-download-complete".split()
    ),
}
HTTP_VALUE_OPTS = set(
    "-o -O -d -H -X -u -A -e -b -c -F -T -w -m -r -C -D -E -P -U -t -a --output --data --data-raw "
    "--data-binary --data-urlencode --header --request --user --user-agent --referer --cookie --cookie-jar "
    "--form --upload-file --write-out --max-time --connect-timeout --range --dump-header --cert --cacert --key "
    "--output-document --directory-prefix --post-data --post-file --password --tries --timeout --retry --retry-delay "
    "--retry-max-time --limit-rate --output-dir --json --max-filesize --url-query --wait --level".split()
)  # not hosts; long ones only here: a short one would change how a cluster (-sx) reads for every client
ALL_URLS = {"curl", "wget", "aria2c"}  # every bare word they get is a URL (httpie's are request items: a:b, a=b)
URL_RE = re.compile(r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}://[^\s'\"`)]+", re.I)
# '//host:port/path' in JS, or in markup it writes as a bare attribute (`<img src=//host>`, `srcset="a 1x, //host"`),
# after the control characters or spaces a URL parser strips from a URL's start
SCHEMELESS_URL_RE = re.compile(r"[\"'`(=,][\s\x00-\x20]*//([a-z0-9][a-z0-9.-]*)(:\d+)?", re.I)
# a URL as the browser reads it: in JS text `\/` is `/`, `\x2f`, `\u002f` and `\u{2f}` too, `\t` a tab, and `\\` a
# backslash, which a URL reads as `/`; a tab or newline, escaped or not, the URL parser drops wherever it stands;
# and a string that starts `http:host` or `https:/host` goes to that host from a page of the other scheme
_JS_CONTROLS = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
_URL_DROPPED_RE = re.compile(r"[\t\n\r]")
BARE_SCHEME_RE = re.compile(r"(['\"`]\s*)(https?|wss?):/?(?=[^\s'\"`)/])", re.I)
PROXY_ENV_RE = re.compile(
    r"(?:^|(?<=[\s;&|(`]))['\"\\]*((?i:(https?|all|ftp)_proxy)|CURL_HOME|(SYSTEM_)?WGETRC|XDG_CONFIG_HOME|HOME)(?![\w-])"
)  # or an rc file ($HOME/.curlrc, .wgetrc), named as the shell sets it: `X=`, `export X`, `read X`, `for X in`; at a
# word's start, behind its quotes (`export 'HOME=…'`), never inside one (`-d '{"tab":"HOME"}'`, `?tab=HOME`)
HOSTISH_RE = re.compile(
    r"(?i)(localhost|\d{1,3}(?:\.\d{1,3}){3}|\[[0-9a-f:.]+\]|[\w-]+(\.[\w-]+)*\.[a-z]{2,})(:\d+)?([/?#]\S*)?"
)
MARKER_REASON = (
    "the run marker (<home>/.active) is the coordinator's: it sets fault injection and API writes; "
    "finish with what you have (qa-mem finish)"
)
MARKER_WRITES = {"dispatch", "marker"}  # qa-mem commands that (re)write or remove the run marker
# qa-mem commands that write the explorer's run file (lib runfile, lib crawl's locators-check) or its run folder from a
# step script (lib steps)
# (body-check writes .data/bodies-<slug>.json and reads the run's request log)
RUN_FILE_CMDS = {"case", "record", "finish", "run-cases", "locators-check", "body-check"}
# their options that take a value (cli_run, cli_memory)
RUN_FILE_VALUED = {"--slug", "--note", "--evidence", "--bug", "--steps", "--build", "--done", "--blocked", "--scope"}
# what a `qa-mem run-cases` step may run (lib steps keeps the same sets: tests/test_guard.py pins them): acts and reads,
# never a file, a script, a dialog accepted or a press of the mouse button wherever the pointer is
STEP_VERBS = {
    "goto",
    "click",
    "dblclick",
    "fill",
    "type",
    "press",
    "select",
    "check",
    "uncheck",
    "hover",
    "find",
    "go-back",
    "reload",
    "tab-select",
    "dialog-dismiss",
}
STEP_OPTS = {"--modifiers", "--submit", "--regex", "--max-results"}
STEPS_REASON = (
    "qa-mem run-cases: --steps is one JSON object written out in '…', {\"TC-1\": [step, ...]}: each step a "
    'playwright-cli argument list or a {"check": "<locator>", "read": ...} object, with no $ in it (write a $ in a '
    "value as the JSON escape \\u0024)"
)
CRAWLS = {"crawl", "discover"}  # whole browser passes run from Python, out of the guard's sight
# the coordinator's run commands: they write REPORT.md, memory, a run folder's files or the project's init/ folder;
# dup-check (the Jira hits REPORT.md shows) and next-action (whether the batch goes on) are its steps between pages
COORDINATOR_CMDS = {"report", "ingest", "ingest-pending", "prune", "codemap-scan", "dup-check", "next-action"}
UPLOAD_REASON = (
    "an upload of a secret (key, .env, credentials, qa-sdet data or config) or a glob; upload a test file, by name"
)
OPEN_REASON = (
    "playwright-cli open starts a new browser without the QA sign-in and drops the request and console history "
    "qa-mem finish saves; navigate with goto <full URL> (qa-mem browser-open starts the run's browser)"
)


# ---------- playwright-cli, acli, qa-mem, network ----------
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


_PW_CLUSTER_RE = re.compile(r"-[A-Za-z]+")  # short options with nothing glued on (`-s=qa` and `-s1` hold their value)


def pw_takes_value(a):
    """Whether playwright-cli gives option word `a` the next word as its value: a value option, or a cluster of letters
    whose last letter is no flag (minimist: `-ss qa` is the session qa; of the letters only `g` is a flag). `-h` is
    read as a flag too: given a word or not, it makes the CLI print help, so the words after it are checked as a call."""
    return a in PW_VALUE_OPTS or (_PW_CLUSTER_RE.fullmatch(a) is not None and a[-1] not in "gh")


_PW_OPTION_RE = re.compile(r"--.|-[A-Za-z]")  # minimist: an option word; `-/x`, `-1` and `-` are arguments


_PW_NOT_VALUE_RE = re.compile(r"--?[^-]")  # minimist gives no option a word that starts so: `--x`, `-x`, `-1`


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
    return (
        out[1:] if out and guard_shell.prog_name(rest[out[0]]) == "playwright-cli" else out
    )  # npx --package @playwright/cli playwright-cli


def pw_args(rest):
    """playwright-cli's positional words (the verb first), as it parses them."""
    return [rest[k] for k in _pw_positions(rest)]


def pw_lead(rest):
    """The words up to playwright-cli's verb and the verb itself (all of them when it has none). The shell must hand
    these over as written: a word it rebuilds moves the verb (`--session$x qa cookie-list` runs cookie-list)."""
    at = _pw_positions(rest)
    return rest[: at[0] + 1] if at else rest


def pw_profile_values(rest):
    return guard_shell.opt_values(rest, "--profile", "--user-data-dir")


def pw_file_args(
    rest, verb, args
):  # paths it writes or reads: --filename/--path values, video-start/upload/drop/pdf paths
    return guard_shell.opt_values(rest, "--filename", "--path") + (
        args[1:] if verb in ("video-start", "upload", "drop", "state-load", "pdf") else []
    )


def check_pw(rest, ctx, cwds, outs):
    """R2, R3, R6 for one playwright-cli command; the files it writes go to outs (R4, R5 check them)."""
    if pw_help(rest):
        return None  # help text only
    ctx.runs_pw, args = True, pw_args(rest)
    verb, hosts = (args or [""])[0], guard_paths.allowed_hosts()
    if opt := next((o for o in PW_SOURCE_OPTS if any(a.split("=", 1)[0] == o for a in rest)), None):
        return f"playwright-cli {opt} picks another browser, profile or config file; open the browser with qa-mem browser-open [<url>]"
    if verb in PW_DENY:
        return f"playwright-cli {verb} blocked: {PW_DENY[verb]}"
    if verb in PW_DENY_EXPLORER and ctx.explorer:
        return f"playwright-cli {verb} blocked for the explorer: {PW_DENY_EXPLORER[verb]}"
    if verb == "open" and ctx.explorer and not pw_profile_values(rest):
        return OPEN_REASON
    if verb == "show" and any(
        h.strip("[]").lower() not in ("localhost", "127.0.0.1", "::1") for h in guard_shell.opt_values(rest, "--host")
    ):
        return "playwright-cli show --host would expose the logged-in QA browser to the network; keep it on localhost"
    # the page JS the call hands the browser: an eval's, or a mocked response's (a goto renders a route's --body on the
    # QA host, its script running with the session, and a --header such as Location sends the browser on)
    js = (
        " ".join(rest)
        if verb == "eval"
        else " ".join(guard_shell.opt_values(rest, "--body", "--header"))
        if verb == "route"
        else ""
    )
    if js and (r := eval_rule(js, ctx.explorer)):
        return r if verb == "eval" else f"playwright-cli route --body/--header is page JS the browser runs: {r}"
    if any(
        verb != "open"
        or not v
        or guard_shell.dynamic(v)
        or any(guard_paths.real(v, c) not in guard_paths.main_profile() for c in cwds)
        for v in pw_profile_values(rest)
    ):
        return "playwright-cli --profile/--user-data-dir: only `open` with the qa-sdet main profile, spelled out (qa-mem browser-open)"
    sent = args[1:] + guard_shell.opt_values(rest, "--path") if verb in ("upload", "drop") else []
    if any(guard_paths.GLOB_RE.search(f) for f in sent) or any(  # a folder sends every file below it
        guard_paths.is_secret_path(p) or guard_paths.holds_secrets(p) for p in guard_paths.paths(sent, cwds)
    ):
        return UPLOAD_REASON
    outs += [  # the plugin's own upload fixtures are read, never written: R8 may approve them
        f
        for f in pw_file_args(rest, verb, args)
        if not (f in sent and all(guard_paths.under(guard_paths.real(f, c), guard_paths.UPLOAD_FIXTURES) for c in cwds))
    ]
    if bad := next(
        (t for t in args[1:] if verb in NAV_VERBS and not guard_paths.host_ok(t, hosts)), None
    ):  # unknown flags may shift the URL
        return f"playwright-cli {verb} to non-allowlisted host: {bad} (allowed: {sorted(hosts)})"
    if bad := next(  # a route's pattern sends nothing anywhere: only what it serves is read
        (u for u in js_urls(" ".join(rest) if verb in NAV_VERBS else js) if not guard_paths.host_ok(u, hosts)), None
    ):
        return f"playwright-cli {verb} references non-allowlisted URL: {bad}"
    if verb in FAULT_VERBS and not (ctx.marker and ctx.marker.get("faults") is True):
        return f"playwright-cli {verb} is fault injection; rerun the skill with --faults to allow it"


def js_urls(text):
    """Full URLs (not ones only compared) and `//host` references in page JS or arguments, with their slashes as the
    browser reads them (`https:\\/\\/host`, `\\x2f\\x2fhost`, `/\\t/host`, `http:host`, `\\\\host`)."""
    one = lambda m: (
        _char(h)
        if (h := m.group(1) or m.group(2) or m.group(3))
        else chr(int(m.group(4), 8))
        if m.group(4)
        else _JS_CONTROLS.get(m.group(5), m.group(5))
    )
    text = _URL_DROPPED_RE.sub("", _JS_ESCAPE_RE.sub(one, text)).replace("\\", "/")
    text = BARE_SCHEME_RE.sub(r"\1\2://", text)
    hosts = [  # not XPath //td: no XPath name has a digit first (0xa9fea9fe, 2852039166) or a port
        h + port
        for h, port in SCHEMELESS_URL_RE.findall(text)
        if "." in h or h.lower() == "localhost" or h[0].isdigit() or port
    ]
    return [m.group(0) for m in URL_RE.finditer(text) if not compared_only(text, m.start(), m.group(0))] + [
        # not a vulnerability (S5332): a scheme added only to parse a bare host; nothing is fetched
        "http://" + h  # NOSONAR
        for h in hosts
    ]


XML_NAMESPACES = (
    "http://www.w3.org/2000/svg",
    "http://www.w3.org/1999/xhtml",
    "http://www.w3.org/1999/xlink",
    "http://www.w3.org/2000/xmlns/",
    "http://www.w3.org/XML/1998/namespace",
    "http://www.w3.org/1998/Math/MathML",
)


_SELECTOR_CALL_RE = re.compile(r"(?:querySelector(?:All)?|matches|closest|\$\$?)\s*\(\s*(['\"`])")


def in_selector(js, pos):
    """Is js[pos] inside a CSS attribute selector a selector call is given (`querySelectorAll('a[href^="…`)? A URL in
    `[u = '…']` outside such a string is JS (an array holding an assignment), and fetching it is a fetch."""
    w = js[max(0, pos - 300) : pos]
    calls = list(_SELECTOR_CALL_RE.finditer(w))
    if not calls:
        return False
    call = calls[-1]  # the nearest selector call before the URL
    inside = w[call.end() :]  # still in the call's string: no closing quote, no ${…} code in a template
    return call.group(1) not in inside and "${" not in inside and bool(SELECTOR_ATTR_RE.search(inside))


SELECTOR_ATTR_RE = re.compile(r"\[\s*[\w:-]+\s*[~|^$*]?=\s*['\"]?$")


def compared_only(js, pos, url):
    """A URL used as data, not fetched: an XML namespace, a string comparison (`.startsWith('https://…')`, `=== '…'`),
    or a CSS attribute selector (`a[href^="https://docs.x/"]` matches, fetches nothing)."""
    return (
        url.startswith(XML_NAMESPACES)
        or re.search(
            r"(\.(startsWith|endsWith|includes|indexOf|lastIndexOf)\s*\(|[!=]==?)\s*['\"`]$",
            js[max(0, pos - 40) : pos],
        )
        is not None
        or in_selector(js, pos)
    )


_KEY_READ_RE = re.compile(r"(Object\.keys\(\s*(window\.)?|\bin\s+(window\.)?|typeof\s+(window\.)?)$")
_QUOTE_END_RE = re.compile(r"['\"`]$")
_TEXT_SEARCH_END_RE = re.compile(
    r"(\.(includes|indexOf|lastIndexOf|startsWith|endsWith|match|search|split)\s*\(|[!=]==?)\s*$"
)


def storage_value_read(js):
    """Any use of localStorage/sessionStorage except key names, .length and writes: returning the Storage
    object prints every value, and `localStorage.token` reads one. Of indexedDB, where auth libraries (Firebase) keep
    tokens, only `databases()` (the names) is no read: `indexedDB?.open`, `indexedDB['open']` or a name for it opens one
    (found in an audit: only `indexedDB.open` was refused)."""
    for m in re.finditer(r"\b((local|session)Storage|indexedDB)\b", js):
        # Look back at most 200 chars (pos/endpos keep \b honest at the window edge): a scan of the whole
        # prefix per match made long evals quadratic. More than 200 spaces before the word just counts as a read.
        lo, after = max(0, m.start() - 200), js[m.end() : m.end() + 200]
        if _KEY_READ_RE.search(js, lo, m.start()) and not re.match(r"\s*(\?\.|\.|\[)", after):
            continue  # key names / existence checks; not `'x' in localStorage.token` (found in an audit: a value read)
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
            continue  # the word searched for in text, e.g. innerText.includes('localStorage'); not Reflect.get / window['localStorage']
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
    sending a write itself; else None. Read as written, with its JS escapes read (`document.\\u0063ookie`), and its
    comments out too (`document./**/cookie`)."""
    codes = (js, js_unescape(js), js_unescape(js_strip_comments(js)))
    if explorer and any(EVAL_RESET_JS.search(re.sub(r"\s+", "", c)) for c in codes):
        return EVAL_RESET_REASON
    if any(map(secret_js, codes)):
        return "playwright-cli eval reading cookie or web storage values blocked; read key names: Object.keys(localStorage)"
    if any(EVAL_WRITE_RE.search(c) or (EVAL_FETCH_RE.search(c) and EVAL_METHOD_RE.search(c)) for c in codes):
        return EVAL_WRITE_REASON
    return None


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
    """acli words up to and including the action (view, create, ...): the part that decides read vs write."""
    head = []
    for a in rest:
        if a.startswith("-"):
            break
        head.append(a)
        if (is_acli_read(a) or a in ACLI_WRITE) and acli_words(head)[-1:] == [a]:
            break
    return head


def check_acli(rest):
    positional = []
    for a in rest:
        if a.startswith("-"):
            break
        positional.append(a)
    # Help only when it isn't the value of a preceding flag (`--summary -h` would create the issue).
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


QAMEM_IMAGE_CMDS = ("evidence", "annotate", "console-card")  # qa-mem commands that write one image, their positional
QAMEM_IMAGE_VALUED = {"--selector", "--ref", "--label", "--box", "--match"}  # their options with a value (cli_run)


def check_qamem(args, ctx, cwds=(), start=None):
    """qa-mem browser-open and page-start: allowedHosts only (only '--' words are browser-open's options); qa-mem
    evidence, annotate and console-card: the image is one of the explorer's run files (in a run folder of a folder the
    command may run in, or of `start`, the one the call started in)."""
    if ctx.explorer and args[:1] and args[0] in MANUAL_WRITES:
        return f"qa-mem {args[0]} is the user's call (a manual memory write); record what you saw in `notes` (qa-mem record)"
    if ctx.explorer and args[:1] and args[0] in MARKER_WRITES:
        return MARKER_REASON
    # found in audit: --settings names the file --apply rewrites (the run marker, a run file, the config among them)
    if (
        ctx.explorer
        and args[:1] == ["setup-permissions"]
        and "--apply" in args
        and any(a.split("=", 1)[0] == "--settings" for a in args[1:])
    ):
        return "qa-mem setup-permissions --settings writes the file it names; setting up permissions is the user's"
    if ctx.explorer and args[:1] and args[0] in CRAWLS:
        return (
            f"qa-mem {args[0]} drives a whole browser pass the guard can't see; it is the coordinator's. Test your "
            "page with playwright-cli"
        )
    if ctx.explorer and args[:1] and args[0] in COORDINATOR_CMDS:
        return (
            f"qa-mem {args[0]} is the coordinator's (it writes the report, memory or a folder beyond your run file); "
            "your results go through qa-mem case, record and finish"
        )
    if ctx.explorer and args[:1] and args[0] in QAMEM_IMAGE_CMDS:  # the image it writes: one of its run files
        # its positionals as usage.opts reads them: an option's value (`--label <a run file>`) is none of them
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
    if ctx.explorer and args[:1] and args[0] in RUN_FILE_CMDS:
        return check_run_file_cmd(args, ctx, cwds)
    if args[:1] in (["evidence"], ["console-card"], ["finish"], ["run-cases"]):  # they run playwright-cli
        ctx.runs_pw = True
        return None
    if args[:1] == ["api-probe"]:
        return check_api_probe(args[1:], ctx)
    if args[:1] not in (["browser-open"], ["page-start"]):
        return None
    hosts, pos = (
        guard_paths.allowed_hosts(),
        [a for k, a in enumerate(args[1:]) if not a.startswith("--") and args[k] != "--session"],
    )
    if bad := next((u for u in pos if not guard_paths.host_ok(u, hosts)), None):
        return f"qa-mem {args[0]} to non-allowlisted host: {bad} (allowed: {sorted(hosts)})"
    ctx.runs_pw = True


def check_run_file_cmd(args, ctx, cwds):
    """qa-mem case, record and finish of the explorer: they write .data/run-<slug>.json (body-check, .data/bodies-<slug>.json),
    so only for the run folder and slug the run marker names (dispatch wrote them): page text must not steer a write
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
    words = pos[:1] + slugs
    same = (
        bool(run_dir and slug and pos)
        and not any(guard_shell.dynamic(w) for w in words)
        and slugs == [slug]
        and all(guard_paths.real(pos[0], c) == os.path.realpath(run_dir) for c in cwds)
    )
    if same:
        if args[0] in ("finish", "run-cases", "locators-check", "body-check"):  # they run playwright-cli
            ctx.runs_pw = True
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


def step_words(step):
    """(the playwright-cli words after `-s=qa` that a `qa-mem run-cases` step becomes, None) or (None, why it is no
    step): an argument list of a STEP_VERBS verb with STEP_OPTS options only, or a check object, which reads its
    locator as an `eval` on it does."""
    if isinstance(step, dict):
        loc = step.get("check")
        if not isinstance(loc, str) or not loc.strip() or loc.startswith("-"):
            return None, 'a check object names its element: {"check": "<locator>", "read": ...}'
        return ["eval", "el => el.textContent", loc], None
    if not isinstance(step, list) or not step or not all(isinstance(w, str) for w in step):
        return None, "a step is a playwright-cli argument list of strings, or a check object"
    if step[0] not in STEP_VERBS:
        return None, f"{step[0]!r} is no step verb (one of {', '.join(sorted(STEP_VERBS))})"
    if bad := next(
        (w for w in step[1:] if w == "--" or (_PW_OPTION_RE.match(w) and w.split("=", 1)[0] not in STEP_OPTS)), None
    ):
        return None, f"the option {bad!r} is none a step takes ({', '.join(sorted(STEP_OPTS))}); no file option"
    return step, None


def check_api_probe(args, ctx):
    """qa-mem api-probe <METHOD> <url> [--json b] [--content-type t] [--header 'N: v']: allowedHosts only, no credential
    headers, writes only in a run with api_writes."""
    pos, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a.split("=", 1)[0] in ("--json", "--content-type", "--header"):
            skip = "=" not in a
        elif not a.startswith("--"):
            pos.append(a)
    if len(pos) != 2 or any(guard_shell.dynamic(w) for w in pos):
        return "qa-mem api-probe <METHOD> <url>: spell out the method and the URL (they can't be checked otherwise)"
    method, url, hosts = pos[0].upper(), pos[1], guard_paths.allowed_hosts()
    if not guard_paths.host_ok(url, hosts):
        return f"qa-mem api-probe to non-allowlisted host: {url} (allowed: {sorted(hosts)})"
    if bad := next(
        (
            h
            for h in guard_shell.opt_values(args, "--header")
            if h.split(":", 1)[0].strip().lower() in API_FORBIDDEN_HEADERS
        ),
        None,
    ):
        return (
            f"qa-mem api-probe header {bad.split(':', 1)[0].strip()} refused: the browser's own session authenticates the "
            "request; credentials are never sent by hand"
        )
    if method in API_WRITE_METHODS and not (ctx.marker and ctx.marker.get("api_writes") is True):
        return (
            f"qa-mem api-probe {method} writes data: only a run started with --api-writes may (and only on qa-sdet- records); "
            "GET, HEAD and OPTIONS are always allowed"
        )
    ctx.runs_pw = True


_HTTP_SHORT_VAL = {o[1] for o in HTTP_VALUE_OPTS if len(o) == 2 and o[0] == "-"}
HTTP_SHORT_VALUES = {  # the short options that take a value, as `curl --help all` and `wget --help` list them
    "curl": set("AbcCdDeEFhHKmoPQrtTuUwxXyYz"),  # -O and -a take none: `-O host` fetches host, `-Ox p` is a proxy
    "wget": set("aABeiIDloOPQRtTUwX"),  # -c, -r, -m, -b, -d, -H, -E, -F take none
}


def _valued(a, short_val):
    """Does the word after a take a value: a long option that has one, or a short cluster that ends in one (-so)?"""
    if a.startswith("--"):
        return a in HTTP_VALUE_OPTS
    if not re.fullmatch(r"-[A-Za-z]+", a):
        return False
    return next((k for k, c in enumerate(a[1:], 1) if c in short_val), None) == len(a) - 1


def _option_values(rest, letter, long, short_val):
    """The values an option gets, written long (`--write-out v`, `--write-out=v`) or short (`-w v`, `-wv`, `-sw v`)."""
    out, words = [], list(takewhile(lambda x: x != "--", rest))
    for k, a in enumerate(words):
        nxt = words[k + 1] if k + 1 < len(words) else ""
        if a == long or a.startswith(long + "="):
            out.append(a.split("=", 1)[1] if "=" in a else nxt)
        elif re.match(r"-[^-]", a):
            j = next((j for j, c in enumerate(a[1:], 1) if c in short_val), None)
            if j is not None and a[j] == letter:
                out.append(a[j + 1 :] or nxt)
    return out


def explorer_net(name, rest, raw):
    """Deny reason for a network tool the explorer runs, or None: an HTTP client may fetch from the allowed hosts
    (an API check), nothing else reaches out. shortcut: a proxy set in ~/.curlrc or ~/.wgetrc by an earlier command
    isn't seen; check for one in curl/wget calls if the explorer is ever found writing those files."""
    if name not in HTTP_CLIENTS:
        return (
            f"{name} reaches other machines outside the browser; the explorer fetches only from the QA app "
            "(the browser, or curl/wget to an allowed host)"
        )
    opts = HTTP_REROUTE_OPTS | CLIENT_OPTS.get(name, set())
    bad_short = {o[1] for o in opts if len(o) == 2 and o[0] == "-"}  # glued/bundled short flags: -x, -sx, -sK, -qi
    short_val = HTTP_SHORT_VALUES.get(name, _HTTP_SHORT_VAL)
    reroute = PROXY_ENV_RE.search(raw) is not None
    for a in takewhile(lambda x: x != "--", rest):
        if a.startswith("--"):
            opt = a.split("=", 1)[0]
            if opt in opts or (name != "curl" and len(opt) > 3 and any(o.startswith(opt) for o in opts)):
                reroute = True
        elif a.startswith("-") and len(a) > 1:
            for c in a[1:]:
                if c in bad_short:
                    reroute = True
                    break
                if c in short_val:
                    break  # rest of cluster is a value (e.g. -dx is --data x, not -x proxy)
    if reroute:
        return (
            f"{name} with a proxy, a resolve override, an option file or a program it runs can send the request "
            "elsewhere; call the URL directly"
        )
    if name == "curl" and any(v.startswith("@") for v in _option_values(rest, "w", "--write-out", short_val)):
        return (  # found in audit: a %output{<file>} in it writes that file (the marker), unseen
            "curl -w @file takes its format from a file the guard doesn't read; write the format out"
        )
    hosts, urls, end = guard_paths.allowed_hosts(), URL_RE.findall(" ".join(rest)), False
    for k, a in enumerate(
        rest
    ):  # bare hosts/IPs too (`curl -s qa.example/api`, `curl --url=evil.example`, `169.254.169.254`)
        if not end and a == "--":
            end = True
            continue
        # a word is a URL from its start: `evil.example?r=https://<allowed host>/` goes to evil.example
        if not end and a.startswith("--url=") and not URL_RE.match(a, 6):
            urls.append(a.split("=", 1)[1])
        elif (
            (end or not a.startswith("-"))
            and not (not end and k and _valued(rest[k - 1], short_val))
            and not URL_RE.match(a)
            and (name in ALL_URLS or HOSTISH_RE.fullmatch(a))  # curl reads `intranet`, `0xa9fea9fe` as hosts
        ):
            urls.append(a)
    if not urls:
        return f"{name} without a URL the guard can check; pass the full URL (https://<allowed host>/…)"
    for u in urls:
        full = u if URL_RE.match(u) else "http://" + u  # a bare host: its query may hold a `://` of its own
        if any(c in re.split(r"[/?#]", full.split("://", 1)[-1])[0] for c in ("$", "`", guard_shell.SUBST)):
            # found in audit: `H=evil.example/; curl "https://$H.<allowed host>/"` reads as a subdomain of it
            return f"{name} to a host the shell fills in ($VAR, $(...)): {u}; write the allowed host out"
        if not guard_paths.host_ok(full, hosts):
            return f"{name} to non-allowlisted host: {u} (allowed: {sorted(hosts)}); the explorer fetches only from the QA app"
    if name == "curl" and _names_from_glob(rest, urls):
        return (  # found in audit: -O --output-dir <config folder> 'https://<host>/{config.json,x}' wrote the config
            "curl names the files of a URL glob ({a,b}, [1-3]) after the glob (-O, -o '#1'): the guard can't read "
            "those names; fetch one URL into one named file, or turn globbing off (-g)"
        )
    return None


CURL_IPV6_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?\[[\w:.%-]*\]", re.I)  # an IPv6 host, which curl doesn't glob


def _names_from_glob(rest, urls):
    """Does curl write a file it names after a URL glob: -O, --remote-name(-all), or an -o/--output template (`#1`),
    for a URL with {a,b} or [1-3] in it, globbing on (no -g)? The guard expands none of those names."""
    shorts, longs, skip = set(), set(), False
    for a in takewhile(lambda x: x != "--", rest):
        if skip:  # the value of the option before it (`-H -g` sends a header)
            skip = False
        elif a.startswith("--"):
            longs.add(a.split("=", 1)[0])
            skip = "=" not in a and _valued(a, HTTP_SHORT_VALUES["curl"])
        elif re.match(r"-[^-]", a):
            for k, c in enumerate(a[1:], 1):
                shorts.add(c)
                if c in HTTP_SHORT_VALUES["curl"]:
                    skip = k == len(a) - 1
                    break
    if ("g" in shorts or "--globoff" in longs) and "--no-globoff" not in longs:
        return False
    named = (
        "O" in shorts
        or {"--remote-name", "--remote-name-all"} & longs
        or any("#" in v for v in _option_values(rest, "o", "--output", HTTP_SHORT_VALUES["curl"]))
    )
    return bool(named) and any(re.search(r"[{\[]", CURL_IPV6_RE.sub("", u)) for u in urls)
