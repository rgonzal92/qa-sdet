"""The run folder's ground floor, below every module that reads a run: ticket keys and folder names, the project, the
run marker's run and its call trace, a brief's fields and MAY CHANGE lines, the plan's may_change. Imports only core
(ops builds run folders, dispatches and tears down on top of it)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import time
from collections import Counter
from pathlib import Path

from . import core

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterator

    from .contracts import JsonObj


KEY_RE = re.compile(r"[A-Z][A-Z0-9]+-\d+", re.ASCII)  # ASCII: Jira keys never hold other digits


def expand_keys(args, prefix=None):
    """['1234', 'ops-7,1250'] -> ['PROJ-1234', 'OPS-7', 'PROJ-1250'] (prefix from config jiraKeyPrefix)."""
    prefix = str(prefix or "").strip().rstrip("-")
    prefix = prefix.upper() if prefix.isascii() else prefix
    out = []
    for tok in (t for a in args for t in re.split(r"[,\s]+", a) if t):
        if tok.isascii() and tok.isdigit():
            if not prefix:
                raise core.BadInput(
                    f'set jiraKeyPrefix in {core.CONFIG} (e.g. "PROJ") to use bare numbers like {tok}, '
                    "or give full keys"
                )
            if not re.fullmatch(r"[A-Z][A-Z0-9]+", prefix, re.ASCII):
                raise core.BadInput(
                    f'jiraKeyPrefix in {core.CONFIG} must be a Jira project key like "PROJ" (got '
                    f"{core.short(prefix, 40)!r}); fix it, or give full keys"
                )
            key = f"{prefix}-{tok}"
        else:
            key = tok.upper() if tok.isascii() else tok  # "ß-12".upper() is "SS-12": non-ASCII must fail, not morph
        if not KEY_RE.fullmatch(key):
            raise core.BadInput(f"not a ticket number or key: {tok!r} (use 1234 or PROJ-1234)")
        if key not in out:
            out.append(key)
    if not out:
        raise core.BadInput("give ticket numbers or keys, e.g. 1234 1250 or PROJ-1234")
    return out


def route_slug(route):
    """C3 slug: '/form.html' -> form, '/incidents/4521' -> incidents-id, '/#/zones' -> zones, '/' -> home."""
    r = core.norm_route(route)
    path, _, frag = r.partition("#")
    segs = [x for x in (path + "/" + frag.lstrip("!")).split("/") if x]
    if segs and "." in segs[-1]:
        segs[-1] = segs[-1].rsplit(".", 1)[0] or segs[-1]  # '/.well-known' keeps its name
    segs = ["id" if x == ":id" else x for x in segs if x]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", "-".join(segs)).strip("-") or "home"


def run_label(keys=None, route=None, label=None, prefix=""):
    if keys:
        text = "+".join(keys[:3]) + (f"+{len(keys) - 3}more" if len(keys) > 3 else "")
    elif route is not None:
        text = route_slug(route)
    else:
        text = str(label or "").strip() or "run"
    # capped: a folder name over 255 bytes can't be created (a long qa-plan text label or route)
    return re.sub(r"[^A-Za-z0-9+._-]", "-", f"{prefix or ''}{text}")[:80]


def project_dir(project):
    """The project folder, or BadInput (a typo must not create a stray folder or report a silent no-op)."""
    project = Path(project).resolve()
    if not project.is_dir():
        raise core.BadInput(f"not a folder: {project}")
    return project


TICKET_SLUG_MAX = 50  # characters of the title part of a ticket's folder name


_TICKET_DIR_RE = re.compile(r"([A-Z][A-Z0-9]+-\d+)(?:-.+)?", re.ASCII | re.S)  # upper case: never plan-1, run-2


_APOSTROPHES_RE = re.compile("['`‘’]")


_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")


def ticket_slug(title: object, max_len: int = TICKET_SLUG_MAX) -> str:
    """A title as a folder name's words: lowercase ASCII joined by single hyphens ("Can't save: Café" ->
    'cant-save-cafe'), cut at a word boundary to `max_len` characters; '' when no letter or digit is left."""
    import unicodedata  # only where a title is named: not on every qa-mem call

    text = _APOSTROPHES_RE.sub("", core.as_text(title).strip())  # a contraction stays one word
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    slug = _NON_SLUG_RE.sub("-", text).strip("-")
    if max_len <= 0 or len(slug) <= max_len:
        return slug
    cut = slug.rfind("-", 0, max_len + 1)
    return slug[:cut] if cut >= max_len // 2 else slug[:max_len].rstrip("-")


def ticket_key(key: object) -> str:
    """A ticket key as its folder is named by it (upper case, as Jira writes it), or BadInput."""
    k = str(key or "").strip()
    k = k.upper() if k.isascii() else k  # "ß-12".upper() is "SS-12": non-ASCII must fail, not morph
    if not KEY_RE.fullmatch(k):
        raise core.BadInput(f"not a ticket key: {key!r} (use PROJ-1234)")
    return k


def ticket_folder_name(key: str, title: object = None) -> str:
    """The name of a ticket's folder in qa-out: <KEY>-<slug> ('PROJ-456', 'Fix API timeout' ->
    'PROJ-456-fix-api-timeout'), the bare <KEY> when the title leaves no slug. A title that starts with its key
    ('PROJ-456: Fix', '[PROJ-456] Fix') names it once."""
    k = ticket_key(key)
    lead = rf"^(?:\[\s*{re.escape(k)}\s*\]|{re.escape(k)})(?:\s*[:–—-]+\s*|\s+|$)"
    slug = ticket_slug(re.sub(lead, "", core.as_text(title).strip(), flags=re.I))
    return f"{k}-{slug}" if slug else k


def ticket_folder_key(name: str) -> str:
    """The key of a ticket's folder name ('PROJ-123', 'PROJ-123-login-validation' -> 'PROJ-123'); '' for any other
    folder: a dated or combined run, a text plan, runs/, init/."""
    m = _TICKET_DIR_RE.fullmatch(str(name))
    return m.group(1) if m else ""


def ticket_entries(root: Path, key: str) -> list[Path]:
    """Every entry named as a folder of ticket `key` (a link or a file too) in qa-out (root)'s tickets/ and, from before
    tickets/, at qa-out's top; a tickets/ that is a link is never read. By path in qa-out."""
    root = Path(root)
    tdir = root / core.TICKETS_DIR
    found: list[Path] = []
    for folder in (root, tdir):
        if folder == tdir and (tdir.is_symlink() or not tdir.is_dir()):
            continue
        try:
            found += [p for p in folder.iterdir() if ticket_folder_key(p.name) == key]
        except OSError:  # no qa-out yet
            continue
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def ticket_folders_for(qa_out: str | Path, key: str) -> list[Path]:
    """The real folders of ticket `key` in qa_out (tickets/<KEY>-<slug>/, tickets/<KEY>/, or an older one at qa-out's
    top; never a link or a file), by path: one, or none; two are a conflict the caller names."""
    want = str(key or "").strip()
    want = want.upper() if want.isascii() else want
    if not KEY_RE.fullmatch(want):
        return []
    return [p for p in ticket_entries(Path(qa_out), want) if p.is_dir() and not p.is_symlink()]


def ticket_and_plan_dirs(qa_out):
    """The folders of qa-out/tickets/ (never through a link) and of qa-out's top (text plans, older tickets; not one of
    RUN_ROOTS_ONLY): where a ticket's or a plan's run folder sits."""
    qa_out, out = Path(qa_out), []
    tdir = qa_out / core.TICKETS_DIR
    for folder, skip in ((tdir, ()), (qa_out, core.RUN_ROOTS_ONLY)):
        if folder == tdir and (tdir.is_symlink() or not tdir.is_dir()):
            continue
        try:
            out += [p for p in folder.iterdir() if p.is_dir() and not p.is_symlink() and p.name not in skip]
        except OSError:
            continue
    return out


def resolve_run_dir(project: str | Path, run_dir: str | Path, what: str) -> Path:
    """`--run`: a path, or a run folder's name: in qa-out/tickets/ or at qa-out's top (in both: a conflict), else in
    qa-out/runs/, else a ticket key's one folder (`--run PROJ-1` for qa-out/tickets/PROJ-1-<slug>/); resolved. `what`
    is the command, for errors."""
    target = Path(run_dir)
    if target.is_absolute() or target.exists():
        return target.resolve()
    qa_out = core.qa_out_of(project)
    tdir = qa_out / core.TICKETS_DIR
    tops = ([] if tdir.is_symlink() else [tdir / target]) + [qa_out / target]
    found = [p for p in tops if p.exists()]
    if len(found) > 1:
        both = ", ".join(p.relative_to(qa_out).as_posix() for p in found)
        raise core.BadInput(f"{what}: {run_dir} names two folders in {qa_out}: {both} (give --run with one of them)")
    if found:
        return found[0].resolve()
    if (qa_out / "runs" / target).exists():
        return (qa_out / "runs" / target).resolve()
    own = ticket_folders_for(qa_out, str(run_dir))
    if len(own) > 1:
        names = ", ".join(p.relative_to(qa_out).as_posix() for p in own)
        raise core.BadInput(
            f"{what}: several folders for {str(run_dir).strip().upper()} in {qa_out}: {names} (keep one: merge the "
            "others into it or move them away, or name one with --run <folder>)"
        )
    return (own[0] if own else qa_out / "runs" / target).resolve()


MARKER_HOURS = 8  # the guard ignores a marker after this (a crashed run)


RULES_CAP = 4000  # characters of the project's qa-rules.md a brief or prep takes (doctor names a longer one)


def read_rules(project: Path | None) -> str:
    """The project's qa-rules.md as the brief, prep and a trace take it: a regular file only (never a link), stripped,
    cut at RULES_CAP; "" without one or when it can't be read."""
    path = Path(project) / "qa-rules.md" if project else None
    if path is None or not path.is_file() or path.is_symlink():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[:RULES_CAP]
    except OSError:
        return ""


def dicts(o, k):
    """The dict entries of the list under key `k` of `o`; [] when it holds no list."""
    return [x for x in o.get(k) or [] if isinstance(x, dict)] if isinstance(o.get(k), list) else []


def flat(v):
    """A scalar as one line of text; '' for None, a dict or a list."""
    return " ".join(str(v).split()) if v is not None and (not isinstance(v, (dict, list))) else ""


MAY_CHANGE_LINES = 20  # the most `may_change` lines a brief passes on to its explorer


LINE_CHARS = 300  # plain_lines cuts each line to this many characters


def may_change(plan: JsonObj) -> tuple[list[str], bool]:
    """(The plan's `may_change` lines: what the user approved this run to create, edit or delete in the app; whether
    the field holds anything but such lines.) A line is one plain text; `none` approves nothing, and neither does a
    number or an object. Found live: an explorer whose case lacked its precondition created a shared record nobody had
    approved; the plan's test data and the charter said otherwise and bound nothing."""
    v = plan.get("may_change")
    items = _may_change_items(v)
    lines = plain_lines(items)
    return lines[:MAY_CHANGE_LINES], not isinstance(v, (list, type(None))) or len(lines) != len(items)


def may_change_cut(plan: JsonObj) -> tuple[int, int]:
    """(How many of the plan's `may_change` lines come after the first MAY_CHANGE_LINES: no brief passes them on; how
    many of the lines it does pass on are longer than LINE_CHARS characters: it passes on only their start.)"""
    lines = _full_lines(_may_change_items(plan.get("may_change")))
    return max(0, len(lines) - MAY_CHANGE_LINES), sum(len(x) > LINE_CHARS for x in lines[:MAY_CHANGE_LINES])


def _may_change_items(v: object) -> list[object]:
    """A plan's `may_change` as a list: one text written alone is one item."""
    return v if isinstance(v, list) else [] if v is None else [v]


def plain_lines(v: object) -> list[str]:
    """The lines of a list an agent wrote (a plan's `may_change`, a run's `changes`), each as one line of at most
    LINE_CHARS characters: only text counts, and a line that says none says nothing."""
    return [core.short(x, LINE_CHARS) for x in _full_lines(v)]


def _full_lines(v: object) -> list[str]:
    """plain_lines before the cut: each text item of the list on one line, the ones that say none left out."""
    lines = [flat(x) for x in (v if isinstance(v, list) else []) if isinstance(x, str)]
    return [x for x in lines if x and not re.fullmatch(r"(?:none|nothing|n/a|-)\.?", x, re.I)]


def brief_may_change(brief: str) -> list[str] | None:
    """What a brief told its explorer it may change: the approved lines, [] for `MAY CHANGE: nothing`, and None for a
    brief with no such block (one written before the rule, or for an older version's locators run): it promised nothing, so nothing a run did
    under it is held against it. The first block is dispatch's own: the card and the rules come after it."""
    m = re.search(r"^MAY CHANGE(: nothing\b| \()[^\n]*\n((?:- [^\n]*(?:\n|$))*)", brief, re.M)
    if not m:
        return None
    return [] if m.group(1).startswith(":") else [x[2:] for x in m.group(2).splitlines()]


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def brief_fields(run_dir: str | Path, slug: str) -> dict[str, str]:
    """The `name: value` lines of the head of <run-folder>/.data/brief-<slug>.md (_brief_head: route, target, out, slug,
    run_id, mode, ...), up to its first `## ` section: what the card and page text below say never names the run. {}
    without a brief."""
    out: dict[str, str] = {}
    for line in read_text(Path(run_dir) / ".data" / f"brief-{slug}.md").splitlines():
        if line.startswith("## "):
            break
        m = re.fullmatch(r"([a-z_]+): (.+)", line)
        if m and m.group(1) not in out:
            out[m.group(1)] = m.group(2).strip()
    return out


def run_skeleton(fields: dict[str, str], cfg: JsonObj, mode: str) -> JsonObj:
    """A run file as a tool starts it from its brief's fields (brief_fields): INCOMPLETE, build unknown, nothing found
    yet. `target` is the route the run started on, as an explorer writes it: memory keeps routes under qaBaseUrl, and a
    full URL under a base path is no page it knows (the way into a detail page it learned led nowhere)."""
    target = fields.get("target", "")
    base = str(cfg.get("qaBaseUrl") or "").rstrip("/")
    rest = target[len(base) :] if base and target.startswith(base) else None
    start = (rest or "/") if rest is not None and rest[:1] in ("", "/", "#", "?") else target
    return {
        "run_id": fields.get("run_id", ""),
        "mode": mode,
        "target": start,
        "build": core.UNKNOWN,
        "status": "INCOMPLETE",
        "summary": "",
        "env": {"url": target, "browser": cfg.get("browser")},
        "notes": "",
        "pages": [],
    }


AUTO_LOCATORS_MAX, AUTO_LOCATORS_BYTES = 400, 128 * 1024  # the sidecar's lines read, and its size past which none adds


def auto_locators_path(run_dir: str | Path, slug: str) -> Path:
    """<run-folder>/.data/auto-locators-<slug>.jsonl: the locators the run's tools saw work, for ingest to save."""
    return Path(run_dir) / ".data" / f"auto-locators-{slug}.jsonl"


def append_auto_locator(run_dir: str | Path, slug: str, rec: JsonObj) -> None:
    """One line of the sidecar: {route, locator, source, exact} or {route_hint}. One O_APPEND write (parallel calls
    keep each other's lines), never through a link, nothing once it is full; never fails the call that saw it."""
    path = auto_locators_path(run_dir, slug)
    try:
        if path.parent.is_dir() and not (path.is_file() and path.stat().st_size > AUTO_LOCATORS_BYTES):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except OSError:
        pass


def read_auto_locators(run_dir: str | Path, slug: str) -> list[JsonObj]:
    """The sidecar's first AUTO_LOCATORS_MAX distinct records (a link or a line not a JSON object: none). A locator
    used again is one record: a step every case repeats wrote a line each and crowded later ones out. A route hint
    always counts: their order names the page each later line was on."""
    path = auto_locators_path(run_dir, slug)
    if path.is_symlink():
        return []
    out, seen = [], set()
    for line in read_text(path).splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or ("route_hint" not in rec and line in seen):
            continue
        seen.add(line)
        out.append(rec)
        if len(out) >= AUTO_LOCATORS_MAX:
            break
    return out


def page_route(url: object) -> str:
    """The memory route of a page URL: under qaBaseUrl, as run_skeleton writes a target; '' for another site's."""
    url = core.as_text(url)
    base = str(core.config().get("qaBaseUrl") or "").rstrip("/")
    rest = url[len(base) :] if base and url.startswith(base) else None
    if rest is None or rest[:1] not in ("", "/", "#", "?"):
        return "" if "://" in url else core.norm_route(url)
    return core.norm_route(rest or "/")


def read_marker(qa_out: str | Path) -> JsonObj | None:
    """The run marker in qa_out (.active, a JSON object, never through a link); None without one or when unreadable."""
    try:
        path = Path(qa_out) / ".active"
        if not path.is_file() or path.is_symlink():
            return None
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) else None


def live_marker(qa_out: str | Path) -> JsonObj | None:
    """read_marker's marker while it has not expired, else None."""
    m = read_marker(qa_out)
    try:
        return m if m is not None and float(m.get("expires") or 0) > time.time() else None
    except (TypeError, ValueError):
        return None


def run_of(qa_out):
    """(marker, run folder, slug) of the explorer run the marker in a project's qa-out names, or None (a marker with no
    run folder, a malformed marker, a run folder of another project)."""
    m = read_marker(qa_out)
    if m is None or not (m.get("run_dir") and m.get("slug")):
        return None
    rdir = Path(str(m["run_dir"]))
    return (m, rdir, str(m["slug"])) if core.is_run_dir(rdir) and core.qa_out_of(rdir) == Path(qa_out) else None


def live_run():
    """(marker, run folder, slug) of the explorer run a live marker names: the one in the working folder's qa-out, else
    in CLAUDE_PROJECT_DIR's (the first marker found decides); None without one, or when it expired."""
    for base in dict.fromkeys(b for b in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")) if b):
        found = run_of(core.qa_out_of(base))
        if not found:
            continue
        try:
            live = float(found[0].get("expires") or 0) > time.time()
        except (TypeError, ValueError):
            live = False
        return found if live else None
    return None


def live_in(root: str | Path, run: str | Path) -> bool:
    """Whether the live run marker of qa-out (root) names `run` as the folder its explorer works in."""
    found = run_of(root)
    if not found:
        return False
    try:
        live = float(found[0].get("expires") or 0) > time.time()
    except (TypeError, ValueError):
        live = False
    return live and found[1].resolve() == Path(run).resolve()


@contextlib.contextmanager
def qa_out_lock(root: str | Path) -> Iterator[None]:
    """qa-out's lock (flock on the folder itself): no report, index or folder move runs over another. Released before
    a nested lock or write_report: a process that takes it twice waits on itself."""
    import fcntl

    fd = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def next_bug(run_dir):
    """BUG-<n> of the next draft in run_dir: the highest number in its bugs/ + 1 (explorers run one at a time)."""
    numbers = [
        int(m.group(1)) for p in (Path(run_dir) / "bugs").glob("BUG-*.md") if (m := re.fullmatch(r"BUG-(\d+)", p.stem))
    ]
    return f"BUG-{max(numbers, default=0) + 1}"


def trace_lines(root, expires):
    """[(raw line, record)] of this marker in qa-out/.active.progress: the hooks' lines, read through no link or FIFO."""
    out = []
    try:
        fd = os.open(root / ".active.progress", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return out
            text = fh.read(1 << 20).decode("utf-8", "replace")
    except OSError:
        return out
    for raw in text.splitlines():
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("e") == expires:
            out.append((raw, r))
    return out


def trace_totals(recs):
    """Where the run's time went, from the guard's request lines (t q) and PostToolUse's result lines (pw, w, o): a
    request pairs with its result by tool_use_id, else by command key in order (a denied call never runs). model_s is
    the time from the last result, or a denial, to the next request (the model thinking: once for calls sent together).
    An older trace's after-the-cases mark (`f`) is read as any other result line. An image Read (`t` img) is no call
    and takes no time: only browser_totals counts it."""
    num = lambda r: r.get("ts") if isinstance(r.get("ts"), (int, float)) and not isinstance(r.get("ts"), bool) else None
    counts = {"a": 0, "c": 0, "d": 0}
    secs = {"a": 0.0, "c": 0.0}
    model, last_result, first_ts, last_ts = 0.0, None, None, None
    denials, blockers, pending, results = Counter(), Counter(), [], []
    for r in recs:
        ts = num(r)
        if ts is None or r.get("t") == "img":
            continue
        first_ts = ts if first_ts is None else min(first_ts, ts)
        last_ts = ts if last_ts is None else max(last_ts, ts)
        if r.get("t") == "q" and r.get("d") in counts:
            counts[r["d"]] += 1
            if last_result is not None:
                model += max(0.0, ts - last_result)
            last_result = None  # one wait for the model per result: calls sent with this one add none
            if r["d"] == "d":
                denials[str(r.get("w") or "?")] += 1
                last_result = ts  # answered at once: the model's next wait starts here
                continue
            if r["d"] == "c" and r.get("w"):
                blockers[str(r["w"])] += 1
            pending.append(r)
        elif r.get("t") in ("pw", "w", "o"):
            last_result = ts if last_result is None else max(last_result, ts)
            q = next((x for x in pending if r.get("id") and x.get("id") == r["id"]), None) or next(
                (x for x in pending if r.get("k") and x.get("k") == r["k"]), None
            )
            took = max(0.0, ts - q["ts"]) if q is not None else 0.0
            if q is not None:
                pending.remove(q)
                secs[q["d"]] += took
            results.append((r, took))
    return {
        "calls": sum(counts.values()),
        "approved": counts["a"],
        "unapproved": counts["c"],
        "denied": counts["d"],
        "approved_s": round(secs["a"], 2),
        "unapproved_s": round(secs["c"], 2),
        "model_s": round(model, 2),
        "denials": dict(denials.most_common(10)),
        "blockers": dict(blockers.most_common(10)),
        "trace_s": round(last_ts - first_ts, 2) if last_ts is not None else 0,
        "fail_calls": sum(1 for r, _ in results if r.get("ok") == 0),
        "verbs": verb_totals(results),
        **browser_totals(recs),
    }


SNAPSHOT_MODES = ("inline", "file", "depth", "scoped", "boxes")  # posttooluse.snapshot_modes' keys


def browser_totals(recs):
    """What filled the explorer's prompt, each key only when it is not 0 (an older trace has none): image_reads (the
    images it read), pw_bytes and pw_max_bytes (the bytes its browser calls printed: all, and the most of one),
    snapshots (how its snapshots were taken: posttooluse.snapshot_modes)."""
    count = lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
    sizes = [count(r.get("rb")) for r in recs if r.get("t") == "pw"]
    snaps = Counter()
    for r in recs:
        if r.get("t") == "pw" and isinstance(r.get("sn"), dict):
            snaps.update({k: count(r["sn"].get(k)) for k in SNAPSHOT_MODES})
    out = {
        "image_reads": sum(1 for r in recs if r.get("t") == "img"),
        "pw_bytes": sum(sizes),
        "pw_max_bytes": max(sizes, default=0),
        "snapshots": {k: snaps[k] for k in SNAPSHOT_MODES if snaps[k]},
    }
    return {k: v for k, v in out.items() if v}


VERB = re.compile(r"[a-z][a-z:-]*")  # posttooluse.VERBS' words: a verb, never an argument


def verb_totals(results):
    """{verb: {n, s, fail}} of the 8 verbs the run spent most time in: a result's verbs (`v`, else its call's first
    word), its time split evenly between them, its failure its last one's (a chain's exit is its last command's)."""
    stats: dict[str, list[float]] = {}
    for r, took in results:
        verbs = [v for v in str(r.get("v") or str(r.get("s") or "").split(" ", 1)[0]).split() if VERB.fullmatch(v)]
        for i, v in enumerate(verbs):
            n, s, fail = stats.setdefault(v, [0, 0.0, 0])
            stats[v] = [n + 1, s + took / len(verbs), fail + int(r.get("ok") == 0 and i == len(verbs) - 1)]
    top = sorted(stats.items(), key=lambda kv: (-kv[1][1], kv[0]))[:8]
    return {v: {"n": int(n), "s": round(s, 2), "fail": int(fail)} for v, (n, s, fail) in top}


def capture_dirs(project):
    """The .playwright-cli/ folders of a project. playwright-cli writes one under the folder it is called from: the
    project, qa-out/, a run folder, tickets/ or runs/ (qa-out/tickets/<run-folder> and qa-out/runs/<run-folder> too). A link is never
    followed."""
    out_dir = Path(project) / "qa-out"
    folders = [Path(project), out_dir, *(d for d in out_dir.glob("*") if not d.is_symlink())]
    for sub in (out_dir / core.TICKETS_DIR, out_dir / "runs"):
        folders += [d for d in sub.glob("*") if not d.is_symlink() and not sub.is_symlink()]
    return [top for top in (h / ".playwright-cli" for h in folders) if top.is_dir() and not top.is_symlink()]
