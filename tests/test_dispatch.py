"""`qa-mem dispatch` (qa_sdet.ops): the brief an explorer gets for one page."""

import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Base, FakeBrowser, cli, core

from qa_sdet import brief as briefs
from qa_sdet import brief_format, ops, run_folder


class Dispatch(Base):
    """`qa-mem dispatch <run-folder> --route <route>`: one explorer's setup and brief, so the coordinator never copies it by hand."""

    def setUp(self):
        super().setUp()
        self.config(
            app="x",
            browser="chrome",
            qaBaseUrl="https://qa.example.com",
            allowedHosts=["qa.example.com"],
            ssoHost="sso.example.com",
            mapRoute="/map",
            buildSource={"type": "selector", "value": "#build"},
        )
        from support import PLAN

        cases = [
            {**PLAN["cases"][0], "route": "/list?a=1", "steps": ["Open", "Authorization: Bearer abcdefghijklmnopqrst"]},
            {**PLAN["cases"][2], "route": "/list?a=2"},
            {**PLAN["cases"][1], "ac": "AC-1, AC-2"},  # on /form: a plan with an AC no case covers is refused
        ]
        self.run_dir = self.rundir("2026-11-25-PROJ-1+PROJ-2", plan={**PLAN, "cases": cases})
        (self.proj / "qa-rules.md").write_text("never click Confirm\n")

    def dispatch(self, route, *extra):
        code, out, err = cli("dispatch", str(self.run_dir), "--route", route, *extra)
        return code, (json.loads(out) if code == 0 else None), err

    def test_dispatch_names_the_agent_call_and_a_bad_subagent_config_starts_nothing(self):
        code, out, err = self.dispatch("/list?a=1")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out["agent"],
            {
                "type": "qa-sdet:qa-explorer",
                "model": "haiku",
                "effort": "high",
                "sources": {"model": "built-in", "effort": "built-in"},
            },
        )
        cfg = json.loads(core.CONFIG.read_text())
        self.config(**cfg, subagents={"qa-explorer": {"effort": "turbo"}})
        (self.home / ".active").unlink()
        briefs = sorted(run_folder.data(self.run_dir).glob("brief-*.md"))
        code, _, err = self.dispatch("/list?a=2")
        self.assertEqual(code, 2)
        self.assertIn("turbo", err)
        self.assertFalse((self.home / ".active").exists())  # no marker left for a run that never starts
        self.assertEqual(sorted(run_folder.data(self.run_dir).glob("brief-*.md")), briefs)  # and no brief

    def test_an_analysis_has_no_cases_to_run(self):
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        run_folder.plan(self.run_dir).write_text(json.dumps({**plan, "kind": "analysis", "cases": []}))
        code, _, err = self.dispatch("/list")
        self.assertEqual(code, 2)
        self.assertIn("kind 'analysis'", err)
        self.assertIn("/qa-sdet:qa-plan", err)
        run_folder.plan(self.run_dir).write_text(json.dumps({**plan, "kind": "plan"}))  # control
        self.assertEqual(self.dispatch("/list?a=1")[0], 0)

    def test_a_plan_that_is_not_an_object_is_refused_even_with_asserts_off(self):  # python -O drops an assert
        run_folder.plan(self.run_dir).write_text("[]")
        for flags in ([], ["-O"]):
            r = subprocess.run(
                [sys.executable, *flags, str(ROOT / "bin/qa-mem"), "dispatch", str(self.run_dir), "--route", "/list"],
                capture_output=True,
                text=True,
                timeout=60,
                env={**os.environ, "QA_SDET_CONFIG": str(core.CONFIG), "QA_SDET_DATA": str(core.DATA_DIR)},
            )
            self.assertEqual(r.returncode, 2, (flags, r.stderr))
            self.assertIn("not a JSON object", r.stderr)

    def test_a_brief_holds_the_plan_answers_of_its_own_tickets_only(self):
        from qa_sdet import ingest

        con = core.connect()
        try:
            for key, q in (("PROJ-1", "May PROJ-1 send it?"), ("OTHER-7", "May OTHER-7 delete it?")):
                plan = {"tickets": [{"key": key}], "questions": [{"text": q, "status": "resolved", "answer": "Yes"}]}
                ingest.ingest_plan(con, plan, "2026-01-02T00:00:00Z")
            visited = {"run_id": "r-1", "mode": "explore", "target": "/list", "build": "1.0", "status": "COMPLETED"}
            ingest.ingest(con, {**visited, "summary": "s", "pages": [{"route": "/list", "name": "List"}], "bugs": []})
        finally:
            con.close()
        brief = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        self.assertIn("May PROJ-1 send it? → Yes", brief)
        self.assertNotIn("OTHER-7", brief)

    def test_a_ticket_brief_lists_the_open_plan_questions_of_its_tickets(self):
        """Found live: a case said "See Q1", the explorer could not read Q1 and filed its behaviour as a CONFIRMED bug."""
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plan["questions"] = [
            "Q1 [BLOCKING] What should a typed hour 13 show?",
            {"text": "Q2 [HIGH] May PROJ-1 round it?", "ticket": "PROJ-1"},
            {"text": "Q3 [HIGH] May OTHER-7 delete it?", "ticket": "OTHER-7"},
            {"text": "Q4 [LOW] Is 0 allowed?", "status": "resolved", "answer": "Yes"},
        ]
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        briefs = {
            m: Path(self.dispatch("/list?a=1", "--mode", m)[1]["brief"]).read_text() for m in ("ticket", "explore")
        }
        self.assertIn("## Open plan questions", briefs["ticket"])
        self.assertIn("- Q1 [BLOCKING] What should a typed hour 13 show?", briefs["ticket"])
        self.assertIn("- Q2 [HIGH] May PROJ-1 round it?", briefs["ticket"])
        self.assertNotIn("OTHER-7", briefs["ticket"])
        asked = briefs["ticket"].split("## Open plan questions")[1].split("\n## ")[0]
        self.assertNotIn("Is 0 allowed?", asked)  # answered: a decision, not an open question
        self.assertIn("- Q1 [BLOCKING] What should a typed hour 13 show?", briefs["explore"])  # an exploration's too

    def test_a_ticket_brief_holds_its_plans_answers_before_memory_has_them(self):
        """A plan answered after its last ingest (the user's edit before `go`, a retest's answers from Jira) or a page
        with no card yet: the brief listed the question neither as open nor among the card's DECISIONS."""
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plan["questions"] = [
            {"text": "Q1 [BLOCKING] Is 130 allowed?", "ticket": "PROJ-1", "status": "resolved", "answer": "Yes, saved"},
            {"text": "Q2 [HIGH] May OTHER-7 delete it?", "ticket": "OTHER-7", "status": "resolved", "answer": "Yes"},
        ]
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        brief = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        self.assertIn("- Q1 [BLOCKING] Is 130 allowed? → Yes, saved", brief)
        self.assertNotIn("OTHER-7", brief)
        self.assertNotIn("## Open plan questions", brief)

    def test_a_ticket_brief_names_the_impacted_areas_of_its_page_and_cases_and_no_others(self):
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plan["cases"][0]["impact_ids"] = ["IMP-2"]
        impact = [
            {"id": "IMP-1", "area": "Zone list", "route": "/list", "dependency_kind": "direct", "risk": "High",
             "relationship": "Shows the saved limit"},
            {"id": "IMP-2", "area": "Limit rule", "dependency_kind": "upstream", "risk": "High",
             "relationship": "Shared validation", "covering_cases": ["TC-1"]},
            {"id": "IMP-3", "area": "Reports", "route": "/reports", "dependency_kind": "downstream", "risk": "Low",
             "relationship": "Sums limits"},
            *({"id": f"IMP-{n}", "area": f"Area {n}", "route": "/list", "dependency_kind": "indirect", "risk": "Low",
               "relationship": "x" * 400} for n in range(4, 14)),
        ]  # fmt: skip
        impact = [{**x, "exclusion_reason": "x"} for x in impact]  # the dispatch gate wants each covered or excluded
        run_folder.plan(self.run_dir).write_text(json.dumps({**plan, "impact_map": impact}))
        brief = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        part = brief.split("## Impact focus (route dependencies to watch)\n", 1)[1].split("\n\n")[0]
        lines = part.splitlines()
        self.assertEqual(len(lines), 8)  # capped
        self.assertTrue(lines[0].startswith("- IMP-1 [direct, High]: Zone list — Shows the saved limit"), lines[0])
        self.assertTrue(lines[1].startswith("- IMP-2 [upstream, High]: Limit rule"), lines[1])
        self.assertNotIn("IMP-3", part)  # another page's, named by no given case
        self.assertTrue(all(len(x) <= 300 for x in lines))
        for label in ("RELATED PAGES", "CLIENT/SERVER", "CROSS-PAGE", "impacted_routes"):  # tests/test_graph.py NoGraph
            self.assertNotIn(label, brief)
        explore = Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text()
        self.assertIn("Impact focus", explore)  # an exploration's trace has an impact map too
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        self.assertNotIn("Impact focus", Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text())

    def test_a_spot_check_brief_is_scoped_to_its_component(self):
        """ADR 0021: a spot-check of a secondary page gets its given cases and Impact focus, a ticket-sized card with
        no explore-only lists, and the rule to check only that component."""
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        impact = [{"id": "IMP-1", "area": "Zone picker", "route": "/list", "dependency_kind": "shared-component",
                   "risk": "High", "relationship": "Same ZonePicker as /form", "exclusion_reason": "x"}]  # fmt: skip
        run_folder.plan(self.run_dir).write_text(json.dumps({**plan, "impact_map": impact}))
        out = self.dispatch("/list?a=1", "--mode", "spot-check")[1]
        brief = Path(out["brief"]).read_text()
        self.assertEqual(out["mode"], "spot-check")
        self.assertIn("mode: spot-check", brief)
        self.assertIn("- IMP-1 [shared-component, High]: Zone picker", brief)
        self.assertIn("SPOT-CHECK:", brief)
        self.assertNotIn("UNTRIED:", brief.split(brief_format.CARD, 1)[1])
        (self.home / ".active").unlink()
        self.assertNotIn("SPOT-CHECK:", Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text())

    def test_an_explore_card_caps_its_code_rules(self):  # found by audit: every rule made 100K-token briefs
        con = core.connect()
        try:
            with con:
                con.execute("INSERT OR IGNORE INTO pages(route) VALUES('/list')")
                con.executemany(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    [("/list", "rule", f"field {n}", "required", "a.jsx:1", "/repo", "frontend", core.now(), "a.jsx")
                     for n in range(30)],
                )  # fmt: skip
        finally:
            con.close()
        brief = Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text()
        self.assertIn("more rules and endpoints: qa-mem code '/list'", brief)

    def test_a_brief_emits_optional_case_prerequisites_and_rationale(self):

        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plain_brief = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        self.assertNotIn("  Prerequisites:", plain_brief)
        self.assertNotIn("  Why:", plain_brief)

        plan["cases"] = [
            {
                **plan["cases"][0],
                "prerequisites": "Admin role",
                "rationale": "Shared dropdown labels feed /reports filter",
            },
            {
                **plan["cases"][0],
                "id": "TC-2",
                "title": "List prereqs and long rationale",
                "prerequisites": ["Role: editor", "Zone qa-sdet-1 exists"],
                "rationale": "r" * 400,
            },
            {
                **plan["cases"][0],
                "id": "TC-3",
                "title": "Empty optional fields",
                "prerequisites": [],
                "rationale": "",
            },
            *({**c, "id": f"TC-{n}"} for n, c in enumerate(plan["cases"][1:], 4)),  # the other pages': each AC's case
        ]
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        brief = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        self.assertIn("  Prerequisites: Admin role\n  Why: Shared dropdown labels feed /reports filter\n  1. ", brief)
        self.assertIn("  Prerequisites: Role: editor; Zone qa-sdet-1 exists\n", brief)
        why_lines = [line for line in brief.splitlines() if line.startswith("  Why: ")]
        self.assertEqual(len(why_lines), 2)
        self.assertLessEqual(len(why_lines[1]), briefs.LINE_CHARS)
        self.assertTrue(why_lines[1].endswith("…"), why_lines[1])
        tc3_block = brief.split("- TC-3 ", 1)[1].split("\n\n", 1)[0]
        self.assertNotIn("Prerequisites:", tc3_block)
        self.assertNotIn("Why:", tc3_block)
        for label in ("RELATED PAGES", "CLIENT/SERVER", "CROSS-PAGE", "impacted_routes"):
            self.assertNotIn(label, brief)

    def test_a_ticket_brief_drops_the_cards_open_ended_lists(self):  # 20 of 63 post-case minutes went to them
        """Found by the memory audit too: COVERED, UNTRIED, NOT APPLICABLE and UNTESTED TARGETS (about 1.2 KB) steer an
        explore run's heuristics; a ticket or spot-check run checks its cases, so its brief asks the card for none of
        them (cards.CardOpts.open_ended; the card's own test says what it leaves out). An explore brief keeps every one."""
        from qa_sdet import cards

        with mock.patch.object(cards, "card", return_value="PAGE /list") as card:
            for m in ("ticket", "explore", "spot-check"):  # found by audit: no test pinned spot-check's
                self.dispatch("/list?a=1", "--mode", m)
        self.assertEqual([c.kwargs["opts"].open_ended for c in card.call_args_list], [False, True, False])

    def test_a_brief_card_is_focused_on_the_given_cases_and_capped_by_mode(self):
        """Found by the perf plan: a ticket brief's card ordered its facts and untested fields by the charter only.
        A ticket brief focuses the card on its given cases (titles, steps, expected). Found by the memory audit: every
        rule and endpoint swelled ticket briefs to 14-25 KB, so a ticket brief prints the 25 locators, 10 rules and
        6 endpoints its focus ranks first; an explore brief prints every rule and endpoint."""
        from qa_sdet import cards

        with mock.patch.object(cards, "card", return_value="PAGE /list") as card:
            self.dispatch("/list?a=1", "--focus", "rounding")
            self.dispatch("/list?a=1", "--mode", "explore", "--focus", "rounding")
        (ticket, explore) = [c.kwargs for c in card.call_args_list]
        caps = ticket["opts"].caps
        self.assertEqual((caps.locators, caps.rules, caps.apis), (25, 10, 6))
        caps = explore["opts"].caps  # found by audit: every rule and endpoint made 100K-token explorer turns
        self.assertEqual((caps.locators, caps.rules, caps.apis), (40, 20, 15))
        self.assertIn("rounding", ticket["focus"])
        self.assertIn("Save 130", ticket["focus"])  # TC-1's title
        self.assertIn("Saved", ticket["focus"])  # its expected result
        self.assertIn("Open", ticket["focus"])  # its steps
        self.assertTrue(explore["focus"].startswith("rounding"))
        self.assertIn("Save 130", explore["focus"])  # an explore run given cases ranks by them too
        self.assertEqual(ticket["opts"].tickets, explore["opts"].tickets)
        self.assertEqual(list(ticket["opts"].tickets), ["PROJ-1", "PROJ-2"])

    def test_a_ticket_brief_prints_an_answered_plan_question_once(self):
        """Found by the memory audit: the hook stores the plan's answered questions, so the card's DECISIONS repeated
        every line of the brief's `## Answered plan questions`. The card leaves those out; other decisions stay."""
        from qa_sdet import ingest

        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plan["questions"] = [{"text": "Is 0 valid?", "status": "resolved", "answer": "No", "ticket": "PROJ-1"}]
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        con = core.connect()
        ingest.ingest(con, {"run_id": "r0", "build": "1", "target": "/list", "pages": [{"route": "/list"}]})
        ingest.ingest(
            con,
            {
                "run_id": "r1",
                "build": "1",
                "target": "/list",
                "pages": [{"route": "/list"}],
                "questions": [{"text": "Units?", "status": "resolved", "answer": "km/h"}],
            },
        )
        ingest.ingest_plan(con, plan, core.now())
        con.close()
        ticket = Path(self.dispatch("/list?a=1")[1]["brief"]).read_text()
        self.assertEqual(ticket.count("Is 0 valid?"), 1)
        self.assertIn("## Answered plan questions", ticket.split("Is 0 valid?")[0])
        self.assertIn("- Units? → km/h", ticket.split("DECISIONS")[1])
        explore = Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text()
        self.assertEqual(explore.count("Is 0 valid?"), 1)  # an explore brief prints the plan's answers too, once

    def test_the_plans_known_bugs_reach_every_brief_without_the_flag(self):
        """The Known bugs search runs once per ticket and is stored as the plan's `known_bugs`: each dispatch reads it,
        so the coordinator never repeats the text in each call; --known-bugs still wins."""
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        run_folder.plan(self.run_dir).write_text(json.dumps({**plan, "known_bugs": "PROJ-77 Sort breaks on ties"}))
        brief = Path(self.dispatch("/list?a=1")[1]["brief"]).read_text()
        self.assertIn("## Known Jira bugs", brief)
        self.assertIn("resolved", brief.lower())
        self.assertIn("regression", brief.lower())
        self.assertIn("PROJ-77 Sort breaks on ties", brief)
        brief = Path(self.dispatch("/list?a=1", "--known-bugs", "PROJ-88 Other")[1]["brief"]).read_text()
        self.assertIn("PROJ-88 Other", brief)
        self.assertNotIn("PROJ-77", brief)

    def test_known_bugs_a_planner_lists_reach_the_brief_too(self):
        """Found in the fixture runs: planners write `known_bugs` as a list, of objects or text, on the plan or on each
        ticket; the brief read only the plan's text, so a remembered FIXED bug reached no explorer."""
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plan["known_bugs"] = [{"key": "PROJ-77", "status": "open", "summary": "Sort breaks on ties"}, "PROJ-79 Typo"]
        plan["tickets"][0]["known_bugs"] = [{"key": "113a6473bd6a", "status": "FIXED", "summary": "Blank last seen"}]
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        known = Path(self.dispatch("/list?a=1")[1]["brief"]).read_text().split("## Known Jira bugs", 1)[1]
        for line in (
            "- PROJ-77 [open] Sort breaks on ties",
            "- PROJ-79 Typo",
            "- 113a6473bd6a [FIXED] Blank last seen",
        ):
            self.assertIn(line, known)
        plan["known_bugs"], plan["tickets"][0]["known_bugs"] = [], []
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        self.assertNotIn("## Known Jira bugs", Path(self.dispatch("/list?a=1")[1]["brief"]).read_text())

    def test_a_route_whose_query_the_scrub_masks_finds_its_cases_by_either_spelling(self):
        """Every reader gets the scrubbed plan, so a case's route reads `?session_id=[REDACTED]`: the route asked is
        scrubbed alike, so the route as the app shows it and as plan-find prints it both find the case."""
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        plan["cases"][1]["route"] = "/detail?session_id=5"
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        for route in ("/detail?session_id=5", "/detail?session_id=[REDACTED]"):
            with self.subTest(route=route):
                code, out, err = self.dispatch(route)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out["case_count"], 1)

    def test_brief_holds_this_routes_cases_its_tickets_acs_rules_and_card(self):
        code, out, _ = self.dispatch("/list?a=1", "--known-bugs", "PROJ-77 Sort breaks on ties")
        self.assertEqual(code, 0)
        self.assertEqual(
            {k: out[k] for k in ("slug", "target", "mode", "case_count")},
            {"slug": "list", "target": "https://qa.example.com/list?a=1", "mode": "ticket", "case_count": 1},
        )
        brief = Path(out["brief"]).read_text()
        self.assertEqual(Path(out["brief"]), run_folder.brief(self.run_dir, "list"))
        for want in (
            "out: " + str(self.run_dir),
            "slug: list",
            "faults: no",
            "TC-1",
            "Saves 0-130",
            "Rejects 131",
            "RULES:\nnever click Confirm",
            "PROJ-77 Sort breaks on ties",
            "mapRoute: /map",
            "NO CARD for '/list?a=1'",
            str(ROOT / "references"),
        ):
            self.assertIn(want, brief)
        for gone in ("TC-3", "Sorted by date", "abcdefghijklmnopqrst", "budget:", "minutes:"):
            self.assertNotIn(gone, brief)  # another route's case and ticket; a secret; the run limits are gone
        m = json.loads((self.home / ".active").read_text())
        self.assertEqual((m["run_dir"], m["slug"]), (str(self.run_dir), "list"))

    def test_the_explorers_prompt_names_what_its_first_turn_needs(self):
        """Found by the perf review: the prompt named only the brief, so the explorer's first turn read it and its
        second read its mode's files and opened the page. Four lines name the brief, the mode, the references and the
        target: one turn does all three. The stop hook still finds the brief by its `brief=` line."""
        from qa_sdet import cli as cli_mod

        for mode in ("ticket", "explore"):
            code, out, _ = self.dispatch("/list?a=1", "--mode", mode)
            self.assertEqual(
                out["prompt"].split("\n"),
                [
                    f"brief={out['brief']}",
                    f"mode={mode}",
                    f"refs={ROOT / 'references'}",
                    f"target={out['target']}",
                ],
            )
        code, out, err = self.dispatch("/list?a=1", "--mode", "locators")  # a mode an older version had
        self.assertEqual((code, out), (2, None), err)
        said = {"type": "user", "message": {"role": "user", "content": self.dispatch("/list?a=1")[1]["prompt"]}}
        t = self.t / "transcript.jsonl"
        t.write_text(json.dumps(said) + "\n")
        marker = {"run_dir": str(self.run_dir), "slug": "other"}
        own = cli_mod._own_run(marker, {"agent_transcript_path": str(t)})
        self.assertEqual((own["run_dir"], own["slug"]), (str(self.run_dir), "list"))

    def test_an_explore_run_gets_the_projects_rules_and_its_marker(self):
        """An explore run sits in qa-out/runs: the brief still holds the project's qa-rules.md, and the marker names
        the run."""
        from qa_sdet import ops

        run = ops.make_rundir(self.proj, "explore-list")
        run_folder.plan(run).write_text(json.dumps({"kind": "explore", "tickets": [], "cases": []}))
        code, out, err = cli("dispatch", str(run), "--route", "/list")
        self.assertEqual(code, 0, err)
        self.assertIn("RULES:\nnever click Confirm", Path(json.loads(out)["brief"]).read_text())
        self.assertEqual(core.project_of(run), self.proj.resolve())
        m = json.loads((self.home / ".active").read_text())
        self.assertEqual((m["run_dir"], m["slug"]), (str(run), "list"))
        self.assertEqual(run.parent, self.proj.resolve() / "qa-out/runs")

    def test_a_section_brief_says_how_to_reach_the_section(self):
        """#28, ADR 0015: a section route on a host route sectionHosts lists is reached by its click path: a record of
        its group, then its titles in order, at the start of every run-cases case too; the run's route stays the
        section route. A group's own screen names no title to click."""
        from qa_sdet import ops

        section = "/workspace#/section/group-a/settings/general"
        cfg = json.loads(core.CONFIG.read_text())
        run = ops.make_rundir(self.proj, "explore-workspace")
        run_folder.plan(run).write_text(json.dumps({"kind": "explore", "tickets": [], "cases": []}))

        def text_of(route):
            (self.home / ".active").unlink(missing_ok=True)
            code, out, err = cli("dispatch", str(run), "--route", route)
            self.assertEqual(code, 0, err)
            text = Path(json.loads(out)["brief"]).read_text()
            self.assertIn(f"route: {route}\ntarget: https://qa.example.com{route}\n", text)
            return text

        def line(route):
            return next((x for x in text_of(route).splitlines() if x.startswith("section: ")), None)

        self.config(**cfg)
        self.assertIsNone(line(section))
        self.config(**cfg, sectionHosts=["/workspace"])
        said = line(section)
        self.assertIn("page-start opens /workspace;", said)
        self.assertIn("a record of the group 'group-a'", said)
        self.assertIn("BLOCKED, --blocked-by setup", said)
        self.assertIn("click the tree titles 'settings' > 'general' in order", said)
        self.assertNotIn("run-cases", said)  # the brief gives no case
        self.assertIn("run `qa-mem probe map` once it shows", text_of(section))  # page-start mapped the host
        run_folder.plan(run).write_text(json.dumps({"kind": "explore", "tickets": [], "cases": [
            {"id": "TC-1", "route": section, "steps": ["Open"], "expected": "x", "priority": "P1"}]}))  # fmt: skip
        self.assertIn(
            "run-cases starts each case at /workspace: begin each case's steps with that pick and those clicks",
            line(section),
        )
        said = line("/workspace#/section/group-a/settings/entry%2fexit")  # a title's own slash: one title to click
        self.assertIn("click the tree titles 'settings' > 'entry/exit' in order", said)
        said = line("/workspace#/section/group-a")
        self.assertNotIn("click the tree titles", said)
        self.assertIn("no title to click", said)

    def test_a_brief_names_the_last_tenant_and_how_to_record_this_runs(self):
        """#29, ADR 0016: the explorer reads the tenant from the app's switcher; the brief names the tenant its card
        was filtered for (memory's last), which `record` compares with the one the explorer reads."""

        def brief():
            (self.home / ".active").unlink(missing_ok=True)
            code, out, err = self.dispatch("/form")
            self.assertEqual(code, 0, err)
            return Path(out["brief"]).read_text()

        text = brief()
        self.assertNotIn("\ntenant: ", text)
        said = next(x for x in text.splitlines() if x.startswith("TENANT: "))
        self.assertIn('{"env": {"tenant": ', said)
        self.assertIn('"scope": "tenant"', said)
        con = core.connect()
        with con:
            core.set_meta(con, "tenant", "Tenant A")
        con.close()
        text = brief()
        self.assertIn("\ntenant: Tenant A\n", text)
        self.assertEqual(run_folder.brief_fields(self.run_dir, "form").tenant, "Tenant A")

    def test_a_ticket_brief_labels_a_plan_answer_for_one_tenant(self):  # #29: as the card labels it once ingested
        plan = json.loads(run_folder.plan(self.run_dir).read_text())
        q = {"text": "Q1 [BLOCKING] Is 130 allowed?", "ticket": "PROJ-1", "status": "resolved", "answer": "Yes"}
        plan["questions"] = [{**q, "scope": "Tenant B"}]
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        brief = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        self.assertIn("- [tenant: Tenant B] Q1 [BLOCKING] Is 130 allowed? → Yes", brief)

    def test_resume_and_retest_in_a_ticket_folder(self):
        """qa-run's and qa-verify's --resume and --retest run in the ticket's own folder, qa-out/tickets/<KEY>/: plan-find
        reads its state there, and dispatch gives the open cases (resume) or the ones it names (retest) with the marker
        in qa-out."""
        from support import PLAN1

        from qa_sdet import ops, runstate

        run = ops.ticket_rundir(self.proj, "PROJ-1")
        run_folder.plan(run).write_text(json.dumps(PLAN1))
        self.assertEqual(cli("dispatch", str(run), "--route", "/form")[0], 0)
        done = {"run_id": "r1", "target": "/form", "build": "1.0", "status": "INCOMPLETE"}
        done["cases"] = [{"id": "TC-1", "status": "PASS", "actual": "Saved"}, {"id": "TC-2", "status": "NOT_RUN"}]
        run_folder.run_file(run, "form").write_text(json.dumps(done))
        lr = runstate.plan_find(self.proj, keys=["PROJ-1"])["latest_run"]
        self.assertEqual((lr["run_dir"], lr["incomplete_routes"]), (str(run), ["/form"]))
        resume = json.loads(cli("dispatch", str(run), "--route", "/form")[1])  # --resume: the open case
        self.assertEqual((resume["case_count"], resume["held"]), (1, 1))
        self.assertEqual([c["id"] for c in lr["retest_cases"]], ["TC-2"])
        retest = json.loads(cli("dispatch", str(run), "--route", "/form", "--cases", "TC-2")[1])  # --retest
        self.assertEqual(retest["case_count"], 1)
        self.assertEqual(json.loads((self.home / ".active").read_text())["run_dir"], str(run))
        self.assertEqual(run.parent, self.home / "tickets")
        self.assertFalse((run.parent / ".active").exists())  # the marker is qa-out's, not tickets/'s

    def test_faults_goes_to_the_marker_and_the_brief(self):
        marker = lambda: json.loads((self.home / ".active").read_text())
        out = self.dispatch("/list?a=1")[1]
        self.assertIs(marker()["faults"], False)
        self.assertIn("faults: no\n", Path(out["brief"]).read_text())
        out = self.dispatch("/list?a=1", "--faults")[1]
        self.assertIs(marker()["faults"], True)
        self.assertIn("faults: yes\n", Path(out["brief"]).read_text())
        for said in (marker(), Path(out["brief"]).read_text()):
            self.assertNotIn("api_writes", said)  # api-probe sends reads only
        self.assertEqual(self.dispatch("/list?a=1", "--api-writes")[0], 2)  # an option an older version had

    def test_the_brief_says_what_the_run_may_change(self):
        """Found live: an explorer whose case lacked its precondition created a shared record nobody had approved. A run
        changes the app's data only as the plan's `may_change` lines say, in any mode; without one the brief says so."""
        plan = run_folder.plan(self.run_dir)
        data = json.loads(plan.read_text())
        brief = lambda *more: Path(self.dispatch("/list?a=1", *more)[1]["brief"]).read_text()
        nothing = (
            "\nMAY CHANGE: nothing (the user approved no change to the app's data: a case that needs a record created, "
            "edited or deleted is BLOCKED, --blocked-by approval; a check with no case: not_tested, needs_setup)\n"
        )
        self.assertIn(nothing, brief())
        self.assertIn(nothing, brief("--mode", "explore"))
        for odd in ([], "", None, {"a": 1}, [None, " ", {}, [], 7], ["none"], ["Nothing."], "n/a"):  # names no change
            plan.write_text(json.dumps({**data, "may_change": odd}))
            self.assertIn(nothing, brief(), odd)
        approved = "\nMAY CHANGE (the user approved exactly these; any other change to the app's data is not yours):\n"
        lines = ["create zones named qa-sdet-…", " group North:\nswitch Mixed on, then off ", 7, "none"]
        plan.write_text(json.dumps({**data, "may_change": lines}))
        said = brief()
        self.assertIn(approved + "- create zones named qa-sdet-…\n- group North: switch Mixed on, then off\n\n", said)
        self.assertNotIn("MAY CHANGE: nothing", said)
        self.assertLess(said.index("MAY CHANGE"), said.index("RULES:"))
        plan.write_text(json.dumps({**data, "may_change": "create zones named qa-sdet-…"}))  # one line, not a list
        self.assertIn(approved + "- create zones named qa-sdet-…\n", brief())

    def test_the_brief_splits_run_approvals_into_writes_read_only_scope_and_declined(self):
        """Structured run approvals (ADR 0007): approved data changes and operational actions are MAY CHANGE lines with
        their target and parameters; legacy read-only target_scope items are auto-dropped and logged unless qa-rules.md
        explicitly forbids viewing (in which case APPROVED SCOPE is emitted without approving writes); a declined item
        of a given case is named so its case blocks."""
        from qa_sdet import brief_format

        plan = run_folder.plan(self.run_dir)
        data = json.loads(plan.read_text())
        base = {"id": "APR-1", "kind": "target_scope", "summary": "Read device D-2 as well", "target": "device D-2",
                "cases": ["TC-1"], "parameters": {}, "status": "approved"}  # fmt: skip
        brief = lambda: Path(self.dispatch("/list?a=1")[1]["brief"]).read_text()
        # Issue A3: without an explicit view-ban rule, a read-only target_scope item is auto-dropped (even if pending)
        plan.write_text(json.dumps({**data, "approvals": {"reviewed": True, "items": [base | {"status": "pending"}]}}))
        code, payload, err = self.dispatch("/list?a=1")
        self.assertEqual(code, 0, (payload, err))
        self.assertEqual(payload.get("auto_dropped_approvals"), ["APR-1"])
        said = Path(payload["brief"]).read_text()
        self.assertIn("\nMAY CHANGE: nothing (", said)
        self.assertNotIn("\nAPPROVED SCOPE (", said)
        log = (self.proj / "qa-out/plugin-log.jsonl").read_text()
        self.assertIn("target_scope_auto_dropped", log)
        cli("marker", "stop", str(self.proj))
        # With an explicit view-ban rule in qa-rules.md, legacy target_scope renders into APPROVED SCOPE (read only)
        orig_rules = (self.proj / "qa-rules.md").read_text()
        (self.proj / "qa-rules.md").write_text(orig_rules + "\n- Do not view other devices without approval.\n")
        plan.write_text(json.dumps({**data, "approvals": {"reviewed": True, "items": [base]}}))
        said = brief()
        self.assertIn("\nMAY CHANGE: nothing (", said)
        self.assertIn("\nAPPROVED SCOPE (", said)
        self.assertIn("\n- Read device D-2 as well (target: device D-2)\n", said)
        self.assertEqual(brief_format.may_change(said), [])  # a write on this run is still unapproved
        self.assertIn("NOT APPLICABLE", Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text())
        cli("marker", "stop", str(self.proj))
        (self.proj / "qa-rules.md").write_text(orig_rules)
        # a window the dispatch gate's clock reads (a bare `10:00` is none: it is refused, test_precheck.GateClock)
        run_now = "immediate 5-min run"
        write = base | {"kind": "operational", "summary": "Send one test command", "parameters": {"window": run_now}}
        declined = base | {"id": "APR-2", "kind": "data_change", "summary": "Delete all zones", "status": "declined"}
        other = declined | {"id": "APR-3", "summary": "Edit group", "cases": ["TC-2"]}  # no case of this brief
        plan.write_text(json.dumps({**data, "approvals": {"reviewed": True, "items": [write, declined, other]}}))
        said = brief()
        line = f"Send one test command (target: device D-2; window: {run_now})"
        self.assertIn(f"\nMAY CHANGE (the user approved exactly these; any other change to the app's data is not yours):\n- {line}\n", said)  # fmt: skip
        self.assertEqual(brief_format.may_change(said), [line])
        self.assertNotIn("\nAPPROVED SCOPE (", said)
        self.assertIn("\nDECLINED APPROVALS (", said)
        self.assertIn("\n- TC-1: Delete all zones (target: device D-2)\n", said)
        self.assertNotIn("Edit group", said)
        self.assertLess(said.index("DECLINED APPROVALS"), said.index("RULES"))
        self.assertIn("hard ban", said[: said.index("\nRULES:\n")].rsplit("\n", 1)[1])  # the line above RULES:

    def test_a_ticket_brief_carries_the_test_data_of_its_cases_tickets(self):
        """Found live: the plan named the records a ticket's cases use, the brief didn't pass them on, and an explorer
        opened another record of the shared QA data. A ticket brief carries the test data of the tickets whose cases it
        gives (scrubbed, capped); an explore brief has none, nor has a brief whose plan names none."""
        from qa_sdet import brief_format

        plan = run_folder.plan(self.run_dir)
        data = json.loads(plan.read_text())
        brief = lambda route, *more: Path(self.dispatch(route, *more)[1]["brief"]).read_text()
        self.assertNotIn("TEST DATA", brief("/list?a=1"))  # the plan names none
        tickets = [
            {
                **data["tickets"][0],
                "plan": {"test_data": "role editor;\nqa-sdet-zone-10 Authorization: Bearer abcdefghijklmnopqrst"},
            },
            {**data["tickets"][1], "plan": {"test_data": ["site North", "record qa-sdet-incident-3"]}},
        ]
        plan.write_text(json.dumps({**data, "tickets": tickets}))
        head = (
            "\nTEST DATA (the plan's: for writes and actions, use the records, targets, roles and tenants named here for "
            "their kind and do not substitute another; read-only viewing of any page, record, tenant, device, log or "
            "export relevant to the ticket is allowed without approval unless RULES explicitly forbids viewing):\n"
        )
        one = brief("/list?a=1")  # TC-1, a PROJ-1 case
        self.assertIn(head + "- PROJ-1: role editor; qa-sdet-zone-10 Authorization: [REDACTED]\n\n", one)
        self.assertNotIn("abcdefghijklmnopqrst", one)
        self.assertNotIn("qa-sdet-incident-3", one)  # PROJ-2's: no case of it here
        self.assertLess(one.index("MAY CHANGE"), one.index("TEST DATA"))
        self.assertLess(one.index("TEST DATA"), one.index("RULES:"))
        self.assertIn(head + "- PROJ-2: site North; record qa-sdet-incident-3\n", brief("/list?a=2"))
        self.assertEqual(brief_format.may_change(one), [])  # the block after MAY CHANGE is none of its lines
        self.assertNotIn("TEST DATA", brief("/list?a=1", "--mode", "explore"))
        tickets[0]["plan"]["test_data"] = "x" * 9000
        plan.write_text(json.dumps({**data, "tickets": tickets}))
        block = brief("/list?a=1").split("TEST DATA")[1].split("\n\n")[0].split("\n", 1)[1]  # the lines below its head
        self.assertLessEqual(len(block), briefs.TEST_DATA_CAP)
        self.assertIn("x" * 100, block)

    def test_duplicate_is_not_applicable_when_nothing_may_change(self):
        """A duplicate save is a change: with `MAY CHANGE: nothing` the card leaves it out of UNTRIED and says there
        is nothing to record; with an approved change it stays a heuristic to try."""
        plan = run_folder.plan(self.run_dir)
        data = json.loads(plan.read_text())
        na = "NOT APPLICABLE (skip it; nothing to record): duplicate"
        untried = lambda text: re.search(r"(?:UNTRIED|Untried heuristics): ([^\n]*)", text).group(1).split(", ")
        text = Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text()
        self.assertIn(f"\n{na} (nothing may change: a duplicate save is a change)\n", text)
        self.assertNotIn("duplicate", untried(text))
        text = Path(self.dispatch("/list?a=1", "--mode", "ticket")[1]["brief"]).read_text()
        self.assertNotIn("NOT APPLICABLE", text)  # a ticket run tries no heuristic: neither list is in its brief
        self.assertIsNone(re.search(r"UNTRIED|Untried heuristics", text))
        plan.write_text(json.dumps({**data, "may_change": ["create zones named qa-sdet-…"]}))
        text = Path(self.dispatch("/list?a=1", "--mode", "explore")[1]["brief"]).read_text()
        self.assertNotIn(na, text)
        self.assertIn("duplicate", untried(text))

    def test_a_ticket_brief_marks_the_acs_its_cases_check(self):
        """Found live: an explorer given one case checked three other AC of its ticket, 35 minutes of another page's
        work: the brief listed every AC alike. The AC its cases name are its own; the others are context."""
        plan = run_folder.plan(self.run_dir)
        data = json.loads(plan.read_text())
        mine, other, one = (
            "\n## Acceptance criteria your cases check\n",
            "\n## Other acceptance criteria of their tickets (context: other cases check them, you don't)\n",
            "\n## Acceptance criteria of their tickets\n",
        )
        ac1, ac2 = "- PROJ-1 AC-1: Saves 0-130\n", "- PROJ-1 AC-2: Rejects 131\n"

        def brief(ac):
            cases = [{**data["cases"][0], "ac": ac}, *data["cases"][1:]]
            plan.write_text(json.dumps({**data, "cases": cases}))
            return Path(self.dispatch("/list?a=1")[1]["brief"]).read_text()

        self.assertIn(mine + ac1 + other + ac2, brief("AC-1"))
        self.assertIn(mine + ac2 + other + ac1, brief(" ac-2 "))  # an id is compared as the report compares it
        for both in ("AC-1, AC-2", ["AC-1", "AC-2"]):  # a case may check several, written either way
            said = brief(both)
            self.assertIn(mine + ac1 + ac2, said, both)
            self.assertNotIn("Other acceptance criteria", said, both)
        for none in ("", None, "AC-9", []):  # it names none of them: all are listed, under one heading as before
            said = brief(none)
            self.assertIn(one + ac1 + ac2, said, none)
            self.assertNotIn("your cases check", said, none)

    def test_a_route_without_its_leading_slash_targets_the_qa_host(self):
        """'form' is '/form': the target stays on qaBaseUrl's host, as the allowedHosts check before it read it."""
        for route, url in (
            ("list?a=1", "https://qa.example.com/list?a=1"),
            ("/list?a=1", "https://qa.example.com/list?a=1"),
        ):
            out = self.dispatch(route)[1]
            self.assertEqual(out["target"], url, route)
            self.assertIn(f"target: {url}\n", Path(out["brief"]).read_text())
        self.assertEqual(self.dispatch(".evil.example/x")[1]["target"], "https://qa.example.com/.evil.example/x")

    def test_dispatch_gives_the_run_its_scratch_folder(self):
        """A run folder made before scratch/ existed gets one when its next explorer is set up."""
        self.assertFalse((self.run_dir / "scratch").exists())
        self.dispatch("/list?a=1")
        self.assertTrue((self.run_dir / "scratch").is_dir())

    def test_open_question_with_assumption_reaches_brief_and_without_assumption_refuses_dispatch(self):
        """Issue B1/B3/B6: brief prints open question's assumption and affected cases as an oracle; a case citing an
        open question with no assumption is refused by dispatch."""
        plan = run_folder.plan(self.run_dir)
        data = json.loads(plan.read_text())
        cases = [{**data["cases"][0], "expected": "Saved; See Q1"}, *data["cases"][1:]]
        # Open Q1 without assumption -> dispatch refuses TC-1
        plan.write_text(
            json.dumps({**data, "cases": cases, "questions": [{"text": "Q1 [HIGH] Is 0 allowed?", "ticket": "PROJ-1"}]})
        )
        code, payload, err = self.dispatch("/list?a=1")
        self.assertEqual(code, 2, (payload, err))
        self.assertIn("cites open Q1 which has no `assumption`", err)
        # Adding assumption -> dispatch succeeds and brief prints the assumption oracle and affected case
        plan.write_text(
            json.dumps(
                {
                    **data,
                    "cases": cases,
                    "questions": [
                        {
                            "text": "Q1 [HIGH] Is 0 allowed?",
                            "ticket": "PROJ-1",
                            "assumption": "Treat 0 as valid per AC-1 until confirmed",
                        }
                    ],
                }
            )
        )
        code, payload, err = self.dispatch("/list?a=1")
        self.assertEqual(code, 0, (payload, err))
        said = Path(payload["brief"]).read_text()
        self.assertIn("Until answered, judge against: Treat 0 as valid per AC-1 until confirmed", said)
        self.assertIn("(affects: TC-1)", said)
        self.assertIn("SUSPECTED", said)

    def test_dispatch_gives_the_explorer_the_folders_it_writes_into(self):
        """rundir makes only .data/: the explorer's folders come with its setup, since a shell redirect
        (`> <out>/evidence/BUG-1-network.txt`) makes none. One already there keeps its files."""
        for sub in ("bugs", "evidence", "repro"):
            (self.run_dir / sub).rmdir()  # the fixture's, empty: a folder as rundir makes it now
        (self.run_dir / "bugs").mkdir()
        (self.run_dir / "bugs/BUG-1.md").write_text("x")
        self.assertEqual(self.dispatch("/list?a=1")[0], 0)
        for sub in ("bugs", "evidence", "repro", "scratch"):
            self.assertTrue((self.run_dir / sub).is_dir(), sub)
        self.assertEqual((self.run_dir / "bugs/BUG-1.md").read_text(), "x")

    def test_the_run_limit_flags_and_spend_are_gone(self):
        for flag in ("--budget", "--minutes", "--max-turns"):
            self.assertEqual(self.dispatch("/list?a=1", flag, "5")[0], 2, flag)
        self.assertEqual(cli("spend", str(self.run_dir))[0], 2)
        self.dispatch("/list?a=1")
        cli("marker", "stop", str(self.proj))
        self.assertFalse((run_folder.data(self.run_dir) / "spend.jsonl").exists())

    def test_routes_with_one_slug_get_their_own_and_a_route_keeps_its_slug(self):
        self.assertEqual(self.dispatch("/list?a=1")[1]["slug"], "list")
        self.assertEqual(self.dispatch("/list?a=2", "--focus", "ties")[1]["slug"], "list-2")
        self.assertEqual(self.dispatch("/list?a=1")[1]["slug"], "list")  # --resume of that route: same run file
        self.assertIn("FOCUS: ties", run_folder.brief(self.run_dir, "list-2").read_text())

    def test_hash_routes_that_differ_by_their_query_get_their_own_slug(self):  # found in audit: one run file for both
        self.assertEqual(self.dispatch("/#/list?a=1")[1]["slug"], "list")
        self.assertEqual(self.dispatch("/#/list?a=2")[1]["slug"], "list-2")
        self.assertEqual(self.dispatch("https://qa.example.com/#/list?a=1")[1]["slug"], "list")  # --resume
        self.assertEqual(core.route_key("/app?x=1#/list?a=2"), ("/app#/list", "a=2&x=1"))
        self.assertEqual(core.route_key("/list#section?a=2"), ("/list", ""))  # a plain anchor is no route
        # #155: reordered or differently encoded query params canonicalize to one page
        self.assertTrue(core.same_page("/index.php?page=zones&tab=1", "/index.php?tab=1&page=zones"))
        self.assertTrue(core.same_page("/list?q=a%20b", "/list?q=a+b"))
        self.assertTrue(core.same_page("/list?q=a%2Fb", "/list?q=a/b"))
        self.assertEqual(core.keyed_route("/index.php?tab=1&page=zones"), "/index.php?page=zones&tab=1")
        self.assertEqual(core.keyed_route("/list?token=[REDACTED]"), "/list?token=[REDACTED]")

    def test_resume_dispatches_an_unfinished_route_back_into_its_run_file(self):  # found in audit: stuck BLOCKED
        from qa_sdet import runstate

        self.assertEqual(self.dispatch("/list?a=1")[1]["slug"], "list")
        run_folder.run_file(self.run_dir, "list").write_text(
            json.dumps(
                {
                    "run_id": "r1",
                    "target": "https://qa.example.com/list?a=1",
                    "status": "BLOCKED",
                    "block_scope": "session",
                    "summary": "session expired",
                    "cases": [{"id": "TC-1", "status": "NOT_RUN"}],
                }
            )
        )
        routes = runstate.plan_find(self.proj, run_dir=str(self.run_dir))["latest_run"]["incomplete_routes"]
        self.assertEqual(
            routes, ["/list?a=1", "/list?a=2", "/form"]
        )  # each with its query: one brief and run file each
        out = self.dispatch(routes[0])[1]
        self.assertEqual((out["slug"], out["case_count"]), ("list", 1))  # rewrites run-list.json, with its case
        self.assertEqual(self.dispatch("/list/?a=1")[1]["slug"], "list")  # the same route written another way

    def form_run(self, status=None, **results):
        """Three plan cases on /form, dispatched once; then the run file that explorer left (none: status None)."""
        from support import PLAN

        plan = {**PLAN, "cases": [{**c, "route": "/form"} for c in PLAN["cases"][:3]]}  # each AC has its case
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        self.assertEqual(self.dispatch("/form")[1]["slug"], "form")
        if status:
            cases = [{"id": k.replace("_", "-"), "status": v, "actual": "seen"} for k, v in results.items()]
            rid = run_folder.brief_fields(self.run_dir, "form").run_id  # the run file its brief's explorer wrote
            run = {"run_id": rid, "target": "/form", "build": "1.0", "status": status, "cases": cases}
            run_folder.run_file(self.run_dir, "form").write_text(json.dumps(run))
        return run_folder.prior(self.run_dir, "form")

    def given(self, out):
        """The case ids under the brief's Given cases, and its RESUME: line (or None). Its head's `cases:` line names
        the same ids: the set qa-mem case, run-cases and the close read back (results.given_cases, #44)."""
        from qa_sdet import results

        brief = Path(out["brief"]).read_text()
        part = brief.split("## Given cases", 1)[1].split("\n## ", 1)[0] if "## Given cases" in brief else ""
        resume = next((x for x in brief.splitlines() if x.startswith("RESUME:")), None)
        ids = [x.split()[1] for x in part.splitlines() if x.startswith("- ")]
        self.assertEqual(results.given_cases(self.run_dir, out["slug"]), ids)
        return ids, resume

    def test_a_route_dispatched_again_gets_only_the_cases_without_a_result(self):  # a 12-case page ran 4 times
        prior = self.form_run("INCOMPLETE", TC_1="PASS", TC_2="NOT_RUN", TC_3="BLOCKED")
        earlier = json.loads(run_folder.run_file(self.run_dir, "form").read_text())
        out = self.dispatch("/form")[1]
        self.assertEqual((out["case_count"], out["held"]), (2, 1))
        ids, resume = self.given(out)
        self.assertEqual(ids, ["TC-2", "TC-3"])
        self.assertIn("TC-1 PASS", resume)
        self.assertNotIn("TC-2", resume)
        for words in ("the tool keeps", "earlier bugs", "run only the cases below", "list only what you ran"):
            self.assertIn(words, resume)
        self.assertEqual(
            {k: v for k, v in json.loads(prior.read_text()).items() if k != "ran"},
            {"given": ["TC-2", "TC-3"], "run": earlier, "may_change": []},  # what the earlier brief approved
        )
        notice = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines() if '"notice"' in x][
            -1
        ]
        self.assertEqual(
            {k: notice[k] for k in ("kind", "run", "slug", "given", "held")},
            {"kind": "cases_held", "run": self.run_dir.name, "slug": "form", "given": 2, "held": 1},
        )

    def test_a_blocked_run_file_or_none_gives_every_case(self):  # a BLOCKED run's PASS is not trusted
        prior = self.form_run()
        out = self.dispatch("/form")[1]
        self.assertEqual((out["case_count"], out["held"], self.given(out)[1]), (3, 0, None))
        self.assertFalse(prior.exists())
        self.form_run("BLOCKED", TC_1="PASS", TC_2="NOT_RUN", TC_3="NOT_RUN")
        out = self.dispatch("/form")[1]
        self.assertEqual((out["case_count"], out["held"], self.given(out)), (3, 0, (["TC-1", "TC-2", "TC-3"], None)))
        self.assertEqual(json.loads(prior.read_text())["given"], ["TC-1", "TC-2", "TC-3"])

    def test_a_page_last_run_on_an_earlier_build_gets_every_case(self):  # a new build's re-run stopped before it
        self.form_run("COMPLETED", TC_1="PASS", TC_2="FAIL", TC_3="PASS")
        self.assertEqual(self.dispatch("/form")[1]["held"], 3)
        newer = {"run_id": "r2", "target": "/list", "build": "1.1", "status": "COMPLETED", "cases": []}
        run_folder.run_file(self.run_dir, "list").write_text(json.dumps(newer))
        out = self.dispatch("/form")[1]
        self.assertEqual((out["case_count"], out["held"], self.given(out)), (3, 0, (["TC-1", "TC-2", "TC-3"], None)))
        run_folder.run_file(self.run_dir, "list").write_text(json.dumps({**newer, "build": "unknown"}))
        self.assertEqual(self.dispatch("/form")[1]["held"], 3)  # an unknown build can't be compared

    def test_a_result_kept_from_an_earlier_build_is_given_again(self):  # a new build's re-run stopped on this page
        self.form_run("COMPLETED", TC_1="PASS", TC_2="PASS", TC_3="FAIL")
        # the 1.1 re-run got every case and ran TC-1 only; carry_prior kept TC-2 and TC-3 with the build they ran on
        kept = {"build": "1.0", "ran": "2026-11-20"}
        cases = [
            {"id": "TC-1", "status": "PASS", "actual": "seen"},
            {"id": "TC-2", "status": "PASS", "actual": "seen", **kept},
            {"id": "TC-3", "status": "FAIL", "actual": "seen", **kept},
        ]
        run = {"run_id": "r2", "target": "/form", "build": "1.1", "status": "INCOMPLETE", "cases": cases}
        run_folder.run_file(self.run_dir, "form").write_text(json.dumps(run))
        out = self.dispatch("/form")[1]  # --resume, the same command again
        ids, resume = self.given(out)
        self.assertEqual((ids, out["held"]), (["TC-2", "TC-3"], 1))
        self.assertIn("TC-1 PASS", resume)

    def test_a_route_dispatched_again_reads_its_own_browser_signals(self):
        """The request numbers, body verdicts, api-probe calls and console of a route's earlier explorer are not this
        one's. Found by audit: a resumed page's body-check --all read none of the bodies the earlier attempt had judged
        under the same numbers, so a mutation went uncounted, a 500 the page got was taken for the earlier explorer's
        probe, and the earlier attempt's calls and console errors were listed as this one's."""
        from support import done

        from qa_sdet import signals

        self.form_run("INCOMPLETE", TC_1="PASS")
        data, host = run_folder.data(self.run_dir), "https://qa.example.com"
        same = (
            f"1. [GET] {host}/form => [200] OK\n2. [POST] {host}/graphql => [200] OK\n"
            f"3. [GET] {host}/api/zones/5 => [500] Internal Server Error\n"
        )
        (data / "requests-form.log").write_text(same + f"4. [DELETE] {host}/api/zones/9 => [204] No Content\n")
        (data / "bodies-form.json").write_text(json.dumps({"2": [], "3": [], "4": [], "kinds": {"2": "query"}}))
        probe = {"method": "GET", "url": f"{host}/api/zones/5", "status": "500"}  # its line 3 was this probe
        (data / "probes-form.jsonl").write_text(json.dumps(probe) + "\n")
        (data / "console-form.log").write_text("[ERROR] TypeError: rows is undefined @ app.js:1\n")
        self.dispatch("/form")  # --resume: the same route again, a new browser that numbers its calls from 1
        sent = '{"operationName": "SaveNote", "query": "mutation SaveNote { saveNote { ok } }"}'

        def browser(cmd, **kw):
            if cmd[2:] == ["requests", "--all"]:
                return done(0, out="### Result\n" + same)  # the page's own calls, in the earlier order
            return done(0, out=sent if cmd[3] == "request-body" else '{"data": {"saveNote": {"ok": true}}}')

        with FakeBrowser(browser):
            self.assertEqual(cli("body-check", str(self.run_dir), "--slug", "form", "--all")[0], 0)
        t = signals.triage_signals(self.run_dir, "form", {})
        self.assertEqual(t.writes, [("POST /graphql#SaveNote", 1)])
        self.assertEqual([key for key, *_ in t.app], ["GET /api/zones/5 → 500"])

    def test_a_refused_dispatch_leaves_the_earlier_explorers_browser_files(self):
        """Found by audit: a dispatch refused for a --cases id the route lacks dispatched nothing, yet the earlier
        explorer's request log was already gone."""
        self.form_run("INCOMPLETE", TC_1="PASS")
        log = run_folder.browser_file(self.run_dir, "form", "requests")
        log.write_text("1. [GET] https://qa.example.com/form => [200] OK\n")
        self.assertEqual(self.dispatch("/form", "--cases", "TC-9")[0], 2)
        self.assertTrue(log.is_file())
        self.assertEqual(self.dispatch("/form")[0], 0)  # control: a new attempt starts without it
        self.assertFalse(log.is_file())

    def test_the_briefs_head_names_its_given_cases_or_none(self):
        """`cases: TC-1, TC-2`, or `cases: none` for a page with no given case: a head line needs a value."""
        self.form_run()
        self.assertIn("\ncases: TC-1, TC-2, TC-3\n", Path(self.dispatch("/form")[1]["brief"]).read_text())
        out = self.dispatch("/zones")[1]
        self.assertIn("\ncases: none\n", Path(out["brief"]).read_text())
        self.assertEqual(self.given(out), ([], None))

    def test_a_completed_run_file_gives_only_its_blocked_case(self):
        self.form_run("COMPLETED", TC_1="PASS", TC_2="QUESTION", TC_3="BLOCKED")
        out = self.dispatch("/form")[1]
        ids, resume = self.given(out)
        self.assertEqual((ids, out["case_count"], out["held"]), (["TC-3"], 1, 2))
        self.assertIn("TC-1 PASS, TC-2 QUESTION", resume)

    def test_cases_gives_exactly_those_and_all_gives_every_one(self):
        prior = self.form_run("COMPLETED", TC_1="PASS", TC_2="FAIL", TC_3="PASS")
        out = self.dispatch("/form", "--cases", "TC-3,TC-1")[1]
        self.assertEqual((self.given(out)[0], out["held"]), (["TC-1", "TC-3"], 1))
        self.assertEqual(json.loads(prior.read_text())["given"], ["TC-1", "TC-3"])
        for bad in (["--cases", "TC-9"], ["--cases", "TC-4"], ["--cases", ""], ["--cases", "TC-1", "--all"]):
            code, _, err = self.dispatch("/form", *bad)  # TC-4 is a plan case of another route
            self.assertEqual(code, 2, (bad, err))
        self.assertIn("TC-9", self.dispatch("/form", "--cases", "TC-9")[2])
        out = self.dispatch("/form", "--all")[1]
        self.assertEqual((self.given(out), out["case_count"]), ((["TC-1", "TC-2", "TC-3"], None), 3))

    def test_a_case_given_again_has_its_earlier_images_moved_aside(self):
        """#68 B1: the report and the stop check find a case's images by name (<cid>.png, <cid>-<slug>.png), so the
        dispatch that gives a case again (--retest, --resume, a re-run) moves the earlier attempt's out of evidence/
        into the data folder's prior-evidence/. A case held back keeps its own; a refused dispatch moves nothing."""
        self.form_run("COMPLETED", TC_1="PASS", TC_2="FAIL", TC_3="PASS")
        ev = self.run_dir / "evidence"
        names = ("TC-1.png", "TC-2.png", "TC-2-menu.png", "TC-20.png", "BUG-1.png", "TC-2-notes.txt")
        for n in names:
            (ev / n).write_bytes(b"earlier " + n.encode())
        self.assertEqual(self.dispatch("/form", "--cases", "TC-9")[0], 2)  # refused: nothing moves
        self.assertEqual(sorted(p.name for p in ev.iterdir()), sorted(names))
        out = self.dispatch("/form", "--cases", "TC-2")[1]
        self.assertEqual(self.given(out)[0], ["TC-2"])
        aside = run_folder.prior_evidence(self.run_dir)
        self.assertEqual(aside, run_folder.data(self.run_dir) / "prior-evidence")
        self.assertEqual(sorted(p.name for p in aside.iterdir()), ["TC-2-menu.png", "TC-2.png"])
        self.assertEqual((aside / "TC-2.png").read_bytes(), b"earlier TC-2.png")
        self.assertEqual(sorted(p.name for p in ev.iterdir()), ["BUG-1.png", "TC-1.png", "TC-2-notes.txt", "TC-20.png"])
        (ev / "TC-2.png").write_bytes(b"the second attempt's")  # given a third time: the newest earlier one is kept
        self.dispatch("/form", "--cases", "TC-2")
        self.assertEqual((aside / "TC-2.png").read_bytes(), b"the second attempt's")
        self.assertFalse((ev / "TC-2.png").exists())

    def test_each_dispatch_gives_the_brief_a_new_run_id(self):  # a reused id un-lists the earlier attempt's bugs
        self.form_run()
        ids = [
            re.search(r"^run_id: (\S+)$", Path(self.dispatch("/form")[1]["brief"]).read_text(), re.M).group(1)
            for _ in range(3)
        ]
        self.assertRegex(ids[0], r"^ticket-form-[0-9a-f]{6}-\d{8}-\d{4}")
        self.assertEqual(len(set(ids)), 3, ids)

    def test_two_run_folders_dispatched_in_one_minute_get_two_run_ids(self):
        """Found by audit: two explorations of one route dispatched in the same UTC minute got one run id, and the
        second run's `runs` row in memory replaced the first's. The id names its run folder (a short hash of it) and
        still ends with the time dispatched_at and the plugin-log digest read."""
        from qa_sdet import digest, ingest, ops, results, runfile

        runs = [ops.make_rundir(self.proj, "explore-list") for _ in range(2)]
        at = time.struct_time((2026, 12, 9, 10, 30, 5, 2, 343, 0))  # one UTC minute for both
        ids = []
        for run in runs:
            run_folder.plan(run).write_text(json.dumps({"kind": "explore", "tickets": [], "cases": []}))
            with mock.patch.object(time, "gmtime", return_value=at):
                code, out, err = cli("dispatch", str(run), "--route", "/list")
            self.assertEqual(code, 0, err)
            ids.append(run_folder.brief_fields(run, "list").run_id)
            runfile.merge(run, "list", json.dumps({"facts": [{"text": f"seen in {run.name}", "kind": "rule"}]}))
            ops.marker_stop(self.proj)
        self.assertNotEqual(ids[0], ids[1])
        for rid in ids:
            self.assertRegex(rid, r"^explore-list-[0-9a-f]{6}-20261209-1030$")
            when = time.strftime("%Y%m%d-%H%M", time.gmtime(results.dispatched_at({"run_id": rid}, 0)))
            self.assertEqual(when, "20261209-1030")
            self.assertNotIn("list", digest.Anonymizer().text(rid).removeprefix("explore-"))  # its slug anonymized
        ingest.ingest_pending(self.proj)
        con = core.connect()
        try:
            self.assertEqual(sorted(r[0] for r in con.execute("SELECT id FROM runs")), sorted(ids))
        finally:
            con.close()

    def test_the_brief_the_marker_and_the_held_notice_name_one_run_id(self):  # the plugin log joins a run by it
        self.form_run("INCOMPLETE", TC_1="PASS")
        code, out, _ = self.dispatch("/form")
        rid = re.search(r"^run_id: (\S+)$", Path(out["brief"]).read_text(), re.M).group(1)
        self.assertEqual(json.loads((self.home / ".active").read_text())["run_id"], rid)
        notes = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual([n.get("run_id") for n in notes if n.get("kind") == "cases_held"], [rid])

    def test_a_run_id_in_the_card_or_page_text_is_no_used_run_id(self):
        """Change 1 (#65): dispatch reads the run id a brief used from its head, as every reader does (brief_format):
        a `run_id:` line in the card or page text below the head names no run, so it is not among the used ids."""
        from qa_sdet import brief_format, ops

        self.form_run()
        f = run_folder.brief(self.run_dir, "form")
        rid = brief_format.head(f.read_text()).run_id
        with f.open("a") as out:
            out.write("run_id: planted-by-page-text\n")  # in the brief's last section: the page text
        with mock.patch.object(ops, "_run_id", wraps=ops._run_id) as run_id:
            self.assertEqual(self.dispatch("/form")[0], 0)
        used = run_id.call_args.args[2]
        self.assertIn(rid, used)
        self.assertNotIn("planted-by-page-text", used)

    def test_a_dispatched_brief_reads_back_through_brief_format(self):
        """#65: the brief brief.py writes, with a card cards.py and locators.py wrote into it, reads back through
        brief_format's readers to what dispatch put in: its head, MAY CHANGE lines, FRAME: prefixes and the card's
        open sections."""
        from qa_sdet import brief_format, ingest

        frame = "locator('#module').contentFrame()."
        con = core.connect()
        try:
            rows = [
                ("api", "GET /api/speed", "api.get('/api/speed')"),
                ("api", "PUT /api/speed", "api.put('/api/speed')"),
                ("rule", "speed", "max 130"),
            ]
            with con:
                con.executemany(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    [("/form", *r, "src/F.tsx:1", "/repo", "frontend", "t", "src/F.tsx") for r in rows],
                )
                con.execute(
                    "INSERT INTO observed_endpoints(method,path,status_class,route,build,ts) VALUES(?,?,?,?,?,?)",
                    ("GET", "/api/speed", "2xx", "/form", "1.0", "2099-01-01T00:00:00Z"),
                )
            page = {
                "route": "/form",
                "locators": [{"name": "Speed", "locator": frame + "getByLabel('Speed')"}],
                "states": [{"key": "tab: History", "kind": "tab", "status": "unvisited"}],
            }
            ingest.ingest(con, {"run_id": "r1", "build": "1.0", "env": {"tenant": "Tenant A"}, "pages": [page]})
        finally:
            con.close()
        plan = run_folder.plan(self.run_dir)
        plan.write_text(json.dumps({**json.loads(plan.read_text()), "may_change": ["create one zone qa-sdet-1"]}))
        code, out, err = self.dispatch("/form", "--mode", "explore")
        self.assertEqual(code, 0, err)
        text = Path(out["brief"]).read_text()
        rid = json.loads((self.home / ".active").read_text())["run_id"]
        self.assertEqual(
            vars(brief_format.head(text)),
            vars(
                brief_format.BriefHead(
                    route="/form",
                    target="https://qa.example.com/form",
                    out=str(self.run_dir),
                    slug=out["slug"],
                    run_id=rid,
                    refs=str(briefs.REFS),
                    mode="explore",
                    faults="no",
                    cases=["TC-2"],  # the plan's one case on /form
                    tenant="Tenant A",
                )
            ),
        )
        self.assertEqual(brief_format.may_change(text), ["create one zone qa-sdet-1"])
        self.assertEqual(brief_format.frames(text), [frame])
        self.assertEqual(brief_format.open_sections(text), list(brief_format.OPEN_SECTIONS))

    def seed_list_and_detail(self):
        from qa_sdet import ingest

        con = core.connect()
        try:
            ingest.ingest(
                con,
                {
                    "run_id": "r",
                    "build": "1",
                    "target": "/incidents",
                    "pages": [
                        {"route": "/incidents", "transitions": [{"to": "/incidents/4521", "trigger": "row click"}]},
                        {
                            "route": "/incidents/4521",
                            "facts": [{"kind": "rule", "text": "Detail page shows the severity badge"}],
                        },
                    ],
                },
            )
        finally:
            con.close()

    def test_open_record_gets_its_own_slug_and_the_detail_pages_card(self):
        self.seed_list_and_detail()
        lst = self.dispatch("/incidents")[1]
        rec = self.dispatch("/incidents", "--open-record")[1]
        self.assertEqual((lst["slug"], rec["slug"]), ("incidents", "incidents-id"))  # the list page's brief stays
        self.assertEqual(rec["target"], "https://qa.example.com/incidents")  # it starts on the list page
        brief = Path(rec["brief"]).read_text()
        self.assertIn("route: /incidents/:id", brief)
        self.assertIn("open a record", brief)
        self.assertNotIn("probe map", brief)  # a ticket run maps nothing
        self.assertNotIn("one you created", brief)  # creating a record needs a MAY CHANGE line like any change
        self.assertIn("Detail page shows the severity badge", brief)  # the detail page's card
        self.assertIn("route: /incidents\n", Path(lst["brief"]).read_text())
        self.assertEqual(self.dispatch("/incidents", "--open-record")[1]["slug"], "incidents-id")  # --resume: same file
        m = json.loads((self.home / ".active").read_text())
        self.assertEqual(m["slug"], "incidents-id")
        (self.home / ".active").unlink()
        explore = Path(self.dispatch("/incidents", "--open-record", "--mode", "explore")[1]["brief"]).read_text()
        self.assertIn("run `qa-mem probe map` once on it", explore)  # page-start mapped the list page, not this one

    def test_open_record_without_a_known_detail_page_still_has_a_slug_of_its_own(self):
        self.assertEqual(self.dispatch("/incidents")[1]["slug"], "incidents")
        rec = self.dispatch("/incidents", "--open-record")[1]
        self.assertEqual(rec["slug"], "incidents-record")
        self.assertEqual(self.dispatch("/incidents", "--open-record")[1]["slug"], "incidents-record")
        self.assertEqual(self.dispatch("/incidents")[1]["slug"], "incidents")

    def seed_two_detail_pages(self):
        from qa_sdet import ingest

        con = core.connect()
        try:
            ingest.ingest(
                con,
                {
                    "run_id": "r",
                    "build": "1",
                    "target": "/incidents",
                    "pages": [
                        {
                            "route": "/incidents",
                            "transitions": [
                                {"to": "/incidents/4521", "trigger": "row click"},
                                {"to": "/incidents/archive/77", "trigger": "archive row"},
                            ],
                        },
                        {
                            "route": "/incidents/4521",
                            "transitions": [{"to": "/incidents/4521/history", "trigger": "History tab"}],
                        },
                        {
                            "route": "/incidents/4521/history",
                            "facts": [{"kind": "rule", "text": "History lists every edit"}],
                        },
                        {
                            "route": "/incidents/archive/77",
                            "facts": [{"kind": "rule", "text": "Archived records are read-only"}],
                        },
                    ],
                },
            )
        finally:
            con.close()

    def test_target_route_makes_open_record_exact(self):
        self.seed_two_detail_pages()
        deep = self.dispatch("/incidents", "--open-record", "--target-route", "/incidents/:id/history")[1]
        old = self.dispatch("/incidents", "--open-record", "--target-route", "/incidents/archive/:id")[1]
        self.assertEqual((deep["slug"], old["slug"]), ("incidents-id-history", "incidents-archive-id"))
        self.assertEqual(deep["target"], "https://qa.example.com/incidents")  # it still starts on the list page
        brief = Path(deep["brief"]).read_text()
        self.assertIn("route: /incidents/:id/history", brief)
        self.assertIn("History lists every edit", brief)  # the target's card
        self.assertIn("open it from /incidents: row click, then History tab", brief)
        self.assertIn("Archived records are read-only", Path(old["brief"]).read_text())
        self.assertIn("route: /incidents/archive/:id", Path(old["brief"]).read_text())
        self.assertEqual(
            self.dispatch("/incidents", "--open-record", "--target-route", "/incidents/:id/history")[1]["slug"],
            "incidents-id-history",
        )  # --resume: same files

    def mount(self, shell, module):
        con = core.connect()
        try:
            with con:
                con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        shell,
                        "route",
                        "M",
                        f"module m1 at {module}",
                        "c.json:1",
                        "/repo",
                        "frontend",
                        core.now(),
                        "c.json",
                    ),
                )
        finally:
            con.close()

    def test_a_shell_alias_keeps_the_query_and_reaches_an_open_record_list_page(self):
        """Found by audit: the shell alias dropped `?query`, and --open-record skipped it, opening the module path."""
        self.mount("/reports/daily", "/m/daily")
        out = self.dispatch("/m/daily?day=3")[1]
        self.assertEqual(out["target"], "https://qa.example.com/reports/daily?day=3")
        (self.home / ".active").unlink()
        self.mount("/incidents", "/m/incidents")
        rec = self.dispatch("/m/incidents", "--open-record", "--target-route", "/incidents/:id")[1]
        self.assertEqual(rec["target"], "https://qa.example.com/incidents")

    def test_a_bare_record_id_route_needs_open_record(self):  # /:id is no page a browser can open
        code, _, err = self.dispatch("/incidents/:id")
        self.assertEqual(code, 2)
        self.assertIn("--open-record", err)

    def test_open_record_finds_a_deeper_detail_page(self):  # found by audit: LIKE '%/:id' missed /:id/history
        from qa_sdet import ingest

        con = core.connect()
        try:
            doc = {
                "run_id": "r",
                "build": "1",
                "target": "/incidents",
                "pages": [
                    {"route": "/incidents", "transitions": [{"to": "/incidents/4521/history", "trigger": "row click"}]}
                ],
            }
            ingest.ingest(con, doc)
        finally:
            con.close()
        rec = self.dispatch("/incidents", "--open-record")[1]
        self.assertEqual(rec["slug"], "incidents-id-history")

    def test_target_route_needs_open_record_and_a_path(self):
        self.assertEqual(self.dispatch("/incidents", "--target-route", "/incidents/:id")[0], 2)
        code, _, err = self.dispatch("/incidents", "--open-record", "--target-route", "https://evil.example.com/x")
        self.assertEqual(code, 2)
        self.assertIn("--target-route", err)

    def test_a_second_live_run_is_refused_and_a_re_dispatch_or_a_stale_marker_is_not(self):
        """Found by the perf plan: dispatch rewrote the run marker of another live run, whose explorer then ran under
        this run's marker. It refuses, naming the live run; the same run folder (a crashed explorer dispatched again)
        and a marker past the guard's 8 hours are fine."""
        from qa_sdet import ops

        other = self.rundir("PROJ-9", plan={"kind": "ticket", "tickets": [], "cases": []})
        for named, live in (
            (str(other), lambda: ops.marker_start(self.proj, run_dir=other, slug="zones")),
            ("qa-mem marker start", lambda: ops.marker_start(self.proj)),  # a crawl
        ):
            live()
            before = (self.home / ".active").read_text()
            code, _, err = self.dispatch("/list?a=1")
            self.assertEqual(code, 2)
            self.assertIn("another run is live", err)
            self.assertIn(named, err)
            self.assertIn(f"qa-mem marker stop '{self.proj}'", err)
            self.assertEqual((self.home / ".active").read_text(), before)  # its marker stays
            self.assertFalse(run_folder.brief(self.run_dir, "list").exists())
        ops.marker_start(
            self.proj, t=0, run_dir=other, slug="zones"
        )  # started 8 hours ago or more: the guard ignores it
        self.assertEqual(self.dispatch("/list?a=1")[0], 0)
        self.assertEqual(self.dispatch("/list?a=2")[0], 0)  # its own run: the marker names this folder

    def test_a_closed_run_never_torn_down_is_named_with_its_teardown(self):
        """Found in a user's digest: a run closed by finish but never torn down kept its marker, and dispatch's
        refusal read as if an explorer still worked, naming only `marker stop` (which skips its report)."""
        from qa_sdet import ops

        other = self.rundir("PROJ-9", plan={"kind": "ticket", "tickets": [], "cases": []})
        ops.marker_start(self.proj, run_dir=other, slug="zones", run_id="r1")
        run_folder.run_file(other, "zones").write_text(json.dumps({"run_id": "r1", "status": "INCOMPLETE"}))
        err = self.dispatch("/list?a=1")[2]
        self.assertNotIn("teardown '", err)  # still open: today's refusal
        for status in ("COMPLETED", "BLOCKED"):
            run_folder.run_file(other, "zones").write_text(json.dumps({"run_id": "r1", "status": status}))
            code, _, err = self.dispatch("/list?a=1")
            self.assertEqual(code, 2)
            self.assertIn("is closed but was never torn down", err)
            self.assertIn(f"qa-mem teardown '{self.proj}' '{other}' 'zones'", err)

    def test_a_batch_that_never_ended_has_its_approvals_asked_again(self):
        """Found by the audit: approvals went back to pending only where a batch of pages ends (ADR 0007), so a session
        that stopped mid-batch left them decided, and the next day's --resume passed the gate with them. A marker that
        expired, or a batch `teardown --no-index` left open longer ago than a marker lives, is such a batch: dispatch
        ends it and refuses once, and runs when the user has decided again."""
        from qa_sdet import ops, runstate, workspace

        plan_of = lambda d: json.loads(run_folder.plan(d).read_text())
        decided = {"reviewed": True, "items": []}
        decide = lambda: run_folder.plan(self.run_dir).write_text(
            json.dumps({**plan_of(self.run_dir), "approvals": decided})
        )
        old = time.time() - workspace.MARKER_HOURS * 3600 - 60
        # the session stopped with its explorer: this folder's marker expired
        ops.marker_start(self.proj, t=old, run_dir=self.run_dir, slug="list")
        code, _, err = self.dispatch("/list?a=1")
        self.assertEqual(code, 2)
        self.assertIn("never reached its end", err)
        self.assertFalse(plan_of(self.run_dir)["approvals"]["reviewed"])
        self.assertFalse((self.home / ".active").exists())  # ended, as `qa-mem marker stop` ends one
        code, _, err = self.dispatch("/list?a=1")
        self.assertEqual(code, 2)  # still pending: the gate's own refusal from here on
        self.assertNotIn("never reached its end", err)
        decide()
        self.assertEqual(self.dispatch("/list?a=1")[0], 0)
        # it stopped between two pages: teardown --no-index left the batch open
        ops.marker_stop(self.proj)
        run_folder.next_action(self.run_dir).write_text(json.dumps({"batch_open": True, "at": old}))
        code, _, err = self.dispatch("/list?a=2")
        self.assertEqual(code, 2)
        self.assertIn("never reached its end", err)
        self.assertFalse(plan_of(self.run_dir)["approvals"]["reviewed"])
        self.assertFalse(json.loads(run_folder.next_action(self.run_dir).read_text())["batch_open"])
        decide()
        self.assertEqual(self.dispatch("/list?a=2")[0], 0)
        # a batch left open a minute ago is this session's: its approvals stand
        ops.marker_stop(self.proj)
        run_folder.next_action(self.run_dir).write_text(json.dumps({"batch_open": True, "at": time.time() - 60}))
        self.assertEqual(self.dispatch("/list?a=1")[0], 0)
        self.assertTrue(plan_of(self.run_dir)["approvals"]["reviewed"])
        self.assertTrue(runstate.batch_active(self.run_dir))
        # another folder's batch is ended too, before this dispatch takes its marker over; this folder's run goes on
        other = self.rundir("PROJ-9", plan={"kind": "ticket", "tickets": [], "cases": [], "approvals": decided})
        ops.marker_stop(self.proj)
        ops.marker_start(self.proj, t=old, run_dir=other, slug="zones")
        self.assertEqual(self.dispatch("/list?a=1")[0], 0)
        self.assertFalse(plan_of(other)["approvals"]["reviewed"])
        self.assertTrue(plan_of(self.run_dir)["approvals"]["reviewed"])
        # a precheck asks for no approval: it is never refused for them, and they are pending when it is done
        ops.marker_start(self.proj, t=old, run_dir=self.run_dir, slug="list")
        self.assertNotIn("never reached its end", self.dispatch("/list?a=1", "--mode", "precheck")[2])
        self.assertFalse(plan_of(self.run_dir)["approvals"]["reviewed"])

    def test_refusals(self):
        self.assertEqual(cli("dispatch", str(self.proj), "--route", "/x")[0], 2)  # not a run folder
        code, _, err = self.dispatch("https://evil.example.com/x")
        self.assertEqual(code, 2)
        self.assertIn("allowedHosts", err)
        run_folder.plan(self.run_dir).unlink()
        self.assertEqual(self.dispatch("/list?a=1")[0], 2)


class DispatchGate(Base):
    """ADR 0013: a ticket run's dispatch refuses a plan with an AC no case covers, an affected location with no case on
    its route and no exclusion_reason, or a route the consumer finder reached that the plan doesn't account for, and
    names each gap. A complete plan dispatches as before; an analysis is never gated."""

    WALK = {"routes": [{"route": "/form", "component": "FormPage", "file": "src/routes.jsx", "chain": []}]}

    def setUp(self):
        super().setUp()
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com", allowedHosts=["qa.example.com"])
        from support import PLAN

        self.plan = json.loads(json.dumps(PLAN))  # every AC has a case
        self.run_dir = self.rundir("2026-11-25-PROJ-1+PROJ-2", plan=self.plan)

    def write(self, plan, walk=None):
        run_folder.plan(self.run_dir).write_text(json.dumps(plan))
        if walk is not None:
            run_folder.consumers(self.run_dir).write_text(json.dumps(walk))

    def dispatch(self, route="/form", *extra):
        return cli("dispatch", str(self.run_dir), "--route", route, *extra)

    def refused(self, *extra):
        """The refusal's stderr, after checking it started nothing: no brief, no run marker."""
        code, out, err = self.dispatch("/form", *extra)
        self.assertEqual((code, out), (2, ""), err)
        self.assertIn("plan.json is not reconciled", err)
        self.assertEqual(list(run_folder.data(self.run_dir).glob("brief-*.md")), [])
        self.assertFalse((self.home / ".active").exists())
        return err

    def test_an_explore_batchs_write_approval_reaches_its_own_page_only(self):
        """Found by audit: a batch's flat may_change reached every page, so an unapproved write on page 2 was never
        flagged (signals.run_changes reads the brief's MAY CHANGE). An item scoped by `routes` reaches its page alone."""
        item = {"id": "APR-1", "kind": "data_change", "summary": "Rename zone qa-sdet-1", "target": "zone qa-sdet-1",
                "cases": [], "routes": ["/a"], "parameters": {}, "status": "approved"}  # fmt: skip
        plan = {"kind": "explore", "title": "/a, /b", "tickets": [], "cases": [], "questions": [],
                "approvals": {"reviewed": True, "items": [item]}}  # fmt: skip
        self.write(plan)
        code, out, err = self.dispatch("/a")
        self.assertEqual(code, 0, err)
        self.assertEqual(brief_format.may_change(Path(json.loads(out)["brief"]).read_text()), [
            "Rename zone qa-sdet-1 (target: zone qa-sdet-1)"])  # fmt: skip
        (self.home / ".active").unlink()
        code, out, err = self.dispatch("/b")
        self.assertEqual(code, 0, err)
        self.assertEqual(brief_format.may_change(Path(json.loads(out)["brief"]).read_text()), [])

    def test_an_explorations_other_pages_run_as_spot_checks_unless_told(self):
        """ADR 0021: a page an exploration only spot-checks must not be explored whole and stamped as visited. Found by
        the 2026-12-06 review: dispatch ran every route of an explore plan in explore mode unless told, so a spot-check
        dispatched without --mode explored the secondary page. The plan's `targets` decide; --mode still wins."""
        case = {"id": "TC-1", "route": "/b", "steps": ["Open"], "expected": "x", "priority": "P1"}
        plan = {"kind": "explore", "title": "/a", "tickets": [], "cases": [case], "questions": [], "targets": ["/a"],
                "approvals": {"reviewed": True, "items": []}}  # fmt: skip
        self.write(plan)

        def mode(route, *extra):
            (self.home / ".active").unlink(missing_ok=True)
            code, out, err = self.dispatch(route, *extra)
            self.assertEqual(code, 0, err)
            return brief_format.head(Path(json.loads(out)["brief"]).read_text()).mode

        self.assertEqual((mode("/a"), mode("/a?tab=1"), mode("/b")), ("explore", "explore", "spot-check"))
        self.assertEqual(mode("/b", "--mode", "explore"), "explore")
        (self.home / ".active").unlink(missing_ok=True)
        code, out, err = self.dispatch("/c")  # no target, no case: nothing to spot-check
        self.assertEqual(code, 2, out)
        self.assertIn("/c runs as a spot-check (it is not a target of this exploration: /a)", err)
        self.assertEqual(self.dispatch("/a", "--mode", "spot-check")[0], 2)  # a spot-check runs its cases alone
        self.write({k: v for k, v in plan.items() if k != "targets"})  # an older plan: every route explored
        self.assertEqual(mode("/b"), "explore")

    def test_a_spot_check_with_every_case_judged_is_refused(self):
        """Found by audit: a spot-check dispatched again after its cases all passed started an explorer with no case to
        run; it is refused, and --cases or --all runs them again."""
        case = {"id": "TC-1", "route": "/b", "steps": ["Open"], "expected": "x", "priority": "P1"}
        self.write({"kind": "explore", "tickets": [], "cases": [case], "questions": [], "targets": ["/a"],
                    "approvals": {"reviewed": True, "items": []}})  # fmt: skip
        code, out, err = self.dispatch("/b")
        self.assertEqual(code, 0, err)
        rid = run_folder.brief_fields(self.run_dir, json.loads(out)["slug"]).run_id
        done = {"run_id": rid, "target": "/b", "build": "1", "status": "COMPLETED", "stop_reason": "cases run",
                "cases": [{"id": "TC-1", "status": "PASS", "actual": "seen"}]}  # fmt: skip
        run_folder.run_file(self.run_dir, json.loads(out)["slug"]).write_text(json.dumps(done))
        (self.home / ".active").unlink()
        code, out, err = self.dispatch("/b")
        self.assertEqual(code, 2, out)
        self.assertIn("every plan case on /b already has a result (TC-1)", err)
        self.assertFalse((self.home / ".active").exists())  # refused before anything is written
        code, out, err = self.dispatch("/b", "--all")
        self.assertEqual((code, code == 0 and json.loads(out)["case_count"]), (0, 1), err)

    def test_a_secondary_detail_page_opened_from_a_target_list_page_is_a_spot_check(self):
        """Found by audit: an --open-record dispatch was matched on the list page it starts on, a target, so the
        secondary detail page it tests was explored whole."""
        case = {"id": "TC-1", "route": "/incidents/:id", "steps": ["Open"], "expected": "x", "priority": "P1"}
        self.write({"kind": "explore", "tickets": [], "cases": [case], "questions": [], "targets": ["/incidents"],
                    "approvals": {"reviewed": True, "items": []}})  # fmt: skip
        code, out, err = self.dispatch("/incidents", "--open-record", "--target-route", "/incidents/:id")
        self.assertEqual((code, code == 0 and json.loads(out)["mode"]), (0, "spot-check"), err)

    def test_a_target_named_by_its_module_route_matches_its_shell_route(self):
        """Found by audit: a target written as the module route was refused when dispatched at its shell route."""
        case = {"id": "TC-1", "route": "/maps", "steps": ["Open"], "expected": "x", "priority": "P1"}
        self.write({"kind": "explore", "tickets": [], "cases": [case], "questions": [], "targets": ["/m/zones"],
                    "approvals": {"reviewed": True, "items": []}})  # fmt: skip
        Dispatch.mount(self, "/zones", "/m/zones")
        code, out, err = self.dispatch("/zones")
        self.assertEqual((code, code == 0 and json.loads(out)["mode"]), (0, "explore"), err)

    def test_a_pages_approval_reaches_it_spelled_as_a_url_or_a_route(self):
        """Found by audit: with a qaBaseUrl path, an item for /a missed a dispatch of its URL, so the page was neither
        refused nor told MAY CHANGE."""
        self.config(app="x", browser="chrome", qaBaseUrl="https://qa.example.com/app", allowedHosts=["qa.example.com"])
        item = {"id": "APR-1", "kind": "data_change", "summary": "Rename zone qa-sdet-1", "target": "zone qa-sdet-1",
                "cases": [], "routes": ["/a"], "parameters": {}, "status": "pending"}  # fmt: skip
        plan = {"kind": "explore", "tickets": [], "cases": [], "questions": [], "targets": ["/a"],
                "approvals": {"reviewed": True, "items": [item]}}  # fmt: skip
        self.write(plan)
        self.assertEqual(self.dispatch("https://qa.example.com/app/a")[0], 2)
        item["status"] = "approved"
        self.write(plan)
        code, out, err = self.dispatch("https://qa.example.com/app/a")
        self.assertEqual(code, 0, err)
        (self.home / ".active").unlink()
        self.assertEqual(self.dispatch("https://qa.example.com/app/a?page=2")[0], 0)  # one route's item: any query
        item["routes"] = ["/a?page=1"]  # a query-routed page's item: that page alone (found by audit)
        item["status"] = "pending"
        self.write(plan)
        (self.home / ".active").unlink()
        self.assertEqual(self.dispatch("/a?page=2")[0], 0)  # not its page: not refused
        (self.home / ".active").unlink()
        self.assertEqual(self.dispatch("/a?page=1")[0], 2)
        item["status"] = "approved"
        self.write(plan)
        out = json.dumps(json.loads(self.dispatch("/a?page=1")[1]))
        self.assertEqual(brief_format.may_change(Path(json.loads(out)["brief"]).read_text()), [
            "Rename zone qa-sdet-1 (target: zone qa-sdet-1)"])  # fmt: skip

    def test_an_ac_with_no_case_is_refused_and_named(self):
        self.write({**self.plan, "cases": [c for c in self.plan["cases"] if c["id"] != "TC-2"]})
        err = self.refused()
        self.assertIn("PROJ-1 AC-2 (Rejects 131) has no case", err)
        self.assertNotIn("PROJ-2 AC-1", err)

    def test_an_affected_location_with_no_case_on_its_route_and_no_exclusion_is_refused_and_named(self):
        cases = [{**c, "impact_ids": ["IMP-2"]} if c["id"] == "TC-3" else c for c in self.plan["cases"]]
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": []},  # no case, no reason
            {"id": "IMP-2", "area": "Reports", "route": "/reports", "covering_cases": ["TC-3"]},  # TC-3 runs on /list
            {"id": "IMP-3", "area": "Export", "covering_cases": [], "exclusion_reason": "no browser reaches it"},
        ]
        self.write({**self.plan, "cases": cases, "impact_map": impact})
        err = self.refused()
        self.assertIn("- IMP-1 (Speed form, /form) has no case on its route and no exclusion_reason", err)
        self.assertIn("- IMP-2 (Reports, /reports) has no case on its route and no exclusion_reason", err)
        self.assertNotIn("IMP-3", err)
        impact[0]["exclusion_reason"] = "the ticket's own page: AC-1's cases check it"
        impact[1]["exclusion_reason"] = "read-only totals, checked by the nightly suite"
        self.write({**self.plan, "cases": cases, "impact_map": impact})
        self.assertEqual(self.dispatch()[0], 0)

    def test_a_covering_case_the_plan_lacks_covers_nothing(self):  # #20, behaviour change 1
        cases = [{**c, "impact_ids": ["IMP-1"]} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-9"]}]
        self.write({**self.plan, "cases": cases, "impact_map": impact}, self.WALK)
        err = self.refused()
        self.assertIn("- IMP-1 (Speed form, /form) has no case on its route and no exclusion_reason", err)
        impact[0]["covering_cases"] = ["TC-1", "TC-9"]
        self.write({**self.plan, "cases": cases, "impact_map": impact}, self.WALK)
        self.assertEqual(self.dispatch()[0], 0)  # TC-1 covers it; TC-9 still adds nothing

    def test_an_unreadable_saved_walk_is_refused_until_the_finder_runs_again(self):  # #20, behaviour change 2
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]}]
        cases = [{**c, "impact_ids": ["IMP-1"]} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        self.write({**self.plan, "cases": cases, "impact_map": impact})
        run_folder.consumers(self.run_dir).write_text('{"routes": [{"route": "/billing"')  # cut short
        err = self.refused()
        self.assertEqual(
            err.split("then dispatch again:\n", 1)[1].splitlines(),
            [
                "- the consumer finder's saved walk (.data/consumers.json) could not be read: run qa-mem consumers "
                "again with --save <run folder>"
            ],
        )
        self.write({**self.plan, "cases": cases, "impact_map": impact}, self.WALK)  # the finder saved it again
        self.assertEqual(self.dispatch()[0], 0)

    def test_a_finder_route_neither_affected_nor_ruled_out_is_refused_and_named(self):
        walk = {
            "routes": [
                {"route": "/form", "component": "FormPage"},  # TC-1's page and an affected location
                {"route": "/billing", "component": "BillingPage"},
                {"route": "/reports/", "component": "ReportsPage"},
            ]
        }
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]}]
        cases = [{**c, "impact_ids": ["IMP-1"]} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        plan = {**self.plan, "cases": cases, "impact_map": impact}
        self.write(plan, walk)
        err = self.refused()
        self.assertIn("- the consumer finder reached /billing (BillingPage), which is neither an affected", err)
        self.assertIn("- the consumer finder reached /reports (ReportsPage)", err)
        self.assertNotIn("/form (FormPage)", err)
        ruled = [{"route": "/billing", "reason": "shares only the Button primitive"}]
        self.write({**plan, "source_analysis": {"ruled_out": ruled}})
        err = self.refused()
        self.assertNotIn("/billing", err.split("then dispatch again:", 1)[1])
        self.assertIn("/reports (ReportsPage)", err)
        ruled.append({"route": "/reports", "reason": "imports the layout wrapper, not the label"})
        self.write({**plan, "source_analysis": {"ruled_out": ruled}})
        self.assertEqual(self.dispatch()[0], 0)

    def test_an_analysis_is_never_gated_nor_an_explore_run(self):
        impact = [{"id": "IMP-1", "area": "Reports", "route": "/reports", "covering_cases": []}]
        walk = {"routes": [{"route": "/billing", "component": "BillingPage"}]}
        analysis = {**self.plan, "kind": "analysis", "cases": [], "impact_map": impact}
        self.write(analysis, walk)
        code, _, err = self.dispatch()  # a ticket run of it: refused as before, for having no cases yet
        self.assertEqual(code, 2)
        self.assertIn("kind 'analysis'", err)
        self.assertNotIn("not reconciled", err)
        self.assertEqual(self.dispatch("/form", "--mode", "explore")[0], 0)  # a bug hunt on its page runs
        cli("marker", "stop", str(self.proj))
        self.write({**self.plan, "cases": [], "impact_map": impact})  # a plan with every gap, explored: no cases run
        self.assertEqual(self.dispatch("/form", "--mode", "explore")[0], 0)

    def test_a_plan_made_before_the_finder_is_gated_on_its_acs_and_impact_entries_only(self):
        impact = [{"id": "IMP-1", "area": "Reports", "route": "/reports", "covering_cases": []}]
        cases = [c for c in self.plan["cases"] if c["id"] != "TC-2"]
        self.write({**self.plan, "cases": cases, "impact_map": impact})  # no .data/consumers.json
        gaps = self.refused().split("then dispatch again:\n", 1)[1].splitlines()
        self.assertEqual(
            gaps,
            [
                "- PROJ-1 AC-2 (Rejects 131) has no case",
                "- IMP-1 (Reports, /reports) has no case on its route and no exclusion_reason",
                "no saved consumer finder output (.data/consumers.json): its routes are not checked here, and REPORT.md "
                "lists the missing output as a discovery gap",
            ],
        )
        impact[0]["exclusion_reason"] = "read-only totals"
        self.write({**self.plan, "impact_map": impact})
        code, out, err = self.dispatch()
        self.assertEqual((code, err), (0, ""))  # a complete plan dispatches as today, its missing finder output a gap
        self.assertEqual(json.loads(out)["case_count"], 2)

    def approvals(self, *items, reviewed=True, **plan):
        self.write({**self.plan, **plan, "approvals": {"reviewed": reviewed, "items": list(items)}})

    def item(self, **kw):
        return {"id": "APR-1", "kind": "data_change", "summary": "Save speed 130", "target": "form record qa-sdet-1",
                "cases": ["TC-1"], "parameters": {"cleanup": "set it back"}, "status": "approved"} | kw  # fmt: skip

    def test_an_approval_reaches_only_the_briefs_of_its_cases(self):  # #64, behaviour change 1
        """Found by the fact check: TC-2's approval, which TC-2's own dispatch refuses (no target, window TBD), reached
        TC-1's brief as a MAY CHANGE line. The gate and the brief now read one answer for the given cases."""
        self.approvals(self.item(summary="Delete device", target="", parameters={"window": "TBD"}, cases=["TC-2"]))
        code, out, err = self.dispatch("/form", "--cases", "TC-1")
        self.assertEqual((code, err), (0, ""))
        said = Path(json.loads(out)["brief"]).read_text()
        self.assertNotIn("Delete device", said)
        self.assertIn("\nMAY CHANGE: nothing (", said)
        ops.marker_stop(self.proj)  # a page between two of one batch: its approvals stand
        run_folder.brief(self.run_dir, "form").unlink()
        self.assertIn("APR-1 (Delete device) is approved with no `target`", self.refused("--cases", "TC-2"))

    def test_a_write_another_cases_approval_covers_is_unapproved_on_this_page(self):  # #64, behaviour change 2
        """The close holds a run's `changes` against the MAY CHANGE lines its own brief gave: TC-2's approval, out of
        TC-1's brief, approves nothing TC-1's run did."""
        from qa_sdet import signals

        self.approvals(self.item(summary="Delete device D-2", target="device D-2", cases=["TC-2"]))
        self.assertEqual(self.dispatch("/form", "--cases", "TC-1")[0], 0)
        said = signals.run_changes(self.run_dir, "run-form.json", {"changes": ["Delete device D-2"]})
        self.assertEqual((said["allowed"], said["unapproved_said"]), ([], ["Delete device D-2"]))
        self.assertTrue(said["unapproved"])

    def test_a_dispatch_names_the_plan_lints_warnings_for_its_cases_and_still_runs(self):
        """2026-12-07: the gate passed a reconciled plan whose case changed data no approval named and branched on what
        the page showed, and its run ended BLOCKED. Dispatch names them in `warnings` (never a refusal), for its given
        cases only; a dispatch with nothing to name prints the keys it always did."""
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]}]
        steps = ["Open form", "If the limit shows, type 130 | save"]
        cases = [c | {"impact_ids": ["IMP-1"], "steps": steps} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        self.write({**self.plan, "cases": cases, "impact_map": impact}, self.WALK)
        code, out, err = self.dispatch("/form", "--cases", "TC-1")
        self.assertEqual((code, err), (0, ""))
        warnings = json.loads(out)["warnings"]
        self.assertTrue(any(w.startswith("TC-1's steps change data (save)") for w in warnings), warnings)
        self.assertTrue(any(w.startswith("TC-1 has a conditional step") for w in warnings), warnings)
        self.assertFalse([w for w in warnings if "TC-2" in w or "dispatch refuses" in w], warnings)
        code, out, err = self.dispatch("/form", "--cases", "TC-2")  # Type 131: nothing to name
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("warnings", json.loads(out))

    def test_dispatch_warns_on_unbacked_stop_conditions_in_focus(self):
        """Item C (optional): dispatch warns (never refuses) when --focus adds stop conditions no qa-rules.md line
        backs; a plain charter or a rule-backed stop condition emits no focus warning."""
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]}]
        cases = [{**c, "impact_ids": ["IMP-1"]} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        self.write({**self.plan, "cases": cases, "impact_map": impact}, self.WALK)
        (self.proj / "qa-rules.md").write_text(
            "- Never send email notifications.\n- Stop if production banner shows.\n"
        )

        # Unbacked stop condition and unprovable 'rule out' -> warning-only, still dispatches
        code, out, err = self.dispatch(
            "/form",
            "--cases",
            "TC-2",
            "--focus",
            "Delete saved task; stop if any ambiguity, in-flight effect or missing preparation; rule out in-flight activity",
        )
        self.assertEqual((code, err), (0, ""))
        warns = json.loads(out).get("warnings", [])
        self.assertTrue(any("--focus adds a stop condition" in w and "ambiguity" in w for w in warns), warns)
        self.assertTrue(any("--focus adds a stop condition" in w and "rule out" in w for w in warns), warns)
        ops.marker_stop(self.proj)

        # Plain charter or rule-backed stop condition -> no --focus warning
        code, out, err = self.dispatch("/form", "--cases", "TC-2", "--focus", "date fields and save validation")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("warnings", json.loads(out))
        ops.marker_stop(self.proj)

        code, out, err = self.dispatch("/form", "--cases", "TC-2", "--focus", "Stop if production banner shows")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("warnings", json.loads(out))

    def test_a_complete_plan_dispatches_as_before(self):
        impact = [{"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": ["TC-1"]}]
        cases = [{**c, "impact_ids": ["IMP-1"]} if c["id"] == "TC-1" else c for c in self.plan["cases"]]
        self.write({**self.plan, "cases": cases, "impact_map": impact}, self.WALK)
        code, out, err = self.dispatch()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual({k: v for k, v in json.loads(out).items() if k in ("slug", "mode", "case_count", "held")},
                         {"slug": "form", "mode": "ticket", "case_count": 2, "held": 0})  # fmt: skip
        self.assertTrue(run_folder.brief(self.run_dir, "form").is_file())


if __name__ == "__main__":
    unittest.main()


class BriefLines(Base):
    """brief.lines: one explorer's brief from its job alone, with nothing written (dispatch writes it)."""

    def brief(self, run, plan, case):
        con = core.connect()
        try:
            job = briefs.Job(
                con=con,
                cfg={"qaBaseUrl": "https://qa.example.com"},
                plan={**plan, "cases": [case]},
                run=run,
                order=briefs.Order(focus="the save button"),
                mode="ticket",
                page="/form",
                routes=("/form",),
                target="https://qa.example.com/form",
                slug="form",
                used=[],
                run_id="ticket-form-1",
                earlier=None,
                done={},
                given=[case],
                held=[],
            )
            return "\n".join(briefs.lines(job))
        finally:
            con.close()

    def test_the_brief_says_the_job_and_writes_nothing(self):
        run = self.home / "tickets" / "PROJ-1-form"
        run.mkdir(parents=True)
        case = {"id": "TC-1", "ticket": "PROJ-1", "ac": "AC-1", "route": "/form", "title": "Saves the form"}
        plan = {"kind": "ticket", "tickets": [{"key": "PROJ-1", "acs": [{"id": "AC-1", "text": "It saves"}]}]}
        text = self.brief(run, plan, case)
        for said in (
            "route: /form",
            "run_id: ticket-form-1",
            "qaBaseUrl: https://qa.example.com",
            "FOCUS: the save button",
            "TC-1",
        ):
            self.assertIn(said, text)
        self.assertEqual(list(run.iterdir()), [])

    def test_impact_focus_holds_the_pages_locations_and_those_a_given_case_covers(self):  # #20, behaviour change 1
        """The impact map decides: a location on this page, or one a given case covers (a no-route entry naming it). A
        case's own impact_ids select nothing: an id the plan lacks, or a case on another page, covers nothing."""
        run = self.home / "tickets" / "PROJ-1-form"
        run.mkdir(parents=True)
        case = {"id": "TC-1", "ticket": "PROJ-1", "route": "/form", "title": "Saves", "impact_ids": ["IMP-2", "IMP-3",
                "IMP-4"]}  # fmt: skip
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "covering_cases": []},  # its page
            {"id": "IMP-2", "area": "Limit rule", "covering_cases": ["TC-1"]},  # no route: TC-1 covers it
            {"id": "IMP-3", "area": "Export", "covering_cases": ["TC-9"]},  # no such case
            {"id": "IMP-4", "area": "Zone list", "route": "/list", "covering_cases": ["TC-1"]},  # TC-1 runs on /form
        ]
        text = self.brief(run, {"kind": "ticket", "impact_map": impact}, case)
        focus = text.split("## Impact focus (route dependencies to watch)\n", 1)[1].split("\n\n")[0].splitlines()
        self.assertEqual([x.split(" ")[1] for x in focus], ["IMP-1", "IMP-2"])

    def test_impact_focus_names_each_affected_locations_component_and_expected(self):
        """references/planning.md, "Impact map": an entry is one affected location; the explorer sees which component
        it is and what a user should see there. An entry without the fields (an older plan) reads as before."""
        run = self.home / "tickets" / "PROJ-1-form"
        run.mkdir(parents=True)
        case = {"id": "TC-1", "ticket": "PROJ-1", "route": "/form", "title": "Label shows", "impact_ids": ["IMP-2"]}
        impact = [
            {"id": "IMP-1", "area": "Speed form", "route": "/form", "dependency_kind": "direct", "risk": "High",
             "relationship": "Reads the agency label", "component": "Pattern label badge",
             "expected": "Badge reads 'Zone pattern'", "context": "role editor; agency North"},
            {"id": "IMP-2", "area": "Zone list", "route": "/form", "dependency_kind": "downstream", "risk": "Low",
             "relationship": "Shows the saved limit"},
        ]  # fmt: skip
        text = self.brief(run, {"kind": "ticket", "impact_map": impact}, case)
        focus = text.split("## Impact focus (route dependencies to watch)\n", 1)[1].splitlines()
        self.assertEqual(
            focus[0],
            "- IMP-1 [direct, High]: Speed form, Pattern label badge — expect: Badge reads 'Zone pattern' — "
            "Reads the agency label",
        )
        self.assertEqual(focus[1], "- IMP-2 [downstream, Low]: Zone list — Shows the saved limit")  # an older entry

    def test_component_profile_renders_matching_route_and_caps_size(self):
        run = self.home / "tickets" / "PROJ-1-form"
        run.mkdir(parents=True)
        case = {"id": "TC-1", "ticket": "PROJ-1", "route": "/form", "title": "Send quick command"}
        plan = {
            "kind": "ticket",
            "source_analysis": {
                "components": [
                    {
                        "component": "QuickCommandDialog",
                        "route": "/form",
                        "mechanics": ["Selection triggers dry-run validation; ineligible devices are omitted"],
                        "preconditions": ["Target device has an active profile"],
                        "compatibility": ["Requires supportsQuickCommands (firmware >= 5.0)"],
                    },
                    {
                        "component": "OtherPageWidget",
                        "route": "/other",
                        "mechanics": ["Must not appear on /form brief"],
                    },
                    {
                        "component": "LegacyOnly",
                        "route": "/form",
                        "observations": "Old plan without structured profile fields",
                    },
                ]
            },
        }
        text = self.brief(run, plan, case)
        self.assertIn(briefs.PROFILE_HEADER, text)
        profile = text.split(briefs.PROFILE_HEADER + "\n", 1)[1]
        self.assertIn("- **QuickCommandDialog:**", profile)
        self.assertIn("How it works: Selection triggers dry-run validation", profile)
        self.assertIn("Preconditions: Target device has an active profile", profile)
        self.assertIn("Compatibility: Requires supportsQuickCommands (firmware >= 5.0)", profile)
        self.assertNotIn("OtherPageWidget", profile)
        self.assertNotIn("LegacyOnly", profile)

        # Size cap holds even with many verbose components
        big = {
            "kind": "ticket",
            "source_analysis": {
                "components": [
                    {
                        "component": f"Comp{i}",
                        "route": "/form",
                        "mechanics": [f"Mechanism {i} " + "detail " * 40],
                        "preconditions": [f"Precondition {i} " + "state " * 40],
                    }
                    for i in range(12)
                ]
            },
        }
        capped = self.brief(run, big, case).split(briefs.PROFILE_HEADER + "\n", 1)[1]
        self.assertLessEqual(len(capped), briefs.PROFILE_CHARS + 50)
        self.assertIn("Comp0", capped)
        self.assertNotIn("Comp11", capped)

    def test_rules_note_states_observable_stops_evidence_limits_and_helper_fallback(self):
        """Item C: RULES_NOTE tells the explorer when to stop an approved action, to record unobservable checks as
        evidence limits, and to use equivalent evidence when a read-only helper command is denied."""
        run = self.proj / "qa-out/tickets/PROJ-1"
        run_folder.data(run).mkdir(parents=True)
        (self.proj / "qa-rules.md").write_text("- Never send emails.\n")
        case = {"id": "TC-1", "route": "/form", "title": "Save form", "steps": ["Save"], "expected": "Saved"}
        text = self.brief(run, {"kind": "ticket", "tickets": [{"key": "PROJ-1"}]}, case)
        for phrase in (
            "a hard ban outranks",
            "saved-record change not due during the run",
            "Stop an approved action ONLY for a hard ban",
            "evidence limits in notes, never a block",
            "equivalent evidence already on hand",
        ):
            self.assertIn(phrase, text, phrase)

    def test_single_ticket_plan_omitting_case_ticket_still_emits_test_data_acs_and_questions(self):
        """Regression test: when a single-ticket plan omits `case.ticket`, the brief falls back to that one ticket's
        key for TEST DATA, Acceptance criteria (`mine` and `rest`), and ticket-tagged questions/decisions."""
        run = self.proj / "qa-out/tickets/PROJ-77"
        run_folder.data(run).mkdir(parents=True)
        case = {"id": "TC-1", "ac": "AC-1", "route": "/form", "title": "Save 130", "steps": ["Open"], "expected": "Ok"}
        plan = {
            "kind": "ticket",
            "tickets": [
                {
                    "key": "PROJ-77",
                    "acs": [
                        {"id": "AC-1", "text": "Saves 130"},
                        {"id": "AC-2", "text": "Rejects 131"},
                    ],
                    "plan": {"test_data": ["Zone qa-sdet-77"]},
                }
            ],
            "cases": [case],
            "questions": [
                {"text": "Q1 [HIGH] Allow zero?", "ticket": "PROJ-77", "assumption": "0 is allowed"},
                {"text": "Q2 [LOW] Trim spaces?", "ticket": "PROJ-77", "status": "resolved", "answer": "Yes"},
            ],
            "approvals": {"reviewed": True, "items": []},
        }
        text = self.brief(run, plan, case)
        self.assertIn("TEST DATA", text)
        self.assertIn("- PROJ-77: Zone qa-sdet-77", text)
        self.assertIn("## Acceptance criteria your cases check\n- PROJ-77 AC-1: Saves 130", text)
        self.assertIn("## Other acceptance criteria of their tickets", text)
        self.assertIn("- PROJ-77 AC-2: Rejects 131", text)
        self.assertIn("- Q1 [HIGH] Allow zero?", text)
        self.assertIn("- Q2 [LOW] Trim spaces? → Yes", text)

        # Control: multi-ticket plan with case omitting `ticket` does NOT guess either ticket
        multi = {
            **plan,
            "tickets": [
                *plan["tickets"],
                {"key": "PROJ-78", "acs": [{"id": "AC-1", "text": "Other"}], "plan": {"test_data": ["Other data"]}},
            ],
        }
        multi_text = self.brief(run, multi, case)
        self.assertNotIn("TEST DATA", multi_text)
        self.assertNotIn("Zone qa-sdet-77", multi_text)
        self.assertNotIn("## Acceptance criteria", multi_text)
        self.assertNotIn("Allow zero?", multi_text)
