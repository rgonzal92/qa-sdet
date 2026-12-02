"""`qa-mem run-cases` (qa_sdet.steps): a ticket run's given cases from one step script, in one call. The tool runs the
steps, polls each check, saves a snapshot where a step failed and takes the image of a case with a failed step or a
NO MATCH; the explorer judges. A fake playwright-cli stands in for the browser and a fake clock for the time."""

import json
import re
import shutil
import subprocess
import unittest
from unittest import mock

from test_evidence import white_png
from test_runfile import BASE, CFG, brief

from support import PLAN, Base, cli

from qa_sdet import core, session, signals, steps

NOTHING = "MAY CHANGE: nothing (the user approved no change to the app's data)\n"
MAY = "MAY CHANGE (the user approved exactly these):\n- create a note named qa-sdet-1\n"
FRAMED = "locator('#prefs').contentFrame().getByLabel('Time zone')"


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
    """playwright-cli as session.pw runs it for run-cases. texts: {locator: values read in turn, the last one stays};
    counts: {the counted locator's first argument (a role, a test id, a CSS selector): elements counted, or an error
    text Playwright throws}; missing: locators that match nothing. `counted`: each count's (frames, locator) data."""

    def __init__(self, clock, texts=None, counts=None, missing=(), box="10,10,40,20,200,120", is_open=True, cost=0.5):
        self.clock, self.texts, self.counts, self.missing = clock, texts or {}, counts or {}, set(missing)
        self.box, self.open, self.cost, self.url, self.calls, self.counted = box, is_open, cost, "", [], []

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
        if args[:2] == ["--raw", "run-code"]:  # the count: its locators arrive as one JSON literal, never as code
            frames, spec = json.loads(re.search(r"const \[frames, spec\] = (\[.*\]);\n", args[2]).group(1))
            self.counted.append((frames, spec))
            n = self.counts[spec[2] if spec[0] == "attr" else spec[1]]
            answer = {"n": n} if isinstance(n, int) else {"invalid": n}
            return True, json.dumps(json.dumps(answer)) + "\n"
        if args[:2] == ["--raw", "eval"]:
            js, target = args[2], (args[3] if len(args) > 3 else None)
            if js == "location.href":
                return True, json.dumps(self.url) + "\n"
            if target in self.missing:
                return False, f'### Error\n"{target}" does not match any elements.'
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
        with mock.patch.object(session, "pw", side_effect=page), mock.patch.object(steps, "time", self.clock):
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

    def test_not_for_a_brief_with_no_may_change_block(self):
        brief(self.d)  # no block at all: it promised nothing either way
        self.refused({"TC-1": [["click", "getByRole('button', { name: 'Save' })"]]}, "MAY CHANGE")

    def test_a_brief_that_may_change_runs_one_case_a_call_and_clicks_by_name(self):
        """A script may save what the MAY CHANGE lines approve (changed 2026-12-01: it was refused whole). One case a
        call, so each change is judged before the next; a click names its control, so the guard can hold a Delete."""
        brief(self.d, extra=MAY)
        self.refused({"TC-1": [["click", "e1"]]}, "ref")
        self.refused({"TC-1": [["fill", "e3", "x"], ["dblclick", "f1e4"]]}, "ref")
        self.refused({"TC-1": [["press", "Tab"]], "TC-2": [["press", "Tab"]]}, "one case")
        save = ["click", "getByRole('button', { name: 'Save' })"]
        code, out, page = self.run_cases({"TC-2": [["fill", "e3", "qa-sdet-1"], save]})
        self.assertEqual(code, 0, out)
        self.assertIn(save, page.calls)
        self.assertIn("TC-2:", out)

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
    def test_each_case_starts_at_the_target_and_ends_with_its_url(self):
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
        self.assertEqual(out.count(f"end: {BASE}/form"), 2, out)
        self.assertNotIn("run-form.json", [f.name for f in (self.d / ".data").iterdir()])  # the explorer records

    def test_a_passing_case_takes_no_image(self):
        """Only a failed step or a NO MATCH saves the case's image (changed 2026-12-02: every case took one): a case
        whose checks match, have no `expect`, or that only acts, takes no screenshot and draws no box."""
        page = Page(self.clock, texts={"getByRole('status')": ["Saved 130"]})
        script = {
            "TC-1": [{"check": "getByRole('status')", "read": "text", "expect": "Saved"},
                     {"check": "getByRole('status')", "read": "text"}],
            "TC-2": [["fill", "getByLabel('Speed')", "131"]],
        }  # fmt: skip
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertNotIn("screenshot", page.verbs())
        self.assertFalse([c for c in page.calls if c[:2] == ["--raw", "eval"] and "getBoundingClientRect" in c[2]])
        drawn.assert_not_called()
        self.assertEqual(list((self.d / "evidence").iterdir()), [])  # dispatch's folder: teardown drops it empty
        self.assertNotIn("image:", out)
        self.assertEqual(out.count(f"end: {BASE}/form"), 2, out)
        self.assertIn("Judge each from its checks", out)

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

    def test_a_count_is_playwrights_own_locator_read_once_a_call(self):
        """The count runs Playwright's locator (getByRole(...).count()) in one fixed run-code script: the locator
        arrives parsed, as JSON data, and the check polls the count itself (changed 2026-12-01: a DOM emulation of the
        locator, which waited up to ~4 s in the page)."""
        page = Page(self.clock, counts={"link": 0})
        code, out, page = self.run_cases(
            {
                "TC-1": [
                    {
                        "check": "getByRole('link', { name: 'Zones\\' \"x\"' })",
                        "read": "count",
                        "expect": "2",
                        "timeout": 1,
                    }
                ]
            },
            page,
        )
        self.assertEqual(code, 0, out)
        runs = [c for c in page.calls if c[:2] == ["--raw", "run-code"]]
        self.assertGreater(len(runs), 1)  # polled: 0 is not the 2 expected yet, read again
        self.assertTrue(all(c[2] == runs[0][2] for c in runs))
        self.assertIn(".count()", runs[0][2])
        self.assertNotIn("setTimeout", runs[0][2])
        self.assertNotIn("getByRole('link'", runs[0][2])  # the locator's text never enters the script
        self.assertEqual(page.counted[0], ([], ["role", "link", 'Zones\' "x"', False]))
        self.assertFalse(
            [c for c in page.calls if c[:2] == ["--raw", "eval"] and "const spec" in c[2]]
        )  # no DOM emulation

    def test_a_locator_playwright_cannot_read_is_said_once(self):
        page = Page(self.clock, counts={"a[": "Unexpected token"})
        code, out, page = self.run_cases({"TC-1": [{"check": "locator('a[')", "read": "count", "timeout": 2}]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("can't read this locator", out)
        self.assertEqual(len(page.counted), 1)  # no wait mends it

    def trace(self, *records, slug="form"):
        """The explorer's call trace (hooks/posttooluse.py writes it after each Bash call), oldest first."""
        (self.d / ".data" / f"trace-{slug}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

    def gotos(self, script):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved"]})
        page.url = f"{BASE}/form"  # where page-start left it
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        return [c for c in page.calls if c[0] == "goto"], page

    def test_the_first_case_skips_its_goto_when_nothing_drove_the_browser_since_page_start(self):
        self.trace({"t": "pw", "v": "click"}, {"t": "o", "v": "qa-mem:page-start"}, {"t": "q", "k": "x"})
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text"}], "TC-2": [["press", "Tab"]]}
        gotos, page = self.gotos(script)
        self.assertEqual(gotos, [["goto", f"{BASE}/form"]])  # TC-2's
        self.assertLess(page.calls.index(["goto", f"{BASE}/form"]), page.calls.index(["press", "Tab"]))

    def test_the_first_case_loads_its_page_when_the_explorer_acted_on_it_since_page_start(self):
        """Same URL, other state (a dialog left open, a typed filter): only a fresh load starts the case clean."""
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text"}]}
        for after in ({"t": "pw", "v": "click"}, {"t": "o", "v": "qa-mem:run-cases"}):
            with self.subTest(after=after):
                self.trace({"t": "o", "v": "qa-mem:page-start"}, after)
                self.assertEqual(self.gotos(script)[0], [["goto", f"{BASE}/form"]])
        self.trace({"t": "o", "v": "qa-mem:page-start qa-mem:run-cases"})  # one chained call ran both
        self.assertEqual(self.gotos(script)[0], [["goto", f"{BASE}/form"]])

    def test_the_first_case_loads_its_page_when_no_trace_says_what_happened(self):
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text"}]}
        self.assertEqual(self.gotos(script)[0], [["goto", f"{BASE}/form"]])
        (self.d / ".data" / "trace-form.jsonl").write_text("{not json\n")
        self.assertEqual(self.gotos(script)[0], [["goto", f"{BASE}/form"]])

    def test_the_end_url_comes_with_the_box_of_the_mismatched_element(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]})
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        code, out, page = self.run_cases({"TC-1": [check]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("NO MATCH", out)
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
        page = Page(self.clock, counts={"option": 2, "link": 5})
        script = {"TC-1": [{"check": "locator('#prefs').contentFrame().getByRole('option')", "read": "count", "expect": "2"},
                           {"check": "locator('iframe:visible').nth(1).contentFrame().getByRole('link')", "read": "count"}]}  # fmt: skip
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertEqual(
            page.counted,
            [
                ([[["css", "#prefs"], None]], ["role", "option", None, False]),  # the frame, then the locator in it
                ([[["css", "iframe:visible"], 1]], ["role", "link", None, False]),
            ],
        )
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
        self.assertIn(f"image: {self.d / 'evidence/TC-1.png'}", out)
        self.assertFalse((self.d / "evidence/TC-2.png").exists())  # it passed: no image
        self.assertEqual(page.verbs().count("screenshot"), 1, page.calls)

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

    def test_the_image_boxes_the_mismatched_element_or_is_taken_plain(self):
        texts = {"getByRole('status')": ["Saving"], FRAMED: ["UTC"]}
        script = {"TC-1": [{"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}],
                  "TC-2": [{"check": FRAMED, "read": "value", "expect": "CET", "timeout": 1}]}  # fmt: skip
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

    def test_a_later_matching_check_leaves_the_image_on_the_mismatched_one(self):
        texts = {FRAMED: ["UTC"], "getByRole('status')": ["Saved"]}
        script = {"TC-1": [{"check": FRAMED, "read": "value", "expect": "CET", "timeout": 1},
                           {"check": "getByRole('status')", "read": "text", "expect": "Saved"}]}  # fmt: skip
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, _ = self.run_cases(script, Page(self.clock, texts=texts))
        self.assertEqual(code, 0, out)
        self.assertEqual(drawn.call_count, 1)
        self.assertEqual(drawn.call_args.args[1:], ([(20, 20, 40, 20)], "TC-1: UTC"))  # the frame's element, its value
        self.assertIn(f"image: {self.d / 'evidence/TC-1.png'}", out)
        script["TC-1"].append(["click", "getByRole('button', { name: 'Go' })"])  # then a step fails: it names that
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, _ = self.run_cases(script, Page(self.clock, texts=texts, missing={script["TC-1"][2][1]}))
        self.assertEqual(code, 0, out)
        stopped = "TC-1: stopped, step 3 click getByRole('button', { name: 'Go' })"
        self.assertEqual(drawn.call_args.args[1:], ([], stopped))

    def test_the_call_keeps_under_its_time_cap_and_names_the_cases_not_reached(self):
        page = Page(self.clock, cost=steps.BUDGET / 3)
        code, out, page = self.run_cases({"TC-1": [["reload"], ["reload"], ["reload"]], "TC-2": [["reload"]]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("time cap", out)
        self.assertIn("not reached: TC-2", out)
        self.assertEqual([c for c in page.calls if c[0] == "goto"], [["goto", f"{BASE}/form"]])  # TC-1's alone
        (notice,) = [json.loads(x) for x in (self.home / "plugin-log.jsonl").read_text().splitlines()]
        self.assertEqual(
            {k: notice.get(k) for k in ("type", "kind", "run", "slug", "reached", "left")},
            {"type": "notice", "kind": "run_cases_budget", "run": self.d.name, "slug": "form", "reached": 1, "left": 1},
        )
        self.assertTrue(notice["run_id"])  # the brief's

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


class BodiesBeforeANavigation(RunCasesBase):
    """The browser drops a call's answer when the page navigates: run-cases reads the answers (body-check --all) before
    each goto, reload and go-back it makes, a case's start included, so a save's error body survives the reload that
    checks it (gql.html, notes.html)."""

    def run_swept(self, script, result=None, url=""):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved"]})
        page.url = url
        result = result or {"checked": [], "gone": 0, "unread": 0, "why": "", "left": 0, "left_calls": []}

        def sweep(run, slug, seconds):
            page.calls.append(["body-check", slug, seconds])
            return result

        with mock.patch.object(signals, "sweep_bodies", side_effect=sweep):
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        return out, page

    def test_each_navigation_comes_after_a_body_check_of_at_most_twenty_seconds(self):
        script = {
            "TC-1": [["click", "#save"], ["reload"], {"check": "getByRole('status')", "read": "text"}, ["go-back"],
                     ["goto", f"{BASE}/form?tab=2"]],
            "TC-2": [["press", "Tab"]],
        }  # fmt: skip
        out, page = self.run_swept(script)
        navigations = [k for k, c in enumerate(page.calls) if c[0] in ("goto", "reload", "go-back")]
        self.assertEqual(len(navigations), 5, page.calls)  # two case starts, three steps
        for k in navigations:
            self.assertEqual(page.calls[k - 1][:2], ["body-check", "form"], page.calls[k - 1 : k + 1])
            self.assertLessEqual(page.calls[k - 1][2], 20)
        self.assertEqual(sum(c[0] == "body-check" for c in page.calls), 5)

    def test_no_body_check_when_the_first_case_starts_where_the_page_is(self):
        calls = self.run_swept({"TC-1": [["press", "Tab"]]})[1].calls
        self.assertEqual(sum(c[0] == "body-check" for c in calls), 1)  # the start's goto: the page was elsewhere
        # page-start left it at the target, the last call the trace shows: no load, so nothing to read before one
        (self.d / ".data" / "trace-form.jsonl").write_text(json.dumps({"t": "o", "v": "qa-mem:page-start"}) + "\n")
        calls = self.run_swept({"TC-1": [["press", "Tab"]]}, url=f"{BASE}/form")[1].calls
        self.assertEqual([c for c in calls if c[0] in ("body-check", "goto")], [])

    def test_what_it_found_and_what_it_did_not_reach_are_printed(self):
        result = {
            "checked": [("3", "POST /graphql#Zones → 200", ["error body: errors: Not allowed"]), ("4", "GET /x", [])],
            "gone": 1,
            "unread": 0,
            "why": "",
            "left": 2,
            "left_calls": ["#7 POST /api/notes", "#8 POST /graphql"],
        }
        out, _ = self.run_swept({"TC-1": [["reload"]]}, result)
        self.assertIn("body-check before step 1 reload: 2 bodies read, 1 with a finding, 1 with no body left", out)
        self.assertIn("#3 POST /graphql#Zones → 200: error body: errors: Not allowed", out)
        self.assertIn("not reached (time cap): #7 POST /api/notes, #8 POST /graphql", out)


class ParseLocator(unittest.TestCase):
    """parse_locator: the documented forms and the common ones become the spec a count builds with Playwright's own
    calls; anything else is no count (refused when the script is read)."""

    def test_the_four_forms_translate(self):
        p = steps.parse_locator
        self.assertEqual(p("getByTestId('save')"), ["testid", "save"])
        self.assertEqual(p('getByTestId("save")'), ["testid", "save"])
        self.assertEqual(p("getByRole('button', { name: 'Save' })"), ["role", "button", "Save", False])
        self.assertEqual(p("getByRole('button', { name: 'Save', exact: true })"), ["role", "button", "Save", True])
        self.assertEqual(p("getByRole('heading')"), ["role", "heading", None, False])
        self.assertEqual(p("getByLabel('Speed limit (km/h)')"), ["label", "Speed limit (km/h)", False])
        self.assertEqual(p("getByLabel('Speed', { exact: true })"), ["label", "Speed", True])
        self.assertEqual(p("page.getByTestId('save')"), ["testid", "save"])  # a page object's line, copied as written
        self.assertEqual(p("[name=speed]"), ["css", "[name=speed]"])
        self.assertEqual(p("#msg"), ["css", "#msg"])

    def test_quotes_reach_the_page_as_json_data(self):
        self.assertEqual(steps.parse_locator(r"""getByLabel('Driver\'s "id"')"""), ["label", 'Driver\'s "id"', False])
        target = steps.count_target("getByTestId('x\\'); fetch(\\'//evil')")
        self.assertEqual(target, [[], ["testid", "x'); fetch('//evil"]])
        js = steps.COUNT_JS.format(data=json.dumps(target))
        self.assertIn(
            'const [frames, spec] = [[], ["testid", "x\'); fetch(\'//evil"]];', js
        )  # a JSON literal, never code
        self.assertEqual(json.JSONDecoder().raw_decode(js, js.index("= [") + 2)[0], target)

    def test_five_more_forms_translate(self):
        """Found live: 246 of 276 unchecked locators of one app were five forms nothing read: a CSS selector in
        locator(), a text, a test id by a pattern, a title and a placeholder."""
        p = steps.parse_locator
        self.assertEqual(p("page.locator('#x .row')"), ["css", "#x .row"])
        self.assertEqual(p("locator(\"[data-col='name']\")"), ["css", "[data-col='name']"])
        self.assertEqual(p("getByText('Save changes')"), ["text", "Save changes", False])
        self.assertEqual(p("this.page.getByText('Save', { exact: true })"), ["text", "Save", True])
        self.assertEqual(p("getByTestId(/^row-\\d+$/)"), ["testidre", "^row-\\d+$", ""])
        self.assertEqual(p("getByTestId(/save/i)"), ["testidre", "save", "i"])
        self.assertEqual(p("getByTitle('Close')"), ["attr", "title", "Close", False])
        self.assertEqual(p("getByPlaceholder('Search', { exact: true })"), ["attr", "placeholder", "Search", True])
        self.assertEqual(p("getByAltText('Logo')"), ["attr", "alt", "Logo", False])
        for loc in (
            "locator('#x', { hasText: 'a' })",  # an option that filters: not this check's
            "locator('#a').locator('#b')",
            "getByText(/save/i)",
            "getByText('Save', { name: 'x' })",
            "getByTestId(/a/, { exact: true })",
        ):
            self.assertIsNone(p(loc), loc)

    def test_the_code_maps_way_of_writing_a_locator_and_a_runs_are_one_locator(self):
        """With `page.` and the frame or without."""
        same = ("#msg", "locator('#msg')", "page.locator('#msg')", "locator('#m').contentFrame().locator('#msg')")
        self.assertEqual({core.bare_locator(x) for x in same}, {"#msg"})
        self.assertEqual(core.bare_locator("this.page.getByTestId('hi').first()"), "getByTestId('hi').first()")
        self.assertEqual(core.bare_locator("locator('#a').locator('#b')"), "locator('#a').locator('#b')")

    def test_other_forms_are_unchecked_never_missing(self):
        for loc in (
            "getByRole('button', { name: /save/i })",
            "getByRole('button', { name: 'Save' }).first()",
            "getByRole('checkbox', { checked: true })",
            "getByTestId(id)",
            "getByRole('b\"]x', { name: 'y' })",
            "",
            "getByLabel(`Name ${n}`)",
        ):
            self.assertIsNone(steps.parse_locator(loc), loc)


if __name__ == "__main__":
    unittest.main()
