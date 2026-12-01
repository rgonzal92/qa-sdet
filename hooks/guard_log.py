"""The guard's records: masked denials and errors in the plugin log, and an explorer's request line in the call
trace."""

import fcntl
import functools
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

import guard_paths

_MASKS = [
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(\S+\s+)?[^\s'\"]+"), r"\1[masked]"),
    (re.compile(r"(?i)\b((?:set-)?cookie|x-api-key|x-auth-token)(\s*:\s*)[^'\"\n]+"), r"\1\2[masked]"),  # header values
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]+"), r"\1 [masked]"),
    # anywhere in a name (JIRA_API_TOKEN=, accessToken:), also as a JSON key ("password": "…", escaped in a dumped string)
    (
        re.compile(
            r"(?i)(token|password|passwd|pwd|secret|(?:api|secret|access|private)[_-]?key)"
            r"(\\?['\"]?\s*[=:]\s*\\?['\"]?)[^\s'\"&\\]+"
        ),
        r"\1\2[masked]",
    ),
    (re.compile(r"(\s(?:-b|--cookie)(?:\s+|=)?['\"]?)[^\s'\"=;]+=[^\s'\"]+"), r"\1[masked]"),  # curl -b 'sid=…'
    (
        re.compile(r"(?i)(\s--?[\w-]*(?:token|password|passwd|secret|api[_-]?key)\s+['\"]?)[^\s'\"]+"),
        r"\1[masked]",
    ),  # --password x
    (re.compile(r"(\s(?:-u|--user)\s*['\"]?[^\s:'\"]+:)[^\s'\"]+"), r"\1[masked]"),  # curl -u user:password
    (re.compile(r"://[^\s/?#:@'\"]+:[^\s/?#@'\"]+@"), "://[masked]@"),
    # a token by its own shape, anywhere (a clone URL, a header of any name): lib/qa_sdet/scrub.py LITERAL_REDACTIONS
    (
        re.compile(
            r"\b(?:eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*|AKIA[0-9A-Z]{16}\b|gh[pousr]_[A-Za-z0-9]{30,}\b|github_pat_\w{30,}"
            r"|xox[abprs]-[A-Za-z0-9-]{10,}|ATATT[\w=-]{20,}|glpat-[\w-]{20,}|sk-(?=[A-Za-z_-]*\d)[\w-]{20,})"
        ),
        "[masked]",
    ),
    # the rest of LITERAL_REDACTIONS: a private key, and a secret URL parameter (a presigned link's X-Amz-Signature)
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?:(?!-----BEGIN )[\s\S]){0,20000}?-----END [A-Z ]*PRIVATE KEY-----|"
            r"(?:\s*[A-Za-z0-9+/=]{16,})*)"
        ),
        "[masked]",
    ),
    (
        re.compile(
            r"(?i)([?&](?:[A-Za-z0-9_-]{0,40}?(?:password|passwd|pwd|secret|token|api[ _-]?key|private[ _-]?key|"
            r"secret[ _-]?key|access[ _-]?key|account[ _-]?key|subscription[ _-]?key|session[ _-]?id|"
            r"password[ _-]?(?:confirm(?:ation)?|repeat))|sig|signature|x-amz-signature|x-amz-credential|"
            r"x-amz-security-token|x-goog-signature|x-goog-credential)=|\b(?:access_token|id_token|api_key|apikey)=)"
            r"(?!\[masked|<|\$\{|\{|:\w)[^&\s\"'`#]+"
        ),
        r"\1[masked]",
    ),
]
DENIAL_LOG_LINES = 2000
PLUGIN_LOG_NAME = "plugin-log.jsonl"


def mask(text):
    for rx, rep in _MASKS:
        text = rx.sub(rep, text)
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
    """The project's home for the log, or None: made (owner-only) when Claude Code names the project, never in the data
    folder; with no project named only one that exists (never a new home for whatever folder this ran from)."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    home = guard_paths.home_of(project or str(data.get("cwd") or os.getcwd()))
    if guard_paths.under(home, guard_paths.DATA_DIR) or guard_paths.ancestor(home, guard_paths.DATA_DIR):
        return None
    if project:
        os.makedirs(guard_paths.PROJECTS, mode=0o700, exist_ok=True)
        try:
            os.mkdir(home, 0o700)
        except FileExistsError:
            pass
    return home


def log_event(data, event_type, fields):
    """Append one masked JSONL record to <home>/plugin-log.jsonl (newest DENIAL_LOG_LINES kept). Best effort."""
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
            **fields,
        }
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        dfd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)  # no home, or a link in its place: no log
        try:  # the flock lib's writer takes too (plugin_log._locked): a trim must not drop another hook's line
            _append_line(Path(home), line, trim=lock_for(dfd))
        finally:
            os.close(dfd)
    except Exception:  # noqa: BLE001, S110 - logging is best effort
        pass


LOCK_WAIT = 1.0  # seconds: a holder that sleeps (`flock <home> sleep 600`, a stopped job) must never hang the hook


def lock_for(fd, wait=LOCK_WAIT):
    """Whether the exclusive flock on `fd` was taken within `wait` seconds. Without it the line is still appended (an
    O_APPEND write of one line) and only the trim, which rewrites the log, is skipped."""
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


def _append_line(folder, line, trim=True):
    log = folder / PLUGIN_LOG_NAME
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    size = 0
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return
        f.write(line)
        f.flush()
        size = os.fstat(f.fileno()).st_size
    if trim and size > 150_000:
        rfd = os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(rfd, "rb") as rf:
            if not stat.S_ISREG(os.fstat(rf.fileno()).st_mode):
                return
            # "\n" alone ends an event: splitlines() also cuts at U+2028, U+2029 and U+0085, which JSON keeps raw
            lines = [x + "\n" for x in rf.read(8 << 20).decode("utf-8", "replace").split("\n") if x]
        if len(lines) > DENIAL_LOG_LINES:
            tfd, tmp = tempfile.mkstemp(dir=folder, prefix=".plugin-log.", suffix=".tmp")
            try:
                with os.fdopen(tfd, "w", encoding="utf-8", errors="replace") as tf:
                    tf.writelines(lines[-DENIAL_LOG_LINES:])
                os.chmod(tmp, 0o600)
                os.replace(tmp, log)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise


def log_denial(data, reason, layer="guard"):
    """One JSONL denial record in <home>/plugin-log.jsonl, secrets masked, newest DENIAL_LOG_LINES kept."""
    try:
        tin = data.get("tool_input")
        what = (
            str(tin.get("command"))
            if data.get("tool_name") == "Bash" and isinstance(tin, dict) and "command" in tin
            else f"{data.get('tool_name')} {json.dumps(tin, ensure_ascii=False, default=str)[:600]}"
        )
        log_event(
            data,
            "denial",
            {
                "layer": layer,
                "agent": guard_paths.agent_role(data) or "main",
                "tool": guard_paths.clean(data.get("tool_name") or ""),
                "reason": " ".join(mask(str(reason)).split())[:400],
                "call": " ".join(mask(what).split())[:300],
            },
        )
    except Exception:  # noqa: BLE001, S110 - logging is best effort
        pass


def blocker_word(what):
    """A word or shape the model typed, safe to show and to count: never more than a word."""
    return re.sub(r"[^\w .()$&-]", "?", str(what))[:24]


def call_key(cmd):
    """The 12-hex key of a Bash command (posttooluse.classify puts the same one on the result line): never the text,
    which can hold a typed value."""
    return hashlib.sha1(" ".join(str(cmd).split()).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]


CONFIRM_SECONDS = 30  # how long after its qa-sdet- record's Delete press a confirm press is that delete's
TRACE_TAIL = 64 << 10  # bytes of the call trace own_delete_before reads: its latest records


def own_delete_before(marker_path, expires, now=None):
    """Whether the explorer's last request in this run's call trace, past read-only ones (`ro`), was a Delete or Remove
    press on a qa-sdet- record the guard approved at once (`del`), at most CONFIRM_SECONDS ago, and no Write came after
    it. Unreadable: False (the press is held)."""
    try:
        fd = os.open(marker_path.with_name(".active.progress"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return False
            f.seek(max(0, os.fstat(f.fileno()).st_size - TRACE_TAIL))
            lines = f.read(TRACE_TAIL).decode("utf-8", "replace").split("\n")
    except OSError:
        return False
    now = time.time() if now is None else now
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or r.get("e") != expires or r.get("t") not in ("q", "w") or r.get("ro") == 1:
            continue
        ts = r.get("ts")
        fresh = isinstance(ts, (int, float)) and -1 <= now - ts <= CONFIRM_SECONDS  # ts is rounded to the ms
        return r.get("t") == "q" and r.get("del") == "own" and r.get("d") == "a" and fresh
    return False


def trace_request(data, reason, approve, blocker, mark=None):
    """One request line in <home>/.active.progress for an explorer's Bash call in a live run: when the guard saw it and
    what it decided (a approved, d denied, c left to Claude Code's own check or asked of the user), and what kept it
    from being approved (`w`: the held kind of an asked call, else the first blocker). PostToolUse adds the result line;
    the time between the two is what a call waited, and its `w` is the word posttooluse names to the explorer. `mark`
    (guard.Call.mark): `del` "own" on an approved call whose last browser action pressed Delete or Remove on a
    qa-sdet- record, `ro` 1 on one with no action at all (own_delete_before reads both). A rule or a word and a hash
    only: no command, host, path or page text. Best effort: a trace that can't be written never changes the
    decision."""
    try:
        if (
            guard_paths.clean(data.get("tool_name") or "") != "Bash"
            or guard_paths.agent_role(data) not in guard_paths.EXPLORERS
        ):
            return
        path, m = guard_paths.read_marker(guard_paths.cwd_of(data))
        if not path:
            return
        tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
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
        if mark == "own" and approve:
            rec["del"] = "own"
        elif mark == "ro":
            rec["ro"] = 1
        rec["k"] = call_key(tin.get("command") or "")
        if data.get("tool_use_id"):
            rec["id"] = guard_paths.clean(data["tool_use_id"])[:64]
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path.with_name(".active.progress"), flags, 0o600), "w") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except Exception:  # noqa: BLE001, S110 - the trace is best effort
        pass
