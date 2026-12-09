"""Live checks (GLOSSARY: Live check, Precheck; ADR 0005, ADR 0013): read-only verification of live app state before
approvals are asked. Reads a plan's `cases[].live_checks[]` (`plan_checks`); owns `.data/precheck.json` (`load`; written
only through `qa-mem precheck-record`, `page-start` in precheck mode and the resolution plans' propose and apply): each
check's recorded result and the resolution plans `precheck-plans` last showed (`save_proposal`, never in an
unreadable file: `unreadable_said`; their shape is resolution_plans'); coordinator-recorded `BLOCKED (blocked_by:
precheck)` cases in `.data/run-precheck.json` (`qa-mem precheck-block`); window/TTL/build freshness (`evaluate`, an
approved window read by windows), the checks a resolution plan is drafted for (`unresolved`), and the plan lint's
live-check warnings and the dispatch gate's refusals, each a plan_file.LintItem (`case_lint_warnings`, `refusals`,
and the clock's, `time_refusals`, in the agency timezone `agency_zone` reads). Imports core, plan_file, run_folder,
approvals, safety_rules, scrub, windows and workspace."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from . import approvals, core, plan_file, run_folder, safety_rules, scrub, windows, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from .contracts import JsonObj
    from .plan_file import LintItem


CHECK_STATUSES = ("pass", "fail", "error")
OVERRIDE_ACCEPT_BLOCKED = approvals.OVERRIDE_ACCEPT_BLOCKED  # case.precheck_override: run read-only, accept BLOCKED
WINDOW_LEAD_MINUTES = 60  # a precheck taken >60 min before an approved window's start is stale
DEFAULT_TTL_HOURS = 4  # a precheck older than this is stale


@core.record
class LiveCheck:
    """One declared live check on a plan case (`cases[].live_checks[]`)."""

    case_id: str  # the owning case's id (TC-1)
    index: int  # 1-based position in the case's live_checks list
    route: str  # the page route where the read-only check runs
    check: str  # what to inspect read-only
    expect: str  # what observed state means pass
    tenant: str = ""  # optional tenant to inspect (non-default requires read-only confirmation)
    malformed: str = ""  # non-empty when the entry is missing required fields or wrong type


@core.record
class CheckResult:
    """One recorded live-check outcome stored in `.data/precheck.json`."""

    case_id: str
    index: int
    route: str
    check: str
    expect: str
    status: str  # pass, fail or error
    observed: str  # what the precheck explorer observed
    checked_at: str  # UTC ISO timestamp (`YYYY-MM-DDTHH:MM:SSZ`)
    build: str = ""
    tenant: str = ""
    run_id: str = ""
    busy: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()


@core.record
class PrecheckDoc:
    """`.data/precheck.json` as loaded leniently (`load`)."""

    status: str  # "", "ok", or "blocked"
    block_scope: str  # browser, session, page, or ""
    summary: str
    build: str
    checks: list[CheckResult]
    timezone: str = ""  # observed agency/tenant IANA timezone (`--tz` on precheck-record)
    unreadable: str = ""  # non-empty if precheck.json exists on disk but could not be read/parsed
    # the resolution plans precheck-plans last showed, each blocker as its --json prints it (resolution_plans reads
    # them); None when none were proposed (a file written before #162 too), [] when it found no blocker
    proposal: list[JsonObj] | None = None
    # the run id of the precheck attempt whose page-start recorded the block ('' for none, or a file written before
    # #250): a block is that attempt's alone (attempt_doc)
    block_run_id: str = ""


@core.record
class CheckEval:
    """Evaluation of one declared LiveCheck against `.data/precheck.json` and the current clock/window."""

    item: LiveCheck
    result: CheckResult | None
    state: str  # pass, fail, error, missing, stale
    reason: str  # plain-English explanation when state != "pass", else observed text


@core.record
class RecordInput:
    """Input for `qa-mem precheck-record`."""

    case_id: str
    index: int
    status: str
    observed: str
    tenant: str = ""
    build: str = ""
    run_id: str = ""
    busy: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()
    timezone: str = ""


def _parse_utc(ts: str) -> datetime | None:
    """Parse an ISO timestamp string to timezone-aware UTC datetime, or None."""
    s = workspace.flat(ts)
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _case_windows(plan: JsonObj, case: JsonObj, ref_now: datetime) -> list[tuple[datetime, datetime, str]]:
    """Every parseable window `(start_utc, end_utc, raw)` of the approved items a dispatch of `case` on its page
    carries (approvals.carried, the clock's scoping: found by the audit, #236, an item for another page staled every
    case's check)."""
    out: list[tuple[datetime, datetime, str]] = []
    page = [r] if (r := workspace.flat(case.get("route"))) else []
    for item in approvals.carried(plan, [workspace.flat(case.get("id"))], page):
        for k, v in item.parameters.items():
            if not v or approvals.is_placeholder(v):
                continue
            if not windows.is_window_param(k):
                continue
            if win := windows.parse_window(v, ref_now):
                out.append((win[0], win[1], v))
    return out


# ---------- reading plan live_checks ----------
def plan_checks(
    plan: JsonObj,
    case_ids: Iterable[str] | None = None,
    routes: Iterable[str] | None = None,
) -> list[LiveCheck]:
    """Every `live_checks` entry declared on `plan`'s cases, optionally filtered to `case_ids` and/or `routes`
    (matched by `core.route_key`, so shell/module route spellings match)."""
    want_ids = None if case_ids is None else {workspace.flat(x) for x in case_ids}
    want_keys = None if routes is None else {core.route_key(r) for r in routes if workspace.flat(r)}
    out: list[LiveCheck] = []
    for c in plan_file.entries(plan, "cases"):
        cid = workspace.flat(c.get("id"))
        if not cid or (want_ids is not None and cid not in want_ids):
            continue
        raw = c.get("live_checks")
        if raw is None:
            continue
        if not isinstance(raw, list):
            out.append(LiveCheck(cid, 0, "", "", "", "", "`live_checks` must be a list of objects"))
            continue
        for idx, entry in enumerate(raw, 1):
            if not isinstance(entry, dict):
                out.append(LiveCheck(cid, idx, "", "", "", "", f"`live_checks[{idx}]` must be an object"))
                continue
            route = workspace.flat(entry.get("route"))
            chk = workspace.flat(entry.get("check"))
            exp = workspace.flat(entry.get("expect"))
            tenant = workspace.flat(entry.get("tenant"))
            missing = [f for f, v in (("route", route), ("check", chk), ("expect", exp)) if not v]
            bad = f"`live_checks[{idx}]` missing {', '.join(missing)}" if missing else ""
            if want_keys is not None and (not route or core.route_key(route) not in want_keys):
                continue
            out.append(LiveCheck(cid, idx, route, chk, exp, tenant, bad))
    return out


def case_lint_warnings(plan: JsonObj) -> list[LintItem]:
    """Structural warnings on `cases[].live_checks` and `cases[].precheck_override`."""
    out: list[LintItem] = []
    for lc in plan_checks(plan):
        if lc.malformed:
            said = f"{lc.case_id}: {lc.malformed} (each entry needs `route`, `check` and `expect`)"
            out.append(plan_file.LintItem(said, "live check", cases=(lc.case_id,) if lc.case_id else ()))
    for c in plan_file.entries(plan, "cases"):
        cid = workspace.flat(c.get("id"))
        if "precheck_override" in c and c.get("precheck_override") not in (None, ""):
            ov = workspace.flat(c.get("precheck_override")).lower()
            if ov != OVERRIDE_ACCEPT_BLOCKED:
                said = f'{cid or "a case"}: `precheck_override` must be "{OVERRIDE_ACCEPT_BLOCKED}" or omitted'
                out.append(plan_file.LintItem(said, "live check", cases=(cid,) if cid else ()))
    return out


def _overridden(case: JsonObj) -> bool:
    """The case runs read-only and accepts BLOCKED (approvals.overridden): no live check of it refuses dispatch or asks
    for a resolution plan."""
    return approvals.overridden(case)


# ---------- reading & writing .data/precheck.json ----------
def _str_tuple(val: object) -> tuple[str, ...]:
    if not isinstance(val, list):
        return ()
    return tuple(s for x in val if (s := workspace.flat(x)))


def _result_from_dict(x: object) -> CheckResult | None:
    if not isinstance(x, dict):
        return None
    cid = workspace.flat(x.get("case_id"))
    idx_raw = x.get("index")
    idx = idx_raw if isinstance(idx_raw, int) and not isinstance(idx_raw, bool) and idx_raw >= 1 else 0
    st = workspace.flat(x.get("status")).lower()
    if not cid or not idx or st not in CHECK_STATUSES:
        return None
    return CheckResult(
        case_id=cid,
        index=idx,
        route=workspace.flat(x.get("route")),
        check=workspace.flat(x.get("check")),
        expect=workspace.flat(x.get("expect")),
        status=st,
        observed=workspace.flat(x.get("observed")),
        checked_at=workspace.flat(x.get("checked_at")),
        build=workspace.flat(x.get("build")),
        tenant=workspace.flat(x.get("tenant")),
        run_id=workspace.flat(x.get("run_id")),
        busy=_str_tuple(x.get("busy")),
        candidates=_str_tuple(x.get("candidates")),
    )


def _result_to_dict(r: CheckResult) -> JsonObj:
    return {
        "case_id": r.case_id,
        "index": r.index,
        "route": r.route,
        "check": r.check,
        "expect": r.expect,
        "status": r.status,
        "observed": r.observed,
        "checked_at": r.checked_at,
        **({"build": r.build} if r.build else {}),
        **({"tenant": r.tenant} if r.tenant else {}),
        **({"run_id": r.run_id} if r.run_id else {}),
        **({"busy": list(r.busy)} if r.busy else {}),
        **({"candidates": list(r.candidates)} if r.candidates else {}),
    }


def load(run_dir: str | Path) -> PrecheckDoc:
    """Read `.data/precheck.json` leniently; missing file yields an empty PrecheckDoc."""
    path = run_folder.precheck(run_dir)
    raw, why = run_folder.read(path)
    if why == "missing":
        return PrecheckDoc("", "", "", "", [])
    if why or not isinstance(raw, dict):
        return PrecheckDoc("", "", "", "", [], unreadable=why or "not an object")
    doc = scrub.redact_json(raw)
    checks = [
        r for x in (doc.get("checks") if isinstance(doc.get("checks"), list) else []) if (r := _result_from_dict(x))
    ]
    return PrecheckDoc(
        status=workspace.flat(doc.get("status")).lower(),
        block_scope=workspace.flat(doc.get("block_scope")).lower(),
        summary=workspace.flat(doc.get("summary")),
        build=workspace.flat(doc.get("build")),
        checks=checks,
        timezone=workspace.flat(doc.get("timezone")),
        proposal=[x for x in said if isinstance(x, dict)] if isinstance(said := doc.get("proposal"), list) else None,
        block_run_id=workspace.flat(doc.get("block_run_id")),
    )


def _save_doc(run: Path, doc: PrecheckDoc) -> Path:
    path = run_folder.precheck(run)
    payload: JsonObj = {
        "status": doc.status or "ok",
        **({"block_scope": doc.block_scope} if doc.block_scope else {}),
        **({"block_run_id": doc.block_run_id} if doc.status == "blocked" and doc.block_run_id else {}),
        **({"summary": doc.summary} if doc.summary else {}),
        **({"build": doc.build} if doc.build else {}),
        **({"timezone": doc.timezone} if doc.timezone else {}),
        "checks": [_result_to_dict(r) for r in doc.checks],
        **({"proposal": doc.proposal} if doc.proposal is not None else {}),
    }
    core.write(path, json.dumps(scrub.redact_json(payload), indent=1, ensure_ascii=False) + "\n")
    return path


def record_start(run_dir: str | Path, slug: str, run_id: str, started: JsonObj) -> str:
    """Record `page-start` outcome for a `--mode precheck` explorer in `.data/precheck.json` (never writes run-*.json)."""
    run = run_folder.require_dir(run_dir, "page-start")
    with workspace.qa_out_lock(run):
        doc = load(run)
        if started.get("status") == "blocked":
            doc = PrecheckDoc(
                status="blocked",
                block_scope=workspace.flat(started.get("block_scope")).lower(),
                summary=workspace.flat(started.get("reason")),
                build=doc.build,
                checks=doc.checks,
                timezone=doc.timezone,
                proposal=doc.proposal,
                block_run_id=workspace.flat(run_id),
            )
        else:
            build = workspace.flat(started.get("build")) or doc.build or core.UNKNOWN
            doc = PrecheckDoc(
                status="ok",
                block_scope="",
                summary="",
                build=build,
                checks=doc.checks,
                timezone=doc.timezone,
                proposal=doc.proposal,
            )
        _ = slug
        return _save_doc(run, doc).name


def record_check(run_dir: str | Path, rec: RecordInput) -> str:
    """`qa-mem precheck-record`: record one live check's observed outcome in `.data/precheck.json`."""
    run = run_folder.require_dir(run_dir, "precheck-record")
    cid = workspace.flat(rec.case_id)
    st = workspace.flat(rec.status).lower()
    obs = workspace.flat(rec.observed)
    if not cid:
        raise core.BadInput("precheck-record: give the case id (TC-1)")
    if rec.index < 1:
        raise core.BadInput("precheck-record: check index must be >= 1")
    if st not in CHECK_STATUSES:
        raise core.BadInput(f"precheck-record: status must be one of {', '.join(CHECK_STATUSES)}")
    if not obs:
        raise core.BadInput("precheck-record: --observed must state what the precheck saw")
    plan = plan_file.load(run)
    checks = plan_checks(plan, case_ids=[cid])
    target = next((c for c in checks if c.index == rec.index and not c.malformed), None)
    if target is None:
        have = [str(c.index) for c in checks if not c.malformed]
        raise core.BadInput(
            f"precheck-record: {cid} has no live_checks entry #{rec.index} in plan.json "
            f"(available: {', '.join(have) or 'none'})"
        )
    rid = workspace.flat(rec.run_id)
    if not rid and (live := run_folder.live_run()) and live.run.resolve() == run.resolve():
        rid = live.run_id
    tz_val = workspace.flat(rec.timezone)
    if tz_val and windows.load_zone(tz_val) is None:
        raise core.BadInput(f"precheck-record: invalid --tz {tz_val!r} (use an IANA name like America/Chicago)")
    with workspace.qa_out_lock(run):
        doc = load(run)
        build = workspace.flat(rec.build) or doc.build or core.UNKNOWN
        tenant = workspace.flat(rec.tenant) or target.tenant
        new = CheckResult(
            case_id=cid,
            index=rec.index,
            route=target.route,
            check=target.check,
            expect=target.expect,
            status=st,
            observed=obs,
            checked_at=core.now(),
            build=build,
            tenant=tenant,
            run_id=rid,
            busy=tuple(s for x in rec.busy if (s := workspace.flat(x))),
            candidates=tuple(s for x in rec.candidates if (s := workspace.flat(x))),
        )
        kept = [r for r in doc.checks if not (r.case_id == cid and r.index == rec.index)]
        kept.append(new)
        kept.sort(key=lambda r: (r.case_id, r.index))
        updated = PrecheckDoc(
            status="ok",
            block_scope="",
            summary="",
            build=build,
            checks=kept,
            timezone=tz_val or doc.timezone,
            proposal=doc.proposal,
        )
        f = _save_doc(run, updated)
    if st == "pass":
        valid_checks = [c for c in checks if not c.malformed]
        by_idx = {r.index: r.status for r in updated.checks if r.case_id == cid}
        if valid_checks and all(by_idx.get(c.index) == "pass" for c in valid_checks):
            unblock_cases(run, [cid])
    return f"precheck-record: {cid} #{rec.index} {st} saved in {f.name}"


# ---------- recording accepted BLOCKED cases without an explorer run ----------
def unblock_cases(run: Path, case_ids: Iterable[str]) -> None:
    """Remove resolved/passing cases from `.data/run-precheck.json` (deleting the file if none remain), and their
    `precheck_override` from plan.json: a case unblocked no longer runs read-only (found by the audit: it outlived its
    block)."""
    drop = {workspace.flat(x) for x in case_ids if workspace.flat(x)}
    if drop:
        plan_file.edit(run, lambda raw: approvals.clear_overrides(raw, drop))
    slug = run_folder.PRECHECK_RUN_SLUG
    path = run_folder.run_file(run, slug)
    if not drop or not path.exists():
        return
    with run_folder.locked(run, slug):
        existing = run_folder.load(run, slug)
        if not isinstance(existing, dict):
            return
        raw_cases = existing.get("cases")
        if not isinstance(raw_cases, list):
            return
        kept = [c for c in raw_cases if not (isinstance(c, dict) and workspace.flat(c.get("id")) in drop)]
        if len(kept) == len(raw_cases):
            return
        if not kept:
            path.unlink(missing_ok=True)
        else:
            existing["cases"] = kept
            run_folder.save(run, slug, existing)


def block_case(run_dir: str | Path, case_id: str, note: str = "") -> str:
    """`qa-mem precheck-block`: record a case as BLOCKED (`blocked_by: precheck`) in `.data/run-precheck.json`
    without spending an explorer run (ADR 0005)."""
    run = run_folder.require_dir(run_dir, "precheck-block")
    cid = workspace.flat(case_id)
    if not run_folder.NAMED_ID_RE.fullmatch(cid):
        raise core.BadInput("precheck-block: give the case id as plan.json spells it (TC-1)")
    plan = plan_file.load(run)
    case = next((c for c in plan_file.entries(plan, "cases") if workspace.flat(c.get("id")) == cid), None)
    if case is None:
        raise core.BadInput(f"precheck-block: {cid} is not in plan.json")
    doc = load(run)
    text = workspace.flat(note)
    if not text:
        failed = [r for r in doc.checks if r.case_id == cid and r.status != "pass"]
        if failed:
            text = "; ".join(f"{r.check}: {r.observed}" for r in failed)
        else:
            text = "Precheck precondition not satisfied; accepted as BLOCKED before dispatch"
    slug = run_folder.PRECHECK_RUN_SLUG
    case_build = doc.build or core.UNKNOWN
    base_rid = f"precheck-blocked-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    with run_folder.locked(run, slug):
        existing = run_folder.load(run, slug)
        if not isinstance(existing, dict) or not run_folder.is_precheck(existing.get("mode")):
            existing = {
                "run_id": base_rid,
                "mode": "precheck",
                "target": "precheck",
                "build": case_build,
                "status": "COMPLETED",
                "summary": "Cases accepted as BLOCKED after live precheck",
                "env": {},
                "notes": "",
                "pages": [],
                "cases": [],
            }
        else:
            prev_rid = workspace.flat(existing.get("run_id"))
            if prev_rid == base_rid:
                existing["run_id"] = f"{base_rid}-1"
            elif prev_rid.startswith(f"{base_rid}-") and prev_rid[len(base_rid) + 1 :].isdigit():
                existing["run_id"] = f"{base_rid}-{int(prev_rid[len(base_rid) + 1 :]) + 1}"
            else:
                existing["run_id"] = base_rid
            prev_build = workspace.flat(existing.get("build")) or core.UNKNOWN
            for prev_c in existing.get("cases") or []:
                if isinstance(prev_c, dict) and not isinstance(prev_c.get("build"), str):
                    prev_c["build"] = prev_build
            if doc.build and core.norm_build(doc.build) != core.UNKNOWN:
                existing["build"] = doc.build
        cases_list = [
            c for c in (existing.get("cases") or []) if isinstance(c, dict) and workspace.flat(c.get("id")) != cid
        ]
        cases_list.append(
            {"id": cid, "status": "BLOCKED", "blocked_by": "precheck", "notes": text, "build": case_build}
        )
        existing["cases"] = cases_list
        f = run_folder.save(run, slug, existing)
    return f"precheck-block: {cid} BLOCKED (precheck) saved in {f.name}"


def blocked_ids(run_dir: str | Path) -> set[str]:
    """Case ids currently recorded BLOCKED with `blocked_by: precheck` in `.data/run-precheck.json`."""
    raw = run_folder.load(run_dir, run_folder.PRECHECK_RUN_SLUG)
    if not isinstance(raw, dict):
        return set()
    out: set[str] = set()
    cases_raw = raw.get("cases")
    for c in cases_raw if isinstance(cases_raw, list) else ():
        if (
            isinstance(c, dict)
            and core.case_status(c.get("status")) == "BLOCKED"
            and core.block_reason(c.get("blocked_by")) == "precheck"
            and (cid := workspace.flat(c.get("id")))
        ):
            out.add(cid)
    return out


# ---------- evaluating freshness & dispatch gate refusals ----------
def _current_build(run_dir: str | Path, doc: PrecheckDoc) -> str | None:
    if doc.build and core.norm_build(doc.build) != core.UNKNOWN:
        return core.norm_build(doc.build)
    return None


_NO_RESULT = "no precheck result recorded"


def _changed_since_recorded(item: LiveCheck, result: CheckResult) -> str:
    """The fields of the plan's check (route, check, expect, tenant) that differ from the ones its result was recorded
    for, joined, or '' for the same check. Both sides are `workspace.flat` text: `plan_checks` reads the plan's that way
    and `record_check` stores them so. A result recorded for another check is no result for this one (#159), nor one
    recorded on another tenant than the check names (#237), compared as memory spells a tenant (core.same_tenant); a
    check that names none is read on whichever tenant the precheck was on."""
    fields = (
        ("route", item.route != result.route),
        ("check", item.check != result.check),
        ("expect", item.expect != result.expect),
        ("tenant", bool(item.tenant) and not core.same_tenant(item.tenant, result.tenant)),
    )
    return ", ".join(name for name, changed in fields if changed)


def _eval_one(
    item: LiveCheck,
    result: CheckResult | None,
    windows: list[tuple[datetime, datetime, str]],
    ref_now: datetime,
    current_build: str | None,
) -> CheckEval:
    if item.malformed:
        return CheckEval(item, result, "fail", item.malformed)
    if result is None:
        return CheckEval(item, None, "missing", _NO_RESULT)
    if changed := _changed_since_recorded(item, result):
        return CheckEval(item, None, "missing", f"{changed} changed since its precheck was recorded")
    if result.status == "fail":
        return CheckEval(item, result, "fail", result.observed or "live check failed")
    if result.status == "error":
        return CheckEval(item, result, "error", result.observed or "live check errored")
    checked_at = _parse_utc(result.checked_at)
    if checked_at is None:
        return CheckEval(item, result, "stale", f"unreadable checked_at timestamp ({result.checked_at!r})")
    if current_build and result.build and core.norm_build(result.build) not in (core.UNKNOWN, current_build):
        return CheckEval(item, result, "stale", f"checked on build {result.build}, current build is {current_build}")
    now_utc = ref_now.astimezone(UTC)
    if windows:
        for win_start, win_end, raw in windows:
            if now_utc > win_end:
                return CheckEval(item, result, "stale", f"approved window ({raw}) already ended")
            if win_start - checked_at > timedelta(minutes=WINDOW_LEAD_MINUTES):
                return CheckEval(
                    item,
                    result,
                    "stale",
                    f"checked at {result.checked_at}, more than {WINDOW_LEAD_MINUTES} min before approved window ({raw})",
                )
    # no UTC-day rule beside the TTL (found by the audit: UTC midnight, 16:00 in Los Angeles, staled a check just made)
    if now_utc - checked_at > timedelta(hours=DEFAULT_TTL_HOURS):
        return CheckEval(
            item,
            result,
            "stale",
            f"checked at {result.checked_at}, older than {DEFAULT_TTL_HOURS}h TTL",
        )
    return CheckEval(item, result, "pass", result.observed)


def evaluate(
    plan: JsonObj,
    run_dir: str | Path,
    case_ids: Iterable[str] | None = None,
    *,
    now: datetime | None = None,
    current_build: str | None = None,
) -> list[CheckEval]:
    """Evaluate every declared `live_checks` entry of `plan` (scoped to `case_ids` when given) against `.data/precheck.json`."""
    checks = plan_checks(plan, case_ids=case_ids)
    if not checks:
        return []
    doc = load(run_dir)
    if doc.unreadable:
        return [CheckEval(item, None, "error", f"precheck.json unreadable ({doc.unreadable})") for item in checks]
    # the clock's zone (found by the audit, #176: the OS clock's read a window the gate read in the agency's)
    zone = agency_zone(run_dir, workspace.read_rules(core.project_of(run_dir)))
    ref_now = (now or datetime.now(UTC)).astimezone(zone)
    build = current_build or _current_build(run_dir, doc)
    by_key = {(r.case_id, r.index): r for r in doc.checks}
    by_case = {cid: c for c in plan_file.entries(plan, "cases") if (cid := workspace.flat(c.get("id")))}
    windows_cache: dict[str, list[tuple[datetime, datetime, str]]] = {}
    out: list[CheckEval] = []
    for item in checks:
        if item.case_id not in windows_cache:
            windows_cache[item.case_id] = _case_windows(plan, by_case.get(item.case_id, {}), ref_now)
        res = by_key.get((item.case_id, item.index))
        out.append(_eval_one(item, res, windows_cache[item.case_id], ref_now, build))
    return out


def refusals(
    plan: JsonObj,
    run_dir: str | Path,
    given_ids: Iterable[str] | None = None,
    *,
    now: datetime | None = None,
    current_build: str | None = None,
) -> list[LintItem]:
    """Dispatch gate refusals for missing, failed, errored or stale `live_checks` (ADR 0013).
    Cases with `precheck_override: "accept_blocked"` pass; when `given_ids` is None (whole-plan lint), cases already
    recorded `BLOCKED (blocked_by: precheck)` in `.data/run-precheck.json` are excluded from refusals."""
    evals = evaluate(plan, run_dir, given_ids, now=now, current_build=current_build)
    if not evals:
        return []
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    already_blocked = blocked_ids(run_dir) if given_ids is None else set()
    out: list[LintItem] = []
    for ev in evals:
        cid = ev.item.case_id
        case = by_case.get(cid, {})
        if _overridden(case) or cid in already_blocked or ev.state == "pass":
            continue
        label = core.short(ev.item.check, 60) or f"check #{ev.item.index}"
        if ev.state == "missing":
            why = "" if ev.reason == _NO_RESULT else f" ({ev.reason})"
            said = (
                f"{cid} live check #{ev.item.index} ({label}) has no precheck result{why}: run "
                f"`qa-mem dispatch '{run_dir}' --route '{ev.item.route or '<route>'}' --mode precheck` first"
            )
        elif ev.state == "stale":
            said = (
                f"{cid} live check #{ev.item.index} ({label}) is stale ({ev.reason}): re-run precheck before dispatch"
            )
        else:
            said = (
                f"{cid} live check #{ev.item.index} ({label}) {ev.state}ed ({core.short(ev.reason, 100)}): adjust "
                f"target/window and re-run precheck, record BLOCKED (`qa-mem precheck-block '{run_dir}' {cid}`), "
                f'or mark `"precheck_override": "{OVERRIDE_ACCEPT_BLOCKED}"` to run read-only'
            )
        out.append(plan_file.LintItem(said, "live check", refuses=True, cases=(cid,) if cid else ()))
    return out


def agency_zone(run: str | Path, rules: str, tz: str = "") -> ZoneInfo | None:
    """The agency timezone, 3 tiers: (1) explicit `tz` (`--tz`), or the one `precheck-record --tz` saved in
    .data/precheck.json; (2) config.json's `timezone`, or an IANA zone qa-rules.md (`rules`, its text) names; (3) None:
    the OS clock's."""
    if explicit := workspace.flat(tz):
        zi = windows.load_zone(explicit)
        if zi is None:
            raise core.BadInput(f"invalid timezone {explicit!r}: use an IANA name like America/Chicago")
        return zi
    doc = load(run)
    if doc.timezone and (zi := windows.load_zone(doc.timezone)):
        return zi
    conf = core.config()
    if (
        isinstance(conf, dict)
        and (cfg_tz := workspace.flat(conf.get("timezone")))
        and (zi := windows.load_zone(cfg_tz))
    ):
        return zi
    if rules and (r_tz := safety_rules.parse(rules).timezone) and (zi := windows.load_zone(r_tz)):
        return zi
    return None


def _timed(item: approvals.ApprovalItem, wr: safety_rules.WindowRules) -> bool:
    """Whether an approval's action runs in a time window: a live device effect, or a window parameter on anything but
    a saved-record change not due during the run (resolution_plans' window blocker, read from the item alone), or,
    when qa-rules.md has time rules (`wr`), any operational action but such a change (found by the audit: the
    live-effect words miss `Reboot device ...` and `Push firmware to receiver ...`)."""
    said = f"{item.summary} {item.target}"
    if windows.is_live_device_effect(said):
        return True
    if windows.is_non_due_saved_record_change(said):
        return False
    return any(windows.is_window_param(k) for k in item.parameters) or bool(wr.lines and item.kind == "operational")


def _clock_said(
    item: approvals.ApprovalItem, cases: list[JsonObj], wr: safety_rules.WindowRules, ref_now: datetime
) -> str:
    """Why a timed item (_timed) can't run now, or '': its approved window not open yet, ended, against the time rules
    or one this check can't read (a day it can't anchor, a zone it can't read: windows.parse_window); with no window
    but a run from now (resolution_plans' own `immediate ...` texts, windows.is_immediate_run, among them), that run
    for the task's minutes (`cases`, the dispatch's cases it covers) against the time rules."""
    raws = [v for k, v in item.parameters.items() if windows.is_window_param(k) and not approvals.is_placeholder(v)]
    if unread := [v for v in raws if not windows.parse_window(v, ref_now) and not windows.is_immediate_run(v)]:
        return (
            f"its approved window ({unread[0]}) can't be read as a date, a clock range and its zone: write it as "
            "`YYYY-MM-DD HH:MM-HH:MM <zone>`, the zone an IANA zone (America/Chicago) or an offset (UTC, UTC+1, "
            "-06:00), never an abbreviation (EST)"
        )
    spans = [(w, v) for v in raws if (w := windows.parse_window(v, ref_now))]
    for (start, end), raw in spans:
        start, end = start.astimezone(ref_now.tzinfo), end.astimezone(ref_now.tzinfo)
        if ref_now < start:
            return f"its approved window ({raw}) has not opened yet"
        if ref_now > end:
            return f"its approved window ({raw}) has ended"
        if why := windows.rule_conflict(wr, start, end):
            return f"its approved window ({raw}) is {why}, against qa-rules.md"
    if spans:
        return ""
    steps = max((len(s) for c in cases if isinstance(s := c.get("steps"), list)), default=0)
    mins = windows.rule_minutes(wr, windows.task_minutes(max(1, len(cases)), steps, item.summary))
    end = (ref_now.astimezone(UTC) + timedelta(minutes=mins)).astimezone(ref_now.tzinfo)  # minutes that pass (#179)
    if why := windows.rule_conflict(wr, ref_now, end):
        return f"a {mins}-min run from now ({ref_now:%H:%M}) is {why}, against qa-rules.md"
    return ""


def time_refusals(
    plan: JsonObj,
    run_dir: Path,
    given_ids: Iterable[str] | None = None,
    routes: Iterable[str] = (),
    *,
    now: datetime | None = None,
) -> list[LintItem]:
    """The dispatch gate's word on the clock (found by the audit: qa-rules.md's time rules shaped the proposed windows
    only, so a window picked against them, or one not open yet, ran at once). Each approved timed action (_timed) a
    dispatch of the cases `given_ids` (None: every case) on the page `routes` names carries (approvals.carried: the
    brief's scoping, a case run read-only (precheck_override) or recorded BLOCKED none of it): refused before its
    approved window opens, after it ends, when the window can't be read, and when that window, or a run from now for
    the task's minutes when it has none, breaks the time rules (windows.rule_conflict), in the agency's zone
    (agency_zone)."""
    rules = workspace.read_rules(core.project_of(run_dir))
    wr = safety_rules.parse(rules).window
    zone = agency_zone(run_dir, rules)
    ref_now = (now or datetime.now(UTC)).astimezone(zone)  # zone None: the OS clock's
    blocked = blocked_ids(run_dir)
    want = None if given_ids is None else {workspace.flat(x) for x in given_ids}
    by_case = {cid: c for c in plan_file.entries(plan, "cases") if (cid := workspace.flat(c.get("id")))}
    off = approvals.read_only_ids(plan) | blocked
    out: list[LintItem] = []
    for item in approvals.carried(plan, given_ids, routes, held=blocked):
        if not _timed(item, wr):
            continue
        ids = [c for c in item.cases if c in by_case and c not in off and (want is None or c in want)]
        if said := _clock_said(item, [by_case[c] for c in ids], wr, ref_now):
            lines = ", ".join(map(str, wr.lines))
            out.append(
                plan_file.LintItem(
                    f"{', '.join(ids) or ', '.join(item.routes) or 'every page'} ({item.id}, a timed action): {said}"
                    + (f" (line {lines})" if lines and "qa-rules" in said else "")
                    + ": dispatch it inside the allowed time, or ask the user for a new window and write it in "
                    "the approval's `window` parameter",
                    "live check",
                    refuses=True,
                    cases=tuple(ids),
                )
            )
    return out


def audit_data(plan: JsonObj, run_dir: str | Path, case_ids: Iterable[str] | None = None) -> list[JsonObj]:
    """Structured live-check summary for `qa-mem plan-lint --json` and `format_audit`."""
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    blocked = blocked_ids(run_dir)
    out: list[JsonObj] = []
    for ev in evaluate(plan, run_dir, case_ids):
        cid = ev.item.case_id
        case = by_case.get(cid, {})
        out.append(
            {
                "case_id": cid,
                "index": ev.item.index,
                "route": ev.item.route,
                "check": ev.item.check,
                "expect": ev.item.expect,
                **({"tenant": ev.item.tenant} if ev.item.tenant else {}),
                "state": ev.state,
                "observed": ev.result.observed if ev.result else "",
                "checked_at": ev.result.checked_at if ev.result else "",
                "reason": ev.reason,
                "accepted_blocked": cid in blocked or _overridden(case),
            }
        )
    return out


def attempt_doc(run_dir: str | Path, slug: str, run_id: str | None = None) -> PrecheckDoc:
    """`.data/precheck.json` as the precheck attempt of `slug` reads it (`run_id`, its brief's when not given): a block
    an earlier attempt recorded is not this one's (found by the audit, #250: a re-dispatched precheck owed nothing after
    an expired session), so it reads `ok` with no block. The stop check's read, and teardown's."""
    doc = load(run_dir)
    rid = run_folder.brief_fields(run_dir, slug).run_id if run_id is None else run_id
    if doc.status != "blocked" or doc.block_run_id == workspace.flat(rid):
        return doc
    return core.replace(doc, status="ok", block_scope="", summary="", block_run_id="")


def owed_checks(run_dir: str | Path, slug: str) -> tuple[bool, list[str]]:
    """For `audit.owed` on a `--mode precheck` brief: `(blocked, todo_lines)`."""
    head = run_folder.brief_fields(run_dir, slug)
    doc = attempt_doc(run_dir, slug, head.run_id)
    if doc.status == "blocked":
        return True, []
    plan = plan_file.load(run_dir)
    if head.live_checks is not None:
        wanted = set(head.live_checks)
        expected = [c for c in plan_checks(plan) if not c.malformed and f"{c.case_id}#{c.index}" in wanted]
    else:
        routes = [head.route] if head.route else None
        case_ids = head.cases or None
        expected = [c for c in plan_checks(plan, case_ids=case_ids, routes=routes) if not c.malformed]
    dispatched_ts = run_folder.dispatched(run_dir, slug)
    by_key = {(r.case_id, r.index): r for r in doc.checks}
    todo: list[str] = []
    for item in expected:
        res = by_key.get((item.case_id, item.index))
        fresh = res is not None and (
            bool(head.run_id and res.run_id == head.run_id)
            or ((dt := _parse_utc(res.checked_at)) is not None and dt.timestamp() >= dispatched_ts - 2)
        )
        if not fresh:
            todo.append(
                f"record live check {item.case_id} #{item.index} ({core.short(item.check, 60)}): "
                f"`qa-mem precheck-record '{run_dir}' {item.case_id} {item.index} pass|fail|error --observed '<what you saw>'`"
            )
    return False, todo


def unresolved(plan: JsonObj, run_dir: str | Path, *, now: datetime | None = None) -> list[CheckEval]:
    """The live checks a resolution plan is drafted for: failed, errored or stale, of a case with no
    `precheck_override` and not recorded BLOCKED (`blocked_by: precheck`) in `.data/run-precheck.json`."""
    evals = evaluate(plan, run_dir, now=now)
    if not evals:
        return []
    by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
    already_blocked = blocked_ids(run_dir)
    return [
        ev
        for ev in evals
        if ev.state in ("fail", "error", "stale")
        and not _overridden(by_case.get(ev.item.case_id, {}))
        and ev.item.case_id not in already_blocked
    ]


# ---------- what a resolution plan leaves in .data/precheck.json ----------
def save_proposal(run: Path, blockers: list[JsonObj]) -> None:
    """Keep the resolution plans just shown (each blocker as `precheck-plans --json` prints it) as the ones
    `precheck-apply` applies, in place of any shown before; the recorded results stay as they are. An unreadable
    file is left as it is: nothing is stored (`unreadable_said`)."""
    with workspace.qa_out_lock(run):
        doc = load(run)
        if not doc.unreadable:
            _save_doc(run, core.replace(doc, proposal=list(blockers)))


def unreadable_said(run: Path, why: str) -> str:
    """What precheck-plans and precheck-apply say of an unreadable .data/precheck.json (`why`, its error), which
    neither replaces: the precheck runs again."""
    return (
        f"{run_folder.precheck(run)} is unreadable ({why}): run the precheck again "
        f"(`qa-mem dispatch '{run}' --route '<route>' --mode precheck`) to record its live checks afresh"
    )


def resolve_checks(run: Path, checks: Iterable[tuple[str, int]], note: str) -> None:
    """The picked plan resolved these checks (case id, index): each reads `pass`, `note` added to what it observed,
    its original `checked_at` kept so its freshness is still the precheck's."""
    targets = set(checks)
    with workspace.qa_out_lock(run):
        doc = load(run)
        updated = [
            core.replace(r, status="pass", observed=f"{r.observed} [resolved by {note}]")
            if (r.case_id, r.index) in targets
            else r
            for r in doc.checks
        ]
        _save_doc(
            run,
            PrecheckDoc(
                status="ok",
                block_scope="",
                summary="",
                build=doc.build,
                checks=updated,
                timezone=doc.timezone,
                proposal=doc.proposal,
            ),
        )
