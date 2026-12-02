"""The guard's rules (docs/GUIDE.md, Safety), one class each: every rule denies or asks in at least one case and lets
the ordinary form through in another. A call is decided as hooks/pretooluse.py decides it (guard_support.call):
'deny', 'ask', 'allow' (approved at once) or None (no decision: Claude Code's own permission check)."""

import json
import os
import unittest

from guard_support import (
    CFG,
    CK,
    DB,
    EX,
    HOME,
    MAIN,
    MAPPER,
    PROF,
    RUN,
    TMP,
    D,
    call,
    g,
    home,
    marker,
    project,
    restore_env,
    use_env,
)

ERUN = TMP / "erun"  # an explorer's project, its run folder OUT named by the live marker (run_dir, slug)
OUT = ERUN / "qa-out/T-1"


def setUpModule():
    use_env()
    for sub in ("bugs", "repro", "evidence", "scratch", ".data"):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    marker(ERUN, run_dir=str(OUT), slug="form", mode="ticket")


tearDownModule = restore_env


def run(cmd, agent="", cwd=RUN):
    """The decision on a Bash call: the main session's in RUN (a live marker), or an agent's."""
    return call({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), "agent_type": agent})


def ex(cmd):
    """The decision on the explorer's Bash call, in its project under its run marker."""
    return run(cmd, EX, ERUN)


def file_tool(name, path, agent="", cwd=ERUN, **tin):
    return call(
        {"tool_name": name, "tool_input": {"file_path": str(path), **tin}, "cwd": str(cwd), "agent_type": agent}
    )


class Case(unittest.TestCase):
    def each(self, want, cmds, decide=run):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertEqual(decide(cmd), want, cmd)


class Jira(Case):
    def test_acli_reads_only(self):
        self.each(
            "deny",
            [
                "acli jira workitem create --summary x",
                "acli jira workitem edit --key X-1 --summary y",
                "acli jira workitem transition --key X-1 --status Done",
                "acli jira workitem comment create --key X-1 --body hi",
                "acli --profile p jira workitem create",  # a flag before the command words hides them
                "acli jira workitem link create --out X-1 --in X-2",
            ],
        )
        self.each("allow", ["acli jira workitem view X-1", "acli jira workitem search --jql 'project = X'"])
        self.each("allow", ["acli jira workitem comment list --key X-1", "acli jira auth status", "acli --version"])
        self.each(None, ["acli jira auth login", "acli jira workitem view X-1 --web"])  # allowed, never at once
        self.assertIsNone(run("acli jira workitem create --help"))  # help only

    def test_jira_mcp_writes(self):
        mcp = lambda name: call({"tool_name": name, "tool_input": {}, "cwd": str(RUN)})
        for name in (
            "mcp__atlassian__createJiraIssue",
            "mcp__corp__jira_update_issue",
            "mcp__atlassian__addCommentToJiraIssue",
        ):
            self.assertEqual(mcp(name), "deny", name)
        for name in (
            "mcp__atlassian__getJiraIssue",
            "mcp__atlassian__searchJiraIssuesUsingJql",
            "mcp__github__create_issue",
        ):
            self.assertIsNone(mcp(name), name)


class Browser(Case):
    PW = "playwright-cli -s=qa "

    def test_denied_verbs_and_options(self):
        verbs = (
            "cookie-list cookie-get localstorage-get localstorage-list sessionstorage-get sessionstorage-list "
            "request-headers response-headers state-save tracing-start run-code delete-data attach install"
        )
        self.each("deny", [self.PW + v for v in verbs.split()])
        self.each(
            "deny", [self.PW + o for o in ("--config x.json open", "--cdp=http://x open", "--endpoint x snapshot")]
        )
        self.each("deny", ["playwright-cli --extension snapshot", "npx @playwright/cli -s=qa cookie-list"])

    def test_the_explorer_keeps_the_session(self):
        verbs = (
            "cookie-clear cookie-delete cookie-set localstorage-clear localstorage-delete sessionstorage-clear "
            "sessionstorage-delete state-load webmcp-call install-browser"
        ).split()
        cmds = [self.PW + v for v in verbs] + [self.PW + "open https://qa.traffic.example/"]
        self.each("deny", cmds, ex)
        self.each("allow", cmds)  # the user's own session may
        self.assertEqual(run(f"{self.PW}open --profile {MAIN} https://qa.traffic.example/"), "allow")

    def test_navigation_stays_on_the_allowed_hosts(self):
        for verb in ("goto", "open", "tab-new"):
            self.assertEqual(run(f"{self.PW}{verb} https://evil.com/x"), "deny", verb)
        reason = g.verdict(
            {"tool_name": "Bash", "tool_input": {"command": self.PW + "goto https://evil.com"}, "cwd": str(RUN)}
        )[0]
        self.assertIn("non-allowlisted host: https://evil.com (allowed: ", reason)  # lib/qa_sdet/digest.py reads it
        self.each("deny", [self.PW + "goto /form", self.PW + "goto https://qa.traffic.example.evil.com/"])
        self.each("allow", [self.PW + "goto https://qa.traffic.example/form", self.PW + "goto http://localhost:8765/"])
        self.each("allow", [self.PW + "tab-new https://sub.qa.traffic.example/", self.PW + "click e3"])

    def test_faults_need_the_marker(self):
        self.each("deny", [self.PW + "route '**/api/*' --status 500", self.PW + "network-state-set offline"])
        faults = project(faults=True)
        self.assertEqual(run(self.PW + "route '**/api/*' --status 500", cwd=faults), "allow")
        older = project(faults=True, api_writes=True)  # an older version's marker: still the run's
        self.assertEqual(run(self.PW + "route '**/api/*' --status 500", cwd=older), "allow")

    def test_eval(self):
        js = lambda code: f'{self.PW}--raw eval "{code}"'
        self.each(
            "deny",
            [
                js("document.cookie"),
                js("document['cookie']"),
                js("localStorage.getItem('token')"),
                js("sessionStorage['token']"),
                js("localStorage.token"),
                js("JSON.stringify(localStorage)"),
                js("fetch('/api/zones/1', {method: 'DELETE'})"),
                js("fetch(u, { method : 'post', body })"),
                js("new XMLHttpRequest()"),
                js("navigator.sendBeacon('/log', 'x')"),
                js("location.href = 'https://evil.com/x'"),
                js("fetch('//evil.example/x')"),
            ],
        )
        self.each(
            "allow",
            [
                js("Object.keys(localStorage)"),
                js("localStorage.length"),
                js("document.title"),
                js("fetch('/api/zones').then(r => r.status)"),
                js("fetch('https://qa.traffic.example/api/zones')"),
                js("[...document.querySelectorAll('td')].map(e => e.textContent)"),
                js("document.evaluate('//td', document).snapshotLength"),  # XPath, no host
            ],
        )


class EvalComments(Case):
    def test_a_js_comment_is_no_url_but_a_schemeless_url_in_a_string_is(self):
        self.each(
            "allow",
            [
                "playwright-cli -s=qa --raw eval 'const x = 1,\n//el.value read below\nx'",
                "playwright-cli -s=qa --raw eval '(a.b) //see docs.example.com\n'",
                "playwright-cli -s=qa --raw eval 'x = 2 // note.txt'",
            ],
            ex,
        )
        for js in ('fetch("//evil.example/x")', "fetch(`//evil.example/x`)", 'new Image().src = "//evil.example/p"'):
            self.assertEqual(ex(f"playwright-cli -s=qa --raw eval '{js}'"), "deny", js)
        self.assertEqual(ex("playwright-cli -s=qa --raw eval \"fetch('//evil.example/x')\""), "deny")
        img = "document.body.insertAdjacentHTML('beforeend', '<img src=//evil.example/p>')"  # the = form stays
        self.assertEqual(ex(f'playwright-cli -s=qa --raw eval "{img}"'), "deny")


class DeleteHold(Case):
    """A press on a control whose target text says Delete or Remove asks the user, unless it names a qa-sdet- record."""

    def test_a_press_on_delete_or_remove_asks(self):
        cmds = [
            'playwright-cli -s=qa click \'getByRole("button", {name: "Delete"})\'',
            "playwright-cli -s=qa dblclick '#remove-row'",
            "playwright-cli -s=qa click \"getByTestId('deleteButton')\" && playwright-cli -s=qa snapshot",
            "playwright-cli -s=qa drag e5 'text=Remove'",
        ]
        self.each("ask", cmds)
        self.each("ask", cmds, ex)
        steps = """'{"TC-1": [["click", "getByRole(\\"button\\", {name: \\"Delete\\"})"]]}'"""
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps {steps}"), "ask")

    def test_a_run_cases_press_on_delete_asks_in_every_spelling(self):
        """--steps=… is the same option to qa-mem; a locator holding `[x]` before the name still names it."""
        press = """'{"TC-1": [["click", "getByRole(\\"button\\", {name: \\"Delete\\"})"]]}'"""
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps={press}"), "ask")
        bracket = """'{"TC-1": [["click", "#rows [data-x] >> getByText(\\"Remove\\")"]]}'"""
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps {bracket}"), "ask")
        later = """'{"TC-1": [["type", "e3", "a"], {"check": "e4", "read": "text"}, ["dblclick", "text=Delete"]]}'"""
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps {later}"), "ask")

    def test_a_run_cases_script_without_a_risky_press_is_not_held(self):
        own = """'{"TC-1": [["click", "getByRole(\\"row\\", {name: \\"qa-sdet-n1\\"}).getByText(\\"Delete\\")"]]}'"""
        typed = """'{"TC-1": [["type", "getByLabel(\\"Note\\")", "remove me"], ["click", "#save"]]}'"""
        for steps in (own, typed):
            self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps={steps}"), "allow")

    def test_only_the_pressed_control_is_read_not_the_dialog_or_list_around_it(self):
        """The control pressed is the locator's last part: Cancel in a Delete dialog, a tab or filter of deleted items,
        a Restore button change nothing. A control that deletes still asks, whatever it sits in."""
        safe = [
            "getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Cancel' })",
            "getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Close' })",
            "getByRole('tab', { name: 'Deleted items' })",
            "getByRole('button', { name: 'Restore deleted' })",
            "getByRole('checkbox', { name: 'Show removed' })",
        ]
        self.each("allow", [f'playwright-cli -s=qa click "{x}"' for x in safe], ex)
        cancel = json.dumps({"TC-1": [["click", safe[0].replace("'", '"')]]})
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps '{cancel}'"), "allow")
        risky = [
            "getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Delete' })",
            "getByRole('button', { name: 'Delete (cannot undo)' })",
            "getByRole('tab', { name: 'Delete deleted items' })",
            "getByRole('dialog', { name: 'Cancel' }).getByRole('button', { name: 'Remove' })",
            "getByRole('button', { name: 'Undo' }).locator('#delete')",
        ]
        self.each("ask", [f'playwright-cli -s=qa click "{x}"' for x in risky], ex)
        delete = json.dumps({"TC-1": [["click", risky[0].replace("'", '"')]]})
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps '{delete}'"), "ask")

    def test_other_presses_are_not_held(self):
        self.each(
            "allow",
            [
                'playwright-cli -s=qa click \'getByRole("row", {name: "qa-sdet-n1"}).getByRole("button", {name: "Delete"})\'',
                "playwright-cli -s=qa click e15",
                'playwright-cli -s=qa click \'getByRole("button", {name: "Save"})\'',
                "playwright-cli -s=qa fill e3 'remove me'",
                "playwright-cli -s=qa eval \"document.querySelectorAll('.delete').length\"",
            ],
            ex,
        )


class DeleteConfirm(Case):
    """A Delete or Remove press by the explorer directly after its press on a qa-sdet- record's Delete or Remove, at most
    30 s later, is that delete's confirm dialog: not held. Only read-only browser calls (and read-only filters) may come
    between; anything else, a later press, the main session and a lone confirm still ask."""

    OWN = 'playwright-cli -s=qa click \'getByRole("row", {name: "qa-sdet-n1"}).getByRole("button", {name: "Delete"})\''
    CONFIRM = 'playwright-cli -s=qa click \'getByRole("dialog").getByRole("button", {name: "Delete"})\''

    def setUp(self):
        self.cwd = project(run_dir=str(OUT), slug="form", mode="ticket")  # a call trace of its own

    def mine(self, cmd):
        return run(cmd, EX, self.cwd)

    def age_last_request(self, seconds):
        trace = home(self.cwd) / ".active.progress"
        recs = [json.loads(x) for x in trace.read_text().splitlines()]
        last = max(i for i, r in enumerate(recs) if r.get("t") == "q")
        recs[last]["ts"] -= seconds
        trace.write_text("".join(json.dumps(r) + "\n" for r in recs))

    def test_the_confirm_of_its_own_records_delete_passes(self):
        self.assertEqual(self.mine(self.CONFIRM), "ask")  # alone
        self.assertEqual(self.mine(self.OWN), "allow")
        self.assertEqual(self.mine(self.CONFIRM), "allow")  # its confirm
        self.assertEqual(self.mine(self.CONFIRM), "ask")  # a second press is no confirm
        self.assertEqual(self.mine(self.OWN), "allow")
        self.assertEqual(self.mine("playwright-cli -s=qa snapshot | grep -n Delete"), "allow")  # reads between
        self.assertEqual(self.mine("playwright-cli -s=qa find 'Delete'"), "allow")
        self.assertEqual(self.mine(self.CONFIRM), "allow")
        self.assertEqual(self.mine(f"{self.OWN} && playwright-cli -s=qa snapshot && {self.CONFIRM}"), "allow")
        self.assertEqual(self.mine(f"{self.OWN} && {self.CONFIRM} && {self.CONFIRM}"), "ask")

    def test_after_60_seconds_it_asks(self):  # a model's turn can take half a minute
        self.mine(self.OWN)
        self.age_last_request(59)
        self.assertEqual(self.mine(self.CONFIRM), "allow")
        self.mine(self.OWN)
        self.age_last_request(61)
        self.assertEqual(self.mine(self.CONFIRM), "ask")

    def test_a_typed_confirmation_keeps_its_confirm(self):
        """A dialog that asks to type `delete` (or the record's name) before its Delete button (the fixture's notes):
        the typing comes between the press and its confirm. Typing anything else still keeps the hold."""
        typed = [
            "playwright-cli -s=qa fill \"getByLabel('Confirmation')\" delete",
            "playwright-cli -s=qa fill e7 qa-sdet-n1",
            "playwright-cli -s=qa type DELETE",
            "playwright-cli -s=qa fill \"getByRole('dialog').getByRole('textbox')\" yes",
        ]
        for cmd in typed:
            with self.subTest(cmd=cmd):
                self.setUp()
                self.assertEqual(self.mine(self.OWN), "allow")
                self.assertEqual(self.mine(cmd), "allow")
                self.assertEqual(self.mine(self.CONFIRM), "allow")
        self.setUp()
        self.assertEqual(self.mine(f"{self.OWN} && {typed[0]} && {self.CONFIRM}"), "allow")
        self.assertEqual(self.mine(typed[0]), "allow")
        self.assertEqual(self.mine(self.CONFIRM), "ask")  # typing after no delete of its own is no confirmation
        own = ["click", 'getByRole("row", {name: "qa-sdet-n1"}).getByText("Delete")']
        confirm = ["click", 'getByRole("dialog").getByRole("button", {name: "Delete"})']
        script = {"TC-1": [own, ["type", 'getByLabel("Confirmation")', "delete"], confirm]}
        self.assertEqual(self.mine(f"qa-mem run-cases '{OUT}' --slug form --steps '{json.dumps(script)}'"), "allow")
        script = {"TC-1": [own, ["type", 'getByLabel("Note")', "x"], confirm]}
        self.assertEqual(self.mine(f"qa-mem run-cases '{OUT}' --slug form --steps '{json.dumps(script)}'"), "ask")

    FIELD = "playwright-cli -s=qa click \"getByLabel('Confirmation')\""
    CLEAR = "playwright-cli -s=qa press Control+a && playwright-cli -s=qa press Backspace"

    def test_a_confirmation_typed_key_by_key_keeps_its_confirm(self):
        """The explorer types a dialog's confirmation as a person does (2026-12-02: a fill was the only form that kept
        the confirm): a click on the confirmation field, Control+a and Backspace (or Delete) to clear it, then the
        word or the record's name. In one call or several, and as a run-cases script."""
        dialog_box = "playwright-cli -s=qa click \"getByRole('dialog').getByRole('textbox')\""
        for chain in (
            [self.FIELD, self.CLEAR, "playwright-cli -s=qa type delete"],
            [f"{self.FIELD} && {self.CLEAR} && playwright-cli -s=qa type delete"],
            [dialog_box, "playwright-cli -s=qa type qa-sdet-n1"],
            [self.FIELD, "playwright-cli -s=qa press ControlOrMeta+a", "playwright-cli -s=qa press Delete",
             "playwright-cli -s=qa type DELETE"],
        ):  # fmt: skip
            with self.subTest(chain=chain):
                self.setUp()
                self.assertEqual(self.mine(self.OWN), "allow")
                for cmd in chain:
                    self.assertEqual(self.mine(cmd), "allow", cmd)
                self.assertEqual(self.mine(self.CONFIRM), "allow")
        own = ["click", 'getByRole("row", {name: "qa-sdet-n1"}).getByText("Delete")']
        confirm = ["click", 'getByRole("dialog").getByRole("button", {name: "Delete"})']
        field = ["click", 'getByLabel("Confirmation")']
        rc = lambda script: f"qa-mem run-cases '{OUT}' --slug form --steps '{json.dumps(script)}'"
        for between in (
            [field, ["type", "delete"]],
            [field, ["press", "Control+a"], ["press", "Backspace"], ["type", "delete"]],
            [["click", 'getByRole("dialog").getByPlaceholder("The word")'], ["type", "delete"]],
        ):
            with self.subTest(between=between):
                self.assertEqual(self.mine(rc({"TC-1": [own, *between, confirm]})), "allow")
        # the guard reads names only: a field whose name says Delete reads as a Delete control, so its confirm asks
        field = ["click", 'getByRole("dialog").getByPlaceholder("Type delete to confirm")']
        self.assertEqual(self.mine(rc({"TC-1": [own, field, ["type", "delete"], confirm]})), "ask")

    def test_a_key_or_click_that_is_no_confirmation_keeps_the_hold(self):
        """Only the confirmation field's click and the keys that clear it keep the confirm: a ref (it names nothing the
        guard can read), Enter, Space or Tab (they press or leave), a button even in the dialog, still ask."""
        between = [
            "playwright-cli -s=qa click e5",
            "playwright-cli -s=qa press Enter",
            "playwright-cli -s=qa press Space",
            "playwright-cli -s=qa press Tab",
            "playwright-cli -s=qa click \"getByRole('button', { name: 'Save' })\"",
            "playwright-cli -s=qa click \"getByRole('dialog').getByRole('button', { name: 'Confirm' })\"",
            "playwright-cli -s=qa click \"getByLabel('Note')\"",
            f"{self.FIELD} && playwright-cli -s=qa press Enter",
        ]
        for cmd in between:
            with self.subTest(cmd=cmd):
                self.setUp()
                self.mine(self.OWN)
                self.mine(cmd)
                self.assertEqual(self.mine(self.CONFIRM), "ask")
        self.setUp()
        self.assertEqual(self.mine(self.FIELD), "allow")
        self.assertEqual(self.mine(self.CLEAR), "allow")
        self.assertEqual(self.mine(self.CONFIRM), "ask")  # no delete of its own before them
        own = ["click", 'getByRole("row", {name: "qa-sdet-n1"}).getByText("Delete")']
        confirm = ["click", 'getByRole("dialog").getByRole("button", {name: "Delete"})']
        rc = lambda script: f"qa-mem run-cases '{OUT}' --slug form --steps '{json.dumps(script)}'"
        for step in (["click", "e5"], ["press", "Enter"], ["press", "Space"], ["click", 'getByLabel("Note")']):
            with self.subTest(step=step):
                self.assertEqual(self.mine(rc({"TC-1": [own, step, confirm]})), "ask")
        self.assertEqual(self.mine(rc({"TC-1": [["click", 'getByLabel("Confirmation")'], confirm]})), "ask")

    def test_another_action_between_keeps_the_hold(self):
        between = [
            "playwright-cli -s=qa click e5",
            "playwright-cli -s=qa fill e3 x",
            "playwright-cli -s=qa press Enter",
            "playwright-cli -s=qa --raw eval 'document.title'",
            "playwright-cli -s=qa goto https://qa.traffic.example/form",
            "qa-mem probe broken",
            f"{self.OWN} && playwright-cli -s=qa click e5",  # its own call ends with another action
            f"cd /tmp && {self.OWN}",  # not approved at once: no confirm follows it
        ]
        for cmd in between:
            with self.subTest(cmd=cmd):
                self.setUp()
                self.mine(self.OWN)
                self.mine(cmd)
                self.assertEqual(self.mine(self.CONFIRM), "ask")
        self.setUp()
        self.mine(self.OWN)
        trace = home(self.cwd) / ".active.progress"
        expires = json.loads((home(self.cwd) / ".active").read_text())["expires"]
        with trace.open("a") as f:  # a Write between (posttooluse's line for it)
            f.write(json.dumps({"e": expires, "t": "w", "p": 1}) + "\n")
        self.assertEqual(self.mine(self.CONFIRM), "ask")

    def test_the_main_session_still_asks(self):
        self.assertEqual(run(self.OWN, cwd=self.cwd), "allow")
        self.assertEqual(run(self.CONFIRM, cwd=self.cwd), "ask")
        self.assertEqual(run(f"{self.OWN} && {self.CONFIRM}", cwd=self.cwd), "ask")

    def test_a_run_cases_confirm_directly_after_its_qa_sdet_delete(self):
        own = ["click", 'getByRole("row", {name: "qa-sdet-n1"}).getByText("Delete")']
        confirm = ["click", 'getByRole("dialog").getByRole("button", {name: "Delete"})']
        check = {"check": 'getByRole("dialog")', "read": "visible"}
        rc = lambda script: f"qa-mem run-cases '{OUT}' --slug form --steps '{json.dumps(script)}'"
        self.assertEqual(self.mine(rc({"TC-1": [own, confirm]})), "allow")
        self.assertEqual(self.mine(rc({"TC-1": [own, check, ["find", "Delete"], confirm]})), "allow")
        for script in (
            {"TC-1": [confirm]},
            {"TC-1": [own, confirm, confirm]},
            {"TC-1": [own, ["click", "e5"], confirm]},
            {"TC-1": [confirm, own]},
            {"TC-1": [own], "TC-2": [confirm]},
        ):
            with self.subTest(script=script):
                self.assertEqual(self.mine(rc(script)), "ask")
        self.assertEqual(run(rc({"TC-1": [own, confirm]})), "ask")  # the main session's
        self.mine(rc({"TC-1": [own]}))
        self.assertEqual(self.mine(self.CONFIRM), "ask")  # a script's delete: no browser call's confirm


class Expansions(Case):
    """A playwright-cli, acli or qa-mem call with a word the shell fills in ($, a backquote) is denied: the allow rules
    setup-permissions writes would run what it builds unchecked. Single-quoted text is no expansion."""

    def test_a_word_the_shell_fills_in(self):
        self.each(
            "deny",
            [
                'playwright-cli -s=qa fill e5 "$5"',
                "playwright-cli -s=qa fill e1 $X",
                "playwright-cli -s=qa $'\\x63ookie-list'",
                "playwright-cli -s=qa fill e1 `id`",
                "playwright-cli -s=qa fill e1 $(cat x)",
                "acli jira workitem view $KEY",
                "qa-mem card ${ROUTE}",
            ],
        )

    def test_single_quotes_and_other_programs(self):
        self.assertEqual(ex("playwright-cli -s=qa fill e5 '$5'"), "allow")
        self.assertEqual(ex('playwright-cli -s=qa fill e5 "5 $"'), "allow")  # a $ the shell leaves as it is
        # a price in a step script: single-quoted, as the explorer's step 5 teaches (denied before 0.12.0)
        steps = """'{"TC-1": [["type", "getByLabel(\\"Price\\")", "$5"], {"check": "getByRole(\\"status\\")", "read": "text", "expect": "$5.00"}]}'"""
        self.assertEqual(ex(f"qa-mem run-cases '{OUT}' --slug form --steps {steps}"), "allow")
        self.assertIsNone(run("echo $HOME; playwright-cli -s=qa snapshot"))  # the $ is echo's


class ProfileAndData(Case):
    def test_bash_keeps_out_of_the_profile(self):
        self.each(
            "deny",
            [
                f"cat {CK}",
                "ls ~/.local/share/qa-sdet/profiles/main",
                f"cp {CK} /tmp/c",
                f"echo x > {PROF}/x",
                f"playwright-cli -s=qa open --profile {PROF}/other https://qa.traffic.example/",
                f"playwright-cli -s=qa goto --profile {MAIN} https://qa.traffic.example/",
            ],
        )
        self.assertEqual(run(f"playwright-cli -s=qa open --profile {MAIN} https://qa.traffic.example/"), "allow")

    def test_nobody_writes_the_data_folder(self):
        self.each(
            "deny",
            [
                f"rm {DB}",
                f"rm -rf {D}/",
                f"mv {DB} /tmp/x",
                f"cp /tmp/x {DB}",
                f"cp -t {D} /tmp/x",
                f"echo x >> {DB}",
                f"tee {D}/x",
                f"truncate -s0 {DB}",
                f"sed -i s/a/b/ {D}/x",
                f"sqlite3 {DB} 'DELETE FROM bugs'",
                "rm -rf ~/.local",
            ],
        )
        self.each(None, [f"sqlite3 -readonly {DB} .tables", f"cat {DB}", f"ls {D}", "rm -rf ~/.local/share/other"])

    def test_file_tools(self):
        for name, path in (("Read", CK), ("Grep", MAIN), ("Glob", PROF), ("Write", DB), ("Edit", D / "x")):
            with self.subTest(tool=name):
                tin = {"path": str(path), "pattern": "x"} if name in ("Grep", "Glob") else {"file_path": str(path)}
                self.assertEqual(call({"tool_name": name, "tool_input": tin, "cwd": str(RUN)}), "deny")
        glob = {"tool_name": "Glob", "tool_input": {"pattern": f"{PROF}/**/Cookies"}, "cwd": str(RUN)}
        self.assertEqual(call(glob), "deny")
        self.assertIsNone(file_tool("Read", DB, cwd=RUN))  # reading the DB is no change


class QaMemAsks(Case):
    def test_removals_and_settings_ask(self):
        self.each(
            "ask", ["qa-mem forget findings", "qa-mem codemap-forget frontend", "qa-mem setup-permissions --apply"]
        )
        self.assertEqual(run("qa-mem forget findings && playwright-cli -s=qa snapshot"), "ask")
        self.each("allow", ["qa-mem setup-permissions", "qa-mem where", "qa-mem card /form"])


class Explorer(Case):
    def test_coordinator_and_manual_qa_mem_commands(self):
        for cmd in sorted(g.COORDINATOR_CMDS | g.MANUAL_WRITES | g.MARKER_WRITES):
            self.assertEqual(ex(f"qa-mem {cmd} x"), "deny", cmd)
        self.assertEqual(run("qa-mem report x"), "allow")  # the coordinator's own
        self.assertEqual(ex(f"qa-mem case '{OUT}' --slug form TC-1 PASS"), "allow")

    def test_teardown_is_the_coordinators(self):
        self.assertEqual(ex("qa-mem teardown /p /p/qa-out/T-1 form"), "deny")
        self.assertEqual(run("qa-mem teardown /p /p/qa-out/T-1 form"), "allow")
        self.assertIn("teardown", g.COORDINATOR_CMDS & g.MARKER_WRITES)
        self.assertIn("inbox-sync", g.MANUAL_WRITES)  # it runs bug-sync, the user's
        self.assertIn("dup-check", g.COORDINATOR_CMDS)  # --all too

    def test_the_run_folders_are_the_coordinators(self):  # rundir makes and renames them, migrate-folders renames
        for cmd in (
            f"qa-mem rundir '{ERUN}' --keys T-2 --title 'Speed form'",
            f"qa-mem rundir '{ERUN}' --keys T-1 --title 'Speed form' --rename",
            f"qa-mem migrate-folders '{ERUN}' --apply",
        ):
            self.assertEqual(ex(cmd), "deny", cmd)
            self.assertEqual(run(cmd), "allow", cmd)
        self.assertLessEqual({"rundir", "migrate-folders"}, g.COORDINATOR_CMDS)

    def test_the_page_probes_are_the_explorers_and_approved_at_once(self):
        for cmd in (
            "qa-mem probe broken",
            "qa-mem probe narrow",
            "qa-mem probe keyboard",
            "qa-mem probe rows '[role=row]'",
        ):
            self.assertEqual(ex(cmd), "allow", cmd)
        self.assertNotIn("probe", g.COORDINATOR_CMDS | g.MANUAL_WRITES | g.MARKER_WRITES)

    def test_no_inline_code_no_other_agent(self):
        cmds = [
            "python3 -c 'print(1)'",
            "python -c 'print(1)'",
            "node -e 'x'",
            "node -p 1",
            "bash -c 'ls'",
            "sh -c ls",
            "zsh -c ls",
            "eval ls",
            "cat x | sh",
            "playwright-cli -s=qa snapshot | python3",
            "claude -p hi",
            "codex exec x",
            "gemini -p x",
            "aider --yes",
        ]
        self.each("deny", cmds, ex)
        self.each(None, cmds[:2])  # the main session may

    def test_network_only_to_the_allowed_hosts(self):
        self.each(
            "deny",
            ["curl https://evil.example", "wget -q http://evil.example/x", "curl evil.example", "nc evil 80"],
            ex,
        )
        self.each(
            None,
            ["curl https://qa.traffic.example/api", 'curl -d \'{"tab": "HOME"}\' https://qa.traffic.example/api'],
            ex,
        )

    def test_writes_stay_in_the_run(self):
        self.each(
            "deny",
            [
                "echo x > ~/notes.txt",
                f"rm {ERUN}/src.ts",
                "mv a b",
                f"cp {OUT}/bugs/BUG-1.md {ERUN}/x.md",
                f"tee {home(ERUN)}/.active",
                f"touch {ERUN}/z",
                "sed -i s/a/b/ x",
                "playwright-cli -s=qa snapshot > ~/x.yml",
            ],
            ex,
        )
        self.each(None, ["echo x > /tmp/y", "cat x > /tmp/y"], ex)
        self.assertEqual(ex(f"rm '{OUT}/scratch/p.yml'"), "allow")  # a throwaway file of its own
        self.assertEqual(ex(f"playwright-cli -s=qa snapshot > '{OUT}/scratch/p.yml'"), "allow")

    def test_write_tool_only_to_its_run_files(self):
        for path in (OUT / "bugs/BUG-1.md", OUT / "evidence/x.png", OUT / "repro/x.spec.ts", OUT / "scratch/p.yml",
                     OUT / ".data/requests-form.log", OUT / ".data/map-1.png"):  # fmt: skip
            self.assertEqual(file_tool("Write", path, EX, content="x"), "allow", path)
        for path in (
            OUT / ".data/run-form.json",
            OUT / ".data/plan.json",
            OUT / "brief-form.md",
            OUT / "REPORT.md",
            home(ERUN) / ".active",
            CFG,
            ERUN / "src.ts",
            ERUN / "qa-out/other/bugs/x.md",  # another run's folder
        ):
            self.assertEqual(file_tool("Write", path, EX, content="x"), "deny", path)
        self.assertEqual(file_tool("Edit", OUT / "bugs/BUG-1.md", EX), "allow")  # its own run file, at once
        for path in (OUT / ".data/run-form.json", OUT / ".data/plan.json", CFG, ERUN / "src.ts"):
            self.assertEqual(file_tool("Edit", path, EX), "deny", path)
        (OUT / "bugs/linked.md").write_text("x")
        os.link(OUT / "bugs/linked.md", OUT / "scratch/other.md")
        self.assertEqual(file_tool("Write", OUT / "bugs/linked.md", EX, content="x"), "deny")  # it writes through

    def test_reads_no_local_secret(self):  # Pi has no permission prompt of its own: a read there runs at once
        (ERUN / ".env").write_text("x")
        for path in (ERUN / ".env", HOME / ".ssh/id_rsa", HOME / ".aws/credentials", DB, ERUN / "secrets.yaml"):
            for tool in ("Read", "Grep", "Glob"):
                self.assertEqual(file_tool(tool, path, EX, pattern="*"), "deny", (tool, path))
        grep = {"tool_name": "Grep", "tool_input": {"pattern": "K", "path": str(HOME)}, "cwd": str(ERUN)}
        self.assertEqual(call({**grep, "agent_type": EX}), "deny")  # a search above ~/.ssh reads it
        self.assertEqual(call({**grep, "tool_name": "LS", "agent_type": EX}), "deny")
        (ERUN / ".playwright-cli").mkdir(exist_ok=True)
        for path in (OUT / "bugs/BUG-1.md", g.REFERENCES + "/bug-draft.md", ERUN / ".playwright-cli/page-1.yml"):
            self.assertEqual(file_tool("Read", path, EX), "allow", path)  # its run, project and references: at once
        self.assertEqual(file_tool("Grep", ERUN, EX, pattern="Save"), "allow")
        self.assertEqual(file_tool("Glob", OUT, EX, pattern="*.md"), "allow")
        for path in (CFG, TMP / "elsewhere.txt"):
            self.assertIsNone(file_tool("Read", path, EX), path)  # outside them: Claude Code's own check
        self.assertIsNone(file_tool("Read", ERUN / ".env"))  # the main session's: Claude Code asks


class Mapper(Case):
    def test_reads_source_never_secrets(self):
        src = project()
        for name in (".env", "id_rsa", "secrets.yaml", "app.pem"):
            (src / name).write_text("x")
            self.assertEqual(file_tool("Read", src / name, MAPPER, src), "deny", name)
        self.assertEqual(file_tool("Read", HOME / ".ssh/config", MAPPER, src), "deny")
        grep = {
            "tool_name": "Grep",
            "tool_input": {"pattern": "K", "path": str(HOME)},
            "cwd": str(src),
            "agent_type": MAPPER,
        }
        self.assertEqual(call(grep), "deny")  # a search above ~/.ssh reads it
        self.assertEqual(file_tool("Read", src / "app.ts", MAPPER, src), "allow")  # its project's source, at once
        self.assertEqual(file_tool("Read", src / "README.md", MAPPER, src), "allow")
        self.assertEqual(file_tool("Grep", src, MAPPER, src, pattern="route"), "allow")
        self.assertIsNone(file_tool("Read", TMP / "elsewhere.txt", MAPPER, src))

    def test_writes_only_its_code_map(self):
        src = project()
        init = home(src) / "init"
        self.assertEqual(file_tool("Write", init / "code-map-frontend.json", MAPPER, src, content="{}"), "allow")
        self.assertEqual(file_tool("Write", init / "code-map-backend-2.json", MAPPER, src, content="{}"), "allow")
        for path in (init / "code-map-x.json", src / "code-map-frontend.json", init / "scan-frontend.json"):
            self.assertEqual(file_tool("Write", path, MAPPER, src, content="{}"), "deny", path)

    def test_fixes_its_code_map_with_edit(self):  # a rejected map: one row fixed, not the whole file written again
        src = project()
        init = home(src) / "init"
        init.mkdir(parents=True, exist_ok=True)
        (init / "code-map-frontend-2.json").write_text("{}")
        fix = {"old_string": "a", "new_string": "b"}
        self.assertEqual(file_tool("Edit", init / "code-map-frontend-2.json", MAPPER, src, **fix), "allow")
        for path in (init / "code-map-x.json", src / "code-map-frontend.json", init / "scan-frontend.json"):
            self.assertEqual(file_tool("Edit", path, MAPPER, src, **fix), "deny", path)
        self.assertIsNone(
            file_tool("Edit", init / "code-map-frontend-2.json", "", src, **fix)
        )  # the main session's: asked
        os.link(init / "code-map-frontend-2.json", init / "code-map-tests.json")
        self.assertNotEqual(
            file_tool("Edit", init / "code-map-tests.json", MAPPER, src, **fix), "allow"
        )  # writes through


class Approval(Case):
    """R7: a call whose every command is a checked QA tool or (for the explorer) a read-only filter is approved at
    once; any other call that nothing denies gets no decision. Approval is only a fast path."""

    def test_the_explorers_chains(self):
        self.each(
            "allow",
            [
                "playwright-cli -s=qa snapshot | grep x || true",
                "playwright-cli -s=qa snapshot | jq .",
                "playwright-cli -s=qa --raw eval 'JSON.stringify(1)' | jq -r '.a[0]'",
                "playwright-cli -s=qa snapshot | head -5 | tail -2 | cut -c1-80 | sort | uniq -c | wc -l",
                "playwright-cli -s=qa snapshot | sed -n '1,40p' | tr -s ' '",
                "date -u +%H%M; echo ---; printf '%s\\n' x; true; :",
                f"ls '{OUT}/scratch'; cat '{OUT}/scratch/p.yml'; stat '{OUT}/bugs'",
                f"diff '{OUT}/scratch/a' '{OUT}/scratch/b'; test -f '{OUT}/scratch/a'",
                "grep -n Save .playwright-cli/page-*.yml",
                f"cd '{OUT}' && ls scratch",
                "sleep 2 && playwright-cli -s=qa snapshot",
                "playwright-cli -s=qa click e3 2>&1 | head -2",
            ],
            ex,
        )

    def test_what_gets_no_decision(self):
        self.each(
            None,
            [
                "playwright-cli -s=qa snapshot | jq -f x",
                "playwright-cli -s=qa requests | jq env",
                "playwright-cli -s=qa snapshot | jq --rawfile a f .",
                "playwright-cli -s=qa snapshot || true x",
                "X=1; playwright-cli -s=qa snapshot",
                "for i in 1 2; do playwright-cli -s=qa find x; done",
                "cd /tmp && ls",
                "sleep 31",
                "cat ~/.ssh/config",
                f"cat {ERUN}/.env",
                "echo {1..3}",
                "cat x > /tmp/y",
                "cat <<EOF\nx\nEOF",
                "ls &",
            ],
            ex,
        )

    def test_a_plain_date_is_the_explorers_at_once(self):
        """An explorer that types a date into a form reads today's date first: the explorer's plain forms of `date` are
        approved at once; setting the clock, reading a file of dates or writing one is not (the main session unchanged)."""
        plain = [
            "date",
            "date +%s",
            "date -u +%Y-%m-%dT%H:%M:%SZ",
            "date '+%m/%d/%Y %H:%M'",  # a format with a space: one word
            "date -I",
            "date -Iseconds",
            "date --iso-8601",
            "date --iso-8601=minutes",
            "date -R",
            "date -u -Iseconds",
            "playwright-cli -s=qa snapshot && date -Iseconds",
        ]
        self.each("allow", plain, ex)
        never = ["date -s 2020-01-01", "date --set=2020-01-01", "date -f days.txt", "date --file=days.txt"]
        never += [f"date > '{OUT}/scratch/now.txt'", "date -Iseconds >> /tmp/now", "date -d tomorrow", "date -Ix"]
        self.each(None, never, ex)
        self.each("allow", ["date", "date +%s", "date -u +%H%M", "date -Iseconds", "date -R", "date '+%m/%d/%Y %H:%M'"])
        self.each(None, ["date -s 2020-01-01", "date -f days.txt", "date -d tomorrow"])  # the main session's too

    def test_read_only_filters_that_read_like_writes(self):
        """jq's `.env` is a key, not jq's env builtin; awk -v sets a variable; a `< file` in the run reads it; the
        explorer's rm of a throwaway file in its own scratch folder removes nothing else."""
        page = f"'{OUT}/scratch/page.yml'"
        self.each(
            "allow",
            [
                f"jq -r '.env.url' '{OUT}/.data/plan.json'",
                "playwright-cli -s=qa snapshot | jq '.env'",
                "playwright-cli -s=qa snapshot | jq '.import, .include'",
                "playwright-cli -s=qa snapshot | awk -v k=1 '{print k}'",
                f"grep Save < {page}",
                f"rm {page}",
                f"rm -f {page} '{OUT}/scratch/b.png'",
            ],
            ex,
        )
        self.each(
            None,
            [
                "playwright-cli -s=qa snapshot | jq env",
                "playwright-cli -s=qa snapshot | jq '$ENV'",
                "playwright-cli -s=qa snapshot | jq 'import \"x\" as x; .'",
                "playwright-cli -s=qa snapshot | awk -f prog.awk",
                "playwright-cli -s=qa snapshot | awk '{system(\"id\")}'",
                "grep x < ~/.ssh/config",
                f"rm -r '{OUT}/scratch'",
                f"rm '{OUT}/scratch'",
                f"rm {page} /tmp/x",
            ],
            ex,
        )
        self.assertEqual(ex(f"rm '{OUT}/bugs/BUG-1.md'"), None)  # its own, but no throwaway: Claude Code asks
        self.assertEqual(ex(f"rm {ERUN}/src.ts"), "deny")
        (OUT / "scratch/out").symlink_to(ERUN)
        self.assertEqual(ex(f"rm '{OUT}/scratch/out/src.ts'"), "deny")  # through a link out of scratch
        self.assertIsNone(run(f"rm {page}"))  # the main session's: Claude Code asks

    def test_the_main_session(self):
        self.each(
            "allow", ["qa-mem where && playwright-cli -s=qa snapshot", "acli jira workitem view X-1 | qa-mem bug-sync"]
        )
        self.each("allow", ["playwright-cli -s=qa snapshot | grep x", f"cd {RUN} && qa-mem where"])  # filters: any role
        self.each(None, ["git status", "cd /tmp && qa-mem where"])

    def test_write_approvals(self):
        self.assertIsNone(file_tool("Write", OUT / "bugs/BUG-2.md", "", content="x"))  # the main session's
        bare = project(slug="form")  # a marker without run_dir approves no explorer Write
        (bare / "qa-out/T-2/bugs").mkdir(parents=True)
        self.assertIsNone(file_tool("Write", bare / "qa-out/T-2/bugs/BUG-1.md", EX, bare, content="x"))


if __name__ == "__main__":
    unittest.main()
