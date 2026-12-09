"""A run folder's Bug and its Jira standing (GLOSSARY, Jira standing), decided once in bug_standing: the standing
matrix at its interface, memory's bug states as records, and the four behaviours the readers used to decide apart
(issue #166): a run file's `jira_key` is no Jira link, a BUG-n two Bugs share has no duplicate verdict anywhere, a bug
whose hash names a Jira key is in Jira for dup-check too, and memory's key counts only as a Jira key (KEY_RE)."""

import json
import unittest
from unittest import mock

from test_code_audit_reports import FAILING_RUN
from test_edge_audit_jira import StageBase

from support import PLAN1_ANSWERED, RUN1, Base, cli

from qa_sdet import bug_draft, bug_memory, bug_standing, bug_ticket, core, ingest, jira_dups, report, results
from qa_sdet.jira_dups import DupAssessment, DupSearchResult

TITLE = "Speed accepts 131"


def entry(**more):
    """A CONFIRMED BUG-1 its run `r1` saw on /form."""
    return {"id": "BUG-1", "route": "/form", "title": TITLE, "severity": "HIGH", "classification": "CONFIRMED",
            "draft_path": "bugs/BUG-1.md", "run_id": "r1", **more}  # fmt: skip


def state(key="PROJ-9", seen=("r1",), filed=("r1",), status="FILED", draft=""):
    return bug_memory.BugState(
        status=status,
        jira_key=key,
        seen=frozenset(seen),
        filed_runs=None if filed is None else frozenset(filed),
        draft_path=draft,
    )


def checked(verdict="", match="PROJ-70", **search):
    """A saved duplicate check of a bug, with `verdict` recorded on it when one is given."""
    said = DupAssessment(verdict=verdict, match=match, reason="same root cause") if verdict else None
    return DupSearchResult(**{"status": "complete", "assessment": said, **search})


class Matrix(Base):
    """bug_standing.of: one closed standing per Bug, first match wins: filed here, in Jira (memory's link or its hash's
    key), to check (not CONFIRMED or no BUG-n), the duplicate verdict that counts (duplicate, regression; with its draft,
    likely duplicate), to check (no draft), else to file; the check-first reasons and `seen before` ride beside it."""

    def setUp(self):
        super().setUp()
        self.d = self.rundir("2026-12-09-PROJ-1")
        (self.d / "bugs/BUG-1.md").write_text(f"# {TITLE}\n")
        self.h = results.stored_hash(entry())

    def of(self, b=None, states=None, dups=None, audit=None, cases=()):
        src = bug_standing.Sources(run_dir=self.d, states=states or {}, dups=dups or {}, audit=audit)
        return bug_standing.of(entry() if b is None else b, list(cases), src)

    def said(self, bug):
        return bug.standing, bug.jira_key, bug.jira_status

    def test_a_draft_filed_from_this_sighting_is_filed_here(self):
        self.assertEqual(self.said(self.of(states={self.h: state()})), ("filed here", "PROJ-9", "FILED"))

    def test_a_bug_filed_before_and_seen_again_is_in_jira(self):
        later = {self.h: state(seen=("r0", "r1"), filed=("r0",), status="REGRESSED")}
        self.assertEqual(self.said(self.of(states=later)), ("in Jira", "PROJ-9", "REGRESSED"))
        other = self.of(entry(run_id="r2"), states={self.h: state(seen=("r1", "r2"))})  # filed from r1, r2 saw it
        self.assertEqual(other.standing, "in Jira")

    def test_a_key_stored_before_memory_kept_who_had_seen_it_is_filed_here_while_no_other_run_saw_it(self):
        self.assertEqual(self.of(states={self.h: state(filed=None)}).standing, "filed here")
        self.assertEqual(self.of(states={self.h: state(seen=("r1", "r2"), filed=None)}).standing, "in Jira")

    def test_a_bug_filed_before_its_run_was_ingested_is_filed_here(self):
        own = str(bug_draft.file(self.d.resolve(), "BUG-1"))
        self.assertEqual(self.of(states={self.h: state(filed=(), draft=own)}).standing, "filed here")
        elsewhere = state(filed=(), draft="/home/you/proj/qa-out/other/bugs/BUG-1.md")
        self.assertEqual(self.of(states={self.h: elsewhere}).standing, "in Jira")

    def test_an_ambiguous_prefix_takes_no_jira_key(self):
        states = {"61e2ff0fb387": state("PROJ-1", filed=None), "61e2aa0fb387": state("PROJ-2", filed=None)}
        known = {"route": "/form", "title": TITLE, "severity": "HIGH", "classification": "CONFIRMED"}
        self.assertEqual(self.said(self.of({**known, "hash": "61e2"}, states)), ("to check", "", ""))
        self.assertEqual(self.said(self.of({**known, "hash": "61e2ff"}, states))[1:], ("PROJ-1", "FILED"))

    def test_a_prefix_two_bugs_share_takes_no_key_when_only_one_has_one(self):
        """#230: the prefix was matched against the bugs with a Jira key only, so `61e2` took PROJ-55 though it names
        an unfiled bug too; the one bug it names must be the one with the key."""
        states = {"61e2aa000001": state("PROJ-55", filed=None), "61e2bb000002": state("", filed=None, status="OPEN")}
        known = {"route": "/form", "title": "Other glitch", "severity": "LOW", "classification": "CONFIRMED"}
        self.assertEqual(self.said(self.of({**known, "hash": "61e2"}, states)), ("to check", "", ""))
        self.assertEqual(self.said(self.of({**known, "hash": "61e2bb"}, states)), ("to check", "", ""))
        self.assertEqual(self.said(self.of({**known, "hash": "61e2aa"}, states))[1:], ("PROJ-55", "FILED"))

    def test_memorys_key_counts_only_as_a_jira_key(self):
        """Behaviour change 4: a value memory holds that is no Jira key (KEY_RE) links the bug to nothing."""
        for key in ("proj-9", "PROJ", "PROJ-9 $(id)", ""):
            with self.subTest(key=key):
                self.assertEqual(self.said(self.of(states={self.h: state(key)})), ("to file", "", ""))

    def test_a_hash_naming_a_jira_key_is_in_jira(self):
        known = {"route": "/form", "title": TITLE, "severity": "HIGH", "classification": "CONFIRMED", "hash": "CAFE-12"}
        bug = self.of(known)
        self.assertEqual(self.said(bug), ("in Jira", "CAFE-12", ""))
        self.assertFalse(bug.seen_before)
        self.assertEqual(self.of(entry(hash="CAFE-12")).standing, "in Jira")  # with a draft too
        self.assertEqual(self.of({**known, "hash": "cafe-12"}).standing, "to check")  # a key as written: none

    def test_a_resighting_by_hash_with_no_bug_id_is_seen_before(self):
        known = {"route": "/form", "title": TITLE, "severity": "HIGH", "classification": "CONFIRMED"}
        bug = self.of({**known, "hash": "61e2ff0fb387"})
        self.assertEqual((bug.standing, bug.seen_before), ("to check", True))
        self.assertFalse(self.of(entry(hash="61e2ff0fb387")).seen_before)  # its own draft: no re-sighting
        self.assertFalse(self.of({**known, "hash": "n/a"}).seen_before)

    def test_the_duplicate_verdict_that_counts_is_the_standing(self):
        for verdict, standing in (
            ("confirmed_duplicate", "duplicate"),
            ("regression", "regression"),
            ("likely_duplicate", "likely duplicate"),
            ("related_distinct", "to file"),
        ):
            with self.subTest(verdict=verdict):
                bug = self.of(dups={"BUG-1": checked(verdict)})
                self.assertEqual(bug.standing, standing)
                if standing != "to file":
                    self.assertEqual((bug.jira_key, bug.jira_status, bug.reason), ("PROJ-70", "", "same root cause"))
        self.assertEqual(self.of(dups={"BUG-1": checked("confirmed_duplicate", match="")}).standing, "to file")

    def test_an_unfinished_search_asks_for_jira_to_be_checked_first(self):
        for search in ({"status": "failed"}, {"status": "skipped"}, {"status": "partial"}, {"truncated": True}):
            with self.subTest(search=search):
                bug = self.of(dups={"BUG-1": checked(**search)})
                self.assertEqual((bug.standing, bug.unfinished), ("to file", True))
        self.assertFalse(self.of(dups={"BUG-1": checked()}).unfinished)
        self.assertFalse(self.of().unfinished)  # no check saved: nothing unfinished

    def test_an_audit_doubt_rides_beside_the_standing(self):
        doubt = "draft oracle doesn't quote the AC's text"
        audit = {"BUG-1": [(False, "draft has no Steps"), (False, doubt)]}
        self.assertEqual((self.of(audit=audit).standing, self.of(audit=audit).doubt), ("to file", doubt))
        likely = self.of(dups={"BUG-1": checked("likely_duplicate")}, audit=audit)
        self.assertEqual((likely.standing, likely.doubt), ("likely duplicate", doubt))
        self.assertEqual(self.of(audit={"BUG-1": [(True, "draft has no Steps")]}).doubt, "")
        self.assertEqual(self.of().doubt, "")  # no audit read (dup-check, bug-stage)

    def test_a_shared_bug_ids_verdict_counts_for_neither(self):
        """Behaviour change 2, at the interface: which of two Bugs a verdict on their one BUG-n judged can't be told."""
        dups = {"BUG-1": checked("confirmed_duplicate", status="partial")}
        bug = self.of(entry(id_collision=True), dups=dups)
        self.assertEqual((bug.standing, bug.check.assessment, bug.unfinished), ("to file", None, True))
        two = [entry(id_collision=True), entry(route="/list", title="List is unsorted", id_collision=True)]
        self.assertIsNone(bug_standing.check_of("BUG-1", two, dups).assessment)
        self.assertEqual(bug_standing.check_of("BUG-1", [entry()], dups).assessment.verdict, "confirmed_duplicate")
        self.assertIsNone(bug_standing.check_of("BUG-2", two, dups))

    def test_a_bug_that_is_not_confirmed_or_has_no_draft_is_to_check(self):
        dups = {"BUG-1": checked("confirmed_duplicate")}
        self.assertEqual(self.of(entry(classification="SUSPECTED"), dups=dups).standing, "to check")
        self.assertEqual(self.of(entry(id="")).standing, "to check")
        self.assertEqual(self.of(entry(classification="SUSPECTED"), states={self.h: state()}).standing, "filed here")
        (self.d / "bugs/BUG-1.md").unlink()
        self.assertEqual(self.of().standing, "to check")
        self.assertIsNone(self.of().draft)
        self.assertEqual(self.of(states={self.h: state(seen=("r0", "r1"), filed=("r0",))}).standing, "in Jira")

    def test_a_confirmed_duplicate_or_regression_counts_without_its_draft_file(self):
        """The verdict says where a CONFIRMED bug stands with Jira whether or not its draft is still on disk; a likely
        duplicate asks for a check before filing, and with no draft there is nothing to file."""
        (self.d / "bugs/BUG-1.md").unlink()
        for verdict, standing, key in (
            ("confirmed_duplicate", "duplicate", "PROJ-70"),
            ("regression", "regression", "PROJ-70"),
            ("likely_duplicate", "to check", ""),
            ("related_distinct", "to check", ""),
        ):
            with self.subTest(verdict=verdict):
                bug = self.of(dups={"BUG-1": checked(verdict)})
                self.assertEqual((bug.standing, bug.jira_key, bug.draft), (standing, key, None))
        self.assertEqual(bug_standing.unfiled([self.of(dups={"BUG-1": checked("confirmed_duplicate")})]), [])

    def test_memorys_link_beats_a_duplicate_verdict(self):
        dups = {"BUG-1": checked("confirmed_duplicate")}
        self.assertEqual(self.said(self.of(states={self.h: state()}, dups=dups)), ("filed here", "PROJ-9", "FILED"))
        self.assertEqual(self.of(entry(hash="CAFE-12"), dups=dups).jira_key, "CAFE-12")

    def test_a_key_memory_links_that_its_check_matched_is_no_new_ticket(self):
        """Filed here under the key its duplicate check matched (a confirmed duplicate or a regression): it was added
        to that issue. Another key, a likely duplicate or no verdict: a ticket of its own."""
        states = {self.h: state()}  # PROJ-9
        for verdict, match, matched in (
            ("confirmed_duplicate", "PROJ-9", True),
            ("regression", " proj-9 ", True),
            ("confirmed_duplicate", "PROJ-70", False),
            ("likely_duplicate", "PROJ-9", False),
            ("related_distinct", "PROJ-9", False),
            ("", "PROJ-9", False),
        ):
            with self.subTest(verdict=verdict, match=match):
                bug = self.of(states=states, dups={"BUG-1": checked(verdict, match=match)})
                self.assertEqual((bug.standing, bug.jira_key, bug.matched), ("filed here", "PROJ-9", matched))
        self.assertFalse(
            self.of(dups={"BUG-1": checked("confirmed_duplicate")}).matched
        )  # no link: its standing says it
        shared = entry(id_collision=True)  # a BUG-n two Bugs share: its verdict counts for neither
        self.assertFalse(
            self.of(shared, states=states, dups={"BUG-1": checked("confirmed_duplicate", match="PROJ-9")}).matched
        )

    def test_its_name_draft_cases_and_files(self):
        (self.d / "evidence/BUG-1.png").write_bytes(b"x")
        cases = [{"id": "TC-1", "bug": "BUG-2"}, {"id": "TC-2", "bug": "BUG-1"}]
        bug = self.of(entry(title="Run file title"), cases=cases)
        self.assertEqual(bug.name, TITLE)  # the draft's title over the run file's
        self.assertEqual(bug.draft, bug_draft.file(self.d.resolve(), "BUG-1"))
        self.assertEqual([c["id"] for c in bug.cases], ["TC-2"])
        self.assertEqual(bug.files, [("evidence/BUG-1.png", "image")])

    def test_dup_check_searches_the_unfiled_confirmed_drafts(self):
        (self.d / "bugs/BUG-2.md").write_text("# Other\n")
        bugs = [
            self.of(states={self.h: state()}),  # filed here
            self.of(entry(id="BUG-2", draft_path="bugs/BUG-2.md", hash="CAFE-12")),  # in Jira
            self.of(entry(id="BUG-2", draft_path="bugs/BUG-2.md", title="Other")),
            self.of(entry(id="BUG-2", draft_path="bugs/BUG-2.md", title="Other", classification="SUSPECTED")),
            self.of(entry(id_collision=True)),
            self.of(dups={"BUG-1": checked("confirmed_duplicate")}),  # a verdict is no filing: searched again
        ]
        self.assertEqual([b.standing for b in bug_standing.unfiled(bugs)], ["to file", "duplicate"])

    def test_the_standings_are_a_closed_set(self):
        self.assertEqual(
            bug_standing.STANDINGS,
            ("filed here", "in Jira", "duplicate", "regression", "likely duplicate", "to file", "to check"),
        )


class MemoryStates(Base):
    def test_memory_gives_each_bug_its_state_as_a_record(self):
        con = core.connect()
        try:
            ingest.ingest(con, {**RUN1, "run_id": "r1", "bugs": [{"route": "/form", "title": TITLE, "symptom": "x"}]})
            h = core.bug_hash("/form", "x")
            self.assertEqual(cli("bug-status", h, "FILED", "PROJ-9")[0], 0)
            got = bug_memory.states(con)[h]
        finally:
            con.close()
        self.assertEqual((got.status, got.jira_key, got.seen, got.filed_runs), ("FILED", "PROJ-9", {"r1"}, {"r1"}))
        self.assertEqual(got.draft_path, "")


class Searched(Base):
    """What `dup-check --all` hands the Jira search: the unfiled CONFIRMED drafts (bug_standing.unfiled)."""

    def folder(self, *bugs):
        self.config(jiraProject="PROJ")
        d = self.rundir(
            "2026-12-09-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", {**RUN1, "run_id": "r1", "bugs": bugs})]
        )
        for b in bugs:
            (d / b["draft_path"]).write_text(f"# {b['title']}\n")
        return d

    def searched(self, d):
        seen = {}

        def search(signals, options):
            seen.update(signals)
            return {bid: DupSearchResult(status="complete") for bid in signals}

        with mock.patch.object(jira_dups, "search_batch", side_effect=search):
            code, _, err = cli("dup-check", str(d), "--all", "--no-report")
        self.assertEqual(code, 0, err)
        return seen

    def test_a_bug_whose_hash_names_a_jira_key_is_not_searched(self):
        """Behaviour change 3: it is in Jira already; before, only a memory link kept dup-check from searching it."""
        d = self.folder(entry(), entry(id="BUG-2", draft_path="bugs/BUG-2.md", title="Zone list empty", hash="PROJ-60"))
        self.assertEqual(sorted(self.searched(d)), ["BUG-1"])

    def test_a_memory_value_that_is_no_jira_key_does_not_hold_a_draft_back(self):
        """Behaviour change 4: before, dup-check skipped a draft memory linked to any non-empty value."""
        d = self.folder({**entry(), "symptom": "x"}, entry(id="BUG-2", draft_path="bugs/BUG-2.md", title="Other"))
        con = core.connect()
        try:
            ingest.ingest(con, json.loads((d / ".data/run-form.json").read_text()))
            con.execute(
                "UPDATE bugs SET status='FILED', jira_key='proj-55' WHERE hash=?", (core.bug_hash("/form", "x"),)
            )
            con.commit()
        finally:
            con.close()
        self.assertEqual(sorted(self.searched(d)), ["BUG-1", "BUG-2"])

    def test_a_drafts_title_and_actual_are_searched_as_the_report_reads_them(self):
        """The duplicate search reads a draft as every reader does (bug_draft): its first `# ` line is its title and
        `## Actual behaviour` is its Actual, so their words are searched."""
        d = self.folder(entry())
        (d / "bugs/BUG-1.md").write_text(
            "\n# Speed accepts 131 on the zone form\n\n## Actual behaviour\nVelocity ceiling ignored.\n"
        )
        sig = self.searched(d)["BUG-1"]
        self.assertEqual(sig.title, "Speed accepts 131 on the zone form")
        self.assertIn("velocity", sig.symptom_terms)
        self.assertIn("ceiling", sig.symptom_terms)


class RunFileJiraKey(Base):
    def test_a_run_files_jira_key_is_no_jira_link(self):
        """Behaviour change 1: the Jira comment read a CONFIRMED bug's run-file `jira_key` (which `qa-mem record` never
        writes) as a known issue while the handoff said to file it: memory's key and a recorded duplicate are the only
        Jira links."""
        run = {**FAILING_RUN, "bugs": [{**FAILING_RUN["bugs"][0], "jira_key": "PROJ-77"}]}
        d = self.rundir("2026-12-09-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text(f"# {TITLE}\n")
        report.write_report(d)
        self.assertIn("\n**Defects**\n\n- New finding: BUG-1 (HIGH) Speed accepts 131\n", (d / "JIRA.md").read_text())
        self.assertNotIn("PROJ-77", (d / "JIRA.md").read_text())
        self.assertIn("1. File the bug: [BUG-1](bugs/BUG-1.md) Speed accepts 131 (HIGH)", report.render_handoff(d))


class AddedToTheIssueItMatched(Base):
    """A bug memory links to the key its duplicate check matched is a known issue in the Jira comment; under a key of
    its own it is a new finding. The handoff says filed either way: nothing is left to run."""

    def rendered(self, match):
        run = {**FAILING_RUN, "run_id": "r1", "bugs": [{**FAILING_RUN["bugs"][0], "symptom": "131 saved"}]}
        d = self.rundir("2026-12-09-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text(f"# {TITLE}\n")
        self.assertEqual(cli("ingest", str(d / ".data/run-form.json"))[0], 0)
        self.assertEqual(cli("bug-status", core.bug_hash("/form", "131 saved"), "FILED", "PROJ-77")[0], 0)
        said = DupAssessment(verdict="confirmed_duplicate", match=match, reason="same")
        jira_dups.save_dups_v2(d, {"BUG-1": DupSearchResult(status="complete", assessment=said)})
        report.write_report(d)
        self.assertIn("- filed in Jira as PROJ-77 (FILED)", report.render_handoff(d))
        return (d / "JIRA.md").read_text()

    def test_the_same_key_is_a_known_issue(self):
        self.assertIn("\n**Defects**\n\n- Known issue: PROJ-77 (HIGH) Speed accepts 131\n", self.rendered("PROJ-77"))

    def test_another_key_is_a_new_finding(self):
        self.assertIn(
            "\n**Defects**\n\n- New finding: BUG-1 (HIGH) Speed accepts 131 (PROJ-77)\n", self.rendered("PROJ-70")
        )


class DuplicateWithNoDraftFile(Base):
    def test_every_output_says_the_issue_it_duplicates(self):
        """Was: the Jira comment said `New finding: BUG-1` and the handoff `Check the bug`."""
        d = self.rundir("2026-12-09-PROJ-1", plan=PLAN1_ANSWERED, runs=[("form", FAILING_RUN)])
        said = DupAssessment(verdict="confirmed_duplicate", match="PROJ-70", reason="same")
        jira_dups.save_dups_v2(d, {"BUG-1": DupSearchResult(status="complete", assessment=said)})
        report.write_report(d)
        self.assertIn("\n**Defects**\n\n- Known issue: PROJ-70 (HIGH) Speed accepts 131\n", (d / "JIRA.md").read_text())
        handoff = report.render_handoff(d)
        self.assertIn("1. Duplicate of PROJ-70 (comment if new evidence applies): ", handoff)
        self.assertNotIn("Check the bug", handoff)
        self.assertNotIn("--key PROJ-70", handoff)  # no draft to add there
        self.assertNotIn("workitem create", handoff)


class SharedBugId(StageBase):
    """Behaviour change 2: a verdict on a BUG-n two Bugs share counts for neither, in bug-stage and bug-context too."""

    def shared(self, verdict="confirmed_duplicate"):
        d = self.run_folder()
        other = {**RUN1, "target": "/list", "bugs": [entry(route="/list", title="List is unsorted")]}
        (d / ".data/run-list.json").write_text(json.dumps(other))
        said = DupAssessment(verdict=verdict, match="PROJ-77", reason="same")
        jira_dups.save_dups_v2(d, {"BUG-1": DupSearchResult(status="complete", assessment=said)})
        return d

    def test_bug_stage_stages_a_shared_ids_confirmed_duplicate(self):
        d = self.shared()
        self.assertTrue(self.stage(run=str(d), bug="BUG-1")["staged"])

    def test_bug_context_shows_no_verdict_for_a_shared_id(self):
        d = self.shared()
        got = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1", dup_check=False))
        self.assertIsNone(got["run"]["cached_duplicates"]["assessment"])

    def test_the_handoff_lists_no_verdict_for_a_shared_id(self):
        d = self.shared("related_distinct")
        bugs = report.render_handoff(d).split("\n## Bugs\n")[1]
        self.assertNotIn("distinct from PROJ-77", bugs)


if __name__ == "__main__":
    unittest.main()
