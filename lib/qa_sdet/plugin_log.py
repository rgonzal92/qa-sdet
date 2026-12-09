"""The per-project plugin log (qa-out/plugin-log.jsonl: core.qa_out_of): its writer, `show` and `clear`. Every
function given a folder (the project, qa-out, a run folder) uses its project's qa-out.

Automatic hooks and qa-mem append scrubbed JSONL events (denials, holds, hook errors, nudges, failed tool calls,
stop-hook bounces, CLI errors, notices, and 1-line run summaries). Users add manual notes via `qa-mem plugin-log note`
or `/qa-sdet:qa-feedback`. Setting `"pluginLog": false` in ~/.config/qa-sdet/config.json disables all writes.
"""

from __future__ import annotations

import fcntl
import functools
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from collections import Counter
from pathlib import Path

from . import core, scrub

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping

    from .contracts import JsonObj


LOG_NAME = "plugin-log.jsonl"
CURSOR_NAME = ".plugin-log.cursor"
MAX_EVENTS = 2000
TRIM_HIGH = MAX_EVENTS + 200  # lines before a trim cuts back to MAX_EVENTS: no rewrite on every append past the cap
TRIM_BYTES = 150_000  # under this size an append never reads the log back
MAX_BYTES = 2 << 20  # a trim also holds the log under this many bytes
READ_CAP = 8 << 20  # bytes read of a log, its newest
MAX_PINNED_NOTES = 200  # the newest user notes a trim keeps however many automatic events came after them
LOCK_WAIT = 1.0  # seconds (hooks/guard_log.LOCK_WAIT): without the lock a line is appended and the trim skipped
NOTE_KINDS = ("bug", "nuisance", "idea")
SEVERITIES = ("low", "med", "high")
# notice: a change the plugin made on its own that nobody would see otherwise (an unreadable build, a dropped bug)
EVENT_TYPES = (
    "denial",
    "hold",  # the guard asked the user about a held command (hooks/guard_log.log_hold): no friction, a prompt
    "hook_error",
    "nudge",
    "tool_fail",
    "stop_bounce",
    "cli_error",
    "notice",
    "run_summary",
    "user_note",
    "agent_note",  # an explorer's `plugin_feedback` line (ingest._log_feedback): an agent's words, never the user's
    "agent_usage",  # an explorer's or mapper's token use, from its transcript when it stops (cli._log_usage)
    "bundle_size",  # prep's ticket bundle: each block's bytes and the total, numbers only (ticket_bundle.measure)
)
PLUGIN_ROOT = Path(__file__).resolve().parents[2]

# The secret forms hooks/guard.py mask() covers and scrub.py doesn't, so tool_fail and cli_error calls stay as clean as
# denials; credential-shaped values only, so notes stay readable (tests/test_guard.py LibMirrorsGuard pins the two).
_CLI_MASKS = (
    (
        re.compile(r"(?i)(\bauthorization\s*=\s*(?:(?:bearer|basic|token)\s+)?)(?!\[REDACTED)[^\s'\"&]+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)\b(basic)(\s+)(?!\[REDACTED)(?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{8,}=*"), r"\1\2[REDACTED]"),
    # a letters-only credential, which the mask above and scrub's Bearer leave as a word of prose ("basic search"): one
    # of mixed case past its first letter (base64), or of 20 letters and more
    (
        re.compile(
            r"\b((?i:bearer|basic))(\s+)(?:(?=[A-Za-z]{20})|(?=[A-Za-z]+[A-Z])(?=[A-Za-z]*[a-z]))[A-Za-z]{8,}"
            r"(?![A-Za-z0-9+/._~-])"
        ),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)(token|password(?:[0-9]{1,2})?|passwd|pwd|secret|(?:api|secret|access|private)[_-]?key|session[_-]?id|jwt)"
            r"(\\?['\"]?\s*[=:]\s*\\?['\"]?)[^\s'\"&\\]+"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(?i)(document\.cookie\s*=\s*['\"]?)[^'\"\n;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\s--?[\w-]*(?:token|password|passwd|secret|api[_-]?key)\s+['\"]?)[^\s'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"(\s(?:-u|--user)\s*['\"]?[^\s:'\"]+:)[^\s'\"]+"), r"\1[REDACTED]"),
)


@functools.cache
def plugin_version() -> str:
    """Version from .claude-plugin/plugin.json, cached per process."""
    try:
        v = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")).get("version")
        return str(v).strip() if v else core.UNKNOWN
    except (OSError, ValueError, AttributeError):
        return core.UNKNOWN


def _read_config(config_path=None):
    p = Path(config_path) if config_path else core.CONFIG
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def enabled(config_path: str | Path | None = None) -> bool:
    """On by default; disabled only when config explicitly sets `"pluginLog": false`."""
    return _read_config(config_path).get("pluginLog") is not False


def scrub_text(text: object, cap_len: int = 400) -> str:
    """Single-line secret-scrubbed text safe for local JSONL storage."""
    s = str(text or "").encode("utf-8", "replace").decode("utf-8")
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s).strip()
    s = scrub.redact_json_text(scrub.redact_evidence(s))
    for rx, rep in _CLI_MASKS:
        s = rx.sub(rep, s)
    return s[:cap_len] if cap_len and len(s) > cap_len else s


def _scrub_fields(obj, long_keys=("text",)):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if v is None:
                continue
            if isinstance(v, str):
                if scrub.SECRET_NAME_RE.match(str(k)):
                    out[k] = "[REDACTED]" if v else ""
                else:
                    out[k] = scrub_text(v, cap_len=1500 if k in long_keys else 400)
            else:
                out[k] = _scrub_fields(v, long_keys)
        return out
    if isinstance(obj, list):
        return [_scrub_fields(x, long_keys) for x in obj[:20]]
    return obj


_COUNTS = ("turns", "duration_s", "bugs_found", "audit_issues")  # the counts a reader adds up or compares
# the names a reader groups events by or reads as text: each writer gives a text (#205: a `run` list was a set element)
_NAMES = ("run", "run_id", "slug", "agent", "role", "cmd", "tool", "file", "route", "kind", "mode", "host", "layer")


def _as_written(doc):
    """An event with its fields in the types its writer gives them, for a line edited by hand (found by the code
    audit: a notice's `items` an object, a run's `turns` a word ended show, analyze and export in a traceback):
    `items` a list of texts, a count a number, a name a text; one of another type goes, and a number no count can be
    (`1e999`, JSON's infinity, which no reader can make whole)."""
    if "items" in doc:
        doc["items"] = [str(x) for x in doc["items"]] if isinstance(doc["items"], list) else []
    for k in _NAMES:
        if k in doc and doc[k] is not None and not isinstance(doc[k], str):
            del doc[k]
    for k in _COUNTS:
        v = doc.get(k)
        if k in doc and (isinstance(v, bool) or not isinstance(v, (int, float)) or not -1e15 < v < 1e15):  # NaN too
            del doc[k]
    return doc


def _read_tail(fh):
    """The newest READ_CAP bytes of an open log, from its first whole line: a log over the cap loses its oldest events,
    never its newest."""
    size = os.fstat(fh.fileno()).st_size
    if size <= READ_CAP:
        return fh.read(READ_CAP)
    fh.seek(size - READ_CAP)
    raw = fh.read(READ_CAP)
    return raw.split(b"\n", 1)[1] if b"\n" in raw else b""


def _lines(raw):
    # "\n" alone ends an event: splitlines() also cuts at U+2028, U+2029 and U+0085, which JSON keeps raw
    return [x + "\n" for x in raw.decode("utf-8", "replace").split("\n") if x]


def _is_note(line):
    if '"user_note"' not in line:  # most lines: no parse
        return False
    try:
        return json.loads(line).get("type") == "user_note"
    except (ValueError, AttributeError):
        return False


def _trim_lines(lines):
    """The lines a trim keeps, or None when the log is within MAX_EVENTS and MAX_BYTES: the newest, with up to
    MAX_PINNED_NOTES newest user notes from the part that goes in place of as many automatic events, and the oldest
    automatic events dropped first to fit MAX_BYTES (the newest line always stays)."""
    sizes = [len(x.encode("utf-8", "replace")) for x in lines]
    over_bytes = sum(sizes) - MAX_BYTES
    if len(lines) <= MAX_EVENTS and over_bytes <= 0:
        return None
    cut = max(0, len(lines) - MAX_EVENTS)
    pinned = [i for i in range(cut) if _is_note(lines[i])][-MAX_PINNED_NOTES:]
    keep = pinned + list(range(cut, len(lines)))
    over_bytes -= sum(sizes[:cut]) - sum(sizes[i] for i in pinned)
    over_count, drop = len(pinned), set()
    for notes_too in (False, True):
        for i in keep[:-1]:
            if over_count <= 0 and over_bytes <= 0:
                break
            if i not in drop and (notes_too or not _is_note(lines[i])):
                drop.add(i)
                over_count, over_bytes = over_count - 1, over_bytes - sizes[i]
    return [lines[i] for i in keep if i not in drop]


def _rewrite_log(log_path, keep_fn):
    """Replace the log with keep_fn(its lines) atomically, never following links or FIFOs; keep_fn returns None to
    leave it alone. Returns how many lines went. Raises OSError."""
    # not a vulnerability (S2083): the project's own qa-out (CLAUDE_PROJECT_DIR or the cwd), not agent data
    fd = os.open(log_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NOSONAR
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            return 0
        lines = _lines(_read_tail(fh))
    keep = keep_fn(lines)
    if keep is None:
        return 0
    tfd, tmp = tempfile.mkstemp(dir=log_path.parent, prefix=".plugin-log.", suffix=".tmp")
    try:
        with os.fdopen(tfd, "w", encoding="utf-8", errors="replace") as fh:
            fh.writelines(keep)
        os.chmod(tmp, 0o600)
        # not a vulnerability (S2083): the project's own qa-out (CLAUDE_PROJECT_DIR or the cwd), not agent data
        os.replace(tmp, log_path)  # NOSONAR
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return len(lines) - len(keep)


def _trim_log(log_path):
    """Cut the log back (_trim_lines) once it is past TRIM_HIGH lines or MAX_BYTES; below both nothing is decoded or
    rewritten."""
    try:
        # not a vulnerability (S2083): the project's own qa-out (CLAUDE_PROJECT_DIR or the cwd), not agent data
        fd = os.open(log_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NOSONAR
        with os.fdopen(fd, "rb") as fh:
            if os.fstat(fh.fileno()).st_size <= MAX_BYTES and _read_tail(fh).count(b"\n") <= TRIM_HIGH:
                return
        _rewrite_log(log_path, lambda lines: _trim_lines(lines) or lines)  # a log over READ_CAP: what was read
    except OSError:
        pass


def append_event(
    where: str | Path,
    event_type: str,
    fields: Mapping[str, object] | None = None,
    *,
    create: bool = False,
    ts: str | None = None,
    config_path: str | Path | None = None,
) -> bool:
    """Append one scrubbed JSONL event to the plugin log of the project `where` belongs to (core.qa_out_of). create:
    qa-out is made if missing (core.ensure_qa_out); else no qa-out, no event. Best effort: never raises."""
    try:
        if not enabled(config_path):
            return False
        folder = core.qa_out_of(where)
        if create:
            core.ensure_qa_out(folder)
        # not a vulnerability (S6549): a local path the user's own project or config names, not agent data
        elif not folder.is_dir():  # NOSONAR
            return False
        rec = {"ts": ts or core.now(), "v": plugin_version(), "type": str(event_type)}
        if os.environ.get("QA_SDET_HOST") == "pi":  # Claude Code's events have no host: hooks/guard_log.py alike
            rec["host"] = "pi"
        if isinstance(fields, dict):
            rec.update(_scrub_fields(fields))
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _locked(folder) as held:
            return _append_line(folder / LOG_NAME, line, trim=held)
    except Exception:  # noqa: BLE001 - logging must never break hooks or CLI
        return False


def notice(where: str | Path | None, kind: str, fields: Mapping[str, object] | None = None) -> bool:
    """A `notice` of `kind` in the plugin log of the project `where` belongs to (None: the one qa-mem runs for,
    resolve_project): something the plugin did on its own or fell back from that nobody would see otherwise; during a
    live run, with its run, slug and run id (fields win). Never raises: a notice must never break what it reports on."""
    try:
        where = resolve_project() if where is None else where
        return append_event(where, "notice", {"kind": kind, **active_run_context(where), **(fields or {})})
    except Exception:  # noqa: BLE001 - logging must never break the caller
        return False


class _locked:
    """An exclusive flock on the project's qa-out itself, which every writer of the log takes (hooks/guard_log.py too): a
    trim reads the log and replaces it, so an event another hook appends in between would be lost."""

    def __init__(self, folder):
        self.fd = os.open(core.qa_out_of(folder), os.O_RDONLY | os.O_DIRECTORY)

    def __enter__(self):
        """Whether the lock was taken within LOCK_WAIT seconds: a holder that sleeps must never hang a hook or qa-mem."""
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.01)
            except OSError:  # a filesystem without flock
                return False

    def __exit__(self, *exc):
        os.close(self.fd)  # closing the last descriptor releases the lock


def _append_line(log, line, trim=True):
    # not a vulnerability (S2083): the project's own qa-out (CLAUDE_PROJECT_DIR or the cwd), not agent data
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)  # NOSONAR
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            return False
        fh.write(line)
        fh.flush()
        size = os.fstat(fh.fileno()).st_size
    if trim and size > TRIM_BYTES:
        _trim_log(log)
    return True


def resolve_project(project: str | None = None, cwd: str | None = None) -> Path:
    """Resolve the project folder from explicit --project, CLAUDE_PROJECT_DIR, cwd, or os.getcwd()."""
    raw = project or os.environ.get("CLAUDE_PROJECT_DIR") or cwd or os.getcwd()
    return Path(raw).resolve()


def _live_marker(qa_out):
    """The run marker in qa_out (.active, never through a link) while it is live and names a run folder, else None."""
    from . import workspace  # here: most log writes come from no run

    m = workspace.live_marker(qa_out)
    return m if m and m.get("run_dir") else None


def active_run_context(where: str | Path) -> dict[str, str]:
    """{run, slug, run_id} of the live run in the qa-out of the project `where` belongs to, as far as its marker names
    them (hooks/guard_log.run_fields alike); {} without one. Never raises."""
    try:
        m = _live_marker(core.qa_out_of(where))
    except (OSError, ValueError):
        m = None
    if not m:
        return {}
    return {"run": Path(str(m["run_dir"])).name, **{k: str(m[k]) for k in ("slug", "run_id") if m.get(k)}}


def latest_run_context(project):
    """Best-effort {run, slug, mode, route} from the active marker or the newest run folder of the project: the tickets
    and plans in its qa-out, and the runs in qa-out/runs."""
    qa_out = core.qa_out_of(project)
    ctx = {}
    m = _live_marker(qa_out)
    if m:
        rdir = Path(str(m["run_dir"]))
        ctx["run"] = rdir.name
        if m.get("slug"):
            ctx["slug"] = str(m["slug"])
        try:
            _fill_run_meta(rdir, ctx)
        except (OSError, ValueError, TypeError):
            pass
        return ctx
    from . import run_folder, workspace

    runs = [d for d in workspace.ticket_and_plan_dirs(qa_out) if run_folder.data(d).is_dir()]
    try:
        runs += [
            d for d in (qa_out / "runs").iterdir() if d.is_dir() and not d.is_symlink() and run_folder.data(d).is_dir()
        ]
    except OSError:
        pass
    try:
        runs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        if runs:
            ctx["run"] = runs[0].name
            _fill_run_meta(runs[0], ctx)
    except OSError:
        pass
    return ctx


def _fill_run_meta(run_dir, ctx):
    """The mode and route of the run: the page's (ctx's slug) from this attempt's run file (run_folder.attempt), else
    from its brief (dispatched again, nothing recorded yet); the newest run file's in the folder when no page is named;
    else the plan's kind."""
    from . import plan_file, run_folder

    slug = ctx.get("slug")
    if slug:
        doc = run_folder.attempt(run_dir, slug)
        if doc is None:
            head = run_folder.brief_fields(run_dir, slug)
            doc = {"mode": head.mode, "target": head.route} if head.mode else None
    else:
        newest = max(run_folder.run_files(run_dir), key=lambda p: p.stat().st_mtime, default=None)
        doc = run_folder.load(*page) if newest and (page := run_folder.page_of(newest)) else None
        if newest is not None:
            ctx["slug"] = run_folder.slug_of(newest)
    if doc is not None:
        if doc.get("mode"):
            ctx["mode"] = str(doc["mode"])
        if doc.get("target"):
            ctx["route"] = core.norm_route(doc["target"])
        return
    plan, _ = plan_file.read(run_dir)
    if isinstance(plan, dict):
        ctx["mode"] = plan_file.kind(plan)


def add_note(project: Path, text: str, kind: str = "nuisance", severity: str | None = None) -> JsonObj:
    """Record a manual user note in the project's plugin log (qa-out/plugin-log.jsonl) and return the stored record."""
    if not enabled():
        raise core.BadInput(f"pluginLog is disabled in {core.CONFIG}; remove it or set it to true to log notes")
    kind = str(kind or "nuisance").strip().lower()
    if kind not in NOTE_KINDS:
        raise core.BadInput(f"plugin-log note: --kind must be one of {', '.join(NOTE_KINDS)} (got {kind!r})")
    if severity is not None:
        severity = str(severity).strip().lower()
        if severity not in SEVERITIES:
            raise core.BadInput(
                f"plugin-log note: --severity must be one of {', '.join(SEVERITIES)} (got {severity!r})"
            )
    body = scrub_text(text, cap_len=1500)
    if not body:
        raise core.BadInput("plugin-log note: give a note describing the bug, nuisance, or idea")
    proj = Path(project).resolve()
    if not proj.is_dir():
        raise core.BadInput(f"plugin-log note: not a folder: {proj}")
    home = core.ensure_qa_out(proj)
    fields = {"agent": "user", "kind": kind, "text": body}
    if severity:
        fields["severity"] = severity
    fields.update(latest_run_context(proj))
    ts = core.now()
    if not append_event(home, "user_note", fields, create=True, ts=ts):
        raise core.BadInput(f"plugin-log note: could not write {home / LOG_NAME}")
    return {"ts": ts, "v": plugin_version(), "type": "user_note", **fields}


# ---------- Reading, cursor, show & clear ----------
def _line_hash(line):
    return hashlib.sha1(line.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]


def read_events(where):
    """Return ([(line_hash, dict), ...], bad_lines) from the plugin log of the project `where` belongs to."""
    log = core.qa_out_of(where) / LOG_NAME
    try:
        fd = os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return [], 0
            raw = _read_tail(fh).decode("utf-8", "replace")
    except OSError:
        return [], 0
    items, bad = [], 0
    for line in raw.split("\n"):  # never splitlines(): an event's text may hold U+2028, U+2029 or U+0085
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
            if isinstance(doc, dict) and doc.get("type"):
                items.append((_line_hash(line), _as_written(doc)))
            else:
                bad += 1
        except ValueError:
            bad += 1
    return items, bad


def read_cursor(where):
    try:
        doc = json.loads((core.qa_out_of(where) / CURSOR_NAME).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def write_cursor(where, line_hash, ts):
    core.write(core.qa_out_of(where) / CURSOR_NAME, json.dumps({"ts": ts, "line_hash": line_hash}) + "\n")


ENVELOPE = ("ts", "v", "type", "kind", "agent", "role", "host", "run", "slug", "run_id")  # every event's own keys


def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _usage_detail(e):
    models = e.get("models") if isinstance(e.get("models"), list) else []
    return (
        f"{_num(e.get('requests'))} reqs peak={_num(e.get('peak_prompt')):,} over100k={_num(e.get('over_100k'))} "
        f"({','.join(str(m) for m in models) or '?'})"
        + (f" effort={effort}" if isinstance(effort := e.get("effort") or e.get("configured_effort"), str) else "")
    )


def _notice_detail(e):
    """A notice with no `detail` of its own: what its kind records."""
    if e.get("kind") == "cases_held":
        return f"given={e.get('given', 0)} held={e.get('held', 0)} ({e.get('slug') or '-'})"
    if e.get("kind") == "bug_dropped":
        return f"{e.get('hash', '')} {e.get('route', '')}".strip()
    return " ".join(f"{k}={v}" for k, v in e.items() if k not in ENVELOPE and isinstance(v, (str, int, float)))


def _show_detail(e):
    et = e.get("type")
    if et == "agent_usage":
        return _usage_detail(e)
    if et == "run_summary":
        return f"{e.get('status')} stop={e.get('stop_reason') or '-'} turns={e.get('turns', '-')}"
    if et == "bundle_size":
        blocks = {k: _num(v) for k, v in (e.get("blocks") or {}).items()} if isinstance(e.get("blocks"), dict) else {}
        top = max(blocks, key=lambda k: blocks[k], default="")
        return f"total={_num(e.get('total')):,} bytes" + (f", largest {top}={blocks[top]:,}" if top else "")
    if et == "tool_fail" and not e.get("cmd") and e.get("tool"):  # a failed Write or Edit
        return " ".join(str(x) for x in (e["tool"], e.get("file"), e.get("error")) if x)
    said = e.get("text") or e.get("reason") or e.get("detail") or e.get("error") or "; ".join(e.get("items") or [])
    return said or e.get("cmd") or e.get("call") or (_notice_detail(e) if et == "notice" else "")


def parse_since(val: object) -> str:
    """An ISO date or time, or a duration back from now (7d, 24h, 30m), as the UTC timestamp events are compared to."""
    s = str(val or "").strip()
    m = re.fullmatch(r"(\d+)\s*([dhm])", s, re.I)
    if m:
        secs = int(m.group(1)) * {"d": 86400, "h": 3600, "m": 60}[m.group(2).lower()]
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - secs))
    when = ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        when = s + "T00:00:00Z"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?Z?", s):
        s = s.removesuffix("Z")
        when = s + ("Z" if s.count(":") == 2 else ":00Z")  # stored times are YYYY-MM-DDTHH:MM:SSZ: compared as text
    if when and _real_time(when):  # 2026-13-45 has the shape and no day: an empty window, never what was meant (#208)
        return when
    raise core.BadInput(f"plugin-log: invalid --since {val!r} (use YYYY-MM-DD, ISO timestamp, or 7d / 24h / 30m)")


def _real_time(when: str) -> bool:
    try:
        time.strptime(when, "%Y-%m-%dT%H:%M:%SZ")  # a month, day, hour, minute and second there are
    except ValueError:
        return False
    return True


def filter_window(items, home, *, all_events=False, since=None):
    """(the (line hash, event) items of the window, whether the export cursor's line was trimmed away): every one, the
    ones since `since`, or the ones after the cursor (the last line an export reported). A cursor whose line is gone
    from the log: the events after its time, and True (events nobody exported may have been trimmed)."""
    if all_events:
        return items, False
    if since:
        cutoff = parse_since(since)
        return [(h, d) for h, d in items if str(d.get("ts") or "") >= cutoff], False
    cur = read_cursor(home)
    ch, cts = cur.get("line_hash"), str(cur.get("ts") or "")
    if not cur:
        return items, False
    for i in range(len(items) - 1, -1, -1):
        if ch and items[i][0] == ch:
            return items[i + 1 :], False
    return [(h, d) for h, d in items if str(d.get("ts") or "") > cts], bool(ch)


def show_log(project: Path, *, limit: int = 30, event_type: str | None = None, run: str | None = None) -> str:
    """Compact local terminal view of recent events (raw local, secrets already scrubbed on write); `run`: one run's."""
    items, _ = read_events(core.qa_out_of(project))
    events = [d for _, d in items]
    if event_type:
        if event_type not in EVENT_TYPES:
            raise core.BadInput(f"plugin-log show: --type must be one of {', '.join(EVENT_TYPES)} (got {event_type!r})")
        events = [e for e in events if e.get("type") == event_type]
    if run:
        events = [e for e in events if e.get("run") == run]
    if not events:
        return "no plugin-log events"
    lines = []
    for e in events[-max(1, int(limit or 30)) :]:
        agent = str((e.get("role") if e.get("type") == "agent_usage" else None) or e.get("agent") or "-")
        tag = f"{e.get('type', '?')}/{e['kind']}" if e.get("kind") else e.get("type", "?")
        where = (f"[{e['run']}] " if e.get("run") else "") + ("(pi) " if e.get("host") == "pi" else "")
        lines.append(f"{e.get('ts', '?')}  {tag:20}  {agent:11}  {where}{core.short(_show_detail(e), 120)}")
    return "\n".join(lines)


def clear_log(project: Path) -> str:
    """Remove plugin-log.jsonl and .plugin-log.cursor from the project's qa-out (exported digests stay)."""
    home = core.qa_out_of(project)
    removed = []
    if not home.is_dir():
        return "nothing to clear"
    with _locked(home):  # a trim in flight would put the cleared log back
        for name in (LOG_NAME, CURSOR_NAME):
            p = home / name
            if p.is_dir() and not p.is_symlink():
                continue  # a folder of that name is no log: every reader passes over it, and so does this
            if p.exists() or p.is_symlink():
                p.unlink(missing_ok=True)
                removed.append(name)
    return f"cleared {', '.join(removed)}" if removed else "nothing to clear"


def drop_lines(where: Path, hashes: list[str]) -> int:
    """Remove the reported lines (by read_events' hash, once per time reported); lines logged since the report stay,
    all of them unreported. The cursor goes with its line: one that still stands in the log keeps marking what an
    earlier export reported. Returns how many went."""
    left = Counter(hashes)
    home = core.qa_out_of(where)
    cursor = read_cursor(home).get("line_hash")
    standing = []  # whether the cursor's line is still in the log

    def keep(lines):
        out = []
        for ln in lines:
            h = _line_hash(ln[:-1])
            if left[h] > 0:
                left[h] -= 1
            else:
                out.append(ln)
                standing.append(h == cursor)
        return out

    with _locked(home):  # a hook's append in between would be lost
        gone = _rewrite_log(home / LOG_NAME, keep)
        if not (cursor and any(standing)):
            (home / CURSOR_NAME).unlink(missing_ok=True)
    return gone
