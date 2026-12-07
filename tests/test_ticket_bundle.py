"""The ticket bundle (lib/qa_sdet/ticket_bundle.py): the steps `qa-mem prep` and `qa-mem trace-context` share, done
once (the project and config, the AC field check, Jira and the source folders read at once, the rules, memory's ticket
context, the scrub), every block either prints with its cap in one table, and prep's size event in the plugin log."""

import json
import sqlite3
import subprocess
import threading
from unittest import mock

from support import PLAN1, RUN1, Base, cli, core, done, fake_acli, git, git_repo, run

from qa_sdet import bug_memory, codemap, ingest, jira, memory, plugin_log, ticket_bundle, workspace

REAL_RUN = subprocess.run
BEARER = "Bearer abc123abc123abc123"  # synthetic: low entropy, shaped only for scrub's bearer rule


def acli(views, comments=None, calls=None, barrier=None):
    """A fake read-only acli behind jira's seam: `workitem view <KEY>` answers from views[KEY], `comment list --key
    <KEY>` from comments[KEY] (default: none); `barrier`: each call waits at it; any other acli call fails the test."""

    def reply(argv, **kw):
        if argv[0] == "git":
            return REAL_RUN(argv, **kw)
        if calls is not None:
            calls.append(list(argv))
        if barrier is not None:
            barrier.wait()
        if argv[1:4] == ["jira", "workitem", "view"]:
            return views.get(argv[4]) or done(1, err=f"{argv[4]} not found")
        if argv[1:5] == ["jira", "workitem", "comment", "list"]:
            return (comments or {}).get(argv[argv.index("--key") + 1], done(0, out="[]"))
        raise AssertionError(f"the bundle sent an acli call it should not: {argv}")

    return reply


def view(key, **fields):
    return done(0, out=json.dumps({"key": key, "fields": fields}))


class Gather(Base):
    """`ticket_bundle.gather`: the shared steps, tested here once for both commands."""

    def ask(self, *ticket_args, query="", repos=()):
        return ticket_bundle.Ask(project=str(self.proj), ticket_args=list(ticket_args), query=query, repos=list(repos))

    def test_jira_the_source_folders_and_the_callers_own_read_overlap_and_the_db_is_read_on_this_thread(self):
        self.config(jiraKeyPrefix="PROJ", sourcePaths=[str(self.t / "gone-src")])
        web = git_repo(self.t / "web", {"src/a.js": "x"})
        (self.proj / "qa-rules.md").write_text("never mutate prod\n")
        barrier = threading.Barrier(3, timeout=5)  # the ticket's view, the folders and the caller's read: together
        main = {}
        real_codemap_repos, real_discover = codemap.codemap_repos, ticket_bundle.discover_repos

        def wrapped_codemap_repos(con):
            main["codemap_repos"] = threading.current_thread() is threading.main_thread()
            return real_codemap_repos(con)

        def wrapped_discover(*args, **kwargs):
            barrier.wait()
            return real_discover(*args, **kwargs)

        def meanwhile(proj, keys):
            main["meanwhile"] = threading.current_thread() is threading.main_thread()
            barrier.wait()
            return (proj, keys)

        def synced(argv, **kw):
            if argv[0] != "git" and argv[1:4] == ["jira", "workitem", "view"]:
                barrier.wait()
            return acli({"PROJ-1": view("PROJ-1", summary="Zones end date")})(argv, **kw)

        con = core.connect()
        try:
            with (
                fake_acli(synced),
                mock.patch.object(codemap, "codemap_repos", side_effect=wrapped_codemap_repos),
                mock.patch.object(ticket_bundle, "discover_repos", side_effect=wrapped_discover),
            ):
                got = ticket_bundle.gather(con, self.ask("1", repos=[str(web)]), meanwhile=meanwhile)
        finally:
            con.close()
        self.assertEqual(main, {"codemap_repos": True, "meanwhile": True})
        self.assertEqual(got.project, self.proj.resolve())
        self.assertEqual(got.keys, ["PROJ-1"])
        self.assertEqual(got.meanwhile, (self.proj.resolve(), ["PROJ-1"]))
        self.assertEqual([t["fields"]["summary"] for t in got.tickets], ["Zones end date"])
        self.assertEqual((got.acli, got.signed_out), ("/usr/bin/acli", ""))
        self.assertEqual([r["path"] for r in got.repos], [str(web), str(self.t / "gone-src"), str(self.proj.resolve())])
        self.assertEqual(len(got.repo_warnings), 1)
        self.assertIn("gone-src", got.repo_warnings[0])
        self.assertEqual(got.rules, "never mutate prod")

    def test_the_source_folders_are_read_at_once_in_the_order_they_were_named(self):
        r1 = git_repo(self.t / "r1", {"a.js": "1"})
        r2 = git_repo(self.t / "r2", {"b.js": "2"})
        r3 = git_repo(self.t / "r3", {"c.js": "3"})
        gone = self.t / "gone-repo"
        real_info = ticket_bundle.repo_info
        barrier = threading.Barrier(5, timeout=3)

        def synced_info(path, sources, rows=0):
            barrier.wait()
            return real_info(path, sources, rows)

        with mock.patch.object(ticket_bundle, "repo_info", side_effect=synced_info):
            repos, warnings = ticket_bundle.discover_repos(
                self.proj,
                {"sourcePaths": [str(r2), str(gone)]},
                [(str(r3), 7, True)],
                extra=[str(r1)],
            )
        self.assertEqual(
            [r["path"] for r in repos],
            [str(r1), str(r2), str(gone), str(r3), str(self.proj.resolve())],
        )
        self.assertEqual(repos[3]["codemap_rows"], 7)
        self.assertTrue(all(repos[i]["head"] for i in (0, 1, 3)))
        self.assertEqual(len(warnings), 1)
        self.assertIn(str(gone), warnings[0])

    def test_every_ticket_is_read_at_once_and_no_sign_in_state_is_asked(self):
        """Found by the perf plan: prep asked `acli jira auth status`, then each ticket's view and comments one after
        another. The four calls of two tickets are in flight together (the fake lets none through until all four
        are), and none asks for the sign-in state."""
        self.config(jiraKeyPrefix="PROJ")
        calls = []
        views = {k: view(k, summary=k) for k in ("PROJ-1", "PROJ-2")}
        with fake_acli(acli(views, calls=calls, barrier=threading.Barrier(4, timeout=10))):
            got = ticket_bundle.gather(None, self.ask("1", "2"))
        self.assertEqual([t["fields"]["summary"] for t in got.tickets], ["PROJ-1", "PROJ-2"])
        self.assertEqual(len(calls), 4)

    def test_the_ac_field_is_asked_for_only_as_a_custom_field_id(self):
        for field, kept in (("customfield_10042", "customfield_10042"), (" customfield_7 ", "customfield_7"),
                            ("Acceptance Criteria", ""), ("customfield_x", "")):  # fmt: skip
            with self.subTest(field=field):
                self.config(jiraKeyPrefix="PROJ", jiraAcField=field)
                calls = []
                with fake_acli(acli({"PROJ-1": view("PROJ-1", summary="S")}, calls=calls)):
                    got = ticket_bundle.gather(None, self.ask("1"))
                self.assertEqual(got.ac_field, kept)
                asked = next(c for c in calls if c[1:4] == ["jira", "workitem", "view"])
                self.assertEqual("customfield" in asked[asked.index("--fields") + 1], bool(kept))

    def test_no_ticket_or_no_acli_reads_no_jira_and_gives_the_rest(self):
        self.config(jiraKeyPrefix="PROJ")
        (self.proj / "qa-rules.md").write_text("read only\n")
        for args, installed in ((("1",), False), ((), True)):
            with self.subTest(args=args), fake_acli(installed=installed) as ran:
                got = ticket_bundle.gather(None, self.ask(*args, query="zones"), meanwhile=lambda p, k: "ran")
            self.assertEqual((got.acli, got.tickets, got.signed_out), (None, [], ""))
            self.assertEqual((got.rules, got.meanwhile, len(got.repos)), ("read only", "ran", 1))
            ran.assert_not_called()

    def test_a_signed_out_acli_is_said_once_and_gives_no_ticket(self):
        self.config(jiraKeyPrefix="PROJ")
        out = done(1, err="Error: you are not logged in; run acli jira auth login")
        with fake_acli(acli({"PROJ-1": out}, {"PROJ-1": out})):
            got = ticket_bundle.gather(None, self.ask("1"))
        self.assertIn("not logged in", got.signed_out)
        self.assertEqual(got.tickets, [])

    def test_a_mistyped_repo_or_key_fails_before_any_jira_call(self):
        self.config(jiraKeyPrefix="PROJ")
        for ask in (self.ask("1", repos=[str(self.t / "no-such")]), self.ask("bad!")):
            with self.subTest(ask=ask.ticket_args), fake_acli(acli({})) as ran:
                with self.assertRaises(core.BadInput):
                    ticket_bundle.gather(None, ask)
                ran.assert_not_called()

    def test_the_lookup_is_the_query_first_then_the_tickets_text(self):  # #60's named change
        """prep looked up the ticket's text first and trace-context the query first, so the same words could rank
        differently: both now look up one text, the user's own words first."""
        self.config(jiraKeyPrefix="PROJ")
        core.connect().close()
        said = jira.ticket_text([{"fields": {"summary": "Zones end date", "description": "On /zones"}}])
        looked_up = []
        real = memory.ticket_context

        def spy(con, text, *a, **kw):
            looked_up.append(text)
            return real(con, text, *a, **kw)

        replies = acli({"PROJ-1": view("PROJ-1", summary="Zones end date", description="On /zones")})
        with fake_acli(replies), mock.patch.object(memory, "ticket_context", side_effect=spy):
            self.assertEqual(cli("prep", str(self.proj), "1", "--query", "speed form")[0], 0)
            self.assertEqual(cli("trace-context", str(self.proj), "--tickets", "1", "--query", "speed form")[0], 0)
        self.assertEqual(looked_up, ["speed form\n" + said] * 2)

    def test_memorys_context_is_read_for_the_lookup_and_none_without_a_db_or_text(self):
        self.config(jiraKeyPrefix="PROJ")
        con = core.connect()
        ingest.ingest(con, {**run(), "target": "/zones", "pages": [{"route": "/zones", "name": "Zones"}]})
        try:
            with fake_acli(acli({})):
                got = ticket_bundle.gather(con, self.ask(query="on /zones"))
                self.assertEqual([r["route"] for r in got.context["candidate_routes"]], ["/zones"])
                self.assertEqual(ticket_bundle.gather(None, self.ask(query="on /zones")).context, {})
        finally:
            con.close()

    def test_a_lenient_db_read_that_fails_is_a_warning_and_a_strict_one_raises(self):
        self.config(jiraKeyPrefix="PROJ")
        core.connect().close()
        for broken in ("codemap_repos", "ticket_context"):
            mod = codemap if broken == "codemap_repos" else memory
            with self.subTest(broken=broken), fake_acli(acli({})):
                con = core.connect()
                try:
                    with mock.patch.object(mod, broken, side_effect=sqlite3.OperationalError("no such column")):
                        got = ticket_bundle.gather(con, self.ask(query="zones"), lenient=True)
                        self.assertEqual(len(got.db_warnings), 1)
                        self.assertIn("memory DB not readable (OperationalError: no such column)", got.db_warnings[0])
                        self.assertEqual(got.context, {})
                        with self.assertRaises(sqlite3.OperationalError):
                            ticket_bundle.gather(con, self.ask(query="zones"))
                finally:
                    con.close()

    def test_seal_scrubs_every_block(self):
        sealed = ticket_bundle.seal({"rules": f"Authorization: {BEARER}", "tickets": [{"comments": [BEARER]}]})
        self.assertNotIn("abc123abc123abc123", json.dumps(sealed))


class Blocks(Base):
    """`ticket_bundle.BLOCKS`: every block prep and trace-context print, and its cap, in one table."""

    def printed(self):
        """The top-level keys prep and trace-context print over the cases that print the most: a ticket with no run
        (the route and bug lists), a signed-out acli (acli_error), sibling commits, a description alone."""
        ws = self.t / "ws"
        api = git_repo(ws / "api", {"Z.cs": "class Z {}\n"})
        git(api, "commit", "-q", "--allow-empty", "-m", "PROJ-1 fix the zone end date")
        self.config(jiraKeyPrefix="PROJ", sourceRoots=[str(ws)])
        out = done(1, err="Error: you are not logged in; run acli jira auth login")
        seen = {"prep": set(), "trace-context": set()}
        for reply in (acli({"PROJ-1": view("PROJ-1", summary="Zones")}), acli({"PROJ-1": out}, {"PROJ-1": out})):
            with fake_acli(reply):
                for cmd, args in (
                    ("prep", ("1",)),
                    ("prep", ("--query", "zones")),
                    ("trace-context", ("--tickets", "1")),
                ):
                    code, said, err = cli(cmd, str(self.proj), *args)
                    self.assertEqual(code, 0, err)
                    seen[cmd] |= set(json.loads(said))
        self.rundir("tickets/PROJ-1-zones", plan=PLAN1, runs=[("form", RUN1)])
        with fake_acli(acli({"PROJ-1": view("PROJ-1", summary="Zones")})):
            seen["prep"] |= set(json.loads(cli("prep", str(self.proj), "1")[1]))
        return seen

    def test_every_block_either_command_prints_has_one_row_and_every_row_a_block(self):
        seen = self.printed()
        self.assertEqual(seen["prep"] | seen["trace-context"], set(ticket_bundle.BLOCKS))
        for name, row in ticket_bundle.BLOCKS.items():
            self.assertEqual(sorted(row.commands), sorted(c for c in seen if name in seen[c]), name)
            self.assertTrue(row.cap.strip(), f"{name}: say its cap, or that it has none")

    def test_a_cap_row_names_the_cap_its_module_holds(self):
        caps = {name: row.cap for name, row in ticket_bundle.BLOCKS.items()}
        self.assertIn(f"{jira.COMMENTS} comments", caps["tickets"])
        self.assertIn(f"{jira.COMMENT_CHARS:,} characters", caps["tickets"])
        self.assertIn(f"{ticket_bundle.MAX_CODEMAP_HITS} code-map hits", caps["source"])
        self.assertTrue(caps["routes"].startswith("none"), caps["routes"])  # prep's route list: no cap yet

    def test_the_guide_gives_the_caps_the_table_holds(self):
        from support import ROOT

        guide = (ROOT / "docs/GUIDE.md").read_text()
        caps = guide.split("- **Ticket bundle caps:**")[1].split("\n")[0]
        for said in (
            "`BLOCKS`",
            f"newest {jira.COMMENTS} comments",
            f"{jira.COMMENT_CHARS:,} characters",
            f"{workspace.RULES_CAP:,} characters of `qa-rules.md`",
            f"{memory.CANDIDATES} candidate routes",
            f"{memory.FACTS} facts",
            f"{memory.BUGS} bugs",
            f"{ticket_bundle.MAX_CODEMAP_HITS} code-map hits",
            f"newest {bug_memory.LISTING} bugs",
            "`routes`",
            "`bundle_size`",
        ):
            self.assertIn(said, caps)
        self.assertIn("ticket bundle", (ROOT / "GLOSSARY.md").read_text().lower())


class SizeEvent(Base):
    """prep's one `bundle_size` event: each block's bytes and the total, names and numbers only."""

    def test_prep_leaves_one_size_event_with_block_names_and_numbers_only(self):
        self.config(jiraKeyPrefix="PROJ")
        (self.proj / "qa-rules.md").write_text("never click Confirm\n")
        home = core.ensure_qa_out(self.proj)
        comments = {"PROJ-1": done(0, out=json.dumps([{"author": "Dev", "body": "Repro on the zebra page"}]))}
        with fake_acli(acli({"PROJ-1": view("PROJ-1", summary="Zones end date")}, comments)):
            code, out, err = cli("prep", str(self.proj), "1")
        self.assertEqual((code, err), (0, ""))
        events = [e for _, e in plugin_log.read_events(home)[0] if e["type"] == ticket_bundle.EVENT]
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual(set(e), {"ts", "v", "type", "blocks", "total", "parts"})
        printed = json.loads(out)
        self.assertEqual(list(e["blocks"]), list(printed))
        size_of = lambda v: len(json.dumps(v, indent=1, ensure_ascii=False).encode())
        for name, size in e["blocks"].items():
            self.assertEqual(size, size_of(printed[name]), name)
        # the two largest blocks on real tickets (source, context) also say their parts' bytes, so a cut is measured
        self.assertEqual(set(e["parts"]), set(ticket_bundle.PARTS) & {b for b in printed if printed[b]})
        for block, parts in e["parts"].items():
            self.assertEqual(parts, {k: size_of(v) for k, v in printed[block].items()}, block)
        self.assertEqual(e["total"], len(out.rstrip("\n").encode()))
        line = (home / plugin_log.LOG_NAME).read_text()
        for text in ("Zones end date", "zebra", "never click Confirm", "PROJ-1", str(self.proj)):
            self.assertNotIn(text, line)

    def test_every_part_prep_prints_in_source_and_context_is_listed(self):
        """PARTS is the digest's keep-list (ADR 0008): a part prep adds and PARTS lacks would go unmeasured."""
        self.config(jiraKeyPrefix="PROJ", sourceRoots=[str(self.proj)])
        core.ensure_qa_out(self.proj)
        with fake_acli(acli({"PROJ-1": view("PROJ-1", summary="Zones end date")})):
            code, out, err = cli("prep", str(self.proj), "1", "--query", "zones")
        self.assertEqual((code, err), (0, ""))
        printed = json.loads(out)
        for block, names in ticket_bundle.PARTS.items():
            self.assertLessEqual(set(printed.get(block) or {}), set(names), block)

    def test_no_qa_out_no_event_and_none_made(self):
        self.config(jiraKeyPrefix="PROJ")
        with fake_acli(acli({})):
            self.assertEqual(cli("prep", str(self.proj), "--query", "zones")[0], 0)
        self.assertFalse((self.proj / "qa-out").exists())

    def test_trace_context_writes_no_event(self):
        home = core.ensure_qa_out(self.proj)
        self.assertEqual(cli("trace-context", str(self.proj), "--query", "zones")[0], 0)
        self.assertEqual(plugin_log.read_events(home)[0], [])


class LookupWords(Base):
    """The words a lookup uses are cut from scrubbed text: a secret the scrub masks in a ticket or the query never
    reaches a `terms` list as a word, and the mask is no word either."""

    def test_a_masked_secret_is_in_no_terms_list(self):
        self.config(jiraKeyPrefix="PROJ")
        secret = BEARER.split()[1]
        desc = f"curl -H 'Authorization: {BEARER}' on /zones fails"
        for cmd, args in (("prep", ("1",)), ("trace-context", ("--tickets", "1"))):
            with self.subTest(cmd=cmd), fake_acli(acli({"PROJ-1": view("PROJ-1", summary="Zones", description=desc)})):
                code, out, err = cli(cmd, str(self.proj), *args, "--query", f"zones {BEARER}")
                self.assertEqual(code, 0, err)
                self.assertNotIn(secret, out)
                terms = [
                    t for block in json.loads(out).values() if isinstance(block, dict) for t in block.get("terms", [])
                ]
                self.assertIn("zones", terms)
                self.assertNotIn("redacted", terms)
