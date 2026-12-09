"""The guard's records: masked denials, holds and errors in the plugin log, and an explorer's request line in the call
trace."""

import functools
import json
import os
import re
import stat
import time
from pathlib import Path

import guard_paths


@functools.cache
def _masks():
    """The secret shapes mask() hides, compiled on first use: an approved call writes no log and never needs them.
    Kept in lockstep with lib/qa_sdet/scrub.py and plugin_log.py (tests/test_guard.py LibMirrorsGuard)."""
    header_names = (
        "authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-auth-token|x-csrf-token|"
        "x-xsrf-token|x-amz-security-token|x-session-id"
    )
    key_names = (
        r"[A-Za-z0-9_-]{0,40}?(?:password(?:[0-9]{1,2}|[ _-]?(?:confirm(?:ation)?|repeat))?|"
        r"passwd|pwd|passcode|passphrase|secret(?:[ _-]?string)?|token|api[ _-]?key|private[ _-]?key|"
        r"secret[ _-]?key|access[ _-]?key|account[ _-]?key|subscription[ _-]?key|session[ _-]?id)"
    )
    exact_names = r"pass|otp|pin|tokens|credentials|auth|jsessionid|phpsessid|asp\.net_sessionid|jwt|bearer"
    all_names = rf"{header_names}|{key_names}|{exact_names}"
    return [
        # Headers (quoted or unquoted, including `'Authorization': 'Token ...'`, `proxy-authorization`, `X-Session-Id`)
        (
            re.compile(
                rf'(?i)\b({header_names})\b(["\']?\s*[:=]\s*)(?:"(?:[^"\\\n]|\\.)+"|\'(?:[^\'\\\n]|\\.)+\'|\\"(?:[^"\\\n]|\\[^"\n])+\\")'
            ),
            lambda m: (
                m.group(1)
                + m.group(2)
                + ('\\"[masked]\\"' if m.group(0).endswith('\\"') else f"{m.group(0)[-1]}[masked]{m.group(0)[-1]}")
            ),
        ),
        # A plain header, up to where its value starts: _plain_header masks the value whole
        (
            re.compile(r"(?i)\b(cookie|set-cookie)\b(\\?['\"]?\s*:\s*\\?['\"]?)(?![ \t]*\[masked)(?=[^'\"\\\n])"),
            functools.partial(_plain_header),
        ),
        (
            re.compile(
                rf"(?i)\b({header_names})\b(\\?['\"]?\s*[:=]\s*\\?['\"]?)(?![ \t]*\[masked)(?:(?:bearer|basic|token)\s+)?(?=[^'\"\\\n&;])"
            ),
            functools.partial(_plain_header, stops="&;"),  # a form value's end too (`authorization=…&next=1`)
        ),
        (re.compile(r"(?i)\b(bearer|basic)\s+(?!\[masked)[\w.~+/=-]+"), r"\1 [masked]"),
        # Quoted values for any secret name (handles multi-word passphrases and escaped quotes: PASSWORD='my secret ...')
        (
            re.compile(
                rf'(?i)(?<![\w/-])((?:{all_names})["\'`*]{{0,2}}\s*[=:]\s*)'
                r'(?:"(?:[^"\\\n]|\\.)+"|\'(?:[^\'\\\n]|\\.)+\'|\\"(?:[^"\\\n]|\\[^"\n])+\\")'
            ),
            lambda m: (
                m.group(0)
                if "[masked]" in m.group(0)
                else m.group(1)
                + ('\\"[masked]\\"' if m.group(0).endswith('\\"') else f"{m.group(0)[-1]}[masked]{m.group(0)[-1]}")
            ),
        ),
        # Unquoted values for secret names (`export JWT=...`, `export SESSION_ID=...`, `password1=...`, `document.cookie=...`)
        (
            re.compile(
                rf"(?i)(?<![\w/-])((?:{key_names}|jwt|session[_-]?id|document\.cookie|pass|passcode|passphrase|otp|credentials)"
                r"\\?['\"]?\s*[=:]\s*\\?['\"]?)(?!\[masked|<|\$\{|\{|:\w)[^\s'\"&\\;]+"
            ),
            r"\1[masked]",
        ),
        (re.compile(r"(\s(?:-b|--cookie)(?:\s+|=)?')[^'\n]*=[^'\n]*"), r"\1[masked]"),
        (re.compile(r'(\s(?:-b|--cookie)(?:\s+|=)?")(?:[^"\\\n]|\\.)*=(?:[^"\\\n]|\\.)*'), r"\1[masked]"),
        (re.compile(r"(\s(?:-b|--cookie)(?:\s+|=)?)[^\s'\"=;]+=[^\s'\"]+"), r"\1[masked]"),  # curl -b sid=…
        (
            re.compile(r"(?i)(\s--?[\w-]*(?:token|password|passwd|secret|api[_-]?key)\s+['\"]?)[^\s'\"]+"),
            r"\1[masked]",
        ),  # --password x
        (
            re.compile(r"(\s(?:-u|--user)(?:\s+|=)['\"]?[^\s:'\"]+:|\s-u[^\s:'\"-][^\s:'\"]*:)[^\s'\"]+"),
            r"\1[masked]",
        ),  # curl -u user:pass, -uuser:pass
        # URL credentials (including `@` inside the password)
        (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^/\s?#:@\"'`]*:[^/\s?#\"'`]+@"), r"\1[masked]@"),
        # Java URL-rewritten `;jsessionid=...`
        (re.compile(r"(?i)(;jsessionid=)(?!\[masked|<|\$\{|\{|:\w)[^/;?#&\s\"'`]+"), r"\1[masked]"),
        # AWS secret access key
        (
            re.compile(
                r"(?i)(\baws[ _-]?secret[ _-]?(?:access[ _-]?)?key\s*[:=]\s*['\"]?)(?!\[masked)[A-Za-z0-9/+=]{20,}"
            ),
            r"\1[masked]",
        ),
        # Known token shapes anywhere (lib/qa_sdet/scrub.py LITERAL_REDACTIONS)
        (
            re.compile(
                # after `%22` or a JSON string's `\n` too, as lib's `_JWT_START`
                r"(?:(?<!\w)|(?<=%[0-9A-Fa-f]{2})|(?<=\\[nrtbf])|(?<=\\u[0-9A-Fa-f]{4}))"
                r"(?:eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*|AKIA[0-9A-Z]{16}\b|gh[pousr]_[A-Za-z0-9]{30,}\b|github_pat_\w{30,}"
                r"|xox[abprs]-[A-Za-z0-9-]{10,}|ATATT[\w=-]{20,}|glpat-[\w-]{20,}|sk-(?=[A-Za-z_-]*\d)[\w-]{20,}"
                r"|(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}\b|AIza[0-9A-Za-z_-]{35}\b|npm_[0-9A-Za-z]{30,}\b"
                r"|SG\.[0-9A-Za-z_-]{16,}\.[0-9A-Za-z_-]{16,}\b)"
            ),
            "[masked]",
        ),
        # Private key blocks (including PGP PRIVATE KEY BLOCK)
        (
            re.compile(
                r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----(?:(?:(?!-----BEGIN )[\s\S]){0,20000}?"
                r"-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|(?:\s*[A-Za-z0-9+/=]{16,})*)"
            ),
            "[masked]",
        ),
        # Secret query and fragment parameters (`?jwt=`, `#sig=`, `?bearer=`, `?phpsessid=`, `?pass=`, `?auth=`, …)
        (
            re.compile(
                rf"(?i)([?&#](?:{key_names}|pass|auth|sig|signature|x-amz-signature|x-amz-credential|"
                r"x-amz-security-token|x-goog-signature|x-goog-credential|jwt|bearer|phpsessid)=|"
                r"\b(?:access_token|id_token|api_key|apikey)=)(?!\[masked|<|\$\{|\{|:\w)[^&\s\"'`#]+"
            ),
            r"\1[masked]",
        ),
        # ADO.NET / Azure Storage connection strings
        (
            re.compile(r"(?i)((?:^|;)\s*(?:Password|Pwd|AccountKey|SharedAccessKey)\s*=\s*)(?!\[masked)[^;'\n\"`\s]+"),
            r"\1[masked]",
        ),
    ]


PLUGIN_LOG_NAME = "plugin-log.jsonl"  # lib's plugin_log writes and trims the same log (tests/test_guard.py)
HARD_CAP = 8 << 20  # past this size the guard writes nothing: only a runaway (lib trims to its MAX_BYTES on its writes)


_QUOTE_RE = re.compile(r"\\[^\n]|[\"'\n&;]")  # what opens or closes quoted text, ends a line or ends a form value
_QUOTES = frozenset(('"', "'", '\\"', "\\'"))  # a quote and its escaped form (a quote inside a JSON string) apart
_LINE_ENDS = frozenset(("\n", "\\n", "\\r"))  # an escaped line break ends a value as a line break does


def _plain_header(rx, text, stops=""):
    """The value of each plain header `rx` finds (after its group 2) masked whole: to the quote that closes the quoted
    text its header sits in (a shell argument, a JSON string: a quote of a kind left open before the header on its
    line), else to the end of its line, or to one of `stops`. A quote inside the value ends nothing (found by the
    audit: `Cookie: lang="en"; sid=…` kept the session cookie). One pass: a line's quotes are counted as the text is
    walked. lib's scrub._redact_headers is the same walk (tests/test_guard.py LibMirrorsGuard)."""
    out, pos, walked, opened = [], 0, 0, set()
    while m := rx.search(text, pos):
        nl = text.rfind("\n", walked, m.start())
        if nl >= 0:  # a new line: nothing is open yet
            walked, opened = nl + 1, set()
        for q in _QUOTE_RE.finditer(text, walked, m.start()):
            if q.group() in _QUOTES:
                opened ^= {q.group()}
        walked = m.start()
        ends = (
            q.start()
            for q in _QUOTE_RE.finditer(text, m.end())
            if q.group() in _LINE_ENDS or q.group() in opened or q.group() in stops
        )
        out += [text[pos : m.end(2)], "[masked]"]
        pos = next(ends, len(text))
    return "".join([*out, text[pos:]]) if out else text


def mask(text):
    for rx, rep in _masks():
        text = rep(rx, text) if isinstance(rep, functools.partial) else rx.sub(rep, text)
    return text


@functools.cache
def _plugin_version():
    try:
        v = json.loads(
            (Path(guard_paths.PLUGIN_QA_MEM).parent.parent / ".claude-plugin" / "plugin.json").read_text()
        ).get("version")
        return str(v).strip() if v else "unknown"
    except (OSError, ValueError, AttributeError):
        return "unknown"


def _plugin_log_enabled():
    try:
        cfg = json.loads(guard_paths.CONFIG.read_text())
        return not (isinstance(cfg, dict) and cfg.get("pluginLog") is False)
    except (OSError, ValueError):
        return True


def _home(data):
    """The project's qa-out for the log, or None: only one that exists (a hook never makes it: qa-mem does, and lists
    it in the repo's info/exclude), never in or above the data folder."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    home = guard_paths.qa_out_of(project or str(data.get("cwd") or os.getcwd()))
    if guard_paths.under(home, guard_paths.DATA_DIR) or guard_paths.ancestor(home, guard_paths.DATA_DIR):
        return None
    return home if os.path.isdir(home) else None


def _clean_fields(obj):
    """Every text in an event's fields masked and on one line, as lib's plugin_log.scrub_text keeps its own."""
    if isinstance(obj, str):
        return mask(re.sub(r"[\x00-\x1f\x7f]+", " ", obj).strip())[:1500]
    if isinstance(obj, dict):
        return {k: _clean_fields(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_fields(v) for v in obj[:20]]
    return obj


def run_fields(data):
    """{run, slug, run_id} of the live run marker, as far as it names them; {} without one. Best effort."""
    try:
        _, m = guard_paths.marker_of(data)
        if not m or not m.get("run_dir"):
            return {}
        return {"run": os.path.basename(str(m["run_dir"])), **{k: str(m[k]) for k in ("slug", "run_id") if m.get(k)}}
    except Exception:  # noqa: BLE001 - a log's context never breaks the hook
        return {}


def log_event(data, event_type, fields):
    """Append one masked JSONL record to qa-out/plugin-log.jsonl (lib's plugin_log trims it). Best effort."""
    try:
        if not _plugin_log_enabled():
            return
        home = _home(data)
        if home is None:
            return
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "v": _plugin_version(),
            "type": event_type,
            **({"host": "pi"} if os.environ.get("QA_SDET_HOST") == "pi" else {}),
            **_clean_fields(fields),
        }
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        dfd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)  # no home, or a link in its place: no log
        try:  # the flock lib's writer takes too (plugin_log._locked): its trim must not drop this line
            lock_for(dfd)
            _append_line(Path(home), line)
        finally:
            os.close(dfd)
    except Exception:  # noqa: BLE001, S110 - logging is best effort
        pass


LOCK_WAIT = 1.0  # seconds: a holder that sleeps (`flock qa-out sleep 600`, a stopped job) must never hang the hook


def lock_for(fd, wait=LOCK_WAIT):
    """Whether the exclusive flock on `fd` was taken within `wait` seconds. Without it the line is still appended (an
    O_APPEND write of one line)."""
    import fcntl  # here: only a log write takes the lock (an approved call writes none)

    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= end:
                return False
            time.sleep(0.01)
        except OSError:  # a filesystem without flock
            return False


def _append_line(folder, line):
    """One O_APPEND write of `line`, never through a link or into a FIFO, and none to a log past HARD_CAP."""
    fd = os.open(
        folder / PLUGIN_LOG_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
    )
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
        st = os.fstat(f.fileno())
        if stat.S_ISREG(st.st_mode) and st.st_size <= HARD_CAP:
            f.write(line)


def _call_fields(data):
    """Who made a call and what it was, masked: a denial's and a hold's fields but their own. A file tool's input is
    masked text by text, each whole and on one line, before it is dumped and cut: a private key cut short has no END
    line, and a dump's escaped line breaks keep its lines apart, so the mask hid its first line only."""
    tin = data.get("tool_input")
    what = (
        str(tin.get("command"))
        if data.get("tool_name") == "Bash" and isinstance(tin, dict) and "command" in tin
        else f"{data.get('tool_name')} {json.dumps(_clean_fields(tin), ensure_ascii=False, default=str)}"
    )
    return {
        "agent": guard_paths.agent_role(data) or "main",
        "tool": guard_paths.clean(data.get("tool_name") or ""),
        "call": " ".join(mask(what).split())[:300],
        **run_fields(data),
    }


def log_denial(data, reason, layer="guard"):
    """One JSONL denial record in qa-out/plugin-log.jsonl, secrets masked."""
    try:
        why = " ".join(mask(str(reason)).split())[:400]
        log_event(data, "denial", {"layer": layer, "reason": why} | _call_fields(data))
    except Exception:  # noqa: BLE001, S110 - logging is best effort
        pass


def log_hold(data, held):
    """One JSONL hold record (the user was asked) in qa-out/plugin-log.jsonl: `held` is guard.HELD's key."""
    try:
        log_event(data, "hold", {"held": str(held)} | _call_fields(data))
    except Exception:  # noqa: BLE001, S110 - logging is best effort
        pass


def blocker_word(what):
    """A word or shape the model typed, safe to show and to count: never more than a word."""
    return re.sub(r"[^\w .()$&-]", "?", str(what))[:24]


def call_key(cmd):
    """The 12-hex key of a Bash command (posttooluse.classify puts the same one on the result line): never the text,
    which can hold a typed value."""
    import hashlib  # here: ~1.2 ms to load, and only a live run's trace hashes a command

    return hashlib.sha1(" ".join(str(cmd).split()).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}  # an image Read: the model's vision tokens


def _ext(path):
    return os.path.splitext(str(path or ""))[1].lower()


def trace_request(data, reason, approve, blocker):
    """One request line in qa-out/.active.progress for an explorer's Bash call in a live run: when the guard saw it and
    what it decided (a approved, d denied, c left to Claude Code's own check or asked of the user), and what kept it
    from being approved (`w`: the held kind of an asked call, else the first blocker). PostToolUse adds the result line;
    the time between the two is what a call waited, and its `w` is the word posttooluse names to the explorer. A rule or
    a word and a hash only: no command, host, path or page text. An image the explorer reads (Read, not denied) is a
    line of its own (`t` img), its time only: the vision tokens it costs (no PostToolUse hook runs on a Read). Best
    effort: a trace that can't be written never changes the decision."""
    try:
        tool = guard_paths.clean(data.get("tool_name") or "")
        if tool not in ("Bash", "Read") or guard_paths.agent_role(data) not in guard_paths.EXPLORERS:
            return
        tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        if tool == "Read" and (reason or _ext(tin.get("file_path") or tin.get("path")) not in IMAGE_EXTS):
            return
        path, m = guard_paths.marker_of(data)
        if not path:
            return
        if tool == "Read":
            _trace_line(path, {"e": m.get("expires"), "t": "img", "ts": round(time.time(), 3)})
            return
        rec = {
            "e": m.get("expires"),
            "t": "q",
            "ts": round(time.time(), 3),
            "d": "d" if reason else "a" if approve else "c",
        }
        if reason:
            rec["w"] = str(reason).split(":", 1)[0][:40]
        elif not approve and blocker:
            rec["w"] = blocker_word(blocker)
        rec["k"] = call_key(tin.get("command") or "")
        if data.get("tool_use_id"):
            rec["id"] = guard_paths.clean(data["tool_use_id"])[:64]
        _trace_line(path, rec)
    except Exception:  # noqa: BLE001, S110 - the trace is best effort
        pass


def _trace_line(marker, rec):
    """One O_APPEND line in the live run's qa-out/.active.progress, never through a link or into a FIFO."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(marker.with_name(".active.progress"), flags, 0o600), "w") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")
