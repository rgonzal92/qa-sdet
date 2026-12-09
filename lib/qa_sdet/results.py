"""What a run folder's files say: its plan.json and the run files merged into cases, bugs, questions and a
verdict per ticket."""

from __future__ import annotations

import contextlib
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from . import core, impact_map, plan_file, run_folder, scrub, workspace
from .plan_file import entries

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Sequence

    from .contracts import AcStatus, JsonObj, ReasonKind, Verdict
    from .impact_map import ImpactMap, Location


VERDICT_ICON = {
    "FAIL": "❌ FAIL",
    "BLOCKED": "⛔ BLOCKED",
    "PASS WITH NOTES": "⚠️ PASS WITH NOTES",
    "PASS": "✅ PASS",
    "NOT STARTED": "⏳ NOT STARTED",
}


def load_json(path, warnings):
    """A run folder's JSON file (run_folder.read), scrubbed; None when it is missing or unreadable (said in
    `warnings`)."""
    doc, why = run_folder.read(path)
    try:
        doc = scrub.redact_json(doc)
    except RecursionError:  # read, but too deep to scrub
        doc, why = None, "RecursionError"
    if why and why != "missing":
        warnings.append(f"{Path(path).name} unreadable ({why})")
    return doc


def mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def given_cases(run_dir: str | Path, slug: str) -> list[str]:
    """The ids of the cases the page's brief gives, as dispatch wrote them on its `cases:` line (`none`: no case): each
    needs a status in its run file before its explorer stops (audit.owed). A brief written before that line: the plan's
    cases on its route."""
    head = run_folder.brief_fields(run_dir, slug)
    if head.cases is not None:
        return head.cases
    route = head.route
    plan = plan_file.load(run_dir)
    return [
        str(c["id"])
        for c in entries(plan, "cases")
        if c.get("id") not in (None, "") and route and core.route_key(c.get("route")) == core.route_key(route)
    ]


def not_given(run_dir: str | Path, slug: str, ids: Iterable[str]) -> list[str]:
    """The ids among `ids` this page's explorer may give no result: beside given cases, every other id; with none given
    (a page's own checks are its cases), a plan case's, another page's or one held back. One rule for `qa-mem case`,
    `qa-mem record` and the stop check (found by the code audit: a brief giving none took another page's plan case, and
    `record` took any, so a ticket passed on a page that never ran; the stop check asked for a kept case `case`
    refuses)."""
    given = given_cases(run_dir, slug)
    if given:
        return [i for i in ids if i not in given]
    planned = {workspace.flat(c.get("id")) for c in entries(plan_file.load(run_dir), "cases")}
    return [i for i in ids if i in planned]


@core.record
class FolderRead:
    """A run folder as load_run reads it: its plan and its run files, and what could not be read."""

    plan: JsonObj  # .data/plan.json; {} when it is missing or not an object
    runs: list[tuple[str, JsonObj]]  # (file name, run) of each run file that reads as an object, oldest first
    warnings: list[str]  # what reading them found
    unread: list[str]  # the run files that couldn't be read: verdict() blocks on them


def load_run(run_dir: str | Path) -> FolderRead:
    """The run folder `run_dir` read once (FolderRead); missing pieces are simply absent."""
    warnings, unread = [], []
    plan, why = plan_file.read(run_dir)
    if why and why != "missing":
        warnings.append(f"plan.json unreadable ({why})")
    if plan is not None and not isinstance(plan, dict):
        warnings.append("plan.json is not an object")
        plan = None
    runs, read = [], []
    for f in run_folder.run_files(run_dir):
        gone = f.is_symlink() and not f.exists()
        r = None if gone else load_json(f, warnings)
        read.append((dispatched_at(r, mtime(f)), mtime(f), f.name, f, r, gone))
    for _, _, _, f, r, gone in sorted(read, key=lambda x: x[:3]):  # in the order they were dispatched
        if gone:
            warnings.append(f"{f.name} unreadable (FileNotFoundError)")
            unread.append(f.name)
            continue
        if not isinstance(r, dict):  # the file is there, its results are not
            unread.append(f.name)
        if isinstance(r, dict):
            runs.append((f.name, r))
            for key in run_folder.LIST_KEYS:  # dropped below: say so, don't hide it
                if r.get(key) is not None and not isinstance(r[key], list):
                    warnings.append(
                        f"{f.name}: `{key}` should be a list (got {type(r[key]).__name__}); "
                        f"its entries are not in this report"
                    )
        elif r is not None:
            warnings.append(f"{f.name} is not an object")
    if plan and (kind := plan_file.kind(plan)) != (read_as := plan_file.kind(plan, ran=bool(runs or unread))):
        if plan.get("kind") == kind:  # a plan with no kind was told so at write (plan_lint)
            warnings.append(f"plan.json has kind `{kind}`, but this folder has test runs: read as a ticket run")
        plan = {**plan, "kind": read_as}
    return FolderRead(plan=plan or {}, runs=runs, warnings=warnings, unread=unread)


RUN_ID_TIME = re.compile(r"-(\d{8})-(\d{4})(\d{2})?(?:-(\d+))?$")  # dispatch's run id: <mode>-<slug>-<UTC time>


def dispatched_at(run: object, fallback: float) -> float:
    """When a run file's page was dispatched, in seconds: the UTC time its run id ends with (ops._run_id), else
    `fallback`, its mtime (found by audit: an older run file touched later read as the newest, and its build as the
    folder's)."""
    rid = run.get("run_id") if isinstance(run, dict) else None
    m = RUN_ID_TIME.search(rid) if isinstance(rid, str) else None
    if not m:
        return fallback
    try:
        at = datetime.strptime(m.group(1) + m.group(2) + (m.group(3) or "00"), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return fallback
    return at.timestamp() + int(m.group(4) or 0) / 1000  # a counter orders the same second's runs


def unread_plan_key(p: str | Path, d: FolderRead) -> str:
    """The key of a ticket's own folder (qa-out/tickets/<KEY>-<slug>/ or <KEY>/, `d` its load_run) that ran but whose
    plan.json gives no ticket a verdict (it can't be read): that ticket's newest run is BLOCKED, and no older folder's
    verdict stands in for it."""
    ran_unread = (d.runs or d.unread) and not plan_file.tickets(d.plan)
    return workspace.ticket_folder_key(Path(p).name) if ran_unread else ""


# Not tested items are grouped in this order. A plain string (older runs) goes under "other".
NOT_TESTED_CATEGORIES = [
    ("safety", "Safety rules (not done on purpose)"),
    ("out_of_scope", "Out of scope for this ticket"),
    ("not_reached", "Not reached (route or run ended)"),
    ("needs_setup", "Needs a fault, account or data this run lacks"),
    ("heuristic", "Heuristics not run"),
    ("other", "Other"),
]


def not_tested(obj):
    """[(category key, text)] for run['not_tested']: a string (category other) or {"category", "text"}."""
    out = []
    items = obj.get("not_tested") if isinstance(obj, dict) else None
    for x in items if isinstance(items, list) else []:  # a string is not a list of letters (load_run warns about it)
        if isinstance(x, dict):
            cat = x.get("category")  # a list or dict category can't be looked up in a dict (TypeError)
            cat = cat if isinstance(cat, str) and cat in dict(NOT_TESTED_CATEGORIES) else "other"
            out.append((cat, str(x.get("text") or "")))
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):  # JSON true is no text ("True")
            out.append(("other", str(x)))
    return [(c, t) for c, t in out if t]


# a case id as a plan gives it (TC-1), parsed: REPORT.md orders cases by it and its evidence registry links the images
# of such a case. Whether a case has evidence or is asked for it (evidence_gaps) never depends on its id's shape.
CASE_ID_RE = re.compile(r"([A-Za-z]+)-(\d+)")


def _plan_case_ids(run_dir: str | Path) -> tuple[str, ...]:
    """The case ids listed in the run folder's plan.json (for sibling-aware evidence ownership), or ()."""
    return tuple(
        dict.fromkeys(
            cid for c in plan_file.entries(plan_file.load(run_dir), "cases") if (cid := str(c.get("id") or "").strip())
        )
    )


def case_evidence_paths(
    run_dir: str | Path,
    c: JsonObj,
    names: tuple[str, ...] | None = None,
    owners: Iterable[str] | None = None,
) -> list[str]:
    """Ordered deduplicated relative `evidence/<name>` paths of non-empty regular PNGs for case `c`, whatever its id:
    explicit `c['evidence']` entries first (confined to `<run-folder>/evidence/`), then, for an id
    run_folder.NAMED_ID_RE matches, the folder's images of it in any letter case (run_folder.image_slug: `<cid>.png`
    before `<cid>-*.png`), excluding files owned by a longer sibling case id (run_folder.image_owner). `names`: the
    folder's listing (run_folder.evidence_names) when the caller has it; `owners`: all known case ids of the run."""
    cid = str(c.get("id") or "").strip()
    ev_dir = run_folder.evidence_dir(run_dir)
    if not ev_dir.is_dir() or ev_dir.is_symlink():
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add_name(name: str) -> None:
        if not name or name in (".", "..") or "/" in name or "\\" in name or not name.lower().endswith(".png"):
            return
        rel = run_folder.evidence_rel(name)
        if rel in seen:
            return
        p = ev_dir / name
        if p.is_file() and not p.is_symlink() and p.stat().st_size > 0:
            seen.add(rel)
            out.append(rel)

    explicit = c.get("evidence")
    if isinstance(explicit, list):
        for item in explicit:
            if isinstance(item, str) and item.strip():
                add_name(Path(item).name)
    if not run_folder.NAMED_ID_RE.fullmatch(cid):
        return out
    listed = run_folder.evidence_names(run_dir) if names is None else names
    all_owners = tuple(dict.fromkeys([cid, *(owners if owners is not None else _plan_case_ids(run_dir))]))
    disk = [
        (x, slug)
        for x in listed
        if (slug := run_folder.image_slug(x, cid)) is not None
        and (run_folder.image_owner(x, all_owners) or "").lower() == cid.lower()
    ]
    nat = lambda s: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]
    disk.sort(key=lambda x: (x[1] != "", nat(x[0])))
    for name, _ in disk:
        add_name(name)
    return out


MERGE_RANK = ("NOT_RUN", "BLOCKED", "PASS", "QUESTION", "FAIL")  # weakest first: what a run actually saw beats a skip


def now_build(runs):
    """The build of the newest run (load_run's order) that read one, else None. A ticket's folder keeps every re-run's
    files: a run file from another known build holds results the new build's run has not repeated."""
    known = [b for _, r in runs if (b := core.norm_build(r.get("build"))) != core.UNKNOWN]
    return known[-1] if known else None


def older_build(build, now):
    """A known build that is not `now` (now_build's): an unknown one can't be compared."""
    return bool(now) and core.norm_build(build) not in (core.UNKNOWN, now)


def build_rank(runs):
    """{build: (lowest, highest)} for each known build: the higher the newer. A build some run file reports is as new as
    the newest run file on it (load_run's order) and the newest run's (now_build) is the newest. One only a file kept a
    result from (its own `build`, from an earlier attempt of its page) is older than that file and can't be ordered
    against the other files' builds: it counts as the oldest when it is a pass's and just before its file when it is a
    skip's, so a skip never loses to a pass it may be newer than. An unknown build has no rank."""
    own, kept = {}, {}
    for n, (_, r) in enumerate(runs):
        if (b := core.norm_build(r.get("build"))) != core.UNKNOWN:
            own[b] = n
        for c in entries(r, "cases"):
            if isinstance(c.get("build"), str) and (b := core.norm_build(c["build"])) != core.UNKNOWN:
                kept[b] = n - 0.5
    rank = {b: (-1, at) for b, at in kept.items()} | {b: (n, n) for b, n in own.items()}
    if now := now_build(runs):
        rank[now] = (len(runs), len(runs))
    return rank


def merged_cases(
    plan: JsonObj, runs: Sequence[tuple[str, JsonObj]], warnings: list[str] | None = None
) -> list[JsonObj]:
    """Plan cases with their result from the run JSONs (missing -> NOT_RUN); cases only a run knows are appended.
    Each gets status, actual, notes, bug. When several runs report one case, the most decisive result wins (FAIL over
    QUESTION over PASS over BLOCKED over NOT_RUN; the newest run on a tie), so another route listing a case as
    "not run" never hides its FAIL; but a BLOCKED or NOT_RUN result on a newer build (build_rank) than each of the
    case's PASSes beats them: the case ran again since (a PASS from an unknown build can't be ordered). A plan
    ticket's PASS whose own `build` is not its run file's (carry_prior kept it from an earlier attempt), or whose run
    file is from another known build than the newest run's (a ticket's folder keeps every re-run's files: a page the
    new build's run never reached), gets that build and `prior`: prior_passed lists it as a pass not re-run here. A
    plan case with no id or a repeated one can't get a result: it is left out and named in `warnings`, and the case
    kept under that id gets `id_tickets` (every ticket using the id: verdict() blocks them)."""
    warnings = [] if warnings is None else warnings
    valid_id = lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != ""  # as core.txt
    # an id as dispatch, the brief and `qa-mem case` spell it (found by the code audit: the plan's "TC-1 " never got the
    # result its explorer could only record as TC-1)
    flat = workspace.flat
    rank = lambda c: MERGE_RANK.index(core.case_status(c.get("status")) or "NOT_RUN")
    order, passed, reported = build_rank(runs), MERGE_RANK.index("PASS"), {}
    # id -> [(result, its run file's build, its own build's (lowest, highest) rank: None when unknown)]
    for _, r in runs:
        for c in entries(r, "cases"):
            if valid_id(c.get("id")):
                built = order.get(core.norm_build(c["build"] if isinstance(c.get("build"), str) else r.get("build")))
                reported.setdefault(flat(c["id"]), []).append((c, r.get("build"), built))
    results, run_build = {}, {}
    for cid, got in reported.items():
        # a result on a known build strictly older than a newer build's decisive one (PASS, FAIL, QUESTION) is
        # history: the newer build ran it again (found by audit: 1.42's FAIL beat 1.43's PASS). One build: the most
        # decisive; an unknown build can't be ordered, so it still competes as before
        decided = [n[0] for c, _, n in got if rank(c) >= passed and n is not None]
        got = [(c, rb, n) for c, rb, n in got if n is None or not decided or n[1] >= max(decided)]
        # a BLOCKED or NOT_RUN result on a newer build than each of its passes: it ran again since. A pass from an
        # unknown build can't be ordered: the most decisive result, as before
        passes = [n for c, _, n in got if rank(c) == passed]
        skips = [n[1] for c, _, n in got if rank(c) < passed and n is not None]
        known = [n[0] for n in passes if n is not None]
        since = bool(known) and len(known) == len(passes) and max(skips, default=-2) > max(known)
        for c, rb, _ in got:
            if since and rank(c) == passed:
                continue
            if cid not in results or rank(c) >= rank(results[cid]):
                results[cid], run_build[cid] = c, rb
    now = now_build(runs)
    out, seen = [], set()
    plan_cases = entries(plan, "cases")
    plan_ids = {flat(p["id"]) for p in plan_cases if valid_id(p.get("id"))}
    tickets = plan_file.tickets(plan)
    keys = [t["key"] for t in tickets]
    canon = {plan_file.key(t): t["key"] for t in tickets}
    repeated = {}  # id -> the tickets of every plan case under it: which one a result belongs to can't be told
    for n, c in enumerate(plan_cases + [c for c in results.values() if flat(c["id"]) not in plan_ids]):
        cid = flat(c["id"]) if valid_id(c.get("id")) else ""  # a numeric id 0 is still an id; bool/list is not
        # its plan tickets, however the keys are written: one, or several ("S-1, S-2", a list: found by audit, a shared
        # case was no ticket's, so its FAIL left each PASSED); a part no plan key makes it no plan ticket's (unowned)
        tk, named = c.get("ticket"), ticket_keys(c.get("ticket"))
        mine = [t for k, t in canon.items() if k in named] if named and all(k in canon for k in named) else []
        if mine:
            tk = ", ".join(mine)
        elif n < len(plan_cases) and len(keys) == 1 and not named:
            tk, mine = keys[0], keys[:1]  # a one-ticket plan: a case naming none is its (an explorer's own case isn't)
        if not cid or cid in seen:
            # plain: each output escapes a warning once where it writes it (found by the audit, #200)
            what = " ".join(core.short(c.get("title") or c.get("expected") or "untitled", 60).split())
            warnings.append(
                f"plan.json: case '{what}' "
                + (f"repeats id {cid}" if cid else "has no id")
                + "; it is left out of this report: give it an id of its own (e.g. TC-99)"
            )
            if cid:  # a case of no plan ticket: None, so the set can hold it
                repeated.setdefault(cid, set()).update(mine or [None])
            continue
        seen.add(cid)
        res = results.get(cid, {})
        ac = c.get("ac")  # a case may cover several AC: "AC-1, AC-2" or a list
        ac = (
            ", ".join(str(a) for a in ac if isinstance(a, (str, int)) and not isinstance(a, bool))
            if isinstance(ac, list)
            else ac
        )
        merged = {
            **c,
            "id": cid,
            "ac": ac,
            "ticket": tk,
            "tickets": mine,
            "status": core.case_status(res.get("status")) or "NOT_RUN",
            "actual": core.as_text(res.get("actual")),
            "notes": core.as_text(res.get("notes")),
            "bug": core.as_text(res.get("bug")),
        }
        if n < len(plan_cases):
            merged["in_plan"] = True
        if merged["status"] == "BLOCKED":
            merged["blocked_by"] = core.block_reason(res.get("blocked_by"))
        if "annotated" in res:
            merged["annotated"] = res["annotated"]
        if isinstance(res.get("evidence_annotated"), dict):
            ev_ann = {k: v for k, v in res["evidence_annotated"].items() if isinstance(k, str) and isinstance(v, bool)}
            if ev_ann:
                merged["evidence_annotated"] = ev_ann
        if isinstance(res.get("evidence"), list):
            merged["evidence"] = [str(x) for x in res["evidence"] if isinstance(x, str) and x.strip()]
        if isinstance(res.get("evidence_error"), str) and res["evidence_error"].strip():
            merged["evidence_error"] = res["evidence_error"].strip()
        # recorded execution checks and assumption id come only from the run file, never from plan.json
        merged.pop("checks", None)
        if isinstance(res.get("checks"), list):
            checks = [" ".join(str(x).split()) for x in res["checks"] if isinstance(x, str) and x.strip()]
            if checks:
                merged["checks"] = checks
        merged.pop("assumption", None)
        if isinstance(res.get("assumption"), str) and res["assumption"].strip():
            merged["assumption"] = res["assumption"].strip().upper()
        ran_on = core.norm_build(res["build"] if isinstance(res.get("build"), str) else run_build.get(cid))
        if (
            mine
            and merged["status"] == "PASS"
            and (res.get("prior") is True or ran_on != core.norm_build(run_build.get(cid)) or older_build(ran_on, now))
        ):
            merged.update(build=ran_on, prior=True)
        elif (isinstance(res.get("build"), str) and ran_on != core.norm_build(run_build.get(cid))) or older_build(
            ran_on, now
        ):  # a result the new build's run never reached: carried in its file, or in a sibling file of an older build
            merged.update(build=ran_on, kept=True)
        out.append(merged)
    for m in out:
        if m["id"] in repeated:
            m["id_tickets"] = repeated[m["id"]] | set(m["tickets"] or [None])
    return out


def run_bugs(runs: Sequence[tuple[str, JsonObj]], warnings: list[str] | None = None) -> list[JsonObj]:
    """Every bug of every run, once, with id (BUG-n from its draft) and route. Two different bugs under one BUG-n
    (two explorers numbered alike) are both kept and named in `warnings`. A re-sighting by hash with no draft of a bug
    drafted here, or of one an earlier run file re-sighted by that hash, is that bug: its pages go in the first one's
    `seen_on` (_found_on reads them). A route keeps its query (core.keyed_route): a query-routed app's pages share a
    path, and _ticket_bugs and pass_trust tell them apart (core.same_page)."""
    out, seen = [], {}
    for name, r in runs:
        route = core.keyed_route(r.get("target")) if str(r.get("target") or "").startswith(("/", "http", "#")) else ""
        for b in entries(r, "bugs"):
            b = {**b, "id": run_folder.bug_id(b), "route": core.keyed_route(b.get("route")) or route, "target": route}
            # the run that saw it; a bug carried from an earlier attempt keeps that attempt's
            if not b.get("run_id") and isinstance(r.get("run_id"), str):
                b["run_id"] = r["run_id"]
            key = b["id"] or (b["route"], core.norm(b.get("title")))
            first = seen.get(key)
            if first is None:
                seen[key] = b
                out.append(b)
            elif b["id"] and (first["route"], core.norm(first.get("title"))) != (b["route"], core.norm(b.get("title"))):
                # two bugs under one BUG-n: neither may take the other's cases, audit or duplicate assessment
                first["id_collision"] = b["id_collision"] = True
                out.append(b)
                if warnings is not None:
                    warnings.append(
                        f"{name}: {b['id']} is also the id of another bug ({core.short(first.get('title'), 50)}); "
                        f"one draft file can't hold both: both are listed, check bugs/{b['id']}.md"
                    )
    # a re-sighting by hash (no draft) of a bug drafted in this folder is that bug, seen on one more page
    drafted, kept = {stored_hash(b): b for b in out if b["id"]}, []
    for b in out:
        given = "" if b["id"] else core.given_hash(b.get("hash"))
        # either may be the shorter prefix: one hit only (found by audit: 6 then 12 characters made two bugs)
        hit = core.match_hash_unique(given, drafted)
        twin = drafted[hit] if hit is not None else None
        if twin is None:
            kept.append(b)
            drafted.update({given: b} if given else {})  # a known bug another page re-sights too is this one
        else:
            if hit is not None and not twin["id"] and len(given) > len(hit):  # a known bug keeps its longer hash
                twin["hash"], drafted[given] = given, drafted.pop(hit)
            # a list of its own, whatever its run file wrote there (found by the code audit: a text failed every report)
            twin["seen_on"] = [*_seen_again(twin), b["route"], b["target"]]
            twin.setdefault("hash", stored_hash(twin))  # a case may call it by that hash (bug_refs)
            # seen again is a reproduction rated like a new bug (run-json.md): what it adds is the drafted one's
            if tags := sorted(bug_tags(b) - bug_tags(twin) - {"NONE"}):
                twin["ticket"] = ", ".join(sorted(bug_tags(twin) - {"NONE"}) + tags)
            if first_word(b.get("classification")) == "confirmed":
                twin["classification"] = b["classification"]
            rank = lambda x: SEVERITY_RANK.get(first_word(x.get("severity")), -1)
            if rank(b) > rank(twin):
                twin["severity"] = b["severity"]
    return kept


SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def case_bugs(c, projects=None):
    """Bugs a case names in `bug` (core.bug_refs_in, `projects` as it takes them): BUG-n ids, known bugs' 12-char
    hashes and Jira keys ("BUG-2", "BUG-2, 3f9a…", "see BUG-2", "PROJ-12"; never HTTP-500 or AC-2)."""
    return {r.value for r in core.bug_refs_in(c.get("bug"), projects)}


def names_bug(text, projects=None):
    """Whether a case's `bug` names one (core.bug_refs_in): BUG-n, a known bug's hash or a Jira key; `n/a`, `none`,
    `TBD` and words shaped like a key (HTTP-500, UTF-8, AC-2: core.NOT_PROJECTS) name none (#231). `projects`: the
    Jira projects the caller knows (memory's, the plan's tickets' and known bugs', the config's), when it has them: a
    Jira key then counts only in one of them; None: any key."""
    refs = core.bug_refs_in(text, projects)
    known = None if projects is None else set(projects)
    return any(r.kind != "jira" or known is None or r.value.rsplit("-", 1)[0] in known for r in refs)


def bug_refs(b):
    """What a case may call this bug by: its BUG-n id and, for a known bug, what its `hash` names (core.bug_ref): the
    hash, or the Jira key (found by the code audit: a case naming `PROJ-12` was no case of the bug recorded by it)."""
    ref = core.bug_ref(b.get("hash"))
    return {x for x in (str(b.get("id") or ""), ref.value if ref.kind in ("hash", "jira") else "") if x}


def known_label(b):
    """How a bug with no draft here is named by its `hash` (core.bug_ref): `known bug <hash>`, `PROJ-12 (Jira)`, or ''
    when it names neither (`n/a`, `TBD`, blank)."""
    ref = core.bug_ref(b.get("hash"))
    return {"hash": f"known bug {ref.value}", "jira": f"{ref.value} (Jira)"}.get(ref.kind, "")


def refs_meet(refs, named):
    """Whether bug references `refs` (bug_refs) and `named` (case_bugs) name one bug: one in both, or a hash and a
    4-12 character prefix of it (found by audit: a case naming a known bug's 12 characters missed its 6)."""
    hashes = lambda xs: {x for x in xs if re.fullmatch(r"[0-9a-f]{4,12}", x)}
    return bool(refs & named) or any(core.match_hash_unique(h, [n]) for h in hashes(refs) for n in hashes(named))


def bug_cases(b, cases):
    """Those of `cases` that name bug `b` in their `bug` (case_bugs): by its BUG-n id or, for a known bug, its
    12-character hash or its Jira key (bug_refs, refs_meet). Every reader asks this, so a case naming its bug by hash
    counts everywhere. A BUG-n two bugs share (`id_collision`) is the one on the case's page."""
    refs = bug_refs(b)
    pages = (b.get("route"), b.get("target"), *_seen_again(b))
    on_page = lambda c: not b.get("id_collision") or any(core.same_page(c.get("route"), p) for p in pages if p)
    return [c for c in cases if refs_meet(refs, case_bugs(c)) and on_page(c)]


def ticket_keys(t: object) -> list[str]:
    """The ticket keys a `ticket` field names, upper-cased, each once in its order: one key, or several ("S-1, S-2",
    a list). A case's (merged_cases, plan_lint) and a bug's (bug_tags) are read alike."""
    words = t if isinstance(t, (list, tuple)) else re.split(r"[\s,;/|&+]+", str(t or ""))
    return list(dict.fromkeys(str(w).strip().upper() for w in words if str(w).strip()))


def bug_tags(b):
    """The ticket keys a bug's `ticket` names, upper-cased: one key, or several ("S-1, S-2", a list)."""
    return set(ticket_keys(b.get("ticket")))


def case_tickets(c: JsonObj) -> list[str]:
    """The plan tickets a merged case counts for, as the plan spells their keys (merged_cases' `tickets`): one, each
    of a shared case's, none for a case that names no plan ticket. A case built without it: the one text its `ticket`
    is."""
    if isinstance(c.get("tickets"), list):
        return c["tickets"]
    tk = c.get("ticket")
    return [tk] if isinstance(tk, str) and tk else []


def owns(key: object, c: JsonObj) -> bool:
    """Whether case `c` is ticket `key`'s own (case_tickets; case and spaces ignored): every verdict's one rule."""
    want = str(key).strip().upper()
    return any(str(t).strip().upper() == want for t in case_tickets(c))


def _seen_again(b):
    """The pages that re-sighted bug `b` (run_bugs' `seen_on`); [] for a `seen_on` that is no list."""
    return b["seen_on"] if isinstance(b.get("seen_on"), list) else []


def _same_key(a: tuple[str, str], b: tuple[str, str]) -> bool:
    """core.same_page for two routes already keyed (core.route_key), pinned to it by a test: a reader comparing every
    bug with every case keys each route once (found by measuring: 500 cases took 96,000 route_key calls, #186)."""
    (pa, qa), (pb, qb) = a, b
    return bool(pa) and pa == pb and (not qa or not qb or qa == qb)


def _page_keys(routes: Iterable[object]) -> list[tuple[str, str]]:
    """The routes keyed (core.route_key), each once, in order; none for a route that names no page."""
    return [k for k in dict.fromkeys(map(core.route_key, filter(None, routes))) if k[0]]


def _bug_pages(b: JsonObj) -> list[tuple[str, str]]:
    """The pages bug `b` was found on, keyed: its route, its run's target and the pages that re-sighted it."""
    return _page_keys((b.get("route"), b.get("target"), *_seen_again(b)))


def _named_by(b: JsonObj, cases: list[JsonObj], refs: set[str]) -> bool:
    """Whether one of `cases` names bug `b` (bug_cases, its page rule for a BUG-n two bugs share: #226, #249); `refs`,
    every reference `cases` make, checked first so a bug none of them names costs no walk over them."""
    return refs_meet(bug_refs(b), refs) and bool(bug_cases(b, cases))


def _ticket_bugs(key, cases, bugs, known=()):
    """Bugs that belong to one ticket: tagged with it, referenced by one of its cases, or untagged on one of its routes
    (unless a case of another ticket names it: then it is that ticket's bug, not every ticket's on a shared page; a
    case of no plan ticket takes none from its page). A case names a bug as bug_cases reads it."""
    want = str(key).strip().upper()
    mine = [c for c in cases if owns(want, c)]
    others = [c for c in cases if case_tickets(c) and not owns(want, c)]
    refs, named = set().union(*map(case_bugs, mine)), set().union(*map(case_bugs, others))
    routes = _page_keys(c.get("route") for c in mine)
    tickets = {str(t).strip().upper() for c in cases for t in case_tickets(c)} | {str(k).strip().upper() for k in known}
    # 's-1 ' is S-1, 'S-1, S-2' is both; 'none' or an unknown key is no tag
    # untagged: on one of the ticket's routes, or found by the run of one (a record page opened from its list page)
    return [
        b
        for b in bugs
        if want in bug_tags(b)
        or _named_by(b, mine, refs)
        or (
            not (bug_tags(b) & tickets)
            and any(_same_key(p, r) for p in _bug_pages(b) for r in routes)
            and not _named_by(b, others, named)
        )
    ]


def own_bugs(key, cases, its_bugs):
    """Those of a ticket's bugs (_ticket_bugs) that are its own defects: tagged with it or named by one of its cases
    (bug_cases). The others were found on its page: a team fails a ticket for its own defects only (stated by one)."""
    want = str(key).strip().upper()
    mine = [c for c in cases if owns(want, c)]
    refs = set().union(*map(case_bugs, mine))
    return [b for b in its_bugs if want in bug_tags(b) or _named_by(b, mine, refs)]


def bug_owners(bugs, cases, tickets):
    """Per bug, the plan tickets it counts for (as their verdicts count it), else the ticket it names (not 'none').
    One _ticket_bugs pass per ticket: each pass reads every case."""
    owned = [(str(t), {id(x) for x in _ticket_bugs(t, cases, bugs, tickets)}) for t in tickets]
    return [
        [t for t, ids in owned if id(b) in ids]
        or ([str(b["ticket"])] if b.get("ticket") and str(b["ticket"]).strip().lower() != "none" else [])
        for b in bugs
    ]


def first_word(v):
    """'confirmed' from 'Confirmed (2/2)', 'high' from 'High ': agents add words to the value."""
    return (core.norm(v).split() or [""])[0]


def is_serious(b):
    return first_word(b.get("classification")) == "confirmed" and first_word(b.get("severity")) in (
        "critical",
        "high",
    )


def _bug_word(b):
    sev = " ".join(str(b.get("severity") or "").split()).upper() or "unrated"
    extra = "" if first_word(b.get("classification")) in ("confirmed", "") else f" {str(b['classification']).lower()}"
    name = b.get("id") or " ".join(x for x in (_known_word(b), *core.as_text(b.get("title")).split()) if x)
    return f"{name} {sev}{extra}"


def _known_word(b):
    """The word before a known bug's title in a line: `known bug`, its Jira key, or none."""
    ref = core.bug_ref(b.get("hash"))
    return {"hash": "known bug", "jira": ref.value}.get(ref.kind, "")


def _some(parts, n=3):
    return "; ".join(parts[:n]) + (f"; +{len(parts) - n} more" if len(parts) > n else "")


def ac_id(ac):
    """An AC's id as text ('' when missing or not a string or number: a list there must not break the report)."""
    return str(ac["id"]).strip() if isinstance(ac.get("id"), (str, int)) and not isinstance(ac["id"], bool) else ""


def ticket_acs(t: JsonObj) -> list[JsonObj]:
    """A ticket's ACs as the reports list them: each once, one written as text too ({"text": ...})."""
    acs = t.get("acs") if isinstance(t, dict) else None
    return [ac if isinstance(ac, dict) else {"text": ac} for ac in (acs if isinstance(acs, list) else [])]


def ac_key(a):
    """An AC id as compared: case and spaces don't count ('ac-1 ' is AC-1)."""
    return re.sub(r"\s+", "", str(a)).upper()


def case_ac_tokens(c) -> list[tuple[str, str]]:
    """[(as written, ac_key)] for each AC token a case names: "AC-1", "AC-1, AC-2" or a list of them."""
    ac = c.get("ac")
    ids = ac if isinstance(ac, list) else re.split(r"[,;]", str(ac or ""))
    return [
        (str(a).strip(), ac_key(a))
        for a in ids
        if isinstance(a, (str, int)) and not isinstance(a, bool) and str(a).strip()
    ]


def case_acs(c):
    """The AC ids a case covers, as ac_key gives them: "AC-1", "AC-1, AC-2" or a list of them."""
    return {k for _, k in case_ac_tokens(c)}


def uncovered_acs(ticket: JsonObj, cases: Iterable[JsonObj], locations: Sequence[Location] = ()) -> list[JsonObj]:
    """`ticket`'s ACs with an id that none of `cases` (its own) covers and that are not left out on purpose: validly
    `excluded`, or named by an `out_of_scope` line or an excluded affected location of `locations` (excluded_acs: an
    AC is said once, as not tested, never also as one with no test; #183). An `excluded` the gate refuses
    (plan_file.exclusion_error) leaves it uncovered. The report's uncovered ACs and the dispatch gate's."""
    covered = {a for c in cases for a in case_acs(c)}
    left_out = {k for _, k, _, _ in excluded_acs(ticket, locations)}
    out = []
    for a in entries(ticket, "acs"):
        if not (aid := ac_id(a)) or ac_key(aid) in covered:
            continue
        ex = plan_file.ac_exclusion(a)
        if plan_file.exclusion_error(ex) if ex.present else ac_key(aid) not in left_out:
            out.append(a)
    return out


_OOS_PREFIX_RE = re.compile(r"^\s*AC-\d+\s*[:.)–—-]\s*", re.I)


def _strip_ac_prefix(aid: str, line: str) -> str:
    """Drop a redundant leading `AC-5: ` from an out_of_scope line so `AC-5 not tested: <reason>` reads cleanly."""
    cleaned = _OOS_PREFIX_RE.sub("", line, 1).strip() if re.match(rf"^\s*{re.escape(aid)}\b", line, re.I) else line
    return cleaned or line


def excluded_acs(ticket: JsonObj, locations: Sequence[Location] = ()) -> list[tuple[str, str, str, bool]]:
    """[(display AC id, ac_key, reason, omitted)] for each ticket AC not tested because it is `excluded`, named in
    `plan.out_of_scope`, named or area/component-matched in an excluded affected location (`locations`, the impact
    map's: its one rule of which entry is excluded; 'shares the same code' included), or listed in `source_ac_ids` yet
    omitted from `plan.acs`. Deduplicated by ac_key, first reason wins."""
    plan_acs = entries(ticket, "acs")
    by_key = {ac_key(aid): aid for a in plan_acs if (aid := ac_id(a))}
    seen: set[str] = set()
    out: list[tuple[str, str, str, bool]] = []

    def add(raw_id: str, reason: str) -> None:
        k = ac_key(raw_id)
        if not k or k in seen:
            return
        seen.add(k)
        disp = by_key.get(k, " ".join(raw_id.split()))
        out.append((disp, k, " ".join(reason.split()) or "excluded", k not in by_key))

    for a in plan_acs:
        if (aid := ac_id(a)) and (ex := plan_file.ac_exclusion(a)).present:
            add(aid, ex.reason or "excluded")
    for aid, line in plan_file.out_of_scope_acs(ticket):
        add(aid, _strip_ac_prefix(aid, line))
    for loc in locations:
        if loc.status == "excluded" and loc.named_acs:
            for aid in loc.named_acs:
                add(aid, loc.excluded)
    for aid in plan_file.source_ac_ids(ticket):
        if ac_key(aid) not in by_key:
            add(aid, "omitted from test plan")
    return out


def _runs_of(cases, runs, ended=("blocked",)):
    """[(file name, run)] of the runs on one of these cases' pages or reporting one of them whose status' first word
    is one of `ended` (None: any but `completed`, a run that did not finish or gave no known status)."""
    ids, routes = {c["id"] for c in cases}, _page_keys(c.get("route") for c in cases)
    on_page = lambda r: any(_same_key(core.route_key(r.get("target")), x) for x in routes)
    stopped = lambda w: w != "completed" if ended is None else w in ended
    return [
        (name, r)
        for name, r in runs
        if stopped(first_word(r.get("status")))
        and (on_page(r) or any(workspace.flat(x.get("id")) in ids for x in entries(r, "cases")))
    ]


def _blocked_runs(cases, runs):
    """[(file name, run)] of the runs that ended BLOCKED on one of these cases' pages or reporting one of them: their
    PASS results can't be trusted. The one rule for verdict() and for what a partial --retest must re-run (a run that
    did not finish blocks the verdict too, but its passes stand for a retest: an INCOMPLETE page is one `--resume`
    runs again)."""
    return _runs_of(cases, runs)


def pass_trust(cases, runs, tickets, unread):
    """Whether a merged case's PASS is trusted, as a --retest reads it (runstate: what it carries on as a prior pass):
    verdict()'s rules per case. A PASS is not trusted when a file of the folder can't be read (`unread`), a run that
    ended BLOCKED reported it or ran on its page, or a CONFIRMED CRITICAL/HIGH bug of its ticket that no retested case
    names was found on its page or names it: a partial retest must not make it a prior pass and drop the reason the
    ticket didn't pass. `tickets`, the plan's ticket keys."""
    bugs = run_bugs(runs)
    retested = [c for c in cases if c["status"] != "PASS"]
    rechecked = set().union(*map(case_bugs, retested))
    of = lambda c: case_tickets(c) or [""]  # a shared case's: each of its tickets'; '' for a case of none
    serious = {
        t: [b for b in _ticket_bugs(t, cases, bugs, tickets) if is_serious(b) and not _named_by(b, retested, rechecked)]
        for t in {t for c in cases for t in of(c)}
    }

    def trusted(c):
        found_here = lambda b: any(core.same_page(p, c.get("route")) for p in (b.get("route"), b.get("target")))
        return (
            c["status"] == "PASS"
            and not unread
            and not _blocked_runs([c], runs)
            and not any(found_here(b) or bug_cases(b, [c]) for t in of(c) for b in serious[t])
        )

    return trusted


def stale_results(run, now):
    """(whether every result of an earlier run file is stale, the case ids it kept from an earlier build): a run that
    ended BLOCKED (its PASS is not trusted) or ran on an older build than `now` (now_build's: a new build's re-run
    stopped before this page) leaves nothing a re-run keeps; else a result it kept from an older build is stale."""
    if first_word(run.get("status")) == "blocked" or older_build(run.get("build"), now):
        return True, set()
    ids = {
        workspace.flat(c.get("id"))
        for c in entries(run, "cases")
        if isinstance(c.get("build"), str) and older_build(c["build"], now)
    }
    return False, ids


def _failed_reason(fails):
    """One entry for the failed cases: the case and its AC, or how many failed and on which ACs; [] for none."""
    if len(fails) == 1:
        c = fails[0]
        failed = [f"{c['id']} failed" + (f" ({c['ac']})" if c.get("ac") else "")]
    else:  # several: one entry naming them all
        acs = sorted(
            {a for c in fails for a in case_acs(c)},
            key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a)],
        )
        ids = [c["id"] for c in fails]
        failed = (
            [
                f"{len(ids)} cases failed ({', '.join(ids[:6])}{f', +{len(ids) - 6}' if len(ids) > 6 else ''})"
                + (f" on {', '.join(acs)}" if acs else "")
            ]
            if fails
            else []
        )
    return failed


CASE_ASSUMPTION_RE = re.compile(r"\b(?:per\s+(Q\d+)\s+assumption|on\s+assumption\s+(Q\d+)|assumption\s+(Q\d+))\b", re.I)


def case_assumption(c: JsonObj) -> str:
    """The open question id (e.g. `Q1`) whose assumption judged a PASS/FAIL case, else ''."""
    if core.case_status(c.get("status")) not in ("PASS", "FAIL"):
        return ""
    raw = core.as_text(c.get("assumption")).strip()
    if raw and (m := re.fullmatch(r"Q\d+", raw, re.I)):
        return m.group(0).upper()
    for field in ("actual", "notes"):
        if m := CASE_ASSUMPTION_RE.search(core.as_text(c.get(field))):
            return next(g for g in m.groups() if g).upper()
    return ""


LOST_WORD = {"FAIL": "failed", "BLOCKED": "blocked", "NOT_RUN": "not run", "QUESTION": "has an open question"}


def unowned(cases: list[JsonObj], known: Iterable[str]) -> list[JsonObj]:
    """The cases that did not pass and name no plan ticket ('S1', 'S-1, S9' with S9 no plan key, or a plan case with
    no ticket in a multi-ticket plan): no ticket owns them, so no ticket of the plan reads PASSED while one is
    (ticket_verdict), and verdict() and REPORT.md name each with what its `ticket` says (ticket_said)."""
    plan_keys = {str(k).strip().upper() for k in known}
    return [
        c
        for c in cases
        if plan_keys
        and (c.get("status") or "NOT_RUN") != "PASS"
        and (bool(c.get("ticket")) or (bool(c.get("in_plan")) and len(plan_keys) > 1))
        and not any(owns(k, c) for k in plan_keys)
    ]


def lost_said(c: JsonObj) -> str:
    """A case of no plan ticket (unowned) as the verdict's reason names it: `TC-3 failed and names no plan ticket
    (S1)`; with no `ticket`, without the brackets."""
    said = ticket_said(c)
    word = LOST_WORD.get(c.get("status") or "NOT_RUN", "not run")
    return f"{c['id']} {word} and names no plan ticket" + (f" ({said})" if said else "")


def ticket_said(c: JsonObj) -> str:
    """What a case's `ticket` says, on one line ('' for none): `S1`, `S-1, S9` (a list's parts joined)."""
    tk = c.get("ticket")
    parts = tk if isinstance(tk, (list, tuple)) else [tk]
    return ", ".join(x for p in parts if (x := " ".join(core.as_text(p).split())))


@core.record
class Testing:
    """What the plan and the run files say beyond one ticket's own cases and bugs. verdicts() fills it once for every
    ticket; left out, the testing has started and has nothing more to say."""

    started: bool = True  # False while no test run has reported yet
    known: Iterable[str] = ()  # the plan's ticket keys: a bug or question tagged with another key is every ticket's
    runs: Sequence[tuple[str, JsonObj]] = ()  # [(file name, run)]: one that ended BLOCKED blocks what it tested
    prior_passed: Sequence[JsonObj] = ()  # cases from an earlier build not re-run in this partial retest
    questions: Sequence[JsonObj] = ()  # the plan's, as question_items gives them: an open [BLOCKING] one is a note
    unread: Sequence[str] = ()  # run files that couldn't be read (load_run): nothing passes while one is unknown
    asked: Sequence[Question] = ()  # every question entry (question_entries)
    impact: ImpactMap | None = None  # the impact map, the one source of its affected locations; None: no plan read
    checks: Checks | None = None  # what the report read beside the run files (signals, the audit); None: nothing
    no_evidence: frozenset[str] = frozenset()  # executed cases with no image nor error note (evidence_gaps)
    planned: bool = True  # the plan has cases (not an analysis): an AC no case covers is a caveat
    judged: bool = False  # a judged read (testing_of's run_dir): its AC statuses and discovery gaps are worked out


def blocked_reasons(key, cases: list[JsonObj], testing: Testing) -> list[Reason]:
    """Why ticket `key` is BLOCKED when no failure makes it FAIL, every reason as data ([] when nothing blocks it): its
    run files that couldn't be read, else no test case, else its cases whose id repeats, its cases blocked or not run
    (one reason per kind and route said: 12 blocked cases don't repeat one error 12 times), and each run on its pages
    that ended BLOCKED, did not finish or gave no known status (_run_reasons: its passes are no clean result, #225)."""
    st = lambda c: c.get("status") or "NOT_RUN"
    mine = [c for c in cases if owns(key, c) and not c.get("prior")]  # a prior pass is in prior_passed
    kept = [c for c in cases if owns(key, c) and c.get("prior")]  # this folder's own, from an earlier build
    if testing.unread:
        return [Reason("unread", list(testing.unread))]
    if not mine and not any(owns(key, c) for c in testing.prior_passed):
        return [Reason("no cases", [])]
    # a reason names cases, never quotes what they saw: REPORT.md shows that once, in full, under the case's AC; a case
    # not run that said nothing gets its page (no result reported for it)
    route = lambda c: (
        core.keyed_route(c["route"])  # with its query: a query-routed app's pages are each their own
        if st(c) == "NOT_RUN" and c.get("route") and not (c.get("notes") or c.get("actual"))
        else ""
    )
    unsure = [c for c in cases if key in c.get("id_tickets", ())]  # its result may be another plan case's
    stuck: dict[tuple[ReasonKind, str], list[str]] = {}
    for c in unsure:
        stuck.setdefault(("repeated id", ""), []).append(c["id"])
    for c in (c for c in mine if c not in unsure):
        if st(c) == "BLOCKED":
            stuck.setdefault(("BLOCKED", ""), []).append(c["id"])
        elif st(c) == "NOT_RUN":
            stuck.setdefault(("NOT_RUN", route(c)), []).append(c["id"])
    ended = _run_reasons(_runs_of(mine + kept, testing.runs, None))  # a kept pass hides none
    return [Reason(kind, ids, detail) for (kind, detail), ids in stuck.items()] + ended


def _blocked_run(name: str, r: JsonObj) -> Reason:
    """A run that ended BLOCKED: its page as the run file gives it (else none), its summary on one line, its file."""
    return Reason(
        "run blocked",
        [str(r["target"])] if r.get("target") else [],
        " ".join(str(r.get("summary") or "").split()),
        name,
    )


def cases_said(ids: list[str]) -> str:
    """Cases a reason names: `TC-1`, or `3 cases (TC-1 to TC-3)` (an en dash for `to`)."""
    return ids[0] if len(ids) == 1 else f"{len(ids)} cases ({ids[0]}–{ids[-1]})"


def blocked_said(r: Reason) -> list[str]:
    """A BLOCKED reason in the verdict's words, which name the plan's and the run's files: one entry, one per file for
    unreadable run files."""
    if r.kind == "unread":
        return [f"{f} unreadable: its results are not counted" for f in r.ids]
    if r.kind == "no cases":
        return ["no test cases"]
    if r.kind == "run blocked":
        where = (core.keyed_route(r.ids[0]) if r.ids else "") or r.file
        return [
            (f"the run on {where}" if where else "a run") + " ended BLOCKED" + (f": {r.detail}" if r.detail else "")
        ]
    if r.kind in ("run unfinished", "run unknown"):
        where = (core.keyed_route(r.ids[0]) if r.ids else "") or r.file
        return [
            (f"the run on {where}" if where else "a run") + f" did not finish ({r.detail}): finish or re-run that page"
        ]
    if r.kind == "repeated id":
        return [f"{cases_said(r.ids)} repeats an id in plan.json: its result can't be told apart"]
    said = (
        "blocked" if r.kind == "BLOCKED" else "not run" + (f": no result reported for {r.detail}" if r.detail else "")
    )
    return [f"{cases_said(r.ids)} {said}"]


def drift_of(ticket: str | JsonObj) -> Reason | None:
    """What the plan says changed in a ticket's requirements since its plan was made (its `drift`), as data: its text
    on one line, '' when the plan says only that they changed (true, a list); None when nothing did."""
    d = ticket.get("drift") if isinstance(ticket, dict) else None
    if not d:
        return None
    if isinstance(d, str):
        return Reason("drift", [], " ".join(d.split())) if d.strip() else None
    return Reason("drift", [], "")


def verdict(
    ticket: str | JsonObj,
    cases: list[JsonObj],
    bugs: list[JsonObj],
    testing: Testing | None = None,
    reasons: list[Reason] | None = None,
) -> tuple[Verdict, str]:
    """(verdict, reason) for one ticket: FAIL, BLOCKED, PASS WITH NOTES or PASS (rules: docs/GUIDE.md, "Reading REPORT.md");
    NOT STARTED while no test run has reported yet. An open [BLOCKING] question is the ticket's when it is tagged with
    it or with no plan ticket. Its notes on passes from an earlier build and ACs no case covers are its caveats
    (`reasons`: _reasons of its scope, worked out here when not given)."""
    testing = testing or Testing()
    if not testing.started:
        return "NOT STARTED", "testing hasn't started yet"
    if reasons is None:
        reasons = _reasons(_ticket_scope(ticket, cases, bugs, testing), testing)
    caveat = {r.kind: r for r in reasons}
    key = ticket.get("key") if isinstance(ticket, dict) else ticket
    mine = [c for c in cases if owns(key, c) and not c.get("prior")]  # a prior pass is in prior_passed
    its_bugs = _ticket_bugs(key, cases, bugs, testing.known)
    st = lambda c: c.get("status") or "NOT_RUN"
    unsure = [c for c in cases if key in c.get("id_tickets", ())]  # its result may be another plan case's
    fails = [c for c in mine if st(c) == "FAIL" and c not in unsure]
    failed = _failed_reason(fails)
    own = own_bugs(key, cases, its_bugs)
    serious = [_bug_word(b) for b in own if is_serious(b)]
    if failed or serious:
        return "FAIL", _some(failed + serious)
    blocked = [x for r in blocked_reasons(key, cases, testing) for x in blocked_said(r)]
    if blocked:
        return "BLOCKED", _some(blocked, 2)
    qid = lambda q: re.match(r"\s*(Q\d+)\b", q["text"])
    drift = drift_of(ticket)
    acs = ticket.get("acs") if isinstance(ticket, dict) else None
    no_id = sum(not (isinstance(a, dict) and ac_id(a)) for a in (acs if isinstance(acs, list) else []))
    lost = unowned(cases, testing.known)
    blocking = open_blocking(key, testing)
    unnumbered = sum(not qid(q) for q in blocking)  # its text is in REPORT.md's What to do: counted here, not quoted
    notes = (
        # first: while one does not pass, no ticket is PASSED (ticket_verdict), and the note says what to fix
        [f"{lost_said(c)}: fix its `ticket` in plan.json" for c in lost]
        + ([f"requirements changed: {drift.detail or 'see `drift` in plan.json'}"] if drift else [])
        + [f"{m.group(1)} open blocking question" for q in blocking if (m := qid(q))]
        + ([f"{unnumbered} open blocking question{'s' * (unnumbered != 1)}"] if unnumbered else [])
        + [f"{c['id']} open question" for c in mine if st(c) == "QUESTION"]
        + [f"{c['id']} passed on assumption {aq}" for c in mine if st(c) == "PASS" and (aq := case_assumption(c))]
        + [
            _bug_word(b) + (" found on its page, not by its cases" if is_serious(b) and b not in own else "")
            for b in its_bugs
        ]
        + [f"{a} has no test case" for a in (caveat["uncovered ac"].ids if "uncovered ac" in caveat else [])]
        + [
            f"{r.ids[0]} not tested: {r.detail}" if r.detail else f"{r.ids[0]} not tested"
            for r in reasons
            if r.kind == "excluded ac" and r.ids
        ]
        + (
            [f"{no_id} AC{'s' * (no_id != 1)} with no id: no test case can cover {'it' if no_id == 1 else 'them'}"]
            if no_id
            else []
        )
    )
    if prior := caveat.get("prior"):
        n = len(prior.ids)
        notes.append(f"{n} case{'s' * (n != 1)} verified on prior build {prior.detail}; not re-run here")
    if notes:
        return "PASS WITH NOTES", _some(notes)
    return "PASS", f"all {len(mine)} cases passed"


def open_blocking(key, testing: Testing) -> list[JsonObj]:
    """The open [BLOCKING] plan questions of ticket `key`: tagged with it or with no plan ticket."""
    return [
        q
        for q in testing.questions
        if not q["resolved"] and "[BLOCKING]" in q["text"].upper() and question_of(q, key, testing.known)
    ]


# ---------- decided with the verdict (ADR 0010): each AC's status, the questions and the caveats.
# REPORT.md, the Jira comment and the handoff word them, each in its own words, and judge none of them.
AC_STATUSES = ("Met", "Partially Met", "Not Met", "Not Verified", "Requires Clarification")  # GLOSSARY, AC status
# what a result does not establish (GLOSSARY, Caveat), each decided once, by _reasons
CAVEATS = (
    "prior",
    "unknown build",
    "partly unknown build",
    "no evidence",
    "severe signal",
    "uncovered ac",
    "excluded ac",
    "discovery gap",
    "unexplained question",
)
# what a report says of a run beside the caveats: it could not be read, it ended blocked or unfinished, with no known
# status, or ran on a build some runs did not give (REPORT.md's Not checked)
RUN_NOTES = ("unread", "run blocked", "run unfinished", "run unknown", "partly unknown build")
# a question's id and priority tags, in either order, as QUESTION_TAG reads them: `Q1: [BLOCKING] `, `[blocking] Q1 `
QUESTION_LEAD = re.compile(r"(?:\s*(?:q\d+\b|\[(?:blocking|high|low)\])[\s:.)–-]*)*", re.I)


@core.record
class Reason:
    """One thing a result leaves unsure, as data: a caveat (CAVEATS), a run's note (RUN_NOTES), why a ticket is BLOCKED
    (blocked_reasons) or its drift. Each report words it its own way."""

    kind: ReasonKind  # its kind (contracts.ReasonKind)
    ids: list[str]  # what it is about, in order: case, AC, question or bug ids, a run's page, run files, signals
    detail: str = ""  # what more it says: a build, a route, a run's summary or status, drift's text ('' for none)
    file: str = ""  # the run file it is about, for a run's reason: REPORT.md may name it, the Jira comment never


@core.record
class Question:
    """One entry of the questions every report gives: an asked question, or an inconclusive case no open question is
    about (the reports ask what that case should expect)."""

    id: str  # Q1: the number its text starts with while no other entry has it, else the next free one
    rank: int  # 0 blocking, 1 high, 2 low (question_rank); an inconclusive case's 0, as sign-off waits on it
    tickets: list[str]  # the plan tickets it counts for: its `ticket`, else every one (question_of); a case's own
    question: JsonObj | None  # the question, as merge_questions gives it; None for a case's
    case: JsonObj | None  # the inconclusive case; None for a question
    # (case id, `Q1`) of each inconclusive case whose text names this question by the id its own run, else the plan,
    # wrote it with (#213: a run's Q1 renumbered Q2 is still what its case's `see Q1` means); () for a case's
    named_by: tuple[tuple[str, str], ...] = ()


@core.record
class AcResult:
    """One acceptance criterion's AC status and what decided it, as data; [] or '' for what does not apply."""

    ac: JsonObj  # as plan.json gives it ({"text": ...} for one written as text)
    id: str  # its id; '' for none
    status: AcStatus  # one of AC_STATUSES
    cases: list[str]  # the cases that cover it, the passes kept from an earlier build included
    gap: str  # Not Verified with no result to cite: "no id", "not run yet", "no case yet" or "no case"
    failed: list[str]  # Not Met: its cases of this build that failed
    bugs: list[JsonObj]  # the bugs its cases name: Not Met's serious ones, Partially Met's every one
    asked: list[str]  # Requires Clarification: its inconclusive cases
    questions: list[str]  # Requires Clarification: the ids of the questions it waits on
    prior: list[str]  # Partially Met: its cases that passed on an earlier build only
    stuck: list[tuple[str, str]]  # (case, result) of its cases blocked or not run (Not Verified: every one)
    drift: bool  # Partially Met: its ticket's requirements changed
    excluded_reason: str = ""  # why this AC was not tested (ac.excluded, out_of_scope, excluded impact, or omitted)
    omitted: bool = False  # True when the AC came from source_ac_ids / out_of_scope and was missing from plan.acs


@core.record
class Checks:
    """What the report reads beside the run files that is a caveat: it never changes a verdict."""

    severe: dict[str, list[str]]  # per run file name, the severe browser signals no bug explains
    evidence: tuple[str, ...] | None = None  # the names in evidence/ (run_folder.evidence_names); None: listed here


@core.record
class Scope:
    """What one ticket's caveats, or its folder's, are read from (_reasons)."""

    cases: list[JsonObj]  # its cases of this folder's runs, without the passes kept from an earlier build
    prior: list[JsonObj]  # its passes kept from an earlier build, not re-run here (kept())
    bugs: list[JsonObj]  # its bugs
    runs: list[tuple[str, JsonObj]]  # the run files that tested it
    builds: list[str]  # the builds its results came from
    blocking: list[Question]  # its open blocking questions
    uncovered: list[str]  # its ACs with an id no case covers (`S-1 / AC-2` beside other tickets); none in an analysis
    drift: list[str]  # the tickets whose requirements changed after the plan
    unexplained: list[str]  # its inconclusive cases no open question is about
    excluded: tuple[tuple[str, str], ...] = ()  # ((AC label, reason), ...) for excluded, out_of_scope, or omitted ACs


def question_said(q: JsonObj) -> str:
    """A question's text without its leading id and priority tags."""
    return QUESTION_LEAD.sub("", q["text"], 1) or q["text"]


def own_number(text: str) -> int:
    """The number of the id a question's text starts with (`Q3 [LOW] …`, `[HIGH] Q3: …`), else 0."""
    lead = QUESTION_LEAD.match(text)
    m = re.search(r"q(\d+)", lead.group(0) if lead else "", re.I)
    return int(m.group(1)) if m else 0


def question_entries(
    items: list[JsonObj],
    cases: list[JsonObj],
    keys: list[str],
    runs: Sequence[tuple[str, JsonObj]] = (),
) -> list[Question]:
    """The questions every report gives: `items` (question_items' of the plan, then of each run, `where` a run's
    target or file name) merged, the open ones by rank, then the resolved; then each inconclusive case of `cases`
    (this folder's runs', reported in `runs`) no open question is about. Each keeps the id its text starts with while no
    other has it; the rest are numbered on past them. A case that names a question by id (`see Q1`) names the one its
    own run wrote with that id, else one no run asked (the plan's), before any is renumbered (`named_by`, #213)."""
    merged = merge_questions(items)
    ordered = sorted([q for q in merged if not q["resolved"]], key=question_rank) + [q for q in merged if q["resolved"]]
    open_qs = [q for q in ordered if not q["resolved"]]
    where_run: dict[str, set[str]] = {}  # a case's id -> the labels of the runs that reported it
    for name, r in runs:
        for x in entries(r, "cases"):
            where_run.setdefault(workspace.flat(x.get("id")), set()).add(str(r.get("target") or name))
    any_run = set().union(*where_run.values())
    named_by: dict[int, list[tuple[str, str]]] = {}  # id() of a merged question -> (case id, `Q1`) naming it
    for case in cases:
        if case.get("status") != "QUESTION":
            continue
        mine = where_run.get(workspace.flat(case.get("id")), set())
        text = " ".join(core.as_text(case.get(k)).lower() for k in ("notes", "actual"))
        for qid in sorted(set(re.findall(r"\bq\d+\b", text))):  # "see Q1"
            said_so = [m for m in merged if _question_key(m["text"])[0] == qid]
            for m in (
                [m for m in said_so if mine & set(m["where"])]  # its own run's
                or [m for m in said_so if not any_run & set(m["where"])]  # else one no run asked: the plan's
                or said_so
            ):
                named_by.setdefault(id(m), []).append((case["id"], qid.upper()))
    waits = lambda c: any(cid == c["id"] for m in open_qs for cid, _ in named_by.get(id(m), ())) or asked(c, open_qs)
    said: list[tuple[JsonObj | None, JsonObj | None]] = [(q, None) for q in ordered]
    said += [(None, c) for c in cases if c.get("status") == "QUESTION" and not waits(c)]
    own = [own_number(q["text"]) if q else 0 for q, _ in said]
    nxt, taken, out = max(own, default=0), set(), []
    for n, (q, c) in zip(own, said, strict=True):
        if not n or n in taken:
            nxt += 1
            n = nxt
        taken.add(n)
        if q is not None:
            tickets = [k for k in keys if question_of(q, k, keys)]
            out.append(Question(f"Q{n}", question_rank(q), tickets, q, None, tuple(named_by.get(id(q), ()))))
        elif c is not None:
            out.append(Question(f"Q{n}", 0, [k for k in keys if owns(k, c)], None, c))
    return out


def _entry_of(entries: Sequence[Question], q: JsonObj) -> Question:
    """A plan question (open_blocking's) as an entry: the id of the entry with its words, else with its own id, and
    its own text (two questions can share an id: each names its own ACs; found by the code audit: the number was read
    first, so two questions both written `Q1` were both the first one's entry)."""
    n, said = own_number(q["text"]), " ".join(question_said(q).lower().split())
    asked_qs = [(x, x.question) for x in entries if x.question is not None]
    x = next(
        (x for x, y in asked_qs if " ".join(question_said(y).lower().split()) == said),
        next((x for x, y in asked_qs if n and own_number(y["text"]) == n), None),
    )
    return Question(x.id, x.rank, x.tickets, q, None) if x else Question("a question", 0, [], q, None)


def asked_by(c: JsonObj, entries: Sequence[Question]) -> str:
    """The id of the question an inconclusive case waits on: the open question it names by id (`named_by`), else its
    own entry or the open question it asks in words; ''."""
    is_open = lambda x: x.question is not None and not x.question["resolved"]
    return next((x.id for x in entries if is_open(x) and any(cid == c["id"] for cid, _ in x.named_by)), "") or next(
        (
            x.id
            for x in entries
            if (x.case is not None and x.case["id"] == c["id"]) or (is_open(x) and asked(c, [x.question]))
        ),
        "",
    )


# the block reasons (core.BLOCK_REASONS) that stop a case on the page, where its image shows what stopped it; the others
# stop it before the browser (an approval, a precheck, a rule) or say nothing of where (other)
IMAGED_BLOCKS = ("setup", "compatibility", "sign-in", "page", "bug", "person")


def evidence_gaps(
    cases: Iterable[JsonObj], run_dir: str | Path | None, names: tuple[str, ...] | None = None
) -> list[str]:
    """Ids of FAIL cases, and BLOCKED ones stopped on the page (IMAGED_BLOCKS), whatever their id's shape, lacking both a
    non-empty screenshot and an evidence_error note: the report's evidence caveat and the stop check's ask, in any mode
    (the one rule, I2). A pass takes no image (the user's call: images only for what failed, was blocked or is a bug).
    `names`: the evidence folder's listing (run_folder.evidence_names), else listed here once."""
    if run_dir is None:
        return []
    all_cases = list(cases)
    ran = [
        c
        for c in all_cases
        if (
            c.get("status") == "FAIL"
            or (c.get("status") == "BLOCKED" and core.block_reason(c.get("blocked_by")) in IMAGED_BLOCKS)
        )
        and not core.as_text(c.get("evidence_error")).strip()
    ]
    names = run_folder.evidence_names(run_dir) if ran and names is None else names
    owners = tuple(dict.fromkeys([*(str(c.get("id") or "").strip() for c in all_cases), *_plan_case_ids(run_dir)]))
    return [str(c.get("id")) for c in ran if not case_evidence_paths(run_dir, c, names, owners)]


def bug_in_line(b: JsonObj) -> str:
    """A bug as a line names it: its draft's number (`BUG-1`), else `known bug <hash>` or `PROJ-12 (Jira)`
    (known_label), else its title."""
    if b.get("id"):
        return str(b["id"])
    return known_label(b) or str(b.get("title") or "") or "an untitled bug"


def _run_reasons(runs: Sequence[tuple[str, JsonObj]]) -> list[Reason]:
    """A run that ended blocked, did not finish (INCOMPLETE) or gave no known status: its page (else its file)."""
    out = []
    for name, r in runs:
        word, where = first_word(r.get("status")), [str(r["target"])] if r.get("target") else []
        if word == "blocked":
            out.append(_blocked_run(name, r))
        elif word != "completed":
            said = str(r.get("status") or "") or "no status"
            out.append(Reason("run unfinished" if word == "incomplete" else "run unknown", where, said, name))
    return out


def _reasons(s: Scope, testing: Testing) -> list[Reason]:
    """Everything that leaves a ticket's, or its folder's, result unsure, as data: the runs' notes (RUN_NOTES) and the
    caveats (CAVEATS), each decided here once."""
    checks = testing.checks or Checks({})
    out = [Reason("unread", list(testing.unread))] if testing.unread else []
    out += _run_reasons(s.runs)
    if severe := [k for name, _ in s.runs for k in checks.severe.get(name, [])]:
        out.append(Reason("severe signal", severe))
    if s.prior:
        builds = ", ".join(sorted({str(c.get("build") or core.UNKNOWN) for c in s.prior}))
        out.append(Reason("prior", [str(c["id"]) for c in s.prior], builds))
    known = sorted({b for b in map(core.norm_build, s.builds) if b != core.UNKNOWN})
    if testing.started and not known:  # no run file read gave one (or none could be read)
        out.append(Reason("unknown build", []))
    elif core.UNKNOWN in map(core.norm_build, s.builds):
        out.append(Reason("partly unknown build", [], ", ".join(known)))  # its detail: the builds that are known
    out += [Reason("uncovered ac", s.uncovered)] if s.uncovered else []
    out += [Reason("excluded ac", [label], why) for label, why in s.excluded]
    if gaps := [str(c["id"]) for c in s.cases if str(c["id"]) in testing.no_evidence]:
        out.append(Reason("no evidence", gaps))
    if gaps := _gaps(testing):
        out.append(Reason("discovery gap", gaps))
    out += [Reason("unexplained question", s.unexplained)] if s.unexplained else []
    return out


def ac_label(t: JsonObj, a: JsonObj, multi: bool) -> str:
    """An AC as a folder's reasons name it: `AC-1`, beside other tickets `S-1 / AC-1`."""
    return (f"{t['key']} / " if multi else "") + " ".join(ac_id(a).split())


def _ac_result(
    ac: JsonObj, s: Scope, bugs: list[JsonObj], testing: Testing, excl_by_key: dict[str, str] | None = None
) -> AcResult:
    """One AC's status: Not Met, Requires Clarification, Not Verified, Partially Met or Met (docs/GUIDE.md), first
    match wins, and what decided it."""
    aid = ac_id(ac)
    out = AcResult(ac, aid, "Not Verified", [], "", [], [], [], [], [], [], False)
    if not aid:
        out.gap = "no id"
        return out
    key = ac_key(aid)
    excl = (excl_by_key or {}).get(key, "")
    out.excluded_reason = excl
    covering = [c for c in s.cases + s.prior if key in case_acs(c)]
    out.cases = [str(c["id"]) for c in covering]
    if not testing.started:
        out.gap = "excluded" if excl and not covering else "not run yet" if covering else "no case yet"
        return out
    if not covering:
        out.gap = "excluded" if excl else "no case"
        return out
    now = [c for c in covering if not c.get("prior")]
    linked = [b for b in bugs if bug_cases(b, covering)]
    failed, serious = [c for c in now if c.get("status") == "FAIL"], [b for b in linked if is_serious(b)]
    if failed or serious:
        out.status, out.failed, out.bugs = "Not Met", [str(c["id"]) for c in failed], serious
        return out
    plain = lambda q: " ".join(q.question["text"].upper().split()) if q.question else ""
    entries = testing.asked
    if asked_cases := [c for c in now if c.get("status") == "QUESTION"]:
        out.status, out.asked = "Requires Clarification", [str(c["id"]) for c in asked_cases]
        out.questions = list(dict.fromkeys(q for c in asked_cases if (q := asked_by(c, entries))))
        return out
    blocking = [
        q for q in s.blocking if key in re.findall(r"AC-?\d+", plain(q)) or not re.search(r"\bAC-?\d+", plain(q))
    ]
    if blocking:
        out.status, out.questions = "Requires Clarification", list(dict.fromkeys(q.id for q in blocking))
        return out
    if not any(c.get("status") == "PASS" for c in covering):
        out.stuck = [(str(c["id"]), str(c.get("status") or "NOT_RUN")) for c in covering]
        return out
    out.prior = [str(c["id"]) for c in covering if c.get("prior")]
    out.stuck = [(str(c["id"]), str(c["status"])) for c in now if c.get("status") in ("BLOCKED", "NOT_RUN")]
    out.drift, out.bugs = bool(s.drift), linked
    out.status = "Partially Met" if out.prior or out.stuck or out.drift or out.bugs or out.excluded_reason else "Met"
    return out


def tested_runs(key: str, cases: list[JsonObj], runs: Sequence[tuple[str, JsonObj]]) -> list[tuple[str, JsonObj]]:
    """The run files that tested ticket `key`: they report one of its cases of this folder's runs."""
    ids = {c["id"] for c in cases if owns(key, c) and not c.get("prior")}
    return [(name, r) for name, r in runs if any(str(x.get("id")) in ids for x in entries(r, "cases"))]


def _locations_of(key: str, testing: Testing, cases: list[JsonObj]) -> list[Location]:
    """The affected locations a ticket's results show: beside other tickets, those whose first named case is its (one
    no plan ticket's case names is the first ticket's)."""
    if testing.impact is None:
        return []
    keys = list(testing.known)
    if len(keys) < 2:
        return list(testing.impact.locations)
    by_id = {str(c["id"]): c for c in cases}
    owner = lambda i: [k for k in keys if owns(k, by_id[i])] if i in by_id else []  # a shared case: each of its tickets
    pick = lambda x: next((o for i in x.named if (o := owner(i))), keys[:1])
    return [x for x in testing.impact.locations if key in pick(x)]


@core.record
class TicketVerdict:
    """One ticket's results, decided once: REPORT.md, its Jira comment, the handoff, the run index, history and the
    inbox's Last QA only print them (rules: docs/GUIDE.md, "Reading REPORT.md")."""

    v: Verdict  # FAIL, BLOCKED, PASS WITH NOTES, PASS, or NOT STARTED
    why: str  # the verdict's reason
    qa_status: str  # its QA Status (GLOSSARY), REPORT.md's and the Jira comment's: PASSED, FAILED or BLOCKED
    passed: int  # its cases that passed, the passes kept from an earlier build included
    total: int  # its cases, the passes kept from an earlier build included
    questions: list[Question]  # every question it counts for, as REPORT.md's Questions orders them
    blocked: list[Reason]  # why it is BLOCKED, or what else is unverified beside a FAIL (blocked_reasons; [] otherwise)
    bugs: list[JsonObj]  # its bugs, as its verdict counts them (a pass kept from an earlier build keeps its page's)
    prior: list[JsonObj]  # its passes kept from an earlier build, not re-run here (kept())
    acs: list[AcResult]  # each of its ACs, once, in the plan's order (one written as text too)
    caveats: list[Reason]  # what its result does not establish (CAVEATS)
    locations: list[Location]  # the affected locations its results show (the impact map's)
    gaps: list[str]  # the open discovery gaps of the plan's dependency trace: every ticket's
    drift: Reason | None  # its requirements changed after the plan (drift_of); None when not
    runs: list[str]  # the run files that tested it (tested_runs)
    builds: list[str]  # the builds of those runs, else of every run, else of its passes kept from an earlier build
    acs_tested: int = 0  # ticket ACs cleanly exercised (PASS/FAIL, no BLOCKED/NOT_RUN, not excluded/omitted)
    acs_total: int = 0  # unique ticket ACs across plan.acs union source_ac_ids / out_of_scope / excluded impact


def kept(c: JsonObj) -> JsonObj:
    """A pass kept from an earlier build as the reports show it: a PASS, its id as text."""
    return {**c, "id": str(c.get("id") or "?"), "status": "PASS", "prior": True}


def _gaps(testing: Testing) -> list[str]:
    """The open discovery gaps of a judged read (the saved walk's among them); [] for the verdicts alone."""
    return list(testing.impact.discovery_gaps) if testing.judged and testing.impact is not None else []


def _ticket_excluded(ticket: JsonObj, cases: list[JsonObj], testing: Testing) -> list[tuple[str, str, str, bool]]:
    """excluded_acs() for one ticket, over the affected locations its results show (_locations_of)."""
    return excluded_acs(ticket, _locations_of(ticket["key"], testing, cases))


def _ticket_scope(ticket: str | JsonObj, cases: list[JsonObj], bugs: list[JsonObj], testing: Testing) -> Scope:
    """What one ticket's caveats are read from: its own cases, passes, bugs, the runs that tested it and their builds
    (else every run's, else its kept passes'), its open blocking questions, its ACs no case covers, and its excluded
    or omitted ACs."""
    t = ticket if isinstance(ticket, dict) else {"key": ticket}
    key = t["key"]
    mine = [c for c in cases if owns(key, c) and not c.get("prior")]  # a prior pass is in prior_passed
    prior = [c for c in testing.prior_passed if owns(key, c)]
    ran = tested_runs(key, cases, testing.runs)
    excl = _ticket_excluded(t, cases, testing) if testing.planned else []
    return Scope(
        cases=mine,
        prior=list(map(kept, prior)),
        bugs=_ticket_bugs(key, cases, bugs, testing.known),
        runs=ran,
        builds=sorted({core.norm_build(r.get("build")) for _, r in ran})
        or sorted({core.norm_build(r.get("build")) for _, r in testing.runs})
        or sorted({core.norm_build(c.get("build")) for c in prior}),
        blocking=[_entry_of(testing.asked, q) for q in open_blocking(key, testing)],
        uncovered=[
            " ".join(ac_id(a).split()) for a in uncovered_acs(t, mine + prior, _locations_of(key, testing, cases))
        ]
        if testing.planned
        else [],
        drift=[key] if drift_of(t) else [],
        unexplained=[str(q.case["id"]) for q in testing.asked if q.case is not None and key in q.tickets],
        excluded=tuple((disp, why) for disp, _, why, _ in excl),
    )


def _acs_tested_count(acs: list[JsonObj], covering_cases: list[JsonObj], excl_keys: set[str], started: bool) -> int:
    """Count of ticket ACs cleanly exercised: >=1 executed PASS/FAIL case, no BLOCKED/NOT_RUN covering case, and not
    excluded, out_of_scope, or impact-excluded."""
    if not started:
        return 0
    tested = 0
    for ac in acs:
        aid = ac_id(ac)
        if not aid or ac_key(aid) in excl_keys:
            continue
        k = ac_key(aid)
        cov = [c for c in covering_cases if k in case_acs(c)]
        if (
            cov
            and any(c.get("status") in ("PASS", "FAIL") for c in cov)
            and not any(c.get("status") in ("BLOCKED", "NOT_RUN") for c in cov)
        ):
            tested += 1
    return tested


def ticket_verdict(ticket: JsonObj, cases: list[JsonObj], bugs: list[JsonObj], testing: Testing) -> TicketVerdict:
    """One ticket's TicketVerdict: verdict() and what follows from it. Its QA Status: FAIL is FAILED; PASS WITH NOTES
    is BLOCKED while a requirement is unverified (an open blocking question, an inconclusive case, an AC with no case
    or no id, an excluded or omitted AC, an out-of-scope or impact exclusion naming an AC, changed requirements, a
    case of no plan ticket that did not pass: unowned), else PASSED with its notes; BLOCKED, and NOT STARTED, are
    BLOCKED."""
    key = ticket["key"]
    scope = _ticket_scope(ticket, cases, bugs, testing)
    reasons = _reasons(scope, testing)
    v, why = verdict(ticket, cases, bugs, testing, reasons)
    mine, prior, blocking, its_bugs = scope.cases, scope.prior, scope.blocking, scope.bugs
    unsure = bool(blocking) or any(c.get("status") == "QUESTION" for c in mine)
    acs = ticket_acs(ticket)
    excl_list = _ticket_excluded(ticket, cases, testing)
    excl_by_key = {k: reason for _, k, reason, _ in excl_list}
    unverified = (
        unsure
        or bool(scope.uncovered)
        or bool(scope.excluded)
        or bool(scope.drift)
        or not all(map(ac_id, acs))
        or bool(unowned(cases, testing.known))  # a case no ticket owns did not pass: it may be any ticket's failure
    )
    passed = v == "PASS" or (v == "PASS WITH NOTES" and not unverified)
    qa_status = "FAILED" if v == "FAIL" else "PASSED" if passed else "BLOCKED"
    ac_results: list[AcResult] = []
    if testing.judged:
        ac_results = [_ac_result(ac, scope, bugs, testing, excl_by_key) for ac in acs]
        for disp, _, reason, omitted in excl_list:
            if omitted:
                ac_results.append(
                    AcResult(
                        {"id": disp, "text": ""},
                        disp,
                        "Not Verified",
                        [],
                        "omitted",
                        [],
                        [],
                        [],
                        [],
                        [],
                        [],
                        False,
                        excluded_reason=reason,
                        omitted=True,
                    )
                )
    acs_total = len(acs) + sum(1 for _, _, _, omitted in excl_list if omitted)
    acs_tested = _acs_tested_count(acs, mine + prior, set(excl_by_key), testing.started)
    return TicketVerdict(
        v=v,
        why=why,
        qa_status=qa_status,
        passed=sum(c.get("status") == "PASS" for c in mine) + len(prior),
        total=len(mine) + len(prior),
        questions=[q for q in testing.asked if key in q.tickets],
        blocked=blocked_reasons(key, cases, testing) if v in ("BLOCKED", "FAIL") else [],
        bugs=its_bugs,
        prior=prior,
        acs=ac_results,
        caveats=[r for r in reasons if r.kind in CAVEATS],
        locations=_locations_of(key, testing, cases),
        gaps=_gaps(testing),
        drift=drift_of(ticket),
        runs=[name for name, _ in scope.runs],
        builds=scope.builds,
        acs_tested=acs_tested,
        acs_total=acs_total,
    )


@core.record
class FolderResults:
    """A run folder's results, worked out once from load_run's read of it: REPORT.md, the Jira comments, the handoff,
    the run index, history and the inbox's Last QA only print them, so they can't disagree."""

    kind: str  # the plan's kind (plan_file.kind); with no plan, the first run's mode, else explore
    cases: list[JsonObj]  # its cases, merged: a pass kept from an earlier build is marked `prior`
    prior: list[JsonObj]  # the passes kept from an earlier build, not re-run here (kept())
    bugs: list[JsonObj]  # its bugs, merged
    owners: list[list[str]]  # per bug, the tickets it counts for (bug_owners)
    warnings: list[str]  # load_run's, and what merging the run files found
    tickets: dict[str, TicketVerdict]  # every plan ticket's; NOT STARTED in an analysis or a plan, which ran nothing
    lost: str  # the key of a ticket folder whose plan.json can't be read: that ticket is BLOCKED (unread_plan_key)
    questions: list[Question]  # every question entry (question_entries)
    impact: ImpactMap  # the impact map, with results once something ran; without the saved walk when not judged
    reasons: list[Reason]  # what leaves the whole folder's result unsure, its caveats among them (_reasons)


def folder_results(
    run_dir: str | Path, d: FolderRead, checks: Checks | None = None, judged: bool = True
) -> FolderResults:
    """The FolderResults of the run folder `run_dir`, `d` its load_run (not changed); `checks`: what the report's own
    reads found (its signals, its audit), else none. Every verdict and QA Status is the same whatever `judged` says
    (ADR 0010): the affected locations, which cap a verdict, come from the plan and the merged cases alone. `judged`
    False, for a caller that reads only the verdicts, outcomes, cases and bugs (the inbox, the run index, dup-check,
    bug-context, bug-stage): it reads nothing beyond `d` (no saved walk, evidence listing or rules), and works out no
    question entry, AC status, discovery gap or folder reason."""
    plan, runs = d.plan, d.runs
    kind = (
        plan_file.kind(plan, bool(runs or d.unread))
        if plan
        else str((runs[0][1].get("mode") if runs else "") or "explore")
    )
    warnings = list(d.warnings)
    cases, bugs = merged_cases(plan, runs, warnings), run_bugs(runs, warnings)
    ran = kind not in ("analysis", "plan")
    unread = d.unread if ran else ()
    at = run_dir if judged else None  # the folder a judged read reads beyond `d`: its saved walk, evidence, rules
    impact = impact_map.read(plan, cases if ran and (runs or unread) else None, at)
    testing = testing_of(plan, runs if ran else (), cases, unread, at, checks, impact)
    plan_ts = plan_file.tickets(plan)
    tickets = {t["key"]: ticket_verdict(t, cases, bugs, testing) for t in plan_ts}
    return FolderResults(
        kind=kind,
        cases=cases,
        prior=list(map(kept, prior_passed(cases))),
        bugs=bugs,
        owners=bug_owners(bugs, cases, list(tickets)),
        warnings=warnings,
        tickets=tickets,
        lost=unread_plan_key(run_dir, d),
        questions=list(testing.asked),
        impact=impact,
        reasons=_reasons(_folder_scope(plan_ts, cases, bugs, testing), testing) if judged else [],
    )


def ticket_state(fr: FolderResults, key: str) -> str:
    """Ticket `key`'s state in the run folder `fr` was worked out from, as a word: `analysis` or `plan` while the folder
    ran nothing, else its Verdict (BLOCKED for the ticket whose plan.json can't be read, `fr.lost`). The run index and
    the inbox's Last QA print it, each adding the icon (VERDICT_ICON) where it prints one; the inbox's Next line
    compares the words."""
    if key == fr.lost:
        return "BLOCKED"
    return fr.kind if fr.kind in ("analysis", "plan") else fr.tickets[key].v


def _folder_scope(plan_ts: list[JsonObj], cases: list[JsonObj], bugs: list[JsonObj], testing: Testing) -> Scope:
    """What the folder's reasons are read from: every case, pass, bug and run, the open blocking questions of every
    ticket (of an exploration, every open blocking one), every AC no case covers."""
    entries, multi = testing.asked, len(plan_ts) > 1
    blocking = (
        [_entry_of(entries, q) for t in plan_ts for q in open_blocking(t["key"], testing)]
        if plan_ts
        else [q for q in entries if q.question and not q.question["resolved"] and q.rank == 0]
    )
    return Scope(
        cases=[c for c in cases if not c.get("prior")],
        prior=list(map(kept, prior_passed(cases))),
        bugs=bugs,
        runs=list(testing.runs),
        builds=[str(r.get("build") or "") for _, r in testing.runs],
        blocking=blocking,
        uncovered=[
            ac_label(t, a, multi)
            for t in plan_ts
            for a in uncovered_acs(t, [c for c in cases if owns(t["key"], c)], _locations_of(t["key"], testing, cases))
        ]
        if testing.planned
        else [],
        drift=[t["key"] for t in plan_ts if drift_of(t)],
        unexplained=[str(q.case["id"]) for q in entries if q.case is not None],
        excluded=tuple(
            ((f"{t['key']} / " if multi else "") + disp, why)
            for t in plan_ts
            for disp, _, why, _ in (_ticket_excluded(t, cases, testing) if testing.planned else [])
        ),
    )


def testing_of(
    plan: JsonObj,
    runs: Sequence[tuple[str, JsonObj]],
    cases: list[JsonObj],
    unread: Sequence[str] = (),
    run_dir: str | Path | None = None,
    checks: Checks | None = None,
    impact: ImpactMap | None = None,
) -> Testing:
    """What folder_results tells each ticket's verdict of the plan and the run files beyond its own cases and bugs
    (Testing): `checks` and `impact` as folder_results gives them; `run_dir` for a judged read (its evidence images,
    read once; the question entries worked out), None for the verdicts alone."""
    keys = [t["key"] for t in plan_file.tickets(plan)]
    items = question_items(plan, "test plan")
    said = [q for name, r in runs for q in question_items(r, str(r.get("target") or name))]
    own = [c for c in cases if not c.get("prior")]
    judged = run_dir is not None
    return Testing(
        started=bool(runs or unread),
        known=keys,
        runs=runs,
        prior_passed=prior_passed(cases),  # verdict() takes each ticket's own from them
        questions=items,
        unread=unread,
        asked=question_entries(items + said, own, keys, runs) if judged else (),  # the verdicts alone: none
        impact=impact,
        checks=checks,
        no_evidence=frozenset(evidence_gaps(own, run_dir, checks.evidence if checks else None)),
        planned=plan_file.kind(plan) != "analysis",
        judged=judged,
    )


def prior_passed(cases):
    """The merged `cases` marked `prior`: passes carry_prior kept from an earlier build in this folder, not re-run
    here."""
    return [c for c in cases if c.get("prior")]


def stored_hash(b):
    """The hash memory keeps the bug under: a re-sighting (a regression's draft) the hash it names, else one from its
    route and symptom (as ingest: a blank symptom falls back to the title)."""
    return core.given_hash(b.get("hash")) or core.bug_hash(
        core.norm_route(b.get("route")),
        core.cap(scrub.redact(core.as_text(b.get("symptom")))) or core.cap(scrub.redact(core.as_text(b.get("title")))),
    )


def set_aside_evidence(run_dir: str | Path, case_ids: list[str], all_ids: Iterable[str] | None = None) -> None:
    """dispatch's, for the cases it gives: each one's images in evidence/ (<cid>.png, <cid>-<slug>.png in any letter
    case, owned by a given case and not a longer sibling id: run_folder.image_owner)
    moved into the data folder's prior-evidence/ (run_folder.prior_evidence), over an older attempt's there: the
    report and the stop check find a case's images by name, and an earlier attempt's are no evidence of this one. A
    case held back is not given, so its images stay. A link in the place of prior-evidence/ or the data folder, or a
    file in the place of prior-evidence/, is never followed or written over: the images stay where they are (found by
    audit: a linked prior-evidence/ took a case's image out of the run folder, over a file outside it)."""
    ev, aside = run_folder.evidence_dir(run_dir), run_folder.prior_evidence(run_dir)
    given = [c for c in case_ids if c]
    if not given or not ev.is_dir() or ev.is_symlink() or not _aside_safe(run_dir, aside):
        return
    given_low = {c.lower() for c in given}
    all_owners = tuple(dict.fromkeys([*given, *(all_ids if all_ids is not None else _plan_case_ids(run_dir))]))
    owned = lambda name: (o := run_folder.image_owner(name, all_owners)) is not None and o.lower() in given_low
    found = [p for p in ev.iterdir() if owned(p.name)]
    lent = {p.name for p in found if _lent(p, aside)}  # carry_prior put them back: that result is still the one kept
    if aside.is_dir():  # an older attempt's images of a result no longer kept
        for q in aside.iterdir():
            if q.name not in lent and owned(q.name):
                q.unlink(missing_ok=True)
    if found:
        aside.mkdir(exist_ok=True)
    for p in found:
        if p.name in lent:
            p.unlink()  # its copy aside is the same file, or the same image copied
        else:
            os.replace(p, aside / p.name)


def _aside_safe(run_dir: str | Path, aside: Path) -> bool:
    """Whether prior-evidence/ may be read and written: neither it nor the data folder is a link, and it is a folder
    or not there yet."""
    return (
        not run_folder.data(run_dir).is_symlink() and not aside.is_symlink() and (aside.is_dir() or not aside.exists())
    )


def _lent(p: Path, aside: Path) -> bool:
    """Whether evidence image `p` is the very image kept aside under its name, put back by carry_prior (_lend): the
    same file, or, on a disk with no hard links, its copy (the same size, time and bytes; a new image has its own
    time)."""
    q = aside / p.name
    with contextlib.suppress(OSError):
        if os.path.samefile(p, q):
            return True
        if p.is_symlink() or q.is_symlink():
            return False
        a, b = p.stat(), q.stat()
        return a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns and p.read_bytes() == q.read_bytes()
    return False


def _lend(q: Path, p: Path) -> None:
    """Evidence image `p` as image `q` kept aside, which stays there for the next dispatch: linked, else (a disk with
    no hard links) copied with its time, so _lent knows it (found by audit: with no link, the kept result's only image
    stayed aside, and the next dispatch giving the case removed it). Nothing is written over a file at `p`, no link is
    followed, and a copy that fails leaves nothing; best effort."""
    try:
        os.link(q, p)
        return
    except FileExistsError:
        return
    except OSError:
        pass
    import shutil  # only a disk with no hard links needs it

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        src = os.open(q, os.O_RDONLY | nofollow)
    except OSError:
        return
    with os.fdopen(src, "rb") as image:
        try:
            dst = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
        except OSError:
            return  # one there now: this attempt's
        try:
            with os.fdopen(dst, "wb") as out:
                shutil.copyfileobj(image, out)
        except OSError:
            p.unlink(missing_ok=True)  # a part of an image is no image
            return
    with contextlib.suppress(OSError):
        shutil.copystat(q, p, follow_symlinks=False)


def _put_back(run_dir: str | Path, kept: set[str], ran: set[str]) -> None:
    """carry_prior's images of the cases given again (set_aside_evidence moved them aside): a case whose earlier result
    it keeps gets that attempt's images back from prior-evidence/ (_lend: linked or copied, the image there stays for
    the next dispatch), each under a name this attempt left free; a case run again since gives back any it got, so
    only this attempt's images show. The stop hook merges while its explorer may go on: a case it runs after is a case
    run again."""
    ev, aside = run_folder.evidence_dir(run_dir), run_folder.prior_evidence(run_dir)
    if not (kept or ran) or not aside.is_dir() or not _aside_safe(run_dir, aside) or not ev.is_dir() or ev.is_symlink():
        return
    all_owners = tuple(dict.fromkeys([*kept, *ran, *_plan_case_ids(run_dir)]))
    kept_low, ran_low = {c.lower() for c in kept}, {c.lower() for c in ran}
    for q in aside.iterdir():
        p = ev / q.name
        owner = (run_folder.image_owner(q.name, all_owners) or "").lower()
        if owner in kept_low and not p.exists() and not p.is_symlink():
            _lend(q, p)
        elif owner in ran_low and _lent(p, aside):
            p.unlink()


def carry_prior(run_dir: str | Path, slug: str, keep: bool = False) -> None:
    """Merge the page's prior copy (run_folder.prior: the earlier run file, the date it was written and the case ids
    given since, saved by dispatch) into its run file: an explorer dispatched again writes only what it ran, and a rewrite must not lose
    what the earlier attempt found. A given case takes its new result unless that is NOT_RUN, or BLOCKED over an
    earlier FAIL or QUESTION (that entry stays, with its bug and its images); any other case keeps its
    earlier result (even one the explorer copied), stamped with the `build` and `ran` it came from. Except a PASS of an
    attempt that ended BLOCKED, which is not trusted: a case given again and not run has what the new file says of it
    (NOT_RUN), or no result. And a PASS from another known build than the new file's gives way to its BLOCKED, or to
    the NOT_RUN of a case given again (one held back is not re-run here). A FAIL the new file reports for a case not
    given replaces any earlier result but a FAIL: a failure seen is never lost. An earlier bug the new file doesn't list (by
    BUG-n, else hash) stays when a case names it (one not given and run again, by its earlier entry), or when no case
    ever named it and the build is the same (a continuation): a bug whose cases ran again and no longer name it is not
    carried. Questions and `changes` are joined by text, and each earlier change keeps in
    `change_approvals` what its attempt's brief approved (dispatch saved it: `may_change` is asked anew at every run);
    everything else is the new file's. Idempotent and best effort: it never raises. An unreadable run file is left as
    it is, with its copy; a merge that fails is logged (`hook_error`, hook `carry_prior`) and its copy stays for the
    next report or dispatch to merge. The copy is removed unless `keep` (the stop hook: a bounced explorer may write
    its file again). The read, merge and write are one step under the run file's lock, at dispatch,
    in the stop hook, in finish and in the report alike. The run file put back keeps the earlier attempt's run id: it
    is no record of this attempt (run_folder.attempt). Untouched, it keeps its time too: the builds and dates go by it.
    A given case's earlier result kept comes with its earlier images (_put_back)."""
    try:
        if not run_folder.prior(run_dir, slug).exists():
            return
        with run_folder.locked(run_dir, slug):
            _merge_prior(run_dir, slug, keep)
    except Exception as e:  # noqa: BLE001 - each caller goes on: the copy stays and the next merge tries again
        from . import plugin_log  # only a failure needs it

        fields = {"hook": "carry_prior", "run": Path(run_dir).name, "slug": slug}
        plugin_log.append_event(
            run_dir, "hook_error", {**fields, "error_type": type(e).__name__, "detail": str(e)},
            create=False,
        )  # fmt: skip


def _merge_prior(run_dir: str | Path, slug: str, keep: bool) -> None:
    """carry_prior's step, under the lock."""
    pf, rf = run_folder.prior(run_dir, slug), run_folder.run_file(run_dir, slug)
    prior, why = run_folder.read(pf)
    if why == "missing":
        return
    old = prior.get("run") if isinstance(prior, dict) else None  # an unreadable copy: nothing in it can be merged
    if isinstance(prior, dict) and isinstance(old, dict):
        new, why = run_folder.read(rf)
        if why == "missing":
            new = old  # the run file is gone: the earlier one is put back
        elif why:
            return  # the explorer's file can't be read: the stop check sends it back; the copy waits
        if not isinstance(new, dict):
            return
        out = dict(new)
        bare = lambda r: {k: v for k, v in r.items() if k != "change_approvals"}  # what an explorer writes
        untouched = bare(new) == bare(old)
        ids = g if isinstance(g := prior.get("given"), list) else []
        given = {str(x) for x in ids if isinstance(x, (str, int))}
        kept = given & {str(c.get("id")) for c in entries(old, "cases")}  # untouched: the earlier file stands
        if not untouched:  # equal: the explorer wrote nothing, and the earlier file stands as it is
            stamp = {"build": core.norm_build(old.get("build"))}
            if isinstance(prior.get("ran"), str):
                stamp["ran"] = prior["ran"]
            news = {str(c.get("id")): c for c in entries(new, "cases")}
            olds = {str(c.get("id")): c for c in entries(old, "cases")}
            # a given case that came back BLOCKED saw nothing of an earlier FAIL or QUESTION: that entry stays, with its
            # build and its bug (found by audit: a page that did not load turned a FAIL with its bug into BLOCKED, #201)
            ran_again = lambda cid: (
                cid in given
                and (now := core.case_status(news[cid].get("status"))) not in (None, "NOT_RUN")
                and not (now == "BLOCKED" and core.case_status(olds.get(cid, {}).get("status")) in ("FAIL", "QUESTION"))
            )
            # an earlier PASS from another build gives way to this one's BLOCKED, or to a given case's NOT_RUN (one held
            # back is not re-run here); an unknown build can't be ordered
            built = lambda c: core.norm_build(c["build"] if isinstance(c.get("build"), str) else old.get("build"))
            skipped = lambda cid: (
                cid in news
                and core.case_status(news[cid].get("status"))
                in (("BLOCKED", "NOT_RUN") if cid in given else ("BLOCKED",))
                and core.case_status(olds[cid].get("status")) == "PASS"
            )
            outran = lambda cid: (
                skipped(cid)
                and core.UNKNOWN not in (built(olds[cid]), core.norm_build(new.get("build")))
                and built(olds[cid]) != core.norm_build(new.get("build"))
            )
            # both builds unknown: nothing says the case ran again, so its PASS stays, marked as not re-run here
            unordered = lambda cid: (
                skipped(cid) and built(olds[cid]) == core.norm_build(new.get("build")) == core.UNKNOWN
            )
            # a PASS of an attempt that ended BLOCKED is not trusted (dispatch gave its cases again): given again and
            # not run, the case has what the new file says of it, or no result
            # shortcut: a case held back by hand (--cases) keeps that PASS, drop it too once a skill holds one back
            redo = {
                cid
                for cid, c in olds.items()
                if first_word(old.get("status")) == "blocked"
                and cid in given
                and not (cid in news and ran_again(cid))
                and core.case_status(c.get("status")) == "PASS"
            }
            # a FAIL reported on a case not given replaces any earlier result but a FAIL (found in audit: the earlier
            # PASS stood, a false PASS); an earlier FAIL stays, with the build it ran on
            failed = lambda cid: (
                core.case_status(news[cid].get("status")) == "FAIL"
                and core.case_status(olds[cid].get("status")) != "FAIL"
            )
            renewed = lambda cid: cid in news and (ran_again(cid) or cid in redo or outran(cid) or failed(cid))

            def _renewed_case(cid: str) -> JsonObj:
                cur, old_c = news[cid], olds[cid]
                if (
                    core.case_status(cur.get("status")) == "BLOCKED"
                    and core.case_status(old_c.get("status")) == "BLOCKED"
                ):
                    prev = old_c.get("blocked_attempts")
                    prev_n = prev if isinstance(prev, int) and not isinstance(prev, bool) and prev >= 1 else 1
                    return {**cur, "blocked_attempts": prev_n + 1}
                return cur

            cases = [
                _renewed_case(cid) if renewed(cid) else {**stamp, **c, **({"prior": True} if unordered(cid) else {})}
                for cid, c in olds.items()
                if cid in news or cid not in redo
            ]
            kept = {cid for cid in olds if cid in given and not renewed(cid) and (cid in news or cid not in redo)}
            cases += [c for c in entries(new, "cases") if str(c.get("id")) not in olds]
            if olds:
                out["cases"] = cases
            # the earlier entry of a case not given and run again still names its bug, even one a newer build replaced
            unrun = [c for cid, c in olds.items() if not (cid in news and ran_again(cid))]
            hash_of = lambda b: bug_refs({"hash": b.get("hash")})
            listed = {run_folder.bug_id(b) for b in entries(new, "bugs")} - {""}
            hashes = set().union(*map(hash_of, entries(new, "bugs")))
            named = lambda b, cs: bool(bug_cases({**b, "id": run_folder.bug_id(b)}, cs))
            same_build = core.norm_build(new.get("build")) == core.norm_build(old.get("build"))
            carried = [
                b
                for b in entries(old, "bugs")
                if run_folder.bug_id(b) not in listed
                and not hash_of(b) & hashes
                and (named(b, [*cases, *unrun]) or (same_build and not named(b, olds.values())))
            ]
            # the explorer names an earlier bug it sees again by its memory hash, under the title the card gave it:
            # that entry and the carried draft are one bug
            title = lambda b: " ".join(core.as_text(b.get("title")).split())
            again = {
                title(b): b for b in entries(new, "bugs") if core.given_hash(b.get("hash")) and not run_folder.bug_id(b)
            }
            same = {title(b) for b in carried if not core.given_hash(b.get("hash"))} & set(again)
            # a bug only carried (not seen again) keeps the run id that saw it: ingest counts no new sighting; one seen
            # again is this attempt's, even when an earlier carry gave it an older attempt's run id
            rid = {"run_id": old["run_id"]} if isinstance(old.get("run_id"), str) and old["run_id"] else {}
            seen_again = lambda b: {**{k: v for k, v in b.items() if k != "run_id"}, "hash": again[title(b)]["hash"]}
            carried = [seen_again(b) if title(b) in same else {**rid, **b} for b in carried]
            if carried:
                out["bugs"] = [b for b in entries(new, "bugs") if again.get(title(b)) is not b or title(b) not in same]
                out["bugs"] += carried
            text = lambda q: str(q.get("text") if isinstance(q, dict) else q)
            for key in ("questions", "changes"):  # a record the earlier attempt created is still in the app
                qs = lambda r: r[key] if isinstance(r.get(key), list) else []  # noqa: B023 - called in this pass
                asked = set(map(text, qs(new)))
                if more := [q for q in qs(old) if text(q) not in asked]:
                    out[key] = qs(new) + more
        # each earlier change keeps what its attempt was approved to change: the brief is asked anew at every run; also
        # when the explorer wrote nothing (found by audit: the copy went with the report, and the newest brief judged)
        under = lambda r: r["change_approvals"] if isinstance(r.get("change_approvals"), dict) else {}
        earlier = old["changes"] if isinstance(old.get("changes"), list) else []
        made = {str(q): under(old).get(str(q), prior.get("may_change")) for q in earlier}
        if made := {q: v for q, v in made.items() if isinstance(v, list)}:
            out["change_approvals"] = {**under(new), **made}
        if out != new or not rf.exists():
            run_folder.save(run_dir, slug, out, keep_time=untouched)  # still the earlier attempt's file: its time stays
        _put_back(run_dir, kept, given - kept)
    if not keep:
        pf.unlink(missing_ok=True)


LEAD_RANK = {"HIGH": 0, "MEDIUM": 1}


def leads(runs, skip=()):
    """Follow-up leads the explorers left (`leads` in their run files), one per route and target, HIGH first; routes in
    `skip` (already explored) left out."""
    seen, out = set(), []
    for _, r in runs:
        for lead in entries(r, "leads"):
            route = core.norm_route(lead.get("route"))
            key = (route, core.norm(lead.get("target")))
            if route and route not in skip and key not in seen:
                seen.add(key)
                out.append({**lead, "route": route, "priority": str(lead.get("priority") or "MEDIUM").strip().upper()})
    return sorted(out, key=lambda x: LEAD_RANK.get(x["priority"], 2))


def read_text(path):
    try:
        # not a vulnerability (S2083): callers pass fixed names inside the run folder; bug ids are validated BUG-n
        return Path(path).read_text(encoding="utf-8", errors="replace")  # NOSONAR
    except OSError:
        return ""


# ---------- questions: plan, runs and QUESTION cases, merged; a string is open, {"text","status","answer"} as written ----
def _said(x, key):
    """A question's optional text field on one line ('' when missing or not text)."""
    v = x.get(key)
    return " ".join(v.split()) if isinstance(v, str) else ""


def question_items(obj, label):
    """The questions of a plan or run file: text, resolved, answer, where it was asked, its ticket, and what the team
    works on meanwhile (`assumption`), what the answer changed (`resolution_impact`) and the one tenant it holds for
    (`scope`), each optional."""
    out = []
    raw = obj.get("questions") if isinstance(obj, dict) else None
    raw = [raw] if isinstance(raw, str) and raw.strip() else raw  # one question written as text, not as a list
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, dict):
            text, status, ans, tk = (
                str(x.get("text") or ""),
                x.get("status"),
                str(x.get("answer") or ""),
                x.get("ticket"),
            )
            more = {
                "assumption": _said(x, "assumption"),
                "resolution_impact": _said(x, "resolution_impact"),
                "scope": _said(x, "scope"),  # the one tenant its answer holds for (ADR 0016)
            }
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):
            text, status, ans, tk = str(x), None, "", None
            more = {"assumption": "", "resolution_impact": "", "scope": ""}
        else:
            continue
        text = " ".join(text.split())
        if text:
            out.append(
                {
                    "text": text,
                    "resolved": str(status or "").lower() == "resolved",
                    "answer": " ".join(ans.split()),
                    "where": label,
                    "ticket": tk,
                    **more,
                }
            )
    return out


QUESTION_TAG = re.compile(r"\s*(?:(q\d+)\b[\s:.)–-]*)?(?:\[(?:blocking|high|low)\][\s:.–-]*)?", re.I)


def _question_key(text):
    """(A question's own id, 'q1' or '', and what it asks without its id, its priority tag and its punctuation.)"""
    m = QUESTION_TAG.match(text)
    said = text[m.end() :] if m else text
    return (m.group(1) or "").lower() if m else "", " ".join(re.sub(r"[^\w\s]", " ", said.lower()).split())


def merge_questions(items):
    """Equal text (case, spaces, punctuation and a leading `Q1 [BLOCKING]` ignored) becomes one entry listing every
    place it came from, and so does a restatement that names the question it is ("see Q1": found live, What to do listed
    a plan question and the explorer's words for it as two). A question with an id of its own is that question: one
    that only mentions another's id stays. The first wording is kept (the plan's comes first). Open wins over resolved
    where the text is equal; an answered restatement of an open question stays apart, so its answer is still read."""
    merged, by_text, index, by_id = [], {}, {}, {}
    for q in items:
        (qid, k), state = _question_key(q["text"]), q["resolved"]
        m = by_text.get(q["text"].lower()) or index.get((k, state))
        if m is None and not qid:
            named = re.findall(r"\bq\d+\b", q["text"].lower())
            m = next((by_id[i, state] for i in named if (i, state) in by_id), None)
        if m is None:
            m = {"text": q["text"], "resolved": state, "answer": q["answer"], "where": [], "ticket": q.get("ticket")}
            m.update(assumption=q.get("assumption", ""), resolution_impact=q.get("resolution_impact", ""))
            merged.append(m)
            index[k, state] = m
            if qid:
                by_id.setdefault((qid, state), m)
        by_text.setdefault(q["text"].lower(), m)
        m["resolved"] = m["resolved"] and q["resolved"]
        m["answer"] = m["answer"] or q["answer"]
        m["ticket"] = m["ticket"] or q.get("ticket")
        m["assumption"] = m["assumption"] or q.get("assumption", "")
        m["resolution_impact"] = m["resolution_impact"] or q.get("resolution_impact", "")
        if q["where"] and q["where"] not in m["where"]:
            m["where"].append(q["where"])
    return merged


def question_of(q, key, keys):
    """Whether a plan question is ticket `key`'s: its `ticket` names it, or names none of the plan's tickets (`keys`:
    untagged, or a key outside the plan). The verdict and the Jira comment read it alike (docs/GUIDE.md, PASS WITH NOTES)."""
    owner = str(q.get("ticket") or "").strip().upper()
    return owner == str(key).strip().upper() or owner not in {str(k).strip().upper() for k in keys}


def asked(c, open_qs):
    """Whether an open question is this QUESTION case's own in words: it names the case, or one says what the other
    says. A case naming a question by id ("see Q1") is question_entries' `named_by`: which Q1 it means depends on the
    run that reported it (#213).
    Found live: What to do listed one question twice, by its text and by its case."""
    flat = lambda x: " ".join(re.sub(r"[^\w\s]", " ", core.as_text(x).lower()).split())
    said = [t for t in (flat(c.get("notes")), flat(c.get("actual"))) if len(t) >= 12]
    for q in open_qs:
        text = flat(q["text"])
        if re.search(rf"\b{re.escape(flat(c['id']))}\b", text) or any(
            t in text or text in t for t in said if len(text) >= 12
        ):
            return True
    return False


def question_rank(q):
    return 0 if "[BLOCKING]" in q["text"].upper() else 1 if "[HIGH]" in q["text"].upper() else 2
