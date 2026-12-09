"""Resolution plans (GLOSSARY: Resolution plan; ADR 0007), proposed once and applied as picked. After a failed, errored
or stale precheck, 2-4 complete plans per blocker, recommended first and the skip last (`propose`: what `qa-mem
precheck-plans` shows, saved in .data/precheck.json as the plans shown; `format_plans`, its table). The user's pick
applied (`apply`, `qa-mem precheck-apply`): the plans drafted again from the raw plan, the pick's window solved again
for the clock now and any other difference from the plan shown refused. A plan is a `ResolutionPlan`, its action one of
a closed set (`ACTIONS`); its plan.json edit goes through plan_file's one writer, each shape's edit its owner's
(approvals' item, plan_file's exclusion, precheck's results). Imports approvals, core, plan_file, precheck, run_folder,
safety_rules, scrub, windows and workspace."""

from __future__ import annotations

import re
from datetime import datetime

from . import approvals, core, plan_file, precheck, run_folder, safety_rules, scrub, windows, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Sequence
    from pathlib import Path

    from .approvals import ApprovalItem
    from .contracts import JsonObj
    from .precheck import CheckEval


ACTIONS = ("approve", "use_candidate", "recheck", "skip", "out_of_scope")  # what apply does with a picked plan
SKIP_LABEL = "Skip: run read-only, accept BLOCKED"
NO_WINDOW_LABEL = "n/a (saved-record change)"  # non-windowed config/record CRUD (GLOSSARY: Saved-record change)
NOT_WINDOW_GATED = "not window-gated"  # a blocker's window_reason when no plan of it needs a window

_ENTITY_HINT_RE = re.compile(
    r"qa-sdet-[\w.-]+|'([^']{2,60})'|\"([^\"]{2,60})\"|\b(?:device|receiver|group|tenant|schedule|task|zone|agency)"
    r"\s+[A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*\b",
    re.I,
)


@core.record
class ResolutionPlan:
    """One option of a blocker's question (GLOSSARY: Resolution plan). Its identity, what `apply` compares with the
    plan `precheck-plans` showed, is all of it but the clock's part (`_identity`): its action, target, parameters
    (`parameters`) and its blocker's cases, its approval but its id, and the words it was shown in; only its window is
    solved again."""

    id: str  # P1..P4: its place in its blocker's list
    label: str  # the question's option, `(Recommended)` on the recommended one
    recommended: bool  # the first plan, the one the question recommends
    summary: str  # the plan in one line: the option's description
    changes: str  # what it changes in the app, from -> to
    target: str  # the record it acts on
    window: str  # when: the window solved for the clock, or why none is needed
    baseline: str  # what is recorded before acting
    cleanup: str  # how it is undone
    residual_risk: str  # the risk it leaves
    unblocks: tuple[str, ...]  # the cases it lets run: none for skip and out_of_scope
    action: str  # one of ACTIONS: what apply does with it
    route: str = ""  # recheck: the page the read-only search runs on
    reason: str = ""  # out_of_scope: the reason its exclusions record
    approval_patch: JsonObj | None = None  # approve: the approval item it writes

    def parameters(self) -> dict[str, object]:
        """What it writes or runs with beside its target, its window left out: an approval's parameters, an
        out_of_scope's reason, a read-only search's page."""
        if self.approval_patch is not None:
            said = self.approval_patch.get("parameters")
            return {k: v for k, v in (said.items() if isinstance(said, dict) else ()) if not windows.is_window_param(k)}
        if self.action == "out_of_scope":
            return {"reason": self.reason}
        return {"route": self.route} if self.action == "recheck" else {}

    def to_json(self) -> JsonObj:
        """As `precheck-plans --json` prints it and .data/precheck.json keeps it."""
        out: JsonObj = {
            "id": self.id,
            "label": self.label,
            "recommended": self.recommended,
            "summary": self.summary,
            "changes": self.changes,
            "target": self.target,
            "window": self.window,
            "baseline": self.baseline,
            "cleanup": self.cleanup,
            "residual_risk": self.residual_risk,
            "unblocks": list(self.unblocks),
            "action": self.action,
        }
        if self.action == "recheck":
            out["route"] = self.route
        if self.action == "out_of_scope":
            out["reason"] = self.reason
        if self.approval_patch is not None:
            out["approval_patch"] = self.approval_patch
        return out

    @classmethod
    def from_json(cls, said: JsonObj) -> ResolutionPlan:
        """A plan as to_json wrote it (read leniently: a field of another type reads empty)."""
        patch = said.get("approval_patch")
        return cls(
            id=_str(said.get("id")),
            label=_str(said.get("label")),
            recommended=said.get("recommended") is True,
            summary=_str(said.get("summary")),
            changes=_str(said.get("changes")),
            target=_str(said.get("target")),
            window=_str(said.get("window")),
            baseline=_str(said.get("baseline")),
            cleanup=_str(said.get("cleanup")),
            residual_risk=_str(said.get("residual_risk")),
            unblocks=_strs(said.get("unblocks")),
            action=_str(said.get("action")),
            route=_str(said.get("route")),
            reason=_str(said.get("reason")),
            approval_patch=patch if isinstance(patch, dict) else None,
        )


@core.record
class Blocker:
    """One question: the failed, errored or stale live checks that share an approval item (or a case), and its plans."""

    blocker_id: str  # what precheck-apply is given: its first case's id, or its approval's when another starts there
    cases: tuple[str, ...]  # its cases, in the order their checks failed
    approval_id: str  # the approval item its checks share, or ''
    route: str  # the page its checks run on
    window_possible: bool  # a window was found, or none is needed
    window_reason: str  # the solver's explanation, or NOT_WINDOW_GATED
    checks: tuple[JsonObj, ...]  # each check: case_id, index, check, expect, state, observed
    plans: tuple[ResolutionPlan, ...]  # 2 to 4: the recommended first, the skip last

    def to_json(self) -> JsonObj:
        """As `precheck-plans --json` prints it and .data/precheck.json keeps it."""
        return {
            "blocker_id": self.blocker_id,
            "cases": list(self.cases),
            "approval_id": self.approval_id,
            "route": self.route,
            "window_possible": self.window_possible,
            "window_reason": self.window_reason,
            "checks": [dict(c) for c in self.checks],
            "plans": [p.to_json() for p in self.plans],
        }

    @classmethod
    def from_json(cls, said: JsonObj) -> Blocker:
        """A blocker as to_json wrote it (read leniently: a field of another type reads empty)."""
        return cls(
            blocker_id=_str(said.get("blocker_id")),
            cases=_strs(said.get("cases")),
            approval_id=_str(said.get("approval_id")),
            route=_str(said.get("route")),
            window_possible=said.get("window_possible") is True,
            window_reason=_str(said.get("window_reason")),
            checks=tuple(plan_file.entries(said, "checks")),
            plans=tuple(ResolutionPlan.from_json(p) for p in plan_file.entries(said, "plans")),
        )


def _str(v: object) -> str:
    return v if isinstance(v, str) else ""


def _strs(v: object) -> tuple[str, ...]:
    return tuple(x for x in v if isinstance(x, str)) if isinstance(v, list) else ()


# ---------- proposing
def propose(
    plan: JsonObj,
    run_dir: str | Path,
    *,
    now: datetime | None = None,
    rules: str | None = None,
    tz: str = "",
) -> list[Blocker]:
    """`qa-mem precheck-plans`: 2-4 complete resolution plans for every failed, errored or stale live check's blocker,
    each filling target, window, baseline, cleanup, changes, residual risk and unblocks with no blank parameter. They
    are saved in .data/precheck.json as the plans shown, in place of those shown before (nothing is saved in an
    unreadable one), and returned as shown (scrubbed). `rules`: qa-rules.md's text (read from the project when
    None); `tz`: the agency timezone (--tz)."""
    run = run_folder.require_dir(run_dir, "precheck-plans")
    shown = _as_shown(_draft(plan, run, now=now, rules=rules, tz=tz))
    precheck.save_proposal(run, [b.to_json() for b in shown])
    return shown


def _as_shown(blockers: Sequence[Blocker]) -> list[Blocker]:
    """The blockers as they are shown and saved: scrubbed."""
    return [Blocker.from_json(b) for b in scrub.redact_json([b.to_json() for b in blockers])]


def _draft(plan: JsonObj, run: Path, *, now: datetime | None, rules: str | None, tz: str) -> list[Blocker]:
    """Every blocker of the plan's failed, errored or stale live checks with its plans, the approval items and cases
    read from `plan` as given (scrubbed for precheck-plans, raw for apply's write) and its live checks from its
    scrubbed copy, as their results were recorded (precheck.unresolved)."""
    rule_text = workspace.read_rules(core.project_of(run)) if rules is None else rules
    zi = precheck.agency_zone(run, rule_text, tz)
    ref_now = now or datetime.now().astimezone()
    if zi is not None:
        ref_now = ref_now.astimezone(zi)
    failing = precheck.unresolved(scrub.redact_json(plan), run, now=ref_now)
    if not failing:
        return []
    plan_approvals = approvals.read(plan).items
    kinds = safety_rules.parse(rule_text)

    # Group failing checks by matching approval item (or case id when none) so one blocker = one question (C2)
    groups: dict[str, list[CheckEval]] = {}
    group_item: dict[str, ApprovalItem | None] = {}
    for ev in failing:
        cid = ev.item.case_id
        match = next(
            (
                it
                for it in plan_approvals
                if it.status != "declined"
                and (
                    cid in it.cases
                    or (not it.cases and it.routes and ev.item.route and workspace.covers(it.routes, [ev.item.route]))
                )
                and not approvals.is_read_only_target_scope(it, plan, kinds)
            ),
            None,
        )
        gkey = match.id if match else cid
        groups.setdefault(gkey, []).append(ev)
        group_item[gkey] = match

    blockers: list[Blocker] = []
    firsts = [evs[0].item.case_id for evs in groups.values()]
    for gkey, evs in groups.items():
        item = group_item[gkey]
        cases = list(dict.fromkeys(ev.item.case_id for ev in evs))
        win_ok, win_reason, plans = _plans_for(_Draft.of(plan, cases, evs, item, rule_text, ref_now))
        blockers.append(
            Blocker(
                # blockers that start with one case are told apart by their group's key, their approval's id
                blocker_id=cases[0] if firsts.count(cases[0]) == 1 else gkey,
                cases=tuple(cases),
                approval_id=item.id if item else "",
                route=next((ev.item.route for ev in evs if ev.item.route), ""),
                window_possible=win_ok,
                window_reason=win_reason,
                checks=tuple(
                    {
                        "case_id": ev.item.case_id,
                        "index": ev.item.index,
                        "check": ev.item.check,
                        "expect": ev.item.expect,
                        "state": ev.state,
                        "observed": ev.result.observed if ev.result else ev.reason,
                    }
                    for ev in evs
                ),
                plans=tuple(plans),
            )
        )
    return blockers


@core.record
class _Draft:
    """One blocker as its plans are drafted: what each of them reads."""

    plan: JsonObj  # the plan its approval items and cases are read from
    cases: list[str]  # its cases, its id first
    evals: Sequence[CheckEval]  # its failed, errored or stale checks
    item: ApprovalItem | None  # the approval item its checks share, or None
    route: str  # the page its checks run on
    observed: str  # what its checks found, joined
    candidates: list[str]  # the eligible records the prechecks named
    target: str  # the record its plans act on
    base_params: dict[str, str]  # its item's parameters as written
    kind: str  # the approval kind its plans write unless a plan says another
    action_summary: str  # what its item or its case does, in words
    minutes: int  # its task's window length (windows.task_minutes)
    windowed: bool  # it needs a window: a live device effect or a busy schedule
    read_only: bool  # no item and every case read-only: an eligible record is used, not approved
    rules: str  # qa-rules.md's text
    now: datetime  # the clock its window is solved for

    @classmethod
    def of(
        cls,
        plan: JsonObj,
        cases: list[str],
        evals: Sequence[CheckEval],
        item: ApprovalItem | None,
        rules: str,
        now: datetime,
    ) -> _Draft:
        by_case = {workspace.flat(c.get("id")): c for c in plan_file.entries(plan, "cases")}
        primary = by_case.get(cases[0], {})
        route = next((ev.item.route for ev in evals if ev.item.route), workspace.flat(primary.get("route")) or "/")
        target = _concrete_target(item, primary, evals, route)
        windowed = _is_window_blocker(evals, item)
        return cls(
            plan=plan,
            cases=cases,
            evals=evals,
            item=item,
            route=route,
            observed="; ".join(dict.fromkeys(ev.reason for ev in evals if ev.reason))
            or "precheck precondition not met",
            candidates=list(dict.fromkeys(c for ev in evals if ev.result for c in ev.result.candidates)),
            target=target,
            base_params=dict(item.parameters) if item else {},
            kind=(
                item.kind
                if (item and item.kind in approvals.ACTIVE_KINDS)
                else ("operational" if windowed else "data_change")
            ),
            action_summary=(item.summary if item and item.summary else workspace.flat(primary.get("title")))
            or f"Execute {', '.join(cases)} on {target}",
            minutes=_task_minutes(by_case, cases, item),
            windowed=windowed,
            read_only=item is None and all(approvals.case_is_read_only(by_case.get(cid, {})) for cid in cases),
            rules=rules,
            now=now,
        )


def _task_minutes(by_case: dict[str, JsonObj], cases: list[str], item: ApprovalItem | None) -> int:
    """The task's window length (windows.task_minutes) from its cases as the plan has them and its item's words."""
    found = [c for cid in cases if (c := by_case.get(cid))]
    said = [item.summary] if item and item.summary else []
    said += [part for c in found for part in (plan_file.text(c.get("title")), plan_file.text(c.get("steps")))]
    steps = max((len(plan_file.texts(c.get("steps"))) for c in found), default=0)
    return windows.task_minutes(len(cases), steps, " ".join(said))


def _is_window_blocker(evals: Sequence[CheckEval], item: ApprovalItem | None) -> bool:
    """True only when a live device effect or an observed due-during-run schedule conflict requires a time window
    (never for plain create/edit/delete of a saved record not due during the run)."""
    for ev in evals:
        if ev.result and ev.result.busy:
            return True
    obs_text = " ".join(ev.result.observed for ev in evals if ev.result and ev.result.observed)
    if obs_text and windows.names_busy_time(obs_text):
        return True
    check_text = " ".join(
        " ".join((ev.item.check, ev.item.expect, ev.result.observed if ev.result else "")) for ev in evals
    )
    if item is not None:
        item_text = " ".join((item.summary, item.target, check_text))
        if any(windows.is_window_param(k) for k in item.parameters) and not windows.is_non_due_saved_record_change(
            item_text
        ):
            return True
        if windows.is_live_device_effect(item_text):
            return True
    return windows.is_live_device_effect(check_text)


def _concrete_target(item: ApprovalItem | None, case: JsonObj, evals: Sequence[CheckEval], fallback_route: str) -> str:
    if (
        item
        and item.target
        and not approvals.is_placeholder(item.target)
        and not approvals.is_vague_target(item.target)
    ):
        return item.target
    pool = [
        *(ev.result.observed for ev in evals if ev.result),
        *(ev.item.check for ev in evals),
        workspace.flat(case.get("title")),
        *plan_file.texts(case.get("prerequisites")),
    ]
    for txt in pool:
        if m := _ENTITY_HINT_RE.search(txt):
            hit = next((g for g in m.groups() if g), m.group(0))
            cand = workspace.flat(hit)
            if cand and not approvals.is_placeholder(cand) and not approvals.is_vague_target(cand):
                return cand
    cid = workspace.flat(case.get("id")) or "TC-1"
    route = fallback_route or workspace.flat(case.get("route")) or "/"
    return f"Record on {route} ({cid})"


def _fill_parameters(
    base: dict[str, str],
    *,
    window: str,
    baseline: str,
    cleanup: str,
    target: str,
    extra: dict[str, str] | None = None,
    switch_target: bool = False,
) -> dict[str, str]:
    """Return a parameter map with every parameter a plan works out filled concretely: its window, baseline, cleanup,
    target and tenant. Window keys are always updated to `window`; when `switch_target` is True, target/baseline/cleanup
    keys are also overwritten so stale values from an earlier target never remain. Any other parameter (one the rule
    requires, `approver`) is kept as written, blank or a placeholder left so: the dispatch gate asks the user for it
    (found by the audit: a made-up `Specified by approved resolution plan` the table never showed passed the gate)."""
    out = dict(base)
    if extra:
        out.update({k: v for k, v in extra.items() if v})
    for k, v in list(out.items()):
        kl = k.lower()
        if windows.is_window_param(kl):
            out[k] = window
            continue
        missing = not v or approvals.is_placeholder(v)
        if "baseline" in kl:
            if missing or switch_target:
                out[k] = baseline
        elif any(w in kl for w in ("cleanup", "restore", "revert", "rollback")):
            if missing or switch_target:
                out[k] = cleanup
        elif any(w in kl for w in ("target", "device", "record", "schedule", "task")):
            if missing or switch_target:
                out[k] = target
        elif missing and any(w in kl for w in ("tenant", "group")):
            out[k] = target
    if not any("baseline" in k.lower() for k in out):
        out["baseline"] = baseline
    if not any(w in k.lower() for k in out for w in ("cleanup", "restore", "revert", "rollback")):
        out["cleanup"] = cleanup
    return out


def _window_extra(d: _Draft, window: str) -> dict[str, str] | None:
    """A `window` parameter for an item that has none."""
    return None if any(windows.is_window_param(k) for k in d.base_params) else {"window": window}


def _next_apr_id(plan: JsonObj) -> str:
    used = {int(m.group(1)) for item in approvals.read(plan).items if (m := re.fullmatch(r"APR-(\d+)", item.id, re.I))}
    n = 1
    while n in used:
        n += 1
    return f"APR-{n}"


def _approval_patch(d: _Draft, *, kind: str, summary: str, target: str, parameters: dict[str, str]) -> JsonObj:
    """The approval item a plan writes, approved: its blocker's item, or a new id for none, or for an item that names
    cases beyond the blocker's (#172: a pick for one case is no decision about the others, so their item, and the
    picked case's own approval of it, are left as the user decided them)."""
    shared = d.item is not None and bool(set(d.item.cases) - set(d.cases))
    return {
        "id": d.item.id if d.item and not shared else _next_apr_id(d.plan),
        "kind": kind if kind in approvals.ACTIVE_KINDS else "operational",
        "summary": summary,
        "target": target,
        "cases": list(d.cases),
        "parameters": parameters,
        "rule": d.item.rule if d.item else "",
        "status": "approved",
    }


def _solve(d: _Draft) -> tuple[str | None, str]:
    """The blocker's window: the earliest, shortest conflict-free one for its task (windows.compute_window)."""
    seen = [windows.Seen(busy=r.busy, observed=r.observed) for ev in d.evals if (r := ev.result)]
    return windows.compute_window(seen, d.rules, now=d.now, duration_min=d.minutes)


# ---------- the plans of one blocker, by its kind
def _plans_for(d: _Draft) -> tuple[bool, str, list[ResolutionPlan]]:
    """2-4 concrete plans for one blocker, recommended first and the skip last; whether a window was found (or none is
    needed), and why. Every check stale: check again. A saved-record change: an eligible record or a fixture. A live
    device effect or a busy schedule: the earliest free window, or, when none is possible, a paused task."""
    if all(ev.state == "stale" for ev in d.evals):
        return _stale_plans(d)
    if not d.windowed:
        return True, NOT_WINDOW_GATED, _record_plans(d)
    win, why = _solve(d)
    if win is not None:
        return True, why, _window_plans(d, win, why)
    return False, why, _no_window_plans(d, why)


def _stale_plans(d: _Draft) -> tuple[bool, str, list[ResolutionPlan]]:
    """Every check stale: run the read-only precheck again (aiming at the earliest free window when one is needed)."""
    win, why = _solve(d) if d.windowed else ("", "")
    summary = f"Re-run read-only precheck on {d.route}" + (
        f" and target earliest free window {win}" if win else " to refresh stale state"
    )
    plans = [_recheck("P1", d, True, summary, "Re-run read-only precheck"), _skip("P2", d)]
    return bool(win or not d.windowed), (why or "stale precheck"), plans


def _window_plans(d: _Draft, win: str, why: str) -> list[ResolutionPlan]:
    """A free window found: run in it; or use an idle alternate record in it, else pause the blocking task now."""
    cases = ", ".join(d.cases)
    baseline = f"Record current group, enabled state, and scheduled tasks on {d.target} before editing"
    cleanup = (
        next((v for k, v in d.base_params.items() if "cleanup" in k.lower() and not approvals.is_placeholder(v)), "")
        or f"Restore {d.target} to recorded baseline immediately after {cases} completes"
    )
    params = _fill_parameters(
        d.base_params, window=win, baseline=baseline, cleanup=cleanup, target=d.target, extra=_window_extra(d, win)
    )
    p1 = ResolutionPlan(
        id="P1",
        label=f"Run in earliest free window ({win}) (Recommended)",
        recommended=True,
        summary=f"Run {cases} on {d.target} during {win} ({why})",
        changes=f"{d.action_summary} on {d.target} during {win}, then revert to baseline",
        target=d.target,
        window=win,
        baseline=baseline,
        cleanup=cleanup,
        residual_risk=(
            f"Medium: {why.split('warning: ', 1)[1]}"
            if "warning: " in why
            else "Low: window avoids every observed scheduled task and respects project time rules"
        ),
        unblocks=tuple(d.cases),
        action="approve",
        approval_patch=_approval_patch(d, kind=d.kind, summary=d.action_summary, target=d.target, parameters=params),
    )
    p2 = _alternate_in_window(d, win) if d.candidates else _pause_in_window(d, win)
    return [p1, p2, _skip("P3", d)]


def _alternate_in_window(d: _Draft, win: str) -> ResolutionPlan:
    alt = d.candidates[0]
    alt_base = f"Record current state of {alt} before acting"
    alt_clean = f"Restore {alt} to recorded baseline after {', '.join(d.cases)} completes"
    alt_params = _fill_parameters(
        d.base_params,
        window=win,
        baseline=alt_base,
        cleanup=alt_clean,
        target=alt,
        extra=_window_extra(d, win),
        switch_target=True,
    )
    return ResolutionPlan(
        id="P2",
        label=f"Use alternate idle record ({core.short(alt, 40)})",
        recommended=False,
        summary=f"Switch target to eligible record {alt} during {win}",
        changes=f"{d.action_summary} on {alt} instead of {d.target}, then revert",
        target=alt,
        window=win,
        baseline=alt_base,
        cleanup=alt_clean,
        residual_risk="Low: alternate record verified idle by precheck",
        unblocks=tuple(d.cases),
        action="approve",
        approval_patch=_approval_patch(
            d, kind=d.kind, summary=f"{d.action_summary} (using {alt})", target=alt, parameters=alt_params
        ),
    )


def _now_or_allowed(d: _Draft, said: str) -> str:
    """A plan's window that needs no free time (a paused task, a task-free record): `said`, run at once, or, under
    qa-rules.md's time rules, the earliest window they allow, busy times left out: a real window the dispatch gate
    checks (found by the audit: "execute immediately" was recommended at a time the rules forbid, then refused)."""
    if not safety_rules.parse(d.rules).window.lines:
        return said
    return windows.compute_window([], d.rules, now=d.now, duration_min=d.minutes)[0] or said


def _pause_in_window(d: _Draft, win: str) -> ResolutionPlan:
    cases = ", ".join(d.cases)
    pause_base = f"Record blocking task enabled flag, cadence, and {d.target} state before test"
    pause_clean = f"Re-enable blocking task (enabled: false -> true), restore {d.target} to baseline, reload to verify"
    pause_win = _now_or_allowed(d, f"immediate {d.minutes}-min run while blocking task paused")
    extra = {
        "blocking_task_change": "enabled: true -> false during test, restore false -> true",
        **(_window_extra(d, pause_win) or {}),
    }
    pause_params = _fill_parameters(
        d.base_params, window=pause_win, baseline=pause_base, cleanup=pause_clean, target=d.target, extra=extra
    )
    return ResolutionPlan(
        id="P2",
        label="Temporarily pause blocking task with restore",
        recommended=False,
        summary=(
            f"Disable blocking scheduled task (enabled: true -> false), run {cases}, then restore (alt free slot: {win})"
        ),
        changes=f"Blocking task on {d.target}: enabled true -> false before test; {d.action_summary}; restore false -> true",
        target=d.target,
        window=pause_win,
        baseline=pause_base,
        cleanup=pause_clean,
        residual_risk="Medium: blocking task is paused briefly; missed cleanup would leave it disabled",
        unblocks=tuple(d.cases),
        action="approve",
        approval_patch=_approval_patch(
            d,
            kind="operational",
            summary=f"Temporarily pause blocking task and {d.action_summary}",
            target=d.target,
            parameters=pause_params,
        ),
    )


def _no_window_plans(d: _Draft, why: str) -> list[ResolutionPlan]:
    """An always-due or all-day conflict, no task-free window possible (C3): pause the blocking task with restore; or a
    task-free alternate record, else a free read-only search for one; or out of scope; or skip."""
    pause_base = f"Record blocking schedule/task id, enabled flag, cadence, and {d.target} state before edit"
    pause_clean = (
        f"Re-enable blocking schedule/task (enabled: false -> true), restore {d.target} to baseline, and verify reload"
    )
    pause_win = _now_or_allowed(
        d, f"none possible; execute immediately for {d.minutes} min while blocking task is paused"
    )
    extra = {
        "blocking_task_change": "enabled: true -> false before test, restore false -> true after test",
        **(_window_extra(d, pause_win) or {}),
    }
    pause_params = _fill_parameters(
        d.base_params, window=pause_win, baseline=pause_base, cleanup=pause_clean, target=d.target, extra=extra
    )
    p1 = ResolutionPlan(
        id="P1",
        label="Temporarily disable blocking task with restore (Recommended)",
        recommended=True,
        summary=(
            f"Pause the blocking task on {d.target} (enabled: true -> false), run {', '.join(d.cases)}, restore immediately"
        ),
        changes=f"Blocking task on {d.target}: enabled true -> false; {d.action_summary}; restore enabled false -> true",
        target=d.target,
        window=pause_win,
        baseline=pause_base,
        cleanup=pause_clean,
        residual_risk=f"Medium: blocking task is paused during the {d.minutes}-min test; verify re-enable on cleanup",
        unblocks=tuple(d.cases),
        action="approve",
        approval_patch=_approval_patch(
            d,
            kind="operational",
            summary=f"Temporarily disable always-due task on {d.target} and {d.action_summary}",
            target=d.target,
            parameters=pause_params,
        ),
    )
    p2 = (
        _task_free_alternate(d)
        if d.candidates
        else _recheck(
            "P2",
            d,
            False,
            f"Search other records/tenants read-only (free per ADR 0007) for a task-free eligible target on {d.route}",
            "Read-only search for another eligible record",
        )
    )
    return [p1, p2, _out_of_scope("P3", d, why), _skip("P4", d)]


def _task_free_alternate(d: _Draft) -> ResolutionPlan:
    alt = d.candidates[0]
    alt_base = f"Record current state of {alt} before acting"
    alt_clean = f"Restore {alt} to recorded baseline after {', '.join(d.cases)} completes"
    alt_win = _now_or_allowed(d, f"immediate {d.minutes}-min run on task-free candidate {alt}")
    alt_params = _fill_parameters(
        d.base_params,
        window=alt_win,
        baseline=alt_base,
        cleanup=alt_clean,
        target=alt,
        extra=_window_extra(d, alt_win),
        switch_target=True,
    )
    return ResolutionPlan(
        id="P2",
        label=f"Switch to eligible task-free record ({core.short(alt, 38)})",
        recommended=False,
        summary=f"Run {', '.join(d.cases)} against eligible candidate {alt} (no always-due conflict)",
        changes=f"{d.action_summary} on {alt} instead of {d.target}, then restore baseline",
        target=alt,
        window=alt_win,
        baseline=alt_base,
        cleanup=alt_clean,
        residual_risk="Low: candidate record avoids the always-due schedule",
        unblocks=tuple(d.cases),
        action="approve",
        approval_patch=_approval_patch(
            d, kind=d.kind, summary=f"{d.action_summary} (on {alt})", target=alt, parameters=alt_params
        ),
    )


def _record_plans(d: _Draft) -> list[ResolutionPlan]:
    """No window needed (a missing eligible record, a protocol or capability mismatch, absent live data): an eligible
    record the precheck found, else a free read-only search for one; a temporary fixture; out of scope; skip."""
    cases = ", ".join(d.cases)
    non_win_base = {k: v for k, v in d.base_params.items() if not windows.is_window_param(k)}  # no blank window
    fixture = f"qa-sdet-{d.cases[0].lower()}-setup"
    fix_target = f"{fixture} on {d.route}"
    fix_base = f"Confirm {fixture} does not exist on {d.route} before creation"
    fix_clean = f"Delete temporary record {fixture} on {d.route} and verify removal after {cases}"
    fix_params = _fill_parameters(
        non_win_base,
        window=NO_WINDOW_LABEL,
        baseline=fix_base,
        cleanup=fix_clean,
        target=fix_target,
        switch_target=True,
    )
    fixture_plan = ResolutionPlan(
        id="P2",
        label=f"Create temporary fixture ({fixture}) with cleanup",
        recommended=False,
        summary=f"Create temporary {fixture} on {d.route} to satisfy precondition, run {cases}, then delete it",
        changes=f"Create temporary record {fixture} on {d.route} (absent -> created -> deleted on cleanup)",
        target=fix_target,
        window=NO_WINDOW_LABEL,
        baseline=fix_base,
        cleanup=fix_clean,
        residual_risk="Low-medium: temporary qa-sdet- record exists briefly during the test and is deleted on cleanup",
        unblocks=tuple(d.cases),
        action="approve",
        approval_patch=_approval_patch(
            d,
            kind="data_change",
            summary=f"Create and clean up temporary fixture {fixture} on {d.route} for {cases}",
            target=fix_target,
            parameters=fix_params,
        ),
    )
    p1 = (
        _eligible_record(d, non_win_base)
        if d.candidates
        else _recheck(
            "P1",
            d,
            True,
            f"Run read-only search across tenants/pages (free per ADR 0007) to locate an eligible record for {cases}",
            "Read-only search for an eligible record",
        )
    )
    return [p1, fixture_plan, _out_of_scope("P3", d, d.observed), _skip("P4", d)]


def _eligible_record(d: _Draft, non_win_base: dict[str, str]) -> ResolutionPlan:
    """The eligible record the precheck found: used as it is by a read-only case, else approved with a restore."""
    cases = ", ".join(d.cases)
    alt = d.candidates[0]
    alt_base = f"Record existing fields of {alt} before running {cases}"
    alt_clean = "None required (read-only)" if d.read_only else f"Restore {alt} to recorded baseline after {cases}"
    return ResolutionPlan(
        id="P1",
        label=f"Use eligible record ({core.short(alt, 42)}) (Recommended)",
        recommended=True,
        summary=f"Run {cases} using eligible record {alt} found by precheck",
        changes="None (read-only check on eligible record)"
        if d.read_only
        else f"{d.action_summary} on {alt}, then revert",
        target=alt,
        window="immediate (read-only)" if d.read_only else NO_WINDOW_LABEL,
        baseline=alt_base,
        cleanup=alt_clean,
        residual_risk="Low: record verified eligible by precheck",
        unblocks=tuple(d.cases),
        action="use_candidate" if d.read_only else "approve",
        approval_patch=None
        if d.read_only
        else _approval_patch(
            d,
            kind=d.kind,
            summary=f"{d.action_summary} (on {alt})",
            target=alt,
            parameters=_fill_parameters(
                non_win_base,
                window=NO_WINDOW_LABEL,
                baseline=alt_base,
                cleanup=alt_clean,
                target=alt,
                switch_target=True,
            ),
        ),
    )


def _skip(pid: str, d: _Draft) -> ResolutionPlan:
    cases = ", ".join(d.cases)
    return ResolutionPlan(
        id=pid,
        label=SKIP_LABEL,
        recommended=False,
        summary=f"Record {cases} BLOCKED (blocked_by: precheck) without running writes",
        changes="None (read-only; no writes performed)",
        target=d.target,
        window="n/a (skipped)",
        baseline="None required (no state changed)",
        cleanup="None required",
        residual_risk=f"Low operational risk; {cases} stays unverified ({core.short(d.observed, 80)})",
        unblocks=(),
        action="skip",
    )


def _out_of_scope(pid: str, d: _Draft, reason: str) -> ResolutionPlan:
    cases = ", ".join(d.cases)
    return ResolutionPlan(
        id=pid,
        label="Mark out of scope (environment blocked)",
        recommended=False,
        summary=f"Move {cases} to out_of_scope with precheck evidence ({core.short(reason, 60)})",
        changes="None in app; record out_of_scope reason and user exclusion in plan.json",
        target=d.target,
        window="n/a (out of scope)",
        baseline="Precheck observation recorded as exclusion evidence",
        cleanup="None required",
        residual_risk=f"AC coverage reduced (verdict capped at PASS WITH NOTES); {cases} not tested",
        unblocks=(),
        action="out_of_scope",
        reason=reason,
    )


def _recheck(pid: str, d: _Draft, recommended: bool, summary: str, label: str) -> ResolutionPlan:
    return ResolutionPlan(
        id=pid,
        label=f"{label} (Recommended)" if recommended else label,
        recommended=recommended,
        summary=summary,
        changes="None (read-only search across tenants/records; free per ADR 0007)",
        target=f"Eligible record discovered on {d.route}",
        window="immediate (read-only)",
        baseline="Capture eligible record id, protocol/capability, and schedule state during read-only search",
        cleanup="None required (read-only)",
        residual_risk="Low: read-only search makes no writes; may still find zero eligible records",
        unblocks=tuple(d.cases),
        action="recheck",
        route=d.route,
    )


# ---------- the table
def format_plans(blockers: Sequence[Blocker], run_dir: str | Path = "") -> str:
    """Format resolution plans as a Markdown table per blocker to print above AskUserQuestion / qa_ask (C2)."""
    if not blockers:
        return "No failed or stale precheck blockers to resolve."
    parts: list[str] = []
    for b in blockers:
        cases = ", ".join(b.cases)
        obs = "; ".join(dict.fromkeys(c["observed"] for c in b.checks if c.get("observed")))
        head = f"### Blocker: {cases}" + (f" ({b.route})" if b.route else "")
        lines = [head, f"- **Precheck found:** {obs}"]
        if b.window_reason and b.window_reason != NOT_WINDOW_GATED:
            lines.append(f"- **Window check:** {b.window_reason}")
        lines.append("")
        lines.append(
            "| Plan | Changes (from -> to) | Target | Window | Baseline | Cleanup / restore | Residual risk | Unblocks |"
        )
        lines.append("|---|---|---|---|---|---|---|---|")
        for p in b.plans:
            unblocks = ", ".join(p.unblocks) if p.unblocks else "none"
            cells = [
                f"{p.id}: {p.label}",
                p.changes,
                p.target,
                p.window,
                p.baseline,
                p.cleanup,
                p.residual_risk,
                unblocks,
            ]
            lines.append("| " + " | ".join(str(c).replace("|", "\\|") for c in cells) + " |")
        if run_dir:
            lines.append("")
            lines.append(f"Apply choice with: `qa-mem precheck-apply '{run_dir}' {b.blocker_id} <P1..P{len(b.plans)}>`")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


# ---------- applying the pick
@core.record
class _Pick:
    """The pick as apply finds it once the plans are drafted again: how it is now (drafted from the raw plan, what is
    written; and as shown, what is said), or why it is refused."""

    shown: list[Blocker]  # the plans as precheck-plans would show them now
    refusal: str  # why the pick is refused, '' when it is applied
    blocker: Blocker | None = None  # its blocker, drafted from the raw plan
    plan: ResolutionPlan | None = None  # the plan, drafted from the raw plan: what is written
    said: ResolutionPlan | None = None  # the plan as shown now: what the output says
    label: str = ""  # out_of_scope: the ACs (else the cases) moved, as the edit gives them
    reviewed: bool = False  # approve: the approvals block is reviewed after the edit


@core.record
class _Found:
    """A pick looked up among blockers (`_find`)."""

    blocker: Blocker | None  # the blocker `precheck-apply` was given, None when it names none or several
    plan: ResolutionPlan | None  # its plan of the id given, None when it has none
    several: tuple[str, ...] = ()  # the ids of the blockers holding a case that is no blocker's id, when 2 or more


def _find(blockers: Sequence[Blocker], cid: str, pid: str) -> _Found:
    """The blocker `cid` names and its plan `pid`: the blocker whose id it is, else the one blocker holding case
    `cid`; none when no blocker holds it, or when several do or share the id (`several`, their ids to choose from)."""
    holding = [b for b in blockers if b.blocker_id == cid] or [b for b in blockers if cid in b.cases]
    if len(holding) > 1:  # several hold the case, or (plans stored by an older version) share the id
        return _Found(None, None, tuple(b.blocker_id for b in holding))
    b = holding[0] if holding else None
    return _Found(b, next((p for p in b.plans if p.id.upper() == pid), None) if b else None)


def _several_said(cid: str, ids: Sequence[str]) -> str:
    return f"{cid} is a case of several blockers: give one of their ids ({', '.join(ids)})"


def apply(
    run_dir: str | Path,
    case_id: str,
    plan_id: str,
    *,
    now: datetime | None = None,
    rules: str | None = None,
    tz: str = "",
) -> str:
    """`qa-mem precheck-apply`: apply the plan `precheck-plans` showed as `plan_id` for the blocker `case_id` names
    (`_find`: its id, else the one blocker holding that case) directly to plan.json (and the precheck results) so
    dispatch needs no further question (C4). The plans are drafted again from the raw plan under plan.json's lock: the
    pick's window is solved for the clock now (the output says when it moved); a pick that differs from the plan shown
    in anything else (`_identity`), or whose blocker is gone, is refused, plan.json left as it is, and the plans as
    they are now are printed and saved as the ones shown. Refused too: an unreadable .data/precheck.json (never
    replaced), no plans shown yet, a case of several blockers, or a pick they did not show."""
    run = run_folder.require_dir(run_dir, "precheck-apply")
    cid = workspace.flat(case_id)
    pid = workspace.flat(plan_id).upper()
    if not cid or not pid:
        raise core.BadInput("precheck-apply: give <case-id> and <plan-id> (e.g. TC-1 P1)")
    doc = precheck.load(run)
    if doc.unreadable:
        raise core.BadInput(f"precheck-apply: {precheck.unreadable_said(run, doc.unreadable)}")
    stored = doc.proposal
    if stored is None:
        raise core.BadInput(
            f"precheck-apply: no plans were proposed for this run folder: run `qa-mem precheck-plans '{run}'` first"
        )
    found = _find([Blocker.from_json(b) for b in stored], cid, pid)
    shown_b, shown_p = found.blocker, found.plan
    if found.several:
        raise core.BadInput(f"precheck-apply: {_several_said(cid, found.several)}, as precheck-plans showed them")
    if shown_b is None:
        raise core.BadInput(
            f"precheck-apply: precheck-plans showed no blocker for {cid}: run `qa-mem precheck-plans '{run}'` to see "
            "the current ones"
        )
    if shown_p is None:
        raise core.BadInput(
            f"precheck-apply: precheck-plans showed no {pid} for {cid} (it showed {', '.join(p.id for p in shown_b.plans)})"
        )
    picks: list[_Pick] = []

    def change(raw: JsonObj) -> bool:
        pick = _repick(_draft(raw, run, now=now, rules=rules, tz=tz), (shown_b, shown_p), cid, pid)
        picks.append(pick)
        return not pick.refusal and _edit(raw, run, pick)

    plan_file.edit(run, change)
    if not picks:
        raise core.BadInput(f"precheck-apply: {run_folder.plan(run)} is missing or no JSON object")
    pick = picks[0]
    if pick.refusal:
        precheck.save_proposal(run, [b.to_json() for b in pick.shown])
        raise core.BadInput(f"{pick.refusal}\n\n{format_plans(pick.shown, run)}")
    return _applied(run, pick, cid, shown_p)


def _repick(fresh: list[Blocker], shown: tuple[Blocker, ResolutionPlan], cid: str, pid: str) -> _Pick:
    """The pick among the plans drafted again: the same plan as shown but for its window, or a refusal."""
    now_shown = _as_shown(fresh)
    now, raw = _find(now_shown, cid, pid), _find(fresh, cid, pid)
    now_b, now_p, raw_b, raw_p = now.blocker, now.plan, raw.blocker, raw.plan
    head = f"precheck-apply: {cid} {pid} is not the plan precheck-plans showed"
    if now.several or raw.several:
        why = _several_said(cid, now.several or raw.several)
    elif now_b is None or raw_b is None:
        why = f"its blocker is gone: {cid} has no failed or stale live check now"
    elif now_p is None or raw_p is None:
        why = f"its blocker has no {pid} now"
    else:
        then_said, now_said = _identity(*shown), _identity(now_b, now_p)
        differ = [k for k in dict.fromkeys([*then_said, *now_said]) if then_said.get(k) != now_said.get(k)]
        if not differ:
            return _Pick(shown=now_shown, refusal="", blocker=raw_b, plan=raw_p, said=now_p)
        why = f"{', '.join([k for k in differ if k in _IDENTITY] or differ)} changed"
    return _Pick(shown=now_shown, refusal=f"{head} ({why}). The plans now, saved as the ones shown; ask again:")


_IDENTITY = ("action", "target", "parameters", "cases")  # what a refusal names first when it changed
_WINDOW_SAID = "<window>"  # a window's text in the words compared


def _identity(b: Blocker, p: ResolutionPlan) -> dict[str, object]:
    """What `apply` compares of a plan with the one `precheck-plans` showed, both scrubbed, by the name a refusal
    gives it: all it writes (its action, target, parameters and blocker's cases; its approval's other fields; an
    out_of_scope's reason, a read-only search's page) but its window and its approval's id, and every word it was
    shown in, any window of its blocker's plans in them read as one (`_WINDOW_SAID`)."""
    wins = sorted({q.window for q in b.plans if q.window}, key=len, reverse=True)

    def unwindowed(v: object) -> object:
        if isinstance(v, str):
            for w in wins:
                v = v.replace(w, _WINDOW_SAID)
            return v
        return [unwindowed(x) for x in v] if isinstance(v, list) else v

    patch = p.approval_patch or {}
    shown = p.to_json()
    return {
        "action": p.action,
        "target": p.target,
        "parameters": p.parameters(),
        "cases": b.cases,
        **{f"approval {k}": v for k, v in patch.items() if k not in ("id", "parameters")},
        **{k: unwindowed(v) for k, v in shown.items() if k not in ("id", "window", "approval_patch", *_IDENTITY)},
    }


def _edit(raw: JsonObj, run: Path, pick: _Pick) -> bool:
    """The picked plan's edit of the raw plan, each shape by its owner; whether it changed plan.json."""
    blocker, plan = pick.blocker, pick.plan
    assert blocker is not None and plan is not None  # noqa: S101 - _repick gives both to a pick it does not refuse
    cases = list(blocker.cases)
    if plan.action == "recheck":
        return False
    if plan.action == "skip":
        # first, as before the plan's edit: a case precheck-block refuses leaves plan.json as it was
        for c in cases:
            precheck.block_case(run, c, _observed(blocker))
        for case in plan_file.entries(raw, "cases"):
            if workspace.flat(case.get("id")) in cases:
                case["precheck_override"] = precheck.OVERRIDE_ACCEPT_BLOCKED
        approvals.decline_for_cases(raw, cases)
        return True
    if plan.action == "out_of_scope":
        reason = workspace.flat(plan.reason) or "precheck precondition unsatisfied"
        pick.label = plan_file.move_out_of_scope(raw, cases, reason, f"precheck {plan.id}")
        approvals.decline_for_cases(raw, cases)
        return True
    if plan.action == "use_candidate":
        note = f"Precheck target selected ({plan.id}): {plan.target}"
        for case in plan_file.entries(raw, "cases"):
            if workspace.flat(case.get("id")) in cases:
                prev = workspace.flat(case.get("notes"))
                case["notes"] = f"{prev}; {note}" if prev else note
        approvals.mark_reviewed_if_clear(raw)
        return True
    if plan.action != "approve" or plan.approval_patch is None:
        raise core.BadInput(f"precheck-apply: {plan.id} has no action precheck-apply knows ({plan.action!r})")
    # fill the approval item and mark reviewed only if no sibling pending item remains
    approvals.upsert_item(raw, plan.approval_patch, reviewed=False)
    approvals.mark_reviewed_if_clear(raw)
    pick.reviewed = approvals.read(raw).reviewed is True
    return True


def _observed(blocker: Blocker) -> str:
    return "; ".join(dict.fromkeys(c["observed"] for c in blocker.checks if c.get("observed")))


def _applied(run: Path, pick: _Pick, cid: str, shown: ResolutionPlan) -> str:
    """After plan.json's edit: the precheck results the pick resolved, the cases it unblocks, and what it did."""
    blocker, plan, said = pick.blocker, pick.plan, pick.said
    assert blocker is not None and plan is not None and said is not None  # noqa: S101 - an applied pick has all three
    cases = list(blocker.cases)
    moved = (
        f"; the window moved since precheck-plans showed it: {shown.window} -> {said.window}"
        if said.window != shown.window
        else ""
    )
    if plan.action == "recheck":
        route = said.route or blocker.route or "<route>"
        return (
            f"precheck-apply: {cid} {plan.id} selected (read-only search); run "
            f"`qa-mem dispatch '{run}' --route '{route}' --mode precheck` to discover an eligible target, then re-run "
            f"`qa-mem precheck-plans '{run}'`{moved}"
        )
    if plan.action == "skip":
        return (
            f"precheck-apply: {cid} {plan.id} skipped; recorded BLOCKED (blocked_by: precheck) for {', '.join(cases)}"
            f"{moved}"
        )
    if plan.action in ("use_candidate", "approve"):
        precheck.resolve_checks(run, ((c["case_id"], c["index"]) for c in blocker.checks), f"{plan.id}: {said.summary}")
    precheck.unblock_cases(run, cases)
    if plan.action == "out_of_scope":
        reason = workspace.flat(said.reason) or "precheck precondition unsatisfied"
        return f"precheck-apply: {cid} {plan.id} marked out_of_scope ({pick.label}: {reason}){moved}"
    if plan.action == "use_candidate":
        return f"precheck-apply: {cid} {plan.id} selected eligible read-only target '{said.target}'{moved}"
    patch = said.approval_patch or {}
    return (
        f"precheck-apply: {cid} {plan.id} applied to {patch.get('id')} (target='{patch.get('target')}', "
        f"window='{said.window}', reviewed={'true' if pick.reviewed else 'false'}){moved}"
    )
