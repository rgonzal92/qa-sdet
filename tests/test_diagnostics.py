"""The plugin log's analyzer (qa_sdet.diagnostics): runs and evidence-backed findings in three tiers from the parsed
log. Plain values only: this file is not on .gitleaks.toml's list, so nothing in it may look like a secret."""

import json
import re
import unittest

from support import ROOT  # also puts lib/ on sys.path

from qa_sdet import diagnostics as dg

V = "0.27.0"


def ev(event_type, sec=0, **fields):
    """One logged event, `sec` seconds after 10:00 on 2026-12-01."""
    v = fields.pop("v", V)
    return {
        "ts": f"2026-12-01T{10 + sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}Z",
        "v": v,
        "type": event_type,
        **fields,
    }


def summary(slug="form", run="2026-12-01-PROJ-1-zones", sec=0, **fields):
    """A completed ticket run's run_summary, its trace healthy."""
    base = {
        "run": run,
        "slug": slug,
        "run_id": f"ticket-{slug}-{run}",
        "mode": "ticket",
        "route": f"/{slug}",
        "status": "COMPLETED",
        "stop_reason": "all_cases_run",
        "block_scope": "",
        "build_known": True,
        "missing_run_file": False,
        "audit_issues": 0,
        "bugs_found": 0,
        "turns": 20,
        "duration_s": 300,
        "calls": 20,
        "approved": 20,
        "unapproved": 0,
        "denied": 0,
        "approved_s": 10.0,
        "unapproved_s": 0.0,
        "model_s": 120.0,
        "after_cases_s": 10.0,  # a summary of a version before 0.35: still read, the field ignored
        "trace_s": 280.0,
        "fail_calls": 0,
        "verbs": {"click": {"n": 6, "s": 4.0, "fail": 0}, "snapshot": {"n": 8, "s": 3.0, "fail": 0}},
    }
    return ev("run_summary", sec, **{**base, **fields})


def usage(agent="a1", sec=0, **fields):
    base = {
        "role": "qa-explorer",
        "agent": agent,
        "models": ["claude-haiku-4-5"],
        "requests": 30,
        "peak_prompt": 60000,
        "over_100k": 0,
        "input": 300,
        "cache_read": 900000,
        "cache_write": 60000,
        "output": 9000,
    }
    return ev("agent_usage", sec, **{**base, **fields})


def codes(events, **kw):
    return {f.code: f.tier for f in dg.analyze(events, **kw).findings}


HEALTHY = [
    *(summary(slug=s, sec=i * 600) for i, s in enumerate(("form", "list", "zones", "map"))),
    usage("a1"),
    usage("a2"),
    ev("user_note", kind="nuisance", text="the report is long", agent="user"),
    ev("nudge", agent="qa-explorer", kind="spin", detail="8 calls without progress"),
    ev("tool_fail", agent="qa-explorer", cmd="playwright-cli -s=qa click e5", error="Ref e5 not found"),
    ev("denial", layer="guard", agent="qa-explorer", reason="playwright-cli cookie-list blocked: x", call="x"),
    ev("notice", kind="cases_held", run="2026-12-01-PROJ-1-zones", slug="form", given=2, held=3),
    ev("stop_bounce", agent="qa-explorer", kind="verify_run", items=["record stop_reason"]),
    ev("notice", kind="ingest_retry", file="run-form.json", error_type="OperationalError", detail="database is locked"),
    ev("run_summary", run="init", slug="code-map-frontend", mode="map", status="COMPLETED", rows=40, dropped_rows=0),
]

# rule: (tier, events that make it fire, the closest events that must not)
CASES = {
    "hook_errors": (
        "confirmed",
        [ev("hook_error", hook="pretooluse", agent="qa-explorer", error_type="RuntimeError", detail="boom")],
        [],
    ),
    "missing_run_files": (
        "confirmed",
        [summary(status="MISSING", missing_run_file=True, build_known=False)],
        [summary()],
    ),
    "bounce_unresolved": (
        "confirmed",
        [ev("notice", kind="bounce_unresolved", agent="qa-explorer", items=["record stop_reason"])],
        [ev("notice", kind="cases_held", given=1, held=2)],
    ),
    "ingest_or_report_failures": (
        "confirmed",
        [ev("notice", kind="report_error", run="r", error_type="TypeError", detail="boom")],
        [
            ev("notice", kind="ingest_retry", error_type="OperationalError", detail="database is locked", sec=i)
            for i in range(2)
        ],
    ),
    "browser_close_hung": ("confirmed", [ev("notice", kind="browser_close_hung", killed=True)], []),
    "build_detection_broken": (
        "confirmed",
        [summary(slug="a", build_known=False), summary(slug="b", build_known=False), summary(slug="c")],
        [summary(slug="a", build_known=False), summary(slug="b"), summary(slug="c")],
    ),
    "recurring_cli_errors": (
        "confirmed",
        [ev("cli_error", sec=i * 30, cmd="case", exit_code=2, reason="case: unknown status") for i in range(2)],
        [
            ev("cli_error", cmd="case", exit_code=2, reason="case: unknown status"),
            ev("cli_error", sec=30, cmd="record", exit_code=2, reason="record: bad JSON"),
        ],
    ),
    "incomplete_or_blocked_runs": (
        "suspected",
        [
            summary(slug="a", status="INCOMPLETE", stop_reason="diminishing_returns"),
            summary(slug="b", status="BLOCKED", block_scope="session"),
        ],
        [summary(slug="a", status="INCOMPLETE"), summary(slug="b"), summary(slug="c"), summary(slug="d")],
    ),
    "route_failure_hotspot": (
        "suspected",
        [
            summary(run="r1", status="INCOMPLETE"),
            summary(run="r2", status="BLOCKED"),
            summary(slug="list"),
            summary(slug="map"),
            summary(slug="zones"),
        ],
        [
            summary(slug="a", status="INCOMPLETE"),
            summary(slug="b", status="BLOCKED"),
            summary(slug="list"),
            summary(slug="map"),
            summary(slug="zones"),
        ],
    ),
    "recurring_tool_failures": (
        "suspected",
        [
            ev("tool_fail", sec=i, agent="qa-explorer", cmd=f"playwright-cli -s=qa click e{i + 5}", error="x")
            for i in range(3)
        ],
        [
            ev("tool_fail", sec=i, agent="qa-explorer", cmd=f"playwright-cli -s=qa click e{i + 5}", error="x")
            for i in range(2)
        ],
    ),
    "recurring_denials": (
        "suspected",
        [
            ev(
                "denial",
                layer="guard",
                agent="qa-explorer",
                reason=f"playwright-cli goto to non-allowlisted host: {h}.example (allowed: x)",
                call="x",
            )
            for h in ("a", "b")
        ],
        [
            ev(
                "denial",
                layer="guard",
                agent="qa-explorer",
                reason="playwright-cli goto to non-allowlisted host: a.example",
                call="x",
            )
        ],
    ),
    "recurring_stop_bounces": (
        "suspected",
        [
            ev("stop_bounce", agent="qa-explorer", kind="verify_run", items=[f"TC-{n} has no status in run-{s}.json"])
            for n, s in ((3, "zones"), (7, "form"))
        ],
        [
            ev("stop_bounce", agent="qa-explorer", kind="verify_run", items=["TC-3 has no status in run-zones.json"]),
            ev("stop_bounce", agent="qa-explorer", kind="verify_run", items=["BUG-1 is not in the run file's bugs"]),
        ],
    ),
    "browser_degradation": (
        "suspected",
        [ev("notice", kind="pw_client_fallback", detail="Cannot find module")],
        [ev("notice", kind="warm_start_fallback", step="tab-new")],
    ),
    "audit_quality_gaps": (
        "suspected",
        [summary(slug="a", audit_issues=1), summary(slug="b", audit_issues=2)],
        [summary(slug="a", audit_issues=1), summary(slug="b")],
    ),
    "slow_permission_checks": (
        "opportunity",
        [summary(unapproved=3, approved=17, unapproved_s=20.0, blockers={"jq": 2, "a loop": 1})],
        [summary(unapproved=2, approved=18, unapproved_s=6.0, blockers={"jq": 2})],
    ),
    "slow_or_flaky_verbs": (
        "opportunity",
        [summary(verbs={"click": {"n": 10, "s": 30.0, "fail": 0}, "snapshot": {"n": 10, "s": 10.0, "fail": 0}})],
        [summary(verbs={"click": {"n": 10, "s": 15.0, "fail": 1}, "snapshot": {"n": 10, "s": 10.0, "fail": 0}})],
    ),
    "token_price_cliff": ("opportunity", [usage(peak_prompt=104000, over_100k=2)], [usage(), usage("a2")]),
    "browser_output_bloat": (
        "opportunity",
        [summary(snapshots={"inline": 3})],
        [summary(snapshots={"inline": 2, "file": 9, "scoped": 5}, pw_bytes=90000, pw_max_bytes=32767, image_reads=7)],
    ),
    "file_lint_friction": (
        "opportunity",
        [ev("nudge", sec=i, agent="qa-explorer", kind="file_lint", file_kind="draft", detail="x") for i in range(2)],
        [
            ev("nudge", agent="qa-explorer", kind="file_lint", file_kind="draft", detail="x"),
            ev("nudge", sec=1, agent="qa-explorer", kind="file_lint", file_kind="spec", detail="x"),
        ],
    ),
    "user_and_agent_feedback": (
        "opportunity",
        [ev("user_note", agent="user", kind="bug", text="the report lost a case")],
        [ev("user_note", agent="user", kind="idea", text="a shorter report")],
    ),
}


class Findings(unittest.TestCase):
    def test_a_healthy_log_has_no_finding(self):
        a = dg.analyze(HEALTHY)
        self.assertEqual([f.code for f in a.findings], [])
        self.assertEqual((a.total_events, len(a.runs), a.versions), (len(HEALTHY), 5, [V]))

    def test_each_rule_fires_at_its_threshold_and_not_below(self):
        for code, (tier, firing, quiet) in CASES.items():
            with self.subTest(code=code):
                self.assertEqual(codes(firing).get(code), tier)
                self.assertNotIn(code, codes(quiet))

    def test_more_shapes_that_count(self):
        """The second way into a rule: a broken memory DB once, a denial of the plugin's own tools by Claude Code, a
        flaky verb, a prompt cache that mostly misses, two agent notes, a stuck memory DB lock."""
        db = ev("cli_error", cmd="search", exit_code=1, reason="the memory DB failed: database disk image is malformed")
        self.assertEqual(codes([db]).get("recurring_cli_errors"), "confirmed")
        own = ev("denial", layer="claude-code", agent="main", reason="denied by Claude Code", call="qa-mem card /zones")
        self.assertEqual(codes([own]).get("recurring_denials"), "suspected")
        (twice,) = (f for f in dg.analyze([own, own]).findings if f.code == "recurring_denials")
        self.assertEqual(twice.count, 2)  # #229: a repeated one was counted as a rule's hit and as its own, 4
        flaky = summary(verbs={"fill": {"n": 5, "s": 3.0, "fail": 2}})
        self.assertEqual(codes([flaky]).get("slow_or_flaky_verbs"), "opportunity")
        missed = [usage(f"a{i}", cache_read=1000, cache_write=50000, input=200, requests=2) for i in range(3)]
        self.assertEqual(codes(missed).get("token_price_cliff"), "opportunity")
        said = [ev("agent_note", run="r", slug="a", text="x"), ev("user_note", kind="idea", agent="user", text="y")]
        self.assertEqual(codes(said).get("user_and_agent_feedback"), "opportunity")
        locked = [
            ev("notice", sec=i, kind="ingest_retry", error_type="OperationalError", detail="database is locked")
            for i in range(dg.LOCK_RETRIES)
        ]
        self.assertEqual(codes(locked).get("ingest_or_report_failures"), "confirmed")
        unread = [ev("notice", kind="build_unreadable", source="selector", detail="x") for _ in range(2)]
        self.assertEqual(codes(unread).get("build_detection_broken"), "confirmed")
        old = [ev("nudge", agent="qa-explorer", kind=k, detail="x") for k in ("extras", "stuck", "spin", "slow_call")]
        self.assertEqual(codes(old), codes(HEALTHY))  # an older log's nudges (none since 0.35) find nothing
        expired = [ev("notice", kind="session_expired", stage="page_start", cause="sso_or_form") for _ in range(2)]
        expired.append(ev("notice", kind="session_handoff", mode="full", cookies_added=3))
        self.assertEqual(codes(expired).get("recurring_session_expiry"), "suspected")
        outage = [ev("notice", kind="session_transient_error", stage="page_start", status=503) for _ in range(4)]
        outage += [ev("notice", kind="session_recovered", cause="silent_sso_redirect") for _ in range(3)]
        self.assertNotIn("recurring_session_expiry", codes(outage))  # an outage and a silent sign-in are no expiry
        degraded = [ev("notice", kind="warm_start_fallback", step="tab-new"), ev("notice", kind="probe_failed")]
        failed_config = [ev("notice", kind="pi_subagent_config_error", agent="qa-mapper")] * 2
        self.assertEqual(codes(failed_config).get("browser_degradation"), "suspected")  # Pi refused the config
        self.assertEqual(codes(degraded).get("browser_degradation"), "suspected")
        matched = [ev("nudge", sec=i, agent="qa-explorer", kind="draft_match", detail="x") for i in range(3)]
        self.assertNotIn("file_lint_friction", codes(matched))  # advisory draft_match is no formatting failure
        missing = [summary(slug=f"m{i}", status="UNKNOWN", missing_run_file=True, build_known=False) for i in range(2)]
        self.assertNotIn("build_detection_broken", codes(missing))  # missing run files never read a build

    def test_a_composite_qa_mem_verb_is_never_slow_but_may_be_flaky(self):
        """Found in a digest: `slow: 3 calls, 34s, 0 failed: qa-mem:run-cases`. run-cases, page-start, body-check and
        finish each run many browser actions in one call: their time is no single action's latency. A failing one still
        counts."""
        for verb in sorted(dg.COMPOSITE_VERBS):
            with self.subTest(verb=verb):
                slow = summary(verbs={verb: {"n": 3, "s": 34.0, "fail": 0}, "click": {"n": 10, "s": 5.0, "fail": 0}})
                self.assertNotIn("slow_or_flaky_verbs", codes([slow]))
                flaky = summary(verbs={verb: {"n": 4, "s": 40.0, "fail": 2}})
                (f,) = [f for f in dg.analyze([flaky]).findings if f.code == "slow_or_flaky_verbs"]
                self.assertEqual([e["label"] for e in f.evidence], ["flaky: 4 calls, 40s, 2 failed"])
        self.assertEqual(
            dg.COMPOSITE_VERBS, {"qa-mem:run-cases", "qa-mem:page-start", "qa-mem:body-check", "qa-mem:finish"}
        )
        slow = summary(
            verbs={"qa-mem:run-cases": {"n": 3, "s": 34.0, "fail": 0}, "click": {"n": 10, "s": 30.0, "fail": 0}}
        )
        (f,) = [f for f in dg.analyze([slow]).findings if f.code == "slow_or_flaky_verbs"]
        self.assertEqual([e["value"] for e in f.evidence], ["click"])  # a browser verb as slow is still named

    def test_browser_output_that_fills_the_prompt_is_named_with_its_counts(self):
        """A run's inline snapshots, its largest browser output or its image reads, each past its threshold: the counts
        and where the cheaper ways are; numbers and the run only, so the digest can anonymize it."""
        self.assertEqual(codes([summary(pw_max_bytes=dg.BLOAT_BYTES)]).get("browser_output_bloat"), "opportunity")
        self.assertEqual(codes([summary(image_reads=dg.BLOAT_IMAGES)]).get("browser_output_bloat"), "opportunity")
        runs = [
            summary(slug="a", snapshots={"inline": 4, "boxes": 1}, pw_bytes=150000, pw_max_bytes=40000, image_reads=9),
            summary(slug="b", image_reads=8),
            summary(slug="c", snapshots={"inline": 1}, pw_max_bytes=2000, image_reads=2),  # below each: not named
            ev("run_summary", run="init", slug="code-map-frontend", mode="map", status="COMPLETED"),
        ]
        (f,) = [f for f in dg.analyze(runs).findings if f.code == "browser_output_bloat"]
        self.assertEqual((f.tier, f.category, f.count), ("opportunity", "cost", 2))
        said = json.dumps(f.evidence)
        for want in ("4 inline", "40,000", "9 image", "8 image"):
            self.assertIn(want, said)
        self.assertEqual([e["value"] for e in f.evidence if e["kind"] == "run"], [runs[0]["run"]] * 2)
        doc, section = re.search(r"`([\w/.-]+\.md)`, `(## [^`]+)`", f.suggestion).groups()
        self.assertIn(f"\n{section}\n", (ROOT / doc).read_text())  # the section it sends you to is there

    def test_a_broken_log_or_an_evicted_cursor_is_a_finding(self):
        self.assertEqual(codes([], bad_lines=2).get("log_integrity"), "confirmed")
        self.assertEqual(codes([], cursor_evicted=True).get("log_integrity"), "confirmed")
        self.assertNotIn("log_integrity", codes(HEALTHY))

    def test_findings_come_confirmed_first_then_by_count(self):
        events = [
            ev("user_note", agent="user", kind="bug", text="x"),
            *(ev("notice", sec=i, kind="warm_start_fallback", step="tab-new") for i in range(3)),
            ev("hook_error", hook="posttooluse", error_type="KeyError", detail="k"),
            *(ev("notice", sec=i, kind="browser_close_hung", killed=True) for i in range(2)),
        ]
        got = [(f.tier, f.code, f.count) for f in dg.analyze(events).findings]
        self.assertEqual(
            got,
            [
                ("confirmed", "browser_close_hung", 2),
                ("confirmed", "hook_errors", 1),
                ("suspected", "browser_degradation", 3),
                ("opportunity", "user_and_agent_feedback", 1),
            ],
        )
        for f in dg.analyze(events).findings:
            self.assertTrue(f.title and f.suggestion and f.evidence, f.code)
            self.assertTrue(all({"label", "kind", "value"} <= set(e) for e in f.evidence), f.code)
            self.assertTrue(all(e["kind"] in dg.EVIDENCE_KINDS for e in f.evidence), f.code)


class VersionRegression(unittest.TestCase):
    def runs(self, v, n, bad=0, at=0):
        return [
            summary(slug=f"p{i}", run=f"r-{v}", v=v, sec=at + i, status="INCOMPLETE" if i < bad else "COMPLETED")
            for i in range(n)
        ]

    def test_a_newer_version_that_fails_more_runs_is_suspected(self):
        events = self.runs("0.9.0", 3) + self.runs("0.10.0", 3, bad=2, at=100)  # 0.10 is newer: by number, not text
        found = {f.code: f for f in dg.analyze(events).findings}
        self.assertEqual(found["version_regression"].tier, "suspected")
        self.assertIn("0.10.0", json.dumps(found["version_regression"].evidence))
        older_worse = self.runs("0.10.0", 3, at=100) + self.runs("0.9.0", 3, bad=2)
        self.assertNotIn("version_regression", codes(older_worse))

    def test_more_friction_per_run_on_the_newer_version_is_suspected(self):
        fails = [
            ev("tool_fail", sec=200 + i, v="0.27.0", agent="qa-explorer", cmd=f"qa-mem x{i}", error="e")
            for i in range(4)
        ]
        events = self.runs("0.26.0", 3) + [ev("nudge", v="0.26.0", kind="spin", agent="qa-explorer")]
        self.assertIn("version_regression", codes(events + self.runs("0.27.0", 3, at=100) + fails))
        self.assertNotIn("version_regression", codes(events + self.runs("0.27.0", 3, at=100) + fails[:2]))

    def test_too_few_runs_of_a_version_say_nothing(self):
        self.assertNotIn("version_regression", codes(self.runs("0.26.0", 3) + self.runs("0.27.0", 2, bad=2, at=100)))
        self.assertNotIn("version_regression", codes(self.runs("unknown", 3) + self.runs("0.27.0", 3, bad=3, at=100)))

    def test_main_session_planning_and_cli_friction_do_not_skew_version_regression(self):
        """Main-session plan.json nudges, main-session CLI errors, and mapper lint never inflate explorer friction/run."""
        main_noise = [
            *(
                ev("nudge", sec=200 + i, v="0.27.0", agent="main", kind="file_lint", file_kind="plan", run="r-0.27.0")
                for i in range(15)
            ),
            *(ev("cli_error", sec=250 + i, v="0.27.0", cmd="inbox", exit_code=1, reason="bad field") for i in range(6)),
            *(
                ev("nudge", sec=280 + i, v="0.27.0", agent="qa-mapper", kind="code_map_lint", run="init")
                for i in range(6)
            ),
        ]
        older = self.runs("0.26.0", 3) + [ev("nudge", v="0.26.0", kind="spin", agent="qa-explorer")]
        newer = self.runs("0.27.0", 3, at=100) + main_noise
        got = codes(older + newer)
        self.assertNotIn("version_regression", got)
        self.assertIn("file_lint_friction", got)
        self.assertIn("recurring_cli_errors", got)
        # An explorer CLI error carrying run_id still counts toward version_regression
        run_cli = [
            ev(
                "cli_error",
                sec=300 + i,
                v="0.27.0",
                cmd="evidence",
                exit_code=1,
                run="r-0.27.0",
                run_id="ticket-p0-r-0.27.0",
            )
            for i in range(4)
        ]
        self.assertIn("version_regression", codes(older + self.runs("0.27.0", 3, at=100) + run_cli))


class Normalize(unittest.TestCase):
    def test_a_snapshot_ref_is_one_shape(self):
        shapes = {dg.norm_tool_cmd(f"playwright-cli -s=qa click {r}") for r in ("e5", "e12", "f1e3")}
        self.assertEqual(shapes, {"playwright-cli -s=qa click <ref>"})
        self.assertEqual(dg.norm_tool_cmd("qa-mem case --slug form TC-1 PASS"), "qa-mem case --slug form TC-1 PASS")

    def test_a_bounce_item_loses_its_case_bug_page_and_folder(self):
        items = [
            "TC-3 has no status in run-zones.json",
            "TC-12 has no status in run-form-2.json",
        ]
        self.assertEqual(len({dg.norm_bounce_item(x) for x in items}), 1)
        files = ["empty bodies-zones.json", "empty bodies-form.json"]  # every page file run_folder names (#22 review)
        self.assertEqual({dg.norm_bounce_item(x) for x in files}, {"empty bodies-<slug>.json"})
        a = "this run has no run-form.json yet: record each case with `qa-mem case '/tmp/a/qa-out/2026-12-01-PROJ-1' --slug form`"
        b = "this run has no run-list.json yet: record each case with `qa-mem case '/home/u/qa-out/PROJ-2-x' --slug list`"
        self.assertEqual(dg.norm_bounce_item(a), dg.norm_bounce_item(b))
        self.assertNotIn("PROJ", dg.norm_bounce_item(a))

    def test_a_bounce_items_quote_runs_past_an_apostrophe_and_to_the_end_when_left_open(self):
        """Found by the audit: the quote rule stopped at an apostrophe (`can't`) and left an unclosed quote alone."""
        for item in (
            "bug 'Depot manager can't reassign Northgate crews' has no draft",
            "case TC-2 step 3: can't parse capture target 'Northgate crew roster total'",
            "case TC-2 step 3: no element matches 'Northgate crew roster tot",
        ):
            with self.subTest(item=item):
                self.assertNotIn("Northgate", dg.norm_bounce_item(item))
        self.assertEqual(dg.norm_bounce_item("bug 'Depot can't move' has no draft"), "bug '…' has no draft")

    def test_a_denial_reason_keeps_its_rule_not_its_host(self):
        reasons = [
            f"playwright-cli goto to non-allowlisted host: {h} (allowed: ['qa.example'])" for h in ("a.x", "b.y")
        ]
        self.assertEqual({dg.norm_denial_rule(r) for r in reasons}, {"playwright-cli goto to non-allowlisted host"})
        self.assertEqual(dg.norm_denial_rule("mcp__acme_tools__run_query denied"), "mcp__acme_tools__*")


class Dedup(unittest.TestCase):
    def test_a_failed_qa_mem_call_counts_once(self):
        """usage.log_cli_error and the PostToolUseFailure hook both log a failing `qa-mem` call: the tool_fail of a
        bare call within 2 s of its cli_error goes; a chained call, one without its cli_error, or another run's stays."""
        events = [
            ev(
                "tool_fail",
                sec=0,
                agent="qa-explorer",
                cmd="qa-mem case /r --slug a TC-1 PASS",
                run="r",
                error="exit 2",
            ),
            ev("cli_error", sec=1, cmd="case", exit_code=2, reason="x", run="r"),
            ev(
                "tool_fail",
                sec=10,
                agent="qa-explorer",
                cmd="qa-mem case /r --slug a TC-2 PASS && playwright-cli snapshot",
                error="exit 2",
            ),
            ev("cli_error", sec=10, cmd="case", exit_code=2, reason="x"),
            ev("tool_fail", sec=20, agent="main", cmd="qa-mem doctor", error="exit 1"),
            ev("tool_fail", sec=30, agent="qa-explorer", cmd="qa-mem record /r --slug a x", error="exit 2"),
            ev("cli_error", sec=35, cmd="record", exit_code=2, reason="x"),
            ev("tool_fail", sec=40, agent="qa-explorer", cmd="qa-mem finish /r --slug a", run="r1", error="exit 2"),
            ev("cli_error", sec=40, cmd="finish", exit_code=2, reason="x", run="r2"),
        ]
        kept, shadowed = dg.dedup_tool_fails(events)
        self.assertEqual(shadowed, 1)
        self.assertEqual([e["ts"][17:19] for e in kept], ["10", "20", "30", "40"])
        self.assertEqual(dg.analyze(events).deduped_tool_fails, 1)

    def test_dedup_tool_fails_buckets_by_cmd_and_parses_epochs_linearly(self):
        from unittest import mock

        cmds = ("case", "record", "finish", "card", "report")
        events = []
        for i in range(100):
            c = cmds[i % len(cmds)]
            sec = i * 5
            events.append(ev("tool_fail", sec=sec, cmd=f"qa-mem {c} /r --slug s{i}", run="r", slug=f"s{i}"))
            events.append(ev("cli_error", sec=sec + 1, cmd=c, run="r", slug=f"s{i}"))
        # extra edge cases: duplicate within 2s (only 1 cli_error matches), slug mismatch, malformed ts, unhashable cmd
        events.extend(
            [
                ev("tool_fail", sec=600, cmd="qa-mem case /r --slug a", run="r", slug="a"),
                ev("tool_fail", sec=601, cmd="qa-mem case /r --slug a", run="r", slug="a"),
                ev("cli_error", sec=600, cmd="case", run="r", slug="a"),
                ev("tool_fail", sec=610, cmd="qa-mem case /r --slug a", run="r", slug="a"),
                ev("cli_error", sec=610, cmd="case", run="r", slug="b"),
                {"ts": "not-a-date", "v": V, "type": "tool_fail", "cmd": "qa-mem case /r"},
                {"ts": "2026-12-01T10:15:00Z", "v": V, "type": "cli_error", "cmd": ["unhashable"]},
            ]
        )
        orig = dg._epoch
        calls = 0

        def spy(e):
            nonlocal calls
            calls += 1
            return orig(e)

        with mock.patch.object(dg, "_epoch", side_effect=spy):
            kept, shadowed = dg.dedup_tool_fails(events)
        self.assertEqual(shadowed, 101)
        self.assertEqual(len(kept), 3)  # second sec=601 twin, slug-mismatch sec=610, malformed ts
        self.assertLessEqual(calls, len(events))


class Runs(unittest.TestCase):
    def test_events_join_their_run_by_run_id_or_run_and_slug(self):
        a = summary(slug="form", run="r1", run_id="ticket-form-1", route="/form", status="INCOMPLETE")
        b = summary(slug="list", run="r1", run_id="ticket-list-1", route="/list")
        events = [
            a,
            b,
            ev("tool_fail", agent="qa-explorer", cmd="playwright-cli click e1", run_id="ticket-form-1", run="r1"),
            ev("nudge", kind="stuck", agent="qa-explorer", run="r1", slug="list"),
            ev("notice", kind="warm_start_fallback", step="tab-new", run="r1", slug="form", run_id="ticket-form-1"),
            usage("e1", run="r1", slug="form", run_id="ticket-form-1", peak_prompt=90000),
            usage("e1", run="r1", slug="form", run_id="ticket-form-1", peak_prompt=104000, over_100k=1),  # bounced
            ev("nudge", kind="spin", agent="qa-explorer", run="r9"),  # no such run: joins none
        ]
        runs = {r.slug: r for r in dg.correlate_runs(events)}
        self.assertEqual(set(runs), {"form", "list"})
        self.assertEqual(
            (dict(runs["form"].friction), runs["form"].anomalies), ({"tool_fail": 1}, ["warm_start_fallback"])
        )
        self.assertEqual((runs["form"].peak_prompt, runs["form"].over_100k), (104000, 1))  # the agent's last line
        self.assertEqual(dict(runs["list"].friction), {"nudge": 1})
        self.assertEqual(
            (runs["form"].route, runs["form"].status, runs["form"].host), ("/form", "INCOMPLETE", "claude-code")
        )

    def test_main_session_plan_nudges_do_not_attach_to_a_single_run_or_create_a_route_hotspot(self):
        """A single-page ticket folder's plan.json lint nudges belong to main-session planning, not that page's run."""
        a = summary(slug="detail", run="PROJ-1-detail", run_id="ticket-detail-1", route="/items/:id")
        b = summary(slug="list", run="PROJ-2-list", run_id="ticket-list-1", route="/items")
        events = [
            a,
            b,
            *(
                ev("nudge", sec=i, agent="main", kind="file_lint", file_kind="plan", run="PROJ-1-detail", detail="x")
                for i in range(10)
            ),
            ev("tool_fail", sec=20, agent="main", cmd="qa-mem inbox .", run="PROJ-1-detail", run_id="ticket-detail-1"),
            ev("tool_fail", sec=30, agent="qa-explorer", cmd="playwright-cli click e1", run_id="ticket-detail-1"),
            ev("tool_fail", sec=31, agent="qa-explorer", cmd="playwright-cli click e2", run_id="ticket-list-1"),
        ]
        runs = {r.slug: r for r in dg.correlate_runs(events)}
        self.assertEqual(dict(runs["detail"].friction), {"tool_fail": 1})
        self.assertEqual(dict(runs["list"].friction), {"tool_fail": 1})
        got = codes(events)
        self.assertNotIn("route_failure_hotspot", got)
        self.assertIn("file_lint_friction", got)


class Output(unittest.TestCase):
    def test_to_dict_is_json_with_the_summary_findings_runs_and_verbs(self):
        events = HEALTHY + CASES["missing_run_files"][2] + [summary(slug="bad", status="BLOCKED", block_scope="page")]
        out = json.loads(json.dumps(dg.to_dict(dg.analyze(events, bad_lines=1))))
        self.assertEqual(set(out), {"summary", "findings", "notable_runs", "verbs"})
        self.assertEqual(out["summary"]["bad_lines"], 1)
        self.assertEqual(out["summary"]["findings"], {"confirmed": 1, "suspected": 0, "opportunity": 0})
        self.assertEqual({f["code"] for f in out["findings"]}, {"log_integrity"})
        self.assertEqual([r["slug"] for r in out["notable_runs"]], ["bad"])
        self.assertEqual(out["verbs"]["click"]["n"], 6 * 6)  # 6 clicks in each of 6 traced runs

    def test_the_local_report_reads_as_tiers_with_evidence_and_what_to_do(self):
        events = [
            *CASES["hook_errors"][1],
            *CASES["recurring_stop_bounces"][1],
            summary(slug="zones", status="INCOMPLETE"),
        ]
        md = dg.render_local(dg.analyze(events))
        for want in (
            "# qa-sdet plugin log analysis",
            "## Confirmed Problems",
            "## Suspected Issues",
            "**What to do:**",
            "pretooluse",
            "## Notable Runs",
            "/zones",
        ):
            self.assertIn(want, md)
        self.assertNotIn("## Improvement Opportunities", md)  # an empty tier is left out
        self.assertIn("No findings", dg.render_local(dg.analyze(HEALTHY)))

    def test_holds_are_counted_beside_denials_and_find_nothing(self):
        """A hold (the user was asked, #37) is no friction: counted by its held kind, never a finding."""
        submit = "qa-mem bug-submit P s.json --confirm-hash h"
        holds = [
            ev("hold", sec=1, agent="main", tool="Bash", held="Jira bug creation", call=submit),
            ev("hold", sec=2, agent="main", tool="Bash", held="qa-mem removal or setup", call="qa-mem forget findings"),
            ev("hold", sec=3, agent="main", tool="Bash", held="Jira bug creation", call=submit),
        ]
        a = dg.analyze(HEALTHY + holds)
        self.assertEqual(codes(HEALTHY + holds), {})
        out = json.loads(json.dumps(dg.to_dict(a)))["summary"]
        self.assertEqual((out["denials"], out["holds"]), (1, {"Jira bug creation": 2, "qa-mem removal or setup": 1}))
        self.assertIn(
            "- **Guard:** 1 denial(s), 3 hold(s) (`Jira bug creation` 2, `qa-mem removal or setup` 1)",
            dg.render_local(a),
        )
        self.assertNotIn("**Guard:**", dg.render_local(dg.analyze([summary()])))  # neither: no line


if __name__ == "__main__":
    unittest.main()
