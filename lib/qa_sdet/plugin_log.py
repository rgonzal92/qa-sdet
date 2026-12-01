"""The per-project plugin log (<home>/plugin-log.jsonl, the project's home: core.project_home): its writer, `show`
and `clear`. Every function given a folder (qa-out, a run folder, the home) uses the home of its project.

Automatic hooks and qa-mem append scrubbed JSONL events (denials, hook errors, nudges, failed tool calls, stop-hook
bounces, CLI errors, notices, and 1-line run summaries). Users add manual notes via `qa-mem plugin-log note` or
`/qa-sdet:qa-feedback`. Setting `"pluginLog": false` in ~/.config/qa-sdet/config.json disables all writes.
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
TRIM_BYTES = 150_000
READ_CAP = 8 << 20
LOCK_WAIT = 1.0  # seconds (hooks/guard_log.LOCK_WAIT): without the lock a line is appended and the trim skipped
NOTE_KINDS = ("bug", "nuisance", "idea")
SEVERITIES = ("low", "med", "high")
# notice: a change the plugin made on its own that nobody would see otherwise (an unreadable build, a dropped bug)
EVENT_TYPES = (
    "denial",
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
    (
        re.compile(
            r"(?i)(token|password|passwd|pwd|secret|(?:api|secret|access|private)[_-]?key)"
            r"(\\?['\"]?\s*[=:]\s*\\?['\"]?)[^\s'\"&\\]+"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(\s(?:-b|--cookie)(?:\s+|=)?['\"]?)[^\s'\"=;]+=[^\s'\"]+"), r"\1[REDACTED]"),  # curl -b 'sid=…'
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
    s = scrub.redact_json_text(scrub.redact(s))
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


def _rewrite_log(log_path, keep_fn):
    """Replace the log with keep_fn(its lines) atomically, never following links or FIFOs; keep_fn returns None to
    leave it alone. Returns how many lines went. Raises OSError."""
    # not a vulnerability (S2083): the project's own home (CLAUDE_PROJECT_DIR or the cwd), not agent data
    fd = os.open(log_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NOSONAR
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            return 0
        # "\n" alone ends an event: splitlines() also cuts at U+2028, U+2029 and U+0085, which JSON keeps raw
        lines = [x + "\n" for x in fh.read(READ_CAP).decode("utf-8", "replace").split("\n") if x]
    keep = keep_fn(lines)
    if keep is None:
        return 0
    tfd, tmp = tempfile.mkstemp(dir=log_path.parent, prefix=".plugin-log.", suffix=".tmp")
    try:
        with os.fdopen(tfd, "w", encoding="utf-8", errors="replace") as fh:
            fh.writelines(keep)
        os.chmod(tmp, 0o600)
        # not a vulnerability (S2083): the project's own home (CLAUDE_PROJECT_DIR or the cwd), not agent data
        os.replace(tmp, log_path)  # NOSONAR
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return len(lines) - len(keep)


def _trim_log(log_path, cap=MAX_EVENTS):
    """Keep only the newest `cap` lines."""
    try:
        _rewrite_log(log_path, lambda lines: lines[-cap:] if len(lines) > cap else None)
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
    """Append one scrubbed JSONL event to the plugin log of the project `where` belongs to (core.home_of). create: the
    home is made if missing (owner-only); else no home, no event. Best effort: never raises."""
    try:
        if not enabled(config_path):
            return False
        folder = core.home_of(where)
        if create:
            core.project_home(folder, create=True)
        # not a vulnerability (S6549): a local path the user's own project or config names, not agent data
        elif not folder.is_dir():  # NOSONAR
            return False
        rec = {"ts": ts or core.now(), "v": plugin_version(), "type": str(event_type)}
        if isinstance(fields, dict):
            rec.update(_scrub_fields(fields))
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _locked(folder) as held:
            return _append_line(folder / LOG_NAME, line, trim=held)
    except Exception:  # noqa: BLE001 - logging must never break hooks or CLI
        return False


class _locked:
    """An exclusive flock on the project's home itself, which every writer of the log takes (hooks/guard_log.py too): a
    trim reads the log and replaces it, so an event another hook appends in between would be lost."""

    def __init__(self, folder):
        self.fd = os.open(core.home_of(folder), os.O_RDONLY | os.O_DIRECTORY)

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
    # not a vulnerability (S2083): the project's own home (CLAUDE_PROJECT_DIR or the cwd), not agent data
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


def latest_run_context(project):
    """Best-effort {run, slug, mode, route} from the active marker or the newest run folder of the project: its home's
    runs and the tickets and plans in its qa-out."""
    home, qa_out = core.project_home(project), Path(project) / "qa-out"
    ctx = {}
    try:
        marker = home / ".active"
        if marker.is_file() and not marker.is_symlink():
            m = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(m, dict) and float(m.get("expires") or 0) > time.time() and m.get("run_dir"):
                rdir = Path(m["run_dir"])
                ctx["run"] = rdir.name
                if m.get("slug"):
                    ctx["slug"] = str(m["slug"])
                _fill_run_meta(rdir, ctx)
                return ctx
    except (OSError, ValueError, TypeError):
        pass
    runs = []
    for folder in (home / "runs", qa_out):
        try:
            runs += [d for d in folder.iterdir() if d.is_dir() and not d.is_symlink() and (d / ".data").is_dir()]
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
    data = Path(run_dir) / ".data"
    slug = ctx.get("slug")
    run_file = (data / f"run-{slug}.json") if slug else None
    if not (run_file and run_file.is_file()):
        cands = sorted(data.glob("run-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        run_file = cands[0] if cands else None
    if run_file and run_file.is_file():
        if not slug:
            ctx["slug"] = run_file.stem.removeprefix("run-")
        try:
            doc = json.loads(run_file.read_text(encoding="utf-8-sig"))
            if isinstance(doc, dict):
                if doc.get("mode"):
                    ctx["mode"] = str(doc["mode"])
                if doc.get("target"):
                    ctx["route"] = core.norm_route(doc["target"])
                return
        except (OSError, ValueError):
            pass
    try:
        plan = json.loads((data / "plan.json").read_text(encoding="utf-8-sig"))
        if isinstance(plan, dict) and plan.get("kind"):
            ctx["mode"] = str(plan["kind"])
    except (OSError, ValueError):
        pass


def add_note(project: Path, text: str, kind: str = "nuisance", severity: str | None = None) -> JsonObj:
    """Record a manual user note in the project's plugin log (<home>/plugin-log.jsonl) and return the stored record."""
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
    home = core.project_home(proj, create=True)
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
    log = core.home_of(where) / LOG_NAME
    try:
        fd = os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return [], 0
            raw = fh.read(READ_CAP).decode("utf-8", "replace")
    except OSError:
        return [], 0
    items, bad = [], 0
    for line in raw.split("\n"):  # never splitlines(): an event's text may hold U+2028, U+2029 or U+0085
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
            if isinstance(doc, dict) and doc.get("type"):
                items.append((_line_hash(line), doc))
            else:
                bad += 1
        except ValueError:
            bad += 1
    return items, bad


def read_cursor(where):
    try:
        doc = json.loads((core.home_of(where) / CURSOR_NAME).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def write_cursor(where, line_hash, ts):
    core.write(core.home_of(where) / CURSOR_NAME, json.dumps({"ts": ts, "line_hash": line_hash}) + "\n")


def show_log(project: Path, *, limit: int = 30, event_type: str | None = None) -> str:
    """Compact local terminal view of recent events (raw local, secrets already scrubbed on write)."""
    items, _ = read_events(core.project_home(project))
    events = [d for _, d in items]
    if event_type:
        if event_type not in EVENT_TYPES:
            raise core.BadInput(f"plugin-log show: --type must be one of {', '.join(EVENT_TYPES)} (got {event_type!r})")
        events = [e for e in events if e.get("type") == event_type]
    if not events:
        return "no plugin-log events"
    lines = []
    for e in events[-max(1, int(limit or 30)) :]:
        et = e.get("type", "?")
        agent = e.get("agent") or "-"
        detail = (
            e.get("text")
            or e.get("reason")
            or e.get("detail")
            or e.get("error")
            or ("; ".join(e.get("items") or []))
            or (
                f"{e.get('status')} stop={e.get('stop_reason') or '-'} turns={e.get('turns', '-')}"
                if et == "run_summary"
                else ""
            )
            or e.get("cmd")
            or e.get("call")
            or ""
        )
        tag = f"{et}/{e['kind']}" if e.get("kind") else et
        lines.append(f"{e.get('ts', '?')}  {tag:20}  {agent:11}  {core.short(detail, 120)}")
    return "\n".join(lines)


def clear_log(project: Path) -> str:
    """Remove plugin-log.jsonl and .plugin-log.cursor from the project's home (exported digests stay)."""
    home = core.project_home(project)
    removed = []
    if not home.is_dir():
        return "nothing to clear"
    with _locked(home):  # a trim in flight would put the cleared log back
        for name in (LOG_NAME, CURSOR_NAME):
            p = home / name
            if p.exists() or p.is_symlink():
                p.unlink(missing_ok=True)
                removed.append(name)
    return f"cleared {', '.join(removed)}" if removed else "nothing to clear"


def drop_lines(where: Path, hashes: list[str]) -> int:
    """Remove the reported lines (by read_events' hash, once per time reported); lines logged since the report stay,
    all of them unreported. The cursor goes with its line: one that still stands in the log keeps marking what an
    earlier export reported. Returns how many went."""
    left = Counter(hashes)
    home = core.home_of(where)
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
