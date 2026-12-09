"""`qa-mem run-cases` (qa_sdet.steps): a ticket run's given cases from one step script, in one call. The tool runs the
steps, polls each check, saves a snapshot where a step failed and takes the image of a case with a failed step or a
NO MATCH; the explorer judges. A fake playwright-cli stands in for the browser and a fake clock for the time."""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from test_evidence import HAVE_PIL, sample_png, white_png

from support import BASE, CFG, PLAN, Base, FakeBrowser, brief, cli, done

from qa_sdet import core, evidence, locators, results, run_folder, signals, steps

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


def reply(ok, said):
    """A playwright-cli run as FakeBrowser answers it: what it printed, or the error it failed with."""
    return done(0, out=said) if ok else done(1, err=said)


class Page:
    """playwright-cli for run-cases, a FakeBrowser reply (`answer` says (ok, what it printed or the error)). texts: {locator: values read in turn, the last one stays};
    counts: {the counted locator's first argument (a role, a test id, a CSS selector): elements counted, or an error
    text Playwright throws}; missing: locators that match nothing; fields: {locator: a targeted type's read of its
    field, {editable, filled}} (any other: an empty text field). `counted`: each count's (frames, locator) data. An
    image's own lookup (evidence.EVIDENCE_RC) boxes each target at `box` ("": none on screen) and writes the
    screenshot; `shots`: each lookup's data, `found_in`: {locator: the frame prefix a framed lookup finds it in},
    `covered`: {locator: the element over it}."""

    NOT_OPEN = "### Error: The browser 'qa' is not open, please run open first"

    def __init__(self, clock, texts=None, counts=None, missing=(), box="10,10,40,20,200,120", is_open=True, cost=0.5):
        self.clock, self.texts, self.counts, self.missing = clock, texts or {}, counts or {}, set(missing)
        self.box, self.open, self.cost, self.url, self.calls, self.counted = box, is_open, cost, "", [], []
        self.fields, self.closed = {}, self.NOT_OPEN  # closed: what a command says once the browser is gone
        self.shots, self.found_in, self.covered = [], {}, {}

    def __call__(self, cmd):
        return reply(*self.answer(cmd[2:]))

    def answer(self, args):
        self.calls.append(list(args))
        self.clock.t += self.cost
        if not self.open:
            return False, self.closed
        if args[0] == "goto":
            self.url = args[1]
            return True, "### Page"
        if args[0] == "snapshot":
            tree = '- button "Save" [ref=e7]\n'
            if len(args) > 1 and args[1].startswith("--filename="):  # written by the tool; stdout has only its link
                name = args[1].split("=", 1)[1]
                Path(name).write_text(tree)
                return True, f"### Page\n- Page URL: {self.url}\n### Snapshot\n- [Snapshot]({name})\n"
            return True, f"### Page\n- Page URL: {self.url}\n### Snapshot\n```yaml\n{tree}```\n"
        if args[0] == "screenshot":
            png = args[1].split("=", 1)[1]
            with open(png, "wb") as f:
                f.write(sample_png(200, 120))
            return True, ""
        if args[:2] == ["--raw", "run-code"] and IMAGE_RC in args[2]:  # an image's lookup and screenshot
            return True, json.dumps(self.looked_up(args[2])) + "\n"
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
            if js == evidence.PROBE_JS:  # where a bare locator is on a framed app: it is here
                return True, json.dumps("found") + "\n"
            if "getBoundingClientRect" in js:  # evidence's read of a locator only the tool reads: its box
                answer = json.dumps({"box": self.box, "href": self.url})
                return (True, json.dumps(answer) + "\n") if self.box else (False, "### Error\nno box")
            if js == steps.FIELD_JS:
                field = self.fields.get(target, {"editable": True, "filled": False})
                return True, json.dumps(json.dumps(field)) + "\n"
            values = self.texts[target]
            v = values.pop(0) if len(values) > 1 else values[0]
            return True, json.dumps(json.dumps({"v": v})) + "\n"
        if len(args) > 1 and args[1] in self.missing:
            return False, f'### Error\n"{args[1]}" does not match any elements.'
        return True, "### Ran Playwright code"

    def looked_up(self, code):
        """EVIDENCE_RC's answer: each target boxed at `box`, or its status (one `plain` lists drops every box)."""
        data = json.loads(code.split("const D = ", 1)[1].split(";\n", 1)[0])
        self.shots.append(data)
        x, y, w, h, vw, vh = (int(n) for n in (self.box or "0,0,0,0,200,120").split(","))
        res, boxes = {"href": self.url, "vw": vw, "vh": vh}, []
        for t in data["targets"]:
            status = "missing" if t["raw"] in self.missing else None if self.box else "offscreen"
            status = "occluded" if t["raw"] in self.covered else status
            if status and status not in (data.get("plain") or ()):
                return {"status": status, "target": t["raw"], "occluded": self.covered.get(t["raw"])}
            if status:
                res["unboxed"], boxes = status, []
                break
            boxes.append([x, y, w, h])
        if data.get("frames"):
            res["frames"] = [self.found_in.get(t["raw"], "") for t in data["targets"]]
        if "unboxed" not in res:
            res["found"] = True
        if data["png"]:
            Path(data["png"]).write_bytes(sample_png(vw, vh))
            res["shot"] = True
        return res | {"boxes": boxes}

    def verbs(self):
        return [c[0] if c[0] != "--raw" else c[1] for c in self.calls]


IMAGE_RC = evidence.EVIDENCE_RC.rsplit("\n", 1)[1]  # an image's own lookup (its last line), as the fakes tell it apart
END = {
    "boxes": [],
    "vw": 200,
    "vh": 120,
    "href": f"{BASE}/form",
    "shot": True,
}  # a batch's case image (_shoot's answer)


class RunCasesBase(Base):
    """The step-at-a-time path: every step its own playwright-cli command, as a step the batch can't carry runs (a ref,
    find, a locator form it doesn't read). The Batched class runs the batch."""

    BATCH = False

    def setUp(self):
        super().setUp()
        self.config(**CFG)
        self.d = self.rundir("2026-11-30-PROJ-1", plan=PLAN)
        brief(self.d, extra=NOTHING)
        self.clock = Clock()
        # Pillow there, its drawing faked (a test that wants it real, self.pillow, or missing patches these again)
        self.pillow = {"has_pillow": evidence.has_pillow, "annotate": evidence.annotate}
        for patch in (
            mock.patch.object(steps, "BATCH", self.BATCH),
            mock.patch.object(evidence, "has_pillow", return_value=True),
            mock.patch.object(evidence, "annotate", return_value=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def run_cases(self, script, page=None, slug="form"):
        """(exit code, stdout + stderr, the fake page) of one run-cases call."""
        page = page or Page(self.clock)
        text = script if isinstance(script, str) else json.dumps(script)
        with FakeBrowser(page), mock.patch.object(steps, "time", self.clock):
            code, out, err = cli("run-cases", str(self.d), "--slug", slug, "--steps", text)
        return code, out + err, page


class Refusals(RunCasesBase):
    """Nothing runs unless the script and the run allow it: no browser call at all on a refusal."""

    def refused(self, script, why, page=None):
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 2, out)
        self.assertIn(why, out)
        self.assertEqual(page.calls, [], out)

    def test_only_a_run_given_cases(self):  # explore and spot-check runs batch their given cases too (ADR 0021)
        brief(self.d, mode="locators", extra=NOTHING)
        self.refused({"TC-1": [["click", "e1"]]}, "mode is locators")
        brief(self.d, mode="explore", extra=NOTHING, cases=[])
        self.refused({"TC-1": [["click", "e1"]]}, "gives no case")
        brief(self.d, mode="spot-check", extra=MAY)
        self.refused({"TC-1": [["click", "e1"]]}, "ref")  # past the mode: a step names a snapshot ref
        # found by the audit: a precheck brief (its cases line, MAY CHANGE: nothing) had its clicks sent
        brief(self.d, mode="precheck", extra=NOTHING)
        self.refused({"TC-1": [["click", "getByRole('button', { name: 'Open' })"]]}, "mode is precheck")

    def test_not_for_a_brief_with_no_may_change_block(self):
        brief(self.d)  # no block at all: it promised nothing either way
        self.refused({"TC-1": [["click", "getByRole('button', { name: 'Save' })"]]}, "MAY CHANGE")

    def test_a_brief_that_may_change_runs_one_case_a_call_and_clicks_by_name(self):
        """A script may save what the MAY CHANGE lines approve (changed 2026-12-01: it was refused whole). One case a
        call, so each change is judged before the next; a click names its control by locator, not by snapshot ref."""
        brief(self.d, extra=MAY)
        self.refused({"TC-1": [["click", "e1"]]}, "ref")
        self.refused({"TC-1": [["type", "e3", "x"], ["dblclick", "f1e4"]]}, "ref")
        self.refused({"TC-1": [["drag", "e3", "getByText('Done')"]]}, "ref")
        self.refused({"TC-1": [["drag", "getByText('Card 1')", "f1e2"]]}, "ref")
        # #114(3): check, uncheck and select also refuse snapshot refs under MAY CHANGE (select option value may be 'e1')
        self.refused({"TC-1": [["check", "e12"]]}, "ref")
        self.refused({"TC-1": [["uncheck", "f1e4"]]}, "ref")
        self.refused({"TC-1": [["select", "e12", "Deleted"]]}, "ref")
        # extraneous flags on select/check/uncheck/hover are rejected at parse time and cannot shift a ref past MAY CHANGE
        self.refused({"TC-1": [["select", "--modifiers", "Shift", "e12", "Active"]]}, "select takes")
        self.refused({"TC-1": [["select", "--modifiers=Shift", "e12", "Active"]]}, "select takes")
        self.refused({"TC-1": [["select", "--regex", "e12", "Active"]]}, "select takes")
        self.refused({"TC-1": [["check", "--modifiers", "Shift", "e12"]]}, "check takes")
        self.refused({"TC-1": [["uncheck", "--regex", "e12"]]}, "uncheck takes")
        self.refused({"TC-1": [["hover", "--max-results", "5", "#x"]]}, "hover takes")
        self.assertEqual(self.run_cases({"TC-1": [["select", "getByLabel('Zone')", "e1"]]})[0], 0)
        self.assertEqual(self.run_cases({"TC-1": [["dblclick", "getByText('Row 1')", "--modifiers", "Shift"]]})[0], 0)
        self.refused({"TC-1": [["press", "Tab"]], "TC-2": [["press", "Tab"]]}, "one case")
        save = ["click", "getByRole('button', { name: 'Save' })"]
        # a targeted type may name its field by ref: it types only into an editable field, never presses a button
        code, out, page = self.run_cases({"TC-2": [["type", "e3", "qa-sdet-1"], save]})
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
        run_folder.plan(self.d).write_text(json.dumps(plan))
        self.refused({f"TC-{n}": [["reload"]] for n in range(1, 12)}, "at most 10 cases")
        self.refused({"TC-1": [["reload"]] * 26}, "at most 25 steps")

    def test_a_verb_outside_the_step_verbs(self):
        for step in (["eval", "1"], ["mousedown"], ["run-code", "x"], ["screenshot"], ["dialog-accept"], [""]):
            with self.subTest(step=step):
                self.refused({"TC-1": [step]}, "TC-1 step 1")

    def test_fill_is_no_step_and_says_to_type_key_by_key(self):
        """fill sets a whole value without a keystroke: a field that reacts to keys (a time of parts, a mask, an
        autocomplete) hides its bug from it (changed 2026-12-02: fill was a step verb)."""
        self.refused({"TC-1": [["fill", "getByLabel('Name')", "x"]]}, '["type", "<locator>", "<text>"]')
        code, out, _ = self.run_cases({"TC-1": [["fill", "getByLabel('Name')", "x"]]})
        self.assertIn("keyboard", out)

    def test_each_verb_takes_its_own_words(self):
        """type: its text, or a field and its text (--append keeps what the field holds); drag: two locators;
        mousewheel: two finite numbers; keydown and keyup: one key. Nothing else."""
        for step in (
            ["type"],
            ["type", "#a", "b", "c"],
            ["type", "x", "--append"],  # nothing to append to: no field named
            ["click", "#a", "--append"],
            ["press", "Tab", "--submit"],
            ["drag", "#a"],
            ["drag", "#a", "#b", "#c"],
            ["drag", "#a", "#b", "--submit"],
            ["mousewheel", "0"],
            ["mousewheel", "x", "10"],
            ["mousewheel", "nan", "1"],
            ["mousewheel", "0", "inf"],
            ["mousewheel", "0", "100", "--submit"],
            ["keydown"],
            ["keyup", "Shift", "a"],
            ["keydown", "Shift", "--submit"],
            ["select", "#a"],
            ["select", "#a", "b", "c"],
            ["check"],
            ["check", "#a", "#b"],
            ["uncheck"],
            ["hover"],
            ["hover", "#a", "#b"],
        ):
            with self.subTest(step=step):
                self.refused({"TC-1": [step]}, "TC-1 step 1")
        script = {"TC-1": [["type", "x"], ["type", "x", "--submit"], ["type", "#a", ""], ["type", "#a", "b", "--append"],
                           ["drag", "#a", "#b"], ["mousewheel", "0", "-120.5"], ["keydown", "Shift"],
                           ["keyup", "Shift"], ["go-forward"]]}  # fmt: skip
        code, out, _ = self.run_cases(script)
        self.assertEqual(code, 0, out)

    def test_no_file_and_no_other_option(self):
        for step in (
            ["find", "Save", "--filename=/tmp/x.md"],
            ["find", "Save", "--filename", "/tmp/x.md"],
            ["click", "e1", "-s=other"],
            ["click", "e1", "--raw"],
            ["type", "e1", "--", "x"],
        ):
            with self.subTest(step=step):
                self.refused({"TC-1": [step]}, "option")
        code, out, _ = self.run_cases(
            {"TC-1": [["click", "e1", "--modifiers", "Shift"], ["type", "e2", "x", "--submit", "--append"]]}
        )
        self.assertEqual(code, 0, out)

    def test_a_word_no_command_line_can_carry_is_refused_before_anything_runs(self):
        """A NUL or a lone surrogate in a step is a ValueError from subprocess: a traceback in the middle of the call,
        the case's lines lost and the later cases never run."""
        for step in (
            ["type", "e1", "a\x00b"],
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

    def test_a_capture_step_validates_slug_target_and_label(self):
        for cap in (
            {"capture": "ok", "label": "Test result"},  # generic label
            {"capture": "ok", "label": "ok"},  # too short / generic
            {"capture": "ok"},  # missing label
            {"capture": "../escape", "label": "Dropdown options visible"},  # invalid slug
            {"capture": "bad slug", "label": "Dropdown options visible"},  # space in slug
            {"capture": 123, "label": "Dropdown options visible"},  # non-string slug
            {"capture": "open", "target": "", "label": "Dropdown options visible"},  # blank target
            {"capture": "open", "target": [], "label": "Dropdown options visible"},  # empty target list
            {"capture": "open", "target": "e12", "label": "Dropdown options visible"},  # ref not locator
            {"capture": "open", "target": "someVar.getByRole('button')", "label": "Dropdown options visible"},
            {"capture": "open", "label": "Dropdown options visible", "extra": 1},  # unknown key
            {"capture": "open", "label": "Bad\x00label here"},  # NUL
            {"capture": "open", "target": "#a\ud800b", "label": "Dropdown options visible"},  # surrogate
        ):
            with self.subTest(cap=cap):
                self.refused({"TC-1": [cap]}, "TC-1 step 1")

    def test_each_capture_of_a_case_has_a_slug_of_its_own_of_at_most_60_characters(self):
        """#71 B4, B7: `"capture": ""` saved TC-n.png, the case image's own name; two captures with one slug were one
        file, the later over the earlier; a slug over the file system's 255 bytes crashed run-cases (ENAMETOOLONG).
        Once a case in any case: a Mac's disk doesn't tell Menu from menu."""
        cap = lambda slug: {"capture": slug, "label": "Dropdown options visible"}
        for case, where in (([cap("")], "step 1"), ([cap("x"), ["press", "Tab"], cap("x")], "step 3: the capture 'x'"),
                            ([cap("Menu"), cap("menu")], "step 2"), ([cap("a" * 61)], "step 1"),
                            ([cap("a" * 300)], "step 1")):  # fmt: skip
            with self.subTest(case=case):
                self.refused({"TC-1": case}, f"TC-1 {where}")
        script = {"TC-1": [cap("a" * 60), cap("b")], "TC-2": [cap("a" * 60)]}
        self.assertEqual(steps.parse(json.dumps(script), ["TC-1", "TC-2"], ["qa.example.com"]), script)

    def test_the_usage(self):
        code, out, err = cli("run-cases", str(self.d), "--slug", "form")
        self.assertEqual(code, 2)
        self.assertIn("--steps", err)


class Runs(RunCasesBase):
    def test_each_case_starts_at_the_target_and_ends_with_its_url(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved 130"]})
        script = {
            "TC-1": [["type", "getByLabel('Speed')", "130"], ["press", "Enter"],
                     {"check": "getByRole('status')", "read": "text", "expect": "Saved"}],
            "TC-2": [["type", "getByLabel('Speed')", "131"]],
        }  # fmt: skip
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        gotos = [c for c in page.calls if c[0] == "goto"]
        self.assertEqual(gotos, [["goto", f"{BASE}/form"]] * 2)
        start = page.calls.index(gotos[0]) + 1
        self.assertEqual(page.calls[start + 1 : start + 3], [["click", "getByLabel('Speed')"], ["type", "130"]])
        self.assertIn("TC-1", out)
        self.assertIn("'Saved 130'", out)
        self.assertIn("match", out)
        self.assertEqual(out.count(f"end: {BASE}/form"), 2, out)
        self.assertNotIn("run-form.json", [f.name for f in run_folder.data(self.d).iterdir()])  # the explorer records

    def test_a_passing_case_takes_no_image(self):
        """Evidence images are for a case that failed or a bug: a passing case prints its checks and end URL, and takes
        no image (changed 2026-12-09: it saved evidence/<id>.png boxing its last checked element)."""
        page = Page(self.clock, texts={"getByRole('status')": ["Saved 130"]})
        script = {
            "TC-1": [{"check": "getByRole('status')", "read": "text", "expect": "Saved"}],
            "TC-2": [["type", "getByLabel('Speed')", "131"]],
        }
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertEqual(page.shots, [])  # no image's lookup
        self.assertNotIn("screenshot", page.verbs())
        self.assertEqual(drawn.call_count, 0)
        self.assertFalse((self.d / "evidence/TC-1.png").exists())
        self.assertFalse((self.d / "evidence/TC-2.png").exists())
        self.assertNotIn("image:", out)
        self.assertNotIn("image_error:", out)
        self.assertIn("'Saved 130' match", out)
        self.assertEqual(out.count(f"end: {BASE}/form"), 2, out)
        self.assertIn("Judge each from its checks", out)

    def test_a_capture_step_runs_in_a_batch_even_here(self):
        """A capture step is always one a batch carries (its image is _shoot's, taken in the steps' own call): no path
        of its own takes it, as no step of its own can stand where a capture stands."""
        answer = {"out": [{"k": 2, "capture": CAP_OK}], "href": f"{BASE}/form"}
        page = BatchPage(self.clock, [answer], texts={STATUS: ["Saving"]})
        script = {"TC-1": [["click", "#open"], {"capture": "menu", "label": "Dropdown options visible"},
                           {"check": STATUS, "read": "text", "expect": "Saved", "timeout": 1}]}  # fmt: skip
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertIn(["click", "#open"], page.calls)  # BATCH False: the click on its own
        self.assertEqual([s["k"] for s in page.batches[0]["steps"]], [2])
        self.assertIn("NO MATCH", out)  # a failing case keeps its capture's image
        self.assertIn(f"image: {self.d / 'evidence/TC-1-menu.png'}", out)

    @unittest.skipUnless(HAVE_PIL, "blank-frame verification requires Pillow")
    def test_a_blank_failing_image_is_kept_without_its_box(self):
        """A failing case's image refuses its box on a one-colour page (verify_capture) and is kept plain: the page that
        went blank is the evidence (decision 8 of #67)."""
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]})

        def blank_shot(cmd):  # the image's lookup writes a white page
            r = page(cmd)
            if page.shots and Path(page.shots[-1]["png"]).is_file():
                Path(page.shots[-1]["png"]).write_bytes(white_png(200, 120))
            return r

        real_pillow = mock.patch.multiple(evidence, **self.pillow)  # Pillow's own checks
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        with FakeBrowser(blank_shot), mock.patch.object(steps, "time", self.clock), real_pillow:
            code, out, err = cli("run-cases", str(self.d), "--slug", "form", "--steps", json.dumps({"TC-1": [check]}))
        self.assertEqual(code, 0, out + err)
        self.assertIn("NO MATCH", out + err)
        self.assertNotIn("image_error:", out + err)
        self.assertIn(f"image: {self.d / 'evidence/TC-1.png'}", out + err)
        self.assertTrue((self.d / "evidence/TC-1.png").is_file())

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
        too_late = "{isConnected: true, t0: Date.now(), get innerText() { return Date.now() - this.t0 > 5000 ? 'Saved  130' : 'Saving'; }}"
        self.assertEqual(page_read("text", "Saved", 200, too_late), ("Saving", ""))  # its time is up first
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
        runs = [c for c in page.calls if c[:2] == ["--raw", "run-code"] and IMAGE_RC not in c[2]]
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
        run_folder.trace(self.d, slug).write_text("".join(json.dumps(r) + "\n" for r in records))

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
        run_folder.trace(self.d, "form").write_text("{not json\n")
        self.assertEqual(self.gotos(script)[0], [["goto", f"{BASE}/form"]])

    def test_a_check_locator_the_lookup_cannot_build_still_gets_its_box(self):
        """Found in review: a mismatched check outside parse_locator_chain's grammar (an option, a regex name) got an
        unboxed image with no word why; its box comes from playwright-cli's own read of the locator, as before."""
        loc = "getByRole('checkbox', { checked: true })"
        page = Page(self.clock, texts={loc: ["false"]})
        check = {"check": loc, "read": "visible", "expect": "true", "timeout": 1}
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases({"TC-1": [check]}, page)
        self.assertEqual(code, 0, out)
        self.assertEqual(drawn.call_args.args[1], [(10, 10, 40, 20)])
        self.assertEqual(page.shots, [])  # no lookup of evidence's own: it can't build the locator

    def test_the_cases_image_calls_keep_run_cases_time_limit(self):
        """Found in review: the image's calls waited up to 60 s where the replaced reads waited CLOSE_SECONDS."""
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]}, missing={"#x"})  # a NO MATCH, a failed step
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        with FakeBrowser(page) as browser, mock.patch.object(steps, "time", self.clock):
            cli(
                "run-cases",
                str(self.d),
                "--slug",
                "form",
                "--steps",
                json.dumps({"TC-1": [check], "TC-2": [["click", "#x"]]}),
            )
        image = [
            t
            for c, t in zip(browser.calls, browser.timeouts, strict=True)
            if c[3:4] == ["run-code"] or c[2] == "screenshot"
        ]
        self.assertEqual(image, [steps.CLOSE_SECONDS] * 2, browser.calls)

    def test_without_pillow_an_image_after_a_step_of_its_own_is_one_call(self):
        """As many calls as before the pipeline (the box's read, then a screenshot; now one run-code that draws the
        box), not a lookup, a highlight, a screenshot and a hide."""
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]})
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        with (
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(evidence, "annotate", return_value=False),
        ):
            code, out, page = self.run_cases({"TC-1": [check]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("NO MATCH", out)
        after = page.calls[max(k for k, c in enumerate(page.calls) if c[:2] == ["--raw", "eval"]) + 1 :]
        self.assertEqual([c[:2] for c in after], [["--raw", "run-code"]])
        self.assertEqual(page.shots[0]["mark"], evidence.HIGHLIGHT_STYLE)

    def test_a_case_image_the_lookup_refused_leaves_no_earlier_file(self):
        """#77, decision 5 of #74: a failed image leaves nothing under its evidence name, the case's end image too
        (it kept an earlier TC-1.png, which the report would cite as this attempt's)."""
        (self.d / "evidence").mkdir(exist_ok=True)
        (self.d / "evidence/TC-1.png").write_bytes(b"earlier")
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]})
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        refused = core.BadInput("evidence: can't read the image")
        with mock.patch("qa_sdet.evidence.annotate", side_effect=refused):
            code, out, page = self.run_cases({"TC-1": [check]}, page)
        self.assertIn("image_error: can't read the image", out)
        self.assertFalse((self.d / "evidence/TC-1.png").exists())

    def test_the_end_url_comes_with_the_box_of_the_mismatched_element(self):
        page = Page(self.clock, texts={"getByRole('status')": ["Saving"]})
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        code, out, page = self.run_cases({"TC-1": [check]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("NO MATCH", out)
        self.assertIn(f"end: {BASE}/form", out)
        hrefs = [k for k, c in enumerate(page.calls) if c[:3] == ["--raw", "eval", "location.href"]]
        self.assertEqual(hrefs, [], page.calls)  # the end's came with the box; no start read: nothing said it was fresh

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
        self.assertIn(["snapshot", f"--filename={snap}"], page.calls)  # written by playwright-cli, not piped through
        self.assertNotIn(["press", "Enter"], page.calls)  # the rest of that case
        self.assertIn(["press", "Tab"], page.calls)  # the next case runs
        self.assertTrue((self.d / "evidence/TC-1.png").is_file())  # the screen as it stopped
        self.assertIn(f"image: {self.d / 'evidence/TC-1.png'}", out)
        self.assertFalse((self.d / "evidence/TC-2.png").exists())  # a passing case takes none
        self.assertNotIn("TC-2.png", out)
        self.assertEqual(page.verbs().count("screenshot"), 1, page.calls)

    def test_the_label_of_a_stopped_case_names_its_step_whole_even_with_a_colon_in_it(self):
        locator = "getByLabel('Time: ')"
        script = {"TC-1": [["type", locator, "x"]]}
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, _ = self.run_cases(script, Page(self.clock, missing={locator}))
        self.assertEqual(code, 0, out)
        self.assertEqual(drawn.call_args.args[2], f"TC-1: stopped, step 1 type {locator} x")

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
        self.assertEqual(boxes, [[(10, 10, 40, 20)]] * 2)  # the lookup boxes it in the page's own pixels
        self.assertEqual(page.shots[1]["targets"][0]["value"][:2], [["css", "#prefs"], ["frame"]])  # in its frame
        self.assertIn("TC-1", drawn.call_args_list[0].args[2])
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:  # no box: a caption alone
            code, out, page = self.run_cases(script, Page(self.clock, texts=texts, box=""))
        self.assertEqual(code, 0, out)
        self.assertEqual([c.args[1] for c in drawn.call_args_list], [[], []])
        self.assertTrue((self.d / "evidence/TC-2.png").is_file())

    def test_an_unreadable_screenshot_is_removed_and_the_next_case_still_runs(self):
        texts = {"getByRole('status')": ["Saving"]}
        check = {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 1}
        script = {"TC-1": [check], "TC-2": [check]}
        unreadable = core.BadInput("evidence: can't read the image")
        with mock.patch("qa_sdet.evidence.annotate", side_effect=unreadable) as drawn:
            code, out, _ = self.run_cases(script, Page(self.clock, texts=texts, box=""))
        self.assertEqual(code, 0, out)
        self.assertEqual(drawn.call_count, 2)  # each case: box is empty so annotate runs once and fails cleanly
        self.assertEqual(out.count("image_error: can't read the image"), 2, out)
        self.assertFalse((self.d / "evidence/TC-1.png").exists())
        self.assertFalse((self.d / "evidence/TC-2.png").exists())

    def test_a_later_matching_check_leaves_the_image_on_the_mismatched_one(self):
        texts = {FRAMED: ["UTC"], "getByRole('status')": ["Saved"]}
        script = {"TC-1": [{"check": FRAMED, "read": "value", "expect": "CET", "timeout": 1},
                           {"check": "getByRole('status')", "read": "text", "expect": "Saved"}]}  # fmt: skip
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, Page(self.clock, texts=texts))
        self.assertEqual(code, 0, out)
        self.assertEqual(drawn.call_count, 1)
        self.assertEqual(drawn.call_args.args[1:], ([(10, 10, 40, 20)], "TC-1: UTC"))  # the frame's element, its value
        self.assertEqual([t["raw"] for t in page.shots[0]["targets"]], [FRAMED])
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
        self.assertEqual(page.verbs(), ["requests", "goto"])  # no URL read first: the first case's load finds it shut

    def test_every_closed_browser_wording_is_no_browser_open(self):
        """session.DISCONNECTED_RE decides, as everywhere (changed 2026-12-04: only "is not open" counted, and any
        other wording was a plain failed step, its case's snapshot and image tried on a browser that was gone)."""
        self.trace({"t": "o", "v": "qa-mem:page-start"})  # the first case's URL read meets the closed browser
        for said in ("Error: Target page, context or browser has been closed", "Error: browser has been closed",
                     "Error: connect ECONNREFUSED /run/pw.sock", Page.NOT_OPEN):  # fmt: skip
            for fresh in (True, False):
                with self.subTest(said=said, fresh=fresh):
                    page = Page(self.clock, is_open=False)
                    page.closed = said
                    if not fresh:
                        run_folder.trace(self.d, "form").unlink(missing_ok=True)
                    code, out, page = self.run_cases({"TC-1": [["reload"]]}, page)
                    self.assertEqual(code, 1, out)
                    self.assertIn("run-cases: no browser open", out)
                    self.assertEqual(page.verbs()[-1], "eval" if fresh else "goto")
                    self.assertNotIn("FAILED", out)
                    self.trace({"t": "o", "v": "qa-mem:page-start"})

    def test_the_lib_copy_of_the_step_rules(self):
        self.assertEqual(
            steps.STEP_VERBS,
            set("goto click dblclick drag type press keydown keyup select check uncheck hover mousewheel find go-back "
                "go-forward reload tab-select dialog-dismiss".split()),
        )  # fmt: skip
        self.assertTrue(locators.FRAME_MARK)

    def typed(self, step, field=None):
        """The browser calls a targeted type step made after the case's load, and the output."""
        page = Page(self.clock)
        page.fields["getByLabel('Name')"] = field or {"editable": True, "filled": False}
        code, out, page = self.run_cases({"TC-1": [step]}, page)
        self.assertEqual(code, 0, out)
        return self.after_load(page), out

    @staticmethod
    def after_load(page):
        """The browser calls after the case's load, but the end URL's read, end screenshot and body sweeps."""
        calls = page.calls[page.calls.index(["goto", f"{BASE}/form"]) + 1 :]
        return [c for c in calls if c != ["--raw", "eval", "location.href"] and c[0] not in ("requests", "screenshot")]

    def test_a_targeted_type_clicks_the_field_clears_only_what_it_holds_and_types_key_by_key(self):
        """On its own (a ref, a locator the batch can't read): one read of the field, then a real click, Control+a and
        Backspace only when it holds text (an empty chip or code field gets no stray Backspace), then the keys."""
        name, full = "getByLabel('Name')", {"editable": True, "filled": True}
        calls, _ = self.typed(["type", name, "qa-sdet-1", "--submit"])
        self.assertEqual(calls[0][:2], ["--raw", "eval"])
        self.assertEqual(calls[0][3:], [name])  # the field is the eval's target, never code
        self.assertEqual(calls[1:], [["click", name], ["type", "qa-sdet-1", "--submit"]])
        calls, _ = self.typed(["type", name, "qa-sdet-1"], full)
        clear = [["press", "ControlOrMeta+a"], ["press", "Backspace"]]
        self.assertEqual(calls[1:], [["click", name], *clear, ["type", "qa-sdet-1"]])
        calls, _ = self.typed(["type", name, "-2", "--append"], full)
        self.assertEqual(calls[1:], [["click", name], ["type", "-2"]])
        calls, _ = self.typed(["type", name, ""], full)  # empty text: cleared, nothing typed
        self.assertEqual(calls[1:], [["click", name], *clear])
        calls, _ = self.typed(["type", name, "", "--submit"])
        self.assertEqual(calls[1:], [["click", name], ["press", "Enter"]])

    def test_a_targeted_type_never_clicks_what_is_no_text_field(self):
        calls, out = self.typed(["type", "getByLabel('Name')", "x"], {"editable": False, "filled": False})
        self.assertEqual(calls[0][:2], ["--raw", "eval"])
        self.assertNotIn(["click", "getByLabel('Name')"], calls)
        self.assertIn("FAILED step 1 type getByLabel('Name') x: not a text field", out)

    def test_drag_mousewheel_keys_and_go_forward_run_as_their_own_commands(self):
        script = {"TC-1": [["drag", "#card", "#done"], ["mousewheel", "0", "-120"], ["keydown", "Shift"],
                           ["click", "#row", "--modifiers", "Shift"], ["keyup", "Shift"], ["go-forward"]]}  # fmt: skip
        code, out, page = self.run_cases(script)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.after_load(page), script["TC-1"])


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
                     ["go-forward"], ["goto", f"{BASE}/form?tab=2"]],
            "TC-2": [["press", "Tab"]],
        }  # fmt: skip
        out, page = self.run_swept(script)
        navigations = [k for k, c in enumerate(page.calls) if c[0] in ("goto", "reload", "go-back", "go-forward")]
        self.assertEqual(len(navigations), 6, page.calls)  # two case starts, four steps
        for k in navigations:
            self.assertEqual(page.calls[k - 1][:2], ["body-check", "form"], page.calls[k - 1 : k + 1])
            self.assertLessEqual(page.calls[k - 1][2], 20)
        self.assertEqual(sum(c[0] == "body-check" for c in page.calls), 6)

    def test_no_body_check_when_the_first_case_starts_where_the_page_is(self):
        calls = self.run_swept({"TC-1": [["press", "Tab"]]})[1].calls
        self.assertEqual(sum(c[0] == "body-check" for c in calls), 1)  # the start's goto: the page was elsewhere
        # page-start left it at the target, the last call the trace shows: no load, so nothing to read before one
        run_folder.trace(self.d, "form").write_text(json.dumps({"t": "o", "v": "qa-mem:page-start"}) + "\n")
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


class FailSnapshot(unittest.TestCase):
    """A failed case's page snapshot: playwright-cli writes scratch/<id>-fail.yml itself (`--filename`), so a big page
    never crosses the daemon's stdout; a failed or empty write leaves the reason there instead, and a planted link is
    never written through."""

    def setUp(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / "run"
        self.run_dir.mkdir()
        self.f = self.run_dir / "scratch/TC-1-fail.yml"

    def snapshot(self, answer):
        with FakeBrowser(lambda cmd: reply(*answer(cmd[2:]))) as browser:
            return steps._snapshot(self.run_dir, "TC-1"), [c[2:] for c in browser.calls]

    def test_the_tool_writes_the_file_itself(self):
        def answer(args):
            Path(args[1].split("=", 1)[1]).write_text("- button Save\n")
            return True, "- [Snapshot](x)\n"

        said, calls = self.snapshot(answer)
        self.assertEqual((said, calls), (str(self.f), [["snapshot", f"--filename={self.f}"]]))
        self.assertEqual(self.f.read_text(), "- button Save\n")

    def test_a_failed_or_empty_write_leaves_the_reason(self):
        self.f.parent.mkdir()
        self.f.write_text("an earlier attempt's page\n")  # never mistaken for this call's
        for answer, why in (
            (lambda a: (False, "### Error\nThe browser 'qa' is not open"), "The browser 'qa' is not open"),
            (lambda a: (True, "- [Snapshot](x)\n"), "nothing was written"),
        ):
            with self.subTest(why=why):
                said, _ = self.snapshot(answer)
                self.assertEqual(said, str(self.f))
                self.assertEqual(self.f.read_text(), f"no snapshot: {why}\n")

    def test_a_planted_link_is_not_written_through(self):
        outside = self.run_dir.parent / "outside.txt"
        outside.write_text("keep")
        self.f.parent.mkdir()
        self.f.symlink_to(outside)
        said, calls = self.snapshot(lambda a: self.fail("no browser call"))
        self.assertEqual((said, calls), ("none (TC-1-fail.yml is a link)", []))
        self.assertEqual(outside.read_text(), "keep")
        shutil.rmtree(self.run_dir / "scratch")
        (self.run_dir / "scratch").symlink_to(self.run_dir.parent)
        self.assertEqual(self.snapshot(lambda a: self.fail("no browser call"))[0], "none (scratch/ is a link)")


class BatchPage(Page):
    """playwright-cli for run-cases, with each batch of steps (one run-code of steps.BATCH_JS) answered from
    `answers` in turn: {"out": [{k} | {k, v} | {k, capture} | {k, error, kind}], "href", "miss"?, "stopped"?}
    (an image that says shot is written where the batch's data put it). `batches`: the data of each batch, as the script
    carried it."""

    def __init__(self, clock, answers=(), **kw):
        super().__init__(clock, **kw)
        self.answers, self.batches = list(answers), []

    def answer(self, args):
        if args[:2] == ["--raw", "run-code"] and "const D = " in args[2] and IMAGE_RC not in args[2]:
            self.calls.append(["--raw", "run-code", "<batch>"])
            self.clock.t += self.cost
            data = json.loads(args[2].split("const D = ", 1)[1].split(";\n", 1)[0])
            self.batches.append(data)
            self.code, answer = args[2], self.answers.pop(0)
            if isinstance(answer, dict):
                if (answer.get("miss") or {}).get("shot") and (data.get("miss") or {}).get("png"):
                    Path(data["miss"]["png"]).write_bytes(sample_png(200, 120))
                by_k = {s["k"]: s for s in data.get("steps", [])}
                for item in answer.get("out") or ():
                    cap = item.get("capture") if isinstance(item, dict) else None
                    if isinstance(cap, dict) and cap.get("shot") and by_k.get(item.get("k"), {}).get("png"):
                        Path(by_k[item["k"]]["png"]).write_bytes(sample_png(200, 120))
            return (False, answer) if isinstance(answer, str) else (True, json.dumps(answer) + "\n")
        return super().answer(args)


class Batched(RunCasesBase):
    """The steps a batch can carry, and the checks between them, run in one fixed run-code (BATCH_JS): no process, no
    page snapshot written and no settle wait of a check's own a step; each check polls every 100 ms in the page's
    process; the case's end URL (and the mismatched element's box) come with the last batch. The steps and every value
    enter as JSON data only."""

    BATCH = True
    URL = f"{BASE}/form"

    def test_a_sections_cases_start_on_its_host_page_and_save_their_locators_under_the_section(self):
        """#28, ADR 0015: a section keeps its host page's URL. Each case goes to the host page (the section part is a
        key, not an address), the first one not at all when page-start left the host page open; its steps open the
        section first (the brief says so). What the steps saw work on the host page is the section's."""
        host, route = f"{BASE}/workspace", "/workspace#/section/group-a/settings/general"
        self.config(**CFG, sectionHosts=["/workspace"])
        case = {"ticket": "PROJ-1", "ac": "AC-1", "route": route, "priority": "P1", "steps": ["x"], "expected": "y"}
        plan = {**PLAN, "cases": [{**case, "id": "TC-1", "title": "a"}, {**case, "id": "TC-2", "title": "b"}]}
        run_folder.plan(self.d).write_text(json.dumps(plan))
        brief(self.d, slug="sec", route=route, extra=NOTHING)
        run_folder.trace(self.d, "sec").write_text(json.dumps({"t": "o", "v": "qa-mem:page-start"}) + "\n")
        answer = {"out": [{"k": 1}, {"k": 2, "v": "Saved"}], "urls": {"1": host}, "href": host}
        page = BatchPage(self.clock, [answer, answer])
        page.url = host  # where page-start left it
        steps_ = [
            ["click", "getByRole('treeitem', { name: 'Settings' })"],
            {"check": "getByRole('status')", "read": "text"},
        ]
        code, out, page = self.run_cases({"TC-1": steps_, "TC-2": steps_}, page, slug="sec")
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in page.calls if c[0] == "goto"], [["goto", host]])  # TC-2's
        recs = [json.loads(x) for x in run_folder.browser_file(self.d, "sec", "auto-locators").read_text().splitlines()]
        self.assertEqual({r["route"] for r in recs}, {route})

    def test_the_locators_a_batch_saw_work_go_to_the_sidecar_under_the_page_each_step_began_on(self):
        """Found live: 7 of 2,618 mapped locators were ever confirmed, as only a hand-sent record saved any."""
        answer = {
            "out": [{"k": 1}, {"k": 2, "v": "Saved"}, {"k": 3, "v": "0"}, {"k": 4, "v": "1"}, {"k": 5}],
            "urls": {"1": self.URL, "5": f"{BASE}/next?x=1"},
            "href": f"{BASE}/next",
        }
        script = {
            "TC-1": [["click", "locator('#app').contentFrame().getByTestId('save')"],
                     {"check": "getByRole('status')", "read": "text"},
                     {"check": "getByTestId('gone')", "read": "count", "expect": "0"},
                     {"check": "getByTestId('one')", "read": "count", "expect": "1"},
                     ["click", "getByRole('link', { name: 'Back' })"]],
        }  # fmt: skip
        code, out, _ = self.run_cases(script, BatchPage(self.clock, [answer]))
        self.assertEqual(code, 0, out)
        recs = [
            json.loads(x) for x in run_folder.browser_file(self.d, "form", "auto-locators").read_text().splitlines()
        ]
        self.assertEqual(
            [(r["route"], r["locator"], r["exact"]) for r in recs],
            [
                ("/form", "locator('#app').contentFrame().getByTestId('save')", True),
                ("/form", "getByRole('status')", True),
                ("/form", "getByTestId('one')", True),  # a count of 0 found nothing
                ("/next", "getByRole('link', { name: 'Back' })", True),
            ],
        )

    def test_on_a_framed_app_a_bare_locator_is_saved_as_it_ran_in_its_frame(self):
        frame = "locator('#app').contentFrame()."
        brief(self.d, extra=NOTHING + f"FRAME: this page loads in a frame: put `{frame}` in front of a locator\n")
        answer = {
            "out": [{"k": 1, "frame": frame}, {"k": 2}, {"k": 3, "v": "Saved", "frame": frame}],
            "urls": {"1": self.URL},
            "href": self.URL,
        }
        script = {"TC-1": [["click", "getByTestId('save')"], ["click", "#shell-menu"],
                           {"check": "getByRole('status')", "read": "text", "expect": "Saved"}]}  # fmt: skip
        code, out, page = self.run_cases(script, BatchPage(self.clock, [answer]))
        self.assertEqual(code, 0, out)
        self.assertEqual(page.batches[0]["frames"], [[frame, [["css", "#app"], ["frame"]]]])
        recs = [
            json.loads(x)["locator"]
            for x in run_folder.browser_file(self.d, "form", "auto-locators").read_text().splitlines()
        ]
        self.assertEqual(recs, [f"{frame}getByTestId('save')", "#shell-menu", f"{frame}getByRole('status')"])
        self.assertIn(f"step 3 check text {frame}getByRole('status'): 'Saved' match", out)

    def test_a_brief_without_a_frame_sends_none(self):
        answer = {"out": [{"k": 1}], "urls": {"1": self.URL}, "href": self.URL}
        _, _, page = self.run_cases({"TC-1": [["click", "getByTestId('save')"]]}, BatchPage(self.clock, [answer]))
        self.assertNotIn("frames", page.batches[0])

    def test_a_capture_whose_lookup_threw_saves_no_locator(self):
        """Found in review: a lookup that threw counted as found, and its locators were saved."""
        cap = {"error": "Execution context was destroyed"}
        out_ = [{"k": 1, "capture": cap}, {"k": 2, "v": "0"}]  # a NO MATCH: the case keeps its capture's line
        page = BatchPage(self.clock, [{"out": out_, "urls": {"1": self.URL}, "href": self.URL}])
        script = {"TC-1": [{"capture": "x", "target": "#a", "label": "A shown"}, NO_ROW]}
        code, out, _ = self.run_cases(script, page)
        self.assertIn("image_error: screenshot failed: Execution context was destroyed", out)
        self.assertFalse(run_folder.browser_file(self.d, "form", "auto-locators").exists())

    def test_a_capture_target_is_saved_in_the_frame_it_was_boxed_in(self):
        frame = "locator('#app').contentFrame()."
        brief(self.d, extra=NOTHING + f"FRAME: this page loads in a frame: put `{frame}` in front of a locator\n")
        cap = {
            "boxes": [[1, 2, 3, 4], [5, 6, 7, 8]],
            "vw": 200,
            "vh": 120,
            "frames": [frame, ""],
            "found": True,
            "shot": True,
        }
        out_ = [{"k": 1, "capture": cap}, {"k": 2, "v": "0"}]  # a NO MATCH: the case keeps its capture's image
        page = BatchPage(self.clock, [{"out": out_, "urls": {"1": self.URL}, "href": self.URL}])
        script = {"TC-1": [{"capture": "x", "target": ["#a", "#b"], "label": "Both shown"}, NO_ROW]}
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertIn(f"image: {self.d / 'evidence/TC-1-x.png'}", out)
        recs = [
            json.loads(x) for x in run_folder.browser_file(self.d, "form", "auto-locators").read_text().splitlines()
        ]
        self.assertEqual(
            [(r["locator"], r.get("top")) for r in recs], [(f"{frame}locator('#a')", None), ("#b", True)]
        )  # #b: looked for in the frame first, found outside it

    def test_one_found_outside_the_apps_frame_is_saved_as_such(self):
        answer = {"out": [{"k": 1, "top": True}], "urls": {"1": self.URL}, "href": self.URL}
        self.run_cases({"TC-1": [["click", "getByTestId('close')"]]}, BatchPage(self.clock, [answer]))
        recs = [
            json.loads(x) for x in run_folder.browser_file(self.d, "form", "auto-locators").read_text().splitlines()
        ]
        self.assertEqual([(r["locator"], r.get("top")) for r in recs], [("getByTestId('close')", True)])

    def test_a_failed_step_saves_no_locator(self):
        answer = {"out": [{"k": 1, "error": "x", "kind": "missing"}], "urls": {"1": self.URL}, "href": self.URL}
        self.run_cases({"TC-1": [["click", "getByTestId('save')"]]}, BatchPage(self.clock, [answer]))
        self.assertFalse(run_folder.browser_file(self.d, "form", "auto-locators").exists())

    def test_contiguous_steps_and_checks_are_one_call_with_their_values_as_data(self):
        evil = "'); process.exit(1); //${x}` "
        answer = {
            "out": [{"k": 1}, {"k": 2}, {"k": 3, "v": "Saved 130"}, {"k": 4, "v": "3"}],
            "href": self.URL,
        }
        page = BatchPage(self.clock, [answer])
        script = {
            "TC-1": [["type", "getByLabel('Speed')", evil, "--submit"], ["press", "Tab"],
                     {"check": "getByRole('status')", "read": "text", "expect": "Saved", "timeout": 2},
                     {"check": "locator('#prefs').contentFrame().getByRole('row')", "read": "count", "expect": "3"}],
        }  # fmt: skip
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertEqual(page.verbs(), ["requests", "goto", "run-code"])  # no step command, end-URL eval, count call
        # or image call: a passing case takes no image
        (data,) = page.batches
        self.assertEqual(
            data["steps"],
            [
                {"k": 1, "act": "type", "loc": [["label", "Speed", False]], "text": evil, "submit": True,
                 "target": "getByLabel('Speed')", "append": False},
                {"k": 2, "act": "press", "loc": None, "text": "Tab", "submit": False, "target": ""},
                {"k": 3, "read": "text", "loc": [["role", "status", None, False]], "want": "Saved", "ms": 2000,
                 "target": "getByRole('status')"},
                {"k": 4, "read": "count", "loc": [["css", "#prefs"], ["frame"], ["role", "row", None, False]],
                 "want": "3", "ms": 5000, "target": "locator('#prefs').contentFrame().getByRole('row')"},
            ],
        )  # fmt: skip
        self.assertEqual((data["settle"], data["flush"]), (500, 50))
        end = str(run_folder.staged(self.d / "evidence/TC-1.png"))  # its evidence name once evidence.finish checked it
        self.assertEqual(data["miss"], {"png": end, "plain": steps.UNBOXED_FAIL})  # at a NO MATCH, the case's image
        self.assertIs(data["last"], True)  # the case's last batch: its last act waits the settle before the end URL
        self.assertNotIn("end", data)  # no image on a pass
        self.assertEqual(page.code.replace(json.dumps(data), "__DATA__"), steps.BATCH_JS)  # the code itself is fixed
        self.assertNotIn(evil, page.code)
        self.assertIn("step 3 check text getByRole('status'): 'Saved 130' match", out)
        self.assertIn("step 4 check count locator('#prefs').contentFrame().getByRole('row'): '3' match", out)
        self.assertIn(f"end: {self.URL}", out)
        self.assertNotIn("image:", out)
        self.assertFalse((self.d / "evidence/TC-1.png").exists())

    def test_batched_capture_steps_of_a_failing_case_keep_their_images(self):
        answers = [
            {
                "out": [
                    {"k": 1},
                    {"k": 2, "capture": {"boxes": [[10, 10, 40, 20]], "vw": 200, "vh": 120, "shot": True}},
                    {"k": 3, "v": "Saving"},
                    {"k": 4, "capture": {"boxes": [], "vw": 200, "vh": 120, "shot": True}},
                ],
                "href": self.URL,
                "miss": END | {"boxes": [[10, 10, 40, 20]]},
            },
            {"out": [{"k": 1, "v": "Saved"}], "href": self.URL},
        ]
        page = BatchPage(self.clock, answers)
        script = {
            "TC-1": [
                ["click", "#open"],
                {"capture": "dropdown", "target": "getByRole('listbox')", "label": "Dropdown options visible"},
                {"check": "#toast", "read": "text", "expect": "Saved"},
                {"capture": "saved", "label": "Saved banner shown cleanly"},
            ],
            "TC-2": [{"check": "#toast", "read": "text", "expect": "Saved"}],
        }
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertNotIn("FAILED", out)
        self.assertIn("'Saving' NO MATCH", out)
        self.assertEqual(drawn.call_count, 3)
        self.assertEqual(drawn.call_args_list[0].args[1:], ([(10, 10, 40, 20)], "Dropdown options visible"))
        self.assertEqual(drawn.call_args_list[1].args[1:], ([], "Saved banner shown cleanly"))
        self.assertEqual(drawn.call_args_list[2].args[1:], ([(10, 10, 40, 20)], "TC-1: Saving"))
        for name in ("TC-1-dropdown.png", "TC-1-saved.png", "TC-1.png"):
            self.assertIn(f"image: {self.d / 'evidence' / name}", out)
            self.assertTrue((self.d / "evidence" / name).is_file())
        self.assertFalse((self.d / "evidence/TC-2.png").exists())  # TC-2 passed

    def test_a_passing_case_keeps_none_of_its_capture_images(self):
        """A capture step's image is taken while its case runs, before its result is known: a case that passes drops
        each one at its end with its line (a failed capture's too), and an image under the case's own name an earlier
        call left, so a pass leaves no image at all. A failing case keeps them (above)."""
        ev = self.d / "evidence"
        ev.mkdir(exist_ok=True)
        (ev / "TC-1.png").write_bytes(b"an earlier call's FAIL image")
        lost = {"status": "offscreen", "target": "getByRole('listbox')"}
        script = {"TC-1": [{"capture": "menu", "target": "getByRole('listbox')", "label": "Dropdown options visible"},
                           {"capture": "gone", "target": "#ghost", "label": "Ghost row shown here"},
                           ["click", "e7"],  # a ref: on its own, so the captures are an earlier batch's
                           {"check": STATUS, "read": "text", "expect": "Saved"},
                           {"capture": "saved", "label": "Saved banner shown cleanly"}]}  # fmt: skip
        answers = [{"out": [{"k": 1, "capture": CAP_OK}, {"k": 2, "capture": lost}], "href": self.URL},
                   {"out": [{"k": 4, "v": "Saved 130"}, {"k": 5, "capture": CAP_OK}], "href": self.URL}]  # fmt: skip
        code, out, page = self.run_cases(script, BatchPage(self.clock, answers))
        self.assertEqual(code, 0, out)
        self.assertEqual(page.verbs(), ["requests", "goto", "run-code", "click", "run-code"])  # no image call
        self.assertIn("'Saved 130' match", out)
        self.assertNotIn("image:", out)
        self.assertNotIn("image_error:", out)
        self.assertIn(f"end: {self.URL}", out)
        self.assertEqual(sorted(p.name for p in ev.iterdir()), [])  # nor a dot-temp file
        # the same script with a NO MATCH: every image it saved stays, with its line
        answers[1]["out"][0]["v"] = "Saving"
        code, out, page = self.run_cases(script, BatchPage(self.clock, answers))
        self.assertEqual(code, 0, out)
        self.assertIn("is not on screen after scrolling to it", out)  # the failed capture's line
        for name in ("TC-1-menu.png", "TC-1-saved.png"):
            self.assertIn(f"image: {ev / name}", out)
            self.assertTrue((ev / name).is_file())

    def test_a_case_image_that_failed_leaves_no_earlier_image_under_its_name(self):
        """#77, decision 5 of #74: the case's image a batch took at a NO MATCH, refused, removes an earlier TC-1.png as
        a capture step's failure removes its own file."""
        (self.d / "evidence").mkdir(exist_ok=True)
        png = self.d / "evidence/TC-1.png"
        for miss in ({"status": "occluded", "target": STATUS, "occluded": "header#top"},  # the lookup refused it
                     END | {"boxes": [[1, 2, 3]]}):  # fmt: skip  # the page's answer is refused
            with self.subTest(miss=miss):
                png.write_bytes(b"earlier")
                answer = {"out": [{"k": 1, "v": "Saving"}], "href": self.URL, "miss": miss}
                script = {"TC-1": [{"check": STATUS, "read": "text", "expect": "Saved", "timeout": 1}]}
                code, out, _ = self.run_cases(script, BatchPage(self.clock, [answer]))
                self.assertEqual(code, 0, out)
                self.assertIn("image_error:", out)
                self.assertFalse(png.exists(), out)
                self.assertEqual(sorted(p.name for p in png.parent.iterdir()), [], out)  # nor its dot-temp file

    def test_a_no_match_keeps_the_image_its_batch_took_at_the_mismatch(self):
        """#71 B2: the case's image was taken at its end, after the steps that followed a NO MATCH: a dialog a later step
        closed was gone from an image labelled with the value read in it. Each batch takes it at the case's first NO
        MATCH (D.miss) until one has; no batch after takes another, and no image call of its own does."""
        answers = [{"out": [{"k": 1, "v": "131"}], "href": self.URL, "miss": END | {"boxes": [[10, 10, 40, 20]]}},
                   {"out": [{"k": 3}], "href": self.URL}]  # fmt: skip
        script = {"TC-1": [{"check": "#speed", "read": "value", "expect": "130", "timeout": 1}, ["click", "e7"],
                           ["click", "#close"]]}  # fmt: skip
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, BatchPage(self.clock, answers))
        self.assertEqual(code, 0, out)
        png = self.d / "evidence/TC-1.png"
        self.assertEqual(page.batches[0]["miss"], {"png": str(run_folder.staged(png)), "plain": steps.UNBOXED_FAIL})
        self.assertNotIn("miss", page.batches[1])
        self.assertIs(page.batches[1]["last"], True)  # the last batch takes no image of its own
        self.assertNotIn("end", page.batches[1])
        self.assertEqual([c for c in page.calls if c[0] == "screenshot"] + page.shots, [])
        self.assertEqual(drawn.call_args.args[1:], ([(10, 10, 40, 20)], "TC-1: 131"))
        self.assertIn(f"image: {png}", out)
        self.assertTrue(png.is_file())

    def test_a_step_that_fails_after_a_no_match_takes_the_image_of_where_it_stopped(self):
        """The end image stays for a failed step: the page as the case stopped replaces the NO MATCH's image."""
        answer = {"out": [{"k": 1, "v": "131"}, {"k": 2, "error": "x", "kind": "missing"}], "href": self.URL,
                  "miss": END}  # fmt: skip
        script = {"TC-1": [{"check": "#speed", "read": "value", "expect": "130", "timeout": 1}, ["click", "#close"]]}
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, BatchPage(self.clock, [answer]))
        png = self.d / "evidence/TC-1.png"
        self.assertIn("FAILED step 2 click #close", out)
        self.assertEqual(page.verbs().count("screenshot"), 1)
        self.assertEqual(drawn.call_args.args[1:], ([], "TC-1: stopped, step 2 click #close"))
        self.assertTrue(png.is_file())
        self.assertFalse(run_folder.staged(png).exists())

    def test_without_pillow_the_browser_draws_the_case_images_box(self):
        """As on a locked-down machine (ADR 0011): the batch has the browser draw the box (D.mark) for its screenshot
        and the image is marked annotated, where it was a plain screenshot REPORT.md called "(not highlighted)"
        (changed 2026-12-04: every run-cases image is evidence's). No call of its own; an image with no box stays
        plain."""
        marked = END | {"boxes": [[10, 10, 40, 20]], "marked": True}
        answers = [{"out": [{"k": 1, "v": "Saving"}], "href": self.URL, "miss": marked},
                   {"out": [{"k": 1}], "href": self.URL}]  # fmt: skip
        script = {
            "TC-1": [{"check": "getByRole('status')", "read": "text", "expect": "Saved"}],
            "TC-2": [["press", "Tab"]],
        }
        with (
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(evidence, "annotate", return_value=False),
        ):
            code, out, page = self.run_cases(script, BatchPage(self.clock, answers))
        self.assertEqual(code, 0, out)
        self.assertEqual([b["mark"] for b in page.batches], [evidence.HIGHLIGHT_STYLE] * 2)
        self.assertEqual(page.verbs().count("run-code"), 2)  # one batch a case, its image in it
        tc1, tc2 = self.d / "evidence/TC-1.png", self.d / "evidence/TC-2.png"
        self.assertIs(evidence.png_annotated(tc1), True)
        self.assertIn(f"image: {tc1} (no label: Pillow is missing)", out)
        self.assertFalse(tc2.exists())  # TC-2 passed

    def test_a_mismatch_gets_its_image_and_the_end_url_from_the_same_call(self):
        answer = {"out": [{"k": 1, "v": "Saving"}, {"k": 2, "v": "x"}], "href": self.URL,
                  "miss": END | {"boxes": [[10, 10, 40, 20]]}}  # fmt: skip
        page = BatchPage(self.clock, [answer])
        script = {
            "TC-1": [{"check": "getByRole('status')", "read": "text", "expect": "Saved"},
                     {"check": "getByText('Total')", "read": "text"}],
        }  # fmt: skip
        with mock.patch("qa_sdet.evidence.annotate", return_value=True) as drawn:
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertIn("'Saving' NO MATCH ('Saved')", out)
        self.assertEqual(page.verbs(), ["requests", "goto", "run-code"])  # the image too: no call of its own
        self.assertEqual(drawn.call_args[0][1:], ([(10, 10, 40, 20)], "TC-1: Saving"))
        self.assertIn(f"end: {self.URL}", out)

    def test_a_navigation_or_a_step_the_batch_cant_carry_splits_it(self):
        """A reload, go-back or goto reads the answers the browser holds first (body-check --all) and runs on its own;
        so do find, tab-select, dialog-dismiss, a ref, a click with options and a locator form the batch doesn't
        read. Only the case's last batch says it is (D.last: its last act waits the settle before the end URL)."""
        swept = []

        def sweep(run, slug, seconds):
            swept.append(len(page.calls))

        answers = [
            {"out": [{"k": 1}, {"k": 2, "v": "Saved"}], "href": self.URL},
            {"out": [{"k": 9, "v": "true"}], "href": self.URL},
        ]
        page = BatchPage(self.clock, answers)
        script = {
            "TC-1": [["click", "getByRole('button', { name: 'Save' })"], {"check": "#toast", "read": "text"},
                     ["reload"], ["find", "Save"], ["click", "e12"], ["click", "#x", "--modifiers=Shift"],
                     ["click", "frameLocator('#f').getByRole('button')"], ["dialog-dismiss"],
                     {"check": "getByRole('heading')", "read": "visible"}],
        }  # fmt: skip
        with mock.patch.object(signals, "sweep_bodies", side_effect=sweep):
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertEqual(
            page.verbs(),
            ["goto", "run-code", "reload", "find", "click", "click", "click", "dialog-dismiss", "run-code"],
        )
        self.assertEqual(swept, [0, 2])  # before the case's start, and before the reload
        self.assertEqual([[s["k"] for s in b["steps"]] for b in page.batches], [[1, 2], [9]])
        self.assertEqual(["last" in b for b in page.batches], [False, True])

    def test_typing_pointer_and_key_steps_are_carried_as_data(self):
        """A typed text into a field (or the focused one), a drag from one locator to another, a wheel turn and a key
        held down and let go: one batch. A drag that names an end by ref, and go-forward, run on their own."""
        answers = [
            {"out": [{"k": k} for k in range(1, 7)], "href": self.URL},
            {"out": [{"k": 9}], "href": self.URL},
        ]
        page = BatchPage(self.clock, answers)
        script = {
            "TC-1": [["type", "#name", "qa", "--append"], ["type", "x"], ["drag", "getByText('Card 1')", "#done"],
                     ["mousewheel", "0", "-120.5"], ["keydown", "Shift"], ["keyup", "Shift"],
                     ["drag", "#a", "e7"], ["go-forward"], ["press", "Tab"]],
        }  # fmt: skip
        with mock.patch.object(signals, "sweep_bodies", return_value=None):
            code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertEqual(page.verbs(), ["goto", "run-code", "drag", "go-forward", "run-code"])
        self.assertEqual(
            page.batches[0]["steps"],
            [
                {"k": 1, "act": "type", "loc": [["css", "#name"]], "text": "qa", "submit": False, "target": "#name",
                 "append": True},
                {"k": 2, "act": "type", "loc": None, "text": "x", "submit": False, "target": ""},
                {"k": 3, "act": "drag", "loc": [["text", "Card 1", False]], "text": None, "submit": False,
                 "target": "getByText('Card 1')", "loc2": [["css", "#done"]], "target2": "#done"},
                {"k": 4, "act": "mousewheel", "loc": None, "text": None, "submit": False, "target": "", "dx": 0.0,
                 "dy": -120.5},
                {"k": 5, "act": "keydown", "loc": None, "text": "Shift", "submit": False, "target": ""},
                {"k": 6, "act": "keyup", "loc": None, "text": "Shift", "submit": False, "target": ""},
            ],
        )  # fmt: skip

    def test_a_failed_step_stops_its_case_says_why_and_the_next_case_runs(self):
        ghost = "getByRole('button', { name: 'Ghost' })"
        answers = [
            {"out": [{"k": 1}, {"k": 2, "error": f'"{ghost}" does not match any elements.', "kind": "missing"}],
             "href": self.URL},
            {"out": [{"k": 1, "error": "Error: strict mode violation: getByRole('row') resolved to 3 elements",
                      "kind": "strict"}], "href": self.URL},
        ]  # fmt: skip
        page = BatchPage(self.clock, answers)
        script = {
            "TC-1": [["press", "Tab"], ["click", ghost], ["press", "Tab"]],
            "TC-2": [["click", "getByRole('row')"]],
        }
        code, out, page = self.run_cases(script, page)
        self.assertEqual(code, 0, out)
        self.assertIn(f'FAILED step 2 click {ghost}: "{ghost}" does not match any elements.', out)
        self.assertIn("hint: nothing on the page matches it", out)
        self.assertIn("FAILED step 1 click getByRole('row'): Error: strict mode violation", out)
        self.assertIn("hint: it matches several elements", out)
        self.assertTrue((self.d / "scratch/TC-1-fail.yml").is_file())
        self.assertEqual(page.verbs().count("snapshot"), 2)
        self.assertEqual(out.count(f"end: {self.URL}"), 2)
        self.assertEqual(len(page.batches[0]["steps"]), 3)  # the batch stops at the failure itself

    def test_a_step_found_in_the_frame_and_outside_it_fails_with_how_to_choose(self):
        said = "\"#close\" matches in `locator('#app').contentFrame().` and the page outside its frames"
        page = BatchPage(self.clock, [{"out": [{"k": 1, "error": said, "kind": "ambiguous"}], "href": self.URL}])
        code, out, page = self.run_cases({"TC-1": [["click", "#close"]]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn(f"FAILED step 1 click #close: {said}", out)
        self.assertIn("hint: it matches both in a frame and outside it: name the frame", out)

    def test_a_first_step_missing_after_the_cases_own_load_says_the_page_was_reloaded(self):
        """Found live: a case's first step looked for a dialog the explorer had opened by hand; run-cases loaded the
        target first, so the dialog was gone. The hint says so, only when this case's load ran and step 1 found nothing."""
        ghost = "getByRole('dialog').getByRole('button', { name: 'Save' })"
        missing = lambda k: {"k": k, "error": f'"{ghost}" does not match any elements.', "kind": "missing"}
        reloaded = "(run-cases navigated to target first; include steps to open any dialog or menu)"
        answers = [{"out": [missing(1)], "href": self.URL}, {"out": [{"k": 1}, missing(2)], "href": self.URL}]
        script = {"TC-1": [["click", ghost]], "TC-2": [["press", "Tab"], ["click", ghost]]}
        code, out, page = self.run_cases(script, BatchPage(self.clock, answers))
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in page.calls if c[0] == "goto"], [["goto", self.URL]] * 2)
        hints = [x.strip() for x in out.splitlines() if x.strip().startswith("hint:")]
        self.assertEqual(hints, [f"hint: {steps.HINTS['missing']} {reloaded}", f"hint: {steps.HINTS['missing']}"])
        # the page as page-start left it (no load of the case's own): the plain hint
        trace = [{"t": "o", "v": "qa-mem:page-start"}]
        run_folder.trace(self.d, "form").write_text("".join(json.dumps(r) + "\n" for r in trace))
        page = BatchPage(self.clock, [{"out": [missing(1)], "href": self.URL}])
        page.url = self.URL
        code, out, page = self.run_cases({"TC-1": [["click", ghost]]}, page)
        self.assertEqual(code, 0, out)
        self.assertNotIn("goto", page.verbs())
        self.assertIn(f"hint: {steps.HINTS['missing']}\n", out)
        self.assertNotIn(reloaded, out)

    def test_a_batch_cut_by_the_time_cap_names_the_step_not_started(self):
        page = BatchPage(self.clock, [{"out": [{"k": 1}], "stopped": 2, "href": self.URL}])
        code, out, page = self.run_cases({"TC-1": [["press", "Tab"], ["press", "Tab"]]}, page)
        self.assertIn("FAILED step 2: not started: time cap", out)
        self.assertLess(page.batches[0]["budget"], steps.BUDGET * 1000 + 1)

    def test_a_batch_the_browser_tool_could_not_run_says_the_batch_failed(self):
        """#68 B6: the tool's failure is the whole batch's; its first step is not blamed."""
        page = BatchPage(self.clock, ["### Error\nboom"])
        code, out, page = self.run_cases({"TC-1": [["press", "Tab"], ["press", "Escape"]]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn("FAILED steps 1-2: the batch failed: boom", out)
        self.assertNotIn("FAILED step 1 ", out)
        self.assertTrue((self.d / "scratch/TC-1-fail.yml").is_file())


CAP_OK = {"boxes": [], "vw": 200, "vh": 120, "shot": True}  # a capture step's image, as the batch answers it
STATUS = "getByRole('status')"
NO_ROW = {"check": "#row", "read": "count", "expect": "1"}  # read "0": a NO MATCH that saves no locator (_worked)


class StaleImages(RunCasesBase):
    """#68 B1: the report finds a case's images by name (results.case_evidence_paths), so an earlier attempt's are no
    evidence of this one: the dispatch that gives the case again moves them aside (results.set_aside_evidence)."""

    BATCH = True

    def given_again(self, *names):
        """The earlier attempt's images of TC-1, then the dispatch that gives TC-1 again."""
        (self.d / "evidence").mkdir(exist_ok=True)
        for n in names:
            (self.d / "evidence" / n).write_bytes(sample_png(200, 120))
        results.set_aside_evidence(self.d, ["TC-1"])

    def test_a_passing_rerun_with_a_capture_shows_no_image(self):
        self.given_again("TC-1.png", "TC-1-old.png")  # the earlier attempt's FAIL image and a capture it named
        answer = {"out": [{"k": 1, "v": "Saved"}, {"k": 2, "capture": CAP_OK}], "href": BASE + "/form"}
        script = {"TC-1": [{"check": STATUS, "read": "text", "expect": "Saved"},
                           {"capture": "new", "label": "Saved banner after the save"}]}  # fmt: skip
        code, out, _ = self.run_cases(script, BatchPage(self.clock, [answer]))
        self.assertEqual(code, 0, out)
        self.assertEqual(results.case_evidence_paths(self.d, {"id": "TC-1"}), [])  # a pass keeps no image

    def test_an_end_image_that_failed_leaves_no_earlier_image_for_the_report(self):
        self.given_again("TC-1.png")
        end = {"error": "Target page, context or browser has been closed"}
        answer = {"out": [{"k": 1, "v": "Saving"}], "href": BASE + "/form", "miss": end}
        script = {"TC-1": [{"check": STATUS, "read": "text", "expect": "Saved", "timeout": 1}]}
        code, out, _ = self.run_cases(script, BatchPage(self.clock, [answer]))
        self.assertIn("image_error:", out)
        case = {"id": "TC-1", "evidence_error": "screenshot failed"}
        self.assertEqual(results.case_evidence_paths(self.d, case), [])  # this run took no image of TC-1

    def test_146_whitespace_normalization_matches_between_python_and_js(self):
        """#146: U+FEFF, ASCII control separators \\x1c-\\x1f, U+0085 and NBSP normalize identically in Python and JS."""
        for value, want in (
            ("Saved\ufeff", "Saved"),
            ("\ufeff  Saved \ufeff", "Saved"),
            ("Order\x1f42", "Order 42"),
            ("a\x1cb\x1dc\x1ed\u0085e\u00a0f", "a b c d e f"),
        ):
            with self.subTest(value=value):
                self.assertTrue(steps._matches("value", value, want))
                self.assertTrue(steps._matches("text", f"prefix {value} suffix", want))
        self.assertIn(r"[\s\x1c-\x1f\u0085]+", steps.BATCH_JS)
        self.assertIn(r"[\s\x1c-\x1f\u0085]+", steps.READ_POLL_JS)


class TornBatch(RunCasesBase):
    """#68 B6: a batch whose run-code call failed after a capture step's screenshot was written (a timeout, the
    browser tool killed mid-call). The image was never checked or annotated: none is left in evidence/, under its
    name or its temp name, and the failure is the batch's, not step 1's."""

    BATCH = True

    def test_an_image_the_torn_batch_wrote_is_removed(self):
        class Torn(BatchPage):
            def answer(self, args):
                if args[:2] == ["--raw", "run-code"] and "const D = " in args[2] and IMAGE_RC not in args[2]:
                    data = json.loads(args[2].split("const D = ", 1)[1].split(";\n", 1)[0])
                    for s in data["steps"]:
                        if s.get("png"):  # _shoot's page.screenshot ran, then the call was cut
                            Path(s["png"]).write_bytes(sample_png(200, 120))
                    self.calls.append(["--raw", "run-code", "<batch>"])
                    return False, "### Error\nTimeout 105000ms exceeded"
                return super().answer(args)

        script = {"TC-1": [["click", "#open"], {"capture": "menu", "label": "Dropdown options visible"},
                           ["click", "#slow"]]}  # fmt: skip
        (self.d / "evidence").mkdir(exist_ok=True)
        png = self.d / "evidence/TC-1-menu.png"
        png.write_bytes(b"an image taken earlier in this attempt")
        code, out, _ = self.run_cases(script, Torn(self.clock))
        self.assertEqual(code, 0, out)
        self.assertFalse(png.exists(), out)
        self.assertFalse(run_folder.staged(png).exists(), out)
        self.assertIn("FAILED steps 1-3: the batch failed: ", out)
        self.assertNotIn(str(png), out)


# A page as BATCH_JS drives it, in Node. Each locator is a CSS key into `state` ({n, visible, text, tag}); `acts[key]` is
# what a click on it does; `request(ms, then, nav)` is a request the page starts, answered ms later (then `then` runs).
# `log` holds what happened: [what, key or text or null, ms since the start (, the value read or the drag's end)].
FAKE_PAGE_JS = r"""
const t0 = Date.now(), at = () => Date.now() - t0, log = [], state = {}, acts = {}, listeners = new Set();
let href = 'http://qa.example.com/form';
const request = (ms, then, nav = false) => { log.push(['request', null, at()]);
  const answer = new Promise(ok => setTimeout(ok, ms)).then(() => { log.push(['answer', null, at()]); if (then) then(); return {finished: async () => null}; });
  const r = {isNavigationRequest: () => nav, resourceType: () => (nav ? 'document' : 'fetch'), response: () => answer};
  for (const f of [...listeners]) f(r);
  return r; };
const el = s => ({isConnected: true, tagName: s.tag || 'P', type: s.type || '', innerText: s.text, textContent: s.text,
  value: s.text, disabled: false, readOnly: false, getAttribute: () => null,
  checkVisibility: () => s.visible, getClientRects: () => (s.visible ? [1] : [])});
const loc = key => { const s = () => state[key] || {n: 0, visible: false, text: ''};
  const act = name => async () => { log.push([name, key, at()]);
    if (!s().n) throw new Error('Timeout 5000ms exceeded waiting for locator(' + key + ')');
    if (acts[key]) acts[key](); };
  return {key, first: () => loc(key), count: async () => s().n, isVisible: async () => s().n > 0 && s().visible,
    evaluate: async fn => { if (!s().n) throw new Error('Timeout 5000ms exceeded waiting for locator(' + key + ')');
      const v = fn(el(s())); log.push(['read', key, at(), v]); return v; },
    dragTo: async to => { log.push(['drag', key, at(), to.key]);
      if (!s().n || !(state[to.key] || {}).n) throw new Error('Timeout 5000ms exceeded waiting for locator');
      if (acts[key]) acts[key](); },
    click: act('click'), dblclick: act('dblclick'), press: act('press'), hover: act('hover'),
    selectOption: act('select'), check: act('check'), uncheck: act('uncheck'),
    locator: k => loc(key + ' ' + k), contentFrame: () => ({locator: k => loc(key + ' >> ' + k)})}; };
const page = {on: (e, f) => listeners.add(f), off: (e, f) => listeners.delete(f), url: () => href, locator: loc,
  evaluate: async fn => fn(), screenshot: async o => { log.push(['screenshot', o.path, at()]); },
  screencast: {hideOverlays: async () => { log.push(['hideOverlays', null, at()]); }},
  keyboard: {type: async t => log.push(['type', t, at()]), press: async k => log.push(['press', k, at()]),
    down: async k => log.push(['down', k, at()]), up: async k => log.push(['up', k, at()])},
  mouse: {wheel: async (x, y) => log.push(['wheel', x + ',' + y, at()])},
  mainFrame: () => ({waitForLoadState: async () => { log.push(['load', null, at()]); }})};
globalThis.innerWidth = 1280; globalThis.innerHeight = 800;
// evidence's in-page image (_shoot) as the batch calls it: each call's arguments in `shots`; a target the scene lacks
// is missing, the rest boxed
const shots = [];
const fakeShoot = async (targets, png, plain, mark) => { shots.push({targets: targets.map(t => t.raw), png, plain, mark});
  const gone = targets.find(t => !(state[t.raw] || {}).n);
  if (gone && !(plain || []).includes('missing')) return {status: 'missing', target: gone.raw};
  return {boxes: gone ? [] : targets.map(() => [1, 2, 3, 4]), vw: 1280, vh: 800, href, ...(gone ? {unboxed: 'missing'} : {}),
    ...(png ? {shot: true} : {})}; };
"""
SHOOT = "const _shoot = async (targets, png, plain, mark) => {"  # the batch's images, faked in Node (fakeShoot)


@unittest.skipUnless(shutil.which("node"), "needs node to run BATCH_JS")
class NodeBatch(unittest.TestCase):
    """BATCH_JS run in Node on FAKE_PAGE_JS, with a 160 ms settle."""

    SETTLE, FLUSH = 160, 20

    def batch(self, scene, script, last=False, frames=None, miss=None, budget=5000):
        """BATCH_JS's answer, its log, its images' arguments (shots: evidence's _shoot faked) and the request listeners
        left, for the steps of script on the page scene sets (`last`: the case's last batch, D.last; `miss`: D.miss, the
        image a case with no NO MATCH yet takes at its first; `budget`: the call's time cap, ms)."""
        items = [steps.batch_item(k, s) for k, s in enumerate(script, 1)]
        for it in items:
            if it and "capture" in it:
                it["png"] = f"/tmp/cap-{it['k']}.png"
        data = {"steps": items, "budget": budget, "settle": self.SETTLE, "flush": self.FLUSH}
        if last:
            data["last"] = True
        if miss:
            data["miss"] = {"png": None, "plain": ["f"]} | miss
        if frames:
            data["frames"] = frames
        self.assertEqual(steps.BATCH_JS.count(SHOOT), 1)
        code = steps.BATCH_JS.replace(SHOOT, "const _shoot = fakeShoot, _real = async (targets, png, plain, mark) => {")
        js = (
            f"{FAKE_PAGE_JS}{scene}\n({code.replace('__DATA__', json.dumps(data))})(page).then("
            "res => { console.log(JSON.stringify({res, log, shots, ms: at(), listeners: listeners.size})); process.exit(0); },"
            " e => { console.error(String(e)); process.exit(1); });"
        )
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    @staticmethod
    def find(got, what, key=None):
        """(place in the log, ms) of the first `what` (on key)."""
        return next((i, e[2]) for i, e in enumerate(got["log"]) if e[0] == what and (key is None or e[1] == key))

    def when(self, got, what, key=None):
        """The ms of the first `what` (on key)."""
        return self.find(got, what, key)[1]

    def read_after(self, got, key, clicked):
        """[ms, value] of the first read of key after the click on `clicked` (not the look before it)."""
        start = self.find(got, "click", clicked)[0]
        return next(e[2:] for e in got["log"][start:] if e[0] == "read" and e[1] == key)


class BatchSettle(NodeBatch):
    """After a click, a submit or an Enter, BATCH_JS waits its settle only when the next step could meet the page as it
    was before the click: a target already shown (a row a debounced filter is about to replace), a check with no expect,
    or one whose expected value the page shows already (a negative check). Otherwise the next step's own wait (Playwright's
    for its target, the check's polling) covers it. Every request the click started is answered first, and so are the
    requests their answers start (a delete, then the list again)."""

    def test_a_click_whose_next_target_is_not_shown_yet_leaves_the_wait_to_that_step(self):
        scene = "state['#add'] = {n: 1, visible: true}; state['#name'] = {n: 1, visible: false, tag: 'INPUT'};" \
                "acts['#add'] = () => { state['#name'].visible = true; };"  # fmt: skip
        got = self.batch(scene, [["click", "#add"], ["type", "#name", "qa-sdet-1"]])
        self.assertEqual(got["res"]["out"], [{"k": 1}, {"k": 2}])
        self.assertLess(self.when(got, "click", "#name"), 100)  # the flush only, not the settle

    def test_a_click_before_typing_into_a_field_shown_already_waits_the_settle(self):
        """A targeted type clicks its field first: like a click on a shown target, it could land on the field a
        debounced re-render is about to replace (or reset), so the click before it waits the settle (as `fill` did)."""
        scene = "state['#add'] = {n: 1, visible: true}; state['#name'] = {n: 1, visible: true, tag: 'INPUT'};"
        got = self.batch(scene, [["click", "#add"], ["type", "#name", "qa-sdet-1"]])
        self.assertEqual(got["res"]["out"], [{"k": 1}, {"k": 2}])
        self.assertGreaterEqual(self.when(got, "click", "#name"), self.SETTLE - 10)

    def test_a_click_that_starts_a_request_waits_for_its_answer_not_the_settle(self):
        scene = "state['#save'] = {n: 1, visible: true}; state['#toast'] = {n: 1, visible: true, text: ''};" \
                "acts['#save'] = () => request(10, () => { state['#toast'].text = 'Saved'; });"  # fmt: skip
        check = {"check": "#toast", "read": "text", "expect": "Saved", "timeout": 1}
        got = self.batch(scene, [["click", "#save"], check])
        first = self.read_after(got, "#toast", "#save")
        self.assertEqual(first[1], "Saved")  # its answer came before the check's first read
        self.assertLess(first[0], 100)
        self.assertEqual(got["res"]["out"][1], {"k": 2, "v": "Saved"})

    def test_a_click_before_typing_does_not_wait_the_settle(self):
        scene = "state['#hours'] = {n: 1, visible: true};"
        got = self.batch(scene, [["click", "#hours"], ["type", "09"]])
        self.assertLess(self.when(got, "type"), 100)

    def test_the_last_click_waits_the_settle_only_in_the_batch_that_reads_the_end(self):
        """A batch that is not its case's last ends where the next step runs on its own, after playwright-cli's own
        settle; the case's last batch (D.last) reads the end URL itself, and the next case's body-check reads what the
        click started, so its last click waits."""
        scene = "state['#go'] = {n: 1, visible: true};" \
                "acts['#go'] = () => request(10, () => { href = 'http://qa.example.com/done'; });"  # fmt: skip
        got = self.batch(scene, [["click", "#go"]])
        self.assertEqual(got["res"]["href"], "http://qa.example.com/done")  # the answer came before the URL was read
        self.assertLess(got["ms"], 100)
        got = self.batch(scene, [["click", "#go"]], last=True)
        self.assertEqual(got["res"]["href"], "http://qa.example.com/done")
        self.assertGreaterEqual(got["ms"], self.SETTLE - 10)

    def test_a_click_before_one_on_a_shown_target_waits_out_a_debounced_refetch(self):
        """A filter refetches its list 80 ms after the click: the next click, on a row shown before it, must not land on
        that stale row. One settle, then the request's answer, not a second settle."""
        scene = "state['#cams'] = {n: 1, visible: true}; state['#row'] = {n: 1, visible: true, text: 'Sensor A1'};" \
                "acts['#cams'] = () => setTimeout(() => request(10, () => { state['#row'] = {n: 0}; }), 80);"  # fmt: skip
        got = self.batch(scene, [["click", "#cams"], ["click", "#row"]])
        self.assertEqual(got["res"]["out"][1].get("kind"), "missing")  # the row went: no click on the stale one
        self.assertGreaterEqual(self.when(got, "click", "#row"), self.SETTLE - 10)
        self.assertLess(self.when(got, "click", "#row"), 280)

    def test_a_check_with_no_expect_or_one_the_page_already_shows_waits_the_settle(self):
        """A negative check (the error not shown) would pass on the page before the click; a check with no expect would
        read it. Both wait the settle, then read what the debounced request brought."""
        scene = "state['#save'] = {n: 1, visible: true}; state['#err'] = {n: 1, visible: false, text: ''};" \
                "acts['#save'] = () => setTimeout(() => request(10, () => { state['#err'].visible = true; }), 80);"  # fmt: skip
        for expect in ({"expect": "false", "timeout": 0.2}, {}):
            with self.subTest(expect=expect):
                got = self.batch(scene, [["click", "#save"], {"check": "#err", "read": "visible", **expect}])
                first = self.read_after(got, "#err", "#save")
                self.assertEqual(first[1], "true")
                self.assertGreaterEqual(first[0], self.SETTLE - 10)
                self.assertLess(first[0], 280)  # no second settle after the request's answer
                self.assertEqual(got["res"]["out"][1]["v"], "true")

    def test_requests_an_answer_starts_are_answered_before_the_next_step(self):
        """notes.html's delete: the DELETE's answer starts the list's GET. The next step waits for both."""
        scene = "state['#del'] = {n: 1, visible: true};" \
                "acts['#del'] = () => request(200, () => request(250));"  # fmt: skip
        got = self.batch(scene, [["click", "#del"], ["press", "Tab"]])
        self.assertEqual([e[0] for e in got["log"] if e[0] in ("answer", "press")], ["answer", "answer", "press"])

    def test_a_click_that_navigates_waits_for_the_load_not_the_settle(self):
        scene = "state['#link'] = {n: 1, visible: true}; state['#next'] = {n: 1, visible: true};" \
                "acts['#link'] = () => request(5, null, true);"  # fmt: skip
        got = self.batch(scene, [["click", "#link"], ["click", "#next"]])
        self.assertLess(self.find(got, "load"), self.find(got, "click", "#next"))
        self.assertLess(self.when(got, "click", "#next"), 100)

    def test_a_page_that_keeps_polling_is_drained_three_rounds_at_most(self):
        scene = "state['#poll'] = {n: 1, visible: true};" \
                "acts['#poll'] = () => { const tick = () => { request(5); setTimeout(tick, 15); }; tick(); };"  # fmt: skip
        got = self.batch(scene, [["click", "#poll"], ["press", "Tab"]])
        self.assertLess(self.when(got, "press"), 150)

    def test_a_click_that_fails_waits_nothing_and_leaves_no_listener(self):
        got = self.batch("", [["click", "#ghost"], ["press", "Tab"]])
        self.assertEqual(got["res"]["out"][0]["kind"], "missing")
        self.assertEqual((got["listeners"], len(got["res"]["out"])), (0, 1))
        self.assertLess(got["ms"], 50)

    def test_a_drag_or_a_wheel_turn_waits_for_what_it_started(self):
        """A drop saves the card's new column; a wheel turn loads the next rows: the next step meets their answer."""
        scene = "state['#card'] = {n: 1, visible: true}; state['#done'] = {n: 1, visible: true};" \
                "state['#rows'] = {n: 1, visible: true, text: '10'};" \
                "page.mouse.wheel = async (x, y) => { log.push(['wheel', x + ',' + y, at()]);" \
                "  request(30, () => { state['#rows'].text = '20'; }); };"  # fmt: skip
        check = {"check": "#rows", "read": "text", "expect": "20", "timeout": 1}
        got = self.batch(scene, [["mousewheel", "0", "600"], check])
        wheel = self.find(got, "wheel")[0]
        first = next(e for e in got["log"][wheel:] if e[0] == "read")  # not the look before the turn
        self.assertGreater(first[2], self.when(got, "answer"))
        self.assertEqual(first[3], "20")
        self.assertEqual(got["res"]["out"][1], {"k": 2, "v": "20"})
        got = self.batch(scene + "acts['#card'] = () => request(30);", [["drag", "#card", "#done"], ["press", "Tab"]])
        self.assertLess(self.find(got, "answer"), self.find(got, "press"))


APP = "locator('#app').contentFrame()."


class BatchFrames(NodeBatch):
    """Found live: on a framed app the explorer skipped FROM CODE's bare locators (each needed the frame typed in front)
    and clicked find refs, so nothing was confirmed. With the brief's FRAME: frames (D.frames) a locator that names no
    frame is looked for in them first, then in the top document, and its answer says which frame it ran in."""

    FRAMES = [[APP, [["css", "#app"], ["frame"]]]]

    def framed(self, scene, script):
        return self.batch(scene, script, frames=self.FRAMES)

    def test_a_bare_locator_runs_in_the_frame_else_in_the_top_document(self):
        got = self.framed("state['#app >> #save'] = {n: 1, visible: true};", [["click", "#save"]])
        self.assertEqual(got["res"]["out"], [{"k": 1, "frame": APP}])
        self.assertTrue(self.find(got, "click", "#app >> #save"))
        got = self.framed("state['#save'] = {n: 1, visible: true};", [["click", "#save"]])
        self.assertEqual(got["res"]["out"], [{"k": 1, "top": True}])  # the shell's own control, in no frame
        self.assertTrue(self.find(got, "click", "#save"))

    def test_one_in_both_the_frame_and_the_top_document_is_clicked_in_neither(self):
        """A Close in the shell and one in the frame: picking either could press the wrong one under MAY CHANGE."""
        scene = "state['#app >> #close'] = {n: 1, visible: true}; state['#close'] = {n: 1, visible: true};"
        got = self.framed(scene, [["click", "#close"]])
        self.assertEqual(got["res"]["out"][0]["kind"], "ambiguous")
        self.assertIn(APP, got["res"]["out"][0]["error"])
        self.assertNotIn("click", [e[0] for e in got["log"]])
        named = self.framed(scene, [["click", "locator('#app').contentFrame().locator('#close')"]])
        self.assertEqual(named["res"]["out"], [{"k": 1}])  # naming the frame settles it

    def test_one_drawn_late_is_waited_for_and_one_that_names_its_frame_is_left_alone(self):
        scene = "setTimeout(() => { state['#app >> #late'] = {n: 1, visible: true}; }, 200);" \
                "state['#other >> #save'] = {n: 1, visible: true};"  # fmt: skip
        got = self.framed(scene, [["click", "#late"], ["click", "locator('#other').contentFrame().locator('#save')"]])
        self.assertEqual(got["res"]["out"], [{"k": 1, "frame": APP}, {"k": 2}])
        self.assertLess(self.when(got, "click", "#app >> #late"), 1000)

    def test_a_negative_check_needs_no_wait_and_a_missing_one_says_so_at_its_end(self):
        absent = {"check": "#gone", "read": "visible", "expect": "false", "timeout": 3}
        got = self.framed("", [absent])
        self.assertEqual(got["res"]["out"], [{"k": 1, "v": "false", "frame": APP}])
        self.assertLess(got["ms"], 1000)  # absent from every frame at once: no poll
        shown = absent | {"timeout": 0.3}
        got = self.framed("state['#app >> #gone'] = {n: 1, visible: true, text: 'x'};", [shown])
        self.assertEqual(got["res"]["out"], [{"k": 1, "v": "true", "frame": APP}])  # a NO MATCH, read in the frame
        got = self.framed("", [{"check": "#none", "read": "text", "timeout": 0.3}])
        self.assertEqual(got["res"]["out"][0]["kind"], "missing")

    def test_a_drag_finds_each_end_where_it_is(self):
        scene = "state['#app >> #card'] = {n: 1, visible: true}; state['#done'] = {n: 1, visible: true};"
        got = self.framed(scene, [["drag", "#card", "#done"]])
        self.assertEqual(got["res"]["out"], [{"k": 1, "frame": APP, "top2": True}])
        self.assertEqual(got["log"][self.find(got, "drag")[0]][1:4:2], ["#app >> #card", "#done"])


class BatchTimeCap(NodeBatch):
    """#170: a check that starts near the call's time cap had its wait cut at the cap and the value read then was
    answered as its result, a NO MATCH with the mismatch's image. Its answer now says the cap cut it (capped)."""

    SCENE = "state['#toast'] = {n: 1, visible: true, text: 'Saving'}; setTimeout(() => { state['#toast'].text = 'Saved'; }, 1000);"
    CHECK = {"check": "#toast", "read": "text", "expect": "Saved", "timeout": 5}

    def test_a_check_the_cap_cut_says_so_and_takes_no_mismatch_image(self):
        for frames in (None, BatchFrames.FRAMES):
            with self.subTest(frames=frames):
                got = self.batch(self.SCENE, [self.CHECK], miss={"png": "/tmp/TC-1.png"}, budget=300, frames=frames)
                (r,) = got["res"]["out"]
                self.assertEqual((r.get("v"), r.get("capped")), ("Saving", True), got["res"])
                self.assertEqual((got["shots"], "miss" in got["res"]), ([], False))

    def test_a_check_its_own_timeout_ended_is_not_capped(self):
        got = self.batch(self.SCENE, [self.CHECK | {"timeout": 0.2}], miss={"png": "/tmp/TC-1.png"}, budget=3000)
        self.assertEqual(got["res"]["out"], [{"k": 1, "v": "Saving"}])
        self.assertEqual(len(got["shots"]), 1)  # the NO MATCH's image
        got = self.batch(self.SCENE, [self.CHECK], budget=3000)  # its value comes before the cap
        self.assertEqual(got["res"]["out"], [{"k": 1, "v": "Saved"}])


class BatchActs(NodeBatch):
    """What BATCH_JS does for a step that types, drags, scrolls or holds a key: a person's own actions, with Playwright's
    checks that the element is there, shown and takes the event; no value set at once, no delay between keys."""

    @staticmethod
    def acts(got):
        return [e[:2] + e[3:] for e in got["log"] if e[0] not in ("read", "request", "answer")]

    def test_a_targeted_type_clicks_its_field_clears_only_what_it_holds_and_types(self):
        clear = [["press", "ControlOrMeta+a"], ["press", "Backspace"]]
        for text, step, want in (
            ("old", ["type", "#f", "new"], [["click", "#f"], *clear, ["type", "new"]]),
            ("", ["type", "#f", "new"], [["click", "#f"], ["type", "new"]]),  # empty: no stray Backspace
            ("old", ["type", "#f", " more", "--append"], [["click", "#f"], ["type", " more"]]),
            ("old", ["type", "#f", ""], [["click", "#f"], *clear]),
            ("", ["type", "#f", "x", "--submit"], [["click", "#f"], ["type", "x"], ["press", "#f"]]),
            ("", ["type", "x", "--submit"], [["type", "x"], ["press", "Enter"]]),
        ):
            with self.subTest(step=step, text=text):
                got = self.batch(f"state['#f'] = {{n: 1, visible: true, tag: 'INPUT', text: '{text}'}};", [step])
                self.assertEqual(got["res"]["out"], [{"k": 1}])
                self.assertEqual(self.acts(got), want)

    def test_a_targeted_type_never_clicks_what_is_no_text_field(self):
        for tag in ("'BUTTON'", "'INPUT', type: 'checkbox'", "'SELECT'"):
            with self.subTest(tag=tag):
                got = self.batch(
                    f"state['#f'] = {{n: 1, visible: true, tag: {tag}, text: 'x'}};", [["type", "#f", "y"]]
                )
                (r,) = got["res"]["out"]
                self.assertIn("not a text field", r.get("error", ""))
                self.assertEqual(self.acts(got), [])
        got = self.batch("", [["type", "#ghost", "y"]])
        self.assertEqual(got["res"]["out"][0]["kind"], "missing")

    def test_drag_wheel_and_held_keys_are_the_pointer_and_the_keyboard(self):
        scene = "state['#card'] = {n: 1, visible: true}; state['#done'] = {n: 1, visible: true};"
        script = [["drag", "#card", "#done"], ["mousewheel", "0", "-120.5"], ["keydown", "Shift"], ["keyup", "Shift"]]
        got = self.batch(scene, script)
        self.assertEqual(got["res"]["out"], [{"k": k} for k in range(1, 5)])
        self.assertEqual(
            self.acts(got), [["drag", "#card", "#done"], ["wheel", "0,-120.5"], ["down", "Shift"], ["up", "Shift"]]
        )
        got = self.batch("state['#card'] = {n: 1, visible: true};", [["drag", "#card", "#gone"]])
        self.assertEqual(got["res"]["out"][0]["kind"], "missing")
        self.assertIn('"#gone" does not match', got["res"]["out"][0]["error"])

    def test_capture_step_runs_inline_and_missing_target_does_not_stop_case(self):
        scene = "state['#menu'] = {n: 1, visible: true}; state['#toast'] = {n: 1, visible: true, text: 'Saved'};"
        script = [
            {"capture": "menu", "target": "#menu", "label": "Dropdown options visible"},
            {"capture": "miss", "target": "#ghost", "label": "Missing target capture"},
            {"check": "#toast", "read": "text", "expect": "Saved"},
        ]
        got = self.batch(scene, script, last=True)
        out = got["res"]["out"]
        self.assertEqual(out[0]["capture"]["boxes"], [[1, 2, 3, 4]])
        self.assertTrue(out[0]["capture"]["shot"])
        self.assertEqual(out[1]["capture"]["status"], "missing")
        self.assertEqual(out[2], {"k": 3, "v": "Saved"})  # case kept running after capture error
        self.assertNotIn("end", got["res"])  # a pass takes no case image
        self.assertEqual([(x["targets"], x["png"], x["plain"]) for x in got["shots"]],
                         [(["#menu"], "/tmp/cap-1.png", []), (["#ghost"], "/tmp/cap-2.png", [])])  # fmt: skip

    def test_the_case_image_boxes_the_first_mismatch_and_a_pass_takes_none(self):
        scene = "state['#toast'] = {n: 1, visible: true, text: 'Saved'}; state['#title'] = {n: 1, visible: true, text: 'Form'};"
        check = lambda key, want: {"check": key, "read": "text", "expect": want, "timeout": 0.2}
        miss = {"png": "/tmp/TC-1.png"}
        got = self.batch(scene, [check("#toast", "Nope"), check("#title", "Nope")], last=True, miss=miss)
        self.assertEqual([(s["targets"], s["plain"]) for s in got["shots"]], [(["#toast"], ["f"])])  # the first, once
        self.assertEqual(("miss" in got["res"], "end" in got["res"]), (True, False))
        # a NO MATCH an earlier batch took the image of: no D.miss, so no image at all
        self.assertEqual(self.batch(scene, [check("#toast", "Nope")], last=True)["shots"], [])
        # a pass, its last batch's or not, whatever it checked: no image
        for script in ([check("#toast", "Saved"), check("#title", "Form")], [["press", "Tab"]],
                       [{"check": "#gone", "read": "count", "expect": "0"}]):  # fmt: skip
            for last in (True, False):
                with self.subTest(script=script, last=last):
                    got = self.batch(scene, script, last=last, miss=miss)
                    self.assertEqual((got["shots"], "end" in got["res"], "miss" in got["res"]), ([], False, False))


SHOOT_AT = (  # fakeShoot, also logging when it ran
    "const _fs = fakeShoot; fakeShoot = async (...a) => { log.push(['shoot', null, at()]); return _fs(...a); };"
)


class BatchImages(NodeBatch):
    """#71: when the batch takes its images. A NO MATCH's at the mismatch, while what the check read is there; a
    capture's after what the act before it started has been drawn, and so is the case's end."""

    def batch(self, scene, script, last=False, frames=None, miss=None):
        # fakeShoot is a const in FAKE_PAGE_JS: rebound through a let for SHOOT_AT
        with mock.patch(f"{__name__}.FAKE_PAGE_JS", FAKE_PAGE_JS.replace("const fakeShoot = ", "let fakeShoot = ")):
            return super().batch(scene + SHOOT_AT, script, last, frames, miss)

    def test_a_capture_after_a_hover_waits_for_what_the_hover_shows(self):
        """B3: only a click, dblclick, drag, wheel turn or Enter waited the settle; after a hover, a select, a check, a
        typed text or another key the capture was taken at once (a check polls; a capture does not)."""
        scene = ("state['#help'] = {n: 1, visible: true};"
                 "acts['#help'] = () => setTimeout(() => { state['#tip'] = {n: 1, visible: true}; }, 100);")  # fmt: skip
        script = [["hover", "#help"], {"capture": "tip", "target": "#tip", "label": "Tooltip shows the rule"}]
        clicked = self.batch(scene, [["click", "#help"], *script[1:]])
        self.assertNotIn("status", clicked["res"]["out"][1]["capture"])  # control: a click waits the settle
        got = self.batch(scene, script)
        self.assertNotIn("status", got["res"]["out"][1]["capture"], got["res"]["out"])  # the tooltip was there

    def test_a_capture_after_typing_into_a_debounced_filter_shows_the_filtered_list(self):
        scene = ("state['#rows'] = {n: 3, visible: true, text: '3 rows'};"
                 "page.keyboard.type = async t => { log.push(['type', t, at()]);"
                 "  setTimeout(() => { state['#rows'].text = '1 row'; state['#all'] = {n: 0}; }, 120); };"
                 "state['#all'] = {n: 1, visible: true};")  # fmt: skip
        script = [["type", "Sensor A1"], {"capture": "filtered", "target": "#all", "label": "Filter leaves one row"}]
        got = self.batch(scene, script)
        shoot, typed = self.when(got, "shoot"), self.when(got, "type")
        self.assertGreaterEqual(shoot - typed, self.SETTLE - 10, got["log"])

    def test_every_act_waits_the_settle_before_the_cases_end_and_none_before_a_check(self):
        """B3, at the case's end (D.last): what a hover, a select, a box ticked, a typed text or a key starts is drawn
        and answered before the end URL is read; a check after one polls for its own value, so nothing waits there."""
        scene = "state['#f'] = {n: 1, visible: true, tag: 'INPUT', text: ''};"
        for act, logged in ((["hover", "#f"], "hover"), (["select", "#f", "B"], "select"), (["check", "#f"], "check"),
                            (["uncheck", "#f"], "uncheck"), (["type", "#f", "x"], "type"), (["press", "Tab"], "press"),
                            (["keydown", "Shift"], "down"), (["keyup", "Shift"], "up")):  # fmt: skip
            with self.subTest(act=act):
                got = self.batch(scene, [act], last=True)
                self.assertGreaterEqual(got["ms"] - self.when(got, logged), self.SETTLE - 10, got["log"])
                got = self.batch(scene, [act])
                self.assertLess(got["ms"], 100, got["log"])  # not the case's last batch: no settle
                got = self.batch(scene, [act, {"check": "#f", "read": "visible", "expect": "true"}])
                self.assertLess(got["ms"], 100, got["log"])  # the check polls: no settle

    def test_a_mismatchs_image_is_taken_while_the_mismatched_element_is_there(self):
        """B2: the case's image was taken at the case's end. A NO MATCH in a dialog, then the step that closes it: the
        box was gone and the image (labelled with the mismatched value) showed the page without the dialog."""
        scene = ("state['#dlg'] = {n: 1, visible: true, text: 'Saving'}; state['#close'] = {n: 1, visible: true};"
                 "acts['#close'] = () => { state['#dlg'] = {n: 0}; };")  # fmt: skip
        script = [{"check": "#dlg", "read": "text", "expect": "Saved", "timeout": 0.2}, ["click", "#close"]]
        got = self.batch(scene, script, last=True, miss={"png": "/tmp/TC-1.png", "plain": ["f"]})
        self.assertNotIn("unboxed", got["res"]["miss"], got["res"])
        self.assertEqual(got["shots"], [{"targets": ["#dlg"], "png": "/tmp/TC-1.png", "plain": ["f"], "mark": None}])
        self.assertLess(self.find(got, "shoot"), self.find(got, "click", "#close"))  # before it, in the log
        self.assertNotIn("end", got["res"])


class LiveTrace(RunCasesBase):
    """Found by the perf review: the TC-1 skip of a load right after page-start read the trace the marker's stop keeps,
    which a live run doesn't have yet. It reads the live trace (qa-out/.active.progress) of the marker that names this
    run and page; and a call that can't skip the load doesn't read the page's URL first (an eval and its settle)."""

    def marker(self, slug="form", expired=False):
        """The live run marker of this run's page `slug` (dispatch starts it); its `expires`, which its lines carry."""
        from qa_sdet import ops

        ops.marker_start(self.proj, run_dir=self.d, slug=slug)
        f = self.home / ".active"
        m = json.loads(f.read_text())
        if expired:
            m["expires"] = 1000.0
            f.write_text(json.dumps(m))
        return m["expires"]

    def progress(self, expires, *records):
        (self.home / ".active.progress").write_text("".join(json.dumps({"e": expires, **r}) + "\n" for r in records))

    def run_from(self, url):
        page = Page(self.clock, texts={"getByRole('status')": ["Saved"]})
        page.url = url
        code, out, page = self.run_cases({"TC-1": [{"check": "getByRole('status')", "read": "text"}]}, page)
        self.assertEqual(code, 0, out)
        return page

    def test_the_live_trace_of_this_page_lets_the_first_case_skip_its_load(self):
        e = self.marker()
        self.progress(e, {"t": "q", "k": "a"}, {"t": "o", "v": "qa-mem:page-start"}, {"t": "q", "k": "b"})
        page = self.run_from(f"{BASE}/form")
        self.assertNotIn("goto", page.verbs())
        self.assertIn(["--raw", "eval", "location.href"], page.calls)  # where page-start left it, read once
        self.progress(e, {"t": "o", "v": "qa-mem:page-start"}, {"t": "pw", "v": "click"})
        self.assertIn("goto", self.run_from(f"{BASE}/form").verbs())
        self.progress("other", {"t": "o", "v": "qa-mem:page-start"})  # another marker's lines
        self.assertIn("goto", self.run_from(f"{BASE}/form").verbs())

    def test_a_marker_of_another_page_or_an_expired_one_reads_the_kept_trace(self):
        run_folder.trace(self.d, "form").write_text(json.dumps({"t": "o", "v": "qa-mem:page-start"}) + "\n")
        for e in (self.marker(slug="list"), self.marker(expired=True)):
            self.progress(e, {"t": "pw", "v": "click"})  # not this page's live trace
            self.assertNotIn("goto", self.run_from(f"{BASE}/form").verbs())

    def test_no_fresh_start_reads_no_url_first(self):
        page = self.run_from(f"{BASE}/form")
        self.assertEqual(page.verbs()[:2], ["requests", "goto"])  # its body-check, then the load: no URL read first
        page = Page(self.clock, is_open=False)
        code, out, _ = self.run_cases({"TC-1": [["press", "Tab"]]}, page)
        self.assertEqual(code, 1)
        self.assertIn("no browser open", out)


class ParseLocatorChain(unittest.TestCase):
    """parse_locator_chain: a card's locator, chained, as the JSON data BATCH_JS builds it again from with Playwright's
    own calls; None for anything else (the step runs on its own then)."""

    def test_chains_translate(self):
        p = locators.parse_locator_chain
        self.assertEqual(p("getByRole('button', { name: 'Save' })"), [["role", "button", "Save", False]])
        self.assertEqual(p("page.getByTestId('save')"), [["testid", "save"]])
        self.assertEqual(p("#msg"), [["css", "#msg"]])
        self.assertEqual(p("div.card > a.link"), [["css", "div.card > a.link"]])
        self.assertEqual(
            p("locator('#prefs').contentFrame().getByLabel(\"Time zone\")"),
            [["css", "#prefs"], ["frame"], ["label", "Time zone", False]],
        )
        self.assertEqual(
            p("locator('iframe:visible').nth(0).contentFrame().getByRole('combobox')"),
            [["css", "iframe:visible"], ["nth", 0], ["frame"], ["role", "combobox", None, False]],
        )
        self.assertEqual(
            p("this.page.getByRole('row', { name: 'qa-sdet-1' }).locator('td').nth(1)"),
            [["role", "row", "qa-sdet-1", False], ["css", "td"], ["nth", 1]],
        )
        self.assertEqual(
            p("getByRole('listitem').filter({ hasText: 'Lane 2. closed' }).first()"),
            [["role", "listitem", None, False], ["filter", "Lane 2. closed"], ["first"]],
        )
        self.assertEqual(p("getByTestId(/^row-(\\d+)$/i).last()"), [["testidre", "^row-(\\d+)$", "i"], ["last"]])
        self.assertEqual(p("#frame.contentFrame().locator('a.b')"), [["css", "#frame"], ["frame"], ["css", "a.b"]])

    def test_anything_else_is_none(self):
        for loc in (
            "e12",
            "f1e5",
            "frameLocator('#f').getByRole('button')",
            "getByRole('button', { name: /save/i })",
            "getByRole('row').filter({ has: page.getByText('x') })",
            "getByRole('row').nth(i)",
            "getByText(`x${y}`)",
            "someVar.getByRole('button')",
            "getByRole('a').evaluate(() => 1)",
            "getByRole('a').click()",
            "getByRole('a'); process.exit(1)",
            "",
        ):
            self.assertIsNone(locators.parse_locator_chain(loc), loc)

    def test_every_count_locator_is_a_chain(self):
        """A count check is refused unless count_target reads it; the batch reads each one it does."""
        for loc in ("getByRole('row')", FRAMED, "locator('iframe:visible').nth(2).contentFrame().getByText('x')"):
            self.assertIsNotNone(steps.count_target(loc), loc)
            self.assertIsNotNone(locators.parse_locator_chain(loc), loc)


class ParseLocator(unittest.TestCase):
    """parse_locator: the documented forms and the common ones become the spec a count builds with Playwright's own
    calls; anything else is no count (refused when the script is read)."""

    def test_the_four_forms_translate(self):
        p = locators.parse_locator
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
        self.assertEqual(
            locators.parse_locator(r"""getByLabel('Driver\'s "id"')"""), ["label", 'Driver\'s "id"', False]
        )
        target = steps.count_target("getByTestId('x\\'); fetch(\\'//evil')")
        self.assertEqual(target, [[], ["testid", "x'); fetch('//evil"]])
        js = steps.COUNT_JS.replace("__DATA__", json.dumps(target))
        self.assertIn(
            'const [frames, spec] = [[], ["testid", "x\'); fetch(\'//evil"]];', js
        )  # a JSON literal, never code
        self.assertEqual(json.JSONDecoder().raw_decode(js, js.index("= [") + 2)[0], target)

    def test_five_more_forms_translate(self):
        """Found live: 246 of 276 unchecked locators of one app were five forms nothing read: a CSS selector in
        locator(), a text, a test id by a pattern, a title and a placeholder."""
        p = locators.parse_locator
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
        self.assertEqual({locators.bare_locator(x) for x in same}, {"#msg"})
        self.assertEqual(locators.bare_locator("this.page.getByTestId('hi').first()"), "getByTestId('hi').first()")
        self.assertEqual(locators.bare_locator("locator('#a').locator('#b')"), "locator('#a').locator('#b')")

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
            self.assertIsNone(locators.parse_locator(loc), loc)


class EarlierImages(RunCasesBase):
    """The report finds a case's images by name (results.case_evidence_paths), so what a pass leaves in evidence/ is
    cited for it: an earlier call's capture of the case (#169), and never a bug's image through a link (#171)."""

    def evidence(self, *names):
        ev = self.d / "evidence"
        ev.mkdir(exist_ok=True)
        for n in names:
            (ev / n).write_bytes(sample_png(200, 120))
        return ev

    def test_a_pass_removes_every_image_an_earlier_call_took_of_the_case(self):
        """#169: TC-1 failed in one call and its capture saved TC-1-menu.png; run again without that capture, it
        passed, and the report cited TC-1-menu.png as the pass's evidence. A sibling case's images, another case's and
        a bug's stay."""
        plan = json.loads(run_folder.plan(self.d).read_text())
        plan["cases"].append({**plan["cases"][0], "id": "TC-1-b", "title": "A sibling"})
        run_folder.plan(self.d).write_text(json.dumps(plan))
        ev = self.evidence("TC-1-menu.png", "tc-1-Old.PNG", "TC-1.png", "TC-1-b.png", "TC-1-b-x.png", "TC-2-x.png",
                           "BUG-1.png")  # fmt: skip
        check = {"check": STATUS, "read": "text", "expect": "Saved"}
        code, out, _ = self.run_cases({"TC-1": [check]}, Page(self.clock, texts={STATUS: ["Saved"]}))
        self.assertEqual(code, 0, out)
        self.assertIn("'Saved' match", out)
        self.assertEqual(results.case_evidence_paths(self.d, {"id": "TC-1"}), [])
        self.assertEqual(
            sorted(p.name for p in ev.iterdir()), ["BUG-1.png", "TC-1-b-x.png", "TC-1-b.png", "TC-2-x.png"]
        )

    def test_a_case_image_that_is_a_link_to_a_bug_image_never_touches_the_bug_image(self):
        """#171: evidence/TC-1.png a link to BUG-1.png: a pass deleted BUG-1.png, a fail wrote the case's image over
        it. The name as written is acted on: the link goes, or is replaced by the case's own image."""
        ev = self.evidence("BUG-1.png")
        bug, link = ev / "BUG-1.png", ev / "TC-1.png"
        before = bug.read_bytes()
        link.symlink_to("BUG-1.png")
        check = {"check": STATUS, "read": "text", "expect": "Saved", "timeout": 1}
        code, out, _ = self.run_cases({"TC-1": [check]}, Page(self.clock, texts={STATUS: ["Saved"]}))
        self.assertEqual(code, 0, out)
        self.assertEqual(bug.read_bytes(), before)
        self.assertFalse(link.is_symlink() or link.exists())
        link.symlink_to("BUG-1.png")
        code, out, _ = self.run_cases({"TC-1": [check]}, Page(self.clock, texts={STATUS: ["Saving"]}))
        self.assertIn("NO MATCH", out)
        self.assertIn(f"image: {link}", out)
        self.assertEqual(bug.read_bytes(), before)
        self.assertTrue(link.is_file() and not link.is_symlink())


class TimeCap(RunCasesBase):
    """#170: a check that starts near the end of the call's time cap has its wait cut by the cap, not its own timeout:
    the value it read then is no result to judge. It fails as unfinished, never as a NO MATCH with a mismatch image."""

    def test_a_check_the_cap_cut_is_not_finished_not_a_no_match(self):
        check = {"check": STATUS, "read": "text", "expect": "Saved", "timeout": 5}
        with mock.patch.object(steps, "BUDGET", 3):
            code, out, page = self.run_cases({"TC-1": [check]}, Page(self.clock, texts={STATUS: ["Saving"]}))
        self.assertEqual(code, 0, out)
        self.assertNotIn("NO MATCH", out)
        self.assertIn("FAILED step 1 check text getByRole('status'): not finished: time cap (3 s a call); "
                      "last read 'Saving'", out)  # fmt: skip
        self.assertEqual(page.shots, [])  # no box on the mismatched element: the page as the case stopped
        self.assertEqual(page.verbs().count("screenshot"), 1)

    def test_a_check_its_own_timeout_ended_is_still_a_no_match(self):
        check = {"check": STATUS, "read": "text", "expect": "Saved", "timeout": 1}
        with mock.patch.object(steps, "BUDGET", 30):
            code, out, _ = self.run_cases({"TC-1": [check]}, Page(self.clock, texts={STATUS: ["Saving"]}))
        self.assertIn("'Saving' NO MATCH ('Saved')", out)
        self.assertNotIn("time cap", out)

    def test_a_batch_check_the_cap_cut_is_not_finished(self):
        steps_ = {"TC-1": [{"check": STATUS, "read": "text", "expect": "Saved", "timeout": 5}]}
        answer = {"out": [{"k": 1, "v": "Saving", "capped": True}], "href": f"{BASE}/form"}
        with mock.patch.object(steps, "BATCH", True):
            code, out, page = self.run_cases(steps_, BatchPage(self.clock, [answer]))
        self.assertEqual(code, 0, out)
        self.assertNotIn("NO MATCH", out)
        self.assertIn(f"FAILED step 1 check text {STATUS}: not finished: time cap", out)
        self.assertEqual(page.verbs().count("screenshot"), 1)


class TextChecks(unittest.TestCase):
    """What a `text` check reads and when it matches: the text a person sees, a form control's shown value too (#232),
    and the expected text contained in it as a whole word or number, never inside a longer one (#233). Python's
    _matches and the page's two reads (BATCH_JS, READ_POLL_JS) agree."""

    CASES = (  # (text read, expected, matches)
        ("Rows: 130", "13", False),
        ("11 items", "1 item", False),
        ("Speed limit 45 km/h", "5 km/h", False),
        ("Rows: 13", "13", True),
        ("Saved 130", "Saved", True),
        ("130 and then 13", "13", True),  # a later whole one
        ("(13)", "13", True),
        ("Saved!", "Saved", True),
        ("Unsaved", "Saved", False),
        ("Speed: 45 km/h", "/h", True),  # its edge is no word: nothing to keep apart
        ("Größe 12", "Größe", True),
        ("Größer", "Größe", False),
        ("Total: 1 234", "1 234", True),
        ("x", "", False),
        ("", "", True),
    )

    def test_a_text_holds_the_expected_text_as_a_whole_word_or_number(self):
        for value, want, hit in self.CASES:
            with self.subTest(value=value, want=want):
                self.assertIs(steps._matches("text", value, want), hit)

    @unittest.skipUnless(shutil.which("node"), "needs node to run the page's reads")
    def test_the_pages_reads_agree_with_python(self):
        """BATCH_JS's matches, and READ_POLL_JS's wait: a read that matches returns at once, one that doesn't waits its
        whole time (400 ms)."""
        pairs = json.dumps([[v, w] for v, w, _ in self.CASES])
        matches = steps.BATCH_JS.split("const matches = ", 1)[1].split(";\n", 1)[0]
        js = (
            "const norm = v => String(v).split(/[\\s\\x1c-\\x1f\\u0085]+/).filter(Boolean).join(' ');\n"
            f"{steps.HOLDS_JS}\nconst matches = {matches};\n"
            f"const polls = {json.dumps([steps.read_js('text', w, 400) for _, w, _ in self.CASES])}.map(s => eval(s));\n"
            f"const t0 = Date.now();\nPromise.all({pairs}.map(([v, w], i) => polls[i]({{isConnected: true, "
            "innerText: v}).then(r => [matches('text', v, w), Date.now() - t0 < 200 && JSON.parse(r).v === v])))"
            ".then(r => console.log(JSON.stringify(r)));"
        )
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [[hit, hit] for _, _, hit in self.CASES])
        self.assertIn("holds(norm(v), norm(want))", steps.read_js("text", "13", 300))
        self.assertNotIn("holds(", steps.read_js("value", "13", 300))  # a value is the expected value whole

    @unittest.skipUnless(shutil.which("node"), "needs node to run the page's read")
    def test_a_form_control_reads_what_a_person_sees(self):
        """#232: `text` read a select's every option and an input's or a text area's empty inner text, so `expect:
        "Open"` matched a select showing Closed, and `expect: ""` a field holding text."""
        els = {
            "select": "{tagName: 'SELECT', innerText: 'Open\\nClosed', selectedOptions: [{label: 'Closed', text: 'Closed'}]}",
            "multi": "{tagName: 'SELECT', innerText: 'A\\nB\\nC', selectedOptions: [{label: 'A', text: 'A'}, {label: 'C', text: 'C'}]}",
            "input": "{tagName: 'INPUT', type: 'text', value: 'Speed 13', innerText: ''}",
            "textarea": "{tagName: 'TEXTAREA', value: 'typed later', innerText: 'as loaded'}",
            "button": "{tagName: 'INPUT', type: 'submit', value: 'Save', innerText: ''}",
            "box": "{tagName: 'INPUT', type: 'checkbox', value: 'on', innerText: ''}",
            "password": "{tagName: 'INPUT', type: 'password', value: 'hunter2', innerText: ''}",
            "div": "{tagName: 'DIV', innerText: 'Shown text', textContent: 'Shown text and hidden'}",
        }  # fmt: skip
        read = steps.READ_JS["text"]
        js = f"console.log(JSON.stringify({{{', '.join(f'{k}: (el => ({read}))({v})' for k, v in els.items())}}}))"
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            json.loads(out.stdout),
            {"select": "Closed", "multi": "A, C", "input": "Speed 13", "textarea": "typed later", "button": "Save",
             "box": "", "password": "•" * 7, "div": "Shown text"},
        )  # fmt: skip


FRAME = "locator('#module').contentFrame()."
REGEX = "getByText(/Device offline/)"


class FramedStepPath(RunCasesBase):
    """#245: a step the batch can't carry (a regex name, an option the batch doesn't read) runs on its own, and read
    the top page only: on a framed app a not-visible check passed while the element showed in the frame. Its bare
    locator is looked for in the brief's frames and the top document, as the batch looks, through the tool's own read."""

    def setUp(self):
        super().setUp()
        brief(self.d, extra=NOTHING + f"FRAME: this page loads in a frame: put `{FRAME}` in front of a locator\n")

    def test_a_not_visible_check_reads_in_the_frame_it_is_shown_in(self):
        page = Page(self.clock, texts={FRAME + REGEX: ["true"]}, missing={REGEX})
        check = {"check": REGEX, "read": "visible", "expect": "false", "timeout": 1}
        code, out, page = self.run_cases({"TC-1": [check]}, page)
        self.assertEqual(code, 0, out)
        self.assertIn(f"step 1 check visible {FRAME}{REGEX}: 'true' NO MATCH ('false')", out)
        reads = [c[3] for c in page.calls if c[:2] == ["--raw", "eval"] and "const read" in c[2]]
        self.assertEqual(reads, [FRAME + REGEX])

    def test_one_found_nowhere_is_not_shown_and_a_shown_one_is_read_where_it_is(self):
        page = Page(self.clock, missing={REGEX, FRAME + REGEX})
        check = {"check": REGEX, "read": "visible", "expect": "false", "timeout": 1}
        code, out, _ = self.run_cases({"TC-1": [check]}, page)
        self.assertIn(f"{REGEX}: 'false' match", out)
        page = Page(self.clock, texts={REGEX: ["Device offline"]}, missing={FRAME + REGEX})
        code, out, _ = self.run_cases({"TC-1": [check | {"read": "text", "expect": "Device offline"}]}, page)
        self.assertIn(f"step 1 check text {REGEX}: 'Device offline' match", out)  # the shell's own

    def test_an_act_runs_in_the_frame_and_one_in_both_places_runs_in_neither(self):
        save = "getByRole('button', { name: /Save/i })"
        code, out, page = self.run_cases({"TC-1": [["click", save]]}, Page(self.clock, missing={save}))
        self.assertEqual(code, 0, out)
        self.assertIn(["click", FRAME + save], page.calls)
        self.assertNotIn("FAILED", out)
        code, out, page = self.run_cases({"TC-1": [["click", save]]}, Page(self.clock))
        self.assertIn(f"FAILED step 1 click {save}: \"{save}\" matches in `{FRAME}` and the page outside its frames",
                      out)  # fmt: skip
        self.assertFalse([c for c in page.calls if c[0] == "click"])

    def test_a_count_counts_in_the_frame_the_locator_is_in(self):
        page = Page(self.clock, counts={"option": 2}, missing={"getByRole('option')"})  # BATCH False: on its own
        code, out, page = self.run_cases({"TC-1": [{"check": "getByRole('option')", "read": "count"}]}, page)
        self.assertEqual(page.counted, [([[["css", "#module"], None]], ["role", "option", None, False])])
        self.assertIn(f"check count {FRAME}getByRole('option'): '2'", out)


if __name__ == "__main__":
    unittest.main()


class ImageLabels(unittest.TestCase):
    """A label is burned into a PNG no scrub reaches: it is redacted before it is cut, so a cut token can't escape."""

    def case_state(self):
        return steps.CaseState(lines=[], label="TC-1: start", captures=[])

    def test_a_mismatched_value_is_redacted_before_its_cut(self):
        jwt = "eyJ" + "a" * 20 + "." + "b" * 30 + "." + "c" * 40  # built here: no secret literal in the file
        ghp = "ghp_" + "A1b2" * 10
        for value in ("x" * 30 + " " + jwt, "y" * 40 + " " + ghp):
            with self.subTest(value=value[:5]):
                st = self.case_state()
                cr = steps.CaseRun(Path("/r"), "form", "TC-1", "https://qa.example.com", [], 0.0, True)
                steps._checked(cr, st, 1, {"check": "getByRole('status')", "read": "text", "expect": "Saved"}, value)
                self.assertIn("[REDACTED", st.label)
                self.assertNotIn("eyJ", st.label)
                self.assertNotIn("ghp_", st.label)

    def test_a_secret_names_value_is_redacted(self):  # #69: an evidence label, as the console card's
        self.assertEqual(steps._clean("Saved; token: 42"), "Saved; token: [REDACTED]")
        self.assertEqual(steps._clean("Password: 8-64 characters"), "Password: [REDACTED] characters")

    def test_a_stopped_steps_url_is_redacted_before_its_cut(self):
        url = "https://qa.example.com/" + "p" * 50 + "?token=" + "Z9" * 30
        st = self.case_state()
        steps._stop(st, 2, ["goto", url], "timed out")
        self.assertIn("[REDACTED", st.where)
        self.assertNotIn("Z9Z9", st.where)
        self.assertNotIn("Z9Z9", st.failed)
