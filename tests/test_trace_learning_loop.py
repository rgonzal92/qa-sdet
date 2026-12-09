"""What a plan or a saved trace recorded about a component comes back to the next planner and the explorer: found from
the page a hint or consumer names and by the hint's own words, cut only with a mark, matched to a case by its name
however it is spelled, and judged addressed by the plan lint only by what speaks of it."""

import json
import unittest

from support import Base, MemBase, cli, core, git_repo

from qa_sdet import brief as briefs
from qa_sdet import cards, trace_memory

A, B, C = "/devices/:id/commands", "/devices/:id/programs", "/devices/:id/schedule"
APP = {
    "src/components/SendCommandDialog.tsx": "export const SendCommandDialog = () => sendCommand();\n",
    "src/api/commandApi.ts": "export const sendCommand = () => fetch('/api/commands');\n",
    "src/pages/DeviceCommands.tsx": "import { SendCommandDialog } from '../components/SendCommandDialog';\n",
    "src/pages/DevicePrograms.tsx": "export const DevicePrograms = () => 1;\n",
    "src/pages/DeviceSchedule.tsx": "export const DeviceSchedule = () => 2;\n",
    "src/util/format.ts": "export const fmt = String;\n",
}
PRECOND = "Program N has a non-zero cycle length on the Programs page; read it there before sending"


def profile_plan(repo, key="PROJ-1", **comp):
    return {
        "kind": "analysis",
        "created": core.now(),
        "tickets": [{"key": key, "summary": "Action dialog sends a live command"}],
        "cases": [],
        "impact_map": [],
        "source_analysis": {
            "summary": "The action dialog on the device commands page sends a live command.",
            "files": [{"repo": str(repo), "src": "src/pages/DeviceCommands.tsx"}],
            "components": [
                {
                    "component": "Send command dialog",
                    "route": A,
                    "mechanics": ["Posts op run-program with the number to the device commands endpoint"],
                    "preconditions": [PRECOND],
                    "compatibility": ["Only firmware 3.1+ controllers accept it"],
                    "files": [
                        {"repo": str(repo), "src": "src/components/SendCommandDialog.tsx"},
                        {"repo": str(repo), "src": "src/api/commandApi.ts"},
                    ],
                    **comp,
                }
            ],
        },
    }


class Retrieval(MemBase):
    def setUp(self):
        super().setUp()
        self.repo = git_repo(self.t / "app", APP)
        self.config(sourcePaths=[str(self.repo)])

    def ingest(self, plan, name="tickets/PROJ-1-dialog"):
        self.rundir(name, plan=plan)
        rc, _, err = cli("ingest", str(self.home))
        self.assertEqual(rc, 0, err)

    def prep(self, query):
        rc, out, err = cli("prep", str(self.proj), "--query", query)
        self.assertEqual(rc, 0, err)
        return json.loads(out)["source"]

    def test_prep_finds_a_prior_trace_by_the_words_of_its_component_precondition(self):
        """Ticket 2 names the saved precondition's own words ('cycle length'): qa-mem search finds the hint, prep's
        prior_traces does not, because it scores only title, routes, summary and flow."""
        self.ingest(profile_plan(self.repo))
        rc, out, _ = cli("search", "cycle", "length")
        self.assertIn("cycle length", out)  # memory has it
        prior = self.prep("cycle length must not be zero")["prior_traces"]
        self.assertEqual(
            len(prior), 1, "the trace whose precondition says 'cycle length' is not offered to the planner"
        )

    def test_prep_for_a_hint_page_finds_the_trace_saved_with_that_hint(self):
        """trace-save with a precondition hint on page B and a consumer on page C: page B's card shows the hint, but
        prior_traces for page B (or C) finds nothing, since only the payload's `routes` are matched."""
        rc, out, err = cli(
            "trace-save",
            str(self.proj),
            json.dumps(
                {
                    "title": "Run command",
                    "summary": "The action dialog sends a live command.",
                    "routes": [A],
                    "files": [{"repo": str(self.repo), "src": "src/components/SendCommandDialog.tsx"}],
                    "hints": [{"page": B, "kind": "precondition", "text": "A zero cycle length row makes run a no-op"}],
                    "consumers": [{"area": "Schedule", "route": C, "relationship": "selects the same numbers"}],
                }
            ),
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("zero cycle length", cards.card(self.con, B))  # the card of page B has it
        for page in (B, C):
            with self.subTest(page):
                self.assertTrue(
                    trace_memory.prior_traces(self.con, [], [page]), f"prior_traces for {page} misses the trace"
                )
                rc, out, err = cli("traces", page, "--json")  # and `qa-mem traces <page>` lists it
                self.assertEqual((rc, len(json.loads(out))), (0, 1), err)


class SaveShapes(MemBase):
    """`qa-mem trace-save` keeps a trace however the agent names its files. Found in a live trace: it named them some
    other way than `{"repo", "src"}`, nothing was stored, and it went on: what it had learned was lost."""

    def setUp(self):
        super().setUp()
        self.repo = git_repo(self.t / "app", APP)
        self.config(sourcePaths=[str(self.repo)])
        self.rel = "src/api/commandApi.ts"

    def save(self, files):
        trace = {"title": "Send command", "summary": "The dialog sends a live command.", "routes": [A], "files": files}
        rc, out, err = cli("trace-save", str(self.proj), json.dumps(trace))
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_a_file_is_placed_by_its_absolute_path_its_repos_folder_name_or_a_path_key(self):
        full = str(self.repo / self.rel)
        for files in (
            [full],
            [{"src": full}],
            [{"file": full + ":12"}],
            [{"repo": str(self.repo), "src": full}],
            [{"repo": self.repo.name, "src": self.rel}],
            [{"repo": str(self.repo), "path": self.rel}],
        ):
            with self.subTest(files=files):
                res = self.save(files)
                self.assertEqual((res.get("stored"), res.get("files")), (True, 1), res)
                rc, out, err = cli("traces", A, "--json")
                kept = json.loads(out)[0]["files"]
                self.assertEqual([(f["repo"], f["src"]) for f in kept], [(str(self.repo), self.rel)], err)

    def test_an_absolute_path_in_a_repository_no_config_names_is_placed_in_its_git_repository(self):
        other = git_repo(self.t / "other", {"api/Rule.cs": "class Rule {}\n"})
        res = self.save([str(other / "api/Rule.cs")])
        self.assertEqual((res.get("stored"), res.get("files")), (True, 1), res)

    def test_a_link_a_file_outside_a_repository_and_another_repos_file_are_still_refused(self):
        (self.repo / "linked.ts").symlink_to(self.repo / self.rel)
        loose = self.t / "loose.ts"
        loose.write_text("export const x = 1;\n")
        for files in (
            [str(self.repo / "linked.ts")],  # a link is never followed
            [str(loose)],  # in no repository
            [{"repo": str(self.repo), "src": str(loose)}],  # not inside the repository it names
        ):
            with self.subTest(files=files):
                res = self.save(files)
                self.assertEqual((res.get("stored"), res.get("reason")), (False, "no valid source files anchored"), res)
                self.assertIn('{"repo"', res.get("fix", ""), res)  # and says how to name a file


class SilentCuts(MemBase):
    def setUp(self):
        super().setUp()
        self.repo = git_repo(self.t / "app", APP)

    def test_a_long_component_precondition_is_never_cut_without_a_mark(self):
        long = "Program N must have a non-zero cycle length on the Programs page; " * 9 + "LAST CLAUSE"
        res = trace_memory.ingest_plan_trace(
            self.con, profile_plan(self.repo, preconditions=[long]), core.now(), fallback_repos=[str(self.repo)]
        )
        self.assertTrue(res["stored"])
        [text] = [r[0] for r in self.con.execute("SELECT text FROM trace_hints WHERE kind='precondition'")]
        self.assertTrue(text.endswith("LAST CLAUSE") or text.endswith("…"), f"cut silently: ...{text[-40:]!r}")

    def test_prior_traces_says_how_many_hints_it_left_out(self):
        comps = [
            {
                "component": f"Widget {i}",
                "route": A,
                "preconditions": [f"Widget {i} precondition"],
                "compatibility": [f"Widget {i} needs firmware {i}.0"],
                "files": [{"repo": str(self.repo), "src": "src/components/SendCommandDialog.tsx"}],
            }
            for i in range(5)
        ]
        plan = profile_plan(self.repo)
        plan["source_analysis"]["components"] = comps
        self.assertTrue(trace_memory.ingest_plan_trace(self.con, plan, core.now(), [str(self.repo)])["stored"])
        [t] = trace_memory.prior_traces(self.con, ["dialog"], [A])
        stored = self.con.execute("SELECT count(*) FROM trace_hints").fetchone()[0]
        self.assertEqual(stored, 10)
        self.assertTrue(
            len(t["hints"]) == stored or any("omitted" in k for k in t),
            f"{len(t['hints'])} of {stored} hints shown, no count of the rest: {sorted(t)}",
        )


class ComponentPreconditionLint(Base):
    def lint(self, preconds, live_checks=(), test_data=()):
        plan = {
            "kind": "plan",
            "created": core.now(),
            "tickets": [{"key": "PROJ-3", "summary": "Send", "plan": {"test_data": list(test_data)}}],
            "cases": [
                {
                    "id": "TC-1",
                    "ticket": "PROJ-3",
                    "title": "Send command",
                    "route": A,
                    "priority": "High",
                    "steps": ["Open Send command"],
                    "expected": "Sent",
                    "live_checks": list(live_checks),
                }
            ],
            "source_analysis": {
                "summary": "s",
                "components": [{"component": "Send command dialog", "route": A, "preconditions": preconds}],
            },
        }
        d = self.rundir("tickets/PROJ-3-lint", plan=plan)
        rc, out, err = cli("plan-lint", str(d), "--json")
        self.assertEqual(rc, 0, err)
        [c] = json.loads(out)["component_checks"]
        return c["unaddressed_preconditions"]

    def test_a_state_starting_with_an_instruction_word_is_still_flagged(self):
        states = ["Type 2 controllers only: firmware 3.1 or later", "Open alarms must be cleared before sending"]
        self.assertEqual(self.lint(states), states)

    def test_an_instruction_worded_mid_sentence_is_not_flagged(self):
        self.assertEqual(self.lint(["The dialog must be cancelled without saving", "Device must be picked first"]), [])

    def test_two_coincidental_words_in_test_data_do_not_address_a_precondition(self):
        p = "Device firmware must report run-program support (3.1 or later) for program commands"
        self.assertEqual(self.lint([p], test_data=["Device 1042 with program 3"]), [p])

    def test_a_live_check_worded_in_the_plural_addresses_the_precondition(self):
        lc = {"route": B, "check": "Programs table: row 3 cycle column", "expect": "greater than 0 s"}
        self.assertEqual(self.lint(["Program 3 has a non-zero cycle length"], live_checks=[lc]), [])


class BriefProfile(Base):
    def brief(self, plan, case, page):
        con = core.connect()
        try:
            run = self.home / "tickets" / "PROJ-1-dialog"
            run.mkdir(parents=True, exist_ok=True)
            job = briefs.Job(
                con=con, cfg={"qaBaseUrl": "https://qa.example.com"}, plan=plan, run=run, order=briefs.Order(),
                mode="ticket", page=page, routes=(page,), target="https://qa.example.com" + page, slug="p", used=[],
                run_id="ticket-p-1", earlier=None, done={}, given=[case], held=[],
            )  # fmt: skip
            return "\n".join(briefs.lines(job))
        finally:
            con.close()

    def test_the_profile_cap_says_what_it_left_out(self):
        comps = [
            {"component": f"Comp{i}", "route": A, "preconditions": [f"Precondition {i} " + "state " * 50]}
            for i in range(6)
        ] + [{"component": "Tiny", "route": A, "preconditions": ["Program N configured"]}]
        case = {"id": "TC-1", "route": A, "title": "Send"}
        text = self.brief({"kind": "ticket", "cases": [case], "source_analysis": {"components": comps}}, case, A)
        profile = text.split(briefs.PROFILE_HEADER + "\n", 1)[1]
        self.assertTrue("Tiny" in profile or "more" in profile, "components cut from the brief without a word")

    def test_an_unrouted_component_matches_a_case_title_spelled_differently(self):
        comp = {"component": "SendCommandDialog", "preconditions": ["Program N configured"]}
        a = {"id": "TC-1", "route": A, "title": "Send command dialog runs program 3"}
        b = {"id": "TC-2", "route": B, "title": "Cycle length edits"}
        plan = {"kind": "ticket", "cases": [a, b], "source_analysis": {"components": [comp]}}
        self.assertIn(briefs.PROFILE_HEADER, self.brief(plan, a, A))


if __name__ == "__main__":
    unittest.main()
