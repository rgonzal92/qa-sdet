"""`qa-mem case`, `qa-mem record` and `qa-mem finish`: the explorer's run file, <run-folder>/.data/run-<slug>.json, which the
tool writes and the explorer never does (the guard denies it that Write). `case` records one given case's result as it
ends, `record` merges a JSON fragment of what else the run found, `finish` saves the browser's signals, triages them
once, prints only what needs judgement, and closes the run and the browser. The first call starts the file from the
brief, INCOMPLETE (found live: a hand-written run file was half an explorer's finish window).
Each call reads and writes the file under a lock of its slug: calls sent together run in parallel."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

from . import audit, core, evidence, locators, results, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterator

    from .contracts import JsonObj

CASE_SAID = ("PASS", "FAIL", "BLOCKED", "QUESTION", "NOT_RUN")  # NOT_RUN: the run ended before it (note: why)
SEEN = ("PASS", "FAIL")  # their note is `actual`, what was seen; the others' is `notes`, which step and why
OWNED = ("run_id", "mode", "target")  # the brief's: the tool writes them
LISTS = ("questions", "not_tested", "leads", "changes", "plugin_feedback")
TEXTS = ("stop_reason", "summary", "build", "block_scope")
PAGE_LISTS = ("facts", "locators", "coverage", "states", "transitions")  # a page's; at the top: the brief's page
RECORD_KEYS = (*LISTS, *TEXTS, *PAGE_LISTS, "bugs", "cases", "notes", "env", "pages", "status")
# a bug's values, in any case (stored upper-case): the verdict counts a CONFIRMED CRITICAL or HIGH one (results.is_serious).
# Checked here, not in ingest.check_run, so a run file written before the check is still ingested, never parked.
BUG_VALUES = {"severity": ("CRITICAL", "HIGH", "MEDIUM", "LOW"), "classification": ("CONFIRMED", "SUSPECTED")}
CONSOLE_SECONDS, CLOSE_SECONDS = 60, 60


def _text(x: object) -> str:
    return " ".join(str(x.get("text") if isinstance(x, dict) else x).split())


def _route_title(x: JsonObj) -> tuple[str, str]:
    return core.norm_route(x.get("route")), _text(x.get("title") or "")


def _same_bug(a: JsonObj, b: JsonObj) -> bool:
    """One bug: they share its BUG id, its hash or its route and title, and name no two different ids or hashes. A bug
    first recorded by route and title, then with its draft_path or hash, stays one entry (found in review: it was
    added again, and the copy without a draft could not be cleared)."""
    ids = [(results.bug_id(a), results.bug_id(b)), (core.given_hash(a.get("hash")), core.given_hash(b.get("hash")))]
    if any(x and y and x != y for x, y in ids):
        return False
    return any(x and x == y for x, y in ids) or (bool(_route_title(a)[1]) and _route_title(a) == _route_title(b))


# the entry a new one replaces: the same key (bugs and env are updated field by field)
KEYS: dict[str, Callable[[JsonObj], object]] = {
    "questions": _text,
    "not_tested": _text,
    "leads": lambda x: (core.norm_route(x.get("route")), _text(x.get("target") or "")),
    "changes": _text,
    "plugin_feedback": _text,
    "cases": lambda x: str(x.get("id")),
    "bugs": lambda x: results.bug_id(x) or core.given_hash(x.get("hash")) or _route_title(x),  # merged: _same_bug
    "facts": _text,
    "locators": lambda x: _text(x.get("name") or ""),
    "coverage": lambda x: (_text(x.get("target") or ""), core.heuristic_id(x.get("heuristic"))),
    "states": lambda x: _text(x.get("key") or ""),
    "transitions": lambda x: core.norm_route(x.get("to")),
}  # fmt: skip


@core.record
class CaseResult:
    """One `qa-mem case` call: a given case's result, as the case ended."""

    case_id: str  # the id the brief gives it (TC-n)
    status: str  # PASS, FAIL, BLOCKED, QUESTION or NOT_RUN
    note: str  # PASS and FAIL: what was seen (`actual`); the others: which step and why (`notes`)
    evidence: tuple[str, ...] | str = ()  # one or more <run-folder>/evidence/<id>[-<slug>].png paths; () for none
    bug: str = ""  # BUG-n of a draft, a known bug's hash or a Jira key; a FAIL needs one
    unannotated: bool = False  # the image is a plain screenshot (qa-mem evidence failed): REPORT.md says so
    evidence_error: str = ""  # why screenshot capture failed (kept separate from app FAIL)


# ---------- the file ----------
def _run_dir(run: str | Path, what: str) -> Path:
    path = Path(run).resolve()
    if not core.is_run_dir(path) or not (path / ".data").is_dir():
        raise core.BadInput(f"{what}: not a run folder ({core.RUN_DIR_HINT}): {run}")
    return path


def _brief(run: Path, slug: str, what: str) -> dict[str, str]:
    """The brief's head fields; BadInput without a brief, or for one of another mode (an older version's locators
    run)."""
    if not re.fullmatch(r"[\w.-]+", slug):
        raise core.BadInput(f"{what}: --slug is the brief's `slug:` line")
    fields = workspace.brief_fields(run, slug)
    if not fields.get("run_id"):
        raise core.BadInput(
            f"{what}: no brief with a run_id at {run / '.data' / f'brief-{slug}.md'} (dispatch writes it)"
        )
    if fields.get("mode") not in ("explore", "ticket"):
        raise core.BadInput(
            f"{what}: the brief is of a {fields.get('mode') or '?'} run, a mode qa-sdet no longer has (the locators mode "
            "was removed): `qa-mem locators` lists the page's locators; dispatch the page again with --mode explore to "
            "test it"
        )
    return fields


@contextlib.contextmanager
def _locked(run: Path, slug: str) -> Iterator[None]:
    """One writer of run-<slug>.json at a time: each read, change and write of it is one step."""
    fd = os.open(run / ".data" / f".run-{slug}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # the lock goes with it


def load_or_start(run: Path, slug: str, fields: dict[str, str]) -> JsonObj:
    """run-<slug>.json, or a new one from the brief (workspace.run_skeleton) when there is none, it can't be read, or it is an
    earlier dispatch's: another run id, or older than the brief (dispatch saved that one for results.carry_prior)."""
    data = run / ".data"
    try:
        doc = json.loads((data / f"run-{slug}.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict) or doc.get("run_id") != fields["run_id"] or results.earlier_attempt(data, slug):
        doc = workspace.run_skeleton(fields, core.config(), fields["mode"])
    return doc


def _save(run: Path, slug: str, doc: JsonObj) -> Path:
    f = run / ".data" / f"run-{slug}.json"
    core.write(f, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return f


def _reopen(doc: JsonObj) -> None:
    """A result added after finish closed the run: it is open again until the next finish."""
    if results.first_word(doc.get("status")) == "completed":
        doc["status"] = "INCOMPLETE"


# ---------- qa-mem case ----------
def _case_image(run: Path, cid: str, path: str, bug_id: str = "") -> str:
    """`evidence/<name>` of a case's image: <cid>[-<slug>].png in <run-folder>/evidence/, or, for a FAIL with its BUG-<m>
    (bug_id), that bug's BUG-<m>[-<slug>].png (found live: the explorer gave the bug's image it had just taken)."""
    ev_dir = (run / "evidence").resolve()
    given = Path(path)
    p = given.resolve()
    ids = [cid, bug_id] if bug_id else [cid]
    if p.parent != ev_dir or not any(results.case_image_re(i).fullmatch(p.name) for i in ids):
        ev = run / "evidence"
        bug_too = f", or its bug's {ev / f'{bug_id}.png'} or {ev / f'{bug_id}-<slug>.png'}" if bug_id else ""
        raise core.BadInput(
            f"case: --evidence must be {ev / f'{cid}.png'} or {ev / f'{cid}-<slug>.png'}{bug_too} "
            "(the report finds case screenshots by the case's id)"
        )
    if given.is_symlink() or p.is_symlink() or not p.is_file() or not p.stat().st_size:
        raise core.BadInput(f"case: no image at {p} yet: take it first (references/playwright-cli-tips.md)")
    return f"evidence/{p.name}"


def set_case(run_dir: str | Path, slug: str, result: CaseResult) -> str:
    """`qa-mem case <run-folder> --slug S <id> <STATUS> --note '<line>' [--evidence <png>]... [--unannotated]
    [--evidence-error '<why>'] [--bug <id>]`: the case's entry in run-<slug>.json, put in place of any earlier one;
    the file starts from the brief when this attempt has none."""
    run = _run_dir(run_dir, "case")
    cid, status, note, bug = (
        result.case_id.strip(),
        core.case_status(result.status),  # INCONCLUSIVE / NOT EXECUTED too: the words the reports show
        " ".join(result.note.split()),
        result.bug.strip(),
    )
    ev_raw = (result.evidence,) if isinstance(result.evidence, str) else tuple(result.evidence)
    ev_given = [x for x in ev_raw if str(x).strip()]
    ev_err = " ".join(str(result.evidence_error or "").split())
    if not re.fullmatch(r"[\w.-]{1,40}", cid):
        raise core.BadInput("case: give the case's id as the brief does (TC-1)")
    if status is None:
        raise core.BadInput(f"case: the status is one of {', '.join(CASE_SAID)}")
    if not note:
        raise core.BadInput("case: --note says what you saw (PASS, FAIL) or which step stopped it and why")
    if status == "FAIL" and not results.names_bug(bug):
        raise core.BadInput("case: a FAIL names its bug: --bug BUG-<n>, a known bug's hash or a Jira key")
    if result.unannotated and not ev_given:
        raise core.BadInput("case: --unannotated says the --evidence image is a plain screenshot; give its --evidence")
    ev_list: list[str] = []
    if ev_given:
        if status == "NOT_RUN":
            raise core.BadInput(
                "case: --evidence is only for executed cases (PASS, FAIL, QUESTION, BLOCKED), not NOT_RUN"
            )
        m = re.search(r"\b(BUG-\d+)\b", bug) if status == "FAIL" else None
        ev_list = list(dict.fromkeys(_case_image(run, cid, p, m.group(1) if m else "") for p in ev_given))
    fields = _brief(run, slug, "case")
    given = results.given_cases(run, slug)
    if given and cid not in given:  # found in review: any id was taken, another page's case too
        raise core.BadInput(
            f"case: {cid} is not one of the cases your brief gives ({', '.join(given)}); a check of your own goes in "
            "`coverage` or `notes` (qa-mem record)"
        )
    ev_ann: dict[str, bool] = {}
    for rel in ev_list:
        if result.unannotated:
            ev_ann[rel] = False
        elif (state := evidence.png_annotated(run / rel)) is not None:
            ev_ann[rel] = state
    all_plain = result.unannotated or (bool(ev_ann) and all(v is False for v in ev_ann.values()))
    entry = {
        "id": cid,
        "status": status,
        ("actual" if status in SEEN else "notes"): note,
        **({"bug": bug} if bug else {}),
        **({"evidence": ev_list} if ev_list else {}),
        **({"evidence_annotated": ev_ann} if ev_ann else {}),
        **({"evidence_error": ev_err} if ev_err else {}),
        **({"annotated": False} if all_plain else {}),
    }
    with _locked(run, slug):
        doc = load_or_start(run, slug, fields)
        doc["cases"] = _keyed(results.entries(doc, "cases"), [entry], KEYS["cases"])
        _reopen(doc)
        f = _save(run, slug, doc)
    plain = [k for k, v in ev_ann.items() if v is False]
    warn = f" (unannotated: {', '.join(plain)} — re-capture with qa-mem evidence if possible)" if plain else ""
    return f"case: {cid} {status} saved in {f.name}{warn}"


# ---------- qa-mem record ----------
def _keyed(
    old: list[JsonObj],
    new: list,
    key: Callable[[JsonObj], object],
    update: bool = False,
    same: Callable[[JsonObj, JsonObj], bool] | None = None,
) -> list:
    """old with each new item in place of the one with its key, or the first that `same` matches with it (update:
    merged into it), the rest added at the end."""
    out = list(old)
    for item in new:
        k = key(item) if isinstance(item, dict) else _text(item)
        at = next(
            (
                i
                for i, x in enumerate(out)
                if (
                    same(x, item)
                    if same and isinstance(x, dict) and isinstance(item, dict)
                    else (key(x) if isinstance(x, dict) else _text(x)) == k
                )
            ),
            None,
        )
        if at is None:
            out.append(item)
        else:
            out[at] = {**out[at], **item} if update and isinstance(out[at], dict) else item
    return out


def _shape(frag: object) -> JsonObj:
    """The fragment, or BadInput naming what is wrong with it; the types inside are ingest.check_run's to judge."""
    if not isinstance(frag, dict):
        raise core.BadInput('record: the fragment is one JSON object, {"field": value, ...} (references/run-json.md)')
    if owned := [k for k in frag if k in OWNED]:
        raise core.BadInput(f"record: {', '.join(owned)}: the tool writes it from your brief")
    if unknown := [k for k in frag if k not in RECORD_KEYS]:
        raise core.BadInput(f"record: no field {', '.join(map(str, unknown))} in a run file (references/run-json.md)")
    if "status" in frag and frag["status"] != "BLOCKED":
        raise core.BadInput("record: `status` takes BLOCKED only; `qa-mem finish` closes the run COMPLETED")
    for k in (*LISTS, *PAGE_LISTS, "bugs", "cases", "pages"):
        if k in frag and not isinstance(frag[k], list):
            raise core.BadInput(f"record: `{k}` is a list")
        if k in (*PAGE_LISTS, "bugs", "cases", "pages") and not all(isinstance(x, dict) for x in frag.get(k) or []):
            raise core.BadInput(f"record: `{k}` is a list of objects")
    if not all(isinstance(x, str) for k in ("changes", "plugin_feedback") for x in frag.get(k) or []):
        raise core.BadInput("record: `changes` and `plugin_feedback` are lists of strings")
    if ("env" in frag and not isinstance(frag["env"], dict)) or (
        "notes" in frag and not isinstance(frag["notes"], str)
    ):
        raise core.BadInput("record: `env` is an object and `notes` a string")
    for b in frag.get("bugs") or []:
        _bug_values(b)
    return frag


def _bug_values(b: JsonObj) -> None:
    """b's severity and classification upper-cased in place; BadInput for one outside BUG_VALUES (none sent: kept)."""
    for k, allowed in BUG_VALUES.items():
        if b.get(k) in (None, ""):
            continue
        said = " ".join(b[k].split()).upper() if isinstance(b[k], str) else None
        if said not in allowed:
            raise core.BadInput(f"record: `bugs.{k}` must be one of {', '.join(allowed)} (any case), not {b[k]!r}")
        b[k] = said


def _page(doc: JsonObj, pg: JsonObj) -> None:
    """pg merged into the page entry of its route: its name replaced, its lists merged by key."""
    if not isinstance(pg.get("route"), str) or not pg["route"].strip():
        raise core.BadInput("record: each entry of `pages` names its `route`")
    if extra := [k for k in pg if k not in ("route", "name", *PAGE_LISTS)]:
        raise core.BadInput(f"record: no field {', '.join(extra)} in a page (references/run-json.md)")
    pages = results.entries(doc, "pages")
    at = next((p for p in pages if core.norm_route(p.get("route")) == core.norm_route(pg["route"])), None)
    if at is None:
        at = {"route": pg["route"]}
        pages.append(at)
    for k, v in pg.items():
        if k in PAGE_LISTS:
            if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
                raise core.BadInput(f"record: a page's `{k}` is a list of objects")
            at[k] = _keyed(results.entries(at, k), v, KEYS[k])
        elif k == "name":
            at[k] = v
    doc["pages"] = pages


def merged(doc: JsonObj, frag: JsonObj, route: str) -> JsonObj:
    """A copy of doc with the fragment in it: a text field replaced, `notes` given a new line, `env` updated, a list
    merged by key (KEYS), a bug updated field by field, `facts` … `transitions` at the top on the brief's page."""
    out = json.loads(json.dumps(doc))
    for k, v in frag.items():
        if k in (*TEXTS, "status"):
            out[k] = v
        elif k == "notes":
            old, add = str(out.get("notes") or ""), v.strip()
            out[k] = old if not add or f"\n{add}\n" in f"\n{old}\n" else f"{old}\n{add}".strip()  # lines already there
        elif k == "env":
            out[k] = {**(out.get("env") if isinstance(out.get("env"), dict) else {}), **v}
        elif k in (*LISTS, "cases", "bugs"):
            out[k] = _keyed(
                out.get(k) if isinstance(out.get(k), list) else [],
                v,
                KEYS[k],
                update=k == "bugs",
                same=_same_bug if k == "bugs" else None,
            )
        elif k == "pages":
            for pg in v:
                _page(out, pg)
        else:  # a page list at the top: the brief's page
            _page(out, {"route": route, k: v})
    if "status" not in frag:
        _reopen(out)
    return out


def _stamp_bug_evidence(run: Path, frag: JsonObj) -> None:
    """Inspect real PNG evidence files of bugs in `frag` and record per-image `evidence_annotated`."""
    ev_dir = run / "evidence"
    if not ev_dir.is_dir() or ev_dir.is_symlink():
        return
    for b in frag.get("bugs") or []:
        if not isinstance(b, dict):
            continue
        rels: list[str] = []
        named = Path(core.as_text(b.get("evidence"))).name
        if named and named.lower().endswith(".png") and not named.lower().endswith("-console.png"):
            rels.append(f"evidence/{named}")
        if bid := results.bug_id(b):
            rels.append(f"evidence/{bid}.png")
            for p in sorted(ev_dir.glob(f"{bid}-*.png")):
                if not p.name.lower().endswith("-console.png"):
                    rels.append(f"evidence/{p.name}")
        existing = b.get("evidence_annotated")
        ev_ann = (
            {k: v for k, v in existing.items() if isinstance(k, str) and isinstance(v, bool)}
            if isinstance(existing, dict)
            else {}
        )
        for rel in dict.fromkeys(rels):
            p = ev_dir / Path(rel).name
            if not p.is_file() or p.is_symlink():
                continue
            state = evidence.png_annotated(p)
            if state is False:
                ev_ann[rel] = False
            elif state is True:
                ev_ann[rel] = not (b.get("annotated") is False and rel not in ev_ann)
            elif b.get("annotated") is False and rel not in ev_ann:
                ev_ann[rel] = False
        if ev_ann:
            b["evidence_annotated"] = ev_ann
            if all(v is False for v in ev_ann.values()):
                b["annotated"] = False


def merge(run_dir: str | Path, slug: str, text: str) -> str:
    """`qa-mem record <run-folder> --slug S '<json>'`: the fragment merged into run-<slug>.json (merged), checked whole as
    ingest checks it; a bad one is refused and the file stays as it was."""
    from . import ingest

    run = _run_dir(run_dir, "record")
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError) as e:
        raise core.BadInput(f"record: the fragment is not JSON ({e}); quote it whole in '…'") from None
    frag = _shape(parsed)
    _stamp_bug_evidence(run, frag)
    fields = _brief(run, slug, "record")
    with _locked(run, slug):
        doc = merged(load_or_start(run, slug, fields), frag, fields.get("route") or "/")
        try:
            ingest.check_run(json.loads(json.dumps(doc)))  # it normalises routes in place: a copy
        except ValueError as e:
            raise core.BadInput(f"record: {e}; nothing was saved") from None
        f = _save(run, slug, doc)
    route = fields.get("route") or "/"
    return "\n".join([f"record: {', '.join(frag) or 'nothing'} saved in {f.name}", *_locator_notes(frag, doc, route)])


def _locator_notes(frag: JsonObj, doc: JsonObj, route: str) -> list[str]:
    """What `record` says of the fragment's locators: the ones ingest won't save, and top-level ones sent once the run
    holds another page (they all land on the brief's page)."""
    locs = [*core.dicts(frag, "locators"), *(x for pg in core.dicts(frag, "pages") for x in core.dicts(pg, "locators"))]
    out = [
        f"- not saved to memory: {core.as_text(x.get('name'))} ({why}): name it by a test id, label or role"
        for x in locs
        if (why := locators.locator_issue(core.as_text(x.get("locator"))))
    ]
    others = {core.as_text(pg.get("route")) for pg in core.dicts(doc, "pages")} - {route, core.norm_route(route)}
    if frag.get("locators") and others:
        out.append(f'- top-level locators go on {route}; one found on another page goes in "pages": [{{"route": …}}]')
    return out


# ---------- qa-mem finish ----------
def save_signals(run: Path, slug: str) -> list[str]:
    """The browser's console errors as .data/console-<slug>.log and its requests as requests-<slug>.log, with every body
    triage would name read (signals.sweep_bodies). No browser: what an earlier save kept stays, else empty files. The
    lines to print: bodies still unread."""
    from . import session, signals

    data = run / ".data"
    console = data / f"console-{slug}.log"
    ok, said = session.pw(["console", "error", "--all"], CONSOLE_SECONDS)
    if ok or not console.is_file():
        core.write(console, said if ok else "")
    try:
        r = signals.sweep_bodies(run, slug)
    except core.BadInput:  # no browser and no request list: nothing was sent that it could show
        core.write(data / f"requests-{slug}.log", "")
        return []
    return (
        [f"- {r['left']} call bodies not read yet: run `qa-mem finish` again while the browser is open"]
        if r["left"]
        else []
    )


def close_browser(reason: str = "") -> str:
    """Close the `qa` browser; one that hangs is stopped on its own profile (session.close_qa_safely, never kill-all)."""
    from . import session

    return session.close_qa_safely(reason=reason)


def _blocked_close(run: Path, slug: str, doc: JsonObj) -> None:
    """A BLOCKED run: each given case it never recorded is NOT_RUN, with why, and it stopped because it was blocked."""
    told = {str(c.get("id")) for c in results.entries(doc, "cases")}
    why = core.short(" ".join(str(doc.get("summary") or "the run was blocked").split()), 200)
    rest = [
        {"id": cid, "status": "NOT_RUN", "notes": f"not reached: {why}"}
        for cid in results.given_cases(run, slug)
        if cid not in told
    ]
    if rest:
        doc["cases"] = [*results.entries(doc, "cases"), *rest]
    doc["stop_reason"] = doc.get("stop_reason") or "blocked"


def _to_judge(run: Path, slug: str, doc: JsonObj) -> tuple[list[str], int, JsonObj]:
    """(the lines that need the explorer's judgement before the run closes, the app signals no bug or note explains,
    the triage), the signals the user ignored left out."""
    from . import signals

    t = signals.drop_ignored(signals.triage_signals(run, slug, doc), doc)
    lines = signals.triage_lines(t, run, slug, quiet=True)
    if not doc.get("stop_reason"):
        lines.append(
            "- no `stop_reason` yet: record why the loop ended (saturated, charter_complete, diminishing_returns)"
        )
    if not str(doc.get("summary") or "").strip():
        lines.append("- no `summary` yet: record one line on what this run found")
    return lines, len(t["app"]), t


def _writes(run: Path, slug: str, doc: JsonObj, t: JsonObj) -> list[str]:
    """The calls the stop check asks the run to account for (audit._unlisted_changes), when it asks: found by the perf
    review, the explorer spent a turn at its largest context running a command for them. Printed by finish only: the
    stop hook's copy in the plugin log names no call."""
    from . import signals

    return signals.writes_lines(t, run, slug) if audit._unlisted_changes(run, slug, doc) else []


def _signal_coverage(t: JsonObj) -> list[JsonObj]:
    """The console-errors and network-failures heuristics of an explore run, covered by finish's own triage of every
    console error and request the browser kept (found by the perf review: an explorer read `console error` and
    `requests` after each step for them): fail while a signal of that kind is still unexplained."""
    console = any(key.startswith("console: ") for key, _, _ in t["app"])
    calls = any(not key.startswith("console: ") for key, _, _ in t["app"])
    return [
        {"target": audit.FINISH_TARGET, "heuristic": h, "result": "fail" if failed else "pass"}
        for h, failed in (("console-errors", console), ("network-failures", calls))
    ]


def finish(run_dir: str | Path, slug: str, close: bool = False) -> int:
    """`qa-mem finish <run-folder> --slug S [--close]`: save the browser's signals (save_signals), merge the earlier attempt's
    results back as the stop hook does (results.carry_prior), then print what needs judgement: the app signals no bug
    or note explains, the 200s still suspect, a missing stop_reason or summary, and what the stop check
    (audit.verify_run) would send back. Nothing left, or --close: the run is COMPLETED (a BLOCKED one stays BLOCKED)
    when the stop check is clean, else it stays INCOMPLETE with what is left printed; then the browser closes."""
    run = _run_dir(run_dir, "finish")
    fields = _brief(run, slug, "finish")
    said = save_signals(run, slug)
    with _locked(run, slug):
        results.carry_prior(run, slug, keep=True)  # the stop hook's copy stays: it merges again, to the same file
        doc = load_or_start(run, slug, fields)
        blocked = results.first_word(doc.get("status")) == "blocked"
        if blocked:
            _blocked_close(run, slug, doc)
        _save(run, slug, doc)
    judge, unexplained, t = _to_judge(run, slug, doc)
    # the run as it would be closed: a check of a completed run fires here, not in the stop hook after (found in review)
    left = audit.verify_run(run, slug, results.mtime(run / ".data" / f"brief-{slug}.md"), closing=True)
    writes = _writes(run, slug, doc, t) if left else []
    if not close and (judge or said or left):
        print(
            "\n".join(
                ["FINISH: judge each below (a bug gets a draft, a known or harmless one a `notes` line, by method and "
                 "path), record it with `qa-mem record`, undo your changes, then run `qa-mem finish "
                 f"'{run}' --slug {slug} --close`:", *judge, *said, *(f"- {x}" for x in left), *writes]
            )
        )  # fmt: skip
        return 0
    with _locked(run, slug):
        doc = load_or_start(run, slug, fields)
        if fields.get("mode") == "explore" and not blocked:
            doc = merged(doc, {"coverage": _signal_coverage(t)}, fields.get("route") or "/")
        if not blocked:
            doc["status"] = "INCOMPLETE" if left else "COMPLETED"
        _save(run, slug, doc)
    status = doc["status"]  # the browser stays open: the next page-start reuses it, the last page's teardown closes it
    print(f"finish: run-{slug}.json is {status}; the browser stays open for the next page")
    if unexplained:
        print(f"{unexplained} app signal(s) no bug or note explains: the report lists them")
    if left:
        print("The stop check still lists (record each, then `qa-mem finish … --close` again):")
        print("\n".join([*(f"- {x}" for x in left), *writes]))
    return 0
