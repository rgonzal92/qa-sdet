"""Live precheck regression tests: plan_lint detection for all 3 evidence cases (scheduled conflict in window,
fallback with no eligible record, implicit existing-data need), approval no longer suppressing precondition
warnings, read-only precheck mode lifecycle, approval-table rendering, dispatch gate refusal on missing/failed/stale
prechecks, and recording BLOCKED (blocked_by: precheck) without spending an explorer run."""

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from support import MemBase, cli

from qa_sdet import approvals, audit, brief, core, ops, plan_file, plan_lint, precheck, report, run_folder


def _ticket_plan(cases, items=(), reviewed=True, key="PROJ-900"):
    return {
        "kind": "ticket",
        "title": key,
        "tickets": [
            {
                "key": key,
                "summary": "Precheck fixture",
                "overview": "Verifies live preconditions before dispatch.",
                "acs": [{"id": "AC-1", "text": "Feature works when live preconditions hold"}],
                "plan": {"test_data": "default QA tenant"},
            }
        ],
        "cases": [
            {
                "id": f"TC-{i}",
                "ticket": key,
                "ac": "AC-1",
                "title": f"Case {i}",
                "route": "/devices",
                "priority": "P1",
                "steps": ["Open /devices"],
                "expected": "Expected state shown",
                **c,
            }
            for i, c in enumerate(cases, 1)
        ],
        "approvals": {"reviewed": reviewed, "items": list(items)},
    }


class PrecheckEvidenceFixtures(MemBase):
    """Regression fixtures for the 3 observed v0.94.0 BLOCKED (setup) evidence cases."""

    def setUp(self):
        super().setUp()
        self.config(app="demo", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])

    def _make_run(self, name, plan):
        run = self.proj / "qa-out" / "tickets" / name
        run_folder.data(run).mkdir(parents=True)
        run_folder.plan(run).write_text(json.dumps(plan))
        return run

    def test_evidence_1_scheduled_conflict_in_window(self):
        """Evidence #1: prerequisite says no shared-group scheduled task is due during the approved window, and
        approval parameter says 'Confirm no task is due inside the window'."""
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Move test device into temporary group for window",
            "target": "device qa-sdet-dev-1",
            "cases": ["TC-1"],
            "parameters": {
                "window": "14:00-14:15",
                "check": "Confirm no task is due inside the window",
                "cleanup": "Move device back to original group",
            },
            "status": "approved",
        }
        plan_missing = _ticket_plan(
            [
                {
                    "route": "/devices",
                    "prerequisites": "No shared-group scheduled task is due during the approved window.",
                    "steps": ["Move qa-sdet-dev-1 into temp group", "Save", "Restore group"],
                }
            ],
            items=[apr],
        )
        run = self._make_run("PROJ-901-window", plan_missing)

        # 1. plan-lint flags BOTH live-state prerequisite without live_checks AND check-like approval parameter
        warns = plan_lint.approval_warnings(plan_missing, run)
        self.assertTrue(any("prerequisites reference live state" in w and "live_checks" in w for w in warns), warns)
        self.assertTrue(any("APR-1 parameter `check` reads like a live check" in w for w in warns), warns)

        # 2. Moving the check into live_checks clears both warnings, and gates dispatch until precheck runs
        apr_clean = {**apr, "parameters": {"window": "2026-12-08 14:20-14:35 UTC", "cleanup": "Move device back"}}
        plan = _ticket_plan(
            [
                {
                    "route": "/devices",
                    "prerequisites": "No shared-group scheduled task is due during the approved window.",
                    "steps": ["Move qa-sdet-dev-1 into temp group", "Save", "Restore group"],
                    "live_checks": [
                        {
                            "route": "/schedules",
                            "check": "No shared-group scheduled task is due during the approved window",
                            "expect": "0 tasks due; report upcoming due times",
                        }
                    ],
                }
            ],
            items=[apr_clean],
        )
        run_folder.plan(run).write_text(json.dumps(plan))
        self.assertEqual(plan_lint.approval_warnings(plan, run), [])

        # Before precheck: plan-lint shows MISSING beside APR-1 and dispatch refuses
        summary = plan_lint.audit_summary(plan, run)
        rendered = plan_lint.format_audit(summary)
        self.assertIn("LIVE CHECKS / PRECHECK:", rendered)
        self.assertIn("precheck: TC-1#1 MISSING", rendered)
        with self.assertRaisesRegex(core.BadInput, "has no precheck result"):
            plan_lint.gate(plan, run, "ticket", ["TC-1"])

        # Precheck runs and finds 3 recurring tasks due -> plan-lint displays failure next to APR-1, dispatch refuses
        precheck.record_check(
            run,
            precheck.RecordInput(
                case_id="TC-1",
                index=1,
                status="fail",
                observed="3 recurring tasks due inside 14:00-14:15; next conflict-free window 14:20-14:35 UTC",
            ),
        )
        rendered_fail = plan_lint.format_audit(plan_lint.audit_summary(plan, run))
        self.assertIn("precheck: TC-1#1 FAIL", rendered_fail)
        self.assertIn("3 recurring tasks due", rendered_fail)
        with self.assertRaisesRegex(core.BadInput, "failed.*3 recurring tasks"):
            plan_lint.gate(plan, run, "ticket", ["TC-1"])

        # After picking earliest short conflict-free window (14:20-14:35 UTC) and recording pass at 14:18 UTC:
        # dispatching immediately at 14:21 UTC (inside the early window) passes!
        raw = json.loads(run_folder.precheck(run).read_text())
        raw["checks"][0]["status"] = "pass"
        raw["checks"][0]["observed"] = "0 tasks due inside 14:20-14:35 UTC"
        raw["checks"][0]["checked_at"] = "2026-12-08T14:18:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        now_in_window = datetime(2026, 12, 8, 14, 21, tzinfo=UTC)
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now_in_window), [])

        # Stale: checked >60 min before approved window start -> refused
        raw["checks"][0]["checked_at"] = "2026-12-08T13:00:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        stale_before = precheck.refusals(plan, run, ["TC-1"], now=now_in_window)
        self.assertEqual(len(stale_before), 1)
        self.assertIn("more than 60 min before approved window", stale_before[0])

        # Stale: approved window already ended -> refused
        raw["checks"][0]["checked_at"] = "2026-12-08T14:18:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        stale_after = precheck.refusals(plan, run, ["TC-1"], now=datetime(2026, 12, 8, 14, 40, tzinfo=UTC))
        self.assertEqual(len(stale_after), 1)
        self.assertIn("already ended", stale_after[0])

    def test_evidence_2_fallback_with_no_eligible_record_and_precheck_block(self):
        """Evidence #2: case needs tenant with license X off + protocol B device, target_scope fallback says
        'one eligible device'; precheck finds none and user accepts BLOCKED without spending an explorer run."""
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Edit Tenant-B protocol B device configuration",
            "target": "Tenant-B",
            "cases": ["TC-1"],
            "parameters": {"fallback": "one eligible device"},
            "status": "approved",
        }
        plan_missing = _ticket_plan(
            [
                {
                    "route": "/devices",
                    "prerequisites": "Tenant-B has license X off and a device of protocol B",
                    "steps": ["Open Tenant-B devices", "Edit protocol B device setting"],
                }
            ],
            items=[apr],
        )
        run = self._make_run("PROJ-902-fallback", plan_missing)

        # plan-lint flags BOTH live-state prerequisite (license/protocol) AND eligible-record fallback
        warns = plan_lint.approval_warnings(plan_missing, run)
        self.assertTrue(any("prerequisites reference live state" in w for w in warns), warns)
        self.assertTrue(any("APR-1 fallback picks an eligible record" in w and "TC-1" in w for w in warns), warns)

        # Add live_checks with tenant, record failure, and accept BLOCKED via qa-mem precheck-block
        plan = _ticket_plan(
            [
                {
                    "route": "/devices",
                    "prerequisites": "Tenant-B has license X off and a device of protocol B",
                    "steps": ["Open Tenant-B devices", "Edit protocol B device setting"],
                    "live_checks": [
                        {
                            "route": "/devices",
                            "tenant": "Tenant-B",
                            "check": "Tenant-B has license X off and at least one protocol B device",
                            "expect": "license X = off and count(protocol B devices) > 0",
                        }
                    ],
                },
                {
                    "route": "/devices",
                    "title": "Other case on same route",
                    "steps": ["Check header on /devices"],
                },
            ],
            items=[apr],
        )
        run_folder.plan(run).write_text(json.dumps(plan))
        self.assertEqual(plan_lint.approval_warnings(plan, run), [])

        # Dispatch precheck pass and verify read-only brief shape
        out = ops.dispatch(self.con, run, "/devices", brief.Order(mode="precheck"))
        self.assertEqual(out["mode"], "precheck")
        self.assertEqual(out["slug"], "devices-precheck")
        self.assertEqual(out["check_count"], 1)
        brief_text = run_folder.brief(run, out["slug"]).read_text()
        self.assertIn("MAY CHANGE: nothing", brief_text)
        self.assertIn("PRECHECK TENANTS", brief_text)
        self.assertIn("Tenant-B", brief_text)
        self.assertIn("qa-mem precheck-record", brief_text)
        self.assertIn("live_checks: TC-1#1", brief_text)
        # Stop check owes TC-1#1 until recorded
        self.assertEqual(len(audit.owed(run, out["slug"]).todo), 1)

        # Record failure via CLI command
        rc, stdout, stderr = cli(
            "precheck-record",
            str(run),
            "TC-1",
            "1",
            "fail",
            "--observed",
            "Tenant-B has license X off, but 0 protocol B devices exist",
            "--tenant",
            "Tenant-B",
        )
        self.assertEqual((rc, stderr), (0, ""), (stdout, stderr))
        self.assertEqual(audit.owed(run, out["slug"]).todo, [])

        # Precheck teardown stops marker without writing REPORT.md or resetting approvals.reviewed
        buf = io.StringIO()
        with redirect_stdout(buf):
            ops.teardown(self.proj, run, out["slug"])
        self.assertIn("PRECHECK (", buf.getvalue())
        self.assertIn("next-action:", buf.getvalue())
        self.assertFalse((run / "REPORT.md").exists())
        self.assertTrue(json.loads(run_folder.plan(run).read_text())["approvals"]["reviewed"])

        # User accepts BLOCKED via qa-mem precheck-block (zero explorer run spent on TC-1)
        rc, stdout, stderr = cli("precheck-block", str(run), "TC-1")
        self.assertEqual((rc, stderr), (0, ""), (stdout, stderr))
        self.assertIn("run-precheck.json", stdout)
        self.assertEqual(precheck.blocked_ids(run), {"TC-1"})

        # Default dispatch on /devices skips TC-1 and dispatches only TC-2 (no refusal on TC-1!)
        dispatched = ops.dispatch(self.con, run, "/devices")
        self.assertEqual(dispatched["case_count"], 1)
        self.assertEqual(dispatched["held"], 1)
        self.assertEqual(run_folder.brief_fields(run, dispatched["slug"]).cases, ["TC-2"])
        ops.marker_stop(self.proj)

        # Report renders TC-1 as BLOCKED (precheck) with the observed failure text
        rep = report.render_report(run)
        self.assertIn("Precheck failed before dispatch:", rep)
        self.assertIn("0 protocol B devices exist", rep)

        # When ALL cases on a route are precheck-blocked, default dispatch refuses to waste an explorer run
        plan_one = _ticket_plan([plan["cases"][0]], items=[apr])
        run_folder.plan(run).write_text(json.dumps(plan_one))
        with self.assertRaisesRegex(core.BadInput, "already recorded BLOCKED by precheck"):
            ops.dispatch(self.con, run, "/devices")

    def test_evidence_3_implicit_existing_data_need_in_steps(self):
        """Evidence #3: case compares against an active alarm in steps with nothing stated in prerequisites."""
        plan_missing = _ticket_plan(
            [
                {
                    "route": "/dashboard",
                    "steps": [
                        "Open /dashboard",
                        "Compare the summary counter against an active alarm in the alerts drawer",
                    ],
                    "expected": "Summary counter matches the active alarm count",
                }
            ]
        )
        run = self._make_run("PROJ-903-implicit", plan_missing)

        warns = plan_lint.approval_warnings(plan_missing, run)
        self.assertTrue(any("steps implicitly depend on live data" in w and "live_checks" in w for w in warns), warns)

        # Adding a live_check resolves the lint warning
        plan_fixed = _ticket_plan(
            [
                {
                    **plan_missing["cases"][0],
                    "live_checks": [
                        {
                            "route": "/alarms",
                            "check": "At least one active alarm exists",
                            "expect": "active alarms count > 0",
                        }
                    ],
                }
            ]
        )
        self.assertEqual(plan_lint.approval_warnings(plan_fixed, run), [])

    def test_accept_blocked_override_and_ttl_and_build_staleness(self):
        """`precheck_override: 'accept_blocked'` lets dispatch run read-only; non-windowed checks expire by TTL,
        day rollover, or build mismatch; page-start in precheck mode writes precheck.json, not run-*.json."""
        plan = _ticket_plan(
            [
                {
                    "route": "/alarms",
                    "live_checks": [{"route": "/alarms", "check": "Active alarm exists", "expect": "count > 0"}],
                }
            ]
        )
        run = self._make_run("PROJ-904-stale", plan)

        # page-start in precheck mode records build into precheck.json without creating run-*.json
        d_out = ops.dispatch(self.con, run, "/alarms", brief.Order(mode="precheck"))
        live = (run, d_out["slug"], run_folder.brief_fields(run, d_out["slug"]))
        recorded = ops._record_start(live, {"status": "ok", "build": "2.1.0"}, {})
        self.assertEqual(recorded, "precheck.json")
        self.assertEqual(run_folder.run_files(run), [])
        self.assertEqual(precheck.load(run).build, "2.1.0")
        ops.marker_stop(self.proj)

        # Record pass on build 2.1.0
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="2 active alarms")
        )
        now = datetime.now(UTC)
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now, current_build="2.1.0"), [])

        # Build changed -> stale refusal
        bad_build = precheck.refusals(plan, run, ["TC-1"], now=now, current_build="2.2.0")
        self.assertEqual(len(bad_build), 1)
        self.assertIn("checked on build 2.1.0, current build is 2.2.0", bad_build[0])

        # Older than 4h TTL -> stale refusal
        bad_ttl = precheck.refusals(plan, run, ["TC-1"], now=now + timedelta(hours=5), current_build="2.1.0")
        self.assertEqual(len(bad_ttl), 1)
        self.assertIn("stale", bad_ttl[0])

        # precheck_override: "accept_blocked" passes gate even on failed check
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="fail", observed="0 active alarms")
        )
        self.assertEqual(len(precheck.refusals(plan, run, ["TC-1"], now=now)), 1)
        plan["cases"][0]["precheck_override"] = "accept_blocked"
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now), [])

    def test_malformed_live_checks_and_override_warned_at_write(self):
        plan = _ticket_plan(
            [
                {
                    "route": "/alarms",
                    "live_checks": [{"route": "/alarms", "check": "Missing expect"}],
                    "precheck_override": "bogus",
                }
            ]
        )
        run = self._make_run("PROJ-905-bad", plan)
        warns = plan_lint.write_warnings(plan, run)
        self.assertTrue(any("missing expect" in w for w in warns), warns)
        self.assertTrue(any("precheck_override" in w for w in warns), warns)


class ResolutionPlansIssueC(MemBase):
    """Issue C (C1-C5): after a failed/stale precheck, the coordinator proposes 2-4 complete resolution plans with zero
    blank parameters, computes earliest/shortest windows respecting qa-rules.md, handles always-due conflicts with
    'no window possible' + concrete alternatives, always appends the skip option, and applies the pick with
    reviewed: true so dispatch needs no further question."""

    def _make_run(self, key: str, plan: dict) -> Path:
        run = self.proj / "qa-out" / "tickets" / key
        run_folder.data(run).mkdir(parents=True, exist_ok=True)
        run_folder.plan(run).write_text(json.dumps(plan, indent=1))
        return run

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
        precheck.record_check(
            run,
            precheck.RecordInput(
                case_id="TC-1",
                index=1,
                status="fail",
                observed="Recurring task due 10:00-10:30 UTC on Device-101",
                busy=("2026-12-08 10:00-10:30 UTC",),
            ),
        )
        # Pin checked_at near fixed_now so staleness checks match fixed_now deterministically
        raw = json.loads(run_folder.precheck(run).read_text())
        raw["checks"][0]["checked_at"] = "2026-12-08T10:00:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))

        blockers = precheck.propose_plans(plan, run, now=fixed_now, rules="- Keep test windows at most 15 minutes.")
        self.assertEqual(len(blockers), 1)
        b = blockers[0]
        self.assertTrue(b["window_possible"])
        plans = b["plans"]
        self.assertGreaterEqual(len(plans), 2)
        self.assertLessEqual(len(plans), 4)
        self.assertTrue(plans[0]["recommended"])
        self.assertIn("(Recommended)", plans[0]["label"])
        self.assertEqual(plans[-1]["label"], precheck.SKIP_LABEL)
        self.assertEqual(plans[-1]["action"], "skip")
        # Earliest & shortest conflict-free slot after 10:00-10:30 busy is 10:30-10:45 UTC
        self.assertEqual(plans[0]["window"], "2026-12-08 10:30-10:45 UTC")
        # Every plan has complete fields and zero blank/placeholder parameters on approval_patch
        for p in plans:
            for field in ("changes", "target", "window", "baseline", "cleanup", "residual_risk"):
                self.assertTrue(p[field], (p["id"], field))
            if patch := p.get("approval_patch"):
                self.assertFalse(approvals.is_placeholder(patch["target"]), patch)
                self.assertFalse(approvals.is_vague_target(patch["target"]), patch)
                self.assertTrue(patch["parameters"])
                for k, v in patch["parameters"].items():
                    self.assertFalse(approvals.is_placeholder(v), (p["id"], k, v))

        # Apply P1 -> fills approval item + reviewed: true -> zero refusals at fixed_now!
        msg = precheck.apply_plan(run, "TC-1", "P1", now=fixed_now)
        self.assertIn("reviewed=true", msg)
        updated = plan_file.load(run)
        self.assertTrue(approvals.read(updated).reviewed)
        item = approvals.read(updated).items[0]
        self.assertEqual(item.status, "approved")
        self.assertEqual(item.parameters["window"], "2026-12-08 10:30-10:45 UTC")
        self.assertEqual(item.missing_params, [])
        self.assertEqual(approvals.for_cases(updated, ["TC-1"]).refusals, [])
        self.assertEqual(precheck.refusals(updated, run, ["TC-1"], now=fixed_now), [])

        # Markdown table formatter shows every required column
        table = precheck.format_plans(blockers, run)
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

    def test_compute_window_respects_project_time_rules(self):
        ev = precheck.CheckEval(
            item=precheck.LiveCheck("TC-1", 1, "/schedules", "check", "expect"),
            result=precheck.CheckResult(
                "TC-1", 1, "/schedules", "check", "expect", "fail", "busy", "2026-12-08T07:00:00Z"
            ),
            state="fail",
            reason="busy",
        )
        # Allowed hours 08:00-17:00 + max 10 min -> 07:30 jumps to 08:00-08:10
        rules = "- Allowed testing window: 08:00 to 17:00.\n- Keep windows at most 10 minutes."
        win, why = precheck.compute_window([ev], rules=rules, now=datetime(2026, 12, 8, 7, 30, tzinfo=UTC))
        self.assertEqual(win, "2026-12-08 08:00-08:10 UTC", why)
        # Blackout 12:00-13:00 -> 11:55 jumps to 13:00-13:10
        rules_blk = rules + "\n- No changes between 12:00 and 13:00."
        win2, _ = precheck.compute_window([ev], rules=rules_blk, now=datetime(2026, 12, 8, 11, 55, tzinfo=UTC))
        self.assertEqual(win2, "2026-12-08 13:00-13:10 UTC")
        # Weekdays only: Saturday 2026-12-12 -> rolls to Monday 2026-12-14 08:00-08:10
        rules_wk = rules + "\n- Weekdays only."
        win3, _ = precheck.compute_window([ev], rules=rules_wk, now=datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
        self.assertEqual(win3, "2026-12-14 08:00-08:10 UTC")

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
        self.assertEqual(plans[3]["label"], precheck.SKIP_LABEL)
        self.assertEqual(plans[3]["action"], "skip")

        # Applying P3 (out_of_scope) marks AC-1 excluded by user, appends out_of_scope, removes TC-1, leaves lint clean
        code, msg, err = cli("precheck-apply", str(run), "TC-1", "P3")
        self.assertEqual(code, 0, (msg, err))
        updated = plan_file.load(run)
        self.assertEqual(updated["cases"], [])
        self.assertTrue(updated["out_of_scope"])
        self.assertEqual(updated["tickets"][0]["acs"][0]["excluded"]["decided_by"], "user")
        self.assertEqual(plan_lint.uncovered_said(updated, updated["cases"], run), [])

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
        precheck.record_check(
            run,
            precheck.RecordInput(case_id="TC-1", index=1, status="fail", observed="0 protocol B devices in Tenant-B"),
        )
        blockers = precheck.propose_plans(plan, run)
        self.assertEqual(len(blockers), 1)
        plans = blockers[0]["plans"]
        self.assertEqual(plans[-1]["label"], precheck.SKIP_LABEL)
        skip_id = plans[-1]["id"]
        code, msg, err = cli("precheck-apply", str(run), "TC-1", skip_id)
        self.assertEqual(code, 0, (msg, err))
        self.assertIn("TC-1", precheck.blocked_ids(run))
        self.assertEqual(precheck.refusals(plan_file.load(run), run), [])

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
        precheck.record_check(
            run,
            precheck.RecordInput(
                case_id="TC-1",
                index=1,
                status="fail",
                observed="0 tasks named qa-sdet-task-1 found on /schedules",
                candidates=("qa-sdet-task-2",),
            ),
        )
        blockers = precheck.propose_plans(plan, run)
        self.assertEqual(len(blockers), 1)
        b = blockers[0]
        self.assertEqual(b["window_reason"], "not window-gated")
        self.assertEqual(b["plans"][0]["window"], precheck.NO_WINDOW_LABEL)
        self.assertEqual(b["plans"][1]["window"], precheck.NO_WINDOW_LABEL)
        self.assertNotIn("window", b["plans"][0]["approval_patch"]["parameters"])
        self.assertNotIn("window", b["plans"][1]["approval_patch"]["parameters"])

    def test_agency_timezone_resolution_and_short_window_warning(self):
        """Item B (Q3): 3-tier agency timezone resolution (--tz / precheck -> config / qa-rules.md -> OS local),
        IANA round-trip parsing, and <15 min short-window warning."""
        plan = _ticket_plan(
            [
                {
                    "route": "/schedules",
                    "steps": ["Run quick command on Device-101"],
                    "live_checks": [
                        {"route": "/schedules", "check": "Check scheduled tasks on Device-101", "expect": "0 due"}
                    ],
                }
            ],
            items=[
                {
                    "id": "APR-1",
                    "kind": "operational",
                    "summary": "Send quick command to Device-101",
                    "target": "Device-101",
                    "cases": ["TC-1"],
                    "parameters": {"window": ""},
                    "status": "pending",
                }
            ],
            reviewed=False,
        )
        run = self._make_run("PROJ-914-tz", plan)
        fixed_now = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)  # 14:00 CST (America/Chicago)

        # Tier 2b: qa-rules.md IANA zone when no --tz, precheck tz, or config timezone
        zi, tz_rules = precheck.resolve_timezone("", run, "- Verify agency clock in America/New_York.", cfg={})
        self.assertEqual(tz_rules, "America/New_York")
        self.assertIsNotNone(zi)

        # Tier 2a: config.json timezone beats qa-rules.md
        _, tz_cfg = precheck.resolve_timezone(
            "", run, "- Verify agency clock in America/New_York.", cfg={"timezone": "America/Denver"}
        )
        self.assertEqual(tz_cfg, "America/Denver")

        # Tier 1b: precheck-record --tz persists observed agency timezone and beats config/rules
        code, out, err = cli(
            "precheck-record",
            str(run),
            "TC-1",
            "1",
            "fail",
            "--observed",
            "Task due 14:00-14:15",
            "--busy",
            "2026-12-08 14:00-14:15 -06:00",
            "--tz",
            "America/Chicago",
        )
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(precheck.load(run).timezone, "America/Chicago")
        _, tz_pre = precheck.resolve_timezone("", run, "- America/New_York", cfg={"timezone": "America/Denver"})
        self.assertEqual(tz_pre, "America/Chicago")

        # Tier 1a: explicit --tz beats everything; invalid raises BadInput
        _, tz_exp = precheck.resolve_timezone("America/Los_Angeles", run, "", cfg={"timezone": "America/Denver"})
        self.assertEqual(tz_exp, "America/Los_Angeles")
        with self.assertRaises(core.BadInput):
            precheck.resolve_timezone("Not/A_Real_Zone", run)

        # compute_window formats with offset + IANA name and parse_window round-trips it
        raw = json.loads(run_folder.precheck(run).read_text())
        raw["checks"][0]["checked_at"] = "2026-12-08T20:00:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        blockers = precheck.propose_plans(plan, run, now=fixed_now, rules="")
        win = blockers[0]["plans"][0]["window"]
        self.assertEqual(win, "2026-12-08 14:15-14:30 -06:00 (America/Chicago)")
        parsed = precheck.parse_window(win, fixed_now)
        self.assertEqual(parsed, (datetime(2026, 12, 8, 20, 15, tzinfo=UTC), datetime(2026, 12, 8, 20, 30, tzinfo=UTC)))

        # Short rule-capped window (< 15 min) emits explicit runtime warning
        win_short, why_short = precheck.compute_window(
            [], rules="- Keep windows at most 10 minutes.", now=fixed_now, tz="America/Chicago"
        )
        self.assertEqual(win_short, "2026-12-08 14:05-14:15 -06:00 (America/Chicago)")
        self.assertIn("warning: 10 min is under the 15-min realistic explorer runtime", why_short)
        self.assertIn("will likely run out", precheck.short_window_warning("2026-12-08 14:00-14:03 -06:00"))
        self.assertEqual(precheck.short_window_warning("2026-12-08 14:00-14:15 -06:00"), "")


if __name__ == "__main__":
    unittest.main()
