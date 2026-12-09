"""Resolution plans (resolution_plans), proposed once and applied as picked (#162): after a failed or stale precheck,
2-4 complete plans per blocker with zero blank parameters, the earliest, shortest window within qa-rules.md for a live
device effect, `no window possible` with concrete alternatives for an always-due conflict, the skip option last; what
`precheck-plans` showed is saved in .data/precheck.json, and `precheck-apply` applies that plan or refuses: it re-solves
only the window and says when it moved. Its plan.json edit goes through plan_file's one raw writer."""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime

from test_precheck import _ticket_plan

from support import ROOT, MemBase, cli

from qa_sdet import (
    approvals,
    core,
    impact_map,
    plan_file,
    plan_lint,
    precheck,
    report,
    resolution_plans,
    run_folder,
    windows,
)


def _check_like(patch):
    """The plan lint's `reads like a live check` warnings for a resolution plan's approval patch."""
    item = {"id": "APR-1", "kind": "operational", "summary": "Resolution", "target": patch["target"],
            "cases": ["TC-1"], "parameters": patch["parameters"], "status": "pending"}  # fmt: skip
    plan = _ticket_plan([{}], items=[item], reviewed=False)
    return [w for w in plan_lint.approval_warnings(plan) if "reads like a live check" in w]


def _pin_checked_at(run, when="2026-12-08T10:00:00Z"):
    """Every recorded result checked at `when`, so a fixed clock reads them as it would have then."""
    raw = json.loads(run_folder.precheck(run).read_text())
    for c in raw["checks"]:
        c["checked_at"] = when
    run_folder.precheck(run).write_text(json.dumps(raw))


def _json(blockers):
    return [b.to_json() for b in blockers]


class Base(MemBase):
    def _make_run(self, key: str, plan: dict):
        run = self.proj / "qa-out" / "tickets" / key
        run_folder.data(run).mkdir(parents=True, exist_ok=True)
        run_folder.plan(run).write_text(json.dumps(plan, indent=1))
        return run

    def _fail(self, run, observed, case_id="TC-1", **kw):
        precheck.record_check(
            run, precheck.RecordInput(case_id=case_id, index=1, status="fail", observed=observed, **kw)
        )


class Proposals(Base):
    def test_failed_window_precheck_proposes_complete_plans_and_apply_unblocks_dispatch(self):
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Move Device-101 to temp group during task-free window",
            "target": "Device-101",
            "cases": ["TC-1"],
            "parameters": {"window": "", "baseline": "TBD", "cleanup": "<fill in>"},
            "status": "pending",
        }
        plan = _ticket_plan(
            [
                {
                    "route": "/schedules",
                    "prerequisites": "No scheduled task due on Device-101 during window",
                    "steps": ["Move Device-101 into temp group", "Save", "Restore"],
                    "live_checks": [
                        {
                            "route": "/schedules",
                            "check": "Check scheduled tasks on Device-101",
                            "expect": "0 tasks due in window",
                        }
                    ],
                }
            ],
            items=[apr],
            reviewed=False,
        )
        run = self._make_run("PROJ-910-window", plan)
        fixed_now = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
        self._fail(run, "Recurring task due 10:00-10:30 UTC on Device-101", busy=("2026-12-08 10:00-10:30 UTC",))
        _pin_checked_at(run)
        rules = "- Keep test windows at most 15 minutes."

        blockers = resolution_plans.propose(plan, run, now=fixed_now, rules=rules)
        self.assertEqual(len(blockers), 1)
        b = blockers[0].to_json()
        self.assertTrue(b["window_possible"])
        plans = b["plans"]
        self.assertGreaterEqual(len(plans), 2)
        self.assertLessEqual(len(plans), 4)
        self.assertTrue(plans[0]["recommended"])
        self.assertIn("(Recommended)", plans[0]["label"])
        self.assertEqual(plans[-1]["label"], resolution_plans.SKIP_LABEL)
        self.assertEqual(plans[-1]["action"], "skip")
        # Earliest & shortest conflict-free slot after 10:00-10:30 busy is 10:30-10:35 UTC (single live action = 5 min)
        self.assertEqual(plans[0]["window"], "2026-12-08 10:30-10:35 UTC")
        # Every plan has complete fields and zero blank/placeholder parameters on approval_patch
        for p in plans:
            self.assertIn(p["action"], resolution_plans.ACTIONS)
            for field in ("changes", "target", "window", "baseline", "cleanup", "residual_risk"):
                self.assertTrue(p[field], (p["id"], field))
            if patch := p.get("approval_patch"):
                self.assertFalse(approvals.is_placeholder(patch["target"]), patch)
                self.assertFalse(approvals.is_vague_target(patch["target"]), patch)
                self.assertTrue(patch["parameters"])
                for k, v in patch["parameters"].items():
                    self.assertFalse(approvals.is_placeholder(v), (p["id"], k, v))
                self.assertEqual(_check_like(patch), [], p["id"])  # its own baseline and cleanup pass its own lint

        # Apply P1 -> fills approval item + reviewed: true -> zero refusals at fixed_now; the window did not move
        msg = resolution_plans.apply(run, "TC-1", "P1", now=fixed_now, rules=rules)
        self.assertIn("reviewed=true", msg)
        self.assertNotIn("moved", msg)
        updated = plan_file.load(run)
        self.assertTrue(approvals.read(updated).reviewed)
        item = approvals.read(updated).items[0]
        self.assertEqual(item.status, "approved")
        self.assertEqual(item.parameters["window"], "2026-12-08 10:30-10:35 UTC")
        self.assertEqual(item.missing_params, [])
        self.assertEqual(approvals.for_cases(updated, ["TC-1"]).refusals, [])
        self.assertEqual(precheck.refusals(updated, run, ["TC-1"], now=fixed_now), [])

        # Markdown table formatter shows every required column
        table = resolution_plans.format_plans(blockers, run)
        for col in (
            "Changes (from -> to)",
            "Target",
            "Window",
            "Baseline",
            "Cleanup / restore",
            "Residual risk",
            "Unblocks",
        ):
            self.assertIn(col, table)

    def test_always_due_conflict_yields_no_window_possible_plus_alternatives_and_oos_apply(self):
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Move Device-101 to temp group",
            "target": "Device-101",
            "cases": ["TC-1"],
            "parameters": {"window": "", "cleanup": ""},
            "status": "pending",
        }
        plan = _ticket_plan(
            [
                {
                    "route": "/schedules",
                    "prerequisites": "No scheduled task due on Device-101",
                    "steps": ["Move Device-101 into temp group", "Save"],
                    "impact_ids": ["IMP-1"],
                    "live_checks": [
                        {
                            "route": "/schedules",
                            "check": "Check Device-101 schedules",
                            "expect": "0 tasks due",
                        }
                    ],
                }
            ],
            items=[apr],
            reviewed=False,
        )
        plan["impact_map"] = [
            {
                "id": "IMP-1",
                "area": "Schedules",
                "component": "Device group",
                "route": "/schedules",
                "covering_cases": ["TC-1"],
            }
        ]
        run = self._make_run("PROJ-911-always", plan)
        code, out, err = cli(
            "precheck-record",
            str(run),
            "TC-1",
            "1",
            "fail",
            "--observed",
            "Recurring daily task targets Device-101 directly, all day",
            "--busy",
            "always",
        )
        self.assertEqual(code, 0, (out, err))
        code, out, err = cli("precheck-plans", str(run), "--json")
        self.assertEqual(code, 0, (out, err))
        blockers = json.loads(out)
        self.assertEqual(len(blockers), 1)
        b = blockers[0]
        self.assertFalse(b["window_possible"])
        self.assertIn("no window possible", b["window_reason"].lower())
        plans = b["plans"]
        self.assertEqual(len(plans), 4)
        self.assertIn("none possible", plans[0]["window"].lower())
        self.assertEqual(plans[0]["action"], "approve")  # temporary disable blocking task with restore
        self.assertIn("enabled true -> false", plans[0]["changes"].lower())
        self.assertEqual(plans[1]["action"], "recheck")  # free read-only search for another eligible record
        self.assertEqual(plans[2]["action"], "out_of_scope")
        self.assertEqual(plans[3]["label"], resolution_plans.SKIP_LABEL)
        self.assertEqual(plans[3]["action"], "skip")

        # Applying P3 (out_of_scope) marks AC-1 excluded by user, appends ticket-level plan.out_of_scope,
        # updates impact_map.covering_cases + exclusion_reason, removes TC-1, leaves lint & report clean
        code, msg, err = cli("precheck-apply", str(run), "TC-1", "P3")
        self.assertEqual(code, 0, (msg, err))
        updated = plan_file.load(run)
        self.assertEqual(updated["cases"], [])
        self.assertNotIn("out_of_scope", updated)
        t_oos = updated["tickets"][0]["plan"]["out_of_scope"]
        self.assertEqual(len(t_oos), 1)
        self.assertIn("AC-1:", t_oos[0])
        self.assertEqual(updated["tickets"][0]["acs"][0]["excluded"]["decided_by"], "user")
        self.assertEqual(updated["tickets"][0]["acs"][0]["excluded"]["ref"], "precheck P3")
        self.assertEqual(updated["impact_map"][0]["covering_cases"], [])
        self.assertTrue(updated["impact_map"][0]["exclusion_reason"])
        self.assertEqual(updated["impact_map"][0]["decided_by"], "user")
        self.assertEqual(approvals.read(updated).items[0].status, "declined")
        imap = impact_map.read(updated, [], run)
        self.assertEqual(imap.uncovered, [])
        self.assertEqual(imap.locations[0].status, "excluded")
        self.assertEqual(plan_lint.uncovered_said(updated, updated["cases"], run), [])
        rendered = report.render_report(run)
        self.assertIn("Out of scope: AC-1:", rendered)
        self.assertIn("Schedules, Device group: left out:", rendered)

    def test_a_plan_that_needs_no_free_time_still_keeps_to_the_time_rules(self):
        """Found by the audit: with a night-only rule and every night busy, the recommended plan paused the task and ran
        "immediately", by day, and the dispatch gate refused it. Under time rules it takes the earliest time they
        allow, as a window the gate checks; with none, it still runs at once."""
        apr = {"id": "APR-1", "kind": "operational", "summary": "Send a reboot command to Device-101",
               "target": "Device-101", "cases": ["TC-1"], "parameters": {"window": ""}, "status": "pending"}  # fmt: skip
        plan = _ticket_plan(
            [{"live_checks": [{"route": "/devices", "check": "Device-101 schedules", "expect": "0 tasks due"}]}],
            items=[apr],
            reviewed=False,
        )
        run = self._make_run("PROJ-912-night", plan)
        now = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
        nights = [f"2026-12-{d:02d} 21:55 to 2026-12-{d + 1:02d} 05:05 UTC" for d in range(8, 19)]
        self._fail(run, "Nightly sync runs on Device-101 every night", busy=nights)
        _pin_checked_at(run, "2026-12-09T13:55:00Z")
        night = "- Live device commands only between 22:00 and 05:00."
        b = _json(resolution_plans.propose(plan, run, now=now, rules=night, tz="UTC"))[0]
        self.assertFalse(b["window_possible"])
        p1 = b["plans"][0]
        self.assertEqual(p1["window"], "2026-12-09 22:00-22:05 UTC")
        self.assertEqual(p1["approval_patch"]["parameters"]["window"], "2026-12-09 22:00-22:05 UTC")
        self.assertIn("Pause the blocking task", p1["summary"])
        b = _json(resolution_plans.propose(plan, run, now=now, rules="", tz="UTC"))[0]
        self.assertEqual(b["plans"][0]["window"], "2026-12-09 14:05-14:10 UTC")  # no rule: the day is free
        # (with no time rule a paused task still runs at once: the always-due test's "none possible" window)

    def test_a_parameter_no_plan_works_out_is_left_for_the_user(self):
        """Found by the audit: a parameter the rule requires and no plan works out (`approver`) was filled with
        `Specified by approved resolution plan (...)`, a value nobody gave and the table never showed, so after
        precheck-apply the gate's missing-parameter refusal was gone. It stays blank: the gate asks for it."""
        apr = {"id": "APR-1", "kind": "operational", "summary": "Send a reboot command to Device-101",
               "target": "Device-101", "cases": ["TC-1"], "parameters": {"window": "", "approver": ""},
               "status": "pending"}  # fmt: skip
        plan = _ticket_plan(
            [{"live_checks": [{"route": "/devices", "check": "Device-101 schedules", "expect": "0 tasks due"}]}],
            items=[apr],
            reviewed=False,
        )
        run = self._make_run("PROJ-913-approver", plan)
        now = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
        self._fail(run, "Task due 14:00-14:30 UTC on Device-101", busy=("2026-12-09 14:00-14:30 UTC",))
        _pin_checked_at(run, "2026-12-09T13:55:00Z")
        b = _json(resolution_plans.propose(plan, run, now=now, rules="", tz="UTC"))[0]
        for p in b["plans"]:
            if patch := p.get("approval_patch"):
                self.assertEqual(patch["parameters"]["approver"], "", p["id"])
        resolution_plans.apply(run, "TC-1", "P1", now=now, rules="", tz="UTC")
        refusals = [i.text for i in approvals.for_cases(plan_file.load(run), ["TC-1"]).refusals]
        self.assertEqual(len(refusals), 1, refusals)
        self.assertIn("approved with no value for approver", refusals[0])

    def test_every_window_a_plan_writes_is_one_the_gate_reads(self):
        """A plan's window is a date and clock range the dispatch gate's clock reads (windows.parse_window), or its
        own run from now (windows.is_immediate_run): never one the gate refuses as unreadable."""
        apr = {"id": "APR-1", "kind": "operational", "summary": "Send a reboot command to Device-101",
               "target": "Device-101", "cases": ["TC-1"], "parameters": {"window": ""}, "status": "pending"}  # fmt: skip
        plan = _ticket_plan(
            [{"live_checks": [{"route": "/devices", "check": "Device-101 schedules", "expect": "0 tasks due"}]}],
            items=[apr],
            reviewed=False,
        )
        now = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
        windows_said = set()
        for n, (busy, candidates) in enumerate(
            ((("2026-12-09 14:00-14:30 UTC",), ()), (("always",), ()), (("always",), ("Device-102",)))
        ):
            run = self._make_run(f"PROJ-914-windows-{n}", plan)
            self._fail(run, "Task due on Device-101", busy=busy, candidates=candidates)
            _pin_checked_at(run, "2026-12-09T13:55:00Z")
            for p in _json(resolution_plans.propose(plan, run, now=now, rules="", tz="UTC"))[0]["plans"]:
                if window := (p.get("approval_patch") or {}).get("parameters", {}).get("window"):
                    windows_said.add(window)
        self.assertEqual(
            {w for w in windows_said if windows.is_immediate_run(w)},
            {
                "immediate 5-min run while blocking task paused",
                "none possible; execute immediately for 5 min while blocking task is paused",
                "immediate 5-min run on task-free candidate Device-102",
            },
        )
        for w in windows_said:
            self.assertTrue(windows.parse_window(w, now) or windows.is_immediate_run(w), w)

    def test_skip_plan_records_blocked_without_explorer_run(self):
        plan = _ticket_plan(
            [
                {
                    "route": "/devices",
                    "prerequisites": "Tenant-B has protocol B device",
                    "steps": ["Open Tenant-B devices", "Inspect protocol B device"],
                    "live_checks": [
                        {"route": "/devices", "check": "At least one protocol B device", "expect": "count > 0"}
                    ],
                }
            ]
        )
        run = self._make_run("PROJ-912-skip", plan)
        self._fail(run, "0 protocol B devices in Tenant-B")
        plans = resolution_plans.propose(plan, run)[0].plans
        self.assertEqual(plans[-1].label, resolution_plans.SKIP_LABEL)
        code, msg, err = cli("precheck-apply", str(run), "TC-1", plans[-1].id)
        self.assertEqual(code, 0, (msg, err))
        self.assertIn("TC-1", precheck.blocked_ids(run))
        updated = plan_file.load(run)
        self.assertEqual(updated["cases"][0]["precheck_override"], precheck.OVERRIDE_ACCEPT_BLOCKED)
        self.assertEqual(precheck.refusals(updated, run), [])

    def test_saved_record_delete_not_due_needs_no_window(self):
        """Item B: creating, editing or deleting a saved scheduler task not due during the run is a saved-record
        change (not a live device effect) and needs no time window."""
        apr = {
            "id": "APR-1",
            "kind": "data_change",
            "summary": "Delete saved scheduler task 'qa-sdet-task-1' targeting test device (not due during the run)",
            "target": "scheduler task qa-sdet-task-1",
            "cases": ["TC-1"],
            "parameters": {"window": "", "cleanup": "permanent delete approved"},
            "status": "pending",
        }
        plan = _ticket_plan(
            [
                {
                    "route": "/schedules",
                    "prerequisites": "Saved scheduler task 'qa-sdet-task-1' exists and is not due during the run",
                    "steps": ["Open /schedules", "Delete saved scheduler task 'qa-sdet-task-1'"],
                    "live_checks": [
                        {
                            "route": "/schedules",
                            "check": "Saved scheduler task 'qa-sdet-task-1' exists",
                            "expect": "task exists in list",
                        }
                    ],
                }
            ],
            items=[apr],
            reviewed=False,
        )
        run = self._make_run("PROJ-913-saved-crud", plan)
        self._fail(run, "0 tasks named qa-sdet-task-1 found on /schedules", candidates=("qa-sdet-task-2",))
        [b] = _json(resolution_plans.propose(plan, run))
        self.assertEqual(b["window_reason"], "not window-gated")
        self.assertEqual(b["plans"][0]["window"], resolution_plans.NO_WINDOW_LABEL)
        self.assertEqual(b["plans"][1]["window"], resolution_plans.NO_WINDOW_LABEL)
        self.assertNotIn("window", b["plans"][0]["approval_patch"]["parameters"])
        self.assertNotIn("window", b["plans"][1]["approval_patch"]["parameters"])
        for p in b["plans"]:
            if patch := p.get("approval_patch"):
                self.assertEqual(_check_like(patch), [], p["id"])

    def _quick_command_run(self, key, steps=("Run quick command on Device-101",), cases=1):
        """A run folder whose TC-1 (and TC-2 with `cases=2`) sends a quick command to Device-101 under APR-1, its
        live check failed on a task due at 14:00-14:15 Chicago time."""
        plan = _ticket_plan(
            [
                {
                    "route": "/schedules",
                    "steps": list(steps),
                    "live_checks": [
                        {"route": "/schedules", "check": "Check scheduled tasks on Device-101", "expect": "0 due"}
                    ],
                }
            ]
            * cases,
            items=[
                {
                    "id": "APR-1",
                    "kind": "operational",
                    "summary": "Send quick command to Device-101",
                    "target": "Device-101",
                    "cases": [f"TC-{n}" for n in range(1, cases + 1)],
                    "parameters": {"window": ""},
                    "status": "pending",
                }
            ],
            reviewed=False,
        )
        run = self._make_run(key, plan)
        for n in range(1, cases + 1):
            self._fail(run, "Task due 14:00-14:15", case_id=f"TC-{n}", busy=("2026-12-08 14:00-14:15 -06:00",))
        _pin_checked_at(run, "2026-12-08T20:00:00Z")
        return run, plan

    def test_agency_timezone_tiers(self):
        """Item B (Q3): the agency timezone the window is written in: --tz, then the one precheck-record --tz saved,
        then config.json's, then a zone qa-rules.md names, else the OS clock's."""
        run, plan = self._quick_command_run("PROJ-914-tz")
        now = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)  # 14:00 CST (America/Chicago)

        def window(rules="", tz=""):
            return resolution_plans.propose(plan, run, now=now, rules=rules, tz=tz)[0].plans[0].window

        self.assertIn("(America/New_York)", window("- Verify agency clock in America/New_York."))
        self.config(timezone="America/Denver")  # config.json's beats qa-rules.md's
        self.assertIn("(America/Denver)", window("- Verify agency clock in America/New_York."))
        code, out, err = cli(  # precheck-record --tz keeps the agency's observed zone: it beats config and rules
            "precheck-record", str(run), "TC-1", "1", "fail", "--observed", "Task due 14:00-14:15",
            "--busy", "2026-12-08 14:00-14:15 -06:00", "--tz", "America/Chicago",
        )  # fmt: skip
        self.assertEqual(code, 0, (out, err))
        _pin_checked_at(run, "2026-12-08T20:00:00Z")
        self.assertEqual(precheck.load(run).timezone, "America/Chicago")
        # the busy 14:00-14:15 Chicago slot is passed, a single quick command gets 5 min
        self.assertEqual(window("- America/New_York"), "2026-12-08 14:15-14:20 -06:00 (America/Chicago)")
        self.assertIn("(America/Los_Angeles)", window(tz="America/Los_Angeles"))  # --tz beats everything
        with self.assertRaises(core.BadInput):
            window(tz="Not/A_Real_Zone")

    def test_the_window_is_task_sized(self):
        """5 min for a single quick action; 10 for several cases or a multi-step workflow."""
        now = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
        for key, kw, want in (
            ("PROJ-917-one", {}, "14:15-14:20"),
            ("PROJ-918-two", {"cases": 2}, "14:15-14:25"),
            ("PROJ-919-steps", {"steps": [f"Step {n}" for n in range(6)]}, "14:15-14:25"),
        ):
            with self.subTest(key):
                run, plan = self._quick_command_run(key, **kw)
                win = resolution_plans.propose(plan, run, now=now, rules="", tz="America/Chicago")[0].plans[0].window
                self.assertEqual(win, f"2026-12-08 {want} -06:00 (America/Chicago)")

    def test_parameters_filled_a_switched_target_and_a_paused_task(self):
        """An item's stale window parameter is re-solved and its blank `schedule` takes the target; a plan on an
        alternate record overwrites the target's baseline, cleanup and target; a plan that pauses the blocking task
        names no alternate slot in its window; applying it keeps a sibling item pending."""
        fixed_now = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
        apr1 = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Move Device-101 to temp group during window",
            "target": "Device-101",
            "cases": ["TC-1"],
            "parameters": {
                "window": "2026-12-08 10:00-10:15 UTC",
                "target": "Device-101",
                "baseline": "Old Device-101 baseline",
                "cleanup": "Restore Device-101",
                "schedule": "",
            },
            "status": "pending",
        }
        apr2 = {
            "id": "APR-2",
            "kind": "data_change",
            "summary": "Edit sibling record",
            "target": "Device-999",
            "cases": ["TC-2"],
            "parameters": {"cleanup": "Restore Device-999"},
            "status": "pending",
        }
        plan = _ticket_plan(
            [
                {
                    "route": "/schedules",
                    "prerequisites": "No scheduled task due during the approved window",
                    "steps": ["Move Device-101 into temp group", "Save"],
                    "live_checks": [
                        {"route": "/schedules", "check": "Check Device-101 schedules", "expect": "0 tasks due"}
                    ],
                },
                {"route": "/devices", "steps": ["Edit Device-999", "Save"]},
            ],
            items=[apr1, apr2],
            reviewed=False,
        )
        run = self._make_run("PROJ-915-params", plan)
        busy = ("2026-12-08 10:00-13:00 UTC",)
        self._fail(run, "Busy 10:00-13:00 UTC on Device-101", busy=busy, candidates=("Device-202",))
        _pin_checked_at(run)

        p1, p2 = _json(resolution_plans.propose(plan, run, now=fixed_now, rules=""))[0]["plans"][:2]
        p1_params = p1["approval_patch"]["parameters"]
        self.assertEqual(p1_params["window"], "2026-12-08 13:00-13:05 UTC")
        self.assertEqual(p1_params["schedule"], "Device-101")  # blank: the target, never a window
        self.assertEqual(p1_params["cleanup"], "Restore Device-101")  # filled: kept
        p2_params = p2["approval_patch"]["parameters"]
        self.assertEqual(p2_params["window"], "2026-12-08 13:00-13:05 UTC")
        self.assertEqual(p2_params["target"], "Device-202")
        self.assertIn("Device-202", p2_params["baseline"])
        self.assertIn("Device-202", p2_params["cleanup"])

        # Immediate pause-task plan (no candidates, alt free slot 3h ahead): window param must NOT embed alt free slot
        self._fail(run, "Busy 10:00-13:00 UTC on Device-101", busy=busy)
        _pin_checked_at(run)
        pause_p2 = _json(resolution_plans.propose(plan, run, now=fixed_now, rules=""))[0]["plans"][1]
        self.assertEqual(_check_like(pause_p2["approval_patch"]), [])
        self.assertNotIn("13:00", pause_p2["window"])
        self.assertNotIn("13:00", pause_p2["approval_patch"]["parameters"]["window"])
        self.assertIn("alt free slot: 2026-12-08 13:00-13:05 UTC", pause_p2["summary"])

        # Applying P2 approves APR-1, keeps sibling APR-2 pending -> reviewed stays False, TC-1 not falsely stale
        msg = resolution_plans.apply(run, "TC-1", "P2", now=fixed_now, rules="")
        self.assertIn("reviewed=false", msg)
        updated = plan_file.load(run)
        ap = approvals.read(updated)
        self.assertIs(ap.reviewed, False)
        self.assertEqual(ap.items[0].status, "approved")
        self.assertEqual(ap.items[1].status, "pending")
        self.assertEqual(precheck.refusals(updated, run, ["TC-1"], now=fixed_now), [])

    def test_multi_ticket_oos_scoping_and_stale_run_precheck_cleanup_and_per_case_build(self):
        """Regression tests for multi-ticket (ticket, ac) OOS scoping, clearing stale run-precheck.json on
        passing record_check or apply, and per-case build + refreshed run_id in block_case."""
        plan = {
            "kind": "ticket",
            "title": "PROJ-1, PROJ-2",
            "tickets": [
                {
                    "key": "PROJ-1",
                    "summary": "First ticket",
                    "acs": [{"id": "AC-1", "text": "PROJ-1 AC-1"}],
                    "plan": {"test_data": "Device-101"},
                },
                {
                    "key": "PROJ-2",
                    "summary": "Second ticket",
                    "acs": [{"id": "AC-1", "text": "PROJ-2 AC-1"}],
                    "plan": {"test_data": "Device-202"},
                },
            ],
            "cases": [
                {
                    "id": "TC-1",
                    "ticket": "PROJ-1",
                    "ac": "AC-1",
                    "title": "Move Device-101",
                    "route": "/schedules",
                    "priority": "P1",
                    "steps": ["Move Device-101", "Save"],
                    "expected": "Saved",
                    "live_checks": [
                        {"route": "/schedules", "check": "Check 1", "expect": "ok"},
                        {"route": "/schedules", "check": "Check 2", "expect": "ok"},
                    ],
                },
                {
                    "id": "TC-2",
                    "ticket": "PROJ-2",
                    "ac": "AC-1",
                    "title": "Check Device-202",
                    "route": "/devices",
                    "priority": "P1",
                    "steps": ["Inspect Device-202"],
                    "expected": "Shown",
                    "live_checks": [{"route": "/devices", "check": "Check 202", "expect": "ok"}],
                },
            ],
            "impact_map": [
                {"id": "IMP-1", "area": "Schedules", "route": "/schedules", "covering_cases": ["TC-1"]},
                {"id": "IMP-2", "area": "Shared", "route": "/schedules", "covering_cases": ["TC-1", "TC-2"]},
            ],
            "approvals": {"reviewed": True, "items": []},
        }
        run = self._make_run("PROJ-1-PROJ-2-oos", plan)

        # Record failure on build 1.0 and block TC-1, then record failure on build 2.0 and block TC-2
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="fail", observed="fail 1", build="1.0")
        )
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=2, status="fail", observed="fail 2", build="1.0")
        )
        precheck.block_case(run, "TC-1")
        pc1 = run_folder.load(run, run_folder.PRECHECK_RUN_SLUG)
        self.assertIsInstance(pc1, dict)
        rid1 = pc1["run_id"]
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-2", index=1, status="fail", observed="0 devices", build="2.0")
        )
        precheck.block_case(run, "TC-2")
        pc2 = run_folder.load(run, run_folder.PRECHECK_RUN_SLUG)
        self.assertIsInstance(pc2, dict)
        self.assertNotEqual(pc2["run_id"], rid1)
        by_id = {c["id"]: c for c in pc2["cases"]}
        self.assertEqual(by_id["TC-1"]["build"], "1.0")
        self.assertEqual(by_id["TC-2"]["build"], "2.0")

        # Partial pass on TC-1 (1 of 2 checks) keeps TC-1 blocked; second pass removes ONLY TC-1 from run-precheck.json
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="ok 1", build="2.0")
        )
        self.assertEqual(precheck.blocked_ids(run), {"TC-1", "TC-2"})
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=2, status="pass", observed="ok 2", build="2.0")
        )
        self.assertEqual(precheck.blocked_ids(run), {"TC-2"})

        # Passing TC-2 removes the last blocked case and deletes run-precheck.json
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-2", index=1, status="pass", observed="found", build="2.0")
        )
        self.assertEqual(precheck.blocked_ids(run), set())
        self.assertFalse(run_folder.run_file(run, run_folder.PRECHECK_RUN_SLUG).exists())

        # Now fail TC-1, mark out_of_scope -> ONLY PROJ-1 AC-1 excluded & PROJ-1 plan.out_of_scope set
        precheck.record_check(
            run,
            precheck.RecordInput(
                case_id="TC-1", index=1, status="fail", observed="always busy", busy=("always",), build="2.0"
            ),
        )
        resolution_plans.propose(plan_file.load(run), run)
        resolution_plans.apply(run, "TC-1", "P3")
        updated = plan_file.load(run)
        self.assertIn("excluded", updated["tickets"][0]["acs"][0])
        self.assertNotIn("excluded", updated["tickets"][1]["acs"][0])
        self.assertTrue(updated["tickets"][0]["plan"]["out_of_scope"])
        self.assertNotIn("out_of_scope", updated["tickets"][1]["plan"])
        self.assertEqual(updated["impact_map"][0]["covering_cases"], [])
        self.assertTrue(updated["impact_map"][0]["exclusion_reason"])
        self.assertEqual(updated["impact_map"][1]["covering_cases"], ["TC-2"])
        self.assertNotIn("exclusion_reason", updated["impact_map"][1])

        # use_candidate removes a stale TC-1 entry in run-precheck.json (leaving sibling TC-9)
        plan_cand = _ticket_plan(
            [
                {
                    "route": "/devices",
                    "steps": ["Inspect Device-101"],
                    "live_checks": [{"route": "/devices", "check": "Check Device-101", "expect": "exists"}],
                }
            ],
            reviewed=False,
        )
        # Single-ticket case omitting `ticket` exercises single-ticket fallback too
        plan_cand["cases"][0].pop("ticket", None)
        run_cand = self._make_run("PROJ-916-cand-clear", plan_cand)
        precheck.record_check(
            run_cand,
            precheck.RecordInput(
                case_id="TC-1", index=1, status="fail", observed="missing", candidates=("Device-202",), build="2.0"
            ),
        )
        run_folder.save(
            run_cand,
            run_folder.PRECHECK_RUN_SLUG,
            {
                "run_id": "precheck-blocked-20261208-100000",
                "mode": "precheck",
                "target": "precheck",
                "build": "2.0",
                "status": "COMPLETED",
                "cases": [
                    {"id": "TC-1", "status": "BLOCKED", "notes": "stale entry", "build": "1.0"},
                    {"id": "TC-9", "status": "BLOCKED", "blocked_by": "precheck", "notes": "other", "build": "2.0"},
                ],
            },
        )
        self.assertEqual(resolution_plans.propose(plan_cand, run_cand)[0].plans[0].action, "use_candidate")
        msg = resolution_plans.apply(run_cand, "TC-1", "P1")
        self.assertIn("selected eligible read-only target 'Device-202'", msg)
        pc_after = run_folder.load(run_cand, run_folder.PRECHECK_RUN_SLUG)
        self.assertEqual([c["id"] for c in pc_after["cases"]], ["TC-9"])
        self.assertIn("Precheck target selected (P1): Device-202", plan_file.load(run_cand)["cases"][0]["notes"])
        self.assertEqual(precheck.load(run_cand).checks[0].status, "pass")  # resolved by the pick

        # Single-ticket fallback in out_of_scope when case omits `ticket`
        precheck.record_check(
            run_cand,
            precheck.RecordInput(case_id="TC-1", index=1, status="fail", observed="missing again", build="2.0"),
        )
        resolution_plans.propose(plan_cand, run_cand)
        resolution_plans.apply(run_cand, "TC-1", "P3")
        updated_cand = plan_file.load(run_cand)
        self.assertEqual(updated_cand["tickets"][0]["acs"][0]["excluded"]["decided_by"], "user")
        self.assertTrue(updated_cand["tickets"][0]["plan"]["out_of_scope"])


class AppliedAsPicked(Base):
    """#162: precheck-apply applies the plan precheck-plans showed, or refuses; only its window is solved again."""

    def _devices_run(self, folder="PROJ-920-picked"):
        """TC-1 edits Device-101's label under APR-1 (a saved-record change: no window); its live check failed, no
        eligible record found. Plans: P1 a read-only search, P2 a temporary fixture, P3 out of scope, P4 skip."""
        apr = {
            "id": "APR-1",
            "kind": "data_change",
            "summary": "Edit Device-101 label",
            "target": "Device-101",
            "cases": ["TC-1"],
            "parameters": {"label": "QA label", "cleanup": "Restore the label"},
            "status": "pending",
        }
        live = [{"route": "/devices", "check": "An eligible protocol B device exists", "expect": "count > 0"}]
        plan = _ticket_plan(
            [{"steps": ["Open Device-101", "Edit its label", "Save"], "live_checks": live}], items=[apr], reviewed=False
        )
        run = self._make_run(folder, plan)
        self._fail(run, "0 protocol B devices")
        return run, plan

    def test_precheck_plans_saves_what_it_showed(self):
        run, _ = self._devices_run()
        checks = precheck.load(run).checks
        code, out, err = cli("precheck-plans", str(run), "--json")
        self.assertEqual(code, 0, (out, err))
        shown = json.loads(out)
        self.assertEqual([p["action"] for p in shown[0]["plans"]], ["recheck", "approve", "out_of_scope", "skip"])
        self.assertEqual(json.loads(run_folder.precheck(run).read_text())["proposal"], shown)
        self.assertEqual(precheck.load(run).proposal, shown)
        self.assertEqual([vars(r) for r in precheck.load(run).checks], [vars(r) for r in checks])  # results kept
        # replaced on each call: the table's plans once a candidate is found
        self._fail(run, "0 protocol B devices", candidates=("Device-202",))
        code, out, err = cli("precheck-plans", str(run))
        self.assertEqual(code, 0, (out, err))
        self.assertIn("Device-202", out)
        [b] = precheck.load(run).proposal
        self.assertEqual((b["plans"][0]["action"], b["plans"][0]["target"]), ("approve", "Device-202"))

    def test_apply_without_a_stored_proposal_refuses(self):
        run, _ = self._devices_run()
        before = run_folder.plan(run).read_bytes()
        code, out, err = cli("precheck-apply", str(run), "TC-1", "P4")
        self.assertEqual(code, 2, (out, err))
        self.assertRegex(err, r"no plans were proposed for this run folder: run `qa-mem precheck-plans '[^']+'` first")
        self.assertEqual(run_folder.plan(run).read_bytes(), before)
        self.assertEqual(precheck.blocked_ids(run), set())
        self.assertEqual(precheck.load(run).proposal, None)

    def test_a_pick_precheck_plans_never_showed_is_refused(self):
        run, plan = self._devices_run()
        resolution_plans.propose(plan, run)
        before = run_folder.plan(run).read_bytes()
        with self.assertRaisesRegex(
            core.BadInput, r"precheck-plans showed no P5 for TC-1 \(it showed P1, P2, P3, P4\)"
        ):
            resolution_plans.apply(run, "TC-1", "P5")
        with self.assertRaisesRegex(core.BadInput, "precheck-plans showed no blocker for TC-2"):
            resolution_plans.apply(run, "TC-2", "P1")
        self.assertEqual(run_folder.plan(run).read_bytes(), before)

    def test_apply_refuses_a_plan_that_changed_and_shows_the_fresh_ones(self):
        """The picked plan's action, target, parameters or cases differ from what precheck-plans showed: refused,
        plan.json untouched, the plans as they are now printed and saved as the ones shown, so the pick can be asked
        again and applied."""

        def edit_item(**changes):
            def change(run):
                raw = json.loads(run_folder.plan(run).read_text())
                raw["approvals"]["items"][0].update(changes)
                run_folder.plan(run).write_text(json.dumps(raw, indent=1))

            return change

        def add_case(run):
            raw = json.loads(run_folder.plan(run).read_text())
            raw["cases"].append({**raw["cases"][0], "id": "TC-2"})
            raw["approvals"]["items"][0]["cases"] = ["TC-1", "TC-2"]
            run_folder.plan(run).write_text(json.dumps(raw, indent=1))
            self._fail(run, "0 protocol B devices", case_id="TC-2")

        for n, (pick, what, change) in enumerate(
            (
                (  # a candidate found: the read-only search becomes an approval on it
                    "P1",
                    "action, target, parameters",
                    lambda run: self._fail(run, "0 protocol B devices", candidates=("Device-202",)),
                ),
                ("P3", "target", edit_item(target="Device-303")),
                ("P2", "parameters", edit_item(parameters={"label": "QA label 2", "cleanup": "Restore the label"})),
                ("P4", "cases", add_case),
            )
        ):
            with self.subTest(what):
                run, plan = self._devices_run(f"PROJ-92{n}-changed")
                resolution_plans.propose(plan, run)
                change(run)
                before = run_folder.plan(run).read_bytes()
                with self.assertRaises(core.BadInput) as said:
                    resolution_plans.apply(run, "TC-1", pick)
                msg = str(said.exception)
                self.assertIn(
                    f"precheck-apply: TC-1 {pick} is not the plan precheck-plans showed ({what} changed)", msg
                )
                self.assertIn("### Blocker: TC-1", msg)  # the plans as they are now
                self.assertIn("| P1: ", msg)
                self.assertEqual(run_folder.plan(run).read_bytes(), before)
                saved = precheck.load(run).proposal
                self.assertEqual(saved, _json(resolution_plans.propose(plan_file.load(run), run)))  # what it showed
                resolution_plans.apply(run, "TC-1", pick)  # asked again: applied as now shown

    def test_apply_refuses_an_approval_whose_other_words_changed(self):
        """Everything the pick writes but its window and a fresh id is compared: the approval's summary, kind or rule
        edited after precheck-plans showed it is refused, plan.json left as it is."""

        def edit_item(**changes):
            raw = json.loads(run_folder.plan(run).read_text())
            raw["approvals"]["items"][0].update(changes)
            run_folder.plan(run).write_text(json.dumps(raw, indent=1))

        for n, (what, changes) in enumerate(
            (
                ("approval summary", {"summary": "Delete Device-101"}),
                ("approval kind", {"kind": "operational"}),
                ("approval rule", {"rule": "Device edits need the lead's approval."}),
            )
        ):
            with self.subTest(what):
                run, _ = self._devices_run(f"PROJ-94{n}-words")
                self._fail(run, "0 protocol B devices", candidates=("Device-202",))
                [b] = resolution_plans.propose(plan_file.load(run), run)
                self.assertEqual((b.plans[0].action, b.plans[0].target), ("approve", "Device-202"))
                edit_item(**changes)
                before = run_folder.plan(run).read_bytes()
                with self.assertRaises(core.BadInput) as said:
                    resolution_plans.apply(run, "TC-1", "P1")
                msg = str(said.exception)
                self.assertIn("precheck-apply: TC-1 P1 is not the plan precheck-plans showed (", msg)
                self.assertIn(what, msg)
                self.assertEqual(run_folder.plan(run).read_bytes(), before)
                patch = precheck.load(run).proposal[0]["plans"][0]["approval_patch"]  # the plans now, as shown
                for k, v in changes.items():
                    self.assertIn(v, patch[k])
                resolution_plans.apply(run, "TC-1", "P1")  # asked again: applied as now shown
                item = approvals.read(plan_file.load(run)).items[0]
                self.assertEqual(item.status, "approved")
                self.assertEqual({k: getattr(item, k) for k in changes}, {k: patch[k] for k in changes})

    def _two_blockers_run(self, folder, cases):
        """APR-1 names no case and covers /a; each case's live checks on the routes given."""
        apr = {"id": "APR-1", "kind": "data_change", "summary": "Edit records on /a", "target": "Record-101",
               "routes": ["/a"], "parameters": {"cleanup": "Restore the record"}, "status": "pending"}  # fmt: skip
        plan = _ticket_plan(
            [
                {
                    "id": cid,
                    "route": routes[0],
                    "steps": ["Open the record", "Edit its name", "Save"],
                    "live_checks": [{"route": r, "check": f"An eligible record on {r}", "expect": "1"} for r in routes],
                }
                for cid, routes in cases
            ],
            items=[apr],
            reviewed=False,
        )
        run = self._make_run(folder, plan)
        for cid, routes in cases:
            for i, _ in enumerate(routes, 1):
                precheck.record_check(
                    run, precheck.RecordInput(case_id=cid, index=i, status="fail", observed="0 eligible records")
                )
        return run, plan

    def test_a_blocker_id_picks_its_own_blocker(self):
        """TC-2 and TC-1 share APR-1's blocker (its id TC-2); TC-1's check on /b is a blocker of its own (its id TC-1):
        `precheck-apply … TC-1`, printed under the second, applies the second's plan, not the first's."""
        run, plan = self._two_blockers_run("PROJ-950-ids", (("TC-2", ["/a"]), ("TC-1", ["/a", "/b"])))
        shown = resolution_plans.propose(plan, run)
        self.assertEqual([(b.blocker_id, b.cases) for b in shown], [("TC-2", ("TC-2", "TC-1")), ("TC-1", ("TC-1",))])
        self.assertIn("precheck-apply '" + str(run) + "' TC-1 <P1..P4>", resolution_plans.format_plans(shown, run))
        resolution_plans.apply(run, "TC-1", "P4")  # the skip of TC-1's own blocker
        self.assertEqual(precheck.blocked_ids(run), {"TC-1"})
        self.assertEqual(approvals.read(plan_file.load(run)).items[0].status, "pending")

    def test_a_case_of_several_blockers_is_refused(self):
        """TC-3 is in two blockers and is neither's id: refused, naming the ids to choose from, nothing written."""
        run, plan = self._two_blockers_run(
            "PROJ-951-ambiguous", (("TC-1", ["/a"]), ("TC-2", ["/b"]), ("TC-3", ["/a", "/b"]))
        )
        plan["approvals"]["items"].append(
            {**plan["approvals"]["items"][0], "id": "APR-2", "routes": ["/b"], "summary": "Edit records on /b"}
        )
        run_folder.plan(run).write_text(json.dumps(plan, indent=1))
        shown = resolution_plans.propose(plan, run)
        self.assertEqual(
            [(b.blocker_id, b.cases) for b in shown], [("TC-1", ("TC-1", "TC-3")), ("TC-2", ("TC-2", "TC-3"))]
        )
        before = run_folder.plan(run).read_bytes()
        with self.assertRaisesRegex(core.BadInput, r"TC-3 .*several blockers.*TC-1, TC-2"):
            resolution_plans.apply(run, "TC-3", "P4")
        self.assertEqual(run_folder.plan(run).read_bytes(), before)
        self.assertEqual(precheck.blocked_ids(run), set())
        resolution_plans.apply(run, "TC-2", "P4")  # a blocker's id is applied
        self.assertEqual(precheck.blocked_ids(run), {"TC-2", "TC-3"})

    def test_blockers_that_start_with_one_case_have_ids_of_their_own(self):
        """TC-1's checks on /a and /b are two blockers (APR-1's and APR-2's): each is named by its approval, so the
        command printed under one never applies the other's plan; TC-1 alone names neither."""
        run, plan = self._two_blockers_run("PROJ-952-shared", (("TC-1", ["/a", "/b"]),))
        plan["approvals"]["items"].append(
            {**plan["approvals"]["items"][0], "id": "APR-2", "routes": ["/b"], "summary": "Edit records on /b"}
        )
        run_folder.plan(run).write_text(json.dumps(plan, indent=1))
        shown = resolution_plans.propose(plan, run)
        self.assertEqual([(b.blocker_id, b.approval_id) for b in shown], [("APR-1", "APR-1"), ("APR-2", "APR-2")])
        self.assertIn("precheck-apply '" + str(run) + "' APR-2 <P1..P4>", resolution_plans.format_plans(shown, run))
        before = run_folder.plan(run).read_bytes()
        with self.assertRaisesRegex(core.BadInput, r"TC-1 .*several blockers.*APR-1, APR-2"):
            resolution_plans.apply(run, "TC-1", "P4")
        self.assertEqual(run_folder.plan(run).read_bytes(), before)
        pick = next(p.id for p in shown[1].plans if p.action == "approve")
        resolution_plans.apply(run, "APR-2", pick)  # the second blocker's approval alone
        self.assertEqual(
            [(i.id, i.status) for i in approvals.read(plan_file.load(run)).items],
            [("APR-1", "pending"), ("APR-2", "approved")],
        )

    def test_two_blockers_shown_under_one_id_are_refused(self):
        """Plans stored before blockers had ids of their own: a shared id applies neither."""
        a = resolution_plans.Blocker.from_json({"blocker_id": "TC-1", "cases": ["TC-1"]})
        found = resolution_plans._find([a, a], "TC-1", "P1")
        self.assertEqual((found.blocker, found.several), (None, ("TC-1", "TC-1")))

    def test_an_unreadable_precheck_json_is_never_replaced(self):
        """precheck-plans prints its plans and says the file is unreadable and nothing is stored; precheck-apply
        refuses with the same instruction. The file is left byte for byte."""
        run, _ = self._devices_run()
        path = run_folder.precheck(run)
        path.write_bytes(path.read_bytes()[: len(path.read_bytes()) // 2])
        truncated = path.read_bytes()
        code, out, err = cli("precheck-plans", str(run))
        self.assertEqual(code, 0, (out, err))
        self.assertIn("### Blocker: TC-1", out)
        self.assertRegex(
            out, r"nothing stored: .*precheck\.json is unreadable \(JSONDecodeError\): run the precheck again"
        )
        self.assertEqual(path.read_bytes(), truncated)
        code, out, err = cli("precheck-plans", str(run), "--json")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(json.loads(out)[0]["blocker_id"], "TC-1")
        self.assertIn("is unreadable (JSONDecodeError): run the precheck again", err)
        self.assertEqual(path.read_bytes(), truncated)
        before = run_folder.plan(run).read_bytes()
        code, out, err = cli("precheck-apply", str(run), "TC-1", "P4")
        self.assertEqual(code, 2, (out, err))
        self.assertRegex(
            err, r"precheck-apply: .*precheck\.json is unreadable \(JSONDecodeError\): run the precheck again"
        )
        self.assertNotIn("no plans were proposed", err)
        self.assertEqual(path.read_bytes(), truncated)
        self.assertEqual(run_folder.plan(run).read_bytes(), before)

    def test_apply_refuses_when_the_blocker_is_gone(self):
        run, plan = self._devices_run()
        resolution_plans.propose(plan, run)
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="1 protocol B device")
        )
        before = run_folder.plan(run).read_bytes()
        with self.assertRaisesRegex(core.BadInput, r"TC-1 P2 is not the plan precheck-plans showed \(its blocker is "):
            resolution_plans.apply(run, "TC-1", "P2")
        self.assertEqual(run_folder.plan(run).read_bytes(), before)
        self.assertEqual(precheck.load(run).proposal, [])

    def test_apply_says_when_the_window_moved(self):
        """Proposed at 10:02 (10:05-10:10), applied at 10:04: the window is solved again (10:10-10:15), written, and
        the output says it moved from what to what."""
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Send quick command to Device-101",
            "target": "Device-101",
            "cases": ["TC-1"],
            "parameters": {"window": ""},
            "status": "pending",
        }
        live = [{"route": "/schedules", "check": "Check scheduled tasks on Device-101", "expect": "0 due"}]
        plan = _ticket_plan([{"route": "/schedules", "live_checks": live}], items=[apr], reviewed=False)
        run = self._make_run("PROJ-930-moved", plan)
        self._fail(run, "Task due 09:00-09:30 UTC", busy=("2026-12-08 09:00-09:30 UTC",))
        _pin_checked_at(run)
        [b] = resolution_plans.propose(plan, run, now=datetime(2026, 12, 8, 10, 2, tzinfo=UTC), rules="")
        self.assertEqual(b.plans[0].window, "2026-12-08 10:05-10:10 UTC")
        msg = resolution_plans.apply(run, "TC-1", "P1", now=datetime(2026, 12, 8, 10, 4, tzinfo=UTC), rules="")
        self.assertIn("window='2026-12-08 10:10-10:15 UTC'", msg)
        self.assertIn(
            "the window moved since precheck-plans showed it: 2026-12-08 10:05-10:10 UTC -> 2026-12-08 10:10-10:15 UTC",
            msg,
        )
        self.assertEqual(
            approvals.read(plan_file.load(run)).items[0].parameters["window"], "2026-12-08 10:10-10:15 UTC"
        )

    def test_a_pick_for_some_of_an_items_cases_leaves_the_item_as_it_was(self):
        """#172: APR-1 approves deleting three zones; only TC-1's live check failed. Its `approve` pick writes a new
        item for TC-1 alone, and APR-1 stays as the user approved it, for TC-2 and TC-3 and for TC-1 too (ADR 0007: a
        pick for one case is no decision about the others). Before, APR-1 was rewritten to TC-1's plan."""
        apr = {"id": "APR-1", "kind": "data_change", "summary": "Delete test zones", "target": "qa-sdet-zone-1..3",
               "cases": ["TC-1", "TC-2", "TC-3"], "parameters": {"cleanup": "none needed"}, "status": "approved"}  # fmt: skip
        live = [{"route": "/devices", "check": "The zone exists", "expect": "1 row"}]
        cases = [{"steps": [f"Delete zone qa-sdet-zone-{n}"], "live_checks": live} for n in (1, 2, 3)]
        plan = _ticket_plan(cases, items=[apr], reviewed=True)
        run = self._make_run("PROJ-960-shared", plan)
        self._fail(run, "0 rows")
        for cid in ("TC-2", "TC-3"):
            precheck.record_check(run, precheck.RecordInput(case_id=cid, index=1, status="pass", observed="1 row"))
        [b] = resolution_plans.propose(plan, run)
        self.assertEqual((b.cases, b.approval_id), (("TC-1",), "APR-1"))
        pick = next(p for p in b.plans if p.action == "approve")
        msg = resolution_plans.apply(run, "TC-1", pick.id)
        after = plan_file.load(run)
        self.assertEqual(after["approvals"]["items"][0], apr)  # byte for byte as the user approved it
        [new] = approvals.read(after).items[1:]
        self.assertEqual((new.id, new.cases, new.status), ("APR-2", ["TC-1"], "approved"))
        self.assertIn("applied to APR-2", msg)
        for cid in ("TC-2", "TC-3"):
            self.assertEqual(approvals.for_cases(after, [cid], ["/devices"]).may_change, [approvals.line(
                approvals.read(after).items[0])])  # fmt: skip
        mine = approvals.for_cases(after, ["TC-1"], ["/devices"]).may_change
        self.assertEqual(len(mine), 2, mine)  # the original action and the picked plan's

    def test_the_patch_is_built_from_the_raw_plan(self):
        """A parameter the scrub masks (a `PIN`) is shown and saved masked, and plan.json keeps its value: the
        approval is built from the raw plan, never merged in from its scrubbed copy."""
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Send quick command to Device-101",
            "target": "Device-101",
            "cases": ["TC-1"],
            "parameters": {"window": "", "PIN": "4321"},
            "status": "pending",
        }
        live = [{"route": "/schedules", "check": "Check scheduled tasks on Device-101", "expect": "0 due"}]
        plan = _ticket_plan([{"route": "/schedules", "live_checks": live}], items=[apr], reviewed=False)
        run = self._make_run("PROJ-931-raw", plan)
        self._fail(run, "Task due 09:00-09:30 UTC", busy=("2026-12-08 09:00-09:30 UTC",))
        _pin_checked_at(run)
        now = datetime(2026, 12, 8, 10, 2, tzinfo=UTC)
        [b] = resolution_plans.propose(plan_file.load(run), run, now=now, rules="")
        self.assertEqual(b.plans[0].approval_patch["parameters"]["PIN"], "[REDACTED]")
        self.assertNotIn("4321", run_folder.precheck(run).read_text())
        msg = resolution_plans.apply(run, "TC-1", "P1", now=now, rules="")
        self.assertNotIn("4321", msg)
        raw = json.loads(run_folder.plan(run).read_text())
        self.assertEqual(raw["approvals"]["items"][0]["parameters"]["PIN"], "4321")
        self.assertEqual(raw["approvals"]["items"][0]["status"], "approved")


class ImportedOnlyWhereUsed(Base):
    def test_window_predicates_and_live_check_refusals_never_load_resolution_plans(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from qa_sdet import audit, brief, cli_run, ops, plan_lint, precheck, windows; "
            "print('qa_sdet.resolution_plans' in sys.modules)"
        )
        r = subprocess.run([sys.executable, "-c", code, str(ROOT / "lib")], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "False"), r.stderr)
        importing = re.compile(r"^\s*from \. import [^\n]*\bresolution_plans\b", re.M)
        callers = {f.stem for f in (ROOT / "lib/qa_sdet").glob("*.py") if importing.search(f.read_text())}
        self.assertEqual(callers, {"cli_run"})  # inside its two handlers: precheck-plans and precheck-apply
