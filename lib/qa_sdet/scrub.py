"""Redaction of secrets from text, JSON and files: tokens with a recognisable format, credentials in URLs, auth
headers, the values of secret-named JSON keys, and in evidence and logs a secret name's value (`password=…`, `token: …`:
redact_evidence). Nothing here guesses from prose: a sentence that only names a secret ("the password field") stays."""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from typing import Any

    Held = Callable[[Path], AbstractContextManager[object]]  # a file's write lock (scrub_file)

# ---------- redaction: secrets must not reach drafts the user files, or the DB ----------
SECRET_HEADERS = (
    "authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-auth-token|x-csrf-token|"  # noqa: S105 - a pattern of secret names, not a secret
    "x-xsrf-token|x-amz-security-token"
)
# Any name ending in one of these (PRIVATE_TOKEN, secret_key, bearerToken); not 'sid': site/segment IDs.
SECRET_KEYS = (
    "[A-Za-z0-9_-]{0,40}?(?:password|passwd|pwd|secret|token|api[ _-]?key|private[ _-]?key|secret[ _-]?key|"  # noqa: S105 - a pattern of secret names, not a secret
    "access[ _-]?key|account[ _-]?key|subscription[ _-]?key|session[ _-]?id|"
    "password[ _-]?(?:confirm(?:ation)?|repeat))"  # a form posts the password twice: password_confirmation
)  # also 'API key', 'Session ID'
SECRET_NAMES = rf"{SECRET_HEADERS}|{SECRET_KEYS}|jsessionid|phpsessid|asp\.net_sessionid|jwt|bearer"
SECRET_NAME_RE = re.compile(rf"(?i)^({SECRET_NAMES})$")  # a JSON key or header name (evidence text: NAMED_VALUE_RE)
# Literal tokens: safe to replace anywhere, including inside code and JSON strings.
LITERAL_REDACTIONS: list[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]] = [
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "[REDACTED-JWT]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED-AWS-KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "[REDACTED-GITHUB-TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), "[REDACTED-GITHUB-TOKEN]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "[REDACTED-SLACK-TOKEN]"),
    (re.compile(r"\bATATT[A-Za-z0-9_=-]{20,}"), "[REDACTED-ATLASSIAN-TOKEN]"),
    # sk-ant-…, sk-proj-…: a digit somewhere, so CSS classes like sk-folding-cube-container stay
    (
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
        lambda m: "[REDACTED-API-KEY]" if re.search(r"\d", m.group(0)) else m.group(0),
    ),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"), "[REDACTED-GITLAB-TOKEN]"),
    # a Java app's URL-rewritten session, a parameter of its path segment (`/orders;jsessionid=…`); a placeholder is
    # none, as in a query (`;jsessionid=${sid}` of a repro spec stays runnable)
    (re.compile(r"(?i)(;jsessionid=)(?!\[REDACTED|<|\$\{|\{|:\w)[^/;?#&\s\"'`]+"), r"\1[REDACTED]"),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?:(?!-----BEGIN )[\s\S]){0,20000}?-----END [A-Z ]*PRIVATE KEY-----|"
            r"(?:\s*[A-Za-z0-9+/=]{16,})*)"
        ),
        "[REDACTED-PRIVATE-KEY]",
    ),
    # a token, not a word: "Bearer acknowledgements" in prose stays
    (
        re.compile(r"(?i)\b(bearer)(\s+)(?!\[REDACTED)(?=[A-Za-z0-9\-._~+/]*[0-9._~+/-])[A-Za-z0-9\-._~+/]{16,}=*"),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^/\s?#:@\"'`]*:[^/\s?#@\"'`]+@"),
        r"\1[REDACTED]@",
    ),  # user:pass@host
    # a fragment's too (`#access_token=…`: an OAuth implicit flow's redirect). Not ?code=: usually an ordinary value (road/segment codes); an OAuth code is single-use and short-lived
    (
        re.compile(
            # a name masked as a JSON key is masked as a parameter too (reset_token, authToken, client_secret)
            rf"(?i)([?&#](?:{SECRET_KEYS}|sig|signature|"
            r"x-amz-signature|x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential)=|"
            r"\b(?:access_token|id_token|api_key|apikey)=)"  # also outside a URL: `GET /x api_key=…`, `export API_KEY=…`
            r"(?!\[REDACTED|<|\$\{|\{|:\w)[^&\s\"'`#]+"
        ),
        r"\1[REDACTED]",
    ),
]
# `Authorization: <anything>`: up to the end of the line or the next quote, the value is the credential
HEADER_RE = re.compile(
    rf"(?im)\b((?:{SECRET_HEADERS}))\b(\\?[\"']?[ \t]*:[ \t]*\\?[\"']?)(?!\[REDACTED)([^\s\"'\\][^\n\"'\\]*)"
)
# A secret name's value in text, outside a URL (the query rule has those): `password=hunter2`, `token: 9f8c…`,
# `{password: 'x'}`, `**Password:** x`, up to a space, quote, `&`, `#`, `,`, `;` or closing bracket, an auth scheme
# with it (`authorization=Token <credential>`). Not a placeholder (`<…>`, `${…}`, `[…]`, `:id`), an operator
# (`token == null`, `token => …`) or `***`; after a colon, a space or quote first (`#password:nth-child(2)` is a
# locator) and not a word or a dotted name: prose and code ("Password: required", "password: this.form.value.password").
# Not a name inside a longer one (password_hint) or a path's (/oauth/token).
_SCHEME = r"(?:bearer|basic|token)[ \t]+"
_COLON_WORD = r"(?:[A-Z]?[a-z]+|[A-Z]+|[A-Za-z]+(?:\.[A-Za-z]+)+)[.,;:!?)]*(?![^\s\"'`&#,;)}\]])"
NAMED_VALUE_RE = re.compile(
    rf"(?i)(?<![\w/-])((?:{SECRET_NAMES})[\"'`*]{{0,2}}"
    r"(?:[ \t]*=[ \t]*[\"'`]?|"
    rf"[ \t]*:\*{{0,2}}(?:[ \t]+[\"'`*]{{0,2}}|[\"'`]\*{{0,2}})(?:(?={_SCHEME}[^\s\[])|(?!(?-i:{_COLON_WORD})))))"
    rf"(?!(?:{_SCHEME})?(?:[\[<{{(=>]|\$\{{|:\w))((?:{_SCHEME})?[^\s\"'`&#,;)}}\]*][^\s\"'`&#,;)}}\]]*)"
)


def redact_literals(text: str) -> str:
    for pattern, repl in LITERAL_REDACTIONS:
        text = pattern.sub(repl, text)
    return text


def redact(text: str) -> str:
    """Prose and log text: literal tokens, then the value of an Authorization / Cookie / X-Api-Key style header."""
    return HEADER_RE.sub(lambda m: m.group(1) + m.group(2) + "[REDACTED]", redact_literals(text))


def redact_evidence(text: str) -> str:
    """Evidence and log text (a console card, an evidence label, a network capture, a signal log, the plugin log):
    redact, then a secret name's value (`password=…`, NAMED_VALUE_RE). Plans, briefs, memory and a bug's symptom keep
    redact alone: a rule there ("Password: 8-64 characters") is the app's, and a bug's hash must not change."""
    return NAMED_VALUE_RE.sub(r"\1[REDACTED]", redact(text))


# `"key": "value"` (or a number) anywhere in text: a JSON body embedded in a request log, even a truncated one
JSON_PAIR_RE = re.compile(r'("([^"\\\n]{1,60})"[ \t]*:[ \t]*)("(?:[^"\\\n]|\\.)*"?|-?\d[\w.+-]*)')


def redact_json_text(text: str) -> str:
    """Text that embeds JSON (`requests` output plus request/response bodies): values of secret-named keys, as
    redact_json does for parsed JSON. An object or array under a secret key is left; its own keys are still checked."""

    def mask(m: re.Match[str]) -> str:
        v = m.group(3)
        if not SECRET_NAME_RE.match(m.group(2)) or v in ('""', '"[REDACTED]"'):
            return m.group(0)
        return m.group(1) + '"[REDACTED]"'

    return JSON_PAIR_RE.sub(mask, text)


def _redactable(v: object) -> bool:
    return not (v is None or isinstance(v, bool) or v == "")


def redact_json(obj: Any) -> Any:  # any parsed JSON in, the same shape out
    """Structured: values of secret-named keys (and HAR-style {name, value} headers) become "[REDACTED]"."""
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
                        {**redact_json(c), "value": hide(c["value"])}
                        if isinstance(c, dict) and "value" in c
                        else redact_json(c)
                        for c in v
                    ]
                )
                continue
            secret = (isinstance(k, str) and SECRET_NAME_RE.match(k)) or (named and k == "value")
            out[k] = "[REDACTED]" if secret and _redactable(v) else redact_json(v)
        return out
    if isinstance(obj, list):
        if (
            len(obj) == 2
            and isinstance(obj[0], str)
            and isinstance(obj[1], str)
            and obj[1]
            and SECRET_NAME_RE.match(obj[0])
        ):
            return [obj[0], "[REDACTED]"]  # a header as a [name, value] pair
        return [redact_json(v) for v in obj]
    return redact(obj.encode("utf-8", "surrogatepass").decode("utf-8", "replace")) if isinstance(obj, str) else obj


PROSE_SUFFIXES = {".md", ".txt", ".log", ".html", ".htm", ".yml", ".yaml", ".csv"}
JSON_SUFFIXES = {".json", ".har"}
CODE_SUFFIXES = {".ts", ".js", ".mjs", ".cjs", ".py"}


def scrub_file(f: Path, held: Held | None = None) -> None:
    """Redact secrets in the file in place. `held`: the lock a file's write goes under (ingest gives
    run_folder.write_lock: a run file's, as every writer of it takes); scrub imports no other qa_sdet module."""
    with contextlib.ExitStack() as stack:
        if held is not None:
            try:
                stack.enter_context(held(f))
            except OSError:
                return  # no lock to take (a link planted in its place): left as it is, never written unlocked
        _scrub_file(f)


LENIENT_SUFFIXES = {".txt", ".log"}  # network captures, signal logs: a body's stray byte must not stop the scrub


def _read(f: Path) -> str:
    """A text file as the scrub reads it: UTF-8, a byte order mark dropped. A network capture or log keeps a byte that
    isn't UTF-8 as a lone surrogate (surrogateescape): the rest is scrubbed and the byte written back as it was.
    Raises OSError, UnicodeDecodeError."""
    lenient = f.suffix.lower() in LENIENT_SUFFIXES
    return f.read_text(encoding="utf-8-sig", errors="surrogateescape" if lenient else "strict")


def scrubbable(f: Path) -> bool:
    """Whether scrub_file can read `f` as its kind, so what it sends on is scrubbed: False for a text file it leaves as
    it is (not UTF-8, JSON that doesn't parse, unreadable); True for a file of another kind (an image, a video), which
    is not the scrub's."""
    suf = f.suffix.lower()
    if suf not in PROSE_SUFFIXES | JSON_SUFFIXES | CODE_SUFFIXES:
        return True
    try:
        text = _read(f)
        if suf in JSON_SUFFIXES:
            json.loads(text)
    except (OSError, ValueError, RecursionError):  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        return False
    return True


def _scrub_file(f: Path) -> None:
    try:
        before = f.stat()
        text = _read(f)
    except (OSError, UnicodeDecodeError):
        return
    same = lambda a: (a.st_ino, a.st_size, a.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    suf = f.suffix.lower()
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
            return  # leave unparseable JSON as is rather than corrupt it (ingest parks it with a message)
        clean_obj = redact_json(obj)
        # a repeated key's earlier value is in the text alone, unseen by the scrub: the file as every reader parses it
        same_text = clean_obj == obj and not repeated
        clean = text if same_text else json.dumps(clean_obj, indent=2, ensure_ascii=False) + "\n"
    elif suf in CODE_SUFFIXES:
        clean = redact_literals(text)  # repro specs must stay runnable
    else:
        # a signal log, or a network capture in evidence/ (not a Jira comment, a draft or a report): redact_evidence
        evidence_text = suf == ".log" or (suf == ".txt" and f.parent.name == "evidence")
        clean = redact_evidence(text) if evidence_text else redact(text)
        if suf in {".txt", ".log", ".md"}:  # a bug draft (the Jira description) may quote a request body too
            clean = redact_json_text(clean)
    if clean != text:
        st = f.stat()
        # write + rename: a hook killed mid-write can't leave a truncated draft; a fresh temp file (O_EXCL), so a
        # planted .<name>.scrub link can't redirect the write outside qa-out
        fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f".{f.name}.", suffix=".scrub")
        try:
            lenient = suf in LENIENT_SUFFIXES  # its stray bytes back as they were
            with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape" if lenient else "replace") as fh:
                fh.write(clean)
            os.chmod(tmp, st.st_mode & 0o7777)
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))  # keep the run's finish time for late-ingest ordering
            if not same(f.stat()):  # an explorer rewrote it meanwhile: keep its write, the next hook scrubs that
                Path(tmp).unlink()
                return
            os.replace(tmp, f)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def scrub_tree(root: Path, budget: float = 4.0, stamp: Path | None = None, held: Held | None = None) -> None:
    """Scrub text files under root (a project's qa-out) changed since the last scrub (also folders without a run
    file), oldest first,
    for at most `budget` seconds per call: a large backlog (an upgrade, weeks of runs) must not push the Stop hook
    past its timeout, which would leave the stamp unwritten and stall every turn. The stamp is the start time of the
    last complete pass, or "<mtime> <path>" of the last file done when a pass stopped early (an exact cursor: a copied
    qa-out has thousands of files with one mtime). `stamp`: where it is kept, root/.scrubbed unless given; `held`: as
    scrub_file's."""
    stamp = root / ".scrubbed" if stamp is None else stamp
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
            scrub_file(Path(name), held)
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
