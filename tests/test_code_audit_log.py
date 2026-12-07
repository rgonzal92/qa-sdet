"""The code audit of the feedback log (plugin_log, diagnostics, digest): one failing test per confirmed finding. The
digest is what a user carries off a work laptop: a work detail in it is a leak. Plain values only: the two credential
strings below are split in the source, as tests/test_guard.py splits its own."""

import json
import unittest

from support import Base, cli, core

from qa_sdet import diagnostics, digest, plugin_log


def _export(test):
    """The digest of the test project's whole log, as `plugin-log export --all --preview` prints it."""
    code, out, err = cli("plugin-log", "export", "--project", str(test.proj), "--all", "--preview")
    test.assertEqual(code, 0, err)
    return out


class DigestLeaks(Base):
    def test_a_bare_host_spelled_with_a_capital_letter_is_aliased(self):
        """Found by the code audit: the mask of a host no config names (`_HOST_RE`) reads lower-case letters only, so a
        host with a capital in it (`Payroll.Acme.com`, `QA.ACME.COM`) leaves in the digest whole."""
        home = core.ensure_qa_out(self.proj)
        plugin_log.append_event(
            home,
            "hook_error",
            {"hook": "ingest", "error_type": "URLError", "detail": "getaddrinfo ENOTFOUND Payroll.Acme.com"},
        )
        plugin_log.append_event(
            home, "user_note", {"agent": "user", "kind": "bug", "text": "the login on QA.ACME.COM loops"}
        )
        out = _export(self)
        self.assertNotIn("acme", out.lower(), out)

    def test_a_bare_ip_address_is_aliased(self):
        """Found by the code audit: an IP address outside a URL is no host to the text mask and a number to the command
        mask, so a server's address in an error (`ECONNREFUSED 10.20.30.40:5432`) or a denied call (`nc`, `ssh`)
        reaches the digest whole."""
        home = core.ensure_qa_out(self.proj)
        plugin_log.append_event(
            home,
            "hook_error",
            {"hook": "ingest", "error_type": "OSError", "detail": "connect ECONNREFUSED 10.20.30.40:5432"},
        )
        for _ in range(2):
            plugin_log.append_event(
                home,
                "denial",
                {
                    "agent": "qa-explorer",
                    "layer": "guard",
                    "reason": "nc is not allowed",
                    "call": "nc -zv 10.20.30.41 5432",
                },
            )
        out = _export(self)
        for ip in ("10.20.30.40", "10.20.30.41"):
            self.assertNotIn(ip, out)

    def test_a_folder_whose_name_starts_with_a_configured_path_keeps_no_word(self):
        """Found by the code audit: the project, source and home paths are replaced as plain substrings, so a sibling
        folder that starts with one (`traffic-ui-admin` beside the source path `traffic-ui`) shows as `<src-1>-admin/…`
        and the short path left after the label is kept whole."""
        self.config(sourcePaths=["/home/you/work/traffic-ui"])
        anon = digest.Anonymizer(self.proj, core.config())
        out = anon.text("read /home/you/work/traffic-ui-admin/billing failed")
        self.assertNotIn("admin", out)
        self.assertNotIn("billing", out)

    def test_a_ticket_key_in_lower_case_or_joined_by_an_underscore_is_masked(self):
        """Found by the code audit: the Jira key mask needs upper case and a word boundary, so the configured project's
        key written in lower case (`proj-123`, as a branch or a note spells it) or joined to a word by `_`
        (`PROJ-124_notes`) reaches the digest."""
        self.config(jiraProject="PROJ")
        anon = digest.Anonymizer(self.proj, core.config())
        out = anon.text("proj-123 broke it; see PROJ-124_notes")
        self.assertNotIn("123", out)
        self.assertNotIn("124", out)

    def test_a_dotted_route_word_keeps_no_part_of_it(self):
        """Found by the code audit: a route segment with a dot keeps its last part as a file extension (any 1 to 5
        letters), so a person's handle in a route (`/users/john.smith`) shows its surname: `/w1/w2.smith`."""
        anon = digest.Anonymizer(self.proj, {})
        self.assertNotIn("smith", anon.route("/users/john.smith/edit"))
        self.assertNotIn("smith", anon.text("https://qa.example.com/users/jane.smith"))

    def test_a_route_with_an_escaped_space_keeps_no_word(self):
        """Found by the code audit: a path stops at a `%` (or `(`, `+`, `~`), and what follows is a short relative
        path the mask keeps whole, so a run's route with an escaped space (`/zones/North%20Depot/edit`) shows
        `Depot/edit` in the digest's notable runs."""
        home = core.ensure_qa_out(self.proj)
        plugin_log.append_event(
            home,
            "run_summary",
            {"run": "2026-11-28-explore-zones", "slug": "zones", "route": "/zones/North%20Depot/edit",
             "status": "BLOCKED", "mode": "explore", "turns": 3},
        )  # fmt: skip
        out = _export(self)
        self.assertNotIn("Depot", out)


class LogMasks(Base):
    def test_lib_masks_a_letters_only_bearer_or_basic_credential_as_the_guard_does(self):
        """Found by the code audit: lib's log masks need a digit or `+/=` in a Bearer or Basic credential, so a
        letters-only one in a header other than Authorization (`X-Upstream: Basic …`) is written to the plugin log
        that the guard's own mask would have hidden (tests/test_guard.py LibMirrorsGuard)."""
        basic = "dXNlcjp" + "wYXNz"  # split: no secret-shaped string in the source
        bearer = "abcdefghij" + "klmnopqrstuvwxyz"
        for text, cred in (
            (f"curl -H 'X-Upstream: Basic {basic}' https://qa.example.com", basic),
            (f"curl -H 'X-Upstream: Bearer {bearer}' https://qa.example.com", bearer),
        ):
            self.assertNotIn(cred, plugin_log.scrub_text(text, 0))


class AnalyzeRuns(unittest.TestCase):
    def test_an_event_of_a_run_with_no_summary_joins_no_other_run(self):
        """Found by the code audit: an event whose run id has no run_summary falls back to its run folder and page, then
        to its folder alone, so a page's later attempt (still running, or one that crashed) and another page of the
        same ticket folder put their friction on the finished run: it turns notable with friction it never had."""
        run = "2026-11-28-PROJ-1-depot"
        events = [
            {"ts": "2026-11-28T10:00:00Z", "type": "run_summary", "run": run, "slug": "list",
             "run_id": "ticket-list-20261128-1000", "status": "COMPLETED", "mode": "ticket", "route": "/list",
             "turns": 5},
            *[{"ts": f"2026-11-28T11:00:0{i}Z", "type": "tool_fail", "agent": "qa-explorer", "run": run,
               "slug": "list", "run_id": "ticket-list-20261128-1100", "cmd": f"playwright-cli -s=qa click e{i}",
               "error": "Timeout"} for i in range(3)],
            *[{"ts": f"2026-11-28T12:00:0{i}Z", "type": "denial", "agent": "qa-explorer", "layer": "guard",
               "run": run, "slug": "detail", "run_id": "ticket-detail-20261128-1200", "reason": "r", "call": "c"}
              for i in range(3)],
        ]  # fmt: skip
        analysis = diagnostics.analyze(events)
        (done,) = analysis.runs
        self.assertEqual(done.friction, {})
        self.assertEqual(diagnostics.notable(analysis.runs), [])


class HandEditedLog(Base):
    def test_a_field_of_the_wrong_type_is_read_without_a_traceback(self):
        """Found by the code audit: a hand-edited line whose field has another type than the writer's (a notice's
        `items` an object, a run summary's `turns` a word, a stop bounce's `items` numbers) is parsed as an event, then
        crashes analyze and export (KeyError, ValueError) and show (TypeError) with a traceback."""
        home = core.ensure_qa_out(self.proj)
        lines = [
            {"ts": "2026-11-20T10:00:00Z", "type": "notice", "kind": "bounce_unresolved", "items": {"a": 1}},
            {"ts": "2026-11-20T10:00:01Z", "type": "run_summary", "status": "BLOCKED", "turns": "many"},
            {"ts": "2026-11-20T10:00:02Z", "type": "stop_bounce", "kind": "verify_run", "items": [1, 2]},
        ]
        (home / plugin_log.LOG_NAME).write_text("".join(json.dumps(x) + "\n" for x in lines))
        for argv in (["analyze"], ["export", "--all", "--preview"], ["show"]):
            with self.subTest(argv=argv):
                try:
                    code, _, err = cli("plugin-log", *argv, "--project", str(self.proj))
                except Exception as e:  # noqa: BLE001 - the finding: the command raises
                    self.fail(f"plugin-log {argv[0]} raised {type(e).__name__}: {e}")
                self.assertEqual(code, 0, err)


class ClearLog(Base):
    def test_clear_with_a_folder_where_the_log_belongs_says_so_without_a_traceback(self):
        """Found by the code audit: `plugin-log clear` unlinks whatever has the log's name, so a folder named
        plugin-log.jsonl (which the writer, show, analyze and export all pass over) makes it end in IsADirectoryError."""
        home = core.ensure_qa_out(self.proj)
        (home / plugin_log.LOG_NAME).mkdir()
        try:
            code, _, _ = cli("plugin-log", "clear", "--project", str(self.proj))
        except OSError as e:
            self.fail(f"plugin-log clear raised {type(e).__name__}: {e}")
        self.assertIn(code, (0, 2))
        self.assertTrue((home / plugin_log.LOG_NAME).is_dir())  # never a folder removed


class NoteText(Base):
    def test_a_note_whose_text_starts_with_two_dashes_is_logged(self):
        """Found by the code audit: `plugin-log note` reads its one quoted text argument as an option when it starts
        with `--`, so the note the skill passes as `'<text>'` (`'--retest ran my passed cases'`) is refused with
        `unknown option` and never logged."""
        core.ensure_qa_out(self.proj)
        code, _, err = cli("plugin-log", "note", "--project", str(self.proj), "--retest ran my passed cases again")
        self.assertEqual(code, 0, err)
        self.assertIn("--retest ran my passed cases again", plugin_log.show_log(self.proj))


if __name__ == "__main__":
    unittest.main()
