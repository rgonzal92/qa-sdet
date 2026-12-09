"""A run folder's layout and this attempt's run file. Every path under <run-folder>/.data is named here: plan.json, each
page's run, brief and prior files, its browser files (the request and console logs, bodies, probes, auto-locators) and
call trace, consumers.json, next-action.json, history.jsonl, jira-dups.json, the raw images and the case images an
earlier attempt left (prior-evidence/); with the explorer's folders beside it. The page slug inside a file name is
written and read back here only, and so is every evidence image name (a case's, a capture's, a bug's, the console
card's: built as the plan gives the id, recognised in any letter case) with the confinement of a path to evidence/.
Here too: which run file belongs to this attempt (the run id decides, the file's mtime only for a file with none), its
one read and its write under the lock, and the run file's shape (ADR 0005: the fields `qa-mem record` takes, the key
each list entry is replaced by, the skeleton a tool starts it from, check_run). Imports only core, workspace and
brief_format."""

from __future__ import annotations

import _thread
import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

from . import brief_format, core, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterable, Iterator

    from .contracts import JsonObj


DATA = ".data"  # the tool's own files in a run folder; spelled only here (the guard names only a page file's name)
CLOSED = ("COMPLETED", "BLOCKED")  # a run file status `qa-mem finish --close` leaves: its explorer is done


@core.record
class RunMode:
    """One run mode (GLOSSARY: Run mode) and what it asks of the tool: every place that differs by mode reads one of
    these answers, so a new mode is one row of MODES (found by review: adding spot-check edited 10 lines in 9 modules)."""

    name: str  # as the brief head, the run marker and the run file spell it
    open_ended: bool  # it explores the whole page until its stop condition: page-start maps it, its card lists the open sections
    ticketed: bool  # it belongs to a ticket: its ACs, its test data and the whole dispatch gate
    visit: bool  # it counts as a visit of its page in memory (a spot-check checked one component: ADR 0021)
    stop_reason: bool  # its explorer says why its loop ended (a ticket run stops after its cases)
    precheck: bool = False  # read-only live-check pass before approvals: writes .data/precheck.json, never run-*.json


MODES = (
    RunMode("ticket", open_ended=False, ticketed=True, visit=True, stop_reason=False),
    RunMode("explore", open_ended=True, ticketed=False, visit=True, stop_reason=True),
    RunMode("spot-check", open_ended=False, ticketed=False, visit=False, stop_reason=True),
    RunMode("precheck", open_ended=False, ticketed=False, visit=False, stop_reason=False, precheck=True),
)
PRECHECK_RUN_SLUG = "precheck"  # run-precheck.json: coordinator-recorded BLOCKED (blocked_by: precheck) cases
MODE_NAMES = tuple(m.name for m in MODES)


def mode(name: object) -> RunMode | None:
    """The run mode `name` spells, as written; None for one that is no mode (an older version's map or locators run)."""
    return next((m for m in MODES if m.name == name), None)


def is_precheck(name: object) -> bool:
    """Whether `name` is the read-only live-precheck mode (RunMode.precheck)."""
    return bool((m := mode(name)) and m.precheck)


SLUG = r"[\w.-]+"  # a page's slug: one file-name word (workspace.route_slug writes it; '/.well-known' keeps its dot)
_SLUG_RE = re.compile(SLUG)
# the explorer's folders: dispatch makes them (a shell redirect into one makes no folder), the teardown (prune) drops
# the ones left empty (an empty bugs/ reads as "bugs were found") and scratch/ whole
EXPLORER_SUBDIRS = ("bugs", "evidence", "repro", "scratch")
# one explorer's browser session: its request numbers, body verdicts and api-probe calls name no call of the next one
BROWSER = {
    "requests": "requests-{}.log",
    "console": "console-{}.log",
    "bodies": "bodies-{}.json",
    "probes": "probes-{}.jsonl",
    "auto-locators": "auto-locators-{}.jsonl",
}
# a page's files in the data folder, each <kind>-<slug>.<ext>; KINDS, an alternation of them for a pattern
PAGE_KINDS = ("run", "brief", "prior", "trace", *BROWSER)
KINDS = "|".join(map(re.escape, PAGE_KINDS))
# what a brief's path looks like in a prompt or hook input: (run folder, slug)
BRIEF_PATH = rf"(.+)/{re.escape(DATA)}/brief-({SLUG})\.md"
_BRIEF_RE = re.compile(BRIEF_PATH)
_PAGE_FILE_RE = re.compile(rf"(run|prior)-({SLUG})\.json")


# ---------- paths ----------
def data(run: str | Path) -> Path:
    return Path(run) / DATA


def require_dir(run: str | Path, what: str, *, need_data: bool = True) -> Path:
    """`run` resolved, once it is a run folder (core.is_run_dir) that exists and, with `need_data`, holds its data
    folder; else BadInput naming `what`, the command. A folder made before the plan is written needs no data folder."""
    path = Path(run).resolve()
    if not core.is_run_dir(path) or not (data(path) if need_data else path).is_dir():
        if (
            path.is_dir()
            and path.parent.name == core.ARCHIVE_DIR
            and path.parent.parent.name == "qa-out"
            and (key := workspace.ticket_folder_key(path.name))
        ):
            raise core.BadInput(
                f"{what}: {run} is an archived ticket folder; restore it first with "
                f"`qa-mem rundir '{path.parent.parent.parent}' --keys {key}`"
            )
        raise core.BadInput(f"{what}: not a run folder ({core.RUN_DIR_HINT}): {run}")
    return path


def plan(run: str | Path) -> Path:
    return data(run) / "plan.json"


def consumers(run: str | Path) -> Path:
    """The consumer finder's saved walk of a change (`qa-mem consumers --save`): impact_map reads it."""
    return data(run) / "consumers.json"


def consumers_routes(run: str | Path) -> Path:
    """The consumer finder's saved walks of routes (`qa-mem consumers --route --save`), kept apart from a change's
    (found by audit: a route's walk replaced the ticket's): an exploration's impact map reads it."""
    return data(run) / "consumers-routes.json"


def next_action(run: str | Path) -> Path:
    return data(run) / "next-action.json"


def history(run: str | Path) -> Path:
    return data(run) / "history.jsonl"


def jira_dups(run: str | Path) -> Path:
    return data(run) / "jira-dups.json"


def releases(run: str | Path) -> Path:
    """Optional externally resolved release metadata for JIRA.md (never written by qa-mem)."""
    return data(run) / "releases.json"


def precheck(run: str | Path) -> Path:
    """The run folder's live precheck results and the resolution plans last shown (.data/precheck.json), written only
    by qa-mem (ADR 0005)."""
    return data(run) / "precheck.json"


def raw(run: str | Path) -> Path:
    """Where `qa-mem evidence` keeps an image as the browser took it (every BUG-* one, or --keep-raw)."""
    return data(run) / "raw"


def prior_evidence(run: str | Path) -> Path:
    """Where dispatch moves a case's earlier images when it gives the case again: the report and the stop check find
    a case's images in evidence/ by name, and an earlier attempt's are no evidence of this one."""
    return data(run) / "prior-evidence"


# ---------- evidence images ----------
# An image is named after its owner's id as the plan gives it (TC-1, BUG-1): its own `<id>.png`, a capture's or an
# additional one `<id>-<slug>.png`, the console card `BUG-<n>-console.png`. Written as given, recognised ignoring
# letter case (tc-1.png is TC-1's; #74 decision 7).
EVIDENCE = "evidence"  # the explorer's images folder (EXPLORER_SUBDIRS)
NAMED_ID_RE = re.compile(r"[\w.-]{1,40}")  # an id safe to name images by: <id>.png names no path out of evidence/
_IMAGE_SLUG_HEAD, _IMAGE_SLUG_TAIL = "[A-Za-z]", "[A-Za-z0-9._-]"
_BUG_ID_RE = re.compile(r"BUG-\d+", re.I | re.A)
# a capture's slug as run-cases takes it: starts with an ASCII letter so it can never name a sibling hyphen-numbered
# case id like TC-1-2; well under a file name's 255 bytes
CAPTURE_SLUG_RE = re.compile(rf"{_IMAGE_SLUG_HEAD}{_IMAGE_SLUG_TAIL}{{0,59}}")
CONSOLE = "console"  # the console card's slug: BUG-<n>-console.png


def evidence_dir(run: str | Path) -> Path:
    return Path(run) / EVIDENCE


def evidence_rel(name: str) -> str:
    """`evidence/<name>`: an evidence file's path in its run folder, as the run file and the report write it."""
    return f"{EVIDENCE}/{name}"


def image_name(owner: str, slug: str = "") -> str:
    """`<owner>.png`, or `<owner>-<slug>.png` with a slug: owner a case's id or a bug's BUG-<n>, as written."""
    return f"{owner}-{slug}.png" if slug else f"{owner}.png"


def console_card_name(bid: str) -> str:
    """The console card's name of bug `bid`: BUG-<n>-console.png."""
    return image_name(bid, CONSOLE)


def image_slug(name: str, owner: str) -> str | None:
    """What file `name` is of `owner`'s images, its letter case ignored: '' for its own image (`<owner>.png`), the slug
    as written for `<owner>-<slug>.png` (`console` the console card's), None for none of them (TC-10.png and TC-1-2.png
    are not TC-1's: a case slug starts with an ASCII letter so a hyphen-numbered case id cannot collide; BUG-<n> ids are
    strictly numeric, so BUG-1-2.png remains BUG-1's additional screenshot)."""
    head = "[A-Za-z0-9]" if _BUG_ID_RE.fullmatch(owner) else _IMAGE_SLUG_HEAD
    m = re.fullmatch(rf"{re.escape(owner)}(?:-({head}{_IMAGE_SLUG_TAIL}*))?\.png", name, re.I | re.A)
    return None if m is None else m.group(1) or ""


def image_owner(name: str, owners: Iterable[str]) -> str | None:
    """Which owner among `owners` owns evidence file `name`, ignoring letter case: the longest matching owner wins
    (an exact `<owner>.png` beats a shorter prefix `<owner>-<slug>.png`), or None if none matches. Prevents a
    hyphen-suffixed sibling case id like `TC-1-a` from having its images claimed by `TC-1`."""
    best: tuple[int, int, str] | None = None
    for o in owners:
        if not o or (slug := image_slug(name, o)) is None:
            continue
        rank = (len(o), 1 if slug == "" else 0, o)
        if best is None or rank[:2] > best[:2]:
            best = rank
    return best[2] if best else None


def is_image_of(name: str, owners: Iterable[str]) -> bool:
    """Whether `name` is one of the owners' images (image_slug)."""
    return any(image_slug(name, o) is not None for o in owners)


def is_console_card(name: str, bid: str) -> bool:
    return (image_slug(name, bid) or "").lower() == CONSOLE


def is_bug_image(name: str) -> bool:
    """Whether `name` is a bug's image (BUG-<anything>, in any case): evidence keeps its unmodified copy always."""
    return name.upper().startswith("BUG-")


def find_image(names: Iterable[str], owner: str, slug: str = "") -> str:
    """The name `owner`'s image `slug` has among `names` (an evidence folder's listing), its letter case ignored: as
    image_name writes it when it is listed so, or none is, else the first spelling listed."""
    want, names = image_name(owner, slug), tuple(names)
    if want in names:
        return want
    found = (x for x in names if (s := image_slug(x, owner)) is not None and s.lower() == slug.lower())
    return next(found, want)


def evidence_png(path: str | Path, must_exist: bool = True) -> Path:
    """A .png inside <run-folder>/evidence/ (a run in qa-out/tickets, qa-out/runs or qa-out): its folder's real path
    and its name as written, or BadInput. Its owner is the folder holding the run's qa-out as the path names it (the
    project); the png's real path must stay inside it (a link to another project's evidence, or a run folder linked
    elsewhere, is refused). A name that is a link is checked where it leads but acted on as itself: writing or
    removing the image replaces or removes the link, never the file it names (#171: a case image linked to a bug's
    image deleted it). must_exist=False: an image about to be taken."""
    shape = lambda q: q.suffix.lower() == ".png" and q.parent.name == EVIDENCE and core.is_run_dir(q.parent.parent)
    given = Path(os.path.abspath(os.path.expanduser(str(path))))  # lexical: links not followed yet
    p = Path(os.path.realpath(given))
    qa_out = next((a for a in given.parents if a.name == "qa-out"), None)  # lexical: the qa-out the path names
    project = Path(os.path.realpath(qa_out.parent)) if qa_out else None
    named = Path(os.path.realpath(given.parent)) / given.name  # the name itself, in its folder's real place
    inside = project and p.is_relative_to(project) and named.is_relative_to(project)
    if not (shape(given) and shape(p) and shape(named) and inside):
        raise core.BadInput(f"evidence: only .png files inside <run-folder>/evidence/ of this project ({path})")
    if must_exist and not p.is_file():
        raise core.BadInput(f"evidence: no such image {path}")
    return named


def new_image(run: str | Path, owner: str, slug: str = "") -> Path:
    """Where `owner`'s image `slug` is about to be taken (image_name), its evidence folder made: evidence_png's path.
    A non-empty slug must match `image_slug` for `owner` (e.g. a case slug starts with an ASCII letter)."""
    name = image_name(owner, slug)
    if slug and image_slug(name, owner) is None:
        raise core.BadInput(f"evidence: invalid image slug {slug!r} for {owner} (start with an ASCII letter)")
    evidence_dir(run).mkdir(exist_ok=True)
    return evidence_png(evidence_dir(run) / name, must_exist=False)


def evidence_names(run: str | Path) -> tuple[str, ...]:
    """The names in <run-folder>/evidence/, listed once for a report's every reader of a case's or a bug's images
    (results.case_evidence_paths, bug_draft.evidence): () for none, or for a folder that is a link."""
    ev = evidence_dir(run)
    if ev.is_symlink() or not ev.is_dir():
        return ()
    try:
        return tuple(sorted(os.listdir(ev)))
    except OSError:
        return ()


def staged(png: Path) -> Path:
    """Where an evidence image is written before evidence.finish has checked and annotated it: a dot-temp name beside
    it, which no reader of evidence/ lists (it does not end in .png) and the teardown prunes (temp_files). A screenshot
    written late, after its call was killed, lands here, never under the evidence name."""
    return png.with_name(f".{png.name}.tmp")


def run_file(run: str | Path, slug: str) -> Path:
    return data(run) / f"run-{slug}.json"


def brief(run: str | Path, slug: str) -> Path:
    return data(run) / f"brief-{slug}.md"


def prior(run: str | Path, slug: str) -> Path:
    """The earlier attempt's run file as dispatch saved it, for results.carry_prior: outside run-*.json, which the
    loaders glob."""
    return data(run) / f"prior-{slug}.json"


def trace(run: str | Path, slug: str) -> Path:
    """The page's call trace, kept when its run marker stops."""
    return data(run) / f"trace-{slug}.jsonl"


def browser_file(run: str | Path, slug: str, kind: str) -> Path:
    """One of the page's browser files: `kind` a key of BROWSER."""
    return data(run) / BROWSER[kind].format(slug)


def browser_files(run: str | Path, slug: str) -> list[Path]:
    return [browser_file(run, slug, k) for k in BROWSER]


def _lock(run: str | Path, slug: str) -> Path:
    return data(run) / f".run-{slug}.lock"


def is_slug(slug: object) -> bool:
    return isinstance(slug, str) and _SLUG_RE.fullmatch(slug) is not None


def slug_of(path: str | Path) -> str:
    """The page slug of a run file or its prior copy's name; '' for any other file."""
    m = _PAGE_FILE_RE.fullmatch(Path(path).name)
    return m.group(2) if m else ""


def page_of(path: str | Path) -> tuple[Path, str] | None:
    """(run folder, slug) of a run file's path; None for any other file."""
    p = Path(path)
    m = _PAGE_FILE_RE.fullmatch(p.name)
    return (p.parent.parent, m.group(2)) if m and m.group(1) == "run" and p.parent.name == DATA else None


def brief_of(text: str) -> tuple[Path, str] | None:
    """(run folder, slug) of a brief's path as text (hook input, a prompt's `brief=` line); None for anything else."""
    m = _BRIEF_RE.fullmatch(text)
    return (Path(m.group(1)), m.group(2)) if m else None


def run_files(run: str | Path) -> list[Path]:
    """The folder's run files, one per page, by name."""
    return sorted(data(run).glob("run-*.json"))


def briefs(run: str | Path) -> list[Path]:
    return sorted(data(run).glob("brief-*.md"))


def prior_slugs(run: str | Path) -> list[str]:
    """The pages whose earlier attempt's copy is still waiting to be merged back (results.carry_prior)."""
    return [s for p in sorted(data(run).glob("prior-*.json")) if (s := slug_of(p))]


def temp_files(run: str | Path) -> list[Path]:
    """The page snapshots and map images a run leaves in its data folder, and the dot-temp files in evidence/ (a staged
    image a killed call wrote late, or an image write cut short): the teardown prunes them."""
    d, ev = data(run), evidence_dir(run)
    snaps = [*d.glob("snapshot*.md"), *d.glob("map-*.png")] if d.is_dir() and not d.is_symlink() else []
    return snaps + ([*ev.glob(".*.tmp")] if ev.is_dir() and not ev.is_symlink() else [])


def brief_fields(run: str | Path, slug: str) -> brief_format.BriefHead:
    """The head of the page's brief (brief_format.head); every field empty without a brief."""
    return brief_format.head(workspace.read_text(brief(run, slug)))


# ---------- the one read ----------
def read(path: str | Path) -> tuple[object, str]:
    """(the JSON in a run folder's file, '') or (None, why): 'missing', or the name of the error that kept it unread.
    One encoding (UTF-8, a byte-order mark read past) and one set of errors for every reader."""
    try:
        # not a vulnerability (S2083): callers pass this module's names inside the run folder
        return json.loads(Path(path).read_text(encoding="utf-8-sig")), ""  # NOSONAR
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, RecursionError) as e:
        return None, type(e).__name__


def load(run: str | Path, slug: str) -> JsonObj | None:
    """The page's run file as an object, whichever attempt wrote it; None when it is missing, unreadable or no
    object."""
    doc, _ = read(run_file(run, slug))
    return doc if isinstance(doc, dict) else None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def dispatched(run: str | Path, slug: str) -> float:
    """When this attempt's brief was written (dispatch writes it at every dispatch, a --resume's too): the one clock of
    the page's end (audit.owed); 0 without a brief."""
    return _mtime(brief(run, slug))


def is_attempt(run: str | Path, slug: str, doc: JsonObj, run_id: str = "") -> bool:
    """Whether run file `doc` of the page is this attempt's, the one its brief (or `run_id`, the run marker's) names:
    the run id decides. The file's time decides only when it or the brief has no run id: then one older than the
    brief is an earlier dispatch's (--resume, --retest and a re-run keep the route's run file)."""
    want = run_id or brief_fields(run, slug).run_id
    have = doc.get("run_id")
    if want and isinstance(have, str) and have:
        return have == want
    return _mtime(run_file(run, slug)) >= dispatched(run, slug)


def attempt_state(run: str | Path, slug: str, run_id: str = "") -> tuple[JsonObj | None, str]:
    """(this attempt's run file, '') or (None, why): 'missing', the read error's name, 'not an object', or 'earlier'
    (the file is an earlier attempt's: is_attempt)."""
    doc, why = read(run_file(run, slug))
    if why:
        return None, why
    if not isinstance(doc, dict):
        return None, "not an object"
    return (doc, "") if is_attempt(run, slug, doc, run_id) else (None, "earlier")


def attempt(run: str | Path, slug: str, run_id: str = "") -> JsonObj | None:
    """This attempt's run file of the page, or None (attempt_state says why)."""
    return attempt_state(run, slug, run_id)[0]


# ---------- the live run ----------
@core.record
class LiveRun:
    """The explorer run a project's run marker names, live or not: every reader's one read of it."""

    marker: JsonObj  # qa-out/.active as read
    run: Path  # the run folder it names
    slug: str  # the page's slug
    run_id: str  # the run id of the page's brief, else the marker's; "" for neither
    started: float  # when the marker was started (its expiry less MARKER_HOURS); 0 for a marker with no expiry
    live: bool  # not expired (marker_expiry)


def named_run(qa_out: str | Path, now: float | None = None) -> LiveRun | None:
    """The explorer run the marker in a project's qa-out names, live or expired, or None (no marker, a malformed one, no
    run folder or slug, a run folder of another project)."""
    m = workspace.read_marker(qa_out)
    if m is None or not (m.get("run_dir") and m.get("slug")):
        return None
    rdir, slug = Path(str(m["run_dir"])), str(m["slug"])
    if not (core.is_run_dir(rdir) and core.qa_out_of(rdir) == Path(qa_out)):
        return None
    run_id = brief_fields(rdir, slug).run_id or str(m.get("run_id") or "")
    expires = workspace.marker_expiry(m, now)
    started = expires - workspace.MARKER_HOURS * 3600 if expires else 0.0
    return LiveRun(m, rdir, slug, run_id, started, workspace.is_live(m, now))


def live_run(now: float | None = None) -> LiveRun | None:
    """The live explorer run of the working folder's qa-out, else of CLAUDE_PROJECT_DIR's (the first marker found
    decides); None without one, or when it expired."""
    for base in dict.fromkeys(b for b in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")) if b):
        found = named_run(core.qa_out_of(base), now)
        if found:
            return found if found.live else None
    return None


def live_in(root: str | Path, run: str | Path, now: float | None = None) -> bool:
    """Whether the live run marker of qa-out (root) names `run` as the folder its explorer works in. A live marker
    started by hand names no folder: it may work in any, so it holds every one in place."""
    m = workspace.read_marker(root)
    if m is not None and not (m.get("run_dir") and m.get("slug")) and workspace.is_live(m, now):
        return True
    found = named_run(root, now)
    return bool(found and found.live and found.run.resolve() == Path(run).resolve())


# ---------- the write, always under the lock ----------
_HELD: set[tuple[str, int]] = set()  # (lock file, thread) this process holds: a write inside its own lock goes on


@contextlib.contextmanager
def locked(run: str | Path, slug: str) -> Iterator[None]:
    """One writer of the page's run file at a time: each read, change and write of it is one step. A thread that holds
    it already goes on (finish merges the earlier attempt back inside its own step). Never through a link."""
    with _flocked(_lock(run, slug)):
        yield


def walk_locked(run: str | Path) -> contextlib.AbstractContextManager[None]:
    """One writer of the saved walk at a time: its read, join and write are one step (found by audit: two route walks
    saved at once each joined only itself to the old file, and the last write won)."""
    return _flocked(data(run) / ".consumers.lock")


@contextlib.contextmanager
def _flocked(path: Path) -> Iterator[None]:
    """An exclusive flock on `path` (made 0600, never through a link) while the block runs; a thread that holds it
    already goes on."""
    key = (os.path.realpath(path), _thread.get_ident())
    if key in _HELD:
        yield
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _HELD.add(key)
        yield
    finally:
        _HELD.discard(key)
        os.close(fd)  # the lock goes with it


def write_lock(path: Path) -> contextlib.AbstractContextManager[object]:
    """The lock a write of the file goes under: a run file's own (locked), none for another file."""
    page = page_of(path)
    return locked(*page) if page else contextlib.nullcontext()


def save(run: str | Path, slug: str, doc: JsonObj, keep_time: bool = False) -> Path:
    """Write the page's run file, under its lock. `keep_time`: the file keeps its modified time (an earlier attempt's
    file written back: load_run orders the run files, and so the builds, by it, and dispatch dates its `ran` by it; the
    run id alone decides the attempt)."""
    f = run_file(run, slug)
    with locked(run, slug):
        try:
            was = f.stat() if keep_time else None
        except OSError:
            was = None
        core.write(f, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        if was:
            os.utime(f, ns=(was.st_atime_ns, was.st_mtime_ns))
    return f


# ---------- the shape (ADR 0005) ----------
OWNED = ("run_id", "mode", "target")  # the brief's: the tool writes them
LISTS = ("questions", "not_tested", "leads", "changes", "plugin_feedback")
TEXTS = ("stop_reason", "summary", "build", "block_scope")
PAGE_LISTS = ("facts", "locators", "coverage", "states", "transitions")  # a page's; at the top: the brief's page
RECORD_KEYS = (*LISTS, *TEXTS, *PAGE_LISTS, "bugs", "cases", "notes", "env", "pages", "status")  # what record takes
LIST_KEYS = ("cases", "bugs", "pages", "questions", "not_tested")  # the lists a report reads: another type is said
STOP_REASONS = ("saturated", "charter_complete", "diminishing_returns", "blocked")
BLOCK_SCOPES = ("page", "session", "browser")  # what a BLOCKED run blocks: this page, the sign-in, the browser


def bug_id(b: JsonObj) -> str:
    """BUG-<n> of a bug entry, from its draft's or image's file name; '' for one with neither."""
    for f in ("draft_path", "evidence"):
        m = re.search(r"(BUG-\d+)\.\w+$", str(b.get(f) or ""))
        if m:
            return m.group(1)
    return ""


def entry_text(x: object) -> str:
    """A list entry's text on one line: a string's, or an object's `text`."""
    return " ".join(str(x.get("text") if isinstance(x, dict) else x).split())


def route_title(x: JsonObj) -> tuple[str, str]:
    return core.norm_route(x.get("route")), entry_text(x.get("title") or "")


# the entry a new one replaces: the same key (bugs and env are updated field by field)
KEYS: dict[str, Callable[[JsonObj], object]] = {
    "questions": entry_text,
    "not_tested": entry_text,
    "leads": lambda x: (core.norm_route(x.get("route")), entry_text(x.get("target") or "")),
    "changes": entry_text,
    "plugin_feedback": entry_text,
    "cases": lambda x: str(x.get("id")),
    "bugs": lambda x: bug_id(x) or core.given_hash(x.get("hash")) or route_title(x),  # runfile merges by _same_bug
    "facts": entry_text,
    "locators": lambda x: entry_text(x.get("name") or ""),
    "coverage": lambda x: (entry_text(x.get("target") or ""), core.heuristic_id(x.get("heuristic"))),
    "states": lambda x: entry_text(x.get("key") or ""),
    "transitions": lambda x: core.norm_route(x.get("to")),
}  # fmt: skip


def skeleton(fields: brief_format.BriefHead, cfg: JsonObj, mode: str) -> JsonObj:
    """A run file as a tool starts it from its brief's fields (brief_fields): INCOMPLETE, build unknown, nothing found
    yet. `target` is the route the run tests, as an explorer writes it: memory keeps routes under qaBaseUrl, and a
    full URL under a base path is no page it knows (the way into a detail page it learned led nowhere). An
    --open-record run starts on a list page and tests the detail page: that list page is its `entry_route`."""
    target = fields.target
    base = str(cfg.get("qaBaseUrl") or "").rstrip("/")
    rest = target[len(base) :] if base and target.startswith(base) else None
    start = (rest or "/") if rest is not None and rest[:1] in ("", "/", "#", "?") else target
    page = core.norm_route(fields.route) if fields.route and "://" not in fields.route else ""
    entry = {"entry_route": start} if page and core.norm_route(start) != page else {}
    return {
        "run_id": fields.run_id,
        "mode": mode,
        "target": page if entry else start,
        **entry,
        "build": core.UNKNOWN,
        "status": "INCOMPLETE",
        "summary": "",
        "env": {"url": target, "browser": cfg.get("browser")},
        "notes": "",
        "pages": [],
    }


# a fact's `"scope": "tenant"`: it holds for the run's env.tenant only (ADR 0016); ingest and record read it
TENANT_SCOPE = "tenant"


def check_run(run: object) -> tuple[str, str, bool, list[JsonObj], list[JsonObj]]:
    """(run id, build, build known, pages, bugs) of a run file, routes normalised in place; ValueError on a bad shape.
    `qa-mem record` checks the file it would write with it, ingest checks a file before storing it."""
    if not isinstance(run, dict):
        raise ValueError("run.json must be an object")
    rid = core.txt(run.get("run_id"), "run_id")
    if not rid or not rid.strip():
        raise ValueError("run.json missing 'run_id'")
    # Same build text however the page laid it out ("Build:\n 1.42" == "Build: 1.42"); capped like all text.
    # An empty or missing build (empty version element) is unknown, not a broken run.
    build = core.norm_build(core.txt(run.get("build"), "build"))
    known = build.lower() != core.UNKNOWN
    for f in ("mode", "target", "entry_route", "status", "summary", "block_scope"):
        core.txt(run.get(f), f)
    if run.get("block_scope") not in (None, "", *BLOCK_SCOPES):
        raise ValueError(f"'block_scope' must be one of {', '.join(BLOCK_SCOPES)}")
    core.txt(run.get("stop_reason"), "stop_reason")
    if run.get("stop_reason") not in (None, "", *STOP_REASONS):
        raise ValueError(f"'stop_reason' must be one of {', '.join(STOP_REASONS)}")
    pages, bug_list = core.dicts(run, "pages"), core.dicts(run, "bugs")
    for pg in pages:
        pg["route"] = core.norm_route(core.txt(pg.get("route"), "route"))
        if not pg["route"]:
            raise ValueError("page entry missing 'route'")
        core.txt(pg.get("name"), "name")
        for key, fields in (
            ("facts", ("kind", "text", "source")),
            ("locators", ("name", "locator")),
            ("coverage", ("target", "heuristic", "result")),
            ("states", ("key", "kind", "trigger", "status")),
            ("transitions", ("to", "trigger", "sample_path", "kind")),
        ):
            for item in core.dicts(pg, key):
                for f in fields:
                    core.txt(item.get(f), f"{key}.{f}")
        if any(f.get("scope") not in (None, "", TENANT_SCOPE) for f in core.dicts(pg, "facts")):
            raise ValueError("'facts.scope' must be \"tenant\" (it holds for the run's env.tenant only) or left out")
    check_report_fields(run)
    for b in bug_list:
        for f in (
            "title",
            "symptom",
            "severity",
            "classification",
            "draft_path",
            "hash",
            "route",
            "evidence",
            "ticket",
            "heuristic",
            "endpoint",
            "pattern",
            "run_id",
        ):
            core.txt(b.get(f), f"bugs.{f}")
        if b.get("annotated") is not None and not isinstance(b["annotated"], bool):
            raise ValueError("'bugs.annotated' must be true or false")
        if b.get("evidence_annotated") is not None and (
            not isinstance(b["evidence_annotated"], dict)
            or not all(isinstance(k, str) and isinstance(v, bool) for k, v in b["evidence_annotated"].items())
        ):
            raise ValueError("'bugs.evidence_annotated' must be an object mapping paths to true or false")
        b["route"] = core.norm_route(b.get("route"))
        if not core.cap(b.get("title")) or not b["route"]:
            raise ValueError("bug entry needs 'title' and 'route'")
    return rid, build, known, pages, bug_list


def check_report_fields(run: JsonObj) -> None:
    """Types of the fields only the report reads (cases, questions, not_tested, changes, notes, env). Raises
    ValueError."""
    for c in core.dicts(run, "cases"):
        if not core.txt(c.get("id"), "cases.id"):
            raise ValueError("every case needs an 'id' (TC-n from the plan)")
        for f in ("status", "actual", "notes", "bug", "blocked_by", "assumption"):
            core.txt(c.get(f), f"cases.{f}")
        if c.get("blocked_by") not in (None, "", *core.BLOCK_REASONS):
            raise ValueError(f"case {c['id']}: 'blocked_by' must be one of {', '.join(core.BLOCK_REASONS)}")
        for f in ("build", "ran", "evidence_error"):  # on a result results.carry_prior kept, or capture failure reason
            if c.get(f) is not None and not isinstance(c[f], str):
                raise ValueError(f"'cases.{f}' must be a string")
        if c.get("evidence") is not None and (
            not isinstance(c["evidence"], list) or not all(isinstance(x, str) for x in c["evidence"])
        ):
            raise ValueError("'cases.evidence' must be a list of strings")
        if c.get("checks") is not None and (
            not isinstance(c["checks"], list) or not all(isinstance(x, str) for x in c["checks"])
        ):
            raise ValueError("'cases.checks' must be a list of strings")
        for f in ("annotated", "prior"):
            if c.get(f) is not None and not isinstance(c[f], bool):
                raise ValueError(f"'cases.{f}' must be true or false")
        if c.get("blocked_attempts") is not None and (
            isinstance(c["blocked_attempts"], bool)
            or not isinstance(c["blocked_attempts"], int)
            or c["blocked_attempts"] < 1
        ):
            raise ValueError("'cases.blocked_attempts' must be a positive integer")
        if c.get("evidence_annotated") is not None and (
            not isinstance(c["evidence_annotated"], dict)
            or not all(isinstance(k, str) and isinstance(v, bool) for k, v in c["evidence_annotated"].items())
        ):
            raise ValueError("'cases.evidence_annotated' must be an object mapping paths to true or false")
        if not core.case_status(c.get("status")):
            raise ValueError(f"case {c['id']}: 'status' must be one of {', '.join(core.CASE_STATUSES)}")
    items = run.get("questions")
    items = [] if items is None else items
    if not isinstance(items, list) or not all(
        isinstance(i, str) or (isinstance(i, dict) and isinstance(i.get("text"), str)) for i in items
    ):
        raise ValueError('\'questions\' must be a list of strings, or of {"text", "status", "answer"} objects')
    items = run.get("not_tested")
    items = [] if items is None else items
    if not isinstance(items, list) or not all(
        isinstance(i, str) or (isinstance(i, dict) and isinstance(i.get("text"), str)) for i in items
    ):
        raise ValueError('\'not_tested\' must be a list of strings, or of {"category", "text"} objects')
    items = run.get("leads")
    if not isinstance([] if items is None else items, list) or not all(
        isinstance(i, dict) and isinstance(i.get("route"), str) for i in items or []
    ):
        raise ValueError('\'leads\' must be a list of {"route", "kind", "target", "reason", "priority"} objects')
    for i in items or []:
        for f in ("kind", "target", "reason", "priority"):
            core.txt(i.get(f), f"leads.{f}")
    items = run.get("changes")
    if not isinstance([] if items is None else items, list) or not all(isinstance(i, str) for i in items or []):
        raise ValueError("'changes' must be a list of strings, one change you made in the app each")
    core.txt(run.get("notes"), "notes")
    env = run.get("env")
    env = {} if env is None else env
    if not isinstance(env, dict):
        raise ValueError("'env' must be an object")
    for f in ("url", "browser", "context", "tenant"):
        core.txt(env.get(f), f"env.{f}")
