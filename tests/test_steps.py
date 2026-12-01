"""`qa-mem run-cases` (qa_sdet.steps): a ticket run's given cases from one step script, in one call. The tool runs the
steps, polls each check, saves a snapshot where a step failed and takes each case's image; the explorer judges. A fake
playwright-cli stands in for the browser and a fake clock for the time."""

import json
import shutil
import subprocess
import unittest
from unittest import mock

from test_evidence import white_png
from test_runfile import BASE, CFG, brief

from support import PLAN, Base, cli

from qa_sdet import core, crawl, steps

NOTHING = "MAY CHANGE: nothing (the user approved no change to the app's data)\n"
FRAMED = "locator('#prefs').contentFrame().getByLabel('Time zone')"
ROOT = "locator('#prefs').contentFrame().locator(':root')"


class Clock:
    """time.monotonic and time.sleep, without waiting: each sleep moves it on, as each browser call does."""

    def __init__(self):
        self.t, self.slept = 1000.0, []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


class Page:
    """playwright-cli as crawl.pw runs it for run-cases. texts: {locator: values read in turn, the last one stays};
    counts: {eval target: elements counted}; missing: locators that match nothing."""

    def __init__(self, clock, texts=None, counts=None, missing=(), box="10,10,40,20,200,120", is_open=True, cost=0.5):
        self.clock, self.texts, self.counts, self.missing = clock, texts or {}, counts or {}, set(missing)
        self.box, self.open, self.cost, self.url, self.calls = box, is_open, cost, "", []

    def __call__(self, args, timeout):
        self.calls.append(list(args))
        self.clock.t += self.cost
        if not self.open:
            return False, "### Error: The browser 'qa' is not open, please run open first"
        if args[0] == "goto":
            self.url = args[1]
            return True, "### Page"
        if args[0] == "snapshot":
            return True, f'### Page\n- Page URL: {self.url}\n### Snapshot\n```yaml\n- button "Save" [ref=e7]\n```\n'
        if args[0] == "screenshot":
            png = args[1].split("=", 1)[1]
            with open(png, "wb") as f:
                f.write(white_png(200, 120))
            return True, ""
        if args[:2] == ["--raw", "eval"]:
            js, target = args[2], (args[3] if len(args) > 3 else None)
            if js == "location.href":
                return True, json.dumps(self.url) + "\n"
            if target in self.missing:
                return False, f'### Error\n"{target}" does not match any elements.'
            if "const spec" in js:
                n = self.counts[target]
                answer = {"found": [0] if n else [], "invalid": [], "many": [0] if n > 1 else [], "counts": [n]}
                return True, json.dumps(json.dumps(answer)) + "\n"
            if "getBoundingClientRect" in js:
                answer = json.dumps({"box": self.box, "href": self.url})
                return (True, json.dumps(answer) + "\n") if self.box else (False, "### Error\nno box")
            values = self.texts[target]
            v = values.pop(0) if len(values) > 1 else values[0]
            return True, json.dumps(json.dumps({"v": v})) + "\n"
        if len(args) > 1 and args[1] in self.missing:
            return False, f'### Error\n"{args[1]}" does not match any elements.'
        return True, "### Ran Playwright code"

    def verbs(self):
        return [c[0] if c[0] != "--raw" else c[1] for c in self.calls]


class RunCasesBase(Base):
    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.d = self.rundir("2026-11-30-PROJ-1", plan=PLAN)
        brief(self.d, extra=NOTHING)
        self.clock = Clock()

    def run_cases(self, script, page=None, slug="form"):
        """(exit code, stdout + stderr, the fake page) of one run-cases call."""
        page = page or Page(self.clock)
        text = script if isinstance(script, str) else json.dumps(script)
        with mock.patch.object(crawl, "pw", side_effect=page), mock.patch.object(steps, "time", self.clock):
            code, out, err = cli("run-cases", str(self.d), "--slug", slug, "--steps", text)
        return code, out + err, page


class Refusals(RunCasesBase):
    """Nothing runs unless the script and the run allow it: no browser call at all on a refusal."""

    def refused(self, script, why, page=None):
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 2, out)
        self.assertIn(why, out)
        self.assertEqual(page.calls, [], out)

    def test_only_a_ticket_run(self):
        brief(self.d, mode="explore", extra=NOTHING)
        self.refused({"TC-1": [["click", "e1"]]}, "ticket")

    def test_only_when_the_run_may_change_nothing(self):
        brief(self.d, extra="MAY CHANGE (the user approved exactly these):\n- create a note named qa-sdet-1\n")
        self.refused({"TC-1": [["click", "e1"]]}, "MAY CHANGE")
        brief(self.d)  # no block at all: it promised nothing either way
        self.refused({"TC-1": [["click", "e1"]]}, "MAY CHANGE")

    def test_a_script_that_is_not_json_or_not_the_shape(self):
        self.refused("{'TC-1': []}", "not JSON")
        self.refused("[]", '{"TC-1": [step, ...]')
        self.refused({"TC-1": "click e1"}, "list of steps")
        self.refused({"TC-1": []}, "list of steps")
        self.refused({"TC-1": [7]}, "TC-1 step 1")

    def test_only_the_given_cases(self):
        self.refused({"TC-9": [["click", "e1"]]}, "TC-9")
        self.refused({"TC-3": [["click", "e1"]]}, "TC-3")  # given, but on another page

    def test_at_most_ten_cases_of_twenty_five_steps(self):
        plan = {**PLAN, "cases": [{**PLAN["cases"][0], "id": f"TC-{n}"} for n in range(1, 13)]}
        (self.d / ".data/plan.json").write_text(json.dumps(plan))
        self.refused({f"TC-{n}": [["reload"]] for n in range(1, 12)}, "at most 10 cases")
        self.refused({"TC-1": [["reload"]] * 26}, "at most 25 steps")

    def test_a_verb_outside_the_step_verbs(self):
        for step in (["eval", "1"], ["mousedown"], ["run-code", "x"], ["screenshot"], ["dialog-accept"], [""]):
            with self.subTest(step=step):
                self.refused({"TC-1": [step]}, "TC-1 step 1")

    def test_no_file_and_no_other_option(self):
        for step in (
            ["find", "Save", "--filename=/tmp/x.md"],
            ["find", "Save", "--filename", "/tmp/x.md"],
            ["click", "e1", "-s=other"],
            ["click", "e1", "--raw"],
            ["fill", "e1", "--", "x"],
        ):
            with self.subTest(step=step):
                self.refused({"TC-1": [step]}, "option")
        code, out, _ = self.run_cases(
            {"TC-1": [["click", "e1", "--modifiers", "Shift"], ["fill", "e2", "x", "--submit"]]}
        )
        self.assertEqual(code, 0, out)

    def test_a_word_no_command_line_can_carry_is_refused_before_anything_runs(self):
        """A NUL or a lone surrogate in a step is a ValueError from subprocess: a traceback in the middle of the call,
        the case's lines lost and the later cases never run."""
        for step in (
            ["fill", "e1", "a\x00b"],
            ["type", "x\ud800y"],
            {"check": "getByText('a\x00b')", "read": "text"},
            {"check": "getByText('x\udfffy')", "read": "text"},
        ):
            with self.subTest(step=step):
                texts = {step["check"]: ["x"]} if isinstance(step, dict) else {}
                self.refused({"TC-1": [step]}, "TC-1 step 1", Page(self.clock, texts=texts))

    def test_a_goto_stays_on_the_allowed_hosts(self):
        self.refused({"TC-1": [["goto", "https://evil.example/x"]]}, "allowedHosts")
        self.refused({"TC-1": [["goto", "/form"]]}, "allowedHosts")

    def test_a_check_says_what_it_reads(self):
        for check in (
            {"check": "e1"},
            {"check": "e1", "read": "colour"},
            {"check": "", "read": "text"},
            {"check": "--filename=/tmp/x", "read": "text"},
            {"check": "e1", "read": "text", "timeout": 9},
            {"check": "e1", "read": "text", "timeout": True},
            {"check": "e1", "read": "text", "expect": 3},
            {"check": "e1", "read": "visible", "expect": "yes"},
            {"check": "e1", "read": "count", "expect": "three"},
            {"check": "e1", "read": "text", "wait": 2},
            {"check": "getByRole('row').filter({ hasText: 'x' })", "read": "count"},  # a chain: no count here
        ):
            with self.subTest(check=check):
                self.refused({"TC-1": [check]}, "TC-1 step 1")

    def test_the_usage(self):
        code, out, err = cli("run-cases", str(self.d), "--slug", "form")
        self.assertEqual(code, 2)
        self.assertIn("--steps", err)


class Runs(RunCasesBase):
    def test_each_case_starts_at_the_target_and_ends_with_its_url_and_image(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved 130"]})
        script = {
            "TC-1": [["fill", "getByLabel('Speed')", "130"], ["press", "Enter"],
                     {"check": "getByRole('status')", "read": "text", "expect": "Saved"}],
            "TC-2": [["fill", "getByLabel('Speed')", "131"]],
        }  # fmt: skip
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        gotos = [c for c in page.calls if c[0] == "goto"]
        self.assertEqual(gotos, [["goto", f"{BASE}/form"]] * 2)
        self.assertEqual(page.calls[page.calls.index(gotos[0]) + 1], ["fill", "getByLabel('Speed')", "130"])
        self.assertIn("TC-1", out)
        self.assertIn("'Saved 130'", out)
        self.assertIn("match", out)
        self.assertIn(f"end: {BASE}/form", out)
        for cid in ("TC-1", "TC-2"):
            self.assertTrue((self.d / f"evidence/{cid}.png").is_file(), cid)
            self.assertIn(str(self.d / f"evidence/{cid}.png"), out)
        self.assertNotIn("run-form.json", [f.name for f in (self.d / ".data").iterdir()])  # the explorer records

    def test_a_check_polls_until_its_value_comes(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saving", "Saving", "Saved 130"]})
        code, out, page = self.run_cases(
            {"TC-1": [{"check": "getByRole('status')", "read": "text", "expect": "Saved"}]}, page
        )
        self.assertEqual(code, 0, out)
        self.assertIn("'Saved 130'", out)
        self.assertNotIn("NO MATCH", out)
        self.assertTrue(self.clock.slept and all(s <= steps.POLL for s in self.clock.slept), self.clock.slept)

    def test_a_text_check_waits_in_the_page_for_its_expected_text(self):
        """One eval reads the element every 100 ms in the page until the text comes or the check's time ends: no new
        playwright-cli process every POLL. The expected text enters the script as JSON data, the locator as the eval's
        target (never as code)."""
        page = Page(self.clock, texts={"getByRole('status')": ['Saved "1"']})
        code, out, page = self.run_cases(
            {"TC-1": [{"check": "getByRole('status')", "read": "text", "expect": 'Saved "1"', "timeout": 3}]}, page
        )
        self.assertEqual(code, 0, out)
        reads = [c for c in page.calls if c[:2] == ["--raw", "eval"] and "const read" in c[2]]
        self.assertEqual(len(reads), 1, page.calls)
        self.assertEqual(reads[0][3:], ["getByRole('status')"])
        js = reads[0][2]
        self.assertIn(json.dumps('Saved "1"'), js)
        self.assertIn("setTimeout(ok, 100)", js)
        self.assertNotIn("getByRole", js)
        self.assertRegex(js, r"Date\.now\(\) \+ (2[5-9]\d\d|3000)\b")  # the time the check has left, in ms

    @unittest.skipUnless(shutil.which("node"), "needs node to run the page's read")
    def test_the_page_read_waits_for_the_text_and_stops_when_the_element_leaves(self):
        def page_read(read, want, ms, el):
            js = f"const el = {el};\n({steps.read_js(read, want, ms)})(el).then(r => console.log(r))"
            out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
            return json.loads(out.stdout or "{}").get("v"), out.stderr

        # the text comes after ~300 ms: read in the same call
        later = "{isConnected: true, t0: Date.now(), get innerText() { return Date.now() - this.t0 > 300 ? 'Saved  130' : 'Saving'; }}"
        self.assertEqual(page_read("text", "Saved 130", 3000, later), ("Saved  130", ""))
        self.assertEqual(page_read("text", "Saved", 200, later), ("Saving", ""))  # its time is up first
        gone = "{isConnected: false, innerText: 'Saving'}"  # re-rendered: the next read finds the new element
        self.assertEqual(page_read("text", "Saved", 3000, gone), ("Saving", ""))
        self.assertEqual(page_read("value", "", 3000, "{isConnected: true, tagName: 'INPUT', value: ''}"), ("", ""))

    def test_a_count_is_read_once_a_call(self):
        """The crawl's count waits up to ~4 s in the page for a locator to appear; a count check polls itself."""
        page = Page(self.clock, counts={":root": 0})
        code, out, page = self.run_cases(
            {"TC-1": [{"check": "getByRole('link')", "read": "count", "timeout": 1}]}, page
        )
        self.assertEqual(code, 0, out)
        counted = [c for c in page.calls if c[:2] == ["--raw", "eval"] and "const spec" in c[2]]
        self.assertTrue(counted)
        self.assertTrue(all("setTimeout(ok, 300)" not in c[2] for c in counted))
        self.assertIn("setTimeout(ok, 300)", crawl.check_js([["css", "a"]], frame=True))  # the crawl's stays

    def test_the_first_case_skips_its_goto_when_the_page_is_already_there(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved"]})
        page.url = f"{BASE}/form"  # where page-start left it
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text"}], "TC-2": [["press", "Tab"]]}
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in page.calls if c[0] == "goto"], [["goto", f"{BASE}/form"]])  # TC-2's
        self.assertLess(page.calls.index(["goto", f"{BASE}/form"]), page.calls.index(["press", "Tab"]))

    def test_the_end_url_comes_with_the_box_of_the_last_checked_element(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved"]})
        code, out, page = self.run_cases({"TC-1": [{"check": "getByRole('status')", "read": "text"}]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn(f"end: {BASE}/form", out)
        hrefs = [k for k, c in enumerate(page.calls) if c[:3] == ["--raw", "eval", "location.href"]]
        self.assertEqual(len(hrefs), 1, page.calls)  # the start's alone: the end's came with the box
        self.assertLess(hrefs[0], page.calls.index(["goto", f"{BASE}/form"]), page.calls)

    def test_a_check_that_never_matches_stops_at_its_timeout_and_the_case_goes_on(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]})
        script = {
            "TC-1": [
                {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 2},
                ["press", "Escape"],
            ]
        }
        start = self.clock.t
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertIn("NO MATCH", out)
        self.assertIn("'Saving'", out)
        self.assertIn(["press", "Escape"], page.calls)  # a value is a result to judge, not a failed step
        reads = [c for c in page.calls if c[:2] == ["--raw", "eval"] and c[3:] == ["getByRole('status')"]]
        self.assertGreater(len(reads), 1)
        self.assertLess(sum(self.clock.slept), 2.0 + steps.POLL)
        self.assertLess(self.clock.t - start, 10)

    def test_an_empty_expected_text_is_an_empty_text_not_every_text(self):
        """`expect: ""` on a text check says the element holds no text: "contains the empty string" matched anything."""
        check = {"check": "getByRole('alert')", "read": "text", "expect": "", "timeout": 1}
        code, out, _ = self.run_cases(
            {"TC-1": [check]}, Page(self.clock, texts={"getByRole('alert')": ["Name is required"]})
        )
        self.assertEqual(code, 0, out)
        self.assertIn("NO MATCH", out)
        code, out, _ = self.run_cases({"TC-1": [check]}, Page(self.clock, texts={"getByRole('alert')": [""]}))
        self.assertIn("'' match", out)
        self.assertNotIn("NO MATCH", out)

    def test_visible_is_false_for_an_element_that_is_not_there(self):
        page = Page(self.clock, missing={"getByRole('dialog')"})
        code, out, _ = self.run_cases(
            {"TC-1": [{"check": "getByRole('dialog')", "read": "visible", "expect": "false"}]}, page
        )
        self.assertEqual(code, 0, out)
        self.assertIn("'false'", out)
        self.assertNotIn("NO MATCH", out)

    def test_count_reads_inside_the_frame_the_locator_names(self):
        page = Page(self.clock, counts={ROOT: 2, ":root": 5})
        script = {"TC-1": [{"check": "locator('#prefs').contentFrame().getByRole('option')", "read": "count", "expect": "2"},
                           {"check": "getByRole('link')", "read": "count"}]}  # fmt: skip
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        counted = [c for c in page.calls if c[:2] == ["--raw", "eval"] and "const spec" in c[2]]
        self.assertEqual([c[3] for c in counted], [ROOT, ":root"])
        self.assertIn('[["role", "option", null, false]]', counted[0][2])  # the locator after its frame
        self.assertIn("'2'", out)
        self.assertIn("'5'", out)

    def test_a_failing_step_stops_its_case_and_saves_a_snapshot(self):
        page = Page(self.clock, missing={"getByRole('button', { name: 'Go' })"})
        script = {
            "TC-1": [["click", "getByRole('button', { name: 'Go' })"], ["press", "Enter"]],
            "TC-2": [["press", "Tab"]],
        }
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        snap = self.d / "scratch/TC-1-fail.yml"
        self.assertIn("does not match any elements", out)
        self.assertIn("step 1", out)
        self.assertIn(str(snap), out)
        self.assertIn('button "Save"', snap.read_text())
        self.assertNotIn(["press", "Enter"], page.calls)  # the rest of that case
        self.assertIn(["press", "Tab"], page.calls)  # the next case runs
        self.assertTrue((self.d / "evidence/TC-1.png").is_file())  # the screen as it stopped

    def test_the_label_of_a_stopped_case_names_its_step_whole_even_with_a_colon_in_it(self):
        locator = "getByLabel('Time: ')"
        script = {"TC-1": [["fill", locator, "x"]]}
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, _ = self.run_cases(script, Page(self.clock, missing={locator}))
        self.assertEqual(code, 0, out)
        self.assertEqual(drawn.call_args.args[2], f"TC-1: stopped, step 1 fill {locator} x")

    def test_a_text_check_whose_element_never_comes_is_a_failed_step(self):
        page = Page(self.clock, missing={"getByRole('status')"})
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text", "timeout": 1}, ["press", "Enter"]]}
        code, out, page = self.run_cases(script, page)
        self.assertIn("does not match any elements", out)
        self.assertNotIn(["press", "Enter"], page.calls)
        self.assertTrue((self.d / "scratch/TC-1-fail.yml").is_file())

    def test_the_image_boxes_the_last_checked_element_or_is_taken_plain(self):
        texts = {"getByRole('status')": ["Saved"], FRAMED: ["UTC"]}
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text"}],
                  "TC-2": [{"check": FRAMED, "read": "value"}]}  # fmt: skip
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, Page(self.clock, texts=texts, box="10,10,40,20,200,120"))
        self.assertEqual(code, 0, out)
        boxes = [c.args[1] for c in drawn.call_args_list]
        self.assertEqual(boxes[0], [(10, 10, 40, 20)])
        self.assertEqual(boxes[1], [(20, 20, 40, 20)])  # the frame's own place added: its box answers 10,10 too
        frame_box = [c for c in page.calls if c[:2] == ["--raw", "eval"] and c[3:] == ["locator('#prefs')"]]
        self.assertEqual(len(frame_box), 1)
        self.assertIn("TC-1", drawn.call_args_list[0].args[2])
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:  # no box: a caption alone
            code, out, page = self.run_cases(script, Page(self.clock, texts=texts, box=""))
        self.assertEqual(code, 0, out)
        self.assertEqual([c.args[1] for c in drawn.call_args_list], [[], []])
        self.assertTrue((self.d / "evidence/TC-2.png").is_file())

    def test_the_call_keeps_under_its_time_cap_and_names_the_cases_not_reached(self):
        page = Page(self.clock, cost=steps.BUDGET / 3)
        code, out, page = self.run_cases({"TC-1": [["reload"], ["reload"], ["reload"]], "TC-2": [["reload"]]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("time cap", out)
        self.assertIn("not reached: TC-2", out)
        self.assertEqual([c for c in page.calls if c[0] == "goto"], [["goto", f"{BASE}/form"]])  # TC-1's alone

    def test_no_browser_is_exit_1(self):
        code, out, page = self.run_cases({"TC-1": [["reload"]]}, Page(self.clock, is_open=False))
        self.assertEqual(code, 1, out)
        self.assertIn("page-start", out)
        self.assertEqual(len(page.calls), 1)

    def test_the_lib_copy_of_the_step_rules(self):
        self.assertEqual(
            steps.STEP_VERBS,
            set("goto click dblclick fill type press select check uncheck hover find go-back reload tab-select "
                "dialog-dismiss".split()),
        )  # fmt: skip
        self.assertTrue(core.FRAME_MARK)


if __name__ == "__main__":
    unittest.main()
