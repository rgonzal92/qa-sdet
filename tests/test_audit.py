"""`qa-mem audit-bugs` and the explorer's stop check (qa_sdet.audit)."""

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from support import (
    GOOD_SPEC,
    PLAN1,
    PLAN1_ANSWERED,
    RUN1,
    Browser,
    Closing,
    Rendering,
    cli,
    good_draft,
    section,
)

from qa_sdet import audit, core, report, results, run_folder


class Owed(Closing):
    """audit.owed, the one answer to what a run still owes before it ends: finish, the stop hook and teardown each
    ask it, on one clock (the time this attempt's brief was written) and one triage of the request log."""

    NOTHING = "\nMAY CHANGE: nothing (the user approved no change to the app's data)\n"
    WROTE = "1. [POST] https://qa.example.com/api/zones => [201] Created\n"

    def owing(self):
        """A run closed with four debts: TC-2 never recorded, TC-1's FAIL with no screenshot, a draft it never listed
        and a call that can change data its `changes` never names."""
        self.dispatch(extra=self.NOTHING)
        self.logs(requests=self.WROTE)
        (self.d / "bugs/BUG-1.md").write_text("# Speed saves 131\n")
        self.run_file(
            cases=[{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}],
            stop_reason="saturated",
            summary="s",
        )

    def callers(self):
        """finish, the stop hook and teardown, in the order a run meets them; teardown ends the run (marker, prune)."""
        return (
            lambda: self.finish(browser=Browser(requests=self.WROTE)),
            self.stop,
            lambda: self.teardown(browser=Browser(requests=self.WROTE)),
        )

    def test_finish_the_stop_hook_and_teardown_give_one_answer(self):
        self.owing()
        seen, real = [], audit.owed
        with mock.patch.object(audit, "owed", side_effect=lambda *a, **k: seen.append(real(*a, **k)) or seen[-1]):
            said = [call() for call in self.callers()]
        self.assertEqual(len(seen), 3, said)
        todo = seen[0].todo
        self.assertEqual(len(todo), 4, todo)
        self.assertEqual([o.todo for o in seen], [todo] * 3)
        (_, finished), (code, stopped), _ = said
        self.assertEqual(code, 2, stopped)
        for x in todo:  # each says it all
            self.assertIn(f"- {x}", finished)
            self.assertIn(f"- {x}", stopped)

    def counted(self, call):
        """(reads of the page's request log for its signals, triages of it) while `call` runs; the secret scrub's
        own pass over the file (scrub.scrub_file) is not a read for the signals."""
        from qa_sdet import results, signals

        log, read = run_folder.browser_file(self.d, "form", "requests"), results.read_text
        reads = []
        with (
            mock.patch.object(
                results, "read_text", side_effect=lambda p: reads.append(Path(p).name == log.name) or read(p)
            ),
            mock.patch.object(signals, "triage_signals", wraps=signals.triage_signals) as triage,
        ):
            call()
        return reads.count(True), triage.call_count

    def test_each_command_reads_and_triages_the_request_log_as_few_times_as_its_files_change(self):
        """Found by the architecture review: one finish triaged the request log 4 times; then (review of audit.owed) a
        rescued teardown read it 7 times and triaged it 3 times. A triage is taken over while the files it reads stay
        the same: owed's by the report and memory, memory's by the stop hook's owed, owed's by the rescue's body sweep.
        finish's sweep reads its list of bodies (no triage: #212) and owed triages once; the rescue's second owed
        triages again, as the bodies changed."""
        self.owing()
        finish, stop, teardown = self.callers()
        self.assertEqual(self.counted(finish), (2, 1))  # the sweep reads its list, owed triages once (#212)
        self.assertEqual(self.counted(stop), (1, 1))  # memory's, taken over by owed
        self.assertEqual(self.counted(teardown), (1, 1))  # owed's, taken over by the report and memory
        self.run_file(status="INCOMPLETE")  # an explorer that never closed its run: rescued, its browser gone
        self.assertEqual(self.counted(lambda: self.teardown(browser=Browser(is_open=False))), (3, 2))

    def test_owed_failing_in_the_stop_hook_is_logged_and_lets_no_explorer_through_unheard(self):
        """Found in review: the stop hook said it never raises. An owed that fails is logged as a hook error and
        raised, as the stop check always was: the hook fails loudly (exit 1, its traceback), it never exits 0 as if
        nothing were owed."""
        from qa_sdet import plugin_log

        self.owing()
        with (
            mock.patch.object(audit, "owed", side_effect=RuntimeError("the close broke")),
            self.assertRaises(RuntimeError),
        ):
            self.stop()
        errors = [e for _, e in plugin_log.read_events(self.proj / "qa-out")[0] if e["type"] == "hook_error"]
        self.assertEqual([(e["hook"], e["detail"], e["slug"]) for e in errors], [("ingest", "the close broke", "form")])

    def test_a_resumed_explorer_lists_the_drafts_written_since_its_own_dispatch(self):
        """The stop hook took the run marker's start for the drafts' clock: the newest dispatch's. An explorer resumed
        after the next page was dispatched was never asked to list a draft it wrote before that one; finish asked.
        Known limit, unchanged: two explorers at work in one folder at once count each other's drafts."""
        self.dispatch(ago=120)
        self.logs()
        self.run_file(stop_reason="saturated", summary="s")
        bug1 = self.d / "bugs/BUG-1.md"
        bug1.write_text("# Speed saves 131\n")
        t = time.time() - 90
        os.utime(bug1, (t, t))  # written before the next page was dispatched
        self.dispatch("list", route="/list", rid="ticket-list-1")
        (self.d / "bugs/BUG-2.md").write_text("# The list loses its sort\n")  # the next page's explorer's
        code, said = self.stop(newest="list")
        self.assertEqual(code, 2, said)
        self.assertIn("list each bug you drafted in `bugs` (draft_path bugs/<id>.md): BUG-1, BUG-2", said)
        self.assertIn("BUG-1, BUG-2", self.finish()[1])


class StaleCaseImage(Closing):
    """#68 B1: a case image an earlier dispatch of the page left (--resume, --retest, a re-run) is no evidence of this
    attempt's result. The stop check and the report find <cid>.png by name; the dispatch that gives the case again
    moves it aside (results.set_aside_evidence)."""

    def setUp(self):
        from qa_sdet import results

        super().setUp()
        self.given("TC-1")
        (self.d / "evidence").mkdir(exist_ok=True)
        (self.d / "evidence/TC-1.png").write_bytes(b"png")  # the earlier attempt's FAIL screenshot
        results.set_aside_evidence(self.d, ["TC-1"])  # the dispatch that gives TC-1 again
        self.logs()
        self.run_file(summary="s", stop_reason="saturated", cases=[{"id": "TC-1", "status": "FAIL", **self.FAILED}])

    FAILED = {"actual": "131 saved", "bug": "BUG-1"}  # a failure needs its image; a pass takes none (2026-12-09)

    def test_the_stop_check_asks_for_this_attempts_screenshot(self):
        todo = self.owed().todo
        self.assertTrue(any("capture a meaningful screenshot" in t for t in todo), todo)

    def test_the_report_counts_the_failure_as_without_evidence(self):
        from qa_sdet import results

        case = {"id": "TC-1", "status": "FAIL", **self.FAILED}
        self.assertEqual(results.evidence_gaps([case], self.d), ["TC-1"])


class ExploreCaseImage(Closing):
    """#72 E5: an explore run's given cases (qa-explore step 3): the stop check never asked them for a screenshot (mode
    ticket only), yet the report's 'no evidence' caveat lowered its Confidence for the same case. One rule (I2) for
    both, whatever the case's id: a FAIL (and a case blocked on the page) needs an image or an evidence error; a PASS
    none (2026-12-09)."""

    def check(self, cid, **case):
        self.dispatch(mode="explore")
        self.given(cid)
        self.logs()
        case = {"id": cid, "status": "FAIL", "actual": "131 saved", "bug": "BUG-1", **case}
        self.run_file(summary="s", stop_reason="saturated", cases=[case])
        asked = any("capture a meaningful screenshot" in t for t in self.owed().todo)
        return asked, bool(results.evidence_gaps([case], self.d))

    def test_the_stop_check_and_the_report_agree_on_an_explore_case(self):
        self.assertEqual(self.check("TC-1"), (True, True))

    def test_a_case_id_of_another_shape_is_asked_too(self):
        """I2 must not narrow what main asked: the stop check asks every FAIL, whatever its id."""
        for cid in ("smoke", "home-search"):
            with self.subTest(cid=cid):
                self.assertEqual(self.check(cid), (True, True))

    def test_a_case_id_of_another_shape_is_evidenced_by_its_image(self):
        (self.d / "evidence/smoke.png").write_bytes(b"png")
        self.assertEqual(self.check("smoke", evidence=["evidence/smoke.png"]), (False, False))  # named by --evidence
        self.assertEqual(self.check("smoke"), (False, False))  # found by its name, as main did

    def test_case_records_the_image_of_a_case_id_of_another_shape(self):
        self.given("smoke")
        png = self.d / "evidence/smoke.png"
        png.write_bytes(b"png")
        code, out = self.qa("case", "smoke", "PASS", "--note", "Saved", "--evidence", str(png))
        self.assertEqual(code, 0, out)
        self.assertEqual(results.case_evidence_paths(self.d, self.doc()["cases"][0]), ["evidence/smoke.png"])
        self.assertEqual(results.evidence_gaps(self.doc()["cases"], self.d), [])


class StopCheck(Closing):
    """The stop check (audit.owed's `todo`): what an explorer that is stopping left undone, as instructions."""

    CARD = {
        "states": "UNVISITED STATES (on this page, not opened on build 1): tab: Layers",
        "apis": "UNEXERCISED ENDPOINTS (mapped in the code, not yet observed on build 1.0): GET /api/closures",
        "rules": "UNTESTED TARGETS (code rules no adversarial check covered on build 1): Speed",
    }

    def setUp(self):
        super().setUp()
        self.given()  # the plan gives the page no case

    def stop(self, card=(), mode="explore", head="", requests="", **run_fields):
        """The stop check of a page dispatched in `mode` with `head` and the card's `card` items in its brief, its
        request log `requests` and its run file `run_fields` (COMPLETED)."""
        cards = "".join(f"\n{self.CARD[k]}" for k in card)
        self.dispatch(mode=mode, rid=f"{mode}-form-1", extra=f"{head}\n## Card{cards}\nUNTRIED: none\n")
        self.logs(requests=requests)
        self.run_file(**run_fields)
        return self.owed().todo

    def test_a_file_with_no_run_id_older_than_the_brief_is_an_earlier_attempts(self):
        self.assertEqual(self.stop(), [])  # control: written after its brief
        self.stop(run_id=None)
        old = time.time() - 86400
        for f in (self.f, *(run_folder.browser_file(self.d, "form", k) for k in ("requests", "console"))):
            os.utime(f, (old, old))  # the earlier attempt's files; the brief is this dispatch's
        todo = self.owed().todo
        self.assertEqual(len(todo), 1, todo)
        # the tool writes the run file: the explorer is pointed at the commands, never at writing it
        self.assertIn(f"qa-mem case '{self.d}' --slug form", todo[0])
        self.assertIn(f"qa-mem finish '{self.d}' --slug form --close", todo[0])
        self.assertTrue(self.owed().open)

    def test_an_explorer_that_recorded_nothing_is_sent_back_when_the_earlier_file_is_put_back(self):
        """The run id decides which run file is this attempt's (#22). A page dispatched again with no run file left gets
        the earlier attempt's back from carry_prior, fresh on disk: its time said it was this attempt's record, and
        the stop check let an explorer that recorded nothing stop. Its run id still names the earlier attempt."""
        from qa_sdet import results

        self.dispatch(mode="explore", rid="explore-form-2")
        self.logs()
        earlier = {"run_id": "explore-form-1", "mode": "explore", "status": "COMPLETED", "summary": "done"}
        run_folder.prior(self.d, "form").write_text(json.dumps({"given": [], "ran": "2026-11-24", "run": earlier}))
        results.carry_prior(self.d, "form", keep=True)  # the stop hook, before its check
        self.assertEqual(run_folder.load(self.d, "form"), earlier)  # put back, newer than the brief
        todo = self.owed().todo
        self.assertEqual(len(todo), 1, todo)
        self.assertIn("this run has no run-form.json yet", todo[0])

    def test_a_run_left_open_is_sent_back_to_close_it(self):  # found in review: finish listed it, nobody closed it
        """An explorer that recorded what `finish` listed and then stopped without `--close` left its file INCOMPLETE:
        the stop check says how to close it. A COMPLETED or BLOCKED one is closed."""
        self.assertEqual(
            self.stop(status="INCOMPLETE"), [f"close the run: `qa-mem finish '{self.d}' --slug form --close`"]
        )
        self.assertTrue(self.owed().open)
        self.assertEqual(self.stop(status="BLOCKED", block_scope="session"), [])
        self.assertFalse(self.owed().open)
        self.assertEqual(self.stop(), [])

    def test_missing_signal_logs_point_at_finish(self):  # step 9 is one command now
        self.stop()
        run_folder.browser_file(self.d, "form", "console").unlink()
        self.assertEqual(
            self.owed().todo,
            [
                f"save the browser signals before closing: `qa-mem finish '{self.d}' --slug form` writes "
                ".data/console-form.log"
            ],
        )

    def test_a_file_the_tool_wrote_passes_the_stop_check(self):
        """case, record and finish write what the stop check reads: a run closed with them is never sent back."""
        self.given("TC-1", "TC-2")
        (self.d / "evidence/TC-1.png").write_bytes(b"png")
        self.qa("case", "TC-1", "PASS", "--note", "Saved", "--evidence", str(self.d / "evidence/TC-1.png"))
        self.assertIn("TC-2", " ".join(self.owed().todo))
        self.qa("case", "TC-2", "QUESTION", "--note", "see Q1")
        self.qa("record", '{"summary": "s", "stop_reason": "saturated"}')
        code, out = self.finish()
        self.assertEqual((code, self.doc()["status"]), (0, "COMPLETED"), out)
        self.assertEqual(self.owed().todo, [])

    def test_ticket_mode_soft_enforces_evidence_on_fail_and_blocked(self):
        # Missing evidence on a FAIL and a case blocked on the page bounces with actionable instruction; a PASS, a
        # case blocked before the browser and a QUESTION take none (2026-12-09)
        cases = [
            {"id": "TC-1", "status": "BLOCKED", "notes": "page did not load", "blocked_by": "page"},
            {"id": "TC-2", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"},
            {"id": "TC-3", "status": "BLOCKED", "notes": "no data", "blocked_by": "approval"},
            {"id": "TC-5", "status": "PASS", "actual": "Saved"},
            {"id": "TC-4", "status": "QUESTION", "notes": "see Q1"},
        ]
        todo = self.stop(mode="ticket", cases=cases)
        self.assertEqual(len(todo), 1, todo)
        self.assertIn("TC-1, TC-2", todo[0])
        self.assertIn("--evidence-error", todo[0])
        # TC-10.png on disk does NOT satisfy TC-1
        (self.d / "evidence/TC-10.png").write_bytes(b"png")
        self.assertIn("TC-1", " ".join(self.stop(mode="ticket", cases=cases)))
        # Multi-shot TC-1-dropdown.png satisfies TC-1; evidence_error satisfies TC-2
        (self.d / "evidence/TC-1-dropdown.png").write_bytes(b"png")
        cases[1]["evidence_error"] = "banner occluded target"
        self.assertEqual(self.stop(mode="ticket", cases=cases), [])
        # Explore mode asks too (#67 decision 5): its cases count in the report's evidence caveat alike
        (self.d / "evidence/TC-1-dropdown.png").unlink()
        cases[1].pop("evidence_error")
        todo = self.stop(mode="explore", cases=cases)
        self.assertEqual(len(todo), 1, todo)
        self.assertIn("TC-1, TC-2", todo[0])

    NOTHING = Owed.NOTHING
    APPROVED = "\nMAY CHANGE (the user approved exactly these):\n- create zones named qa-sdet-…\n"
    WROTE = Owed.WROTE

    def test_a_run_that_sent_write_calls_and_lists_no_change_is_sent_back(self):
        """Found live: a record an explorer created and deleted was in no field of its run file, and its report hid it.
        A run whose saved request log shows calls that can change data says in `changes` what they changed."""
        for head in (self.NOTHING, self.APPROVED):  # approved or not, a change is listed
            todo = self.stop(head=head, requests=self.WROTE)
            self.assertEqual(len(todo), 1, todo)
            self.assertIn("`changes`", todo[0])
            self.assertIn("qa-mem finish", todo[0])  # finish lists the calls when the stop check asks
            self.assertNotIn("/api/zones", todo[0])  # the stop check's words go to the plugin log: no app path
            self.assertEqual(self.stop(head=head, requests=self.WROTE, changes=["created zone qa-sdet-zone-1"]), [])
        refused = "1. [POST] https://qa.example.com/api/zones => [400] Bad Request\n2. [GET] https://qa.example.com/a => [200] OK\n"
        self.assertEqual(self.stop(head=self.NOTHING, requests=refused), [])  # nothing was changed
        self.assertEqual(self.stop(requests=self.WROTE), [])  # a brief from before the rule promised nothing
        self.assertEqual(self.stop(head=self.NOTHING, requests=self.WROTE, changes=["none"])[0][:6], "this r")

    def test_the_changes_of_an_earlier_attempt_account_for_no_call_of_this_one(self):
        self.stop(head=self.NOTHING)
        was = {"given": [], "run": {"run_id": "r0", "changes": ["created zone qa-sdet-zone-1"]}}
        run_folder.prior(self.d, "form").write_text(json.dumps(was))  # the stop hook merged them into the run file
        todo = self.stop(head=self.NOTHING, requests=self.WROTE, changes=["created zone qa-sdet-zone-1"])
        self.assertEqual(len(todo), 1, todo)
        self.assertIn("`changes`", todo[0])
        self.assertEqual(
            self.stop(head=self.NOTHING, requests=self.WROTE, changes=["created zone qa-sdet-zone-1", "deleted it"]), []
        )
        run_folder.prior(self.d, "form").unlink()
        old = time.time() - 86400  # the log of the earlier attempt: this one never opened the page
        os.utime(run_folder.browser_file(self.d, "form", "requests"), (old, old))
        self.assertEqual(self.owed().todo, [])

    def test_a_write_call_the_notes_name_read_only_is_no_change_to_list(self):
        """Found by audit: run-json.md told the explorer to say in `notes` that a call changed nothing (a search sent as
        POST), and the stop check sent it back all the same. A `Read-only:` line naming the call by its method and path
        clears that call, its case, host, query string and record ids aside; a GraphQL mutation never."""
        search = "1. [POST] https://qa.example.com/api/Search?q=x => [200] OK\n"
        for notes in (
            "Read-only: POST /api/search",
            "Explored the list.\n  read-only: PUT /api/x; post https://qa.example.com/API/search/?page=2 (a search)",
        ):
            self.assertEqual(self.stop(head=self.NOTHING, requests=search, notes=notes), [], notes)
        for notes in (
            "POST /api/search only searched",  # no line of its own
            "The save is not read-only: POST /api/search",
            "Read-only: PUT /api/search",  # another method
            "Read-only: POST /api/search/7",  # another path: /api/search/:id
            "Read-only: /api/search",
        ):
            self.assertEqual(len(self.stop(head=self.NOTHING, requests=search, notes=notes)), 1, notes)
        both = search + "2. [POST] https://qa.example.com/api/zones/7/export => [200] OK\n"
        todo = self.stop(head=self.APPROVED, requests=both, notes="Read-only: POST /api/search")
        self.assertIn("sent 1 kind(s) of call", todo[0])  # it clears the call it names, no other
        export = "Read-only: POST /api/search, POST /api/zones/12/export"  # a record's id: the log's /api/zones/:id
        self.assertEqual(self.stop(head=self.NOTHING, requests=both, notes=export), [])
        run_folder.browser_file(self.d, "form", "bodies").write_text(
            json.dumps({"ops": {"1": "SaveNote"}, "kinds": {"1": "mutation"}})  # body-check read its request
        )
        gql = "1. [POST] https://qa.example.com/graphql => [200] OK\n"
        todo = self.stop(head=self.NOTHING, requests=gql, notes="Read-only: POST /graphql#SaveNote, POST /graphql")
        self.assertEqual(len(todo), 1, todo)

    def test_a_completed_explore_page_that_mentions_none_of_the_cards_open_items_is_sent_back_once(self):
        todo = self.stop(["states", "apis"])
        self.assertEqual(len(todo), 1)  # one instruction line: the explorer gets one fix turn
        self.assertIn("UNVISITED STATES", todo[0])
        self.assertIn("UNEXERCISED ENDPOINTS", todo[0])
        self.assertNotIn("UNTESTED TARGETS", todo[0])
        self.assertIn("not_tested", todo[0])

    def test_any_coverage_or_not_tested_entry_counts_as_having_looked(self):
        cov = [{"route": "/form", "coverage": [{"target": "Speed", "heuristic": "boundary", "result": "pass"}]}]
        self.assertEqual(self.stop(["rules"], pages=cov), [])
        self.assertEqual(self.stop(["rules"], not_tested=[{"category": "heuristic", "text": "read-only"}]), [])
        self.assertEqual(self.stop(["rules"], not_tested=["no time"]), [])

    def test_a_rules_line_above_the_card_is_no_open_item(self):
        """#66 item 1: a qa-rules.md line spelling an open section's heading sent an explore run back for a section its
        card never listed."""
        rules = "RULES:\nUNTESTED TARGETS (ours): every save button"
        self.assertEqual(self.stop(head=rules), [])
        self.assertNotIn("UNTESTED TARGETS", self.stop(["states"], head=rules)[0])

    def test_only_a_completed_explore_run_with_open_items_is_checked(self):
        self.assertEqual(self.stop(["states"], mode="ticket"), [])
        self.assertEqual(self.stop([]), [])
        open_run = self.stop(["states"], status="INCOMPLETE")  # it is sent back to close it, not for its open items
        self.assertEqual([x.split(":")[0] for x in open_run], ["close the run"])
        self.assertIn("UNVISITED STATES", self.owed(as_closed=True).todo[0])  # finish's: the run as it would close it
        self.assertEqual(self.stop(["states"], status="BLOCKED"), [])


class AuditBugs(Rendering):
    """`qa-mem audit-bugs <run-folder>`: bug drafts and repro specs checked against references/bug-draft.md and the run JSON."""

    H = core.bug_hash("/form", "131 saved")

    def folder(self, draft, spec, png=True, name="2026-11-25-PROJ-1", **bug):
        b = {
            "route": "/form",
            "title": "Speed accepts 131",
            "symptom": "131 saved",
            "severity": "HIGH",
            "classification": "CONFIRMED",
            "draft_path": "bugs/BUG-1.md",
            **bug,
        }
        d = self.rundir(name, plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "bugs": [b]})])
        for path, body in (("bugs/BUG-1.md", draft), ("repro/BUG-1.spec.ts", spec)):
            if body is not None:
                (d / path).write_text(body)
        if png:
            (d / "evidence/BUG-1.png").write_bytes(b"png")
        return d

    def issues(self, d):
        return [(crit, text) for crit, text in audit.audit_bugs(d).get("BUG-1", [])]

    def test_a_complete_draft_and_spec_pass_and_the_report_says_so(self):
        d = self.folder(good_draft(self.H), GOOD_SPEC)
        self.assertEqual(audit.audit_bugs(d), {})
        report.write_report(d)
        self.assertIn("repro ✓", report.render_handoff(d))
        r = (d / "REPORT.md").read_text()
        self.assertNotIn("In doubt", r)
        self.assertNotIn("repro ✓", r)  # the audit's badge is the handoff's

    def test_a_bug_shown_by_its_slugged_image_has_an_evidence_image(self):
        """#72 E4: qa-explorer.md names `BUG-<n>.png (or BUG-<n>-<slug>.png)`; the registry and handoff show the slugged
        one, but audit-bugs looked for BUG-<n>.png only and flagged the bug as having none."""
        d = self.folder(good_draft(self.H), GOOD_SPEC, png=False)
        (d / "evidence/BUG-1-dialog.png").write_bytes(b"png")
        self.assertEqual(self.issues(d), [])
        (d / "evidence/BUG-1-dialog.png").unlink()
        (d / "evidence/BUG-1-console.png").write_bytes(b"png")  # a console card is no image of the bug
        self.assertEqual(self.issues(d), [(False, "no evidence image evidence/BUG-1.png")])

    def test_an_empty_bug_image_is_no_image(self):
        """An interrupted `qa-mem evidence` leaves an empty BUG-n.png, as it does a case's (bug_draft.has_image):
        the draft has no image, so no link, no attachment and no repro ✓."""
        d = self.folder(good_draft(self.H), GOOD_SPEC, png=False)
        (d / "evidence/BUG-1.png").write_bytes(b"")
        self.assertEqual(self.issues(d), [(False, "no evidence image evidence/BUG-1.png")])
        report.write_report(d)
        r = report.render_handoff(d)
        self.assertIn("· ⚠ no evidence image evidence/BUG-1.png\n", r)
        self.assertNotIn("evidence/BUG-1.png)", r)  # no [image](…) link
        self.assertNotIn(str((d / "evidence/BUG-1.png").resolve()), r)  # nothing to attach
        self.assertNotIn("evidence/BUG-1.png", (d / "REPORT.md").read_text())  # no evidence of the registry

    def test_an_oracle_must_quote_its_acs_own_text_and_a_case_on_an_open_question_is_no_bug(self):
        """Found live: a CONFIRMED draft cited "AC-1 and AC-3 typed-hour rule" (no AC states one; open Q1 asks about it)
        and audit-bugs said nothing to fix."""
        open_q = {**PLAN1, "questions": ["Q1 [BLOCKING] What should a typed 0 show?"]}
        open_q["cases"] = [{**PLAN1["cases"][0], "expected": "Not shown as 0; see Q1"}, *PLAN1["cases"][1:]]
        for n, (oracle, case, want) in enumerate(
            (
                (' — **Oracle:** AC-2: "Rejects 131"', "none", None),
                (" — **Oracle:** invariant: saved equals entered", "none", None),
                (" — **Oracle:** AC-2 typed-value rule", "none", "doesn't quote"),
                (' — **Oracle:** AC-2: "Rejects 131 and rounds"', "none", "not the text of AC-2"),
                (' — **Oracle:** AC-9: "Rejects 131"', "none", "no AC-9"),
                (' — **Oracle:** AC-2: "Rejects 131"', "TC-1", "TC-1 rests on open Q1"),
            )
        ):
            draft = good_draft(self.H, oracle=oracle).replace("**Repro:**", f"**Case:** {case} · **Repro:**")
            d = self.folder(draft, GOOD_SPEC, name=f"2026-11-25-oracle-{n}")
            run_folder.plan(d).write_text(json.dumps(open_q))
            got = [t for _, t in self.issues(d)]
            if want is None:
                self.assertEqual(got, [], oracle)
            else:
                self.assertTrue(any(want in t for t in got), (want, got))

    def test_an_oracle_quote_counts_for_its_own_tickets_ac_only(self):
        """Two tickets each have an AC-1: a PROJ-1 draft quoting PROJ-2's AC-1 cites no AC of its ticket."""
        plan = {
            **PLAN1,
            "tickets": [*PLAN1["tickets"], {"key": "PROJ-2", "acs": [{"id": "AC-1", "text": "Sorted by date"}]}],
        }
        for n, (oracle, ok) in enumerate(
            ((' — **Oracle:** AC-1: "Sorted by date"', False), (' — **Oracle:** AC-1: "Saves 0-130"', True))
        ):
            d = self.folder(good_draft(self.H, oracle=oracle), GOOD_SPEC, name=f"2026-11-25-two-{n}")
            run_folder.plan(d).write_text(json.dumps(plan))
            got = [t for _, t in self.issues(d)]
            self.assertEqual(got == [], ok, (oracle, got))

    def test_an_ac_id_with_no_hyphen_or_as_a_number_and_a_draft_of_several_cases(self):
        """The plan's AC ids are free text (the report matches any): AC1, AC-1 and 1 are one AC. A bug several cases
        failed on names them all in Case:, and each is checked."""
        for n, (aid, oracle, want) in enumerate(
            (
                ("AC1", ' — **Oracle:** AC-1: "Saves 0-130"', None),
                (1, ' — **Oracle:** AC-1: "Saves 0-130"', None),
                ("AC-1", ' — **Oracle:** AC1: "Saves 0-130"', None),
                ("AC1", " — **Oracle:** AC1 typed-hour rule", "doesn't quote"),
                ("AC-1", " — **Oracle:** AC1 typed-hour rule", "doesn't quote"),
            )
        ):
            plan = {**PLAN1, "tickets": [{**PLAN1["tickets"][0], "acs": [{"id": aid, "text": "Saves 0-130"}]}]}
            d = self.folder(good_draft(self.H, oracle=oracle), GOOD_SPEC, name=f"2026-11-25-acid-{n}")
            run_folder.plan(d).write_text(json.dumps(plan))
            got = [t for _, t in self.issues(d)]
            self.assertTrue(got == [] if want is None else any(want in t for t in got), (aid, oracle, got))
        open_q = {**PLAN1, "questions": ["Q1 [BLOCKING] What should a typed 0 show?"]}
        open_q["cases"] = [PLAN1["cases"][0], {**PLAN1["cases"][1], "expected": "see Q1"}]
        tc2 = open_q["cases"][1]["id"]
        for n, case in enumerate((f"TC-1, {tc2}", f"TC-1 and {tc2}")):
            draft = good_draft(self.H).replace("**Repro:**", f"**Case:** {case} · **Repro:**")
            d = self.folder(draft, GOOD_SPEC, name=f"2026-11-25-cases-{n}")
            run_folder.plan(d).write_text(json.dumps(open_q))
            self.assertTrue(any(f"case {tc2} rests on open Q1" in t for _, t in self.issues(d)), (case, self.issues(d)))

    def test_what_makes_a_repro_useless_is_critical(self):
        for n, (draft, spec, want) in enumerate(
            (
                (good_draft(self.H), GOOD_SPEC.replace("await expect(", "await ("), "no expect("),
                (good_draft("0123456789ab"), GOOD_SPEC, "hash"),
                (good_draft(self.H), None, "no repro spec"),
                (None, GOOD_SPEC, "no draft"),
            )
        ):
            d = self.folder(draft, spec, name=f"2026-11-25-case-{n}")
            crit = [t for c, t in self.issues(d) if c]
            self.assertTrue(any(want in t for t in crit), (want, self.issues(d)))
            report.write_report(d)
            self.assertIn("· ⚠ ", report.render_handoff(d).split("## Bugs")[1].split("\n## ")[0])
        code, out, _ = cli("audit-bugs", str(d))
        self.assertEqual(code, 0)
        self.assertIn("BUG-1", out)

    def test_a_new_bug_listed_without_its_draft_is_not_nothing_to_fix(self):
        """A CONFIRMED new bug (no hash) whose run entry names no draft_path had no check at all: audit-bugs said
        "nothing to fix" and the stop check let the explorer go with no draft, spec or image. A re-sighting (its hash)
        needs no draft."""
        d = self.folder(None, None, png=False, name="2026-11-25-undrafted", draft_path=None)
        for k in ("requests", "console"):
            run_folder.browser_file(d, "form", k).write_text("")
        code, out, _ = cli("audit-bugs", str(d))
        self.assertEqual(code, 0)
        self.assertIn("CRITICAL", out)
        self.assertNotIn("nothing to fix", out)
        self.assertTrue(any("Speed accepts 131" in t and "draft_path" in t for t in audit.owed(d, "form").todo))
        known = self.folder(None, None, png=False, name="2026-11-25-resighted", draft_path=None, hash=self.H)
        self.assertEqual(audit.audit_bugs(known), {})

    def test_a_new_bug_that_names_its_draft_id_as_hash_still_needs_its_draft(self):
        """`"hash": "BUG-3"` is no Jira key: ingest creates that bug as new (a draft's id), so the stop check and
        audit-bugs must ask for its draft as for a bug with no hash. A Jira key in `hash` still needs none."""
        for h in ("BUG-3", "bug-3", "proj-12", "A-1"):  # a draft's id, or no Jira key (upper case, 2+ letters)
            d = self.folder(None, None, png=False, name=f"2026-11-25-draft-id-{h}", draft_path=None, hash=h)
            for k in ("requests", "console"):
                run_folder.browser_file(d, "form", k).write_text("")
            self.assertTrue(any("draft_path" in t for t in audit.owed(d, "form").todo), h)
            self.assertNotEqual(audit.audit_bugs(d), {}, h)
        for key in ("PROJ-12", "CAFE-12"):
            jira = self.folder(None, None, png=False, name=f"2026-11-25-jira-{key}", draft_path=None, hash=key)
            self.assertEqual(audit.audit_bugs(jira), {}, key)

    NOTHING = "mode: ticket\n\nMAY CHANGE: nothing (the user approved no change)\n\n## Card\n"

    def test_a_bug_found_where_the_run_changed_data_unapproved_is_checked_before_it_is_filed(self):
        """Found live: a HIGH bug was seen only on a record the explorer had created without approval, and the report
        said to file it. Its page's run was approved to change nothing and changed something: the bug may rest on it."""
        todo = lambda d: next(x for x in report.render_handoff(d).splitlines() if "BUG-1" in x and x[:2] == "1.")
        d = self.folder(good_draft(self.H), GOOD_SPEC)
        self.assertEqual(todo(d), "1. File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)")  # control
        run_folder.brief(d, "form").write_text(self.NOTHING)
        run_folder.browser_file(d, "form", "requests").write_text(
            "1. [POST] https://qa.example/api/zones => [201] Created\n"
        )
        want = "found on a page whose run sent calls that can change data though it was approved to change nothing"
        self.assertEqual(self.issues(d), [(False, want)])  # no reason to send the explorer back: not critical
        self.assertEqual(todo(d), f"1. Check before filing: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH): {want}")
        self.assertNotIn("acli", report.render_report(d))  # the check is the handoff's, never a command in REPORT.md
        r = report.render_handoff(d)
        self.assertIn(
            f"- Check it first ({want}), then file it: run the first line of the block below, then put the key it prints in place of `<JIRA-KEY>` in the other lines.\n\n```sh\nacli ",
            r,
        )  # under its reason
        self.assertNotIn("File the bug", r)
        run = json.loads(run_folder.run_file(d, "form").read_text())
        run_folder.run_file(d, "form").write_text(json.dumps({**run, "changes": ["created zone qa-sdet-zone-1"]}))
        want = "found on a page whose run changed app data it was not approved to change"
        self.assertEqual(self.issues(d), [(False, want)])
        approved = self.NOTHING.replace(
            ": nothing (the user approved no change)", " (the user approved):\n- create zones"
        )
        run_folder.brief(d, "form").write_text(approved)
        self.assertEqual(self.issues(d), [])  # what it changed was approved
        self.assertIn("1. File the bug:", todo(d))

    def test_a_bug_on_a_query_routed_page_whose_run_changed_data_unapproved_is_checked_first(self):
        """#244: the unapproved page was keyed without its query and the bug with it, so `/form?tab=speed` lost the
        doubt and the handoff said to file the bug."""
        b = {"route": "/form?tab=speed", "title": "Speed accepts 131", "symptom": "131 saved", "severity": "HIGH",
             "classification": "CONFIRMED", "draft_path": "bugs/BUG-1.md"}  # fmt: skip
        run = {**RUN1, "target": "/form?tab=speed", "bugs": [b], "changes": ["created zone qa-sdet-zone-1"]}
        d = self.rundir("2026-11-25-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text(good_draft(results.stored_hash(b)))
        (d / "repro/BUG-1.spec.ts").write_text(GOOD_SPEC)
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        run_folder.brief(d, "form").write_text(self.NOTHING)
        want = "found on a page whose run changed app data it was not approved to change"
        self.assertEqual(self.issues(d), [(False, want)])
        h = report.render_handoff(d)
        self.assertIn(f". Check before filing: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH): {want}\n", h)
        self.assertNotIn("File the bug", h)

    def test_a_bug_on_a_page_whose_write_call_its_notes_name_read_only_is_filed(self):
        """A search sent as POST is the only call of a run approved to change nothing, and its notes name it read-only
        (run-json.md): no change to doubt the bug by."""
        d = self.folder(good_draft(self.H), GOOD_SPEC)
        run_folder.brief(d, "form").write_text(self.NOTHING)
        run_folder.browser_file(d, "form", "requests").write_text(
            "1. [POST] https://qa.example/api/search => [200] OK\n"
        )
        self.assertEqual(len(self.issues(d)), 1)  # control: a POST can change data
        run = json.loads(run_folder.run_file(d, "form").read_text())
        run_folder.run_file(d, "form").write_text(
            json.dumps({**run, "notes": "Explored.\nRead-only: POST /api/search"})
        )
        self.assertEqual(self.issues(d), [])
        self.assertIn("\n1. File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)\n", report.render_handoff(d))

    def test_a_draft_the_audit_doubts_is_checked_before_it_is_filed(self):
        """A CONFIRMED draft whose oracle no AC holds had its warning under Bugs, and What to do said to file it."""
        d = self.folder(good_draft(self.H, oracle=' — **Oracle:** AC-1: "the typed-hour rule"'), GOOD_SPEC)
        doubt = "draft oracle quote is not the text of AC-1"
        self.assertEqual(self.issues(d), [(False, doubt)])
        r = report.render_handoff(d)
        self.assertIn(f"1. Check before filing: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH): {doubt}\n", r)
        for text in ("draft oracle x", "draft case TC-1 rests on open Q1", "found on a page whose run x"):
            self.assertTrue(text.startswith(audit.DOUBTS), text)  # what the report takes for a doubt
        self.assertFalse("draft names no **Oracle:**".startswith(audit.DOUBTS))  # the draft's form, not its truth

    def test_oracle_issues_allows_suspected_bug_on_open_question_with_assumption(self):
        """Issue B2: a FAIL against an open question's assumption is a SUSPECTED bug (accepted by audit), never
        CONFIRMED (still doubted); an open question with NO assumption is always doubted."""
        from qa_sdet import bug_draft

        plan_assump = {
            **PLAN1,
            "cases": [{**PLAN1["cases"][0], "expected": "Rejects 0; See Q1"}],
            "questions": [{"text": "Q1 [HIGH] Should 0 be rejected?", "assumption": "Reject 0"}],
        }
        plan_no_assump = {
            **PLAN1,
            "cases": [{**PLAN1["cases"][0], "expected": "Rejects 0; See Q1"}],
            "questions": [{"text": "Q1 [HIGH] Should 0 be rejected?"}],
        }
        with_case = lambda text: text.replace("**Ticket:** PROJ-1", "**Ticket:** PROJ-1 · **Case:** TC-1")
        draft_suspected = bug_draft.parse(
            with_case(good_draft(self.H, cls="SUSPECTED", oracle=" — **Oracle:** Q1 assumption"))
        )
        draft_confirmed = bug_draft.parse(
            with_case(good_draft(self.H, cls="CONFIRMED", oracle=" — **Oracle:** Q1 assumption"))
        )
        self.assertEqual(audit.oracle_issues(draft_suspected, plan_assump), [])
        issues_conf = audit.oracle_issues(draft_confirmed, plan_assump)
        self.assertEqual(len(issues_conf), 1)
        self.assertIn("classify as SUSPECTED citing Q1, not CONFIRMED", issues_conf[0][1])
        issues_no_a = audit.oracle_issues(draft_suspected, plan_no_assump)
        self.assertEqual(len(issues_no_a), 1)
        self.assertIn("rests on open Q1: a QUESTION naming it, not a bug", issues_no_a[0][1])

    def test_a_leftover_review_from_the_removed_reviewer_is_ignored(self):  # a run folder from before 0.18.0
        d = self.folder(good_draft(self.H), GOOD_SPEC)
        for review in (
            {"bugs": [{"id": "BUG-1", "verdict": "needs_check", "notes": "the oracle cites the code"}]},
            {"bugs": [{"id": "BUG-1", "verdict": "solid"}]},
            "{oops",
        ):
            (run_folder.data(d) / "review.json").write_text(review if isinstance(review, str) else json.dumps(review))
            r = report.render_handoff(d)
            self.assertIn("1. File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)\n", r)
            for gone in ("the oracle cites the code", "reviewed ✓", "review.json"):
                self.assertNotIn(gone, r)

    def test_network_and_repro_are_linked_and_files_are_scrubbed_before_the_report(self):
        d = self.folder(good_draft(self.H) + "Authorization: Bearer abcdefghijklmnopqrst\n", GOOD_SPEC)
        (d / "evidence/BUG-1-network.txt").write_text('POST /api/zones => 500\n{"code": "ZONE_OVERLAP"}\n')
        report.write_report(d)
        r = report.render_handoff(d)
        row = next(x for x in r.splitlines() if x.startswith("- [draft](bugs/BUG-1.md)"))
        self.assertIn("[repro](repro/BUG-1.spec.ts)", row)
        self.assertIn("[network](evidence/BUG-1-network.txt)", row)
        self.assertIn("evidence/BUG-1-network.txt", r.split("- File it:")[1])  # attached to the Jira bug too
        self.assertNotIn("abcdefghijklmnopqrst", (d / "bugs/BUG-1.md").read_text())  # scrubbed before it was linked
        defect = section((d / "REPORT.md").read_text(), "Bugs")
        for rel in ("bugs/BUG-1.md", "evidence/BUG-1-network.txt", "repro/BUG-1.spec.ts"):
            self.assertIn(f"]({rel})", defect)  # each linked where the defect cites it

    def test_a_network_capture_the_scrub_cant_decode_is_not_attached_unscrubbed(self):  # #69
        """scrub_file skipped a file that isn't UTF-8 (one stray byte of a response body): it was still linked in
        REPORT.md and listed to attach, its secret intact."""
        d = self.folder(good_draft(self.H), GOOD_SPEC)
        net = d / "evidence/BUG-1-network.txt"
        net.write_bytes(b"POST /api/zones => 500\nAuthorization: Bearer abcdefghijklmnopqrst\n\xff\xfe body\n")
        audit.scrub_run(d)
        self.assertNotIn(b"abcdefghijklmnopqrst", net.read_bytes())

    def test_a_file_the_scrub_cant_read_is_not_attached_and_the_handoff_says_so(self):  # #69
        d = self.folder(good_draft(self.H), GOOD_SPEC, evidence="evidence/BUG-1-calls.json")
        calls = d / "evidence/BUG-1-calls.json"
        calls.write_text('{"url": "/api/zones", "token": "abcdefghijklmnopqrst", ')  # cut short: no JSON to scrub
        report.write_report(d)
        r = report.render_handoff(d)
        self.assertIn("abcdefghijklmnopqrst", calls.read_text())  # left as it is
        self.assertNotIn("BUG-1-calls.json)", r)  # no link
        self.assertNotIn(str(calls.resolve()), r)  # nothing to attach
        self.assertNotIn("BUG-1-calls.json", (d / "REPORT.md").read_text())
        warnings = r.split("## Report validation warnings")[1]
        self.assertIn("evidence/BUG-1-calls.json can't be scrubbed", warnings)

    def test_executed_cases_without_evidence_or_error_are_evidence_gaps(self):
        """FAIL cases (and ones blocked on the page) need a non-empty screenshot or an evidence_error note; a PASS
        none."""
        plan = {
            **PLAN1_ANSWERED,
            "cases": [
                *PLAN1["cases"],
                {**PLAN1["cases"][1], "id": "TC-3"},
                {**PLAN1["cases"][1], "id": "TC-4"},
            ],
        }
        cases = [
            {"id": "TC-1", "status": "FAIL", "actual": "Not saved"},  # TC-1.png present -> no gap
            {"id": "TC-2", "status": "FAIL", "actual": "131 saved"},  # 0-byte png -> gap
            {"id": "TC-3", "status": "BLOCKED", "notes": "No zone", "blocked_by": "setup"},  # no png, no error -> gap
            {"id": "TC-4", "status": "FAIL", "actual": "Shown", "evidence_error": "canvas blank"},  # error -> no gap
        ]
        d = self.rundir("2026-11-25-gap", plan=plan, runs=[("form", {**RUN1, "cases": cases})])
        (d / "evidence/TC-1.png").write_bytes(b"png")
        (d / "evidence/TC-2.png").write_bytes(b"")  # 0 bytes: no image
        report.write_report(d)
        r = report.render_handoff(d)
        rep = (d / "REPORT.md").read_text()
        self.assertIn("- TC-2 has no evidence image: take it or say why.\n", r)
        self.assertIn("- TC-3 has no evidence image: take it or say why.\n", r)
        self.assertIn("- No screenshot: TC-2 and TC-3.\n", rep)
        self.assertNotIn("TC-1 has no evidence image", r)
        self.assertNotIn("TC-4 has no evidence image", r)

    def test_contract_warnings(self):
        spec = (
            GOOD_SPEC.replace("'/form'", "'/incidents/:id'").replace(
                "...(process.env.STORAGE_STATE ? { storageState: process.env.STORAGE_STATE } : {})", ""
            )
            + "await page.waitForTimeout(500); await page.goto('https://qa.example/x');\n"
        )
        draft = good_draft(self.H, step1="1. Open /form")  # the draft's lint is bug_draft's (test_bug_draft)
        warn = [t for c, t in self.issues(self.folder(draft, spec, png=False)) if not c]
        for want in (":id", "waitForTimeout", "absolute URL", "STORAGE_STATE", "Step 1", "evidence image"):
            self.assertTrue(any(want in t for t in warn), (want, warn))
        self.assertEqual(audit.spec_issues(GOOD_SPEC), [])

    def test_a_spec_that_acts_past_a_person_is_warned(self):
        """A repro replays what a person did: a forced click passes a covered or disabled control, a synthetic event or
        a script submit skips the keys and the Save button, a value set through the native setter skips typing. Each
        is a warning, not critical: the spec may still show the bug."""
        act = "  await page.getByLabel('Speed limit').pressSequentially('131');"
        self.assertIn(act, GOOD_SPEC)  # the human-like form passes clean
        for line, want in (
            ("await page.getByRole('button', { name: 'Save' }).click({ force: true });", "force: true"),
            ("await page.getByLabel('Speed limit').dispatchEvent('input');", "synthetic"),
            ("await page.evaluate(() => document.querySelector('form').requestSubmit());", "DOM shortcut"),
            ("await page.evaluate(() => Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value'));",
             "DOM shortcut"),
        ):  # fmt: skip
            with self.subTest(line=line):
                issues = audit.spec_issues(GOOD_SPEC.replace(act, act + "\n  " + line))
                self.assertEqual([c for c, _ in issues], [False], issues)
                self.assertIn(want, issues[0][1])


if __name__ == "__main__":
    unittest.main()
