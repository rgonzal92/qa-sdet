"""qa-rules.md read once (qa_sdet.safety_rules, #161): each line's kinds, its hard-ban reading, the window constraints
and the timezone in one record, by kind and line number only (ADR 0007); a `decided_by: "rule"` exclusion's `ref`
matched against the lines. Replaces the rule-reading cases once spread over the plan lint's, the precheck's, the
plan file's and the approvals' tests."""

import unittest

import support  # noqa: F401  (puts lib/ on the path)

from qa_sdet import safety_rules

GATED_FOUR = [
    "gated: deactivate or disable",
    "gated: outbound email, SMS or notification",
    "gated: sync",
    "gated: live command",
]
ALLOWED = ["allowed: export"]
FORM = safety_rules.FORM_KIND

# one rule line -> (the marks `read` keeps for it, its hard-ban reading, whether it bans viewing)
TABLE = (
    # the plan lint's fixture rules
    ("Use the shortest schedule window possible.", ["clock limit"], False, False),
    ("Never export data.", ["banned: export"], True, False),
    (
        "Deactivating a receiver, sending an email or SMS, a sync or a live command requires explicit approval.",
        GATED_FOUR,
        False,
        False,
    ),
    ("Only the dedicated QA receiver may be used.", ["one target"], False, False),
    ("Texting a customer costs money: an SMS needs approval.", ["gated: outbound email, SMS or notification"], 0, 0),
    # a waiver: an action that changes no data, allowed without approval (found in real use: read as a gate)
    ("Exporting reports is allowed without approval.", ALLOWED, False, False),
    ("Export needs no approval.", ALLOWED, False, False),
    ("Exports need no approval.", ALLOWED, False, False),
    ("Exports do not require approval.", ALLOWED, False, False),
    ("No approval is needed to export a report.", ALLOWED, False, False),
    ("You may export reports without asking the user.", ALLOWED, False, False),
    ("Approval is not needed for exports.", ALLOWED, False, False),
    ("Exports do not need the user's approval.", ALLOWED, False, False),
    # ... a waiver spares only an action that changes no data
    ("Deleting your own qa-sdet records needs no approval.", [], False, False),
    ("Deletes need no approval.", [], False, False),
    # ... and a waiver with a condition, or a permission with a ban, still asks
    ("Never export data without approval.", ["gated: export"], False, False),
    ("Exports require explicit approval.", ["gated: export"], False, False),
    ("Never export what may hold personal data without approval.", ["gated: export"], False, False),
    ("Exports don't need approval unless they hold personal data.", ["gated: export"], False, False),
    ("Export needs no approval if the report is under 100 rows.", ["gated: export"], False, False),
    ("Exports are not allowed without approval.", ["gated: export"], False, False),
    ("Export is not permitted without approval.", ["gated: export"], False, False),
    ("Exports may not happen without approval.", ["gated: export"], False, False),
    # #161: a ban and a waiver on one line: the waiver-aware reading wins, for the kinds and the hard ban alike
    # (before, the hard-ban reading saw `approval` and called the line approval-gated)
    ("Never delete shared tenants; reading them needs no approval.", ["banned: delete or remove"], True, False),
    # ... a waiver scoped to its own clause: a clause that waives with no condition is dropped whole, its kind allowed
    # only when named in it (before: the words around a waiver read as banned, its kind allowed from anywhere)
    ("Never export customer data; viewing it needs no approval.", ["banned: export"], True, False),
    ("Never export reports; approval is not required to delete test records.", ["banned: export"], True, False),
    (
        "Never disable alarms; you don't need approval to export.",
        ["allowed: export", "banned: deactivate or disable"],
        True,
        False,
    ),
    ("Deleting needs approval. Exporting needs no approval.", ["allowed: export", "gated: delete or remove"], 0, 0),
    # ... and a line of one clause reads as a whole, as before
    ("Exports need no approval, and reports are shared.", ALLOWED, False, False),
    ("Exports need no approval, but never ones with personal data.", ["gated: export"], False, False),
    # #198: a `never` clause is a hard ban whatever a neighbouring clause waives: a waiver's clause, its condition
    # kept, is read apart from a ban's, at `;`, a sentence's end, or a `, but`, `but` or `, and` between a waiver and a
    # ban of a kind (before: the waiver's `approval` or condition made the ban a gate, or its kind read as banned)
    ("Exports need no approval, but never delete records.", ["allowed: export", "banned: delete or remove"], 1, 0),
    ("Exports need no approval but never delete records.", ["allowed: export", "banned: delete or remove"], 1, 0),
    (
        "Exports are allowed without approval when they hold no personal data; never delete production records.",
        ["gated: export", "banned: delete or remove"],
        True,
        False,
    ),
    (
        "Never delete production records, and exports need no approval.",
        ["allowed: export", "banned: delete or remove"],
        True,
        False,
    ),
    ("Exports need no approval; never delete records.", ["allowed: export", "banned: delete or remove"], True, False),
    (
        "Never delete devices; exports need no approval unless they hold personal data.",
        ["gated: export", "banned: delete or remove"],
        True,
        False,
    ),
    (
        "No approval is required to export, and you can't delete devices after 17:00.",
        ["allowed: export", "banned: delete or remove", "window: latest end"],
        True,
        False,
    ),
    # ... and a list joined by `, and` stays one clause: each kind it names is banned
    (
        "Never delete, deactivate, and export records; reading needs no approval.",
        ["banned: deactivate or disable", "banned: export", "banned: delete or remove"],
        True,
        False,
    ),
    # ... and the viewing ban: a waiver's `need approval to view` asks for nothing (before, approvals read it as a ban)
    ("You never need approval to view logs.", [], False, False),
    # a ban names its kind, never a word it shares (`shell commands`, `disabled controls`: found in real use)
    ("Never run shell commands.", [], True, False),
    ("Never bypass disabled controls or force clicks.", [], True, False),
    ("Do not use commands that call the API directly.", [], True, False),
    ("Never send live commands to a device.", ["banned: live command"], True, False),
    ("Never send a command to the controller.", ["banned: live command"], True, False),
    ("Do not issue quick commands.", ["banned: live command"], True, False),
    ("Never send commands without approval.", ["gated: live command"], False, False),
    ("Do not send any commands.", ["banned: live command"], True, False),
    ("Never deactivate a receiver.", ["banned: deactivate or disable"], True, False),
    ("Do not disable alarms.", ["banned: deactivate or disable"], True, False),
    ("Live commands require approval.", ["gated: live command"], False, False),
    ("Never run shell commands or bypass disabled controls.", [], True, False),
    # a condition on a ban is a gate (found in a digest: `Never sync unless ...` read as banned)
    ("Never sync a device unless a schedule window is given.", ["clock limit", "gated: sync"], False, False),
    ("Do not delete records without cleanup.", ["gated: delete or remove"], False, False),
    ("Never sync devices.", ["banned: sync"], True, False),
    # opening a create or edit form: free until a line gates or bans it, never as where another action happens
    ("Opening edit mode or a create dialog requires approval.", [f"gated: {FORM}"], False, False),
    ("Edit mode requires approval on shared devices.", [f"gated: {FORM}"], False, False),
    ("Never open a create/edit form without approval.", [f"gated: {FORM}"], False, False),
    ("Do not open the edit dialog of a shared record.", [f"banned: {FORM}"], True, False),
    ("Never enter edit mode on a production device.", [f"banned: {FORM}"], True, False),
    ("Do not click Edit on records you did not create.", [f"banned: {FORM}"], True, False),
    ("Opening an edit form needs no approval.", [], False, False),
    ("Saving in edit mode requires approval.", [], False, False),
    ("Do not press Enter in an edit form.", [], True, False),
    ("Never edit a record you did not create.", [], True, False),
    ("Do not create new users.", [], True, False),
    ("Do not start a new sync during business hours.", ["banned: sync"], True, False),
    # ... and a rule about opening one bans no viewing; a rule about opening a record does
    ("Do not open the edit dialog on shared records.", [f"banned: {FORM}"], True, False),
    ("Never open edit mode on another device.", [f"banned: {FORM}"], True, False),
    ("Do not open a create form for shared groups.", [f"banned: {FORM}"], True, False),
    ("Requires approval to open the create dialog.", [f"gated: {FORM}"], False, False),
    ("Never open another device.", ["view ban"], True, True),
    ("Do not view other tenants' data.", ["view ban"], True, True),
    ("Do not open other receivers.", ["one target", "view ban"], True, True),
    ("Do not view another device without approval.", ["view ban"], False, True),
    # the exclusion fixture's rules: a hard ban, then three a run may do with approval
    ("Never delete shared tenants or alter production billing settings.", ["banned: delete or remove"], True, False),
    ("Do not move a device into another group without explicit user approval.", [], False, False),
    ("Viewing another tenant read-only requires explicit user approval.", [], False, False),
    (
        "Do not run live device commands unless the user approves the exact time window.",
        ["clock limit", "gated: live command"],
        False,
        False,
    ),
    # #161: the window solver's lines, which RULES READ did not list
    ("Allowed hours 08:00-17:00; avoid 12:00-13:00", ["window: allowed hours", "window: blackout"], False, False),
    ("No testing 07:00-09:00 and 16:00-18:00", ["window: blackout"], False, False),
    ("Allowed testing window: 08:00 to 17:00.", ["window: allowed hours"], False, False),
    ("Keep windows at most 10 minutes.", ["window: max duration"], False, False),
    ("Windows of at least 15 minutes.", ["window: min duration"], False, False),
    ("No changes between 12:00 and 13:00.", ["window: blackout"], False, False),
    ("No changes before 07:00.", ["window: earliest start"], False, False),
    ("Only after 09:00.", ["window: earliest start"], False, False),
    ("Never after 18:00.", ["window: latest end"], True, False),
    ("Only before 16:00.", ["window: latest end"], False, False),
    ("Weekdays only.", ["window: weekdays only"], False, False),
    ("Verify agency clock in America/New_York.", ["timezone"], False, False),
    ("timezone: America/Chicago", ["timezone"], False, False),
    # the audit: allowed hours that cross midnight were dropped whole, and RULES READ did not list the line
    ("Live device commands only between 22:00 and 05:00.", ["window: allowed hours"], False, False),
    ("No device commands before 22:00 or after 05:00.", ["window: earliest start", "window: latest end"], False, False),
    # nothing a check reads
    ("Be careful.", [], False, False),
    ("# Rules", [], False, False),
)


class EachLine(unittest.TestCase):
    def test_a_rule_line_reads_as_its_kinds(self):
        for line, marks, hard, view in TABLE:
            for written in (f"- {line}", f"1. {line}", line):
                with self.subTest(written):
                    rules = safety_rules.parse(written)
                    self.assertEqual(rules.read, {1: marks} if marks else {}, written)
                    self.assertEqual(rules.hard_bans, (1,) if hard else (), written)
                    self.assertEqual(rules.view_ban, bool(view), written)

    def test_the_record_holds_kinds_and_line_numbers_never_a_rules_words(self):
        """ADR 0007: a warning names a rule's kind and line, never its words (they would reach the plugin log)."""
        rows = [row for row in TABLE if not row[0].startswith("timezone:")]  # one timezone: the first one named
        rules = safety_rules.parse("\n".join(f"- {line}" for line, *_ in rows))
        self.assertEqual(rules.read, {n: marks for n, (_, marks, *_) in enumerate(rows, 1) if marks})
        said = f"{vars(rules)} {vars(rules.window)}".replace(rules.timezone, "")  # a zone's name, no rule's words
        for word in ("shortest", "dedicated", "personal", "billing", "customer", "careful", "Texting", "cleanup"):
            self.assertNotIn(word, said)


class AcrossLines(unittest.TestCase):
    def test_a_hard_ban_outranks_a_gate_and_any_gate_or_ban_outranks_a_waiver(self):
        for text, gated, banned, allowed in (
            ("- Exports are allowed without approval.\n- Exports require explicit approval.", ["export"], [], []),
            ("- Exports are allowed without approval.\n- Never export data.", [], ["export"], []),
            ("- Exports need approval.\n- Never export data.", [], ["export"], []),
            (
                "- Live commands require approval.\n- Never run shell commands or bypass disabled controls.",
                ["live command"],
                [],
                [],
            ),
            (
                "- Never sync a device unless a schedule window is given.\n- Do not delete records without cleanup.",
                ["sync", "delete or remove"],
                [],
                [],
            ),
            ("- Export needs no approval.", [], [], ["export"]),
        ):
            with self.subTest(text):
                rules = safety_rules.parse(text)
                self.assertEqual((rules.gated, rules.banned, rules.allowed), (gated, banned, allowed))

    def test_a_waiver_clause_allows_only_what_it_names(self):
        for text, gated, banned, allowed in (
            ("- Never export customer data; viewing it needs no approval.", [], ["export"], []),
            ("- Never export reports; approval is not required to delete test records.", [], ["export"], []),
            ("- Never disable alarms; you don't need approval to export.", [], ["deactivate or disable"], ["export"]),
            ("- Deleting needs approval. Exporting needs no approval.", ["delete or remove"], [], ["export"]),
            # #198: in every row delete is a hard ban, and export is not banned
            ("- Exports need no approval, but never delete records.", [], ["delete or remove"], ["export"]),
            (
                "- Exports are allowed without approval when they hold no personal data; never delete production "
                "records.",
                ["export"],
                ["delete or remove"],
                [],
            ),
            ("- Never delete production records, and exports need no approval.", [], ["delete or remove"], ["export"]),
            ("- Exports need no approval; never delete records.", [], ["delete or remove"], ["export"]),
        ):
            with self.subTest(text):
                rules = safety_rules.parse(text)
                self.assertEqual((rules.gated, rules.banned, rules.allowed), (gated, banned, allowed))

    def test_lines_are_counted_from_one_and_each_read_alone(self):
        rules = safety_rules.parse("# QA rules\n\n- Never export data.\n- Exports need no approval.\n")
        self.assertEqual(rules.read, {3: ["banned: export"], 4: ["allowed: export"]})  # line 3 still bans
        self.assertEqual(rules.hard_bans, (3,))
        said = safety_rules.lines("# QA rules\n\n- Never export data.\n  \n")
        self.assertEqual(said, [(1, "QA rules"), (3, "Never export data.")])

    def test_the_window_constraints_and_timezone(self):
        semi = safety_rules.parse("- Allowed hours 08:00-17:00; avoid 12:00-13:00").window
        self.assertEqual((semi.allowed_start, semi.allowed_end), ((8, 0), (17, 0)))
        self.assertEqual(semi.blackouts, (((12, 0), (13, 0)),))
        self.assertEqual(semi.lines, (1,))
        multi = safety_rules.parse("- No testing 07:00-09:00 and 16:00-18:00").window
        self.assertEqual(multi.blackouts, (((7, 0), (9, 0)), ((16, 0), (18, 0))))
        both = safety_rules.parse(
            "- Allowed hours 09:00-18:00.\n- Allowed hours 08:00-17:00.\n- At most 30 min.\n- At most 10 minutes.\n"
            "- At least 5 min.\n- Weekdays only.\n- Be careful."
        )
        self.assertEqual((both.window.allowed_start, both.window.allowed_end), ((9, 0), (17, 0)))  # the narrowest
        self.assertEqual((both.window.max_minutes, both.window.min_minutes), (10, 5))
        self.assertTrue(both.window.weekdays_only)
        self.assertEqual(both.window.lines, (1, 2, 3, 4, 5, 6))
        self.assertEqual(vars(safety_rules.parse("- Be careful.").window), vars(safety_rules.WindowRules()))
        # hours that cross midnight (found by the audit: the line was dropped whole, and a daytime window proposed):
        # the day between them is a blackout, written as one range or as two limits that cross
        for text in (
            "- Live device commands only between 22:00 and 05:00.",
            "- Allowed hours 22:00-05:00",
            "- No device commands before 22:00.\n- No device commands after 05:00.",
            "- Only after 22:00; only before 05:00",
        ):
            with self.subTest(text):
                night = safety_rules.parse(text).window
                self.assertEqual((night.allowed_start, night.allowed_end), (None, None))
                self.assertEqual(night.blackouts, (((5, 0), (22, 0)),))
        semi = safety_rules.parse("- Testing window: 22:00 to 06:00; avoid 01:00-02:00").window
        self.assertEqual(semi.blackouts, (((6, 0), (22, 0)), ((1, 0), (2, 0))))
        # a day range keeps its hours beside them, and one limit against a day range is no night: nothing made up
        both = safety_rules.parse("- Allowed hours 08:00-17:00.\n- Only after 22:00.\n- Only before 05:00.").window
        self.assertEqual((both.allowed_start, both.allowed_end), ((8, 0), (17, 0)))
        self.assertEqual(both.blackouts, (((5, 0), (22, 0)),))
        odd = safety_rules.parse("- Allowed hours 08:00-17:00.\n- No changes after 07:00.").window
        self.assertEqual((odd.allowed_start, odd.allowed_end, odd.blackouts), ((8, 0), (7, 0), ()))
        for text, zone in (
            ("- Verify agency clock in America/New_York.", "America/New_York"),
            ("- timezone: America/Chicago\n- Agency in America/Denver", "America/Chicago"),  # the first one named
            ("- tz = UTC", "UTC"),
            ("- Use Not/A_Zone.\n- Agency in Europe/Paris", "Europe/Paris"),  # a zone that is none is passed over
            ("- Use the dedicated device.", ""),
        ):
            with self.subTest(text):
                rules = safety_rules.parse(text)
                self.assertEqual(rules.timezone, zone)
                at = [n for n, marks in rules.read.items() if "timezone" in marks]
                self.assertEqual(len(at), 1 if zone else 0, rules.read)


class Exclusion(unittest.TestCase):
    RULES = (
        "# Project safety rules\n"
        "- Never delete shared tenants or alter production billing settings.\n"
        "- Do not move a device into another group without explicit user approval.\n"
        "- Viewing another tenant read-only requires explicit user approval.\n"
        "- Never export customer data; viewing it needs no approval.\n"
        "- Exports need no approval, but never delete production records.\n"
    )

    def test_a_rule_exclusion_quotes_a_hard_ban_line(self):
        for ref, want in (
            ("Never delete shared tenants or alter production billing settings.", ""),
            ("qa-rules.md: Never delete shared tenants", ""),
            # #161: a ban and a waiver on one line is a hard ban for what it bans (before: refused as approval-gated)
            ("Never export customer data; viewing it needs no approval.", ""),
            ("Never export customer data", ""),
            # #198: a ban beside a waiver joined by `, but` (before: refused as approval-gated)
            ("Exports need no approval, but never delete production records.", ""),
            ("never delete production records", ""),
            ("", "needs a `ref` quoting a hard-ban rule"),
            ("Viewing another tenant read-only requires explicit user approval.", "approval-gated or conditional"),
            (
                "Do not move a device into another group without explicit user approval.",
                "approval-gated or conditional",
            ),
            ("Do not move a device into another group", "matches an approval-gated rule in qa-rules.md"),
            ("Temporary QA records only", "does not quote a hard-ban"),
            ("Never test cross-screen consistency", "does not match a hard-ban rule in qa-rules.md"),
        ):
            with self.subTest(ref):
                said = safety_rules.exclusion_error(ref, self.RULES)
                self.assertEqual(said, "") if not want else self.assertIn(want, said)
        self.assertEqual(safety_rules.exclusion_error("Never test cross-screen consistency"), "")  # no rules to match


if __name__ == "__main__":
    unittest.main()
