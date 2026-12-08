"""Memory readers (qa_sdet.memory, core): search, the user's questions and facts, patterns, the signal baseline, the DB
itself, and what an audit of the 0.4 features found wrong."""

import contextlib
import io
import json
import os
import re
import sqlite3
import time
import unittest
from pathlib import Path
from unittest import mock

from support import DEFAULT_UNTRIED, MemBase, core, run, runfile
from support import cli as qa_mem

from qa_sdet import cards, cli, codemap, gaps, ingest, memory, run_folder


class Search(MemBase):
    """`qa-mem search`."""

    def test_text_capped_and_fts_search(self):
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": "closure schedule " + "x" * 500}]))
        t = self.con.execute("SELECT text FROM facts").fetchone()[0]
        self.assertEqual(len(t), core.MAX_TEXT)
        self.assertIn("closure", memory.search(self.con, "closure"))
        self.assertFalse(memory.search(self.con, "closure").endswith("*"))
        ingest.ingest(self.con, run("2.0", facts=[{"kind": "rule", "text": "other"}]))  # new build stales old facts
        self.assertTrue(memory.search(self.con, "closure").endswith(" *"))

    def test_search_with_broken_fts_syntax_falls_back_to_words(self):
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": "I-5 N closure: lane 2 (a-b) 50% done"}]))
        for q in ["closure AND", "NEAR(closure", "a-b", "I-5", "closure lane"]:
            self.assertIn("closure", memory.search(self.con, q), q)
        self.assertIn("no facts match", memory.search(self.con, "*"))

    def test_operators_in_the_query_are_words(self):
        ingest.ingest(
            self.con,
            run(
                "1.43.0",
                facts=[{"kind": "rule", "text": "speed max 130"}, {"kind": "rule", "text": "closure AND detour shown"}],
            ),
        )
        self.assertNotIn("max 130", memory.search(self.con, "speed -130"))
        self.assertIn("detour", memory.search(self.con, "closure NEAR detour"))
        self.assertIn("max 130", memory.search(self.con, 'speed "130'))

    def test_symbols_in_the_query(self):
        ingest.ingest(
            self.con,
            run(
                facts=[
                    {"kind": "api", "text": "GET /api/zones returns 500 on empty filter"},
                    {"kind": "note", "text": "speed chart loads slowly"},
                ]
            ),
        )
        self.assertIn("returns 500", memory.search(self.con, "/api/zones"))
        self.assertIn("no facts match", memory.search(self.con, "speed-limit"))
        self.assertIn("speed chart", memory.search(self.con, "speed -/api/zones"))


class Retrieval(MemBase):
    """Stemmed search over facts and bugs, a relaxed match when nothing matches all words, and card ranking/focus."""

    def test_word_forms_match_and_bugs_are_searched(self):
        ingest.ingest(
            self.con,
            run(
                facts=[{"kind": "rule", "text": "Corridor dates display in UTC"}],
                bugs=[{"route": "/form", "title": "Zone validation skipped", "symptom": "zones saved unvalidated"}],
            ),
        )
        self.assertIn("Corridor dates", memory.search(self.con, "date"))  # 'date' finds 'dates'
        out = memory.search(self.con, "zone validate")
        self.assertIn("[bug:OPEN]", out)
        self.assertIn("Zone validation skipped", out)
        h = core.bug_hash("/form", "zones saved unvalidated")
        cli.run_cmd(self.con, "bug-status", [h, "FILED", "PROJ-9"])
        self.assertIn("[bug:FILED PROJ-9]", memory.search(self.con, "proj-9"))  # the update reached the index

    def test_no_match_of_all_words_relaxes_to_two_of_them_and_says_so(self):
        ingest.ingest(
            self.con, run(facts=[{"kind": "rule", "text": "Corridor dates display in UTC instead of local time"}])
        )
        out = memory.search(self.con, "date filter timezone UTC")
        self.assertIn("Corridor dates", out)
        self.assertIn("relaxed", out)
        self.assertIn("no facts match", memory.search(self.con, "date filter"))  # two words: no relaxing
        self.assertIn("no facts match", memory.search(self.con, "date filter UTC -corridor"))  # exclusions still hold

    def test_an_old_database_index_is_upgraded_in_place(self):
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": "Corridor dates display in UTC"}]))
        self.con.executescript(
            "DROP TRIGGER facts_ai; DROP TRIGGER facts_ad; DROP TABLE facts_fts; "
            "CREATE VIRTUAL TABLE facts_fts USING fts5(text, content='facts', content_rowid='id'); "
            "INSERT INTO facts_fts(facts_fts) VALUES('rebuild'); DELETE FROM meta WHERE key='fts';"
        )
        self.con.close()
        self.con = core.connect()
        self.assertIn("porter", self.con.execute("SELECT sql FROM sqlite_master WHERE name='facts_fts'").fetchone()[0])
        self.assertIn("Corridor dates", memory.search(self.con, "date"))

    def test_a_precondition_outranks_newer_notes(self):  # what a page needs before it can be judged
        need = "Edit is off for records another system owns: a limit of the record, not a bug"
        ingest.ingest(self.con, run(facts=[{"kind": "precondition", "text": need}]), "2026-01-01T00:00:00Z")
        ingest.ingest(
            self.con,
            run(facts=[{"kind": "note", "text": f"layout note {i} {'x' * i}"} for i in range(20)]),
            "2026-01-02T00:00:00Z",
        )
        self.assertIn(f"- [precondition] {need}", cards.card(self.con, "/form"))

    def test_a_tickets_facts_say_when_and_on_which_build_and_the_newer_comes_first(self):
        """Found live: prep handed a planner two facts that said the opposite of each other with nothing to tell which
        was the newer, and the plan trusted the wrong one. Each fact says its day and build; a page's are together,
        the newest first."""
        tell = lambda text, day, build, route="/form": ingest.ingest(
            self.con,
            {**run(build), "target": route, "pages": [{"route": route, "facts": [{"kind": "note", "text": text}]}]},
            f"2026-11-{day}T10:00:00Z",
        )
        tell("Group North is labelled Mixed", 23, "1.0")
        tell("Signal 12 sits in group North", 24, "1.0", "/signals")
        tell("Group North: Mixed is unchecked", 28, "1.1")
        ctx = memory.ticket_context(self.con, "Group North shows the Mixed label for signal 12")
        self.assertEqual(
            ctx["relevant_facts"],
            [
                "/form [note] #3 Group North: Mixed is unchecked (2026-11-28, build 1.1)",
                "/form [note] #1 Group North is labelled Mixed * (2026-11-23, build 1.0)",
                "/signals [note] #2 Signal 12 sits in group North * (2026-11-24, build 1.0)",
            ],
        )

    def test_a_fact_of_a_page_last_seen_on_an_older_build_is_stale_in_search_and_prep_as_on_its_card(self):
        """A run on another page reports the next build: the page no run saw on it keeps its facts, which its card
        marks `*`; search and the facts prep hands a plan mark them too (found by audit: both showed them current)."""
        tell = lambda route, build, facts: ingest.ingest(
            self.con,
            {**run(build), "target": route, "pages": [{"route": route, "facts": facts}]},
            f"2026-11-{20 + int(build[-1])}T10:00:00Z",
        )
        tell("/signals", "1.0", [{"kind": "rule", "text": "Signal 12 sits in group North"}])
        tell("/pinned", "1.0", [])
        qa_mem("remember", "/pinned", "rule", "Group North is the default group")
        tell("/form", "1.1", [])
        self.assertIn("- [rule] Signal 12 sits in group North *", cards.card(self.con, "/signals"))
        self.assertEqual(memory.search(self.con, "signal north"), "/signals [rule] #1 Signal 12 sits in group North *")
        self.assertIn(
            "/signals [rule] #1 Signal 12 sits in group North * (2026-11-20, build 1.0)",
            memory.ticket_context(self.con, "Signal 12 sits in group North")["relevant_facts"],
        )
        self.assertEqual(  # the user's own fact stays current, as on the card
            memory.search(self.con, "default group"), "/pinned [rule] #2 Group North is the default group"
        )
        tell("/signals", "1.1", [{"kind": "rule", "text": "Signal 12 sits in group North"}])  # seen again on 1.1
        self.assertEqual(memory.search(self.con, "signal north"), "/signals [rule] #1 Signal 12 sits in group North")

    def test_a_page_with_many_code_map_rows_does_not_outrank_the_page_the_facts_name(self):
        """Found live: a ticket's candidate routes were pages whose code map repeats one of its common words in many
        rows (groups, banners); the page it was about, known from facts, came after them. A word of the ticket counts
        once for a page, however many of its rows hold it."""
        for route in ("/groups", "/signals/:id"):
            self.con.execute("INSERT INTO pages(route, name, build) VALUES(?,?,?)", (route, route.strip("/"), "1.0"))
        for i in range(9):  # nine rows, one word of the ticket
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                ("/groups", "locator", f"Group row {i}", "getByTestId('g')", "g.tsx", "web", "ui", "2026-11-01", ""),
            )
        self.con.commit()
        tell = lambda text: ingest.ingest(
            self.con,
            {
                **run("1.0"),
                "target": "/signals/7",
                "pages": [{"route": "/signals/7", "facts": [{"kind": "rule", "text": text}]}],
            },
        )
        tell("The pattern label shows the group of the signal")
        tell("A signal in a Mixed group shows the Mixed pattern label")
        ctx = memory.ticket_context(self.con, "Pattern label for a signal in a Mixed group")
        self.assertEqual([c["route"] for c in ctx["candidate_routes"]], ["/signals/:id", "/groups"])
        self.assertEqual(ctx["candidate_routes"][1]["why"], "code map")

    def test_a_route_the_ticket_names_by_its_url_or_at_a_sentences_end_is_named(self):
        """A ticket names its page as the user opens it: a URL of the QA app, a path that ends a sentence, an SPA hash
        route; each is the page its card resolves (found by audit: none of them counted as named)."""
        for route in ("/zones/:id", "/reports", "/#/alarms"):
            ingest.ingest(self.con, {**run("1.0"), "target": route, "pages": [{"route": route}]})
        named = lambda text: [
            x["route"] for x in memory.ticket_context(self.con, text)["candidate_routes"] if "named" in x["why"]
        ]
        self.assertEqual(named("Speed on /zones/12 rejects -1"), ["/zones/:id"])  # the control
        self.assertEqual(named("Speed on https://qa.example/zones/12/?tab=2, edit, rejects -1"), ["/zones/:id"])
        self.assertEqual(named("Export works. Open /reports."), ["/reports"])
        self.assertEqual(named("Alarms at #/alarms (and https://qa.example/#/alarms)"), ["/#/alarms"])
        self.assertEqual(named("Totals on qa.example/reports and in the docs at https://docs.example/guide"), [])

    def test_rules_outrank_newer_notes_and_a_focus_comes_first(self):
        ingest.ingest(self.con, run(facts=[{"kind": "rule", "text": "date filter uses UTC"}]), "2026-01-01T00:00:00Z")
        ingest.ingest(
            self.con,
            run(facts=[{"kind": "note", "text": f"layout note {i} {'x' * i}"} for i in range(20)]),
            "2026-01-02T00:00:00Z",
        )
        facts = lambda c: c.split("FACTS", 1)[1].split("\n")[1:]
        self.assertTrue(
            any("date filter uses UTC" in x for x in facts(cards.card(self.con, "/form")))
        )  # not evicted by notes
        ingest.ingest(
            self.con,
            run(facts=[{"kind": "rule", "text": f"rule {i} {'y' * i}"} for i in range(20)]),
            "2026-01-03T00:00:00Z",
        )
        self.assertIn("date filter uses UTC", facts(cards.card(self.con, "/form", focus="date filters"))[0])
        code, out, _ = qa_mem("card", "/form", "--focus", "date filters")
        self.assertEqual(code, 0)
        self.assertIn("date filter uses UTC", out)


class Curation(MemBase):
    """Questions answered once stay answered (DECISIONS); the user's own facts (remember, pinned) and clean-up (forget)."""

    def test_an_answered_question_becomes_a_decision_on_the_card(self):
        q = "Is 130 inclusive?"
        ingest.ingest(self.con, {**run(), "questions": [q, "Units?"]}, "2026-01-01T00:00:00Z")
        c = cards.card(self.con, "/form")
        self.assertIn("OPEN QUESTIONS", c)
        self.assertIn(q, c.split("OPEN QUESTIONS")[1])
        ingest.ingest(
            self.con,
            {**run(), "questions": [{"text": q, "status": "resolved", "answer": "Yes, 0..130"}]},
            "2026-01-02T00:00:00Z",
        )
        ingest.ingest(self.con, {**run(), "questions": [q]}, "2026-01-03T00:00:00Z")  # asked again: stays answered
        c = cards.card(self.con, "/form")
        self.assertIn(f"- {q} → Yes, 0..130", c.split("DECISIONS")[1])
        qid = self.con.execute("SELECT id FROM questions WHERE text='Units?'").fetchone()[0]
        self.assertEqual(qa_mem("answer", str(qid), "km/h. Authorization: Bearer abcdefghijklmnopqrst")[0], 0)
        out = qa_mem("questions", "resolved")[1]
        self.assertIn("Units? → km/h", out)
        self.assertNotIn("abcdefghijklmnopqrst", out)
        self.assertEqual(qa_mem("questions", "open")[1].strip(), "no open questions")
        self.assertEqual(qa_mem("answer", "999", "x")[0], 1)

    def test_a_decision_is_shown_as_a_requirement_that_permits_nothing(self):
        """Found live: a card listed an approval another ticket's run had been given (an answered question) among its
        oracles, and the next explorer on that page took it for work waiting to be done."""
        approval = {
            "text": "May this run send the saved sequence to the live device?",
            "status": "resolved",
            "answer": "Yes, approved for today",
            "ticket": "PROJ-9",
        }
        ingest.ingest(self.con, {**run(), "questions": [approval]}, "2026-01-02T00:00:00Z")
        head, line = cards.card(self.con, "/form").split("DECISIONS")[1].splitlines()[:2]
        self.assertIn("permits nothing now", head)
        self.assertIn("what the app should do", head)  # what a decision is an oracle for
        self.assertTrue(line.endswith("→ Yes, approved for today (PROJ-9)"), line)  # still listed, with its ticket

    def test_a_plans_answer_shows_in_the_runs_of_its_own_ticket_only(self):
        """Found live: 11 answers given in tickets' plans, 3 of them approvals, showed on every page's card in every
        later run, and a one-ticket plan stored them with no ticket at all. A brief's card takes the run's tickets;
        a card asked for by hand shows every answer, each with its ticket."""
        plan = lambda q, *keys: {
            "kind": "ticket",
            "tickets": [{"key": k} for k in keys],
            "questions": [{"text": q, "status": "resolved", "answer": "Yes"}],
        }
        ingest.ingest_plan(self.con, plan("May this run send the sequence?", "T-1"), "2026-01-02T00:00:00Z")
        ingest.ingest_plan(self.con, plan("Is 0 valid?", "T-2"), "2026-01-02T00:00:00Z")
        ingest.ingest_plan(self.con, plan("Which unit?", "T-3", "T-4"), "2026-01-02T00:00:00Z")  # every ticket's
        self.assertEqual(
            dict(self.con.execute("SELECT text, ticket FROM questions").fetchall()),
            {"May this run send the sequence?": "T-1", "Is 0 valid?": "T-2", "Which unit?": None},
        )
        ingest.ingest(self.con, run())
        shown = lambda **kw: [
            q
            for q in ("May this run", "Is 0 valid?", "Which unit?")
            if q in cards.card(self.con, "/form", opts=cards.CardOpts(**kw))
        ]  # a brief's tickets travel in its CardOpts
        self.assertEqual(shown(tickets=["t-1 "]), ["May this run", "Which unit?"])
        self.assertEqual(shown(tickets=[]), ["Which unit?"])  # an explore run has no ticket
        self.assertEqual(shown(), ["May this run", "Is 0 valid?", "Which unit?"])
        self.assertIn("→ Yes (T-2)", cards.card(self.con, "/form"))

    def test_an_answer_is_forgotten_by_its_id(self):  # the answers stored before they had a ticket stay on every card
        ingest.ingest_plan(
            self.con,
            {"questions": [{"text": "May this run delete it?", "status": "resolved", "answer": "Yes"}]},
            "2026-01-02T00:00:00Z",
        )
        ingest.ingest(self.con, run())
        qid = self.con.execute("SELECT id FROM questions").fetchone()[0]
        self.assertIn(f"May this run delete it? → Yes #{qid}", qa_mem("card", "/form", "--ids")[1])
        self.assertNotIn(f"#{qid}", qa_mem("card", "/form")[1])
        code, out, _ = qa_mem("forget", "question", f"#{qid}")
        self.assertEqual((code, out.strip()), (0, f"forgot question #{qid}: * May this run delete it? → Yes"))
        self.assertNotIn("May this run delete it?", qa_mem("card", "/form")[1])
        self.assertEqual(qa_mem("forget", "question", str(qid))[0], 1)
        self.assertEqual(qa_mem("forget", "question", "x")[0], 2)

    def test_plan_questions_are_remembered_too(self):
        r = Path(self.tmp.name) / "qa-out/r"
        run_folder.data(r).mkdir(parents=True)
        run_folder.plan(r).write_text(
            json.dumps(
                {
                    "kind": "ticket",
                    "tickets": [{"key": "P-1"}],
                    "cases": [],
                    "questions": [
                        {"text": "Q1 [BLOCKING] Is 0 valid?", "status": "resolved", "answer": "No", "ticket": "PROJ-1"}
                    ],
                }
            )
        )
        ingest.ingest_pending(r.parent)
        self.assertEqual(
            tuple(self.con.execute("SELECT page, ticket, status, answer FROM questions").fetchone()),
            ("*", "PROJ-1", "resolved", "No"),
        )
        self.assertIn(
            "Is 0 valid? → No (PROJ-1)", memory.ticket_context(self.con, "Speed rules for PROJ-1")["decisions"][0]
        )

    def test_a_build_scoped_fact_goes_stale_where_no_run_set_the_pages_build(self):
        """`--build-scoped` is a normal fact: on a page no run verified, or on `*`, a new build makes it stale too."""
        ingest.ingest(self.con, run("1.0"))
        qa_mem("remember", "/fresh", "note", "Fresh rule", "--build-scoped")
        qa_mem("remember", "*", "note", "Everywhere rule", "--build-scoped")
        qa_mem("remember", "*", "note", "Pinned everywhere")
        stale = lambda: dict(
            self.con.execute("SELECT text, stale FROM facts WHERE text LIKE '%rule' OR text LIKE 'Pinned%'")
        )
        self.assertEqual(set(stale().values()), {0})
        qa_mem("stale", "2.0")
        self.assertEqual(stale(), {"Fresh rule": 1, "Everywhere rule": 1, "Pinned everywhere": 0})
        qa_mem("stale", "1.0")  # a corrected build
        self.assertEqual(set(stale().values()), {0})
        ingest.ingest(self.con, run("3.0"))  # a run reports the new build
        self.assertEqual(stale(), {"Fresh rule": 1, "Everywhere rule": 1, "Pinned everywhere": 0})

    def test_an_app_wide_build_scoped_fact_is_on_every_card_and_marked_stale_after_a_new_build(self):
        """`*` is every page: a `--build-scoped` fact on `*` shows on any card, after the pinned ones, and a run on the
        next build marks it stale there as it marks the page's own."""
        ingest.ingest(self.con, run("1.0"))
        qa_mem("remember", "*", "note", "Everywhere rule", "--build-scoped")
        qa_mem("remember", "*", "note", "Pinned everywhere")
        lines = qa_mem("card", "/form")[1].splitlines()
        self.assertIn("- [note] Everywhere rule", lines)
        self.assertLess(lines.index("- [note] [pinned] Pinned everywhere"), lines.index("- [note] Everywhere rule"))
        ingest.ingest(self.con, run("2.0"))  # /form verified on 2.0: the app-wide 1.0 fact was not
        c = qa_mem("card", "/form")[1]
        self.assertNotIn("re-verify.", c)  # the page itself is current: the mark is the fact's own
        self.assertIn("- [note] Everywhere rule *", c.splitlines())

    def test_a_build_scoped_fact_goes_stale_on_a_page_whose_build_no_run_could_read(self):
        """A page only an `unknown`-build run saw has no build either: a run reporting the next build makes its
        build-scoped fact stale, as `qa-mem stale` does, also when that run is the one that reads the page's build."""
        ingest.ingest(self.con, {**run("1.0"), "target": "/other", "pages": [{"route": "/other"}]})
        ingest.ingest(self.con, run("unknown"))  # /form: build unknown
        qa_mem("remember", "/form", "rule", "Scoped rule", "--build-scoped")
        stale = lambda: self.con.execute("SELECT stale FROM facts WHERE text='Scoped rule'").fetchone()[0]
        self.assertEqual(stale(), 0)
        ingest.ingest(self.con, run("2.0"))  # /form verified on 2.0: the 1.0 fact was not
        self.assertEqual(stale(), 1)
        self.assertTrue(qa_mem("card", "/form")[1].count("Scoped rule *"))

    def test_remembered_facts_are_pinned_and_forget_cleans_up(self):
        ingest.ingest(self.con, run("1.0"))  # the page is on build 1.0
        code, out, _ = qa_mem(
            "remember", "/form", "flow", "Create a corridor first. Authorization: Bearer abcdefghijklmnopqrst"
        )
        self.assertEqual(code, 0)
        qa_mem("remember", "/form", "note", "Header is blue", "--build-scoped")
        self.assertEqual(qa_mem("remember", "/form", "wish", "x")[0], 2)
        ingest.ingest(self.con, run("2.0", facts=[{"kind": "note", "text": f"n{i} {'z' * i}"} for i in range(110)]))
        c = cards.card(self.con, "/form")
        pinned = next(x for x in c.splitlines() if "Create a corridor first" in x)
        self.assertIn("[pinned]", pinned)
        self.assertFalse(pinned.endswith("*"))  # a new build doesn't make it stale; the 100-fact cap kept it
        self.assertNotIn("abcdefghijklmnopqrst", c)
        self.assertIsNone(self.con.execute("SELECT 1 FROM facts WHERE text='Header is blue' AND stale=0").fetchone())
        fid = self.con.execute("SELECT id FROM facts WHERE text LIKE 'Create a corridor%'").fetchone()[0]
        self.assertIn(f"#{fid}", qa_mem("card", "/form", "--ids")[1])
        self.assertEqual(qa_mem("forget", "fact", str(fid))[0], 0)
        self.assertNotIn("Create a corridor", cards.card(self.con, "/form"))
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]))
        code, out, _ = qa_mem("forget", "page", "/form")
        self.assertEqual(code, 1)
        self.assertIn("open bug", out)
        self.assertEqual(qa_mem("forget", "page", "/form", "--force")[0], 0)
        self.assertIsNone(self.con.execute("SELECT 1 FROM pages WHERE route='/form'").fetchone())
        self.assertEqual(self.con.execute("SELECT count(*) FROM facts WHERE page='/form'").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM bugs").fetchone()[0], 1)  # bug history stays

    def test_forget_findings_starts_over_and_keeps_what_was_learned_about_the_app(self):
        """Asked for after a batch of trial runs: start every ticket over, without the old bugs on the cards and
        without checks counting as done, and keep the locators, facts, questions and the code map. A copy of the
        memory DB is written first."""
        page = {"route": "/form", "locators": [{"name": "Save", "locator": "getByTestId('save')"}]}
        page["facts"] = [{"kind": "rule", "text": "Speed is at most 130"}]
        page["coverage"] = [{"target": "Speed", "heuristic": "boundary", "result": "pass"}]
        bug = {"route": "/form", "title": "Saves 131", "symptom": "saves 131", "severity": "HIGH"}
        ingest.ingest(self.con, {**run(), "pages": [page], "bugs": [bug], "questions": ["Is 130 inclusive?"]})
        self.con.execute("INSERT INTO signals(page,kind,sig_key) VALUES('/form','request','GET /api/x 500')")
        # noise the user ignored (qa-mem signals ignore): their decision, kept like a pinned fact
        self.con.execute(
            "INSERT INTO signals(page,kind,sig_key,status) VALUES('/form','console','x is null','IGNORED')"
        )
        self.con.execute("INSERT INTO blind_spots(page,category,text) VALUES('/form','needs_setup','no role')")
        self.con.commit()
        self.assertIn("KNOWN BUGS", cards.card(self.con, "/form"))
        code, out, err = qa_mem("forget", "findings")
        self.assertEqual(code, 0, err)
        self.assertIn("removed: 1 bugs, 1 coverage rows, 1 signals, 1 blind spots, 1 runs", out)
        backup = Path(re.search(r"backup: (\S+)", out).group(1))
        self.assertTrue(backup.is_file())
        old = sqlite3.connect(backup)
        self.assertEqual(old.execute("SELECT title FROM bugs").fetchall(), [("Saves 131",)])  # the copy has it all
        old.close()
        con = core.connect()
        self.addCleanup(con.close)
        for table in ("bugs", "sightings", "coverage", "blind_spots", "runs"):
            self.assertEqual(con.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
        self.assertEqual(
            [tuple(r) for r in con.execute("SELECT sig_key, status FROM signals")], [("x is null", "IGNORED")]
        )
        card = cards.card(con, "/form")
        self.assertNotIn("KNOWN BUGS", card)
        self.assertIn("UNTRIED: " + ", ".join(DEFAULT_UNTRIED), card)  # nothing counts as tried (keyboard-a11y third)
        for kept in ("Save=getByTestId('save')", "Speed is at most 130", "Is 130 inclusive?"):
            self.assertIn(kept, card)
        self.assertNotIn("Saves 131", memory.search(con, "saves"))  # the search index too
        again = qa_mem("forget", "findings")  # again: nothing left to remove, so no second copy either
        self.assertEqual((again[0], again[1].strip()), (0, "nothing to forget: memory holds no finding"))
        self.assertEqual(len(list(backup.parent.glob("*-backup-*.db"))), 1)

    def test_a_second_forget_in_the_same_second_never_overwrites_the_first_copy(self):
        """Found in an audit: the copy was named to the second and written over whatever had that name, so a second
        run within a second replaced the only copy of the removed findings with the emptied DB."""
        bug = {"route": "/form", "title": "Saves 131", "symptom": "saves 131", "severity": "HIGH"}
        stamp = mock.Mock(wraps=core.datetime)  # core.backup_db names the copy
        stamp.now.return_value = core.datetime(2026, 11, 29, 7, 0, 0, tzinfo=core.UTC)
        with mock.patch.object(core, "datetime", stamp):
            ingest.ingest(self.con, {**run(), "bugs": [bug]})
            first = Path(re.search(r"backup: (\S+)", qa_mem("forget", "findings")[1]).group(1))
            ingest.ingest(self.con, {**run(), "bugs": [{**bug, "title": "Other", "symptom": "other thing"}]})
            second = Path(re.search(r"backup: (\S+)", qa_mem("forget", "findings")[1]).group(1))
        self.assertNotEqual(first, second)
        titles = lambda f: [r[0] for r in sqlite3.connect(f).execute("SELECT title FROM bugs")]
        self.assertEqual((titles(first), titles(second)), (["Saves 131"], ["Other"]))
        self.assertEqual(oct(first.stat().st_mode & 0o777), "0o600")

    def test_forget_page_also_drops_its_states_transitions_signals_and_questions(self):
        ts = core.now()
        ingest.ingest(self.con, run())
        ingest.ingest(self.con, {"run_id": "o", "build": "1", "pages": [{"route": "/other"}]})
        with self.con:
            for page in ("/form", "/other"):
                self.con.execute(
                    "INSERT INTO page_states VALUES(?,?,?,?,?,?,?)",
                    (page, "tab: A", "tab", "click A", "unvisited", "1", ts),
                )
                self.con.execute("INSERT INTO signals(page,kind,sig_key) VALUES(?,?,?)", (page, "request", "GET /x"))
                self.con.execute("INSERT INTO questions(page,text) VALUES(?,?)", (page, "Is 0 valid?"))
            self.con.execute("INSERT INTO transitions VALUES('/form','/other','link','/other','link','1',?)", (ts,))
            self.con.execute("INSERT INTO transitions VALUES('/other','/form','link','/form','link','1',?)", (ts,))
            self.con.execute("INSERT INTO transitions VALUES('/other','/third','link','/third','link','1',?)", (ts,))
        self.assertEqual(memory.forget_page(self.con, "/form")[0], True)
        for table, col in (("page_states", "page"), ("signals", "page"), ("questions", "page")):
            self.assertEqual([r[0] for r in self.con.execute(f"SELECT {col} FROM {table}")], ["/other"], table)
        self.assertEqual(
            [tuple(r) for r in self.con.execute("SELECT from_route, to_route FROM transitions")], [("/other", "/third")]
        )

    def test_trace_lifecycle_with_forget_findings_forget_page_and_search(self):
        from qa_sdet import trace_memory

        src_dir = self.t / "mem_src"
        src_dir.mkdir()
        (src_dir / "form.js").write_text("export const speed = 130;\n")
        ingest.ingest(
            self.con, {**run(), "bugs": [{"route": "/form", "title": "Bug", "symptom": "bug", "severity": "LOW"}]}
        )
        trace_memory.save_trace(
            self.con,
            {
                "title": "Speed limit form",
                "summary": "Validates speed field",
                "routes": ["/form"],
                "files": [{"repo": str(src_dir), "src": "form.js"}],
                "hints": [{"page": "/form", "kind": "navigation", "text": "Open Speed Drawer via Gear icon"}],
            },
        )
        self.assertIn(
            "/form [trace:navigation] Open Speed Drawer via Gear icon", memory.search(self.con, "Drawer Gear")
        )
        memory.forget_findings(self.con)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0], 1)
        self.assertEqual(memory.forget_page(self.con, "/form", force=True)[0], True)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_hints WHERE page='/form'").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM trace_knowledge").fetchone()[0], 0)


class Patterns(MemBase):
    """`qa-mem patterns`: how this app breaks again and again, from the heuristic and pattern each bug was recorded with."""

    def bug(self, page, symptom, **extra):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{page}-{symptom}",
                "target": page,
                "build": "1",
                "pages": [{"route": page}],
                "bugs": [{"route": page, "title": symptom, "symptom": symptom, **extra}],
            },
        )

    def test_patterns_across_pages_rank_and_show_on_cards_and_in_prep(self):
        for page in ("/incidents", "/zones", "/closures"):
            self.bug(
                page, f"{page} shows 0 items on a 500", heuristic="error-handling", pattern="Silent error as EMPTY!"
            )
        self.bug("/zones", "speed 131 saved", heuristic="boundary")
        self.bug("/form", "label typo", heuristic="boundary")
        self.con.execute("UPDATE bugs SET status='INVALID' WHERE symptom='label typo'")  # never a pattern
        out = memory.patterns(self.con)
        self.assertTrue(
            out.splitlines()[1].startswith("- silent-error-as-empty (error-handling): 3 bugs on 3 pages"), out
        )
        self.assertNotIn("boundary", out)  # one page only once the INVALID one is out
        self.assertEqual(json.loads(qa_mem("patterns", "--json")[1])[0]["pages"], 3)
        self.assertIn("RECURRING APP PATTERNS", cards.card(self.con, "/schedules") + cards.card(self.con, "/zones"))
        self.assertIn(
            "silent-error-as-empty", memory.ticket_context(self.con, "Schedules list error states")["patterns"][0]
        )
        row = self.con.execute("SELECT heuristic, pattern FROM bugs WHERE page='/incidents'").fetchone()
        self.assertEqual(tuple(row), ("error-handling", "silent-error-as-empty"))


class SignalBaseline(MemBase):
    """Unexplained browser signals remembered across runs: NEW ones first, recurring ones on the card, noise ignored."""

    def explore(self, name, run_id, ts):
        r = Path(self.tmp.name) / "proj/qa-out" / name
        run_folder.data(r).mkdir(parents=True)
        run_folder.plan(r).write_text(json.dumps({"kind": "explore", "title": "/form", "tickets": [], "cases": []}))
        log = "4. [POST] http://localhost:8765/api/zones/7 => [500] Error\n"
        run_folder.browser_file(r, "form", "requests").write_text(log)
        run_folder.browser_file(r, "form", "console").write_text("[ERROR] Zone 12 failed to load\n")
        f = run_folder.run_file(r, "form")
        f.write_text(json.dumps({**run(), "run_id": run_id, "target": "/form"}))
        os.utime(f, (ts, ts))
        ingest.ingest_pending(r.parent)
        return r

    def test_signals_are_new_then_recurring_and_can_be_ignored(self):
        self.config(allowedHosts=["localhost"])
        first = self.explore("r1", "r1", time.time() - 3600)
        from qa_sdet import report

        self.assertIn("[NEW] POST /api/zones/7 → 500", report.render_report(first))
        second = self.explore("r2", "r2", time.time())
        r = report.render_report(second)
        self.assertNotIn("[NEW]", r)
        self.assertIn("POST /api/zones/7 → 500 (seen in 2 runs)", r)
        card = cards.card(self.con, "/form")
        self.assertIn("RECURRING UNEXPLAINED SIGNALS", card)
        self.assertIn("POST /api/zones/:id 500", card)
        self.assertIn("console: Zone N failed to load", card)
        sid = self.con.execute("SELECT id FROM signals WHERE kind='request'").fetchone()[0]
        self.assertEqual(qa_mem("signals", "ignore", str(sid))[0], 0)
        self.assertNotIn("POST /api/zones/7", report.render_report(second))  # the user called it noise
        self.assertIn("IGNORED", qa_mem("signals", "/form", "--status", "ALL")[1])
        self.assertEqual(qa_mem("signals", "unignore", str(sid))[0], 0)
        self.assertIn("POST /api/zones/7", report.render_report(second))


class TicketContextReads(MemBase):
    """ticket_context's reads: one word of the ticket finds a fact on a top route however many other facts hold it,
    and its code-map words are matched as core.norm splits them."""

    def test_one_word_camel_case_pinned_app_wide_facts_page_decisions_and_open_questions(self):
        """Roadmap 1.2: a one-word ticket still searches; a camelCase name finds its parts; a pinned app-wide fact
        always comes along; facts carry their #id for memory_corrections; decisions match by page and answer; open
        questions on the candidate routes or the ticket come along, capped."""
        ingest.ingest(self.con, run(route="/zones", facts=[{"kind": "rule", "text": "Corridor limit is per zone"}]))
        ctx = memory.ticket_context(self.con, "Corridor")  # one word
        self.assertEqual([x["route"] for x in ctx["candidate_routes"]], ["/zones"])
        fid = self.con.execute("SELECT id FROM facts WHERE text LIKE 'Corridor%'").fetchone()[0]
        self.assertTrue(any(x.startswith(f"/zones [rule] #{fid} Corridor") for x in ctx["relevant_facts"]))
        ctx = memory.ticket_context(self.con, "CorridorLimitBadge breaks")  # camelCase: corridor, limit
        self.assertIn("corridor", ctx["terms"])
        self.assertEqual(ctx["candidate_routes"][0]["route"], "/zones")
        qa_mem("remember", "*", "rule", "Every date shows in UTC")
        self.assertTrue(any("Every date shows in UTC" in x for x in memory.ticket_context(self.con, "Corridor")
                            ["relevant_facts"]))  # fmt: skip
        with self.con:
            self.con.execute(
                "INSERT INTO questions(page, text, status, answer, last_seen) VALUES "
                "('/zones', 'Which unit?', 'resolved', 'Kilometres', 't'), "
                "('*', 'May exports include drafts?', 'resolved', 'Drafts stay out of the corridor limit', 't'), "
                "('/zones', 'Is 0 a valid limit?', 'open', NULL, 't'), "
                "('/other', 'Unrelated?', 'open', NULL, 't'), "
                "('*', 'Who signs off?', 'open', NULL, 't')"
            )
            self.con.execute("UPDATE questions SET ticket='PROJ-7' WHERE text='Who signs off?'")
        ctx = memory.ticket_context(self.con, "Corridor limit PROJ-7")
        self.assertTrue(any(x.startswith("Which unit? → Kilometres") for x in ctx["decisions"]), ctx["decisions"])
        self.assertTrue(
            any("stay out of the corridor" in x for x in ctx["decisions"]), ctx["decisions"]
        )  # by its answer
        open_q = ctx["open_questions"]
        self.assertTrue(any("/zones: Is 0 a valid limit?" in x for x in open_q), open_q)
        self.assertTrue(any("Who signs off? (PROJ-7)" in x for x in open_q), open_q)
        self.assertFalse(any("Unrelated" in x for x in open_q))

    def test_a_fact_on_a_top_route_is_found_past_many_on_other_pages(self):
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES"
                "('/target','rule','Zone limit','max 5','src/T.jsx:1','/r','frontend','t','src/T.jsx')"
            )
            self.con.execute("INSERT INTO pages(route) VALUES('/target')")
        ingest.ingest(self.con, run(route="/other", facts=[{"kind": "rule", "text": f"zone {i}"} for i in range(25)]))
        ingest.ingest(
            self.con,
            run(
                route="/target",
                facts=[{"kind": "rule", "text": "the zone colour shows in the legend panel at the top"}],
            ),
        )
        ctx = memory.ticket_context(self.con, "Zone limit")
        self.assertEqual(ctx["candidate_routes"][0]["route"], "/target")
        self.assertTrue(any(x.startswith("/target ") for x in ctx["relevant_facts"]), ctx["relevant_facts"])

    def explore(self, route, facts=(), bugs=()):
        ingest.ingest(
            self.con,
            {
                "run_id": f"r-{route}-{time.time_ns()}",
                "mode": "explore",
                "target": route,
                "build": "1.0",
                "status": "COMPLETED",
                "pages": [{"route": route, "facts": [{"kind": "rule", "text": t} for t in facts]}],
                "bugs": [
                    {"route": route, "title": t, "symptom": t, "severity": "LOW", "classification": "CONFIRMED"}
                    for t in bugs
                ],
            },
        )

    def test_a_shell_routes_module_page_facts_and_bugs_are_the_routes(self):
        """Found by audit: one word of the ticket was searched on the top routes only, not on a shell route's module
        page, which holds what runs and maps recorded there."""
        with self.con:
            self.con.execute(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES"
                "('/app/billing','route','Billing','module m1 at /mod/invoice','c.json:1','/r','frontend','t','c.json')"
            )
        self.explore("/app/billing")
        self.explore("/mod/invoice", ["discount totals round down"], ["discount badge overlaps the price"])
        ctx = memory.ticket_context(self.con, "On /app/billing check discount export")
        self.assertEqual(ctx["candidate_routes"][0]["route"], "/app/billing")
        self.assertTrue(any("discount totals" in x for x in ctx["relevant_facts"]), ctx["relevant_facts"])
        self.assertTrue(any("discount badge" in x for x in ctx["relevant_bugs"]), ctx["relevant_bugs"])

    def test_a_top_routes_one_word_facts_and_bugs_come_before_other_pages_pair_matches(self):
        """Found by audit: one-word hits on the top routes were appended after up to 20 pair hits from other pages and
        cut by the cap of 15."""
        for i in range(8):
            self.explore(
                f"/other{i}",
                [f"alpha beta rule {i}a", f"alpha beta rule {i}b"],
                [f"alpha beta crash {i}a", f"alpha beta crash {i}b"],
            )
        self.explore("/x", ["the update button is disabled"], ["update spinner never stops"])
        ctx = memory.ticket_context(self.con, "On /x update alpha and beta handling")
        self.assertEqual(ctx["candidate_routes"][0]["route"], "/x")
        self.assertTrue(any(x.startswith("/x ") for x in ctx["relevant_facts"]), ctx["relevant_facts"])
        self.assertTrue(any("update spinner" in x for x in ctx["relevant_bugs"]), ctx["relevant_bugs"])
        self.assertEqual((len(ctx["relevant_facts"]), len(ctx["relevant_bugs"])), (15, 15))  # the others fill the cap

    def test_code_map_words_are_the_ones_core_norm_splits(self):
        values = [
            "Zones_limit", "ZONESS", "zone-ish", "zoned", "speed_zones", "Zönes zone", "e2e zones9", "bosss", "x_zone_",
            "Limits", "LIMIT", "limitation", "Ünlimit", "",
        ]  # fmt: skip
        with self.con:
            for i, v in enumerate(values):
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (f"/p{i}", "rule", f"label {v}", v, "f:1", "/r", "frontend", "t", "f"),
                )
        stems = {"zone", "limit", "bo", "e2e"}
        want = {}
        for page, label, value in self.con.execute("SELECT page, label, coalesce(value, '') FROM codemap"):
            if hit := {w.rstrip("s") for w in core.norm(f"{label} {value}").split()} & stems:
                want.setdefault(page, set()).update(hit)
        self.assertEqual(memory._code_words(self.con, stems, {}), want)
        self.assertEqual(memory._code_words(self.con, set(), {}), {})

    def test_a_word_of_only_s_matches_no_code_map_row(self):
        """Found by audit: 'SSS' lost every s to the stem, and the empty stem matched any gap between two words."""
        with self.con:
            for page, value in (("/a", "foo, bar"), ("/b", "foo  bar")):
                self.con.execute("INSERT INTO pages(route) VALUES(?)", (page,))
                self.con.execute(
                    "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                    (page, "rule", "x", value, "f:1", "/r", "frontend", "t", "f"),
                )
        self.assertEqual(memory._code_words(self.con, {""}, {}), {})
        self.assertEqual(memory.ticket_context(self.con, "SSS integration ticket")["candidate_routes"], [])


class Database(MemBase):
    """core.connect."""

    def test_a_database_from_before_0_4_is_refused_untouched(self):
        for ddl, missing in (
            ("CREATE TABLE bugs(hash TEXT PRIMARY KEY, page TEXT, title TEXT, seen_count INTEGER)", "bugs lacks"),
            ("CREATE TABLE codemap(page TEXT, kind TEXT, label TEXT, repo TEXT, area TEXT)", "codemap lacks src"),
        ):
            old = Path(self.tmp.name) / f"{missing.split()[0]}.db"
            c = sqlite3.connect(old)
            c.execute(ddl)
            c.commit()
            c.close()
            os.environ["QA_MEM_DB"] = str(old)
            with self.assertRaisesRegex(core.BadInput, f"from before qa-sdet 0.4 \\({missing}"):
                core.connect()
            c = sqlite3.connect(old)
            self.assertEqual(
                len(c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()), 1
            )  # nothing added
            c.close()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["card", "/x"]), 2)
            self.assertIn("from before qa-sdet 0.4", err.getvalue())

    def test_forgetting_findings_gives_the_space_back(self):
        with self.con:
            self.con.executemany(
                "INSERT INTO coverage VALUES(?, ?, 'boundary', 'pass', '1', 'r', '2026-01-01T00:00:00Z')",
                [(f"/p{i % 40}", f"target {i} " + "x" * 200) for i in range(4000)],
            )
        before = self.con.execute("PRAGMA page_count").fetchone()[0]
        backup, removed = memory.forget_findings(self.con)
        self.assertEqual(removed["coverage rows"], 4000)
        self.assertTrue(Path(backup).is_file())
        self.assertLess(self.con.execute("PRAGMA page_count").fetchone()[0], before / 2)
        self.assertLess(self.con.execute("PRAGMA freelist_count").fetchone()[0], 64)

    def test_forgetting_a_source_folder_gives_the_space_back(self):
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (f"/p{i % 40}", "rule", f"l{i}", "v" * 200, "f:1", "/gone", "frontend", "t", "f")
                    for i in range(4000)
                ],
            )
        before = self.con.execute("PRAGMA page_count").fetchone()[0]
        self.assertEqual(codemap.codemap_forget(self.con, "/gone"), 4000)
        self.assertLess(self.con.execute("PRAGMA page_count").fetchone()[0], before / 2)

    def test_the_database_is_current_after_a_forget_or_a_code_map_shrinks_or_optimizes_it(self):
        """Found by audit: PRAGMA optimize and VACUUM after a forget or a code map move the schema version, and the
        next open went through the whole upgrade path again."""
        rows = [(f"/p{i % 40}", "rule", f"l{i}", "v" * 200, "f:1", "/gone", "frontend", "t", "f") for i in range(4000)]
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)", rows
            )
        codemap.codemap_forget(self.con, "/gone")
        self.assertTrue(core._current(self.con))
        self.assertEqual(self.opened_writes(), [])
        self.con.execute("DROP TABLE sqlite_stat1")  # no planner statistics: a code map's optimize creates their table
        with self.con:
            self.con.executemany(
                "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)", rows
            )
            core.set_meta(self.con, "schema_sig", core._schema_sig(self.con))  # as connect() signs it
        codemap.apply_codemap(self.con, {"area": "frontend", "rows": []}, {"repos": []})
        if sqlite3.sqlite_version_info >= (3, 46):  # an older SQLite's optimize only analyzes what queries used
            self.assertEqual(
                self.con.execute("SELECT count(*) FROM sqlite_master WHERE name='sqlite_stat1'").fetchone()[0], 1
            )
        self.assertTrue(core._current(self.con))
        self.findings()
        self.assertEqual(memory.forget_findings(self.con)[1]["coverage rows"], 4000)
        self.assertTrue(core._current(self.con))

    def test_a_schema_change_made_by_another_hand_is_not_signed_as_current(self):
        self.con.execute("CREATE INDEX facts_page ON facts(page, kind)")  # as an older version would
        self.assertFalse(core._current(self.con))
        self.findings()
        memory.forget_findings(self.con)  # its VACUUM signs only what it changed itself
        self.assertFalse(core._current(self.con))

    def findings(self):
        with self.con:
            self.con.executemany(
                "INSERT INTO coverage VALUES(?, ?, 'boundary', 'pass', '1', 'r', '2026-01-01T00:00:00Z')",
                [(f"/p{i % 40}", f"target {i} " + "x" * 200) for i in range(4000)],
            )

    def opened_writes(self):
        """The statements a fresh core.connect() writes with (it reopens self.con)."""
        self.con.close()
        seen = []

        class Traced(core.Connection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.set_trace_callback(seen.append)

        with mock.patch.object(core, "Connection", Traced):
            self.con = core.connect()
        self.con.set_trace_callback(None)
        return [s for s in seen if re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER|BEGIN)", s, re.I)]

    def test_a_current_database_opens_with_a_few_reads_and_no_write(self):
        self.con.close()
        seen = []

        class Traced(core.Connection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.set_trace_callback(seen.append)

        with mock.patch.object(core, "Connection", Traced):
            self.con = core.connect()
        self.assertIsInstance(self.con, Traced)
        self.assertLessEqual(len(seen), 8, seen)
        writes = [s for s in seen if re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER|BEGIN)", s, re.I)]
        self.assertEqual(writes, [])
        self.assertEqual(self.con.total_changes, 0)
        pragma = lambda p: self.con.execute(f"PRAGMA {p}").fetchone()[0]
        self.assertEqual((pragma("synchronous"), pragma("temp_store"), pragma("journal_mode")), (1, 2, "wal"))

    def test_an_index_added_by_hand_sends_the_next_open_through_the_upgrade(self):
        self.con.execute("CREATE INDEX facts_page ON facts(page, kind)")  # a 0.21 DB had it
        self.con.close()
        self.con = core.connect()
        names = {r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertNotIn("facts_page", names)
        self.assertIn("codemap_repo_area_src", names)

    def test_the_connection_cache_is_dropped_by_any_change(self):
        def filled():
            c = core.db_cache(self.con)
            c["k"] = 1
            self.assertEqual(core.db_cache(self.con), {"k": 1})  # unchanged DB: the same cache

        filled()
        self.con.execute("INSERT INTO meta VALUES('a', '1')")
        self.assertIsNone(core.db_cache(self.con))  # inside a transaction: nothing is cached
        self.con.commit()
        self.assertEqual(core.db_cache(self.con), {})
        filled()
        self.con.execute("INSERT INTO meta VALUES('b', '1')")
        self.con.rollback()
        self.assertEqual(core.db_cache(self.con), {})
        filled()
        self.con.execute("BEGIN")
        self.con.execute("INSERT INTO meta VALUES('c', '1')")
        self.con.execute("ROLLBACK")
        self.assertEqual(core.db_cache(self.con), {})
        filled()
        other = core.connect()
        with other:
            other.execute("INSERT INTO meta VALUES('d', '1')")
        other.close()
        self.assertEqual(core.db_cache(self.con), {})  # another connection's commit
        plain = sqlite3.connect(":memory:")
        self.assertIsNone(core.db_cache(plain))
        plain.close()

    def test_a_read_only_open_never_creates_or_writes(self):
        with mock.patch.dict(os.environ, {"QA_MEM_DB": str(Path(self.tmp.name) / "none.db")}):
            self.assertIsNone(core.connect_ro())
            self.assertFalse(Path(os.environ["QA_MEM_DB"]).exists())
        ro = core.connect_ro(timeout=1)
        try:
            self.assertEqual(ro.execute("SELECT count(*) FROM bugs").fetchone()[0], 0)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO meta VALUES('x', '1')")
        finally:
            ro.close()

    def test_a_bug_seen_again_leaves_the_search_index_alone(self):
        def index_state():
            return tuple(self.con.execute("SELECT count(*), sum(length(block)) FROM bugs_fts_data").fetchone())

        for legacy in (False, True):
            if legacy:  # a DB from before: its trigger rewrote the index on every update
                self.con.executescript(
                    "DROP TRIGGER bugs_au; CREATE TRIGGER bugs_au AFTER UPDATE ON bugs BEGIN "
                    "INSERT INTO bugs_fts(bugs_fts, rowid, title, symptom, page, jira_key, status) "
                    "VALUES ('delete', old.rowid, old.title, old.symptom, old.page, old.jira_key, old.status); "
                    "INSERT INTO bugs_fts(rowid, title, symptom, page, jira_key, status) "
                    "VALUES (new.rowid, new.title, new.symptom, new.page, new.jira_key, new.status); END;"
                )
                self.con.close()
                self.con = core.connect()
            with self.con:
                self.con.execute("DELETE FROM bugs")
                self.con.execute("INSERT INTO bugs(hash, page, title, status) VALUES('h1', '/x', 'Save fails', 'OPEN')")
            before = index_state()
            with self.con:
                self.con.execute("UPDATE bugs SET seen_count=seen_count+1, last_seen='2026-01-01' WHERE hash='h1'")
            self.assertEqual(index_state(), before, legacy)
            with self.con:
                self.con.execute("UPDATE bugs SET title='Export hangs', status='FIXED' WHERE hash='h1'")
            self.assertEqual(
                [r[0] for r in self.con.execute("SELECT rowid FROM bugs_fts WHERE bugs_fts MATCH 'export'")], [1]
            )
            self.assertEqual(
                self.con.execute("SELECT count(*) FROM bugs_fts WHERE bugs_fts MATCH 'save'").fetchone()[0], 0
            )


class AuditFollowUps(MemBase):
    """Bug state, gaps tiers and upgrades the audit of the 0.4 features found wrong."""

    def test_a_regression_its_run_no_longer_lists_is_undone(self):  # a checkpoint listed it, the final file dropped it
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        ingest.ingest(self.con, run(bugs=[bug]), "2026-01-01T00:00:00Z")
        h = core.bug_hash("/form", "s")
        with mock.patch.object(core, "now", return_value="2026-01-02T00:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [h, "FIXED"])
        later = {**run("1.1", bugs=[{**bug, "hash": h}]), "run_id": "r-later", "status": "INCOMPLETE"}
        ingest.ingest(self.con, later, "2026-01-03T00:00:00Z")
        self.assertEqual(self.con.execute("SELECT status FROM bugs").fetchone()[0], "REGRESSED")
        ingest.ingest(self.con, {**later, "status": "COMPLETED", "bugs": []}, "2026-01-03T00:05:00Z")
        self.assertEqual(tuple(self.con.execute("SELECT status, regressed_count FROM bugs").fetchone()), ("FIXED", 0))

    def test_a_regression_another_run_saw_since_the_fix_stays_when_the_first_drops_it(self):
        """Found by audit: two runs saw a fixed bug back; the one that made it REGRESSED dropped it from its final file,
        and the bug went back to FIXED though the other run's sighting stayed (the same sightings, with only the other
        run, leave it REGRESSED)."""
        bug = {"route": "/form", "title": "t", "symptom": "s"}
        ingest.ingest(self.con, run(bugs=[bug]), "2026-01-01T00:00:00Z")
        h = core.bug_hash("/form", "s")
        with mock.patch.object(core, "now", return_value="2026-01-02T00:00:00Z"):
            cli.run_cmd(self.con, "bug-status", [h, "FIXED"])
        first = {**run("1.1", bugs=[{**bug, "hash": h}]), "run_id": "r-first"}
        other = {**run("1.1", bugs=[{**bug, "hash": h}]), "run_id": "r-other", "target": "/list"}
        ingest.ingest(self.con, first, "2026-01-03T00:00:00Z", src="a")
        ingest.ingest(self.con, other, "2026-01-03T00:01:00Z", src="b")
        ingest.ingest(self.con, {**first, "bugs": []}, "2026-01-03T00:05:00Z", src="a")
        row = self.con.execute("SELECT status, regressed_count, regressed_by FROM bugs").fetchone()
        self.assertEqual(tuple(row), ("REGRESSED", 1, "r-other"))
        ingest.ingest(self.con, {**other, "bugs": []}, "2026-01-03T00:06:00Z", src="b")  # no run sees it now
        self.assertEqual(tuple(self.con.execute("SELECT status, regressed_count FROM bugs").fetchone()), ("FIXED", 0))

    def test_a_page_only_the_crawler_mapped_is_still_never_explored(self):  # qa-init --crawl tests nothing
        self.con.execute(
            "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
            ("/zones", "rule", "speed max 130", "", "a.js:1", "/repo", "frontend", core.now(), "a.js"),
        )
        ingest.ingest(
            self.con,
            {
                "run_id": "map-1",
                "mode": "map",
                "target": "http://qa",
                "build": "1.0",
                "status": "COMPLETED",
                "pages": [{"route": "/zones"}],
            },
            "2026-01-01T00:00:00Z",
        )
        page = lambda: next(p for p in json.loads(gaps.gaps(self.con, as_json=True))["pages"] if p["route"] == "/zones")
        self.assertEqual((page()["never_explored"], page()["tier"]), (True, "new, with forms"))
        ingest.ingest(self.con, {**run(), "target": "/zones", "pages": [{"route": "/zones"}]}, "2026-01-02T00:00:00Z")
        self.assertFalse(page()["never_explored"])

    def test_bugs_from_before_build_tracking_are_not_new_on_a_later_build(self):
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]), "2026-01-01T00:00:00Z")
        self.con.execute("ALTER TABLE bugs DROP COLUMN first_build")  # as a database from before the column
        self.con.commit()
        self.con.close()
        self.con = core.connect()
        ingest.ingest(
            self.con, run("2.0", bugs=[{"route": "/form", "title": "t", "symptom": "s"}]), "2026-01-05T00:00:00Z"
        )
        b2 = next(x for x in json.loads(gaps.history(self.con, as_json=True))["builds"] if x["build"] == "2.0")
        self.assertEqual(b2["new_bugs"], 0)  # it was found before 2.0

    def test_an_upgrade_stopped_before_its_backfill_finishes_it_on_the_next_open(self):  # found in audit
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]), "2026-01-01T00:00:00Z")
        self.con.execute("ALTER TABLE bugs DROP COLUMN first_build")  # as a database from before the column
        core.set_meta(self.con, "fts", "1")  # and from before the stemmed index: the upgrade rebuilds it
        self.con.commit()
        self.con.close()
        real = core.set_meta
        stop = lambda con, k, v: (_ for _ in ()).throw(KeyboardInterrupt) if k == "fts" else real(con, k, v)
        with mock.patch.object(core, "set_meta", stop), self.assertRaises(KeyboardInterrupt):
            core.connect()  # Ctrl-C while the index is rebuilt: the column is added, its backfill not yet run
        self.con = core.connect()
        ingest.ingest(
            self.con, run("2.0", bugs=[{"route": "/form", "title": "t", "symptom": "s"}]), "2026-01-05T00:00:00Z"
        )
        b2 = next(x for x in json.loads(gaps.history(self.con, as_json=True))["builds"] if x["build"] == "2.0")
        self.assertEqual(b2["new_bugs"], 0)  # it was found before 2.0

    def test_an_upgrade_stopped_between_a_column_and_its_backfill_key_backfills_on_the_next_open(self):
        """An ALTER TABLE commits on its own: a stop before the key was written left the column with no backfill."""
        ingest.ingest(self.con, run(bugs=[{"route": "/form", "title": "t", "symptom": "s"}]), "2026-01-01T00:00:00Z")
        self.con.execute("ALTER TABLE bugs DROP COLUMN first_build")  # as a database from before the column
        self.con.commit()
        self.con.close()
        real = core.set_meta
        stop = lambda con, k, v: (
            (_ for _ in ()).throw(KeyboardInterrupt) if k.startswith("backfill:") else real(con, k, v)
        )
        with mock.patch.object(core, "set_meta", stop), self.assertRaises(KeyboardInterrupt):
            core.connect()  # Ctrl-C (or a lock that outlasts the timeout) as the column's key is written
        self.con = core.connect()
        ingest.ingest(
            self.con, run("2.0", bugs=[{"route": "/form", "title": "t", "symptom": "s"}]), "2026-01-05T00:00:00Z"
        )
        b2 = next(x for x in json.loads(gaps.history(self.con, as_json=True))["builds"] if x["build"] == "2.0")
        self.assertEqual(b2["new_bugs"], 0)  # it was found before 2.0

    def test_a_locked_database_while_keeping_signals_retries_the_whole_file(self):
        import sqlite3

        out = Path(self.tmp.name) / "qa-out"
        f = runfile(out / "a")
        f.write_text(json.dumps(run()))
        (f.parent / "requests-x.log").write_text("1. [POST] http://localhost/api/z => [500] err\n")
        with mock.patch.object(ingest, "_store_signals", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(ingest.ingest_pending(out), 0)
        self.assertFalse(f.with_name(f.name + ".ingested").exists())  # not marked: the next hook run keeps its signals
        self.assertEqual(ingest.ingest_pending(out), 1)

    def test_adding_a_column_twice_is_harmless(self):  # two processes upgrading one database at once
        core._add_column(self.con, "bugs", "x_test_col", "TEXT")
        core._add_column(self.con, "bugs", "x_test_col", "TEXT")
        self.assertIn("x_test_col", {r[1] for r in self.con.execute("PRAGMA table_info(bugs)")})


OLD_SCOPELESS = """
CREATE TABLE facts(id INTEGER PRIMARY KEY, page TEXT NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, source TEXT, build TEXT, ts TEXT, stale INTEGER DEFAULT 0, pinned INTEGER DEFAULT 0,
  UNIQUE(page, kind, text));
CREATE TRIGGER facts_ai AFTER INSERT ON facts BEGIN
  INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER facts_ad AFTER DELETE ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
CREATE TABLE questions(id INTEGER PRIMARY KEY, page TEXT NOT NULL, ticket TEXT, text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', answer TEXT, first_seen TEXT, last_seen TEXT, UNIQUE(page, text));
"""  # facts and questions as qa-sdet 0.71 made them: one text once per page, whatever the tenant (with its search
# index's triggers; the rest of its schema is as now)


class TenantScope(MemBase):
    """#29, ADR 0016: a fact or a decision may hold for one tenant (its scope); NULL holds for every tenant."""

    def old_db(self):
        """The memory DB as qa-sdet 0.71 left it: pinned, stale and plain facts with gaps in their ids, a decision."""
        self.con.close()
        db = os.environ["QA_MEM_DB"]
        old = sqlite3.connect(db)
        old.executescript(
            "DROP TRIGGER facts_ai; DROP TRIGGER facts_ad; DROP TABLE facts; DROP TABLE questions; "
            "DROP INDEX IF EXISTS facts_key; DELETE FROM meta WHERE key='schema_sig';" + OLD_SCOPELESS
        )
        old.executemany(
            "INSERT INTO facts(id,page,kind,text,ts,stale,pinned) VALUES(?,'/form','rule',?,'2026-01-01',?,?)",
            [(3, "Name is required", 0, 1), (7, "Speed is 0-130", 1, 0), (20, "Zone needs a region", 0, 0)],
        )
        old.execute("INSERT INTO pages(route) VALUES('/form')")
        old.execute(
            "INSERT INTO questions(id,page,text,status,answer) VALUES(3,'/form','Is 0 a valid speed?','resolved','No')"
        )
        old.commit()
        old.close()
        return Path(db)

    def backups(self, db):
        return sorted(db.parent.glob(f"{db.stem}-before-tenant-scope-*.db"))

    def test_an_old_database_gains_the_scope_and_its_rows_hold_for_every_tenant(self):
        db = self.old_db()
        self.con = core.connect()
        for table in ("facts", "questions"):
            self.assertIn("scope", {r[1] for r in self.con.execute(f"PRAGMA table_info({table})")})
        rows = self.con.execute("SELECT id, stale, pinned, scope FROM facts ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(3, 0, 1, None), (7, 1, 0, None), (20, 0, 0, None)])
        self.assertEqual([tuple(r) for r in self.con.execute("SELECT id, scope FROM questions")], [(3, None)])
        # the search index still points at the same rows, and a new fact reaches it
        self.assertEqual(
            [r[0] for r in self.con.execute("SELECT rowid FROM facts_fts WHERE facts_fts MATCH 'speeds'")], [7]
        )
        fid = memory.remember(self.con, "/form", "rule", "Speed is 0-130", tenant="Tenant B")
        self.assertGreater(fid, 20)
        self.assertEqual(
            sorted(r[0] for r in self.con.execute("SELECT rowid FROM facts_fts WHERE facts_fts MATCH 'speed'")),
            [7, fid],
        )
        # the upgrade is one-way: a copy of the DB as it was is kept beside it, once
        (copy,) = self.backups(db)
        old = sqlite3.connect(copy)
        self.assertNotIn("scope", {r[1] for r in old.execute("PRAGMA table_info(facts)")})
        self.assertEqual(old.execute("SELECT count(*) FROM facts").fetchone()[0], 3)
        old.close()
        self.con.close()
        self.con = core.connect()  # upgraded once: the next open finds nothing to do, and copies nothing
        self.assertEqual(self.con.execute("SELECT count(*) FROM facts").fetchone()[0], 4)
        self.assertEqual(len(self.backups(db)), 1)

    def test_an_upgrade_that_fails_after_the_drop_leaves_the_old_table(self):
        db = self.old_db()

        class Failing(core.Connection):
            def execute(self, sql, *args):
                if sql.startswith("ALTER TABLE facts_scoped RENAME"):
                    raise sqlite3.OperationalError("disk I/O error")
                return super().execute(sql, *args)

        import gc
        import warnings

        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always", ResourceWarning)
            with mock.patch.object(core, "Connection", Failing), self.assertRaises(sqlite3.OperationalError):
                core.connect()
            gc.collect()  # found by CI on 3.15: the failed upgrade left its connection open, warned in a later test
        self.assertEqual([str(w.message) for w in seen if w.category is ResourceWarning], [])
        raw = sqlite3.connect(db)
        self.assertNotIn("scope", {r[1] for r in raw.execute("PRAGMA table_info(facts)")})
        self.assertEqual([r[0] for r in raw.execute("SELECT id FROM facts ORDER BY id")], [3, 7, 20])
        self.assertEqual(raw.execute("SELECT count(*) FROM sqlite_master WHERE name='facts_scoped'").fetchone()[0], 0)
        raw.close()
        self.con = core.connect()  # the next open upgrades it
        self.assertEqual(
            [r[0] for r in self.con.execute("SELECT id FROM facts WHERE scope IS NULL ORDER BY id")], [3, 7, 20]
        )

    def test_a_read_only_reader_of_a_db_not_yet_upgraded_keeps_its_memory(self):
        """trace-context and the other connect_ro readers open the DB without upgrading it: no `scope` column yet means
        every row holds for every tenant, never a failed read that leaves memory out."""
        self.old_db()
        ro = core.connect_ro()
        try:
            ctx = memory.ticket_context(ro, "Speed on /form: is 0 a valid speed?")
        finally:
            ro.close()
        self.assertTrue(any("Speed is 0-130" in x for x in ctx["relevant_facts"]), ctx)
        self.assertIn("Is 0 a valid speed? → No", ctx["decisions"])
        self.con = core.connect()

    def test_one_text_is_kept_once_per_scope(self):
        a = memory.remember(self.con, "/form", "rule", "Limit is 5")
        b = memory.remember(self.con, "/form", "rule", "Limit is 5", tenant="Tenant A")
        c = memory.remember(self.con, "/form", "rule", "Limit is 5", tenant="Tenant B")
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual(memory.remember(self.con, "/form", "rule", "Limit is 5", tenant="Tenant A"), b)  # the same row
        self.assertEqual(memory.remember(self.con, "/form", "rule", "Limit is 5"), a)
        rows = self.con.execute("SELECT scope FROM facts ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], [None, "Tenant A", "Tenant B"])

    def test_a_tenant_is_one_tenant_whatever_its_case(self):
        b = memory.remember(self.con, "/form", "rule", "Limit is 5", tenant="Tenant B")
        self.assertEqual(memory.remember(self.con, "/form", "rule", "Limit is 5", tenant="  tenant  b "), b)
        memory.remember(self.con, "/form", "rule", "Limit is 9", tenant="TENANT B")
        self.assertEqual({r[0] for r in self.con.execute("SELECT scope FROM facts")}, {"Tenant B"})  # first spelling

    def test_remember_and_answer_take_a_tenant(self):
        code, out, err = qa_mem("remember", "/form", "rule", "Limit is 5", "--tenant", "Tenant  B")
        self.assertEqual(code, 0, err)
        self.assertIn("for tenant Tenant B", out)
        self.assertEqual(self.con.execute("SELECT scope FROM facts").fetchone()[0], "Tenant B")
        ingest.ingest_plan(self.con, {"questions": ["Is 0 valid?", "Is 131 valid?"]}, "2026-12-04T10:00:00Z")
        qid = self.con.execute("SELECT id FROM questions WHERE text='Is 0 valid?'").fetchone()[0]
        code, out, err = qa_mem("answer", str(qid), "No,", "not", "here", "--tenant", "tenant b")
        self.assertEqual(code, 0, err)
        self.assertIn("for tenant Tenant B", out)
        row = self.con.execute("SELECT status, answer, scope FROM questions WHERE id=?", (qid,)).fetchone()
        self.assertEqual(tuple(row), ("resolved", "No, not here", "Tenant B"))
        other = self.con.execute("SELECT id FROM questions WHERE text='Is 131 valid?'").fetchone()[0]
        self.assertEqual(qa_mem("answer", str(other), "No")[0], 0)  # no --tenant: every tenant
        self.assertIsNone(self.con.execute("SELECT scope FROM questions WHERE id=?", (other,)).fetchone()[0])
        self.assertIn("[tenant: Tenant B]", qa_mem("questions", "all")[1])

    def test_search_and_prep_label_a_scoped_fact_and_decision(self):  # a planner reads every tenant's, labelled
        fid = memory.remember(self.con, "/form", "rule", "Speed limit is 90", tenant="Tenant B")
        q = {"text": "Is the speed limit 90?", "status": "resolved", "answer": "Yes", "scope": "Tenant B"}
        ingest.ingest_plan(self.con, {"questions": [q]}, "2026-12-04T10:00:00Z")
        # with its id: a fact a card hides (another tenant's) is found here to forget
        self.assertIn(f"/form [rule] #{fid} [tenant: Tenant B] Speed limit is 90", memory.search(self.con, "speed"))
        ctx = memory.ticket_context(self.con, "The speed limit on the form")
        self.assertTrue(any("[tenant: Tenant B] Speed limit is 90" in x for x in ctx["relevant_facts"]), ctx)
        self.assertIn("[tenant: Tenant B] Is the speed limit 90? → Yes", ctx["decisions"])

    def test_a_plan_question_with_a_scope_is_its_own_decision(self):
        q = {"text": "Is 0 valid?", "status": "resolved", "answer": "Yes"}
        plan = {"questions": [q, {**q, "answer": "No", "scope": "Tenant B"}]}
        ingest.ingest_plan(self.con, plan, "2026-12-04T10:00:00Z")
        rows = self.con.execute("SELECT answer, scope FROM questions ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("Yes", None), ("No", "Tenant B")])
        # an answer with a scope another row of the same text already has is refused, the question left open
        ingest.ingest_plan(self.con, {"questions": [{"text": "Is 131 valid?", "scope": "Tenant B"}]}, "2026-12-04")
        ingest.ingest_plan(self.con, {"questions": ["Is 131 valid?"]}, "2026-12-04")
        qid = self.con.execute("SELECT id FROM questions WHERE text='Is 131 valid?' AND scope IS NULL").fetchone()[0]
        code, out, err = qa_mem("answer", str(qid), "No", "--tenant", "Tenant B")
        self.assertEqual(code, 2, out)
        self.assertIn("already", err)
        self.assertEqual(self.con.execute("SELECT status FROM questions WHERE id=?", (qid,)).fetchone()[0], "open")

    def test_a_question_asked_again_after_its_answer_for_the_tenant_stays_answered(self):
        """After `answer --tenant B`, a run on B (or a plan, B being the last tenant) that asks the same question with
        no tenant adds no open row beside the decision on B's card."""
        ingest.ingest_plan(self.con, {"questions": ["Is 0 valid?"]}, "2026-12-04T10:00:00Z")
        qid = self.con.execute("SELECT id FROM questions").fetchone()[0]
        memory.answer(self.con, qid, "No", tenant="Tenant B")
        r = {**run(), "env": {"tenant": "tenant b"}, "questions": ["Is 0 valid?"]}
        ingest.ingest(self.con, r, "2026-12-04T11:00:00Z")
        ingest.ingest_plan(self.con, {"questions": ["Is 0 valid?"]}, "2026-12-04T12:00:00Z")
        self.assertEqual(self.con.execute("SELECT count(*) FROM questions").fetchone()[0], 1)
        c = cards.card(self.con, "/form")
        self.assertIn("- [tenant: Tenant B] Is 0 valid? → No", c)
        self.assertNotIn("OPEN QUESTIONS", c)
        # on another tenant the question is still open there
        ingest.ingest(self.con, {**r, "env": {"tenant": "Tenant A"}}, "2026-12-04T13:00:00Z")
        self.assertEqual(
            [tuple(x) for x in self.con.execute("SELECT status, scope FROM questions ORDER BY id")],
            [("resolved", "Tenant B"), ("open", None)],
        )

    def test_build_scoped_re_remember_and_memory_cli_edge_cases(self):
        """#150, #151(1)-(3): re-remembering --build-scoped restamps build; bad/huge/non-ASCII ids return usage rc 2;
        empty answer is refused; forget page checks existence before open bugs."""
        # #150: re-remembering a --build-scoped fact ties it to the current build so stale <same build> keeps it fresh
        self.assertEqual(qa_mem("remember", "/zones", "rule", "scoped build", "--build-scoped")[0], 0)
        self.assertEqual(qa_mem("stale", "2.0")[0], 0)
        self.assertEqual(self.con.execute("SELECT stale FROM facts WHERE text='scoped build'").fetchone()[0], 1)
        self.assertEqual(qa_mem("remember", "/zones", "rule", "scoped build", "--build-scoped")[0], 0)
        self.assertEqual(
            tuple(self.con.execute("SELECT build, stale FROM facts WHERE text='scoped build'").fetchone()),
            ("2.0", 0),
        )
        self.assertEqual(qa_mem("stale", "2.0")[0], 0)
        self.assertEqual(self.con.execute("SELECT stale FROM facts WHERE text='scoped build'").fetchone()[0], 0)

        # #151(1): superscript digits, oversized ints, and Arabic-Indic digits return exit 2 (no traceback / silent parse)
        ingest.ingest_plan(self.con, {"questions": ["Q1?", "Q2?", "Q3?"]}, "2026-12-04T10:00:00Z")
        for bad_args in (
            ("forget", "fact", "\u00b2"),
            ("answer", "\u00b2", "yes"),
            ("forget", "fact", "99999999999999999999999"),
            ("forget", "question", "\u0663"),
            ("signals", "ignore", "\u00b2"),
        ):
            self.assertEqual(qa_mem(*bad_args)[0], 2, bad_args)
        self.assertEqual(self.con.execute("SELECT count(*) FROM questions").fetchone()[0], 3)

        # #151(2): empty answer is refused and leaves question open
        qid = self.con.execute("SELECT id FROM questions ORDER BY id LIMIT 1").fetchone()[0]
        self.assertEqual(qa_mem("answer", str(qid), "")[0], 2)
        self.assertEqual(qa_mem("answer", str(qid), "   ")[0], 2)
        self.assertEqual(self.con.execute("SELECT status FROM questions WHERE id=?", (qid,)).fetchone()[0], "open")

        # #151(3): forget page reports "no page" when page is already gone even if its historical open bugs remain
        ingest.ingest(self.con, run(route="/zones", bugs=[{"route": "/zones", "title": "b", "symptom": "s"}]))
        self.assertEqual(qa_mem("forget", "page", "/zones", "--force")[0], 0)
        rc, out, _ = qa_mem("forget", "page", "/zones")
        self.assertEqual(rc, 1)
        self.assertIn("no page /zones", out)
        self.assertNotIn("open bug", out)


if __name__ == "__main__":
    unittest.main()
