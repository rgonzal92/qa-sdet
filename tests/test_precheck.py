"""Live precheck regression tests: plan_lint detection for all 3 evidence cases (scheduled conflict in window,
fallback with no eligible record, implicit existing-data need), approval no longer suppressing precondition
warnings, read-only precheck mode lifecycle, approval-table rendering, dispatch gate refusal on missing/failed/stale
prechecks, and recording BLOCKED (blocked_by: precheck) without spending an explorer run. The window solver's tests
are test_windows.py's, the resolution plans' test_resolution_plans.py's."""

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from unittest import mock

from support import MemBase, cli

from qa_sdet import approvals, audit, brief, brief_format, core, ops, plan_file, plan_lint, precheck, report, run_folder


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

    def test_a_timed_action_runs_only_inside_its_window_and_the_time_rules(self):
        """Found by the audit: qa-rules.md's time rules shaped the proposed windows only. With a night-only rule and
        every night busy, the recommended plan ran at once, by day, and an approved window not open yet ran too."""
        (self.proj / "qa-rules.md").write_text("- Live device commands only between 22:00 and 05:00.\n")
        self.config(app="demo", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], timezone="UTC")
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Send a reboot command to the test device",
            "target": "device qa-sdet-dev-1",
            "cases": ["TC-1"],
            "parameters": {"window": "2026-12-09 22:00-22:10 UTC"},
            "status": "approved",
        }
        plan = _ticket_plan([{"steps": ["Send reboot"]}, {}], items=[apr])
        run = self._make_run("PROJ-905-clock", plan)
        at = lambda h, m: datetime(2026, 12, 9, h, m, tzinfo=UTC)
        said = lambda p, h, m: [i.text for i in precheck.time_refusals(p, run, ["TC-1", "TC-2"], now=at(h, m))]
        self.assertIn("has not opened yet", said(plan, 14, 0)[0])
        self.assertEqual(said(plan, 22, 3), [])  # TC-2 has no timed approval: never refused
        self.assertIn("has ended", said(plan, 22, 30)[0])
        for window, h, m, want in (
            ("2026-12-09 14:00-14:10 UTC", 14, 2, "is inside the blocked time 05:00-22:00, against qa-rules.md"),
            (
                "none possible; execute immediately for 5 min while blocking task is paused",
                14,
                0,
                "a 5-min run from now",
            ),
        ):
            timed = _ticket_plan([{}], items=[{**apr, "parameters": {"window": window}}])
            got = said(timed, h, m)
            self.assertEqual(len(got), 1, got)
            self.assertIn(want, got[0])
            self.assertIn("(line 1)", got[0])
            self.assertEqual(said(timed, 23, 0) if "immediately" in window else [], [])
        # a saved-record change keeps no window; a declined, read-only or BLOCKED case asks for none
        record = {
            **apr,
            "summary": "Edit inactive scheduled task",
            "target": "task qa-sdet-1",
            "parameters": {"window": "2026-12-09 14:00-14:10"},
        }
        self.assertEqual(said(_ticket_plan([{}], items=[record]), 14, 2), [])
        self.assertEqual(said(_ticket_plan([{}], items=[{**apr, "status": "declined"}]), 14, 0), [])
        override = _ticket_plan([{"precheck_override": "accept_blocked"}], items=[apr])
        self.assertEqual(said(override, 14, 0), [])
        # the dispatch gate refuses on it: a window years ahead has not opened on any clock
        ahead = _ticket_plan([{}], items=[{**apr, "parameters": {"window": "2099-01-01 22:00-22:10 UTC"}}])
        run_folder.plan(run).write_text(json.dumps(ahead))
        with self.assertRaisesRegex(core.BadInput, "not now:\n- TC-1 .*has not opened yet"):
            plan_lint.gate(ahead, run, "ticket", ["TC-1"], ["/devices"])
        plan_lint.gate(ahead, run, "precheck", ["TC-1"], ["/devices"])  # a precheck reads only

    def test_a_check_is_stale_after_4_hours_never_at_utc_midnight(self):
        """Found by the audit: a check made at 23:58 UTC was stale at 00:02 ('not today'), 16:02 in Los Angeles."""
        item = precheck.LiveCheck("TC-1", 1, "/devices", "device online", "online")
        res = precheck.CheckResult(
            "TC-1", 1, "/devices", "device online", "online", "pass", "online", "2026-12-09T23:58:00Z"
        )
        at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=UTC)
        self.assertEqual(precheck._eval_one(item, res, [], at(10, 0, 2), None).state, "pass")
        self.assertEqual(precheck._eval_one(item, res, [], at(10, 3, 58), None).state, "pass")
        late = precheck._eval_one(item, res, [], at(10, 3, 59), None)
        self.assertEqual((late.state, "older than 4h TTL" in late.reason), ("stale", True))

    def test_baseline_and_cleanup_parameters_are_run_steps_not_live_checks(self):
        """Found in real use: each approval's `cleanup` (`... and verify removal`) was flagged as a live check to move
        into `live_checks`, three warnings on one case. A cleanup runs after the action: precheck can't verify it."""
        apr = {
            "id": "APR-1",
            "kind": "data_change",
            "summary": "Create a zone",
            "target": "zone qa-sdet-zone-1",
            "cases": ["TC-1"],
            "status": "pending",
            "parameters": {
                "baseline": "Confirm qa-sdet-zone-1 does not exist before creation",
                "cleanup": "Delete it in the UI and verify removal after reload",
                "restore_plan": "Make sure the list shows the original rows",
                "precondition": "Confirm no task is due",
            },
        }
        plan = _ticket_plan([{"steps": ["Create zone qa-sdet-zone-1", "Save"]}], items=[apr], reviewed=False)
        said = [i.text for i in plan_lint.approval_warnings(plan) if "reads like a live check" in i.text]
        self.assertEqual(len(said), 1, said)
        self.assertIn("parameter `precondition`", said[0])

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
        warns = [i.text for i in plan_lint.approval_warnings(plan_missing, run)]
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
        (stale_before,) = precheck.refusals(plan, run, ["TC-1"], now=now_in_window)
        self.assertEqual(
            (stale_before.source, stale_before.refuses, stale_before.cases), ("live check", True, ("TC-1",))
        )
        self.assertIn("more than 60 min before approved window", stale_before.text)

        # Stale: approved window already ended -> refused
        raw["checks"][0]["checked_at"] = "2026-12-08T14:18:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        (stale_after,) = precheck.refusals(plan, run, ["TC-1"], now=datetime(2026, 12, 8, 14, 40, tzinfo=UTC))
        self.assertIn("already ended", stale_after.text)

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
        warns = [i.text for i in plan_lint.approval_warnings(plan_missing, run)]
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

    def test_a_live_device_effect_with_no_live_check_is_warned(self):
        """A command sent to a device takes effect only from the state its record and the device are in: a case that
        sends one and reads neither first is named by the lint, and is quiet once a live check reads it."""
        apr = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Send a quick command running program 3",
            "target": "device qa-sdet-device-1",
            "cases": ["TC-1"],
            "parameters": {"window": ""},
            "status": "pending",
        }
        case = {"route": "/devices", "steps": ["Open the Commands dialog", "Pick program 3", "Click Send"]}
        plan = _ticket_plan([case], items=[apr], reviewed=False)
        run = self._make_run("PROJ-904-live-effect", plan)
        warns = [i.text for i in plan_lint.approval_warnings(plan, run)]
        self.assertTrue(any("APR-1 is a live device effect and TC-1 has no `live_checks`" in w for w in warns), warns)

        check = {"route": "/devices", "check": "Program 3 has a cycle length", "expect": "cycle length above 0"}
        checked = _ticket_plan([{**case, "live_checks": [check]}], items=[apr], reviewed=False)
        warns = [i.text for i in plan_lint.approval_warnings(checked, run)]
        self.assertFalse(any("is a live device effect and" in w for w in warns), warns)
        # a saved-record change sends nothing to a device: no such warning
        saved = {**apr, "summary": "Create a saved scheduler task", "target": "task qa-sdet-task-1", "parameters": {}}
        warns = [i.text for i in plan_lint.approval_warnings(_ticket_plan([case], items=[saved], reviewed=False), run)]
        self.assertFalse(any("is a live device effect and" in w for w in warns), warns)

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

        warns = [i.text for i in plan_lint.approval_warnings(plan_missing, run)]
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
        (bad_build,) = precheck.refusals(plan, run, ["TC-1"], now=now, current_build="2.2.0")
        self.assertIn("checked on build 2.1.0, current build is 2.2.0", bad_build.text)

        # Older than 4h TTL -> stale refusal
        (bad_ttl,) = precheck.refusals(plan, run, ["TC-1"], now=now + timedelta(hours=5), current_build="2.1.0")
        self.assertIn("stale", bad_ttl.text)

        # precheck_override: "accept_blocked" passes gate even on failed check
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="fail", observed="0 active alarms")
        )
        self.assertEqual(len(precheck.refusals(plan, run, ["TC-1"], now=now)), 1)
        plan["cases"][0]["precheck_override"] = "accept_blocked"
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now), [])

    def test_a_rewritten_live_check_reads_missing_until_precheck_runs_again(self):
        """#159: a result is the observation of the check as it was recorded. A plan whose check was rewritten since
        (another route, another check, another expect) has no result for it: missing, and the Dispatch gate refuses.
        An unchanged check still reads pass."""
        check = {"route": "/alarms", "check": "Active alarm exists", "expect": "count > 0"}
        plan = _ticket_plan([{"route": "/alarms", "live_checks": [dict(check)]}])
        run = self._make_run("PROJ-906-rewritten", plan)
        precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="2 active alarms", build="2.1.0")
        )
        now = datetime.now(UTC)
        [ev] = precheck.evaluate(plan, run, ["TC-1"], now=now, current_build="2.1.0")
        self.assertEqual(ev.state, "pass")
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now, current_build="2.1.0"), [])
        for field, value in (("route", "/alarms/archive"), ("check", "Cleared alarm exists"), ("expect", "count = 0")):
            with self.subTest(field=field):
                edited = json.loads(json.dumps(plan))
                edited["cases"][0]["live_checks"][0][field] = value
                [ev] = precheck.evaluate(edited, run, ["TC-1"], now=now, current_build="2.1.0")
                self.assertEqual(ev.state, "missing")
                self.assertIsNone(ev.result)
                self.assertIn(f"{field} changed since its precheck was recorded", ev.reason)
                (said,) = precheck.refusals(edited, run, ["TC-1"], now=now, current_build="2.1.0")
                self.assertIn("has no precheck result", said.text)
                self.assertIn(f"{field} changed since its precheck was recorded", said.text)
        # the same text spelled with other whitespace is the same check (record_check stores it flattened)
        respaced = json.loads(json.dumps(plan))
        respaced["cases"][0]["live_checks"][0]["check"] = "Active  alarm\nexists "
        [ev] = precheck.evaluate(respaced, run, ["TC-1"], now=now, current_build="2.1.0")
        self.assertEqual(ev.state, "pass")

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
        live = [i for i in plan_lint.read(plan, run) if i.source == "live check"]
        self.assertEqual([(i.cases, i.refuses) for i in live], [(("TC-1",), False)] * 2)
        self.assertIn("missing expect", live[0].text)
        self.assertIn("precheck_override", live[1].text)
        self.assertLessEqual({plan_lint.sentence(i) for i in live}, set(plan_lint.write_warnings(plan, run)))


REBOOT = {
    "id": "APR-1",
    "kind": "operational",
    "summary": "Send a reboot command to the test device",
    "target": "device qa-sdet-dev-1",
    "cases": ["TC-1"],
    "parameters": {"window": "2099-01-01 22:00-22:10 UTC"},
    "status": "approved",
}
NIGHT = "- Live device commands only between 22:00 and 05:00.\n"


class GateClock(PrecheckEvidenceFixtures):
    """Found by the audit of the dispatch gate (v0.100.5): what a case run read-only carries, the clock of a dispatch
    with no case, a window the gate can't read, and an operational action the live-effect words miss."""

    def setUp(self):
        super().setUp()
        self.config(app="demo", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], timezone="UTC")

    def test_a_case_run_read_only_carries_none_of_its_approvals(self):
        """`precheck_override: accept_blocked` exempted the case from the live-check and clock refusals, yet its
        approved reboot reached MAY CHANGE, and nothing told the explorer the case was read-only."""
        check = {"route": "/devices", "check": "Device online", "expect": "online"}
        plan = _ticket_plan([{"live_checks": [check], "precheck_override": "accept_blocked"}], items=[REBOOT])
        run = self._make_run("PROJ-920-read-only", plan)
        scoped = approvals.for_cases(plan, ["TC-1"], ["/devices"])
        self.assertEqual(scoped.may_change, [])
        self.assertEqual(len(scoped.read_only), 1)
        self.assertIn("TC-1", scoped.read_only[0])
        self.assertIn("Send a reboot command", scoped.read_only[0])
        out = ops.dispatch(self.con, run, "/devices")
        text = run_folder.brief(run, out["slug"]).read_text()
        ops.marker_stop(self.proj)
        self.assertEqual(brief_format.may_change(text), [])
        self.assertRegex(text, r"READ-ONLY CASES \([^\n]*\):\n- TC-1: [^\n]*Send a reboot command")
        # an item a case the run does carry needs too is in MAY CHANGE, and on the clock
        both = _ticket_plan(
            [{"live_checks": [check], "precheck_override": "accept_blocked"}, {}],
            items=[{**REBOOT, "cases": ["TC-1", "TC-2"]}],
        )
        run_folder.plan(run).write_text(json.dumps(both))
        self.assertEqual(len(approvals.for_cases(both, ["TC-1", "TC-2"], ["/devices"]).may_change), 1)
        with self.assertRaisesRegex(core.BadInput, "not now:\n- TC-2 .*has not opened yet"):
            plan_lint.gate(both, run, "ticket", ["TC-1", "TC-2"], ["/devices"])

    def test_the_override_ends_with_its_block_and_with_the_batch(self):
        """The override outlived what it was for: a precheck that passed later and a batch's end both left it on."""
        check = {"route": "/devices", "check": "Device online", "expect": "online"}
        plan = _ticket_plan([{"live_checks": [check], "precheck_override": "accept_blocked"}], items=[REBOOT])
        run = self._make_run("PROJ-921-unblock", plan)
        precheck.record_check(run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="online"))
        self.assertNotIn("precheck_override", plan_file.load(run)["cases"][0])
        run_folder.plan(run).write_text(json.dumps(plan))
        self.assertTrue(approvals.reset_run_approvals(run))
        self.assertNotIn("precheck_override", plan_file.load(run)["cases"][0])
        # a plan with no decision to reset still loses the override at the batch's end
        undecided = _ticket_plan([{"precheck_override": "accept_blocked"}], reviewed=False)
        run_folder.plan(run).write_text(json.dumps(undecided))
        self.assertTrue(approvals.reset_run_approvals(run))
        self.assertNotIn("precheck_override", plan_file.load(run)["cases"][0])

    def test_a_dispatch_with_no_case_is_on_the_clock(self):
        """An exploration's item names no case, only its page: time_refusals read the given cases alone, so its
        reboot ran whatever the time."""
        item = {**REBOOT, "cases": [], "routes": ["/devices"]}
        plan = {"kind": "explore", "targets": ["/devices"], "approvals": {"reviewed": True, "items": [item]}}
        run = self._make_run("PROJ-922-explore", plan)
        now = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
        (said,) = precheck.time_refusals(plan, run, [], ["/devices"], now=now)
        self.assertIn("has not opened yet", said.text)
        self.assertEqual(precheck.time_refusals(plan, run, [], ["/alarms"], now=now), [])
        with self.assertRaisesRegex(core.BadInput, "not now:\n- /devices .*has not opened yet"):
            plan_lint.gate(plan, run, "explore", [], ["/devices"])

    def test_a_window_the_gate_cannot_read_is_refused(self):
        """`tomorrow 14:00-14:10` read as today's 14:00 and `2:00 AM-2:10 AM` as no window at all, so the clock check
        let both run at once. The plugin's own immediate-run texts keep the run-from-now check."""
        (self.proj / "qa-rules.md").write_text(NIGHT)
        run = self._make_run("PROJ-923-unreadable", _ticket_plan([{}]))
        said = lambda window, h: [
            i.text
            for i in precheck.time_refusals(
                _ticket_plan([{}], items=[{**REBOOT, "parameters": {"window": window}}]),
                run,
                ["TC-1"],
                now=datetime(2026, 12, 9, h, 0, tzinfo=UTC),
            )
        ]
        for window in ("tomorrow 23:00-23:10", "12/10/2026 02:00-02:10", "2026-12-10 2:00 AM-2:10 AM", "ASAP"):
            with self.subTest(window):
                (got,) = said(window, 23)
                self.assertIn(f"its approved window ({window}) can't be read", got)
        for window in (
            "none possible; execute immediately for 5 min while blocking task is paused",
            "immediate 5-min run while blocking task paused",
            "immediate 5-min run on task-free candidate qa-sdet-dev-2",
        ):
            with self.subTest(window):
                self.assertEqual(said(window, 23), [])
                self.assertIn("a 5-min run from now", said(window, 14)[0])
        self.assertEqual(said("TBD", 23), [])  # a placeholder is the approval refusal's: never read as a window

    def test_a_window_with_a_zone_the_gate_cannot_read_is_refused(self):
        """#174: `EST` was ignored, so the window was read in the agency zone: at 14:05 Chicago (the window closed at
        13:10 there) it ran, and inside it it was refused. Now it reads as no window; `UTC+1` reads as an offset."""
        self.config(
            app="demo", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], timezone="America/Chicago"
        )
        run = self._make_run("PROJ-925-zone", _ticket_plan([{}]))
        said = lambda window, h, m: [
            i.text
            for i in precheck.time_refusals(
                _ticket_plan([{}], items=[{**REBOOT, "parameters": {"window": window}}]),
                run,
                ["TC-1"],
                now=datetime(2026, 12, 10, h, m, tzinfo=UTC),
            )
        ]
        for h, m in ((20, 5), (19, 5)):  # 14:05 and 13:05 Chicago
            (got,) = said("2026-12-10 14:00-14:10 EST", h, m)
            self.assertIn("can't be read", got)
            self.assertIn("IANA zone", got)
        self.assertEqual(said("2026-12-10 14:00-14:10 UTC+1", 13, 5), [])
        self.assertIn("has ended", said("2026-12-10 14:00-14:10 UTC+1", 14, 5)[0])

    def test_a_fresh_check_reads_its_window_in_the_agency_zone(self):
        """#176: the clock read an approved window in the agency zone and the live check's freshness in the clock's own
        zone, so a fresh check was refused as stale inside its open window when the two zones differ."""
        self.config(
            app="demo", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"], timezone="America/Chicago"
        )
        check = {"route": "/devices", "check": "Device online", "expect": "online"}
        item = {**REBOOT, "parameters": {"window": "2026-12-09 14:00-14:10"}}  # Chicago: 20:00-20:10 UTC
        plan = _ticket_plan([{"live_checks": [check]}], items=[item])
        run = self._make_run("PROJ-926-zone", plan)
        precheck.record_check(run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="online"))
        raw = json.loads(run_folder.precheck(run).read_text())
        raw["checks"][0]["checked_at"] = "2026-12-09T20:01:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        now = datetime(2026, 12, 9, 20, 5, tzinfo=UTC)  # 14:05 Chicago: the window is open
        self.assertEqual(precheck.time_refusals(plan, run, ["TC-1"], now=now), [])
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now), [])
        (late,) = precheck.refusals(plan, run, ["TC-1"], now=now + timedelta(minutes=10))
        self.assertIn("already ended", late.text)

    def test_another_page_s_window_never_stales_a_case_s_check(self):
        """#236: an approved item for another page (`routes: ["/maps"]`, no cases) whose window had ended staled every
        case's live check, and recording the check again changed nothing. A check's windows are the items a dispatch
        of its case on its page carries (approvals.carried), as the clock's are."""
        check = {"route": "/devices", "check": "Device D-1 online", "expect": "online"}
        maps = {
            "id": "APR-1",
            "kind": "operational",
            "summary": "Reboot device on the maps page",
            "target": "device qa-sdet-9",
            "cases": [],
            "routes": ["/maps"],
            "parameters": {"window": "2026-12-09 08:00-08:10 UTC"},
            "status": "approved",
        }
        plan = _ticket_plan([{"live_checks": [check]}], items=[maps])
        run = self._make_run("PROJ-927-routes", plan)
        precheck.record_check(run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="online"))
        raw = json.loads(run_folder.precheck(run).read_text())
        raw["checks"][0]["checked_at"] = "2026-12-09T18:34:00Z"
        run_folder.precheck(run).write_text(json.dumps(raw))
        now = datetime(2026, 12, 9, 18, 35, tzinfo=UTC)
        self.assertEqual(approvals.carried(plan, ["TC-1"], ["/devices"]), [])
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now), [])
        self.assertEqual(plan_lint.refusals(plan, run, ["TC-1"], ["/devices"]), [])
        # the same item on the case's page, or on every page, is the case's: its ended window stales the check
        for routes in (["/devices"], []):
            with self.subTest(routes=routes):
                mine = _ticket_plan([{"live_checks": [check]}], items=[{**maps, "routes": routes}])
                (said,) = precheck.refusals(mine, run, ["TC-1"], now=now)
                self.assertIn("already ended", said.text)

    def test_a_check_recorded_on_another_tenant_is_no_result(self):
        """#237: a pass recorded on one tenant counted as a fresh pass for a check the plan declares on another."""
        check = {"route": "/devices", "check": "Device D-1 online", "expect": "online", "tenant": "Agency A"}
        plan = _ticket_plan([{"live_checks": [check]}])
        run = self._make_run("PROJ-928-tenant", plan)
        now = lambda: datetime.now(UTC)
        record = lambda tenant: precheck.record_check(
            run, precheck.RecordInput(case_id="TC-1", index=1, status="pass", observed="online", tenant=tenant)
        )
        record("Agency A")
        self.assertEqual(precheck.refusals(plan, run, ["TC-1"], now=now()), [])
        respelled = json.loads(json.dumps(plan))
        respelled["cases"][0]["live_checks"][0]["tenant"] = "agency  a"
        self.assertEqual(precheck.refusals(respelled, run, ["TC-1"], now=now()), [])  # core.same_tenant's spelling
        moved = json.loads(json.dumps(plan))
        moved["cases"][0]["live_checks"][0]["tenant"] = "Agency B"
        [ev] = precheck.evaluate(moved, run, ["TC-1"], now=now())
        self.assertEqual((ev.state, ev.reason), ("missing", "tenant changed since its precheck was recorded"))
        (said,) = precheck.refusals(moved, run, ["TC-1"], now=now())
        self.assertIn("has no precheck result (tenant changed", said.text)
        record("Agency B")  # the plan's check is on Agency A
        [ev] = precheck.evaluate(plan, run, ["TC-1"], now=now())
        self.assertEqual(ev.state, "missing")
        # a check that names no tenant is read on whichever tenant the precheck was on
        anyone = json.loads(json.dumps(plan))
        del anyone["cases"][0]["live_checks"][0]["tenant"]
        self.assertEqual(precheck.refusals(anyone, run, ["TC-1"], now=now()), [])

    def test_a_block_is_the_attempt_s_that_recorded_it(self):
        """#250: a precheck blocked (session expired) left `status: blocked` in .data/precheck.json, so the next
        attempt's explorer could stop having recorded nothing. A block counts for the attempt that recorded it."""
        check = {"route": "/devices", "check": "Controller 5 is online", "expect": "online"}
        run = self._make_run("PROJ-929-attempts", _ticket_plan([{"live_checks": [check]}]))
        first = ops.dispatch(self.con, run, "/devices", brief.Order(mode="precheck"))
        slug = first["slug"]
        run_a = run_folder.brief_fields(run, slug).run_id
        precheck.record_start(run, slug, run_a, {"status": "blocked", "block_scope": "session", "reason": "expired"})
        self.assertEqual(audit.owed(run, slug).todo, [])  # its own block: it owes nothing
        self.assertEqual(precheck.attempt_doc(run, slug).status, "blocked")
        ops.marker_stop(self.proj)
        second = ops.dispatch(self.con, run, "/devices", brief.Order(mode="precheck"))
        self.assertNotEqual(run_folder.brief_fields(run, slug).run_id, run_a)
        (todo,) = audit.owed(run, second["slug"]).todo
        self.assertIn("record live check TC-1 #1", todo)
        doc = precheck.attempt_doc(run, slug)
        self.assertEqual((doc.status, doc.block_scope, doc.summary), ("ok", "", ""))
        self.assertEqual(precheck.load(run).status, "blocked")  # the file keeps it as it was recorded
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(ops.session, "close_qa_safely") as close:
            ops.teardown(self.proj, run, slug)  # teardown reads it the same way: no second "session expired"
        self.assertNotIn("recover_sso", buf.getvalue())
        self.assertIn('"action": "continue"', buf.getvalue())
        close.assert_not_called()

    def test_an_operational_action_is_on_the_clock_under_time_rules(self):
        """The live-effect words missed `Reboot device ...` and `Push firmware to receiver ...`: with no window
        parameter they ran by day under a night-only rule. Under time rules every approved operational item but a
        saved-record change is on the clock; with none, nothing is."""
        run = self._make_run("PROJ-924-operational", _ticket_plan([{}]))
        now = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
        for summary in (
            "Send a reboot command to the test device",
            "Reboot device qa-sdet-dev-1",
            "Push firmware to receiver qa-sdet-rx-1",
        ):
            plan = _ticket_plan([{}], items=[{**REBOOT, "summary": summary, "parameters": {}}])
            with self.subTest(summary):
                (self.proj / "qa-rules.md").write_text("")
                self.assertEqual(precheck.time_refusals(plan, run, ["TC-1"], now=now), [])
                (self.proj / "qa-rules.md").write_text(NIGHT)
                (got,) = precheck.time_refusals(plan, run, ["TC-1"], now=now)
                self.assertIn("a 5-min run from now (14:00) is inside the blocked time 05:00-22:00", got.text)
                self.assertEqual(precheck.time_refusals(plan, run, ["TC-1"], now=now.replace(hour=23)), [])
        record = {**REBOOT, "summary": "Edit inactive scheduled task", "target": "task qa-sdet-1", "parameters": {}}
        self.assertEqual(precheck.time_refusals(_ticket_plan([{}], items=[record]), run, ["TC-1"], now=now), [])
        # a run from now is as long as the rules' length limits make it, as the solver's window is: never refused for it
        reboot = _ticket_plan([{}], items=[{**REBOOT, "parameters": {}}])
        for rules in ("- Keep windows at least 30 minutes.\n", "- Keep windows at most 3 minutes.\n"):
            (self.proj / "qa-rules.md").write_text(rules)
            self.assertEqual(precheck.time_refusals(reboot, run, ["TC-1"], now=now), [], rules)


if __name__ == "__main__":
    unittest.main()
