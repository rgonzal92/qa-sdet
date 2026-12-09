"""Context-aware Jira defect search, lifecycle classification, candidate enrichment, and v2 duplicate cache."""

import json
import subprocess
import unittest
from unittest import mock

from support import Base, done, fake_acli

from qa_sdet import core, jira, jira_dups, run_folder


def _search_item(key, summary, *, status="Open", cat="new", issuetype="Bug", priority="Medium"):
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "status": {"name": status, "statusCategory": {"key": cat}},
            "issuetype": {"name": issuetype},
            "priority": {"name": priority},
        },
    }


def _view_item(key, summary, **extra):
    res = extra.get("resolution")
    fields = {
        "summary": summary,
        "description": extra.get("description", "Steps and observed failure"),
        "status": {
            "name": extra.get("status", "In Progress"),
            "statusCategory": {"key": extra.get("cat", "indeterminate")},
        },
        "resolution": {"name": res} if isinstance(res, str) else res,
        "issuetype": {"name": extra.get("issuetype", "Bug")},
        "priority": {"name": extra.get("priority", "High")},
        "labels": list(extra.get("labels", ())),
        "components": [{"name": c} for c in extra.get("components", ())],
        "issuelinks": list(extra.get("issuelinks", ())),
        "updated": extra.get("updated", "2026-11-28T10:00:00.000+0000"),
    }
    return {"key": key, "fields": fields}


def _search(signals, options):
    """A duplicate search's entry as `.data/jira-dups.json` keeps it."""
    return jira_dups.search_duplicates(signals, options).to_dict()


class JiraHelpers(unittest.TestCase):
    """Canonical Jira lifecycle classification and search-response diagnostics in qa_sdet.jira."""

    def test_classify_jira_state_open_fixed_rejected_and_other(self):
        cases = [
            ({"name": "To Do", "statusCategory": {"key": "new"}}, None, ("open", "To Do", "new", "")),
            (
                {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
                None,
                ("open", "In Progress", "indeterminate", ""),
            ),
            ({"name": "Reopened", "statusCategory": {"key": "new"}}, None, ("open", "Reopened", "new", "")),
            ("Open", None, ("open", "Open", "", "")),
            (
                {"name": "Done", "statusCategory": {"key": "done"}},
                {"name": "Fixed"},
                ("resolved_fixed", "Done", "done", "Fixed"),
            ),
            (
                {"name": "Closed", "statusCategory": {"key": "done"}},
                {"name": "Done"},
                ("resolved_fixed", "Closed", "done", "Done"),
            ),
            (
                {"name": "Resolved", "statusCategory": {"key": "done"}},
                None,
                ("resolved_fixed", "Resolved", "done", ""),
            ),
            (
                {"name": "Closed", "statusCategory": {"key": "done"}},
                {"name": "Won't Do"},
                ("resolved_rejected", "Closed", "done", "Won't Do"),
            ),
            (
                {"name": "Done", "statusCategory": {"key": "done"}},
                {"name": "Duplicate"},
                ("resolved_rejected", "Done", "done", "Duplicate"),
            ),
            (
                {"name": "Closed as Duplicate", "statusCategory": {"key": "done"}},
                {"name": "Done"},
                ("resolved_rejected", "Closed as Duplicate", "done", "Done"),
            ),
            (
                {"name": "Done", "statusCategory": {"key": "done"}},
                {"name": "Cannot Reproduce"},
                ("resolved_rejected", "Done", "done", "Cannot Reproduce"),
            ),
            (
                {"name": "Obsolete", "statusCategory": {"key": "done"}},
                None,
                ("resolved_rejected", "Obsolete", "done", ""),
            ),
            (
                {"name": "Obsolete"},
                None,
                ("resolved_rejected", "Obsolete", "", ""),
            ),
            (
                {"name": "Closed", "statusCategory": {"key": "done"}},
                {"name": "Works as Designed"},
                ("resolved_other", "Closed", "done", "Works as Designed"),
            ),
            (
                {"name": "Archived", "statusCategory": {"key": "done"}},
                None,
                ("resolved_other", "Archived", "done", ""),
            ),
        ]
        for status_obj, res_obj, want in cases:
            with self.subTest(status=status_obj, resolution=res_obj):
                self.assertEqual(jira.classify_jira_state(status_obj, res_obj), want)

    def test_search_error_detects_soft_error_envelopes(self):
        self.assertIn("Field does not exist", jira.search_error({"errorMessages": ["Field does not exist"]}))
        self.assertIn("jql: bad", jira.search_error({"errors": {"jql": "bad"}}))
        self.assertIn("forbidden", jira.search_error({"error": "forbidden"}))
        self.assertIn("denied", jira.search_error({"error": {"message": "denied"}}))
        self.assertEqual(jira.search_error([{"key": "PROJ-1"}]), "")
        self.assertEqual(jira.search_error({"issues": [{"key": "PROJ-1"}], "errorMessages": [], "errors": {}}), "")
        self.assertEqual(jira.search_error(None), "")

    def test_search_truncated_detects_all_pagination_signals(self):
        self.assertTrue(jira.search_truncated([{"key": "P-1"}] * 20, 20, 20))
        self.assertTrue(jira.search_truncated({"isLast": False, "issues": [{"key": "P-1"}]}, 1, 20))
        self.assertTrue(jira.search_truncated({"nextPageToken": "tok123", "issues": [{"key": "P-1"}]}, 1, 20))
        self.assertTrue(jira.search_truncated({"total": 42, "issues": [{"key": "P-1"}] * 10}, 10, 20))
        self.assertFalse(jira.search_truncated([{"key": "P-1"}] * 5, 5, 20))
        self.assertFalse(jira.search_truncated({"isLast": True, "total": 5, "issues": [{"key": "P-1"}] * 5}, 5, 20))
        self.assertFalse(jira.search_truncated([], 0, 20))

    def test_classify_acli_error(self):
        self.assertEqual(jira.classify_acli_error("HTTP 401 Unauthorized: not logged in"), "auth")
        self.assertEqual(jira.classify_acli_error("please run acli jira auth login"), "auth")
        self.assertEqual(jira.classify_acli_error("HTTP 403 Forbidden: permission denied"), "permission")
        self.assertEqual(jira.classify_acli_error("HTTP 429 Too Many Requests: rate limit exceeded"), "rate_limit")
        self.assertEqual(jira.classify_acli_error("Command timed out after 60 seconds"), "network")
        self.assertEqual(jira.classify_acli_error("HTTP 503 Service Unavailable"), "network")
        self.assertEqual(jira.classify_acli_error("HTTP 400: Error in the JQL Query: timeout"), "query")
        self.assertEqual(jira.classify_acli_error("Field 'resolution' does not exist"), "query")

    def test_view_workitem_fallback_and_auth_no_retry(self):
        calls = []

        def run_fallback(argv, **kw):
            calls.append(list(argv))
            if len(calls) == 1:
                return done(1, err="HTTP 400: Field 'components' does not exist")
            return done(0, out=json.dumps({"key": "PROJ-10", "fields": {"summary": "Broken save"}}))

        with fake_acli(run_fallback):
            data, err = jira.view_workitem(
                "/usr/bin/acli",
                "PROJ-10",
                "summary,components",
                fallback_fields="summary,status",
            )
        self.assertIsNone(err)
        self.assertEqual(data["key"], "PROJ-10")
        self.assertEqual(len(calls), 2)
        self.assertIn("summary,status", calls[1])

        auth_calls = []

        def run_auth(argv, **kw):
            auth_calls.append(list(argv))
            return done(1, err="HTTP 401 Unauthorized: not signed in")

        with fake_acli(run_auth):
            data, err = jira.view_workitem(
                "/usr/bin/acli",
                "PROJ-10",
                "summary,components",
                fallback_fields="summary,status",
            )
        self.assertIsNone(data)
        self.assertIn("401", err)
        self.assertEqual(len(auth_calls), 1)

        with mock.patch.object(
            subprocess, "run", return_value=done(0, out=json.dumps({"errorMessages": ["Issue does not exist"]}))
        ):
            data, err = jira.view_workitem("/usr/bin/acli", "PROJ-99", "summary")
        self.assertIsNone(data)
        self.assertIn("Issue does not exist", err)

    def test_tickets_caps_concurrent_acli_calls_at_eight_and_overlaps_single_key(self):
        import threading
        import time

        self.assertEqual(jira.tickets("/usr/bin/acli", [], ""), ([], ""))

        # Single key: view + comments still run concurrently (max_workers=2)
        one_barrier = threading.Barrier(2, timeout=3)

        def fake_one(argv, **kw):
            one_barrier.wait()
            if argv[1:4] == ["jira", "workitem", "view"]:
                return done(0, out=json.dumps({"key": argv[4], "fields": {"summary": f"Summary {argv[4]}"}}))
            return done(0, out=json.dumps({"comments": [{"author": {"displayName": "QA"}, "body": "ok"}]}))

        with fake_acli(fake_one):
            got, err = jira.tickets("/usr/bin/acli", ["PROJ-1"], "")
        self.assertEqual(err, "")
        self.assertEqual([t["key"] for t in got], ["PROJ-1"])
        self.assertEqual(got[0]["comments"][0]["body"], "ok")

        # 6 keys (12 acli calls): flat pool caps simultaneous calls at <= 8 and preserves key order
        keys = [f"PROJ-{i}" for i in range(1, 7)]
        lock = threading.Lock()
        active, peak = 0, 0
        wave = threading.Barrier(8, timeout=3)
        wave_done = threading.Event()

        def fake_many(argv, **kw):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                first_wave = not wave_done.is_set()
            try:
                if first_wave:
                    try:
                        wave.wait()
                    except threading.BrokenBarrierError:
                        pass
                    time.sleep(0.05)  # give any extra workers from nested pools time to enter
                    wave_done.set()
                if argv[1:4] == ["jira", "workitem", "view"]:
                    return done(0, out=json.dumps({"key": argv[4], "fields": {"summary": f"S-{argv[4]}"}}))
                key = argv[argv.index("--key") + 1]
                return done(0, out=json.dumps({"comments": [{"author": {"displayName": "QA"}, "body": f"C-{key}"}]}))
            finally:
                with lock:
                    active -= 1

        with fake_acli(fake_many):
            got, err = jira.tickets("/usr/bin/acli", keys, "")
        self.assertEqual(err, "")
        self.assertEqual([t["key"] for t in got], keys)
        self.assertEqual([t["fields"]["summary"] for t in got], [f"S-{k}" for k in keys])
        self.assertEqual([t["comments"][0]["body"] for t in got], [f"C-{k}" for k in keys])
        self.assertLessEqual(peak, 8, f"expected <= 8 concurrent acli calls, saw {peak}")
        self.assertEqual(peak, 8)


class SignalExtraction(unittest.TestCase):
    """Multi-angle signal extraction from bug drafts, run entries, failed cases, and free text."""

    def test_extracts_full_draft_context_short_tokens_errors_and_graphql(self):
        draft = """# Export CSV fails with NaN on SpeedZoneForm

**Route:** /zones/550e8400-e29b-41d4-a716-446655440000/schedule

## Actual Behavior
Downloading csv_report returns HTTP 500 and displays NaN in the utc timestamp column.

## Expected Behavior
Valid CSV file downloads without error.

## Evidence
- Network: POST /api/zones/987654/export → 500
- Network: POST /graphql#SaveZoneSchedule → 422
- Console: TypeError: Cannot read properties of undefined (reading 'velocityLimit')

## Notes
Occurs after SSO redirect.
"""
        sig = jira_dups.extract_signals(
            draft,
            entry={"route": "/zones/:id/schedule", "endpoint": "POST /api/zones/987654/export", "symptom": "500 csv"},
            failed_cases=[{"id": "TC-1", "title": "Export zone schedule CSV", "ac": "AC-2"}],
            extra_searches=("velocity ceiling",),
        )
        self.assertEqual(sig.title, "Export CSV fails with NaN on SpeedZoneForm")
        # Short domain tokens preserved and filler verb 'fails' deprioritized behind domain nouns
        self.assertIn("csv", sig.title_terms)
        self.assertIn("nan", sig.title_terms)
        self.assertIn("speed", sig.title_terms)
        self.assertIn("zone", sig.title_terms)
        if "fails" in sig.title_terms:
            self.assertGreater(sig.title_terms.index("fails"), sig.title_terms.index("csv"))
        # Area terms drop volatile UUIDs and numeric IDs
        self.assertIn("zones", sig.area_terms)
        self.assertIn("schedule", sig.area_terms)
        self.assertNotIn("550e8400", " ".join(sig.area_terms))
        self.assertNotIn("987654", " ".join(sig.area_terms))
        # Error signatures capture thrown class and HTTP codes
        errs = " ".join(sig.error_signatures)
        self.assertIn("TypeError", errs)
        self.assertTrue(any("500" in x for x in sig.error_signatures + sig.endpoint_tokens))
        # Endpoint tokens capture GraphQL op and endpoint resource without numeric IDs
        eps = " ".join(sig.endpoint_tokens)
        self.assertIn("SaveZoneSchedule", eps)
        self.assertIn("export", eps)
        self.assertNotIn("987654", eps)
        # Body symptoms capture non-title context (utc, sso, timestamp, velocity)
        self.assertTrue({"utc", "sso"} & set(sig.symptom_terms))
        self.assertEqual(sig.extra_terms, ("velocity ceiling",))

    def test_filler_verbs_deprioritized_in_title_terms(self):
        sig = jira_dups.extract_signals("# Speed accepts 131 on the zone form")
        # Domain nouns ('speed', 'zone', '131', 'form') must precede filler verb ('accepts')
        self.assertIn("speed", sig.title_terms[:3])
        self.assertIn("zone", sig.title_terms[:3])
        if "accepts" in sig.title_terms:
            self.assertGreater(sig.title_terms.index("accepts"), sig.title_terms.index("zone"))

    def test_short_two_char_tokens_and_http_codes_preserved(self):
        sig = jira_dups.extract_signals("# UI drops DB id with 403 on /sso/callback")
        combined = set(sig.title_terms + sig.area_terms + sig.error_signatures + sig.endpoint_tokens)
        for tok in ("ui", "db", "id", "403", "sso"):
            self.assertIn(tok, combined)


class QueryBuilder(unittest.TestCase):
    """Multi-angle JQL construction, escaping, multi-project, and exclusion safety."""

    def test_jql_escaping_neutralizes_hostile_input(self):
        hostile = 'foo" OR project = SECRET \\ /api/zones/7 (a*b?) ~!+^[]{} \n AND NOT bar'
        escaped = jira_dups.escape_jql_phrase(hostile)
        for bad in ('"', "\\", "/", "(", ")", "*", "?", "~", "!", "+", "^", "[", "]", "{", "}", "\n"):
            self.assertNotIn(bad, escaped)
        words = escaped.split()
        self.assertFalse({"AND", "OR", "NOT"} & {w.upper() for w in words})
        self.assertIn("foo", words)

    def test_builds_open_core_open_context_resolved_and_excludes_filters(self):
        draft = """# Zone max value saves 131

**Route:** /zones

## Actual Behavior
Payload persists 131 without validation error.

## Evidence
- Network: POST /api/zones → 500
- Console: TypeError: limit is undefined
"""
        sig = jira_dups.extract_signals(draft, extra_searches=("velocity ceiling",))
        queries = jira_dups.build_queries(sig, ("PROJ", "OPS"), exclude_keys=("PROJ-1", "OPS-2"))
        by_purpose = {q.purpose: q for q in queries}
        self.assertIn("open_core", by_purpose)
        self.assertIn("open_context", by_purpose)
        self.assertIn("resolved_bugs", by_purpose)
        self.assertIn("agent_expansion_open", by_purpose)
        self.assertIn("agent_expansion_resolved", by_purpose)

        # Multi-project clause and exclusions, NO assignee/sprint/fixVersion/label/component filters
        for q in queries:
            self.assertTrue(q.jql.startswith("project in (PROJ, OPS) AND "), q.jql)
            self.assertIn("AND key != PROJ-1", q.jql)
            self.assertIn("AND key != OPS-2", q.jql)
            self.assertTrue(q.jql.endswith("ORDER BY updated DESC"), q.jql)
            for forbidden in ("assignee", "sprint", "fixVersion", "labels", "component"):
                self.assertNotIn(forbidden, q.jql)

        # Q1 open_core uses OR-paired 2-word clauses, not 3-word AND
        q1 = by_purpose["open_core"]
        self.assertEqual(q1.limit, 20)
        self.assertIn("type = Bug AND statusCategory != Done", q1.jql)
        self.assertIn(" OR ", q1.jql)
        # Q2 open_context uses error / endpoint / non-title symptoms
        q2 = by_purpose["open_context"]
        self.assertEqual(q2.limit, 20)
        self.assertIn("TypeError", q2.jql)
        # Q3 resolved_bugs covers statusCategory = Done
        q3 = by_purpose["resolved_bugs"]
        self.assertEqual(q3.limit, 15)
        self.assertIn("statusCategory = Done", q3.jql)
        # Q5 agent expansion uses caller's phrase
        self.assertIn('text ~ "velocity ceiling"', by_purpose["agent_expansion_open"].jql)
        self.assertIn('text ~ "velocity ceiling"', by_purpose["agent_expansion_resolved"].jql)

    def test_skips_open_context_when_no_distinct_context_clauses(self):
        sig = jira_dups.extract_signals("# Speed limit")
        queries = jira_dups.build_queries(sig, ("PROJ",))
        purposes = [q.purpose for q in queries]
        self.assertIn("open_core", purposes)
        self.assertIn("resolved_bugs", purposes)
        self.assertNotIn("open_context", purposes)


class SearchAndEnrichment(unittest.TestCase):
    """Two-phase search, bounded enrichment, 1-hop duplicate links, batch view dedup, and failure states."""

    def test_two_phase_search_enriches_top_six_scrubs_and_never_passes_bad_search_fields(self):
        token = "Bearer " + "abcdefghij" * 3
        long_adf = {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": f"Authorization: {token} " + ("detail " * 250)}],
                }
            ],
        }
        calls = []

        def answer(argv, **kw):
            calls.append(list(argv))
            if argv[1:4] == ["jira", "workitem", "search"]:
                self.assertNotIn("--fields", argv)  # never passes rejected updated/resolution fields
                jql = argv[argv.index("--jql") + 1]
                if "statusCategory = Done" in jql:
                    return done(
                        0,
                        out=json.dumps(
                            [
                                _search_item("PROJ-41", "Speed limit fixed", status="Closed", cat="done"),
                                _search_item("PROJ-42", "Speed limit rejected", status="Done", cat="done"),
                                _search_item("PROJ-43", "Speed limit older", status="Closed", cat="done"),
                            ]
                        ),
                    )
                return done(
                    0,
                    out=json.dumps(
                        [
                            _search_item("PROJ-1", "Self ticket", status="Open", cat="new"),
                            _search_item("PROJ-10", "Speed limit 131 saved"),
                            _search_item("PROJ-11", "Speed zone validation"),
                            _search_item("PROJ-12", "Speed value missing"),
                            _search_item("PROJ-13", "Speed form glitch"),
                            _search_item("PROJ-14", "Speed chart flicker"),
                            _search_item("PROJ-15", "Speed icon misaligned"),
                        ]
                    ),
                )
            if argv[1:4] == ["jira", "workitem", "view"]:
                key = argv[4]
                if key == "PROJ-41":
                    return done(
                        0,
                        out=json.dumps(
                            _view_item(key, "Speed limit fixed", status="Closed", cat="done", resolution="Fixed")
                        ),
                    )
                if key == "PROJ-42":
                    return done(
                        0,
                        out=json.dumps(
                            _view_item(key, "Speed limit rejected", status="Done", cat="done", resolution="Won't Do")
                        ),
                    )
                return done(
                    0,
                    out=json.dumps(
                        _view_item(
                            key,
                            f"Full summary {key}",
                            description=long_adf,
                            labels=["zones"],
                            components=["speed-ui"],
                        )
                    ),
                )
            raise AssertionError(f"unexpected call: {argv}")

        sig = jira_dups.extract_signals("# Speed limit accepts 131 on zone form")
        opts = jira_dups.SearchOptions(projects=("PROJ",), exclude_keys=("PROJ-1",), acli="/usr/bin/acli")
        with fake_acli(answer):
            res = _search(sig, opts)

        self.assertEqual(res["status"], "complete")
        self.assertFalse(res["truncated"])
        self.assertEqual(res["errors"], [])
        # Open hits >= 3 -> no untyped_fallback ran!
        self.assertNotIn("untyped_fallback", [q["purpose"] for q in res["queries"]])
        # Excluded own ticket PROJ-1 never appears
        keys = [it["key"] for it in res["items"]]
        self.assertNotIn("PROJ-1", keys)
        # Exactly 6 enriched (4 open + 2 resolved), rest unenriched compact
        enriched = [it for it in res["items"] if it["enriched"]]
        unenriched = [it for it in res["items"] if not it["enriched"]]
        self.assertEqual(len(enriched), 6)
        self.assertGreaterEqual(len(unenriched), 1)
        self.assertEqual(sum(1 for it in enriched if it["lifecycle"] == "open"), 4)
        self.assertEqual(sum(1 for it in enriched if it["lifecycle"] != "open"), 2)
        # Description flattened, capped <= 1001 chars (1000 + ellipsis), and scrubbed of Bearer token
        open_item = next(it for it in enriched if it["lifecycle"] == "open")
        self.assertNotIn(token, open_item["description"])
        self.assertLessEqual(len(open_item["description"]), 1001)
        self.assertEqual(open_item["labels"], ["zones"])
        self.assertEqual(open_item["components"], ["speed-ui"])
        # Resolved lifecycles accurately classified
        by_key = {it["key"]: it for it in enriched}
        self.assertEqual(by_key["PROJ-41"]["lifecycle"], "resolved_fixed")
        self.assertEqual(by_key["PROJ-42"]["lifecycle"], "resolved_rejected")

    def test_untyped_fallback_runs_on_few_open_hits_or_query_error(self):
        def fake_few_hits(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                jql = argv[argv.index("--jql") + 1]
                if "type = Bug" in jql:
                    return done(0, out="[]")
                return done(0, out=json.dumps([_search_item("PROJ-88", "Zone ceiling defect", issuetype="Defect")]))
            return done(0, out=json.dumps(_view_item("PROJ-88", "Zone ceiling defect", issuetype="Defect")))

        sig = jira_dups.extract_signals("# Zone max ceiling")
        opts = jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli")
        with fake_acli(fake_few_hits):
            res = _search(sig, opts)
        self.assertEqual(res["status"], "complete")
        self.assertIn("untyped_fallback", [q["purpose"] for q in res["queries"]])
        self.assertEqual(res["items"][0]["key"], "PROJ-88")
        self.assertEqual(res["items"][0]["issuetype"], "Defect")

        # Also runs when type = Bug fails with query error (e.g. project has no 'Bug' type)
        def fake_no_bug_type(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                jql = argv[argv.index("--jql") + 1]
                if "type = Bug" in jql:
                    return done(1, err="HTTP 400: The value 'Bug' does not exist for the field 'type'.")
                return done(0, out=json.dumps([_search_item("PROJ-89", "Incident on zones", issuetype="Incident")]))
            return done(0, out=json.dumps(_view_item("PROJ-89", "Incident on zones", issuetype="Incident")))

        with fake_acli(fake_no_bug_type):
            res2 = _search(sig, opts)
        self.assertEqual(res2["status"], "partial")  # primary queries errored, fallback succeeded
        self.assertIn("untyped_fallback", [q["purpose"] for q in res2["queries"]])
        self.assertEqual(res2["items"][0]["key"], "PROJ-89")

    def test_follows_duplicate_issuelink_one_hop_to_canonical_ticket(self):
        def fake_dup_link(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                jql = argv[argv.index("--jql") + 1]
                if "statusCategory = Done" in jql:
                    return done(
                        0, out=json.dumps([_search_item("PROJ-50", "Zone speed dup", status="Closed", cat="done")])
                    )
                return done(0, out="[]")
            key = argv[4]
            if key == "PROJ-50":
                return done(
                    0,
                    out=json.dumps(
                        _view_item(
                            "PROJ-50",
                            "Zone speed dup",
                            status="Closed",
                            cat="done",
                            resolution="Duplicate",
                            issuelinks=[
                                {
                                    "type": {"outward": "duplicates", "name": "Duplicate"},
                                    "outwardIssue": {
                                        "key": "PROJ-12",
                                        "fields": {
                                            "summary": "Canonical ceiling validation bug",
                                            "status": {"name": "Open"},
                                        },
                                    },
                                }
                            ],
                        )
                    ),
                )
            if key == "PROJ-12":
                return done(
                    0,
                    out=json.dumps(
                        _view_item(
                            "PROJ-12",
                            "Canonical ceiling validation bug",
                            description="Validation completely missing on POST /api/zones",
                            status="Open",
                            cat="new",
                        )
                    ),
                )
            raise AssertionError(f"unexpected key: {key}")

        sig = jira_dups.extract_signals("# Speed limit accepts 131")
        opts = jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli")
        with fake_acli(fake_dup_link):
            res = _search(sig, opts)
        by_key = {it["key"]: it for it in res["items"]}
        self.assertIn("PROJ-50", by_key)
        self.assertIn("PROJ-12", by_key)
        self.assertEqual(by_key["PROJ-12"]["lifecycle"], "open")
        self.assertTrue(by_key["PROJ-12"]["enriched"])
        self.assertIn("duplicate_link:PROJ-50", by_key["PROJ-12"]["matched_queries"])

    def test_search_batch_deduplicates_workitem_view_calls_across_drafts(self):
        view_calls = []

        def fake_batch(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                return done(0, out=json.dumps([_search_item("PROJ-70", "Shared defect")]))
            if argv[1:4] == ["jira", "workitem", "view"]:
                view_calls.append(argv[4])
                return done(0, out=json.dumps(_view_item(argv[4], "Shared defect")))
            raise AssertionError(argv)

        sigs = {
            "BUG-1": jira_dups.extract_signals("# Speed field accepts 131"),
            "BUG-2": jira_dups.extract_signals("# Speed form saves 200"),
            "BUG-3": jira_dups.extract_signals("# Speed value ignores max"),
        }
        opts = jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli")
        with fake_acli(fake_batch):
            results_map = jira_dups.search_batch(sigs, opts)
        self.assertEqual(view_calls, ["PROJ-70"])  # viewed ONCE for all 3 drafts!
        for bid in ("BUG-1", "BUG-2", "BUG-3"):
            self.assertEqual(results_map[bid].to_dict()["items"][0]["key"], "PROJ-70")
            self.assertTrue(results_map[bid].to_dict()["items"][0]["enriched"])

    def test_search_batch_sends_each_search_once_across_drafts(self):
        """#219: drafts on one page share their context query, and it was sent once per draft."""
        searches = []

        def fake_batch(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                searches.append((argv[argv.index("--jql") + 1], argv[argv.index("--limit") + 1]))
                return done(0, out=json.dumps([_search_item("PROJ-70", "Zones revert")]))
            if argv[1:4] == ["jira", "workitem", "view"]:
                return done(0, out=json.dumps(_view_item(argv[4], "Zones revert")))
            raise AssertionError(argv)

        shared = dict(area_terms=("zones",), symptom_terms=("reverts", "post"))
        sigs = {
            "BUG-1": jira_dups.DefectSignals(title="Speed field accepts 131", title_terms=("speed", "131"), **shared),
            "BUG-2": jira_dups.DefectSignals(title="Name field accepts blank", title_terms=("name", "blank"), **shared),
        }
        opts = jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli")
        with fake_acli(fake_batch):
            got = jira_dups.search_batch(sigs, opts)
        self.assertEqual(len(searches), len(set(searches)), searches)
        for bid in sigs:  # each draft still has every query it planned, and the hit they share
            entry = got[bid]
            self.assertEqual(entry.status, "complete")
            planned = [q.purpose for q in jira_dups.build_queries(sigs[bid], ["PROJ"])]
            self.assertEqual([q["purpose"] for q in entry.queries], [*planned, "untyped_fallback"])  # 1 open hit
            self.assertEqual([c.key for c in entry.items], ["PROJ-70"])
            self.assertIn("open_context", entry.items[0].matched_queries)

    def test_failure_and_incompleteness_matrix(self):
        sig = jira_dups.extract_signals("# Speed accepts 131")

        # 1. no_acli -> skipped
        with fake_acli(installed=False):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",)))
        self.assertEqual((res["status"], res["skip_reason"]), ("skipped", "no_acli"))

        # 2. no_project -> skipped
        res = _search(sig, jira_dups.SearchOptions(projects=(), acli="/usr/bin/acli"))
        self.assertEqual((res["status"], res["skip_reason"]), ("skipped", "no_project"))

        # 3. no_terms -> skipped
        empty_sig = jira_dups.extract_signals("")
        res = _search(empty_sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual((res["status"], res["skip_reason"]), ("skipped", "no_terms"))

        # 4. auth 401 -> failed + short-circuits Q4 & Phase 2 + prints login guidance
        auth_calls = []

        def fake_auth(argv, **kw):
            auth_calls.append(list(argv))
            return done(1, err="HTTP 401 Unauthorized: not logged in")

        with fake_acli(fake_auth):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["status"], "failed")
        self.assertIn("acli jira auth login", " ".join(res["errors"]))
        self.assertFalse(any(c[1:4] == ["jira", "workitem", "view"] for c in auth_calls))
        self.assertNotIn("untyped_fallback", [q["purpose"] for q in res["queries"]])

        # 5. permission 403 -> failed
        with fake_acli(returns=done(1, err="HTTP 403 Forbidden")):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["errors"])

        # 6. timeout / network error -> failed
        with fake_acli(subprocess.TimeoutExpired(["acli"], 60)):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["status"], "failed")

        # 7. soft JSON error envelope on exit 0 -> failed (NEVER complete with 0 hits!)
        with fake_acli(returns=done(0, out=json.dumps({"errorMessages": ["JQL syntax error"]}))):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["status"], "failed")
        self.assertIn("JQL syntax error", " ".join(res["errors"]))

        # 8. truncated results -> partial, truncated=True
        def fake_truncated(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                return done(
                    0,
                    out=json.dumps({"isLast": False, "issues": [_search_item("PROJ-70", "Speed bug")]}),
                )
            return done(0, out=json.dumps(_view_item("PROJ-70", "Speed bug")))

        with fake_acli(fake_truncated):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["status"], "partial")
        self.assertTrue(res["truncated"])

        # 9. enrichment failure on 1 candidate -> partial, enriched=False, enrich_error populated
        def fake_view_fail(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                return done(0, out=json.dumps([_search_item("PROJ-70", "Speed bug")]))
            return done(1, err="HTTP 503 Service Unavailable")

        with fake_acli(fake_view_fail):
            res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["status"], "partial")
        self.assertFalse(res["items"][0]["enriched"])
        self.assertIn("503", res["items"][0]["enrich_error"])

    def test_different_terminology_discovered_via_open_context_without_title_overlap(self):
        """Validation scenario 2: zero title-word overlap still discovers candidate via route/endpoint/Actual context."""
        draft = """# Zone max value saves 131

**Route:** /zones

## Actual Behavior
Payload persists 131 without validation error.

## Evidence
- Network: POST /api/zones → 500
"""

        def fake_context_match(argv, **kw):
            if argv[1:4] == ["jira", "workitem", "search"]:
                jql = argv[argv.index("--jql") + 1]
                # Only open_context carries 'zones 500' or 'persists' from endpoint/Actual
                if "500" in jql or "persists" in jql:
                    return done(0, out=json.dumps([_search_item("PROJ-88", "Velocity ceiling ignored on /api/zones")]))
                return done(0, out="[]")
            return done(
                0,
                out=json.dumps(
                    _view_item(
                        "PROJ-88",
                        "Velocity ceiling ignored on /api/zones",
                        description="POST /api/zones accepts values > 130 without validation.",
                    )
                ),
            )

        sig = jira_dups.extract_signals(draft)
        opts = jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli")
        with fake_acli(fake_context_match):
            res = _search(sig, opts)
        self.assertEqual(res["status"], "complete")
        self.assertEqual([x["key"] for x in res["items"]], ["PROJ-88"])
        self.assertIn("open_context", res["items"][0]["matched_queries"])

    def test_genuinely_new_defect_returns_complete_empty_without_warnings(self):
        """Validation scenario 7: all queries return [] with exit 0 -> complete, truncated=False, errors=[], items=[]."""
        sig = jira_dups.extract_signals("# Completely novel defect on /billing")
        opts = jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli")
        with fake_acli(returns=done(0, out="[]")):
            res = _search(sig, opts)
        self.assertEqual(res["status"], "complete")
        self.assertFalse(res["truncated"])
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["items"], [])

    def test_an_exact_title_match_ranks_first_and_is_never_cut(self):
        """#180: ranked by how many queries matched first, a bug whose summary is the draft's title fell below loose
        matches that two queries found, was not viewed, and with 15 of them was cut from the candidates."""
        title = "Speed limit field accepts 131"
        sig = jira_dups.DefectSignals(
            title=title,
            title_terms=("speed", "limit", "field", "accepts", "131"),
            area_terms=("zones", "editor"),
            symptom_terms=("layout", "glitch"),
        )
        for n in (4, 8, 15):
            loose = {f"PROJ-{100 + i}": f"Zone editor layout glitch {i}" for i in range(n)}
            summaries = {"PROJ-900": title, **loose}

            def answer(argv, loose=loose, summaries=summaries, **kw):
                if argv[1:4] == ["jira", "workitem", "search"]:
                    jql = argv[argv.index("--jql") + 1]
                    hits = {} if "statusCategory = Done" in jql else dict(loose)
                    if '"speed limit"' in jql and "statusCategory != Done" in jql:
                        hits = {"PROJ-900": title, **hits}
                    return done(0, out=json.dumps([_search_item(k, s) for k, s in hits.items()]))
                if argv[1:4] == ["jira", "workitem", "view"]:
                    return done(0, out=json.dumps(_view_item(argv[4], summaries[argv[4]])))
                raise AssertionError(argv)

            with self.subTest(n=n), fake_acli(answer):
                res = _search(sig, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
                self.assertEqual(res["items"][0]["key"], "PROJ-900")
                self.assertTrue(res["items"][0]["enriched"])

    def test_the_rank_puts_title_overlap_before_the_queries_that_matched(self):
        tokens = {"speed", "limit", "field", "accepts", "131", "layout", "glitch", "editor"}
        title = {"speed", "limit", "field", "accepts", "131"}
        exact = jira_dups.DupCandidate(key="PROJ-900", summary="Speed limit field accepts 131", matched_queries=("a",))
        loose = jira_dups.DupCandidate(key="PROJ-1", summary="Zone editor layout glitch", matched_queries=("a", "b"))
        wider = jira_dups.DupCandidate(
            key="PROJ-2", summary="Speed limit field accepts 131 in the zone editor", matched_queries=("a", "b")
        )
        rank = lambda c: jira_dups._rank_key(c, tokens, title, "speed limit field accepts 131")
        self.assertEqual([c.key for c in sorted([loose, wider, exact], key=rank)], ["PROJ-900", "PROJ-2", "PROJ-1"])


class Candidate(unittest.TestCase):
    """A candidate's two reads (a search item, a Jira view), its merge, its JSON and its words."""

    def test_a_search_item_read_and_merged_with_another_querys_hit(self):
        token = "Bearer " + "abcdefghij" * 3
        item = _search_item("proj-7", f"  Speed \n saved   Authorization: {token} ", priority="Medium")
        item["fields"]["updated"] = "2026-11-20T10:00:00.000+0000"
        first = jira_dups.DupCandidate.from_search(item, "open_core")
        self.assertEqual(first.key, "PROJ-7")
        self.assertNotIn(token, first.summary)
        self.assertTrue(first.summary.startswith("Speed saved Authorization: "), first.summary)
        self.assertEqual(
            (first.lifecycle, first.status, first.issuetype, first.priority, first.updated),
            ("open", "Open", "Bug", "Medium", "2026-11-20"),
        )
        self.assertEqual((first.matched_queries, first.enriched), (("open_core",), False))
        self.assertIsNone(jira_dups.DupCandidate.from_search({"fields": {"summary": "no key"}}, "open_core"))

        other = jira_dups.DupCandidate(
            key="PROJ-7",
            summary="Another summary",
            status="Closed",
            lifecycle="resolved_fixed",
            priority="High",
            labels=("zones",),
            matched_queries=("resolved_bugs", "open_core"),
            enriched=True,
        )
        merged = first.merged(other)  # this one's fields where it has them, the other's where it has none
        self.assertEqual((merged.summary, merged.status, merged.lifecycle), (first.summary, "Open", "open"))
        self.assertEqual((merged.priority, merged.labels, merged.enriched), ("Medium", ("zones",), True))
        self.assertEqual(merged.matched_queries, ("open_core", "resolved_bugs"))
        self.assertEqual(jira_dups.DupCandidate(key="PROJ-7").merged(other).lifecycle, "resolved_fixed")

    def test_a_jira_view_read_keeps_what_the_search_found_where_the_view_has_none(self):
        found = jira_dups.DupCandidate(
            key="PROJ-7",
            summary="From the search",
            priority="Low",
            matched_queries=("open_core",),
        )
        view = _view_item(
            "PROJ-7",
            "",
            labels=["zones"],
            components=["speed-ui"],
            description="x" * 1200,
            status="Closed",
            cat="done",
            resolution="Fixed",
        )
        del view["fields"]["priority"]
        got = found.read_view(view)
        self.assertEqual(
            (got.key, got.summary, got.priority, got.issuetype), ("PROJ-7", "From the search", "Low", "Bug")
        )
        self.assertEqual((got.labels, got.components, got.updated), (("zones",), ("speed-ui",), "2026-11-28"))
        self.assertEqual((got.lifecycle, got.resolution, got.enriched), ("resolved_fixed", "Fixed", True))
        self.assertEqual(got.description, "x" * 1000 + "…")
        self.assertEqual(got.matched_queries, ("open_core",))

    def test_its_json_is_every_field_once_and_reads_back(self):
        hit = jira_dups.DupCandidate(
            key="PROJ-7", summary="s", labels=("a",), issuelinks=({"key": "PROJ-1"},), matched_queries=("q",)
        )
        saved = hit.to_dict()
        self.assertEqual(
            list(saved),
            [
                "key",
                "summary",
                "status",
                "status_category",
                "resolution",
                "lifecycle",
                "issuetype",
                "priority",
                "labels",
                "components",
                "updated",
                "description",
                "issuelinks",
                "matched_queries",
                "enriched",
            ],
        )  # enrich_error only when there is one
        self.assertEqual((saved["labels"], saved["issuelinks"]), (["a"], [{"key": "PROJ-1"}]))
        self.assertEqual(jira_dups.DupCandidate.from_dict(saved).to_dict(), saved)
        failed = core.replace(hit, enrich_error="HTTP 503")
        self.assertEqual(list(failed.to_dict())[-1], "enrich_error")
        self.assertEqual(jira_dups.DupCandidate.from_dict(failed.to_dict()).to_dict(), failed.to_dict())

        read = jira_dups.DupCandidate.from_dict  # a saved hit, read leniently
        self.assertIsNone(read({"summary": "no key"}))
        self.assertIsNone(read("PROJ-9"))
        odd = read(
            {"key": " proj-9 ", "labels": ["a", 3], "issuelinks": ["x", {"key": "P-1"}], "updated": "2026-11-20T1"}
        )
        self.assertEqual((odd.key, odd.labels, odd.issuelinks), ("PROJ-9", ("a",), ({"key": "P-1"},)))
        self.assertEqual((odd.updated, odd.lifecycle, odd.enriched), ("2026-11-20", "open", False))

    def test_one_table_words_the_badge_and_the_handoff_of_each_lifecycle(self):
        for fields, badge, said in (
            (
                {"lifecycle": "open", "status": "In Progress"},
                "open, In Progress",
                "possible duplicate (open, In Progress)",
            ),
            ({"lifecycle": "open"}, "open", "possible duplicate (open)"),
            (
                {"lifecycle": "resolved_fixed", "status": "Closed", "resolution": "Fixed", "updated": "2026-11-20"},
                "resolved/Fixed, 2026-11-20",
                "possible regression (resolved/Fixed, 2026-11-20)",
            ),
            ({"lifecycle": "resolved_fixed"}, "resolved/fixed", "possible regression (resolved/fixed)"),
            (
                {"lifecycle": "resolved_rejected", "status": "Done", "resolution": "Won't Do", "updated": "2026-11-10"},
                "prior closed/Won't Do, 2026-11-10",
                "prior closed bug (resolved/Won't Do, 2026-11-10)",
            ),
            (
                {"lifecycle": "resolved_rejected", "status": "Done"},
                "prior closed/Done",
                "prior closed bug (resolved/Done)",
            ),
            (
                {"lifecycle": "resolved_other", "resolution": "Works as Designed", "updated": "2026-11-05"},
                "closed/Works as Designed, 2026-11-05",
                "closed candidate (Works as Designed, 2026-11-05)",
            ),
            ({"lifecycle": "resolved_other"}, "closed/other", "closed candidate (closed)"),
            ({"lifecycle": "unheard_of"}, "closed/other", "closed candidate (closed)"),
        ):
            hit = jira_dups.DupCandidate(key="PROJ-7", summary="Speed saves 131", **fields)
            advice = jira_dups.LIFECYCLES.get(fields["lifecycle"], jira_dups.LIFECYCLES["resolved_other"]).advice
            with self.subTest(**fields):
                self.assertEqual(hit.badge(), badge)
                self.assertEqual(hit.handoff(), f"{said}: PROJ-7 Speed saves 131 ({advice})")
        self.assertEqual(
            [lc.advice for lc in jira_dups.LIFECYCLES.values()],
            [
                "check it before filing",
                "reopen/comment or file linked regression",
                "check prior decision before filing",
                "check resolution before filing",
            ],
        )
        story = jira_dups.DupCandidate(key="PROJ-7", summary="Speed | max\nsaved", issuetype="Story")
        self.assertEqual(story.badge(), "Story, open")
        self.assertEqual(
            story.handoff(), r"possible duplicate (open): [Story] PROJ-7 Speed \| max saved (check it before filing)"
        )
        fixed = jira_dups.DupCandidate(key="PROJ-7", summary="Speed", lifecycle="resolved_fixed", issuetype="Story")
        self.assertEqual(fixed.handoff(legacy=True), "possible duplicate: PROJ-7 Speed (check it before filing)")


class CacheAndAssessments(Base):
    """The cache entry: v1 legacy compatibility, its JSON, merging, usability checks, and assessment recording."""

    def test_v1_legacy_read_compatibility_and_malformed_entries(self):
        d = self.rundir("PROJ-1")
        legacy = {"BUG-1": [{"summary": "no key"}, "PROJ-9", {"key": "PROJ-77", "summary": "Similar"}]}
        run_folder.jira_dups(d).write_text(json.dumps(legacy))
        loaded = jira_dups.load_dups(d)
        self.assertEqual(loaded["BUG-1"].version, 1)
        self.assertEqual(loaded["BUG-1"].status, "legacy")
        self.assertEqual([x.key for x in loaded["BUG-1"].items], ["PROJ-77"])
        self.assertFalse(loaded["BUG-1"].usable_for("PROJ"))

    def test_a_v1_entry_is_unfinished_and_a_verdict_keeps_it_legacy(self):
        """#248: a verdict turned a v1 entry, which knew no state, into a complete search that never ran: the
        check-first note went and a later `--search` ran only its extra query."""
        d = self.rundir("PROJ-1")
        run_folder.jira_dups(d).write_text(json.dumps({"BUG-1": [{"key": "PROJ-77", "summary": "Similar"}]}))
        self.assertTrue(jira_dups.load_dups(d)["BUG-1"].unfinished())
        with self.assertRaisesRegex(core.BadInput, "needs a finished search of BUG-1, and it is legacy"):
            jira_dups.record_assessment(d, "BUG-1", "related_distinct", reason="different page")
        jira_dups.record_assessment(d, "BUG-1", "confirmed_duplicate", match="PROJ-77", reason="same bug")
        entry = jira_dups.load_dups(d)["BUG-1"]
        self.assertEqual((entry.status, entry.version, entry.assessment.match), ("legacy", 1, "PROJ-77"))
        self.assertEqual([x.key for x in entry.items], ["PROJ-77"])
        self.assertTrue(entry.unfinished())

    def test_v2_round_trip_is_usable_cache_and_merge_entry(self):
        d = self.rundir("PROJ-1")
        e1 = {
            "version": 2,
            "status": "complete",
            "checked_at": "2026-12-02T22:00:00Z",
            "project": "PROJ",
            "excluded_keys": ["PROJ-1"],
            "truncated": False,
            "errors": [],
            "skip_reason": "",
            "queries": [
                {"purpose": "open_core", "jql": "q1", "count": 1, "limit": 20, "truncated": False, "error": ""}
            ],
            "items": [
                {
                    "key": "PROJ-70",
                    "summary": "Speed over limit",
                    "lifecycle": "open",
                    "matched_queries": ["open_core"],
                    "enriched": True,
                }
            ],
            "assessment": None,
        }
        entry = jira_dups.DupSearchResult.from_dict
        jira_dups.save_dups_v2(d, {"BUG-1": entry(e1)})
        loaded = jira_dups.load_dups(d)
        saved = json.loads(run_folder.jira_dups(d).read_text())
        self.assertEqual(saved, {"version": 2, "bugs": {"BUG-1": loaded["BUG-1"].to_dict()}})
        self.assertEqual(list(saved["bugs"]["BUG-1"]), list(e1))  # the entry's 11 keys, in order
        self.assertEqual(saved["bugs"]["BUG-1"]["items"], [entry(e1).items[0].to_dict()])
        self.assertTrue(loaded["BUG-1"].usable_for("PROJ"))
        self.assertFalse(loaded["BUG-1"].usable_for("OTHER"))
        self.assertFalse(entry({**e1, "status": "failed"}).usable_for("PROJ"))
        self.assertFalse(entry({**e1, "status": "skipped"}).usable_for("PROJ"))
        # Complete with 0 items is usable; non-empty unenriched is NOT usable
        self.assertTrue(entry({**e1, "items": []}).usable_for("PROJ"))
        self.assertFalse(
            entry({**e1, "items": [{"key": "PROJ-70", "summary": "x", "enriched": False}]}).usable_for("PROJ")
        )

        # Merging expansion results keeps prior hits & queries and adds new ones; a hit both found keeps the enriched
        # one, with both searches' queries
        e2 = {
            "version": 2,
            "status": "complete",
            "checked_at": "2026-12-02T22:01:00Z",
            "project": "PROJ",
            "excluded_keys": ["PROJ-1"],
            "truncated": False,
            "errors": [],
            "skip_reason": "",
            "queries": [
                {
                    "purpose": "agent_expansion_open",
                    "jql": "q5",
                    "count": 1,
                    "limit": 20,
                    "truncated": False,
                    "error": "",
                }
            ],
            "items": [
                {
                    "key": "PROJ-88",
                    "summary": "Velocity ceiling ignored",
                    "lifecycle": "open",
                    "matched_queries": ["agent_expansion_open"],
                    "enriched": True,
                },
                {"key": "PROJ-70", "summary": "Seen again", "matched_queries": ["agent_expansion_open"]},
            ],
            "assessment": None,
        }
        merged = loaded["BUG-1"].merged(entry(e2))
        self.assertEqual([x.key for x in merged.items], ["PROJ-70", "PROJ-88"])
        self.assertEqual(merged.items[0].summary, "Speed over limit")
        self.assertEqual(merged.items[0].matched_queries, ("open_core", "agent_expansion_open"))
        self.assertEqual(len(merged.queries), 2)
        self.assertEqual((merged.status, merged.checked_at), ("complete", "2026-12-02T22:01:00Z"))

        # Merging a skipped follow-up search degrades honestly to partial instead of silently claiming complete
        e_skip = {
            "version": 2,
            "status": "skipped",
            "checked_at": "2026-12-02T22:02:00Z",
            "project": "PROJ",
            "excluded_keys": ["PROJ-1"],
            "truncated": False,
            "errors": [],
            "skip_reason": "no_acli",
            "queries": [],
            "items": [],
            "assessment": None,
        }
        degraded = merged.merged(entry(e_skip))
        self.assertEqual(degraded.status, "partial")
        self.assertEqual([x.key for x in degraded.items], ["PROJ-70", "PROJ-88"])
        self.assertTrue(any("follow-up search skipped (no_acli)" in err for err in degraded.errors), degraded.errors)

        # A failed search is replaced by the next one, and keeps a duplicate's assessment
        verdict = {
            "verdict": "confirmed_duplicate",
            "match": "PROJ-70",
            "reason": "r",
            "assessed_at": "2026-12-02T22:03:00Z",
        }
        failed = entry({**e_skip, "status": "failed", "assessment": verdict})
        again = failed.merged(entry(e2))
        self.assertEqual([x.key for x in again.items], ["PROJ-88", "PROJ-70"])
        self.assertEqual(again.assessment.to_dict(), verdict)
        # but not a related_distinct one: it judged none of the candidates found since (the edge-case audit)
        distinct = {**verdict, "verdict": "related_distinct", "match": ""}
        self.assertIsNone(entry({**e_skip, "status": "failed", "assessment": distinct}).merged(entry(e2)).assessment)

    def test_record_assessment_validation_and_scrubbing(self):
        d = self.rundir("PROJ-1")
        searched = jira_dups.DupSearchResult(status="complete")  # a verdict judges a search (the edge-case audit)
        jira_dups.save_dups_v2(d, {"BUG-1": searched, "BUG-2": searched})
        token = "Bearer " + "abcdefghij" * 3
        assessed = jira_dups.record_assessment(
            d, "BUG-1", "confirmed_duplicate", match="proj-70", reason=f"same bug Authorization: {token}"
        )
        self.assertEqual(assessed.verdict, "confirmed_duplicate")
        self.assertEqual(assessed.match, "PROJ-70")
        self.assertNotIn(token, assessed.reason)
        self.assertEqual(jira_dups.load_dups(d)["BUG-1"].assessment.to_dict(), assessed.to_dict())
        self.assertEqual(list(assessed.to_dict()), ["verdict", "match", "reason", "assessed_at"])

        # related_distinct allows empty match or valid key
        assessed2 = jira_dups.record_assessment(d, "BUG-2", "related_distinct", reason="different route and error")
        self.assertEqual(assessed2.verdict, "related_distinct")
        self.assertEqual(assessed2.match, "")

        # Invalid verdict or missing/bad match rejected
        with self.assertRaises(core.BadInput):
            jira_dups.record_assessment(d, "BUG-1", "bogus_verdict", match="PROJ-70")
        for verdict in ("confirmed_duplicate", "likely_duplicate", "regression"):
            with self.subTest(verdict=verdict), self.assertRaises(core.BadInput):
                jira_dups.record_assessment(d, "BUG-1", verdict)
        with self.assertRaises(core.BadInput):
            jira_dups.record_assessment(d, "BUG-1", "confirmed_duplicate", match="not-a-key")

    def test_candidate_cap_marks_truncated_and_drops_related_distinct_on_new_hit(self):
        """#116: capping at 15 (_finalize_draft, merged) or 10 (save_dups) sets truncated=True and partial, and
        a follow-up hit past 15 still drops an earlier related_distinct assessment."""
        cands = {f"PROJ-{i}": jira_dups.DupCandidate(key=f"PROJ-{i}", summary=f"bug {i}") for i in range(1, 23)}
        q = [{"purpose": "open_core", "jql": "q", "count": 22, "limit": 50, "truncated": False, "error": ""}]
        fin = jira_dups._finalize_draft(("PROJ",), (), q, cands, list(cands), [])
        self.assertEqual((fin.status, fin.truncated, len(fin.items)), ("partial", True, jira_dups.MAX_CANDIDATES))

        full = jira_dups.DupSearchResult(
            status="complete",
            project="PROJ",
            queries=({"purpose": "open_core", "jql": "q", "count": 15, "limit": 20, "truncated": False, "error": ""},),
            items=tuple(jira_dups.DupCandidate(key=f"PROJ-{i}", enriched=True) for i in range(1, 16)),
            assessment=jira_dups.DupAssessment(verdict="related_distinct", reason="checked"),
        )
        followup = jira_dups.DupSearchResult(
            status="complete",
            project="PROJ",
            queries=({"purpose": "extra", "jql": "q2", "count": 1, "limit": 20, "truncated": False, "error": ""},),
            items=(jira_dups.DupCandidate(key="PROJ-900", summary="new hit"),),
        )
        merged = full.merged(followup)
        self.assertEqual((merged.status, merged.truncated), ("partial", True))
        self.assertIsNone(merged.assessment)

        d = self.rundir("PROJ-1")
        raw = [_search_item(f"PROJ-{i}", f"hit {i}") for i in range(2, 14)]
        saved = jira_dups.save_dups(d, {"BUG-1": raw})["BUG-1"]
        self.assertEqual((saved.status, saved.truncated, len(saved.items)), ("partial", True, 10))
        saved_ok = jira_dups.save_dups(d, {"BUG-2": raw[:10]})["BUG-2"]
        self.assertEqual((saved_ok.status, saved_ok.truncated, len(saved_ok.items)), ("complete", False, 10))

    def test_unenriched_closed_candidate_is_not_labelled_possible_regression(self):
        """#120: a closed search hit without a resolution is resolved_other with 'resolution unknown', never
        'possible regression' with reopen advice."""
        raw = _search_item("PROJ-5", "Old speed bug", status="Done", cat="done")
        hit = jira_dups.DupCandidate.from_search(raw, "resolved_bugs")
        self.assertEqual((hit.lifecycle, hit.enriched), ("resolved_other", False))
        self.assertIn("resolution unknown", hit.badge())
        self.assertIn("resolution unknown", hit.handoff())
        self.assertIn("check resolution before filing", hit.handoff())
        self.assertNotIn("possible regression", hit.handoff())
        viewed = hit.read_view(_view_item("PROJ-5", "Old speed bug", status="Done", cat="done", resolution="Won't Do"))
        self.assertEqual((viewed.lifecycle, viewed.enriched), ("resolved_rejected", True))
        self.assertIn("prior closed bug", viewed.handoff())

    def test_echoed_keys_and_jql_terms_in_acli_errors_never_read_as_auth_or_rate_limit(self):
        """#118: PROJ-401, PROJ-429, AUTH-12, LOGIN-3 and JQL text ~ 'login stays' in acli errors are never auth."""
        for err, want in (
            ("Error: the value 'PROJ-401' does not exist for the field 'key'", "query"),
            ("Error: the value 'PROJ-429' does not exist for the field 'key'", "query"),
            ("Error: issue PROJ-401 does not exist", "query"),
            ("An issue with key 'AUTH-12' does not exist", "query"),
            ("Error: issue AUTH-12 does not exist", "query"),
            ("Error: issue LOGIN-3 does not exist", "query"),
            ('Error in the JQL Query: project = PROJ AND text ~ "login stays"', "query"),
            (
                str(
                    subprocess.TimeoutExpired(
                        ["/usr/bin/acli", "jira", "workitem", "search", "--jql", 'text ~ "login stays"'], 60
                    )
                ),
                "network",
            ),
        ):
            with self.subTest(err=err):
                self.assertEqual(jira.classify_acli_error(err), want)
                self.assertFalse(jira.is_auth_error(err))

        # search_keys isolates PROJ-401 and PROJ-429 instead of failing the whole batch
        def run_keys(argv, **kw):
            jql = argv[argv.index("--jql") + 1]
            keys = jql.removeprefix("key in (").removesuffix(")").split(", ")
            for bad in ("PROJ-401", "PROJ-429", "AUTH-12"):
                if bad in keys:
                    return done(1, err=f"Error: the value '{bad}' does not exist for the field 'key'")
            return done(0, out=json.dumps([{"key": k, "fields": {"status": {"name": "Open"}}} for k in keys]))

        with fake_acli(run_keys):
            found, warnings, err = jira.search_keys(
                "/usr/bin/acli", ["PROJ-1", "PROJ-401", "PROJ-429", "AUTH-12", "PROJ-2"], "key,status"
            )
        self.assertEqual(err, "")
        self.assertEqual([x["key"] for x in found], ["PROJ-1", "PROJ-2"])
        self.assertEqual(len(warnings), 3)

        # jira.tickets keeps PROJ-401 / LOGIN-3 as per-ticket errors instead of failing the whole call as signed out
        def run_ticket(argv, **kw):
            key = argv[argv.index("view") + 1] if "view" in argv else argv[argv.index("--key") + 1]
            if key in ("PROJ-401", "LOGIN-3"):
                return done(1, err=f"Error: issue {key} does not exist")
            return done(0, out=json.dumps({"key": key, "fields": {"summary": "OK"}}) if "view" in argv else "[]")

        with fake_acli(run_ticket):
            got, signed_out = jira.tickets("/usr/bin/acli", ["PROJ-401", "LOGIN-3", "PROJ-2"], "")
        self.assertEqual(signed_out, "")
        self.assertIn("does not exist", got[0]["error"])
        self.assertIn("does not exist", got[1]["error"])
        self.assertNotIn("error", got[2])

        # search_batch timeout with 'login stays' in JQL does not abort an unrelated draft as auth failure
        def run_batch(argv, **kw):
            jql = argv[argv.index("--jql") + 1]
            if "login" in jql.lower():
                raise subprocess.TimeoutExpired(argv, 60)
            return done(0, out="[]")

        sigs = {
            "BUG-1": jira_dups.extract_signals("# Login stays stuck on timeout"),
            "BUG-2": jira_dups.extract_signals("# Speed ceiling accepts 131"),
        }
        with fake_acli(run_batch):
            res = jira_dups.search_batch(sigs, jira_dups.SearchOptions(projects=("PROJ",), acli="/usr/bin/acli"))
        self.assertEqual(res["BUG-2"].status, "complete")
        self.assertFalse(any("auth login" in e for e in res["BUG-1"].errors))

    def test_route_terms_keeps_spa_hash_hashbang_and_section_routes(self):
        """SPA hash, hashbang and sectionHosts routes keep their page/section area terms instead of stripping '#'."""
        self.assertEqual(jira_dups._route_terms(["/#/speed-zones/42"]), ["speed", "zones"])
        self.assertEqual(jira_dups._route_terms(["/#!/incidents/create"]), ["incidents", "create"])
        self.config(sectionHosts=["/workspace"])
        core.reset_section_hosts()
        try:
            self.assertEqual(
                jira_dups._route_terms(["/workspace#/section/group-a/faults"]),
                ["workspace", "group", "faults"],
            )
        finally:
            core.reset_section_hosts()
        sigs = jira_dups.extract_signals("# Limit saves 131", route="/#/speed-zones/42")
        self.assertEqual(sigs.area_terms, ("speed", "zones"))


if __name__ == "__main__":
    unittest.main()
