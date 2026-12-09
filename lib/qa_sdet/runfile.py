"""`qa-mem case`, `qa-mem record` and `qa-mem finish`: the explorer's run file (run_folder.run_file), which the
tool writes and the explorer never does (the guard denies it that Write). `case` records one given case's result as it
ends, `record` merges a JSON fragment of what else the run found, `finish` saves the browser's signals, prints what
the run still owes (audit.owed: what needs judgement, the stop check) and closes the run. The first call starts the
file from the brief, INCOMPLETE (found live: a hand-written run file was half an explorer's finish window).
Each call reads and writes the file under its lock (run_folder.locked): calls sent together run in parallel."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import audit, bug_draft, core, evidence, locators, plan_file, results, run_folder
from .run_folder import KEYS, LISTS, OWNED, PAGE_LISTS, RECORD_KEYS, TEXTS

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable

    from .brief_format import BriefHead
    from .contracts import JsonObj

CASE_SAID = ("PASS", "FAIL", "BLOCKED", "QUESTION", "NOT_RUN")  # NOT_RUN: the run ended before it (note: why)
SEEN = ("PASS", "FAIL")  # their note is `actual`, what was seen; the others' is `notes`, which step and why
# a bug's values, in any case (stored upper-case): the verdict counts a CONFIRMED CRITICAL or HIGH one (results.is_serious).
# Checked here, not in run_folder.check_run, so a run file written before the check is still ingested, never parked.
BUG_VALUES = {"severity": ("CRITICAL", "HIGH", "MEDIUM", "LOW"), "classification": ("CONFIRMED", "SUSPECTED")}


def _same_bug(a: JsonObj, b: JsonObj) -> bool:
    """One bug: they share its BUG id, its hash or its route and title, and name no two different ids or hashes. A bug
    first recorded by route and title, then with its draft_path or hash, stays one entry (found in review: it was
    added again, and the copy without a draft could not be cleared)."""
    ids = [
        (run_folder.bug_id(a), run_folder.bug_id(b)),
        (core.given_hash(a.get("hash")), core.given_hash(b.get("hash"))),
    ]
    if any(x and y and x != y for x, y in ids):
        return False
    return any(x and x == y for x, y in ids) or (
        bool(run_folder.route_title(a)[1]) and run_folder.route_title(a) == run_folder.route_title(b)
    )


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
    blocked_by: str = ""  # a BLOCKED case's reason, one of core.BLOCK_REASONS (GLOSSARY, Block reason); '' otherwise
    checks: tuple[str, ...] = ()  # concise recorded execution bullets (setup, controls, inputs, save/reload/cleanup)
    assumption: str = ""  # optional Q<n> when judged against an open plan question's assumption (ADR 0010)


# ---------- the file ----------
def _brief(run: Path, slug: str, what: str) -> BriefHead:
    """The brief's head; BadInput without a brief, or for one of another mode (an older version's locators run)."""
    if not run_folder.is_slug(slug):
        raise core.BadInput(f"{what}: --slug is the brief's `slug:` line")
    fields = run_folder.brief_fields(run, slug)
    if not fields.run_id:
        raise core.BadInput(f"{what}: no brief with a run_id at {run_folder.brief(run, slug)} (dispatch writes it)")
    if run_folder.mode(fields.mode) is None:
        raise core.BadInput(
            f"{what}: the brief is of a {fields.mode or '?'} run, a mode qa-sdet no longer has (the locators mode "
            "was removed): `qa-mem locators` lists the page's locators; dispatch the page again with --mode explore to "
            "test it"
        )
    return fields


def load_or_start(run: Path, slug: str, fields: BriefHead) -> JsonObj:
    """This attempt's run file (run_folder.attempt), or a new one from the brief (run_folder.skeleton) when there is
    none, it can't be read, or it is an earlier dispatch's (dispatch saved that one for results.carry_prior). The tool
    writes the brief's run id into every run file: one without it is not adopted, however new."""
    doc = run_folder.attempt(run, slug, fields.run_id)
    if doc is None or doc.get("run_id") != fields.run_id:
        return run_folder.skeleton(fields, core.config(), fields.mode)
    return doc


def _reopen(doc: JsonObj) -> None:
    """A result added after finish closed the run: it is open again until the next finish."""
    if results.first_word(doc.get("status")) == "completed":
        doc["status"] = "INCOMPLETE"


# ---------- qa-mem case ----------
def _plan_owners(run: Path) -> tuple[str, ...]:
    """Case ids listed in the run folder's plan.json (for sibling-aware evidence ownership)."""
    return tuple(
        dict.fromkeys(
            cid for c in plan_file.entries(plan_file.load(run), "cases") if (cid := str(c.get("id") or "").strip())
        )
    )


def _case_image(
    run: Path, cid: str, path: str, bug_id: str = "", what: str = "case", owners: tuple[str, ...] = ()
) -> str:
    """`evidence/<name>` of a case's image: <cid>[-<slug>].png in <run-folder>/evidence/, or, for a FAIL with its BUG-<m>
    (bug_id), that bug's BUG-<m>[-<slug>].png (found live: the explorer gave the bug's image it had just taken); in any
    letter case (run_folder.image_owner, so a sibling id's image cannot be claimed)."""
    ev = run_folder.evidence_dir(run)
    given = Path(path)
    if not given.is_absolute() and given.parts[:1] == (run_folder.EVIDENCE,):
        given = run / given
    p = given.resolve()
    ids = [cid, bug_id] if bug_id else [cid]
    all_owners = tuple(dict.fromkeys([*ids, *owners]))
    owner = run_folder.image_owner(p.name, all_owners)
    if p.parent != ev.resolve() or owner is None or owner.lower() not in {i.lower() for i in ids}:
        named = lambda i: f"{ev / run_folder.image_name(i)} or {ev / run_folder.image_name(i, '<slug>')}"
        bug_too = f", or its bug's {named(bug_id)}" if bug_id else ""
        opt = "--evidence" if what == "case" else "cases.evidence"
        raise core.BadInput(
            f"{what}: {opt} must be {named(cid)}{bug_too} (the report finds case screenshots by the case's id)"
        )
    if given.is_symlink() or p.is_symlink() or not p.is_file() or not p.stat().st_size:
        raise core.BadInput(f"{what}: no image at {p} yet: take it first (references/playwright-cli-tips.md)")
    return run_folder.evidence_rel(p.name)


def _validate_case(
    run: Path, result: CaseResult, what: str = "case", owners: tuple[str, ...] = ()
) -> tuple[JsonObj, dict[str, bool]]:
    """Validate and build one case entry for run-<slug>.json (shared by `qa-mem case` and `qa-mem record`)."""
    cid, status, note, bug = (
        result.case_id.strip(),
        core.case_status(result.status),  # INCONCLUSIVE / NOT EXECUTED too: the words the reports show
        " ".join(result.note.split()),
        result.bug.strip(),
    )
    ev_raw = (result.evidence,) if isinstance(result.evidence, str) else tuple(result.evidence)
    ev_given = [x for x in ev_raw if str(x).strip()]
    ev_err = " ".join(str(result.evidence_error or "").split())
    chk_raw = (result.checks,) if isinstance(result.checks, str) else tuple(result.checks)
    checks = [" ".join(str(x).split()) for x in chk_raw if str(x).strip()]
    if not run_folder.NAMED_ID_RE.fullmatch(cid):
        raise core.BadInput(f"{what}: give the case's id as the brief does (TC-1)")
    if status is None:
        raise core.BadInput(f"{what}: the status is one of {', '.join(CASE_SAID)}")
    if not note:
        raise core.BadInput(f"{what}: --note says what you saw (PASS, FAIL) or which step stopped it and why")
    if status == "FAIL" and not results.names_bug(bug):
        raise core.BadInput(f"{what}: a FAIL names its bug: --bug BUG-<n>, a known bug's hash or a Jira key")
    blocked_by = result.blocked_by.strip().lower()
    if (status == "BLOCKED") != (blocked_by in core.BLOCK_REASONS):
        raise core.BadInput(
            f"{what}: a BLOCKED case, and only one, says why: --blocked-by {'|'.join(core.BLOCK_REASONS)}"
        )
    if blocked_by == "bug" and not results.names_bug(bug):
        raise core.BadInput(
            f"{what}: --blocked-by bug names the bug that stopped it: --bug BUG-<n>, a hash or a Jira key"
        )
    if result.unannotated and not ev_given:
        raise core.BadInput(
            f"{what}: --unannotated says the --evidence image is a plain screenshot; give its --evidence"
        )
    if checks and status == "NOT_RUN":
        raise core.BadInput(f"{what}: --check is only for executed cases (PASS, FAIL, QUESTION, BLOCKED), not NOT_RUN")
    ev_list: list[str] = []
    if ev_given:
        if status == "NOT_RUN":
            raise core.BadInput(
                f"{what}: --evidence is only for executed cases (PASS, FAIL, QUESTION, BLOCKED), not NOT_RUN"
            )
        m = re.search(r"\b(BUG-\d+)\b", bug) if status == "FAIL" else None
        ev_list = list(dict.fromkeys(_case_image(run, cid, p, m.group(1) if m else "", what, owners) for p in ev_given))
    # fail closed: an image is annotated only when it is a whole PNG with the marker; one that is no PNG is plain
    ev_ann = {rel: not result.unannotated and evidence.png_annotated(run / rel) is True for rel in ev_list}
    all_plain = result.unannotated or (bool(ev_ann) and all(v is False for v in ev_ann.values()))
    assumption = " ".join(str(result.assumption or "").split()).upper()
    if assumption and not re.fullmatch(r"Q\d+", assumption):
        raise core.BadInput(f"{what}: --assumption must be a question id like Q1, not {result.assumption!r}")
    entry: JsonObj = {
        "id": cid,
        "status": status,
        ("actual" if status in SEEN else "notes"): note,
        **({"bug": bug} if bug else {}),
        **({"blocked_by": blocked_by} if blocked_by else {}),
        **({"assumption": assumption} if assumption else {}),
        **({"evidence": ev_list} if ev_list else {}),
        **({"evidence_annotated": ev_ann} if ev_ann else {}),
        **({"evidence_error": ev_err} if ev_err else {}),
        **({"checks": checks} if checks else {}),
        **({"annotated": False} if all_plain else {}),
    }
    return entry, ev_ann


def _record_cases(run: Path, raw_cases: list[JsonObj]) -> list[JsonObj]:
    """Validate every case object in a `qa-mem record` fragment through `qa-mem case`'s rules."""
    owners = _plan_owners(run)
    out: list[JsonObj] = []
    for c in raw_cases:
        for f in ("id", "status", "actual", "notes", "bug", "blocked_by", "evidence_error", "assumption"):
            if c.get(f) is not None and not isinstance(c[f], str):
                raise core.BadInput(f"record: `cases.{f}` must be a string")
        ev = c.get("evidence")
        if ev is not None and (not isinstance(ev, list) or not all(isinstance(x, str) and x.strip() for x in ev)):
            raise core.BadInput("record: `cases.evidence` must be a list of non-empty paths")
        chk = c.get("checks")
        if chk is not None and (not isinstance(chk, list) or not all(isinstance(x, str) and x.strip() for x in chk)):
            raise core.BadInput("record: `cases.checks` must be a list of non-empty strings")
        if c.get("annotated") is not None and not isinstance(c["annotated"], bool):
            raise core.BadInput("record: `cases.annotated` must be true or false")
        status_raw = str(c.get("status") or "")
        status = core.case_status(status_raw)
        actual = " ".join(str(c.get("actual") or "").split())
        notes = " ".join(str(c.get("notes") or "").split())
        note = (actual or notes) if status in SEEN else (notes or actual)
        ev_tuple = tuple(ev) if ev else ()
        entry, _ = _validate_case(
            run,
            CaseResult(
                case_id=str(c.get("id") or ""),
                status=status_raw,
                note=note,
                evidence=ev_tuple,
                bug=str(c.get("bug") or ""),
                blocked_by=str(c.get("blocked_by") or ""),
                unannotated=bool(ev_tuple and c.get("annotated") is False),
                evidence_error=str(c.get("evidence_error") or ""),
                checks=tuple(chk) if chk else (),
                assumption=str(c.get("assumption") or ""),
            ),
            what="record",
            owners=owners,
        )
        if status in SEEN and actual and notes:
            entry["notes"] = notes
        elif status not in SEEN and actual and notes:
            entry["actual"] = actual
        out.append(entry)
    return out


def set_case(run_dir: str | Path, slug: str, result: CaseResult) -> str:
    """`qa-mem case <run-folder> --slug S <id> <STATUS> --note '<line>' [--evidence <png>]... [--unannotated]
    [--evidence-error '<why>'] [--bug <id>] [--blocked-by <reason>]`: the case's entry in run-<slug>.json, put in place of any earlier one;
    the file starts from the brief when this attempt has none."""
    run = run_folder.require_dir(run_dir, "case")
    entry, ev_ann = _validate_case(run, result, what="case", owners=_plan_owners(run))
    cid, status = str(entry["id"]), str(entry["status"])
    fields = _brief(run, slug, "case")
    _refuse_not_given(run, slug, [cid], "case")  # found in review: any id was taken, another page's case too
    with run_folder.locked(run, slug):
        doc = load_or_start(run, slug, fields)
        doc["cases"] = _keyed(results.entries(doc, "cases"), [entry], KEYS["cases"])
        _reopen(doc)
        f = run_folder.save(run, slug, doc)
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
        k = key(item) if isinstance(item, dict) else run_folder.entry_text(item)
        at = next(
            (
                i
                for i, x in enumerate(out)
                if (
                    same(x, item)
                    if same and isinstance(x, dict) and isinstance(item, dict)
                    else (key(x) if isinstance(x, dict) else run_folder.entry_text(x)) == k
                )
            ),
            None,
        )
        if at is None:
            out.append(item)
        else:
            out[at] = {**out[at], **item} if update and isinstance(out[at], dict) else item
    return out


def _refuse_not_given(run: Path, slug: str, ids: list[str], what: str) -> None:
    """BadInput for a case id this page's explorer may give no result (results.not_given)."""
    if bad := results.not_given(run, slug, ids):
        given = results.given_cases(run, slug)
        raise core.BadInput(
            f"{what}: {', '.join(bad)} is not one of the cases your brief gives ({', '.join(given) or 'none'}); a check "
            "of your own goes in `coverage` or `notes` (qa-mem record)"
        )


def _shape(frag: object) -> JsonObj:
    """The fragment, or BadInput naming what is wrong with it; the types inside are run_folder.check_run's to judge."""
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
    notes = frag.get("notes")
    if isinstance(notes, list) and all(isinstance(x, str) for x in notes):  # its lines, as the procedure words them
        frag["notes"] = "\n".join(notes)
    if ("env" in frag and not isinstance(frag["env"], dict)) or (
        "notes" in frag and not isinstance(frag["notes"], str)
    ):
        raise core.BadInput("record: `env` is an object and `notes` a string")
    if any("evidence_annotated" in c for c in frag.get("cases") or []):  # the image decides (report_blocks)
        raise core.BadInput("record: `cases.evidence_annotated` is the tool's: `qa-mem case` reads each image")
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
    """Inspect the PNG screenshots of the bugs in `frag` (non-empty) and record per-image `evidence_annotated`."""
    ev_dir = run_folder.evidence_dir(run)
    if not ev_dir.is_dir() or ev_dir.is_symlink():
        return
    for b in frag.get("bugs") or []:
        if not isinstance(b, dict):
            continue
        rels = [  # its screenshots as the report shows them (bug_draft.evidence); a console card is stamped too
            rel
            for rel, kind in bug_draft.evidence(run, {**b, "id": run_folder.bug_id(b)})
            if kind in ("image", "more", "named") and rel.lower().endswith(".png")
        ]
        existing = b.get("evidence_annotated")
        ev_ann = (
            {k: v for k, v in existing.items() if isinstance(k, str) and isinstance(v, bool)}
            if isinstance(existing, dict)
            else {}
        )
        for rel in dict.fromkeys(rels):  # the image decides, failing closed: one that is no PNG is plain
            p = ev_dir / Path(rel).name
            if p.is_file() and not p.is_symlink():
                ev_ann[rel] = evidence.png_annotated(p) is True
        if ev_ann:
            b["evidence_annotated"] = ev_ann
            if all(v is False for v in ev_ann.values()):
                b["annotated"] = False


def merge(run_dir: str | Path, slug: str, text: str) -> str:
    """`qa-mem record <run-folder> --slug S '<json>'`: the fragment merged into run-<slug>.json (merged), checked whole as
    ingest checks it; a bad one is refused and the file stays as it was."""
    run = run_folder.require_dir(run_dir, "record")
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError) as e:
        raise core.BadInput(f"record: the fragment is not JSON ({e}); quote it whole in '…'") from None
    frag = _shape(parsed)
    _stamp_bug_evidence(run, frag)
    fields = _brief(run, slug, "record")
    if frag.get("cases"):
        _refuse_not_given(run, slug, [str(c.get("id") or "").strip() for c in frag["cases"]], "record")
        frag["cases"] = _record_cases(run, frag["cases"])
    with run_folder.locked(run, slug):
        doc = merged(load_or_start(run, slug, fields), frag, fields.route or "/")
        try:
            run_folder.check_run(json.loads(json.dumps(doc)))  # it normalises routes in place: a copy
        except ValueError as e:
            raise core.BadInput(f"record: {e}; nothing was saved") from None
        f = run_folder.save(run, slug, doc)
    route = fields.route or "/"
    return "\n".join(
        [f"record: {', '.join(frag) or 'nothing'} saved in {f.name}", *_locator_notes(frag, doc, route)]
        + _tenant_notes(frag, doc, fields)
    )


def _tenant_notes(frag: JsonObj, doc: JsonObj, fields: BriefHead) -> list[str]:
    """What `record` says of the tenant (ADR 0016). page-start can't know it (the explorer reads the app's switcher),
    so a switch is said here, once the fragment's env.tenant is not the one the brief's card was filtered for (its
    `tenant:`, memory's last); and a fact marked for the tenant while the run has none."""
    env = e if isinstance(e := doc.get("env"), dict) else {}
    live, card = core.cap(env.get("tenant")), core.cap(fields.tenant)
    out = []
    if (
        isinstance(frag.get("env"), dict)
        and "tenant" in frag["env"]
        and card
        and live
        and not core.same_tenant(live, card)
    ):
        out.append(
            f"- notice: tenant switched: the card is for tenant '{card}' (the last run's), this run is on '{live}': its "
            f"[tenant: {card}] lines may be wrong here, and lines for '{live}' alone are not on it"
        )
    facts = [*core.dicts(frag, "facts"), *(x for pg in core.dicts(frag, "pages") for x in core.dicts(pg, "facts"))]
    if not live and any(x.get("scope") == run_folder.TENANT_SCOPE for x in facts):
        out.append(
            '- a fact marked "scope": "tenant" needs env.tenant, the tenant the switcher shows: without it the fact '
            "is kept for every tenant"
        )
    return out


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
def finish(run_dir: str | Path, slug: str, close: bool = False) -> int:
    """`qa-mem finish <run-folder> --slug S [--close]`: save the browser's signals (signals.save_signals), merge the earlier attempt's
    results back as the stop hook does (results.carry_prior), then print what the run still owes (audit.owed, as it
    would be closed, audit.at_finish): what needs judgement (the app signals no bug or note explains, the 200s still
    suspect) and its stop check (a missing summary, and stop_reason when its mode owes one, among it). Nothing left, or --close: the run is COMPLETED (a
    BLOCKED one stays BLOCKED, audit.close_blocked) when the stop check is clean, else it stays INCOMPLETE with what is left printed; the
    browser stays open."""
    from . import signals

    run = run_folder.require_dir(run_dir, "finish")
    fields = _brief(run, slug, "finish")
    said = signals.save_signals(run, slug)
    with run_folder.locked(run, slug):
        results.carry_prior(run, slug, keep=True)  # the stop hook's copy stays: it merges again, to the same file
        doc = load_or_start(run, slug, fields)
        blocked = results.first_word(doc.get("status")) == "blocked"
        if blocked:
            audit.close_blocked(run, slug, doc)
        run_folder.save(run, slug, doc)
    # the run as it would be closed: a check of a completed run fires here, not in the stop hook after (found in review)
    end = audit.at_finish(run, slug)
    left = end.todo
    if not close and (end.judge or said or left):
        print(
            "\n".join(
                ["FINISH: judge each below (a bug gets a draft, a known or harmless one a `notes` line, by method and "
                 "path), record it with `qa-mem record`, undo your changes, then run `qa-mem finish "
                 f"'{run}' --slug {slug} --close`:", *end.judge, *said, *(f"- {x}" for x in left), *end.writes]
            )
        )  # fmt: skip
        return 0
    with run_folder.locked(run, slug):
        doc = load_or_start(run, slug, fields)
        if end.coverage:
            doc = merged(doc, {"coverage": end.coverage}, fields.route or "/")
        # read again (found by the code audit: a BLOCKED recorded while the stop check ran was closed COMPLETED)
        if not blocked and results.first_word(doc.get("status")) == "blocked":
            blocked = True
            audit.close_blocked(run, slug, doc)
        if not blocked:
            doc["status"] = "INCOMPLETE" if left else "COMPLETED"
        run_folder.save(run, slug, doc)
    status = doc["status"]  # the browser stays open: the next page-start reuses it, the last page's teardown closes it
    print(f"finish: {run_folder.run_file(run, slug).name} is {status}; the browser stays open for the next page")
    if end.unexplained:
        print(f"{end.unexplained} app signal(s) no bug or note explains: the report lists them")
    if left:
        print("The stop check still lists (record each, then `qa-mem finish … --close` again):")
        print("\n".join([*(f"- {x}" for x in left), *end.writes]))
    return 0
