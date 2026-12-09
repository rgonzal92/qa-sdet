"""Redaction of secrets from text, JSON and files: tokens with a recognisable format, credentials in URLs, auth
headers, the values of secret-named JSON keys, and in evidence and logs a secret name's value (`password=…`, `token: …`:
redact_evidence). Nothing here guesses from prose: a sentence that only names a secret ("the password field") stays."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import stat
import time
from pathlib import Path

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager
    from typing import Any

    Held = Callable[[Path], AbstractContextManager[object]]  # a file's write lock (scrub_file)


class _Lazy:
    """A pattern compiled on its first use: compiling them all at import cost every qa-mem call that imports scrub
    about 9 ms, `questions` too, which scrubs nothing (#207). Each method is looked up once, then read as an attribute."""

    def __init__(self, pattern: str, flags: int = 0) -> None:
        self._args = (pattern, flags)

    def __getattr__(self, name: str) -> Any:
        rx = self.__dict__.get("_rx") or re.compile(*self._args)
        self.__dict__["_rx"] = rx
        found = self.__dict__[name] = getattr(rx, name)
        return found


def _lazy(pattern: str, flags: int = 0) -> re.Pattern[str]:
    return _Lazy(pattern, flags)  # type: ignore[return-value]  # a Pattern by every method its readers call


# ---------- redaction: secrets must not reach drafts the user files, or the DB ----------
SECRET_HEADERS = (
    "authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-auth-token|x-csrf-token|"  # noqa: S105 - a pattern of secret names, not a secret
    "x-xsrf-token|x-amz-security-token|x-session-id"
)
# Any name ending in one of these (PRIVATE_TOKEN, secret_key, bearerToken); not 'sid': site/segment IDs.
SECRET_KEYS = (
    "[A-Za-z0-9_-]{0,40}?(?:password(?:[0-9]{1,2}|[ _-]?(?:confirm(?:ation)?|repeat))?|"  # noqa: S105 - a pattern of secret names, not a secret
    "passwd|pwd|passcode|passphrase|secret(?:[ _-]?string)?|token|api[ _-]?key|private[ _-]?key|secret[ _-]?key|"
    "access[ _-]?key|account[ _-]?key|subscription[ _-]?key|session[ _-]?id)"
)  # also 'API key', 'Session ID', numbered Django password1/new_password2, SecretString
_EXACT_SECRET_WORDS = "pass|otp|pin|tokens|credentials|auth"  # noqa: S105 - pattern of key names, not a secret
SECRET_NAMES = (
    rf"{SECRET_HEADERS}|{SECRET_KEYS}|{_EXACT_SECRET_WORDS}|jsessionid|phpsessid|asp\.net_sessionid|jwt|bearer"
)
SECRET_NAME_RE = _lazy(rf"(?i)^({SECRET_NAMES})$")  # a JSON key or header name (evidence text: NAMED_VALUE_RE)
# Keys that also appear in non-secret structured records (counts like {"pass": 5, "tokens": 1200}, Fetch credentials)
_STRING_ONLY_SECRET_KEYS = frozenset({"pass", "tokens", "auth", "credentials"})
_FETCH_CRED_MODES = frozenset({"include", "same-origin", "omit"})
# Connection-string prefix detector (ADO.NET / Azure Storage): only lines with a connection-string attribute mask
# Password=/Pwd=/AccountKey=/SharedAccessKey= in plain redact(), keeping prose rules like "password=Welcome1" intact.
_CONN_PREFIX_RE = _lazy(
    r"(?i)\b(?:Server|Data Source|Database|Initial Catalog|User Id|Uid|"
    r"DefaultEndpointsProtocol|AccountName|Endpoint|SharedAccessKeyName)\s*="
)
_CONN_SECRET_RE = _lazy(
    r"(?i)((?:^|;)\s*(?:Password|Pwd|AccountKey|SharedAccessKey)\s*=\s*)(?!\[REDACTED)[^;'\n\"`\s]+"
)


def _redact_conn_strings(text: str) -> str:
    if not _CONN_PREFIX_RE.search(text):
        return text
    return "\n".join(
        _CONN_SECRET_RE.sub(r"\1[REDACTED]", line) if _CONN_PREFIX_RE.search(line) else line
        for line in text.split("\n")
    )


# Known token shapes, one pattern: each starts with its own literal (`eyJ`, `ghp_`, `AKIA`…), so the engine jumps from
# one to the next; a check in front of each made every one of them try every position (12x slower, CI's 5 s limit)
_TOKEN_RE = _lazy(
    r"(?P<JWT>eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)"
    r"|(?P<AWS_KEY>AKIA[0-9A-Z]{16}\b)"
    r"|(?P<GITHUB_TOKEN>gh[pousr]_[A-Za-z0-9]{30,}\b|github_pat_[A-Za-z0-9_]{30,})"
    r"|(?P<SLACK_TOKEN>xox[abprs]-[A-Za-z0-9-]{10,})"
    r"|(?P<ATLASSIAN_TOKEN>ATATT[A-Za-z0-9_=-]{20,})"
    r"|(?P<SK>sk-[A-Za-z0-9_-]{20,})"
    r"|(?P<API_KEY>(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}\b|AIza[0-9A-Za-z_-]{35}\b"
    r"|SG\.[0-9A-Za-z_-]{16,}\.[0-9A-Za-z_-]{16,}\b)"
    r"|(?P<NPM_TOKEN>npm_[0-9A-Za-z]{30,}\b)"
    r"|(?P<GITLAB_TOKEN>glpat-[A-Za-z0-9_-]{20,})"
)
# Where a token may start: no word character before it, or a percent escape (`%22`, a URL-encoded JSON quote) or a
# JSON string's escape (`\n`, `\u0022`) right before it, whose last character is a word's
_ESCAPE_END = _lazy(r"(?:%[0-9A-Fa-f]{2}|\\[nrtbf]|\\u[0-9A-Fa-f]{4})\Z")


def _token(m: re.Match[str]) -> str:
    text, at, kind = m.group(0), m.start(), m.lastgroup or ""
    before = m.string[max(0, at - 6) : at]
    if (before[-1:].isalnum() or before[-1:] == "_") and not _ESCAPE_END.search(before):
        return text  # inside a word: `keyJabc…`, `task-…`
    if kind == "SK":  # sk-ant-…, sk-proj-…: a digit, and a capital or a long run (a key's random part): CSS classes
        # like sk-folding-cube-container and sk-fading-circle-2-container (#203), words of lower case, stay
        key = re.search(r"\d", text) and (re.search(r"[A-Z]|[A-Za-z0-9_]{16}", text[3:]))
        return "[REDACTED-API-KEY]" if key else text
    return f"[REDACTED-{kind.replace('_', '-')}]"


# A form pair's secret name (`password=…&`, `client_secret=…`): the query rule's names
_FORM_SECRET = (
    rf"(?:{SECRET_KEYS}|pass|auth|sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|"
    r"x-goog-signature|x-goog-credential|jwt|bearer|phpsessid)"
)
# curl's flags that send a header or a form body, case kept (`-D` dumps headers, `-h` is help)
_HEADER_FLAG = r"\s(?:-H|--header)(?:\s+|=)?"
_DATA_FLAG = r"\s(?:-d|--data(?:-raw|-binary|-urlencode|-ascii)?|-F|--form(?:-string)?)(?:\s+|=)?"

# Literal tokens: safe to replace anywhere, including inside code and JSON strings. Each with a text every match of it
# holds ('' none): a text without it is not read by that rule (#206: a 2 MB run file was read 17 times over)
LITERAL_REDACTIONS: list[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str], str]] = [
    (_TOKEN_RE, _token, ""),
    (
        _lazy(r"(?i)(\baws[ _-]?secret[ _-]?(?:access[ _-]?)?key\s*[:=]\s*['\"]?)(?!\[REDACTED)[A-Za-z0-9/+=]{20,}"),
        r"\1[REDACTED]",
        "",
    ),
    # a Java app's URL-rewritten session, a parameter of its path segment (`/orders;jsessionid=…`); a placeholder is
    # none, as in a query (`;jsessionid=${sid}` of a repro spec stays runnable)
    (_lazy(r"(?i)(;jsessionid=)(?!\[REDACTED|<|\$\{|\{|:\w)[^/;?#&\s\"'`]+"), r"\1[REDACTED]", "="),
    _PRIVATE_KEY := (
        _lazy(
            r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----(?:(?:(?!-----BEGIN )[\s\S]){0,20000}?"
            r"-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|(?:\s*[A-Za-z0-9+/=]{16,})*)"
        ),
        "[REDACTED-PRIVATE-KEY]",
        "-----BEGIN",
    ),
    # a token, not a word: "Bearer acknowledgements" in prose stays; short tokens with digits/symbols (6+ chars) mask;
    # a hyphenated word of lower case ("bearer token-based authentication", #203) is prose
    _BEARER := (
        _lazy(
            r"(?i)\b(bearer)(\s+)(?!\[REDACTED|(?-i:[a-z]+(?:-[a-z]+)+)(?![A-Za-z0-9\-._~+/=]))"
            r"(?=[A-Za-z0-9\-._~+/]*[0-9._~+/-])[A-Za-z0-9\-._~+/]{6,}=*"
        ),
        r"\1\2[REDACTED]",
        "",
    ),
    # user:pass@host (allowing `@` inside the password up to the final `@` before the host), or no user (`redis://:pass@`)
    (
        _lazy(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^/\s?#:@\"'`]*:[^/\s?#\"'`]+@"),
        r"\1[REDACTED]@",
        "://",
    ),
    # curl -u / --user credentials, `-uuser:pass` too
    (_lazy(r"(\s(?:(?:-u|--user)(?:\s+|=)|-u)['\"]?[^\s:'\"]+:)[^\s'\"]+"), r"\1[REDACTED]", "-u"),
    # curl -b / --cookie: the cookies it sends (`-b 'sid=…; theme=dark'`); a cookie jar's file name has no `=`
    (_lazy(r"(\s(?:-b|--cookie)(?:\s+|=)?')[^'\n]*=[^'\n]*"), r"\1[REDACTED]", "="),
    (_lazy(r'(\s(?:-b|--cookie)(?:\s+|=)?")(?:[^"\\\n]|\\.)*=(?:[^"\\\n]|\\.)*'), r"\1[REDACTED]", "="),
    (_lazy(r"(\s(?:-b|--cookie)(?:\s+|=)?)[^\s'\"=;]+=[^\s'\"]+"), r"\1[REDACTED]", "="),  # curl -b sid=…
    # a fragment's too (`#access_token=…`: an OAuth implicit flow's redirect). Not ?code=: usually an ordinary value (road/segment codes); an OAuth code is single-use and short-lived
    (
        _lazy(
            # a name masked as a JSON key is masked as a parameter too (reset_token, authToken, client_secret)
            rf"(?i)([?&#](?:{SECRET_KEYS}|pass|auth|sig|signature|"
            r"x-amz-signature|x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential|jwt|bearer|"
            r"phpsessid)=|\b(?:access_token|id_token|api_key|apikey)=)"
            r"(?!\[REDACTED|<|\$\{|\{|:\w)[^&\s\"'`#]+"
        ),
        r"\1[REDACTED]",
        "=",
    ),
    # Leading form-encoded secret pair (`password=hunter2&username=bob`, `client_secret=x&grant_type=...`), at a line's
    # start or a quote's (`--data 'password=…&username=bob'`)
    (
        _lazy(rf"(?im)(?:^|(?<=['\"]))({_FORM_SECRET}=)(?!\[REDACTED|<|\$\{{|\{{|:\w)[^&\s\"'`#]+(?=&)"),
        r"\1[REDACTED]",
        "&",
    ),
    # a form body's first pair after curl's data flag, with no `&` after it (`--data-urlencode 'password=…'`)
    (
        _lazy(rf"({_DATA_FLAG}['\"]?(?i:{_FORM_SECRET})=)(?!\[REDACTED|<|\$\{{|\{{|:\w)[^&\s\"'`#]+"),
        r"\1[REDACTED]",
        "=",
    ),
    # a secret-named header curl sends (`-H 'x-access-token: …'`, `--header "Private-Token: …"`): to its closing quote
    (
        _lazy(rf"({_HEADER_FLAG}'(?i:{SECRET_NAMES})[ \t]*:[ \t]*)(?![ \t]|\[REDACTED)[^'\n]+"),
        r"\1[REDACTED]",
        ":",
    ),
    (
        _lazy(rf'({_HEADER_FLAG}"(?i:{SECRET_NAMES})[ \t]*:[ \t]*)(?![ \t]|\[REDACTED)(?:[^"\\\n]|\\.)+'),
        r"\1[REDACTED]",
        ":",
    ),
    (_lazy(rf"({_HEADER_FLAG}(?i:{SECRET_NAMES})[ \t]*:[ \t]*)(?!\[REDACTED)[^\s'\"]+"), r"\1[REDACTED]", ":"),
    # `?key=` when the value is credential-shaped (has a digit, uppercase, symbol, or >=12 chars); plain `?key=password` stays
    (
        _lazy(
            r"(?i)([?&#]key=)(?!\[REDACTED|<|\$\{|\{|:\w)"
            r"(?=[^&\s\"'`#]*(?:[0-9_./+=-]|[^&\s\"'`#]{12}))[^&\s\"'`#]+"
        ),
        r"\1[REDACTED]",
        "=",
    ),
]
# What can match in a text with no `=`, `:`, `<` or `@` (#206): every other rule needs one of them, a header or a
# secret name its separator, a URL its scheme, a curl flag its pair, so such a string is scrubbed by these alone
_WITHOUT_SEPARATOR = (LITERAL_REDACTIONS[0], _PRIVATE_KEY, _BEARER)
_SEPARATORS = ("=", ":", "<", "@")
# A word every secret, header or key name the named rules read holds (SECRET_NAMES, matched as they are: any case):
# a line holding none has nothing those rules mask, so they read only the lines that hold one (#206). Searched in the
# text in lower case, ten times faster than in any case; the long s and the dotless i, which a pattern in any case reads
# as `s` and `i`, as those. A text whose lower case is longer (a dotted capital I) is searched in any case.
_NAME_HINT = r"pass|pwd|secret|token|key|sess|otp|pin|cred|auth|cookie|jwt|bearer"
_NAME_HINT_RE = _lazy(rf"(?i){_NAME_HINT}")
_NAME_HINT_LOWER_RE = _lazy(_NAME_HINT)


def _name_hints(text: str) -> Iterator[re.Match[str]]:
    low = text.lower().replace("ſ", "s").replace("ı", "i")
    return _NAME_HINT_LOWER_RE.finditer(low) if len(low) == len(text) else _NAME_HINT_RE.finditer(text)


def _on_named_lines(text: str, fn: Callable[[str], str]) -> str:
    """`fn` (rules whose every match is one line's and names a secret) over the lines of `text` that hold a name hint
    only, the rest kept as they are: the same text it gives over the whole, at the cost of the lines that may hold one."""
    out: list[str] = []
    pos = 0
    for m in _name_hints(text):
        if m.start() < pos:
            continue
        start = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.end())
        end = len(text) if end < 0 else end
        out += [text[pos:start], fn(text[start:end])]
        pos = end
    return "".join([*out, text[pos:]]) if out else text


@functools.lru_cache(maxsize=4096)
def _secret_name(k: str) -> bool:
    """SECRET_NAME_RE's word on a JSON key, kept: a request log repeats a few keys thousands of times (#206)."""
    return bool(SECRET_NAME_RE.match(k))


# List-valued headers in JSON/dict text (`"Cookie": ["sid=..."]`): keep valid JSON array syntax
_HEADER_LIST_RE = _lazy(rf'(?im)(["\']?(?:{SECRET_HEADERS})["\']?[ \t]*:[ \t]*\[)([^\]\n]*)(\])')
_QUOTED_ITEM_RE = _lazy(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')


def _redact_header_lists(text: str) -> str:
    def repl(m: re.Match[str]) -> str:
        inner = _QUOTED_ITEM_RE.sub(lambda q: f"{q.group(0)[0]}[REDACTED]{q.group(0)[-1]}", m.group(2))
        return m.group(1) + inner + m.group(3)

    return _HEADER_LIST_RE.sub(repl, text)


# `Authorization: <anything>`: quoted values consume up to their closing unescaped quote; plain headers run to EOL/quote
HEADER_QUOTED_RE = _lazy(
    rf'(?im)\b((?:{SECRET_HEADERS}))\b(["\']?[ \t]*:[ \t]*)(?:("(?:[^"\\\n]|\\.)*")|(\'(?:[^\'\\\n]|\\.)*\')|(\\"(?:[^"\\\n]|\\[^"\n])*\\"))'
)
# a plain header up to where its value starts (never at a quote, a bracket or a backslash: the forms above)
HEADER_RE = _lazy(rf"(?im)\b((?:{SECRET_HEADERS}))\b(\\?[\"']?[ \t]*:[ \t]*)(?!\[REDACTED|[\"'\[\\])(?=[^\s\"'\\\[])")
_QUOTE_RE = _lazy(r"\\[^\n]|[\"'\n]")  # what opens or closes quoted text, and what ends a line
_QUOTES = frozenset(('"', "'", '\\"', "\\'"))  # a quote and its escaped form (a quote inside a JSON string) apart
_LINE_ENDS = frozenset(("\n", "\\n", "\\r"))  # an escaped line break ends a value as a line break does


def _redact_headers(text: str) -> str:
    """Each plain header's value masked whole: to the quote that closes the quoted text its header sits in (a shell
    argument, a JSON string: a quote of a kind left open before the header on its line), else to the end of its line.
    A quote inside the value ends nothing (found by the audit: `Cookie: lang="en"; sid=…` kept the session cookie).
    One pass: a line's quotes are counted as the text is walked, never again for each header on it."""
    out: list[str] = []
    pos = walked = 0
    opened: set[str] = set()  # the kinds of quote open where the header starts
    while m := HEADER_RE.search(text, pos):
        nl = text.rfind("\n", walked, m.start())
        if nl >= 0:  # a new line: nothing is open yet
            walked, opened = nl + 1, set()
        for q in _QUOTE_RE.finditer(text, walked, m.start()):
            if q.group() in _QUOTES:
                opened ^= {q.group()}
        walked = m.start()
        ends = (q.start() for q in _QUOTE_RE.finditer(text, m.end()) if q.group() in _LINE_ENDS or q.group() in opened)
        end = next(ends, len(text))
        if _is_prose(text[m.end() : end]):  # `Authorization: only admins can delete zones` (#203): a sentence
            out.append(text[pos : m.end()])
            pos = m.end()
            continue
        out += [text[pos : m.end()], "[REDACTED]"]
        pos = end
    return "".join([*out, text[pos:]]) if out else text


# A header's value read as a sentence, never a credential (#203): three ordinary words or more (letters, an apostrophe
# or hyphen inside, punctuation after; or a route of lower case, `/zones`), most of them lower case, the first no auth
# scheme. A token's word is longer or holds a digit, a capital inside, a `=`; a scheme's word (`Bearer abc def`) starts
# a credential, whatever follows.
_PROSE_WORD_RE = _lazy(
    r"\(?(?:[A-Za-z][a-z]{0,14}(?:[A-Z][a-z]{1,14})*(?:['’-][A-Za-z][a-z]{0,14})*|/[a-z][a-z0-9/:-]{0,60})[.,;:!?)]*"
)
_AUTH_SCHEMES = frozenset(
    "basic bearer digest negotiate ntlm token hoba mutual vapid oauth apikey key jwt sharedkey ssws gssapi kerberos "
    "aws4-hmac-sha256 scram-sha-1 scram-sha-256".split()
)


def _is_prose(value: str) -> bool:
    words = value.split()
    return (
        len(words) >= 3
        and words[0].lower() not in _AUTH_SCHEMES
        and all(_PROSE_WORD_RE.fullmatch(w) for w in words)
        and 2 * sum(w.strip("().,;:!?'’-").islower() for w in words) > len(words)
    )


# A secret name's value in text, outside a URL (the query rule has those): `password=hunter2`, `token: 9f8c…`,
# `{password: 'correct horse'}`, `PASSWORD='my secret'`, `password: \"hunter2\"`, `**Password:** x`.
# Quoted values run to their closing unescaped quote (so multi-word passphrases and escaped quotes don't leak tails).
_SCHEME = r"(?:bearer|basic|token)[ \t]+"
_COLON_WORD = r"(?:[A-Z]?[a-z]+|[A-Z]+|[A-Za-z]+(?:\.[A-Za-z]+)+)[.,;:!?)]*(?![^\s\"'`&#,;)}\]])"
NAMED_QUOTED_RE = _lazy(
    rf"(?i)(?<![\w/-])((?:{SECRET_NAMES})[\"'`*]{{0,2}}(?:[ \t]*=[ \t]*|[ \t]*:\*{{0,2}}[ \t]*))"
    r'(?:("(?:[^"\\\n]|\\.)+")|(\'(?:[^\'\\\n]|\\.)+\')|(`(?:[^`\\\n]|\\.)+`)|(\\"(?:[^"\\\n]|\\[^"\n])+\\"))'
)
NAMED_VALUE_RE = _lazy(
    rf"(?i)(?<![\w/-])((?:{SECRET_NAMES})[\"'`*]{{0,2}}"
    r"(?:[ \t]*=[ \t]*[\"'`]?|"
    rf"[ \t]*:\*{{0,2}}(?:[ \t]+[\"'`*]{{0,2}}|[\"'`]\*{{0,2}})(?:(?={_SCHEME}[^\s\[])|(?!(?-i:{_COLON_WORD})))))"
    rf"(?!(?:{_SCHEME})?(?:[\[<{{(=>]|\$\{{|:\w))((?:{_SCHEME})?[^\s\"'`&#,;)}}\]*][^\s\"'`&#,;)}}\]]*)"
)
XML_SECRET_RE = _lazy(
    rf"(?i)(<(?:[A-Za-z0-9_-]+:)?(?:{SECRET_NAMES})(?:\s[^>]*)?>)(?!\[REDACTED)([^<\n]+)(</(?:[A-Za-z0-9_-]+:)?(?:{SECRET_NAMES})\s*>)"
)
MULTIPART_SECRET_RE = _lazy(
    rf'(?i)(Content-Disposition:[ \t]*form-data[^\n]*\bname="(?:{SECRET_NAMES})"\r?\n(?:[^\r\n]+\r?\n)*\r?\n)(?!\[REDACTED)([^\r\n]+)'
)


def _redact_named_quoted(m: re.Match[str]) -> str:
    prefix = m.group(1)
    qval = m.group(2) or m.group(3) or m.group(4) or m.group(5) or ""
    if qval.startswith('\\"'):
        inner = qval[2:-2]
        if not inner or inner == "[REDACTED]" or inner.startswith(("<", "${", ":")):
            return m.group(0)
        return f'{prefix}\\"[REDACTED]\\"'
    q = qval[0]
    inner = qval[1:-1]
    if not inner or inner == "[REDACTED]" or inner.startswith(("<", "${", ":")):
        return m.group(0)
    # Keep Fetch API credentials modes and single-word prose like password: 'required' only when non-secret
    if inner in _FETCH_CRED_MODES and prefix.strip().lower().startswith("credentials"):
        return m.group(0)
    return f"{prefix}{q}[REDACTED]{q}"


def _redact_header_quoted(m: re.Match[str]) -> str:
    prefix = m.group(1) + m.group(2)
    qval = m.group(3) or m.group(4) or m.group(5) or ""
    if qval.startswith('\\"'):
        return m.group(0) if qval in ('\\"\\"', '\\"[REDACTED]\\"') else f'{prefix}\\"[REDACTED]\\"'
    q = qval[0]
    return m.group(0) if qval in (f"{q}{q}", f"{q}[REDACTED]{q}") else f"{prefix}{q}[REDACTED]{q}"


def redact_literals(text: str) -> str:
    for pattern, repl, needs in LITERAL_REDACTIONS:
        if needs in text:
            text = pattern.sub(repl, text)
    return _redact_conn_strings(text) if "=" in text else text


def _redact_header_line(line: str) -> str:
    return _redact_headers(HEADER_QUOTED_RE.sub(_redact_header_quoted, _redact_header_lists(line)))


def redact(text: str) -> str:
    """Prose and log text: literal tokens, then the value of an Authorization / Cookie / X-Api-Key style header."""
    return _on_named_lines(redact_literals(text), _redact_header_line)


def _redact_named_line(line: str) -> str:
    return NAMED_VALUE_RE.sub(r"\1[REDACTED]", NAMED_QUOTED_RE.sub(_redact_named_quoted, line))


def redact_evidence(text: str) -> str:
    """Evidence and log text (a console card, an evidence label, a network capture, a signal log, the plugin log):
    redact, JSON key/value & HAR header pairs, quoted/unquoted secret names, XML tags and multipart form fields."""
    out = redact_json_text(redact(text))
    if next(_name_hints(out), None):  # an XML tag's or a form field's name: these two may run over lines
        out = XML_SECRET_RE.sub(r"\1[REDACTED]\3", out)
        out = MULTIPART_SECRET_RE.sub(r"\1[REDACTED]", out)
    return _on_named_lines(out, _redact_named_line)


# `"key": "value"` (or a number) anywhere in text: a JSON body embedded in a request log, even a truncated one
JSON_PAIR_RE = _lazy(r'("([^"\\\n]{1,60})"[ \t]*:[ \t]*)("(?:[^"\\\n]|\\.)*"?|-?\d[\w.+-]*)')
# Escaped JSON pair inside a JSON string (`\"password\": \"hunter2\"`)
ESCAPED_JSON_PAIR_RE = _lazy(r'(\\"([^"\\\n]{1,60})\\"[ \t]*:[ \t]*)(\\"(?:[^"\\\n]|\\[^"\n])*\\"|-?\d[\w.+-]*)')
# HAR/header text objects `{"name": "Cookie", "value": "sid=..."}`
HAR_TEXT_PAIR_RE = _lazy(
    r'(\{"(?:name|key)"[ \t]*:[ \t]*"([^"\\\n]{1,60})"[ \t]*,[ \t]*"value"[ \t]*:[ \t]*)("(?:[^"\\\n]|\\.)*")'
)


def redact_json_text(text: str) -> str:
    """Text that embeds JSON (`requests` output plus request/response bodies): values of secret-named keys, escaped
    JSON-in-string pairs, and HAR `{name, value}` objects, as redact_json does for parsed JSON."""

    def mask(m: re.Match[str]) -> str:
        k, v = m.group(2), m.group(3)
        if not _secret_name(k) or v in ('""', '"[REDACTED]"'):
            return m.group(0)
        if k.lower() in _STRING_ONLY_SECRET_KEYS and not v.startswith('"'):
            return m.group(0)
        if k.lower() == "credentials" and v.strip('"') in _FETCH_CRED_MODES:
            return m.group(0)
        if k.lower() == "pass" and v.strip('"').lower() in ("pass", "passed"):
            return m.group(0)
        return m.group(1) + '"[REDACTED]"'

    def mask_esc(m: re.Match[str]) -> str:
        k, v = m.group(2), m.group(3)
        if not _secret_name(k) or v in ('\\"\\"', '\\"[REDACTED]\\"'):
            return m.group(0)
        if k.lower() in _STRING_ONLY_SECRET_KEYS and not v.startswith('\\"'):
            return m.group(0)
        return m.group(1) + '\\"[REDACTED]\\"'

    def mask_har(m: re.Match[str]) -> str:
        if not _secret_name(m.group(2)) or m.group(3) in ('""', '"[REDACTED]"'):
            return m.group(0)
        return m.group(1) + '"[REDACTED]"'

    def line(text: str) -> str:  # each pair is one line's, and its key a secret's name
        return JSON_PAIR_RE.sub(mask, ESCAPED_JSON_PAIR_RE.sub(mask_esc, HAR_TEXT_PAIR_RE.sub(mask_har, text)))

    return _on_named_lines(text, line) if ":" in text else text


def _redactable(v: object, key: str = "") -> bool:
    if v is None or isinstance(v, bool) or v == "":
        return False
    kl = key.lower()
    if kl in _STRING_ONLY_SECRET_KEYS:
        if isinstance(v, (int, float, dict)):
            return False
        if isinstance(v, list):
            return False  # list elements handled selectively below or via recursion
        if isinstance(v, str):
            if kl == "credentials" and v in _FETCH_CRED_MODES:
                return False
            if kl == "pass" and v.lower() in ("pass", "passed"):
                return False
    return True


_SURROGATE_RE = _lazy(r"[\ud800-\udfff]")


def _redact_json_str(s: str, *, keep_surrogates: bool = False) -> str:
    """Scrub a JSON string value; if it is itself a JSON-encoded object/array (HAR postData/response text, `"body"`),
    recursively scrub its parsed JSON structure and re-serialize if anything changed (falling back to JSON-text
    redaction when a JSON string is truncated or malformed). Any other string gets JSON-text redaction too: a body it
    quotes (`answers 200 {"accessToken": "…"}`)."""
    if not keep_surrogates:
        s = _SURROGATE_RE.sub("\ufffd", s)
    stripped = s.strip()
    if stripped and stripped[0] in "{[":
        try:
            inner = json.loads(stripped)
        except (ValueError, RecursionError):
            return redact_json_text(redact(s))
        if isinstance(inner, (dict, list)):
            clean_inner = redact_json(inner, keep_surrogates=keep_surrogates)
            if clean_inner != inner:
                try:
                    return json.dumps(clean_inner, ensure_ascii=False, allow_nan=False)
                except ValueError:
                    return redact_json_text(redact(s))
            return s
    if not any(c in s for c in _SEPARATORS):  # most of a run file's texts: three rules can match, not thirty (#206)
        for pattern, repl, needs in _WITHOUT_SEPARATOR:
            if needs in s:
                s = pattern.sub(repl, s)
        return s
    return redact_json_text(redact(s))


def redact_json(obj: Any, *, keep_surrogates: bool = False) -> Any:  # any parsed JSON in, the same shape out
    """Structured: values of secret-named keys (and HAR-style {name, value} headers, plus JSON-encoded string bodies)
    become "[REDACTED]". Lone UTF-16 surrogates are replaced with U+FFFD for SQLite safety unless `keep_surrogates`."""
    if isinstance(obj, dict):
        label = obj.get("name") if isinstance(obj.get("name"), str) else obj.get("key")  # {name|key: …, value: …}
        named = isinstance(label, str) and "value" in obj and SECRET_NAME_RE.match(label)
        out: dict[Any, Any] = {}
        for k, v in obj.items():
            if (
                isinstance(k, str) and k.lower() == "cookies" and isinstance(v, (list, dict))
            ):  # a cookie jar: every value
                hide = lambda x: "[REDACTED]" if _redactable(x) else x
                out[k] = (
                    {n: hide(x) for n, x in v.items()}
                    if isinstance(v, dict)
                    else [
                        {**redact_json(c, keep_surrogates=keep_surrogates), "value": hide(c["value"])}
                        if isinstance(c, dict) and "value" in c
                        else redact_json(c, keep_surrogates=keep_surrogates)
                        for c in v
                    ]
                )
                continue
            if (
                isinstance(k, str)
                and k.lower() == "tokens"
                and isinstance(v, list)
                and all(isinstance(x, str) for x in v)
            ):
                out[k] = ["[REDACTED]" if x else x for x in v]
                continue
            secret = (isinstance(k, str) and SECRET_NAME_RE.match(k)) or (named and k == "value")
            if secret and isinstance(k, str) and _redactable(v, k if not named else (label or "")):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_json(v, keep_surrogates=keep_surrogates)
        return out
    if isinstance(obj, list):
        if (
            len(obj) == 2
            and isinstance(obj[0], str)
            and isinstance(obj[1], str)
            and obj[1]
            and SECRET_NAME_RE.match(obj[0])
            and _redactable(obj[1], obj[0])
        ):
            return [obj[0], "[REDACTED]"]  # a header as a [name, value] pair
        return [redact_json(v, keep_surrogates=keep_surrogates) for v in obj]
    return _redact_json_str(obj, keep_surrogates=keep_surrogates) if isinstance(obj, str) else obj


PROSE_SUFFIXES = {".md", ".txt", ".log", ".html", ".htm", ".yml", ".yaml", ".csv"}
JSON_SUFFIXES = {".json", ".har"}
CODE_SUFFIXES = {".ts", ".js", ".mjs", ".cjs", ".py"}
BINARY_MEDIA_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".webm",
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
    ".ico",
    ".bmp",
}
SCRUBBABLE_SUFFIXES = PROSE_SUFFIXES | JSON_SUFFIXES | CODE_SUFFIXES


def scrub_file(f: Path, held: Held | None = None) -> str:
    """Redact secrets in the file in place. `held`: the lock a file's write goes under (ingest gives
    run_folder.write_lock: a run file's, as every writer of it takes); scrub imports no other qa_sdet module. Returns
    the sha1 of a JSON file's bytes as it left them clean, else '' (_scrub_file)."""
    with contextlib.ExitStack() as stack:
        if held is not None:
            try:
                stack.enter_context(held(f))
            except OSError:
                return ""  # no lock to take (a link planted in its place): left as it is, never written unlocked
        return _scrub_file(f)
    return ""  # an exit the lock's context swallowed: nothing vouched for


LENIENT_SUFFIXES = {".txt", ".log"}  # network captures, signal logs: a body's stray byte must not stop the scrub


def _read(f: Path) -> str:
    """A text file as the scrub reads it: UTF-8, a byte order mark dropped. A network capture or log keeps a byte that
    isn't UTF-8 as a lone surrogate (surrogateescape): the rest is scrubbed and the byte written back as it was.
    Raises OSError, UnicodeDecodeError."""
    lenient = f.suffix.lower() in LENIENT_SUFFIXES
    return f.read_text(encoding="utf-8-sig", errors="surrogateescape" if lenient else "strict")


def scrubbable(f: Path) -> bool:
    """Whether scrub_file can read `f` as its kind, so what it sends on is scrubbed: True for known binary media
    (images/videos) and readable files of PROSE/JSON/CODE suffixes; False for unknown suffixes (.xml, .tsv, no suffix)
    and unreadable/malformed text or JSON files so unscrubbed text is never offered as a Jira attachment (#153)."""
    suf = f.suffix.lower()
    if suf in BINARY_MEDIA_SUFFIXES:
        return True
    if suf not in SCRUBBABLE_SUFFIXES:
        return False
    try:
        text = _read(f)
        if suf in JSON_SUFFIXES:
            json.loads(text)
    except (OSError, ValueError, RecursionError):  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        return False
    return True


def _sha1(data: bytes) -> str:
    import hashlib  # here: only a JSON file's scrub says what it left

    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def _scrub_file(f: Path) -> str:
    """The sha1 of a JSON file's bytes as the scrub left them clean (ingest reads those without redacting them again:
    #206), else ''."""
    suf, raw = f.suffix.lower(), b""
    try:
        before = f.stat()
        if suf in JSON_SUFFIXES:  # its bytes as read: what it leaves unchanged is vouched for by their sha1
            raw = f.read_bytes()
            text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")  # as _read gives it
        else:
            text = _read(f)
    except (OSError, UnicodeDecodeError):
        return ""
    same = lambda a: (a.st_ino, a.st_size, a.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    if suf in JSON_SUFFIXES:
        repeated: list[bool] = []  # a key written twice: the parsed object holds only its last value

        def pairs(ps: list[tuple[str, Any]]) -> dict[str, Any]:
            d = dict(ps)
            if len(d) != len(ps):
                repeated.append(True)
            return d

        try:
            obj = json.loads(text, object_pairs_hook=pairs)
        except (ValueError, RecursionError):
            return ""  # leave unparseable JSON as is rather than corrupt it (ingest parks it with a message)
        clean_obj = redact_json(obj, keep_surrogates=True)
        # a repeated key's earlier value is in the text alone, unseen by the scrub: the file as every reader parses it
        same_text = clean_obj == obj and not repeated
        if same_text:
            clean = text
        else:
            has_surrogate = any(0xD800 <= ord(c) <= 0xDFFF for c in json.dumps(clean_obj, ensure_ascii=False))
            try:
                clean = json.dumps(clean_obj, indent=2, ensure_ascii=has_surrogate, allow_nan=False) + "\n"
            except ValueError:  # non-finite float (e.g. 1e400): scrub in place as JSON text so strict JSON stays valid
                clean = redact_json_text(redact(text))
    elif suf in CODE_SUFFIXES:
        clean = redact_literals(text)  # repro specs must stay runnable
    else:
        # a signal log, or a text capture in evidence/ (not a Jira comment, a draft or a report): redact_evidence
        evidence_text = suf == ".log" or (f.parent.name == "evidence" and suf in PROSE_SUFFIXES)
        clean = redact_evidence(text) if evidence_text else redact(text)
        if suf in {".txt", ".log", ".md"} or evidence_text:  # a bug draft or evidence text may quote a request body too
            clean = redact_json_text(clean)
    if clean == text:
        return _sha1(raw) if suf in JSON_SUFFIXES else ""
    import tempfile  # here: only a file the scrub changes is written (start-up time of every other call: #207)

    st = f.stat()
    # write + rename: a hook killed mid-write can't leave a truncated draft; a fresh temp file (O_EXCL), so a
    # planted .<name>.scrub link can't redirect the write outside qa-out
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f".{f.name}.", suffix=".scrub")
    lenient = suf in LENIENT_SUFFIXES  # its stray bytes back as they were
    data = clean.encode("utf-8", errors="surrogateescape" if lenient else "replace")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, st.st_mode & 0o7777)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))  # keep the run's finish time for late-ingest ordering
        if not same(f.stat()):  # an explorer rewrote it meanwhile: keep its write, the next hook scrubs that
            Path(tmp).unlink()
            return ""
        os.replace(tmp, f)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return _sha1(data) if suf in JSON_SUFFIXES else ""


def scrub_tree(root: Path, budget: float = 4.0, stamp: Path | None = None, held: Held | None = None) -> set[str]:
    """Scrub text files under root (a project's qa-out) changed since the last scrub (also folders without a run
    file), oldest first,
    for at most `budget` seconds per call: a large backlog (an upgrade, weeks of runs) must not push the Stop hook
    past its timeout, which would leave the stamp unwritten and stall every turn. The stamp is the start time of the
    last complete pass, or "<mtime> <path>" of the last file done when a pass stopped early (an exact cursor: a copied
    qa-out has thousands of files with one mtime). `stamp`: where it is kept, root/.scrubbed unless given; `held`: as
    scrub_file's. Returns the sha1s of the JSON files' bytes this pass left clean (scrub_file)."""
    import tempfile  # here: only the hook's pass writes the stamp (start-up time of every other call: #207)

    stamp = root / ".scrubbed" if stamp is None else stamp
    clean: set[str] = set()
    try:
        stamped, _, cursor = stamp.read_text(encoding="utf-8").partition(" ")
        since = float(stamped)
    except (OSError, ValueError):
        since, cursor = 0.0, ""
    started = time.time()
    todo: list[tuple[float, str]] = []
    suffixes = PROSE_SUFFIXES | JSON_SUFFIXES | CODE_SUFFIXES
    for folder, _, names in os.walk(
        root
    ):  # no stat for folders, images or other files this never scrubs (sorted below)
        for name in names:
            # Path.suffix is '' or the text from the last dot: most names (images) fail the cheap test first
            dot = name.rfind(".")
            if dot < 0 or name[dot:].lower() not in suffixes or Path(name).suffix.lower() not in suffixes:
                continue
            f = os.path.join(folder, name)
            try:
                st = os.lstat(f)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):  # not a symlink, fifo or socket
                # ctime too: a draft copied in with its old mtime (cp -a, a restored backup) is new here
                key = (max(st.st_mtime, st.st_ctime), f)
                if (key > (since, cursor) if cursor else key[0] >= since - 2) and st.st_size < 20_000_000:
                    todo.append(key)
    todo.sort()
    done: tuple[float, str] | None = None
    for mtime, name in todo:
        if done is not None and time.time() - started > budget:
            break
        try:
            if sha1 := scrub_file(Path(name), held):
                clean.add(sha1)
        except (OSError, RecursionError, UnicodeError):  # one odd file must not stop every ingest
            pass
        done = (mtime, name)
    else:
        done = None  # the whole backlog: the next pass starts from this one's start time
    try:
        fd, tmp = tempfile.mkstemp(dir=stamp.parent, prefix=".scrubbed.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as fh:
                fh.write(f"{done[0]} {done[1]}" if done else str(started))
            # not a vulnerability (S2612): a normal file mode for reports and stamps; the DB and browser profile folders are 0700
            os.chmod(tmp, 0o644)  # NOSONAR
            os.replace(tmp, stamp)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError:
        pass
    return clean
